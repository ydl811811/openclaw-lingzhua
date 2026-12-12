#!/usr/bin/env python3
"""
模拟盘自动执行器
================
- 读取 a_stock_plan/simulated/positions.json（唯一账本）
- 读取 a_stock_plan/simulated/directives.json（灵爪写下的执行指令）
- 按指令执行模拟买卖，同步更新账本 + 交易日志 + 飞书通知
- 由 systemd timer 每日 09:30 / 13:30 触发，也可手动跑

指令格式（directives.json）：
{
  "directives": [
    {
      "id": "20261028_002049_force_exit",
      "code": "002049",
      "action": "sell_all",              # sell_all / buy
      "reason": "业绩雷无条件清仓",
      "shares": 200,                     # sell_all 可省略
      "max_price": null,                 # 卖出限价保护（null=市价）
      "min_price": null,                 # 买入限价保护
      "valid_until": "2026-10-28T15:00:00+08:00",
      "status": "pending"
    }
  ]
}
"""
import os
import sys
import json
import subprocess
import hashlib
import hmac
import base64
import urllib.request
import re
import time
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

WORKSPACE = "/vol2/YDL/.openclaw/workspace"
SIM_DIR = Path(f"{WORKSPACE}/a_stock_plan/simulated")
POSITIONS = Path(os.environ.get("SIM_POSITIONS", SIM_DIR / "positions.json"))
DIRECTIVES = Path(os.environ.get("SIM_DIRECTIVES", SIM_DIR / "directives.json"))
TRADE_LOG_DIR = Path(os.environ.get("SIM_LOG_DIR", SIM_DIR))
# 2026-11-28 v1.6：PER_NAME_CAP = 10000.0 已废除（见下方 v1.6 常量区）
# 2026-11-28 Phase2 B2：G3 安全垫不足时，连续半仓止损达到该次数才全清
# （v1.3 §1.4 G3 规则：安全垫 <1.2×ATR14 → 减半；连续 2 次触及同一止损位 → 才全清）
G3_HALF_CLEAR_AFTER = 2
# 2026-11-28 Phase2 B8：MA20 破位「减半」自动执行开关
# 默认 False（只提醒不自动减半）——512690 酒ETF 当前命中 MA20 破位减半信号，
# 但它是老大 11/24 特意保留的防御底仓，且 §1.4 的 MA20 减半属收盘口径；
# 需老大点头后才打开自动执行。
AUTO_MA20_HALF_ENABLED = False

# ============================================================
# 2026-11-28 老大拍板 A2：模拟盘参数外置
#   SIM_CAPITAL    虚拟本金（元），默认 1000000（老大暂定 100 万）
#   SIM_START_DATE 模拟盘起算日（YYYY-MM-DD），默认 2026-11-30
#   SPEC_VERSION   本次运行所依据的规格版本号，逐笔记入账本
# 改法：改环境变量即可，不用改代码；改动会记入账本 spec_version 字段。
# ============================================================
SIM_CAPITAL = float(os.environ.get("SIM_CAPITAL", "1000000"))
SIM_START_DATE = os.environ.get("SIM_START_DATE", "2026-11-30")
SPEC_VERSION = os.environ.get("SPEC_VERSION", "v1.6")

# ============================================================
# 2026-11-28 老大拍板 v1.6：仓位是结果，不是固定金额
#   1) 废除 PER_NAME_CAP = 10000 硬编码 → 单票上限 = 总资金 × 30%
#   2) 总仓上限：K=1.3 → 100%（牛市允许满仓）；K=1.0 → 60%；K=0.6 → 40%；K=0 → 0
#   3) 新增硬约束：组合风险敞口 ≤ 总资金 × 6%（每轮动态重算）
#   4) 机械过滤：一手金额 > 单票上限的股票直接跳过
# ============================================================
# v1.6 单票上限比例（废除绝对 1 万上限）
SINGLE_STOCK_CAP_RATIO = 0.30
# v1.6 组合风险敞口上限（占总资金比例）
PORTFOLIO_RISK_CAP_RATIO = 0.06
# v1.6 各 K 系数对应的总仓上限（K=1.3 牛市允许满仓）
TOTAL_CAP_BY_K = {1.3: 1.00, 1.0: 0.60, 0.6: 0.40, 0.0: 0.00}
# 兼容旧名（v1.5 及以前的 PER_NAME_CAP 语义已废除，保留名字仅供旧代码引用报错）
PER_NAME_CAP = None  # v1.6 废除：单票上限不再有绝对金额约束


def per_name_cap(capital=None):
    """v1.6 单只持仓上限 = 总资金 × 30%（废除 1 万绝对上限）。

    改动理由（老大 2026-11-28）：1 万单票上限是历史硬编码，不是风险推导出来的；
    仓位应该是风险预算的结果，不是固定金额。
    """
    if capital is None:
        try:
            capital = load_positions(POSITIONS, None).get("capital", 0)
        except Exception:
            capital = 0
    try:
        capital = float(capital or 0)
    except Exception:
        capital = 0
    if capital <= 0:
        return 0.0
    return capital * SINGLE_STOCK_CAP_RATIO


def portfolio_risk_exposure(positions, quotes=None):
    """v1.6 组合风险敞口 = Σ((现价 − 止损价) × 股数)

    **动态**：每轮重算。股价涨 → 现价上升、敞口变小；止损上移 → 敞口变小；
    股价跌而止损不动 → 敞口变大 → 自动停止开新仓。

    quotes: {code: {price}}，缺行情时回退用持仓的 close。
    返回 (敞口金额, 明细list)
    """
    quotes = quotes or {}
    total = 0.0
    detail = []
    for p in (positions or []):
        code = p.get("code")
        shares = float(p.get("shares") or 0)
        if shares <= 0:
            continue
        px = quotes.get(code, {}).get("price")
        try:
            px = float(px) if px else float(p.get("close") or 0)
        except Exception:
            px = 0.0
        sl = p.get("stop_loss")
        try:
            sl = float(sl) if sl else None
        except Exception:
            sl = None
        # 无止损位 → 风险不可界定，不计入敞口（但会在明细里标出）
        if sl is None or px <= 0:
            detail.append({"code": code, "risk": 0.0, "px": px, "stop": sl,
                           "note": "无止损位" if sl is None else "无有效现价"})
            continue
        risk = max(0.0, (px - sl)) * shares
        total += risk
        detail.append({"code": code, "risk": round(risk, 2), "px": px, "stop": sl})
    return round(total, 2), detail


def risk_exposure_cap(capital=None):
    """v1.6 组合风险敞口上限金额 = 总资金 × 6%"""
    if capital is None:
        try:
            capital = load_positions(POSITIONS, None).get("capital", 0)
        except Exception:
            capital = 0
    try:
        capital = float(capital or 0)
    except Exception:
        capital = 0
    if capital <= 0:
        return 0.0
    return capital * PORTFOLIO_RISK_CAP_RATIO

# 2026-11-26 统一走 scripts/feishu_notify.py
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feishu_notify import send_text as _feishu_send_text, is_ok as _feishu_is_ok
SSH = [
    "ssh", "-i", "/home/YDL/.ssh/id_ed25519",
    "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=10",
    "yu@192.168.31.141",
]
QUOTE_SCRIPT = "/home/yu/.hermes/scripts/stock_quote.py"
FEE_RATE = 0.00025      # 佣金 万2.5
MIN_FEE = 5.0
STAMP_TAX = 0.0005      # 卖出印花税 万5


MAX_LOG_BYTES = 2 * 1024 * 1024      # 运行日志轮转阈值 2MB


def log(msg):
    """写运行日志。2026-11-20 改造：加大小轮转。

    15 秒轮询下每天可产生 4000+ 行噪音，不轮转会无限增长。
    """
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    # 2026-12-06 修复：去掉 print，避免 systemd StandardOutput=append 二次写入同一文件导致日志双行
    try:
        lp = Path(f"{WORKSPACE}/logs/sim_executor.log")
        if lp.exists() and lp.stat().st_size > MAX_LOG_BYTES:
            old = lp.with_suffix(".log.1")
            if old.exists():
                old.unlink()
            lp.replace(old)
        with lp.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def log_quiet(msg):
    """仅在 SIM_VERBOSE=1 时记录。用于 15 秒轮询级别的高频噪音。"""
    if os.environ.get("SIM_VERBOSE") == "1":
        log(msg)


def market_prefix(code):
    return f"sh{code}" if code.startswith(("5", "6", "7", "9")) else f"sz{code}"


def quote_session_date(quote):
    """从行情快照里解析「该报价属于哪个交易日」。

    ⚠️ 2026-11-24 P0 加固：盘前（开盘前 / 尚未产生当日成交）行情接口返回的
    high/low/open 仍是**上一交易日**的定格值，而不是当日数据。
    11/24 08:31 盘前实测：512690 返回 low=0.426（11/23 的最低价），
    若直接当作「当日最低」判定止损 0.395，当天一旦低开就必然误触发；
    更糟的是候选股监控里同一份陈旧 low 会被当成「当日最低 63.70 <= 取消线 66.40」，
    把仍然有效的条件单一票否决。
    这里通过行情时间戳（date+time 字段）判断数据属于哪一天，
    不属于今天就丢弃 low/high/open，只保留现价（现价同样是昨收直到开盘）。
    """
    ts = str(quote.get("ts") or quote.get("quote_time") or quote.get("datetime") or quote.get("time") or "")
    if not ts:
        return None
    digits = re.sub(r"\D", "", ts)
    if len(digits) >= 8:
        return digits[:8]
    return None


def discard_stale_session_fields(quotes):
    """开盘前丢弃陈旧交易日的 high/low/open，避免用昨日数据判今日止损。

    返回被清理的条目列表（便于写日志）。
    """
    today = datetime.now().strftime("%Y%m%d")
    # 规则一：行情时间戳（腾讯 ts = 20261123161454）不属于今天 → 陈旧
    # 规则二：今天还没开盘（< 09:30）且无法确认数据日期 → 一律视为陈旧
    #         （盘前接口返回的 high/low/open 都是上一交易日的定格值）
    now_hm = datetime.now().hour * 60 + datetime.now().minute
    pre_open = now_hm < 9 * 60 + 30
    cleaned = []
    for code, q in quotes.items():
        sd = quote_session_date(q)
        stale = (sd is not None and sd != today) or (sd is None and pre_open)
        if stale:
            for f in ("low", "high", "open"):
                if q.get(f) is not None:
                    q[f] = None
                    cleaned.append((code, f, sd or "unknown"))
    return cleaned


def fetch_quotes(codes):
    """拉实时行情，返回 {code: {price, pct, low, high, prev_close}}

    2026-11-23 改造（老大拍板：接入同花顺后主源换同花顺）：
      路径 A：同花顺 iFinD 主源（官方源，字段最全，自带前复权历史K线）
      路径 B：腾讯 qt.gtimg.cn 兜底（本机直连，实测 0.15s）
      路径 C：SSH 到龙爪 stock_quote.py 兜底（补齐缺失代码）
    止损判定必须用「当日最低」，否则盘中跌破止损位会在采样空窗期漏掉。

    注：2026-11-23 09:10 发生过 P0 —— 盘前腾讯接口 high/low 返回 0.000
    被当作「当日最低」，误触发止损清仓 512690。抓取层（<=0 置 None）+
    判定层（拒绝 day_low<=0 / day_low>px）双重防护保留不动。
    """
    if not codes:
        return {}
    quotes = {}

    # ---- 路径 A：同花顺主源 ----
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from quote_unified import fetch_ths
        for c, d in fetch_ths(codes).items():
            quotes[c] = d
    except Exception as e:
        log(f"同花顺主源拉取失败，转腾讯兜底: {e}")

    # ---- 路径 B：本地直连腾讯（补齐缺失代码） ----
    missing = [c for c in codes if c not in quotes]
    if missing:
        try:
            q = ",".join(market_prefix(c) for c in missing)
            req = urllib.request.Request(
                "https://qt.gtimg.cn/q=" + q,
                headers={"User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=8).read().decode("gbk", errors="replace")
            for line in raw.strip().split("\n"):
                m = re.search(r'v_(\w+)="([^"]+)"', line)
                if not m:
                    continue
                code_raw, parts = m.group(1), m.group(2).split("~")
                if len(parts) < 40:
                    continue
                code = code_raw[2:]
                try:
                    # 2026-11-23 修复 P0：盘前（集合竞价前 / 当日尚无成交）腾讯接口对
                    # high/low 返回 0.000。原实现直接把 0.0 当作「当日最低」，
                    # 导致 sim_trade_executor.py 止损分支在 09:10 判定
                    # 「当日最低 0.0 <= 止损 0.395」→ 误触发止损清仓 512690。
                    # 修复：high/low <= 0 一律视为无效（None），由判定层回退到现价。
                    _hi = float(parts[33])
                    _lo = float(parts[34])
                    if _hi <= 0:
                        _hi = None
                    if _lo <= 0:
                        _lo = None
                    quotes[code] = {
                        "price": float(parts[3]),
                        "pct": float(parts[32]),
                        "prev_close": float(parts[4]),
                        "high": _hi,
                        "low": _lo,
                        "open": float(parts[5]),
                        "quote_time": parts[30],
                    }
                except (ValueError, IndexError):
                    continue
        except Exception as e:
            log(f"本地行情拉取失败，转 SSH 兜底: {e}")

    # ---- 路径 C：SSH 到龙爪兜底（补齐缺失代码） ----
    missing = [c for c in codes if c not in quotes]
    if missing:
        args = SSH + [f"/usr/bin/python3.12 {QUOTE_SCRIPT} realtime "
                      + " ".join(market_prefix(c) for c in missing)]
        try:
            out = subprocess.run(args, capture_output=True, text=True, timeout=25).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 4 and parts[1].isdigit():
                    try:
                        quotes[parts[1]] = {"price": float(parts[2]),
                                            "pct": float(parts[3].replace("%", ""))}
                    except ValueError:
                        continue
        except Exception as e:
            log(f"SSH 行情兜底失败: {e}")

    # ---- 交易日守卫：丢弃陈旧交易日的 high/low/open ----
    # 2026-11-24 加固：盘前接口返回的 high/low/open 是上一交易日的定格值
    # （实测 11/24 08:31 腾讯返回 ts=20261123161454，low 仍是 11/23 的值），
    # 拿它判「当日最低」会让止损/止盈在开盘瞬间误触发。
    try:
        cleaned = discard_stale_session_fields(quotes)
        for code, f, sd in cleaned:
            log(f"⚠️ 丢弃陈旧交易日内价格字段 {code}.{f}（数据日 {sd} 非今日）")
    except Exception as e:
        log(f"交易日守卫异常（忽略）: {e}")
    return quotes


def send_feishu(title, lines):
    """发飞书消息（需签名，code==0 才算成功）。SIM_DRY_RUN=1 时只落盘不真发。"""
    text = f"**{title}**\n\n" + "\n".join(lines)
    if os.environ.get("SIM_DRY_RUN") == "1":
        log(f"[DRY_RUN] 跳过飞书投递，内容:\n{text}")
        try:
            with open(f"{WORKSPACE}/logs/sim_executor_dryrun.log", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().isoformat()}] {text}\n")
        except Exception:
            pass
        return True
    try:
        # 2026-11-26 改走 feishu_notify：统一校验 code==0，密钥单点维护
        res = _feishu_send_text(text, timeout=15)
        ok = _feishu_is_ok(res)
        log(f"飞书投递 {'✅' if ok else '❌'} {res}")
        if not ok:
            with open(f"{WORKSPACE}/logs/sim_executor_notify_fail.log", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().isoformat()}] {res}\n{text}\n")
        return ok
    except Exception as e:
        log(f"飞书投递失败: {e}")
        try:
            with open(f"{WORKSPACE}/logs/sim_executor_notify_fail.log", "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().isoformat()}] {e}\n{text}\n")
        except Exception:
            pass
        return False


def calc_fees(amount, side):
    """手续费：佣金双边万2.5最低5元；卖出加印花税万5"""
    commission = max(amount * FEE_RATE, MIN_FEE)
    tax = amount * STAMP_TAX if side == "sell" else 0.0
    return round(commission + tax, 2)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def load_positions(path=None, default=None):
    return load_json(path or POSITIONS, default)


def save_positions(d):
    """写回账本，但**只写执行器自己改过的字段**，不整本覆盖。

    2026-11-24 17:45 修复（结构性缺陷）：
    常驻执行器每 15 秒调一次 save_positions(d)，而 d 是「整本从磁盘读进来
    再整本写回去」。于是任何在两轮之间对账本做的**人工/外部修改**
    （改止损、改正轨、挂新条件单）会被下一轮静默覆盖 —— 17:40 我把
    512690 的止损从 0.395 抬到 0.415 并开启自动止盈，15 秒后就没了。

    修复思路：加载时记住原始快照，写回时按字段做三方合并
    （原始 / 本轮改动 / 磁盘当前值）：
      - 本轮没动 → 保留磁盘当前值（外部修改不丢）
      - 本轮动了且磁盘没动 → 用本轮值
      - 本轮动了且磁盘也动了且值不同 → 冲突，本轮让位（外部修改优先）
    只对本轮真正修改过的字段做合并，其余字段原样保留。
    """
    raw = Path(POSITIONS).read_text(encoding="utf-8") if Path(POSITIONS).exists() else "{}"
    try:
        disk_now = json.loads(raw)
    except Exception:
        disk_now = {}

    merged = _merge_positions(_BASE_SNAPSHOT, d, disk_now)
    Path(POSITIONS).write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    # 快照更新为本轮写回后的结果，供下一轮比较
    _BASE_SNAPSHOT.clear()
    _BASE_SNAPSHOT.update(json.loads(json.dumps(merged)))


# 本轮执行开始时的账本快照（用于三方合并的「原始值」）
_BASE_SNAPSHOT = {}

# 本轮主动删除的 code（成交/平仓）。2026-11-25 P0 修复：
# 删除必须有方向性，不能被磁盘值复活，否则会重复卖出。
_DELETED_POSITIONS = set()
_DELETED_ORDERS = set()


def _merge_positions(base, mine, disk):
    """三方合并账本：base=本轮加载的原始, mine=本轮执行结果, disk=磁盘当前值。

    规则（按 key 递归到 dict 层，list 整体替换）：
      - mine[k] == base[k]  → 本轮没动 → 保留 disk[k]
      - mine[k] != base[k]  → 本轮改了
          - disk[k] == base[k] → 磁盘没变 → 用 mine[k]
          - 否则                  → 磁盘也变了 → 冲突 → 用 disk[k]（外部优先）
      - base 无此 key → 本轮新增 → 用 mine[k]
    """
    out = dict(disk)
    for k, mv in mine.items():
        bv = base.get(k, KeyError)
        if bv is KeyError:
            out[k] = mv
            continue
        if _deep_eq(mv, bv):
            # 本轮未改动这个 key → 保留磁盘当前值（外部修改不丢）
            if k in disk:
                out[k] = disk[k]
            continue
        if k not in disk:
            out[k] = mv
            continue
        if k in ("positions", "pending_orders") and isinstance(mv, list) and isinstance(bv, list):
            deleted = _DELETED_POSITIONS if k == "positions" else _DELETED_ORDERS
            out[k] = _merge_by_code(bv, mv, disk.get(k, []), deleted)
            continue
        if _deep_eq(disk[k], bv):
            out[k] = mv          # 本轮改的，磁盘没动 → 用本轮
        else:
            out[k] = disk[k]      # 冲突 → 外部优先
            try:
                log(f"⚠️ 账本字段冲突，已保留外部修改: {k}")
            except Exception:
                pass
    return out


def _merge_by_code(base_list, mine_list, disk_list, deleted=frozenset()):
    """按 code 逐条合并列表（positions / pending_orders）。

    整表替换会丢东西：比如执行器把某条件单标成 filled，外部同时新增了一条
    条件单 → 整表冲突 → 外部优先 → filled 标记被回退 → 该单会再次触发买入。
    逐条按 code 合并可避免这种「一个字段的冲突毁掉整张表」。

    2026-11-25 P0 修复：deleted 是本轮**主动删除**的 code 集合（成交/平仓）。
    这些 code 必须被真正删除 —— 首版合并把它们当成「外部修改」复活了，
    导致 600619 自动止损卖出后被还原，每 15 秒重复卖一次（22 笔，
    现金虚灌 62,720 元）。删除是有方向的意图，不能被磁盘值复活。
    """
    base_by = {str(x.get("code")): x for x in base_list if isinstance(x, dict) and x.get("code")}
    mine_by = {str(x.get("code")): x for x in mine_list if isinstance(x, dict) and x.get("code")}
    disk_by = {str(x.get("code")): x for x in disk_list if isinstance(x, dict) and x.get("code")}

    order = []
    for src in (disk_list, mine_list, base_list):
        for x in src:
            if isinstance(x, dict) and x.get("code"):
                c = str(x["code"])
                if c not in order:
                    order.append(c)

    out = []
    for c in order:
        b = base_by.get(c)
        m = mine_by.get(c)
        dk = disk_by.get(c)
        if m is None:
            # 本轮没有这条
            if c in deleted:
                continue                # 本轮主动删除 → 真正删除，不复活
            if dk is not None:
                out.append(dk)          # 本轮没动过、磁盘有 → 保留磁盘
            continue
        if b is None:
            out.append(m)               # 本轮新增
            continue
        if _deep_eq(m, b):
            out.append(dk if dk is not None else m)   # 本轮没动 → 用磁盘
            continue
        if dk is None:
            out.append(m)               # 磁盘删了但本轮改了 → 保留本轮（可能是成交后删单）
            continue
        if _deep_eq(dk, b):
            out.append(m)               # 本轮改的，磁盘没动 → 用本轮
        else:
            merged = dict(dk)           # 冲突 → 逐字段外部优先
            for kk, vv in m.items():
                if kk not in dk or _deep_eq(dk.get(kk), b.get(kk)):
                    merged[kk] = vv
            out.append(merged)
    return out


def _deep_eq(a, b):
    try:
        return json.dumps(a, sort_keys=True, ensure_ascii=False) == json.dumps(b, sort_keys=True, ensure_ascii=False)
    except Exception:
        return a == b


def write_trade_log(entry_md, date_str):
    """写交易日志。2026-11-20 改造：标题在此统一生成。

    原实现由调用方预置标题，调用方无法判断本轮是否有真实事件，
    空事件也写节。现在调用方只在有事件时调用本函数。
    """
    p = TRADE_LOG_DIR / f"trade_log_{date_str}.md"
    header = f"\n---\n\n## 🤖 自动执行 {datetime.now().strftime('%H:%M:%S')}\n\n"
    if p.exists():
        with p.open("a", encoding="utf-8") as f:
            f.write(header + entry_md)
    else:
        p.write_text(f"# 🎯 模拟盘交易日志 — {date_str}\n" + header + entry_md, encoding="utf-8")


def reconcile():
    """对账：市值、现金、总额、整手、单只上限"""
    d = load_positions(POSITIONS, None)
    if not d:
        return ["账本读取失败"]
    errs = []
    cap = d["capital"]
    fees = d.get("fees", 0.0)
    realized = d.get("realized_pnl", 0.0)
    tc = tv = 0.0
    for p in d["positions"]:
        if abs(p["shares"] * p["close"] - p["market_value"]) > 1:
            errs.append(f"{p['code']} 市值不符")
        if p["shares"] % 100 != 0:
            errs.append(f"{p['code']} 非整手 {p['shares']}")
        spent = p["shares"] * p["cost"]
        # 2026-11-28 v1.6：单只上限改为「总资金 × 30%」（废除 1 万绝对上限）
        _cap_limit = per_name_cap(cap)
        if spent > _cap_limit + 0.01:
            errs.append(f"{p['code']} 成本 ¥{spent:,.0f} 超单票上限 ¥{_cap_limit:,.0f}"
                        f"（30%×总资金¥{cap:,.0f}）")
        tc += p["shares"] * p["cost"]
        tv += p["market_value"]
    cash = d["cash"]
    expected = cap - tc - fees + realized
    if abs(cash - expected) > 1:
        errs.append(f"现金不符：记录 {cash:.2f} vs 计算 {expected:.2f}")
    if abs(d["total_asset"] - (cash + tv)) > 1:
        errs.append("总资产不符")
    return errs


def execute():
    # 2026-12-06 修复：周末/节假日硬校验，避免 timer 在非交易日误触发拉行情、改账本 as_of
    # （timer 的 OnCalendar 已加 Mon..Fri，这里做第二道防线，覆盖法定节假日）
    if datetime.now().weekday() >= 5:
        log(f"😴 非交易日（周末），跳过本轮执行")
        return 0
    # 2026-11-20：常驻 watcher(15s) 与 timer(09:30/13:30/15:05) 会并发进入 execute()，
    # 可能双写账本 / 双买同一指令。加进程间排他锁：抢不到锁就跳过本轮。
    import fcntl
    # 沙箱测试用独立锁路径，避免与常驻 watcher 抢锁导致测试静默跳过
    guard_path = os.environ.get("SIM_EXEC_LOCK", "/tmp/sim_trade_executor.exec.lock")
    guard_fd = open(guard_path, "w")
    try:
        fcntl.flock(guard_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (IOError, OSError):
        guard_fd.close()
        return 0
    try:
        return _execute_inner()
    finally:
        try:
            fcntl.flock(guard_fd.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        guard_fd.close()


def _execute_inner():
    d = load_positions(POSITIONS, None)
    # 记录本轮原始快照，供 save_positions 的三方合并使用
    # （本轮没动过的字段，保留磁盘上的外部修改）
    _BASE_SNAPSHOT.clear()
    if isinstance(d, dict):
        _BASE_SNAPSHOT.update(json.loads(json.dumps(d)))
    # 2026-11-25 P0：每轮开始清空删除集（删除只在本轮有效）
    _DELETED_POSITIONS.clear()
    _DELETED_ORDERS.clear()
    if not d:
        log("账本不存在，退出")
        return

    # 2026-11-25 P0：**交易前**先对账，不通过就不做任何交易。
    # 原先对账在交易之后跑，只记日志 → 22 次重复平仓全程无人拦下。
    pre_errs = reconcile()
    if pre_errs:
        log(f"🚨 交易前对账异常，本轮不执行任何交易: {pre_errs}")
        try:
            send_feishu("🚨 模拟盘对账异常（已中止交易）",
                       [f"账本自检不通过，本轮不执行任何买卖：\n" + "\n".join(f"· {x}" for x in pre_errs)])
        except Exception as e:
            log(f"⚠️ 对账告警推送失败: {e}")
        return 0

    dirs = load_json(DIRECTIVES, {"directives": []})
    # 过滤 pending：not_before未到 + valid_until过期
    raw_pending = [x for x in dirs.get("directives", []) if x.get("status") == "pending"]
    pending = []
    now = datetime.now().replace(tzinfo=None)
    for x in raw_pending:
        nb = x.get("not_before")
        if nb:
            try:
                nb_dt = datetime.fromisoformat(nb)
                if nb_dt.tzinfo:
                    nb_dt = nb_dt.replace(tzinfo=None)
                if nb_dt > now:
                    continue
            except Exception:
                pass
        vu = x.get("valid_until")
        if vu:
            try:
                vu_dt = datetime.fromisoformat(vu)
                if vu_dt.tzinfo:
                    vu_dt = vu_dt.replace(tzinfo=None)
                if vu_dt < now:
                    log(f"指令 {x['id']} 已过期({vu})，标记 expired")
                    x["status"] = "expired"
                    continue
            except Exception:
                pass
        pending.append(x)
    if not pending:
        log_quiet("无待执行指令（仍执行自动止损/止盈检查）")

    # 需要行情的标的：显式指令涉及的 + 所有有止损/止盈的持仓
    codes_needed = set()
    for x in pending:
        if x["action"] == "sell_all":
            for p in d["positions"]:
                if p["code"] == x["code"]:
                    codes_needed.add(x["code"])
        elif x["action"] == "buy":
            codes_needed.add(x["code"])

    # 自动止损/止盈：持仓现价触及 stop_loss 即自动清仓（无需显式指令）
    for p in d["positions"]:
        if p.get("stop_loss") or p.get("take_profit_1") or p.get("take_profit_2"):
            codes_needed.add(p["code"])

    # 大盘企稳门槛需要指数行情
    for x in pending:
        if x["action"] == "buy" and x.get("max_index_drop"):
            codes_needed.update(x.get("index_codes", ["sh000001", "sz399006", "sh000688"]))

    quotes = fetch_quotes(sorted(codes_needed))
    if pending or os.environ.get("SIM_VERBOSE") == "1":
        log(f"行情快照: {quotes}")

    date_str = datetime.now().strftime("%Y-%m-%d")
    # 2026-11-20 修复：md 只承载真实事件内容，标题交给 write_trade_log 生成。
    # 原实现 md 预置标题后用 md.strip() != 同一模板判断是否有事件——
    # 该守卫恒真（strip 口径不一致，且两次 datetime.now() 跨秒），
    # 导致 15 秒轮询每轮都写一个空小节，单日 1067 节 / 40KB。
    md = ""
    notify = []

    # ===== 2026-11-28 Phase3 C1/C5：环境闸门 + 极端行情硬规则 =====
    # 写在止损之前：E5（数据异常）要阻断一切下单；E6（个股 -9%）要立即清仓。
    _ENV = None
    _EXTREME = None
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import strategy_gates_p3 as _p3
        _tv_now = sum(p.get("shares", 0) * (quotes.get(p["code"], {}).get("price")
                          or p.get("close") or 0) for p in d["positions"])
        _ENV = _p3.check_env_gate(capital=d.get("capital"), cash=d.get("cash"),
                                  total_position_value=_tv_now)
        log(f"🌐 {_ENV['reason']}")
        # E5/E6 逐票判定
        for _p in list(d["positions"]):
            _q = quotes.get(_p["code"], {})
            _ext = _p3.check_extreme_rules(code=_p["code"], pct=_q.get("pct"),
                                           market=_p3.fetch_market_overview(),
                                           quotes={_p["code"]: _q})
            if _ext.get("blocked") and _ext.get("action") == "clear_position":
                log(f"🚨 {_ext['reason']}")
                notify.append(f"🚨 {_ext['rule']} {_p['code']} {_p['name']}：{_ext['reason']}")
                _EXTREME = _ext
    except Exception as _e:
        log(f"⚠️ C1/C5 闸门异常（放行）: {_e}")

    # 自动止损检查（风控优先于显式指令）
    # 2026-11-20 修复：原逻辑只看「现价」，盘中跌破止损位后若采样未落在跌破瞬间
    # （或常驻监控没跑、只剩 09:30/13:30/15:05 三次采样），止损会漏掉。
    # 现改为用「当日最低价」判定：只要当天触及过止损位，即视为已破位必须执行。
    for p in list(d["positions"]):
        sl = p.get("stop_loss")
        if not sl:
            continue
        q = quotes.get(p["code"], {})
        px = q.get("price")
        if px is None or px <= 0:
            # 无效报价（停牌 / 接口异常返回 0）→ 跳过本轮判定，绝不据此平仓
            continue
        day_low = q.get("low")
        # 2026-11-23 修复 P0 二次加固：即使上游漏掉 0 值过滤，
        # 判定层也必须拒绝非正数 / 明显失真的「当日最低」。
        # 失真样本：盘前腾讯返回 low=0.000 → 触发「0.0 <= 止损」误止损清仓 512690。
        if day_low is not None and (day_low <= 0 or day_low > px):
            log(f"⚠️ 丢弃异常当日最低价 {day_low}（现价 {px}，代码 {p['code']}），回退现价判定")
            day_low = None
        # 2026-11-24 新增：止损位在盘中被抬高时（如 600619 13.04 → MA5 14.40），
        # 当日最低价可能是「抬高之前」发生的旧低点，用它判定会立刻误触发清仓。
        # 因此支持 stop_loss_effective_date：生效日之前只按现价判定，不看当日最低。
        sl_from = p.get("stop_loss_effective_date")
        if sl_from and date_str < sl_from:
            log(f"⏳ 止损 {p['code']} 生效日 {sl_from} 未到（今日 {date_str}），"
                f"当日最低 {day_low} 不参与判定，仅按现价")
            day_low = None
        # 判定价：当日最低（缺失则退回现价）
        hit_px = day_low if day_low is not None else px
        hit_basis = "当日最低" if day_low is not None else "现价"
        if hit_px <= sl:
            # 2026-11-25 P0 硬防线：同一标的当日只允许自动止损一次。
            # 起因是合并逻辑的删除缺陷导致 600619 在 09:30~09:36 被重复卖出 22 笔。
            # 即使合并逻辑再出 bug，这道防线也能挡住重复平仓。
            _stopped_today = {str(x.get("code")) for x in (d.get("auto_stop_log") or [])
                              if str(x.get("at", ""))[:10] == date_str}
            # 2026-11-27 P0：半仓离场（G3）后，当日剩余仓位仍需能被再次止损。
            # 「当日已止损」判定改为「当日累计卖出股数 >= 持仓股数」才算清完，
            # 否则只减半的场景会把剩余仓位永久锁死。
            _sold_today = sum(int(x.get("shares") or 0) for x in (d.get("auto_stop_log") or [])
                              if str(x.get("code")) == str(p["code"])
                              and str(x.get("at", ""))[:10] == date_str)
            if _sold_today >= p["shares"]:
                log(f"⏭️ 跳过 {p['code']} {p['name']}：今日已自动止损过，不重复平仓")
                continue
            # 2026-11-27 P0：策略闸门 G3（止损安全垫）。
            # 来源：159516 止损复盘 —— 11/26 14:12 击穿 0.455 后全仓清仓 @0.454，
            # 11/27 反弹 +8.28% 到 0.497，卖在地板上（8000 份差价 344 元）。
            # 根因：止损位距现价不足 1.2×ATR 时一次性清仓 = 卖在噪声上。
            # 改为：安全垫不足 → 只减半仓，剩余留给 G3b 重算后的止损位。
            _sell_ratio = 1.0
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import strategy_gates as _gates
                _m = _gates.trend_metrics(p["code"])
                _action, _why = _gates.check_stop_gate(p["code"], px, sl, m=_m)
                if _action == "half":
                    # 2026-11-28 Phase2 B2：G3 安全垫不足 → 减半（不一次性清仓）
                    # v1.3 §1.4 新增：连续 2 次触及同一止损位才全清。
                    # 计数口径：当日 auto_stop_log 中该 code 的半仓止损次数 ≥2 → 本次全清。
                    _half_hits = sum(1 for x in (d.get("auto_stop_log") or [])
                                     if str(x.get("code")) == str(p["code"])
                                     and str(x.get("at", ""))[:10] == date_str
                                     and float(x.get("sell_ratio") or 1.0) < 1.0)
                    if _half_hits >= G3_HALF_CLEAR_AFTER:
                        _sell_ratio = 1.0
                        log(f"⚠️ 策略闸门 G3：{_why}（今日已半仓止损 {_half_hits} 次 ≥ "
                            f"{G3_HALF_CLEAR_AFTER} 次 → 本次全清）")
                    else:
                        _sell_ratio = 0.5
                        log(f"⚠️ 策略闸门 G3：{_why}（今日第 {_half_hits + 1} 次减半，"
                            f"连续 {G3_HALF_CLEAR_AFTER} 次才全清）")
            except Exception as _e:
                log(f"⚠️ 策略闸门 G3 异常（按原逻辑清仓）: {_e}")
            # 成交价按现价计（实际能卖到的价），但触发依据是当日最低
            _sell_shares = int(p["shares"] * _sell_ratio / 100) * 100
            if _sell_shares <= 0:
                _sell_shares = 100 if p["shares"] >= 100 else p["shares"]
            fee = calc_fees(_sell_shares * px, "sell")
            gross = (px - p["cost"]) * _sell_shares
            log(f"🔴 自动止损触发: {p['code']} {p['name']} {hit_basis} {hit_px} <= 止损 {sl}"
                f"（成交按现价 {px}，卖出 {_sell_shares}/{p['shares']} 股）")
            if _sell_ratio >= 1.0:
                d["positions"] = [q2 for q2 in d["positions"] if q2["code"] != p["code"]]
            else:
                for q2 in d["positions"]:
                    if q2["code"] == p["code"]:
                        q2["shares"] = p["shares"] - _sell_shares
                        q2["market_value"] = round(q2["shares"] * px, 2)
                        try:
                            _trig, _ns, _why2 = _gates.ma20_break_recalc(p["code"], price=px)
                            if _trig and _ns and _ns > (q2.get("stop_loss") or 0):
                                q2["stop_loss"] = round(_ns, 4)
                                q2["note"] = (q2.get("note", "") +
                                              f" ｜ 2026-11-27 G3b 破位重算止损 {_why2}")[:600]
                                log(f"🔧 G3b 止损重算：{p['code']} 止损上移至 {q2['stop_loss']}")
                        except Exception:
                            pass
            # 只在**全部清仓**时才把 code 记入删除集；
            # 半仓离场时剩余持仓必须保留，否则合并逻辑会把仓位复活或误删。
            if _sell_ratio >= 1.0:
                _DELETED_POSITIONS.add(p["code"])
            d.setdefault("realized_pnl", 0.0)
            d["realized_pnl"] = round(d["realized_pnl"] + gross, 2)
            d["fees"] = round(d.get("fees", 0.0) + fee, 2)
            d["cash"] = round(d["cash"] + _sell_shares * px - fee, 2)
            d.setdefault("auto_stop_log", []).append({
                "code": p["code"], "name": p["name"], "price": px,
                "trigger_price": hit_px, "trigger_basis": hit_basis,
                "stop_loss": sl,
                "shares": _sell_shares, "total_shares": p["shares"],
                "sell_ratio": _sell_ratio,
                "gross_pnl": round(gross, 2), "fee": fee,
                "at": datetime.now().isoformat()
            })
            # 2026-11-27 新增（老大拍板：清仓≠抛弃）：全清时自动写回补观察记录，
            # 监控脚本按「新结构确认」门槛放行重买，而不是永久拉黑。
            if _sell_ratio >= 1.0:
                try:
                    _rb = _gates.write_rebuy_entry(
                        _gates.load_rebuy_pool(),
                        p["code"], p["name"], datetime.now().isoformat(), px,
                        "closed_stop_loss", p["shares"], p["cost"],
                        extra={"stop_loss_was": sl, "trigger_price": hit_px,
                               "gross_pnl": round(gross, 2)})
                    _gates.save_rebuy_pool(_gates.load_rebuy_pool())
                    log(f"↩️ 已写入回补观察 {p['code']}（冷却 {_gates.DEFAULT_COOLDOWN_DAYS.get('closed_stop_loss',2)} 日，"
                        f"原 {p['shares']} 股→回补 {_rb['rebuy_shares']} 股）")
                except Exception as _rb_e:
                    log(f"⚠️ 回补观察写入失败（不影响止损）: {_rb_e}")
            # 剩余持仓按实时价重估（不用残留 close 字段，那是旧快照）
            tv0 = 0.0
            for q2 in d["positions"]:
                qpx = quotes.get(q2["code"], {}).get("price") or q2["close"]
                q2["close"] = qpx
                q2["market_value"] = round(q2["shares"] * qpx, 2)
                if q2.get("cost"):
                    q2["pnl_pct"] = round((qpx - q2["cost"]) / q2["cost"] * 100, 2)
                tv0 += q2["shares"] * qpx
            d["total_asset"] = round(d["cash"] + tv0, 2)
            d["total_return_pct"] = round((d["total_asset"] / d["capital"] - 1) * 100, 2)
            d["as_of"] = datetime.now().isoformat()
            # 清掉已平仓标的的遗留条件单（半仓离场时保留条件单）
            if _sell_ratio >= 1.0:
                d["pending_orders"] = [o for o in d.get("pending_orders", []) if o.get("code") != p["code"]]
                _DELETED_ORDERS.add(p["code"])
            # risk_flags 随持仓变化重建，避免残留过期描述
            d["risk_flags"] = []
            for q2 in d["positions"]:
                qsl = q2.get("stop_loss")
                qq = quotes.get(q2["code"], {})
                if qsl and qq.get("price"):
                    gap = qq["price"] - qsl
                    # 安全垫用「当日最低」算，比现价更保守（反映今天最坏情况）
                    worst = qq.get("low") if qq.get("low") is not None else qq["price"]
                    worst_gap = worst - qsl
                    d["risk_flags"].append(
                        f"{q2['code']} {q2['name']} 现价 {qq['price']}，止损 {qsl}，"
                        f"安全垫 {gap:.3f}（{gap / qsl * 100:+.2f}%）；"
                        f"当日最低 {worst}，距止损 {worst_gap:.3f}（{worst_gap / qsl * 100:+.2f}%）")
            pos_ratio = (tv0 / d["total_asset"] * 100) if d["total_asset"] else 0
            d["risk_flags"].append(
                f"仓位 {pos_ratio:.2f}%（{len(d['positions'])} 只），现金 {d['cash']:,.2f}")
            md += (f"### 🔴 自动止损 {p['code']} {p['name']}\n"
                   f"- 触发依据 {hit_basis} ¥{hit_px:.3f} <= 止损 ¥{sl}\n"
                   f"- 成交价 ¥{px:.3f}\n- 数量 {_sell_shares}股（占总持仓 {p['shares']}股，比例 {_sell_ratio:.0%}）\n"
                   f"- 金额 ¥{_sell_shares*px:,.2f}\n- 手续费 ¥{fee:.2f}\n"
                   f"- 盈亏 ¥{gross-fee:+,.2f} ({(px/p['cost']-1)*100:+.2f}%)\n\n")
            _half_note = "（G3 安全垫不足，仅减半）" if _sell_ratio < 1.0 else ""
            notify.append(f"🔴 自动止损 {p['code']} {p['name']} {_sell_shares}股 @¥{px:.3f}"
                          f"｜盈亏 ¥{gross-fee:+,.0f}（{hit_basis} {hit_px} ≤ 止损位 {sl}）{_half_note}")

    # ===== MA20 破位减半（2026-11-28 Phase2 B8 / v1.3 §1.4） =====
    # 口径：MA20 斜率向下 + 收盘破 MA20 1 根；或斜率向上 + 连续 2 根收盘破 MA20 → 减半。
    # 触发口径：**收盘价**（日 K 收盘），不是盘中价 —— 避免盘中波动误砍。
    # 执行开关：AUTO_MA20_HALF_ENABLED 默认 False（只记日志提醒，不自动减半）。
    if AUTO_MA20_HALF_ENABLED:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import strategy_gates as _gates
            for p in list(d["positions"]):
                px = quotes.get(p["code"], {}).get("price")
                if px is None or px <= 0:
                    continue
                if p.get("ma20_half_done"):
                    continue
                _m = _gates.trend_metrics(p["code"])
                _trig, _ns, _why = _gates.ma20_break_recalc(p["code"], m=_m, price=px)
                if not _trig:
                    continue
                _half_shares = int(p["shares"] * 0.5 / 100) * 100
                if _half_shares <= 0:
                    continue
                _fee = calc_fees(_half_shares * px, "sell")
                _gross = (px - p["cost"]) * _half_shares
                p["shares"] -= _half_shares
                p["market_value"] = round(p["shares"] * px, 2)
                p["pnl_pct"] = round((px - p["cost"]) / p["cost"] * 100, 2)
                p["ma20_half_done"] = True
                d["cash"] = round(d["cash"] + _half_shares * px - _fee, 2)
                d["fees"] = round(d.get("fees", 0.0) + _fee, 2)
                d["realized_pnl"] = round(d.get("realized_pnl", 0.0) + _gross, 2)
                log(f"⚠️ MA20 破位减半：{p['code']} {p['name']} 卖 {_half_shares}/{p['shares']+_half_shares} 股 @¥{px:.3f}｜{_why}")
                notify.append(f"⚠️ MA20破位减半 {p['code']} {p['name']} {_half_shares}股 @¥{px:.3f}")
                md += (f"### ⚠️ MA20 破位减半 {p['code']} {p['name']}\n"
                       f"- 依据：{_why}\n- 成交价 ¥{px:.3f}\n- 数量 {_half_shares}股\n\n")
        except Exception as _e:
            log(f"⚠️ MA20 破位减半异常（跳过）: {_e}")

    # 自动止盈（2026-11-24 新增，此前只有止损分支，止盈仅用于拉行情，不会自动卖出）
    # 语义：
    #   take_profit_1 → 减 1/3 锁利（v1.3 §1.4，Phase1 B12 已把默认 ratio 改为 0.3333）
    #   take_profit_2 → 清仓（剩余全部卖出）
    # 触发口径：现价 >= 止盈位（不用当日最高，避免盘中摸到就卖、回落被洗）
    # 防重复：tp_done 记录已执行过的止盈档位，价回落后不会二次触发
    for p in list(d["positions"]):
        tp1 = p.get("take_profit_1")
        tp2 = p.get("take_profit_2")
        if not tp1 and not tp2:
            continue
        # 2026-11-24：按标的显式开关，默认不自动卖。
        # 理由：止盈位是「目标价」，不是「到价就一定卖」——
        # 512690 这类防御配置到 0.44 未必该减半，必须老大点头才开。
        # take_profit_auto: "half" → 触及 take_profit_1 减半
        # take_profit_auto: "full" → 触及 take_profit_2 清仓（take_profit_1 减半也生效）
        tp_mode = p.get("take_profit_auto")
        if not tp_mode:
            continue
        q = quotes.get(p["code"], {})
        px = q.get("price")
        if px is None or px <= 0:
            continue
        done = p.setdefault("tp_done", [])
        stage = None
        target = None
        ratio = None
        # 2026-12-04 P0 修复：止盈档位判定与模式授权被写成互斥 elif，导致两个 bug：
        #   ① half 模式下价格同时越过 tp1/tp2 时，原 elif 链只会选到 tp2，
        #      随后的 mode 白名单又把 tp2 降级为 None → **tp1 永远不会被评估**，
        #      于是「到 0.44 减 1/3」在两档同越时彻底哑火（512690 实际发生）。
        #   ② tp_mode="half" 落在 ("full","half","both") 白名单里 → tp2 直接清仓，
        #      与同一行注释「只开 half 模式时，第二档清仓不生效」**完全相反**。
        #      11-24 决策明确「0.45 清仓位未开自动」，半仓模式绝不能全清。
        # 改为两段判定：先算「档位候选」，再按模式授权选档。
        #   tp2（清仓）只在 full/both 模式生效；half 模式下即使越过 tp2 也只走 tp1 减仓。
        tp1_hit = bool(tp1 and px >= tp1 and "tp1" not in done)
        tp2_hit = bool(tp2 and px >= tp2 and "tp2" not in done)
        if tp2_hit and tp_mode in ("full", "both"):
            stage, target, ratio = "tp2", tp2, 1.0
        elif tp1_hit:
            # 2026-11-28 Phase1 B12：止盈第一档默认减仓比例 0.5 → 0.3333
            # （对齐 v1.2 §1.4「止盈 1/2 各减 1/3」）
            stage, target, ratio = "tp1", tp1, float(p.get("take_profit_1_ratio", 0.3333))
        elif tp2_hit:
            # 只有 tp2 越线（tp1 未越线或已执行过）且模式不含 full/both → 不清仓
            log(f"⏭️ 跳过自动止盈 {p['code']} {p['name']}: 现价 {px} 已越 tp2 {tp2}，"
                f"但 take_profit_auto='{tp_mode}' 不含 full/both → 不清仓")
            continue
        if stage is None:
            continue
        total_shares = p["shares"]
        # 2026-12-04 P0 修复：减仓数量必须落在 100 份整手上。
        # 原实现 int(total*ratio) 直接截断 → 24000×0.3333 = 7999 份（非法零股），
        # A 股最小交易单位 100 份，7999 份根本卖不出去。
        # 改为：先算理想份数 → 换算成手数取整 → 回乘 100。
        # 用 round(手数) 而非 floor，保证 1/3 减仓落在 8000 份（24000 的三分之一），
        # 而不是因 float 截断退到 7900 份。
        sell_shares = int(round(total_shares * ratio / 100.0)) * 100
        # 不足 1 手时全卖（避免留下卖不掉也留不住的仓位）
        if ratio < 1.0 and sell_shares < 100:
            sell_shares = total_shares
        if sell_shares <= 0:
            continue
        fee = calc_fees(sell_shares * px, "sell")
        gross = (px - p["cost"]) * sell_shares
        log(f"🟢 自动止盈触发: {p['code']} {p['name']} {stage} 现价 {px} >= 止盈 {target}"
            f"（减仓 {sell_shares}/{total_shares} 股）")
        if ratio >= 1.0:
            d["positions"] = [q2 for q2 in d["positions"] if q2["code"] != p["code"]]
            _DELETED_POSITIONS.add(p["code"])
        else:
            p["shares"] = total_shares - sell_shares
            p["market_value"] = round(p["shares"] * px, 2)
            p["pnl_pct"] = round((px - p["cost"]) / p["cost"] * 100, 2)
            done.append(stage)
            # 减半后剩余仓位的止盈位上移，避免立刻二次触发同一档
            p["take_profit_1"] = None
        d.setdefault("realized_pnl", 0.0)
        d["realized_pnl"] = round(d["realized_pnl"] + gross, 2)
        d["fees"] = round(d.get("fees", 0.0) + fee, 2)
        d["cash"] = round(d["cash"] + sell_shares * px - fee, 2)
        d.setdefault("auto_take_profit_log", []).append({
            "code": p["code"], "name": p["name"], "stage": stage,
            "price": px, "target": target, "shares": sell_shares,
            "of_shares": total_shares, "gross_pnl": round(gross, 2), "fee": fee,
            "at": datetime.now().isoformat()
        })
        # 全清时同步清掉该标的的条件单
        if ratio >= 1.0:
            d["pending_orders"] = [o for o in d.get("pending_orders", []) if o.get("code") != p["code"]]
            _DELETED_ORDERS.add(p["code"])
        tv0 = 0.0
        for q2 in d["positions"]:
            qpx = quotes.get(q2["code"], {}).get("price") or q2["close"]
            q2["close"] = qpx
            q2["market_value"] = round(q2["shares"] * qpx, 2)
            if q2.get("cost"):
                q2["pnl_pct"] = round((qpx - q2["cost"]) / q2["cost"] * 100, 2)
            tv0 += q2["shares"] * qpx
        d["total_asset"] = round(d["cash"] + tv0, 2)
        d["total_return_pct"] = round((d["total_asset"] / d["capital"] - 1) * 100, 2)
        d["as_of"] = datetime.now().isoformat()
        md += (f"### 🟢 自动止盈 {p['code']} {p['name']}（{stage}）\n"
               f"- 触发依据 现价 ¥{px:.3f} >= 止盈 ¥{target}\n"
               f"- 成交价 ¥{px:.3f}\n- 卖出 {sell_shares}/{total_shares} 股\n"
               f"- 金额 ¥{sell_shares*px:,.2f}\n- 手续费 ¥{fee:.2f}\n"
               f"- 盈亏 ¥{gross-fee:+,.2f} ({(px/p['cost']-1)*100:+.2f}%)\n\n")
        label = "清仓" if ratio >= 1.0 else f"减半 {sell_shares}股"
        notify.append(f"🟢 自动止盈 {p['code']} {p['name']} {label} @¥{px:.3f}"
                      f"｜盈亏 ¥{gross-fee:+,.0f}（现价 ≥ 止盈位 {target}）")

    # 2026-11-27 P0 修复：持仓重估（close / market_value / pnl_pct / total_asset / as_of）
    # 原先这段重估代码只写在**自动止损分支内部**（缩进 12 空格），
    # 于是「当天没触发止损」的普通交易日 → 账本 close / total_asset / as_of
    # 一天都不更新，positions.json 的 as_of 会停在上一交易日。
    # 实测 11/27：as_of 仍是 2026-11-26T15:40，复盘读到的是昨日资产。
    # 现在把重估提到止损/止盈分支之外，每轮无条件执行（不产生交易动作）。
    if d.get("positions"):
        _changed = False
        _tv = 0.0
        for q2 in d["positions"]:
            _qpx = quotes.get(q2["code"], {}).get("price")
            if not _qpx or _qpx <= 0:
                _qpx = q2.get("close")
            if not _qpx or _qpx <= 0:
                _tv += q2.get("shares", 0) * (_qpx or 0)
                continue
            if abs(float(q2.get("close") or 0) - float(_qpx)) > 1e-9:
                _changed = True
            q2["close"] = round(float(_qpx), 3)
            q2["market_value"] = round(q2.get("shares", 0) * float(_qpx), 2)
            if q2.get("cost"):
                q2["pnl_pct"] = round((float(_qpx) - q2["cost"]) / q2["cost"] * 100, 2)
            _tv += q2.get("shares", 0) * float(_qpx)
        _new_asset = round(d["cash"] + _tv, 2)
        if abs(float(d.get("total_asset") or 0) - _new_asset) > 0.005:
            _changed = True
        d["total_asset"] = _new_asset
        d["total_return_pct"] = round((_new_asset / d["capital"] - 1) * 100, 2)
        d["as_of"] = datetime.now().isoformat()
        # risk_flags 随持仓变化**无条件重建**（2026-12-06 修复：原先 `and not d.get('risk_flags')`
        # 导致重建一次后永久冻结，持仓变化时字段与实际账本不一致）
        if _changed:
            _pos_ratio = (_tv / _new_asset * 100) if _new_asset else 0
            d["risk_flags"] = [
                f"仓位 {_pos_ratio:.2f}%（{len(d['positions'])} 只），现金 {d['cash']:,.2f}"]
            for q2 in d["positions"]:
                _qsl = q2.get("stop_loss")
                _qq = quotes.get(q2["code"], {})
                if _qsl and _qq.get("price"):
                    d["risk_flags"].append(
                        f"{q2['code']} {q2['name']} 持仓 {q2.get('shares')} 份，"
                        f"收盘 {q2.get('close')} / 当日最低 {_qq.get('low')}，"
                        f"距止损 {_qsl} 尚有 {(_qsl / float(_qq['price']) - 1) * 100:+.2f}%")

    for x in pending:
        # 未到执行时间（not_before）则跳过
        nb = x.get("not_before")
        if nb:
            try:
                if datetime.fromisoformat(nb) > datetime.now():
                    continue
            except Exception:
                pass
        # 过期指令不执行
        vu = x.get("valid_until")
        if vu:
            try:
                if datetime.fromisoformat(vu) < datetime.now():
                    log(f"指令 {x['id']} 已过期({vu})，标记 expired")
                    x["status"] = "expired"
                    continue
            except Exception:
                pass
        code = x["code"]
        act = x["action"]
        pos = next((p for p in d["positions"] if p["code"] == code), None)
        px = quotes.get(code, {}).get("price")

        if act == "sell_all":
            if not pos:
                # 持仓已不存在：查自动止损日志，若是被止损分支先平的，标记为 executed 而非 skipped
                prior = next((s for s in d.get("auto_stop_log", [])
                              if s.get("code") == code and s.get("at", "") >= (x.get("created_at") or "")), None)
                if prior:
                    log(f"指令 {x['id']}: {code} 已于 {prior['at']} 被自动止损平仓，按已执行处理")
                    x["status"] = "executed"
                    x["executed_via"] = "auto_stop_loss"
                    x["executed_price"] = prior.get("price")
                    x["executed_at"] = prior.get("at")
                    x["note"] = (f"开盘/盘中自动止损分支先于本指令执行并清仓 {prior.get('shares')} 股"
                                 f"（成交价 {prior.get('price')}），本指令无需重复执行。")
                else:
                    log(f"跳过 {code}: 无持仓")
                    x["status"] = "skipped"
                    x["note"] = x.get("note", "") + " | 执行时已无持仓（此前已平仓或从未建仓）"
                continue
            if px is None:
                log(f"跳过 {code}: 无行情")
                continue
            maxp = x.get("max_price")
            if maxp and px > maxp:
                log(f"跳过 {code}: 现价 {px} > 限价 {maxp}")
                continue
            shares = pos["shares"]
            amount = shares * px
            fee = calc_fees(amount, "sell")
            pnl_gross = amount - shares * pos["cost"]
            pnl_net = pnl_gross - fee
            cash_in = amount - fee
            d["cash"] = round(d["cash"] + cash_in, 2)
            d["positions"] = [p for p in d["positions"] if p["code"] != code]
            _DELETED_POSITIONS.add(code)
            d["fees"] = round(d.get("fees", 0.0) + fee, 2)
            d["realized_pnl"] = round(d.get("realized_pnl", 0.0) + pnl_gross, 2)
            tv = sum(p["shares"] * p["close"] for p in d["positions"])
            d["total_asset"] = round(d["cash"] + tv, 2)
            d["total_return_pct"] = round((d["total_asset"] / d["capital"] - 1) * 100, 2)
            d["as_of"] = datetime.now().isoformat()

            x["status"] = "executed"
            x["executed_at"] = datetime.now().isoformat()
            x["executed_price"] = px

            md += (f"### 卖出 {code} {pos['name']}（自动执行 · {x['reason']}）\n"
                   f"- 数量: {shares}股\n- 成交价: ¥{px:.2f}\n- 金额: ¥{amount:,.2f}\n"
                   f"- 手续费: ¥{fee:.2f}\n- 盈亏: ¥{pnl_net:+,.2f} ({(px/pos['cost']-1)*100:+.2f}%)\n\n")
            notify.append(f"🔻 卖出 {code} {pos['name']} {shares}股 @¥{px:.2f}｜盈亏 ¥{pnl_net:+,.0f}（{(px/pos['cost']-1)*100:+.1f}%）")

        elif act == "buy":
            if pos:
                log(f"跳过 {code}: 已有持仓")
                x["status"] = "skipped"
                # 已有持仓 → 条件单视为已落实，避免监控脚本重复写指令
                for o in d.get("pending_orders", []):
                    if o.get("code") == code and o.get("status") == "active_pending":
                        o["status"] = "filled"
                        o["filled_at"] = datetime.now().isoformat()
                        o["filled_price"] = pos.get("close")
                        o["filled_shares"] = pos.get("shares")
                        o["filled_by"] = x["id"]
                        o["filled_note"] = "执行时已持有该标的，条件单按已有持仓落实"
                        break
                continue
            if px is None:
                log(f"跳过 {code}: 无行情")
                continue
            budget = x.get("budget", 5000)
            # 2026-11-24 新增：指令可显式指定股数（条件单「买入200股」语义）。
            # 此前只按 budget 反算股数，budget 小于 股数×价格 时会少买一手
            # （测试：预算 2700 / 现价 14.05 → 只买 100 股，而条件单要 200 股）。
            want_shares = x.get("shares")
            maxp = x.get("max_price")
            minp = x.get("min_price")
            if maxp and px > maxp:
                log(f"跳过 {code}: 现价 {px} > 上限 {maxp}")
                continue
            if minp and px < minp:
                log(f"跳过 {code}: 现价 {px} < 下限 {minp}")
                continue
            shares = int(budget / px / 100) * 100
            if want_shares:
                want = int(want_shares)
                if want % 100 != 0:
                    # 2026-11-27 P0 修复：原先向下取整，非整手股数（如 90 股）会归零，
                    # 导致「跳过：预算不足一手」静默失效、条件单永远不成交。
                    # 改为向上取整到整手（100 股），并记录告警。
                    want = -(-want // 100) * 100
                    log(f"⚠️ {code} 声明股数 {want_shares} 非整手，已向上取整为 {want} 股")
                if want > 0:
                    shares = want
            if shares <= 0:
                log(f"跳过 {code}: 预算不足一手")
                continue
            # 2026-11-28 v1.6：单票上限 = 总资金 × 30%（废除 1 万绝对上限）
            _cap_limit = per_name_cap(d.get("capital"))
            # v1.6 变更4：机械过滤——一手金额 > 单票上限的股票直接跳过
            # （不再需要人为设股价上限；仓位是风险结果，不是固定金额）
            _lot_cost = px * 100
            if _lot_cost > _cap_limit:
                log(f"🚫 跳过 {code}: 一手金额 ¥{_lot_cost:,.0f} > 单票上限 ¥{_cap_limit:,.0f}（机械过滤）")
                x["status"] = "blocked_by_gate"
                x["gate_reason"] = (f"[v1.6] 一手金额 ¥{_lot_cost:,.0f} > 单票上限 "
                                    f"¥{_cap_limit:,.0f}（30%×总资金）→ 机械跳过")
                continue
            _cap_shares = int(_cap_limit / px / 100) * 100
            if _cap_shares <= 0:
                _cap_shares = 100
            if shares > _cap_shares:
                log(f"⚠️ {code} 计划 {shares} 股超单票上限 ¥{_cap_limit:,.0f} → 收敛到 {_cap_shares} 股")
                shares = _cap_shares
            # 2026-11-27 P0：策略闸门 G1（建仓门槛）。
            # 来源：159516 止损复盘 —— 11/20 在 MA20 上方 +5.39% 建仓（下跌通道里的反弹票），
            # 最终 11/26 全仓止损卖在地板上。反弹票追高建仓在此机械拦截。
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import strategy_gates as _gates
                _m = _gates.trend_metrics(code)
                _is_add = bool(pos)  # 已有持仓 → 视为加仓，走 G2
                if _is_add:
                    _ok, _why = _gates.check_add_gate(code, px, m=_m)
                else:
                    _ok, _why = _gates.check_entry_gate(code, px, m=_m)
                if not _ok:
                    log(f"🚫 策略闸门拦截 {code} 建仓：{_why}")
                    x["status"] = "blocked_by_gate"
                    x["gate_reason"] = _why
                    continue
                log(f"✅ 策略闸门放行 {code}：{_why}")
            except Exception as _e:
                log(f"⚠️ 策略闸门异常（放行，不阻断）: {_e}")
            # ===== 2026-11-28 Phase3：C1 环境闸门 + C5 极端规则 + C3 风险预算仓位 + C6 字段 =====
            try:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import strategy_gates_p3 as _p3
                # C6：买入指令字段校验（缺 rail/shape/risk_share 拒执行）
                # 注意：risk_share 由 C3 回填，所以**校验放在 C3 之后**（见下方）。
                _vd = _p3.normalize_directive_fields(x)
                # C1：环境闸门（risk 级禁新开仓）
                if _ENV is not None and not _ENV.get("ok"):
                    _why_env = f"{_ENV['reason']} → 禁止新开仓"
                    log(f"🚫 {_why_env}")
                    x["status"] = "blocked_by_gate"
                    x["gate_reason"] = _why_env
                    continue
                # C5：极端规则（E1/E2/E4 → 冻结买单）
                _ext = _p3.check_extreme_rules(code=code, pct=quotes.get(code, {}).get("pct"),
                                               market=_p3.fetch_market_overview(),
                                               quotes={code: quotes.get(code, {})})
                if _ext.get("blocked") and _ext.get("action") in ("cancel_buys", "freeze_buys",
                                                                    "stop_trading"):
                    log(f"🚫 {_ext['reason']}")
                    x["status"] = "blocked_by_gate"
                    x["gate_reason"] = _ext["reason"]
                    continue
                # C4：跳空改单（高开 >3% 突破单转回踩单；>7% 放弃；低开破支撑作废）
                _q0 = quotes.get(code, {})
                _gap = _p3.reform_on_gap(x.get("shape"), _q0.get("prev_close") or _q0.get("prev"),
                                         _q0.get("open"), x.get("breakout_level"),
                                         x.get("support_level"))
                log(f"📐 {_gap['reason']}")
                if _gap["action"] == "abandon":
                    x["status"] = "blocked_by_gate"
                    x["gate_reason"] = _gap["reason"]
                    continue
                if _gap["action"] == "void":
                    x["status"] = "void"
                    x["gate_reason"] = _gap["reason"]
                    continue
                if _gap["action"] == "reform":
                    x["shape"] = _gap["new_shape"]
                    x["max_price"] = _gap["new_max_price"]
                elif _gap.get("new_max_price"):
                    x["max_price"] = _gap["new_max_price"]
                # C3：风险预算仓位（v1.6：30% 单票上限 + 6% 组合敞口）
                # **组合敞口每轮动态重算**（现价−止损）×股数，股价涨跌/止损上移会改变结果
                _pf_used, _pf_detail = portfolio_risk_exposure(d.get("positions"), quotes)
                _pf_cap_amt = risk_exposure_cap(d.get("capital"))
                log(f"🛡️ 组合风险敞口 {_pf_used:,.0f} / 上限 {_pf_cap_amt:,.0f}"
                    f"（{PORTFOLIO_RISK_CAP_RATIO:.0%}×总资金）")
                _sizing = _p3.check_risk_sizing(d.get("capital"), px, x.get("stop_loss"),
                                                 rail=x.get("rail") or "波段",
                                                 portfolio_risk_used=_pf_used)
                log(f"📐 {_sizing['reason']}")
                if not _sizing["ok"]:
                    x["status"] = "blocked_by_gate"
                    x["gate_reason"] = _sizing["reason"]
                    continue
                if _sizing["shares"] < shares:
                    log(f"⚠️ {code} 按风险预算收敛 {shares} → {_sizing['shares']} 股")
                    shares = _sizing["shares"]
                x["risk_share"] = _sizing["risk_share"]
                x["env_k"] = (_ENV or {}).get("env_k")
                # C6 最终校验（放在 C3 回填 risk_share、C4 改写 shape 之后）
                _vok, _vwhy = _p3.validate_directive(_p3.normalize_directive_fields(x))
                if not _vok:
                    log(f"🚫 {_vwhy}")
                    x["status"] = "blocked_by_gate"
                    x["gate_reason"] = _vwhy
                    continue
            except Exception as _e:
                log(f"⚠️ C1/C3/C4/C5/C6 闸门异常（放行，不阻断）: {_e}")
            amount = shares * px
            fee = calc_fees(amount, "buy")
            if amount + fee > d["cash"]:
                # 现金不足时按现金反算股数（显式股数仅为上限，不再强求足额）
                shares = int((d["cash"] - fee) / px / 100) * 100
                if shares <= 0:
                    log(f"跳过 {code}: 现金不足")
                    continue
                amount = shares * px
                fee = calc_fees(amount, "buy")
                log(f"现金不足，股数由 {want_shares or '预算'} 调整为 {shares}")
            d["cash"] = round(d["cash"] - amount - fee, 2)
            d["fees"] = round(d.get("fees", 0.0) + fee, 2)
            d.setdefault("realized_pnl", 0.0)
            # 2026-11-25 P0 边界：同一天清仓后若重新买入，当日止损去重记录必须清除，
            # 否则新仓位会被旧记录挡住，导致该卖不卖（宁可漏卖不可误卖）。
            _log = d.get("auto_stop_log")
            if _log:
                d["auto_stop_log"] = [x for x in _log
                                      if not (str(x.get("code")) == code
                                              and str(x.get("at", ""))[:10] == date_str)]
            d["positions"].append({
                "code": code, "name": x.get("name", code), "rail": x.get("rail", "长线"),
                "shares": shares, "cost": round(px, 3), "close": round(px, 3),
                "pnl_pct": 0.0, "market_value": round(amount, 2),
                "stop_loss": x.get("stop_loss"), "take_profit_1": x.get("take_profit_1"),
                "take_profit_2": x.get("take_profit_2"), "note": x.get("reason", ""),
                # 2026-11-28 A2：逐笔记入规格版本号（回测/评估要绑定版本）
                "spec_version": SPEC_VERSION, "opened_at": datetime.now().isoformat(),
                "env_k": (_ENV or {}).get("env_k"), "shape": x.get("shape"),
                "risk_share": x.get("risk_share"),
            })
            tv = sum(p["shares"] * p["close"] for p in d["positions"])
            d["total_asset"] = round(d["cash"] + tv, 2)
            d["total_return_pct"] = round((d["total_asset"] / d["capital"] - 1) * 100, 2)
            d["as_of"] = datetime.now().isoformat()

            x["status"] = "executed"
            x["executed_at"] = datetime.now().isoformat()
            x["executed_price"] = px
            x["executed_shares"] = shares
            x["spec_version"] = SPEC_VERSION

            # 2026-11-24 新增：条件单成交后，把对应的 pending_order 标记为已成交，
            # 否则监控脚本下一轮仍会看到 status=active_pending → 重复写指令 → 重复买入。
            for o in d.get("pending_orders", []):
                if o.get("code") == code and o.get("status") == "active_pending":
                    o["status"] = "filled"
                    o["filled_at"] = datetime.now().isoformat()
                    o["filled_price"] = round(px, 3)
                    o["filled_shares"] = shares
                    o["filled_by"] = x["id"]
                    log(f"条件单 {code} 标记为 filled（成交价 {px}，{shares}股）")
                    break

            md += (f"### 买入 {code} {x.get('name','')}（自动执行 · {x['reason']}）\n"
                   f"- 数量: {shares}股\n- 成交价: ¥{px:.2f}\n- 金额: ¥{amount:,.2f}\n"
                   f"- 手续费: ¥{fee:.2f}\n- 止损: ¥{x.get('stop_loss')}\n- 目标: ¥{x.get('take_profit_1')}\n\n")
            notify.append(f"🔼 买入 {code} {x.get('name','')} {shares}股 @¥{px:.2f}｜金额 ¥{amount:,.0f}")

    save_positions(d)
    Path(DIRECTIVES).write_text(json.dumps(dirs, ensure_ascii=False, indent=2), encoding="utf-8")
    # 只在真正有成交 / 止损事件时写 trade_log（纯事件流）
    if md.strip():
        write_trade_log(md, date_str)

    errs = reconcile()
    if errs:
        # 2026-11-25 P0：原先对账异常只记日志就放过，导致 22 次重复平仓全程无人拦下。
        # 现在对账不通过 → 立即写盘并退出本轮，**不做任何交易动作**，
        # 同时推飞书告警（模拟盘的资金账不能自欺）。
        log(f"🚨 对账异常，中止本轮全部交易动作: {errs}")
        try:
            send_feishu("🚨 模拟盘对账异常（已中止本轮交易）",
                       [f"账本自检不通过，本轮不执行任何买卖：\n" + "\n".join(f"· {x}" for x in errs)])
        except Exception as e:
            log(f"⚠️ 对账告警推送失败: {e}")
        return 0

    if notify:
        notify.append(f"💰 总资产 ¥{d['total_asset']:,.2f}｜收益率 {d['total_return_pct']:+.2f}%｜现金 ¥{d['cash']:,.2f}")
        send_feishu("🤖 模拟盘自动执行", notify)
    log_quiet(f"执行完成，交易通知 {len(notify)} 条")
    if notify:
        log(f"✅ 执行完成，产生 {len(notify)} 条交易通知")
    return len(notify)


# ===== 2026-11-28 老大拍板：轮询改为 5 分钟一次 + 仅交易时段 =====
# 旧口径（名义 15s + 单轮行情拉取 ~55s → 实际 ~71s）全部作废。
# 新口径：5 分钟一轮，只在 9:30-11:30 / 13:00-15:00 扫描；
# 午休与盘前盘后不空转，直接睡到下一个时段边界。
POLL_INTERVAL = 300
TRADING_SESSIONS = [
    (dtime(9, 30), dtime(11, 30)),
    (dtime(13, 0), dtime(15, 0)),
]


def in_trading_session(now=None):
    """当前是否处于交易时段（工作日 9:30-11:30 / 13:00-15:00）"""
    now = now or datetime.now()
    if now.weekday() >= 5:      # 周末不开市
        return False
    t = now.time()
    return any(s <= t <= e for s, e in TRADING_SESSIONS)


def next_session_start(now=None):
    """下一个交易时段开始时间；当日已无时段则顺延到下一个**工作日**的 9:30"""
    now = now or datetime.now()
    t = now.time()
    if now.weekday() < 5:
        for s, _e in TRADING_SESSIONS:
            if t < s:
                return datetime.combine(now.date(), s)
    # 今日时段已过（或今日非工作日）→ 顺延到下一个工作日的第一段（跳过周末）
    d = now.date()
    for _ in range(7):
        d = d + timedelta(days=1)
        if d.weekday() < 5:
            break
    return datetime.combine(d, TRADING_SESSIONS[0][0])


def sleep_until_next_session(now=None):
    """睡到下一个交易时段边界（不逐秒空转）。返回实际睡到的时间点。"""
    now = now or datetime.now()
    target = next_session_start(now)
    secs = max(1, int((target - now).total_seconds()))
    log(f"😴 非交易时段，休眠 {secs}s 至 {target.strftime('%H:%M:%S')}")
    time.sleep(secs)
    return target


def watch_loop(interval=POLL_INTERVAL):
    """常驻模式：每 interval 秒扫描一次持仓，止损/止盈秒级响应"""
    import fcntl
    lock_path = "/tmp/sim_trade_executor.lock"
    lock_fd = open(lock_path, "w")
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (IOError, OSError):
        log("已有执行器实例在运行，watch 退出")
        return
    lock_fd.write(str(os.getpid()))
    lock_fd.flush()
    log(f"常驻监控启动 PID {os.getpid()}，扫描间隔 {interval}s（仅交易时段 9:30-11:30 / 13:00-15:00）")
    last_heartbeat = time.time()
    while True:
        # ===== 2026-11-28 老大拍板：非交易时段不扫描、不拉行情，直接睡到下一时段边界 =====
        if not in_trading_session():
            sleep_until_next_session()
            continue
        try:
            execute()
        except Exception as e:
            log(f"watch 轮询异常: {e}")
        # 心跳：每 10 分钟一条，证明常驻进程活着（只进运行日志，不写 trade_log）
        now_t = time.time()
        if now_t - last_heartbeat >= 600:
            last_heartbeat = now_t
            log(f"💓 常驻监控心跳（{interval}s 轮询中）")
        time.sleep(interval)


if __name__ == "__main__":
    # 安全门：非systemd环境必须显式设 SIM_LIVE=1 才能真写
    if os.environ.get("SIM_LIVE") != "1":
        print("⚠️ 无 SIM_LIVE=1，以只读模式运行（不写账本、不飞书）")
        sys.exit(0)
    if "--watch" in sys.argv:
        watch_loop()
    else:
        execute()
