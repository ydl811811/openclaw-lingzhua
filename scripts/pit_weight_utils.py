#!/usr/bin/env python3
"""
组合层权重工具：等权 / 单票封顶 / TopN 缩放到官方占比
======================================================
用途
----
重建权重（`index_weight_*.csv`）在**大权重股上的整体占比**存在历史期偏差
（沪深300 最高 ~2 pct 点，见 `astock_export/weight_error_analysis.md`）。
若组合层要做"按指数权重配比"，直接用重建值会把这段偏差带进因子暴露。

三种口径（**严格分层，不可跨档引用**）
------------------------------------
  档 1  排序 / 等权 / 单票封顶
        -> `equal_or_cap()`。完全绕开重建权重的绝对误差。
        -> **M1 组合层默认口径**。

  档 2  精确复制官方权重
        -> **不要用重建值**。本模块不提供此功能。

  档 3  近似市值加权（形状近似，非精确复制）
        -> `rescale_topn()`。只校正 TopN 的**合计占比**，
           TopN 内部的相对分布、TopN 之外的尾部**未校正**。
        -> 只在**锚点期**可信；非锚点期会告警并原样透传。

🔴 v4 重要修订：锚点表的两个根本修正
------------------------------------
**修正 1：锚点文件按【文件内权重日期】命名，查找键用【重建 CSV 的 trade_date】**
两者不再混用。中证 closeweight 文件的日期格有三种形态：
Excel 日期（Timestamp）、序列号（int）、文本（`YYYYMMDD`）——统一归一化。
例：`000300_20180227.xls` 文件内日期是 **2018-02-27**，而它在重建 CSV 里
对应的期次是 **2018-02-28**（月末）。`ANCHOR_PROVENANCE` 的键是**查找键**（CSV 期次），
`ANCHOR_FILE_DATE` 记录**文件内日期**。

**修正 2：锚点表完全运行时计算，手抄常量降级为"文件缺失时的显式告警兜底"**
v3 的 `except Exception: entry = None` 会让文件读失败时**无声降级**到手抄常量，
恰好复活了 v3 想消灭的失败模式。v4：降级时**立即发 RuntimeWarning**，
`strict=True` 时直接抛 ValueError。`meta["anchor_source"]` 明确标记 `file`/`fallback`/`mixed`。

**修正 3：`official_topn_ratio` 的 `* topn / 10` 二次缩放 bug 已修**
v3 里 `entry["ratio"]` 已是该 topn 下的占比，再乘 `topn/10` 是错的。

用法
----
    from scripts.pit_weight_utils import equal_or_cap, rescale_topn

    df = pd.read_csv('astock_export/index_weight_000300.csv', dtype={'con_code': str})

    # 档 1：等权
    eq = equal_or_cap(df)
    # 档 1：单票封顶 3%（从重建权重出发封顶）
    eq = equal_or_cap(df, cap=3.0, base="recon")

    # 档 3：返回 (df, scaled_flag, meta)；scaled=False 表示该期无锚点、未缩放
    fixed, scaled, meta = rescale_topn(df, topn=10)
    fixed, scaled, meta = rescale_topn(df, topn=10, strict=True)  # 生产用
"""
import gzip
import io
import os
import warnings
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# 锚点：官方 closeweight 源文件（CSI 当前文件 + Web Archive 存档）
# ---------------------------------------------------------------------------
_EXPORT_DIR = Path(os.environ.get(
    "ASTOCK_EXPORT_DIR",
    Path(__file__).resolve().parent.parent / "astock_export"))
ANCHOR_DIR = _EXPORT_DIR / "anchors"

ANCHOR_TABLE_VERSION = "2026-11-29 v4 (computed from source files, file-date keyed)"

# 锚点溯源。**键 = 重建 CSV 里的 trade_date（查找键）**
#   ("000300", "2018-02-28") -> 找到文件 000300_20180227.xls（文件内日期 2018-02-27）
ANCHOR_PROVENANCE = {
    ("000300", "2018-02-28"): ("wayback", "20180304090913"),
    ("000300", "2020-03-31"): ("wayback", "20200420014905"),
    ("000300", "2020-11-30"): ("wayback", "20201230095508"),
    ("000300", "2024-12-31"): ("wayback", "20250109075310"),
    ("000300", "2025-05-30"): ("wayback", "20250622134710"),
    ("000300", "2026-10-30"): ("CSI-current", "000300closeweight.xls"),
    ("000905", "2019-06-28"): ("wayback", "20190728021747"),
    ("000905", "2019-11-29"): ("wayback", "20191222010141"),
    ("000905", "2020-11-30"): ("wayback", "20201230095751"),
    ("000905", "2026-10-30"): ("CSI-current", "000905closeweight.xls"),
}

# 锚点文件内日期（用于核对文件与查找键的对应关系）
ANCHOR_FILE_DATE = {
    ("000300", "2018-02-28"): "2018-02-27",
    ("000300", "2020-03-31"): "2020-03-31",
    ("000300", "2020-11-30"): "2020-11-30",
    ("000300", "2024-12-31"): "2024-12-31",
    ("000300", "2025-05-30"): "2025-05-30",
    ("000300", "2026-10-30"): "2026-10-30",
    ("000905", "2019-06-28"): "2019-06-28",
    ("000905", "2019-11-29"): "2019-11-29",
    ("000905", "2020-11-30"): "2020-11-30",
    ("000905", "2026-10-30"): "2026-10-30",
}

# 手抄兜底值（**仅当锚点源文件缺失/损坏时使用**，此时会发 RuntimeWarning）
OFFICIAL_TOP10_FALLBACK = {
    ("000300", "2018-02-28"): 24.69,
    ("000300", "2020-03-31"): 25.97,
    ("000300", "2020-11-30"): 25.98,
    ("000300", "2024-12-31"): 22.33,
    ("000300", "2025-05-30"): 23.22,
    ("000300", "2026-10-30"): 22.67,
    ("000905", "2019-06-28"): 5.29,
    ("000905", "2019-11-29"): 6.86,
    ("000905", "2020-11-30"): 6.59,
    ("000905", "2026-10-30"): 7.26,
}

OFFICIAL_RAW_SUM_FALLBACK = {
    ("000300", "2018-02-28"): 100.10,
    ("000300", "2020-03-31"): 100.23,
    ("000300", "2020-11-30"): 100.16,
    ("000300", "2024-12-31"): 100.005,
    ("000300", "2025-05-30"): 100.002,
    ("000300", "2026-10-30"): 99.99,
    ("000905", "2019-06-28"): 100.24,
    ("000905", "2019-11-29"): 100.23,
    ("000905", "2020-11-30"): 100.10,
    ("000905", "2026-10-30"): 99.995,
}

OFFICIAL_TOP10_MEMBERS_FALLBACK = {
    ("000300", "2018-02-28"): ["601318", "600519", "600036", "000651", "000333",
                               "601166", "600887", "600016", "601328", "601288"],
    ("000300", "2020-03-31"): ["601318", "600519", "600036", "600276", "000651",
                               "000333", "601166", "000858", "600030", "600887"],
    ("000300", "2020-11-30"): ["601318", "600519", "000858", "600036", "000333",
                               "600276", "000651", "601166", "600030", "600887"],
    ("000300", "2024-12-31"): ["600519", "300750", "601318", "600036", "000333",
                               "600900", "300059", "600030", "601166", "000858"],
    ("000300", "2025-05-30"): ["600519", "300750", "601318", "600036", "000333",
                               "600900", "601166", "002594", "601899", "300059"],
    ("000300", "2026-10-30"): ["600519", "300308", "300750", "601318", "600036",
                               "601899", "000333", "600900", "603259", "601166"],
    ("000905", "2019-06-28"): ["002405", "600872", "000860", "002157", "002049",
                               "600201", "300253", "600739", "000066", "002195"],
    ("000905", "2019-11-29"): ["600745", "002463", "600183", "000066", "000860",
                               "600872", "002405", "600201", "603501", "600536"],
    ("000905", "2020-11-30"): ["300274", "600426", "600079", "002185", "600739",
                               "002821", "600143", "300012", "300207", "300285"],
    ("000905", "2026-10-30"): ["300604", "688498", "688120", "688347", "600988",
                               "688361", "688002", "300857", "002281", "002436"],
}

_CACHE = {}


def _read_official(path):
    """读官方 closeweight 文件（可能为 gzip 压缩的 .xls）"""
    try:
        return pd.read_excel(path)
    except Exception:
        data = Path(path).read_bytes()
        try:
            data = gzip.decompress(data)
        except Exception:
            pass
        return pd.read_excel(io.BytesIO(data))


def _parse_official(path):
    """解析官方权重文件 -> (code, official_weight) DataFrame，权重已归一化到 100"""
    df = _read_official(path)
    code_col = [c for c in df.columns if "券代码" in str(c)][0]
    w_col = [c for c in df.columns if "Weight" in str(c) or "权重" in str(c)][0]
    out = pd.DataFrame({
        "code": df[code_col].astype(str).str.replace(r"\.0$", "", regex=True).str.zfill(6),
        "raw": pd.to_numeric(df[w_col], errors="coerce"),
    }).dropna()
    total = out["raw"].sum()
    out["official"] = out["raw"] / total * 100.0
    return out


def _anchor_path(tag, lookup_date):
    """查找键 -> 锚点文件路径（文件名用【文件内日期】）"""
    fd = ANCHOR_FILE_DATE.get((tag, lookup_date))
    if fd is None:
        return None
    return ANCHOR_DIR / f"{tag}_{fd.replace('-', '')}.xls"


def load_anchor_table(topn=10, use_fallback=True, strict=False):
    """
    运行时从锚点源文件计算锚点表。

    返回
    ----
    dict: (index_tag, lookup_date) -> {
        "ratio": 官方 TopN 占比(%),
        "members": 官方 TopN 成员列表,
        "raw_sum": 官方文件原始权重和(%),
        "source": "file" | "fallback",
        "path": 源文件路径,
        "file_date": 文件内权重日期,
    }
    """
    key = ("anchor", topn)
    if key in _CACHE:
        return _CACHE[key]

    table = {}
    degraded = []
    for (tag, lookup_date), prov in ANCHOR_PROVENANCE.items():
        path = _anchor_path(tag, lookup_date)
        entry = None
        if path is not None and path.exists():
            try:
                o = _parse_official(path)
                top = o.nlargest(topn, "official")
                entry = {
                    "ratio": round(float(top["official"].sum()), 4),
                    "members": top["code"].tolist(),
                    "raw_sum": round(float(o["raw"].sum()), 4),
                    "source": "file",
                    "path": str(path),
                    "file_date": ANCHOR_FILE_DATE.get((tag, lookup_date)),
                }
            except Exception as exc:
                entry = None
                reason = f"{type(exc).__name__}: {exc}"
        else:
            reason = f"文件不存在: {path}"

        if entry is None and use_fallback:
            entry = {
                "ratio": OFFICIAL_TOP10_FALLBACK.get((tag, lookup_date)),
                "members": OFFICIAL_TOP10_MEMBERS_FALLBACK.get((tag, lookup_date)),
                "raw_sum": OFFICIAL_RAW_SUM_FALLBACK.get((tag, lookup_date)),
                "source": "fallback",
                "path": None,
                "file_date": ANCHOR_FILE_DATE.get((tag, lookup_date)),
            }
            degraded.append((tag, lookup_date, reason))

        if entry and entry.get("ratio") is not None:
            table[(tag, lookup_date)] = entry

    if degraded:
        msg = (f"锚点降级为手抄兜底常量（{len(degraded)} 个）："
               + "; ".join(f"{t}/{d} ({r})" for t, d, r in degraded[:5])
               + f"。请补齐 astock_export/anchors/ 下的官方源文件。")
        if strict:
            raise ValueError(msg)
        warnings.warn(msg, RuntimeWarning, stacklevel=2)

    _CACHE[key] = table
    return table


def official_topn_ratio(index_tag, trade_date, topn=10, default=None):
    """
    查官方 TopN 占比（%）；查不到返回 default（None）。

    ⚠️ v3 的 `* topn / 10` 二次缩放 bug 已修：entry["ratio"] 已是该 topn 下的占比。
    """
    e = load_anchor_table(topn).get((str(index_tag), str(trade_date)))
    if e is None:
        return default
    return e["ratio"]


def anchor_provenance(index_tag, trade_date):
    """返回锚点溯源信息 (来源类型, 标识)；无锚点返回 None"""
    return ANCHOR_PROVENANCE.get((str(index_tag), str(trade_date)))


def official_topn_members(index_tag, trade_date, topn=10):
    """返回官方 TopN 成员列表；无锚点返回 None"""
    e = load_anchor_table(topn).get((str(index_tag), str(trade_date)))
    return e.get("members") if e else None


def rescale_topn(df, topn=10, official_ratio=None, index_tag=None,
                 trade_date=None, strict=False, warn=True, official_members=None):
    """
    档 3：把每期 TopN 的合计权重缩放到官方 TopN 占比，其余按比例缩小。

    ⚠️ **这是形状近似，不是精确复制官方权重。**
       只校正 TopN 合计占比；TopN 内部相对分布与尾部权重未校正。
       不可用于档 2（精确复制官方权重）。

    参数
    ----
    df : DataFrame, 含 trade_date / index_code / con_code / weight
    topn : int, 取权重最大的前 N 只
    official_ratio : float, 目标 TopN 合计权重（%）。None 时自动查锚点表
    index_tag / trade_date : 自动查锚点表所需（不传则从 df 取）
    strict : bool, True 时无锚点期直接抛 ValueError（推荐用于生产）
    warn : bool, 无锚点期是否发 RuntimeWarning
    official_members : dict, 可选。key=(index_tag, trade_date) -> 官方 TopN 成分集合。
        **默认 None 时自动使用锚点表计算出的官方 TopN 成员**。
        传 `{}` 可强制关闭、按重建权重前 N 缩放。

    返回
    ----
    (result_df, scaled_flag, meta)
        scaled_flag : True → 全部期次都做了缩放
        meta["unscaled"] : 未缩放的 (tag, date) 列表
        meta["anchor_source"] : "file" | "fallback" | "mixed"
    """
    table = load_anchor_table(topn, strict=strict)
    if official_members is None:
        official_members = {k: v["members"] for k, v in table.items()
                            if v.get("members")}

    out = []
    scaled_all = True
    missing = []
    used_fallback = False

    for td, g in df.groupby("trade_date", sort=True):
        g = g.copy()
        tag = str(g["index_code"].iloc[0]).split(".")[0]
        tag = index_tag or tag
        entry = table.get((tag, td))
        tgt = official_ratio
        if tgt is None and entry:
            tgt = entry["ratio"]
            if entry.get("source") == "fallback":
                used_fallback = True
        if tgt is None:
            scaled_all = False
            missing.append((tag, td))
            if strict:
                raise ValueError(
                    f"无官方锚点: index={tag} trade_date={td} "
                    f"(锚点表版本 {ANCHOR_TABLE_VERSION}, 覆盖 {len(table)} 期)")
            out.append(g)
            continue

        g = g.sort_values("weight", ascending=False).copy()
        members = set((official_members or {}).get((tag, td)) or [])
        if members:
            is_head = g["con_code"].isin(members)
            head = g[is_head].copy()
            tail = g[~is_head].copy()
        else:
            head = g.head(topn).copy()
            tail = g.tail(-topn).copy()
        cur = head["weight"].sum()
        if cur <= 0 or len(tail) == 0:
            scaled_all = False
            missing.append((tag, td))
            out.append(g)
            continue
        k = tgt / cur
        head["weight"] = head["weight"] * k
        tail["weight"] = tail["weight"] * (100.0 - tgt) / tail["weight"].sum()
        out.append(pd.concat([head, tail]))

    res = pd.concat(out, ignore_index=True)
    res = res.sort_values(["trade_date", "con_code"]).reset_index(drop=True)

    if missing and warn:
        preview = ", ".join(f"{t}/{d}" for t, d in missing[:5])
        more = f" 等 {len(missing)} 期" if len(missing) > 5 else ""
        warnings.warn(
            f"rescale_topn: {len(missing)} 期无官方锚点，**未缩放**（{preview}{more}）。"
            f"这些期次的 TopN 占比偏差仍在（历史期最大 ~2 pct 点），"
            f"建议改用档 1 (equal_or_cap) 或设 strict=True 直接报错。"
            f"锚点表版本 {ANCHOR_TABLE_VERSION}",
            RuntimeWarning, stacklevel=2)

    srcs = {e.get("source") for e in table.values() if e.get("source")}
    meta = {
        "unscaled": missing,
        "anchor_source": ("fallback" if used_fallback
                          else ("mixed" if "fallback" in srcs else "file")),
        "anchor_count": len(table),
        "anchor_table_version": ANCHOR_TABLE_VERSION,
    }
    return res, scaled_all, meta


def equal_or_cap(df, cap=None, base="equal", tol=1e-9):
    """
    档 1：等权 / 单票封顶（**M1 组合层默认口径**）。

    ⚠️ **重要修正（2026-11-29 v2）**：封顶必须作用在**原始权重**上才有效。
       若从等权出发再封顶，n*cap 必然 < 100（因为等权时每只 100/n > cap），
       封顶后无法回补到 100%，语义自相矛盾。
       → `base="equal"` + cap 是**非法组合**，本函数直接报错。
       → `base="recon"`（默认）从重建权重出发封顶，这才是有意义的用法。

    语义定义（**保证可复现**）：
      1. 起始权重：
         - base="equal" → 每只 100/n
         - base="recon" → df 里的 weight（重建权重），归一化到 100%
      2. 封顶：w_i > cap 的压到 cap
      3. 迭代再分配：超出的余量按**未触顶股票当前权重比例**摊回；
         被触顶的保持 cap 不动
      4. 循环至无可分配余量
      5. **归一化到 100%**
      → 同一 (df, cap, base) 必然得到同一结果（无随机性）

    参数
    ----
    df   : DataFrame, 含 trade_date / index_code / con_code / weight
    cap  : float, 单票权重上限（%）。None = 等权
    base : "equal" | "recon"，起始权重来源
    tol  : float, 收敛容差

    常见误区
    --------
    宽基指数等权下单票才 0.2~0.33%，**cap=3% 根本不触发**。
    只有组合持仓数 < 33 只时 cap 才真正起作用。
    cap 绑多少取决于组合实际持仓数，不是指数成分数。
    """
    if cap is not None and base == "equal":
        raise ValueError(
            "equal_or_cap(cap=..., base='equal') 是非法组合：等权时每只 100/n，"
            "cap < 100/n 必然导致封顶后无法回补到 100%。"
            "请改用 base='recon'（从重建权重出发封顶）。")
    if base not in ("equal", "recon"):
        raise ValueError("base 必须是 'equal' 或 'recon'")

    out = []
    for td, g in df.groupby("trade_date", sort=True):
        g = g.copy()
        n = len(g)
        if n == 0:
            out.append(g)
            continue

        if base == "equal":
            w = np.full(n, 100.0 / n)
        else:
            w = g["weight"].to_numpy(dtype=float)
            if not np.isfinite(w).all() or w.sum() <= 0:
                w = np.full(n, 100.0 / n)
            else:
                w = w * (100.0 / w.sum())

        if cap is not None and cap > 0:
            if n * cap < 100.0 - 1e-9:
                raise ValueError(
                    f"cap={cap} 不可行：{n} 只 × {cap}% = {n*cap:.2f}% < 100%。"
                    f"封顶后无法回补到 100%，请提高 cap 至 >= {100.0/n:.4f}% "
                    f"或减少持仓数。")
            w = np.minimum(w, cap)
            for _ in range(200):
                excess = 100.0 - w.sum()
                if abs(excess) < 1e-9:
                    break
                free = w < cap - tol
                if not free.any():
                    break
                w[free] += excess * w[free] / w[free].sum()
                w = np.minimum(w, cap)

        w = w * (100.0 / w.sum())  # 归一化到 100%
        g["weight"] = w
        out.append(g)

    res = pd.concat(out, ignore_index=True)
    return res.sort_values(["trade_date", "con_code"]).reset_index(drop=True)


if __name__ == "__main__":
    print(f"锚点表版本: {ANCHOR_TABLE_VERSION}")
    print(f"锚点目录: {ANCHOR_DIR}")
    tbl = load_anchor_table(10)
    print(f"锚点数: {len(tbl)}\n")
    print("| 指数/查找键 | 文件内日期 | 官方Top10 | 原始权重和 | 来源 | 文件 |")
    print("|---|---|---|---|---|---|")
    for (tag, dt), e in sorted(tbl.items()):
        p = e.get("path") or "-"
        print(f"| {tag} {dt} | {e.get('file_date')} | {e['ratio']:.2f}% | "
              f"{e['raw_sum']}% | {e['source']} | {os.path.basename(p)} |")

    base = _EXPORT_DIR
    for tag in ("000300", "000905"):
        p = base / f"index_weight_{tag}.csv"
        df = pd.read_csv(p, dtype={"con_code": str})
        df["con_code"] = df["con_code"].str.zfill(6)
        print(f"\n=== {tag} ===")
        s = df.groupby("trade_date")["weight"].sum()
        print(f"原始      : {len(df)} 行, 每期权重和 [{s.min():.3f}, {s.max():.3f}]")
        eq = equal_or_cap(df)
        s2 = eq.groupby("trade_date")["weight"].sum()
        print(f"等权      : {len(eq)} 行, 每期权重和 [{s2.min():.3f}, {s2.max():.3f}]")
        cap = equal_or_cap(df, cap=3.0, base="recon")
        s3 = cap.groupby("trade_date")["weight"].sum()
        mx = cap.groupby("trade_date")["weight"].max()
        print(f"封顶3%    : 每期权重和 [{s3.min():.3f}, {s3.max():.3f}], "
              f"单票最大 [{mx.min():.3f}, {mx.max():.3f}]")
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            rs, scaled, meta = rescale_topn(df, topn=10)
            print(f"Top10缩放 : scaled={scaled}, 锚点来源={meta['anchor_source']}, "
                  f"告警 {len(w)} 条")
        for td in sorted(rs["trade_date"].unique()):
            e = tbl.get((tag, td))
            if not e:
                continue
            mem = e["members"]
            actual = rs[(rs["trade_date"] == td)
                        & (rs["con_code"].isin(mem))]["weight"].sum()
            print(f"   {td}: 官方 Top10 {e['ratio']:.2f}% → 缩放后(官方成员集合) "
                  f"{actual:.2f}%  [{e['source']}]")
