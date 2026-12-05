# A2A 收单监控（方案 A）

## 目的
解决「龙爪派了单但灵爪收不到通知」——之前龙爪派单只进入独立 a2a session，
没人轮询，老大不问就看不见。

## 架构
```
龙爪 --A2A--> 本机 agent DB (transcript_events)
                    |
                    v
        scripts/a2a_watch_check.py --consume   （零模型 token）
                    |
              有新单? --否--> stdout "NO_REPLY" --> 静默抑制，不投递
                    |是
                    v
              stdout 中文通知
                    |
                    v
     announce -> feishu:user:ou_b90276e71e9f613fda962a035a87bf87
```

## 关键设计
- **command payload，不是 agent turn** → 每次 tick 不调模型，0 token 成本。
- 数据源用**本机 agent DB**，不 SSH 141 的 audit 日志：任务入库即代表已投递到本机 agent，
  比对端 audit 更早，也不受对端写日志延迟影响。
- `--consume` 维护游标 + 已报 key 集合；重复任务不重复通知。
- **首次运行建基线不误报**：首跑只回看 15 分钟并全部记为已报，之后才按增量报。
- 框架注入行（`Context:` / `<active_memory_plugin>`）自动过滤。
- 附带**上下文体检**：最近 a2a 会话估算 token > 100k 时在通知里附告警。

## 自动化
- ID：`f6923061-1aa5-4617-b9ca-4339ad14fbf0`
- 名称：`A2A收单监控`
- 调度：`*/5 * * * *` @ Asia/Shanghai，stagger 0（exact）
- payload：command `/usr/bin/python3 scripts/a2a_watch_check.py --consume`
- cwd：`/vol2/YDL/.openclaw/workspace`，timeout 60s
- delivery：announce → feishu 老大私聊，bestEffort

## 手动用法
```bash
# 只读探测，不改状态（看有没有新单）
python3 scripts/a2a_watch_check.py --peek

# 消费并输出通知文本（自动化用）
python3 scripts/a2a_watch_check.py --consume

# 强制手动跑一次自动化
openclaw automations run f6923061-1aa5-4617-b9ca-4339ad14fbf0 --json
openclaw automations runs f6923061-1aa5-4617-b9ca-4339ad14fbf0 --json
```

## 状态文件
`cache_temp/a2a_watch_state.json` → `{"lastTs": <ms>, "reported": ["<session_id>:<seq>", ...]}`

## 故障排查
| 现象 | 原因 | 处理 |
|---|---|---|
| 不通知但龙爪说发了 | 龙爪消息还没进本机 DB | `python3 scripts/a2a_watch_check.py --peek` 看是否检出 |
| 重复通知 | 状态文件被清 | 正常，会补报一次，之后静默 |
| 状态文件权限/跨设备报错 | tmp 与目标不同卷 | 已修为同目录 tmp + os.replace |
| `lastRunStatus` 显示 failed 但其实没事 | 历史记录 | 看 `lastDiagnostics.summary` |

## 注意
- 一次最多展开 10 条新单，超出显示「另有 N 条未展开」——避免通知本身超长。
- 通知正文截断到 400 字符/条。
- 脚本只读 agent DB，唯一写入是状态文件。
