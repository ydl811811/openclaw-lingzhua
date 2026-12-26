#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天时模拟实盘 · 次日回填（执行：灵爪；裁决-20261216-032 + 附条件 C1）

把「昨日计划单」用**执行日真实开盘价 × (1+5bp)** 成交，扣费、更新持仓与现金、追加台账。
股数不变（E-LIVE-EXEC-02）。执行日休市/停牌/涨停买不到 → 如实记 unfilled。

C1 三项（裁决 032 附条件，12-18 09:00 前）：
  (a) 开盘价 > 信号收盘 × 1.07 → unfilled|gap>7%（股数不动，照引擎 E-LIVE-GAP-01）
  (b) 开盘即涨停/一字板（主板10% / 创业板科创20% / ST5% / 北交所30%）→ unfilled|涨停（E-LIVE-LIMIT-01）
  (c) 每次运行先打印自身 sha256，与登记值 6b94801d8400 比对，不符即停跑报天时
      （改后新登记值见本次回执；比对基准由 SELF_SHA_EXPECTED 常量给出）

C3（裁决-20261217-039 附条件，12-18 16:10 前）：回填件补 SOP §4 两字段——
  · pnl_today = 收盘净值 − 起始净值（含当日费用），见回填件「当日盈亏」行；
  · close_exec = 全部持仓的执行日收盘价，见回填件「持仓盯市」逐行。
  只加输出字段，不动成交语义、不改费用、不改台账 schema。

LZ3-①（天时 12-17 复盘三处要改）：台账回填规则由「追加成交新行」改为「**改原待成交行、不新增行**」。
  同一笔计划单（code + 信号日）只占一行：回填时把原 `待成交|计划单` 行的
  price/amount/fee/cash_after/close_exec/equity/note 就地补全，note 保留原计划锚点并追加
  `→已成交|...`。未找到原待成交行（历史遗留/手工账）才回退追加，并显式告警。
  state.json 本就正确，本改动不碰 state 计算逻辑。

用法：
  python3 scripts/paper_fill.py                 # 自动：信号日=上一个交易日，执行日=今天
  python3 scripts/paper_fill.py --signal 20261215 --exec 20261216
  python3 scripts/paper_fill.py --dry           # 只算不写
"""
import argparse, glob, json, os, sys, time
from datetime import date, timedelta as td
import shutil
import hashlib

WS = "/vol2/YDL/.openclaw/workspace"
EV = f"{WS}/a_stock_plan/backtest/r8c_evidence"
LIVE = f"{WS}/a_stock_plan/live"
DATA = f"{LIVE}/live_data"
PAPER = f"{LIVE}/paper"
CACHE = f"{WS}/cache_live"
SHARE = f"{WS}/sharebox"
SLIP = 0.0005
_BAK_TS = ""

# C1(c)：登记值放外部文件（自引用悖论：写进脚本本身会改变脚本 sha）。
# 登记处 = {PAPER}/script_sha_registry.json；改脚本必须同步改登记文件并重跑比对。
GAP_LIMIT = 0.07                # C1(a)：开盘 > 信号收盘×1.07 不买
# 裁决061 ③（老大 2026-12-20 拍板）：开盘跳空把单票顶破上限时**减股**，不是弃单。
# 风控守的是「单票占总资产 ≤ 上限」这条线，不是「这只票不买」——
# 跳空高开本身就是信号强的表现，一律弃单会系统性丢掉最强的那批票，前向成绩被选择偏差污染。
# 裁决110（董事长 12-21 定）：单票上限 12.5% → 30%（15,000 元）；废止 109 的 over_cap，一手≤30% 即等于上限。
SINGLE_STOCK_CAP = 0.30         # 单票占总资产上限（30%，15,000 元；裁决110）


def registered_sha():
    """读取本脚本的登记 sha256（前12位）；缺失/损坏 → None（停跑）。"""
    fp = f"{PAPER}/script_sha_registry.json"
    try:
        reg = json.load(open(fp, encoding="utf-8"))
        return str(reg.get("paper_fill.py", "")).lower()[:12] or None
    except Exception:
        return None


def self_sha():
    """C1(c)：返回本文件 sha256 前 12 位。"""
    h = hashlib.sha256()
    with open(os.path.abspath(__file__), "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def limit_up_pct(code, name=""):
    """C1(b)：按板块返回涨停幅度。主板10% / 创业板科创20% / ST5% / 北交所30%。"""
    c = code.split(".")[0]
    if (name or "").upper().startswith(("ST", "*ST")):
        return 0.05
    if c.startswith(("300", "301")):      # 创业板
        return 0.20
    if c.startswith("688"):               # 科创板
        return 0.20
    if c.startswith(("43", "83", "87", "92")):  # 北交所
        return 0.30
    return 0.10                            # 主板（沪 60 / 深 00）

sys.path.insert(0, EV)
import engine_immutable as E  # noqa: E402  成本口径与引擎同源


def cap_reduce_shares(shares, px, equity_before):
    """裁决061 ③：开盘跳空把单票顶破上限时的减股计算（上限裁决110 改为 30%）。

    规则（钉死，不可改）：
      若 开盘价(含滑点) × 计划股数 > 30% × 成交前总资产，则
        股数 = floor(0.30 × 成交前总资产 / 成交价 / 100) × 100   # 向下取整到整手
      减到 0 手才弃单，记 unfilled|跳空破顶不足一手。

    返回 (实际股数, 是否减股, 减股前金额, 上限金额)。
    equity_before = 成交前总资产（现金 + 持仓按 last_px 盯市，与本脚本 equity_before 同口径）。
    """
    cap_amt = SINGLE_STOCK_CAP * equity_before
    plan_amt = shares * px
    if plan_amt <= cap_amt:
        return shares, False, plan_amt, cap_amt
    reduced = int((cap_amt / px) // 100 * 100)
    return reduced, True, plan_amt, cap_amt


def load_day(exec_date):
    fp = f"{CACHE}/daily_{exec_date}.json"
    if not os.path.exists(fp):
        return None
    rows = json.load(open(fp, encoding="utf-8"))
    return {r["ts_code"]: r for r in rows}


LEDGER_COLS = "date,code,name,side,shares,price,amount,fee,cash_after,close_exec,equity,note".split(",")


def plan_sig_in_note(note):
    """从台账 note 的 `信号日YYYYMMDD` 取信号日（CSV 逗号安全）。"""
    import re
    m = re.search(r"信号日(\d{8})", note or "")
    return m.group(1) if m else ""


def find_pending_idx(lines, code, sig):
    """找原待成交行：code 匹配 + note 信号日匹配 + note 含'待成交'。

    不能靠 date 列匹配：台账 date=执行日(T+1)，而待成交行写入时用的是信号日，
    二者不同（如 000819 待成交行 date=20261216=信号日，成交日=20261217）。

    裁决048§一.1 写路径 bug 修复：原待成交行 note 含未转义逗号（如
    `计划单(信号日20261217,price_mode=signal_close)`），直接 split(',') 会把行拆成
    14 列、note 从第 11 列错位到第 12 列，导致本函数匹配失败、回退追加重复记账。
    修复：note 是最后一列，用 maxsplit 或重组，把索引 11 及之后并回 note。
    只读修复，不改台账 schema、不改成交/费用/state 写回语义。
    """
    for i, ln in enumerate(lines):
        parts = ln.split(",")
        if len(parts) < len(LEDGER_COLS):
            continue
        # note 为末列：前 11 个字段 + 其余整段（含逗号）拼回 note。
        # 多出的空字段（历史行多写一个逗号）会留下前导逗号，strip 掉。
        if len(parts) > len(LEDGER_COLS):
            merged = ",".join(parts[len(LEDGER_COLS) - 1:])
            parts = parts[:len(LEDGER_COLS) - 1] + [merged.lstrip(",; ")]
        row = dict(zip(LEDGER_COLS, parts))
        if (row["code"] == code and row["side"] == "buy"
                and "待成交" in row["note"] and plan_sig_in_note(row["note"]) == sig):
            return i
    return None


def prev_trading_day(today):
    days = sorted(os.path.basename(p)[6:14] for p in glob.glob(f"{CACHE}/daily_[0-9]*.json"))
    cand = [d for d in days if d < today]
    return cand[-1] if cand else None


# ---- T+1 开盘卖出成交段（天时 2026-12-26 裁定；纯新增，buy 分支一行不改）----
# 费用四数直接读冻结引擎 E.COST / E.stamp_rate（与买入侧 E.cost_buy 同一套参数与取整，无魔法数）：
#   佣金率 E.COST['comm_rate']=0.00025（万2.5）、最低佣金 E.COST['comm_min']=5.0 元、
#   过户费 E.COST['transfer_rate']=0.00001（万0.1）、印花税 E.stamp_rate(ex)=0.0005（0.05%，卖出单边）。
# 算式：commission=max(amt*comm_rate, comm_min)；transfer_fee=amt*transfer_rate；
#       stamp_tax=amt*stamp_rate(ex)；fee=commission+transfer_fee+stamp_tax。
def _sell_next_trade_day(d):
    """只读真交易日历 a_stock_plan/live/data/calendar/trade_days.json（由 141 库 kline 生成）；
    缺文件或 sig_date 之后无交易日即 abort exit 9 并报天时，绝不退回「下一个工作日」静默兜底。"""
    cal_fp = f"{WS}/a_stock_plan/live/data/calendar/trade_days.json"
    try:
        cal = sorted({str(x) for x in json.load(open(cal_fp, encoding="utf-8"))})
    except Exception as e:
        print(f"!! [fill][calendar] 真交易日历缺失/损坏：{cal_fp}（{e}）；abort exit 9，报天时",
              flush=True)
        sys.exit(9)
    later = [x for x in cal if x > str(d)]
    if not later:
        print(f"!! [fill][calendar] sig_date={d} 之后无交易日（日历末日={cal[-1] if cal else '空'}）；"
              f"abort exit 9，报天时", flush=True)
        sys.exit(9)
    return later[0]


def execute_pending_sells(state, exec_date, names=None):
    """终止线待卖单：只执行 next_trade_day(sig_date)==exec_date 的，T+1 开盘价×(1−SLIP) 成交。
    无 bar 标 delayed 留在 pending_sells；同 (exec_date,code,sell) 已在 ledger 则幂等跳过。
    返回 (sell_ledger_lines, sell_notes, n_executed)。
    """
    mkt = load_day(exec_date) or {}
    led_fp = f"{PAPER}/ledger.csv"
    led = open(led_fp, encoding="utf-8").read().splitlines() if os.path.isfile(led_fp) else []
    done = set()
    for ln in led:
        parts = ln.split(",")
        if len(parts) >= 4 and parts[3] == "sell" and parts[0] == exec_date:
            done.add(parts[1])
    cr, cm, tr = E.COST["comm_rate"], E.COST["comm_min"], E.COST["transfer_rate"]
    sr = E.stamp_rate(exec_date)
    notes, lines, n_done = [], [], 0
    still = []
    pos = state.get("positions", [])
    cash = float(state["cash"])
    for ps in list(state.get("pending_sells") or []):
        sd = str(ps.get("sig_date") or ps.get("signal_date", ""))
        code = ps["code"]
        if _sell_next_trade_day(sd) != exec_date:
            still.append(ps)
            continue
        if code in done:
            # 无声卡死防护：ledger 已记卖但 state 持仓未减 → 不得静默清 pending，abort 9
            _p0 = next((x for x in pos if x["code"] == code), None)
            _synced = _p0 is None or int(_p0["shares"]) < int(ps.get("qty") or ps.get("shares") or 0)
            if not _synced:
                print(f"!! [fill][selfcheck] 卖单写后不一致：{code} ledger已记卖但持仓未减（无声卡死）；"
                      f"备份 {WS}/logs/backup/fill_state_{_BAK_TS}.json, "
                      f"{WS}/logs/backup/fill_ledger_{_BAK_TS}.csv", flush=True)
                sys.exit(9)
            continue                       # 幂等：同日同码已卖且 state 已同步，移除不重卖
        bar = mkt.get(code)
        if not bar or not bar.get("open") or float(bar["open"]) <= 0:
            ps["delayed"] = True
            still.append(ps)
            notes.append(f"{code} 待卖无行情/停牌，顺延（delayed）")
            continue
        p = next((x for x in pos if x["code"] == code), None)
        if p is None or int(p["shares"]) <= 0:
            continue
        qty = min(int(ps.get("qty") or ps.get("shares") or 0), int(p["shares"]))
        if qty <= 0:
            continue
        o = float(bar["open"])
        px = round(o * (1 - SLIP), 4)
        amt = qty * px
        commission = max(amt * cr, cm)
        transfer = amt * tr
        stamp = amt * sr
        fee = commission + transfer + stamp
        cash += amt - fee
        p["shares"] -= qty
        note = (f"已成交|终止线卖出|sig_date={sd}→真实开盘{o}×(1-{SLIP*1e4:.0f}bp)"
                f"|{ps.get('reason','')}|佣金{commission:.4f}+过户{transfer:.4f}+印花{stamp:.4f}")
        nm = ((names or {}).get(code.split(".")[0]) or {}).get("name", "")
        parts = [exec_date, code, nm, "sell", str(qty), str(px), str(round(amt, 2)),
                 str(round(fee, 4)), str(round(cash, 2)), str(bar.get("close") or ""),
                 "", note.replace(",", ";")]
        assert len(parts) == len(LEDGER_COLS)
        lines.append(",".join(parts))
        notes.append(f"{code} 卖出 {qty}股 @{px}（开盘{o}−{SLIP*1e4:.0f}bp，"
                     f"{ps.get('reason','')}，费{round(fee,4)}）")
        done.add(code)
        n_done += 1
    state["cash"] = round(cash, 2)
    state["positions"] = [x for x in pos if int(x["shares"]) > 0]
    state["pending_sells"] = still
    return lines, notes, n_done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--signal", default=None)
    ap.add_argument("--exec", default=None)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    # C1(c)：先打印自身 sha 并与登记值比对，不符即停跑报天时（dry 也照跑）
    _sha = self_sha()
    _reg = registered_sha()
    print(f"[fill][C1c] 自身 sha256={_sha} 登记={_reg or '缺失'}", flush=True)
    if _reg is None:
        print("!! C1c 登记文件缺失/损坏；停跑，报天时", flush=True)
        return 9
    if _sha != _reg:
        print(f"!! C1c 不符：脚本 sha {_sha} != 登记 {_reg}；停跑，报天时", flush=True)
        return 9
    ex = a.exec or date.today().strftime("%Y%m%d")
    sig = a.signal or prev_trading_day(ex)
    if not sig:
        print("!! 找不到信号日", flush=True)
        return 2
    print(f"[fill] 信号日 {sig} → 执行日 {ex}", flush=True)

    order_fp = f"{PAPER}/orders/{sig}/signal_{sig}.json"
    if not os.path.exists(order_fp):
        print(f"!! 无清单 {order_fp}", flush=True)
        return 3
    plan = json.load(open(order_fp, encoding="utf-8"))
    mkt = load_day(ex)
    if mkt is None:
        print(f"!! 执行日 {ex} 行情未就绪（非交易日或数据未到），今日不回填", flush=True)
        return 4

    st = json.load(open(f"{PAPER}/state.json", encoding="utf-8"))
    names = json.load(open(f"{DATA}/sina_basic.json", encoding="utf-8")) \
        if os.path.exists(f"{DATA}/sina_basic.json") else {}
    # 纯新增：写前备份 state/ledger，再按 T+1 开盘执行终止线待卖单；
    # 更新后的 st 由下游既有 cash/pos/equity/state 写路径自动读取，buy 分支一行不改。
    _bak_ts = time.strftime("%Y%m%d_%H%M%S")
    global _BAK_TS
    _BAK_TS = _bak_ts
    os.makedirs(f"{WS}/logs/backup", exist_ok=True)
    shutil.copy2(f"{PAPER}/state.json", f"{WS}/logs/backup/fill_state_{_bak_ts}.json")
    if os.path.isfile(f"{PAPER}/ledger.csv"):
        shutil.copy2(f"{PAPER}/ledger.csv", f"{WS}/logs/backup/fill_ledger_{_bak_ts}.csv")
    _sell_lines, _sell_notes, _n_sells = execute_pending_sells(st, ex, names)
    _sell_exec = [(ln.split(",")[1], int(ln.split(",")[4])) for ln in _sell_lines]
    _bak_state = json.load(open(f"{WS}/logs/backup/fill_state_{_bak_ts}.json", encoding="utf-8"))
    _orig_pos = {p["code"]: int(p["shares"]) for p in _bak_state.get("positions", [])}
    cash = float(st["cash"])
    pos = st.get("positions", [])
    held = {p["code"]: p for p in pos}
    # C3：起始净值（按回填前 state 的 last_px 盯市，通常为前一交易日收盘）
    equity_before = round(cash + sum(int(p["shares"]) * float(p["last_px"]) for p in pos), 2)
    rows, notes = [], []
    notes.extend(_sell_notes)
    # 终止线统一（老大 2026-12-26）：STOP_A.flag 存在则 A 轨停止新开仓，卖出照常
    skip_log = []
    stopline_hit = os.path.isfile(f"{LIVE}/STOP_A.flag")
    if stopline_hit:
        print("[stopline] STOP_A.flag 存在，A 轨停止新开仓（卖出照常）", flush=True)
        for b in plan.get("buy_plan", []):
            skip_log.append({"code": b["code"], "reason": "stopline_triggered"})
            rows.append({"code": b["code"], "status": "skip",
                         "csv": ",".join([ex, b["code"], "", "buy", str(b["shares"])]
                                         + [""] * 6 + ["skip|stopline_triggered"])})

    for b in ([] if stopline_hit else plan.get("buy_plan", [])):
        code = b["code"]
        if code in held or any(r.get("code") == code and r.get("status") == "filled" for r in rows):
            notes.append(f"{code} 已在持仓/已回填，跳过（防重复记账）")
            continue
        bar = mkt.get(code)
        if not bar or not bar.get("open"):
            rows.append({"code": code, "status": "unfilled",
                         "csv": f"{ex},{code},,buy,{b['shares']},,,,,,,,unfilled|停牌或无行情(计划价{b['exec_price']})"})
            continue
        o = float(bar["open"])
        if o <= 0:
            rows.append({"code": code, "status": "unfilled",
                         "csv": f"{ex},{code},,buy,{b['shares']},,,,,,,,unfilled|开盘价异常"})
            continue
        # C1(b)：开盘即涨停/一字板 → 买不到（E-LIVE-LIMIT-01）
        # 先判涨停：涨停开盘（10%）同时 >7% gap，须单列为「涨停」而非「gap>7%」。
        # 开盘价 >= 涨停价即判（含一字板与开盘封板后打开——开盘那一刻都买不到）。
        nm = (names.get(code.split(".")[0]) or {}).get("name", "")
        pre = float(bar.get("pre_close") or 0)
        lim = limit_up_pct(code, nm)
        limit_px = round(pre * (1 + lim), 2) if pre > 0 else 0
        if limit_px > 0 and o >= limit_px:
            rows.append({"code": code, "status": "unfilled",
                         "csv": f"{ex},{code},,buy,{b['shares']},,,,,,,,"
                                 f"unfilled|涨停(开盘{o}>=涨停价{limit_px},{lim*100:.0f}%板)"})
            notes.append(f"{code} 开盘涨停 {o}（C1b）")
            continue
        # C1(a)：开盘 > 信号收盘 × 1.07 → 不买（引擎 E-LIVE-GAP-01 同源）
        sig_close = float(b.get("ref_price") or b.get("price") or b.get("exec_price") or 0)
        if sig_close > 0 and o > sig_close * (1 + GAP_LIMIT):
            gap = (o - sig_close) / sig_close
            rows.append({"code": code, "status": "unfilled",
                         "csv": f"{ex},{code},,buy,{b['shares']},,,,,,,,"
                                 f"unfilled|gap>7%(开盘{o}>信号收盘{sig_close}×1.07,实际{gap*100:.2f}%)"})
            notes.append(f"{code} gap {gap*100:.2f}%>7%，不买（C1a）")
            continue
        px = o * (1 + SLIP)
        # 裁决061 ③：跳空破顶 → 减股（不是弃单）。减到 0 手才弃单。
        plan_shares = int(b["shares"])
        shares, cut, plan_amt, cap_amt = cap_reduce_shares(plan_shares, px, equity_before)
        if cut and shares <= 0:
            rows.append({"code": code, "status": "unfilled",
                         "csv": f"{ex},{code},,buy,{plan_shares},,,,,,,,"
                                 f"unfilled|跳空破顶不足一手(开盘{o}×{plan_shares}股>{round(cap_amt,2)}元上限；"
                                 f"可买不足1手)"})
            notes.append(f"{code} 跳空破顶减股后不足一手，弃单（裁决061 ③）")
            continue
        amt = shares * px
        cb = E.cost_buy(amt)
        fee = float(cb["total"])
        if amt + fee > cash:
            rows.append({"code": code, "status": "skip",
                         "csv": f"{ex},{code},,buy,{plan_shares},{round(px,4)},{round(amt,2)},{round(fee,4)},,,,,"
                                 f"cash_skip|现金不足(需{round(amt+fee,2)},有{round(cash,2)})"})
            continue
        cash -= amt + fee
        close = float(bar.get("close") or 0)
        pos.append({"code": code, "shares": int(shares), "cost": round(px, 4),
                    "last_px": close or round(px, 4), "stop": float(b["stop"]),
                    "entry_date": ex})
        # 裁决061 ③：减股时 note 必含三段：计划股数→实际股数、计划仓位%→实际仓位%、触发价与阈值
        if cut:
            pct_plan = plan_amt / equity_before if equity_before else 0
            pct_act = (shares * px) / equity_before if equity_before else 0
            cap_note = (f"|减股|计划{plan_shares}股→实际{shares}股"
                        f"|计划仓位{pct_plan*100:.4f}%→实际仓位{pct_act*100:.4f}%"
                        f"|触发价{px:.4f}(开盘{o}含滑点)×{plan_shares}股={round(plan_amt,2)}>"
                        f"上限{round(cap_amt,2)}(30%×{equity_before})")
        else:
            cap_note = ""
        # LZ3-①：回填改原待成交行，不新增行。
        _fill = {"price": round(px, 4), "amount": round(amt, 2), "fee": round(fee, 4),
                 "cash_after": round(cash, 2), "close_exec": close,
                 "fill_note": f"已成交|计划价{b['exec_price']}→真实开盘{o}" + cap_note}
        rows.append({"code": code, "status": "filled", "nm": nm, "shares": shares,
                     "fill": _fill, "sig": sig})
        notes.append(f"{code} {shares}股 @{round(px,4)}（开盘{o}+滑点）"
                     + (f"｜跳空破顶减股 {plan_shares}→{shares}股" if cut else ""))

    # 盯市：全部持仓按执行日收盘更新 last_px
    for p in pos:
        bar = mkt.get(p["code"])
        if bar and bar.get("close"):
            p["last_px"] = float(bar["close"])
    equity = round(cash + sum(int(p["shares"]) * float(p["last_px"]) for p in pos), 2)
    # C3：当日盈亏 = 收盘净值 − 起始净值（含当日买入费用）
    pnl_today = round(equity - equity_before, 2)

    if rows:
        # 裁决048§一.1 写路径 bug 修复：equity 原只赋给 filled[-1]，两笔成交时
        # 第一笔缺该键，ledger 就地改写读 fill["equity"] 时 KeyError 写盘崩溃。
        # 修复：每笔成交都写 equity（值同为当日收盘净值），不动成交/费用/state/schema。
        for r in rows:
            if r.get("status") == "filled":
                r["fill"]["equity"] = equity

    # 裁决110 可见性（非新闸）：最大单票占比 / 持仓只数 / 前两大合计%
    _mv = sorted((int(p["shares"]) * float(p["last_px"]) for p in pos), reverse=True)
    _max_one_w = (_mv[0] / equity * 100) if _mv and equity else 0.0
    _top2_w = (sum(_mv[:2]) / equity * 100) if _mv and equity else 0.0

    rep = [f"# 天时模拟实盘 · 回填 {ex}（执行：灵爪）", "",
           '- 数据区间与类别：回放/研究区间 2024-12-02 → 2026-12-16（标「回放，非前向验证」，不可作放行依据）；2026-12-18 起每日实跑＝前向真样本（唯一可作放行依据）',
           f"- 信号日 {sig} → 执行日 {ex}（真实开盘价 + {SLIP*1e4:.0f}bp 滑点）",
           f"- 成交 {len([r for r in rows if r.get('status') == 'filled'])} 笔，"
           f"跳过/未成交 {len([r for r in rows if r.get('status') in ('unfilled', 'skip')])} 笔",
           f"- 现金 {round(cash,2)}，持仓 {len(pos)} 只，净值 **{equity}**",
           f"- 最大单票占比 **{_max_one_w:.2f}%**",
           f"- 持仓只数 {len(pos)}",
           f"- 前两大合计 **{_top2_w:.2f}%**",
           f"- 起始净值 {equity_before}，当日盈亏 pnl_today **{pnl_today}**（含当日费用）", ""]
    if skip_log:
        rep.insert(4, f"- 终止线拦截买入 {len(skip_log)} 笔（stopline_triggered；卖出照常）")
    if _n_sells:
        rep.insert(4, f"- 终止线卖出成交 {_n_sells} 笔（T+1 真实开盘×1−5bp，已追加 ledger）")
    for n in notes:
        rep.append(f"- {n}")
    # C3：全部持仓 close_exec（执行日收盘价）逐行披露
    rep += ["", "## 持仓盯市（全部持仓 close_exec）"]
    for p in pos:
        rep.append(f"- {p['code']} {p['shares']}股 close_exec={p['last_px']} cost={p['cost']} stop={p['stop']}")

    if _sell_exec:
        rep.append("- 卖出成交价=真实开盘×(1−5bp)；ledger close_exec 填当日收盘价，仅作盯市参考，不得作卖出价对账")
    if a.dry:
        print("\n".join(rep))
        print("--- rows ---")
        print("\n".join(r.get("csv", f"[fill]{r['code']}") for r in rows))
        _dry_planned = _sell_lines + [r.get("csv", "") for r in rows]
        _dry_ok = all(
            any(ln.startswith(f"{ex},{c},") and ",sell," in ln for ln in _dry_planned)
            and not any(x.get("code") == c for x in (st.get("pending_sells") or []))
            and (next((int(x["shares"]) for x in pos if x["code"] == c), 0) < _orig_pos.get(c, 0))
            for c, _ in _sell_exec)
        print(f"[fill][selfcheck] --dry would-execute {len(_sell_exec)} 笔，自检结构"
              f"{'可满足' if _dry_ok else '不可满足'}（ledger卖行/pending移除/持仓已减）", flush=True)
        return 0

    # LZ3-①：就地改写原待成交行；找不到原行才回退追加并告警。
    led_path = f"{PAPER}/ledger.csv"
    led_lines = open(led_path, encoding="utf-8").read().splitlines() if os.path.exists(led_path) else []
    for item in rows:
        if item.get("status") != "filled":
            # 未成交/现金不足行仍按回退追加写回（保留原行为，不参与改原行）
            # 裁决063：写台账前校验列数 —— 该行 split(',') 不等于 12 时，
            # 把 note 段（第 12 列起）里的英文逗号换成 ';' 再写，
            # 杜绝裸逗号把一行切成 13/14 列（与 filled 路径 parts[11].replace(",", ";") 同款做法）。
            _csv = item["csv"]
            if len(_csv.split(",")) != len(LEDGER_COLS):
                _parts = _csv.split(",")
                _note = ",".join(_parts[len(LEDGER_COLS) - 1:])
                _parts = _parts[:len(LEDGER_COLS) - 1] + [_note.replace(",", ";")]
                _csv = ",".join(_parts)
                print(f"[fill][裁决063] {item.get('code')} 未成交行列数异常，已转义为{len(LEDGER_COLS)}列", flush=True)
            led_lines.append(_csv)
            continue
        code, nm, shares, fill, sig = (item[k] for k in ("code", "nm", "shares", "fill", "sig"))
        idx = find_pending_idx(led_lines, code, sig)
        if idx is not None:
            parts = led_lines[idx].split(",")
            # 裁决048§一.1 写路径 bug 修复：原待成交行 note 含逗号致拆列错位，
            # 读写两侧都要把「索引 11 及之后」并回 note，再按 12 列字段写回。
            if len(parts) > len(LEDGER_COLS):
                merged = ",".join(parts[len(LEDGER_COLS) - 1:])
                parts = parts[:len(LEDGER_COLS) - 1] + [merged.lstrip(",; ")]
            while len(parts) < len(LEDGER_COLS):
                parts.append("")
            parts[0] = ex  # date 回填为执行日（T+1），与成交语义一致
            parts[5] = str(fill["price"])
            parts[6] = str(fill["amount"])
            parts[7] = str(fill["fee"])
            parts[8] = str(fill["cash_after"])
            parts[9] = str(fill["close_exec"])
            parts[10] = str(fill["equity"])
            # note：去掉「待成交」标记、保留原计划锚点，再接「已成交|...」
            old_note = parts[11].replace("待成交|", "").replace("待成交", "")
            # note 内逗号→分号转义（bug2 根治：避免下次 split 再拆列）
            new_note = (old_note + "→" + fill["fill_note"]) if old_note else fill["fill_note"]
            parts[11] = new_note.replace(",", ";")
            led_lines[idx] = ",".join(parts)
            print(f"[fill][LZ3-①] {code} 就地改写原待成交行(line {idx+1})，未新增行", flush=True)
        else:
            print(f"[fill][LZ3-①] ⚠ {code} 未找到信号日{sig}的原待成交行，回退追加（请核查账本）", flush=True)
            led_lines.append(",".join([ex, code, nm, "buy", str(shares), str(fill["price"]),
                                        str(fill["amount"]), str(fill["fee"]), str(fill["cash_after"]),
                                        str(fill["close_exec"]), str(fill["equity"]), fill["fill_note"]]))
    with open(led_path, "w", encoding="utf-8") as f:
        f.write("\n".join(led_lines) + "\n")
    st["cash"] = round(cash, 2)
    st["positions"] = pos
    st["updated"] = ex
    st["nav"] = equity
    if _sell_lines:
        with open(led_path, "a", encoding="utf-8") as f:
            f.write("\n".join(_sell_lines) + "\n")
        print(f"[fill][sell] T+1 开盘卖出成交 {_n_sells} 笔，已追加 ledger", flush=True)
    tmp = f"{PAPER}/state.json.tmp"
    json.dump(st, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, f"{PAPER}/state.json")
    os.makedirs(f"{PAPER}/fills", exist_ok=True)
    open(f"{PAPER}/fills/fill_{ex}.md", "w", encoding="utf-8").write("\n".join(rep))
    os.system(f"cp {PAPER}/fills/fill_{ex}.md {SHARE}/lingzhua_tianshi_天时模拟实盘_回填_{ex}_{time.strftime('%H%M')}.md")
    # 纯新增：写后自检（防「ledger 已 append、state 未写成」无声卡死）；
    # 以 fills/sell_<ex>.json 记录本次及此前同日卖单码，重跑亦核验 ledger 行未被删。
    _sc_path = f"{PAPER}/fills/sell_{ex}.json"
    _sc_rec = json.load(open(_sc_path, encoding="utf-8")) if os.path.isfile(_sc_path) else {}
    for c, q in _sell_exec:
        _sc_rec[c] = {"qty": q, "orig_shares": _orig_pos.get(c, 0)}
    if _sc_rec:
        _cur_st = json.load(open(f"{PAPER}/state.json", encoding="utf-8"))
        _cur_led = open(led_path, encoding="utf-8").read().splitlines()
        _bad, _ok = [], 0
        for c, rec in _sc_rec.items():
            _a = any((ln.split(",")[0] == ex and ln.split(",")[1] == c
                      and len(ln.split(",")) >= 4 and ln.split(",")[3] == "sell") for ln in _cur_led)
            _b = not any(x.get("code") == c for x in (_cur_st.get("pending_sells") or []))
            _p = next((x for x in _cur_st.get("positions", []) if x["code"] == c), None)
            _c = (_p is None) or (int(_p["shares"]) < int(rec["orig_shares"]))
            if _a and _b and _c:
                _ok += 1
            else:
                _w = []
                if not _a: _w.append("ledger缺卖行")
                if not _b: _w.append("pending_sells仍存该码")
                if not _c: _w.append("持仓股数未减")
                _bad.append(f"{c} {'/'.join(_w)}")
        if _bad:
            print(f"!! [fill][selfcheck] 卖单写后不一致：{'; '.join(_bad)}", flush=True)
            print(f"   备份：{WS}/logs/backup/fill_state_{_bak_ts}.json, "
                  f"{WS}/logs/backup/fill_ledger_{_bak_ts}.csv", flush=True)
            return 9
        json.dump(_sc_rec, open(_sc_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"[fill][selfcheck] {_ok}/{len(_sc_rec)} 一致", flush=True)
    print("\n".join(rep), flush=True)
    print("[done] 台账/状态已更新", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
