#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分时留痕采集（天时 T-LIVE-PAPER v3.1 / 裁决-20261217-038 C3）

用途：每日 15:35–15:45 拉当日腾讯分时分钟 bar，抽 5 分钟采样网格(47点)写权威
      留痕 CSV；判定分钟 bar 截断后落 JSON 审计副本。
硬性约束：
  - 只读隔离：不进成交路径、不动 paper_fill.py、不改任何口径、不写主线账本。
  - 裁决038 C3：只落 bar 到 cache_live/minute/*.json，47点采样 CSV(paper_cond/minute/)
    须 --write-cond 显式开启；默认关闭。
  - 裁决-20261217-045（覆盖 036「原始全量不清洗」）：JSON 的 bars 只留 0930≤HHMM≤1459
    （241根）；1500 收盘集合竞价那根单列 close_bar、不入判定；1501+ 一律不写盘。
    落盘带 audit 三数（bar数/首末/剔除数）；判定 bar 数不在 [235,245] 即拒写。
    12-17 四份旧文件不追改，由回放器过滤。
  - 当日校验：接口 date 必须等于目标日，否则拒写（防滚动5日接口污染）。
  - 采样网格写死 47 点（裁决-037）：上午 09:35..11:30(24) + 下午 13:05..14:55(23)。
  - 09:30-09:34 / 13:00 / 15:00后盘后固定价 bar 一律不采。

用法:
  python3 scripts/minute_capture.py                 # 目标日=今天
  python3 scripts/minute_capture.py --date 20261217  # 指定日
  python3 scripts/minute_capture.py --dry            # 只拉不写
  python3 scripts/minute_capture.py --write-cond     # 连采样CSV一起写(上线后才用；今日禁)
"""
import argparse, datetime, json, os, sys, urllib.request

WS = "/vol2/YDL/.openclaw/workspace"
CACHE_MIN = f"{WS}/cache_live/minute"          # 原始 bar 审计副本(JSON)
COND_MIN  = f"{WS}/a_stock_plan/live/paper_cond/minute"  # 权威留痕(CSV)
URL = "https://web.ifzq.gtimg.cn/appstock/app/day/query?code={code}"
UA = {"User-Agent": "Mozilla/5.0"}

# 47 点采样网格（裁决-037 坐实；端点为唯一口径）
def grid_47():
    pts = []
    for h, m0, m1 in [(9, 35, 59), (10, 0, 59), (11, 0, 30)]:
        for m in range(m0, m1 + 1):
            if h == 9 and m < 35: continue
            if h == 11 and m > 30: continue
            if m % 5 == 0: pts.append(f"{h:02d}{m:02d}00")
    for m in range(0, 60):
        if m % 5 == 0 and m >= 5: pts.append(f"13{m:02d}00")  # 13:05..13:55
    for m in range(0, 56):
        if m % 5 == 0: pts.append(f"14{m:02d}00")             # 14:00..14:55
    return pts
GRID = grid_47()
assert len(GRID) == 47, f"采样网格必须47点，实际{len(GRID)}"

# 采集标的：当前持仓 + 当日/次日计划单（去重）
def collect_codes(target):
    codes = set()
    stp = f"{WS}/a_stock_plan/live/paper/state.json"
    if os.path.exists(stp):
        for p in json.load(open(stp, encoding="utf-8")).get("positions", []):
            codes.add(p["code"])
    odir = f"{WS}/a_stock_plan/live/paper/orders"
    if os.path.isdir(odir):
        for d in os.listdir(odir):
            fp = f"{odir}/{d}/signal_{d}.json"
            if not os.path.exists(fp): continue
            o = json.load(open(fp, encoding="utf-8"))
            for b in o.get("buy_plan", []): codes.add(b["code"])
            for c in o.get("candidates_top", []): codes.add(c["code"])
    return sorted(codes)

def prefixed(code):
    return ("sh" if code[:1] in "5679" else "sz") + code.split(".")[0]

def split_bars(bars):
    """裁决-045：腾讯返回 267 根含 1506–1530 静态填充假 bar。
    返回 (判定bar 0930–1459, 1500单列, 1501+丢弃)。"""
    kept, close_bar, dropped = [], [], []
    for b in bars:
        t = b.split()[0][:4] if b.split() else ""
        if "0930" <= t <= "1459":
            kept.append(b)
        elif t == "1500":
            close_bar.append(b)
        else:
            dropped.append(b)
    return kept, close_bar, dropped

def fetch(code):
    pc = prefixed(code)
    raw = urllib.request.urlopen(urllib.request.Request(URL.format(code=pc), headers=UA), timeout=20).read().decode("utf-8", "ignore")
    j = json.loads(raw[raw.index("{"):])
    days = j.get("data", {}).get(pc, {}).get("data", [])
    return days

def run(target, dry, write_cond=False):
    codes = collect_codes(target)
    print(f"[minute] 目标日 {target} 标的 {len(codes)} 只: {codes}", flush=True)
    ok = 0
    for code in codes:
        try:
            days = fetch(code)
        except Exception as e:
            print(f"[minute] {code} 拉取失败: {e}", flush=True); continue
        day = next((d for d in days if str(d.get("date", "")).replace("-", "") == target), None)
        if day is None:
            got = [str(d.get("date")) for d in days]
            print(f"[minute] {code} 无当日({target})数据, 接口返回={got} → 拒写(防污染)", flush=True)
            continue
        bars = day.get("data", [])
        kept, close_bar, dropped = split_bars(bars)
        first = kept[0].split()[0][:4] if kept else "-"
        last = kept[-1].split()[0][:4] if kept else "-"
        audit = {"bar_count": len(kept), "first": first, "last": last,
                 "removed": len(close_bar) + len(dropped),
                 "removed_1501plus": len(dropped), "close_bar_1500": len(close_bar)}
        if not (235 <= len(kept) <= 245):
            print(f"!! {code} 判定bar数 {len(kept)} 越界[235,245]（首末 {first}-{last}），拒写（裁决-045）", flush=True)
            continue
        if dry:
            print(f"[minute][dry] {code} {target} raw={len(bars)} 判定={len(kept)}({first}-{last}) "
                  f"剔除={audit['removed']} 1500单列={len(close_bar)} 采样网格={len(GRID)}", flush=True)
            ok += 1; continue
        cd1 = f"{CACHE_MIN}/{target}"; os.makedirs(cd1, exist_ok=True)
        # 判定 bar 审计副本(JSON)：0930–1459 截断、1500 单列、1501+ 不写盘（裁决-045）
        json.dump({"code": code, "date": target, "prec": day.get("prec"),
                   "bars": kept, "close_bar": close_bar, "audit": audit,
                   "ruling": "20261217-045", "source": URL.format(code=prefixed(code))},
                  open(f"{cd1}/{code.split('.')[0]}.json", "w", encoding="utf-8"),
                  ensure_ascii=False)
        note = (f"JSON→{cd1}/{code.split('.')[0]}.json "
                f"(判定{len(kept)} 首末{first}-{last} 剔除{audit['removed']} 1500单列{len(close_bar)})")
        # 47 点采样 CSV(权威留痕) —— 默认不写；仅 --write-cond 且上线后启用
        if write_cond:
            cd2 = f"{COND_MIN}/{target}";  os.makedirs(cd2, exist_ok=True)
            bmap = {}
            for b in kept:          # 裁决-045：只从判定 bar 抽网格，1500/1501+ 绝不入 CSV
                parts = b.split()
                if len(parts) >= 3: bmap[parts[0][:4] + "00"] = parts
            lines = ["sample_time,price,volume,source"]
            sampled = 0
            for t in GRID:
                p = bmap.get(t)
                if p is None:
                    lines.append(f"{t},NO_DATA,NO_DATA,{URL.format(code=prefixed(code))}")
                else:
                    lines.append(f"{t},{p[1]},{p[2]},{URL.format(code=prefixed(code))}"); sampled += 1
            open(f"{cd2}/{code.split('.')[0]}.csv", "w", encoding="utf-8").write("\n".join(lines) + "\n")
            note += f" + CSV(采样{sampled}/47)→{cd2}/{code.split('.')[0]}.csv"
        print(f"[minute] {code} 落盘 raw={len(bars)}→判定{len(kept)}({first}-{last}) 剔除{audit['removed']} {note}", flush=True)
        ok += 1
    print(f"[minute] DONE 成功 {ok}/{len(codes)}", flush=True)
    return 0 if ok == len(codes) and codes else 3

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--write-cond", action="store_true", help="写paper_cond采样CSV(上线后；今日038 C3禁用)")
    a = ap.parse_args()
    tgt = a.date or datetime.date.today().strftime("%Y%m%d")
    sys.exit(run(tgt, a.dry, a.write_cond))
