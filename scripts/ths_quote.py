#!/usr/bin/env python3
"""
同花顺 iFinD (hithink-finance) 数据封装 —— 灵爪专用

部署在龙爪机器 192.168.31.141，本机通过 SSH 调用。
官方同花顺 A 股数据服务，Base URL https://fuyao.aicubes.cn。

用法（SSH 到 141 执行）：
    python3 ths_quote.py snapshot 300613.SZ,600619.SH
    python3 ths_quote.py etf 512690.SH
    python3 ths_quote.py index 000001.SH,399006.SZ
    python3 ths_quote.py history 300613.SZ [天数]
    python3 ths_quote.py batch_history 300613.SZ,600619.SH [天数]
    python3 ths_quote.py limit_up          # 涨停池（带涨停原因）
    python3 ths_quote.py limit_down        # 跌停池
    python3 ths_quote.py limit_break       # 炸板池
    python3 ths_quote.py dragon_tiger      # 龙虎榜
    python3 ths_quote.py sector 300613.SZ  # 个股所属板块
    python3 ths_quote.py constituents 885423.TI  # 板块成分股
    python3 ths_quote.py search 富瀚微
    python3 ths_quote.py indicators 300613.SZ 2025-3   # 财务指标
    python3 ths_quote.py income 300613.SZ limit=4        # 利润表
    python3 ths_quote.py raw /api/xxx k=v k2=v2         # 任意 REST 端点

已知限制（实测 2026-11-23）：
- 资金流向（capital-flow）需同花顺 AI 客户端，code=2004 不可用
- valuation/snapshot、sector-memberships 路由不存在（用 a-share-index/... 代替）
- financials/indicators 需 report 参数且部分报告期返回空
"""
import os
import sys
import json
import time
import urllib.request
import urllib.parse

BASE = "https://fuyao.aicubes.cn"
AUTH_FILE = "/home/yu/.hithink-finance/auth/production/auth.json"
REST_SCRIPT = "/home/yu/.hermes/skills/trading/hithink-finance-usage/scripts/fuyao_rest.py"


def api_key():
    try:
        with open(AUTH_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d["credentials"]["api-key"]["secret"]["api_key"]
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"读取凭据失败: {e}"}, ensure_ascii=False))
        sys.exit(1)


def get(path, params=None, timeout=25):
    """直接打 REST，返回解析后的 data（或整个信封）"""
    key = api_key()
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-api-key": key, "Accept": "application/json"})
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read().decode("utf-8", "replace"))
            code = body.get("code", 0)
            if code == 0:
                return body.get("data", body)
            if code in (4001,):  # 限流 → 退避重试
                last = body
                time.sleep(2 * (attempt + 1))
                continue
            return {"_code": code, "_message": body.get("message"), "_request_id": body.get("request_id")}
        except Exception as e:
            last = {"error": str(e)}
            time.sleep(1.5 * (attempt + 1))
    return last


def code_of(code):
    """600519 -> 600519.SH ; 159299 -> 159299.SZ"""
    code = str(code).strip()
    if "." in code:
        return code.upper()
    if code.startswith(("5", "6", "9")):
        return code + ".SH"
    return code + ".SZ"


def index_code(code):
    """指数代码：000001 是上证(000001.SH)，399xxx 是深市(.SZ)，399006 也是创业板(.SZ)"""
    code = str(code).strip().upper()
    if "." in code:
        return code
    if code.startswith("399"):
        return code + ".SZ"
    if code.startswith(("000", "1A")):
        return code + ".SH"
    return code + ".SH"


def fmt_snapshot(items):
    rows = []
    for it in items or []:
        rows.append({
            "thscode": it.get("thscode"),
            "name": it.get("name") or it.get("ticker"),
            "price": it.get("last_price"),
            "pct": it.get("price_change_ratio_pct"),
            "open": it.get("open_price"),
            "high": it.get("high_price"),
            "low": it.get("low_price"),
            "prev": it.get("prev_price"),
            "volume": it.get("volume"),
            "turnover": it.get("turnover"),
            "turnover_ratio_pct": it.get("turnover_ratio_pct"),
            "amplitude_pct": it.get("price_amplitude_ratio_pct"),
        })
    return rows


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]
    args = sys.argv[2:]

    if cmd == "snapshot":
        codes = ",".join(code_of(a) for a in args[0].split(","))
        d = get("/api/a-share/prices/snapshot", {"thscodes": codes})
        items = d.get("item", []) if isinstance(d, dict) else []
        print(json.dumps({"ok": True, "count": len(items), "items": fmt_snapshot(items)},
                         ensure_ascii=False, indent=1))
    elif cmd == "etf":
        codes = ",".join(code_of(a) for a in args[0].split(","))
        d = get("/api/fund/market/snapshot", {"thscode": codes})
        items = d.get("item", []) if isinstance(d, dict) else []
        print(json.dumps({"ok": True, "count": len(items), "items": fmt_snapshot(items)},
                         ensure_ascii=False, indent=1))
    elif cmd == "index":
        codes = ",".join(index_code(a) for a in args[0].split(","))
        d = get("/api/a-share-index/prices/snapshot", {"thscodes": codes})
        items = d.get("item", []) if isinstance(d, dict) else []
        print(json.dumps({"ok": True, "count": len(items), "items": fmt_snapshot(items)},
                         ensure_ascii=False, indent=1))
    elif cmd == "history":
        code = code_of(args[0])
        days = int(args[1]) if len(args) > 1 else 60
        end = int(time.time() * 1000)
        start = end - days * 86400 * 1000
        d = get("/api/a-share/prices/historical",
                {"thscode": code, "interval": "1d", "start": start, "end": end, "adjust": "forward"})
        items = d.get("item", []) if isinstance(d, dict) else []
        closes = [i["close_price"] for i in items if i.get("close_price")]
        out = {"ok": True, "count": len(items), "items": items}
        if len(closes) >= 20:
            out["ma5"] = round(sum(closes[-5:]) / 5, 3)
            out["ma20"] = round(sum(closes[-20:]) / 20, 3)
            out["high30"] = max(closes[-30:]) if len(closes) >= 30 else max(closes)
            out["low30"] = min(closes[-30:]) if len(closes) >= 30 else min(closes)
            out["dist_ma20_pct"] = round((closes[-1] - out["ma20"]) / out["ma20"] * 100, 2)
        print(json.dumps(out, ensure_ascii=False, indent=1))
    elif cmd == "batch_history":
        codes = ",".join(code_of(a) for a in args[0].split(","))
        days = int(args[1]) if len(args) > 1 else 60
        end = int(time.time() * 1000)
        start = end - days * 86400 * 1000
        d = get("/api/a-share/prices/historical-batch",
                {"thscodes": codes, "interval": "1d", "start": start, "end": end, "adjust": "forward"})
        print(json.dumps(d, ensure_ascii=False, indent=1))
    elif cmd == "limit_up":
        d = get("/api/a-share/special-data/limit-up-pool")
        items = d.get("item", []) if isinstance(d, dict) else []
        rows = [{"code": i.get("thscode"), "name": i.get("name"), "pct": i.get("price_change_ratio_pct"),
                 "seal_money": i.get("seal_money"), "limit_up_time": i.get("limit_up_time"),
                 "reason": i.get("limit_up_reason"), "board": i.get("continue_day_text")} for i in items]
        print(json.dumps({"ok": True, "count": len(rows), "items": rows}, ensure_ascii=False, indent=1))
    elif cmd == "limit_down":
        d = get("/api/a-share/special-data/limit-down-pool")
        print(json.dumps(d, ensure_ascii=False, indent=1))
    elif cmd == "limit_break":
        d = get("/api/a-share/special-data/limit-break-pool")
        print(json.dumps(d, ensure_ascii=False, indent=1))
    elif cmd == "dragon_tiger":
        d = get("/api/a-share/special-data/dragon-tiger-list")
        print(json.dumps(d, ensure_ascii=False, indent=1))
    elif cmd == "sector":
        d = get("/api/a-share-index/constituents/ths-index-list-by-stock", {"thscode": code_of(args[0])})
        items = d.get("item", []) if isinstance(d, dict) else []
        out = []
        for it in items:
            for idx in it.get("index_list", []) or []:
                out.append({"thscode": idx.get("thscode"), "name": idx.get("name"), "type": idx.get("type")})
        print(json.dumps({"ok": True, "items": out}, ensure_ascii=False, indent=1))
    elif cmd == "constituents":
        d = get("/api/a-share-index/constituents/ths-stock-list", {"thscode": args[0], "limit": 100})
        print(json.dumps(d, ensure_ascii=False, indent=1))
    elif cmd == "search":
        d = get("/api/meta/tickers/search", {"q": args[0]})
        print(json.dumps(d, ensure_ascii=False, indent=1))
    elif cmd == "indicators":
        p = {"thscode": code_of(args[0])}
        if len(args) > 1:
            p["report"] = args[1]
        d = get("/api/a-share/financials/indicators", p)
        print(json.dumps(d, ensure_ascii=False, indent=1))
    elif cmd == "income":
        p = {"thscode": code_of(args[0])}
        for a in args[1:]:
            if a.startswith("limit="):
                p["limit"] = a.split("=", 1)[1]
        d = get("/api/a-share/financials/income-statements", p)
        print(json.dumps(d, ensure_ascii=False, indent=1))
    elif cmd == "raw":
        path = args[0]
        params = {}
        for a in args[1:]:
            if "=" in a:
                k, v = a.split("=", 1)
                params[k] = v
        d = get(path, params or None)
        print(json.dumps(d, ensure_ascii=False, indent=1))
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
