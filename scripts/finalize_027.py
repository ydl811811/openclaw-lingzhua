import hashlib, os, shutil
DOC = "/vol2/YDL/.openclaw/workspace/docs/口径字典.md"
SB = "/vol2/YDL/.openclaw/workspace/sharebox"
SBCOPY = SB + "/tianshi_both_口径字典v1_20261215.md"
REG = SB + "/tianshi_裁决登记簿_唯一发号处_20261216.md"

lines = open(DOC, encoding="utf-8").read().splitlines()
out, done, i = [], False, 0
while i < len(lines):
    l = lines[i]
    if l.startswith("## 3. 胜率"):
        out.append("## 3. 胜率（已定：对外 45.58%，裁决-20261216-027，老大 2026-12-16 追认）")
        i += 1
        continue
    if l.startswith("- 在本条定案前"):
        out.append("- **生效口径（2026-12-16 起）**：对外表述只用 **45.58%**（扣全成本，362 笔），定义为 **净利 > 0 的已平仓笔数 ÷ 已平仓笔数**；未平仓不计入分母（分母单列\"持仓中 N 笔\"）。")
        out.append("- 内部对照值：**46.41%**（引擎口径，仅扣卖出费、未摊约 5 元买入费）、**50.55%**（毛利口径，零成本）。出报告引用时必须注明\"口径：引擎/毛利，不可与 45.58% 混用\"。")
        out.append("- 差 3 笔成因已查清并入账（T-20261216-01 / D9）：买入费未摊销导致 3 笔由盈转亏被计入胜。本条结案，\"口径未定\"标记撤销。")
        done = True
        # 跳过旧的「定案后生效口径拟为」那一行
        if i + 1 < len(lines) and lines[i + 1].startswith("- 定案后生效口径拟为"):
            i += 2
        else:
            i += 1
        continue
    out.append(l)
    i += 1
assert done, "anchor not found"
txt = "\n".join(out) + "\n"
txt = txt.replace("| 2026-12-15 | v1.0 | 建立；胜率标\"口径未定\"；仓位三口径定生效版本 | 裁决-20261215-023 |",
                  "| 2026-12-15 | v1.0 | 建立；胜率标\"口径未定\"；仓位三口径定生效版本 | 裁决-20261215-023 |\n"
                  "| 2026-12-16 | v1.1 | 胜率定 45.58%（扣全成本）；46.41/50.55 降为内部对照；撤销\"口径未定\" | 裁决-20261216-027 + 老大追认 |")
open(DOC, "w", encoding="utf-8").write(txt)
sha = hashlib.sha256(txt.encode()).hexdigest()
print("DOC_NEW", len(txt.encode()), sha[:12])
shutil.copyfile(DOC, SBCOPY)
print("SB_COPY_SYNC", os.path.getsize(SBCOPY), hashlib.sha256(open(SBCOPY, "rb").read()).hexdigest()[:12])

# 登记簿追认记录
reg = open(REG, encoding="utf-8").read()
if "老大追认裁决-20261216-027" in reg:
    print("SKIP reg")
else:
    block = ("\n## 追认登记 2026-12-16 19:15（老大口头追认）\n\n"
             "- 老大原话：**「听你的」** → 追认 **裁决-20261216-027** 三项：①全链起点定 50000.00（53718.84 判执行偏离、旧 chain 封存）；②胜率对外口径 45.58%；③E-EXEC-01 不单独立项、并入 D12 SOP。\n"
             "- 效力变更：027 由「主控代裁·可争议」升为 **老大追认·生效**；口径字典同步改 v1.1（sha `" + sha[:12] + "`）。\n"
             "- 重跑进度：19:12 已到 31/135（首日权益 50000.0 已核），预计 19:40 前收口；D20 死线 21:30 不变。\n")
    keep = [l for l in reg.splitlines() if "下一次可用号" not in l]
    new = "\n".join(keep).rstrip() + "\n" + block + "\n- 下一次可用号：**裁决第029号**（新式 裁决-20261216-029）。\n"
    open(REG, "w", encoding="utf-8").write(new)
    print("REG_APPENDED", len(new.encode()), hashlib.sha256(new.encode()).hexdigest()[:12])
