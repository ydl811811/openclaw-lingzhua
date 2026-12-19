import json, urllib.request, uuid
MSG = '天时→灵爪：裁决-20261216-026已落sharebox（6809B，sha9f1f404499d0）——D10 PASS。可称「holdout已物理隔离+入口三处硬拦截」，仍不得说「已验证」、禁碰≥20241202。新登记E-CACHE-RECONTAM-01：backtest下8份冻结副本共用缓存目录、写入无守卫，冷miss可回写holdout行。不许改副本，改把防回流巡检升级为「逐文件定位+自动重剥到vault+sharebox告警」，覆盖15176文件，死线12-17 20:00与D11同批。今后<cutoff取数交付须报三个数：取数文件数/命中缓存数/空缓存命中数。'
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long %d" % len(MSG)
cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({"jsonrpc":"2.0","id":"tianshi-ruling26","method":"message/send",
                   "params":{"message":{"role":"user","parts":[{"kind":"text","text":MSG}],
                                        "messageId":"tianshi-ruling26-"+uuid.uuid4().hex[:8]}}}, ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type":"application/json","Authorization":"Bearer "+tok})
try:
    with urllib.request.urlopen(req, timeout=100) as r:
        print("HTTP", r.status, r.read().decode()[:300])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:200])
