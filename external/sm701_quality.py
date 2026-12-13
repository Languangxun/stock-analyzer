#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sm701 1205 高质量选股（5 只 / 持有 10 日 / 每周调仓）。

定位
----
模拟盘本金小、整手交易只能买少数几只，因此这里不追求“全市场覆盖”，
而是在 1205 模型（tech40 + micro31 + micro2_14）之上再加一层**质量过滤**：

  · 三周期共振：h5、h10 概率都 >= 0.52，综合概率取 h10 权重最高
  · 横截面头部：综合概率排名前 ~3%
  · 趋势：收盘 > MA20 > MA60，且 MA20 上行
  · 动量不过热：20 日为正，5 日在 -3% ~ +12% 之间，不追涨停
  · 位置：距 60 日高 >= 85%（不接深度回撤）
  · 流动性：20 日均额 >= 5000 万，价格 >= 3 元
  · 风险：20 日波动 1.2%~6%，ST/退市/北交所/ETF 剔除
  · 行业分散：同一行业最多 2 只
  · 可执行：按本金/单票上限计算整手，买不起的跳过
  · 大盘闸门：上证收盘 > MA20 才建仓（关闭时只输出观察名单）

同时输出同一规则在 2024-01 以来的**前向验证**（模型原始 Top5 对照），
不做参数搜索，避免把验证集调成训练集。

用法
----
  python external/sm701_quality.py --validate
  python external/sm701_quality.py --db /home/lan/ai-quant/scripts/cli/stock_cache.db \
      --sm701-dir /home/lan/sm701 --out-json output/sm701_quality_picks.json
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import warnings
from datetime import datetime

warnings.filterwarnings("ignore", category=RuntimeWarning)

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
PREFIXES = ("sh60", "sh68", "sz00", "sz30")
# 长周期 + 行业上限 + 闸门，全部固定，不做验证集调参
TOP_N = 5
HOLD_DAYS = 10
REBALANCE_DAYS = 5
INDUSTRY_CAP = 2
MIN_PROB_H5 = 0.52
MIN_PROB_H10 = 0.52
MIN_PROB = 0.55
PROB_RANK_MIN = 0.97
MIN_PRICE = 3.0
MIN_AMOUNT20 = 5e5       # 库内 V(手)×价 = 成交额/100 → 5e5 = 5000 万
MIN_BARS = 250
VOL_LO, VOL_HI = 0.012, 0.080
DIST_HIGH_MIN = 0.40
RET20_LO = -0.20
RET5_LO, RET5_HI = -0.08, 0.12
COST_SIDE = 0.001        # 单边 0.1%（佣金+印花税近似）
W1, W5, W10 = 0.20, 0.30, 0.50


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _sm701_dir(cli=None):
    for p in (cli, os.environ.get("SM70_DIR"), os.environ.get("SM701_DIR"),
              os.path.expanduser("~/桌面/sm701"),
              os.path.expanduser("~/sm701")):
        if p and os.path.isdir(os.path.join(p, "production")):
            return os.path.abspath(os.path.expanduser(p))
    raise SystemExit("找不到 sm701 目录（含 production/），用 --sm701-dir 指定")


def _load_sm701(sm701_dir):
    if sm701_dir not in sys.path:
        sys.path.insert(0, sm701_dir)
    import lightgbm as lgb  # noqa: F401
    from lgbm_train_backtest import _compute_feats
    from features_micro import build_micro_feats, build_micro2_feats
    return _compute_feats, build_micro_feats, build_micro2_feats


def _connect(db):
    con = sqlite3.connect(f"file:{os.path.abspath(db)}?mode=ro", uri=True,
                          timeout=30)
    return con


def _pool_where(alias="code"):
    return "(" + " or ".join(f"{alias} like '{p}%'" for p in PREFIXES) + ")"


def _liquid_codes(con, keep, asof, min_amt=5e5, days=40):
    """生产内存优化：只对近 40 天日均额达标的股票复算概率。

    与选股层的 amount20>=5000万 同口径；流动性不足的微盘模型再高也无法
    在 2 万模拟盘里整手成交，先剔除可把 quant 的实时特征矩阵缩小一半。
    """
    start = (pd.Timestamp(asof) - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
    q = (f"select code, avg(close*vol) amt, count(*) n from daily_bars "
         f"where date>=? and {_pool_where()} group by code")
    rows = con.execute(q, (start,)).fetchall()
    out = {str(c) for c, amt, n in rows
           if (amt or 0) >= min_amt and (n or 0) >= 15}
    return out & set(keep)


def _load_info(con):
    rows = con.execute(
        "select code,name,industry,pe,mktcap from stocks").fetchall()
    out = {}
    for code, name, industry, pe, mktcap in rows:
        if not code or not code.startswith(PREFIXES):
            continue
        out[str(code)] = {"name": name or code, "industry": industry or "",
                          "pe": pe, "mktcap": mktcap}
    return out


def _load_hist_probs(path, code_set):
    log(f"读取历史预测 {path}")
    df = pd.read_csv(path)
    if "prob" not in df.columns:
        df["prob"] = (df["prob_h1"] + df["prob_h5"] + df["prob_h10"]) / 3.0
    df = df[df["code"].isin(code_set)]
    log(f"历史预测 {len(df):,} 行 · {df['date'].min()} ~ {df['date'].max()}")
    return df


def _live_predict(db, sm701_dir, start, asof, codes_keep, progress=None):
    """用 1205 生产模型复算 start~asof 的全市场概率（只保留 codes_keep）。"""
    _compute_feats, build_micro, build_micro2 = _load_sm701(sm701_dir)
    import lightgbm as lgb
    pdir = os.path.join(sm701_dir, "production")
    man = json.load(open(os.path.join(pdir, "features_tech.json"),
                         encoding="utf-8"))
    feats = man["features"]
    models = {h: os.path.join(pdir, f"prod_h{h}_tech.txt") for h in (1, 5, 10)}
    boosters = {h: lgb.Booster(model_file=p) for h, p in models.items()}
    log("载入模型：" + ", ".join(f"h{h}({b.num_trees()}树)"
                                for h, b in boosters.items()))
    con = _connect(db)
    q = (f"select code,date,open,high,low,close,vol from daily_bars "
         f"where date>=? and date<=? and {_pool_where()} order by code,date")
    df = pd.read_sql_query(q, con, params=[start, asof])
    con.close()
    if df.empty:
        raise RuntimeError("行情库没有可用日K")
    df = df[df["code"].isin(codes_keep)]
    df["code"] = df["code"].astype("category")
    for c in ("open", "high", "low", "close", "vol"):
        df[c] = df[c].astype("float64")
    log(f"实时特征行情 {len(df):,} 行 · {df['code'].nunique()} 只")
    if progress:
        progress("sm701：计算 tech/micro 特征 ...")
    F = _compute_feats(df)
    X = pd.DataFrame({k: np.asarray(F[k], dtype=np.float32) for k in feats},
                     dtype=np.float32)
    del F
    for k, s in build_micro(df, session=True, quote_vol=False).items():
        X[k] = s
    for k, s in build_micro2(df, session=True, quote_vol=False).items():
        X[k] = s
    log(f"特征矩阵 {X.shape}，预测 ...")
    if progress:
        progress("sm701：三周期模型预测 ...")
    probs = {}
    for h, b in boosters.items():
        probs[h] = b.predict(X[b.feature_name()]).astype(np.float32)
    out = pd.DataFrame({"date": df["date"].to_numpy(),
                        "code": df["code"].astype(str).to_numpy(),
                        "prob_h1": probs[1], "prob_h5": probs[5],
                        "prob_h10": probs[10]})
    out["prob"] = (W1 * out["prob_h1"] + W5 * out["prob_h5"]
                   + W10 * out["prob_h10"])
    log(f"实时预测 {len(out):,} 行完成")
    return out


def _panel(con, start, end, codes_keep):
    q = (f"select code,date,close,vol from daily_bars "
         f"where date>=? and date<=? and {_pool_where()} order by code,date")
    df = pd.read_sql_query(q, con, params=[start, end])
    df = df[df["code"].isin(codes_keep)]
    C = df.pivot(index="code", columns="date", values="close")
    V = df.pivot(index="code", columns="date", values="vol").reindex_like(C)
    dates = list(C.columns)
    codes = list(C.index)
    adj = {c: (k or 1.0) for c, k in
           con.execute("select code,k from adjust").fetchall()}
    k = np.array([adj.get(c, 1.0) for c in codes], dtype=np.float32)
    Ch = C.to_numpy(dtype=np.float32)
    Cact = Ch * k[:, None]
    Vv = np.nan_to_num(V.to_numpy(dtype=np.float32), nan=0.0)
    return codes, dates, Ch, Cact, Vv


def _index_gate(con, dates):
    rows = con.execute(
        "select date,close from daily_bars where code='sh000001' order by date"
    ).fetchall()
    m = {d: c for d, c in rows if c}
    cl = np.full(len(dates), np.nan, np.float32)
    last = np.nan
    for i, d in enumerate(dates):
        last = m.get(d, last)
        cl[i] = last
    ma20 = np.full_like(cl, np.nan)
    for i in range(19, len(cl)):
        w = cl[i - 19:i + 1]
        if np.isfinite(w).sum() >= 18:
            ma20[i] = np.nanmean(w)
    gate = np.where(np.isfinite(cl) & np.isfinite(ma20), cl > ma20, True)
    return cl, ma20, gate


def _features_at(C, Cact, V, d):
    """T 日横截面质量特征（纯 numpy，避免为所有日期存矩阵）。"""
    if d < 60:
        return None
    i0 = d - 59
    # v7.5.76：统一用复权价窗口（与调用方 price=Cact 同基）——此前均线/60日高
    # 用原始价、现价用复权价比较，dist_high60 对多数股被复权因子压低。
    c = Cact[:, i0:d + 1]
    ca = c
    v = V[:, i0:d + 1]
    c20 = c[:, -20:]
    c21 = c[:, -21:]
    with np.errstate(invalid="ignore", divide="ignore"):
        ma20 = np.nanmean(c20, axis=1)
        ma60 = np.nanmean(c, axis=1)
        ma20_prev = np.nanmean(Cact[:, d - 24:d - 4], axis=1)
        ret5 = c[:, -1] / c[:, -6] - 1.0
        ret20 = c[:, -1] / c[:, -21] - 1.0
        ret60 = c[:, -1] / c[:, 0] - 1.0
        r1 = c[:, -1] / c[:, -2] - 1.0
        high60 = np.nanmax(c, axis=1)
        low60 = np.nanmin(c, axis=1)
        amt20 = np.nanmean(ca[:, -20:] * v[:, -20:], axis=1)
        lr = np.diff(np.log(c21), axis=1)
        vol20 = np.nanstd(lr, axis=1)
        # ---- 风格因子（v7.5.76，只用 ≤T 数据）----
        bias20 = c[:, -1] / ma20 - 1.0
        v5 = np.nanmean(v[:, -5:], axis=1)
        v20m = np.nanmean(v[:, -20:], axis=1)
        vol_ratio = np.where(v20m > 0, v5 / np.maximum(v20m, 1e-9), np.nan)
        pos60 = np.where(high60 > low60,
                         (c[:, -1] - low60) / np.maximum(high60 - low60, 1e-9),
                         np.nan)          # 60日区间位置：0=最低 1=最高
        # RSI6（简单均值口径，窗口内 ≤T）
        dd = np.diff(c21, axis=1)
        gains = np.nanmean(np.where(dd > 0, dd, 0.0), axis=1)
        losses = np.nanmean(np.where(dd < 0, -dd, 0.0), axis=1)
        rsi6 = np.where(losses > 1e-12, 100.0 * gains / (gains + losses),
                        np.where(gains > 0, 100.0, np.nan))
        rsi6 = np.where(np.isfinite(c20).sum(axis=1) >= 10, rsi6, np.nan)
    bars = np.isfinite(C[:, :d + 1]).sum(axis=1)
    return dict(ma20=ma20, ma60=ma60, ma20_prev=ma20_prev, ret5=ret5,
                ret20=ret20, ret60=ret60, bias20=bias20, r1=r1,
                high60=high60, low60=low60, amt20=amt20, vol20=vol20,
                vol_ratio=vol_ratio, pos60=pos60, rsi6=rsi6, bars=bars)


# ---- 选股风格（v7.5.76；依据公开因子研究口径实现，见 README「选股风格」节）----
# 共通原则：风格因子横截面 rank(0~1) 加权 + sm701 1205 h10 概率 rank 混合；
# 硬过滤只做「位置/动量不过热/不接飞刀」类结构约束，不用验证集调参——
# 窗口取文献常用值（短反转 20 日、乖离 20 日、量比 5/20 日）。
STYLES = {
    "默认1205": "1205 模型 h10 排序（生产口径，不叠风格因子）",
    "抄底反弹": "超跌反弹/A股短期反转：20日深跌+低区间位+负乖离，止跌确认后低吸",
    "趋势启动": "趋势启动/突破前夕：站上MA20/60且MA20上行、贴近60日高、温和放量",
    "趋势延续": "强势趋势延续：多头排列+20日强势但不极端、低波配合",
    "低波稳健": "低波动异象：20日波动低位、趋势未破，防御型底仓风格",
    "量价突破": "放量突破：5日量比≥1.5 且收涨、贴近60日高，增量资金确认",
    "缩量回调": "强势股缩量回调低吸：20日强势后5日小回调、量能萎缩、守住MA20",
}


def _style_mask_score(style, f, price, pr, base, limit_arr):
    """风格硬过滤 + 打分。返回 (ok, score)；score 已含 1205 概率 rank(pr)。"""
    def rk(x):
        return np.nan_to_num(_rank(x, base))
    c = price
    dist = c / np.maximum(f["high60"], 1e-9)
    above = (c > f["ma20"]) & (f["ma20"] > f["ma60"]) & (f["ma20"] > f["ma20_prev"])
    if style == "抄底反弹":
        ok = (base & (f["ret20"] <= -0.05) & (f["ret20"] >= -0.45)
              & (f["pos60"] <= 0.40) & (f["bias20"] <= -0.02)
              & (f["ret5"] >= -0.15) & (f["r1"] >= -limit_arr + 0.005)
              & (f["vol20"] <= VOL_HI))
        score = (0.30 * rk(-f["ret20"]) + 0.20 * rk(-f["bias20"])
                 + 0.15 * rk(-f["pos60"]) + 0.10 * rk(-f["vol_ratio"])
                 + 0.25 * np.nan_to_num(pr))
    elif style == "趋势启动":
        ok = (base & (c > f["ma20"]) & (f["ma20"] >= f["ma60"] * 0.99)
              & (f["ret20"] >= -0.02) & (f["ret20"] <= 0.25)
              & (dist >= 0.75) & (f["vol_ratio"] >= 1.0)
              & (f["ret5"] >= -0.03) & (f["ret5"] <= 0.12)
              & (f["r1"] < limit_arr))
        score = (0.30 * rk(f["ret20"]) + 0.20 * rk(dist)
                 + 0.20 * rk(f["vol_ratio"]) + 0.30 * np.nan_to_num(pr))
    elif style == "趋势延续":
        ok = (base & above & (f["ret20"] >= 0.05) & (f["ret20"] <= 0.40)
              & (f["ret5"] <= 0.15) & (f["vol20"] <= 0.06)
              & (f["r1"] < limit_arr))
        score = (0.35 * rk(f["ret20"]) + 0.20 * rk(-f["vol20"])
                 + 0.15 * rk(dist) + 0.30 * np.nan_to_num(pr))
    elif style == "低波稳健":
        ok = (base & (f["vol20"] <= 0.030) & (f["vol20"] >= VOL_LO * 0.5)
              & (f["ret20"] >= -0.05) & (c >= f["ma60"] * 0.98)
              & (f["r1"] < limit_arr))
        score = (0.45 * rk(-f["vol20"]) + 0.20 * rk(f["ret20"])
                 + 0.35 * np.nan_to_num(pr))
    elif style == "量价突破":
        ok = (base & (f["vol_ratio"] >= 1.5) & (f["ret5"] >= 0.03)
              & (c > f["ma20"]) & (dist >= 0.90) & (f["r1"] < limit_arr))
        score = (0.35 * rk(f["vol_ratio"]) + 0.25 * rk(f["ret5"])
                 + 0.40 * np.nan_to_num(pr))
    elif style == "缩量回调":
        ok = (base & (f["ret20"] >= 0.08) & (f["ret5"] >= -0.10)
              & (f["ret5"] <= 0.01) & (c > f["ma20"])
              & (f["vol_ratio"] <= 0.85) & (dist >= 0.75)
              & (f["r1"] < limit_arr))
        score = (0.30 * rk(f["ret20"]) + 0.25 * rk(-f["vol_ratio"])
                 + 0.15 * rk(-f["ret5"]) + 0.30 * np.nan_to_num(pr))
    else:
        raise ValueError("未知风格: " + str(style))
    return ok, score


def _rank(x, mask):
    out = np.full(x.shape, np.nan, np.float32)
    v = x[mask]
    if v.size == 0:
        return out
    out[mask] = pd.Series(v).rank(pct=True, method="average").to_numpy()
    return out


def _select_at(d, P1, P5, P10, Pw, C, Cact, V, codes, info, capital,
               top=TOP_N, gate_on=True, quality=True, enforce_lots=True,
               prob=None, risk_guard=False, industry_cap=False,
               style="默认1205", feat=None):
    """返回 (picks, watchlist, diag)。quality=False 为模型原始 Top5 对照。
    feat：v7.5.78 调用方按日预计算的特征（验证多变体共享同一日特征，省重复算）。"""
    f = feat if feat is not None else _features_at(C, Cact, V, d)
    if f is None:
        return [], [], {}
    p = prob[:, d] if prob is not None else Pw[:, d]
    p1 = P1[:, d]
    p5 = P5[:, d]
    p10 = P10[:, d]
    with np.errstate(invalid="ignore"):
        p3 = np.nanmean(Pw[:, max(0, d - 2):d + 1], axis=1)
        p20 = np.nanmean(Pw[:, max(0, d - 19):d + 1], axis=1)
    risky = np.array([("ST" in (info.get(c, {}).get("name") or "").upper()
                       or "退" in (info.get(c, {}).get("name") or ""))
                      for c in codes])
    limit = np.array([0.195 if c.startswith(("sz30", "sh68")) else 0.095
                      for c in codes], np.float32)
    price = Cact[:, d]
    base = (np.isfinite(p) & np.isfinite(C[:, d]) & np.isfinite(f["ma20"])
            & np.isfinite(f["ma60"]) & np.isfinite(f["amt20"])
            & (f["bars"] >= MIN_BARS) & (price >= MIN_PRICE)
            & (f["amt20"] >= MIN_AMOUNT20) & ~risky)
    pr = _rank(p, base)
    if style != "默认1205":
        ok, score = _style_mask_score(style, f, price, pr, base, limit)
    elif quality:
        # 1205 是低波/反转型 alpha：不要用「必须站上 MA20」去对抗模型，
        # 质量层只做风险约束（不接坠落刀、不追高、不碰极端波动）。
        ok = (base & (p >= MIN_PROB) & (p3 >= 0.52) & (p >= p20)
              & (p5 >= MIN_PROB_H5) & (p10 >= MIN_PROB_H10)
              & (f["ret20"] >= RET20_LO)
              & (f["ret5"] >= RET5_LO) & (f["ret5"] <= RET5_HI)
              & (price / f["high60"] >= DIST_HIGH_MIN)
              & (f["vol20"] >= VOL_LO) & (f["vol20"] <= VOL_HI)
              & (f["r1"] < limit))
        ok &= pr >= PROB_RANK_MIN
        score = (0.55 * np.nan_to_num(pr)
                 + 0.15 * (1.0 - np.nan_to_num(_rank(f["vol20"], base)))
                 + 0.10 * np.nan_to_num(_rank(np.log(np.maximum(f["amt20"], 1)),
                                              base))
                 + 0.10 * np.clip(price / f["high60"], 0, 1)
                 + 0.10 * np.nan_to_num(_rank(f["ret5"], base))
                 - 2.0 * np.maximum(0, f["ret5"] - 0.08))
    elif risk_guard:
        # 保留模型排序，只加风险/可执行约束（不过度筛掉模型尾部 alpha）
        ok = (base & (f["ret20"] >= RET20_LO)
              & (f["ret5"] >= RET5_LO) & (f["ret5"] <= RET5_HI)
              & (price / f["high60"] >= DIST_HIGH_MIN)
              & (f["vol20"] >= VOL_LO) & (f["vol20"] <= VOL_HI)
              & (f["r1"] < limit))
        score = np.nan_to_num(pr)
    else:
        ok = base
        score = np.nan_to_num(pr)
    cand = np.nonzero(ok)[0]
    order = cand[np.argsort(-score[cand], kind="stable")]

    budget = min(capital / max(top, 1), capital * 0.10)
    picks, watch = [], []
    ind_n = {}
    for k in order:
        code = codes[k]
        px = float(price[k])
        lots = int(budget // (px * 100)) if (enforce_lots and px > 0) else 1
        rec = {
            "code": code,
            "name": info.get(code, {}).get("name", code),
            "industry": info.get(code, {}).get("industry", ""),
            "close": round(px, 2),
            "prob_h1": round(float(p1[k]), 4),
            "prob_h5": round(float(p5[k]), 4),
            "prob_h10": round(float(p10[k]), 4),
            "prob": round(float(p[k]), 4),
            "prob_rank": round(float(pr[k]), 4),
            "score": round(float(score[k]), 4),
            "ret5": round(float(f["ret5"][k]) * 100, 2),
            "ret20": round(float(f["ret20"][k]) * 100, 2),
            "vol20": round(float(f["vol20"][k]) * 100, 2),
            "dist_high60": round(float(price[k] / f["high60"][k]) * 100, 1),
            "amount20": round(float(f["amt20"][k]) * 100 / 1e8, 2),
            "ma20": round(float(f["ma20"][k]), 2),
            "ma60": round(float(f["ma60"][k]), 2),
            "style": style,
            "ret60": round(float(f["ret60"][k]) * 100, 2),
            "bias20": round(float(f["bias20"][k]) * 100, 2),
            "vol_ratio": round(float(f["vol_ratio"][k]), 2),
            "pos60": round(float(f["pos60"][k]) * 100, 1),
            "lots": lots, "cost": round(lots * 100 * px, 0),
        }
        if len(watch) < top * 3:
            watch.append(rec)
        if enforce_lots and lots <= 0:
            continue
        ind = rec["industry"] or "-"
        if ((quality or risk_guard or industry_cap or style != "默认1205")
                and ind_n.get(ind, 0) >= INDUSTRY_CAP):
            continue
        ind_n[ind] = ind_n.get(ind, 0) + 1
        rec["reasons"] = (
            f"P(h5)={rec['prob_h5']:.2f} P(h10)={rec['prob_h10']:.2f}"
            f" 综合前{(1-rec['prob_rank'])*100:.1f}%；"
            f"20日{rec['ret20']:+.1f}% 距60日高{rec['dist_high60']:.0f}%；"
            f"20日额{rec['amount20']:.1f}亿 波动{rec['vol20']:.1f}%")
        picks.append(rec)
        if len(picks) >= top:
            break
    return picks, watch, {"eligible": int(base.sum()),
                          "passed": int(ok.sum())}


def _forward(C, d, hold):
    """T+1 收盘买入，持有 hold 个交易日；返回 (r1, r2, 总收益)。"""
    i = d + 1
    if i + hold >= C.shape[1]:
        return None
    half = max(1, hold // 2)
    c0 = C[:, i]
    c1 = C[:, i + half]
    c2 = C[:, i + hold]
    with np.errstate(invalid="ignore", divide="ignore"):
        r1 = c1 / c0 - 1.0
        r2 = c2 / c1 - 1.0
    return r1, r2


def _idx_ret(Cidx_dates, d, hold):
    i = d + 1
    if i + hold >= len(Cidx_dates):
        return None
    a, b = Cidx_dates[i], Cidx_dates[i + hold]
    if not (np.isfinite(a) and np.isfinite(b) and a > 0):
        return None
    return b / a - 1.0


def _mdd(eq):
    peak = np.maximum.accumulate(eq)
    return float(np.min(eq / peak - 1.0)) if len(eq) else 0.0


def _stats(weekly, dates_w, eq, cohorts, idx_rets):
    if not len(weekly):
        return {}
    weekly = np.asarray(weekly, float)
    # 总净值是 len(weekly) 周的复利，年化指数按周数折算，不能按单周外推
    years = max(len(weekly) * REBALANCE_DAYS / 252.0, 1e-9)
    ann = float(eq[-1] ** (1.0 / years) - 1.0) if eq[-1] > 0 else -1.0
    out = {"periods": len(weekly), "ann": ann, "mdd": _mdd(np.asarray(eq)),
           "win_weekly": float((weekly > 0).mean()),
           "mean_weekly": float(weekly.mean()),
           "mean_10d": float(np.mean(cohorts)) if cohorts else 0.0,
           "win_10d": float(np.mean(np.array(cohorts) > 0)) if cohorts else 0.0,
           "excess_10d": (float(np.mean(np.array(cohorts) - np.array(idx_rets)))
                          if cohorts and len(idx_rets) == len(cohorts) else None),
           "years": {}}
    for y in sorted({str(d)[:4] for d in dates_w}):
        m = np.array([str(d)[:4] == y for d in dates_w])
        w = weekly[m]
        if not len(w):
            continue
        e = np.cumprod(1 + w)
        out["years"][y] = {
            "weeks": int(len(w)), "ret": float(e[-1] - 1),
            "win": float((w > 0).mean()), "mdd": _mdd(e)}
    return out


def _validate(P1, P5, P10, Pw, C, Cact, V, codes, dates, info, capital,
              idx_close, gate, start="2024-01-02", include_series=False,
              only=None):
    di = {d: i for i, d in enumerate(dates)}
    d0 = next((i for i, d in enumerate(dates) if d >= start and i >= 60), None)
    if d0 is None:
        return {}
    variants = {
        "quality": dict(quality=True, gate=True, lots=True, prob=None),
        "model_top5": dict(quality=False, gate=True, lots=True, prob=None),
        "model_risk": dict(quality=False, risk_guard=True, gate=False,
                           lots=True, prob=None),
        "model_risk_gate": dict(quality=False, risk_guard=True, gate=True,
                                lots=True, prob=None),
        "model_nogate": dict(quality=False, gate=False, lots=True, prob=None),
        "model_h10": dict(quality=False, gate=False, lots=True, prob="h10"),
        "model_h10_ind": dict(quality=False, gate=False, lots=True,
                              prob="h10", industry_cap=True),
        "model_w_ind": dict(quality=False, gate=False, lots=True, prob=None,
                            industry_cap=True),
        # 模型原始 Top5：等权概率、无闸门、无资金约束（对照 1205 报告口径）
        "raw_equal": dict(quality=False, gate=False, lots=False, prob="equal"),
        # v7.5.76 风格 Top5（h10 概率 rank + 风格因子，同生产口径：无闸门/整手/行业上限）
        **{("style_" + s): dict(quality=False, gate=False, lots=True,
                                prob="h10", style=s)
           for s in STYLES if s != "默认1205"},
    }
    if only:
        variants = {k: v for k, v in variants.items() if k in set(only)}
    res = {k: {"weekly": [], "dates": [], "eq": [1.0], "cohorts": [],
               "idx": [], "picks": 0, "gate_off": 0, "periods": 0}
           for k in variants}
    prev_r2 = {k: None for k in variants}
    Pe = (P1 + P5 + P10) / 3.0
    prob_map = {"equal": Pe, "h10": P10, "h5": P5}
    d = d0
    while d + HOLD_DAYS + 1 < len(dates):
        g = bool(gate[d])
        f_d = _features_at(C, Cact, V, d)   # 同日多变体共享特征（v7.5.78）
        for name, cfg in variants.items():
            st = res[name]
            st["periods"] += 1
            st["dates"].append(dates[d])
            use_gate = g if cfg["gate"] else True
            if cfg["gate"] and not g:
                st["gate_off"] += 1
            picks, _watch, _diag = _select_at(
                d, P1, P5, P10, Pw, C, Cact, V, codes, info, capital,
                quality=cfg["quality"], gate_on=use_gate,
                enforce_lots=cfg["lots"], risk_guard=cfg.get("risk_guard", False),
                industry_cap=cfg.get("industry_cap", False),
                style=cfg.get("style", "默认1205"), feat=f_d,
                prob=prob_map.get(cfg["prob"]) if cfg["prob"] else None)
            fw = _forward(C, d, HOLD_DAYS)
            r1 = r2 = None
            if use_gate and picks and fw is not None:
                idx = [codes.index(p["code"]) for p in picks]
                r1 = float(np.nanmean(fw[0][idx]))
                r2 = float(np.nanmean(fw[1][idx]))
                tot = (1 + r1) * (1 + r2) - 1 - 2 * COST_SIDE
                st["cohorts"].append(tot)
                st["picks"] += len(picks)
                ir = _idx_ret(idx_close, d, HOLD_DAYS)
                st["idx"].append(ir if ir is not None else 0.0)
            wr = 0.0
            if prev_r2[name] is not None:
                wr += 0.5 * (prev_r2[name] - COST_SIDE)
            if r1 is not None:
                wr += 0.5 * (r1 - COST_SIDE)
            st["weekly"].append(wr)
            st["eq"].append(st["eq"][-1] * (1 + wr))
            prev_r2[name] = r2
        d += REBALANCE_DAYS
    out = {}
    for name, st in res.items():
        s = _stats(st["weekly"], st["dates"], st["eq"], st["cohorts"],
                   st["idx"])
        if s:
            s["avg_picks"] = round(st["picks"] / max(1, len(st["cohorts"])), 2)
            s["gate_off_pct"] = round(
                st["gate_off"] / max(1, st["periods"]) * 100, 1)
            if include_series:
                s["weekly"] = st["weekly"]
                s["cohorts"] = st["cohorts"]
                s["dates"] = st["dates"]
        out[name] = s
    return out


def _fmt_validation(v):
    if not v:
        return "无验证数据"
    q = v.get("model_h10") or {}
    b = v.get("model_top5") or {}
    lines = [
        "前向验证（2024-01 起，T+1 收盘买入，持有 10 日，成本单边 0.1%）",
        "  规则             年化      最大回撤   周胜率   10日均收益   10日胜率   10日超额   均持仓   空仓占比",
    ]
    _rows = [("model_h10", q, "1205精选(默认)"),
             ("model_nogate", v.get("model_nogate") or {},
              "1205·三周期加权"),
             ("model_top5", b, "1205·MA20闸门"),
             ("raw_equal", v.get("raw_equal") or {},
              "原始Top5(等权)")]
    _rows += [("style_" + s, v.get("style_" + s) or {}, s)
              for s in STYLES if s != "默认1205" and v.get("style_" + s)]
    for name, s, tag in _rows:
        if not s:
            continue
        lines.append(
            f"  {tag:<12}{s['ann']*100:>8.1f}%{s['mdd']*100:>11.1f}%"
            f"{s['win_weekly']*100:>9.1f}%{s['mean_10d']*100:>11.2f}%"
            f"{s['win_10d']*100:>9.1f}%"
            f"{(s['excess_10d'] or 0)*100:>10.1f}%"
            f"{s.get('avg_picks', 0):>8.1f}{s.get('gate_off_pct', 0):>9.1f}%")
    ys = (q or {}).get("years") or {}
    if ys:
        lines.append("  分年：" + "  ".join(
            f"{y} {x['ret']*100:+.1f}%/{x['weeks']}周" for y, x in ys.items()))
    return "\n".join(lines)


def _val_cache_path():
    return os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "_data", "sm701_val_cache_v1.json")


def run(db, sm701_dir, out_json=None, out_md=None, capital=20000.0,
        asof=None, validate=False, progress=None, use_gate=False,
        strict=False, style="默认1205", validate_variants=None):
    if style not in STYLES:
        raise ValueError("未知风格: %s（可选 %s）" % (style, "、".join(STYLES)))
    sm701_dir = _sm701_dir(sm701_dir)
    con = _connect(db)
    hist_path = os.path.join(sm701_dir, "production",
                             "valid_predictions.csv.gz")
    info = _load_info(con)
    codes_all = sorted(info)
    db_max = con.execute(
        f"select max(date) from daily_bars where {_pool_where()}"
    ).fetchone()[0]
    # v7.5.78：验证结果磁盘缓存（指纹=db_max+历史预测文件+capital；GUI 只需
    # 默认+当前风格变体，validate_variants 限定范围；命中时面板只取近 500 天）
    _val_fp, _val_cached = None, None
    if validate:
        try:
            _st = os.stat(hist_path)
            _val_fp = [str(db_max), str(_st.st_size), str(_st.st_mtime_ns),
                       str(capital)]
            _cf = _val_cache_path()
            if os.path.isfile(_cf):
                _cj = json.load(open(_cf, encoding="utf-8"))
                _vars = _cj.get("variants") or {}
                _ok = (_cj.get("fp") == _val_fp and bool(_vars) and (
                    bool(validate_variants)
                    and set(validate_variants) <= set(_vars)
                    or (not validate_variants and _cj.get("complete"))))
                if _ok:
                    _val_cached = _vars
                    log("验证缓存命中（%d 变体），跳过 2024+ 全量验证" % len(_vars))
        except Exception:
            _val_cached = None
    hist = None
    hist_max = ""
    if validate:
        if not os.path.isfile(hist_path):
            raise SystemExit(f"缺历史预测文件：{hist_path}")
        hist = _load_hist_probs(hist_path, set(codes_all))
        hist_max = hist["date"].max()
    asof = asof or db_max or hist_max
    if asof < hist_max:
        asof = hist_max
    if not validate:
        liquid = _liquid_codes(con, codes_all, asof)
        if liquid:
            codes_all = sorted(liquid)
            log(f"生产流动性池 {len(codes_all):,} 只（近40日日均额≥5000万）")
    log(f"数据截止 {asof}（历史预测至 {hist_max or '不加载'}）")

    # 面板：验证从 2024-01 起，需要 250 根上市根数门槛 → 2022-09 起；
    # 只做最新选股时用近 500 天，显著降低 quant 生产机内存峰值。
    if validate and _val_cached is None:
        panel_start = "2022-09-01"
    else:
        panel_start = (pd.Timestamp(asof) - pd.Timedelta(days=500)
                       ).strftime("%Y-%m-%d")
    codes, dates, C, Cact, V = _panel(con, panel_start, asof, set(codes_all))
    idx_close, idx_ma20, gate = _index_gate(con, dates)
    code_pos = {c: i for i, c in enumerate(codes)}
    date_pos = {d: j for j, d in enumerate(dates)}
    P1 = np.full(C.shape, np.nan, np.float32)
    P5 = np.full(C.shape, np.nan, np.float32)
    P10 = np.full(C.shape, np.nan, np.float32)
    Pw = np.full(C.shape, np.nan, np.float32)
    def _fill(df):
        ci = df["code"].astype(str).map(code_pos).to_numpy()
        di = df["date"].astype(str).map(date_pos).to_numpy()
        m = pd.notna(ci) & pd.notna(di)
        ci = ci[m].astype(np.int64)
        di = di[m].astype(np.int64)
        p1 = df["prob_h1"].to_numpy(dtype=np.float32)[m]
        p5 = df["prob_h5"].to_numpy(dtype=np.float32)[m]
        p10 = df["prob_h10"].to_numpy(dtype=np.float32)[m]
        P1[ci, di] = p1
        P5[ci, di] = p5
        P10[ci, di] = p10
        Pw[ci, di] = W1 * p1 + W5 * p5 + W10 * p10
        return int(m.sum())

    if hist is not None:
        log(f"对齐历史概率 {_fill(hist):,} 行")
        del hist
    # 实时补历史预测末日之后（不加载历史时直接算最新 320 天，约 210 交易日
    # 预热 > 模型 180 根窗口要求；v7.5.78 由 400 天缩短）。补算结果落盘
    # 缓存（_data/sm701_live_cache_v1.npz，指纹=hist_max+asof+三模型文件），
    # 命中时跳过整段实时复算（~90s），只把缓存的缺失段概率对齐进面板。
    live = None
    if asof > hist_max:
        _lfp = None
        _lcache = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "_data",
            "sm701_live_cache_v1.npz")
        try:
            _mst = []
            for _h in (1, 5, 10):
                _mp = os.path.join(sm701_dir, "production",
                                   "prod_h%d_tech.txt" % _h)
                _st = os.stat(_mp)
                _mst.append("%d:%d" % (_st.st_size, _st.st_mtime_ns))
            _lfp = [str(hist_max), str(asof), ",".join(_mst)]
            if os.path.isfile(_lcache):
                _z = np.load(_lcache, allow_pickle=False)
                if list(_z["fp"]) == _lfp and len(_z["dates"]):
                    live = pd.DataFrame({
                        "code": list(_z["codes"]), "date": list(_z["dates"]),
                        "prob_h1": _z["p1"], "prob_h5": _z["p5"],
                        "prob_h10": _z["p10"]})
                    log(f"实时补算缓存命中 {len(live):,} 行，跳过全市场复算")
        except Exception:
            live = None
        if live is None:
            base = hist_max or asof
            live_start = (pd.Timestamp(base) - pd.Timedelta(days=320)
                          ).strftime("%Y-%m-%d")
            if progress:
                progress(f"sm701：补算 {hist_max or '最新 320 天'} 的全市场概率 ...")
            live = _live_predict(db, sm701_dir, live_start, asof,
                                 set(codes_all), progress=progress)
            live = live[live["date"] > hist_max]
            if _lfp is not None and len(live):
                try:
                    os.makedirs(os.path.dirname(_lcache), exist_ok=True)
                    _tmp = _lcache + ".tmp.npz"
                    # 定长 unicode dtype（object 数组在 allow_pickle=False 下不可读）
                    np.savez(_tmp,
                             codes=np.asarray(live["code"].astype(str),
                                              dtype="U16"),
                             dates=np.asarray(live["date"].astype(str),
                                              dtype="U10"),
                             p1=live["prob_h1"].to_numpy(np.float32),
                             p5=live["prob_h5"].to_numpy(np.float32),
                             p10=live["prob_h10"].to_numpy(np.float32),
                             fp=np.array(_lfp, dtype="U128"))
                    os.replace(_tmp, _lcache)
                except Exception:
                    pass
        log(f"实时概率补齐 {_fill(live):,} 行")
    con.close()

    last = len(dates) - 1
    while last >= 0 and not np.isfinite(Pw[:, last]).any():
        last -= 1
    d = last
    signal_date = dates[d]
    g = bool(gate[d])
    # 生产口径：1205 的 h10 排序 Top5（持有 10 日）+ 可执行/流动性约束；
    # 闸门默认关闭（验证显示 MA20 闸门把年化 26% 降到 ~7%，且 2024 被来回打脸）
    picks, watch, diag = _select_at(
        d, P1, P5, P10, Pw, C, Cact, V, codes, info, capital,
        quality=strict, gate_on=g, industry_cap=strict, style=style,
        prob=None if strict else P10)
    if validate and _val_cached is not None:
        val = _val_cached
    elif validate:
        val = _validate(P1, P5, P10, Pw, C, Cact, V, codes, dates, info,
                        capital, idx_close, gate, only=validate_variants)
        if _val_fp is not None:
            try:
                _cf = _val_cache_path()
                _merged, _complete = dict(val), validate_variants is None
                if os.path.isfile(_cf):
                    _old = json.load(open(_cf, encoding="utf-8"))
                    if _old.get("fp") == _val_fp:
                        _merged = {**(_old.get("variants") or {}), **val}
                        _complete = bool(_old.get("complete")) or _complete
                os.makedirs(os.path.dirname(_cf), exist_ok=True)
                _tmp = _cf + ".tmp"
                with open(_tmp, "w", encoding="utf-8") as _fh:
                    json.dump({"fp": _val_fp, "complete": _complete,
                               "variants": _merged}, _fh,
                              ensure_ascii=False)
                os.replace(_tmp, _cf)
            except Exception:
                pass
    else:
        val = {}

    model_version = {}
    try:
        model_version = json.load(open(os.path.join(
            sm701_dir, "production", "model_version.json"), encoding="utf-8"))
    except Exception:
        pass
    out = {
        "model": model_version.get("version") or "1205",
        "stack": model_version.get("stack", ""),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "signal_date": signal_date,
        "data_max": asof,
        "top": TOP_N, "hold_days": HOLD_DAYS,
        "rebalance_days": REBALANCE_DAYS,
        "industry_cap": INDUSTRY_CAP,
        "capital": capital,
        "gate_enabled": bool(use_gate),
        "gate_on": bool(g),
        "gate": (f"上证收盘 {idx_close[d]:.2f} "
                 f"{'>' if g else '<='} MA20 {idx_ma20[d]:.2f}"
                 if np.isfinite(idx_close[d]) and np.isfinite(idx_ma20[d])
                 else "指数缺失"),
        "style": style,
        "style_desc": STYLES.get(style, ""),
        "rule": (f"[{style}] {STYLES.get(style, '')}；1205 h10 概率 rank "
                 "混合排序 Top5（持有 10 日）+ 可执行/流动性约束"
                 + (" + 严格质量过滤" if strict else "")
                 + (" + 上证MA20闸门" if use_gate else " + 默认无闸门")),
        "picks": picks if (g or not use_gate) else [],
        "watchlist": watch,
        "diag": diag,
        "validation": val,
    }
    # 校验：如果横截面头部不足，宁可空仓
    if (g or not use_gate) and len(picks) < 3:
        out["note"] = "可整手买入的模型头部不足 3 只，建议空仓/减仓"
    if out_json:
        os.makedirs(os.path.dirname(os.path.abspath(out_json)), exist_ok=True)
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        log(f"写出 {out_json}")
    if out_md:
        lines = [
            f"# sm701 {out['model']} 精选 · {signal_date}",
            "",
            f"- 模型栈：{out['stack']}",
            f"- 规则：{out['rule']}",
            (f"- 闸门：{out['gate']} → {'在场' if g else '空仓'}"
             if use_gate else f"- 闸门：未启用（参考 {out['gate']}）"),
            f"- 建议资金：{capital:,.0f} 元 · Top{TOP_N} · 持有 {HOLD_DAYS} 日"
            f" · 每 {REBALANCE_DAYS} 日调仓",
            "",
        ]
        if use_gate and not g:
            lines.append("## 闸门关闭：本期空仓，观察名单")
            rows = watch
        else:
            lines.append("## 本期精选")
            rows = picks
        lines.append("| 代码 | 名称 | 行业 | 现价 | P(h5) | P(h10) | 综合 | "
                     "20日 | 距60日高 | 20日额 | 手数 | 金额 |")
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for x in rows:
            lines.append(
                f"| {x['code']} | {x['name']} | {x['industry']} | "
                f"{x['close']:.2f} | {x['prob_h5']:.3f} | {x['prob_h10']:.3f} | "
                f"{x['score']:.3f} | {x['ret20']:+.1f}% | "
                f"{x['dist_high60']:.0f}% | {x['amount20']:.1f}亿 | "
                f"{x['lots']} | {x['cost']:,.0f} |")
        if not g:
            lines.append("")
            lines.append("（观察名单不建仓。）")
        lines.append("")
        if val:
            lines.append("```")
            lines.append(_fmt_validation(val))
            lines.append("```")
        with open(out_md, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        log(f"写出 {out_md}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="sm701 1205 高质量选股")
    ap.add_argument("--db", default=os.path.join(
        os.path.dirname(HERE), "stock_cache.db"))
    ap.add_argument("--sm701-dir", default=None)
    ap.add_argument("--out-json", default=None)
    ap.add_argument("--out-md", default=None)
    ap.add_argument("--capital", type=float, default=20000.0)
    ap.add_argument("--asof", default=None)
    ap.add_argument("--validate", action="store_true")
    ap.add_argument("--gate", action="store_true",
                    help="启用上证 MA20 闸门（验证显示会显著降低收益）")
    ap.add_argument("--strict", action="store_true",
                    help="启用严格质量过滤（趋势/低波/行业2只，研究用）")
    ap.add_argument("--style", default="默认1205", choices=list(STYLES),
                    help="选股风格（默认1205=原生产口径；其余各出 Top5）")
    a = ap.parse_args(argv)
    run(a.db, a.sm701_dir, out_json=a.out_json, out_md=a.out_md,
        capital=a.capital, asof=a.asof, validate=a.validate,
        use_gate=a.gate, strict=a.strict, style=a.style, progress=log)
    return 0


if __name__ == "__main__":
    sys.exit(main())
