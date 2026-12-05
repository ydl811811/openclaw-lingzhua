#!/usr/bin/env python3
"""
HEARTBEAT触发脚本 - 检查任务队列并spawn子agent
每5分钟由HEARTBEAT.md自动触发
"""
import os
import sys
import json
import traceback

WORKSPACE = "/vol2/YDL/.openclaw/workspace"
QUEUE_DIR = f"{WORKSPACE}/claw-communication/inbox"
LOG_FILE = f"{WORKSPACE}/logs/subagent_trigger.log"

# 子 agent 使用的模型：显式指定，避免随机落到 agnes-2.5-flash
# （10/28 该模型在风控任务上陷入工具调用循环，最终 idle timeout / 限流失败）
# 2026-12-04 12:00 变更（minimax Token Plan 额度耗尽导致全天 spawn 429）：
#   原 minimax/MiniMax-M3.1-Flash → workbuddy/qwen38flash
#   实测依据：直连 api.minimaxi.com 对 M3.1-Flash / M2.5 均返 429
#   「已达到 Token Plan 用量上限 (2056)」；同刻 workbuddy/qwen38flash 与
#   agnes/agnes-2.5-flash 均 HTTP 200。minimax 额度恢复后可改回。
SUBAGENT_MODEL = "workbuddy/qwen38flash"

# 2026-12-04 新增：模型降级链。单个 provider 额度耗尽/限流时自动换下一个，
# 避免整条调度链因一家 429 全线停摆（当天 11:32-11:55 连续 11 次 429 即此因）。
# 顺序依据 12-04 实测：workbuddy/qwen38flash 200 → agnes/agnes-2.5-flash 200
# → minimax/MiniMax-M3.1-Flash 429(额度耗尽，恢复后可排回前面)。
SUBAGENT_MODEL_CHAIN = [
    SUBAGENT_MODEL,
    "agnes/agnes-2.5-flash",
    "minimax/MiniMax-M3.1-Flash",
]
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

def mark_running(task, label):
    """占位：spawn 前先把任务标为 running，防止同一任务被重复 spawn。

    2026-12-04 修复（重复 spawn 根因）：
      症状 —— 10:40 / 11:00 / 11:20 三批各起了一个 market-morning-* 会话，
              11:00 那批是本会话的重复体（差点覆写已推送报告并二次推送）。
      根因 —— 任务状态只在 spawn **成功返回后**才由 mark_processed 改成 processed；
              而 systemd 的 task-processor.service TimeoutStartSec=1200（20min）
              早于脚本内部 subprocess 等待窗口（SUBAGENT_TIMEOUT+120 = 1620s = 27min），
              于是父进程被 systemd 提前杀掉 → mark_processed 永远没跑到
              → 任务文件仍是 pending → 下一个 2 分钟周期的定时器又看到它 pending
              → 又 spawn 一次。每 20 分钟重复一次。
      修法 —— spawn **之前**先落盘 status='running'（原子认领），
              get_pending_tasks 只认 status=='pending'，于是不会被重复认领。
              失败时 release_pending() 放回 pending 等待重试；
              若进程被硬杀，reclaim_stale_running() 按 running_at 超时回收。
    """
    try:
        path = task['_file']
        try:
            with open(path, 'r') as fp:
                cur = json.load(fp)
        except Exception:
            cur = dict(task)
        cur['status'] = 'running'
        cur['running_at'] = __import__('datetime').datetime.now().isoformat()
        cur['running_label'] = label
        cur['fail_count'] = int(cur.get('fail_count', 0) or 0)
        for k in ('report_path', 'description', 'type', 'name', 'queued_at'):
            if k not in cur and k in task:
                cur[k] = task[k]
        for k in ('_file', '_qdt', '_skip'):
            cur.pop(k, None)
        with open(path, 'w') as fp:
            json.dump(cur, fp, indent=2, ensure_ascii=False)
        return True
    except Exception:
        return False


def release_pending(task, reason):
    """spawn 失败 → 放回 pending，允许下一轮重试（累加 fail_count）。"""
    try:
        path = task['_file']
        try:
            with open(path, 'r') as fp:
                cur = json.load(fp)
        except Exception:
            cur = dict(task)
        cur['status'] = 'pending'
        cur['fail_count'] = int(cur.get('fail_count', 0) or 0) + 1
        cur['last_error'] = reason
        cur['released_at'] = __import__('datetime').datetime.now().isoformat()
        for k in ('_file', '_qdt', '_skip'):
            cur.pop(k, None)
        with open(path, 'w') as fp:
            json.dump(cur, fp, indent=2, ensure_ascii=False)
    except Exception:
        pass


# running 状态的任务超过这个时长没被收尾 → 认为父进程被硬杀，放回 pending 重试
RUNNING_STALE_SEC = 45 * 60


def reclaim_stale_running():
    """回收僵死的 running 任务（父进程被 systemd 杀掉 / 机器重启导致）。"""
    try:
        if not os.path.exists(QUEUE_DIR):
            return
        now = __import__('datetime').datetime.now()
        for f in os.listdir(QUEUE_DIR):
            if not (f.startswith('task_') and f.endswith('.json')):
                continue
            path = os.path.join(QUEUE_DIR, f)
            try:
                with open(path, 'r') as fp:
                    cur = json.load(fp)
            except Exception:
                continue
            if cur.get('status') != 'running':
                continue
            ra = cur.get('running_at')
            if not ra:
                continue
            try:
                age = (now - __import__('datetime').datetime.fromisoformat(ra)).total_seconds()
            except Exception:
                continue
            if age > RUNNING_STALE_SEC:
                cur['status'] = 'pending'
                cur['reclaimed_at'] = now.isoformat()
                cur['reclaim_reason'] = (f'running 超过 {int(RUNNING_STALE_SEC/60)} 分钟无收尾，'
                                          f'判定父进程被硬杀，放回 pending')
                with open(path, 'w') as fp:
                    json.dump(cur, fp, indent=2, ensure_ascii=False)
                log(f"回收僵死 running 任务: {f}（已 running {int(age/60)} 分钟）")
    except Exception as e:
        log(f"回收僵死 running 任务异常: {e}")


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
        # 2026-12-04 修复（污染根因）：报告的「交易日」必须取任务文件的 queued_at，
        # 不能取 spawn 时刻 now。此前 11-30/12-02 的积压任务在 12-03 深夜被跑，
        # now=12-03 → 报告写进 daily/2026-12-03/，但内容是 12-03 的收盘价，
        # 批次号却标成 11:00/14:00 → 目录、日期、数据三者互相矛盾。
        # 改用 queued_at 推导日期与路径，保证「入队日 = 报告日 = 数据日」。
        _qdt = None
        try:
            _qdt = datetime.fromisoformat(task_queued_at) if task_queued_at else None
        except Exception:
            _qdt = None
        biz_date = _qdt.date() if _qdt else now.date()
        biz_compact = biz_date.strftime('%Y%m%d')
        biz_iso = biz_date.strftime('%Y-%m-%d')
        task_path = task_path or f'{WORKSPACE}/claw-communication/inbox/task_risk_{biz_compact}_*.json'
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
   `python3 {WORKSPACE}/scripts/gen_risk_report.py {biz_compact} {slot} --task-file {task_path}`
   脚本会输出报告落盘路径。若脚本报 IndexError 等异常，先读脚本定位再修，不要放弃任务。
   注意：脚本已验证可正常运行，**不要**先花时间排查脚本 bug，直接跑即可。
3. 脚本落盘后会自动把任务文件置为 processed 并写入 report_path；你只需核验一下即可。
   脚本还会自动推送飞书（RISK_PUSH=daily 默认：仅预警批次 + 当日 15:00 收盘批次推送）；
   若脚本输出「飞书推送: pushed=False …静默」属正常，不必重跑，也不要再自行发飞书。
4. 报告内不得出现任何加仓/减仓/止盈/止损/调仓指令，只做客观事实陈述。

## 输出
报告由脚本写入 {WORKSPACE}/daily/{biz_iso}/risk_check_{slot}.md

## ⛔ 硬规则（2026-11-27 新增）
- **禁止**执行 `{WORKSPACE}/scripts/morning_briefing_auto.py`（废弃老链路，自带重复 webhook）
- **禁止**执行 `{WORKSPACE}/scripts/auto_daily_review.py`
- 报告文件若已存在，先归档再写：
  `cp <报告路径> {WORKSPACE}/archive/{biz_date.strftime('%Y-%m')}/<报告名>_pre_overwrite_<时刻>.md`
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


def _parse_queued(task):
    """解析 queued_at -> datetime（失败返回 None）。"""
    qa = task.get('queued_at', '') or ''
    if not qa:
        return None
    try:
        return __import__('datetime').datetime.fromisoformat(qa)
    except Exception:
        return None


def _slot_of(task):
    q = task.get('_qdt')
    return q.strftime('%H%M') if q else ''


RISK_FINAL_SLOT = '1500'


def _is_prev_trading_day(d, today):
    """d 是否为 today 的上一个交易日（周一~周五，不处理法定节假日）。

    2026-12-04 修复：原实现先 cur+=1 再判 cur>=today 就 break，
    当 d 恰为 yesterday 时直接 break → 永远 False → 例外分支形同虚设。
    """
    from datetime import datetime as _dt, timedelta as _td
    prev = today - _td(days=1)
    if prev.weekday() >= 5:          # 昨天是周末 → 往前找最近的周五
        for k in range(1, 8):
            cand = today - _td(days=k)
            if cand.weekday() < 5:
                prev = cand
                break
    return d == prev


def partition_tasks(tasks):
    """把 pending 任务分成「该跑」和「该跳过（stale）」。

    2026-12-03 修复（事故：调度器积压 46 条，倒灌污染当日报告）：
      事故经过 —— 调度器因认证失败停摆多日，inbox 里积压 11-30~12-03 的任务；
      认证恢复后一次性排空，把 11-30/12-02 的批次当成今天跑，
      报告写进 daily/2026-12-03/ 且用的是今天的收盘价 → 目录/数据/批次三者对不上。

      Guard A（跨日积压）：入队日期不是今天的任务一律跳过，标 stale。
        理由：补跑历史批次没有意义——行情源只给「当前」数据，补出来必是伪造的时点。
      Guard B（同日多批次）：同一天同一类型的多个批次，只跑最晚的那个。
        理由：盘中每 2 分钟一批，收盘后补跑会得到 N 份完全相同的收盘快照 + N 次推送。
        停摆后恢复时只补当日最后一批（15:00 收盘批次）即可覆盖全天。
    """
    from datetime import datetime as _dt
    today = _dt.now().date()
    for t in tasks:
        t['_qdt'] = _parse_queued(t)

    # Guard A：跨日积压
    same_day = []
    for t in tasks:
        q = t.get('_qdt')
        if q is None:
            same_day.append(t)          # 没有 queued_at：不拦，交给原有逻辑
            continue
        if q.date() != today:
            # 例外：跨日 0 点刚过，前一交易日的「收盘批次」仍应补跑。
            # 原因：此刻行情源给的仍是该交易日的收盘价，对该批次是真实数据；
            #       而该交易日的晨报/复盘需要当日盘中数据，00:00 后已无法复现 → 跳过。
            slot = _slot_of(t)
            is_close_batch = (t.get('type') == 'risk' and slot == RISK_FINAL_SLOT)
            if is_close_batch and _is_prev_trading_day(q.date(), today):
                t['_crossday_close'] = True
                same_day.append(t)
            else:
                t['_skip'] = (f'跨日积压：入队日期 {q.date()} != 今天 {today}，'
                              f'不补跑历史批次（行情源无历史时点，补跑必造假）')
        else:
            same_day.append(t)

    # Guard B：同日同类，只保留最晚一个批次
    # 2026-12-04 修复：原按 type 单独分组，会把「前一交易日的收盘批次」和
    # 「当天的批次」放进同一组 → 当天批次被跨日批次压制。改为按 (日期, 类型) 分组。
    by_type = {}
    for t in same_day:
        _d = t.get('_qdt').date() if t.get('_qdt') else today
        by_type.setdefault((_d, t.get('type', '')), []).append(t)

    runnable = []
    for _key, group in by_type.items():
        latest = max((_slot_of(t) for t in group), default='')
        for t in group:
            if _slot_of(t) != latest:
                t['_skip'] = (f'同类型当日更晚批次（{latest}）已覆盖本批次'
                              f'（{_slot_of(t)}），避免重复报告与重复推送')
            else:
                runnable.append(t)

    skipped = [t for t in tasks if '_skip' in t]
    return runnable, skipped


def mark_stale(task, reason):
    """把任务标为 stale（不跑，但留痕）。"""
    try:
        path = task['_file']
        try:
            with open(path, 'r') as fp:
                cur = json.load(fp)
        except Exception:
            cur = dict(task)
        cur['status'] = 'stale'
        cur['stale_reason'] = reason
        cur['stale_at'] = __import__('datetime').datetime.now().isoformat()
        for k in ('report_path', 'description', 'type', 'name', 'queued_at'):
            if k not in cur and k in task:
                cur[k] = task[k]
        for k in ('_file', '_qdt', '_skip'):
            cur.pop(k, None)
        with open(path, 'w') as fp:
            json.dump(cur, fp, indent=2, ensure_ascii=False)
    except Exception:
        pass


def check_and_trigger_tasks():
    """检查任务队列并触发子agent"""
    reclaim_stale_running()
    tasks = get_pending_tasks()
    log(f"检查任务队列，发现 {len(tasks)} 个待处理任务")

    # 2026-12-03：先分流，把不该跑的历史积压标 stale（见 partition_tasks 注释）
    if tasks:
        runnable, skipped = partition_tasks(tasks)
        for t in skipped:
            mark_stale(t, t.get('_skip', ''))
        if skipped:
            log(f"跳过 {len(skipped)} 个过期任务（跨日积压 / 被更晚批次覆盖），标记为 stale")
        tasks = runnable

    for task in tasks:
        # 先取任务类型与时间，再尝试 import（import 失败时这两个变量也必须可用）
        task_type = task.get('type', '')
        now = __import__('datetime').datetime.now()
        
        agent_task, label = build_agent_task(task_type, now, task.get('_file'), task.get('queued_at'))
        if agent_task is None:
            continue

        # 2026-12-04：先原子认领（status='running'）再 spawn。
        # 不先认领的话，父进程被 systemd 超时杀掉时 mark_processed 跑不到，
        # 任务仍是 pending → 下一个 2 分钟周期重复 spawn 同一任务。
        if not mark_running(task, label):
            log(f"认领任务失败（{label}），跳过本轮")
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
                log("CLI spawn 也失败，任务放回 pending 等下一轮重试")
                release_pending(task, 'CLI spawn 失败（见 logs/spawn_fail_state.json）')
                break
        except Exception as e:
            log(f"spawn失败: {e}")
            release_pending(task, str(e))
            traceback.print_exc()


SPAWN_FAIL_STATE = f"{WORKSPACE}/logs/spawn_fail_state.json"
SPAWN_ALERT_THRESHOLD = 3      # 连续失败达此次数 → 飞书告警（不再静默）


def _is_quota_error(out):
    """判断 spawn 失败是否属于额度/限流类（可换模型重试）。

    2026-12-04：minimax Token Plan 额度耗尽返回 429「已达到 Token Plan 用量上限」，
    这类错误换 provider 就能恢复，不该直接判整个调度链失败。
    """
    s = (out or '').lower()
    keys = ('429', 'rate_limit', 'rate limit', 'token plan', '用量上限',
            'quota', 'insufficient', '余额', 'too many requests', '1305')
    return any(k.lower() in s for k in keys)


def _note_spawn_failure(label, detail):
    """记录 spawn 失败；连续失败达阈值就推飞书告警。

    2026-12-04 修复：调度器 12-30~12-03 连续失败 2245 次，全程无人知晓，
    市场报告空了 4 天。根因是失败只写日志、不告警 —— 静默失败。
    """
    import json as _json
    try:
        os.makedirs(os.path.dirname(SPAWN_FAIL_STATE), exist_ok=True)
        try:
            with open(SPAWN_FAIL_STATE, 'r') as fp:
                st = _json.load(fp)
        except Exception:
            st = {'count': 0, 'first_fail': None, 'last_label': None}
        st['count'] = int(st.get('count', 0)) + 1
        st['last_label'] = label
        st['last_detail'] = (detail or '')[-300:]
        if not st.get('first_fail'):
            st['first_fail'] = __import__('datetime').datetime.now().isoformat()
        st['last_fail'] = __import__('datetime').datetime.now().isoformat()
        with open(SPAWN_FAIL_STATE, 'w') as fp:
            _json.dump(st, fp, indent=2, ensure_ascii=False)

        if st['count'] == SPAWN_ALERT_THRESHOLD:
            _alert_spawn_failure(st)
    except Exception as e:
        log(f"记录 spawn 失败异常: {e}")


def _reset_spawn_failure():
    import json as _json
    try:
        with open(SPAWN_FAIL_STATE, 'w') as fp:
            _json.dump({'count': 0, 'first_fail': None, 'last_label': None}, fp,
                       indent=2, ensure_ascii=False)
    except Exception as e:
        log(f"重置 spawn 失败计数异常: {e}")


def _alert_spawn_failure(st):
    """连续 spawn 失败 → 推飞书告警（复用 feishu_notify 的凭据解析）。"""
    try:
        sys.path.insert(0, f'{WORKSPACE}/scripts')
        from feishu_notify import send_safe
        msg = (f"🚨 任务调度器连续 {st['count']} 次 spawn 失败\n"
               f"首次失败：{st.get('first_fail')}\n"
               f"最后标签：{st.get('last_label')}\n"
               f"错误：{st.get('last_detail','')[:200]}\n"
               f"→ 市场报告/晨报/复盘可能已停摆。\n"
               f"排查顺序：①错误串是 429/额度 → 查模型 provider 额度（不查脚本）；"
               f"②'requires credentials' → 查 OPENCLAW_STATE_DIR 环境变量。\n"
               f"当前模型链：{' → '.join(SUBAGENT_MODEL_CHAIN)}")
        ok, resp = send_safe(msg)
        log(f"spawn 失败告警推送: ok={ok} resp={str(resp)[:120]}")
    except Exception as e:
        log(f"spawn 失败告警推送异常: {e}")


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

        last_out = ''
        for model in SUBAGENT_MODEL_CHAIN:
            cmd = [
                'systemd-run', '--user', '--wait', '--pipe', '--collect',
                '/bin/bash', '-lc',
                # 2026-12-03 修复（调度器停摆 4 天的根因）：
                # systemd-run 的 bash -lc 不继承 gateway 的环境，CLI 找不到真实 state 目录，
                # 回退到 /home/YDL/.openclaw/state/ → 读不到 gateway.auth token →
                # 2245 次「requires credentials」→ 11-30~12-03 零报告。
                # 必须显式传 OPENCLAW_STATE_DIR / OPENCLAW_CONFIG_PATH（取自 gateway 进程环境）。
                f'export PATH="/vol2/YDL/.npm-global/bin:$PATH"; '
                f'export OPENCLAW_STATE_DIR="/vol2/YDL/.openclaw"; '
                f'export OPENCLAW_CONFIG_PATH="/vol2/YDL/.openclaw/openclaw.json"; '
                f'cd {WORKSPACE} && '
                f'openclaw agent --agent main --session-key {label} '
                f'--model {model} '
                f'--timeout {SUBAGENT_TIMEOUT} '
                f'--message-file {msg_file} --json'
            ]
            log(f"CLI spawn 启动: {label} (model={model}, timeout={SUBAGENT_TIMEOUT}s)")
            p = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=SUBAGENT_TIMEOUT + 120)
            out = (p.stdout or '') + (p.stderr or '')
            if p.returncode == 0 and '"ok"' in out:
                log(f"CLI spawn 完成: {label} (model={model})")
                _reset_spawn_failure()
                return True
            last_out = out
            log(f"CLI spawn 失败 rc={p.returncode} model={model}: {out[-500:]}")
            # 只有额度/限流类错误才降级重试；其他错误（凭证、参数、超时）直接退出
            if not _is_quota_error(out):
                break
            log(f"检测到额度/限流错误，降级到下一个模型重试: {label}")
        _note_spawn_failure(label, last_out)
        return False
    except Exception as e:
        log(f"CLI spawn 异常: {e}")
        _note_spawn_failure(label, str(e))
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