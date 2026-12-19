#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""conv_live_cache.py —— 把 kline_live.csv 转成引擎可读的 daily_YYYYMMDD.json 回放缓存
输出目录：/vol2/YDL/.openclaw/workspace/cache_live
口径：
  - 价格=腾讯前复权(qfq)，不生成 adj_factor（apply_adjust 无因子即恒等）
  - vol 保持“手”；amount 转“千元”（与原缓存一致）
  - 只写 daily_YYYYMMDD.json（date-named，可被 LOAD_DATE_FROM/TO 快筛）
"""
import csv, json, os, sys, glob
from collections import defaultdict
from datetime import datetime

SRC = "/vol2/YDL/.openclaw/workspace/a_stock_plan/live/live_data/kline_live.csv"
DST = "/vol2/YDL/.openclaw/workspace/cache_live"

os.makedirs(DST, exist_ok=True)
for f in glob.glob(os.path.join(DST, "daily_*.json")):
    os.remove(f)

byday = defaultdict(list)
n = 0
with open(SRC, encoding="utf-8") as fh:
    for r in csv.DictReader(fh):
        d = r["trade_date"].replace("-", "")
        code = r["symbol"]
        suf = ".SH" if code.startswith(("6", "9")) else ".SZ"
        try:
            close = float(r["close"]); chg = float(r["change"])
            rec = {
                "ts_code": code + suf, "trade_date": d,
                "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
                "close": close, "pre_close": round(close - chg, 4),
                "change": round(chg, 4), "pct_chg": round(float(r["pct_chg"]), 4),
                "vol": round(float(r["volume"]), 2),
                "amount": round(float(r["amount"]) / 1000.0, 3),
            }
        except Exception:
            continue
        byday[d].append(rec); n += 1

for d, rows in byday.items():
    with open(os.path.join(DST, f"daily_{d}.json"), "w", encoding="utf-8") as fo:
        json.dump(rows, fo, ensure_ascii=False, separators=(",", ":"))

days = sorted(byday)
print("rows", n, "days", len(days), "range", days[0], "→", days[-1])
print("last_day_codes", len(byday[days[-1]]))
