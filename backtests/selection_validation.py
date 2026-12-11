#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selection_validation.py - 多因子选股回测验证（AlphaSift/AlphaEvo 风格）

对一组只用 T 日及以前数据的横截面因子（动量/低波/均线/52周高/量能）做：
  1) 每个调仓日计算因子 z-score 加权得分；
  2) T+1 开盘入场、持有 H 日、T+1+H 开盘出场（防前视）；
  3) 统计：IC（Spearman）、Top-N 方向胜率、平均/中位收益、相对全市场超额、
     止盈（+10%）/止损（-6%）命中率（按日线 high/low 路径，同日双触按止损优先）；
  4) 逐年 walk-forward 表（不拟合权重，观察稳定性）。

用法：
  python backtests/selection_validation.py --start 2024-01-01 --end 2026-12-04 \
      --top 20 --hold 10 --rebalance 5 --max-codes 700
产物：reports/selection_validation_<时间戳>.json/.md
"""
import argparse
import json
import os
import sqlite3
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
DB = os.path.join(ROOT, "stock_cache.db")

STOP = -0.06
TARGET = +0.10
W = {"mom20": 0.25, "mom60": 0.25, "vol20": -0.20, "ma20": 0.15,
     "hi250": 0.10, "vtrend": 0.05}


def _excluded(code):
    return (code.startswith(("sh000", "sz399", "bj", "sh5", "sh56", "sh58",
                             "sz15", "sz16")))


def load_panel(start, end, max_codes):
    con = sqlite3.connect(DB)
    cal = [r[0] for r in con.execute(
        "SELECT date FROM daily_bars WHERE code='sh000001' "
        "AND date BETWEEN ? AND ? ORDER BY date", (start, end))]
    if not cal:
        raise SystemExit("无法从 sh000001 读取交易日历")
    didx = {d: i for i, d in enumerate(cal)}
    n = len(cal)
    codes = [r[0] for r in con.execute(
        "SELECT code, COUNT(*) c, AVG(vol) v FROM daily_bars "
        "WHERE date BETWEEN ? AND ? GROUP BY code HAVING c>=260 "
        "ORDER BY v DESC LIMIT ?", (start, end, max_codes * 2))]
    codes = [c for c in codes if not _excluded(c)][:max_codes]
    if not codes:
        raise SystemExit("股票池为空")
    A = {k: np.full((n, len(codes)), np.nan, dtype=np.float64)
         for k in ("o", "h", "l", "c", "v")}
    pos = {c: j for j, c in enumerate(codes)}
    q = ("SELECT code,date,open,high,low,close,vol FROM daily_bars "
         "WHERE date BETWEEN ? AND ? AND code IN ("
         + ",".join("?" * len(codes)) + ")")
    for row in con.execute(q, [start, end] + codes):
        code, d, o, h, l, c, v = row
        i = didx.get(d)
        if i is None:
            continue
        j = pos[code]
        A["o"][i, j], A["h"][i, j], A["l"][i, j] = o, h, l
        A["c"][i, j], A["v"][i, j] = c, v
    con.close()
    return cal, codes, A


def zscore(x):
    m, s = np.nanmean(x), np.nanstd(x)
    if not np.isfinite(m) or not np.isfinite(s) or s <= 0:
        return np.zeros_like(x)
    z = (x - m) / s
    return np.clip(z, -3.0, 3.0)


def rankdata(a):
    order = np.argsort(np.argsort(a))
    return order.astype(np.float64)


def spearman(x, y):
    ok = np.isfinite(x) & np.isfinite(y)
    if ok.sum() < 30:
        return None
    return float(np.corrcoef(rankdata(x[ok]), rankdata(y[ok]))[0, 1])


def factors_at(A, i):
    c, v, h = A["c"], A["v"], A["h"]
    with np.errstate(invalid="ignore", divide="ignore"):
        f = {}
        f["mom20"] = c[i] / c[i - 20] - 1.0
        f["mom60"] = c[i] / c[i - 60] - 1.0
        rets = np.diff(np.log(c[i - 20:i + 1]), axis=0)
        f["vol20"] = np.nanstd(rets, axis=0)
        f["ma20"] = c[i] / np.nanmean(c[i - 19:i + 1], axis=0) - 1.0
        lo = max(0, i - 249)
        f["hi250"] = c[i] / np.nanmax(h[lo:i + 1], axis=0) - 1.0
        f["vtrend"] = (np.nanmean(v[i - 4:i + 1], axis=0)
                       / np.nanmean(v[i - 24:i + 1], axis=0) - 1.0)
    return {k: np.where(np.isfinite(x), x, np.nan) for k, x in f.items()}


def score_at(A, i):
    f = factors_at(A, i)
    s = np.zeros(A["c"].shape[1])
    for k, w in W.items():
        s = s + w * zscore(f[k])
    s[~np.isfinite(A["c"][i])] = np.nan
    return s


def forward(A, i, hold):
    entry = A["o"][i + 1]
    exit_idx = min(i + 1 + hold, A["o"].shape[0] - 1)
    exit_px = A["o"][exit_idx]
    ret = exit_px / entry - 1.0
    n = A["c"].shape[1]
    stop = np.zeros(n, dtype=bool)
    targ = np.zeros(n, dtype=bool)
    mfe = np.full(n, np.nan)
    mae = np.full(n, np.nan)
    for j in range(n):
        e = entry[j]
        if not (np.isfinite(e) and e > 0):
            continue
        hi_max, lo_min = -np.inf, np.inf
        for d in range(i + 1, i + 1 + hold):
            if d >= A["c"].shape[0]:
                break
            hi, lo = A["h"][d, j], A["l"][d, j]
            if not np.isfinite(hi) or not np.isfinite(lo):
                continue
            if lo <= e * (1 + STOP):
                stop[j] = True
            if hi >= e * (1 + TARGET):
                targ[j] = True
            hi_max, lo_min = max(hi_max, hi), min(lo_min, lo)
        if np.isfinite(hi_max):
            mfe[j] = hi_max / e - 1.0
        if np.isfinite(lo_min):
            mae[j] = lo_min / e - 1.0
    # 同日双触保守处理：只要路径同时出现止损/止盈，按止损计
    both = stop & targ
    targ = targ & ~both
    return ret, stop, targ, mfe, mae


def run(start, end, top, hold, rebalance, max_codes):
    cal, codes, A = load_panel(start, end, max_codes)
    n = len(cal)
    rows = []
    picks = []
    warm = 130
    for i in range(warm, n - hold - 2, rebalance):
        s = score_at(A, i)
        ret, stop, targ, mfe, mae = forward(A, i, hold)
        ok = np.isfinite(s) & np.isfinite(ret)
        if ok.sum() < 50:
            continue
        ic = spearman(s[ok], ret[ok])
        uni = float(np.nanmean(ret[ok]))
        idx = np.where(ok)[0]
        top_n = idx[np.argsort(-s[idx])[:top]]
        sel = [j for j in top_n if np.isfinite(ret[j])]
        if not sel:
            continue
        r = ret[sel]
        wins = int((r > 0).sum())
        row = {
            "date": cal[i], "universe": int(ok.sum()), "ic": ic,
            "uni_ret": uni,
            "top_ret": float(np.nanmean(r)),
            "top_median": float(np.nanmedian(r)),
            "win_rate": wins / len(sel),
            "stop_hit": float(stop[sel].mean()),
            "target_hit": float(targ[sel].mean()),
            "mfe": float(np.nanmean(mfe[sel])),
            "mae": float(np.nanmean(mae[sel])),
        }
        rows.append(row)
        for j in sel[:5]:
            picks.append({"date": cal[i], "code": codes[j],
                          "score": float(s[j]), "ret": float(ret[j]),
                          "stop": bool(stop[j]), "target": bool(targ[j])})
    if not rows:
        raise SystemExit("没有有效调仓日（历史不足？）")
    ic_all = [r["ic"] for r in rows if r["ic"] is not None]
    summary = {
        "start": start, "end": end, "hold": hold, "top": top,
        "rebalance": rebalance, "max_codes": max_codes,
        "window": f"{cal[warm]} ~ {cal[n - hold - 2]}",
        "n_rebalances": len(rows),
        "n_universe": len(codes),
        "ic_mean": float(np.mean(ic_all)) if ic_all else None,
        "ic_std": float(np.std(ic_all)) if ic_all else None,
        "icir": (float(np.mean(ic_all) / np.std(ic_all))
                 if ic_all and np.std(ic_all) > 0 else None),
        "top_ret_mean": float(np.mean([r["top_ret"] for r in rows])),
        "uni_ret_mean": float(np.mean([r["uni_ret"] for r in rows])),
        "top_excess": float(np.mean([r["top_ret"] - r["uni_ret"]
                                     for r in rows])),
        "win_rate": float(np.mean([r["win_rate"] for r in rows])),
        "stop_hit": float(np.mean([r["stop_hit"] for r in rows])),
        "target_hit": float(np.mean([r["target_hit"] for r in rows])),
        "mfe_mean": float(np.mean([r["mfe"] for r in rows])),
        "mae_mean": float(np.mean([r["mae"] for r in rows])),
        "by_year": {},
    }
    for r in rows:
        y = r["date"][:4]
        b = summary["by_year"].setdefault(
            y, {"n": 0, "ic": [], "top": [], "uni": [], "win": [],
                "stop": [], "targ": []})
        b["n"] += 1
        if r["ic"] is not None:
            b["ic"].append(r["ic"])
        b["top"].append(r["top_ret"])
        b["uni"].append(r["uni_ret"])
        b["win"].append(r["win_rate"])
        b["stop"].append(r["stop_hit"])
        b["targ"].append(r["target_hit"])
    for y, b in summary["by_year"].items():
        for k in ("ic", "top", "uni", "win", "stop", "targ"):
            b[k] = float(np.mean(b[k])) if b[k] else None
    return cal, codes, A, rows, picks, summary


def write_report(summary, rows, picks):
    ts = time.strftime("%Y%m%d_%H%M%S")
    out_dir = os.path.join(ROOT, "reports")
    os.makedirs(out_dir, exist_ok=True)
    jp = os.path.join(out_dir, f"selection_validation_{ts}.json")
    mp = os.path.join(out_dir, f"selection_validation_{ts}.md")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "rows": rows, "picks": picks},
                  f, ensure_ascii=False, indent=1)
    L = ["# 选股回测验证报告", "",
         f"- 窗口：{summary['window']}｜调仓 {summary['n_rebalances']} 次｜"
         f"股票池 {summary['n_universe']} 只",
         f"- 口径：T 日打分 → T+1 开盘买入，持有 {summary['hold']} 日 → "
         f"T+1+{summary['hold']} 开盘卖出；止盈 +10% / 止损 -6%（同日双触按止损）",
         f"- Top{summary['top']}：平均收益 {summary['top_ret_mean']*100:+.2f}%｜"
         f"全市场均值 {summary['uni_ret_mean']*100:+.2f}%｜"
         f"超额 {summary['top_excess']*100:+.2f}%",
         f"- 方向胜率 {summary['win_rate']*100:.1f}%｜"
         f"止盈命中 {summary['target_hit']*100:.1f}%｜"
         f"止损命中 {summary['stop_hit']*100:.1f}%",
         f"- IC 均值 {summary['ic_mean']:+.4f}｜ICIR {summary['icir']:+.2f}"
         if summary["ic_mean"] is not None else "- IC 数据不足",
         "", "## 逐年稳定性", "",
         "| 年份 | 调仓 | IC | TopN 收益 | 全市场 | 胜率 | 止盈命中 | 止损命中 |",
         "|---|---|---|---|---|---|---|---|"]
    for y in sorted(summary["by_year"]):
        b = summary["by_year"][y]
        L.append(f"| {y} | {b['n']} | {b['ic']:+.4f} | "
                 f"{b['top']*100:+.2f}% | {b['uni']*100:+.2f}% | "
                 f"{b['win']*100:.1f}% | {b['targ']*100:.1f}% | "
                 f"{b['stop']*100:.1f}% |")
    L += ["", "## 说明",
          "- 因子：动量20/动量60/低波/均线/52周高/量能，固定权重（不做拟合）；",
          "- 用于观察 IC 与 TopN 超额在不同年份是否稳定，作为选股迭代基线；",
          "- 未计交易成本与涨停不可买约束，实盘表现会低于报告；",
          "- 本报告不代表未来收益。"]
    with open(mp, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    return jp, mp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2024-01-01")
    ap.add_argument("--end", default="2026-12-04")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--hold", type=int, default=10)
    ap.add_argument("--rebalance", type=int, default=5)
    ap.add_argument("--max-codes", type=int, default=700)
    a = ap.parse_args()
    t0 = time.time()
    cal, codes, A, rows, picks, summary = run(
        a.start, a.end, a.top, a.hold, a.rebalance, a.max_codes)
    jp, mp = write_report(summary, rows, picks)
    print(json.dumps({k: summary[k] for k in (
        "window", "n_rebalances", "n_universe", "ic_mean", "icir",
        "top_ret_mean", "uni_ret_mean", "top_excess", "win_rate",
        "target_hit", "stop_hit")}, ensure_ascii=False, indent=1))
    print(f"\n报告：{mp}\n      {jp}\n耗时 {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
