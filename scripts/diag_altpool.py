#!/usr/bin/env python3
# REF_ 作废：依赖已隔离的旧 0.30 引擎（裁决062 ②，2026-12-20）
# -*- coding: utf-8 -*-
"""诊断2：换一个“能长持”的池子（低换手、中大市值），随机买持有15日平均赚多少？
A = 长持池（无趋势过滤）；B = 长持池 + 收盘>MA60。
"""
import os, sys
from datetime import datetime, timedelta
import numpy as np
import pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_gate0_v16 as G
import backtest_v16_funnel_v2 as V2

year = sys.argv[1] if len(sys.argv) > 1 else "2017"
start, end = year + "0101", year + "1231"
win_from = (datetime.strptime(start, "%Y%m%d") - timedelta(days=400)).strftime("%Y%m%d")
G.LOAD_DATE_FROM, G.LOAD_DATE_TO = win_from, end

market = G.load_market()
raw = {k: {kk: (vv.copy() if hasattr(vv, "copy") else vv) for kk, vv in v.items()} for k, v in market.items()}
G.apply_adjust(market, G.load_adj())
db = V2.load_daily_basic(win_from, end)
sb = V2.load_stock_basic()
idxmap = {c: {d: i for i, d in enumerate(m["dates"])} for c, m in market.items()}
ma60 = {}
for c, m in market.items():
    ma60[c] = pd.Series(np.asarray(m["c"], float)).rolling(60).mean().to_numpy()
sym2code = {c.split(".")[0]: c for c in raw}
dates = sorted({d for m in market.values() for d in m["dates"] if start <= d <= end})

A, B = [], []
for di, d in enumerate(dates):
    if di % 20:
        continue
    recs = db.get(d) or {}
    for sym, rec in recs.items():
        info = sb.get(sym)
        if not info:
            continue
        code = sym2code.get(sym)
        if not code:
            continue
        i = idxmap.get(code, {}).get(d)
        if i is None or i < 60 or i + 15 >= len(market[code]["c"]):
            continue
        m = market[code]
        close = float(m["c"][i])
        if close <= 0 or not (10 <= close <= 100):
            continue
        try:
            ld = (datetime.strptime(d, "%Y%m%d") - datetime.strptime(info["list_date"], "%Y%m%d")).days
        except Exception:
            continue
        if ld < 250:
            continue
        mcap = V2._f(rec.get("circ_mv"), 0) / 10000.0
        if not (100 <= mcap <= 1000):
            continue
        tr = V2._f(rec.get("turnover_rate"), 0) / 100.0
        if not (0.003 <= tr <= 0.05):
            continue
        amt = float(np.mean(m["amt"][i - 19:i + 1])) / 1e5
        if amt < 1.0:
            continue
        r = (float(m["c"][i + 15]) / close - 1) * 100
        A.append(r)
        if close > ma60[code][i]:
            B.append(r)

for name, arr in (("A 长持池", A), ("B 长持池+MA60", B)):
    a = np.array(arr)
    print("%s %s 15日：样本 %d | 均值 %+.2f%% | 中位 %+.2f%% | 正收益 %.1f%%"
          % (year, name, len(a), a.mean(), np.median(a), (a > 0).mean() * 100))
