# -*- coding: utf-8 -*-
"""价格提醒插件（v7.5.28）：对任意标的设「≥/≤ 目标价」提醒，
行情 tick 命中即弹窗+响铃+状态栏提示（一次性触发，可重新武装）。
数据存 plugins/_data/price_alerts.json。
"""
import json
import time
import tkinter as tk
from tkinter import ttk, messagebox

from .base import StockPlugin


class PriceAlertPlugin(StockPlugin):
    name = "价格提醒"
    order = 30

    def __init__(self, api):
        super().__init__(api)
        self._path = api.storage_path("price_alerts.json")
        self._alerts = []
        self._load()

    def _load(self):
        try:
            with open(self._path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, list):
                self._alerts = [a for a in d if isinstance(a, dict)
                                and a.get("code") and a.get("price")]
        except (FileNotFoundError, ValueError):
            pass
        except Exception:
            self.api.log.exception("价格提醒读取失败(按空处理)")

    def _save(self):
        try:
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._alerts, f, ensure_ascii=False)
            import os
            os.replace(tmp, self._path)
        except Exception:
            self.api.log.exception("价格提醒保存失败")

    # ---------------- 面板 ----------------
    def build_panel(self, parent):
        c = self.api.colors()
        bg = c.get("PANEL_BG", "#151a21")
        fg = c.get("FG_MAIN", "#e6edf3")
        dim = c.get("AXIS_TXT", "#64748b")
        frm = tk.Frame(parent, bg=bg)
        self._frm = frm
        tk.Label(frm, text="价格提醒", bg=bg, fg=c.get("ACCENT", fg),
                 font=("Microsoft YaHei", 11, "bold")).pack(
                     anchor="w", padx=6, pady=(6, 2))
        row = tk.Frame(frm, bg=bg)
        row.pack(fill="x", padx=6, pady=2)
        self._code_var = tk.StringVar()
        tk.Entry(row, textvariable=self._code_var, width=10,
                 bg=c.get("FIELD_BG", bg), fg=fg, insertbackground=fg,
                 relief="flat").pack(side="left")
        self._op_var = tk.StringVar(value="≥")
        ttk.Combobox(row, textvariable=self._op_var, width=3,
                     state="readonly", values=("≥", "≤")).pack(
                         side="left", padx=3)
        self._px_var = tk.StringVar()
        tk.Entry(row, textvariable=self._px_var, width=9,
                 bg=c.get("FIELD_BG", bg), fg=fg, insertbackground=fg,
                 relief="flat").pack(side="left")
        tk.Button(row, text="添加", command=self._add,
                  bg=c.get("BTN_BG", bg), fg=c.get("BTN_FG", fg),
                  relief="flat", font=("Microsoft YaHei", 8),
                  cursor="hand2").pack(side="left", padx=4)
        tk.Label(frm, text="代码留空=当前分析标的；触发后一次性失效，可重新添加",
                 bg=bg, fg=dim, font=("Microsoft YaHei", 8),
                 wraplength=260, justify="left").pack(anchor="w", padx=6)
        cols = ("code", "cond", "state")
        self._tv = ttk.Treeview(frm, columns=cols, show="headings", height=8)
        for col, h, w in zip(cols, ("标的", "条件", "状态"), (110, 90, 70)):
            self._tv.heading(col, text=h)
            self._tv.column(col, width=w, anchor="w")
        self._tv.pack(fill="both", expand=True, padx=6, pady=4)
        self._tv.tag_configure("hit", foreground=c.get("UP", "#ff2d2d"))
        bf = tk.Frame(frm, bg=bg)
        bf.pack(fill="x", padx=6, pady=(0, 6))
        tk.Button(bf, text="删除选中", command=self._del,
                  bg=c.get("BTN_BG", bg), fg=c.get("BTN_FG", fg),
                  relief="flat", font=("Microsoft YaHei", 8),
                  cursor="hand2").pack(side="left")
        tk.Button(bf, text="重新武装", command=self._rearm,
                  bg=c.get("BTN_BG", bg), fg=c.get("BTN_FG", fg),
                  relief="flat", font=("Microsoft YaHei", 8),
                  cursor="hand2").pack(side="left", padx=4)
        self._refresh()
        return frm

    def _add(self):
        code = self._code_var.get().strip() or self.api.current_code
        if not code:
            messagebox.showinfo("价格提醒", "请先分析股票或填写代码")
            return
        try:
            px = float(self._px_var.get())
        except (TypeError, ValueError):
            messagebox.showwarning("价格提醒", "目标价需为数字")
            return
        if px <= 0:
            return
        self._alerts.append({
            "code": code, "name": self.api.current_name or code,
            "op": self._op_var.get(), "price": px, "hit": False,
            "created": time.strftime("%Y-%m-%d %H:%M")})
        self._save()
        self._refresh()
        self.api.set_status(f"已添加提醒：{code} {self._op_var.get()} {px:g}")

    def _del(self):
        sel = self._tv.selection()
        if not sel:
            return
        idxs = sorted((int(i) for i in sel), reverse=True)
        for i in idxs:
            if 0 <= i < len(self._alerts):
                del self._alerts[i]
        self._save()
        self._refresh()

    def _rearm(self):
        sel = self._tv.selection()
        for i in sel:
            k = int(i)
            if 0 <= k < len(self._alerts):
                self._alerts[k]["hit"] = False
        self._save()
        self._refresh()

    def _refresh(self):
        if not getattr(self, "_tv", None):
            return
        try:
            if not self._tv.winfo_exists():
                return
        except tk.TclError:
            return
        self._tv.delete(*self._tv.get_children())
        for i, a in enumerate(self._alerts):
            self._tv.insert("", "end", iid=str(i), values=(
                f"{a.get('name') or a['code']}",
                f"{a['op']} {a['price']:g}",
                "已触发" if a.get("hit") else "监控中"),
                tags=("hit",) if a.get("hit") else ())

    # ---------------- 钩子 ----------------
    def _check(self, code, px):
        if not code or not px:
            return
        fired = []
        for a in self._alerts:
            if a.get("hit") or a["code"] != code:
                continue
            ok = px >= a["price"] if a["op"] == "≥" else px <= a["price"]
            if ok:
                a["hit"] = True
                a["hit_ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
                fired.append(a)
        if fired:
            self._save()
            self._refresh()
            msgs = "\n".join(f"{a['code']} 现价 {px:g} {a['op']} "
                             f"目标 {a['price']:g}" for a in fired)
            self.api.set_status(f"🔔 价格提醒触发：{msgs}")
            try:
                self._frm.bell()
            except Exception:
                pass
            messagebox.showinfo("价格提醒 🔔", msgs)

    def on_analysis(self, result):
        code = (result or {}).get("full_code")
        px = ((result or {}).get("quote") or {}).get("price")
        self._check(code, px)
        self._refresh()

    def on_tick(self, quote):
        self._check(self.api.current_code,
                    (quote or {}).get("price"))

    def on_close(self):
        self._save()