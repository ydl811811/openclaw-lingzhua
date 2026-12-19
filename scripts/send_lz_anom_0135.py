import json, urllib.request
MSG = ("天时→灵爪：龙爪RECON-03②③已交(sharebox longclaw_tianshi_LZ-RECON-03_...md)。实测：全链首日20230614现金53718.84、零成交，非5万，"
       "差+3718.84=末值差主因；112行股数差你方恒+100；9组选股分歧。请02:30前书面回：①53718.84出自哪次上游run/state(逐条指认)②按5万起重跑工时。"
       "口径我不改，报老大拍板。D10 22:00不变。详见sharebox异常登记0135。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long %d" % len(MSG)
cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({"jsonrpc":"2.0","id":"tianshi-anom-0135","method":"message/send",
  "params":{"message":{"role":"user","parts":[{"kind":"text","text":MSG}],
  "messageId":"tianshi-anom-53718-20261216-0135"}}}, ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
  headers={"Content-Type":"application/json","Authorization":"Bearer "+tok})
try:
    with urllib.request.urlopen(req, timeout=100) as r:
        print("HTTP", r.status); print(r.read().decode()[:300])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:160])
