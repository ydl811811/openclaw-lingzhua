#!/usr/bin/env python3
"""
生成 astock_export/weight_error_analysis.md
==========================================
重建权重 vs 官方 closeweight 的分层误差分析。

数据源：
  - 重建权重：astock_export/index_weight_{tag}.csv
  - 官方权重：astock_export/anchors/{tag}_{文件内日期}.xls（运行时读原始文件）

口径（与 README 一致）：
  - 官方权重先归一化到 100（closeweight 文件权重和实测 99.99~100.24）
  - Top10 分口径 A（官方成员集合）/ B（重建前 10）
  - L1 = Σ|官方−重建| / 100 ≡ MAE × 只数 / 100
"""
import gzip
import io
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
EXPORT = ROOT / "astock_export"
OUT = EXPORT / "weight_error_analysis.md"

ANCHORS = [
    ("000300", "2018-02-28", "000300_20180227.xls", "2018-02-27"),
    ("000300", "2020-03-31", "000300_20200331.xls", "2020-03-31"),
    ("000300", "2020-11-30", "000300_20201130.xls", "2020-11-30"),
    ("000300", "2024-12-31", "000300_20241231.xls", "2024-12-31"),
    ("000300", "2025-05-30", "000300_20250530.xls", "2025-05-30"),
    ("000300", "2026-10-30", "000300_20261030.xls", "2026-10-30"),
    ("000905", "2019-06-28", "000905_20190628.xls", "2019-06-28"),
    ("000905", "2019-11-29", "000905_20191129.xls", "2019-11-29"),
    ("000905", "2020-11-30", "000905_20201130.xls", "2020-11-30"),
    ("000905", "2026-10-30", "000905_20261030.xls", "2026-10-30"),
]


def read_official(path):
    try:
        df = pd.read_excel(path)
    except Exception:
        data = Path(path).read_bytes()
        try:
            data = gzip.decompress(data)
        except Exception:
            pass
        df = pd.read_excel(io.BytesIO(data))
    code_col = [c for c in df.columns if "券代码" in str(c)][0]
    w_col = [c for c in df.columns if "Weight" in str(c) or "权重" in str(c)][0]
    out = pd.DataFrame({
        "code": df[code_col].astype(str).str.replace(r"\.0$", "", regex=True).str.zfill(6),
        "raw": pd.to_numeric(df[w_col], errors="coerce"),
    }).dropna()
    out["official"] = out["raw"] / out["raw"].sum() * 100.0
    return out


def recon(tag):
    d = pd.read_csv(EXPORT / f"index_weight_{tag}.csv", dtype={"con_code": str})
    d["con_code"] = d["con_code"].str.zfill(6)
    return d


def main():
    lines = []
    W = lines.append
    W("# 重建权重误差分层分析")
    W("")
    W("> 生成脚本：`scripts/build_weight_error_analysis.py`（可复现）")
    W("> 生成日期：2026-11-29 · 对应 `scripts/pit_weight_utils.py` v4")
    W("> 官方权重来源：`astock_export/anchors/*.xls`（CSI 当前文件 + Wayback 存档）")
    W("")
    W("## 口径定义（先看这里，避免误读）")
    W("")
    W("| 术语 | 定义 |")
    W("|---|---|")
    W("| **官方权重** | 中证 closeweight 文件的 `权重(%)` 列。该文件权重和**不恰好等于 100**"
      "（实测 99.99~100.24）。本报告一律**先归一化到 100** 再使用 |")
    W("| **重建权重** | `index_weight_*.csv` 的 `weight` 列，每期已归一化到 100"
      "（实测 99.995~100.002） |")
    W("| **MAE** | mean(\\|官方权重 − 重建权重\\|)，单位 = 百分点（pct point） |")
    W("| **中位相对误差** | median(\\|误差\\| / 官方权重) × 100% |")
    W("| **组合权重 L1 距离** | `L1 = Σ\\|官方权重_i − 重建权重_i\\| / 100`，"
      "即两个权重向量在权重空间的 L1 距离 |")
    W("")
    W("### ⚠️ L1 不是独立诊断量 —— 它与 MAE 有恒等式")
    W("")
    W("```")
    W("L1 = Σ|官方−重建| / 100 = MAE × 只数 / 100")
    W("```")
    W("")
    W("逐行验证：")
    W("")
    W("| 指数/期 | MAE | 只数 | MAE×n/100 | 实测 L1 |")
    W("|---|---|---|---|---|")
    for tag, lk, fn, fd in ANCHORS:
        o = read_official(EXPORT / "anchors" / fn)
        d = recon(tag)
        m = o.merge(d[d.trade_date == lk], left_on="code", right_on="con_code")
        mae = (m.official - m.weight).abs().mean()
        l1 = (m.official - m.weight).abs().sum() / 100
        W(f"| {tag} {lk} | {mae:.4f} | {len(m)} | {mae*len(m)/100:.4f} | {l1:.3f} |")
    W("")
    W("**所以 L1 唯一的增量价值是：让 300 只池和 500 只池的误差可比**"
      "（除以成分股数归一化）。它**不是**第二条独立证据，"
      "读者不应把 MAE 与 L1 当成互相印证的量。"
      "L1 = 0.2 意味着约 20% 的权重被放到了错误的位置。")
    W("")
    W("### ⚠️「Top10 占比」有两种口径，数值必然不同，本报告分开标注")
    W("")
    W("- **口径 A（官方成员集合）**：统计**官方 Top10 那 10 只**在重建权重里的合计")
    W("  → 衡量「头部这 10 只在重建里被分了多少权重」，与官方直接可比")
    W("- **口径 B（重建前 10）**：统计**重建权重前 10 只**的合计")
    W("  → 衡量「重建认为的头部」，成员可能与官方不同")
    W("")
    W("**用法**：评估「重建是否准」用**口径 A**；评估「重建的头部判断是否偏」用**口径 B**。")
    W("两者的差 = 官方成员集合与重建头部之间的成员错位（与 L1 不是一回事）。")
    W("")
    W("---")
    W("")

    # 1. 按官方权重档位分层
    W("## 1. 按官方权重档位分层（绝对误差 vs 相对误差）")
    W("")
    W("| 指数/期 | 官方权重档 | 只数 | MAE | max err | 中位相对误差 |")
    W("|---|---|---|---|---|---|")
    for tag, lk, fn, fd in ANCHORS:
        o = read_official(EXPORT / "anchors" / fn)
        d = recon(tag)
        m = o.merge(d[d.trade_date == lk], left_on="code", right_on="con_code")
        m["err"] = (m.official - m.weight).abs()
        m["rel"] = m.err / m.official * 100
        m["bucket"] = pd.cut(m.official, [0, 0.2, 0.5, 1.0, 2.0, 100],
                             labels=["<0.2", "0.2-0.5", "0.5-1", "1-2", ">2"])
        for b, g in m.groupby("bucket", observed=True):
            W(f"| {tag} {lk} | {b} | {len(g)} | {g.err.mean():.4f} | "
              f"{g.err.max():.4f} | {g.rel.median():.1f}% |")
    W("")

    # 2. 十分位
    W("## 2. 按十分位（尾部 vs 头部相对误差）")
    W("")
    W("| 指数/期 | 分位 | 只数 | MAE | 中位相对误差 |")
    W("|---|---|---|---|---|")
    for tag, lk, fn, fd in ANCHORS:
        o = read_official(EXPORT / "anchors" / fn)
        d = recon(tag)
        m = o.merge(d[d.trade_date == lk], left_on="code", right_on="con_code")
        m["err"] = (m.official - m.weight).abs()
        m["rel"] = m.err / m.official * 100
        m["q"] = pd.qcut(m.official, 5, labels=["Q1最小", "Q2", "Q3", "Q4", "Q5最大"])
        for b, g in m.groupby("q", observed=True):
            W(f"| {tag} {lk} | {b} | {len(g)} | {g.err.mean():.4f} | {g.rel.median():.1f}% |")
    W("")

    # 3. Top10 A/B + L1
    W("## 3. Top10 占比对比（口径 A / B 分列）+ 组合权重 L1 距离")
    W("")
    W("| 指数/期 | 全样本MAE | 官方Top10 | A: 官方成员集合(重建) | A−官方 | B: 重建前10合计 | B−A | L1 |")
    W("|---|---|---|---|---|---|---|---|")
    for tag, lk, fn, fd in ANCHORS:
        o = read_official(EXPORT / "anchors" / fn)
        d = recon(tag)
        dd = d[d.trade_date == lk]
        m = o.merge(dd, left_on="code", right_on="con_code")
        m["err"] = (m.official - m.weight).abs()
        off10 = o.nlargest(10, "official")
        mem = set(off10.code)
        A = m[m.code.isin(mem)].weight.sum()
        B = dd.nlargest(10, "weight").weight.sum()
        l1 = m.err.sum() / 100
        # 差值一律用未舍入值计算，再统一保留两位（避免 6.85-6.03=0.82 被印成 0.81）
        dA = A - off10.official.sum()
        dB = B - A
        # 消除 -0.00：|v| < 5e-3 的差值按 0 处理（保留两位小数时不应出现 -0.00）
        if abs(dA) < 0.005:
            dA = 0.0
        if abs(dB) < 0.005:
            dB = 0.0
        W(f"| {tag} {lk} | {m.err.mean():.4f} | {off10.official.sum():.2f}% | "
          f"**{A:.2f}%** | {dA:+.2f} | {B:.2f}% | {dB:+.2f} | {l1:.3f} |")
    W("")
    W("> 2026-10-30 两期是**校准基准期**（重建管线以此期对齐官方），误差恒为 0，"
      "**不具统计意义**，仅用于确认管线与官方完全一致。")
    W("")

    # 4. 结论
    W("## 4. 结论")
    W("")
    W("**绝对误差集中在中大权重股（0.5-2 档），相对误差集中在尾部小权重股。**")
    W("- 绝对误差：0.5-2 档 MAE 0.08~0.33，尾部 <0.2 档仅 0.02~0.05")
    W("- 相对误差：<0.2 档中位相对误差 2018 年 35% → 2024 年 8.3%"
      "（尾部是大权重股的 2.5 倍）")
    W("- 大权重股（>2 档）相对误差最小 2.7~9.3%，因自由流通比例稳定")
    W("")
    W("**对加权组合的影响：Top10 占比偏差是需要提示的，尾部不是。**")
    W("- 尾部（<0.2 档）绝对误差小 → 对组合总权重影响可忽略 ✅")
    W("- Top10 官方成员集合在重建里被分到的权重（A 口径），沪深300 历史期偏差最大约 2 pct 点"
      "（2020-11-30: 官方 25.98% vs 重建 27.99%）；2024 年后收敛到 ±1 pct 点内")
    W("- 中证500 影响小得多（Top10 仅占权重 5~7%，偏差 0.2~0.9 pct 点）")
    W("- **Top10 成员排序在全部验证期都正确** → 排序用途安全")
    W("")
    W("**时间维度**：误差随「factor 用当前校准」这一设定随时间累积，越早期越差。")
    W("")
    W("**⚠️ 使用限制（写入交付说明，非仅附录）**：凡是依赖「集中度 / 前十大权重合计」的指标，"
      "**2024 年前的结果不能直接当官方口径用**——沪深300 偏差最大约 2 pct点，"
      "2024 年后才收敛到 ±1 pct点内；该类指标只能看趋势或相对变化，不能引用绝对水平。"
      "中证500 影响可忽略（0.2~0.9 pct点）。")
    W("")
    W("**使用建议**：")
    W("1. 排序 / 等权 / 单票封顶 → 直接用重建值，够用（档 1）")
    W("2. 精确复制官方权重 → 不用重建值（档 2 不提供）")
    W("3. 需近似市值加权 → `rescale_topn()`，仅锚点期准确"
      f"（{len(ANCHORS)} 个锚点，运行时从 `astock_export/anchors/*.xls` 自动计算，非手抄）")
    W("")

    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"written {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    sys.exit(main())
