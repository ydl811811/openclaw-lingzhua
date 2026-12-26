#!/usr/bin/env python3
"""双模型筹码峰（cyq_calc + self_tri240）并出 + divergent 闸。

- 每只票计算两套模型：model=cyq_calc 与 model=self_tri240，字段名一致。
- divergent：|conc90_self - conc90_cyq| / conc90_cyq > 30% -> divergent=1。
- **chip CSV 只写非 divergent 的 ok 行（每票两行）；divergent/失败行不进 chip CSV，只进 chip_run.log 计数。**
- 两套均为自算；verification=unverified（东财官方值不可达，互证 != 与官方一致）。
- peak_px = 筹码分布的众数价位（分布最高点），不是支撑位，也不是压力位；它只表示"历史成本最集中的那个价"，不构成任何买卖依据。
- 池文件缺失/为空 -> 整轮 abort（非零退出），不写半截文件。
- 观察终止线：连续 5 个交易日 trusted_pct < 10% -> 写 chip/STOP 并生成 STOP_ARCHIVE_<date>.md，后续运行直接停跑（退出 0，不取数）。
- STOP 只能由主控天时以新裁决解除；脚本不提供任何自动恢复路径。
- 输出：<out-root>/chip/<date>.csv、<out-root>/turnover/<date>.csv、<out-root>/chip/chip_run.log
"""
import argparse, csv, datetime, json, os, sys, time, hashlib

try:
    from chip_peak_daily import fetch_rows, cyq_latest
    from chip_peak_self import build_chip
except Exception as e:
    print(f"ERR import sibling scripts: {e}", file=sys.stderr); sys.exit(2)

FIELDS = ["symbol","date","close","turnover_pct","peak_px","lo90","hi90","conc90","conc70",
          "benefit_ratio","avg_cost","model","divergent","src","verification","status","error","generated_at"]
TURN_FIELDS = ["symbol","date","volume_shares","outstanding_share","turnover_pct"]

def rel_divergent(cyq_c, self_c):
    if cyq_c is None or self_c is None:
        return 1
    if cyq_c == 0:
        return 1 if self_c != 0 else 0
    return 1 if abs(self_c - cyq_c) / abs(cyq_c) > 0.30 else 0

def pool_status_of(pool_file, codes):
    """从池文件同名 .json 的 status 读 ok/data_gap/empty；无 json 时按是否为空判。"""
    st = None
    if pool_file:
        jp = os.path.splitext(pool_file)[0] + ".json"
        if os.path.isfile(jp):
            try:
                with open(jp, encoding="utf-8") as fj:
                    st = (json.load(fj) or {}).get("status")
            except Exception:
                st = None
    if st in ("ok", "data_gap", "empty"):
        return st
    return "ok" if codes else "empty"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="YYYYMMDD")
    ap.add_argument("--pool-file", default="", help="pool/<pool_date>.txt, one ts_code per line")
    ap.add_argument("--codes", default="", help="test override, comma separated")
    ap.add_argument("--out-root", default="/vol2/YDL/.openclaw/workspace/a_stock_plan/data")
    ap.add_argument("--stop-ratio", type=float, default=0.10)
    ap.add_argument("--stop-days", type=int, default=5)
    args = ap.parse_args()
    codes = []
    if args.codes:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    else:
        if not args.pool_file:
            print(json.dumps({"error": "no_pool_file", "msg": "need --pool-file (or --codes for test)"}, ensure_ascii=False), file=sys.stderr)
            sys.exit(2)
        if not os.path.isfile(args.pool_file):
            print(json.dumps({"error": "pool_file_missing", "path": args.pool_file}, ensure_ascii=False), file=sys.stderr)
            sys.exit(2)
        with open(args.pool_file, encoding="utf-8") as f:
            codes = [l.strip() for l in f if l.strip() and not l.startswith("#")]
        if not codes:
            print(json.dumps({"error": "pool_file_empty", "path": args.pool_file}, ensure_ascii=False), file=sys.stderr)
            sys.exit(2)
    codes = sorted(set(c.upper() for c in codes))
    pool_status = pool_status_of(args.pool_file, codes)
    d = datetime.datetime.strptime(args.date, "%Y%m%d")
    start_date = (d - datetime.timedelta(days=600)).strftime("%Y%m%d")
    req_date = d.strftime("%Y-%m-%d")
    chip_dir = os.path.join(args.out_root, "chip")
    turn_dir = os.path.join(args.out_root, "turnover")
    os.makedirs(chip_dir, exist_ok=True); os.makedirs(turn_dir, exist_ok=True)
    chip_path = os.path.join(chip_dir, f"{args.date}.csv")
    turn_path = os.path.join(turn_dir, f"{args.date}.csv")
    log_path = os.path.join(chip_dir, "chip_run.log")
    stop_path = os.path.join(chip_dir, "STOP")
    if os.path.isfile(stop_path):
        print(json.dumps({"stopped": True, "stop_file": stop_path, "date": args.date}, ensure_ascii=False))
        return
    generated_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n_ok = n_fail = n_div = 0
    t0 = time.time()
    with open(chip_path, "w", newline="", encoding="utf-8") as fc, open(turn_path, "w", newline="", encoding="utf-8") as ft:
        wc = csv.DictWriter(fc, fieldnames=FIELDS); wt = csv.DictWriter(ft, fieldnames=TURN_FIELDS)
        wc.writeheader(); wt.writeheader()
        for code in codes:
            sym = code.upper()
            try:
                rows = fetch_rows(code, start_date=start_date, end_date=args.date)
                if not rows:
                    raise ValueError("no rows")
                if rows[-1]["date"] != req_date:
                    raise ValueError(f"stale data: latest={rows[-1]['date']} requested={req_date}")
                cyq = cyq_latest(rows)
                selfm = build_chip(rows)
                if not cyq or not selfm:
                    raise ValueError("empty model result")
                div = rel_divergent(cyq["cost90_concentration"], selfm["conc90"])
                if div:
                    n_div += 1
                # 基础换手率数据：成功取到就落 turnover（含 divergent 票，供单独复核）
                wt.writerow({"symbol": sym, "date": cyq["date"], "volume_shares": cyq["volume_shares"],
                             "outstanding_share": cyq["outstanding_share"], "turnover_pct": cyq["turnover_pct"]})
                if not div:
                    common = {"symbol": sym, "date": cyq["date"], "close": cyq["close"],
                              "turnover_pct": cyq["turnover_pct"], "divergent": 0,
                              "verification": "unverified", "status": "OK", "error": "",
                              "generated_at": generated_at}
                    wc.writerow({**common, "model": "cyq_calc", "src": "cyq_calc@sina",
                                 "peak_px": cyq["peak_px"], "lo90": cyq["cost90_low"], "hi90": cyq["cost90_high"],
                                 "conc90": cyq["cost90_concentration"], "conc70": cyq["cost70_concentration"],
                                 "benefit_ratio": cyq["benefit_ratio"], "avg_cost": cyq["avg_cost"]})
                    wc.writerow({**common, "model": "self_tri240", "src": "self_tri240@sina",
                                 "peak_px": selfm["peak_px"], "lo90": selfm["lo90"], "hi90": selfm["hi90"],
                                 "conc90": selfm["conc90"], "conc70": selfm["conc70"],
                                 "benefit_ratio": selfm["benefit_ratio"], "avg_cost": selfm["avg_cost"]})
                n_ok += 1
            except Exception as e:
                n_fail += 1
                err = f"{type(e).__name__}: {str(e)[:160]}"
                # chip CSV 只留 ok 行；失败只进日志计数
                print(f"FAIL {code}: {err}", file=sys.stderr)
    elapsed = round(time.time() - t0, 2)
    n_trusted = n_ok - n_div
    trusted_pct = round(n_trusted / len(codes) * 100.0, 2) if codes else 0.0
    # daily log: one line per date, replace same date on rerun
    log_fields = ["date","n_pool","n_ok","n_fail","n_divergent","n_trusted","trusted_pct","pool_status","elapsed_sec"]
    old_lines = []
    if os.path.isfile(log_path):
        with open(log_path, encoding="utf-8") as f:
            old_lines = [l for l in f.read().splitlines() if l and not l.startswith(args.date + ",")]
    expected_header = ",".join(log_fields)
    if old_lines and old_lines[0] == expected_header:
        header, body = old_lines[0], old_lines[1:]
    elif old_lines:
        # migrate old header (no pool_status) -> insert ok at index 7 for existing rows
        header, body = expected_header, []
        for l in old_lines:
            parts = l.split(",")
            if len(parts) == 8 and parts[0].isdigit():
                parts = parts[:7] + ["ok"] + parts[7:]
            body.append(",".join(parts))
        body = body[1:]  # drop old header line
    else:
        header, body = expected_header, []
    with open(log_path, "w", encoding="utf-8", newline="") as f:
        f.write(header + "\n")
        for l in body:
            f.write(l + "\n")
        f.write(f"{args.date},{len(codes)},{n_ok},{n_fail},{n_div},{n_trusted},{trusted_pct},{pool_status},{elapsed}\n")
    # observation stop line: last N logged days must all be pool_status=ok and trusted_pct < stop_ratio
    stop_triggered = False
    all_rows = []
    with open(log_path, encoding="utf-8") as f:
        rd = csv.reader(f)
        hdr = next(rd, None)
        for row in rd:
            if len(row) >= 9:
                all_rows.append(row)
    recent = all_rows[-args.stop_days:]
    if len(recent) >= args.stop_days:
        ratios = []
        statuses = []
        for row in recent:
            statuses.append(row[7])
            try:
                npool = int(row[1]); ntrust = int(row[5])
                ratios.append((ntrust / npool) if npool > 0 else 0.0)
            except Exception:
                ratios.append(1.0)
        if all(st == "ok" for st in statuses) and all(r < args.stop_ratio for r in ratios):
            stop_triggered = True
            archive = os.path.join(chip_dir, f"STOP_ARCHIVE_{args.date}.md")
            with open(archive, "w", encoding="utf-8") as fa:
                fa.write(f"# 筹码峰观察终止线触发（{args.date}）\n\n")
                fa.write(f"连续 {args.stop_days} 个交易日可信比例 < {args.stop_ratio*100:.1f}%。\n\n")
                fa.write("| date | n_pool | n_trusted | trusted_pct |\n|---|---:|---:|---:|\n")
                for row in recent:
                    fa.write(f"| {row[0]} | {row[1]} | {row[5]} | {row[6]}% |\n")
                fa.write("\n按裁决 111：停跑并出封档件。\n\n")
                fa.write(f"## 谁能解除\n\n- 只有主控天时（我）能解除；解除需新裁决。\n- 脚本不提供任何自动恢复路径；`chip/STOP` 存在即停跑（退出 0，不取数），直到天时新裁决。\n")
            with open(stop_path, "w", encoding="utf-8") as fs:
                fs.write(f"停止日期: {args.date}\n")
                fs.write(f"触发: 连续 {args.stop_days} 个交易日 trusted_pct < {args.stop_ratio*100:.1f}%（仅 pool_status=ok 的日志行）\n")
                fs.write(f"谁能解除: 只有主控天时（我）能解除；解除需新裁决。\n")
                fs.write(f"自动恢复: 无。脚本不提供自动恢复路径；本文件存在即停跑（exit 0，不取数），直到天时新裁决。\n")
                fs.write(f"归档: {archive}\n")
    print(json.dumps({"date": args.date, "n_pool": len(codes), "n_ok": n_ok, "n_fail": n_fail,
                      "n_divergent": n_div, "n_trusted": n_trusted, "trusted_pct": trusted_pct,
                      "pool_status": pool_status, "stop_triggered": stop_triggered, "elapsed_sec": elapsed, "out": chip_path, "turnover": turn_path,
                      "sha12": hashlib.sha256(open(chip_path,'rb').read()).hexdigest()[:12],
                      "turnover_sha12": hashlib.sha256(open(turn_path,'rb').read()).hexdigest()[:12]}, ensure_ascii=False))

if __name__ == "__main__":
    main()
