#!/usr/bin/env python3
"""
自选股买入提醒脚本
- 监控未建仓股票，进入买入区间时提醒
- 30秒间隔检查
- 只发买入提醒，不发止盈提醒（因为还没买）
- 增加缩量条件：价格到位 + 缩量（今日量<昨日量）才提醒
- 2016-05-19: 修复重复发送问题，使用文件锁保证单实例
"""
import os
import sys
import fcntl
import time
import json
import re
import urllib.request
from datetime import datetime
import subprocess

PID_FILE = "/tmp/watchlist_monitor.pid"
LOCK_FILE = "/tmp/watchlist_monitor.lock"
VOLUME_FILE = "/tmp/watchlist_volume.json"

# 模拟盘条件单账本：pending_orders 里有显式 buy_low/buy_high/gates，
# 是「模拟盘真正可执行」的口径，与 WATCHLIST 的技术扫描区不同，二者并存。
# 2026-10-28：监控改用模拟盘口径判定，避免推送「已进技术区但模拟盘不能买」的噪声信号。
SIM_ORDERS_FILE = "/vol2/YDL/.openclaw/workspace/a_stock_plan/simulated/positions.json"
# 2026-11-19 新增：财务核验结论缓存（由复盘/风控批次写入）。
# no_earnings_bomb 门槛此前恒返回 None，导致 603379 条件单永远不可能成交。
FINANCE_CHECK_FILE = "/vol2/YDL/.openclaw/workspace/a_stock_plan/daily/latest_finance_check.json"
# 2026-11-24 新增：模拟盘买入指令文件（与 sim_trade_executor.py 共用）
# 根因：此前监控脚本只推送提醒、不写指令 → 条件单成立到实际成交产生 43 分钟延迟，
# 且执行器按「执行时刻现价」成交，导致成交价跑出买入区间上沿（600619 10:13 案例）。
# 现改为：条件单全数成立 → 监控脚本立即写 buy 指令（含成交价上限）→ 执行器 15s 内成交。
DIRECTIVES_FILE = "/vol2/YDL/.openclaw/workspace/a_stock_plan/simulated/directives.json"

# 2026-11-28 Phase1 B6：回踩缩量判定区间（对齐 v1.2 §1.3 pullback_vol_low/high）
# 改前：today_volume < avg_volume * 0.8（单边，只有上界）
# 改后：0.60 ≤ 量比 ≤ 0.80 才是「缩量成立」；涨停日（pullback_limit_vol_max=0.33）单独放行
PULLBACK_VOL_LOW = 0.60
PULLBACK_VOL_HIGH = 0.80
PULLBACK_LIMIT_VOL_MAX = 0.33
# 2026-11-28 Phase1 B7：买入限价溢价（对齐 v1.2 §1.3 buy_limit_premium = 1.005）
# 改前：max_price = buy_high * 1.01（1% 容忍）
# 改后：max_price = buy_high * 1.005（0.5% 容忍）
BUY_LIMIT_PREMIUM = 1.005

TENCENT_MULTIDAY_URL = "https://web.ifzq.gtimg.cn/appstock/app/day/query?code={code}&date={date}"
# 同时点量比缓存（TTL 秒），避免每 30 秒都拉多日分时
_SAME_TIME_VOL_CACHE = {}
_SAME_TIME_VOL_TTL = 300

# 买入提醒去重窗口（秒）。2026-11-09 由 300 改为 1800：
# 原 5 分钟窗口导致每 5 分钟推一批、每批 4-5 条，实测 13:00-13:26 推了 4 批。
ALERT_DEDUP_SEC = 1800

# ============ 单实例锁定 ============
def acquire_lock():
    """使用文件锁确保只有一个实例运行"""
    try:
        lock_fd = open(LOCK_FILE, 'w')
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_fd.write(str(os.getpid()))
        lock_fd.flush()
        return lock_fd
    except (IOError, OSError) as e:
        if 'LOCK_NB' not in str(e) and hasattr(e, 'errno') and e.errno == 11:
            print(f"已有实例运行，无法获取锁 (PID_FILE: {PID_FILE})")
        else:
            print(f"无法获取锁: {e}")
        sys.exit(1)

def release_lock(lock_fd):
    """释放文件锁"""
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        lock_fd.close()
        if os.path.exists(LOCK_FILE):
            os.unlink(LOCK_FILE)
    except:
        pass

# ============ 成交量数据管理 ============
def get_volume_from_sina(codes):
    """通过新浪财经接口获取今日成交量数据（更稳定）"""
    import requests
    import re
    try:
        prefixed = []
        for code in codes:
            if code.startswith(('5', '6', '7', '9')):
                prefixed.append(f"sh{code}")
            else:
                prefixed.append(f"sz{code}")
        
        url = f'http://hq.sinajs.cn/list={",".join(prefixed)}'
        headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'http://finance.sina.com.cn/'}
        resp = requests.get(url, headers=headers, timeout=10)
        resp.encoding = 'gbk'
        
        volumes = {}
        for line in resp.text.split('\n'):
            m = re.search(r'hq_str_(\w+)="(.+?)"', line)
            if not m:
                continue
            code_raw = m.group(1).replace('sh', '').replace('sz', '')
            content = m.group(2)
            parts = content.split(',')
            if len(parts) >= 9:
                try:
                    # 新浪数据格式: parts[8] = 成交量(股)
                    volume_shares = int(parts[8])
                    volumes[code_raw] = volume_shares
                except:
                    pass
        return volumes
    except Exception as e:
        print(f"[SinaVol] 获取成交量失败: {e}")
        return {}

def get_volume_from_adata(codes):
    """通过adata API获取今日成交量数据（备用）"""
    try:
        cmd = f'/usr/bin/python3.12 /home/yu/.hermes/skills/adata-stock-data/scripts/fetch_data.py realtime {" ".join(codes)}'
        result = subprocess.run(
            ['ssh', '-i', '/home/YDL/.ssh/id_ed25519', '-o', 'StrictHostKeyChecking=no',
             'yu@192.168.31.141', cmd],
            capture_output=True, text=True, timeout=30
        )
        volumes = {}
        for line in result.stdout.strip().split('\n'):
            line = line.strip()  # 去除前后空格
            if line.startswith('stock_code') or not line:
                continue
            parts = line.split()
            if len(parts) >= 6:
                code = parts[0]
                try:
                    volume = int(parts[5])  # volume is at index 5
                    volumes[code] = volume
                except:
                    pass
        return volumes
    except Exception as e:
        print(f"[AdataVol] 获取成交量失败: {e}")
        return {}

def get_5day_avg_volume(codes):
    """通过新浪财经接口获取前5个交易日均量（用于缩量判断，更稳定）"""
    import requests
    import json
    avg_volumes = {}
    try:
        for code in codes:
            try:
                # 新浪财经K线接口
                symbol = f'sz{code}' if not code.startswith(('5', '6', '7', '9')) else f'sh{code}'
                url = f'http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData?symbol={symbol}&scale=240&ma=5'
                resp = requests.get(url, timeout=10)
                data = json.loads(resp.text)
                
                if data and len(data) > 0:
                    # 取最新的5日均量数据（ma_volume5字段）
                    latest = data[-1]
                    ma_vol = float(latest.get('ma_volume5', 0))
                    if ma_vol > 0:
                        avg_volumes[code] = ma_vol
            except Exception as e:
                print(f"[SinaKline] 获取{code}均量失败: {e}")
                continue
    except Exception as e:
        print(f"[SinaKline] 获取均量失败: {e}")
    return avg_volumes

def load_previous_volume():
    """加载昨日成交量数据（兼容旧版本）"""
    if os.path.exists(VOLUME_FILE):
        try:
            with open(VOLUME_FILE, 'r') as f:
                data = json.load(f)
                return data.get('volumes', {})
        except:
            return {}
    return {}

def save_current_volume(volumes):
    """保存今日成交量数据（供明日使用）"""
    try:
        with open(VOLUME_FILE, 'w') as f:
            json.dump({'volumes': volumes, 'date': datetime.now().strftime('%Y-%m-%d')}, f)
    except Exception as e:
        print(f"保存成交量失败: {e}")

def is_limit_up_pct(pct, code=None):
    """是否涨停（按板块区分涨跌幅上限：688/300 为 20%，其余 10%）。

    2026-11-28 Phase1 B6：涨停日的缩量阈值单独放行（pullback_limit_vol_max）。
    """
    if pct is None:
        return False
    try:
        pct = float(pct)
    except Exception:
        return False
    code = str(code or "")
    limit = 20.0 if code.startswith(('688', '30')) else 10.0
    return pct >= limit - 0.3


def is_volume_contracted(code, today_volume, avg_volume, pct=None):
    """检查是否缩量（2026-11-28 Phase1 B6：对齐 v1.2 §1.3 pullback_vol_low/high）

    改前：today_volume < avg_volume * 0.8（只有上界，无下界）
    改后：量比落在 [PULLBACK_VOL_LOW=0.60, PULLBACK_VOL_HIGH=0.80] 区间才算缩量成立；
          涨停日（pct 达到板块涨停幅度）按 pullback_limit_vol_max=0.33 单独判定。

    today_volume / avg_volume 同时支持标量和 {code: volume} 字典，
    避免调用方传标量时抛 TypeError 导致整个检查循环中断（2026-10-21 修复）。
    """
    if isinstance(avg_volume, dict):
        avg_volume = avg_volume.get(code, 0)
    if isinstance(today_volume, dict):
        today_volume = today_volume.get(code, 0)

    if not avg_volume or avg_volume == 0:
        # 没有均量数据，跳过缩量检查（假设不缩量）
        return True
    if today_volume == 0:
        return False
    ratio = float(today_volume) / float(avg_volume)
    if is_limit_up_pct(pct, code):
        # 涨停日：量能萎缩到 33% 以下才算「缩量成立」（涨停缩量 = 承接盘扎实）
        return ratio <= PULLBACK_LIMIT_VOL_MAX
    # 正常日：缩量区间 0.60 ≤ 量比 ≤ 0.80
    return PULLBACK_VOL_LOW <= ratio <= PULLBACK_VOL_HIGH


# ============ 模拟盘条件单口径（2026-10-28 新增）============

def load_sim_orders():
    """读取模拟盘 pending_orders（带显式 buy_low/buy_high/gates 的条目）

    只读，不写。positions.json 里 condition 是文本，条件是结构化的 gates，
    这里以 gates 为准，缺失 gates 的条目退回 condition 文本不可判定处理。

    2026-11-25 P0 修复：返回两本账。
      - active：status == 'active_pending' 且 gates 完整 → 走路径 A（条件单口径）
      - closed：status in ('cancelled','filled') 或 gates 缺失 → 走路径 B 之前必须被拦截
    根因：此前只返回 active，取消/已成交的条目会「掉进」路径 B（技术扫描 + 缩量），
    于是 11/25 盘前 002164 宁波东力（11/24 17:30 因短线仓位上限被取消）
    被当成「无模拟盘条件单」的技术扫描标的，误推「🎯买入提醒(缩量确认)」。
    取消线/一票否决的语义在路径 B 完全失效 —— 这是 P0 级误报。
    """
    try:
        with open(SIM_ORDERS_FILE, 'r', encoding='utf-8') as f:
            d = json.load(f)
    except Exception as e:
        print(f"[模拟盘条件单] 读取失败: {e}")
        return {}, {}
    out = {}
    closed = {}
    for o in d.get('pending_orders', []):
        if 'buy_low' not in o or 'buy_high' not in o or not o.get('gates'):
            continue
        if o.get('status') == 'active_pending':
            out[o['code']] = o
        else:
            closed[o['code']] = o
    return out, closed


def load_finance_check(code):
    """读取财务核验结论缓存（复盘/风控批次写入）

    2026-11-19 新增。返回 dict 或 None：
      {"code": "603379", "has_bomb": False, "detail": "Q3 营收 +20.16%、归母 +2.39%"}
    """
    try:
        with open(FINANCE_CHECK_FILE, 'r', encoding='utf-8') as f:
            d = json.load(f)
    except Exception:
        return None
    items = d.get('checks', d if isinstance(d, list) else [])
    for it in items:
        if isinstance(it, dict) and str(it.get('code')) == str(code):
            return it
    return None


def write_buy_directive(code, order, trigger_price, gate_details):
    """条件单全数成立时自动写买入指令（2026-11-24 新增）

    解决 10:13 的两个问题：
    1. 43 分钟执行延迟 —— 此前靠灵爪手工从飞书提醒转成 directives.json
    2. 成交价跑出区间上沿 —— 执行器按执行时刻现价成交；这里把
       max_price 钉在买入区间上沿，min_price 钉在区间下沿，
       超出区间则执行器跳过（而非用错价成交）

    去重：同一 code 若已有 pending 指令则不重复写（执行器另有「已有持仓」保护）。
    """
    try:
        with open(DIRECTIVES_FILE, 'r', encoding='utf-8') as f:
            dirs = json.load(f)
    except Exception:
        dirs = {"directives": []}
    dirs.setdefault("directives", [])

    for x in dirs["directives"]:
        if x.get("code") == code and x.get("action") == "buy" and x.get("status") == "pending":
            print(f"[指令已存在] {code} 已有 pending 买入指令，跳过重复写入")
            return None

    now = datetime.now()
    did = f"{now.strftime('%Y%m%d_%H%M%S')}_{code}_conditional_buy"
    # 成交价上限。
    # 2026-11-27 P0 修复：原来 `max_price = buy_high`（区间上沿），
    # 但价格门槛的判定用的是「**当日最低** 触及区间」——即语义是「回踩进过区间」。
    # 两者口径不一致 → 触发后现价一旦微超上沿（如 50.51 > 50.5）就被执行器
    # 跳过（`px > maxp`），而监控脚本又因「已有 pending 指令」不再重写，
    # **回踩型条件单在趋势票上结构性地永不成交**（605488 实测：09:25 触发，
    # 09:53 起连续 2050 次跳过，15:00 expired，0 成交）。
    # 现在给上限 0.5% 容忍（BUY_LIMIT_PREMIUM=1.005，对齐 v1.2 §1.3）：
    # 既防止用明显更高的现价成交，又不杀死回踩型单。
    # 2026-11-28 Phase1 B7：1.01 → 1.005（buy_limit_premium）
    max_price = order.get("buy_high")
    if max_price:
        try:
            max_price = round(float(max_price) * BUY_LIMIT_PREMIUM, 3)
        except Exception:
            pass
    # 下限用取消线（而非买入区间下沿）：条件单语义是「回踩进区间即成交」，
    # 触发后价格继续下探到区间下方仍属有效买点，但跌破取消线即失效。
    min_price = order.get("cancel_below")
    if min_price is None:
        min_price = order.get("buy_low")
    # 预算与股数：从 action 文本「买入200股(~2700)」解析
    # 注意：预算必须 >= 股数×成交价，否则执行器按 budget 反算股数会少买一手。
    # 2026-11-24 测试：预算 2700 / 现价 14.05 → 只买到 100 股（200 股需 2810）。
    # 现按 max(声明预算, 股数×触发价×1.02) 取值，保证足额成交。
    # 2026-11-27 P0 修复：A股最小交易单位 100 股。声明股数若不是 100 的整数倍
    #   （例：605488 写「买入90股」），执行器按整手向下取整会把股数归零 → 指令静默失效。
    #   这里在**写入时**就把股数向上取整到整手，并按取整后的股数算预算。
    budget = 0.0
    shares = None
    act = str(order.get("action", ""))
    if "~" in act:
        try:
            budget = float(act.split("~")[1].split(")")[0].strip().lstrip("¥¥ "))
        except Exception:
            budget = 0.0
    try:
        import re as _re
        _m = _re.search(r"(\d+)\s*股", act)
        if _m:
            shares = int(_m.group(1))
    except Exception:
        shares = None
    if shares:
        # 向上取整到整手（100 股），避免向下取整归零导致死单
        shares = -(-int(shares) // 100) * 100
    if shares and trigger_price:
        # 预算按「股数 × 可能成交的最高价 × 1.02」估算，
        # 最高价取 max(触发价, 成交价上限)，避免执行价高于触发价时预算不足。
        px_top = float(trigger_price)
        try:
            if max_price:
                px_top = max(px_top, float(max_price))
        except Exception:
            pass
        need = shares * px_top * 1.02
        budget = max(budget, need)
    if budget <= 0:
        budget = 5000.0

    # 2026-11-28 Phase3 C2/C6：形态判定 + 新字段（rail/shape/risk_share）
    _p3 = None
    _shape_info = {}
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import strategy_gates_p3 as _p3
        from strategy_gates import normalize_rail as _norm_rail
        _shape_info = _p3.check_shape_gate(code)
    except Exception:
        _shape_info = {}
        try:
            from strategy_gates import normalize_rail as _norm_rail
        except Exception:
            _norm_rail = lambda r: "波段"

    directive = {
        "id": did,
        "code": code,
        "name": order.get("name", code),
        "action": "buy",
        "reason": (f"条件单全数成立（{now.strftime('%Y-%m-%d %H:%M:%S')} 自动写入）：{gate_details}"),
        "shares": shares,
        "budget": budget,
        "max_price": max_price,
        "min_price": min_price,
        "stop_loss": order.get("stop_loss"),
        "take_profit_1": order.get("take_profit_1"),
        "take_profit_2": order.get("take_profit_2"),
        # 2026-11-28 Phase3 C6：rail 统一两轨制（波段/趋势），历史 '长线' → '波段'
        "rail": _norm_rail(order.get("rail")),
        # C6：形态字段（突破/回踩/企稳），None = 三形态均不成立
        "shape": _shape_info.get("shape"),
        "breakout_level": _shape_info.get("breakout_level"),
        "support_level": _shape_info.get("support_level"),
        "shape_reason": _shape_info.get("reason"),
        "risk_share": None,      # 由执行器 C3 风险预算回填
        "env_k": None,           # 由执行器 C1 环境闸门回填
        "not_before": now.isoformat(),
        "valid_until": f"{now.strftime('%Y-%m-%d')}T15:00:00",
        "status": "pending",
        "created_at": now.isoformat(),
        "trigger_evidence": (f"监控脚本判定：现价 {trigger_price}，买入区间 "
                             f"{order.get('buy_low')}-{order.get('buy_high')}，"
                             f"取消线 {order.get('cancel_below')} 未击穿"),
        "auto_generated": True,
    }
    dirs["directives"].append(directive)
    tmp = DIRECTIVES_FILE + ".tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(dirs, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DIRECTIVES_FILE)
    print(f"[指令已写入] {code} {directive['id']}｜预算 {budget:.0f}｜"
          f"限价区间 {min_price}-{max_price}")
    return directive


def load_held_codes():
    """读取模拟盘当前持仓代码集合

    2026-11-09 修复：监控脚本只读 pending_orders，没有排除 positions，
    导致已持仓标的（如 300623 捷捷微电）仍被反复推送「买入提醒」。
    """
    try:
        with open(SIM_ORDERS_FILE, 'r', encoding='utf-8') as f:
            d = json.load(f)
    except Exception as e:
        print(f"[持仓] 读取失败: {e}")
        return set()
    out = set()
    for p in d.get('positions', []) or d.get('holdings', []) or []:
        c = str(p.get('code', '')).strip()
        if c:
            out.add(c)
    return out


# ============ 趋势过滤（2026-11-09 新增）============
# 背景：旧逻辑只有「价格进区间 + 缩量」两个条件，在下跌通道里「回踩+缩量」
# 是最常见的形态，导致 9470 次提醒、0 次成交。必须加趋势门槛拦掉接飞刀信号。
_TREND_CACHE = {}
_TREND_TTL = 900  # 15分钟缓存，避免每30秒都拉K线


def get_trend_info(code):
    """取 MA20 及其斜率，判断是否处于上升趋势

    返回 dict:
      ma20        当前MA20（None=取数失败）
      ma20_slope  MA20的10日变化率（%）
      above_ma20  现价是否站上MA20
      valid       数据是否有效（不足20根K线时为False）
    """
    import requests
    key = code
    now = time.time()
    cached = _TREND_CACHE.get(key)
    if cached and now - cached[0] < _TREND_TTL:
        return cached[1]

    result = {'ma20': None, 'ma20_slope': None, 'above_ma20': False, 'valid': False}
    try:
        symbol = f'sh{code}' if code.startswith(('5', '6', '7', '9')) else f'sz{code}'
        url = (f'http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/'
               f'CN_MarketData.getKLineData?symbol={symbol}&scale=240&ma=5')
        resp = requests.get(url, timeout=15)
        data = resp.json()
        closes = [float(x['close']) for x in data]
        if len(closes) >= 30:
            ma20 = sum(closes[-20:]) / 20
            ma20_prev = sum(closes[-30:-10]) / 20
            result['ma20'] = round(ma20, 3)
            result['ma20_slope'] = round((ma20 / ma20_prev - 1) * 100, 2) if ma20_prev > 0 else None
            result['valid'] = True
    except Exception as e:
        print(f"[趋势] 获取{code}失败: {e}")

    _TREND_CACHE[key] = (now, result)
    return result


def check_trend_gate(code, price, label=''):
    """趋势门槛：拒绝接飞刀

    判定规则（2026-11-09）：
      1. 必须站上 MA20 —— 未站上一律拒绝（下行通道中“回踩+缩量”是最常见形态）
      2. 且满足其一：
         a. MA20 斜率 >= 0（均线本身走平/上行，趋势已确认）
         b. 现价高于 MA20 达 5% 以上（均线仍微跌但股价强势收复，属反转初期）

    返回 (成立与否, 说明文字)。取数失败时返回 None（无法判定）。
    """
    t = get_trend_info(code)
    if not t['valid'] or t['ma20'] is None:
        return None, f"{label}趋势维度无法判定（K线数据不足）"
    ma20 = t['ma20']
    slope = t['ma20_slope']
    above = price >= ma20
    dist = (price / ma20 - 1) * 100
    if not above:
        return False, (f"MA20={ma20:.2f}(斜率{slope:+.1f}%) "
                       f"现价{price:.2f}未站上MA20（偏离{dist:+.1f}%）→ 下跌通道，拒绝接飞刀")
    if slope is not None and slope >= 0:
        return True, f"MA20={ma20:.2f} 斜率{slope:+.1f}% 现价{price:.2f}站上MA20（{dist:+.1f}%）→ 趋势确认"
    if dist >= 5.0:
        return True, (f"MA20={ma20:.2f} 斜率{slope:+.1f}% 现价{price:.2f}站上MA20（{dist:+.1f}%）"
                       f"→ 强势收复（超MA20 5%以上）")
    return False, (f"MA20={ma20:.2f} 斜率{slope:+.1f}% 现价{price:.2f}站上MA20但仅{dist:+.1f}% "
                   f"→ 均线仍下行，未确认反转")


def load_latest_zones():
    """从最新一天的候选股评估 JSON 读取买入区间，覆盖硬编码 WATCHLIST

    2026-11-09 修复：WATCHLIST 里的区间是 2026-11-05 收盘重算后写死的，
    到 11-09 已过期 4 天。鼎胜新材当时跌穿下沿（区间 14.75，现价 13.98），
    区间完全失效却还在参与判定 —— 属于用过期数据做决策。
    这里改为每天重新评估后读取最新 JSON，区间随数据滚动。
    """
    base = "/vol2/YDL/.openclaw/workspace/a_stock_plan/daily"
    try:
        days = sorted([d for d in os.listdir(base) if re.match(r'^\d{4}-\d{2}-\d{2}$', d)], reverse=True)
    except Exception as e:
        print(f"[区间刷新] 读取日目录失败: {e}")
        return {}, None

    for day in days:
        ddir = os.path.join(base, day)
        try:
            files = sorted([f for f in os.listdir(ddir) if f.startswith('候选股评估') and f.endswith('.json')],
                           reverse=True)
        except Exception:
            continue
        for fn in files:
            path = os.path.join(ddir, fn)
            try:
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except Exception:
                continue
            zones = {}
            for r in data:
                c = str(r.get('code', ''))
                if not c:
                    continue
                zones[c] = {
                    'buy_low': r.get('buy_low'),
                    'buy_high': r.get('buy_high'),
                    'stop': r.get('stop'),
                    'target_low': r.get('target_low'),
                    'target_high': r.get('target_high'),
                    'note': f"距MA20 {r.get('distance_ma20', 0):+.1f}%",
                    'ma20': r.get('ma20'),
                }
            if zones:
                print(f"[区间刷新] 使用 {day}/{fn} 的 {len(zones)} 条区间")
                return zones, f"{day}/{fn}"
    return {}, None


def get_day_low(code):
    """取当日最低价（腾讯分时序列），失败或非当日数据返回 None

    ⚠️ 2026-11-24 P0 修复：腾讯分时接口在开盘前返回的是「上一交易日」的
    分时（date 字段 = 20261123），代码未校验日期就取 min(lows)，
    导致用昨天的最低价去判定今天的「取消线击穿」/「回踩区间」——
    11/24 08:31 盘前监控误报 300613 当日最低 63.70 <= 取消线 66.4，
    把仍然有效的条件单一票否决掉。
    修复：校验 date 字段是否为今日，不是则返回 None（无当日数据 → 不参与判定）。
    """
    try:
        prefixed = f'sh{code}' if code.startswith(('5', '6', '7', '9')) else f'sz{code}'
        url = f'https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={prefixed}&_var=min_data'
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        raw = urllib.request.urlopen(req, timeout=15).read().decode('gbk', errors='ignore')
        j = json.loads(raw[raw.index('{'):])
        node = j['data'][prefixed]
        today = datetime.now().strftime('%Y%m%d')
        dnode = node['data'] if isinstance(node.get('data'), dict) else {}
        data_date = str(dnode.get('date', '')).replace('-', '')
        if data_date and data_date != today:
            print(f"[当日最低] {code} 接口返回的是 {data_date} 数据（非今日 {today}），"
                  f"开盘前无当日行情 → 跳过当日最低判定")
            return None
        rl = node['data']['data'] if isinstance(node.get('data'), dict) else node['data']
        lows = [float(b.split()[1]) for b in rl if len(b.split()) >= 2]
        return min(lows) if lows else None
    except Exception as e:
        print(f"[当日最低] {code} 获取失败: {e}")
        return None


def get_same_time_volume_ratio(code):
    """同时点量比 = 今日截至当前分钟的累计量 / 前 N 日同一分钟的累计量均值

    为什么不用「今日总量 / 5日均量」：日内成交呈 U 型分布，开盘早段量占比高，
    用全天量对比全天均量会在早盘严重低估缩量程度。必须同时点对比。
    阈值 0.8：<0.8 视为缩量成立。

    返回 (ratio, detail)；数据不足时返回 (None, detail)。
    """
    now = time.time()
    cached = _SAME_TIME_VOL_CACHE.get(code)
    if cached and now - cached['ts'] < _SAME_TIME_VOL_TTL:
        return cached['ratio'], cached['detail']

    import urllib.request
    detail = ""
    ratio = None
    try:
        today = datetime.now().strftime('%Y-%m-%d')
        prefixed = f'sh{code}' if code.startswith(('5', '6', '7', '9')) else f'sz{code}'
        url = TENCENT_MULTIDAY_URL.format(code=prefixed, date=today)
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        raw = urllib.request.urlopen(req, timeout=20).read().decode('utf-8', errors='ignore')
        j = json.loads(raw[raw.index('{'):])
        node = j['data'][prefixed]['data']
        days = {}
        for day in node:
            cum = 0
            series = {}
            for b in day['data']:
                p = b.split()
                if len(p) >= 3:
                    cum += int(p[2])
                    series[p[0]] = cum
            days[day['date']] = series
        if not days:
            return None, "多日分时无数据"

        today_key = max(days.keys())
        # ⚠️ 2026-11-24 修复：开盘前接口只到上一交易日，此时用「latest 日」
        # 算量比等于拿昨天跟昨天比，得出的是历史量比而非今日缩量，
        # 会把「缩量门槛」判成假成立。必须确认最新数据日 == 今日。
        if today_key.replace('-', '') != datetime.now().strftime('%Y%m%d'):
            detail = f"接口最新数据日 {today_key} 非今日（开盘前无当日分时），量比无法判定"
            _SAME_TIME_VOL_CACHE[code] = {'ts': now, 'ratio': None, 'detail': detail}
            return None, detail
        today_series = days[today_key]
        if not today_series:
            return None, "今日分时为空"
        target = max(today_series.keys())

        prev = [days[d][target] for d in sorted(days.keys())
                if d != today_key and target in days[d]]
        tv = today_series[target]
        if not prev or not tv:
            detail = f"样本不足（历史同时点命中 {len(prev)} 个）"
            return None, detail
        avg = sum(prev) / len(prev)
        ratio = tv / avg
        detail = (f"同时点 {target[:2]}:{target[2:]} 分｜今日累计 {tv:,} 手 vs "
                  f"前{len(prev)}日同时点均量 {avg:,.0f} 手｜量比 {ratio:.3f}")
    except Exception as e:
        detail = f"同时点量比获取失败: {e}"

    _SAME_TIME_VOL_CACHE[code] = {'ts': now, 'ratio': ratio, 'detail': detail}
    return ratio, detail


def get_index_drop_pct(index_codes):
    """取指数当日涨跌幅（负值代表下跌），返回 {code: pct}

    2026-11-23 改造：同花顺 iFinD 指数快照为主源，新浪为兜底。
    ⚠️ 指数代码必须按 kind 判定前缀：上证 000001 是 sh000001，
    若按普通个股规则会变成 sz000001（深市平安银行），数值完全对不上。
    """
    if not index_codes:
        return {}
    # 同花顺主源
    try:
        import sys as _sys, os as _os
        _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
        from quote_unified import fetch_ths
        out = {}
        ths_got = fetch_ths(index_codes)
        for c in index_codes:
            bare = str(c).replace('sh', '').replace('sz', '')
            d = ths_got.get(bare)
            if d and d.get('pct') is not None:
                out[bare] = round(d['pct'], 3)
        if out:
            return out
    except Exception as e:
        print(f"[指数跌幅] 同花顺获取失败，回落新浪: {e}")

    # 新浪兜底
    try:
        prefixed = []
        for c in index_codes:
            # 已带前缀的直接用，避免重复拼接（如 szsz399006）
            if c.startswith(('sh', 'sz')):
                prefixed.append(c)
            else:
                prefixed.append(f'sh{c}' if c.startswith(('5', '6', '7', '9')) else f'sz{c}')
        url = f'http://hq.sinajs.cn/list={",".join(prefixed)}'
        import requests
        resp = requests.get(url, headers={'User-Agent': 'Mozilla/5.0',
                                          'Referer': 'http://finance.sina.com.cn/'}, timeout=15)
        resp.encoding = 'gbk'
        import re as _re
        out = {}
        for line in resp.text.split('\n'):
            m = _re.search(r'hq_str_(\w+)="(.+?)"', line)
            if not m:
                continue
            code = m.group(1).replace('sh', '').replace('sz', '')
            parts = m.group(2).split(',')
            if len(parts) < 4:
                continue
            try:
                price = float(parts[3])
                prev = float(parts[2])
                if prev > 0:
                    out[code] = round((price - prev) / prev * 100, 3)
            except Exception:
                pass
        return out
    except Exception as e:
        print(f"[指数跌幅] 获取失败: {e}")
        return {}


def evaluate_gate(gate, code, price, day_low, pct=None):
    """判定单个 gate。返回 (成立与否, 说明文字)

    成立= True / False / None(无法判定)
    """
    gtype = gate.get('type')
    # 2026-11-23 P0 铁律：任何行情价格字段参与平仓类判定前必须先校验有效性。
    # 盘前腾讯接口对 high/low 返回 0.000，若直接采信会让「当日最低 <= 取消线」
    # 恒真 → 条件单被误取消 / 买点被误判。此处统一过滤。
    if day_low is not None and (day_low <= 0 or (price and day_low > price)):
        day_low = None
    if gtype == 'price':
        lo, hi = gate.get('low'), gate.get('high')
        # 2026-11-19 修复：原判定 `or (day_low <= hi)` 缺下界，导致价格跌破区间下沿
        # （如现价 46.35 对区间 48.50-49.50）也算「回踩成立」——把接飞刀误判成买点。
        # 正确语义：现价在区间内，或当日最低落在区间内（盘中回踩过）。
        in_range = lo <= price <= hi
        touched = day_low is not None and lo <= day_low <= hi
        ok = in_range or touched
        return ok, (f"价格 {price}（当日最低 {day_low}）"
                    f"{'已' if ok else '未'}进入 {lo}-{hi}"
                    f"{'（现价在区间内）' if in_range else ''}"
                    f"{'（当日最低触及区间）' if (touched and not in_range) else ''}")
    if gtype == 'volume_contract':
        thr = gate.get('threshold', PULLBACK_VOL_HIGH)
        ratio, detail = get_same_time_volume_ratio(code)
        if ratio is None:
            return None, f"缩量维度无法判定（{detail}）"
        # 2026-11-28 Phase1 B6：区间判定 [0.60, 0.80]；涨停日单独按 ≤0.33 判。
        # threshold 若由条件单显式给出且不是旧默认 0.8，则尊重条件单自身的上限，
        # 但仍套用区间下界（除非涨停日）。
        if is_limit_up_pct(pct, code):
            ok = ratio <= min(thr, PULLBACK_LIMIT_VOL_MAX)
            band = f"涨停日 ≤{min(thr, PULLBACK_LIMIT_VOL_MAX)}"
        else:
            low = PULLBACK_VOL_LOW
            ok = (low <= ratio <= thr) if thr != PULLBACK_VOL_HIGH else (low <= ratio <= PULLBACK_VOL_HIGH)
            band = f"[{low:.2f}, {thr:.2f}]"
        return ok, f"缩量：{detail}｜阈值区间 {band} → {'成立' if ok else '不成立'}"
    if gtype == 'market_stable':
        max_drop = gate.get('max_drop_pct', 1.5)
        drops = get_index_drop_pct(gate.get('index_codes', []))
        if not drops:
            return None, "大盘企稳维度无法判定（指数行情缺失）"
        # 要求：任一指数当日跌幅不超过 max_drop%（即最差的那个也不能跌超）
        worst = min(drops.values())
        ok = worst > -max_drop
        detail = "、".join(f"{c} {v:+.2f}%" for c, v in drops.items())
        return ok, f"大盘企稳：{detail}｜门槛 跌幅<{max_drop}% → {'成立' if ok else '不成立'}"
    if gtype == 'index_drop':
        max_drop = gate.get('max_drop_pct', 2.0)
        drops = get_index_drop_pct(gate.get('index_codes', []))
        if not drops:
            return None, "指数跌幅维度无法判定（指数行情缺失）"
        worst = min(drops.values())
        ok = worst > -max_drop
        detail = "、".join(f"{c} {v:+.2f}%" for c, v in drops.items())
        return ok, f"指数门槛：{detail}｜要求跌幅<{max_drop}% → {'成立' if ok else '不成立'}"
    if gtype == 'no_earnings_bomb':
        # 2026-11-19 修复：此前恒返回 None，导致 603379 条件单永远不可能成交
        # （all_ok 要求每个 gate 都 True）。现读取复盘/风控批次写入的财务核验结论缓存。
        fin = load_finance_check(code)
        if fin is None:
            return None, "无业绩雷维度：财务核验结论缺失（等待复盘批次写入）"
        if fin.get('has_bomb'):
            return False, (f"无业绩雷：不成立 — {fin.get('detail', '财务核验未通过')}")
        return True, f"无业绩雷：成立 — {fin.get('detail', '财务核验通过')}"
    if gtype == 'trend_gate':
        # 2026-11-09 新增：条件单可显式声明趋势门槛，避免「价格进区间+缩量」
        # 在下跌通道里被当作买点（接飞刀）。规则与 check_trend_gate 一致。
        ok, desc = check_trend_gate(code, price)
        return ok, f"趋势门槛：{desc}"
    return None, f"未知门槛类型 {gtype}"



# ============ 配置 ============
# 2026-11-26 统一走 scripts/feishu_notify.py
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from feishu_notify import send_text as _feishu_send_text, is_ok as _feishu_is_ok

# 自选股池（未建仓，等待买入提醒）
# === 2026-11-05 收盘后重新评估更新 ===
# 候选股买入区间（来自候选股重新评估脚本 2026-11-05 15:30）
# 数据源：a_stock_plan/daily/2026-11-05/候选股评估_20261105_1530.json
WATCHLIST = {
    '002475': {'name': '立讯精密', 'buy_low': 46.39, 'buy_high': 48.32, 'stop': 44.07, 'target_low': 50.73, 'target_high': 52.25, 'note': '距MA20 +7.4%'},
    '300552': {'name': '万集科技', 'buy_low': 18.25, 'buy_high': 20.95, 'stop': 17.34, 'target_low': 21.99, 'target_high': 22.95, 'note': '距MA20 -3.7%'},
    '600552': {'name': '凯盛科技', 'buy_low': 11.71, 'buy_high': 13.62, 'stop': 11.12, 'target_low': 14.3, 'target_high': 15.42, 'note': '距MA20 -2.1%'},
    '300613': {'name': '富瀚微', 'buy_low': 67.27, 'buy_high': 70.7, 'stop': 63.91, 'target_low': 74.24, 'target_high': 76.68, 'note': '距MA20 +4.7%'},
    '603876': {'name': '鼎胜新材', 'buy_low': 14.75, 'buy_high': 15.5, 'stop': 14.01, 'target_low': 16.27, 'target_high': 18.13, 'note': '距MA20 +0.4%'},
    '300623': {'name': '捷捷微电', 'buy_low': 24.76, 'buy_high': 29.04, 'stop': 23.52, 'target_low': 30.49, 'target_high': 31.96, 'note': '距MA20 -3.1%'},
    '002407': {'name': '多氟多', 'buy_low': 21.47, 'buy_high': 25.43, 'stop': 20.39, 'target_low': 26.7, 'target_high': 30.0, 'note': '距MA20 -2.8%'},
    '603379': {'name': '三美股份', 'buy_low': 47.02, 'buy_high': 48.43, 'stop': 44.67, 'target_low': 50.85, 'target_high': 53.02, 'note': '距MA20 +14.4%'},
    # 2026-11-09 新增：光伏ETF（华泰柏瑞中证光伏产业）
    # 区间锚定 MA20 与30日区间，不随现价漂移；趋势门槛由条件单 gates 显式声明
    '515790': {'name': '光伏ETF华', 'buy_low': 0.7095, 'buy_high': 0.7395, 'stop': 0.674, 'target_low': 0.78, 'target_high': 0.825, 'note': 'MA20=0.718 斜率-5.3% 待确认反转'},
    # 2026-11-19 老大指示加入：600619 海立股份
    # 11/19 涨停收 15.07，量比2.90 换手14.3%；但现价远高于算法买入区间(12.87-13.26)，
    # 属追高位置 —— 仅作观察候选，不下条件买单，等回落进区间再议。
    '600619': {'name': '海立股份', 'buy_low': 12.87, 'buy_high': 13.26, 'stop': 12.23, 'target_low': 13.92, 'target_high': 15.37, 'note': '11/19涨停15.07 追高观察中，未站上买入区间'},
    # ===== 2026-11-24 收盘后新增：机器人链回踩候选（老大授权灵爪自主决策）=====
    # 背景：11/24 涨停 50 家、跌停 3 家，机器人链占 25 家（50%），是唯一成建制主线；
    # 但上证收 3548 跌破 MA20 3624（-2.08%，斜率 -0.85%）→ 弱指数强题材。
    # 处置：只挂「回踩 MA20 附近 + 缩量」的条件单，绝不追当日涨停。
    # 区间由 2026-11-24 收盘评估 JSON 滚动覆盖，此处为初始兜底值。
    '605488': {'name': '福莱新材', 'buy_low': 47.90, 'buy_high': 50.50, 'stop': 45.00, 'target_low': 56.00, 'target_high': 60.00, 'note': '机器人链2连板 MA20=49.04 斜率+3.6% 回踩MA20接'},
    '002931': {'name': '锋龙股份', 'buy_low': 43.60, 'buy_high': 46.00, 'stop': 41.00, 'target_low': 51.00, 'target_high': 55.00, 'note': '机器人链2连板 MA20=44.61 斜率+2.4% 回踩MA20接'},
    '603666': {'name': '亿嘉和', 'buy_low': 26.30, 'buy_high': 27.80, 'stop': 24.50, 'target_low': 30.50, 'target_high': 33.00, 'note': '机器人链2连板 MA20=26.74 斜率+1.1% 回踩MA20接'},
    '002164': {'name': '宁波东力', 'buy_low': 18.90, 'buy_high': 19.60, 'stop': 17.60, 'target_low': 21.50, 'target_high': 23.00, 'note': '机器人链2连板 MA20=19.36 斜率+2.4% 回踩MA20接'},
    '002708': {'name': '光洋股份', 'buy_low': 21.50, 'buy_high': 22.80, 'stop': 20.20, 'target_low': 25.00, 'target_high': 27.00, 'note': '机器人链2连板 MA20=21.63 斜率+7.7% 回踩MA20接'},
}

# ============ 已移除个股持仓监控 ============
# 长江电力、鼎胜新材的止损/止盈监控已集成到 auto_stock_alert.py
# 本脚本现在专注于ETF接回监控

# ============ 函数 ============

def get_realtime(codes):
    """获取实时数据（2026-11-23 改造：同花顺 iFinD 主源 + 腾讯兜底）

    老大拍板：接入同花顺后不再走新浪单源。
      路径 A：同花顺 iFinD（官方源，字段全，自带前复权K线）
      路径 B：新浪 hq.sinajs.cn（保留作为兜底，零依赖）
    返回 {6位代码: {price, pct}}（保持原有字段约定）
    """
    try:
        import sys as _sys, os as _os
        _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
        from quote_unified import fetch_ths, fetch_tencent
        out = {}
        for src_fn in (fetch_ths, fetch_tencent):
            try:
                got = src_fn(codes)
            except Exception:
                got = {}
            for c, d in got.items():
                if c not in out:
                    out[c] = {'price': d.get('price') or d.get('close'),
                              'pct': d.get('pct', 0),
                              'day_low': d.get('low'),
                              'day_high': d.get('high'),
                              'source': d.get('source')}
        if out:
            return out
    except Exception as e:
        print(f"[同花顺] 获取失败，回落新浪: {e}")

    # ---- 兜底：新浪接口 ----
    import requests
    import re
    prefixed = []
    for code in codes:
        if code.startswith(('5', '6', '7', '9')):
            prefixed.append(f"sh{code}")
        else:
            prefixed.append(f"sz{code}")
    
    url = f'http://hq.sinajs.cn/list={",".join(prefixed)}'
    headers = {'User-Agent': 'Mozilla/5.0', 'Referer': 'http://finance.sina.com.cn/'}
    
    try:
        resp = requests.get(url, headers=headers, timeout=15)
        resp.encoding = 'gbk'
    except:
        return {}
    
    results = {}
    for line in resp.text.split('\n'):
        m = re.search(r'hq_str_(\w+)="(.+?)"', line)
        if not m:
            continue
        code_raw = m.group(1).replace('sh', '').replace('sz', '')
        content = m.group(2)
        parts = content.split(',')
        if len(parts) < 10:
            continue
        try:
            price = float(parts[3]) if parts[3] != '0' else 0
            prev_close = float(parts[2]) if parts[2] else 0
            if prev_close > 0:
                pct = (price - prev_close) / prev_close * 100
            else:
                pct = 0
            hi = float(parts[4]) if len(parts) > 4 else 0
            lo = float(parts[5]) if len(parts) > 5 else 0
            results[code_raw] = {'price': price, 'pct': pct,
                                 'day_low': lo if lo > 0 else None,
                                 'day_high': hi if hi > 0 else None,
                                 'source': 'sina'}
        except:
            pass
    return results

def send_alert(msg):
    """发送飞书提醒（带去重）"""
    import hashlib
    import hmac
    import base64
    import urllib.request
    import json
    
    # 去重检查：同一个消息30分钟内不重复发送
# 2026-11-09：原为 5 分钟，导致每 5 分钟推一批、每批 4-5 条，实际刷屏。
# 拉长到 30 分钟，与风控检查节奏对齐。
    now = time.time()
    msg_hash = hashlib.md5(msg.encode()).hexdigest()
    cache_key = f'/tmp/watchlist_alert_cache_{msg_hash}'
    
    try:
        if os.path.exists(cache_key):
            last_time = float(open(cache_key).read().strip())
            if now - last_time < ALERT_DEDUP_SEC:  # 默认30分钟内不重复
                return
        open(cache_key, 'w').write(str(now))
        # 清理过期缓存（24小时前）
        for f in os.listdir('/tmp'):
            if f.startswith('watchlist_alert_cache_') and (now - os.path.getmtime(f'/tmp/{f}') > 86400):
                try:
                    os.unlink(f'/tmp/{f}')
                except:
                    pass
    except:
        pass
    
    try:
        # 2026-11-26 改走 feishu_notify：统一校验 code==0，密钥单点维护
        # （原 2026-10-23 修复的语义保留：HTTP 200 + code!=0 必须判失败）
        resp = _feishu_send_text(msg, timeout=10)
        if not _feishu_is_ok(resp):
            print(f"❌ 发送失败(飞书返回错误): code={resp.get('code')} msg={resp.get('msg')}")
            return
        print(f"✅ 提醒已投递: {str(resp)[:120]}")
    except Exception as e:
        print(f"发送失败: {e}")

def is_trading_hours():
    """检查是否在交易时间内"""
    from datetime import time as dt_time
    now = datetime.now()
    
    if now.weekday() >= 5:
        return False
    
    current_time = now.time()
    morning_start = dt_time(9, 15)
    morning_end = dt_time(11, 30)
    afternoon_start = dt_time(13, 0)
    afternoon_end = dt_time(15, 0)
    
    in_morning = morning_start <= current_time <= morning_end
    in_afternoon = afternoon_start <= current_time <= afternoon_end
    
    return in_morning or in_afternoon

def check_watchlist():
    """检查候选股是否进入买入区间，触发缩量确认提醒

    2026-10-28：采用模拟盘口径（pending_orders.gates）判定。
    - 模拟盘有条件单的标的：按 gates 全部门槛判定，全部成立才提醒
    - 无模拟盘条件单的标的：沿用技术扫描区 + 缩量确认（保持原有行为）
    """
    codes = list(WATCHLIST.keys())
    quotes = get_realtime(codes)
    sim_orders, closed_orders = load_sim_orders()
    if closed_orders:
        print(f"[已关闭条件单拦截] {len(closed_orders)} 只条件单已取消/成交，"
              f"不再走技术扫描路径: {', '.join(sorted(closed_orders))}")
    # 2026-11-09 修复：排除已持仓标的，避免「持仓中还在推买入提醒」
    held = load_held_codes()
    if held:
        print(f"[持仓排除] 本轮跳过已持仓: {', '.join(sorted(held))}")

    # 2026-11-09 修复：用最新评估 JSON 覆盖硬编码区间（区间随数据滚动，避免过期）
    zones, zone_src = load_latest_zones()
    if zones:
        for c, z in zones.items():
            if c in WATCHLIST and z.get('buy_low') and z.get('buy_high'):
                WATCHLIST[c].update({
                    'buy_low': z['buy_low'], 'buy_high': z['buy_high'],
                    'stop': z.get('stop', WATCHLIST[c].get('stop')),
                    'target_low': z.get('target_low', WATCHLIST[c].get('target_low')),
                    'target_high': z.get('target_high', WATCHLIST[c].get('target_high')),
                    'note': z.get('note', ''),
                })
        print(f"[区间刷新] 已用 {zone_src} 覆盖 {len(zones)} 条买入区间")
    else:
        print("[区间刷新] 未找到评估 JSON，沿用硬编码区间（可能已过期）")

    # 获取成交量数据（仅用于无模拟盘条件单的标的）
    try:
        today_vol = get_volume_from_sina(codes)
        avg_vol = get_5day_avg_volume(codes)
    except Exception as e:
        print(f"[成交量] 获取失败: {e}")
        today_vol, avg_vol = {}, {}

    alerts = []
    for code, info in WATCHLIST.items():
        if code not in quotes:
            continue
        price = quotes[code]['price']
        name = info['name']

        # 2026-11-09 修复：已持仓标的不再推买入提醒
        if code in held:
            print(f"[已持仓跳过] {name}({code}) 现价{price}")
            continue

        # ============ 路径 A：模拟盘有条件单 → 按 gates 判定 ============
        # 条件单以自身 gates 为唯一裁决口径（含 trend_gate），不再叠加全局趋势门槛，
        # 否则条件单在趋势未反转时会永远等不到成交。技能 entry-band-construction 亦要求
        # 「让趋势门槛决定 dips 是否算入场」，即由条件单显式声明，而非脚本全局拦截。
        if code in sim_orders:
            order = sim_orders[code]
            day_low = info.get('day_low')
            # 模拟盘口径的当日最低价（新浪实时接口未提供，用分时补齐）
            if day_low is None:
                day_low = get_day_low(code)
            # 2026-11-19 修复：取消线此前无任何代码执行，条件单击穿 cancel_below 后
            # 仍会继续参与判定（如 515790 已跌破 0.66）。取消线是一票否决。
            cancel_below = order.get('cancel_below')
            if cancel_below is not None and day_low is not None and day_low <= cancel_below:
                print(f"[取消线击穿] {name}({code}) 现价{price}｜当日最低 {day_low} <= 取消线 {cancel_below} → 条件单失效")
                continue
            results = []
            all_ok = True
            for gate in order['gates']:
                ok, desc = evaluate_gate(gate, code, price, day_low,
                                        pct=quotes.get(code, {}).get('pct'))
                results.append((gate.get('desc', gate.get('type')), ok, desc))
                if ok is not True:
                    all_ok = False
            if not all_ok:
                def _label(ok):
                    if ok is True:
                        return "成立"
                    if ok is False:
                        return "不成立"
                    return "无法判定"
                pending_desc = "；".join(
                    f"{n}→{_label(ok)}" for n, ok, _ in results)
                print(f"[模拟盘条件未满足] {name}({code}) 现价{price}｜{pending_desc}")
                continue
            detail_lines = "\n".join(f"  ✅ {n}：{d}" for n, _, d in results)
            # 2026-11-24 新增：全数成立 → 立即写买入指令（执行器 15s 内成交）
            # 不再依赖灵爪手工转写，消除 43 分钟延迟与错价成交。
            gate_summary = "；".join(f"{n}成立" for n, _, _ in results)
            try:
                write_buy_directive(code, order, price, gate_summary)
            except Exception as e:
                print(f"[指令写入失败] {code}：{e}")
            alert = (f"🎯模拟盘买入条件全数成立\n"
                     f"{name}({code}) 现价{price:.2f}元\n"
                     f"模拟盘买入区间: {order['buy_low']}-{order['buy_high']}\n\n"
                     f"{detail_lines}\n"
                     f"备注: 取消线{order.get('cancel_below', '未设')} "
                     f"止损{order.get('stop_loss', info.get('stop'))} "
                     f"目标{order.get('take_profit_1', info.get('target_low'))}-"
                     f"{order.get('take_profit_2', info.get('target_high'))}")
            alerts.append((code, alert))
            print(f"\n{'='*50}\n{alert}\n{'='*50}")
            continue

        # ============ 路径 B：无模拟盘条件单 → 原技术扫描逻辑 ============
        # 2026-11-25 P0 修复：条件单已取消/已成交的标的必须完全排除，
        # 不得退回路径 B 的「技术扫描 + 缩量」再推一遍买入提醒。
        if code in closed_orders:
            print(f"[条件单已关闭跳过] {name}({code}) 现价{price}｜"
                  f"状态={closed_orders[code].get('status')}，无有效买入条件单")
            continue

        buy_low = info['buy_low']
        buy_high = info['buy_high']

        if not (buy_low <= price <= buy_high):
            continue

        # 2026-11-09：路径B 同样需要趋势门槛（路径A 由条件单自带 gates 裁决）
        # 下跌通道中「回踩+缩量」是最常见形态，无趋势过滤会持续误报接飞刀信号
        trend_ok, trend_desc = check_trend_gate(code, price, name)
        if trend_ok is False:
            print(f"[趋势不通过] {name}({code}) 现价{price}｜{trend_desc}")
            continue

        stop = info['stop']
        target_low = info['target_low']
        target_high = info['target_high']
        note = info.get('note', '')

        today_v = today_vol.get(code, 0)
        avg_v = avg_vol.get(code, 0)

        if today_v == 0:
            print(f"[数据缺失] {name} 价格到位但无法获取今日成交量，暂不提醒")
            continue

        contracted = is_volume_contracted(code, today_v, avg_v,
                                          pct=quotes.get(code, {}).get('pct'))
        vol_str = f"{today_v/10000:.1f}万" if today_v > 0 else "未知"
        avg_str = f"{avg_v/10000:.1f}万" if avg_v > 0 else "未知"

        if not contracted:
            print(f"[条件未满足] {name} 价格到位但未缩量 成交量: {vol_str} (5日均量{avg_str}) - 未缩量")
            continue

        alert = (f"🎯买入提醒(缩量确认)\n"
                 f"{name}({code}) 现价{price:.2f}元\n"
                 f"已进入买入区间: {buy_low}-{buy_high}\n\n"
                 f"成交量: {vol_str} (5日均量{avg_str})\n"
                 f"备注: 止损{stop} 目标{target_low}-{target_high} {note}")
        alerts.append((code, alert))
        print(f"\n{'='*50}\n{alert}\n{'='*50}")

    return alerts

def main():
    print("="*60)
    print("📋 候选股买入信号监控脚本启动")
    print("="*60)
    print(f"监控标的: {len(WATCHLIST)} 只")
    for code, info in WATCHLIST.items():
        print(f"  {code} {info['name']} 买入区间:{info['buy_low']}-{info['buy_high']}")
    print("="*60)
    print("规则: 价格进入买入区间 + 缩量确认才推送")
    print()
    
    last_alert_time = {}
    
    while True:
        try:
            now = datetime.now()
            
            # 非交易时间跳过
            if not is_trading_hours():
                time.sleep(60)
                continue
            
            alerts = check_watchlist()

            # 路径 C：回补观察（清仓≠抛弃，老大 2026-11-27 拍板）
            try:
                alerts += check_rebuy_watch()
            except Exception as _rb_err:
                print(f"[回补观察] 本轮异常: {_rb_err}")

            for code, alert in alerts:
                if code in last_alert_time:
                    if (now - last_alert_time[code]).seconds < ALERT_DEDUP_SEC:
                        continue
                
                print(f"\n{'='*50}")
                print(alert)
                print(f"{'='*50}")
                send_alert(alert)
                last_alert_time[code] = now
            
            # 没有触发时：完全静默，不打印任何内容
            
        except Exception as e:
            print(f"错误: {e}")
        
        time.sleep(30)


# ============================================================
# 回补观察池（2026-11-27 新增，老大拍板：清仓≠抛弃）
# 止损/取消清仓的标的由执行器自动写入 rebuy_pool.json；
# 监控新增路径 C：冷却期满 + 结构重建 + 不追高 + 缩量 → 推送「回补提醒」。
# ============================================================
REBUY_POOL_FILE = "/vol2/YDL/.openclaw/workspace/a_stock_plan/simulated/rebuy_pool.json"
_REBUY_TTL = 900


def load_rebuy_watch():
    """读取回补观察池，返回 {code: entry}（仅 status=watching）。"""
    try:
        with open(REBUY_POOL_FILE, 'r', encoding='utf-8') as f:
            pool = json.load(f)
    except Exception:
        return {}
    out = {}
    for e in pool.get('entries', []):
        if e.get('status') == 'watching':
            out[e['code']] = e
    return out


def mark_rebuy_entry(code, status, note=''):
    """把回补条目标记为 rebought / expired（成交或放弃后退出观察池）。"""
    try:
        import pathlib
        p = pathlib.Path(REBUY_POOL_FILE)
        pool = json.loads(p.read_text(encoding='utf-8'))
        for e in pool.get('entries', []):
            if e.get('code') == code:
                e['status'] = status
                e['note'] = note
        p.write_text(json.dumps(pool, ensure_ascii=False, indent=2), encoding='utf-8')
    except Exception:
        pass


def check_rebuy_watch():
    """路径 C：回补观察闸门判定（自取行情，自包含）。返回 [(code, alert), ...]，只推送不写指令。

    回补属于重新建仓，必须走「候选评估→条件单」正式链路：提醒触发后由复盘批次
    把该标的写回候选池/条件单，执行器才成交。这里只负责判定并推送。
    数据不可用 / 冷却期未满是「等待」而非「不成立」，绝不因取数故障误拒（与闸门口径一致）。
    """
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import strategy_gates as _gates
    watch = load_rebuy_watch()
    if not watch:
        return []
    quotes = get_realtime(list(watch.keys()))
    alerts = []
    for code, entry in watch.items():
        q = quotes.get(code) or {}
        price = q.get('price')
        if not price or price <= 0:
            # 无行情 → 跳过（等待，非误拒）
            print(f"[回补观察中] {code} 无有效行情，本轮不判")
            continue
        try:
            ratio, _ = get_same_time_volume_ratio(code)
        except Exception:
            ratio = None
        try:
            m = _gates.trend_metrics(code)
        except Exception:
            m = {'valid': False}
        ok, stage, why = _gates.check_rebuy_gate(code, price, entry, m=m,
                                                  same_time_ratio=ratio)
        name = entry.get('name', code)
        if ok:
            alert = (f"🔄回补观察成立（清仓后可接回）\n"
                     f"{name}({code}) 现价{price:.2f}元\n"
                     f"原{entry.get('original_shares')}股止损@{entry.get('closed_price')}"
                     f"（{entry.get('close_reason')}），回补量 {entry.get('rebuy_shares')} 股\n"
                     f"{why}\n建议：写回候选池/条件单后按正式链路买入")
            alerts.append((code, alert))
            print(f"\n{'='*50}\n{alert}\n{'='*50}")
        else:
            print(f"[回补观察中] {name}({code}) 现价{price}｜stage={stage}｜{why}")
    return alerts

if __name__ == "__main__":
    lock_fd = acquire_lock()
    
    try:
        main()
    except KeyboardInterrupt:
        print("\n停止监控")
    finally:
        release_lock(lock_fd)
        if os.path.exists(PID_FILE):
            os.unlink(PID_FILE)