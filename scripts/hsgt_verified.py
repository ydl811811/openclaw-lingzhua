#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""沪深港通资金 · 双源校验封装

背景（2026-11-26 实测）：
  tushare 咸鱼镜像的 `moneyflow_hsgt` 在盘后会返工 —— 同一交易日多次拉取会得到不同的
  `hgt`/`sgt`/`south_money`（实测 11/25 先后出现 11.13 与 9.80 两个值）。
  东方财富 `RPT_MUTUAL_DEAL_HISTORY` 同期稳定（4 次连续拉取完全一致）。

因此规则：**双源一致才写入，不一致以东财为准并记录差异**。

⚠️ 口径（勿按字段名推断）：
  - 北向 `hgt`/`sgt`/`north_money` = **单边买入成交额**，不是净流入
  - 南向 `ggt_ss`/`ggt_sz`/`south_money` = **真·净流入**
  - 同花顺 `net_buy` = **真·北向净流入**（但数据截止 2024-05-10，当日不可得）
"""
import json
import time
import urllib.request

BASE = "https://datacenter-web.eastmoney.com/api/data/v1/get"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Referer": "https://data.eastmoney.com/",
}

# 沪深港通类型码
TYPE_SH_N = "001"   # 沪股通
TYPE_SZ_N = "003"   # 深股通
TYPE_N = "005"      # 北向合计
TYPE_SH_S = "002"   # 港股通(沪)
TYPE_SZ_S = "004"   # 港股通(深)
TYPE_S = "006"      # 南向合计


def _get_json(url, timeout=25):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def eastmoney_hsgt(trade_date):
    """东方财富沪深港通（权威稳定源）

    trade_date: 'YYYY-MM-DD'
    返回: {'sh_deal_wan':.., 'sz_deal_wan':.., 'north_deal_wan':..,
           'south_net_wan':.., 'south_sh_net_wan':.., 'south_sz_net_wan':..}
          北向只有成交额（净流入字段为 None），南向有净流入。
    """
    url = (
        f"{BASE}?reportName=RPT_MUTUAL_DEAL_HISTORY&columns=ALL"
        f"&filter=(TRADE_DATE%3D%27{trade_date}%27)"
        "&sortColumns=MUTUAL_TYPE&sortTypes=1&pageSize=50"
    )
    res = _get_json(url)
    if not res.get("success"):
        return None
    rows = (res.get("result") or {}).get("data") or []
    em = {r.get("MUTUAL_TYPE"): r for r in rows}

    def g(t, k):
        return (em.get(t) or {}).get(k)

    if not em:
        return None
    return {
        "sh_deal_wan": g(TYPE_SH_N, "DEAL_AMT"),
        "sz_deal_wan": g(TYPE_SZ_N, "DEAL_AMT"),
        "north_deal_wan": g(TYPE_N, "DEAL_AMT"),
        "south_net_wan": g(TYPE_S, "NET_DEAL_AMT"),
        "south_sh_net_wan": g(TYPE_SH_S, "NET_DEAL_AMT"),
        "south_sz_net_wan": g(TYPE_SZ_S, "NET_DEAL_AMT"),
    }


def tushare_hsgt(trade_date_compact):
    """tushare moneyflow_hsgt（口径已校正）

    trade_date_compact: 'YYYYMMDD'
    返回: {'hgt_wan':.., 'sgt_wan':.., 'north_wan':.., 'south_wan':..}
    """
    import sys
    sys.path.insert(0, "/vol2/YDL/.openclaw/workspace/scripts")
    from tushare_client import TushareClient
    df = TushareClient().moneyflow_hsgt(trade_date=trade_date_compact)
    if df is None or df.empty:
        return None
    r = df.iloc[0]
    return {
        "hgt_wan": float(r.get("hgt") or 0),
        "sgt_wan": float(r.get("sgt") or 0),
        "north_wan": float(r.get("north_money") or 0),
        "south_wan": float(r.get("south_money") or 0),
    }


def _yi(v):
    if v is None:
        return None
    return round(float(v) / 1e4, 2)   # 万元 → 亿元


def verified_hsgt(trade_date, retries=2, retry_wait=3):
    """沪深港通双源校验

    返回:
      {
        'ok': bool,              # 双源是否一致
        'source': 'eastmoney'|'tushare'|'none',
        'north_deal_yi': ..,     # 北向成交额（亿），非净流入
        'sh_deal_yi': ..,
        'sz_deal_yi': ..,
        'south_net_yi': ..,      # 南向净流入（亿）
        'conflict': None | {..}, # 差异明细
      }
    """
    compact = trade_date.replace("-", "")
    ts = tushare_hsgt(compact)
    em = eastmoney_hsgt(trade_date)

    # tushare 上游可能返工 → 重试几次看是否收敛
    if ts and em:
        for _ in range(retries):
            if (abs(ts["hgt_wan"] - em["sh_deal_wan"]) < 1
                    and abs(ts["south_wan"] - em["south_net_wan"]) < 1):
                break
            time.sleep(retry_wait)
            ts2 = tushare_hsgt(compact)
            if ts2:
                ts = ts2

    if em:
        result = {
            "ok": bool(ts) and abs(ts["hgt_wan"] - em["sh_deal_wan"]) < 1
                          and abs(ts["south_wan"] - em["south_net_wan"]) < 1,
            "source": "eastmoney",
            "north_deal_yi": _yi(em["north_deal_wan"]),
            "sh_deal_yi": _yi(em["sh_deal_wan"]),
            "sz_deal_yi": _yi(em["sz_deal_wan"]),
            "south_net_yi": _yi(em["south_net_wan"]),
            "conflict": None,
        }
        if ts and not result["ok"]:
            result["conflict"] = {
                "tushare_hgt_yi": _yi(ts["hgt_wan"]),
                "eastmoney_hgt_yi": _yi(em["sh_deal_wan"]),
                "tushare_south_yi": _yi(ts["south_wan"]),
                "eastmoney_south_yi": _yi(em["south_net_wan"]),
                "note": "tushare 咸鱼镜像盘后返工，以东财为准",
            }
        return result

    if ts:
        return {
            "ok": False,
            "source": "tushare",
            "north_deal_yi": _yi(ts["north_wan"]),
            "sh_deal_yi": _yi(ts["hgt_wan"]),
            "sz_deal_yi": _yi(ts["sgt_wan"]),
            "south_net_yi": _yi(ts["south_wan"]),
            "conflict": {"note": "东财不可用，仅单源 tushare，未通过双源校验"},
        }

    return {"ok": False, "source": "none", "north_deal_yi": None,
            "sh_deal_yi": None, "sz_deal_yi": None, "south_net_yi": None,
            "conflict": {"note": "双源均不可用"}}


if __name__ == "__main__":
    import sys
    d = sys.argv[1] if len(sys.argv) > 1 else "2026-11-25"
    r = verified_hsgt(d)
    # 2026-12-04：默认摘要输出，--json 才打印全量（供程序解析时用 --json）
    if '--json' in sys.argv:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print(f'[HSGT] {d} ok={r.get("ok")} source={r.get("source")}')
        print(f'[FLOW] north_deal={r.get("north_deal_yi")}亿 sh={r.get("sh_deal_yi")}亿 '
              f'sz={r.get("sz_deal_yi")}亿 south_net={r.get("south_net_yi")}亿')
        note = (r.get('conflict') or {}).get('note')
        if note:
            print(f'[NOTE] {note}')
        print('[TIP] 需要完整 JSON 请加 --json')
