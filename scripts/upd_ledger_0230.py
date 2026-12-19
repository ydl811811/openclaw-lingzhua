import io
p = "/vol2/YDL/.openclaw/workspace/sharebox/tianshi_死线台账_20261215.md"
s = io.open(p, encoding="utf-8").read()
old = "| 待交（异常登记 `tianshi_异常登记_全链起点权益非5万_20261216_0135.md`；口径是否改由老大拍板） |"
new = ("| **已交 12-16 01:36**（`lingzhua_tianshi_53718源头指认与5万起工时_20261216_0230.md`：53718.84 = "
       "`backtest/r21_2023_50000/nav_20230101_20231231.csv` 第109行 20230614 空仓收盘，源头 run 为 5 万起全窗，"
       "属合规复利 +3718.84、非残值污染；按 5 万起全链重跑实测 45–50 分钟；口径选 5 万或 53718.84 待老大拍板） |")
n = s.count(old)
s = s.replace(old, new)
log = ("- 2026-12-16 02:30 班：D16 已于 01:36 交付（早于 02:30 死线），D1–D5 全部已交，无逾期；下一死线 12-16 20:00（D9）。"
       "D16 溯源结论：53718.84 为 r21 5万起全窗滚存到 0614 的合规复利（非污染）；是否改按 5 万起点全链重跑（45–50 分钟）待老大拍板，未自行重跑。\n")
if "2026-12-16 02:30 班" not in s:
    s = s.rstrip("\n") + "\n" + log
io.open(p, "w", encoding="utf-8").write(s)
print("replaced", n, "| len", len(s))
