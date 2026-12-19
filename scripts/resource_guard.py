#!/usr/bin/env python3
"""
resource_guard.py — NAS 资源保护守护程序（用户级，无需 root）

目的：load / 内存冲高时提前预警 + 软降级，避免宿主机被拖垮。
设计原则（保守、可回滚）：
  * 默认绝不杀进程（KILL_ENABLED=False），root 进程本来也碰不了。
  * 066: KILL_ENABLED 可由环境变量 RESOURCE_GUARD_KILL=1 打开；开时按五条判定
        （四杀一告警）杀非白名单 python3：杀线 available<8% / 单进程 RSS>4.5GiB /
        cmdline 同时含 --start 20160101 与 --end 20231231 的八年一次跑 /
        swap已用>1GiB 且 available<25%；告警线 swap 使用率>70% 只告警不动手。
  * 只操作当前 UID 拥有的进程；白名单进程永不降级。
  * 迟滞(hysteresis)：连续多次超标才升级，避免瞬时尖峰误触发。
  * 告警限流：同类告警 5 分钟内最多一次。
  * 采样极轻：直接读 /proc，不跑 ps/du 等重型命令，自身不成为负担。

分级：
  L0 正常      仅采样
  L1 WATCH     load1>=2×核 或 avail<25% 或 swap>70%  → 记日志 + 告警
  L2 PROTECT   load1>=3×核 或 avail<15%              → renice 非白名单高CPU用户进程(+10) + 清 __pycache__
  L3 CRITICAL  load1>=4×核 或 avail<8%               → 强化告警（仍不杀进程）

用法：
  python3 resource_guard.py             # 前台常驻
  python3 resource_guard.py --selftest  # 自检分级逻辑（不实际动作）
"""
import os
import sys
import time
import json
import shutil
import signal
from pathlib import Path

WS = Path('/vol2/YDL/.openclaw/workspace')
LOG_DIR = WS / 'logs' / 'resource_guard'
STATE_FILE = LOG_DIR / 'state.json'
LOG_FILE = LOG_DIR / 'guard.log'
ALERT_FILE = LOG_DIR / 'ALERT.current'
PID_FILE = LOG_DIR / 'guard.pid'

# ---------- 配置 ----------
CORES = os.cpu_count() or 4
SAMPLE_INTERVAL = 10          # 采样间隔（秒）
HYST_ENTER = 3                # 连续 N 次超标才升级
HYST_EXIT = 3                 # 连续 N 次正常才降级
LOAD_WARN, LOAD_PROTECT, LOAD_CRIT = CORES * 2, CORES * 3, CORES * 4
MEM_WARN, MEM_PROTECT, MEM_CRIT = 25.0, 15.0, 8.0   # available 百分比
SWAP_WARN = 70.0              # swap 已用百分比
ALERT_COOLDOWN = 300          # 同类告警冷却（秒）
RENICE_ENABLED = True
RENICE_DELTA = 10             # nice 增量（只降优先级，安全）
# 066: 可选强制档。环境变量 RESOURCE_GUARD_KILL=1 时才生效（默认关，开时生效）
KILL_ENABLED = os.environ.get('RESOURCE_GUARD_KILL', '').strip().lower() in ('1', 'true', 'yes', 'on')
KILL_AVAIL_PCT = 8.0          # 触发线1: available < 8%
KILL_RSS_GIB = 4.5            # 触发线2: 单进程 RSS > 4.5 GiB（依据: 单年全市场峰值实测 3.60 GiB，留 0.9 GiB 余量，不误杀正经回测）
KILL_SWAP_GIB = 1.0           # 触发线3: swap 已用 > 1 GiB（仅在 available < 25% 时计入；swap 冷页常驻是常态，不能单独当杀线）
KILL_SWAP_GATE_PCT = 25.0     # 触发线3 的闸门: available < 25% 才把 swap 线计入
KILL_TERM_WAIT = 10           # SIGTERM 后等待秒数，未退则 SIGKILL
CLEAN_PYCACHE = True          # 清理 __pycache__（完全可再生）

# 白名单 comm（这些绝不 renice）：openclaw/网关/通道/媒体服务/守护自身
WHITELIST_COMMS = {
    'resource_guard', 'node', 'agent2api-server', 'MainThread',
    'adguardhome', 'dockerd', 'containerd', 'ovs-vswitchd',
}
# cmdline 命中这些关键字的进程也永不降级（股票交易关键进程）
WHITELIST_CMDLINE = {
    'resource_guard', 'auto_stock_alert', '候选股买入信号监控',
    'sim_trade_executor', 'scheduler.py', 'a2a_send',
}
# 可降级的 comm（非白名单且 CPU 高的用户进程）
DEGRADABLE_COMMS = {
    'python3', 'python', 'bun', 'ffmpeg', 'next-server', 'trim-photos',
    'trim-media', 'cloudflared', 'dsmgr', 'xunlei-pan-cli',
}
MY_PID = os.getpid()
MY_UID = os.getuid()
_running = True


def log(msg):
    line = time.strftime('%Y-%m-%d %H:%M:%S') + ' ' + msg
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass
    print(line, flush=True)


def read_metrics():
    """读 /proc，极轻量。返回 dict。"""
    m = {}
    try:
        load1 = float(open('/proc/loadavg').read().split()[0])
        m['load1'] = load1
    except Exception:
        m['load1'] = 0.0
    try:
        info = {}
        for line in open('/proc/meminfo'):
            k, v = line.split(':', 1)
            info[k] = int(v.strip().split()[0])
        total = info.get('MemTotal', 1)
        avail = info.get('MemAvailable', 0)
        sw_total = info.get('SwapTotal', 0)
        sw_free = info.get('SwapFree', 0)
        m['mem_avail_pct'] = round(avail / total * 100, 1) if total else 100.0
        m['swap_used_pct'] = round((sw_total - sw_free) / sw_total * 100, 1) if sw_total else 0.0
        m['mem_avail_mb'] = int(avail / 1024)
        m['swap_used_mb'] = int((sw_total - sw_free) / 1024) if sw_total else 0
    except Exception:
        m['mem_avail_pct'], m['swap_used_pct'], m['mem_avail_mb'] = 100.0, 0.0, 0
        m['swap_used_mb'] = 0
    m['load_norm'] = round(m['load1'] / CORES, 2)
    return m


def raw_level(m):
    """根据指标算原始风险等级 0-3。"""
    ln, ma, sw = m['load_norm'], m['mem_avail_pct'], m['swap_used_pct']
    if ln >= 4 or ma < MEM_CRIT:
        return 3
    if ln >= 3 or ma < MEM_PROTECT:
        return 2
    if ln >= 2 or ma < MEM_WARN or sw > SWAP_WARN:
        return 1
    return 0


def scan_hot_procs(top=5):
    """扫 /proc 找非白名单、当前 UID、CPU 累积较高的进程（轻量，仅 L2 调用）。"""
    procs = []
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == MY_PID:
            continue
        try:
            stat = open(f'/proc/{pid}/stat').read()
            # comm 在括号里，可能含空格，取最后一个 ) 之后
            rparen = stat.rfind(')')
            comm = stat[stat.find('(') + 1:rparen]
            fields = stat[rparen + 2:].split()
            state = fields[0]
            ppid = int(fields[1])
            utime, stime = int(fields[11]), int(fields[12])
            # 检查 owner
            try:
                uid = int(open(f'/proc/{pid}/status').read().split('Uid:')[1].split()[0])
            except Exception:
                continue
            if uid != MY_UID:
                continue
            if comm in WHITELIST_COMMS or comm not in DEGRADABLE_COMMS:
                continue
            if state in ('Z', 'X'):
                continue
            # 按 cmdline 再排除交易关键进程（它们都叫 python3）
            try:
                cmdline = open(f'/proc/{pid}/cmdline', 'rb').read().decode('utf-8', 'ignore')
                if any(k in cmdline for k in WHITELIST_CMDLINE):
                    continue
            except Exception:
                pass
            procs.append({'pid': pid, 'comm': comm, 'ppid': ppid,
                          'ticks': utime + stime})
        except (FileNotFoundError, ProcessLookupError, PermissionError, IndexError, ValueError):
            continue
    procs.sort(key=lambda p: -p['ticks'])
    return procs[:top]


def renice_hot():
    """对非白名单高CPU用户进程降优先级（仅提高 nice，安全）。"""
    if not RENICE_ENABLED:
        log('RENICE 已禁用，跳过')
        return
    try:
        import resource as _r
    except ImportError:
        return
    done = []
    for p in scan_hot_procs():
        try:
            old = os.getpriority(os.PRIO_PROCESS, p['pid'])
            new = min(19, old + RENICE_DELTA)
            if new > old:
                os.setpriority(os.PRIO_PROCESS, p['pid'], new)
                done.append(f"{p['comm']}({p['pid']}) {old}->{new}")
        except (ProcessLookupError, PermissionError, OSError):
            continue
    log('RENICE: ' + ('; '.join(done) if done else '无需降级'))


def clean_pycache():
    """清理工作区内 __pycache__（完全可再生）。"""
    if not CLEAN_PYCACHE:
        return
    n = 0
    try:
        for root, dirs, _ in os.walk(WS):
            if '__pycache__' in dirs:
                d = Path(root) / '__pycache__'
                try:
                    shutil.rmtree(d)
                    n += 1
                except Exception:
                    pass
            # 限制扫描深度，避免遍历超大目录
            if root.count(os.sep) - str(WS).count(os.sep) > 6:
                dirs[:] = []
    except Exception:
        pass
    if n:
        log(f'CLEAN: 清理 {n} 个 __pycache__')


def alert(level, m):
    """限流告警：写日志 + ALERT.current。"""
    now = time.time()
    st = _state
    last = st.get('last_alert', {}).get(str(level), 0)
    if now - last < ALERT_COOLDOWN:
        return
    st.setdefault('last_alert', {})[str(level)] = now
    tag = {1: 'WATCH', 2: 'PROTECT', 3: 'CRITICAL'}[level]
    msg = (f'⚠️ ALERT[{tag}] load1={m["load1"]:.1f}({m["load_norm"]}×核) '
           f'mem_avail={m["mem_avail_pct"]}%({m["mem_avail_mb"]}MB) '
           f'swap={m["swap_used_pct"]}%')
    log(msg)
    try:
        ALERT_FILE.write_text(msg + '\n' + time.strftime('%Y-%m-%d %H:%M:%S') + '\n',
                              encoding='utf-8')
    except Exception:
        pass


def save_state():
    try:
        _state['updated'] = time.strftime('%Y-%m-%d %H:%M:%S')
        STATE_FILE.write_text(json.dumps(_state, ensure_ascii=False, indent=2),
                              encoding='utf-8')
    except Exception:
        pass


def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding='utf-8'))
    except Exception:
        return {}


_state = {}


def on_signal(sig, frame):
    global _running
    _running = False
    log(f'收到信号 {sig}，准备退出')


def step(m):
    """一次采样 + 状态机推进。"""
    lv = raw_level(m)
    cur = _state.get('level', 0)
    up = _state.get('up_count', 0)
    down = _state.get('down_count', 0)

    if lv > cur:
        up, down = (up + 1) if lv == _state.get('pending_level', lv) else 1, 0
        _state['pending_level'] = lv
        if up >= HYST_ENTER:
            log(f'升级 L{cur} -> L{lv} (连续{up}次超标)')
            _state['level'] = lv
            _state['up_count'] = 0
            _state['pending_level'] = 0
            on_level_enter(lv, m)
    elif lv < cur:
        down, up = down + 1, 0
        if down >= HYST_EXIT:
            log(f'降级 L{cur} -> L{lv} (连续{down}次正常)')
            _state['level'] = lv
            _state['down_count'] = 0
            if lv == 0:
                try:
                    ALERT_FILE.unlink(missing_ok=True)
                except Exception:
                    pass
    else:
        up, down = 0, 0
        _state['pending_level'] = 0

    _state['up_count'], _state['down_count'] = up, down
    _state['last_metrics'] = m
    save_state()


def on_level_enter(lv, m):
    if lv >= 1:
        alert(lv, m)
    if lv >= 2:
        renice_hot()
        clean_pycache()
    if lv >= 3:
        # 强化告警：仍不杀进程
        log('L3 CRITICAL: 仅强化告警，KILL_ENABLED=' + str(KILL_ENABLED))
        if KILL_ENABLED:
            log('KILL_ENABLED=true 但守护程序默认不执行杀进程；请人工介入')


def _proc_rss_kb(pid):
    """读 /proc/<pid>/status 的 VmRSS（kB）；读不到返回 0。"""
    try:
        for line in open(f'/proc/{pid}/status'):
            if line.startswith('VmRSS:'):
                return int(line.split()[1])
    except Exception:
        pass
    return 0


def scan_python_procs():
    """列当前 UID 的 python 进程（含 RSS），跳过自身与白名单。"""
    out = []
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == MY_PID:
            continue
        try:
            comm = open(f'/proc/{pid}/comm').read().strip()
            if comm not in ('python3', 'python') or comm in WHITELIST_COMMS:
                continue
            try:
                uid = int(open(f'/proc/{pid}/status').read().split('Uid:')[1].split()[0])
            except Exception:
                continue
            if uid != MY_UID:
                continue
            cmdline = open(f'/proc/{pid}/cmdline', 'rb').read().decode('utf-8', 'ignore').replace('\x00', ' ').strip()
            if any(k in cmdline for k in WHITELIST_CMDLINE):
                continue
            out.append({'pid': pid, 'comm': comm, 'rss_kb': _proc_rss_kb(pid),
                        'cmdline': cmdline[:200]})
        except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError, IndexError):
            continue
    out.sort(key=lambda p: -p['rss_kb'])
    return out


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill_python_proc(p, m, trigger):
    """066: 先 SIGTERM，等 KILL_TERM_WAIT 秒未退再 SIGKILL。日志写 PID/RSS/available/触发线。"""
    pid = p['pid']
    rss_gib = round(p['rss_kb'] / 1024 / 1024, 2)
    log(f"KILL[{trigger}] pid={pid} comm={p['comm']} rss={rss_gib}GiB "
        f"avail={m['mem_avail_pct']}%({m['mem_avail_mb']}MB) "
        f"swap_used={m.get('swap_used_mb', 0)}MB")
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except PermissionError:
        log(f"KILL[{trigger}] pid={pid} SIGTERM 无权限，跳过")
        return
    for _ in range(KILL_TERM_WAIT):
        time.sleep(1)
        if not _pid_alive(pid):
            log(f"KILL[{trigger}] pid={pid} 已退出(SIGTERM)")
            return
    try:
        os.kill(pid, signal.SIGKILL)
        log(f"KILL[{trigger}] pid={pid} SIGTERM 后 {KILL_TERM_WAIT}s 未退 -> 已发 SIGKILL")
    except ProcessLookupError:
        log(f"KILL[{trigger}] pid={pid} 在 SIGKILL 前已退出")
    except PermissionError:
        log(f"KILL[{trigger}] pid={pid} SIGKILL 无权限")


def enforce_kill(m):
    """066: 可选强制档。KILL_ENABLED 默认 False（环境变量 RESOURCE_GUARD_KILL=1 开）。
    五条判定（四杀一告警）任一即动手：杀线 available < 8% / 单进程 RSS > 4.5 GiB /
    cmdline 同时含 --start 20160101 与 --end 20231231（八年一次跑） /
    swap 已用 > 1 GiB 且 available < 25%（swap 线带闸门，裁定 B）；告警线 swap>70% 只告警。"""
    if not KILL_ENABLED:
        return
    procs = scan_python_procs()
    if not procs:
        return
    for p in procs:
        if '--start 20160101' in p['cmdline'] and '--end 20231231' in p['cmdline']:
            _kill_python_proc(p, m, 'full-range')
            return
    for p in procs:
        if p['rss_kb'] / 1024 / 1024 > KILL_RSS_GIB:
            _kill_python_proc(p, m, 'rss>%sGiB' % KILL_RSS_GIB)
            return
    if m['mem_avail_pct'] < KILL_AVAIL_PCT:
        _kill_python_proc(procs[0], m, 'avail<8%')
        return
    if m['mem_avail_pct'] < KILL_SWAP_GATE_PCT and m.get('swap_used_mb', 0) > KILL_SWAP_GIB * 1024:
        _kill_python_proc(procs[0], m, 'swap>1GiB&avail<25%')
        return


def selftest():
    print('=== resource_guard 自检 ===')
    print(f'核数={CORES} 阈值 load(倍)={LOAD_WARN//CORES}/{LOAD_PROTECT//CORES}/{LOAD_CRIT//CORES} '
          f'mem%={MEM_WARN}/{MEM_PROTECT}/{MEM_CRIT}')
    cases = [
        ({'load_norm': 0.5, 'mem_avail_pct': 80, 'swap_used_pct': 5}, 0),
        ({'load_norm': 2.1, 'mem_avail_pct': 60, 'swap_used_pct': 5}, 1),
        ({'load_norm': 3.2, 'mem_avail_pct': 50, 'swap_used_pct': 5}, 2),
        ({'load_norm': 4.5, 'mem_avail_pct': 40, 'swap_used_pct': 5}, 3),
        ({'load_norm': 1.0, 'mem_avail_pct': 7, 'swap_used_pct': 5}, 3),
        ({'load_norm': 1.0, 'mem_avail_pct': 10, 'swap_used_pct': 5}, 2),
        ({'load_norm': 1.0, 'mem_avail_pct': 60, 'swap_used_pct': 80}, 1),
    ]
    ok = True
    for m, expect in cases:
        m.setdefault('load1', m['load_norm'] * CORES)
        got = raw_level(m)
        flag = 'OK' if got == expect else 'FAIL'
        if got != expect:
            ok = False
        print(f'  {flag}: load_norm={m["load_norm"]} mem={m["mem_avail_pct"]}% '
              f'swap={m["swap_used_pct"]}% -> L{got} (期望 L{expect})')
    hot = scan_hot_procs()
    print(f'  当前可降级候选进程 {len(hot)} 个: ' +
          (', '.join(f"{p['comm']}({p['pid']})" for p in hot) or '无'))
    print('  实测指标:', read_metrics())
    print('自检', 'PASS' if ok else 'FAIL')
    return 0 if ok else 1


def main():
    global _state
    if '--selftest' in sys.argv:
        sys.exit(selftest())
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(MY_PID), encoding='utf-8')
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    _state = load_state()
    log(f'=== resource_guard 启动 pid={MY_PID} uid={MY_UID} cores={CORES} '
        f'interval={SAMPLE_INTERVAL}s ===')
    log(f'配置: load阈值(倍)={LOAD_WARN//CORES}/{LOAD_PROTECT//CORES}/{LOAD_CRIT//CORES} '
        f'mem%={MEM_WARN}/{MEM_PROTECT}/{MEM_CRIT} swap%={SWAP_WARN} '
        f'renice={RENICE_ENABLED} kill={KILL_ENABLED}')
    while _running:
        try:
            m = read_metrics()
            step(m)
            enforce_kill(m)
        except Exception as e:
            log('采样异常: ' + repr(e))
        # 分段 sleep 以便响应信号
        for _ in range(SAMPLE_INTERVAL):
            if not _running:
                break
            time.sleep(1)
    try:
        PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    save_state()
    log('=== resource_guard 退出 ===')


if __name__ == '__main__':
    main()
