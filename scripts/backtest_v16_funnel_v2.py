#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.6 整套交易系统回测（Gate0 引擎 + 今日漏斗选股层接入）· 2025 全年 · 本金5万

方法论口径：
  - 选股层（漏斗）：sim_candidate_pool.py 今日 A 方案打分 —— 硬过滤(价格/上市天数/
    流通市值/换手/20日均额/一手上限) + 技术打分(涨幅/量比/价格偏好/市值/PE/股息/
    行业/一手) + 趋势分(站上MA20/多头排列/MA20斜率)。score>=60 入候选池。
  - 交易层（Gate0）：backtest_gate0_v16.py 的 C1环境闸门/C2三形态/C3风险预算/
    出场止损止盈阶梯，全部原样复用。
  - 衔接：Gate0「生成明日候选」时，只从【当日漏斗候选池】里挑有形态信号的票。
    这落实方法论「只从池子里买」。漏斗用当日收盘数据算 → 次日开盘执行，无前视。

数据：
  - daily_*.json / adj_factor_*.json （fetch_full_market.py 补的 2025）
  - daily_basic_YYYYMMDD.json （fetch_daily_basic_2025.py 补的估值/换手）
  - stock_basic（行业/上市日期，从镜像一次拉取）

用法：
  python3 backtest_v16_funnel.py --start 20250101 --end 20251231 --capital 50000
"""
import os
import sys
import json
import time
import argparse
from collections import defaultdict
from datetime import datetime

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backtest_gate0_v16 as G
from tushare_client import get_client

CACHE_DIR = G.CACHE_DIR


def momentum_signals(m):
    """强势确认买点（老大 2026-12-08 方案2）：多头排列 + 站上MA20 + MA20向上
    + 放量阳线。与漏斗追涨打分方向一致，解决原 Gate0 回踩/企稳低吸与追涨池
    交集恒为0的问题。出场/风险/止损逻辑仍复用 Gate0。
    """
    n = len(m["c"])
    res = np.empty(n, dtype=object)
    res[:] = None
    c, o, h, l, v = m["c"], m["o"], m["h"], m["l"], m["v"]
    ma5, ma10, ma20 = m["ma5"], m["ma10"], m["ma20"]
    slope20, hi20, vol5 = m["slope20"], m["hi20"], m["vol5"]
    for i in range(25, n):
        if (np.isnan(ma20[i]) or np.isnan(ma10[i]) or np.isnan(ma5[i])
                or np.isnan(vol5[i - 1]) or np.isnan(hi20[i - 1])
                or np.isnan(slope20[i])):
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


# ---------------- 漏斗参数（与 sim_candidate_pool.py 完全一致） ----------------
SCORE_PASS = 60
MIN_AMT_YI, MIN_AMT_YI_KCB = 2.0, 1.0
MIN_FLOAT_MCAP_YI, MIN_LIST_DAYS = 5.0, 120
PRICE_MIN, PRICE_MAX = 5, 100
PRICE_PREFER_LOW, PRICE_PREFER_HIGH = 20, 80
TURNOVER_RATE_MIN = 0.02
ONE_LOT_CAP = 50000 * 0.30  # 本金5万 → 单票上限1.5万（v1.6：30%总资金）


def load_stock_basic():
    """行业/上市日期/名称 → {symbol: {...}}"""
    cli = get_client()
    df = cli.stock_basic(exchange="", list_status="L",
                         fields="ts_code,symbol,name,industry,market,list_date")
    out = {}
    if df is None or not len(df):
        return out
    for _, r in df.iterrows():
        sym = str(r["symbol"]).zfill(6)
        out[sym] = {"name": str(r["name"]), "industry": str(r.get("industry") or ""),
                    "list_date": str(r.get("list_date") or ""),
                    "is_kcb": sym.startswith("688")}
    return out


def load_daily_basic(date_from=None, date_to=None):
    """{date: {symbol: rec}}
    增加日期窗口过滤：只加载回测区间内的估值文件，避免全量读取。
    """
    import glob
    out = {}
    for fp in glob.glob(os.path.join(CACHE_DIR, "daily_basic_*.json")):
        d = os.path.basename(fp).replace("daily_basic_", "").replace(".json", "")
        if date_from is not None and d < date_from:
            continue
        if date_to is not None and d > date_to:
            continue
        try:
            rows = json.load(open(fp))
        except Exception:
            continue
        m = {}
        for r in rows:
            sym = str(r.get("ts_code", "")).split(".")[0]
            if sym:
                m[sym] = r
        if m:
            out[d] = m
    return out


def _f(x, default=0.0):
    try:
        v = float(x)
        return v if np.isfinite(v) else default
    except Exception:
        return default


FIN_FACTORS = True   # P-R8b: False 时评分剔除 pe_ttm/dv_ttm

# ===== 治理补充 v2.2 成本口径（股票腿）=====
# 股票腿：佣金 成交额x0.025%（下限5元/笔）| 印花税 卖出 0.1%(2023-08-28前)/0.05%(其后)
#          | 过户费 成交额x0.001%（双边）| 滑点 单边5bp
# ETF 腿佣金下限0.1元、免印花税/过户费 —— 本引擎为股票腿，不适用 ETF 费率。
COST = {
    'comm_rate': 0.00025,
    'comm_min': 5.0,
    'transfer_rate': 0.00001,
    'stamp_pre': 0.001,
    'stamp_post': 0.0005,
    'stamp_switch': '20230828',
}


def stamp_rate(trade_date):
    """印花税分段：2023-08-28 前 0.1%，之后 0.05%（仅卖出腿）"""
    return COST['stamp_pre'] if str(trade_date) < COST['stamp_switch'] else COST['stamp_post']


def cost_buy(amt):
    """买入成本：佣金(下限5元) + 过户费；无印花税"""
    comm = max(amt * COST['comm_rate'], COST['comm_min'])
    tf = amt * COST['transfer_rate']
    return {'commission': comm, 'transfer_fee': tf, 'stamp_tax': 0.0,
            'total': comm + tf}


def cost_sell(amt, date):
    """卖出成本：佣金(下限5元) + 过户费 + 印花税(分段)"""
    comm = max(amt * COST['comm_rate'], COST['comm_min'])
    tf = amt * COST['transfer_rate']
    st = amt * stamp_rate(date)
    return {'commission': comm, 'transfer_fee': tf, 'stamp_tax': st,
            'total': comm + tf + st}


# ===== v2 修正标记 =====
EXIT_FILL_T1_OPEN = True   # 出场成交价改【信号K线次日开盘】(真T+1)


def funnel_score_for_date(date, market, idxmap, db_map, sb, sym2code):
    """当日收盘跑漏斗 → 返回候选池 set(ts_code)。逐项对齐 sim_candidate_pool.py。"""
    db = db_map.get(date)
    if not db:
        return set()
    pool = set()
    dnum = datetime.strptime(date, "%Y%m%d")
    for sym, rec in db.items():
        info = sb.get(sym)
        if not info:
            continue
        code = sym2code.get(sym)
        if not code:
            continue
        i = idxmap[code].get(date)
        if i is None:
            continue
        m = market[code]
        close = float(m["c"][i])
        if close <= 0 or not (PRICE_MIN <= close <= PRICE_MAX):
            continue
        # 上市天数
        ld = info["list_date"]
        if not ld or ld in ("None", "nan"):
            continue
        try:
            list_days = (dnum - datetime.strptime(ld, "%Y%m%d")).days
        except Exception:
            continue
        if list_days < MIN_LIST_DAYS:
            continue
        # 流通市值
        float_mcap_yi = _f(rec.get("circ_mv"), 0) / 10000.0
        if float_mcap_yi < MIN_FLOAT_MCAP_YI:
            continue
        # 换手率
        tr = _f(rec.get("turnover_rate"), 0) / 100.0
        if tr < TURNOVER_RATE_MIN:
            continue
        # 20日均额（用 market 的 amt，单位千元 → 亿 = /1e5）
        if i < 19:
            continue
        avg_amt_yi = float(np.mean(m["amt"][i - 19:i + 1])) / 1e5
        need = MIN_AMT_YI_KCB if info["is_kcb"] else MIN_AMT_YI
        if avg_amt_yi < need:
            continue
        # 一手上限
        if close * 100 > ONE_LOT_CAP:
            continue

        sc = 0
        pct = float(m["pct_chg"][i]) if "pct_chg" in m and i < len(m["pct_chg"]) else _f(rec.get("pct_chg"), 0)
        if pct > 3:
            sc += 10
        elif pct > 0:
            sc += 6
        # 量比：当日量 / 前5日均量
        vr = _f(rec.get("volume_ratio"), 0)
        if vr <= 0 and i >= 5:
            v5 = float(np.mean(m["v"][i - 5:i]))
            vr = float(m["v"][i]) / v5 if v5 > 0 else 0
        if vr >= 1.5:
            sc += 10
        elif vr >= 1.2:
            sc += 8
        elif vr >= 1.0:
            sc += 6
        if PRICE_PREFER_LOW <= close <= PRICE_PREFER_HIGH:
            sc += 8
        if 30 <= float_mcap_yi <= 300:
            sc += 8
        if FIN_FACTORS:
            pe = _f(rec.get("pe_ttm"), 0)
            if 0 < pe <= 60:
                sc += 8
            elif 0 < pe <= 100:
                sc += 5
            dv = _f(rec.get("dv_ttm"), 0)
            if dv >= 2:
                sc += 6
        if info["industry"] and info["industry"] not in ("None", "nan", ""):
            sc += 6
        if close * 100 <= ONE_LOT_CAP:
            sc += 8
        # 趋势分（A方案）
        ma5, ma10, ma20 = m["ma5"][i], m["ma10"][i], m["ma20"][i]
        if not np.isnan(ma20) and close >= ma20:
            sc += 8
        if (not np.isnan(ma5) and not np.isnan(ma10) and not np.isnan(ma20)
                and ma5 > ma10 > ma20):
            sc += 8
        slp = m["slope20"][i]
        if not np.isnan(slp) and slp > 0:
            sc += 6
        # 方案1：漏斗只做硬过滤，不设打分门槛；所有通过硬过滤的票入池，
        # 买点交回 Gate0 三形态（回踩/企稳低吸）。打分仅保留作诊断，不参与筛。
        pool.add(code)
    return pool


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=50000)
    ap.add_argument("--slippage-bp", type=float, default=5.0,
                    help="单边滑点(bp)，买卖双向都扣；施加在成交价上(买入上浮/卖出下压)")
    ap.add_argument("--outdir", default=None, help="证据输出目录")
    ap.add_argument("--no-fin-factors", action="store_true",
                    help="P-R8b方案B：评分中剔除 pe_ttm/dv_ttm(方案1选股不用打分，应结果不变)")
    ap.add_argument("--max-trades-per-year", type=int, default=0,
                    help="降换手：当年成交事件数上限(0=不限)。治理v2.2股票腿年<=400笔")
    ap.add_argument("--min-order-amt", type=float, default=0.0,
                    help="单笔最小买入金额(治理v2.2股票腿>=5000元)")
    ap.add_argument("--tag", default="", help="产物标签(区分变体目录)")
    ap.add_argument("--start", default="20250101")
    ap.add_argument("--end", default="20251231")
    ap.add_argument("--rail", default="波段", choices=["波段", "趋势"])
    ap.add_argument("--variant", default="base")
    ap.add_argument("--no-tp", action="store_true", help="关闭止盈阶梯")
    ap.add_argument("--save-pool", default="", help="保存每日漏斗池到 JSON")
    ap.add_argument("--log-every", type=int, default=250)
    ap.add_argument("--no-funnel", action="store_true",
                    help="对照用：跳过漏斗硬过滤池，全市场有形态信号者皆入候选")
    args = ap.parse_args()

    # 内存治理：只加载回测区间±预热窗口内的数据，避免全量历史撑爆内存。
    # 预热窗口：MA20/ATR14 等指标需约30交易日；用60自然日覆盖。
    from datetime import datetime as _dt, timedelta as _td
    win_from = (_dt.strptime(args.start, "%Y%m%d") - _td(days=75)).strftime("%Y%m%d")
    win_to = args.end
    G.LOAD_DATE_FROM = win_from
    G.LOAD_DATE_TO = win_to
    print(f"  加载窗口 {win_from}→{win_to}（含预热）", flush=True)

    t0 = time.time()
    print("[1/4] 加载行情/复权/估值...", flush=True)
    market = G.load_market()
    # 漏斗层必须用未复权真实价（PE/市值/价格区间都是真实市场值）；交易层用前复权价。
    # 保存一份未复权副本给漏斗打分，交易层仍用复权后的 market。
    import copy
    raw_market = copy.deepcopy(market)
    adj = G.load_adj()
    index = G.load_index()
    G.apply_adjust(market, adj)
    db_map = load_daily_basic(win_from, win_to)
    sb = load_stock_basic()
    all_dates = sorted({d for m in market.values() for d in m["dates"]})
    dates = [d for d in all_dates if args.start <= d <= args.end]
    print(f"  交易日 {len(dates)}（{dates[0]}→{dates[-1]}），daily_basic {len(db_map)} 天，"
          f"个股 {len(sb)}，耗时 {time.time()-t0:.0f}s", flush=True)

    # 预建 idxmap + pct_chg（market 里没有 pct_chg，补一列用于漏斗涨幅打分）
    idxmap = {}
    for code, m in market.items():
        idxmap[code] = {d: i for i, d in enumerate(m["dates"])}
        c = m["c"]
        pc = np.roll(c, 1)
        pc[0] = c[0]
        m["pct_chg"] = np.where(pc > 0, (c - pc) / pc * 100, 0.0)

    # 漏斗用未复权 market（真实价格/市值口径）
    sym2code = {c.split(".")[0]: c for c in raw_market}
    raw_idxmap = {}
    for code, m in raw_market.items():
        raw_idxmap[code] = {d: i for i, d in enumerate(m["dates"])}
        c = m["c"]
        pc = np.roll(c, 1); pc[0] = c[0]
        m["pct_chg"] = np.where(pc > 0, (c - pc) / pc * 100, 0.0)

    # 预算每日漏斗池（收盘算 → 次日可用）
    print("[2/4] 预计算每日漏斗候选池...", flush=True)
    pool_by_date = {}
    pool_snapshot = {}
    for di, date in enumerate(dates):
        pl = funnel_score_for_date(date, raw_market, raw_idxmap, db_map, sb, sym2code)
        pool_by_date[date] = pl
        if di % 20 == 0:
            pool_snapshot[date] = sorted(pl)[:20]
        if di % 50 == 0:
            print(f"  [{di}/{len(dates)}] {date} 入池 {len(pl)} 只", flush=True)
    avg_pool = np.mean([len(v) for v in pool_by_date.values()]) if pool_by_date else 0
    print(f"  日均入池 {avg_pool:.0f} 只", flush=True)

    print("[3/4] 运行 Gate0 交易层（仅从漏斗池内选股）...", flush=True)

    # ---- 复用 gate0 的 run 逻辑，但注入 funnel_filter ----
    # 直接复制 run 的核心，在「生成明日候选」处加池过滤。
    global FIN_FACTORS
    FIN_FACTORS = not args.no_fin_factors
    slip = args.slippage_bp / 10000.0
    print(f"  滑点 {args.slippage_bp}bp 单边(施加于成交价) | 财务因子 {'含' if FIN_FACTORS else '已剔除'}", flush=True)
    ratio = G.RISK_PER_TRADE_TREND if args.rail == "趋势" else G.RISK_PER_TRADE_SWING
    cap_ratio = G.SINGLE_STOCK_CAP_RATIO
    pf_ratio = G.PORTFOLIO_RISK_CAP_RATIO
    shapes = {c: G.shape_signals(m) for c, m in market.items()}  # 方案1：Gate0低吸买点
    stops = {c: G.compute_stop_arrays(m) for c, m in market.items()}
    cash = args.capital
    positions, trades, nav, pending = [], [], [], []
    pending_sells = []   # v2：T日收盘挂出的卖出单，T+1开盘执行
    funnel = defaultdict(int)
    current_pool = set()
    n_trades_year = 0
    year_now = dates[0][:4] if dates else ""

    for date in dates:
        # 今日可用的池 = 昨日收盘算出的池（避免当日收盘前视）
        today_pool = current_pool
        # 收盘后更新明日池
        next_pool = pool_by_date.get(date, set())
        funnel["day_risk"] = 0.0
        day_risk = 0.0
        if date[:4] != year_now:
            year_now = date[:4]
            n_trades_year = 0

        # ---------- 执行T-1收盘挂出的卖出：T+1开盘成交 ----------
        if pending_sells:
            still = []
            for ps in pending_sells:
                m = market.get(ps["code"])
                i = idxmap.get(ps["code"], {}).get(date)
                p = ps["pos"]
                if p is None or p["shares"] <= 0:
                    continue
                if m is None or i is None:
                    # 当日无bar（停牌/未上市）：顺延到下一个有行情的日子
                    ps["delayed"] = True
                    still.append(ps)
                    continue
                raw_px = float(m["o"][i])
                ss = min(ps["shares"], p["shares"])
                if ss <= 0:
                    continue
                eff_sell = raw_px * (1 - slip)
                amt = ss * eff_sell
                cs = cost_sell(amt, date)
                fee = cs["total"]
                pnl = (eff_sell - p["cost"]) * ss - fee
                cash += amt - fee
                fee_alloc = p["fee_buy"] * ss / p["entry_shares"] if p["entry_shares"] else 0.0
                slip_alloc = (raw_px + p["entry_px_raw"]) * slip * ss
                gross = (raw_px - p["entry_px_raw"]) * ss
                trades.append({"date": ps["signal_date"], "exec_date": date,
                               "code": ps["code"], "side": "sell",
                               "shares": ss, "price": round(raw_px, 4),
                               "exec_price": round(eff_sell, 4),
                               "pnl": round(pnl, 2), "reason": ps["reason"],
                               "opened": p["opened"], "signal_date": ps["signal_date"],
                               "exec_price_source": ("T+1_open_delayed" if ps.get("delayed")
                                                   else "T+1_open"),
                               "entry_price_raw": p["entry_px_raw"],
                               "gross_pnl": round(gross, 4),
                               "commission_total": round(fee_alloc + cs["commission"], 4),
                               "stamp_tax": round(cs["stamp_tax"], 4),
                               "transfer_fee": round(cs["transfer_fee"], 4),
                               "slippage_cost": round(slip_alloc, 4),
                               "net_pnl_roundtrip": round(gross - slip_alloc - fee_alloc - fee, 4),
                               "hold_days": (datetime.strptime(date, "%Y%m%d")
                                            - datetime.strptime(p["opened"], "%Y%m%d")).days})
                n_trades_year += 1
                p["shares"] -= ss
                p["pending_sell"] = False
                if p["shares"] <= 0 and p in positions:
                    positions.remove(p)
            pending_sells = still

        # ---------- 入场（pending 次日开盘执行） ----------
        for pd_ in pending:
            if len(positions) >= G.MAX_POSITIONS:
                break
            # 降换手闸门：当年成交事件数已达上限则不再开新仓。
            # 预留额度：每个未平仓持仓未来还会产生1笔卖出，故 n_trades_year + 未平仓数
            # 已达上限时即停止开新仓，保证全年成交事件总数不超过上限。
            if args.max_trades_per_year > 0:
                n_open = len(positions) + len(pending_sells)
                if n_trades_year + n_open >= args.max_trades_per_year:
                    funnel["maxtrades_block"] += 1
                    continue
            code = pd_["code"]
            m = market.get(code)
            if m is None:
                continue
            i = idxmap[code].get(date)
            if i is None:
                continue
            px = m["o"][i]
            if px <= 0:
                continue
            funnel["pending_exec"] += 1
            gap = (px - pd_["ref"]) / pd_["ref"] if pd_["ref"] else 0
            if gap > 0.07:
                funnel["gap_reject"] += 1
                continue
            shape = pd_["shape"]
            if gap > 0.03 and shape == "突破":
                shape = "回踩"  # 恢复 Gate0 原逻辑：高开过多降级
            stop = stops[code][i]
            if np.isnan(stop) or stop >= px:
                funnel["no_stop"] += 1
                continue
            R = px - stop
            eq = cash + sum(q["shares"] * market[q["code"]]["c"][idxmap[q["code"]][date]]
                            for q in positions if q["code"] in market and date in idxmap.get(q["code"], {}))
            pf_cap = eq * pf_ratio
            pf_used = sum(max(0.0, market[q["code"]]["c"][idxmap[q["code"]][date]] - q["stop"]) * q["shares"]
                          for q in positions if q["code"] in market and date in idxmap.get(q["code"], {}))
            if pf_used >= pf_cap:
                funnel["pf_cap_block"] += 1
                continue
            cap_yuan = eq * cap_ratio
            if px * 100 > cap_yuan:
                funnel["lot_over_cap"] += 1
                continue
            budget = eq * ratio
            shares = min(int(budget / R / 100) * 100, int(cap_yuan / px / 100) * 100)
            if shares < 100:
                funnel["lt_1lot"] += 1
                continue
            if pf_used + R * shares > pf_cap:
                shares = int((pf_cap - pf_used) / R / 100) * 100
                if shares < 100:
                    continue
            if day_risk + R * shares > eq * G.CONCURRENT_RISK_CAP:
                funnel["day_risk_block"] += 1
                continue
            eff_px = px * (1 + slip)
            amt = shares * eff_px
            cb = cost_buy(amt)
            fee = cb["total"]
            if amt + fee > cash:
                funnel["no_cash"] += 1
                continue
            # 单笔最小金额闸门（治理v2.2 股票腿 >=5000元）
            if args.min_order_amt > 0 and amt < args.min_order_amt:
                funnel["min_amt_block"] += 1
                continue
            cash -= amt + fee
            n_trades_year += 1
            positions.append({"code": code, "shares": shares, "cost": eff_px, "stop": stop,
                              "tp1": pd_["ref"] * (1 + G.TP1), "tp2": pd_["ref"] * (1 + G.TP2),
                              "opened": date, "tp_done": [], "shape": shape,
                              "entry_px_raw": px, "entry_shares": shares, "fee_buy": fee,
                              "signal_date": pd_.get("signal_date", date),
                              "exec_open": float(px),
                              "exec_is_next_bar_open": bool(
                                  idxmap[code].get(date) is not None
                                  and idxmap[code].get(pd_.get("signal_date", date)) is not None
                                  and idxmap[code][date] == idxmap[code][pd_.get("signal_date", date)] + 1)})
            trades.append({"date": date, "code": code, "side": "buy", "shares": shares,
                           "price": round(px, 3), "exec_price": round(eff_px, 4),
                           "pnl": 0.0, "reason": f"买入-{shape}",
                           "opened": date, "signal_date": pd_.get("signal_date", date),
                           "exec_price_source": "T+1_open",
                           "fee": round(fee, 4), "commission": round(cb["commission"], 4),
                           "transfer_fee": round(cb["transfer_fee"], 4),
                           "slippage_cost": round(shares * px * slip, 4),
                           "exec_is_next_bar_open": bool(
                               idxmap[code].get(date) is not None
                               and idxmap[code].get(pd_.get("signal_date", date)) is not None
                               and idxmap[code][date] == idxmap[code][pd_.get("signal_date", date)] + 1)})
            day_risk += R * shares
        pending = []

        # ---------- 出场信号判定（T日收盘）----------
        for p in list(positions):
            m = market.get(p["code"])
            if m is None:
                continue
            i = idxmap[p["code"]].get(date)
            if i is None:
                continue
            op, hi, lo = m["o"][i], m["h"][i], m["l"][i]
            px = m["c"][i]
            reason = None; rs = 0.0; sell_px = None
            if lo <= p["stop"]:
                sell_px = min(op, lo); reason = "止损"; rs = 1.0
            elif not args.no_tp:
                if p["tp2"] and hi >= p["tp2"] and "tp2" not in p["tp_done"]:
                    sell_px = max(op, min(p["tp2"], hi)); reason = "止盈2清仓"; rs = 1.0
                elif p["tp1"] and hi >= p["tp1"] and "tp1" not in p["tp_done"]:
                    sell_px = max(op, min(p["tp1"], hi)); reason = "止盈1减1/3"; rs = G.TP_RATIO
            if reason is None and args.variant != "no_ma_exit":
                m30 = m["ma30"][i]
                if not np.isnan(m30) and px < m30:
                    reason = "MA30破位清仓"; rs = 1.0
            if reason is None and args.variant != "no_ma_exit":
                m20 = m["ma20"][i]
                if not np.isnan(m20) and px < m20:
                    slp = m["slope20"][i]
                    if np.isnan(slp) or slp < 0:
                        reason = "MA20破位减半"; rs = 0.5
            if reason and rs > 0:
                funnel["exit_" + reason.split("(")[0]] += 1
                if sell_px is None:
                    sell_px = px
                ss = int(p["shares"] * rs / 100) * 100
                if rs >= 1.0:
                    ss = p["shares"]
                if ss > 0 and not p.get("pending_sell"):
                    # === v2 修正 ===
                    # 原实现：出场用信号K线自身的收盘/最高/最低价成交，却把
                    # exec_price_source 硬编码成 T+1_open（实测 343/396 笔取当根收盘）。
                    # 现在：T日收盘出信号 -> 挂单 -> T+1开盘成交，现金与持仓同步在T+1更新。
                    pending_sells.append({"code": p["code"], "pos": p, "shares": ss,
                                          "reason": reason, "signal_date": date,
                                          "sig_px": float(sell_px)})
                    p["pending_sell"] = True
                    if reason.startswith("止盈1"):
                        p["tp_done"].append("tp1")
                    if reason.startswith("止盈2"):
                        p["tp_done"].append("tp2")
                continue
            if p["shares"] > 0 and px >= p["cost"] * 1.10:
                p["stop"] = max(p["stop"], p["cost"])


        # ---------- 生成明日候选：漏斗池 ∩ 形态信号 ----------
        if len(positions) < G.MAX_POSITIONS:
            slot = G.MAX_POSITIONS - len(positions) - len(pending)
            if slot > 0 and cash > args.capital * 0.1:
                cands = []
                scan_codes = (set(market.keys()) if args.no_funnel else today_pool)
                for code in scan_codes:
                    m = market.get(code)
                    if m is None:
                        continue
                    if any(q["code"] == code for q in positions):
                        continue
                    i = idxmap[code].get(date)
                    if i is None:
                        continue
                    sh = shapes[code][i]
                    if not sh:
                        continue
                    c = m["c"][i]
                    if not (G.PRICE_MIN <= c <= G.PRICE_MAX):
                        continue
                    if m["amt"][i] / 1e5 < G.AMOUNT_MIN_YI:
                        continue
                    cands.append({"code": code, "shape": sh, "ref": c,
                                  "amt": float(m["amt"][i]), "signal_date": date})
                cands.sort(key=lambda x: (-x["amt"], x["code"]))
                pending = cands[:slot]
                funnel["pool_scan"] += len(scan_codes)
                funnel["pool_shape_hit"] += len(cands)

        # ---------- 净值 ----------
        mv = sum(market[q["code"]]["c"][idxmap[q["code"]][date]] * q["shares"]
                 for q in positions if q["code"] in market and date in idxmap.get(q["code"], {}))
        total = cash + mv
        nav.append({"date": date, "total": round(total, 2), "cash": round(cash, 2),
                    "position_value": round(mv, 2), "n": len(positions),
                    "gross_exposure": round(mv / total, 6) if total else 0.0})
        current_pool = next_pool
        if len(nav) % args.log_every == 0:
            print(f"  [{date}] ¥{total:,.0f} 现金¥{cash:,.0f} 持仓{len(positions)} "
                  f"成交{len(trades)} 池{len(today_pool)}", flush=True)

    # ---------- 汇总 ----------
    sells = [t for t in trades if t["side"] == "sell"]
    wins = [t for t in sells if t["pnl"] > 0]
    losses = [t for t in sells if t["pnl"] <= 0]
    peak = 0.0; mdd = 0.0
    for x in nav:
        peak = max(peak, x["total"])
        if peak:
            mdd = min(mdd, x["total"] / peak - 1)
    final = nav[-1]["total"] if nav else args.capital
    res = {
        "method": ("v1.6 Gate0 纯买点(无漏斗对照)" if args.no_funnel
                   else "v1.6 Gate0 + 漏斗硬过滤(方案1)"),
        "variant": args.variant, "rail": args.rail, "capital": args.capital,
        "start": args.start, "end": args.end,
        "final": round(final, 2),
        "return_pct": round((final / args.capital - 1) * 100, 2),
        "mdd_pct": round(mdd * 100, 2),
        "n_trades": len(trades), "n_buys": len(trades) - len(sells),
        "n_sells": len(sells), "n_wins": len(wins), "n_losses": len(losses),
        "win_rate": round(len(wins) / len(sells) * 100, 2) if sells else 0,
        "total_pnl": round(sum(t["pnl"] for t in sells), 2),
        "avg_pool_size": round(float(avg_pool), 1),
        "funnel": dict(funnel),
        "pool_snapshot": pool_snapshot,
        "nav_last": nav[-6:] if nav else [],
    }
    outdir = args.outdir or f"{G.WORKSPACE}/a_stock_plan/backtest/r8_evidence"
    os.makedirs(outdir, exist_ok=True)
    seg = f"{args.start}_{args.end}"
    import csv as _csv
    nav_csv = os.path.join(outdir, f"nav_{seg}.csv")
    with open(nav_csv, "w", encoding="utf-8", newline="") as f:
        w = _csv.writer(f)
        w.writerow(["trade_date", "cash", "position_value", "nav", "n_positions", "gross_exposure"])
        for x in nav:
            w.writerow([x["date"], x["cash"], x["position_value"], x["total"], x["n"], x["gross_exposure"]])
    tr_csv = os.path.join(outdir, f"trades_{seg}.csv")
    cols = ["code","entry_date","entry_price","entry_price_exec","exit_date","exit_price","exit_price_exec","qty",
            "hold_days","gross_pnl","commission","stamp_tax","transfer_fee","slippage_cost","net_pnl",
            "exit_reason","exec_price_source","signal_date"]
    # 修 R8 缺陷单§2：entry_price 必须取该腿真实入场价（entry_price_raw），
    # 不能用「按代码缓存的首次入场价」。
    buys = {}
    for t in trades:
        if t["side"] == "buy":
            buys.setdefault(t["code"], []).append(t)
    with open(tr_csv, "w", encoding="utf-8", newline="") as f:
        w = _csv.writer(f)
        w.writerow(cols)
        for t in trades:
            if t["side"] != "sell":
                continue
            bl = buys.get(t["code"], [])
            # 取该腿对应的买入腿（按 opened 匹配），无则退回该代码首个买入腿
            b = None
            for cand in bl:
                if cand.get("opened") == t.get("opened"):
                    b = cand
                    break
            if b is None:
                b = bl[0] if bl else {}
            w.writerow([t["code"], t.get("opened", ""),
                        b.get("price", ""), b.get("exec_price", ""),
                        t.get("exec_date", t.get("date", "")), t.get("price", ""), t.get("exec_price", ""), t["shares"],
                        t.get("hold_days", ""), t.get("gross_pnl", ""),
                        t.get("commission_total", ""), t.get("stamp_tax", ""), t.get("transfer_fee", ""),
                        t.get("slippage_cost", ""), t.get("net_pnl_roundtrip", t.get("pnl", "")),
                        t.get("reason", ""), t.get("exec_price_source", ""), t.get("signal_date", "")])
    cost_sum = {
        "commission_total": round(sum(t.get("commission_total", 0) for t in trades if t["side"] == "sell"), 2),
        "stamp_tax_total": round(sum(t.get("stamp_tax", 0) for t in trades if t["side"] == "sell"), 2),
        "transfer_fee_total": round(sum(t.get("transfer_fee", 0) for t in trades if t["side"] == "sell"), 2),
        "slippage_total": round(sum(t.get("slippage_cost", 0) for t in trades if t["side"] == "sell"), 2),
    }
    cost_sum["total_cost"] = round(cost_sum["commission_total"] + cost_sum["stamp_tax_total"]
                                    + cost_sum["transfer_fee_total"] + cost_sum["slippage_total"], 2)
    cost_sum["pct_capital"] = round(cost_sum["total_cost"] / args.capital * 100, 3)
    cost_sum["caliber"] = "治理补充v2.2 股票腿：佣金0.025%(下限5元)+印花税卖出分段+过户费0.001%双边+滑点单边5bp"
    res["cost_breakdown"] = cost_sum
    res["slippage_bp"] = args.slippage_bp
    res["fin_factors"] = FIN_FACTORS
    res["exit_fill_t1_open"] = EXIT_FILL_T1_OPEN
    res["max_trades_per_year"] = args.max_trades_per_year
    res["min_order_amt"] = args.min_order_amt
    res["tag"] = args.tag
    import hashlib as _hl
    res["script_sha256"] = _hl.sha256(open(__file__, "rb").read()).hexdigest()
    from datetime import datetime as _dt
    res["run_timestamp"] = _dt.now().isoformat(timespec="seconds")
    res["nav_csv"] = nav_csv
    res["trades_csv"] = tr_csv
    res["nav"] = nav
    res["trade_log"] = trades
    # 年末未平仓持仓（成本列，供 nav 对账）
    open_positions_end = [{"code": q["code"], "shares": q["shares"],
                          "cost_price": round(q["cost"], 4),
                          "opened": q["opened"]}
                         for q in positions]
    open_mv = sum(q["shares"] * market[q["code"]]["c"][idxmap[q["code"]][dates[-1]]]
                  for q in positions if q["code"] in market and dates[-1] in idxmap.get(q["code"], {}))
    res["open_positions_end"] = open_positions_end
    res["open_positions_end_mv"] = round(open_mv, 2)
    # ---- 个股归因（按代码聚合已实现净盈亏）----
    by_code = defaultdict(float)
    for t in trades:
        if t["side"] == "sell":
            by_code[t["code"]] += float(t.get("net_pnl_roundtrip", t.get("pnl", 0)))
    tot_realized = sum(by_code.values())
    contrib = sorted(by_code.items(), key=lambda kv: -kv[1])
    top5 = contrib[:5]
    res["attribution_by_code"] = {k: round(v, 2) for k, v in contrib}
    res["top5_contrib"] = [{"code": k, "net_pnl": round(v, 2),
                             "share_of_realized_pct": round(v / tot_realized * 100, 2) if tot_realized else 0}
                            for k, v in top5]
    res["top5_share_pct"] = round(sum(v for _, v in top5) / tot_realized * 100, 2) if tot_realized else 0
    res["max_single_share_pct"] = round(top5[0][1] / tot_realized * 100, 2) if tot_realized and top5 else 0
    # ---- R8c 口径：平仓净盈亏 + 年末持仓未实现 = nav 变动 ----
    unrealized = 0.0
    for q in open_positions_end:
        m = market.get(q["code"])
        if m is None or dates[-1] not in idxmap.get(q["code"], {}):
            continue
        i = idxmap[q["code"]][dates[-1]]
        unrealized += (float(m["c"][i]) - q["cost_price"]) * q["shares"]
    res["r8c_reconciliation"] = {
        "realized_net_pnl": round(tot_realized, 2),
        "unrealized_end": round(unrealized, 2),
        "sum": round(tot_realized + unrealized, 2),
        "nav_change": round(final - args.capital, 2),
        "residual": round(final - args.capital - (tot_realized + unrealized), 2),
        "residual_pct_capital": round((final - args.capital - (tot_realized + unrealized)) / args.capital * 100, 4),
    }
    # ---- 换手统计 ----
    buy_amt = sum(float(t["exec_price"]) * int(t["shares"]) for t in trades if t["side"] == "buy")
    sell_amt = sum(float(t["exec_price"]) * int(t["shares"]) for t in trades if t["side"] == "sell")
    res["turnover"] = {
        "n_buy_events": len([t for t in trades if t["side"] == "buy"]),
        "n_sell_events": len([t for t in trades if t["side"] == "sell"]),
        "n_events_total": len(trades),
        "buy_amount": round(buy_amt, 2),
        "sell_amount": round(sell_amt, 2),
        "turnover_x": round((buy_amt + sell_amt) / args.capital, 2),
        "avg_order_amount": round((buy_amt + sell_amt) / 2 / max(1, len([t for t in trades if t["side"] == "buy"])), 2),
        "min_order_amount": round(min([float(t["exec_price"]) * int(t["shares"]) for t in trades if t["side"] == "buy"] or [0]), 2),
    }
    res["hold_days_median"] = int(np.median([t["hold_days"] for t in trades if t["side"] == "sell" and "hold_days" in t])) if any(t["side"] == "sell" for t in trades) else 0
    out = os.path.join(outdir, f"bt_{seg}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print("\n" + "=" * 60, flush=True)
    print(f"变体 {args.variant} | {args.rail}轨 | 本金 ¥{args.capital:,.0f} | {args.start}→{args.end}", flush=True)
    print(f"期末 ¥{final:,.2f} | 收益 {res['return_pct']:+.2f}% | 最大回撤 {res['mdd_pct']:.2f}%", flush=True)
    print(f"交易 {len(trades)} 笔（买{res['n_buys']}/卖{res['n_sells']}）| 胜率 {res['win_rate']:.1f}% "
          f"| 已实现盈亏 ¥{res['total_pnl']:,.2f}", flush=True)
    print(f"日均入池 {avg_pool:.0f} 只 | 漏斗扫描 {funnel.get('pool_scan',0)} | "
          f"形态命中 {funnel.get('pool_shape_hit',0)}", flush=True)
    print(f"结果: {out} | 耗时 {(time.time()-t0)/60:.1f}min", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
