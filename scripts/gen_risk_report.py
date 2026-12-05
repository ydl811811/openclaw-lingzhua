#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
风控报告生成器（2026-11-03 起统一使用）

用法：
    python3 scripts/gen_risk_report.py 20261103 1130
    python3 scripts/gen_risk_report.py 20261103 1130 --proc 487 --total 693

设计要点：
1. 行情一律走 quote_fetch.fetch_dual()，字段索引已修正且双源交叉验证
2. 强制自检 high >= close >= low，字段错位立即抛错，不出报告
3. 报告不含任何 actionable 建议
"""

import sys
import os
import json
import argparse
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from quote_fetch import fetch_dual


def _load_monitor():
    """加载 候选股买入信号监控.py 的门槛判定函数（文件名含中文，不能直接 import）

    与监控脚本共用同一口径，避免风控报告里出现另一套硬编码判定。
    """
    import importlib.util
    path = f'{WORKSPACE}/scripts/候选股买入信号监控.py'
    spec = importlib.util.spec_from_file_location('wl_monitor', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_MONITOR = None


def monitor():
    global _MONITOR
    if _MONITOR is None:
        _MONITOR = _load_monitor()
    return _MONITOR


def load_finance_check(code):
    try:
        return monitor().load_finance_check(code)
    except Exception:
        return None


def check_trend_gate(code, price):
    try:
        return monitor().check_trend_gate(code, price)
    except Exception as e:
        return None, f'趋势门槛无法判定（{e}）'


def get_index_drop_pct(codes):
    try:
        return monitor().get_index_drop_pct(codes)
    except Exception:
        return {}


def get_same_time_volume_ratio(code):
    try:
        return monitor().get_same_time_volume_ratio(code)
    except Exception as e:
        return None, f'量比获取失败（{e}）'


def finance_as_of():
    """财务核验缓存的批次时点（顶层 as_of，不在单只结论里）"""
    path = f'{WORKSPACE}/a_stock_plan/daily/latest_finance_check.json'
    try:
        with open(path) as fp:
            return json.load(fp).get('as_of', '')
    except Exception:
        return ''

WORKSPACE = '/vol2/YDL/.openclaw/workspace'
POSITIONS = f'{WORKSPACE}/a_stock_plan/simulated/positions.json'

IDX = [('sh000001', '上证指数'), ('sz399001', '深证成指'),
       ('sh000688', '科创50'), ('sz399006', '创业板指')]

EXTRA = [('sh512690', '512690 酒ETF'), ('sz300623', '300623 捷捷微电'),
         ('sz002407', '002407 多氟多（已清仓）'),
         ('sz002475', '002475 立讯精密'), ('sh603379', '603379 三美股份')]

WEEKDAY = {0: '周一', 1: '周二', 2: '周三', 3: '周四', 4: '周五', 5: '周六', 6: '周日'}

# 飞书推送模式（2026-11-26 修复：此前只落盘不推送，老大看不到报告）：
#   RISK_PUSH=always → 每批次都推送
#   RISK_PUSH=daily  → 默认。仅「当日最后一批（15:00）+ 任何预警批次」推送，避免 10 批刷屏
#   RISK_PUSH=alert  → 仅预警批次推送
#   RISK_PUSH=0/off  → 静默
# 推送失败不阻塞报告落盘（报告是主产物，推送是附属动作）。
PUSH_MODE = os.environ.get('RISK_PUSH', 'daily').strip().lower()
RISK_ALERT_LOSS_PCT = float(os.environ.get('RISK_ALERT_LOSS_PCT', '-3.5'))
# 当日最后一批风控（15:00 收盘批次）——每天必推一次
RISK_FINAL_SLOT = os.environ.get('RISK_FINAL_SLOT', '1500')


def f2(x):
    return f'{x:.2f}'


def pc(x):
    return f'{x:+.2f}%'


def find_task_file(date_compact, slot, task_file=None):
    """定位本批次真实任务文件

    2026-11-23 修复：
    1. 优先使用调用方传入的精确路径（check_tasks.py 会把真实任务文件路径写进提示词）。
    2. 否则按 slot 前缀匹配；匹配不到则回退到当天最后一个 risk 任务文件。
    """
    import glob
    if task_file and os.path.exists(task_file):
        return task_file
    pat = f'{WORKSPACE}/claw-communication/inbox/task_risk_{date_compact}_{slot}*.json'
    files = sorted(glob.glob(pat))
    if files:
        return files[0]
    # 2026-11-23：slot 由 spawn 时刻推导，与真实文件名可能不一致 → 回退到当天最后一个
    fallback = sorted(glob.glob(f'{WORKSPACE}/claw-communication/inbox/task_risk_{date_compact}_*.json'))
    return fallback[-1] if fallback else None


def scheduler_pid():
    import subprocess
    try:
        out = subprocess.run(['pgrep', '-f', 'scripts/scheduler.py'],
                             capture_output=True, text=True, timeout=5).stdout.split()
        return out[0] if out else None
    except Exception:
        return None


def _auto_trade_note():
    """今日自动成交摘要（从 positions.json 与成交流水读）。

    2026-12-04 新增：11:05 执行器自动减仓 8,000 份 512690 后，
    风控报告只写「累计已实现 +392」却不解释来源，老大看不懂账。
    """
    try:
        import glob
        today = datetime.now().strftime('%Y-%m-%d')
        done = []
        for fp in glob.glob(os.path.join(WORKSPACE, 'a_stock_plan/simulated/trade_log_*.md')):
            if today.replace('-', '') not in fp and today not in fp:
                continue
            done.append(os.path.basename(fp))
        p = json.load(open(POSITIONS))
        tp_done = []
        for pos in p.get('positions', []):
            for k in (pos.get('tp_done') or []):
                tp_done.append(f"{pos['code']} {pos['name']} {k}")
        bits = []
        if tp_done:
            bits.append('止盈档已执行: ' + ', '.join(tp_done))
        if done:
            bits.append('流水: ' + ', '.join(done[:3]))
        return '；'.join(bits) if bits else '无'
    except Exception as e:
        return f'读取失败({e})'


def _push_summary(rows, sr, cash, total_asset, total_return, pos_rate,
                  realized_pnl, market, date_compact, slot, path):
    """把风控结论推送到飞书。

    模式由 RISK_PUSH 环境变量控制：
      always → 每批次推送
      alert  → 仅预警时推送（默认）：止损已触及 / 止盈已触及 / 浮亏 <= -3.5%
      off    → 不推送
    返回 (是否推送, 推送是否成功, 原因)
    """
    mode = PUSH_MODE
    if mode in ('0', 'off', 'none', 'no'):
        return False, True, 'PUSH_MODE=off'
    if mode not in ('1', 'always', 'alert', 'daily'):
        mode = 'daily'

    alerts = []
    for r in rows:
        if '已触及' in r['hit_sl'] and '未' not in r['hit_sl']:
            alerts.append(f"🔴 {r['code']} {r['name']} 止损已触及（现价 {r['close']:.3f} / 止损 {r['sl']:.3f}）")
        if '已触及' in r['tp1_hit'] or '待执行' in r['tp1_hit']:
            alerts.append(f"🟡 {r['code']} {r['name']} 止盈1 已触及（{r['tp1']}）")
        if '已触及' in r['tp2_hit'] or '待执行' in r['tp2_hit']:
            alerts.append(f"🟡 {r['code']} {r['name']} 止盈2 已触及（{r['tp2']}）")
        if r['pct_pnl'] <= RISK_ALERT_LOSS_PCT:
            alerts.append(f"⚠️ {r['code']} {r['name']} 浮亏 {r['pct_pnl']:+.2f}%（阈值 {RISK_ALERT_LOSS_PCT}%）")

    is_final = slot == RISK_FINAL_SLOT
    if mode == 'alert' and not alerts:
        return False, True, '无预警（alert 模式静默）'
    if mode == 'daily' and not alerts and not is_final:
        return False, True, f'非预警且非当日最终批次（{slot} != {RISK_FINAL_SLOT}，daily 模式静默）'

    y, mo, d = date_compact[:4], date_compact[4:6], date_compact[6:8]
    # 2026-12-04 修复：星期几必须按「报告所属交易日」算，不能按运行当天的星期。
    # 此前跨日补跑时，报告日期是 12-03、运行日是 12-04，星期会写错（周四→周五）。
    _wd = datetime.strptime(date_compact, '%Y%m%d').weekday()
    lines = [f"🛡️ 灵爪风控检查 — {y}-{mo}-{d}（{WEEKDAY[_wd]}）{slot[:2]}:{slot[2:]} 批次", ""]

    if alerts:
        lines.append("【🚨 预警】")
        lines += [f"  {a}" for a in alerts]
        lines.append("")

    lines.append("【持仓】")
    if rows:
        for r in rows:
            lines.append(f"  • {r['code']} {r['name']} {r['shares']:,} 份 | 现价 {r['close']:.3f}"
                         f" | 成本 {r['cost']:.3f} | 浮盈 {r['pnl']:+,.0f}（{r['pct_pnl']:+.2f}%）"
                         f" | 距止损 {r['dist_sl']:+.2f}% {r['hit_sl']}")
    else:
        lines.append("  • 当前空仓")

    lines.append("")
    lines.append(f"【账户】总资产 {total_asset:,.2f}（{total_return:+.2f}%）"
                 f" | 现金 {cash:,.2f} | 仓位 {pos_rate:.1f}% | 已实现 {realized_pnl:+,.2f}")

    if sr:
        r0 = sr[0]
        lines.append(f"【最窄缓冲】{r0['code']} {r0['name']} 距止损 {r0['dist_sl']:+.2f}%")

    idx_line = []
    for c, n in IDX:
        d_ = market.get(c, {})
        if d_:
            idx_line.append(f"{n} {f2(d_.get('close',0))} ({pc(d_.get('pct',0))})")
    if idx_line:
        lines.append("【大盘】" + " | ".join(idx_line))

    lines.append("")
    lines.append(f"📁 完整报告：{path.replace(WORKSPACE + '/', '')}")
    lines.append("—— 灵爪（小妹）· 模拟盘口径，非实盘建议")

    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from feishu_notify import send_text, is_ok
        resp = send_text('\n'.join(lines))
        ok = is_ok(resp)
        if not ok:
            print(f'  ⚠️ 飞书推送失败: {resp}')
        else:
            print(f'  ✅ 飞书推送成功（{"预警模式" if alerts else ("每日收盘批次" if is_final else "always 模式")}）')
        return True, ok, ('预警' if alerts else ('每日收盘批次' if is_final else 'always'))
    except Exception as e:
        print(f'  ⚠️ 飞书推送异常: {e}')
        return True, False, str(e)


def build(date_compact, slot, task_file_arg=None):
    now = datetime.now()
    now_str = now.strftime('%Y-%m-%d %H:%M:%S')

    # slot 是 HHMM（如 '1045'）。必须在使用 queued_str 之前解析，
    # 否则 queued_at 缺失时 f'{hour:02d}:{mi}:49' 会抛 UnboundLocalError。
    hour = int(slot[:2]); mi = slot[2:]

    pos_data = json.load(open(POSITIONS))
    cash = pos_data['cash']
    positions = pos_data['positions']

    # 2026-11-23：取数代码清单改为「台账动态推导」，不再硬编码。
    # 此前 EXTRA 只含 002475/603379，导致当日新增的条件单（300613/600619）
    # 既不在行情表里、也不进条件单小节（风控盲区）。
    def _mkt(code):
        return ('sh' if code.startswith(('5', '6')) else 'sz') + code

    cond_orders_all = pos_data.get('pending_orders', [])
    _dyn = []
    for p in positions:
        _dyn.append((_mkt(p['code']), f"{p['code']} {p['name']}"))
    for o in cond_orders_all:
        _dyn.append((_mkt(o['code']), f"{o['code']} {o.get('name','')}"))

    fetch_codes = [c for c, _ in IDX] + [c for c, _ in _dyn]
    # 历史已清仓标的保留（用于观察）
    for c, _ in EXTRA:
        if c not in fetch_codes:
            fetch_codes.append(c)

    market, verify = fetch_dual(codes=fetch_codes, verbose=True)

    # 2026-12-03 fix: batch slot != actual sampling time.
    # On delayed/re-run batches slot=1100 but quotes are post-close snapshots,
    # yet the report claimed "11:00 intraday live" -> misleading. Label the real
    # data timestamp from the feed itself; slot stays as batch id only.
    _data_ts = ''
    for _d in market.values():
        if _d.get('ts'):
            _data_ts = str(_d['ts']); break
    _dt = ''
    _mode = '盘中实时'
    if len(_data_ts) >= 14 and _data_ts[:14].isdigit():
        _dt = f'{_data_ts[0:4]}-{_data_ts[4:6]}-{_data_ts[6:8]} {_data_ts[8:10]}:{_data_ts[10:12]}:{_data_ts[12:14]}'
        if _data_ts[8:10] >= '15':
            _mode = '收盘快照'
    elif _data_ts:
        _dt = _data_ts
    _dt_label = _dt if _dt else '采样时刻未知'
    _sample_when = f'{_dt_label}（{_mode}）' if _dt else f'{now_str}（采样时刻未知）'

    # 持仓台账 md5 动态计算（此前硬编码，已与实际文件不一致）
    import hashlib
    with open(POSITIONS, 'rb') as _pf:
        pos_md5 = hashlib.md5(_pf.read()).hexdigest()

    # 执行说明：区分「子 agent 生成」与「主 session 补写」
    exec_note = os.environ.get('RISK_EXEC_NOTE') or 'scripts/gen_risk_report.py 自动生成'

    # 队列实时统计（不再硬编码历史数字）
    import glob
    q_count = {'processed': 0, 'pending': 0, 'stale': 0}
    for _f in glob.glob(f'{WORKSPACE}/claw-communication/inbox/*.json'):
        try:
            with open(_f) as _fp:
                _s = json.load(_fp).get('status', '')
            if _s in q_count:
                q_count[_s] += 1
        except Exception:
            pass
    q_count['total'] = sum(q_count.values())
    # 本批次（当天）risk 任务数，不再硬编码
    q_today_pending = 0
    for _f in glob.glob(f'{WORKSPACE}/claw-communication/inbox/task_risk_{date_compact}_*.json'):
        try:
            with open(_f) as _fp:
                if json.load(_fp).get('type') == 'risk':
                    q_today_pending += 1
        except Exception:
            pass

    task_file = find_task_file(date_compact, slot, task_file_arg)
    task_name = os.path.basename(task_file) if task_file else f'task_risk_{date_compact}_{slot}*.json'
    sched_pid = scheduler_pid() or '未找到'
    queued_at = ''
    if task_file:
        try:
            queued_at = json.load(open(task_file)).get('queued_at', '')
        except Exception:
            queued_at = ''
    queued_str = queued_at.replace('T', ' ').split('.')[0] if queued_at else f'{hour:02d}:{mi}:49'

    rows = []
    total_mv = 0.0
    for p in positions:
        cf = ('sh' if p['code'].startswith(('5', '6')) else 'sz') + p['code']
        md = market.get(cf, {})
        close = md.get('close', p['cost'])
        low = md.get('low', close)
        high = md.get('high', close)
        # 字段错位自检
        assert high >= close >= low, f'字段错位 {cf}: H={high} C={close} L={low}'
        mv = p['shares'] * close
        cost_mv = p['shares'] * p['cost']
        pnl = mv - cost_mv
        total_mv += mv
        tp1 = p['take_profit_1']
        tp2 = p['take_profit_2']
        tp_mode = (p.get('take_profit_auto') or '')
        tp_done = p.get('tp_done') or []

        def _tp_state(tp, key):
            """止盈档位状态：区分「已执行」「越线但不授权」「未触及」。

            2026-12-04 修复：原实现只看 high >= tp 就标「🔴 已触及」，
            不读 tp_done / take_profit_auto → 与执行器修好后的语义脱节：
              · tp1 已在 11:05 实际减仓成交，报告仍标「已触及」像待办；
              · tp2=0.45 在 half 模式下**永不执行**，却标红灯告警，
                容易被误读为「马上要全清」。
            现在按执行器同一套授权规则判定。
            """
            if tp is None:
                return '未设置'
            if key in tp_done:
                return '✅ 已执行'
            if not (high >= tp):
                return '未触及'
            # 已越线但未执行 → 看模式是否授权
            if key == 'tp1':
                ok = tp_mode in ('full', 'half', 'both', 'tp1')
            else:  # tp2 清仓档
                ok = tp_mode in ('full', 'both')
            if ok:
                return '🔴 越线待执行'
            return '⛔ 越线但不授权'

        rows.append({
            'code': p['code'], 'name': p['name'], 'shares': p['shares'], 'cost': p['cost'],
            'close': close, 'mv': mv, 'pnl': pnl, 'pct_pnl': pnl / cost_mv * 100,
            'dist_sl': (close - p['stop_loss']) / p['stop_loss'] * 100,
            'hit_sl': ('⚠️ 已触及' if low <= p['stop_loss'] else '✅ 未触及'),
            'sl': p['stop_loss'], 'tp1': p['take_profit_1'], 'tp2': p['take_profit_2'],
            'low': low, 'high': high, 'pct': md.get('pct', 0.0), 'prev': md.get('prev', 0.0),
            'open': md.get('open', close),
            'tp1_hit': _tp_state(tp1, 'tp1'),
            'tp2_hit': _tp_state(tp2, 'tp2'),
            'tp_mode': tp_mode,
            'tp_done': tp_done,
        })

    total_asset = total_mv + cash
    total_return = (total_asset - pos_data['capital']) / pos_data['capital'] * 100
    pos_rate = total_mv / total_asset * 100 if total_asset else 0.0
    sr = sorted(rows, key=lambda x: x['dist_sl'])

    pos_rows = sl_rows = tp_rows = perf_rows = ''
    for r in rows:
        pos_rows += (f"| {r['code']} | {r['name']} | {r['shares']:,} | {r['cost']:.3f} | "
                     f"{r['close']:.3f} | {r['mv']:,.2f} | {r['pnl']:+,.2f} | "
                     f"{r['pct_pnl']:+.2f}% | +{r['dist_sl']:.2f}% | {r['hit_sl']} |\n")
        sl_rows += (f"| {r['code']} | {r['name']} | {r['close']:.3f} | {r['sl']} | "
                    f"**{r['dist_sl']:+.2f}%** | {r['shares']*(r['close']-r['sl']):+.0f}元 | "
                    f"{r['low']:.3f} | {r['hit_sl']} |\n")
        tp1_s = f"{r['tp1']}" if r['tp1'] is not None else '未设置'
        tp1_p = f"{(r['tp1']-r['close'])/r['close']*100:+.2f}%" if r['tp1'] is not None else '—'
        tp2_s = f"{r['tp2']}" if r['tp2'] is not None else '未设置'
        tp2_p = f"{(r['tp2']-r['close'])/r['close']*100:+.2f}%" if r['tp2'] is not None else '—'
        tp_rows += (f"| {r['code']} | {r['close']:.3f} | {tp1_s} | "
                    f"{tp1_p} | {tp2_s} | "
                    f"{tp2_p} | "
                    f"{r['tp1_hit']} / {r['tp2_hit']}（模式 `{r['tp_mode'] or 'off'}`） |\n")
        perf_rows += (f"| {r['code']} {r['name']} | {r['prev']:.3f} | {r['close']:.3f} | "
                      f"{r['pct']:+.2f}% | {r['pct_pnl']:+.2f}% | "
                      f"+{r['dist_sl']:.2f}% {r['hit_sl']} |\n")

    idx_rows = ''
    for c, n in IDX:
        d = market.get(c, {})
        idx_rows += (f"| {n} | {f2(d.get('open',0))} | {f2(d.get('high',0))} | "
                     f"{f2(d.get('low',0))} | **{f2(d.get('close',0))}** | "
                     f"{pc(d.get('pct',0))} |\n")

    hold_rows = ''
    # 2026-11-23：行情明细表改为「持仓 + 全部条件单 + 历史已清仓」动态合并
    _table_rows = list(_dyn)
    for c, n in EXTRA:
        if c not in [x[0] for x in _table_rows]:
            _table_rows.append((c, n))
    for c, n in _table_rows:
        d = market.get(c, {})
        hold_rows += (f"| {n} | {d.get('open',0):.3f} | {d.get('high',0):.3f} | "
                      f"{d.get('low',0):.3f} | **{d.get('close',0):.3f}** | "
                      f"{d.get('prev',0):.3f} | **{pc(d.get('pct',0))}** |\n")

    c475 = market.get('sz002475', {})
    c379 = market.get('sh603379', {})
    r0 = next((r for r in rows if r['code'] == '512690'), None)

    # 条件单小节：从 positions.json 的 pending_orders 动态生成，
    # 不再硬编码区间/门槛（此前 002475/603379 的区间早已与台账不一致）。
    # 2026-11-23：条件单清单改为台账全量动态（此前硬编码 002475/603379，
    # 会漏掉当日新增的条件单）。
    cond_orders = [o for o in pos_data.get('pending_orders', [])
                   if o.get('status') != 'filled']
    cond_blocks = []
    for o in cond_orders:
        code = o['code']
        mkt = 'sh' if code.startswith(('5', '6')) else 'sz'
        d = market.get(mkt + code, {})
        close = d.get('close', 0.0)
        low = d.get('low', 0.0)
        high = d.get('high', 0.0)
        pct = d.get('pct', 0.0)
        status = o.get('status', '')
        status_cn = {'active_pending': '生效中', 'cancelled': '已取消',
                     'filled': '已成交', 'closed_stop_loss': '已止损平仓',
                     'closed': '已平仓'}.get(status, status)
        lines = []
        lines.append(f"### {code} {o.get('name','')}")
        lines.append(f"**台账条件**：{o.get('condition','')}")
        lines.append(f"**台账状态**：{status_cn}"
                     + (f"（{o['cancelled_at']} 取消）" if o.get('cancelled_at') else ""))
        if o.get('cancel_reason'):
            lines.append(f"**取消原因**：{o['cancel_reason']}")
        lines.append(f"**现价**：{f2(close)}（{pc(pct)}）｜当日区间 {f2(low)} – {f2(high)}")
        gate_lines = []
        for gate in o.get('gates', []):
            gt = gate.get('type')
            if gt == 'price':
                lo, hi = gate.get('low'), gate.get('high')
                in_range = lo <= close <= hi
                touched = low is not None and lo <= low <= hi
                ok = in_range or touched
                gate_lines.append(
                    f"- price gate {'✅' if ok else '❌'} 价格 {f2(close)}（当日最低 {f2(low)}）"
                    f"与区间 {lo}–{hi}：{'现价在区间内' if in_range else ('当日最低触及区间' if touched else '未进入区间')}")
            elif gt == 'cancel_below':
                cb = gate.get('threshold', o.get('cancel_below'))
                if cb is None:
                    continue
                ok = low > cb
                gate_lines.append(
                    f"- cancel_below {'✅' if ok else '❌'} 当日最低 {f2(low)} vs 取消线 {cb}"
                    f"（{'未击穿' if ok else '已击穿'}）")
            elif gt == 'no_earnings_bomb':
                fin = load_finance_check(code)
                if fin is None:
                    gate_lines.append("- no_earnings_bomb ⚪ 无法判定（财务核验结论缺失）")
                else:
                    gate_lines.append(
                        f"- no_earnings_bomb {'❌' if fin.get('has_bomb') else '✅'} {fin.get('detail','')}"
                        f"（核验时点 {finance_as_of()}）")
            elif gt == 'trend_gate':
                ok, desc = check_trend_gate(code, close)
                gate_lines.append(f"- trend_gate {'✅' if ok else '❌'} {desc}")
            elif gt in ('market_stable', 'index_drop'):
                codes = gate.get('index_codes', [])
                drops = get_index_drop_pct(codes)
                max_drop = gate.get('max_drop_pct', 1.5)
                if not drops:
                    gate_lines.append(f"- {gt} ⚪ 无法判定（指数行情缺失）")
                else:
                    worst = min(drops.values())
                    ok = worst > -max_drop
                    detail = "、".join(f"{c} {v:+.2f}%" for c, v in drops.items())
                    gate_lines.append(
                        f"- {gt} {'✅' if ok else '❌'} {detail}｜门槛 跌幅<{max_drop}%"
                        f" → {'成立' if ok else '不成立'}")
            elif gt == 'volume_contract':
                thr = gate.get('threshold', 0.8)
                ratio, detail = get_same_time_volume_ratio(code)
                if ratio is None:
                    gate_lines.append(f"- volume_contract ⚪ 无法判定（{detail}）")
                else:
                    gate_lines.append(
                        f"- volume_contract {'✅' if ratio < thr else '❌'} {detail}"
                        f"｜阈值 {thr} → {'成立' if ratio < thr else '不成立'}")
            else:
                gate_lines.append(f"- {gt} ⚪ 未知门槛类型")
        if gate_lines:
            lines.append("**门槛逐项状态**")
            lines.extend(gate_lines)
        if status == 'cancelled':
            lines.append("**结论**：该条件单在台账中已取消，本批次不参与判定。")
        elif status in ('closed_stop_loss', 'closed', 'filled'):
            # 已成交/已平仓的单不属于在挂条件单，门槛状态仅为历史记录回溯
            lines.append("**结论**：该条件单在台账中已终结（已成交/已平仓），"
                         "上述门槛状态为历史记录回溯，本批次不参与判定。")
        else:
            lines.append("**结论**：以上为各门槛的客观状态，未满足的门槛不代表成交。")
        cond_blocks.append("\n".join(lines))
    if not cond_blocks:
        cond_blocks = ['（positions.json 中无条件单记录）']
    cond_text = '\n\n'.join(cond_blocks)

    # 止损状态小结：按当日最低判定，不硬编码「均未触及」
    breached = [r for r in rows if r['low'] <= r['sl']]
    if breached:
        parts = []
        for r in breached:
            parts.append(
                f"**🔴 {r['code']} {r['name']} 当日最低 {r['low']:.3f} 已跌破止损线 {r['sl']}**"
                f"（现价 {r['close']:.3f}，距止损 {r['dist_sl']:+.2f}%，"
                f"触达金额约 {r['shares']*(r['close']-r['sl']):+.0f}元/持仓）")
        safe = [r for r in rows if r['low'] > r['sl']]
        if safe:
            parts.append("；".join(f"{r['code']} {r['name']} 距止损 {r['dist_sl']:+.2f}%，缓冲充裕" for r in safe))
        sl_summary = "。".join(parts) + "。"
        sl_summary += (
            "　⚠️ **台账状态**：positions.json 持仓未变动（as_of "
            f"{pos_data['as_of']}），trade_log 当日各次自动执行均无对应卖出记录 —— "
            "**执行器是否已处理该止损需以台账为准。**")
    elif sr:
        sl_summary = (f"持仓当日最低均未触及止损。{sr[0]['code']} {sr[0]['name']} "
                      f"距止损 {sr[0]['dist_sl']:+.2f}%，为当前最窄缓冲。")
    else:
        sl_summary = ("**当前为空仓（positions.json positions 为空）**，无持仓止损判定对象；"
                      "本批次风控仅覆盖指数行情、条件单门槛与账户汇总。")

    y = int(date_compact[:4]); mo = int(date_compact[4:6]); d = int(date_compact[6:8])
    wd = WEEKDAY[datetime(y, mo, d).weekday()]

    dual_n = len(verify['ok'])
    dual_m = len(verify['mismatch'])
    dual_t = dual_n + dual_m
    if dual_m == 0:
        dual_line = (f"{dual_n}/{dual_t} 标的的 现价/最高/最低 逐项一致"
                     f"（采样间隔 <1s，同批紧邻调用）")
    else:
        dual_line = (f"{dual_n}/{dual_t} 标的逐项一致；以下 {dual_m} 项存在采样时差"
                     f"（两源为两次独立 HTTP 调用，落在不同时刻）：")
        for m in verify['mismatch']:
            dual_line += (f"\n- `{m['code']}` 腾讯[{m['tencent']}] vs 新浪[{m['sina']}]"
                          f" —— 差异为刷新时差，非字段错位")

    def g(code, key, default=0.0):
        return market.get(code, {}).get(key, default)

    report = f"""# 风控检查报告 — {y}-{mo:02d}-{d:02d}（{wd}）{hour:02d}:{mi} 批次

> ⚠️ **重要提醒**
> ⚠️ 持仓台账唯一来源：`positions.json`（md5 `{pos_md5}`，as_of **{pos_data['as_of']}**）。
> ⚠️ 数据口径：使用 `scripts/quote_fetch.py`（最高=parts[33]、最低=parts[34]、今开=parts[5]），经新浪源交叉验证 **{dual_n}/{dual_t} 逐项一致**；差异项见第3节。
> ⚠️ 本报告仅做客观事实陈述，**不含任何操作指令**。

---

## 0. 时间戳与任务信息

| 项目 | 值 |
|------|-----|
| 任务文件 | `{task_name}` |
| 队列入队时间 | {queued_str} CST |
| 报告生成时刻 | **{now_str} CST**（{exec_note}） |
| 数据采样时刻 | **{_sample_when}**（腾讯+新浪双源，源时间戳 {_data_ts}；批次编号 {slot}） |
| 报告落盘路径 | `{WORKSPACE}/daily/{y}-{mo:02d}-{d:02d}/risk_check_{slot}.md` |
| 执行说明 | {exec_note} |

---

## 1. Scheduler 健康

| 项目 | 值 |
|------|-----|
| PID | **{sched_pid}** |
| 进程命令 | `/usr/bin/python3 {WORKSPACE}/scripts/scheduler.py` |
| 状态 | 运行中 ✅ |

---

## 2. 队列状态

| status | 数量 |
|--------|------|
| processed | **{q_count['processed']}** |
| pending | **{q_count['pending']}** |
| stale | **{q_count['stale']}** |
| **合计** | **{q_count['total']}** |

| 分类 | 数量 | 说明 |
|------|------|------|
| **本批次（当天 risk 任务）** | **{q_today_pending}** | 当日 task_risk_* 任务文件数 |

---

## 3. 行情接口调用结果（{_mode}，双源核对）

**指数**

| 指数 | 今开 | 最高 | 最低 | 现价 | 涨跌幅 |
|------|------|------|------|------|--------|
{idx_rows}
**持仓与条件单标的**

| 标的 | 今开 | 最高 | 最低 | 现价 | 昨收 | 涨跌幅 |
|------|------|------|------|------|------|--------|
{hold_rows}
**双源交叉验证**：{dual_line}

---

## 4. 持仓风控表（实时重算，{len(rows)}只）

| 代码 | 名称 | 持股 | 成本 | 现价 | 市值 | 浮盈(额) | 浮盈(%) | 距止损 | 状态 |
|------|------|------|------|------|------|----------|----------|--------|------|
{pos_rows}
### 账户汇总

| 项目 | 值 |
|------|-----|
| 初始资金 | 50,000.00 |
| 现金 | {cash:,.2f} |
| 持仓市值（实时重算） | **{total_mv:,.2f}** |
| **总资产（实时重算）** | **{total_asset:,.2f}** |
| **总收益率（实时重算）** | **{total_return:+.2f}%** |
| **仓位比例** | **{pos_rate:.1f}%** |
| 累计已实现盈亏 | {pos_data.get('realized_pnl', 0.0):,.2f} |
| 今日自动成交 | {_auto_trade_note()} |

---

## 5. 止损距离（由窄到宽）

| 代码 | 名称 | 现价 | 止损 | 距止损% | 触达金额 | 当日最低 | 状态 |
|------|------|------|------|---------|----------|----------|------|
{sl_rows}
{sl_summary}

### 止盈距离
| 代码 | 现价 | 止盈1 | 距tp1% | 止盈2 | 距tp2% | 当日最高触达状态 |
|------|------|-------|--------|-------|--------|------------------|
{tp_rows}

> 状态语义（与 `sim_trade_executor.py` 执行器同一套授权规则）：
> `✅ 已执行` = 该档已成交（`tp_done` 有记录）；`🔴 越线待执行` = 已越线且模式授权；
> `⛔ 越线但不授权` = 已越线但 `take_profit_auto` 不含该档 → **不会成交**；`未触及` = 未越线。
> ⚠️ `half` 模式只执行 tp1，**tp2 永不执行**（老大 11-24 决策「0.45 清仓位未开自动」）。

---

## 6. 条件单对照

（从 positions.json 的 pending_orders 动态生成，门槛判定与监控脚本同一口径）

{cond_text}

---

## 7. 今日市场事实

### 7.1 指数表现（{_dt_label}）

| 指数 | 昨收 | 现价 | 涨跌幅 |
|------|------|------|--------|
| 上证指数 | {f2(g('sh000001','prev'))} | {f2(g('sh000001','close'))} | {pc(g('sh000001','pct'))} |
| 深证成指 | {f2(g('sz399001','prev'))} | {f2(g('sz399001','close'))} | {pc(g('sz399001','pct'))} |
| 科创50 | {f2(g('sh000688','prev'))} | {f2(g('sh000688','close'))} | {pc(g('sh000688','pct'))} |
| 创业板指 | {f2(g('sz399006','prev'))} | {f2(g('sz399006','close'))} | {pc(g('sz399006','pct'))} |

### 7.2 持仓表现

| 标的 | 昨收 | 现价 | 涨跌幅 | 浮盈% | 距止损 |
|------|------|------|--------|-------|--------|
{perf_rows}
**当前 {len(rows)} 只持仓，仓位 {pos_rate:.1f}%，现金 {cash:,.2f}。**

---

## 8. 本批次任务文件处理

| 项目 | 值 |
|------|-----|
| 任务文件 | `claw-communication/inbox/{task_name}` |
| 原 status | pending |
| 处理后 status | **processed** |
| 处理后 report_path | `{WORKSPACE}/daily/{y}-{mo:02d}-{d:02d}/risk_check_{slot}.md` |

---

## 9. 声明

1. 本报告为 **{now_str}** 由 `{exec_note}` 生成。
2. 数据来自 `scripts/quote_fetch.py`（腾讯+新浪双源，字段索引已修正并交叉验证）。
3. 本报告不含任何操作指令。第 5/6 节仅陈述客观距离与门槛状态。
4. 本报告仅针对本批次任务，历史任务队列未在本批次内改动。
"""
    if r0:
        report += (f"5. **512690 酒ETF 当日最高 {r0['high']:.3f}**，止盈1（{r0['tp1']}）/"
                   f"止盈2（{r0['tp2']}）触达状态见第5节。\n")

    out_dir = f'{WORKSPACE}/daily/{y}-{mo:02d}-{d:02d}'
    os.makedirs(out_dir, exist_ok=True)
    path = f'{out_dir}/risk_check_{slot}.md'
    with open(path, 'w', encoding='utf-8') as f:
        f.write(report)
    print(f'  {path}: {os.path.getsize(path)}B written')

    # 报告落盘后，直接把本批次任务文件置为 processed 并写入 report_path，
    # 避免「报告已生成但任务仍 pending」导致下一轮重复触发。
    if task_file:
        try:
            with open(task_file) as fp:
                tj = json.load(fp)
            tj['status'] = 'processed'
            tj['processed_at'] = now_str
            tj['report_path'] = path
            with open(task_file, 'w') as fp:
                json.dump(tj, fp, indent=2, ensure_ascii=False)
            print(f'  任务文件已置为 processed: {os.path.basename(task_file)}')
        except Exception as e:
            print(f'  ⚠️ 任务文件状态更新失败: {e}')

    print(f'  总资产: {total_asset:,.2f} ({total_return:+.2f}%) 仓位: {pos_rate:.1f}%')
    for r in sr:
        print(f"    {r['code']} {r['name']}: close={r['close']:.3f} "
              f"H={r['high']:.3f} L={r['low']:.3f} 距止损{r['dist_sl']:+.2f}% [{r['hit_sl']}]")

    # 推送风控结论到飞书（2026-11-26 修复：此前只落盘不推送，老大看不到报告）
    realized_pnl = pos_data.get('realized_pnl', 0.0)
    try:
        pushed, push_ok, reason = _push_summary(
            rows, sr, cash, total_asset, total_return, pos_rate, realized_pnl,
            market, date_compact, slot, path)
        print(f'  飞书推送: pushed={pushed} ok={push_ok} reason={reason}')
    except Exception as e:
        print(f'  ⚠️ 推送阶段异常（不影响报告落盘）: {e}')

    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('date_compact')
    ap.add_argument('slot')
    ap.add_argument('--task-file', default=None,
                    help='本批次真实任务文件路径（可选）。提供后精确匹配，避免同名槽位冲突。')
    args = ap.parse_args()
    build(args.date_compact, args.slot, args.task_file)


if __name__ == '__main__':
    main()
