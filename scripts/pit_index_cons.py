#!/usr/bin/env python3
"""
PIT 指数成分股抓取（baostock）
================================
用途：主 Claude 的 M1 回测需要 point-in-time 历史成分股，
      tushare index_weight 无权限、akshare 只有当前成分。

数据源：baostock（免费，无积分限制）
  - query_hs300_stocks(date)  → 沪深300 当日成分
  - query_zz500_stocks(date)  → 中证500 当日成分

关键修正（2026-11-29 v2）：
  v1 用 baostock 返回的 updateDate 当 trade_date，并按 (updateDate,code) 去重，
  导致同一次调仓覆盖的月份被合并，131 个月只剩 120 个 distinct date（丢 11 个月）。
  v2 改为：trade_date = 实际查询日（月末交易日），updateDate 单独存一列，
  去重按 (trade_date, con_code)。这样每个月都有独立快照 → 真正的 PIT。

输出：
  astock_export/pit_cons_000300.csv   trade_date,index_code,con_code,con_name,update_date
  astock_export/pit_cons_000905.csv
"""
import os
import sys
import time
import traceback
from datetime import date, timedelta

import baostock as bs

OUT_DIR = "/vol2/YDL/.openclaw/workspace/astock_export"
START = date(2016, 1, 1)
END = date(2026, 11, 30)

INDEXES = [
    ("000300.SH", "query_hs300_stocks"),
    ("000905.SH", "query_zz500_stocks"),
]


def months(start: date, end: date):
    out = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def candidate_dates(y, m):
    """该月候选交易日：从月末往前取 10 个工作日（第一个命中交易日即可）"""
    if m == 12:
        d = date(y, 12, 31)
    else:
        d = date(y, m + 1, 1) - timedelta(days=1)
    out = []
    while len(out) < 10:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
        if d.month != m and len(out) >= 5:
            break
    return out


def fetch_month(query_fn, y, m):
    """返回 (trade_date, [(update_date, code, name), ...]) 或 None"""
    for d in candidate_dates(y, m):
        try:
            rs = query_fn(date=d.isoformat())
            if rs.error_code != "0":
                continue
            rows = []
            while rs.next():
                r = rs.get_row_data()
                rows.append((r[0], r[1], r[2]))
            if rows:
                return d.isoformat(), rows
        except Exception as e:
            print(f"    !! {d} {e}", flush=True)
            traceback.print_exc()
        time.sleep(0.2)
    return None


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    lg = bs.login()
    if lg.error_code != "0":
        print("登录失败:", lg.error_msg)
        return 1

    for code, qname in INDEXES:
        qfn = getattr(bs, qname)
        out_path = os.path.join(OUT_DIR, f"pit_cons_{code.split('.')[0]}.csv")
        rows_all = []
        ms = months(START, END)
        print(f"=== {code} ({qname}) 共 {len(ms)} 个月 → {out_path}", flush=True)
        for i, (y, m) in enumerate(ms, 1):
            res = fetch_month(qfn, y, m)
            if res is None:
                print(f"  [{i}/{len(ms)}] {y}-{m:02d} 无数据", flush=True)
                continue
            trade_date, rows = res
            for upd, c, nm in rows:
                rows_all.append((trade_date, code, c, nm, upd))
            print(f"  [{i}/{len(ms)}] {y}-{m:02d} n={len(rows)} "
                  f"trade_date={trade_date} upd={rows[0][0]}", flush=True)
            time.sleep(0.35)

        seen = set()
        uniq = []
        for r in rows_all:
            key = (r[0], r[2])
            if key in seen:
                continue
            seen.add(key)
            uniq.append(r)
        uniq.sort(key=lambda x: (x[0], x[2]))
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("trade_date,index_code,con_code,con_name,update_date\n")
            for td, idx, c, nm, upd in uniq:
                f.write(f"{td},{idx},{c},{nm},{upd}\n")
        dates = sorted({r[0] for r in uniq})
        print(f"--- {code} 完成: {len(uniq)} 行 / {len(dates)} 个快照日期 "
              f"({dates[0]} ~ {dates[-1]}) → {out_path}", flush=True)

    bs.logout()
    return 0


if __name__ == "__main__":
    sys.exit(main())
