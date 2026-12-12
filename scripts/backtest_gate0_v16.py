#!/usr/bin/env python3
"""Gate 0 回测引擎（v1.6 口径 + 低波过滤 + G3 安全垫）· 向量化版

数据：tushare 镜像逐交易日全市场日线 + 复权因子（fetch_full_market.py 拉的本地缓存）
      + 沪深300 指数日线（index_daily_*）用于 OOS 超额

口径（v1.6 锁档）：
  C1 环境闸门 K 系数 · C2 三形态 · C3 风险预算（1%/0.8%、单票30%、组合敞口6%）
  出场：止损 -8%（波段）· MA20 破位减半 · MA30 破位清仓 · 止盈 +12%/+20% 各减 1/3
  费用：佣金万2.5（最低5元）+ 卖出印花税万5

变体（--variant）：
  base      完整规格
  no_tp     去掉止盈阶梯（验证「赢的票拿不住」假设）
  ma30_1    MA30 单根破位即清仓（龙爪口径）
  ma20_half_off 关掉 MA20 减半
  fixed10k  单票上限固定 1 万（v1.5 口径，交叉验证）
  no_pf     关掉组合敞口上限

用法：
  python3 backtest_gate0.py --capital 50000 --start 20170101 --end 20261127 --variant base
"""
import os
import sys
import json
import time
import argparse
from collections import defaultdict

import numpy as np

WORKSPACE = "/vol2/YDL/.openclaw/workspace"
CACHE_DIR = f"{WORKSPACE}/cache_temp/tushare_replay"

# 加载日期窗口（由调用方在加载前设置，按文件名日期过滤以省内存）
# None = 不限制（向后兼容）。文件名形如 daily_20220104.json / adj_factor_20220104.json。
LOAD_DATE_FROM = None  # YYYYMMDD，含
LOAD_DATE_TO = None    # YYYYMMDD，含
# 严格日期命名文件（可用文件名做窗口快筛）；hash 命名文件一律按行内 trade_date 过滤
import re as _re
_DATE_NAMED_RE = _re.compile(r"^(daily|daily_basic|adj_factor)_\d{8}\.json$")
# 复权因子口径边界：trade_date < 此值的 hash-named adj_factor 一律排除。
# 12-07 遗留的 2019 及更早 hash 因子是「前复权」脏口径（as-of 基准不同），
# 与 2020 起 date-named 后复权（tushare 标准）混读会致前复权价错乱
# （2020 回测首曝：000651 入场 0.245 vs 真实 ~58，净值单日 ×46.7）。
ADJ_HASH_MIN_DATE = "20200101"

# ---------------- 参数（v1.6） ----------------
FEE_RATE = 0.00025
MIN_FEE = 5.0
STAMP_TAX = 0.0005

RISK_PER_TRADE_SWING = 0.010
RISK_PER_TRADE_TREND = 0.008
SINGLE_STOCK_CAP_RATIO = 0.30
PORTFOLIO_RISK_CAP_RATIO = 0.06
CONCURRENT_RISK_CAP = 0.020

STOP_LOSS_PCT = 0.08
ATR_STOP_MULTIPLE = 0.5
STOP_LOOKBACK = 10
TP1 = 0.12
TP2 = 0.20
TP_RATIO = 1.0 / 3.0

PRICE_MIN, PRICE_MAX = 5.0, 100.0
# --- v1.6 扩展：低波过滤（ATR14/股价 ≤ 阈值，None=不过滤）---
ATR_VOL_MAX = None      # 例 0.04
# --- v1.6 扩展：G3 止损安全垫 ---
MIN_ATR_SAFETY_MULTIPLE = 1.2
# 止损位距现价 < 1.2×ATR14 → 清仓降级为减半；连续 2 次触及同一止损位才全清
AMOUNT_MIN_YI = 0.5
MAX_POSITIONS = 10

PLATFORM_MIN_DAYS = 10
PLATFORM_MAX_DAYS = 30
PLATFORM_AMPLITUDE_MAX = 0.15
BREAKOUT_VOL_MULT = 1.3
BREAKOUT_BODY_RATIO_MIN = 0.50
BREAKOUT_UPPER_SHADOW_MAX = 0.50
BREAKOUT_POS20_MAX = 0.85
BREAKOUT_AMT_MIN_YI = 2.0
PULLBACK_VOL_LOW = 0.60
PULLBACK_VOL_HIGH = 0.80
PULLBACK_WICK_BODY_MAX = 0.30
PULLBACK_DIST_TO_SUPPORT_MAX = 0.02
BASE_SHRINK_DAYS = 5
BASE_SHRINK_VOL_MAX = 0.85
BASE_POS20_MAX = 0.60
BASE_BOUNCE_VOL_MULT = 1.5
BASE_BOUNCE_BODY_MIN = 0.40


# ---------------- 数据加载 ----------------

def _read_cache(pattern, min_rows=1):
    import glob, re
    out = []
    has_window = LOAD_DATE_FROM is not None or LOAD_DATE_TO is not None
    for fp in glob.glob(os.path.join(CACHE_DIR, pattern)):
        # 文件名快筛：仅对「严格日期命名」文件(daily_20220104.json / daily_basic_20220104.json)
        # 生效，按文件名日期跳过窗口外文件。
        # ⚠️ 2025 数据是 hash 命名(daily_<32位hex>.json)，文件名里出现的8位数字是 hash 片段、
        #    不是日期，绝不能拿它做窗口判断——否则会误删窗口内数据
        #    (2026-12-08 事故：243个交易日被砍到180天，方案1 2025 收益从 +87.51% 变 +8.12%)。
        base = os.path.basename(fp)
        named_by_date = bool(_DATE_NAMED_RE.match(base))
        if has_window and named_by_date:
            d = base.split("_")[-1].replace(".json", "")
            if LOAD_DATE_FROM is not None and d < LOAD_DATE_FROM:
                continue
            if LOAD_DATE_TO is not None and d > LOAD_DATE_TO:
                continue
        try:
            with open(fp, "r", encoding="utf-8") as f:
                rows = json.load(f)
        except Exception:
            continue
        if isinstance(rows, list) and len(rows) >= min_rows:
            if has_window:
                # 按每行真实 trade_date 过滤（对 hash 命名文件尤其关键）
                rows = [r for r in rows
                        if isinstance(r, dict)
                        and (LOAD_DATE_FROM is None or str(r.get("trade_date", "")) >= LOAD_DATE_FROM)
                        and (LOAD_DATE_TO is None or str(r.get("trade_date", "")) <= LOAD_DATE_TO)]
            out.extend(rows)
    return out


def load_market():
    """→ {code: {dates: np.array, o,h,l,c,pc,v,amt, ma5,ma10,ma20,ma30, atr14, hi20, lo20, ...}}"""
    rows = _read_cache("daily_*.json", min_rows=100)
    bycode = defaultdict(list)
    for r in rows:
        code, d = r.get("ts_code"), r.get("trade_date")
        if not code or not d:
            continue
        try:
            bycode[code].append((str(d), float(r["open"]), float(r["high"]), float(r["low"]),
                                 float(r["close"]), float(r.get("pre_close") or 0),
                                 float(r.get("vol") or 0), float(r.get("amount") or 0)))
        except Exception:
            continue
    out = {}
    for code, lst in bycode.items():
        lst.sort()
        # 同日去重
        seen = {}
        for t in lst:
            seen[t[0]] = t
        ks = sorted(seen)
        # tuple = (date, open, high, low, close, pre_close, vol, amount)
        # 日期单独取出，数值列从 index 1 开始
        if not ks:
            # 纯健壮性修复（不改任何策略/参数）：某股在窗口内只有 daily_basic
            # 估值行、没有任何 kline 时（长期停牌/退市股），跳过而非让 np.array([])
            # 变成 1 维导致 _prep 崩溃。2020 回测首次暴露（000043.SZ 等 5 只退市股）。
            continue
        vals = np.array([seen[k][1:] for k in ks], dtype=np.float64)
        arr = vals
        out[code] = _prep(arr, ks)
    return out


def _prep(arr, dates):
    # arr 列：0=open 1=high 2=low 3=close 4=pre_close 5=vol 6=amount
    o, h, l, c, pc, v, amt = (arr[:, i] for i in range(7))
    n = len(c)

    def rolling_mean(x, w):
        r = np.full(n, np.nan)
        if n >= w:
            cs = np.cumsum(np.insert(x, 0, 0.0))
            r[w - 1:] = (cs[w:] - cs[:-w]) / w
        return r

    ma5, ma10, ma20, ma30 = (rolling_mean(c, w) for w in (5, 10, 20, 30))

    # ATR14
    atr14 = np.full(n, np.nan)
    if n >= 15:
        tr = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
        sm = np.convolve(tr, np.ones(14) / 14, mode="valid")
        atr14[1:1 + len(sm)] = sm

    # 20日高/低
    hi20 = np.full(n, np.nan); lo20 = np.full(n, np.nan)
    if n >= 20:
        from numpy.lib.stride_tricks import sliding_window_view
        w = sliding_window_view(h, 20)
        hi20[19:] = w.max(axis=1)
        w = sliding_window_view(l, 20)
        lo20[19:] = w.min(axis=1)

    # 平台高/低（10-30日窗口）
    plat_hi = np.full(n, np.nan); plat_lo = np.full(n, np.nan)
    for i in range(n):
        s = max(0, i - PLATFORM_MAX_DAYS)
        if i - s >= PLATFORM_MIN_DAYS:
            plat_hi[i] = h[s:i].max(); plat_lo[i] = l[s:i].min()

    # 5日均量（用于量比）
    vol5 = rolling_mean(v, 5)

    # 基准缩量：连续 5 日缩量 + 区间高/低
    base_lo = np.full(n, np.nan); base_hi = np.full(n, np.nan)
    if n >= BASE_SHRINK_DAYS:
        for i in range(BASE_SHRINK_DAYS - 1, n):
            base_lo[i] = l[i - BASE_SHRINK_DAYS + 1:i + 1].min()
            base_hi[i] = h[i - BASE_SHRINK_DAYS + 1:i + 1].max()

    # MA20 斜率
    slope20 = np.full(n, np.nan)
    slope20[1:] = ma20[1:] - ma20[:-1]

    return {
        "dates": dates, "o": o, "h": h, "l": l, "c": c, "pc": pc, "v": v, "amt": amt,
        "ma5": ma5, "ma10": ma10, "ma20": ma20, "ma30": ma30,
        "atr14": atr14, "hi20": hi20, "lo20": lo20,
        "plat_hi": plat_hi, "plat_lo": plat_lo, "vol5": vol5,
        "base_lo": base_lo, "base_hi": base_hi, "slope20": slope20,
    }


def load_adj():
    """复权因子 → {code: {date: factor}}（统一后复权口径，tushare 标准 adj_factor）

    优先级：date-named 文件（adj_factor_YYYYMMDD.json，2020-2024 有，后复权）优先；
    hash-named 文件只补缺（如 2025 全年无 date-named）。
    排除 trade_date < ADJ_HASH_MIN_DATE 的 hash 因子：12-07 遗留的 2019 预热窗 hash
    文件是「前复权」脏口径，会与 2020 后复权因子交错覆盖、致前复权价错乱。
    """
    import collections, glob, os
    adj = collections.defaultdict(dict)
    hash_fps = []
    for fp in glob.glob(os.path.join(CACHE_DIR, "adj_factor_*.json")):
        if _DATE_NAMED_RE.match(os.path.basename(fp)):
            try:
                rows = json.load(open(fp, encoding="utf-8"))
            except Exception:
                continue
            for r in rows:
                code, d = r.get("ts_code"), str(r.get("trade_date", ""))
                if not code or not d:
                    continue
                try:
                    adj[code][d] = float(r["adj_factor"])
                except Exception:
                    continue
        else:
            hash_fps.append(fp)
    # hash-named 只补缺，且排除脏口径的 2019 及更早因子
    for fp in hash_fps:
        try:
            rows = json.load(open(fp, encoding="utf-8"))
        except Exception:
            continue
        for r in rows:
            code, d = r.get("ts_code"), str(r.get("trade_date", ""))
            if not code or not d:
                continue
            if d < ADJ_HASH_MIN_DATE:
                continue
            if code in adj and d in adj[code]:
                continue
            try:
                adj[code][d] = float(r["adj_factor"])
            except Exception:
                continue
    return {k: dict(v) for k, v in adj.items()}


def load_index(code="000300.SH"):
    """沪深300 指数 → {date: close}"""
    out = {}
    for r in _read_cache("index_daily_*.json", min_rows=1):
        if r.get("ts_code") != code:
            continue
        try:
            out[str(r["trade_date"])] = float(r["close"])
        except Exception:
            continue
    return out


def apply_adjust(market, adj):
    """前复权：价格 *= (factor_now / factor_last)

    为什么必须复权：未复权价会把「送股/转增」当成暴跌。
    实测 002758.SZ 20160608 成本 77.69 → 未复权卖 29.50（-62%），
    实际是 10 转 10 送股，不是亏损。
    公式：前复权价 = 原始价 × (当期因子 / 区间末因子)
    """
    n_adj = 0
    for code, m in market.items():
        f = adj.get(code)
        if not f:
            continue
        # 取该股覆盖区间内最后一个因子作为基准
        ds = m["dates"]
        base = None
        for d in reversed(ds):
            if d in f:
                base = f[d]
                break
        if base is None or base <= 0:
            continue
        fac = np.array([f.get(d, np.nan) for d in ds], dtype=np.float64)
        # 向后填充：开头连续 NaN（预热窗无因子，如 2020 回测的 2019 段因 hash 脏口径
        # 被 load_adj 排除）用首个有效因子回填，保证预热窗与回测窗同一前复权基准。
        n = len(fac)
        first_valid = None
        for i in range(n):
            if not np.isnan(fac[i]):
                first_valid = i
                break
        if first_valid is not None and first_valid > 0:
            fac[:first_valid] = fac[first_valid]
        # 向前填充：中间缺口用前值
        for i in range(1, n):
            if np.isnan(fac[i]):
                fac[i] = fac[i - 1]
        ratio = np.where(np.isnan(fac), 1.0, fac / base)
        for k in ("o", "h", "l", "c"):
            m[k] = m[k] * ratio
        m["adj_ratio"] = ratio
        n_adj += 1
    return n_adj


# ---------------- 三形态（向量化） ----------------

def shape_signals(m):
    """一次算完整条序列的三形态标记 → np.array of str"""
    n = len(m["c"])
    res = np.empty(n, dtype=object)
    res[:] = None
    c, h, l, o = m["c"], m["h"], m["l"], m["o"]
    v, amt = m["v"], m["amt"]
    ma20, ma30 = m["ma20"], m["ma30"]
    hi20, lo20 = m["hi20"], m["lo20"]
    vol5, plat_hi, plat_lo = m["vol5"], m["plat_hi"], m["plat_lo"]
    base_lo, base_hi = m["base_lo"], m["base_hi"]

    for i in range(25, n):
        if np.isnan(ma20[i]) or np.isnan(hi20[i]):
            continue
        rng = (h[i] - l[i]) or 1.0
        body = abs(c[i] - o[i])
        upper_shadow = (h[i] - max(o[i], c[i])) / rng
        pos20 = (c[i] - lo20[i]) / ((hi20[i] - lo20[i]) or 1.0)
        vol_ratio = (v[i] / vol5[i - 1]) if (not np.isnan(vol5[i - 1]) and vol5[i - 1]) else 1.0

        # 突破
        if not np.isnan(plat_hi[i]):
            ph, pl = plat_hi[i], plat_lo[i]
            amp = (ph - pl) / pl if pl else 1.0
            if (amp <= PLATFORM_AMPLITUDE_MAX and c[i] > ph
                    and vol_ratio >= BREAKOUT_VOL_MULT
                    and body / rng >= BREAKOUT_BODY_RATIO_MIN
                    and upper_shadow <= BREAKOUT_UPPER_SHADOW_MAX
                    and pos20 <= BREAKOUT_POS20_MAX
                    and amt[i] / 1e5 >= BREAKOUT_AMT_MIN_YI):
                res[i] = "突破"
                continue
        # 回踩
        support = lo20[i]
        dist = (c[i] - support) / support if support else 0
        if (c[i] >= support and dist <= PULLBACK_DIST_TO_SUPPORT_MAX
                and PULLBACK_VOL_LOW <= vol_ratio <= PULLBACK_VOL_HIGH
                and upper_shadow <= PULLBACK_WICK_BODY_MAX):
            res[i] = "回踩"
            continue
        # 企稳
        if not np.isnan(base_lo[i]):
            bl, bh = base_lo[i], base_hi[i]
            base_pos = (c[i] - bl) / ((bh - bl) or 1.0)
            shrink_ok = all(v[i - BASE_SHRINK_DAYS + k] <=
                            v[i - BASE_SHRINK_DAYS + k + 1] * BASE_SHRINK_VOL_MAX
                            for k in range(BASE_SHRINK_DAYS - 1))
            if (pos20 <= BASE_POS20_MAX and base_pos >= BASE_POS20_MAX
                    and shrink_ok and vol_ratio >= BASE_BOUNCE_VOL_MULT
                    and body / rng >= BASE_BOUNCE_BODY_MIN):
                res[i] = "企稳"
                continue
    return res


def compute_stop_arrays(m):
    """向量化止损价 → np.array"""
    n = len(m["c"])
    c, ma20, atr14 = m["c"], m["ma20"], m["atr14"]
    sl_struct = np.full(n, np.nan)
    for i in range(n):
        if i + 1 >= STOP_LOOKBACK:
            sl_struct[i] = m["l"][i - STOP_LOOKBACK + 1:i + 1].min()
    cand1 = sl_struct
    cand2 = ma20 - ATR_STOP_MULTIPLE * atr14
    cand3 = c * (1 - STOP_LOSS_PCT)
    out = np.full(n, np.nan)
    for i in range(n):
        # 步骤1：结构位与 MA20-0.5ATR 取更靠近现价者（max）
        near = []
        for arr in (cand1, cand2):
            x = arr[i]
            if not np.isnan(x) and 0 < x < c[i]:
                near.append(x)
        if not near:
            continue
        step1 = max(near)
        # 步骤2：与 -8% 取更早触发者（min）
        hard = cand3[i]
        if not np.isnan(hard) and 0 < hard < c[i]:
            out[i] = min(step1, hard)
        else:
            out[i] = step1
    return out


# ---------------- 回测 ----------------

def run(market, dates, capital=50000.0, variant="base", rail="波段",
        start=None, end=None, fixed_cap_yuan=None, pf_cap_ratio=None,
        use_tp=True, ma30_confirm=1, ma20_half=True, verbose=True, log_every=250,
        improved=False, atr_stop=False, atr_vol_max=None, g3_safety=False):
    ratio = RISK_PER_TRADE_TREND if rail == "趋势" else RISK_PER_TRADE_SWING
    cap_ratio = None if fixed_cap_yuan is not None else SINGLE_STOCK_CAP_RATIO
    pf_ratio = PORTFOLIO_RISK_CAP_RATIO if pf_cap_ratio is None else pf_cap_ratio

    # 预计算
    shapes = {}
    stops = {}
    idxmap = {}
    for code, m in market.items():
        shapes[code] = shape_signals(m)
        stops[code] = compute_stop_arrays(m)
        idxmap[code] = {d: i for i, d in enumerate(m["dates"])}

    cash = capital
    positions = []
    trades = []
    nav = []
    pending = []
    day_risk = 0.0
    funnel = defaultdict(int)

    for di, date in enumerate(dates):
        if start and date < start:
            continue
        if end and date > end:
            break
        # 同日并发风险上限 2%：每个交易日重置
        day_risk = 0.0

        # ---------- 出场 ----------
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
                if g3_safety:
                    a = m["atr14"][i]
                    if not np.isnan(a) and (px - p["stop"]) < MIN_ATR_SAFETY_MULTIPLE * a:
                        # 安全垫不足 → 降级减半
                        p["stop_hits"] = p.get("stop_hits", 0) + 1
                        if p["stop_hits"] < 2:
                            reason = "止损(安全垫减半)"; rs = 0.5
            elif use_tp:
                if p["tp2"] and hi >= p["tp2"] and "tp2" not in p["tp_done"]:
                    sell_px = max(op, min(p["tp2"], hi)); reason = "止盈2清仓"; rs = 1.0
                elif p["tp1"] and hi >= p["tp1"] and "tp1" not in p["tp_done"]:
                    sell_px = max(op, min(p["tp1"], hi)); reason = "止盈1减1/3"; rs = TP_RATIO
            if reason is None and ma30_confirm > 0 and variant != "no_ma_exit":
                m30 = m["ma30"][i]
                if not np.isnan(m30) and px < m30:
                    if improved:
                        # 改进：MA30 破位不清仓，只把止损上移到 MA20（保留反弹可能）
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
            if reason is None and ma20_half and variant != "no_ma_exit":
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
                    fee = max(amt * FEE_RATE, MIN_FEE) + amt * STAMP_TAX
                    pnl = (sell_px - p["cost"]) * ss - fee
                    cash += amt - fee
                    trades.append({"date": date, "code": p["code"], "side": "sell",
                                   "shares": ss, "price": round(sell_px, 3),
                                   "pnl": round(pnl, 2), "reason": reason,
                                   "cost": p["cost"], "opened": p["opened"],
                                   "pos_value": round(p["shares"] * p["cost"], 2),
                                   "fee": round(fee, 2)})
                    if reason.startswith("止损") and "安全垫" not in reason:
                        p["stop_hits"] = 0
                    if reason.startswith("止盈1"):
                        p["tp_done"].append("tp1")
                    if reason.startswith("止盈2"):
                        p["tp_done"].append("tp2")
                    p["shares"] -= ss
                    if p["shares"] <= 0:
                        positions.remove(p)
                continue

            # 移动止损：浮盈≥10% → 止损上移成本价
            if p["shares"] > 0 and px >= p["cost"] * 1.10:
                p["stop"] = max(p["stop"], p["cost"])

        # ---------- 入场（今日收盘信号 → 次日开盘执行） ----------
        for pd_ in pending:
            if len(positions) >= MAX_POSITIONS:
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
                    # ATR 自适应止损：2×ATR，且距离不超 -8%（收紧上限保护）
                    atr_stop_px = px - 2.0 * a
                    hard = px * (1 - STOP_LOSS_PCT)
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
            _eq = cash + sum(q["shares"] * market[q["code"]]["c"][idxmap[q["code"]][date]]
                             for q in positions
                             if q["code"] in market and date in idxmap.get(q["code"], {}))
            pf_cap = _eq * pf_ratio
            if pf_used >= pf_cap:
                funnel["pf_cap_block"] += 1
                continue
            _eq0 = cash + sum(q["shares"] * market[q["code"]]["c"][idxmap[q["code"]][date]]
                              for q in positions
                              if q["code"] in market and date in idxmap.get(q["code"], {}))
            cap_yuan = fixed_cap_yuan if cap_ratio is None else _eq0 * cap_ratio
            if px * 100 > cap_yuan:
                funnel["lot_over_cap"] += 1
                continue
            equity_now = cash + sum(q["shares"] * market[q["code"]]["c"][idxmap[q["code"]][date]]
                                    for q in positions
                                    if q["code"] in market and date in idxmap.get(q["code"], {}))
            budget = equity_now * ratio
            cap_yuan = fixed_cap_yuan if cap_ratio is None else equity_now * cap_ratio
            shares = min(int(budget / R / 100) * 100, int(cap_yuan / px / 100) * 100)
            if shares < 100:
                funnel["lt_1lot"] += 1
                continue
            if pf_used + R * shares > pf_cap:
                shares = int((pf_cap - pf_used) / R / 100) * 100
                if shares < 100:
                    continue
            if day_risk + R * shares > _eq * CONCURRENT_RISK_CAP:
                funnel["day_risk_block"] += 1
                continue
            amt = shares * px
            fee = max(amt * FEE_RATE, MIN_FEE)
            if amt + fee > cash:
                funnel["no_cash"] += 1
                continue
            cash -= amt + fee
            positions.append({"code": code, "shares": shares, "cost": px, "stop": stop,
                              "tp1": pd_["ref"] * (1 + TP1), "tp2": pd_["ref"] * (1 + TP2),
                              "opened": date, "tp_done": [], "shape": shape})
            trades.append({"date": date, "code": code, "side": "buy", "shares": shares,
                           "price": round(px, 3), "pnl": 0.0, "reason": f"买入-{shape}",
                           "cost": px, "opened": date})
            day_risk += R * shares
        pending = []

        # ---------- 生成明日候选 ----------
        if len(positions) < MAX_POSITIONS:
            slot = MAX_POSITIONS - len(positions) - len(pending)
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
                    if not (PRICE_MIN <= c <= PRICE_MAX):
                        continue
                    if m["amt"][i] / 1e5 < AMOUNT_MIN_YI:
                        continue
                    if atr_vol_max is not None:
                        a = m["atr14"][i]
                        if np.isnan(a) or a / c > atr_vol_max:
                            funnel["lowvol_filtered"] += 1
                            continue
                    _a = m["atr14"][i]
                    cands.append({"code": code, "shape": sh, "ref": c,
                                  "amt": float(m["amt"][i]),
                                  "atr_ratio": float(_a) / c if not np.isnan(_a) else 9.9})
                # 排序：流动性优先（成交额降序），同额按代码稳定排序 → 取前 slot
                cands.sort(key=lambda x: (-x["amt"], x["code"]))
                pending = cands[:slot]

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

        if verbose and len(nav) % log_every == 0:
            print(f"[{date}] 总资产 ¥{total:,.0f} 现金 ¥{cash:,.0f} 持仓 {len(positions)} "
                  f"成交 {len(trades)}", flush=True)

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
        "by_reason": {k: {"n": v[0], "pnl": round(v[1], 2),
                          "avg": round(v[1] / v[0], 2)} for k, v in by_reason.items()},
        "nav": nav, "trade_log": trades,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=50000.0)
    ap.add_argument("--start", default="20170101")
    ap.add_argument("--end", default="20261127")
    ap.add_argument("--variant", default="base")
    ap.add_argument("--rail", default="波段")
    ap.add_argument("--fixed-cap", type=float, default=None)
    ap.add_argument("--pf-cap", type=float, default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--atr-vol", type=float, default=None,
                    help="低波过滤阈值：ATR14/股价 ≤ 阈值（例 0.04）；不给则不过滤")
    ap.add_argument("--g3", action="store_true", help="启用 G3 止损安全垫")
    ap.add_argument("--is", default="20190101")
    ap.add_argument("--oos", default="20240101")
    args = ap.parse_args()

    use_tp = args.variant != "no_tp"
    ma30c = 1 if args.variant == "ma30_1" else 2
    improved = args.variant in ("improved", "improved_no_tp")
    atr_stop = args.variant in ("atr_stop", "improved")
    ma20h = args.variant != "ma20_half_off"
    fixed = 10000.0 if args.variant == "fixed10k" else None
    pf = None if args.variant == "no_pf" else args.pf_cap

    t0 = time.time()
    print("加载本地缓存…", flush=True)
    market = load_market()
    adj = load_adj()
    n_adj = apply_adjust(market, adj)
    print(f"✅ 前复权：{n_adj}/{len(market)} 只股票", flush=True)
    all_dates = sorted({d for m in market.values() for d in m["dates"]})
    print(f"✅ {len(market)} 只 / {sum(len(m['c']) for m in market.values()):,} 行 / "
          f"{len(all_dates)} 个交易日（{time.time()-t0:.0f}s）", flush=True)

    print(f"低波过滤 ATR14/价 ≤ {args.atr_vol}  G3安全垫={args.g3}", flush=True)
    res = run(market, all_dates, capital=args.capital, variant=args.variant,
              rail=args.rail, start=args.start, end=args.end,
              fixed_cap_yuan=fixed, pf_cap_ratio=pf,
              use_tp=use_tp, ma30_confirm=ma30c, ma20_half=ma20h,
              improved=improved, atr_stop=atr_stop,
              atr_vol_max=args.atr_vol, g3_safety=args.g3)

    # IS / OOS 切分
    def slice_nav(res, lo, hi):
        s = [x for x in res["nav"] if lo <= x["date"] <= hi]
        if not s:
            return None
        pk = 0.0; md = 0.0
        for x in s:
            pk = max(pk, x["total"]); md = min(md, x["total"] / pk - 1) if pk else 0
        return {"start": s[0]["total"], "end": s[-1]["total"],
                "ret_pct": round((s[-1]["total"] / s[0]["total"] - 1) * 100, 2),
                "mdd_pct": round(md * 100, 2), "days": len(s)}
    res["is"] = slice_nav(res, "1900-01-01", "20231231")
    res["oos"] = slice_nav(res, "20240101", "2099-12-31")

    print("\n" + "=" * 78)
    print(f"变体 {args.variant}｜本金 ¥{args.capital:,.0f}｜{args.start}→{args.end}｜{args.rail}轨")
    print(f"期末 ¥{res['final']:,.2f}（{res['return_pct']:+.2f}%）｜最大回撤 {res['mdd_pct']:.2f}%")
    print(f"成交 {res['trades']} 笔｜胜率 {res['win_rate']:.2f}%｜均盈 ¥{res['avg_win']:,.2f}｜"
          f"均亏 ¥{res['avg_loss']:,.2f}｜盈亏比 {res['profit_factor']}")
    if res.get("is"):
        print(f"IS(→2023) {res['is']['ret_pct']:+.2f}% 回撤 {res['is']['mdd_pct']:.2f}%")
    if res.get("oos"):
        print(f"OOS(2024→) {res['oos']['ret_pct']:+.2f}% 回撤 {res['oos']['mdd_pct']:.2f}%")
    print("出场分布：")
    for k, v in sorted(res["by_reason"].items(), key=lambda z: -z[1]["n"]):
        print(f"   {k:<24} {v['n']:>5} 笔  累计 ¥{v['pnl']:>12,.0f}  均值 ¥{v['avg']:>9,.2f}")
    print("=" * 78)

    out = args.out or (f"{WORKSPACE}/a_stock_plan/backtest/"
                       f"bt_{args.variant}_{args.start}_{args.end}_{int(args.capital)}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    print(f"✅ 已存：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
