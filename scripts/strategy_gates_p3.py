"""Phase 3 新增闸门（C1-C6），对齐 v1.4 规格

来源：选股买入方法论_合并终稿_v1.3_LOCK_20261128.md §1.1/§1.3/§1.6 + Q1/Q5
- C1 check_env_gate()   环境闸门（K 系数）
- C2 check_shape_gate() 三形态判定（突破 / 回踩 / 企稳）
- C3 check_risk_sizing() 风险预算法仓位
- C4 reform_on_gap()    跳空改单（高开 >3% 突破单转回踩单；>7% 放弃；低开破支撑作废）
- C5 check_extreme_rules() E1-E7 极端行情硬规则
- C6 字段：rail / shape / risk_share / env_k

2026-11-28 老大拍板：执行器不做提速，实际轮询 ≈71s（名义 15s + 单轮行情拉取 ~55s），
回测按 71s 保守条件模拟。本模块所有"当日"口径均按 71s 采样近似。
"""
import json
import re
import time
import urllib.request
from datetime import datetime, timedelta

# ---------------------------------------------------------------- 参数（唯一真源：v1.4 §1）
# §1.1 环境闸门
ENV_INDEX_MA = 20
ENV_SLOPE_CONFIRM_DAYS = 2
ENV_UP_STOCKS_STRONG = 2000
ENV_UP_STOCKS_WEAK = 1000
ENV_TURNOVER_EXPAND = 1.2
ENV_TURNOVER_SHRINK = 0.8
ENV_LIMIT_UP_DOWN_RATIO_OK = 3.0
ENV_BROKEN_BOARD_RATE_MAX = 0.40
ENV_K_STRONG = 1.3
ENV_K_NORMAL = 1.0
ENV_K_WEAK = 0.6
ENV_K_RISK = 0.0
# 2026-11-28 v1.6 变更2：总仓上限 K=1.3 → 100%（牛市允许满仓）
#   K=1.0 → 60%；K=0.6 → 40%；K=0 → 0 不变
TOTAL_CAP_STRONG = 1.00
TOTAL_CAP_NORMAL = 0.60
TOTAL_CAP_WEAK = 0.40
CASH_ALERT_LOW = 0.30
CASH_ALERT_HIGH = 0.50
CASH_HARD_CONSTRAINT = False      # D1 裁定
BJ_INCLUDED = False               # D4 裁定：北交所不纳入

# §1.3 买入形态
PLATFORM_MIN_DAYS = 10
PLATFORM_MAX_DAYS = 30
PLATFORM_AMPLITUDE_MAX = 0.15
BREAKOUT_VOL_MULT = 1.3
BREAKOUT_BODY_RATIO_MIN = 0.50
BREAKOUT_UPPER_SHADOW_MAX = 0.50
BREAKOUT_POS20_MAX = 0.85
BREAKOUT_AMT_MIN_YI = 2.0
BREAKOUT_AMT_MIN_YI_KCB = 1.0
GAP_UP_REFORM_LIMIT = 0.03
GAP_UP_ABANDON_LIMIT = 0.07
GAP_DOWN_ABANDON_LIMIT = 0.02
BUY_LIMIT_PREMIUM = 1.005
PULLBACK_VOL_LOW = 0.60
PULLBACK_VOL_HIGH = 0.80
PULLBACK_LIMIT_VOL_MAX = 0.33
PULLBACK_WICK_BODY_MAX = 0.30
PULLBACK_DIST_TO_SUPPORT_MAX = 0.02
PULLBACK_BAND_WIDTH = 0.03
BASE_POS20_MAX = 0.20
BASE_SHRINK_DAYS = 3
BASE_SHRINK_VOL_MAX = 0.60
BASE_BOUNCE_VOL_MULT = 1.5
BASE_BOUNCE_BODY_MIN = 0.50
VALID_DAYS_BREAKOUT = 2
VALID_DAYS_PULLBACK = 3
VALID_DAYS_BASE = 2
RENEW_MAX = 1
FIRST_TRANCHE_RATIO = 0.3333
# 2026-11-28 v1.6：单票上限 25% → 30%（废除 1 万绝对上限，仓位是风险结果）
SINGLE_STOCK_CAP = 0.30
INDEX_DROP_CANCEL = 0.015
NO_NEW_BUY_AFTER = "14:50"

# §1.6 风险预算
RISK_PER_TRADE_SWING = 0.010
RISK_PER_TRADE_TREND = 0.008
CONCURRENT_RISK_CAP = 0.020
# 2026-11-28 v1.6 变更4：一手金额 ≤ 单票上限（不再是固定 1 万）
#   机械过滤：一手金额 > 单票上限的股票直接跳过
ONE_LOT_CAP_YUAN = 10000
# 2026-11-28 v1.6 变更3：组合风险敞口上限（占总资金比例）
PORTFOLIO_RISK_CAP = 0.06
# 2026-11-28 v1.6 变更2：各 K 系数的总仓上限（K=1.3 牛市允许满仓）
TOTAL_CAP_BY_K = {1.3: 1.00, 1.0: 0.60, 0.6: 0.40, 0.0: 0.00}

# E6 单票当日跌幅清仓线
E6_DROP_PCT = -9.0

_HEADERS = {'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn/'}
_CACHE = {}
_CACHE_TTL = 300


def _cached(key, producer, ttl=_CACHE_TTL):
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = producer()
    _CACHE[key] = (now, val)
    return val


# ============================================================
# C1 环境闸门
# ============================================================
def fetch_market_overview():
    """全市场概览：指数涨跌幅、上涨/下跌家数、成交额、涨停/跌停家数。

    数据源：
      - 腾讯 qt.gtimg.cn：指数收盘/涨跌幅（主源，2026-12-04 起）
      - 东财 push2 ulist.np：成交额、上涨/下跌家数（可选，返 0 时视为无效）
      - tushare limit_list_d：涨停池 / 跌停池（U / Z）；返空时回退东财 push2ex
    取数失败返回 {}（调用方必须放行，不能因数据源故障误拒）。

    2026-12-04 P0 修复（东财指数接口返 0 → 环境闸门误判）：
      东财 push2 ulist.np 的 f3(涨跌幅)/f104(上涨家数)/f105(下跌家数)/f6(成交额)
      实测全部返回 0（f2 收盘价正常），导致：
        · 指数涨跌幅 = 0.00% → E1(≤-3%) 永不触发；
        · 上涨家数 = 0 → C1 误判「weak / K=0.6 / 总仓上限 40%」；
      修复：指数涨跌幅改用腾讯 qt.gtimg.cn（与执行器 fetch_quotes 同源），
            东财字段仅在非 0 时采信。
    """
    def _producer():
        out = {}
        # ---- 指数：腾讯 qt.gtimg.cn（主源）----
        # ⚠️ 涨跌幅必须用 (close - prev_close)/prev_close 自算：
        #    腾讯 parts[32] 是「涨跌幅」字段，但盘前（集合竞价前）该字段会退化成
        #    0.00 / -0.00，且 parts[31] 才是涨跌额。直接读 parts[32] 会拿到
        #    「指数 0.00%」→ E1(≤-3%) 永不触发、C1 强弱分级判断错。
        try:
            req = urllib.request.Request(
                'https://qt.gtimg.cn/q=sh000001,sz399001,sz399006,sh000300',
                headers={'User-Agent': 'Mozilla/5.0'})
            raw = urllib.request.urlopen(req, timeout=12).read().decode('gbk', errors='replace')
            for line in raw.strip().split('\n'):
                m = re.search(r'v_(\w+)="([^"]+)"', line)
                if not m:
                    continue
                parts = m.group(2).split('~')
                if len(parts) < 40:
                    continue
                code = m.group(1)[2:]
                try:
                    close = float(parts[3])
                    prev = float(parts[4])
                    if close <= 0 or prev <= 0:
                        continue
                    out[code] = {
                        'close': close,
                        'prev_close': prev,
                        'pct': (close - prev) / prev * 100.0,
                        'quote_time': parts[30],
                    }
                except (ValueError, IndexError):
                    continue
            out['_index_source'] = 'tencent qt.gtimg.cn'
        except Exception:
            pass
        # ---- 东财：上涨家数 / 下跌家数（可选，仅采信严格大于 0 的值）----
        # 说明：东财 push2 指数接口实测 f3/f6/f104/f105 常返 0 或上一交易日陈值，
        #      故**不再用于指数涨跌幅**；这里只取上涨/下跌家数，且必须 > 0 才采信。
        #      取不到就留 None → C1 跳过强弱分级，保持 normal(K=1.0)，不做误判。
        try:
            url = ('http://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2'
                   '&secids=1.000001'
                   '&fields=f12,f104,f105')
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            j = json.loads(urllib.request.urlopen(req, timeout=15).read().decode())
            for it in ((j.get('data') or {}).get('diff') or []):
                code = it.get('f12')
                if not code:
                    continue
                tgt = out.setdefault(code, {})
                if it.get('f104') and it.get('f104') > 0:
                    tgt['up_stocks'] = it.get('f104')
                if it.get('f105') and it.get('f105') > 0:
                    tgt['down_stocks'] = it.get('f105')
        except Exception:
            pass
        # 涨停/跌停家数
        #
        # 2026-12-04 P0 修复（tushare key 失效导致 E4 误触发 → 硬禁全部开仓）：
        #   tushare limit_list_d 自 2026-12-04 起近 6 日全部返空（实测 len=0），
        #   导致 _limit_up 恒为 0 → C1/E4 判定「涨停仅 0 家 且指数下跌」→ 环境 risk 级，
        #   **硬禁全部新开仓**（11/30、12/01、12/02、12/03 连续 4 个交易日）。
        #   但实际市况正常：12/03 全市场 91 只涨停、上涨 3533 家、中位 +0.55%。
        #   → 纯数据源失效造成的误杀，不是行情判断。
        #   修复：tushare 返空时回退东方财富 push2ex 涨停/跌停池
        #        （与 morning_data_collect.py 的兜底源保持一致）。
        #   ⚠️ 东财 getTopicZTPool 的 date 参数生效，但响应体 qdate 恒等于服务器当天
        #      （实测请求 20261127 也返回 qdate=20261204），不可信 →
        #      交易日必须取「请求的 date」，不能用 qdate。
        #      盘前 date=今天 → 返回 0 只（正确，此时确实还没涨停）。
        lu = ld = None
        lu_date = ld_date = None
        try:
            import sys as _sys, os as _os
            _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
            from tushare_client import get_client
            cli = get_client()
            d = datetime.now().strftime("%Y%m%d")
            df = cli.limit_list_d(trade_date=d)
            if df is not None and len(df):
                vc = df['limit'].value_counts().to_dict()
                lu = int(vc.get('U', 0))
                ld = int(vc.get('Z', 0))
                lu_date = ld_date = d
                out['_limit_source'] = 'tushare limit_list_d'
        except Exception:
            pass

        # tushare 不可用 / 返空 → 东方财富 push2ex 兜底
        if lu is None:
            try:
                _H = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
                      'Referer': 'https://quote.eastmoney.com/'}

                def _zt_count(topic, d):
                    # ⚠️ sort 参数是必需的：实测去掉 sort=fbt:asc → 东财返回 0 只（静默假空）。
                    #   涨停池 sort=fbt:asc（首次封板时间升序），跌停池 sort=fund:asc（封单额降序）。
                    _sort = 'fbt%3Aasc' if topic == 'getTopicZTPool' else 'fund%3Aasc'
                    url = ('https://push2ex.eastmoney.com/' + topic
                           + '?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt'
                           + f'&Pageindex=0&pagesize=800&sort={_sort}&date={d}')
                    req = urllib.request.Request(url, headers=_H)
                    raw = urllib.request.urlopen(req, timeout=15).read().decode()
                    pool = ((json.loads(raw).get('data') or {}).get('pool') or [])
                    return len(pool)

                today = datetime.now().strftime('%Y%m%d')
                # 涨停：盘前当日池为空属正常 → 回溯到最近有数据的交易日
                for back in range(0, 6):
                    d = (datetime.now() - timedelta(days=back)).strftime('%Y%m%d')
                    n = _zt_count('getTopicZTPool', d)
                    if n:
                        lu, lu_date = n, d
                        break
                # 跌停：同样回溯
                for back in range(0, 6):
                    d = (datetime.now() - timedelta(days=back)).strftime('%Y%m%d')
                    n = _zt_count('getTopicDTPool', d)
                    if n:
                        ld, ld_date = n, d
                        break
                if lu is not None:
                    out['_limit_source'] = 'eastmoney push2ex'
                    out['_limit_up'] = lu
                    out['_limit_down'] = ld if ld is not None else 0
                    out['_limit_date'] = lu_date
                    out['_limit_down_date'] = ld_date
                    out['_limit_is_today'] = (lu_date == today)
            except Exception:
                pass
        return out
    return _cached('mkt_overview', _producer, 300)


def check_env_gate(market=None, capital=None, cash=None, total_position_value=None):
    """C1 环境闸门。返回 dict：
        {ok, env_k, env_level, reason, cap_limit, cash_ratio, warnings[]}
    ok=False 表示**禁止新开仓**（E 级极端行情）；cap_limit 是总仓位告警线（软约束）。
    """
    m = market if market is not None else fetch_market_overview()
    out = {'ok': True, 'env_k': ENV_K_NORMAL, 'env_level': 'normal',
           'reason': '', 'cap_limit': TOTAL_CAP_NORMAL,
           'cash_ratio': None, 'warnings': []}
    if not m:
        out['reason'] = "[C1] 市场概览取数失败 → 按 normal 放行（不因数据故障误拒）"
        out['warnings'].append(out['reason'])
        return out

    # 涨跌幅：沪深300 优先，回落创业板指
    pct = None
    for key in ('000300', '000001', '399001', '399006'):
        if m.get(key) and m[key].get('pct') is not None:
            pct = m[key]['pct']
            break
    up = m.get('000001', {}).get('up_stocks')
    amount = m.get('000001', {}).get('amount')

    # ① 极端：指数单日大跌 → 直接 risk 级
    if pct is not None and pct <= -3.0:
        out.update(ok=False, env_k=ENV_K_RISK, env_level='risk', cap_limit=0.0,
                   reason=f"[C1] 指数单日 {pct:+.2f}% ≤ -3% → 环境 risk，禁新开仓")
        return out
    # ② 跌停家数 ≥1000 或跌停/涨停比 ≥5 → risk
    lu, ld = m.get('_limit_up', 0), m.get('_limit_down', 0)
    if ld >= 1000 or (lu > 0 and ld / lu >= 5):
        out.update(ok=False, env_k=ENV_K_RISK, env_level='risk', cap_limit=0.0,
                   reason=f"[C1] 跌停 {ld} 家 / 涨停 {lu} 家（比 {ld/max(lu,1):.1f}）→ 环境 risk，禁新开仓")
        return out
    # ③ 涨停家数 <20 且全市场连续 2 日下跌 → K=0（E4）
    if lu < 20 and pct is not None and pct < 0:
        out.update(ok=False, env_k=ENV_K_RISK, env_level='risk', cap_limit=0.0,
                   reason=f"[C1] 涨停仅 {lu} 家 且指数下跌 {pct:+.2f}% → 环境 risk（E4 形态）")
        return out

    # ④ 正常分级：上涨家数
    if up is not None:
        if up >= ENV_UP_STOCKS_STRONG:
            out.update(env_k=ENV_K_STRONG, env_level='strong', cap_limit=TOTAL_CAP_STRONG)
        elif up <= ENV_UP_STOCKS_WEAK:
            out.update(env_k=ENV_K_WEAK, env_level='weak', cap_limit=TOTAL_CAP_WEAK)
        else:
            out.update(env_k=ENV_K_NORMAL, env_level='normal', cap_limit=TOTAL_CAP_NORMAL)
    out['reason'] = (f"[C1] 环境 {out['env_level']}（K={out['env_k']}，"
                     f"上涨家数 {up if up is not None else 'N/A'}，"
                     f"指数 {pct:+.2f}% ，涨停 {lu}/跌停 {ld}）")

    # ⑤ 仓位/现金告警线（软约束，只告警不拦 —— D1 裁定）
    if capital and cash is not None:
        cr = cash / capital
        out['cash_ratio'] = round(cr, 4)
        if cr < CASH_ALERT_LOW:
            out['warnings'].append(f"[C1] 现金比例 {cr:.1%} < 告警线 {CASH_ALERT_LOW:.0%}（软约束，不拦单）")
    if capital and total_position_value is not None:
        pr = total_position_value / capital
        if pr > out['cap_limit']:
            out['warnings'].append(f"[C1] 总仓位 {pr:.1%} > 告警线 {out['cap_limit']:.0%}（软约束，不拦单）")
    if out['warnings']:
        out['reason'] += "｜" + "｜".join(out['warnings'])
    return out


# ============================================================
# C2 三形态判定
# ============================================================
def _kline(code, need=60):
    """日 K（新浪）。返回 list[{day,open,high,low,close,volume}]。"""
    def _producer():
        bars = []
        try:
            sym = f'sh{code}' if str(code).startswith(('5', '6', '7', '9')) else f'sz{code}'
            url = ('http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                   f'CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=5')
            req = urllib.request.Request(url, headers=_HEADERS)
            raw = urllib.request.urlopen(req, timeout=15).read().decode('utf-8', 'ignore')
            _j = json.loads(raw)
            for x in (_j if isinstance(_j, list) else []):
                try:
                    bars.append({
                        'day': x.get('day'),
                        'open': float(x['open']), 'high': float(x['high']),
                        'low': float(x['low']), 'close': float(x['close']),
                        'volume': float(x.get('volume') or 0),
                    })
                except Exception:
                    continue
        except Exception:
            bars = []
        return bars
    return _cached(f'k:{code}', _producer, 600)


def check_shape_gate(code, bars=None, amount_yi=None, is_kcb=None):
    """C2 三形态判定。返回 dict：
        {shape, ok, reason, breakout_level, support_level, detail{}}
    shape ∈ {'突破','回踩','企稳', None}；None = 三形态均不成立（不放行）。
    """
    bs = bars if bars is not None else _kline(code, 60)
    if not bs:
        bs = []
    out = {'shape': None, 'ok': False, 'reason': '', 'breakout_level': None,
           'support_level': None, 'detail': {}}
    if not bs or len(bs) < 25:
        out['reason'] = f"[C2] K线不足（{len(bs) if bs else 0} 根）→ 三形态无法判定"
        return out

    last = bs[-1]
    closes = [b['close'] for b in bs]
    highs = [b['high'] for b in bs]
    lows = [b['low'] for b in bs]
    vols = [b['volume'] for b in bs]
    ma20 = sum(closes[-20:]) / 20
    pos20 = (last['close'] - min(lows[-20:])) / (max(highs[-20:]) - min(lows[-20:]) or 1)
    body = abs(last['close'] - last['open'])
    rng = (last['high'] - last['low']) or 1
    upper_shadow = (last['high'] - max(last['open'], last['close'])) / rng
    vol_avg5 = sum(vols[-6:-1]) / 5 if len(vols) > 6 else (vols[-1] or 1)
    vol_ratio = (vols[-1] / vol_avg5) if vol_avg5 else 1.0
    out['detail'] = {'pos20': round(pos20, 3), 'body_ratio': round(body / rng, 3),
                     'upper_shadow': round(upper_shadow, 3), 'vol_ratio': round(vol_ratio, 3),
                     'ma20': round(ma20, 4)}

    # --- 突破形态：平台上沿 + 放量 + 实体足够 + 上影不过长 + 不在高位 ---
    win = bs[-(PLATFORM_MAX_DAYS + 1):-1]
    if len(win) >= PLATFORM_MIN_DAYS:
        plat_high = max(b['high'] for b in win)
        plat_low = min(b['low'] for b in win)
        amp = (plat_high - plat_low) / plat_low if plat_low else 1
        if (amp <= PLATFORM_AMPLITUDE_MAX
                and last['close'] > plat_high
                and vol_ratio >= BREAKOUT_VOL_MULT
                and body / rng >= BREAKOUT_BODY_RATIO_MIN
                and upper_shadow <= BREAKOUT_UPPER_SHADOW_MAX
                and pos20 <= BREAKOUT_POS20_MAX):
            amt_ok = True
            if amount_yi is not None:
                need = BREAKOUT_AMT_MIN_YI_KCB if is_kcb else BREAKOUT_AMT_MIN_YI
                amt_ok = amount_yi >= need
            if amt_ok:
                out.update(shape='突破', ok=True,
                           breakout_level=round(plat_high, 4), support_level=round(ma20, 4),
                           reason=(f"[C2] 突破形态：收盘{last['close']:.3f} > 平台上沿{plat_high:.3f}，"
                                   f"量比{vol_ratio:.2f}≥{BREAKOUT_VOL_MULT}，实体比{body/rng:.2f}≥"
                                   f"{BREAKOUT_BODY_RATIO_MIN}，上影{upper_shadow:.2f}≤"
                                   f"{BREAKOUT_UPPER_SHADOW_MAX}，pos20 {pos20:.2f}≤{BREAKOUT_POS20_MAX}"))
                return out

    # --- 回踩形态：到支撑位 + 缩量 + 不破支撑 ---
    support = min(lows[-20:])
    dist = (last['close'] - support) / support if support else 0
    if (last['close'] >= support
            and dist <= PULLBACK_DIST_TO_SUPPORT_MAX
            and PULLBACK_VOL_LOW <= vol_ratio <= PULLBACK_VOL_HIGH
            and upper_shadow <= PULLBACK_WICK_BODY_MAX):
        out.update(shape='回踩', ok=True, support_level=round(support, 4),
                   breakout_level=round(max(highs[-20:]), 4),
                   reason=(f"[C2] 回踩形态：收盘{last['close']:.3f} 距支撑{support:.3f} {dist:+.2%}≤"
                           f"{PULLBACK_DIST_TO_SUPPORT_MAX:.0%}，量比{vol_ratio:.2f}∈"
                           f"[{PULLBACK_VOL_LOW},{PULLBACK_VOL_HIGH}]，上影{upper_shadow:.2f}≤"
                           f"{PULLBACK_WICK_BODY_MAX}"))
        return out

    # --- 企稳形态：低位缩量后放量反弹 ---
    shrink_ok = all(vols[-BASE_SHRINK_DAYS + i] <= vols[-BASE_SHRINK_DAYS + i + 1] * BASE_SHRINK_VOL_MAX
                    for i in range(BASE_SHRINK_DAYS - 1)) if len(vols) > BASE_SHRINK_DAYS else False
    base_low = min(lows[-BASE_SHRINK_DAYS:])
    base_high = max(highs[-BASE_SHRINK_DAYS:])
    base_pos = (last['close'] - base_low) / (base_high - base_low or 1)
    if (pos20 <= BASE_POS20_MAX and base_pos >= BASE_POS20_MAX
            and shrink_ok and vol_ratio >= BASE_BOUNCE_VOL_MULT
            and body / rng >= BASE_BOUNCE_BODY_MIN):
        out.update(shape='企稳', ok=True, support_level=round(base_low, 4),
                   breakout_level=round(max(highs[-20:]), 4),
                   reason=(f"[C2] 企稳形态：pos20 {pos20:.2f}≤{BASE_POS20_MAX}，"
                           f"{BASE_SHRINK_DAYS}日缩量成立，放量比{vol_ratio:.2f}≥"
                           f"{BASE_BOUNCE_VOL_MULT}，实体比{body/rng:.2f}≥{BASE_BOUNCE_BODY_MIN}"))
        return out

    out['reason'] = (f"[C2] 三形态均不成立（pos20 {pos20:.2f}，量比 {vol_ratio:.2f}，"
                     f"实体比 {body/rng:.2f}，上影 {upper_shadow:.2f}）")
    return out


# ============================================================
# C3 风险预算法仓位
# ============================================================
def check_risk_sizing(capital, price, stop_price, rail='波段',
                       existing_positions=None, today_new_risk=0.0,
                       portfolio_risk_used=0.0, quotes=None):
    """C3 风险预算仓位（v1.6）。返回 dict：
        {shares, risk_budget, per_share_risk, cap_shares, lot_shares, ok, reason, risk_share}
    公式（v1.6）：
        每股风险 R = 买入价 − 止损价
        风险预算 B = 总资金 × 1%（波段）/ 0.8%（趋势）
        N = min( floor(B/R/100)*100, floor(30%×总资金/买入价/100)*100, floor(单票上限/买入价/100)*100 )
    硬约束：
        - 组合风险敞口 ≤ 总资金 × 6%（portfolio_risk_used 为**本轮动态重算**的现有敞口）
        - 同日新开仓 Σ(每股风险×股数) ≤ 总资金 2%
    """
    capital = float(capital or 0)
    price = float(price or 0)
    stop_price = float(stop_price or 0)
    rail = '趋势' if str(rail) in ('趋势', 'trend') else '波段'
    out = {'ok': False, 'shares': 0, 'risk_budget': 0.0, 'per_share_risk': 0.0,
           'cap_shares': 0, 'lot_shares': 0, 'risk_share': 0.0, 'reason': ''}
    if capital <= 0 or price <= 0:
        out['reason'] = "[C3] 资金或价格无效 → 不下单"
        return out
    if stop_price <= 0 or stop_price >= price:
        out['reason'] = (f"[C3] 止损价 {stop_price} 无效（须低于买入价 {price}）→ "
                         "不按风险预算下单（避免无止损裸仓）")
        return out

    r = price - stop_price
    ratio = RISK_PER_TRADE_TREND if rail == '趋势' else RISK_PER_TRADE_SWING
    budget = capital * ratio
    n_theory = int(budget / r / 100) * 100
    # v1.6 变更1：单票上限 = 30% × 总资金（废除 1 万绝对上限）
    cap_shares = int((capital * SINGLE_STOCK_CAP) / price / 100) * 100
    # v1.6 变更4：一手金额 ≤ 单票上限（不再是固定 1 万）
    lot_cap_yuan = capital * SINGLE_STOCK_CAP
    lot_shares = int(lot_cap_yuan / price / 100) * 100
    shares = max(0, min(n_theory, cap_shares, lot_shares))

    out.update(risk_budget=round(budget, 2), per_share_risk=round(r, 4),
               cap_shares=cap_shares, lot_shares=lot_shares,
               risk_share=round(ratio, 4))
    if shares <= 0:
        out['reason'] = (f"[C3] 风险预算 {budget:.0f} ÷ 每股风险 {r:.3f} = {n_theory} 股，"
                         f"但 30% 上限只允许 {cap_shares} 股、一手≤{lot_cap_yuan:,.0f} 只允许 {lot_shares} 股 → 不下单")
        return out

    # v1.6 变更3：组合风险敞口硬约束（≤ 总资金 6%）
    # portfolio_risk_used 是**本轮动态重算**的现有组合敞口（现价−止损）×股数 之和
    pf_cap = capital * PORTFOLIO_RISK_CAP
    pf_used = float(portfolio_risk_used or 0.0)
    if pf_used >= pf_cap:
        out['reason'] = (f"[C3·v1.6] 组合风险敞口 {pf_used:.0f} 已达上限 {pf_cap:.0f}"
                         f"（总资金 {capital:,.0f} × {PORTFOLIO_RISK_CAP:.0%}）→ 不开新仓")
        return out
    add_risk = r * shares
    if pf_used + add_risk > pf_cap:
        allow = pf_cap - pf_used
        new_shares = int(allow / r / 100) * 100
        if new_shares <= 0:
            out['reason'] = (f"[C3·v1.6] 组合敞口剩余额度 {allow:.0f} 不足 1 手 → 不开新仓"
                             f"（已用 {pf_used:.0f} / 上限 {pf_cap:.0f}）")
            return out
        out['reason'] = (f"[C3·v1.6] 组合敞口收敛：{shares} → {new_shares} 股"
                         f"（已用 {pf_used:.0f} / 上限 {pf_cap:.0f}，单票风险 {r:.3f}）")
        shares = new_shares

    # 同日并发风险上限
    used = float(today_new_risk or 0.0)
    add_risk = r * shares
    if used + add_risk > capital * CONCURRENT_RISK_CAP:
        allow = capital * CONCURRENT_RISK_CAP - used
        if allow <= 0:
            out['reason'] = (f"[C3] 同日新开仓风险已用 {used:.0f}，达上限 "
                             f"{capital*CONCURRENT_RISK_CAP:.0f} → 不开新仓")
            return out
        new_shares = int(allow / r / 100) * 100
        if new_shares <= 0:
            out['reason'] = f"[C3] 同日剩余风险额度 {allow:.0f} 不足 1 手 → 不开新仓"
            return out
        out['reason'] = (f"[C3] 同日风险上限收敛：{shares} → {new_shares} 股"
                         f"（已用 {used:.0f} / 上限 {capital*CONCURRENT_RISK_CAP:.0f}）")
        shares = new_shares

    out.update(ok=True, shares=shares,
               reason=(out['reason'] + "｜" if out['reason'] else "") +
                     (f"[C3] {rail}轨：预算 {budget:.0f}({ratio:.1%}) ÷ 每股风险 {r:.3f} = "
                      f"{n_theory} 股；30%上限 {cap_shares} 股；一手≤{lot_cap_yuan:,.0f} {lot_shares} 股 "
                      f"→ 取 {shares} 股（风险 {r*shares:.0f}）"))
    return out


# ============================================================
# C4 跳空改单
# ============================================================
def reform_on_gap(shape, prev_close, open_price, breakout_level=None,
                  support_level=None, buy_limit_premium=BUY_LIMIT_PREMIUM):
    """C4 跳空处理。返回 dict：{action, new_shape, new_max_price, reason}
    action ∈ {'keep','reform','abandon','void'}
      - 高开 ≤3%        → keep（突破单按突破位×1.005 挂单）
      - 高开 >3% 且 ≤7% → reform（突破单转回踩单，改挂支撑位）
      - 高开 >7%        → abandon（放弃本次买入）
      - 低开 >2% 破支撑 → void（条件单作废）
    """
    out = {'action': 'keep', 'new_shape': shape, 'new_max_price': None, 'reason': ''}
    if not prev_close or not open_price:
        out['reason'] = "[C4] 无前收/开盘价 → 保持原指令"
        return out
    gap = (open_price - prev_close) / prev_close

    if gap > GAP_UP_ABANDON_LIMIT:
        out.update(action='abandon', new_shape=None,
                   reason=f"[C4] 高开 {gap:+.2%} > {GAP_UP_ABANDON_LIMIT:.0%} → 放弃本次买入")
        return out
    if gap > GAP_UP_REFORM_LIMIT:
        if shape == '突破' and support_level:
            new_max = round(support_level * buy_limit_premium, 4)
            out.update(action='reform', new_shape='回踩', new_max_price=new_max,
                       reason=(f"[C4] 高开 {gap:+.2%} > {GAP_UP_REFORM_LIMIT:.0%} → "
                               f"突破单转回踩单，改挂支撑位 {support_level:.3f}×{buy_limit_premium}"))
        elif shape == '突破':
            out.update(action='keep', new_shape=shape,
                       reason=(f"[C4] 高开 {gap:+.2%} > {GAP_UP_REFORM_LIMIT:.0%}，"
                               f"形态为突破但指令缺 support_level → 保持原价单不加价"))
        else:
            out.update(action='keep', new_shape=shape,
                       reason=(f"[C4] 高开 {gap:+.2%} > {GAP_UP_REFORM_LIMIT:.0%}，"
                               f"形态为 {shape}（非突破）→ 保持原价单不加价"))
        return out
    if gap < -GAP_DOWN_ABANDON_LIMIT and support_level and open_price < support_level:
        out.update(action='void', new_shape=None,
                   reason=(f"[C4] 低开 {gap:+.2%} 跌破支撑 {support_level:.3f} → 条件单作废"))
        return out
    if shape == '突破' and breakout_level:
        out['new_max_price'] = round(breakout_level * buy_limit_premium, 4)
    out['reason'] = f"[C4] 跳空 {gap:+.2%} 在容忍区间内 → 保持 {shape} 单" + (
        f"，限价 {out['new_max_price']}" if out['new_max_price'] else "")
    return out


# ============================================================
# C5 E1-E7 极端行情硬规则
# ============================================================
def check_extreme_rules(code=None, pct=None, market=None, is_trading_day=True,
                        quotes=None, finance_bomb=None):
    """C5 E1-E7。返回 dict：{blocked, rule, action, reason}
    action ∈ {'allow','cancel_buys','freeze_buys','clear_position','stop_trading'}
    """
    out = {'blocked': False, 'rule': None, 'action': 'allow', 'reason': ''}

    # E7 非交易日
    if not is_trading_day:
        out.update(blocked=True, rule='E7', action='stop_trading',
                   reason='[C5] E7 非交易日 → 不生成指令、不跑下单')
        return out

    m = market if market is not None else fetch_market_overview()

    # E5 数据异常
    if quotes is not None:
        bad = [c for c, q in (quotes or {}).items()
               if not q or q.get('price') is None or float(q.get('price') or 0) <= 0]
        if bad:
            out.update(blocked=True, rule='E5', action='stop_trading',
                       reason=f"[C5] E5 数据异常（报价≤0/缺失：{bad[:3]}）→ 禁止下单，仅监控持仓")
            return out

    # E3 个股黑天鹅
    if finance_bomb:
        out.update(blocked=True, rule='E3', action='clear_position',
                   reason=f"[C5] E3 个股黑天鹅：{finance_bomb} → 立即清仓（不等次日）")
        return out

    # E6 单票当日跌幅 ≥9%
    if pct is not None and float(pct) <= E6_DROP_PCT:
        out.update(blocked=True, rule='E6', action='clear_position',
                   reason=f"[C5] E6 个股当日跌幅 {float(pct):+.2f}% ≤ {E6_DROP_PCT}% → 当日清仓")
        return out

    # E1 指数单日 ≤-3%
    idx_pct = None
    for key in ('000300', '000001', '399001', '399006'):
        if m.get(key) and m[key].get('pct') is not None:
            idx_pct = m[key]['pct']
            break
    if idx_pct is not None and idx_pct <= -3.0:
        out.update(blocked=True, rule='E1', action='cancel_buys',
                   reason=f"[C5] E1 指数单日 {idx_pct:+.2f}% ≤ -3% → 当日全部买单作废，持仓只执行止损")
        return out

    # E2 跌停家数 ≥1000 或跌停/涨停比 ≥5
    lu, ld = m.get('_limit_up', 0), m.get('_limit_down', 0)
    if ld >= 1000 or (lu > 0 and ld / lu >= 5):
        out.update(blocked=True, rule='E2', action='freeze_buys',
                   reason=f"[C5] E2 跌停 {ld} 家 / 涨停 {lu} 家 → 冻结全部买单，持仓仅止损不加仓")
        return out

    # E4 涨停家数 <20 且全市场连续 2 日下跌
    if lu < 20 and idx_pct is not None and idx_pct < 0:
        out.update(blocked=True, rule='E4', action='freeze_buys',
                   reason=f"[C5] E4 涨停仅 {lu} 家且指数下跌 → 环境降 K=0，只保留减仓单")
        return out

    out['reason'] = f"[C5] 无极端规则触发（指数 {idx_pct if idx_pct is not None else 'N/A'}，涨停 {lu}/跌停 {ld}）"
    return out


# ============================================================
# C6 字段规范
# ============================================================
DIRECTIVE_REQUIRED_FIELDS = ('code', 'action', 'reason', 'rail', 'shape',
                             'risk_share', 'max_price', 'valid_until', 'not_before')


def normalize_directive_fields(d):
    """C6 补齐 directive 字段（rail/shape/risk_share 等），返回补齐后的副本。"""
    out = dict(d or {})
    out.setdefault('rail', '波段')
    out.setdefault('shape', None)
    out.setdefault('risk_share', None)
    out.setdefault('env_k', None)
    if out.get('action') == 'buy':
        out.setdefault('max_price', None)
        out.setdefault('valid_until', None)
        out.setdefault('not_before', None)
    return out


def validate_directive(d):
    """C6 校验：买入指令必须带 rail/shape/risk_share，缺字段直接拒。"""
    missing = [f for f in ('rail', 'shape', 'risk_share')
               if (d or {}).get('action') == 'buy' and d.get(f) in (None, '')]
    if missing:
        return False, f"[C6] 买入指令缺字段 {missing} → 拒绝执行"
    return True, f"[C6] 字段齐全：rail={d.get('rail')} shape={d.get('shape')} risk_share={d.get('risk_share')}"
