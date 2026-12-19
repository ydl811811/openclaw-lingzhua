#!/usr/bin/env python3
# REF_ 作废：依赖已隔离的旧 0.30 引擎（裁决062 ②，2026-12-20）
"""入场 edge 隔离实验：把出场规则全部拿掉，只测「三形态选股」本身有没有 edge。

做法：
  1. 用同一套 C2 三形态选股，产生候选
  2. 次日开盘买入，固定持有 N 天（不看任何出场信号），到期按收盘卖出
  3. 对照基准：同期全市场等权平均次日开盘→N日收益、沪深300 同期收益

这能把「选股没 edge」和「出场规则吃掉了 edge」彻底分开。
"""
import os
import sys
import json
import time
import argparse
from collections import defaultdict

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_gate0 as bt

WORKSPACE = "/vol2/YDL/.openclaw/workspace"


def run_hold(market, dates, capital=50000.0, hold_days=20, max_pos=5,
             price_min=5.0, price_max=100.0, amt_min_yi=0.5, verbose=False,
             use_shape=True):
    shapes = {c: bt.shape_signals(m) for c, m in market.items()}
    idxmap = {c: {d: i for i, d in enumerate(m["dates"])} for c, m in market.items()}
    all_dates = list(dates)
    di_of = {d: i for i, d in enumerate(all_dates)}

    entries = []          # (code, buy_date, buy_px, shares)
    cash = capital
    positions = []
    trades = []

    for di, date in enumerate(all_dates):
        # 到期卖出
        still = []
        for p in positions:
            if di - p["di"] >= hold_days:
                m = market[p["code"]]
                i = idxmap[p["code"]].get(date)
                if i is None:
                    still.append(p); continue
                px = m["c"][i]
                amt = p["shares"] * px
                fee = max(amt * bt.FEE_RATE, bt.MIN_FEE) + amt * bt.STAMP_TAX
                pnl = (px - p["cost"]) * p["shares"] - fee
                cash += amt - fee
                trades.append({"code": p["code"], "date": date, "pnl": pnl,
                               "ret": (px / p["cost"] - 1) * 100, "cost": p["cost"],
                               "px": px, "shares": p["shares"], "hold": di - p["di"]})
            else:
                still.append(p)
        positions = still

        # 买入（昨日收盘信号 → 今日开盘）
        if len(positions) < max_pos and cash > capital * 0.1:
            for p in list(positions):
                pass
            # 先处理昨日待买
            for pd_ in getattr(run_hold, "_pend", []):
                if len(positions) >= max_pos:
                    break
                m = market.get(pd_["code"])
                if m is None:
                    continue
                i = idxmap[pd_["code"]].get(date)
                if i is None:
                    continue
                px = m["o"][i]
                if px <= 0:
                    continue
                shares = int((capital * 0.25) / px / 100) * 100
                if shares < 100:
                    continue
                amt = shares * px
                fee = max(amt * bt.FEE_RATE, bt.MIN_FEE)
                if amt + fee > cash:
                    continue
                cash -= amt + fee
                positions.append({"code": pd_["code"], "shares": shares, "cost": px, "di": di})
            run_hold._pend = []

        # 生成明日候选
        run_hold._pend = []
        if len(positions) < max_pos:
            cands = []
            for code, m in market.items():
                if len(cands) >= max_pos - len(positions):
                    break
                if any(q["code"] == code for q in positions):
                    continue
                i = idxmap[code].get(date)
                if i is None or i < 25:
                    continue
                if use_shape and not shapes[code][i]:
                    continue
                c = m["c"][i]
                if not (price_min <= c <= price_max):
                    continue
                if m["amt"][i] / 1e5 < amt_min_yi:
                    continue
                cands.append({"code": code, "ref": c})
            run_hold._pend = cands

    return trades, cash


def bench_equal_weight(market, dates, hold_days=20, lo="20160101", hi="20181231"):
    """基准：全市场等权（每只等额），次日开盘买、hold_days 天后收盘卖，取全部交易均值"""
    idxmap = {c: {d: i for i, d in enumerate(m["dates"])} for c, m in market.items()}
    rets = []
    for code, m in market.items():
        ds = [d for d in m["dates"] if lo <= d <= hi]
        for k in range(0, len(ds) - hold_days, 21):   # 每 21 天抽样一次，避免重叠
            d0, d1 = ds[k], ds[k + hold_days]
            i0 = idxmap[code].get(d0); i1 = idxmap[code].get(d1)
            if i0 is None or i1 is None:
                continue
            o0 = m["o"][i0]; c1 = m["c"][i1]
            if o0 <= 0:
                continue
            r = (c1 / o0 - 1) * 100
            fee = (bt.FEE_RATE * 2 + bt.STAMP_TAX) * 100
            rets.append(r - fee)
    return np.array(rets)


def bench_index(lo="20160101", hi="20181231"):
    idx = bt.load_index()
    ds = sorted(d for d in idx if lo <= d <= hi)
    if len(ds) < 2:
        return None
    return (idx[ds[-1]] / idx[ds[0]] - 1) * 100


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20160101")
    ap.add_argument("--end", default="20181231")
    ap.add_argument("--capital", type=float, default=50000.0)
    ap.add_argument("--hold", type=int, default=20)
    ap.add_argument("--max-pos", type=int, default=5)
    ap.add_argument("--no-shape", action="store_true", help="消融：只用价量过滤，不做三形态")
    args = ap.parse_args()

    m = bt.load_market()
    adj = bt.load_adj()
    n_adj = bt.apply_adjust(m, adj)
    print(f"前复权 {n_adj}/{len(m)} 只", flush=True)
    ds = sorted({d for x in m.values() for d in x["dates"]})
    ds = [d for d in ds if args.start <= d <= args.end]
    print(f"区间 {ds[0]} → {ds[-1]}（{len(ds)} 交易日）", flush=True)

    t = time.time()
    trades, cash = run_hold(m, ds, capital=args.capital, hold_days=args.hold,
                             max_pos=args.max_pos, use_shape=not args.no_shape)
    print(f"策略（只买不卖，固定持有 {args.hold} 天）用时 {time.time()-t:.0f}s")

    if not trades:
        print("无成交")
        return 1
    pnls = np.array([t2["pnl"] for t2 in trades])
    rets = np.array([t2["ret"] for t2 in trades])
    wins = pnls[pnls > 0]
    losses = pnls[pnls <= 0]
    print(f"\n=== 入场 edge（无出场规则，持有 {args.hold} 天）===")
    print(f"成交 {len(trades)} 笔")
    print(f"胜率 {len(wins)/len(pnls)*100:.2f}%")
    print(f"单笔收益率 均值 {rets.mean():+.3f}%  中位 {np.median(rets):+.3f}%  "
          f"标准差 {rets.std():.2f}%")
    print(f"单笔净盈亏 均值 ¥{pnls.mean():+,.2f}  毛均值 ¥"
          f"{np.mean([(t2['px']-t2['cost'])*t2['shares'] for t2 in trades]):+,.2f}")
    if len(losses):
        print(f"均盈 ¥{wins.mean():,.2f}｜均亏 ¥{losses.mean():,.2f}｜盈亏比 "
              f"{abs(wins.mean()/losses.mean()):.3f}")
    # 年化期望（粗略）
    print(f"→ 毛期望/笔 = {rets.mean():+.3f}%  "
          f"{'【有 edge】' if rets.mean()>0 else '【无 edge（选股本身不赚钱）】'}")
    print(f"→ 消融模式: {'关掉三形态（仅价量过滤）' if args.no_shape else '开三形态'}")

    print("\n=== 基准 ===")
    bw = bench_equal_weight(m, ds, hold_days=args.hold, lo=args.start, hi=args.end)
    print(f"全市场等权（同期抽样 {len(bw)} 次）：单笔均值 {bw.mean():+.3f}%  "
          f"中位 {np.median(bw):+.3f}%  胜率 {(bw>0).mean()*100:.2f}%")
    bi = bench_index(args.start, args.end)
    if bi is not None:
        print(f"沪深300 同期：{bi:+.2f}%")
    print(f"\n策略 vs 等权基准：{rets.mean()-bw.mean():+.3f}% / 笔")

    out = f"{WORKSPACE}/a_stock_plan/backtest/entry_edge_{args.start}_{args.end}_h{args.hold}.json"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"start": args.start, "end": args.end, "hold_days": args.hold,
                   "n": len(trades), "mean_ret_pct": float(rets.mean()),
                   "median_ret_pct": float(np.median(rets)),
                   "std_pct": float(rets.std()),
                   "win_rate_pct": float(len(wins) / len(pnls) * 100),
                   "equal_weight_mean_pct": float(bw.mean()),
                   "index_ret_pct": bi,
                   "trades": trades}, f, ensure_ascii=False)
    print(f"✅ 已存：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
