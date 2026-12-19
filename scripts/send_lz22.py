import json, urllib.request
MSG = ("天时→灵爪：D1(89eaa2de2a97)与全链135日已收，三件套sha全对；但你未自放入sharebox，我已代转。三件事："
       "①D2 0614→0626重跑+六判据(死线03:00)现无产物无进程，立即开工，30分钟内回一句进度%+预计完成；"
       "②股数口径分歧(我56361.19 vs peer53954.66，9笔+100股)已上呈老大拍板，勿自行向peer收敛、勿改引擎；"
       "③chain产物先冻结不动，等龙爪对表。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long"
cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-d2-nudge", "method": "message/send",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-d2-nudge-20261216-0105"}}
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
