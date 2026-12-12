#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""纯脚本自动画线（不依赖 AI / GUI）。

读取本地日K缓存（stock_cache.db，自动按 adjust 还原为展示价），用多轮
「生成 → 评分 → 精修 → 去重」优化支撑/压力位、趋势线、通道线与区间，
输出可直接被 stock_gui.py 的 ai-lines 解析器使用的 JSON。

用法：
  python auto_lines.py 600000 --days 240 --rounds 3 --report reports/auto_600000.md
  python auto_lines.py sh600000 --out auto.json
  python auto_lines.py --csv bars.csv --days 240

设计要点：
  1. 多尺度分形枢轴（2/3/5/8/13 根）+ ATR/成交量加权，避免单一周期漏点；
  2. 水平位：价格聚类 + 触及/反弹/跌破 + 近期权重 + 成交量节点；
  3. 趋势线：枢轴两点连线 → 触及/违约评分 → Theil-Sen 精修 → 非极大抑制；
  4. 通道线：趋势线一侧的高/低点分位宽度，再按触及数优选；
  5. 区间：近期震荡窗口 + 支撑/压力边界吸附；
  6. 每一轮收紧容差并精修，报告输出每轮候选数与最高分，便于人工复核。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sqlite3
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB = (os.environ.get("STOCK_DB") or "").strip() or os.path.join(
    HERE, "stock_cache.db")
DEFAULT_DAYS = 240
DEFAULT_ROUNDS = 3

_AI_LINE_KINDS = {"buy", "sell", "stop", "support", "resistance", "target"}
_AI_SEG_KINDS = {"trend", "support", "resistance", "channel", "ray"}
_AI_ZONE_KINDS = {"zone", "channel", "risk", "target"}
_AI_MAX_LEVELS = 6
_AI_MAX_SEGS = 5
_AI_MAX_ZONES = 12


# ======================== 数据读取 ========================

def normalize_code(code: str) -> str:
    """轻量代码归一化：600000→sh600000、000001→sz000001、5xxxxx→sh。"""
    s = str(code or "").strip().lower()
    s = "".join(ch for ch in s if ch.isascii() and ch.isalnum())
    if not s:
        raise ValueError("代码为空")
    for p in ("crypto", "hk", "us", "fu"):
        if s.startswith(p) and len(s) > len(p):
            return s
    if s.startswith(("sh", "sz", "bj")):
        return s
    if s.isdigit():
        if len(s) == 6:
            if s[0] in "69":
                return "sh" + s
            if s[0] in "03":
                return "sz" + s
            if s[0] in "48":
                return "bj" + s
            if s[0] == "5":
                return "sh" + s
            if s[0] == "1":
                return "sz" + s
        return "sh" + s
    return s


def _bar_valid(b: dict) -> bool:
    try:
        o, h, l, c = (float(b["open"]), float(b["high"]),
                      float(b["low"]), float(b["close"]))
    except (KeyError, TypeError, ValueError):
        return False
    if min(o, h, l, c) <= 0 or h < l or not all(
            math.isfinite(v) for v in (o, h, l, c)):
        return False
    return True


def load_bars_db(code: str, days: int = DEFAULT_DAYS,
                 db_path: str = "") -> dict:
    """从 stock_cache.db 读最近 days 根，按 adjust.k 转为展示价。"""
    full = normalize_code(code)
    db = db_path or DEFAULT_DB
    if not os.path.isfile(db):
        raise SystemExit(f"找不到数据库：{db}（用 --db 指定）")
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        k = None
        try:
            row = con.execute("select k from adjust where code=?",
                              (full,)).fetchone()
            k = float(row[0]) if row and row[0] else None
        except sqlite3.Error:
            k = None
        name = ""
        try:
            row = con.execute("select name from stocks where code=?",
                              (full,)).fetchone()
            name = row[0] if row else ""
        except sqlite3.Error:
            pass
        rows = con.execute(
            "select date,open,high,low,close,vol from daily_bars "
            "where code=? order by date desc limit ?", (full, int(days))
        ).fetchall()
    finally:
        con.close()
    bars = []
    for r in reversed(rows):
        b = {"date": r["date"], "open": r["open"], "high": r["high"],
             "low": r["low"], "close": r["close"], "vol": r["vol"] or 0.0}
        if k and k > 0:
            for key in ("open", "high", "low", "close"):
                b[key] = b[key] * k
        if _bar_valid(b):
            bars.append(b)
    if len(bars) < 30:
        raise SystemExit(f"{full} 缓存日K不足（{len(bars)} 根 < 30），"
                         "先运行 GUI 分析/更新缓存")
    return {"code": full, "name": name, "bars": bars, "adjust": k,
            "db": db}


def load_bars_csv(path: str, days: int = DEFAULT_DAYS) -> dict:
    """CSV：date,open,high,low,close[,vol]；自动识别表头。"""
    if not os.path.isfile(path):
        raise SystemExit(f"找不到 CSV：{path}")
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        delim = "\t" if "\t" in sample and "," not in sample else ","
        reader = csv.reader(f, delimiter=delim)
        for row in reader:
            if not row:
                continue
            cells = [c.strip() for c in row]
            if not cells or not re.search(r"\d", cells[0]):
                continue
            if len(cells) < 5:
                continue
            try:
                date = cells[0][:10].replace("/", "-").replace(".", "-")
                vals = [float(c.replace(",", "")) for c in cells[1:6]]
            except ValueError:
                continue
            b = {"date": date, "open": vals[0], "high": vals[1],
                 "low": vals[2], "close": vals[3],
                 "vol": float(cells[6]) if len(cells) > 6 else 0.0}
            if _bar_valid(b):
                rows.append(b)
    rows = rows[-max(30, int(days)):]
    if len(rows) < 30:
        raise SystemExit(f"CSV 有效日K不足（{len(rows)} 根 < 30）")
    return {"code": os.path.basename(path), "name": "", "bars": rows,
            "adjust": None, "db": path}


# ======================== 数值工具 ========================

def _mean(vals):
    return sum(vals) / len(vals) if vals else 0.0


def _median(vals):
    return statistics.median(vals) if vals else 0.0


def _pct(vals, q):
    """线性插值分位数，q∈[0,1]。"""
    if not vals:
        return 0.0
    a = sorted(vals)
    if len(a) == 1:
        return a[0]
    pos = max(0.0, min(1.0, float(q))) * (len(a) - 1)
    lo = int(math.floor(pos))
    hi = min(len(a) - 1, lo + 1)
    return a[lo] + (a[hi] - a[lo]) * (pos - lo)


def _atr(bars, n=14):
    trs = []
    prev = None
    for b in bars:
        h, l = b["high"], b["low"]
        if prev is None:
            tr = h - l
        else:
            tr = max(h - l, abs(h - prev), abs(l - prev))
        trs.append(tr)
        prev = b["close"]
    if len(trs) < n:
        return _mean(trs) or 0.0
    # Wilder ATR
    atr = _mean(trs[:n])
    for tr in trs[n:]:
        atr = (atr * (n - 1) + tr) / n
    return atr


def _safe_round(v, nd=2):
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return v


# ======================== 自动画线引擎 ========================

class AutoLineEngine:
    """多轮自动画线引擎。输入 bars（升序，显示价）→ ai-lines dict。"""

    def __init__(self, bars, rounds=DEFAULT_ROUNDS, verbose=False,
                 max_bars=480, use_htf=False, use_missed=True, use_fit=False):
        # v7.5.31 特性开关（200只 walk-forward 消融定默认，
        # research/autolines_opt_v*）：
        #   use_missed=True 漏转折补点：守住率 0.3812→0.3911（+1.0pp，稳健）
        #   use_htf=False  周线枢轴：增益不稳健（+0.55pp/-0.18pp 随组合翻转），
        #                  尊重率持平 → 默认关（保留开关）
        #   use_fit=False  贴合度/R²评分：60只实测略降尊重率 → 默认关
        #   破位检测/幽灵线不受开关影响（破位标注为事实信息，虚线+角色反转）
        self.use_htf = bool(use_htf)
        self.use_missed = bool(use_missed)
        self.use_fit = bool(use_fit)
        bars = list(bars or [])
        if max_bars and len(bars) > int(max_bars):
            bars = bars[-int(max_bars):]
        self.bars = bars
        self.n = len(self.bars)
        if self.n < 30:
            raise ValueError("日K不足 30 根")
        self.rounds = max(1, int(rounds))
        self.verbose = bool(verbose)
        self.dates = [b["date"] for b in self.bars]
        self.highs = [float(b["high"]) for b in self.bars]
        self.lows = [float(b["low"]) for b in self.bars]
        self.closes = [float(b["close"]) for b in self.bars]
        self.vols = [float(b.get("vol") or 0) for b in self.bars]
        self.cur = self.closes[-1]
        self.atr = _atr(self.bars, 14) or (self.cur * 0.01)
        self.avg_vol = _mean([v for v in self.vols if v > 0]) or 1.0
        self.pivots = []
        self.round_log = []
        self._find_pivots()
        if self.use_htf:
            self._find_htf_pivots()
        if self.use_missed:
            self._find_missed_reversals()
        self._find_volume_nodes()

    # ---------- 基础工具 ----------

    def _rec(self, i):
        """近期权重：越靠近当前越大（0.55~1.0）。"""
        return 0.55 + 0.45 * (i / max(1, self.n - 1))

    def _vol_w(self, i):
        v = self.vols[i] if 0 <= i < self.n else 0
        if v <= 0:
            return 1.0
        return max(0.6, min(2.0, v / self.avg_vol))

    def _tol(self, mult=1.0):
        return max(0.004 * self.cur, 0.35 * self.atr) * mult

    def _line_val(self, c, i):
        a, b = c["a_idx"], c["b_idx"]
        if b == a:
            return c["a_price"]
        t = (i - a) / (b - a)
        return c["a_price"] + (c["b_price"] - c["a_price"]) * t

    # ---------- 枢轴 / 成交量节点 ----------

    def _find_pivots(self):
        raw = []
        for k in (2, 3, 5, 8, 13):
            if self.n <= 2 * k + 1:
                continue
            for i in range(k, self.n - k):
                win_h = self.highs[i - k:i + k + 1]
                win_l = self.lows[i - k:i + k + 1]
                # 高点：左侧不高于它，右侧严格低于它（避免平台重复）
                if (self.highs[i] >= max(win_h[:k + 1])
                        and self.highs[i] > max(win_h[k + 1:])):
                    prom = (self.highs[i] - min(win_l)) / self.atr
                    raw.append({"i": i, "price": self.highs[i],
                                "kind": "high", "scale": k,
                                "strength": max(0.2, prom)})
                if (self.lows[i] <= min(win_l[:k + 1])
                        and self.lows[i] < min(win_l[k + 1:])):
                    prom = (max(win_h) - self.lows[i]) / self.atr
                    raw.append({"i": i, "price": self.lows[i],
                                "kind": "low", "scale": k,
                                "strength": max(0.2, prom)})
        # 强度优先去重：相邻 2 根 / 0.45 ATR 内只保留最强
        raw.sort(key=lambda p: p["strength"], reverse=True)
        keep = []
        for p in raw:
            dup = False
            for q in keep:
                if (p["kind"] == q["kind"]
                        and abs(p["i"] - q["i"]) <= 2
                        and abs(p["price"] - q["price"]) <= 0.45 * self.atr):
                    dup = True
                    break
            if not dup:
                keep.append(p)
        self.pivots = sorted(keep, key=lambda p: p["i"])

    def _find_htf_pivots(self):
        """周线级（HTF）枢轴（v7.5.31，学 LuxAlgo Trend Lines HTF）：
        日线聚合为周K后找 k=2/3 枢轴，映射回日线索引——大级别结构位
        比日线小波动更可靠。n<120 不启用（周样本不足）。"""
        self.htf_pivots = []
        if self.n < 120:
            return
        import datetime
        weeks = {}
        for i, b in enumerate(self.bars):
            try:
                d = datetime.date.fromisoformat(b["date"])
            except (TypeError, ValueError):
                continue
            wk = d.isocalendar()[:2]
            w = weeks.get(wk)
            if w is None:
                weeks[wk] = {"i0": i, "i1": i, "high": self.highs[i],
                             "low": self.lows[i], "close": self.closes[i]}
            else:
                w["i1"] = i
                w["high"] = max(w["high"], self.highs[i])
                w["low"] = min(w["low"], self.lows[i])
                w["close"] = self.closes[i]
        wl = [weeks[k] for k in sorted(weeks)]
        if len(wl) < 15:
            return
        wh = [w["high"] for w in wl]
        wlo = [w["low"] for w in wl]
        for k in (2, 3):
            if len(wl) <= 2 * k + 1:
                continue
            for j in range(k, len(wl) - k):
                win_h = wh[j - k:j + k + 1]
                win_l = wlo[j - k:j + k + 1]
                if (wh[j] >= max(win_h[:k + 1])
                        and wh[j] > max(win_h[k + 1:])):
                    prom = (wh[j] - min(win_l)) / self.atr
                    self.htf_pivots.append({
                        "i": wl[j]["i1"], "price": wh[j], "kind": "high",
                        "scale": 21, "strength": max(0.3, prom) * 1.25,
                        "htf": True})
                if (wlo[j] <= min(win_l[:k + 1])
                        and wlo[j] < min(win_l[k + 1:])):
                    prom = (max(win_h) - wlo[j]) / self.atr
                    self.htf_pivots.append({
                        "i": wl[j]["i1"], "price": wlo[j], "kind": "low",
                        "scale": 21, "strength": max(0.3, prom) * 1.25,
                        "htf": True})
        # 与日线枢轴去重（同位保留 HTF 强度）后并入
        for p in self.htf_pivots:
            dup = False
            for q in self.pivots:
                if (p["kind"] == q["kind"]
                        and abs(p["i"] - q["i"]) <= 3
                        and abs(p["price"] - q["price"]) <= 0.5 * self.atr):
                    q["strength"] = max(q["strength"], p["strength"])
                    q["htf"] = True
                    dup = True
                    break
            if not dup:
                self.pivots.append(p)
        self.pivots.sort(key=lambda p: p["i"])

    def _find_missed_reversals(self):
        """ zigzag 漏掉的转折点（v7.5.31，学 LuxAlgo Missed Reversal Levels）：
        两个同类枢轴之间的反向极值也是有效结构位，补入枢轴集。"""
        ps = self.pivots
        extra = []
        for a, b in zip(ps, ps[1:]):
            if a["kind"] != b["kind"] or b["i"] - a["i"] < 4:
                continue
            lo_i = a["i"] + 1
            hi_i = b["i"]
            if hi_i <= lo_i:
                continue
            if a["kind"] == "high":
                j = min(range(lo_i, hi_i), key=lambda i: self.lows[i])
                price = self.lows[j]
                kind = "low"
                prom = (max(self.highs[lo_i:hi_i]) - price) / self.atr
            else:
                j = min(range(lo_i, hi_i), key=lambda i: -self.highs[i])
                price = self.highs[j]
                kind = "high"
                prom = (price - min(self.lows[lo_i:hi_i])) / self.atr
            if prom < 1.2:
                continue
            if any(q["kind"] == kind and abs(q["i"] - j) <= 2
                   for q in ps):
                continue
            extra.append({"i": j, "price": price, "kind": kind,
                          "scale": 5, "strength": max(0.3, prom * 0.7),
                          "missed": True})
        if extra:
            self.pivots = sorted(ps + extra, key=lambda p: p["i"])

    def _find_volume_nodes(self):
        """成交量价格分布，取前若干个高成交节点（辅助水平位）。"""
        self.volume_nodes = []
        if not self.vols:
            return
        width = max(0.35 * self.atr, 0.003 * self.cur)
        bins = {}
        for i, b in enumerate(self.bars):
            tp = (b["high"] + b["low"] + b["close"]) / 3.0
            key = int(round(tp / width))
            bins[key] = bins.get(key, 0.0) + (self.vols[i] or 0)
        if not bins:
            return
        top = sorted(bins.items(), key=lambda kv: kv[1], reverse=True)[:10]
        maxv = top[0][1] or 1.0
        self.volume_nodes = [
            {"price": k * width, "weight": v / maxv}
            for k, v in top if v > 0]

    # ---------- 水平位 ----------

    def _cluster_pivots(self, pts, tol):
        """枢轴价格聚类（v7.5.64 学 EasyQuant）：按与簇加权均值的距离
        归属（而非相邻链式），避免 chaining 漂移把一串价位串成一条
        跨度数倍 tol 的假水平位；代表价仍为强度×近端权重均值。"""
        if not pts:
            return []
        pts = sorted(pts, key=lambda p: p["price"])
        out, cur = [], [pts[0]]
        w0 = max(0.2, pts[0]["strength"]) * self._rec(pts[0]["i"])
        wsum, psum = w0, pts[0]["price"] * w0
        for p in pts[1:]:
            mean = psum / wsum if wsum > 0 else cur[-1]["price"]
            w = max(0.2, p["strength"]) * self._rec(p["i"])
            if abs(p["price"] - mean) <= tol:
                cur.append(p)
                wsum += w
                psum += p["price"] * w
            else:
                out.append(cur)
                cur = [p]
                wsum, psum = w, p["price"] * w
        out.append(cur)
        clusters = []
        for cl in out:
            wsum = sum(max(0.2, p["strength"]) * self._rec(p["i"]) for p in cl)
            if wsum <= 0:
                continue
            price = sum(p["price"] * max(0.2, p["strength"])
                        * self._rec(p["i"]) for p in cl) / wsum
            clusters.append({"price": price, "members": cl})
        return clusters

    def _score_level(self, price, side, tol):
        """支撑/压力位的触及/反弹/跌破评分（全窗口，近端权重更高）。"""
        look = self.n
        start = self.n - look
        bounce = breaks = 0.0
        touches = []
        vol_hit = 0.0
        for i in range(start, self.n):
            low, high, close = self.lows[i], self.highs[i], self.closes[i]
            near = (low <= price + tol and high >= price - tol)
            if not near:
                continue
            r = self._rec(i)
            vw = self._vol_w(i)
            if side == "support":
                if close >= price - 0.35 * tol:
                    bounce += r * vw
                    touches.append(i)
                    vol_hit += (self.vols[i] or 0) / self.avg_vol
                elif close < price - 0.8 * tol:
                    breaks += r * vw
            else:
                if close <= price + 0.35 * tol:
                    bounce += r * vw
                    touches.append(i)
                    vol_hit += (self.vols[i] or 0) / self.avg_vol
                elif close > price + 0.8 * tol:
                    breaks += r * vw
        # 连续触及合并为“波次”（同一段横盘不重复计分）
        clusters = 0
        last = -10
        for i in touches:
            if i - last > 3:
                clusters += 1
            last = i
        recent = self._rec(touches[-1]) if touches else 0.0
        vol_ratio = (vol_hit / len(touches)) if touches else 0.0
        score = (2.4 * bounce + 1.6 * clusters + 1.2 * recent
                 + 0.5 * min(3.0, vol_ratio) - 3.5 * breaks)
        return {"score": score, "bounces": bounce, "breaks": breaks,
                "clusters": clusters, "touches": touches,
                "recent": recent, "vol_ratio": vol_ratio}

    def _detect_levels(self, tol_mult=1.0):
        tol = self._tol(tol_mult)
        out = []
        for side, kind in (("support", "low"), ("resistance", "high")):
            pts = [p for p in self.pivots if p["kind"] == kind]
            for cl in self._cluster_pivots(pts, tol):
                price = cl["price"]
                st = self._score_level(price, side, tol)
                # 成交量节点额外加分（无枢轴但成交密集也算）
                for node in self.volume_nodes:
                    if abs(node["price"] - price) <= tol:
                        st["score"] += 1.2 * node["weight"]
                        break
                if st["score"] <= 0.2:
                    continue
                # 按当前位置重新定 side：跌破的支撑变压力，反之亦然
                real_side = "support" if price < self.cur else "resistance"
                if abs(price / self.cur - 1) < 0.002:
                    real_side = side
                out.append({"price": price, "side": real_side,
                            **st, "tol_mult": tol_mult})
        # 同价位去重（保留分数高者）
        out.sort(key=lambda x: x["score"], reverse=True)
        keep = []
        for x in out:
            if any(abs(x["price"] - y["price"]) <= 0.65 * tol
                   for y in keep):
                continue
            keep.append(x)
        return keep

    def _refine_levels(self, levels):
        """第二轮：用成员枢轴的成交量/强度重新加权，并再评分。"""
        out = []
        tol = self._tol(0.85)
        for lv in levels:
            price = lv["price"]
            st = self._score_level(price, lv["side"], tol)
            if st["score"] < lv.get("score", 0) * 0.9:
                # 精修后明显变差：保留原评分，避免伪精修
                st = lv
            merged = dict(lv)
            merged.update({k: v for k, v in st.items()
                           if k in ("score", "bounces", "breaks",
                                    "clusters", "touches", "recent",
                                    "vol_ratio")})
            merged["price"] = price
            merged["side"] = ("support" if price < self.cur
                              else "resistance")
            out.append(merged)
        out.sort(key=lambda x: x["score"], reverse=True)
        return out

    def _pick_levels(self):
        levels = self._detect_levels(1.25)
        self._log_round("levels R1", levels, levels[:6])
        if self.verbose:
            print(f"  round1 levels candidates: {len(levels)}")
        for r in range(1, self.rounds):
            mult = 1.0 if r == 1 else 0.8
            more = self._detect_levels(mult)
            levels = self._merge_levels(levels + more)
            levels = self._refine_levels(levels)
            self._log_round(f"levels R{r + 1}", levels, levels[:6])
            if self.verbose:
                print(f"  round{r + 1} levels: {len(levels)} "
                      f"(best={levels[0]['score']:.1f})" if levels else
                      f"  round{r + 1} levels: 0")
        # 支撑/压力各取 3 条：2 条最强 + 1 条最近（去重后不足再补强分）
        def pick_side(arr, n=3):
            # 离现价 0.8% 内的“贴身位”先剔除（与现价线重叠，信息量低）
            pool = [x for x in arr
                    if abs(x["price"] - self.cur) >= 0.008 * self.cur]
            if len(pool) >= 2:
                arr = pool
            # 同侧价位最小间距：避免 1% 内两三条重复线
            step = max(1.5 * self._tol(0.7), 0.013 * self.cur)
            chosen = []

            def add(x):
                if any(abs(x["price"] - y["price"]) < step for y in chosen):
                    return
                chosen.append(x)

            for x in sorted(arr, key=lambda y: y["score"],
                            reverse=True)[:4]:
                add(x)
            for x in sorted(arr, key=lambda y: abs(y["price"] - self.cur)):
                if len(chosen) >= n:
                    break
                add(x)
            for x in sorted(arr, key=lambda y: y["score"], reverse=True):
                if len(chosen) >= n:
                    break
                add(x)
            return chosen[:n]

        sup = [x for x in levels if x["side"] == "support"]
        res = [x for x in levels if x["side"] == "resistance"]
        # 近端优先：离现价 >35% 的远端位只在同侧不足 2 条时保留
        near_sup = [x for x in sup if x["price"] >= self.cur * 0.75]
        near_res = [x for x in res if x["price"] <= self.cur * 1.25]
        if len(near_sup) >= 2:
            sup = near_sup
        if len(near_res) >= 2:
            res = near_res
        chosen = pick_side(sup, 3) + pick_side(res, 3)
        chosen.sort(key=lambda x: x["price"])
        self._log_round("levels final", levels, chosen)
        return chosen[:_AI_MAX_LEVELS]

    def _merge_levels(self, levels):
        """合并候选：同价位保留得分高者。"""
        levels = sorted(levels, key=lambda x: x["score"], reverse=True)
        out = []
        # 0.9% 现价的硬下限：过近的价位对短线没有区分度
        tol = max(self._tol(0.7), 0.009 * self.cur)
        for x in levels:
            if any(abs(x["price"] - y["price"]) <= 0.75 * tol
                   for y in out):
                continue
            out.append(x)
        return out

    # ---------- 趋势线 / 通道 ----------

    def _score_trend(self, a, b, side, tol):
        span = b["i"] - a["i"]
        if span < 5:
            return None
        c = {"a_idx": a["i"], "b_idx": b["i"],
             "a_price": a["price"], "b_price": b["price"]}
        slope = (c["b_price"] - c["a_price"]) / span
        # 热循环优化（v7.5.64 学 pytrendline 的 m,b 预计算）：截距一次
        # 算好，循环内 lv = s0 + slope*i，避免每根 _line_val 的字典
        # 查表+函数调用；本地绑定列表/_rec/_vol_w 减少属性查找。
        s0 = c["a_price"] - slope * c["a_idx"]
        _lows, _highs, _closes = self.lows, self.highs, self.closes
        _rec, _vol_w = self._rec, self._vol_w
        # 太平 → 交给水平位；太陡 → 不可靠
        if abs(c["b_price"] - c["a_price"]) < 0.012 * self.cur:
            return None
        if abs(c["b_price"] - c["a_price"]) > 0.7 * self.cur:
            return None
        touches = []
        violations = 0.0
        pierce_w = 0.0            # v7.5.31：影线深刺穿（收盘未破）惩罚
        errs = []                 # 触及贴合度（tightness）
        break_idx = None          # 首次有效破位（末次触及之后）
        break_vol = 0.0
        start = max(0, a["i"])
        for i in range(start, self.n):
            lv = s0 + slope * i
            if side == "support":
                # 影线触及/略微刺穿都算；收市明显跌破算违约
                if _lows[i] <= lv + tol and _highs[i] >= lv - tol:
                    if _closes[i] >= lv - 0.8 * tol:
                        touches.append(i)
                        errs.append(abs(_lows[i] - lv))
                        if _lows[i] < lv - 1.2 * tol:
                            pierce_w += _rec(i) * 0.5
                    else:
                        violations += _rec(i)
                        if break_idx is None and i > b["i"]:
                            break_idx = i
                            break_vol = _vol_w(i)
                elif _closes[i] < lv - 1.5 * tol:
                    violations += _rec(i) * 1.5
                    if break_idx is None and i > b["i"]:
                        break_idx = i
                        break_vol = _vol_w(i)
            else:
                if _highs[i] >= lv - tol and _lows[i] <= lv + tol:
                    if _closes[i] <= lv + 0.8 * tol:
                        touches.append(i)
                        errs.append(abs(_highs[i] - lv))
                        if _highs[i] > lv + 1.2 * tol:
                            pierce_w += _rec(i) * 0.5
                    else:
                        violations += _rec(i)
                        if break_idx is None and i > b["i"]:
                            break_idx = i
                            break_vol = _vol_w(i)
                elif _closes[i] > lv + 1.5 * tol:
                    violations += _rec(i) * 1.5
                    if break_idx is None and i > b["i"]:
                        break_idx = i
                        break_vol = _vol_w(i)
        # 端点始终计入触及
        if a["i"] not in touches:
            touches.insert(0, a["i"])
        if b["i"] not in touches:
            touches.append(b["i"])
        # 合并连续波次
        clusters = 0
        last = -10
        for i in touches:
            if i - last > 3:
                clusters += 1
            last = i
        recent = self._rec(touches[-1]) if touches else 0.0
        bounce_w = sum(self._rec(i) * self._vol_w(i) for i in touches)
        vol_w = _mean([self._vol_w(i) for i in touches]) if touches else 0
        # v7.5.31（学 Metrify/MQL5 R²）：贴合度 + 拟合优度 + 影线刺穿惩罚
        tight = (1.0 - min(1.0, _mean(errs) / max(1e-9, tol))) if errs else 0.0
        ys = self.lows if side == "support" else self.highs
        r2 = 0.0
        if len(touches) >= 3:
            ym = _mean([ys[i] for i in touches])
            ss_tot = sum((ys[i] - ym) ** 2 for i in touches)
            ss_res = sum((ys[i] - (s0 + slope * i)) ** 2 for i in touches)
            if ss_tot > 1e-9:
                r2 = max(0.0, 1.0 - ss_res / ss_tot)
        score = (2.2 * bounce_w + 1.5 * clusters + 0.8 * span / 10.0
                 + 1.2 * recent + 0.3 * vol_w - 3.2 * violations)
        if self.use_fit:
            score += 1.4 * tight + 1.1 * r2 - 1.6 * pierce_w
        # 至少 3 个波次/2 个独立触及，违约率不能太高
        if clusters < 2 or len(touches) < 3:
            return None
        if violations > max(4.0, span * 0.12):
            return None
        # 长跨度线拟合优度过低 = 折线不是直线（MQL5 ValidateTrendline 思路）
        if self.use_fit and span >= 30 and r2 < 0.45:
            return None
        c.update({"side": side, "score": score, "touches": touches,
                  "touch_clusters": clusters, "violations": violations,
                  "slope": slope, "span": span, "tight": tight, "r2": r2,
                  "break_idx": break_idx, "break_vol": break_vol})
        return c

    def _refine_trend(self, c):
        """精修（v7.5.31 双拟合择优）：Theil-Sen（稳健）与 OLS 最小二乘
        （学 neurotrader888 slope optimization）各拟合一次，重评分取优。"""
        pts = c.get("touches") or []
        pts = [i for i in pts if 0 <= i < self.n]
        if len(pts) < 4:
            return c
        # 取最近/均匀的至多 16 个触及点，避免计算量
        pts = pts[-16:]
        ys = self.lows if c["side"] == "support" else self.highs
        slopes = []
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                di = pts[j] - pts[i]
                if di > 0:
                    slopes.append((ys[pts[j]] - ys[pts[i]]) / di)
        if not slopes:
            return c
        fits = []
        # Theil-Sen
        slope = _median(slopes)
        intercept = _median([ys[i] - slope * i for i in pts])
        fits.append((slope, intercept))
        # OLS（use_fit 开关）
        if self.use_fit:
            mx = _mean(pts)
            my = _mean([ys[i] for i in pts])
            den = sum((i - mx) ** 2 for i in pts)
            if den > 1e-9:
                s2 = sum((i - mx) * (ys[i] - my) for i in pts) / den
                fits.append((s2, my - s2 * mx))
        a_idx, b_idx = c["a_idx"], c["b_idx"]
        best = c
        for slope, intercept in fits:
            out = dict(c)
            out["a_price"] = intercept + slope * a_idx
            out["b_price"] = intercept + slope * b_idx
            out["slope"] = slope
            a = {"i": a_idx, "price": out["a_price"]}
            b = {"i": b_idx, "price": out["b_price"]}
            st = self._score_trend(a, b, c["side"], self._tol(0.85))
            if st and st["score"] >= best["score"] * 0.92 \
                    and st["score"] > best.get("score", 0):
                best = st
        return best

    def _similar_trend(self, a, b):
        if a["side"] != b["side"]:
            return False
        # 重叠区间
        lo = max(a["a_idx"], b["a_idx"])
        hi = min(a["b_idx"], b["b_idx"])
        if hi <= lo:
            return False
        ov = (hi - lo) / max(1, min(a["span"], b["span"]))
        if ov < 0.45:
            return False
        tol = self._tol(1.0)
        mid = (lo + hi) // 2
        if abs(self._line_val(a, mid) - self._line_val(b, mid)) > 1.2 * tol:
            return False
        if abs(a["slope"] - b["slope"]) * max(1, hi - lo) > 1.2 * tol:
            return False
        return True

    def _suppress_trends(self, cands, max_each=2):
        cands = sorted(cands, key=lambda x: x["score"], reverse=True)
        out = []
        for c in cands:
            if sum(1 for x in out if x["side"] == c["side"]) >= max_each:
                continue
            if any(self._similar_trend(c, x) for x in out):
                continue
            out.append(c)
        out.sort(key=lambda x: (x["a_idx"], x["side"]))
        return out

    def _pick_trends(self):
        tol = self._tol(1.25)
        cands = []
        for side, kind in (("support", "low"), ("resistance", "high")):
            pts = [p for p in self.pivots if p["kind"] == kind]
            pts = sorted(pts, key=lambda p: p["i"])
            for i in range(len(pts)):
                for j in range(i + 1, len(pts)):
                    if pts[j]["i"] - pts[i]["i"] < 6:
                        continue
                    c = self._score_trend(pts[i], pts[j], side, tol)
                    if c:
                        cands.append(c)
        if self.verbose:
            print(f"  round1 trend candidates: {len(cands)}")
        cands = self._suppress_trends(cands, 4)
        self._log_round("trends R1", cands, cands)
        for r in range(1, self.rounds):
            # 收紧容差 + 精修
            more = []
            mt = 1.0 if r == 1 else 0.8
            tol2 = self._tol(mt)
            for side, kind in (("support", "low"), ("resistance", "high")):
                pts = [p for p in self.pivots if p["kind"] == kind]
                for i in range(len(pts)):
                    for j in range(i + 1, len(pts)):
                        if pts[j]["i"] - pts[i]["i"] < 6:
                            continue
                        c = self._score_trend(pts[i], pts[j], side, tol2)
                        if c:
                            more.append(c)
            cands = [self._refine_trend(c) for c in cands + more]
            cands = self._suppress_trends(cands, 3 if r == 1 else 2)
            self._log_round(f"trends R{r + 1}", cands, cands)
            if self.verbose:
                best = cands[0]["score"] if cands else 0
                print(f"  round{r + 1} trends: {len(cands)} "
                      f"(best={best:.1f})")
        # 最终每侧最多 1 条（避免两条近乎平行的重复趋势线）；
        # 过滤已远离现价且长期未触及的历史线
        out = self._suppress_trends(cands, 1)
        keep = []
        for c in out:
            last = c["touches"][-1] if c.get("touches") else c["b_idx"]
            line_now = self._line_val(c, self.n - 1)
            # 线已跑到现价另一侧（压力线在价下方/支撑线在价上方）→ 视为
            # 已破位，不再作为当前支撑压力趋势线，避免误导
            tol_now = 0.6 * self.atr
            if c["side"] == "resistance" and line_now < self.cur - tol_now:
                continue
            if c["side"] == "support" and line_now > self.cur + tol_now:
                continue
            near = abs(line_now - self.cur) <= max(0.05 * self.cur,
                                                    3.0 * self.atr)
            if last >= self.n - 30 or near:
                c["extend"] = bool(last >= self.n - 20 or near)
                c["last_touch"] = last
                keep.append(c)
        # ---- v7.5.31 幽灵线（学 LuxAlgo Trendlines with Breaks /
        # Trendline Scalping Ghost Line）：近期被有效破位的优质趋势线
        # 不直接丢弃——破位后角色反转（支撑→压力），虚线保留供回踩参考 ----
        ghosts = []
        for c in sorted(cands, key=lambda x: x["score"], reverse=True):
            bi = c.get("break_idx")
            if bi is None or bi < self.n - 15:
                continue
            if c.get("touch_clusters", 0) < 2:
                continue
            if any(self._similar_trend(c, g) for g in ghosts):
                continue
            g = dict(c)
            g["ghost"] = True
            g["extend"] = False
            g["dash"] = True
            # 角色反转：被跌破的支撑线变压力线，反之亦然
            g["role"] = ("resistance" if c["side"] == "support"
                         else "support")
            ghosts.append(g)
            if len(ghosts) >= 2:
                break
        self._ghosts = ghosts
        out = keep
        self._log_round("trends final", cands, out)
        return out

    def _build_channels(self, trends):
        """对趋势线用对侧极值分位生成平行通道线，每侧保留最佳 1 条。"""
        out = []
        tol = self._tol(0.9)
        for c in trends:
            a_idx, b_idx = c["a_idx"], c["b_idx"]
            if b_idx - a_idx < 6:
                continue
            # 平行线与原线同斜率：截距一次预计算（热循环优化同上）
            _sp = (c["b_price"] - c["a_price"]) / max(1, b_idx - a_idx)
            _s0 = c["a_price"] - _sp * a_idx
            dists = []
            for i in range(a_idx, self.n):
                lv = _s0 + _sp * i
                if c["side"] == "support":
                    dists.append(self.highs[i] - lv)
                else:
                    dists.append(lv - self.lows[i])
            dists = [d for d in dists if d > 0]
            if len(dists) < 5:
                continue
            best = None
            for q in (0.7, 0.8, 0.9):
                width = _pct(dists, q)
                if width <= 0.25 * self.atr:
                    continue
                if c["side"] == "support":
                    prices = (c["a_price"] + width,
                              c["b_price"] + width)
                    ys = self.highs
                    label = "通道上轨"
                else:
                    prices = (c["a_price"] - width,
                              c["b_price"] - width)
                    ys = self.lows
                    label = "通道下轨"
                touches = 0
                _p0 = prices[0] - _sp * a_idx
                for i in range(a_idx, self.n):
                    lv = _p0 + _sp * i
                    if abs(ys[i] - lv) <= tol:
                        touches += 1
                if touches >= 2 and (best is None or touches > best[0]):
                    best = (touches, q, width, prices, label)
            if not best:
                continue
            touches, q, width, prices, label = best
            out.append({
                "a_idx": a_idx, "b_idx": b_idx,
                "a_price": prices[0], "b_price": prices[1],
                "side": c["side"], "score": c["score"] * 0.8
                + touches * 1.5, "touches": touches,
                "label": label, "kind": "channel",
                "quantile": q, "extend": bool(c.get("extend")),
            })
        out.sort(key=lambda x: x["score"], reverse=True)
        keep = []
        seen = set()
        for ch in out:
            if ch["side"] in seen:
                continue
            seen.add(ch["side"])
            keep.append(ch)
        return keep[:2]

    # ---------- 区间 ----------

    def _detect_zones(self, levels):
        zones = []
        tol = self._tol(0.8)
        sups = [x for x in levels if x["side"] == "support"
                and x["price"] <= self.cur * 1.02]
        ress = [x for x in levels if x["side"] == "resistance"
                and x["price"] >= self.cur * 0.98]
        # 1) 支撑/压力组成的箱体（v7.5.64 修复：含纳率校验 + 区间收缩）。
        # 旧实现 a_idx 硬编码 n-60 且只要求 ≥8 根在框内——歌尔股份实测
        # 60 根里仅 5 根在框内却成箱，画在图上横跨数月、价格全在框外，
        # 误导性极强。现：找最长后缀段（含纳率≥0.85、长≥20），段内
        # 双边各至少触及 2 次才成箱，a_idx 收缩到该段起点。
        for s in sups:
            for r in ress:
                lo, hi = s["price"], r["price"]
                if hi <= lo or hi / lo - 1 > 0.22:
                    continue
                start0 = max(0, self.n - 60)
                flags = [self.lows[i] >= lo - tol
                         and self.highs[i] <= hi + tol
                         for i in range(start0, self.n)]
                best_s = None
                inside_cnt = 0
                for k in range(len(flags) - 1, -1, -1):
                    inside_cnt += 1 if flags[k] else 0
                    seg_len = len(flags) - k
                    if seg_len >= 20 and inside_cnt / seg_len >= 0.85:
                        best_s = start0 + k
                if best_s is None:
                    continue
                seg = flags[best_s - start0:]
                ratio = sum(seg) / max(1, len(seg))
                touches_lo = touches_hi = 0
                for i in range(best_s, self.n):
                    if abs(self.lows[i] - lo) <= tol:
                        touches_lo += 1
                    if abs(self.highs[i] - hi) <= tol:
                        touches_hi += 1
                if touches_lo < 2 or touches_hi < 2:
                    continue
                score = (ratio * 3.0
                         + min(3, touches_lo) + min(3, touches_hi)
                         + (s["score"] + r["score"]) * 0.08)
                zones.append({
                    "a_idx": best_s, "b_idx": self.n - 1,
                    "lo": lo, "hi": hi, "score": score,
                    "label": "震荡箱体", "kind": "zone",
                })
        # 2) 纯价格窗口（无明确边界时兜底）
        best_win = None
        for win in (20, 30, 40, 60):
            if self.n < win + 2:
                continue
            lo = min(self.lows[-win:])
            hi = max(self.highs[-win:])
            rng = (hi - lo) / max(1e-9, self.cur)
            if rng > 0.09:
                continue
            score = (1.0 - rng / 0.09) * 3.0 + win / 30.0
            if best_win is None or score > best_win[0]:
                best_win = (score, win, lo, hi)
        if best_win:
            score, win, lo, hi = best_win
            zones.append({
                "a_idx": self.n - win, "b_idx": self.n - 1,
                "lo": lo, "hi": hi, "score": score,
                "label": "近期震荡", "kind": "zone",
            })
        # 3) 历史大箱体（v7.5.64 末补）：长窗口（≤120 根）大区间震荡。
        # 歌尔股份 2026-06 起在 ~20.0–24.1 反复震荡近 120 根即是此形，
        # 近端窄箱/窗口箱口径都判不出来。判据用收盘含纳（影线刺穿不算
        # 破箱）：最长后缀段收盘含纳 ≥85%、长 ≥40、双边各触及 ≥3 次
        # （触及按影线±tol），宽度 ≤25%。
        sups_all = [x for x in levels if x.get("side") == "support"]
        ress_all = [x for x in levels if x.get("side") != "support"]
        win0 = max(0, self.n - 120)
        for s in sups_all:
            for r in ress_all:
                lo, hi = s["price"], r["price"]
                if hi <= lo or hi / lo - 1 > 0.25:
                    continue
                flags_c = [lo - tol <= self.closes[i] <= hi + tol
                           for i in range(win0, self.n)]
                best_s = None
                inside_cnt = 0
                for k in range(len(flags_c) - 1, -1, -1):
                    inside_cnt += 1 if flags_c[k] else 0
                    seg_len = len(flags_c) - k
                    if seg_len >= 40 and inside_cnt / seg_len >= 0.85:
                        best_s = win0 + k
                if best_s is None:
                    continue
                ratio = (sum(flags_c[best_s - win0:])
                         / max(1, self.n - best_s))
                touches_lo = touches_hi = 0
                for i in range(best_s, self.n):
                    if abs(self.lows[i] - lo) <= tol:
                        touches_lo += 1
                    if abs(self.highs[i] - hi) <= tol:
                        touches_hi += 1
                if touches_lo < 3 or touches_hi < 3:
                    continue
                score = (ratio * 2.0 + min(3, touches_lo)
                         + min(3, touches_hi)
                         + min(2.0, (self.n - best_s) / 60.0)
                         + (s["score"] + r["score"]) * 0.08)
                zones.append({
                    "a_idx": best_s, "b_idx": self.n - 1,
                    "lo": lo, "hi": hi, "score": score,
                    "label": "历史箱体", "kind": "zone",
                })
        # 4) 历史全量箱体（v7.5.66，用户要求大箱小箱都画）：对每对
        # 支撑/压力价位按收盘含纳切段（连续 >3 根收盘在框外断段），
        # 段长 ≥20 且收盘含纳 ≥85%、双边触及 ≥2 → 候选箱。近端箱
        # （方法 1/2）与历史大箱（方法 3）同时保留，靠下方去重
        # （价位+时间双重叠才算重复）输出至多 _AI_MAX_ZONES 个。
        for s in sups_all:
            for r in ress_all:
                lo, hi = s["price"], r["price"]
                if hi <= lo or hi / lo - 1 > 0.25:
                    continue
                flags_c = [lo - tol <= c <= hi + tol for c in self.closes]
                segs = []
                start = None
                out_run = 0
                last_in = None
                for i, f in enumerate(flags_c):
                    if f:
                        if start is None:
                            start = i
                        out_run = 0
                        last_in = i
                    elif start is not None:
                        out_run += 1
                        if out_run > 3:
                            segs.append((start, last_in))
                            start = None
                            out_run = 0
                            last_in = None
                if start is not None and last_in is not None:
                    segs.append((start, last_in))
                for a_idx, b_idx in segs:
                    seg_len = b_idx - a_idx + 1
                    if seg_len < 20:
                        continue
                    ratio = sum(flags_c[a_idx:b_idx + 1]) / seg_len
                    if ratio < 0.85:
                        continue
                    tl = th = 0
                    for i in range(a_idx, b_idx + 1):
                        if abs(self.lows[i] - lo) <= tol:
                            tl += 1
                        if abs(self.highs[i] - hi) <= tol:
                            th += 1
                    if tl < 2 or th < 2:
                        continue
                    score = (ratio * 2.0 + min(3, tl) + min(3, th)
                             + min(2.0, seg_len / 60.0)
                             + (s["score"] + r["score"]) * 0.08)
                    zones.append({
                        "a_idx": a_idx, "b_idx": b_idx,
                        "lo": lo, "hi": hi, "score": score,
                        "label": ("历史箱体" if seg_len >= 60
                                  else "震荡箱体"),
                        "kind": "zone",
                    })
        # 5) 全量历史箱体扫描（v7.5.68）：不依赖现价水平位，对全窗
        # 固定长度窗口逐个检验"箱形"——三等分覆盖 ≥60% 全幅、中线
        # 收盘穿越 ≥3 次、上下沿各 ≥2 个独立触及波次、宽 ≤25%。
        # 检出任意时段的大/小箱体（含早已离开现价区间的历史箱）；
        # 候选内先按时间重叠 <50% 去重，最终与方法 1~4 一并
        # 按价位+时间双重叠 >70% 去重（见下方）。
        _m5 = []
        for wlen in (20, 30, 45, 60, 90, 120, 180):
            if self.n < wlen + 2:
                continue
            for s0 in range(0, self.n - wlen + 1, 5):
                e0 = s0 + wlen - 1
                # 边沿用分位数而非单个极值（v7.5.68）：孤峰 spike 会让
                # 真箱体的上下沿触及永远只有 1 次、且幅宽虚高；
                # 5% 分位低点 / 95% 分位高点定义箱边，孤峰在框外可容忍。
                lo = _pct(self.lows[s0:e0 + 1], 0.05)
                hi = _pct(self.highs[s0:e0 + 1], 0.95)
                if hi <= lo or hi / lo - 1 > 0.25:
                    continue
                # 收盘含纳 ≥80%（分位边沿内侧，极端收盘可少量溢出）
                cin = sum(1 for i in range(s0, e0 + 1)
                          if lo - tol <= self.closes[i] <= hi + tol)
                if cin / wlen < 0.8:
                    continue
                width = hi - lo
                ok = True
                for t in range(3):
                    a3 = s0 + (wlen * t) // 3
                    b3 = s0 + (wlen * (t + 1)) // 3 - 1
                    if b3 < a3:
                        b3 = a3
                    seg_w = (max(self.highs[a3:b3 + 1])
                             - min(self.lows[a3:b3 + 1]))
                    if seg_w < 0.6 * width:
                        ok = False
                        break
                if not ok:
                    continue
                mid = 0.5 * (lo + hi)
                cross = 0
                prev = 0
                for i in range(s0, e0 + 1):
                    sg = ((self.closes[i] > mid)
                          - (self.closes[i] < mid))
                    if sg and prev and sg != prev:
                        cross += 1
                    if sg:
                        prev = sg
                if cross < 3:
                    continue

                def _eps(vals, edge, is_lo, s0=s0):
                    cnt, last = 0, -99
                    for k, v in enumerate(vals, start=s0):
                        hit = (v <= edge + tol) if is_lo \
                            else (v >= edge - tol)
                        if hit and k - last > 5:
                            cnt += 1
                            last = k
                    return cnt

                tl = _eps(self.lows[s0:e0 + 1], lo, True)
                th = _eps(self.highs[s0:e0 + 1], hi, False)
                if tl < 2 or th < 2:
                    continue
                score = (min(3, tl) + min(3, th) + min(2.0, cross / 3.0)
                         + min(2.0, wlen / 60.0)
                         - (hi / lo - 1.0) * 4.0)
                _m5.append({
                    "a_idx": s0, "b_idx": e0, "lo": lo, "hi": hi,
                    "score": score,
                    "label": ("历史箱体" if wlen >= 60 else "震荡箱体"),
                    "kind": "zone",
                })
        _m5.sort(key=lambda z: z["score"], reverse=True)
        _kept5 = []
        for z in _m5:
            dup = False
            for y in _kept5:
                ilo = max(z["a_idx"], y["a_idx"])
                ihi = min(z["b_idx"], y["b_idx"])
                if ihi <= ilo:
                    continue
                ov = (ihi - ilo) / max(1, min(z["b_idx"] - z["a_idx"],
                                              y["b_idx"] - y["a_idx"]))
                if ov >= 0.5:
                    dup = True
                    break
            if not dup:
                _kept5.append(z)
        zones.extend(_kept5)
        zones.sort(key=lambda x: x["score"], reverse=True)
        out = []
        for z in zones:
            dup = False
            for y in out:
                ilo = max(z["lo"], y["lo"])
                ihi = min(z["hi"], y["hi"])
                if ihi <= ilo:
                    continue
                # 交集占较小箱体 >70% 视为同一区域（避免大小箱体套娃）；
                # v7.5.67 放宽至 0.7：嵌套小箱体（如大箱内部的震荡小箱）
                # 不再被大箱吞掉，大箱小箱都要画
                contain = (ihi - ilo) / max(1e-9,
                                          min(z["hi"] - z["lo"],
                                              y["hi"] - y["lo"]))
                if contain <= 0.7:
                    continue
                # v7.5.66：价位重叠还须时间重叠才算重复——同价位在
                # 不同时段的两个箱体（历史大箱 vs 近端小箱）都要画
                t_ilo = max(z["a_idx"], y["a_idx"])
                t_ihi = min(z["b_idx"], y["b_idx"])
                if t_ihi <= t_ilo:
                    continue
                t_contain = (t_ihi - t_ilo) / max(
                    1, min(z["b_idx"] - z["a_idx"],
                           y["b_idx"] - y["a_idx"]))
                if t_contain > 0.7:
                    dup = True
                    break
            if not dup:
                out.append(z)
        return out[:_AI_MAX_ZONES]

    # ---------- 多轮汇总 ----------

    def _log_round(self, name, cands, chosen):
        self.round_log.append({
            "name": name, "candidates": len(cands), "chosen": len(chosen),
            "best": max((c.get("score", 0) for c in cands), default=0),
            "selected": [
                {k: (round(v, 2) if isinstance(v, float) else v)
                 for k, v in c.items() if k in
                 ("price", "score", "side", "label", "kind")}
                for c in chosen
            ],
        })

    def run(self):
        t0 = time.time()
        self._ghosts = []
        levels = self._pick_levels()
        trends = self._pick_trends()
        channels = self._build_channels(trends)
        zones = self._detect_zones(levels)
        self.elapsed = time.time() - t0
        return self._build_output(levels, trends, channels, zones)

    def _build_output(self, levels, trends, channels, zones):
        out_levels = []
        # 水平位标签：按距离现价由近到远编号
        for lv in levels:
            side = lv["side"]
            kind = "support" if side == "support" else "resistance"
            lab = "支撑" if kind == "support" else "压力"
            out_levels.append({
                "price": _safe_round(lv["price"], 2),
                "label": lab,
                "kind": kind,
            })
        # 同 side 由近及远编号
        for kind in ("support", "resistance"):
            arr = [x for x in out_levels if x["kind"] == kind]
            arr.sort(key=lambda x: abs(x["price"] - self.cur))
            for idx, x in enumerate(arr, 1):
                x["label"] = f"{x['label']}{idx}"
        out_segs = []
        for c in trends:
            direction = "上升" if c["slope"] > 0 else "下降"
            side_lab = "支撑" if c["side"] == "support" else "压力"
            lab = f"{direction}趋势·{side_lab}"
            out_segs.append({
                "a": {"date": self.dates[c["a_idx"]],
                      "price": _safe_round(c["a_price"], 2)},
                "b": {"date": self.dates[c["b_idx"]],
                      "price": _safe_round(c["b_price"], 2)},
                "label": lab, "kind": "trend",
                "extend": bool(c.get("extend", True)), "dash": False,
            })
        for c in channels:
            out_segs.append({
                "a": {"date": self.dates[c["a_idx"]],
                      "price": _safe_round(c["a_price"], 2)},
                "b": {"date": self.dates[c["b_idx"]],
                      "price": _safe_round(c["b_price"], 2)},
                "label": c["label"], "kind": "channel",
                "extend": bool(c.get("extend", True)), "dash": True,
            })
        # v7.5.31：幽灵线（近期破位的优质趋势线，角色反转，虚线不延伸）
        out_notes = []
        for g in getattr(self, "_ghosts", []):
            role_lab = "压力" if g["role"] == "resistance" else "支撑"
            orig_lab = "支撑" if g["side"] == "support" else "压力"
            out_segs.append({
                "a": {"date": self.dates[g["a_idx"]],
                      "price": _safe_round(g["a_price"], 2)},
                "b": {"date": self.dates[g["b_idx"]],
                      "price": _safe_round(g["b_price"], 2)},
                "label": f"破位{orig_lab}线·转{role_lab}",
                "kind": g["role"], "extend": False, "dash": True,
            })
            bi = g.get("break_idx")
            if bi is not None and 0 <= bi < self.n:
                vol_txt = ("放量" if g.get("break_vol", 0) >= 1.5
                           else "缩量" if 0 < g.get("break_vol", 1) < 0.8
                           else "")
                act = "回踩" if g["role"] == "support" else "反抽"
                out_notes.append({
                    "date": self.dates[bi],
                    "price": _safe_round(self._line_val(g, bi), 2),
                    "text": f"{orig_lab}趋势线破位{vol_txt}·关注{act}{role_lab}",
                    "kind": "warning",
                })
        out_zones = []
        for z in zones:
            out_zones.append({
                "a": {"date": self.dates[z["a_idx"]],
                      "price": _safe_round(z["lo"], 2)},
                "b": {"date": self.dates[z["b_idx"]],
                      "price": _safe_round(z["hi"], 2)},
                "label": z["label"], "kind": "zone",
            })
        return {
            "lines": out_levels[:_AI_MAX_LEVELS],
            "segs": out_segs[:_AI_MAX_SEGS + 2],
            "notes": out_notes[:4],
            "zones": out_zones[:_AI_MAX_ZONES],
            "meta": {
                "code": "", "bars": self.n, "last_date": self.dates[-1],
                "close": _safe_round(self.cur, 2),
                "atr": _safe_round(self.atr, 3),
                "pivots": len(self.pivots), "rounds": self.rounds,
                "htf_pivots": len(getattr(self, "htf_pivots", [])),
                "ghosts": len(getattr(self, "_ghosts", [])),
                "elapsed_sec": round(getattr(self, "elapsed", 0.0), 3),
                "round_log": self.round_log,
            },
        }


# ======================== 报告 / CLI ========================

def _report_text(info, out):
    meta = out.get("meta") or {}
    lines = [
        "# 自动画线报告",
        "",
        f"- 代码：{info.get('code')} {info.get('name') or ''}",
        f"- 数据：{meta.get('bars')} 根，末日 {meta.get('last_date')}，"
        f"收 {meta.get('close')}（ATR {meta.get('atr')}）",
        f"- 枢轴：{meta.get('pivots')} 个；轮数：{meta.get('rounds')}；"
        f"耗时 {meta.get('elapsed_sec')}s",
        "",
        "## 多轮优化日志",
    ]
    for r in meta.get("round_log") or []:
        lines.append(f"- {r['name']}：候选 {r['candidates']} → 选中 "
                     f"{r['chosen']}，最高分 {r['best']:.2f}")
    lines += ["", "## 水平位"]
    for x in out.get("lines") or []:
        lines.append(f"- {x['label']}（{x['kind']}）：{x['price']}")
    lines += ["", "## 趋势 / 通道"]
    for x in out.get("segs") or []:
        lines.append(f"- {x['label']}：{x['a']['date']} {x['a']['price']} → "
                     f"{x['b']['date']} {x['b']['price']}")
    lines += ["", "## 区间"]
    for x in out.get("zones") or []:
        lines.append(f"- {x['label']}：{x['a']['date']} {x['a']['price']} ~ "
                     f"{x['b']['date']} {x['b']['price']}")
    lines += ["", "> 纯脚本统计线，仅为技术参考，不构成投资建议。"]
    return "\n".join(lines) + "\n"


def auto_draw(bars, rounds=DEFAULT_ROUNDS, verbose=False, max_bars=480):
    """GUI 可直接调用的入口：bars 为升序 OHLCV dict 列表。"""
    eng = AutoLineEngine(bars, rounds=rounds, verbose=verbose,
                         max_bars=max_bars)
    return eng.run()


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="纯脚本自动画线（支撑/压力/趋势/通道/区间，多轮优化）")
    ap.add_argument("code", nargs="?", help="股票代码，如 600000 / sh600000")
    ap.add_argument("--csv", help="改用 CSV（date,open,high,low,close,vol）")
    ap.add_argument("--db", default="", help="stock_cache.db 路径")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS,
                    help="使用最近多少根日K（默认240）")
    ap.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS,
                    help="多轮优化轮数（默认3）")
    ap.add_argument("--out", help="输出 JSON 文件（默认 stdout）")
    ap.add_argument("--report", help="输出 Markdown 报告")
    ap.add_argument("--verbose", action="store_true", help="打印每轮优化日志")
    args = ap.parse_args(argv)
    if args.csv:
        info = load_bars_csv(args.csv, args.days)
    elif args.code:
        info = load_bars_db(args.code, args.days, args.db)
    else:
        ap.error("请提供股票代码或 --csv")
    eng = AutoLineEngine(info["bars"], rounds=args.rounds,
                         verbose=args.verbose, max_bars=max(args.days, 60))
    out = eng.run()
    out["meta"]["code"] = info.get("code") or ""
    out["meta"]["name"] = info.get("name") or ""
    text = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"已写入 {args.out}")
    else:
        print(text)
    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)),
                    exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(_report_text(info, out))
        print(f"已写入 {args.report}")
    if args.verbose:
        print(f"多轮优化完成：{len(out['lines'])}水平线 / "
              f"{len(out['segs'])}趋势通道 / {len(out['zones'])}区间 "
              f"({out['meta']['elapsed_sec']}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
