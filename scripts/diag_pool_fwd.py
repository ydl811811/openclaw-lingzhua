#!/usr/bin/env python3
# REF_ 作废：依赖已隔离的旧 0.30 引擎（裁决062 ②，2026-12-20）
# -*- coding: utf-8 -*-
"""诊断：池子里随便买、持有 N 天，平均赚多少？（判断是买点问题还是池子问题）"""
import os, sys, time
from datetime import datetime, timedelta
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_gate0_v16 as G
import backtest_v16_funnel_v2 as V2

year = sys.argv[1] if len(sys.argv) > 1 else "2017"
start, end = year + "0101", year + "1231"
win_from = (datetime.strptime(start, "%Y%m%d") - timedelta(days=120)).strftime("%Y%m%d")
G.LOAD_DATE_FROM, G.LOAD_DATE_TO = win_from, end

market = G.load_market()
raw = {k: {kk: (vv.copy() if hasattr(vv, "copy") else vv) for kk, vv in v.items()} for k, v in market.items()}
G.apply_adjust(market, G.load_adj())
db = V2.load_daily_basic(win_from, end)
sb = V2.load_stock_basic()
idxmap = {c: {d: i for i, d in enumerate(m["dates"])} for c, m in market.items()}
ridx = {c: {d: i for i, d in enumerate(m["dates"])} for c, m in raw.items()}
for c, m in raw.items():
    cc = np.asarray(m["c"], float); pc = np.roll(cc, 1); pc[0] = cc[0]
    m["pct_chg"] = np.where(pc > 0, (cc - pc) / pc * 100, 0.0)
sym2code = {c.split(".")[0]: c for c in raw}
dates = sorted({d for m in market.values() for d in m["dates"] if start <= d <= end})

rows = []
for di, d in enumerate(dates):
    if di % 20: continue
    pool = V2.funnel_score_for_date(d, raw, ridx, db, sb, sym2code)
    for code in pool:
        i = idxmap.get(code, {}).get(d)
        if i is None or i + 15 >= len(market[code]["c"]): continue
        c0 = float(market[code]["c"][i]); c1 = float(market[code]["c"][i + 15])
        if c0 <= 0: continue
        rows.append((c1 / c0 - 1) * 100)

a = np.array(rows)
print("%s 池子随机买入持有15日：样本 %d 笔 | 均值 %+.2f%% | 中位 %+.2f%% | 正收益占比 %.1f%%"
      % (year, len(a), a.mean(), np.median(a), (a > 0).mean() * 100))
