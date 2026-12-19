#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MiniMax M Plan 用量查询（只读）

数据源：官方 endpoint https://api.minimaxi.com/backend/account/token_plan/remains_percent
API key 从 ~/.openclaw/openclaw.json 读取，不打印。

Token 换算（2026-12-14 实测反推，供估算，非官方口径）：
  实测发 175,129 token，5h 已用 29%→31%（+2%）
  → 每 1% ≈ 87,500 token，5h 窗口满额 ≈ 8.75M token
  官方按百分比计量、不公布固定 token 定额；缓存命中会降低实际扣减。
  ⚠️ 2026-12-21 需用同样方法复测，观察缓存是否改变换算比。

用法：python3 scripts/minimax_usage.py
"""
import json
import urllib.request
from datetime import datetime, timezone, timedelta

CFG = "/vol2/YDL/.openclaw/openclaw.json"
URL = "https://api.minimaxi.com/backend/account/token_plan/remains_percent"
TZ = timezone(timedelta(hours=8))

# --- 固化的换算常数（2026-12-14 实测基准）---
TOKEN_PER_PERCENT_5H = 87_500      # 5h 窗口每 1% 对应 token
TOKEN_PER_PERCENT_WEEK = 87_500 * 6  # 周窗口粗估(5h×6)，仅参考
CALIBRATED_AT = "2026-12-14"


def ts(ms):
    return datetime.fromtimestamp(ms / 1000, TZ).strftime("%Y-%m-%d %H:%M")


def pct_value(v):
    """把 '24%' / 24 / 75 统一转成整数百分比数字"""
    if v is None:
        return None
    s = str(v).rstrip("%")
    try:
        return int(float(s))
    except ValueError:
        return None


def main():
    cfg = json.load(open(CFG))
    key = cfg["models"]["providers"]["minimax"]["apiKey"]
    req = urllib.request.Request(
        URL, headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as r:
        data = json.load(r)

    base = data.get("base_resp", {})
    if base.get("status_code") != 0:
        print("查询失败:", base.get("status_msg"))
        return

    now = datetime.now(TZ).timestamp() * 1000
    print(f"查询时间: {datetime.now(TZ).strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"（换算基准 {CALIBRATED_AT} 实测：每1%≈{TOKEN_PER_PERCENT_5H:,} token，估算值非官方口径）\n")

    for pool in data.get("model_remains", []):
        name = pool.get("model_name", "general")
        # remains_percent 接口给的是「已用%」；v1/token_plan/remains 给的是「剩余%」
        used5 = pct_value(pool.get("current_interval_used_percent"))
        usedw = pct_value(pool.get("current_weekly_used_percent"))
        rem5 = pct_value(pool.get("current_interval_remaining_percent"))
        remw = pct_value(pool.get("current_weekly_remaining_percent"))
        # 归一化成「已用%」
        if used5 is None and rem5 is not None:
            used5 = 100 - rem5
        if usedw is None and remw is not None:
            usedw = 100 - remw

        end5 = pool.get("end_time", 0)
        endw = pool.get("weekly_end_time", 0)

        print(f"===== MiniMax M Plan 用量 ({name}) =====")
        if used5 is not None:
            left5 = 100 - used5
            tok5 = left5 * TOKEN_PER_PERCENT_5H
            print(f"5小时窗口: 已用 {used5}%  剩余 {left5}%  ≈ {tok5/1e6:.2f}M token")
            print(f"  窗口结束 {ts(end5)}  (距重置 {round((end5-now)/1000/3600,2)} 小时)")
        if usedw is not None:
            leftw = 100 - usedw
            print(f"周窗口:    已用 {usedw}%  剩余 {leftw}%")
            print(f"  窗口结束 {ts(endw)}  (距重置 {round((endw-now)/1000/86400,2)} 天)")
        print()


if __name__ == "__main__":
    main()
