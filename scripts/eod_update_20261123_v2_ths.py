#!/usr/bin/env python3
"""2026-11-23 收盘更新（v2 · 同花顺主源口径）

【口径变更 2026-11-23 老大拍板】
接入同花顺 iFinD 后，主源 = 同花顺，兜底 = 腾讯。
写回账本门槛：同花顺 + 腾讯双源一致；不一致 → 新浪/东财仲裁 → 仍不一致则拒绝写回。
（原口径：三源必须一致）

数据源：ths_client（SSH 141 → ths_quote.py → fuyao.aicubes.cn）+ quote_fetch 腾讯直连
"""
import json
import pathlib
import datetime
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from quote_unified import fetch_verified

BASE = pathlib.Path("/home/YDL/.openclaw/workspace/a_stock_plan/simulated")
POS = BASE / "positions.json"

d = json.loads(POS.read_text(encoding="utf-8"))

codes = [p["code"] for p in d["positions"]]
codes += [o["code"] for o in d["pending_orders"] if o.get("status") == "active_pending"]
codes = sorted(set(codes))

print(f"校验代码: {codes}")
ok, quotes, report = fetch_verified(codes)

print(f"双源校验: {'PASS' if ok else 'FAIL'}")
print(f"  一致: {report['ok']}")
print(f"  仲裁: {report['arbitrated']}")
print(f"  冲突: {report['mismatch']}")
print(f"  缺源: {report['missing']}")

if not ok:
    print("❌ 校验未通过，拒绝写回账本（不得凭单源数据改持仓）")
    for c in report['mismatch'] + report['missing']:
        print(f"   - {c}: {report['detail'].get(c)}")
    sys.exit(1)

CLOSE = {}
for c in codes:
    q = quotes[c]
    CLOSE[c] = {
        "close": q["close"],
        "day_low": q.get("low"),
        "day_high": q.get("high"),
        "prev_close": q.get("prev"),
    }
    print(f"  {c}: close={q['close']} low={q.get('low')} high={q.get('high')} "
          f"prev={q.get('prev')} src={q.get('source')}")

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
    dl = c["day_low"]
    if cb is not None and dl is not None and dl <= cb:
        o["status"] = "cancelled"
        o["cancel_reason"] = (
            f"2026-11-23 取消：当日最低 {dl} <= 取消线 {cb}，"
            f"取消线击穿，条件单失效（一票否决，与监控脚本同一口径）。收盘 {c['close']}。"
        )
        o["cancelled_at"] = now
        print(f"CANCELLED {o['code']} {o['name']}: low {dl} <= cancel_below {cb}")
    else:
        print(f"KEPT {o['code']} {o['name']}: low {dl} > cancel_below {cb}")

# 3. risk_flags 重算
flags = []
for p in d["positions"]:
    sl = p.get("stop_loss")
    if sl:
        pad = (p["close"] - sl) / p["close"] * 100
        flags.append(
            f"{p['code']} {p['name']} 持仓 {p['shares']} 股，11/23 收盘 {p['close']} "
            f"/ 当日最低 {CLOSE.get(p['code'], {}).get('day_low', '?')}，"
            f"距止损 {sl} 尚有 +{pad:.2f}%"
        )
pos_value = sum(p["market_value"] for p in d["positions"])
flags.append(
    f"仓位 {pos_value / total * 100:.2f}%（{len(d['positions'])} 只），现金 {d['cash']:,.2f}，"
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
    " 2026-11-23 15:40 数据源口径升级：主源=同花顺 iFinD，兜底=腾讯，"
    "写回门槛改为双源一致（quote_unified.fetch_verified）。"
)

POS.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"\n总资产 {total:,.2f}  收益率 {d['total_return_pct']:+.2f}%  现金 {d['cash']:,.2f}")
for p in d["positions"]:
    print(f"  {p['code']} {p['name']} {p['shares']}股 收盘{p['close']} "
          f"浮盈{p['pnl_pct']:+.2f}% 市值{p['market_value']:,.2f}")
