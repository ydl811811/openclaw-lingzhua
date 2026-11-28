#!/usr/bin/env python3
"""拉取全市场日线 + 复权因子，落入 tushare_client 的本地缓存。

用途：Gate 0 回测 + 「固定1万 vs 组合风险6%」交叉验证。
数据源：咸鱼 tushare 镜像（逐交易日单日拉，实测 ~2s/天，含全市场 3500-5600 行/天）。

为什么逐日拉：实测 `daily` 带 ts_code + 日期区间会被截断到最近 300 行；
按交易日单日拉是完整的（20190104 → 3579 行）。

用法：
  python3 fetch_full_market.py --start 20170101 --end 20261127
  python3 fetch_full_market.py --start 20170101 --end 20261127 --with-adj
"""
import os
import sys
import time
import argparse
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tushare_client import get_client


def get_trade_dates(cli, start, end):
    df = cli.trade_cal(exchange="SSE", start_date=start, end_date=end)
    if df is None or not len(df):
        return []
    if "is_open" in df.columns:
        df = df[df["is_open"] == 1]
    return sorted(df["cal_date"].astype(str).tolist())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20170101")
    ap.add_argument("--end", default=datetime.now().strftime("%Y%m%d"))
    ap.add_argument("--with-adj", action="store_true", help="同时拉复权因子")
    ap.add_argument("--sleep", type=float, default=0.0)
    args = ap.parse_args()

    cli = get_client()
    dates = get_trade_dates(cli, args.start, args.end)
    if not dates:
        print("❌ 取不到交易日历")
        return 1
    print(f"目标 {len(dates)} 个交易日：{dates[0]} → {dates[-1]}")

    ok_d = fail_d = 0
    ok_a = fail_a = 0
    t0 = time.time()
    consec_fail = 0
    for i, d in enumerate(dates, 1):
        # 限流熔断：连续失败 10 天 → 退避 10 分钟再试（避免把 IP 永久打黑）
        if consec_fail >= 10:
            print(f"⏸️ 连续失败 {consec_fail} 天，判定为限流，休眠 600s 后重试", flush=True)
            time.sleep(600)
            consec_fail = 0
        # daily
        got = False
        for attempt in range(3):
            try:
                df = cli.daily(trade_date=d)
                if df is not None and len(df):
                    ok_d += 1
                    got = True
                    break
            except Exception:
                pass
            time.sleep(1.0)
        if not got:
            fail_d += 1
            consec_fail += 1
            print(f"  ⚠️ {d} daily 取不到（3 次重试，连续失败 {consec_fail}）")
        else:
            consec_fail = 0

        if args.with_adj:
            gota = False
            for attempt in range(3):
                try:
                    af = cli.adj_factor(trade_date=d)
                    if af is not None and len(af):
                        ok_a += 1
                        gota = True
                        break
                except Exception:
                    pass
                time.sleep(1.0)
            if not gota:
                fail_a += 1

        if i % 20 == 0 or i == len(dates):
            el = time.time() - t0
            rate = el / i
            eta = (len(dates) - i) * rate
            print(f"[{i}/{len(dates)}] {d} daily_ok={ok_d} fail={fail_d}"
                  + (f" adj_ok={ok_a} fail={fail_a}" if args.with_adj else "")
                  + f" | {el/60:.1f}min 已用，ETA {eta/60:.1f}min", flush=True)
        if args.sleep:
            time.sleep(args.sleep)

    print(f"\n✅ 完成：daily 成功 {ok_d} / 失败 {fail_d}"
          + (f"；adj_factor 成功 {ok_a} / 失败 {fail_a}" if args.with_adj else "")
          + f"；耗时 {(time.time()-t0)/60:.1f} min")
    return 0


if __name__ == "__main__":
    sys.exit(main())
