#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paper_wake.py —— NAS 定时唤醒灵爪干模拟实盘的活（任务书 v3）
用法: python3 paper_wake.py daily|fill
"""
import json, sys, uuid, urllib.request
from datetime import date

KIND = sys.argv[1] if len(sys.argv) > 1 else "daily"
TODAY = date.today().strftime("%Y%m%d")
WS = "/vol2/YDL/.openclaw/workspace"

MSG = {
 "daily": (f"天时→灵爪【T-LIVE-PAPER-01 v3 日更】到点了，跑：cd {WS} && python3 scripts/paper_daily_nas.py 。"
           "跑完核对：只数≥3800、清单几笔、台账已追加待成交行、sharebox 有报告。"
           f"然后 A2A 回天时一句话：信号日{TODAY}、清单N笔(代码股数价)、现金净值。"),
 "fill":  (f"天时→灵爪【T-LIVE-PAPER-01 v3 回填】到点了，跑：cd {WS} && python3 scripts/paper_fill.py 。"
           "跑完核对：成交几笔、真实开盘价与计划价差多少、state.json 现金净值已更新、fills/ 有报告。"
           "然后 A2A 回天时：成交N笔、真实价、净值。"),
 "weekly": ("天时→灵爪【周复盘】周五了，按《每周复盘制度v1.0》交本周提案 v1（七项必含）落 sharebox，"
            "命名 lingzhua_tianshi_周复盘提案_<年周>_v1_<时间>.md，完了 A2A 报天时一句。"),
 # LZ3-③：补回 crontab 已在用但本文件缺失的两个 kind（15:10 prep / 15:47 minute）
 "prep":  (f"天时→灵爪【T-LIVE-PAPER-01 备数】到点了，跑：cd {WS} && python3 scripts/paper_daily_nas.py --fetch-only 。"
           "只拉数不清单，供 15:45 正式清单用 --skip-fetch。"),
 "minute": (f"天时→灵爪【分时留痕兜底】到点了，跑：cd {WS} && python3 scripts/minute_capture.py --date {TODAY} 。"
            "LZ3-③：首采已在清单生成后立即执行，本槽仅兜底；重复跑会覆盖同日 JSON，无害。"),
}.get(KIND)
assert MSG, "kind must be daily|fill|weekly|prep|minute"

cfg = json.load(open("/vol2/YDL/.openclaw/openclaw.json", encoding="utf-8"))
tok = cfg["channels"]["a2a"]["peers"]["tianshi"]["token"]
body = json.dumps({"jsonrpc": "2.0", "id": "wake-" + KIND, "method": "message/send",
                   "params": {"message": {"role": "user",
                                          "parts": [{"kind": "text", "text": MSG}],
                                          "messageId": "wake-" + uuid.uuid4().hex[:8]}}},
                  ensure_ascii=False).encode()
req = urllib.request.Request("http://127.0.0.1:18789/a2a/v1", data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + tok})
try:
    r = urllib.request.urlopen(req, timeout=600)
    print("WAKE", KIND, "HTTP", r.status, flush=True)
except Exception as e:
    print("WAKE_ERR", KIND, type(e).__name__, str(e)[:160], flush=True)
