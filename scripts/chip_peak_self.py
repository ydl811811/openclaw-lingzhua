#!/usr/bin/env python3
"""自建筹码峰（主路）—— 新浪流通股本 + 日线 + 三角衰减。

模型假设（写死，非官方口径）：
- 窗口 N=240 个交易日（含当日；不足 240 日用全部可用日）。
- 三角权重：按年龄 i（0=当日，N-1=最早）w_i = (N-1-i)/(N-1)；最早一日权重 0，当日权重 1。
- 每日换手率 = volume_shares / outstanding_share * 100（%）；贡献质量 = (turnover_pct/100) * w_i。
- 当日价格区间 [low, high] 内按均匀分布铺开；价格网格 [窗口内最低 low, 最高 high] 等分 200 格，
  每格按其与 [low, high] 的重叠长度占比分配质量。
- 主峰价 = 质量最大格的中点价；90% 区间 = 累积质量 5%/95% 所在格的中点价；
  70% 区间 = 15%/85%；集中度 = (hi-lo)/(hi+lo)。

输出：
  <out-root>/chip/<YYYYMMDD>.csv      symbol,date,close,turnover_pct,peak_px,lo90,hi90,conc90,conc70,src_ver,generated_at
  <out-root>/turnover/<YYYYMMDD>.csv  symbol,date,volume_shares,outstanding_share,turnover_pct
同日重跑覆盖同文件（幂等）；失败整只写 NULL 行并在 stderr 记失败。
"""
import argparse, csv, datetime, json, os, sys, time, hashlib

try:
    import akshare as ak
except Exception as e:
    print(f"ERR import akshare: {e}", file=sys.stderr); sys.exit(2)

N_WINDOW = 240
BINS = 200
SRC_VER = "self_tri240_v1"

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

def fetch_rows(code, start_date, end_date):
    sym = to_sina_symbol(code)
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
            "turnover_sina": float(rec["turnover"]),
        })
    return rows

def quantile_price(dist, centers, q):
    total = sum(dist)
    if total <= 0:
        return None
    target = total * q
    cum = 0.0
    for mass, px in zip(dist, centers):
        cum += mass
        if cum >= target:
            return px
    return centers[-1]

def build_chip(rows):
    """rows: chronological, includes current day. Returns dict or raises."""
    if not rows:
        raise ValueError("no rows")
    seq = rows[-N_WINDOW:]
    n = len(seq)
    # validate turnover inputs
    for r in seq:
        if not (r["outstanding_share"] > 0) or not (r["volume"] >= 0):
            raise ValueError("invalid volume/outstanding_share")
    minp = min(r["low"] for r in seq)
    maxp = max(r["high"] for r in seq)
    if maxp <= 0 or maxp < minp:
        raise ValueError("invalid price range")
    width = (maxp - minp) / BINS if maxp > minp else 0.0
    centers = [minp + (j + 0.5) * width for j in range(BINS)] if width > 0 else [minp] * BINS
    dist = [0.0] * BINS
    for j, r in enumerate(seq):
        # j=0 oldest -> weight 0; j=n-1 newest -> weight 1
        w = (j / (n - 1)) if n > 1 else 1.0
        if w <= 0:
            continue
        turnover_pct = r["volume"] / r["outstanding_share"] * 100.0
        mass = (turnover_pct / 100.0) * w
        if mass <= 0:
            continue
        low, high = r["low"], r["high"]
        if width == 0:
            dist[0] += mass
            continue
        if high == low:
            idx = int((low - minp) / width)
            idx = max(0, min(BINS - 1, idx))
            dist[idx] += mass
            continue
        lo_idx = max(0, int((low - minp) / width))
        hi_idx = min(BINS - 1, int((high - minp) / width))
        span = high - low
        for b in range(lo_idx, hi_idx + 1):
            blo = minp + b * width
            bhi = blo + width
            ov = max(0.0, min(high, bhi) - max(low, blo))
            if ov > 0:
                dist[b] += mass * ov / span
    total = sum(dist)
    if total <= 0:
        raise ValueError("empty distribution")
    peak_idx = max(range(BINS), key=lambda i: dist[i])
    peak_px = centers[peak_idx]
    lo90 = quantile_price(dist, centers, 0.05)
    hi90 = quantile_price(dist, centers, 0.95)
    lo70 = quantile_price(dist, centers, 0.15)
    hi70 = quantile_price(dist, centers, 0.85)
    if lo90 is None or hi90 is None or lo70 is None or hi70 is None:
        raise ValueError("quantile failed")
    conc90 = 0.0 if (hi90 + lo90) == 0 else (hi90 - lo90) / (hi90 + lo90)
    conc70 = 0.0 if (hi70 + lo70) == 0 else (hi70 - lo70) / (hi70 + lo70)
    cur = seq[-1]
    cur_turn = cur["volume"] / cur["outstanding_share"] * 100.0
    below = sum(dist[i] for i in range(BINS) if centers[i] <= cur["close"])
    benefit = below / total if total > 0 else 0.0
    avg_cost = quantile_price(dist, centers, 0.5)
    return {
        "date": cur["date"],
        "close": round(cur["close"], 2),
        "benefit_ratio": round(benefit, 6),
        "avg_cost": round(avg_cost, 2) if avg_cost is not None else None,
        "turnover_pct": round(cur_turn, 6),
        "peak_px": round(peak_px, 2),
        "lo90": round(lo90, 2),
        "hi90": round(hi90, 2),
        "conc90": round(conc90, 6),
        "conc70": round(conc70, 6),
        "volume_shares": cur["volume"],
        "outstanding_share": cur["outstanding_share"],
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="YYYYMMDD")
    ap.add_argument("--codes", default="")
    ap.add_argument("--codes-file", default="")
    ap.add_argument("--out-root", default="/vol2/YDL/.openclaw/workspace/a_stock_plan/data")
    args = ap.parse_args()
    codes = []
    if args.codes:
        codes += [c.strip() for c in args.codes.split(",") if c.strip()]
    if args.codes_file:
        codes += [l.strip() for l in open(args.codes_file, encoding="utf-8") if l.strip() and not l.startswith("#")]
    codes = sorted(set(codes), key=lambda x: x.upper())
    d = datetime.datetime.strptime(args.date, "%Y%m%d")
    start_date = (d - datetime.timedelta(days=600)).strftime("%Y%m%d")
    req_date = d.strftime("%Y-%m-%d")
    chip_dir = os.path.join(args.out_root, "chip")
    turn_dir = os.path.join(args.out_root, "turnover")
    os.makedirs(chip_dir, exist_ok=True)
    os.makedirs(turn_dir, exist_ok=True)
    chip_path = os.path.join(chip_dir, f"{args.date}.csv")
    turn_path = os.path.join(turn_dir, f"{args.date}.csv")
    generated_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    chip_fields = ["symbol","date","close","turnover_pct","peak_px","lo90","hi90","conc90","conc70","src_ver","generated_at"]
    turn_fields = ["symbol","date","volume_shares","outstanding_share","turnover_pct"]
    ok = fail = 0
    t0 = time.time()
    # overwrite (idempotent), sorted by symbol
    with open(chip_path, "w", newline="", encoding="utf-8") as fc, open(turn_path, "w", newline="", encoding="utf-8") as ft:
        wc = csv.DictWriter(fc, fieldnames=chip_fields)
        wt = csv.DictWriter(ft, fieldnames=turn_fields)
        wc.writeheader(); wt.writeheader()
        for code in codes:
            sym = code.upper()
            try:
                rows = fetch_rows(code, start_date, args.date)
                if not rows:
                    raise ValueError("no rows")
                if rows[-1]["date"] != req_date:
                    raise ValueError(f"stale data: latest={rows[-1]['date']} requested={req_date}")
                res = build_chip(rows)
                wc.writerow({"symbol": sym, "date": res["date"], "close": res["close"],
                             "turnover_pct": res["turnover_pct"], "peak_px": res["peak_px"],
                             "lo90": res["lo90"], "hi90": res["hi90"], "conc90": res["conc90"],
                             "conc70": res["conc70"], "src_ver": SRC_VER, "generated_at": generated_at})
                wt.writerow({"symbol": sym, "date": res["date"],
                             "volume_shares": res["volume_shares"],
                             "outstanding_share": res["outstanding_share"],
                             "turnover_pct": res["turnover_pct"]})
                ok += 1
            except Exception as e:
                fail += 1
                err = f"{type(e).__name__}: {str(e)[:160]}"
                wc.writerow({"symbol": sym, "date": req_date, "src_ver": SRC_VER, "generated_at": generated_at})
                wt.writerow({"symbol": sym, "date": req_date})
                print(f"FAIL {code}: {err}", file=sys.stderr)
    print(json.dumps({"date": args.date, "codes": len(codes), "ok": ok, "fail": fail,
                      "elapsed_sec": round(time.time()-t0, 2),
                      "chip": chip_path, "turnover": turn_path,
                      "chip_sha12": hashlib.sha256(open(chip_path,'rb').read()).hexdigest()[:12],
                      "turnover_sha12": hashlib.sha256(open(turn_path,'rb').read()).hexdigest()[:12]}, ensure_ascii=False))

if __name__ == "__main__":
    main()
