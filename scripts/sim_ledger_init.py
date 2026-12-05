#!/usr/bin/env python3
"""模拟盘账本初始化（A2：参数外置）

用途：建立「一个月观察期」的起始账本，参数全部来自环境变量：
  SIM_CAPITAL     虚拟本金（默认 1000000）
  SIM_START_DATE  起算日（默认 2026-11-30）
  SPEC_VERSION    规格版本号（默认 v1.5）

安全设计：
  1. **不覆盖已有账本**（除非显式 --force），避免误毁现有 512690 持仓。
  2. 只写 positions.json / directives.json 两个账本文件，**不下任何单**。
  3. 现有持仓按成本价原样结转（老大特意保留的 512690 防御底仓），
     现金 = 虚拟本金 − 结转持仓成本。

用法：
  python3 sim_ledger_init.py              # 幂等：已存在则拒绝
  python3 sim_ledger_init.py --force      # 覆盖重建（谨慎）
  SIM_CAPITAL=2000000 python3 sim_ledger_init.py --force
"""
import os
import sys
import json
import shutil
from datetime import datetime
from pathlib import Path

WORKSPACE = "/vol2/YDL/.openclaw/workspace"
SIM_DIR = Path(f"{WORKSPACE}/a_stock_plan/simulated")
POSITIONS = Path(os.environ.get("SIM_POSITIONS", SIM_DIR / "positions.json"))
DIRECTIVES = Path(os.environ.get("SIM_DIRECTIVES", SIM_DIR / "directives.json"))

SIM_CAPITAL = float(os.environ.get("SIM_CAPITAL", "1000000"))
SIM_START_DATE = os.environ.get("SIM_START_DATE", "2026-11-30")
SPEC_VERSION = os.environ.get("SPEC_VERSION", "v1.6")

# 结转持仓：老大 11/24 特意保留的防御底仓，**原样结转，不动止损/止盈**
CARRY_OVER = [
    {"code": "512690", "name": "酒ETF", "rail": "波段",
     "shares": 24000, "cost": 0.41,
     "stop_loss": 0.415, "take_profit_1": 0.44, "take_profit_2": 0.45,
     # 2026-12-04 P0 修复：11-24 决策「止盈 0.44 开启自动减半（take_profit_auto=half），
     # 0.45 清仓位未开自动」在 11-29 账本重建时被**静默丢弃**（本结构只搬了
     # take_profit_1/2，没搬 take_profit_auto）→ 自动止盈分支首行 continue，
     # 止盈从未触发过。归档 positions.json.bak.20261125_0945_polluted_pre_rollback
     # 证明 11-25~11-27 账本里确实是 "half"，断点就在这次重建。
     # 「原样结转」的语义要求把**开关**也一起结转，否则结转出来的配置是哑的。
     "take_profit_auto": "half",
     "note": "老大 11/24 特意保留的防御底仓，结转自 11-28 账本"},
]


def main():
    force = "--force" in sys.argv
    if POSITIONS.exists() and not force:
        print(f"❌ 账本已存在：{POSITIONS}")
        print("   如确需重建，加 --force（旧账本会先备份到 archive/）")
        return 1

    if POSITIONS.exists():
        bak_dir = SIM_DIR / "archive"
        bak_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        shutil.copy(POSITIONS, bak_dir / f"positions_{stamp}.json")
        shutil.copy(DIRECTIVES, bak_dir / f"directives_{stamp}.json") \
            if DIRECTIVES.exists() else None
        print(f"📦 旧账本已备份到 {bak_dir}")

    positions = []
    tc = 0.0
    for c in CARRY_OVER:
        mv = round(c["shares"] * c["cost"], 2)
        positions.append({
            "code": c["code"], "name": c["name"], "rail": c["rail"],
            "shares": c["shares"], "cost": c["cost"], "close": c["cost"],
            "pnl_pct": 0.0, "market_value": mv,
            "stop_loss": c["stop_loss"],
            "take_profit_1": c["take_profit_1"], "take_profit_2": c["take_profit_2"],
            # 2026-12-04 P0：连同 take_profit_auto 开关一起结转，否则「原样结转」出来的是哑配置
            "take_profit_auto": c.get("take_profit_auto"),
            "note": c["note"], "spec_version": SPEC_VERSION,
            "opened_at": f"{SIM_START_DATE}T00:00:00", "env_k": None,
            "shape": None, "risk_share": None, "carried_over": True,
        })
        tc += mv

    cash = round(SIM_CAPITAL - tc, 2)
    tv = round(sum(p["market_value"] for p in positions), 2)
    ledger = {
        "capital": SIM_CAPITAL,
        "cash": cash,
        "positions": positions,
        "total_asset": round(cash + tv, 2),
        "total_return_pct": 0.0,
        "fees": 0.0,
        "realized_pnl": 0.0,
        "pending_orders": [],
        "auto_stop_log": [],
        # A2：参数外置后的溯源信息
        "sim_start_date": SIM_START_DATE,
        "spec_version": SPEC_VERSION,
        "sim_capital": SIM_CAPITAL,
        "init_at": datetime.now().isoformat(),
        "init_note": ("一个月观察期起始账本。参数来自环境变量 "
                      "SIM_CAPITAL / SIM_START_DATE / SPEC_VERSION。"
                      "纯账本，无任何真实下单能力。"),
    }
    POSITIONS.parent.mkdir(parents=True, exist_ok=True)
    POSITIONS.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

    if not DIRECTIVES.exists():
        DIRECTIVES.write_text(json.dumps({"directives": []}, ensure_ascii=False, indent=2),
                              encoding="utf-8")

    print(f"✅ 账本已初始化：{POSITIONS}")
    print(f"   虚拟本金 : ¥{SIM_CAPITAL:,.2f}  (SIM_CAPITAL)")
    print(f"   起算日   : {SIM_START_DATE}  (SIM_START_DATE)")
    print(f"   规格版本 : {SPEC_VERSION}  (SPEC_VERSION)")
    print(f"   现金     : ¥{cash:,.2f}")
    print(f"   结转持仓 : {[(p['code'], p['shares'], p['cost']) for p in positions]}")
    print(f"   总资产   : ¥{ledger['total_asset']:,.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
