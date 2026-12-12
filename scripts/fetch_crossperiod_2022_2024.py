#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""补 2022-2024 跨周期回测数据：daily + adj_factor + daily_basic。

背景：方案1跨周期回测需要 2022(熊)/2023(震荡)/2024 三类数据。
实测缺口（按 trade_date 去重）：
  - daily/adj_factor: 2016-2021 完整(每年243-244天), 2022/2023 全缺, 2024 仅22天, 2025 完整
  - daily_basic: 仅 2025 有(243天)
  → 本脚本补 daily/adj_factor 2022-01-01~2024-12-31, daily_basic 同区间。

关键教训（2025-12 尾部污染坑）：旧 fetch_full_market.py 只判 len(df)>0，
残缺的1行数据也被当成功。本脚本强制 MIN_ROWS 行数下限校验，且低于阈值时
用 __cache_ttl=0 绕过缓存重拉，校验通过才落盘。

用法：
  python3 fetch_crossperiod_2022_2024.py --api daily
  python3 fetch_crossperiod_2022_2024.py --api adj
  python3 fetch_crossperiod_2022_2024.py --api basic
  python3 fetch_crossperiod_2022_2024.py --api all
"""
import os
import sys
import json
import time
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tushare_client import get_client

CACHE_DIR = "/vol2/YDL/.openclaw/workspace/cache_temp/tushare_replay"
MIN_ROWS = 1000          # 全市场单日行数下限，防残缺尾部污染
START = "20220101"
END = "20241231"


def get_trade_dates(cli, start, end):
    df = cli.trade_cal(exchange="SSE", start_date=start, end_date=end)
    if df is None or not len(df):
        return []
    if "is_open" in df.columns:
        df = df[df["is_open"] == 1]
    return sorted(df["cal_date"].astype(str).tolist())


def cached_ok(fp):
    """已有缓存且行数达标 → 跳过。"""
    if not os.path.exists(fp):
        return False
    try:
        rows = json.load(open(fp))
        return isinstance(rows, list) and len(rows) >= MIN_ROWS
    except Exception:
        return False


def fetch_one(cli, api, d, fp):
    """拉单日数据，行数校验通过才落盘。返回 True/False。"""
    for attempt in range(5):
        try:
            # 首次尝试走缓存(命中则快)，不足则用 __cache_ttl=0 强制重拉
            if api == "daily_basic":
                # TushareClient 无 daily_basic 方法，须走 _request（与 fetch_daily_basic_2025.py 一致）；
                # 它不经 @cache 装饰器，__cache_ttl 会被当普通参数发给服务端，故不能传。
                r = cli._request("daily_basic", {"trade_date": d})
                if not (isinstance(r, dict) and r.get("code") == 0):
                    print(f"    daily_basic {d} 请求失败 code={r.get('code') if isinstance(r, dict) else '?'}, 重试 {attempt+1}/5", flush=True)
                    time.sleep(1.2)
                    continue
                df = cli._to_df(r)
            else:
                fn = getattr(cli, api)
                kw = {"trade_date": d}
                if attempt >= 1:
                    kw["__cache_ttl"] = 0
                df = fn(**kw)
            n = len(df) if df is not None else 0
            if n >= MIN_ROWS:
                recs = df.to_dict("records")
                tmp = fp + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(recs, f, ensure_ascii=False, default=str)
                os.replace(tmp, fp)
                return True, n
            else:
                print(f"    {api} {d} 仅 {n} 行，重试 {attempt+1}/5", flush=True)
        except Exception as e:
            print(f"    {api} {d} 异常 {str(e)[:60]}", flush=True)
        time.sleep(1.2)
    return False, 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", choices=["daily", "adj_factor", "daily_basic", "all"], default="all")
    ap.add_argument("--start", default=START)
    ap.add_argument("--end", default=END)
    args = ap.parse_args()

    cli = get_client()
    dates = get_trade_dates(cli, args.start, args.end)
    if not dates:
        print("❌ 取不到交易日历")
        return 1
    print(f"目标 {len(dates)} 个交易日：{dates[0]} → {dates[-1]}", flush=True)

    apis = ["daily", "adj_factor", "daily_basic"] if args.api == "all" else [args.api]
    stats = {a: {"ok": 0, "fail": 0, "skip": 0} for a in apis}
    t0 = time.time()

    # 外层按交易日循环，内层按 api 循环（一次日历查询，三类数据一起拉）
    consec_fail = 0
    for i, d in enumerate(dates, 1):
        if consec_fail >= 10:
            print(f"⏸️ 连续失败 {consec_fail} 天，休眠 600s 退避", flush=True)
            time.sleep(600)
            consec_fail = 0
        day_fail = False
        for api in apis:
            prefix = "daily_basic" if api == "daily_basic" else api
            fp = os.path.join(CACHE_DIR, f"{prefix}_{d}.json")
            if cached_ok(fp):
                stats[api]["skip"] += 1
                continue
            ok, n = fetch_one(cli, api, d, fp)
            if ok:
                stats[api]["ok"] += 1
            else:
                stats[api]["fail"] += 1
                print(f"  ❌ {api} {d} 最终失败", flush=True)
                day_fail = True
        consec_fail = consec_fail + 1 if day_fail else 0

        if i % 20 == 0 or i == len(dates):
            el = time.time() - t0
            eta = (len(dates) - i) * el / i
            detail = " | ".join(f"{a} ok={stats[a]['ok']} fail={stats[a]['fail']} skip={stats[a]['skip']}" for a in apis)
            print(f"[{i}/{len(dates)}] {detail} | {el/60:.1f}min, ETA {eta/60:.1f}min", flush=True)

    print(f"\n✅ 完成（{(time.time()-t0)/60:.1f}min）：", flush=True)
    for a in apis:
        print(f"  {a}: ok={stats[a]['ok']} fail={stats[a]['fail']} skip={stats[a]['skip']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
