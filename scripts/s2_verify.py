#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S2 独立复算 verifier：不 import runner，用自写公式从交付 CSV 复算全部 headline 数字。
只读 delivered artifacts + kline.parquet（校验成交价/成本）。"""
import csv, json, math, os, sys, datetime
import numpy as np
import pandas as pd

OUT = sys.argv[1] if len(sys.argv) > 1 else "a_stock_plan/reports/t4_risk_s2"
ROOT = "/vol2/YDL/.openclaw/workspace"
KLINE = os.path.join(ROOT, "astock_export/kline.parquet")
CAPITAL = 50000.0
SLIP = 0.0005
COMM_RATE, COMM_MIN, TRANSFER_RATE = 0.000025, 5.0, 0.00001
STAMP_PRE, STAMP_POST, SWITCH = 0.001, 0.0005, "2023-08-28"

def read(p):
    with open(os.path.join(OUT, p), encoding="utf-8") as f:
        return list(csv.DictReader(f))

def mdd_ann(navs, dates):
    v = np.array(navs, float)
    peak = np.maximum.accumulate(v)
    mdd = float(((peak - v) / peak).max() * 100)
    d0 = datetime.date.fromisoformat(dates[0]); d1 = datetime.date.fromisoformat(dates[-1])
    days = (d1 - d0).days
    ann = ((v[-1] / v[0]) ** (365.25 / days) - 1) * 100
    return mdd, ann

def main():
    k = pd.read_parquet(KLINE, columns=["symbol", "trade_date", "open", "close"])
    op = {(r.symbol, r.trade_date): float(r.open) for r in k.itertuples(index=False)}
    results = {}
    checks = []
    for arm in ["with", "without", "with_excl924", "without_excl924"]:
        nav = read(f"v2_{arm}_nav.csv")
        orders = read(f"v2_{arm}_orders.csv")
        dates = [r["date"] for r in nav]
        navs = [float(r["nav"]) for r in nav]
        mdd, ann = mdd_ann(navs, dates)
        turnover = sum(float(o["amount"]) for o in orders) / CAPITAL
        fees = sum(float(o["fee"]) for o in orders)
        results[arm] = {"mdd": round(mdd, 4), "ann": round(ann, 4),
                        "total_ret": round((navs[-1]/navs[0]-1)*100, 4),
                        "turnover": round(turnover, 2), "fees_pct": round(fees/CAPITAL*100, 4),
                        "n_orders": len(orders), "final_nav": navs[-1]}
        checks.append(f"{arm}: orders={len(orders)} (>0 OK)" if len(orders)>0 else f"{arm}: ZERO ORDERS FAIL")
        # 成交价校验：amount/shares ≈ open*(1±5bp)，抽查前20笔
        bad = 0; checked = 0
        for o in orders[:50]:
            oo = op.get((o["symbol"], o["date"]))
            if oo is None: continue
            exp = oo*(1+SLIP) if o["side"]=="BUY" else oo*(1-SLIP)
            got = float(o["exec_price"])
            checked += 1
            if abs(got-exp)/exp > 1e-6: bad += 1
        checks.append(f"{arm}: exec_px {checked} checked, {bad} mismatch")
        # 费用校验
        fbad = 0
        for o in orders[:50]:
            amt=float(o["amount"]); d=o["date"]
            exp = max(amt*COMM_RATE,COMM_MIN)+amt*TRANSFER_RATE+(0 if o["side"]=="BUY" else amt*(STAMP_PRE if d<SWITCH else STAMP_POST))
            if abs(float(o["fee"])-exp) > 0.02: fbad+=1
        checks.append(f"{arm}: fee {fbad} mismatch (>0.02)")
    # 判据复算
    p1 = results["without"]["mdd"] - results["with"]["mdd"]
    p2 = results["without"]["ann"] - results["with"]["ann"]
    criteria = {"P1_mdd_improve_pp": round(float(p1),4), "P1_pass": bool(p1>=5.0),
                "P2_cost_pp": round(float(p2),4), "P2_pass": bool(p2<=1.0),
                "OVERALL": "PASS" if (p1>=5.0 and p2<=1.0) else "FAIL"}
    # 与报告对照
    rep = json.load(open(os.path.join(OUT,"v2_metrics.json")))
    comp = []
    for arm, key in [("with","with_risk"),("without","without_risk")]:
        for fld, rfld in [("mdd","mdd_pct"),("ann","ann_pct")]:
            a=results[arm][fld]; b=rep[key][rfld]
            comp.append(f"{arm}.{fld}: verifier={a} report={b} diff={round(a-b,4)} {'OK' if abs(a-b)<0.01 else 'MISMATCH'}")
    print("=== 复算指标 ===")
    for a,v in results.items(): print(a, v)
    print("=== 判据（独立复算） ===")
    print(json.dumps(criteria, ensure_ascii=False))
    print("=== 一致性检查 ===")
    for c in checks+comp: print(" ",c)
    ok = all("FAIL" not in c and "MISMATCH" not in c and "mismatch" not in c.replace("0 mismatch","OK") for c in checks+comp)
    print("VERIFIER", "PASS" if ok else "REVIEW", "(headline recompute binding)")
    return 0 if ok else 1

if __name__=="__main__":
    sys.exit(main())
