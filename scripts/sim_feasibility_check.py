#!/usr/bin/env python3
"""5 万本金可行性检查

回答老大三个问题：
  1. 候选池里每只票按 v1.6 公式算一遍手数：能买 / 买不起（<1手）清单
  2. 股价 > X 元的票直接排除（一手就超单票上限）→ 用数据算 X，不拍脑袋
  3. 止损距离很宽的票（R > 阈值）实际只能买 100 股，风险预算被浪费

公式（v1.6，单票上限 = 总资金 × 30%，组合敞口 ≤ 总资金 × 6%）：
  每股风险 R = 买入价 − 止损价
  预算 B = 总资金 × 1%（波段）/ 0.8%（趋势）
  N = min( floor(B/R/100)×100, floor(单票上限/买入价/100)×100, floor(单票上限/买入价/100)×100 )

止损价口径（v1.5 §2.1）：结构低点（近 10 日低）与 MA20−0.5×ATR14 取**更靠近现价者**，
再与 −8% 取**更早触发者**。

用法：
  python3 sim_feasibility_check.py --capital 50000
  python3 sim_feasibility_check.py --capital 50000 --pool a_stock_plan/daily/2026-11-28/初始候选池_20261128.json
"""
import os
import sys
import json
import argparse
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tushare_client import get_client

WORKSPACE = "/vol2/YDL/.openclaw/workspace"

# v1.6 参数
SINGLE_STOCK_CAP_RATIO = 0.30
PORTFOLIO_RISK_CAP_RATIO = 0.06
RISK_PER_TRADE_SWING = 0.010
RISK_PER_TRADE_TREND = 0.008
ATR_STOP_MULTIPLE = 0.5
STOP_LOOKBACK_DAYS = 10
MAX_STOP_PCT = 0.08      # 波段轨最大止损距离（−8%）


def _f(v, d=None):
    try:
        if v is None or (isinstance(v, float) and v != v):
            return d
        return float(v)
    except Exception:
        return d


def get_klines(cli, symbol, n=60):
    """取近 n 根日线（新浪 K 线，够快；取不到返回空）"""
    import urllib.request
    import re
    sym = f"sh{symbol}" if symbol.startswith(("5", "6", "7", "9")) else f"sz{symbol}"
    url = ("http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           f"CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=5")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        raw = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore")
        j = json.loads(raw)
    except Exception:
        return []
    out = []
    for x in (j if isinstance(j, list) else []):
        try:
            out.append({"day": x.get("day"), "open": float(x["open"]), "high": float(x["high"]),
                        "low": float(x["low"]), "close": float(x["close"]),
                        "volume": float(x.get("volume") or 0)})
        except Exception:
            continue
    return out[-n:]


def atr14(bars):
    if len(bars) < 15:
        return None
    trs = []
    for i in range(1, len(bars)):
        h, l, c = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - c), abs(l - c)))
    return sum(trs[-14:]) / 14


def compute_stop(bars, price, rail="波段"):
    """v1.5 §2.1 止损价口径 → 返回 (stop_price, 依据说明)"""
    if not bars:
        return None, "无K线"
    lows = [b["low"] for b in bars]
    struct_low = min(lows[-STOP_LOOKBACK_DAYS:]) if lows else None
    closes = [b["close"] for b in bars]
    ma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
    atr = atr14(bars)

    cands = []
    if struct_low is not None:
        cands.append(("结构低点", struct_low))
    if ma20 is not None and atr:
        cands.append(("MA20-0.5×ATR", ma20 - ATR_STOP_MULTIPLE * atr))
    if not cands:
        return None, "无法计算结构止损"

    # 与 −8% 取**更早触发者**（即较高的那个价，先被跌破）
    pct_stop = price * (1 - MAX_STOP_PCT)
    cands.append(("-8%价", pct_stop))
    # 取最靠近现价者（最高价）
    name, stop = max(cands, key=lambda t: t[1])
    if stop >= price:
        stop = min(v for _, v in cands if v < price)
        name = next(n for n, v in cands if v == stop)
    return round(stop, 3), f"{name}={stop:.3f}"


def analyze(capital, rows, rail="波段"):
    ratio = RISK_PER_TRADE_TREND if rail == "趋势" else RISK_PER_TRADE_SWING
    budget = capital * ratio
    cap_yuan = capital * SINGLE_STOCK_CAP_RATIO
    out = []
    for r in rows:
        code = r["code"]
        price = float(r["price"])
        bars = get_klines(CLI, code)
        stop, why = compute_stop(bars, price, rail)
        rec = {"code": code, "name": r.get("name", ""), "price": price,
               "industry": r.get("industry", ""), "score": r.get("score")}
        if stop is None or stop <= 0:
            rec.update(buyable=False, reason=f"止损不可计算（{why}）")
            out.append(rec)
            continue
        R = price - stop
        rec["stop"] = stop
        rec["stop_basis"] = why
        rec["risk_per_share"] = round(R, 3)
        rec["risk_pct"] = round(R / price * 100, 2)
        lot_cost = price * 100
        rec["lot_cost"] = round(lot_cost, 2)
        rec["lot_vs_cap"] = "超上限" if lot_cost > cap_yuan else "OK"
        if lot_cost > cap_yuan:
            rec.update(buyable=False, reason=f"一手 ¥{lot_cost:,.0f} > 单票上限 ¥{cap_yuan:,.0f}")
            out.append(rec)
            continue
        n_theory = int(budget / R / 100) * 100
        cap_shares = int(cap_yuan / price / 100) * 100
        n = max(0, min(n_theory, cap_shares))
        rec["shares_budget"] = n_theory
        rec["shares_cap"] = cap_shares
        rec["shares"] = n
        if n < 100:
            rec.update(buyable=False,
                       reason=(f"风险预算只够 {n} 股（<1手）：预算 ¥{budget:,.0f} ÷ R ¥{R:.3f} "
                               f"= {budget/R:.0f} 股"))
        else:
            used = R * n
            rec["risk_used"] = round(used, 2)
            rec["risk_waste"] = round(used / budget * 100, 1) if budget else 0
            rec.update(buyable=True,
                       reason=(f"可买 {n} 股（预算上限 {n_theory} / 单票上限 {cap_shares}），"
                               f"占用风险 ¥{used:,.0f}（预算的 {rec['risk_waste']:.0f}%）"))
        out.append(rec)
    return out


CLI = None


def main():
    global CLI
    ap = argparse.ArgumentParser()
    ap.add_argument("--capital", type=float, default=50000)
    ap.add_argument("--rail", default="波段")
    ap.add_argument("--pool", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    CLI = get_client()

    pool_path = args.pool
    if not pool_path:
        d = sorted(Path(f"{WORKSPACE}/a_stock_plan/daily").glob("*/初始候选池_*.json"))
        if not d:
            print("❌ 找不到初始候选池 JSON，先跑 sim_candidate_pool.py")
            return 1
        pool_path = str(d[-1])
    data = json.loads(Path(pool_path).read_text(encoding="utf-8"))
    rows = data.get("candidate_pool", []) or []
    watch = data.get("watch_pool", []) or []
    print(f"候选池来源：{pool_path}")
    print(f"候选池 {len(rows)} 只 / 观察池 {len(watch)} 只｜本金 ¥{args.capital:,.0f}｜轨 {args.rail}")

    res = analyze(args.capital, rows, args.rail)
    res_w = analyze(args.capital, watch, args.rail)

    can = [x for x in res if x.get("buyable")]
    cant = [x for x in res if not x.get("buyable")]
    cap_yuan = args.capital * SINGLE_STOCK_CAP_RATIO
    budget = args.capital * (RISK_PER_TRADE_TREND if args.rail == "趋势" else RISK_PER_TRADE_SWING)

    print(f"\n{'='*100}")
    print(f"【能买】{len(can)} 只")
    print(f"{'代码':<8}{'名称':<10}{'价格':>8}{'止损':>9}{'R':>8}{'R%':>7}"
          f"{'风险预算股':>10}{'实际股数':>9}{'占预算':>8}")
    for x in sorted(can, key=lambda z: -z.get("shares", 0)):
        print(f"{x['code']:<8}{x['name'][:8]:<10}{x['price']:>8.2f}{x.get('stop',0):>9.3f}"
              f"{x.get('risk_per_share',0):>8.3f}{x.get('risk_pct',0):>6.2f}%"
              f"{x.get('shares_budget',0):>10}{x.get('shares',0):>9}"
              f"{x.get('risk_waste',0):>7.0f}%")

    print(f"\n【买不起】{len(cant)} 只")
    for x in cant:
        print(f"{x['code']:<8}{x['name'][:8]:<10}{x['price']:>8.2f}  {x['reason']}")

    # ---- 阈值分析：用数据算 ----
    prices_all = [x["price"] for x in res + res_w]
    max_buyable_price = max([x["price"] for x in can], default=0)
    # 一手金额 ≤ 单票上限 的价格上限
    price_cap = cap_yuan / 100
    print(f"\n{'='*100}")
    print("【阈值分析】")
    print(f"单票上限 = ¥{cap_yuan:,.0f}（30%×{args.capital:,.0f}）")
    print(f"→ 一手金额 ≤ 单票上限 ⇒ 股价 ≤ ¥{price_cap:.2f}")
    print(f"→ 候选池实际最高可买股价 ¥{max_buyable_price:.2f}")
    if prices_all:
        ps = sorted(prices_all)
        print(f"→ 候选池+观察池 股价分布：min ¥{ps[0]:.2f} / 中位 ¥{ps[len(ps)//2]:.2f} / max ¥{ps[-1]:.2f}")
        over = [p for p in ps if p > price_cap]
        print(f"→ 股价 > ¥{price_cap:.2f} 的：{len(over)}/{len(ps)} 只（{len(over)/len(ps):.0%}）")

    # 风险预算浪费分析
    print(f"\n【风险预算浪费】单笔预算 ¥{budget:,.0f}")
    waste_rows = []
    for x in can:
        n = x["shares"]
        if n <= 0:
            continue
        ideal = int(budget / x["risk_per_share"] / 100) * 100
        waste_rows.append({"code": x["code"], "name": x["name"], "price": x["price"],
                           "R": x["risk_per_share"], "n": n, "ideal": ideal,
                           "used_pct": x.get("risk_waste", 0),
                           "lots": n / 100})
    if waste_rows:
        only1 = [w for w in waste_rows if w["lots"] == 1]
        print(f"只能买 1 手（风险预算被浪费 ≥50%）的：{len(only1)}/{len(waste_rows)} 只")
        for w in sorted(waste_rows, key=lambda z: -z["R"])[:10]:
            print(f"  {w['code']:<8}{w['name'][:8]:<10}价 {w['price']:>7.2f}  R {w['R']:>6.3f}  "
                  f"可买 {w['n']:>6} 股 = {w['lots']:.0f} 手  预算占用 {w['used_pct']:>5.0f}%")

    # 输出建议阈值
    suggested = None
    for cand_price in [10, 15, 20, 25, 30, 40, 50, price_cap]:
        ok = [x for x in res + res_w if x["price"] <= cand_price]
        buyable = [x for x in ok if x.get("buyable")]
        print(f"  股价上限 ¥{cand_price:>6.2f} → 池内 {len(ok):>3} 只，其中能买 {len(buyable):>3} 只")

    payload = {
        "capital": args.capital, "rail": args.rail,
        "spec_version": os.environ.get("SPEC_VERSION", "v1.6"),
        "generated_at": datetime.now().isoformat(),
        "single_stock_cap_yuan": cap_yuan,
        "risk_budget_yuan": budget,
        "price_cap_by_lot": round(price_cap, 2),
        "candidate": res, "watch": res_w,
        "can_buy": len(can), "cannot_buy": len(cant),
    }
    out = Path(args.out or f"{WORKSPACE}/a_stock_plan/daily/"
                          f"{datetime.now().strftime('%Y-%m-%d')}/"
                          f"5万可行性检查_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n✅ 已存档：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
