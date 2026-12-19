#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""D10 步骤1：全量扫描 tushare_replay，生成污染文件清单（路径/size/每行sha/最大日期）。
只读，不改动任何缓存文件。输出 JSON 清单供后续备份+剥离复用，避免重复读 9.4GB。
"""
import json, glob, os, hashlib, sys

CUT = "20241202"
CACHE = "/vol2/YDL/.openclaw/workspace/cache_temp/tushare_replay"
OUT = "/vol2/YDL/.openclaw/workspace/cache_temp/d10_strip_manifest.json"


def sha12(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def main():
    files = sorted(glob.glob(CACHE + "/*.json"))
    manifest = {
        "cutoff": CUT,
        "cache_dir": CACHE,
        "scan_time": __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_files": len(files),
        "contaminated": [],
        "clean": 0,
        "no_date": 0,
        "err": 0,
    }
    for i, p in enumerate(files):
        try:
            data = json.load(open(p, encoding="utf-8"))
        except Exception:
            manifest["err"] += 1
            continue
        recs = data if isinstance(data, list) else []
        mx = None
        n_ge = 0
        for r in recs:
            if isinstance(r, dict) and "trade_date" in r:
                td = str(r["trade_date"])
                if mx is None or td > mx:
                    mx = td
                if td >= CUT:
                    n_ge += 1
        if mx is None:
            manifest["no_date"] += 1
        elif mx >= CUT:
            manifest["contaminated"].append({
                "name": os.path.basename(p),
                "size": os.path.getsize(p),
                "sha12": sha12(p),
                "max_date": mx,
                "n_rows": len(recs),
                "n_ge_cutoff": n_ge,
            })
        else:
            manifest["clean"] += 1
        if (i + 1) % 3000 == 0:
            print(f"scanned {i+1}/{len(files)}", flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    ge = sum(x["size"] for x in manifest["contaminated"])
    rows = sum(x["n_ge_cutoff"] for x in manifest["contaminated"])
    print(f"DONE total={manifest['total_files']} contaminated={len(manifest['contaminated'])} "
          f"clean={manifest['clean']} no_date={manifest['no_date']} err={manifest['err']} "
          f"bytes_ge={ge} ({ge/2**20:.1f}MB) rows_ge={rows} manifest={OUT}", flush=True)


if __name__ == "__main__":
    main()
