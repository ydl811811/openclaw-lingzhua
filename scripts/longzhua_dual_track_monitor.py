#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""longzhua_dual_track_monitor.py —— 轨B ETF 每日收尾核对 + 观察终止线（龙爪；裁决-20261221-102 + 分工调整）

分工调整后：轨A（live/paper/）归灵爪，本脚本只读不写轨A；轨B（live/paper_etf/）由龙爪唯一写者。
每日 16:10 跑（轨B 15:45 收盘之后）：
  - 轨B：state/ledger/daily 三件一致（调用 paper_etf_daily.check_three）
  - 轨B 终止线：净值跌破 −15% 或 MDD > 25% → 写 STOPPED.json、停跑、A2A 报天时（不自恢复）

--report-only（裁决 123 §二 A 案，2026-12-25）：严格「只报不写」纪律闸。
  写入面仅：logs/longzhua_dual_track.log + A2A 通知。
  绝不写：STOPPED.json / state.json / ledger.csv / daily.md / 任何阈值或口径。
  触发 −15% 或 MDD>25% 时只 A2A 报天时，是否封档由天时/老大裁定。
  阈值常量（−15% / MDD>25%）与判据逻辑一字未改。
"""
import csv
import json
import os
import sys
from datetime import date, datetime

WS = "/vol2/YDL/.openclaw/workspace"
SCRIPTS = f"{WS}/scripts"
sys.path.insert(0, SCRIPTS)
import paper_etf_daily as pe  # noqa: E402

B_ROOT = f"{WS}/a_stock_plan/live/paper_etf"
B_DAILY = f"{B_ROOT}/daily.md"
B_STOP = f"{B_ROOT}/STOPPED.json"
B_LEDGER = f"{B_ROOT}/ledger.csv"
B_STATE_FILE = f"{B_ROOT}/state.json"
SCALE_DATE = "20261223"   # 本金 5万→10万 ×2 折算日；收益/MDD 序列自折算后起算


def load_init_nav():
    """轨B 起点只读 state.start_nav；缺失/非法即 exit 9 并告警，绝不静默回退 50,000。"""
    try:
        st = json.load(open(B_STATE_FILE, encoding="utf-8"))
        v = float(st.get("start_nav"))
        if v <= 0:
            raise ValueError(f"start_nav={v} <= 0")
        return v
    except Exception as e:
        log(f"!! [INIT_NAV] 轨B 起点读取失败（{B_STATE_FILE}: {e}）；abort exit 9")
        sys.exit(9)
LIMIT_LINE = ("> 限度（裁决-20261221-102）：Sharpe 0.4 量级需约 24 年才能统计证明；"
              "12 个月内的任何结论只是描述，不是证明。")
LOG = f"{WS}/logs/longzhua_dual_track.log"


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def notify_tianshi(text):
    try:
        import urllib.request
        import uuid
        cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json", encoding="utf-8"))
        peer = cfg["channels"]["a2a"]["peers"]["tianshi"]
        mid = "lz-b-" + uuid.uuid4().hex[:8]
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
        log(f"notify_tianshi ERR {type(e).__name__}: {str(e)[:120]}")
        return None


def ensure_b_header():
    if not os.path.exists(B_DAILY):
        return
    txt = open(B_DAILY, encoding="utf-8").read()
    if "24 年" not in txt:
        lines = txt.splitlines()
        if lines and lines[0].startswith("# "):
            lines.insert(1, "")
            lines.insert(2, LIMIT_LINE)
        else:
            lines = [LIMIT_LINE, ""] + lines
        with open(B_DAILY, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        log("轨B daily.md 已补限度首行")


def b_series(init_nav):
    if not os.path.exists(B_LEDGER):
        return []
    rows = list(csv.DictReader(open(B_LEDGER, encoding="utf-8")))
    out = []
    for r in rows:
        try:
            d, nav = r["date"], float(r["nav"])
            if d >= SCALE_DATE and nav >= init_nav * 0.9:   # 排除折算前旧本金行
                out.append((d, nav))
        except Exception:
            pass
    out.sort()
    return out


def check_b_termination(ex, dry=False):
    init_nav = load_init_nav()
    stop_line = round(init_nav * 0.85, 2)
    if dry:
        log(f"[stopline] --dry 轨B 起点={init_nav:.2f} −15%触发线={stop_line:.2f} "
            f"MDD>25%线；序列自 {SCALE_DATE} 折算后起算")
    if os.path.exists(B_STOP):
        log("轨B 已在 STOPPED 状态，跳过终止线检查")
        return True
    ser = b_series(init_nav)
    if not ser:
        return False
    vals = [init_nav] + [v for _, v in ser]
    last = vals[-1]
    ret = last / init_nav - 1
    peak = vals[0]
    mdd = 0.0
    for v in vals:
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, (peak - v) / peak)
    if dry:
        return False
    if ret < -0.15 or mdd > 0.25:
        reason = []
        if ret < -0.15:
            reason.append(f"累计收益 {ret:+.2%} < −15%")
        if mdd > 0.25:
            reason.append(f"MDD {mdd:.2%} > 25%")
        rec = {"track": "B_etf_timing", "date": ex, "nav": last,
               "return_since_inception": round(ret, 6), "mdd": round(mdd, 6),
               "reason": "；".join(reason),
               "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "ruling": "裁决-20261221-102 §四.3 观察终止线：停跑、报天时，由天时裁定是否封档；不自恢复"}
        with open(B_STOP, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=1)
        with open(B_DAILY, "a", encoding="utf-8") as f:
            f.write(f"\n> ⛔ 观察终止线触发（{rec['ts']}）：{rec['reason']} → 已停跑（STOPPED.json），报天时待裁定\n")
        log(f"[STOP] 轨B 触发终止线：{rec['reason']}")
        notify_tianshi(f"[龙爪 轨B] 观察终止线触发：{rec['reason']}（nav={last}）。按裁决102 已停跑，"
                       f"STOPPED.json 已落 {B_ROOT}，请裁定是否封档；不自恢复。")
        return True
    log(f"[stopline] 轨B 正常：nav={last} 累计{ret:+.2%} MDD={mdd:.2%}")
    return False


def check_three_readonly(ex):
    """只读三件一致核对（裁决123 §二 A 案）：只返回问题清单，绝不写 daily.md、绝不改 state/ledger。

    与 paper_etf_daily.check_three 同判据（同一 _eq 容差 0.005、同一 MARKER_RE、同一行位），
    唯一区别：pe.check_three 在不一致时会往 daily.md 追加 INCONSISTENT 行——本函数不写。
    """
    probs = []
    st = pe.load_state()
    if str(st.get("updated")) != ex:
        probs.append(f"state.updated={st.get('updated')}≠{ex}")
    held = sum(int(p.get("shares", 0)) for p in st.get("positions", []))
    s_nav, s_cash, s_state, s_tw = st.get("nav"), st.get("cash"), st.get("state"), st.get("target_w")

    lines = pe.load_ledger()
    idx = pe.row_for_date(lines, ex)
    if idx is None:
        probs.append(f"ledger 无 {ex} 行")
    else:
        row = lines[idx].split(",")
        row += [""] * (len(pe.LEDGER_COLS) - len(row))
        l_nav, l_cash, l_sh, l_state, l_tw = row[1], row[2], row[3], row[8], row[9]
        if not pe._eq(l_nav, s_nav):
            probs.append(f"ledger.nav={l_nav}≠state.nav={s_nav}")
        if not pe._eq(l_cash, s_cash):
            probs.append(f"ledger.cash={l_cash}≠state.cash={s_cash}")
        if not pe._eq(l_sh, held, 0):
            probs.append(f"ledger.pos_shares={l_sh}≠state持仓={held}")
        if not pe._eq(l_state, s_state, 0):
            probs.append(f"ledger.state={l_state}≠state.state={s_state}")
        if not pe._eq(l_tw, s_tw, 0):
            probs.append(f"ledger.target_w={l_tw}≠state.target_w={s_tw}")

    txt = open(pe.DAILY, encoding="utf-8").read()
    ms = [m for m in pe.MARKER_RE.finditer(txt) if m.group(1) == ex]
    if not ms:
        probs.append("daily.md 缺当日三件一致标记")
    else:
        m = ms[-1]
        d_nav, d_cash, d_sh, d_state, d_tw = m.group(2), m.group(3), m.group(4), m.group(5), m.group(6)
        if not pe._eq(d_nav, s_nav):
            probs.append(f"daily.nav={d_nav}≠state.nav={s_nav}")
        if not pe._eq(d_cash, s_cash):
            probs.append(f"daily.cash={d_cash}≠state.cash={s_cash}")
        if not pe._eq(d_sh, held, 0):
            probs.append(f"daily.pos_shares={d_sh}≠state持仓={held}")
        if not pe._eq(d_state, s_state, 0):
            probs.append(f"daily.state={d_state}≠state.state={s_state}")
        if not pe._eq(d_tw, s_tw, 0):
            probs.append(f"daily.target_w={d_tw}≠state.target_w={s_tw}")
    return probs


def check_b_report_only(ex):
    """只报不写版纪律闸（裁决123 §二 A 案）：算读数、判触发，触发只 A2A 报天时。

    绝不写 STOPPED.json、绝不写 daily.md、绝不改 state/ledger；只写 logs/longzhua_dual_track.log。
    阈值与判据（−15% / MDD>25% / b_series 口径）与 check_b_termination 完全一致，一字未改。
    """
    init_nav = load_init_nav()
    stop_line = round(init_nav * 0.85, 2)
    log(f"[stopline] --report-only 轨B 起点={init_nav:.2f} −15%触发线={stop_line:.2f} "
        f"MDD>25%线；序列自 {SCALE_DATE} 折算后起算；只报不写（不落 STOPPED.json、不写 daily.md）")
    if os.path.exists(B_STOP):
        log("轨B 已在 STOPPED 状态，跳过终止线检查")
        return True
    ser = b_series(init_nav)
    if not ser:
        log("[stopline] 轨B 无可用序列（折算后无行），本轮无判定")
        return False
    vals = [init_nav] + [v for _, v in ser]
    last = vals[-1]
    ret = last / init_nav - 1
    peak = vals[0]
    mdd = 0.0
    for v in vals:
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, (peak - v) / peak)
    if ret < -0.15 or mdd > 0.25:
        reason = []
        if ret < -0.15:
            reason.append(f"累计收益 {ret:+.2%} < −15%")
        if mdd > 0.25:
            reason.append(f"MDD {mdd:.2%} > 25%")
        log(f"[ALERT] 轨B 触发观察终止线（只报不写，未落 STOPPED.json）：{'；'.join(reason)} nav={last:.2f}")
        notify_tianshi(f"[龙爪 轨B · 只报不写] {ex} 观察终止线触发：{'；'.join(reason)}（nav={last:.2f}）。"
                       "按裁决123 只报不写：未写 STOPPED.json / state / ledger / daily.md，"
                       "是否封档请天时/老大裁定；不自恢复。")
        return True
    log(f"[stopline] 轨B 正常：nav={last:.2f} 累计{ret:+.2%} MDD={mdd:.2%}")
    return False


def main():
    ex = date.today().strftime("%Y%m%d")
    if "--date" in sys.argv:
        ex = sys.argv[sys.argv.index("--date") + 1]
    dry = "--dry" in sys.argv
    report_only = "--report-only" in sys.argv
    mode = "--report-only" if report_only else ("--dry" if dry else "")
    log(f"===== 轨B 每日核对 {ex}{mode} =====")
    if not dry and not report_only:
        ensure_b_header()
    st = json.load(open(pe.STATE, encoding="utf-8"))
    if str(st.get("updated")) != ex:
        log(f"轨B state.updated={st.get('updated')}≠{ex}，今日未收盘更新（非交易日/未跑），跳过")
    else:
        try:
            if report_only:
                probs = check_three_readonly(ex)
                log(f"轨B 三件一致 {'OK' if not probs else 'INCONSISTENT: ' + '; '.join(probs)}")
                if probs:
                    notify_tianshi(f"[龙爪 轨B · 只报不写] {ex} 三件不一致（INCONSISTENT）："
                                   + "；".join(probs)
                                   + "（只报不写：未写 daily.md / state / ledger）")
            else:
                probs = pe.check_three(ex)
                log(f"轨B 三件一致 {'OK' if not probs else 'INCONSISTENT: ' + '; '.join(probs)}")
        except Exception as e:
            log(f"轨B check_three 异常 {type(e).__name__}: {e}")
            notify_tianshi(f"[龙爪 轨B] {ex} 三件一致核对异常：{type(e).__name__}: {str(e)[:200]}")
    if report_only:
        check_b_report_only(ex)
    else:
        check_b_termination(ex, dry=dry)
    log("===== 轨B 每日核对结束 =====")
    return 0


if __name__ == "__main__":
    sys.exit(main())
