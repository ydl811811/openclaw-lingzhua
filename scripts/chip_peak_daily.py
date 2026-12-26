#!/usr/bin/env python3
"""每日筹码峰（CYQ）增量计算 —— 本地方案（不依赖东财 push2his）。

数据源：新浪日线（akshare.stock_zh_a_hist_sina，免费）。
算法：与 akshare stock_cyq_em 同源码的 CYQCalculator（range 未启用，使用最近最多 210 根日 K；factor=150）。
输出：每交易日一个 CSV，字段固定、按 symbol 排序、带 generated_at。

用法：
  python chip_peak_daily.py --date 20261221 --codes-file /tmp/codes.txt --out-dir /tmp/chip_out
  python chip_peak_daily.py --date 20261221 --codes 000001.SZ,600519.SH,002148.SZ --out-dir /tmp/chip_out
"""
import argparse, csv, datetime, json, os, sys, time, hashlib

try:
    import akshare as ak
except Exception as e:
    print(f"ERR import akshare: {e}", file=sys.stderr); sys.exit(2)

FACTOR = 150

def to_precision12(x):
    # 近似 JS Number.toPrecision(12)
    return float(f"{x:.12g}") if x else 0.0

def cyq_latest(rows):
    """rows: list of dicts with date, open, high, low, close, volume, amount, turnover (fraction).
    Returns dict of latest day's CYQ fields."""
    if not rows:
        return None
    # 最多最近 210 根（东财 stock_cyq_em 的 lmt=210）
    rows = rows[-210:]
    maxprice = max(r["high"] for r in rows)
    minprice = min(r["low"] for r in rows)
    accuracy = max(0.01, (maxprice - minprice) / (FACTOR - 1))
    xdata = [0.0] * FACTOR
    for r in rows:
        o, h, l, c = r["open"], r["high"], r["low"], r["close"]
        avg = (o + c + h + l) / 4.0
        hsl = r["turnover"] * 100.0  # Sina turnover is fraction; JS expects percent
        turnoverRate = min(1.0, hsl / 100.0) if hsl else 0.0
        H = int((h - minprice) // accuracy)
        L = int(-(-(l - minprice) // accuracy))  # ceil
        if h == l:
            gp0 = FACTOR - 1
        else:
            gp0 = 2.0 / (h - l)
        gp1 = int((avg - minprice) // accuracy)
        for n in range(FACTOR):
            xdata[n] *= (1.0 - turnoverRate)
        if h == l:
            xdata[gp1] += gp0 * turnoverRate / 2.0
        else:
            for j in range(L, H + 1):
                curprice = minprice + accuracy * j
                if curprice <= avg:
                    if abs(avg - l) < 1e-8:
                        xdata[j] += gp0 * turnoverRate
                    else:
                        xdata[j] += (curprice - l) / (avg - l) * gp0 * turnoverRate
                else:
                    if abs(h - avg) < 1e-8:
                        xdata[j] += gp0 * turnoverRate
                    else:
                        xdata[j] += (h - curprice) / (h - avg) * gp0 * turnoverRate
    total = sum(to_precision12(x) for x in xdata)
    current = rows[-1]["close"]
    below = sum(to_precision12(xdata[i]) for i in range(FACTOR) if current >= minprice + i * accuracy)
    benefit = 0.0 if total == 0 else below / total
    def cost_by_chip(chip):
        s = 0.0
        for i in range(FACTOR):
            x = to_precision12(xdata[i])
            if s + x > chip:
                return minprice + i * accuracy
            s += x
        return 0.0
    def pct(percent):
        ps = [(1.0 - percent) / 2.0, (1.0 + percent) / 2.0]
        pr = [cost_by_chip(total * ps[0]), cost_by_chip(total * ps[1])]
        con = 0.0 if pr[0] + pr[1] == 0 else (pr[1] - pr[0]) / (pr[0] + pr[1])
        return pr[0], pr[1], con
    l90, h90, c90 = pct(0.9)
    l70, h70, c70 = pct(0.7)
    peak_idx = max(range(FACTOR), key=lambda i: xdata[i])
    peak_px = minprice + peak_idx * accuracy
    return {
        "date": rows[-1]["date"],
        "close": round(rows[-1]["close"], 2),
        "peak_px": round(peak_px, 2),
        "benefit_ratio": round(benefit, 6),
        "avg_cost": round(cost_by_chip(total * 0.5), 2),
        "cost90_low": round(l90, 2),
        "cost90_high": round(h90, 2),
        "cost90_concentration": round(c90, 6),
        "cost70_low": round(l70, 2),
        "cost70_high": round(h70, 2),
        "cost70_concentration": round(c70, 6),
        "volume_shares": rows[-1]["volume"],
        "outstanding_share": rows[-1]["outstanding_share"],
        "turnover_pct": round(rows[-1]["volume"] / rows[-1]["outstanding_share"] * 100.0, 6) if rows[-1]["outstanding_share"] else None,
    }

def to_sina_symbol(code):
    c = code.strip().upper()
    if "." in c:
        num, ex = c.split(".")[0], c.split(".")[1]
    else:
        num, ex = c, ""
    if ex == "SH" or (not ex and num.startswith("6")):
        return "sh" + num
    if ex == "BJ" or (not ex and num.startswith(("8", "4", "92"))):
        return "bj" + num
    return "sz" + num

def fetch_rows(code, start_date="20250101", end_date=None):
    sym = to_sina_symbol(code)
    end_date = end_date or datetime.date.today().strftime("%Y%m%d")
    if hasattr(ak, "stock_zh_a_hist_sina"):
        df = ak.stock_zh_a_hist_sina(symbol=sym, start_date=start_date, end_date=end_date, adjust="")
    else:
        # 旧版 akshare（NAS 1.18.55）函数名不同，列一致
        df = ak.stock_zh_a_daily(symbol=sym, start_date=start_date, end_date=end_date, adjust="")
    rows = []
    for rec in df.to_dict(orient="records"):
        rows.append({
            "date": str(rec["date"]),
            "open": float(rec["open"]), "high": float(rec["high"]),
            "low": float(rec["low"]), "close": float(rec["close"]),
            "volume": float(rec["volume"]), "amount": float(rec["amount"]),
            "outstanding_share": float(rec["outstanding_share"]),
            "turnover": float(rec["turnover"]),
        })
    return rows

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="YYYYMMDD")
    ap.add_argument("--codes", default="", help="comma separated 000001.SZ,...")
    ap.add_argument("--codes-file", default="", help="one code per line")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--out-root", default="", help="if set, writes <out-root>/chip/<date>.csv and <out-root>/turnover/<date>.csv")
    ap.add_argument("--start-date", default="20250101")
    args = ap.parse_args()
    codes = []
    if args.codes:
        codes += [c.strip() for c in args.codes.split(",") if c.strip()]
    if args.codes_file:
        codes += [l.strip() for l in open(args.codes_file, encoding="utf-8") if l.strip() and not l.startswith("#")]
    # dedupe + sort by normalized code
    codes = sorted(set(codes), key=lambda x: x.upper())
    if not args.out_dir and not args.out_root:
        ap.error("need --out-dir or --out-root")
    if args.out_root:
        chip_dir = os.path.join(args.out_root, "chip")
        turn_dir = os.path.join(args.out_root, "turnover")
        os.makedirs(chip_dir, exist_ok=True); os.makedirs(turn_dir, exist_ok=True)
        out_path = os.path.join(chip_dir, f"{args.date}.csv")
        turn_path = os.path.join(turn_dir, f"{args.date}.csv")
    else:
        os.makedirs(args.out_dir, exist_ok=True)
        out_path = os.path.join(args.out_dir, f"chip_peak_{args.date}.csv")
        turn_path = os.path.join(args.out_dir, f"turnover_{args.date}.csv")
    fields = ["symbol","date","benefit_ratio","avg_cost","cost90_low","cost90_high","cost90_concentration","cost70_low","cost70_high","cost70_concentration","status","error","src","verification","generated_at"]
    turn_fields = ["symbol","date","volume_shares","outstanding_share","turnover_pct"]
    generated_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ok = fail = 0
    t0 = time.time()
    with open(out_path, "w", newline="", encoding="utf-8") as f, open(turn_path, "w", newline="", encoding="utf-8") as ft:
        w = csv.DictWriter(f, fieldnames=fields)
        wt = csv.DictWriter(ft, fieldnames=turn_fields)
        w.writeheader(); wt.writeheader()
        for code in codes:
            try:
                rows = fetch_rows(code, start_date=args.start_date, end_date=args.date)
                if not rows:
                    raise ValueError("no rows")
                req_date = args.date[:4] + "-" + args.date[4:6] + "-" + args.date[6:8]
                if rows[-1]["date"] != req_date:
                    raise ValueError(f"stale data: latest={rows[-1]['date']} requested={req_date}")
                res = cyq_latest(rows)
                if not res:
                    raise ValueError("no rows")
                rec = {"symbol": code.upper(), "date": res["date"], "benefit_ratio": res["benefit_ratio"],
                       "avg_cost": res["avg_cost"], "cost90_low": res["cost90_low"], "cost90_high": res["cost90_high"],
                       "cost90_concentration": res["cost90_concentration"], "cost70_low": res["cost70_low"],
                       "cost70_high": res["cost70_high"], "cost70_concentration": res["cost70_concentration"],
                       "status": "OK", "error": "", "src": "cyq_calc@sina", "verification": "unverified",
                       "generated_at": generated_at}
                w.writerow(rec)
                wt.writerow({"symbol": code.upper(), "date": res["date"], "volume_shares": res["volume_shares"],
                             "outstanding_share": res["outstanding_share"], "turnover_pct": res["turnover_pct"]})
                ok += 1
            except Exception as e:
                fail += 1
                err = f"{type(e).__name__}: {str(e)[:160]}"
                w.writerow({"symbol": code.upper(), "date": args.date[:4]+"-"+args.date[4:6]+"-"+args.date[6:8],
                            "status": "FAIL", "error": err, "src": "cyq_calc@sina", "verification": "unverified", "generated_at": generated_at})
                wt.writerow({"symbol": code.upper(), "date": args.date[:4]+"-"+args.date[4:6]+"-"+args.date[6:8]})
                print(f"FAIL {code}: {err}", file=sys.stderr)
    print(json.dumps({"date": args.date, "codes": len(codes), "ok": ok, "fail": fail, "elapsed_sec": round(time.time()-t0,2), "out": out_path, "turnover": turn_path, "sha12": hashlib.sha256(open(out_path,'rb').read()).hexdigest()[:12], "turnover_sha12": hashlib.sha256(open(turn_path,'rb').read()).hexdigest()[:12]}, ensure_ascii=False))

if __name__ == "__main__":
    main()
