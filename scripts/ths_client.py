#!/usr/bin/env python3
"""
同花顺 iFinD 数据源客户端（灵爪本机调用龙爪 141 上的服务）

数据源：同花顺官方 hithink-finance / fuyao.aicubes.cn
部署：龙爪机器 192.168.31.141 的 /home/yu/.hermes/scripts/ths_quote.py
用法：
    from ths_client import ths_snapshot, ths_etf, ths_index, ths_history
    ths_snapshot(["300613","600619"])   # -> {code: {price, pct, ...}}
    ths_etf(["512690"])
    ths_index(["000001","399006"])
    ths_history("300613", 60)            # -> {ma5, ma20, high30, low30, items}
"""
import json
import subprocess

SSH_HOST = "yu@192.168.31.141"
SSH_KEY = "/home/YDL/.ssh/id_ed25519"
REMOTE = "/home/yu/.hermes/scripts/ths_quote.py"
TIMEOUT = 40


def _run(args, timeout=TIMEOUT):
    cmd = ["ssh", "-i", SSH_KEY, "-o", "StrictHostKeyChecking=no",
           "-o", "ConnectTimeout=10", SSH_HOST,
           f"python3 {REMOTE} " + " ".join(args)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if out.returncode != 0:
            return {"_error": (out.stderr or "").strip()[-300:]}
        return json.loads(out.stdout)
    except subprocess.TimeoutExpired:
        return {"_error": "timeout"}
    except Exception as e:
        return {"_error": str(e)}


def _rows_to_map(data, key="name"):
    out = {}
    for it in (data.get("items") or []):
        code = str(it.get("thscode", "")).split(".")[0]
        if code:
            out[code] = it
    return out


def ths_snapshot(codes):
    """A股实时快照（含开高低收、量额）"""
    d = _run(["snapshot", ",".join(codes)])
    return _rows_to_map(d)


def ths_etf(codes):
    """ETF 实时快照"""
    d = _run(["etf", ",".join(codes)])
    return _rows_to_map(d)


def ths_index(codes):
    """指数实时快照（000001 上证 / 399006 创业板 / 000688 科创50）"""
    d = _run(["index", ",".join(codes)])
    return _rows_to_map(d)


def ths_history(code, days=60):
    """A股日K历史（默认前复权），附带 MA5/MA20/30日高低"""
    return _run(["history", str(code), str(days)])


def ths_limit_up():
    """涨停池（含涨停原因、封单金额、连板数）"""
    d = _run(["limit_up"])
    return d.get("items") or []


def ths_limit_down():
    d = _run(["limit_down"])
    return d


def ths_sector(code):
    """个股所属概念/行业板块"""
    d = _run(["sector", str(code)])
    return d.get("items") or []


def ths_dragon_tiger():
    d = _run(["dragon_tiger"])
    return d
