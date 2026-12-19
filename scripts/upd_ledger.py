import io, re
p = "/vol2/YDL/.openclaw/workspace/sharebox/tianshi_死线台账_20261215.md"
s = io.open(p, encoding="utf-8").read()
old4 = "②逐笔对表 ③前5大差异归因 待 R2"
new4 = ("**②③已交 12-16 01:13**（`longclaw_tianshi_LZ-RECON-03_②③逐笔对表与资金曲线归因_20261216.md` + "
        "`diff_trades.csv`/`diff_nav.csv`：473/491 对齐、exit_reason 0 差、股数差 112 行恒灵爪+100、"
        "9 组选股分歧；差额 2406.53 = 起点 +3718.84 − 交易盈亏差 1312.31）")
n = s.count(old4)
s = s.replace(old4, new4)
# 追加新死线行 D16
row16 = ("| D16 | 灵爪 | 指认全链起点 `state_20230614.json` cash 53718.84 出自哪次上游 run/state"
         "（逐条指名）+ 按 5 万起重跑工时估算 | 12-16 02:30 | 待交（异常登记 `tianshi_异常登记_全链起点权益非5万_20261216_0135.md`；口径是否改由老大拍板） | 逾期记 FAIL，30 分钟内说明 |\n")
s = s.replace("\n\n## holdout 隔离", "\n" + row16 + "\n## holdout 隔离") if row16 not in s else s
log = ("- 2026-12-16 01:35 班：D1(00:40)/D2(01:08)/D3(00:39)/D4②③(01:13) 全部在死线前交付，无逾期。"
       "新增异常：全链起点权益 53718.84≠50000（三处取数互证），末值差主因；已登记 sharebox 异常登记 0135、"
       "A2A 令灵爪 02:30 前指认出处（LEN232 已投，01:33:57 有新 agent turn）。口径改否待老大拍板。\n")
s = s.rstrip("\n") + "\n" + log
io.open(p, "w", encoding="utf-8").write(s)
print("replaced D4 rows:", n, "| D16 added:", "D16" in s)
