#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为 2025 回测预拉取 daily_basic（估值/换手/市值），逐交易日缓存到 tushare_replay。

daily_basic 没有走 tushare_client 的 @cache 装饰器（漏斗脚本是直接 _request 拉的），
所以这里显式落盘成 daily_basic_YYYYMMDD.json，供回测的漏斗评分层读取。

口径：与 sim_candidate_pool.py 完全一致（cli._request('daily_basic', {trade_date}) + _to_df）。
"""
import os
import sys
import json
import time
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tushare_client import get_client

CACHE_DIR = "/vol2/YDL/.openclaw/workspace/cache_temp/tushare_replay"


def get_trade_dates(cli, start, end):
    df = cli.trade_cal(exchange="SSE", start_date=start, end_date=end)
    if df is None or not len(df):
        return []
    if "is_open" in df.columns:
        df = df[df["is_open"] == 1]
    return sorted(df["cal_date"].astype(str).tolist())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="20250101")
    ap.add_argument("--end", default="20251231")
    args = ap.parse_args()

    cli = get_client()
    dates = get_trade_dates(cli, args.start, args.end)
    print(f"目标 {len(dates)} 个交易日 daily_basic：{dates[0]} → {dates[-1]}", flush=True)

    ok = fail = skip = 0
    t0 = time.time()
    for i, d in enumerate(dates, 1):
        fp = os.path.join(CACHE_DIR, f"daily_basic_{d}.json")
        if os.path.exists(fp):
            try:
                if json.load(open(fp)):
                    skip += 1
                    continue
            except Exception:
                pass
        got = False
        for attempt in range(3):
            try:
                r = cli._request("daily_basic", {"trade_date": d})
                if isinstance(r, dict) and r.get("code") == 0:
                    df = cli._to_df(r)
                    if df is not None and len(df):
                        recs = df.to_dict("records")
                        tmp = fp + ".tmp"
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(recs, f, ensure_ascii=False, default=str)
                        os.replace(tmp, fp)
                        ok += 1
                        got = True
                        break
            except Exception:
                pass
            time.sleep(0.8)
        if not got:
            fail += 1
            print(f"  ⚠️ {d} daily_basic 取不到", flush=True)
        if i % 20 == 0 or i == len(dates):
            el = time.time() - t0
            print(f"[{i}/{len(dates)}] ok={ok} fail={fail} skip={skip} "
                  f"| {el/60:.1f}min, ETA {(len(dates)-i)*el/i/60:.1f}min", flush=True)
    print(f"✅ daily_basic 完成：ok={ok} fail={fail} skip={skip} | {(time.time()-t0)/60:.1f}min", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
