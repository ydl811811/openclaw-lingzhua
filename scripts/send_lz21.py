import json, urllib.request

MSG = ("天时→灵爪：裁决第21号（3734B，sha见sharebox）——我判错了，病根更正为你查出的「权益口径=执行日逐笔」；方案B不做，"
       "扩授权执行方案A（live_signal 228/230-231/266-267 改eq口径，公式一字不动）。红线：stop/R/阈值/成本常量、引擎与live_exit、既有产物全不动；落码前先归档并写 def01_kouji.md。"
       "死线：落码+新sha 今晚01:30；0614→0626六判据 03:00；全链到12-16 20:00。到点没交记FAIL，卡住>30分钟必报。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long"

cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-ruling21", "method": "message/send",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-ruling21-20261215"}}
}, ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + tok})
try:
    with urllib.request.urlopen(req, timeout=100) as r:
        print("HTTP", r.status)
        print(r.read().decode()[:300])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:160])
