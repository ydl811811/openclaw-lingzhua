#!/usr/bin/env python3
"""2026-11-23 收盘更新：写回收盘价 + 处理条件单取消线

口径与 scripts/候选股买入信号监控.py 一致：
  cancel_below 为一票否决 —— 当日最低 <= cancel_below 即条件单失效
数据源：腾讯/新浪/东财 三源交叉校验一致（2026-11-23 15:29 抓取）
"""
import json, pathlib, datetime

BASE = pathlib.Path("/home/YDL/.openclaw/workspace/a_stock_plan/simulated")
POS = BASE / "positions.json"

# 2026-11-23 收盘权威数据（三源一致：腾讯 qt.gtimg.cn / 新浪 hq.sinajs.cn / 东财 push2）
CLOSE = {
    "512690": {"close": 0.432, "day_low": 0.426, "day_high": 0.435, "prev_close": 0.431},
    "300613": {"close": 72.03, "day_low": 63.03, "day_high": 73.66, "prev_close": 64.43},
    "600619": {"close": 14.35, "day_low": 13.18, "day_high": 14.42, "prev_close": 13.81},
}

d = json.loads(POS.read_text(encoding="utf-8"))
now = datetime.datetime.now().isoformat()

# 1. 持仓：写回收盘价、重算市值/浮盈/总资产
for p in d["positions"]:
    c = CLOSE.get(p["code"])
    if not c:
        continue
    p["close"] = c["close"]
    p["market_value"] = round(p["shares"] * c["close"], 2)
    p["pnl_pct"] = round((c["close"] - p["cost"]) / p["cost"] * 100, 2)

total = round(d["cash"] + sum(p["market_value"] for p in d["positions"]), 2)
d["total_asset"] = total
d["total_return_pct"] = round((total - d["capital"]) / d["capital"] * 100, 2)
d["as_of"] = "2026-11-23T15:30:00+08:00"

# 2. 条件单：取消线一票否决
for o in d["pending_orders"]:
    if o.get("status") != "active_pending":
        continue
    c = CLOSE.get(o["code"])
    if not c:
        continue
    cb = o.get("cancel_below")
    if cb is not None and c["day_low"] <= cb:
        o["status"] = "cancelled"
        o["cancel_reason"] = (
            f"2026-11-23 取消：当日最低 {c['day_low']} <= 取消线 {cb}，"
            f"取消线击穿，条件单失效（一票否决，与监控脚本同一口径）。收盘 {c['close']}。"
        )
        o["cancelled_at"] = now
        print(f"CANCELLED {o['code']} {o['name']}: low {c['day_low']} <= cancel_below {cb}")
    else:
        print(f"KEPT {o['code']} {o['name']}: low {c['day_low']} > cancel_below {cb}")

# 3. risk_flags 重算
flags = []
for p in d["positions"]:
    sl = p.get("stop_loss")
    if sl:
        pad = (p["close"] - sl) / p["close"] * 100
        flags.append(
            f"{p['code']} {p['name']} 持仓 {p['shares']} 股，11/23 收盘 {p['close']} "
            f"/ 当日最低 {CLOSE.get(p['code'],{}).get('day_low','?')}，"
            f"距止损 {sl} 尚有 +{pad:.2f}%"
        )
pos_value = sum(p["market_value"] for p in d["positions"])
flags.append(
    f"仓位 {pos_value/total*100:.2f}%（{len(d['positions'])} 只），现金 {d['cash']:,.2f}，"
    f"总资产 {total:,.2f}（{d['total_return_pct']:+.2f}%）"
)
flags.append(
    "P0 已修（2026-11-23 11:16）：盘前 low=0.000 误触发止损 → 抓取层/判定层/执行层三重防护；"
    "09:10 误清仓已于 11:20 回滚"
)
flags.append(
    "11/23 全天 0 成交 0 提醒：300613 回踩区间成立但量比未缩（放量），600619 现价高于买入上沿 13.65"
)
d["risk_flags"] = flags

d["note"] = d["note"] + (
    " 2026-11-23 收盘：写回三源一致收盘价（512690 0.432 / 300613 72.03 / 600619 14.35）；"
    "300613 当日最低 63.03 已击穿取消线 63.50 → 条件单取消（一票否决）；"
    "600619 当日最低 13.18 高于取消线 12.80 → 保留。全天 0 成交 0 提醒，持仓无增减。"
)

POS.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"\n总资产 {total:,.2f}  收益率 {d['total_return_pct']:+.2f}%  现金 {d['cash']:,.2f}")
for p in d["positions"]:
    print(f"  {p['code']} {p['name']} {p['shares']}股 收盘{p['close']} 浮盈{p['pnl_pct']:+.2f}% 市值{p['market_value']:,.2f}")
