#!/usr/bin/env python3
"""A2A 收单监控检查器（本地 OpenClaw agent DB 只读）

用途：检测「龙爪 → 灵爪」是否有新的 a2a 任务派单，并把结果交给调度器。

两种模式：
  --peek    只读探测：不改状态文件，输出 JSON（新任务列表）。给 automations 的
            condition trigger 用，避免每次 tick 都烧模型。
  --consume 消费模式：更新状态文件，输出可直接投递飞书的中文通知文本。
            给 automations 的 command payload 用（零模型成本）。

数据源：本机 OpenClaw agent DB 的 transcript_events（message_role='user'）
        过滤 channel='a2a' 的会话。
        不用 SSH 141 —— 任务入库即代表已投递到本机 agent，比对端 audit 更早。
"""
import argparse
import datetime
import json
import os
import sqlite3
import subprocess
import sys
import zstandard

DB = "/vol2/YDL/.openclaw/agents/main/agent/openclaw-agent.sqlite"
STATE = "/vol2/YDL/.openclaw/workspace/cache_temp/a2a_watch_state.json"
LCM_DB = "/vol2/YDL/.openclaw/lcm.db"
# 绝对路径：cron/command payload 触发时环境 PATH 受限，不能依赖裸 `openclaw`。
OPENCLAW_BIN = "/vol2/YDL/.npm-global/bin/openclaw"
TZ = datetime.timezone(datetime.timedelta(hours=8))
GRACE_MS = 5000          # 状态推进留 5s 余量，避免提交时刻与读取时刻错位漏单
MAX_REPORTED = 20
FIRST_RUN_WINDOW_MS = 15 * 60 * 1000   # 首次运行回看 15 分钟


def _decompress(raw):
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return None


def _sender_of(event):
    """提取 A2A 入站消息的发送方 peer 名（tianshi / longclaw / …）。

    真实身份在 message.__openclaw.senderId（实测 2026-12-06）。取不到返回空串。
    """
    if not isinstance(event, dict):
        return ""
    msg = event.get("message") or {}
    oc = msg.get("__openclaw") or {}
    sid = oc.get("senderId") or oc.get("senderName") or ""
    return str(sid).strip()


def _text_of(event):
    if not isinstance(event, dict) or event.get("type") != "message":
        return ""
    msg = event.get("message") or {}
    if msg.get("role") != "user":
        return ""
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            (p.get("text") or "") for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        )
    return ""


def _load_state(path=STATE):
    try:
        with open(path) as f:
            st = json.load(f)
        if isinstance(st, dict):
            return st
    except Exception:
        pass
    return {}


def _save_state(st, path=STATE):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, path)


def _clean(text):
    """过滤掉框架注入的行（压缩后的 Context: 续跑提示、memory plugin 提示）。"""
    t = (text or "").strip()
    if not t:
        return ""
    if t.startswith("Context:"):
        return ""
    if "active_memory_plugin" in t[:200]:
        return ""
    # 工具结果（exec 输出）会作为 user 角色事件落库，不是龙爪派单 —— 必须过滤，
    # 否则老大会收到「Exec completed ...」这种噪音推送（实测 2026-12-02 13:06）。
    if t.startswith("Exec completed"):
        return ""
    # 框架续跑提示：a2a 会话病态空转时系统会反复注入这条，成对出现，
    # 不是 peer 的真实派单。实测 2026-12-09 01:2x-01:3x 每 5 分钟刷屏 10 条。
    if t.startswith("Continue the current task from the existing transcript"):
        return ""
    # 上下文体检/压缩警告：那是收单监控自己的 announce 内容被二次采集成 user 事件，
    # 不能当新消息再推送（否则自我循环刷屏）。
    if t.startswith("⚠️ 上下文压缩未成功") or t.startswith("⚠️ 上下文体检"):
        return ""
    return t


def collect(since_ms, db_path=DB):
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    con.execute("PRAGMA query_only=ON")
    dec = zstandard.ZstdDecompressor()
    rows = con.execute(
        """
        SELECT t.session_id, t.seq, t.created_at, t.event_json, t.event_zstd, w.session_key
        FROM transcript_events t
        JOIN session_windows w ON w.session_id = t.session_id
        WHERE w.channel = 'a2a'
          AND t.message_role = 'user'
          AND t.created_at > ?
        ORDER BY t.created_at ASC
        """,
        (since_ms,),
    ).fetchall()
    out = []
    for sid, seq, created_at, ej, ez, skey in rows:
        raw = ej.encode() if ej else (dec.decompress(ez) if ez else None)
        if raw is None:
            continue
        ev = _decompress(raw)
        text = _clean(_text_of(ev))
        if not text:
            continue
        ctx = skey.split("ctx-")[-1] if "ctx-" in skey else skey
        out.append({
            "ts": created_at,
            "key": f"{sid}:{seq}",
            "ctx": ctx,
            "sender": _sender_of(ev),
            "text": text,
        })
    con.close()
    return out


def _latest_a2a_session_key():
    """最近一个有活动的 a2a 会话的 session_key（用于查 LCM 上下文与压缩）。"""
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
    con.execute("PRAGMA query_only=ON")
    try:
        row = con.execute(
            """
            SELECT w.session_key FROM transcript_events t
            JOIN session_windows w ON w.session_id = t.session_id
            WHERE w.channel = 'a2a'
            GROUP BY t.session_id
            ORDER BY max(t.created_at) DESC LIMIT 1
            """
        ).fetchone()
    finally:
        con.close()
    return row[0] if row else None


def latest_session_usage():
    """读最近一个 a2a 会话的**真实当前上下文** token 数。

    旧实现是「把该 session 从建立起所有事件文本累加 ×0.6」，那算的是历史总量，
    不是当前 prompt —— 结果报出 863k 这种假数字，而真实上下文只有 18k
    （2026-12-03 定位）。现改为读 LCM 数据库的 context_items：
    压缩后的上下文 = summary 项 + 保留的 message 项，这才是真正会发给模型的东西。

    返回 {"estTokens": int, "source": "lcm"|"transcript", "items": int}；查不到返回 None。
    """
    key = _latest_a2a_session_key()
    if not key:
        return None

    # 主路径：LCM 上下文（压缩后真实占用）
    try:
        con = sqlite3.connect(f"file:{LCM_DB}?mode=ro", uri=True, timeout=10)
        con.execute("PRAGMA query_only=ON")
        try:
            row = con.execute(
                "SELECT conversation_id FROM conversations WHERE session_key=? AND active=1 "
                "ORDER BY conversation_id DESC LIMIT 1",
                (key,),
            ).fetchone()
            if row:
                cid = row[0]
                total = 0
                items = con.execute(
                    "SELECT item_type, message_id, summary_id FROM context_items "
                    "WHERE conversation_id=?",
                    (cid,),
                ).fetchall()
                for _itype, mid, sid in items:
                    if mid is not None:
                        r = con.execute(
                            "SELECT token_count FROM messages WHERE message_id=?", (mid,)
                        ).fetchone()
                    else:
                        r = con.execute(
                            "SELECT token_count FROM summaries WHERE summary_id=?", (sid,)
                        ).fetchone()
                    if r and r[0]:
                        total += r[0]
                if items:
                    return {"estTokens": total, "source": "lcm", "items": len(items)}
        finally:
            con.close()
    except Exception:
        pass

    # 兜底：没有 LCM 记录时，只算最近一轮（最后一条 user 之后），不再累加全部历史
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
        con.execute("PRAGMA query_only=ON")
        dec = zstandard.ZstdDecompressor()
        sid = con.execute(
            "SELECT t.session_id FROM transcript_events t "
            "JOIN session_windows w ON w.session_id = t.session_id "
            "WHERE w.channel='a2a' GROUP BY t.session_id "
            "ORDER BY max(t.created_at) DESC LIMIT 1"
        ).fetchone()
        if not sid:
            con.close()
            return None
        events = []
        for ej, ez in con.execute(
            "SELECT event_json, event_zstd FROM transcript_events "
            "WHERE session_id=? ORDER BY seq",
            (sid[0],),
        ):
            raw = ej.encode() if ej else (dec.decompress(ez) if ez else None)
            if raw is None:
                continue
            try:
                events.append(json.loads(raw.decode("utf-8", "replace")))
            except Exception:
                continue
        con.close()
        # 只保留最后一个 user 事件之后的部分（= 当前这一轮的 prompt）
        start = 0
        for i in range(len(events) - 1, -1, -1):
            m = events[i].get("message") or {}
            if m.get("role") == "user":
                start = i
                break
        total = 0
        for j in events[start:]:
            content = (j.get("message") or {}).get("content")
            if isinstance(content, str):
                total += len(content)
            elif isinstance(content, list):
                total += sum(len(p.get("text") or "") for p in content if isinstance(p, dict))
        return {"estTokens": int(total * 0.6), "source": "transcript", "items": len(events) - start}
    except Exception:
        return None


def auto_compact(threshold_tokens=150000, keep_lines=None):
    """真实上下文超过阈值时压缩最近的 a2a 会话。

    背景：a2a 会话上下文持续累积，MiniMax-M2.7 的 prompt 预算是 176,608，
    超限会触发 context-overflow 让任务中途失败。老大在飞书看不到 a2a 会话，
    无法自行 /new —— 必须由本脚本代劳。

    2026-12-03 修正两处：
      1. 判断依据改为 LCM 的真实当前上下文（latest_session_usage），
         不再用「历史累计字节 ×0.6」——那会误报 863k 而真实只有 18k。
      2. 优先走 LCM 摘要压缩（`sessions compact` 不带 --max-lines），
         它会调模型生成摘要、保留语义；只有 LCM 不可用时才退回 --max-lines 硬截断。
    阈值取 150k：留 26k 余量给模型输出，比 176.6k 早一步介入。
    """
    usage = latest_session_usage()
    if not usage or usage["estTokens"] <= threshold_tokens:
        return None
    key = _latest_a2a_session_key()
    if not key:
        return None

    before = usage["estTokens"]

    # 主路径：LCM 摘要压缩（有语义，保留决策/路径/哈希）
    try:
        r = subprocess.run(
            [OPENCLAW_BIN, "sessions", "compact", key, "--json"],
            capture_output=True, text=True, timeout=300,
        )
        if r.returncode == 0:
            after = latest_session_usage()
            return {"key": key, "before": before, "ok": True,
                    "mode": "lcm-summary",
                    "after": after["estTokens"] if after else None}
    except Exception:
        pass

    # 兜底：硬截断（只在 LCM 压缩失败/不可用时用，会丢细节）
    if keep_lines:
        try:
            r = subprocess.run(
                [OPENCLAW_BIN, "sessions", "compact", key,
                 "--max-lines", str(keep_lines), "--json"],
                capture_output=True, text=True, timeout=180,
            )
            if r.returncode == 0:
                return {"key": key, "before": before, "ok": True, "mode": "truncate"}
            return {"key": key, "before": before, "ok": False,
                    "err": (r.stderr or "")[-200:]}
        except Exception as e:
            return {"key": key, "before": before, "ok": False, "err": str(e)[:200]}

    return {"key": key, "before": before, "ok": False,
            "err": "LCM 压缩未成功且未启用硬截断兜底"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--peek", action="store_true")
    ap.add_argument("--consume", action="store_true")
    ap.add_argument("--state", default=STATE)
    ap.add_argument("--db", default=DB)
    args = ap.parse_args()
    if not args.peek and not args.consume:
        args.peek = True
    args.state = args.state

    st = _load_state(args.state)
    reported = list(st.get("reported") or [])
    last_ts = int(st.get("lastTs") or 0)

    if not last_ts:
        # 首次运行：不追溯历史，只回看 15 分钟窗口
        since = int(datetime.datetime.now(TZ).timestamp() * 1000) - FIRST_RUN_WINDOW_MS
    else:
        since = last_ts - GRACE_MS

    try:
        items = collect(since, args.db)
    except Exception as e:
        if args.consume:
            print(f"⚠️ A2A 收单监控检查失败：{type(e).__name__}: {e}")
            return 1
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        return 0

    fresh = [it for it in items if it["key"] not in set(reported)]

    if args.peek:
        print(json.dumps({"ok": True, "now": int(datetime.datetime.now(TZ).timestamp() * 1000),
                          "count": len(fresh), "items": fresh[:5]}, ensure_ascii=False))
        return 0

    # consume：更新状态
    now = int(datetime.datetime.now(TZ).timestamp() * 1000)
    st["lastTs"] = now
    if not last_ts:
        # 首次运行：回看窗口内的历史项全部计入基线，不作为“新任务”上报
        fresh = []
        st["reported"] = [it["key"] for it in items][-MAX_REPORTED:]
    else:
        new_reported = reported + [it["key"] for it in fresh]
        st["reported"] = new_reported[-MAX_REPORTED:]
    _save_state(st, args.state)

    if not fresh:
        # 无新任务：输出静默令牌，调度器不向聊天投递任何内容
        print("NO_REPLY")
        return 0

    # 发送方标签：按 __openclaw.senderId 动态生成，不再写死龙爪
    name_map = {"longclaw": "🐉 龙爪", "longclaw-main": "🐉 龙爪", "tianshi": "⏰ 天时"}
    senders = {it.get("sender", "") for it in fresh}
    labels = [name_map.get(s, f"🤖 {s}" if s else "❓ 未知 peer") for s in senders]
    header_who = "、".join(sorted(set(labels))) if labels else "未知 peer"

    lines = []
    for it in fresh[:10]:
        t = datetime.datetime.fromtimestamp(it["ts"] / 1000, datetime.timezone.utc).astimezone(TZ)
        body = it["text"].replace("\r", "")
        if len(body) > 400:
            body = body[:400] + "…"
        s = it.get("sender", "")
        tag = name_map.get(s, f"🤖 {s}" if s else "未知 peer")
        lines.append(f"• {t.strftime('%m-%d %H:%M:%S')}｜{tag}｜{body}")
    more = f"\n（另有 {len(fresh) - 10} 条未展开）" if len(fresh) > 10 else ""

    compacted = auto_compact()
    warn = ""
    usage = latest_session_usage()
    if compacted:
        if compacted.get("ok"):
            after = compacted.get("after")
            after_s = f"{after:,}" if isinstance(after, int) else "?"
            mode = compacted.get("mode", "")
            tag = "LCM 摘要压缩" if mode == "lcm-summary" else "硬截断（会丢细节）"
            warn += (f"\n🧹 已自动压缩该 a2a 会话（{compacted['before']:,} → {after_s} token，{tag}），"
                     f"老大无需操作。\n")
        else:
            warn += (f"\n⚠️ 上下文压缩未成功：{compacted.get('err','未知错误')}\n")
    # 150k 才告警（真实上下文口径），留 26k 余量给模型输出
    if usage and usage["estTokens"] > 150000:
        src = "LCM 上下文" if usage.get("source") == "lcm" else "最近一轮"
        warn += (f"\n⚠️ 上下文体检：最近 a2a 会话{src}约 {usage['estTokens']:,} token，"
                f"接近 176k 上限（MiniMax-M2.7）。"
                f"老大无需操作（飞书侧看不到该会话），灵爪会自行压缩该会话后继续。")

    print(f"{header_who} 发来新消息（A2A · {len(fresh)} 条）\n" + "\n".join(lines) + more + warn)
    return 0


if __name__ == "__main__":
    sys.exit(main())
