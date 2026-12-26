#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 择时纸面模拟盘 · 每日 runner（灵爪；裁决-20261220-094 任务I）

规格直接取 093 任务H 冻结规格，纸面同一套，不另改：
  标的 510300 单只；仓位 0/100%；MA200/MA60 + 3日确认 + 滞回；
  月末收盘判定、次一交易日开盘执行；周频 -8% 止损；空仓现金收益 0。
  成本：份数 floor(额/真实价/100)*100；佣金 max(0.1, 额*万0.5)；印花0过户0；滑点=份数*0.001。
  净值：TR 重建（原始价+分红再投）；空仓现金收益 0。

费率/滑点算法结构照 scripts/paper_fill.py 抄（不改 paper_fill.py 本体）；
费用参数按裁决086/093/094 的 ETF 口径（万0.5/下限0.1/免印花过户/1跳滑点）。

用法：
  python3 scripts/paper_etf_daily.py --phase open  [--exec-date 20261221] [--signal-date 20261218] [--dry]
  python3 scripts/paper_etf_daily.py --phase close [--exec-date 20261221] [--dry]
每次运行先打印自身 sha256（自证，便于回执登记）。

数据源：腾讯 ifzq.gtimg.cn 前复权日K（真实价口径，已验证 12-18 close=4.078 与同花顺快照一致）；
        同花顺 ths_etf 快照仅做最新收盘交叉核验（不一致只告警，不阻断，写 note）。

口径纪律（三问裁定 msg_a3523a32b2b6，写死不得改）：
  qfq 当日价 ≡ 真实价；历史段不可用；不得回算。
  理由：qfq 以最新日为基准，最新交易日因子=1、qfq价=真实成交价；纸面盘只记今天及以后，
  与冻件 real_open=fq2_open/F_t 在当日等价。①台账成交价以当日记录为准，日后不许用新qfq回算历史日
  （qfq随分红整体平移，回算必不一致）；②daily.md每次记当日行情指纹；③若跑2020-2023复算必须改回fq2/F_t。
"""
import argparse, hashlib, json, os, re, sys, time, urllib.request, uuid
from datetime import datetime

WS = "/vol2/YDL/.openclaw/workspace"
ROOT = f"{WS}/a_stock_plan/live/paper_etf"
SCRIPTS = f"{WS}/scripts"
LEDGER = f"{ROOT}/ledger.csv"
STATE = f"{ROOT}/state.json"
DAILY = f"{ROOT}/daily.md"
LEDGER_COLS = ("date,nav,cash,pos_shares,price_open,price_close,ma200,ma60,state,"
               "target_w,action,cost_gate,limit_miss,slip_actual,note").split(",")

# ---- 冻结参数（不许改）----
CODE = "510300"
MA_LONG, MA_SHORT, CONFIRM = 200, 60, 3
COMM_RATE = 0.00005       # 万0.5（裁决086）
COMM_MIN = 0.1
SLIP_PER_SHARE = 0.001    # 1跳/份（真实价买卖各1跳）
STOP_LOSS = -0.08
INIT_NAV = 100000.0          # 12-23 本金 5万→10万 ×2 折算后的锚点（收益自折算后起算）
INCEPTION = "20261221"

# ---- 数据源 ----
KF_URL = ("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
          "?param=sh{code},day,,,{days},qfq")


def self_sha():
    h = hashlib.sha256()
    with open(os.path.abspath(__file__), "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12], h.hexdigest()


def fetch_kline(days=300):
    """返回 [(YYYY-MM-DD, open, close), ...] 前复权真实价，按日期升序。"""
    url = KF_URL.format(code=CODE, days=days)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    node = data["data"][f"sh{CODE}"]
    rows = node.get("qfqday") or node.get("day") or []
    out = [(x[0], float(x[1]), float(x[2])) for x in rows if len(x) >= 3]
    return out


def ths_last_close():
    """同花顺 ETF 快照，返回 (price, open)，仅做交叉核验/开盘价；失败返回 (None, None)。"""
    try:
        sys.path.insert(0, SCRIPTS)
        import ths_client
        d = ths_client.ths_etf([CODE])
        q = d.get(CODE, {})
        px = float(q["price"]) if q.get("price") else None
        op = float(q["open"]) if q.get("open") else None
        return px, op
    except Exception:
        return None, None


def is_month_end(bars, d):
    """d=YYYYMMDD；判定是否为该月最后交易日（已知 bars + 日历兜底）。"""
    ds = d.replace("-", "")
    future_same_month = [b for b in bars
                         if b[0].replace("-", "") > ds
                         and b[0].replace("-", "")[:6] == ds[:6]]
    if future_same_month:
        return False
    dt = datetime.strptime(ds, "%Y%m%d").date()
    nxt = dt
    from datetime import timedelta
    while True:
        nxt += timedelta(days=1)
        if nxt.weekday() < 5:
            break
    return nxt.month != dt.month


def bar_fingerprint(bars, d):
    """当日行情指纹（qfq 当日 OHLC 的 sha12）；纪律ⓑ：daily.md 每节记之。"""
    b = next((x for x in bars if x[0].replace("-", "") == d), None)
    if not b:
        return "N/A"
    h = hashlib.sha256(f"{b[0]},{b[1]},{b[2]}".encode()).hexdigest()[:12]
    return h


def ma(closes, n, i):
    if i - n + 1 < 0:
        return None
    return sum(closes[i - n + 1:i + 1]) / n


def compute_state(bars, signal_date):
    """状态机（与冻结引擎 engine_v2.state_series 逐行同构）：收盘 vs MA200 / MA60(5日斜率)，
    3 日确认，滞回 0。初始 state=50；仅 state==100 才满仓，0/50 都空仓。
      raw=0   : close < MA200  且 MA60 <= 5日前MA60
      raw=100 : close >= MA200 且 MA60 >  5日前MA60
      raw=50  : 其余（滞回带）
    3 个连续同 raw 才切换。返回 (state, ma200, ma60, 依据dict)。
    """
    dates = [b[0] for b in bars if b[0] <= signal_date]
    closes = [b[2] for b in bars if b[0] <= signal_date]
    if len(closes) < MA_LONG + 6:
        raise RuntimeError(f"历史不足：{len(closes)} 根（需 ≥{MA_LONG+6}）")
    cur, cand, cnt = 50, None, 0
    switches = []
    last = {}
    for i in range(len(closes)):
        m200 = ma(closes, MA_LONG, i)
        m60 = ma(closes, MA_SHORT, i)
        m60p = ma(closes, MA_SHORT, i - 5) if i >= 5 else None
        if m200 is None or m60 is None or m60p is None:
            continue
        c = closes[i]
        down = m60 <= m60p
        if c < m200 and down:
            raw = 0
        elif c >= m200 and m60 > m60p:
            raw = 100
        else:
            raw = 50
        if raw == cur:
            cand, cnt = None, 0
        elif cand == raw:
            cnt += 1
            if cnt >= CONFIRM:
                switches.append((dates[i], cur, raw))
                cur, cand, cnt = raw, None, 0
        else:
            cand, cnt = raw, 1
        last = {"date": dates[i], "close": c, "ma200": round(m200, 4),
                "ma60": round(m60, 4), "ma60_prev5": round(m60p, 4),
                "ma60_down": down, "raw": raw, "cand": cand, "confirm_cnt": cnt}
    return cur, last["ma200"], last["ma60"], {"last": last, "switches": switches[-5:]}


def cost_buy(amt):
    """ETF 买入费用（裁决086）：佣金 max(0.1, 额*万0.5)，免印花过户。"""
    comm = max(COMM_MIN, amt * COMM_RATE)
    return {"commission": round(comm, 4), "stamp": 0.0, "transfer": 0.0,
            "total": round(comm, 4)}


def cost_sell(amt):
    return cost_buy(amt)


def weekly_stop_check(pos, close):
    """周频 -8% 止损检测（裁决-20261221-101②/104③）。

    按持仓成本价（含买入滑点的成交价）算浮动盈亏；任一持仓 (close-cost)/cost <= -0.08
    即触发。返回 (triggered, cost, loss_pct)。空仓恒不触发。
    note：本函数只判「是否触发」，真正卖出在次一交易日开盘 do_open() 执行。
    """
    for p in pos:
        cost = float(p.get("cost", 0))
        if cost > 0:
            loss = (close - cost) / cost
            if loss <= STOP_LOSS:
                return True, cost, loss
    return False, (float(pos[0].get("cost", 0)) if pos else 0.0), 0.0


def load_state():
    if not os.path.exists(STATE):
        raise RuntimeError(f"无 state.json：{STATE}")
    return json.load(open(STATE, encoding="utf-8"))


def save_state(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def load_ledger():
    if not os.path.exists(LEDGER):
        return []
    return open(LEDGER, encoding="utf-8").read().splitlines()


def save_ledger(lines):
    tmp = LEDGER + ".tmp"
    open(tmp, "w", encoding="utf-8").write("\n".join([l for l in lines if l.strip()]) + "\n")
    os.replace(tmp, LEDGER)


def row_for_date(lines, d):
    for i, ln in enumerate(lines):
        if ln.split(",")[0] == d:
            return i
    return None


def write_order(exec_date, obj, name):
    d = f"{ROOT}/orders/{exec_date}"
    os.makedirs(d, exist_ok=True)
    fp = f"{d}/{name}.json"
    json.dump(obj, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return fp


# ---- daily.md 固定步骤 + 三件一致核对（2026-12-21 天时令：runner 自己写、不只靠人记）----
MARKER_RE = re.compile(r"三件一致：date=(\d{8});nav=([^;]+);cash=([^;]+);"
                       r"pos_shares=([^;]+);state=([^;]+);target_w=([^;\n]+)")


def daily_marker(ex, nav, cash, shares, state, target_w):
    return (f"- 三件一致：date={ex};nav={nav};cash={cash};pos_shares={shares};"
            f"state={state};target_w={target_w}")


def upsert_daily_section(title, body_lines):
    """按标题 upsert 一节（同标题存在则替换，避免重跑重复）；其余内容不动。"""
    txt = open(DAILY, encoding="utf-8").read()
    body = list(body_lines)
    # 若调用方把标题行也放进 body（如 do_close 的 rep），先剥掉，避免双标题
    while body and (body[0].strip() == "" or body[0].strip() == f"## {title}"):
        body.pop(0)
    block = f"## {title}\n\n" + "\n".join(body) + "\n"
    pat = re.compile(rf"^## {re.escape(title)}\n.*?(?=^## |\Z)", re.M | re.S)
    if pat.search(txt):
        txt = pat.sub(lambda m: block + "\n", txt, count=1)
        txt = re.sub(r"\n{3,}", "\n\n", txt)
    else:
        txt = txt.rstrip() + "\n\n" + block
    tmp = DAILY + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(txt)
    os.replace(tmp, DAILY)


def notify_tianshi(text):
    """一致性异常时 A2A 报天时（失败只打印，不影响落盘）。"""
    try:
        cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json", encoding="utf-8"))
        tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
        mid = "lz-daily-" + uuid.uuid4().hex[:8]
        body = json.dumps({"jsonrpc": "2.0", "id": mid, "method": "message/send",
                           "params": {"message": {"role": "user",
                                                  "parts": [{"kind": "text", "text": text}],
                                                  "messageId": mid}}},
                          ensure_ascii=False).encode()
        req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body,
                                     method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + tok})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except Exception as e:
        print(f"[consistency] 报天时失败 {type(e).__name__}: {str(e)[:80]}", flush=True)
        return None


def _eq(a, b, tol=0.005):
    try:
        return abs(float(a) - float(b)) <= tol
    except Exception:
        return str(a).strip() == str(b).strip()


def append_nav_series(date, nav, note="收盘更新"):
    """幂等维护 live/paper_etf/nav_series.csv（date,nav,note）；同日已存在则更新不追加。"""
    import csv
    fp = os.path.join(os.path.dirname(STATE), "nav_series.csv")
    rows = []
    if os.path.isfile(fp):
        with open(fp, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    hit = False
    for r in rows:
        if r.get("date") == date:
            r["nav"], r["note"] = f"{nav:.2f}", note
            hit = True
    if not hit:
        rows.append({"date": date, "nav": f"{nav:.2f}", "note": note})
    rows.sort(key=lambda r: r["date"])
    with open(fp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "nav", "note"])
        w.writeheader()
        w.writerows(rows)


def check_three(ex):
    """核对 state.json / ledger.csv / daily.md 当日数值一致；不一致写 INCONSISTENT 进 daily.md 并报天时。"""
    probs = []
    st = load_state()
    if str(st.get("updated")) != ex:
        probs.append(f"state.updated={st.get('updated')}≠{ex}")
    held = sum(int(p.get("shares", 0)) for p in st.get("positions", []))
    s_nav, s_cash, s_state, s_tw = st.get("nav"), st.get("cash"), st.get("state"), st.get("target_w")

    lines = load_ledger()
    idx = row_for_date(lines, ex)
    if idx is None:
        probs.append(f"ledger 无 {ex} 行")
        l_nav = l_cash = l_sh = l_state = l_tw = None
    else:
        row = lines[idx].split(",")
        row += [""] * (len(LEDGER_COLS) - len(row))
        l_nav, l_cash, l_sh, l_state, l_tw = row[1], row[2], row[3], row[8], row[9]
        if not _eq(l_nav, s_nav):
            probs.append(f"ledger.nav={l_nav}≠state.nav={s_nav}")
        if not _eq(l_cash, s_cash):
            probs.append(f"ledger.cash={l_cash}≠state.cash={s_cash}")
        if not _eq(l_sh, held, 0):
            probs.append(f"ledger.pos_shares={l_sh}≠state持仓={held}")
        if not _eq(l_state, s_state, 0):
            probs.append(f"ledger.state={l_state}≠state.state={s_state}")
        if not _eq(l_tw, s_tw, 0):
            probs.append(f"ledger.target_w={l_tw}≠state.target_w={s_tw}")

    txt = open(DAILY, encoding="utf-8").read()
    ms = [m for m in MARKER_RE.finditer(txt) if m.group(1) == ex]
    if not ms:
        probs.append("daily.md 缺当日三件一致标记")
    else:
        m = ms[-1]
        d_nav, d_cash, d_sh, d_state, d_tw = m.group(2), m.group(3), m.group(4), m.group(5), m.group(6)
        if not _eq(d_nav, s_nav):
            probs.append(f"daily.nav={d_nav}≠state.nav={s_nav}")
        if not _eq(d_cash, s_cash):
            probs.append(f"daily.cash={d_cash}≠state.cash={s_cash}")
        if not _eq(d_sh, held, 0):
            probs.append(f"daily.pos_shares={d_sh}≠state持仓={held}")
        if not _eq(d_state, s_state, 0):
            probs.append(f"daily.state={d_state}≠state.state={s_state}")
        if not _eq(d_tw, s_tw, 0):
            probs.append(f"daily.target_w={d_tw}≠state.target_w={s_tw}")

    if probs:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"> ⚠ INCONSISTENT（{ts}）：" + "；".join(probs)
        with open(DAILY, "a", encoding="utf-8") as f:
            f.write("\n" + line + "\n")
        print(f"[consistency] INCONSISTENT {'; '.join(probs)}", flush=True)
        notify_tianshi(f"[龙爪 paper_etf] {ex} 三件不一致（INCONSISTENT）：" + "；".join(probs))
    else:
        print(f"[consistency] 三件一致 OK（nav={s_nav} cash={s_cash} shares={held} "
              f"state={s_state} target_w={s_tw}）", flush=True)
    return probs


def do_open(a, bars, st):
    """09:40 开盘动作：用 signal_date 收盘判定状态，开盘执行，落拟单+成交各一份。"""
    # 死回退已删（三问裁定 msg_a3523a32b2b6）：取不到信号日一律报错退出，绝不用写死日期跑
    if not a.signal_date:
        print("!! 无信号日（signal_date 缺失）：拒绝用默认日期，报错退出", flush=True)
        return 2
    sig = a.signal_date
    ex = a.exec_date
    state, m200, m60, reason = compute_state(bars, sig)
    target_w = 100 if state == 100 else 0  # 机器 state∈{0,50,100}；仅 100 满仓
    cash = float(st["cash"])
    pos = st.get("positions", [])
    held_shares = sum(int(p["shares"]) for p in pos)

    # 执行日开盘价（真实价）：优先当日 K 线/同花顺快照开盘，否则信号收盘代理
    bar = next((b for b in bars if b[0].replace("-", "") == ex), None)
    if bar:
        op = bar[1]
    else:
        _, snap_op = ths_last_close()
        op = snap_op or float(reason["last"]["close"])
    ls = reason["last"]

    # 月频调仓：仅月末收盘判定的信号在次一交易日开盘执行；起跑首日(20261221)为裁决094明示特例。
    first_day = (ex == INCEPTION)
    rebal = is_month_end(bars, sig)
    exec_today = first_day or rebal

    plan = {"date": ex, "signal_date": sig, "code": CODE,
            "signal": {"state": state, "target_w": target_w,
                       "close": ls["close"], "ma200": m200, "ma60": m60,
                       "ma60_down": ls["ma60_down"]},
            "plan": "买入510300整数手" if target_w == 100 else "空仓（不买入）",
            "reason": (f"12-18收盘 {ls['close']} {'>=' if ls['close']>=m200 else '<'} MA200 {m200}；"
                       f"MA60 {m60}（{'下行' if ls['ma60_down'] else '未下行'}）；"
                       f"3日确认+滞回判定 state={state}")}

    fills = []
    action = "空仓|记原因"
    slip_total = 0.0
    cost_gate = ""
    limit_miss = ""
    stop_exit = False
    # 周频 -8% 止损：上一交易日收盘触发并落 stop_pending → 今日开盘全卖（裁决-20261221-104③）
    # 优先级高于月频调仓：止损是纪律保护，不受「非月末不调仓」阻断。
    if bool(st.get("stop_pending")) and held_shares > 0:
        sell_px = round(op - SLIP_PER_SHARE, 4)   # 真实开盘价 - 1跳（卖出滑点）
        sell_shares = held_shares
        amt = round(sell_shares * sell_px, 2)
        fee = cost_sell(amt)["total"]
        slip_total = round(sell_shares * SLIP_PER_SHARE, 4)
        cash = round(cash + amt - fee, 2)
        stop_cost = float(pos[0].get("cost", 0))
        loss_pct = round((sell_px - stop_cost) / stop_cost * 100, 2) if stop_cost else 0.0
        pos = []
        stop_exit = True
        action = (f"stop_exit|止损卖出{sell_shares}股@{sell_px}"
                  f"(成本{stop_cost},开盘价{op},滑点{SLIP_PER_SHARE}/份,佣金{fee},实亏{loss_pct}%)")
        fills.append({"side": "sell", "shares": sell_shares, "price": sell_px,
                      "amount": amt, "fee": fee, "slip": slip_total,
                      "reason": "stop_loss_weekly", "cost": stop_cost,
                      "loss_pct": loss_pct})
        cost_gate = f"comm={fee}(万0.5下限0.1)"
        st["stop_pending"] = False
        target_w = 0  # 止损后实际仓位归零：state 仍是月频信号，但 target_w 记执行后真实目标
        plan["plan"] = "止损:次日开盘全卖(stop_exit)"
        plan["reason"] += "；周频-8%止损触发→次日开盘全卖、仓位归零"
    elif not exec_today:
        action = f"非月末不调仓|维持持仓{held_shares}股;state={state}"
        cost_gate = "月频:非月末"
    elif target_w == 100 and held_shares == 0:
        # 满仓买入：预算=当前净值（起点=state.start_nav，不写死数字），按真实价取整数手
        budget = cash
        buy_px = round(op + SLIP_PER_SHARE, 4)  # 真实开盘价 + 1跳（买入滑点）
        # 冻结 bpr 口径：份数 = floor(计划金额/真实价/100)*100（份数用真实价，不用含滑点价）
        shares = int(budget / op / 100) * 100
        if shares >= 100:
            amt = shares * buy_px
            fee = cost_buy(amt)["total"]
            if amt + fee <= cash:
                cash = round(cash - amt - fee, 2)
                pos = [{"code": CODE, "shares": shares,
                        "cost": round(buy_px, 4), "entry_date": ex,
                        "fee": fee}]
                slip_total = shares * SLIP_PER_SHARE
                action = f"买入{shares}股@{round(buy_px,4)}"
                fills.append({"side": "buy", "shares": shares, "price": round(buy_px, 4),
                              "amount": round(amt, 2), "fee": fee,
                              "slip": round(slip_total, 4)})
                cost_gate = f"comm={fee}(万0.5下限0.1)"
            else:
                action = f"skip|现金不足(需{round(amt+fee,2)},有{cash})"
                cost_gate = "现金不足"
        else:
            action = f"空仓|预算不足一手(buy_px={round(buy_px,4)})"
            cost_gate = "不足一手"
    elif target_w == 100 and held_shares > 0:
        action = f"维持满仓{held_shares}股|不重复买入"
    elif target_w == 0 and held_shares > 0 and exec_today:
        # 月末/首日判定空仓且持仓 → 开盘卖出全部（真实开盘价-1跳）
        sell_px = op - SLIP_PER_SHARE
        sell_shares = held_shares
        amt = sell_shares * sell_px
        fee = cost_sell(amt)["total"]
        cash = round(cash + amt - fee, 2)
        slip_total = sell_shares * SLIP_PER_SHARE
        pos = []
        action = f"卖出{sell_shares}股@{round(sell_px,4)}"
        fills.append({"side": "sell", "shares": sell_shares, "price": round(sell_px, 4),
                      "amount": round(amt, 2), "fee": fee,
                      "slip": round(slip_total, 4)})
        cost_gate = f"comm={fee}(万0.5下限0.1)"
    elif target_w == 0 and held_shares == 0:
        action = "空仓|记原因"
    else:
        action = f"维持持仓{held_shares}股|state={state}"

    nav = round(cash + sum(int(p["shares"]) * float(p.get("cost", op)) for p in pos), 2)
    obj = {"date": ex, "signal_date": sig, "plan": plan, "fills": fills,
           "action": action, "state": state, "target_w": target_w,
           "stop_exit": stop_exit,
           "cash_after": cash, "pos_shares": sum(int(p["shares"]) for p in pos)}
    final = {"date": ex, "signal_date": sig, "code": CODE,
             "signal": plan["signal"], "plan": plan["plan"], "reason": plan["reason"],
             "fills": fills, "action": action, "state": state, "target_w": target_w,
             "stop_exit": stop_exit,
             "cash_after": cash, "pos_shares": obj["pos_shares"],
             "ma200": m200, "ma60": m60, "price_open": op,
             "generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}

    if a.dry:
        print(json.dumps(final, ensure_ascii=False, indent=1))
        return 0

    pf = write_order(ex, plan, "plan")
    ff = write_order(ex, final, "fill")
    # state 更新
    st["cash"] = cash
    st["positions"] = pos
    st["state"] = state
    st["target_w"] = target_w
    st["ma200"] = m200
    st["ma60"] = m60
    st["nav"] = nav
    st["status"] = "opened"
    st["updated"] = ex
    save_state(st)
    # ledger 追加/就地写当日行
    lines = load_ledger()
    idx = row_for_date(lines, ex)
    note = f"开盘动作:{action};信号日{sig};{final['reason']}"
    row = [ex, str(nav), str(cash), str(obj["pos_shares"]), str(round(op, 4)), "",
           str(m200), str(m60), str(state), str(target_w), action, cost_gate,
           limit_miss, str(round(slip_total, 4)), note.replace(",", ";")]
    csv_line = ",".join(row)
    if idx is None:
        lines.append(csv_line)
    else:
        lines[idx] = csv_line
    save_ledger(lines)
    # daily.md 固定步骤（2026-12-21 天时令）：开盘判定当日写进人看的账本，写完核对三件一致
    held_after = sum(int(p["shares"]) for p in pos)
    mv_after = round(nav - cash, 2)
    fills_desc = "；".join(f"{f['side']} {f['shares']}股@{f['price']}" for f in fills) or "无成交"
    open_lines = [
        f"- 信号日 {sig}：收盘 {ls['close']} {'>=' if ls['close'] >= m200 else '<'} MA200 {m200}；"
        f"MA60 {m60}（{'下行' if ls['ma60_down'] else '未下行'}）；3日确认+滞回判定 state={state}，target_w={target_w}。",
        f"- 依据：{final['reason']}。",
        f"- 结论：{plan['plan']} → {action}（{fills_desc}；执行日开盘价 {round(op, 4)}）。",
        f"- 净值：{nav}（现金 {cash} + 持仓市值 {mv_after}），持仓 {held_after} 股。",
        "- 止损：周频 −8% 已并入计算链（093 冻件/裁决 101；104 令落地）；触发即次一交易日开盘全卖、记 action=stop_exit。",
        f"- 行情指纹：qfq当日 {ex} open={round(op,4)} close={bar_fingerprint(bars, ex)}（纪律ⓑ：以当日记录为准，不得回算）。",
        daily_marker(ex, nav, cash, held_after, state, target_w),
    ]
    upsert_daily_section(f"{ex} 开盘", open_lines)
    print(f"[open] 状态={state} target_w={target_w} 动作={action}")
    print(f"[open] 拟单={pf}\n[open] 成交={ff}")
    print("[open] state/ledger/daily.md 已更新", flush=True)
    check_three(ex)
    return 0


def do_close(a, bars, st):
    """15:40 收盘更新：净值/仓位/当日信号/次日拟动作，写 daily.md + 补当日收盘行。"""
    ex = a.exec_date
    bar = next((b for b in bars if b[0].replace("-", "") == ex), None)
    if not bar:
        print(f"!! 无 {ex} 行情（非交易日/数据未到），今日不更新", flush=True)
        return 4
    op, close = bar[1], bar[2]
    state, m200, m60, reason = compute_state(bars, ex)
    ls = reason["last"]
    cash = float(st["cash"])
    pos = st.get("positions", [])
    held = sum(int(p["shares"]) for p in pos)
    mv = round(held * close, 2)
    nav = round(cash + mv, 2)

    # 周频 -8% 止损检测（裁决-20261221-104③：不许只拼 note，要驱动次日开盘真卖出）
    stop_hit, stop_cost, stop_loss = weekly_stop_check(pos, close)
    if stop_hit:
        stop_note = (f"；⚠触发周频-8%止损(成本{stop_cost}→收盘{close},浮亏{stop_loss*100:.2f}%)"
                     f"→次一交易日开盘全卖(action=stop_exit)")
        st["stop_pending"] = True  # 落 state：次日开盘据此真实卖出，非仅旁注
    else:
        stop_note = ""
        st["stop_pending"] = False

    # 次日拟动作：月末收盘判定→次一交易日开盘执行；否则按当前状态维持
    if is_month_end(bars, ex):
        nxt = "月末收盘判定日：次一交易日开盘按 state 调仓"
    else:
        nxt = "非月末：维持现有仓位，仅记录信号"
    next_w = 100 if state == 100 else 0
    target_desc = "满仓510300" if state == 100 else "空仓"

    nav_prev = float(st.get("nav", INIT_NAV))
    pnl = round(nav - nav_prev, 2)

    rep = [
        f"## {ex} 收盘",
        "",
        f"- 今日信号：state={state}（{'满仓' if state==100 else '空仓'}），target_w={next_w}。"
        f"依据：收盘 {close} {'>=' if close>=m200 else '<'} MA200 {m200}；MA60 {m60}（"
        f"{'下行' if ls['ma60_down'] else '未下行'}）。",
        f"- 净值：{nav}（现金 {cash} + 持仓市值 {mv}），当日盈亏 {pnl}。",
        f"- 仓位：{held} 股 510300（成本价 {pos[0]['cost'] if pos else '—'}）。{stop_note}",
        f"- 次日拟动作：{nxt}；目标 {target_desc}（state={state}/target_w={next_w}）。",
        f"- 行情指纹：qfq当日 {ex} open={round(op,4)} close={bar_fingerprint(bars, ex)}（纪律ⓑ：以当日记录为准，不得回算）。",
        daily_marker(ex, nav, cash, held, state, next_w),
        "",
    ]

    if a.dry:
        print("\n".join(rep))
        # dry 也打印止损结构，供 -8.1% 演练核对（不写盘）
        print(f"[stop-check] triggered={stop_hit} cost={stop_cost} close={close} "
              f"loss_pct={stop_loss*100:.2f}% stop_pending={bool(stop_hit)}", flush=True)
        return 0

    # daily.md 固定步骤：按标题 upsert 收盘节（重跑不重复）
    upsert_daily_section(f"{ex} 收盘", rep)

    st["nav"] = nav
    st["ma200"] = m200
    st["ma60"] = m60
    st["state"] = state
    st["target_w"] = next_w
    st["price_close"] = close
    st["status"] = "closed"
    st["updated"] = ex
    save_state(st)

    lines = load_ledger()
    idx = row_for_date(lines, ex)
    old = lines[idx].split(",") if idx is not None else []
    def col(i, default=""):
        return old[i] if idx is not None and i < len(old) else default
    note = f"收盘更新:净值{nav};pnl{pnl};{nxt};{target_desc}{stop_note}".replace(",", ";")
    row = [ex, str(nav), str(cash), str(held), col(4, str(round(op, 4))), str(close),
           str(m200), str(m60), str(state), str(next_w), col(10, ""), col(11, ""),
           col(12, ""), col(13, ""), note]
    csv_line = ",".join(row)
    if idx is None:
        lines.append(csv_line)
    else:
        lines[idx] = csv_line
    save_ledger(lines)
    print(f"[close] 净值={nav} 持仓={held}股 当日盈亏={pnl} state={state}")
    print("[close] daily.md/state/ledger 已更新", flush=True)
    append_nav_series(ex, nav)
    check_three(ex)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=["open", "close"], required=True)
    ap.add_argument("--exec-date", default=datetime.now().strftime("%Y%m%d"))
    ap.add_argument("--signal-date", default=None)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    stop_fp = f"{ROOT}/STOPPED.json"
    if os.path.exists(stop_fp):
        print(f"[paper_etf] STOPPED：观察终止线已触发，按裁决-20261221-102 停跑（{stop_fp}）；不自恢复", flush=True)
        return 0

    if a.phase == "open" and not a.signal_date:
        # 默认信号日 = 执行日之前最近一个交易日（不再写死 20261218）
        a.signal_date = None

    sha12, sha64 = self_sha()
    print(f"[paper_etf] 自身 sha256={sha64}", flush=True)
    print(f"[paper_etf] sha12={sha12} phase={a.phase} exec={a.exec_date} dry={a.dry}", flush=True)

    bars = fetch_kline(300)
    print(f"[paper_etf] 行情 {bars[0][0]}→{bars[-1][0]} 共{len(bars)}根", flush=True)
    last_close = bars[-1][2]
    ths, _ = ths_last_close()
    cross = ""
    if ths and abs(ths - last_close) / last_close > 0.005:
        cross = f"⚠同花顺快照{ths}与腾讯收盘{last_close}偏离>0.5%"
        print(f"[paper_etf] {cross}", flush=True)
    else:
        print(f"[paper_etf] 收盘交叉核验 OK（腾讯{last_close} / 同花顺{ths or 'N/A'}）", flush=True)

    if a.phase == "open" and not a.signal_date:
        prior = [b[0].replace("-", "") for b in bars if b[0].replace("-", "") < a.exec_date]
        if not prior:
            print("!! 无信号日候选", flush=True)
            return 4
        a.signal_date = prior[-1]

    st = load_state()
    if a.phase == "open":
        rc = do_open(a, bars, st)
    else:
        rc = do_close(a, bars, st)
    return rc


if __name__ == "__main__":
    sys.exit(main())
