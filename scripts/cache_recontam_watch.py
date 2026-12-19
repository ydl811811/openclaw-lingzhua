#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E-CACHE-RECONTAM-01 收口（裁决-044 后：只统计只报告）：防回流巡检（逐文件定位 + 统计 + 报告）。

裁决-20261217-044（老大放行）：holdout 即日起解封，2024-12-02 起数据可用于研究/回测/回放/权重。
本脚本停掉"防回流剥离"逻辑：只统计、只报告、不搬动、不删除；cache_live 一个文件都不许再动。
原"检测→备份→剥离→告警"的剥离分支已整体停用（strip_file/backup_to_vault/new_batch_dir 保留仅作历史，
运行时不再调用），--dry-run 与实跑现在等价（都不改任何文件、不写 vault、不落剥离文书）。

背景（裁决-20261216-026 附条件 1）：
  a_stock_plan/backtest/ 下 8 份冻结副本共用 CACHE_DIR=cache_temp/tushare_replay，
  其写入路径无守卫；冷 miss 时仍可把 >=20241202 行写回被剥目录。
  不得改冻结副本（保指纹/证据），改在缓存目录侧加防线。

本脚本把原"每2h只报 max(trade_date)"的巡检升级为：
  1) 逐文件全量扫描（默认覆盖 tushare_replay 下全部 *.json，当前 15,176 个）；
  2) 对每个 >=cutoff 行定位到具体文件名 + 行数 + 最大日期；
  3) 发现污染 → 先备份原件到 vault 新批次（dir700/file600，硬链接优先），
     再对原文件逐行剥离 >=cutoff 行（只留 <cutoff），复核 max<cutoff；
  4) 落 sharebox 告警件（含逐文件清单 + 三个数）；
  5) 任何情况下都报三个数：取数文件数 / 命中缓存数 / 空缓存命中数。

红线：不动 kline.parquet、不动引擎、不重跑回测、不改冻结副本、
      不删除 vault 旧批次、不用 >=cutoff 行做任何策略选择。
      只做"检测→备份→剥离→告警"的缓存目录侧防守。

白名单（2026-12-16 天时指示，永不剥离）：
      cache_live/  与  a_stock_plan/live/live_data/ 是【前向纸面实时数据】，
      只用于出 T+1 计划单，不进回测、不调参、不算 holdout 动用。
      这些目录里的 trade_date 天然落在 cutoff(20241202) 之后，属预期数据，
      不是污染。任何情况下（含误传路径 / CACHE 被改指向它们）都不得扫描
      判污、不得备份、不得剥离。is_exempt() 统一拦截。

用法：
  python3 scripts/cache_recontam_watch.py            # 只统计+只报告（不改任何文件）
  python3 scripts/cache_recontam_watch.py --dry-run   # 同上（保留开关，语义等同）
"""
import argparse, datetime, glob, hashlib, json, os, shutil, sys, time

BASE = "/vol2/YDL/.openclaw/workspace"
CACHE = BASE + "/cache_temp/tushare_replay"
VAULT_ROOT = BASE + "/.holdout_vault"
SHAREBOX = BASE + "/sharebox"
LOG = BASE + "/logs/cache_recontam_watch.log"
CUT = "20241202"
BATCH_PREFIX = "cache_replay_restrip"

# 前向纸面实时数据白名单：永不判污 / 永不剥离（天时 2026-12-16 指示）
# 这些目录 date 段落在 cutoff 之后是预期行为，不进回测不调参，不算污染。
EXEMPT_DIRS = [
    BASE + "/cache_live",
    BASE + "/a_stock_plan/live/live_data",
]


def is_exempt(path):
    """白名单路径判定：cache_live/ 与 live_data/ 下任何文件都不参与剥离开判污。"""
    ap = os.path.abspath(path)
    for d in EXEMPT_DIRS:
        if ap == d or ap.startswith(d + os.sep):
            return True
    return False


def sha12(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def log(msg):
    line = "[%s] %s" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def scan_file(path):
    """返回 (rows, mx, n_ge, error)。rows=总行数；mx=max(trade_date)；n_ge=>=cutoff行数。
    白名单目录（cache_live/live_data）直接返回干净结果，永不判污/剥离。"""
    if is_exempt(path):
        return 0, None, 0, None
    try:
        data = json.load(open(path, encoding="utf-8"))
    except Exception as e:
        return 0, None, 0, repr(e)[:120]
    if not isinstance(data, list):
        return 0, None, 0, "non-list"
    mx = None
    n_ge = 0
    for r in data:
        if isinstance(r, dict) and "trade_date" in r:
            td = str(r["trade_date"])
            if mx is None or td > mx:
                mx = td
            if td >= CUT:
                n_ge += 1
    return len(data), mx, n_ge, None


def strip_file(path):
    """原文件逐行剥离 >=cutoff；返回 (kept, removed, new_sha12)。先调用方已备份。
    白名单目录禁止剥离，直接拒绝。"""
    # 裁决-044：剥离动作已停。任何路径（含白名单外）都不再剥离/改写。
    log("REFUSE strip (ruling-044 report-only): %s" % path)
    return None, None, None
    data = json.load(open(path, encoding="utf-8"))
    if not isinstance(data, list):
        return None, None, None
    kept = [r for r in data
            if not (isinstance(r, dict) and "trade_date" in r
                    and str(r["trade_date"]) >= CUT)]
    removed = len(data) - len(kept)
    tmp = path + ".recontamtmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(kept, f, ensure_ascii=False)
    os.replace(tmp, path)
    return len(kept), removed, sha12(path)


def new_batch_dir(ts):
    d = os.path.join(VAULT_ROOT, "%s_%s" % (BATCH_PREFIX, ts))
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def backup_to_vault(src, vdir, name):
    dst = os.path.join(vdir, name)
    if os.path.exists(dst):
        return dst, sha12(dst)
    try:
        os.link(src, dst)  # 同 FS 硬链接，零额外空间；os.replace 后 vault 保留原 inode
    except OSError:
        shutil.copy2(src, dst)
    os.chmod(dst, 0o600)
    return dst, sha12(dst)


def write_alert(ts, three, contaminated, stripped, errors, dry):
    p = os.path.join(SHAREBOX, "lingzhua_tianshi_E-CACHE-RECONTAM-01_巡检告警_%s.md" % ts)
    # 状态变化才落文书（2026-12-17 老大授权）：干净且三数不变的轮次只记日志、不落同质告警。
    # 签名覆盖三个数+污染/错误数+剥离状态；有任一变化即落文书。DRY-RUN 永不落文书。
    sig = "%d|%d|%d|%d|%d|%s" % (
        three["files_total"], three["cache_hit"], three["empty_hit"],
        len(contaminated), len(errors),
        "1" if stripped else "0")
    state_p = os.path.join(BASE, "cache_temp", "cache_recontam_alert_state.json")
    prev = None
    try:
        prev = json.load(open(state_p, encoding="utf-8")).get("sig")
    except Exception:
        pass
    changed = (sig != prev)
    if not changed:
        log("ALERT suppressed: state unchanged (sig=%s)" % sig)
        return p, None  # None 表示未生成文书
    lines = [
        "# E-CACHE-RECONTAM-01 防回流巡检告警（%s）" % ts,
        "",
        "- 触发：灵爪防回流巡检（逐文件定位 + 只统计只报告，裁决-044 后不剥不搬不删）",
        "- 模式：%s" % ("DRY-RUN（仅检测，未改文件）" if dry else "实做（已备份+剥离+告警）"),
        "- 统计口径：trade_date >= %s（裁决-044 后允许范围，仅计数、不判污不剥离）" % CUT,
        "- 白名单（永不剥离）：%s" % "、".join(os.path.relpath(d, BASE) for d in EXEMPT_DIRS),
        "",
        "## 三个数（本次扫描）",
        "- 取数文件数：%d" % three["files_total"],
        "- 命中缓存数：%d" % three["cache_hit"],
        "- 空缓存命中数：%d" % three["empty_hit"],
        "",
        "## ≥%s 文件定位（逐文件，044 后允许，不按 0 判）" % CUT,
        "- ≥%s 文件数：%d（044 后允许范围）" % (CUT, len(contaminated)),
        "- ≥%s 行合计：%d" % (CUT, three["rows_ge"]),
    ]
    for x in contaminated:
        lines.append("  - `%s`  n_ge=%d  max_date=%s  sha12=%s" %
                     (x["name"], x["n_ge"], x["max_date"], x["sha12"]))
    if stripped:
        lines += ["", "## 重剥结果", "- 已备份到 vault 新批次：%s（dir700/file600）" % stripped["vdir"],
                  "- 已剥离文件数：%d" % stripped["n_files"],
                  "- 已移除行合计：%d" % stripped["rows_removed"],
                  "- 剥离后 max(trade_date) < %s：%s" % (CUT, stripped["post_ok"])]
    if errors:
        lines += ["", "## 读错/非 list（未改动，需人工看）", "- 数量：%d" % len(errors)]
        for e in errors[:20]:
            lines.append("  - `%s` : %s" % (e["name"], e["err"]))
    lines += ["", "---", "（灵爪防回流巡检自动落盘；未改冻结副本/引擎/kline，未重跑回测，未用 >=cutoff 行做参数选择）"]
    if not dry:
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        try:
            os.makedirs(os.path.dirname(state_p), exist_ok=True)
            json.dump({"sig": sig, "ts": ts, "at": datetime.datetime.now().isoformat(timespec="seconds")},
                      open(state_p, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception:
            pass
    return p, "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只检测+报数，不改文件不告警")
    ap.add_argument("--batch", default=None, help="指定 vault 批次名（默认时间戳）")
    args = ap.parse_args()

    ts = args.batch or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    if is_exempt(CACHE):
        # 极端情形：CACHE 被误指向白名单目录，直接拒绝运行，绝不扫描判污。
        log("REFUSE run: CACHE is whitelisted (%s)" % CACHE)
        print(json.dumps({"ts": ts, "refused": True,
                          "reason": "CACHE is whitelisted", "cache": CACHE}))
        sys.exit(2)
    files = sorted(glob.glob(CACHE + "/*.json"))
    three = {"files_total": 0, "cache_hit": 0, "empty_hit": 0, "rows_ge": 0}
    contaminated = []
    errors = []
    t0 = time.time()

    for i, p in enumerate(files):
        rows, mx, n_ge, err = scan_file(p)
        three["files_total"] += 1
        if err:
            errors.append({"name": os.path.basename(p), "err": err})
            continue
        if rows == 0:
            three["empty_hit"] += 1
        else:
            three["cache_hit"] += 1
        if n_ge:
            three["rows_ge"] += n_ge
            contaminated.append({
                "name": os.path.basename(p),
                "path": p,
                "n_rows": rows,
                "n_ge": n_ge,
                "max_date": mx,
                "sha12": sha12(p),
            })
        if (i + 1) % 3000 == 0:
            log("scan %d/%d" % (i + 1, len(files)))

    dt = time.time() - t0
    log("SCAN done files=%d cache_hit=%d empty_hit=%d contaminated=%d rows_ge=%d err=%d %.1fs"
        % (three["files_total"], three["cache_hit"], three["empty_hit"],
           len(contaminated), three["rows_ge"], len(errors), dt))

    stripped = None
    if contaminated:
        # 裁决-044：只统计只报告，不备份/不剥离/不搬动/不删除，cache_live 一个文件都不动。
        log("ALERT(report-only, ruling-044): %d file(s) with rows >= %s located; NO strip/backup/move/delete" % (len(contaminated), CUT))

    # 裁决-044：只统计只报告——不落 sharebox 告警文书，统计仍写 last.json 供审计。
    p, content = write_alert(ts, three, contaminated, stripped, errors, True)
    if content is None:
        pass  # 状态未变，write_alert 内已记 suppressed 日志
    elif contaminated and not args.dry_run:
        # 裁决-047 §三.3：044 后只统计不落文书，旧「ALERT written」是假日志（文件根本没写）。
        log("ALERT suppressed (ruling-044, report-only): %d file(s) with trade_date>=%s counted; NO alert file written" % (len(contaminated), CUT))
    elif not contaminated:
        log("OK no file with trade_date>=%s; no alert (three numbers reported above)" % CUT)

    # 机器可读结果（供 cron/审计）
    result = {"ts": ts, "dry_run": bool(args.dry_run), "three": three,
              "contaminated": [x["name"] for x in contaminated],
              "errors": len(errors),
              "stripped": None, "report_only": True, "ruling": "044",
              "elapsed_s": round(dt, 1)}
    rp = os.path.join(BASE, "cache_temp", "cache_recontam_watch_last.json")
    with open(rp, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    # 退出码：污染且实做且复核失败 → 1；其余 0（巡检本身不因发现污染而失败，已自动收口）
    if stripped and not stripped["post_ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
