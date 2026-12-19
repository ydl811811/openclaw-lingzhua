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
from datetime import date
import hashlib

WS = "/vol2/YDL/.openclaw/workspace"
EV = f"{WS}/a_stock_plan/backtest/r8c_evidence"
LIVE = f"{WS}/a_stock_plan/live"
DATA = f"{LIVE}/live_data"
PAPER = f"{LIVE}/paper"
CACHE = f"{WS}/cache_live"
SHARE = f"{WS}/sharebox"
SLIP = 0.0005

# C1(c)：登记值放外部文件（自引用悖论：写进脚本本身会改变脚本 sha）。
# 登记处 = {PAPER}/script_sha_registry.json；改脚本必须同步改登记文件并重跑比对。
GAP_LIMIT = 0.07                # C1(a)：开盘 > 信号收盘×1.07 不买
# 裁决061 ③（老大 2026-12-20 拍板）：开盘跳空把单票顶破 12.5% 时**减股**，不是弃单。
# 风控守的是「单票占总资产 ≤12.5%」这条线，不是「这只票不买」——
# 跳空高开本身就是信号强的表现，一律弃单会系统性丢掉最强的那批票，前向成绩被选择偏差污染。
SINGLE_STOCK_CAP = 0.125        # 单票占总资产上限（引擎 gate0 SINGLE_STOCK_CAP_RATIO 同值）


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
    """裁决061 ③：开盘跳空把单票顶破 12.5% 时的减股计算。

    规则（钉死，不可改）：
      若 开盘价(含滑点) × 计划股数 > 12.5% × 成交前总资产，则
        股数 = floor(0.125 × 成交前总资产 / 成交价 / 100) × 100   # 向下取整到整手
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
    cash = float(st["cash"])
    pos = st.get("positions", [])
    held = {p["code"]: p for p in pos}
    # C3：起始净值（按回填前 state 的 last_px 盯市，通常为前一交易日收盘）
    equity_before = round(cash + sum(int(p["shares"]) * float(p["last_px"]) for p in pos), 2)
    rows, notes = [], []

    for b in plan.get("buy_plan", []):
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
                        f"上限{round(cap_amt,2)}(12.5%×{equity_before})")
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

    rep = [f"# 天时模拟实盘 · 回填 {ex}（执行：灵爪）", "",
           '- 数据区间与类别：回放/研究区间 2024-12-02 → 2026-12-16（标「回放，非前向验证」，不可作放行依据）；2026-12-18 起每日实跑＝前向真样本（唯一可作放行依据）',
           f"- 信号日 {sig} → 执行日 {ex}（真实开盘价 + {SLIP*1e4:.0f}bp 滑点）",
           f"- 成交 {len([r for r in rows if r.get('status') == 'filled'])} 笔，"
           f"跳过/未成交 {len([r for r in rows if r.get('status') in ('unfilled', 'skip')])} 笔",
           f"- 现金 {round(cash,2)}，持仓 {len(pos)} 只，净值 **{equity}**",
           f"- 起始净值 {equity_before}，当日盈亏 pnl_today **{pnl_today}**（含当日费用）", ""]
    for n in notes:
        rep.append(f"- {n}")
    # C3：全部持仓 close_exec（执行日收盘价）逐行披露
    rep += ["", "## 持仓盯市（全部持仓 close_exec）"]
    for p in pos:
        rep.append(f"- {p['code']} {p['shares']}股 close_exec={p['last_px']} cost={p['cost']} stop={p['stop']}")

    if a.dry:
        print("\n".join(rep))
        print("--- rows ---")
        print("\n".join(r.get("csv", f"[fill]{r['code']}") for r in rows))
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
    tmp = f"{PAPER}/state.json.tmp"
    json.dump(st, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, f"{PAPER}/state.json")
    os.makedirs(f"{PAPER}/fills", exist_ok=True)
    open(f"{PAPER}/fills/fill_{ex}.md", "w", encoding="utf-8").write("\n".join(rep))
    os.system(f"cp {PAPER}/fills/fill_{ex}.md {SHARE}/lingzhua_tianshi_天时模拟实盘_回填_{ex}_{time.strftime('%H%M')}.md")
    print("\n".join(rep), flush=True)
    print("[done] 台账/状态已更新", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
