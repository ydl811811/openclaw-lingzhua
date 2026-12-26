#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人造 -8.1% 止损演练（裁决-20261221-104③ 交付物）。

在沙箱副本上驱动 runner(paper_etf_daily.py) 的真实代码路径：
  close 阶段：成本 4.43 / 收盘 4.07 = -8.1% → 触发周频止损、落 stop_pending；
  open  阶段：次日开盘全卖 → action=stop_exit、ledger 落账行、state 归零。
不碰 live/paper_etf 真账（ROOT/LEDGER/STATE/DAILY 全重定向到临时目录）。
次日开盘价若在真实 K 线中不存在（未来日），注入一根合成 bar 保证可复现。

用法： python3 scripts/paper_etf_stop_rehearsal.py
"""
import argparse, json, os, shutil, sys, tempfile

WS = "/vol2/YDL/.openclaw/workspace"
sys.path.insert(0, f"{WS}/scripts")
import paper_etf_daily as p

REAL = f"{WS}/a_stock_plan/live/paper_etf"

def main():
    sb = tempfile.mkdtemp(prefix="paper_etf_rehearse_")
    for f in ("state.json", "ledger.csv", "daily.md"):
        shutil.copy(f"{REAL}/{f}", f"{sb}/{f}")
    p.ROOT, p.LEDGER, p.STATE, p.DAILY = sb, f"{sb}/ledger.csv", f"{sb}/state.json", f"{sb}/daily.md"

    bars = p.fetch_kline(300)
    ex_close, sig, ex_open = "20261221", "20261218", "20261222"
    close_px = next(b[2] for b in bars if b[0].replace("-", "") == ex_close)
    # 次日开盘价：真实 K 线有则用，否则用今日收盘价作合成开盘（演练确定性）
    if any(b[0].replace("-", "") == ex_open for b in bars):
        open_px = next(b[1] for b in bars if b[0].replace("-", "") == ex_open)
    else:
        open_px = close_px
        bars = bars + [(f"{ex_open[:4]}-{ex_open[4:6]}-{ex_open[6:]}", open_px, open_px)]
    sell_px = round(open_px - p.SLIP_PER_SHARE, 4)   # 真实开盘价 - 1跳（卖出滑点）
    cost = round(sell_px / (1 - 0.081), 4)           # 人造 -8.1% 成本（按卖出价反推，精确）
    shares = 14700                                    # 整数手
    print("=" * 72)
    print("人造 -8.1% 止损演练（沙箱，不动真账）")
    print(f"成本={cost}  收盘={close_px}  次日开盘={open_px}  卖出价={sell_px}  "
          f"浮亏={(sell_px-cost)/cost*100:.2f}%  持仓={shares}股")
    print("=" * 72)

    st = json.load(open(p.STATE, encoding="utf-8"))
    st["cash"] = 2000.0
    st["positions"] = [{"code": p.CODE, "shares": shares, "cost": cost,
                        "entry_date": "20261130", "fee": 2.0}]
    st["stop_pending"] = False
    st["updated"] = ex_close

    a_close = argparse.Namespace(phase="close", exec_date=ex_close,
                                 signal_date=None, dry=False)
    rc1 = p.do_close(a_close, bars, st)
    print(f"\n[close 阶段] rc={rc1}  stop_pending={st.get('stop_pending')}")
    print("close 落账行:", p.load_ledger()[-1])

    a_open = argparse.Namespace(phase="open", exec_date=ex_open,
                                signal_date=ex_close, dry=False)
    rc2 = p.do_open(a_open, bars, st)
    print(f"\n[open 阶段] rc={rc2}  stop_pending={st.get('stop_pending')}")
    print("open 落账行 :", p.load_ledger()[-1])
    print("state 持仓  :", st["positions"], " cash=", st["cash"], " nav=", st["nav"])

    fill = json.load(open(f"{p.ROOT}/orders/{ex_open}/fill.json", encoding="utf-8"))
    print("\n[stop_exit 成交明细]")
    print(json.dumps({"action": fill["action"], "stop_exit": fill["stop_exit"],
                      "fills": fill["fills"], "pos_shares": fill["pos_shares"]},
                     ensure_ascii=False, indent=1))
    print("\n沙箱目录:", sb)

if __name__ == "__main__":
    main()
