#!/usr/bin/env python3
"""收盘快照采集器 —— 纯确定性脚本，零模型调用。
产出 a_stock_plan/daily/<YYYY-MM-DD>/close_snapshot_<HHMM>.json
"""
import sys, json, datetime as dt, collections
sys.path.insert(0, '/vol2/YDL/.openclaw/workspace/scripts')
from ths_client import ths_index, ths_limit_up, ths_limit_down, ths_etf, ths_history

WS = '/vol2/YDL/.openclaw/workspace'
tz = dt.timezone(dt.timedelta(hours=8))
now = dt.datetime.now(tz)

def main():
    date = sys.argv[1] if len(sys.argv) > 1 else now.strftime('%Y-%m-%d')
    tag = sys.argv[2] if len(sys.argv) > 2 else now.strftime('%H%M')
    out = {'snapshot_at': now.strftime('%Y-%m-%d %H:%M:%S'), 'trade_date': date}

    codes = ['000001.SH','399001.SZ','399006.SZ','000688.SH','000300.SH','000905.SH','000852.SH']
    r = ths_index(codes)
    idx = {}
    for k, v in r.items():
        if not isinstance(v, dict): continue
        p, pv, h, l, o = v.get('price'), v.get('prev'), v.get('high'), v.get('low'), v.get('open')
        idx[k] = {'price': p, 'pct': round(v.get('pct'), 3), 'open': o, 'high': h, 'low': l, 'prev': pv,
                  'amp_pct': round((h-l)/pv*100, 2) if pv and h and l else None,
                  'turnover_yi': round(v.get('turnover')/1e8, 1) if v.get('turnover') else None}
    out['indexes'] = idx

    lu = ths_limit_up()
    out['limit_up_count'] = len(lu)
    out['limit_up_boards'] = dict(collections.Counter(it.get('board') for it in lu))
    con = collections.Counter()
    for it in lu:
        for part in (it.get('reason') or '').replace('+', '、').split('、'):
            part = part.strip()
            if part: con[part] += 1
    out['limit_up_concepts_top'] = dict(con.most_common(12))
    out['limit_up_time_dist'] = dict(collections.Counter((it.get('limit_up_time') or '')[:2]+'点' for it in lu))
    out['limit_up_seal_total_yi'] = round(sum((it.get('seal_money') or 0) for it in lu)/1e8, 1)
    out['limit_up_top_seal'] = [{'name': it['name'], 'board': it['board'],
                                 'seal_yi': round((it.get('seal_money') or 0)/1e8, 2),
                                 'reason': (it.get('reason') or '')[:36]}
                                for it in sorted(lu, key=lambda x: -(x.get('seal_money') or 0))[:10]]

    ld = ths_limit_down()
    items = ld.get('item') or []
    out['limit_down_count'] = ld.get('pagination', {}).get('total')
    out['limit_down_names'] = [f"{it.get('name')}({it.get('ticker')}) {it.get('price_change_ratio_pct')}%" for it in items]

    e = (ths_etf(['512690.SH']).get('512690') or {})
    out['holding_512690'] = {'price': e.get('price'), 'pct': round(e.get('pct'), 3),
                             'open': e.get('open'), 'high': e.get('high'), 'low': e.get('low'), 'prev': e.get('prev')}

    for code, key in [('000001.SH','sh_daily'), ('399006.SZ','cyb_daily')]:
        h = ths_history(code, days=12)
        rows, prev = [], None
        for it in (h.get('items') or []):
            d = dt.datetime.fromtimestamp(it['date_ms']/1000, tz).strftime('%m-%d')
            c = it['close_price']
            pct = round((c/prev-1)*100, 2) if prev else 0
            rows.append({'date': d, 'close': round(c, 2), 'pct': pct,
                         'turnover_yi': round(it['turnover']/1e8, 0)})
            prev = c
        out[key] = rows

    sh = idx['000001']['turnover_yi']; sz = idx['399001']['turnover_yi']
    out['two_market_turnover_yi'] = round(sh+sz, 0) if sh and sz else None

    path = f'{WS}/a_stock_plan/daily/{date}/close_snapshot_{tag}.json'
    import os; os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(out, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    print('WROTE', path, os.path.getsize(path), 'bytes')
    print(json.dumps({'indexes_pct': {k: v['pct'] for k, v in idx.items()},
                      'two_market_yi': out['two_market_turnover_yi'],
                      'limit_up': out['limit_up_count'], 'limit_down': out['limit_down_count'],
                      'holding': out['holding_512690']}, ensure_ascii=False))

if __name__ == '__main__':
    main()
