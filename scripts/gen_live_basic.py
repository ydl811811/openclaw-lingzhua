#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gen_live_basic.py —— 用新浪快照的流通股本 + 实时日线，生成引擎需要的
daily_basic_YYYYMMDD.json（circ_mv/turnover_rate）与 stock_basic_live.json
口径登记 E-LIVE-BASIC-01：
  - float_shares 取 2026-12-16 新浪 nmc/price，窗口内视为不变（误差来自增发/解禁）
  - circ_mv(万元) = float_shares × close / 1e4
  - turnover_rate(%) = vol(手)×100 / float_shares × 100
  - volume_ratio 置 0，引擎自动用 market 现算（engine L385）
  - list_date = 该股在窗口内首根K线日期（≥120 天门槛仅用于剔新股，近似可接受）
"""
import csv, json, os, glob
from collections import defaultdict
from datetime import datetime

WS = "/vol2/YDL/.openclaw/workspace"
CACHE = f"{WS}/cache_live"
SINA = f"{WS}/a_stock_plan/live/live_data/sina_basic.json"
CSV = f"{WS}/a_stock_plan/live/live_data/kline_live.csv"

sina = json.load(open(SINA))
bydate = defaultdict(dict)
first_bar = {}
rows = 0
with open(CSV, encoding="utf-8") as fh:
    for r in csv.DictReader(fh):
        code = r["symbol"]
        b = sina.get(code)
        if not b or b["float_shares"] <= 0:
            continue
        d = r["trade_date"].replace("-", "")
        if code not in first_bar or d < first_bar[code]:
            first_bar[code] = d
        close = float(r["close"]); vol = float(r["volume"])   # vol 手
        fs = b["float_shares"]
        bydate[d][code] = {
            "ts_code": code + (".SH" if code.startswith("6") else ".SZ"),
            "trade_date": d,
            "close": close,
            "turnover_rate": round(vol * 100.0 / fs * 100.0, 6),
            "volume_ratio": 0.0,
            "circ_mv": round(fs * close / 1e4, 3),
            "total_mv": round(b["mktcap"] / b["price"] * close / 1e4 if b["price"] > 0 else 0, 3),
            "pe": 0.0, "pb": 0.0,
        }
        rows += 1

for f in glob.glob(os.path.join(CACHE, "daily_basic_*.json")):
    os.remove(f)
for d, m in bydate.items():
    with open(os.path.join(CACHE, f"daily_basic_{d}.json"), "w", encoding="utf-8") as fo:
        json.dump(list(m.values()), fo, ensure_ascii=False, separators=(",", ":"))

sb = {}
for code, b in sina.items():
    sb[code] = {"name": b["name"], "industry": "", "list_date": first_bar.get(code, "20251201"),
                "is_kcb": code.startswith("688")}
json.dump(sb, open(os.path.join(CACHE, "stock_basic_live.json"), "w"), ensure_ascii=False)

days = sorted(bydate)
print("basic rows", rows, "days", len(days), days[0], "→", days[-1],
      "last_day_codes", len(bydate[days[-1]]), "stock_basic", len(sb))
