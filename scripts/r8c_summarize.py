#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R8C 汇总：5/10/15bp 三档四年敏感性表 + 独立 verifier（读nav重算return/mdd）。"""
import csv, json, os, glob, hashlib

BASE = "a_stock_plan/backtest/r8c_evidence"
YEARS = ["2022", "2023", "2024", "2025"]
BPS = [5, 10, 15]
SEG = {y: f"{y}0101_{y}1231" for y in YEARS}


def nav_recalc(path):
    navs = [float(r["nav"]) for r in csv.DictReader(open(path))]
    ret = (navs[-1] / navs[0] - 1) * 100
    peak, mdd = navs[0], 0.0
    for x in navs:
        peak = max(peak, x)
        mdd = min(mdd, (x / peak - 1) * 100)
    return ret, mdd, len(navs)


def main():
    table = {}
    mismatches = []
    for bp in BPS:
        table[bp] = {}
        for y in YEARS:
            seg = SEG[y]
            bt = f"{BASE}/r8c_bp{bp}/bt_{seg}.json"
            nv = f"{BASE}/r8c_bp{bp}/nav_{seg}.csv"
            if not (os.path.exists(bt) and os.path.exists(nv)):
                table[bp][y] = None
                continue
            b = json.load(open(bt))
            ret, mdd, nrow = nav_recalc(nv)
            ok = abs(ret - b["return_pct"]) < 0.02 and abs(mdd - b["mdd_pct"]) < 0.02
            if not ok:
                mismatches.append((bp, y, ret, b["return_pct"], mdd, b["mdd_pct"]))
            table[bp][y] = {
                "return_pct": b["return_pct"], "mdd_pct": b["mdd_pct"],
                "nav_ret": round(ret, 2), "nav_mdd": round(mdd, 2),
                "legs_total": b.get("n_trades"), "buys": b.get("n_buys"), "sells": b.get("n_sells"),
                "wins": b.get("n_wins"), "win_rate": b.get("win_rate"),
                "nav_rows": nrow, "verifier": "OK" if ok else "MISMATCH",
                "script_sha256": b.get("script_sha256"),
            }

    print("=" * 96)
    print("R8C 滑点敏感性表（5/10/15bp × 4年；同引擎同口径，出场=信号收盘→次日开盘）")
    print("=" * 96)
    print(f"{'bp':>4} | {'年份':<6} | {'收益%':>8} | {'MDD%':>8} | {'腿数':>5} | {'买/卖腿':>10} | {'胜率%':>6} | nav校验")
    print("-" * 96)
    for bp in BPS:
        for y in YEARS:
            r = table[bp][y]
            if not r:
                print(f"{bp:>4} | {y:<6} | {'(缺)':>8}")
                continue
            print(f"{bp:>4} | {y:<6} | {r['return_pct']:>+8.2f} | {r['mdd_pct']:>+8.2f} | "
                  f"{r['legs_total'] or 0:>5} | {str(r['buys'])+'/'+str(r['sells']):>10} | "
                  f"{r['win_rate'] or 0:>6.1f} | {r['verifier']}")
        print("-" * 96)

    print(f"\n[独立verifier] 重算nav vs bt json: {'ALL_MATCH' if not mismatches else mismatches}")

    # 滑点成本承重墙：5→15bp 收益衰减
    print("\n[滑点承重] 5bp → 15bp 收益衰减 (pp):")
    for y in YEARS:
        a = table[5][y]["return_pct"] if table[5][y] else None
        c = table[15][y]["return_pct"] if table[15][y] else None
        if a is not None and c is not None:
            print(f"  {y}: {a:+.2f}% → {c:+.2f}%  (衰减 {a-c:.2f}pp, 相对 {(a-c)/a*100:.1f}%)")

    out = f"{BASE}/r8c_sensitivity_summary.json"
    json.dump({"table": table, "verifier_mismatches": mismatches,
               "source": "engine_immutable.py sha=" + open(f"{BASE}/ENGINE_SHA.txt").read().strip()},
              open(out, "w"), ensure_ascii=False, indent=2)
    print(f"\n[OK] 汇总落盘 {out}")


if __name__ == "__main__":
    main()
