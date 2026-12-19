import json, urllib.request

MSG = ("天时→灵爪：裁决第16号落sharebox（3121B，sha7d98cf4aeb92）。老大已准修000600多买100股：只许改live_signal.py里止损价计算的窗口口径，"
       "引擎5c7b989e与live_exit.py一字不动，阈值不动。先交改动方案（改哪几行、为什么才对齐r21），期限12-16 12:00；"
       "改完重跑0614→0626，六条判据：①000600=1200股②其余7笔股数价不变③六天现金与r21分毫一致④三票对表全match⑤五类场景PASS⑥指纹不变。期限12-16 20:00，分步报。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long"

cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-ruling16", "method": "message/send",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-ruling16-20261215"}}
}, ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + tok})
try:
    with urllib.request.urlopen(req, timeout=110) as r:
        print("HTTP", r.status)
        print(r.read().decode()[:600])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:200])
