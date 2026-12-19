#!/usr/bin/env python3
# REF_ 作废：依赖已隔离的旧 0.30 引擎（裁决062 ②，2026-12-20）
# -*- coding: utf-8 -*-
"""诊断：漏斗追涨池 ∩ 强势确认买点 的交集规模"""
import sys, os, copy
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import backtest_v16_funnel as B
import backtest_gate0_v16 as G


def momentum_signals(m):
    """强势确认买点：多头排列 + 站上MA20 + MA20向上 + 放量阳线（可细分突破新高）"""
    n = len(m["c"]); res = np.empty(n, dtype=object); res[:] = None
    c, o, h, l, v = m["c"], m["o"], m["h"], m["l"], m["v"]
    ma5, ma10, ma20, slope20, hi20, vol5 = (
        m["ma5"], m["ma10"], m["ma20"], m["slope20"], m["hi20"], m["vol5"])
    for i in range(25, n):
        if np.isnan(ma20[i]) or np.isnan(ma10[i]) or np.isnan(ma5[i]) \
           or np.isnan(vol5[i - 1]) or np.isnan(hi20[i - 1]) or np.isnan(slope20[i]):
            continue
        rng = (h[i] - l[i]) or 1.0
        body = (c[i] - o[i]) / rng
        vr = v[i] / vol5[i - 1] if vol5[i - 1] > 0 else 0
        bull = ma5[i] > ma10[i] > ma20[i]
        above = c[i] > ma20[i]
        up = slope20[i] > 0
        if bull and above and up and vr >= 1.2 and c[i] > o[i] and body >= 0.3:
            res[i] = "强势确认" if c[i] <= hi20[i - 1] else "突破新高"
    return res


m = G.load_market()
raw = copy.deepcopy(m)
G.apply_adjust(m, G.load_adj())
db = B.load_daily_basic()
sb = B.load_stock_basic()
sym2code = {c.split(".")[0]: c for c in raw}
ridx = {c: {d: i for i, d in enumerate(x["dates"])} for c, x in raw.items()}
for c, x in raw.items():
    cc = x["c"]; pc = np.roll(cc, 1); pc[0] = cc[0]
    x["pct_chg"] = np.where(pc > 0, (cc - pc) / pc * 100, 0)
sh = {c: momentum_signals(x) for c, x in m.items()}
for d in ["20250106", "20250110", "20250115", "20250120", "20250124"]:
    pool = B.funnel_score_for_date(d, raw, ridx, db, sb, sym2code)
    shaped = {c for c, x in m.items() if d in ridx[c] and sh[c][ridx[c][d]]}
    inter = pool & shaped
    print(d, "池", len(pool), "强势", len(shaped), "交集", len(inter), "| 样例", list(inter)[:3])
