#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gen_live_adj.py —— 为 cache_live 生成恒等复权因子（adj_factor=1.0）
原因：实时价已是前复权(qfq)序列，引擎再乘因子必须为 1，否则双重复权。
格式：date-named adj_factor_YYYYMMDD.json（load_adj 优先、不受 hash 排除规则影响）
"""
import json, os, glob

CACHE = "/vol2/YDL/.openclaw/workspace/cache_live"
FROM = "20260801"
n = 0
for f in glob.glob(os.path.join(CACHE, "adj_factor_*.json")):
    os.remove(f)
for fp in sorted(glob.glob(os.path.join(CACHE, "daily_*.json"))):
    d = os.path.basename(fp)[6:14]
    if not d.isdigit() or d < FROM:   # 防 daily_basic_*.json 混入（ASCII 下 "b">"2"）
        continue
    rows = json.load(open(fp))
    out = [{"ts_code": r["ts_code"], "trade_date": d, "adj_factor": 1.0} for r in rows]
    json.dump(out, open(os.path.join(CACHE, f"adj_factor_{d}.json"), "w"),
              ensure_ascii=False, separators=(",", ":"))
    n += 1
print("adj files", n)
