#!/usr/bin/env python3
"""收盘复盘渲染器 —— 把确定性部分（表格/数字）直接写进报告文件。
模型只需补 2-3 段判断文字，不需要输出长文本工具参数。

用法:
  python3 scripts/render_review.py 2026-12-04 1522
产出:
  a_stock_plan/daily/<date>/post_market_review.md  (确定性部分已填好，留 ## JUDGMENT 占位)
"""
import sys, json, os, datetime as dt

WS = '/vol2/YDL/.openclaw/workspace'
NAMES = {'000001':'上证','399001':'深成','399006':'创业板','000688':'科创50',
         '000300':'沪深300','000905':'中证500','000852':'中证1000'}
ORDER = ['000001','399001','399006','000688','000300','000905','000852']

def main():
    date = sys.argv[1] if len(sys.argv) > 1 else dt.datetime.now().strftime('%Y-%m-%d')
    tag = sys.argv[2] if len(sys.argv) > 2 else None
    d = f'{WS}/a_stock_plan/daily/{date}'

    if tag:
        snap = f'{d}/close_snapshot_{tag}.json'
    else:
        cands = sorted([f for f in os.listdir(d) if f.startswith('close_snapshot_')], reverse=True)
        snap = f'{d}/{cands[0]}' if cands else None
    if not snap or not os.path.exists(snap):
        print(f'MISSING snapshot in {d}'); return 1

    s = json.load(open(snap, encoding='utf-8'))
    idx = s['indexes']
    prev_snap = f'{d}/snapshot_1305_for_compare.json'
    prev = json.load(open(prev_snap, encoding='utf-8')) if os.path.exists(prev_snap) else None

    L = []
    L.append(f'# {date} 收盘复盘\n')
    L.append(f'> 数据快照：{s["snapshot_at"]} · 源：同花顺 iFinD')
    L.append(f'> 快照文件：`{os.path.relpath(snap, WS)}`（{os.path.getsize(snap)}B）\n')
    L.append('<!-- 本文件由 scripts/render_review.py 自动生成确定性部分；## 判断 段由模型补充 -->\n')

    L.append('## 一、指数收盘\n')
    L.append('| 指数 | 收盘 | 涨跌 | 振幅 | 成交额 | 收在最低? |')
    L.append('|---|---|---|---|---|---|')
    for k in ORDER:
        v = idx.get(k)
        if not v: continue
        gap = (v['price']/v['low']-1)*100 if v.get('low') else None
        at_low = '**✅ close==low**' if gap is not None and gap < 0.02 else (f'距低点 +{gap:.1f}%' if gap is not None else '-')
        L.append(f'| {NAMES[k]} | {v["price"]:.2f} | **{v["pct"]:+.2f}%** | {v["amp_pct"]}% | {v["turnover_yi"]}亿 | {at_low} |')
    L.append(f'\n**两市合计 {s["two_market_turnover_yi"]:.0f} 亿**（沪 {idx["000001"]["turnover_yi"]:.0f} + 深 {idx["399001"]["turnover_yi"]:.0f}）\n')

    L.append('### 市值梯队（跌幅随市值递减即结构性，非系统性）\n')
    ranked = sorted([(NAMES[k], idx[k]['pct']) for k in ORDER if k in idx], key=lambda x: x[1])
    L.append('最弱→最强：' + ' → '.join(f'{n} {p:+.2f}%' for n, p in ranked) + '\n')

    if prev:
        L.append('### 与午间快照对比\n')
        L.append(f'| 指数 | 午间({prev["snapshot_at"][11:16]}) | 收盘 | 变化 |')
        L.append('|---|---|---|---|')
        for k in ORDER:
            a, b = prev['indexes'].get(k), idx.get(k)
            if not a or not b: continue
            L.append(f'| {NAMES[k]} | {a["pct"]:+.2f}% | {b["pct"]:+.2f}% | **{b["pct"]-a["pct"]:+.2f}pp** |')
        L.append(f'\n涨跌停：午间 {prev["limit_up_count"]}/{prev["limit_down_count"]} → 收盘 {s["limit_up_count"]}/{s["limit_down_count"]}')
        L.append(f'封单总额：午间 {prev["limit_up_seal_total_yi"]}亿 → 收盘 {s["limit_up_seal_total_yi"]}亿'
                 f'（**{(s["limit_up_seal_total_yi"]/prev["limit_up_seal_total_yi"]-1)*100:+.1f}%**）\n')

    L.append('## 二、情绪面\n')
    L.append('| 指标 | 值 |')
    L.append('|---|---|')
    L.append(f'| 涨停 / 跌停 | **{s["limit_up_count"]} / {s["limit_down_count"]}** |')
    L.append(f'| 涨停封单总额 | {s["limit_up_seal_total_yi"]}亿 |')
    L.append(f'| 连板结构 | {" · ".join(f"{k}{v}" for k,v in (s.get("limit_up_boards") or {}).items())} |')
    L.append(f'| 封板时间 | {" · ".join(f"{k}{v}" for k,v in sorted((s.get("limit_up_time_dist") or {}).items()))} |')
    L.append('')
    L.append('**封单前 6：**\n')
    for it in (s.get('limit_up_top_seal') or [])[:6]:
        L.append(f'- {it["name"]}（{it["board"]}）{it["seal_yi"]}亿 — {it["reason"]}')
    L.append('')
    if s.get('limit_down_names'):
        L.append('**跌停名单：**\n')
        L.append('、'.join(s['limit_down_names'][:15]))
        L.append('')

    L.append('## 三、持仓 512690\n')
    h = s.get('holding_512690') or {}
    pos_path = f'{WS}/a_stock_plan/simulated/positions.json'
    pos = {}
    if os.path.exists(pos_path):
        pj = json.load(open(pos_path, encoding='utf-8'))
        for p in pj.get('positions') or []:
            if p.get('code') == '512690': pos = p
    if h.get('price'):
        cost = pos.get('cost', 0.41)
        sl = pos.get('stop_loss', 0.415)
        L.append('| 项 | 值 |')
        L.append('|---|---|')
        L.append(f'| 收盘 | **{h["price"]}** |')
        L.append(f'| 涨跌 | **{h["pct"]:+.2f}%** |')
        L.append(f'| 日内 | 开 {h["open"]} / 高 {h["high"]} / 低 {h["low"]} |')
        L.append(f'| 成本 | {cost} |')
        L.append(f'| 浮盈 | **{(h["price"]/cost-1)*100:+.2f}%** |')
        L.append(f'| 止损 {sl} | 距现价 **{(sl/h["price"]-1)*100:+.2f}%** |')
        L.append(f'| 止盈模式 | `{pos.get("take_profit_auto","?")}` + tp_done={pos.get("tp_done")} |')
        L.append('')

    L.append('## 判断\n')
    L.append('<!-- JUDGMENT-PLACEHOLDER -->')
    L.append('')
    L.append('## 明日关注\n')
    L.append('<!-- WATCH-PLACEHOLDER -->')
    L.append('')
    L.append(f'<!-- rendered: {dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")} · data: {os.path.basename(snap)} -->')

    out = f'{d}/post_market_review.md'
    open(out, 'w', encoding='utf-8').write('\n'.join(L))
    print(f'[RENDERED] {out}  {os.path.getsize(out)}B  {len(L)} lines')
    print(f'[PENDING] ## 判断 与 ## 明日关注 两处占位待补')
    return 0

if __name__ == '__main__':
    sys.exit(main())
