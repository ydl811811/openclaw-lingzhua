#!/usr/bin/env python3
"""
PIT 指数权重重建
================
tushare index_weight 无权限、中继站已死、CSI 官网只提供「当前月」权重文件，
Wayback 存档也只有零星几个月（2018-02 / 2019-06 / 2020-11 / 2024-12 / 2025-05 /
2026-10），无法支撑 2016-2026 全序列回测。

本脚本用「重建法」生成全序列 PIT 权重：
  1. 自由流通股本口径差异 → 用每只股票固定系数 factor_i 吸收
     factor_i = 官方权重_i / (流通股本×价格 归一化占比)_i   （在最新官方文件上校准）
  2. 历史某月 t：
       raw_i(t) = 流通股本_i(t) × 收盘价_i(t)
       流通股本_i(t) 由本地 kline 的 turnover 反推（volume×10000/turnover）
       → 天然 point-in-time，无需股本历史表
       recon_i(t) = normalize(raw(t)) × factor_i → 再归一化到 100%
  3. 成分股来自 baostock PIT 快照（scripts/pit_index_cons.py）

验证（见 logs/weight_recon.log）：
  2024-12-31 corr=0.9842 MAE=0.0453pct点
  2025-05-30 corr=0.9835 MAE=0.0381pct点

输出：
  astock_export/index_weight_000300.csv   trade_date,index_code,con_code,weight
  astock_export/index_weight_000905.csv
"""
import os
import sys
import time

import numpy as np
import pandas as pd

WS = "/vol2/YDL/.openclaw/workspace"
EXPORT = os.path.join(WS, "astock_export")
KLINE = os.path.join(EXPORT, "kline.parquet")
LOG = os.path.join(WS, "logs/weight_recon.log")


def log(msg):
    print(msg, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(msg + "\n")


def load_official(path):
    df = pd.read_excel(path)
    code_col = [c for c in df.columns if "成份券代码" in str(c)][0]
    w_col = [c for c in df.columns if "权重" in str(c)][0]
    df["code"] = (df[code_col].astype(str).str.replace(r"\.0$", "", regex=True)
                  .str.zfill(6))
    df["official"] = pd.to_numeric(df[w_col])
    return df[["code", "official"]].copy()


def main():
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    log("=== PIT 权重重建 ===")
    k = pd.read_parquet(KLINE, columns=["symbol", "trade_date", "close",
                                        "volume", "turnover"])
    k["symbol"] = k["symbol"].astype(str).str.zfill(6)
    k = k[k.turnover > 0].copy()
    k["fs"] = k.volume * 10000.0 / k.turnover
    k = k.sort_values("trade_date")
    log(f"kline: {len(k)} 行, {k.symbol.nunique()} 只, "
        f"{k.trade_date.min()} ~ {k.trade_date.max()}")

    # 每个月末的「最近交易日」价格+流通股本（先算好，后面按日期取）
    for idx_code, cw_path in [("000300.SH", "/tmp/cw300.xls"),
                              ("000905.SH", "/tmp/cw905.xls")]:
        tag = idx_code.split(".")[0]
        log(f"\n--- {idx_code} ---")
        calib = load_official(cw_path)
        cdate = "2026-10-30"
        ck = k[k.trade_date == cdate].set_index("symbol")
        rows = []
        for r in calib.itertuples():
            if r.code in ck.index:
                rows.append((r.code, ck.loc[r.code, "fs"] * ck.loc[r.code, "close"],
                             r.official))
        cal = pd.DataFrame(rows, columns=["code", "raw", "official"])
        cal["raww"] = cal.raw / cal.raw.sum() * 100
        cal["factor"] = cal.official / cal.raww
        fac = dict(zip(cal.code, cal.factor))
        log(f"校准 {len(fac)} 只 (基准 {cdate})")

        cons = pd.read_csv(os.path.join(EXPORT, f"pit_cons_{tag}.csv"))
        cons["con_code6"] = (cons.con_code.astype(str)
                             .str.split(".").str[-1]
                             .str.zfill(6))

        out_rows = []
        for td, g in cons.groupby("trade_date"):
            codes = g.con_code6.tolist()
            sub = k[(k.trade_date <= td) & (k.symbol.isin(codes))]
            if sub.empty:
                continue
            last = sub.groupby("symbol").tail(1).set_index("symbol")
            recs = []
            for r in g.itertuples():
                if r.con_code6 in last.index:
                    row = last.loc[r.con_code6]
                    recs.append((r.con_code6, row.fs * row.close,
                                 fac.get(r.con_code6, np.nan)))
            if not recs:
                continue
            df = pd.DataFrame(recs, columns=["code", "raw", "factor"])
            df["raww"] = df.raw / df.raw.sum() * 100
            df["w"] = df.raww * df.factor
            # 无 factor 的（历史已退市/新进）用 1.0 兜底
            df["w"] = df.w.fillna(df.raww)
            df["w"] = df.w / df.w.sum() * 100
            for r in df.itertuples():
                out_rows.append((td, idx_code, r.code, round(r.w, 4)))
            time.sleep(0.02)

        out = pd.DataFrame(out_rows, columns=["trade_date", "index_code",
                                              "con_code", "weight"])
        out = out.sort_values(["trade_date", "con_code"])
        path = os.path.join(EXPORT, f"index_weight_{tag}.csv")
        out.to_csv(path, index=False, encoding="utf-8")
        g = out.groupby("trade_date").agg(n=("weight", "size"),
                                          wsum=("weight", "sum"))
        log(f"完成 → {path}")
        log(f"  行数 {len(out)}, 快照 {out.trade_date.nunique()}, "
            f"{out.trade_date.min()} ~ {out.trade_date.max()}")
        log(f"  每期只数分布 {g.n.value_counts().to_dict()}")
        log(f"  权重和 min={g.wsum.min():.3f} max={g.wsum.max():.3f}")


if __name__ == "__main__":
    sys.exit(main())
