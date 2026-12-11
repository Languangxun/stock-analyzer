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
    # v7.5.59 debug：只保留 A 股个股（此前按成交额取前 N 会把加密代码
    # crypto*/ETF 选进股票池，污染横截面与 sm701 覆盖率）
    return not code.startswith(("sh60", "sh68", "sz00", "sz30"))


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
        "WHERE date BETWEEN ? AND ? AND (code LIKE 'sh60%' "
        "OR code LIKE 'sh68%' OR code LIKE 'sz00%' OR code LIKE 'sz30%') "
        "GROUP BY code HAVING c>=260 ORDER BY v DESC LIMIT ?",
        (start, end, max_codes * 2))]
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


def load_sm701(start, end, codes):
    """一次扫描 sm701 valid_predictions.csv.gz → {date: {code: prob_h1}}。"""
    import csv
    import gzip
    import stock_gui as sg
    path = (sg.sm701_paths(market="cn") or {}).get("pred")
    if not path or not os.path.exists(path):
        raise SystemExit("未找到 sm701 预测文件（valid_predictions.csv.gz）")
    cset = set(codes)
    out = {}
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        rd = csv.reader(f)
        head = next(rd)
        di, ci = head.index("date"), head.index("code")
        pi = head.index("prob_h1") if "prob_h1" in head else head.index("prob")
        for row in rd:
            d, c = row[di], row[ci]
            if d < start or d > end or c not in cset:
                continue
            try:
                out.setdefault(d, {})[c] = float(row[pi])
            except ValueError:
                continue
    return out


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


def run(start, end, top, hold, rebalance, max_codes, arm, dps_codes,
        sm701_th=0.55):
    cal, codes, A = load_panel(start, end, max_codes)
    n = len(cal)
    rows, picks = [], []
    warm = 130
    s701 = load_sm701(cal[0], cal[-1], codes) if arm == "sm701" else {}
    pos = {c: j for j, c in enumerate(codes)}
    for i in range(warm, n - hold - 2, rebalance):
        if arm == "mf":
            s = score_mf(A, i)
        elif arm == "dps":
            s = score_dps(A, i, cal, codes, dps_codes)
        else:
            s = np.full(len(codes), np.nan)
            for c, pv in (s701.get(cal[i]) or {}).items():
                j = pos.get(c)
                if j is not None and pv >= sm701_th:
                    s[j] = pv
        ret, stop, targ, mfe, mae, tr = forward(A, i, hold, codes)
        ok = np.isfinite(s) & np.isfinite(ret) & tr
        _min_ok = 12 if arm == "sm701" else max(15, min(40, len(codes) // 3))
        if ok.sum() < _min_ok:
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
        "sm701_th": sm701_th if arm == "sm701" else None,
        "sm701_days": len(s701) if arm == "sm701" else None,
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




def _eval_weights(wset, data, hold, top=20):
    ics, tops, unis, wins, stops, targs = [], [], [], [], [], []
    for _d, fz, ret, ok, stop, targ, tr in data:
        s = np.zeros_like(ret)
        for k, w in wset.items():
            s = s + w * fz[k]
        m = ok & tr & np.isfinite(s)
        if m.sum() < 40:
            continue
        ic = spearman(s[m], ret[m])
        if ic is not None:
            ics.append(ic)
        idx = np.where(m)[0]
        sel = idx[np.argsort(-s[idx])[:top]]
        sel = [j for j in sel if np.isfinite(ret[j])]
        if not sel:
            continue
        r = ret[sel]
        tops.append(float(np.nanmean(r)))
        unis.append(float(np.nanmean(ret[m])))
        wins.append(float((r > 0).mean()))
        stops.append(float(stop[sel].mean()))
        targs.append(float(targ[sel].mean()))
    def m(x):
        return float(np.mean(x)) if x else None
    return {"ic": m(ics), "top": m(tops), "uni": m(unis),
            "win": m(wins), "stop": m(stops), "targ": m(targs),
            "n": len(ics)}


def run_walkforward(start, end, top, hold, rebalance, max_codes,
                    trials=300, seed=42):
    cal, codes, A = load_panel(start, end, max_codes)
    n = len(cal)
    warm = 130
    data = []
    for i in range(warm, n - hold - 2, rebalance):
        f = factors_at(A, i)
        fz = {k: zscore(f[k]) for k in W}
        ret, stop, targ, _mfe, _mae, tr = forward(A, i, hold, codes)
        ok = np.isfinite(ret) & np.isfinite(fz["mom20"])
        if ok.sum() < 80:
            continue
        data.append((cal[i], fz, ret, ok, stop, targ, tr))
    if len(data) < 40:
        raise SystemExit("walk-forward 样本不足")
    split = int(len(data) * 0.6)
    train, val = data[:split], data[split:]
    hand = dict(W)
    base_tr = _eval_weights(hand, train, hold, top)
    base_va = _eval_weights(hand, val, hold, top)

    rng = np.random.default_rng(seed)
    signs = {"mom20": 1, "mom60": 1, "vol20": -1, "ma20": 1,
             "hi250": 1, "vtrend": 1}
    best, best_ic = None, -9
    cands = []
    for _ in range(trials):
        v = rng.dirichlet(np.ones(6))
        wset = {k: signs[k] * float(v[i]) for i, k in enumerate(W)}
        tr = _eval_weights(wset, train, hold, top)
        if tr["ic"] is None:
            continue
        cands.append((tr["ic"], wset, tr))
        if tr["ic"] > best_ic:
            best_ic, best = tr["ic"], wset
    if best is None:
        raise SystemExit("权重搜索失败")
    tr_best = _eval_weights(best, train, hold, top)
    va_best = _eval_weights(best, val, hold, top)
    cands.sort(key=lambda x: -x[0])
    top5 = [{"train_ic": c[0], "weights": {k: round(v, 3)
                                           for k, v in c[1].items()},
             "train": c[2]} for c in cands[:5]]
    summary = {
        "arm": "wf", "start": start, "end": end, "hold": hold, "top": top,
        "rebalance": rebalance, "max_codes": max_codes,
        "train_window": f"{data[0][0]} ~ {data[split - 1][0]}",
        "val_window": f"{data[split][0]} ~ {data[-1][0]}",
        "n_train": split, "n_val": len(val), "trials": trials,
        "hand": {"weights": {k: round(v, 3) for k, v in hand.items()},
                 "train": base_tr, "val": base_va},
        "best": {"weights": {k: round(v, 3) for k, v in best.items()},
                 "train": tr_best, "val": va_best},
        "top5": top5,
    }
    ts = time.strftime("%Y%m%d_%H%M%S")
    out_dir = os.path.join(ROOT, "reports")
    os.makedirs(out_dir, exist_ok=True)
    jp = os.path.join(out_dir, f"selection_walkforward_{ts}.json")
    mp = os.path.join(out_dir, f"selection_walkforward_{ts}.md")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump({"summary": summary}, f, ensure_ascii=False, indent=1)
    L = ["# 选股权重 walk-forward 验证（训练选权重 → 验证一次性确认）", "",
         f"- 训练段：{summary['train_window']}（{split} 次调仓）",
         f"- 验证段：{summary['val_window']}（{len(val)} 次调仓）",
         f"- 股票池 {len(codes)} 只｜Top{top}｜持有 {hold} 日｜搜索 {trials} 组",
         "", "## 手工权重（基线）", "",
         "| 段 | IC | Top 净收益 | 全市场 | 胜率 | 止盈 | 止损 |",
         "|---|---|---|---|---|---|---|"]
    for name, d in (("train", base_tr), ("val", base_va)):
        L.append(f"| {name} | {d['ic']:+.4f} | {d['top']*100:+.2f}% | "
                 f"{d['uni']*100:+.2f}% | {d['win']*100:.1f}% | "
                 f"{d['targ']*100:.1f}% | {d['stop']*100:.1f}% |")
    L += ["", "## 训练段最优权重（验证段确认）", "",
          "| 段 | IC | Top 净收益 | 全市场 | 胜率 | 止盈 | 止损 |",
          "|---|---|---|---|---|---|---|"]
    for name, d in (("train", tr_best), ("val", va_best)):
        L.append(f"| {name} | {d['ic']:+.4f} | {d['top']*100:+.2f}% | "
                 f"{d['uni']*100:+.2f}% | {d['win']*100:.1f}% | "
                 f"{d['targ']*100:.1f}% | {d['stop']*100:.1f}% |")
    L += ["", f"- 过拟合差（训练 IC − 验证 IC）："
          f"{tr_best['ic'] - va_best['ic']:+.4f}", "",
          "## 规则",
          "- 权重只在训练段搜索；验证段只跑一次，不参与任何选择；",
          "- 对比手工权重与搜索权重的验证段表现，判断搜索是否真实增益；",
          "- 结果不含 ST 历史状态；仅作研究对照。"]
    with open(mp, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    return summary, jp, mp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=("mf", "dps", "sm701"),
                    default="mf")
    ap.add_argument("--start", default="2024-01-01")
    ap.add_argument("--end", default="2026-12-04")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--hold", type=int, default=10)
    ap.add_argument("--rebalance", type=int, default=5)
    ap.add_argument("--max-codes", type=int, default=700)
    ap.add_argument("--dps-codes", type=int, default=80)
    ap.add_argument("--sm701-th", type=float, default=0.55)
    ap.add_argument("--wf", action="store_true",
                    help="walk-forward：训练段搜权重，验证段确认")
    ap.add_argument("--trials", type=int, default=300)
    a = ap.parse_args()
    t0 = time.time()
    if a.wf:
        summary, jp, mp = run_walkforward(
            a.start, a.end, a.top, a.hold, a.rebalance, a.max_codes,
            trials=a.trials)
        print(json.dumps(summary, ensure_ascii=False, indent=1)[:1200])
        print(f"\n报告：{mp}\n      {jp}\n耗时 {time.time()-t0:.1f}s")
        return
    cal, codes, rows, picks, summary = run(
        a.start, a.end, a.top, a.hold, a.rebalance, a.max_codes,
        a.arm, a.dps_codes, sm701_th=a.sm701_th)
    jp, mp = write_report(summary, rows, picks)
    keys = ("arm", "window", "n_rebalances", "n_universe", "ic_mean", "icir",
            "top_ret_mean", "uni_ret_mean", "top_excess", "win_rate",
            "target_hit", "stop_hit")
    print(json.dumps({k: summary[k] for k in keys},
                     ensure_ascii=False, indent=1))
    print(f"\n报告：{mp}\n      {jp}\n耗时 {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
