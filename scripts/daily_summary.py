#!/usr/bin/env python3
"""盘面摘要器 —— 只输出 ≤10 行关键结论，详细数据留磁盘。
用法: python3 scripts/daily_summary.py [YYYY-MM-DD] [HHMM]
输出设计原则：stdout 绝不打印原始 JSON，只 print 摘要行。
"""
import sys, json, os, datetime as dt

WS = '/vol2/YDL/.openclaw/workspace'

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
        print(f'MISSING snapshot in {d}')
        return 1

    s = json.load(open(snap, encoding='utf-8'))
    idx = s['indexes']
    names = {'000001':'上证','399001':'深成','399006':'创业板','000688':'科创50',
             '000300':'沪深300','000905':'中证500','000852':'中证1000'}

    print(f'[SNAPSHOT] {s["snapshot_at"]}  file={os.path.basename(snap)}  {os.path.getsize(snap)}B')
    line = '  '.join(f'{names.get(k,k)} {v["pct"]:+.2f}%' for k, v in idx.items())
    print(f'[INDEX] {line}')
    print(f'[TURNOVER] 两市 {s["two_market_turnover_yi"]:.0f}亿')
    print(f'[SENTIMENT] 涨停 {s["limit_up_count"]} / 跌停 {s["limit_down_count"]} / 封单 {s["limit_up_seal_total_yi"]:.1f}亿')
    b = s.get('limit_up_boards') or {}
    print(f'[BOARDS] ' + ' '.join(f'{k}{v}' for k, v in b.items()))
    t = s.get('limit_up_time_dist') or {}
    print(f'[SEAL_TIME] ' + ' '.join(f'{k}{v}' for k, v in sorted(t.items())))
    top = s.get('limit_up_top_seal') or []
    if top:
        print(f'[TOP_SEAL] ' + ' '.join(f'{x["name"]}{x["seal_yi"]:.2f}亿' for x in top[:3]))
    h = s.get('holding_512690') or {}
    if h.get('price'):
        print(f'[HOLDING] 512690 {h["price"]} ({h["pct"]:+.2f}%) 日内 {h["low"]}-{h["high"]}')
    print(f'[DATA] 详细数据见 {snap}')
    return 0

if __name__ == '__main__':
    sys.exit(main())
