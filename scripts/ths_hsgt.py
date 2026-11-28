#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同花顺 沪深港通（北向/南向）资金数据封装

来源：同花顺数据中心 沪深港通页面（data.10jqka.com.cn/hsgt/index/）内部接口
  - 实时/当日：/dataapi/hk_stock_connect/moneyflow/north
  - 历史日线：/hsgt/history/type/{north|south}/date/{day|week|month|quarter|year}

⚠️ 关键口径（2026-11-26 实测三重交叉验证，勿再按字段名推断）：
  1. `net_buy` = 真实净流入（买入额 − 卖出额）。
     已与东方财富 RPT_MUTUAL_DEAL_HISTORY 的 NET_DEAL_AMT 逐日比对：
     2024-05-10 同花顺 沪 net_buy=-2,133,788,670 == 东财 NET_DEAL_AMT × 10000。
     深/合计同样一致。
  2. `buy` / `sell` = 单边成交额。与 tushare moneyflow_hsgt 的 hgt/sgt 同源同值。
  3. `net_inflow` = 另一套口径（含额度结算），与 net_buy 不等价，不要混用。

⚠️ 数据新鲜度（重大限制）：
  - 同花顺北向历史【停在 2024-05-10】（`update` 字段也是该日期），与交易所
    2024-08-19 起停止实时披露北向净流入的时点一致（南向停在 2024-08-19）。
  - 因此：**北向净流入没有可依赖的公开实时入口径**。
    本模块提供的是历史真值 + 停更前的最后快照，不是当日数据。
  - 晨报只能引用「北向单边买入成交额」（tushare hgt/sgt，仍在更新），
    并明确标注它不是净流入。
"""
import json
import urllib.request

BASE = "https://data.10jqka.com.cn"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://data.10jqka.com.cn/hsgt/index/",
}


def _get_json(url, timeout=20):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _to_yi(x):
    """元 → 亿元"""
    if x is None:
        return None
    return round(float(x) / 1e8, 2)


def north_realtime():
    """北向当日快照（沪/深 净流入、买卖额）

    返回:
        {
          'update': '2024-05-10',      # 数据日期（停更后的最后交易日）
          'status': '未开盘',
          'sh': {'net_buy_yi':..., 'buy_yi':..., 'sell_yi':...},
          'sz': {...},
          'total_net_buy_yi': ...,
        }
    """
    res = _get_json(f"{BASE}/dataapi/hk_stock_connect/moneyflow/north")
    if res.get("status_code") != 0:
        return None
    d = res.get("data") or {}
    sh, sz = d.get("sh") or {}, d.get("sz") or {}
    return {
        "update": d.get("update"),
        "status": d.get("status"),
        "sh": {
            "net_buy_yi": _to_yi(sh.get("net_buy")),
            "buy_yi": _to_yi(sh.get("buy")),
            "sell_yi": _to_yi(sh.get("sell")),
        },
        "sz": {
            "net_buy_yi": _to_yi(sz.get("net_buy")),
            "buy_yi": _to_yi(sz.get("buy")),
            "sell_yi": _to_yi(sz.get("sell")),
        },
        "total_net_buy_yi": _to_yi((sh.get("net_buy") or 0) + (sz.get("net_buy") or 0)),
    }


def north_history(period="day"):
    """北向净流入历史（真值，结束于 2024-05-10）

    period: day|week|month|quarter|year
    返回: [{'date':..., 'sh_yi':..., 'sz_yi':..., 'total_yi':...}, ...]
    """
    res = _get_json(f"{BASE}/hsgt/history/type/north/date/{period}")
    if res.get("status_code") != 0:
        return []
    z = ((res.get("data") or {}).get("zhuri")) or {}
    dates = z.get("date") or []
    hs, ss, ts = z.get("h") or [], z.get("s") or [], z.get("total") or []

    def num(v):
        if isinstance(v, str):
            try:
                return float(v)
            except ValueError:
                return 0.0
        return float(v or 0)

    out = []
    for i, dt in enumerate(dates):
        out.append({
            "date": dt,
            "sh_yi": round(num(hs[i]) / 1e8, 2) if i < len(hs) else None,
            "sz_yi": round(num(ss[i]) / 1e8, 2) if i < len(ss) else None,
            "total_yi": round(num(ts[i]) / 1e8, 2) if i < len(ts) else None,
        })
    return out


def south_history(period="day"):
    """南向净流入历史（结束于 2024-08-19）"""
    res = _get_json(f"{BASE}/hsgt/history/type/south/date/{period}")
    if res.get("status_code") != 0:
        return []
    z = ((res.get("data") or {}).get("zhuri")) or {}
    dates = z.get("date") or []
    hs, ss, ts = z.get("h") or [], z.get("s") or [], z.get("total") or []

    def num(v):
        if isinstance(v, str):
            try:
                return float(v)
            except ValueError:
                return 0.0
        return float(v or 0)

    out = []
    for i, dt in enumerate(dates):
        out.append({
            "date": dt,
            "sh_yi": round(num(hs[i]) / 1e8, 2) if i < len(hs) else None,
            "sz_yi": round(num(ss[i]) / 1e8, 2) if i < len(ss) else None,
            "total_yi": round(num(ts[i]) / 1e8, 2) if i < len(ts) else None,
        })
    return out


if __name__ == "__main__":
    print("=== 北向当日快照 ===")
    print(json.dumps(north_realtime(), ensure_ascii=False, indent=2))
    print()
    print("=== 北向净流入历史（最后 10 个） ===")
    for r in north_history("day")[-10:]:
        print(f"  {r['date']}  沪 {r['sh_yi']:+.2f}亿  深 {r['sz_yi']:+.2f}亿  合计 {r['total_yi']:+.2f}亿")
    print()
    print("=== 南向净流入历史（最后 5 个） ===")
    for r in south_history("day")[-5:]:
        print(f"  {r['date']}  合计 {r['total_yi']:+.2f}亿")
