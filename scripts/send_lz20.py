import json, urllib.request

MSG = ("天时→灵爪：裁决第20号落sharebox（4194B，sha1fd5d91c892a4）——推进令，不再是选择题。"
       "①000600改动方案压缩到今晚24:00前交，不许再拖。②批准后立刻改，改完不停在对表，直接跑20230614→20231229全链纸面串联，先exit后signal，落 trades_chain.csv／nav_chain.csv／ledger_daily.md。"
       "③硬约束：只纸面、峰值≤6GiB且Swaps=0、成本零硬编码、每日先落sharebox再继续。12-16 20:00交，跑不完每10个交易日一报。"
       "2025年数据全封作废，无需再议。")
print("LEN", len(MSG), flush=True)
assert len(MSG) <= 300, "too long"

cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({
    "jsonrpc": "2.0", "id": "tianshi-ruling20", "method": "message/send",
    "params": {"message": {"role": "user",
                           "parts": [{"kind": "text", "text": MSG}],
                           "messageId": "tianshi-ruling20-20261215"}}
}, ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + tok})
try:
    with urllib.request.urlopen(req, timeout=110) as r:
        print("HTTP", r.status)
        print(r.read().decode()[:400])
except Exception as e:
    print("ERR", type(e).__name__, str(e)[:200])
