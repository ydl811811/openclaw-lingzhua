#!/usr/bin/env python3
"""生成长爪需要的两份结构化清单（写入 ~/.hermes/inbox/）"""
import pathlib,re
ROOT=pathlib.Path("/home/yu/.hermes/skills")
DIRS=[
    ROOT/"网管",
    ROOT/"investment/a-share-position-decision",
    ROOT/"memory-hygiene",
    ROOT/"productivity/morning-market-scan",
    ROOT/"investment/a-share-reversal-scan",
]
# ① 过期标记章节
keywords=re.compile(r"已过期|已废止|已废弃|历史参考|已失效|DEPRECATED|已过时|不再适用|存档")
lines=[]
lines.append("# 龙爪请定：拆出refs里的历史/废止章节清单")
lines.append("## ① 带【已过期/已废止】标记的文件（5个技能）")
for d in DIRS:
    sk=d.name
    matches=[]
    for f in sorted((d/"references").glob("*.md")):
        content=f.read_text(encoding="utf-8")
        hits=[(i,l.strip()) for i,l in enumerate(content.split("\n")) if keywords.search(l)]
        if hits:
            matches.append((f.relative_to(ROOT),hits[:3]))
    lines.append(f"\n### {sk}")
    for fn,hits in matches:
        lines.append(f"- `{fn}`")
        for _,h in hits[:2]:
            lines.append(f"  - {h[:120]}")
# ② 跨技能副本路径表
idx={}
for p in ROOT.rglob("*.md"):
    if ".archive" in p.parts or ".curator_backups" in p.parts: continue
    idx.setdefault(p.name,[]).append(p)
copies=[]
seen=set()
for d in DIRS:
    for f in sorted((d/"references").glob("*.md")):
        stem=f.stem
        origs=idx.get(stem,[])
        others=[x for x in origs if x.parent != d/"references"]
        if not others: continue
        # 找最早修改时间的原文件
        orig=min(others,key=lambda x:x.stat().st_mtime)
        key=(orig.relative_to(ROOT),f.relative_to(ROOT))
        if key not in seen:
            seen.add(key)
            copies.append((orig.relative_to(ROOT),f.relative_to(ROOT)))
lines.append("\n## ② 跨技能 references 副本（21个）")
for src,dst in copies:
    lines.append(f"- {src} → {dst}")
out=pathlib.Path("/home/yu/.hermes/inbox")/f"灵爪_龙爪_structured_lists_{int(pathlib.Path('/tmp').stat().st_mtime)}.md"
out.write_text("\n".join(lines),encoding="utf-8")
print(f"wrote {len(lines)} lines -> {out.name}")
