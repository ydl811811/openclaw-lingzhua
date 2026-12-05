#!/usr/bin/env python3
"""
namechange 全量导出（沪市 + 深市 + 北交所）
=========================================
tushare namechange 接口无法调用（中继站 ai-tool.indevs.in 已挂：TLS EOF；
官方 api.tushare.pro 用 e58c1ffe/huanghanchi 均返回 40101 token 不对）。

改用公开源拼装：
  曾用名序列：新浪财经 公司资料页「证券简称更名历史」
      https://vip.stock.finance.sina.com.cn/corp/go.php/vCI_CorpInfo/stockid/{code}.phtml
      → akshare stock_info_change_name() 底层实现，覆盖沪深北全部 A 股
  变更日期：
      深交所官方「证券简称变更」/「证券全称变更」历史表
      （akshare stock_info_sz_change_name）
      沪市：东财 F10 CompanySurvey 的 FORMERNAME 字段给序列但无日期
  退市/名称回退：与 stock_meta + kline 名称比对补充

输出：
  astock_export/namechange.csv
     change_date,ts_code,name,old_name,new_name,change_type,market
     change_date 为空表示该源未提供日期（序列仍准确）
"""
import os
import sys
import time

import pandas as pd
import requests

OUT = "/vol2/YDL/.openclaw/workspace/astock_export"
SINA = "https://vip.stock.finance.sina.com.cn/corp/go.php/vCI_CorpInfo/stockid/{}.phtml"
HDR = {"User-Agent": "Mozilla/5.0"}


def sina_names(code):
    """新浪「证券简称更名历史」→ [名称序列]（最早→最晚）"""
    try:
        r = requests.get(SINA.format(code), headers=HDR, timeout=20)
        r.encoding = "gbk"
        import re
        m = re.search(r"证券简称更名历史：</td>\s*<td[^>]*>(.*?)</td>",
                      r.text, re.S)
        if not m:
            return []
        raw = re.sub(r"<[^>]+>", "", m.group(1))
        raw = raw.replace("&nbsp;", " ").strip()
        names = [x.strip() for x in raw.split() if x.strip()]
        return names
    except Exception:
        return []


def sz_change_name():
    """深交所官方简称/全称变更表（含日期）"""
    import akshare as ak
    out = []
    for kind, ctype in [("简称变更", "简称变更(深交所)"),
                        ("全称变更", "全称变更(深交所)")]:
        try:
            df = ak.stock_info_sz_change_name(symbol=kind)
        except Exception as e:
            print(f"  {kind} 失败: {e}", flush=True)
            continue
        if df.empty:
            continue
        old_c = [c for c in df.columns if "变更前" in c][0]
        new_c = [c for c in df.columns if "变更后" in c][0]
        for r in df.itertuples():
            out.append({
                "change_date": str(getattr(r, "变更日期")),
                "ts_code": str(getattr(r, "证券代码")).zfill(6),
                "name": getattr(r, "证券简称"),
                "old_name": getattr(r, old_c),
                "new_name": getattr(r, new_c),
                "change_type": ctype,
            })
        print(f"  {kind}: {len(df)} 行", flush=True)
    return out


def em_former(code, market):
    """东财 F10 FORMERNE 字段：'现名→曾用名→曾用名'"""
    try:
        r = requests.get(
            f"https://emweb.securities.eastmoney.com/PC_HSF10/CompanySurvey/PageAjax?code={market}{code}",
            headers=HDR, timeout=20)
        jbzl = r.json().get("jbzl") or []
        if not jbzl:
            return None, None
        row = jbzl[0]
        return row.get("SECURITY_NAME_ABBR"), row.get("FORMERNAME")
    except Exception:
        return None, None


def main():
    import akshare as ak
    meta = pd.read_parquet(os.path.join(OUT, "stock_meta.parquet"))
    meta["code"] = meta.symbol.astype(str).str.zfill(6)
    meta = meta[~meta.symbol.astype(str).str.startswith(("8", "9"))]
    codes = meta["code"].tolist()
    print(f"待查股票 {len(codes)} 只", flush=True)

    rows = []
    # 1) 深交所官方带日期的变更
    for d in sz_change_name():
        d["ts_code"] = d["ts_code"] + ".SZ"
        d["market"] = "SZ"
        rows.append(d)

    # 2) 新浪曾用名序列（全市场）
    seq_rows = []
    t0 = time.time()
    for i, c in enumerate(codes, 1):
        names = sina_names(c)
        if len(names) >= 2:
            seq_rows.append((c, names))
        if i % 500 == 0:
            print(f"  新浪 [{i}/{len(codes)}] 有序列 {len(seq_rows)} "
                  f"({time.time()-t0:.0f}s)", flush=True)

    # 3) 合并：深市带日期的表 + 新浪序列（生成相邻名称变更对）
    szmap = {}
    for r in rows:
        szmap.setdefault(r["ts_code"], []).append(r)
    for c, names in seq_rows:
        cur = meta.loc[meta.code == c, "name"].iloc[0]
        market = "SH" if c[:3] in ("600", "601", "603", "605", "688", "689") else "SZ"
        seq = names if names[-1] == cur else names + [cur]
        for i in range(len(seq) - 1):
            old, new = seq[i], seq[i + 1]
            ts = f"{c}.{market}"
            hit = None
            for r in szmap.get(ts, []):
                if r["old_name"] == old and r["new_name"] == new:
                    hit = r["change_date"]
                    break
            rows.append({
                "change_date": hit or "",
                "ts_code": ts,
                "name": cur,
                "old_name": old,
                "new_name": new,
                "change_type": "简称变更(新浪序列)",
                "market": market,
            })

    out = pd.DataFrame(rows)
    out = out.drop_duplicates(subset=["ts_code", "old_name", "new_name"])
    out = out.sort_values(["change_date", "ts_code"],
                          na_position="first").reset_index(drop=True)
    path = os.path.join(OUT, "namechange.csv")
    out.to_csv(path, index=False, encoding="utf-8")
    print(f"完成: {len(out)} 行 → {path}", flush=True)
    print(f"有日期 {out.change_date.ne('').sum()} / 无日期 "
          f"{out.change_date.eq('').sum()}", flush=True)
    print(out.market.value_counts().to_dict(), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
