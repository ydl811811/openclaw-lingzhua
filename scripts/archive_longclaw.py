#!/usr/bin/env python3
"""执行龙爪归档指令 (SSH to 192.168.31.141, runs on that machine)"""
import pathlib, shutil, sys

ROOT = pathlib.Path("/home/yu/.hermes/skills")
ARCH = ROOT/"网管"/"references"/"_archive"
ARCH.mkdir(parents=True, exist_ok=True)

def mv(name):
    src = ROOT/"网管"/"references"/name
    if not src.exists():
        print(f"  SKIP {name}: not found"); return False
    dst = ARCH/name
    i = 1
    while dst.exists():
        stem, ext = name.rsplit(".", 1)
        dst = ARCH/f"{stem}_{i}.{ext}"
        i += 1
    shutil.move(str(src), str(dst))
    print(f"  ARCHIVED {name} -> {dst.stat().st_size}B")
    return True

def extract_section(sk_name, needle):
    f = ROOT/"网管"/"references"/sk_name
    if not f.exists():
        print(f"  SKIP {sk_name}: not found"); return False
    lines = f.read_text(encoding="utf-8").split("\n")
    start = end = None
    for i,l in enumerate(lines):
        if needle in l:
            for j in range(i, max(-1, i-5), -1):
                if lines[j].startswith("### "):
                    start = j; break
            if start is not None: break
    if start is None:
        for i,l in enumerate(lines):
            if needle in l:
                start = i; break
    if start is not None:
        for i in range(start+1, len(lines)):
            if lines[i].startswith("### "):
                end = i; break
        if end is None: end = len(lines)
        removed = "\n".join(lines[start:end])
        safe_needle = needle.replace(" ", "_").replace("/", "_")[:30]
        out_path = ARCH / f"{sk_name}-{safe_needle}.md"
        out_path.write_text(removed, encoding="utf-8")
        new_lines = lines[:start] + lines[end:]
        f.write_text("\n".join(new_lines), encoding="utf-8")
        print(f"  REMOVED [{sk_name}] section ({end-start} lines) -> _archive/")
        print(f"  Remaining {len(new_lines)} lines")
        return True
    print(f"  WARN [{sk_name}]: needle '{needle}' not found")
    return False

print("=" * 60)
print("执行龙爪归档指令:")
print("=" * 60)

print("\n① daed-bypass-setup-and-routing-20260823.md (整文件归档)")
mv("daed-bypass-setup-and-routing-20260823.md")

print("\n② immortalwrt-overlay-expansion-20260726.md (只归档第一轮，保留第二轮)")
f = ROOT/"网管"/"references"/"immortalwrt-overlay-expansion-20260726.md"
if f.exists():
    text = f.read_text(encoding="utf-8")
    lines = text.split("\n")
    cut = None
    for i,l in enumerate(lines):
        if "第二轮成功" in l:
            cut = i; break
    if cut is None:
        for i,l in enumerate(lines):
            if "2026-07-31" in l:
                cut = i; break
    if cut:
        round1 = "\n".join(lines[:cut])
        round2 = "\n".join(lines[cut:])
        (ARCH / "immortalwrt-overlay-round1-20260726.md").write_text(round1, encoding="utf-8")
        f.write_text(round2, encoding="utf-8")
        print(f"  Archived round1 ({len(round1.split(chr(10)))} lines) -> _archive/")
        print(f"  Kept round2+ ({len(round2.split(chr(10)))} lines) in place")
    else:
        print("  WARN: 找不到切分点，全量归档")
        mv("immortalwrt-overlay-expansion-20260726.md")
else:
    print("  SKIP 不存在")

print("\n③ nikki-part1.md (整文件归档)")
mv("nikki-part1.md")

print("\n④ openwrt-part1.md (只删扩容步骤废弃节)")
extract_section("openwrt-part1.md", "扩容步骤")

print("\n⑤ pve-installed-actual-state-20260816.md (删8/2 IP分配表)")
extract_section("pve-installed-actual-state-20260816.md", "8/2")

print("\n⑥ pve-dual-router-actual-plan-20260802.md (整文件归档)")
mv("pve-dual-router-actual-plan-20260802.md")

print("\n" + "=" * 60)
print("归档完成")
print("=" * 60)

# Summary
print(f"\n归档目录内容:")
for p in sorted(ARCH.glob("*")):
    print(f"  {p.name} ({p.stat().st_size}B)")
print(f"\n网管 SKILL.md: {(ROOT/'网管'/'SKILL.md').stat().st_size}B")
print(f"网管 refs: {len(list((ROOT/'网管'/'references').glob('*.md')))} 个")
print(f"网管 archived: {len(list(ARCH.glob('*.md')))} 个")
