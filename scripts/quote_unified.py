#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
统一行情模块（2026-11-23 新建）—— 同花顺主源 + 腾讯兜底 + 双源校验

【为什么改造】
老大 2026-11-23 拍板：接入同花顺 iFinD 后，不再需要三源验证。
实测（2026-11-23 收盘）同花顺与腾讯/新浪/东财在 close/high/low/prev 上逐字段全等，
字段维度完全覆盖三源，且额外提供：前复权历史 K 线、涨停池、炸板池、龙虎榜、板块成分。

【为什么不砍掉兜底】
1) 2026-11-23 09:10 刚发生过 P0：单一源盘前返回 high/low=0.000 误触发止损清仓。
   冗余的价值恰恰在于「一个源坏了另一个能顶上」。
2) 同花顺是唯一需要 SSH 到 141 的源 —— 141 挂 / Hermes 重启 / 凭据过期 = 数据链断。
3) 三源是纯 HTTP 直连（curl 即可），零依赖零故障点，保留成本极低。

【口径】
- 主源：同花顺 iFinD（ths_client.py → SSH 141 → ths_quote.py → fuyao.aicubes.cn）
- 兜底：腾讯 qt.gtimg.cn（本机直连，最快）
- 仲裁：新浪 / 东财（仅当主源与兜底不一致时启用）
- 写回账本门槛：主源 + 兜底两源一致；不一致 → 仲裁 → 仍不一致则拒绝写回

【用法】
    from quote_unified import fetch_quotes, fetch_verified
    q = fetch_quotes(['512690','300613'])       # 主源优先，失败自动降级
    ok, merged, report = fetch_verified([...])  # 双源校验版
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ths_client as _ths
import quote_fetch as _qf

# ---------------------------------------------------------------- 代码映射

def to_ths_code(code, kind='auto'):
    """6位代码 -> 同花顺代码。kind: auto/stock/etf/index"""
    code = str(code).strip()
    if '.' in code:
        return code
    if kind == 'index':
        if code.startswith('399'):
            return code + '.SZ'
        return code + '.SH'
    if kind == 'etf':
        return code + '.SH' if code.startswith(('5', '6')) else code + '.SZ'
    # auto: 6/9 开头沪市，0/3 开头深市，5 开头 ETF 沪市
    if code.startswith(('5', '6', '9')):
        return code + '.SH'
    return code + '.SZ'


def to_tencent_code(code, kind='auto'):
    """6位代码 -> 腾讯代码（sh/sz 前缀）

    ⚠️ 2026-11-23 修复：指数必须按 kind 判定，不能只看首位数字。
    上证指数 000001 在腾讯是 sh000001，若按普通个股规则会变成 sz000001
    （深市平安银行），导致与同花顺的上证指数完全对不上、双源校验误判为冲突。
    """
    code = str(code).strip()
    if code[:2].lower() in ('sh', 'sz'):
        return code
    if kind == 'index':
        # 399xxx 深证系列（创业板 399006 等）-> sz；其余 000xxx -> sh
        return ('sz' + code) if code.startswith('399') else ('sh' + code)
    if code.startswith(('5', '6', '9')):
        return 'sh' + code
    return 'sz' + code


def guess_kind(code):
    """按代码段推断类型，用于同花顺选 snapshot / etf / index 端点

    2026-11-23 修正：ETF 不只是 5 开头。
      - 15xxxx / 16xxxx / 18xxxx -> 深市 ETF
      - 51xxxx / 56xxxx / 58xxxx -> 沪市 ETF
    否则这些 ETF 会走 stock 端点返回空（实测 159530 等全部 ERR）。
    """
    code = str(code).strip()
    if code.startswith(('000001', '399', '000688', '000300', '000905')):
        return 'index'
    if code.startswith(('5', '15', '16', '18')):
        return 'etf'
    return 'stock'


# ---------------------------------------------------------------- 主源：同花顺

def fetch_ths(codes):
    """同花顺主源。返回 {code: {close, prev, open, high, low, pct, volume, turnover, source}}"""
    codes = [str(c).strip() for c in codes]
    buckets = {'stock': [], 'etf': [], 'index': []}
    for c in codes:
        buckets[guess_kind(c)].append(c)

    out = {}
    for kind, lst in buckets.items():
        if not lst:
            continue
        ths_codes = [to_ths_code(c, kind) for c in lst]
        if kind == 'stock':
            data = _ths.ths_snapshot(lst)
        elif kind == 'etf':
            data = _ths.ths_etf(lst)
        else:
            data = _ths.ths_index(lst)
        for c in lst:
            d = data.get(c)
            if not d or d.get('_error'):
                continue
            try:
                close = float(d['price'])
                prev = float(d['prev'])
                high = d.get('high')
                low = d.get('low')
                op = d.get('open')
                # 与 P0 修复保持同一口径：<=0 视为无有效值
                high = float(high) if high and float(high) > 0 else None
                low = float(low) if low and float(low) > 0 else None
                op = float(op) if op and float(op) > 0 else None
                if close <= 0:
                    continue
                out[c] = {
                    'close': close, 'price': close,
                    'prev': prev, 'prev_close': prev,
                    'open': op,
                    'high': high, 'low': low,
                    'pct': float(d.get('pct') or 0),
                    'vol': d.get('volume'),
                    'amt': d.get('turnover'),
                    'source': 'ths',
                }
            except (KeyError, TypeError, ValueError):
                continue
    return out


# ---------------------------------------------------------------- 兜底：腾讯

def fetch_tencent(codes):
    """腾讯兜底源（本机直连）。返回 {6位代码: {...}}，键统一为 6 位裸代码"""
    t_codes = [to_tencent_code(c, guess_kind(c)) for c in codes]
    raw = _qf.fetch_tencent(t_codes)
    out = {}
    for tc, d in raw.items():
        bare = tc[2:] if tc[:2].lower() in ('sh', 'sz') else tc
        d = dict(d)
        # 统一字段别名，兼容执行器（price/prev_close）与账本脚本（close/prev）
        d['price'] = d.get('close')
        d['prev_close'] = d.get('prev')
        out[bare] = d
    return out


# ---------------------------------------------------------------- 仲裁：新浪/东财

def fetch_sina(codes):
    t_codes = [to_tencent_code(c, guess_kind(c)) for c in codes]
    raw = _qf.fetch_sina(t_codes)
    out = {}
    for tc, d in raw.items():
        bare = tc[2:] if tc[:2].lower() in ('sh', 'sz') else tc
        out[bare] = d
    return out


def fetch_eastmoney(codes):
    """东财批量报价（push2），仲裁用"""
    import urllib.request
    import json
    secids = []
    for c in codes:
        c = str(c).strip()
        kind = guess_kind(c)
        if kind == 'index':
            mkt = '1' if not c.startswith('399') else '0'
        else:
            mkt = '1' if c.startswith(('5', '6', '9')) else '0'
        secids.append(f'{mkt}.{c}')
    url = ('http://push2.eastmoney.com/api/qt/ulist.np/get?fltt=2&secids='
           + ','.join(secids) + '&fields=f12,f13,f2,f15,f16,f17,f18')
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        j = json.loads(urllib.request.urlopen(req, timeout=10).read().decode())
        out = {}
        for it in ((j.get('data') or {}).get('diff') or []):
            code = it.get('f12')
            if not code:
                continue
            def _f(k):
                v = it.get(k)
                return float(v) / 100 if isinstance(v, (int, float)) and v is not None else None
            out[code] = {'close': _f('f2'), 'high': _f('f15'),
                         'low': _f('f16'), 'open': _f('f17'), 'prev': _f('f18'),
                         'source': 'eastmoney'}
        return out
    except Exception:
        return {}


# ---------------------------------------------------------------- 对外主接口

def fetch_quotes(codes, prefer='ths'):
    """取行情，主源失败自动降级到兜底源。

    prefer='ths'  -> 同花顺优先，腾讯兜底（默认）
    prefer='tencent' -> 腾讯优先，同花顺兜底（实时性优先时用）
    返回 {6位代码: {...}}，每条带 'source' 标记来源
    """
    codes = [str(c).strip() for c in codes]
    order = [('ths', fetch_ths), ('tencent', fetch_tencent)] if prefer == 'ths' \
        else [('tencent', fetch_tencent), ('ths', fetch_ths)]
    merged = {}
    for _, fn in order:
        try:
            got = fn(codes)
        except Exception:
            got = {}
        for c, d in got.items():
            if c not in merged:
                merged[c] = d
    return merged


# 校验容差：价格类用绝对容差，比例类用相对容差
def _close(a, b, tol=0.001):
    if a is None or b is None:
        return None
    if abs(a) < 1e-9 and abs(b) < 1e-9:
        return True
    return abs(a - b) <= max(tol, abs(b) * 1e-4)


def fetch_verified(codes, require_sources=('ths', 'tencent')):
    """主源 + 兜底双源校验版。

    返回 (ok: bool, merged: dict, report: dict)
      ok=True  -> 双源在有效字段上一致，可写回账本
      ok=False -> 不一致或缺源，merged 里的值仅供参考，不得写回
    report 结构：
      {'ok': [...], 'mismatch': [...], 'missing': [...], 'arbitrated': [...],
       'detail': {code: {...}}}
    """
    codes = [str(c).strip() for c in codes]
    primary, backup = fetch_ths(codes), fetch_tencent(codes)

    report = {'ok': [], 'mismatch': [], 'missing': [], 'arbitrated': [],
              'detail': {}}
    merged = {}

    for c in codes:
        p, b = primary.get(c), backup.get(c)
        if p is None and b is None:
            report['missing'].append(c)
            continue
        if p is None or b is None:
            have = p or b
            merged[c] = have
            report['missing'].append(c)
            report['detail'][c] = {
                'source': have.get('source'),
                'note': '仅单源可用，未通过双源校验',
                'close': have.get('close'), 'low': have.get('low'),
                'high': have.get('high'), 'prev': have.get('prev'),
            }
            continue

        fields = [('close', p.get('close'), b.get('close')),
                  ('high', p.get('high'), b.get('high')),
                  ('low', p.get('low'), b.get('low')),
                  ('prev', p.get('prev'), b.get('prev'))]
        diffs = []
        for name, pv, bv in fields:
            r = _close(pv, bv)
            if r is False:
                diffs.append(f'{name}: ths={pv} vs tencent={bv}')

        rec = {'ths': p, 'tencent': b, 'diffs': diffs}
        if not diffs:
            report['ok'].append(c)
            merged[c] = dict(p)          # 以主源（同花顺）为准
            report['detail'][c] = {'source': 'ths+tencent', 'diffs': []}
        else:
            # 仲裁：新浪 + 东财
            sn = fetch_sina([c]).get(c)
            em = fetch_eastmoney([c]).get(c)
            rec['sina'] = sn
            rec['eastmoney'] = em
            votes = {'ths': p, 'tencent': b}
            if sn:
                votes['sina'] = sn
            if em:
                votes['eastmoney'] = em
            # 逐字段多数表决
            arb = {}
            for name in ('close', 'high', 'low', 'prev'):
                vals = [v.get(name) for v in votes.values() if v.get(name) is not None]
                if not vals:
                    arb[name] = None
                    continue
                best, cnt = None, 0
                for v in vals:
                    c2 = sum(1 for x in vals if _close(x, v))
                    if c2 > cnt:
                        best, cnt = v, c2
                arb[name] = best if cnt >= 2 else None
            rec['arbiter'] = arb
            if all(arb.get(k) is not None for k in ('close', 'low')):
                merged[c] = {
                    'close': arb['close'], 'prev': arb.get('prev'),
                    'open': None,
                    'high': arb.get('high'), 'low': arb.get('low'),
                    'source': 'arbitrated',
                }
                report['arbitrated'].append(c)
                report['detail'][c] = {'source': 'arbitrated', 'diffs': diffs,
                                       'arbiter': arb}
            else:
                report['mismatch'].append(c)
                report['detail'][c] = {'source': 'unresolved', 'diffs': diffs,
                                       'arbiter': arb}
        report['detail'][c].update({'primary': p, 'backup': b}) \
            if 'primary' not in report['detail'][c] else None

    return (not report['mismatch'] and not report['missing']), merged, report


if __name__ == '__main__':
    import json
    # 2026-12-04 修复：原先默认 print 全量 report + merged（10 只实测 9823B≈3000tokens）。
    # 现在默认只输出 ≤10 行摘要；要全量 JSON 时显式加 --json。
    argv = sys.argv[1:]
    want_json = '--json' in argv
    argv = [a for a in argv if a != '--json']
    codes = argv or ['512690', '300613', '600619']
    ok, merged, report = fetch_verified(codes)
    if want_json:
        print('双源校验:', 'PASS' if ok else 'FAIL')
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        print('--- merged ---')
        print(json.dumps(merged, ensure_ascii=False, indent=2, default=str))
    else:
        print(f'[VERIFY] {"PASS" if ok else "FAIL"}  ok={len(report.get("ok") or [])} '
              f'mismatch={len(report.get("mismatch") or [])} '
              f'missing={len(report.get("missing") or [])} '
              f'arbitrated={len(report.get("arbitrated") or [])}')
        if report.get('mismatch'):
            print('[MISMATCH] ' + ','.join(map(str, report['mismatch'])))
        if report.get('missing'):
            print('[MISSING] ' + ','.join(map(str, report['missing'])))
        for c in codes:
            d = merged.get(c) or merged.get(to_ths_code(c)) or {}
            if not d:
                continue
            print(f'[Q] {c} {d.get("name") or ""} price={d.get("price")} pct={d.get("pct")} '
                  f'prev={d.get("prev_close")} open={d.get("open")} high={d.get("high")} low={d.get("low")}')
        print('[TIP] 需要完整 JSON 请加 --json')
