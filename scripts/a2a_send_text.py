#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""a2a_send_text.py —— 从文件读文本，直投本机 OpenClaw 网关 18789
用法: python3 a2a_send_text.py /tmp/msg.txt [tag]
"""
import json, sys, urllib.request, uuid

fp = sys.argv[1]
tag = sys.argv[2] if len(sys.argv) > 2 else "tianshi"
MSG = open(fp, encoding="utf-8").read().strip()
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, f"too long {len(MSG)}"
cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json", encoding="utf-8"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({"jsonrpc": "2.0", "id": tag, "method": "message/send",
                   "params": {"message": {"role": "user",
                                          "parts": [{"kind": "text", "text": MSG}],
                                          "messageId": tag + "-" + uuid.uuid4().hex[:8]}}},
                  ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + tok})
try:
    # 裁决-20261218-050 后：只等 25 秒。灵爪要等整轮跑完才回包（常 2-30 分钟），
    # 超时只说明“她还在跑”，不代表没送到；此时打印 SENT(unconfirmed)，后续靠落盘产物核实。
    with urllib.request.urlopen(req, timeout=25) as r:
        print("HTTP", r.status, r.read().decode()[:200], flush=True)
except TimeoutError:
    print("SENT(unconfirmed): 已投递，等待她整轮跑完；核实看 sharebox 落盘", flush=True)
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:200], flush=True)
