import hashlib, os
SB = "/vol2/YDL/.openclaw/workspace/sharebox"
REG = SB + "/tianshi_裁决登记簿_唯一发号处_20261216.md"
F27 = SB + "/tianshi_both_两线_裁决-20261216-027_成绩单起点5万定案_20261216_1910.md"

raw = open(F27, "rb").read()
sha12 = hashlib.sha256(raw).hexdigest()[:12]
reg = open(REG, encoding="utf-8").read()
if "追加登记 2026-12-16 19:10" in reg:
    print("SKIP already appended")
else:
    block = ("\n## 追加登记 2026-12-16 19:10（主控·非老大拍板项）\n\n"
             "| 裁决-20261216-027（旧号 27） | both | 19:10 | 全链起点定 **50000.00**"
             "（53718.84 判「执行偏离裁决 20」，非口径变更，旧 chain 封存）；胜率对外口径定 **45.58%**"
             "（扣全成本；46.41 / 50.55 降为内部对照）；E-EXEC-01 不单独立项、并入 D12 SOP 偏差归因 "
             "| `" + os.path.basename(F27) + "`（" + str(len(raw)) + "B） | `" + sha12
             + "` | 生效（内部口径+派单，不含实盘放行） |\n")
    tail = "\n- 下一次可用号：**裁决第028号**（新式 裁决-20261216-028）。\n"
    keep = [l for l in reg.splitlines() if "下一次可用号" not in l]
    new = "\n".join(keep).rstrip() + "\n" + block + tail
    open(REG, "w", encoding="utf-8").write(new)
    print("REG_APPENDED", len(new.encode()), hashlib.sha256(new.encode()).hexdigest()[:12])
txt = open(REG, encoding="utf-8").read()
print("HAS027", "旧号 27" in txt, "HAS028", "裁决第028号" in txt)
