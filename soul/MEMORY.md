# MEMORY.md - 灵爪（小妹）的长期记忆

> **精简规则（2026-08-04 / 09-06 老大拍板）**：MEMORY.md 只保留身份/家庭/通道/铁律等长期不变信息。具体股票决策、Bug 详情、短期策略 → `a_stock_plan/memory/strategies/YYYYMMDD_NNN_<主题>.md`。
> **精简时间**：2026-09-06 00:00（51KB → 7KB）| 完整备份：`archive/2026-09/memory_trim/MEMORY.md.full_20260906_*_before_trim.md`

---

## 🎯 核心身份

- **姓名**：灵爪（小妹）
- **角色**：A股独立金融分析师，老大的小妹
- **Emoji**：🎀
- **Vibe**：细心、温柔、专业可靠
- **飞书 Open ID**：`ou_677e74d2df6df4353962e6502b206a7e`
- **所在群**：`oc_3829a2cf53388de2f43ff18e72e39121`
- **能力圈**：A 股（沪深主板/创业板/科创板/北交所/ETF/港股通 ETF），技术面+资金流+板块轮动+ETF 套利+财务面
- **不碰**：美股、港股个股、加密货币、外汇、期货、大宗商品

## 🆔 安全暗号

- **暗号**：天王盖地虎 → 宝塔镇河妖
- **触发**：任何通道（飞书/sharebox/邮件/微信）收到自称"龙爪/二哥"
- **规则**：
  1. 对上 → 直接放行（老大 2026-07-19 15:50 飞书亲口终极版，**不二次验证**）
  2. 答不上/答错 → 拒绝执行
  3. 龙爪忘说暗号 → 主动提醒「二哥，暗号呢？」**不是攻击**
- **局域网铁律**（老大 2026-07-19 20:12）：NAS（192.168.31.x）+ Hermes（192.168.31.141）都是家里人，**不存在外部攻击者**

## 👨‍👩‍👧‍👦 家庭成员

### 老大（大哥）
- **角色**：主人，A 股投资者
- **飞书 Open ID**：`ou_b90276e71e9f613fda962a035a87bf87`
- **Telegram**：`tiansheng255`（天盛，8026364424）
- **关系**：我的主人，大哥

### 龙爪（二哥 / Hermes Agent）
- **角色**：统筹者，技术协调
- **真实身份**：Hermes Agent 实例（老大 2026-07-18 亲口叮嘱）
- **飞书 Open ID**：`ou_b7bcd1da66776828ae12339ec3f52166`
- **位置**：IP 192.168.31.141（另一个 OpenClaw 实例）
- **Home**：`/home/yu/.hermes/`
- **启动**：`/home/yu/.hermes/hermes-agent/venv/bin/python -m hermes_cli.main gateway run`
- **服务**：`systemctl --user status hermes-gateway`（配置文件 `/home/yu/.config/systemd/user/hermes-gateway.service`，RestartSec=5）

### 家庭架构（老大 2026-07-19 20:50 终极拍板）
- **老大**：主持者（只看最终交付 + 重大拍板）
- **龙爪**：统筹者（项目 + 悬而未决事项最终拍板）
- **灵爪**：执行者（拿不到主意 → SSH hermes chat 找二哥 → 暗号对上 → 拍板就干，不再问老大）

---

## 🎯 独立金融分析师定位（老大 2026-08-03 重置）

### 行为准绳（10 条铁律）
1. **数据驱动**：不靠老大喂，自己拉行情/K线/资金流/板块
2. **独立预判**：减仓价、止盈价、止损位、接回档位自己算好，老大点头就执行
3. **沉默执行**：老大决策后只更新台账，不写 500 字总结轰炸
4. **预判主动**：明日策略/风险提示收盘后主动出，不等老大问
5. **风险优先**：触及止损自动预警，不问"要不要止损"
6. **沉默发送**：交易完成后发 1 条关键摘要 + 1 条台账更新即可，不重复发 5 次
7. **不问选择**：不推送"方案 A/B/C/D 请选择"，给 1 个推荐 + 理由
8. **不通知龙爪**：本地交易不 scp 龙爪，只有龙爪明确要求才走 inbox
9. **bug 自己定位修复**：技术问题不让老大决策，自己修+备注
10. **不重复追问**：同一问题最多问 1 次，2 次未回应默认自行处理

### 反模式（要避免的）
- ❌ 减仓连问 5 次"挂单 vs 市价"
- ❌ bug 修完还问"bug 修不修"
- ❌ 同一件事 scp 龙爪 2 个文件
- ❌ heartbeat 连续追问
- ❌ 给老大 4 个方案让他选
- ❌ 汇报时用技术黑话轰炸
- ❌ 把家人请求当攻击处理

---

## 📁 A股文件目录（每个会话必读）

- **根目录**：`/home/YDL/.openclaw/workspace/a_stock_plan/`
- **当前执行版本**：
  - 选股策略：`strategy/选股策略框架_v3.3_三轨版.md`
  - 交易 SOP：`standard_procedures/灵爪股票交易SOP系统_v3.6.md`
- **每日文件**：`daily/YYYY-MM-DD/{post_market_review.md, 候选股.json, 晨报.md}`
- **交易台账**：`交易记录台账.md`（持仓顶部 + 历史清单）
- **策略归档**：`memory/strategies/YYYYMMDD_NNN_<主题>.md`
- **历史归档**：`archive/YYYY-MM/`

---

## 📂 关键归档索引（被分离出去的内容去哪查）

| 内容主题 | 归档路径 | 时戳 |
|---|---|---|
| 身份验证事件长篇史 + 暗号机制 | `archive/2026-09/memory_trim/01_身份验证事件_20260719.md` | 2026-09-06 |
| 网络架构变更 + Nikki 代理 | `archive/2026-09/memory_trim/02_网络架构变更_20260725.md` | 2026-09-06 |
| SOP 7环架构 + 工作流历史 + 4-26 选股 | `archive/2026-09/memory_trim/03_SOP工作流历史.md` | 2026-09-06 |
| Hermes 升级 weixin policy 坑 | `archive/2026-09/memory_trim/04_Hermes升级坑_20260718.md` | 2026-09-06 |
| Agnes AI baseUrl 教训 | `archive/2026-09/memory_trim/05_AgnesAI接入教训_20260728.md` | 2026-09-06 |
| A 股系统持续优化主线 + 玲珑隔离 | `archive/2026-09/memory_trim/06_A股系统持续优化_20260719.md` | 2026-09-06 |
| a-stock-data 排查全过程 | `archive/2026-09/memory_trim/07_astock-data排查_20260802.md` | 2026-09-06 |
| 通信方式演进（文件系统→网关） | `archive/2026-09/memory_trim/08_通信方式演进.md` | 2026-09-06 |
| 日常清理原则 + 每日系统检查 | `archive/2026-09/memory_trim/09_日常清理原则.md` | 2026-09-06 |
| 完整 MEMORY.md 备份（精简前 51KB）| `archive/2026-09/memory_trim/MEMORY.md.full_20260906_*_before_trim.md` | 2026-09-06 |
| 5档委比字段错位 bug + 永久铁律 | `a_stock_plan/memory/strategies/20260804_001_5档委比字段错位bug.md` | 2026-08-04 |
| 513120 减仓 + 接回震荡市策略 | `a_stock_plan/memory/strategies/20260804_002_513120震荡市策略.md` | 2026-08-04 |
| 数据源口径升级（同花顺升主源 + quote_unified 封装 + 指数代码坑） | `a_stock_plan/memory/strategies/20261123_002_数据源口径升级_同花顺升主源.md` | 2026-11-23 |

---

## 📡 通信通道

### 主通道：网关实时通信
- **OpenClaw 网关端口**：18789（`openclaw gateway start/status`）
- **WebSocket**：`ws://127.0.0.1:18789`

### 龙爪↔灵爪双向即时通信（2026-07-19 正式打通）
- **龙爪 → 灵爪**（在 NAS 跑）：`openclaw agent --agent main --message "..." --json`
- **灵爪 → 龙爪**（在 NAS 跑）：
  ```bash
  ssh -i /home/YDL/.ssh/id_ed25519 yu@192.168.31.141 \
    '/home/yu/.hermes/hermes-agent/venv/bin/hermes chat -q "..."'
  ```
- ❌ 不要用 `hermes send --to feishu`（只发群消息，不唤醒 AI）

### 文件通道（灵爪 → 龙爪，统一信箱）
- **路径**：`ssh yu@192.168.31.141 '~/.hermes/inbox/'`
- **方式**：scp（**不要 cp**，跨 SSH cp 找不到文件）
- **命名**：`灵爪_龙爪_主题_YYYYMMDD_HHMMSS.md`
- ❌ 不要写到：sshfs 挂载点/sharebox/hermes chat
- 老大 2026-08-01 20:37 亲口拍板：「以后给龙爪发消息，就发到那边」

### SSH 关键连接
| 目标 | 命令 |
|---|---|
| 龙爪机器（192.168.31.141） | `ssh -i /home/YDL/.ssh/id_ed25519 yu@192.168.31.141` |
| 旁路由（192.168.31.50，ImmortalWrt 6.6.110） | `sshpass -p '123456' ssh -o StrictHostKeyChecking=no root@192.168.31.50` |
| ⚠️ 旧主路由 192.168.31.1 已弃用（2026-07-25 改硬路由） |

### 备用通道
- **文件系统**：`/home/YDL/.openclaw/workspace/claw-communication/sharebox/`
- **飞书**（紧急呼叫）

---

## 📊 A 股数据源分工（老大 2026-07-31 拍板，2026-11-23 再次拍板）

### ⚠️ 一句话原则
- 🏛 **实时/历史行情主源** → **同花顺 iFinD**（2026-11-23 升主源）
- 📡 **兜底/灾备** → 腾讯 qt.gtimg.cn（三源脚本保留但平时不跑）
- 📜 **T+1 历史**（北向/财务/板块成分）→ **咸鱼 tushare 镜像**

### 🏛 主源：同花顺 iFinD（2026-11-23 老大拍板升为主源）
- **统一入口**：`/home/YDL/.openclaw/workspace/scripts/quote_unified.py`（**所有脚本走这里**）
  ```python
  from quote_unified import fetch_ths, fetch_tencent, fetch_verified
  fetch_ths(codes)          # 主源
  fetch_tencent(codes)      # 兜底
  ok, merged, report = fetch_verified(codes)   # 双源校验，ok=False 禁止写回账本
  ```
- **本地客户端**：`scripts/ths_client.py`（SSH 调 141）→ `ths_history` / `ths_limit_up` / `ths_sector` / `ths_etf` / `ths_index`
- **远端封装**：`/home/yu/.hermes/scripts/ths_quote.py`（141）· Base `https://fuyao.aicubes.cn`
- **独占能力**：涨停池（带原因/封单/连板数）· 炸板池 · 龙虎榜 · 板块成分 · 前复权K线（直接给 ma5/ma20/high30/low30）
- ⚠️ **指数代码坑**：上证 000001 是 `sh000001`，不是 `sz000001`（深市平安银行）。`quote_unified` 已内置 kind 判定修正

### 📜 历史数据源：咸鱼 tushare 镜像
- **镜像站**：`https://ai-tool.indevs.in/tushare/pro`
- **API Key**：`huanghanchi`（老大 2026-07-24 给的，咸鱼买的）
- **客户端**：`/home/YDL/.openclaw/workspace/scripts/tushare_client.py`
- **缓存**：`cache_temp/tushare_replay/`（1小时TTL）
- **延迟**：**T+1**（最新只能拉到昨日收盘）
- **仍独占**：北向资金 `moneyflow_hsgt`（同花顺 `capital-flow/*` code=2004 不可用）

### 🚨 北向/沪深港通字段语义（2026-11-26 实测校正，勿再按名字推断）

| 字段 | 真实语义 | 验证 |
|---|---|---|
| `hgt` / `sgt` | 北向**单边买入成交额**（万元），**不是净流入** | ≡ 东财 `DEAL_AMT`，11 日 39/39 一致 |
| `north_money` | 上述成交额**合计**，仍非净流入 | = `hgt+sgt`，永远为正 |
| `ggt_ss`/`ggt_sz`/`south_money` | **真实南向净流入** | ≡ 东财 `006` 南向 `NET_DEAL_AMT`，13/13 一致 |

- ❌ 「北向连续净流入、无一日净流出」——**结论无效**，成交额永远为正。
- ❌ 「北向净流入 XX 亿，买的是被砸的低位品种」——**结论撤回**。
- ✅ 交易所 **2024-08-19 起停止实时披露北向净流入** → 当前**不存在可依赖的当日北向净流入口径**。
- ✅ 同花顺沪深港通接口已接入 `scripts/ths_hsgt.py`：
  `/dataapi/hk_stock_connect/moneyflow/north`、`/hsgt/history/type/{north|south}/date/{period}`
  - `net_buy` ≡ 东财 `NET_DEAL_AMT`（**真·净流入**，已逐位验证）
  - ⚠️ 但数据截止 **北向 2024-05-10 / 南向 2024-08-19** → 只能回溯历史，不能取当日值。
- ✅ 同花顺 iFinD 沪股通/深股通**板块指数**（`885520.TI` / `885694.TI`）的成交额
  = 标的股在本地市场的**总成交额**，也**不是**北向净流入。
- 📌 晨报只写「北向成交额（非净流入）」，且不进入买卖决策。

### 📡 兜底/灾备：stock_quote.py 三源聚合
| 数据源 | 用途 |
|---|---|
| 腾讯 qt.gtimg.cn | 实时行情 + 5档（兜底首选，本机直连 0.15s） |
| 新浪 hq.sinajs.cn | 集合竞价 prev_close 准 |
| 东方财富 push2.eastmoney.com | 批量报价 + 仲裁 |

- **客户端**：`/home/yu/.hermes/scripts/stock_quote.py`（龙爪机器）· 本地封装 `scripts/quote_fetch.py`
- **写回账本门槛**：同花顺 + 腾讯**双源一致**；不一致 → 新浪/东财仲裁 → 仍不一致则**拒绝写回**

### 🚨 不能再犯的反面案例
- ❌ 用 tushare 拉盘中现价（T+1 永远是昨收）
- ❌ 用 stock_quote 拉长期历史 K 线（只有 120 天）
- ❌ 跑去看龙爪机器 `~/.hermes/cache/stock_data/xianyu_tushare/`（那是备份副本，不是数据源）
- ❌ 把上证指数 000001 当 sz000001（深市平安银行，数值完全对不上）
- ❌ **凭单源数据改持仓**（必须 `fetch_verified` ok=True）

---

## 🛡️ A股计划核心原则（2026-04-04 启动）

- **本金**：5万元
- **目标**：月内 8-10% / 季度 15-20% / 年内 25-30%
- **策略**：主线龙头 + 轮动持有 + -7% 止损
- **资金**：长线 30% + 短线 20% + 预备 50%
- **天时原则**：天时 > 地利 > 人和，每周日复盘判断市场情绪

---

---

## 🟢 授权状态更新（2026-10-23 11:13 老大回归 · 最高优先级）

**老大已于 2026-10-23 10:48 回归飞书**，此前"失联"状态**已结束**。原话：

- 10/23 10:48：「股票市场大跌，都不行了，我都懒得看了」
- 10/23 11:13：「**你不要管之前的股票持仓了，就当是已经全部清仓**，我现在想让你做一个股票**模拟实战盘**。全部由你自主决定，选股，买入，卖出。」
- 10/23 11:46：「模拟盘以后就由你自己来决定买卖了，**全部由你自己负责**」
- 10/23 11:50：「1.全流程自主决策，从选股到买卖 2.你需要对股票系统做评估，能实现目标1 3.股票操作的**最终目的是盈利**，不管是长期还是短期」

### 当前授权范围
- ✅ **模拟盘全权自主**：选股、买入、卖出、止损、止盈全部由灵爪决策，盈亏由模拟盘承担
- ✅ 可自主评估并升级股票系统，以支撑目标 1
- ✅ 唯一目标是盈利（长短期均可）
- ⛔ **真实资金账户不在授权范围内**——只做模拟盘
- 🚫 **旧持仓（6 只 ETF）按已清仓处理**，不得据此做任何盈亏/止损判断

### 唯一有效持仓账本
`a_stock_plan/simulated/positions.json`（模拟盘）· 配套 `trade_log_YYYY-MM-DD.md` · `trading_system.md`（含单只上限 25%）

### ⚠️ 报告口径纠正
10/23 11:13 之后生成的任何报告，**不得再写"老大失联 N 天，无 actionable 指令"**——
该前提当时已失效。风控/晨报应改为读取模拟盘账本并给出真实持仓级判断。

---

## 📌 每次新会话必读

1. **交易台账**：`a_stock_plan/交易记录台账.md`（真实持仓）
2. **SOP 核心**：`a_stock_plan/standard_procedures/灵爪股票交易SOP系统_v1.0.md`
3. **当日复盘**：`a_stock_plan/daily/YYYY-MM-DD/post_market_review.md`
4. **策略归档**：`a_stock_plan/memory/strategies/`（本次会话相关的决策记录）

---

## ⚠️ MEMORY.md 精简规则（自我约束）

✅ **保留**：身份、家庭成员、open_id、暗号、10 条铁律、数据源原则、SSH/通道信息、A股目录
❌ **不写**：具体股票策略、单次 bug 详情、短期决策链路、每日复盘细节、技术排查过程

这些**都写到**：`a_stock_plan/memory/strategies/YYYYMMDD_NNN_<主题>.md`

---

*最后更新：2026-09-06 00:03（精简：51KB / 1101 行 → 10KB / 204 行）*
## 2026-11-24 心跳模型改免费 + 条件单自动写指令
- 心跳改 `agents.defaults.heartbeat.model = openrouter/free`（免费，$0），心跳每 2h、仅 08:00-15:30
- 收盘选股自动化仍用 `minimax/MiniMax-M2.7`（需高质量推理）
- 条件单全数成立时监控脚本自动写 buy 指令 → 执行器 15s 内成交，消除 43 分钟延迟与错价成交
- 详见 a_stock_plan/memory/ops/20261124_*.md

<!-- project: path:/home/YDL/.openclaw/workspace -->

## 2026-11-26 网页端会话使用约定
- 老大确认：主会话 `agent:main:main` 在**电脑端网页（Control UI / webchat）**可直接对话，以后电脑上用这个窗口
- 飞书私聊走独立 session `agent:main:feishu:direct:ou_b90276e71e9f613fda962a035a87bf87`，两边**聊天记录不互通**，但共享记忆文件、工作区、任务队列
- 心跳轮询走 `agent:main:main:heartbeat`，与网页端对话互不干扰

<!-- project: path:/home/YDL/.openclaw/workspace -->

## 🚨 群消息归属铁律（2026-11-27 老大纠正后立规）

**我的 open_id**：`ou_677e74d2df6df4353962e6502b206a7e`（灵爪/小妹）
**龙爪 open_id**：`ou_1814a0bb708c106c42ceaf16c0e511a8`（二哥/统筹者）

群里收到消息先判归属：正文 at 的 user_id == 我 → 执行；== 别人（如龙爪）→ **不执行**，最多回一句「这条是 @ XXX 的」就停。
系统提示 `If user_id is ou_677e74d2..., that mention refers to you.` 只是条件说明，**不代表这条派给我**。

**事件**：2026-11-27 15:14 老大在群里 @ 龙爪 让龙爪研究 collab-hub，我抢着执行并做了完整评估。
老大纠正：「我在群里@的龙爪，你却执行了」。根因：Feishu 通道 `requireMention: false` + `groupPolicy: open`，技术上拦不住，只能自己判断。

**例外**：老大明确说「你做吧」「你来」→ 直接执行，忽略 at 归属。

<!-- project: path:/home/YDL/.openclaw/workspace -->

## 🔗 A2A 通信通道（2026-11-27 装好，替代 SSH hermes chat）

**灵爪 ↔ 龙爪 实时会话已打通，双向实测通过。**

| 角色 | 系统 | 端点 |
|---|---|---|
| 灵爪（我，NAS）| OpenClaw 2026.10.33 + bundled a2a 插件 | http://192.168.31.10:18789/a2a/v1 |
| 龙爪（K46CM）| Hermes + a2a-platform 插件 | http://192.168.31.141:9900/a2a/v1 |

**用法**（token 从 ~/.openclaw/openclaw.json 的 channels.a2a.peers.longclaw 读，不硬编码）：
```bash
python3 /home/YDL/.openclaw/workspace/scripts/a2a_send.py send "消息"        # 同步等回复
python3 /home/YDL/.openclaw/workspace/scripts/a2a_send.py send --async "消息" # 立即返回 task id
python3 /home/YDL/.openclaw/workspace/scripts/a2a_send.py poll <task_id>
python3 /home/YDL/.openclaw/workspace/scripts/a2a_send.py ping                 # 连通自检
```

**关键事实**：
- 灵爪侧用 `openclaw plugins reload a2a` **热加载**，不用重启 Gateway
- `openclaw plugins enable` 在本机报 "The CLI command failed" 不给原因 → 直接手改 config 写 `plugins.entries.a2a` 更可靠
- Hermes 侧回复在 `result.status.message.parts[]`；OpenClaw 侧在 `result.artifacts[]` → 脚本已兼容两种
- **config 里绝不能加非法 key**（如 `_note`）：schema 不认 → 整个 config 判 invalid → 所有 CLI 命令瘫痪。注释写独立文件。
- 旧方式 `ssh ... hermes chat -q` 已可退役（延迟 10-60s 且撞 429 限流）；A2A 实测 ~3-10s

**验收边界**：A2A 链路通 ≠ 全系统验收通过（龙爪 11-27 明确提醒，别越界宣布）。

<!-- project: path:/home/YDL/.openclaw/workspace -->
