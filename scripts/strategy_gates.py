"""策略闸门（2026-11-27 新增）

来源：159516 止损复盘（a_stock_plan/memory/strategies/20261127_001_159516止损复盘与止损策略改进.md）

159516 是龙爪真实盘的反面案例：
  - 11/20 建仓 3000 份 @0.528 = MA20 上方 +5.39%（下跌通道里的反弹票，追高建仓）
  - 11/24 加仓 5000 份 @0.529 = MA5 上方 +1.73%（无新信号，摊薄成本式加仓）
  - 11/26 14:12 全仓止损 @0.454（当日最低 0.453 击穿止损线 0.455）
  - 11/27 反弹到 0.497（+8.28%）→ 卖在地板上，8000 份差价 344 元

本模块把复盘结论变成机械闸门，在模拟盘执行器里直接拦截，而不是靠临场判断。

三条闸门：
  G1 建仓门槛：MA20 上方 > 3% 的反弹票禁止建仓
  G2 加仓门槛：禁止在 MA5 上方 > 2% 加仓；必须站上 MA20
  G3 止损安全垫：止损位距现价 < 1.2×ATR 时不允许一次性清仓，只能减半
  G3b MA20 破位重算：连续 2 日收在 MA20 下方且斜率向下 → 止损重算
"""

import json
import time
import urllib.request

ENTRY_MAX_MA20_DEVIATION = 3.0      # G1：反弹票建仓偏离 MA20 上限 %
ADD_MAX_MA5_DEVIATION = 2.0         # G2：加仓偏离 MA5 上限 %
ADD_MAX_MA20_DEVIATION = 3.0        # G2：加仓偏离 MA20 上限 %（与建仓同口径）
MIN_ATR_SAFETY_MULTIPLE = 1.2        # G3：止损安全垫最小 ATR 倍数
STOP_PROBE_ATR_MULTIPLE = 0.5        # 止损候选位：MA20 - 0.5×ATR
STOP_PROBE_LOOKBACK = 10             # 结构位取最近 N 日低点
TREND_MAX_MA20_DEVIATION = 8.0       # 趋势票追高上限 %
# 2026-11-28 Phase1 B4：MA20 破位减仓的破位根数（v1.2 §1.4）
MA20_DOWN_BREAK_BARS = 1             # 斜率向下 → 破 1 根即减仓
MA20_UP_BREAK_BARS = 2               # 斜率向上 → 连续 2 根才减仓
# 2026-11-28 Phase2 B3：反弹票的 60 日跌幅阈值（v1.3 §1.5 bounce_stock_chg60_threshold）
BOUNCE_STOCK_CHG60_THRESHOLD = -20.0
CACHE_TTL = 900                      # 15 分钟缓存

_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Referer': 'https://finance.sina.com.cn/',
}

_CACHE = {}


def _market_symbol(code):
    code = str(code)
    return f'sh{code}' if code.startswith(('5', '6', '7', '9')) else f'sz{code}'


def fetch_kline(code, need=60):
    """新浪日 K（240 分钟级别）。返回 list[{day,open,high,low,close}]，失败返回 []。"""
    key = f'kl:{code}'
    now = time.time()
    cached = _CACHE.get(key)
    if cached and now - cached[0] < CACHE_TTL:
        return cached[1]
    bars = []
    try:
        url = ('http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
               f'CN_MarketData.getKLineData?symbol={_market_symbol(code)}&scale=240&ma=5')
        req = urllib.request.Request(url, headers=_HEADERS)
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode('utf-8', 'ignore')
        data = json.loads(raw)
        if isinstance(data, list):
            for x in data:
                try:
                    bars.append({
                        'day': x.get('day'),
                        'open': float(x['open']), 'high': float(x['high']),
                        'low': float(x['low']), 'close': float(x['close']),
                    })
                except Exception:
                    continue
    except Exception:
        bars = []
    _CACHE[key] = (now, bars)
    return bars


def trend_metrics(code):
    """计算 MA5/MA10/MA20、MA20 斜率、ATR14、近 N 日低点。

    取数失败时 valid=False（调用方必须放行而不是拦截，避免数据源故障变成误拒）。
    """
    bars = fetch_kline(code, 60)
    if len(bars) < 30:
        return {'valid': False, 'reason': f'K线不足({len(bars)}根)'}
    closes = [b['close'] for b in bars]
    ma5 = sum(closes[-5:]) / 5
    ma10 = sum(closes[-10:]) / 10
    ma20 = sum(closes[-20:]) / 20
    ma30 = sum(closes[-30:]) / 30 if len(closes) >= 30 else None
    ma20_prev = sum(closes[-30:-10]) / 20
    slope = (ma20 / ma20_prev - 1) * 100 if ma20_prev > 0 else 0.0

    trs = []
    for i in range(1, len(bars)):
        h, l, pc = bars[i]['high'], bars[i]['low'], bars[i - 1]['close']
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    atr14 = sum(trs[-14:]) / 14 if len(trs) >= 14 else 0.0

    recent_low = min(b['low'] for b in bars[-STOP_PROBE_LOOKBACK:])
    ref = closes[-60] if len(closes) >= 60 else closes[0]
    chg60 = (closes[-1] / ref - 1) * 100 if ref > 0 else 0.0

    return {
        'valid': True, 'ma5': ma5, 'ma10': ma10, 'ma20': ma20, 'ma30': ma30,
        'ma20_slope': slope, 'atr14': atr14, 'recent_low': recent_low,
        'chg60': chg60, 'close': closes[-1], 'bars': len(bars),
    }


def is_bounce_stock(m):
    """反弹票判定：MA20 斜率向下，或 60 日跌幅 > 20%。

    2026-11-28 Phase2 B3：60 日跌幅阈值抽为常量 BOUNCE_STOCK_CHG60_THRESHOLD，
    并补进 v1.3 §1.5 参数表（此前代码硬编码 -20、文档未收录）。
    """
    if not m.get('valid'):
        return False
    return ((m.get('ma20_slope', 0) < 0)
            or (m.get('chg60', 0) < BOUNCE_STOCK_CHG60_THRESHOLD))


# 2026-11-28 Phase2 B11：轨道参数名统一为 v1.2 §1 的两轨（波段 / 趋势）
# 改前：rail='短线' / 持仓 rail='长线'
# 改后：rail='波段' / rail='趋势'；历史值自动归一（长线→波段、短线→波段、ETF→波段）
RAIL_ALIASES = {
    '长线': '波段', '短线': '波段', '短线/题材': '波段', '题材': '波段',
    '波段': '波段', '趋势': '趋势', 'ETF': '波段',
}


def normalize_rail(rail):
    """把历史轨道名归一到 v1.2 的两轨制（波段 / 趋势）。"""
    if not rail:
        return '波段'
    return RAIL_ALIASES.get(str(rail).strip(), '波段')


def check_entry_gate(code, price, rail='波段', m=None):
    """G1 建仓门槛。返回 (ok, reason)。取数失败 → ok=True。

    2026-11-28 Phase2 B11：参数名由 rail='短线' 改为 rail='波段'（两轨制）。
    """
    rail = normalize_rail(rail)
    m = m or trend_metrics(code)
    if not m.get('valid'):
        return True, f"[G1] 趋势数据不可用（{m.get('reason')}）→ 放行（不因取数故障误拒）"
    dev = (price / m['ma20'] - 1) * 100
    # 2026-11-28 Phase2 B11：按轨道取偏离上限（波段 3% / 趋势 8%，v1.2 §1.5）
    rail_cap = ENTRY_MAX_MA20_DEVIATION if rail == '波段' else TREND_MAX_MA20_DEVIATION
    if is_bounce_stock(m):
        if dev > ENTRY_MAX_MA20_DEVIATION:
            return False, (f"[G1] 反弹票禁止追高建仓：现价{price:.3f} 高于 MA20 {m['ma20']:.3f} "
                          f"{dev:+.2f}%（上限 +{ENTRY_MAX_MA20_DEVIATION}%）；"
                          f"MA20 斜率 {m['ma20_slope']:+.2f}%、60日 {m['chg60']:+.1f}%")
        return True, (f"[G1] 反弹票现价{price:.3f} 距 MA20 {m['ma20']:.3f} {dev:+.2f}% "
                      f"在 +{ENTRY_MAX_MA20_DEVIATION}% 内 → 放行")
    if dev > rail_cap:
        return False, (f"[G1] {rail}轨追高过远：现价{price:.3f} 高于 MA20 {m['ma20']:.3f} "
                      f"{dev:+.2f}%（上限 +{rail_cap}%）")
    return True, f"[G1] {rail}票 MA20 {m['ma20']:.3f} 偏离 {dev:+.2f}% → 放行"


def check_add_gate(code, price, avg_cost=None, m=None):
    """G2 加仓门槛。返回 (ok, reason)。"""
    m = m or trend_metrics(code)
    if not m.get('valid'):
        return True, f"[G2] 趋势数据不可用（{m.get('reason')}）→ 放行"
    dev_ma5 = (price / m['ma5'] - 1) * 100
    dev_ma20 = (price / m['ma20'] - 1) * 100
    if dev_ma5 > ADD_MAX_MA5_DEVIATION:
        return False, (f"[G2] 禁止追高加仓：现价{price:.3f} 高于 MA5 {m['ma5']:.3f} {dev_ma5:+.2f}% "
                      f"（上限 +{ADD_MAX_MA5_DEVIATION}%）→ 摊薄成本式加仓一律拒绝")
    if dev_ma20 < 0:
        return False, (f"[G2] 现价{price:.3f} 仍在 MA20 {m['ma20']:.3f} 下方 "
                      f"({dev_ma20:+.2f}%) → 下跌通道不加仓")
    if is_bounce_stock(m) and dev_ma20 > ADD_MAX_MA20_DEVIATION:
        return False, (f"[G2] 反弹票禁止追高加仓：现价{price:.3f} 高于 MA20 {m['ma20']:.3f} "
                      f"{dev_ma20:+.2f}%（上限 +{ADD_MAX_MA20_DEVIATION}%）；"
                      f"MA20 斜率 {m['ma20_slope']:+.2f}%、60日 {m['chg60']:+.1f}%")
    return True, (f"[G2] 现价{price:.3f} 距 MA5 {m['ma5']:.3f} {dev_ma5:+.2f}%、"
                  f"距 MA20 {m['ma20']:.3f} {dev_ma20:+.2f}% → 放行")


def stop_safety(price, stop_loss, m=None, code=None):
    """G3 止损安全垫。返回 dict。"""
    out = {'safe': True, 'cushion': None, 'atr': None, 'multiple': None, 'suggest': None}
    if not stop_loss:
        return out
    cushion = price - float(stop_loss)
    out['cushion'] = cushion
    m = m or (trend_metrics(code) if code else {'valid': False})
    if m.get('valid'):
        atr = m.get('atr14') or 0
        out['atr'] = atr
        if atr > 0:
            out['multiple'] = cushion / atr
            out['safe'] = out['multiple'] >= MIN_ATR_SAFETY_MULTIPLE
            cands = []
            if m.get('ma20'):
                cands.append(m['ma20'] - STOP_PROBE_ATR_MULTIPLE * atr)
            if m.get('recent_low'):
                cands.append(m['recent_low'] - STOP_PROBE_ATR_MULTIPLE * atr)
            if cands:
                out['suggest'] = max(cands)
    return out


def check_stop_gate(code, price, stop_loss, m=None):
    """G3 止损闸门：返回 (action, reason)，action ∈ {clear, half}。"""
    s = stop_safety(price, stop_loss, m=m, code=code)
    if s.get('atr') in (None, 0):
        return 'clear', "[G3] ATR 不可用 → 按原止损逻辑清仓"
    if s['safe']:
        return 'clear', (f"[G3] 安全垫 {s['cushion']:+.4f} = {s['multiple']:.2f}×ATR "
                         f"(≥{MIN_ATR_SAFETY_MULTIPLE}) → 允许清仓")
    return 'half', (f"[G3] 安全垫仅 {s['cushion']:+.4f} = {s['multiple']:.2f}×ATR "
                    f"(< {MIN_ATR_SAFETY_MULTIPLE}) → 只减半，不一次性清仓")


def ma20_break_recalc(code, m=None, consecutive_below=2, price=None):
    """MA20 破位重算止损。返回 (triggered, new_stop, reason)。

    2026-11-28 Phase1 B4（对齐 v1.2 §1.4 出场阶梯）：
      改前：仅「连续 ≥2 根收在 MA20 下方 且 MA20 斜率 < 0」才触发。
      改后：MA20 斜率向下 → 破 1 根即触发；MA20 斜率向上 → 连续 2 根才触发。
    新增级联防护（§4 口径）：price 传入时，新止损必须低于现价，
    否则下一轮轮询会立刻再触发 → 连续减半把仓位打光。
    """
    m = m or trend_metrics(code)
    if not m.get('valid'):
        return False, None, "[G3b] 趋势数据不可用"
    bars = fetch_kline(code, 60)
    if len(bars) < 30:
        return False, None, "[G3b] K线不足"
    below = 0
    for b in reversed(bars):
        if b['close'] < m['ma20']:
            below += 1
        else:
            break
    slope = m.get('ma20_slope', 0)
    # B4：斜率向下破 1 根 / 斜率向上连续 2 根
    need = MA20_DOWN_BREAK_BARS if slope < 0 else MA20_UP_BREAK_BARS
    if below < need:
        return False, None, (f"[G3b] 连续下方 {below} 日（需 {need} 日），MA20 斜率 "
                             f"{slope:+.2f}% → 不触发")
    atr = m.get('atr14') or 0
    cands = []
    if m.get('recent_low'):
        cands.append(m['recent_low'] - STOP_PROBE_ATR_MULTIPLE * atr)
    if m.get('ma20'):
        cands.append(m['ma20'] - STOP_PROBE_ATR_MULTIPLE * atr)
    if not cands:
        return False, None, "[G3b] 无候选止损位"
    new_stop = max(cands)
    # 级联防护：新止损必须低于现价，否则立即再触发（会连减至清仓）
    if price is not None and new_stop >= float(price):
        return False, None, (f"[G3b] 重算止损 {new_stop:.4f} ≥ 现价 {float(price):.4f} → "
                             f"拒绝写回（防触发级联）")
    return True, new_stop, (f"[G3b] 连续 {below} 日收在 MA20 {m['ma20']:.3f} 下方、斜率 "
                            f"{slope:+.2f}% → 止损重算为 {new_stop:.4f}")


# ============================================================
# 回补观察池（rebuy pool）
# 来源：老大 2026-11-27 拍板「卖出的票如果条件合适，还是可以接回来，不是清仓就抛弃」
# 机制：止损/取消清仓后，自动写一条回补记录；监控脚本按「新结构确认」门槛放行重买，
#       而不是把清仓标的永久拉黑。
# ============================================================

import os as _os
from pathlib import Path as _Path

REBUY_POOL_FILE = _os.environ.get(
    "SIM_REBUY_POOL",
    "/vol2/YDL/.openclaw/workspace/a_stock_plan/simulated/rebuy_pool.json")

DEFAULT_COOLDOWN_DAYS = {
    "closed_stop_loss": 2,   # 止损清仓：至少冷却 2 个交易日
    "cancelled": 1,          # 取消（仓位上限等）：冷却 1 个交易日
}
DEFAULT_REBUY_RATIO = 0.5    # 回补数量 = 原数量的一半（谨慎重入）


def load_rebuy_pool():
    try:
        with open(REBUY_POOL_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"note": "回补观察池", "entries": []}


def save_rebuy_pool(pool):
    pool.setdefault("entries", [])
    # 去重：同 code 只保留一条（新条目覆盖旧的 watching）
    seen, out = set(), []
    for e in pool["entries"]:
        if e.get("status") == "watching" and e["code"] in seen:
            continue
        seen.add(e["code"])
        out.append(e)
    pool["entries"] = out
    p = _Path(REBUY_POOL_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(pool, ensure_ascii=False, indent=2), encoding="utf-8")


def days_since(iso_ts, today=None):
    try:
        from datetime import datetime
        d0 = datetime.fromisoformat(str(iso_ts))
        d1 = datetime.fromisoformat(today) if today else datetime.now()
        return max(0, (d1.date() - d0.date()).days)
    except Exception:
        return 9999


def write_rebuy_entry(pool, code, name, closed_at, closed_price, reason,
                      original_shares, original_cost, extra=None):
    """止损/取消清仓后写入一条回补记录（由执行器在清仓分支调用）。"""
    pool.setdefault("entries", [])
    cool = DEFAULT_COOLDOWN_DAYS.get(reason, DEFAULT_COOLDOWN_DAYS["closed_stop_loss"])
    entry = {
        "code": code,
        "name": name,
        "closed_at": closed_at,
        "closed_price": closed_price,
        "close_reason": reason,
        "cooldown_days": cool,
        "original_shares": original_shares,
        "original_cost": original_cost,
        "rebuy_shares": int(-(-int(original_shares) * DEFAULT_REBUY_RATIO / 100) * 100) or 100,
        "status": "watching",
        "created_by": "sim_trade_executor auto-rebuy",
        "note": f"{reason} 清仓 @ {closed_price}；冷却 {cool} 日后按新结构确认再回补",
    }
    if extra:
        entry.update(extra)
    # 覆盖同 code 的旧 watching
    pool["entries"] = [e for e in pool["entries"]
                       if not (e.get("code") == code and e.get("status") == "watching")]
    pool["entries"].append(entry)
    return entry


def check_rebuy_gate(code, price, entry, m=None, same_time_ratio=None,
                     vol_threshold=1.0):
    """回补观察闸门：清仓标的是否「条件合适、可接回」。

    返回 (ok: bool, stage: str, reason: str)
      ok=True  放行回补（监控可推送 / 写指令）
      ok=False 仍在等待，stage ∈ {cooldown, setup_wait, pullback_wait,
                                  no_contraction, data_unavailable}

    门槛（清仓标的重入 = 重新建仓，按最严口径）：
      R1 冷却期：自 closed_at 起满 cooldown_days 个交易日
      R2 结构重建（仅止损类）：现价站上 MA20 且 MA20 斜率 >= 0
         —— 清仓是因为「结构破坏」，回补必须等新结构站上来，不接飞刀
      R3 不追高：现价距 MA20 偏离在趋势票 8% / 反弹票 3% 以内（复用 check_entry_gate 口径）
      R4 缩量确认（可选）：同时点量比 <= vol_threshold（监控传入，缺省跳过不误拒）
      R5 数据可用：MA 取数失败 → data_unavailable（放行判断但标记，避免误拒）
    """
    m = m or trend_metrics(code)
    stage, reason = "ok", ""
    if not m.get("valid"):
        return False, "data_unavailable", f"[回补] MA 数据不可用（{m.get('reason')}）→ 本轮不判，非误拒"

    # R1 冷却期
    cool = int(entry.get("cooldown_days", 1))
    elapsed = days_since(entry.get("closed_at"))
    if elapsed < cool:
        return False, "cooldown", (f"[回补] 冷却期未满：距 {entry.get('closed_at','?')[:16]} "
                                   f"仅 {elapsed} 日（需 {cool} 日），防同日反复止损")

    # R2 结构重建（止损类必须；取消类只要求不跌破取消线，见 R2b）
    if entry.get("close_reason") == "closed_stop_loss":
        above = price >= m["ma20"]
        slope_up = (m.get("ma20_slope") or 0) >= 0
        if not (above and slope_up):
            return False, "setup_wait", (f"[回补] 结构未重建：现价{price:.3f} "
                                         f"{'站上' if above else '未站上'}MA20 {m['ma20']:.3f}、"
                                         f"斜率 {m.get('ma20_slope',0):+.2f}% → 需站回 MA20 且斜率转正")

    # R2b 取消类：若有取消线，现价不得低于取消线
    cancel_below = entry.get("cancel_below")
    if cancel_below and price < cancel_below:
        return False, "setup_wait", (f"[回补] 现价{price:.3f} 已破取消线 {cancel_below} → 结构失效，先撤出观察")

    # R3 不追高（复用建仓口径）
    ok3, why3 = check_entry_gate(code, price, m=m)
    if not ok3:
        return False, "pullback_wait", f"[回补] {why3} → 等回踩再入"

    # R4 缩量（监控传入同时点量比；未传则跳过，不误拒）
    if same_time_ratio is not None and same_time_ratio > vol_threshold:
        return False, "no_contraction", (f"[回补] 量比 {same_time_ratio:.2f} > 阈值 {vol_threshold} → 未缩量，不接")

    return True, "ok", (f"[回补] 冷却{elapsed}日✓ 结构重建✓ 不追高✓"
                        + (f" 缩量✓" if same_time_ratio is not None else " 缩量未校验"))
