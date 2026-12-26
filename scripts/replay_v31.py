#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""条件单 v3.1 支线 · 5 分钟采样回放器（执行：灵爪；裁决-20261216-037）

纸面支线回放器：读 paper_cond/minute/YYYYMMDD/<code>.csv 的 5 分钟采样点，
按裁决 034 v1.1 / 036 / 037 写死的判定链复算「是否触发 / 成交价」，任何人同文件必得同结果。

硬口径（裁决-037，sha12 4facfc76df83）：
  - 采样网格写死 47 点：上午 09:35–11:30(24) + 下午 13:05–14:55(23)。
  - 启动断言：网格长度 != 47 直接 abort（不许静默跑）；同时逐点核对端点/唯一性。
  - report 必须列「采样点数 47 / 触发 N / 未触发 M / cash_skip / 闸门拒单」，三数逐日可复算。
  - 触发只看采样点价：某点 price <= 触发价即触发，取首个满足点；点间瞬时触及不计、不补判。
  - 成交价 = 触发采样点价 × (1+5bp)，硬上限 <= 触发价×(1+5bp)。
  - 窗口 0930–1457；09:30–09:34、13:00、15:00 后一律不参与；无 bar 记 NO_DATA 跳过。
  - 闸门继承 paper_fill C1(a) gap>7% / C1(b) 涨停 / 停牌；现金不足记 cash_skip，不缩股数。
  - 股数锁在信号日收盘（E-LIVE-EXEC-02），盘中不重算。

纪律：仅读支线 CSV + 只读主线参考数据；不写主线 paper/ 任何文件，不改引擎/主表/口径。
裁决-20261217-045（盘后假bar）：CSV/JSON 读后二次过滤 HHMM≤1459；判定 bar 数必须 ∈[235,245]，
     越界 abort 并打印实际首末/根数。1500 单列不入判定、1501+ 早被采集端丢弃。
     12-17 四份旧文件（267根）不追改，回放时过滤即可。日报加「bar数/首末/剔除数」。

用法：
  python3 scripts/replay_v31.py --date 20261217 --plan <signal.json> --verify   # 仅校验网格（不读数据）
  python3 scripts/replay_v31.py --date 20261217 --plan <signal.json> --dry      # 只算不写
  python3 scripts/replay_v31.py --date 20261217 --plan <signal.json>            # 落 report 到支线
"""
import argparse, glob, hashlib, json, os, sys

WS = "/vol2/YDL/.openclaw/workspace"
LIVE = f"{WS}/a_stock_plan/live"
COND = f"{LIVE}/paper_cond"
MINUTE = f"{COND}/minute"
SHARE = f"{WS}/sharebox"
SLIP = 0.0005
GAP_LIMIT = 0.07

# ---- 裁决-037 写死的 47 点采样网格（唯一口径） ----
AM_START, AM_END = "0935", "1130"   # 24 点
PM_START, PM_END = "1305", "1455"   # 23 点
EXPECTED_POINTS = 47
AM_COUNT, PM_COUNT = 24, 23
WINDOW_START, WINDOW_END = "0930", "1457"   # 触发窗口（D1）


def _hm(s):
    return int(s[:2]) * 60 + int(s[2:])


def build_grid():
    """按写死端点生成 5 分钟网格点（HHMM 字符串，升序）。"""
    def seg(a, b):
        return [f"{m//60:02d}{m%60:02d}" for m in range(_hm(a), _hm(b) + 1, 5)]
    return seg(AM_START, AM_END) + seg(PM_START, PM_END)


def assert_grid():
    """启动断言：网格长度 != 47 / 段数不对 / 端点不符 / 有重复 → 直接 abort。"""
    grid = build_grid()
    errs = []
    if len(grid) != EXPECTED_POINTS:
        errs.append(f"网格长度 {len(grid)} != {EXPECTED_POINTS}")
    if len(grid[:AM_COUNT]) != AM_COUNT or grid[0] != AM_START or grid[AM_COUNT - 1] != AM_END:
        errs.append(f"上午段非 {AM_COUNT} 点或端点不符 {grid[0]}..{grid[AM_COUNT-1]}")
    pm = grid[AM_COUNT:]
    if len(pm) != PM_COUNT or (pm and (pm[0] != PM_START or pm[-1] != PM_END)):
        errs.append(f"下午段非 {PM_COUNT} 点或端点不符")
    if len(set(grid)) != len(grid):
        errs.append("网格存在重复点")
    if errs:
        print("!! 47 点网格断言失败：" + "；".join(errs), flush=True)
        print("   abort（裁决-037：长度 ≠ 47 直接 abort，不许静默跑）", flush=True)
        sys.exit(9)
    return grid


def self_sha():
    h = hashlib.sha256()
    with open(os.path.abspath(__file__), "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def load_csv(date, code):
    """读支线 5 分钟 CSV；返回 {sample_time(HHMM): (price, volume, source)}；缺文件 None。
    裁决-045：读后二次过滤 HHMM≤1459（1500/1501+ 一律不入判定）；越界行剔除计数。"""
    c = code.split(".")[0]
    fp = f"{MINUTE}/{date}/{c}.csv"
    if not os.path.exists(fp):
        return None
    out = {}
    removed = 0
    with open(fp, encoding="utf-8") as f:
        header = f.readline().strip().split(",")
        if header[:4] != ["sample_time", "price", "volume", "source"]:
            print(f"!! {fp} schema 不符（期望 sample_time,price,volume,source）", flush=True)
            sys.exit(8)
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split(",")
            t = parts[0].strip()[:4]
            if t > "1459":
                removed += 1
                continue        # 裁决-045：1500/盘后假bar二次过滤，不入判定
            if t not in GRID:
                continue       # 网格外的点不参与判定（含 093000 / 130000）
            if parts[1].strip().upper() in ("", "NO_DATA", "NA", "NAN"):
                out[t] = None  # NO_DATA：不参与判定、不补判
                continue
            out[t] = (float(parts[1]), parts[2] if len(parts) > 2 else "", parts[3] if len(parts) > 3 else "")
    out["__removed__"] = removed   # 仅统计，replay_one 只读网格键
    return out


def read_minute_bars(date, code):
    """裁决-045 回放器双保险：读原始 JSON 审计副本，二次过滤 HHMM≤1459，
    断言判定 bar 数 ∈[235,245]；越界 abort 并打印实际首末/根数。
    12-17 四份旧文件（267根）由本函数过滤后使用，不追改文件。
    返回 (kept_bars, audit) 或 None（文件缺失）。"""
    c = code.split(".")[0]
    fp = f"{WS}/cache_live/minute/{date}/{c}.json"
    if not os.path.exists(fp):
        return None
    j = json.load(open(fp, encoding="utf-8"))
    raw = j.get("bars", [])
    kept = [b for b in raw if (b.split()[0][:4] if b.split() else "") <= "1459"]
    times = [b.split()[0][:4] for b in kept if b.split()]
    first = times[0] if times else "-"
    last = times[-1] if times else "-"
    removed = len(raw) - len(kept)
    audit = {"bar_count": len(kept), "first": first, "last": last,
             "removed": removed, "raw_count": len(raw),
             "file": os.path.relpath(fp, WS)}
    if not (235 <= len(kept) <= 245):
        print(f"!! 裁决-045 bar 数越界：{fp} 判定={len(kept)} 首末={first}-{last} "
              f"原始={len(raw)} 剔除={removed}，要求 [235,245] → abort", flush=True)
        sys.exit(9)
    return kept, audit


def limit_up_pct(code, name=""):
    c = code.split(".")[0]
    if (name or "").upper().startswith(("ST", "*ST")):
        return 0.05
    if c.startswith(("300", "301")):
        return 0.20
    if c.startswith("688"):
        return 0.20
    if c.startswith(("43", "83", "87", "92")):
        return 0.30
    return 0.10


def replay_one(b, bars, cash, names, day_close):
    """按 47 点网格回放单个计划买单，返回 (row_notes, cash_delta, outcome, detail)。
    detail: filled 时含账本明细（含裁决043成交价锚定的 stop_actual）；否则 None。"""
    code = b["code"]
    shares = int(b["shares"])
    trig = float(b.get("exec_price") or b.get("ref_price") or b.get("price") or 0)
    pre = float(b.get("ref_price") or b.get("price") or 0)
    nm = (names.get(code.split(".")[0]) or {}).get("name", "")
    if bars is None:
        return f"{code} 无 5 分钟 CSV（当日未落盘）", 0, "no_data", None
    # 闸门 C1(b) 涨停：任一采样点价 >= 涨停价视为当日涨停不可买（纸面口径）
    lim = limit_up_pct(code, nm)
    limit_px = round(pre * (1 + lim), 2) if pre > 0 else 0
    # C1(a) gap>7%：首个有效采样价 > 信号收盘×1.07 → 不买
    for t in GRID:                      # 网格已升序，取首个有效点判 gap
        v = bars.get(t)
        if v is None:
            continue
        px0 = v[0]
        if limit_px > 0 and px0 >= limit_px:
            return f"{code} 涨停(采样{px0}>=涨停价{limit_px})，闸门拒单", 0, "limit", None
        if pre > 0 and px0 > pre * (1 + GAP_LIMIT):
            return f"{code} gap>7%(采样{px0}>信号收盘{pre}×1.07)，闸门拒单", 0, "gap", None
        break
    # 触发判定：首个 price <= 触发价 的采样点；点间瞬时不计、不补判
    hit = None
    for t in GRID:
        v = bars.get(t)
        if v is None:
            continue
        if v[0] <= trig:
            hit = (t, v[0])
            break
    if hit is None:
        return f"{code} 未触及触发价 {trig}（47 点采样价均 > 触发价）", 0, "unfilled", None
    t, px = hit
    fill = min(px * (1 + SLIP), trig * (1 + SLIP))   # 硬上限 <= 触发价+5bp
    amt = shares * fill
    fee = shares * fill * 0.00005 + 5.0             # 佣金万0.5、5元起（纸面近似）
    if amt + fee > cash:
        return f"{code} cash_skip(需{round(amt+fee,2)},有{round(cash,2)})，不缩股数", 0, "cash_skip", None
    cash -= amt + fee
    # 裁决043§一：止损按真实成交价锚定 d=(ref-stop_plan)/ref；stop_actual=成交价×(1-d)
    stop_plan = float(b.get("stop") or 0)
    d = (pre - stop_plan) / pre if pre > 0 else 0.0
    stop_actual = round(fill * (1 - d), 4) if stop_plan > 0 else 0.0
    detail = {"code": code, "shares": shares, "fill": round(fill, 4), "fee": round(fee, 4),
              "stop_plan": stop_plan, "stop_actual": stop_actual, "d": round(d, 6),
              "trigger_time": t, "sample_px": px, "trigger_price": trig}
    return (f"{code} 触发@{t} 采样价{px}→成交{fill:.4f} 费{fee:.4f} {shares}股 "
            f"止损{stop_plan}→{stop_actual}(d={d:.4%})",
            -(amt + fee), "filled", detail)


def main():
    global GRID
    GRID = assert_grid()                 # 启动断言：长度不对直接 abort
    sha = self_sha()
    print(f"[replay_v31] 自身 sha256={sha} 网格={len(GRID)}点 "
          f"(上午{AM_COUNT} {AM_START}-{AM_END} / 下午{PM_COUNT} {PM_START}-{PM_END})", flush=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True, help="执行日 YYYYMMDD")
    ap.add_argument("--plan", default=None, help="计划单 signal json（含 buy_plan）")
    ap.add_argument("--dry", action="store_true", help="只算不写（默认即只读，保留兼容）")
    ap.add_argument("--commit", action="store_true", help="正式记账：写支线 state.json/ledger.csv/report")
    ap.add_argument("--force", action="store_true", help="允许对已记账日期重复commit（默认拒绝，防双记）")
    ap.add_argument("--verify", action="store_true", help="仅校验网格/CSV 存在性，不回放")
    a = ap.parse_args()

    names = {}
    nb = f"{LIVE}/live_data/sina_basic.json"
    if os.path.exists(nb):
        try:
            names = json.load(open(nb, encoding="utf-8"))
        except Exception:
            pass

    if a.verify:
        print(f"[verify] 47 点网格 OK；sha {sha}", flush=True)
        return 0

    if not a.plan or not os.path.exists(a.plan):
        print(f"!! 无计划单 {a.plan}；--verify 可只校验网格", flush=True)
        return 3
    plan = json.load(open(a.plan, encoding="utf-8"))
    # 硬约束（天时 msg_276a5586e4f9）：exec_price/股数只许从盘前锁定的 cond_plan.json 取；
    # 文件不存在 → abort（非零），禁止事后补生成。signal 的 buy_plan 只作兜底校验字段来源。
    cp = f"{COND}/orders/{a.date}/cond_plan.json"
    if not os.path.exists(cp):
        print(f"!! 盘前条件单不存在：{cp}；abort（禁止事后补生成触发价/股数）", flush=True)
        return 8
    cond = json.load(open(cp, encoding="utf-8"))
    # 闸（天时 msg_71255ba5a719 c）：重算 signal 文件 sha12，与 cond_plan.signal_sha12 比对，
    # 不一致就 abort，防「先落单、事后改信号再回放」。
    sig_fp = cond.get("signal_file") or a.plan
    if os.path.exists(sig_fp):
        _nowsha = hashlib.sha256(open(sig_fp, "rb").read()).hexdigest()[:12]
        if _nowsha != cond.get("signal_sha12"):
            print(f"!! 信号文件在落单后被改动：现 sha12={_nowsha} ≠ cond_plan.signal_sha12={cond.get('signal_sha12')}；abort", flush=True)
            return 10
    locked = {o["code"]: o for o in cond.get("orders", [])}
    buys = plan.get("buy_plan", [])
    for b in buys:
        o = locked.get(b["code"])
        if not o:
            print(f"!! cond_plan.json 缺 {b['code']} 的盘前锁定单；abort", flush=True)
            return 8
        b["exec_price"] = o["exec_price"]     # 触发价只从盘前文件取
        b["shares"] = o["shares"]             # 股数只从盘前文件取
        b["ref_price"] = o["ref_price"]
        b["stop"] = o["stop"]
    _cph = hashlib.sha256(open(cp, "rb").read()).hexdigest()[:12]
    print(f"[replay] 盘前锁定 cond_plan.json sha12={_cph} orders={len(locked)}（触发价/股数只读此文件）", flush=True)
    # 支线 state：只读现金起点（未建则用主线 state 的现金作纸面起点，不写主线）
    st_fp = f"{COND}/state.json"
    cash = json.load(open(st_fp, encoding="utf-8"))["cash"] if os.path.exists(st_fp) \
        else json.load(open(f"{LIVE}/paper/state.json", encoding="utf-8"))["cash"]

    notes = []
    details = []
    bar_audit = []          # 裁决-045：日报「bar数/首末/剔除数」
    seen_raw = set()
    cnt = {"filled": 0, "unfilled": 0, "cash_skip": 0, "gap": 0, "limit": 0, "no_data": 0}
    for b in buys:
        bars = load_csv(a.date, b["code"])
        rawbars = read_minute_bars(a.date, b["code"])   # 裁决-045 双保险：过滤+断言，越界直接 abort
        if rawbars and b["code"] not in seen_raw:
            _, aud = rawbars
            bar_audit.append(f"{b['code']} 判定bar={aud['bar_count']} 首末={aud['first']}-{aud['last']} "
                             f"剔除={aud['removed']}(原始{aud['raw_count']})")
            seen_raw.add(b["code"])
        if bars is not None:
            bars = {k: v for k, v in bars.items() if k != "__removed__"}  # 统计键不进判定
        note, delta, outcome, detail = replay_one(b, bars, cash, names, None)
        cash += delta
        cnt[outcome] = cnt.get(outcome, 0) + 1
        notes.append(note)
        if detail:
            details.append(detail)

    sampled = len(GRID)                      # 47，恒定
    triggered = cnt["filled"]
    untriggered = cnt["unfilled"] + cnt["cash_skip"] + cnt["gap"] + cnt["limit"] + cnt["no_data"]
    rep = [f"# v3.1 纸面支线日报 {a.date}（灵爪 · 裁决-037/043/044）", "",
           "- 数据区间与类别：回放/研究区间 2024-12-02 → 2026-12-16（标「回放，非前向验证」，不可作放行依据）；2026-12-18 起每日实跑＝前向真样本（唯一可作放行依据）", "",
           "采样口径：按 5 分钟采样（47 点/日）；判定只看采样价，间隔内瞬时触及不计、不补判。",
           "分时 bar（裁决-045）：" + ("；".join(bar_audit) if bar_audit else "无支线标的原始JSON"),
           f"采样点数 {sampled} / 触发 {triggered} / 未触发 {untriggered}"
           f"（未触及 {cnt['unfilled']} · cash_skip {cnt['cash_skip']} · 闸门拒单 {cnt['gap']+cnt['limit']} · 无数据 {cnt['no_data']}）",
           f"脚本 sha12 {sha}；网格 上午{AM_COUNT}+下午{PM_COUNT}={len(GRID)}（断言通过）", "",
           "逐笔：" ]
    rep += [f"- {n}" for n in notes]

    if not a.commit:
        print("\n".join(rep), flush=True)
        print("[dry-only] 未写任何账本；正式记账加 --commit", flush=True)
        return 0
    os.makedirs(f"{COND}/report", exist_ok=True)
    fp = f"{COND}/report/replay_{a.date}.md"
    if os.path.exists(fp) and not a.force:
        print(f"!! {a.date} 已记账({fp})，拒绝重复；如需覆盖加 --force", flush=True)
        return 9
    open(fp, "w", encoding="utf-8").write("\n".join(rep) + "\n")
    ledger = f"{COND}/ledger.csv"
    if details and not os.path.exists(ledger):
        open(ledger, "w", encoding="utf-8").write("date,code,shares,fill_price,fee,stop_actual,outcome,note\n")
    if details:
        with open(ledger, "a", encoding="utf-8") as f:
            for x in details:
                f.write(f"{a.date},{x['code']},{x['shares']},{x['fill']},{x['fee']},{x['stop_actual']},filled,"
                        f"stop_plan={x['stop_plan']};d={x['d']};触发@{x['trigger_time']}采样{x['sample_px']}\n")
    stp = f"{COND}/state.json"
    st = json.load(open(stp, encoding="utf-8"))
    st["cash"] = round(cash, 2)
    for x in details:
        st["positions"].append({"code": x["code"], "shares": x["shares"],
                                "cost": x["fill"], "last_px": x["fill"],
                                "stop": x["stop_actual"], "stop_plan": x["stop_plan"],
                                "stop_actual": x["stop_actual"], "entry_date": a.date,
                                "exec_mode": "v3.1触价", "exec_date": a.date})
    st["updated"] = a.date
    # nav/inception/mode 强制补（天时 msg_28fd43c4caf2 硬要求）：算得出就必须写进去
    # 收盘价取持仓的 close（裁决057 A11/O-3 已补列），无 close 则退 last_px/cost
    def _close_of(p):
        return float(p.get("close") or p.get("last_px") or p.get("cost") or 0)
    st["nav"] = round(cash + sum(int(p["shares"]) * _close_of(p) for p in st["positions"]), 2)
    st["inception"] = st.get("inception") or st.get("created") or a.date
    st["mode"] = st.get("mode") or "v3.1触价（条件单独立纸面支线；裁决034/043）"
    with open(stp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1); f.write("\n")
    print("\n".join(rep), flush=True)
    print(f"[committed] report→{fp}; ledger+={len(details)}; state cash={cash:.2f} pos={len(st['positions'])}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
