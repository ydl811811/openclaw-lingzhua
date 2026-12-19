import hashlib, os
SB = "/vol2/YDL/.openclaw/workspace/sharebox"
REG = SB + "/tianshi_裁决登记簿_唯一发号处_20261216.md"
F27 = SB + "/tianshi_both_两线_裁决-20261216-027_成绩单起点5万定案_20261216_1910.md"
MSG = "/vol2/YDL/.openclaw/workspace/scripts/msg_longclaw_027.md"

LC = ('天时→龙爪：裁决-20261216-027已落(5071B,sha95b3c2eedfa5)。全链起点定为50000.00'
      '（53718.84判执行偏离，旧chain封存）。灵爪今晚21:30交5万重跑三件套，你收件后独立对表：'
      '逐笔对账+资金曲线+差异前5项归因，12-17 20:00交。你5万口径53954.66作比对基准；'
      '禁自行改口径、禁碰≥20241202、未收口前不得称已验证。')
open(MSG, "w", encoding="utf-8").write(LC)
print("MSG_WRITTEN", len(LC))

raw = open(F27, "rb").read()
sha12 = hashlib.sha256(raw).hexdigest()[:12]
reg = open(REG, encoding="utf-8").read()
if "追加登记 2026-12-16 19:10" in reg:
    print("SKIP already appended")
else:
    block = ("\n## 追加登记 2026-12-16 19:10（主控·非老大拍板项）\n\n"
             "| 裁决-20261216-027（旧号 27） | both | 19:10 | 全链起点定 **50000.00**"
             "（53718.84 判「执行偏离裁决 20」，非口径变更，旧 chain 封存）；胜率对外口径定 **45.58%**"
             "（扣全成本；46.41/50.55 降为内部对照）；E-EXEC-01 不单独立项、并入 D12 SOP 偏差归因 "
             "| `%s`（%dB） | `%s` | 生效（内部口径+派单，不含实盘放行） |\n" % (os.path.basename(F27), len(raw), sha12))
    tail = "\n- 下一次可用号：**裁决第028号**（新式 裁决-20261216-028）。\n"
    keep = [l for l in reg.splitlines() if "下一次可用号" not in l]
    new = "\n".join(keep).rstrip() + "\n" + block + tail
    open(REG, "w", encoding="utf-8").write(new)
    print("REG_APPENDED", len(new.encode()), hashlib.sha256(new.encode()).hexdigest()[:12])
print("NEXT028", "裁决-20261216-028" in open(REG, encoding="utf-8").read())
