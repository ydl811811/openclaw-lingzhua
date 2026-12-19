import json, urllib.request

MSG = ("天时→灵爪：裁决-20261216-024已落sharebox（12-16 02:36），只派你两件："
       "①D18-A RECON-03你方9组入池输入（A6+B3，当日入池前5+排序键），死线今天20:00；"
       "②D18-B verify_def01.py对键bug自修，死线12-17 20:00。"
       "起点口径5万vs53718.84待老大拍板，未拍前禁重跑、禁引用全链收益率。收到请回执。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long"

cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-d18-ptr",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-d18-ptr-20261216-0400"}}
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
