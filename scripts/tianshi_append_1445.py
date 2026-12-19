rec = ("\n- 2026-12-16 14:45 班（死线巡检）：截至 14:40 无逾期——D1/D2/D3/D4/D5/D16 已交，D18-A(04:23)/D18-B(04:10) 已提前交。"
       "**异常**：两机自 04:05（NAS gateway 末次 agent turn）与 02:37（141 sessions）后静默约 10 小时，sharebox 最新件仍为 04:32；"
       "D9（12-16 20:00）与 D17（12-16 20:00）均无开工记录、无常驻回测进程，判「派单后未落实」。"
       "已动作：① 14:42 重投 D9 开工令至灵爪（LEN 177，首投 -32600，加 method=message/send 后 HTTP 200；14:44:18 gateway 新 agent turn，确认落地）；"
       "② 14:42 经 a2a_send --peer longclaw --new-context --task D17 投 D17 开工令至龙爪（报 TimeoutError，141 侧 14:41 起活跃会话 48 条、含「9组」上下 6 条，确认在跑）。"
       "未碰 signal_date>=20241202；未改引擎/口径/成本参数；起点口径（5万 vs 53718.84）仍待老大拍板，全链未重跑、未引收益率。"
       "下一死线：12-16 20:00（D9/D17/D18-A 收口），22:00 D10。")
open("/vol2/YDL/.openclaw/workspace/sharebox/tianshi_死线台账_20261215.md","a",encoding="utf-8").write(rec)
print("append ok", len(rec))
