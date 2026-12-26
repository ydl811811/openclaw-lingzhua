#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stopline_guard.py —— 三轨统一终止线守卫（老大 2026-12-26 拍板 / 天时定口径）

规格见 a_stock_plan/live/STOPLINE_SPEC.md：
  基数=各轨 state.start_nav（缺失/非法即 exit 9，绝不静默回退）；
  净值序列只读 live/<rail>/nav_series.csv（缺文件/长度<2 即 exit 9，绝不从 ledger 猜）；
  累计≤−15% 或 序列峰谷 MDD>25% → 写 STOP_<rail>.flag、停止新开仓；
  未触发删除 flag（恢复正常并留痕）；买入侧 paper_fill / cond_plan_pre 认标志，卖出照常。

用法：
  python3 scripts/stopline_guard.py                  # 每交易日 16:20 后
  python3 scripts/stopline_guard.py --dry            # 只打印不写
  python3 scripts/stopline_guard.py --sandbox /tmp/x # 自测沙箱（state/flag/daily/series 全隔离）
"""
import argparse
import csv
import json
import os
import sys
import datetime as _dt
from datetime import datetime as dt, timedelta as td

WS = "/vol2/YDL/.openclaw/workspace"
LIVE = f"{WS}/a_stock_plan/live"
CUM_LIMIT = -0.15
MDD_LIMIT = 0.25
TZ = _dt.timezone(td(hours=8))
RAILS = {
    "A": {"state": "paper/state.json", "daily": "paper/daily.md"},
    "B": {"state": "paper_etf/state.json", "daily": "paper_etf/daily.md"},
    "C": {"state": "paper_cond/state.json", "daily": "paper_cond/FA.md"},
}


def paths(rail, sandbox):
    root = sandbox if sandbox else LIVE
    return (os.path.join(root, RAILS[rail]["state"]),
            os.path.join(root, RAILS[rail]["daily"]),
            os.path.join(root, f"STOP_{rail}.flag"),
            os.path.join(root, os.path.dirname(RAILS[rail]["state"]), "nav_series.csv"))


def signed(x):
    return ("−" if x < 0 else "") + f"{abs(x):.2f}%"


def load_state(path, rail):
    try:
        st = json.load(open(path, encoding="utf-8"))
        v = float(st["start_nav"])
        if v <= 0:
            raise ValueError(f"start_nav={v} <= 0")
        return st, v
    except Exception as e:
        print(f"!! [stopline] {rail} 起点读取失败（{path}: {e}）；abort exit 9",
              file=sys.stderr, flush=True)
        sys.exit(9)


def read_nav_series(path, rail):
    """只读 nav_series.csv（date,nav,note）；缺文件或长度<2 即 abort exit 9，不猜不从 ledger 反推。"""
    if not os.path.isfile(path):
        print(f"!! [stopline] {rail} 缺净值序列 {path}；abort exit 9",
              file=sys.stderr, flush=True)
        sys.exit(9)
    try:
        rows = list(csv.DictReader(open(path, encoding="utf-8")))
        series = sorted((str(r["date"]), float(r["nav"])) for r in rows if r.get("date") and r.get("nav"))
    except Exception as e:
        print(f"!! [stopline] {rail} 净值序列解析失败（{path}: {e}）；abort exit 9",
              file=sys.stderr, flush=True)
        sys.exit(9)
    if len(series) < 2:
        print(f"!! [stopline] {rail} 净值序列长度={len(series)}<2；abort exit 9",
              file=sys.stderr, flush=True)
        sys.exit(9)
    return series


def calc(series, start_nav):
    """累计=末值/start_nav−1；MDD=序列内峰值→其后谷值最大回撤（峰从序列内取，不以 start_nav 顶替）。"""
    last_nav = series[-1][1]
    cum = last_nav / start_nav - 1.0
    peak = series[0][1]
    peak_val = peak
    mdd = 0.0
    for _, v in series:
        if v > peak:
            peak = v
        if peak > 0:
            mdd = max(mdd, (peak - v) / peak)
            if (peak - v) / peak == mdd:
                peak_val = peak
    return cum, mdd, peak_val, last_nav


def append_once(daily_path, tag, text):
    try:
        old = open(daily_path, encoding="utf-8").read() if os.path.isfile(daily_path) else ""
    except OSError:
        old = ""
    if tag in old:
        return False
    with open(daily_path, "a", encoding="utf-8") as f:
        if old and not old.endswith("\n"):
            f.write("\n")
        f.write("\n" + text + "\n")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--sandbox", default=None, help="自测隔离目录（内含 live/paper*）")
    a = ap.parse_args()
    today = dt.now(TZ).strftime("%Y%m%d")
    for rail in ("A", "B", "C"):
        sp, dp, fp, serp = paths(rail, a.sandbox)
        st, start_nav = load_state(sp, rail)
        series = read_nav_series(serp, rail)
        cum, mdd, peak, last_nav = calc(series, start_nav)
        lines = []
        if cum <= CUM_LIMIT:
            lines.append(f"累计线 nav/start_nav−1={cum*100:.2f}% ≤ −15%")
        if mdd > MDD_LIMIT:
            lines.append(f"回撤线 MDD={mdd*100:.2f}% > 25%")
        hit = bool(lines)
        status = "触发" if hit else "正常"
        print(f"终止线：{rail} 累计 {signed(cum*100)} / MDD −{mdd*100:.2f}%（{status}）",
              flush=True)
        print(f"[stopline] {rail} peak={peak:.2f} last={last_nav:.2f} MDD=−{mdd*100:.2f}% "
              f"start_nav={start_nav:.2f} series={len(series)}", flush=True)
        if a.dry:
            continue
        if hit:
            body = (f"STOP_RAIL={rail}\n触发日={today}\n触发线={'；'.join(lines)}\n"
                    f"start_nav={start_nav}\nnav={last_nav}\npeak={peak}\n"
                    f"累计={cum*100:.4f}%\nMDD={mdd*100:.4f}%\n"
                    f"动作=停止新开仓（买入侧全拒），只允许减仓/空仓\n")
            with open(fp, "w", encoding="utf-8") as f:
                f.write(body)
            append_once(dp, f"## 终止线触发留痕（{today}，",
                        f"## 终止线触发留痕（{today}，stopline_guard）\n\n"
                        f"- 轨{rail}：{'；'.join(lines)}；start_nav={start_nav}，peak={peak}，nav={last_nav}；"
                        f"已写 STOP_{rail}.flag，停止新开仓（卖出照常）。")
            print(f"[stopline] ALARM 轨{rail} {'；'.join(lines)} → 写 {fp}", flush=True)
        elif os.path.isfile(fp):
            os.remove(fp)
            append_once(dp, f"## 终止线恢复留痕（{today}，",
                        f"## 终止线恢复留痕（{today}，stopline_guard）\n\n"
                        f"- 轨{rail} 累计 {signed(cum*100)} / MDD −{mdd*100:.2f}%，"
                        f"恢复正常，已删 STOP_{rail}.flag。")
            print(f"[stopline] 轨{rail} 恢复正常，已删 {fp}", flush=True)
    if a.dry:
        print("[stopline] --dry：未写任何 flag/留痕", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
