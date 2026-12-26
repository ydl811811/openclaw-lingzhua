#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""条件单支线 v3.1 · 盘前锁定条件单生成器（天时 msg_276a5586e4f9 硬要求）。

口径写死：触发价与股数在开盘前确定，盘中只回答「触及了几次、成交了没有」；
任何盘中数据都不许反过来改触发价或股数。本脚本只读 signal_*.json（盘前已落盘），
生成 orders/<exec_date>/cond_plan.json（逐票固定触发价/股数/止损/d/依据sha12）。

用法：python3 scripts/cond_plan_pre.py --exec 20261222 [--signal-dir ...]
      python3 scripts/cond_plan_pre.py --exec next        # 自动算下一个交易日(周一至周五按工作日推算)
"""
import argparse, json, os, hashlib, sys
from datetime import datetime, timedelta

WS = "/vol2/YDL/.openclaw/workspace"
PAPER = f"{WS}/a_stock_plan/live/paper"
COND = f"{WS}/a_stock_plan/live/paper_cond"


def sha12(fp):
    return hashlib.sha256(open(fp, "rb").read()).hexdigest()[:12]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exec", required=True, help="执行日 YYYYMMDD")
    ap.add_argument("--signal", default=None, help="信号日 signal json；默认取 orders/ 下 <exec 的最近一日")
    a = ap.parse_args()
    ex = a.exec
    if ex == "next":
        # 下一交易日：当天之后的下一个工作日（周一至周五），法定节假日由09:15只读核查发现日期不符并报主控
        d = datetime.now().date()
        d += timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        ex = d.strftime("%Y%m%d")
        print(f"[cond_plan] --exec next → {ex}（按工作日推算，节假日由核查发现）", flush=True)
    sdir = f"{PAPER}/orders"
    sig_fp = a.signal
    if not sig_fp:
        prior = sorted([d for d in os.listdir(sdir) if d.isdigit() and d < ex]) if os.path.isdir(sdir) else []
        if not prior:
            print("!! 无可用 signal 日；abort（禁止事后补）", flush=True)
            return 2
        sd = prior[-1]
        sig_fp = f"{sdir}/{sd}/signal_{sd}.json"
    if not os.path.exists(sig_fp):
        print(f"!! 无 signal {sig_fp}；abort", flush=True)
        return 3
    sg = json.load(open(sig_fp, encoding="utf-8"))
    sd = sg.get("signal_date", "")
    orders = []
    # 终止线统一（老大 2026-12-26）：STOP_C.flag 存在则 C 轨停止新开条件单，卖出照常
    skip_log = []
    if os.path.isfile(f"{COND}/../STOP_C.flag"):
        print("[stopline] STOP_C.flag 存在，C 轨停止新开条件单（卖出照常）", flush=True)
        skip_log = [{"code": b["code"], "reason": "stopline_triggered"}
                    for b in sg.get("buy_plan", [])]
    for b in ([] if skip_log else sg.get("buy_plan", [])):
        pre = float(b.get("ref_price") or b.get("price") or 0)
        stop_plan = float(b.get("stop") or 0)
        d = (pre - stop_plan) / pre if pre > 0 else 0.0
        orders.append({
            "code": b["code"],
            "shares": int(b["shares"]),
            "exec_price": float(b.get("exec_price") or pre),   # 触发价（盘前锁定）
            "ref_price": pre,                                   # 信号日收盘
            "stop": stop_plan,
            "d": round(d, 6),
            "evidence": f"信号日{sd}收盘{pre}；出自 signal_{sd}.json sha12={sha12(sig_fp)}",
        })
    obj = {
        "date": ex,
        "signal_date": sd,
        "signal_file": sig_fp,
        "signal_sha12": sha12(sig_fp),
        "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "policy": "触发价与股数开盘前锁定；盘中只验触及与成交，不许反改触发价或股数（天时 msg_276a5586e4f9）",
        "orders": orders,
        "skip_log": skip_log,
        "source": "cond_plan_pre.py（只读 signal_*.json 派生，不含任何盘中数据）",
    }
    odir = f"{COND}/orders/{ex}"
    os.makedirs(odir, exist_ok=True)
    fp = f"{odir}/cond_plan.json"
    if os.path.exists(fp):
        print(f"!! {fp} 已存在（防事后重生成覆盖）；abort", flush=True)
        return 9
    json.dump(obj, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    open(fp, "a", encoding="utf-8").write("\n")
    # report 记一份 sha12
    rdir = f"{COND}/report"; os.makedirs(rdir, exist_ok=True)
    with open(f"{rdir}/cond_plan_{ex}.sha.txt", "w", encoding="utf-8") as f:
        f.write(f"cond_plan.json sha12={sha12(fp)}\nsignal={sig_fp} sha12={obj['signal_sha12']}\n"
                f"generated={obj['generated']}\norders={len(orders)}\n")
    print(f"[cond_plan] {fp} sha12={sha12(fp)} signal={sig_fp} orders={len(orders)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
