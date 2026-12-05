#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""backtest_autolines.py - 自动画线优化 walk-forward 验证（v7.5.31）

对比基线（v7.5.30 引擎，backtests/autolines_baseline.py）与优化版
（auto_lines.py：HTF周线枢轴/漏转折补点/贴合度+R²评分/影线刺穿惩罚/
双拟合精修/破位幽灵线角色反转）。

口径（严格样本外）：
  · 每股取缓存日K，截断 t = n-20，引擎只看 bars[:t]；
  · 水平位：取截断时点最近支撑/压力各 1 条，看未来 20 根「触及后
    守住(bounce) vs 有效跌破(break)」→ 守住率 = bounce/(bounce+break)；
  · 趋势线：活跃趋势/通道线外推未来 20 根，收盘保持在线正确一侧的
    比例 = 尊重率（支撑线 close≥线-0.8tol / 压力线 close≤线+0.8tol）；
  · 幽灵线（仅新版）：破位后按**反转角色**评估尊重率（附加指标）。

用法：python backtests/backtest_autolines.py --n 60 --workers 6
产物：research/autolines_opt_v*/results.json + report.md（bt_common 规范）
"""
import argparse
import json
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import auto_lines as new_al            # noqa: E402
import autolines_baseline as old_al    # noqa: E402
from bt_common import new_run_dir, write_run_meta, link_latest  # noqa: E402

FWD = 20


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def pick_codes(n):
    con = sqlite3.connect(os.path.join(ROOT, "stock_cache.db"))
    rows = con.execute(
        "SELECT code FROM daily_bars WHERE code LIKE 'sh6%' OR code LIKE 'sz0%' "
        "OR code LIKE 'sz3%' GROUP BY code HAVING COUNT(*)>=400").fetchall()
    con.close()
    codes = sorted(r[0] for r in rows)
    if len(codes) <= n:
        return codes
    stride = len(codes) / n
    return [codes[int(i * stride)] for i in range(n)]


def load_bars(code):
    con = sqlite3.connect(os.path.join(ROOT, "stock_cache.db"))
    rows = con.execute(
        "SELECT date,open,high,low,close,vol FROM daily_bars WHERE code=? "
        "ORDER BY date DESC LIMIT 400", (code,)).fetchall()
    k = None
    try:
        r = con.execute("SELECT k FROM adjust WHERE code=?", (code,)).fetchone()
        k = float(r[0]) if r and r[0] else None
    except sqlite3.Error:
        pass
    con.close()
    bars = []
    for d, o, h, l, c, v in reversed(rows):
        b = {"date": d, "open": o, "high": h, "low": l, "close": c,
             "vol": v or 0.0}
        if k and k > 0:
            for key in ("open", "high", "low", "close"):
                b[key] *= k
        if min(o, h, l, c) > 0 and h >= l:
            bars.append(b)
    return bars


def _tol(cur, atr):
    return max(0.004 * cur, 0.35 * atr)


def eval_levels(out, pre, fwd, tol):
    """最近支撑/压力各1条的未来守住率统计。"""
    cur = pre[-1]["close"]
    lines = out.get("lines") or []
    sup = max((x["price"] for x in lines
               if x.get("kind") == "support" and x["price"] < cur),
              default=None)
    res = min((x["price"] for x in lines
               if x.get("kind") == "resistance" and x["price"] > cur),
              default=None)
    bounce = brk = 0
    for lv, side in ((sup, "support"), (res, "resistance")):
        if lv is None:
            continue
        for b in fwd:
            if side == "support":
                if b["low"] <= lv + tol:
                    if b["close"] >= lv - 0.8 * tol:
                        bounce += 1
                    elif b["close"] < lv - 1.5 * tol:
                        brk += 1
            else:
                if b["high"] >= lv - tol:
                    if b["close"] <= lv + 0.8 * tol:
                        bounce += 1
                    elif b["close"] > lv + 1.5 * tol:
                        brk += 1
    return bounce, brk, int(sup is not None) + int(res is not None)


def _seg_indices(seg, dates):
    try:
        ia = dates.index(seg["a"]["date"])
        ib = dates.index(seg["b"]["date"])
    except ValueError:
        return None
    if ib <= ia:
        return None
    return ia, ib


def eval_trends(out, pre, fwd, tol, ghost_role=False):
    """趋势线外推尊重率。ghost_role=True 时只评幽灵线且按反转角色。"""
    dates = [b["date"] for b in pre]
    rates = []
    for seg in out.get("segs") or []:
        is_ghost = "破位" in (seg.get("label") or "")
        if ghost_role != is_ghost:
            continue
        if seg.get("kind") not in ("trend", "channel", "support",
                                   "resistance"):
            continue
        ij = _seg_indices(seg, dates)
        if not ij:
            continue
        ia, ib = ij
        pa, pb = seg["a"]["price"], seg["b"]["price"]
        slope = (pb - pa) / (ib - ia)
        if ghost_role:
            side = "support" if "转支撑" in seg["label"] else "resistance"
        else:
            side = ("support" if "支撑" in (seg.get("label") or "")
                    else "resistance")
        ok = 0
        for j, b in enumerate(fwd):
            val = pb + slope * (len(pre) + j - ib)
            if side == "support":
                ok += b["close"] >= val - 0.8 * tol
            else:
                ok += b["close"] <= val + 0.8 * tol
        rates.append(ok / len(fwd))
    return rates


def eval_stock(code):
    bars = load_bars(code)
    if len(bars) < 160:
        return None
    t = len(bars) - FWD
    pre, fwd = bars[:t], bars[t:]
    cur = pre[-1]["close"]
    atr = new_al._atr(pre, 14) or cur * 0.01
    tol = _tol(cur, atr)
    res = {"code": code}
    for tag, mod in (("old", old_al), ("new", new_al)):
        try:
            out = mod.AutoLineEngine(pre, rounds=3, max_bars=480).run()
        except Exception as e:        # noqa: BLE001
            res[tag] = {"error": str(e)[:100]}
            continue
        bounce, brk, nlev = eval_levels(out, pre, fwd, tol)
        rates = eval_trends(out, pre, fwd, tol)
        entry = {"bounce": bounce, "break": brk, "levels": nlev,
                 "trend_rates": rates,
                 "n_segs": len(out.get("segs") or [])}
        if tag == "new":
            entry["ghost_rates"] = eval_trends(out, pre, fwd, tol,
                                               ghost_role=True)
            entry["ghosts"] = (out.get("meta") or {}).get("ghosts", 0)
            entry["htf"] = (out.get("meta") or {}).get("htf_pivots", 0)
        res[tag] = entry
    return res


def aggregate(results):
    agg = {}
    for tag in ("old", "new"):
        es = [r[tag] for r in results if r and tag in r
              and "error" not in r.get(tag, {})]
        bounce = sum(e["bounce"] for e in es)
        brk = sum(e["break"] for e in es)
        rates = [x for e in es for x in e["trend_rates"]]
        agg[tag] = {
            "stocks": len(es),
            "level_bounce": bounce, "level_break": brk,
            "level_hold_rate": bounce / (bounce + brk)
            if bounce + brk else None,
            "trend_respect_mean": sum(rates) / len(rates)
            if rates else None,
            "trend_lines": len(rates),
        }
    gh = [x for r in results if r and "new" in r
          for x in r["new"].get("ghost_rates", [])]
    agg["ghost"] = {"lines": len(gh),
                    "respect_mean": sum(gh) / len(gh) if gh else None}
    return agg


def main():
    ap = argparse.ArgumentParser(description="自动画线优化 walk-forward 验证")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    t0 = time.time()
    codes = pick_codes(args.n)
    log(f"宇宙 {len(codes)} 只，workers={args.workers}，前视 {FWD} 根")
    import multiprocessing as mp
    results = []
    with mp.Pool(args.workers) as pool:
        for i, r in enumerate(pool.imap_unordered(eval_stock, codes), 1):
            if r:
                results.append(r)
            if i % 20 == 0 or i == len(codes):
                log(f"进度 {i}/{len(codes)}")
    agg = aggregate(results)
    elapsed = time.time() - t0
    run = new_run_dir(os.path.join(ROOT, "research"), "autolines_opt",
                      tag=args.tag)
    with open(os.path.join(run, "results.json"), "w", encoding="utf-8") as f:
        json.dump({"args": vars(args), "agg": agg, "results": results},
                  f, ensure_ascii=False)
    o, n, g = agg["old"], agg["new"], agg["ghost"]
    lines = [
        "# 自动画线优化 walk-forward 验证", "",
        f"- 样本 {len(results)} 只A股，截断 t=n-{FWD}，引擎只看截断前数据",
        f"- 耗时 {elapsed:.0f}s", "",
        "| 指标 | 基线(v7.5.30) | 优化版(v7.5.31) |",
        "|---|---|---|",
        f"| 水平位守住率 | {o['level_hold_rate']:.3f} "
        f"({o['level_bounce']}/{o['level_bounce']+o['level_break']}) "
        f"| {n['level_hold_rate']:.3f} "
        f"({n['level_bounce']}/{n['level_bounce']+n['level_break']}) |"
        if o['level_hold_rate'] is not None and n['level_hold_rate'] is not None
        else "| 水平位守住率 | - | - |",
        f"| 趋势线尊重率(均值) | "
        f"{o['trend_respect_mean']:.3f} ({o['trend_lines']}条) | "
        f"{n['trend_respect_mean']:.3f} ({n['trend_lines']}条) |"
        if o['trend_respect_mean'] is not None and n['trend_respect_mean'] is not None
        else "| 趋势线尊重率 | - | - |",
        "",
        f"- 幽灵线（破位反转角色）尊重率：{g['respect_mean']:.3f}"
        f"（{g['lines']} 条）" if g['respect_mean'] is not None
        else "- 幽灵线：无样本",
        "",
        "> 守住率=触及后收盘守住/(守住+有效跌破)；尊重率=外推20根收盘",
        "> 保持在线正确一侧的比例。历史统计研究，不构成投资建议。",
    ]
    rp = os.path.join(run, "report.md")
    with open(rp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    write_run_meta(run, argv=sys.argv, elapsed=elapsed, objects=len(results))
    link_latest(os.path.join(run, "results.json"),
                os.path.join(ROOT, "research", "autolines_opt_latest.json"))
    log(f"完成：{rp}")
    log(f"OLD hold={o['level_hold_rate']} respect={o['trend_respect_mean']}")
    log(f"NEW hold={n['level_hold_rate']} respect={n['trend_respect_mean']} "
        f"ghost={g['respect_mean']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())