#!/usr/bin/env python3
"""
a2a_send.py — 玲珑股票交易系统 · 灵爪↔龙爪 A2A 通信封装

用途：替代旧的 `ssh ... hermes chat -q` 方式，秒级消息 + 会话续接（contextId）。

用法：
  python3 a2a_send.py send --task t4r12 --serial "消息"   # 串行任务（固定 ctx）
  python3 a2a_send.py send --task t4r12 --independent "消息" # 独立任务（一次性 ctx）
  python3 a2a_send.py send "消息内容"          # 发送（无任务号，⚠️ 不符规程 §2）
  python3 a2a_send.py send --async "消息内容"   # 发送（立即返回 task id）
  python3 a2a_send.py poll <task_id>             # 轮询任务结果
  python3 a2a_send.py card                       # 查对端 Agent Card
  python3 a2a_send.py ping                       # 连通性自检
  python3 a2a_send.py context-status <peer>      # 查 context 状态（交付 §6 取数）

规程：天时《会话与上下文管理规程 v1.1》(32890f20…a0df)
  - §2 命名 ctx-{发起}-{接收}-{任务号}[-4位后缀]，任务号用任务书编号
  - §3 轮转硬线：当前 token>10万 或 轮次>20，拒绝复用、提示换新
  - §6 交付三行：CTX / TOKENS / ROTATE（send 后固定打印）
配置来源：~/.openclaw/openclaw.json 的 channels.a2a.peers.longclaw（token 不硬编码在脚本里）
兼容：OpenClaw A2A（artifacts）与 Hermes A2A（status.message.parts）两种返回结构
"""
import argparse
import json
import os
import random
import string
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

def _resolve_cfg() -> Path:
    """定位 openclaw.json：优先 OPENCLAW_STATE_DIR，再 /vol2 实路径，最后 HOME。"""
    cands = []
    env = os.environ.get('OPENCLAW_STATE_DIR', '').strip()
    if env:
        cands.append(Path(env) / 'openclaw.json')
    cands.append(Path('/vol2/YDL/.openclaw/openclaw.json'))
    cands.append(Path.home() / '.openclaw' / 'openclaw.json')
    for c in cands:
        if c.is_file():
            return c
    return cands[-1]


CFG = _resolve_cfg()
PEER = 'longclaw'

# A2A 会话续接：每个 peer 的 contextId 持久化到此目录，发送时自动带上。
# 设计依据：A2A 协议里 taskId 不可续接，但可在 params.message.contextId 复用
# 同一 context 创建新 task，从而让对端保持上下文连续（否则每次都是全新会话）。
CTX_DIR = CFG.parent / 'a2a_contexts'
SELF = 'lingzhua'          # v1.1 §2：命名中的发起方
TOKEN_LIMIT = 100_000      # v1.1 §3：当前上下文 token 硬线
TURN_LIMIT = 20            # v1.1 §3：同一 context 轮次硬线


def _ctx_file(name):
    return CTX_DIR / (name + '.json')


def load_context(name):
    """读取该 peer 上次保存的 context 记录（dict）；不存在返回 {}。"""
    try:
        d = json.loads(_ctx_file(name).read_text(encoding='utf-8'))
        return d
    except Exception:
        return {}


def save_context(name, context_id, task_id=None, task_no=None, task_type=None,
                 turn_count=1, est_tokens=0, rotated_from=None, fresh=False):
    """保存该 peer 最新的 context 记录（原子写）。

    fresh=True 表示这是一个全新 context（重置轮次与 token 起点）。
    """
    if not context_id:
        return
    old = {} if fresh else load_context(name)
    CTX_DIR.mkdir(parents=True, exist_ok=True)
    d = {
        'contextId': context_id,
        'taskId': task_id or old.get('taskId'),
        'taskNo': task_no or old.get('taskNo'),
        'taskType': task_type or old.get('taskType'),
        'turnCount': (0 if fresh else int(old.get('turnCount') or 0)) + turn_count,
        'estTokens': int(est_tokens or old.get('estTokens') or 0),
        'rotatedFrom': rotated_from,
        'createdAt': old.get('createdAt') if not fresh else int(time.time()),
        'updatedAt': int(time.time()),
    }
    tmp = _ctx_file(name).with_suffix('.json.tmp')
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(_ctx_file(name))
    return d


def is_random_ctx(context_id):
    """v1.1 §4.5：协议层随机 ctx = ctx- + 16 位十六进制，无任务号语义。"""
    import re
    return bool(context_id and re.fullmatch(r'ctx-[0-9a-f]{16}', context_id))


def make_context_id(peer, task_no, task_type):
    """v1.1 §2 规范命名：ctx-{发起}-{接收}-{任务号}[-4位后缀]。"""
    base = f'ctx-{SELF}-{peer}-{task_no}'
    if task_type == 'independent':
        suffix = ''.join(random.choice(string.ascii_lowercase + string.digits) for _ in range(4))
        return base + '-' + suffix
    return base


def check_rotation(name, rec):
    """v1.1 §3：轮转硬线检查。返回 (blocked, reason)。"""
    if not rec:
        return (False, '')
    tokens = int(rec.get('estTokens') or 0)
    turns = int(rec.get('turnCount') or 0)
    if tokens > TOKEN_LIMIT:
        return (True, f'当前上下文 {tokens:,} token > {TOKEN_LIMIT:,}（§3）')
    if turns > TURN_LIMIT:
        return (True, f'同一 context 已 {turns} 轮 > {TURN_LIMIT}（§3）')
    return (False, '')


def _receipt_lines(rec, rotated_from=None):
    """v1.1 §6：A2A 回执末尾固定三行。"""
    ctx = (rec or {}).get('contextId', 'NONE')
    tokens = int((rec or {}).get('estTokens') or 0)
    if rotated_from:
        rotate = f'yes（轮转；{rotated_from} → {ctx}）'
    else:
        rotate = 'no'
    return f'CTX:    {ctx}\nTOKENS: {tokens:,}\nROTATE: {rotate}'


def load_peer(peer_name=None):
    name = peer_name or PEER
    d = json.loads(CFG.read_text(encoding='utf-8'))
    a2a = (d.get('channels') or {}).get('a2a') or {}
    peers = a2a.get('peers') or {}
    if name not in peers:
        raise SystemExit(f'✗ config 里没有 peers.{name}；可用: {list(peers.keys())}')
    p = peers[name]
    base = (p.get('url') or '').rsplit('/a2a/v1', 1)[0]
    return {
        'url': p.get('url'),
        'card': base + '/.well-known/agent-card.json',
        'outbound_token': p.get('outboundToken') or p.get('token'),
    }


def rpc(method, params, rid, url, token, timeout=140):
    body = json.dumps({'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params}).encode()
    req = urllib.request.Request(url, data=body, headers={
        'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def extract_reply(task):
    # OpenClaw: result.artifacts[].parts[].text
    for a in task.get('artifacts') or []:
        for part in a.get('parts') or []:
            if part.get('text'):
                return part['text']
    # Hermes: result.status.message.parts[].text
    msg = ((task.get('status') or {}).get('message')) or {}
    for part in msg.get('parts') or []:
        if part.get('text'):
            return part['text']
    return ''


def cmd_send(args, cfg):
    peer = args.peer or PEER
    task_no = getattr(args, 'task', None)
    # v1.1 §1：判不准按独立任务处理。串行需显式 --serial。
    task_type = 'serial' if getattr(args, 'serial', False) else 'independent'
    if getattr(args, 'independent', False):
        task_type = 'independent'

    rec = load_context(peer)
    ctx_in = None
    rotated_from = None
    fresh = False

    # v1.1 §2：无任务号 → 告警但不阻断（向后兼容）；有任务号 → 规范命名
    if not task_no:
        print('⚠️  无任务号（--task），不符规程 §2「无任务书视为非法任务」；本次按历史行为处理')

    if getattr(args, 'new_context', False):
        # 强制换新：有任务号用规范名，没有则让协议层生成
        if task_no:
            ctx_in = make_context_id(peer, task_no, task_type)
            fresh = True
            rotated_from = rec.get('contextId')
            print(f'🔄 轮转新 context: {ctx_in}（§3 主动换）')
        else:
            ctx_in = None
    elif task_no:
        # 有任务号：复用同任务号的 context；任务号变了就换新
        if rec.get('contextId') and rec.get('taskNo') == task_no and rec.get('taskType') == task_type:
            blocked, why = check_rotation(peer, rec)
            if blocked:
                raise SystemExit(f'✗ 轮转硬线命中：{why}\n  请先执行: python3 a2a_send.py send --new-context --task {task_no} ...')
            if is_random_ctx(rec.get('contextId')):
                print('⚠️  当前为协议层随机 ctx（§4.5），不得复用；请 --new-context 生成规范 ctx')
            ctx_in = rec.get('contextId')
            print(f'  复用规范 context: {ctx_in} (任务 {task_no}/{task_type}, 第 {rec.get("turnCount",1)} 轮)')
        else:
            # 任务号不同/类型不同 → 新任务，新建规范 context
            ctx_in = make_context_id(peer, task_no, task_type)
            fresh = True
            rotated_from = rec.get('contextId') if rec.get('contextId') else None
            print(f'🆕 新任务 context: {ctx_in} (任务 {task_no}/{task_type})')
    else:
        # 无任务号：沿用旧行为（复用历史 ctx），保持兼容
        ctx_in = rec.get('contextId')
        if ctx_in:
            if is_random_ctx(ctx_in):
                print(f'⚠️  当前 context {ctx_in} 为协议层随机 ctx（§4.5），不得复用')
                print('   请改用: python3 a2a_send.py send --task <任务书编号> --serial/--independent ...')
            blocked, why = check_rotation(peer, rec)
            if blocked:
                raise SystemExit(f'✗ 轮转硬线命中：{why}\n  请先执行: python3 a2a_send.py send --new-context ...')

    message = {'messageId': 'm-' + str(int(time.time() * 1000)),
               'role': 'ROLE_USER',
               'parts': [{'text': args.text}]}
    if ctx_in:
        message['contextId'] = ctx_in
    params = {'message': message}
    if args.async_mode:
        params['configuration'] = {'returnImmediately': True}
    res = rpc('SendMessage', params, 'send-' + str(int(time.time())),
              cfg['url'], cfg['outbound_token'])
    task = (res.get('result') or {}).get('task') or res.get('result') or {}
    tid = task.get('id')
    ctx = task.get('contextId') or ctx_in
    state = ((task.get('status') or {}).get('state')) or '?'
    print('✓ task_id =', tid, '| contextId =', ctx, '| state =', state)
    print('  context 来源:', '复用历史' if ctx_in else ('新建' if ctx else '无'))
    # 保存 context 记录（含任务号/类型/轮次），供下次续接与交付取数。
    if ctx:
        # estTokens 优先用 --tokens 显式录入；否则沿用记录值（A2A 协议不返回 token 数）
        explicit_tokens = getattr(args, 'tokens', None)
        token_val = int(explicit_tokens) if explicit_tokens is not None else (rec.get('estTokens') or 0)
        saved = save_context(peer, ctx, tid, task_no=task_no, task_type=task_type,
                             est_tokens=token_val,
                             rotated_from=rotated_from, fresh=fresh)
    if args.async_mode:
        print('  轮询: python3 a2a_send.py poll ' + str(tid))
        print('--- 上下文合规（v1.1 §6）---')
        print(_receipt_lines(saved if ctx else None, rotated_from))
        return
    reply = extract_reply(task)
    if reply:
        print('--- 回复 ---')
        print(reply)
        print('--- 上下文合规（v1.1 §6）---')
        print(_receipt_lines(saved if ctx else None, rotated_from))
        return
    print('  等待回复...')
    # 轮询预算要覆盖对端真实处理时长（此前 120s 预算导致长任务被误判为超时）。
    # 800s 与对端 Hermes 900s 客户端超时对齐，留出余量。
    deadline = time.time() + 800
    while time.time() < deadline:
        time.sleep(5)
        t = (rpc('GetTask', {'id': tid}, 'poll', cfg['url'], cfg['outbound_token']).get('result') or {})
        st = ((t.get('status') or {}).get('state')) or '?'
        if st != 'TASK_STATE_WORKING':
            print('  state =', st)
            reply = extract_reply(t)
            if reply:
                print('--- 回复 ---')
                print(reply)
                print('--- 上下文合规（v1.1 §6）---')
                print(_receipt_lines(saved if ctx else None, rotated_from))
            else:
                print(json.dumps(t, ensure_ascii=False, indent=2)[:2000])
                print('--- 上下文合规（v1.1 §6）---')
                print(_receipt_lines(saved if ctx else None, rotated_from))
            return
    print('  (超时，仍在 WORKING) — task_id =', tid, '可用 poll 复查')
    print('--- 上下文合规（v1.1 §6）---')
    print(_receipt_lines(saved if ctx else None, rotated_from))


def cmd_poll(args, cfg):
    t = (rpc('GetTask', {'id': args.task_id}, 'poll', cfg['url'], cfg['outbound_token']).get('result') or {})
    print('state =', ((t.get('status') or {}).get('state')) or '?')
    reply = extract_reply(t)
    if reply:
        print('--- 回复 ---')
        print(reply)
    else:
        print(json.dumps(t, ensure_ascii=False, indent=2)[:3000])


def cmd_context_status(args, cfg):
    """v1.1 §6 取数：打印指定 peer（或全部）的 context 状态。"""
    peers = [args.context_peer] if args.context_peer else sorted(
        p.stem for p in CTX_DIR.glob('*.json')) if CTX_DIR.exists() else []
    if not peers:
        print('（暂无 context 记录）')
        return
    for name in peers:
        rec = load_context(name)
        if not rec:
            print(f'[{name}] 无记录')
            continue
        blocked, why = check_rotation(name, rec)
        flag = f'⚠️ 轮转硬线：{why}' if blocked else 'OK'
        ctx = rec.get('contextId', '-')
        rand = '（随机 ctx，§4.5 不得复用）' if is_random_ctx(ctx) else ''
        print(f'[{name}] ctx={ctx}{rand}')
        print(f'   任务号={rec.get("taskNo") or "-"} 类型={rec.get("taskType") or "-"} '
              f'轮次={rec.get("turnCount", 0)} token={int(rec.get("estTokens") or 0):,}')
        print(f'   创建={rec.get("createdAt", "-")} 更新={rec.get("updatedAt", "-")} '
              f'轮转来自={rec.get("rotatedFrom") or "-"}')
        print(f'   状态={flag}')
        # 交付报告 §6 固定段落（可直接复制）
        print('   --- 交付报告「上下文合规」段落 ---')
        print(f'   - contextId：{ctx}')
        print(f'   - 当前上下文 token：{int(rec.get("estTokens") or 0):,}')
        rot = f'是（{rec.get("rotatedFrom")} → {ctx}）' if rec.get('rotatedFrom') else '否'
        print(f'   - 是否轮转：{rot}')
        print(f'   - 会话代数（generation）：第 {rec.get("turnCount", 0)} 轮（以 context 层计）')
        print(f'   - 本任务类型：{rec.get("taskType") or "独立"}')


def cmd_card(args, cfg):
    try:
        with urllib.request.urlopen(cfg['card'], timeout=8) as r:
            print('HTTP', r.status)
            print(r.read().decode()[:1500])
    except Exception as e:
        print('✗', e)


def cmd_ping(args, cfg):
    print('对端 endpoint :', cfg['url'])
    print('对端 card     :', cfg['card'])
    try:
        with urllib.request.urlopen(cfg['card'], timeout=8) as r:
            print('✓ 对端 Agent Card 可达 (HTTP', r.status, ')')
    except Exception as e:
        print('✗ 对端不可达:', e)
        return
    try:
        res = rpc('SendMessage',
                  {'message': {'messageId': 'ping-' + str(int(time.time())),
                              'role': 'ROLE_USER',
                              'parts': [{'text': 'ping'}]},
                   'configuration': {'returnImmediately': True}},
                  'ping', cfg['url'], cfg['outbound_token'])
        task = (res.get('result') or {}).get('task') or res.get('result') or {}
        print('✓ 出站鉴权通过, task =', task.get('id'))
    except urllib.error.HTTPError as e:
        print('✗ 出站鉴权失败: HTTP', e.code, e.read().decode()[:200])
    except Exception as e:
        print('✗ 出站失败:', e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['send', 'poll', 'card', 'ping', 'context-status'])
    ap.add_argument('text', nargs='*')
    ap.add_argument('--async', dest='async_mode', action='store_true')
    ap.add_argument('--file', dest='msg_file', default=None,
                    help='从文件读取正文（长文本/含特殊字符时必用）')
    ap.add_argument('--peer', dest='peer', default=None,
                    help='对端名（默认 longclaw=worker 通道；longclaw-main=默认通道）')
    ap.add_argument('--new-context', dest='new_context', action='store_true',
                    help='强制新建 context（不复用上次的 contextId）')
    ap.add_argument('--task', dest='task', default=None,
                    help='任务书编号（如 t4r12，小写）；v1.1 §2 强制，无任务书视为非法')
    ap.add_argument('--serial', dest='serial', action='store_true',
                    help='声明为串行任务（固定 context）；默认按独立任务处理（§1）')
    ap.add_argument('--independent', dest='independent', action='store_true',
                    help='声明为独立任务（一次性 context，带 4 位后缀）')
    ap.add_argument('--context-peer', dest='context_peer', default=None,
                    help='context-status 指定 peer；不传则列全部')
    ap.add_argument('--tokens', dest='tokens', type=int, default=None,
                    help='显式录入当前上下文 token 数（交付 §6 取数；A2A 不返回此值）')
    args = ap.parse_args()
    cfg = load_peer(args.peer)
    if args.cmd == 'send':
        if args.msg_file:
            with open(args.msg_file, encoding='utf-8') as f:
                args.text = f.read()
        else:
            args.text = ' '.join(args.text)
        if not args.text or not args.text.strip():
            raise SystemExit('✗ 消息内容为空')
        cmd_send(args, cfg)
    elif args.cmd == 'poll':
        args.task_id = args.text[0] if args.text else None
        if not args.task_id:
            raise SystemExit('✗ 缺 task_id')
        cmd_poll(args, cfg)
    elif args.cmd == 'card':
        cmd_card(args, cfg)
    elif args.cmd == 'context-status':
        cmd_context_status(args, cfg)
    else:
        cmd_ping(args, cfg)


if __name__ == '__main__':
    main()