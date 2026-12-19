#!/usr/bin/env python3
"""模拟盘每日日报（A5）+ 四类偏差统计（B2）

每日收盘后跑一次，输出 300 字内日报到固定路径，并归档。

固定路径：
  a_stock_plan/simulated/reports/daily_YYYY-MM-DD.md      （当日最新）
  a_stock_plan/simulated/reports/archive/daily_YYYY-MM-DD.md（归档）

四类偏差（B2，观察期内每天记录）：
  D1 信号生成但未挂单   —— 监控判定成立但 directives.json 里没有对应 pending 单
  D2 挂单未成交         —— 有 pending 单但当日未成交（expired / 仍 pending）
  D3 成交价与限价偏离   —— executed_price 与 max_price 的偏离（>0 即记录）
  D4 应减未减           —— 触发了 MA20/MA30/回撤减仓条件，但仓位未减少

用法：
  python3 sim_daily_report.py                # 今日
  python3 sim_daily_report.py --date 2026-11-28
"""
import os
import sys
import json
import argparse
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

WORKSPACE = "/vol2/YDL/.openclaw/workspace"
SIM_DIR = Path(f"{WORKSPACE}/a_stock_plan/simulated")
POSITIONS = Path(os.environ.get("SIM_POSITIONS", SIM_DIR / "positions.json"))
DIRECTIVES = Path(os.environ.get("SIM_DIRECTIVES", SIM_DIR / "directives.json"))
REPORT_DIR = SIM_DIR / "reports"
ARCHIVE_DIR = REPORT_DIR / "archive"
DEVIATION_LOG = SIM_DIR / "deviations.jsonl"

SPEC_VERSION = os.environ.get("SPEC_VERSION", "v1.6")
SIM_START_DATE = os.environ.get("SIM_START_DATE", "2026-11-30")


def load_json(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def compute_deviations(date_str, pos, dirs):
    """四类偏差（B2）"""
    devs = []

    # --- D1 信号生成但未挂单：监控日志里出现「条件单全数成立」但 directives 无对应单 ---
    d1 = []
    mon_log = Path(f"{WORKSPACE}/logs/watchlist_monitor.log")
    if mon_log.exists():
        try:
            txt = mon_log.read_text(encoding="utf-8", errors="ignore")
            for line in txt.splitlines():
                if "条件单全数成立" in line or "写入买入指令" in line:
                    for code in _codes_in_line(line):
                        d1.append({"code": code, "source": "watchlist_monitor.log"})
        except Exception:
            pass
    pending_codes = {x.get("code") for x in dirs.get("directives", [])
                     if x.get("status") == "pending"}
    for item in d1:
        if item["code"] not in pending_codes:
            devs.append({"date": date_str, "type": "D1_信号未挂单",
                         "code": item["code"], "detail": "监控判定成立但无 pending 指令"})

    # --- D2 挂单未成交 ---
    for x in dirs.get("directives", []):
        if x.get("status") == "expired" and str(x.get("created_at", ""))[:10] == date_str:
            devs.append({"date": date_str, "type": "D2_挂单未成交",
                         "code": x.get("code"),
                         "detail": f"指令 {x.get('id')} 过期未成交（原因：{x.get('skip_reason') or x.get('gate_reason') or '未记录'}）"})

    # --- D3 成交价与限价偏离 ---
    for x in dirs.get("directives", []):
        if x.get("status") == "executed" and str(x.get("executed_at", ""))[:10] == date_str:
            mp, ep = x.get("max_price"), x.get("executed_price")
            if mp and ep:
                dev_pct = round((ep - mp) / mp * 100, 3)
                devs.append({"date": date_str, "type": "D3_成交价偏离",
                             "code": x.get("code"),
                             "detail": f"限价 {mp} / 成交 {ep} / 偏离 {dev_pct:+.2f}%",
                             "deviation_pct": dev_pct})

    # --- D4 应减未减 ---
    for p in pos.get("positions", []):
        marker = p.get("half_reduce_pending") or p.get("ma20_signal")
        if marker:
            devs.append({"date": date_str, "type": "D4_应减未减",
                         "code": p.get("code"),
                         "detail": f"减仓信号存在但仓位未变：{marker}"})
    return devs


def _codes_in_line(line):
    import re
    return re.findall(r"\b(\d{6})\b", line)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None)
    args = ap.parse_args()
    date_str = args.date or datetime.now().strftime("%Y-%m-%d")

    pos = load_json(POSITIONS, {})
    dirs = load_json(DIRECTIVES, {"directives": []})

    capital = pos.get("capital", 0)
    cash = pos.get("cash", 0)
    total = pos.get("total_asset", 0)
    ret = pos.get("total_return_pct", 0.0)
    positions = pos.get("positions", [])

    today_dirs = [x for x in dirs.get("directives", [])
                  if str(x.get("created_at", ""))[:10] == date_str
                  or str(x.get("executed_at", ""))[:10] == date_str]
    executed = [x for x in today_dirs if x.get("status") == "executed"]
    blocked = [x for x in today_dirs if x.get("status") == "blocked_by_gate"]
    expired = [x for x in today_dirs if x.get("status") == "expired"]

    devs = compute_deviations(date_str, pos, dirs)
    if devs:
        with DEVIATION_LOG.open("a", encoding="utf-8") as f:
            for d in devs:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")

    # 回撤：从账本快照估算（若无历史净值则用当前值）
    nav_hist = SIM_DIR / "nav_history.jsonl"
    peak = 0.0
    if nav_hist.exists():
        for line in nav_hist.read_text(encoding="utf-8").splitlines():
            try:
                peak = max(peak, json.loads(line).get("total_asset", 0))
            except Exception:
                continue
    peak = max(peak, total)
    drawdown = round((total / peak - 1) * 100, 2) if peak else 0.0
    with nav_hist.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"date": date_str, "total_asset": total, "cash": cash,
                            "return_pct": ret, "spec_version": SPEC_VERSION},
                           ensure_ascii=False) + "\n")

    # 异常检查
    anomalies = []
    try:
        import sim_trade_executor as ex
        errs = ex.reconcile()
        if errs:
            anomalies.append("对账异常：" + "; ".join(errs))
    except Exception as e:
        anomalies.append(f"对账检查失败：{e}")
    if pos.get("spec_version") and pos.get("spec_version") != SPEC_VERSION:
        anomalies.append(f"账本版本 {pos.get('spec_version')} ≠ 当前 {SPEC_VERSION}")
    if drawdown <= -8:
        anomalies.append(f"回撤 {drawdown}% 已触发 D7 提前终止条件（>8%）")

    # ---------- 生成日报（300 字内） ----------
    L = []
    L.append(f"# 模拟盘日报 {date_str} · {SPEC_VERSION}")
    L.append('- 数据区间与类别：回放/研究区间 2024-12-02 → 2026-12-16（标「回放，非前向验证」，不可作放行依据）；2026-12-18 起每日实跑＝前向真样本（唯一可作放行依据）')
    L.append(f"**净值** ¥{total:,.0f}（{(total/capital-1)*100:+.2f}%）｜现金 ¥{cash:,.0f}｜"
             f"回撤 {drawdown:.2f}%｜持仓 {len(positions)} 只")
    L.append("")
    L.append("**当日**：" + (f"信号 {len(today_dirs)} 条，成交 {len(executed)} 笔，"
                            f"拦截 {len(blocked)} 笔，废单 {len(expired)} 笔。" if today_dirs
                            else "无指令（周末/非交易日）。"))
    if executed:
        L.append("**成交**：" + "；".join(
            f"{x.get('code')} {x.get('executed_shares')}股 @{x.get('executed_price')}" for x in executed))
    L.append("**持仓**：" + ("；".join(
        f"{p['code']} {p['shares']}股 @{p['cost']} 现{p.get('close')} "
        f"止损{p.get('stop_loss')} 止盈{p.get('take_profit_1')}/{p.get('take_profit_2')}"
        for p in positions) if positions else "空仓"))
    L.append("**偏差**：" + (f"共 {len(devs)} 条（"
                             + "；".join(f"{k}:{sum(1 for d in devs if d['type']==k)}" for k in
                                        sorted({d['type'] for d in devs})) + "）"
                             if devs else "0 条"))
    L.append("**异常**：" + ("；".join(anomalies) if anomalies else "无"))
    report = "\n".join(L)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    f1 = REPORT_DIR / f"daily_{date_str}.md"
    f2 = ARCHIVE_DIR / f"daily_{date_str}.md"
    f1.write_text(report, encoding="utf-8")
    f2.write_text(report, encoding="utf-8")

    print(report)
    print(f"\n✅ 日报已生成：{f1}")
    print(f"✅ 归档：{f2}")
    print(f"✅ 偏差记录：{DEVIATION_LOG}（本次 +{len(devs)} 条）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
