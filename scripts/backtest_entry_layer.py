#!/usr/bin/env python3
"""入场层实验（v1.6 口径）· 对照「无排序基线」

背景：
  backtest_gate0.run() 的入场候选取 market.items() 顺序的前 N 个命中者，
  即 ts_code 升序（000001.SZ 在 600519.SH 之前）——**没有评分、没有排序、没有板块过滤**。
  所以 Gate 0 实际验证的是「按代码顺序买第一只命中形态的票」，
  而不是方法论里写的「评分排序 + 板块 TOP10 + 硬否决」。

本脚本实现三个可对照的入场层变体，用同一份行情/同一套出场规则跑，
  检验「入场层补上真实规则」能否把超额从 -60% 拉到 ≥5% 门禁附近。

变体：
  baseline    原样：ts_code 升序命中即买（复现 Gate 0 口径）
  score_rank  按可复现的技术面评分排序（动量/位置/量能/形态强度），取前 N
  industry   板块去重：同一行业最多 2 只（模拟「板块 TOP10」精神，抑制同题材扎堆）
  score_ind  评分 + 行业分散（生产口径最接近的组合）

评分口径（只用行情里可得的量，不引入未来函数）：
  1) 60 日动量（20%）   相对 hi20/lo20 的位置
  2) 20 日趋势（20%）   收盘 vs MA20、MA20 斜率
  3) 量能（20%）        当日量 / 5 日均量
  4) 形态强度（25%）    突破 > 企稳 > 回踩，各形态加分不同
  5) 相对强弱（15%）    过去 20 日涨幅，减去全市场当日中位涨幅
  全部按截面排名归一化到 0-100，不用绝对阈值，避免年份间漂移。

用法：
  python3 backtest_entry_layer.py --variant score_rank --start 20160101 --end 20191231
"""
import os
import sys
import json
import time
import argparse
from collections import defaultdict

import numpy as np

WORKSPACE = "/home/YDL/.openclaw/workspace"
CACHE_DIR = f"{WORKSPACE}/cache_temp/tushare_replay"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backtest_gate0 as bt


# ---------------- 评分参数 ----------------
MOMENTUM_WINDOW = 60
MAX_INDUSTRY_PER_DAY = 2      # 同一行业每日最多买入数（industry 变体）
SCORE_WEIGHTS = {
    "position": 0.20,     # 20 日区间位置
    "trend": 0.20,        # 收盘 vs MA20 + MA20 斜率
    "volume": 0.20,       # 量能放大
    "shape": 0.25,        # 形态强度
    "rel": 0.15,          # 相对全市场中位涨幅
}
SHAPE_SCORE = {"突破": 1.0, "企稳": 0.65, "回踩": 0.40}
SHAPE_SCORE_REV = {"回踩": 1.0, "企稳": 0.65, "突破": 0.40}
SHAPE_ONLY = {"only_breakout": "突破", "only_pullback": "回踩", "only_base": "企稳"}
RANKED_VARIANTS = ("score_rank", "score_ind", "score_low", "score_no_rel",
                    "only_breakout", "only_pullback", "only_base")

# ---------------- C1 环境闸门（v1.6 §1.1）----------------
INDEX_MA = 20
SLOPE_CONFIRM_DAYS = 2
UP_STOCKS_STRONG = 2000
UP_STOCKS_WEAK = 1000
TURNOVER_EXPAND = 1.2
TURNOVER_SHRINK = 0.8
ENV_K_STRONG = 1.3
ENV_K_NORMAL = 1.0
ENV_K_WEAK = 0.6
ENV_K_RISK = 0.0
TOTAL_CAP_BY_K = {1.3: 1.00, 1.0: 0.60, 0.6: 0.40, 0.0: 0.00}
INDEX_DROP_CANCEL = 0.015


def build_env_gate(market, index, dates):
    """C1 环境闸门：每个交易日算出 K 系数和总仓上限
    信号（按 v1.6 §1.1）：
      - 沪深300 收盘 vs MA20（斜率确认 2 根）
      - 全市场上涨家数（strong 2000 / weak 1000）
      - 成交额相对 20 日均值的放大/萎缩
    """
    idx_dates = sorted(index)
    idx_ma = {}
    arr = np.array([index[d] for d in idx_dates])
    for i in range(INDEX_MA, len(idx_dates)):
        idx_ma[idx_dates[i]] = float(arr[i - INDEX_MA:i].mean())
    # 全市场当日涨跌幅 + 成交额
    up_count = {}
    amt_sum = {}
    for d in dates:
        u = 0; a = 0.0
        for code, m in market.items():
            i = m["idx"].get(d)
            if i is None:
                continue
            pc = m["pc"][i]
            if pc and pc > 0 and m["c"][i] > pc:
                u += 1
            a += m["amt"][i]
        up_count[d] = u
        amt_sum[d] = a
    # 成交额 20 日均
    amt_avg = {}
    for i, d in enumerate(dates):
        if i >= 20:
            amt_avg[d] = sum(amt_sum[x] for x in dates[i - 20:i]) / 20.0
    gate = {}
    for d in dates:
        k = ENV_K_NORMAL
        reason = "中性"
        iv = index.get(d)
        ma = idx_ma.get(d)
        if iv is None or ma is None:
            gate[d] = {"k": ENV_K_NORMAL, "cap": TOTAL_CAP_BY_K[ENV_K_NORMAL], "reason": "指数数据缺失"}
            continue
        # 指数在 MA20 上方 + 斜率向上 → 强
        above = iv > ma
        slope_up = False
        # 斜率确认：MA20 连续 2 根向上
        cnt = 0
        for j in range(len(idx_dates) - 1, -1, -1):
            if idx_dates[j] > d:
                continue
            if j == 0:
                break
            if idx_ma.get(idx_dates[j], 0) > 0 and j - 1 >= INDEX_MA:
                prev = float(arr[j - 1 - INDEX_MA:j - 1].mean())
                if idx_ma[idx_dates[j]] > prev:
                    cnt += 1
                    if cnt >= SLOPE_CONFIRM_DAYS:
                        slope_up = True
                        break
                else:
                    break
        u = up_count.get(d, 0)
        av = amt_avg.get(d)
        amt_ratio = (amt_sum.get(d, 0.0) / av) if av else 1.0
        if above and slope_up and u >= UP_STOCKS_STRONG and amt_ratio >= TURNOVER_EXPAND:
            k = ENV_K_STRONG; reason = f"指数>MA20+斜率向上/上涨{u}家/量比{amt_ratio:.2f}"
        elif (not above) and u <= UP_STOCKS_WEAK and amt_ratio <= TURNOVER_SHRINK:
            k = ENV_K_RISK; reason = f"指数<MA20/上涨仅{u}家/量比{amt_ratio:.2f}"
        elif above and u >= UP_STOCKS_STRONG:
            k = ENV_K_STRONG; reason = f"指数>MA20/上涨{u}家"
        elif not above and u <= UP_STOCKS_WEAK:
            k = ENV_K_WEAK; reason = f"指数<MA20/上涨仅{u}家"
        gate[d] = {"k": k, "cap": TOTAL_CAP_BY_K[k], "reason": reason}
    return gate


def load_industry_map():
    """ts_code → 行业名（来自 stock_basic 缓存）"""
    out = {}
    for f in os.listdir(CACHE_DIR):
        if not (f.startswith("stock_basic_") and f.endswith(".json")):
            continue
        try:
            d = json.load(open(os.path.join(CACHE_DIR, f)))
        except Exception:
            continue
        if not isinstance(d, list) or not d:
            continue
        for r in d:
            code = r.get("ts_code")
            ind = r.get("industry")
            if code and ind and str(ind) not in ("", "None"):
                out[code] = str(ind)
        if len(out) > 5000:
            break
    return out


def _rank_pct(vals):
    """把一组数值转成 0-1 的截面排名（并列取平均），NaN → 0"""
    arr = np.array(vals, dtype=float)
    out = np.zeros(len(arr))
    valid = ~np.isnan(arr)
    if valid.sum() == 0:
        return out
    idx = np.where(valid)[0]
    order = np.argsort(arr[idx], kind="mergesort")
    ranks = np.empty(len(idx))
    ranks[order] = np.arange(len(idx))
    # 并列平均
    sv = arr[idx][order]
    i = 0
    while i < len(sv):
        j = i
        while j + 1 < len(sv) and sv[j + 1] == sv[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2.0
        i = j + 1
    denom = max(len(idx) - 1, 1)
    out[idx] = ranks / denom
    return out


def build_score_arrays(market, shapes, dates, reverse_shape=False, drop_rel=False):
    """预计算每个 code 每个交易日的评分（0-100）"""
    # 全市场当日中位涨幅（相对强弱基准）
    med_ret = {}
    for d in dates:
        rets = []
        for code, m in market.items():
            i = m["idx"].get(d)
            if i is None or i < 1:
                continue
            pc = m["pc"][i]
            if pc and pc > 0:
                rets.append(m["c"][i] / pc - 1.0)
        if rets:
            med_ret[d] = float(np.median(rets))
    med_ret = defaultdict(lambda: 0.0, med_ret)

    scores = {}
    shape_score = SHAPE_SCORE_REV if reverse_shape else SHAPE_SCORE
    for code, m in market.items():
        n = len(m["c"])
        c = m["c"]; pc = m["pc"]; v = m["v"]; amt = m["amt"]
        ma20 = m["ma20"]; slope20 = m["slope20"]
        hi20 = m["hi20"]; lo20 = m["lo20"]; vol5 = m["vol5"]
        sc = np.full(n, np.nan)
        for i in range(MOMENTUM_WINDOW, n):
            d = m["dates"][i]
            sh = shapes[code][i]
            if not sh:
                continue
            # 1) 20 日区间位置
            hh, ll = hi20[i], lo20[i]
            if np.isnan(hh) or np.isnan(ll) or hh <= ll:
                continue
            pos = (c[i] - ll) / (hh - ll)
            # 2) 趋势：收盘 vs MA20 + MA20 斜率方向
            if np.isnan(ma20[i]) or ma20[i] <= 0:
                continue
            trend = (c[i] / ma20[i] - 1.0)
            trend = max(-0.10, min(0.10, trend * 3.0)) / 0.10 * 0.5 + 0.5
            sl = slope20[i]
            if not np.isnan(sl) and sl > 0:
                trend = min(1.0, trend + 0.15)
            elif not np.isnan(sl) and sl < 0:
                trend = max(0.0, trend - 0.15)
            # 3) 量能
            v5 = vol5[i - 1] if i >= 1 else np.nan
            if np.isnan(v5) or v5 <= 0:
                continue
            vr = v[i] / v5
            vol = max(0.0, min(1.0, (vr - 0.6) / 1.4))
            # 4) 形态强度
            shape = shape_score.get(sh, 0.3)
            # 5) 相对强弱：20 日涨幅 - 当日市场中位
            ret20 = (c[i] / c[i - 20] - 1.0) if c[i - 20] else 0.0
            rel = ret20 - med_ret[d]
            rel = max(0.0, min(1.0, (rel + 0.30) / 0.60))
            # 合成（各分项已归一到 0-1）
            ww = dict(SCORE_WEIGHTS)
            if drop_rel:
                ww["rel"] = 0.0
                ww["position"] = 0.25
                ww["trend"] = 0.25
                ww["volume"] = 0.25
                ww["shape"] = 0.25
            s = (ww["position"] * pos
                 + ww["trend"] * trend
                 + ww["volume"] * vol
                 + ww["shape"] * shape
                 + ww["rel"] * rel)
            sc[i] = s * 100.0
        scores[code] = sc
    return scores


def run_entry(market, dates, capital=50000.0, variant="baseline",
              start=None, end=None, use_tp=True, ma30_confirm=2, ma20_half=True,
              improved=False, atr_stop=False, industry_map=None, scores=None,
              shapes=None, log_every=100000, verbose=False, env_gate=None,
              index=None):
    """在 bt.run 基础上替换入场候选的挑选逻辑"""
    if shapes is None:
        shapes = {c: bt.shape_signals(m) for c, m in market.items()}
    if scores is None and variant in RANKED_VARIANTS:
        scores = build_score_arrays(market, shapes, dates,
                                    reverse_shape=variant == "score_low",
                                    drop_rel=variant == "score_no_rel")

    stops = {c: bt.compute_stop_arrays(m) for c, m in market.items()}
    idxmap = {c: {d: i for i, d in enumerate(m["dates"])} for c, m in market.items()}

    ratio = bt.RISK_PER_TRADE_SWING
    budget = capital * ratio
    cap_ratio = bt.SINGLE_STOCK_CAP_RATIO
    pf_ratio = bt.PORTFOLIO_RISK_CAP_RATIO

    cash = capital
    positions = []
    trades = []
    nav = []
    pending = []
    day_risk = 0.0
    funnel = defaultdict(int)
    ind_used = defaultdict(int)      # date → {industry: count}
    env_stats = defaultdict(int)

    for di, date in enumerate(dates):
        if start and date < start:
            continue
        if end and date > end:
            break
        day_risk = 0.0
        ind_used[date] = defaultdict(int)

        # ---------- 出场（与 bt.run 完全一致）----------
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
            elif use_tp:
                if p["tp2"] and hi >= p["tp2"] and "tp2" not in p["tp_done"]:
                    sell_px = max(op, min(p["tp2"], hi)); reason = "止盈2清仓"; rs = 1.0
                elif p["tp1"] and hi >= p["tp1"] and "tp1" not in p["tp_done"]:
                    sell_px = max(op, min(p["tp1"], hi)); reason = "止盈1减1/3"; rs = bt.TP_RATIO
            if reason is None and ma30_confirm > 0:
                m30 = m["ma30"][i]
                if not np.isnan(m30) and px < m30:
                    if improved:
                        m20 = m["ma20"][i]
                        if not np.isnan(m20) and m20 < px:
                            p["stop"] = max(p["stop"], m20)
                        reason = None
                    elif ma30_confirm <= 1:
                        reason = "MA30破位清仓"; rs = 1.0
                    else:
                        slp = m["slope20"][i]
                        if not (not np.isnan(slp) and slp > 0):
                            reason = "MA30破位清仓"; rs = 1.0
                        else:
                            below = 0; j = i
                            while j >= 0 and not np.isnan(m["ma20"][j]) and m["c"][j] < m["ma20"][j]:
                                below += 1; j -= 1
                            if below >= 2:
                                reason = "MA30破位(连续2根)清仓"; rs = 1.0
            if reason is None and ma20_half:
                m20 = m["ma20"][i]
                if not np.isnan(m20) and px < m20:
                    slp = m["slope20"][i]
                    if np.isnan(slp) or slp < 0:
                        reason = "MA20破位减半"; rs = 0.5
                    else:
                        below = 0; j = i
                        while j >= 0 and not np.isnan(m["ma20"][j]) and m["c"][j] < m["ma20"][j]:
                            below += 1; j -= 1
                        if below >= 2:
                            reason = "MA20破位(连续2根)减半"; rs = 0.5
            if reason and rs > 0:
                funnel["exit_" + reason.split("(")[0]] += 1
                if sell_px is None:
                    sell_px = px
                ss = int(p["shares"] * rs / 100) * 100
                if rs >= 1.0:
                    ss = p["shares"]
                if ss > 0:
                    amt = ss * sell_px
                    fee = max(amt * bt.FEE_RATE, bt.MIN_FEE) + amt * bt.STAMP_TAX
                    pnl = (sell_px - p["cost"]) * ss - fee
                    cash += amt - fee
                    trades.append({"date": date, "code": p["code"], "side": "sell",
                                   "shares": ss, "price": round(sell_px, 3),
                                   "pnl": round(pnl, 2), "reason": reason,
                                   "cost": p["cost"], "opened": p["opened"], "fee": round(fee, 2)})
                    if reason.startswith("止盈1"):
                        p["tp_done"].append("tp1")
                    if reason.startswith("止盈2"):
                        p["tp_done"].append("tp2")
                    p["shares"] -= ss
                    if p["shares"] <= 0:
                        positions.remove(p)
                continue
            if p["shares"] > 0 and px >= p["cost"] * 1.10:
                p["stop"] = max(p["stop"], p["cost"])

        # ---------- 环境闸门：总仓上限 + 单日大跌停买 ----------
        cur_cap_ratio = 1.0
        env_k = None
        if env_gate is not None:
            g = env_gate.get(date)
            if g:
                env_k = g["k"]; cur_cap_ratio = g["cap"]
                env_stats[f"k_{g['k']}"] += 1
            if index is not None:
                prev = None
                for d2 in reversed(dates[:di]):
                    if d2 in index:
                        prev = index[d2]; break
                if prev and index.get(date) and (index[date] / prev - 1) < -INDEX_DROP_CANCEL:
                    pending = []
                    funnel["index_drop_cancel"] += 1
                    env_stats["index_drop_cancel"] += 1

        # ---------- 入场执行（次日开盘）----------
        for pd_ in pending:
            if len(positions) >= bt.MAX_POSITIONS:
                break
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
                shape = "回踩"
            stop = stops[code][i]
            if atr_stop:
                a = m["atr14"][i]
                if not np.isnan(a):
                    atr_stop_px = px - 2.0 * a
                    hard = px * (1 - bt.STOP_LOSS_PCT)
                    cand = [x for x in (atr_stop_px, hard) if 0 < x < px]
                    if cand:
                        stop = max(cand)
            if np.isnan(stop) or stop >= px:
                funnel["no_stop"] += 1
                continue
            R = px - stop
            pf_used = 0.0
            for q in positions:
                qm = market.get(q["code"])
                qi = idxmap[q["code"]].get(date)
                if qm is not None and qi is not None:
                    pf_used += max(0.0, qm["c"][qi] - q["stop"]) * q["shares"]
            pf_cap = capital * pf_ratio
            if pf_used >= pf_cap:
                funnel["pf_cap_block"] += 1
                continue
            cap_yuan = capital * cap_ratio
            if px * 100 > cap_yuan:
                funnel["lot_over_cap"] += 1
                continue
            shares = min(int(budget / R / 100) * 100, int(cap_yuan / px / 100) * 100)
            if shares < 100:
                funnel["lt_1lot"] += 1
                continue
            if pf_used + R * shares > pf_cap:
                shares = int((pf_cap - pf_used) / R / 100) * 100
                if shares < 100:
                    continue
            if day_risk + R * shares > capital * bt.CONCURRENT_RISK_CAP:
                funnel["day_risk_block"] += 1
                continue
            amt = shares * px
            fee = max(amt * bt.FEE_RATE, bt.MIN_FEE)
            if amt + fee > cash:
                funnel["no_cash"] += 1
                continue
            # 总仓上限（v1.6：K 系数对应总仓比例）
            if env_gate is not None:
                mv_now = 0.0
                for q in positions:
                    qm = market.get(q["code"]); qi = idxmap[q["code"]].get(date)
                    if qm is not None and qi is not None:
                        mv_now += qm["c"][qi] * q["shares"]
                if (mv_now + amt) > capital * cur_cap_ratio:
                    funnel["total_cap_block"] += 1
                    continue
            cash -= amt + fee
            positions.append({"code": code, "shares": shares, "cost": px, "stop": stop,
                              "tp1": pd_["ref"] * (1 + bt.TP1), "tp2": pd_["ref"] * (1 + bt.TP2),
                              "opened": date, "tp_done": [], "shape": shape,
                              "industry": pd_.get("industry", "")})
            trades.append({"date": date, "code": code, "side": "buy", "shares": shares,
                           "price": round(px, 3), "pnl": 0.0, "reason": f"买入-{shape}",
                           "cost": px, "opened": date})
            day_risk += R * shares
        pending = []

        # ---------- 生成明日候选（这里换掉排序逻辑）----------
        if len(positions) < bt.MAX_POSITIONS:
            slot = bt.MAX_POSITIONS - len(positions) - len(pending)
            if slot > 0 and cash > capital * 0.1:
                cands = []
                for code, m in market.items():
                    funnel["scan"] += 1
                    if any(q["code"] == code for q in positions):
                        continue
                    i = idxmap[code].get(date)
                    if i is None:
                        continue
                    sh = shapes[code][i]
                    if not sh:
                        continue
                    c = m["c"][i]
                    if not (bt.PRICE_MIN <= c <= bt.PRICE_MAX):
                        continue
                    if m["amt"][i] / 1e5 < bt.AMOUNT_MIN_YI:
                        continue
                    sc = scores[code][i] if scores is not None else None
                    cands.append({"code": code, "shape": sh, "ref": c, "score": sc,
                                  "industry": (industry_map or {}).get(code, "")})
                # 形态白名单
                if variant in SHAPE_ONLY:
                    want = SHAPE_ONLY[variant]
                    cands = [x for x in cands if x["shape"] == want]
                # 排序
                if variant in RANKED_VARIANTS and scores is not None:
                    if variant == "score_low":
                        # 反评分：分数越低越优先（超跌优先）
                        cands.sort(key=lambda x: (x["score"] if x["score"] is not None else 999, x["code"]))
                    else:
                        cands.sort(key=lambda x: (-(x["score"] if x["score"] is not None else -1), x["code"]))
                if variant in ("industry", "score_ind", "score_low", "only_breakout",
                               "only_pullback", "only_base", "score_no_rel"):
                    # 行业分散：同行业每日最多 N 只（按分数优先）
                    kept = []
                    ic = defaultdict(int)
                    for x in cands:
                        ind = x.get("industry") or "_NA"
                        if ic[ind] >= MAX_INDUSTRY_PER_DAY:
                            funnel["ind_dedup"] += 1
                            continue
                        ic[ind] += 1
                        kept.append(x)
                        if len(kept) >= slot:
                            break
                    cands = kept
                else:
                    cands = cands[:slot]
                pending = cands

        # ---------- 净值 ----------
        mv = 0.0
        for q in positions:
            qm = market.get(q["code"])
            qi = idxmap[q["code"]].get(date)
            if qm is not None and qi is not None:
                mv += qm["c"][qi] * q["shares"]
        total = cash + mv
        nav.append({"date": date, "total": round(total, 2), "cash": round(cash, 2),
                    "n": len(positions)})

    sells = [t for t in trades if t["side"] == "sell"]
    wins = [t for t in sells if t["pnl"] > 0]
    losses = [t for t in sells if t["pnl"] <= 0]
    peak = 0.0; mdd = 0.0
    for x in nav:
        peak = max(peak, x["total"])
        if peak:
            mdd = min(mdd, x["total"] / peak - 1)
    final = nav[-1]["total"] if nav else capital
    by_reason = defaultdict(lambda: [0, 0.0])
    for t in sells:
        by_reason[t["reason"]][0] += 1
        by_reason[t["reason"]][1] += t["pnl"]
    by_ind = defaultdict(lambda: [0, 0.0])
    for t in sells:
        ind = industry_map.get(t["code"], "_NA") if industry_map else "_NA"
        by_ind[ind][0] += 1
        by_ind[ind][1] += t["pnl"]
    return {
        "variant": variant, "capital": capital, "final": round(final, 2),
        "return_pct": round((final / capital - 1) * 100, 2),
        "mdd_pct": round(mdd * 100, 2),
        "trades": len(sells), "win_rate": round(len(wins) / len(sells) * 100, 2) if sells else 0,
        "avg_win": round(sum(t["pnl"] for t in wins) / len(wins), 2) if wins else 0,
        "avg_loss": round(sum(t["pnl"] for t in losses) / len(losses), 2) if losses else 0,
        "profit_factor": round(sum(t["pnl"] for t in wins) / abs(sum(t["pnl"] for t in losses)), 3)
                        if losses and sum(t["pnl"] for t in losses) else 0,
        "funnel": dict(funnel),
        "env_stats": dict(env_stats),
        "by_reason": {k: {"n": v[0], "pnl": round(v[1], 2), "avg": round(v[1] / v[0], 2)}
                      for k, v in by_reason.items()},
        "by_industry": {k: {"n": v[0], "pnl": round(v[1], 2), "avg": round(v[1] / v[0], 2)}
                        for k, v in sorted(by_ind.items(), key=lambda kv: kv[1][1])},
        "nav": nav, "trade_log": trades,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=50000.0)
    ap.add_argument("--start", default="20160101")
    ap.add_argument("--end", default="20191231")
    ap.add_argument("--variant", default="baseline")
    args = ap.parse_args()

    market = bt.load_market()
    adj = bt.load_adj()
    bt.apply_adjust(market, adj)
    for code, m in market.items():
        m["idx"] = {d: i for i, d in enumerate(m["dates"])}
    dates = sorted({d for x in market.values() for d in x["dates"]})
    print(f"市场 {len(market)} 只，日期 {len(dates)} 天", flush=True)

    ind_map = load_industry_map()
    print(f"行业映射 {len(ind_map)} 只", flush=True)

    shapes = {c: bt.shape_signals(m) for c, m in market.items()}
    scores = None
    if args.variant in RANKED_VARIANTS:
        t0 = time.time()
        scores = build_score_arrays(market, shapes, dates,
                                    reverse_shape=args.variant == "score_low",
                                    drop_rel=args.variant == "score_no_rel")
        print(f"评分计算完成 {time.time()-t0:.1f}s", flush=True)

    res = run_entry(market, dates, capital=args.capital, variant=args.variant,
                    start=args.start, end=args.end, use_tp=True, ma30_confirm=2,
                    ma20_half=True, improved=True, atr_stop=True,
                    industry_map=ind_map, scores=scores, shapes=shapes)

    idx = bt.load_index()
    ii = [d for d in sorted(idx) if args.start <= d <= args.end]
    ir = (idx[ii[-1]] / idx[ii[0]] - 1) * 100 if len(ii) > 1 else 0.0

    print(f"\n变体 {args.variant}｜本金 ¥{args.capital:,.0f}｜{args.start}→{args.end}")
    print(f"  期末      ¥{res['final']:,.0f}   收益 {res['return_pct']:+.2f}%")
    print(f"  沪深300   {ir:+.2f}%   超额 {res['return_pct']-ir:+.2f}%")
    print(f"  最大回撤  {res['mdd_pct']:.2f}%")
    print(f"  交易 {res['trades']} 笔  胜率 {res['win_rate']:.1f}%  盈亏比 {res['profit_factor']:.3f}")
    print(f"  均盈 ¥{res['avg_win']:,.0f}  均亏 ¥{res['avg_loss']:,.0f}")
    out = f"{WORKSPACE}/a_stock_plan/backtest/entry_layer_{args.variant}_{args.start}_{args.end}.json"
    json.dump(res, open(out, "w"), ensure_ascii=False, indent=1)
    print(f"  → {out}")


if __name__ == "__main__":
    main()
