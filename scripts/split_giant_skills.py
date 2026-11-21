#!/usr/bin/env python3
"""拆分巨型 SKILL.md：把大章节搬到 references/，主文件只留索引。

2026-11-20 灵爪为解决龙爪「会话被 skill_view 撑爆」问题：
  skill_view 一次返回整个 SKILL.md（a-share-position-decision 达 163KB / 8.7 万字符），
  反复读取把会话上下文推到 117K+ tokens，一天压缩 29 次、耗时 52 分钟。
  改用 Hermes 原生 progressive disclosure：主文件留目录 + 速查，
  详细章节拆到 references/，需要时 skill_view(name, file_path) 按需读。

用法：python3 split_giant_skills.py <skill_dir> <section_regex> <out_prefix>
"""
import pathlib
import re
import sys

SKILL_DIR = pathlib.Path(sys.argv[1])
SECTION_RE = re.compile(sys.argv[2])
OUT_PREFIX = sys.argv[3]          # 例如 pitfalls
MAIN = SKILL_DIR / "SKILL.md"
REF_DIR = SKILL_DIR / "references"
REF_DIR.mkdir(parents=True, exist_ok=True)

# 分组：(引用文件名, 组标题, H3 标题前缀列表)
GROUPS = [
    ("iron-rules-0x.md", "铁律 0.x：30 秒回答 / 费率 / TP 加仓 / 条件单 / 清仓 / 观察期",
     ["铁律 0.1", "铁律 0.2", "铁律 0.3", "铁律 0.4", "铁律 0.5",
      "铁律 0.6", "铁律 0.7", "铁律 0.8", "铁律 0.9", "铁律 0.10", "9.5 ⚠️ 用户问"]),
    ("pitfalls-01-to-07.md", "陷阱 1-7：MA20 偏离 / 温和放量 / TP 动态跟踪 / 情绪驳回 / 剧本 ABC / 分批 / 盘口 / 数据源偏差",
     ["1. MA20", "2. 「温和放量", "3. 触 TP", "4. 「该不该走」", "4.5 ", "4.6 ", "4.7 ",
      "5. 「分批走」", "6. 五档比", "7. API 数据"]),
    ("pitfalls-08-to-88.md", "陷阱 8-8.8：不敢追 / 涨停开板 / 分析师瘫痪 / 实测数字 / 数据源 / 规则僵化 / 纠正后重做",
     ["8. \"涨上去了", "8.6 ⚠️", "8.5 ⚠️", "9.0 ⚠️", "9. 数据源", "8.7 ⚠️", "8.8 ⚠️"]),
    ("pitfalls-89-to-815.md", "陷阱 8.9-8.15：买点与 R/R / T+1 锁定 / 反向信号 / 挂单存在性 / 多档 TP / 补偿机制 / 多源预判 / 封单派发",
     ["8.9 ⚠️", "8.10 ⚠️", "8.11 ⚠️", "8.12 ⚠️", "8.13 ⚠️", "8.14 ⚠️", "8.15 ⚠️"]),
    ("pitfalls-9x.md", "陷阱 9.x：数字纪律 / 资金份数 / 实测先于推测 / 条件单替代机制",
     ["9.7 ⚠️", "9.7.1 ⚠️", "9.8 ⚠️", "9.6 ⚠️"]),
]

text = MAIN.read_text(encoding="utf-8")
lines = text.split("\n")
before = len(text)

# ---- 定位目标 H2 章节 ----
h2 = [(i, l) for i, l in enumerate(lines) if l.startswith("## ")]
target = None
for k, (i, l) in enumerate(h2):
    if SECTION_RE.search(l):
        end = h2[k + 1][0] if k + 1 < len(h2) else len(lines)
        target = (i, end, l)
        break
if not target:
    print("NO_MATCH"); sys.exit(1)

t_start, t_end, t_title = target
body = lines[t_start:t_end]

# ---- 按 H3 切块 ----
h3_idx = [i for i, l in enumerate(body) if l.startswith("### ")]
if not h3_idx:
    print("NO_H3"); sys.exit(1)

blocks = []            # (head_line, [lines])
for k, s in enumerate(h3_idx):
    e = h3_idx[k + 1] if k + 1 < len(h3_idx) else len(body)
    blocks.append((body[s], body[s:e]))

# H2 头部（标题 + 到首个 H3 之前的内容）
h2_head = body[:h3_idx[0]]

# ---- 分组 ----
assigned = {}          # group_index -> [(head, blk)]
report = []
for gi, (gfile, gtitle, prefixes) in enumerate(GROUPS):
    sel = []
    for h, b in blocks:
        # 用剥离 "### " 后的标题正文做匹配，避免 "### ⚡ 铁律 0.1" 匹配不上 "铁律 0.1"
        ht = h.lstrip("#").strip() if h else ""
        # 去掉装饰性前缀（⚡ / 🆕 / 📄 等 emoji），再匹配
        ht = re.sub(r"^[\U0001F300-\U0001FAFF\u2600-\u27BF\ufe0f\s]+", "", ht)
        if ht and any(ht.startswith(p) for p in prefixes):
            sel.append((h, b))
    if not sel:
        continue
    assigned[gi] = sel
    p = REF_DIR / gfile
    out = [f"# {gtitle}", "",
           "> 本文件由 `split_giant_skills.py` 从 SKILL.md 拆分生成（2026-11-20）。",
           f"> 读取方式：`skill_view(\"<skill-name>\", file_path='references/{gfile}')`。", ""]
    for h, blk in sel:
        out.append(h)
        out.append("")
        out.extend(blk)
        out.append("")
    p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    report.append((gfile, gtitle, len(sel), p.stat().st_size))

used_heads = {h for sel in assigned.values() for h, _ in sel}
rest = [(h, b) for h, b in blocks if h not in used_heads]
if rest:
    gfile = f"{OUT_PREFIX}-others.md"
    p = REF_DIR / gfile
    out = [f"# {OUT_PREFIX} 其余条目", "",
           "> 本文件由 `split_giant_skills.py` 从 SKILL.md 拆分生成（2026-11-20）。", ""]
    for h, blk in rest:
        out.append(h)
        out.append("")
        out.extend(blk)
        out.append("")
    p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    report.append((gfile, "其余条目", len(rest), p.stat().st_size))

# ---- 重建主文件：H2 头部 + 索引 ----
new_body = list(h2_head)
new_body.append("> ⚠️ 本章条目较多，已按主题拆分到 `references/`，**按需读取**（避免一次性灌爆上下文）：")
new_body.append("")
for gfile, gtitle, n, _sz in report:
    new_body.append(f"- **{gtitle}**（{n} 条）→ `references/{gfile}`")
new_body.append("")
new_body.append("> 只想快速判断时，直接看下面各章要点；需要细节再按上面路径取。")
new_body.append("")

new_lines = lines[:t_start] + new_body + lines[t_end:]
MAIN.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")
after = len(MAIN.read_text(encoding="utf-8"))

print("=== 拆分完成 ===")
for gfile, gtitle, n, sz in report:
    print(f"  references/{gfile:<26} {n:>3} 条  {sz:>7} bytes")
print(f"主文件 {before:>7} -> {after:>7} chars  （-{(before-after)/before*100:.1f}%）")
print(f"技能目录总字节: {sum(p.stat().st_size for p in REF_DIR.glob('*.md'))} bytes in references/")
