#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-20261216-05 holdout 第二步：备份污染文件到 vault + 按 cutoff 剥离原缓存。

两阶段、可中断恢复：
  阶段1 backup：把 manifest 里的污染文件原样复制到 .holdout_vault/cache_replay_strip_20261216/，
               逐文件校验 sha12，写 backup_done.jsonl（可续跑）。
  阶段2 strip ：对已备份且 sha 校验通过的文件，原目录按 trade_date < 20241202 逐行过滤重写；
               无 trade_date 行保留；schema/字段顺序不变；写 strip_done.jsonl。
  阶段3 verify：扫全量缓存确认 max(trade_date) < 20241202，输出统计。

红线：不动 kline.parquet；不动引擎；不重跑；不删除备份；vault 目录700/文件600。
"""
import json, os, sys, hashlib, shutil, datetime

BASE = "/vol2/YDL/.openclaw/workspace"
CACHE = BASE + "/cache_temp/tushare_replay"
MANIFEST = BASE + "/cache_temp/d10_strip_manifest.json"
VAULT = BASE + "/.holdout_vault/cache_replay_strip_20261216"
BACKUP_DONE = BASE + "/cache_temp/d10_backup_done.jsonl"
STRIP_DONE = BASE + "/cache_temp/d10_strip_done.jsonl"
CUT = "20241202"


def sha12(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def load_done(path):
    done = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            try:
                r = json.loads(line)
                done[r["name"]] = r
            except Exception:
                pass
    return done


def append_done(path, rec):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def phase_backup(items):
    os.makedirs(VAULT, mode=0o700, exist_ok=True)
    os.chmod(VAULT, 0o700)
    done = load_done(BACKUP_DONE)
    for i, m in enumerate(items):
        if m["name"] in done:
            continue
        src = os.path.join(CACHE, m["name"])
        dst = os.path.join(VAULT, m["name"])
        # 同文件系统硬链接：零额外空间；原目录稍后 os.replace 重写会断开链接，
        # vault 侧保留剥离前原始 inode（内容完整），校验 sha 即证。
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)  # 跨设备兜底
        os.chmod(dst, 0o600)
        got = sha12(dst)
        if got != m["sha12"]:
            raise RuntimeError(f"backup sha mismatch {m['name']}: {got} != {m['sha12']}")
        append_done(BACKUP_DONE, {**m, "backup_time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        if (i + 1) % 200 == 0:
            print(f"backup {i+1}/{len(items)}", flush=True)
    print(f"BACKUP DONE {len(load_done(BACKUP_DONE))}/{len(items)}", flush=True)


def phase_strip(items):
    backed = load_done(BACKUP_DONE)
    done = load_done(STRIP_DONE)
    for i, m in enumerate(items):
        if m["name"] not in backed:
            raise RuntimeError(f"not backed up, refuse to strip: {m['name']}")
        if m["name"] in done:
            continue
        src = os.path.join(CACHE, m["name"])
        # 二次校验：源文件仍与备份一致（防止意外改动）
        if sha12(src) != m["sha12"]:
            raise RuntimeError(f"source changed since manifest, refuse: {m['name']}")
        data = json.load(open(src, encoding="utf-8"))
        if not isinstance(data, list):
            # 非 list 结构：备份已留，原样保留不动，记录跳过
            append_done(STRIP_DONE, {**m, "action": "skip_nonlist", "kept_rows": m["n_rows"]})
            continue
        kept = [r for r in data
                if not (isinstance(r, dict) and "trade_date" in r
                        and str(r["trade_date"]) >= CUT)]
        tmp = src + ".d10tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(kept, f, ensure_ascii=False)
        os.replace(tmp, src)
        append_done(STRIP_DONE, {
            **m, "action": "filtered",
            "rows_before": len(data), "rows_after": len(kept),
            "rows_removed": len(data) - len(kept),
            "new_sha12": sha12(src),
            "strip_time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        if (i + 1) % 200 == 0:
            print(f"strip {i+1}/{len(items)}", flush=True)
    print(f"STRIP DONE {len(load_done(STRIP_DONE))}/{len(items)}", flush=True)


def phase_verify():
    mx = None
    total = contaminated = 0
    import glob
    for p in glob.glob(CACHE + "/*.json"):
        try:
            data = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        total += 1
        if not isinstance(data, list):
            continue
        for r in data:
            if isinstance(r, dict) and "trade_date" in r:
                td = str(r["trade_date"])
                if mx is None or td > mx:
                    mx = td
    print(f"VERIFY files={total} max_trade_date={mx} cutoff={CUT} "
          f"PASS={bool(mx and mx < CUT)}", flush=True)
    return mx


def main():
    mf = json.load(open(MANIFEST, encoding="utf-8"))
    items = mf["contaminated"]
    print(f"manifest: {len(items)} contaminated files", flush=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd in ("all", "backup"):
        phase_backup(items)
    if cmd in ("all", "strip"):
        phase_strip(items)
    if cmd in ("all", "verify"):
        phase_verify()


if __name__ == "__main__":
    main()
