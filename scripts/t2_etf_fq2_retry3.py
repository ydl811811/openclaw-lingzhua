#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
T2 / G2 — 第三轮补拉（源站 RemoteDisconnected 重试）
只针对 fetch_status 中 status != 'ok' 的标的，单线程 + 退避，避免再次触发限流。
"""
import json
import os
import socket
import sqlite3
import time
import urllib.request

_o = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: [x for x in _o(*a, **k) if x[0] == socket.AF_INET]
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
DB = "/home/yu/.hermes/stock-portfolio/backtest_data/etf_10y_fq2.db"


def http(url, tries=6):
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=35) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception as e:
            last = e
            time.sleep(2.0 * (i + 1))
    raise last


def main():
    conn = sqlite3.connect(DB)
    bad = [r[0] for r in conn.execute(
        "select symbol from fetch_status where status != 'ok'")]
    mk = {s: m for s, m in conn.execute("select symbol, market from etf_meta")}
    print("待补拉 %d 只: %s" % (len(bad), bad), flush=True)
    fixed = []
    for i, code in enumerate(bad, 1):
        url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=%d.%s"
               "&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
               "&klt=101&fqt=2&beg=0&end=20500101" % (mk.get(code, 1), code))
        try:
            j = json.loads(http(url))
            d = j.get("data") or {}
            rs = []
            for line in (d.get("klines") or []):
                p = line.split(",")
                rs.append((code, p[0], float(p[1]), float(p[2]), float(p[3]),
                           float(p[4]), float(p[5]), float(p[6]), float(p[8]), float(p[9])))
            if rs:
                conn.executemany("INSERT OR REPLACE INTO etf_kline VALUES (?,?,?,?,?,?,?,?,?,?)", rs)
                conn.execute("UPDATE fetch_status SET rows=?, status='ok', ts=?, source=? "
                             "WHERE symbol=?",
                             (len(rs), time.time(), "eastmoney_push2his_fqt2_retry3", code))
                fixed.append((code, len(rs)))
                print("  ok %s rows=%d" % (code, len(rs)), flush=True)
        except Exception as e:
            print("  FAIL %s %s" % (code, type(e).__name__), flush=True)
        conn.commit()
        time.sleep(3.0)
    left = conn.execute("select count(*) from fetch_status where status != 'ok'").fetchone()[0]
    print("补拉成功 %d 只，仍失败 %d 只" % (len(fixed), left), flush=True)
    json.dump({"fixed": fixed, "left": left},
              open("/tmp/g2_retry3_summary.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    conn.close()


if __name__ == "__main__":
    main()
