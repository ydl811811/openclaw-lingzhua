#!/bin/bash
# 筹码峰每日落盘（双模型并出）· 主控天时 2026-12-22 建（v2：跳过空/data_gap 池文件）
# cron 15:52 调本脚本；crontab 里不写 %。
# 池文件由 live_signal.py 在池清单轮落盘，文件名 = pool_date（= 信号日的前一交易日）；
# 因 data_gap 轮会落 0 字节文件，这里取"最新的非空池文件"，并打印文件名与 sha12 以便审计。
set -u
WS=/vol2/YDL/.openclaw/workspace
cd "$WS" || exit 9
D=$(date +%Y%m%d)
POOL_DIR="$WS/a_stock_plan/data/pool"
echo "[$(date '+%F %T')] chip START date=$D"

POOL=""
# 按 mtime 从新到旧，取第一个非空文件
while IFS= read -r f; do
  if [ -s "$f" ]; then POOL="$f"; break; fi
  echo "  skip empty (data_gap?) $(basename "$f")"
done < <(ls -1t "$POOL_DIR"/*.txt 2>/dev/null)

if [ -z "${POOL:-}" ]; then
  echo "  ABORT: no_nonempty_pool_file (dir=$POOL_DIR)"
  exit 2
fi

echo "  pool=$(basename "$POOL" .txt) n=$(wc -l < "$POOL") sha12=$(sha256sum "$POOL" | cut -c1-12)"
python3 scripts/chip_peak_dual.py --date "$D" --pool-file "$POOL"
rc=$?
echo "[$(date '+%F %T')] chip END rc=$rc"
exit $rc
