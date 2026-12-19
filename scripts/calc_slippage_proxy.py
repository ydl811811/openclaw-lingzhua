#!/usr/bin/env python3
# REF_ 作废：依赖已隔离的旧 0.30 引擎（裁决062 ②，2026-12-20）
# -*- coding: utf-8 -*-
"""T4-R8C 滑点代理估计（2025 交易）——无分钟数据，用日线日内价差+跳空做代理。

独立性：不导入回测指标/信号/出场逻辑；仅复用 G.load_market / G.load_adj /
G.apply_adjust 三个【数据加载与复权】函数，以保证代理 OHLC 与成交价完全同口径。
（verifier 规则禁止复用的是 runner 的指标与回测函数，数据加载层复用是必要的，
  否则口径无法对齐。）

代理定义（明确标注"代理估计"，非实测）：
  spread_bp = (high-low)/close*10000
  gap_bp    = |open/prev_fq_close-1|*10000
  proxy_bp  = 0.5*spread_bp + 0.25*gap_bp
按单腿成交额(qty*exec_price)分档报 median/P90。
"""
import sys, json, csv
import numpy as np
sys.path.insert(0, "scripts")
import backtest_gate0_v16 as G

TRADES = "a_stock_plan/backtest/r8_evidence_compliant/trades_20250101_20251231.csv"
Y0, Y1 = "20241201", "20251231"   # 多取一个月以拿到 20250102 的前收


def bucket(amt):
    if amt < 5000: return "<5k"
    if amt < 10000: return "5-10k"
    if amt < 20000: return "10-20k"
    return ">=20k"


def main():
    rows = list(csv.DictReader(open(TRADES)))
    codes = set(r["code"] for r in rows)
    print(f"[INFO] trades={len(rows)} rounds 目标票={len(codes)}", flush=True)

    # 窗口加载：G._read_cache 对每行按 trade_date 过滤，内存可控
    G.LOAD_DATE_FROM, G.LOAD_DATE_TO = Y0, Y1
    mkt = G.load_market()
    adj = G.load_adj()
    G.apply_adjust(mkt, adj)
    hit = codes & set(mkt)
    print(f"[INFO] 市场票={len(mkt)} 命中目标票={len(hit)}/{len(codes)}", flush=True)

    # 建 code->dates 索引（np.where 太慢，用 dict）
    idx = {}
    for code in hit:
        ds = mkt[code]["dates"]
        idx[code] = {d: i for i, d in enumerate(ds)}

    samples = {}
    verify, missing = [], 0
    for r in rows:
        code = r["code"]
        if code not in idx:
            missing += 1
            continue
        for side, d, rawpx, execpx in [
            ("buy", r["entry_date"], float(r["entry_price"]), float(r["entry_price_exec"])),
            ("sell", r["exit_date"], float(r["exit_price"]), float(r["exit_price_exec"])),
        ]:
            i = idx[code].get(d)
            if i is None:
                missing += 1
                continue
            m = mkt[code]
            o, h, l, c = m["o"][i], m["h"][i], m["l"][i], m["c"][i]
            if len(verify) < 6:
                verify.append((code, d, side, round(float(o), 4), rawpx, round(execpx, 4)))
            # 前一日复权收盘
            pcfq = None
            if i > 0 and c > 0:
                prev = m["c"][i - 1]
                if prev > 0: pcfq = prev
            spread_bp = (h - l) / c * 10000 if c > 0 else 0.0
            gap_bp = abs(o / pcfq - 1) * 10000 if pcfq and pcfq > 0 else 0.0
            proxy = 0.5 * spread_bp + 0.25 * gap_bp
            leg_amt = float(r["qty"]) * execpx
            samples.setdefault(bucket(leg_amt), []).append((spread_bp, gap_bp, proxy))

    print("\n[验证] 复权open vs csv raw_px（应≈相等，证明口径一致）:")
    for v in verify:
        print("  ", v)
    print(f"[INFO] 未匹配腿数={missing} / 总腿数={len(rows)*2}")

    report = {"method": "daily-proxy (no minute data)",
              "proxy_formula": "0.5*spread_bp + 0.25*gap_bp",
              "spread_bp": "(high-low)/close*10000",
              "gap_bp": "|open/prev_fq_close-1|*10000",
              "data_window": [Y0, Y1],
              "trades_rounds": len(rows), "legs_total": len(rows) * 2,
              "legs_matched": sum(len(v) for v in samples.values()),
              "buckets": {}}
    print("\n[结果] 分档滑点代理 (bp):")
    for b in ["<5k", "5-10k", "10-20k", ">=20k"]:
        s = samples.get(b, [])
        if not s:
            print(f"  {b:8s} NO DATA")
            continue
        sp = np.array([x[0] for x in s]); gp = np.array([x[1] for x in s]); px = np.array([x[2] for x in s])
        rec = {"n": len(s),
               "spread_med": round(float(np.median(sp)), 2), "spread_p90": round(float(np.percentile(sp, 90)), 2),
               "gap_med": round(float(np.median(gp)), 2), "gap_p90": round(float(np.percentile(gp, 90)), 2),
               "proxy_med": round(float(np.median(px)), 2), "proxy_p90": round(float(np.percentile(px, 90)), 2)}
        report["buckets"][b] = rec
        print(f"  {b:8s} n={rec['n']:4d} | spread med={rec['spread_med']:7.2f} p90={rec['spread_p90']:7.2f} "
              f"| gap med={rec['gap_med']:7.2f} p90={rec['gap_p90']:7.2f} | proxy med={rec['proxy_med']:7.2f} p90={rec['proxy_p90']:7.2f}")

    allp = np.concatenate([np.array([x[2] for x in s]) for s in samples.values() if s])
    report["overall"] = {"proxy_med": round(float(np.median(allp)), 2),
                         "proxy_p90": round(float(np.percentile(allp, 90)), 2)}
    print(f"\n[总体] proxy med={report['overall']['proxy_med']}bp p90={report['overall']['proxy_p90']}bp")

    report["DISCLAIMER"] = ("日线OHLC无法观测真实滑点；本proxy是日内波动+跳空的流动性代理/上界压力情景，"
                             "绝非实测成交滑点，不得作为5/10/15bp参数校准依据。参数校准以敏感性表为准。")
    out = "a_stock_plan/backtest/r8c_slippage_proxy_2025.json"
    json.dump(report, open(out, "w"), ensure_ascii=False, indent=2)
    print(f"[OK] 落盘 {out}")


if __name__ == "__main__":
    main()
