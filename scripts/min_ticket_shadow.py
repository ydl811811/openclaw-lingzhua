#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""min_ticket_shadow.py —— 裁决115 A+ 只读影子观察器（2026-12-23 ~ 12-30）

裁决第116号 §一.5 口径更正：X 按「执行日实际成交笔数」计，Y 用同口径重算。
生产路径零改动：只读当日 paper/ledger.csv 的 buy 行（排除 ADJUST）× 对应信号文件的
shape，按裁决115 两条成本手术在旁边算一遍：
  R1 单笔实际成交金额 < 8,000 元 → 挡（min_ticket）
  R2 同日同形态只留 est/实际金额最大一笔，金额同取代码字典序最小（same_shape_single）
顺序：R1 → R2。判据未改（8000 元 / same_shape_single）；只写日志与日报一小段，
绝不写 state / ledger / orders / 不改任何计划。

口径外样本：信号日 < 20261223（观察期起点）的成交，系 R1/R2 生效前锁单，
仍计入 X/Y 但在明细标「口径外样本」，供 12-30 汇总甄别。

用法：
  python3 scripts/min_ticket_shadow.py                 # 今日（执行日口径）
  python3 scripts/min_ticket_shadow.py --date 20261223
  python3 scripts/min_ticket_shadow.py --dry           # 只打印不写
  python3 scripts/min_ticket_shadow.py --date 20261223 --correction  # 追加口径更正行
"""
import argparse
import csv
import glob
import json
import os
import sys
import datetime as _datetime
from datetime import datetime as dt, timedelta as td

TZ = _datetime.timezone(td(hours=8))
WS = "/vol2/YDL/.openclaw/workspace"
PAPER = f"{WS}/a_stock_plan/live/paper"
DEFAULT_STATE = f"{PAPER}/state.json"
DEFAULT_DAILY = f"{PAPER}/daily.md"
DEFAULT_LEDGER = f"{PAPER}/ledger.csv"
ORDERS_DIR = f"{PAPER}/orders"
DEFAULT_LOG = f"{WS}/logs/min_ticket_shadow.log"
MIN_TICKET_AMT = 8000.0
OBS_START = "20261223"


def load_shapes(orders_dir=ORDERS_DIR, upto_date="99999999"):
    """按信号日倒序取每只代码最近的 buy_plan shape / signal_date。"""
    out = {}
    for path in sorted(glob.glob(os.path.join(orders_dir, "*/signal_*.json")), reverse=True):
        d = os.path.basename(os.path.dirname(path))
        if d > upto_date:
            continue
        try:
            plan = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for b in plan.get("buy_plan") or []:
            out.setdefault(b["code"], {
                "shape": b.get("shape", ""),
                "signal_date": b.get("signal_date", d),
            })
    return out


def load_exec_buys(ledger_path, date):
    """执行日实际成交买入行（side=buy，排除 ADJUST 折算行）。"""
    rows = []
    with open(ledger_path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if (r.get("date") or "").strip() != date:
                continue
            if (r.get("side") or "").strip().lower() != "buy":
                continue
            rows.append(r)
    return rows


def shadow_apply(buys):
    """返回 (kept, details)；details 每项 {code, amount, shape, passed, reason}。"""
    r1, details = [], []
    for b in buys:
        amt = float(b.get("amount", b.get("est_amount", 0)))
        shape = b.get("shape", "")
        if amt < MIN_TICKET_AMT:
            details.append({"code": b["code"], "amount": amt, "shape": shape,
                            "passed": False, "reason": "min_ticket"})
        else:
            r1.append(b)
            details.append({"code": b["code"], "amount": amt, "shape": shape,
                            "passed": True, "reason": "-"})
    by_shape = {}
    for b in r1:
        by_shape.setdefault(b.get("shape", ""), []).append(b)
    keep_codes = set()
    for grp in by_shape.values():
        best = sorted(grp, key=lambda x: (-float(x.get("amount", x.get("est_amount", 0))), x["code"]))[0]
        keep_codes.add(best["code"])
    kept = []
    for b in r1:
        if b["code"] in keep_codes:
            kept.append(b)
        else:
            for d in details:
                if d["code"] == b["code"] and d["reason"] == "-":
                    d["passed"] = False
                    d["reason"] = "same_shape_single"
                    break
    return kept, details


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=dt.now(TZ).strftime("%Y%m%d"))
    ap.add_argument("--state", default=DEFAULT_STATE)
    ap.add_argument("--daily", default=DEFAULT_DAILY)
    ap.add_argument("--ledger", default=DEFAULT_LEDGER)
    ap.add_argument("--orders", default=ORDERS_DIR)
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--correction", action="store_true",
                    help="追加口径更正行（旧信号日口径记录保留不删）")
    a = ap.parse_args()

    try:
        st = json.load(open(a.state, encoding="utf-8"))
        cash = st.get("cash")
        equity = st.get("nav", st.get("equity"))
    except OSError:
        cash = equity = None

    shapes = load_shapes(a.orders, a.date)
    exec_buys = load_exec_buys(a.ledger, a.date)
    items = []
    for r in exec_buys:
        code = r["code"].strip()
        meta = shapes.get(code, {"shape": "", "signal_date": ""})
        items.append({
            "code": code,
            "amount": float(r.get("amount") or 0),
            "shares": r.get("shares", ""),
            "price": r.get("price", ""),
            "shape": meta["shape"],
            "signal_date": meta["signal_date"],
        })

    kept, details = shadow_apply(items)
    x, y = len(items), len(kept)          # X=执行日实际成交笔数；Y=影子规则下保留笔数
    _dist = {}
    for d in details:
        if not d["passed"]:
            _dist[d["reason"]] = _dist.get(d["reason"], 0) + 1
    _dist_s = ",".join(f"{k}={v}" for k, v in sorted(_dist.items())) or "无"
    head = (f"A+影子 {a.date}（执行日实际成交口径）：X={x} 笔实际成交 → Y={y} 笔"
            f"（挡 {x - y} 只，原因分布 {_dist_s}）")
    lines = [head, f"[shadow] cash={cash} equity={equity}（只读，不改计划；X 按执行日 ledger buy 行计，排除 ADJUST）"]
    for d in details:
        it = next(i for i in items if i["code"] == d["code"])
        oos = " / 口径外样本" if (it["signal_date"] and it["signal_date"] < OBS_START) else ""
        lines.append(f"  {d['code']} / 实际成交 {d['amount']:.2f} / {'过' if d['passed'] else '挡'} / "
                     f"{d['reason']} / shape={d['shape']} / 信号日 {it['signal_date']}{oos}")
    _blocked = ";".join("%s:%s" % (d["code"], d["reason"]) for d in details if not d["passed"])
    rec = ("SHADOW_RECORD date=%s basis=exec_day X=%d Y=%d blocked=%d blocked_detail=%s"
           % (a.date, x, y, x - y, _blocked or "无"))
    lines.append(rec)
    if a.correction:
        lines.insert(0, "[shadow] 口径更正（裁决116 §一.5）：旧行按信号日计 X=0 不实，"
                        "今日实际成交 X=2（002579/603629，信号日 20261222，R1/R2 生效前锁单、属口径外样本）；"
                        "旧行保留不删，以下为执行日口径更正记录。")
        lines.append("SHADOW_CORRECTION date=%s basis=exec_day prev_basis=signal_day "
                     "prev_X=0 prev_Y=0 X=%d Y=%d blocked=%d"
                     % (a.date, x, y, x - y))
    print("\n".join(lines), flush=True)
    if a.dry:
        print("[shadow] --dry：未写日志与日报", flush=True)
        return 0

    os.makedirs(os.path.dirname(a.log), exist_ok=True)
    try:
        old_log = open(a.log, encoding="utf-8").read() if os.path.isfile(a.log) else ""
    except OSError:
        old_log = ""
    marker = f"SHADOW_CORRECTION date={a.date} basis=exec_day " if a.correction else f"SHADOW_RECORD date={a.date} basis=exec_day "
    if marker in old_log:
        print("[shadow] 当日执行日口径记录已存在，日志与日报均不重复追加（幂等 exit 0）", flush=True)
        return 0
    with open(a.log, "a", encoding="utf-8") as f:
        f.write(f"### {a.date} 口径更正\n" if a.correction else f"### {a.date}\n")
        f.write("\n".join(lines) + "\n")
    # 日报只加一行（同日幂等，不重复追加）
    try:
        daily_txt = open(a.daily, encoding="utf-8").read() if os.path.isfile(a.daily) else ""
    except OSError:
        daily_txt = ""
    tag = f"A+影子（{'更正·' if a.correction else ''}执行日口径）：{a.date}："
    if tag not in daily_txt and a.daily:
        with open(a.daily, "a", encoding="utf-8") as f:
            if daily_txt and not daily_txt.endswith("\n"):
                f.write("\n")
            f.write(f"{tag}X={x} → Y={y}（挡 {x - y} 只，原因分布 {_dist_s}）\n")
    print("[shadow] 已写日志与日报一行（未写 state/ledger/orders）", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
