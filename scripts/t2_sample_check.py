#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T2 / G2 抽样比对：etf_10y_fq2.db vs 东财源站 fqt=2"""
import json, sqlite3, sys, time, urllib.request, socket
_o = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: [x for x in _o(*a, **k) if x[0] == socket.AF_INET]
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
URL = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=%d.%s"
       "&fields1=f1,f2,f3&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
       "&klt=101&fqt=2&beg=0&end=20500101")

def fetch(code, mk, tries=8):
    last = None
    for i in range(tries):
        try:
            raw = urllib.request.urlopen(
                urllib.request.Request(URL % (mk, code), headers=UA), timeout=30).read().decode()
            j = json.loads(raw)
            kl = (j.get("data") or {}).get("klines") or []
            if kl:
                return {l.split(",")[0]: l.split(",") for l in kl}
            last = "empty"
        except Exception as e:
            last = "%s:%s" % (type(e).__name__, str(e)[:50])
        time.sleep(3 + 4 * i)
    raise RuntimeError("fetch fail %s: %s" % (code, last))

def main(db, out):
    conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
    res = {}
    for code, mk in [("512690", 1), ("510300", 1), ("159915", 0)]:
        ds = sorted(r[0] for r in conn.execute(
            "select distinct trade_date from etf_kline where symbol=? order by trade_date desc limit 5", (code,)))
        src = fetch(code, mk)
        rows = []
        for d in ds:
            r = conn.execute("select open,close,high,low,volume,amount from etf_kline where symbol=? and trade_date=?",
                             (code, d)).fetchone()
            s = src.get(d)
            ok = bool(s) and abs(float(s[1]) - r[0]) < 1e-6 and abs(float(s[2]) - r[1]) < 1e-6 \
                 and abs(float(s[3]) - r[2]) < 1e-6 and abs(float(s[4]) - r[3]) < 1e-6
            rows.append({"date": d, "db": [r[0], r[1], r[2], r[3]], "src": s[1:5] if s else None, "match": ok})
        res[code] = {"dates": ds, "rows": rows, "all_match": all(x["match"] for x in rows)}
        print(code, "all_match=", res[code]["all_match"], flush=True)
    json.dump(res, open(out, "w"), ensure_ascii=False, indent=1)

if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
