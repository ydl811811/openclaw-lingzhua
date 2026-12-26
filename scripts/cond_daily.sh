#!/bin/bash
# 条件单支线 v3.1 每日补算（收盘后）：派生 47 点采样 → 复算触发 → --commit 记账
# 主控天时 2026-12-21 建；唯一写者=灵爪；crontab 只调这一个脚本（不写 %，避免 cron 把 % 当换行）
set -u
WS=/vol2/YDL/.openclaw/workspace
cd "$WS" || exit 9
D=$(date +%Y%m%d)
P=$(ls -1 a_stock_plan/live/paper/orders 2>/dev/null | awk -v d="$D" '$0<d' | tail -1)
echo "[$(date '+%F %T')] cond_daily START date=$D prev=$P"

# 1) 从当日已落盘分时派生 47 点采样 CSV
python3 scripts/minute_capture.py --date "$D" --write-cond
rc1=$?
echo "  minute_capture rc=$rc1"

# 2) 复算触发并记账（--commit 才写 state/ledger/report）
if [ -n "$P" ] && [ -f "a_stock_plan/live/paper/orders/$P/signal_$P.json" ]; then
  python3 scripts/replay_v31.py --date "$D" --plan "a_stock_plan/live/paper/orders/$P/signal_$P.json" --commit
  rc2=$?
  echo "  replay_v31 rc=$rc2"
else
  echo "  replay_v31 SKIP: 计划单不存在 (prev=$P)"
  rc2=7
fi

# 3) check_three（照 paper_etf_daily.check_three）：nav==equity、as_of==当日、cash+mv==equity
#    不一致写 ⚠ INCONSISTENT 进 paper_cond/FA.md 并 A2A 报天时
rc3=0
python3 - <<'PY' || rc3=1
import json, sys, datetime as _dt
sys.path.insert(0, "/vol2/YDL/.openclaw/workspace/scripts")
WS = "/vol2/YDL/.openclaw/workspace"
D = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8))).strftime("%Y%m%d")
st = json.load(open(WS + "/a_stock_plan/live/paper_cond/state.json", encoding="utf-8"))
cash = float(st.get("cash", 0))
mv = sum(int(p["shares"]) * float(p["last_px"]) for p in st.get("positions", []))
eq_calc = round(cash + mv, 2)
nav, eq, as_of = st.get("nav"), st.get("equity"), str(st.get("as_of", ""))
probs = []
if nav is None or eq is None or abs(float(nav) - float(eq)) > 0.01:
    probs.append(f"nav={nav}≠equity={eq}")
if abs(eq_calc - float(eq or 0)) > 0.01:
    probs.append(f"cash+mv={eq_calc}≠equity={eq}")
if as_of != D:
    probs.append(f"as_of={as_of}≠{D}")
if probs:
    ts = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"> ⚠ INCONSISTENT（{ts}）：" + "；".join(probs)
    with open(WS + "/a_stock_plan/live/paper_cond/FA.md", "a", encoding="utf-8") as f:
        f.write("\n" + line + "\n")
    print("[cond check_three] " + line, flush=True)
    # 仅生产路径发 A2A；沙箱/测试路径（WS 非工作区）只写本地 FA.md，禁止报天时
    if WS != "/vol2/YDL/.openclaw/workspace":
        sys.exit(1)
    try:
        from paper_etf_daily import notify_tianshi
        notify_tianshi(f"[龙爪 paper_cond] {D} 三件不一致（INCONSISTENT）：" + "；".join(probs))
    except Exception as e:
        print(f"[cond check_three] A2A 通知失败：{e}", flush=True)
    sys.exit(1)
print(f"[cond check_three] 三件一致 OK（nav=equity={eq} cash={cash} mv={round(mv,2)} as_of={as_of}）", flush=True)
PY
echo "[$(date '+%F %T')] cond_daily END rc_minute=$rc1 rc_replay=$rc2 rc_check=$rc3"
exit $(( rc1 != 0 ? rc1 : (rc2 != 0 ? rc2 : rc3) ))
