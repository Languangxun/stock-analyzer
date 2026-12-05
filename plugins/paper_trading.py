# -*- coding: utf-8 -*-
"""模拟交易插件（v7.5.28）：一键按现价买卖、持仓/浮盈/已实现盈亏、
分市场独立账户（A股/港股/美股/期货/加密）、净值与委托历史。

与「交易记录」插件的手工账本互补：这里主打**快速模拟下单**——
分析完一只股票，右侧栏直接买/卖，持仓随行情 tick 实时计价。
数据存 plugins/_data/paper_trading.json；不构成投资建议。
"""
import json
import time
import tkinter as tk
from tkinter import ttk, messagebox

from .base import StockPlugin

MARKETS = {"cn": "A股", "hk": "港股", "us": "美股",
           "futures": "期货", "crypto": "加密"}
DEFAULT_CAPITAL = 1_000_000.0


def _market_of(code):
    s = (code or "").lower()
    if s.startswith("crypto"):
        return "crypto"
    if s[:2] in ("hk", "us"):
        return s[:2]
    if s.startswith("fu"):
        return "futures"
    return "cn"


class PaperTradingPlugin(StockPlugin):
    name = "模拟交易"
    order = 20

    def __init__(self, api):
        super().__init__(api)
        self._path = api.storage_path("paper_trading.json")
        self._data = {"accounts": {}}
        self._last_px = {}          # code -> 最近现价（tick/分析更新）
        self._load()

    # ---------------- 持久化 ----------------
    def _load(self):
        try:
            with open(self._path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("accounts"), dict):
                self._data = d
        except (FileNotFoundError, ValueError):
            pass
        except Exception:
            self.api.log.exception("模拟交易数据读取失败(按空处理)")

    def _save(self):
        try:
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False)
            import os
            os.replace(tmp, self._path)
        except Exception:
            self.api.log.exception("模拟交易数据保存失败")

    def _acc(self, market):
        accs = self._data["accounts"]
        if market not in accs:
            accs[market] = {"capital": DEFAULT_CAPITAL,
                            "cash": DEFAULT_CAPITAL,
                            "positions": {}, "orders": [],
                            "realized": 0.0}
        return accs[market]

    # ---------------- 交易 ----------------
    def _fee(self, market, amount, side):
        if market == "cn":
            fee = max(5.0, amount * 0.00025)
            if side == "SELL":
                fee += amount * 0.0005      # 印花税
            return fee
        return amount * 0.0002

    def _trade(self, side):
        res = self.api.current_result
        code = self.api.current_code
        if not res or not code:
            messagebox.showinfo("模拟交易", "请先分析一只股票")
            return
        q = res.get("quote") or {}
        px = self._last_px.get(code) or q.get("price") or 0
        if px <= 0:
            messagebox.showwarning("模拟交易", "无有效现价")
            return
        try:
            vol = float(self._vol_var.get())
        except (TypeError, ValueError):
            vol = 0
        if vol <= 0:
            messagebox.showwarning("模拟交易", "请输入数量")
            return
        mk = _market_of(code)
        acc = self._acc(mk)
        pos = acc["positions"].get(code)
        amt = px * vol
        fee = self._fee(mk, amt, side)
        if side == "BUY":
            if amt + fee > acc["cash"]:
                messagebox.showwarning(
                    "模拟交易", f"现金不足：需 {amt + fee:,.0f}，"
                    f"可用 {acc['cash']:,.0f}")
                return
            acc["cash"] -= amt + fee
            if pos:
                tv = pos["volume"] + vol
                pos["avg_cost"] = (pos["avg_cost"] * pos["volume"] + amt
                                   + fee) / tv
                pos["volume"] = tv
            else:
                acc["positions"][code] = {
                    "name": self.api.current_name or code,
                    "volume": vol, "avg_cost": (amt + fee) / vol}
        else:
            if not pos or pos["volume"] < vol:
                messagebox.showwarning("模拟交易", "持仓不足")
                return
            pnl = (px - pos["avg_cost"]) * vol - fee
            acc["cash"] += amt - fee
            acc["realized"] = acc.get("realized", 0.0) + pnl
            pos["volume"] -= vol
            if pos["volume"] <= 1e-9:
                del acc["positions"][code]
        acc["orders"].insert(0, {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "code": code,
            "side": side, "price": px, "volume": vol, "fee": round(fee, 2)})
        acc["orders"] = acc["orders"][:200]
        self._last_px[code] = px
        self._save()
        self._refresh()
        self.api.set_status(
            f"模拟{'买入' if side == 'BUY' else '卖出'} {code} "
            f"{vol:g} @ {px:.2f}（{MARKETS[mk]}账户）")
        self.api.rerender()

    def _quick_vol(self, frac):
        """按可用现金比例填数量（买入）/持仓比例（卖出由用户自定）。"""
        res = self.api.current_result
        code = self.api.current_code
        if not res or not code:
            return
        px = self._last_px.get(code) or (res.get("quote") or {}).get("price")
        if not px:
            return
        acc = self._acc(_market_of(code))
        vol = acc["cash"] * frac / px
        if _market_of(code) == "cn":
            vol = int(vol // 100) * 100
        self._vol_var.set(f"{vol:g}")

    # ---------------- 面板 ----------------
    def build_panel(self, parent):
        c = self.api.colors()
        bg = c.get("PANEL_BG", "#151a21")
        fg = c.get("FG_MAIN", "#e6edf3")
        dim = c.get("AXIS_TXT", "#64748b")
        up, dn = c.get("UP", "#ff2d2d"), c.get("DOWN", "#00e676")
        frm = tk.Frame(parent, bg=bg)
        self._frm = frm
        head = tk.Frame(frm, bg=bg)
        head.pack(fill="x", padx=6, pady=(6, 2))
        tk.Label(head, text="模拟交易", bg=bg, fg=c.get("ACCENT", fg),
                 font=("Microsoft YaHei", 11, "bold")).pack(side="left")
        self._acc_var = tk.StringVar()
        tk.Label(head, textvariable=self._acc_var, bg=bg, fg=dim,
                 font=("Microsoft YaHei", 8)).pack(side="right")

        row = tk.Frame(frm, bg=bg)
        row.pack(fill="x", padx=6, pady=2)
        tk.Label(row, text="数量", bg=bg, fg=fg,
                 font=("Microsoft YaHei", 9)).pack(side="left")
        self._vol_var = tk.StringVar(value="100")
        tk.Entry(row, textvariable=self._vol_var, width=9,
                 bg=c.get("FIELD_BG", bg), fg=fg,
                 insertbackground=fg, relief="flat").pack(side="left", padx=4)
        for txt, frac in (("25%", 0.25), ("50%", 0.5), ("全仓", 0.98)):
            tk.Button(row, text=txt, command=lambda f=frac: self._quick_vol(f),
                      bg=c.get("BTN_BG", bg), fg=c.get("BTN_FG", fg),
                      relief="flat", font=("Microsoft YaHei", 8),
                      cursor="hand2").pack(side="left", padx=2)

        btns = tk.Frame(frm, bg=bg)
        btns.pack(fill="x", padx=6, pady=2)
        tk.Button(btns, text="买入", command=lambda: self._trade("BUY"),
                  bg=up, fg="#ffffff", relief="flat",
                  font=("Microsoft YaHei", 9, "bold"),
                  cursor="hand2").pack(side="left", expand=True, fill="x",
                                       padx=(0, 3))
        tk.Button(btns, text="卖出", command=lambda: self._trade("SELL"),
                  bg=dn, fg="#ffffff", relief="flat",
                  font=("Microsoft YaHei", 9, "bold"),
                  cursor="hand2").pack(side="left", expand=True, fill="x",
                                       padx=(3, 0))

        self._sum_var = tk.StringVar()
        tk.Label(frm, textvariable=self._sum_var, bg=bg, fg=fg,
                 font=("Consolas", 9), justify="left",
                 anchor="w").pack(fill="x", padx=6, pady=2)

        cols = ("code", "vol", "cost", "px", "pnl")
        self._tv = ttk.Treeview(frm, columns=cols, show="headings", height=6)
        for col, h, w in zip(cols, ("持仓", "数量", "成本", "现价", "浮盈"),
                             (86, 60, 66, 66, 80)):
            self._tv.heading(col, text=h)
            self._tv.column(col, width=w, anchor="e" if col != "code" else "w")
        self._tv.pack(fill="both", expand=True, padx=6, pady=2)
        self._tv.tag_configure("up", foreground=up)
        self._tv.tag_configure("dn", foreground=dn)

        tk.Label(frm, text="最近委托", bg=bg, fg=dim,
                 font=("Microsoft YaHei", 8)).pack(anchor="w", padx=6)
        self._ord_txt = tk.Text(frm, height=5, bg=c.get("LOG_BG", bg), fg=fg,
                                font=("Consolas", 8), relief="flat",
                                state="disabled", wrap="none")
        self._ord_txt.pack(fill="x", padx=6, pady=(0, 4))
        self._ord_txt.tag_configure("BUY", foreground=up)
        self._ord_txt.tag_configure("SELL", foreground=dn)

        foot = tk.Frame(frm, bg=bg)
        foot.pack(fill="x", padx=6, pady=(0, 6))
        tk.Button(foot, text="本金/重置", command=self._settings,
                  bg=c.get("BTN_BG", bg), fg=c.get("BTN_FG", fg),
                  relief="flat", font=("Microsoft YaHei", 8),
                  cursor="hand2").pack(side="left")
        tk.Label(foot, text="模拟撮合·按现价即时成交·含基础费率",
                 bg=bg, fg=dim,
                 font=("Microsoft YaHei", 8)).pack(side="right")
        self._refresh()
        return frm

    def _settings(self):
        code = self.api.current_code
        mk = _market_of(code) if code else "cn"
        acc = self._acc(mk)
        dlg = tk.Toplevel(self._frm)
        dlg.title(f"{MARKETS[mk]}模拟账户")
        dlg.configure(bg=self.api.colors().get("DARK_BG", "#0b0e11"))
        dlg.transient(self._frm.winfo_toplevel())
        dlg.geometry("320x150")
        c = self.api.colors()
        tk.Label(dlg, text=f"账户：{MARKETS[mk]}（分市场独立）",
                 bg=c.get("DARK_BG"), fg=c.get("FG_MAIN"),
                 font=("Microsoft YaHei", 9)).pack(padx=10, pady=(10, 4))
        v = tk.StringVar(value=f"{acc['capital']:g}")
        tk.Entry(dlg, textvariable=v, width=18).pack(padx=10)

        def apply(reset=False):
            try:
                cap = float(v.get())
            except ValueError:
                return
            if cap <= 0:
                return
            if reset:
                self._data["accounts"][mk] = {
                    "capital": cap, "cash": cap, "positions": {},
                    "orders": [], "realized": 0.0}
            else:
                diff = cap - acc["capital"]
                acc["capital"] = cap
                acc["cash"] += diff
            self._save()
            self._refresh()
            dlg.destroy()
        bf = tk.Frame(dlg, bg=c.get("DARK_BG"))
        bf.pack(pady=8)
        tk.Button(bf, text="调整本金", command=lambda: apply(False)).pack(
            side="left", padx=4)
        tk.Button(bf, text="重置账户", command=lambda: apply(True)).pack(
            side="left", padx=4)

    def _refresh(self):
        if not getattr(self, "_tv", None):
            return
        try:
            if not self._tv.winfo_exists():
                return
        except tk.TclError:
            return
        code = self.api.current_code
        mk = _market_of(code) if code else "cn"
        acc = self._acc(mk)
        self._acc_var.set(f"{MARKETS[mk]}账户")
        mv = 0.0
        self._tv.delete(*self._tv.get_children())
        for pc, pos in acc["positions"].items():
            px = self._last_px.get(pc) or pos["avg_cost"]
            pnl = (px - pos["avg_cost"]) * pos["volume"]
            mv += px * pos["volume"]
            self._tv.insert("", "end", values=(
                f"{pos.get('name') or pc}", f"{pos['volume']:g}",
                f"{pos['avg_cost']:.2f}", f"{px:.2f}",
                f"{pnl:+,.0f}"), tags=("up" if pnl >= 0 else "dn",))
        equity = acc["cash"] + mv
        self._sum_var.set(
            f"净值 {equity:,.0f}  现金 {acc['cash']:,.0f}\n"
            f"已实现 {acc.get('realized', 0):+,.0f}  "
            f"总收益 {(equity / acc['capital'] - 1) * 100:+.2f}%")
        self._ord_txt.config(state="normal")
        self._ord_txt.delete("1.0", "end")
        for o in acc["orders"][:30]:
            self._ord_txt.insert(
                "end",
                f"{o['ts'][5:]} {'买' if o['side'] == 'BUY' else '卖'} "
                f"{o['code']} {o['volume']:g}@{o['price']:.2f}\n",
                (o["side"],))
        self._ord_txt.config(state="disabled")

    # ---------------- 钩子 ----------------
    def on_analysis(self, result):
        code = (result or {}).get("full_code")
        px = ((result or {}).get("quote") or {}).get("price")
        if code and px:
            self._last_px[code] = px
        self._refresh()

    def on_tick(self, quote):
        code = self.api.current_code
        if code and quote and quote.get("price"):
            self._last_px[code] = quote["price"]
        self._refresh()

    def on_close(self):
        self._save()