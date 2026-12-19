#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""live_run.py —— 实时通道信号生成入口（不改引擎、不改 live_signal.py）
做的事只有三件：
  1) 把 G/E 的 CACHE_DIR 指向 cache_live（实时回放缓存），并锁加载窗口
  2) 把 E.load_stock_basic 换成 cache_live/stock_basic_live.json（免 tushare 客户端）
  3) 在 --live 时解除 live_signal 的 HOLDOUT_START 守卫（仅本入口；主表守卫不动）
登记：E-LIVE-GUARD-01（守卫分流）、E-LIVE-BASIC-01（流通股本近似）、E-LIVE-AMOUNT-01（成交额近似）
用法：
  python3 live_run.py --signal-date 20261216 --state ../live/live_state.json --outdir ../live/signals/20261216 --live
"""
import argparse, json, os, sys

WS = "/vol2/YDL/.openclaw/workspace"
CACHE = f"{WS}/cache_live"
A_STOCK = f"{WS}/a_stock_plan"
for p in (f"{A_STOCK}/scripts", f"{A_STOCK}/backtest/r8c_evidence"):
    if p not in sys.path:
        sys.path.insert(0, p)

import backtest_gate0_v16 as G            # noqa: E402
import engine_immutable as E              # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--signal-date", required=True)
ap.add_argument("--state", required=True)
ap.add_argument("--outdir", default=None)
ap.add_argument("--live", action="store_true", help="实时通道：解除日期守卫")
ap.add_argument("--date-from", default="20251201")
a, _ = ap.parse_known_args()

G.CACHE_DIR = CACHE
E.CACHE_DIR = CACHE
G.LOAD_DATE_FROM = a.date_from
G.LOAD_DATE_TO = a.signal_date

sb_path = os.path.join(CACHE, "stock_basic_live.json")
if os.path.exists(sb_path):
    _sb = json.load(open(sb_path))
    E.load_stock_basic = lambda: _sb
    print(f"[live_run] stock_basic {len(_sb)} 条（本地），CACHE_DIR={CACHE}", flush=True)

import live_signal as LS                  # noqa: E402
if a.live:
    LS.HOLDOUT_START = "99991231"         # E-LIVE-GUARD-01：仅实时通道分流
    print("[live_run] HOLDOUT 守卫已按实时通道分流（主表 kline.parquet 守卫不动）", flush=True)

LS.generate.__globals__["HOLDOUT_START"] = LS.HOLDOUT_START
sys.argv = ["live_signal.py", "--signal-date", a.signal_date, "--state", a.state] + \
           (["--outdir", a.outdir] if a.outdir else [])
sys.exit(LS.main())
