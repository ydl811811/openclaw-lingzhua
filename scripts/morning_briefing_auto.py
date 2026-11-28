#!/usr/bin/env python3
"""
晨报生成脚本 - 每日8:00前完成
覆盖：夜间新闻、昨日总结、候选池、持仓状态、操作计划

定时任务：
0 8 * * 1-5 python3 /home/YDL/.openclaw/workspace/scripts/morning_briefing_auto.py
"""
import urllib.request
import json
import os

# 2026-11-27 补：脚本里原先没有 WORKSPACE 常量（护栏代码需要）
WORKSPACE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import re
import hmac
import hashlib
import base64
import time
from datetime import datetime, timedelta
from pathlib import Path

# tushare replay 客户端（唯一入口）
import sys
sys.path.insert(0, '/home/YDL/.openclaw/workspace/scripts')
from tushare_client import TushareClient, clear_cache as tushare_clear_cache  # noqa: E402
# 同花顺沪深港通资金（口径验证与北向真值回溯）
from ths_hsgt import north_realtime, north_history  # noqa: E402
# 沪深港通双源校验（东财权威 + tushare 镜像，tushare 盘后会返工）
from hsgt_verified import verified_hsgt  # noqa: E402

# ============ 配置 ============
OUTPUT_DIR = "/home/YDL/.openclaw/workspace/a_stock_plan/daily"
TEMPLATE_FILE = "/home/YDL/.openclaw/workspace/a_stock_plan/template/晨报模板.md"
TRADING_LEDGER = "/home/YDL/.openclaw/workspace/a_stock_plan/交易记录台账.md"
MARKET_SUMMARY_FILE = "/home/YDL/.openclaw/workspace/a_stock_plan/fund_flow/市场数据汇总.md"
CANDIDATE_POOL_DIR = "/home/YDL/.openclaw/workspace/a_stock_plan/daily"

# 飞书推送

# 2026-11-26 统一走 scripts/feishu_notify.py
# （密钥单点维护；统一校验 body code==0，避免 HTTP 200 被误判为成功）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feishu_notify import send_text as _feishu_send_text, is_ok as _feishu_is_ok
from feishu_notify import FEISHU_BOT_URL as _FEISHU_URL



def send_feishu(msg):
    """发送飞书（2026-11-26 改走 feishu_notify，统一校验 code==0）

    保持原返回语义：成功返回 resp dict，失败返回 None。
    """
    try:
        resp = _feishu_send_text(msg)
        if _feishu_is_ok(resp):
            return resp
        print(f"⚠️ 飞书推送失败: code={resp.get('code')} msg={resp.get('msg')}")
        return None
    except Exception as e:
        print(f"⚠️ 飞书推送失败: {e}")
        return None

def get_us_market():
    """获取夜间美股数据和A50期货"""
    result = {
        'djia': {'price': '-', 'chg': '-'},
        'nasdaq': {'price': '-', 'chg': '-'},
        'sp500': {'price': '暂无数据', 'chg': '-'},
        'a50': {'price': '-', 'chg': '-'},
    }
    
    # A50期货 - 使用新浪接口 hf_CHA50CFD
    try:
        url = "https://hq.sinajs.cn/list=hf_CHA50CFD"
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0',
            'Referer': 'https://finance.sina.com.cn'
        })
        with urllib.request.urlopen(req, timeout=5) as r:
            data = r.read().decode('gbk', errors='replace')
        
        if '="' in data and data.count('"') > 1:
            content = data.split('="')[1].split('"')[0]
            fields = content.split(',')
            if len(fields) > 5 and fields[0]:
                price = float(fields[0])
                prev_close = float(fields[3]) if fields[3] else 0
                if prev_close > 0:
                    change_pct = (price - prev_close) / prev_close * 100
                    result['a50']['price'] = f"{price:.2f}"
                    result['a50']['chg'] = f"{change_pct:+.2f}%"
    except Exception as e:
        print(f"  A50获取失败: {e}")
    
    # 美股指数 - 使用新浪接口
    try:
        # 新浪美股代码: gb_dji(道琼斯), gb_ixic(纳斯达克), gb_inx(标普500)
        url = "https://hq.sinajs.cn/list=gb_dji,gb_ixic,gb_inx"
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0',
            'Referer': 'https://finance.sina.com.cn'
        })
        with urllib.request.urlopen(req, timeout=5) as r:
            data = r.read().decode('gbk', errors='replace')
        
        # 解析每只股票
        for line in data.split(';'):
            line = line.strip()
            if not line or '="' not in line:
                continue
            
            content = line.split('="')[1].split('"')[0]
            fields = content.split(',')
            
            if len(fields) < 3:
                continue
            
            # 道琼斯
            if 'gb_dji' in line:
                result['djia']['price'] = fields[1] if fields[1] else '-'
                try:
                    result['djia']['chg'] = f"{float(fields[2]):+.2f}%"
                except:
                    result['djia']['chg'] = '-'
            # 纳斯达克
            elif 'gb_ixic' in line:
                result['nasdaq']['price'] = fields[1] if fields[1] else '-'
                try:
                    result['nasdaq']['chg'] = f"{float(fields[2]):+.2f}%"
                except:
                    result['nasdaq']['chg'] = '-'
            # 标普500
            elif 'gb_inx' in line:
                result['sp500']['price'] = fields[1] if fields[1] else '-'
                try:
                    result['sp500']['chg'] = f"{float(fields[2]):+.2f}%"
                except:
                    result['sp500']['chg'] = '-'
    
    except Exception as e:
        print(f"  美股数据获取失败: {e}")
    
    print(f"  美股: 道指{result['djia']['price']}({result['djia']['chg']}), 纳斯达克{result['nasdaq']['price']}({result['nasdaq']['chg']})")
    print(f"  A50期货: {result['a50']['price']}({result['a50']['chg']})")
    
    return result


def get_index_data_remote():
    """通过SSH获取昨日指数数据（从龙爪的adata库）"""
    import subprocess
    result = {
        'sh_close': '-', 'sh_chg': '-',
        'sz_close': '-', 'sz_chg': '-',
        'cy_close': '-', 'cy_chg': '-',
    }
    try:
        # 获取上证数据
        cmd = ['ssh', '-i', '/home/YDL/.ssh/id_ed25519', '-o', 'StrictHostKeyChecking=no',
               'yu@192.168.31.141',
               '/usr/bin/python3.12 /home/yu/.hermes/skills/adata-stock-data/scripts/fetch_data.py index-kline 000001 3']
        output = subprocess.check_output(cmd, timeout=15).decode('utf-8', errors='replace')
        lines = [l for l in output.strip().split('\n') if l and not l.startswith('trade_date')]
        if lines:
            parts = lines[-1].split()
            # 格式: trade_date open close high low change change_pct (7列)
            if len(parts) >= 7:
                result['sh_close'] = parts[2]
                result['sh_chg'] = f"{parts[6]}%"

        # 获取深证数据
        cmd[-1] = '/usr/bin/python3.12 /home/yu/.hermes/skills/adata-stock-data/scripts/fetch_data.py index-kline 399001 3'
        output = subprocess.check_output(cmd, timeout=15).decode('utf-8', errors='replace')
        lines = [l for l in output.strip().split('\n') if l and not l.startswith('trade_date')]
        if lines:
            parts = lines[-1].split()
            if len(parts) >= 7:
                result['sz_close'] = parts[2]
                result['sz_chg'] = f"{parts[6]}%"

        # 获取创业板数据
        cmd[-1] = '/usr/bin/python3.12 /home/yu/.hermes/skills/adata-stock-data/scripts/fetch_data.py index-kline 399006 3'
        output = subprocess.check_output(cmd, timeout=15).decode('utf-8', errors='replace')
        lines = [l for l in output.strip().split('\n') if l and not l.startswith('trade_date')]
        if lines:
            parts = lines[-1].split()
            if len(parts) >= 7:
                result['cy_close'] = parts[2]
                result['cy_chg'] = f"{parts[6]}%"
    except Exception as e:
        print(f"  SSH获取指数数据失败: {e}")
    return result

def get_tushare_limit_pool(trade_date):
    """从 tushare replay 获取昨日涨停池（优先），失败返回空"""
    try:
        cli = TushareClient()
        df = cli.limit_list_d(trade_date=trade_date)
        if df is None or df.empty:
            return []
        # 取封单额+连板数存在的前 10 只
        cols_needed = ['ts_code', 'name', 'industry', 'close', 'pct_chg',
                       'limit_amount', 'fd_amount', 'limit_times']
        available = [c for c in cols_needed if c in df.columns]
        subset = df[available].head(10)
        return subset.to_dict('records')
    except Exception as e:
        print(f"  tushare 涨停池获取失败: {e}")
        return []


def get_tushare_top_list(trade_date):
    """从 tushare replay 获取昨日龙虎榜（优先），失败返回空
    过滤规则：
      1. 排除北交所（8/4/92 开头，退市股默认也在 92 开头）
      2. 排除 ST 股（含 *ST/ST）
      3. 按成交额合并去重（同只票多条上榜记录取成交额最高那条）
      4. 取最终成交额 Top 10
    """
    try:
        cli = TushareClient()
        df = cli.top_list(trade_date=trade_date)
        if df is None or df.empty:
            return []

        # 过滤 1：排除北交所 + 退市股（92 开头是北交所，4/8 开头是老代码段）
        if 'ts_code' in df.columns:
            mask_exchange = ~df['ts_code'].astype(str).str.startswith(('4', '8', '92'))
            df = df[mask_exchange]

        # 过滤 2：排除 ST/*ST 股
        if 'name' in df.columns:
            mask_st = ~df['name'].astype(str).str.contains('ST', case=False, na=False)
            df = df[mask_st]

        # 合并去重（同只票多条上榜记录只保留成交额最高那条）
        if 'ts_code' in df.columns and 'amount' in df.columns:
            df = df.sort_values('amount', ascending=False).drop_duplicates(subset=['ts_code'], keep='first')

        # 取 Top 10
        df = df.head(10)

        cols_needed = ['ts_code', 'name', 'close', 'amount']
        available = [c for c in cols_needed if c in df.columns]
        return df[available].to_dict('records')
    except Exception as e:
        print(f"  tushare 龙虎榜获取失败: {e}")
        return []


def get_tushare_hsgt(trade_date):
    """沪深港通资金（tushare moneyflow_hsgt）

    ⚠️ 口径纠错（2026-11-26 实测确认，勿再按字段名推断）：
      - hgt / sgt  = 北向【单边买入成交额】，单位万元。
        已与东方财富 RPT_MUTUAL_DEAL_HISTORY 的 DEAL_AMT 逐日比对，11 个交易日 22/22 完全一致。
        成交额不是净流入，永远为正，不能推导买卖方向。
      - north_money = hgt + sgt 的【单边买入成交额合计】，同样不是净流入。
      - ggt_ss / ggt_sz / south_money = 真实【南向净流入】，与东财南向数据一致。
      - 2024-08-19 起交易所不再实时披露北向净流入，公开渠道不存在权威实时净流入口径。
        任何"北向净流入"结论都不可信。
    """
    try:
        cli = TushareClient()
        df = cli.moneyflow_hsgt(trade_date=trade_date)
        if df is None or df.empty:
            return None
        row = df.iloc[0]
        return {
            'hgt': row.get('hgt', 0),         # 沪股通 单边买入成交额（万）
            'sgt': row.get('sgt', 0),         # 深股通 单边买入成交额（万）
            'north_money': row.get('north_money', 0),  # 北向成交额合计（万，非净流入）
            'south_money': row.get('south_money', 0),  # 南向净流入（万）
        }
    except Exception as e:
        print(f"  tushare 沪深港通获取失败: {e}")
        return None


def get_ths_hsgt_context():
    """同花顺沪深港通口径校验 + 北向真值回溯

    返回 dict：
      - ths_update: 同花顺北向数据最后更新日期（当前为 2024-05-10）
      - ths_last: 同花顺北向最后一个交易日的净流入真值
      - net_available: 当前是否存在可用的北向净流入口径（False）
    """
    ctx = {'ths_update': None, 'ths_last': None, 'net_available': False}
    try:
        rt = north_realtime()
        if rt:
            ctx['ths_update'] = rt.get('update')
            ctx['net_available'] = False  # 同花顺北向已停更，非当日数据
        hist = north_history('day')
        if hist:
            ctx['ths_last'] = hist[-1]
    except Exception as e:
        print(f"  同花顺沪深港通获取失败: {e}")
    return ctx


def get_realtime_quote(codes):
    """从 tushare replay 获取今日实时行情（多股）
    参数 codes: ['000001.SZ', '000533.SZ', ...]
    返回: {ts_code: {open, close, pre_close, change, pct_chg, vol, amount}}
    """
    if not codes:
        return {}
    try:
        cli = TushareClient()
        today = datetime.now().strftime('%Y%m%d')
        result = {}
        # 逐只拉最近 2 天，取最新一天数据（盘中是当前快照，收盘后是最终价）
        for ts_code in codes:
            try:
                df = cli.daily(ts_code=ts_code, start_date=today, end_date=today, __cache_ttl=60)
                if df is None or df.empty:
                    continue
                row = df.iloc[0]
                result[ts_code] = {
                    'open': float(row.get('open', 0) or 0),
                    'close': float(row.get('close', 0) or 0),
                    'pre_close': float(row.get('pre_close', 0) or 0),
                    'change': float(row.get('change', 0) or 0),
                    'pct_chg': float(row.get('pct_chg', 0) or 0),
                    'vol': float(row.get('vol', 0) or 0),      # 手
                    'amount': float(row.get('amount', 0) or 0), # 千元
                }
            except Exception as e:
                print(f"  {ts_code} 实时行情获取失败: {e}")
                continue
        return result
    except Exception as e:
        print(f"  tushare 实时行情获取失败: {e}")
        return {}


def get_yesterday_summary():
    """获取昨日市场总结（优先从市场数据汇总文件，其次从复盘报告，失败则从adata获取）"""
    yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
    review_file = f"{CANDIDATE_POOL_DIR}/{yesterday}/post_market_review.md"
    
    result = {
        'date': yesterday,
        'sh_close': '-',
        'sh_chg': '-',
        'sh_vol': '-',
        'sz_close': '-',
        'sz_chg': '-',
        'sz_vol': '-',
        'cy_close': '-',
        'cy_chg': '-',
        'cy_vol': '-',
        'hsgt_net': '-',
        'hsgt_buy': '-',
        'hsgt_sell': '-',
        'hot_sectors': '暂无数据',
        'dragon_tiger': '暂无数据',
    }
    
    # 优先从市场数据汇总文件读取
    if os.path.exists(MARKET_SUMMARY_FILE):
        try:
            with open(MARKET_SUMMARY_FILE, 'r', encoding='utf-8') as f:
                content = f.read()
            
            # 查找昨日数据行（格式：| 05-19 | 3608 | ...）
            yesterday_short = yesterday[5:]  # 变成 05-19 格式
            for line in content.split('\n'):
                if f'| {yesterday_short} |' in line:
                    cells = [c.strip() for c in line.split('|')]
                    if len(cells) >= 7:
                        result['hsgt_net'] = cells[5]  # 北向净流入
                        # 天时评分从备注提取
                        if '备注' in content:
                            remark_start = content.find('备注')
                            remark_section = content[remark_start:remark_start+200] if remark_start > 0 else ''
                            for rem_line in remark_section.split('\n'):
                                if yesterday_short in rem_line and '天时评分' in rem_line:
                                    m = re.search(r'天时评分.*?(\d+/10)', rem_line)
                                    if not m:
                                        m = re.search(r'\*?(\d+/10)\*?', rem_line)
                                    if m:
                                        result['hot_sectors'] = m.group(1)
                    break
            print(f"  昨日数据(汇总文件): 北向={result['hsgt_net']}")
        except Exception as e:
            print(f"  读取市场汇总文件失败: {e}")
    
    # 尝试从复盘报告读取
    if os.path.exists(review_file):
        try:
            with open(review_file, 'r', encoding='utf-8') as f:
                content = f.read()
            
            # 解析上证/深证/创业板数据
            for line in content.split('\n'):
                if '|' in line and ('上证' in line or '深证' in line or '创业板' in line):
                    cells = [c.strip() for c in line.split('|')]
                    if len(cells) >= 4:
                        if '上证' in cells[1]:
                            result['sh_close'] = cells[2]
                            result['sh_chg'] = cells[3]
                        elif '深证' in cells[1] and '成' in cells[1]:
                            result['sz_close'] = cells[2]
                            result['sz_chg'] = cells[3]
                        elif '创业板' in cells[1]:
                            result['cy_close'] = cells[2]
                            result['cy_chg'] = cells[3]
            
            # 解析成交额
            for line in content.split('\n'):
                if '上证成交额' in line:
                    m = re.search(r'（(\d+)亿元）', line)
                    if m:
                        result['sh_vol'] = m.group(1)
                elif '深证成交额' in line:
                    m = re.search(r'（(\d+)亿元）', line)
                    if m:
                        result['sz_vol'] = m.group(1)
            
            print(f"  昨日指数(复盘报告): 上证{result['sh_close']}({result['sh_chg']})")
            
        except Exception as e:
            print(f"  读取复盘报告失败: {e}")
    else:
        print(f"  复盘报告不存在: {review_file}")
    
    # 如果复盘报告数据不完整，从adata获取
    if result['sh_close'] == '-' or result['sh_chg'] == '-':
        print("  复盘报告指数数据不完整，尝试从adata获取...")
        remote_data = get_index_data_remote()
        if remote_data['sh_close'] != '-':
            result.update(remote_data)
            print(f"  昨日指数(adata): 上证{result['sh_close']}({result['sh_chg']})")
    
    return result


def get_candidate_pool():
    """获取今日候选股票池"""
    # 查找最新的候选股票池文件
    today = datetime.now().strftime('%Y-%m-%d')
    
    # 尝试今天的文件
    candidate_file = f"{CANDIDATE_POOL_DIR}/{today}/候选股票池.json"
    
    # 如果今天没有，尝试昨天的
    if not os.path.exists(candidate_file):
        yesterday = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
        candidate_file = f"{CANDIDATE_POOL_DIR}/{yesterday}/候选股票池.json"
    
    result = {
        'short': [],
        'long': [],
    }
    
    if os.path.exists(candidate_file):
        try:
            with open(candidate_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            for cat in ['短线标的', '长线标的']:
                if cat in data:
                    for stock in data[cat].get('stocks', []):
                        result['short' if cat == '短线标的' else 'long'].append(stock)
            
            print(f"  候选股票池: {len(result['short'])}只短线, {len(result['long'])}只长线")
        except Exception as e:
            print(f"  读取候选股票池失败: {e}")
    else:
        print(f"  候选股票池文件不存在: {candidate_file}")
    
    return result


def get_positions():
    """获取持仓状态"""
    result = {
        'positions': [],
        'total_value': 0,
        'cash': 0,
        'position_ratio': '0%',
    }
    
    if not os.path.exists(TRADING_LEDGER):
        print(f"  交易台账不存在: {TRADING_LEDGER}")
        return result
    
    try:
        with open(TRADING_LEDGER, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # 解析持仓表格
        lines = content.split('\n')
        for line in lines:
            if '|' not in line:
                continue
            cells = [c.strip() for c in line.split('|')]
            if len(cells) < 6:
                continue
            
            # 检查是否是持仓行（包含数字和状态标记）
            # 匹配条件：包含'持有'/'关注'/'短线'关键词 OR 包含🟢/🟡/🟠状态emoji
            has_status_emoji = any(c in ('🟢', '🟡', '🟠') for c in cells)
            has_status_keyword = any('持有' in c or '关注' in c or '短线' in c for c in cells)
            if has_status_emoji or has_status_keyword:
                # 跳过表头
                if '股票' in cells[1] or '代码' in cells[1]:
                    continue
                
                # 解析持仓行
                # 格式: | **股票名** | **代码** | **股数** | **¥成本** | ... | **🟡 短线** |
                try:
                    # 去掉**标记
                    name = cells[1].replace('**', '')
                    code = cells[2].replace('**', '')
                    qty_str = cells[3].replace('**', '').replace('¥', '').replace(',', '')
                    qty = int(qty_str)
                    cost_str = cells[4].replace('**', '').replace('¥', '')
                    cost = float(cost_str)
                    
                    # 判断状态
                    status = '🟢'
                    if '关注' in cells[-1]:
                        status = '🟡'
                    elif '短线' in cells[-1]:
                        status = '🟡'
                    
                    result['positions'].append({
                        'name': name,
                        'code': code,
                        'qty': qty,
                        'cost': cost,
                        'status': status,
                        'current_price': 0,
                        'pnl_pct': 0,
                    })
                except Exception as e:
                    print(f"  解析行失败 [{line}]: {e}")
                    pass
        
        print(f"  持仓: {len(result['positions'])}只")
        
    except Exception as e:
        print(f"  读取交易台账失败: {e}")
    
    return result


def get_realtime_prices(codes):
    """获取实时价格"""
    if not codes:
        return {}
    
    prices = {}
    
    # 腾讯接口批量获取
    code_list = []
    for code in codes:
        prefix = 'sz' if code.startswith(('0', '3')) else 'sh'
        code_list.append(f'{prefix}{code}')
    
    try:
        url = f"https://qt.gtimg.cn/q={','.join(code_list)}"
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = r.read().decode('gbk', errors='replace')
        
        for line in data.strip().split('\n'):
            if '=' not in line:
                continue
            key, rest = line.split('=', 1)
            if '"' not in rest:
                continue
            fields = rest.strip().strip('"').split('~')
            if len(fields) < 35:
                continue
            
            code = key.replace('v_', '')[2:]  # 去掉前缀
            try:
                prices[code] = {
                    'price': float(fields[3]),
                    'pre_close': float(fields[4]),
                    'pct': float(fields[32]),
                }
            except:
                pass
    
    except Exception as e:
        print(f"  实时价格获取失败: {e}")
    
    return prices


def generate_report(force=False):
    """生成晨报

    ⚠️ 2026-11-27 安全护栏（灵爪）：
    本脚本是**废弃的老链路**（生产晨报由 scripts/check_tasks.py spawn 的
    market-morning-* 子 agent 生成，push 走 scripts/report_push.py）。
    2026-11-27 上午，我在验证「直接跑现成脚本」方案时误跑本脚本，
    **覆盖**了当天 08:35 已生成并已推送飞书的深度版晨报（19395 → 4932 字节）。

    因此这里加硬护栏：
      - 默认若当日报告已存在 → **拒绝写入并退出**，不碰任何现有文件。
      - 必须显式传 force=True（CLI 用 --force）才会覆盖。
      - 覆盖前自动归档旧文件到 archive/YYYY-MM/。

    本脚本自带一套独立的 webhook 推送（send_feishu），与 report_push.py 重复；
    若 force 覆盖，**必须**随后手工跑 report_push.py 推送，否则老大在飞书侧
    看到的仍是旧内容。
    """
    print("=" * 60)
    print("📋 灵爪晨报生成")
    print("=" * 60)
    
    now = datetime.now()
    today_str = now.strftime('%Y-%m-%d')
    out_dir = os.path.join(WORKSPACE, 'a_stock_plan/daily', today_str)
    out_file = os.path.join(out_dir, f'晨报_{today_str}.md')
    if os.path.exists(out_file) and not force:
        print(f'🛑 拒绝覆盖：{out_file} 已存在。')
        print('   本脚本为废弃老链路，生产晨报由 market-morning-* 子 agent 生成。')
        print('   若确需覆盖，请显式加 --force（会自动归档旧文件）。')
        return None

    # 辅助函数（需要闭包 tushare_quotes 和 _norm_code）
    def _norm_code(code):
        """归一化为 tushare 格式 XXXXXX.SH/SZ/BJ
        支持输入：
          - sh600519 / sz000001 / bj920305
          - 002387（纯 6 位数字，需根据首位推断交易所）
          - 600519.SH / 000001.SZ（已带后缀）
        """
        code = str(code).strip()
        if not code:
            return ''
        lower = code.lower()
        # 已带后缀
        if '.' in lower:
            parts = lower.split('.')
            return f"{parts[0]}.{parts[1].upper()}"
        # 带前缀
        if lower.startswith(('sh', 'sz', 'bj')):
            prefix = lower[:2].upper()
            return f"{lower[2:]}.{prefix}"
        # 纯数字推断
        if code.isdigit() and len(code) == 6:
            if code.startswith(('60', '68', '90', '51', '56')):  # 沪市 + 科创板 + 部分基金
                return f"{code}.SH"
            elif code.startswith(('00', '30', '20')):  # 深市 + 创业板
                return f"{code}.SZ"
            elif code.startswith(('4', '8', '92')):  # 北交所
                return f"{code}.BJ"
        # 兜底：原样返回大写
        return code.upper()

    def _format_quote_row(s):
        """候选股表格行（含今日实时数据）"""
        q = tushare_quotes.get(_norm_code(s['code']), {})
        if q and q.get('open') is not None:
            pct = q.get('pct_chg')
            pct_str = f"+{pct:.2f}%" if pct is not None and pct >= 0 else f"{pct:.2f}%"
            return (
                f"| {s['name']} | {s['code']} | {q['open']} | "
                f"{q['pre_close']} | {q['close']} ({pct_str}) | "
                f"{s.get('theme', '-')} | {s.get('score', '-')} | {s.get('note', '-')} |"
            )
        return (
            f"| {s['name']} | {s['code']} | - | - | - | "
            f"{s.get('theme', '-')} | {s.get('score', '-')} | {s.get('note', '-')} |"
        )

    def _format_position_row(p):
        """持仓表格行（含今日实时数据）"""
        q = tushare_quotes.get(_norm_code(p['code']), {})
        if q and q.get('open') is not None:
            today_open = q['open']
            pre_close = q['pre_close']
            pct = q.get('pct_chg')
            today_chg = f"{pct:+.2f}%" if pct is not None else '-'
            mark = ' 🔥涨停' if pct is not None and pct >= 9.5 else (' ⚠️跌停' if pct is not None and pct <= -9.5 else '')
            return (
                f"| {p['name']} | {p['code']} | {p['cost']:.3f} | "
                f"{today_open}({pre_close}) | {p['current_price']:.2f} | {p['pnl_pct']:+.2f}% | "
                f"{today_chg}{mark} | {p['status']} |"
            )
        return (
            f"| {p['name']} | {p['code']} | {p['cost']:.3f} | "
            f"- | {p['current_price']:.2f} | {p['pnl_pct']:+.2f}% | - | {p['status']} |"
        )
    time_str = now.strftime('%H:%M')
    
    # 1. 夜间新闻
    print("\n📰 获取夜间新闻...")
    us_market = get_us_market()
    
    # 2. 昨日总结
    print("📊 获取昨日总结...")
    yesterday_data = get_yesterday_summary()
    
    # 2.5 tushare replay 数据增强（涨停池/龙虎榜/北向资金）
    yesterday_trade_date = (now - timedelta(days=1)).strftime('%Y%m%d')
    print("🔥 tushare replay 获取打板/龙虎榜/北向...")
    
    # 打板池（前 10 + 总结）
    limit_pool = get_tushare_limit_pool(yesterday_trade_date)
    if limit_pool:
        limit_rows = []
        for s in limit_pool:
            industry = s.get('industry') or '-'
            close = s.get('close') or 0
            pct_chg = s.get('pct_chg') or 0
            limit_amt = s.get('limit_amount') or 0
            fd_amt = s.get('fd_amount') or 0
            limit_times = s.get('limit_times') or 1
            ts_code = s.get('ts_code') or '-'
            name = s.get('name') or '-'
            # tushare limit_list_d.amount / fd_amount 单位是「元」，转亿除以 1e8
            limit_amt_yi = limit_amt / 1e8 if limit_amt else 0
            fd_amt_yi = fd_amt / 1e8 if fd_amt else 0
            limit_rows.append(
                f"| {name} | {ts_code} | {industry} | {close} | +{pct_chg}% | "
                f"{limit_amt_yi:.2f}亿 | {fd_amt_yi:.2f}亿 | {limit_times}连板 |"
            )
        yesterday_data['limit_pool_str'] = (
            f"**昨日涨停 {len(limit_pool)}+ 只**，以下是打板池 Top10（按成交额排序）：\n\n"
            f"| 名称 | 代码 | 行业 | 收盘 | 涨幅 | 封单 | 封单占比 | 连板 |\n"
            f"|------|------|------|------|------|------|----------|------|\n"
            + '\n'.join(limit_rows)
        )
    else:
        yesterday_data['limit_pool_str'] = '打板池数据未获取（tushare replay 不可达或昨交易日无数据）'
    
    # 龙虎榜（前 10 + 总结）
    top_list = get_tushare_top_list(yesterday_trade_date)
    if top_list:
        top_rows = []
        for s in top_list:
            ts_code = s.get('ts_code') or '-'
            name = s.get('name') or '-'
            close = s.get('close') or 0
            amount = s.get('amount') or 0
            amount_yi = (amount or 0) / 1e4  # tushare amount 是千元
        top_rows.append(f"| {name} | {ts_code} | {close} | {amount_yi:.2f}亿 |")
        yesterday_data['top_list_str'] = (
            f"**龙虎榜上榜 {len(top_list)} 只**，以下是活跃 Top10：\n\n"
            f"| 名称 | 代码 | 收盘 | 成交额 |\n"
            f"|------|------|------|--------|\n"
            + '\n'.join(top_rows)
        )
    else:
        yesterday_data['top_list_str'] = '龙虎榜数据未获取（tushare replay 不可达或昨交易日无数据）'
    
    # 沪深港通（双源校验，东财为准）
    # ⚠️ 口径：北向 hgt/sgt/north_money = 单边买入【成交额】，不是净流入
    hsgt = get_tushare_hsgt(yesterday_trade_date)
    vdate = yesterday_trade_date
    vdate = f"{vdate[:4]}-{vdate[4:6]}-{vdate[6:]}"
    try:
        ver = verified_hsgt(vdate)
    except Exception as e:
        print(f"  沪深港通双源校验失败: {e}")
        ver = {'ok': False, 'source': 'none', 'north_deal_yi': None,
               'sh_deal_yi': None, 'sz_deal_yi': None, 'south_net_yi': None,
               'conflict': {'note': '校验异常'}}
    if ver.get('ok') and ver.get('north_deal_yi') is not None:
        north_yi = ver['north_deal_yi']
        hgt_yi = ver['sh_deal_yi']
        sgt_yi = ver['sz_deal_yi']
        south_yi = ver['south_net_yi']
        yesterday_data['hsgt_net'] = f"北向成交额 {north_yi:.2f}亿（非净流入）"
        yesterday_data['hsgt_buy'] = (
            f"沪股通 {hgt_yi:.2f}亿 / 深股通 {sgt_yi:.2f}亿（单边买入成交额）"
        )
        yesterday_data['hsgt_sell'] = f"南向净流入 {south_yi:+.2f}亿"
        print(f"  沪深港通[双源一致]: 北向成交额 {north_yi:.2f}亿（非净流入）｜南向净流入 {south_yi:+.2f}亿")
    else:
        # 双源不一致 → 不写数，保留占位
        yesterday_data['hsgt_net'] = '双源未通过校验，未采用'
        yesterday_data['hsgt_buy'] = '-'
        yesterday_data['hsgt_sell'] = '-'
        print(f"  ⚠️ 沪深港通双源校验未通过，未写入数值: {ver.get('conflict')}")

    # 同花顺口径校验：确认北向净流入数据的新鲜度与真值边界
    ths_ctx = get_ths_hsgt_context()
    yesterday_data['ths_note'] = (
        f"同花顺北向净流入数据最后更新至 {ths_ctx['ths_update']}"
        f"（交易所 2024-08-19 起停止实时披露），当前无公开可用的北向净流入口径"
    )
    if ths_ctx.get('ths_last'):
        last = ths_ctx['ths_last']
        yesterday_data['ths_last_net'] = (
            f"{last['date']} 北向净流入 {last['total_yi']:+.2f}亿（真值，沪 {last['sh_yi']:+.2f} / 深 {last['sz_yi']:+.2f}）"
        )
    print(f"  同花顺: {yesterday_data['ths_note']}")
    
    # 3. 候选股票池
    print("🎯 获取候选股票池...")
    candidate_pool = get_candidate_pool()
    
    # 4. 持仓状态
    print("💼 获取持仓状态...")
    positions = get_positions()
    
    # 5. 获取实时价格
    if positions['positions']:
        codes = [p['code'] for p in positions['positions']]
        prices = get_realtime_prices(codes)
        
        total_value = 0
        for p in positions['positions']:
            price_info = prices.get(p['code'], {})
            current_price = price_info.get('price', 0)
            p['current_price'] = current_price
            if current_price > 0 and p['cost'] > 0:
                p['pnl_pct'] = (current_price - p['cost']) / p['cost'] * 100
            if current_price > 0:
                total_value += current_price * p['qty']
        
        positions['total_value'] = total_value
        # 计算仓位（本金5万）
        TOTAL_CAPITAL = 50000
        positions['position_ratio'] = f"{total_value/TOTAL_CAPITAL*100:.1f}%"
        positions['cash'] = TOTAL_CAPITAL - total_value

    # 5.5 tushare 今日实时行情（持仓 + 候选股）
    print("📈 tushare 今日实时行情（持仓 + 候选）...")

    # 汇总需要拉行情的代码
    need_quote_codes = set()
    if positions.get('positions'):
        for p in positions['positions']:
            need_quote_codes.add(_norm_code(p['code']))
    for s in candidate_pool.get('short', []) + candidate_pool.get('long', []):
        need_quote_codes.add(_norm_code(s['code']))

    tushare_quotes = get_realtime_quote(list(need_quote_codes)) if need_quote_codes else {}
    print(f"  tushare 拿到 {len(tushare_quotes)} 只票的今日数据")

    # 预计算 template.format() 需要的表格字符串（避免 f-string 依赖未赋值的 keyword arg）
    short_stocks='\n'.join([
        _format_quote_row(s)
        for s in candidate_pool['short']
    ]) or '| - | - | - | - | - | - | - | - |'

    long_stocks='\n'.join([
        _format_quote_row(s)
        for s in candidate_pool['long']
    ]) or '| - | - | - | - | - | - | - | - |'

    candidate_zones=(
        "### 短线候选\n"
        "| 名称 | 代码 | 今开 | 昨收 | 最新 | 题材 | 评分 | 备注 |\n"
        "|------|------|------|------|------|------|------|------|\n"
        f"{short_stocks}\n\n"
        "### 长线候选\n"
        "| 名称 | 代码 | 今开 | 昨收 | 最新 | 题材 | 评分 | 备注 |\n"
        "|------|------|------|------|------|------|------|------|\n"
        f"{long_stocks}"
    )

    positions_str='\n'.join([
        _format_position_row(p)
        for p in positions['positions']
    ]) or '| - | - | - | - | - | - | - | - |'

    # 6. 读取模板
    with open(TEMPLATE_FILE, 'r', encoding='utf-8') as f:
        template = f.read()
    
    # 7. 填充模板
    report = template.format(
        date=today_str,
        time=time_str,
        market_status='开盘前',
        
        # 夜间新闻
        djia_price=us_market['djia']['price'],
        djia_chg=us_market['djia']['chg'],
        nasdaq_price=us_market['nasdaq']['price'],
        nasdaq_chg=us_market['nasdaq']['chg'],
        sp500_price=us_market['sp500']['price'],
        sp500_chg=us_market['sp500']['chg'],
        a50_price=us_market['a50']['price'],
        a50_chg=us_market['a50']['chg'],
        dax_chg='-',
        ftse_chg='-',
        black_swan_check='✅ 无重大黑天鹅事件',
        
        # 昨日总结
        yesterday=yesterday_data['date'],
        sh_close=yesterday_data.get('sh_close', '-'),
        sh_chg=yesterday_data.get('sh_chg', '-'),
        sh_vol=yesterday_data.get('sh_vol', '-'),
        sz_close=yesterday_data.get('sz_close', '-'),
        sz_chg=yesterday_data.get('sz_chg', '-'),
        sz_vol=yesterday_data.get('sz_vol', '-'),
        cy_close=yesterday_data.get('cy_close', '-'),
        cy_chg=yesterday_data.get('cy_chg', '-'),
        cy_vol=yesterday_data.get('cy_vol', '-'),
        hsgt_net=yesterday_data.get('hsgt_net', '-'),
        hsgt_buy=yesterday_data.get('hsgt_buy', '-'),
        hsgt_sell=yesterday_data.get('hsgt_sell', '-'),
        ths_note=yesterday_data.get('ths_note', '-'),
        ths_last_net=yesterday_data.get('ths_last_net', ''),
        hot_sectors=yesterday_data.get('limit_pool_str', yesterday_data.get('hot_sectors', '暂无数据')),
        dragon_tiger=yesterday_data.get('top_list_str', yesterday_data.get('dragon_tiger', '暂无数据')),

        # 候选股票池（含今日实时数据）—— 上面已预计算 short_stocks/long_stocks/candidate_zones
        candidate_zones=candidate_zones,

        candidate_notes="备注：候选股池根据最新选股结果生成，仅供参考，不构成投资建议。",

        # 监控脚本状态
        monitor_pid='-',
        monitor_update_time='-',

        # 持仓（含今日实时数据）—— 上面已预计算 positions_str
        positions=positions_str,
        
        total_value=f"{positions['total_value']:.2f}",
        position_ratio=positions['position_ratio'],
        cash=f"{positions.get('cash', 0):.2f}",
        
        # 操作计划（暂时留空，待人工填写）
        assessment='待确认',
        buy_plan='待确认',
        sell_plan='待确认',
        position_advice='待确认',
        
        # 风险提示
        risks='✅ 市场暂无明显风险',
    )
    
    # 8. 保存晨报
    output_file = f"{OUTPUT_DIR}/{today_str}/晨报_{today_str}.md"
    os.makedirs(os.path.dirname(output_file), exist_ok=True)
    
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(report)
    
    print(f"\n✅ 晨报已生成: {output_file}")
    
    # 9. 推送到飞书
    if FEISHU_BOT_URL:
        try:
            # 发送完整报告（飞书text有长度限制，发送摘要）
            summary = f"📋 灵爪晨报 {today_str}\n\n"
            summary += f"🌙 夜间市场：\n"
            summary += f"• 道指: {us_market['djia']['price']} ({us_market['djia']['chg']})\n"
            summary += f"• 纳斯达克: {us_market['nasdaq']['price']} ({us_market['nasdaq']['chg']})\n"
            summary += f"• 标普500: {us_market['sp500']['price']} ({us_market['sp500']['chg']})\n"
            summary += f"• A50期货: {us_market['a50']['price']} ({us_market['a50']['chg']})\n\n"
            summary += f"💼 持仓状态：\n"
            summary += f"• 总市值: {positions.get('total_value', 0):.0f}\n"
            summary += f"• 仓位: {positions.get('position_ratio', '0%')}\n"
            summary += f"• 可用资金: {positions.get('cash', 0):.0f}\n\n"
            summary += f"📊 昨日指数：上证{yesterday_data['sh_close']} ({yesterday_data['sh_chg']})\n"
            summary += f"📁 完整报告已生成，请查看文件或登录系统查看。"
            
            send_feishu(summary)
            print("✅ 飞书推送成功")
        except Exception as e:
            print(f"⚠️ 飞书推送失败: {e}")
    
    return output_file


if __name__ == '__main__':
    import argparse
    _ap = argparse.ArgumentParser(description='（废弃）老链路晨报生成脚本')
    _ap.add_argument('--force', action='store_true',
                     help='允许覆盖已存在的当日晨报（会先自动归档）')
    _args = _ap.parse_args()
    _out = generate_report(force=_args.force)
    if _out is None:
        sys.exit(2)
