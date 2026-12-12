#!/usr/bin/env python3
"""定期清理过期 OpenClaw 会话（保 a2a/飞书，删过期 cron/任务残留）。

规则
----
- 保护：feishu:*（私聊/群）、a2a:*（通信记录）— 永不自动删
- 其余会话：按 age 删除
  - 7~14 天：保留（给复盘窗口）
  - >14 天：删除
- 每次最多删 MAX_PER_RUN 个，避免一次动太多

用法
----
  python3 prune_old_sessions.py [--dry-run] [--days 14] [--max 80]
"""
import argparse
import json
import subprocess
import sys
import time

PROTECT = ("agent:main:feishu:", "agent:main:a2a:")

# 绝对路径：systemd 干净环境无 PATH 注入，不能依赖裸 `openclaw`。
# 用稳定软链（指向 openclaw.mjs），不用 tmp/agent-cli 下的临时 wrapper。
OPENCLAW_BIN = "/vol2/YDL/.npm-global/bin/openclaw"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--max", type=int, default=80)
    args = ap.parse_args()

    raw = subprocess.run(
        [OPENCLAW_BIN, "sessions", "list", "--json", "--limit", "all"],
        capture_output=True, text=True, cwd="/vol2/YDL", check=False,
    ).stdout
    try:
        data = json.loads(raw)
    except Exception:
        print("[prune] 无法解析 sessions list 输出，跳过", file=sys.stderr)
        return 1

    items = data if isinstance(data, list) else data.get("sessions", data.get("items", []))
    now = time.time() * 1000
    cutoff = args.days * 86400000

    victims = []
    for s in items:
        key = s.get("key", "")
        if key.startswith(PROTECT):
            continue
        age = now - (s.get("updatedAt") or 0)
        if age >= cutoff:
            victims.append((age, key))

    victims.sort(reverse=True)          # 最老的先删
    victims = victims[: args.max]

    if not victims:
        print(f"[prune] 无超过 {args.days} 天的可删会话")
        return 0

    print(f"[prune] 候选 {len(victims)} 个（>{args.days} 天，非 a2a/feishu）")
    for age, key in victims[:5]:
        print(f"  {age/86400000:5.1f}d  {key[:70]}")

    if args.dry_run:
        return 0

    keys = [k for _a, k in victims]
    for i in range(0, len(keys), 40):
        batch = keys[i: i + 40]
        r = subprocess.run(
            [OPENCLAW_BIN, "sessions", "delete", "--agent", "main", "--yes", *batch],
            capture_output=True, text=True, cwd="/vol2/YDL", check=False,
        )
        print(f"[prune] 批次 {i//40+1}: rc={r.returncode}")
        if r.returncode != 0:
            print(r.stderr[-500:], file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
