#!/usr/bin/env python3
"""把单个超大 H3 块整体提取到 references/，主文件留一行指针。

用法：python3 extract_h3_to_ref.py <skill_dir> "<H3 标题包含串>" <out.md> "<新指针标题>"
"""
import pathlib
import sys

SKILL_DIR = pathlib.Path(sys.argv[1])
KEY = sys.argv[2]
OUT_NAME = sys.argv[3]
POINTER = sys.argv[4]

MAIN = SKILL_DIR / "SKILL.md"
REF_DIR = SKILL_DIR / "references"
REF_DIR.mkdir(parents=True, exist_ok=True)

lines = MAIN.read_text(encoding="utf-8").split("\n")
before = len("\n".join(lines))

# 定位 H3 块起止
start = None
for i, l in enumerate(lines):
    if l.startswith("### ") and KEY in l:
        start = i
        break
if start is None:
    print("NOT_FOUND"); sys.exit(1)

# 结束 = 下一个同级或更高级标题
end = len(lines)
for i in range(start + 1, len(lines)):
    if lines[i].startswith("## "):
        end = i
        break

block = lines[start:end]
size = len("\n".join(block))

out = ["# " + block[0].lstrip("#").strip(), "",
       "> 本文件由 `extract_h3_to_ref.py` 从 SKILL.md 提取（2026-11-20）。",
       f"> 读取方式：`skill_view(\"<skill-name>\", file_path='references/{OUT_NAME}')`。", ""]
out.extend(block[1:])
p = REF_DIR / OUT_NAME
p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")

replacement = [
    f"### {POINTER}",
    "",
    f"> 📄 本条完整内容（{size:,} 字符）已拆到 `references/{OUT_NAME}`，**按需读取**：",
    f"> `skill_view(\"<skill-name>\", file_path='references/{OUT_NAME}')`",
    "",
]
new_lines = lines[:start] + replacement + lines[end:]
MAIN.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")
after = len("\n".join(new_lines))

print(f"提取 {size:,} chars -> references/{OUT_NAME} ({p.stat().st_size} bytes)")
print(f"主文件 {before:,} -> {after:,} chars  (-{(before-after)/before*100:.1f}%)")
