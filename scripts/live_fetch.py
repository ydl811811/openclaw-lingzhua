#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""live_fetch.py —— 实时通道日线抓取（本机跑，本机有网）
数据源：腾讯 web.ifzq.gtimg.cn 前复权日线（qfq），320 根/只
输出：CSV，schema 对齐 kline.parquet（12 列）
口径偏离登记 E-LIVE-AMOUNT-01：amount = volume(手)*100*avg(OHLC) 近似（实测误差 <1%）
用法：python live_fetch.py [--codes N] [--out F]
"""
import argparse, json, sys, time, threading
import urllib.request
import concurrent.futures as cf

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/120 Safari/537.36"}
SINA_LIST = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
             "Market_Center.getHQNodeData?page={p}&num=100&sort=symbol&asc=1&node=hs_a")
TENCENT = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,320,qfq"

def get(url, timeout=20, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")
        except Exception:
            if i == tries - 1:
                return None
            time.sleep(0.6 * (i + 1))
    return None

def fetch_codes():
    out, page = [], 1
    while True:
        txt = get(SINA_LIST.format(p=page))
        if not txt or txt.strip() in ("[]", "null"):
            break
        try:
            rows = json.loads(txt)
        except Exception:
            break
        if not rows:
            break
        for r in rows:
            sym, name = r.get("symbol", ""), r.get("name", "")
            if sym[:2] in ("sh", "sz") and not name.startswith(("ST", "*ST")):
                code = r["code"]
                if code.startswith(("60", "00", "30")):   # 主板+创业板；不含 688/北交所
                    out.append((sym, code, name))
        page += 1
        if page > 90:
            break
    return out

def fetch_one(item):
    sym, code, name = item
    txt = get(TENCENT.format(sym=sym))
    if not txt:
        return code, []
    try:
        d = json.loads(txt)["data"][sym]
        k = d.get("qfqday") or d.get("day") or []
    except Exception:
        return code, []
    return code, k

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="D:/Xinyuan-Portable-0.23.0/Xinyuan/data/cache/scratch/live_data/kline_live.csv")
    ap.add_argument("--workers", type=int, default=16)
    a = ap.parse_args()

    codes = fetch_codes()
    print("codes", len(codes), flush=True)
    if a.limit:
        codes = codes[:a.limit]
    json.dump([{"sym": s, "code": c, "name": n} for s, c, n in codes],
              open(a.out.rsplit("/", 1)[0] + "/codes_full.json", "w"), ensure_ascii=False)

    t0, done, ok, fail = time.time(), [0], [0], []
    lock = threading.Lock()
    f = open(a.out, "w", encoding="utf-8")
    f.write("symbol,trade_date,open,close,high,low,volume,amount,amplitude,pct_chg,change,turnover\n")
    f.flush()

    def work(it):
        code, k = fetch_one(it)
        rows = []
        if len(k) >= 2:
            prev = None
            for r in k:
                try:
                    dt, o, c, h, lw, v = r[0], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])
                except Exception:
                    continue
                if prev is None or prev <= 0:
                    prev_c, chg, pct, amp = c, 0.0, 0.0, 0.0
                else:
                    prev_c = prev
                    chg = c - prev_c
                    pct = (c / prev_c - 1) * 100 if prev_c else 0.0
                    amp = (h - lw) / prev_c * 100 if prev_c else 0.0
                amt = v * 100 * ((o + h + lw + c) / 4)
                rows.append(f"{code},{dt},{o:.2f},{c:.2f},{h:.2f},{lw:.2f},{v:.0f},{amt:.2f},{amp:.2f},{pct:.2f},{chg:.2f},0")
                prev = c
        with lock:
            done[0] += 1
            if rows:
                ok[0] += 1
                f.write("\n".join(rows) + "\n")
            else:
                fail.append(code)
            if done[0] % 300 == 0:
                f.flush()
                print(f"  {done[0]}/{len(codes)} ok={ok[0]} t={time.time()-t0:.0f}s", flush=True)

    with cf.ThreadPoolExecutor(max_workers=a.workers) as ex:
        list(ex.map(work, codes))
    f.close()
    print("DONE rows_ok", ok[0], "fail", len(fail), "secs", round(time.time() - t0, 1), flush=True)
    if fail:
        print("FAIL_CODES", ",".join(fail[:40]), flush=True)

if __name__ == "__main__":
    main()
