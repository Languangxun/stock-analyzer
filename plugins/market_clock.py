# -*- coding: utf-8 -*-
"""市场时钟插件（v7.5.28）：五市场交易时段状态 + 下一开/闭市倒计时
（北京时间近似口径，与宿主 _market_live_session 一致；节假日不识别，
以交易所公告为准）。30 秒自刷新。
"""
import time
import tkinter as tk

from .base import StockPlugin

# 市场 -> (显示名, 北京时间时段描述)
SESSIONS = {
    "cn": ("A股", "09:30-11:30 / 13:00-15:00"),
    "hk": ("港股", "09:30-12:00 / 13:00-16:00"),
    "us": ("美股", "21:30-次日05:00（夏令21:30起）"),
    "futures": ("期货", "09:00-15:00 / 21:00-次日02:30"),
    "crypto": ("加密", "7×24（UTC 日切）"),
}


def _next_event(mk):
    """下一开/闭市事件倒计时（分钟级近似；返回 (事件, 分钟) 或 None）。"""
    import stock_gui as sg
    lt = time.localtime()
    hm, wd = lt.tm_hour * 100 + lt.tm_min, lt.tm_wday
    now_open = sg._market_live_session(mk)

    def mins(h, m, day_offset=0):
        return ((h * 60 + m) - (lt.tm_hour * 60 + lt.tm_min)
                + day_offset * 1440)

    if mk == "crypto":
        # UTC 日切 = 北京 08:00
        d = mins(8, 0, 1 if hm >= 800 else 0)
        return ("UTC日切", d)
    if mk == "cn":
        if now_open:
            return ("午间休市" if hm < 1130 else "收盘",
                    mins(11, 30) if hm < 1130 else mins(15, 0))
        if wd < 5 and hm < 930:
            return ("开盘", mins(9, 30))
        if wd < 5 and 1130 <= hm < 1300:
            return ("开盘", mins(13, 0))
        return ("开盘", mins(9, 30, 1 if hm >= 1500 or wd >= 4 else 0))
    if mk == "hk":
        if now_open:
            return ("午休" if hm < 1200 else "收盘",
                    mins(12, 0) if hm < 1200 else mins(16, 0))
        if wd < 5 and hm < 930:
            return ("开盘", mins(9, 30))
        if wd < 5 and 1200 <= hm < 1300:
            return ("开盘", mins(13, 0))
        return ("开盘", mins(9, 30, 1))
    if mk == "us":
        if now_open:
            return ("收盘", mins(5, 0, 1 if hm >= 2130 else 0))
        if wd < 5 and hm >= 500:
            return ("开盘", mins(21, 30))
        return ("开盘", mins(21, 30, 1))
    if mk == "futures":
        if now_open:
            if hm >= 2100 or hm < 230:
                return ("夜盘收", mins(2, 30, 1 if hm >= 2100 else 0))
            return ("日盘收", mins(15, 0))
        if wd < 5 and hm < 900:
            return ("开盘", mins(9, 0))
        if wd < 5 and 1500 <= hm < 2100:
            return ("夜盘开", mins(21, 0))
        return ("开盘", mins(9, 0, 1))
    return None


class MarketClockPlugin(StockPlugin):
    name = "市场时钟"
    order = 50

    def build_panel(self, parent):
        c = self.api.colors()
        bg = c.get("PANEL_BG", "#151a21")
        fg = c.get("FG_MAIN", "#e6edf3")
        dim = c.get("AXIS_TXT", "#64748b")
        frm = tk.Frame(parent, bg=bg)
        self._frm = frm
        tk.Label(frm, text="市场时钟（北京时间）", bg=bg,
                 fg=c.get("ACCENT", fg),
                 font=("Microsoft YaHei", 11, "bold")).pack(
                     anchor="w", padx=6, pady=(6, 2))
        self._txt = tk.Text(frm, height=12, bg=bg, fg=fg,
                            font=("Consolas", 9), relief="flat",
                            state="disabled", wrap="none")
        self._txt.pack(fill="both", expand=True, padx=6, pady=4)
        self._txt.tag_configure("open", foreground=c.get("UP", "#ff2d2d"))
        self._txt.tag_configure("closed", foreground=dim)
        tk.Label(frm, text="时段为常规近似，节假日以交易所公告为准",
                 bg=bg, fg=dim, font=("Microsoft YaHei", 8)).pack(
                     anchor="w", padx=6, pady=(0, 6))
        self._tick()
        return frm

    def _tick(self):
        try:
            if not self._txt.winfo_exists():
                return
        except tk.TclError:
            return
        import stock_gui as sg
        lines = []
        self._txt.config(state="normal")
        self._txt.delete("1.0", "end")
        for mk, (label, sess) in SESSIONS.items():
            op = sg._market_live_session(mk)
            ev = _next_event(mk)
            ev_txt = ""
            if ev:
                name, mins = ev
                if mins is not None and mins >= 0:
                    ev_txt = f"  {name} {mins // 60}时{mins % 60:02d}分后"
            self._txt.insert(
                "end",
                f"{'●' if op else '○'} {label:<4} "
                f"{'交易中' if op else '休市'}{ev_txt}\n"
                f"    {sess}\n",
                ("open" if op else "closed",))
        self._txt.config(state="disabled")
        self._frm.after(30000, self._tick)