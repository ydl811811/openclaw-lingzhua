import hashlib, io, os
SB = "/vol2/YDL/.openclaw/workspace/sharebox"
REG = os.path.join(SB, "tianshi_裁决登记簿_唯一发号处_20261216.md")
new = os.path.join(SB, "tianshi_both_裁决-20261215-023_规范化方案对账与制度落地_20261215_2358.md")
h = hashlib.sha256(open(new, "rb").read()).hexdigest()[:12]
size = os.path.getsize(new)
lines = [
    "",
    "## 编号格式变更（裁决-20261215-023，2026-12-15 23:58）",
    "",
    "- 自 023 起改用老大方案指定格式 **`裁决-YYYYMMDD-NNN`**；NNN 仍为**全局三位流水**（不按日重置，比日递增更严）；旧号 `裁决第NNN号` 作别名保留，006–022 不重发。",
    "- 自 023 起每条裁决须齐八字段：编号 / 日期时间 / 议题 / 提案方 / 审查意见 / 裁决内容 / 签名 / 效力范围（见 `docs/账本规则.md`）。",
    "",
    "| 裁决-YYYYMMDD-NNN | 旧号 | 出具时间 | 事由 | sha 前12 |",
    "|---|---|---|---|---|",
    f"| 裁决-20261215-023 | 第23号 | 12-15 23:58 | 规范化方案 v1.0 逐条对账 + 制度落地（账本规则/口径字典/数据字典/任务单/会议）| `{h}` |",
    "",
    "制度件（2026-12-15 23:58 落 `docs/`，同步 sharebox）：账本规则.md `4665db1181caebc2`、口径字典.md `1adef5f35b46a677`、数据字典.md `6c4a02bd457553ae`、任务单.md `f1e383d4fc9c32b8`、会议与审查.md `b8dc0cd977cfed5d`。",
    "",
    "## 存量标注（2026-12-15 落实，**不改文件名**——改名会断已发出的收执/回执引用，改为在此登记并声明效力）",
    "",
    "| 文件 | 原号 | 效力标注 |",
    "|---|---|---|",
    "| `tianshi_lingzhua_LZ-LIVE-01_裁决第8号_对账不通过_20261214_2305.md` | 裁决第8号 | **保留为正式 8 号**（较早件） |",
    "| `tianshi_lingzhua_LZ-LIVE-01_裁决第8号_对账归因与验收口径_20261214_232423.md` | 裁决第8号 | **重复号，REF_ 参考件**，效力依附 2305 号，不入序列 |",
    "| `tianshi_longclaw_LZ-RECON-01_裁定第2号_同意分流加逐票行数比对_丢失按停牌_北交所区间_台账v2复核通过_20261215_0055.md` | 裁定第2号 | 旧式「裁定」，**非裁决序列**，仅登记为外部/过程输入 |",
    "| `tianshi_longclaw_LZ-RECON-01_裁定第3号_三栏口径以补充第1号为准_异常行单列_两外推数均作废_20261215_0110.md` | 裁定第3号 | 同上；口径内容已被裁决 12/17 与口径字典 v1 吸收 |",
    "",
    "—— 天时 2026-12-15 23:58",
]
with io.open(REG, "a", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
print("REG_SHA", hashlib.sha256(open(REG, "rb").read()).hexdigest()[:12], os.path.getsize(REG))
print("NEW", size, h)
