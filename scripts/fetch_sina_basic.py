#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fetch_sina_basic.py —— 拉新浪全A快照（流通市值/换手率/价格），用于生成 daily_basic 实时缓存"""
import json, time, urllib.request, sys

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/120 Safari/537.36",
      "Referer": "https://finance.sina.com.cn"}
URL = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
       "Market_Center.getHQNodeData?page={p}&num=100&sort=symbol&asc=1&node=hs_a")

def get(u, tries=3):
    for i in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=20).read().decode("utf-8", "ignore")
        except Exception:
            time.sleep(0.5 * (i + 1))
    return None

out, page = [], 1
while page <= 90:
    txt = get(URL.format(p=page))
    if not txt or txt.strip() in ("[]", "null"):
        break
    try:
        rows = json.loads(txt)
    except Exception:
        break
    if not rows:
        break
    out += rows
    page += 1

res = {}
for r in out:
    sym = r.get("symbol", "")
    if sym[:2] not in ("sh", "sz"):
        continue
    code = r["code"]
    if not code.startswith(("60", "00", "30")):
        continue
    try:
        nmc = float(r.get("nmc") or 0)      # 流通市值 万元
        mkt = float(r.get("mktcap") or 0)   # 总市值 万元
        price = float(r.get("trade") or 0)
        tr = float(r.get("turnoverratio") or 0)
    except Exception:
        continue
    if price <= 0:
        continue
    res[code] = {"name": r.get("name"), "nmc": nmc, "mktcap": mkt, "price": price,
                 "turnover_rate": tr, "float_shares": nmc * 1e4 / price}
json.dump(res, open(sys.argv[1] if len(sys.argv) > 1 else "sina_basic.json", "w"), ensure_ascii=False)
print("got", len(res), "pages", page - 1)
