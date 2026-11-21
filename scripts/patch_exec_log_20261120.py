#!/usr/bin/env python3
"""修复 sim_trade_executor.py：trade_log 空节暴涨 + 运行日志无轮转

根因（守卫恒真，从未生效）：
    md = f"\n---\n\n## 🤖 自动执行 {now}\n\n"
    if md.strip() != f"\n---\n\n## 🤖 自动执行 {now}\n\n":
左边 strip() 剥了首尾空白、右边没剥 -> 必然不相等；且两次 datetime.now() 跨秒。
结果：15 秒轮询每轮写一个空小节，单日 1067 节 / 40KB。

方案：事件流与心跳彻底分离（不是单纯节流）
1. md 只承载真实事件；标题统一由 write_trade_log 生成
2. 只有 md 非空才写 trade_log -> 交易日志变成纯事件流
3. 高频轮询噪音降级为 log_quiet（仅 SIM_VERBOSE=1 记录）
4. 运行日志 2MB 轮转
5. 常驻模式加 10 分钟心跳（只进运行日志）
6. 清理当日 trade_log 里的历史空节
"""
import pathlib
import re

P = pathlib.Path("/home/YDL/.openclaw/workspace/scripts/sim_trade_executor.py")
LOG = pathlib.Path("/home/YDL/.openclaw/workspace/a_stock_plan/simulated/trade_log_2026-11-20.md")
src = P.read_text(encoding="utf-8")
orig_len = len(src)
R = []

old1 = r'''def log(msg):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line)
    try:
        with open(f"{WORKSPACE}/logs/sim_executor.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass'''
new1 = r'''MAX_LOG_BYTES = 2 * 1024 * 1024      # 运行日志轮转阈值 2MB


def log(msg):
    """写运行日志。2026-11-20 改造：加大小轮转。

    15 秒轮询下每天可产生 4000+ 行噪音，不轮转会无限增长。
    """
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line)
    try:
        lp = Path(f"{WORKSPACE}/logs/sim_executor.log")
        if lp.exists() and lp.stat().st_size > MAX_LOG_BYTES:
            old = lp.with_suffix(".log.1")
            if old.exists():
                old.unlink()
            lp.replace(old)
        with lp.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def log_quiet(msg):
    """仅在 SIM_VERBOSE=1 时记录。用于 15 秒轮询级别的高频噪音。"""
    if os.environ.get("SIM_VERBOSE") == "1":
        log(msg)'''

old2 = r'''def write_trade_log(entry_md, date_str):
    p = TRADE_LOG_DIR / f"trade_log_{date_str}.md"
    if p.exists():
        with p.open("a", encoding="utf-8") as f:
            f.write(entry_md)
    else:
        p.write_text(f"# 🎯 模拟盘交易日志 — {date_str}\n" + entry_md, encoding="utf-8")'''
new2 = r'''def write_trade_log(entry_md, date_str):
    """写交易日志。2026-11-20 改造：标题在此统一生成。

    原实现由调用方预置标题，调用方无法判断本轮是否有真实事件，
    空事件也写节。现在调用方只在有事件时调用本函数。
    """
    p = TRADE_LOG_DIR / f"trade_log_{date_str}.md"
    header = f"\n---\n\n## 🤖 自动执行 {datetime.now().strftime('%H:%M:%S')}\n\n"
    if p.exists():
        with p.open("a", encoding="utf-8") as f:
            f.write(header + entry_md)
    else:
        p.write_text(f"# 🎯 模拟盘交易日志 — {date_str}\n" + header + entry_md, encoding="utf-8")'''

old3 = r'''    if not pending:
        log("无待执行指令（仍执行自动止损/止盈检查）")'''
new3 = r'''    if not pending:
        log_quiet("无待执行指令（仍执行自动止损/止盈检查）")'''

old4 = r'''    date_str = datetime.now().strftime("%Y-%m-%d")
    md = f"\n---\n\n## 🤖 自动执行 {datetime.now().strftime('%H:%M:%S')}\n\n"
    notify = []'''
new4 = r'''    date_str = datetime.now().strftime("%Y-%m-%d")
    # 2026-11-20 修复：md 只承载真实事件内容，标题交给 write_trade_log 生成。
    # 原实现 md 预置标题后用 md.strip() != 同一模板判断是否有事件——
    # 该守卫恒真（strip 口径不一致，且两次 datetime.now() 跨秒），
    # 导致 15 秒轮询每轮都写一个空小节，单日 1067 节 / 40KB。
    md = ""
    notify = []'''

old5 = r'''    if md.strip() != f"\n---\n\n## 🤖 自动执行 {datetime.now().strftime('%H:%M:%S')}\n\n":
        write_trade_log(md, date_str)'''
new5 = r'''    # 只在真正有成交 / 止损事件时写 trade_log（纯事件流）
    if md.strip():
        write_trade_log(md, date_str)'''

old6 = r'''    log(f"执行完成，交易通知 {len(notify)} 条")
    return len(notify)'''
new6 = r'''    log_quiet(f"执行完成，交易通知 {len(notify)} 条")
    if notify:
        log(f"✅ 执行完成，产生 {len(notify)} 条交易通知")
    return len(notify)'''

old7 = r'''    log(f"常驻监控启动 PID {os.getpid()}，扫描间隔 {interval}s")
    while True:
        try:
            execute()
        except Exception as e:
            log(f"watch 轮询异常: {e}")
        time.sleep(interval)'''
new7 = r'''    log(f"常驻监控启动 PID {os.getpid()}，扫描间隔 {interval}s")
    last_heartbeat = time.time()
    while True:
        try:
            execute()
        except Exception as e:
            log(f"watch 轮询异常: {e}")
        # 心跳：每 10 分钟一条，证明常驻进程活着（只进运行日志，不写 trade_log）
        now_t = time.time()
        if now_t - last_heartbeat >= 600:
            last_heartbeat = now_t
            log(f"💓 常驻监控心跳（{interval}s 轮询中）")
        time.sleep(interval)'''

for i, (old, new) in enumerate(
    [(old1, new1), (old2, new2), (old3, new3), (old4, new4), (old5, new5), (old6, new6), (old7, new7)], 1
):
    if old not in src:
        raise SystemExit(f"FAIL: patch #{i} anchor not found")
    src = src.replace(old, new, 1)
    print(f"patch #{i} OK")

P.write_text(src, encoding="utf-8")
print(f"sim_trade_executor.py: {orig_len} -> {len(src)} chars")

# ---- 清理当日 trade_log 里的历史空节 ----
if LOG.exists():
    text = LOG.read_text(encoding="utf-8")
    before = len(text)
    # 空节形如：一行分隔线 + 一行标题 + 空白，后接下一个分隔线或文件尾
    cleaned = re.sub(
        r"\n---\n\n## 🤖 自动执行 \d{2}:\d{2}:\d{2}\n\n(?=\n---\n\n## 🤖 自动执行|\Z)",
        "",
        text,
    )
    LOG.write_text(cleaned, encoding="utf-8")
    n_before = text.count("## 🤖 自动执行")
    n_after = cleaned.count("## 🤖 自动执行")
    print(f"trade_log 空节清理: {n_before} -> {n_after} 个自动执行小节, {before} -> {len(cleaned)} chars")
