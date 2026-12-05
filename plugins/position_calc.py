# -*- coding: utf-8 -*-
"""仓位计算器插件（v7.5.28）：按「单笔风险占比」反推仓位——
入场价/止损价/目标价 + 总资金 + 风险% → 股数/金额/占比/盈亏比 R:R。
A股自动整手（100股）；其它市场允许小数。纯计算工具，不下单。
"""
import tkinter as tk

from .base import StockPlugin


class PositionCalcPlugin(StockPlugin):
    name = "仓位计算"
    order = 40

    def build_panel(self, parent):
        c = self.api.colors()
        bg = c.get("PANEL_BG", "#151a21")
        fg = c.get("FG_MAIN", "#e6edf3")
        dim = c.get("AXIS_TXT", "#64748b")
        frm = tk.Frame(parent, bg=bg)
        self._frm = frm
        tk.Label(frm, text="仓位计算（风险定仓）", bg=bg,
                 fg=c.get("ACCENT", fg),
                 font=("Microsoft YaHei", 11, "bold")).pack(
                     anchor="w", padx=6, pady=(6, 2))
        self._vars = {}
        grid = tk.Frame(frm, bg=bg)
        grid.pack(fill="x", padx=6, pady=2)
        rows = (("capital", "总资金", "1000000"),
                ("risk", "单笔风险%", "1.0"),
                ("entry", "入场价", ""),
                ("stop", "止损价", ""),
                ("target", "目标价(可空)", ""))
        for i, (key, lab, dft) in enumerate(rows):
            tk.Label(grid, text=lab, bg=bg, fg=fg,
                     font=("Microsoft YaHei", 9)).grid(
                         row=i, column=0, sticky="w", pady=2)
            v = tk.StringVar(value=dft)
            self._vars[key] = v
            tk.Entry(grid, textvariable=v, width=14,
                     bg=c.get("FIELD_BG", bg), fg=fg, insertbackground=fg,
                     relief="flat").grid(row=i, column=1, sticky="w",
                                         padx=6, pady=2)
        bf = tk.Frame(frm, bg=bg)
        bf.pack(fill="x", padx=6, pady=4)
        tk.Button(bf, text="计算", command=self._calc,
                  bg=c.get("BTN_BG", bg), fg=c.get("BTN_FG", fg),
                  relief="flat", font=("Microsoft YaHei", 9),
                  cursor="hand2").pack(side="left")
        tk.Button(bf, text="入场价=现价", command=self._fill_px,
                  bg=c.get("BTN_BG", bg), fg=c.get("BTN_FG", fg),
                  relief="flat", font=("Microsoft YaHei", 8),
                  cursor="hand2").pack(side="left", padx=4)
        self._out = tk.Text(frm, height=9, bg=c.get("LOG_BG", bg), fg=fg,
                            font=("Consolas", 9), relief="flat",
                            state="disabled", wrap="word")
        self._out.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        tk.Label(frm, text="股数 = 资金×风险% ÷ |入场−止损|；A股整手取整",
                 bg=bg, fg=dim, font=("Microsoft YaHei", 8),
                 wraplength=260, justify="left").pack(anchor="w", padx=6,
                                                      pady=(0, 6))
        self._fill_px()
        return frm

    def _fill_px(self):
        res = self.api.current_result
        px = ((res or {}).get("quote") or {}).get("price")
        if px:
            self._vars["entry"].set(f"{px:g}")

    def _calc(self):
        def fv(key):
            try:
                return float(self._vars[key].get())
            except (TypeError, ValueError):
                return None
        cap, risk = fv("capital"), fv("risk")
        entry, stop, target = fv("entry"), fv("stop"), fv("target")
        lines = []
        if not cap or cap <= 0 or risk is None or risk <= 0:
            lines.append("请填写有效的总资金与风险%")
        elif not entry or entry <= 0 or not stop or stop <= 0:
            lines.append("请填写有效的入场价与止损价")
        elif abs(entry - stop) < 1e-9:
            lines.append("入场价与止损价不能相同")
        else:
            risk_amt = cap * risk / 100.0
            per_share = abs(entry - stop)
            vol = risk_amt / per_share
            code = self.api.current_code or ""
            if code[:2] in ("sh", "sz", "bj"):
                vol = int(vol // 100) * 100
            amt = vol * entry
            lines.append(f"单笔风险额  {risk_amt:,.0f}")
            lines.append(f"每股风险    {per_share:.3f}")
            lines.append(f"建议股数    {vol:,.0f}")
            lines.append(f"建仓金额    {amt:,.0f}（{amt / cap * 100:.1f}% 仓位）")
            lines.append(f"止损亏损    {(entry - stop) * vol:,.0f}"
                         f"（{(entry - stop) / entry * 100:+.2f}%）")
            if target and target > 0:
                rr = abs(target - entry) / per_share
                lines.append(f"盈亏比 R:R  {rr:.2f} : 1")
                lines.append(f"目标盈利    {(target - entry) * vol:,.0f}"
                             f"（{(target - entry) / entry * 100:+.2f}%）")
                if rr < 2:
                    lines.append("⚠ R:R < 2，赔率偏低，谨慎参与")
            if amt > cap:
                lines.append("⚠ 建仓金额超过总资金（需融资或降风险%）")
        self._out.config(state="normal")
        self._out.delete("1.0", "end")
        self._out.insert("end", "\n".join(lines))
        self._out.config(state="disabled")

    def on_analysis(self, result):
        self._fill_px()