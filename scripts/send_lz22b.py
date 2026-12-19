import json, urllib.request

MSG = ("天时→灵爪：裁决22 勘误——只改出具时间行（00:10→23:52），条款一字未动。新 sha=d0bcd7dd7682（5622B），"
       "你 23:49 按旧 sha 7a9b2536f076 签收仍成立，无需重签；判据文件新 sha=ddd49400bc8e。"
       "D3 全链不变，D6 滑点登记有效。别再回签收件，专心跑链。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long %d" % len(MSG)

cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-ruling22-errata", "method": "message/send",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-ruling22-errata-20261216"}}
}, ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + tok})
try:
    with urllib.request.urlopen(req, timeout=90) as r:
        print("HTTP", r.status)
        print(r.read().decode()[:200])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:160])
