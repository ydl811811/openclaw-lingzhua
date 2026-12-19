import json, hashlib, io, os, sys
SB = "/vol2/YDL/.openclaw/workspace/sharebox"
REG = SB + "/tianshi_裁决登记簿_唯一发号处_20261216.md"
LED = SB + "/tianshi_死线台账_20261215.md"
F27 = SB + "/tianshi_both_两线_裁决-20261216-027_成绩单起点5万定案_20261216_1910.md"

raw = open(F27, "rb").read()
sha12 = hashlib.sha256(raw).hexdigest()[:12]
reg = open(REG, encoding="utf-8").read()
if "裁决-20261216-027" in reg:
    print("SKIP registry already has 027")
else:
    block = """
## 追加登记 2026-12-16 19:10（主控·非老大拍板项）

| 裁决-20261216-027（旧号 27） | both | 19:10 | 全链起点定 **50000.00**（53718.84 判「执行偏离裁决 20」，非口径变更，旧 chain 封存）；胜率对外口径定 **45.58%**（扣全成本，46.41/50.55 降为内部对照）；E-EXEC-01 不单独立项、并入 D12 SOP 偏差归因 | `%s`（%dB） | `%s` | 生效（内部口径+派单，不含实盘放行） |
""" % (os.path.basename(F27), len(raw), sha12)
    tail = "\n- 下一次可用号：**裁决第028号**（新式 裁决-20261216-028）。\n"
    # 去掉旧的下一次可用号行再重写
    lines = reg.splitlines()
    keep = [l for l in lines if "下一次可用号" not in l]
    new = "\n".join(keep).rstrip() + "\n" + block + tail
    open(REG, "w", encoding="utf-8").write(new)
    print("REG_APPENDED", len(new.encode()), hashlib.sha256(new.encode()).hexdigest()[:12])

led = open(LED, encoding="utf-8").read()
if "D20" in led:
    print("SKIP ledger has D20")
else:
    add = """
## 追加 2026-12-16 19:10（裁决-20261216-027 派单）

| D20 | 灵爪 | 以 50000.00 起跑重跑 20230614→20231229，产三件套；旧 `chain/` 改名 `chain_start53718_deprecated_20261216/` 封存 | 12-16 21:30 | 待交 | 首日权益必须 = 50000.00；四指纹不动 |
| D21 | 龙爪 | 收灵爪新三件后独立对表（逐笔+资金曲线+差异前 5） | 12-17 20:00 | 待交 | 禁自行改口径、禁碰 ≥20241202 |
"""
    open(LED, "a", encoding="utf-8").write(add)
    print("LEDGER_APPENDED", len(add))
print("SHA12", sha12)
