#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
T2 / G10 — ETF 折溢价序列（尽力而为）
================================
生成：2026-12-02｜灵爪

口径要点（易错，务必保留）：
  1. 折溢价的分母是**单位净值(unit_nav)**，分子必须是**当日真实成交价（不复权）**。
     fqt=2 后复权价不是成交价，绝不能拿来算折溢价 → 本脚本独立按 fqt=0 拉原始 OHLC。
  2. 净值与价格按**同一自然日期**对齐（净值 FSRQ = 估值日 = 价格 trade_date）。
  3. 净值实际对外披露时间不可从本源审计 → 输出列 pit_flag=NOT_PIT，
     标注为研究数据，禁用于正式回测（派单要求）。

输出：/home/yu/.hermes/stock-portfolio/backtest_data/etf/etf_premium_daily.csv
字段：symbol,trade_date,close,unit_nav,nav_date,premium_pct,source,pit_flag
"""
import csv
import json
import os
import socket
import sqlite3
import sys
import time
import urllib.request

_o = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: [x for x in _o(*a, **k) if x[0] == socket.AF_INET]
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
REF = {"Referer": "http://fundf10.eastmoney.com/", "User-Agent": UA["User-Agent"]}
OUT = "/home/yu/.hermes/stock-portfolio/backtest_data/etf/etf_premium_daily.csv"
TARGETS = [("512690", 1, "酒ETF鹏华"), ("510300", 1, "沪深300ETF华泰柏瑞"),
           ("159915", 0, "创业板ETF易方达")]


def http(url, headers=UA, tries=5):
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception as e:
            last = e
            time.sleep(1.0 * (i + 1))
    raise last


def raw_kline(code, mk):
    """不复权日线：fqt=0"""
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=%d.%s"
           "&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
           "&klt=101&fqt=0&beg=0&end=20500101" % (mk, code))
    j = json.loads(http(url))
    d = j.get("data") or {}
    out = {}
    for line in (d.get("klines") or []):
        p = line.split(",")
        out[p[0]] = float(p[2])  # close
    return out


def nav_history(code):
    """东财 f10 基金历史净值，全部分页"""
    navs = {}
    page = 1
    total = None
    while True:
        url = ("https://api.fund.eastmoney.com/f10/lsjz?fundCode=%s"
               "&pageIndex=%d&pageSize=20" % (code, page))
        j = json.loads(http(url, REF))
        data = j.get("Data") or {}
        lst = data.get("LSJZList") or []
        if total is None:
            total = data.get("TotalCount")
        if not lst:
            break
        for it in lst:
            d = it.get("FSRQ")
            v = it.get("DWJZ")
            if d and v:
                try:
                    navs[d] = float(v)
                except (TypeError, ValueError):
                    pass
        # 东财该接口无论 pageSize 给多大，每页最多返回 20 条 → 按条数翻页，不按 pageSize 判停
        if len(lst) < 20:
            break
        page += 1
        time.sleep(0.25)
        if page > 200:
            break
    return navs, total


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    rows = []
    stats = []
    for code, mk, name in TARGETS:
        try:
            px = raw_kline(code, mk)
        except Exception as e:
            print("kline fail %s: %s" % (code, e), flush=True)
            continue
        try:
            navs, total = nav_history(code)
        except Exception as e:
            print("nav fail %s: %s" % (code, e), flush=True)
            continue
        common = sorted(set(px) & set(navs))
        for d in common:
            rows.append({
                "symbol": code, "trade_date": d, "close": px[d], "unit_nav": navs[d],
                "nav_date": d, "premium_pct": round((px[d] / navs[d] - 1) * 100, 6),
                "source": "eastmoney_f10_lsjz+push2his_fqt0", "pit_flag": "NOT_PIT"})
        stats.append({"symbol": code, "name": name, "price_days": len(px),
                      "nav_days": len(navs), "api_total": total, "aligned": len(common),
                      "date_min": common[0] if common else None,
                      "date_max": common[-1] if common else None})
        print("%s px=%d nav=%d aligned=%d %s~%s"
              % (code, len(px), len(navs), len(common),
                 common[0] if common else "-", common[-1] if common else "-"), flush=True)

    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["symbol", "trade_date", "close", "unit_nav",
                                          "nav_date", "premium_pct", "source", "pit_flag"])
        w.writeheader()
        for r in sorted(rows, key=lambda x: (x["symbol"], x["trade_date"])):
            w.writerow(r)
    json.dump(stats, open("/tmp/g10_premium_stats.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("rows=%d -> %s" % (len(rows), OUT))


if __name__ == "__main__":
    main()
