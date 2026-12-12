#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 trades csv 提取某年按代码汇总的前5大个股净盈亏。"""
import csv, collections, sys, os

def main():
    year = sys.argv[1] if len(sys.argv) > 1 else "2019"
    base = sys.argv[2] if len(sys.argv) > 2 else \
        "/vol2/YDL/.openclaw/workspace/a_stock_plan/backtest/r8c_evidence/r8c_2019"
    seg = f"{year}0101_{year}1231"
    fp = os.path.join(base, f"trades_{seg}.csv")
    rows = list(csv.DictReader(open(fp)))
    pnl = collections.defaultdict(float)
    cnt = collections.Counter()
    for r in rows:
        code = r.get("code", "")
        pnl[code] += float(r.get("net_pnl") or 0)
        cnt[code] += 1
    top = sorted(pnl.items(), key=lambda x: -x[1])[:5]
    print(f"{year} 前5大个股净盈亏（按code汇总net_pnl）：")
    for i, (code, v) in enumerate(top, 1):
        print(f"  {i}. {code}: {v:+,.2f} 元 ({cnt[code]}笔)")
    print(f"  合计 top5 净盈亏 = {sum(v for _, v in top):+,.2f} 元")
    print(f"  全年回合数 = {len(rows)}")

if __name__ == "__main__":
    main()
