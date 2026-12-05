#!/usr/bin/env python3
"""2026-11-20 收盘更新：写回收盘价 + 处理取消线击穿（002475）

口径与 scripts/候选股买入信号监控.py 一致：
  cancel_below 为一票否决 —— 当日最低 <= cancel_below 即条件单失效
数据源：stock_quote.py（腾讯/新浪/东财三源，已交叉校验一致）
"""
import json, pathlib, datetime

BASE = pathlib.Path("/vol2/YDL/.openclaw/workspace/a_stock_plan/simulated")
POS = BASE / "positions.json"

# 2026-11-20 收盘权威数据（三源一致）
CLOSE = {
    "512690": {"close": 0.431, "day_low": 0.427, "prev_close": 0.440},
    "002475": {"close": 45.70, "day_low": 45.52, "prev_close": 47.65},
    "603379": {"close": 42.99, "day_low": 42.77, "prev_close": 46.10},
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
d["as_of"] = "2026-11-20T15:00:00+08:00"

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
            f"2026-11-20 取消：当日最低 {c['day_low']} <= 取消线 {cb}，"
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
        pad = round((p["close"] - sl) / sl * 100, 2)
        flags.append(
            f"{p['code']} {p['name']} 收盘 {p['close']}，止损 {sl}，安全垫 {round(p['close']-sl,3)}（+{pad}%）"
        )
pos_ratio = round(sum(p["market_value"] for p in d["positions"]) / total * 100, 2)
flags.append(f"仓位 {pos_ratio}%（{len(d['positions'])} 只），现金 {d['cash']}")
d["risk_flags"] = flags

# 4. note 追加今日动作
d["note"] += (
    " 2026-11-20 收盘：写回三源一致收盘价（512690 0.431 / 002475 45.70 / 603379 42.99）；"
    "002475 条件单因当日最低 45.52 击穿取消线 45.69 而取消（一票否决，与监控脚本同一口径）；"
    "603379 当日最低 42.77 未击穿取消线 41.30，保留。全天 0 成交、0 提醒，持仓无增减。"
)

POS.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

print("")
print("=== 更新后 ===")
print(f"as_of: {d['as_of']}")
print(f"总资产: {d['total_asset']} ({d['total_return_pct']}%)  现金: {d['cash']}")
for p in d["positions"]:
    print(f"  持仓 {p['code']} {p['name']} {p['shares']}份 收盘{p['close']} 市值{p['market_value']} 浮盈{p['pnl_pct']}%")
for o in d["pending_orders"]:
    print(f"  条件单 {o['code']} {o['name']}: {o['status']}")
print(f"仓位: {pos_ratio}%")
