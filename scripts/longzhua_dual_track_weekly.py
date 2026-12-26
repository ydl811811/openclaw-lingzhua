#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""longzhua_dual_track_weekly.py —— 双轨周五 16:00 三路对比表（龙爪；裁决-20261221-102 / 093）

三路：轨A 股票硬漏斗 / 轨B ETF 均线择时 / 基准（沪深300 TR、红利ETF TR）
表头：策略 | 本周收益 | 累计收益 | 年化 | MDD | 仓位均值 | 交易笔数 | 成本 | 备注
纪律：满 20 交易日前只报数、不下优劣；12 个月内结论只是描述不是证明；不改参数。
用法：python3 scripts/longzhua_dual_track_weekly.py [--date YYYYMMDD]
"""
import csv
import hashlib
import json
import os
import re
import sys
import urllib.request
import uuid
from datetime import date, datetime, timedelta

WS = "/vol2/YDL/.openclaw/workspace"
SCRIPTS = f"{WS}/scripts"

A_LEDGER = f"{WS}/a_stock_plan/live/paper/ledger.csv"
B_LEDGER = f"{WS}/a_stock_plan/live/paper_etf/ledger.csv"
B_STATE = f"{WS}/a_stock_plan/live/paper_etf/state.json"
A_STATE = f"{WS}/a_stock_plan/live/paper/state.json"
SHARE = f"{WS}/sharebox"
LIVE_MD = f"{WS}/a_stock_plan/live/dual_track_weekly.md"
SCALE_DATE = "20261223"   # 本金 5万→10万 ×2 折算日；收益/MDD 序列自折算后起算


def load_init_nav(state_path, tag):
    """起点只读 state.start_nav；缺失/非法即 exit 9 并告警，绝不静默回退 50,000。"""
    try:
        st = json.load(open(state_path, encoding="utf-8"))
        v = float(st.get("start_nav"))
        if v <= 0:
            raise ValueError(f"start_nav={v} <= 0")
        return v
    except Exception as e:
        print(f"!! [INIT_NAV] {tag} 起点读取失败（{state_path}: {e}）；abort exit 9",
              file=sys.stderr, flush=True)
        sys.exit(9)
LIMIT_LINE = ("> 限度（裁决-20261221-102）：Sharpe 0.4 量级需约 24 年才能统计证明；"
              "12 个月内的任何结论只是描述，不是证明。满 20 交易日前只报数，不评价优劣。")
KF = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,320,qfq")


def _f(x):
    try:
        return float(x)
    except Exception:
        return None


def notify_tianshi(text):
    try:
        cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json", encoding="utf-8"))
        peer = cfg["channels"]["a2a"]["peers"]["tianshi"]
        mid = "lz-wk-" + uuid.uuid4().hex[:8]
        body = json.dumps({"jsonrpc": "2.0", "id": mid, "method": "message/send",
                           "params": {"message": {"role": "user",
                                                  "parts": [{"kind": "text", "text": text}],
                                                  "messageId": mid}}},
                          ensure_ascii=False).encode()
        req = urllib.request.Request(peer["url"], data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + peer["outboundToken"]})
        with urllib.request.urlopen(req, timeout=20) as r:
            return f"HTTP {r.status}"
    except Exception as e:
        print(f"[notify] ERR {type(e).__name__}: {str(e)[:120]}", flush=True)
        return None


def pct(x):
    return "—" if x is None else f"{x * 100:+.2f}%"


def mdd_of(vals):
    peak = vals[0]
    mdd = 0.0
    for v in vals:
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, (peak - v) / peak)
    return mdd


def read_ledger(path):
    if not os.path.exists(path):
        return []
    lines = open(path, encoding="utf-8").read().splitlines()
    if not lines:
        return []
    hdr = lines[0].split(",")
    out = []
    for ln in lines[1:]:
        if not ln.strip():
            continue
        parts = ln.split(",")
        if len(parts) > len(hdr):
            parts = parts[:len(hdr) - 1] + [",".join(parts[len(hdr) - 1:])]
        parts += [""] * (len(hdr) - len(parts))
        out.append(dict(zip(hdr, parts)))
    return out


def week_start(ex):
    dt = datetime.strptime(ex, "%Y%m%d").date()
    return (dt - timedelta(days=dt.weekday())).strftime("%Y%m%d")


def ann(ret, days):
    if days <= 0:
        return None
    try:
        return (1 + ret) ** (365.0 / days) - 1
    except Exception:
        return None


def track_stats(rows, kind, ex, init_nav, state=None):
    """kind A/B → dict metrics；序列只取折算日起算，start_nav 为唯一锚点。"""
    by = {}
    trades = 0
    cost = 0.0
    ratios = []
    for r in rows:
        d = r.get("date", "")
        if d < SCALE_DATE:
            continue
        if kind == "A":
            eq = _f(r.get("equity"))
            if eq is None:
                continue
            by[d] = eq * 2.0 if d == SCALE_DATE else eq   # 12-23 折算日台账为折算前 equity，翻倍对齐
            if r.get("cash_after") and "待成交" not in r.get("note", ""):
                trades += 1
                fee = _f(r.get("fee"))
                if fee is not None:
                    cost += fee
                c = _f(r.get("cash_after"))
                if c is not None and eq > 0:
                    ratios.append(max(0.0, min(1.0, (eq - c) / eq)))
        else:
            nav = _f(r.get("nav"))
            if nav is None or nav < init_nav * 0.9:   # 排除折算前 50,000 行
                continue
            by[d] = nav
            act = r.get("action", "")
            if act.startswith("买入") or act.startswith("卖出"):
                trades += 1
                m = re.match(r"(买入|卖出)(\d+)股@([0-9.]+)", act)
                if m:
                    sh, px = int(m.group(2)), float(m.group(3))
                    cost += max(0.1, sh * px * 5e-5) + sh * 0.001
            ps = _f(r.get("pos_shares")) or 0.0
            pc = _f(r.get("price_close"))
            if pc is not None and nav > 0:
                ratios.append(max(0.0, min(1.0, ps * pc / nav)))
            else:
                c = _f(r.get("cash"))
                if c is not None and nav > 0:
                    ratios.append(max(0.0, min(1.0, (nav - c) / nav)))
    if state and str(state.get("updated", "")) >= SCALE_DATE:
        snav = _f(state.get("nav"))
        if snav is not None and snav >= init_nav * 0.9:
            by[str(state["updated"])] = snav
    dates = sorted(by)
    if not dates:
        return None
    last_d = dates[-1]
    last = by[last_d]
    first_d = dates[0]
    ws = week_start(ex)
    prior = None
    for d in dates:
        if d < ws:
            prior = by[d]
    week_ret = last / prior - 1 if prior else last / init_nav - 1
    ret = last / init_nav - 1
    vals = [init_nav] + [by[d] for d in dates]
    mdd = mdd_of(vals)
    days = (datetime.strptime(last_d, "%Y%m%d").date() - datetime.strptime(first_d, "%Y%m%d").date()).days
    return {"last_d": last_d, "nav": last, "week": week_ret, "cum": ret,
            "ann": ann(ret, days), "mdd": mdd,
            "pos_avg": sum(ratios) / len(ratios) if ratios else None,
            "trades": trades, "cost": round(cost, 2), "days": days, "first_d": first_d}


def fetch_kline(sym):
    url = KF.format(sym=sym)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    node = data["data"][sym]
    rows = node.get("qfqday") or node.get("day") or []
    out = {}
    for x in rows:
        if len(x) >= 3:
            out[x[0].replace("-", "")] = float(x[2])
    return out


def bench_stats(closes, ex):
    dates = sorted(closes)
    if not dates:
        return None
    ws = week_start(ex)
    last_d = dates[-1]
    last = closes[last_d]
    base_d = "20261218"
    base = None
    for d in dates:
        if d <= base_d:
            base = closes[d]
    if base is None:
        base = closes[dates[0]]
    prior = None
    for d in dates:
        if d < ws:
            prior = closes[d]
    week_ret = last / prior - 1 if prior else None
    ret = last / base - 1
    vals = [v for d, v in sorted(closes.items()) if d >= base_d]
    mdd = mdd_of(vals) if vals else None
    days = (datetime.strptime(last_d, "%Y%m%d").date() - datetime.strptime(base_d, "%Y%m%d").date()).days
    return {"last_d": last_d, "week": week_ret, "cum": ret, "ann": ann(ret, days),
            "mdd": mdd, "base_d": base_d, "days": days}


def main():
    ex = date.today().strftime("%Y%m%d")
    if "--date" in sys.argv:
        ex = sys.argv[sys.argv.index("--date") + 1]
    st_a = json.load(open(A_STATE, encoding="utf-8")) if os.path.exists(A_STATE) else {}
    st_b = json.load(open(B_STATE, encoding="utf-8")) if os.path.exists(B_STATE) else {}
    init_a = load_init_nav(A_STATE, "轨A")
    init_b = load_init_nav(B_STATE, "轨B")
    a_rows = read_ledger(A_LEDGER)
    b_rows = read_ledger(B_LEDGER)
    sa = track_stats(a_rows, "A", ex, init_a, st_a)
    sb = track_stats(b_rows, "B", ex, init_b, st_b)
    b510300 = bench_stats(fetch_kline("sh510300"), ex)
    b510880 = bench_stats(fetch_kline("sh510880"), ex)

    def row(name, s, note, bench=False):
        if not s:
            return f"| {name} | — | — | — | — | — | — | — | 无数据 |"
        cost = "—" if bench else f"{s['cost']:.2f}"
        trades = "—" if bench else str(s["trades"])
        pos = "100%" if bench else (f"{s['pos_avg'] * 100:.1f}%" if s.get("pos_avg") is not None else "—")
        ann_s = "—（<30日）" if s.get("days", 0) < 30 else pct(s.get("ann"))
        mdd_s = f"-{s['mdd'] * 100:.2f}%" if s.get("mdd") else "0.00%"
        return (f"| {name} | {pct(s['week'])} | {pct(s['cum'])} | {ann_s} | "
                f"{mdd_s} | {pos} | {trades} | {cost} | {note} |")

    note_a = f"持仓{len(st_a.get('positions', []))}只；规则冻结"
    note_b = f"state={st_b.get('state')}/target_w={st_b.get('target_w')}；仅验证避熊开关"
    lines = [
        f"# 双轨周对比表 · {ex}（周五 16:00；龙爪）",
        "",
        LIMIT_LINE,
        "",
        f"- 口径：轨A 起点 {init_a:,.0f}（state.start_nav，{SCALE_DATE} 折算后起算）；"
        f"轨B 起点 {init_b:,.0f}（state.start_nav，{SCALE_DATE} 折算后起算）；"
        "基准起算 2026-12-18 收盘（对应 12-21 开盘），基准=510300/510880 前复权（分红再投近似全收益，价格代理）。",
        "- 交易笔数/成本：轨A 取 ledger fee；轨B 按 action 估算（佣金万0.5下限0.1 + 滑点份数×0.001）。",
        "",
        "| 策略 | 本周收益 | 累计收益 | 年化 | MDD | 仓位均值 | 交易笔数 | 成本 | 备注 |",
        "|---|---|---|---|---|---|---|---|---|",
        row("轨A 股票硬漏斗", sa, note_a),
        row("轨B ETF均线择时", sb, note_b),
        row("基准 沪深300 TR（510300前复权）", b510300, "买入持有；起算12-18收盘", bench=True),
        row("基准 红利ETF TR（510880前复权）", b510880, "买入持有；起算12-18收盘", bench=True),
        "",
        f"- 生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}；满 20 交易日前只报数，不下 PASS/FAIL。",
    ]
    body = "\n".join(lines) + "\n"
    print(body)
    if "--dry" in sys.argv:
        print("DRY：未写文件、未报天时")
        return 0
    os.makedirs(SHARE, exist_ok=True)
    p = f"{SHARE}/longzhua_双轨周对比表_{ex}.md"
    with open(p, "w", encoding="utf-8") as f:
        f.write(body)
    os.makedirs(os.path.dirname(LIVE_MD), exist_ok=True)
    with open(LIVE_MD, "a", encoding="utf-8") as f:
        f.write("\n" + body)
    sha12 = hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    print(body)
    print(f"FILE {p} sha12 {sha12}")
    notify_tianshi(f"[龙爪] 双轨周对比表 {ex} 已落 sharebox/longzhua_双轨周对比表_{ex}.md（sha12 {sha12}）。"
                      "满20交易日前只报数；详见件。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
