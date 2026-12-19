import json, urllib.request

MSG = ("天时→灵爪：裁决-20261215-023（sharebox）已落，规范化对账。新增三单（sharebox 任务单.md）："
       "T-20261216-01 胜率46.41/45.58/50.55差3笔清单，12-16 20:00；"
       "T-20261216-03 kline.parquet 上游来源+复权基准登记，12-17 20:00；"
       "T-20261216-05 holdout第二步 cache_temp 剥离+入口硬校验，12-16 22:00（全链交付后做，勿打断全链）。"
       "D3全链12-16 20:00不变。碰signal_date>=20241202一律报错终止。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long %d" % len(MSG)

cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-ruling23", "method": "message/send",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-ruling23-20261215"}}
}, ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + tok})
try:
    with urllib.request.urlopen(req, timeout=100) as r:
        print("HTTP", r.status)
        print(r.read().decode()[:200])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:160])
