#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
报告推送兜底巡检（2026-11-26）

背景：
    11/26 老大反馈「风控报告我没看到」——根因是报告只落盘、从不推送。
    修复后晨报/复盘/风控都有推送逻辑，但都依赖「子 agent 记得调用脚本」。
    子 agent 是模型，可能忘记、可能超时、可能崩。

本脚本是最后一层兜底：定期检查当天应有的报告是否已成功推送过，
没推过的补推一次。不重复推送已成功的。

用法（建议 30 分钟一次）：
    python3 scripts/report_push_guard.py
"""
import json
import os
import subprocess
import sys
from datetime import datetime

WORKSPACE = '/home/YDL/.openclaw/workspace'
STATE_FILE = f'{WORKSPACE}/logs/report_push_state.json'
DAILY_DIR = f'{WORKSPACE}/a_stock_plan/daily'
LOG_FILE = f'{WORKSPACE}/logs/report_push_guard.log'

SCRIPT = f'{WORKSPACE}/scripts/report_push.py'


def log(msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line)
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, 'a') as f:
            f.write(line + '\n')
    except Exception:
        pass


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def main():
    now = datetime.now()
    date_str = now.strftime('%Y-%m-%d')
    weekday = now.weekday()
    state = load_state()

    # 报告产出时间窗（与 scheduler.py 的入队窗口对齐）：
    #   晨报 08:30 生成 → 09:30 前应已推送
    #   复盘 15:30 生成 → 16:30 前应已推送
    plan = []
    if weekday < 5:
        if now.hour >= 9:
            plan.append(('morning', f'{DAILY_DIR}/{date_str}/晨报_{date_str}.md'))
        if now.hour >= 16:
            plan.append(('afternoon', f'{DAILY_DIR}/{date_str}/复盘_{date_str}.md'))

    if not plan:
        log('当前时段无需巡检')
        return 0

    pushed_any = False
    for kind, path in plan:
        key = f'{date_str}_{kind}'
        prev = state.get(key, {})
        if prev.get('status') == 'ok':
            log(f'⏭️ {kind} {date_str} 已推送过，跳过')
            continue
        if not os.path.exists(path):
            log(f'⏭️ {kind} {date_str} 报告尚未生成（{os.path.basename(path)}），跳过')
            continue
        log(f'🔧 {kind} {date_str} 未推送成功，执行兜底补推: {path}')
        try:
            r = subprocess.run(
                [sys.executable, SCRIPT, '--type', kind, '--if-not-pushed'],
                capture_output=True, text=True, timeout=120,
                cwd=WORKSPACE,
            )
            out = (r.stdout or '') + (r.stderr or '')
            for ln in out.strip().split('\n')[-4:]:
                log('   ' + ln)
            if r.returncode == 0:
                pushed_any = True
                log(f'✅ {kind} {date_str} 兜底补推完成')
            else:
                log(f'⚠️ {kind} {date_str} 兜底补推返回码 {r.returncode}')
        except Exception as e:
            log(f'⚠️ {kind} {date_str} 兜底补推异常: {e}')

    if not pushed_any:
        log('本轮无需要补推的报告')
    return 0


if __name__ == '__main__':
    sys.exit(main())
