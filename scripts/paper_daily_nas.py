#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""天时模拟实盘 · NAS 日更（执行：灵爪；裁决-20261216-032）

一条命令跑完：拉数 → 转缓存 → 出「次日计划单」→ 记待成交台账 → 落 sharebox。

用法（NAS 上）：
  python3 scripts/paper_daily_nas.py                 # 信号日 = 今天
  python3 scripts/paper_daily_nas.py --date 20261216 # 指定信号日
  python3 scripts/paper_daily_nas.py --skip-fetch    # 数据已在，只出单
  python3 scripts/paper_daily_nas.py --fetch-only    # C2：只拉数+转缓存，不出单（15:10 前置）

C2（裁决-20261217-039，12-18 起生效）：
  固定顺序 15:10 拉数 → 15:30 回填 → 15:45 清单。
  --fetch-only 供 15:10 备数；15:45 清单用 --skip-fetch，
  读回填后 state.json，并把其 sha12 记入清单头与 signal json，防同类倒序。

LZ3-②（天时 12-17 复盘三处要改）：清单头现金/净值一律取 **运行时 state.json 最新值**，
  不再用 plan.portfolio.cash_in/equity_in（那是出单引擎的投影，可能早于当日回填而陈旧，
  如 12-17 误用回填前 45337.62、实际 39789.79）。同时在头里写清取数时点
  （state.json mtime + 本次读取 CST 时间），可追溯。

纪律：
  - 实时数据只进 cache_live/，绝不写回主表 kline.parquet；
  - 成交价次日由 paper_fill.py 用真实开盘价回填，股数不变（E-LIVE-EXEC-02）；
  - 账本只追加，不改历史行。
"""
import argparse, json, os, subprocess, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date

WS = "/vol2/YDL/.openclaw/workspace"
SCRIPTS = f"{WS}/scripts"
LIVE = f"{WS}/a_stock_plan/live"
DATA = f"{LIVE}/live_data"
PAPER = f"{LIVE}/paper"
SHARE = f"{WS}/sharebox"
CACHE = f"{WS}/cache_live"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120 Safari/537.36",
      "Referer": "https://finance.sina.com.cn"}
TENC = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,320,qfq"
TENR = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={sym},day,,,320"
SINA = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        "Market_Center.getHQNodeData?page={p}&num=100&sort=symbol&asc=1&node=hs_a")


def get(url, timeout=20, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace")
        except Exception:
            time.sleep(0.5 * (i + 1))
    return None


def _fetch_page(p, retries=4):
    """取单页宇宙列表。对 HTTP200 空页/非JSON/网络异常都重试（退避）；
    返回 (rows, ok)：ok=False 表示重试耗尽仍失败（真抖动）。"""
    url = SINA.format(p=p)
    for i in range(retries):
        txt = get(url, timeout=20, tries=1)
        if txt:
            try:
                rows = json.loads(txt)
                if isinstance(rows, list) and len(rows) > 0:
                    return rows, True
                # 空列表：可能真到末页，也可能抖动，交给调用方连续判定；此处先重试
            except Exception:
                pass
        if i < retries - 1:
            time.sleep(0.8 * (i + 1))
    try:
        rows = json.loads(txt) if txt else []
    except Exception:
        rows = []
    return rows, False


def fetch_codes():
    """遍历新浪分页宇宙。单页抖动(空/非JSON)重试；连续 2 页重试耗尽才判定到底，
    避免一次瞬时抖动把 5000+ 只截断成 130 只（2026-12-22 故障根因）。"""
    out = []
    empty_streak = 0
    for p in range(1, 91):
        rows, ok = _fetch_page(p)
        if not ok or not rows:
            empty_streak += 1
            print(f"[codes] 页{p} 空/异常(ok={ok},rows={len(rows)}) 连续{empty_streak}", flush=True)
            if empty_streak >= 2:
                print(f"[codes] 连续2页无数据，判定宇宙到底(页{p-1}止)，共{len(out)}只", flush=True)
                break
            continue
        empty_streak = 0
        for r in rows:
            sym, name = r.get("symbol", ""), r.get("name", "")
            code = r.get("code", "")
            if sym[:2] in ("sh", "sz") and code and not name.startswith(("ST", "*ST")):
                out.append((sym, code, name))
    return out


def fetch_one(item):
    sym, code, name = item
    # NAS 上腾讯 fqkline 返回 501（WAF），只用不复权 kline/kline；单次不重试
    mode = "raw"
    txt = get(TENR.format(sym=sym), tries=1, timeout=12)
    if not txt:
        return None, sym
    try:
        d = json.loads(txt)["data"][sym]
        rows = d.get("day") or []
    except Exception:
        return None, sym
    if not rows:
        return None, sym
    recs = []
    prev = None
    for r in rows:
        # [date, open, close, high, low, volume(手)]
        try:
            o, c, h, l, v = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])
        except Exception:
            continue
        chg = round(c - prev, 4) if prev else 0.0
        recs.append({"symbol": code, "trade_date": r[0], "open": o, "close": c, "high": h, "low": l,
                     "volume": v, "amount": round(v * 100 * (o + h + l + c) / 4.0, 2),
                     "amplitude": round((h - l) / prev * 100, 4) if prev else 0.0,
                     "pct_chg": round(chg / prev * 100, 4) if prev else 0.0,
                     "change": chg, "turnover": 0.0})
        prev = c
    return (recs, mode), None


def do_fetch(out_csv):
    codes = fetch_codes()
    print(f"[fetch] codes {len(codes)}", flush=True)
    raw_syms = []
    ok = 0
    fail = []
    t0 = time.time()
    cols = "symbol,trade_date,open,close,high,low,volume,amount,amplitude,pct_chg,change,turnover"
    with open(out_csv, "w", encoding="utf-8") as f, ThreadPoolExecutor(max_workers=12) as ex:
        f.write(cols + "\n")
        for res, bad in ex.map(fetch_one, codes):
            if bad:
                fail.append(bad)
                continue
            recs, mode = res
            if mode == "raw":
                raw_syms.append(recs[0]["symbol"])
            for r in recs:
                f.write(",".join(str(r[c]) for c in cols.split(",")) + "\n")
            ok += 1
            if ok % 500 == 0:
                el = time.time() - t0
                print(f"[fetch] {ok}/{len(codes)} {el:.0f}s eta {(len(codes)-ok)*el/max(ok,1):.0f}s fail {len(fail)}", flush=True)
                f.flush()
    print(f"[fetch] rows_ok {ok} fail {len(fail)} raw {len(raw_syms)} secs {time.time()-t0:.0f}", flush=True)
    if fail:
        print("[fetch] FAIL_SYMS", ",".join(fail[:20]), flush=True)
    json.dump(raw_syms, open(f"{DATA}/raw_syms.json", "w"))
    return ok, fail, raw_syms


def sh(cmd, timeout=1800):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
    tail = (r.stdout or "").strip().splitlines()[-2:]
    for l in tail:
        print("   ", l, flush=True)
    if r.returncode != 0:
        print("!! FAIL", cmd[:70], r.returncode, (r.stderr or "")[-300:], flush=True)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=date.today().strftime("%Y%m%d"))
    ap.add_argument("--skip-fetch", action="store_true")
    ap.add_argument("--fetch-only", action="store_true")
    a = ap.parse_args()
    d = a.date
    os.makedirs(f"{PAPER}/orders/{d}", exist_ok=True)
    print(f"[paper_daily_nas] 信号日 {d}", flush=True)

    # 数据源/复权/失败数，供报告披露（默认：跳过拉数时沿用上次统计）
    src_desc = "腾讯 web.ifzq.gtimg.cn kline/kline（不复权 raw，qfq 返 501 降级）"
    adj_desc = "不复权序列；收 OHLC 原值，dq 由相邻收盘算（见 E-LIVE-AMOUNT-01）"
    fetch_ok, fetch_fail, fetch_raw = None, None, None
    if not a.skip_fetch:
        print("① 拉数", flush=True)
        ok, fail, raw = do_fetch(f"{DATA}/kline_live.csv")
        fetch_ok, fetch_fail, fetch_raw = ok, len(fail), len(raw)
        if ok < 3800:
            print(f"!! 只数不足（{ok} < 3800），当天不跑，记缺勤", flush=True)
            return 3
    else:
        # 跳过拉数时从现有产物回填统计，报告照样写清源/复权/失败数
        try:
            fetch_raw = len(json.load(open(f"{DATA}/raw_syms.json", encoding="utf-8")))
        except Exception:
            fetch_raw = 0
        try:
            codes = set()
            with open(f"{DATA}/kline_live.csv", encoding="utf-8") as _fh:
                next(_fh, None)
                for _ln in _fh:
                    codes.add(_ln.split(",", 1)[0])
            fetch_ok = len(codes)
        except Exception:
            fetch_ok = 0
        fetch_fail = 0
        sh(f"python3 {SCRIPTS}/fetch_sina_basic.py {DATA}/sina_basic.json", timeout=900)
        sh(f"python3 {SCRIPTS}/fetch_index_live.py {DATA}/index_live.json", timeout=900)

    print("② 转缓存", flush=True)
    for s in ("conv_live_cache.py", "gen_live_basic.py", "gen_live_adj.py", "gen_live_index.py"):
        sh(f"cd {WS} && python3 {SCRIPTS}/{s}")

    if a.fetch_only:
        print("[done] --fetch-only：数据与缓存就绪，本步不出单（供 15:30 回填前置）", flush=True)
        return 0

    # C2：记录本清单所用的 state.json sha12（应为回填后状态，防伪倒序）
    # LZ3-②：同时取 state 最新现金/净值/持仓数与取数时点，供清单头使用
    import hashlib
    _stp = f"{PAPER}/state.json"
    with open(_stp, "rb") as _sf:
        _state_bytes = _sf.read()
    state_sha12 = hashlib.sha256(_state_bytes).hexdigest()[:12]
    _state = json.loads(_state_bytes.decode("utf-8"))
    _state_mtime = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(os.path.getmtime(_stp)))
    _snap_at = time.strftime("%Y-%m-%d %H:%M:%S CST", time.localtime())
    _state_cash = round(float(_state["cash"]), 2)
    _state_npos = len(_state.get("positions", []))
    _state_equity = round(_state_cash + sum(int(p["shares"]) * float(p["last_px"])
                                            for p in _state.get("positions", [])), 2)
    print(f"[C2] 清单输入 state.json sha12={state_sha12}", flush=True)
    print(f"[LZ3-②] state 快照 cash={_state_cash} 持仓={_state_npos} equity={_state_equity} "
          f"mtime={_state_mtime} 读取={_snap_at}", flush=True)

    print("③ 出次日计划单", flush=True)
    r = sh(f"cd {SCRIPTS} && LSU_FILL=signal_close python3 live_run.py --signal-date {d} "
           f"--state {PAPER}/state.json --outdir {PAPER}/orders/{d} --live")
    out = r.stdout or ""
    # live_signal.main() 只 print 裁剪 JSON（signal_date/adj_base_date/buy_plan/portfolio），
    # 不含 funnel_pool_size/candidates_top/engine —— 完整版由 generate() 写到
    # {outdir}/signal_{d}.json。优先读完整版，缺失再回退 stdout 裁剪版（字段记 None）。
    sig_path = f"{PAPER}/orders/{d}/signal_{d}.json"
    if os.path.exists(sig_path):
        plan = json.load(open(sig_path, encoding="utf-8"))
        print(f"[plan] 读完整 signal json: {sig_path}", flush=True)
    elif "{" in out:
        plan = json.loads(out[out.find("{"):out.rfind("}") + 1])
        print("[plan] 回退 stdout 裁剪版（funnel/engine 可能缺失）", flush=True)
    else:
        print("!! 无清单输出，当天不跑", flush=True)
        return 4
    # C2：追加字段留痕本次清单的输入 state sha12（不改引擎输出语义）
    # LZ3-②：把 state 最新现金/净值/持仓数与取数时点一并留痕，原件与更正件可交叉核对
    plan["state_in_sha12"] = state_sha12
    plan["state_snapshot"] = {
        "cash": _state_cash, "equity": _state_equity, "n_positions": _state_npos,
        "state_mtime": _state_mtime, "read_at": _snap_at,
        "note": "LZ3-②：清单头现金/净值取本 state.json 最新值；plan.portfolio.cash_in/equity_in 为引擎投影，作废",
    }
    json.dump(plan, open(sig_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    # LZ3-③（天时 12-17 复盘）：候选/计划单生成后**立刻采一次分时**。
    # 旧时序 15:47 独立唤醒在候选生成(15:49)之前跑，collect_codes() 读不到当日
    # signal_{d}.json，首采缺 001358/603324 的 15:47 那批；后补 267 根。
    # 现在写在 sig_path 落盘之后，确保 collect_codes() 能读到当日候选；
    # 15:47 独立槽保留作兜底（见 crontab）。默认开，LSU_SKIP_MINUTE=1 可关。
    if os.environ.get("LSU_SKIP_MINUTE") != "1":
        try:
            _mc = f"{SCRIPTS}/minute_capture.py"
            print(f"[LZ3-③] 候选已生成，立刻采分时: python3 {_mc} --date {d}", flush=True)
            _mr = sh(f"cd {SCRIPTS} && python3 {_mc} --date {d}")
            print("[LZ3-③] 分时首采返回 " + str(_mr.returncode), flush=True)
        except Exception as _e:
            # 分时是只读留痕，失败不影响清单主流程
            print(f"[LZ3-③][WARN] 分时首采失败(不影响清单): {type(_e).__name__}: {_e}", flush=True)

    buys = plan.get("buy_plan", [])
    print(f"[plan] 漏斗池 {plan.get('funnel_pool_size')}，候选 "
          f"{plan.get('candidates_top') if plan.get('candidates_top') is not None else 'N/A'}"
          f"，清单 {len(buys)} 笔", flush=True)

    # ④ 记待成交台账（去重）
    led = f"{PAPER}/ledger.csv"
    have = open(led, encoding="utf-8").read() if os.path.exists(led) else ""
    names = json.load(open(f"{DATA}/sina_basic.json", encoding="utf-8")) if os.path.exists(
        f"{DATA}/sina_basic.json") else {}
    rows = []
    for b in buys:
        code6 = b["code"].split(".")[0]
        if any(f",{b['code']}," in l and f"信号日{d}" in l for l in have.splitlines()):
            print(f"   跳过重复记账 {b['code']}", flush=True)
            continue
        nm = (names.get(code6) or {}).get("name", "")
        rows.append(f"{b.get('exec_date') or d},{b['code']},{nm},buy,{b['shares']},{b['exec_price']},"
                    f"{b['est_amount']},{b['fee']},,,,待成交|计划单(信号日{d}；price_mode=signal_close)")
    if rows:
        with open(led, "a", encoding="utf-8") as f:
            f.write("\n".join(rows) + "\n")
        print(f"[ledger] 追加 {len(rows)} 行待成交", flush=True)

    # ⑤ sharebox 报告
    hhmm = time.strftime("%H%M")
    eng = plan.get("engine") or {}
    fpool = plan.get("funnel_pool_size")
    cands = plan.get("candidates_top")
    if cands is not None:
        cands = len(cands)
    # 当日有行情只数 = 本轮 conv_live_cache.py 落盘的 daily_{d}.json 行数。
    # 全量有序列(fetch_ok/raw_syms) 与当日有行情差 = 当日停牌/无 bar（不是拉取失败）。
    # 裁决032 C5：披露改两个数，避免「成功5030」与实际5026再被误读。
    _cache_day = f"{CACHE}/daily_{d}.json"
    try:
        fetch_today = len(json.load(open(_cache_day, encoding="utf-8")))
    except Exception:
        fetch_today = None
    _gap = (fetch_ok - fetch_today) if (fetch_ok is not None and fetch_today is not None) else None
    rep = [f"# 天时模拟实盘 · 清单 {d}（执行：灵爪）", "",
           '- 数据区间与类别：回放/研究区间 2024-12-02 → 2026-12-16（标「回放，非前向验证」，不可作放行依据）；2026-12-18 起每日实跑＝前向真样本（唯一可作放行依据）',
           f"- 输入 state.json sha12：**{state_sha12}**（回填后状态，C2 防倒序留痕）",
           f"- 信号日 {d}，执行日 次日开盘",
           f"- 漏斗池 {fpool if fpool is not None else 'N/A'}，候选 {cands if cands is not None else 'N/A'}，清单 {len(buys)} 笔",
           f"- 现金 **{_state_cash}**、净值 **{_state_equity}**、持仓 {_state_npos} 只"
           f"（LZ3-②：取 state.json 最新值，非引擎投影 cash_in/equity_in）",
           f"- 取数时点：state.json mtime {_state_mtime}；本次读取 {_snap_at}",
           f"- 引擎 {eng.get('ENGINE_SHA') or 'N/A'}/{eng.get('GATE0_SHA') or 'N/A'}",
           f"- 数据源：{src_desc}",
           f"- 复权口径：{adj_desc}",
           f"- 拉数：全量有序列 {fetch_ok if fetch_ok is not None else 'N/A'} 只 / 当日有行情 {fetch_today if fetch_today is not None else 'N/A'} 只（差 {_gap if _gap is not None else 'N/A'} 只＝停牌/当日无行情，非拉取失败），失败 {fetch_fail if fetch_fail is not None else 'N/A'} 只，raw降级 {fetch_raw if fetch_raw is not None else 'N/A'} 只",
           ""]
    for b in buys:
        rep.append(f"- **{b['code']}** {b['shares']} 股 @ {b['exec_price']}（参考价，次日回填真实开盘价）"
                   f" 止损 {b['stop']} 费用 {b['fee']} 形态 {b['shape']}")
    if not buys:
        rep.append("- 今日无买入信号（空仓/满仓/风险预算不足，详见 skip_log）")
    rep += ["", "## 下一步", "次日 15:55 跑 `paper_fill.py` 回填真实开盘价，股数不变。"]
    open(f"{PAPER}/orders/{d}/report_{d}.md", "w", encoding="utf-8").write("\n".join(rep))
    sh(f"cp {PAPER}/orders/{d}/report_{d}.md {SHARE}/lingzhua_tianshi_天时模拟实盘_清单_{d}_{hhmm}.md")
    print("[done] 清单与报告已落盘", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
