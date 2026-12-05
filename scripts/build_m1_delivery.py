#!/usr/bin/env python3
"""构建 M1 权重交付包（v4.1）。

设计要点 —— 把「包外文件不得入包」和「包内不得含自身校验和」变成**结构性约束**，
而不是靠人工事后 grep：

1. 白名单式打包：只有 PAYLOAD 里显式列出的路径才会进包。
2. 断言：若任何 payload 路径命中 delivery_log / 本脚本自身，则直接 fail。
3. 自指断言：打包后用 `tar xzOf` 逐字节读出全部内容，grep 自身 SHA256，
   命中数必须为 0。
4. 权限断言：所有文件必须 644，目录必须 755。
5. 生成包外清单（tar 清单 + 每文件 md5 + 交付包 SHA256），供对方不拉包即可交叉核对。

用法:
    python3 scripts/build_m1_delivery.py [--out /tmp/m1_delivery.tar.gz] [--no-upload]
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DEFAULT = Path("/tmp/m1_delivery.tar.gz")

# ── 白名单：唯一允许进包的内容 ────────────────────────────────────────────
PAYLOAD = [
    "astock_export/index_weight_000300.csv",
    "astock_export/index_weight_000905.csv",
    "astock_export/pit_cons_000300.csv",
    "astock_export/pit_cons_000905.csv",
    "astock_export/namechange.csv",
    "astock_export/anchors",
    "astock_export/verification",
    "astock_export/weight_error_analysis.md",
    "astock_export/README.md",
    "scripts/pit_weight_utils.py",
    "scripts/build_weight_error_analysis.py",
    "scripts/pit_index_cons.py",
    "scripts/build_index_weight.py",
    "scripts/build_namechange.py",
    "scripts/build_m1_delivery.py",
    "a_stock_plan/memory/strategies/20261129_001_PIT历史成分股与权重获取方案.md",
]

# ── 绝不允许进包的东西（防回流）──────────────────────────────────────────
# delivery_log 是包外唯一事实源，绝不能回流进包（否则包 SHA 随它变化）。
# 注意：打包脚本自身允许进包（对方需要它复现构建），故用精确匹配而非子串。
FORBIDDEN_EXACT = {
    "a_stock_plan/memory/strategies/20261129_001_delivery_log.md",
}
FORBIDDEN_SUBSTR = ("delivery_log", ".tar.gz")
ALLOWED_SELF = "scripts/build_m1_delivery.py"

REMOTE_HOST = "192.168.31.141"
REMOTE_USER = "yu"
SSH_KEY = "/home/YDL/.ssh/id_ed25519"
REMOTE_PATH = "/tmp/m1_delivery.tar.gz"
REMOTE_CHECK_DIR = "/tmp/m1_check"


def die(msg: str) -> "NoReturn":  # type: ignore[valid-type]
    print(f"[FAIL] {msg}", file=sys.stderr)
    sys.exit(1)


def assert_payload_clean() -> None:
    """白名单里的每条路径都不允许命中 forbidden 规则。"""
    for rel in PAYLOAD:
        if rel in FORBIDDEN_EXACT:
            die(f"payload 含包外唯一事实源（禁止回流）: {rel}")
        if rel == ALLOWED_SELF:
            continue
        for marker in FORBIDDEN_SUBSTR:
            if marker in rel:
                die(f"payload 含禁止项 '{marker}': {rel}")


def assert_exists() -> None:
    for rel in PAYLOAD:
        if not (ROOT / rel).exists():
            die(f"payload 缺失: {rel}")


def normalize_permissions() -> None:
    """文件 644、目录 755 —— 打进 tar 前的最后一道。"""
    for rel in PAYLOAD:
        p = ROOT / rel
        if p.is_dir():
            for child in p.rglob("*"):
                os.chmod(child, 0o755 if child.is_dir() else 0o644)
            os.chmod(p, 0o755)
        else:
            os.chmod(p, 0o644)


def build_tar(out: Path) -> str:
    """打包。

    注意 gzip 默认会把 mtime 写进头部 → 同样内容两次打包 SHA 不同（不可复现）。
    这里用 `gzip -n` 关掉时间戳，并固定 tar 内成员 mtime=0、uid/gid=0、mode 归一，
    保证**同样内容 → 同样 SHA256**（可复现构建，便于对方按 SHA 交叉核对）。
    """
    if out.exists():
        out.unlink()
    tmp_tar = out.with_suffix(".tar")
    if tmp_tar.exists():
        tmp_tar.unlink()

    with tarfile.open(tmp_tar, "w", format=tarfile.GNU_FORMAT) as tf:
        for rel in PAYLOAD:
            src = ROOT / rel
            info = tf.gettarinfo(str(src), arcname=rel)
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o755 if src.is_dir() else 0o644
            if src.is_dir():
                tf.addfile(info)
                for child in sorted(src.rglob("*")):
                    ci = tf.gettarinfo(str(child), arcname=str(child.relative_to(ROOT)))
                    ci.mtime = 0
                    ci.uid = ci.gid = 0
                    ci.uname = ci.gname = ""
                    ci.mode = 0o755 if child.is_dir() else 0o644
                    if child.is_dir():
                        tf.addfile(ci)
                    else:
                        with open(child, "rb") as fh:
                            tf.addfile(ci, fh)
            else:
                with open(src, "rb") as fh:
                    tf.addfile(info, fh)

    # gzip -n：不写原文件名与时间戳 → 可复现
    r = subprocess.run(["gzip", "-n", "-9", "-f", str(tmp_tar)],
                       capture_output=True, text=True)
    if r.returncode:
        die(f"gzip 失败: {r.stderr.strip()}")
    # gzip 会把 foo.tar 替换成 foo.tar.gz；显式搬到目标路径
    produced = tmp_tar.with_suffix(".tar.gz")
    if out.exists():
        out.unlink()
    produced.replace(out)
    return sha256_file(out)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def md5_file(p: Path) -> str:
    h = hashlib.md5()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def assert_no_self_reference(out: Path, sha: str) -> int:
    """把包全部内容逐字节读出来 grep 自身 SHA —— 命中必须为 0。"""
    buf = subprocess.run(
        ["tar", "xzOf", str(out)], capture_output=True, cwd=str(ROOT)
    ).stdout
    hits = buf.count(sha.encode())
    if hits:
        die(f"自指！包内出现自身 SHA256 {hits} 次")
    return hits


def assert_permissions(out: Path) -> list[str]:
    out_lines = subprocess.run(
        ["tar", "tzvf", str(out)], capture_output=True, text=True
    ).stdout.splitlines()
    bad = []
    for line in out_lines:
        perm = line.split()[0]
        if perm.startswith("d"):
            if perm != "drwxr-xr-x":
                bad.append(line)
        else:
            if perm != "-rw-r--r--":
                bad.append(line)
    if bad:
        for b in bad:
            print(f"  {b}", file=sys.stderr)
        die(f"权限异常 {len(bad)} 条")
    return out_lines


def build_manifest(out: Path, sha: str) -> Path:
    """生成包外清单 —— 对方不拉 tar 也能交叉核对。"""
    listing = subprocess.run(
        ["tar", "tzvf", str(out)], capture_output=True, text=True
    ).stdout
    lines = []
    for entry in listing.splitlines():
        parts = entry.split()
        if len(parts) < 6:
            continue
        perm, _owner, size, _date, _time, name = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5]
        if name.endswith("/"):
            continue
        lines.append((name, size, perm))

    manifest = Path("/tmp/m1_delivery_manifest.txt")
    with open(manifest, "w", encoding="utf-8") as f:
        f.write(f"# M1 权重交付包 v4.1 清单（包外文件）\n")
        f.write(f"# tar SHA256: {sha}\n")
        f.write(f"# tar: {out}\n")
        f.write(f"# 条目: {len(lines)} 文件 + 2 目录\n\n")
        f.write(f"{'MD5':<34} {'SIZE':>10}  PERM    PATH\n")
        for name, size, perm in lines:
            md5 = md5_file(ROOT / name)
            f.write(f"{md5:<34} {size:>10}  {perm}  {name}\n")
    return manifest


def upload(out: Path, sha: str) -> None:
    scp = [
        "scp", "-i", SSH_KEY, "-o", "StrictHostKeyChecking=no",
        str(out), f"{REMOTE_USER}@{REMOTE_HOST}:{REMOTE_PATH}",
    ]
    r = subprocess.run(scp, capture_output=True, text=True)
    if r.returncode:
        die(f"scp 失败: {r.stderr.strip()}")
    chk = subprocess.run(
        ["ssh", "-i", SSH_KEY, "-o", "StrictHostKeyChecking=no",
         f"{REMOTE_USER}@{REMOTE_HOST}", f"sha256sum {REMOTE_PATH}"],
        capture_output=True, text=True,
    )
    if sha not in chk.stdout:
        die(f"远端校验和不符: {chk.stdout.strip()}")
    print(f"[OK] 已上传并校验 {REMOTE_PATH}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(OUT_DEFAULT))
    ap.add_argument("--no-upload", action="store_true")
    args = ap.parse_args()

    assert_payload_clean()
    assert_exists()
    normalize_permissions()

    out = Path(args.out)
    sha = build_tar(out)
    print(f"[OK] 打包完成 {out} ({out.stat().st_size} bytes)")
    print(f"[OK] SHA256 {sha}")

    hits = assert_no_self_reference(out, sha)
    print(f"[OK] 自指检查: 包内 grep 自身 SHA → {hits} 命中")

    lines = assert_permissions(out)
    files = sum(1 for x in lines if not x.endswith("/"))
    print(f"[OK] 权限检查: {files} 文件 + {len(lines)-files} 目录，全部 644/755")

    manifest = build_manifest(out, sha)
    print(f"[OK] 包外清单: {manifest}")

    if not args.no_upload:
        upload(out, sha)


if __name__ == "__main__":
    main()
