#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gen_live_index.py —— index_live.json → cache_live/index_daily_YYYYMMDD.json"""
import json, os, glob
from collections import defaultdict

CACHE = "/vol2/YDL/.openclaw/workspace/cache_live"
SRC = "/vol2/YDL/.openclaw/workspace/a_stock_plan/live/live_data/index_live.json"

data = json.load(open(SRC))
byd = defaultdict(list)
for code, rows in data.items():
    for r in rows:
        byd[r["trade_date"]].append(r)
for f in glob.glob(os.path.join(CACHE, "index_daily_*.json")):
    os.remove(f)
for d, rows in byd.items():
    json.dump(rows, open(os.path.join(CACHE, f"index_daily_{d}.json"), "w"),
              ensure_ascii=False, separators=(",", ":"))
days = sorted(byd)
print("index days", len(days), days[0], "→", days[-1], "last", byd[days[-1]])
