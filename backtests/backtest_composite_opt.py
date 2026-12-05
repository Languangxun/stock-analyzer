#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""backtest_composite_opt.py - 多维评分（composite）优化回测验证（v7.5.26）

目的：对 `_composite_signals` 的维度权重 / RSI 口径 / 动态权重做变体对比，
用与单股消融**同引擎**（`_bt_events`）同切分（val=max(200,n/4)）的回测验证，
训练段选型、验证段样本外确认，防止拍脑袋改权重。

变体（全部走生产 `_composite_signals`，w_override/rsi_mode 研究参数，
默认参数=现行为，逻辑零复制）：
  base                 现行 IND_W + RSI 均值回归 + 动态权重
  rsi_mom              RSI 改 GUI v4.0.1 动量口径（<30 -1 / >70 +1）
  no_boll              剔除布林带维度（均值回归与动量体制冲突假设）
  no_chip              剔除筹码维度
  no_kdj               剔除 KDJ 维度（横盘钝化假设）
  rsi_mom_no_boll      动量 RSI + 剔除布林带
  rsi_mom_ma16         动量 RSI + MA趋势升权 1.4→1.6
  rsi_mom_no_boll_ma16 组合候选
  static_w             关动态权重（回静态 IND_W，检验在线学习增益）

口径：
  · 宇宙=A股（sh6/sz0/sz3/sh68）缓存 ≥min-bars 根且数据新鲜，等距抽样 n 只；
  · 每股近 1000 根，风险参数=稳健（与消融三档的中枢档一致）；
  · 训练段 [0,split) 选型 / 验证段 [split,n) 只报告；
  · 汇总：池化胜率/PF（逐笔合并）+ 逐股均值 年化/回撤/Calmar；
  · 选型=训练段 Calmar/PF/胜率/年化 横截面 rank 加权（0.30/0.30/0.30/0.10，
    与消融「稳健」目标同权重）；验证段配对比较（逐股 Calmar 差 vs base）。

产物（bt_common 规范）：
  research/composite_opt_v<版本>_<时间戳>/results.json + report.md
  research/composite_opt_latest.json（最新副本硬链接）

用法：
  python backtests/backtest_composite_opt.py --n 300 --workers 6
  python backtests/backtest_composite_opt.py --n 60 --quick   # 冒烟
历史统计研究，不构成投资建议。
"""
import argparse
import json
import math
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import stock_gui as sg                                   # noqa: E402
from bt_common import new_run_dir, write_run_meta, link_latest  # noqa: E402

MODE = "稳健"
BARS = 1000

# 变体表：w_override 覆盖 IND_W（0=剔除）；rsi_mode 见 _composite_signals；
# dyn=False 时临时关 CFG.DYN_WEIGHTS（worker 进程内隔离，跑完还原）。
VARIANTS = {
    # ⚠ base=**跑时的生产默认**。v7.5.26 起生产默认已改为动量RSI+KDJ剔除
    # （本研究 rsi_mom_no_kdj 胜出落地）；旧行为用 old_base 复现。
    "base": {},
    "old_base": {"rsi_mode": "revert", "w_override": {"KDJ": 0.9}},
    "rsi_mom": {"rsi_mode": "momentum"},
    "no_boll": {"w_override": {"布林带": 0.0}},
    "no_chip": {"w_override": {"筹码": 0.0}},
    "no_kdj": {"w_override": {"KDJ": 0.0}},
    "rsi_mom_no_boll": {"rsi_mode": "momentum",
                        "w_override": {"布林带": 0.0}},
    "rsi_mom_ma16": {"rsi_mode": "momentum",
                     "w_override": {"MA趋势": 1.6}},
    "rsi_mom_no_boll_ma16": {"rsi_mode": "momentum",
                             "w_override": {"布林带": 0.0, "MA趋势": 1.6}},
    "static_w": {"dyn": False},
    # ---- 第二轮（依据第一轮**训练段**证据：rsi_mom 选型分第一、
    # no_kdj 训练池化 PF 1.40 全场最高且回撤更小 → 组合交叉验证）----
    "rsi_mom_no_kdj": {"rsi_mode": "momentum",
                       "w_override": {"KDJ": 0.0}},
    "rsi_mom_no_kdj_no_boll": {"rsi_mode": "momentum",
                               "w_override": {"KDJ": 0.0, "布林带": 0.0}},
    "no_kdj_no_boll": {"w_override": {"KDJ": 0.0, "布林带": 0.0}},
}


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def pick_universe(n, min_bars, seed):
    """A股等距抽样（确定性：按代码排序后 stride 取样，不依赖随机库）。"""
    with sg.db_conn() as conn:
        rows = conn.execute(
            "SELECT code, COUNT(*), MAX(date) FROM daily_bars "
            "GROUP BY code HAVING COUNT(*) >= ?", (min_bars,)).fetchall()
        gmax = conn.execute("SELECT MAX(date) FROM daily_bars").fetchone()[0]
        try:
            delisted = {r[0] for r in conn.execute(
                "SELECT code FROM delisted").fetchall()}
        except Exception:
            delisted = set()
    import datetime
    try:
        fresh = (datetime.date.fromisoformat(gmax)
                 - datetime.timedelta(days=12)).isoformat()
    except (TypeError, ValueError):
        fresh = None
    codes = []
    for c, cnt, mx in rows:
        if c in delisted:
            continue
        if not (c.startswith(("sh6", "sz0", "sz3"))):
            continue
        if fresh and mx < fresh:
            continue
        codes.append(c)
    codes.sort()
    if len(codes) <= n:
        return codes
    stride = len(codes) / n
    return [codes[int(i * stride)] for i in range(n)]


def _load_rows(code):
    with sg.db_conn() as conn:
        rows = conn.execute(
            "SELECT date, open, high, low, close, vol FROM daily_bars "
            "WHERE code=? ORDER BY date DESC LIMIT ?", (code, BARS)).fetchall()
    rows = [{"date": d, "open": o, "high": h, "low": l, "close": c,
             "vol": v or 0.0} for d, o, h, l, c, v in reversed(rows)]
    return [r for r in rows if r.get("close") and r["close"] > 0]


def _metrics(m, tr_out):
    if not m:
        return None
    out = {k: m.get(k) for k in ("trades", "wins", "winrate", "ann", "mdd",
                                 "total")}
    out["calmar"] = (m.get("ann", 0) or 0) / max(abs(m.get("mdd") or 0.05),
                                                 0.05)
    gp = sum(x for x in tr_out if x > 0)
    gl = -sum(x for x in tr_out if x <= 0)
    out["pf"] = (gp / gl) if gl > 1e-9 else None
    out["gp"], out["gl"] = gp, gl
    return out


def eval_stock(task):
    """单股全变体回测（多进程 worker）。task=(code, mode)。
    ⚠ mode 必须显式传参：Python 3.14 Linux 默认 forkserver，worker 重新
    import 模块，父进程 main() 里改的模块级 MODE 不会传进来（曾致三档
    结果全同）。返回 {code, variants:{name:{train,val}}}。"""
    code, mode = task
    rows = _load_rows(code)
    n = len(rows)
    if n < 400:
        return {"code": code, "skip": "历史不足"}
    split = n - max(200, n // 4)
    rp = sg.ablation_risk_params()[mode]
    pre = sg._composite_precompute(rows)
    atrs = sg._precompute_atr(rows, 0, n)
    dyn0 = sg.CFG.DYN_WEIGHTS
    res = {}
    try:
        for name, spec in VARIANTS.items():
            sg.CFG.DYN_WEIGHTS = bool(spec.get("dyn", True)) and dyn0
            # 只传显式覆盖：base={} 必须跟随生产默认（含 rsi_mode 默认值，
            # 不能在这里写死 fallback，否则生产改默认后 base 仍是旧口径）
            kw = {k: spec[k] for k in ("w_override", "rsi_mode") if k in spec}
            sigs = sg._composite_signals(rows, rp, pre=pre, **kw)
            tr_out, va_out = [], []
            tr = sg._bt_events(rows, sigs, rp, 0, split, atrs=atrs,
                               trade_out=tr_out)
            va = sg._bt_events(rows, sigs, rp, split, n, atrs=atrs,
                               trade_out=va_out)
            res[name] = {"train": _metrics(tr, tr_out),
                         "val": _metrics(va, va_out),
                         "n_sig": len(sigs)}
    finally:
        sg.CFG.DYN_WEIGHTS = dyn0
    return {"code": code, "variants": res, "n": n, "split": split}


def _rank01(vals):
    """横截面 rank 归一（None 记 0）。"""
    idx = sorted(range(len(vals)),
                 key=lambda k: (vals[k] is None, vals[k] or 0))
    out = [0.0] * len(vals)
    m = len(vals)
    for r, k in enumerate(idx):
        out[k] = r / max(1, m - 1)
    return out


def aggregate(per_stock):
    """变体×段 汇总 + 训练段选型评分 + 验证段配对比较。"""
    names = list(VARIANTS)
    agg = {}
    for name in names:
        agg[name] = {}
        for seg in ("train", "val"):
            ms = [(s["variants"].get(name) or {}).get(seg)
                  for s in per_stock if s.get("variants")]
            ms = [m for m in ms if m]
            gp = sum(m["gp"] for m in ms)
            gl = sum(m["gl"] for m in ms)
            trades = sum(m["trades"] for m in ms)
            wins = sum(m["wins"] for m in ms)
            anns = [m["ann"] for m in ms if m["ann"] is not None]
            mdds = [m["mdd"] for m in ms if m["mdd"] is not None]
            cals = [m["calmar"] for m in ms]
            agg[name][seg] = {
                "evaluated": len(ms),
                "trades": trades,
                "winrate": wins / trades if trades else None,
                "pf": gp / gl if gl > 1e-9 else None,
                "mean_ann": statistics.mean(anns) if anns else None,
                "mean_mdd": statistics.mean(mdds) if mdds else None,
                "mean_calmar": statistics.mean(cals) if cals else None,
                "med_trades": statistics.median(
                    [m["trades"] for m in ms]) if ms else None,
            }
    # 训练段选型：与消融「稳健」目标同权重 rank 加权
    W = {"mean_calmar": 0.30, "pf": 0.30, "winrate": 0.30, "mean_ann": 0.10}
    ranks = {k: _rank01([agg[nm]["train"][k] for nm in names])
             for k in W}
    for j, nm in enumerate(names):
        agg[nm]["train_score"] = sum(W[k] * ranks[k][j] for k in W)
    # 验证段配对：逐股 Calmar 差 vs base（双方都可评估的股）
    base_vals = {s["code"]: (s["variants"].get("base") or {}).get("val")
                 for s in per_stock if s.get("variants")}
    for nm in names:
        diffs = []
        for s in per_stock:
            if not s.get("variants"):
                continue
            v = (s["variants"].get(nm) or {}).get("val")
            b = base_vals.get(s["code"])
            if v and b:
                diffs.append(v["calmar"] - b["calmar"])
        agg[nm]["paired_val"] = {
            "n": len(diffs),
            "win": sum(1 for d in diffs if d > 1e-9),
            "loss": sum(1 for d in diffs if d < -1e-9),
            "mean_diff": statistics.mean(diffs) if diffs else None,
        }
    return agg


def _fmt(v, pct=True):
    if v is None:
        return "-"
    return f"{v * 100:+.1f}%" if pct else f"{v:.2f}"


def write_report(run, agg, per_stock, args, elapsed):
    names = sorted(VARIANTS, key=lambda nm: -agg[nm]["train_score"])
    lines = [
        "# 多维评分优化回测验证（composite_opt）",
        "",
        f"- 版本 v{sg.APP_VERSION}｜宇宙 {len(per_stock)} 只A股"
        f"（≥{args.min_bars}根缓存，等距抽样 seed={args.seed}）",
        f"- 每股近{BARS}根，风险档={MODE}，训练段选型/验证段样本外确认",
        f"- 引擎=`_bt_events`（与单股消融同口径），动态权重默认开",
        f"- 耗时 {elapsed:.0f}s",
        "",
        "## 训练段（选型依据）",
        "",
        "| 变体 | 评估股 | 总笔数 | 池化胜率 | 池化PF | 均年化 | 均回撤 | 均Calmar | 选型分 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for nm in names:
        t = agg[nm]["train"]
        lines.append(
            f"| {nm} | {t['evaluated']} | {t['trades']} "
            f"| {_fmt(t['winrate'])} | {_fmt(t['pf'], False)} "
            f"| {_fmt(t['mean_ann'])} | {_fmt(t['mean_mdd'])} "
            f"| {_fmt(t['mean_calmar'], False)} "
            f"| {agg[nm]['train_score']:.3f} |")
    lines += [
        "",
        "## 验证段（样本外确认，不参与选型）",
        "",
        "| 变体 | 评估股 | 总笔数 | 池化胜率 | 池化PF | 均年化 | 均回撤 | 均Calmar | 配对胜/负(vs base) | 均Calmar差 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for nm in names:
        v = agg[nm]["val"]
        p = agg[nm]["paired_val"]
        lines.append(
            f"| {nm} | {v['evaluated']} | {v['trades']} "
            f"| {_fmt(v['winrate'])} | {_fmt(v['pf'], False)} "
            f"| {_fmt(v['mean_ann'])} | {_fmt(v['mean_mdd'])} "
            f"| {_fmt(v['mean_calmar'], False)} "
            f"| {p['win']}/{p['loss']} (n={p['n']}) "
            f"| {_fmt(p['mean_diff'], False)} |")
    best = names[0]
    lines += [
        "",
        f"## 结论",
        "",
        f"- 训练段选型第一：**{best}**（选型分 {agg[best]['train_score']:.3f}）",
        f"- 验证段均Calmar {_fmt(agg[best]['val']['mean_calmar'], False)}"
        f" vs base {_fmt(agg['base']['val']['mean_calmar'], False)}；"
        f"配对 {agg[best]['paired_val']['win']}胜/"
        f"{agg[best]['paired_val']['loss']}负",
        "- 选型仅用训练段；验证段只作样本外确认。若验证段不确认，",
        "  应保留 base 或扩大宇宙复验，不得按验证段挑变体（防过拟合）。",
        "",
        "历史统计研究，不构成投资建议。",
    ]
    path = os.path.join(run, "report.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def main():
    global MODE
    ap = argparse.ArgumentParser(description="多维评分优化回测验证")
    ap.add_argument("--n", type=int, default=300, help="抽样股票数")
    ap.add_argument("--min-bars", type=int, default=1200)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--quick", action="store_true", help="冒烟：n=60")
    ap.add_argument("--mode", default=MODE, choices=sg.ABLATION_MODES,
                    help="风险档（默认稳健；三档分别跑可交叉确认）")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    MODE = args.mode
    if args.quick:
        args.n = min(args.n, 60)
    t0 = time.time()
    codes = pick_universe(args.n, args.min_bars, args.seed)
    log(f"宇宙 {len(codes)} 只（目标 {args.n}），workers={args.workers}")
    # 基线等价性自检：研究参数默认值必须与生产调用逐信号一致
    chk = codes[:2]
    for c in chk:
        rows = _load_rows(c)
        rp = sg.ablation_risk_params()[MODE]
        pre = sg._composite_precompute(rows)
        a = sg._composite_signals(rows, rp, pre=pre)
        b = sg._composite_signals(rows, rp, pre=pre,
                                  **{k: v for k, v in VARIANTS["base"].items()})
        assert a == b, f"基线等价性失败 {c}"
    log("基线等价性自检通过（默认研究参数=生产行为）")

    per_stock = []
    import multiprocessing as mp
    with mp.Pool(args.workers) as pool:
        tasks = [(c, MODE) for c in codes]
        for i, r in enumerate(pool.imap_unordered(eval_stock, tasks), 1):
            per_stock.append(r)
            if i % 25 == 0 or i == len(codes):
                log(f"进度 {i}/{len(codes)}")
    ok = [s for s in per_stock if s.get("variants")]
    log(f"有效 {len(ok)}/{len(per_stock)}，汇总中…")
    agg = aggregate(ok)
    elapsed = time.time() - t0
    run = new_run_dir(os.path.join(ROOT, "research"), "composite_opt",
                      tag=args.tag)
    with open(os.path.join(run, "results.json"), "w", encoding="utf-8") as f:
        json.dump({"args": vars(args), "agg": agg,
                   "per_stock": ok, "elapsed_s": elapsed},
                  f, ensure_ascii=False)
    rp = write_report(run, agg, ok, args, elapsed)
    write_run_meta(run, argv=sys.argv, elapsed=elapsed, objects=len(ok),
                   variants=list(VARIANTS), mode=MODE, bars=BARS)
    link_latest(os.path.join(run, "results.json"),
                os.path.join(ROOT, "research", "composite_opt_latest.json"))
    log(f"完成：{rp}")
    names = sorted(VARIANTS, key=lambda nm: -agg[nm]["train_score"])
    for nm in names[:3]:
        t, v = agg[nm]["train"], agg[nm]["val"]
        log(f"TOP {nm}: train_score={agg[nm]['train_score']:.3f} "
            f"train_calmar={_fmt(t['mean_calmar'], False)} "
            f"val_calmar={_fmt(v['mean_calmar'], False)} "
            f"val_pf={_fmt(v['pf'], False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())