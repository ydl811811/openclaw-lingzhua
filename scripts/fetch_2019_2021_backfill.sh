#!/bin/bash
# 补 2020/2021 (daily+adj_factor+daily_basic) 然后 2019 (仅 adj_factor)
# 2026-12-09 灵爪 · 为 tianshi 跨周期回测补数据
set -u
cd /vol2/YDL/.openclaw/workspace/scripts || exit 1
LOG=/vol2/YDL/.openclaw/workspace/logs/fetch_2019_2021_backfill.log
echo "=== START $(date '+%F %T') ===" >> "$LOG"

echo ">>> [A] 2020-2021 daily+adj_factor+daily_basic $(date '+%F %T')" >> "$LOG"
python3 fetch_crossperiod_2022_2024.py --start 20200101 --end 20211231 --api all >> "$LOG" 2>&1
echo ">>> [A] done rc=$? $(date '+%F %T')" >> "$LOG"

echo ">>> [B] 2019 adj_factor only $(date '+%F %T')" >> "$LOG"
python3 fetch_crossperiod_2022_2024.py --start 20190101 --end 20191231 --api adj >> "$LOG" 2>&1
echo ">>> [B] done rc=$? $(date '+%F %T')" >> "$LOG"

echo "=== ALL DONE $(date '+%F %T') ===" >> "$LOG"
