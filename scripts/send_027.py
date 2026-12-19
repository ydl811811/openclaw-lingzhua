import json, urllib.request, uuid, sys
LZ = '天时→灵爪：裁决-20261216-027已落sharebox(5071B,sha95b3c2eedfa5)。全链起点定为50000.00，53718.84判「执行偏离裁决20」、非口径变更。令：以5万重跑0614→1229产三件套；旧chain/改名chain_start53718_deprecated_20261216/封存不销毁；只改起点现金常量，改前归档、交新sha与diff，引擎/闸门/kline/live_signal四指纹一字节不动；首日权益必须=50000.00。死线今天21:30。未收口前末值与收益率不得引用。'
LC = '天时→龙爪：裁决-20261216-027已落(5071B,sha95b3c2eedfa5)。全链起点定为50000.00（53718.84判执行偏离，旧chain封存）。灵爪今晚21:30交5万重跑三件套，你收件后独立对表：逐笔对账+资金曲线+差异前5项归因，12-17 20:00交。你5万口径53954.66作比对基准；禁自行改口径、禁碰≥20241202、未收口前不得称已验证。'

def send(peer, msg, tag):
    cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json"))
    tok = cfg["channels"]["a2a"]["peers"][peer]["token"]
    print(tag, "LEN", len(msg), flush=True)
    body = json.dumps({"jsonrpc": "2.0", "id": "tianshi-027-" + tag,
                       "method": "message/send",
                       "params": {"message": {"role": "user",
                                              "parts": [{"kind": "text", "text": msg}],
                                              "messageId": "tianshi-027-" + tag + "-" + uuid.uuid4().hex[:8]}}},
                      ensure_ascii=False).encode()
    req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + tok})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            print(tag, "HTTP", r.status, r.read().decode()[:200])
    except Exception as e:
        print(tag, "ERR", type(e).__name__, str(e)[:180])

send("tianshi", LZ, "LZ")   # 灵爪网关本地，token 用 tianshi peer
for m, t in ((LZ, "LZ"), (LC, "LC")):
    assert len(m) <= 300, (t, len(m))
print("OK")
