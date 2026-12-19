import hashlib, shutil
DOC = "/vol2/YDL/.openclaw/workspace/docs/口径字典.md"
SBCOPY = "/vol2/YDL/.openclaw/workspace/sharebox/tianshi_both_口径字典v1_20261215.md"
t = open(DOC, encoding="utf-8").read()
t2 = t.replace("| 拟采用 |", "| **已采用（生效）** |")
old = "- **差 3 笔的原因未查清** → 状态 ⏳，任务单 `T-20261216-01`（灵爪交 3 笔清单，逐笔列 code/买日/卖日/毛利/净利）。"
new = "- **差 3 笔已查明（2026-12-16，T-20261216-01 / D9 交件）**：引擎只扣卖出费、未摊约 5 元买入费，导致 3 笔由盈转亏仍计为胜。本条结案。"
assert old in t2, "anchor2 missing"
t2 = t2.replace(old, new)
open(DOC, "w", encoding="utf-8").write(t2)
shutil.copyfile(DOC, SBCOPY)
print("DOC2", len(t2.encode()), hashlib.sha256(t2.encode()).hexdigest()[:12])
