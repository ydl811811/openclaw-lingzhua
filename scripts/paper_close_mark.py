#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paper_close_mark.py —— 轨A 独立收盘价归集器（天时 2026-12-22 批准，裁决第116号定口径：受控写）

设计目的：收盘归集不依赖 15:10 全市场拉数、kline_live.csv、141 库或闸。
**受控写**（禁称「只读」）：读 paper/state.json 持仓，单次腾讯快照请求取真实收盘价，
按字段白名单写回 state.json 与 daily.md：
  - state.json 白名单：last_px（仅命中持仓逐只）、nav、updated（+ nav_partial 如需）；
    绝不写 cash / shares / cost / stop / entry_date / rail / paper 等任何其他字段。
  - daily.md：仅追加当日收盘节（不覆写历史节）。
  - ledger.csv：零写入。

硬要求（天时 msg_2dea32a704ab + 裁决第116号 §一.4）：
  1) 幂等：当日已归集 → exit 0，不重复写、不重复追加 daily.md 节；
  2) 部分缺不冒充：某只取不到 → 保留旧 last_px + WARN 明细 + nav_partial=true；
  3) 写前备份 logs/backup/state_<date>_<HHMMSS>.json，保留最近 5 份，多的删最旧；
  4) fail-closed：全部取不到 → 不写任何状态，打 CLOSE_MARK_FAIL，exit 2；
  5) 只动上述字段，绝不写台账。

用法：
  python3 scripts/paper_close_mark.py                # 今日
  python3 scripts/paper_close_mark.py --date 20261223
  python3 scripts/paper_close_mark.py --dry          # 只算不写
"""
import argparse
import glob
import json
import os
import shutil
import sys
import time
import urllib.request
import datetime as _datetime
from datetime import datetime as dt, timedelta as td

WS = "/vol2/YDL/.openclaw/workspace"
LIVE = f"{WS}/a_stock_plan/live"
CACHE = f"{WS}/cache_live"
PAPER = f"{LIVE}/paper"
DEFAULT_STATE = f"{PAPER}/state.json"
DEFAULT_DAILY = f"{PAPER}/daily.md"
DEFAULT_COND_STATE = f"{LIVE}/paper_cond/state.json"
BACKUP_DIR = f"{WS}/logs/backup"
URL_TPL = "https://qt.gtimg.cn/q={q}"
TZ = _datetime.timezone(td(hours=8))


def to_qq(ts_code):
    """000635.SZ -> sz000635"""
    num, _, mkt = str(ts_code).partition(".")
    return (mkt.lower() + num) if mkt else num


def fetch_quotes(codes, url_tpl=URL_TPL, timeout=8):
    """单次 HTTP 请求取快照；返回 {6位数字码: 收盘价(float)}。失败返回 {}。"""
    q = ",".join(to_qq(c) for c in codes)
    url = url_tpl.format(q=q)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        txt = r.read().decode("gbk", errors="replace")
    out = {}
    for line in txt.strip().split("\n"):
        if "=" not in line:
            continue
        key, rest = line.split("=", 1)
        if '"' not in rest:
            continue
        fields = rest.strip().strip('"').split("~")
        if len(fields) < 35:
            continue
        num = key.replace("v_", "")[2:].upper()   # v_sz000635 -> 000635
        try:
            px = float(fields[3])
        except (ValueError, IndexError):
            continue
        if px > 0:
            out[num] = px
    return out


def already_marked(state, daily_path, date):
    """已归集判据：updated==当日、nav 为数、非 partial，且 daily.md 有当日收盘节。"""
    if str(state.get("updated", "")) != date:
        return False
    if not isinstance(state.get("nav"), (int, float)):
        return False
    if state.get("nav_partial"):
        return False
    try:
        txt = open(daily_path, encoding="utf-8").read()
    except OSError:
        txt = ""
    return (f"## {date} 收盘" in txt)


def cond_already_marked(cst, date):
    """轨C 已盯市判据：as_of==当日、nav==equity、cash+mv==equity、非 partial。"""
    if str(cst.get("as_of", "")) != date or cst.get("nav_partial"):
        return False
    nav, eq = cst.get("nav"), cst.get("equity")
    if not isinstance(nav, (int, float)) or not isinstance(eq, (int, float)):
        return False
    if abs(float(nav) - float(eq)) > 0.01:
        return False
    cash = float(cst.get("cash", 0))
    mv = sum(int(p["shares"]) * float(p["last_px"]) for p in cst.get("positions", []))
    return abs(round(cash + mv, 2) - float(eq)) <= 0.01


def backup_state(state_path, date, keep=5, prefix="state"):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = dt.now(TZ).strftime("%H%M%S")
    dst = os.path.join(BACKUP_DIR, f"{prefix}_{date}_{stamp}.json")
    shutil.copy2(state_path, dst)
    # 保留最近 5 份（按文件名时间序，多的删最旧；天时明确授权）
    olds = sorted(glob.glob(os.path.join(BACKUP_DIR, f"{prefix}_{date}_*.json")))
    for old in olds[:-keep]:
        os.remove(old)
    return dst, min(len(olds), keep)


def append_daily(daily_path, date, nav, cash, mv, pos_n, partial, quotes, prev_nav):
    txt = open(daily_path, encoding="utf-8").read() if os.path.exists(daily_path) else ""
    if f"## {date} 收盘" in txt:
        return False
    pos_pct = (mv / nav * 100) if nav else 0.0
    day_pct = ((nav / prev_nav - 1) * 100) if prev_nav else 0.0
    flag = "（含 partial 告警，见 nav_partial=true）" if partial else ""
    lines = [
        "",
        f"## {date} 收盘（paper_close_mark 独立归集）",
        "",
        f"① **信号日与判定**：独立收盘快照归集（腾讯 qt.gtimg.cn 单次请求，不依赖全市场拉数/141库/闸）{flag}。",
        f"② **动作与成交**：0 新增成交流水；受控写 state.json 白名单字段（last_px/nav/updated[+nav_partial]）与本节。",
        f"③ **收盘净值与现金**：nav **{nav:.2f}** 元（cash {cash:.2f} + 持仓市值 {mv:.2f}）；"
        f"较前值 {prev_nav:.2f} 当日 {day_pct:+.2f}%",
        f"④ **仓位%**：{pos_pct:.4f}%（持仓 {pos_n} 只）",
        f"⑤ **异常**：{'部分代码取价失败，已保留旧 last_px 且 nav_partial=true' if partial else '无'}。",
        "",
    ]
    with open(daily_path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return True


def append_nav_series(series_path, date, nav, note):
    """幂等维护 live/<rail>/nav_series.csv（date,nav,note）；同日已存在则更新不追加。"""
    import csv
    rows = []
    if os.path.isfile(series_path):
        with open(series_path, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    hit = False
    for r in rows:
        if r.get("date") == date:
            r["nav"], r["note"] = f"{nav:.2f}", note
            hit = True
    if not hit:
        rows.append({"date": date, "nav": f"{nav:.2f}", "note": note})
    rows.sort(key=lambda r: r["date"])
    with open(series_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "nav", "note"])
        w.writeheader()
        w.writerows(rows)


def append_calendar_trade_day(date):
    """幂等追加当日交易日到 live/data/calendar/trade_days.json（由收盘归集驱动）；
    依据本地生产行情 cache_live/daily_<date>.json 是否存在，不联网、不猜工作日。"""
    if not os.path.isfile(f"{CACHE}/daily_{date}.json"):
        return False
    cal_fp = f"{LIVE}/data/calendar/trade_days.json"
    os.makedirs(os.path.dirname(cal_fp), exist_ok=True)
    try:
        cal = sorted({str(x) for x in json.load(open(cal_fp, encoding="utf-8"))})
    except Exception:
        cal = []
    if date in cal:
        return False
    cal.append(date)
    cal.sort()
    with open(cal_fp, "w", encoding="utf-8") as f:
        json.dump(cal, f, ensure_ascii=False)
    return True


SSE_2027_NOTICE = "https://finance.sina.com.cn/wm/2026-12-23/doc-inkfcieu1584798.shtml"


def _sse_notice_trade_days(year, url):
    """从上交所节假日休市公告原文解析休市区间，取周一~周五减休市日（官方口径，不猜工作日）。"""
    import re
    txt = urllib.request.urlopen(
        urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=10
    ).read().decode("utf-8", "replace")
    body = re.sub(r"<[^>]+>", "", txt)
    seg = body[body.find("一、休市安排"):body.find("二、有关清算")]
    holidays = set()
    for m in re.finditer(r"(\d{1,2})月(\d{1,2})日[（(][^）)]*[）)]至(\d{1,2})月(\d{1,2})日[（(][^）)]*[）)]休市", seg):
        d0 = _datetime.date(year, int(m.group(1)), int(m.group(2)))
        d1 = _datetime.date(year, int(m.group(3)), int(m.group(4)))
        while d0 <= d1:
            holidays.add(d0.strftime("%Y%m%d"))
            d0 += td(days=1)
    for m in re.finditer(r"(\d{1,2})月(\d{1,2})日[（(][^）)]*[）)]休市", seg):
        holidays.add(_datetime.date(year, int(m.group(1)), int(m.group(2))).strftime("%Y%m%d"))
    out = set()
    d = _datetime.date(year, 1, 1)
    while d.year == year:
        if d.weekday() < 5 and d.strftime("%Y%m%d") not in holidays:
            out.add(d.strftime("%Y%m%d"))
        d += td(days=1)
    return out


def _authoritative_trade_days():
    """权威交易日历合并：AkShare 新浪 A 股日历 + 上交所休市公告(2027) + apihups 官方节假日。"""
    out = set()
    try:
        import akshare as ak
        out |= {str(x).replace("-", "") for x in ak.tool_trade_date_hist_sina().iloc[:, 0]}
    except Exception as e:
        print(f"[calendar][WARN] AkShare 日历取数失败：{e}", flush=True)
    try:
        out |= _sse_notice_trade_days(2027, SSE_2027_NOTICE)
    except Exception as e:
        print(f"[calendar][WARN] 上交所 2027 公告取数失败：{e}", flush=True)
    cur_y = dt.now(TZ).year
    for y in (cur_y, cur_y + 1):
        try:
            u = f"https://api.apihubs.cn/holiday/get?field=date,workday&year={y}&size=1000"
            d = json.loads(urllib.request.urlopen(
                urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=6
            ).read().decode("utf-8"))
            if d.get("code") != 0:
                continue
            for x in d.get("data", {}).get("list", []):
                ds = str(x["date"])
                if (x.get("workday") == 1 and len(ds) == 8 and ds.isdigit()
                        and _datetime.date(int(ds[:4]), int(ds[4:6]), int(ds[6:8])).weekday() < 5):
                    out.add(ds)
        except Exception:
            pass
    return out


def renew_calendar_buffer(trigger=5, min_future=10, today=None):
    """未来缓冲 <trigger 个交易日时按权威源续期至 >=min_future；幂等；失败只打 WARN 不阻断归集。"""
    cal_fp = f"{LIVE}/data/calendar/trade_days.json"
    today = today or dt.now(TZ).strftime("%Y%m%d")
    try:
        cal = sorted({str(x) for x in json.load(open(cal_fp, encoding="utf-8"))})
    except Exception:
        cal = []
    future = sum(1 for x in cal if x > today)
    if future >= trigger:
        return False, future
    ext = _authoritative_trade_days()
    last = cal[-1] if cal else today
    add = sorted(x for x in ext if x > last)
    new_future = future + len(add)
    if new_future < min_future:
        print(f"[calendar][WARN] 未来缓冲不足（{future}→{new_future}<{min_future}），"
              f"权威源未补齐；不猜工作日、不阻断归集，fill 侧 fail-closed", flush=True)
        return False, future
    os.makedirs(os.path.dirname(cal_fp), exist_ok=True)
    json.dump(sorted(set(cal) | set(add)), open(cal_fp, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"[calendar] 续期 +{len(add)} 日，未来缓冲 {future}→{new_future}，末日 {max(last, add[-1])}",
          flush=True)
    return True, new_future


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=dt.now(TZ).strftime("%Y%m%d"))
    ap.add_argument("--state", default=DEFAULT_STATE)
    ap.add_argument("--daily", default=DEFAULT_DAILY)
    ap.add_argument("--cond-state", default=DEFAULT_COND_STATE, help="轨C paper_cond/state.json")
    ap.add_argument("--url", default=URL_TPL, help="快照 URL 模板，含 {q}")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--timeout", type=float, default=8.0)
    a = ap.parse_args()
    date = a.date

    state = json.load(open(a.state, encoding="utf-8"))
    pos = state.get("positions") or []
    if not pos:
        print("CLOSE_MARK_FAIL 持仓为空，无需归集", flush=True)
        return 2
    cst = json.load(open(a.cond_state, encoding="utf-8")) if os.path.isfile(a.cond_state) else None
    cpos = (cst.get("positions") or []) if cst else []

    paper_done = already_marked(state, a.daily, date)
    cond_done = cond_already_marked(cst, date) if cst else True
    if not a.dry and paper_done and cond_done:
        print(f"[close-mark] {date} 当日轨A/轨C均已归集（A nav={state.get('nav')}"
              + (f"，C nav={cst.get('nav')}" if cst else "") + "），幂等 exit 0", flush=True)
        return 0

    # 单次 HTTP 请求覆盖轨A + 轨C 全部持仓代码
    all_codes = [p["code"] for p in pos] + [p["code"] for p in cpos]
    try:
        quotes = fetch_quotes(all_codes, a.url, a.timeout)
    except Exception as e:
        print(f"CLOSE_MARK_FAIL 快照请求失败：{e}；不写任何状态", flush=True)
        return 2

    if not paper_done:
        num2ts = {str(p["code"]).split(".")[0]: p["code"] for p in pos}
        hit = {num2ts[n]: px for n, px in quotes.items() if n in num2ts}
        missing = [p["code"] for p in pos if p["code"] not in hit]
        if not hit:
            print(f"CLOSE_MARK_FAIL 全部持仓取价失败（{len(pos)} 只），不写任何状态", flush=True)
            return 2
        partial = bool(missing)
        if partial:
            for c in missing:
                print(f"[close-mark][WARN] {c} 快照缺失，保留旧 last_px；nav_partial=true", flush=True)
        new_px = {p["code"]: hit.get(p["code"], p.get("last_px")) for p in pos}
        cash = float(state.get("cash", 0))
        prev_nav = state.get("nav")
        if not isinstance(prev_nav, (int, float)):
            prev_nav = round(cash + sum(int(p["shares"]) * float(p["last_px"]) for p in pos), 2)
        mv = sum(int(p["shares"]) * float(new_px[p["code"]]) for p in pos)
        nav = round(cash + mv, 2)
        print(f"[close-mark] date={date} quotes={len(hit)}/{len(pos)} "
              f"nav={nav} cash={round(cash,2)} mv={round(mv,2)} partial={str(partial).lower()}", flush=True)
        for c, px in new_px.items():
            print(f"  {c} {px} {'(旧价保留)' if c in missing else ''}", flush=True)
        if not a.dry:
            bak, n_bak = backup_state(a.state, date)
            print(f"[close-mark] 备份 {bak}（保留最近 5 份，现 {n_bak} 份）", flush=True)
            # 受控写白名单：state.json 只许 last_px / nav / updated（+ nav_partial 如需）
            for p in pos:
                if p["code"] in hit:
                    p["last_px"] = hit[p["code"]]
            state["nav"] = nav
            state["updated"] = date
            if partial:
                state["nav_partial"] = True
            else:
                state.pop("nav_partial", None)
            tmp = a.state + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=1)
            os.replace(tmp, a.state)
            if append_daily(a.daily, date, nav, cash, mv, len(pos), partial, hit, prev_nav):
                print(f"[close-mark] daily.md 已追加 ## {date} 收盘", flush=True)
            append_nav_series(os.path.join(os.path.dirname(a.state), "nav_series.csv"),
                              date, nav, "收盘归集" if not partial else "收盘归集(partial)")
            if a.state == DEFAULT_STATE:
                append_calendar_trade_day(date)
                try:
                    renew_calendar_buffer(trigger=5, min_future=10)
                except Exception as e:
                    print(f"[calendar][WARN] 续期异常（不阻断归集）：{e}", flush=True)
            print("[close-mark] 受控写完成（白名单：state last_px/nav/updated[+nav_partial]，daily.md 追加当日节；ledger 零写入）", flush=True)
    else:
        print(f"[close-mark] {date} 轨A当日已归集，跳过（nav={state.get('nav')}）", flush=True)

    # ---- 轨C paper_cond 每日收盘盯市（天时 msg_b158ba9e15e7）----
    # 白名单仅 last_px / nav / equity（两者必须相等）/ as_of（+ nav_partial 如需）；
    # 绝不写 paper_cond/ledger.csv，绝不碰 cash/shares/cost/stop/pnl_total。
    if cst and not cond_done and cpos:
        num2ts_c = {str(p["code"]).split(".")[0]: p["code"] for p in cpos}
        hit_c = {num2ts_c[n]: px for n, px in quotes.items() if n in num2ts_c}
        missing_c = [p["code"] for p in cpos if p["code"] not in hit_c]
        if not hit_c:
            print(f"CLOSE_MARK_FAIL [cond] 全部持仓取价失败（{len(cpos)} 只），不写轨C状态", flush=True)
            return 2
        cpartial = bool(missing_c)
        if cpartial:
            for c in missing_c:
                print(f"[close-mark][cond][WARN] {c} 快照缺失，保留旧 last_px；nav_partial=true", flush=True)
        new_px_c = {p["code"]: hit_c.get(p["code"], p.get("last_px")) for p in cpos}
        ccash = float(cst.get("cash", 0))
        cmv = sum(int(p["shares"]) * float(new_px_c[p["code"]]) for p in cpos)
        cnav = round(ccash + cmv, 2)
        print(f"[close-mark][cond] date={date} nav={cnav} cash={round(ccash,2)} "
              f"mv={round(cmv,2)} quotes={len(hit_c)}/{len(cpos)} partial={str(cpartial).lower()}", flush=True)
        if a.dry:
            print("[close-mark][cond] --dry：未写任何文件", flush=True)
            return 0
        bak_c, n_bak_c = backup_state(a.cond_state, date, prefix="cond_state")
        print(f"[close-mark][cond] 备份 {bak_c}（保留最近 5 份，现 {n_bak_c} 份）", flush=True)
        for p in cpos:
            if p["code"] in hit_c:
                p["last_px"] = hit_c[p["code"]]
        cst["nav"] = cnav
        cst["equity"] = cnav
        cst["as_of"] = date
        if cpartial:
            cst["nav_partial"] = True
        else:
            cst.pop("nav_partial", None)
        tmp_c = a.cond_state + ".tmp"
        with open(tmp_c, "w", encoding="utf-8") as f:
            json.dump(cst, f, ensure_ascii=False, indent=1)
        os.replace(tmp_c, a.cond_state)
        append_nav_series(os.path.join(os.path.dirname(a.cond_state), "nav_series.csv"),
                          date, cnav, "收盘归集" if not cpartial else "收盘归集(partial)")
        print("[close-mark][cond] 受控写完成（白名单：last_px/nav/equity/as_of[+nav_partial]；paper_cond/ledger.csv 零写入）", flush=True)
    elif cst:
        print(f"[close-mark][cond] {date} 轨C当日已盯市，跳过（nav=equity={cst.get('nav')} as_of={cst.get('as_of')}）", flush=True)
    if a.dry:
        print("[close-mark] --dry：未写任何文件", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
