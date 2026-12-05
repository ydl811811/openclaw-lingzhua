#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
晨报 / 复盘 报告飞书推送（2026-11-26 常驻化）

背景：
    此前晨报/复盘的飞书推送靠「每次手写一次性脚本」（send_review_20261126.py 等），
    漏写就静默丢失，老大在飞书侧看不到。风控报告 11/26 也暴露出同类问题
    （gen_risk_report.py 只落盘不推送）。

本脚本解决：报告生成后由子 agent 调用本脚本完成推送，带去重状态，
    不依赖任何一次性脚本。

用法：
    python3 scripts/report_push.py --type morning   # 推当天晨报
    python3 scripts/report_push.py --type afternoon # 推当天复盘
    python3 scripts/report_push.py --type both
    python3 scripts/report_push.py --type afternoon --file <路径> --force

推送内容：
    · 大盘指数（收盘 + 涨跌幅 + 偏离 MA20）
    · 市场情绪（涨停/跌停/炸板/连板）
    · 持仓与账户（从 positions.json 取，不解析 Markdown）
    · 有效条件单（从 positions.json 取）
    · 策略要点（从报告对应章节抽取条目）
    · 完整报告路径
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime

WORKSPACE = '/vol2/YDL/.openclaw/workspace'
DAILY_DIR = f'{WORKSPACE}/a_stock_plan/daily'
POSITIONS = f'{WORKSPACE}/a_stock_plan/simulated/positions.json'
STATE_FILE = f'{WORKSPACE}/logs/report_push_state.json'

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feishu_notify import send_text, is_ok

IDX_NAMES = ('上证指数', '深证成指', '创业板指', '科创50', '沪深300', '中证500', '创业板综')


# ---------------- 工具 ----------------

def _md_table_rows(text, section_re):
    """取某个 ## 章节下的所有 markdown 表格行。section_re 匹配章节标题。"""
    if isinstance(section_re, str):
        section_re = re.compile(section_re)
    lines = text.split('\n')
    out = []
    in_sec = False
    for ln in lines:
        if ln.startswith('## '):
            in_sec = bool(section_re.search(ln))
            continue
        if in_sec and ln.strip().startswith('|'):
            out.append(ln.strip())
    return out


def _cells(row):
    cells = [c.strip() for c in row.strip().strip('|').split('|')]
    return cells


def _clean(s):
    """去掉 markdown 加粗/星号，保留可读文本。"""
    return re.sub(r'\*\*|\*|`', '', s).strip()


def _num(s):
    s = _clean(s).replace(',', '').replace('%', '').replace('−', '-').replace('+', '')
    m = re.match(r'^-?\d+(\.\d+)?$', s)
    return float(s) if m else None


def _bold_value(cells, label_idx=0):
    """在一行里取加粗的值（报告里当日值通常是加粗的）。

    2026-11-27 修复：原来要求整个单元格是纯数字才认，
    于是「**90.9%**（417/459）」这种「加粗值 + 括号补充」的写法解析失败，
    会回退到取最后一个能转数字的单元格 → **取到昨日的值**（封板率 69.1%）。
    现在先在加粗段内单独提数字，取不到再回退。
    """
    # 1) 加粗段内提数字：`**90.9%**（417/459）` → 90.9
    for c in cells[1:]:
        if '**' not in c:
            continue
        for seg in re.findall(r'\*\*([^*]+)\*\*', c):
            n = _num(seg)
            if n is not None:
                return n
    # 2) 回退：没有加粗 → 取最后一个能转数字的
    for c in reversed(cells[1:]):
        n = _num(c)
        if n is not None:
            return n
    return None


# ---------------- 报告解析 ----------------

def parse_indices(text):
    """从「一、大盘」章节的表格提取指数收盘与涨跌幅。"""
    res = []
    for row in _md_table_rows(text, r'一、.*大盘|大盘'):
        cells = _cells(row)
        if len(cells) < 3:
            continue
        name = _clean(cells[0])
        if name not in IDX_NAMES:
            continue
        close = _num(cells[1])
        pct = _num(cells[2])
        if close is None:
            continue
        # 偏离 MA20（列顺序：收盘|涨跌幅|开盘|最高|最低|MA5|MA20|偏离MA20|斜率）
        dev = None
        if len(cells) >= 9:
            dev = _num(cells[8])
        elif len(cells) == 8:
            dev = _num(cells[7])
        res.append({'name': name, 'close': close, 'pct': pct, 'dev': dev})
    return res


def parse_sentiment(text):
    """从「涨停池与市场情绪」章节提取情绪指标。

    章节内常有两张表：
        表1（涨停池口径）: 指标 | 前日 | 昨日 | 今日 | 趋势
        表2（全市场口径）: 指标 | 昨日 | 今日 | 变化
    两表分开存，避免「涨停池 65」与「全市场涨停 81」互相覆盖。
    晨报用 tushare 全口径表（涨停（封板 U）…），复盘用同花顺池口径，
    标签写法不一 → 先剥离括号注释再归类。
    """
    res = {}
    rows = _md_table_rows(text, r'涨停池|市场情绪')
    for row in rows:
        cells = _cells(row)
        if len(cells) < 2:
            continue
        label = _clean(cells[0])
        # 去掉括号注释：(封板 U) / (D) / (daily) / (2板及以上)
        label = re.sub(r'[（(][^）)]*[）)]', '', label).strip()
        if not label or label in ('指标',):
            continue
        is_mkt = '全市场' in label
        # 归一化标签
        base = label.replace('全市场', '')
        key = None
        if base.startswith('涨停'):
            key = '全市场涨停' if is_mkt else '涨停池'
        elif base.startswith('跌停'):
            key = '全市场跌停' if is_mkt else '跌停池'
        elif base.startswith('炸板') and '率' not in base:
            key = '炸板池'
        elif base.startswith('炸板率'):
            key = '炸板率'
        elif base.startswith('封板率'):
            key = '封板率'
        elif base.startswith('连板家数'):
            key = '连板家数'
        elif base.startswith('最高连板'):
            key = '最高连板'
        elif base.startswith('中位涨幅'):
            key = '中位涨幅'
        elif base.startswith('上涨家数'):
            key = '上涨家数'
        elif base.startswith('下跌家数'):
            key = '下跌家数'
        if not key or key in res:
            continue
        v = _bold_value(cells)
        if v is not None:
            res[key] = v
    return res


def parse_plan(text, kind):
    """抽取策略要点条目。"""
    if kind == 'morning':
        sec_re = r'六、.*操作计划'
        title = '今日操作计划'
    else:
        sec_re = r'七、.*明日|明日.*策略要点'
        title = '明日策略要点'
    lines = text.split('\n')
    items = []
    in_sec = False
    for ln in lines:
        if ln.startswith('## '):
            in_sec = bool(re.search(sec_re, ln))
            continue
        if in_sec:
            t = ln.strip()
            if re.match(r'^\d+\.\s', t):
                t = re.sub(r'^\d+\.\s*', '', t)
                t = _clean(t)
                if len(t) > 120:
                    t = t[:118] + '…'
                items.append(t)
    return title, items[:8]


# ---------------- 持仓（读 positions.json） ----------------

def load_positions():
    try:
        with open(POSITIONS) as f:
            return json.load(f)
    except Exception:
        return {}


def parse_holdings_from_report(text):
    """从报告的「持仓」表解析现价。

    晨报写的是昨收（盘前），复盘写的是今收（盘后）—— 直接用报告里的价，
    才能和报告口径一致；positions.json 的 last_price 可能是更晚的盘中值。

    返回 {code: {'close':.., 'pnl_pct':..}} 或 {}

    2026-11-27 修复：原来只要「章节名含持仓」就收该章节下所有表格行，
    于是「候选池」表（代码|名称|收盘|涨跌|偏离MA20）也被当成持仓表，
    把 605488 的现价读成 9.29（偏离 MA20）而不是 54.29（收盘价）。
    现在：只认表头第一个单元格为「代码」、且表头含「收盘」的表；
    并按表头名定位「收盘」与「浮盈」列，不依赖固定列序。
    """
    res = {}
    lines = text.split('\n')
    in_sec = False
    in_pool = False
    header = None
    for ln in lines:
        if ln.startswith('## '):
            # 只认「持仓」章节，且排除「候选池」章节（候选池表也以「代码」开头）
            in_sec = bool(re.search(r'持仓', ln)) and not re.search(r'候选池', ln)
            in_pool = False
            header = None
            continue
        if ln.startswith('### '):
            # 三级标题：进入「候选池」子节则不再当持仓表读
            in_pool = bool(re.search(r'候选池', ln))
            header = None
            continue
        if not in_sec:
            continue
        if in_pool:
            continue
        s = ln.strip()
        if not s.startswith('|'):
            header = None
            continue
        cells = _cells(s)
        if len(cells) < 2:
            continue
        first = _clean(cells[0])
        # 表头行：第一个单元格是「代码」→ 记录各列名
        if first == '代码':
            header = [_clean(c) for c in cells]
            continue
        if not header:
            continue
        # 分隔行 |---|---| skip
        if set(first) <= set('-: '):
            continue
        if not re.match(r'^\d{6}$', first):
            continue
        # 定位「收盘」列与「浮盈」列（兼容「11/27 收盘」「昨收」）
        def _find(names):
            for i, h in enumerate(header):
                hh = h.replace(' ', '')
                for nm in names:
                    if nm in hh:
                        return i
            return None

        i_close = _find(['收盘', '昨收', '现价'])
        i_pnl = _find(['浮盈'])
        if i_close is None or i_close >= len(cells):
            continue
        close = _num(cells[i_close])
        if close is None:
            continue
        pnl = _num(cells[i_pnl]) if (i_pnl is not None and i_pnl < len(cells)) else None
        res[first] = {'close': close, 'pnl_pct': pnl}
    return res


def fmt_holdings(pos, text):
    """持仓展示：结构取 positions.json，现价优先取报告表（与报告同口径）。"""
    rep = parse_holdings_from_report(text)
    lines = []
    total_asset = pos.get('cash', 0)
    for p in pos.get('positions', []):
        code = p.get('code')
        cost = p.get('cost', 0)
        shares = p.get('shares', 0)
        r = rep.get(code)
        if r:
            close = r['close']
            pnl_pct = r['pnl_pct'] if r.get('pnl_pct') is not None else (
                (close - cost) / cost * 100 if cost else 0)
        else:
            close = p.get('last_price') or p.get('close') or cost
            pnl_pct = (close - cost) / cost * 100 if cost else 0
        mv = shares * close
        sl = p.get('stop_loss')
        tp1 = p.get('take_profit_1')
        tp2 = p.get('take_profit_2')
        dist = (close - sl) / sl * 100 if sl else None
        total_asset += mv
        lines.append(
            f"  • {code} {p.get('name')} {shares:,} 份 | 现价 {close:.3f} | 成本 {cost:.3f} "
            f"| 浮盈 {pnl_pct:+.2f}% | 止损 {sl if sl else '—'}"
            + (f"（距 {dist:+.2f}%）" if dist is not None else "")
            + f" | 止盈 {tp1 or '—'}/{tp2 or '—'}"
        )
    if not lines:
        lines.append('  • 当前空仓')
    capital = pos.get('capital', 0)
    cash = pos.get('cash', 0)
    mv_total = total_asset - cash
    rate = (total_asset - capital) / capital * 100 if capital else 0
    pos_rate = mv_total / total_asset * 100 if total_asset else 0
    acct = (f"【账户】总资产 {total_asset:,.2f}（{rate:+.2f}%） | 现金 {cash:,.2f} "
            f"| 仓位 {pos_rate:.1f}% | 已实现 {pos.get('realized_pnl', 0):+,.2f}")
    return lines, acct


def fmt_orders(pos):
    lines = []
    for o in pos.get('pending_orders', []):
        st = o.get('status', '')
        if st not in ('active', 'active_pending', ''):
            continue
        lo = o.get('buy_low') or o.get('condition', '')
        hi = o.get('buy_high') or ''
        sl = o.get('stop_loss', '')
        tp1 = o.get('take_profit_1', '')
        tp2 = o.get('take_profit_2', '')
        lines.append(f"  • {o.get('code')} {o.get('name','')} 买入 {lo}–{hi}"
                     f" | 取消/止损 {sl} | 止盈 {tp1 or '—'}/{tp2 or '—'}")
    if not lines:
        lines.append('  • 无有效条件单')
    return lines


# ---------------- 组装与推送 ----------------

def build_message(kind, text, path, date_str):
    idx = parse_indices(text)
    sent = parse_sentiment(text)
    pos = load_positions()
    hold_lines, acct = fmt_holdings(pos, text)
    order_lines = fmt_orders(pos)
    title, plan_items = parse_plan(text, kind)

    emoji = '📋' if kind == 'morning' else '📉'
    label = '灵爪晨报' if kind == 'morning' else '灵爪复盘'
    lines = [f"{emoji} {label} {date_str}", ""]

    if idx:
        lines.append("【大盘】")
        for i in idx:
            dev = f" | 偏离 MA20 {i['dev']:+.2f}%" if i.get('dev') is not None else ''
            lines.append(f"  • {i['name']} {i['close']:.2f} ({i['pct']:+.2f}%){dev}")
        lines.append("")

    if sent:
        bits = []
        for k in ('涨停池', '跌停池', '炸板池', '炸板率', '封板率',
                  '连板家数', '最高连板', '全市场涨停', '全市场跌停',
                  '中位涨幅', '上涨家数', '下跌家数'):
            if k in sent:
                v = sent[k]
                vv = f"{v:g}" if isinstance(v, float) else str(v)
                bits.append(f"{k} {vv}")
        if bits:
            lines.append("【情绪】" + " ｜ ".join(bits))
            lines.append("")

    lines.append("【持仓】")
    lines += hold_lines
    lines.append(acct)
    lines.append("")

    lines.append("【条件单】")
    lines += order_lines
    lines.append("")

    if plan_items:
        lines.append(f"【{title}】")
        for it in plan_items:
            lines.append(f"  {it}")
        lines.append("")

    rel = path.replace(WORKSPACE + '/', '')
    lines.append(f"📁 完整报告：{rel}")
    lines.append("—— 灵爪（小妹）· 模拟盘口径，非实盘建议")
    return '\n'.join(lines)


def find_report(kind, date_str):
    if kind == 'morning':
        cand = f'{DAILY_DIR}/{date_str}/晨报_{date_str}.md'
    else:
        cand = f'{DAILY_DIR}/{date_str}/复盘_{date_str}.md'
    if os.path.exists(cand):
        return cand
    # 回退：找当日目录里同前缀文件
    d = f'{DAILY_DIR}/{date_str}'
    if os.path.isdir(d):
        pref = '晨报' if kind == 'morning' else '复盘'
        for f in sorted(os.listdir(d)):
            if f.startswith(pref) and f.endswith('.md'):
                return os.path.join(d, f)
    return None


def _load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(st):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, 'w') as f:
        json.dump(st, f, indent=2, ensure_ascii=False)


def push(kind, path, date_str, force=False, dry_run=False, if_not_pushed=False):
    with open(path, encoding='utf-8') as f:
        text = f.read()

    h = hashlib.md5(text.encode('utf-8')).hexdigest()
    state = _load_state()
    key = f'{date_str}_{kind}'
    prev = state.get(key, {})
    if if_not_pushed:
        # 兜底模式：只要该日期+类型从未成功推送过，就补推一次（不看 hash）。
        # 用于「子 agent 忘了调脚本」的场景，避免报告内容后续被追加导致 hash 变化而重复推。
        if prev.get('status') == 'ok':
            print(f'⏭️ {kind} {date_str} 此前已成功推送，兜底跳过')
            return 0
    elif not force and prev.get('hash') == h and prev.get('status') == 'ok':
        print(f'⏭️ {kind} {date_str} 已推送过相同内容（hash={h[:8]}），跳过')
        return 0

    msg = build_message(kind, text, path, date_str)
    print('--- 推送内容预览 ---')
    print(msg)
    print('--- 预览结束 ---')

    if dry_run:
        print('🧪 DRY-RUN，未实际发送')
        return 0

    try:
        resp = send_text(msg)
    except Exception as e:
        state[key] = {'hash': h, 'status': 'failed', 'error': str(e),
                      'at': datetime.now().isoformat(), 'path': path}
        _save_state(state)
        print(f'⚠️ 推送异常: {e}')
        return 1

    ok = is_ok(resp)
    state[key] = {'hash': h, 'status': 'ok' if ok else 'failed',
                  'error': None if ok else resp,
                  'at': datetime.now().isoformat(), 'path': path}
    _save_state(state)
    if ok:
        print(f'✅ {kind} {date_str} 推送成功')
        return 0
    print(f'⚠️ {kind} {date_str} 推送失败: {resp}')
    return 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--type', required=True, choices=['morning', 'afternoon', 'both'])
    ap.add_argument('--date', default=None, help='YYYY-MM-DD，默认今天')
    ap.add_argument('--file', default=None, help='指定报告路径（覆盖自动查找）')
    ap.add_argument('--force', action='store_true', help='强制重推（忽略去重状态）')
    ap.add_argument('--dry-run', action='store_true', help='只打印不真发飞书')
    ap.add_argument('--if-not-pushed', action='store_true',
                    help='兜底模式：该日期+类型从未成功推送过才推（不看内容 hash）')
    args = ap.parse_args()

    date_str = args.date or datetime.now().strftime('%Y-%m-%d')
    kinds = ['morning', 'afternoon'] if args.type == 'both' else [args.type]

    rc = 0
    for k in kinds:
        path = args.file if (args.file and len(kinds) == 1) else find_report(k, date_str)
        if not path:
            print(f'⚠️ 未找到 {k} 报告（{date_str}），跳过')
            rc = 1
            continue
        print(f'=== {k} | {path} ===')
        rc |= push(k, path, date_str, force=args.force, dry_run=args.dry_run,
                   if_not_pushed=args.if_not_pushed)
    return rc


if __name__ == '__main__':
    sys.exit(main())
