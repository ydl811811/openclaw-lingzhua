#!/usr/bin/env python3
"""
a2a_send.py — 玲珑股票交易系统 · 灵爪↔龙爪 A2A 通信封装

用途：替代旧的 `ssh ... hermes chat -q` 方式，秒级消息 + 会话续接（contextId）。

用法：
  python3 a2a_send.py send "消息内容"          # 发送（同步等回复）
  python3 a2a_send.py send --async "消息内容"   # 发送（立即返回 task id）
  python3 a2a_send.py poll <task_id>             # 轮询任务结果
  python3 a2a_send.py card                       # 查对端 Agent Card
  python3 a2a_send.py ping                       # 连通性自检

配置来源：~/.openclaw/openclaw.json 的 channels.a2a.peers.longclaw（token 不硬编码在脚本里）
兼容：OpenClaw A2A（artifacts）与 Hermes A2A（status.message.parts）两种返回结构
"""
import argparse
import json
import os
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
    params = {'message': {'messageId': 'm-' + str(int(time.time() * 1000)),
                          'role': 'ROLE_USER',
                          'parts': [{'text': args.text}]}}
    if args.async_mode:
        params['configuration'] = {'returnImmediately': True}
    res = rpc('SendMessage', params, 'send-' + str(int(time.time())),
              cfg['url'], cfg['outbound_token'])
    task = (res.get('result') or {}).get('task') or res.get('result') or {}
    tid = task.get('id')
    ctx = task.get('contextId')
    state = ((task.get('status') or {}).get('state')) or '?'
    print('✓ task_id =', tid, '| contextId =', ctx, '| state =', state)
    if args.async_mode:
        print('  轮询: python3 a2a_send.py poll ' + str(tid))
        return
    reply = extract_reply(task)
    if reply:
        print('--- 回复 ---')
        print(reply)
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
            else:
                print(json.dumps(t, ensure_ascii=False, indent=2)[:2000])
            return
    print('  (超时，仍在 WORKING) — task_id =', tid, '可用 poll 复查')


def cmd_poll(args, cfg):
    t = (rpc('GetTask', {'id': args.task_id}, 'poll', cfg['url'], cfg['outbound_token']).get('result') or {})
    print('state =', ((t.get('status') or {}).get('state')) or '?')
    reply = extract_reply(t)
    if reply:
        print('--- 回复 ---')
        print(reply)
    else:
        print(json.dumps(t, ensure_ascii=False, indent=2)[:3000])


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
    ap.add_argument('cmd', choices=['send', 'poll', 'card', 'ping'])
    ap.add_argument('text', nargs='*')
    ap.add_argument('--async', dest='async_mode', action='store_true')
    ap.add_argument('--file', dest='msg_file', default=None,
                    help='从文件读取正文（长文本/含特殊字符时必用）')
    ap.add_argument('--peer', dest='peer', default=None,
                    help='对端名（默认 longclaw=worker 通道；longclaw-main=默认通道）')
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
    else:
        cmd_ping(args, cfg)


if __name__ == '__main__':
    main()