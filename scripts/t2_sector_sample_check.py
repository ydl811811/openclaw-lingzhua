#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
G7 行业分类 — 10 标的逐字段抽样核验（源库 141  →  NAS CSV）

用途：对 sector_meta / sector_member 做「抽样标的全字段逐条比对」，
      补强整文件内容级 sha 一致性之外的点级可追溯证据。

合规：本脚本只读 141 源库（sqlite3 mode=ro），不写回、不跑回测、不碰 holdout。
用法：
  python3 t2_sector_sample_check.py
输出：/vol1/1000/YDL/quant/astock/reports/t2_data_foundation/g7_sample_10.json
"""
import csv
import json
import subprocess
import sys

SSH = ["ssh", "-i", "/home/YDL/.ssh/id_ed25519", "-o", "StrictHostKeyChecking=no",
       "yu@192.168.31.141"]
SRC_DB = "/home/yu/.hermes/stock-portfolio/backtest_data/astock_10y.db"
NAS_DIR = "/vol1/1000/YDL/quant/astock/data/sector"
OUT = "/vol1/1000/YDL/quant/astock/reports/t2_data_foundation/g7_sample_10.json"

SAMPLE_SYMBOLS = [
    "000001", "000002", "600000", "300750", "601318",
    "002594", "000852", "688981", "510300", "159915",
]

SQL = (
    "select sector_member.sector, sector_member.symbol, sector_meta.name "
    "from sector_member join sector_meta "
    "on sector_member.sector = sector_meta.code "
    "where sector_member.symbol in (%s) "
    "order by sector_member.symbol, sector_member.sector;"
) % ",".join("'%s'" % s for s in SAMPLE_SYMBOLS)


def src_rows():
    cmd = SSH + ["sqlite3 -separator '|' '%s' \"%s\"" % (SRC_DB, SQL)]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if out.returncode != 0:
        raise RuntimeError("sqlite3 读取失败: %s" % out.stderr.strip())
    rows = []
    for line in out.stdout.splitlines():
        if line.strip():
            rows.append(line.split("|"))
    return rows


def nas_rows(symbols):
    meta = {}
    with open("%s/sector_meta.csv" % NAS_DIR, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            meta[r["code"]] = r["name"]
    rows = []
    with open("%s/sector_member.csv" % NAS_DIR, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["symbol"] in symbols:
                rows.append([r["sector"], r["symbol"], meta.get(r["sector"], "")])
    rows.sort(key=lambda x: (x[1], x[0]))
    return rows


def main():
    syms = set(SAMPLE_SYMBOLS)
    s, n = src_rows(), nas_rows(syms)
    s_sorted = sorted(s, key=lambda x: (x[1], x[0]))
    diff = []
    for i in range(max(len(s_sorted), len(n))):
        a = s_sorted[i] if i < len(s_sorted) else None
        b = n[i] if i < len(n) else None
        if a != b:
            diff.append({"idx": i, "src": a, "nas": b})

    covered = sorted({r[1] for r in n})
    uncovered = sorted(syms - {r[1] for r in n})

    result = {
        "generated_at": subprocess.run(["date", "-Is"], capture_output=True,
                                       text=True).stdout.strip(),
        "source_db": SRC_DB,
        "nas_dir": NAS_DIR,
        "sample_symbols": SAMPLE_SYMBOLS,
        "src_row_count": len(s_sorted),
        "nas_row_count": len(n),
        "field_by_field_equal": not diff,
        "mismatches": diff,
        "symbols_with_rows": covered,
        "symbols_without_rows": uncovered,
        "note": ("510300/159915 为 ETF，源库 sector_member 不收录 ETF，"
                 "故无行业行属预期，非缺失。"),
        "rows": ["|".join(r) for r in n],
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in result.items() if k != "rows"},
                     ensure_ascii=False, indent=2))
    print("written:", OUT)
    return 0 if not diff else 1


if __name__ == "__main__":
    sys.exit(main())
