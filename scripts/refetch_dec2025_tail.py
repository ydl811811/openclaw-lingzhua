#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重拉 2025-12-17 之后残缺的交易日 daily + adj_factor。

背景：2025-12-17~12-31 每天缓存只有 1 行残缺数据（被旧调用污染）。
用 __cache_ttl=0 强制绕过缓存重拉，并校验行数 >=1000 才算成功。
装饰器会按 (api, params) 的正确 key 覆盖旧缓存。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tushare_client import get_client

MIN_ROWS = 1000
DATES = ["20251217", "20251218", "20251219", "20251222", "20251223",
         "20251224", "20251225", "20251226", "20251229", "20251230", "20251231"]


def main():
    cli = get_client()
    tot_ok = 0
    for d in DATES:
        for api in ("daily", "adj_factor"):
            fn = getattr(cli, api)
            ok = False
            for attempt in range(5):
                try:
                    df = fn(trade_date=d, __cache_ttl=0)  # 强制绕过缓存重拉
                    if df is not None and len(df) >= MIN_ROWS:
                        print(f"  {api} {d}: {len(df)}行 ✓", flush=True)
                        ok = True
                        tot_ok += 1
                        break
                    else:
                        print(f"  {api} {d}: 仅 {len(df) if df is not None else 0}行，重试 {attempt+1}", flush=True)
                except Exception as e:
                    print(f"  {api} {d} 异常 {str(e)[:60]}", flush=True)
                time.sleep(1.5)
            if not ok:
                print(f"  ❌ {api} {d} 重拉失败", flush=True)
    print(f"✅ 完成：{tot_ok}/{len(DATES)*2} 成功", flush=True)


if __name__ == "__main__":
    main()
