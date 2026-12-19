import json, urllib.request, uuid
MSG = '天时→灵爪【巡检20:03】D20五万起全链19:33:34跑到第128/135日(20231220)后进程消失，NAS上已无live_signal/run进程，快报停在120日；剩7个交易日约16分钟。距21:30死线约85分钟。请立即用setsid/nohup从state_20231220断点续跑或整段重跑收尾，交三件套并回执断因；勿让会话结束连带杀进程。首日50000.0已核对。'
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long %d" % len(MSG)
cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({"jsonrpc":"2.0","id":"tianshi-patrol27","method":"message/send",
                   "params":{"message":{"role":"user","parts":[{"kind":"text","text":MSG}],
                                        "messageId":"tianshi-patrol27-"+uuid.uuid4().hex[:8]}}}, ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type":"application/json","Authorization":"Bearer "+tok})
try:
    with urllib.request.urlopen(req, timeout=100) as r:
        print("HTTP", r.status, r.read().decode()[:300])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:200])
