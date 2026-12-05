#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""晨报数据采集器 —— 把原来子 agent 现场「读源码 + 逐个取数」的 100+ 轮
压缩成「一次调用 → 一个 JSON」。

2026-11-27 新增（灵爪）：
  背景：晨报子 agent 101 轮、6.74M prompt 累加，根因是每次都现场
  grep/tail 源码再逐条 curl/取数。本模块把晨报需要的全部数据一次性取全，
  子 agent 只需读一个 JSON + 写分析文字。

口径原则（沿用现行生产脚本，不发明新口径）：
  - 行情双源：scripts/quote_fetch.py fetch_dual()（腾讯 + 新浪，逐字段校验）
  - 涨停池/连板/北向：tushare 咸鱼镜像（T+1，最新为上一交易日）
  - 板块/龙虎榜：同花顺 iFinD（scripts/ths_client.py）
  - 持仓：a_stock_plan/simulated/positions.json（唯一持仓口径来源）
  - 北向只输出成交额，**不冒充净流入**（2024-08-19 起交易所不再实时披露）

失败策略：任一数据块失败 → 该块标记 unavailable 并记录 error，
        **不中断整体采集**，让报告里能如实写「该数据不可用」而不是整篇缺失。
        双源校验若出现 mismatch → 保留 mismatch 清单，报告必须显式披露。
"""
import json
import os
import statistics
import sys
import time
from datetime import datetime, timedelta

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(SCRIPTS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

# ---------------------------------------------------------------- 指数清单
IDX_CODES = [
    'sh000001',  # 上证指数
    'sz399001',  # 深证成指
    'sz399006',  # 创业板指
    'sh000688',  # 科创50
    'sh000300',  # 沪深300
    'sh000905',  # 中证500
    'sz399102',  # 创业板综
]
IDX_NAMES = {
    'sh000001': '上证指数', 'sz399001': '深证成指', 'sz399006': '创业板指',
    'sh000688': '科创50', 'sh000300': '沪深300', 'sh000905': '中证500',
    'sz399102': '创业板综',
}
# tushare 对应 ts_code
IDX_TS = {
    'sh000001': '000001.SH', 'sz399001': '399001.SZ', 'sz399006': '399006.SZ',
    'sh000688': '000688.SH', 'sh000300': '000300.SH', 'sh000905': '000905.SH',
    'sz399102': '399102.SZ',
}

# 机器人/物理AI 链 ETF（用于算 MA20 偏离与斜率）
ROBOT_ETFS = [
    ('159530.SZ', '机器人ETF'),
    ('562500.SH', '机器人50ETF'),
    ('159272.SZ', '机器人ETF基金'),
    ('159050.SZ', '机器人ETF基金'),
]

# 核心持仓/条件单相关标的
WATCH_CODES = ['sh512690', 'sh605488']

SINA_BULK_URL = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
                 'Market_Center.getHQNodeData?page={p}&num=100&sort=changepercent'
                 '&asc=0&node=hs_a&symbol=&_s_r_a=page')

# 各数据块的独立超时（秒），避免单块卡死拖垮整体
BLOCK_TIMEOUT = {
    'quote': 40, 'index_ma': 90, 'limit_pool': 90, 'market_width': 90,
    'hsgt': 90, 'sectors': 90, 'positions': 20, 'services': 20, 'candidate': 20,
}


def _err(e):
    return f'{type(e).__name__}: {e}'


# ------------------------------------------------------ 交易时段守卫
def trading_guard():
    """判断当前是否处于 A 股交易时段。

    晨报在盘前 08:31 生成，此时 quote_fetch 拉到的「实时」报价 = 上一交易日收盘
    （尚未开盘），这是正确的「昨收定格值」口径。

    但如果本脚本在盘中被误跑，fetch_dual 抓到的是**当日盘中价**，与晨报
    应采用的「昨收定格值」口径不符（且当日最低/量比等日内极值在盘中
    也不可作为盘前判定依据）。

    因此：盘中运行 → 报告必须显式标注数据为盘中实时值，不得冒充盘前口径。
    """
    now = datetime.now()
    wd, hm = now.weekday(), now.hour * 60 + now.minute
    is_workday = wd < 5
    # 09:30-11:30, 13:00-15:00
    in_session = is_workday and ((570 <= hm < 690) or (780 <= hm < 900))
    # 集合竞价 09:15-09:30
    in_auction = is_workday and 555 <= hm < 570
    return {
        'now': now.strftime('%Y-%m-%d %H:%M:%S'),
        'is_workday': is_workday,
        'in_session': in_session,
        'in_auction': in_auction,
        'is_premarket': is_workday and hm < 555,
        'warning': ('⚠️ 本脚本在【交易时段内】运行，行情为当日盘中实时价，'
                    '不适用于盘前「昨收定格值」口径。'
                    if in_session else
                    ('⚠️ 集合竞价时段，行情可能不完整。' if in_auction else None)),
    }


# ------------------------------------------------------------------ 1. 指数双源
def collect_quote():
    """指数 + 持仓标的 实时快照，双源校验。"""
    out = {'available': False, 'items': {}, 'verify': {}, 'error': None}
    try:
        from quote_fetch import fetch_dual
        codes = IDX_CODES + WATCH_CODES
        merged, verify = fetch_dual(codes)
        ok = [c for c in codes if c in merged]
        for c in ok:
            m = merged[c]
            out['items'][c] = {
                'name': IDX_NAMES.get(c, c),
                'close': m.get('close'), 'prev': m.get('prev'),
                'open': m.get('open'), 'high': m.get('high'), 'low': m.get('low'),
                'pct': round(m.get('pct', 0), 2),
                'ts': m.get('ts'), 'vol': m.get('vol'), 'amt': m.get('amt'),
                'dual_verified': m.get('dual_verified'),
                'dual_fields_checked': m.get('dual_fields_checked'),
                'sina_close': m.get('sina_close'),
            }
        out['verify'] = {
            'ok_count': len(verify.get('ok', [])),
            'total_checked': len(verify.get('ok', [])) + len(verify.get('mismatch', [])),
            'mismatch': verify.get('mismatch', []),
            'only_tencent': verify.get('only_tencent', []),
            'only_sina': verify.get('only_sina', []),
            'no_sina_data': verify.get('no_sina_data', []),
        }
        out['available'] = bool(ok)
    except Exception as e:
        out['error'] = _err(e)
    # 2026-12-04 新增：候选池标的当前价（双源校验）
    # 晨报要逐条判断条件单/候选股区间，必须有「今天的价格」，
    # 不能拿 11/27 评估 JSON 里的旧价当现价。
    try:
        from quote_fetch import fetch_dual
        pool_codes = []
        base = os.path.join(WORKSPACE, 'a_stock_plan/daily')
        for cand_dir in sorted(os.listdir(base), reverse=True)[:12]:
            dd = os.path.join(base, cand_dir)
            if not os.path.isdir(dd):
                continue
            for f in sorted(os.listdir(dd)):
                if f.startswith('候选股评估') and f.endswith('.json'):
                    with open(os.path.join(dd, f), encoding='utf-8') as fh:
                        for row in json.load(fh):
                            c = str(row.get('code') or '')
                            if len(c) == 6:
                                pool_codes.append(('sh' if c[0] in '56' else 'sz') + c)
                    break
            if pool_codes:
                break
        if pool_codes:
            merged2, verify2 = fetch_dual(pool_codes)
            cq = {}
            for c in pool_codes:
                m = merged2.get(c)
                if not m:
                    continue
                cq[c] = {'close': m.get('close'), 'prev': m.get('prev'),
                         'open': m.get('open'), 'high': m.get('high'), 'low': m.get('low'),
                         'pct': round(m.get('pct', 0), 2),
                         'dual_verified': m.get('dual_verified')}
            out['candidate_quotes'] = cq
            out['candidate_quote_verify'] = {
                'ok_count': len(verify2.get('ok', [])),
                'mismatch': verify2.get('mismatch', []),
            }
    except Exception as e:
        out['candidate_quotes_error'] = _err(e)
    return out


# ------------------------------------------------------- 2. 指数 MA5/MA20/斜率
def _ma_slope(closes):
    """MA20 的 10 日斜率（%）：最近 10 日 MA20 的线性回归斜率/当前 MA20。"""
    if len(closes) < 30:
        return None
    mas = []
    for i in range(20, len(closes) + 1):
        mas.append(sum(closes[i - 20:i]) / 20.0)
    if len(mas) < 10:
        return None
    ys = mas[-10:]
    n = len(ys)
    xs = list(range(n))
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0 or my == 0:
        return None
    return round(num / den / my * 100, 2)


def collect_index_ma():
    """指数 MA5 / MA20 / 偏离 / MA20斜率（tushare index_daily，T+1）。"""
    out = {'available': False, 'items': {}, 'error': None, 'trade_date': None}
    try:
        import tushare_client as t
        c = t.get_client()
        for code, ts_code in IDX_TS.items():
            df = c.index_daily(ts_code=ts_code)
            if df is None or len(df) == 0:
                continue
            df = df.sort_values('trade_date')
            closes = [float(x) for x in df['close'].tolist()]
            if len(closes) < 20:
                continue
            ma5 = round(sum(closes[-5:]) / 5.0, 2)
            ma20 = round(sum(closes[-20:]) / 20.0, 2)
            slope = _ma_slope(closes)
            out['items'][code] = {
                'name': IDX_NAMES.get(code, code),
                'ma5': ma5, 'ma20': ma20,
                'bias_ma20': round((closes[-1] - ma20) / ma20 * 100, 2),
                'ma20_slope_10d': slope,
                'close_from_history': closes[-1],
            }
            out['trade_date'] = str(df['trade_date'].iloc[-1])
        out['available'] = bool(out['items'])
    except Exception as e:
        out['error'] = _err(e)
    # 2026-12-04 兜底：tushare 咸鱼镜像 key 全部失效
    # （active_ip_limit_exceeded + permission_denied）→ index_daily 返 0 行。
    # 主源同花顺 iFinD 指数日K（/api/a-share-index/prices/historical，start/end 毫秒时间戳）。
    if not out['items']:
        out = _index_ma_ifind(out)
    return out


def _index_ma_ifind(out):
    """指数 MA5/MA20/偏离/斜率 —— iFinD 兜底源。

    2026-12-04 新增。tushare index_daily 失效（key 限额）时启用。
    iFinD 返回 date_ms + close_price，按日期升序后与 tushare 口径一致自算均线。
    """
    out = dict(out or {})
    out['items'] = {}
    out['source'] = 'ifind'
    try:
        from ths_client import _run
        end_ms = int(time.time() * 1000)
        start_ms = end_ms - 90 * 24 * 3600 * 1000
        idx_ts = {
            'sh000001': '000001.SH', 'sz399001': '399001.SZ', 'sz399006': '399006.SZ',
            'sh000688': '000688.SH', 'sh000300': '000300.SH', 'sh000905': '000905.SH',
            'sz399102': '399102.SZ',
        }
        for code, ts_code in idx_ts.items():
            d = _run(['raw', '/api/a-share-index/prices/historical',
                      f'thscode={ts_code}', 'interval=1d',
                      f'start={start_ms}', f'end={end_ms}'], timeout=90)
            items = (d or {}).get('item') or []
            rows = sorted(items, key=lambda x: x.get('date_ms') or 0)
            closes = [float(x['close_price']) for x in rows if x.get('close_price')]
            if len(closes) < 20:
                continue
            ma5 = round(sum(closes[-5:]) / 5.0, 2)
            ma20 = round(sum(closes[-20:]) / 20.0, 2)
            # 近 6 个交易日收盘/涨跌幅/成交额（供报告做环比对比表）
            hist = []
            for i in range(len(rows) - 1, max(len(rows) - 7, 0) - 1, -1):
                x = rows[i]
                prev_c = float(rows[i - 1]['close_price']) if i > 0 and rows[i - 1].get('close_price') else None
                c = float(x['close_price'])
                hist.append({
                    'date': datetime.fromtimestamp(x['date_ms'] / 1000).strftime('%Y%m%d'),
                    'close': round(c, 2),
                    'pct': round((c - prev_c) / prev_c * 100, 2) if prev_c else None,
                    'turnover_yi': round(float(x.get('turnover') or 0) / 1e8, 1),
                })
            out['items'][code] = {
                'name': IDX_NAMES.get(code, code),
                'ma5': ma5, 'ma20': ma20,
                'bias_ma20': round((closes[-1] - ma20) / ma20 * 100, 2),
                'ma20_slope_10d': _ma_slope(closes),
                'close_from_history': closes[-1],
                'hist': hist,
            }
            out['trade_date'] = datetime.fromtimestamp(
                rows[-1]['date_ms'] / 1000).strftime('%Y%m%d')
        out['available'] = bool(out['items'])
        if not out['available'] and not out.get('error'):
            out['error'] = 'iFinD 指数日K返回空'
    except Exception as e:
        out['error'] = _err(e)
        out['available'] = False
    return out


# ------------------------------------------- 3. 涨停池 + 连板梯队（tushare）
def collect_limit_pool():
    out = {'available': False, 'trade_date': None, 'source': None, 'limit_up': [],
           'limit_down': [], 'limit_break': [], 'max_streak': 0, 'streak_hist': {},
           'error': None}
    # ---- 主源：同花顺 iFinD 涨停/跌停/炸板池（当日实时，AGENTS 主源） ----
    try:
        from ths_client import _run
        def fetch_pages(path):
            items, page = [], 1
            while True:
                d = _run(['raw', path, 'limit=50', f'page={page}'], timeout=60)
                if not isinstance(d, dict) or d.get('_code') is not None or d.get('_error'):
                    break
                its = d.get('item') or []
                items += its
                pages = ((d.get('pagination') or {}).get('pages')) or 1
                if page >= pages or not its:
                    break
                page += 1
            return items
        up_items = fetch_pages('/api/a-share/special-data/limit-up-pool')
        if up_items:
            out['limit_up'] = [
                {'code': (it.get('thscode') or '').split('.')[0], 'name': it.get('name'),
                 'streak': int(it.get('continue_day_cnt') or 1),
                 'limit_amount': it.get('seal_money'), 'board': it.get('continue_day_text'),
                 'reason': it.get('limit_up_reason'), 'limit_up_time': it.get('limit_up_time')}
                for it in up_items]
            hist = {}
            for it in out['limit_up']:
                hist[it['streak']] = hist.get(it['streak'], 0) + 1
            out['streak_hist'] = hist
            out['max_streak'] = max(hist) if hist else 0
            out['limit_up_count'] = len(out['limit_up'])
            out['streak_ge2_count'] = sum(v for k, v in hist.items() if k >= 2)
            out['trade_date'] = datetime.now().strftime('%Y%m%d')
            out['source'] = 'hithink-finance limit-up-pool (今日实时)'
            down_items = fetch_pages('/api/a-share/special-data/limit-down-pool')
            out['limit_down'] = [
                {'code': (it.get('thscode') or '').split('.')[0], 'name': it.get('name'),
                 'streak': int(it.get('continue_day_cnt') or 1)}
                for it in down_items]
            out['limit_down_count'] = len(out['limit_down'])
            br_items = fetch_pages('/api/a-share/special-data/limit-break-pool')
            out['limit_break'] = [
                {'code': (it.get('thscode') or '').split('.')[0], 'name': it.get('name'),
                 'reason': it.get('limit_up_reason') or it.get('limit_reason')}
                for it in br_items]
            out['limit_break_count'] = len(out['limit_break'])
            out['available'] = True
            return out
        out['error'] = 'iFinD 涨停池返回空'
    except Exception as e:
        out['error'] = f'iFinD: {_err(e)}'
    # ---- 兜底：tushare limit_list_d（当日 T 数据，盘中/收盘后通常已出） ----
    try:
        import tushare_client as t
        c = t.get_client()
        today = datetime.now().strftime('%Y%m%d')
        df = None
        found_date = None
        # 优先当日；若当日未出再回溯，但必须标记 stale
        for back in range(0, 6):
            d = (datetime.now() - timedelta(days=back)).strftime('%Y%m%d')
            x = c.limit_list_d(trade_date=d)
            if x is not None and len(x) > 0:
                df, found_date = x, d
                if d == today:
                    break
        if df is None:
            out['error'] = ((out['error'] + ' | ') if out['error'] else '') + 'tushare 近 6 日无数据'
            # 2026-12-04 兜底：tushare key 全失效 → 东方财富涨停池（push2ex）
            return _limit_pool_eastmoney(out)
        out['trade_date'] = found_date
        out['is_today'] = (found_date == today)
        u = df[df['limit'] == 'U']
        dn = df[df['limit'] == 'D']
        zk = df[df['limit'] == 'Z'] if 'Z' in set(df['limit']) else df.iloc[0:0]
        out['limit_up'] = [
            {'code': r['ts_code'].split('.')[0], 'name': r.get('name'),
             'streak': int(r.get('limit_times') or 1), 'limit_amount': r.get('limit_amount'),
             'industry': r.get('industry'), 'fd_amount': r.get('fd_amount'),
             'amount': r.get('amount'), 'turnover_ratio': r.get('turnover_ratio'),
             'open_times': r.get('open_times'), 'first_time': r.get('first_time'),
             'last_time': r.get('last_time')}
            for _, r in u.iterrows()]
        out['limit_down'] = [
            {'code': r['ts_code'].split('.')[0], 'name': r.get('name'),
             'streak': int(r.get('limit_times') or 1), 'industry': r.get('industry')}
            for _, r in dn.iterrows()]
        out['limit_break'] = [
            {'code': r['ts_code'].split('.')[0], 'name': r.get('name'),
             'industry': r.get('industry'), 'open_times': r.get('open_times'),
             'first_time': r.get('first_time'), 'fd_amount': r.get('fd_amount'),
             'amount': r.get('amount')}
            for _, r in zk.iterrows()]
        out['limit_break_count'] = len(out['limit_break'])
        hist = {}
        for _, r in u.iterrows():
            k = int(r.get('limit_times') or 1)
            hist[k] = hist.get(k, 0) + 1
        out['streak_hist'] = hist
        out['max_streak'] = max(hist) if hist else 0
        out['limit_up_count'] = len(out['limit_up'])
        out['limit_down_count'] = len(out['limit_down'])
        out['streak_ge2_count'] = sum(v for k, v in hist.items() if k >= 2)
        # 行业分布（tushare 自带 industry 字段）
        try:
            out['industry_hist'] = {k: int(v) for k, v in u['industry'].value_counts().items()}
        except Exception:
            out['industry_hist'] = {}
        # 连板天梯（limit_step）：精确到「几只几板」
        try:
            st = c.limit_step(trade_date=found_date)
            if st is not None and len(st):
                out['ladder'] = [
                    {'code': r['ts_code'].split('.')[0], 'name': r.get('name'),
                     'nums': int(r.get('nums') or 1)}
                    for _, r in st.iterrows()]
                out['ladder_count'] = len(out['ladder'])
        except Exception:
            out['ladder'] = []
        out['source'] = ('tushare limit_list_d (当日 %s)' % found_date if out['is_today']
                         else 'tushare limit_list_d (T+1 兜底 %s，非当日)' % found_date)
        out.setdefault('ladder', [])
        out['available'] = True
        out['error'] = ((out['error'] + ' | 已用 tushare 兜底') if out['error'] else 'iFinD 不可用，tushare 兜底')
        if not out['is_today']:
            # 陈旧数据不得冒充当日：显式标记
            out['stale'] = True
            out['error'] += ' | ⚠️该数据非当日（%s），不可当作今日情绪使用' % found_date
    except Exception as e:
        out['error'] = ((out['error'] + ' | ') if out['error'] else '') + f'tushare: {_err(e)}'
    return out


# --------------------------------------------- 4. 全市场宽度（新浪行情中心）
def collect_market_width():
    out = {'available': False, 'error': None}
    try:
        import requests
        rows = []
        for p in range(1, 60):
            u = SINA_BULK_URL.format(p=p)
            try:
                d = requests.get(u, headers={'User-Agent': 'Mozilla/5.0',
                                             'Referer': 'https://finance.sina.com.cn/'},
                                 timeout=20).json()
            except Exception:
                break
            if not d:
                break
            rows += d
            if len(d) < 100:
                break
        if not rows:
            out['error'] = '新浪行情中心返回空'
            return out

        def cap(sym):
            # 北交所 30%；科创板(68)/创业板(30) 20%；主板 10%
            if sym.startswith('bj'):
                return 30
            return 20 if sym.startswith(('sz30', 'sh68')) else 10

        up = dn = 0
        pcts = []
        amt = 0.0
        for x in rows:
            try:
                c = float(x['changepercent'])
            except Exception:
                continue
            pcts.append(c)
            sym = x.get('symbol', '')
            cp = cap(sym)
            # 2026-11-27 P0 修复：原来用 `c >= cp - 0.3` 判涨停，会把「涨幅在
            # 涨停阈值下方 0.3% 以内」的未封板股全部计入 —— 11/27 因此虚报
            # 「全市场涨停 925」，而真实封板仅 ~445（tushare 封板 U 417）。
            # 改为按「成交价 == 涨停价」严格判定，并剔除北交所（30% 涨跌幅、
            # 流动性与主市场不同，单列统计）。
            if sym.startswith('bj'):
                continue
            try:
                trade = float(x.get('trade'))
                settle = float(x.get('settlement'))
            except Exception:
                trade = settle = None
            if trade is not None and settle:
                lim = round(settle * (1 + cp / 100.0), 2)
                if trade >= lim - 0.011:
                    up += 1
                if trade <= round(settle * (1 - cp / 100.0), 2) + 0.011:
                    dn += 1
            else:
                # 无现价字段时退回涨幅判定（保守，不加容差）
                if c >= cp:
                    up += 1
                if c <= -cp:
                    dn += 1
            try:
                amt += float(x.get('amount') or 0)
            except Exception:
                pass
        adv = sum(1 for c in pcts if c > 0)
        dec = sum(1 for c in pcts if c < 0)
        out.update({
            'total': len(rows),
            'limit_up': up, 'limit_down': dn,
            'advance': adv, 'decline': dec, 'flat': len(pcts) - adv - dec,
            'median_pct': round(statistics.median(pcts), 2) if pcts else None,
            'amount_yi': round(amt / 1e8),
        })
        out['available'] = True
    except Exception as e:
        out['error'] = _err(e)
    return out


def _limit_pool_history(days=6):
    """涨停池近 N 个交易日概览（家数 / 连板高度 / 封板额）—— 供报告做环比表。

    2026-12-04 新增。东财 getTopicZTPool 的 date 参数生效（实测），
    但 qdate 字段恒为服务器当天，不可靠 —— 交易日一律取请求日期。
    """
    hist = []
    try:
        import requests
        H = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
             'Referer': 'https://quote.eastmoney.com/'}
        d0 = datetime.now()
        for back in range(0, days):
            d = (d0 - timedelta(days=back)).strftime('%Y%m%d')
            url = ('https://push2ex.eastmoney.com/getTopicZTPool'
                   '?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt'
                   '&Pageindex=0&pagesize=800&sort=fbt%3Aasc'
                   f'&date={d}')
            try:
                r = requests.get(url, headers=H, timeout=25).json()
            except Exception:
                continue
            pool = (r.get('data') or {}).get('pool') or []
            if not pool:
                continue
            streaks = [int(x.get('lbc') or 1) for x in pool]
            sh = {}
            for k in streaks:
                sh[k] = sh.get(k, 0) + 1
            seal = 0.0
            for x in pool:
                try:
                    seal += float(x.get('fund') or 0)
                except Exception:
                    pass
            hist.append({
                'trade_date': d,
                'limit_up': len(pool),
                'max_streak': max(streaks),
                'streak_ge2': sum(v for k, v in sh.items() if k >= 2),
                'streak_hist': {str(k): v for k, v in sorted(sh.items())},
                'seal_yi': round(seal / 1e8, 2),
            })
    except Exception:
        pass
    return hist


def _limit_pool_eastmoney(out):
    """涨停池 —— 东方财富 push2ex 兜底源。

    2026-12-04 新增。iFinD 涨停池返空 + tushare limit_list_d key 失效时启用。
    东财 getTopicZTPool 字段：c=代码 n=名称 lbc=连板数 fbt=首次封板时间
    lbt=最后封板时间 fund=封单金额 hybk=行业板块 zbc=炸板次数 hs=换手率
    """
    out = dict(out or {})
    out['limit_up'] = []
    out['streak_hist'] = {}
    out['max_streak'] = 0
    try:
        import requests
        H = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
             'Referer': 'https://quote.eastmoney.com/'}
        today = datetime.now().strftime('%Y%m%d')
        # 2026-12-04 实测结论（重要，别再改错）：
        #   · 请求参数 date **是生效的**：date=20261203 → 12/03 的 88 只；
        #     date=20261202 → 12/02 的 85 只；盘前 date=20261204 → 0 只（正确）。
        #   · 响应体 qdate 字段**不可信**：无论请求哪天，qdate 恒等于服务器当天
        #     （实测请求 20261127 也返回 qdate=20261204）。
        # 因此交易日必须取「请求的 date」，不能用 qdate，否则会把 12/03 的池子
        # 标成 12/04。
        for back in range(0, 6):
            d = (datetime.now() - timedelta(days=back)).strftime('%Y%m%d')
            url = ('https://push2ex.eastmoney.com/getTopicZTPool'
                   '?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt'
                   f'&Pageindex=0&pagesize=800&sort=fbt%3Aasc&date={d}')
            try:
                r = requests.get(url, headers=H, timeout=25).json()
            except Exception:
                continue
            data = r.get('data') or {}
            pool = data.get('pool') or []
            if not pool:
                continue
            # 交易日 = 请求的 date（qdate 恒为服务器当天，不可靠）
            out['trade_date'] = d
            out['is_today'] = (d == today)
            out['source'] = 'eastmoney push2ex 涨停池 (%s)' % d
            up = []
            hist = {}
            for x in pool:
                streak = int(x.get('lbc') or 1)
                up.append({
                    'code': x.get('c'), 'name': x.get('n'),
                    'streak': streak,
                    'limit_amount': x.get('fund'),
                    'industry': x.get('hybk'),
                    'amount': x.get('amount'),
                    'turnover_ratio': x.get('hs'),
                    'open_times': x.get('zbc'),
                    'first_time': x.get('fbt'), 'last_time': x.get('lbt'),
                })
                hist[streak] = hist.get(streak, 0) + 1
            out['limit_up'] = up
            out['streak_hist'] = hist
            out['max_streak'] = max(hist) if hist else 0
            out['limit_up_count'] = len(up)
            out['streak_ge2_count'] = sum(v for k, v in hist.items() if k >= 2)
            out['industry_hist'] = {}
            for x in up:
                ind = x.get('industry') or '未知'
                out['industry_hist'][ind] = out['industry_hist'].get(ind, 0) + 1
            out['available'] = True
            out['error'] = ((out.get('error') + ' | ') if out.get('error') else '') + '已用东财兜底'
            if not out['is_today']:
                out['stale'] = True
                out['error'] += ' | ⚠️该数据为最近交易日（%s）收盘口径，非今日盘中' % d
            # 近 6 个交易日涨停池概览（供报告做环比表）
            out['history'] = _limit_pool_history(6)
            return out
        out['error'] = ((out.get('error') + ' | ') if out.get('error') else '') + '东财涨停池近 6 日无数据'
    except Exception as e:
        out['error'] = ((out.get('error') + ' | ') if out.get('error') else '') + _err(e)
    out['available'] = False
    return out


def _hsgt_eastmoney(out):
    """沪深港通 —— 东方财富 RPT_MUTUAL_DEAL_HISTORY 兜底源。

    2026-12-04 新增。tushare moneyflow_hsgt key 失效时启用。
    口径与 tushare 一致：北向 = 单边买入成交额（**非净流入**），南向 = 真净流入。
    """
    out = dict(out or {})
    out['series'] = []
    try:
        import hsgt_verified as hv
        series = []
        for i in range(0, 12):
            d = (datetime.now() - timedelta(days=i)).strftime('%Y-%m-%d')
            try:
                em = hv.eastmoney_hsgt(d)
            except Exception:
                em = None
            if not em:
                continue
            series.append({
                'trade_date': d.replace('-', ''),
                'north_deal_wan': em.get('north_deal_wan'),
                'sh_deal_wan': em.get('sh_deal_wan'),
                'sz_deal_wan': em.get('sz_deal_wan'),
                'south_net_wan': em.get('south_net_wan'),
            })
        if series:
            out['series'] = series
            out['available'] = True
            out['source'] = 'eastmoney RPT_MUTUAL_DEAL_HISTORY'
            out['semantics'] = {
                'north': '北向单边买入成交额（万元）—— 非净流入',
                'south': '南向净流入（万元）',
            }
            out['error'] = ((out.get('error') + ' | ') if out.get('error') else '') + '已用东财兜底'
    except Exception as e:
        out['error'] = ((out.get('error') + ' | ') if out.get('error') else '') + _err(e)
    if not out['series']:
        out['available'] = False
    return out


# ---------------------------------------------------------- 5. 北向/南向资金
def collect_hsgt():
    out = {'available': False, 'error': None, 'series': [], 'semantics': None}
    try:
        import tushare_client as t
        c = t.get_client()
        days = [(datetime.now() - timedelta(days=i)).strftime('%Y%m%d')
                for i in range(0, 12)]
        series = []
        for d in days:
            df = c.moneyflow_hsgt(trade_date=d)
            if df is None or len(df) == 0:
                continue
            row = df.iloc[0]
            series.append({
                'trade_date': d,
                'ggt_ss': row.get('ggt_ss'),      # 港股通(上海)
                'ggt_sz': row.get('ggt_sz'),      # 港股通(深圳)
                'hgt': row.get('hgt'),            # 沪股通
                'sgt': row.get('sgt'),            # 深股通
            })
        if series:
            out['series'] = series
            out['available'] = True
    except Exception as e:
        out['error'] = _err(e)
    # 2026-12-04 兜底：tushare moneyflow_hsgt key 全失效 → 东方财富
    # RPT_MUTUAL_DEAL_HISTORY（口径同 tushare：北向=成交额，南向=净流入）
    if not out['series']:
        out = _hsgt_eastmoney(out)
    return out


# ----------------------------------------------------- 6. 板块 + 龙虎榜（iFinD）
def collect_sectors():
    out = {'available': False, 'limit_up_reasons': [], 'dragon_tiger': [],
           'error': None}
    try:
        from ths_client import _run
        def fetch_pages(path):
            items, page = [], 1
            while True:
                d = _run(['raw', path, 'limit=50', f'page={page}'], timeout=60)
                if not isinstance(d, dict) or d.get('_code') is not None or d.get('_error'):
                    break
                its = d.get('item') or []
                items += its
                pages = ((d.get('pagination') or {}).get('pages')) or 1
                if page >= pages or not its:
                    break
                page += 1
            return items
        items = fetch_pages('/api/a-share/special-data/limit-up-pool')
        if items:
            out['limit_up_reasons'] = [
                {'code': it.get('thscode'), 'name': it.get('name'),
                 'reason': it.get('limit_up_reason') or it.get('reason'),
                 'streak': it.get('continue_day_cnt'),
                 'board': it.get('continue_day_text'),
                 'limit_amount': it.get('seal_money')}
                for it in items
            ]
            out['available'] = True
        else:
            out['error'] = 'iFinD 涨停池返回空'
            # iFinD 不可用时：用 tushare 当日 limit_list_d 的 industry 字段做主线行业分布兜底
            try:
                import tushare_client as t
                c = t.get_client()
                today = datetime.now().strftime('%Y%m%d')
                df = c.limit_list_d(trade_date=today)
                if df is not None and len(df):
                    u = df[df['limit'] == 'U']
                    out['limit_up_reasons'] = [
                        {'code': r['ts_code'], 'name': r.get('name'),
                         'reason': r.get('industry'), 'streak': int(r.get('limit_times') or 1),
                         'limit_amount': r.get('limit_amount')}
                        for _, r in u.iterrows()]
                    out['source'] = 'tushare limit_list_d industry 兜底 (当日 %s)' % today
                    out['available'] = True
                    out['error'] += ' | 已用 tushare industry 兜底'
            except Exception as e:
                out['error'] += ' | tushare兜底失败: %s' % _err(e)
            # 2026-12-04 兜底：tushare key 失效 → 用东财涨停池的 hybk 行业字段
            if not out['available']:
                try:
                    import requests
                    H = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
                         'Referer': 'https://quote.eastmoney.com/'}
                    # 盘前当日池子为空 -> 回溯最近有数据的交易日
                    for back in range(0, 6):
                        d = (datetime.now() - timedelta(days=back)).strftime('%Y%m%d')
                        url = ('https://push2ex.eastmoney.com/getTopicZTPool'
                               '?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt'
                               '&Pageindex=0&pagesize=800&sort=fbt%3Aasc'
                               f'&date={d}')
                        try:
                            r = requests.get(url, headers=H, timeout=25).json()
                        except Exception:
                            continue
                        data = r.get('data') or {}
                        pool = data.get('pool') or []
                        if not pool:
                            continue
                        out['limit_up_reasons'] = [
                            {'code': x.get('c'), 'name': x.get('n'),
                             'reason': x.get('hybk'), 'streak': int(x.get('lbc') or 1),
                             'limit_amount': x.get('fund')}
                            for x in pool]
                        out['source'] = 'eastmoney push2ex 行业兜底 (%s)' % d
                        out['trade_date'] = d
                        out['available'] = True
                        out['error'] += ' | 已用东财涨停池行业兜底 (%s)' % d
                        break
                except Exception as e:
                    out['error'] += ' | 东财兜底失败: %s' % _err(e)
        # 龙虎榜（可能为空）
        try:
            d2 = _run(['raw', '/api/a-share/special-data/dragon-tiger-list'], timeout=60)
            its2 = (d2.get('item') if isinstance(d2, dict) else None) or []
            out['dragon_tiger'] = its2
            if isinstance(d2, dict) and d2.get('_code'):
                out['dragon_tiger_error'] = d2.get('_message') or str(d2.get('_code'))
        except Exception:
            out['dragon_tiger'] = []
    except Exception as e:
        out['error'] = _err(e)
    return out


# ------------------------------------------------------------- 7. 持仓台账
def collect_positions():
    out = {'available': False, 'error': None}
    path = os.path.join(WORKSPACE, 'a_stock_plan/simulated/positions.json')
    try:
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        out['as_of'] = d.get('as_of')
        out['cash'] = d.get('cash')
        out['capital'] = d.get('capital')
        out['total_asset'] = d.get('total_asset')
        out['total_return_pct'] = d.get('total_return_pct')
        out['positions'] = d.get('positions', [])
        out['pending_orders'] = d.get('pending_orders', [])
        out['risk_flags'] = d.get('risk_flags', [])
        out['auto_stop_log'] = (d.get('auto_stop_log') or [])[-5:]
        out['available'] = True
    except Exception as e:
        out['error'] = _err(e)
    return out


# --------------------------------------------------- 8. Scheduler / 服务健康
def collect_services():
    out = {'available': False, 'error': None}
    try:
        import subprocess
        r = subprocess.run(['systemctl', '--user', 'is-active',
                            'watchlist-monitor.service',
                            'sim-risk-watcher.service',
                            'sim-trade-executor.timer'],
                           capture_output=True, text=True, timeout=15)
        out['systemd'] = r.stdout.strip().split('\n')
        p = subprocess.run(['ps', 'aux'], capture_output=True, text=True, timeout=15)
        out['sim_trade_executor_running'] = 'sim_trade_executor' in p.stdout
        # 队列状态
        q = {'processed': 0, 'pending': 0, 'stale': 0}
        inbox = os.path.join(WORKSPACE, 'claw-communication/inbox')
        if os.path.isdir(inbox):
            for f in os.listdir(inbox):
                if not f.endswith('.json'):
                    continue
                try:
                    with open(os.path.join(inbox, f), encoding='utf-8') as fh:
                        j = json.load(fh)
                    st = j.get('status')
                    if st == 'processed':
                        q['processed'] += 1
                    elif st == 'pending':
                        q['pending'] += 1
                    else:
                        q['stale'] += 1
                except Exception:
                    q['stale'] += 1
        out['queue'] = q
        out['available'] = True
    except Exception as e:
        out['error'] = _err(e)
    return out


# ------------------------------------------------------------- 9. 候选股票池
def collect_candidate():
    out = {'available': False, 'error': None, 'source': None, 'pool': None}
    base = os.path.join(WORKSPACE, 'a_stock_plan/daily')
    cands = []
    # 2026-12-04：窗口从 5 个交易日放宽到 12 天 —— 最近 12 天都没有新候选池
    # （最后一批是 11/27 的候选股评估），窗口太窄会误报「无候选池」。
    LOOKBACK_DAYS = 12
    if os.path.isdir(base):
        for day in sorted(os.listdir(base), reverse=True)[:LOOKBACK_DAYS]:
            p = os.path.join(base, day, '候选股票池.json')
            if os.path.exists(p):
                cands.append((day, p))
    # 也看 tomorrow_pool.json / 候选股评估_*.json
    for day in sorted(os.listdir(base), reverse=True)[:LOOKBACK_DAYS] if os.path.isdir(base) else []:
        dd = os.path.join(base, day)
        if not os.path.isdir(dd):
            continue
        for f in sorted(os.listdir(dd)):
            if f.startswith('候选股评估') and f.endswith('.json'):
                cands.append((day, os.path.join(dd, f)))
    if not cands:
        out['error'] = '近 %d 天内未找到候选股票池 JSON' % LOOKBACK_DAYS
        return out
    day, path = cands[0]
    try:
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        out['source'] = os.path.relpath(path, WORKSPACE)
        out['as_of'] = day
        out['pool'] = d
        out['available'] = True
    except Exception as e:
        out['error'] = _err(e)
    return out


# --------------------------------------------------------------------- 主流程
BLOCKS = [
    ('quote', collect_quote),
    ('index_ma', collect_index_ma),
    ('limit_pool', collect_limit_pool),
    ('market_width', collect_market_width),
    ('hsgt', collect_hsgt),
    ('sectors', collect_sectors),
    ('positions', collect_positions),
    ('services', collect_services),
    ('candidate', collect_candidate),
]


def main():
    out_dir = os.path.join(WORKSPACE, 'a_stock_plan/daily',
                           datetime.now().strftime('%Y-%m-%d'))
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, 'morning_data.json')

    result = {
        'collected_at': datetime.now().isoformat(),
        'purpose': '晨报数据采集（一次调用替代子 agent 现场取数）',
        'trading_guard': trading_guard(),
        'blocks': {},
        'summary': {},
    }
    if result['trading_guard']['warning']:
        print(result['trading_guard']['warning'])

    for name, fn in BLOCKS:
        t0 = time.time()
        try:
            blk = fn()
        except Exception as e:          # 兜底：任何块都不许让整体失败
            blk = {'available': False, 'error': _err(e)}
        blk['elapsed_sec'] = round(time.time() - t0, 1)
        result['blocks'][name] = blk
        flag = 'OK ' if blk.get('available') else 'ERR'
        print(f'{flag} {name:14s} {blk["elapsed_sec"]:>6.1f}s  {blk.get("error") or ""}')

    b = result['blocks']
    result['summary'] = {
        'quote_verified': (b.get('quote', {}).get('verify', {}) or {}).get('ok_count'),
        'quote_mismatch': len((b.get('quote', {}).get('verify', {}) or {}).get('mismatch', [])),
        'index_ma_count': len(b.get('index_ma', {}).get('items', {}) or {}),
        'limit_up_count': b.get('limit_pool', {}).get('limit_up_count'),
        'limit_down_count': b.get('limit_pool', {}).get('limit_down_count'),
        'market_width_total': (b.get('market_width', {}) or {}).get('total'),
        'hsgt_days': len(b.get('hsgt', {}).get('series', []) or []),
        'positions_count': len(b.get('positions', {}).get('positions', []) or []),
        'pending_orders': len(b.get('positions', {}).get('pending_orders', []) or []),
        'queue': b.get('services', {}).get('queue'),
        'candidate_source': b.get('candidate', {}).get('source'),
    }
    # 持仓候选池可用性
    result['summary']['candidate_available'] = b.get('candidate', {}).get('available')
    # 数据新鲜度守卫：陈旧兜底不得冒充当日
    lp = b.get('limit_pool', {}) or {}
    result['summary']['limit_pool_trade_date'] = lp.get('trade_date')
    result['summary']['limit_pool_is_today'] = lp.get('is_today')
    result['summary']['limit_pool_stale'] = bool(lp.get('stale'))
    result['summary']['limit_break_count'] = lp.get('limit_break_count')
    result['summary']['index_ma_trade_date'] = b.get('index_ma', {}).get('trade_date')
    stale_notes = []
    if lp.get('stale'):
        stale_notes.append('limit_pool 非当日数据（%s），情绪结论不可用' % lp.get('trade_date'))
    if not (b.get('index_ma', {}) or {}).get('available'):
        stale_notes.append('index_ma 不可用，MA20/斜率缺')
    result['summary']['data_freshness_warnings'] = stale_notes

    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    # 2026-12-04 修改：summary 原本 indent=2 全量打印（603B ≈197 tokens 还算小，
    # 但 result 里其他大块字段若被误加进来会瞬间膨胀）。改成紧凑单行 + 关键项摘要。
    s = result.get('summary') or {}
    print(f'[WROTE] {out_path}  {os.path.getsize(out_path)}B')
    print('[SUMMARY] '
          f'quote_ok={s.get("quote_verified")} mismatch={s.get("quote_mismatch")} '
          f'ma={s.get("index_ma_count")} LU={s.get("limit_up_count")} LD={s.get("limit_down_count")} '
          f'width={s.get("market_width_total")} hsgt={s.get("hsgt_days")}d '
          f'pos={s.get("positions_count")} pending={s.get("pending_orders")}')
    q = s.get('queue') or {}
    print(f'[QUEUE] processed={q.get("processed")} pending={q.get("pending")} stale={q.get("stale")}')
    print(f'[FRESH] limit_pool={s.get("limit_pool_trade_date")} today={s.get("limit_pool_is_today")} '
          f'stale={s.get("limit_pool_stale")} break={s.get("limit_break_count")} '
          f'ma_date={s.get("index_ma_trade_date")}')
    warn = s.get('data_freshness_warnings') or []
    print(f'[WARN] {len(warn)} ' + ('; '.join(str(x) for x in warn[:3]) if warn else 'none'))
    print('[TIP] 完整 summary 见 json 文件的 summary 字段')
    return 0


if __name__ == '__main__':
    sys.exit(main())
