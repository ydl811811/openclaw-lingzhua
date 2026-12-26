#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mil_track.py — 军工五方向每日跟踪（只读，不写任何台账/状态）

用法：python3 scripts/mil_track.py [--date YYYYMMDD]
输出：logs/mil_track_<date>.md（每日一份）+ stdout 一行摘要
数据源：腾讯行情（qt.gtimg.cn / web.ifzq.gtimg.cn），ETF 与成分股同源
口径：
  - ETF：现价、当日涨跌%、20日均成交额、距2026年内高点、年内涨幅（老ETF）或上市至今（新ETF）
  - 板块：成分股当日涨跌中位数、上涨家数、最强/最弱各一只
  - 不构成买卖建议；只用于观察方向强弱
"""
import json, os, sys, urllib.request, statistics as st, time
from datetime import date

WS = "/vol2/YDL/.openclaw/workspace"
MEM = f"{WS}/a_stock_plan/data/mil_members.json"
OUTDIR = f"{WS}/logs"

def get(url, enc="utf-8", tries=3, timeout=15):
    for i in range(tries):
        try:
            return urllib.request.urlopen(url, timeout=timeout).read().decode(enc, "ignore")
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1.5)

def quotes(codes):
    """腾讯批量快照 → {code: dict}；codes 形如 sh600150"""
    out = {}
    for i in range(0, len(codes), 60):
        ch = codes[i:i + 60]
        txt = get("http://qt.gtimg.cn/q=" + ",".join(ch), enc="gbk")
        for line in txt.split(";"):
            line = line.strip()
            if not line or "=" not in line:
                continue
            key = line.split("=")[0].replace("v_", "").strip()
            f = line.split('"')[1].split("~") if '"' in line else []
            if len(f) < 45:
                continue
            try:
                out[key] = {"name": f[1], "px": float(f[3]), "pct": float(f[32]),
                            "amt_wan": float(f[37]) if f[37] else 0.0}
            except Exception:
                continue
    return out

def kline(code, start="2025-12-01"):
    url = (f"http://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
           f"?param={code},day,{start},2099-12-31,400,qfq")
    d = json.loads(get(url))
    k = d["data"][code]
    return k.get("qfqday") or k.get("day") or []

def etf_stats(code):
    k = kline(code)
    if not k:
        return None
    cl = {x[0]: float(x[2]) for x in k}
    amts = [float(x[5]) * 100 * float(x[2]) / 1e4 for x in k]   # 成交量(手)→份→额(万)
    last = k[-1][0]
    hi2026 = max(float(x[3]) for x in k if x[0] >= "2026-01-01")
    base = None
    for d in sorted(cl):
        if d <= "2025-12-31":
            base = cl[d]
    ytd = (cl[last] / base - 1) * 100 if base else None
    since = (cl[last] / cl[k[0][0]] - 1) * 100
    ma20 = st.mean([float(x[2]) for x in k[-20:]])
    ma20_5 = st.mean([float(x[2]) for x in k[-25:-5]])
    slope = (ma20 / ma20_5 - 1) * 100
    volratio = (float(k[-1][5]) * 100 * cl[last]) / st.mean(
        [float(x[5]) * 100 * float(x[2]) for x in k[-21:-1]])
    c1 = cl[last] / hi2026 - 1 <= -0.25          # ① 回撤≥25%
    c2 = cl[last] >= ma20 and slope > 0           # ② 站上MA20 且 MA20 上翘
    c3 = volratio >= 1.3                          # ③ 量能≥1.3倍20日均
    return {"first": k[0][0], "bars": len(k), "last": last, "px": cl[last],
            "ytd": ytd, "since": since, "from_high": (cl[last] / hi2026 - 1) * 100,
            "adv20": st.mean(amts[-20:]) if len(amts) >= 20 else st.mean(amts),
            "adv60": st.mean(amts[-60:]) if len(amts) >= 60 else st.mean(amts),
            "ma20": ma20, "vs_ma20": (cl[last] / ma20 - 1) * 100, "slope": slope,
            "volratio": volratio, "c1": c1, "c2": c2, "c3": c3, "ready": c1 and c2 and c3}

def main():
    day = date.today().strftime("%Y%m%d")
    for i, a in enumerate(sys.argv):
        if a == "--date" and i + 1 < len(sys.argv):
            day = sys.argv[i + 1]
    cfg = json.load(open(MEM, encoding="utf-8"))
    secs = cfg["sectors"]
    etf_codes = [s["etf"].replace(".SH", ".SH").replace(".SZ", ".SZ") for s in secs]
    etf_q = {}
    for s in secs:
        c = s["etf"]
        etf_q[s["sector"]] = ("sh" if c.endswith(".SH") else "sz") + c.split(".")[0]
    all_q = quotes(list(etf_q.values()))
    lines = [f"# 军工五方向跟踪 {day}", "",
             "> 只读观察，不构成买卖建议。ETF 与成分股同源（腾讯）。", "",
             "## 一、方向 ETF", "",
             "| 方向 | ETF | 现价 | 当日 | 距年内高 | 距MA20 | MA20斜率5d | 量比20d | ①回撤 | ②MA20 | ③量能 | 到位 | 20日均额 |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in secs:
        nm, ecode = s["sector"], etf_q[s["sector"]]
        q = all_q.get(ecode, {})
        stt = etf_stats(ecode)
        if not q or not stt:
            lines.append(f"| {nm} | {s['etf']} | 无数据 | | | | | | |")
            continue
        ytd = ("%+.1f%%" % stt["ytd"]) if stt["ytd"] is not None else ("上市至今 %+.1f%%" % stt["since"])
        tick = lambda b: "✓" if b else "✗"
        lines.append("| %s | %s | %.3f | %+.2f%% | %.1f%% | %+.1f%% | %+.2f%% | %.2fx | %s | %s | %s | **%s** | %.0f万 |" % (
            nm, s["etf"], q["px"], q["pct"], stt["from_high"], stt["vs_ma20"], stt["slope"],
            stt["volratio"], tick(stt["c1"]), tick(stt["c2"]), tick(stt["c3"]),
            "到位" if stt["ready"] else "未到位", stt["adv20"]))
    # 板块成分
    lines += ["", "## 二、板块成分（当日）", "",
              "| 方向 | 中位涨跌 | 上涨/下跌 | 最强 | 最弱 |", "|---|---|---|---|---|"]
    for s in secs:
        q = quotes(s["members"])
        pcts = [(v["pct"], v["name"]) for v in q.values() if v.get("pct") is not None]
        if not pcts:
            lines.append(f"| {s['sector']} | 无数据 | | | |")
            continue
        vals = [p for p, _ in pcts]
        up = sum(1 for p in vals if p > 0)
        down = sum(1 for p in vals if p < 0)
        best = max(pcts); worst = min(pcts)
        lines.append("| %s | %+.2f%% | %d/%d | %s %+.1f%% | %s %+.1f%% |" % (
            s["sector"], st.median(vals), up, down, best[1], best[0], worst[1], worst[0]))
    lines += ["", f"生成时间 {time.strftime('%Y-%m-%d %H:%M:%S')}　数据源 腾讯　脚本 scripts/mil_track.py", ""]
    os.makedirs(OUTDIR, exist_ok=True)
    fp = f"{OUTDIR}/mil_track_{day}.md"
    open(fp, "w", encoding="utf-8").write("\n".join(lines))
    etf_pcts = [all_q[etf_q[s["sector"]]]["pct"] for s in secs if etf_q[s["sector"]] in all_q]
    print("[mil_track] %s 五方向ETF当日涨跌 中位 %+.2f%% 写 %s" % (
        day, st.median(etf_pcts) if etf_pcts else float("nan"), fp))

if __name__ == "__main__":
    main()
