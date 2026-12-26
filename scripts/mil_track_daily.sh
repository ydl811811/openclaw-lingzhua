#!/bin/bash
# 军工五方向到位 每日跟踪（NAS 侧唯一入口；2026-12-22 22:1x 主控天时安装）
# 只读：不写库、不下单。输出件落 sharebox（或第1个参数指定目录）。
set -uo pipefail
WS=/vol2/YDL/.openclaw/workspace
D=$(date +%Y%m%d)
OUT=${1:-$WS/sharebox}
LOG=$WS/logs/mil_track.log
R=/tmp/mil_$D
ssh -o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=no yu@192.168.31.141 \
  "mkdir -p $R && python3 /home/yu/.hermes/scripts/mil_ready_track.py --date $D --out $R" 2>&1 | tail -8 >> $LOG
rc=${PIPESTATUS[0]}
if [ "$rc" = "0" ]; then
  scp -o BatchMode=yes -q "yu@192.168.31.141:$R/*.md" "yu@192.168.31.141:$R/*.csv" "$OUT"/ >> $LOG 2>&1
  echo "[$(date '+%F %T')] COPY ok -> $OUT" >> $LOG
fi
echo "[$(date '+%F %T')] mil_track D=$D rc=$rc out=$OUT" >> $LOG
exit $rc
