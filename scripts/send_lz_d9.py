import json, urllib.request

MSG = ("天时→灵爪：D9=T-20261216-01 胜率差3笔清单（46.41/45.58/50.55）死线今天20:00，"
       "现无开工记录，请即刻开跑（轻量≤10分钟，逐笔列 code/买日/卖日/毛利/净利，补口径字典§3），交件落sharebox。"
       "起点口径待老大拍板，禁重跑禁引全链收益率；禁碰 signal_date>=20241202。收到回执+进度%。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long %d" % len(MSG)

cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-d9-kick", "method": "message/send",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-d9-kick-20261216-1450"}}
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
