#!/usr/bin/env python3
# REF_ 作废：依赖已隔离的旧 0.30 引擎（裁决062 ②，2026-12-20）
# -*- coding: utf-8 -*-
"""基准诊断：TP-3 长持池「不择时、等权买一篮子」能拿多少？（无费用，纯指数口径）
三种口径：日再平衡 / 月再平衡 / 年初买入持有到年末。
池子定义直接 import 自 backtest_tp3_hold.pool_alt，保证与 TP-3 完全一致。
"""
import os, sys
from datetime import datetime, timedelta
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_gate0_v16 as G
import backtest_v16_funnel_v2 as V2
from backtest_tp3_hold import pool_alt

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
ridx = {c: {d: i for i, d in enumerate(m["dates"])} for c, m in raw.items()}
for c, m in raw.items():
    cc = np.asarray(m["c"], float); pc = np.roll(cc, 1); pc[0] = cc[0]
    m["pct_chg"] = np.where(pc > 0, (cc - pc) / pc * 100, 0.0)
sym2code = {c.split(".")[0]: c for c in raw}
dates = sorted({d for m in market.values() for d in m["dates"] if start <= d <= end})

pool_cache = {}
def pool_of(d):
    if d not in pool_cache:
        pool_cache[d] = pool_alt(d, raw, ridx, db, sb, sym2code)
    return pool_cache[d]

def ret_of(code, d):
    i = idxmap.get(code, {}).get(d)
    if i is None or i == 0:
        return None
    c0 = float(market[code]["c"][i - 1]); c1 = float(market[code]["c"][i])
    if c0 <= 0:
        return None
    return c1 / c0 - 1

def run(mode):
    nav = 1.0
    navs = [1.0]
    hold = set()
    prev = None
    sizes = []
    for d in dates:
        if mode == "daily":
            hold = pool_of(d)
        elif mode == "monthly":
            if prev is None or prev[:6] != d[:6]:
                hold = pool_of(prev) if prev else pool_of(d)
        else:  # yearly
            if prev is None:
                hold = pool_of(d)
        rs = [r for r in (ret_of(c, d) for c in hold) if r is not None]
        if rs:
            nav *= (1 + float(np.mean(rs)))
        navs.append(nav)
        sizes.append(len(hold))
        prev = d
    a = np.array(navs)
    peak = np.maximum.accumulate(a)
    return (nav - 1) * 100, float(np.min(a / peak - 1) * 100), float(np.mean(sizes))

print("%s TP-3长持池 不择时等权（无费用）" % year)
for mode, label in (("daily", "日再平衡"), ("monthly", "月再平衡"), ("yearly", "年初买入持有")):
    r, mdd, sz = run(mode)
    print("  %-8s 收益 %+.2f%% | MDD %.2f%% | 平均持有 %d 只" % (label, r, mdd, sz))
