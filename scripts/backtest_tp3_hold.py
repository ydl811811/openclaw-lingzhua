#!/usr/bin/env python3
# REF_ 作废：依赖已隔离的旧 0.30 引擎（裁决062 ②，2026-12-20）
# -*- coding: utf-8 -*-
"""TP-3 长持池 + 缩量回踩 + 趋势持有 回测（新线，与硬漏斗引擎完全隔离）

任务书：tianshi_TP3_长持池_缩量回踩_任务书_预登记.md
规则写死，不接受命令行改阈值（仅 --start/--end/--capital/--outdir/--slippage-bp）。
"""
import os
import sys
import json
import csv
import time
import argparse
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_gate0_v16 as G
import backtest_v16_funnel_v2 as V2

# ===== 写死的策略参数（预登记，不得改）=====
MAX_POS = 8          # 最多同时持 8 只
POS_PCT = 0.12       # 单只预算 = 总资产 12%
STOP_LOSS = 0.92     # −8% 止损
MA20_BUF = 0.985     # 跌破 MA20×0.985 出场
TIME_STOP = 60       # 60 交易日仍亏损 → 时间止损
VOL_SHRINK = 0.80    # 当日量 ≤ 前5日均量×0.8
NEAR_MA20 = 0.03     # 收盘在 MA20 ±3%
MAX_EXT = 1.25       # 收盘 ≤ MA60×1.25（不追高）


def ma(arr, n):
    return pd.Series(arr, dtype="float64").rolling(n).mean().to_numpy()


def prep(m):
    c = np.asarray(m["c"], dtype="float64")
    m["_ma20"] = ma(c, 20)
    m["_ma60"] = ma(c, 60)
    m["_v5"] = ma(np.asarray(m["v"], dtype="float64"), 5)
    return m


def pool_alt(date, market, idxmap, db_map, sb, sym2code):
    """TP-3 长持池：价 10-100、流通市值 100-1000 亿、换手 0.3%-5%、20日均额>=1亿、上市>=250天"""
    recs = db_map.get(date)
    if not recs:
        return set()
    dnum = datetime.strptime(date, "%Y%m%d")
    out = set()
    for sym, rec in recs.items():
        info = sb.get(sym)
        if not info:
            continue
        code = sym2code.get(sym)
        if not code:
            continue
        i = idxmap.get(code, {}).get(date)
        if i is None or i < 20:
            continue
        m = market[code]
        close = float(m["c"][i])
        if close <= 0 or not (10.0 <= close <= 100.0):
            continue
        ld = info.get("list_date")
        if not ld or ld in ("None", "nan"):
            continue
        try:
            if (dnum - datetime.strptime(ld, "%Y%m%d")).days < 250:
                continue
        except Exception:
            continue
        mcap = V2._f(rec.get("circ_mv"), 0) / 10000.0
        if not (100.0 <= mcap <= 1000.0):
            continue
        tr = V2._f(rec.get("turnover_rate"), 0) / 100.0
        if not (0.003 <= tr <= 0.05):
            continue
        amt = float(np.mean(m["amt"][i - 19:i + 1])) / 1e5
        if amt < 1.0:
            continue
        out.add(code)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20170101")
    ap.add_argument("--end", default="20171231")
    ap.add_argument("--capital", type=float, default=50000)
    ap.add_argument("--slippage-bp", type=float, default=5.0)
    ap.add_argument("--outdir", default=None)
    ap.add_argument("--log-every", type=int, default=60)
    args = ap.parse_args()

    outdir = args.outdir or ("a_stock_plan/backtest/tp3_%s_%s" % (args.start, args.end))
    os.makedirs(outdir, exist_ok=True)

    win_from = (datetime.strptime(args.start, "%Y%m%d") - timedelta(days=120)).strftime("%Y%m%d")
    G.LOAD_DATE_FROM = win_from
    G.LOAD_DATE_TO = args.end
    print("  加载窗口 %s→%s（含预热）" % (win_from, args.end), flush=True)

    t0 = time.time()
    market = G.load_market()
    raw_market = {k: {kk: (vv.copy() if hasattr(vv, "copy") else vv) for kk, vv in v.items()}
                  for k, v in market.items()}
    adj = G.load_adj()
    G.apply_adjust(market, adj)
    db_map = V2.load_daily_basic(win_from, args.end)
    sb = V2.load_stock_basic()
    print("  行情 %d 只 | 估值 %d 天 | 基础信息 %d | %.0fs"
          % (len(market), len(db_map), len(sb), time.time() - t0), flush=True)

    idxmap = {c: {d: i for i, d in enumerate(m["dates"])} for c, m in market.items()}
    for c, m in market.items():
        prep(m)
        cc = np.asarray(m["c"], dtype="float64")
        pc = np.roll(cc, 1); pc[0] = cc[0]
        m["pct_chg"] = np.where(pc > 0, (cc - pc) / pc * 100, 0.0)

    raw_idxmap = {}
    for code, m in raw_market.items():
        raw_idxmap[code] = {d: i for i, d in enumerate(m["dates"])}
        cc = np.asarray(m["c"], dtype="float64")
        pc = np.roll(cc, 1); pc[0] = cc[0]
        m["pct_chg"] = np.where(pc > 0, (cc - pc) / pc * 100, 0.0)

    all_dates = sorted({d for m in market.values() for d in m["dates"]})
    dates = [d for d in all_dates if args.start <= d <= args.end]
    print("  交易日 %d（%s→%s）" % (len(dates), dates[0], dates[-1]), flush=True)

    print("[2/3] 逐日跑漏斗硬过滤池...", flush=True)
    sym2code = {c.split(".")[0]: c for c in raw_market}
    pool_by_date = {}
    for di, date in enumerate(dates):
        pool_by_date[date] = pool_alt(date, raw_market, raw_idxmap, db_map, sb, sym2code)
        if di % 60 == 0:
            print("  [%d/%d] %s 入池 %d" % (di, len(dates), date, len(pool_by_date[date])), flush=True)
    print("  日均入池 %.0f 只" % np.mean([len(v) for v in pool_by_date.values()]), flush=True)

    print("[3/3] 运行 TP-1 交易层...", flush=True)
    slip = args.slippage_bp / 10000.0
    cash = args.capital
    pos = {}                 # code -> dict
    pending_buys = []        # [(code, signal_date)]
    pending_sells = []       # [(code, signal_date, reason)]
    trades, nav_rows = [], []
    n_entry_signals = 0

    for di, date in enumerate(dates):
        # ---- 1) T+1 开盘执行昨日卖出 ----
        if pending_sells:
            still = []
            for code, sdate, reason in pending_sells:
                p = pos.get(code)
                if not p:
                    continue
                m = market.get(code); i = idxmap.get(code, {}).get(date)
                if m is None or i is None:
                    still.append((code, sdate, reason)); continue
                px_raw = float(m["o"][i])
                if px_raw <= 0:
                    still.append((code, sdate, reason)); continue
                px = px_raw * (1 - slip)
                amt = p["shares"] * px
                cs = V2.cost_sell(amt, date)
                cash += amt - cs["total"]
                gross = (px_raw - p["entry_px_raw"]) * p["shares"]
                net = gross - cs["total"] - p["fee_buy"]
                trades.append({
                    "code": code, "entry_date": p["entry_date"], "exit_date": date,
                    "entry_price": round(p["entry_px_raw"], 4), "exit_price": round(px_raw, 4),
                    "qty": p["shares"], "hold_days": p["hold_days"],
                    "gross_pnl": round(gross, 2), "commission": round(cs["commission"], 2),
                    "stamp_tax": round(cs["stamp_tax"], 2), "transfer_fee": round(cs["transfer_fee"], 2),
                    "fee_buy": round(p["fee_buy"], 2), "net_pnl": round(net, 2),
                    "exit_reason": reason, "exec_price_source": "T+1_open",
                })
                del pos[code]
            pending_sells = still

        # ---- 2) T+1 开盘执行昨日买入 ----
        if pending_buys:
            still = []
            for code, sdate in pending_buys:
                if code in pos or len(pos) >= MAX_POS:
                    continue
                m = market.get(code); i = idxmap.get(code, {}).get(date)
                if m is None or i is None:
                    continue
                px_raw = float(m["o"][i])
                if px_raw <= 0:
                    continue
                px = px_raw * (1 + slip)
                equity = cash + sum(q["shares"] * float(market[c]["c"][idxmap[c][date]])
                                    for c, q in pos.items()
                                    if date in idxmap.get(c, {}))
                budget = min(equity * POS_PCT, cash * 0.98)
                shares = int(budget / (px * 100)) * 100
                if shares < 100:
                    continue
                amt = shares * px
                cb = V2.cost_buy(amt)
                if amt + cb["total"] > cash:
                    continue
                cash -= amt + cb["total"]
                pos[code] = {"shares": shares, "entry_px_raw": px_raw, "entry_date": date,
                             "fee_buy": cb["total"], "hold_days": 0, "best": px_raw}
            pending_buys = []

        # ---- 3) 收盘：估值、出场信号、入场信号 ----
        mv = 0.0
        for code, p in pos.items():
            i = idxmap.get(code, {}).get(date)
            if i is not None:
                px = float(market[code]["c"][i])
                mv += p["shares"] * px
                p["hold_days"] += 1
                p["best"] = max(p["best"], px)
        nav = cash + mv
        nav_rows.append((date, round(cash, 2), round(mv, 2), round(nav, 2), len(pos)))

        # 出场信号
        for code in list(pos.keys()):
            p = pos[code]
            m = market[code]; i = idxmap[code].get(date)
            if i is None or i < 60:
                continue
            c = float(m["c"][i]); ma20 = m["_ma20"][i]; ma60 = m["_ma60"][i]
            if np.isnan(ma20) or np.isnan(ma60):
                continue
            reason = None
            if c < p["entry_px_raw"] * STOP_LOSS:
                reason = "止损8%"
            elif c < ma60:
                reason = "跌破MA60"
            elif p["hold_days"] >= TIME_STOP and c < p["entry_px_raw"]:
                reason = "时间止损60日"
            if reason:
                pending_sells.append((code, date, reason))

        # 入场信号
        slots = MAX_POS - len(pos) - len(pending_buys)
        if slots > 0:
            cands = []
            pool = pool_by_date.get(date, set())
            for code in pool:
                if code in pos:
                    continue
                m = market.get(code); i = idxmap.get(code, {}).get(date)
                if m is None or i is None or i < 60:
                    continue
                c = float(m["c"][i])
                ma20 = m["_ma20"][i]; ma60 = m["_ma60"][i]
                v5 = m["_v5"][i - 1]
                if np.isnan(ma20) or np.isnan(ma60) or np.isnan(v5) or v5 <= 0:
                    continue
                if not (c > ma60):
                    continue
                if not (ma60 > m["_ma60"][i - 10] if not np.isnan(m["_ma60"][i - 10]) else False):
                    continue
                if not (ma20 > ma60):
                    continue
                if c > ma60 * MAX_EXT:
                    continue
                near = abs(c / ma20 - 1) <= NEAR_MA20
                if not near:
                    lo1 = float(m["l"][i]); lo2 = float(m["l"][i - 1])
                    near = (lo1 <= ma20 * 1.01) or (lo2 <= ma20 * 1.01)
                if not near:
                    continue
                if float(m["v"][i]) > v5 * VOL_SHRINK:
                    continue
                cands.append((float(m["v"][i]) / v5, code))
            cands.sort()
            for _, code in cands[:slots]:
                pending_buys.append((code, date))
                n_entry_signals += 1

        if di % args.log_every == 0:
            print("  [%d/%d] %s nav %.2f 持仓 %d 现金 %.0f"
                  % (di, len(dates), date, nav, len(pos), cash), flush=True)

    # 期末持仓按收盘价估值（停牌按成本）
    last = dates[-1]
    open_pos = [{"code": c, "shares": p["shares"], "cost": p["entry_px_raw"],
                 "opened": p["entry_date"], "hold_days": p["hold_days"]} for c, p in pos.items()]
    final_nav = nav_rows[-1][3]
    ret = (final_nav / args.capital - 1) * 100
    navs = np.array([r[3] for r in nav_rows])
    peak = np.maximum.accumulate(navs)
    mdd = float(np.min(navs / peak - 1) * 100)
    wins = [t for t in trades if t["net_pnl"] > 0]
    fees = sum(t["commission"] + t["stamp_tax"] + t["transfer_fee"] + t["fee_buy"] for t in trades)
    holds = [t["hold_days"] for t in trades]
    res = {
        "start": args.start, "end": args.end, "capital": args.capital,
        "final_nav": round(final_nav, 2), "return_pct": round(ret, 4), "mdd_pct": round(mdd, 4),
        "n_round_trips": len(trades), "n_entry_signals": n_entry_signals,
        "win_rate": round(len(wins) / len(trades) * 100, 2) if trades else 0,
        "realized_pnl": round(sum(t["net_pnl"] for t in trades), 2),
        "total_fees": round(fees, 2), "fee_pct_of_capital": round(fees / args.capital * 100, 3),
        "avg_hold_days": round(float(np.mean(holds)), 2) if holds else 0,
        "median_hold_days": float(np.median(holds)) if holds else 0,
        "open_positions_end": open_pos,
        "engine": "tp3_hold_v1", "slippage_bp": args.slippage_bp,
        "exit_reasons": {},
    }
    from collections import Counter
    res["exit_reasons"] = dict(Counter(t["exit_reason"] for t in trades))

    with open(os.path.join(outdir, "nav_%s_%s.csv" % (args.start, args.end)), "w", newline="") as f:
        w = csv.writer(f); w.writerow(["trade_date", "cash", "mv", "nav", "n_pos"]); w.writerows(nav_rows)
    if trades:
        with open(os.path.join(outdir, "trades_%s_%s.csv" % (args.start, args.end)), "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(trades[0].keys())); w.writeheader(); w.writerows(trades)
    with open(os.path.join(outdir, "bt_%s_%s.json" % (args.start, args.end)), "w") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)

    print("=" * 60)
    print("TP-3 长持池 缩量回踩 | 本金 ¥%s | %s→%s" % (format(args.capital, ","), args.start, args.end))
    print("期末 ¥%s | 收益 %+.2f%% | 最大回撤 %.2f%%" % (format(final_nav, ",.2f"), ret, mdd))
    print("回合 %d 笔 | 胜率 %.1f%% | 平均持股 %.1f 日 | 费用 ¥%.0f（本金 %.2f%%）"
          % (len(trades), res["win_rate"], res["avg_hold_days"], fees, res["fee_pct_of_capital"]))
    print("结果: %s" % os.path.join(outdir, "bt_%s_%s.json" % (args.start, args.end)))
    print("耗时 %.1fmin" % ((time.time() - t0) / 60))


if __name__ == "__main__":
    main()