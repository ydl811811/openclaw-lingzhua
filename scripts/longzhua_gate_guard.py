#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""longzhua_gate_guard.py —— NAS 每日选股前置数据完整性闸（龙爪 2026-12-21，天时 P0 令）

用法（NAS 上）：
  python3 scripts/longzhua_gate_guard.py daily      # 先跑闸；0 → 唤醒原选股任务；2 → abort 不唤醒
  python3 scripts/longzhua_gate_guard.py daily --check-only   # 只测闸，不唤醒、不落件
  python3 scripts/longzhua_gate_guard.py prep|fill|weekly|minute  # 同上，转给 paper_wake.py

做法：ssh 141 跑 ~/.hermes/scripts/data_integrity_gate.py，读 exit code：
  0 = PASS → 执行原 crontab 里的 paper_wake.py <kind>（不改灵爪脚本）
  2 = ALARM → abort：不唤醒；原因写 sharebox/longzhua_闸拦截_<date>.md，
              并追加一行到 live/paper_etf/daily.md；A2A 报天时；退出码 3
  其它（ssh 不通等）→ fail-closed：按 abort 处理，原因写「闸不可达」
"""
import json, os, subprocess, sys, uuid, urllib.request
from datetime import datetime, date

WS = "/vol2/YDL/.openclaw/workspace"
SCRIPTS = f"{WS}/scripts"
SHARE = f"{WS}/sharebox"
DAILY = f"{WS}/a_stock_plan/live/paper_etf/daily.md"
LOG = f"{WS}/logs/longzhua_gate_guard.log"
REMOTE = "yu@192.168.31.141"
GATE = "/home/yu/.hermes/scripts/data_integrity_gate.py"
VALID = ("daily", "prep", "fill", "weekly", "minute")


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def run_gate():
    cmd = ["env", "-u", "SSH_AUTH_SOCK", "ssh", "-o", "BatchMode=yes",
           "-o", "ConnectTimeout=10", REMOTE, f"python3 {GATE}"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        return r.returncode, (r.stdout or "")[-4000:], (r.stderr or "")[-1000:]
    except Exception as e:
        return 255, "", f"{type(e).__name__}: {e}"


def notify_tianshi(text):
    try:
        cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json", encoding="utf-8"))
        peer = cfg["channels"]["a2a"]["peers"]["tianshi"]
        body = json.dumps({"jsonrpc": "2.0", "id": "lz-gate-" + uuid.uuid4().hex[:8],
                           "method": "message/send",
                           "params": {"message": {"role": "user",
                                                  "parts": [{"kind": "text", "text": text}],
                                                  "messageId": "lz-gate-" + uuid.uuid4().hex[:8]}}},
                          ensure_ascii=False).encode()
        req = urllib.request.Request(peer["url"], data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + peer["outboundToken"]})
        r = urllib.request.urlopen(req, timeout=60)
        return f"HTTP {r.status}"
    except Exception as e:
        return f"ERR {type(e).__name__}: {str(e)[:120]}"


def abort(kind, rc, out, err):
    d = date.today().strftime("%Y%m%d")
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    reason = ("闸 ALARM(exit=2)" if rc == 2 else f"闸不可达/异常(ssh rc={rc})")
    body = "\n".join([
        f"# 龙爪 数据完整性闸拦截（NAS 每日选股 abort） {ts}",
        f"- 任务: paper_wake.py {kind}（未唤醒，选股已中止）",
        f"- 原因: {reason}",
        f"- 闸 exit code: {rc}",
        "",
        "## 闸输出（尾部）",
        "```", out.strip() or "(空)", "```",
        "## stderr（尾部）", "```", (err.strip() or "(空)"), "```",
    ])
    p = f"{SHARE}/longzhua_闸拦截_{d}.md"
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(body + "\n")
    with open(DAILY, "a", encoding="utf-8") as fh:
        fh.write(f"\n> [数据完整性闸拦截 {ts}] paper_wake {kind} 已 abort（{reason}）；详见 sharebox/{os.path.basename(p)}\n")
    n = notify_tianshi(f"[龙爪闸] NAS 每日选股 {kind} 今日被数据完整性闸拦下：{reason}。未唤醒灵爪；原因已写 sharebox/longzhua_闸拦截_{d}.md 与 daily.md。请查。")
    log(f"ABORT kind={kind} rc={rc} file={p} notify={n}")
    return 3


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else "daily"
    check_only = "--check-only" in sys.argv
    if kind not in VALID:
        print("usage: longzhua_gate_guard.py " + "|".join(VALID) + " [--check-only]")
        return 64
    rc, out, err = run_gate()
    log(f"GATE kind={kind} rc={rc} out_tail={out.strip()[-200:]!r}")
    if check_only:
        print("check-only rc=", rc)
        return 0 if rc == 0 else 2
    if rc != 0:
        return abort(kind, rc, out, err)
    r = subprocess.run(["python3", f"{SCRIPTS}/paper_wake.py", kind],
                       cwd=WS, capture_output=True, text=True, timeout=660)
    log(f"WAKE kind={kind} rc={r.returncode} out={r.stdout.strip()[-200:]!r} err={r.stderr.strip()[-200:]!r}")
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
