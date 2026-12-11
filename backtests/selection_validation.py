#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selection_validation.py - 选股回测验证（多因子 / daily_pick_score 双arm）

口径（v7.5.57）：
  - T 日收盘打分（只用 T 及以前数据）→ T+1 开盘买入 → 持有 H 日 → 开盘卖出；
  - 成本：佣金 0.025% + 滑点 0.1%（买入）；卖出另加印花税 0.05%；
  - 涨停（开盘涨幅 ≥ 板幅-0.5%）不可买；跌停开盘顺延到下一可卖日；
  - 止盈 +10% / 止损 -6%（日线 high/low，同日双触按止损）。

两个 arm：
  mf  ：多因子（动量20/60、低波、均线、52周高、量能），固定权重
  dps ：stock_gui.daily_pick_score（21 因子同构，含 MA 闸门），可限制股票数

用法：
  python backtests/selection_validation.py --arm mf --max-codes 700
  python backtests/selection_validation.py --arm dps --dps-codes 80
产物：reports/selection_validation_<arm>_<时间戳>.json/.md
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
BUY_FEE = 0.00025 + 0.001
SELL_FEE = 0.00025 + 0.0005 + 0.001
W = {"mom20": 0.25, "mom60": 0.25, "vol20": -0.20, "ma20": 0.15,
     "hi250": 0.10, "vtrend": 0.05}


def _excluded(code):
    return code.startswith(("sh000", "sz399", "bj", "sh5", "sh56", "sh58",
                            "sz15", "sz16"))


def _limit(code):
    return 0.20 if code.startswith(("sh688", "sz300")) else 0.10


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
        if i is None or code not in pos:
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
    return np.clip((x - m) / s, -3.0, 3.0)


def rankdata(a):
    return np.argsort(np.argsort(a)).astype(np.float64)


def spearman(x, y):
    ok = np.isfinite(x) & np.isfinite(y)
    if ok.sum() < 30:
        return None
    return float(np.corrcoef(rankdata(x[ok]), rankdata(y[ok]))[0, 1])


def factors_at(A, i):
    c, v, h = A["c"], A["v"], A["h"]
    with np.errstate(invalid="ignore", divide="ignore"):
        f = {"mom20": c[i] / c[i - 20] - 1.0,
             "mom60": c[i] / c[i - 60] - 1.0}
        rets = np.diff(np.log(c[i - 20:i + 1]), axis=0)
        f["vol20"] = np.nanstd(rets, axis=0)
        f["ma20"] = c[i] / np.nanmean(c[i - 19:i + 1], axis=0) - 1.0
        lo = max(0, i - 249)
        f["hi250"] = c[i] / np.nanmax(h[lo:i + 1], axis=0) - 1.0
        f["vtrend"] = (np.nanmean(v[i - 4:i + 1], axis=0)
                       / np.nanmean(v[i - 24:i + 1], axis=0) - 1.0)
    return {k: np.where(np.isfinite(x), x, np.nan) for k, x in f.items()}


def score_mf(A, i):
    f = factors_at(A, i)
    s = np.zeros(A["c"].shape[1])
    for k, w in W.items():
        s = s + w * zscore(f[k])
    s[~np.isfinite(A["c"][i])] = np.nan
    return s


def score_dps(A, i, cal, codes, limit):
    import stock_gui as sg
    n = A["c"].shape[1]
    s = np.full(n, np.nan)
    for j in range(min(limit, n)):
        hi = i + 1
        lo = max(0, hi - 260)
        rows = []
        for k in range(lo, hi):
            if not np.isfinite(A["c"][k, j]):
                continue
            rows.append({"date": cal[k], "open": A["o"][k, j],
                         "high": A["h"][k, j], "low": A["l"][k, j],
                         "close": A["c"][k, j], "vol": A["v"][k, j]})
        if len(rows) < 60:
            continue
        r = sg.daily_pick_score(rows)
        if not r:
            continue
        sc, _reasons, _band, gates = r
        if (gates or {}).get("ma_trend", 0) <= -2:
            continue
        s[j] = sc
    return s


def forward(A, i, hold, codes):
    n_days, n = A["c"].shape
    entry = A["o"][i + 1] if i + 1 < n_days else np.full(n, np.nan)
    prev = A["c"][i]
    ret = np.full(n, np.nan)
    stop = np.zeros(n, dtype=bool)
    targ = np.zeros(n, dtype=bool)
    mfe = np.full(n, np.nan)
    mae = np.full(n, np.nan)
    tradable = np.zeros(n, dtype=bool)
    for j in range(n):
        e, p0 = entry[j], prev[j]
        if not (np.isfinite(e) and e > 0 and np.isfinite(p0) and p0 > 0):
            continue
        lim = _limit(codes[j])
        if e / p0 - 1 >= lim - 0.005:      # 涨停开盘买不到
            continue
        tradable[j] = True
        hi_max, lo_min = -np.inf, np.inf
        for d in range(i + 1, i + 1 + hold):
            if d >= n_days:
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
        both = stop[j] and targ[j]
        if both:                            # 同日双触保守按止损
            targ[j] = False
        # 卖出：T+1+hold 开盘；跌停顺延
        d = i + 1 + hold
        exit_px = None
        while d < n_days:
            o, cprev = A["o"][d, j], A["c"][d - 1, j]
            if np.isfinite(o) and np.isfinite(cprev):
                if o / cprev - 1 > -(lim - 0.005):
                    exit_px = o
                    break
            d += 1
        if exit_px is None:
            for k in range(min(n_days - 1, i + 1 + hold), i - 1, -1):
                if np.isfinite(A["c"][k, j]):
                    exit_px = A["c"][k, j]
                    break
        if exit_px is None:
            continue
        ret[j] = (exit_px * (1 - SELL_FEE)) / (e * (1 + BUY_FEE)) - 1.0
    return ret, stop, targ, mfe, mae, tradable


def run(start, end, top, hold, rebalance, max_codes, arm, dps_codes):
    cal, codes, A = load_panel(start, end, max_codes)
    n = len(cal)
    rows, picks = [], []
    warm = 130
    for i in range(warm, n - hold - 2, rebalance):
        s = (score_mf(A, i) if arm == "mf"
             else score_dps(A, i, cal, codes, dps_codes))
        ret, stop, targ, mfe, mae, tr = forward(A, i, hold, codes)
        ok = np.isfinite(s) & np.isfinite(ret) & tr
        if ok.sum() < max(15, min(40, len(codes) // 3)):
            continue
        ic = spearman(s[ok], ret[ok])
        uni = float(np.nanmean(ret[ok]))
        idx = np.where(ok)[0]
        top_n = idx[np.argsort(-s[idx])[:top]]
        sel = [j for j in top_n if np.isfinite(ret[j])]
        if not sel:
            continue
        r = ret[sel]
        row = {"date": cal[i], "universe": int(ok.sum()), "ic": ic,
               "uni_ret": uni, "top_ret": float(np.nanmean(r)),
               "top_median": float(np.nanmedian(r)),
               "win_rate": float((r > 0).mean()),
               "stop_hit": float(stop[sel].mean()),
               "target_hit": float(targ[sel].mean()),
               "mfe": float(np.nanmean(mfe[sel])),
               "mae": float(np.nanmean(mae[sel]))}
        rows.append(row)
        for j in sel[:5]:
            picks.append({"date": cal[i], "code": codes[j],
                          "score": float(s[j]), "ret": float(ret[j])})
    if not rows:
        raise SystemExit("没有有效调仓日")
    ic_all = [r["ic"] for r in rows if r["ic"] is not None]
    summary = {
        "arm": arm, "start": start, "end": end, "hold": hold, "top": top,
        "rebalance": rebalance, "max_codes": max_codes,
        "dps_codes": dps_codes if arm == "dps" else None,
        "window": f"{cal[warm]} ~ {cal[n - hold - 2]}",
        "n_rebalances": len(rows), "n_universe": len(codes),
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
        "costs": {"buy_fee": BUY_FEE, "sell_fee": SELL_FEE,
                  "stop": STOP, "target": TARGET},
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
    return cal, codes, rows, picks, summary


def write_report(summary, rows, picks):
    ts = time.strftime("%Y%m%d_%H%M%S")
    out_dir = os.path.join(ROOT, "reports")
    os.makedirs(out_dir, exist_ok=True)
    tag = summary["arm"]
    jp = os.path.join(out_dir, f"selection_validation_{tag}_{ts}.json")
    mp = os.path.join(out_dir, f"selection_validation_{tag}_{ts}.md")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "rows": rows, "picks": picks},
                  f, ensure_ascii=False, indent=1)
    L = ["# 选股回测验证报告", "",
         f"- arm：`{summary['arm']}`｜窗口 {summary['window']}｜"
         f"调仓 {summary['n_rebalances']} 次｜股票池 {summary['n_universe']} 只",
         f"- 口径：T 日打分 → T+1 开盘买入，持有 {summary['hold']} 日 → "
         f"开盘卖出；含佣金+滑点+印花税；涨停不可买、跌停开盘顺延",
         f"- Top{summary['top']}：平均收益（净）{summary['top_ret_mean']*100:+.2f}%｜"
         f"全市场均值 {summary['uni_ret_mean']*100:+.2f}%｜"
         f"超额 {summary['top_excess']*100:+.2f}%",
         f"- 方向胜率 {summary['win_rate']*100:.1f}%｜止盈 +10% 命中 "
         f"{summary['target_hit']*100:.1f}%｜止损 -6% 命中 "
         f"{summary['stop_hit']*100:.1f}%",
         (f"- IC 均值 {summary['ic_mean']:+.4f}｜ICIR {summary['icir']:+.2f}"
          if summary["ic_mean"] is not None else "- IC 数据不足"),
         "", "## 逐年稳定性", "",
         "| 年份 | 调仓 | IC | TopN 净收益 | 全市场 | 胜率 | 止盈命中 | 止损命中 |",
         "|---|---|---|---|---|---|---|---|"]
    for y in sorted(summary["by_year"]):
        b = summary["by_year"][y]
        L.append(f"| {y} | {b['n']} | {b['ic']:+.4f} | "
                 f"{b['top']*100:+.2f}% | {b['uni']*100:+.2f}% | "
                 f"{b['win']*100:.1f}% | {b['targ']*100:.1f}% | "
                 f"{b['stop']*100:.1f}% |")
    L += ["", "## 说明",
          "- 未计 ST 历史状态（库中不可得），存在少量幸存者偏差；",
          "- 结果仅作选股迭代对照，不代表未来收益。"]
    with open(mp, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    return jp, mp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=("mf", "dps"), default="mf")
    ap.add_argument("--start", default="2024-01-01")
    ap.add_argument("--end", default="2026-12-04")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--hold", type=int, default=10)
    ap.add_argument("--rebalance", type=int, default=5)
    ap.add_argument("--max-codes", type=int, default=700)
    ap.add_argument("--dps-codes", type=int, default=80)
    a = ap.parse_args()
    t0 = time.time()
    cal, codes, rows, picks, summary = run(
        a.start, a.end, a.top, a.hold, a.rebalance, a.max_codes,
        a.arm, a.dps_codes)
    jp, mp = write_report(summary, rows, picks)
    keys = ("arm", "window", "n_rebalances", "n_universe", "ic_mean", "icir",
            "top_ret_mean", "uni_ret_mean", "top_excess", "win_rate",
            "target_hit", "stop_hit")
    print(json.dumps({k: summary[k] for k in keys},
                     ensure_ascii=False, indent=1))
    print(f"\n报告：{mp}\n      {jp}\n耗时 {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
