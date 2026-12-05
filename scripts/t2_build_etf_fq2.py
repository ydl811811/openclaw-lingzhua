#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
T2 / G2 — ETF 库 fqt=2 重建
================================
生成：2026-12-02｜灵爪｜主控：龙爪（派单 t2_dispatch_lingzhua.md）

目标：
  把旧的 etf_10y.db（fqt=1 前复权）重建为 etf_10y_fq2.db（fqt=2 后复权），
  并补齐旧库缺失的标的（含 512690 酒ETF、跨境 513xxx、商品 518xxx、货币 511xxx）。

口径（严禁贴标签冒充）：
  - 源站：东方财富 push2his kline 接口 `fqt=2` 参数，**直接按 fqt=2 逐只重拉**，
    绝不使用 fqt=1 价格改标签。
  - 复权因子来源：东财 fqt=2 即后复权序列（以上市首价为基准累积分红/拆分调整），
    源站直接返回调整后 OHLC，无需本地因子重建 → 复权因子与源站同源，可审计。

范围：
  - 标的清单 = 东财当前全市场 ETF 清单（MK0021~MK0024，1,684 只）
            ∪ 旧库 etf_meta 1,100 只清单（防止退市/清盘标的静默丢失）
  - 每只拉全历史（beg=0 → 源站返回上市至今全部日线）

输出：
  /home/yu/.hermes/stock-portfolio/backtest_data/etf_10y_fq2.db
    etf_kline(symbol, trade_date, open, close, high, low, volume, amount,
              pct_chg, turnover, PRIMARY KEY(symbol, trade_date))
    etf_meta(symbol PRIMARY KEY, market, name)
    fetch_status(symbol PRIMARY KEY, rows, status, ts, source, fqt)
  日志：/tmp/g2_etf_fq2_pull.log

边界：
  - 只做数据落地与结构验收，不跑回测、不生成信号。
  - 2024-12-02 之后的数据只做整文件指纹/结构验收，不用于策略分析。
"""
import json
import os
import socket
import sqlite3
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

# 强制 IPv4（避免 141 上 IPv6 解析不稳定）
_o = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: [x for x in _o(*a, **k) if x[0] == socket.AF_INET]

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
OLD_DB = "/home/yu/.hermes/stock-portfolio/backtest_data/etf_10y.db"
NEW_DB = "/home/yu/.hermes/stock-portfolio/backtest_data/etf_10y_fq2.db"
LIST_JSON = "/tmp/etf_list_full.json"
LOG = "/tmp/g2_etf_fq2_pull.log"
FQT = 2
WORKERS = 8
RATE = 0.02  # 全局限速：每次请求后 sleep


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def http(url, tries=5):
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception as e:
            last = e
            time.sleep(0.8 * (i + 1))
    raise last


def load_universe():
    """东财当前清单 ∪ 旧库清单"""
    cur = []
    if os.path.exists(LIST_JSON):
        for code, mk, name in json.load(open(LIST_JSON, encoding="utf-8")):
            cur.append((code, int(mk), name))
    log("东财当前清单 %d 只" % len(cur))

    old = []
    if os.path.exists(OLD_DB):
        c = sqlite3.connect("file:%s?mode=ro" % OLD_DB, uri=True)
        old = [(s, m, n) for s, m, n in c.execute("select symbol, market, name from etf_meta")]
        c.close()
    log("旧库清单 %d 只" % len(old))

    merged = {}
    for code, mk, name in cur + old:
        if code not in merged:
            merged[code] = (code, mk, name)
        else:  # 旧库补充名称，保留东财 market
            _, mk2, nm2 = merged[code]
            merged[code] = (code, mk2, nm2 or name)
    uni = sorted(merged.values())
    cur_codes = {c for c, _, _ in cur}
    old_codes = {c for c, _, _ in old}
    log("并集标的 %d 只（东财新增 %d / 旧库独有 %d）"
        % (len(uni), len(cur_codes - old_codes), len(old_codes - cur_codes)))
    return uni, {c for c, _, _ in cur}, {c for c, _, _ in old}


def kline(code, mk):
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=%d.%s"
           "&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
           "&klt=101&fqt=%d&beg=0&end=20500101" % (mk, code, FQT))
    txt = http(url)
    j = json.loads(txt)
    d = j.get("data") or {}
    kl = d.get("klines") or []
    rows = []
    for line in kl:
        p = line.split(",")
        rows.append((code, p[0], float(p[1]), float(p[2]), float(p[3]), float(p[4]),
                     float(p[5]), float(p[6]), float(p[8]), float(p[9])))
    return code, rows, d.get("name")


def main():
    if os.path.exists(NEW_DB):
        os.rename(NEW_DB, NEW_DB + ".bak_" + time.strftime("%Y%m%d_%H%M%S"))
        log("旧 fq2 库已改名归档")
    uni, cur_set, old_set = load_universe()

    conn = sqlite3.connect(NEW_DB)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS etf_kline(symbol TEXT, trade_date TEXT, open REAL, close REAL,
     high REAL, low REAL, volume REAL, amount REAL, pct_chg REAL, turnover REAL,
     PRIMARY KEY(symbol, trade_date));
    CREATE TABLE IF NOT EXISTS etf_meta(symbol TEXT PRIMARY KEY, market INTEGER, name TEXT);
    CREATE TABLE IF NOT EXISTS fetch_status(symbol TEXT PRIMARY KEY, rows INTEGER,
     status TEXT, ts REAL, source TEXT, fqt INTEGER);
    CREATE INDEX IF NOT EXISTS ix_etf_date ON etf_kline(trade_date);
    """)
    conn.executemany("INSERT OR REPLACE INTO etf_meta VALUES (?,?,?)", uni)
    conn.commit()

    t0 = time.time()
    ok = empty = err = rows = 0
    errs = []
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(kline, c, m): (c, m, n) for c, m, n in uni}
        for i, f in enumerate(as_completed(futs), 1):
            c, m, n = futs[f]
            try:
                code, rs, name = f.result()
                if rs:
                    conn.executemany(
                        "INSERT OR REPLACE INTO etf_kline VALUES (?,?,?,?,?,?,?,?,?,?)", rs)
                    conn.execute("INSERT OR REPLACE INTO fetch_status VALUES (?,?,?,?,?,?)",
                                 (code, len(rs), "ok", time.time(),
                                  "eastmoney_push2his_fqt2", FQT))
                    ok += 1
                    rows += len(rs)
                else:
                    conn.execute("INSERT OR REPLACE INTO fetch_status VALUES (?,?,?,?,?,?)",
                                 (code, 0, "empty", time.time(),
                                  "eastmoney_push2his_fqt2", FQT))
                    empty += 1
                    errs.append((code, n, "empty"))
            except Exception as e:
                conn.execute("INSERT OR REPLACE INTO fetch_status VALUES (?,?,?,?,?,?)",
                             (c, 0, "error", time.time(),
                              "eastmoney_push2his_fqt2:" + type(e).__name__, FQT))
                err += 1
                errs.append((c, n, "%s:%s" % (type(e).__name__, str(e)[:60])))
            if i % 50 == 0:
                conn.commit()
                log("进度 %d/%d  ok=%d empty=%d err=%d rows=%d 用时%.0fs"
                    % (i, len(uni), ok, empty, err, rows, time.time() - t0))
            time.sleep(RATE)
    conn.commit()

    # 复检：失败/空的标的二次重试
    retry = [c for c, _, _ in uni
             if conn.execute("select status from fetch_status where symbol=?", (c,)).fetchone()[0] != "ok"]
    if retry:
        log("二次重试 %d 只" % len(retry))
        code2mk = {c: m for c, m, _ in uni}
        for code in retry:
            try:
                code, rs, name = kline(code, code2mk[code])
                if rs:
                    conn.executemany(
                        "INSERT OR REPLACE INTO etf_kline VALUES (?,?,?,?,?,?,?,?,?,?)", rs)
                    conn.execute("INSERT OR REPLACE INTO fetch_status VALUES (?,?,?,?,?,?)",
                                 (code, len(rs), "ok", time.time(),
                                  "eastmoney_push2his_fqt2_retry", FQT))
            except Exception:
                pass
            time.sleep(0.3)
        conn.commit()

    tot = conn.execute("select count(*) from etf_kline").fetchone()[0]
    syms = conn.execute("select count(distinct symbol) from etf_kline").fetchone()[0]
    bad = conn.execute(
        "select count(*) from etf_kline where close<=0 or open<=0 or high<=0 or low<=0").fetchone()[0]
    dr = conn.execute("select min(trade_date), max(trade_date) from etf_kline").fetchone()
    conn.close()
    log("完成：总行数 %d / 有数据标的 %d / 非正价格 %d / 日期 %s~%s / 用时 %.0fs"
        % (tot, syms, bad, dr[0], dr[1], time.time() - t0))
    json.dump({"universe": len(uni), "rows": tot, "symbols": syms,
               "non_positive": bad, "date_min": dr[0], "date_max": dr[1],
               "issues": errs, "eastmoney_only": sorted(cur_set - old_set),
               "old_only": sorted(old_set - cur_set)},
              open("/tmp/g2_etf_fq2_summary.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
