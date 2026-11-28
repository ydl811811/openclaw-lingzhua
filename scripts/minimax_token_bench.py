#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MiniMax 三模型 token 消耗对照基准 v2

目的：在「与生产一致」的设置下（max_tokens 放开到真实配置、带工具定义的多轮 agent 任务），
实测 MiniMax-M3 / MiniMax-M3.1-Flash / MiniMax-M3.1-Flash-Preview 的 token 消耗差异，
并定位差异来源（prompt 回灌 / 推理 token / 缓存命中）。

用法：
  python3 minimax_token_bench.py                 # 标准跑（每配置 2 次取均值）
  python3 minimax_token_bench.py --quick         # 每配置 1 次
  python3 minimax_token_bench.py --max-tokens 131072
输出：reports/minimax_bench/YYYY-MM-DD_HHMM.json + 同名 .md

注意：MiniMax M3 系列的思维链在 openai-completions 通道里可能以
  1) content 内联 <think>...</think>（M3 常见）
  2) assistant.reasoning_content 字段（M3.1 系列常见）
两种形式出现。二者都会被下一轮当成上下文重新发送，这是多轮场景 token 暴涨的主因。
"""

import argparse
import json
import os
import statistics
import time
import urllib.request
from datetime import datetime

CONFIG = "/home/YDL/.openclaw/openclaw.json"
OUT_DIR = "/home/YDL/.openclaw/workspace/reports/minimax_bench"
BASE = "https://api.minimaxi.com/v1/chat/completions"
MODELS = ["MiniMax-M3", "MiniMax-M3.1-Flash", "MiniMax-M3.1-Flash-Preview"]
CONTROL = "MiniMax-M2.7"   # 非推理型对照组

# 生产里 OpenClaw 会带上的工具定义（简化版，用于触发 tool-call 回合）
TOOLS = [{
    "type": "function",
    "function": {
        "name": "get_quote",
        "description": "查询A股/ETF实时行情",
        "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]},
    },
}]

SYSTEM = ("你是灵爪，A股交易助手。回答简洁，每次不超过40字。"
          "需要行情时调用 get_quote。")

ROUND_QUERIES = [
    "查一下513050现在多少价",
    "再看看513120",
    "这两只哪个更强",
    "我4只ETF合计浮盈多少",
    "明天怎么操作",
]

LONG_DOC = "以下是风控手册，请阅读后回答。\n" + "\n".join(
    f"第{i}条：账户回撤达到 {i}% 时执行第 {i % 7 + 1} 级风控检查，"
    f"检查项含持仓集中度、行业暴露、止损单有效性，责任人为风控组第 {i % 5 + 1} 号。"
    for i in range(1, 180)
)

SINGLE_TASKS = [
    ("S1短问答", [{"role": "user", "content": "用一句话解释为什么天空是蓝色的。"}]),
    ("S2写代码", [{"role": "user", "content": "写 Python 函数 quick_sort(arr)，只输出代码。"}]),
    ("S3长上下文", [{"role": "system", "content": LONG_DOC},
                    {"role": "user", "content": "第137条的回撤阈值和责任人是几号？只回数字。"}]),
    ("S4投研分析", [{"role": "user", "content":
        "持仓4只ETF：513050浮盈5.2%、513120浮盈9%、159326浮盈4.9%、159299浮盈0.4%。"
        "今日恒生科技+1.26%，布油+5%，30年美债5.27%创19年新高。给出明日每只的仓位建议和理由，200字内。"}]),
]

# 配置矩阵：模型 × 思考控制
CONFIGS = [
    ("MiniMax-M3", {}, "默认(adaptive)"),
    ("MiniMax-M3", {"thinking": {"type": "disabled"}}, "思考关闭"),
    ("MiniMax-M3.1-Flash", {}, "默认"),
    ("MiniMax-M3.1-Flash", {"reasoning_effort": "low"}, "effort=low"),
    ("MiniMax-M3.1-Flash-Preview", {}, "默认"),
    ("MiniMax-M3.1-Flash-Preview", {"reasoning_effort": "low"}, "effort=low"),
    (CONTROL, {}, "默认(非推理)"),
]


def api_key():
    return json.load(open(CONFIG))["models"]["providers"]["minimax"]["apiKey"]


def call(key, model, messages, max_tokens, extra=None, tools=None, timeout=900):
    body = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if tools:
        body["tools"] = tools
    if extra:
        body.update(extra)
    req = urllib.request.Request(
        BASE, data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except Exception as e:
        msg = ""
        if hasattr(e, "read"):
            try:
                msg = e.read().decode()[:200]
            except Exception:
                pass
        return {"error": f"{e} {msg}".strip()[:200], "seconds": round(time.time() - t0, 1)}

    dt = round(time.time() - t0, 1)
    u = data.get("usage") or {}
    det = u.get("completion_tokens_details") or {}
    pdet = u.get("prompt_tokens_details") or {}
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content = msg.get("content") or ""
    # M3 把思维链塞进 content 的 <think> 标签
    inline_think = content.split("</think>")[0] if "<think>" in content else ""
    visible = content.replace(inline_think, "", 1) if inline_think else content
    return {
        "seconds": dt,
        "prompt": u.get("prompt_tokens") or 0,
        "cached": pdet.get("cached_tokens") or 0,
        "completion": u.get("completion_tokens") or 0,
        "reasoning": det.get("reasoning_tokens") or 0,
        "total": u.get("total_tokens") or 0,
        "visible_chars": len(visible.strip()),
        "inline_think_chars": len(inline_think),
        "rc_chars": len(msg.get("reasoning_content") or ""),
        "finish": choice.get("finish_reason"),
        "tool_calls": len(msg.get("tool_calls") or []),
        "_msg": msg,
    }


def strip_private(r):
    return {k: v for k, v in r.items() if not k.startswith("_")}


def bench_single(key, model, extra, max_tokens, reps):
    out = {}
    for tid, msgs in SINGLE_TASKS:
        samples = [strip_private(call(key, model, msgs, max_tokens, extra)) for _ in range(reps)]
        ok = [s for s in samples if "error" not in s]
        if not ok:
            out[tid] = {"error": samples[0].get("error")}
            continue
        agg = {k: int(statistics.mean([s[k] for s in ok]))
               for k in ("prompt", "cached", "completion", "reasoning", "total",
                         "visible_chars", "inline_think_chars", "rc_chars")}
        agg["seconds"] = round(statistics.mean([s["seconds"] for s in ok]), 1)
        agg["samples"] = len(ok)
        out[tid] = agg
    return out


def bench_rounds(key, model, extra, max_tokens, replay_reasoning=True):
    """模拟 OpenClaw 多轮 agent 会话：每轮把上一轮的思维链回灌进历史。"""
    msgs = [{"role": "system", "content": SYSTEM}]
    rows = []
    for q in ROUND_QUERIES:
        msgs.append({"role": "user", "content": q})
        r = call(key, model, msgs, max_tokens, extra, tools=TOOLS)
        if "error" in r:
            rows.append({"error": r["error"]})
            break
        m = r["_msg"]
        content = m.get("content") or ""
        rc = m.get("reasoning_content") or ""
        if "<think>" in content:   # 内联思维链会被当作正文回灌
            rc = rc or content.split("</think>")[0].replace("<think>", "")
            content = content.split("</think>")[-1]
        am = {"role": "assistant", "content": content}
        if m.get("tool_calls"):
            am["tool_calls"] = m["tool_calls"]
            am["tool_call_id"] = None
        if replay_reasoning and rc.strip():
            am["reasoning_content"] = rc.strip()
        msgs.append({k: v for k, v in am.items() if v is not None})
        if m.get("tool_calls"):   # 补一条工具结果，保持历史合法
            msgs[-1] = {"role": "assistant", "content": content or "",
                        "tool_calls": m["tool_calls"], "reasoning_content": rc.strip()}
            for tc in m["tool_calls"]:
                msgs.append({"role": "tool", "tool_call_id": tc.get("id"),
                             "content": '{"code":"513050","price":1.175,"chg":1.29}'})
        rows.append({"round": len(rows) + 1, "prompt": r["prompt"], "cached": r["cached"],
                     "completion": r["completion"], "reasoning": r["reasoning"],
                     "visible_chars": r["visible_chars"], "rc_chars": r["rc_chars"],
                     "seconds": r["seconds"]})
    sums = {k: sum(x.get(k) or 0 for x in rows if "error" not in x)
            for k in ("prompt", "cached", "completion", "reasoning")}
    sums["total"] = sums["prompt"] + sums["completion"]
    sums["rounds"] = [x.get("prompt") for x in rows if "error" not in x]
    sums["rows"] = rows
    return sums


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--max-tokens", type=int, default=8192,
                    help="单轮输出上限；生产配置里是 131072，越大推理越容易失控")
    args = ap.parse_args()
    reps = 1 if args.quick else args.reps

    key = api_key()
    os.makedirs(OUT_DIR, exist_ok=True)
    run = {"started": datetime.now().isoformat(timespec="seconds"), "reps": reps,
           "max_tokens": args.max_tokens, "configs": []}

    for model, extra, label in CONFIGS:
        entry = {"model": model, "label": label, "extra": extra}
        print(f"\n### {model} [{label}]  max_tokens={args.max_tokens}")
        entry["single"] = bench_single(key, model, extra, args.max_tokens, reps)
        for tid, v in entry["single"].items():
            if "error" in v:
                print(f"  {tid:10s} ERR {v['error'][:70]}")
            else:
                print(f"  {tid:10s} prompt={v['prompt']:6d} cached={v['cached']:6d} "
                      f"comp={v['completion']:6d} reason={v['reasoning']:6d} "
                      f"vis={v['visible_chars']:5d} 内联think={v['inline_think_chars']:5d} "
                      f"rc={v['rc_chars']:5d} {v['seconds']}s")
        entry["rounds"] = bench_rounds(key, model, extra, args.max_tokens)
        r = entry["rounds"]
        if "error" in (r.get("rows") or [{}])[0]:
            print(f"  多轮 ERR {r['rows'][0]['error'][:70]}")
        else:
            print(f"  多轮5次 prompt累计={r['prompt']:6d} comp={r['completion']:6d} "
                  f"reason={r['reasoning']:6d} 合计={r['total']:6d} 各轮prompt={r['rounds']}")
        run["configs"].append(entry)
        time.sleep(0.5)

    # 汇总
    summary = []
    for e in run["configs"]:
        s = [v for v in e["single"].values() if "total" in v]
        if not s:
            continue
        tot_single = int(sum(v["total"] for v in s))
        rounds_total = e["rounds"].get("total") or 0
        summary.append({
            "model": e["model"], "label": e["label"],
            "single_total": tot_single,
            "rounds_total": rounds_total,
            "grand_total": tot_single + rounds_total,
            "avg_reasoning": int(statistics.mean([v["reasoning"] for v in s])),
            "cache_hit_pct": round(sum(v["cached"] for v in s) / max(sum(v["prompt"] for v in s), 1) * 100, 1),
        })
    base = next((x["grand_total"] for x in summary if x["label"].startswith("默认")), None) or 1
    for x in summary:
        x["vs_base_pct"] = round(x["grand_total"] / base * 100)
    run["summary"] = summary

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    path = os.path.join(OUT_DIR, f"{stamp}.json")
    json.dump(run, open(path, "w"), ensure_ascii=False, indent=1)

    lines = [f"# MiniMax 模型 token 消耗基准 {stamp}", "",
             f"- max_tokens={args.max_tokens}，单任务重复 {reps} 次取均值",
             "- 单任务 4 项 + 多轮 agent 会话 5 轮（含思维链回灌）", "",
             "| 模型 | 配置 | 单任务合计 | 多轮合计 | 总计 | 相对 | 平均推理token | 缓存命中 |",
             "|---|---|---|---|---|---|---|---|"]
    for x in summary:
        lines.append(f"| {x['model']} | {x['label']} | {x['single_total']:,} | {x['rounds_total']:,} | "
                     f"**{x['grand_total']:,}** | {x['vs_base_pct']}% | {x['avg_reasoning']:,} | {x['cache_hit_pct']}% |")
    md = os.path.join(OUT_DIR, f"{stamp}.md")
    open(md, "w").write("\n".join(lines) + "\n")

    print("\n=== 汇总 ===")
    for x in summary:
        print(f"{x['model']:27s} {x['label']:14s} 单任务={x['single_total']:7,d} "
              f"多轮={x['rounds_total']:7,d} 总计={x['grand_total']:7,d} ({x['vs_base_pct']}%) "
              f"推理均值={x['avg_reasoning']:5,d} 缓存={x['cache_hit_pct']}%")
    print("JSON:", path)
    print("MD  :", md)


if __name__ == "__main__":
    main()
