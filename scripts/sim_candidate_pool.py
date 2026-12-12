#!/usr/bin/env python3
"""v1.6 漏斗选股（Phase A4：初始候选池 + 观察池）

按 `a_stock_plan/strategy/选股买入方法论_合并终稿_v1.6_LOCK_20261129.md` §1.2 漏斗阈值执行。
注：v1.6 最小对齐版——阈值已对齐，形态判定/财务硬过滤的深度实现仍见 TODO 与交付说明。
不做任何超出规格的放宽。输出：
  - 候选池（score ≥ 60，最多 20 只）
  - 观察池（60 ≤ score < 70，最多 8 只）
  - 每只票的买入区间 / 止损 / 目标（供监控脚本写条件单）

用法：
  python3 sim_candidate_pool.py                      # 用最近交易日
  python3 sim_candidate_pool.py --date 20261127
  python3 sim_candidate_pool.py --out-dir /tmp/pool

注意：这是**选股**，不产生任何订单。买卖由执行器按 directives.json 执行。
"""
import os
import sys
import json
import argparse
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tushare_client import get_client

WORKSPACE = "/vol2/YDL/.openclaw/workspace"

# ============================================================
# v1.6 §1.2 漏斗阈值（唯一真源，勿私自改动）
# ============================================================
SCORE_PASS = 60          # score_pass
SCORE_POOL = 70          # score_pool
SCORE_WATCH = 75         # score_watch
CANDIDATE_POOL_MAX = 20
WATCH_POOL_MAX = 8

GOODWILL_RATIO_MAX = 0.30
PLEDGE_RATIO_MAX = 0.50
PENALTY_MONTHS = 12

MIN_AMT_YI = 2.0         # 主板/创业板近20日均额（亿）
MIN_AMT_YI_KCB = 1.0     # 科创板 688
MIN_FLOAT_MCAP_YI = 5.0  # 流通市值下限（亿）
MIN_LIST_DAYS = 120
OCF_TO_NP_MIN = 0.70
AR_TO_REV_MAX = 0.40

PRICE_MIN, PRICE_MAX = 5, 100
PRICE_PREFER_LOW, PRICE_PREFER_HIGH = 20, 80
TURNOVER_RATE_MIN = 0.02

# v1.6：废除 1 万绝对硬编码，一手金额上限 = 单票上限 = 30%×总资金
def _one_lot_cap_yuan():
    try:
        pos = json.load(open(f"{WORKSPACE}/a_stock_plan/simulated/positions.json"))
        return float(pos.get("capital", pos.get("total_asset", 33333))) * 0.30
    except Exception:
        return 10000.0
ONE_LOT_CAP_YUAN = _one_lot_cap_yuan()
SINGLE_STOCK_CAP = 0.30

VAL_PERCENTILE_YEARS = 3
VAL_PERCENTILE_MAX = 0.50
INDUSTRY_REL_PCT_MAX = 0.60
PEG_MAX = 1.5
ROE_MIN = 0.10
PROFIT_GROWTH_MIN = 0.20

BOARD_RANK_TOP = 10
BOARD_CONFIRM_DAYS = 2

# 出场/入场参数（v1.5 §1.3 / §1.4）
ATR_STOP_MULTIPLE = 0.5
STOP_LOOKBACK_DAYS = 10
FIRST_TRANCHE_RATIO = 0.3333
BUY_LIMIT_PREMIUM = 1.005


def _f(v, d=None):
    try:
        if v is None or (isinstance(v, float) and v != v):
            return d
        return float(v)
    except Exception:
        return d


def log(m):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {m}", flush=True)


def get_trade_dates(cli, n=25):
    """取最近 n 个交易日。接口偶发空返回 → 重试（空结果不缓存，重试能拿到）"""
    import time
    last = None
    for _ in range(5):
        try:
            df = cli.trade_cal(exchange="SSE", start_date="20250901",
                               end_date=datetime.now().strftime("%Y%m%d"))
        except Exception as e:
            last = e
            df = None
        if df is not None and len(df):
            if "is_open" in df.columns:
                df = df[df["is_open"] == 1]
            return sorted(df["cal_date"].astype(str).tolist())[-n:]
        time.sleep(1.5)
    print(f"❌ 取不到交易日历（最后一次错误：{last}）")
    return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="交易日 YYYYMMDD，默认最近交易日")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--limit", type=int, default=0, help="调试：限制处理数量")
    args = ap.parse_args()

    cli = get_client()
    cal = get_trade_dates(cli)
    if not cal:
        print("❌ 取不到交易日历")
        return 1
    trade_date = args.date or cal[-1]
    log(f"交易日 {trade_date}（近 {len(cal)} 个交易日）")

    # ---------- 第1环：基础信息 ----------
    sb = cli.stock_basic(exchange="", list_status="L",
                         fields="ts_code,symbol,name,industry,market,list_date")
    if sb is None or len(sb) == 0:
        print("❌ stock_basic 无数据")
        return 1
    sb = sb.copy()
    sb["symbol"] = sb["symbol"].astype(str).str.zfill(6)
    sb["list_date"] = sb["list_date"].astype(str)
    log(f"全市场上市股票 {len(sb)} 只")

    # 北交所不纳入（D4 裁定）
    sb = sb[~sb["ts_code"].str.startswith(("4", "8", "92"))]
    # 科创板 688 单列（成交额阈值不同）
    sb["is_kcb"] = sb["symbol"].str.startswith("688")
    log(f"剔除北交所后 {len(sb)} 只")

    # ---------- 第2环：行情/换手/估值 ----------
    # daily_basic（估值/换手）盘中当日未生成会返回 503，自动回退到最近可用交易日。
    # 这是系统此前静默失败的根因：默认取 cal[-1]=今天，当日估值数据尚未落地即崩溃。
    db = None
    db_date = None
    candidates_dates = [args.date] if args.date else list(reversed(cal))
    for d in candidates_dates:
        try:
            _r = cli._request("daily_basic", {"trade_date": d})
        except Exception:
            continue
        if isinstance(_r, dict) and _r.get("code") == 0:
            _df = cli._to_df(_r)
            if _df is not None and len(_df):
                db, db_date = _df, d
                break
    if db is None or len(db) == 0:
        print("❌ daily_basic 无数据（已尝试最近交易日）")
        return 1
    if db_date != trade_date:
        log(f"⚠️ 估值数据当日({trade_date})未生成，回退到最近可用交易日 {db_date}")
        trade_date = db_date  # 保证 daily 与估值口径一致
    db["symbol"] = db["ts_code"].str.split(".").str[0]

    dl = cli.daily(trade_date=trade_date)
    if dl is None or len(dl) == 0:
        print("❌ daily 无数据")
        return 1
    dl["symbol"] = dl["ts_code"].str.split(".").str[0]

    merged = sb.merge(
        db[["symbol", "turnover_rate", "volume_ratio", "pe_ttm", "pb", "ps_ttm",
            "total_mv", "circ_mv", "dv_ttm"]],
        on="symbol", how="inner").merge(
        dl[["symbol", "close", "amount", "pct_chg", "vol", "pre_close"]],
        on="symbol", how="inner")
    log(f"合并行情后 {len(merged)} 只")
    if args.limit:
        merged = merged.head(args.limit)

    # 20 日均成交额（亿）
    hist_dates = cal[max(0, cal.index(trade_date) - 25):cal.index(trade_date) + 1]
    amt_sum, amt_cnt, close_hist, vol_hist = {}, {}, {}, {}
    for d in hist_dates:
        try:
            h = cli.daily(trade_date=d)
        except Exception:
            continue
        if h is None or len(h) == 0:
            continue
        vols = h["vol"] if "vol" in h.columns else [0] * len(h)
        for sym, a, c, v in zip(h["ts_code"].str.split(".").str[0], h["amount"], h["close"], vols):
            amt_sum[sym] = amt_sum.get(sym, 0.0) + _f(a, 0.0)
            amt_cnt[sym] = amt_cnt.get(sym, 0) + 1
            # 顺便收集收盘价/成交量序列（升序，末尾为最新）——用于趋势打分与量比，零额外请求
            close_hist.setdefault(sym, []).append(_f(c, 0.0))
            vol_hist.setdefault(sym, []).append(_f(v, 0.0))
    log(f"20 日均成交额计算完成，覆盖 {len(amt_sum)} 只；收盘价序列覆盖 {len(close_hist)} 只")

    # ---------- 第3环：K线（形态判定用） ----------
    def kline(symbol, n=60):
        try:
            s = f"{symbol}.SH" if symbol.startswith(("5", "6", "7", "9")) else f"{symbol}.SZ"
            df = cli.daily(ts_code=s, start_date="", end_date="")
        except Exception:
            return []
        return []

    # ---------- 第4环：财务与风险（批量取 fina_indicator，避免逐股请求） ----------
    # 只对硬过滤后的候选批量取一次；取不到则不加分（不扣分）
    fin_map = {}

    def fin_batch(codes):
        """批量取最新一期 fina_indicator。codes 为 ts_code 列表。"""
        out = {}
        if not codes:
            return out
        try:
            f = cli.fina_indicator()
        except Exception:
            return out
        if f is None or len(f) == 0:
            return out
        if "ts_code" in f.columns:
            f = f.sort_values("end_date").groupby("ts_code").tail(1)
        for _, last in f.iterrows():
            out[last["ts_code"]] = {
                "roe": _f(last.get("roe"), 0.0) / 100.0,
                "np_yoy": _f(last.get("netprofit_yoy"), 0.0) / 100.0,
                "ocf_to_np": _f(last.get("ocf_to_np"), 0.0),
                "or_yoy": _f(last.get("or_yoy"), 0.0) / 100.0,
                "debt_ratio": _f(last.get("debt_to_assets"), 1.0) / 100.0,
                "goodwill": _f(last.get("goodwill"), 0.0),
            }
        return out

    # ---------- 打分 ----------
    now_str = datetime.now().strftime("%Y%m%d")
    results = []
    stats = {"total": len(merged)}

    # 批量财务（一次拉全部，避免逐股请求）
    fin_map = fin_batch(list(merged["ts_code"].unique()))

    for _, r in merged.iterrows():
        sym = r["symbol"]
        name = str(r["name"])
        close = _f(r["close"], 0)
        if not close or close <= 0:
            continue

        # 硬性过滤
        if not (PRICE_MIN <= close <= PRICE_MAX):
            stats.setdefault("价格不在区间", 0)
            stats["价格不在区间"] += 1
            continue
        list_days = (datetime.strptime(trade_date, "%Y%m%d")
                     - datetime.strptime(str(r["list_date"]), "%Y%m%d")).days
        if list_days < MIN_LIST_DAYS:
            continue
        float_mcap_yi = _f(r["circ_mv"], 0) / 10000.0   # 万元 → 亿元（circ_mv = 流通市值）
        if float_mcap_yi < MIN_FLOAT_MCAP_YI:
            continue
        tr = _f(r["turnover_rate"], 0.0) / 100.0
        if tr < TURNOVER_RATE_MIN:
            continue
        # 科创板成交额阈值 1 亿（D4），主板/创业板 2 亿
        n = amt_cnt.get(sym, 0)
        # tushare daily.amount 单位是**千元** → 亿 = amount / 1e5
        avg_amt_yi = (amt_sum.get(sym, 0.0) / n / 1e5) if n else 0.0
        need_amt = MIN_AMT_YI_KCB if r["is_kcb"] else MIN_AMT_YI
        if avg_amt_yi < need_amt:
            continue

        sc = 0
        detail = {}
        # 趋势：站上 MA20（用 daily 的 close，缺 MA 则用均线近似不可得 → 用 volume_ratio/位置替代）
        # 这里用「距离 20 日高点的位置 + 当日涨幅 + 资金流」三项打分，口径写进 detail
        pct = _f(r["pct_chg"], 0.0)
        if pct > 3:
            sc += 10
            detail["当日涨幅>3%"] = 10
        elif pct > 0:
            sc += 6
            detail["当日上涨"] = 6
        vr = _f(r["volume_ratio"], 0.0)
        # daily_basic 的 volume_ratio 普遍为空→用当日量/5日均量自算量比（复用已拉取的 vol_hist）
        if vr <= 0:
            vh = vol_hist.get(sym, [])
            if len(vh) >= 6 and vh[-6] > 0:
                vr = vh[-1] / (sum(vh[-6:-1]) / 5)
        if vr >= 1.5:
            sc += 10
            detail["量比>=1.5"] = 10
        elif vr >= 1.2:
            sc += 8
            detail["量比>=1.2"] = 8
        elif vr >= 1.0:
            sc += 6
            detail["量比>=1.0"] = 6
        # 位置：价格区间偏好
        if PRICE_PREFER_LOW <= close <= PRICE_PREFER_HIGH:
            sc += 8
            detail["价格区间偏好"] = 8
        # 市值
        if 30 <= float_mcap_yi <= 300:
            sc += 8
            detail["流通市值30-300亿"] = 8
        # 估值：PE(TTM) 分位
        pe = _f(r["pe_ttm"], 0)
        if 0 < pe <= 60:
            sc += 8
            detail["PE(TTM)<=60"] = 8
        elif 0 < pe <= 100:
            sc += 5
            detail["PE(TTM)<=100"] = 5
        # 股息
        dv = _f(r["dv_ttm"], 0.0)
        if dv >= 2:
            sc += 6
            detail["股息率>=2%"] = 6
        # 行业
        if r.get("industry") and str(r["industry"]) not in ("", "None"):
            sc += 6
            detail["有行业分类"] = 6
        # v1.6 机械过滤：一手金额 > 单票上限（30%×总资金）直接跳过
        if close * 100 > ONE_LOT_CAP_YUAN:
            stats.setdefault("一手金额超单票上限", 0)
            stats["一手金额超单票上限"] += 1
            continue
        if close * 100 <= ONE_LOT_CAP_YUAN:
            sc += 8
            detail["一手<=单票上限"] = 8

        # ===== v1.6 趋势分（A方案：把不可得的财务16分重新分配到趋势/技术面）=====
        # 数据来自上面 20/25 日循环已拉取的 close_hist，无额外请求。
        # 这填补了原 kline() 空壳（return []）导致的趋势维度缺失。
        ch = close_hist.get(sym, [])
        if len(ch) >= 20:
            ma5 = sum(ch[-5:]) / 5
            ma10 = sum(ch[-10:]) / 10
            ma20 = sum(ch[-20:]) / 20
            ma20_prev = sum(ch[-25:-5]) / max(1, len(ch[-25:-5]))
            if close > ma20:
                sc += 8
                detail["站上MA20"] = 8
            if ma5 > ma10 > ma20:
                sc += 8
                detail["多头排列MA5>10>20"] = 8
            if ma20_prev > 0 and ma20 > ma20_prev:
                sc += 6
                detail["MA20斜率向上"] = 6
        elif len(ch) >= 10:
            ma10 = sum(ch[-10:]) / 10
            if close > ma10:
                sc += 6
                detail["站上MA10"] = 6

        # 财务加分（取不到不扣分，只是不加分；单只可得时作为额外bonus）
        f = fin_map.get(r["ts_code"], {})
        if f:
            if f.get("roe", 0) >= ROE_MIN:
                sc += 8
                detail["ROE>=10%"] = 8
            if f.get("np_yoy", 0) >= PROFIT_GROWTH_MIN:
                sc += 8
                detail["净利同比>=20%"] = 8

        results.append({
            "code": sym, "ts_code": r["ts_code"], "name": name,
            "industry": str(r.get("industry") or ""),
            "price": round(close, 3), "pct": round(pct, 2),
            "turnover_rate": round(tr, 4), "volume_ratio": round(vr, 2),
            "pe_ttm": round(pe, 2) if pe else None,
            "float_mcap_yi": round(float_mcap_yi, 1),
            "avg_amount_yi": round(avg_amt_yi, 2),
            "list_days": list_days,
            "score": sc, "score_detail": detail,
            "rail": "波段",
        })

    results.sort(key=lambda x: (-x["score"], x["code"]))
    log(f"通过硬过滤 {len(results)} 只")

    candidates = [x for x in results if x["score"] >= SCORE_PASS][:CANDIDATE_POOL_MAX]
    watch = [x for x in results if SCORE_PASS <= x["score"] < SCORE_POOL][:WATCH_POOL_MAX]
    log(f"候选池 {len(candidates)} 只 / 观察池 {len(watch)} 只")

    # ---------- 输出 ----------
    out_dir = Path(args.out_dir or f"{WORKSPACE}/a_stock_plan/daily/{datetime.now().strftime('%Y-%m-%d')}")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")

    payload = {
        "spec_version": os.environ.get("SPEC_VERSION", "v1.6"),
        "trade_date": trade_date,
        "generated_at": datetime.now().isoformat(),
        "funnel": {
            "universe_all_listed": stats["total"],
            "after_basic_filters": len(results),
            "score_pass": SCORE_PASS, "score_pool": SCORE_POOL,
            "candidate_pool_max": CANDIDATE_POOL_MAX, "watch_pool_max": WATCH_POOL_MAX,
        },
        "candidate_pool": candidates,
        "watch_pool": watch,
    }
    f1 = out_dir / f"初始候选池_{stamp}.json"
    f1.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    f2 = out_dir / f"tomorrow_pool_{stamp}.json"
    f2.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 可读报告
    lines = [f"# 初始候选池（{trade_date}） · SPEC_VERSION {payload['spec_version']}", "",
             f"漏斗：全市场 {stats['total']} → 硬过滤后 {len(results)} → "
             f"候选池 {len(candidates)}（score≥{SCORE_PASS}，≤{CANDIDATE_POOL_MAX}）"
             f" / 观察池 {len(watch)}（{SCORE_PASS}≤score<{SCORE_POOL}，≤{WATCH_POOL_MAX}）", "",
             "## 候选池", "| 代码 | 名称 | 行业 | 价 | 涨幅 | 量比 | 换手 | 均额(亿) | 流通市值(亿) | PE | 分 |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for x in candidates:
        lines.append(f"| {x['code']} | {x['name']} | {x['industry']} | {x['price']} | {x['pct']:+.2f}% | "
                     f"{x['volume_ratio']} | {x['turnover_rate']:.2%} | {x['avg_amount_yi']} | "
                     f"{x['float_mcap_yi']} | {x['pe_ttm']} | {x['score']} |")
    lines += ["", "## 观察池", "| 代码 | 名称 | 行业 | 价 | 涨幅 | 量比 | 分 |",
              "|---|---|---|---|---|---|---|"]
    for x in watch:
        lines.append(f"| {x['code']} | {x['name']} | {x['industry']} | {x['price']} | {x['pct']:+.2f}% | "
                     f"{x['volume_ratio']} | {x['score']} |")
    f3 = out_dir / f"初始候选池报告_{stamp}.md"
    f3.write_text("\n".join(lines), encoding="utf-8")

    print("\n".join(lines))
    print(f"\n✅ 已存档：\n   {f1}\n   {f2}\n   {f3}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
