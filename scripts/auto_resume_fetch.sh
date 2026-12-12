#!/bin/bash
# 跨周期回测全链路守护 v2（修复 daily_basic bug + 加数据验证关卡）
# 逻辑：补数据 2022-24 → 验证每年交易日数 ≥200 → 分段跑方案1回测 → 写汇总
# 每 3 分钟探测 mirror，最多等 12 小时（240 次）
LOG=/vol2/YDL/.openclaw/workspace/cache_temp/auto_resume_fetch.log
WS=/vol2/YDL/.openclaw/workspace
CACHE=$WS/cache_temp/tushare_replay
cd "$WS" || exit 1

echo "$(date '+%F %T') === 守护v2启动(setsid, 已修daily_basic bug) ===" >> "$LOG"

for i in $(seq 1 240); do
  result=$(timeout 40 python3 -c "
import sys; sys.path.insert(0,'scripts')
from tushare_client import get_client
cli=get_client()
r=cli._request('daily',{'trade_date':'20250102'})
print(len(r.get('items') or []))
" 2>/dev/null | tail -1)
  if [[ "$result" =~ ^[0-9]+$ ]] && [ "$result" -ge 1000 ]; then
    echo "$(date '+%F %T') ✅ mirror恢复(rows=$result)，开始全链路" >> "$LOG"

    # 1) 补数据 2022-2024
    echo "$(date '+%F %T') [1/4] 补数据 daily/adj/basic 2022-2024" >> "$LOG"
    python3 scripts/fetch_crossperiod_2022_2024.py --api all >> "$LOG" 2>&1

    # 1.5) 验证关卡：每年 daily 文件数必须 ≥200，否则不跑回测
    echo "$(date '+%F %T') [2/4] 数据验证关卡" >> "$LOG"
    ok=1
    for y in 2022 2023 2024; do
      dc=$(ls $CACHE/daily_${y}*.json 2>/dev/null | grep -v _TEST | wc -l)
      bc=$(ls $CACHE/daily_basic_${y}*.json 2>/dev/null | grep -v _TEST | wc -l)
      echo "$(date '+%F %T')   $y: daily=$dc basic=$bc" >> "$LOG"
      [ "$dc" -lt 200 ] && ok=0
      [ "$bc" -lt 200 ] && ok=0
    done
    if [ "$ok" -ne 1 ]; then
      echo "$(date '+%F %T') ❌ 数据验证失败(某年交易日<200)，跳过回测，30min后重试补数据" >> "$LOG"
      sleep 1800
      continue
    fi
    echo "$(date '+%F %T') ✅ 数据验证通过" >> "$LOG"

    # 3) 分段回测（方案1：硬过滤+低吸）
    echo "$(date '+%F %T') [3/4] 跑分段回测" >> "$LOG"
    for seg in "20220101 20221231" "20230101 20231231" "20240101 20241231"; do
      set -- $seg
      echo "$(date '+%F %T') 回测 $1-$2" >> "$LOG"
      python3 scripts/backtest_v16_funnel.py --start $1 --end $2 --capital 50000 >> "$LOG" 2>&1
    done

    # 4) 汇总
    echo "$(date '+%F %T') [4/4] 全链路完成，结果：" >> "$LOG"
    ls -1 a_stock_plan/backtest/bt_v16_funnel_202[234]*.json >> "$LOG" 2>&1
    break
  else
    echo "$(date '+%F %T') 第$i次探测: 不可用(rows=$result)，3min后重试" >> "$LOG"
    sleep 180
  fi
done
echo "$(date '+%F %T') === 守护结束 ===" >> "$LOG"
