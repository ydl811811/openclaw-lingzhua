#!/usr/bin/env python3
# REF_ 作废：依赖已隔离的旧 0.30 引擎（裁决062 ②，2026-12-20）
"""逐年入场 edge 对比：把「选股 edge」和「出场规则」分开，按年出具。

对每年做两件事：
  A. 入场 edge：只用三形态选股 + 固定持有 N 天（无出场规则）→ 测选股本身
  B. 完整策略：含出场阶梯 → 看出场规则是放大还是吃掉 edge

外加基准：全市场等权同期、沪深300 同期。
"""
import os
import sys
import json
import time
import argparse

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_gate0 as bt
import backtest_entry_edge as ee

WORKSPACE = "/vol2/YDL/.openclaw/workspace"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", default="2016,2017,2018,2019")
    ap.add_argument("--hold", type=int, default=20)
    ap.add_argument("--capital", type=float, default=50000.0)
    ap.add_argument("--min-coverage", type=int, default=200)
    args = ap.parse_args()

    m = bt.load_market()
    adj = bt.load_adj()
    n_adj = bt.apply_adjust(m, adj)
    print(f"前复权 {n_adj}/{len(m)} 只\n", flush=True)
    ds_all = sorted({d for x in m.values() for d in x["dates"]})

    # 每年覆盖天数
    cov = {}
    for d in ds_all:
        cov[d[:4]] = cov.get(d[:4], 0) + 1

    idx = bt.load_index()
    idx_ds = sorted(idx)

    rows = []
    for y in args.years.split(","):
        y = y.strip()
        if cov.get(y, 0) < args.min_coverage:
            print(f"⚠️ {y} 覆盖 {cov.get(y,0)} 天 < {args.min_coverage}，跳过", flush=True)
            continue
        lo, hi = f"{y}0101", f"{y}1231"
        ds = [d for d in ds_all if lo <= d <= hi]

        # A. 入场 edge
        trades, _ = ee.run_hold(m, ds, capital=args.capital, hold_days=args.hold,
                                max_pos=5, use_shape=True)
        if not trades:
            continue
        rets = np.array([t["ret"] for t in trades])
        bw = ee.bench_equal_weight(m, ds, hold_days=args.hold, lo=lo, hi=hi)
        iidx = [d for d in idx_ds if lo <= d <= hi]
        ir = (idx[iidx[-1]] / idx[iidx[0]] - 1) * 100 if len(iidx) > 1 else None

        # B. 完整策略
        r = bt.run(m, ds_all, capital=args.capital, variant="base", start=lo, end=hi,
                   log_every=100000, verbose=False)

        rows.append({
            "year": y, "days": len(ds), "n": len(trades),
            "edge_mean_pct": float(rets.mean()), "edge_med_pct": float(np.median(rets)),
            "edge_win": float((rets > 0).mean() * 100),
            "ew_mean_pct": float(bw.mean()), "ew_win": float((bw > 0).mean() * 100),
            "alpha_vs_ew": float(rets.mean() - bw.mean()),
            "index_pct": ir,
            "full_ret_pct": float(r["return_pct"]), "full_mdd": float(r["mdd_pct"]),
            "full_trades": r["trades"], "full_win": float(r["win_rate"]),
            "full_pf": float(r["profit_factor"]),
        })
        print(f"✅ {y} 完成（{len(ds)} 天，{len(trades)} 笔）", flush=True)

    print("\n" + "=" * 108)
    print("逐年对比：入场 edge（无出场规则） vs 完整策略（含出场阶梯） vs 基准")
    print("=" * 108)
    print(f"{'年份':<7}{'入场edge/笔':>12}{'等权/笔':>10}{'超额/笔':>10}{'edge胜率':>9}"
          f"{'沪深300':>10}{'完整策略':>10}{'回撤':>8}{'交易':>6}{'胜率':>7}{'盈亏比':>8}")
    for r_ in rows:
        print(f"{r_['year']:<7}{r_['edge_mean_pct']:>+11.3f}%{r_['ew_mean_pct']:>+9.3f}%"
              f"{r_['alpha_vs_ew']:>+9.3f}%{r_['edge_win']:>8.1f}%"
              f"{(f'{r_[chr(105)+chr(110)+chr(100)+chr(101)+chr(120)+chr(95)+chr(112)+chr(99)+chr(116)]:+.1f}%' if r_['index_pct'] is not None else 'n/a'):>10}"
              f"{r_['full_ret_pct']:>+9.2f}%{r_['full_mdd']:>7.2f}%{r_['full_trades']:>6}"
              f"{r_['full_win']:>6.1f}%{r_['full_pf']:>8.3f}")
    print("=" * 108)

    out = f"{WORKSPACE}/a_stock_plan/backtest/yearly_edge_vs_full.json"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print(f"✅ 已存：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
