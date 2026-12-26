#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paper_exit_day.py —— 实盘纸面盘卖出段适配器（天时 2026-12-26 授权）

背景：live_exit.py --run-day 默认读 live/step3/state_anchor.json，不是实盘 paper/state.json。
本适配器只读 paper/state.json，复用 live_exit.judge_exits（引擎 531–562 口径）
判当日收盘出场，把新卖单追加进 state["pending_sells"]（按 sig_date+code 幂等去重），
其余字段一字不动；写前备份 logs/backup/state_<HHMMSS>.json，并在 paper/daily.md
追加一节「出场判定」。绝不改 live_exit.py / 引擎 / 参数 / crontab / holdout。

用法：
  python3 scripts/paper_exit_day.py --date 20261225            # 非 dry，写 pending_sells
  python3 scripts/paper_exit_day.py --date 20261225 --dry      # 只打印不写
"""
import argparse
import copy
import json
import os
import shutil
import sys
import datetime as _dt
from datetime import datetime as dt, timedelta as td

WS = "/vol2/YDL/.openclaw/workspace"
A_STOCK = f"{WS}/a_stock_plan"
LIVE = f"{A_STOCK}/live"
PAPER = f"{LIVE}/paper"
STATE = f"{PAPER}/state.json"
DAILY = f"{PAPER}/daily.md"
BACKUP_DIR = f"{WS}/logs/backup"
CACHE = f"{WS}/cache_live"
TZ = _dt.timezone(td(hours=8))

for p in (f"{A_STOCK}/scripts", f"{A_STOCK}/backtest/r8c_evidence"):
    if p not in sys.path:
        sys.path.insert(0, p)

import backtest_gate0_v16 as G  # noqa: E402
import engine_immutable as E    # noqa: E402
import live_signal as LS        # noqa: E402
import live_exit as LE          # noqa: E402

G.CACHE_DIR = E.CACHE_DIR = LE.CACHE_DIR = CACHE


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=dt.now(TZ).strftime("%Y%m%d"))
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    date = a.date

    ids = LS.assert_engine_identity()
    state = json.load(open(STATE, encoding="utf-8"))
    market = G.load_market()
    idxmap = {c: {d: i for i, d in enumerate(m["dates"])} for c, m in market.items()}

    st = copy.deepcopy(state)
    orig_sells = list(st.get("pending_sells") or [])
    st["pending_sells"] = list(orig_sells)
    st["pending_buys"] = list(st.get("pending_buys") or [])
    # 幂等去重键必须在 judge_exits 之前从原 state 取（judge_exits 会就地 append）
    seen = {(str(x.get("sig_date") or x.get("signal_date", "")), x["code"])
            for x in orig_sells}
    # 复用 live_exit 的当日收盘出场判定（emit_signal=False，不产生买单）
    new_sells = LE.judge_exits(st, date, market, idxmap, LE.get_slip())

    added = []
    for s in new_sells:
        key = (date, s["code"])
        if key in seen:
            continue
        rec = {"code": s["code"], "sig_date": date, "signal_date": date,
               "shares": int(s["shares"]), "qty": int(s["shares"]),
               "reason": s["reason"], "sig_px": float(s["sig_px"]),
               "delayed": bool(s.get("delayed", False))}
        added.append(rec)
        seen.add(key)
    st["pending_sells"] = orig_sells + added

    n_stop = sum(1 for r in added if r["reason"] == "止损")
    n_ma = sum(1 for r in added if "MA30" in r["reason"])
    px = {p["code"]: float(p["last_px"]) for p in state.get("positions", [])}
    tot_sh = sum(r["qty"] for r in added)
    tot_mv = sum(r["qty"] * px.get(r["code"], r["sig_px"]) for r in added)
    print(f"出场判定：{len(added)} 笔（止损 {n_stop} / MA30 {n_ma}）", flush=True)
    print(f"待卖合计：{tot_sh} 股 / 市值 {tot_mv:.2f} 元", flush=True)
    for r in added:
        print(f"  {r['code']} {r['qty']}股 {r['reason']} sig_px={r['sig_px']}", flush=True)
    print(f"[exit-day] date={date} 引擎 {ids['ENGINE_SHA']}/{ids['GATE0_SHA']} "
          f"pending_sells 总条数={len(st['pending_sells'])}", flush=True)

    daily_txt = open(DAILY, encoding="utf-8").read() if os.path.isfile(DAILY) else ""
    tag = f"## {date} 出场判定（paper_exit_day"
    if a.dry:
        print("[exit-day] --dry：未写任何文件", flush=True)
        return 0
    if not added and tag in daily_txt:
        print(f"[exit-day] {date} 已判过出场且待卖单已存在，幂等 exit 0", flush=True)
        return 0

    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = dt.now(TZ).strftime("%Y%m%d_%H%M%S")
    bak = os.path.join(BACKUP_DIR, f"state_{stamp}.json")
    shutil.copy2(STATE, bak)
    print(f"[exit-day] 写前备份 {bak}", flush=True)

    # 白名单：真 state 只改 pending_sells，其余键值逐项校验一字不动
    before = {k: v for k, v in state.items() if k != "pending_sells"}
    state["pending_sells"] = st["pending_sells"]
    after = {k: v for k, v in state.items() if k != "pending_sells"}
    assert before == after, "除 pending_sells 外字段被改动"
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)

    if tag not in daily_txt:
        lines = [
            "",
            f"## {date} 出场判定（paper_exit_day，待 T+1 开盘成交）",
            "",
            f"- 出场判定：{len(added)} 笔（止损 {n_stop} / MA30 {n_ma}）；待卖合计：{tot_sh} 股 / 市值 {tot_mv:.2f} 元。",
            "- 复用 live_exit.judge_exits（引擎 531–562 口径，emit_signal=False）；只追加 state.pending_sells，其余字段未动；未写台账成交流水。",
        ]
        for r in added:
            lines.append(f"  - {r['code']} {r['qty']} 股 / {r['reason']} / sig_px={r['sig_px']} / sig_date={r['sig_date']}")
        with open(DAILY, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    print("[exit-day] 受控写完成（仅 pending_sells + daily.md 出场判定节；未写台账）", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
