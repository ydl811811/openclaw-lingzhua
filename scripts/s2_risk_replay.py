#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
S2 风控层回放 runner —— T-RISK-01「带风控 vs 不带风控」两条净值（正式主循环）

依据：裁决-20261219-055（规格书 v2 PASS / S2 即刻开跑 / 判据覆盖：回撤改善≥5pp 且
      收益代价≤1.0pp/年）、规格书 v2 §7、R10 §七成交口径。
性质：只读 parquet/db；风控层为外挂前置过滤，不改冻结引擎(5c7b989e/2d83ab1b)，
      不碰 ≥2024-12-02；信号用冻结 ref/stop；成交价=T+1开盘×(1±5bp) 全额成交。

口径（裁决-055 钉死）：
  单票 12.5% / 最多 8 只 / 单笔风险 1%；窗口 2016-11-21→2024-11-29；
  MA250 预热至 2017-11-27（预热期只在 MA20/60 判、最严 40%，清仓档不生效）；
  两臂同选股同成交同费率，唯一差异 = 风控开关。

判据（预登记，055 覆盖规格书 10pp/2pp，开跑后不得改）：
  P1 回撤改善 = MDD_without - MDD_with ≥ 5pp
  P2 收益代价 = ann_without - ann_with ≤ 1.0pp/年
  P3 误杀率 = misfire/reduce_events ≤ 20%（规格书保留项，一并报）

用法：
  python3 scripts/s2_risk_replay.py --self-test
  python3 scripts/s2_risk_replay.py --start 2016-11-21 --end 2024-11-29 \
      --outdir reports/t4_risk_s2 --tag v2
  # >5分钟须 setsid+nohup 脱会话启动（裁决029附条件①）
"""
import argparse, json, os, sys, time, hashlib, csv, math, datetime, fcntl
from collections import defaultdict, OrderedDict

import numpy as np
import pandas as pd

ROOT = "/vol2/YDL/.openclaw/workspace"
KLINE = os.path.join(ROOT, "astock_export/kline.parquet")
SIG = os.path.join(ROOT, "astock_export/signals.parquet")
IDX = os.path.join(ROOT, "astock_export/index_kline.parquet")
CASH_DB = "/vol1/1000/YDL/quant/astock/data/etf/etf_10y_fq2.db"

# ============ 冻结参数（规格书 v2 参数总表 + 裁决-055，开跑不改） ============
MA_PERIODS = (20, 60, 250)
TIER_BELOW_MA250, TIER_BELOW_MA60, TIER_BELOW_MA20, TIER_ABOVE_ALL = 0.00, 0.40, 0.70, 1.00
SINGLE_CAP, MAX_POS, PER_TRADE_RISK = 0.125, 8, 0.01
DRAWDOWN_STOP, STOP_DAYS = 0.12, 10
RESTORE_MA250_DAYS, RESTORE_MA60_DAYS, RESTORE_MA20_DAYS = 5, 3, 2
LOT = 100
SLIP = 0.0005
COMM_RATE, COMM_MIN, TRANSFER_RATE = 0.000025, 5.0, 0.00001
STAMP_PRE, STAMP_POST, STAMP_SWITCH = 0.001, 0.0005, "2023-08-28"
MISFIRE_WINDOW, MISFIRE_BASE_LOOKBACK = 20, 60
CAPITAL = 50000.0
GAP_SKIP = 0.07          # 主线 gap>7% 跳过（live_signal 同口径）
MA250_FIRST_VALID = "2017-11-27"
EXCL924_CENTER = "2024-09-24"
EXCL924_HALF = 10
# 预登记判据（055）
P1_PP, P2_PP, P3_RATE = 5.0, 1.0, 0.20
# ========================================================================

_SELF_SHA = None


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def assert_source_unchanged():
    """启动快照源文件字节；写报告前复核，防止中途改动导致绑定失真。"""
    global _SELF_SHA
    b = open(__file__, "rb").read()
    if _SELF_SHA is None:
        _SELF_SHA = hashlib.sha256(b).hexdigest()
    elif hashlib.sha256(b).hexdigest() != _SELF_SHA:
        raise SystemExit("[ABORT] runner 源码在运行中被改动，报告绑定失真，拒绝写件")


def cost_buy(amt):
    return max(amt * COMM_RATE, COMM_MIN) + amt * TRANSFER_RATE


def cost_sell(amt, date):
    stamp = STAMP_PRE if str(date) < STAMP_SWITCH else STAMP_POST
    return max(amt * COMM_RATE, COMM_MIN) + amt * TRANSFER_RATE + amt * stamp


def load_data(verbose=True):
    t = time.time()
    k = pd.read_parquet(KLINE, columns=["symbol", "trade_date", "open", "close"])
    s = pd.read_parquet(SIG)
    i = pd.read_parquet(IDX, columns=["symbol", "trade_date", "open", "close"])
    idx = i[i.symbol == "000300"].sort_values("trade_date").reset_index(drop=True)
    if verbose:
        print(f"[load] kline={len(k)} signals={len(s)} idx000300={len(idx)} ({time.time()-t:.1f}s)", flush=True)
    return k, s, idx


def load_cash_ret(idx_dates, start, end):
    """511880 前复权收盘 → 日收益因子（现金腿，两臂同口径，不单独计费）。"""
    import sqlite3
    con = sqlite3.connect("file:" + CASH_DB + "?mode=ro", uri=True)
    rows = con.execute(
        "SELECT trade_date, close FROM etf_kline WHERE symbol='511880' "
        "AND trade_date>=? AND trade_date<=? ORDER BY trade_date", (start, end)).fetchall()
    con.close()
    px = {d: float(c) for d, c in rows}
    # 按回放日历对齐：无 bar 日沿用前收
    dates = [d for d in idx_dates if start <= d <= end]
    ret = {}
    prev = None
    for d in dates:
        if d in px:
            cur = px[d]
            ret[d] = (cur / prev - 1.0) if prev else 0.0
            prev = cur
        else:
            ret[d] = 0.0
    return ret


def build_ma(idx):
    close = idx.close.values.astype(float)
    dates = list(idx.trade_date.values)
    ma = {w: pd.Series(close).rolling(w).mean().values for w in MA_PERIODS}
    return {d: {"close": float(close[p]), "ma20": float(ma[20][p]) if not np.isnan(ma[20][p]) else None,
                "ma60": float(ma[60][p]) if not np.isnan(ma[60][p]) else None,
                "ma250": float(ma[250][p]) if not np.isnan(ma[250][p]) else None}
           for p, d in enumerate(dates)}


def judge_raw(info):
    """T 日收盘判档（预热期 MA250 不可用→只在 MA20/60 判，最严 40%）。"""
    c = info["close"]
    m20, m60, m250 = info["ma20"], info["ma60"], info["ma250"]
    if m250 is not None and c < m250:
        return TIER_BELOW_MA250, "below_ma250"
    if m60 is not None and c < m60:
        return TIER_BELOW_MA60, "below_ma60"
    if m20 is not None and c < m20:
        return TIER_BELOW_MA20, "below_ma20"
    return TIER_ABOVE_ALL, "above_all"


def build_px(k, start, end):
    """返回 pivot 后的 (open_df, close_df)，index=交易日，columns=_symbol。"""
    kk = k[(k.trade_date >= start) & (k.trade_date <= end)]
    o = kk.pivot(index="trade_date", columns="symbol", values="open").sort_index()
    c = kk.pivot(index="trade_date", columns="symbol", values="close").sort_index()
    return o, c


def build_signals(s, start, end, kind_rank=None):
    """按 (形态优先级, -ref, symbol) 排序；两臂共用同一冻结信号。"""
    if kind_rank is None:
        kind_rank = {"break": 0, "pull": 1, "base": 2}
    ss = s[(s.trade_date >= start) & (s.trade_date <= end)].copy()
    ss["kr"] = ss.kind.map(kind_rank).fillna(9)
    ss = ss.sort_values(["trade_date", "kr", "ref", "symbol"], ascending=[True, True, False, True])
    by = {}
    for d, g in ss.groupby("trade_date", sort=False):
        by[d] = [(r.symbol, float(r.ref), float(r.stop), r.kind)
                 for r in g.itertuples(index=False)]
    return by


def run_arm(name, overlay, calendar, ma_info, sig_by_date, open_df, close_df, cash_ret,
            exclude924=False, verbose=True):
    """单臂回放。overlay=True 开风控层；False 为不带风控基线（tier 恒 1.0）。"""
    cal = list(calendar)
    if exclude924:
        # 剔除 9·24 前后各 10 交易日：从日历中移除，持仓/现金跨段结转，不在该窗口交易或盯市
        c0 = pd.Timestamp(EXCL924_CENTER)
        lo = str((c0 - pd.tseries.offsets.BDay(EXCL924_HALF)).date())
        hi = str((c0 + pd.tseries.offsets.BDay(EXCL924_HALF)).date())
        # 用实际日历索引定位，保证按交易日而非自然日
        try:
            ci = cal.index(EXCL924_CENTER)
        except ValueError:
            ci = min(range(len(cal)), key=lambda j: abs((pd.Timestamp(cal[j]) - c0).days))
        ex = set(cal[max(0, ci - EXCL924_HALF): ci + EXCL924_HALF + 1])
        cal = [d for d in cal if d not in ex]
    cal_set = set(cal)
    ma_dates = set(ma_info.keys())

    cash = CAPITAL
    pos = {}          # sym -> {shares, cost, stop, opened, peak}
    nav_rows, orders = [], []
    tier = 1.0        # 当前目标档
    dd_peak = CAPITAL
    stop_left = 0
    restore = {"0.00->0.40": 0, "0.40->0.70": 0, "0.70->1.00": 0}
    anchor_ma = None  # 最近一次升档依据的均线（防抖）
    pending = []      # (sym, side, shares, reason, stop价)  决策日收盘挂单，次日开盘成交
    reduce_events = []
    misfires = []
    prev_nav = CAPITAL

    def op(sym, d, col):
        try:
            v = col.at[d, sym]
            return float(v) if pd.notna(v) else None
        except Exception:
            return None

    def nav_at(d, use_open=False):
        col = open_df if use_open else close_df
        mv = 0.0
        for sym, p in pos.items():
            px = op(sym, d, col)
            if px is None:  # 停牌：前收或成本估值
                px = p.get("last_close", p["cost"])
            mv += p["shares"] * px
        return cash + mv

    # 决策阶段产生的挂单（收盘判 → 次日开盘执行）
    def queue_sell(sym, shares, reason):
        nonlocal pending
        if shares <= 0:
            return
        shares = min(shares, pos[sym]["shares"]) // LOT * LOT if pos[sym]["shares"] >= LOT else 0
        if shares > 0:
            pending.append((sym, "SELL", shares, reason, 0.0))

    for di, d in enumerate(cal):
        # ---------- 1) 开盘执行昨日挂单 ----------
        sells = [x for x in pending if x[1] == "SELL"]
        buys = [x for x in pending if x[1] == "BUY"]
        for sym, side, sh, reason, pstop in sells:
            raw = op(sym, d, open_df)
            if raw is None or sym not in pos or sh <= 0:
                continue
            sh = min(sh, pos[sym]["shares"])
            px = raw * (1 - SLIP)
            amt = sh * px
            cash += amt - cost_sell(amt, d)
            pos[sym]["shares"] -= sh
            orders.append({"date": d, "symbol": sym, "side": "SELL", "shares": sh,
                           "exec_price": round(px, 6), "amount": round(amt, 2),
                           "fee": round(cost_sell(amt, d), 4), "reason": reason})
            if pos[sym]["shares"] <= 0:
                del pos[sym]
        eq_open = cash + sum(p["shares"] * (op(s, d, open_df) or p["cost"]) for s, p in pos.items())
        for sym, side, sh, reason, pstop in buys:
            raw = op(sym, d, open_df)
            if raw is None or sh <= 0:
                continue
            px = raw * (1 + SLIP)
            amt = sh * px
            fee = cost_buy(amt)
            if amt + fee > cash:  # 收缩兜底
                sh = (int((cash * 0.9985) / px) // LOT) * LOT
                if sh <= 0:
                    continue
                amt = sh * px
                fee = cost_buy(amt)
                if amt + fee > cash:
                    continue
            cash -= amt + fee
            if sym in pos:
                p = pos[sym]
                p["cost"] = (p["cost"] * p["shares"] + amt) / (p["shares"] + sh)
                p["shares"] += sh
            else:
                pos[sym] = {"shares": sh, "cost": amt / sh, "stop": float(pstop),
                            "opened": d, "last_close": raw}
            orders.append({"date": d, "symbol": sym, "side": "BUY", "shares": sh,
                           "exec_price": round(px, 6), "amount": round(amt, 2),
                           "fee": round(fee, 4), "reason": reason})
        pending = []

        # ---------- 2) 收盘盯市 + 记录 NAV ----------
        cash *= (1.0 + cash_ret.get(d, 0.0))   # 现金腿按 511880 日收益计息（两臂同口径）
        for sym, p in pos.items():
            cp = op(sym, d, close_df)
            if cp is not None:
                p["last_close"] = cp
        nav = nav_at(d)
        nav_rows.append({"date": d, "nav": round(nav, 4),
                         "exposure": round(1 - cash / nav, 6) if nav > 0 else 0.0,
                         "tier": tier if overlay else 1.0,
                         "n_pos": len(pos), "cash": round(cash, 2)})

        # ---------- 3) 收盘决策（挂次日单） ----------
        # DD 更新与组合停机（仅风控臂）
        if nav > dd_peak:
            dd_peak = nav
        if overlay:
            dd = (dd_peak - nav) / dd_peak if dd_peak > 0 else 0.0
            if stop_left > 0:
                stop_left -= 1
                if stop_left == 0:
                    # 重启：peak 重置为当日 nav，清档，防抖复位
                    dd_peak = nav
                    tier = 0.0
                    restore = {k: 0 for k in restore}
                    anchor_ma = None
            elif dd >= DRAWDOWN_STOP and len(pos) > 0:
                for sym in list(pos):
                    queue_sell(sym, pos[sym]["shares"], "dd_stop")
                stop_left = STOP_DAYS
                reduce_events.append({"date": d, "type": "dd_stop", "from": tier, "to": 0.0,
                                      "high60": None})
                tier = 0.0
                restore = {k: 0 for k in restore}
                anchor_ma = None

        # 档位判定（仅风控臂；基线恒 1.0）
        target_tier = 1.0
        reason = "baseline"
        if overlay and stop_left == 0 and d in ma_dates:
            raw_tier, reason = judge_raw(ma_info[d])
            c = ma_info[d]["close"]
            m20, m60, m250 = ma_info[d]["ma20"], ma_info[d]["ma60"], ma_info[d]["ma250"]
            # 防抖：升档后收盘跌破所依据均线 → 立即退回上一严档并清计数
            if anchor_ma is not None:
                av = {"ma20": m20, "ma60": m60, "ma250": m250}.get(anchor_ma)
                if av is not None and c < av:
                    down = {1.00: 0.70, 0.70: 0.40, 0.40: 0.00}.get(tier, tier)
                    if down < tier:
                        reduce_events.append({"date": d, "type": "antiwhipsaw", "from": tier, "to": down,
                                              "high60": None})
                        tier = down
                    restore = {k: 0 for k in restore}
                    anchor_ma = None
            # 降档：立即执行
            if raw_tier < tier:
                reduce_events.append({"date": d, "type": reason, "from": tier, "to": raw_tier,
                                      "high60": None})
                tier = raw_tier
                restore = {k: 0 for k in restore}
                anchor_ma = None
                # 误杀基准：减仓前 60 日 HS300 收盘高点
                hd = [ma_info[x]["close"] for x in cal if x < d and x in ma_dates][-MISFIRE_BASE_LOOKBACK:]
                reduce_events[-1]["high60"] = max(hd) if hd else None
            # 升档：连续 N 日站回对应均线，一次只升一档
            else:
                steps = [(0.00, 0.40, "ma250", RESTORE_MA250_DAYS, "0.00->0.40"),
                         (0.40, 0.70, "ma60", RESTORE_MA60_DAYS, "0.40->0.70"),
                         (0.70, 1.00, "ma20", RESTORE_MA20_DAYS, "0.70->1.00")]
                for lo, hi, maname, N, key in steps:
                    if abs(tier - lo) < 1e-9:
                        mv = {"ma250": m250, "ma60": m60, "ma20": m20}[maname]
                        if mv is not None and c >= mv:
                            restore[key] += 1
                            if restore[key] >= N:
                                tier = hi
                                anchor_ma = maname
                                restore[key] = 0
                        else:
                            restore[key] = 0
                        break
            target_tier = tier
        elif overlay and stop_left > 0:
            target_tier = 0.0
        else:
            target_tier = 1.0

        # 个股止损：收盘 <= stop → 次日开盘卖出（两臂同口径）
        stopped = set()
        for sym, p in pos.items():
            cp = p.get("last_close", p["cost"])
            if p.get("stop", 0) > 0 and cp <= p["stop"]:
                queue_sell(sym, p["shares"], "stop_loss")
                stopped.add(sym)

        # 组合减仓（风控臂）：把总仓压到 target_tier
        cur_exp = sum(p["shares"] * p.get("last_close", p["cost"]) for s, p in pos.items()) / nav if nav > 0 else 0
        if overlay and cur_exp > target_tier + 1e-9:
            delta = nav * (cur_exp - target_tier)
            # 三键卖序：pnl_pct 升序、市值降序、opened_at 降序
            cands = []
            for sym, p in pos.items():
                if sym in stopped:
                    continue
                cp = p.get("last_close", p["cost"])
                pnl = (cp - p["cost"]) / p["cost"]
                cands.append((pnl, -(cp * p["shares"]), p["opened"], sym))
            cands.sort()
            released = 0.0
            for pnl, negmv, opd, sym in cands:
                if released >= delta:
                    break
                p = pos[sym]
                cp = p.get("last_close", p["cost"])
                need_sh = int(math.ceil((delta - released) / cp / LOT)) * LOT
                sh = min(need_sh, p["shares"] // LOT * LOT)
                if sh > 0:
                    queue_sell(sym, sh, "tier_reduce")
                    released += sh * cp

        # 买入补足（两臂同选股、同约束；风控臂受 target_tier 限制）
        if stop_left == 0 and d in sig_by_date:
            desired = nav * target_tier
            held_mv = sum(p["shares"] * p.get("last_close", p["cost"]) for p in pos.values())
            room = desired - held_mv
            slots = MAX_POS - len(pos)
            if room > 0 and slots > 0:
                for sym, ref, sigstop, kind in sig_by_date[d]:
                    if slots <= 0 or room <= 0:
                        break
                    if sym in pos or sym in stopped or any(x[0] == sym for x in pending):
                        continue
                    # 执行价用次日开盘（此处先按信号日收盘预估 gap，开盘再校验）
                    o_next = None
                    if di + 1 < len(cal):
                        o_next = op(sym, cal[di + 1], open_df)
                    px = o_next if o_next is not None else ref
                    if px is None or px <= 0:
                        continue
                    if (px - ref) / ref > GAP_SKIP:
                        continue
                    R = px - sigstop
                    if R <= 0:
                        continue
                    cap = eq_open * SINGLE_CAP if eq_open > 0 else nav * SINGLE_CAP
                    budget = eq_open * PER_TRADE_RISK if eq_open > 0 else nav * PER_TRADE_RISK
                    sh = min(int(budget / R / LOT) * LOT, int(cap / px / LOT) * LOT)
                    sh = min(sh, int(room / px / LOT) * LOT)
                    if sh < LOT:
                        continue
                    amt = sh * px * (1 + SLIP)
                    if amt + cost_buy(amt) > cash:
                        continue
                    pending.append((sym, "BUY", sh, f"entry_{kind}", float(sigstop)))
                    slots -= 1
                    room -= sh * px

        prev_nav = nav

    # ---------- 误杀判定（事后，基于 reduce_events） ----------
    for ev in reduce_events:
        if ev["type"] == "dd_stop" or ev["high60"] is None:
            continue
        ed = ev["date"]
        try:
            ei = cal.index(ed)
        except ValueError:
            continue
        window = cal[ei + 1: ei + 1 + MISFIRE_WINDOW]
        hit = False
        for x in window:
            if x in ma_dates and ma_info[x]["close"] >= ev["high60"]:
                hit = True
                break
        if hit:
            misfires.append({"date": ed, "type": ev["type"], "high60": ev["high60"],
                             "hit_date": window[0] if window else ed})

    # ---------- 指标 ----------
    navs = np.array([r["nav"] for r in nav_rows])
    peak = np.maximum.accumulate(navs)
    ddser = (peak - navs) / peak
    mdd = float(ddser.max() * 100) if len(navs) else 0.0
    days = (datetime.date.fromisoformat(cal[-1]) - datetime.date.fromisoformat(cal[0])).days
    ann = (navs[-1] / navs[0]) ** (365.25 / days) - 1 if len(navs) > 1 and days > 0 else 0.0
    total_ret = navs[-1] / navs[0] - 1 if len(navs) > 1 else 0.0
    turnover = sum(o["amount"] for o in orders) / CAPITAL
    fees = sum(o["fee"] for o in orders)

    # 分年表
    yearly = OrderedDict()
    for r in nav_rows:
        y = r["date"][:4]
        yearly.setdefault(y, []).append(r["nav"])
    year_rows = []
    for y, vs in yearly.items():
        yr = vs[-1] / vs[0] - 1
        pk = np.maximum.accumulate(np.array(vs))
        ymdd = float(((pk - np.array(vs)) / pk).max() * 100)
        year_rows.append({"year": y, "ret_pct": round(yr * 100, 4), "mdd_pct": round(ymdd, 4),
                          "start_nav": round(vs[0], 2), "end_nav": round(vs[-1], 2)})

    res = {
        "arm": name, "overlay": overlay, "exclude924": exclude924,
        "mdd_pct": round(mdd, 4), "ann_pct": round(ann * 100, 4),
        "total_ret_pct": round(total_ret * 100, 4), "final_nav": round(float(navs[-1]), 2),
        "turnover_x": round(turnover, 2), "fees_pct_capital": round(fees / CAPITAL * 100, 4),
        "n_orders": len(orders), "reduce_events": len(reduce_events), "misfires": len(misfires),
        "misfire_rate": round(len(misfires) / len(reduce_events), 4) if reduce_events else 0.0,
        "nav_rows": nav_rows, "orders": orders, "yearly": year_rows,
        "reduce_events_detail": reduce_events, "misfire_detail": misfires,
    }
    if verbose:
        print(f"[{name}] days={len(nav_rows)} MDD={mdd:.2f}% ann={ann*100:.3f}% "
              f"total={total_ret*100:.2f}% orders={len(orders)} turnover={turnover:.1f}x "
              f"fees={fees/CAPITAL*100:.2f}% reduce={len(reduce_events)} misfire={len(misfires)}", flush=True)
    return res


def write_outputs(outdir, tag, r_on, r_off, r_on_x, r_off_x, code_binding, data_sha):
    os.makedirs(outdir, exist_ok=True)
    def wcsv(path, rows, fields):
        with open(path, "w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            wr.writeheader()
            wr.writerows(rows)
    navf = ["date", "nav", "exposure", "tier", "n_pos", "cash"]
    ordF = ["date", "symbol", "side", "shares", "exec_price", "amount", "fee", "reason"]
    for nm, r in [("with", r_on), ("without", r_off), ("with_excl924", r_on_x), ("without_excl924", r_off_x)]:
        wcsv(os.path.join(outdir, f"{tag}_{nm}_nav.csv"), r["nav_rows"], navf)
        wcsv(os.path.join(outdir, f"{tag}_{nm}_orders.csv"), r["orders"], ordF)
        wcsv(os.path.join(outdir, f"{tag}_{nm}_yearly.csv"), r["yearly"],
             ["year", "ret_pct", "mdd_pct", "start_nav", "end_nav"])
    wcsv(os.path.join(outdir, f"{tag}_misfire_detail.csv"), r_on["misfire_detail"],
         ["date", "type", "high60", "hit_date"])
    wcsv(os.path.join(outdir, f"{tag}_reduce_events.csv"), r_on["reduce_events_detail"],
         ["date", "type", "from", "to", "high60"])

    # 判据自评（预登记 055）
    p1 = r_off["mdd_pct"] - r_on["mdd_pct"]         # 回撤改善 pp（MDD 正数，越大越差）
    p2 = r_off["ann_pct"] - r_on["ann_pct"]          # 收益代价 pp/年
    p3 = r_on["misfire_rate"]
    p1x = r_off_x["mdd_pct"] - r_on_x["mdd_pct"]
    p2x = r_off_x["ann_pct"] - r_on_x["ann_pct"]
    verdict = {
        "P1_mdd_improve_pp": round(p1, 4), "P1_pass": bool(p1 >= P1_PP), "P1_threshold_pp": P1_PP,
        "P2_cost_pp_per_year": round(p2, 4), "P2_pass": bool(p2 <= P2_PP), "P2_threshold_pp": P2_PP,
        "P3_misfire_rate": round(p3, 4), "P3_pass": bool(p3 <= P3_RATE), "P3_threshold": P3_RATE,
        "excl924": {"P1_mdd_improve_pp": round(p1x, 4), "P2_cost_pp_per_year": round(p2x, 4),
                    "P3_misfire_rate": r_on_x["misfire_rate"]},
        "OVERALL": "PASS" if (p1 >= P1_PP and p2 <= P2_PP and p3 <= P3_RATE) else "FAIL",
    }
    metrics = {
        "spec_version": "T-RISK-01-v2", "ruling": "055",
        "criteria": "预登记：回撤改善≥5pp 且 收益代价≤1.0pp/年（覆盖规格书10pp/2pp）；P3误杀≤20%",
        "window": ["2016-11-21", "2024-11-29"], "ma250_first_valid": MA250_FIRST_VALID,
        "params": {"single_cap": SINGLE_CAP, "max_pos": MAX_POS, "per_trade_risk": PER_TRADE_RISK,
                   "dd_stop": DRAWDOWN_STOP, "stop_days": STOP_DAYS,
                   "restore_days": [RESTORE_MA250_DAYS, RESTORE_MA60_DAYS, RESTORE_MA20_DAYS],
                   "slip_bp": 5, "capital": CAPITAL},
        "code_binding": code_binding, "input_sha256": data_sha,
        "with_risk": {k: r_on[k] for k in ("mdd_pct", "ann_pct", "total_ret_pct", "final_nav",
                      "turnover_x", "fees_pct_capital", "n_orders", "reduce_events", "misfires", "misfire_rate")},
        "without_risk": {k: r_off[k] for k in ("mdd_pct", "ann_pct", "total_ret_pct", "final_nav",
                         "turnover_x", "fees_pct_capital", "n_orders")},
        "excl924_with": {k: r_on_x[k] for k in ("mdd_pct", "ann_pct", "total_ret_pct", "misfire_rate")},
        "excl924_without": {k: r_off_x[k] for k in ("mdd_pct", "ann_pct", "total_ret_pct")},
        "verdict": verdict,
        "notes": [
            "窗口 2016-11-21→2024-11-29；现金腿按511880日收益计息，两臂同口径、不单独计费。",
            "预热期(<2017-11-27) MA250不可用，档位只在MA20/60判、最严40%，清仓档不生效。",
            "两臂同选股(signals.parquet冻结ref/stop)、同成交(T+1开盘×1±5bp)、同费率；唯一差异=风控开关。",
            "剔除9·24敏感性：按交易日剔2024-09-24前后各10交易日，持仓跨段结转。",
        ],
    }
    with open(os.path.join(outdir, f"{tag}_metrics.json"), "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)
    return verdict


def self_test(k, s, idx):
    cal = [d for d in idx.trade_date.values if "2016-11-21" <= d <= "2024-11-29"]
    ma = build_ma(idx)
    print(f"[self-test] 日历交易日={len(cal)} 首={cal[0]} 末={cal[-1]}")
    valid = [d for d in cal if ma[d]["ma250"] is not None]
    print(f"[self-test] MA250首个有效日={valid[0] if valid else 'N/A'}")
    dist = defaultdict(int)
    for d in cal:
        dist[judge_raw(ma[d])[0]] += 1
    print(f"[self-test] 判档分布={dict(dist)}")
    print("[self-test] PASS：数据/MA/预热/判档可用（未跑净值）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--start", default="2016-11-21")
    ap.add_argument("--end", default="2024-11-29")
    ap.add_argument("--outdir", default=None)
    ap.add_argument("--tag", default="v2")
    args = ap.parse_args()
    assert_source_unchanged()
    k, s, idx = load_data()
    if args.self_test:
        self_test(k, s, idx)
        return

    assert args.outdir, "正式回放须指定 --outdir"
    # 输入指纹绑定
    data_sha = {
        "kline": sha256_file(KLINE), "signals": sha256_file(SIG),
        "index_kline": sha256_file(IDX), "cash_db": sha256_file(CASH_DB),
    }
    code_binding = {"runner": os.path.abspath(__file__), "runner_sha256": _SELF_SHA,
                    "source_unchanged_during_run": True}
    print("[run] 构建 pivot/信号/MA ...", flush=True)
    calendar = [d for d in idx.trade_date.values if args.start <= d <= args.end]
    ma_info = build_ma(idx)
    open_df, close_df = build_px(k, args.start, args.end)
    sig_by_date = build_signals(s, args.start, args.end)
    cash_ret = load_cash_ret(list(idx.trade_date.values), args.start, args.end)
    print(f"[run] 日历={len(calendar)} 信号日={len(sig_by_date)} "
          f"pivot={open_df.shape} 开跑", flush=True)

    t = time.time()
    r_on = run_arm("with_risk", True, calendar, ma_info, sig_by_date, open_df, close_df, cash_ret)
    r_off = run_arm("without_risk", False, calendar, ma_info, sig_by_date, open_df, close_df, cash_ret)
    r_on_x = run_arm("with_risk_excl924", True, calendar, ma_info, sig_by_date, open_df, close_df, cash_ret, exclude924=True)
    r_off_x = run_arm("without_risk_excl924", False, calendar, ma_info, sig_by_date, open_df, close_df, cash_ret, exclude924=True)
    print(f"[run] 四臂完成 ({time.time()-t:.1f}s)", flush=True)

    assert_source_unchanged()
    verdict = write_outputs(args.outdir, args.tag, r_on, r_off, r_on_x, r_off_x, code_binding, data_sha)
    print("[run] 判据: " + json.dumps(verdict, ensure_ascii=False), flush=True)
    print(f"[run] 输出目录: {os.path.abspath(args.outdir)}", flush=True)


if __name__ == "__main__":
    main()
