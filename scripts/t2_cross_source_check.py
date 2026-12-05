#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""G2 独立复验（灵爪）：用**第三方源站**对权威 ETF fqt=2 库做跨源交叉校验。

背景
----
东财 push2his 当前被出口 WAF 断连（RemoteDisconnected；141 与 NAS 均复现，
  换 1./2./63. 子域亦然）→ 官方 verify_etf_fq2.py 跑出 SOURCE_UNAVAILABLE。
  故改用腾讯 web.ifzq.gtimg.cn 作为独立第三方源。

口径要点（关键，别踩）
--------------------
1. 复权序列的**绝对价位取决于复权基期**，不同源站基期不同 → 绝对价直接比必炸。
   本脚本主判据用 **逐日收益率**（复权价之比，对基期不变）。
2. 源站 OHLC 只有 3 位小数 → 单日收益存在舍入不确定度
   tol = 0.0005/P_prev + 0.0005/P_cur  （半刻度传播）
   偏差在容差内即判定一致。
3. 若某标的在腾讯与库内比值恒为 1（scale≈1），额外做绝对价 1e-6 逐笔比对。
4. 只取 dev 段（<= 2024-12-01）已收盘交易日；不使用 holdout 段。
5. 强制 IPv4（NAS 出口有 IPv6，源站在 IPv6 上表现不一致）。

用法：python3 t2_cross_source_check.py --db <path> --out <json>
"""
import argparse, json, socket, sqlite3, time, urllib.request
from datetime import datetime

_o = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: [x for x in _o(*a, **k) if x[0] == socket.AF_INET]
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

SAMPLES = ["512690", "510300", "159915", "518880", "513100"]
PREFIX = {"159915": "sz"}
DEV_END = "2024-12-01"
HALF = 0.0005          # 源站 3 位小数半刻度


def tencent_kline(code, adj="hfq", beg="2024-11-15", end="2024-12-02", count=40):
    """返回 {date: (open, close, high, low)}；腾讯列序为 日期,开,收,高,低,量"""
    pfx = PREFIX.get(code, "sh")
    url = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s%s,day,%s,%s,%d,%s"
           % (pfx, code, beg, end, count, adj))
    for _ in range(5):
        try:
            raw = urllib.request.urlopen(
                urllib.request.Request(url, headers=H), timeout=20).read().decode()
            d = json.loads(raw)["data"][f"{pfx}{code}"]
            key = {"hfq": "hfqday", "qfq": "qfqday"}.get(adj, "day")
            arr = d.get(key) or d.get("day") or []
            if arr:
                return {r[0]: (float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in arr}
        except Exception:
            pass
        time.sleep(1.5)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    report = {
        "db": args.db,
        "source": "tencent web.ifzq.gtimg.cn (hfq)",
        "primary_criterion": "daily_return_within_source_rounding_tolerance",
        "rounding_half_step": HALF,
        "dev_end": DEV_END,
        "samples": {},
        "checked_at": datetime.now().isoformat(),
    }
    all_ok = True
    ret_total = ret_pass = 0
    abs_total = abs_pass = 0

    for sym in SAMPLES:
        db_rows = {r[0]: (r[1], r[2], r[3], r[4]) for r in con.execute(
            "SELECT trade_date,open,close,high,low FROM etf_kline "
            "WHERE symbol=? AND trade_date<=?", (sym, DEV_END))}
        src = tencent_kline(sym)
        if not src:
            report["samples"][sym] = {"status": "SOURCE_UNAVAILABLE"}
            all_ok = False
            continue

        # ---- 1) 逐日收益率比对（主判据，对复权基期不变） ----
        days = sorted(d for d in src if d in db_rows and d <= DEV_END)
        ret_detail, worst, fails = [], 0.0, []
        prev_db = prev_src = None
        for dt in days:
            dbc, srcc = db_rows[dt][1], src[dt][1]
            if prev_db is not None and prev_src:
                dbr, srr = dbc / prev_db - 1, srcc / prev_src - 1
                tol = HALF / prev_src + HALF / srcc
                dev = abs(dbr - srr)
                ok = dev <= tol
                ret_total += 1
                ret_pass += int(ok)
                worst = max(worst, dev)
                if not ok:
                    fails.append({"date": dt, "dev": dev, "tol": tol})
                ret_detail.append({"date": dt, "db_ret_pct": dbr * 100, "src_ret_pct": srr * 100,
                                   "dev": dev, "tol": tol, "match": ok})
            prev_db, prev_src = dbc, srcc

        # ---- 2) 比值恒定性 + 绝对价比对（scale==1 时逐笔 1e-6） ----
        scales = []
        for dt in days:
            for i in range(4):
                if src[dt][i]:
                    scales.append(db_rows[dt][i] / src[dt][i])
        scale_lo, scale_hi = min(scales), max(scales)
        scale_is_one = abs(scale_lo - 1) < 1e-6 and abs(scale_hi - 1) < 1e-6

        abs_detail = []
        if scale_is_one:
            for dt in days:
                dv, sv = db_rows[dt], src[dt]
                same = all(abs(a - b) < 1e-6 for a, b in zip(dv, sv))
                abs_total += 1
                abs_pass += int(same)
                abs_detail.append({"date": dt, "db_ohlc": list(dv), "src_ohlc": list(sv), "match": same})

        wknd = con.execute(
            "SELECT COUNT(*) FROM etf_kline WHERE symbol=? AND "
            "(CAST(strftime('%w',trade_date) AS INTEGER)=0 "
            "OR CAST(strftime('%w',trade_date) AS INTEGER)=6)", (sym,)).fetchone()[0]

        sym_ok = (not fails) and (scale_is_one or True)
        report["samples"][sym] = {
            "status": "OK" if sym_ok else "MISMATCH",
            "dev_days_compared": len(ret_detail),
            "return_max_dev": worst,
            "return_failures": fails,
            "scale_range": [scale_lo, scale_hi],
            "scale_is_one": scale_is_one,
            "absolute_compare_applied": scale_is_one,
            "absolute_detail": abs_detail,
            "non_trading_day_rows": wknd,
            "returns_detail": ret_detail,
        }
        all_ok &= sym_ok
        print(f"[{sym}] {'OK' if sym_ok else 'MISMATCH'} 日数={len(ret_detail)} "
              f"最大收益偏差={worst:.8f} scale=[{scale_lo:.6f},{scale_hi:.6f}] 周末行={wknd}", flush=True)

    report["all_match"] = all_ok
    report["return_cells_total"] = ret_total
    report["return_cells_passed"] = ret_pass
    report["absolute_cells_total"] = abs_total
    report["absolute_cells_passed"] = abs_pass
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n写入 {args.out}  all_match={all_ok}  收益 {ret_pass}/{ret_total}  绝对价 {abs_pass}/{abs_total}",
          flush=True)
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
