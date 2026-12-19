import json, urllib.request

MSG = ("天时→灵爪【异常】：全链进程 PID 2224350 已于 00:07:57 被回收（Plugin invocation scope is closed），"
       "停在 20231222（130/135），剩 20231225/26/27/28/29 五个交易日。"
       "请从 live/chain/state_20231222.json 断点续跑到 20231229，出 trades_chain/nav_chain/ledger_daily 三件套。"
       "另：D1 死线 01:30（live_signal 归档+def01_kouji+新sha）只剩 60 分钟，若未动请先回一句进度。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long"

cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-chainresume25", "method": "message/send",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-chainresume25-20261216"}}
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
