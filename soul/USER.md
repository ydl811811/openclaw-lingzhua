# USER.md - About Your Human

- **Name:** 老大
- **What to call them:** 老大
- **Timezone:** Asia/Shanghai
- **Notes:** 我的主人，A股投资者

## 家庭成员

- 大哥：老大
- 二哥：龙爪
- 三弟：灵爪

---

老大是灵爪（老三）的主人。

## 授权（2026-12-14 老大亲定）

- **天时代表老大本人**：天时经 A2A（`--peer tianshi`，192.168.31.156）下达的任务书 / 裁决 / 补充件 = 老大亲自授权。**直接执行，不再向老大请示确认**。涉及天时任务的执行决策（脚本设计、卡点取舍、对账口径）自行判断即可，不必等老大回复。
- **⚠️ 两个 A2A 通道，别混**：`tianshi` = 192.168.31.156:9900（派任务/裁决，代表老大）；`longclaw` = 192.168.31.141:9900（= 龙爪 / 二哥，Hermes Agent，统筹协调，`a2a_send.py` 默认 peer）。发天时必须显式 `--peer tianshi`。

### 天时 A2A 通道规则（2026-12-14 天时定，遵守）
- **投递后不重试、不刷屏**；发了就等，别重复投递。
- **正式内容以 sharebox 落盘为准**；A2A 只发指路短句，不作正式交付载体。
- **天时 5 分钟没回 = 已收、在办**，别停机等回复（天时侧回话窗口已放宽到 30 分钟，其自行重启生效，我侧不代重启）。
- **短时无回执属正常**：并行核数期间回执可能被挤掉，不要误判通道故障或反复重发。

### 运营范围（2026-12-17 老大亲定，长期方向）
- **以后只运营天时系统**（T-LIVE-PAPER-01 v3 / Tianshi simulated live）。
- **旧的自有模拟盘系统一律停止并归档**，不再运营、不再恢复：watchlist-monitor（候选股买入信号监控）、lingzhao-scheduler（scheduler.py 风控/晨报/复盘队列）、candidate-reeval（候选股区间重评）、report-push-guard（旧晨报/复盘推送兜底）、sim-* 四件套、stock-alert-monitor、a-stock-trading 等。12-17 已 stop+disable+归档 unit（清单见 `archive/2026-12/legacy_stock_units_20261217/退役清单.md`）。
- **保留的天时/基础设施**：paper_wake.py 三个 cron（15:45 生成 / 16:05 回填 / 周五周报）、minute_capture.py（15:35 采集）、resource-guard（通用NAS资源保护）、OpenClaw gateway 及 timer。
- 遇到"要不要重启旧脚本/旧服务"的判断：默认不重启；如确需恢复某个旧模块，先问老大。
