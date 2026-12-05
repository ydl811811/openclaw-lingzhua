#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
飞书机器人推送公共模块（2026-11-26 抽取并统一全仓库）

背景：
    1. 推送逻辑此前在 13 个脚本里各写一份（URL/SECRET 硬编码复制），密钥散落各处。
    2. 报告类产物只落盘不推送，导致老大在飞书侧看不到（11/26 风控报告事故）。
    3. 各脚本对「成功」的判定不统一：有的只检查 HTTP 200，飞书返回
       {"code":19021,"msg":"sign match fail"} 时会被误判为成功 → 报告静默丢失。

本模块是全仓库唯一飞书发送入口：
    · URL/SECRET 单点维护，可用环境变量覆盖
    · 统一校验 body 中的 code==0（业务错误也返回 HTTP 200，必须判 code）
    · 提供兼容层 send()，按各历史脚本的原返回语义返回：
        - send_text()   → 返回 resp dict（多数脚本需要）
        - send()        → 返回 True/False（旧脚本语义统一为 bool）

用法：
    from feishu_notify import send_text, send, is_ok
    send_text("🛡️ 纯文本")
    ok = send("🛡️ 纯文本")     # 返回 bool
"""
import base64
import hashlib
import hmac
import json
import os
import time
import urllib.request

# 灵爪主飞书群机器人凭据来源优先级：
#   1) 环境变量 LINGZHUA_FEISHU_BOT_URL / LINGZHUA_FEISHU_SECRET
#   2) 密钥文件 ~/.openclaw/secrets/feishu_bot.env（权限 600，不进仓库）
#   3) 内置兜底（保证历史环境仍可运行；换密钥时改这里 + 密钥文件）
# 2026-12-03 修复：NAS 上 ~/.openclaw 与实际 OPENCLAW_HOME 不同。
#   ~/.openclaw/openclaw.json 是指向 /vol2/YDL/.openclaw/openclaw.json 的软链，
#   但 secrets/ 目录只存在于真实 OPENCLAW_HOME 下 -> 旧写法只找
#   /home/YDL/.openclaw/secrets/feishu_bot.env（不存在）-> 推送报「凭据缺失」。
#   现在按候选列表依次找第一个可读文件。
_SECRET_CANDIDATES = [
    os.path.expanduser('~/.openclaw/secrets/feishu_bot.env'),
    os.path.join(os.environ.get('OPENCLAW_HOME', ''), 'secrets', 'feishu_bot.env'),
    '/vol2/YDL/.openclaw/secrets/feishu_bot.env',
]


def _load_secret_file():
    """从密钥文件读取 KEY=VALUE。文件不存在或不可读时返回空 dict。"""
    out = {}
    for path in _SECRET_CANDIDATES:
        if not path:
            continue
        try:
            with open(path, encoding='utf-8') as f:
                data = {}
                for ln in f:
                    ln = ln.strip()
                    if not ln or ln.startswith('#') or '=' not in ln:
                        continue
                    k, v = ln.split('=', 1)
                    data[k.strip()] = v.strip()
            if data:
                return data
        except Exception:
            continue
    return out


_FILE_ENV = _load_secret_file()


def _cred(name, fallback):
    return os.environ.get(name) or _FILE_ENV.get(name) or fallback


# 代码里不再保存明文凭据：
#   凭据来源 = 环境变量 LINGZHUA_FEISHU_BOT_URL / LINGZHUA_FEISHU_SECRET
#           或 密钥文件 ~/.openclaw/secrets/feishu_bot.env（权限 600）
# 两者都缺失时直接报错，避免把密钥散落到多份源码副本里。
FEISHU_BOT_URL = _cred('LINGZHUA_FEISHU_BOT_URL', '')
FEISHU_SECRET = _cred('LINGZHUA_FEISHU_SECRET', '')


def _require_creds():
    if not FEISHU_BOT_URL or not FEISHU_SECRET:
        raise RuntimeError(
            '飞书凭据缺失：请设置环境变量 LINGZHUA_FEISHU_BOT_URL / LINGZHUA_FEISHU_SECRET，'
            '或写入 ~/.openclaw/secrets/feishu_bot.env（格式：KEY=VALUE）'
        )

DEFAULT_TIMEOUT = int(os.environ.get('LINGZHUA_FEISHU_TIMEOUT', '10'))


def _sign(ts):
    _require_creds()
    return base64.b64encode(
        hmac.new((ts + '\n' + FEISHU_SECRET).encode(), digestmod=hashlib.sha256).digest()
    ).decode()


def _post(payload, timeout=DEFAULT_TIMEOUT):
    _require_creds()
    req = urllib.request.Request(
        FEISHU_BOT_URL,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def send_text(msg, timeout=DEFAULT_TIMEOUT):
    """发纯文本消息。返回飞书响应 dict（失败抛异常）。

    注意：HTTP 200 不代表成功，必须用 is_ok() 判 code==0。
    """
    ts = str(int(time.time()))
    payload = {
        "msg_type": "text",
        "content": {"text": msg},
        "timestamp": ts,
        "sign": _sign(ts),
    }
    return _post(payload, timeout=timeout)


def is_ok(resp):
    """飞书业务成功判定：body 中 code == 0。"""
    return isinstance(resp, dict) and resp.get('code') == 0


def send(msg, timeout=DEFAULT_TIMEOUT):
    """统一 bool 接口。成功返回 True，失败打印原因并返回 False（不抛异常）。"""
    try:
        resp = send_text(msg, timeout=timeout)
    except Exception as e:
        print(f"❌ 飞书发送失败(网络异常): {e}")
        return False
    if is_ok(resp):
        return True
    print(f"❌ 飞书发送失败: code={resp.get('code')} msg={resp.get('msg')}")
    return False


def send_safe(msg, timeout=DEFAULT_TIMEOUT):
    """永远不抛异常的发送接口。返回 (ok, resp_or_error)。"""
    try:
        resp = send_text(msg, timeout=timeout)
    except Exception as e:
        return False, str(e)
    return is_ok(resp), resp


if __name__ == '__main__':
    import sys
    msg = sys.argv[1] if len(sys.argv) > 1 else "🛡️ 灵爪推送自检"
    r = send_text(msg)
    print(json.dumps(r, ensure_ascii=False))
    sys.exit(0 if is_ok(r) else 1)
