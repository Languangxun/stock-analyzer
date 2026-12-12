#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""backtest_strategy_ablation.py - 全市场对象（个股+ETF）多算法策略自动消融（v6.1.3）

对每个对象（个股 + ETF）逐个独立消融：
  1. 取近 1000 交易日（≥200 根才纳入，覆盖率清单写入 summary.coverage）；
  2. 生成 12 类基础算法信号（MACD/KDJ/RSI/布林带/MA趋势/L1形态/
     **L2同行业+行业ETF**/筹码峰/板块轮动/量比/LGBM/**异动·全市场相似**）
     + 多维评分 × 3 档风险（保守/稳健/激进）；消融全程本地计算，AI 不参与；
  3. 训练集（前 75%）选型，验证集（后 25%）只报告；
  4. 多指标结合选优：训练集 Calmar/盈亏比/胜率/年化 横截面 rank 加权，
     稳健偏 Calmar+PF，均衡/激进偏年化+Calmar；
  5. numpy 加速：OHLC 平行数组复用、ATR cumsum 滑窗、净值/牛熊分段向量化；
  6. 输出每个对象的结果 + 全市场聚合统计。

v2026-09-19（板块轮动 + L2 行业序列经 initializer 注入子进程，避免重复构建）
"""
# --- 目录引导：backtests/ 下运行也能导入 stock_gui/factor_lab，产物写项目根 ---
import os as _os_boot
import sys as _sys_boot

ROOT = _os_boot.path.dirname(_os_boot.path.dirname(
    _os_boot.path.abspath(__file__)))
if ROOT not in _sys_boot.path:
    _sys_boot.path.insert(0, ROOT)
# --- 目录引导结束 ---
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime

import numpy as np

# 从 GUI/CLI 唯一算法源导入回测口径
import stock_gui as sg
from stock_gui import (
    db_conn, _is_etf,
    _sig_macd, _sig_kdj, _sig_rsi, _sig_boll, _sig_ma_trend, _sig_l1_pattern,
    _sig_chip_peak, _sig_sector_rot, _sig_l2_industry,
    _sig_vol_ratio, _sig_lgbm, _sig_analog, _sig_sm701_from_probs,
    _sig_ah_premium, _signal_ic,
    _composite_signals, _composite_precompute,
    _bt_events, _precompute_atr, _bull_bear_score, _regime_map,
    _ablation_pf, _ablation_recent, pick_ablation_consistent,
    ALGO_LABEL, CFG, get_daily
)
import bt_common            # 回测统一规范（版本化运行目录/run_meta/最新副本）

OUTPUT_DIR = os.path.join(ROOT, "research")
PER_STOCK_FILE = os.path.join(OUTPUT_DIR, "strategy_ablation_per_stock.json")
SUMMARY_FILE = os.path.join(OUTPUT_DIR, "strategy_ablation_summary.json")
# v6.5.6：进度快照（GUI 数据工具「进度查询」/ progress.py ④ 读取）
PROGRESS_FILE = os.path.join(OUTPUT_DIR, "ablation_progress.json")


def _write_progress(run_dir="", phase="", done=0, total=0, ok=0, skipped=0,
                    started=None, eta=None, finished=False):
    """原子写消融进度 JSON（tmp+replace，查询端永远读到完整 JSON）。"""
    now = time.time()
    st = {"pid": os.getpid(), "run_dir": run_dir, "phase": phase,
          "done": done, "total": total, "ok": ok, "skipped": skipped,
          "started": started or now, "updated": now,
          "elapsed": now - (started or now), "eta": eta,
          "finished": bool(finished)}
    tmp = PROGRESS_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, PROGRESS_FILE)
    except OSError:
        pass

# 预加载指数 regime，全市场共享
_IDX_REGIME_CACHE = None
# sm701 概率面板（父进程构建，initializer 注入 worker）：
# (code→行号, date→列号, prob 矩阵[代码×交易日])
_SM701_PANEL = None


def _sm701_signals(code, rows):
    """从注入的概率矩阵取该股逐日 sm701 概率并生成买卖点。"""
    if _SM701_PANEL is None or not rows:
        return []
    code_pos, date_pos, F = _SM701_PANEL
    i = code_pos.get(code)
    if i is None or F is None:
        return []
    probs = {}
    for r in rows:
        j = date_pos.get(r.get("date"))
        if j is None:
            continue
        v = F[i, j]
        if np.isfinite(v):
            probs[r["date"]] = float(v)
    return _sig_sm701_from_probs(rows, probs)


def _init_sector(cal, series, med5, l2cal, l2series, l2used,
                 sm_codes=None, sm_cal=None, sm_probs=None):
    """子进程初始化：把主进程构建的板块动量序列与 L2 行业序列注入 stock_gui 缓存，
    避免每个 worker 重复加载全A面板。v6.6.4 追加 sm701 概率矩阵（父进程
    一次性构建/实时复算，worker 只按代码×日期取值，不再重复扫预测文件）。"""
    sg._SECTOR_MOM_CACHE["data"] = (cal, series, med5)
    sg._SECTOR_MOM_CACHE["ts"] = time.time()
    sg._SECTOR_L2_CACHE["data"] = (l2cal, l2series, l2used)
    sg._SECTOR_L2_CACHE["ts"] = time.time()
    global _SM701_PANEL
    if sm_codes is not None:
        _SM701_PANEL = (
            {c: i for i, c in enumerate(sm_codes)},
            {d: j for j, d in enumerate(sm_cal or [])},
            sm_probs,
        )


def _load_index_regime():
    """加载上证指数并计算牛熊 regime（收盘 >= MA120 为牛）。"""
    global _IDX_REGIME_CACHE
    if _IDX_REGIME_CACHE is not None:
        return _IDX_REGIME_CACHE
    try:
        idx_rows = get_daily("sh000001")
    except Exception as e:
        print(f"上证指数加载失败: {e}")
        idx_rows = []
    # _regime_map 返回 {date: bool}
    _IDX_REGIME_CACHE = _regime_map(idx_rows, len(idx_rows)) if idx_rows else {}
    return _IDX_REGIME_CACHE


def load_stocks(min_bars=200, with_etf=True):
    """加载缓存中**所有对象**（个股 + ETF）逐个消融，只按最低 bar 数过滤。

    v6.1.2：不再排除 ETF；min_bars 默认 200（低于此值无法做训练/验证切分）。
    返回 [(code, rows, industry)]，industry 对 ETF 为 "ETF"（stocks 表内标注）。"""
    with db_conn() as conn:
        codes = [r[0] for r in conn.execute(
            "SELECT DISTINCT code FROM daily_bars").fetchall()]
        ind_of = {c: (i or "") for c, i in
                  conn.execute("SELECT code, industry FROM stocks").fetchall()}
    out = []
    MAXB = 1000
    for c in codes:
        if not with_etf and _is_etf(c):
            continue
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT date, open, high, low, close, vol "
                "FROM daily_bars WHERE code=? ORDER BY date DESC LIMIT ?",
                (c, MAXB)).fetchall()
        if len(rows) < min_bars:
            continue
        rows = [ {"date": d, "open": o, "high": h, "low": l,
                  "close": cl, "vol": v or 0.0}
                 for (d, o, h, l, cl, v) in reversed(rows) ]
        out.append((c, rows, ind_of.get(c, "ETF" if _is_etf(c) else "")))
    return out


def _trim_rows(rows, max_bars=1000):
    """截断到最近 max_bars 根，并过滤无效 close。"""
    rows = [r for r in rows if r.get("close") and r["close"] > 0]
    if len(rows) > max_bars:
        rows = rows[-max_bars:]
    return rows


def _pick_candidates(cands, key):
    """v6.1 多指标结合选优（训练集 Calmar/PF/胜率/年化 rank 加权）：
    稳健偏 Calmar+PF；均衡/激进偏年化+Calmar；激进=均衡选型 + 组合层
    弱市覆盖（本脚本不生成，见 backtest_strategy_portfolio.py）。
    v6.1.5 热修②：加"近端子窗一致性"，不一致回退该档「多维评分」。"""
    picked, _note = pick_ablation_consistent(
        cands, "稳健" if key == "稳健" else "激进",
        recent_of=lambda c: c.get("recent"))
    return picked


def run_ablation_for_stock(args):
    """对单只股票跑完整消融。多进程 worker。"""
    code, rows, industry = args
    regime = _load_index_regime()      # 进程内缓存，避免随任务反复 pickle
    rows = _trim_rows(rows)
    n = len(rows)
    if n < 200:
        return None
    val_n = max(200, n // 4)
    split = n - val_n

    # 预计算 ATR(14) 与多维评分指标，所有候选/档位复用（关键提速）
    atrs = _precompute_atr(rows, 0, n)
    # numpy 加速（v6.1.3）：OHLC 平行数组与日期列表只抽一次，
    # 供本对象全部候选（10 算法 × 4 档）回测复用，避免重复字典取值
    arrays = ([r.get("open") or 0.0 for r in rows],
              [r["high"] for r in rows],
              [r["low"] for r in rows],
              [r["close"] for r in rows])
    dates = [r["date"] for r in rows]

    # 各基础算法信号发生器（v6.1 增：筹码峰 / 板块轮动；v6.1.3 增：L2 同行业+行业ETF；
    # v6.2.1 研究脚本补齐 v6.1.10 的 量比 / LGBM——此前只在 GUI 消融池里）
    gens = {
        "macd": lambda: _sig_macd(rows),
        "kdj": lambda: _sig_kdj(rows),
        "rsi": lambda: _sig_rsi(rows),
        "boll": lambda: _sig_boll(rows),
        "ma_trend": lambda: _sig_ma_trend(rows),
        "l1_pattern": lambda: _sig_l1_pattern(rows),
        "l2_ind": lambda: _sig_l2_industry(rows, industry=industry),
        "chip_peak": lambda: _sig_chip_peak(rows),
        "sector_rot": lambda: _sig_sector_rot(rows, industry=industry),
        "vol_ratio": lambda: _sig_vol_ratio(rows),
        "lgbm": lambda: _sig_lgbm(rows),
        "sm701": lambda: _sm701_signals(code, rows),
        "analog": lambda: _sig_analog(rows, code),
        "ah_premium": lambda: _sig_ah_premium(rows, code),
    }

    cands = []
    for algo, gen in gens.items():
        try:
            sigs = gen()
        except Exception:
            continue
        if not sigs:
            continue
        # 描述性统计：全样本信号方向 vs 未来1/5日收益 Spearman IC（仅展示用，
        # 不参与选型——选型只看训练段，IC 含验证段属"事后描述"）
        ic1 = _signal_ic(rows, sigs, 1)[0]
        ic5 = _signal_ic(rows, sigs, 5)[0]
        for mode, rp in CFG.RISK_PARAMS.items():
            tr_tr, va_tr = [], []
            tr = _bt_events(rows, sigs, rp, 0, split, atrs=atrs,
                            trade_out=tr_tr, arrays=arrays)
            va = _bt_events(rows, sigs, rp, split, n, atrs=atrs,
                            trade_out=va_tr, arrays=arrays)
            if not tr:
                continue
            bull, bear = _bull_bear_score(rows, tr["curve"], tr["i0"], regime,
                                         dates=dates)
            train = {k: v for k, v in tr.items() if k != "curve"}
            val = ({k: v for k, v in va.items() if k != "curve"} if va else None)
            if tr_tr:
                train["pf"] = _ablation_pf(tr_tr)
            if va_tr and val is not None:
                val["pf"] = _ablation_pf(va_tr)
            # 近端门槛只用训练段末尾（split 前），不碰验证段（防验证集参与选型）
            rc = _ablation_recent(rows, sigs, rp, split, atrs, arrays=arrays)
            cands.append({
                "algo": algo,
                "mode": mode,
                "params": dict(rp),
                "label": f"{ALGO_LABEL.get(algo, algo)}·{mode}",
                "train": train,
                "val": val,
                "recent": rc,
                "ic1": ic1,
                "ic5": ic5,
                "bull": bull,
                "bear": bear,
            })

    # 多维评分 × 4 档风险（指标只算一次）
    comp_pre = _composite_precompute(rows)
    for mode, rp in CFG.RISK_PARAMS.items():
        try:
            sigs = _composite_signals(rows, rp, idx_chg_by_date=None,
                                      pre=comp_pre)
        except Exception:
            continue
        if not sigs:
            continue
        ic1 = _signal_ic(rows, sigs, 1)[0]
        ic5 = _signal_ic(rows, sigs, 5)[0]
        tr_tr, va_tr = [], []
        tr = _bt_events(rows, sigs, rp, 0, split, atrs=atrs, trade_out=tr_tr,
                        arrays=arrays)
        va = _bt_events(rows, sigs, rp, split, n, atrs=atrs, trade_out=va_tr,
                        arrays=arrays)
        if not tr:
            continue
        bull, bear = _bull_bear_score(rows, tr["curve"], tr["i0"], regime,
                                      dates=dates)
        train = {k: v for k, v in tr.items() if k != "curve"}
        val = ({k: v for k, v in va.items() if k != "curve"} if va else None)
        if tr_tr:
            train["pf"] = _ablation_pf(tr_tr)
        if va_tr and val is not None:
            val["pf"] = _ablation_pf(va_tr)
        rc = _ablation_recent(rows, sigs, rp, split, atrs, arrays=arrays)
        cands.append({
            "algo": "composite",
            "mode": mode,
            "params": dict(rp),
            "label": f"多维评分·{mode}",
            "train": train,
            "val": val,
            "recent": rc,
            "ic1": ic1,
            "ic5": ic5,
            "bull": bull,
            "bear": bear,
        })

    if not cands:
        return None

    _bal = _pick_candidates(cands, "均衡")
    out = {
        "code": code,
        "bars": n,
        "is_etf": bool(_is_etf(code)),
        "train_n": split,
        "val_n": n - split,
        "mode_candidates": {
            "稳健": _pick_candidates(cands, "稳健"),
            "均衡": _bal,
            "激进": _bal,      # 均衡选型 + 组合层弱市覆盖 = 激进（冠军）
        },
        "all_candidates": cands,
    }
    return out


def _median_or_none(vals):
    vals = [v for v in vals if v is not None and not (isinstance(v, float) and math.isnan(v))]
    return float(np.median(vals)) if vals else None


def _mean_or_none(vals):
    vals = [v for v in vals if v is not None and not (isinstance(v, float) and math.isnan(v))]
    return float(np.mean(vals)) if vals else None


def _pct_or_none(count, total):
    return round(count / total * 100, 2) if total else None


def build_summary(per_stock, coverage=None):
    """由每个对象（个股/ETF）结果构建聚合统计。"""
    total = len(per_stock)
    if total == 0:
        return {}

    modes = ["稳健", "均衡"]        # 激进=均衡+组合层弱市覆盖，不单独统计
    n_etf = sum(1 for s in per_stock if s.get("is_etf"))
    summary = {
        "total_stocks": total,
        "total_objects": total,
        "etf_count": n_etf,
        "stock_count": total - n_etf,
        "timestamp": datetime.now().isoformat(),
        "modes": {},
    }
    if coverage:
        summary["coverage"] = coverage

    for mode in modes:
        selections = [s["mode_candidates"][mode] for s in per_stock
                      if s and s["mode_candidates"].get(mode)]
        n_sel = len(selections)
        if n_sel == 0:
            summary["modes"][mode] = {"count": 0}
            continue

        # 算法分布
        algo_counts = {}
        for c in selections:
            algo_counts[c["algo"]] = algo_counts.get(c["algo"], 0) + 1

        train_ann = [c["train"]["ann"] for c in selections]
        train_mdd = [c["train"]["mdd"] for c in selections]
        train_win = [c["train"]["winrate"] for c in selections]
        train_trades = [c["train"]["trades"] for c in selections]
        val_ann = [c["val"]["ann"] for c in selections if c.get("val")]
        val_mdd = [c["val"]["mdd"] for c in selections if c.get("val")]
        val_win = [c["val"]["winrate"] for c in selections if c.get("val")]
        val_trades = [c["val"]["trades"] for c in selections if c.get("val")]
        bull = [c["bull"] for c in selections if c.get("bull") is not None]
        bear = [c["bear"] for c in selections if c.get("bear") is not None]
        ic1s = [c["ic1"] for c in selections if c.get("ic1") is not None]
        ic5s = [c["ic5"] for c in selections if c.get("ic5") is not None]

        summary["modes"][mode] = {
            "count": n_sel,
            "algo_distribution": {k: {"count": v, "pct": round(v / n_sel * 100, 2)}
                                  for k, v in algo_counts.items()},
            "train": {
                "ann_median": _median_or_none(train_ann),
                "ann_mean": _mean_or_none(train_ann),
                "mdd_median": _median_or_none(train_mdd),
                "winrate_median": _median_or_none(train_win),
                "trades_median": _median_or_none(train_trades),
            },
            "val": {
                "ann_median": _median_or_none(val_ann),
                "ann_mean": _mean_or_none(val_ann),
                "mdd_median": _median_or_none(val_mdd),
                "winrate_median": _median_or_none(val_win),
                "trades_median": _median_or_none(val_trades),
            },
            "regime": {
                "bull_ann_median": _median_or_none(bull),
                "bear_ann_median": _median_or_none(bear),
            },
            "ic": {
                "ic1_median": _median_or_none(ic1s),
                "ic5_median": _median_or_none(ic5s),
                "ic5_positive_pct": (round(sum(1 for v in ic5s if v > 0)
                                           / len(ic5s) * 100, 1)
                                     if ic5s else None),
            },
        }
    return summary


def main(limit=None, max_workers=None, tag=""):
    t0 = time.time()
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    suffix = f"_{tag}" if tag else ""
    # 统一规范：本次运行建版本化目录 research/ablation_v<版本>_<时间戳>[_tag]/
    run_dir = bt_common.new_run_dir(OUTPUT_DIR, "ablation", tag=tag,
                                    stamp=time.strftime("%Y%m%d_%H%M%S"))
    per_stock_file = os.path.join(run_dir, "per_stock.json")
    summary_file = os.path.join(run_dir, "summary.json")
    # 根目录固定名「最新副本」（硬链接，供下游脚本按旧路径读取）
    per_stock_latest = os.path.join(
        OUTPUT_DIR, f"strategy_ablation_per_stock{suffix}.json")
    summary_latest = os.path.join(
        OUTPUT_DIR, f"strategy_ablation_summary{suffix}.json")
    print(f"本次运行目录: {run_dir}")
    _write_progress(run_dir=run_dir, phase="init", total=0, started=t0)

    print("加载上证指数 regime...")
    regime = _load_index_regime()
    print(f"  regime 日期数: {len(regime)}")
    _write_progress(run_dir=run_dir, phase="load", total=0, started=t0)

    print("加载全缓存对象（个股 + ETF，逐个消融）...")
    stocks = load_stocks(min_bars=200, with_etf=True)
    # 覆盖率统计：缓存内全部对象 vs 本次纳入消融的对象
    with db_conn() as conn:
        all_objs = {c: n for c, n in conn.execute(
            "select code, count(*) from daily_bars group by code")}
    covered = {c for c, _, _ in stocks}
    miss = sorted((c, n) for c, n in all_objs.items() if c not in covered)
    if limit:
        stocks = stocks[:limit]
    n_etf = sum(1 for c, _, _ in stocks if _is_etf(c))
    print(f"  缓存对象总数 {len(all_objs)}，纳入消融 {len(stocks)}"
          f"（其中 ETF {n_etf}）；因 K线<200 未纳入 {len(miss)}")
    if miss:
        print(f"  未纳入清单（前20）: {miss[:20]}")
    _write_progress(run_dir=run_dir, phase="context", total=len(stocks),
                    started=t0)

    print("构建板块轮动序列（行业5日动量，一次构建注入子进程）...")
    try:
        cal_mom, series_mom, med_mom = sg.sector_mom_series()
        print(f"  行业数: {len(series_mom)}，交易日: {len(cal_mom)}")
    except Exception as e:
        print(f"  板块轮动序列构建失败，sector_rot 将跳过: {e}")
        cal_mom, series_mom, med_mom = [], {}, None

    print("构建 L2 行业序列（同行业 + 行业ETF，一次构建注入子进程）...")
    try:
        l2cal, l2series, l2used = sg.sector_l2_series()
        n_ind_etf = sum(1 for v in (l2used or {}).values() if v)
        print(f"  行业数: {len(l2series)}（其中 {n_ind_etf} 个行业用同名 ETF 作参照，"
              f"其余用同行业等权合成）")
    except Exception as e:
        print(f"  L2 行业序列构建失败，l2_ind 将跳过: {e}")
        l2cal, l2series, l2used = [], {}, {}

    print("构建 sm701 概率矩阵（历史落盘 + 最新交易日实时复算，一次注入子进程）...")
    try:
        sm_codes, sm_cal, _sm_C, _sm_V = sg.tier_load_panel()
        sm_F = sg.sm701_score_matrix(progress=print)
        n_cov = int(np.isfinite(sm_F).any(axis=1).sum())
        print(f"  sm701 覆盖 {n_cov}/{len(sm_codes)} 个标的，"
              f"日期 {sm_cal[0]} ~ {sm_cal[-1]}")
    except Exception as e:
        print(f"  sm701 概率矩阵构建失败，sm701 候选将跳过: {e}")
        sm_codes, sm_cal, sm_F = [], [], None

    if max_workers is None:
        max_workers = max(1, min(os.cpu_count() or 4, 16))

    print(f"开始消融（workers={max_workers}，多指标结合：L2同行业+行业ETF/筹码峰/板块轮动，"
          f"numpy 加速回测），每个对象逐个产生三档策略...")
    per_stock = []
    done = 0
    skipped = 0
    skipped_codes = []          # (code, 原因)，确保「所有对象逐个消融」可核验

    args_list = [(code, rows, ind) for code, rows, ind in stocks]
    # v6.1.8 P1：改用 chunksize 批量提交（map 风格），与 perstock 同思路；
    # 8w×200 只测试每只 ~0.5s，chunksize=20 → 10 chunk/worker，IPC 开销明显下降。
    chunksize = max(5, min(40, len(args_list) // max(1, max_workers * 4) + 1))
    _last_prog = [0.0]

    def _tick_prog(phase="ablate"):
        """限频（≥2s）写进度快照，供 GUI/进度看板实时查询。"""
        now = time.time()
        if now - _last_prog[0] < 2.0:
            return
        _last_prog[0] = now
        el = now - t0
        rate = done / el if el > 0 else 0
        eta = ((len(stocks) - done) / rate) if rate > 0 else None
        _write_progress(run_dir=run_dir, phase=phase, done=done,
                        total=len(stocks), ok=len(per_stock),
                        skipped=skipped, started=t0, eta=eta)

    with ProcessPoolExecutor(
            max_workers=max_workers, initializer=_init_sector,
            initargs=(cal_mom, series_mom, med_mom, l2cal, l2series,
                      l2used, sm_codes, sm_cal, sm_F)) as exe:
        for res in exe.map(run_ablation_for_stock, args_list,
                           chunksize=chunksize):
            done += 1
            if res is None:
                skipped += 1
                if done % 500 == 0:
                    print(f"[{done}/{len(stocks)}] 无有效候选...")
                _tick_prog()
                continue
            per_stock.append(res)
            if done % 500 == 0:
                print(f"[{done}/{len(stocks)}] 完成，累计有效 {len(per_stock)}")
            _tick_prog()

    _write_progress(run_dir=run_dir, phase="write", done=done,
                    total=len(stocks), ok=len(per_stock), skipped=skipped,
                    started=t0)
    n_etf_done = sum(1 for s in per_stock if s.get("is_etf"))
    print(f"\n消融完成: 总对象 {done}, 有效 {len(per_stock)}"
          f"（ETF {n_etf_done}）, 跳过 {skipped}, 耗时 {time.time()-t0:.0f}s")
    coverage = {
        "cache_objects": len(all_objs),
        "included": len(args_list),
        "ablated": len(per_stock),
        "skipped": len(skipped_codes),
        "skipped_detail": skipped_codes,
        "etf_cache": sum(1 for c in all_objs if _is_etf(c)),
        "etf_included": n_etf,
        "etf_ablated": n_etf_done,
        "excluded_by_bars": miss,
    }

    # 第一层输出：每只股票
    print(f"写入 {per_stock_file} ...")
    with open(per_stock_file, "w", encoding="utf-8") as f:
        json.dump(per_stock, f, ensure_ascii=False, indent=1)

    # 第二层输出：聚合统计
    print(f"构建并写入 {summary_file} ...")
    summary = build_summary(per_stock, coverage=coverage)
    with open(summary_file, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    # 元数据 + 根目录最新副本（统一规范）
    bt_common.write_run_meta(
        run_dir, argv=sys.argv, elapsed=time.time() - t0,
        objects=len(per_stock), included=len(args_list),
        skipped=len(skipped_codes), limit=limit, workers=max_workers,
        tag=tag or None, coverage=coverage)
    bt_common.link_latest(per_stock_file, per_stock_latest)
    bt_common.link_latest(summary_file, summary_latest)
    print(f"根目录最新副本: {per_stock_latest} / {summary_latest}")

    # 控制台摘要
    print("\n=== 覆盖率 ===")
    print(f"  缓存对象 {coverage['cache_objects']}（ETF {coverage['etf_cache']}）"
          f" → 纳入 {coverage['included']}（ETF {coverage['etf_included']}）"
          f" → 有效消融 {coverage['ablated']}（ETF {coverage['etf_ablated']}）"
          f"，跳过 {coverage['skipped']}"
          f"，K线不足排除 {len(coverage['excluded_by_bars'])}")
    print("\n=== 聚合摘要 ===")
    for mode, data in summary.get("modes", {}).items():
        print(f"\n【{mode}】选中 {data['count']} 只")
        print(f"  算法分布: {data.get('algo_distribution', {})}")
        t = data.get("train", {})
        v = data.get("val", {})
        ic = data.get("ic", {})
        print(f"  训练集: 年化中位={t.get('ann_median'):.1%} 回撤中位={t.get('mdd_median'):.1%} 胜率中位={t.get('winrate_median'):.1%} 交易中位={t.get('trades_median')}")
        print(f"  验证集: 年化中位={v.get('ann_median'):.1%} 回撤中位={v.get('mdd_median'):.1%} 胜率中位={v.get('winrate_median'):.1%} 交易中位={v.get('trades_median')}")
        ic1m, ic5m = ic.get("ic1_median"), ic.get("ic5_median")
        print(f"  IC中位: IC1={ic1m if ic1m is None else f'{ic1m:+.3f}'} "
              f"IC5={ic5m if ic5m is None else f'{ic5m:+.3f}'} "
              f"(IC5为正占比 {ic.get('ic5_positive_pct')}%)")

    print(f"\n全部完成，总耗时 {time.time()-t0:.0f}s")
    _write_progress(run_dir=run_dir, phase="done", done=done,
                    total=len(stocks), ok=len(per_stock), skipped=skipped,
                    started=t0, finished=True)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 只股票（测试用）")
    # v6.1.8 P1：默认提到 16（实测 16 worker 对 ~7000 只约 280s，比 8w 509s 节省 45%）；
    # 仍受 os.cpu_count 限制。oversubscription 在 Linux 上 OS 调度无显著损耗。
    parser.add_argument("--workers", type=int, default=0,
                        help="并行进程数（0=自动取 min(16, cpu)；>16 多为浪费）")
    parser.add_argument("--tag", default="", help="产物后缀（默认覆盖正式文件）")
    args = parser.parse_args()
    w = args.workers or max(1, min(os.cpu_count() or 8, 16))
    main(limit=args.limit, max_workers=w, tag=args.tag)
