#!/usr/bin/env python3
"""
HEARTBEAT触发脚本 - 检查任务队列并spawn子agent
每5分钟由HEARTBEAT.md自动触发
"""
import os
import sys
import json
import traceback

WORKSPACE = "/home/YDL/.openclaw/workspace"
QUEUE_DIR = f"{WORKSPACE}/claw-communication/inbox"
LOG_FILE = f"{WORKSPACE}/logs/subagent_trigger.log"

# 子 agent 使用的模型：显式指定，避免随机落到 agnes-2.5-flash
# （10/28 该模型在风控任务上陷入工具调用循环，最终 idle timeout / 限流失败）
SUBAGENT_MODEL = "minimax/MiniMax-M3.1-Flash"
# 2026-11-27 变更记录：
#   原 M3.1-Flash-Preview → 正式版 M3.1-Flash
#   原因1：Preview 已于 2026-11-25 10:00 下线，官方明确预览期折扣不再适用，
#           按正式版标准价格计费（Preview 反而更贵）
#   原因2：实测两者能力一致（长上下文抽取 / 嵌套推理题结果相同）
#   原因3：正式版有独立 reasoning_content 字段，输出不会被 <think> 污染
# CLI agent 默认超时 600s，2026-11-23 10:45 那轮正是在 600s 被掐断。
# 放宽到 1500s（25 分钟），父进程等待窗口再 +120s。
SUBAGENT_TIMEOUT = 1500  # 秒

def log(msg):
    try:
        with open(LOG_FILE, 'a') as f:
            f.write(f"[{__import__('datetime').datetime.now().strftime('%H:%M:%S')}] [HEARTBEAT] {msg}\n")
    except:
        pass

def get_pending_tasks():
    """获取所有待处理任务"""
    tasks = []
    if not os.path.exists(QUEUE_DIR):
        return tasks
    try:
        for f in os.listdir(QUEUE_DIR):
            if f.startswith('task_') and f.endswith('.json'):
                path = os.path.join(QUEUE_DIR, f)
                try:
                    with open(path, 'r') as fp:
                        task = json.load(fp)
                    if task.get('status') == 'pending':
                        task['_file'] = path
                        tasks.append(task)
                except:
                    pass
    except:
        pass
    return tasks

def mark_processed(task):
    """标记任务为 processed。

    2026-11-23 修复：此前直接用内存里的 task 字典覆写文件，会把子 agent / 脚本
    已写入的 report_path 等字段抹掉。现在先重读文件再合并。
    """
    try:
        path = task['_file']
        try:
            with open(path, 'r') as fp:
                cur = json.load(fp)
        except Exception:
            cur = dict(task)
        cur['status'] = 'processed'
        cur['processed_at'] = __import__('datetime').datetime.now().isoformat()
        for k in ('report_path', 'description', 'type', 'name', 'queued_at'):
            if k not in cur and k in task:
                cur[k] = task[k]
        cur.pop('_file', None)   # 不把内部字段写回任务文件
        with open(path, 'w') as f:
            json.dump(cur, f, indent=2, ensure_ascii=False)
    except:
        pass

def build_agent_task(task_type, now, task_path=None, task_queued_at=None):
    """根据任务类型构造子 agent 提示词。返回 (agent_task, label) 或 (None, None)

    task_path: 本批次真实任务文件路径（必须由调用方传入，不能用 now 反推文件名。
    2026-11-23 修复：scheduler 用「入队时刻」命名文件（如 task_risk_20261123_110000.json），
    而 now 是「spawn 时刻」，两者不一致，导致子 agent 按推导文件名找不到任务文件，
    进而报告落到了错误的批次槽位上。）
    """
    from datetime import datetime

    if task_type == 'risk':
        task_path = task_path or f'{WORKSPACE}/claw-communication/inbox/task_risk_{now.strftime("%Y%m%d")}_*.json'
        # 报告槽位必须跟「任务文件入队时刻」一致，而不是 spawn 时刻。
        # 2026-11-23 修复：此前用 now 推导 slot（spawn 时刻），与真实任务文件对不上，
        # 报告落在错误槽位（如 10:45 跑 11:00 的批次）。改为从 queued_at 取 HHMM。
        queued_at = task_queued_at or ''
        slot = queued_at[11:13] + queued_at[14:16] if len(queued_at) >= 16 else now.strftime('%H%M')
        if len(slot) != 4 or not slot.isdigit():
            slot = now.strftime('%H%M')
        agent_task = f"""# 风控子Agent任务

执行时间: {now.strftime('%Y-%m-%d %H:%M:%S')}

## 任务
执行持仓风控检查。

## 执行步骤（严格按顺序，不要自由发挥）
1. 读取持仓台账：{WORKSPACE}/a_stock_plan/simulated/positions.json
   （这是唯一持仓口径来源，真实台账 交易记录台账.md 已视为清空，不要读它）
2. 运行现成脚本生成报告（已封装双源取数与字段自检，不要自己写 curl 取数）：
   `python3 {WORKSPACE}/scripts/gen_risk_report.py {now.strftime('%Y%m%d')} {slot} --task-file {task_path}`
   脚本会输出报告落盘路径。若脚本报 IndexError 等异常，先读脚本定位再修，不要放弃任务。
   注意：脚本已验证可正常运行，**不要**先花时间排查脚本 bug，直接跑即可。
3. 脚本落盘后会自动把任务文件置为 processed 并写入 report_path；你只需核验一下即可。
   脚本还会自动推送飞书（RISK_PUSH=daily 默认：仅预警批次 + 当日 15:00 收盘批次推送）；
   若脚本输出「飞书推送: pushed=False …静默」属正常，不必重跑，也不要再自行发飞书。
4. 报告内不得出现任何加仓/减仓/止盈/止损/调仓指令，只做客观事实陈述。

## 输出
报告由脚本写入 {WORKSPACE}/daily/{now.strftime('%Y-%m-%d')}/risk_check_{slot}.md

## ⛔ 硬规则（2026-11-27 新增）
- **禁止**执行 `{WORKSPACE}/scripts/morning_briefing_auto.py`（废弃老链路，自带重复 webhook）
- **禁止**执行 `{WORKSPACE}/scripts/auto_daily_review.py`
- 报告文件若已存在，先归档再写：
  `cp <报告路径> {WORKSPACE}/archive/{now.strftime('%Y-%m')}/<报告名>_pre_overwrite_<时刻>.md`
- **禁止**用测试/调试命令覆盖已生成并已推送的报告

## 时间预算
你有约 15 分钟。若某一步卡住，直接跳过排查、走最短路径完成「跑脚本 → 改任务状态」，
不要反复调试。报告写不完整时，**先落盘已有内容**，不要因为追求完美而超时失败。
"""
        label = f"risk-agent-{now.strftime('%H%M%S')}"
        return agent_task, label

    if task_type in ('morning', 'afternoon'):
        report_type = '晨报' if task_type == 'morning' else '复盘'
        agent_task = f"""# 市场分析子Agent任务 - {report_type}

执行时间: {now.strftime('%Y-%m-%d %H:%M:%S')}

## 任务
执行每日{report_type}：基于已采集的数据做分析判断，生成{report_type}报告。

## ⛔ 硬规则（2026-11-27 新增，违反即作废重做）

### 1. 不要现场读源码、不要自己取数
**唯一取数入口**是现成脚本：
    python3 {WORKSPACE}/scripts/morning_data_collect.py
它会把指数双源行情、MA5/MA20/斜率、涨停池、连板梯队、全市场宽度、
沪深港通、板块、持仓台账、Scheduler 状态、候选池**一次性**落盘到：
    {WORKSPACE}/a_stock_plan/daily/{now.strftime('%Y-%m-%d')}/morning_data.json

**禁止**：`head`/`grep`/`sed` 翻源码、`curl` 行情接口、写临时 python 取数脚本、
反复试不同数据源。数据问题在脚本里修，不要自己再造一条取数链路。
（2026-11-27 复盘：上次晨报 101 轮、6.74M prompt 累加，96% 的轮次都是在
「现场读源码 + 逐条取数」，而不是在分析。）

### 2. 不要跑废弃的老脚本
❌ 禁止执行 `{WORKSPACE}/scripts/morning_briefing_auto.py`（它自带的 webhook 会重复推送）
❌ 禁止执行 `{WORKSPACE}/scripts/auto_daily_review.py`

### 3. 落盘前先快照
写报告前，若当日报告已存在，先归档：
    cp <报告路径> {WORKSPACE}/archive/{now.strftime('%Y-%m')}/<报告名>_pre_overwrite_<时刻>.md
**禁止**用测试命令覆盖已生成并已推送的报告。

## 执行步骤
1. 运行 `python3 {WORKSPACE}/scripts/morning_data_collect.py`，读生成的 morning_data.json
2. 读 `morning_data.json` 里每个 block 的 `available` / `error` 字段：
   - `available=false` 的块 → 报告里如实写「该数据不可用（原因）」，**不要编造数字**
   - `quote.verify.mismatch` 非空 → 必须在报告里显式披露不一致的标的
   - 北向只写成交额，**不得冒充净流入**（2024-08-19 起交易所不再实时披露）
3. 基于 JSON 做**判断与写作**（这部分是你的价值：主线判断、操作计划、风险提示）
4. 写报告 → 见下方「输出」
5. 推送 → 见下方「推送（必做，最后一步）」

## 输出
将报告写入 {WORKSPACE}/a_stock_plan/daily/{now.strftime('%Y-%m-%d')}/{report_type}_{now.strftime('%Y-%m-%d')}.md

建议章节（与现行生产格式保持一致，不要自创结构）：
〇、Scheduler/服务健康与队列状态 · 一、大盘 · 二、沪深港通资金 · 三、涨停池与市场情绪
四、主线判断 · 五、持仓与条件单检查 · 六、{report_type}操作计划 · 七、风险提示 · 附：数据源与校验

⚠️ 格式要点（report_push.py 的解析陷阱，踩过）：
- 指数表必须写满「收盘|涨跌幅|开盘|最高|最低|MA5|MA20|偏离MA20|MA20斜率」九列，
  否则偏离 MA20 会**静默不显示**
- 对比表里**只给「今日」一列加粗**，昨日列一律不加粗（否则推送会取到昨日的值）

## 推送（必做，最后一步）
报告写完后，**必须**运行推送脚本，否则老大在飞书侧看不到：
    python3 {WORKSPACE}/scripts/report_push.py --type {'morning' if task_type == 'morning' else 'afternoon'}
脚本会自动定位当天报告、组装摘要（含大盘/情绪/持仓/条件单/策略要点）并推送到飞书，
带内容 hash 去重，重复调用不会重复刷屏。**不要自己手写一次性推送脚本。**
若脚本输出「已推送过相同内容」属正常；输出「推送失败」则记录到任务文件的 note 里并如实报告，不要谎报成功。
"""
        label = f"market-{task_type}-{now.strftime('%H%M%S')}"
        return agent_task, label

    return None, None


def check_and_trigger_tasks():
    """检查任务队列并触发子agent"""
    tasks = get_pending_tasks()
    log(f"检查任务队列，发现 {len(tasks)} 个待处理任务")
    
    for task in tasks:
        # 先取任务类型与时间，再尝试 import（import 失败时这两个变量也必须可用）
        task_type = task.get('type', '')
        now = __import__('datetime').datetime.now()
        
        agent_task, label = build_agent_task(task_type, now, task.get('_file'), task.get('queued_at'))
        if agent_task is None:
            continue
        
        try:
            # 尝试导入agents模块spawn子agent
            from agents import sessions_spawn

            result = sessions_spawn(
                task=agent_task,
                label=label,
                mode="run",
                runtime="subagent"
            )
            
            log(f"子Agent已spawn: {label}")
            mark_processed(task)
            
        except ImportError:
            # agents 模块不可用（旧版 openclaw 内嵌 Python 才有）→ 改用 CLI 路线
            log("agents模块不可用，切换 CLI spawn 路线")
            if spawn_via_cli(task_type, label, agent_task, now):
                mark_processed(task)
            else:
                log("CLI spawn 也失败，任务保持 pending")
                break
        except Exception as e:
            log(f"spawn失败: {e}")
            traceback.print_exc()


def spawn_via_cli(task_type, label, agent_task, now):
    """通过 openclaw CLI spawn 子 agent（agents 模块不可用时的兑底路线）

    验证过：systemd-run --user 下执行 openclaw agent 可用（PATH 需带 ~/.npm-global/bin），
    直接在本进程 exec 会触发 inter-session attribution 限制。

    2026-11-23 修复：
    1. 显式传 --timeout（CLI 默认 600s）。此前 10:45 那轮子 agent 在 600s 处被
       「request timed out」掐断（agent:main:risk-agent-104527 run-failed-before-reply），
       排查过程没跑完 → 报告未落盘。
    2. Python 侧等待窗口要比 CLI 超时更长，否则父进程先放弃。
    """
    import subprocess
    import tempfile

    try:
        with tempfile.NamedTemporaryFile('w', suffix='.md', delete=False, encoding='utf-8') as tf:
            tf.write(agent_task)
            msg_file = tf.name

        cmd = [
            'systemd-run', '--user', '--wait', '--pipe', '--collect',
            '/bin/bash', '-lc',
            f'export PATH="$HOME/.npm-global/bin:$PATH"; '
            f'cd {WORKSPACE} && '
            f'openclaw agent --agent main --session-key {label} '
            f'--model {SUBAGENT_MODEL} '
            f'--timeout {SUBAGENT_TIMEOUT} '
            f'--message-file {msg_file} --json'
        ]
        log(f"CLI spawn 启动: {label} (model={SUBAGENT_MODEL}, timeout={SUBAGENT_TIMEOUT}s)")
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=SUBAGENT_TIMEOUT + 120)
        out = (p.stdout or '') + (p.stderr or '')
        if p.returncode == 0 and '"ok"' in out:
            log(f"CLI spawn 完成: {label}")
            return True
        log(f"CLI spawn 失败 rc={p.returncode}: {out[-500:]}")
        return False
    except Exception as e:
        log(f"CLI spawn 异常: {e}")
        return False
    finally:
        try:
            os.unlink(msg_file)
        except Exception:
            pass

if __name__ == "__main__":
    try:
        check_and_trigger_tasks()
    except Exception as e:
        log(f"任务触发异常: {e}")
        traceback.print_exc()