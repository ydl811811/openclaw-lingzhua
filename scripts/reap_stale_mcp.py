#!/usr/bin/env python3
"""回收 OpenClaw 会话运行时残留的 agnes-media-mcp 子进程。

背景
----
OpenClaw 2026.10.33 的 MCP stdio 服务器按「会话运行时」各起一份。
会话运行时长期不回收时，agnes-media-mcp 实例会累积（单实例 ~50MB RSS），
2026-12-04 曾累积到 81 份 ≈ 3.9GB，把 15GB NAS 内存吃到只剩 447MB。

策略
----
- 按运行时长排序，保留最新 N 个（N=3，给活跃会话留余量）
- 其余只杀运行超过 MIN_AGE_SECONDS(默认 1800s=30min) 的实例
- 父进程 anchor 若是孤儿子进程，会随之退出（正常）
- --dry-run 只报告不杀

用法
----
  python3 reap_stale_mcp.py [--dry-run] [--keep N] [--min-age SEC]
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time

PATTERN = "agnes-media-mcp"


def list_procs() -> list[tuple[int, int, int]]:
    """返回 [(pid, etimes_seconds, rss_kb)]"""
    out = subprocess.run(
        ["ps", "-eo", "pid,etimes,rss,cmd", "--no-headers"],
        capture_output=True, text=True, check=False,
    ).stdout
    rows = []
    me = os.getpid()
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        pid_s, et_s, rss_s, cmd = parts
        if PATTERN not in cmd:
            continue
        if cmd.startswith("grep") or "reap_stale_mcp" in cmd:
            continue
        try:
            pid, et, rss = int(pid_s), int(et_s), int(rss_s)
        except ValueError:
            continue
        if pid == me:
            continue
        rows.append((pid, et, rss))
    return rows


def mem_available_mb() -> int:
    with open("/proc/meminfo") as fh:
        for line in fh:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    return -1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--keep", type=int, default=3)
    ap.add_argument("--min-age", type=int, default=1800)
    ap.add_argument("--force-below-mb", type=int, default=900,
                    help="可用内存低于该值时放宽 min-age 到 600s")
    args = ap.parse_args()

    procs = list_procs()
    if not procs:
        print("[reap] no %s processes" % PATTERN)
        return 0

    # 最新在前：etimes 小的排前面
    procs.sort(key=lambda r: r[1])
    keep = procs[: args.keep]
    candidates = procs[args.keep:]

    avail = mem_available_mb()
    min_age = args.min_age
    if 0 <= avail < args.force_below_mb:
        min_age = min(min_age, 600)
        print("[reap] 内存紧张 available=%dMB，min-age 放宽到 %ds" % (avail, min_age))

    victims = [r for r in candidates if r[1] >= min_age]
    freed_kb = sum(r[2] for r in victims)

    print("[reap] total=%d keep=%d candidates=%d victims=%d avail=%dMB est_freed=%.0fMB"
          % (len(procs), len(keep), len(candidates), len(victims), avail, freed_kb / 1024))

    if args.dry_run:
        for pid, et, rss in victims[:20]:
            print("  would kill pid=%d age=%ds rss=%.0fMB" % (pid, et, rss / 1024))
        return 0

    killed = 0
    for pid, et, _rss in victims:
        try:
            os.kill(pid, signal.SIGTERM)
            killed += 1
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            print("  [warn] pid=%d %s" % (pid, exc))

    if killed:
        time.sleep(3)
        for pid, _et, _rss in victims:
            try:
                os.kill(pid, 0)
            except OSError:
                continue
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    time.sleep(1)
    print("[reap] killed=%d avail_after=%dMB" % (killed, mem_available_mb()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
