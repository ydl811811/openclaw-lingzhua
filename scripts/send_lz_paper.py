import json, urllib.request
MSG = ("天时→灵爪：T-LIVE-PAPER-01 变更。v1（你当执行者、17日16:00首清单）作废，不执行，"
       "不许写 live/paper/ledger.csv 与 state.json；老大改为「天时模拟实盘」，执行者=天时本机。"
       "你的角色改为：每周抽2张计划单，用同一份 cache_live 独立重算股数/费用/止损，48小时内回，数不一致就报。"
       "首张待复算单：000819.SZ 500股@11.0855 止损10.194（信号日20261216/执行日20261217）。"
       "详见 sharebox 任务书 v2。收到回一句。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long"
cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-paper-v2", "method": "message/send",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-paper-v2-20261216-2136"}}
}, ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + tok})
try:
    with urllib.request.urlopen(req, timeout=100) as r:
        print("HTTP", r.status); print(r.read().decode()[:300])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:160])
