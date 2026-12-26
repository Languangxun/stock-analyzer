# -*- coding: utf-8 -*-
"""PySide6 完整渲染模式（v7.8.0，可选渲染，可替代 Tkinter；原 Tk 模式保留兼容）。

启动入口：stock_launcher.py 按 --renderer / STOCK_RENDERER / ini [ui] renderer
路由到 Qt（本模块）或 Tkinter（stock_gui.run_tk）；未安装 PySide6 时尝试
PyQt6（同 API），都不可用或启动异常自动回退 Tkinter。

设计：
- 唯一算法源仍是 stock_gui.py（analyze / slice_view / 消融 / 数据源 / 工具）。
- Qt 侧完整复刻主界面结构：顶栏（代码/分析/市场/周期/K线数/均线/指标/
  画线/分屏/工具/设置）、左侧自选池、中部图表布局标签页 + 工具标签页 +
  新标签页、右侧栏（预测参考/盘口/数据表格/AI Agent/Fuyao盘面/画线指导）、
  底部状态与日志；图表为 QPainter 矢量绘制（缩放/平移/未来留白/十字光标/
  画线/信号/预测幽灵/成交量/指标副图），后台线程执行分析不阻塞 UI。
"""
from __future__ import annotations

import configparser
import html as _html
import json
import math
import os
import sys
import tempfile
import threading
import time

# 优先 PySide6；未安装本机允许 PyQt6 同 API 备选
_QT_BACKEND = ""
try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Signal
    _QT_BACKEND = "PySide6"
except Exception:
    try:
        from PyQt6 import QtCore, QtGui, QtWidgets
        from PyQt6.QtCore import pyqtSignal as Signal
        _QT_BACKEND = "PyQt6"
    except Exception:
        QtCore = QtGui = QtWidgets = None
        Signal = None
        _QT_BACKEND = ""

QT_AVAILABLE = QtWidgets is not None
# v7.7.4：全局字体回退（MainWindow._apply_style 启动时刷新，ChartWidget 复用）
_UI_FONT_FAMILY = "Microsoft YaHei"
_MONO_FONT_FAMILY = "Consolas"
HERE = os.path.dirname(os.path.abspath(__file__))
INI_PATH = os.path.join(HERE, "stock_gui.ini")

TOOL_DEFS = (
    ("信号胜率", "策略回测 · 收益曲线 · 交易明细"),
    ("基本面", "历史财报关键指标与规则分析"),
    ("数据工具", "缓存清洗 · 数据回填 · 消融数据 · 回测导出"),
    ("策略工坊", "外部策略 · 按市场应用与编辑"),
    ("热力图", "全市场行业×个股矩形树图"),
    ("行业强度", "20日超额×5日强度变化矩阵"),
    ("多股同屏", "1/2/4 屏自选股K线对比"),
)
IND_NAMES = ("MACD", "KDJ", "RSI", "ADX", "量比", "CCI", "WR",
             "BIAS", "OBV", "MFI", "ROC", "PSY", "ATR")
MARKET_LABELS = {"cn": "A股", "hk": "港股", "us": "美股",
                 "futures": "期货", "crypto": "加密"}
MINUTE_VIEWS = ("日K", "分时", "1分K", "5分K", "15分K", "30分K", "60分K")

# Qt 端「纯黑传统交易所」终端色板（v7.8.1 修订）：
# 纯黑画布 + 深灰分层面板 + 细钢灰边线 + 琥珀高亮；行情语义色
# （涨跌/均线/BOLL/预测）仍由 ini/Tk 主题同步，不改用户自定义配色。
C_BG = "#000000"
C_PANEL = "#080808"
C_FIELD = "#101010"
C_HEADER = "#151515"
C_EDGE = "#5c5c5c"
C_GRID = "#2e2e2e"
C_GUIDE = "#5a5a5a"
C_BORDER = "#3a3a3a"
C_HOVER = "#242424"
C_AXIS = "#b8b8b8"
C_TITLE = "#f2f2f2"
C_CROSS = "#ffff00"
C_UP = "#ff2d2d"
C_DOWN = "#00e676"
C_ACCENT = "#f0c419"
C_GOLD = "#ffee00"
C_PRED = "#40c4ff"
C_GHOST = "#ffffff"
C_DRAW = "#00ffff"
C_SEL = "#35350a"
C_LOG = "#000000"
C_ORANGE = "#ffb000"
C_BLUE = "#00b7ff"
C_PURPLE = "#ff7ae0"
C_MA = {5: "#ffb000", 10: "#00d4ff", 20: "#ff7ae0", 60: "#ffee00"}
C_BOLL = {"up": "#ffee00", "mid": "#ff7ae0", "low": "#ffee00"}


def load_palette_from_ini():
    """按旧版 Tk 主题/自定义色（stock_gui.ini [ui]）同步 Qt 全局配色。"""
    global C_BG, C_PANEL, C_FIELD, C_HEADER, C_EDGE, C_GRID, C_GUIDE
    global C_BORDER, C_HOVER, C_AXIS, C_TITLE, C_CROSS, C_UP, C_DOWN
    global C_ACCENT, C_GOLD, C_PRED, C_GHOST, C_DRAW, C_SEL, C_LOG
    global C_ORANGE, C_BLUE, C_PURPLE, C_MA, C_BOLL
    try:
        cp = _read_ini()
        theme = (cp.get("ui", "theme", fallback="contrast") or "contrast")
        updown = (cp.get("ui", "updown", fallback="red_up") or "red_up")
        sg = _sg()
        t = dict(sg.THEMES.get(theme, sg.THEMES.get("contrast",
                                                     sg.THEMES["dark"])))
        if updown == "green_up":
            t["UP"], t["DOWN"] = t["DOWN"], t["UP"]
        C_BG = t.get("BG", "#000000")
        C_PANEL = t.get("PANEL_BG", "#0a0a0a")
        C_FIELD = t.get("FIELD_BG", "#111111")
        C_GRID = t.get("GRID_C", "#3a3a3a")
        C_GUIDE = t.get("GUIDE_C", "#6b6b6b")
        C_BORDER = t.get("BORDER", "#ffffff")
        C_HOVER = t.get("HOVER_BG", "#2a2a2a")
        C_AXIS = t.get("AXIS_TXT", "#ffffff")
        C_TITLE = t.get("TITLE_TXT", "#ffffff")
        C_CROSS = t.get("CROSS_C", "#ffff00")
        C_UP = t.get("UP", "#ff2d2d")
        C_DOWN = t.get("DOWN", "#00e676")
        C_ACCENT = t.get("ACCENT", "#ffee00")
        C_GOLD = t.get("C_GOLD", "#ffee00")
        C_PRED = t.get("PRED_C", "#40c4ff")
        C_GHOST = t.get("TPRED_C", "#ffffff")
        C_DRAW = t.get("DRAW_C", "#00ffff")
        C_SEL = t.get("SEL_BG", "#555500")
        C_LOG = t.get("LOG_BG", "#000000")
        C_ORANGE = t.get("C_ORANGE", "#ffb000")
        C_BLUE = t.get("C_BLUE", "#00b7ff")
        C_PURPLE = t.get("C_PURPLE", "#ff7ae0")
        # 深色主题下 Qt 终端外壳保持纯黑底，仅用深灰分层 + 细钢灰边线 +
        # 琥珀高亮做出传统交易所层次（保留上方从 ini 同步的涨跌/均线/
        # BOLL/十字光标等行情语义色）；显式浅色主题仍沿用原浅色配色。
        if theme != "light":
            C_BG = "#000000"
            C_PANEL = "#080808"
            C_FIELD = "#101010"
            C_HEADER = "#151515"
            C_EDGE = "#5c5c5c"
            C_GRID = "#2e2e2e"
            C_GUIDE = "#5a5a5a"
            C_BORDER = "#3a3a3a"
            C_HOVER = "#242424"
            C_AXIS = "#b8b8b8"
            C_TITLE = "#f2f2f2"
            C_ACCENT = "#f0c419"
            C_SEL = "#35350a"
            C_LOG = "#000000"
        else:
            C_HEADER = C_PANEL
            C_EDGE = C_BORDER
        mc = dict(t.get("MA_COLORS") or {})
        C_MA = {5: mc.get(5, "#ffb000"), 10: mc.get(10, "#00d4ff"),
                20: mc.get(20, "#ff7ae0"), 60: mc.get(60, "#ffee00")}
        # 自定义颜色覆盖（与 Tk apply_theme 口径一致）
        raw_ma = (cp.get("ui", "ma_colors", fallback="") or "").strip()
        if raw_ma:
            try:
                for part in raw_ma.split(";"):
                    if "=" in part:
                        k, v = part.split("=", 1)
                        k = int(k)
                        if k in C_MA:
                            C_MA[k] = v.strip()
            except Exception:
                pass
        bc = {"up": C_GOLD, "mid": C_PURPLE, "low": C_GOLD}
        raw_bl = (cp.get("ui", "boll_colors", fallback="") or "").strip()
        if raw_bl:
            try:
                for part in raw_bl.split(";"):
                    if "=" in part:
                        k, v = part.split("=", 1)
                        if k in bc:
                            bc[k] = v.strip()
            except Exception:
                pass
        C_BOLL = bc
    except Exception:
        pass


def backend_name() -> str:
    return _QT_BACKEND or "未安装"


def _pick_ui_font_family():
    """v7.7.3：挑一个可用的中文界面字体（对齐 Tk 的 9pt 观感）。"""
    fams = set()
    try:
        fams = set(QtGui.QFontDatabase.families())
    except Exception:
        pass
    for name in ("Microsoft YaHei", "Microsoft YaHei UI",
                 "Noto Sans CJK SC", "Source Han Sans SC",
                 "WenQuanYi Micro Hei", "SimHei", "Droid Sans Fallback"):
        if not fams or name in fams:
            return name
    return "Sans Serif"


def _pick_mono_family():
    fams = set()
    try:
        fams = set(QtGui.QFontDatabase.families())
    except Exception:
        pass
    for name in ("Consolas", "DejaVu Sans Mono", "Noto Sans Mono",
                 "Liberation Mono"):
        if not fams or name in fams:
            return name
    return "monospace"


def _sg():
    for name in ("stock_gui", "__main__"):
        m = sys.modules.get(name)
        if m is not None and hasattr(m, "analyze") and hasattr(m, "slice_view"):
            return m
    import stock_gui as sg
    return sg


def _read_ini():
    cp = configparser.ConfigParser()
    try:
        cp.read(INI_PATH, encoding="utf-8")
    except Exception:
        pass
    return cp


def _write_ini_atomic(cp):
    tmp = INI_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            cp.write(f)
        os.replace(tmp, INI_PATH)
        return True
    except Exception:
        return False


def _load_ini_codes(mk="cn"):
    cp = _read_ini()
    raw = cp.get("watchlist", f"codes_{mk}", fallback="") or ""
    return [c.strip() for c in raw.split(",") if c.strip()]


def _save_ini_codes(codes, mk="cn"):
    cp = _read_ini()
    if not cp.has_section("watchlist"):
        cp.add_section("watchlist")
    cp.set("watchlist", f"codes_{mk}", ",".join(codes))
    _write_ini_atomic(cp)


def _write_renderer_mode(mode: str) -> bool:
    cp = _read_ini()
    if not cp.has_section("ui"):
        cp.add_section("ui")
    cp.set("ui", "renderer", "pyside6" if mode == "pyside6" else "tk")
    return _write_ini_atomic(cp)


def _mix(c1, c2, t):
    a, b = QtGui.QColor(c1), QtGui.QColor(c2)
    t = max(0.0, min(1.0, float(t)))
    return QtGui.QColor(int(a.red() + (b.red() - a.red()) * t),
                        int(a.green() + (b.green() - a.green()) * t),
                        int(a.blue() + (b.blue() - a.blue()) * t))


def _lum(c):
    col = QtGui.QColor(c)
    return (0.299 * col.red() + 0.587 * col.green()
            + 0.114 * col.blue()) / 255.0


def _contrast_text(bg):
    return "#0b1220" if _lum(bg) > 0.58 else "#ffffff"


def _heat_color(chg, period="day"):
    """涨跌幅 → (QColor 填充, 对比文字色)，红涨绿跌，随 Qt 主题。"""
    try:
        x = float(chg or 0.0)
    except (TypeError, ValueError):
        x = 0.0
    light = _lum(C_BG) > 0.5
    neutral = _mix(C_PANEL, "#ffffff" if light else "#000000", 0.06)
    cap = {"day": 10.0, "5d": 18.0, "20d": 35.0}.get(period, 10.0)
    t = (min(abs(x), cap) / cap) ** 0.72
    base = C_UP if x >= 0 else C_DOWN
    fill = _mix(neutral, base, 0.14 + 0.86 * t)
    return fill, _contrast_text(fill.name())


def _breadth_color(b):
    """上涨占比 0~100 → 热力色（50 为中性）。"""
    try:
        v = float(b or 0.0)
    except (TypeError, ValueError):
        v = 0.0
    light = _lum(C_BG) > 0.5
    neutral = _mix(C_PANEL, "#ffffff" if light else "#000000", 0.06)
    t = (min(abs(v - 50.0), 50.0) / 50.0) ** 0.72
    base = C_UP if v >= 50.0 else C_DOWN
    fill = _mix(neutral, base, 0.14 + 0.86 * t)
    return fill, _contrast_text(fill.name())


def _fmt_big(v, sign=False):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "-"
    if x >= 1e12:
        return f"{x / 1e12:.2f}万亿"
    if x >= 1e8:
        s = f"{x / 1e8:.2f}亿"
        return ("+" + s) if sign and x > 0 else s
    if x >= 1e4:
        s = f"{x / 1e4:.1f}万"
        return ("+" + s) if sign and x > 0 else s
    s = f"{x:.0f}"
    return ("+" + s) if sign and x > 0 else s


def _squarify(nodes, x, y, w, h):
    """Squarified treemap 布局（与 Tk 版 `_squarify` 同口径）。"""
    items = []
    for k, v in (nodes or []):
        try:
            vv = float(v)
        except (TypeError, ValueError):
            continue
        if vv > 0:
            items.append((k, vv))
    if not items or w <= 0 or h <= 0:
        return []
    items.sort(key=lambda kv: -kv[1])
    total = sum(v for _, v in items)
    scale = (w * h) / total
    vals = [(k, v * scale) for k, v in items]
    out = []
    x0, y0, w0, h0 = float(x), float(y), float(w), float(h)
    i, n = 0, len(vals)

    def worst(row, side):
        s = sum(v for _, v in row)
        if s <= 0 or side <= 0:
            return float("inf")
        mx = max(v for _, v in row)
        mn = min(v for _, v in row)
        return max((side * side * mx) / (s * s),
                   (s * s) / (side * side * mn))

    while i < n and w0 > 0.01 and h0 > 0.01:
        side = min(w0, h0)
        row = [vals[i]]
        i += 1
        while i < n:
            trial = row + [vals[i]]
            if worst(trial, side) <= worst(row, side):
                row = trial
                i += 1
            else:
                break
        s = sum(v for _, v in row)
        if s <= 0:
            break
        if w0 >= h0:
            rw = min(w0, s / h0) if h0 > 0 else 0.0
            yy = y0
            for k, v in row:
                hh = (v / rw) if rw > 0 else 0.0
                out.append((k, x0, yy, rw, hh))
                yy += hh
            x0 += rw
            w0 -= rw
        else:
            rh = min(h0, s / w0) if w0 > 0 else 0.0
            xx = x0
            for k, v in row:
                ww = (v / rh) if rh > 0 else 0.0
                out.append((k, xx, y0, ww, rh))
                xx += ww
            y0 += rh
            h0 -= rh
    return out


def _heat_stock_text(st):
    to = st.get("turnover")
    txt = (f"{st.get('name') or st.get('code')}({st.get('code')})  "
           f"{float(st.get('chg') or 0):+.2f}%  价 "
           f"{float(st.get('price') or 0):.2f}  市值 "
           f"{_fmt_big(st.get('mktcap'))}  行业 "
           f"{st.get('industry') or st.get('sector') or ''}")
    if to is not None:
        txt += f"  成交额 {_fmt_big(to)}"
    return txt


def _heat_sector_text(sec):
    return (f"行业 {sec.get('name')} · {sec.get('count', 0)}只 · 等权 "
            f"{float(sec.get('chg_eq') or 0):+.2f}% / 市值加权 "
            f"{float(sec.get('chg_cap') or 0):+.2f}% · 涨{sec.get('up', 0)}"
            f"/跌{sec.get('down', 0)} · 总市值 "
            f"{_fmt_big(sec.get('mktcap'))} · 单击下钻")


def _about_info_html():
    sg = _sg()
    ver = getattr(sg, "APP_VERSION", "?")
    author = getattr(sg, "AUTHOR", "獨白")
    email = getattr(sg, "AUTHOR_EMAIL", "kingrux106@gmail.com")
    qq = getattr(sg, "AUTHOR_QQ", "2180287399")
    disc = getattr(
        sg, "DISCLAIMER",
        "免责声明：本程序所有输出仅为历史数据的技术统计与研究用途，"
        "不构成任何投资建议或收益承诺。股市有风险，据此操作盈亏自负。")
    return (
        f"<p><b>股票形态相似度预测工具</b><br>版本：v{_html.escape(str(ver))}（2026-12）<br>"
        f"Qt 渲染后端：{_html.escape(_QT_BACKEND or '-')}</p>"
        "<p><b>【免责声明】</b><br>"
        "本程序所有内容（包括但不限于K线、指标、形态相似度统计预测、AI分析）"
        "仅为历史数据的技术统计与个人学习研究用途，不构成任何投资建议或收益承诺。"
        "股票有风险，据此操作产生的盈亏与后果由使用者自行承担。"
        "请遵守所在地区法律法规，理性投资。<br>"
        f"<span style='color:#888'>{_html.escape(str(disc))}</span></p>"
        "<p>————————————<br>"
        f"作者：{_html.escape(str(author))}<br>"
        f"邮箱：{_html.escape(str(email))}<br>"
        f"QQ：{_html.escape(str(qq))}</p>")


def _sm_brand_pixmap(width=520):
    """仅探测到外接 sm70x 系列时返回 (series, QPixmap|None)。"""
    try:
        sg = _sg()
        series = list(sg.sm70x_series() or [])
    except Exception:
        return [], None
    if not series:
        return [], None
    home = os.path.expanduser("~")
    try:
        desktop = _sg().desktop_dir()
    except Exception:
        desktop = os.path.join(home, "桌面")
    paths = [
        os.path.join(HERE, "assets", "smlogo.png"),
        os.path.join(desktop, "smlogo.png"),
        os.path.join(home, "桌面", "smlogo.png"),
        os.path.join(home, "Desktop", "smlogo.png"),
        os.path.join(home, "图片", "smlogo.png"),
        os.path.join(home, "Pictures", "smlogo.png"),
        os.path.join(HERE, "smlogo.png"),
    ]
    for path in paths:
        if not os.path.isfile(path):
            continue
        pm = QtGui.QPixmap(path)
        if pm.isNull():
            continue
        if pm.width() > width:
            pm = pm.scaledToWidth(
                width, QtCore.Qt.TransformationMode.SmoothTransformation)
        return series, pm
    return series, None


if QT_AVAILABLE:
    class StartupSplash(QtWidgets.QWidget):
        """交易所终端启动窗：普通居中窗口（不全屏、不置顶）+ 圆角 Logo + 细进度条。"""
        def __init__(self):
            super().__init__(None, QtCore.Qt.WindowType.FramelessWindowHint)
            self.setFixedSize(400, 250)
            self.setStyleSheet(f"background:{C_BG};")
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
            try:
                scr = QtGui.QGuiApplication.primaryScreen()
                if scr is not None:
                    g = scr.availableGeometry()
                    self.move(int(g.x() + (g.width() - self.width()) / 2),
                              int(g.y() + (g.height() - self.height()) / 2))
            except Exception:
                pass
            self._logo = None
            self._progress = 0.0
            self._fade_done = None
            self._fade_anim = None
            self._timer = QtCore.QTimer(self)
            self._timer.timeout.connect(self._step)
            self._load_logo()
            try:
                self.setWindowOpacity(0.0)
                self._fade_anim = QtCore.QPropertyAnimation(self, b"windowOpacity")
                self._fade_anim.setDuration(280)
                self._fade_anim.setStartValue(0.0)
                self._fade_anim.setEndValue(1.0)
                self._fade_anim.setEasingCurve(
                    QtCore.QEasingCurve.Type.OutCubic)
                self._fade_anim.start()
            except Exception:
                pass

        def _load_logo(self):
            cands = [os.path.join(HERE, "assets", "logo.png"),
                     os.path.join(HERE, "assets", "smlogo.png"),
                     os.path.join(HERE, "logo.png"),
                     os.path.join(HERE, "smlogo.png")]
            for path in cands:
                if not os.path.isfile(path):
                    continue
                try:
                    pm = QtGui.QPixmap(path)
                    if pm.isNull():
                        continue
                    sz = 84
                    pm = pm.scaled(sz, sz,
                                   QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                                   QtCore.Qt.TransformationMode.SmoothTransformation)
                    # 切圆角：QPainterPath 圆角矩形裁剪到透明底 QPixmap
                    w, h = pm.width(), pm.height()
                    out = QtGui.QPixmap(w, h)
                    out.fill(QtCore.Qt.GlobalColor.transparent)
                    qp = QtGui.QPainter(out)
                    qp.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
                    path2 = QtGui.QPainterPath()
                    path2.addRoundedRect(QtCore.QRectF(0, 0, w, h),
                                         min(w, h) * 0.22,
                                         min(w, h) * 0.22)
                    qp.setClipPath(path2)
                    qp.drawPixmap(0, 0, pm)
                    qp.end()
                    self._logo = out
                    return
                except Exception:
                    continue

        def showEvent(self, e):
            super().showEvent(e)
            self._timer.start(30)

        def _step(self):
            self._progress = min(1.0, self._progress + 0.022)
            self.update()

        def fade_out(self, done=None):
            try:
                self._timer.stop()
            except Exception:
                pass
            self._fade_done = done
            try:
                anim = QtCore.QPropertyAnimation(self, b"windowOpacity")
                anim.setDuration(320)
                anim.setStartValue(max(0.0, self.windowOpacity()))
                anim.setEndValue(0.0)
                anim.setEasingCurve(QtCore.QEasingCurve.Type.InOutCubic)
                anim.finished.connect(self._fade_finished)
                self._fade_anim = anim
                anim.start()
            except Exception:
                self._fade_finished()

        def _fade_finished(self):
            cb, self._fade_done = self._fade_done, None
            if callable(cb):
                try:
                    cb()
                except Exception:
                    pass

        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            W, H = self.width(), self.height()
            p.fillRect(0, 0, W, H, QtGui.QColor(C_BG))
            # 交易所终端细钢灰边框 + 顶部标题条
            p.setPen(QtGui.QPen(QtGui.QColor(C_EDGE), 1))
            p.drawRect(0, 0, W - 1, H - 1)
            p.fillRect(1, 1, W - 2, 22, QtGui.QColor(C_HEADER))
            p.setPen(QtGui.QPen(QtGui.QColor(C_BORDER), 1))
            p.drawLine(0, 23, W - 1, 23)
            p.setPen(QtGui.QColor(C_AXIS))
            p.setFont(QtGui.QFont("Microsoft YaHei", 8))
            p.drawText(QtCore.QRectF(8, 1, W - 16, 22),
                       QtCore.Qt.AlignmentFlag.AlignVCenter,
                       "股票形态相似度预测工具 · 增强版")
            cx, cy = W // 2, H // 2 - 16
            if self._logo is not None:
                lw, lh = self._logo.width(), self._logo.height()
                p.drawPixmap(int(cx - lw / 2), int(cy - lh / 2), self._logo)
            else:
                p.setPen(QtGui.QColor(C_ACCENT))
                p.setFont(QtGui.QFont("Microsoft YaHei", 26,
                                      QtGui.QFont.Weight.Bold))
                p.drawText(QtCore.QRectF(0, cy - 32, W, 64),
                           QtCore.Qt.AlignmentFlag.AlignCenter, "S")
            # 细进度条（200px × 3px，琥珀色）
            bw, bh = 200, 3
            bx, by = cx - bw // 2, cy + 62
            p.fillRect(bx, by, bw, bh, QtGui.QColor(C_GRID))
            p.fillRect(bx, by, int(bw * self._progress), bh,
                       QtGui.QColor(C_ACCENT))
            p.setPen(QtGui.QColor(C_AXIS))
            p.setFont(QtGui.QFont("Microsoft YaHei", 8))
            p.drawText(QtCore.QRectF(0, by + 12, W, 18),
                       QtCore.Qt.AlignmentFlag.AlignCenter,
                       "正在加载行情、K线与预测引擎…")
            p.end()

    class Worker(QtCore.QThread):
        """通用后台任务线程：fn(progress_cb) -> object。"""
        result = Signal(object)
        error = Signal(str)
        progress = Signal(str)

        def __init__(self, fn, parent=None):
            super().__init__(parent)
            self.fn = fn

        def run(self):
            try:
                out = self.fn(lambda msg: self.progress.emit(str(msg)))
                self.result.emit(out)
            except Exception as e:
                self.error.emit(f"{type(e).__name__}: {e}")


    class ProgressiveWorker(QtCore.QThread):
        """后台样本池渐进加载：每批更新发一次信号。"""
        update = Signal(object)
        progress = Signal(str)
        failed = Signal(str)

        def __init__(self, full, ctx, parent=None):
            super().__init__(parent)
            self.full = full
            self.ctx = ctx

        def run(self):
            try:
                sg = _sg()
                for pack in sg.load_pools_progressive(
                        self.full, self.ctx,
                        progress=lambda m: self.progress.emit(str(m))):
                    self.update.emit(pack)
            except Exception as e:
                self.failed.emit(f"{type(e).__name__}: {e}")


    class ChartWidget(QtWidgets.QWidget):
        """QPainter 矢量K线主图（价格/量/指标 + 缩放/平移/未来留白/画线）。"""
        hoverChanged = Signal(str)
        clicked = Signal()
        viewChanged = Signal()
        openCode = Signal(str)
        drawCancelled = Signal()
        undoRequested = Signal()
        toolChanged = Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.res = None
            self.minute_data = None
            self.minute_label = ""
            self.show_n = 60
            self.pan = 0
            self.ind_name = "MACD"
            self.show_ma = {5: True, 20: True, 60: True}
            self.show_boll = False
            self.show_chips = False
            self.show_ai_lines = True
            self.show_auto_lines = True
            self.fold_sub = False        # v7.7.3：折叠成交量/指标副图
            self._ui_font_family = _UI_FONT_FAMILY
            self._mono_font_family = _MONO_FONT_FAMILY
            self.tool = None             # None/line/hline/rect
            self.user_lines = []
            self._drag = None
            self._draw = None
            self._hover = None
            self._geom = None
            self._cache_key = None
            self._cache_view = None
            self.setMinimumSize(420, 300)
            self.setMouseTracking(True)
            self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
            self._hover_timer = QtCore.QTimer(self)
            self._hover_timer.setSingleShot(True)
            self._hover_timer.setInterval(16)
            self._hover_timer.timeout.connect(self.update)
            self._pen_cache = {}
            self._brush_cache = {}
            self._font_cache = {}

        # ---- 数据/状态 ----
        def set_res(self, res, reset=True):
            self.res = res or None
            if reset:
                self.pan = 0
                self._hover = None
            if res:
                try:
                    sg = _sg()
                    d = sg._user_drawings_load()
                    code = res.get("full_code") or ""
                    self.user_lines = list((d.get(code) or []))
                    res["user_lines"] = [dict(it) for it in self.user_lines]
                except Exception:
                    self.user_lines = []
            self._cache_key = None
            self._cache_view = None
            self.update()
            self.viewChanged.emit()

        def set_minute(self, data, label=""):
            self.minute_data = data
            self.minute_label = label
            self.pan = 0
            self._hover = None
            self._geom = None
            self.update()

        def set_tool(self, kind):
            self.tool = kind
            self.setCursor(QtCore.Qt.CursorShape.CrossCursor if kind
                           else QtCore.Qt.CursorShape.ArrowCursor)

        def _total(self):
            return len((self.res or {}).get("disp_rows") or [])

        def _cur_n(self):
            try:
                n = int(self.show_n)
            except Exception:
                n = 60
            return max(10, min(800, n))

        def _max_future(self, n=None):
            n = int(n or self._cur_n())
            total = self._total()
            lim = max(5, min(150, n - 10)) if n > 10 else max(1, n // 2)
            if total:
                lim = min(lim, max(0, total - 2))
            return max(0, int(lim))

        def _clamp_pan(self, pan, n=None):
            total = self._total()
            if total <= 0:
                return 0
            try:
                pan = int(round(float(pan)))
            except Exception:
                pan = 0
            return max(-self._max_future(n), min(pan, max(0, total - 20)))

        def _get_view(self, n, pan):
            key = (id(self.res), n, pan, len((self.res or {}).get("disp_rows") or []))
            if self._cache_key == key and self._cache_view is not None:
                return self._cache_view
            sf = None
            v = None
            try:
                sg = _sg()
                sf = sg.slice_view(self.res, n, pan=pan)
                v = sf
            except Exception:
                return None
            self._cache_key = key
            self._cache_view = v
            return v

        def _pen(self, color, width=1):
            key = (color, width)
            pen = self._pen_cache.get(key)
            if pen is None:
                pen = QtGui.QPen(QtGui.QColor(color), width)
                self._pen_cache[key] = pen
            return pen

        def _brush(self, color):
            b = self._brush_cache.get(color)
            if b is None:
                b = QtGui.QBrush(QtGui.QColor(color))
                self._brush_cache[color] = b
            return b

        def _font(self, size, bold=False, family="Microsoft YaHei"):
            key = (size, bold, family)
            f = self._font_cache.get(key)
            if f is None:
                f = QtGui.QFont(family, size)
                if bold:
                    f.setBold(True)
                self._font_cache[key] = f
            return f

        # ---- 交互 ----
        def wheelEvent(self, e):
            if self.res is None:
                return
            d = e.angleDelta().y()
            if not d:
                return
            n0 = self._cur_n()
            step = max(5, int(n0 * 0.12))
            n = n0 - step if d > 0 else n0 + step
            n = max(10, min(800, int(n)))
            self.show_n = n
            self.pan = self._clamp_pan(self.pan, n)
            self._cache_key = None
            self.update()
            self.viewChanged.emit()
            e.accept()

        def _can_draw_now(self):
            """日K可画线；分钟图仅加密/期货（与 Tk 口径一致）。"""
            if self.minute_data is None:
                return True
            code = (self.res or {}).get("full_code") or ""
            try:
                sg = _sg()
                mk = sg._market_of(code) if hasattr(sg, "_market_of") else ""
            except Exception:
                mk = ""
            return mk in ("crypto", "futures")

        def mousePressEvent(self, e):
            if e.button() == QtCore.Qt.MouseButton.RightButton:
                # 右键拖拽=直线（对齐 Tk）；右键单击=主图菜单
                if self.res is not None and self._geom and self._can_draw_now():
                    pt = self._snap(e.position().x(), e.position().y())
                    if pt:
                        self.clicked.emit()
                        self.setFocus()
                        self._draw = {"kind": "line", "a": pt, "b": pt,
                                      "moved": False, "right_menu": True}
                        self.hoverChanged.emit(
                            "画线：右键拖拽画直线，松开保存；单击=右键菜单")
                        return
                self._context_menu(e)
                return
            if e.button() != QtCore.Qt.MouseButton.LeftButton \
                    or self.res is None:
                return
            self.clicked.emit()
            self.setFocus()
            ctrl = bool(e.modifiers()
                        & QtCore.Qt.KeyboardModifier.ControlModifier)
            if self._geom and self._can_draw_now():
                kind = self.tool or ("rect" if ctrl else None)
                if kind:
                    pt = self._snap(e.position().x(), e.position().y())
                    if pt:
                        self._draw = {"kind": kind, "a": pt, "b": pt,
                                      "moved": False}
                        if kind == "rect":
                            self.hoverChanged.emit(
                                "画线：方框工具，按住左键拖拽后松开保存"
                                "（Esc 取消）")
                        return
            self._drag = {"x": e.position().x(), "pan": self.pan}
            self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)

        def mouseMoveEvent(self, e):
            pos = e.position()
            if self._draw is not None:
                pt = self._snap(pos.x(), pos.y())
                if pt:
                    if self._draw["kind"] == "hline":
                        pt = dict(pt, price=self._draw["a"]["price"],
                                  y=self._draw["a"]["y"])
                    self._draw["b"] = pt
                    self._draw["moved"] = True
                    self.update()
                return
            if self._drag is not None and self._geom:
                dx = pos.x() - self._drag["x"]
                bw = max(1e-6, self._geom["bw"])
                moved = int(dx / bw)
                np = self._clamp_pan(self._drag["pan"] + moved)
                if np != self.pan:
                    self.pan = np
                    self._hover = None
                    self._cache_key = None
                    if not self._hover_timer.isActive():
                        self._hover_timer.start()
                    self.viewChanged.emit()
                return
            if self.res is not None and self._geom:
                self._hover = (pos.x(), pos.y())
                self._update_hover(pos.x(), pos.y())
                if not self._hover_timer.isActive():
                    self._hover_timer.start()

        def mouseReleaseEvent(self, e):
            if self._draw is not None:
                d = self._draw
                self._draw = None
                if d.get("moved"):
                    self._commit_draw(d)
                elif d.get("right_menu"):
                    self._context_menu(e)
                self.update()
                return
            if self._drag is not None:
                self._drag = None
                self.setCursor(QtCore.Qt.CursorShape.CrossCursor if self.tool
                               else QtCore.Qt.CursorShape.ArrowCursor)

        def mouseDoubleClickEvent(self, e):
            if self.tool:
                return
            if self.pan != 0:
                self.pan = 0
                self._cache_key = None
                self.update()
                self.viewChanged.emit()

        def keyPressEvent(self, e):
            key = e.key()
            if key == QtCore.Qt.Key.Key_Escape:
                if self._draw is not None:
                    self._draw = None
                    self.update()
                self.drawCancelled.emit()
                e.accept()
                return
            if key in (QtCore.Qt.Key.Key_Delete,
                       QtCore.Qt.Key.Key_Backspace):
                if self.user_lines:
                    self.undoRequested.emit()
                e.accept()
                return
            if key == QtCore.Qt.Key.Key_Left:
                self._key_pan(-5)
            elif key == QtCore.Qt.Key.Key_Right:
                self._key_pan(5)
            elif key == QtCore.Qt.Key.Key_Up:
                self._key_zoom(-1)
            elif key == QtCore.Qt.Key.Key_Down:
                self._key_zoom(1)
            elif key == QtCore.Qt.Key.Key_Home:
                self._key_pan(0, reset=True)
            else:
                super().keyPressEvent(e)
                return
            e.accept()

        def _key_pan(self, step, reset=False):
            if self.res is None:
                return
            self.pan = 0 if reset else self._clamp_pan(self.pan + step)
            self._hover = None
            self._cache_key = None
            self.update()
            self.viewChanged.emit()

        def _key_zoom(self, direction):
            if self.res is None:
                return
            step = max(5, int(self._cur_n() * 0.12))
            n = max(10, min(800, self._cur_n() + direction * step))
            if n == self._cur_n():
                return
            self.show_n = n
            self.pan = self._clamp_pan(self.pan, n)
            self._cache_key = None
            self.update()
            self.viewChanged.emit()

        def leaveEvent(self, e):
            self._hover = None
            self.hoverChanged.emit("")
            self.update()

        def _context_menu(self, e):
            m = QtWidgets.QMenu(self)
            for nn in (5, 20, 60):
                a = QtGui.QAction(f"MA{nn}", m)
                a.setCheckable(True)
                a.setChecked(bool(self.show_ma.get(nn)))
                a.toggled.connect(lambda v, k=nn: self._toggle_ma(k, v))
                m.addAction(a)
            m.addSeparator()
            a = QtGui.QAction("BOLL 布林带", m)
            a.setCheckable(True)
            a.setChecked(self.show_boll)
            a.toggled.connect(lambda v: self._toggle_flag("show_boll", v))
            m.addAction(a)
            a = QtGui.QAction("筹码峰", m)
            a.setCheckable(True)
            a.setChecked(self.show_chips)
            a.toggled.connect(lambda v: self._toggle_flag("show_chips", v))
            m.addAction(a)
            a = QtGui.QAction("折叠副图", m)
            a.setCheckable(True)
            a.setChecked(bool(self.fold_sub))
            a.toggled.connect(lambda v: self._toggle_flag("fold_sub", v))
            m.addAction(a)
            sub_draw = m.addMenu("画线")
            sub_draw.addAction("直线工具", lambda: self._set_tool_and_notify("line"))
            sub_draw.addAction("水平线工具",
                               lambda: self._set_tool_and_notify("hline"))
            sub_draw.addAction("方框工具", lambda: self._set_tool_and_notify("rect"))
            sub_draw.addSeparator()
            sub_draw.addAction("撤销最后一条", self.undoRequested.emit)
            hint = m.addAction("右键拖拽=直线 · Ctrl+左键=方框 · Esc退出")
            hint.setEnabled(False)
            sub = m.addMenu("副图指标")
            for nm in IND_NAMES:
                a = QtGui.QAction(nm, sub)
                a.setCheckable(True)
                a.setChecked(self.ind_name == nm)
                a.triggered.connect(lambda _=False, k=nm: self._set_ind(k))
                sub.addAction(a)
            m.exec(e.globalPosition().toPoint())

        def _set_tool_and_notify(self, kind):
            self.set_tool(kind)
            self.toolChanged.emit(kind)
            names = {"line": "直线", "hline": "水平线", "rect": "方框"}
            self.hoverChanged.emit(
                f"画线工具 {names.get(kind, kind)} 已启用："
                "按住左键拖拽，Esc 或再点图标退出")

        def _toggle_ma(self, k, v):
            self.show_ma[k] = bool(v)
            self.update()

        def _toggle_flag(self, k, v):
            setattr(self, k, bool(v))
            self.update()

        def _set_ind(self, name):
            self.ind_name = name
            self.update()

        # ---- 坐标吸附/画线 ----
        def _snap(self, x, y):
            g = self._geom
            if not g:
                return None
            L, R, T, ph = g["L"], g["R"], g["T"], g["price_h"]
            if not (L <= x <= g["w"] - R and T <= y <= T + ph):
                return None
            v = g["view"]
            bars = v.get("bars") or []
            if not bars:
                return None
            bw = max(1e-9, g["bw"])
            x0 = g.get("snap_x0", L + bw * 0.5)
            idx = int(round((x - x0) / bw))
            idx = max(0, min(len(bars) - 1, idx))
            if idx >= int(v.get("n_real", len(bars))):
                return None
            b = bars[idx]
            date = (v.get("dates") or [""] * len(bars))[idx]
            if not date or b.get("open") is None:
                return None
            lo, hi, span = g["lo"], g["hi"], g["span"]
            price = hi - (y - T) / max(1e-9, ph) * span
            # OHLC 吸附（10px 内）
            best, bd = None, None
            for key in ("open", "high", "low", "close"):
                try:
                    val = float(b[key])
                except Exception:
                    continue
                yy = T + (hi - val) / span * ph
                d = abs(yy - y)
                if bd is None or d < bd:
                    best, bd = val, d
            if bd is not None and bd <= 10:
                price = best
            price = max(lo, min(hi, round(float(price), 3)))
            yy = T + (hi - price) / span * ph
            xx = g["xs"](idx) if g.get("xs") else (L + bw * (idx + 0.5))
            return {"idx": idx, "date": date, "price": price,
                    "x": xx, "y": yy}

        def _commit_draw(self, d):
            if not self.res:
                return
            a, b = d["a"], d["b"]
            if d["kind"] in ("line", "hline"):
                if abs(b["x"] - a["x"]) < 3 and abs(b["y"] - a["y"]) < 3:
                    return
                kind = "line"
            else:
                if abs(b["x"] - a["x"]) < 3 or abs(b["y"] - a["y"]) < 3:
                    return
                kind = "rect"
            item = {"kind": kind,
                    "a": {"date": a["date"], "price": a["price"]},
                    "b": {"date": b["date"], "price": b["price"]}}
            try:
                sg = _sg()
                data = sg._user_drawings_load()
                code = self.res.get("full_code") or ""
                arr = data.setdefault(code, [])
                arr.append(item)
                if len(arr) > getattr(sg, "USER_LINES_MAX", 40):
                    del arr[:-getattr(sg, "USER_LINES_MAX", 40)]
                sg._user_drawings_save(data)
                self.user_lines = list(arr)
                self.res["user_lines"] = [dict(x) for x in self.user_lines]
                self.hoverChanged.emit(
                    f"已保存画线 {a['date']} {a['price']:.2f} → "
                    f"{b['date']} {b['price']:.2f}")
            except Exception:
                pass

        def _update_hover(self, x, y):
            g = self._geom or {}
            if not g:
                return
            L, R, T, ph = g["L"], g["R"], g["T"], g["price_h"]
            if not (L <= x <= g["w"] - R and T <= y <= T + ph):
                self.hoverChanged.emit("")
                return
            v = g["view"]
            bars = v["bars"]
            idx = int((x - L) / max(1e-9, g["bw"]))
            idx = max(0, min(int(v.get("n_slots") or len(bars)) - 1, idx))
            if idx >= len(bars):
                self.hoverChanged.emit("")
                return
            b = bars[idx]
            try:
                px = float(b["close"])
                o, h, l = float(b["open"]), float(b["high"]), float(b["low"])
                vol = float(b.get("vol") or 0)
            except Exception:
                self.hoverChanged.emit("")
                return
            pc = None
            try:
                if idx > 0 and bars[idx - 1].get("close"):
                    pc = float(bars[idx - 1]["close"])
                elif self.res.get("prev_close"):
                    pc = float(self.res["prev_close"])
            except Exception:
                pc = None
            chg = (px / pc - 1) * 100 if pc else 0.0
            self.hoverChanged.emit(
                f"{b.get('date','')}  开{o:.2f} 高{h:.2f} 低{l:.2f} "
                f"收{px:.2f} ({chg:+.2f}%)  量{vol:.0f}")

        # ---- 绘制 ----
        def paintEvent(self, _ev):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            W, H = self.width(), self.height()
            p.fillRect(0, 0, W, H, QtGui.QColor(C_BG))
            if not self.res:
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter,
                           "输入代码并点击「分析」加载K线\n"
                           "滚轮缩放（10~800）· 拖拽平移/右侧留白 · 双击回最新 · "
                           "右键菜单切换指标/均线")
                p.end()
                return
            if self.minute_data is not None:
                self._paint_minute(p)
                p.end()
                return
            # v7.6.1：静态场景缓存到 QPixmap，悬停十字光标/画线预览只做
            # 位图拷贝 + 轻量覆盖层，不再每帧重画全部 K 线/指标。
            key = (self._cache_key, W, H, self._cur_n(), self.pan,
                   self.ind_name, self.show_n,
                   tuple(sorted((int(k), bool(v))
                                for k, v in self.show_ma.items())),
                   bool(self.show_boll), bool(self.show_chips),
                   bool(self.show_ai_lines), bool(self.show_auto_lines),
                   bool(self.fold_sub),
                   len(self.user_lines or []), id(self.res))
            pm = getattr(self, "_base_pm", None)
            if pm is None or getattr(self, "_base_key", None) != key:
                pm = QtGui.QPixmap(max(1, W), max(1, H))
                pm.fill(QtGui.QColor(C_BG))
                qp = QtGui.QPainter(pm)
                qp.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
                self._paint_scene(qp, W, H)
                qp.end()
                self._base_pm = pm
                self._base_key = key
            g = self._geom
            if not g:
                p.end()
                return
            p.drawPixmap(0, 0, pm)
            if self._draw is not None:
                self._paint_preview(p, self._draw)
            elif self._hover is not None:
                hx, hy = self._hover
                L, R, T = g["L"], g["R"], g["T"]
                ph = g["price_h"]
                if L <= hx <= W - R and T <= hy <= T + ph:
                    p.setPen(QtGui.QPen(QtGui.QColor(C_CROSS), 1,
                                        QtCore.Qt.PenStyle.DashLine))
                    p.drawLine(int(hx), int(T), int(hx), int(T + ph))
                    p.drawLine(int(L), int(hy), int(W - R), int(hy))
                    pv = g["hi"] - (hy - T) / max(1e-9, ph) * g["span"]
                    p.setPen(QtGui.QColor(C_TITLE))
                    p.drawText(QtCore.QRectF(W - R, hy - 10, 64, 20),
                               QtCore.Qt.AlignmentFlag.AlignLeft
                               | QtCore.Qt.AlignmentFlag.AlignVCenter,
                               f"{pv:.2f}")
            p.end()

        def _paint_scene(self, p, W, H):
            self._geom = None
            n = self._cur_n()
            L, R, T, B = 64, 72, 22, 20
            cap = max(10, int(max(240, W - L - R) // 2))
            n = min(n, cap)
            pan = self._clamp_pan(self.pan, n)
            self.pan = pan
            v = self._get_view(n, pan)
            if not v or not v["bars"]:
                return
            bars = v["bars"]
            n_slots = int(v.get("n_slots") or len(bars))
            n_real = int(v.get("n_real") or len(bars))
            n_extras = int(v.get("n_extras") or 0)
            content_h = max(120, H - T - B)
            fold = bool(self.fold_sub)
            if fold:
                vol_h = 0
                ind_h = 0
                gap = 0
                price_h = content_h
            else:
                vol_h = int(content_h * 0.17)
                ind_h = int(content_h * 0.21)
                gap = 8
                price_h = max(60, content_h - vol_h - ind_h - gap * 2)
            plot_w = max(60, W - L - R)
            bw = plot_w / max(1, n_slots)
            price_rect = (L, T, plot_w, price_h)
            vol_rect = (L, T + price_h + gap, plot_w, vol_h)
            ind_rect = (L, T + price_h + vol_h + gap * 2, plot_w, ind_h)

            def xs(i):
                return L + bw * (i + 0.5)

            # 价格范围
            lows, highs = [], []
            for b in bars:
                try:
                    lows.append(float(b["low"]))
                    highs.append(float(b["high"]))
                except Exception:
                    continue
            for nn, on in self.show_ma.items():
                if on:
                    for val in (v["ma"].get(nn) or []):
                        if val is not None:
                            lows.append(float(val))
                            highs.append(float(val))
            if self.show_boll:
                for key in ("boll_up", "boll_low"):
                    for val in (v.get(key) or []):
                        if val is not None:
                            lows.append(float(val))
                            highs.append(float(val))
            tp = v.get("tpred")
            if tp:
                try:
                    lows.append(float(tp["low"]))
                    highs.append(float(tp["high"]))
                except Exception:
                    pass
            if not lows or not highs:
                return
            lo, hi = min(lows), max(highs)
            pad = max((hi - lo) * 0.06, 0.01)
            lo, hi = lo - pad, hi + pad
            span = max(1e-9, hi - lo)

            def ymap(val):
                return T + (hi - float(val)) / span * price_h

            self._geom = {"w": W, "h": H, "L": L, "R": R, "T": T, "B": B,
                          "bw": bw, "n_slots": n_slots, "view": v,
                          "price_h": price_h, "lo": lo, "hi": hi,
                          "span": span, "xs": xs, "ymap": ymap}

            # v7.7.4：主图左上角信息（对齐 Tk：MA 图例 / T+5 标注）
            ghost_lab = ("T+1预测", "T日预测", "T+5预测", "T+10预测",
                         "今日(T)")
            lx = float(L + 2)
            p.setFont(self._font(7, bold=True,
                                 family=self._mono_font_family))
            for nn in (5, 20, 60):
                if self.show_ma.get(nn):
                    txt = f"MA{nn}"
                    p.setPen(QtGui.QColor(C_MA.get(nn, C_GOLD)))
                    p.drawText(QtCore.QPointF(lx, 10), txt)
                    lx += p.fontMetrics().horizontalAdvance(txt) + 6
            if self.show_boll:
                txt = "BOLL(20,2)"
                p.setPen(QtGui.QColor(C_BOLL.get("up", C_GOLD)))
                p.drawText(QtCore.QPointF(lx, 10), txt)
            t5v = (self.res or {}).get("t5_pred")
            if t5v and v.get("at_latest", True):
                try:
                    c5 = t5v["cl"]
                    up = float(t5v.get("up_prob") or 0) * 100
                    p.setFont(self._font(7, bold=True,
                                         family=self._ui_font_family))
                    p.setPen(QtGui.QColor(C_PRED))
                    p.drawText(
                        QtCore.QPointF(L + 2, T + 10),
                        f"T+5: {float(c5[50]):.2f} "
                        f"({float(c5[25]):.2f}~{float(c5[75]):.2f}) "
                        f"↑{up:.0f}%")
                except Exception:
                    pass

            # 网格/价格刻度
            p.setFont(self._font(7, family="Consolas"))
            for k in range(5):
                val = lo + (hi - lo) * k / 4
                y = ymap(val)
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1))
                p.drawLine(int(L), int(y), int(W - R), int(y))
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(QtCore.QRectF(0, y - 8, L - 6, 16),
                           QtCore.Qt.AlignmentFlag.AlignRight
                           | QtCore.Qt.AlignmentFlag.AlignVCenter,
                           f"{val:.2f}")
            step = max(1, n_slots // 8)
            for i in range(0, n_slots, step):
                x = xs(i)
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1,
                                    QtCore.Qt.PenStyle.DashLine))
                p.drawLine(int(x), int(T), int(x), int(H - B))
                ds = v["dates"][i] if i < len(v["dates"]) else ""
                if ds:
                    p.setPen(QtGui.QColor(C_AXIS))
                    p.drawText(QtCore.QRectF(x - 26, H - B + 2, 52, 16),
                               QtCore.Qt.AlignmentFlag.AlignCenter,
                               ds[5:10])

            # 筹码峰（右侧简化剖面）
            if self.show_chips and v.get("chips"):
                cp = v["chips"]
                bins = [(m, w) for m, w in (cp.get("bins") or [])
                        if w > 0 and lo <= m <= hi]
                if bins:
                    mw = max(w for _, w in bins) or 1.0
                    cw = min(100.0, plot_w * 0.13)
                    max_x = W - R - 4
                    for m, wgt in bins:
                        yy = ymap(m)
                        ln = max(0.6, cw * wgt / mw)
                        col = C_UP if m <= cp.get("cur", hi) else C_DOWN
                        p.setPen(QtGui.QPen(QtGui.QColor(col), 1))
                        p.drawLine(int(max_x - ln), int(yy),
                                   int(max_x), int(yy))

            # MA/BOLL
            self._path_line(p, xs, v["ma"].get(5), ymap,
                            C_MA[5] if self.show_ma.get(5) else None)
            self._path_line(p, xs, v["ma"].get(20), ymap,
                            C_MA[20] if self.show_ma.get(20) else None)
            self._path_line(p, xs, v["ma"].get(60), ymap,
                            C_MA[60] if self.show_ma.get(60) else None)
            if self.show_boll:
                for key, ckey in (("boll_up", "up"), ("boll_mid", "mid"),
                                  ("boll_low", "low")):
                    self._path_line(p, xs, v.get(key), ymap, C_BOLL[ckey])

            # 成交量（折叠副图时跳过）
            if not fold:
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1))
                p.drawLine(int(L), int(vol_rect[1]), int(W - R), int(vol_rect[1]))
                vols = v.get("vols") or []
                vmax = 0.0
                for val in vols:
                    try:
                        if val is not None and float(val) > vmax:
                            vmax = float(val)
                    except Exception:
                        pass
                vmax = vmax or 1.0
                for i, val in enumerate(vols):
                    if val is None or i >= len(bars):
                        continue
                    try:
                        up = float(bars[i]["close"]) >= float(bars[i]["open"])
                        hgt = max(1.0, float(val) / vmax * max(8, vol_h - 2))
                    except Exception:
                        continue
                    p.fillRect(QtCore.QRectF(xs(i) - bw * 0.31,
                                             vol_rect[1] + (vol_h - hgt),
                                             max(1.0, bw * 0.62), hgt),
                               self._brush(C_UP if up else C_DOWN))
                # 5 日均量移动平均（对齐 Tk 量图：橙色逐根折线 + 末值标注）
                if len(vols) >= 5:
                    seg, last_mv = [], None
                    for i in range(4, len(vols)):
                        win = vols[i - 4:i + 1]
                        try:
                            mv = sum(float(x) for x in win) / 5.0
                        except Exception:
                            continue
                        last_mv = mv
                        yy = vol_rect[1] + (
                            vol_h - mv / vmax * max(8, vol_h - 2))
                        seg.append(QtCore.QPointF(xs(i), yy))
                    if len(seg) > 1:
                        p.setPen(self._pen(C_ORANGE, 1))
                        p.drawPolyline(QtGui.QPolygonF(seg))
                    if last_mv is not None:
                        try:
                            _fmt = getattr(_sg(), "fmt_vol_cn",
                                           lambda x: f"{x:.0f}")
                            mvtxt = f"5日均量 {_fmt(last_mv)}手"
                        except Exception:
                            mvtxt = f"5日均量 {last_mv:.0f}"
                        p.setFont(self._font(7, family=self._ui_font_family))
                        p.setPen(QtGui.QColor(C_ORANGE))
                        p.drawText(
                            QtCore.QRectF(W - R - 116, vol_rect[1] - 13,
                                          112, 12),
                            QtCore.Qt.AlignmentFlag.AlignRight
                            | QtCore.Qt.AlignmentFlag.AlignVCenter, mvtxt)
                p.setFont(self._font(7, family=self._ui_font_family))
                p.setPen(QtGui.QColor(C_TITLE))
                p.drawText(QtCore.QPointF(L + 2, vol_rect[1] - 2), "VOL(手)")
                # 指标副图（MACD/KDJ/RSI…，此前只预留高度未绘制）
                self._paint_indicator(p, ind_rect, v, n_slots, xs, bars)

            # 蜡烛/预测幽灵
            cw = max(1.0, min(12.0, bw * 0.62))
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
            for i, b in enumerate(bars):
                try:
                    o, c = float(b["open"]), float(b["close"])
                    h, l = float(b["high"]), float(b["low"])
                except Exception:
                    continue
                x = xs(i)
                dstr = str(b.get("date") or "")
                if dstr in ghost_lab:
                    pen = QtGui.QPen(self._pen(C_GHOST, 1))
                    pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                    p.setPen(pen)
                    p.drawLine(QtCore.QPointF(x, ymap(h)),
                               QtCore.QPointF(x, ymap(l)))
                    y1, y2 = sorted((ymap(o), ymap(c)))
                    p.drawRect(QtCore.QRectF(x - cw / 2, y1, cw,
                                             max(1.0, y2 - y1)))
                    continue
                up = c >= o
                col = C_UP if up else C_DOWN
                p.setPen(self._pen(col, 1))
                p.drawLine(QtCore.QPointF(x, ymap(h)),
                           QtCore.QPointF(x, ymap(l)))
                y1, y2 = sorted((ymap(o), ymap(c)))
                if y2 - y1 < 1:
                    y2 = y1 + 1
                p.fillRect(QtCore.QRectF(x - cw / 2, y1, cw, y2 - y1),
                           self._brush(col))
                # 集合竞价/预测? no
            # 盘中T日预测叠加
            td = v.get("tday_pred")
            if td and n_real > 0:
                i_live = n_real - 1
                if 0 <= i_live < len(bars):
                    x = xs(i_live)
                    try:
                        p.setPen(QtGui.QPen(QtGui.QColor(C_GHOST), 1,
                                            QtCore.Qt.PenStyle.DashLine))
                        p.drawLine(QtCore.QPointF(x, ymap(td["high"])),
                                   QtCore.QPointF(x, ymap(td["low"])))
                        y1, y2 = sorted((ymap(td["open"]),
                                         ymap(td["close"])))
                        p.drawRect(QtCore.QRectF(x - cw * 0.65, y1,
                                                 cw * 1.3,
                                                 max(1.5, y2 - y1)))
                    except Exception:
                        pass
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

            # 预测分隔线
            if v.get("at_latest", True) and n_extras > 0 and n_real < len(bars):
                xd = L + bw * n_real
                p.setPen(QtGui.QPen(QtGui.QColor(C_GHOST), 1,
                                    QtCore.Qt.PenStyle.DashLine))
                p.drawLine(int(xd), int(T + 2), int(xd), int(H - B))
                p.drawText(QtCore.QPointF(xd + 3, H - B - 4), "预测")

            # 买卖信号
            for item in v.get("signals") or []:
                try:
                    i, day, typ, txt = item
                    if i < 0 or i >= len(bars):
                        continue
                    b = bars[i]
                    x = xs(i)
                    if typ == "BUY":
                        y = ymap(b["low"]) + 5
                        p.setBrush(QtGui.QColor(C_UP))
                        p.setPen(QtCore.Qt.PenStyle.NoPen)
                        p.drawPolygon(QtGui.QPolygonF([
                            QtCore.QPointF(x, y),
                            QtCore.QPointF(x - 5, y + 9),
                            QtCore.QPointF(x + 5, y + 9)]))
                        p.setPen(QtGui.QColor(C_UP))
                        p.drawText(QtCore.QRectF(x - 8, y + 10, 16, 14),
                                   QtCore.Qt.AlignmentFlag.AlignCenter, "B")
                    else:
                        y = ymap(b["high"]) - 5
                        p.setBrush(QtGui.QColor(C_DOWN))
                        p.setPen(QtCore.Qt.PenStyle.NoPen)
                        p.drawPolygon(QtGui.QPolygonF([
                            QtCore.QPointF(x, y),
                            QtCore.QPointF(x - 5, y - 9),
                            QtCore.QPointF(x + 5, y - 9)]))
                        p.setPen(QtGui.QColor(C_DOWN))
                        p.drawText(QtCore.QRectF(x - 8, y - 24, 16, 14),
                                   QtCore.Qt.AlignmentFlag.AlignCenter, "S")
                except Exception:
                    continue

            # 现价标签挂在最后一根真实K线上（跳过预测幽灵，对齐 Tk）
            pb_i = len(bars) - 1
            while pb_i >= 0 and str(bars[pb_i].get("date") or "") in ghost_lab:
                pb_i -= 1
            if pb_i >= 0:
                try:
                    p.setFont(self._font(7, bold=True,
                                         family=self._ui_font_family))
                    p.setPen(QtGui.QColor(C_PRED))
                    p.drawText(
                        QtCore.QRectF(xs(pb_i) - 30, 1, 60, T - 3),
                        QtCore.Qt.AlignmentFlag.AlignCenter
                        | QtCore.Qt.AlignmentFlag.AlignVCenter,
                        f"C:{float(bars[pb_i]['close']):.2f}")
                except Exception:
                    pass

            # 画线（用户/AI/自动）
            self._paint_drawings(p, v, n_slots, xs, ymap, lo, hi)

        def _paint_minute(self, p):
            d = self.minute_data or {}
            rows = d.get("rows") or []
            if len(rows) < 2:
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter,
                           "分时/分钟数据不足")
                return
            W, H = self.width(), self.height()
            L, R, T, B = 64, 72, 24, 20
            vols = d.get("vols") or []
            avgs = d.get("avg") or []
            bars = d.get("bars") or []
            if len(bars) != len(rows):
                bars = []
            prices = [float(r[1]) for r in rows if r and r[1] is not None]
            if not prices:
                return
            prev = d.get("prev_close") or prices[0]
            try:
                prev = float(prev)
            except Exception:
                prev = prices[0]
            content_h = max(120, H - T - B)
            vol_h = int(content_h * 0.22)
            price_h = max(60, content_h - vol_h - 8)
            pw = max(60, W - L - R)
            hi = max(max(prices), max(avgs or prices),
                     max((float(b["high"]) for b in bars if b), default=0))
            lo = min(min(prices), min(avgs or prices),
                     min((float(b["low"]) for b in bars if b), default=10**9))
            if lo > 10**8:
                lo = min(prices)
            span = max(1e-9, hi - lo)
            pad = span * 0.06
            hi += pad
            lo -= pad
            span = max(1e-9, hi - lo)
            n = len(rows)
            # 缩放可视根数（默认全部），右侧留白同主图风格
            show_n = min(n, max(10, self._cur_n() * 3))
            start = max(0, n - show_n)
            end = n

            def xm(i):
                return L + (i - start) / max(1, end - start - 1) * pw

            def ym(val):
                return T + (hi - float(val)) / span * price_h

            # v7.7.4：分钟图也提供吸附几何（加密/期货可画线，与 Tk 一致）
            dts = [str(r[0]) for r in rows]
            dbars = bars
            if not dbars:
                try:
                    dbars = _sg()._minute_bars_from_rows(rows, vols)
                except Exception:
                    dbars = []
            if len(dbars) != n:
                dbars = []
                for r in rows:
                    try:
                        px = float(r[1])
                    except Exception:
                        px = prev
                    dbars.append({"date": str(r[0]), "open": px,
                                  "high": px, "low": px, "close": px})
            bw_m = pw / max(1, end - start - 1)
            self._geom = {
                "w": W, "h": H, "L": L, "R": R, "T": T, "B": B,
                "bw": bw_m, "snap_x0": L - start * bw_m,
                "n_slots": n, "n_real": n,
                "view": {"bars": dbars, "dates": dts},
                "price_h": price_h, "lo": lo, "hi": hi, "span": span,
                "xs": xm, "ymap": ym,
            }

            p.setFont(QtGui.QFont("Consolas", 7))
            for k in range(5):
                val = lo + (hi - lo) * k / 4
                y = ym(val)
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1))
                p.drawLine(int(L), int(y), int(W - R), int(y))
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(QtCore.QRectF(0, y - 8, L - 6, 16),
                           QtCore.Qt.AlignmentFlag.AlignRight
                           | QtCore.Qt.AlignmentFlag.AlignVCenter,
                           f"{val:.2f}")
                pct = (val / prev - 1) * 100 if prev else 0
                col = C_UP if pct > 0 else (C_DOWN if pct < 0 else C_AXIS)
                p.setPen(QtGui.QColor(col))
                p.drawText(QtCore.QRectF(W - R + 4, y - 8, 64, 16),
                           QtCore.Qt.AlignmentFlag.AlignLeft
                           | QtCore.Qt.AlignmentFlag.AlignVCenter,
                           f"{pct:+.2f}%")
            if lo <= prev <= hi:
                p.setPen(QtGui.QPen(QtGui.QColor(C_AXIS), 1,
                                    QtCore.Qt.PenStyle.DashLine))
                p.drawLine(int(L), int(ym(prev)), int(W - R), int(ym(prev)))
            # 分钟K 或分时折线
            if bars and self.minute_label not in ("分时", ""):
                bw = max(1.0, min(16.0, pw / max(1, end - start) * 0.65))
                p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
                for i in range(start, end):
                    try:
                        b = bars[i]
                        o, c = float(b["open"]), float(b["close"])
                        h, l = float(b["high"]), float(b["low"])
                    except Exception:
                        continue
                    x = xm(i)
                    col = QtGui.QColor(C_UP if c >= o else C_DOWN)
                    p.setPen(QtGui.QPen(col, 1))
                    p.drawLine(QtCore.QPointF(x, ym(h)),
                               QtCore.QPointF(x, ym(l)))
                    y1, y2 = sorted((ym(o), ym(c)))
                    if y2 - y1 < 1:
                        y2 = y1 + 1
                    p.fillRect(QtCore.QRectF(x - bw / 2, y1, bw, y2 - y1), col)
                p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            else:
                path = QtGui.QPainterPath()
                for i in range(start, end):
                    try:
                        val = float(rows[i][1])
                    except Exception:
                        continue
                    pt = QtCore.QPointF(xm(i), ym(val))
                    if i == start:
                        path.moveTo(pt)
                    else:
                        path.lineTo(pt)
                p.setPen(QtGui.QPen(QtGui.QColor(C_TITLE), 1.3))
                p.drawPath(path)
            if avgs:
                path = QtGui.QPainterPath()
                started = False
                for i in range(start, end):
                    try:
                        val = float(avgs[i])
                    except Exception:
                        continue
                    pt = QtCore.QPointF(xm(i), ym(val))
                    if not started:
                        path.moveTo(pt)
                        started = True
                    else:
                        path.lineTo(pt)
                pen = QtGui.QPen(QtGui.QColor(C_GOLD), 1.1)
                pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.drawPath(path)
            # 成交量
            vol_top = T + price_h + 8
            p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1))
            p.drawLine(int(L), int(vol_top), int(W - R), int(vol_top))
            vmax = max([1.0] + [float(x) for x in vols[start:end]
                                if x is not None])
            bw = max(1.0, (pw / max(1, end - start) - 0.5))
            updown = []
            if bars:
                for b in bars:
                    try:
                        updown.append(float(b["close"]) >= float(b["open"]))
                    except Exception:
                        updown.append(True)
            else:
                updown = [True] * n
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
            for i in range(start, end):
                try:
                    val = float(vols[i] or 0)
                except Exception:
                    continue
                if val <= 0:
                    continue
                hgt = max(1.0, val / vmax * max(8, vol_h - 4))
                col = QtGui.QColor(C_UP if (updown[i] if i < len(updown)
                                            else True) else C_DOWN)
                p.fillRect(QtCore.QRectF(xm(i) - bw / 2, vol_top + vol_h - hgt,
                                         bw, hgt), col)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            # 时间刻度
            step = max(1, (end - start) // 8)
            for i in range(start, end, step):
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1,
                                    QtCore.Qt.PenStyle.DashLine))
                p.drawLine(int(xm(i)), int(T), int(xm(i)), int(vol_top + vol_h))
                tt = str(rows[i][0]) if i < len(rows) else ""
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(QtCore.QRectF(xm(i) - 24, H - B + 2, 48, 16),
                           QtCore.Qt.AlignmentFlag.AlignCenter,
                           tt[-5:] if len(tt) >= 5 else tt)
            q = self.res.get("quote") or {}
            head = (f"{q.get('name') or ''} {self.res.get('full_code') or ''}"
                    f"  {self.minute_label}  {d.get('day') or ''}  "
                    f"昨收 {prev:.2f}  现价 {prices[-1]:.2f}  "
                    f"({(prices[-1]/prev-1)*100:+.2f}%)")
            p.setPen(QtGui.QColor(C_TITLE))
            p.setFont(QtGui.QFont("Microsoft YaHei", 8, QtGui.QFont.Weight.Bold))
            p.drawText(QtCore.QPointF(L, T - 6), head)
            if self._can_draw_now():
                self._paint_drawings(p, {"dates": dts}, n, xm, ym, lo, hi)

        def _path_line(self, p, xs, arr, ymap, color, width=1.2,
                       dash=None):
            if not color or not arr:
                return
            path = QtGui.QPainterPath()
            started = False
            for i, val in enumerate(arr):
                if val is None:
                    started = False
                    continue
                pt = QtCore.QPointF(xs(i), ymap(val))
                if not started:
                    path.moveTo(pt)
                    started = True
                else:
                    path.lineTo(pt)
            if not path.isEmpty():
                pen = QtGui.QPen(QtGui.QColor(color), width)
                if dash:
                    pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.drawPath(path)

        def _paint_indicator(self, p, rect, v, n_slots, xs, bars):
            L, top, pw, ih = rect
            p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1))
            p.drawLine(int(L), int(top), int(L + pw), int(top))
            if ih < 24:
                return
            name = self.ind_name
            guides, series, hist = [], [], None
            key = None
            if name == "MACD":
                series = [("DIF", v.get("dif"), C_ORANGE),
                          ("DEA", v.get("dea"), C_BLUE)]
                hist = v.get("mhist"); guides = [0]
            elif name == "KDJ":
                series = [("K", v.get("k"), C_ORANGE),
                          ("D", v.get("d"), C_BLUE),
                          ("J", v.get("j"), C_PURPLE)]
                guides = [20, 50, 80]
            elif name == "RSI":
                series = [("RSI6", v.get("rsi6"), C_ORANGE),
                          ("RSI12", v.get("rsi12"), C_BLUE)]
                guides = [30, 50, 70]
            elif name == "ADX":
                series = [("PDI", v.get("pdi"), C_ORANGE),
                          ("MDI", v.get("mdi"), C_BLUE),
                          ("ADX", v.get("adx"), C_PURPLE)]
                guides = [20, 25]
            elif name == "量比":
                series = [("VR", v.get("vr_arr"), C_PURPLE)]
                guides = [0.8, 1.0, 1.2]
            else:
                try:
                    cfg = _sg().App._EXT_IND.get(name) or {}
                    key = cfg.get("key")
                    col = getattr(_sg(), cfg.get("color", "C_ORANGE"),
                                  C_ORANGE)
                    series = [(name, v.get(key), col)]
                    guides = list(cfg.get("guides") or ())
                except Exception:
                    return
            vals = []
            for _n, arr, _c in series:
                vals += [float(x) for x in (arr or []) if x is not None]
            if hist:
                vals += [float(x) for x in hist if x is not None]
            if not vals:
                return
            lo, hi = min(vals + [float(g) for g in guides]), \
                max(vals + [float(g) for g in guides])
            if hi - lo < 1e-9:
                hi = lo + 1.0
            pad = (hi - lo) * 0.08
            lo -= pad
            hi += pad
            span = max(1e-9, hi - lo)

            def yv(val):
                return top + 6 + (hi - float(val)) / span * (ih - 12)

            p.setFont(QtGui.QFont("Consolas", 6))
            for gv in guides:
                if not (lo <= gv <= hi):
                    continue
                yy = yv(gv)
                pen = QtGui.QPen(QtGui.QColor(C_GRID), 1)
                pen.setStyle(QtCore.Qt.PenStyle.DotLine)
                p.setPen(pen)
                p.drawLine(int(L), int(yy), int(L + pw), int(yy))
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(QtCore.QRectF(0, yy - 7, L - 6, 14),
                           QtCore.Qt.AlignmentFlag.AlignRight
                           | QtCore.Qt.AlignmentFlag.AlignVCenter,
                           f"{gv:g}")
            if hist:
                zero = yv(0)
                mbw = max(1.0, min(6.0, (pw / max(1, n_slots)) * 0.3))
                for i, hv in enumerate(hist):
                    if hv is None:
                        continue
                    try:
                        y = yv(hv)
                        col = QtGui.QColor(C_UP if hv >= 0 else C_DOWN)
                        p.fillRect(QtCore.QRectF(xs(i) - mbw,
                                                 min(y, zero), mbw * 2,
                                                 abs(y - zero)), col)
                    except Exception:
                        continue
            for _n, arr, col in series:
                self._path_line(p, xs, arr, yv, col)
            # 图例带最新值（对齐 Tk：MACD DIF/DEA/柱值 + 多头/空头）
            p.setFont(self._font(7, bold=True,
                                 family=self._mono_font_family))
            lx = float(L + 4)
            ly = top + 12
            parts = [(name + " ", C_TITLE)]
            for label, arr, col in series:
                vals2 = [float(x) for x in (arr or []) if x is not None]
                if vals2:
                    parts.append((f"{label}:{vals2[-1]:.3f} ", col))
            if name == "MACD":
                hv = [float(x) for x in (hist or []) if x is not None]
                if hv:
                    parts.append((f"MACD:{hv[-1]:.3f} ",
                                  C_UP if hv[-1] >= 0 else C_DOWN))
                ds = [float(x) for x in (v.get("dif") or [])
                      if x is not None]
                aas = [float(x) for x in (v.get("dea") or [])
                       if x is not None]
                if ds and aas:
                    bull = ds[-1] > aas[-1]
                    parts.append(("多头" if bull else "空头",
                                  C_UP if bull else C_DOWN))
            for txt, col in parts:
                p.setPen(QtGui.QColor(col))
                p.drawText(QtCore.QPointF(lx, ly), txt)
                lx += p.fontMetrics().horizontalAdvance(txt)

        def _paint_drawings(self, p, v, n_slots, xs, ymap, lo, hi):
            """用户 / AI / 自动画线统一绘制（v7.7.7）。

            v7.7.7 修复 Qt 自动画线“不完全”：
              ① 日期索引改用完整 disp_rows - view.off（此前只用可见
                 slice 的 dates，导致锚点落在可视窗口外的趋势线/通道/
                 箱体整条被丢弃）；负/超界索引经 Liang-Barsky 裁剪后
                 仍能正确画进主图；
              ② 对齐 Tk 的自动线语义分色（支撑跌色/压力涨色/趋势金/
                 通道紫/区间蓝/破位金）、最近支撑压力加粗、左上角图例、
                 区间淡填充、破位 note 引线、标签防重叠底框；
              ③ 历史疏密过滤（近 45 根外只留箱体与大趋势线）、趋势
                 线 extend 延伸到右边界、虚线/幽灵线样式与 Tk 一致；
              ④ 所有元素裁剪在主图价格区，不再越界污染量图/指标区。
            """
            res = self.res or {}
            g = self._geom or {}
            if not g:
                return
            W, H = g["w"], g["h"]
            L, R, T, B = g["L"], g["R"], g["T"], g["B"]
            ph = g["price_h"]
            xmin, xmax = float(L), float(W - R)
            ymin, ymax = float(T), float(T + ph)
            if xmax <= xmin or ymax <= ymin:
                return

            # 日期 → 相对当前视野的槽位索引（完整 disp_rows，含视窗外锚点）
            didx = {}
            disp = res.get("disp_rows") or []
            off = int(v.get("off") or 0)
            if disp:
                for i, row in enumerate(disp):
                    d = (row or {}).get("date")
                    if d and d not in didx:
                        didx[d] = i - off
            else:
                for k, d in enumerate(v.get("dates") or []):
                    if d and d not in didx:
                        didx[d] = k

            def _xy(d, price):
                i = didx.get(str(d))
                if i is None:
                    return None, None
                try:
                    return xs(i), ymap(float(price))
                except Exception:
                    return None, None

            def _clip(x1, y1, x2, y2):
                """Liang-Barsky 裁剪到主图价格区。"""
                dx, dy = x2 - x1, y2 - y1
                u1, u2 = 0.0, 1.0
                for pp, qq in ((-dx, x1 - xmin), (dx, xmax - x1),
                               (-dy, y1 - ymin), (dy, ymax - y1)):
                    if pp == 0:
                        if qq < 0:
                            return None
                        continue
                    r = qq / pp
                    if pp < 0:
                        if r > u2:
                            return None
                        if r > u1:
                            u1 = r
                    else:
                        if r < u1:
                            return None
                        if r < u2:
                            u2 = r
                if u1 > u2:
                    return None
                return (x1 + u1 * dx, y1 + u1 * dy,
                        x1 + u2 * dx, y1 + u2 * dy)

            # ---- 标签避让：深色底框 + 同色描边，不叠字不出界 ----
            placed = []

            def _free(box):
                for q in placed:
                    if (box.left() < q.right() and box.right() > q.left()
                            and box.top() < q.bottom()
                            and box.bottom() > q.top()):
                        return False
                return True

            def _label(txt, col, x, y, anchor="w", bold=False, alt_x=None,
                       text_color=None, shifts=None, size=8):
                txt = str(txt)
                f = self._font(size, bold=bold, family=self._ui_font_family)
                p.setFont(f)
                tw = p.fontMetrics().horizontalAdvance(txt)
                if tw <= 0:
                    return None
                anchors = [(x, anchor)]
                if alt_x is not None:
                    anchors.append((alt_x, "w" if anchor == "e" else "e"))
                for dy in (shifts or (0, -17, 17, -34, 34, -51, 51, -68, 68)):
                    for ax, aa in anchors:
                        yy = y + dy
                        if yy - 9 < ymin + 1 or yy + 9 > ymax - 1:
                            continue
                        if aa == "e":
                            xx = max(xmin + tw + 6, min(ax, xmax - 3))
                            box = QtCore.QRectF(xx - tw - 5, yy - 9,
                                                tw + 7, 18)
                        else:
                            xx = max(xmin + 2, min(ax, xmax - tw - 6))
                            box = QtCore.QRectF(xx - 2, yy - 9,
                                                tw + 7, 18)
                        if not _free(box):
                            continue
                        placed.append(box)
                        p.setPen(QtGui.QPen(QtGui.QColor(col), 1))
                        p.setBrush(QtGui.QColor(C_PANEL))
                        p.drawRect(box)
                        p.setPen(QtGui.QColor(text_color or col))
                        p.drawText(box, QtCore.Qt.AlignmentFlag.AlignCenter,
                                   txt)
                        return box
                return None

            p.save()
            p.setClipRect(QtCore.QRectF(xmin, ymin, xmax - xmin,
                                        ymax - ymin))

            def _draw_rect_item(it, color, alpha=28, dash=True):
                a, b = it.get("a") or {}, it.get("b") or {}
                try:
                    pa, pb = float(a.get("price")), float(b.get("price"))
                except Exception:
                    return None
                xa, ya = _xy(a.get("date"), pa)
                xb, yb = _xy(b.get("date"), pb)
                if xa is None or xb is None:
                    return None
                x0, x1 = sorted((xa, xb))
                y0, y1 = sorted((ya, yb))
                x0, x1 = max(x0, xmin), min(x1, xmax)
                y0, y1 = max(y0, ymin), min(y1, ymax)
                if x1 - x0 < 1 or y1 - y0 < 1:
                    return None
                fill = QtGui.QColor(color)
                fill.setAlpha(alpha)
                p.fillRect(QtCore.QRectF(x0, y0, x1 - x0, y1 - y0), fill)
                pen = QtGui.QPen(QtGui.QColor(color), 1.2)
                if dash:
                    pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                p.drawRect(QtCore.QRectF(x0, y0, x1 - x0, y1 - y0))
                return (x0, y0, x1, y1)

            def _draw_seg_item(it, color, width=1.2, default_dash=True,
                               extend=False):
                a, b = it.get("a") or {}, it.get("b") or {}
                try:
                    pa, pb = float(a.get("price")), float(b.get("price"))
                except Exception:
                    return None
                xa, ya = _xy(a.get("date"), pa)
                xb, yb = _xy(b.get("date"), pb)
                if xa is None or xb is None:
                    return None
                if extend and xb != xa:
                    t = (xmax - xa) / (xb - xa)
                    xb, yb = xmax, ya + t * (yb - ya)
                seg = _clip(xa, ya, xb, yb)
                if not seg:
                    return None
                pen = QtGui.QPen(QtGui.QColor(color), width)
                if it.get("dash", default_dash):
                    pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.drawLine(QtCore.QPointF(seg[0], seg[1]),
                           QtCore.QPointF(seg[2], seg[3]))
                return seg

            # ---- 用户手动画线（青色，方框/直线 + 端点圆点 + 价格标签）----
            for it in (self.user_lines or []):
                if not isinstance(it, dict):
                    continue
                kind = it.get("kind")
                a, b = it.get("a") or {}, it.get("b") or {}
                try:
                    pa, pb = float(a.get("price")), float(b.get("price"))
                except Exception:
                    continue
                xa, ya = _xy(a.get("date"), pa)
                xb, yb = _xy(b.get("date"), pb)
                if xa is None or xb is None:
                    continue
                if kind == "rect":
                    box = _draw_rect_item(it, C_DRAW, alpha=26)
                    if box:
                        _label(f"{min(pa, pb):.2f}~{max(pa, pb):.2f}",
                               C_DRAW, box[0] + 4, box[1] + 9,
                               anchor="w", shifts=(0, 17, -17))
                else:
                    seg = _draw_seg_item(it, C_DRAW, width=1.6,
                                         default_dash=False)
                    if not seg:
                        continue
                    p.setBrush(QtGui.QColor(C_DRAW))
                    p.setPen(QtCore.Qt.PenStyle.NoPen)
                    for px, py in ((xa, ya), (xb, yb)):
                        if (xmin - 1 <= px <= xmax + 1
                                and ymin - 1 <= py <= ymax + 1):
                            p.drawEllipse(QtCore.QPointF(px, py), 2.4, 2.4)
                    p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                    lx, ly, lp = ((xb, yb, pb) if xb >= xa
                                  else (xa, ya, pa))
                    if lx + 48 <= xmax:
                        _label(f"{lp:.2f}", C_DRAW, lx + 6, ly - 9,
                               anchor="w", bold=True)
                    else:
                        _label(f"{lp:.2f}", C_DRAW, lx - 6, ly - 9,
                               anchor="e", bold=True)

            # ---- AI 画线（金色价位 / 趋势，强调色区间）----
            ai = res.get("ai_lines") or {}
            if self.show_ai_lines and ai:
                for lv in ai.get("levels") or []:
                    try:
                        pp = float(lv.get("price") if isinstance(lv, dict)
                                   else lv)
                    except Exception:
                        continue
                    yy = ymap(pp)
                    if not (ymin <= yy <= ymax):
                        continue
                    p.setPen(QtGui.QPen(QtGui.QColor(C_GOLD), 1,
                                        QtCore.Qt.PenStyle.DashLine))
                    p.drawLine(QtCore.QPointF(xmin, yy),
                               QtCore.QPointF(xmax, yy))
                    if isinstance(lv, dict) and lv.get("label"):
                        _label("AI·" + str(lv.get("label"))[:12], C_GOLD,
                               xmin + 4, yy - 9, shifts=(0, -17, 17))
                for seg in ai.get("segs") or []:
                    _draw_seg_item(seg, C_GOLD, width=1.2,
                                   extend=bool(seg.get("extend")))
                for zn in ai.get("zones") or []:
                    _draw_rect_item(zn, C_ACCENT, alpha=24)

            # ---- 自动画线（对齐 Tk `_draw_auto_lines`）----
            auto = res.get("auto_lines") or {}
            if self.show_auto_lines and auto:
                col_zone = C_BLUE
                col_trend = C_GOLD
                col_channel = C_PURPLE
                col_warn = C_GOLD
                try:
                    close = float((auto.get("meta") or {}).get("close"))
                except (TypeError, ValueError):
                    close = None
                levels = auto.get("lines") or []
                segs_all = auto.get("segs") or []
                zones = auto.get("zones") or []
                notes = auto.get("notes") or []
                vis_max = int(v.get("n_real") or n_slots) - 1
                recent_from = vis_max - 44

                def _seg_vis(s):
                    a, b = (s or {}).get("a") or {}, (s or {}).get("b") or {}
                    ia = didx.get(a.get("date"))
                    ib = didx.get(b.get("date"))
                    if ia is None or ib is None:
                        return None
                    return (ia, ib) if ia <= ib else (ib, ia)

                def _seg_recent(s):
                    vv = _seg_vis(s)
                    if vv is None:
                        return False
                    kind = (s or {}).get("kind") or "trend"
                    lo_i, hi_i = vv
                    if kind == "trend":
                        return hi_i - lo_i >= 40 or lo_i >= recent_from
                    if kind == "channel":
                        return lo_i >= recent_from
                    return hi_i >= recent_from

                has_sup = any((lv or {}).get("kind") == "support"
                              for lv in levels)
                has_res = any((lv or {}).get("kind") == "resistance"
                              for lv in levels)
                has_trend = any((s or {}).get("kind") == "trend"
                                and _seg_recent(s) for s in segs_all)
                has_channel = any((s or {}).get("kind") == "channel"
                                  and _seg_recent(s) for s in segs_all)
                legend = []
                if has_sup:
                    legend.append(("支撑", C_DOWN))
                if has_res:
                    legend.append(("压力", C_UP))
                if has_trend:
                    legend.append(("趋势", col_trend))
                if has_channel:
                    legend.append(("通道", col_channel))
                if zones:
                    legend.append(("区间", col_zone))

                # 左上角图例（先占位，避免标签压上去）
                if legend:
                    t5_on = bool(res.get("t5_pred")
                                 and v.get("at_latest", True))
                    ly = ymin + (27 if t5_on else 12)
                    lx = xmin + 2
                    f_leg = self._font(8, family=self._ui_font_family)
                    p.setFont(f_leg)
                    fm = p.fontMetrics()
                    lw = fm.horizontalAdvance("自动线")
                    for name, _c in legend:
                        lw += 12 + fm.horizontalAdvance(name) + 6
                    if ly + 9 < ymax - 1 and lw + 8 < xmax - xmin:
                        placed.append(QtCore.QRectF(
                            lx - 2, ly - 9,
                            min(lx + lw, xmax) - (lx - 2), 18))
                        p.setPen(QtGui.QColor(C_TITLE))
                        p.drawText(QtCore.QPointF(lx, ly + 4), "自动线")
                        cx = lx + fm.horizontalAdvance("自动线") + 7
                        for name, _c in legend:
                            p.setPen(QtGui.QPen(QtGui.QColor(_c), 2))
                            p.drawLine(QtCore.QPointF(cx, ly),
                                       QtCore.QPointF(cx + 8, ly))
                            cx += 10
                            p.setPen(QtGui.QColor(_c))
                            p.drawText(QtCore.QPointF(cx, ly + 4), name)
                            cx += fm.horizontalAdvance(name) + 6

                # 先画全部几何（区间/水平位/趋势通道），最后统一放标签，
                # 避免后画的趋势线压住先画的水平位标签（v7.7.7）。
                zone_labels = []
                for z in zones[:12]:
                    box = _draw_rect_item(z, col_zone, alpha=24)
                    if not box:
                        continue
                    zone_labels.append(
                        (f"自动·{z.get('label') or '区间'}", col_zone,
                         box[0] + 5, box[1] + 9))

                # 水平位：支撑绿 / 压力红；最近两条加粗
                lvls = []
                for lv in levels[:8]:
                    try:
                        pv = float(lv.get("price"))
                    except (TypeError, ValueError):
                        continue
                    side = lv.get("kind")
                    if side not in ("support", "resistance"):
                        side = "resistance"
                    lab = str(lv.get("label")
                              or ("支撑" if side == "support" else "压力"))
                    lvls.append((side, pv, lab))
                near = {}
                if close and close > 0:
                    for side in ("support", "resistance"):
                        arr = [pp for s, pp, _ in lvls if s == side]
                        if arr:
                            near[side] = min(arr,
                                             key=lambda pp: abs(pp - close))
                level_labels = []
                for side, pv, lab in lvls:
                    yy = ymap(pv)
                    if not (ymin <= yy <= ymax):
                        continue
                    col = C_DOWN if side == "support" else C_UP
                    strong = (side in near
                              and abs(pv - near[side]) <= 1e-6)
                    pen = QtGui.QPen(QtGui.QColor(col),
                                     2 if strong else 1)
                    pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                    p.setPen(pen)
                    p.drawLine(QtCore.QPointF(xmin, yy),
                               QtCore.QPointF(xmax, yy))
                    level_labels.append(
                        (f"自动·{lab} {pv:.2f}", col, yy, strong))

                # 趋势 / 通道 / 破位幽灵线
                seg_labels = []
                for sg_ in segs_all[:8]:
                    try:
                        a, b = sg_.get("a") or {}, sg_.get("b") or {}
                        ia = didx.get(a.get("date"))
                        ib = didx.get(b.get("date"))
                        if ia is None or ib is None:
                            continue
                        x1, y1 = xs(ia), ymap(float(a["price"]))
                        x2, y2 = xs(ib), ymap(float(b["price"]))
                    except (KeyError, TypeError, ValueError):
                        continue
                    kind = sg_.get("kind") or "trend"
                    col = {"trend": col_trend, "channel": col_channel,
                           "support": C_DOWN, "resistance": C_UP}.get(
                               kind, col_trend)
                    ghost = str(sg_.get("label") or "").startswith("破位")
                    if not _seg_recent(sg_):
                        continue
                    if sg_.get("extend") and x2 != x1:
                        t = (xmax - x1) / (x2 - x1)
                        x2, y2 = xmax, y1 + t * (y2 - y1)
                    seg = _clip(x1, y1, x2, y2)
                    if not seg:
                        continue
                    pen = QtGui.QPen(QtGui.QColor(col),
                                     2 if kind == "trend" else 1)
                    if sg_.get("dash") or ghost or kind == "channel":
                        pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                    p.setPen(pen)
                    p.drawLine(QtCore.QPointF(seg[0], seg[1]),
                               QtCore.QPointF(seg[2], seg[3]))
                    lab = sg_.get("label")
                    if lab and not ghost:
                        seg_labels.append((f"自动·{lab}", col, seg, kind))

                # 破位 / 文字标注（优先占位，虚线引线；同文去重）
                seen_notes = set()
                for nt in notes[:6]:
                    try:
                        i = didx.get(nt.get("date"))
                        if i is None or i < recent_from:
                            continue
                        x, y = xs(i), ymap(float(nt["price"]))
                    except (KeyError, TypeError, ValueError):
                        continue
                    ntxt = str(nt.get("text") or "")
                    if ntxt in seen_notes:
                        continue
                    seen_notes.add(ntxt)
                    box = _label(f"自动·{ntxt}", col_warn,
                                 x + 8, y - 12, bold=True,
                                 text_color=C_TITLE,
                                 shifts=(0, -17, 17, -34, 34, -51, 51))
                    if box:
                        tx = (box.left() if box.left() > x
                              else box.right())
                        ty = (box.top() + box.bottom()) / 2.0
                        pen = QtGui.QPen(QtGui.QColor(col_warn), 1)
                        pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                        p.setPen(pen)
                        p.drawLine(QtCore.QPointF(x, y),
                                   QtCore.QPointF(tx, ty))

                # 标签统一画在线条之上：水平位 > 区间 > 趋势/通道
                for txt, col, yy, strong in level_labels:
                    _label(txt, col, xmax - 4, yy, anchor="e",
                           bold=strong, alt_x=xmin + 4)
                for txt, col, lx, ly in zone_labels:
                    _label(txt, col, lx, ly, text_color=C_TITLE,
                           shifts=(0, -17, 17))
                for txt, col, seg, kind in seg_labels:
                    mx = (seg[0] + seg[2]) / 2.0
                    my = (seg[1] + seg[3]) / 2.0
                    _label(txt, col, mx + 4, my - 10,
                           bold=(kind == "trend"),
                           shifts=(0, -17, 17, -34, 34))

            p.restore()

        def _paint_preview(self, p, d):
            a, b = d["a"], d["b"]
            pen = QtGui.QPen(QtGui.QColor(C_ACCENT), 1.5)
            pen.setStyle(QtCore.Qt.PenStyle.DashLine)
            p.setPen(pen)
            if d["kind"] == "rect":
                x0, x1 = sorted((a["x"], b["x"]))
                y0, y1 = sorted((a["y"], b["y"]))
                p.setOpacity(0.12)
                p.fillRect(QtCore.QRectF(x0, y0, x1 - x0, y1 - y0),
                           QtGui.QColor(C_DRAW).lighter(150))
                p.drawRect(QtCore.QRectF(x0, y0, x1 - x0, y1 - y0))
                p.setOpacity(1.0)
            else:
                p.drawLine(QtCore.QPointF(a["x"], a["y"]),
                           QtCore.QPointF(b["x"], b["y"]))
            p.setBrush(QtGui.QColor(C_DRAW))
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawEllipse(QtCore.QPointF(b["x"], b["y"]), 3, 3)
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawText(QtCore.QPointF(b["x"] + 6, b["y"] - 6),
                       f"{b['price']:.2f}")


    class ChartPane(QtWidgets.QWidget):
        focusRequested = Signal(object)

        def __init__(self, main, code="", parent=None):
            super().__init__(parent)
            self.main = main
            self.code = ""
            self.res = None
            self.gen = 0
            self.period = "日K"
            self._build()
            if code:
                self.load_code(code)

        def _build(self):
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(1)
            hdr = QtWidgets.QHBoxLayout()
            hdr.setContentsMargins(4, 2, 4, 2)
            self.ent = QtWidgets.QLineEdit()
            self.ent.setFixedWidth(96)
            self.ent.setPlaceholderText("代码")
            self.ent.returnPressed.connect(self._entry_run)
            hdr.addWidget(self.ent)
            self.name_lbl = QtWidgets.QLabel("待加载")
            self.name_lbl.setStyleSheet(f"color:{C_TITLE};font-weight:bold;")
            hdr.addWidget(self.name_lbl, 1)
            self.ind_cb = QtWidgets.QComboBox()
            self.ind_cb.addItems(IND_NAMES)
            self.ind_cb.setFixedWidth(74)
            self.ind_cb.currentTextChanged.connect(self._ind_changed)
            hdr.addWidget(self.ind_cb)
            lay.addLayout(hdr)
            self.chart = ChartWidget()
            lay.addWidget(self.chart, 1)
            self.chart.clicked.connect(
                lambda: self.focusRequested.emit(self))
            self.chart.hoverChanged.connect(self.main.on_chart_hover)
            self.chart.openCode.connect(self.main.open_code)
            self.chart.viewChanged.connect(self.main.on_chart_view)
            self.chart.drawCancelled.connect(self.main._cancel_draw_tools)
            self.chart.undoRequested.connect(self.main._undo_user_line)
            self.chart.toolChanged.connect(self.main._sync_draw_buttons)

        def _entry_run(self):
            self.load_code(self.ent.text().strip())

        def _ind_changed(self, name):
            self.chart.ind_name = name or "MACD"
            self.chart.update()

        def load_code(self, code):
            try:
                sg = _sg()
                full = sg.normalize_code(code)
            except Exception as e:
                self.main.status_msg(f"代码有误: {e}")
                return
            self.code = full
            self.ent.setText(full)
            try:
                self.main._session_save_later()
            except Exception:
                pass
            self.gen += 1
            gen = self.gen
            self.name_lbl.setText("加载中...")
            try:
                self.main._refresh_tab_title_for_pane(self)
            except Exception:
                pass
            self.main._start_analyze(full, pane=self, gen=gen)

        def on_res(self, res):
            self.res = res
            # v7.7.7：恢复会话内自动画线缓存（切股/重新分析不再丢图层）
            try:
                cached = (getattr(self.main, "_auto_lines", {}) or {}).get(
                    res.get("full_code") or "")
                if cached:
                    res["auto_lines"] = cached
            except Exception:
                pass
            q = res.get("quote") or {}
            self.name_lbl.setText(
                f"{q.get('name') or ''} {res.get('full_code') or ''}"
                + (f"  {res.get('phase')}" if res.get("phase") else ""))
            self.chart.minute_data = None
            self.chart.set_res(res)
            if self.period and self.period != "日K":
                self.main._start_minute(self, self.period)

        def set_period(self, label):
            self.period = label or "日K"
            if self.period == "日K":
                self.chart.minute_data = None
                self.chart.update()
            else:
                self.main._start_minute(self, self.period)


    class ChartTabPage(QtWidgets.QWidget):
        def __init__(self, main, name="布局", split=1, symbols=None,
                     parent=None):
            super().__init__(parent)
            self.main = main
            self.name = name
            self.split = split
            self.panes = []
            self.active_idx = 0
            self.grid = QtWidgets.QGridLayout(self)
            self.grid.setContentsMargins(2, 2, 2, 2)
            self.grid.setSpacing(2)
            syms = list(symbols or [])
            self._set_split(split, syms, initial=True)

        def _pos(self, n):
            return {1: [(0, 0)], 2: [(0, 0), (0, 1)],
                    4: [(0, 0), (0, 1), (1, 0), (1, 1)]}[n]

        def _set_split(self, n, symbols=None, initial=False):
            if n not in (1, 2, 4):
                n = 1
            self.split = n
            while self.grid.count():
                self.grid.takeAt(0)
            old = list(self.panes)
            self.panes = []
            for i in range(n):
                if i < len(old):
                    pane = old[i]
                    self.panes.append(pane)
                else:
                    code = ""
                    if symbols and i < len(symbols):
                        code = symbols[i] or ""
                    pane = ChartPane(self.main, code="")
                    pane.focusRequested.connect(self._focus)
                    self.panes.append(pane)
                    if code:
                        QtCore.QTimer.singleShot(
                            80 + 80 * i,
                            lambda p=pane, c=code: p.load_code(c))
            for p in old:
                if p not in self.panes:
                    p.setParent(None)
                    p.deleteLater()
            pos = self._pos(n)
            for p, (r, c) in zip(self.panes, pos):
                self.grid.addWidget(p, r, c)
                p.show()
            for r in range(2):
                self.grid.setRowStretch(r, 1 if r < (2 if n == 4 else 1) else 0)
            for c in range(2):
                self.grid.setColumnStretch(c, 1 if c < (2 if n >= 2 else 1) else 0)
            self.active_idx = min(self.active_idx, len(self.panes) - 1)
            self._focus(self.panes[self.active_idx])
            try:
                self.main._refresh_chart_tab_title(self)
            except Exception:
                pass

        def set_split(self, n, watch_codes=None):
            self._set_split(n)
            if n >= 2 and watch_codes:
                for i, p in enumerate(self.panes):
                    if not p.code and i < len(watch_codes):
                        p.load_code(watch_codes[i])

        def _focus(self, pane):
            if pane in self.panes:
                self.active_idx = self.panes.index(pane)
            self.update_style()
            self.main._sync_active_chart()

        def update_style(self):
            for i, p in enumerate(self.panes):
                on = (i == self.active_idx)
                p.setStyleSheet(
                    "ChartPane{border:%dpx solid %s;}" %
                    (2 if on else 1, C_ACCENT if on else C_BORDER))

        def active_pane(self):
            if not self.panes:
                return None
            return self.panes[min(self.active_idx, len(self.panes) - 1)]

        def symbol(self):
            p = self.active_pane()
            return p.code if p else ""


    class HomePage(QtWidgets.QWidget):
        openTool = Signal(str)
        openChart = Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(26, 18, 26, 18)
            t = QtWidgets.QLabel("新标签页")
            t.setStyleSheet(f"color:{C_TITLE};font-size:22px;font-weight:bold;")
            lay.addWidget(t)
            s = QtWidgets.QLabel("选择工具标签页，或新建图表布局")
            s.setStyleSheet(f"color:{C_AXIS};")
            lay.addWidget(s)
            top = QtWidgets.QHBoxLayout()
            for title, desc, sig, arg in (
                    ("超级图表", "在当前新标签页打开图表，沿用当前标的",
                     self.openChart, "home"),
                    ("新建图表标签", "新建独立图表布局标签（1/2/4 屏）",
                     self.openChart, "new")):
                top.addWidget(self._card(title, desc, sig, arg), 1)
            lay.addLayout(top)
            grid = QtWidgets.QGridLayout()
            grid.setSpacing(10)
            for i, (key, desc) in enumerate(TOOL_DEFS):
                btn = self._card(key, desc, self.openTool, key)
                grid.addWidget(btn, i // 4, i % 4)
            for c in range(4):
                grid.setColumnStretch(c, 1)
            lay.addLayout(grid)
            lay.addStretch(1)
            hint = QtWidgets.QLabel(
                "提示：顶部标签可拖拽排序；右键标签可重命名/关闭；"
                "Ctrl+T 新标签页，Ctrl+W 关闭，Ctrl+Tab 切换")
            hint.setStyleSheet(f"color:{C_AXIS};")
            lay.addWidget(hint)

        def _card(self, title, desc, sig, arg):
            b = QtWidgets.QPushButton(f"{title}\n{desc}")
            b.setMinimumHeight(88)
            b.setStyleSheet(
                f"QPushButton{{text-align:left;padding:10px 12px;"
                f"background:{C_PANEL};border:1px solid {C_BORDER};"
                f"color:{C_TITLE};font-size:12px;}}"
                f"QPushButton:hover{{background:{C_HOVER};"
                f"border-color:{C_ACCENT};}}")
            b.clicked.connect(lambda: sig.emit(arg))
            return b


    # ---------------- 工具标签页 ----------------
    class ToolPage(QtWidgets.QWidget):
        def __init__(self, main, title, desc="", parent=None):
            super().__init__(parent)
            self.main = main
            self.lay = QtWidgets.QVBoxLayout(self)
            self.lay.setContentsMargins(10, 8, 10, 8)
            head = QtWidgets.QLabel(title)
            head.setStyleSheet(f"color:{C_TITLE};font-size:16px;font-weight:bold;")
            self.lay.addWidget(head)
            if desc:
                d = QtWidgets.QLabel(desc)
                d.setStyleSheet(f"color:{C_AXIS};")
                self.lay.addWidget(d)
            self.top = QtWidgets.QHBoxLayout()
            self.lay.addLayout(self.top)
            self.body = QtWidgets.QVBoxLayout()
            self.lay.addLayout(self.body, 1)


    class BacktestCurve(QtWidgets.QWidget):
        """收益/回撤曲线：训练段画净值，验证段只显示底色与分界。"""
        def __init__(self, parent=None):
            super().__init__(parent)
            self.bt = None
            self.side = "总共"
            self.setMinimumHeight(300)

        def set_data(self, bt, side="总共"):
            self.bt = bt
            self.side = side or "总共"
            self.update()

        def _side_bt(self):
            bt = self.bt or {}
            key = {"总共": "combined", "多头": "long",
                   "空头": "short"}.get(self.side, "combined")
            return bt.get(key) or (bt if self.side == "总共" else None)

        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            W, H = max(480, self.width()), max(240, self.height())
            p.fillRect(0, 0, self.width(), self.height(),
                       QtGui.QColor(C_BG))
            m = self._side_bt()
            if not self.bt or not m or not m.get("curve"):
                p.setPen(QtGui.QColor(C_AXIS))
                p.setFont(QtGui.QFont("Microsoft YaHei", 9))
                txt = ("该市场未开启做空，无空头曲线"
                       if self.side == "空头" else "信号不足，无收益曲线")
                p.drawText(12, 24, txt)
                p.end()
                return
            L, R, T, B = 56, 58, 20, 16
            h_eq = int((H - T - B) * 0.68)
            h_dd = (H - T - B) - h_eq - 14
            y0_dd = T + h_eq + 14
            curve = list(m.get("curve") or [])
            n = len(curve)
            si = int(m.get("split_i") or n)
            si = max(1, min(n, si))
            show = curve[:si]
            try:
                lo = min(min(show), 1.0)
                hi = max(max(show), 1.0)
                pad = max((hi - lo) * 0.08, 0.02)
                lo, hi = lo - pad, hi + pad

                def xm(i):
                    return L + (W - L - R) * (i / max(n - 1, 1))

                def ym(v):
                    return T + (hi - v) / max(1e-9, hi - lo) * h_eq

                # 验证集区域
                if si < n:
                    xs_ = xm(si)
                    p.fillRect(QtCore.QRectF(xs_, T, W - R - xs_, H - B - T),
                               QtGui.QColor(C_PANEL))
                    pen = QtGui.QPen(QtGui.QColor(C_GOLD), 1,
                                     QtCore.Qt.PenStyle.DashLine)
                    p.setPen(pen)
                    p.drawLine(int(xs_), T, int(xs_), H - B)
                    p.setFont(QtGui.QFont("Microsoft YaHei", 8))
                    p.setPen(QtGui.QColor(C_GOLD))
                    p.drawText(int(L + 6), T + 12,
                               f"训练集 {int(si * 100 / n)}%（显示净值）")
                    p.setPen(QtGui.QColor(C_PRED))
                    p.drawText(int(xs_ + 6), T + 12,
                               f"验证集 {100 - int(si * 100 / n)}%（不显示净值）")
                # 网格/净值刻度
                p.setFont(QtGui.QFont("Consolas", 8))
                for k in range(5):
                    v = lo + (hi - lo) * k / 4
                    yy = ym(v)
                    pen = QtGui.QPen(QtGui.QColor(C_GRID), 1,
                                     QtCore.Qt.PenStyle.DashLine)
                    p.setPen(pen)
                    p.drawLine(int(L), int(yy), int(W - R), int(yy))
                    p.setPen(QtGui.QColor(C_AXIS))
                    p.drawText(QtCore.QRectF(0, yy - 7, L - 6, 14),
                               QtCore.Qt.AlignmentFlag.AlignRight
                               | QtCore.Qt.AlignmentFlag.AlignVCenter,
                               f"{v:.2f}")
                # 净值曲线
                x_end_tr = xm(max(si - 1, 0))
                path = QtGui.QPainterPath()
                for i, v in enumerate(show):
                    pt = QtCore.QPointF(xm(i), ym(v))
                    if i == 0:
                        path.moveTo(pt)
                    else:
                        path.lineTo(pt)
                p.setPen(QtGui.QPen(QtGui.QColor(C_GOLD), 2))
                p.drawPath(path)
                # 爆仓重置标注
                for d in (m.get("detail") or []):
                    if not d.get("reset"):
                        continue
                    xi = d.get("exit_i")
                    if xi is None or not (0 <= xi < si):
                        continue
                    xr = xm(xi)
                    p.setPen(QtGui.QPen(QtGui.QColor(C_DOWN), 1,
                                        QtCore.Qt.PenStyle.DashLine))
                    p.drawLine(int(xr), T + 2, int(xr), T + h_eq)
                    p.setPen(QtGui.QColor(C_DOWN))
                    p.drawText(int(xr + 3), int(T + h_eq - 4), "爆仓重置")
                # 交易点（训练段，信号过多省略）
                sig_pts = [s for s in (self.bt.get("_signals") or [])
                           if 0 <= s[0] < si]
                if len(sig_pts) <= 300:
                    for s_i, _day, s_t, _txt in sig_pts:
                        col = C_UP if s_t == "BUY" else C_DOWN
                        p.setBrush(QtGui.QColor(col))
                        p.setPen(QtCore.Qt.PenStyle.NoPen)
                        p.drawEllipse(QtCore.QPointF(xm(s_i),
                                                     T + h_eq - 2), 2, 2)
                # 回撤子图
                peak = 0.0
                dds = []
                for v in show:
                    peak = max(peak, v)
                    dds.append(v / peak - 1 if peak > 0 else 0.0)
                dd_lo = min(min(dds), -0.01)
                for k in range(3):
                    v = dd_lo * k / 2
                    yy = y0_dd + (0 - v) / max(1e-9, 0 - dd_lo) * h_dd
                    p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1,
                                        QtCore.Qt.PenStyle.DashLine))
                    p.drawLine(int(L), int(yy), int(W - R), int(yy))
                    p.setPen(QtGui.QColor(C_AXIS))
                    p.drawText(QtCore.QRectF(0, yy - 7, L - 6, 14),
                               QtCore.Qt.AlignmentFlag.AlignRight
                               | QtCore.Qt.AlignmentFlag.AlignVCenter,
                               f"{v * 100:.1f}%")
                dd_path = QtGui.QPainterPath()
                dd_path.moveTo(L, y0_dd)
                for i, v in enumerate(dds):
                    dd_path.lineTo(xm(i),
                                   y0_dd + (0 - v) / max(1e-9, 0 - dd_lo) * h_dd)
                dd_path.lineTo(x_end_tr, y0_dd)
                dd_path.closeSubpath()
                p.setPen(QtGui.QPen(QtGui.QColor(C_DOWN), 1))
                p.setBrush(QtGui.QColor(C_DOWN).darker(180))
                p.drawPath(dd_path)
                peak_t = 0.0
                mdd_t = 0.0
                for v in show:
                    peak_t = max(peak_t, v)
                    if peak_t > 0:
                        mdd_t = min(mdd_t, v / peak_t - 1)
                _sh = "" if self.side == "总共" else self.side
                p.setPen(QtGui.QColor(C_TITLE))
                p.setFont(QtGui.QFont("Microsoft YaHei", 9,
                                      QtGui.QFont.Weight.Bold))
                p.drawText(int(L), T - 6,
                           f"{_sh}训练集净值（起始=1.0） 期末 {show[-1]:.3f} "
                           f"({(show[-1] - 1) * 100:+.1f}%)  "
                           f"{_sh}训练最大回撤 {mdd_t * 100:.1f}%")
                p.setPen(QtGui.QColor(C_DOWN))
                p.setFont(QtGui.QFont("Microsoft YaHei", 8,
                                      QtGui.QFont.Weight.Bold))
                p.drawText(int(L), int(y0_dd - 9), f"{_sh}训练集回撤")
                rows_ = self.bt.get("_rows") or []
                if rows_:
                    p.setPen(QtGui.QColor(C_AXIS))
                    p.setFont(QtGui.QFont("Microsoft YaHei", 8))
                    p.drawText(
                        QtCore.QRectF(L, T - 20, W - L - R, 16),
                        QtCore.Qt.AlignmentFlag.AlignRight,
                        f"区间 {rows_[0].get('date','')} ~ "
                        f"{rows_[-1].get('date','')}")
            except Exception:
                pass
            p.end()


    class SignalWinPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "信号胜率",
                             "当前策略回测 · 收益曲线 · 交易明细（与 Tk 同引擎；"
                             "选中标签自动计算，策略变化自动重算）")
            self.main = main
            self.btn = QtWidgets.QPushButton("计算胜率/收益曲线")
            self.btn.clicked.connect(lambda: self.run(force=True))
            self.btn_export = QtWidgets.QPushButton("导出回测")
            self.btn_export.clicked.connect(self.export_bt)
            self.btn_rerun = QtWidgets.QPushButton("重选策略(全部组合)")
            self.btn_rerun.clicked.connect(lambda: self.main._rerun_strategy())
            for w in (self.btn, self.btn_export, self.btn_rerun):
                self.top.addWidget(w)
            self.top.addStretch(1)
            self._bt_last = None
            self._bt_busy = False
            self._bt_req_key = None
            self._bt_done_key = None
            self._det_rows = []
            self._det_sort = [None, False]

            self.nb = QtWidgets.QTabWidget()
            self.body.addWidget(self.nb, 1)

            # ---- 汇总页 ----
            f_sum = QtWidgets.QWidget()
            sl = QtWidgets.QVBoxLayout(f_sum)
            sl.setContentsMargins(4, 4, 4, 4)
            dirbar = QtWidgets.QHBoxLayout()
            dirbar.addWidget(QtWidgets.QLabel("方向"))
            self.dir_cb = QtWidgets.QComboBox()
            self.dir_cb.addItems(["总共", "多头", "空头"])
            self.dir_cb.setFixedWidth(80)
            self.dir_cb.currentTextChanged.connect(self._render_views)
            dirbar.addWidget(self.dir_cb)
            hint = QtWidgets.QLabel(
                "方向下拉切换图表/明细；汇总看上方三向  ·  融资/杠杆在 设置→交易/融资")
            hint.setStyleSheet(f"color:{C_AXIS};")
            dirbar.addWidget(hint, 1)
            sl.addLayout(dirbar)
            self.curve = BacktestCurve()
            sl.addWidget(self.curve)
            self.out = QtWidgets.QPlainTextEdit()
            self.out.setReadOnly(True)
            self.out.setFont(QtGui.QFont("Microsoft YaHei", 10))
            self.out.setStyleSheet(
                f"QPlainTextEdit{{background:{C_PANEL};color:{C_TITLE};"
                f"border:1px solid {C_BORDER};}}")
            self.out.setPlaceholderText("先分析一只股票，再计算信号胜率")
            sl.addWidget(self.out, 1)
            self.nb.addTab(f_sum, " 汇总 ")

            # ---- 交易明细页 ----
            f_det = QtWidgets.QWidget()
            dl = QtWidgets.QVBoxLayout(f_det)
            dl.setContentsMargins(4, 4, 4, 4)
            dtop = QtWidgets.QHBoxLayout()
            dtop.addWidget(QtWidgets.QLabel("筛选"))
            self.seg_cb = QtWidgets.QComboBox()
            self.seg_cb.addItems(["全部", "全期", "训练集", "验证集"])
            self.seg_cb.setFixedWidth(82)
            self.seg_cb.currentTextChanged.connect(self._render_detail)
            dtop.addWidget(self.seg_cb)
            self.stat_lbl = QtWidgets.QLabel(
                "先点【计算胜率/收益曲线】生成交易明细")
            self.stat_lbl.setStyleSheet(f"color:{C_AXIS};")
            dtop.addWidget(self.stat_lbl, 1)
            dl.addLayout(dtop)
            self.det_tbl = QtWidgets.QTableWidget(0, 11)
            self.det_tbl.setHorizontalHeaderLabels(
                ["向", "段", "#", "买入日", "买入价", "卖出日", "卖出价",
                 "杠杆", "价格收益", "杠杆收益", "原因"])
            self.det_tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.det_tbl.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            self.det_tbl.setAlternatingRowColors(True)
            self.det_tbl.verticalHeader().setVisible(False)
            hdr = self.det_tbl.horizontalHeader()
            hdr.setSectionResizeMode(
                QtWidgets.QHeaderView.ResizeMode.Interactive)
            hdr.setStretchLastSection(True)
            widths = (32, 56, 40, 92, 72, 92, 72, 54, 74, 78, 110)
            for i, wd in enumerate(widths):
                self.det_tbl.setColumnWidth(i, wd)
            hdr.sectionClicked.connect(self._sort_detail)
            dl.addWidget(self.det_tbl, 1)
            self.nb.addTab(f_det, " 交易明细 ")

        # ---- 数据/格式化 ----
        @staticmethod
        def _fmt_pct(v, sign=False):
            if v is None:
                return "-"
            try:
                return f"{float(v) * 100:+.1f}%" if sign \
                    else f"{float(v) * 100:.1f}%"
            except Exception:
                return "-"

        @staticmethod
        def _fmt_px(v):
            return "-" if v is None else f"{float(v):.2f}"

        @staticmethod
        def _side_bt(bt, side):
            key = {"总共": "combined", "多头": "long",
                   "空头": "short"}.get(side or "总共", "combined")
            return (bt or {}).get(key) or (bt if (side or "总共") == "总共"
                                           else None)

        def _cur_key(self, res=None):
            res = res or self.main.current_res()
            if not res:
                return None
            sg = _sg()
            fn = getattr(sg, "_strat_sig", None)
            try:
                sig = fn(res.get("strategy") or {}) if callable(fn) \
                    else repr(res.get("strategy"))
            except Exception:
                sig = repr(res.get("strategy"))
            return (res.get("full_code"), sig)

        def auto_run(self, res=None):
            res = res or self.main.current_res()
            if not res:
                self._bt_last = None
                self._bt_done_key = None
                if not self.out.toPlainText().strip() or (
                        "后台计算中" not in self.out.toPlainText()):
                    self.out.setPlainText(
                        "\n  请先【分析预测】一只股票，再计算信号胜率。\n"
                        "  （分析完成后本页会自动计算，无需重开工具窗）")
                self._det_rows = []
                self._render_views()
                return
            key = self._cur_key(res)
            if key is None or key == self._bt_done_key or self._bt_busy:
                return
            self.run(force=False)

        def run(self, force=True):
            res = self.main.current_res()
            if not res:
                self.out.setPlainText(
                    "请先【分析预测】一只股票，再计算信号胜率。\n"
                    "（分析完成后本页会自动计算，无需重开工具窗）")
                return
            if self._bt_busy:
                return
            key = self._cur_key(res)
            if not force and key == self._bt_done_key:
                return
            self._bt_busy = True
            self._bt_req_key = key
            self.btn.setEnabled(False)
            self.out.setPlainText(
                "\n  后台计算中…（重信号策略首次需全市场模型复算，"
                "约1~3分钟，期间界面可正常使用）")
            self.curve.set_data(None, self.dir_cb.currentText())
            code = res.get("full_code")
            sg = _sg()
            strat = res.get("strategy") or {}
            rp = (strat.get("params")
                  or sg.CFG.RISK_PARAMS.get(res.get("risk_mode"))
                  or sg.CFG.risk_params())

            def work(prog):
                try:
                    sg2 = _sg()
                    rows_bt = list(res.get("disp_rows") or [])
                    try:
                        fresh = sg2.get_daily(code)
                        if fresh and len(fresh) >= 30:
                            rows_bt = fresh
                    except Exception:
                        pass
                    if res.get("has_live") and rows_bt:
                        rows_bt = rows_bt[:-1]
                    if len(rows_bt) > sg2.ABL_BARS:
                        rows_bt = rows_bt[-sg2.ABL_BARS:]
                    try:
                        ind = (sg2.get_stock_info(code) or {}).get(
                            "industry") or ""
                    except Exception:
                        ind = ""
                    sig_use = sg2.strategy_signals_full(
                        rows_bt, strat, ind, full=code)
                    bt = sg2.backtest_signals(rows_bt, sig_use, rp=rp,
                                              full=code)
                    if bt:
                        bt["_signals"] = sig_use
                        bt["_rows"] = rows_bt
                        bt["_fresh"] = True
                    return bt, rows_bt
                except Exception as e:
                    return None, str(e)

            w = Worker(work)
            w.progress.connect(self.main.status_msg)
            w.result.connect(self._done)
            w.finished.connect(lambda: setattr(self, "_bt_busy", False))
            w.finished.connect(lambda: self.btn.setEnabled(True))
            self.main._keep_worker(w)
            w.start()

        def _done(self, pack):
            bt, extra = pack
            cur = self.main.current_res()
            if not cur:
                return
            if self._cur_key(cur) != self._bt_req_key:
                self.run(force=True)
                return
            if isinstance(extra, str) and bt is None and not isinstance(
                    extra, list):
                # work 内异常（rows_bt 不可能是 str）
                self.out.setPlainText("计算失败：" + extra)
                return
            rows_bt = extra if isinstance(extra, list) else list(
                cur.get("disp_rows") or [])
            bt = bt or {}
            if bt and rows_bt:
                bt["_rows"] = bt.get("_rows") or rows_bt
            self._bt_last = bt or {}
            self._bt_done_key = self._bt_req_key
            self._write_summary(bt, rows_bt, cur)
            self._render_views()

        def _write_summary(self, bt, rows_bt, res):
            sg = _sg()
            strat = res.get("strategy") or {}
            rp = (strat.get("params")
                  or sg.CFG.RISK_PARAMS.get(res.get("risk_mode"))
                  or sg.CFG.risk_params())
            L = []
            lbl = strat.get("label") or strat.get("algo") or "默认"
            win = (f"{rows_bt[0]['date']} ~ {rows_bt[-1]['date']}"
                   if rows_bt else "-")
            L.append(f"  当前策略：{lbl}（{win}，{len(rows_bt)} 根）")
            if not bt or bt.get("winrate") is None and not bt.get("trades"):
                if bt.get("_combined_none") or not bt:
                    L.append(
                        "该策略在近1000根窗口内没有可回测交易（信号不足）")
                    self.out.setPlainText("\n".join(L))
                    return
            sig_use = bt.get("_signals") or []

            def _seg(title, m, extra="", n_sig=None):
                if not m:
                    if n_sig == 0:
                        why = "该段无信号"
                    elif n_sig is not None:
                        why = f"该段 {n_sig} 个信号，但未形成可回测交易"
                    else:
                        why = "信号不足"
                    L.append(f"\n  ── {title} ──{extra}\n  {why}")
                    return
                L.append(
                    f"\n  ── {title} ──{extra}"
                    f"{'  （现生成）' if m.get('_fresh') or bt.get('_fresh') else ''}\n"
                    f"  交易 {m.get('trades', 0)} 次（已平仓 {m.get('closed', 0)}）  "
                    f"胜率 {self._fmt_pct(m.get('winrate'))}"
                    f"（{m.get('wins', 0)}/{m.get('closed', 0)}）\n"
                    f"  区间收益 {self._fmt_pct(m.get('total'), True)}  "
                    f"年化 {self._fmt_pct(m.get('ann'), True)}  "
                    f"最大回撤 {self._fmt_pct(m.get('mdd'))}\n"
                    f"  盈亏比 {float(m.get('profit_loss') or 0):.2f}  "
                    f"均盈 {self._fmt_pct(m.get('avg_win'), True)}  "
                    f"均亏 {self._fmt_pct(m.get('avg_loss'), True)}\n"
                    f"  杠杆后 盈亏比 {float(m.get('profit_loss_lev') or 0):.2f}  "
                    f"均盈 {self._fmt_pct(m.get('avg_win_lev'), True)}  "
                    f"均亏 {self._fmt_pct(m.get('avg_loss_lev'), True)}  "
                    f"实际杠杆 均{float(m.get('avg_lev') or 1):.1f}x/"
                    f"高{float(m.get('max_lev') or 1):.1f}x"
                    + (f"  爆仓 {m.get('liq_count', 0)} 笔（净值已重置）"
                       if m.get("liq_count") else "")
                    + (f"  回撤{m.get('maxdd', 0):g}%平仓 "
                       f"{m.get('dd_count')} 笔"
                       if m.get("dd_count") else ""))

            def _side_line(name, x):
                if not x:
                    return f"  {name}: 未开启（设置→交易/融资 可开）"
                return (f"  {name}: 全期 {self._fmt_pct(x.get('total'), True)}  "
                        f"年化 {self._fmt_pct(x.get('ann'), True)}  "
                        f"胜率 {self._fmt_pct(x.get('winrate'))}"
                        f"（{x.get('wins', 0)}/{x.get('closed', 0)}）"
                        f"  交易 {x.get('trades', 0)}"
                        f"  实际杠杆 {float(x.get('avg_lev') or 1):.1f}x"
                        + (f"  爆仓 {x.get('liq_count')} 笔（已重置）"
                           if x.get("liq_count") else "")
                        + (f"  回撤{x.get('maxdd', 0):g}%平仓 "
                           f"{x.get('dd_count')} 笔"
                           if x.get("dd_count") else ""))

            _adp = bt.get("adaptive")
            _trd = bt.get("trend")
            L.append("方向汇总（融资 %s，杠杆 %gx%s%s）：" % (
                "开" if bt.get("finance") else "关",
                float(bt.get("leverage") or 1.0),
                (f"，置信杠杆 {bt.get('conf_lo', 0.55):g}→"
                 f"{bt.get('conf_hi', 0.60):g}" if _adp else ""),
                ("，加密 MA60 闸门" if _trd else "")))
            L.append(_side_line("多头", bt.get("long")))
            L.append(_side_line("空头", bt.get("short")))
            L.append(_side_line("总共", bt.get("combined") or bt))
            if bt.get("winrate") is None:
                L.append("该策略在近1000根窗口内没有可回测交易（信号不足）")
            else:
                rows_ = bt.get("_rows") or res.get("disp_rows") or []
                si = bt.get("split_i")
                _seg("全期（无手续费）", bt,
                     f"  {rows_[0]['date']} ~ {rows_[-1]['date']}"
                     if rows_ else "")
                if bt.get("floating") is not None:
                    fd = (bt.get("detail") or [{}])[-1]
                    L.append(
                        f"  未平仓浮盈 价格 "
                        f"{self._fmt_pct(bt['floating'], True)}"
                        f"  杠杆后 {self._fmt_pct(fd.get('ret_lev'), True)}")
                if si and rows_:
                    n_tr = len([s for s in sig_use if s[0] < si])
                    _seg("训练集", bt.get("train"),
                         f"  {rows_[0]['date']} ~ {rows_[si - 1]['date']}",
                         n_sig=n_tr)
                    _seg("验证集", bt.get("val"),
                         f"  {rows_[si]['date']} ~ {rows_[-1]['date']}",
                         n_sig=len(sig_use) - n_tr)
                ics = []
                for h, k in ((1, "ic1"), (5, "ic5")):
                    ic, nic = (bt.get(k) or (None, 0))
                    ics.append(
                        f"IC(T+{h})={'%.3f' % ic if ic is not None else '-'}"
                        f"(n={nic})")
                L.append("\n  ── 信号质量 ──\n  " + "  ".join(ics))
                fwd = bt.get("fwd") or {}
                for typ, name in (("BUY", "买入信号后"),
                                  ("SELL", "卖出信号后")):
                    rec = fwd.get(typ) or {}
                    parts = []
                    for h in (1, 5):
                        n_, avg, up = rec.get(h, (0, None, None))
                        if avg is None:
                            parts.append(f"T+{h} 无样本")
                        else:
                            parts.append(
                                f"T+{h} 均值{avg * 100:+.2f}% "
                                f"上涨{up * 100:.0f}%(n={n_})")
                    L.append(f"  {name}: " + "  ".join(parts))
                try:
                    exit_note = sg._bt_exit_note(rp)
                except Exception:
                    exit_note = "-"
                L.append(
                    "\n  提示：多头/空头/总共同信号、同风险参数；"
                    "总=反转系统（多空不叠加），\n"
                    "  多头=BUY开/SELL平，空头=SELL开/BUY平；"
                    "融资关闭时杠杆按 1 倍；\n"
                    "  v7.5.8 逐笔=价格收益×实际杠杆，含 0.5% 维持保证金爆仓"
                    "（净值重置为1并标注）；\n"
                    "  自适应=quant 置信度杠杆 1+(上限-1)×((概率-低)/(高-低))；\n"
                    "  回测按满仓权益计算；K线悬停的「调仓至X成」是 quant 单票基准建议；\n"
                    "  爆仓后净值重置，区间收益=最近一段、最大回撤含重置前；\n"
                    "  回撤平仓：仅 crypto，权益从峰值回撤达到设置%时"
                    "平仓（可继续开仓）；\n"
                    f"  用所选策略信号，T日收盘信号/T+1成交，"
                    f"退出规则: {exit_note}；\n"
                    "  训练/验证按 val=max(200,n/4) 切分，验证集不参与选型。")
            self.out.setPlainText("\n".join(L))
            self.out.verticalScrollBar().setValue(0)

        def _render_views(self, *_a):
            side = self.dir_cb.currentText()
            bt = self._bt_last or {}
            self.curve.set_data(bt if bt else None, side)
            self._fill_detail(bt, side)

        def _fill_detail(self, bt, side):
            self._det_rows = []
            m0 = self._side_bt(bt, side)
            for seg, m in (("全期", m0),
                           ("训练集", (m0 or {}).get("train")),
                           ("验证集", (m0 or {}).get("val"))):
                for i, d in enumerate(((m or {}).get("detail") or []), 1):
                    tag = ("open" if d.get("reason") == "持仓中" else
                           ("win" if (d.get("ret_lev") or 0) > 0 else "loss"))
                    self._det_rows.append({
                        "side": d.get("side") or "",
                        "seg": seg, "n": i,
                        "ed": d.get("entry_date") or "-",
                        "ep": d.get("entry_px"),
                        "xd": d.get("exit_date"),
                        "xp": d.get("exit_px"),
                        "ret": d.get("ret"),
                        "ret_lev": d.get("ret_lev"),
                        "lev": d.get("lev"),
                        "reason": d.get("reason") or "",
                        "tag": tag})
            self._render_detail()

        def _sort_detail(self, col):
            keymap = ("side", "seg", "n", "ed", "ep", "xd", "xp",
                      "lev", "ret", "ret_lev", "reason")
            if col < 0 or col >= len(keymap):
                return
            col_key = keymap[col]
            if self._det_sort[0] == col_key:
                self._det_sort[1] = not self._det_sort[1]
            else:
                self._det_sort = [col_key, False]
            self._render_detail()

        def _render_detail(self, *_a):
            segf = self.seg_cb.currentText()
            rows = [r for r in self._det_rows
                    if segf == "全部" or r["seg"] == segf]
            col = self._det_sort[0]
            if col:
                def _key(r):
                    v = r.get(col)
                    return (1, "") if v is None else (0, v)
                try:
                    rows = sorted(rows, key=_key,
                                  reverse=self._det_sort[1])
                except TypeError:
                    pass
            self.det_tbl.setRowCount(len(rows))
            for i, r in enumerate(rows):
                vals = [
                    r.get("side", ""), r["seg"], str(r["n"]), r["ed"],
                    self._fmt_px(r["ep"]), r["xd"] or "—",
                    self._fmt_px(r["xp"]),
                    "-" if r.get("lev") is None
                    else f"{float(r['lev']):.1f}x",
                    "-" if r["ret"] is None
                    else f"{float(r['ret']) * 100:+.2f}%",
                    "-" if r.get("ret_lev") is None
                    else f"{float(r['ret_lev']) * 100:+.2f}%",
                    r["reason"]]
                color = (C_ACCENT if r["tag"] == "open" else
                         (C_UP if r["tag"] == "win" else C_DOWN))
                for j, v in enumerate(vals):
                    item = QtWidgets.QTableWidgetItem(v)
                    item.setForeground(QtGui.QColor(color))
                    if j in (2, 4, 6, 7, 8, 9):
                        item.setTextAlignment(
                            QtCore.Qt.AlignmentFlag.AlignRight
                            | QtCore.Qt.AlignmentFlag.AlignVCenter)
                    self.det_tbl.setItem(i, j, item)
            n_win = len([r for r in rows
                         if (r.get("ret_lev") or 0) > 0])
            n_cl = len([r for r in rows if r["reason"] != "持仓中"])
            self.stat_lbl.setText(
                f"{segf}: {len(rows)} 笔（已平 {n_cl}，胜 {n_win}）"
                f"｜点列头排序")

        def export_bt(self):
            bt = self._bt_last
            if not bt:
                QtWidgets.QMessageBox.information(
                    self, "导出", "请先计算胜率/收益曲线")
                return
            import json
            r = self.main.current_res() or {}
            strat = r.get("strategy") or {}
            rows_ = bt.get("_rows") or r.get("disp_rows") or []
            curve = bt.get("curve") or []
            peak = 0.0
            dds = []
            for v in curve:
                peak = max(peak, v)
                dds.append((v / peak - 1) if peak > 0 else 0.0)
            sg = _sg()
            try:
                params = strat.get("params") or sg.CFG.risk_params()
            except Exception:
                params = strat.get("params") or {}
            payload = {
                "kind": "gui_backtest",
                "version": getattr(sg, "APP_VERSION", ""),
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "code": r.get("full_code"),
                "name": (r.get("quote") or {}).get("name", ""),
                "strategy": {"label": strat.get("label", "默认·未消融"),
                             "algo": strat.get("algo"),
                             "mode": strat.get("mode"), "params": params},
                "range": [rows_[0]["date"], rows_[-1]["date"]] if rows_
                else [],
                "split_i": bt.get("split_i"),
                "adj": "mul_qfq_sina",
                "data_end": rows_[-1]["date"] if rows_ else "",
                "full": {k: v for k, v in bt.items()
                         if k not in ("curve", "trades_list", "trades_lev",
                                      "train", "val", "_signals", "_rows",
                                      "detail", "long", "short", "combined")},
                "sides": {
                    s: {k: v for k, v in (bt.get(s) or {}).items()
                        if k not in ("curve", "trades_list", "trades_lev",
                                     "train", "val", "detail")}
                    for s in ("long", "short", "combined")},
                "train": bt.get("train"), "val": bt.get("val"),
                "trades_detail": {
                    "full": bt.get("detail") or [],
                    "train": (bt.get("train") or {}).get("detail") or [],
                    "val": (bt.get("val") or {}).get("detail") or []},
                "ic1": bt.get("ic1"), "ic5": bt.get("ic5"),
                "fwd": bt.get("fwd"),
                "curve_dates": [x["date"] for x in rows_],
                "curve": curve, "drawdown": dds,
                "signals": [[s[0], s[1], s[2], s[3]]
                            for s in (bt.get("_signals")
                                      or r.get("signals") or [])],
            }
            try:
                gdir = os.path.join(os.path.dirname(
                    os.path.abspath(getattr(sg, "DB_PATH", HERE))),
                    "research", "gui_backtests")
                os.makedirs(gdir, exist_ok=True)
                gp = os.path.join(
                    gdir, f"gui_{r.get('full_code','')}_"
                          f"{time.strftime('%Y%m%d_%H%M%S')}.json")
                with open(gp, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, default=str)
            except Exception:
                pass
            fn, _flt = QtWidgets.QFileDialog.getSaveFileName(
                self, "导出回测",
                os.path.join(HERE, f"回测_{r.get('full_code','')}_"
                                   f"{time.strftime('%Y%m%d')}.txt"),
                "文本报告 (*.txt);;净值曲线CSV (*.csv);;JSON数据 (*.json)")
            if not fn:
                return

            def _curve_lines():
                return [f"{(rows_[i]['date'] if i < len(rows_) else '')},"
                        f"{v:.6f},{dds[i]:.6f}\n"
                        for i, v in enumerate(curve)]

            def _detail_lines():
                out = []
                for seg, m in (("全期", bt), ("训练集", bt.get("train")),
                               ("验证集", bt.get("val"))):
                    for i, d in enumerate((m or {}).get("detail") or [], 1):
                        px = ("" if d.get("exit_px") is None
                              else format(d["exit_px"], ".4f"))
                        out.append(
                            f"{seg},{i},{d.get('entry_date') or ''},"
                            f"{format(d.get('entry_px') or 0, '.4f')},"
                            f"{d.get('exit_date') or ''},{px},"
                            f"{format(d.get('ret') or 0, '.6f')},"
                            f"{d.get('reason') or ''}\n")
                return out

            try:
                if fn.lower().endswith(".csv"):
                    with open(fn, "w", encoding="utf-8-sig",
                              newline="") as f:
                        f.write("date,net_value,drawdown\n")
                        f.writelines(_curve_lines())
                elif fn.lower().endswith(".json"):
                    with open(fn, "w", encoding="utf-8") as f:
                        json.dump(payload, f, ensure_ascii=False, indent=1,
                                  default=str)
                else:
                    head = (
                        "=" * 60 + "\n单股回测（信号胜率）\n"
                        f"股票: {r.get('full_code','')}  "
                        f"策略: {strat.get('label', '默认·未消融')}\n"
                        f"参数: {params}\n"
                        f"区间: {payload['range']}\n"
                        f"作者：{getattr(sg, 'AUTHOR', '')}  "
                        f"邮箱：{getattr(sg, 'AUTHOR_EMAIL', '')}  "
                        f"QQ：{getattr(sg, 'AUTHOR_QQ', '')}\n"
                        f"{getattr(sg, 'DISCLAIMER', '')}\n" + "=" * 60 + "\n")
                    with open(fn, "w", encoding="utf-8") as f:
                        f.write(head)
                        f.write(self.out.toPlainText().rstrip() + "\n")
                        f.write("\n-- 交易明细(段,序,买入日,买入价,卖出日,"
                                "卖出价,收益,原因) --\n")
                        f.writelines(_detail_lines())
                        f.write("\n-- 净值曲线数据(日期,净值,回撤) --\n")
                        f.writelines(_curve_lines())
                self.main.status_msg(
                    f"已导出: {fn}（副本存 research/gui_backtests/）")
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "导出失败", str(e))


    class FundamentalsPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "基本面信息",
                             "历史财报关键指标与规则分析（东财 F10 · 最多 12 期 · "
                             "6 小时缓存 · 多源容灾+熔断）")
            res = main.current_res() or {}
            self.code = QtWidgets.QLineEdit()
            self.code.setMaximumWidth(120)
            self.code.setPlaceholderText("代码")
            try:
                cur = (res.get("full_code") or
                       (main.current_pane().code if main.current_pane()
                        else ""))
                if cur:
                    self.code.setText(cur)
            except Exception:
                pass
            self.btn = QtWidgets.QPushButton("抓取财报并分析")
            self.btn.clicked.connect(self.fetch)
            self.code.returnPressed.connect(self.fetch)
            self.top.addWidget(QtWidgets.QLabel("代码"))
            self.top.addWidget(self.code)
            self.top.addWidget(self.btn)
            self.top.addStretch(1)
            self.cols = ("报告期", "公告日", "营收(亿)", "营收同比", "净利(亿)",
                         "净利同比", "扣非同比", "EPS", "EPS同比", "ROE",
                         "毛利率", "净利率", "负债率")
            self.tbl = QtWidgets.QTableWidget(0, len(self.cols))
            self.tbl.setHorizontalHeaderLabels(list(self.cols))
            self.tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.tbl.verticalHeader().setVisible(False)
            self.tbl.horizontalHeader().setStretchLastSection(True)
            self.body.addWidget(self.tbl, 1)
            self.txt = QtWidgets.QTextBrowser()
            self.txt.setStyleSheet(
                f"QTextBrowser{{background:{C_PANEL};color:{C_TITLE};"
                f"border:1px solid {C_BORDER};}}")
            self.body.addWidget(self.txt, 1)

        def _cur_code(self):
            c = self.code.text().strip()
            if c:
                return c
            p = self.main.current_pane()
            return p.code if p else ""

        @staticmethod
        def _fmt(v, div=1.0, pct=False):
            if not isinstance(v, (int, float)):
                return "-"
            return f"{v:+.1f}%" if pct else f"{v / div:,.2f}"

        def fetch(self):
            code = self._cur_code()
            if not code:
                self.txt.setPlainText("请先输入代码或分析一只股票")
                return
            try:
                code = _sg().normalize_code(code)
            except Exception as e:
                self.txt.setPlainText("代码无效：" + str(e))
                return
            self.btn.setEnabled(False)
            self.txt.setPlainText(
                f"正在抓取 {code} 历史财报关键数据（东财 F10）...")

            def work(prog):
                sg = _sg()
                rows = sg.fetch_f10_metrics(code, periods=12)
                return code, rows, sg.fundamentals_summary(code, rows)

            w = Worker(work)
            w.progress.connect(self.main.status_msg)
            w.result.connect(self._done)
            w.error.connect(lambda e: self.txt.setPlainText(
                f"抓取失败：{e}\n（数据源失败会自动熔断，稍后可重试；"
                "新上市/非上市公司可能没有历史财报）"))
            w.finished.connect(lambda: self.btn.setEnabled(True))
            self.main._keep_worker(w)
            w.start()

        def _done(self, pack):
            full, rows, summary = pack
            self.code.setText(full)
            rows = rows or []
            self.tbl.setRowCount(min(len(rows), 12))
            for i, r in enumerate(rows[:12]):
                vals = [
                    str(r.get("date_name") or r.get("rtype") or "-"),
                    str(r.get("notice") or "-")[:10],
                    self._fmt(r.get("rev"), 1e8),
                    self._fmt(r.get("rev_yoy"), pct=True),
                    self._fmt(r.get("np"), 1e8),
                    self._fmt(r.get("np_yoy"), pct=True),
                    self._fmt(r.get("kf_yoy"), pct=True),
                    self._fmt(r.get("eps")),
                    self._fmt(r.get("eps_yoy"), pct=True),
                    self._fmt(r.get("roe"), pct=True),
                    self._fmt(r.get("gm"), pct=True),
                    self._fmt(r.get("nm"), pct=True),
                    self._fmt(r.get("debt"), pct=True),
                ]
                for j, val in enumerate(vals):
                    item = QtWidgets.QTableWidgetItem(val)
                    if j >= 2:
                        item.setTextAlignment(
                            QtCore.Qt.AlignmentFlag.AlignRight
                            | QtCore.Qt.AlignmentFlag.AlignVCenter)
                    self.tbl.setItem(i, j, item)
            self.txt.setPlainText(summary or "")


    class DataToolsPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "数据工具",
                             "代码表/自选缓存/quant消融/ETF 同步（后台执行）")
            btns = [
                ("开始一键全量回测", self.main._run_full_backtest),
                ("打开回测仪表盘", self.main._open_dashboard),
                ("同步 quant 消融", self._sync_quant),
                ("应用推荐档到全部策略缓存", self._apply_quant_all),
                ("刷新A股代码表", self._refresh_codes),
                ("更新自选缓存", self._prefetch_watch),
                ("ETF 代码表+回填", self._etf_sync),
                ("清除过期策略缓存", self._clear_strat_cache),
            ]
            for txt, fn in btns:
                b = QtWidgets.QPushButton(txt)
                b.clicked.connect(fn)
                self.top.addWidget(b)
            self.top.addStretch(1)
            self.out = QtWidgets.QPlainTextEdit()
            self.out.setReadOnly(True)
            self.body.addWidget(self.out, 1)

        def _run(self, label, fn, done=None):
            self.out.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {label} 开始...")

            def work(prog):
                return fn(prog)

            w = Worker(work)
            w.progress.connect(lambda s: self.out.appendPlainText(str(s)))
            w.result.connect(lambda r: (self.out.appendPlainText(
                f"[{time.strftime('%H:%M:%S')}] {label} 完成: {r}"),
                done(r) if callable(done) else None))
            w.error.connect(lambda e: self.out.appendPlainText(
                f"[{time.strftime('%H:%M:%S')}] {label} 失败: {e}"))
            self.main._keep_worker(w)
            w.start()

        def _refresh_codes(self):
            self._run("刷新代码表", lambda p: (_sg().refresh_all_codes(
                progress=p, force=True), "已更新")[1])

        def _prefetch_watch(self):
            codes = _load_ini_codes()
            self._run("更新自选缓存", lambda p: _sg().prefetch(
                codes, progress=p) or f"{len(codes)}只")

        def _sync_quant(self):
            def work(p):
                sg = _sg()
                import ablation_quant
                prefer = (sg.CFG.RISK_MODE
                          if sg.CFG.RISK_MODE in sg.ABLATION_MODES else None)
                return ablation_quant.sync(
                    base=getattr(sg.CFG, "ABLATION_URL", "")
                    or ablation_quant.DEFAULT_BASE,
                    params=sg.ablation_risk_params(),
                    prefer_mode=prefer)
            self._run("quant消融同步", work)

        def _etf_sync(self):
            def work(p):
                sg = _sg()
                n = sg.refresh_etf_codes(progress=p)
                st = sg.backfill_etf_history(progress=p, workers=6)
                return f"代码表{n}只，回填{st}"
            self._run("ETF同步", work)

        def _apply_quant_all(self):
            import json
            path = os.path.join(HERE, "research", "ablation_gui_cache.json")
            if not os.path.isfile(path):
                QtWidgets.QMessageBox.warning(
                    self, "应用 quant 消融",
                    "还没有 quant 消融缓存，请先点「同步 quant 消融」")
                return

            def work(prog):
                sg = _sg()
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                n = 0
                with sg.db_conn(commit=True) as conn:
                    for code, c in (d.get("codes") or {}).items():
                        rec = (c or {}).get("recommend") or "稳健"
                        pref = getattr(sg.CFG, "RISK_MODE", "")
                        if pref in sg.ABLATION_MODES and pref in (
                                (c or {}).get("mode_candidates") or {}):
                            rec = pref
                        picked = ((c or {}).get("mode_candidates")
                                  or {}).get(rec)
                        if not picked:
                            continue
                        picked = dict(picked)
                        picked.pop("_stale", None)
                        va = picked.get("val")
                        if isinstance(va, dict) and va.get("trades") == 0:
                            va["trades"] = None
                        picked["ts"] = time.time()
                        sg._set_meta(conn, sg._strat_key(code),
                                     json.dumps(picked, ensure_ascii=False))
                        n += 1
                try:
                    sg.db_conn  # noop
                except Exception:
                    pass
                return n

            self._run("应用推荐档到全部策略缓存", work)

        def _clear_strat_cache(self):
            def work(p):
                sg = _sg()
                n = 0
                with sg.db_conn(commit=True) as conn:
                    rows = conn.execute(
                        "SELECT key FROM meta WHERE key LIKE 'strategy:%'"
                    ).fetchall()
                    for (k,) in rows:
                        conn.execute("DELETE FROM meta WHERE key=?", (k,))
                        n += 1
                return f"已清理 {n} 个策略缓存"
            self._run("清理策略缓存", work)


    class StudioPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "策略工坊",
                             "外部策略 JSON 导入 / 按市场绑定 / 删除")
            self.refresh_btn = QtWidgets.QPushButton("刷新列表")
            self.refresh_btn.clicked.connect(self.refresh)
            self.imp_btn = QtWidgets.QPushButton("导入 JSON…")
            self.imp_btn.clicked.connect(self.import_json)
            self.mkt = QtWidgets.QComboBox()
            self.mkt.addItems([MARKET_LABELS[k] for k in MARKET_LABELS])
            self.bind_btn = QtWidgets.QPushButton("绑定到市场")
            self.bind_btn.clicked.connect(self.bind_market)
            self.unbind_btn = QtWidgets.QPushButton("解绑市场")
            self.unbind_btn.clicked.connect(self.unbind_market)
            self.act_btn = QtWidgets.QPushButton("启用外部策略")
            self.act_btn.clicked.connect(self.activate_sel)
            self.deact_btn = QtWidgets.QPushButton("恢复自动消融")
            self.deact_btn.clicked.connect(self.deactivate)
            self.del_btn = QtWidgets.QPushButton("删除选中")
            self.del_btn.clicked.connect(self.delete_sel)
            for w in (self.refresh_btn, self.imp_btn, self.mkt,
                      self.bind_btn, self.unbind_btn, self.act_btn,
                      self.deact_btn, self.del_btn):
                self.top.addWidget(w)
            self.top.addStretch(1)
            self.info = QtWidgets.QLabel("")
            self.info.setStyleSheet(f"color:{C_AXIS};")
            self.body.addWidget(self.info)
            self.lst = QtWidgets.QListWidget()
            self.body.addWidget(self.lst, 1)
            self.refresh()

        def refresh(self):
            self.lst.clear()
            try:
                sg = _sg()
                defs = sg.studio_list_strategies()
                binds = sg._load_studio_binds()
                for d in defs:
                    bound = [MARKET_LABELS.get(m, m) for m, s in binds.items()
                             if s == d.get("slug")]
                    self.lst.addItem(
                        f"{d.get('name')} · {d.get('slug')}"
                        + (f"  ← 已绑定: {'/'.join(bound)}" if bound else ""))
                act = sg.studio_active_strategy()
                self.info.setText(
                    "当前启用外部策略: " + (act.get("label") or act.get("name")
                                           or str(act)) if act
                    else "当前使用自动消融（内置策略）")
            except Exception as e:
                self.info.setText(f"读取失败: {e}")

        def import_json(self):
            paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
                self, "导入策略 JSON", HERE, "JSON (*.json)")
            if not paths:
                return
            try:
                n = _sg().studio_import_files(paths)
                self.refresh()
                QtWidgets.QMessageBox.information(self, "导入", f"已导入 {n} 个策略")
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "导入失败", str(e))

        def _slug(self):
            it = self.lst.currentItem()
            if not it:
                return None
            txt = it.text()
            if "·" not in txt:
                return None
            return txt.split("·")[1].strip().split("←")[0].strip()

        def bind_market(self):
            slug = self._slug()
            if not slug:
                return
            mk = list(MARKET_LABELS.keys())[self.mkt.currentIndex()]
            try:
                _sg().studio_bind_market(mk, slug)
                self.refresh()
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "绑定失败", str(e))

        def unbind_market(self):
            mk = list(MARKET_LABELS.keys())[self.mkt.currentIndex()]
            try:
                _sg().studio_bind_market(mk, "")
                self.refresh()
                self.main.status_msg(
                    f"已解绑{MARKET_LABELS.get(mk, mk)}市场策略")
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "解绑失败", str(e))

        def _save_active(self, slug):
            try:
                sg = _sg()
                sg.CFG.STUDIO_ACTIVE = slug or ""
                cp = _read_ini()
                if not cp.has_section("studio"):
                    cp.add_section("studio")
                cp.set("studio", "active", slug or "")
                _write_ini_atomic(cp)
                self.refresh()
                self.main.status_msg(
                    "已启用外部策略" if slug else "已恢复自动消融（内置策略）")
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "保存失败", str(e))

        def activate_sel(self):
            slug = self._slug()
            if not slug:
                QtWidgets.QMessageBox.information(
                    self, "提示", "先选择一个策略")
                return
            self._save_active(slug)

        def deactivate(self):
            self._save_active("")

        def delete_sel(self):
            slug = self._slug()
            if not slug:
                return
            try:
                _sg().studio_delete_strategy(slug)
                self.refresh()
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "删除失败", str(e))


    class HeatmapCanvas(QtWidgets.QWidget):
        """Squarified treemap 热力图（v7.7.7 重写）。

        修复旧版水平带布局重叠：行业外层矩形按总市值 squarify 铺满，
        行业标题条占独立高度、个股在剩余区域内二次 squarify，所有
        文字在各自矩形内裁剪绘制；支持单击行业下钻 / 返回、等面积
        （个股等权）模式、悬停高亮与底部发散色标图例。"""
        hoverCode = Signal(str)
        openCode = Signal(str)
        focusChanged = Signal(str)

        def __init__(self, parent=None, compact=False):
            super().__init__(parent)
            self.compact = bool(compact)
            self.data = None
            self.focus = None
            self.equal_area = False
            self.rects = []          # [(QRectF, meta)]
            self._hover = None
            self.setMouseTracking(True)
            if self.compact:
                self.setMinimumSize(280, 200)
            else:
                self.setMinimumSize(480, 320)

        def set_data(self, data):
            self.data = data
            names = {g.get("name") for g in (data or {}).get("sectors") or []}
            if self.focus and self.focus not in names:
                self.focus = None
            self._hover = None
            self.update()

        def set_focus(self, name):
            name = name or None
            if name == self.focus:
                return
            self.focus = name
            self._hover = None
            self.focusChanged.emit(name or "")
            self.update()

        def set_equal_area(self, val):
            self.equal_area = bool(val)
            self._hover = None
            self.update()

        @staticmethod
        def _font(size, bold=False, mono=False):
            fam = _MONO_FONT_FAMILY if mono else _UI_FONT_FAMILY
            f = QtGui.QFont(fam, int(size))
            if bold:
                f.setBold(True)
            return f

        def _msg(self, p, text):
            p.setPen(QtGui.QColor(C_AXIS))
            p.setFont(self._font(9))
            p.drawText(self.rect(),
                       QtCore.Qt.AlignmentFlag.AlignCenter
                       | QtCore.Qt.TextFlag.TextWordWrap, text)

        def _draw_legend(self, p, W, y0, period):
            cap = {"day": 10.0, "5d": 18.0, "20d": 35.0}.get(period, 10.0)
            f = self._font(7 if self.compact else 8)
            p.setFont(f)
            fm = p.fontMetrics()
            hint = ("红涨绿跌 · 面积=市值 · 单击行业下钻 · 双击个股"
                    if self.compact else
                    "红涨绿跌 · 面积=市值 · 单击行业下钻 · 双击个股分析")
            grad_w = min(190.0, max(80.0, W * 0.26))
            x1 = W - 38.0
            x0 = x1 - grad_w
            hy = y0 + (10.0 if self.compact else 12.0)
            p.setPen(QtGui.QColor(C_AXIS))
            hint_w = max(0, int(x0 - 12))
            if hint_w > 20:
                p.drawText(
                    QtCore.QRectF(6, y0, hint_w, 20),
                    QtCore.Qt.AlignmentFlag.AlignLeft
                    | QtCore.Qt.AlignmentFlag.AlignVCenter,
                    fm.elidedText(hint, QtCore.Qt.TextElideMode.ElideRight,
                                  hint_w))
            n = 40
            gh = 10.0 if self.compact else 14.0
            for i in range(n):
                chg = (i / (n - 1) * 2.0 - 1.0) * cap
                col, _tc = _heat_color(chg, period)
                p.fillRect(
                    QtCore.QRectF(x0 + i * (x1 - x0) / n, hy - gh / 2,
                                  (x1 - x0) / n + 0.7, gh), col)
            p.setPen(QtGui.QColor(C_DOWN))
            p.drawText(QtCore.QRectF(x0 - 34, y0, 32, 22),
                       QtCore.Qt.AlignmentFlag.AlignRight
                       | QtCore.Qt.AlignmentFlag.AlignVCenter,
                       f"-{int(cap)}%")
            p.setPen(QtGui.QColor(C_UP))
            p.drawText(QtCore.QRectF(x1 + 2, y0, 34, 22),
                       QtCore.Qt.AlignmentFlag.AlignLeft
                       | QtCore.Qt.AlignmentFlag.AlignVCenter,
                       f"+{int(cap)}%")

        def _draw_sector(self, p, sec, x, y, w, h, is_focus, period):
            if w < 1 or h < 1:
                return
            try:
                chg_cap = float(sec.get("chg_cap") or 0.0)
            except (TypeError, ValueError):
                chg_cap = 0.0
            fill0, _t0 = _heat_color(chg_cap, period)
            p.setPen(QtGui.QPen(QtGui.QColor(C_BG), 1.0))
            p.setBrush(fill0)
            p.drawRect(QtCore.QRectF(x, y, w, h))
            smeta = {"kind": "sector", "name": sec.get("name"), "sec": sec}
            self.rects.append((QtCore.QRectF(x, y, w, h), smeta))
            hdr_h = 0.0
            min_header = 24 if is_focus else 20
            if w >= 42 and h >= min_header:
                hdr_h = 15.0 if self.compact else 17.0
                light = _lum(C_BG) > 0.5
                fillh = _mix(fill0, "#ffffff" if light else "#000000", 0.22)
                hr = QtCore.QRectF(x, y, w, hdr_h)
                p.fillRect(hr, fillh)
                p.setPen(QtGui.QPen(QtGui.QColor(C_BG), 0.8))
                p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                p.drawRect(hr)
                p.save()
                p.setClipRect(hr)
                f = self._font(7 if self.compact else 8, bold=True)
                p.setFont(f)
                fm = p.fontMetrics()
                label = f"{sec.get('name')} · {chg_cap:+.1f}%"
                txt = fm.elidedText(
                    label, QtCore.Qt.TextElideMode.ElideRight,
                    max(0, int(w - 8)))
                p.setPen(QtGui.QColor(_contrast_text(fillh.name())))
                p.drawText(hr.adjusted(4, 0, -4, 0),
                           QtCore.Qt.AlignmentFlag.AlignLeft
                           | QtCore.Qt.AlignmentFlag.AlignVCenter, txt)
                p.restore()
            if hdr_h <= 0 and w < 30:
                return
            ix = x + 1.0
            iy = y + (hdr_h + 1.0 if hdr_h else 1.0)
            iw = w - 2.0
            ih = h - (hdr_h + 2.0 if hdr_h else 2.0)
            if iw < 2 or ih < 2:
                return
            stocks = sec.get("items") or []
            max_n = 25 if is_focus else (5 if self.compact else 10)
            sel = stocks[:max_n]
            if not sel:
                return
            if iw * ih < 40 and not is_focus:
                return
            nodes = []
            for s in sel:
                if self.equal_area:
                    wgt = 1.0
                else:
                    try:
                        wgt = float(s.get("mktcap") or 0.0)
                    except (TypeError, ValueError):
                        wgt = 0.0
                nodes.append((s, max(wgt, 1.0)))
            rects = _squarify(nodes, ix, iy, iw, ih)
            for s, sx, sy, sw, sh in rects:
                if sw < 1 or sh < 1:
                    continue
                try:
                    chg = float(s.get("chg") or 0.0)
                except (TypeError, ValueError):
                    chg = 0.0
                col, tcol = _heat_color(chg, period)
                r = QtCore.QRectF(sx, sy, sw, sh)
                p.fillRect(r, col)
                p.setPen(QtGui.QPen(QtGui.QColor(C_BG), 0.8))
                p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                p.drawRect(r)
                meta = {
                    "kind": "stock", "code": s.get("code"),
                    "name": s.get("name") or s.get("code"),
                    "chg": chg, "price": float(s.get("price") or 0.0),
                    "mktcap": float(s.get("mktcap") or 0.0),
                    "turnover": s.get("turnover"),
                    "industry": s.get("industry") or sec.get("name"),
                    "sector": sec.get("name"), "stock": s,
                }
                self.rects.append((r, meta))
                if sw >= 26 and sh >= 15:
                    fsize = 7 if (self.compact or sw < 68) else 8
                    nm = str(s.get("name") or s.get("code") or "")
                    chgtxt = f"{chg:+.1f}%"
                    p.save()
                    p.setClipRect(r.adjusted(1, 1, -1, -1))
                    if sh >= 32 and sw >= 44:
                        f1 = self._font(fsize, bold=True)
                        p.setFont(f1)
                        fm1 = p.fontMetrics()
                        nm_e = fm1.elidedText(
                            nm, QtCore.Qt.TextElideMode.ElideRight,
                            max(0, int(sw - 6)))
                        p.setPen(QtGui.QColor(tcol))
                        p.drawText(
                            QtCore.QRectF(sx, sy + sh / 2 - 15, sw, 15),
                            QtCore.Qt.AlignmentFlag.AlignCenter, nm_e)
                        f2 = self._font(max(7, fsize - 1), bold=True,
                                        mono=True)
                        p.setFont(f2)
                        fm2 = p.fontMetrics()
                        chg_e = fm2.elidedText(
                            chgtxt, QtCore.Qt.TextElideMode.ElideRight,
                            max(0, int(sw - 6)))
                        p.drawText(
                            QtCore.QRectF(sx, sy + sh / 2 + 1, sw, 15),
                            QtCore.Qt.AlignmentFlag.AlignCenter, chg_e)
                    elif sw >= 70 and sh >= 18:
                        f1 = self._font(fsize, bold=True)
                        p.setFont(f1)
                        fm1 = p.fontMetrics()
                        one = nm + " " + chgtxt
                        if fm1.horizontalAdvance(one) > sw - 4:
                            one = nm
                        p.setPen(QtGui.QColor(tcol))
                        p.drawText(
                            r,
                            QtCore.Qt.AlignmentFlag.AlignCenter,
                            fm1.elidedText(
                                one, QtCore.Qt.TextElideMode.ElideRight,
                                max(0, int(sw - 6))))
                    else:
                        f1 = self._font(fsize)
                        p.setFont(f1)
                        fm1 = p.fontMetrics()
                        p.setPen(QtGui.QColor(tcol))
                        p.drawText(
                            r, QtCore.Qt.AlignmentFlag.AlignCenter,
                            fm1.elidedText(
                                nm, QtCore.Qt.TextElideMode.ElideRight,
                                max(0, int(sw - 6))))
                    p.restore()

        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
            p.fillRect(self.rect(), QtGui.QColor(C_BG))
            W, H = self.width(), self.height()
            self.rects = []
            if not self.data:
                self._msg(p, "点击「刷新」加载热力图（当日需 Fuyao Key；"
                             "5/20日走本地日K）")
                p.end()
                return
            sectors = self.data.get("sectors") or []
            if not sectors:
                self._msg(p, "无数据")
                p.end()
                return
            period = self.data.get("period") or "day"
            leg_h = 18.0 if self.compact else 22.0
            chart_h = max(40.0, H - leg_h)
            pad = 1.5 if self.compact else 3.0
            focus = self.focus
            sec = None
            if focus:
                sec = next((g for g in sectors
                            if g.get("name") == focus), None)
                if sec is None:
                    self.focus = None
            if sec is not None:
                self._draw_sector(p, sec, pad, pad, W - 2 * pad,
                                  chart_h - 2 * pad, True, period)
            else:
                nodes = []
                for g in sectors:
                    if self.equal_area:
                        cap = 1.0
                    else:
                        try:
                            cap = float(g.get("mktcap") or 0.0)
                        except (TypeError, ValueError):
                            cap = 0.0
                        if cap <= 0:
                            cap = max(1.0, float(g.get("count") or 1)) * 1e9
                    nodes.append((g.get("name"), cap))
                rects = _squarify(nodes, pad, pad, W - 2 * pad,
                                  chart_h - 2 * pad)
                sec_map = {g.get("name"): g for g in sectors}
                for name, rx, ry, rw, rh in rects:
                    sg_ = sec_map.get(name)
                    if sg_ and rw > 0.5 and rh > 0.5:
                        self._draw_sector(p, sg_, rx, ry, rw, rh, False,
                                          period)
            # 悬停高亮描边（最后画，压在所有格子之上）
            if self._hover:
                hmeta = self._hover
                for r, meta in reversed(self.rects):
                    if meta is hmeta:
                        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                        p.setPen(QtGui.QPen(QtGui.QColor(C_TITLE), 2))
                        p.drawRect(r.adjusted(1, 1, -1, -1))
                        break
            self._draw_legend(p, W, chart_h, period)
            p.end()

        def _pick(self, pos):
            for r, meta in reversed(self.rects):
                if r.contains(pos):
                    return meta
            return None

        def _meta_text(self, meta):
            if not meta:
                return ""
            if meta.get("kind") == "stock":
                return _heat_stock_text(meta.get("stock") or meta)
            return _heat_sector_text(meta.get("sec") or {})

        def mouseMoveEvent(self, e):
            meta = self._pick(e.position())
            if meta is not self._hover:
                self._hover = meta
                self.setCursor(
                    QtCore.Qt.CursorShape.PointingHandCursor if meta
                    else QtCore.Qt.CursorShape.ArrowCursor)
                self.update()
            self.hoverCode.emit(self._meta_text(meta))

        def leaveEvent(self, _e):
            self._hover = None
            self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
            self.hoverCode.emit("")
            self.update()

        def mousePressEvent(self, e):
            if e.button() == QtCore.Qt.MouseButton.LeftButton:
                meta = self._pick(e.position())
                if meta and meta.get("kind") == "sector" \
                        and not self.focus:
                    self.set_focus(meta.get("name"))
            super().mousePressEvent(e)

        def mouseDoubleClickEvent(self, e):
            meta = self._pick(e.position())
            if meta and meta.get("kind") == "stock" and meta.get("code"):
                self.openCode.emit(str(meta.get("code")))
                return
            if meta and meta.get("kind") == "sector":
                self.set_focus(meta.get("name"))

    class HeatChartCanvas(QtWidgets.QWidget):
        """热力图多图表公共基类：悬停命中、双击个股、单击行业下钻。"""
        hoverText = Signal(str)
        openCode = Signal(str)
        sectorClicked = Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.data = None
            self._hover = None
            self._hits = []          # [(QRectF, meta)]
            self.setMouseTracking(True)
            self.setMinimumSize(520, 320)

        def set_data(self, data):
            self.data = data
            self._hover = None
            self._hits = []
            self.update()

        @staticmethod
        def _font(size, bold=False, mono=False):
            fam = _MONO_FONT_FAMILY if mono else _UI_FONT_FAMILY
            f = QtGui.QFont(fam, int(size))
            if bold:
                f.setBold(True)
            return f

        def _empty(self, p, text):
            p.setPen(QtGui.QColor(C_AXIS))
            p.setFont(self._font(9))
            p.drawText(self.rect(),
                       QtCore.Qt.AlignmentFlag.AlignCenter
                       | QtCore.Qt.TextFlag.TextWordWrap, text)

        def _pick(self, pos):
            for r, meta in reversed(self._hits):
                if r.contains(pos):
                    return meta
            return None

        def _meta_text(self, meta):
            if not meta:
                return ""
            kind = meta.get("kind")
            if kind == "stock":
                return _heat_stock_text(meta.get("stock") or {})
            if kind == "sector":
                return _heat_sector_text(meta.get("sec") or {})
            if kind == "bin":
                cnt = int(meta.get("count") or 0)
                tot = max(1, int(meta.get("total") or 1))
                return (f"区间 {meta.get('lo', 0):+.1f}% ~ "
                        f"{meta.get('hi', 0):+.1f}%：{cnt}只"
                        f"（{cnt / tot * 100:.1f}%）")
            return ""

        def mouseMoveEvent(self, e):
            meta = self._pick(e.position())
            if meta is not self._hover:
                self._hover = meta
                self.setCursor(
                    QtCore.Qt.CursorShape.PointingHandCursor if meta
                    else QtCore.Qt.CursorShape.ArrowCursor)
                self.update()
            self.hoverText.emit(self._meta_text(meta))

        def leaveEvent(self, _e):
            self._hover = None
            self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
            self.hoverText.emit("")
            self.update()

        def mousePressEvent(self, e):
            if e.button() == QtCore.Qt.MouseButton.LeftButton:
                meta = self._pick(e.position())
                if meta and meta.get("kind") == "sector" \
                        and meta.get("sec"):
                    self.sectorClicked.emit(str(meta["sec"].get("name")))
            super().mousePressEvent(e)

        def mouseDoubleClickEvent(self, e):
            meta = self._pick(e.position())
            if meta and meta.get("kind") == "stock" and meta.get("code"):
                self.openCode.emit(str(meta.get("code")))

    class HeatDistCanvas(HeatChartCanvas):
        """涨跌分布直方图：区间计数 + 发散色标。"""
        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), QtGui.QColor(C_BG))
            W, H = self.width(), self.height()
            self._hits = []
            d = self.data or {}
            items = d.get("items") or []
            if not items:
                self._empty(p, "加载热力图后查看涨跌分布")
                p.end()
                return
            period = d.get("period") or "day"
            cap = {"day": 10.0, "5d": 18.0, "20d": 35.0}.get(period, 10.0)
            nb = 10
            bw_val = 2.0 * cap / nb
            edges = [-cap + i * bw_val for i in range(nb + 1)]
            counts = [0] * nb
            for it in items:
                try:
                    chg = float(it.get("chg") or 0.0)
                except (TypeError, ValueError):
                    chg = 0.0
                idx = int((chg + cap) / bw_val)
                idx = max(0, min(nb - 1, idx))
                counts[idx] += 1
            L, R, T, B = 46.0, 16.0, 38.0, 34.0
            x0, y0 = L, T
            pw = max(40.0, W - L - R)
            ph = max(40.0, H - T - B)
            mx = max(counts) or 1
            p.setPen(QtGui.QColor(C_TITLE))
            p.setFont(self._font(10, bold=True))
            p.drawText(QtCore.QRectF(10, 6, W - 20, 22),
                       QtCore.Qt.AlignmentFlag.AlignLeft
                       | QtCore.Qt.AlignmentFlag.AlignVCenter,
                       f"涨跌分布（{len(items)}只，每柱 {bw_val:.1f}%）")
            sm = d.get("summary") or {}
            p.setFont(self._font(8))
            p.setPen(QtGui.QColor(C_AXIS))
            p.drawText(
                QtCore.QRectF(10, 6, W - 20, 22),
                QtCore.Qt.AlignmentFlag.AlignRight
                | QtCore.Qt.AlignmentFlag.AlignVCenter,
                f"涨{sm.get('up', 0)} 跌{sm.get('down', 0)} "
                f"平{sm.get('flat', 0)}  涨停≈{sm.get('limit_up_approx', 0)} "
                f"跌停≈{sm.get('limit_down_approx', 0)}")
            # 网格与 Y 轴
            for k in range(5):
                val = mx * k / 4.0
                yy = y0 + ph - ph * k / 4.0
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1))
                p.drawLine(QtCore.QPointF(x0, yy),
                           QtCore.QPointF(x0 + pw, yy))
                p.setPen(QtGui.QColor(C_AXIS))
                p.setFont(self._font(7))
                p.drawText(QtCore.QRectF(2, yy - 8, L - 8, 16),
                           QtCore.Qt.AlignmentFlag.AlignRight
                           | QtCore.Qt.AlignmentFlag.AlignVCenter,
                           f"{int(round(val))}")
            gap = 3.0
            bw = (pw - gap * (nb - 1)) / nb
            # 0 轴
            zx = x0 + (nb / 2.0) * (bw + gap) - gap / 2.0
            p.setPen(QtGui.QPen(QtGui.QColor(C_AXIS), 1,
                                QtCore.Qt.PenStyle.DashLine))
            p.drawLine(QtCore.QPointF(zx, y0),
                       QtCore.QPointF(zx, y0 + ph))
            for i, cnt in enumerate(counts):
                center = (edges[i] + edges[i + 1]) / 2.0
                col, tcol = _heat_color(center, period)
                bh = ph * cnt / mx if mx else 0.0
                bx = x0 + i * (bw + gap)
                slot = QtCore.QRectF(bx, y0, bw, ph)
                p.fillRect(slot, QtGui.QColor(C_PANEL))
                if bh > 0:
                    p.fillRect(QtCore.QRectF(bx, y0 + ph - bh, bw, bh), col)
                p.setPen(QtGui.QPen(QtGui.QColor(C_BORDER), 0.7))
                p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                p.drawRect(slot)
                self._hits.append((slot, {
                    "kind": "bin", "lo": edges[i], "hi": edges[i + 1],
                    "count": cnt, "total": len(items)}))
                if cnt > 0:
                    if bh >= 16:
                        p.setPen(QtGui.QColor(tcol))
                        p.setFont(self._font(8, bold=True, mono=True))
                        p.drawText(
                            QtCore.QRectF(bx, y0 + ph - bh, bw, 16),
                            QtCore.Qt.AlignmentFlag.AlignCenter, str(cnt))
                    elif bw >= 24 and y0 + ph - bh > y0 + 14:
                        p.setPen(QtGui.QColor(C_TITLE))
                        p.setFont(self._font(8, bold=True, mono=True))
                        p.drawText(
                            QtCore.QRectF(bx, y0 + ph - bh - 15, bw, 14),
                            QtCore.Qt.AlignmentFlag.AlignCenter, str(cnt))
                p.setPen(QtGui.QColor(C_AXIS))
                p.setFont(self._font(7))
                lab = (f"{edges[i]:+.0f}~{edges[i + 1]:+.0f}"
                       if bw >= 34 else f"{center:+.0f}")
                p.drawText(
                    QtCore.QRectF(bx - 6, y0 + ph + 4, bw + 12, 16),
                    QtCore.Qt.AlignmentFlag.AlignCenter, lab)
            p.setPen(QtGui.QColor(C_AXIS))
            p.setFont(self._font(8))
            p.drawText(QtCore.QRectF(x0, H - 16, pw, 14),
                       QtCore.Qt.AlignmentFlag.AlignCenter,
                       "涨跌幅区间（%）")
            p.end()

    class HeatMoversCanvas(HeatChartCanvas):
        """领涨 / 领跌 Top10 横向条形图（双栏）。"""
        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), QtGui.QColor(C_BG))
            W, H = self.width(), self.height()
            self._hits = []
            d = self.data or {}
            items = list(d.get("items") or [])
            if not items:
                self._empty(p, "加载热力图后查看领涨/领跌")
                p.end()
                return
            period = d.get("period") or "day"
            items.sort(key=lambda x: -float(x.get("chg") or 0.0))
            top = items[:10]
            bot = sorted(items, key=lambda x: float(x.get("chg") or 0.0))[:10]
            T = 32.0
            gap = 14.0
            colw = (W - 16.0 - gap) / 2.0
            panels = [(8.0, "领涨 Top10", top, C_UP),
                      (8.0 + colw + gap, "领跌 Top10", bot, C_DOWN)]
            for px, title, rows, tcol in panels:
                p.setPen(QtGui.QColor(tcol))
                p.setFont(self._font(10, bold=True))
                p.drawText(QtCore.QRectF(px, 6, colw, 22),
                           QtCore.Qt.AlignmentFlag.AlignLeft
                           | QtCore.Qt.AlignmentFlag.AlignVCenter, title)
                if not rows:
                    continue
                row_h = min(26.0, (H - T - 10.0) / max(1, len(rows)))
                label_w = min(104.0, max(60.0, colw * 0.32))
                bar_x = px + label_w + 4.0
                bar_w = max(20.0, colw - label_w - 58.0)
                maxv = max(1e-6, max(abs(float(r.get("chg") or 0.0))
                                     for r in rows))
                for i, st in enumerate(rows):
                    chg = float(st.get("chg") or 0.0)
                    ry = T + i * row_h
                    rr = QtCore.QRectF(px, ry, colw, row_h)
                    if i % 2 == 0:
                        p.fillRect(rr, QtGui.QColor(C_PANEL))
                    p.save()
                    p.setClipRect(rr)
                    f = self._font(8)
                    p.setFont(f)
                    fm = p.fontMetrics()
                    nm = str(st.get("name") or st.get("code") or "")
                    p.setPen(QtGui.QColor(C_TITLE))
                    p.drawText(
                        QtCore.QRectF(px + 3, ry, label_w - 4, row_h),
                        QtCore.Qt.AlignmentFlag.AlignLeft
                        | QtCore.Qt.AlignmentFlag.AlignVCenter,
                        fm.elidedText(nm, QtCore.Qt.TextElideMode.ElideRight,
                                      max(10, int(label_w - 6))))
                    col, _tc = _heat_color(chg, period)
                    bw = bar_w * abs(chg) / maxv
                    bh = max(4.0, row_h - 8.0)
                    br = QtCore.QRectF(bar_x, ry + (row_h - bh) / 2,
                                       max(1.0, bw), bh)
                    p.fillRect(br, col)
                    p.setPen(QtGui.QColor(C_AXIS))
                    p.setFont(self._font(8, bold=True, mono=True))
                    p.drawText(
                        QtCore.QRectF(bar_x + max(1.0, bw) + 4,
                                      ry, 54, row_h),
                        QtCore.Qt.AlignmentFlag.AlignLeft
                        | QtCore.Qt.AlignmentFlag.AlignVCenter,
                        f"{chg:+.1f}%")
                    p.restore()
                    self._hits.append((rr, {
                        "kind": "stock", "code": st.get("code"),
                        "name": st.get("name"), "stock": st}))
            p.end()

    class SectorRankCanvas(HeatChartCanvas):
        """行业涨跌排行（市值加权 %）：中轴发散横向条形图。"""
        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), QtGui.QColor(C_BG))
            W, H = self.width(), self.height()
            self._hits = []
            d = self.data or {}
            sectors = list(d.get("sectors") or [])
            if not sectors:
                self._empty(p, "加载热力图后查看行业排行")
                p.end()
                return
            sectors.sort(key=lambda g: -float(g.get("chg_cap") or 0.0))
            if len(sectors) > 20:
                rows = sectors[:10] + sectors[-10:]
            else:
                rows = sectors
            p.setPen(QtGui.QColor(C_TITLE))
            p.setFont(self._font(10, bold=True))
            p.drawText(QtCore.QRectF(10, 6, W - 20, 22),
                       QtCore.Qt.AlignmentFlag.AlignLeft
                       | QtCore.Qt.AlignmentFlag.AlignVCenter,
                       "行业涨跌排行（市值加权 %）")
            p.setPen(QtGui.QColor(C_AXIS))
            p.setFont(self._font(8))
            p.drawText(QtCore.QRectF(10, 6, W - 20, 22),
                       QtCore.Qt.AlignmentFlag.AlignRight
                       | QtCore.Qt.AlignmentFlag.AlignVCenter,
                       "单击行业在树图中下钻")
            T = 34.0
            row_h = min(28.0, (H - T - 8.0) / max(1, len(rows)))
            label_w = min(128.0, max(72.0, W * 0.24))
            x0 = label_w + 8.0
            x1 = W - 52.0
            zero = (x0 + x1) / 2.0
            half = max(10.0, (x1 - x0) / 2.0)
            maxv = max(0.5, max(abs(float(g.get("chg_cap") or 0.0))
                                for g in rows))
            p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1,
                                QtCore.Qt.PenStyle.DashLine))
            p.drawLine(QtCore.QPointF(zero, T - 2),
                       QtCore.QPointF(zero, T + row_h * len(rows)))
            for i, sec in enumerate(rows):
                chg = float(sec.get("chg_cap") or 0.0)
                ry = T + i * row_h
                rr = QtCore.QRectF(4, ry, W - 8, row_h)
                if i % 2 == 0:
                    p.fillRect(rr, QtGui.QColor(C_PANEL))
                p.save()
                p.setClipRect(rr)
                f = self._font(8)
                p.setFont(f)
                fm = p.fontMetrics()
                p.setPen(QtGui.QColor(C_TITLE))
                p.drawText(
                    QtCore.QRectF(6, ry, label_w, row_h),
                    QtCore.Qt.AlignmentFlag.AlignLeft
                    | QtCore.Qt.AlignmentFlag.AlignVCenter,
                    fm.elidedText(str(sec.get("name") or ""),
                                  QtCore.Qt.TextElideMode.ElideRight,
                                  max(10, int(label_w - 4))))
                col, _tc = _heat_color(chg, d.get("period") or "day")
                bw = half * abs(chg) / maxv
                bh = max(5.0, row_h - 9.0)
                by = ry + (row_h - bh) / 2
                if chg >= 0:
                    br = QtCore.QRectF(zero, by, max(1.0, bw), bh)
                    p.fillRect(br, col)
                    tx = zero + max(1.0, bw) + 4
                    align = QtCore.Qt.AlignmentFlag.AlignLeft
                else:
                    br = QtCore.QRectF(zero - max(1.0, bw), by,
                                       max(1.0, bw), bh)
                    p.fillRect(br, col)
                    tx = zero - max(1.0, bw) - 4
                    align = QtCore.Qt.AlignmentFlag.AlignRight
                p.setPen(QtGui.QColor(C_AXIS))
                p.setFont(self._font(8, bold=True, mono=True))
                if chg >= 0:
                    vr = QtCore.QRectF(tx, ry, W - tx - 4, row_h)
                else:
                    vr = QtCore.QRectF(4, ry, max(0.0, tx - 4), row_h)
                p.drawText(vr, align
                           | QtCore.Qt.AlignmentFlag.AlignVCenter,
                           f"{chg:+.2f}%")
                p.restore()
                self._hits.append((rr, {"kind": "sector",
                                        "name": sec.get("name"),
                                        "sec": sec}))
            p.end()

    class SectorBubbleCanvas(HeatChartCanvas):
        """行业气泡图：X=市值加权涨跌% · Y=上涨占比% · 气泡=总市值。"""
        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), QtGui.QColor(C_BG))
            W, H = self.width(), self.height()
            self._hits = []
            d = self.data or {}
            sectors = list(d.get("sectors") or [])
            if not sectors:
                self._empty(p, "加载热力图后查看行业气泡图")
                p.end()
                return
            period = d.get("period") or "day"
            xs = [float(g.get("chg_cap") or 0.0) for g in sectors]
            ys = [float(g.get("breadth") or 0.0) for g in sectors]
            xmin, xmax = min(xs), max(xs)
            span = max(0.5, xmax - xmin)
            xmin -= span * 0.08
            xmax += span * 0.08
            if xmin > 0:
                xmin = min(0.0, xmin)
            if xmax < 0:
                xmax = max(0.0, xmax)
            ymin, ymax = 0.0, 100.0
            L, R, T, B = 50.0, 18.0, 40.0, 32.0
            x0, y0 = L, T
            pw = max(40.0, W - L - R)
            ph = max(40.0, H - T - B)

            def sx(v):
                return x0 + (v - xmin) / (xmax - xmin) * pw

            def sy(v):
                return y0 + ph - (v - ymin) / (ymax - ymin) * ph

            p.setPen(QtGui.QColor(C_TITLE))
            p.setFont(self._font(10, bold=True))
            p.drawText(QtCore.QRectF(10, 6, W - 20, 22),
                       QtCore.Qt.AlignmentFlag.AlignLeft
                       | QtCore.Qt.AlignmentFlag.AlignVCenter,
                       "行业气泡图：X=市值加权涨跌% · Y=上涨占比% · "
                       "气泡=总市值")
            # 网格
            p.setFont(self._font(7))
            for k in range(5):
                yv = ymin + (ymax - ymin) * k / 4.0
                yy = sy(yv)
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1))
                p.drawLine(QtCore.QPointF(x0, yy),
                           QtCore.QPointF(x0 + pw, yy))
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(QtCore.QRectF(2, yy - 8, L - 8, 16),
                           QtCore.Qt.AlignmentFlag.AlignRight
                           | QtCore.Qt.AlignmentFlag.AlignVCenter,
                           f"{yv:.0f}%")
            for k in range(5):
                xv = xmin + (xmax - xmin) * k / 4.0
                xx = sx(xv)
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1))
                p.drawLine(QtCore.QPointF(xx, y0),
                           QtCore.QPointF(xx, y0 + ph))
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(QtCore.QRectF(xx - 26, y0 + ph + 4, 52, 16),
                           QtCore.Qt.AlignmentFlag.AlignCenter,
                           f"{xv:+.1f}%")
            if xmin <= 0 <= xmax:
                xx = sx(0.0)
                p.setPen(QtGui.QPen(QtGui.QColor(C_AXIS), 1,
                                    QtCore.Qt.PenStyle.DashLine))
                p.drawLine(QtCore.QPointF(xx, y0),
                           QtCore.QPointF(xx, y0 + ph))
            yy = sy(50.0)
            p.setPen(QtGui.QPen(QtGui.QColor(C_GUIDE), 1,
                                QtCore.Qt.PenStyle.DotLine))
            p.drawLine(QtCore.QPointF(x0, yy),
                       QtCore.QPointF(x0 + pw, yy))
            maxcap = max(1.0, max(float(g.get("mktcap") or 0.0)
                                  for g in sectors))
            order = sorted(sectors, key=lambda g: float(g.get("mktcap")
                                                          or 0.0))
            for g in order:
                xv = float(g.get("chg_cap") or 0.0)
                yv = float(g.get("breadth") or 0.0)
                cap = float(g.get("mktcap") or 0.0)
                rad = 4.0 + 14.0 * math.sqrt(max(0.0, cap) / maxcap)
                cx, cy = sx(xv), sy(yv)
                col, _tc = _heat_color(xv, period)
                col2 = QtGui.QColor(col)
                col2.setAlpha(205)
                p.setBrush(col2)
                p.setPen(QtGui.QPen(QtGui.QColor(C_TITLE), 0.8))
                p.drawEllipse(QtCore.QPointF(cx, cy), rad, rad)
                hit = QtCore.QRectF(cx - rad, cy - rad, rad * 2, rad * 2)
                self._hits.append((hit, {
                    "kind": "sector", "name": g.get("name"), "sec": g}))
            # 市值前 6 行业标注名称（简单避让）
            placed = []
            top6 = sorted(sectors, key=lambda g: -float(g.get("mktcap")
                                                         or 0.0))[:6]
            p.setFont(self._font(8, bold=True))
            fm = p.fontMetrics()
            for g in top6:
                xv = float(g.get("chg_cap") or 0.0)
                yv = float(g.get("breadth") or 0.0)
                cap = float(g.get("mktcap") or 0.0)
                rad = 4.0 + 14.0 * math.sqrt(max(0.0, cap) / maxcap)
                cx, cy = sx(xv), sy(yv)
                nm = str(g.get("name") or "")
                tw = fm.horizontalAdvance(nm) + 6
                box = QtCore.QRectF(cx - tw / 2, cy - rad - 16, tw, 14)
                if box.top() < y0 + 1 or box.left() < x0 + 1 \
                        or box.right() > x0 + pw - 1:
                    box.moveTop(cy + rad + 2)
                if any(box.intersects(q) for q in placed):
                    continue
                placed.append(box)
                p.setPen(QtGui.QColor(C_TITLE))
                p.drawText(box, QtCore.Qt.AlignmentFlag.AlignCenter, nm)
            p.setPen(QtGui.QColor(C_AXIS))
            p.setFont(self._font(8))
            p.drawText(QtCore.QRectF(x0, H - 15, pw, 14),
                       QtCore.Qt.AlignmentFlag.AlignCenter,
                       "市值加权涨跌幅（%）")
            p.end()

    class SectorMatrixCanvas(HeatChartCanvas):
        """板块热力矩阵：行业 × 指标（涨跌 / 等权 / 宽度 / 市值 / 涨跌家数）。"""
        def __init__(self, parent=None):
            super().__init__(parent)
            self._scroll = 0
            self._visible = 0

        def set_data(self, data):
            self._scroll = 0
            super().set_data(data)

        def wheelEvent(self, e):
            try:
                dy = e.angleDelta().y()
            except Exception:
                dy = 0
            step = -1 if dy > 0 else 1
            self._scroll = max(
                0, min(max(0, self._rows_n() - self._visible),
                       self._scroll + step))
            self.update()

        def _rows_n(self):
            return len((self.data or {}).get("sectors") or [])

        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
            p.fillRect(self.rect(), QtGui.QColor(C_BG))
            W, H = self.width(), self.height()
            self._hits = []
            d = self.data or {}
            sectors = list(d.get("sectors") or [])
            if not sectors:
                self._empty(p, "加载热力图后查看板块热力矩阵")
                p.end()
                return
            period = d.get("period") or "day"
            p.setPen(QtGui.QColor(C_TITLE))
            p.setFont(self._font(10, bold=True))
            p.drawText(QtCore.QRectF(10, 5, W - 20, 20),
                       QtCore.Qt.AlignmentFlag.AlignLeft
                       | QtCore.Qt.AlignmentFlag.AlignVCenter,
                       "板块热力矩阵（按总市值排序，滚轮滚动，单击行业下钻）")
            cols = [("行业", 0.28), ("涨跌%", 0.15), ("等权%", 0.15),
                    ("宽度%", 0.14), ("市值", 0.15), ("涨/跌", 0.13)]
            tx = 6.0
            tw = W - 12.0
            cw = [tw * r for _n, r in cols]
            hdr_y = 28.0
            hdr_h = 22.0
            row_h = 22.0
            vis = max(1, int((H - hdr_y - hdr_h - 22.0) / row_h))
            self._visible = vis
            max_scroll = max(0, len(sectors) - vis)
            self._scroll = max(0, min(max_scroll, self._scroll))
            # 表头
            p.fillRect(QtCore.QRectF(tx, hdr_y, tw, hdr_h),
                       QtGui.QColor(C_PANEL))
            p.setFont(self._font(8, bold=True))
            xx = tx
            for (label, _r), w in zip(cols, cw):
                p.setPen(QtGui.QColor(C_TITLE))
                al = (QtCore.Qt.AlignmentFlag.AlignLeft
                      if label == "行业" else
                      QtCore.Qt.AlignmentFlag.AlignCenter)
                p.drawText(QtCore.QRectF(xx + 4, hdr_y, w - 8, hdr_h),
                           al | QtCore.Qt.AlignmentFlag.AlignVCenter, label)
                xx += w
            shown = sectors[self._scroll:self._scroll + vis]
            for i, sec in enumerate(shown):
                ry = hdr_y + hdr_h + i * row_h
                rr = QtCore.QRectF(tx, ry, tw, row_h)
                if i % 2 == 0:
                    p.fillRect(rr, QtGui.QColor(C_PANEL))
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 0.6))
                p.drawLine(QtCore.QPointF(tx, ry + row_h),
                           QtCore.QPointF(tx + tw, ry + row_h))
                try:
                    chg_cap = float(sec.get("chg_cap") or 0.0)
                    chg_eq = float(sec.get("chg_eq") or 0.0)
                    breadth = float(sec.get("breadth") or 0.0)
                except (TypeError, ValueError):
                    chg_cap = chg_eq = breadth = 0.0
                c_cap, t_cap = _heat_color(chg_cap, period)
                c_eq, t_eq = _heat_color(chg_eq, period)
                c_br, t_br = _breadth_color(breadth)
                xx = tx
                p.save()
                p.setClipRect(rr)
                # 行业
                p.setPen(QtGui.QColor(C_TITLE))
                p.setFont(self._font(8))
                fm = p.fontMetrics()
                p.drawText(
                    QtCore.QRectF(xx + 5, ry, cw[0] - 8, row_h),
                    QtCore.Qt.AlignmentFlag.AlignLeft
                    | QtCore.Qt.AlignmentFlag.AlignVCenter,
                    fm.elidedText(str(sec.get("name") or ""),
                                  QtCore.Qt.TextElideMode.ElideRight,
                                  max(10, int(cw[0] - 10))))
                xx += cw[0]
                for val, col, tcol, w in (
                        (f"{chg_cap:+.2f}%", c_cap, t_cap, cw[1]),
                        (f"{chg_eq:+.2f}%", c_eq, t_eq, cw[2]),
                        (f"{breadth:.1f}%", c_br, t_br, cw[3])):
                    cell = QtCore.QRectF(xx, ry + 1, w - 1, row_h - 2)
                    p.fillRect(cell, col)
                    p.setPen(QtGui.QColor(tcol))
                    p.setFont(self._font(8, bold=True, mono=True))
                    p.drawText(cell, QtCore.Qt.AlignmentFlag.AlignCenter, val)
                    xx += w
                p.setPen(QtGui.QColor(C_TITLE))
                p.setFont(self._font(8, mono=True))
                p.drawText(
                    QtCore.QRectF(xx, ry, cw[4] - 6, row_h),
                    QtCore.Qt.AlignmentFlag.AlignRight
                    | QtCore.Qt.AlignmentFlag.AlignVCenter,
                    _fmt_big(sec.get("mktcap")))
                xx += cw[4]
                p.setPen(QtGui.QColor(C_AXIS))
                p.setFont(self._font(8, mono=True))
                p.drawText(
                    QtCore.QRectF(xx, ry, cw[5] - 2, row_h),
                    QtCore.Qt.AlignmentFlag.AlignCenter,
                    f"{sec.get('up', 0)}/{sec.get('down', 0)}")
                p.restore()
                self._hits.append((rr, {"kind": "sector",
                                        "name": sec.get("name"),
                                        "sec": sec}))
            # 滚动指示 + 底部状态
            p.setPen(QtGui.QColor(C_AXIS))
            p.setFont(self._font(7))
            end_i = min(len(sectors), self._scroll + vis)
            foot = (f"显示 {self._scroll + 1}-{end_i} / 共 {len(sectors)} "
                    "个行业")
            p.drawText(QtCore.QRectF(tx, H - 18, tw, 14),
                       QtCore.Qt.AlignmentFlag.AlignLeft
                       | QtCore.Qt.AlignmentFlag.AlignVCenter, foot)
            if max_scroll > 0:
                track_h = H - hdr_y - hdr_h - 24.0
                bar_h = max(18.0, track_h * vis / len(sectors))
                bar_y = (hdr_y + hdr_h
                         + (track_h - bar_h) * self._scroll / max_scroll)
                p.fillRect(QtCore.QRectF(W - 5, bar_y, 3, bar_h),
                           QtGui.QColor(C_GUIDE))
            p.end()

    class HeatmapPage(ToolPage):
        def __init__(self, main):
            super().__init__(
                main, "热力图",
                "全市场行业×个股热力图：树图 / 分布 / 领涨跌 / 排行 / "
                "气泡 / 矩阵（面积=市值，红涨绿跌）")
            self.data = None
            self._busy = False
            self.period = QtWidgets.QComboBox()
            self.period.addItems(["当日", "5日", "20日"])
            self.scope = QtWidgets.QComboBox()
            self.scope.addItems(["全市场", "自选股"])
            self.btn = QtWidgets.QPushButton("刷新")
            self.btn.clicked.connect(self.refresh)
            self.chk_eq = QtWidgets.QCheckBox("等面积（个股等权）")
            self.chk_eq.setToolTip(
                "树图内所有行业/个股使用相同面积（TradingView 等面积热力图口径）")
            self.chk_eq.toggled.connect(
                lambda v: self.treemap.set_equal_area(v))
            self.back_btn = QtWidgets.QPushButton("← 全部行业")
            self.back_btn.clicked.connect(
                lambda: self.treemap.set_focus(None))
            self.back_btn.setVisible(False)
            for w in (QtWidgets.QLabel("周期"), self.period,
                      QtWidgets.QLabel("范围"), self.scope,
                      self.btn, self.chk_eq, self.back_btn):
                self.top.addWidget(w)
            self.summary = QtWidgets.QLabel("")
            self.summary.setStyleSheet(f"color:{C_AXIS};")
            self.top.addWidget(self.summary, 1)
            # KPI 摘要卡片
            cards_row = QtWidgets.QHBoxLayout()
            cards_row.setSpacing(6)
            self._cards = {}
            for key, title in (("ud", "上涨 / 下跌"), ("avg", "平均涨跌"),
                               ("med", "中位涨跌"), ("amt", "成交额"),
                               ("n", "样本")):
                box = QtWidgets.QFrame()
                box.setStyleSheet(
                    f"QFrame{{background:{C_PANEL};"
                    f"border:1px solid {C_GRID};border-radius:3px;}}")
                vl = QtWidgets.QVBoxLayout(box)
                vl.setContentsMargins(8, 3, 8, 3)
                vl.setSpacing(0)
                tl = QtWidgets.QLabel(title)
                tl.setStyleSheet(f"color:{C_AXIS};font-size:11px;border:0;")
                vv = QtWidgets.QLabel("-")
                vv.setStyleSheet(
                    f"color:{C_TITLE};font-size:15px;font-weight:bold;"
                    "border:0;")
                vl.addWidget(tl)
                vl.addWidget(vv)
                cards_row.addWidget(box, 1)
                self._cards[key] = vv
            self.body.addLayout(cards_row)
            # 多图表视图
            self.tabs = QtWidgets.QTabWidget()
            self.treemap = HeatmapCanvas()
            self.dist = HeatDistCanvas()
            self.movers = HeatMoversCanvas()
            self.rank = SectorRankCanvas()
            self.bubble = SectorBubbleCanvas()
            self.matrix = SectorMatrixCanvas()
            self._canvases = [self.treemap, self.dist, self.movers,
                              self.rank, self.bubble, self.matrix]
            self.tabs.addTab(self.treemap, "行业树图")
            self.tabs.addTab(self.dist, "涨跌分布")
            self.tabs.addTab(self.movers, "领涨领跌")
            self.tabs.addTab(self.rank, "行业排行")
            self.tabs.addTab(self.bubble, "行业气泡")
            self.tabs.addTab(self.matrix, "热力矩阵")
            self.body.addWidget(self.tabs, 1)
            self.foot = QtWidgets.QLabel(
                "悬停查看明细 · 树图单击行业下钻 · 双击个股主界面分析 · "
                "切换上方标签查看不同图表")
            self.foot.setStyleSheet(
                f"color:{C_TITLE};background:{C_PANEL};padding:3px 6px;")
            self.body.addWidget(self.foot)
            # 信号连接
            self.treemap.openCode.connect(main.open_code)
            self.treemap.hoverCode.connect(self._on_hover)
            self.treemap.focusChanged.connect(
                lambda n: self.back_btn.setVisible(bool(n)))
            for cv in self._canvases[1:]:
                cv.openCode.connect(main.open_code)
                cv.hoverText.connect(self._on_hover)
                cv.sectorClicked.connect(self._focus_sector)
            self.period.currentIndexChanged.connect(
                lambda _i: self.refresh())
            self.scope.currentIndexChanged.connect(
                lambda _i: self.refresh())

        def _on_hover(self, text):
            if text:
                self.foot.setText(text)
                self.main.status_msg(text)
            else:
                self.foot.setText(
                    "悬停查看明细 · 树图单击行业下钻 · 双击个股主界面分析 · "
                    "切换上方标签查看不同图表")

        def _focus_sector(self, name):
            if not name:
                return
            self.tabs.setCurrentIndex(0)
            self.treemap.set_focus(name)

        def refresh(self, auto=False):
            if self._busy:
                return
            period = ("day", "5d", "20d")[self.period.currentIndex()]
            scope = "watch" if self.scope.currentIndex() == 1 else "all"
            codes = _load_ini_codes() if scope == "watch" else None
            if scope == "watch" and not codes:
                self.summary.setText("自选池（A股）为空：先在左侧添加自选股")
                return
            self._busy = True
            self.btn.setEnabled(False)
            self.summary.setText("加载中…")

            def work(prog):
                sg = _sg()
                return sg.fetch_fuyao_heatmap(period, codes=codes)

            w = Worker(work)
            w.progress.connect(self.main.status_msg)
            w.result.connect(self._done)
            w.error.connect(self._fail)
            w.finished.connect(self._finish)
            self.main._keep_worker(w)
            w.start()

        def _finish(self):
            self._busy = False
            self.btn.setEnabled(True)

        def _fail(self, err):
            self.summary.setText("失败: " + str(err)[:120])
            self.foot.setText("加载失败：" + str(err)[:160])

        def _done(self, data):
            self.data = data
            for cv in self._canvases:
                cv.set_data(data)
            s = data.get("summary") or {}
            try:
                avg = float(s.get("avg") or 0.0)
                med = float(s.get("median") or 0.0)
            except (TypeError, ValueError):
                avg = med = 0.0
            up_n = int(s.get("up") or 0)
            dn_n = int(s.get("down") or 0)
            self._cards["ud"].setText(f"{up_n} / {dn_n}")
            self._cards["ud"].setStyleSheet(
                f"color:{C_UP};font-size:15px;font-weight:bold;border:0;")
            for k, val in (("avg", avg), ("med", med)):
                self._cards[k].setText(f"{val:+.2f}%")
                self._cards[k].setStyleSheet(
                    f"color:{C_UP if val >= 0 else C_DOWN};font-size:15px;"
                    "font-weight:bold;border:0;")
            amt = s.get("turnover")
            self._cards["amt"].setText(_fmt_big(amt) if amt else "—")
            self._cards["n"].setText(f"{int(s.get('n') or 0)} 只")
            tag = "自选" if data.get("scope") == "watch" else "全市场"
            self.summary.setText(
                f"{tag} · {data.get('date','')} · {data.get('source','')} · "
                f"更新 {time.strftime('%H:%M:%S')}")
            self.foot.setText(
                f"涨{up_n} / 跌{dn_n} · 平均{avg:+.2f}% · 中位{med:+.2f}%"
                + (f" · 成交额{_fmt_big(amt)}" if amt else "")
                + " · 悬停查看明细，双击个股分析")


    class StrengthPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "行业强度",
                             "本地全市场日K等权：20日超额 × 5日强度变化")
            self.btn = QtWidgets.QPushButton("刷新")
            self.btn.clicked.connect(self.refresh)
            self.top.addWidget(self.btn)
            self.info = QtWidgets.QLabel("")
            self.info.setStyleSheet(f"color:{C_AXIS};")
            self.top.addWidget(self.info, 1)
            self.tbl = QtWidgets.QTableWidget(0, 11)
            self.tbl.setHorizontalHeaderLabels(
                ["排名", "行业", "强度", "今日%", "5日%", "20日%",
                 "20日超额pp", "5日变化pp", "宽度%", "数量", "市值亿"])
            self.body.addWidget(self.tbl, 1)

        def refresh(self):
            self.btn.setEnabled(False)

            def work(prog):
                return _sg().fetch_industry_strength()

            w = Worker(work)
            w.result.connect(self._done)
            w.error.connect(lambda e: self.info.setText("获取失败: " + e))
            w.finished.connect(lambda: self.btn.setEnabled(True))
            self.main._keep_worker(w)
            w.start()

        def _done(self, data):
            mkt = data.get("market") or {}
            self.info.setText(
                f"{data.get('date','')} · {data.get('source','')} · "
                f"20日{float(mkt.get('ret20') or 0):+.2f}% "
                f"5日{float(mkt.get('ret5') or 0):+.2f}% "
                f"宽度{float(mkt.get('breadth') or 0):.1f}%")
            inds = data.get("industries") or []
            self.tbl.setRowCount(min(len(inds), 200))
            for i, r in enumerate(inds[:200]):
                vals = [
                    str(r.get("rank", "")), str(r.get("name", "")),
                    f"{float(r.get('strength') or 0):.1f}",
                    f"{float(r.get('chg') or 0):+.2f}",
                    f"{float(r.get('ret5') or 0):+.2f}",
                    f"{float(r.get('ret20') or 0):+.2f}",
                    f"{float(r.get('excess20') or 0):+.2f}",
                    f"{float(r.get('accel') or 0):+.2f}",
                    f"{float(r.get('breadth') or 0):.1f}",
                    str(r.get("count", "")),
                    f"{float(r.get('mktcap') or 0)/1e8:.0f}",
                ]
                for j, v in enumerate(vals):
                    self.tbl.setItem(i, j, QtWidgets.QTableWidgetItem(v))


    class MultiChartCanvas(QtWidgets.QWidget):
        openCode = Signal(str)
        hoverText = Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.data = []
            self.boxes = []
            self.zoom = 60
            self.sel = 0
            self._hover = None
            self.setMinimumSize(500, 300)
            self.setMouseTracking(True)

        def set_data(self, data):
            self.data = data or []
            self._hover = None
            self.update()

        @staticmethod
        def _sma(vals, n):
            out = [None] * len(vals)
            s = 0.0
            for i, v in enumerate(vals):
                s += v
                if i >= n:
                    s -= vals[i - n]
                if i >= n - 1:
                    out[i] = s / n
            return out

        def _geom_for(self, i, W, H):
            n = len(self.data)
            cols = 1 if n == 1 else 2
            rows = 1 if n <= 2 else 2
            gap = 4
            tw = (W - gap * (cols + 1)) / cols
            th = (H - gap * (rows + 1)) / rows
            r, c = divmod(i, cols)
            x, y = gap + c * (tw + gap), gap + r * (th + gap)
            L, R, T, B = 8.0, 8.0, 22.0, 16.0
            inner_h = max(40.0, th - T - B)
            vol_h = inner_h * 0.22
            price_h = inner_h - vol_h - 4.0
            py0 = y + T
            py1 = py0 + price_h
            vol_y0 = py1 + 4.0
            vol_y1 = y + th - B
            return x, y, tw, th, L, R, T, B, price_h, vol_y0, vol_y1

        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            p.fillRect(self.rect(), QtGui.QColor(C_BG))
            W, H = self.width(), self.height()
            n = len(self.data)
            self.boxes = []
            if n == 0:
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter,
                           "点击「刷新」加载自选A股多股同屏")
                p.end()
                return
            for i, item in enumerate(self.data):
                (x, y, tw, th, L, R, T, B, price_h,
                 vol_y0, vol_y1) = self._geom_for(i, W, H)
                rect = QtCore.QRectF(x, y, tw, th)
                self.boxes.append((rect, item.get("code", "")))
                p.fillRect(rect, QtGui.QColor(C_PANEL))
                p.setPen(QtGui.QPen(QtGui.QColor(C_BORDER), 1))
                p.drawRect(rect)
                rows_d = item.get("rows") or []
                name = item.get("name") or item.get("code", "")
                p.setPen(QtGui.QColor(C_TITLE))
                p.setFont(QtGui.QFont("Microsoft YaHei", 8,
                                      QtGui.QFont.Weight.Bold))
                p.drawText(QtCore.QPointF(x + 8, y + 14),
                           f"{item.get('code','')} {name}"[:26])
                if not rows_d:
                    p.setPen(QtGui.QColor(C_AXIS))
                    p.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter,
                               item.get("err") or "无日K数据")
                    continue
                zoom = max(20, min(160, int(self.zoom)))
                start = max(0, len(rows_d) - zoom)
                bars = rows_d[start:]
                px0, px1 = x + L, x + tw - R
                py0, py1 = y + T, y + T + price_h
                lows, highs = [], []
                for b in bars:
                    try:
                        lows.append(float(b["low"]))
                        highs.append(float(b["high"]))
                    except Exception:
                        continue
                closes = [float(b.get("close") or 0) for b in bars]
                ma5 = self._sma(closes, 5)
                ma20 = self._sma(closes, 20)
                if not lows or not highs:
                    continue
                lo, hi = min(lows), max(highs)
                pad = max((hi - lo) * 0.05, 0.01)
                lo, hi = lo - pad, hi + pad
                span = max(1e-9, hi - lo)
                nb = max(1, len(bars))
                bw = (px1 - px0) / nb
                ymap = lambda v: py0 + (hi - float(v)) / span * price_h
                for k in range(3):
                    v = lo + (hi - lo) * k / 2
                    yy = ymap(v)
                    p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1,
                                        QtCore.Qt.PenStyle.DashLine))
                    p.drawLine(int(px0), int(yy), int(px1), int(yy))
                    p.setPen(QtGui.QColor(C_AXIS))
                    p.setFont(QtGui.QFont("Consolas", 7))
                    p.drawText(QtCore.QRectF(px0 - 2, yy - 7, 44, 14),
                               QtCore.Qt.AlignmentFlag.AlignRight
                               | QtCore.Qt.AlignmentFlag.AlignVCenter,
                               f"{v:.2f}")
                p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
                vmax = max([1.0] + [float(b.get("vol") or 0)
                                    for b in bars])
                for j, b in enumerate(bars):
                    try:
                        o = float(b["open"]); c = float(b["close"])
                        h = float(b["high"]); l = float(b["low"])
                    except Exception:
                        continue
                    col = C_UP if c >= o else C_DOWN
                    xc = px0 + (j + 0.5) * bw
                    p.setPen(QtGui.QPen(QtGui.QColor(col), 1))
                    p.drawLine(int(xc), int(ymap(h)), int(xc), int(ymap(l)))
                    y1, y2 = sorted((ymap(o), ymap(c)))
                    if y2 - y1 < 1:
                        y2 = y1 + 1
                    p.fillRect(QtCore.QRectF(xc - max(1.0, bw * 0.3), y1,
                                             max(1.0, bw * 0.6), y2 - y1),
                               QtGui.QColor(col))
                    v = float(b.get("vol") or 0)
                    if v > 0:
                        vh = max(1.0, v / vmax * max(6, vol_y1 - vol_y0))
                        p.fillRect(QtCore.QRectF(xc - max(1.0, bw * 0.3),
                                                 vol_y1 - vh,
                                                 max(1.0, bw * 0.6), vh),
                                   QtGui.QColor(col))
                p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
                for arr, colr in ((ma5, C_MA.get(5, C_ORANGE)),
                                  (ma20, C_MA.get(20, C_BLUE))):
                    path = QtGui.QPainterPath()
                    started = False
                    for j, v in enumerate(arr):
                        if v is None:
                            continue
                        pt = QtCore.QPointF(px0 + (j + 0.5) * bw, ymap(v))
                        if not started:
                            path.moveTo(pt); started = True
                        else:
                            path.lineTo(pt)
                    if not path.isEmpty():
                        p.setPen(QtGui.QPen(QtGui.QColor(colr), 1))
                        p.drawPath(path)
                try:
                    last = closes[-1]
                    prev = closes[-2] if len(closes) > 1 else last
                    chg = (last / prev - 1) * 100 if prev else 0
                    p.setPen(QtGui.QColor(C_UP if chg >= 0 else C_DOWN))
                    p.setFont(QtGui.QFont("Consolas", 8,
                                          QtGui.QFont.Weight.Bold))
                    p.drawText(QtCore.QRectF(x + tw - 160, y + 2, 152, 16),
                               QtCore.Qt.AlignmentFlag.AlignRight
                               | QtCore.Qt.AlignmentFlag.AlignVCenter,
                               f"{last:.2f} ({chg:+.2f}%)")
                except Exception:
                    pass
                p.setPen(QtGui.QColor(C_AXIS))
                p.setFont(QtGui.QFont("Consolas", 7))
                p.drawText(QtCore.QPointF(px0 + 2, y + th - 4),
                           f"{len(rows_d)}根 · {bars[0].get('date','')[5:]}"
                           f"~{bars[-1].get('date','')[5:]}")
                # 十字光标/读数
                if self._hover and i == self._hover[0]:
                    hx, hy = self._hover[1], self._hover[2]
                    if px0 <= hx <= px1 and py0 <= hy <= py1:
                        idx = int((hx - px0) / max(1e-9, bw))
                        idx = max(0, min(len(bars) - 1, idx))
                        xc = px0 + (idx + 0.5) * bw
                        p.setPen(QtGui.QPen(QtGui.QColor(C_CROSS), 1,
                                            QtCore.Qt.PenStyle.DashLine))
                        p.drawLine(int(xc), int(py0), int(xc), int(vol_y1))
                        p.drawLine(int(px0), int(hy), int(px1), int(hy))
                        b = bars[idx]
                        try:
                            txt = (f"{b.get('date')} 开{float(b['open']):.2f} "
                                   f"高{float(b['high']):.2f} "
                                   f"低{float(b['low']):.2f} "
                                   f"收{float(b['close']):.2f}")
                            p.setPen(QtGui.QColor(C_TITLE))
                            p.setFont(QtGui.QFont("Consolas", 8))
                            p.drawText(QtCore.QPointF(px0 + 4, py0 + 12),
                                       txt)
                        except Exception:
                            pass
            p.end()

        def _hit(self, pos):
            for i, (r, code) in enumerate(self.boxes):
                if r.contains(pos):
                    return i, code
            return None, None

        def mouseMoveEvent(self, e):
            pos = e.position()
            i, _code = self._hit(pos)
            if i is None:
                self._hover = None
                self.hoverText.emit(
                    "滚轮缩放小图 · 悬停看 OHLC 十字光标 · 单击选中 · "
                    "双击/主图打开")
                self.update()
                return
            item = self.data[i]
            W, H = self.width(), self.height()
            (x, y, tw, th, L, R, T, B, price_h,
             vol_y0, vol_y1) = self._geom_for(i, W, H)
            self._hover = (i, pos.x(), pos.y())
            rows_d = item.get("rows") or []
            self.sel = i
            if rows_d:
                zoom = max(20, min(160, int(self.zoom)))
                start = max(0, len(rows_d) - zoom)
                bars = rows_d[start:]
                px0, px1 = x + L, x + tw - R
                bw = (px1 - px0) / max(1, len(bars))
                if px0 <= pos.x() <= px1:
                    idx = int((pos.x() - px0) / max(1e-9, bw))
                    idx = max(0, min(len(bars) - 1, idx))
                    b = bars[idx]
                    try:
                        c = float(b["close"])
                        o = float(b["open"])
                        h = float(b["high"]); l = float(b["low"])
                        v = float(b.get("vol") or 0)
                        prev = (float(bars[idx - 1]["close"]) if idx > 0
                                else c)
                        chg = (c / prev - 1) * 100 if prev else 0
                        self.hoverText.emit(
                            f"{item.get('code','')} {item.get('name','')}  "
                            f"{b.get('date')}  开{o:.2f} 高{h:.2f} 低{l:.2f} "
                            f"收{c:.2f} ({chg:+.2f}%)  量{v:.0f}  "
                            f"共{len(rows_d)}根")
                    except Exception:
                        pass
            self.update()

        def leaveEvent(self, _e):
            self._hover = None
            self.hoverText.emit(
                "滚轮缩放小图 · 悬停看 OHLC 十字光标 · 单击选中 · "
                "双击/主图打开")
            self.update()

        def wheelEvent(self, e):
            i, _ = self._hit(e.position())
            if i is None:
                return
            self.sel = i
            d = e.angleDelta().y()
            self.zoom = max(25, min(160, self.zoom + (-10 if d > 0 else 10)))
            self.update()
            e.accept()

        def mousePressEvent(self, e):
            i, _ = self._hit(e.position())
            if i is not None:
                self.sel = i
                self.update()

        def mouseDoubleClickEvent(self, e):
            i, code = self._hit(e.position())
            if i is not None and code:
                self.openCode.emit(code)


    class MultiChartPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "多股同屏",
                             "1/2/4 屏自选A股日K对比（缩放/十字光标/双击打开主图）")
            self.count_cb = QtWidgets.QComboBox()
            self.count_cb.addItems(["1大图", "2屏", "4屏"])
            self.count_cb.setCurrentIndex(2)
            self.count_cb.currentTextChanged.connect(
                lambda _t: self._count_changed())
            self.btn = QtWidgets.QPushButton("刷新")
            self.btn.clicked.connect(self.refresh)
            self.prev_btn = QtWidgets.QPushButton("◀ 上页")
            self.next_btn = QtWidgets.QPushButton("下一页 ▶")
            self.prev_btn.clicked.connect(lambda: self.page(-1))
            self.next_btn.clicked.connect(lambda: self.page(1))
            self.open_btn = QtWidgets.QPushButton("主图打开")
            self.open_btn.clicked.connect(self._open_selected)
            for w in (QtWidgets.QLabel("数量"), self.count_cb,
                      self.prev_btn, self.next_btn, self.open_btn, self.btn):
                self.top.addWidget(w)
            self.top.addStretch(1)
            self.offset = 0
            self.stat = QtWidgets.QLabel(
                "自选A股多股同屏 · 首次打开自动加载本地日K")
            self.stat.setStyleSheet(f"color:{C_AXIS};")
            self.top.addWidget(self.stat)
            self.canvas = MultiChartCanvas()
            self.canvas.openCode.connect(main.open_code)
            self.canvas.hoverText.connect(self.stat.setText)
            self.body.addWidget(self.canvas, 1)

        def _count_changed(self):
            self.offset = 0
            self.refresh()

        def _open_selected(self):
            i = self.canvas.sel
            if 0 <= i < len(self.canvas.data):
                code = self.canvas.data[i].get("code")
                if code:
                    self.main.open_code(code)

        def page(self, d):
            n = (1, 2, 4)[self.count_cb.currentIndex()]
            codes = _load_ini_codes()
            max_off = max(0, len(codes) - n)
            new = max(0, min(max_off, self.offset + d * n))
            if new != self.offset:
                self.offset = new
                self.refresh()

        def refresh(self):
            n = (1, 2, 4)[self.count_cb.currentIndex()]
            codes = _load_ini_codes()
            if not codes:
                self.canvas.set_data([])
                self.stat.setText("自选池（A股）为空：先在左侧添加自选股")
                return
            if self.offset > max(0, len(codes) - n):
                self.offset = 0
            use = codes[self.offset:self.offset + n]
            self.btn.setEnabled(False)
            self.stat.setText(
                f"自选A股 {len(codes)} 只 · 显示 {self.offset + 1}-"
                f"{self.offset + len(use)} · {len(use)} 图 · 日K · 加载中...")

            def work(prog):
                sg = _sg()
                out = []
                for c in use:
                    item = {"code": c, "name": "", "rows": []}
                    try:
                        full = sg.normalize_code(c)
                        item["code"] = full
                        info = sg.get_stock_info(full) or {}
                        item["name"] = info.get("name") or c
                        rows = sg.get_daily(full, min_bars=60) or []
                        item["rows"] = rows[-220:] if rows else []
                    except Exception as e:
                        item["err"] = str(e)[:60]
                    out.append(item)
                return out

            w = Worker(work)
            w.result.connect(self._done)
            w.error.connect(lambda e: self.main.status_msg("多股同屏失败: " + e))
            w.finished.connect(lambda: self.btn.setEnabled(True))
            self.main._keep_worker(w)
            w.start()

        def _done(self, data):
            self.canvas.set_data(data)
            self.stat.setText(
                f"自选A股 {len(data)} 图 · 日K · 更新 "
                f"{time.strftime('%H:%M:%S')} · 滚轮缩放 · 悬停 OHLC · "
                "双击/主图打开")


    class DrawingGuidePage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "画线指导", "《金融市场技术分析》内嵌文字版")
            self.btn = QtWidgets.QPushButton("打开原版 PDF")
            self.btn.clicked.connect(self.open_pdf)
            self.top.addWidget(self.btn)
            self.top.addStretch(1)
            tb = QtWidgets.QTextBrowser()
            try:
                tb.setPlainText(_sg().DRAWING_GUIDE_TEXT)
            except Exception:
                tb.setPlainText("未找到画线指导文本")
            self.body.addWidget(tb, 1)

        def open_pdf(self):
            try:
                sg = _sg()
                p = sg._find_drawing_guide_pdf()
                if not p:
                    QtWidgets.QMessageBox.information(
                        self, "画线指导", "未找到原版 PDF（放在桌面或程序目录）")
                    return
                QtGui.QDesktopServices.openUrl(
                    QtCore.QUrl.fromLocalFile(p))
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "打开失败", str(e))


    class FuyaoPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "Fuyao 盘面",
                             "涨停情绪 / 热股雷达 / 龙虎榜 / 异动监控（需配置 Key）")
            sub = QtWidgets.QTabWidget()
            self.body.addWidget(sub, 1)
            self.sub = sub
            self._loaded = set()
            self._limit_state = {"data": None, "busy": False,
                                 "loaded": False, "ts": 0.0}
            self._hot_state = {"data": None, "busy": False,
                               "loaded": False, "ts": 0.0}
            self._dragon_state = {"data": None, "busy": False,
                                  "loaded": False, "ts": 0.0}
            self._anom_state = {"data": None, "busy": False,
                                "loaded": False, "ts": 0.0}
            self._build_limit_tab()
            self._build_hot_tab()
            self._build_dragon_tab()
            self._build_anomaly_tab()
            self._build_heat_tab()
            sub.currentChanged.connect(self._tab_changed)

        # ---------- 通用表格/状态控件 ----------
        def _mk_label(self, text="", wrap=True):
            lbl = QtWidgets.QLabel(text)
            lbl.setWordWrap(wrap)
            lbl.setStyleSheet(f"color:{C_AXIS};")
            return lbl

        def _mk_table(self, headers, widths=None, parent=None):
            tbl = QtWidgets.QTableWidget(0, len(headers), parent)
            tbl.setHorizontalHeaderLabels(headers)
            tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            tbl.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            tbl.setSelectionMode(
                QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
            tbl.verticalHeader().setVisible(False)
            tbl.horizontalHeader().setStretchLastSection(True)
            tbl.setWordWrap(False)
            for i, w in enumerate(widths or []):
                tbl.setColumnWidth(i, int(w))
            tbl.cellDoubleClicked.connect(
                lambda r, _c, t=tbl: self._open_table_row(t, r))
            return tbl

        def _open_table_row(self, tbl, row):
            try:
                it = tbl.item(row, 0)
                code = (it.data(QtCore.Qt.ItemDataRole.UserRole)
                        if it is not None else "") or ""
                if code:
                    self.main.open_code(code)
            except Exception:
                pass

        def _fill_table(self, tbl, rows, headers=None):
            """rows: [(values, code, tag)]；tag: up/down/dim。"""
            if headers is not None:
                if tbl.columnCount() != len(headers):
                    tbl.setColumnCount(len(headers))
                tbl.setHorizontalHeaderLabels(headers)
            tbl.setRowCount(len(rows))
            for i, ent in enumerate(rows):
                vals, code, tag = ent
                if tag == "up":
                    col = C_UP
                elif tag == "down":
                    col = C_DOWN
                elif tag == "dim":
                    col = C_AXIS
                else:
                    col = C_TITLE
                for j in range(tbl.columnCount()):
                    v = vals[j] if j < len(vals) else ""
                    item = QtWidgets.QTableWidgetItem(str(v))
                    item.setForeground(QtGui.QColor(col))
                    if code:
                        item.setData(QtCore.Qt.ItemDataRole.UserRole, code)
                    tbl.setItem(i, j, item)

        def _not_ready(self):
            return ("未配置 Fuyao API Key：设置→数据源填写并保存"
                    "（或环境变量 FUYAO_API_KEY）")

        def _tab_page(self):
            w = QtWidgets.QWidget()
            lay = QtWidgets.QVBoxLayout(w)
            lay.setContentsMargins(4, 4, 4, 4)
            lay.setSpacing(3)
            return w, lay

        # ---------- 涨停情绪 ----------
        def _build_limit_tab(self):
            w, lay = self._tab_page()
            top = QtWidgets.QHBoxLayout()
            top.addWidget(QtWidgets.QLabel("视图"))
            self.limit_view = QtWidgets.QComboBox()
            self.limit_view.addItems(["涨停池", "炸板池", "跌停池", "连板天梯"])
            top.addWidget(self.limit_view)
            b = QtWidgets.QPushButton("刷新")
            b.clicked.connect(lambda: self._load_limit(force=True))
            top.addWidget(b)
            top.addStretch(1)
            lay.addLayout(top)
            self.limit_stat = self._mk_label("首次打开自动加载 · 数据源 Fuyao")
            lay.addWidget(self.limit_stat)
            self.limit_sum = self._mk_label("")
            lay.addWidget(self.limit_sum)
            self.limit_tbl = self._mk_table(
                ["代码", "名称", "连板", "涨停时间", "封单额",
                 "开板", "涨停原因"],
                [62, 84, 52, 66, 74, 42, 200])
            lay.addWidget(self.limit_tbl, 1)
            self.limit_view.currentIndexChanged.connect(
                lambda _i: self._render_limit())
            self.sub.addTab(w, "涨停情绪")

        def _load_limit(self, force=False):
            st = self._limit_state
            if st["busy"]:
                return
            if (not force and st["loaded"]
                    and time.time() - st["ts"] < 60):
                return
            sg = _sg()
            if not sg._fuyao_ready():
                self.limit_stat.setText(self._not_ready())
                return
            st["busy"] = True
            self.limit_stat.setText("加载中…")

            def work(prog):
                return sg.fetch_fuyao_limit_overview()

            wrk = Worker(work)

            def done(data):
                st["busy"] = False
                st.update(data=data, loaded=True, ts=time.time())
                try:
                    self._render_limit()
                except Exception as e:
                    self.limit_stat.setText("渲染失败: " + str(e)[:120])

            def fail(err):
                st["busy"] = False
                self.limit_stat.setText("加载失败: " + str(err)[:160])

            wrk.result.connect(done)
            wrk.error.connect(fail)
            self.main._keep_worker(wrk)
            wrk.start()

        def _render_limit(self):
            st = self._limit_state
            d = st.get("data") or {}
            if not st.get("loaded") and not d:
                return
            sg = _sg()
            v = self.limit_view.currentText()
            cols_map = {
                "涨停池": [("代码", 62, "w"), ("名称", 84, "w"),
                            ("连板", 52, "e"), ("涨停时间", 66, "center"),
                            ("封单额", 74, "e"), ("开板", 42, "center"),
                            ("涨停原因", 200, "w")],
                "炸板池": [("代码", 62, "w"), ("名称", 84, "w"),
                            ("涨幅%", 58, "e"), ("开板次数", 60, "center"),
                            ("首封", 66, "center"), ("末封", 60, "center"),
                            ("换手% / 成交额", 200, "w")],
                "跌停池": [("代码", 62, "w"), ("名称", 84, "w"),
                            ("跌幅%", 58, "e"), ("最后跌停", 66, "center"),
                            ("换手%", 72, "e"), ("首次跌停", 60, "center"),
                            ("", 200, "w")],
                "连板天梯": [("日期", 70, "center"), ("2板", 90, "w"),
                              ("3板", 90, "w"), ("4板", 90, "w"),
                              ("5板", 90, "w"), ("6板", 90, "w"),
                              ("7板+", 90, "w")],
            }
            cols = cols_map.get(v, cols_map["涨停池"])
            headers = [c[0] for c in cols]
            for i, c in enumerate(cols):
                self.limit_tbl.setColumnWidth(i, int(c[1]))
            stats = d.get("stats") or {}
            seal = stats.get("seal_rate")
            try:
                seal_txt = (f"{float(seal) * 100:.1f}%"
                            if seal is not None else "-")
            except (TypeError, ValueError):
                seal_txt = "-"
            exact = stats.get("exact_boards") or []
            try:
                max_board = max((int(x.get("board_num") or 0)
                                 for x in exact), default=0)
            except Exception:
                max_board = 0
            pg = {str(x.get("board_level")): x
                  for x in (stats.get("page_boards") or [])}

            def _pb(level):
                x = pg.get(level) or {}
                cnt = x.get("stock_count")
                pr = x.get("promotion_rate")
                if cnt is None:
                    return "-"
                try:
                    return (f"{int(cnt)}只(晋{float(pr) * 100:.0f}%)"
                            if pr is not None else f"{int(cnt)}只")
                except (TypeError, ValueError):
                    return f"{cnt}只"

            self.limit_sum.setText(
                f"交易日 {stats.get('trade_date') or d.get('trade_date') or '-'}"
                f" · 涨停 {stats.get('limit_up_stock_count', '-')} 只"
                f" · 开板 {stats.get('open_stock_count', '-')} 只"
                f" · 封板率 {seal_txt}"
                f" · 触及涨停 {stats.get('touched_limit_up_stock_count', '-')}"
                f" · 最高 {max_board or '-'} 连板\n"
                f"晋级：2板 {_pb('two')} · 3板 {_pb('three')} · "
                f"4板 {_pb('four')} · 5板+ {_pb('five_plus')}")
            rows = []
            if v == "涨停池":
                for it in ((d.get("up") or {}).get("item") or []):
                    th = str(it.get("thscode") or "")
                    code = sg._fuyao_code_from_thscode(th) or th
                    rows.append(((
                        it.get("ticker") or code,
                        it.get("name") or "",
                        it.get("continue_day_text")
                        or str(it.get("continue_day_cnt") or "-"),
                        it.get("limit_up_time") or "-",
                        sg._fuyao_fmt_money(it.get("seal_money")),
                        "-" if it.get("open_times") is None
                        else str(it.get("open_times")),
                        it.get("limit_up_reason") or "-"), code, "up"))
            elif v == "炸板池":
                for it in ((d.get("break") or {}).get("item") or []):
                    th = str(it.get("thscode") or "")
                    code = sg._fuyao_code_from_thscode(th) or th
                    chg = it.get("price_change_ratio_pct")
                    c_txt = f"{float(chg):+.2f}%" if chg is not None else "-"
                    tr = it.get("turnover_ratio_pct")
                    rows.append(((
                        it.get("ticker") or code,
                        it.get("name") or "",
                        c_txt,
                        str(it.get("open_times") or "-"),
                        it.get("first_seal_time") or "-",
                        it.get("last_seal_time") or "-",
                        (f"{float(tr):.2f}% · " if tr is not None else "")
                        + sg._fuyao_fmt_money(it.get("turnover"))),
                        code, "up"))
            elif v == "跌停池":
                for it in ((d.get("down") or {}).get("item") or []):
                    th = str(it.get("thscode") or "")
                    code = sg._fuyao_code_from_thscode(th) or th
                    chg = it.get("price_change_ratio_pct")
                    c_txt = f"{float(chg):+.2f}%" if chg is not None else "-"
                    tr = it.get("turnover_ratio_pct")
                    rows.append(((
                        it.get("ticker") or code,
                        it.get("name") or "",
                        c_txt,
                        it.get("last_limit_time") or "-",
                        f"{float(tr):.2f}%" if tr is not None else "-",
                        it.get("first_limit_time") or "-", ""),
                        code, "down"))
            else:
                ladder = (d.get("ladder") or {}).get("item") or []
                for day in ladder:
                    boards = day.get("boards") or {}

                    def _b(key):
                        arr = boards.get(key) or []
                        if not arr:
                            return "-"
                        names = [str(x.get("name") or x.get("ticker") or "")
                                 for x in arr[:5]]
                        more = f" +{len(arr) - 5}" if len(arr) > 5 else ""
                        return f"{len(arr)}只: " + ",".join(names) + more

                    rows.append(((day.get("date") or "-",
                                  _b("two_board"), _b("three_board"),
                                  _b("four_board"), _b("five_board"),
                                  _b("six_board"), _b("seven_over")),
                                 "", ""))
            real_n = len(rows)
            if not rows:
                rows.append((("暂无数据",) + ("",) * (len(headers) - 1),
                             "", "dim"))
            self._fill_table(self.limit_tbl, rows, headers)
            errs = [f"{k}={d.get(k + '_err')}" for k in
                    ("up", "break", "down", "ladder") if d.get(k + "_err")]
            self.limit_stat.setText(
                f"视图 {v} · {real_n} 条 · 更新 {time.strftime('%H:%M:%S')}"
                + ((" · 部分失败 " + "; ".join(errs)) if errs else ""))

        # ---------- 热股雷达 ----------
        def _build_hot_tab(self):
            w, lay = self._tab_page()
            top = QtWidgets.QHBoxLayout()
            top.addWidget(QtWidgets.QLabel("周期"))
            self.hot_period = QtWidgets.QComboBox()
            self.hot_period.addItems(["24小时榜", "小时榜"])
            top.addWidget(self.hot_period)
            b = QtWidgets.QPushButton("刷新")
            b.clicked.connect(lambda: self._load_hot(force=True))
            top.addWidget(b)
            top.addStretch(1)
            lay.addLayout(top)
            self.hot_stat = self._mk_label("首次打开自动加载 · 数据源 Fuyao")
            lay.addWidget(self.hot_stat)
            sp = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
            headers = ["排", "代码", "名称", "热度", "变动"]
            widths = [28, 56, 74, 56, 44]
            box1 = QtWidgets.QGroupBox("热股榜")
            l1 = QtWidgets.QVBoxLayout(box1)
            l1.setContentsMargins(3, 8, 3, 3)
            self.hot_tbl_hot = self._mk_table(headers, widths)
            l1.addWidget(self.hot_tbl_hot)
            sp.addWidget(box1)
            box2 = QtWidgets.QGroupBox("飙升榜")
            l2 = QtWidgets.QVBoxLayout(box2)
            l2.setContentsMargins(3, 8, 3, 3)
            self.hot_tbl_sky = self._mk_table(headers, widths)
            l2.addWidget(self.hot_tbl_sky)
            sp.addWidget(box2)
            lay.addWidget(sp, 1)
            self.hot_period.currentIndexChanged.connect(
                lambda _i: self._load_hot(force=True))
            self.sub.addTab(w, "热股雷达")

        def _load_hot(self, force=False):
            st = self._hot_state
            if st["busy"]:
                return
            if (not force and st["loaded"]
                    and time.time() - st["ts"] < 60):
                return
            sg = _sg()
            if not sg._fuyao_ready():
                self.hot_stat.setText(self._not_ready())
                return
            per = "hour" if self.hot_period.currentIndex() == 1 else "day"
            st["busy"] = True
            self.hot_stat.setText("加载中…")

            def work(prog):
                return sg.fetch_fuyao_hot_radar(per, 30)

            wrk = Worker(work)

            def done(data):
                st["busy"] = False
                st.update(data=data, loaded=True, ts=time.time())
                try:
                    self._render_hot()
                except Exception as e:
                    self.hot_stat.setText("渲染失败: " + str(e)[:120])

            def fail(err):
                st["busy"] = False
                self.hot_stat.setText("加载失败: " + str(err)[:160])

            wrk.result.connect(done)
            wrk.error.connect(fail)
            self.main._keep_worker(wrk)
            wrk.start()

        def _render_hot(self):
            st = self._hot_state
            d = st.get("data") or {}
            if not st.get("loaded") and not d:
                return
            sg = _sg()

            def fill(tbl, items):
                rows = []
                for it in items or []:
                    th = str(it.get("thscode") or "").upper()
                    code = sg._fuyao_code_from_thscode(th) or th
                    rc = it.get("rank_change")
                    try:
                        rcn = int(rc) if rc is not None else None
                    except (TypeError, ValueError):
                        rcn = None
                    if rcn is None:
                        chg = "-"
                    elif rcn > 0:
                        chg = f"↑{rcn}"
                    elif rcn < 0:
                        chg = f"↓{-rcn}"
                    else:
                        chg = "—"
                    tag = ("up" if rcn > 0 else
                           ("down" if rcn < 0 else ""))
                    rows.append(((
                        it.get("rank") if it.get("rank") is not None else "-",
                        it.get("ticker") or code[2:],
                        it.get("name") or "",
                        it.get("heat") or "-", chg), code, tag))
                self._fill_table(tbl, rows)

            fill(self.hot_tbl_hot, (d.get("hot") or {}).get("item"))
            fill(self.hot_tbl_sky, (d.get("skyrocket") or {}).get("item"))
            errs = [f"{k}={d.get(k + '_err')}" for k in
                    ("hot", "skyrocket") if d.get(k + "_err")]
            per = "24小时榜" if d.get("period") == "day" else "小时榜"
            nh = len((d.get("hot") or {}).get("item") or [])
            ns = len((d.get("skyrocket") or {}).get("item") or [])
            self.hot_stat.setText(
                f"{per} · 热股 {nh} / 飙升 {ns} · 更新 {time.strftime('%H:%M:%S')}"
                + ((" · 部分失败 " + "; ".join(errs)) if errs else ""))

        # ---------- 龙虎榜 ----------
        def _build_dragon_tab(self):
            w, lay = self._tab_page()
            top = QtWidgets.QHBoxLayout()
            top.addWidget(QtWidgets.QLabel("榜单"))
            self.dt_board = QtWidgets.QComboBox()
            self.dt_board.addItems(["全部", "机构榜", "游资榜"])
            top.addWidget(self.dt_board)
            b = QtWidgets.QPushButton("刷新")
            b.clicked.connect(lambda: self._load_dragon(force=True))
            top.addWidget(b)
            top.addStretch(1)
            lay.addLayout(top)
            self.dragon_stat = self._mk_label("首次打开自动加载 · 数据源 Fuyao")
            lay.addWidget(self.dragon_stat)
            self.dragon_stack = QtWidgets.QStackedWidget()
            self.dragon_tbl_stock = self._mk_table(
                ["代码", "名称", "涨跌%", "净买入", "净占比",
                 "机构净买", "游资净买", "区间", "上榜原因 / 概念"],
                [50, 66, 54, 68, 54, 68, 68, 38, 220])
            self.dragon_tbl_hm = self._mk_table(
                ["游资", "净买入", "关联股票"],
                [82, 78, 320])
            self.dragon_stack.addWidget(self.dragon_tbl_stock)
            self.dragon_stack.addWidget(self.dragon_tbl_hm)
            lay.addWidget(self.dragon_stack, 1)
            self.dt_board.currentIndexChanged.connect(
                lambda _i: self._load_dragon(force=True))
            self.sub.addTab(w, "龙虎榜")

        def _load_dragon(self, force=False):
            st = self._dragon_state
            if st["busy"]:
                return
            if (not force and st["loaded"]
                    and time.time() - st["ts"] < 60):
                return
            sg = _sg()
            if not sg._fuyao_ready():
                self.dragon_stat.setText(self._not_ready())
                return
            bt = ("all", "org", "hot_money")[self.dt_board.currentIndex()]
            st["busy"] = True
            self.dragon_stat.setText("加载中…")

            def work(prog):
                return sg.fetch_fuyao_dragon_tiger(bt)

            wrk = Worker(work)

            def done(data):
                st["busy"] = False
                st.update(data=data, loaded=True, ts=time.time())
                try:
                    self._render_dragon()
                except Exception as e:
                    self.dragon_stat.setText("渲染失败: " + str(e)[:120])

            def fail(err):
                st["busy"] = False
                self.dragon_stat.setText("加载失败: " + str(err)[:160])

            wrk.result.connect(done)
            wrk.error.connect(fail)
            self.main._keep_worker(wrk)
            wrk.start()

        def _render_dragon(self):
            st = self._dragon_state
            d = st.get("data") or {}
            if not st.get("loaded") and not d:
                return
            sg = _sg()
            bt = d.get("board_type") or "all"

            def _pct(v, mult=True):
                if v is None:
                    return "-"
                try:
                    x = float(v) * (100 if mult else 1)
                    return f"{x:+.2f}%"
                except (TypeError, ValueError):
                    return "-"

            if bt == "hot_money":
                self.dragon_stack.setCurrentIndex(1)
                items = d.get("hot_money_items") or []
                rows = []
                for it in items:
                    rec = it.get("rows") or []
                    names = "、".join(
                        f"{r.get('name') or r.get('ticker') or ''}"
                        f"({r.get('ticker') or ''})" for r in rec[:12])
                    if len(rec) > 12:
                        names += f" …+{len(rec) - 12}"
                    rows.append(((
                        it.get("name") or "-",
                        sg._fuyao_fmt_money(it.get("buying")),
                        names or "-"), "", ""))
                if not rows:
                    rows.append((("暂无数据", "", ""), "", "dim"))
                self._fill_table(self.dragon_tbl_hm, rows)
                cnt = f"{len(items)} 游资 / {d.get('stock_count', '-')} 股"
            else:
                self.dragon_stack.setCurrentIndex(0)
                items = d.get("stock_items") or []
                rows = []
                for it in items:
                    th = str(it.get("thscode") or "")
                    code = sg._fuyao_code_from_thscode(th) or th
                    chg = it.get("change")
                    try:
                        chgn = float(chg) if chg is not None else 0.0
                    except (TypeError, ValueError):
                        chgn = 0.0
                    tag = ("up" if chgn > 0 else
                           ("down" if chgn < 0 else ""))
                    reasons = []
                    lr = it.get("limit_reason")
                    if lr:
                        reasons.append(str(lr))
                    cl = [str(x.get("name")) for x in
                          (it.get("concept_list") or [])
                          if isinstance(x, dict) and x.get("name")]
                    if cl:
                        reasons.append("概念:" + ",".join(cl[:4]))
                    rd = it.get("range_days")
                    rows.append(((
                        it.get("ticker") or code[2:],
                        it.get("name") or "",
                        _pct(chg),
                        sg._fuyao_fmt_money(it.get("net_value")),
                        _pct(it.get("net_rate")),
                        sg._fuyao_fmt_money(it.get("org_net_value")),
                        sg._fuyao_fmt_money(it.get("hot_money_net_value")),
                        f"{rd}日" if rd else "-",
                        "；".join(reasons) or "-"), code, tag))
                if not rows:
                    rows.append((("暂无数据",) + ("",) * 8, "", "dim"))
                self._fill_table(self.dragon_tbl_stock, rows)
                cnt = f"股票 {d.get('stock_count', '-')} 只"
            self.dragon_stat.setText(
                f"{d.get('trade_date') or '-'} · {self.dt_board.currentText()}"
                f" · {cnt} · 记录 {d.get('count', '-')}"
                f" · 更新 {time.strftime('%H:%M:%S')}")

        # ---------- 异动监控 ----------
        def _build_anomaly_tab(self):
            w, lay = self._tab_page()
            top = QtWidgets.QHBoxLayout()
            b = QtWidgets.QPushButton("刷新")
            b.clicked.connect(lambda: self._load_anomaly(force=True))
            top.addWidget(b)
            self.anom_only = QtWidgets.QCheckBox("仅看有异动")
            self.anom_only.toggled.connect(lambda _v: self._render_anomaly())
            top.addWidget(self.anom_only)
            top.addStretch(1)
            lay.addLayout(top)
            self.anom_stat = self._mk_label("首次打开自动加载 · 数据源 Fuyao")
            lay.addWidget(self.anom_stat)
            self.anom_tbl_watch = self._mk_table(
                ["代码", "名称", "现价", "涨跌%", "异动标签",
                 "异动解读", "关键词"],
                [48, 58, 48, 52, 80, 170, 80])
            lay.addWidget(self.anom_tbl_watch, 3)
            ttl = QtWidgets.QLabel("当前严重异动 / 重点监控")
            ttl.setStyleSheet(f"color:{C_TITLE};")
            lay.addWidget(ttl)
            self.anom_tbl_mon = self._mk_table(
                ["代码", "名称", "类型", "开始", "结束"],
                [58, 76, 84, 68, 68])
            lay.addWidget(self.anom_tbl_mon, 1)
            self.sub.addTab(w, "异动监控")

        def _load_anomaly(self, force=False):
            st = self._anom_state
            if st["busy"]:
                return
            if (not force and st["loaded"]
                    and time.time() - st["ts"] < 60):
                return
            sg = _sg()
            if not sg._fuyao_ready():
                self.anom_stat.setText(self._not_ready()[:120])
                return
            codes = list(_load_ini_codes("cn") or [])
            if not codes:
                self.anom_stat.setText(
                    "自选池（A股）为空：请先在左侧添加自选股后刷新")
                return
            st["busy"] = True
            self.anom_stat.setText("加载中…")

            def work(prog):
                return sg.fetch_fuyao_watchlist_anomaly(codes)

            wrk = Worker(work)

            def done(data):
                st["busy"] = False
                st.update(data=data, loaded=True, ts=time.time())
                try:
                    self._render_anomaly()
                except Exception as e:
                    self.anom_stat.setText("渲染失败: " + str(e)[:120])

            def fail(err):
                st["busy"] = False
                self.anom_stat.setText("加载失败: " + str(err)[:140])

            wrk.result.connect(done)
            wrk.error.connect(fail)
            self.main._keep_worker(wrk)
            wrk.start()

        def _render_anomaly(self):
            st = self._anom_state
            d = st.get("data") or {}
            if not st.get("loaded") and not d:
                return
            sg = _sg()
            quotes = d.get("quotes") or {}
            anoms = d.get("anomalies") or []
            by_th = {}
            for it in anoms:
                th = str(it.get("thscode") or "").upper()
                if not th:
                    continue
                rec = by_th.setdefault(th, {"tags": [], "content": [],
                                            "kw": []})
                tg = it.get("tag_name")
                if tg and tg not in rec["tags"]:
                    rec["tags"].append(tg)
                ct = it.get("analysis_content")
                if ct and ct not in rec["content"]:
                    rec["content"].append(ct)
                for k in (it.get("keyword_list") or []):
                    if k and k not in rec["kw"]:
                        rec["kw"].append(k)
            codes = list(_load_ini_codes("cn") or [])
            rows_w = []
            for c in codes:
                s = str(c).strip().lower()
                th = (sg._fuyao_thscode(s) or "").upper()
                q = quotes.get(s) or quotes.get(c) or {}
                rec = by_th.get(th) or {}
                has_anom = bool(rec.get("tags") or rec.get("content")
                                or rec.get("kw"))
                if self.anom_only.isChecked() and not has_anom:
                    continue
                px = q.get("price")
                try:
                    pxn = float(px) if px is not None else 0.0
                except (TypeError, ValueError):
                    pxn = 0.0
                prev = q.get("prev_close")
                try:
                    prevn = float(prev) if prev is not None else 0.0
                except (TypeError, ValueError):
                    prevn = 0.0
                chg = q.get("chg")
                if chg is None and pxn > 0 and prevn > 0:
                    chg = (pxn / prevn - 1) * 100
                try:
                    chgn = float(chg) if chg is not None else 0.0
                except (TypeError, ValueError):
                    chgn = 0.0
                tag = ("up" if chgn > 0 else
                       ("down" if chgn < 0 else ""))
                tags = "、".join(rec.get("tags") or []) or (
                    "今日无异动" if by_th else "-")
                content = "；".join(rec.get("content") or []) or "-"
                kw = "、".join(rec.get("kw") or []) or "-"
                disp = s[2:] if len(s) == 8 and s[:2] in (
                    "sh", "sz", "bj") else s
                rows_w.append(((
                    disp, q.get("name") or "-",
                    f"{pxn:.2f}" if pxn > 0 else "-",
                    f"{chgn:+.2f}%" if (pxn > 0 or chg is not None) else "-",
                    tags, content, kw), th or s, tag))
            if not rows_w:
                rows_w.append((("暂无自选股/符合条件记录",) + ("",) * 6,
                               "", "dim"))
            self._fill_table(self.anom_tbl_watch, rows_w)
            mon = (d.get("monitor") or {}).get("item") or []

            def _dstr(ms):
                try:
                    if not ms:
                        return "-"
                    return sg._fuyao_dt(ms).strftime("%Y-%m-%d")
                except Exception:
                    return "-"

            rows_m = []
            for it in mon:
                th = str(it.get("thscode") or "").upper()
                code = sg._fuyao_code_from_thscode(th) or ""
                disp = code[2:] if len(code) == 8 else (
                    th.split(".")[0] if th else "-")
                rows_m.append(((
                    disp or "-", it.get("name") or "-",
                    it.get("monitor_label") or "-",
                    _dstr(it.get("start_date_ms")),
                    _dstr(it.get("end_date_ms"))), code or th, ""))
            if not rows_m:
                rows_m.append((("暂无记录",) + ("",) * 4, "", "dim"))
            self._fill_table(self.anom_tbl_mon, rows_m)
            errs = [f"{k}={v}" for k, v in
                    (d.get("errors") or {}).items()]
            self.anom_stat.setText(
                f"自选A股 {len(codes)} 只 · 异动 {len(by_th)} 只"
                f" · 监控 {len(mon)} 条 · {time.strftime('%H:%M:%S')}"
                + ((" · 部分失败 " + "; ".join(errs)) if errs else ""))

        # ---------- 热力图 ----------
        def _build_heat_tab(self):
            w_heat = QtWidgets.QWidget()
            lh = QtWidgets.QVBoxLayout(w_heat)
            hh = QtWidgets.QHBoxLayout()
            bh = QtWidgets.QPushButton("刷新")
            bh.clicked.connect(self._load_fy_heat)
            self.fy_heat_back = QtWidgets.QPushButton("← 全部")
            self.fy_heat_back.setVisible(False)
            self.fy_heat_back.clicked.connect(
                lambda: self.fy_heat_canvas.set_focus(None))
            self.fy_heat_lbl = QtWidgets.QLabel("当日全市场热力图")
            self.fy_heat_lbl.setStyleSheet(f"color:{C_AXIS};")
            hh.addWidget(bh)
            hh.addWidget(self.fy_heat_back)
            hh.addWidget(self.fy_heat_lbl, 1)
            lh.addLayout(hh)
            self.fy_heat_canvas = HeatmapCanvas(compact=True)
            self.fy_heat_canvas.openCode.connect(self.main.open_code)
            self.fy_heat_canvas.hoverCode.connect(self.main.status_msg)
            self.fy_heat_canvas.focusChanged.connect(
                lambda n: self.fy_heat_back.setVisible(bool(n)))
            lh.addWidget(self.fy_heat_canvas, 1)
            self.sub.addTab(w_heat, "热力图")

        def _tab_changed(self, idx):
            title = self.sub.tabText(idx)
            if title not in self._loaded:
                self._loaded.add(title)
                fn = {"涨停情绪": self._load_limit,
                      "热股雷达": self._load_hot,
                      "龙虎榜": self._load_dragon,
                      "异动监控": self._load_anomaly,
                      "热力图": self._load_fy_heat}.get(title)
                if fn:
                    fn()
            try:
                self.main._session_save_later()
            except Exception:
                pass

        def _load_fy_heat(self):
            if not _sg()._fuyao_ready():
                self.fy_heat_lbl.setText("未配置 Fuyao API Key（设置→数据源）")
                return
            self.fy_heat_lbl.setText("加载中...")

            def work(prog):
                return _sg().fetch_fuyao_heatmap("day")

            self._fy_heat_worker = Worker(work)
            w = self._fy_heat_worker
            w.result.connect(lambda d: (
                self.fy_heat_canvas.set_data(d),
                self.fy_heat_lbl.setText(
                    f"{d.get('date','')} · {d.get('source','')}")))
            w.error.connect(lambda e: self.fy_heat_lbl.setText(
                "失败: " + str(e)[:60]))
            self.main._keep_worker(w)
            w.start()


    # ---------------- 右侧栏内置插件（Qt 原生，与 Tk 插件数据文件互通） ----------------
    def _plugin_data_path(name):
        d = os.path.join(HERE, "plugins", "_data")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, name)

    class ClockPanel(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(4, 4, 4, 4)
            self.tb = QtWidgets.QTextBrowser()
            self.tb.setStyleSheet(
                f"QTextBrowser{{background:{C_PANEL};border:0;}}")
            lay.addWidget(self.tb, 1)
            self._timer = QtCore.QTimer(self)
            self._timer.setInterval(30000)
            self._timer.timeout.connect(self.refresh)
            self._timer.start()
            self.refresh()

        def refresh(self):
            try:
                sg = _sg()
                try:
                    from plugins.market_clock import SESSIONS, _next_event
                except Exception:
                    SESSIONS = {
                        "cn": ("A股", "09:30-11:30 / 13:00-15:00"),
                        "hk": ("港股", "09:30-12:00 / 13:00-16:00"),
                        "us": ("美股", "21:30-次日05:00（夏令21:30起）"),
                        "futures": ("期货", "09:00-15:00 / 21:00-次日02:30"),
                        "crypto": ("加密", "7×24（UTC 日切）")}
                    _next_event = lambda mk: None
                L = [f"<div style='color:{C_ACCENT};font-weight:bold'>"
                     "市场时钟（北京时间）</div>"]
                for mk, (label, sess) in SESSIONS.items():
                    op = sg._market_live_session(mk)
                    ev = _next_event(mk)
                    ev_txt = ""
                    if ev:
                        name, mins = ev
                        if mins is not None and mins >= 0:
                            ev_txt = f"  {name} {mins // 60}时{mins % 60:02d}分后"
                    col = C_UP if op else C_AXIS
                    L.append(
                        f"<span style='color:{col}'>"
                        f"{'●' if op else '○'} {_html.escape(str(label))} "
                        f"{'交易中' if op else '休市'}"
                        f"{_html.escape(ev_txt)}</span><br>"
                        f"<span style='color:{C_AXIS}'>    "
                        f"{_html.escape(str(sess))}</span>")
                L.append(f"<span style='color:{C_AXIS}'>时段为常规近似，"
                         "节假日以交易所公告为准</span>")
                self.tb.setHtml("<br>".join(L))
            except Exception as e:
                self.tb.setPlainText("市场时钟失败: " + str(e))

    class PositionCalcPanel(QtWidgets.QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(4, 4, 4, 4)
            ttl = QtWidgets.QLabel("仓位计算（风险定仓）")
            ttl.setStyleSheet(f"color:{C_ACCENT};font-weight:bold;")
            lay.addWidget(ttl)
            form = QtWidgets.QFormLayout()
            self.ed = {}
            for key, lab, dft in (
                    ("capital", "总资金", "1000000"),
                    ("risk", "单笔风险%", "1.0"),
                    ("entry", "入场价", ""),
                    ("stop", "止损价", ""),
                    ("target", "目标价(可空)", "")):
                ed = QtWidgets.QLineEdit(dft)
                self.ed[key] = ed
                form.addRow(lab, ed)
            lay.addLayout(form)
            row = QtWidgets.QHBoxLayout()
            b = QtWidgets.QPushButton("计算")
            b.clicked.connect(self.calc)
            b2 = QtWidgets.QPushButton("入场价=现价")
            b2.clicked.connect(self.fill_px)
            row.addWidget(b)
            row.addWidget(b2)
            row.addStretch(1)
            lay.addLayout(row)
            self.out = QtWidgets.QTextBrowser()
            self.out.setStyleSheet(
                f"QTextBrowser{{background:{C_LOG};border:0;}}")
            lay.addWidget(self.out, 1)
            note = QtWidgets.QLabel(
                "股数 = 资金×风险% ÷ |入场−止损|；A股整手取整")
            note.setWordWrap(True)
            note.setStyleSheet(f"color:{C_AXIS};font-size:11px;")
            lay.addWidget(note)
            self.fill_px()

        def fill_px(self):
            res = self.main.current_res() or {}
            px = (res.get("quote") or {}).get("price")
            if px:
                self.ed["entry"].setText(f"{float(px):g}")

        def on_res(self, res):
            self.fill_px()

        def calc(self):
            def fv(key):
                try:
                    return float(self.ed[key].text().strip())
                except Exception:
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
                code = ((self.main.current_res() or {}).get("full_code")
                        or (self.main.current_pane().code
                            if self.main.current_pane() else ""))
                if code[:2] in ("sh", "sz", "bj"):
                    vol = int(vol // 100) * 100
                amt = vol * entry
                lines.append(f"单笔风险额  {risk_amt:,.0f}")
                lines.append(f"每股风险    {per_share:.3f}")
                lines.append(f"建议股数    {vol:,.0f}")
                lines.append(
                    f"建仓金额    {amt:,.0f}（{amt / cap * 100:.1f}% 仓位）")
                lines.append(
                    f"止损亏损    {(entry - stop) * vol:,.0f}"
                    f"（{(entry - stop) / entry * 100:+.2f}%）")
                if target and target > 0:
                    rr = abs(target - entry) / per_share
                    lines.append(f"盈亏比 R:R  {rr:.2f} : 1")
                    lines.append(
                        f"目标盈利    {(target - entry) * vol:,.0f}"
                        f"（{(target - entry) / entry * 100:+.2f}%）")
                    if rr < 2:
                        lines.append("⚠ R:R < 2，赔率偏低，谨慎参与")
                if amt > cap:
                    lines.append("⚠ 建仓金额超过总资金（需融资或降风险%）")
            self.out.setPlainText("\n".join(lines))

    class PriceAlertPanel(QtWidgets.QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            self.path = _plugin_data_path("price_alerts.json")
            self.alerts = []
            self._load()
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(4, 4, 4, 4)
            ttl = QtWidgets.QLabel("价格提醒")
            ttl.setStyleSheet(f"color:{C_ACCENT};font-weight:bold;")
            lay.addWidget(ttl)
            row = QtWidgets.QHBoxLayout()
            self.code = QtWidgets.QLineEdit()
            self.code.setPlaceholderText("代码(空=当前)")
            self.op = QtWidgets.QComboBox()
            self.op.addItems(["≥", "≤"])
            self.op.setFixedWidth(50)
            self.price = QtWidgets.QLineEdit()
            self.price.setPlaceholderText("目标价")
            self.price.setFixedWidth(76)
            b = QtWidgets.QPushButton("添加")
            b.clicked.connect(self.add)
            for w in (self.code, self.op, self.price, b):
                row.addWidget(w)
            lay.addLayout(row)
            note = QtWidgets.QLabel(
                "代码留空=当前分析标的；触发后一次性失效，可重新添加")
            note.setWordWrap(True)
            note.setStyleSheet(f"color:{C_AXIS};font-size:11px;")
            lay.addWidget(note)
            self.tbl = QtWidgets.QTableWidget(0, 3)
            self.tbl.setHorizontalHeaderLabels(["标的", "条件", "状态"])
            self.tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.tbl.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            self.tbl.verticalHeader().setVisible(False)
            self.tbl.horizontalHeader().setStretchLastSection(True)
            self.tbl.setColumnWidth(0, 110)
            self.tbl.setColumnWidth(1, 80)
            lay.addWidget(self.tbl, 1)
            bf = QtWidgets.QHBoxLayout()
            bd = QtWidgets.QPushButton("删除选中")
            bd.clicked.connect(self.delete_sel)
            br = QtWidgets.QPushButton("重新武装")
            br.clicked.connect(self.rearm)
            bf.addWidget(bd)
            bf.addWidget(br)
            bf.addStretch(1)
            lay.addLayout(bf)
            self.refresh()

        def _load(self):
            try:
                import json
                with open(self.path, encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, list):
                    self.alerts = [a for a in d if isinstance(a, dict)
                                   and a.get("code") and a.get("price")]
            except Exception:
                self.alerts = []

        def _save(self):
            try:
                import json
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.alerts, f, ensure_ascii=False)
                os.replace(tmp, self.path)
            except Exception:
                pass

        def add(self):
            res = self.main.current_res() or {}
            code = self.code.text().strip() or res.get("full_code") or ""
            if not code:
                QtWidgets.QMessageBox.information(
                    self, "价格提醒", "请先分析股票或填写代码")
                return
            try:
                px = float(self.price.text().strip())
            except Exception:
                QtWidgets.QMessageBox.warning(
                    self, "价格提醒", "目标价需为数字")
                return
            if px <= 0:
                return
            name = ((res.get("quote") or {}).get("name")
                    if res.get("full_code") == code else "") or code
            self.alerts.append({
                "code": code, "name": name, "op": self.op.currentText(),
                "price": px, "hit": False,
                "created": time.strftime("%Y-%m-%d %H:%M")})
            self._save()
            self.refresh()
            self.main.status_msg(
                f"已添加提醒：{code} {self.op.currentText()} {px:g}")

        def delete_sel(self):
            rows = sorted({i.row() for i in self.tbl.selectedIndexes()},
                          reverse=True)
            for i in rows:
                if 0 <= i < len(self.alerts):
                    del self.alerts[i]
            self._save()
            self.refresh()

        def rearm(self):
            for i in {i.row() for i in self.tbl.selectedIndexes()}:
                if 0 <= i < len(self.alerts):
                    self.alerts[i]["hit"] = False
            self._save()
            self.refresh()

        def refresh(self):
            self.tbl.setRowCount(len(self.alerts))
            for i, a in enumerate(self.alerts):
                vals = [f"{a.get('name') or a.get('code')}",
                        f"{a.get('op')} {float(a.get('price') or 0):g}",
                        "已触发" if a.get("hit") else "监控中"]
                col = C_UP if a.get("hit") else C_TITLE
                for j, v in enumerate(vals):
                    item = QtWidgets.QTableWidgetItem(v)
                    item.setForeground(QtGui.QColor(col))
                    self.tbl.setItem(i, j, item)

        def check(self, code, px):
            if not code or not px:
                return
            fired = []
            for a in self.alerts:
                if a.get("hit") or a["code"] != code:
                    continue
                try:
                    ok = (float(px) >= float(a["price"])
                          if a.get("op") == "≥"
                          else float(px) <= float(a["price"]))
                except Exception:
                    ok = False
                if ok:
                    a["hit"] = True
                    a["hit_ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    fired.append(a)
            if fired:
                self._save()
                self.refresh()
                msgs = "\n".join(
                    f"{a['code']} 现价 {float(px):g} {a.get('op')} "
                    f"目标 {float(a['price']):g}" for a in fired)
                self.main.status_msg("🔔 价格提醒触发：" + msgs)
                try:
                    QtWidgets.QApplication.beep()
                except Exception:
                    pass
                QtWidgets.QMessageBox.information(
                    self, "价格提醒 🔔", msgs)

        def on_res(self, res):
            res = res or {}
            self.check(res.get("full_code"),
                       (res.get("quote") or {}).get("price"))
            self.refresh()

    def _pt_market(code):
        s = (code or "").lower()
        if s.startswith("crypto"):
            return "crypto"
        if s[:2] in ("hk", "us"):
            return s[:2]
        if s.startswith("fu"):
            return "futures"
        return "cn"

    class PaperTradingPanel(QtWidgets.QWidget):
        MARKETS = {"cn": "A股", "hk": "港股", "us": "美股",
                   "futures": "期货", "crypto": "加密"}
        DEFAULT_CAPITAL = 1_000_000.0

        def __init__(self, main):
            super().__init__()
            self.main = main
            self.path = _plugin_data_path("paper_trading.json")
            self.data = {"accounts": {}}
            self.last_px = {}
            self._load()
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(4, 4, 4, 4)
            head = QtWidgets.QHBoxLayout()
            ttl = QtWidgets.QLabel("模拟交易")
            ttl.setStyleSheet(f"color:{C_ACCENT};font-weight:bold;")
            head.addWidget(ttl)
            head.addStretch(1)
            self.acc_lbl = QtWidgets.QLabel("")
            self.acc_lbl.setStyleSheet(f"color:{C_AXIS};")
            head.addWidget(self.acc_lbl)
            lay.addLayout(head)
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel("数量"))
            self.vol = QtWidgets.QLineEdit("100")
            self.vol.setFixedWidth(80)
            row.addWidget(self.vol)
            for txt, frac in (("25%", 0.25), ("50%", 0.5), ("全仓", 0.98)):
                b = QtWidgets.QPushButton(txt)
                b.clicked.connect(lambda _=False, f=frac: self.quick_vol(f))
                row.addWidget(b)
            row.addStretch(1)
            lay.addLayout(row)
            brow = QtWidgets.QHBoxLayout()
            bb = QtWidgets.QPushButton("买入")
            bb.setStyleSheet(
                f"background:{C_UP};color:#ffffff;font-weight:bold;")
            bb.clicked.connect(lambda: self.trade("BUY"))
            bs = QtWidgets.QPushButton("卖出")
            bs.setStyleSheet(
                f"background:{C_DOWN};color:#ffffff;font-weight:bold;")
            bs.clicked.connect(lambda: self.trade("SELL"))
            brow.addWidget(bb, 1)
            brow.addWidget(bs, 1)
            lay.addLayout(brow)
            self.sum_lbl = QtWidgets.QLabel("")
            self.sum_lbl.setWordWrap(True)
            lay.addWidget(self.sum_lbl)
            self.tbl = QtWidgets.QTableWidget(0, 5)
            self.tbl.setHorizontalHeaderLabels(
                ["持仓", "数量", "成本", "现价", "浮盈"])
            self.tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.tbl.verticalHeader().setVisible(False)
            self.tbl.horizontalHeader().setStretchLastSection(True)
            lay.addWidget(self.tbl, 1)
            otl = QtWidgets.QLabel("最近委托")
            otl.setStyleSheet(f"color:{C_AXIS};")
            lay.addWidget(otl)
            self.orders = QtWidgets.QPlainTextEdit()
            self.orders.setReadOnly(True)
            self.orders.setMaximumHeight(110)
            lay.addWidget(self.orders)
            foot = QtWidgets.QHBoxLayout()
            bset = QtWidgets.QPushButton("本金/重置")
            bset.clicked.connect(self.settings)
            foot.addWidget(bset)
            foot.addStretch(1)
            fl = QtWidgets.QLabel("模拟撮合·按现价即时成交·含基础费率")
            fl.setStyleSheet(f"color:{C_AXIS};font-size:10px;")
            foot.addWidget(fl)
            lay.addLayout(foot)
            self.refresh()

        def _load(self):
            try:
                import json
                with open(self.path, encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict) and isinstance(d.get("accounts"), dict):
                    self.data = d
            except Exception:
                pass

        def _save(self):
            try:
                import json
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.data, f, ensure_ascii=False)
                os.replace(tmp, self.path)
            except Exception:
                pass

        def _acc(self, market):
            accs = self.data.setdefault("accounts", {})
            if market not in accs:
                accs[market] = {
                    "capital": self.DEFAULT_CAPITAL,
                    "cash": self.DEFAULT_CAPITAL,
                    "positions": {}, "orders": [], "realized": 0.0}
            return accs[market]

        @staticmethod
        def _fee(market, amount, side):
            if market == "cn":
                fee = max(5.0, amount * 0.00025)
                if side == "SELL":
                    fee += amount * 0.0005
                return fee
            return amount * 0.0002

        def _cur(self):
            res = self.main.current_res()
            if not res:
                return None, "", 0.0
            code = res.get("full_code") or ""
            q = res.get("quote") or {}
            px = self.last_px.get(code) or q.get("price") or 0
            try:
                px = float(px)
            except Exception:
                px = 0.0
            return res, code, px

        def quick_vol(self, frac):
            res, code, px = self._cur()
            if not res or not code or not px:
                return
            acc = self._acc(_pt_market(code))
            vol = acc["cash"] * frac / px
            if _pt_market(code) == "cn":
                vol = int(vol // 100) * 100
            self.vol.setText(f"{vol:g}")

        def trade(self, side):
            res, code, px = self._cur()
            if not res or not code:
                QtWidgets.QMessageBox.information(
                    self, "模拟交易", "请先分析一只股票")
                return
            if px <= 0:
                QtWidgets.QMessageBox.warning(self, "模拟交易", "无有效现价")
                return
            try:
                vol = float(self.vol.text().strip())
            except Exception:
                vol = 0
            if vol <= 0:
                QtWidgets.QMessageBox.warning(self, "模拟交易", "请输入数量")
                return
            mk = _pt_market(code)
            acc = self._acc(mk)
            pos = acc["positions"].get(code)
            amt = px * vol
            fee = self._fee(mk, amt, side)
            if side == "BUY":
                if amt + fee > acc["cash"]:
                    QtWidgets.QMessageBox.warning(
                        self, "模拟交易",
                        f"现金不足：需 {amt + fee:,.0f}，"
                        f"可用 {acc['cash']:,.0f}")
                    return
                acc["cash"] -= amt + fee
                if pos:
                    tv = pos["volume"] + vol
                    pos["avg_cost"] = (pos["avg_cost"] * pos["volume"]
                                       + amt + fee) / tv
                    pos["volume"] = tv
                else:
                    name = (res.get("quote") or {}).get("name") or code
                    acc["positions"][code] = {
                        "name": name, "volume": vol,
                        "avg_cost": (amt + fee) / vol}
            else:
                if not pos or pos["volume"] < vol:
                    QtWidgets.QMessageBox.warning(
                        self, "模拟交易", "持仓不足")
                    return
                pnl = (px - pos["avg_cost"]) * vol - fee
                acc["cash"] += amt - fee
                acc["realized"] = acc.get("realized", 0.0) + pnl
                pos["volume"] -= vol
                if pos["volume"] <= 1e-9:
                    del acc["positions"][code]
            acc["orders"].insert(0, {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "code": code,
                "side": side, "price": px, "volume": vol,
                "fee": round(fee, 2)})
            acc["orders"] = acc["orders"][:200]
            self.last_px[code] = px
            self._save()
            self.refresh()
            self.main.status_msg(
                f"模拟{'买入' if side == 'BUY' else '卖出'} {code} "
                f"{vol:g} @ {px:.2f}（{self.MARKETS[mk]}账户）")

        def settings(self):
            res, code, _px = self._cur()
            mk = _pt_market(code) if code else "cn"
            acc = self._acc(mk)
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle(f"{self.MARKETS[mk]}模拟账户")
            lay = QtWidgets.QVBoxLayout(dlg)
            lay.addWidget(QtWidgets.QLabel(
                f"账户：{self.MARKETS[mk]}（分市场独立）"))
            ed = QtWidgets.QLineEdit(f"{float(acc.get('capital') or 0):g}")
            lay.addWidget(ed)
            row = QtWidgets.QHBoxLayout()
            b1 = QtWidgets.QPushButton("调整本金")
            b2 = QtWidgets.QPushButton("重置账户")
            row.addWidget(b1)
            row.addWidget(b2)
            lay.addLayout(row)

            def apply(reset=False):
                try:
                    cap = float(ed.text().strip())
                except Exception:
                    return
                if cap <= 0:
                    return
                if reset:
                    self.data["accounts"][mk] = {
                        "capital": cap, "cash": cap, "positions": {},
                        "orders": [], "realized": 0.0}
                else:
                    diff = cap - acc["capital"]
                    acc["capital"] = cap
                    acc["cash"] += diff
                self._save()
                self.refresh()
                dlg.accept()

            b1.clicked.connect(lambda: apply(False))
            b2.clicked.connect(lambda: apply(True))
            dlg.exec()

        def refresh(self):
            res = self.main.current_res() or {}
            code = res.get("full_code") or ""
            mk = _pt_market(code) if code else "cn"
            acc = self._acc(mk)
            self.acc_lbl.setText(f"{self.MARKETS[mk]}账户")
            mv = 0.0
            poss = list(acc["positions"].items())
            self.tbl.setRowCount(len(poss))
            for i, (pc, pos) in enumerate(poss):
                px = self.last_px.get(pc) or pos["avg_cost"]
                pnl = (px - pos["avg_cost"]) * pos["volume"]
                mv += px * pos["volume"]
                vals = [pos.get("name") or pc,
                        f"{float(pos['volume']):g}",
                        f"{float(pos['avg_cost']):.2f}",
                        f"{float(px):.2f}", f"{pnl:+,.0f}"]
                col = C_UP if pnl >= 0 else C_DOWN
                for j, v in enumerate(vals):
                    item = QtWidgets.QTableWidgetItem(v)
                    item.setForeground(QtGui.QColor(col))
                    self.tbl.setItem(i, j, item)
            equity = acc["cash"] + mv
            cap = float(acc.get("capital") or 1)
            self.sum_lbl.setText(
                f"净值 {equity:,.0f}  现金 {acc['cash']:,.0f}\n"
                f"已实现 {acc.get('realized', 0):+,.0f}  "
                f"总收益 {(equity / cap - 1) * 100:+.2f}%")
            self.orders.setPlainText("\n".join(
                f"{o.get('ts','')[5:]} "
                f"{'买' if o.get('side') == 'BUY' else '卖'} "
                f"{o.get('code')} {float(o.get('volume') or 0):g}"
                f"@{float(o.get('price') or 0):.2f}"
                for o in (acc.get("orders") or [])[:30]))

        def on_res(self, res):
            code = (res or {}).get("full_code")
            px = ((res or {}).get("quote") or {}).get("price")
            if code and px:
                self.last_px[code] = px
            self.refresh()

        def on_tick(self, code, quote):
            if code and quote and quote.get("price"):
                self.last_px[code] = quote["price"]
            self.refresh()

    class TradeLogPanel(QtWidgets.QWidget):
        ACCOUNTS = (("live", "实盘"), ("sim", "模拟"))
        MK_NAMES = {"cn": "A股", "hk": "港股", "us": "美股",
                    "futures": "期货", "crypto": "加密"}

        def __init__(self, main):
            super().__init__()
            self.main = main
            self.rpath = _plugin_data_path("trade_records.json")
            self.spath = _plugin_data_path("trade_settings.json")
            self.records = []
            self.settings = {
                "commission": 0.00025, "min_commission": 5.0,
                "stamp_tax": 0.001, "transfer_fee": 0.00001,
                "slippage": 0.0, "capital_live": 0.0,
                "capital_sim": 1000000.0, "view_mode": "live"}
            self.last_price = {}
            self._load()
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(4, 4, 4, 4)
            head = QtWidgets.QHBoxLayout()
            ttl = QtWidgets.QLabel("交易记录")
            ttl.setStyleSheet(f"color:{C_ACCENT};font-weight:bold;")
            head.addWidget(ttl)
            head.addStretch(1)
            for txt, fn in (("添加记录", self.add_dialog),
                            ("删除选中", self.delete_sel),
                            ("本金", self.set_capital)):
                b = QtWidgets.QPushButton(txt)
                b.setStyleSheet("padding:2px 6px;font-size:11px;")
                b.clicked.connect(fn)
                head.addWidget(b)
            lay.addLayout(head)
            arow = QtWidgets.QHBoxLayout()
            self.acc_lbl = QtWidgets.QLabel("账本：")
            self.acc_lbl.setStyleSheet(f"color:{C_AXIS};")
            arow.addWidget(self.acc_lbl)
            self.acc_btns = {}
            for key, lab in self.ACCOUNTS:
                b = QtWidgets.QPushButton(lab)
                b.setCheckable(True)
                b.clicked.connect(lambda _=False, k=key:
                                  self.switch_acc(k))
                arow.addWidget(b)
                self.acc_btns[key] = b
            arow.addStretch(1)
            lay.addLayout(arow)
            self.pos_lbl = QtWidgets.QLabel("持仓：无")
            self.pos_lbl.setWordWrap(True)
            self.pos_lbl.setStyleSheet("font-size:11px;")
            lay.addWidget(self.pos_lbl)
            self.cap_lbl = QtWidgets.QLabel("")
            self.cap_lbl.setWordWrap(True)
            self.cap_lbl.setStyleSheet("font-size:11px;")
            lay.addWidget(self.cap_lbl)
            self.tbl = QtWidgets.QTableWidget(0, 8)
            self.tbl.setHorizontalHeaderLabels(
                ["日期", "代码", "名称", "类型", "价格", "数量", "费用", "盈亏"])
            self.tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.tbl.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            self.tbl.verticalHeader().setVisible(False)
            self.tbl.horizontalHeader().setStretchLastSection(True)
            lay.addWidget(self.tbl, 1)
            self.sum_lbl = QtWidgets.QLabel("")
            self.sum_lbl.setWordWrap(True)
            self.sum_lbl.setStyleSheet("font-size:11px;")
            lay.addWidget(self.sum_lbl)
            self.refresh()

        def _load(self):
            try:
                import json
                if os.path.exists(self.rpath):
                    with open(self.rpath, encoding="utf-8") as f:
                        self.records = json.load(f) or []
                for r in self.records:
                    if not r.get("account"):
                        r["account"] = "cn:live"
                    elif ":" not in r["account"]:
                        r["account"] = "cn:" + r["account"]
            except Exception:
                self.records = []
            try:
                import json
                if os.path.exists(self.spath):
                    with open(self.spath, encoding="utf-8") as f:
                        self.settings.update(json.load(f) or {})
            except Exception:
                pass

        def _save_records(self):
            try:
                import json
                tmp = self.rpath + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.records, f, ensure_ascii=False)
                os.replace(tmp, self.rpath)
            except Exception:
                pass

        def _save_settings(self):
            try:
                import json
                tmp = self.spath + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.settings, f, ensure_ascii=False)
                os.replace(tmp, self.spath)
            except Exception:
                pass

        def _cur_code(self):
            res = self.main.current_res() or {}
            return res.get("full_code") or ""

        def _view_acc(self):
            mk = _pt_market(self._cur_code())
            what = self.settings.get("view_mode", "live")
            if ":" in what:
                mk2, mode = what.split(":", 1)
                return f"{mk2}:{mode}"
            return f"{mk}:{what}"

        def _recs(self, acc):
            out = [r for r in self.records if r.get("account") == acc]
            return sorted(out, key=lambda r: str(r.get("date") or ""))

        def _hold_pnl(self, acc):
            out, hold = {}, {}
            for rec in self._recs(acc):
                code = rec.get("code", "")
                vol = int(rec.get("volume", 0) or 0)
                price = float(rec.get("price", 0) or 0)
                fee = float(rec.get("fee", 0) or 0)
                h = hold.setdefault(code, {"vol": 0, "cost": 0.0,
                                            "name": rec.get("name", "")})
                if rec.get("type") == "SELL":
                    if h["vol"] > 0:
                        avg = h["cost"] / h["vol"]
                        q = min(vol, h["vol"])
                        out[id(rec)] = (price - avg) * q - fee
                        h["vol"] -= q
                        h["cost"] -= avg * q
                else:
                    h["vol"] += vol
                    h["cost"] += price * vol + fee
            return hold, out

        def _capital(self, acc):
            _, mode = acc.split(":", 1)
            mk = _pt_market(self._cur_code())
            return float(self.settings.get(
                f"cap_{mk}_{mode}",
                self.settings.get("capital_live", 0.0) if mode == "live"
                else self.settings.get("capital_sim", 1000000.0)) or 0.0)

        def switch_acc(self, mode):
            self.settings["view_mode"] = mode
            self._save_settings()
            self.refresh()

        def refresh(self):
            acc = self._view_acc()
            mk, mode = acc.split(":", 1)
            self.acc_lbl.setText(
                f"账本（{self.MK_NAMES.get(mk, mk)}·"
                f"{dict(self.ACCOUNTS).get(mode, '')}）：")
            for k, b in self.acc_btns.items():
                b.setChecked(k == mode)
            recs = self._recs(acc)
            hold, pnl_map = self._hold_pnl(acc)
            win_c, loss_c = ((C_UP, C_DOWN) if mk == "cn"
                             else (C_DOWN, C_UP))
            self.tbl.setRowCount(len(recs))
            for i, rec in enumerate(reversed(recs)):
                pnl = pnl_map.get(id(rec))
                vals = [str(rec.get("date", "")), str(rec.get("code", "")),
                        str(rec.get("name", "")),
                        "买" if rec.get("type") == "BUY" else "卖",
                        str(rec.get("price", "")),
                        str(rec.get("volume", "")),
                        str(rec.get("fee", "")),
                        "" if pnl is None else f"{pnl:+,.2f}"]
                col = (win_c if pnl is not None and pnl > 0 else
                       loss_c if pnl is not None and pnl < 0 else C_TITLE)
                for j, v in enumerate(vals):
                    item = QtWidgets.QTableWidgetItem(v)
                    item.setForeground(QtGui.QColor(col))
                    self.tbl.setItem(i, j, item)
            # 持仓
            items = []
            tot_mv = tot_cost = 0.0
            for code, p in sorted(hold.items()):
                if p["vol"] <= 0:
                    continue
                avg = p["cost"] / p["vol"]
                px = self.last_price.get(code) or 0.0
                if px:
                    mv = px * p["vol"]
                    pnl = (px - avg) * p["vol"]
                    items.append(
                        f"{p['name'] or code}({code[-6:]}) {p['vol']}股 "
                        f"成本{avg:.2f} 现价{px:.2f} {pnl:+.0f}元")
                    tot_mv += mv
                    tot_cost += avg * p["vol"]
                else:
                    items.append(
                        f"{p['name'] or code}({code[-6:]}) {p['vol']}股 "
                        f"成本{avg:.2f}")
            if tot_cost:
                items.append(
                    f"— 合计市值{tot_mv:,.0f} 浮盈{tot_mv - tot_cost:+,.0f}")
            self.pos_lbl.setText("持仓：" + (" | ".join(items) if items
                                           else "无"))
            cap = self._capital(acc)
            cash = cap
            for r in recs:
                amt = float(r.get("price") or 0) * float(
                    r.get("volume") or 0)
                fee = float(r.get("fee") or 0)
                cash += (-amt - fee) if r.get("type") == "BUY" else (amt - fee)
            mv = sum((self.last_price.get(c)
                      or (p["cost"] / p["vol"] if p["vol"] else 0)) * p["vol"]
                     for c, p in hold.items() if p["vol"] > 0)
            total = cash + mv
            if cap <= 0:
                self.cap_lbl.setText(
                    f"{self.MK_NAMES.get(mk, mk)}·{dict(self.ACCOUNTS)[mode]}"
                    "本金：未设置（点“本金”填写）")
            else:
                self.cap_lbl.setText(
                    f"{self.MK_NAMES.get(mk, mk)}·{dict(self.ACCOUNTS)[mode]}"
                    f" | 本金 ¥{cap:,.0f} | 现金 ¥{cash:,.0f} | "
                    f"持仓市值 ¥{mv:,.0f} | 总资产 ¥{total:,.0f} "
                    f"({total - cap:+,.0f}, {(total / cap - 1) * 100:+.2f}%)")
            tot_buy = sum(float(r.get("volume") or 0) * float(
                r.get("price") or 0) for r in recs
                if r.get("type") == "BUY")
            tot_sell = sum(float(r.get("volume") or 0) * float(
                r.get("price") or 0) for r in recs
                if r.get("type") == "SELL")
            tot_fee = sum(float(r.get("fee") or 0) for r in recs)
            realized = sum(pnl_map.values())
            self.sum_lbl.setText(
                f"累计买入：{tot_buy:.0f}元 | 累计卖出：{tot_sell:.0f}元 | "
                f"累计费用：{tot_fee:.2f}元 | 已实现盈亏：{realized:+,.2f}元 | "
                f"记录 {len(recs)} 笔")

        def add_dialog(self):
            res = self.main.current_res() or {}
            code0 = res.get("full_code") or ""
            name0 = (res.get("quote") or {}).get("name") or code0
            px0 = (res.get("quote") or {}).get("price") or ""
            acc = self._view_acc()
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle(
                f"添加交易记录（{dict(self.ACCOUNTS).get(acc.split(':')[-1], '')}）")
            f = QtWidgets.QFormLayout(dlg)
            ed_date = QtWidgets.QLineEdit(time.strftime("%Y-%m-%d"))
            ed_code = QtWidgets.QLineEdit(code0)
            ed_name = QtWidgets.QLineEdit(name0)
            cb_type = QtWidgets.QComboBox()
            cb_type.addItems(["买入", "卖出"])
            ed_price = QtWidgets.QLineEdit(str(px0))
            ed_vol = QtWidgets.QLineEdit("100")
            ed_fee = QtWidgets.QLineEdit("")
            ed_fee.setPlaceholderText("留空=按费率自动计算")
            for lab, w in (("日期", ed_date), ("代码", ed_code),
                           ("名称", ed_name), ("类型", cb_type),
                           ("价格", ed_price), ("数量", ed_vol),
                           ("费用", ed_fee)):
                f.addRow(lab, w)
            row = QtWidgets.QHBoxLayout()
            ok = QtWidgets.QPushButton("保存")
            cancel = QtWidgets.QPushButton("取消")
            row.addWidget(ok)
            row.addWidget(cancel)
            f.addRow(row)

            def accept():
                try:
                    code = _sg().normalize_code(ed_code.text().strip())
                except Exception:
                    code = ed_code.text().strip()
                if not code:
                    return
                try:
                    price = float(ed_price.text().strip())
                    vol = int(float(ed_vol.text().strip()))
                except Exception:
                    return
                if price <= 0 or vol <= 0:
                    return
                typ = "BUY" if cb_type.currentIndex() == 0 else "SELL"
                mk = _pt_market(code)
                acc2 = f"{mk}:{acc.split(':', 1)[-1]}"
                if typ == "SELL":
                    hold, _ = self._hold_pnl(acc2)
                    if hold.get(code, {}).get("vol", 0) < vol:
                        QtWidgets.QMessageBox.warning(
                            self, "交易记录", "卖出不可超持仓")
                        return
                if ed_fee.text().strip():
                    try:
                        fee = float(ed_fee.text().strip())
                    except Exception:
                        fee = 0.0
                else:
                    st = self.settings
                    amount = price * vol
                    fee = max(amount * float(st.get("commission", 0.00025)),
                              float(st.get("min_commission", 5.0)))
                    if typ == "SELL" and mk == "cn":
                        fee += amount * float(st.get("stamp_tax", 0.001))
                    if mk == "cn" and code.startswith("sh"):
                        fee += amount * float(st.get("transfer_fee", 0.00001))
                    fee += amount * float(st.get("slippage", 0.0) or 0.0)
                    fee = round(fee, 2)
                self.records.append({
                    "date": ed_date.text().strip(),
                    "code": code, "name": ed_name.text().strip(),
                    "type": typ, "price": price, "volume": vol,
                    "fee": fee, "account": acc2})
                self._save_records()
                self.refresh()
                dlg.accept()

            ok.clicked.connect(accept)
            cancel.clicked.connect(dlg.reject)
            dlg.exec()

        def delete_sel(self):
            ros = sorted({i.row() for i in self.tbl.selectedIndexes()},
                         reverse=True)
            acc = self._view_acc()
            recs = list(reversed(self._recs(acc)))
            hit = [recs[i] for i in ros if 0 <= i < len(recs)]
            if not hit:
                return
            for rec in hit:
                try:
                    self.records.remove(rec)
                except ValueError:
                    pass
            self._save_records()
            self.refresh()

        def set_capital(self):
            acc = self._view_acc()
            mk, mode = acc.split(":", 1)
            cur = self._capital(acc)
            val, ok = QtWidgets.QInputDialog.getDouble(
                self, "本金", f"输入{self.MK_NAMES.get(mk, mk)}"
                f"{dict(self.ACCOUNTS).get(mode, '')}账本总资产（元）",
                cur, 0.0, 1e12, 2)
            if not ok:
                return
            self.settings[f"cap_{mk}_{mode}"] = float(val)
            self._save_settings()
            self.refresh()

        def on_res(self, res):
            code = (res or {}).get("full_code")
            px = ((res or {}).get("quote") or {}).get("price")
            if code and px:
                self.last_price[code] = px
            self.refresh()

        def on_tick(self, code, quote):
            if code and quote and quote.get("price"):
                self.last_price[code] = quote["price"]
            self.refresh()

    # ---------------- 右侧栏面板 ----------------
    class PredictionPanel(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            self.tb = QtWidgets.QTextBrowser()
            self.tb.setOpenExternalLinks(False)
            self.tb.setStyleSheet(
                f"QTextBrowser{{background:{C_PANEL};color:{C_TITLE};"
                f"border:0;padding:2px;}}")
            lay.addWidget(self.tb)
            self.tb.setHtml(
                f"<p style='color:{C_AXIS}'>分析一只股票后显示预测参考</p>")

        @staticmethod
        def _fn(v, d=2):
            try:
                if v is None:
                    return "-"
                return f"{float(v):.{d}f}"
            except Exception:
                return "-"

        def set_res(self, res):
            if not res:
                return
            try:
                sg = _sg()
                q = res.get("quote") or {}
                st = res.get("strategy")
                tp = res.get("t_pred") or {}
                pred = res.get("pred") or {}
                ind = res.get("ind") or {}
                L = []

                def p(txt, color=None, bold=False):
                    col = color or C_TITLE
                    b = "font-weight:bold;" if bold else ""
                    L.append(f"<div style='color:{col};{b}'>"
                             f"{_html.escape(str(txt))}</div>")

                def h(txt, color=None):
                    col = color or C_ACCENT
                    L.append(
                        f"<div style='color:{col};font-weight:bold;"
                        f"margin-top:5px;'>{_html.escape(str(txt))}</div>")

                def tag(txt, color):
                    p(txt, color)

                # 当前策略
                if st:
                    h("■ 当前策略: " + str(st.get("label") or "?"))
                else:
                    h("■ 当前策略: 多维评分·稳健(默认·未消融)")
                    p("  (工具→重选策略 可运行多算法消融回测)", C_AXIS)
                h("■ " + str(res.get("t_pred_label", "今日(T)收盘预测"))
                  + "  [锚定" + str(res.get("anchor", "今开")) + "]")
                cl = tp.get("cl") or {}
                hi = tp.get("hi") or {}
                lo = tp.get("lo") or {}
                for pp in (10, 50, 90):
                    try:
                        p(f"  P{pp}: 收{float(cl[pp]):.2f}  "
                          f"高{float(hi[pp]):.2f} 低{float(lo[pp]):.2f}")
                    except Exception:
                        p(f"  P{pp}: 收- 高- 低-")
                prob_txt = ""
                try:
                    prob_txt = getattr(sg, "_up_prob_tag", lambda _t: "")(tp) \
                        if callable(getattr(sg, "_up_prob_tag", None)) else ""
                except Exception:
                    prob_txt = ""
                p(f"  上行概率 {float(tp.get('up_prob') or 0)*100:.0f}%"
                  f"{prob_txt}  样本 {res.get('src_n', '-')}/"
                  f"{len(res.get('samples') or [])}")

                # T+5 累计预测
                t5 = res.get("t5_pred")
                if t5:
                    c5 = t5.get("cl") or {}
                    try:
                        tag(f"  T+5: P50 {float(c5[50]):.2f}  区间 "
                            f"{float(c5[25]):.2f}~{float(c5[75]):.2f}  上行"
                            f"{float(t5.get('up_prob') or 0)*100:.0f}%"
                            + ("(analog)" if tp.get("prob_source") else ""),
                            C_PRED)
                    except Exception:
                        pass

                # 置信度
                confidence = tp.get("confidence")
                if confidence:
                    try:
                        sc = float(confidence.get("score") or 0)
                        med = float(getattr(getattr(sg, "CFG", None),
                                            "MEDIUM_CONFIDENCE_SCORE", 0.7))
                        low = float(getattr(getattr(sg, "CFG", None),
                                            "LOW_CONFIDENCE_SCORE", 0.5))
                        ccol = C_UP if sc >= med else (
                            C_ACCENT if sc >= low else C_DOWN)
                    except Exception:
                        ccol = C_AXIS
                    tag(f"  预测置信度: {confidence.get('level', '-')}"
                        f"(评分{self._fn(confidence.get('score'))})  "
                        f"样本{confidence.get('total_samples', 0)}只  "
                        f"层级{confidence.get('active_levels', 0)}/3", ccol)
                else:
                    p("  预测置信度: 未启用", C_AXIS)

                idx_v = res.get("idx_chg_today")
                vr_v = res.get("vr_now")
                idx_txt = (f"{float(idx_v):+.2f}%"
                           if idx_v is not None else "未知")
                vr_txt = (f"{float(vr_v):.2f}"
                          f"({res.get('cur_regime') or '-'})"
                          if vr_v is not None else "-")
                p(f"  大盘 {idx_txt} | 量能 {vr_txt}")
                if res.get("sector_name"):
                    sec_v = res.get("sector_chg_today")
                    sec_txt = (f"{float(sec_v):+.2f}%"
                               if sec_v is not None else "-")
                    p(f"  板块 {res['sector_name']} {sec_txt}")
                an = res.get("analog")
                if an and an.get("trigger"):
                    ac = {"BUY": C_UP, "SELL": C_DOWN}.get(
                        an.get("verdict"), C_ACCENT)
                    tag(f"  异动相似({an.get('event_date')}·第"
                        f"{an.get('elapsed')}日): {an.get('verdict')} "
                        f"n={an.get('n', 0)}"
                        + (f" {an.get('advice')}" if an.get("advice") else ""),
                        ac)
                if res.get("filter_note"):
                    p(f"  筛选: {res['filter_note']}", C_AXIS)
                lv = res.get("levels") or []
                if len(lv) > 1:
                    p("  分层上行概率: " + " | ".join(
                        f"{x.get('label')}"
                        f"{float(x.get('up_prob') or 0)*100:.0f}%"
                        f"(n={x.get('n')})" for x in lv), C_AXIS)
                if res.get("pool_note"):
                    p(f"  {res['pool_note']}", C_AXIS)
                if res.get("has_live") and res.get("clamped"):
                    p(f"  [实时修正] 盘中已实现 高"
                      f"{self._fn(res.get('live_high'))} "
                      f"低{self._fn(res.get('live_low'))}", C_PRED)

                h("■ " + str(res.get("next_label", "次日(T+1)")) + "预测")
                p(f"  开{self._fn(pred.get('open'))}  "
                  f"收{self._fn(pred.get('close'))}")
                p(f"  高{self._fn(pred.get('high'))}  "
                  f"低{self._fn(pred.get('low'))}")

                # 筹码参考
                cp = res.get("chips")
                if cp:
                    h("■ 筹码参考")
                    p(f"  平均成本 {self._fn(cp.get('avg_cost'))} | "
                      f"现价 {self._fn(cp.get('cur'))}")
                    prof = float(cp.get("profit") or 0)
                    ctag = ("获利盘沉重·获利抛压大" if prof > 0.7 else
                            "获利盘稀少·套牢盘为主" if prof < 0.3 else
                            "筹码较均衡")
                    p(f"  获利盘 {prof*100:.0f}%（{ctag}）")
                    if cp.get("p5") and cp.get("p95"):
                        p(f"  90%筹码区间 {self._fn(cp.get('p5'))} ~ "
                          f"{self._fn(cp.get('p95'))}")
                    lv_txt = []
                    if cp.get("sup"):
                        lv_txt.append(f"支撑 {self._fn(cp.get('sup'))}")
                    if cp.get("res"):
                        lv_txt.append(f"压力 {self._fn(cp.get('res'))}")
                    if lv_txt:
                        p("  " + " | ".join(lv_txt))

                # 布林带
                def _last(arr):
                    try:
                        return next((x for x in reversed(arr or [])
                                     if x is not None), None)
                    except Exception:
                        return None

                bl_up = _last(ind.get("boll_up"))
                bl_mid = _last(ind.get("boll_mid"))
                bl_low = _last(ind.get("boll_low"))
                if None not in (bl_up, bl_mid, bl_low):
                    try:
                        bn = sg.INDP("BOLL_N")
                        bk = float(sg.INDP("BOLL_K"))
                    except Exception:
                        bn, bk = 20, 2.0
                    h(f"■ 布林带({bn},{bk:g})")
                    p(f"  上轨 {float(bl_up):.2f} | 中轨 {float(bl_mid):.2f} | "
                      f"下轨 {float(bl_low):.2f}")
                    cur_px = float(q.get("price") or 0)
                    pos = ("上轨上方·超买" if cur_px > float(bl_up) else
                           "下轨下方·超卖" if cur_px < float(bl_low) else
                           "带内")
                    p(f"  现价 {cur_px:.2f} 位于{pos}")

                # ADX/DMI
                adx = _last(ind.get("adx"))
                pdi = _last(ind.get("pdi"))
                mdi = _last(ind.get("mdi"))
                if None not in (adx, pdi, mdi):
                    try:
                        an_n = sg.INDP("ADX_N")
                        adx_th = float(sg.INDP("ADX_TH"))
                    except Exception:
                        an_n, adx_th = 14, 20.0
                    h(f"■ ADX/DMI({an_n})")
                    status = ("（强趋势）" if float(adx) >= 25 else
                              "（趋势形成）" if float(adx) >= adx_th else
                              "（无趋势·震荡）")
                    p(f"  ADX {float(adx):.0f}{status} | +DI "
                      f"{float(pdi):.0f} vs -DI {float(mdi):.0f}"
                      + (" 多头占优" if float(pdi) > float(mdi)
                         else " 空头占优"))

                # 综合评估(买卖点)
                act = res.get("action")
                if act:
                    h("■ 综合评估(买卖点)")
                    if act.get("band_note"):
                        p("  ◆ " + str(act["band_note"]), C_AXIS)
                    for lab, sc, note in act.get("items") or []:
                        mark = "+" if sc > 0 else ("-" if sc < 0 else "·")
                        col = C_UP if sc > 0 else (C_DOWN if sc < 0 else C_AXIS)
                        p(f"  [{mark}] {lab} {note}", col)
                    try:
                        score = int(act.get("score", 0))
                    except Exception:
                        score = 0
                    tag(f"  合计 {score:+d} → {act.get('verdict', '')}",
                        C_ACCENT)

                # 多日预测
                multi = res.get("multi_pred")
                if multi:
                    h("■ 多日预测趋势"
                      + ("（T+1上行概率取sm701，其余analog）"
                         if tp.get("prob_source") else ""))
                    p("  （最高/最低=1..N日路径累计 P75/P25，非单日振幅）",
                      C_AXIS)
                    rows_html = []
                    for mp in multi:
                        try:
                            rows_html.append(
                                "<tr>"
                                f"<td>{_html.escape(str(mp.get('label','')))}</td>"
                                f"<td align='right'>{float(mp.get('price_cl')):.2f}</td>"
                                f"<td align='right'>{float(mp.get('price_hi')):.2f}</td>"
                                f"<td align='right'>{float(mp.get('price_lo')):.2f}</td>"
                                f"<td align='right'>{float(mp.get('up_prob') or 0)*100:.0f}%</td>"
                                f"<td align='right'>{float(mp.get('cum_cl') or 0)*100:+.1f}%</td>"
                                "</tr>")
                        except Exception:
                            continue
                    if rows_html:
                        L.append(
                            "<table width='100%' cellspacing='0' "
                            "cellpadding='1' style='border-collapse:collapse;"
                            "font-size:11px;'>"
                            "<tr style='color:" + C_ACCENT + "'>"
                            "<th align='left'>周期</th><th align='right'>收盘</th>"
                            "<th align='right'>最高</th><th align='right'>最低</th>"
                            "<th align='right'>上行%</th><th align='right'>累计涨跌</th>"
                            "</tr>" + "".join(rows_html) + "</table>")

                # 相似历史参考日期
                samples = res.get("samples") or []
                h("■ 相似历史参考日期")
                try:
                    ww = sg.W_WINDOW
                except Exception:
                    ww = getattr(sg, "W_WINDOW", "-")
                try:
                    topk = sg.TOPK
                    ctop = getattr(getattr(sg, "CFG", None),
                                   "CANDIDATE_TOPK", "-")
                except Exception:
                    topk, ctop = "-", "-"
                p(f"(近{ww}日形态匹配 候选{ctop}→筛选{topk})", C_AXIS)
                if samples:
                    srows = []
                    gap_today = res.get("gap_today") or 0
                    for smp in samples:
                        try:
                            n1_cl = smp.get("n1_cl")
                            chg1 = (float(n1_cl) * 100
                                    if n1_cl is not None else 0.0)
                            n1_date = smp.get("n1_date", "N/A")
                            mark = ("*" if abs((smp.get("gap") or 0) * 100
                                               - gap_today) <= 1.0 else "")
                            weight = float(smp.get("weight", 1.0))
                            sim = float(smp.get("similarity_score", 0))
                            col = C_UP if chg1 >= 0 else C_DOWN
                            srows.append(
                                "<tr>"
                                f"<td>{_html.escape(str(smp.get('t_date','')))}</td>"
                                f"<td>{_html.escape(str(n1_date))}</td>"
                                f"<td align='right' style='color:{col}'>"
                                f"{chg1:+.1f}% {mark}</td>"
                                f"<td align='right'>{weight:.2f}</td>"
                                f"<td align='right'>{sim:.2f}</td></tr>")
                        except Exception:
                            continue
                    L.append(
                        "<table width='100%' cellspacing='0' cellpadding='1' "
                        "style='border-collapse:collapse;font-size:10px;'>"
                        "<tr style='color:" + C_ACCENT + "'>"
                        "<th align='left'>T日</th><th align='left'>T+1日</th>"
                        "<th align='right'>次日涨跌</th><th align='right'>权重</th>"
                        "<th align='right'>相似度</th></tr>"
                        + "".join(srows) + "</table>")
                p("* = 开盘缺口与今日接近  | 权重基于相似度/时间/质量  | "
                  "相似度越低越相似", C_AXIS)

                L.append("<hr style='border:0;border-top:1px solid "
                         + C_AXIS + ";'>" if False else
                         f"<div style='color:{C_AXIS}'>────────────"
                         "──────────</div>")
                h("■ 最近买卖信号")
                sigs = res.get("signals") or []
                if not sigs:
                    p("  近期无", C_AXIS)
                for item in list(reversed(sigs[-6:])):
                    try:
                        _, day, typ, txt = item
                        col = C_UP if typ == "BUY" else C_DOWN
                        tag(f"  {day} [{'买' if typ == 'BUY' else '卖'}] "
                            f"{txt}", col)
                    except Exception:
                        continue
                bt = res.get("bt_stats")
                if bt:
                    h("■ 回测统计（样本内全部信号）")
                    p(f"  总交易 {bt.get('trades', '-')} 笔 | 已平仓 "
                      f"{bt.get('closed', '-')} 笔 | 盈利 {bt.get('wins', '-')} 笔")
                    if bt.get("winrate") is not None:
                        p(f"  胜率 {float(bt.get('winrate') or 0)*100:.1f}% | "
                          f"区间收益 {float(bt.get('total') or 0)*100:+.1f}%"
                          f" | 年化收益 {float(bt.get('ann') or 0)*100:+.1f}%"
                          f" | 最大回撤 {float(bt.get('mdd') or 0)*100:.1f}%")
                    if bt.get("floating") is not None:
                        p(f"  未平仓浮盈 "
                          f"{float(bt.get('floating') or 0)*100:+.1f}%")
                p("提示：前复权价统计推断，", C_AXIS)
                p("仅供参考，不构成投资建议", C_AXIS)
                ai_txt = str(getattr(self, "ai_text", "") or "")
                if not ai_txt:
                    try:
                        ai_txt = str(getattr(self.main, "ai_text", "") or "")
                    except Exception:
                        ai_txt = ""
                if ai_txt:
                    L.append("<hr>")
                    h("■ AI 分析", C_ACCENT)
                    p(ai_txt)
                self.tb.setHtml("".join(L))
            except Exception as e:
                self.tb.setPlainText(f"预测参考渲染失败: {e}")


    class OrderBookPanel(QtWidgets.QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            self.busy = False
            self.zt_busy = False
            self.zt_ts = 0.0
            self.zt_data = None
            self.ob_code = ""
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(2, 2, 2, 2)
            top = QtWidgets.QHBoxLayout()
            top.addWidget(QtWidgets.QLabel("盘口五档"))
            top.addStretch(1)
            b = QtWidgets.QPushButton("刷新")
            b.clicked.connect(lambda: self.refresh(force=True))
            top.addWidget(b)
            lay.addLayout(top)
            self.tb = QtWidgets.QTextBrowser()
            self.tb.setOpenExternalLinks(False)
            self.tb.setMaximumHeight(260)
            lay.addWidget(self.tb)
            zh = QtWidgets.QHBoxLayout()
            zh.addWidget(QtWidgets.QLabel("涨跌停"))
            zh.addStretch(1)
            self.zt_info = QtWidgets.QLabel("60s刷新")
            self.zt_info.setStyleSheet(f"color:{C_AXIS};")
            zh.addWidget(self.zt_info)
            lay.addLayout(zh)
            self.zt_tb = QtWidgets.QTextBrowser()
            self.zt_tb.setOpenExternalLinks(False)
            self.zt_tb.anchorClicked.connect(
                lambda url: self.main.open_code(url.toString()))
            lay.addWidget(self.zt_tb, 1)
            self.tb.setPlainText("盘口\n加载中...")
            self.zt_tb.setPlainText("涨跌停\n加载中...")

        def refresh(self, force=False):
            if not self.busy:
                p = self.main.current_pane()
                full = ""
                if p and p.code:
                    full = p.code
                else:
                    res = self.main.current_res() or {}
                    full = res.get("full_code") or ""
                if full:
                    try:
                        full = _sg().normalize_code(full)
                    except Exception:
                        pass
                    if full != self.ob_code:
                        self.ob_code = full
                    self.busy = True
                    code = full

                    def work(prog):
                        return _sg().fetch_order_book(code)

                    w = Worker(work)
                    w.result.connect(lambda d, c=code: self._done(c, d))
                    w.error.connect(lambda e: self.tb.setPlainText(
                        "盘口\n获取失败（收盘后显示最近缓存）\n"
                        + str(e)[:100]))
                    w.finished.connect(lambda: setattr(self, "busy", False))
                    self.main._keep_worker(w)
                    w.start()
            # 涨跌停列表（仅 A 股，60s TTL）
            mk = getattr(self.main, "_market_key", "cn")
            if mk != "cn":
                self.zt_data = None
                self.zt_tb.setPlainText("涨跌停\n仅支持 A 股")
                return
            now = time.time()
            if not self.zt_busy and (force or now - self.zt_ts >= 60):
                self.zt_busy = True
                self.zt_ts = now
                w = Worker(lambda prog: _sg().fetch_limit_stocks(30))
                w.result.connect(self._zt_done)
                w.error.connect(lambda e: (
                    self._zt_show("涨跌停\n获取失败（60s后重试）\n"
                                  + str(e)[:60])
                    if self.zt_data is None else None))
                w.finished.connect(lambda: setattr(self, "zt_busy", False))
                self.main._keep_worker(w)
                w.start()

        def _zt_show(self, txt):
            self.zt_tb.setPlainText(txt)

        def _zt_done(self, d):
            if d:
                self.zt_data = d
                try:
                    sg = _sg()
                    approx = "≥" if d.get("approx") else ""
                    qd = str(d.get("qdate") or "")
                    day = (f"{qd[4:6]}-{qd[6:8]}"
                           if len(qd) >= 8 and qd != time.strftime("%Y%m%d")
                           else "")
                    self.zt_info.setText(
                        "60s刷新" + (f"  {day}" if day else "")
                        + (" 缓存" if d.get("stale") else ""))
                    L = [
                        f"<span style='color:{C_TITLE};font-weight:bold'>"
                        f"【涨跌停】</span> 涨停 "
                        f"<span style='color:{C_UP}'>{approx}"
                        f"{d.get('n_up') or 0}</span> 跌停 "
                        f"<span style='color:{C_DOWN}'>{approx}"
                        f"{d.get('n_down') or 0}</span>"]
                    for direction, mark, color in (
                            ("up", "▲", C_UP), ("down", "▼", C_DOWN)):
                        rows = d.get(direction) or []
                        if not rows:
                            L.append(f"<span style='color:{C_AXIS}'>"
                                     f"{mark} 无</span>")
                            continue
                        for it in rows:
                            full = str(it.get("code") or "")
                            name = _html.escape(str(it.get("name") or full))
                            try:
                                pct = float(it.get("pct") or 0.0)
                            except Exception:
                                pct = 0.0
                            extra = ""
                            boards = it.get("boards")
                            if direction == "up" and isinstance(
                                    boards, int) and boards > 1:
                                extra = (f" <span style='color:{C_AXIS}'>"
                                         f"{boards}板</span>")
                            L.append(
                                f"<span style='color:{color}'>{mark} "
                                f"<a href='{_html.escape(full)}' "
                                f"style='color:{color};text-decoration:none'>"
                                f"{name}</a> {pct:+.1f}%</span>{extra}")
                    L.append(f"<span style='color:{C_AXIS}'>"
                             "前30只 · 点名称 → 分析</span>")
                    self.zt_tb.setHtml("<br>".join(L))
                except Exception as e:
                    self.zt_tb.setPlainText("涨跌停渲染失败: " + str(e))

        def _done(self, code, d):
            if not d:
                self.tb.setPlainText("盘口\n无数据")
                return
            if d.get("code") and d.get("code") != code:
                return
            sg = _sg()
            name = d.get("name") or ""
            c = d.get("code") or ""
            price = float(d.get("price") or 0.0)
            prev = float(d.get("prev_close") or 0.0)
            pct = (price / prev - 1) * 100 if prev else 0.0
            arrow = "▲" if pct > 0 else ("▼" if pct < 0 else "—")
            pcol = C_UP if pct >= 0 else C_DOWN
            try:
                mk = sg._market_of(c)
            except Exception:
                mk = "cn"
            L = [f"<span style='color:{C_TITLE};font-weight:bold'>"
                 f"【盘口 {_html.escape(name)} {_html.escape(c)}】</span>",
                 f"{_html.escape(str(d.get('phase') or '-'))}  "
                 f"{_html.escape(str(d.get('time') or ''))}",
                 f"现价 {price:.2f}  <span style='color:{pcol}'>"
                 f"{arrow}{pct:+.2f}%</span>",
                 f"昨收 {prev:.2f}  今开 {float(d.get('open') or 0):.2f}"]
            if d.get("auction"):
                L.append(f"<span style='color:{C_ACCENT};font-weight:bold'>"
                         f"集合竞价 参考 {price:.2f}  匹配 "
                         f"{float(d.get('vol') or 0):.0f}手</span>")
            elif mk == "cn":
                L.append(f"开盘竞价 {float(d.get('open') or 0):.2f}  "
                         f"总量 {float(d.get('vol') or 0):.0f}手")
            elif d.get("vol"):
                L.append(f"总量 {float(d.get('vol') or 0):.0f}"
                         f"{_html.escape(str(d.get('unit') or ''))}  "
                         f"源 {_html.escape(str(d.get('src') or ''))}")
            L.append("-" * 18)
            asks = list(d.get("asks") or [])
            bids = list(d.get("bids") or [])
            if not asks and not bids:
                L.append("（休市/该源无盘口档位）" if mk != "cn"
                         else "（指数/该标的无五档盘口）")
            for i in range(len(asks) - 1, -1, -1):
                p_, v_ = asks[i]
                L.append(f"卖{i + 1} {float(p_):>8.2f} {float(v_):>8.0f}")
            L.append("─" * 18)
            for i, (p_, v_) in enumerate(bids):
                L.append(f"买{i + 1} {float(p_):>8.2f} {float(v_):>8.0f}")
            L.append("-" * 18)
            L.append(f"委比 {float(d.get('wei_bi') or 0):+.1f}%  "
                     f"买{float(d.get('bid_vol') or 0):.0f}/"
                     f"卖{float(d.get('ask_vol') or 0):.0f}")
            html_lines = []
            for line in L:
                if line.startswith("【") or line.startswith("盘口"):
                    col = C_TITLE
                elif line.startswith("买"):
                    col = C_UP
                elif line.startswith("卖"):
                    col = C_DOWN
                elif line.startswith("委比"):
                    col = C_UP if "+" in line else C_DOWN
                elif "集合竞价" in line or "竞价撮合" in line:
                    col = C_ACCENT
                else:
                    col = C_AXIS
                html_lines.append(
                    f"<span style='color:{col}'>{_html.escape(line)}</span>")
            self.tb.setHtml("<br>".join(html_lines))


    class DataTablePanel(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(2, 2, 2, 2)
            self.tbl = QtWidgets.QTableWidget(0, 7)
            self.tbl.setHorizontalHeaderLabels(
                ["日期", "开", "高", "低", "收", "涨跌%", "量"])
            self.tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.tbl.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            self.tbl.verticalHeader().setVisible(False)
            self.tbl.horizontalHeader().setStretchLastSection(True)
            lay.addWidget(self.tbl, 1)
            self.foot = QtWidgets.QLabel(
                "当前视野K线（最新在前；缩放/平移/刷新同步）")
            self.foot.setStyleSheet(f"color:{C_AXIS};font-size:11px;")
            lay.addWidget(self.foot)

        def set_view(self, res, view):
            self.tbl.setRowCount(0)
            if not res or not view:
                return
            sg = _sg()
            fmt_vol = getattr(sg, "fmt_vol_cn", lambda v: f"{v:.0f}")
            bars = view.get("bars") or []
            rows = res.get("disp_rows") or []
            off = int(view.get("off") or 0)
            show = []
            for i in range(len(bars) - 1, max(-1, len(bars) - 151), -1):
                b = bars[i]
                dt = str(b.get("date") or "")
                if not dt or dt.endswith("预测"):
                    continue
                show.append((i, b))
            self.tbl.setRowCount(len(show))
            for r_i, (i, b) in enumerate(show):
                dt = str(b.get("date") or "")
                gi = off + i
                pc = rows[gi - 1]["close"] if 0 < gi <= len(rows) else None
                try:
                    chg = (float(b["close"]) / float(pc) - 1) * 100 \
                        if pc else 0.0
                except Exception:
                    chg = 0.0
                try:
                    vals = [dt[5:],
                            f"{float(b['open']):.2f}",
                            f"{float(b['high']):.2f}",
                            f"{float(b['low']):.2f}",
                            f"{float(b['close']):.2f}",
                            f"{chg:+.2f}",
                            str(fmt_vol(b.get("vol") or 0))]
                except Exception:
                    continue
                col = C_UP if chg >= 0 else C_DOWN
                for j, v in enumerate(vals):
                    item = QtWidgets.QTableWidgetItem(v)
                    item.setForeground(QtGui.QColor(col))
                    if j != 0:
                        item.setTextAlignment(
                            QtCore.Qt.AlignmentFlag.AlignRight
                            | QtCore.Qt.AlignmentFlag.AlignVCenter)
                    self.tbl.setItem(r_i, j, item)


    class MiniMinuteChart(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.data = None
            self.setMinimumHeight(84)

        def set_data(self, d):
            self.data = d
            self.update()

        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            W, H = max(80, self.width()), max(50, self.height())
            p.fillRect(0, 0, W, H, QtGui.QColor(C_LOG))
            d = self.data
            rows = (d or {}).get("rows") or []
            if not d or len(rows) < 2:
                p.setPen(QtGui.QColor(C_AXIS))
                p.setFont(QtGui.QFont("Microsoft YaHei", 8))
                p.drawText(8, 18, "暂无分时")
                p.end()
                return
            try:
                prices = [float(r[1]) for r in rows if r and r[1] is not None]
                avgs = d.get("avg") or []
                prev = float(d.get("prev_close") or prices[0])
                L, R, T, B = 6, 6, 15, 4
                mx = max(max(prices), max(avgs) if avgs else prices[0], prev)
                mn = min(min(prices), min(avgs) if avgs else prices[0], prev)
                half = max(mx - prev, prev - mn, prev * 0.004)
                hi, lo = prev + half * 1.08, prev - half * 1.08
                n = len(prices)

                def x(i):
                    return L + i / max(1, n - 1) * (W - L - R)

                def y(v):
                    return T + (hi - v) / max(1e-9, hi - lo) * (H - T - B)
                p.setPen(QtGui.QPen(QtGui.QColor(C_GUIDE), 1,
                                    QtCore.Qt.PenStyle.DashLine))
                p.drawLine(L, int(y(prev)), W - R, int(y(prev)))
                path = QtGui.QPainterPath()
                for i, v in enumerate(prices):
                    pt = QtCore.QPointF(x(i), y(v))
                    if i == 0:
                        path.moveTo(pt)
                    else:
                        path.lineTo(pt)
                p.setPen(QtGui.QPen(QtGui.QColor(C_GHOST), 1))
                p.drawPath(path)
                if avgs:
                    path = QtGui.QPainterPath()
                    started = False
                    for i, v in enumerate(avgs[:n]):
                        if v is None:
                            continue
                        pt = QtCore.QPointF(x(i), y(float(v)))
                        if not started:
                            path.moveTo(pt)
                            started = True
                        else:
                            path.lineTo(pt)
                    p.setPen(QtGui.QPen(QtGui.QColor("#ffd54a"), 1,
                                        QtCore.Qt.PenStyle.DashLine))
                    p.drawPath(path)
                chg = (prices[-1] / prev - 1) * 100 if prev else 0
                p.setPen(QtGui.QColor(C_TITLE))
                p.setFont(QtGui.QFont("Microsoft YaHei", 8,
                                      QtGui.QFont.Weight.Bold))
                p.drawText(L, 11,
                           f"分时 {d.get('day') or ''}  {prices[-1]:.2f} "
                           f"({chg:+.2f}%)")
            except Exception:
                pass
            p.end()


    class AIPanel(QtWidgets.QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            self.agent = None
            self.last_ev = 0
            self._data_res = None
            self._data_gen = 0
            self._minute_data = None
            self._poll_timer = QtCore.QTimer(self)
            self._poll_timer.setInterval(250)
            self._poll_timer.timeout.connect(self._poll)
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(4, 4, 4, 4)
            # 顶部标题/工具行
            head = QtWidgets.QHBoxLayout()
            ttl = QtWidgets.QLabel("AI Agent")
            ttl.setStyleSheet(f"color:{C_ACCENT};font-weight:bold;")
            head.addWidget(ttl)
            head.addStretch(1)
            for text, fn, tip in (
                    ("新对话", self.clear, "清空对话并新建会话"),
                    ("复制", self.copy_output, "复制全部对话"),
                    ("价格", self.show_pricing, "AI 计量价格表/本会话成本")):
                b = QtWidgets.QPushButton(text)
                b.setToolTip(tip)
                b.setStyleSheet("padding:2px 6px;font-size:11px;")
                b.clicked.connect(fn)
                head.addWidget(b)
            lay.addLayout(head)
            # 代码切换行
            crow = QtWidgets.QHBoxLayout()
            crow.addWidget(QtWidgets.QLabel("代码"))
            self.code_edit = QtWidgets.QLineEdit()
            self.code_edit.setPlaceholderText("切换股票代码")
            self.code_edit.returnPressed.connect(self._switch_stock)
            crow.addWidget(self.code_edit, 1)
            b_sw = QtWidgets.QPushButton("切换")
            b_sw.setStyleSheet("padding:2px 6px;font-size:11px;")
            b_sw.clicked.connect(self._switch_stock)
            crow.addWidget(b_sw)
            lay.addLayout(crow)
            # 模型/选项行
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel("模型"))
            self.model_cb = QtWidgets.QComboBox()
            self.model_cb.setEditable(True)
            try:
                sg = _sg()
                vals = list(dict.fromkeys(
                    [sg.AI_MODEL] + list(sg.AI_MODEL_CHOICES)))
                self.model_cb.addItems(vals)
            except Exception:
                pass
            row.addWidget(self.model_cb, 1)
            b_mr = QtWidgets.QPushButton("刷新")
            b_mr.setStyleSheet("padding:2px 6px;font-size:11px;")
            b_mr.clicked.connect(self.refresh_models)
            row.addWidget(b_mr)
            lay.addLayout(row)
            opt = QtWidgets.QHBoxLayout()
            self.chk_think = QtWidgets.QCheckBox("思考")
            self.chk_think.setChecked(True)
            self.effort = QtWidgets.QComboBox()
            self.effort.addItems(["max", "high", "low"])
            self.chk_tools = QtWidgets.QCheckBox("工具")
            self.chk_tools.setChecked(True)
            self.chk_search = QtWidgets.QCheckBox("联网")
            for w in (self.chk_think, self.effort, self.chk_tools,
                      self.chk_search):
                opt.addWidget(w)
            opt.addStretch(1)
            lay.addLayout(opt)
            # 快捷提示
            qrow = QtWidgets.QHBoxLayout()
            for text, fn in (
                    ("ETF成分", self._quick_etf),
                    ("当日分时", lambda: self._quick(
                        "调用当日分时线，分析盘中走势与量价配合。")),
                    ("外部环境", lambda: self._quick(
                        "调用 get_external_env 查看当前外部环境（全球市场、"
                        "黄金原油、美股港股、地缘政治/特朗普最新），"
                        "并分析对A股和当前标的的影响。")),
                    ("开始分析", lambda: self._quick(""))):
                b = QtWidgets.QPushButton(text)
                b.setStyleSheet("padding:2px 4px;font-size:11px;")
                b.clicked.connect(fn)
                qrow.addWidget(b)
            qrow.addStretch(1)
            lay.addLayout(qrow)
            # 数据区：分时小图 / ETF成分表
            self.data_box = QtWidgets.QWidget()
            dlay = QtWidgets.QVBoxLayout(self.data_box)
            dlay.setContentsMargins(0, 2, 0, 2)
            dhead = QtWidgets.QHBoxLayout()
            dlbl = QtWidgets.QLabel("数据")
            dlbl.setStyleSheet(f"color:{C_ACCENT};font-weight:bold;")
            dhead.addWidget(dlbl)
            self.data_info = QtWidgets.QLabel("等待分析...")
            self.data_info.setStyleSheet(f"color:{C_AXIS};font-size:11px;")
            dhead.addWidget(self.data_info, 1)
            b_dr = QtWidgets.QPushButton("刷新")
            b_dr.setStyleSheet("padding:2px 6px;font-size:11px;")
            b_dr.clicked.connect(lambda: self.set_res(self.main.current_res(),
                                                      force=True))
            dhead.addWidget(b_dr)
            dlay.addLayout(dhead)
            self.data_tabs = QtWidgets.QTabWidget()
            self.mini_chart = MiniMinuteChart()
            self.data_tabs.addTab(self.mini_chart, "分时")
            self.etf_wrap = QtWidgets.QWidget()
            ewl = QtWidgets.QVBoxLayout(self.etf_wrap)
            ewl.setContentsMargins(2, 2, 2, 2)
            self.etf_info = QtWidgets.QLabel("非ETF")
            self.etf_info.setStyleSheet(f"color:{C_AXIS};font-size:11px;")
            ewl.addWidget(self.etf_info)
            self.etf_tbl = QtWidgets.QTableWidget(0, 4)
            self.etf_tbl.setHorizontalHeaderLabels(
                ["代码", "名称", "权重", "当日"])
            self.etf_tbl.setMaximumHeight(120)
            self.etf_tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.etf_tbl.verticalHeader().setVisible(False)
            self.etf_tbl.horizontalHeader().setStretchLastSection(True)
            ewl.addWidget(self.etf_tbl)
            self.data_tabs.addTab(self.etf_wrap, "ETF成分")
            dlay.addWidget(self.data_tabs)
            lay.addWidget(self.data_box)
            self.data_box.setMaximumHeight(210)
            self.data_tabs.setMaximumHeight(160)
            # 聊天
            self.chat = QtWidgets.QTextBrowser()
            self.chat.setOpenExternalLinks(False)
            self.chat.setStyleSheet(
                f"QTextBrowser{{background:{C_LOG};color:{C_TITLE};"
                f"border:1px solid {C_BORDER};}}")
            lay.addWidget(self.chat, 1)
            self.status = QtWidgets.QLabel("先分析或切换一只股票")
            self.status.setStyleSheet(f"color:{C_AXIS};font-size:11px;")
            lay.addWidget(self.status)
            inp_row = QtWidgets.QHBoxLayout()
            self.input = QtWidgets.QPlainTextEdit()
            self.input.setMaximumHeight(64)
            self.input.setPlaceholderText(
                "输入问题；空内容发送=开始分析（Ctrl+Enter 发送）")
            self.send_btn = QtWidgets.QPushButton("发送")
            self.send_btn.clicked.connect(self.send)
            inp_row.addWidget(self.input, 1)
            inp_row.addWidget(self.send_btn)
            lay.addLayout(inp_row)
            btns = QtWidgets.QHBoxLayout()
            self.usage_lbl = QtWidgets.QLabel("")
            self.usage_lbl.setStyleSheet(f"color:{C_AXIS};font-size:10px;")
            self.usage_lbl.setWordWrap(True)
            btns.addWidget(self.usage_lbl, 1)
            b_clear = QtWidgets.QPushButton("清空")
            b_clear.setStyleSheet("padding:2px 6px;font-size:11px;")
            b_clear.clicked.connect(self.clear)
            btns.addWidget(b_clear)
            lay.addLayout(btns)
            self.chat.setHtml(
                f"<p style='color:{C_AXIS}'>"
                "先分析或切换一只股票，再开始对话。</p>")
            self._update_data_visible("")

        def set_res(self, res, force=False):
            full = (res or {}).get("full_code") or ""
            try:
                self.code_edit.setText(full)
            except Exception:
                pass
            if not res:
                self.status.setText("先分析或切换一只股票")
                self.chat.setHtml(
                    f"<p style='color:{C_AXIS}'>"
                    "先分析或切换一只股票，再开始对话。</p>")
                return
            self.status.setText("就绪 · 直接发送=开始分析")
            if not force and res is self._data_res and self._data_res is not None:
                return
            self._load_data(res, force)

        def _load_data(self, res, force=False):
            self._data_res = res
            self._data_gen += 1
            gen = self._data_gen
            self._data_gen = gen
            code = res.get("full_code") or ""
            sg = _sg()
            try:
                is_etf = bool(sg._is_etf(code))
            except Exception:
                is_etf = False
            self._update_data_visible(code)
            self.data_info.setText("分时加载中...")
            if is_etf:
                self.etf_info.setText("ETF成分加载中...")
            else:
                self.etf_tbl.setRowCount(0)
                self.etf_info.setText("非ETF")

            def wmin(prog):
                return sg.fetch_minute_lines(code, "1m")

            w = Worker(wmin)
            w.result.connect(lambda d, g=gen: self._minute_done(g, d))
            w.error.connect(lambda e, g=gen: (
                self.mini_chart.set_data(None),
                self.data_info.setText(f"分时加载失败: {str(e)[:40]}")
                if g == self._data_gen else None))
            self.main._keep_worker(w)
            w.start()
            if is_etf:
                def wetf(prog):
                    return sg.etf_constituent_perf(code, 20, refresh=force)
                w2 = Worker(wetf)
                w2.result.connect(lambda out, g=gen: self._etf_done(g, out))
                w2.error.connect(lambda e, g=gen: (
                    self.etf_info.setText(f"ETF成分加载失败: {str(e)[:40]}")
                    if g == self._data_gen else None))
                self.main._keep_worker(w2)
                w2.start()

        def _update_data_visible(self, code):
            try:
                is_etf = bool(_sg()._is_etf(code)) if code else False
            except Exception:
                is_etf = False
            try:
                idx = self.data_tabs.indexOf(self.etf_wrap)
                if is_etf and idx < 0:
                    self.data_tabs.addTab(self.etf_wrap, "ETF成分")
                elif not is_etf and idx >= 0:
                    self.data_tabs.removeTab(idx)
                self.data_tabs.setCurrentIndex(
                    self.data_tabs.indexOf(self.etf_wrap)
                    if is_etf else 0)
            except Exception:
                pass

        def _minute_done(self, gen, d):
            if gen != self._data_gen:
                return
            self._minute_data = d
            self.mini_chart.set_data(d)
            if d:
                self.data_info.setText(
                    f"分时 {d.get('day') or ''} 已加载")

        def _etf_done(self, gen, out):
            if gen != self._data_gen or not out:
                return
            meta, rows = out
            self.etf_info.setText(
                f"{meta.get('name') or ''} · {meta.get('period') or ''} "
                f"{meta.get('date') or ''} · 前{meta.get('shown')}/"
                f"{meta.get('total')} · 加权"
                f"{float(meta.get('weighted_chg') or 0):+.2f}%")
            self.etf_tbl.setRowCount(len(rows))
            for i, r in enumerate(rows):
                vals = [str(r.get("code") or ""), str(r.get("name") or ""),
                        f"{float(r.get('weight') or 0):.2f}",
                        (f"{float(r['chg']):+.2f}%"
                         if r.get("chg") is not None else "-")]
                for j, v in enumerate(vals):
                    self.etf_tbl.setItem(
                        i, j, QtWidgets.QTableWidgetItem(v))
            self.data_info.setText("ETF成分已加载")

        def refresh_models(self):
            self.status.setText("聚合全部接口模型中...")

            def work(prog):
                sg = _sg()
                fn = getattr(sg, "fetch_all_provider_models", None)
                return fn(force=True) if callable(fn) else []

            w = Worker(work)
            w.result.connect(self._models_done)
            w.error.connect(lambda e: self.status.setText(
                f"模型列表失败: {e}"))
            self.main._keep_worker(w)
            w.start()

        def _models_done(self, models):
            sg = _sg()
            vals = list(dict.fromkeys(
                (models or []) + list(sg.AI_MODEL_CHOICES) + [sg.AI_MODEL]))
            cur = self.model_cb.currentText()
            self.model_cb.blockSignals(True)
            self.model_cb.clear()
            self.model_cb.addItems(vals)
            idx = self.model_cb.findText(cur)
            if idx >= 0:
                self.model_cb.setCurrentIndex(idx)
            self.model_cb.blockSignals(False)
            self.status.setText(f"模型列表 {len(vals)} 个（全部接口）")

        def _switch_stock(self):
            txt = self.code_edit.text().strip()
            if not txt:
                return
            try:
                full = _sg().normalize_code(txt)
            except Exception as e:
                self.status.setText(f"代码无效: {e}")
                return
            cur = self.main.current_res() or {}
            if cur.get("full_code") == full:
                self.status.setText("已是当前股票")
                return
            self.agent = None
            self.chat.setHtml(
                f"<p style='color:{C_AXIS}'>AI 会话已切换到 "
                f"{_html.escape(full)}，分析完成后可继续对话。</p>")
            self.status.setText(f"正在分析 {full} ...")
            self.main.open_code(full)

        def _make_agent(self):
            res = self.main.current_res()
            if not res:
                self.chat.append("请先分析一只股票")
                return None
            sg = _sg()
            q = res.get("quote") or {}
            st = res.get("strategy") or {}
            brief = (
                "你是专业A股短线分析师。数据不会一次性全部提供：请先调用工具"
                "获取你需要的行情、指标、预测、样本、市场、筹码、财报、分时与"
                "资讯，再下结论；未取得的数据不要臆测。\n"
                f"当前风险偏好：{sg.CFG.RISK_MODE}\n"
                f"股票：{q.get('name') or ''}({res.get('full_code') or ''}) "
                f"现价{q.get('price','-')} 涨跌{res.get('gap_today','-')}\n"
                f"当前策略：{st.get('label') or '多维评分'}\n"
                "如需图表画线可调用 draw_lines；最终回答前涉及行情/买卖点时"
                "调用 draw_lines 提交结构化画线。")
            full = brief
            try:
                agent = sg.AIAgent(res, brief, full,
                                   on_lines=self._on_lines,
                                   account=None,
                                   on_open=lambda c: self.main.open_code(c),
                                   on_watchlist=lambda: _load_ini_codes())
                agent.set_opts(
                    thinking=self.chk_think.isChecked(),
                    effort=self.effort.currentText(),
                    tools=self.chk_tools.isChecked(),
                    search=self.chk_search.isChecked(),
                    model=self.model_cb.currentText().strip())
                self.agent = agent
                return agent
            except Exception as e:
                self.chat.append(f"初始化 AI 失败: {e}")
                return None

        def _quick(self, text):
            res = self.main.current_res()
            if not res:
                self.status.setText("先分析或切换一只股票")
                return
            self.input.setPlainText(text)
            self.send()

        def _quick_etf(self):
            full = (self.main.current_res() or {}).get("full_code") or ""
            try:
                is_etf = bool(_sg()._is_etf(full))
            except Exception:
                is_etf = False
            if not full or not is_etf:
                self.status.setText("当前不是ETF；先切换ETF代码")
                return
            self._quick("分析当前ETF的成分股，生成统计表并给出结论。")

        def send(self):
            if self.agent is None and not self._make_agent():
                return
            text = self.input.toPlainText().strip()
            self.input.clear()
            self.chat.append(
                f"<p style='color:{C_ACCENT}'><b>你</b> "
                f"{_html.escape(text or '开始分析')}</p>")
            if not self.agent.send(text):
                return
            self.send_btn.setEnabled(False)
            self.status.setText("思考中...")
            self._poll_timer.start()

        def clear(self):
            if self.agent:
                try:
                    self.agent.clear()
                except Exception:
                    pass
                self.agent = None
            self.last_ev = 0
            self.chat.clear()
            self.chat.setHtml(f"<p style='color:{C_AXIS}'>已清空</p>")
            self.usage_lbl.setText("")
            self.status.setText("就绪")

        def _transcript(self):
            agent = self.agent
            msgs = []
            if agent is not None:
                try:
                    msgs = agent.snapshot().get("messages") or []
                except Exception:
                    msgs = []
            if not msgs:
                return self.chat.toPlainText()
            out = []
            for m in msgs:
                role = m.get("role")
                content = (m.get("content") or "").strip()
                if not content:
                    continue
                out.append(("用户" if role == "user" else "AI")
                           + "：\n" + content)
            return "\n\n".join(out)

        def copy_output(self):
            txt = self._transcript()
            if not txt.strip():
                self.main.status_msg("没有可复制的内容")
                return
            QtWidgets.QApplication.clipboard().setText(txt)
            self.main.status_msg("已复制全部对话")

        def copy_last(self):
            last = ""
            if self.agent is not None:
                try:
                    for m in reversed(self.agent.snapshot().get("messages")
                                      or []):
                        if m.get("role") == "assistant" and (
                                m.get("content") or "").strip():
                            last = m["content"].strip()
                            break
                except Exception:
                    last = ""
            txt = last or self._transcript()
            if not txt.strip():
                return
            QtWidgets.QApplication.clipboard().setText(txt)
            self.main.status_msg("已复制最后一条回复")

        def show_pricing(self):
            sg = _sg()
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle("AI 计量价格表（分模型 · 分峰谷）")
            dlg.resize(780, 540)
            lay = QtWidgets.QVBoxLayout(dlg)
            usage = {}
            cur_model = ""
            if self.agent is not None:
                try:
                    usage = self.agent.usage or {}
                    cur_model = self.agent.model or ""
                except Exception:
                    pass
            cur_model = cur_model or getattr(sg, "AI_MODEL", "")
            try:
                info = sg._ai_cost_info(usage, cur_model)
            except Exception:
                info = {}
            lbl = QtWidgets.QLabel(
                f"当前模型 {cur_model} · 价源 {info.get('price_src','')} · "
                f"{'峰时' if info.get('peak') else '谷时/标准'}\n"
                f"本会话：输入 {info.get('prompt_tokens', 0):,}"
                f"（缓存命中 {info.get('cache_hit', 0):,}）/ 输出 "
                f"{info.get('completion_tokens', 0):,} · "
                f"≈ ¥{info.get('cost_cny', 0):.6f} / "
                f"${info.get('cost_usd', 0):.6f}\n"
                f"单价(每百万tokens)：入 {info.get('price_in')} / "
                f"出 {info.get('price_out')} / 缓存 {info.get('price_cache')} "
                f"{info.get('currency','')}")
            lbl.setWordWrap(True)
            lay.addWidget(lbl)
            tbl = QtWidgets.QTableWidget(0, 9)
            tbl.setHorizontalHeaderLabels(
                ["模型/家族", "币种", "输入", "输出", "缓存", "峰时入",
                 "峰时出", "时段", "来源"])
            tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            pt = getattr(sg, "_AI_PRICE_TABLE", {}) or {}
            fam = getattr(sg, "_AI_PRICE_FAMILY", []) or []
            rows_data = list(pt.items()) + [(f"*{pat}* (家族参考)", v)
                                             for pat, v in fam]
            tbl.setRowCount(len(rows_data))
            for i, (k, v) in enumerate(rows_data):
                vals = [str(k), str(v.get("cur", "")), str(v.get("in", "")),
                        str(v.get("out", "")), str(v.get("cache", "")),
                        str(v.get("peak_in", "—")),
                        str(v.get("peak_out", "—")),
                        "峰谷" if v.get("band") == "peak_valley" else "标准",
                        str(v.get("src", ""))]
                for j, val in enumerate(vals):
                    tbl.setItem(i, j, QtWidgets.QTableWidgetItem(val))
            tbl.horizontalHeader().setStretchLastSection(True)
            lay.addWidget(tbl, 1)
            ok = QtWidgets.QPushButton("关闭")
            ok.clicked.connect(dlg.accept)
            lay.addWidget(ok, 0, QtCore.Qt.AlignmentFlag.AlignRight)
            dlg.exec()

        def _on_lines(self, data):
            try:
                res = self.main.current_res()
                if not res:
                    return
                rows = res.get("disp_rows") or []
                if not rows:
                    return
                his = [b["high"] for b in rows[-60:] if b.get("high")]
                los = [b["low"] for b in rows[-60:] if b.get("low")]
                if not his or not los:
                    return
                sg = _sg()
                lv, sg_, nt, zn = sg.parse_ai_lines_obj(
                    data, min(los) * 0.7, max(his) * 1.3)
                if lv or sg_ or nt or zn:
                    res["ai_lines"] = {"levels": lv, "segs": sg_,
                                       "notes": nt, "zones": zn}
                    p = self.main.current_pane()
                    if p:
                        p.chart._cache_key = None
                        p.chart.update()
                        self.main.panel_pred.set_res(res)
            except Exception:
                pass

        def _poll(self):
            agent = self.agent
            if agent is None:
                self._poll_timer.stop()
                return
            try:
                events = agent.poll(self.last_ev)
            except Exception:
                events = []
            for ev in events:
                self.last_ev = max(self.last_ev, ev.get("id") or 0)
                self._event(ev)
            try:
                busy = bool(agent.busy)
            except Exception:
                busy = False
            if not busy:
                self._poll_timer.setInterval(800)
                self.send_btn.setEnabled(True)
            else:
                self._poll_timer.setInterval(250)

        def _event(self, ev):
            typ = ev.get("type")
            d = ev.get("data") or {}
            if typ == "status":
                self.status.setText(d.get("text") or "")
            elif typ == "reasoning":
                txt = d.get("text") if isinstance(d, dict) else str(d)
                if txt:
                    self.chat.append(
                        "<details><summary style='color:"
                        + C_AXIS + "'>思考</summary>"
                        "<pre style='white-space:pre-wrap;color:"
                        + C_AXIS + "'>"
                        + _html.escape(str(txt)[:4000]) + "</pre></details>")
            elif typ == "tool":
                self.chat.append(
                    f"<span style='color:{C_ORANGE}'>· "
                    f"{_html.escape(str(d.get('name')))}</span>")
            elif typ == "tool_done":
                self.chat.append(
                    f"<span style='color:{C_DOWN}'>· "
                    f"{_html.escape(str(d.get('name')))} ✓</span>")
            elif typ == "table":
                cols = d.get("columns") or []
                rows = d.get("rows") or []
                title = d.get("title") or "统计表"
                head = _html.escape(str(title))
                html = (f"<p style='color:{C_ACCENT}'>"
                        f"<b>{head}</b></p>"
                        "<table border=1 cellspacing=0 cellpadding=2>")
                html += "<tr>" + "".join(
                    f"<th>{_html.escape(str(c))}</th>" for c in cols) + "</tr>"
                for r in rows[:200]:
                    html += "<tr>" + "".join(
                        f"<td>{_html.escape(str(x))}</td>" for x in r) + "</tr>"
                html += "</table>"
                self.chat.append(html)
            elif typ == "assistant":
                content = str(d.get("content") or "")
                content = _html.escape(content).replace("\n", "<br>")
                self.chat.append(
                    f"<p style='color:{C_TITLE}'><b>AI</b><br>"
                    f"{content}</p>")
                self.main.ai_text = str(d.get("content") or "")
                res = self.main.current_res()
                if res:
                    self.main.panel_pred.set_res(res)
                self.status.setText("完成")
            elif typ == "usage":
                u = d
                self.usage_lbl.setText(
                    f"输入 {u.get('prompt_tokens',0):,}（命中 "
                    f"{u.get('cache_hit',0):,} / 未命中 "
                    f"{u.get('cache_miss',0):,}） 输出 "
                    f"{u.get('completion_tokens',0):,} · 缓存 "
                    f"{u.get('cache_rate',0):.1f}% · "
                    f"${u.get('cost_usd',0):.6f} / "
                    f"¥{u.get('cost_cny',0):.6f} · 联网 "
                    f"{u.get('search_calls',0)} 次")
            elif typ == "error":
                self.chat.append(
                    f"<p style='color:{C_UP}'>[失败] "
                    f"{_html.escape(str(d.get('text') or ''))}</p>")
                self.status.setText("失败")
                self.send_btn.setEnabled(True)
            elif typ == "done":
                self.status.setText("就绪")
                self.send_btn.setEnabled(True)
            elif typ == "cleared":
                self.chat.setHtml(
                    f"<p style='color:{C_AXIS}'>已清空</p>")
                self.status.setText("就绪")


    class SettingsDialog(QtWidgets.QDialog):
        def __init__(self, main):
            super().__init__(main)
            self.main = main
            self.setWindowTitle("设置")
            self.resize(880, 680)
            lay = QtWidgets.QVBoxLayout(self)
            split = QtWidgets.QHBoxLayout()
            lay.addLayout(split, 1)
            self.nav = QtWidgets.QListWidget()
            self.nav.setMaximumWidth(120)
            self.stack = QtWidgets.QStackedWidget()
            split.addWidget(self.nav)
            split.addWidget(self.stack, 1)
            self._build_ui_page()
            self._build_pred_page()
            self._build_trade_page()
            self._build_studio_page()
            self._build_ind_page()
            self._build_pick_page()
            self._build_ai_page()
            self._build_data_page()
            self._build_about_page()
            self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
            self.nav.setCurrentRow(0)
            btns = QtWidgets.QHBoxLayout()
            btns.addStretch(1)
            b_save = QtWidgets.QPushButton("保存")
            b_save.clicked.connect(self.save)
            b_cancel = QtWidgets.QPushButton("取消")
            b_cancel.clicked.connect(self.reject)
            btns.addWidget(b_save)
            btns.addWidget(b_cancel)
            lay.addLayout(btns)

        def _page(self, title, form_layout=None):
            w = QtWidgets.QWidget()
            f = QtWidgets.QFormLayout(w)
            w.setLayout(f)
            self.nav.addItem(title)
            self.stack.addWidget(w)
            return f

        def _build_ui_page(self):
            cp = _read_ini()
            f = self._page("外观")
            old = _sg()
            self.theme_cb = QtWidgets.QComboBox()
            self.theme_cb.addItems(["dark", "light", "contrast"])
            self.theme_cb.setCurrentText(
                cp.get("ui", "theme", fallback="dark"))
            self.updown_cb = QtWidgets.QComboBox()
            self.updown_cb.addItems(["red_up", "green_up"])
            self.updown_cb.setCurrentText(
                cp.get("ui", "updown", fallback="red_up"))
            self.renderer_cb = QtWidgets.QComboBox()
            self.renderer_cb.addItems(["Tkinter 兼容", "PySide6"])
            self.renderer_cb.setCurrentIndex(
                1 if cp.get("ui", "renderer", fallback="tk").lower()
                in ("pyside6", "qt", "pyside") else 0)
            f.addRow("界面主题（Tk模式）", self.theme_cb)
            f.addRow("涨跌配色（Tk模式）", self.updown_cb)
            f.addRow("渲染模式（重启生效）", self.renderer_cb)
            tip = QtWidgets.QLabel(
                "Qt 配色跟随旧版主题/涨跌方向/自定义 MA·BOLL 色（重启生效）；"
                "切换 Tkinter 兼容可完整使用旧主题/插件。")
            tip.setStyleSheet(f"color:{C_AXIS};")
            f.addRow(tip)

        def _build_pred_page(self):
            cp = _read_ini()
            f = self._page("预测参数")
            sg = _sg()
            self.risk_cb = QtWidgets.QComboBox()
            self.risk_cb.addItems(["保守", "稳健", "激进", "auto"])
            self.risk_cb.setCurrentText(
                cp.get("predict", "risk_mode", fallback="稳健"))
            self.ablation_cb = QtWidgets.QComboBox()
            self.ablation_cb.addItems(["三档推荐", "全部组合", "自动选择"])
            _av = cp.get("predict", "ablation_view", fallback="three")
            self.ablation_cb.setCurrentText(
                {"all": "全部组合", "auto": "自动选择"}.get(_av, "三档推荐"))
            self.chk_local_abl = QtWidgets.QCheckBox("允许本地消融（默认关=用 quant）")
            self.chk_local_abl.setChecked(
                cp.get("predict", "local_ablation", fallback="0") == "1")
            self.chk_sync = QtWidgets.QCheckBox("启动自动同步 quant 消融")
            self.chk_sync.setChecked(
                cp.get("predict", "ablation_sync", fallback="1") == "1")
            self.chk_sm701 = QtWidgets.QCheckBox("接入 sm701 外接算法")
            self.chk_sm701.setChecked(
                cp.get("predict", "sm701_ext", fallback="1") == "1")
            self.chk_analog = QtWidgets.QCheckBox("异动·全市场相似覆盖")
            self.chk_analog.setChecked(
                cp.get("predict", "analog_override", fallback="1") == "1")
            for lbl, w in (("风险偏好", self.risk_cb),
                           ("消融策略选择", self.ablation_cb),
                           ("", self.chk_local_abl), ("", self.chk_sync),
                           ("", self.chk_sm701), ("", self.chk_analog)):
                f.addRow(lbl, w)
            # 预测算法/样本参数（与 Tk [predict] 字段一致）
            self.pred_edits = {}
            cfg = getattr(sg, "CFG", None)
            field_defs = (
                ("W_WINDOW", "形态匹配窗口(日)", 5, 30, True),
                ("TOPK", "最终样本数", 3, 30, True),
                ("CANDIDATE_TOPK", "候选样本数", 10, 100, True),
                ("TIME_DECAY_DAYS", "时间衰减起始(天)", 0, 1095, True),
                ("DYN_LV_STRENGTH", "动态权重强度(0-1)", 0.0, 1.0, False),
                ("WEEKLY_N", "周线回看(周)", 2, 8, True),
                ("STRUCT_W", "K线结构权重", 0.0, 3.0, False),
                ("VOLA_W", "波动率权重", 0.0, 3.0, False),
                ("RSI_W", "RSI权重", 0.0, 3.0, False),
                ("VOLCHG_W", "量变权重", 0.0, 3.0, False),
                ("WEEKLY_W", "周线环境权重", 0.0, 3.0, False),
                ("MAX_FETCH_BARS", "最大拉取样本量", 100, 3000, True),
            )
            for attr, label, lo, hi, is_int in field_defs:
                ed = QtWidgets.QLineEdit()
                try:
                    val = cp.get("predict", attr.lower(),
                                 fallback=str(getattr(cfg, attr)))
                except Exception:
                    val = str(lo)
                ed.setText(val)
                ed.setFixedWidth(110)
                self.pred_edits[attr] = (ed, lo, hi, is_int)
                f.addRow(label, ed)
            self.sellcd_edits = {}
            for m in ("保守", "稳健", "激进"):
                ed = QtWidgets.QLineEdit()
                try:
                    dflt = cfgrp = (getattr(cfg, "RISK_PARAMS", {}) or {}).get(m) or {}
                    v0 = cp.get("predict", f"sell_cooldown_{m}",
                                fallback=str(dflt.get(
                                    "sell_cooldown", dflt.get("cooldown", 5))))
                except Exception:
                    v0 = "5"
                ed.setText(str(v0))
                ed.setFixedWidth(110)
                self.sellcd_edits[m] = ed
                f.addRow(f"SELL冷却·{m}(天)", ed)
            note = QtWidgets.QLabel(
                "说明：保守=严进紧出 稳健=严进缓出 激进=宽进宽出；"
                "预测仅历史统计，不构成投资建议。")
            note.setWordWrap(True)
            note.setStyleSheet(f"color:{C_AXIS};font-size:11px;")
            f.addRow(note)

        def _build_trade_page(self):
            cp = _read_ini()
            sg = _sg()
            cfg = getattr(sg, "CFG", None)
            w = QtWidgets.QWidget()
            lay = QtWidgets.QVBoxLayout(w)
            self.nav.addItem("交易/融资")
            self.stack.addWidget(w)
            info = QtWidgets.QLabel(
                "分市场交易/融资（回测与交易记录共用）；融资关闭时杠杆按 1 倍。"
                "自适应=quant 置信度杠杆；加密可启用 MA60 趋势闸门与回撤平仓。")
            info.setWordWrap(True)
            info.setStyleSheet(f"color:{C_AXIS};")
            lay.addWidget(info)
            grid = QtWidgets.QGridLayout()
            for c, head in enumerate(("市场", "融资", "做空", "杠杆", "自适应",
                                      "置信低", "置信高")):
                lb = QtWidgets.QLabel(head)
                lb.setStyleSheet("font-weight:bold;")
                grid.addWidget(lb, 0, c)
            self.trade_rows = {}
            for r, (mk, label) in enumerate(
                    (("cn", "A股"), ("hk", "港股"), ("us", "美股"),
                     ("futures", "期货"), ("crypto", "加密")), 1):
                def _b(attr, key, dflt=False):
                    b = QtWidgets.QCheckBox()
                    try:
                        b.setChecked(bool(
                            (getattr(cfg, attr, {}) or {}).get(key, dflt)))
                    except Exception:
                        pass
                    return b
                fin = _b("TRADE_FINANCE", mk, False)
                short = _b("TRADE_SHORT", mk, False)
                adp = _b("TRADE_ADAPTIVE", mk, False)
                def _e(attr, key, default, is_bool=False):
                    ed = QtWidgets.QLineEdit()
                    try:
                        v = (getattr(cfg, attr, {}) or {}).get(key, default)
                    except Exception:
                        v = default
                    ed.setText(f"{float(v):g}")
                    ed.setFixedWidth(62)
                    return ed
                lev = _e("TRADE_LEVERAGE", mk, 1.0)
                clo = _e("TRADE_CONF_LOW", mk, 0.55)
                chi = _e("TRADE_CONF_HIGH", mk, 0.60)
                grid.addWidget(QtWidgets.QLabel(label), r, 0)
                grid.addWidget(fin, r, 1)
                grid.addWidget(short, r, 2)
                grid.addWidget(lev, r, 3)
                grid.addWidget(adp, r, 4)
                grid.addWidget(clo, r, 5)
                grid.addWidget(chi, r, 6)
                self.trade_rows[mk] = (fin, short, lev, adp, clo, chi)
            lay.addLayout(grid)
            self.chk_trend_crypto = QtWidgets.QCheckBox(
                "加密信号启用 MA60 趋势闸门（BUY 需站上 MA60；开空需跌破 MA60；平仓不受限）")
            try:
                self.chk_trend_crypto.setChecked(bool(
                    (getattr(cfg, "TRADE_TREND", {}) or {}).get("crypto", True)))
            except Exception:
                pass
            lay.addWidget(self.chk_trend_crypto)
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel("加密回撤平仓%"))
            self.ed_maxdd_crypto = QtWidgets.QLineEdit(
                f"{float(getattr(cfg, 'TRADE_MAXDD_CRYPTO', 50.0) or 0):g}")
            self.ed_maxdd_crypto.setFixedWidth(70)
            row.addWidget(self.ed_maxdd_crypto)
            row.addWidget(QtWidgets.QLabel(
                "0=关闭；仅 crypto；权益从峰值回撤达到此值平仓并停止开仓"))
            row.addStretch(1)
            lay.addLayout(row)
            note = QtWidgets.QLabel(
                "v7.5.8 逐笔=价格收益×实际杠杆，含 0.5% 维持保证金爆仓"
                "（净值重置为1并标注）；回撤平仓仅加密；"
                "未计融资利息/融券费、跳空穿价与资金费率；杠杆上限 20 倍。")
            note.setWordWrap(True)
            note.setStyleSheet(f"color:{C_AXIS};font-size:11px;")
            lay.addWidget(note)
            lay.addStretch(1)

        def _build_studio_page(self):
            cp = _read_ini()
            sg = _sg()
            cfg = getattr(sg, "CFG", None)
            w = QtWidgets.QWidget()
            lay = QtWidgets.QVBoxLayout(w)
            self.nav.addItem("外部策略")
            self.stack.addWidget(w)
            info = QtWidgets.QLabel(
                "股票策略工坊外部策略与 sm70x 外接算法（sm701 信号 / "
                "sm702 止损否决）。外部策略固定规则，参数在此调整；"
                "模型/数据在仓库外只读接入。")
            info.setWordWrap(True)
            info.setStyleSheet(f"color:{C_AXIS};")
            lay.addWidget(info)
            form = QtWidgets.QFormLayout()
            lay.addLayout(form)
            self.studio_stop = QtWidgets.QLineEdit(
                f"{float(getattr(cfg, 'STUDIO_STOP_LOSS', 5.0) or 0):g}")
            self.studio_take = QtWidgets.QLineEdit(
                f"{float(getattr(cfg, 'STUDIO_TAKE_PROFIT', 0.0) or 0):g}")
            self.studio_hold = QtWidgets.QLineEdit(
                str(int(getattr(cfg, 'STUDIO_MAX_HOLD', 0) or 0)))
            for lab, ed in (("止损 %（0=不启用）", self.studio_stop),
                            ("止盈 %（0=不启用）", self.studio_take),
                            ("最长持有(天)（0=不启用）", self.studio_hold)):
                ed.setFixedWidth(120)
                form.addRow(lab, ed)
            self.chk_sm701_abl = QtWidgets.QCheckBox(
                "sm701 参加 A股单股消融候选（关闭=仅多市场直出）")
            try:
                self.chk_sm701_abl.setChecked(bool(
                    getattr(cfg, "SM701_JOIN_ABLATION", False)))
            except Exception:
                pass
            form.addRow("", self.chk_sm701_abl)
            self.sm701_buy = QtWidgets.QLineEdit(
                f"{float(getattr(cfg, 'SM701_SIG_BUY', 0.55) or 0.55):g}")
            self.sm701_sell = QtWidgets.QLineEdit(
                f"{float(getattr(cfg, 'SM701_SIG_SELL', 0.45) or 0.45):g}")
            form.addRow("sm701 买阈（0.50~0.99）", self.sm701_buy)
            form.addRow("sm701 卖阈（0.01~0.50）", self.sm701_sell)
            self.chk_sm702 = QtWidgets.QCheckBox(
                "sm702 加密止损/否决（BUY 遇 top-q 止损概率则否决；无模型时自动跳过）")
            try:
                self.chk_sm702.setChecked(bool(
                    getattr(cfg, "SM702_ON", False)))
            except Exception:
                pass
            form.addRow("", self.chk_sm702)
            self.sm702_edits = {}
            for key, lab, attr, dflt in (
                    ("q", "sm702 top-q（0.01~0.99）", "SM702_Q", 0.1),
                    ("persist", "sm702 连续日（1~10）", "SM702_PERSIST", 2),
                    ("scale", "sm702 倍数斜率", "SM702_MULT_SCALE", 1.0),
                    ("max", "sm702 倍数上限（0~20）", "SM702_MULT_MAX", 3.0),
                    ("min_rate", "sm702 最低胜率（0.50~0.99）",
                     "SM702_MIN_RATE", 0.55)):
                ed = QtWidgets.QLineEdit(
                    f"{float(getattr(cfg, attr, dflt) or dflt):g}")
                ed.setFixedWidth(120)
                self.sm702_edits[key] = ed
                form.addRow(lab, ed)
            self.sm701_dir = QtWidgets.QLineEdit(
                cp.get("predict", "sm701_dir", fallback=""))
            self.sm702_dir = QtWidgets.QLineEdit(
                cp.get("predict", "sm702_dir", fallback=""))
            self.sm701_dir.setPlaceholderText("留空=自动探测桌面 sm70*")
            self.sm702_dir.setPlaceholderText("留空=自动探测桌面 sm70*")
            form.addRow("sm701 模型目录", self.sm701_dir)
            form.addRow("sm702 模型目录", self.sm702_dir)
            lay.addStretch(1)

        def _build_pick_page(self):
            cp = _read_ini()
            f = self._page("荐股")
            self.chk_ai_tier = QtWidgets.QCheckBox(
                "荐股时由AI在稳健/均衡/激进内选一档（按下方偏好锚定）")
            self.chk_ai_tier.setChecked(
                cp.get("picks", "ai_auto_tier", fallback="0") == "1")
            f.addRow("AI自动选档", self.chk_ai_tier)
            self.pick_pref = QtWidgets.QComboBox()
            self.pick_pref.addItems(["稳健", "均衡", "激进"])
            self.pick_pref.setCurrentText(
                cp.get("picks", "risk_pref", fallback="稳健"))
            f.addRow("荐股偏好", self.pick_pref)
            self.pick_uni = QtWidgets.QComboBox()
            self.pick_uni.addItems(["all", "main", "etf", "all_etf"])
            self.pick_uni.setCurrentText(
                cp.get("picks", "universe", fallback="all"))
            f.addRow("荐股股票池（all/main/etf/all_etf）", self.pick_uni)
            self.chk_exclude_loss = QtWidgets.QCheckBox("过滤亏损股（默认开）")
            self.chk_exclude_loss.setChecked(
                cp.get("picks", "exclude_loss", fallback="1") != "0")
            f.addRow("", self.chk_exclude_loss)
            try:
                with _sg().db_conn() as conn:
                    inds = [r[0] for r in conn.execute(
                        "select distinct industry from stocks where industry "
                        "is not null and industry<>'' order by industry")]
            except Exception:
                inds = []
            self.pick_ind_list = QtWidgets.QListWidget()
            self.pick_ind_list.setSelectionMode(
                QtWidgets.QAbstractItemView.SelectionMode.MultiSelection)
            cur_inds = set(filter(None, (
                cp.get("picks", "industries", fallback="") or "").split(",")))
            for nm in inds:
                it = QtWidgets.QListWidgetItem(nm)
                self.pick_ind_list.addItem(it)
                if nm in cur_inds:
                    it.setSelected(True)
            self.pick_ind_list.setMaximumHeight(140)
            f.addRow("允许行业（不选=全部允许）", self.pick_ind_list)
            self.pick_boards = {}
            bw = QtWidgets.QWidget()
            bl = QtWidgets.QHBoxLayout(bw)
            bl.setContentsMargins(0, 0, 0, 0)
            cur_b = set(filter(None, (
                cp.get("picks", "boards", fallback="") or "").split(",")))
            for b in ("主板", "创业板", "科创板", "ETF"):
                c = QtWidgets.QCheckBox(b)
                c.setChecked(not cur_b or b in cur_b)
                self.pick_boards[b] = c
                bl.addWidget(c)
            bl.addStretch(1)
            f.addRow("允许板块（不勾选=全部允许）", bw)

        def _build_ind_page(self):
            f = self._page("指标参数")
            sg = _sg()
            self.ind_spins = {}
            for key in sg.IND_DEFAULTS:
                lo, hi = sg.IND_RANGES[key]
                sp = QtWidgets.QDoubleSpinBox() if key == "BOLL_K" \
                    else QtWidgets.QSpinBox()
                sp.setRange(lo, hi)
                if key == "BOLL_K":
                    sp.setSingleStep(0.1)
                    sp.setDecimals(2)
                try:
                    sp.setValue(sg.INDP(key))
                except Exception:
                    sp.setValue(sg.IND_DEFAULTS[key])
                self.ind_spins[key] = sp
                f.addRow(key, sp)

        def _build_ai_page(self):
            cp = _read_ini()
            f = self._page("AI 接口")
            self.ai_model = QtWidgets.QLineEdit(
                cp.get("deepseek", "model", fallback=""))
            self.ai_base = QtWidgets.QLineEdit(
                cp.get("deepseek", "base_url", fallback=""))
            self.ai_key = QtWidgets.QLineEdit(
                cp.get("deepseek", "api_key", fallback=""))
            self.ai_key.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
            self.ai_think = QtWidgets.QCheckBox("深度思考")
            self.ai_think.setChecked(
                cp.get("deepseek", "thinking", fallback="1") != "0")
            self.ai_effort = QtWidgets.QComboBox()
            self.ai_effort.addItems(["max", "high", "low"])
            self.ai_effort.setCurrentText(
                cp.get("deepseek", "reasoning_effort", fallback="max"))
            self.ai_tools = QtWidgets.QCheckBox("工具取数")
            self.ai_tools.setChecked(
                cp.get("deepseek", "tools", fallback="1") != "0")
            self.ai_search = QtWidgets.QCheckBox("联网检索")
            self.ai_search.setChecked(
                cp.get("deepseek", "web_search", fallback="1") != "0")
            for lbl, w in (("模型", self.ai_model), ("接口地址", self.ai_base),
                           ("API Key", self.ai_key), ("", self.ai_think),
                           ("思考强度", self.ai_effort), ("", self.ai_tools),
                           ("", self.ai_search)):
                f.addRow(lbl, w)

        def _build_data_page(self):
            cp = _read_ini()
            f = self._page("数据源")
            self.fy_key = QtWidgets.QLineEdit(
                cp.get("data", "fuyao_api_key", fallback=""))
            self.fy_key.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
            self.fy_base = QtWidgets.QLineEdit(
                cp.get("data", "fuyao_base_url", fallback=""))
            self.dskey = QtWidgets.QLineEdit(
                cp.get("deepseek", "api_key", fallback=""))
            f.addRow("Fuyao API Key", self.fy_key)
            f.addRow("Fuyao Base URL", self.fy_base)
            tip = QtWidgets.QLabel(
                "留空 Key 表示不启用；也支持环境变量 FUYAO_API_KEY。")
            tip.setStyleSheet(f"color:{C_AXIS};")
            f.addRow(tip)

        def _build_about_page(self):
            f = self._page("关于")
            tb = QtWidgets.QTextBrowser()
            tb.setOpenExternalLinks(False)
            tb.setMinimumHeight(230)
            tb.setHtml(_about_info_html())
            f.addRow(tb)
            series, pm = _sm_brand_pixmap(460)
            if series:
                lbl = QtWidgets.QLabel(
                    "外接算法：" + " / ".join(series) + "（已连接）")
                lbl.setStyleSheet(f"color:{C_ACCENT};font-weight:bold;")
                f.addRow(lbl)
                if pm is not None:
                    self._sm_logo_pix = pm
                    cap = QtWidgets.QLabel("Powered by")
                    f.addRow(cap)
                    img = QtWidgets.QLabel()
                    img.setPixmap(pm)
                    img.setStyleSheet("background:#000000;")
                    f.addRow(img)

        def save(self):
            cp = _read_ini()
            for sec in ("ui", "predict", "inds", "deepseek", "data"):
                if not cp.has_section(sec):
                    cp.add_section(sec)
            cp.set("ui", "theme", self.theme_cb.currentText())
            cp.set("ui", "updown", self.updown_cb.currentText())
            cp.set("ui", "renderer",
                   "pyside6" if self.renderer_cb.currentIndex() == 1 else "tk")
            cp.set("predict", "risk_mode", self.risk_cb.currentText())
            cp.set("predict", "ablation_view",
                   {"三档推荐": "three", "全部组合": "all",
                    "自动选择": "auto"}[self.ablation_cb.currentText()])
            cp.set("predict", "local_ablation",
                   "1" if self.chk_local_abl.isChecked() else "0")
            cp.set("predict", "ablation_sync",
                   "1" if self.chk_sync.isChecked() else "0")
            cp.set("predict", "sm701_ext",
                   "1" if self.chk_sm701.isChecked() else "0")
            cp.set("predict", "analog_override",
                   "1" if self.chk_analog.isChecked() else "0")
            for sec in ("trade", "studio", "picks"):
                if not cp.has_section(sec):
                    cp.add_section(sec)
            sg0 = _sg()
            cfg = getattr(sg0, "CFG", None)
            # 预测算法/样本参数
            for attr, (ed, lo, hi, is_int) in self.pred_edits.items():
                try:
                    v = float(ed.text().strip())
                    v = max(lo, min(hi, v))
                    if is_int:
                        v = int(v)
                except Exception:
                    v = cfg.W_WINDOW if attr == "W_WINDOW" else lo
                try:
                    setattr(cfg, attr, v)
                    if attr == "W_WINDOW":
                        sg0.W_WINDOW = v
                    if attr == "TOPK":
                        sg0.TOPK = v
                except Exception:
                    pass
                cp.set("predict", attr.lower(),
                       str(v) if is_int else f"{v:g}")
            try:
                if getattr(cfg, "CANDIDATE_TOPK", 0) < getattr(cfg, "TOPK", 0):
                    cfg.CANDIDATE_TOPK = cfg.TOPK
                    cp.set("predict", "candidate_topk", str(cfg.TOPK))
            except Exception:
                pass
            for m, ed in self.sellcd_edits.items():
                try:
                    v = max(0, min(30, int(float(ed.text().strip()))))
                except Exception:
                    v = 5
                cp.set("predict", f"sell_cooldown_{m}", str(v))
                try:
                    cfg.RISK_PARAMS[m]["sell_cooldown"] = v
                except Exception:
                    pass
            # 交易/融资
            for mk, (fin, short, lev, adp, clo, chi) in self.trade_rows.items():
                try:
                    lv = max(1.0, min(20.0, float(lev.text().strip())))
                except Exception:
                    lv = 1.0
                try:
                    cl = max(0.05, min(0.95, float(clo.text().strip())))
                except Exception:
                    cl = 0.55
                try:
                    ch = max(0.05, min(0.95, float(chi.text().strip())))
                except Exception:
                    ch = 0.60
                ch = max(cl + 0.01, ch)
                try:
                    cfg.TRADE_FINANCE[mk] = fin.isChecked()
                    cfg.TRADE_SHORT[mk] = short.isChecked()
                    cfg.TRADE_LEVERAGE[mk] = lv
                    cfg.TRADE_ADAPTIVE[mk] = adp.isChecked()
                    cfg.TRADE_CONF_LOW[mk] = cl
                    cfg.TRADE_CONF_HIGH[mk] = ch
                except Exception:
                    pass
                cp.set("trade", f"finance_{mk}",
                       "1" if fin.isChecked() else "0")
                cp.set("trade", f"short_{mk}",
                       "1" if short.isChecked() else "0")
                cp.set("trade", f"leverage_{mk}", f"{lv:g}")
                cp.set("trade", f"adaptive_{mk}",
                       "1" if adp.isChecked() else "0")
                cp.set("trade", f"conf_lo_{mk}", f"{cl:g}")
                cp.set("trade", f"conf_hi_{mk}", f"{ch:g}")
            try:
                cfg.TRADE_TREND["crypto"] = self.chk_trend_crypto.isChecked()
            except Exception:
                pass
            cp.set("trade", "trend_crypto",
                   "1" if self.chk_trend_crypto.isChecked() else "0")
            try:
                dd = max(0.0, min(95.0, float(
                    self.ed_maxdd_crypto.text().strip())))
            except Exception:
                dd = 50.0
            try:
                cfg.TRADE_MAXDD_CRYPTO = dd
            except Exception:
                pass
            cp.set("trade", "maxdd_crypto", f"{dd:g}")
            # 外部策略 / sm70x
            def _fl(ed, dflt, lo, hi):
                try:
                    return max(lo, min(hi, float(ed.text().strip())))
                except Exception:
                    return dflt
            sl = _fl(self.studio_stop, 5.0, 0.0, 50.0)
            tp = _fl(self.studio_take, 0.0, 0.0, 200.0)
            mh = int(_fl(self.studio_hold, 0.0, 0.0, 250.0))
            try:
                cfg.STUDIO_STOP_LOSS = sl
                cfg.STUDIO_TAKE_PROFIT = tp
                cfg.STUDIO_MAX_HOLD = mh
            except Exception:
                pass
            cp.set("studio", "stop_loss_pct", f"{sl:g}")
            cp.set("studio", "take_profit_pct", f"{tp:g}")
            cp.set("studio", "max_hold_days", str(mh))
            try:
                cfg.SM701_JOIN_ABLATION = self.chk_sm701_abl.isChecked()
                cfg.SM701_SIG_BUY = _fl(self.sm701_buy, 0.55, 0.50, 0.99)
                cfg.SM701_SIG_SELL = min(
                    cfg.SM701_SIG_BUY - 0.01,
                    _fl(self.sm701_sell, 0.45, 0.01, 0.50))
                cfg.SM702_ON = self.chk_sm702.isChecked()
                cfg.SM702_Q = _fl(self.sm702_edits["q"], 0.1, 0.01, 0.99)
                cfg.SM702_PERSIST = int(_fl(self.sm702_edits["persist"],
                                            2, 1, 10))
                cfg.SM702_MULT_SCALE = _fl(self.sm702_edits["scale"],
                                           1.0, 0.0, 100.0)
                cfg.SM702_MULT_MAX = _fl(self.sm702_edits["max"],
                                         3.0, 0.0, 20.0)
                cfg.SM702_MIN_RATE = _fl(self.sm702_edits["min_rate"],
                                         0.55, 0.50, 0.99)
                cfg.SM701_DIR = self.sm701_dir.text().strip()
                cfg.SM702_DIR = self.sm702_dir.text().strip()
            except Exception:
                pass
            cp.set("predict", "sm701_ablation",
                   "1" if self.chk_sm701_abl.isChecked() else "0")
            cp.set("predict", "sm701_buy", f"{_fl(self.sm701_buy, 0.55, 0.50, 0.99):g}")
            cp.set("predict", "sm701_sell", f"{_fl(self.sm701_sell, 0.45, 0.01, 0.50):g}")
            cp.set("predict", "sm702_ext",
                   "1" if self.chk_sm702.isChecked() else "0")
            cp.set("predict", "sm702_q", f"{_fl(self.sm702_edits['q'], 0.1, 0.01, 0.99):g}")
            cp.set("predict", "sm702_persist", str(int(_fl(self.sm702_edits["persist"], 2, 1, 10))))
            cp.set("predict", "sm702_mult_scale", f"{_fl(self.sm702_edits['scale'], 1.0, 0.0, 100.0):g}")
            cp.set("predict", "sm702_mult_max", f"{_fl(self.sm702_edits['max'], 3.0, 0.0, 20.0):g}")
            cp.set("predict", "sm702_min_rate", f"{_fl(self.sm702_edits['min_rate'], 0.55, 0.50, 0.99):g}")
            cp.set("predict", "sm701_dir", self.sm701_dir.text().strip())
            cp.set("predict", "sm702_dir", self.sm702_dir.text().strip())
            # 荐股权限
            cp.set("picks", "ai_auto_tier",
                   "1" if self.chk_ai_tier.isChecked() else "0")
            cp.set("picks", "risk_pref", self.pick_pref.currentText())
            cp.set("picks", "universe", self.pick_uni.currentText())
            cp.set("picks", "exclude_loss",
                   "1" if self.chk_exclude_loss.isChecked() else "0")
            sel_inds = [self.pick_ind_list.item(i).text()
                        for i in range(self.pick_ind_list.count())
                        if self.pick_ind_list.item(i).isSelected()]
            if len(sel_inds) == self.pick_ind_list.count():
                sel_inds = []
            cp.set("picks", "industries", ",".join(sel_inds))
            bs = [b for b, c in self.pick_boards.items() if c.isChecked()]
            if len(bs) == len(self.pick_boards):
                bs = []
            cp.set("picks", "boards", ",".join(bs))
            try:
                sg0._load_pick_perms()
            except Exception:
                pass
            for key, sp in self.ind_spins.items():
                cp.set("inds", key.lower(), str(sp.value()))
            sg = _sg()
            try:
                sg._save_ai_conf(
                    model=self.ai_model.text().strip(),
                    base=self.ai_base.text().strip(),
                    thinking=self.ai_think.isChecked(),
                    effort=self.ai_effort.currentText(),
                    tools=self.ai_tools.isChecked(),
                    web_search=self.ai_search.isChecked())
                cp.set("deepseek", "api_key", self.ai_key.text().strip())
                cp.set("deepseek", "api_key_source", "ini"
                       if self.ai_key.text().strip() else "env")
            except Exception:
                pass
            cp.set("data", "fuyao_api_key", self.fy_key.text().strip())
            cp.set("data", "fuyao_base_url", self.fy_base.text().strip())
            if _write_ini_atomic(cp):
                try:
                    for key, sp in self.ind_spins.items():
                        sg.set_ind_param(key, sp.value())
                    sg.CFG.RISK_MODE = self.risk_cb.currentText()
                    sg.CFG.LOCAL_ABLATION = self.chk_local_abl.isChecked()
                    sg.CFG.ABLATION_SYNC = self.chk_sync.isChecked()
                    sg.CFG.SM701_EXT_ON = self.chk_sm701.isChecked()
                    sg.CFG.ANALOG_OVERRIDE = self.chk_analog.isChecked()
                    sg._avu = None
                    sg._fuyao_set_cfg(self.fy_key.text().strip(),
                                      self.fy_base.text().strip())
                except Exception:
                    pass
                QtWidgets.QMessageBox.information(
                    self, "设置", "已保存（界面主题/渲染模式重启生效）")
                self.accept()
            else:
                QtWidgets.QMessageBox.warning(self, "设置", "写入配置失败")


    class MainWindow(QtWidgets.QMainWindow):
        def __init__(self):
            super().__init__()
            self.res = None
            self._workers = []
            self._auto_lines = {}       # {full_code: auto_lines dict} 会话缓存
            self._auto_busy = False
            self._auto_gen = 0
            self.ai_text = ""
            self._last_chart_page = None
            self._restoring_session = False
            self._session_timer = None
            self._status_holder = QtWidgets.QLabel("就绪")
            cp = _read_ini()
            _mk = (cp.get("ui", "market", fallback="cn") or "cn").strip().lower()
            self._market_key = _mk if _mk in MARKET_LABELS else "cn"
            try:
                _sg().set_market_pool(self._market_key)
            except Exception:
                pass
            load_palette_from_ini()
            self.setWindowTitle("股票形态相似度预测工具 · 增强版")
            self.resize(1500, 920)
            self._apply_style()
            self._build_ui()
            self._init_search()
            self._build_menu()
            self._bind_shortcuts()
            self._load_watchlist()
            self._refresh_watch_quotes()
            self._tick_timer = QtCore.QTimer(self)
            self._tick_timer.setInterval(3000)
            self._tick_timer.timeout.connect(self._tick)
            self._tick_timer.start()
            self._sector_timer = QtCore.QTimer(self)
            self._sector_timer.setInterval(30000)
            self._sector_timer.timeout.connect(self._refresh_sectors)
            self._sector_timer.start()
            self._refresh_sectors()
            # 启动时恢复上次会话（标签页/右侧面板/龙虎榜子页），
            # 无会话记录时回退：打开自选首只或首页
            restored = False
            try:
                restored = self._restore_qt_session()
            except Exception:
                restored = False
            if not restored:
                codes = _load_ini_codes(self._market_key)
                if codes:
                    self.code_edit.setText(codes[0])
                    self._new_chart_tab(codes[0])
                else:
                    self.open_home_tab()

        def _apply_style(self):
            # v7.7.3：对齐 Tk 高对比「交易所 / 同花顺 Win 版」观感——
            # 8pt 中文字体、纯黑背景、1px 细边框、紧凑加粗按钮/表头、
            # 方角复选指示、细滚动条，去掉 Fusion 默认厚边与浅色把手。
            fam = _pick_ui_font_family()
            mono = _pick_mono_family()
            try:
                app = QtWidgets.QApplication.instance()
                if app is not None:
                    app.setFont(QtGui.QFont(fam, 8))
            except Exception:
                pass
            self.setFont(QtGui.QFont(fam, 8))
            self._ui_font_family = fam
            self._mono_font_family = mono
            global _UI_FONT_FAMILY, _MONO_FONT_FAMILY
            _UI_FONT_FAMILY, _MONO_FONT_FAMILY = fam, mono
            # v7.7.4：复选勾选图标 12px（配合 8pt 全局字号 / 小控件）
            chk_path = os.path.join(tempfile.gettempdir(),
                                    "stock_qt_check.png")
            try:
                img = QtGui.QImage(12, 12,
                                   QtGui.QImage.Format.Format_ARGB32)
                img.fill(QtCore.Qt.GlobalColor.transparent)
                ip = QtGui.QPainter(img)
                ip.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
                pen = QtGui.QPen(QtGui.QColor(C_ACCENT), 2.0)
                pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
                ip.setPen(pen)
                ip.drawLine(2, 6, 5, 9)
                ip.drawLine(5, 9, 10, 3)
                ip.end()
                img.save(chk_path, "PNG")
                chk_qss = chk_path.replace("\\", "/")
            except Exception:
                chk_qss = ""
            # 纯黑传统交易所终端风格：纯黑画布 + 深灰分层面板 + 细钢灰边线 +
            # 琥珀高亮，控件直角紧凑、工具栏/表头/分组标题带轻微立体层次。
            btn_top = _mix(C_PANEL, "#ffffff", 0.09).name()
            btn_bot = _mix(C_PANEL, "#000000", 0.18).name()
            hdr_top = _mix(C_HEADER, "#ffffff", 0.06).name()
            hdr_bot = _mix(C_HEADER, "#000000", 0.18).name()
            scroll = _mix(C_EDGE, C_PANEL, 0.35).name()
            qss = """
QMainWindow, QWidget {
    background:%(bg)s; color:%(title)s;
    font-family:"%(fam)s"; font-size:8pt;
}
QMainWindow::separator { background:%(edge)s; width:1px; height:1px; }
QMenuBar {
    background:%(header)s; color:%(title)s;
    border-bottom:1px solid %(edge)s;
}
QMenuBar::item { background:transparent; padding:4px 10px; }
QMenuBar::item:selected { background:%(hover)s; color:%(accent)s; }
QMenu {
    background:%(panel)s; color:%(title)s;
    border:1px solid %(edge)s; padding:2px;
}
QMenu::item { padding:5px 26px 5px 18px; }
QMenu::item:selected { background:%(hover)s; color:%(accent)s; }
QMenu::item:disabled { color:%(axis)s; }
QMenu::separator { height:1px; background:%(border)s; margin:4px 6px; }
QToolBar {
    background:qlineargradient(x1:0,y1:0,x2:0,y2:1,
        stop:0 %(hdr_top)s,stop:1 %(hdr_bot)s);
    border:0; border-bottom:1px solid %(border)s;
    spacing:2px; padding:3px 6px;
}
QToolBar#infoBar {
    background:%(header)s; border:0;
    border-top:1px solid %(edge)s; border-bottom:1px solid %(border)s;
    spacing:6px; padding:2px 8px;
}
QToolBar::separator {
    background:%(edge)s; width:1px; margin:3px 4px;
}
QToolBar QLabel {
    background:transparent; color:%(title)s; padding:0 2px;
}
QToolBar QLineEdit, QToolBar QComboBox, QToolBar QSpinBox {
    background:%(field)s; color:%(title)s;
    border:1px solid %(edge)s; padding:2px 5px;
    min-height:17px; font-weight:bold;
}
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit, QTextEdit, QTextBrowser {
    background:%(field)s; color:%(title)s;
    border:1px solid %(border)s; padding:2px 4px;
    selection-background-color:%(sel)s; selection-color:%(title)s;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus,
QPlainTextEdit:focus, QTextEdit:focus, QTextBrowser:focus {
    border:1px solid %(accent)s;
}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {
    color:%(axis)s; background:%(panel)s;
}
QComboBox { padding:2px 5px; min-height:16px; }
QComboBox::drop-down {
    subcontrol-origin:padding; subcontrol-position:top right;
    width:18px; border:0; border-left:1px solid %(border)s;
    background:qlineargradient(x1:0,y1:0,x2:0,y2:1,
        stop:0 %(btn_top)s,stop:1 %(btn_bot)s);
}
QComboBox QAbstractItemView {
    background:%(panel)s; color:%(title)s;
    border:1px solid %(edge)s; outline:0;
    selection-background-color:%(sel)s; selection-color:%(title)s;
}
QPushButton {
    background:qlineargradient(x1:0,y1:0,x2:0,y2:1,
        stop:0 %(btn_top)s,stop:1 %(btn_bot)s);
    color:%(title)s;
    border:1px solid %(edge)s; padding:2px 7px;
    min-height:16px;
}
QPushButton:hover { background:%(hover)s; border-color:%(accent)s; }
QPushButton:pressed { background:%(field)s; border-color:%(accent)s; }
QPushButton:checked {
    background:%(field)s; color:%(accent)s;
    border-color:%(accent)s; font-weight:bold;
}
QPushButton:disabled { color:%(axis)s; border-color:%(border)s; }
QToolBar QPushButton {
    background:qlineargradient(x1:0,y1:0,x2:0,y2:1,
        stop:0 %(btn_top)s,stop:1 %(btn_bot)s);
    border:1px solid %(edge)s;
    color:%(title)s; padding:3px 8px; min-height:17px;
    font-weight:bold;
}
QToolBar QPushButton:hover {
    background:%(hover)s; border-color:%(accent)s;
}
QToolButton {
    background:transparent; color:%(title)s;
    border:1px solid transparent; padding:1px;
}
QToolButton:hover { background:%(hover)s; border:1px solid %(edge)s; }
QToolButton:pressed { background:%(field)s; }
QToolButton:checked {
    background:%(field)s; border:1px solid %(accent)s;
}
QToolButton::menu-indicator { image:none; width:0; }
QCheckBox {
    color:%(title)s; spacing:3px; padding:1px 2px;
    font-weight:bold; background:transparent;
}
QCheckBox::indicator {
    width:12px; height:12px;
    border:1px solid %(edge)s; background:%(field)s;
}
QCheckBox::indicator:hover { border-color:%(accent)s; }
QCheckBox::indicator:checked {
    background:%(field)s; border:1px solid %(accent)s;
    image:url(%(chk)s);
}
QCheckBox::indicator:disabled {
    border-color:%(border)s; background:%(panel)s;
}
QRadioButton { color:%(title)s; spacing:5px; background:transparent; }
QRadioButton::indicator {
    width:12px; height:12px; border-radius:6px;
    border:1px solid %(edge)s; background:%(field)s;
}
QRadioButton::indicator:checked {
    background:%(accent)s; border:1px solid %(accent)s;
}
QGroupBox {
    background:%(panel)s; color:%(title)s;
    border:1px solid %(border)s; margin-top:10px;
    padding:8px 4px 4px 4px; font-weight:bold;
}
QGroupBox::title {
    subcontrol-origin:margin; subcontrol-position:top left;
    left:6px; top:0px; padding:1px 8px;
    background:%(header)s; color:%(title)s;
    border:1px solid %(edge)s; border-bottom:0;
}
QTableWidget, QTableView, QListWidget, QTreeWidget, QTreeView {
    background:%(field)s; alternate-background-color:%(panel)s;
    color:%(title)s; border:1px solid %(border)s;
    gridline-color:%(grid)s; outline:0;
    selection-background-color:%(sel)s; selection-color:%(title)s;
    font-size:8pt;
}
QTableWidget::item, QTreeWidget::item { padding:0px 3px; }
QListWidget::item { padding:2px 4px; }
QListWidget::item:selected, QTableWidget::item:selected,
QTreeWidget::item:selected {
    background:%(sel)s; color:%(title)s;
}
QHeaderView { background:%(header)s; }
QHeaderView::section {
    background:qlineargradient(x1:0,y1:0,x2:0,y2:1,
        stop:0 %(hdr_top)s,stop:1 %(hdr_bot)s);
    color:%(title)s;
    border:0; border-right:1px solid %(border)s;
    border-bottom:1px solid %(edge)s;
    padding:2px 4px; font-weight:bold;
}
QHeaderView::section:hover { background:%(hover)s; }
QTableCornerButton::section {
    background:%(header)s; border:0;
    border-right:1px solid %(border)s; border-bottom:1px solid %(edge)s;
}
QTabWidget::pane {
    border:1px solid %(border)s; background:%(bg)s; top:-1px;
}
QTabWidget::tab-bar { left:0px; }
QTabBar {
    background:%(header)s; border-bottom:1px solid %(border)s;
}
QTabBar::tab {
    background:qlineargradient(x1:0,y1:0,x2:0,y2:1,
        stop:0 %(btn_top)s,stop:1 %(btn_bot)s);
    color:%(axis)s;
    border:1px solid %(border)s; border-bottom:0;
    padding:3px 10px; margin:2px 1px 0 0; min-width:54px;
}
QTabBar::tab:selected {
    background:%(bg)s; color:%(title)s;
    border:1px solid %(edge)s; border-bottom:2px solid %(accent)s;
    font-weight:bold;
}
QTabBar::tab:hover { background:%(hover)s; color:%(title)s; }
QTabBar::close-button { subcontrol-position:right; }
QPushButton#tabPlus {
    background:transparent; color:%(title)s;
    border:1px solid transparent; padding:0px;
    min-height:0px; font-size:13px; font-weight:bold;
}
QPushButton#tabPlus:hover {
    background:%(hover)s; border:1px solid %(edge)s;
}
QPushButton#tabPlus:pressed { background:%(field)s; }
QSplitter::handle {
    background:%(header)s; border:1px solid %(border)s;
}
QSplitter::handle:horizontal { width:4px; }
QSplitter::handle:vertical { height:4px; }
QSplitter::handle:hover { background:%(accent)s; }
QScrollBar:vertical {
    background:%(bg)s; width:12px; margin:0;
    border-left:1px solid %(border)s;
}
QScrollBar::handle:vertical {
    background:%(scroll)s; min-height:24px;
    border:1px solid %(edge)s;
}
QScrollBar::handle:vertical:hover { background:%(accent)s; }
QScrollBar:horizontal {
    background:%(bg)s; height:12px; margin:0;
    border-top:1px solid %(border)s;
}
QScrollBar::handle:horizontal {
    background:%(scroll)s; min-width:24px;
    border:1px solid %(edge)s;
}
QScrollBar::handle:horizontal:hover { background:%(accent)s; }
QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }
QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }
QStatusBar { background:%(header)s; color:%(axis)s; }
QStatusBar::item { border:0; }
QToolTip {
    background:%(panel)s; color:%(title)s;
    border:1px solid %(edge)s; padding:2px 4px;
}
""" % {
                "bg": C_BG, "panel": C_PANEL, "field": C_FIELD,
                "header": C_HEADER, "edge": C_EDGE, "grid": C_GRID,
                "title": C_TITLE, "axis": C_AXIS, "accent": C_ACCENT,
                "border": C_BORDER, "hover": C_HOVER, "sel": C_SEL,
                "btn_top": btn_top, "btn_bot": btn_bot,
                "hdr_top": hdr_top, "hdr_bot": hdr_bot, "scroll": scroll,
                "fam": fam, "chk": chk_qss,
            }
            self.setStyleSheet(qss)

        def _icon_button(self, parent, kind, tip, checkable=False,
                         color=None):
            btn = QtWidgets.QToolButton()
            btn.setIcon(self._make_icon(kind, color))
            btn.setToolTip(tip)
            btn.setAutoRaise(True)
            btn.setCheckable(bool(checkable))
            btn.setFixedSize(28, 28)
            return btn

        def _make_icon(self, kind, color=None):
            pm = QtGui.QPixmap(22, 22)
            pm.fill(QtCore.Qt.GlobalColor.transparent)
            p = QtGui.QPainter(pm)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            col = QtGui.QColor(color or C_TITLE)
            pen = QtGui.QPen(col, 1.5)
            p.setPen(pen)
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            if kind in ("line", "pencil"):
                p.drawLine(5, 16, 16, 5)
                if kind == "pencil":
                    p.drawLine(16, 5, 18, 7)
                    p.drawLine(5, 16, 4, 18)
                p.setBrush(col)
                p.drawEllipse(QtCore.QPointF(5, 16), 1.6, 1.6)
                p.drawEllipse(QtCore.QPointF(16, 5), 1.6, 1.6)
            elif kind == "hline":
                p.drawLine(4, 11, 18, 11)
                p.setBrush(col)
                p.drawEllipse(QtCore.QPointF(11, 11), 2.0, 2.0)
            elif kind == "rect":
                p.drawRect(5, 6, 12, 10)
            elif kind == "undo":
                p.drawArc(5, 6, 12, 10, 30 * 16, 220 * 16)
                p.drawLine(5, 7, 5, 12)
                p.drawLine(5, 7, 10, 7)
            elif kind == "clear":
                p.drawLine(5, 6, 17, 18)
                p.drawLine(17, 6, 5, 18)
            elif kind == "auto":
                p.drawPolyline(QtGui.QPolygonF([
                    QtCore.QPointF(3, 15), QtCore.QPointF(8, 7),
                    QtCore.QPointF(12, 14), QtCore.QPointF(18, 4)]))
                p.setBrush(col)
                p.drawEllipse(QtCore.QPointF(18, 4), 1.8, 1.8)
            elif kind == "eye":
                p.drawEllipse(QtCore.QRectF(3, 7, 16, 9))
                p.setBrush(col)
                p.drawEllipse(QtCore.QPointF(11, 11.5), 2.4, 2.4)
            p.end()
            return QtGui.QIcon(pm)

        def _sync_draw_buttons(self, kind):
            btns = [getattr(self, "_btn_pencil", None)] + list(
                (getattr(self, "_draw_btns", {}) or {}).values())
            for b in btns:
                if b is None:
                    continue
                try:
                    b.blockSignals(True)
                    b.setChecked(False)
                finally:
                    b.blockSignals(False)
            target = {"line": getattr(self, "_btn_pencil", None),
                      "hline": (getattr(self, "_draw_btns", {}) or {}).get("hline"),
                      "rect": (getattr(self, "_draw_btns", {}) or {}).get("rect")}.get(kind)
            if target is not None and target.isEnabled():
                target.setChecked(True)

        def _cancel_draw_tools(self):
            """Esc：取消预览并退出所有分屏的画线工具（对齐 Tk）。"""
            for b in ([getattr(self, "_btn_pencil", None)]
                      + list((getattr(self, "_draw_btns", {}) or {}).values())):
                if b is None:
                    continue
                try:
                    b.blockSignals(True)
                    b.setChecked(False)
                finally:
                    b.blockSignals(False)
            for page in self._chart_pages:
                for pane in page.panes:
                    pane.chart.set_tool(None)
                    pane.chart._draw = None
                    pane.chart.update()
            self.status_msg("已退出画线工具")

        def _open_draw_menu(self, pos=None):
            """铅笔右键完整画线菜单（对齐 Tk 的 _draw_menu）。"""
            m = QtWidgets.QMenu(self)
            p = self.current_pane()
            cur = p.chart.tool if p else None
            for kind, label in (("line", "直线工具（左键拖拽）"),
                                ("hline", "水平线工具（锁定起始价）"),
                                ("rect", "方框工具（左键拖拽）")):
                a = m.addAction(label, lambda _=False, k=kind:
                                self._set_draw_tool_global(k))
                if cur == kind:
                    a.setCheckable(True)
                    a.setChecked(True)
            m.addSeparator()
            m.addAction("撤销最后一条线", self._undo_user_line)
            m.addAction("清空本股画线", self._clear_user_lines)
            m.addSeparator()
            m.addAction("自动画线（脚本·多轮优化）", self.auto_draw)
            a = m.addAction("显示自动线图层")
            a.setCheckable(True)
            a.setChecked(bool(self.btn_auto_eye.isChecked()))
            a.triggered.connect(self.btn_auto_eye.click)
            m.addSeparator()
            for hint in ("右键拖拽 = 直线", "Ctrl+左键拖拽 = 方框",
                         "Esc = 退出画线工具（再次点击图标也可）"):
                a = m.addAction(hint)
                a.setEnabled(False)
            btn = getattr(self, "_btn_pencil", None) or self.tools_menu_btn
            pt = pos if pos is not None else QtCore.QPoint(0, btn.height())
            m.exec(btn.mapToGlobal(pt))

        def _set_draw_tool_global(self, kind):
            """菜单里切换工具：同步按钮状态 + 当前 pane 的 ChartWidget。"""
            self._sync_draw_buttons(kind)
            p = self.current_pane()
            if p:
                p.chart.set_tool(kind)
                p.chart.toolChanged.emit(kind)

        def _undo_user_line(self):
            p = self.current_pane()
            if not p or not p.code:
                return
            sg = _sg()
            try:
                data = sg._user_drawings_load()
                arr = data.get(p.code) or []
                if not arr:
                    self.status_msg("当前股票没有手动画线")
                    return
                arr.pop()
                if arr:
                    data[p.code] = arr
                else:
                    data.pop(p.code, None)
                sg._user_drawings_save(data)
                if p.res is not None:
                    p.res["user_lines"] = [dict(x) for x in arr]
                p.chart.user_lines = list(arr)
                p.chart._cache_key = None
                p.chart.update()
                self.status_msg("已撤销上一条手动画线")
            except Exception as e:
                self.status_msg("撤销失败: " + str(e))

        def _clear_user_lines(self):
            p = self.current_pane()
            if not p or not p.code:
                return
            try:
                sg = _sg()
                data = sg._user_drawings_load()
                data.pop(p.code, None)
                sg._user_drawings_save(data)
                p.chart.user_lines = []
                if p.res is not None:
                    p.res["user_lines"] = []
                p.chart._cache_key = None
                p.chart.update()
                self.status_msg("已清空手动画线")
            except Exception as e:
                self.status_msg("清空失败: " + str(e))

        def _toggle_auto_lines_visible(self, checked=None):
            val = bool(self.btn_auto_eye.isChecked()) \
                if checked is None else bool(checked)
            for page in self._chart_pages:
                for pane in page.panes:
                    pane.chart.show_auto_lines = val
                    pane.chart._cache_key = None
                    pane.chart.update()
            self.status_msg("自动线图层：" + ("显示" if val else "隐藏"))

        def _sync_toolbar_from_pane(self):
            p = self.current_pane()
            if not p:
                return
            ch = p.chart
            widgets = [self.n_spin, self.chk_ma, self.chk_boll,
                       self.chk_chips, self.chk_ailines, self.chk_fold,
                       self.btn_auto_eye]
            for w in widgets:
                try:
                    w.blockSignals(True)
                except Exception:
                    pass
            try:
                self.n_spin.setValue(int(ch.show_n))
                self.chk_ma.setChecked(
                    any(bool(v) for v in (ch.show_ma or {}).values()))
                self.chk_boll.setChecked(bool(ch.show_boll))
                self.chk_chips.setChecked(bool(ch.show_chips))
                self.chk_ailines.setChecked(bool(ch.show_ai_lines))
                self.chk_fold.setChecked(bool(getattr(ch, "fold_sub", False)))
                self.btn_auto_eye.setChecked(bool(ch.show_auto_lines))
            finally:
                for w in widgets:
                    try:
                        w.blockSignals(False)
                    except Exception:
                        pass
            try:
                p.ind_cb.setCurrentText(ch.ind_name)
            except Exception:
                pass

        def _build_ui(self):
            # v7.7.3：工具栏与 Tk 版逐项对齐（代码/分析/分屏/画线图标/市场/
            # 周期/AI线/均线/BOLL/筹码峰/折叠副图/工具/设置）；单行紧凑黑底
            # 细框，信息行独立放工具栏下方（不再塞在底部 statusBar）。
            tb = QtWidgets.QToolBar()
            tb.setObjectName("mainToolBar")
            tb.setMovable(False)
            tb.setFloatable(False)
            tb.setIconSize(QtCore.QSize(20, 20))
            tb.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.PreventContextMenu)
            self.addToolBar(tb)
            tb.addWidget(QtWidgets.QLabel("代码:"))
            self.code_edit = QtWidgets.QLineEdit("600519")
            self.code_edit.setFixedWidth(112)
            self.code_edit.setToolTip(
                "键盘精灵：任意处直接输入代码/拼音/名称；↑↓选择，Enter确认，Esc关闭")
            self.code_edit.returnPressed.connect(self._wiz_enter)
            self.code_edit.textEdited.connect(self._wiz_on_edit)
            tb.addWidget(self.code_edit)
            self.btn_run = QtWidgets.QPushButton("分析预测")
            self.btn_run.clicked.connect(self._analyze_entry)
            tb.addWidget(self.btn_run)
            # 分屏菜单按钮（对齐 Tk 的「分屏」按钮）
            self.btn_split = QtWidgets.QPushButton("分屏")
            split_menu = QtWidgets.QMenu(self.btn_split)
            for n, lab in ((1, "1 屏"), (2, "2 屏（左右）"),
                           (4, "4 屏（2×2）")):
                split_menu.addAction(lab, lambda n=n: self.set_split(n))
            self.btn_split.setMenu(split_menu)
            self.btn_split.setToolTip(
                "分屏：1/2/4 屏（Ctrl+1/2/4），4屏默认自选前四")
            tb.addWidget(self.btn_split)
            tb.addSeparator()
            # 画线工具图标组（直线/水平线/方框/撤销/清空/自动画线/自动线显隐）
            self._draw_btns = {}
            for kind, tip in (
                    ("pencil", "直线工具（右键有完整菜单）：按下立即启用，主图左键拖拽连续画线"),
                    ("hline", "水平线工具：价格锁定在起点"),
                    ("rect", "方框工具：主图左键拖拽画方框；Ctrl+左键也可直接画方框")):
                b = self._icon_button(tb, "line" if kind == "pencil" else kind,
                                      tip, checkable=True)
                b.clicked.connect(lambda _=False, k=kind, b=b:
                                  self._arm_draw(k, b))
                if kind == "pencil":
                    self._btn_pencil = b
                else:
                    self._draw_btns[kind] = b
                tb.addWidget(b)
            self._btn_pencil.setContextMenuPolicy(
                QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
            self._btn_pencil.customContextMenuRequested.connect(
                self._open_draw_menu)
            tb.addSeparator()
            b_undo = self._icon_button(tb, "undo",
                                       "撤销最后一条手动画线（图上按 Delete）")
            b_undo.clicked.connect(self._undo_user_line)
            tb.addWidget(b_undo)
            b_clear = self._icon_button(tb, "clear",
                                        "清空当前股票全部手动画线")
            b_clear.clicked.connect(self._clear_user_lines)
            tb.addWidget(b_clear)
            tb.addSeparator()
            self.btn_auto = self._icon_button(
                tb, "auto", "自动画线：脚本长周期多轮优化"
                "（水平位/趋势/通道/区间）", color=C_ORANGE)
            self.btn_auto.clicked.connect(self.auto_draw)
            tb.addWidget(self.btn_auto)
            self.btn_auto_eye = self._icon_button(
                tb, "eye", "显示/隐藏自动画线图层", checkable=True)
            self.btn_auto_eye.setChecked(True)
            self.btn_auto_eye.toggled.connect(self._toggle_auto_lines_visible)
            tb.addWidget(self.btn_auto_eye)
            tb.addSeparator()
            tb.addWidget(QtWidgets.QLabel("市场:"))
            self.market_cb = QtWidgets.QComboBox()
            self.market_cb.addItems(["A股", "港股", "美股", "期货", "加密"])
            self.market_cb.setFixedWidth(76)
            self.market_cb.setCurrentText(
                MARKET_LABELS.get(self._market_key, "A股"))
            self.market_cb.currentTextChanged.connect(self._market_changed)
            tb.addWidget(self.market_cb)
            tb.addWidget(QtWidgets.QLabel("周期:"))
            self.period_cb = QtWidgets.QComboBox()
            self.period_cb.addItems(MINUTE_VIEWS)
            self.period_cb.setFixedWidth(72)
            self.period_cb.currentTextChanged.connect(self._period_changed)
            tb.addWidget(self.period_cb)
            # K线数微调保留对象供同步（对齐 Tk：工具栏不再显示根数）
            self.n_spin = QtWidgets.QSpinBox(self)
            self.n_spin.setRange(10, 800)
            self.n_spin.setValue(60)
            self.n_spin.setSingleStep(10)
            self.n_spin.setFixedWidth(58)
            self.n_spin.setToolTip("K线显示根数（滚轮缩放 10~800）")
            self.n_spin.valueChanged.connect(self._n_changed)
            self.n_spin.hide()
            tb.addSeparator()
            self.chk_ailines = QtWidgets.QCheckBox("AI线")
            self.chk_ailines.setChecked(True)
            self.chk_ailines.toggled.connect(
                lambda v: self._chart_flag("show_ai_lines", v))
            tb.addWidget(self.chk_ailines)
            self.chk_ma = QtWidgets.QCheckBox("均线")
            self.chk_ma.setChecked(True)
            self.chk_ma.setToolTip("显示/隐藏均线（MA5/20/60）")
            self.chk_ma.toggled.connect(self._toggle_all_ma)
            tb.addWidget(self.chk_ma)
            self.chk_boll = QtWidgets.QCheckBox("BOLL")
            self.chk_boll.toggled.connect(
                lambda v: self._chart_flag("show_boll", v))
            tb.addWidget(self.chk_boll)
            self.chk_chips = QtWidgets.QCheckBox("筹码峰")
            self.chk_chips.toggled.connect(
                lambda v: self._chart_flag("show_chips", v))
            tb.addWidget(self.chk_chips)
            self.chk_fold = QtWidgets.QCheckBox("折叠副图")
            self.chk_fold.setToolTip("折叠成交量/指标副图，仅保留主图")
            self.chk_fold.toggled.connect(self._toggle_fold_sub)
            tb.addWidget(self.chk_fold)
            tb.addSeparator()
            self.tools_menu_btn = QtWidgets.QPushButton("工具")
            self.tools_menu_btn.clicked.connect(self._open_tools_menu)
            tb.addWidget(self.tools_menu_btn)
            self.btn_settings = QtWidgets.QPushButton("⚙设置")
            self.btn_settings.clicked.connect(self.open_settings)
            tb.addWidget(self.btn_settings)

            # 信息行：股票信息(左) + 加载进度(中) + 悬停(右)，对齐 Tk 顶栏下方
            info_bar = QtWidgets.QToolBar()
            info_bar.setObjectName("infoBar")
            info_bar.setMovable(False)
            info_bar.setFloatable(False)
            info_bar.setContextMenuPolicy(
                QtCore.Qt.ContextMenuPolicy.PreventContextMenu)
            self.addToolBarBreak()
            self.addToolBar(info_bar)
            self.info_lbl = QtWidgets.QLabel(
                "输入代码如 002241 / 600519，点击【分析预测】")
            self.info_lbl.setStyleSheet(f"color:{C_TITLE};")
            self.progress_lbl = QtWidgets.QLabel("")
            self.progress_lbl.setStyleSheet(f"color:{C_ACCENT};")
            self.hover_lbl = QtWidgets.QLabel("")
            self.hover_lbl.setStyleSheet(
                f"color:{C_ACCENT};font-family:'{self._mono_font_family}';")
            info_bar.addWidget(self.info_lbl)
            info_bar.addWidget(self.progress_lbl)
            spacer = QtWidgets.QWidget()
            spacer.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding,
                                 QtWidgets.QSizePolicy.Policy.Preferred)
            spacer.setStyleSheet("background:transparent;")
            info_bar.addWidget(spacer)
            info_bar.addWidget(self.hover_lbl)
            sb = self.statusBar()
            sb.setVisible(False)

            outer = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
            self.setCentralWidget(outer)
            body = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
            outer.addWidget(body)
            # 左：自选池（Tk LabelFrame 观感）
            left = QtWidgets.QGroupBox("自选池")
            ll = QtWidgets.QVBoxLayout(left)
            ll.setContentsMargins(6, 10, 6, 6)
            ll.setSpacing(4)
            self.watch = QtWidgets.QTableWidget(0, 4)
            self.watch.setHorizontalHeaderLabels(["", "名称", "现价", "涨跌%"])
            self.watch.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            self.watch.setSelectionMode(
                QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
            self.watch.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.watch.verticalHeader().setVisible(False)
            self.watch.verticalHeader().setDefaultSectionSize(18)
            self.watch.setShowGrid(False)
            self.watch.setAlternatingRowColors(False)
            self.watch.setFont(QtGui.QFont(self._mono_font_family, 7))
            wh = self.watch.horizontalHeader()
            wh.setFixedHeight(20)
            wh.setDefaultAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            for j, al in ((0, QtCore.Qt.AlignmentFlag.AlignLeft),
                          (1, QtCore.Qt.AlignmentFlag.AlignLeft),
                          (2, QtCore.Qt.AlignmentFlag.AlignRight),
                          (3, QtCore.Qt.AlignmentFlag.AlignRight)):
                hi = self.watch.horizontalHeaderItem(j)
                if hi is not None:
                    hi.setTextAlignment(int(al
                                            | QtCore.Qt.AlignmentFlag.AlignVCenter))
            wh.setStretchLastSection(False)
            wh.setSectionResizeMode(
                0, QtWidgets.QHeaderView.ResizeMode.Fixed)
            wh.setSectionResizeMode(
                1, QtWidgets.QHeaderView.ResizeMode.Stretch)
            wh.setSectionResizeMode(
                2, QtWidgets.QHeaderView.ResizeMode.Fixed)
            wh.setSectionResizeMode(
                3, QtWidgets.QHeaderView.ResizeMode.Fixed)
            self.watch.setColumnWidth(0, 68)
            self.watch.setColumnWidth(2, 54)
            self.watch.setColumnWidth(3, 56)
            self.watch.cellDoubleClicked.connect(self._watch_pick)
            ll.addWidget(self.watch, 3)
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(4)
            for text, fn in (("+ 加自选", self._watch_add),
                             ("- 删除", self._watch_del)):
                b = QtWidgets.QPushButton(text)
                b.clicked.connect(fn)
                row.addWidget(b)
            row.addStretch(1)
            ll.addLayout(row)
            sector_box = QtWidgets.QGroupBox("今日行业")
            sl = QtWidgets.QVBoxLayout(sector_box)
            sl.setContentsMargins(4, 9, 4, 4)
            sl.setSpacing(0)
            self.sector_txt = QtWidgets.QTextBrowser()
            self.sector_txt.setOpenExternalLinks(False)
            self.sector_txt.setStyleSheet(
                "QTextBrowser{background:transparent;border:0;padding:0px;}")
            sl.addWidget(self.sector_txt)
            ll.addWidget(sector_box, 2)
            left.setMinimumWidth(270)
            body.addWidget(left)

            # 中：标签页（图表布局 / 工具 / 新标签页）
            self.tabs = QtWidgets.QTabWidget()
            self.tabs.setDocumentMode(True)
            self.tabs.setTabsClosable(True)
            self.tabs.setMovable(True)
            self.tabs.tabCloseRequested.connect(self._close_tab)
            self.tabs.currentChanged.connect(self._tab_changed)
            self.tabs.tabBar().setContextMenuPolicy(
                QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
            self.tabs.tabBar().customContextMenuRequested.connect(
                self._tab_ctx_menu)
            self.tabs.tabBar().installEventFilter(self)
            try:
                self.tabs.tabBar().tabMoved.connect(
                    lambda *_: (self._place_tab_plus(),
                                self._session_save_later()))
            except Exception:
                pass
            # v7.7.8：Chrome 风格“+”紧贴最后一个标签右侧（不再放右上角）
            plus = QtWidgets.QPushButton("+", self.tabs.tabBar())
            plus.setObjectName("tabPlus")
            plus.setFixedSize(24, 20)
            plus.setToolTip("新建标签页（新标签页 / 超图表）")
            plus.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            plus.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            plus.clicked.connect(self.open_home_tab)
            self._tab_plus = plus
            plus.show()
            body.addWidget(self.tabs)
            self._tab_meta = {}
            self._tool_widgets = {}
            self._chart_pages = []

            # 右：侧栏面板（Tk LabelFrame 观感，标题固定「预测参考」）
            right = QtWidgets.QGroupBox("预测参考")
            rl = QtWidgets.QVBoxLayout(right)
            rl.setContentsMargins(6, 10, 6, 6)
            rl.setSpacing(4)
            rrow = QtWidgets.QHBoxLayout()
            self.rt_combo = QtWidgets.QComboBox()
            self.rt_names = ["预测参考", "盘口", "数据表格",
                             "AI Agent", "Fuyao盘面", "画线指导",
                             "交易记录", "模拟交易", "价格提醒",
                             "仓位计算", "市场时钟"]
            self.rt_combo.addItems(self.rt_names)
            self.rt_combo.currentTextChanged.connect(self._switch_rt)
            rrow.addWidget(self.rt_combo, 1)
            rl.addLayout(rrow)
            self.rt_stack = QtWidgets.QStackedWidget()
            self.rt_stack.setStyleSheet(
                f"QStackedWidget{{background:{C_PANEL};border:0;}}")
            rl.addWidget(self.rt_stack, 1)
            self.phase_lbl = QtWidgets.QLabel("市场状态 ● -")
            self.phase_lbl.setStyleSheet(
                f"color:{C_ACCENT};font-weight:bold;padding:2px 0px;")
            rl.addWidget(self.phase_lbl)
            self.panel_pred = PredictionPanel()
            self.panel_ob = OrderBookPanel(self)
            self.panel_dt = DataTablePanel()
            self.panel_ai = AIPanel(self)
            self.panel_fy = FuyaoPage(self)
            self.panel_dg = DrawingGuidePage(self)
            self.panel_trade = TradeLogPanel(self)
            self.panel_paper = PaperTradingPanel(self)
            self.panel_alert = PriceAlertPanel(self)
            self.panel_pos = PositionCalcPanel(self)
            self.panel_clock = ClockPanel(self)
            for w in (self.panel_pred, self.panel_ob, self.panel_dt,
                      self.panel_ai, self.panel_fy, self.panel_dg,
                      self.panel_trade, self.panel_paper, self.panel_alert,
                      self.panel_pos, self.panel_clock):
                self.rt_stack.addWidget(w)
            right.setMinimumWidth(268)
            body.addWidget(right)
            body.setStretchFactor(0, 0)
            body.setStretchFactor(1, 1)
            body.setStretchFactor(2, 0)
            body.setSizes([270, 958, 266])
            # 底部：运行日志（对齐 Tk 简洁文本区，不再加标题行占高）
            log_wrap = QtWidgets.QWidget()
            llog = QtWidgets.QVBoxLayout(log_wrap)
            llog.setContentsMargins(4, 3, 4, 4)
            llog.setSpacing(0)
            self.log_view = QtWidgets.QPlainTextEdit()
            self.log_view.setReadOnly(True)
            self.log_view.setMaximumBlockCount(3000)
            self.log_view.setMaximumHeight(120)
            self.log_view.setFont(
                QtGui.QFont(self._mono_font_family, 8))
            self.log_view.setStyleSheet(
                f"QPlainTextEdit{{background:{C_LOG};color:{C_TITLE};"
                f"border:1px solid {C_BORDER};padding:2px 4px;}}")
            llog.addWidget(self.log_view)
            outer.addWidget(log_wrap)
            outer.setStretchFactor(0, 1)
            outer.setStretchFactor(1, 0)
            outer.setSizes([820, 100])
            self._ob_timer = QtCore.QTimer(self)
            self._ob_timer.setInterval(3000)
            self._ob_timer.timeout.connect(self._ob_tick)
            self._ob_timer.start()
            self._watch_timer = QtCore.QTimer(self)
            self._watch_timer.setInterval(30000)
            self._watch_timer.timeout.connect(self._refresh_watch_quotes)
            self._watch_timer.start()

        def _build_menu(self):
            mb = self.menuBar()
            # v7.7.3：保留菜单动作/快捷键，但隐藏整条 QMenuBar 行以对齐 Tk 布局
            mb.setVisible(False)
            m_file = mb.addMenu("文件")
            a = QtGui.QAction("打开代码…", self)
            a.triggered.connect(lambda: self.code_edit.setFocus())
            m_file.addAction(a)
            m_file.addSeparator()
            m_file.addAction("退出", self.close)
            m_view = mb.addMenu("视图")
            for label in self.rt_names:
                a = QtGui.QAction(label, self)
                a.triggered.connect(lambda _=False, k=label:
                                    self._switch_rt(k))
                m_view.addAction(a)
            m_view.addSeparator()
            m_view.addAction("新标签页", self.open_home_tab)
            m_view.addAction("新建图表标签", lambda: self._new_chart_tab())
            m_view.addSeparator()
            m_view.addAction("Tkinter 兼容渲染模式（重启生效）",
                             lambda: self._set_renderer("tk"))
            m_view.addAction("PySide6 渲染模式（重启生效）",
                             lambda: self._set_renderer("pyside6"))
            m_tools = mb.addMenu("工具")
            for key, desc in TOOL_DEFS:
                a = QtGui.QAction(f"打开{key}", self)
                a.triggered.connect(lambda _=False, k=key:
                                    self.open_tool_tab(k))
                m_tools.addAction(a)
            m_tools.addSeparator()
            m_tools.addAction("复制报告", self.copy_report)
            m_tools.addAction("导出报告", self.export_report)
            m_tools.addAction("每日荐股 / 三档目标持仓", self.show_picks)
            m_tools.addAction("样本明细", self.show_samples)
            m_tools.addAction("更新缓存 / 数据工具",
                              lambda: self.open_tool_tab("数据工具"))
            m_tools.addSeparator()
            m_tools.addAction("重选策略（全部组合）", self._rerun_strategy)
            m_tools.addAction("三档组合（当前目标持仓）",
                              lambda: self._run_report("三档组合", "tiers"))
            sub_bt = m_tools.addMenu("三档回测（相位平均）")
            for label, uni in (("全A", "all"), ("主板", "main"),
                               ("ETF", "etf"), ("全A含ETF", "all_etf")):
                sub_bt.addAction(label, lambda _=False, u=uni:
                                 self._run_report("三档回测", "bt", u))
            m_tools.addAction("荐股收益回测（全A）",
                              lambda: self._run_report("荐股回测", "picks"))
            m_tools.addSeparator()
            m_tools.addAction("ETF：刷新代码表 + 回填历史",
                              self._run_etf_sync)
            m_tools.addAction("同步 quant 每日消融",
                              self._run_quant_sync)
            m_tools.addAction("一键全量回测（后台脚本）",
                              self._run_full_backtest)
            m_tools.addAction("打开回测仪表盘", self._open_dashboard)
            m_tools.addSeparator()
            m_tools.addAction("设置…", self.open_settings)
            m_help = mb.addMenu("帮助")
            m_help.addAction("关于", self._show_about_dialog)

        def _show_about_dialog(self):
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle("关于")
            dlg.resize(680, 640)
            lay = QtWidgets.QVBoxLayout(dlg)
            tb = QtWidgets.QTextBrowser()
            tb.setHtml(_about_info_html())
            lay.addWidget(tb, 1)
            series, pm = _sm_brand_pixmap(460)
            if series:
                lbl = QtWidgets.QLabel(
                    "外接算法：" + " / ".join(series) + "（已连接）")
                lbl.setStyleSheet(f"color:{C_ACCENT};font-weight:bold;")
                lay.addWidget(lbl)
                if pm is not None:
                    dlg._sm_logo_pix = pm
                    lay.addWidget(QtWidgets.QLabel("Powered by"))
                    img = QtWidgets.QLabel()
                    img.setPixmap(pm)
                    img.setStyleSheet("background:#000000;")
                    lay.addWidget(img)
            btns = QtWidgets.QHBoxLayout()
            btns.addStretch(1)
            ok = QtWidgets.QPushButton("确定")
            ok.clicked.connect(dlg.accept)
            btns.addWidget(ok)
            lay.addLayout(btns)
            dlg.exec()

        def _market_changed(self, label):
            inv = {v: k for k, v in MARKET_LABELS.items()}
            mk = inv.get(label)
            if not mk or mk == getattr(self, "_market_key", ""):
                return
            self._market_key = mk
            try:
                _sg().set_market_pool(mk)
            except Exception:
                pass
            cp = _read_ini()
            if not cp.has_section("ui"):
                cp.add_section("ui")
            cp.set("ui", "market", mk)
            _write_ini_atomic(cp)
            self._load_watchlist(mk)
            self._refresh_watch_quotes()
            self._refresh_sectors()
            self.status_msg(f"已切换到{MARKET_LABELS.get(mk, mk)}模式")

        def _period_changed(self, label):
            p = self.current_pane()
            if p:
                p.set_period(label)

        def _start_minute(self, pane, label):
            if not pane or not pane.code:
                return
            interval = {"分时": "1m", "1分K": "1m", "5分K": "5m",
                        "15分K": "15m", "30分K": "30m",
                        "60分K": "60m"}.get(label, "1m")
            gen = getattr(pane, "minute_gen", 0) + 1
            pane.minute_gen = gen
            code = pane.code
            self.status_msg(f"{label} 加载中...")

            def work(prog):
                return _sg().fetch_minute_lines(code, interval)

            w = Worker(work)
            w.result.connect(lambda d, p=pane, g=gen, lab=label, c=code:
                             self._minute_done(p, g, c, lab, d))
            w.error.connect(lambda e: self.status_msg(
                f"{label} 加载失败: {str(e)[:100]}"))
            self._keep_worker(w)
            w.start()

        def _minute_done(self, pane, gen, code, label, data):
            if getattr(pane, "minute_gen", 0) != gen or pane.code != code:
                return
            if not data:
                return
            pane.chart.set_minute(data, label)
            self.status_msg(f"{label} 已加载 {len(data.get('rows') or [])} 根")

        def _refresh_sectors(self):
            mk = getattr(self, "_market_key", "cn")

            def work(prog):
                sg = _sg()
                out = {"market": mk}
                try:
                    out["idx"] = sg.fetch_batch_quotes(
                        [c for c, _ in sg.INDEX_CODES])
                except Exception:
                    out["idx"] = {}
                if mk == "cn":
                    try:
                        out["sectors"] = sg.fetch_top_sectors()
                    except Exception:
                        out["sectors"] = ([], [])
                    try:
                        out["breadth"] = sg.fetch_market_breadth()
                    except Exception:
                        out["breadth"] = None
                else:
                    try:
                        out["rows"] = sg.market_index_rows(mk)
                    except Exception:
                        out["rows"] = []
                return out

            w = Worker(work)
            w.result.connect(self._sectors_done)
            self._keep_worker(w)
            w.start()

        def _sectors_done(self, payload):
            if not payload or payload.get("market") != getattr(
                    self, "_market_key", "cn"):
                return
            mk = payload.get("market") or "cn"
            L = []
            if mk == "cn":
                idx = payload.get("idx") or {}
                for code, name in _sg().INDEX_CODES:
                    q = idx.get(code)
                    if not q:
                        continue
                    try:
                        px = float(q.get("price") or 0)
                        prev = float(q.get("prev_close") or 0)
                        chg = q.get("chg")
                        if chg is None and prev:
                            chg = (px / prev - 1) * 100
                        chg = float(chg or 0)
                        col = C_UP if chg >= 0 else C_DOWN
                        L.append(
                            f"<span style='color:{C_AXIS}'>{name}</span> "
                            f"{px:.2f} "
                            f"<span style='color:{col}'>{chg:+.2f}%</span>")
                    except Exception:
                        continue
                top3, bot3 = payload.get("sectors") or ([], [])
                if top3:
                    L.append("<b>涨幅前三</b>")
                    for name, pct in top3:
                        col = C_UP if pct >= 0 else C_DOWN
                        L.append(f"<span style='color:{C_AXIS}'>{name}</span> "
                                 f"<span style='color:{col}'>{pct:+.2f}%</span>")
                if bot3:
                    L.append("<b>跌幅前三</b>")
                    for name, pct in bot3:
                        col = C_UP if pct >= 0 else C_DOWN
                        L.append(f"<span style='color:{C_AXIS}'>{name}</span> "
                                 f"<span style='color:{col}'>{pct:+.2f}%</span>")
                br = payload.get("breadth")
                if br:
                    try:
                        up, down, _flat = br
                        L.append(f"<span style='color:{C_DOWN}'>跌{down}</span> "
                                 f"<span style='color:{C_UP}'>涨{up}</span>")
                    except Exception:
                        pass
            else:
                for name, px, chg in payload.get("rows") or []:
                    col = C_UP if (chg or 0) >= 0 else C_DOWN
                    L.append(f"<span style='color:{C_AXIS}'>{name}</span> "
                             f"{px if px is not None else '-'} "
                             f"<span style='color:{col}'>"
                             f"{f'{chg:+.2f}%' if chg is not None else '-'}</span>")
            self.sector_txt.setHtml("<br>".join(L))

        def _show_report_dialog(self, title, text):
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle(title)
            dlg.resize(900, 620)
            lay = QtWidgets.QVBoxLayout(dlg)
            tb = QtWidgets.QPlainTextEdit(str(text or ""))
            tb.setReadOnly(True)
            lay.addWidget(tb)
            dlg.exec()

        def _run_report(self, title, kind, arg=None):
            self.status_msg(f"{title} 计算中...")

            def work(prog):
                sg = _sg()
                if kind == "tiers":
                    return sg.tier_report_text(
                        universe=arg or self._market_key or "all")
                if kind == "bt":
                    return sg.tier_eval(segment="full", progress=prog,
                                        universe=arg or "all")
                if kind == "picks":
                    return sg.tier_picks_report_text(segment="full",
                                                     universe="all")
                return ""

            w = Worker(work)
            if kind == "bt":
                def _done(res):
                    lines = []
                    for t, m in (res or {}).items():
                        b = m.get("bench") or {}
                        lines.append(
                            f"[{t}] {m.get('range', ['', ''])[0]} ~ "
                            f"{m.get('range', ['', ''])[-1]}\n"
                            f"  年化 {float(m.get('ann') or 0)*100:+.1f}%  "
                            f"回撤 {float(m.get('mdd') or 0)*100:.1f}%  "
                            f"Sharpe {m.get('sharpe', 0)}  "
                            f"交易 {m.get('trades')}  "
                            f"超额 {float(m.get('excess_total') or 0)*100:+.1f}pp")
                    self._show_report_dialog(title, "\n".join(lines))
                w.result.connect(_done)
            else:
                w.result.connect(lambda txt: self._show_report_dialog(title, txt))
            w.progress.connect(self.status_msg)
            w.error.connect(lambda e: QtWidgets.QMessageBox.warning(
                self, title, str(e)))
            self._keep_worker(w)
            w.start()

        def _run_etf_sync(self):
            self.status_msg("ETF 同步中...")

            def work(prog):
                sg = _sg()
                n = sg.refresh_etf_codes(progress=prog)
                st = sg.backfill_etf_history(progress=prog, workers=6)
                return n, st

            w = Worker(work)
            w.progress.connect(self.status_msg)
            w.result.connect(lambda r: self.status_msg(
                f"ETF 同步完成: 代码表 {r[0]} 只，回填 {r[1]}"))
            w.error.connect(lambda e: QtWidgets.QMessageBox.warning(
                self, "ETF 同步", str(e)))
            self._keep_worker(w)
            w.start()

        def _run_quant_sync(self):
            self.status_msg("quant 消融同步中...")

            def work(prog):
                sg = _sg()
                import ablation_quant
                prefer = (sg.CFG.RISK_MODE
                          if sg.CFG.RISK_MODE in sg.ABLATION_MODES else None)
                return ablation_quant.sync(
                    base=getattr(sg.CFG, "ABLATION_URL", "")
                    or ablation_quant.DEFAULT_BASE,
                    params=sg.ablation_risk_params(),
                    prefer_mode=prefer)

            w = Worker(work)
            w.progress.connect(self.status_msg)
            w.result.connect(lambda r: self.status_msg(
                f"quant 消融已更新: {r.get('codes', 0)} 只"))
            w.error.connect(lambda e: QtWidgets.QMessageBox.warning(
                self, "quant 消融", str(e)))
            self._keep_worker(w)
            w.start()

        def _run_full_backtest(self):
            script = os.path.join(HERE, "run_backtest.sh")
            if not os.path.exists(script):
                QtWidgets.QMessageBox.information(
                    self, "一键全量回测", "缺少 run_backtest.sh")
                return
            env = dict(os.environ)
            env.setdefault("PYTHONUNBUFFERED", "1")
            import subprocess
            try:
                proc = subprocess.Popen(
                    ["bash", script], cwd=HERE, env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1)
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "一键全量回测", str(e))
                return
            self.log("一键全量回测已启动…")

            def work(prog):
                for line in proc.stdout:
                    self.log(line.rstrip())
                return proc.wait()

            w = Worker(work)
            w.result.connect(lambda rc: self.log(f"一键全量回测结束（退出码 {rc}）"))
            self._keep_worker(w)
            w.start()

        def _open_dashboard(self):
            p = os.path.join(HERE, "research", "dashboard.html")
            if not os.path.exists(p):
                QtWidgets.QMessageBox.information(
                    self, "回测仪表盘", "尚未生成 research/dashboard.html")
                return
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(p))

        def _rerun_strategy(self):
            """重选策略（全部组合）：优先研究批量消融缓存，缺失时本地消融。"""
            res = self.current_res()
            if not res:
                QtWidgets.QMessageBox.information(
                    self, "提示", "请先【分析预测】一只股票")
                return
            sg = _sg()
            try:
                if sg.studio_active_strategy():
                    QtWidgets.QMessageBox.information(
                        self, "外部策略已启用",
                        "当前使用股票策略工坊的外部策略，不参与消融选型。\n"
                        "如需恢复内置消融，请在 设置→外部策略 选择"
                        "「自动消融（内置策略）」并保存。")
                    return
            except Exception:
                pass
            full = res.get("full_code") or ""
            if not full:
                return
            self.status_msg("读取研究批量消融全量候选...")

            def work(prog):
                fd = None
                try:
                    fn = getattr(sg, "load_full_ablation", None)
                    if callable(fn):
                        fd = fn(full)
                except Exception:
                    fd = None
                abl = {}
                if not (fd or {}).get("candidates"):
                    try:
                        abl = sg.load_research_ablation(full) or {}
                    except Exception:
                        abl = {}
                if not (fd or {}).get("candidates") and not abl.get(
                        "candidates"):
                    if not getattr(sg.CFG, "LOCAL_ABLATION", False):
                        return fd, {}, "本地消融已关闭：请从 quant 导入消融结果"
                    rows = list(res.get("disp_rows") or [])
                    if res.get("has_live") and rows:
                        rows = rows[:-1]
                    try:
                        idx = sg.get_daily("sh000001")
                    except Exception:
                        idx = None
                    abl = sg.run_ablation(full, rows, idx_rows=idx,
                                          progress=prog) or {}
                return fd or {}, abl, ""

            w = Worker(work)
            w.progress.connect(self.status_msg)
            w.result.connect(lambda pack: self._show_strategy_dialog(
                res, pack[0], pack[1], pack[2]))
            w.error.connect(lambda e: QtWidgets.QMessageBox.warning(
                self, "策略消融", str(e)))
            self._keep_worker(w)
            w.start()

        def _show_strategy_dialog(self, res, full_data, abl, note=""):
            sg = _sg()
            full = res.get("full_code") or ""
            cands = list((full_data or {}).get("candidates")
                         or (abl or {}).get("candidates") or [])
            if note:
                QtWidgets.QMessageBox.information(self, "策略组合", note)
                return
            if not cands:
                QtWidgets.QMessageBox.information(
                    self, "策略组合", "没有可用候选，请先本地重算/同步消融")
                return
            rec = (abl or {}).get("recommend") or "稳健"
            picks = {}
            for tier, c in ((abl or {}).get("mode_candidates") or {}).items():
                if c:
                    picks[(c.get("algo"), c.get("mode"))] = tier
            labels = getattr(sg, "ALGO_LABEL", {}) or {}
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle(f"全部策略组合 - {full}")
            dlg.resize(1180, 640)
            lay = QtWidgets.QVBoxLayout(dlg)
            bars = (full_data or {}).get("bars") or (abl or {}).get("bars") or 0
            tn = (full_data or {}).get("train_n") or (abl or {}).get("train_n") or 0
            vn = (full_data or {}).get("val_n") or (abl or {}).get("val_n") or 0
            src = (full_data or {}).get("source") or (abl or {}).get("source") or ""
            info = QtWidgets.QLabel(
                f"共 {len(cands)} 个组合（13算法+多维评分 × 风险档）"
                + (f"，数据源 {src}" if src else "")
                + f"\n回测近{bars}个交易日（训练{tn}日选型 / 验证{vn}日"
                  "仅检验）；双击行或选中后点【应用所选策略】。")
            info.setWordWrap(True)
            lay.addWidget(info)
            top = QtWidgets.QHBoxLayout()
            arrange = QtWidgets.QComboBox()
            arrange.addItems(["推荐/档位优先", "按算法分组", "按风险档分组",
                              "训练年化 高→低", "验证年化 高→低",
                              "训练胜率 高→低", "验证胜率 高→低",
                              "验证回撤 小→大", "验证交易 多→少"])
            top.addWidget(QtWidgets.QLabel("排列方式"))
            top.addWidget(arrange)
            btn_recalc = QtWidgets.QPushButton("本地重算(当前参数)")
            top.addWidget(btn_recalc)
            stat = QtWidgets.QLabel("")
            top.addWidget(stat, 1)
            lay.addLayout(top)
            cols = ["选型", "算法", "风险档", "训年化", "训回撤", "训胜率",
                    "训笔", "验年化", "验回撤", "验胜率", "验笔", "验盈亏比",
                    "牛市", "熊市"]
            tbl = QtWidgets.QTableWidget(0, len(cols))
            tbl.setHorizontalHeaderLabels(cols)
            tbl.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            tbl.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            tbl.setSelectionMode(
                QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
            tbl.verticalHeader().setVisible(False)
            tbl.horizontalHeader().setStretchLastSection(True)
            lay.addWidget(tbl, 1)
            rows_ref = []

            def fmt(v, pct=True):
                if v is None:
                    return "-"
                try:
                    return f"{float(v)*100:+.1f}%" if pct else f"{float(v):.2f}"
                except Exception:
                    return "-"

            def fmt_n(v):
                return "-" if v is None else str(v)

            algo_ord = {a: i for i, a in enumerate((
                "macd", "kdj", "rsi", "boll", "ma_trend", "l1_pattern",
                "l2_ind", "chip_peak", "sector_rot", "vol_ratio", "lgbm",
                "analog", "composite"))}
            mode_ord = {"保守": 0, "稳健": 1, "激进": 2}

            def key_for(c):
                opt = arrange.currentText()
                tr = c.get("train") or {}
                va = c.get("val") or {}
                if opt == "推荐/档位优先":
                    return (0 if picks.get((c.get("algo"), c.get("mode"))) == rec
                            else 1 if (c.get("algo"), c.get("mode")) in picks
                            else 2,
                            mode_ord.get(c.get("mode"), 9),
                            algo_ord.get(c.get("algo"), 99))
                if opt == "按算法分组":
                    return (algo_ord.get(c.get("algo"), 99),
                            mode_ord.get(c.get("mode"), 9))
                if opt == "按风险档分组":
                    return (mode_ord.get(c.get("mode"), 9),
                            algo_ord.get(c.get("algo"), 99))
                seg = "val" if opt.startswith("验证") else "train"
                m = va if seg == "val" else tr
                if "胜率" in opt:
                    v = m.get("winrate")
                elif "回撤" in opt:
                    v = -abs(m.get("mdd") or 0) if m.get("mdd") is not None \
                        else None
                elif "交易" in opt:
                    v = m.get("trades")
                else:
                    v = m.get("ann")
                return -float(v) if v is not None else float("inf")

            def render():
                rs = list(cands)
                rs.sort(key=key_for)
                rows_ref[:] = rs
                tbl.setRowCount(len(rs))
                for i, c in enumerate(rs):
                    tr = c.get("train") or {}
                    va = c.get("val") or {}
                    tier = picks.get((c.get("algo"), c.get("mode")))
                    mark = ("★推荐" if tier == rec else f"·{tier}") if tier else ""
                    vals = [mark, labels.get(c.get("algo"), c.get("algo") or "?"),
                            c.get("mode") or "-", fmt(tr.get("ann")),
                            fmt(tr.get("mdd")), fmt(tr.get("winrate")),
                            fmt_n(tr.get("trades")), fmt(va.get("ann")),
                            fmt(va.get("mdd")), fmt(va.get("winrate")),
                            fmt_n(va.get("trades")),
                            fmt(va.get("pf"), pct=False),
                            fmt(c.get("bull")), fmt(c.get("bear"))]
                    col = C_ACCENT if tier == rec else (
                        C_TITLE if tier else C_AXIS)
                    for j, v in enumerate(vals):
                        item = QtWidgets.QTableWidgetItem(v)
                        item.setForeground(QtGui.QColor(col))
                        tbl.setItem(i, j, item)
                stat.setText(f"共 {len(rs)} 个组合｜推荐档 {rec}")

            arrange.currentTextChanged.connect(lambda _t: render())
            render()

            def apply_sel():
                r = tbl.currentRow()
                if r < 0 or r >= len(rows_ref):
                    return
                c = rows_ref[r]
                label2 = c.get("label") or labels.get(
                    c.get("algo"), c.get("algo") or "?")
                mode = c.get("mode") or "稳健"
                try:
                    sg.save_strategy(full, {
                        "algo": c.get("algo") or "composite", "mode": mode,
                        "params": c.get("params")
                        or sg.CFG.RISK_PARAMS.get(mode)
                        or sg.CFG.risk_params(),
                        "label": label2, "ts": time.time()})
                except Exception as e:
                    QtWidgets.QMessageBox.warning(self, "保存策略", str(e))
                    return
                dlg.accept()
                self.status_msg(
                    f"已选策略: {label2}（缓存5日，到期自动重新消融）")
                p = self.current_pane()
                if p and p.code == full:
                    p.load_code(full)

            def local_recalc():
                if not getattr(sg.CFG, "LOCAL_ABLATION", False):
                    QtWidgets.QMessageBox.information(
                        self, "本地消融已关闭",
                        "当前设置为不跑本地消融；请从 quant 导入结果或在 "
                        "设置→预测参数 勾选「允许本地消融」。")
                    return
                btn_recalc.setEnabled(False)
                stat.setText("本地消融回测中（近1000日，全部组合）...")

                def work(prog):
                    rows2 = list(res.get("disp_rows") or [])
                    if res.get("has_live") and rows2:
                        rows2 = rows2[:-1]
                    try:
                        idx = sg.get_daily("sh000001")
                    except Exception:
                        idx = None
                    return sg.run_ablation(full, rows2, idx_rows=idx,
                                           progress=prog)

                w = Worker(work)
                w.result.connect(lambda a: (
                    dlg.accept(),
                    self._show_strategy_dialog(res, {}, a, "")
                    if a else QtWidgets.QMessageBox.information(
                        self, "策略消融", "本地消融未产出候选（历史过短/失败）")))
                w.error.connect(lambda e: (
                    btn_recalc.setEnabled(True),
                    stat.setText("本地消融失败: " + str(e)[:80])))
                self._keep_worker(w)
                w.start()

            btn_recalc.clicked.connect(local_recalc)
            tbl.cellDoubleClicked.connect(lambda _r, _c: apply_sel())
            bottom = QtWidgets.QHBoxLayout()
            bottom.addStretch(1)
            b_ok = QtWidgets.QPushButton("应用所选策略")
            b_ok.clicked.connect(apply_sel)
            b_cancel = QtWidgets.QPushButton("关闭")
            b_cancel.clicked.connect(dlg.reject)
            bottom.addWidget(b_ok)
            bottom.addWidget(b_cancel)
            lay.addLayout(bottom)
            dlg.exec()

        def _maybe_auto_strategy(self, pane, res):
            """与 Tk 自动消融对齐：无策略/过期时优先 quant/研究批次，其次本地消融。"""
            sg = _sg()
            if pane is None or not res or getattr(pane, "_strat_busy", False):
                return
            try:
                if sg.studio_active_strategy():
                    return
            except Exception:
                pass
            st = res.get("strategy")
            if st and not st.get("_stale"):
                return
            full = res.get("full_code") or ""
            if not full:
                return
            abl = None
            try:
                abl = sg.load_research_ablation(full)
            except Exception:
                abl = None
            if abl:
                try:
                    newer = (not st) or (float(abl.get("ts") or 0)
                                         > float(st.get("ts") or 0))
                    if newer:
                        mode, picked = sg.pick_auto_ablation(abl)
                        if picked:
                            sg.save_strategy(full, dict(picked))
                            self.status_msg(
                                f"已自动应用消融推荐策略 {mode}·"
                                f"{picked.get('label') or ''}")
                            pane.load_code(full)
                            return
                except Exception:
                    pass
            if not getattr(sg.CFG, "LOCAL_ABLATION", False):
                return
            pane._strat_busy = True
            self.status_msg(f"后台消融 {full} ...")

            def work(prog):
                rows = res.get("disp_rows") or []
                if res.get("has_live") and rows:
                    rows = rows[:-1]
                try:
                    idx = sg.get_daily("sh000001")
                except Exception:
                    idx = None
                return sg.run_ablation(full, rows, idx_rows=idx,
                                       progress=prog)

            def done(abl2):
                pane._strat_busy = False
                try:
                    if not abl2:
                        return
                    mode, picked = sg.pick_auto_ablation(abl2)
                    if not picked:
                        return
                    sg.save_strategy(full, dict(picked))
                    self.status_msg(
                        f"消融自动选择 {mode}·{picked.get('label') or ''}")
                    if pane is self.current_pane():
                        pane.load_code(full)
                except Exception as e:
                    self.log(f"消融策略应用失败: {e}")

            w = Worker(work)
            w.progress.connect(self.status_msg)
            w.result.connect(done)
            w.error.connect(lambda e: (
                setattr(pane, "_strat_busy", False),
                self.log(f"本地消融失败: {e}")))
            self._keep_worker(w)
            w.start()

        def _bind_shortcuts(self):
            def sc(seq, fn):
                try:
                    sh = QtGui.QShortcut(QtGui.QKeySequence(seq), self)
                    sh.setContext(QtCore.Qt.ShortcutContext.ApplicationShortcut)

                    def guarded():
                        w = QtWidgets.QApplication.focusWidget()
                        if isinstance(w, (QtWidgets.QLineEdit,
                                          QtWidgets.QTextEdit,
                                          QtWidgets.QPlainTextEdit,
                                          QtWidgets.QComboBox,
                                          QtWidgets.QSpinBox)):
                            return
                        fn()
                    sh.activated.connect(guarded)
                except Exception:
                    pass
            sc("Ctrl+T", self.open_home_tab)
            sc("Ctrl+W", self._close_current_tab)
            sc("Ctrl+Tab", lambda: self._cycle_tab(1))
            sc("Ctrl+Shift+Tab", lambda: self._cycle_tab(-1))
            sc("F2", self._rename_current_tab)
            sc("F11", self._toggle_fullscreen)
            for n in (1, 2, 4):
                sc(f"Ctrl+{n}", lambda n=n: self.set_split(n))

        # ---------------- 键盘精灵（对齐 Tk _global_key/_search_*） ----------------
        def _init_search(self):
            """后台加载股票清单，并安装全局按键过滤（任意处输入即搜）。"""
            self._stock_items = []
            self._wiz_active = False
            self._wiz_ts = 0.0
            self._wiz_open = False
            self._wiz_popup = None
            self._wiz_list = None
            self._wiz_codes = []
            self._app = QtWidgets.QApplication.instance()
            if self._app is not None:
                try:
                    self._app.installEventFilter(self)
                except Exception:
                    pass

            def load():
                try:
                    sg = _sg()
                    with sg.db_conn() as conn:
                        rows = conn.execute(
                            "select code,name,industry from stocks "
                            "order by code").fetchall()
                    self._stock_items = [
                        (str(c), n or "", ind or "") for c, n, ind in rows]
                except Exception:
                    pass
            threading.Thread(target=load, daemon=True).start()

        def _wiz_filter(self, txt):
            txt = (txt or "").strip().lower()
            items = getattr(self, "_stock_items", []) or []
            if not txt:
                return []
            pre, sub = [], []
            for c, n, ind in items:
                cl, nl = c.lower(), n.lower()
                if cl.startswith(txt):
                    pre.append((c, n, ind))
                elif txt in cl or txt in nl:
                    sub.append((c, n, ind))
                if len(pre) >= 12:
                    break
            return (pre + sub)[:12]

        def _wiz_ensure_popup(self):
            if self._wiz_popup is not None:
                return
            # 子控件浮层（非顶层窗口）：不抢焦点/不激活主窗，输入焦点始终留在代码框
            pop = QtWidgets.QFrame(self)
            pop.setAttribute(
                QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            pop.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            lay = QtWidgets.QVBoxLayout(pop)
            lay.setContentsMargins(1, 1, 1, 1)
            lay.setSpacing(0)
            lb = QtWidgets.QListWidget(pop)
            lb.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            lb.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            lb.setHorizontalScrollBarPolicy(
                QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            lb.setVerticalScrollBarPolicy(
                QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            lb.setFont(QtGui.QFont(self._mono_font_family, 9))
            lb.setUniformItemSizes(True)
            lb.itemClicked.connect(lambda _it: self._wiz_commit())
            lb.itemDoubleClicked.connect(lambda _it: self._wiz_commit())
            lay.addWidget(lb)
            self._wiz_popup = pop
            self._wiz_list = lb

        def _wiz_show(self, items):
            if not items:
                self._wiz_hide()
                return
            try:
                self._wiz_ensure_popup()
                pop, lb = self._wiz_popup, self._wiz_list
                pop.setStyleSheet(
                    f"QFrame{{background:{C_LOG};border:1px solid {C_BORDER};}}"
                    f"QListWidget{{background:{C_LOG};color:{C_TITLE};"
                    f"border:0;outline:0;"
                    f"selection-background-color:{C_SEL};"
                    f"selection-color:{C_TITLE};}}")
                lb.clear()
                for c, n, ind in items:
                    it = QtWidgets.QListWidgetItem(
                        f"{c}  {n}" + (f"  [{ind}]" if ind else ""))
                    it.setSizeHint(QtCore.QSize(0, 18))
                    lb.addItem(it)
                self._wiz_codes = [c for c, _, _ in items]
                lb.setCurrentRow(0)
                wdt = max(240, self.code_edit.width() + 200)
                hgt = min(14, len(items)) * 18 + 6
                pop.setFixedSize(wdt, hgt)
                pos = self.mapFromGlobal(
                    self.code_edit.mapToGlobal(
                        QtCore.QPoint(0, self.code_edit.height())))
                if pos.x() + wdt > self.width():
                    pos.setX(max(0, self.width() - wdt))
                if pos.y() + hgt > self.height():
                    pos.setY(max(0, self.height() - hgt))
                pop.move(pos)
                pop.show()
                pop.raise_()
                self._wiz_open = True
            except Exception:
                self._wiz_open = False

        def _wiz_hide(self):
            self._wiz_open = False
            try:
                if self._wiz_popup is not None:
                    self._wiz_popup.hide()
            except Exception:
                pass

        def _wiz_end(self):
            """结束键盘精灵本次搜索会话（下次输入从空搜索栏开始）。"""
            self._wiz_active = False
            self._wiz_hide()

        def _wiz_end_if_blurred(self):
            try:
                app = self._app or QtWidgets.QApplication.instance()
                if app is not None and app.focusWidget() is self.code_edit:
                    return
            except Exception:
                pass
            self._wiz_end()

        def _wiz_move(self, delta):
            if not self._wiz_open or self._wiz_list is None:
                return
            n = self._wiz_list.count()
            if n <= 0:
                return
            row = self._wiz_list.currentRow()
            row = (row + delta) % n if row >= 0 else 0
            self._wiz_list.setCurrentRow(row)
            self._wiz_list.scrollToItem(self._wiz_list.item(row))

        def _wiz_commit(self):
            if not self._wiz_open or self._wiz_list is None:
                return False
            row = self._wiz_list.currentRow()
            codes = getattr(self, "_wiz_codes", []) or []
            if row < 0 or row >= len(codes):
                return False
            code = codes[row]
            self._wiz_end()
            self.code_edit.setText(code)
            self.code_edit.setCursorPosition(len(code))
            self._analyze_entry()
            return True

        def _wiz_enter(self):
            if self._wiz_commit():
                return
            self._wiz_end()
            self._analyze_entry()

        def _wiz_on_edit(self, text):
            """用户在代码框正常输入（会话内）时刷新候选。"""
            txt = text or ""
            if txt:
                self._wiz_active = True
                self._wiz_ts = time.time()
                self._wiz_show(self._wiz_filter(txt))
            else:
                self._wiz_hide()

        def _wiz_start(self, ch):
            """全局按键开启新会话：聚焦代码框、清空旧代码并写入首字符。"""
            try:
                self.code_edit.setFocus()
                self.code_edit.setText(ch)
                self.code_edit.setCursorPosition(len(ch))
                self._wiz_active = True
                self._wiz_ts = time.time()
                self._wiz_show(self._wiz_filter(ch))
            except Exception:
                pass

        # ---------------- 标签页管理 ----------------
        def _chart_tab_display_text(self, page):
            """标签文本（桌面行情式）：布局名 + 首个标的代码/名称（对齐 Tk）。"""
            p0 = page.panes[0] if getattr(page, "panes", None) else None
            sym = (p0.code if p0 is not None else "") or ""
            nm = ""
            if p0 is not None and p0.res:
                nm = ((p0.res.get("quote") or {}).get("name") or "")[:6]
            base = str(getattr(page, "name", "") or "布局").strip() or "布局"
            if sym:
                tail = sym + (f" {nm}" if nm else "")
                return f"{base} · {tail}"[:26]
            return base[:18]

        def _refresh_chart_tab_title(self, page=None):
            pages = ([page] if page is not None
                     else list(getattr(self, "_chart_pages", []) or []))
            for pg in pages:
                if pg is None:
                    continue
                idx = self.tabs.indexOf(pg)
                if idx >= 0:
                    txt = self._chart_tab_display_text(pg)
                    self.tabs.setTabText(idx, txt)
                    self.tabs.setTabToolTip(idx, txt)
            # 标签文本变化会改变末标签宽度，需把“+”重新贴到其右侧
            QtCore.QTimer.singleShot(0, self._place_tab_plus)

        def _refresh_tab_title_for_pane(self, pane):
            for pg in self._chart_pages:
                if pane in pg.panes:
                    self._refresh_chart_tab_title(pg)
                    return

        def _add_tab(self, widget, title, kind, meta=None, replace_home=False,
                     select=True):
            if replace_home:
                i = self.tabs.currentIndex()
                cur = self.tabs.widget(i)
                if cur is not None and (self._tab_meta.get(id(cur)) or {}).get("kind") == "home":
                    self.tabs.removeTab(i)
                    self._tab_meta.pop(id(cur), None)
                    cur.deleteLater()
            idx = self.tabs.addTab(widget, title)
            self._tab_meta[id(widget)] = {"kind": kind, **(meta or {})}
            if select:
                self.tabs.setCurrentIndex(idx)
            QtCore.QTimer.singleShot(0, self._place_tab_plus)
            self._session_save_later()
            return idx

        # ---------------- Qt 会话持久化（v7.7.9） ----------------
        def _session_save_later(self):
            if getattr(self, "_restoring_session", False):
                return
            try:
                if getattr(self, "_session_timer", None) is None:
                    self._session_timer = QtCore.QTimer(self)
                    self._session_timer.setSingleShot(True)
                    self._session_timer.setInterval(350)
                    self._session_timer.timeout.connect(
                        self._save_qt_session)
                self._session_timer.start()
            except Exception:
                pass

        def _save_qt_session(self):
            if getattr(self, "_restoring_session", False):
                return
            try:
                cp = _read_ini()
                if not cp.has_section("ui"):
                    cp.add_section("ui")
                tabs = []
                for i in range(self.tabs.count()):
                    w = self.tabs.widget(i)
                    meta = self._tab_meta.get(id(w)) or {}
                    kind = meta.get("kind")
                    if kind == "chart":
                        page = w
                        tabs.append({
                            "kind": "chart",
                            "name": str(getattr(page, "name", "布局")),
                            "split": int(getattr(page, "split", 1) or 1),
                            "active": int(getattr(page, "active_idx", 0) or 0),
                            "symbols": [getattr(p, "code", "") or ""
                                        for p in (getattr(page, "panes", []) or [])],
                        })
                    elif kind == "tool":
                        key = meta.get("key") or ""
                        if key:
                            tabs.append({"kind": "tool", "key": key})
                    elif kind == "home":
                        tabs.append({"kind": "home"})
                cp.set("ui", "qt_tabs", json.dumps(tabs, ensure_ascii=False))
                cp.set("ui", "qt_tab_active", str(self.tabs.currentIndex()))
                cp.set("ui", "qt_rt_panel", self.rt_combo.currentText())
                fy = getattr(self, "panel_fy", None)
                if fy is not None:
                    cp.set("ui", "qt_fy_tab",
                           fy.sub.tabText(fy.sub.currentIndex()))
                _write_ini_atomic(cp)
            except Exception:
                pass

        def _restore_qt_session(self):
            cp = _read_ini()
            raw = cp.get("ui", "qt_tabs", fallback="")
            self._restoring_session = True
            restored = False
            try:
                tabs = []
                if raw:
                    try:
                        tabs = json.loads(raw)
                    except Exception:
                        tabs = []
                if isinstance(tabs, list):
                    for ent in tabs:
                        if not isinstance(ent, dict):
                            continue
                        kind = ent.get("kind")
                        if kind == "chart":
                            try:
                                syms = [str(x or "") for x in
                                        (ent.get("symbols") or [])]
                                split = int(ent.get("split") or 1)
                            except Exception:
                                syms, split = [], 1
                            if split not in (1, 2, 4):
                                split = 1
                            name = str(ent.get("name")
                                       or f"布局{len(self._chart_pages) + 1}")
                            page = ChartTabPage(self, name=name,
                                                split=split, symbols=syms)
                            self._chart_pages.append(page)
                            self._last_chart_page = page
                            self._add_tab(page, name, "chart",
                                          {"page": page}, select=False)
                            page.update_style()
                            try:
                                ai = int(ent.get("active") or 0)
                                ai = max(0, min(ai, len(page.panes) - 1))
                                page.active_idx = ai
                                page._focus(page.panes[ai])
                            except Exception:
                                pass
                            self._refresh_chart_tab_title(page)
                            restored = True
                        elif kind == "tool":
                            key = str(ent.get("key") or "")
                            if key:
                                w = self._make_tool_page(key)
                                if w is not None:
                                    self._tool_widgets[key] = w
                                    self._add_tab(w, key, "tool",
                                                  {"key": key},
                                                  replace_home=False,
                                                  select=False)
                                    self._schedule_tool_refresh(key, w)
                                    restored = True
                        elif kind == "home":
                            page = HomePage()
                            page.openTool.connect(self.open_tool_tab)
                            page.openChart.connect(
                                lambda mode: self._new_chart_tab(
                                    symbol=self._current_symbol(),
                                    replace_home=True)
                                if mode == "home" else self._new_chart_tab())
                            self._add_tab(page, "新标签页", "home",
                                          select=False)
                            restored = True
                # 右侧面板与 Fuyao 子页（含龙虎榜）
                fy = getattr(self, "panel_fy", None)
                fy_name = (cp.get("ui", "qt_fy_tab", fallback="")
                           or "").strip()
                if fy is not None and fy_name:
                    for i in range(fy.sub.count()):
                        if fy.sub.tabText(i).strip() == fy_name:
                            fy.sub.setCurrentIndex(i)
                            break
                rt_name = (cp.get("ui", "qt_rt_panel", fallback="")
                           or "").strip()
                if rt_name and rt_name in self.rt_names:
                    self._switch_rt(rt_name)
                if restored:
                    try:
                        ai = int(cp.get("ui", "qt_tab_active",
                                        fallback="0") or 0)
                    except Exception:
                        ai = 0
                    if 0 <= ai < self.tabs.count():
                        self.tabs.setCurrentIndex(ai)
                    elif self.tabs.count():
                        self.tabs.setCurrentIndex(0)
                    cur = self.tabs.currentWidget()
                    if self._tab_kind(cur) == "chart":
                        self._last_chart_page = cur
                    p = self.current_pane()
                    if p and p.code:
                        self.code_edit.setText(p.code)
            finally:
                self._restoring_session = False
            return restored

        def _tab_plus_geometry(self):
            """计算“+”按钮目标矩形：最后一个标签右侧 4px（Chrome 风格）。"""
            bar = self.tabs.tabBar()
            btn = getattr(self, "_tab_plus", None)
            if btn is None:
                return None
            bh = max(1, bar.height())
            n = bar.count()
            if n > 0:
                r = bar.tabRect(n - 1)
                x = r.right() + 4
                h = max(14, min(btn.height() or 20, bh - 2))
                y = max(0, r.top() + max(0, (r.height() - h) // 2))
            else:
                x, y, h = 4, 2, max(14, bh - 4)
            w = 24
            x = min(max(0, x), max(0, bar.width() - w - 2))
            y = min(max(0, y), max(0, bh - h - 1))
            return QtCore.QRect(int(x), int(y), int(w), int(h))

        def _place_tab_plus(self):
            """把“+”按钮定位到最后一个标签右侧；几何未变时直接返回避免重绘循环。"""
            btn = getattr(self, "_tab_plus", None)
            if btn is None:
                return
            try:
                rect = self._tab_plus_geometry()
                if rect is None or btn.geometry() == rect:
                    return
                btn.setGeometry(rect)
                btn.raise_()
                btn.show()
            except Exception:
                pass

        def _tab_kind(self, widget=None):
            w = widget if widget is not None else self.tabs.currentWidget()
            return (self._tab_meta.get(id(w)) or {}).get("kind") if w else None

        def _chart_tab(self, widget=None):
            w = widget if widget is not None else self.tabs.currentWidget()
            if w is not None and self._tab_kind(w) == "chart":
                return w
            return None

        def current_pane(self):
            page = self._chart_tab()
            if page is None:
                page = self._last_chart_page
            if page is not None:
                return page.active_pane()
            return None

        def current_res(self):
            p = self.current_pane()
            return p.res if p else self.res

        def _new_chart_tab(self, symbol="", replace_home=False):
            name = f"布局{len(self._chart_pages) + 1}"
            page = ChartTabPage(self, name=name, split=1,
                                symbols=[symbol] if symbol else [])
            self._chart_pages.append(page)
            self._last_chart_page = page
            self._add_tab(page, name, "chart", {"page": page},
                          replace_home=replace_home)
            page.update_style()
            self._refresh_chart_tab_title(page)
            return page

        def open_home_tab(self):
            for i in range(self.tabs.count()):
                w = self.tabs.widget(i)
                if self._tab_kind(w) == "home":
                    self.tabs.setCurrentIndex(i)
                    return
            page = HomePage()
            page.openTool.connect(self.open_tool_tab)
            page.openChart.connect(
                lambda mode: self._new_chart_tab(
                    symbol=self._current_symbol(), replace_home=True)
                if mode == "home" else self._new_chart_tab())
            self._add_tab(page, "新标签页", "home")

        def _current_symbol(self):
            p = self.current_pane()
            if p and p.code:
                return p.code
            t = self.code_edit.text().strip()
            if t:
                try:
                    return _sg().normalize_code(t)
                except Exception:
                    return ""
            codes = _load_ini_codes(getattr(self, "_market_key", "cn"))
            return codes[0] if codes else ""

        def _make_tool_page(self, key):
            if key == "信号胜率":
                return SignalWinPage(self)
            if key == "基本面":
                return FundamentalsPage(self)
            if key == "数据工具":
                return DataToolsPage(self)
            if key == "策略工坊":
                return StudioPage(self)
            if key == "热力图":
                return HeatmapPage(self)
            if key == "行业强度":
                return StrengthPage(self)
            if key == "多股同屏":
                return MultiChartPage(self)
            return ToolPage(self, key)

        def _schedule_tool_refresh(self, key, w):
            if key in ("热力图", "行业强度", "多股同屏"):
                QtCore.QTimer.singleShot(80, w.refresh)
            elif key == "信号胜率":
                QtCore.QTimer.singleShot(100, w.auto_run)
            elif key == "基本面":
                try:
                    if w.code.text().strip():
                        QtCore.QTimer.singleShot(100, w.fetch)
                except Exception:
                    pass

        def open_tool_tab(self, key):
            w = self._tool_widgets.get(key)
            if w is not None:
                idx = self.tabs.indexOf(w)
                if idx >= 0:
                    self.tabs.setCurrentIndex(idx)
                    return w
            w = self._make_tool_page(key)
            self._tool_widgets[key] = w
            self._add_tab(w, key, "tool", {"key": key},
                          replace_home=True)
            self._schedule_tool_refresh(key, w)
            return w

        def _open_tools_menu(self):
            m = QtWidgets.QMenu(self)
            for key, desc in TOOL_DEFS:
                a = m.addAction(f"{key} · {desc}")
                a.triggered.connect(lambda _=False, k=key:
                                    self.open_tool_tab(k))
            m.addSeparator()
            m.addAction("新标签页", self.open_home_tab)
            m.addAction("新建图表标签", lambda: self._new_chart_tab())
            m.addAction("复制报告", self.copy_report)
            m.addAction("导出报告", self.export_report)
            m.addAction("每日荐股 / 三档目标持仓", self.show_picks)
            m.addAction("样本明细", self.show_samples)
            m.addSeparator()
            m.addAction("重选策略（全部组合）", self._rerun_strategy)
            m.addAction("三档组合（当前目标持仓）",
                        lambda: self._run_report("三档组合", "tiers"))
            sub_bt = m.addMenu("三档回测（相位平均）")
            for label, uni in (("全A", "all"), ("主板", "main"),
                               ("ETF", "etf"), ("全A含ETF", "all_etf")):
                sub_bt.addAction(label,
                                 lambda _=False, u=uni:
                                 self._run_report("三档回测", "bt", u))
            m.addAction("荐股收益回测（全A）",
                        lambda: self._run_report("荐股回测", "picks"))
            m.addAction("ETF：刷新代码表 + 回填历史",
                        self._run_etf_sync)
            m.addAction("同步 quant 每日消融", self._run_quant_sync)
            m.addAction("一键全量回测（后台脚本）",
                        self._run_full_backtest)
            m.addAction("打开回测仪表盘", self._open_dashboard)
            sub_rt = m.addMenu("切换右侧面板")
            for label in self.rt_names:
                sub_rt.addAction(
                    label, lambda _=False, k=label: self._switch_rt(k))
            sub_r = m.addMenu("渲染模式（重启生效）")
            sub_r.addAction("Tkinter 兼容渲染模式",
                            lambda: self._set_renderer("tk"))
            sub_r.addAction("PySide6 渲染模式",
                            lambda: self._set_renderer("pyside6"))
            m.addSeparator()
            m.addAction("设置…", self.open_settings)
            m.addAction("关于", self._show_about_dialog)
            m.exec(self.tools_menu_btn.mapToGlobal(
                QtCore.QPoint(0, self.tools_menu_btn.height())))

        def _tab_changed(self, idx):
            QtCore.QTimer.singleShot(0, self._place_tab_plus)
            self._session_save_later()
            w = self.tabs.widget(idx)
            if w is None:
                return
            meta = self._tab_meta.get(id(w)) or {}
            if meta.get("kind") == "chart":
                self._last_chart_page = w
                self._sync_active_chart()
            elif meta.get("kind") == "tool":
                key = meta.get("key")
                if key == "信号胜率" and hasattr(w, "auto_run"):
                    QtCore.QTimer.singleShot(80, w.auto_run)
            self._last_idx = idx

        def _sync_active_chart(self):
            p = self.current_pane()
            if not p:
                return
            self._sync_toolbar_from_pane()
            if p.res:
                self._sync_res(p.res, p)

        def _sync_res(self, res, pane=None):
            self.res = res
            if not res:
                return
            self.panel_pred.set_res(res)
            self.panel_ai.agent = None
            self.panel_ai.last_ev = 0
            self.panel_ai.chat.setHtml(
                f"<p style='color:{C_AXIS}'>"
                f"AI 会话已切换到 {(res.get('quote') or {}).get('name') or ''}"
                f"（{res.get('full_code') or ''}），可直接提问分析。</p>")
            try:
                self.panel_ai.set_res(res)
            except Exception:
                pass
            for pan in (getattr(self, "panel_alert", None),
                        getattr(self, "panel_paper", None),
                        getattr(self, "panel_trade", None),
                        getattr(self, "panel_pos", None)):
                if pan is not None and hasattr(pan, "on_res"):
                    try:
                        pan.on_res(res)
                    except Exception:
                        pass
            q = res.get("quote") or {}
            self.code_edit.setText((res.get("full_code") or "")[2:])
            self._set_info(res)
            try:
                self.phase_lbl.setText(
                    "市场状态 ● " + str(res.get("phase", "时间未知"))
                    + ("（未开盘·预测锚定昨收）"
                       if res.get("pre_open") else ""))
            except Exception:
                pass
            p = pane or self.current_pane()
            if p:
                try:
                    self.panel_dt.set_view(
                        res, p.chart._get_view(p.chart._cur_n(),
                                               p.chart.pan))
                except Exception:
                    pass
            tw = self._tool_widgets.get("信号胜率")
            if tw is not None and hasattr(tw, "auto_run"):
                try:
                    tw.auto_run(res)
                except Exception:
                    pass

        def _set_info(self, res):
            q = res.get("quote") or {}
            try:
                prev = float(res.get("prev_close") or q.get("prev_close") or 0)
                px = float(q.get("price") or 0)
                chg = (px / prev - 1) * 100 if prev else 0.0
            except Exception:
                chg, px, prev = 0.0, 0.0, 0.0
            vr = res.get("vr_now")
            try:
                vr_txt = f"{float(vr):.2f}" if vr not in (None, "") else "-"
            except (TypeError, ValueError):
                vr_txt = str(vr)[:12] if vr else "-"
            self.info_lbl.setText(
                f"{q.get('name','')} ({res.get('full_code','')})  "
                f"昨收{prev:.2f} 现价{px:.2f}({chg:+.2f}%)  "
                f"量比{vr_txt}  板块 {res.get('sector_name') or '-'}")

        def _close_tab(self, idx):
            w = self.tabs.widget(idx)
            if w is None:
                return
            meta = self._tab_meta.get(id(w)) or {}
            if self.tabs.count() <= 1:
                return
            if meta.get("kind") == "chart":
                try:
                    self._chart_pages.remove(w)
                except ValueError:
                    pass
                if self._last_chart_page is w:
                    self._last_chart_page = None
            elif meta.get("kind") == "tool":
                key = meta.get("key")
                if self._tool_widgets.get(key) is w:
                    self._tool_widgets[key] = None
            self.tabs.removeTab(idx)
            self._tab_meta.pop(id(w), None)
            w.deleteLater()
            QtCore.QTimer.singleShot(0, self._place_tab_plus)
            self._session_save_later()
            if self._last_chart_page is None:
                for i in range(self.tabs.count()):
                    x = self.tabs.widget(i)
                    if self._tab_kind(x) == "chart":
                        self._last_chart_page = x
                        break
            self._tab_changed(self.tabs.currentIndex())

        def _close_current_tab(self):
            self._close_tab(self.tabs.currentIndex())

        def _cycle_tab(self, d):
            n = self.tabs.count()
            if n:
                self.tabs.setCurrentIndex((self.tabs.currentIndex() + d) % n)

        def _rename_tab(self, idx):
            w = self.tabs.widget(idx)
            if w is None or self._tab_kind(w) != "chart":
                return
            name, ok = QtWidgets.QInputDialog.getText(
                self, "重命名标签", "布局名：",
                text=getattr(w, "name", "") or "布局")
            if ok and name.strip():
                w.name = name.strip()[:12]
                self._refresh_chart_tab_title(w)
                self._session_save_later()

        def _rename_current_tab(self):
            self._rename_tab(self.tabs.currentIndex())

        def _tab_ctx_menu(self, pos):
            bar = self.tabs.tabBar()
            idx = bar.tabAt(pos)
            if idx < 0:
                return
            m = QtWidgets.QMenu(self)
            if self._tab_kind(self.tabs.widget(idx)) == "chart":
                m.addAction("重命名标签", lambda: self._rename_tab(idx))
            m.addAction("关闭标签", lambda: self._close_tab(idx))
            if self.tabs.count() > 1:
                m.addAction("关闭其他标签", lambda: self._close_others(idx))
            if idx > 0:
                m.addAction("关闭左侧标签",
                            lambda: self._close_side(idx, True))
            if idx < self.tabs.count() - 1:
                m.addAction("关闭右侧标签",
                            lambda: self._close_side(idx, False))
            m.addSeparator()
            m.addAction("新建图表标签", lambda: self._new_chart_tab())
            m.addAction("新标签页", self.open_home_tab)
            m.exec(bar.mapToGlobal(pos))

        def _close_others(self, idx):
            for j in range(self.tabs.count() - 1, -1, -1):
                if j != idx:
                    w = self.tabs.widget(j)
                    if self._tab_kind(w) == "chart" and len(self._chart_pages) <= 1:
                        continue
                    self._close_tab(j)
            self.tabs.setCurrentIndex(min(idx, self.tabs.count() - 1))

        def _close_side(self, idx, left):
            rng = range(idx - 1, -1, -1) if left else \
                range(self.tabs.count() - 1, idx, -1)
            for j in rng:
                w = self.tabs.widget(j)
                if self._tab_kind(w) == "chart" and len(self._chart_pages) <= 1:
                    continue
                self._close_tab(j)

        def eventFilter(self, obj, event):
            try:
                et = event.type()
                if obj is self.tabs.tabBar() and et in (
                        QtCore.QEvent.Type.Resize,
                        QtCore.QEvent.Type.LayoutRequest,
                        QtCore.QEvent.Type.Show):
                    QtCore.QTimer.singleShot(0, self._place_tab_plus)
                    QtCore.QTimer.singleShot(60, self._place_tab_plus)
                if obj is self.tabs.tabBar() and \
                        et == QtCore.QEvent.Type.Paint:
                    # 标签文本/图标等仅触发重绘时也会改变 tabRect，兜底重排
                    btn = getattr(self, "_tab_plus", None)
                    if btn is not None and \
                            self._tab_plus_geometry() != btn.geometry():
                        QtCore.QTimer.singleShot(0, self._place_tab_plus)
                if obj is self.tabs.tabBar() and et == \
                        QtCore.QEvent.Type.MouseButtonDblClick:
                    idx = obj.tabAt(event.position().toPoint())
                    if idx >= 0 and self._tab_kind(self.tabs.widget(idx)) == "chart":
                        self._rename_tab(idx)
                        return True
                if obj is self.code_edit:
                    if et == QtCore.QEvent.Type.KeyPress:
                        key = event.key()
                        if key == QtCore.Qt.Key.Key_Down:
                            self._wiz_move(1)
                            return True
                        if key == QtCore.Qt.Key.Key_Up:
                            self._wiz_move(-1)
                            return True
                        if key == QtCore.Qt.Key.Key_Escape:
                            self._wiz_end()
                            return True
                        if key in (QtCore.Qt.Key.Key_Return,
                                   QtCore.Qt.Key.Key_Enter):
                            if self._wiz_open and self._wiz_commit():
                                return True
                            return False
                    elif et == QtCore.QEvent.Type.FocusOut:
                        QtCore.QTimer.singleShot(
                            180, self._wiz_end_if_blurred)
                        return False
                if et == QtCore.QEvent.Type.KeyPress:
                    mods = event.modifiers()
                    if mods & (QtCore.Qt.KeyboardModifier.ControlModifier
                               | QtCore.Qt.KeyboardModifier.AltModifier
                               | QtCore.Qt.KeyboardModifier.MetaModifier):
                        return super().eventFilter(obj, event)
                    ch = event.text() or ""
                    if not ch or not ch.isprintable() or ch.isspace():
                        return super().eventFilter(obj, event)
                    app = self._app or QtWidgets.QApplication.instance()
                    fw = app.focusWidget() if app is not None else None
                    if fw is None:
                        aw = app.activeWindow() if app is not None else None
                        if aw is not None and aw is not self:
                            return super().eventFilter(obj, event)
                    else:
                        try:
                            if fw.window() is not self:
                                return super().eventFilter(obj, event)
                        except Exception:
                            return super().eventFilter(obj, event)
                    is_query = (obj is self.code_edit) or (
                        fw is self.code_edit)
                    if is_query:
                        if (self._wiz_active
                                and time.time() - self._wiz_ts < 30):
                            return False
                        self._wiz_start(ch)
                        return True
                    if isinstance(fw, (
                            QtWidgets.QLineEdit, QtWidgets.QTextEdit,
                            QtWidgets.QPlainTextEdit,
                            QtWidgets.QAbstractSpinBox,
                            QtWidgets.QComboBox,
                            QtWidgets.QAbstractItemView)):
                        return super().eventFilter(obj, event)
                    self._wiz_start(ch)
                    return True
            except Exception:
                pass
            return super().eventFilter(obj, event)

        # ---------------- 分析/刷新 ----------------
        def _keep_worker(self, w):
            self._workers.append(w)
            w.finished.connect(lambda w=w: (
                self._workers.remove(w) if w in self._workers else None))

        def _start_analyze(self, full, pane, gen):
            self.status_msg(f"分析 {full} ...")
            self.btn_run.setEnabled(False)

            def work(prog):
                # v7.5.99：首屏只做 quick 快速L1预测（秒出K线），
                # 样本池/重信号后台渐进补齐（与 Tk 同口径）
                return _sg().analyze(full, progress=prog, quick=True,
                                     defer_signals=True)

            w = Worker(work)
            w.progress.connect(self.status_msg)
            w.result.connect(lambda res, p=pane, g=gen, c=full:
                             self._analyze_done(p, g, c, res))
            w.error.connect(lambda e, p=pane, g=gen:
                            self._analyze_fail(p, g, e))
            w.finished.connect(lambda: self.btn_run.setEnabled(True))
            self._keep_worker(w)
            w.start()

        def _analyze_done(self, pane, gen, full, res):
            if pane.gen != gen:
                return
            pane.on_res(res)
            self._refresh_tab_title_for_pane(pane)
            self._add_or_update_watch_quote(full, res.get("quote") or {})
            if pane is self.current_pane():
                self._sync_res(res, pane)
                self._sync_toolbar_from_pane()
            self.status_msg(f"K线已显示 {full} {time.strftime('%H:%M:%S')}")
            if res.get("quick"):
                self._start_progressive(pane, res, gen)
            if res.get("pending_signals"):
                self._finish_signals(pane, res, gen)
            try:
                self._maybe_auto_strategy(pane, res)
            except Exception:
                pass

        def _start_progressive(self, pane, res, gen):
            ctx = res.get("_ctx")
            if not ctx or getattr(pane, "_prog_busy", False):
                return
            pane._prog_busy = True
            w = ProgressiveWorker(ctx.get("full") or pane.code, ctx)
            w.progress.connect(self.status_msg)

            def upd(pack, p=pane, r=res, g=gen):
                if p.gen != g or not p.code:
                    return
                try:
                    sg = _sg()
                    lm, tp, pd, cl, tpb, note, mp = pack
                    r["t_pred"] = tp
                    r["pred"] = pd
                    r["clamped"] = cl
                    r["tpred_bar"] = tpb
                    r["pool_note"] = note
                    r["multi_pred"] = mp
                    r["ghosts"] = sg._build_ghosts(
                        r.get("o_today"), mp) or r.get("ghosts") or []
                    r["t5_pred"] = tp.get("t5")
                    r["levels"] = [
                        {"key": k, "label": sg.LV_LABEL[k], "n": len(smp),
                         "samples": smp,
                         "up_prob": (len([s for s in smp
                                          if s.get("n1_cl") is not None
                                          and s["n1_cl"] > 0]) / len(smp))
                         if smp else 0.5}
                        for k, smp in sorted(lm.items()) if smp]
                    p.res = r
                    p.chart._cache_key = None
                    p.chart.update()
                    if p is self.current_pane():
                        self.panel_pred.set_res(r)
                except Exception:
                    pass

            def end():
                pane._prog_busy = False
            w.update.connect(upd)
            w.finished.connect(end)
            w.failed.connect(lambda e: self.log(f"样本池增量失败: {e}"))
            pane._prog_worker = w
            self._keep_worker(w)
            w.start()

        def _finish_signals(self, pane, res, gen):
            if getattr(pane, "_sig_busy", False):
                return
            pane._sig_busy = True

            def work(prog):
                return _sg().analyze_finish_signals(res, progress=prog)

            def done(r2):
                pane._sig_busy = False
                if pane.gen != gen:
                    return
                try:
                    pane.res = r2 if isinstance(r2, dict) else res
                    pane.chart._cache_key = None
                    pane.chart.update()
                    if pane is self.current_pane():
                        self.panel_pred.set_res(pane.res)
                        self.status_msg("买卖点/回测统计已补齐")
                except Exception:
                    pass

            w = Worker(work)
            w.progress.connect(self.status_msg)
            w.result.connect(done)
            w.error.connect(lambda e: (
                setattr(pane, "_sig_busy", False),
                self.log(f"后台信号补算失败: {e}")))
            pane._sig_worker = w
            self._keep_worker(w)
            w.start()

        def _analyze_fail(self, pane, gen, err):
            if pane.gen != gen:
                return
            pane.name_lbl.setText("失败")
            self.status_msg(f"分析失败: {str(err)[:120]}")
            self.log(f"分析失败 {pane.code}: {err}")

        def _analyze_entry(self):
            self._wiz_end()
            code = self.code_edit.text().strip()
            if not code:
                return
            p = self.current_pane()
            page = self._chart_tab()
            if p is None or page is None:
                page = self._new_chart_tab(code)
                return
            p.load_code(code)

        def _all_charts(self):
            for page in self._chart_pages:
                for pane in page.panes:
                    yield pane.chart

        def _n_changed(self, val):
            n = max(10, min(800, int(val)))
            for ch in self._all_charts():
                ch.show_n = n
                ch._cache_key = None
                ch.update()
            self.on_chart_view()

        def _ma_toggled(self, nn, v):
            for ch in self._all_charts():
                ch.show_ma[nn] = bool(v)
                ch._cache_key = None
                ch.update()

        def _toggle_all_ma(self, v):
            """工具栏「均线」总开关：同时显示/隐藏 MA5/20/60。"""
            for ch in self._all_charts():
                for nn in list((ch.show_ma or {}).keys()):
                    ch.show_ma[nn] = bool(v)
                ch._cache_key = None
                ch.update()
            self.status_msg("均线：" + ("显示" if v else "隐藏"))

        def _toggle_fold_sub(self, v):
            """工具栏「折叠副图」：隐藏成交量/指标区，仅保留主图。"""
            for ch in self._all_charts():
                ch.fold_sub = bool(v)
                ch._cache_key = None
                ch.update()
            self.status_msg("副图已" + ("折叠" if v else "展开"))

        def _chart_flag(self, attr, v):
            for ch in self._all_charts():
                setattr(ch, attr, bool(v))
                ch._cache_key = None
                ch.update()

        def _ind_toolbar_changed(self, name):
            p = self.current_pane()
            if p:
                p.chart.ind_name = name
                p.ind_cb.setCurrentText(name)
                p.chart.update()

        def set_split(self, n):
            page = self._chart_tab()
            if page is None:
                page = self._last_chart_page
            if page is None:
                return
            page.set_split(n, watch_codes=_load_ini_codes(
                getattr(self, "_market_key", "cn")))
            self._session_save_later()

        def _arm_draw(self, kind, btn):
            btns = dict(getattr(self, "_draw_btns", {}) or {})
            if getattr(self, "_btn_pencil", None) is not None:
                btns["pencil"] = self._btn_pencil
            if btn.isChecked():
                for k, b in btns.items():
                    if b is not btn:
                        b.setChecked(False)
            p = self.current_pane()
            if p:
                tool = "line" if kind == "pencil" else kind
                want = tool if btn.isChecked() else None
                p.chart.set_tool(want)
                if want:
                    names = {"line": "直线", "hline": "水平线",
                             "rect": "方框"}
                    self.status_msg(
                        f"画线工具 {names.get(want, want)} 已启用："
                        "在主图按住左键拖拽，Esc 或再点图标退出")

        def on_chart_hover(self, text):
            self.hover_lbl.setText(text or "")

        def on_chart_view(self):
            p = self.current_pane()
            if p and p.res and self.rt_combo.currentText() == "数据表格":
                try:
                    v = p.chart._get_view(p.chart._cur_n(), p.chart.pan)
                    self.panel_dt.set_view(p.res, v)
                except Exception:
                    pass

        def _switch_rt(self, name):
            idx = self.rt_combo.findText(name)
            if idx >= 0:
                self.rt_stack.setCurrentIndex(idx)
                if self.rt_combo.currentIndex() != idx:
                    self.rt_combo.blockSignals(True)
                    self.rt_combo.setCurrentIndex(idx)
                    self.rt_combo.blockSignals(False)
            if name == "盘口":
                self.panel_ob.refresh()
            elif name == "数据表格":
                self.on_chart_view()
            elif name == "Fuyao盘面":
                self.panel_fy._tab_changed(self.panel_fy.sub.currentIndex())
            elif name == "价格提醒":
                self.panel_alert.refresh()
            elif name == "模拟交易":
                self.panel_paper.refresh()
            elif name == "交易记录":
                self.panel_trade.refresh()
            elif name == "市场时钟":
                self.panel_clock.refresh()
            elif name == "仓位计算":
                self.panel_pos.fill_px()
            self._session_save_later()

        def _ob_tick(self):
            if self.rt_combo.currentText() == "盘口":
                self.panel_ob.refresh()

        def _tick(self):
            # 定时刷新当前图表最新报价（轻量，后台）
            p = self.current_pane()
            if not p or not p.code:
                return

            def work(prog):
                sg = _sg()
                full = p.code
                ttl = sg._tick_quote_ttl(full)
                return sg.fetch_quote_cached(full, ttl=ttl,
                                             persist=ttl >= 30)

            w = Worker(work)
            w.result.connect(lambda q: self._tick_done(p, q))
            self._keep_worker(w)
            w.start()

        def _tick_done(self, pane, q):
            if not q or not pane.res:
                return
            try:
                sg = _sg()
                old = pane.res.get("quote") or {}
                q = sg._quote_ensure({**old, **q}, old.get("price") or 0.0)
                pane.res["quote"] = q
                if pane is self.current_pane():
                    self._set_info(pane.res)
                    self.panel_pred.set_res(pane.res)
                    try:
                        self.panel_alert.check(pane.code, q.get("price"))
                        self.panel_paper.on_tick(pane.code, q)
                        self.panel_trade.on_tick(pane.code, q)
                    except Exception:
                        pass
                    try:
                        self.phase_lbl.setText(
                            "市场状态 ● " + str(pane.res.get("phase", "时间未知"))
                            + ("（未开盘·预测锚定昨收）"
                               if pane.res.get("pre_open") else ""))
                    except Exception:
                        pass
                # 更新自选表
                self._add_or_update_watch_quote(pane.code, q)
                if (q.get("price"), q.get("high"), q.get("low"),
                        q.get("vol")) != (old.get("price"), old.get("high"),
                                          old.get("low"), old.get("vol")):
                    if pane.res.get("has_live"):
                        live = pane.res["disp_rows"][-1]
                        live["close"] = q.get("price") or live.get("close")
                        if q.get("open"):
                            live["open"] = q["open"]
                        live["high"] = max(live.get("high") or 0,
                                           q.get("high") or 0,
                                           q.get("price") or 0)
                        live["low"] = min(live.get("low") or q.get("low") or 0,
                                          q.get("low") or q.get("price") or 0)
                    pane.chart._cache_key = None
                    pane.chart.update()
            except Exception:
                pass

        # ---------------- 自选池 ----------------
        def _load_watchlist(self, mk=None):
            mk = mk or getattr(self, "_market_key", "cn")
            codes = _load_ini_codes(mk)
            self.watch.setRowCount(len(codes))
            for i, c in enumerate(codes):
                for j, val in enumerate([c, "", "-", "-"]):
                    it = QtWidgets.QTableWidgetItem(val)
                    if j >= 2:
                        it.setTextAlignment(
                            QtCore.Qt.AlignmentFlag.AlignRight
                            | QtCore.Qt.AlignmentFlag.AlignVCenter)
                    self.watch.setItem(i, j, it)

        def _watch_codes(self):
            out = []
            for i in range(self.watch.rowCount()):
                it = self.watch.item(i, 0)
                if it and it.text().strip():
                    out.append(it.text().strip())
            return out

        def _watch_add(self):
            codes, ok = QtWidgets.QInputDialog.getText(
                self, "加自选", "代码（逗号分隔）：")
            if not ok or not codes.strip():
                return
            sg = _sg()
            cur = self._watch_codes()
            for c in codes.replace("，", ",").split(","):
                c = c.strip()
                if not c:
                    continue
                try:
                    full = sg.normalize_code(c)
                except Exception:
                    continue
                if full not in cur:
                    cur.append(full)
            _save_ini_codes(cur, getattr(self, "_market_key", "cn"))
            self._load_watchlist()
            self._refresh_watch_quotes()

        def _watch_del(self):
            r = self.watch.currentRow()
            if r < 0:
                return
            cur = self._watch_codes()
            if 0 <= r < len(cur):
                cur.pop(r)
            _save_ini_codes(cur, getattr(self, "_market_key", "cn"))
            self._load_watchlist()

        def _watch_pick(self, row, col):
            it = self.watch.item(row, 0)
            if not it:
                return
            code = it.text().strip()
            page = self._chart_tab()
            if page is None:
                self._new_chart_tab(code)
            else:
                p = page.active_pane()
                if p:
                    p.load_code(code)

        def _refresh_watch_quotes(self):
            codes = self._watch_codes()
            if not codes:
                return

            def work(prog):
                return _sg().fetch_batch_quotes(codes)

            w = Worker(work)
            w.result.connect(self._watch_quotes_done)
            self._keep_worker(w)
            w.start()

        def _watch_quotes_done(self, data):
            if not data:
                return
            for i in range(self.watch.rowCount()):
                it = self.watch.item(i, 0)
                if not it:
                    continue
                code = it.text().strip()
                q = data.get(code)
                if not q:
                    continue
                self._set_watch_row(i, code, q)

        def _set_watch_row(self, row, code, q):
            try:
                px = float(q.get("price") or 0)
                prev = float(q.get("prev_close") or 0)
                chg = q.get("chg")
                if chg is None and prev:
                    chg = (px / prev - 1) * 100
                chg = float(chg or 0)
                vals = [code, q.get("name") or "",
                        f"{px:.2f}" if px else "-", f"{chg:+.2f}%"]
                col = C_UP if chg >= 0 else C_DOWN
                for j, v in enumerate(vals):
                    item = self.watch.item(row, j)
                    if item is None:
                        item = QtWidgets.QTableWidgetItem(v)
                        self.watch.setItem(row, j, item)
                    else:
                        item.setText(v)
                    item.setForeground(
                        QtGui.QColor(C_TITLE if j < 2 else col))
                    if j >= 2:
                        item.setTextAlignment(
                            QtCore.Qt.AlignmentFlag.AlignRight
                            | QtCore.Qt.AlignmentFlag.AlignVCenter)
            except Exception:
                pass

        def _add_or_update_watch_quote(self, full, q):
            if not q:
                return
            for i in range(self.watch.rowCount()):
                it = self.watch.item(i, 0)
                if it and it.text().strip() == full:
                    self._set_watch_row(i, full, q)
                    return

        # ---------------- 操作/菜单 ----------------
        def open_code(self, code):
            try:
                sg = _sg()
                full = sg.normalize_code(str(code or "").strip())
            except Exception:
                return
            self.code_edit.setText(full[2:] if full[:2] in ("sh", "sz", "bj")
                                   else full)
            page = self._chart_tab()
            if page is None:
                self._new_chart_tab(full)
            else:
                p = page.active_pane()
                if p:
                    p.load_code(full)

        def auto_draw(self):
            p = self.current_pane()
            if not p or not p.res:
                self.status_msg("先分析一只股票再自动画线")
                return
            if getattr(self, "_auto_busy", False):
                self.status_msg("自动画线进行中，请稍候")
                return
            rows = list(p.res.get("disp_rows") or [])
            code = p.res.get("full_code") or ""
            if len(rows) < 40 or not code:
                self.status_msg("K线不足，无法自动画线")
                return
            try:
                n_view = int(p.chart.show_n)
            except Exception:
                n_view = 60
            n_auto = max(400, min(600, n_view * 2))
            bars_in = rows[-n_auto:]
            self._auto_busy = True
            self._auto_gen = getattr(self, "_auto_gen", 0) + 1
            gen = self._auto_gen
            self.btn_auto.setEnabled(False)
            self.status_msg(
                f"自动画线：快速预览计算中（{len(bars_in)}根日K）…")

            def work_preview(prog):
                import auto_lines
                return auto_lines.auto_draw(bars_in, rounds=1,
                                            max_bars=n_auto)

            w = Worker(work_preview)
            w.progress.connect(self.status_msg)
            w.result.connect(
                lambda out, c=code, g=gen, b=bars_in, n=n_auto:
                self._auto_draw_preview(c, g, out, b, n))
            w.error.connect(lambda e, g=gen: self._auto_draw_fail(g, e))
            w.finished.connect(lambda: self.btn_auto.setEnabled(True))
            self._keep_worker(w)
            w.start()

        def _auto_draw_preview(self, code, gen, out, bars_in, n_auto):
            if gen != getattr(self, "_auto_gen", 0):
                return
            if out:
                self._apply_auto_lines(code, out, "preview")
                self.status_msg(
                    "自动画线预览已显示，正在多轮精修（完成后擦除重绘）…")
            else:
                self.status_msg("自动画线预览失败，继续多轮精修…")

            def work_final(prog):
                import auto_lines
                return auto_lines.auto_draw(bars_in, rounds=3,
                                            max_bars=n_auto)

            w = Worker(work_final)
            w.progress.connect(self.status_msg)
            w.result.connect(lambda res, c=code, g=gen:
                             self._apply_auto_lines(c, res, "final"))
            w.error.connect(lambda e, g=gen: self._auto_draw_fail(g, e))
            w.finished.connect(lambda: self.btn_auto.setEnabled(True))
            self._keep_worker(w)
            w.start()

        def _auto_draw_fail(self, gen, err):
            if gen != getattr(self, "_auto_gen", 0):
                return
            self._auto_busy = False
            self.btn_auto.setEnabled(True)
            if self._auto_lines:
                self.status_msg(
                    "自动画线精修失败，保留快速预览: " + str(err or "无结果"))
            else:
                self.status_msg("自动画线失败: " + str(err or "无结果"))

        def _apply_auto_lines(self, code, out, stage="final"):
            if not out:
                if stage == "final":
                    self._auto_draw_fail(getattr(self, "_auto_gen", 0),
                                         "无结果")
                return
            self._auto_lines[code] = out
            for page in getattr(self, "_chart_pages", []):
                for pane in page.panes:
                    if (pane.res or {}).get("full_code") == code:
                        pane.res["auto_lines"] = out
                        pane.chart.show_auto_lines = True
                        pane.chart._cache_key = None
                        pane.chart.update()
            p = self.current_pane()
            if p and (p.res or {}).get("full_code") == code:
                try:
                    self.btn_auto_eye.blockSignals(True)
                    self.btn_auto_eye.setChecked(True)
                    self.btn_auto_eye.blockSignals(False)
                except Exception:
                    pass
            if stage == "final":
                self._auto_busy = False
                self.btn_auto.setEnabled(True)
                meta = out.get("meta") or {}
                self.log(
                    f"自动画线完成：{len(out.get('lines') or [])}水平线 / "
                    f"{len(out.get('segs') or [])}趋势通道 / "
                    f"{len(out.get('zones') or [])}区间"
                    f"（{meta.get('bars', '')}根，"
                    f"{meta.get('elapsed_sec', 0):.2f}s，3轮精修重绘）")
                self.status_msg(
                    f"自动画线完成：{len(out.get('lines') or [])}水平线 / "
                    f"{len(out.get('segs') or [])}趋势通道 / "
                    f"{len(out.get('zones') or [])}区间")

        def copy_report(self):
            res = self.current_res()
            if not res:
                return
            txt = self.panel_pred.tb.toPlainText()
            QtWidgets.QApplication.clipboard().setText(txt)
            self.status_msg("报告已复制到剪贴板")

        def export_report(self):
            res = self.current_res()
            if not res:
                return
            name = (res.get("full_code") or "report") + "_" + \
                   time.strftime("%Y%m%d_%H%M") + ".txt"
            p, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "导出报告", os.path.join(HERE, name), "文本 (*.txt)")
            if not p:
                return
            try:
                with open(p, "w", encoding="utf-8") as f:
                    f.write(self.panel_pred.tb.toPlainText() + "\n")
                self.status_msg("已导出: " + p)
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "导出失败", str(e))

        def show_picks(self):
            res = self.current_res()
            if not res:
                QtWidgets.QMessageBox.information(self, "提示",
                                                  "请先分析一只股票")
                return
            self.status_msg("每日荐股：后台计算中...")
            uni = None

            def work(prog):
                sg = _sg()
                try:
                    conf = sg.picks_conf()
                    uni2 = conf.get("universe") or "all"
                except Exception:
                    uni2 = "all"
                return sg.tier_report_text(universe=uni2)

            w = Worker(work)
            w.result.connect(lambda txt: QtWidgets.QMessageBox.information(
                self, "每日荐股 / 三档目标持仓", str(txt)[:12000]))
            w.error.connect(lambda e: QtWidgets.QMessageBox.warning(
                self, "荐股失败", str(e)))
            self._keep_worker(w)
            w.start()

        def show_samples(self):
            res = self.current_res()
            if not res:
                return
            rows = res.get("samples") or []
            if not rows:
                QtWidgets.QMessageBox.information(self, "样本明细", "无相似样本")
                return
            lines = ["T日,T+1日,次日%,T+2%,T+3%,缺口%,量比,相似度,权重"]
            for s in rows:
                try:
                    lines.append(
                        f"{s.get('t_date')},{s.get('n1_date')},"
                        f"{float(s.get('n1_cl') or 0)*100:+.2f},"
                        f"{float(s.get('n2_cl') or 0)*100:+.2f},"
                        f"{float(s.get('n3_cl') or 0)*100:+.2f},"
                        f"{float(s.get('gap') or 0)*100:+.2f},"
                        f"{float(s.get('vr') or 0):.2f},"
                        f"{float(s.get('similarity_score') or 0):.3f},"
                        f"{float(s.get('weight') or 1):.2f}")
                except Exception:
                    continue
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle("样本明细")
            dlg.resize(720, 480)
            l = QtWidgets.QVBoxLayout(dlg)
            tb = QtWidgets.QPlainTextEdit("\n".join(lines))
            tb.setReadOnly(True)
            l.addWidget(tb)
            dlg.exec()

        def update_cache(self):
            self.open_tool_tab("数据工具")

        def open_settings(self):
            dlg = SettingsDialog(self)
            dlg.exec()

        def _toggle_fullscreen(self):
            if self.isFullScreen():
                self.showMaximized()
            else:
                self.showFullScreen()

        def _set_renderer(self, mode):
            if _write_renderer_mode(mode):
                QtWidgets.QMessageBox.information(
                    self, "渲染模式",
                    "已设置为 " + ("PySide6" if mode == "pyside6"
                                    else "Tkinter 兼容") +
                    " 渲染模式，重启程序后生效。")

        def status_msg(self, msg):
            try:
                self.statusBar().showMessage(str(msg))
                self.progress_lbl.setText(str(msg))
            except Exception:
                pass

        def log(self, msg):
            try:
                self.log_view.appendPlainText(
                    f"[{time.strftime('%H:%M:%S')}] {msg}")
                self.status_msg(msg)
            except Exception:
                self.status_msg(msg)

        def showEvent(self, e):
            super().showEvent(e)
            # 窗口首次显示后标签栏才完成最终布局，延后重排“+”确保贴紧末标签
            QtCore.QTimer.singleShot(0, self._place_tab_plus)
            QtCore.QTimer.singleShot(60, self._place_tab_plus)

        def closeEvent(self, e):
            try:
                if getattr(self, "_session_timer", None) is not None:
                    self._session_timer.stop()
                self._save_qt_session()
            except Exception:
                pass
            try:
                self._wiz_end()
                if getattr(self, "_app", None) is not None:
                    self._app.removeEventFilter(self)
            except Exception:
                pass
            try:
                self._tick_timer.stop()
                self._ob_timer.stop()
                self._watch_timer.stop()
                self.panel_ai._poll_timer.stop()
            except Exception:
                pass
            # v7.6.1：退出前收敛后台线程，避免 QThread 运行中被销毁导致 abort
            for w in list(getattr(self, "_workers", []) or []):
                try:
                    w.requestInterruption()
                except Exception:
                    pass
            for w in list(getattr(self, "_workers", []) or []):
                try:
                    if w.isRunning():
                        w.wait(800)
                except Exception:
                    pass
            for w in list(getattr(self, "_workers", []) or []):
                try:
                    if w.isRunning():
                        w.terminate()
                        w.wait(400)
                except Exception:
                    pass
            super().closeEvent(e)


def run(argv=None):
    """启动 Qt 渲染模式：普通居中启动窗（不全屏/不置顶）+ 交易所终端主窗。"""
    if not QT_AVAILABLE:
        return False
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(
        argv or sys.argv)
    # v7.7.8：固定 Wayland app_id / X11 WM_CLASS 为 stock-predict，
    # 与桌面 .desktop（stock-predict.desktop）对齐，dock 不再把窗口当独立应用。
    try:
        app.setApplicationName("stock-predict")
        app.setOrganizationName("stock-predict")
        app.setDesktopFileName("stock-predict")
    except Exception:
        pass
    try:
        app.setStyle("Fusion")
    except Exception:
        pass
    t0 = time.time()
    load_palette_from_ini()
    splash = StartupSplash()
    try:
        splash.show()
        app.processEvents()
    except Exception:
        pass
    win = MainWindow()
    win.hide()

    def reveal():
        def done():
            try:
                win.showMaximized()
                win.raise_()
                win.activateWindow()
            except Exception:
                win.show()
            try:
                splash.close()
            except Exception:
                pass
        try:
            splash.fade_out(done)
        except Exception:
            done()

    delay = max(120, int(720 - (time.time() - t0) * 1000))
    QtCore.QTimer.singleShot(delay, reveal)
    app.exec()
    return True


if __name__ == "__main__":
    if not run():
        raise SystemExit("PySide6 未安装：请 pip install PySide6")
