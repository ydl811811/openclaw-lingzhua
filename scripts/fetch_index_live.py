#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fetch_index_live.py —— 拉沪深300/上证指数日线，转 index_daily_*.json（引擎 G.load_index 用）
口径：腾讯 fqkline day（指数无复权概念），字段对齐 index_daily
"""
import json, sys, time, urllib.request

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
URL = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={sym},day,,,320"

def get(sym, tries=3):
    for i in range(tries):
        try:
            t = urllib.request.urlopen(urllib.request.Request(URL.format(sym=sym), headers=UA), timeout=20).read().decode()
            return json.loads(t)
        except Exception:
            time.sleep(0.6 * (i + 1))
    return None

out = []
for sym, code in (("sh000300", "000300.SH"), ("sh000001", "000001.SH")):
    j = get(sym)
    d = j["data"][sym]
    rows = d.get("day") or d.get("qfqday") or []
    recs = [{"ts_code": code, "trade_date": r[0].replace("-", ""),
             "open": float(r[1]), "close": float(r[2]), "high": float(r[3]),
             "low": float(r[4]), "vol": float(r[5]) if len(r) > 5 else 0.0} for r in rows]
    recs.sort(key=lambda x: x["trade_date"])
    out.append((code, recs))
    print(code, len(recs), recs[0]["trade_date"], "→", recs[-1]["trade_date"], "close", recs[-1]["close"])

json.dump({c: r for c, r in out}, open(sys.argv[1] if len(sys.argv) > 1 else "index_live.json", "w"))
