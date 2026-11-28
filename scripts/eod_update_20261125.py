#!/usr/bin/env python3
"""2026-11-25 收盘写回（同花顺主源 + 腾讯兜底，双源一致门槛）"""
import json, pathlib, datetime, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from quote_unified import fetch_verified

BASE = pathlib.Path("/home/YDL/.openclaw/workspace/a_stock_plan/simulated")
POS = BASE / "positions.json"
d = json.loads(POS.read_text(encoding="utf-8"))

codes = sorted(set([p["code"] for p in d["positions"]] +
                   [o["code"] for o in d["pending_orders"] if o.get("status") == "active_pending"]))
ok, quotes, report = fetch_verified(codes)
print("codes:", codes, "ok:", ok, "mismatch:", report["mismatch"], "missing:", report["missing"])
if not ok:
    print("❌ 双源未一致，拒绝写回"); sys.exit(1)
CLOSE = {c: {"close": quotes[c]["close"], "low": quotes[c].get("low"), "high": quotes[c].get("high"), "prev": quotes[c].get("prev")} for c in codes}
for c in codes:
    print(" ", c, CLOSE[c])

for p in d["positions"]:
    c = CLOSE.get(p["code"])
    if not c: continue
    p["close"] = c["close"]
    p["market_value"] = round(p["shares"] * c["close"], 2)
    p["pnl_pct"] = round((c["close"] - p["cost"]) / p["cost"] * 100, 2)

total = round(d["cash"] + sum(p["market_value"] for p in d["positions"]), 2)
d["total_asset"] = total
d["total_return_pct"] = round((total - d["capital"]) / d["capital"] * 100, 2)
d["as_of"] = "2026-11-25T15:35:00+08:00"

now = datetime.datetime.now().isoformat()
for o in d["pending_orders"]:
    if o.get("status") != "active_pending": continue
    c = CLOSE.get(o["code"])
    if not c: continue
    cb, dl = o.get("cancel_below"), c["low"]
    if cb is not None and dl is not None and dl <= cb:
        o["status"] = "cancelled"
        o["cancel_reason"] = f"2026-11-25 取消：当日最低 {dl} <= 取消线 {cb}，取消线击穿，一票否决。收盘 {c['close']}。"
        o["cancelled_at"] = now
        print("CANCELLED", o["code"], o["name"], dl, "<=", cb)
    else:
        print("KEPT", o["code"], o["name"], "low", dl, "> cancel_below", cb)

flags = []
for p in d["positions"]:
    sl = p.get("stop_loss")
    if sl:
        pad = (p["close"] - sl) / p["close"] * 100
        flags.append(f"{p['code']} {p['name']} 持仓 {p['shares']} 份，收盘 {p['close']} / 当日最低 {CLOSE[p['code']]['low']}，距止损 {sl} 尚有 +{pad:.2f}%")
pos_value = sum(p["market_value"] for p in d["positions"])
flags.append(f"仓位 {pos_value/total*100:.2f}%（{len(d['positions'])} 只），现金 {d['cash']:,.2f}，总资产 {total:,.2f}（{d['total_return_pct']:+.2f}%）")
flags.append("2026-11-25 P0：执行器三方合并复活已平仓持仓 → 600619 被重复平仓 22 次，现金虚增 +62,720.57。09:45 已回滚并修复（主动删除集 + 当日重复止损硬防线 + 交易前对账闸门）。")
flags.append("2026-11-25 全天：1 笔止损（600619 海立股份 @14.34，+51.57），0 买入，0 提醒。605488 福莱新材条件单 3 项门槛不成立未成交。")
d["risk_flags"] = flags
d["note"] = d["note"] + (" 2026-11-25 收盘：写回双源一致收盘价（512690 0.435）。600619 海立股份 09:30 触发止损（当日最低 14.31 ≤ 止损 14.40）清仓 200 股 @14.34，盈亏 +51.57(+2.06%)。"
 " 09:30-09:36 重复平仓 22 次属执行器缺陷（账本合并复活持仓），09:45 回滚并修复三项，已作废。"
 " 605488 福莱新材条件单保留（当日最低 49.00 > 取消线 45.00）。全天 0 买入 0 提醒。")
POS.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"\n总资产 {total:,.2f} 收益率 {d['total_return_pct']:+.2f}% 现金 {d['cash']:,.2f}")
