# -*- coding: utf-8 -*-
"""PySide6 完整渲染模式（v7.6.1，默认渲染，可替代 Tkinter；原 Tk 模式保留兼容）。

启动入口：stock_gui.py 按 --renderer / STOCK_RENDERER / ini [ui] renderer
在 PySide6 与 Tkinter 兼容模式间切换；未安装 PySide6 时尝试 PyQt6（同 API），
都不可用或启动异常自动回退 Tkinter。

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
import os
import sys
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

# 旧版配色（v7.6.1：与 Tk 主题 THEMES/ini 完全同步；默认高对比纯黑）
C_BG = "#000000"
C_PANEL = "#0a0a0a"
C_FIELD = "#111111"
C_GRID = "#3a3a3a"
C_GUIDE = "#6b6b6b"
C_BORDER = "#ffffff"
C_HOVER = "#2a2a2a"
C_AXIS = "#ffffff"
C_TITLE = "#ffffff"
C_CROSS = "#ffff00"
C_UP = "#ff2d2d"
C_DOWN = "#00e676"
C_ACCENT = "#ffee00"
C_GOLD = "#ffee00"
C_PRED = "#40c4ff"
C_GHOST = "#ffffff"
C_DRAW = "#00ffff"
C_SEL = "#555500"
C_LOG = "#000000"
C_ORANGE = "#ffb000"
C_BLUE = "#00b7ff"
C_PURPLE = "#ff7ae0"
C_MA = {5: "#ffb000", 10: "#00d4ff", 20: "#ff7ae0", 60: "#ffee00"}
C_BOLL = {"up": "#ffee00", "mid": "#ff7ae0", "low": "#ffee00"}


def load_palette_from_ini():
    """按旧版 Tk 主题/自定义色（stock_gui.ini [ui]）同步 Qt 全局配色。"""
    global C_BG, C_PANEL, C_FIELD, C_GRID, C_GUIDE, C_BORDER, C_HOVER
    global C_AXIS, C_TITLE, C_CROSS, C_UP, C_DOWN, C_ACCENT, C_GOLD
    global C_PRED, C_GHOST, C_DRAW, C_SEL, C_LOG, C_ORANGE, C_BLUE
    global C_PURPLE, C_MA, C_BOLL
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


if QT_AVAILABLE:
    class StartupSplash(QtWidgets.QWidget):
        """纯黑全屏启动页：居中圆角 Logo + 克制细进度条 + 淡入淡出。"""
        def __init__(self):
            super().__init__(None, QtCore.Qt.WindowType.FramelessWindowHint
                             | QtCore.Qt.WindowType.SplashScreen)
            self.setStyleSheet("background:#000000;")
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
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
                    sz = 164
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
            p.fillRect(0, 0, W, H, QtGui.QColor("#000000"))
            cx, cy = W // 2, H // 2 - 30
            if self._logo is not None:
                lw, lh = self._logo.width(), self._logo.height()
                p.drawPixmap(int(cx - lw / 2), int(cy - lh / 2), self._logo)
            else:
                p.setPen(QtGui.QColor("#f0b90b"))
                p.setFont(QtGui.QFont("Microsoft YaHei", 30,
                                      QtGui.QFont.Weight.Bold))
                p.drawText(QtCore.QRectF(0, cy - 40, W, 80),
                           QtCore.Qt.AlignmentFlag.AlignCenter, "S")
            # 克制标题：一行细字，无光效
            p.setPen(QtGui.QColor("#f5f5f5"))
            p.setFont(QtGui.QFont("Microsoft YaHei", 12))
            p.drawText(QtCore.QRectF(0, cy + 106, W, 24),
                       QtCore.Qt.AlignmentFlag.AlignCenter,
                       "股票形态相似度预测工具")
            # 细进度条（200px × 2px）
            bw, bh = 200, 2
            bx, by = cx - bw // 2, cy + 146
            p.fillRect(bx, by, bw, bh, QtGui.QColor("#242424"))
            p.fillRect(bx, by, int(bw * self._progress), bh,
                       QtGui.QColor("#e8e8e8"))
            p.setPen(QtGui.QColor("#777777"))
            p.setFont(QtGui.QFont("Microsoft YaHei", 8))
            p.drawText(QtCore.QRectF(0, by + 14, W, 18),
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

        def mousePressEvent(self, e):
            if e.button() == QtCore.Qt.MouseButton.RightButton:
                self._context_menu(e)
                return
            if e.button() != QtCore.Qt.MouseButton.LeftButton \
                    or self.res is None:
                return
            self.clicked.emit()
            self.setFocus()
            if self.tool and self._geom:
                pt = self._snap(e.position().x(), e.position().y())
                if pt:
                    self._draw = {"kind": self.tool, "a": pt, "b": pt,
                                  "moved": False}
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
            sub = m.addMenu("副图指标")
            for nm in IND_NAMES:
                a = QtGui.QAction(nm, sub)
                a.setCheckable(True)
                a.setChecked(self.ind_name == nm)
                a.triggered.connect(lambda _=False, k=nm: self._set_ind(k))
                sub.addAction(a)
            m.exec(e.globalPosition().toPoint())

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
            idx = int(round((x - L) / max(1e-9, g["bw"]) - 0.5))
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
            xx = L + g["bw"] * (idx + 0.5)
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
                if abs(b["x"] - a["x"]) < 4 or abs(b["y"] - a["y"]) < 4:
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

            # 网格/价格刻度
            p.setFont(self._font(8, family="Consolas"))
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

            # 成交量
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

            # 蜡烛/预测幽灵
            ghost_lab = ("T+1预测", "T日预测", "T+5预测", "T+10预测",
                         "今日(T)")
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

            p.setFont(QtGui.QFont("Consolas", 8))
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
            p.setFont(QtGui.QFont("Microsoft YaHei", 9, QtGui.QFont.Weight.Bold))
            p.drawText(QtCore.QPointF(L, T - 6), head)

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
                series = [("dif", v.get("dif"), C_ORANGE),
                          ("dea", v.get("dea"), C_BLUE)]
                hist = v.get("mhist"); guides = [0]
            elif name == "KDJ":
                series = [("k", v.get("k"), C_ORANGE),
                          ("d", v.get("d"), C_BLUE),
                          ("j", v.get("j"), C_PURPLE)]
                guides = [20, 50, 80]
            elif name == "RSI":
                series = [("rsi", v.get("rsi6"), C_ORANGE),
                          ("rsi", v.get("rsi12"), C_BLUE)]
                guides = [30, 50, 70]
            elif name == "ADX":
                series = [("pdi", v.get("pdi"), C_ORANGE),
                          ("mdi", v.get("mdi"), C_BLUE),
                          ("adx", v.get("adx"), C_PURPLE)]
                guides = [20, 25]
            elif name == "量比":
                series = [("vr", v.get("vr_arr"), C_PURPLE)]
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

            p.setFont(QtGui.QFont("Consolas", 7))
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
            p.setPen(QtGui.QColor(C_TITLE))
            p.drawText(QtCore.QPointF(L + 4, top + 12), name)

        def _paint_drawings(self, p, v, n_slots, xs, ymap, lo, hi):
            dates = v.get("dates") or []
            didx = {}
            for k, d in enumerate(dates):
                if d and d not in didx:
                    didx[d] = k

            def _x(d, price, is_minute_date=False):
                i = didx.get(str(d))
                if i is None:
                    return None, None
                return xs(i), ymap(price)

            def draw_item(it, color, width=1.2):
                if not isinstance(it, dict):
                    return
                kind = it.get("kind")
                a = it.get("a") or {}
                b = it.get("b") or {}
                try:
                    pa, pb = float(a.get("price")), float(b.get("price"))
                except Exception:
                    return
                xa, ya = _x(a.get("date"), pa)
                xb, yb = _x(b.get("date"), pb)
                if xa is None or xb is None:
                    return
                pen = QtGui.QPen(QtGui.QColor(color), width)
                pen.setStyle(QtCore.Qt.PenStyle.DashLine)
                p.setPen(pen)
                if kind == "rect":
                    x0, x1 = sorted((xa, xb))
                    y0, y1 = sorted((ya, yb))
                    p.setBrush(QtGui.QColor(color).lighter(150))
                    p.setOpacity(0.10)
                    p.drawRect(QtCore.QRectF(x0, y0, x1 - x0, y1 - y0))
                    p.setOpacity(1.0)
                    p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
                else:
                    p.drawLine(QtCore.QPointF(xa, ya),
                               QtCore.QPointF(xb, yb))
                lab = it.get("label")
                if lab:
                    p.drawText(QtCore.QPointF(xa + 4, ya - 4), str(lab)[:16])

            for it in (self.user_lines or []):
                draw_item(it, C_DRAW, 1.4)
            ai = (self.res.get("ai_lines") or {}) if self.res else {}
            if self.show_ai_lines and ai:
                for lv in ai.get("levels") or []:
                    try:
                        pp = float(lv.get("price") or lv)
                        yy = ymap(pp)
                        p.setPen(QtGui.QPen(QtGui.QColor(C_GOLD), 1,
                                            QtCore.Qt.PenStyle.DashLine))
                        p.drawLine(int(self._geom["L"]), int(yy),
                                   int(self._geom["w"] - self._geom["R"]),
                                   int(yy))
                        if lv.get("label"):
                            p.drawText(QtCore.QPointF(
                                self._geom["L"] + 4, yy - 3),
                                str(lv.get("label"))[:12])
                    except Exception:
                        continue
                for seg in ai.get("segs") or []:
                    draw_item(seg, C_GOLD, 1.2)
                for zn in ai.get("zones") or []:
                    draw_item(zn, C_ACCENT, 1.0)
            auto = (self.res.get("auto_lines") or {}) if self.res else {}
            if self.show_auto_lines and auto:
                for lv in auto.get("lines") or []:
                    try:
                        pp = float(lv.get("price") or lv)
                        yy = ymap(pp)
                        p.setPen(QtGui.QPen(QtGui.QColor(C_ORANGE), 1,
                                            QtCore.Qt.PenStyle.DashDotLine))
                        p.drawLine(int(self._geom["L"]), int(yy),
                                   int(self._geom["w"] - self._geom["R"]),
                                   int(yy))
                    except Exception:
                        continue
                for seg in auto.get("segs") or []:
                    draw_item(seg, C_ORANGE, 1.0)
                for zn in auto.get("zones") or []:
                    draw_item(zn, C_BLUE, 1.0)

        def _paint_preview(self, p, d):
            a, b = d["a"], d["b"]
            pen = QtGui.QPen(QtGui.QColor(C_ACCENT), 1.5)
            pen.setStyle(QtCore.Qt.PenStyle.DashLine)
            p.setPen(pen)
            if d["kind"] == "rect":
                x0, x1 = sorted((a["x"], b["x"]))
                y0, y1 = sorted((a["y"], b["y"]))
                p.drawRect(QtCore.QRectF(x0, y0, x1 - x0, y1 - y0))
            else:
                p.drawLine(QtCore.QPointF(a["x"], a["y"]),
                           QtCore.QPointF(b["x"], b["y"]))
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
            self.gen += 1
            gen = self.gen
            self.name_lbl.setText("加载中...")
            self.main._start_analyze(full, pane=self, gen=gen)

        def on_res(self, res):
            self.res = res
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


    class SignalWinPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "信号胜率",
                             "当前策略回测 · 收益曲线指标 · 交易明细（与 Tk 同引擎）")
            self.btn = QtWidgets.QPushButton("计算胜率/收益曲线")
            self.btn.clicked.connect(self.run)
            self.top.addWidget(self.btn)
            self.top.addStretch(1)
            self.out = QtWidgets.QTextBrowser()
            self.body.addWidget(self.out, 1)

        def run(self):
            res = self.main.current_res()
            if not res:
                self.out.setPlainText("请先分析一只股票")
                return
            self.btn.setEnabled(False)
            self.out.setPlainText("后台计算中...")

            def work(prog):
                sg = _sg()
                rows = list(res["disp_rows"])
                if res.get("has_live") and rows:
                    rows = rows[:-1]
                if len(rows) > sg.ABL_BARS:
                    rows = rows[-sg.ABL_BARS:]
                strat = res.get("strategy") or {}
                rp = (strat.get("params")
                      or sg.CFG.RISK_PARAMS.get(res.get("risk_mode"))
                      or sg.CFG.risk_params())
                try:
                    ind = (sg.get_stock_info(res["full_code"]) or {}).get(
                        "industry") or ""
                except Exception:
                    ind = ""
                sigs = sg.strategy_signals_full(rows, strat, ind,
                                                full=res["full_code"])
                return sg.backtest_signals(rows, sigs, rp=rp,
                                           full=res["full_code"])

            w = Worker(work)
            w.progress.connect(self.main.status_msg)
            w.result.connect(self._done)
            w.error.connect(self._fail)
            w.finished.connect(lambda: self.btn.setEnabled(True))
            self.main._keep_worker(w)
            w.start()

        def _done(self, bt):
            if not bt:
                self.out.setPlainText("该策略在回测窗口内没有可回测交易（信号不足）")
                return
            lines = ["策略回测结果（全期/训练/验证三口径）"]
            for k, label in (("full", "全期"), ("train", "训练集"),
                             ("val", "验证集")):
                m = bt.get(k) if isinstance(bt.get(k), dict) else None
                if not m:
                    continue
                lines.append(
                    f"\n[{label}] 交易 {m.get('trades','-')} 笔 · "
                    f"已平仓 {m.get('closed','-')} · "
                    f"胜率 {((m.get('winrate') or 0)*100):.1f}% · "
                    f"区间收益 {((m.get('total') or 0)*100):+.1f}% · "
                    f"年化 {((m.get('ann') or 0)*100):+.1f}% · "
                    f"最大回撤 {((m.get('mdd') or 0)*100):.1f}% · "
                    f"盈亏比 {m.get('profit_loss',0):.2f}")
            det = bt.get("trades_detail") or {}
            rows = det.get("full") if isinstance(det, dict) else None
            if rows:
                lines.append("\n交易明细（全期，最近 40 笔）：")
                for trow in rows[-40:]:
                    try:
                        lines.append(
                            f"  {trow.get('entry_date')} {trow.get('entry_px')} "
                            f"→ {trow.get('exit_date') or '持仓'} "
                            f"{trow.get('exit_px')}  "
                            f"{float(trow.get('ret') or 0)*100:+.2f}%  "
                            f"{trow.get('reason') or ''}")
                    except Exception:
                        continue
            self.out.setPlainText("\n".join(lines))

        def _fail(self, msg):
            self.out.setPlainText("计算失败：" + msg)


    class FundamentalsPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "基本面信息",
                             "历史财报关键指标与规则分析（东财 F10）")
            self.code = QtWidgets.QLineEdit()
            self.code.setMaximumWidth(120)
            self.code.setPlaceholderText("代码")
            self.btn = QtWidgets.QPushButton("抓取财报并分析")
            self.btn.clicked.connect(self.fetch)
            self.top.addWidget(QtWidgets.QLabel("代码"))
            self.top.addWidget(self.code)
            self.top.addWidget(self.btn)
            self.top.addStretch(1)
            self.tbl = QtWidgets.QTableWidget(0, 12)
            self.tbl.setHorizontalHeaderLabels(
                ["报告期", "营收(亿)", "营收同比%", "净利(亿)",
                 "净利同比%", "扣非同比%", "EPS", "ROE%",
                 "毛利率%", "净利率%", "负债率%", "公告日"])
            self.body.addWidget(self.tbl, 1)
            self.txt = QtWidgets.QTextBrowser()
            self.txt.setMaximumHeight(160)
            self.body.addWidget(self.txt)

        def _cur_code(self):
            c = self.code.text().strip()
            if c:
                return c
            p = self.main.current_pane()
            return p.code if p else ""

        def fetch(self):
            code = self._cur_code()
            if not code:
                self.txt.setPlainText("请先输入代码或分析一只股票")
                return
            self.btn.setEnabled(False)

            def work(prog):
                sg = _sg()
                full = sg.normalize_code(code)
                rows = sg.fetch_f10_metrics(full, periods=8)
                return full, rows, sg.fundamentals_summary(full, rows)

            w = Worker(work)
            w.progress.connect(self.main.status_msg)
            w.result.connect(self._done)
            w.error.connect(lambda e: self.txt.setPlainText("获取失败：" + e))
            w.finished.connect(lambda: self.btn.setEnabled(True))
            self.main._keep_worker(w)
            w.start()

        def _done(self, pack):
            full, rows, summary = pack
            self.code.setText(full)
            self.tbl.setRowCount(len(rows))
            for i, r in enumerate(rows[:8]):
                vals = [
                    str(r.get("date_name") or r.get("notice") or "")[:10],
                    f"{(r.get('rev') or 0)/1e8:.2f}",
                    f"{r.get('rev_yoy') or 0:.2f}",
                    f"{(r.get('np') or 0)/1e8:.2f}",
                    f"{r.get('np_yoy') or 0:.2f}",
                    f"{r.get('kf_yoy') or 0:.2f}",
                    f"{r.get('eps') or 0:.3f}",
                    f"{r.get('roe') or 0:.2f}",
                    f"{r.get('gm') or 0:.2f}",
                    f"{r.get('nm') or 0:.2f}",
                    f"{r.get('debt') or 0:.2f}",
                    str(r.get("notice") or "")[:10],
                ]
                for j, val in enumerate(vals):
                    self.tbl.setItem(i, j, QtWidgets.QTableWidgetItem(val))
            self.txt.setPlainText(summary or "")


    class DataToolsPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "数据工具",
                             "代码表/自选缓存/quant消融/ETF 同步（后台执行）")
            btns = [
                ("刷新A股代码表", self._refresh_codes),
                ("更新自选缓存", self._prefetch_watch),
                ("同步 quant 消融", self._sync_quant),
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
            self.del_btn = QtWidgets.QPushButton("删除选中")
            self.del_btn.clicked.connect(self.delete_sel)
            for w in (self.refresh_btn, self.imp_btn, self.mkt,
                      self.bind_btn, self.del_btn):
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
        hoverCode = Signal(str)
        openCode = Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.data = None
            self.rects = []
            self._hover = None
            self.setMouseTracking(True)
            self.setMinimumSize(400, 260)

        def set_data(self, data):
            self.data = data
            self._hover = None
            self.update()

        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
            p.fillRect(self.rect(), QtGui.QColor(C_BG))
            W, H = self.width(), self.height()
            if not self.data:
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter,
                           "点击「刷新」加载热力图（当日需 Fuyao Key；5/20日走本地日K）")
                p.end()
                return
            sectors = self.data.get("sectors") or []
            self.rects = []
            if not sectors:
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter,
                           "无数据")
                p.end()
                return
            total = sum(max(0.0, float(s.get("mktcap") or 0)) for s in sectors)
            if total <= 0:
                total = float(len(sectors))
            # 简单 treemap：按市值降序，逐行铺满（squarify 简化版）
            x, y, w, h = 4.0, 4.0, W - 8.0, H - 8.0
            items = sorted(sectors, key=lambda s: -(s.get("mktcap") or 0))
            vals = [max(1.0, float(s.get("mktcap") or 1.0)) for s in items]
            # 横条分块（简单稳定且直观）：行业按市值比例切水平带，
            # 带内个股按市值比例分列，颜色按涨跌幅。
            remain = sum(vals)
            for sec, val in zip(items, vals):
                if remain <= 0:
                    break
                sh = max(14.0, (h * val / remain)) if len(items) > 1 else h
                if y + sh > y + h:
                    sh = max(10.0, h - (y - 4.0))
                stocks = sec.get("items") or []
                if not stocks:
                    remain -= val
                    continue
                cap_sum = sum(max(1.0, float(s.get("mktcap") or 1.0))
                              for s in stocks)
                sx = x
                for st in stocks:
                    sw = max(1.0, (W - 8.0) * max(
                        1.0, float(st.get("mktcap") or 1.0)) / cap_sum)
                    chg = float(st.get("chg") or 0.0)
                    if chg >= 0:
                        col = _mix(C_BG, C_UP, min(1.0, abs(chg) / 8.0))
                    else:
                        col = _mix(C_BG, C_DOWN, min(1.0, abs(chg) / 8.0))
                    r = QtCore.QRectF(sx, y, sw, sh)
                    p.fillRect(r, col)
                    p.setPen(QtGui.QPen(QtGui.QColor(C_BORDER), 0.5))
                    p.drawRect(r)
                    self.rects.append((r, st))
                    if sw > 44 and sh > 20:
                        p.setPen(QtGui.QColor(C_TITLE))
                        p.setFont(QtGui.QFont("Microsoft YaHei", 7))
                        p.drawText(r.adjusted(2, 1, -2, -1),
                                   QtCore.Qt.AlignmentFlag.AlignLeft
                                   | QtCore.Qt.AlignmentFlag.AlignTop,
                                   str(st.get("name") or st.get("code"))[:6]
                                   + f" {chg:+.1f}%")
                    sx += sw
                p.setPen(QtGui.QPen(QtGui.QColor(C_TITLE), 1))
                p.drawText(QtCore.QRectF(x + 4, y + 2, 160, 14),
                           QtCore.Qt.AlignmentFlag.AlignLeft,
                           f"{sec.get('name')} {float(sec.get('chg_cap') or 0):+.2f}%")
                y += sh
                remain -= val
            p.end()

        def mouseMoveEvent(self, e):
            pos = e.position()
            for r, st in reversed(self.rects):
                if r.contains(pos):
                    self.hoverCode.emit(
                        f"{st.get('name')} ({st.get('code')}) "
                        f"现价 {st.get('price')} 涨跌 {float(st.get('chg') or 0):+.2f}%"
                        f" 市值 {float(st.get('mktcap') or 0)/1e8:.1f}亿")
                    return
            self.hoverCode.emit("")

        def mouseDoubleClickEvent(self, e):
            pos = e.position()
            for r, st in reversed(self.rects):
                if r.contains(pos) and st.get("code"):
                    self.openCode.emit(str(st.get("code")))
                    return


    class HeatmapPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "热力图",
                             "全市场行业×个股矩形树图（面积=市值，红涨绿跌）")
            self.period = QtWidgets.QComboBox()
            self.period.addItems(["当日", "5日", "20日"])
            self.scope = QtWidgets.QComboBox()
            self.scope.addItems(["全市场", "自选股"])
            self.btn = QtWidgets.QPushButton("刷新")
            self.btn.clicked.connect(self.refresh)
            for w in (QtWidgets.QLabel("周期"), self.period,
                      QtWidgets.QLabel("范围"), self.scope, self.btn):
                self.top.addWidget(w)
            self.summary = QtWidgets.QLabel("")
            self.summary.setStyleSheet(f"color:{C_AXIS};")
            self.top.addWidget(self.summary, 1)
            self.canvas = HeatmapCanvas()
            self.canvas.openCode.connect(main.open_code)
            self.canvas.hoverCode.connect(main.status_msg)
            self.body.addWidget(self.canvas, 1)

        def refresh(self, auto=False):
            period = ("day", "5d", "20d")[self.period.currentIndex()]
            scope = "watch" if self.scope.currentIndex() == 1 else "all"
            codes = _load_ini_codes() if scope == "watch" else None
            self.btn.setEnabled(False)

            def work(prog):
                sg = _sg()
                return sg.fetch_fuyao_heatmap(period, codes=codes)

            w = Worker(work)
            w.progress.connect(self.main.status_msg)
            w.result.connect(self._done)
            w.error.connect(lambda e: (
                self.summary.setText("失败: " + str(e)[:100]),
                self.btn.setEnabled(True)))
            w.finished.connect(lambda: self.btn.setEnabled(True))
            self.main._keep_worker(w)
            w.start()

        def _done(self, data):
            self.canvas.set_data(data)
            s = data.get("summary") or {}
            self.summary.setText(
                f"{data.get('date','')} · {data.get('source','')} · "
                f"涨{s.get('up',0)}/跌{s.get('down',0)} "
                f"平均{float(s.get('avg') or 0):+.2f}% "
                f"中位{float(s.get('median') or 0):+.2f}%"
                + (f" · 成交额{float(s.get('turnover') or 0)/1e8:.0f}亿"
                   if s.get("turnover") else ""))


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

        def __init__(self, parent=None):
            super().__init__(parent)
            self.data = []
            self.boxes = []
            self.setMinimumSize(500, 300)

        def set_data(self, data):
            self.data = data or []
            self.update()

        def paintEvent(self, _e):
            p = QtGui.QPainter(self)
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
            cols = 1 if n == 1 else 2
            rows = 1 if n <= 2 else 2
            gap = 4
            tw = (W - gap * (cols + 1)) / cols
            th = (H - gap * (rows + 1)) / rows
            for i, item in enumerate(self.data):
                r, c = divmod(i, cols)
                x, y = gap + c * (tw + gap), gap + r * (th + gap)
                rect = QtCore.QRectF(x, y, tw, th)
                self.boxes.append((rect, item.get("code", "")))
                p.fillRect(rect, QtGui.QColor(C_PANEL))
                p.setPen(QtGui.QPen(QtGui.QColor(C_BORDER), 1))
                p.drawRect(rect)
                rows_d = item.get("rows") or []
                name = item.get("name") or item.get("code", "")
                p.setPen(QtGui.QColor(C_TITLE))
                p.setFont(QtGui.QFont("Microsoft YaHei", 8, QtGui.QFont.Weight.Bold))
                p.drawText(QtCore.QPointF(x + 6, y + 14),
                           f"{item.get('code','')} {name}"[:22])
                if not rows_d:
                    p.setPen(QtGui.QColor(C_AXIS))
                    p.drawText(rect, QtCore.Qt.AlignmentFlag.AlignCenter,
                               item.get("err") or "无日K数据")
                    continue
                closes = [float(b.get("close") or 0) for b in rows_d]
                hi = max(closes)
                lo = min(closes)
                if hi <= lo:
                    hi = lo + 1
                px0, px1 = x + 8, x + tw - 8
                py0, py1 = y + 22, y + th - 16
                path = QtGui.QPainterPath()
                for k, cl in enumerate(closes):
                    xx = px0 + (px1 - px0) * k / max(1, len(closes) - 1)
                    yy = py0 + (hi - cl) / (hi - lo) * (py1 - py0)
                    if k == 0:
                        path.moveTo(xx, yy)
                    else:
                        path.lineTo(xx, yy)
                col = C_UP if closes[-1] >= closes[0] else C_DOWN
                p.setPen(QtGui.QPen(QtGui.QColor(col), 1.5))
                p.drawPath(path)
                p.drawText(QtCore.QPointF(x + tw - 76, y + 14),
                           f"{closes[-1]:.2f}")
            p.end()

        def mouseDoubleClickEvent(self, e):
            pos = e.position()
            for r, code in self.boxes:
                if r.contains(pos) and code:
                    self.openCode.emit(code)
                    return


    class MultiChartPage(ToolPage):
        def __init__(self, main):
            super().__init__(main, "多股同屏",
                             "1/2/4 屏自选A股日K对比，双击打开主图")
            self.count_cb = QtWidgets.QComboBox()
            self.count_cb.addItems(["1屏", "2屏", "4屏"])
            self.count_cb.setCurrentIndex(2)
            self.btn = QtWidgets.QPushButton("刷新")
            self.btn.clicked.connect(self.refresh)
            self.prev_btn = QtWidgets.QPushButton("◀ 上页")
            self.next_btn = QtWidgets.QPushButton("下一页 ▶")
            self.prev_btn.clicked.connect(lambda: self.page(-1))
            self.next_btn.clicked.connect(lambda: self.page(1))
            for w in (QtWidgets.QLabel("数量"), self.count_cb,
                      self.prev_btn, self.next_btn, self.btn):
                self.top.addWidget(w)
            self.top.addStretch(1)
            self.offset = 0
            self.canvas = MultiChartCanvas()
            self.canvas.openCode.connect(main.open_code)
            self.body.addWidget(self.canvas, 1)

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
                return
            if self.offset > max(0, len(codes) - n):
                self.offset = 0
            use = codes[self.offset:self.offset + n]
            self.btn.setEnabled(False)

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
                        item["rows"] = sg.get_daily(full, min_bars=60) or []
                    except Exception as e:
                        item["err"] = str(e)[:60]
                    out.append(item)
                return out

            w = Worker(work)
            w.result.connect(self.canvas.set_data)
            w.error.connect(lambda e: self.main.status_msg("多股同屏失败: " + e))
            w.finished.connect(lambda: self.btn.setEnabled(True))
            self.main._keep_worker(w)
            w.start()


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
            self.views = {}
            for title, fn in (("涨停情绪", self._load_limit),
                              ("热股雷达", self._load_hot),
                              ("龙虎榜", self._load_dragon),
                              ("异动监控", self._load_anomaly)):
                w = QtWidgets.QWidget()
                l = QtWidgets.QVBoxLayout(w)
                h = QtWidgets.QHBoxLayout()
                b = QtWidgets.QPushButton("刷新")
                b.clicked.connect(fn)
                h.addWidget(b)
                if title == "热股雷达":
                    self.hot_period = QtWidgets.QComboBox()
                    self.hot_period.addItems(["24小时榜", "小时榜"])
                    h.addWidget(self.hot_period)
                if title == "龙虎榜":
                    self.dt_board = QtWidgets.QComboBox()
                    self.dt_board.addItems(["全部", "机构榜", "游资榜"])
                    h.addWidget(self.dt_board)
                h.addStretch(1)
                l.addLayout(h)
                tb = QtWidgets.QTextBrowser()
                l.addWidget(tb, 1)
                self.views[title] = tb
                sub.addTab(w, title)
            # 紧凑热力图子页（与 Tk 右侧 Fuyao 盘面一致）
            w_heat = QtWidgets.QWidget()
            lh = QtWidgets.QVBoxLayout(w_heat)
            hh = QtWidgets.QHBoxLayout()
            bh = QtWidgets.QPushButton("刷新")
            bh.clicked.connect(self._load_fy_heat)
            self.fy_heat_lbl = QtWidgets.QLabel("当日全市场热力图")
            self.fy_heat_lbl.setStyleSheet(f"color:{C_AXIS};")
            hh.addWidget(bh)
            hh.addWidget(self.fy_heat_lbl, 1)
            lh.addLayout(hh)
            self.fy_heat_canvas = HeatmapCanvas()
            self.fy_heat_canvas.openCode.connect(main.open_code)
            self.fy_heat_canvas.hoverCode.connect(main.status_msg)
            lh.addWidget(self.fy_heat_canvas, 1)
            sub.addTab(w_heat, "热力图")
            self.views["热力图"] = QtWidgets.QTextBrowser()
            self._loaded = set()
            sub.currentChanged.connect(self._tab_changed)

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

        def _run(self, title, fn, fmt):
            tb = self.views[title]

            def work(prog):
                return fn()

            w = Worker(work)
            w.result.connect(lambda r: tb.setPlainText(fmt(r)))
            w.error.connect(lambda e: tb.setPlainText("获取失败: " + str(e)))
            self.main._keep_worker(w)
            w.start()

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

        def _load_limit(self):
            def fmt(lo):
                sg = _sg()
                b = sg._ai_fy_limit_brief(lo, limit=20, pool="all")
                import json
                return json.dumps(b, ensure_ascii=False, indent=1)
            self._run("涨停情绪", lambda: _sg().fetch_fuyao_limit_overview(),
                      fmt)

        def _load_hot(self):
            per = "hour" if self.hot_period.currentIndex() == 1 else "day"

            def fmt(d):
                import json
                return json.dumps(d, ensure_ascii=False, indent=1)[:12000]
            self._run("热股雷达", lambda: _sg().fetch_fuyao_hot_radar(per, 30),
                      fmt)

        def _load_dragon(self):
            bt = ("all", "org", "hot_money")[self.dt_board.currentIndex()]

            def fmt(d):
                import json
                return json.dumps(d, ensure_ascii=False, indent=1)[:12000]
            self._run("龙虎榜", lambda: _sg().fetch_fuyao_dragon_tiger(bt), fmt)

        def _load_anomaly(self):
            codes = _load_ini_codes()

            def fmt(d):
                import json
                return json.dumps(d, ensure_ascii=False, indent=1)[:12000]
            self._run("异动监控",
                      lambda: _sg().fetch_fuyao_watchlist_anomaly(codes), fmt)


    # ---------------- 右侧栏面板 ----------------
    class PredictionPanel(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(0, 0, 0, 0)
            self.tb = QtWidgets.QTextBrowser()
            lay.addWidget(self.tb)
            self.tb.setHtml("<p style='color:#7f8ea1'>分析一只股票后显示预测参考</p>")

        def set_res(self, res):
            if not res:
                return
            try:
                sg = _sg()
                q = res.get("quote") or {}
                st = res.get("strategy") or {}
                tp = res.get("t_pred") or {}
                pred = res.get("pred") or {}
                L = []
                L.append(f"<h3 style='color:#ffd34d'>■ 当前策略</h3>"
                         f"<p>{st.get('label') or '多维评分·稳健(默认·未消融)'}</p>")
                L.append(f"<h4>■ {res.get('t_pred_label', '今日(T)收盘预测')}</h4>")
                cl = tp.get("cl") or {}
                for pp in (10, 50, 90):
                    if pp in cl:
                        L.append(f"<p>P{pp}: 收 {cl[pp]:.2f}  "
                                 f"高 {tp.get('hi', {}).get(pp, '-')}  "
                                 f"低 {tp.get('lo', {}).get(pp, '-')}</p>")
                L.append(f"<p>上行概率 {float(tp.get('up_prob') or 0)*100:.0f}%  "
                         f"样本 {res.get('src_n', '-')}/{len(res.get('samples') or [])}</p>")
                L.append(f"<p>大盘 {res.get('idx_chg_today')} · "
                         f"量比 {res.get('vr_now')} · 板块 "
                         f"{res.get('sector_name') or '-'} "
                         f"{res.get('sector_chg_today')}</p>")
                L.append(f"<h4>■ {res.get('next_label', '次日(T+1)')}预测</h4>")
                if pred:
                    L.append(f"<p>开 {pred.get('open')} 高 {pred.get('high')} "
                             f"低 {pred.get('low')} 收 {pred.get('close')}</p>")
                multi = res.get("multi_pred") or []
                if multi:
                    L.append("<h4>■ 多日预测</h4><table border=1 cellspacing=0 "
                             "cellpadding=2 style='border-color:#26384d'>"
                             "<tr><th>周期</th><th>收</th><th>高</th><th>低</th>"
                             "<th>上行%</th></tr>")
                    for mp in multi:
                        L.append(
                            f"<tr><td>{mp.get('label')}</td>"
                            f"<td>{mp.get('price_cl')}</td>"
                            f"<td>{mp.get('price_hi')}</td>"
                            f"<td>{mp.get('price_lo')}</td>"
                            f"<td>{float(mp.get('up_prob') or 0)*100:.0f}</td></tr>")
                    L.append("</table>")
                cp = res.get("chips")
                if cp:
                    L.append(f"<h4>■ 筹码参考</h4><p>平均成本 {cp.get('avg_cost')} "
                             f"获利盘 {float(cp.get('profit') or 0)*100:.0f}% "
                             f"90%区间 {cp.get('p5')}~{cp.get('p95')}</p>")
                act = res.get("action")
                if act:
                    L.append(f"<h4>■ 综合评估 {act.get('score', 0):+d} "
                             f"{act.get('verdict', '')}</h4><p>"
                             + "<br>".join(f"[{'信号'}] {a} {n}"
                                           for a, sc, n in (act.get("items") or []))
                             + "</p>")
                sigs = res.get("signals") or []
                if sigs:
                    L.append("<h4>■ 最近买卖信号</h4>")
                    for item in sigs[-8:]:
                        try:
                            _, day, typ, txt = item
                            col = C_UP if typ == "BUY" else C_DOWN
                            L.append(f"<p style='color:{col}'>"
                                     f"{day} [{typ}] {txt}</p>")
                        except Exception:
                            continue
                self.tb.setHtml("".join(L))
            except Exception as e:
                self.tb.setPlainText(f"预测参考渲染失败: {e}")


    class OrderBookPanel(QtWidgets.QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(2, 2, 2, 2)
            top = QtWidgets.QHBoxLayout()
            self.tb = QtWidgets.QTextBrowser()
            b = QtWidgets.QPushButton("刷新")
            b.clicked.connect(self.refresh)
            top.addWidget(QtWidgets.QLabel("盘口五档"))
            top.addStretch(1)
            top.addWidget(b)
            lay.addLayout(top)
            lay.addWidget(self.tb, 1)
            self.busy = False

        def refresh(self):
            if self.busy:
                return
            p = self.main.current_pane()
            if not p or not p.code:
                self.tb.setPlainText("先分析一只股票")
                return
            self.busy = True

            def work(prog):
                return _sg().fetch_order_book(p.code)

            w = Worker(work)
            w.result.connect(self._done)
            w.error.connect(lambda e: self.tb.setPlainText("盘口失败: " + e))
            w.finished.connect(lambda: setattr(self, "busy", False))
            self.main._keep_worker(w)
            w.start()

        def _done(self, d):
            if not d:
                self.tb.setPlainText("无盘口数据")
                return
            L = [f"{d.get('name','')} {d.get('code','')}  现价 {d.get('price','-')}",
                 f"昨收 {d.get('prev_close','-')} 今开 {d.get('open','-')} "
                 f"阶段 {d.get('phase','')}", "卖盘:"]
            for p, v in reversed(d.get("asks") or []):
                L.append(f"  卖 {p}  {v}")
            L.append("买盘:")
            for p, v in d.get("bids") or []:
                L.append(f"  买 {p}  {v}")
            self.tb.setPlainText("\n".join(L))


    class DataTablePanel(QtWidgets.QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(2, 2, 2, 2)
            self.tbl = QtWidgets.QTableWidget(0, 7)
            self.tbl.setHorizontalHeaderLabels(
                ["日期", "开", "高", "低", "收", "涨跌%", "量"])
            lay.addWidget(self.tbl)

        def set_view(self, res, view):
            self.tbl.setRowCount(0)
            if not res or not view:
                return
            bars = view.get("bars") or []
            rows = res.get("disp_rows") or []
            n_real = int(view.get("n_real") or len(bars))
            off = int(view.get("off") or 0)
            show = list(reversed(bars[:n_real]))[:150]
            self.tbl.setRowCount(len(show))
            for i, b in enumerate(show):
                gi = off + (n_real - 1 - i)
                pc = rows[gi - 1]["close"] if 0 < gi <= len(rows) else None
                try:
                    chg = (float(b["close"]) / pc - 1) * 100 if pc else 0.0
                except Exception:
                    chg = 0.0
                dt = str(b.get("date") or "")[5:10]
                vals = [dt,
                        f"{float(b.get('open') or 0):.2f}",
                        f"{float(b.get('high') or 0):.2f}",
                        f"{float(b.get('low') or 0):.2f}",
                        f"{float(b.get('close') or 0):.2f}",
                        f"{chg:+.2f}",
                        f"{float(b.get('vol') or 0):.0f}"]
                for j, v in enumerate(vals):
                    item = QtWidgets.QTableWidgetItem(v)
                    if j == 5:
                        item.setForeground(QtGui.QColor(C_UP if chg >= 0
                                                        else C_DOWN))
                    self.tbl.setItem(i, j, item)


    class AIPanel(QtWidgets.QWidget):
        def __init__(self, main):
            super().__init__()
            self.main = main
            self.agent = None
            self.last_ev = 0
            self._poll_timer = QtCore.QTimer(self)
            self._poll_timer.setInterval(250)
            self._poll_timer.timeout.connect(self._poll)
            lay = QtWidgets.QVBoxLayout(self)
            lay.setContentsMargins(4, 4, 4, 4)
            # 模型/选项行
            row = QtWidgets.QHBoxLayout()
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
            self.chat = QtWidgets.QTextBrowser()
            lay.addWidget(self.chat, 1)
            self.status = QtWidgets.QLabel("就绪")
            self.status.setStyleSheet(f"color:{C_AXIS};")
            lay.addWidget(self.status)
            inp_row = QtWidgets.QHBoxLayout()
            self.input = QtWidgets.QPlainTextEdit()
            self.input.setMaximumHeight(64)
            self.input.setPlaceholderText("输入问题；空内容发送=开始分析")
            self.send_btn = QtWidgets.QPushButton("发送")
            self.send_btn.clicked.connect(self.send)
            inp_row.addWidget(self.input, 1)
            inp_row.addWidget(self.send_btn)
            lay.addLayout(inp_row)
            btns = QtWidgets.QHBoxLayout()
            for text, fn in (("开始分析", lambda: self._quick("")),
                             ("ETF成分", self._quick_etf),
                             ("清空", self.clear)):
                b = QtWidgets.QPushButton(text)
                b.clicked.connect(fn)
                btns.addWidget(b)
            btns.addStretch(1)
            lay.addLayout(btns)
            self.chat.setHtml("<p style='color:#7f8ea1'>先分析或切换一只股票，再开始对话。</p>")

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
            self.input.setPlainText(text)
            self.send()

        def _quick_etf(self):
            self._quick("分析当前ETF的成分股，调用 get_etf_constituents，"
                        "给出权重/涨跌/量比要点与结论。")

        def send(self):
            if self.agent is None and not self._make_agent():
                return
            text = self.input.toPlainText().strip()
            self.input.clear()
            self.chat.append(
                f"<p style='color:{C_ACCENT}'><b>你</b> {text or '开始分析'}</p>")
            if not self.agent.send(text):
                return
            self.send_btn.setEnabled(False)
            self.status.setText("思考中...")
            self._poll_timer.start()

        def clear(self):
            if self.agent:
                self.agent.clear()
                self.agent = None
            self.chat.clear()
            self.chat.setHtml("<p style='color:#7f8ea1'>已清空</p>")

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
                        p.chart.update()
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
                        f"<details><summary style='color:{C_AXIS}'>思考</summary>"
                        f"<pre style='white-space:pre-wrap;color:{C_AXIS}'>"
                        f"{QtCore.Qt.DIRECTORY_SEPARATOR if False else ''}"
                        f"{str(txt)[:4000]}</pre></details>")
            elif typ == "tool":
                self.chat.append(
                    f"<span style='color:{C_ORANGE}'>· {d.get('name')}</span>")
            elif typ == "tool_done":
                self.chat.append(
                    f"<span style='color:{C_DOWN}'>· {d.get('name')} ✓</span>")
            elif typ == "table":
                cols = d.get("columns") or []
                rows = d.get("rows") or []
                html = "<table border=1 cellspacing=0 cellpadding=2>"
                html += "<tr>" + "".join(f"<th>{c}</th>" for c in cols) + "</tr>"
                for r in rows[:60]:
                    html += "<tr>" + "".join(f"<td>{x}</td>" for x in r) + "</tr>"
                html += "</table>"
                self.chat.append(html)
            elif typ == "assistant":
                content = str(d.get("content") or "")
                self.chat.append(
                    f"<p style='color:{C_TITLE}'><b>AI</b><br>"
                    f"{content.replace(chr(10), '<br>')}</p>")
                self.status.setText("完成")
            elif typ == "usage":
                u = d
                self.status.setText(
                    f"输入 {u.get('prompt_tokens',0):,} / "
                    f"输出 {u.get('completion_tokens',0):,} · "
                    f"缓存 {u.get('cache_rate',0):.1f}% · "
                    f"${u.get('cost_usd',0):.5f}")


    class SettingsDialog(QtWidgets.QDialog):
        def __init__(self, main):
            super().__init__(main)
            self.main = main
            self.setWindowTitle("设置")
            self.resize(820, 600)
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
            self._build_ind_page()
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
                "Qt 渲染模式固定暗色高对比；切换 Tkinter 兼容可完整使用旧主题/插件。")
            tip.setStyleSheet(f"color:{C_AXIS};")
            f.addRow(tip)

        def _build_pred_page(self):
            cp = _read_ini()
            f = self._page("预测参数")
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
            sg = _sg()
            f.addRow(QtWidgets.QLabel(
                f"股票形态相似度预测工具 v{getattr(sg, 'APP_VERSION', '?')}"))
            f.addRow(QtWidgets.QLabel(f"Qt 渲染后端：{_QT_BACKEND}"))
            f.addRow(QtWidgets.QLabel(
                "历史统计推断仅供研究参考，不构成任何投资建议。"))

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
                cp.read(INI_PATH, encoding="utf-8") if os.path.exists(INI_PATH) else None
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
            self._last_chart_page = None
            self._status_holder = QtWidgets.QLabel("就绪")
            cp = _read_ini()
            _mk = (cp.get("ui", "market", fallback="cn") or "cn").strip().lower()
            self._market_key = _mk if _mk in MARKET_LABELS else "cn"
            try:
                _sg().set_market_pool(self._market_key)
            except Exception:
                pass
            load_palette_from_ini()
            self.setWindowTitle(
                f"股票形态相似度预测工具 v{getattr(_sg(), 'APP_VERSION', '?')}"
                f" · Qt渲染({_QT_BACKEND})")
            self.resize(1500, 920)
            self._apply_style()
            self._build_ui()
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
            # 启动时打开首页或恢复自选首只
            codes = _load_ini_codes(self._market_key)
            if codes:
                self.code_edit.setText(codes[0])
                self._new_chart_tab(codes[0])
            else:
                self.open_home_tab()

        def _apply_style(self):
            self.setStyleSheet(
                f"QMainWindow,QWidget{{background:{C_BG};color:{C_TITLE};}}"
                f"QMenuBar{{background:{C_BG};color:{C_TITLE};}}"
                f"QMenuBar::item:selected{{background:{C_HOVER};}}"
                f"QMenu{{background:{C_PANEL};color:{C_TITLE};"
                f"border:1px solid {C_BORDER};}}"
                f"QMenu::item:selected{{background:{C_HOVER};}}"
                f"QToolBar{{background:{C_PANEL};border:0;spacing:4px;}}"
                f"QLineEdit,QSpinBox,QComboBox,QPlainTextEdit,QTextEdit{{"
                f"background:{C_FIELD};border:1px solid {C_BORDER};"
                f"padding:3px;color:{C_TITLE};}}"
                f"QPushButton{{background:{C_FIELD};border:1px solid {C_BORDER};"
                f"padding:4px 10px;color:{C_TITLE};}}"
                f"QPushButton:hover{{background:{C_HOVER};}}"
                f"QPushButton:checked{{background:{C_FIELD};"
                f"color:{C_ACCENT};border:1px solid {C_ACCENT};"
                f"font-weight:bold;}}"
                f"QTabWidget::pane{{border:1px solid {C_BORDER};}}"
                f"QTabBar::tab{{background:{C_PANEL};color:{C_TITLE};"
                f"padding:5px 12px;margin-right:2px;border:1px solid {C_BORDER};}}"
                f"QTabBar::tab:selected{{background:{C_PANEL};"
                f"color:{C_ACCENT};font-weight:bold;"
                f"border-bottom:2px solid {C_ACCENT};}}"
                f"QTabBar::tab:hover{{background:{C_HOVER};}}"
                f"QListWidget,QTableWidget,QTreeWidget,QTextBrowser{{"
                f"background:{C_PANEL};border:1px solid {C_BORDER};"
                f"alternate-background-color:{C_FIELD};}}"
                f"QHeaderView::section{{background:{C_FIELD};color:{C_TITLE};"
                f"border:1px solid {C_BORDER};padding:3px;}}"
                f"QSplitter::handle{{background:{C_BORDER};}}"
                f"QToolButton{{background:transparent;"
                f"border:1px solid transparent;padding:1px;}}"
                f"QToolButton:hover{{background:{C_HOVER};"
                f"border:1px solid {C_BORDER};}}"
                f"QToolButton:checked{{background:{C_FIELD};"
                f"border:1px solid {C_ACCENT};}}"
                f"QStatusBar{{background:{C_PANEL};color:{C_AXIS};}}")

        def _icon_button(self, parent, kind, tip, checkable=False,
                         color=None):
            btn = QtWidgets.QToolButton()
            btn.setIcon(self._make_icon(kind, color))
            btn.setToolTip(tip)
            btn.setAutoRaise(True)
            btn.setCheckable(bool(checkable))
            btn.setFixedSize(24, 24)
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
            widgets = [self.n_spin] + list(self.ma_checks.values()) + [
                self.chk_boll, self.chk_chips, self.chk_ailines,
                self.btn_auto_eye]
            for w in widgets:
                try:
                    w.blockSignals(True)
                except Exception:
                    pass
            try:
                self.n_spin.setValue(int(ch.show_n))
                for nn, c in self.ma_checks.items():
                    c.setChecked(bool(ch.show_ma.get(nn, True)))
                self.chk_boll.setChecked(bool(ch.show_boll))
                self.chk_chips.setChecked(bool(ch.show_chips))
                self.chk_ailines.setChecked(bool(ch.show_ai_lines))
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
            # v7.6.1：紧凑单行工具栏（对齐旧版布局，去掉冗余 1/2/4 按钮和
            # 第二行大按钮；分屏收进单个菜单，画线/自动线用图标按钮）
            tb = QtWidgets.QToolBar()
            tb.setMovable(False)
            tb.setFloatable(False)
            tb.setIconSize(QtCore.QSize(18, 18))
            tb.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.PreventContextMenu)
            self.addToolBar(tb)
            tb.addWidget(QtWidgets.QLabel("代码:"))
            self.code_edit = QtWidgets.QLineEdit("600519")
            self.code_edit.setFixedWidth(118)
            self.code_edit.returnPressed.connect(self._analyze_entry)
            tb.addWidget(self.code_edit)
            self.btn_run = QtWidgets.QPushButton("分析预测")
            self.btn_run.clicked.connect(self._analyze_entry)
            tb.addWidget(self.btn_run)
            # 分屏：单个菜单按钮（不浪费工具栏空间）
            self.btn_split = QtWidgets.QToolButton()
            self.btn_split.setText("分屏")
            self.btn_split.setPopupMode(
                QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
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
                    ("pencil", "直线工具：按下立即启用，主图左键拖拽连续画线"),
                    ("hline", "水平线工具：价格锁定在起点"),
                    ("rect", "方框工具：主图左键拖拽画方框")):
                b = self._icon_button(tb, "line" if kind == "pencil" else kind,
                                      tip, checkable=True)
                b.clicked.connect(lambda _=False, k=kind, b=b:
                                  self._arm_draw(k, b))
                if kind == "pencil":
                    self._btn_pencil = b
                else:
                    self._draw_btns[kind] = b
                tb.addWidget(b)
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
            self.market_cb.setFixedWidth(72)
            self.market_cb.setCurrentText(
                MARKET_LABELS.get(self._market_key, "A股"))
            self.market_cb.currentTextChanged.connect(self._market_changed)
            tb.addWidget(self.market_cb)
            tb.addWidget(QtWidgets.QLabel("周期:"))
            self.period_cb = QtWidgets.QComboBox()
            self.period_cb.addItems(MINUTE_VIEWS)
            self.period_cb.setFixedWidth(66)
            self.period_cb.currentTextChanged.connect(self._period_changed)
            tb.addWidget(self.period_cb)
            # 保留 K线数微调（紧凑）
            self.n_spin = QtWidgets.QSpinBox()
            self.n_spin.setRange(10, 800)
            self.n_spin.setValue(60)
            self.n_spin.setSingleStep(10)
            self.n_spin.setFixedWidth(58)
            self.n_spin.setToolTip("K线显示根数（滚轮缩放 10~800）")
            self.n_spin.valueChanged.connect(self._n_changed)
            tb.addWidget(self.n_spin)
            tb.addSeparator()
            self.ma_checks = {}
            for nn in (5, 20, 60):
                c = QtWidgets.QCheckBox(f"MA{nn}")
                c.setChecked(True)
                c.toggled.connect(lambda v, k=nn: self._ma_toggled(k, v))
                self.ma_checks[nn] = c
                tb.addWidget(c)
            self.chk_boll = QtWidgets.QCheckBox("BOLL")
            self.chk_boll.toggled.connect(
                lambda v: self._chart_flag("show_boll", v))
            tb.addWidget(self.chk_boll)
            self.chk_chips = QtWidgets.QCheckBox("筹码峰")
            self.chk_chips.toggled.connect(
                lambda v: self._chart_flag("show_chips", v))
            tb.addWidget(self.chk_chips)
            self.chk_ailines = QtWidgets.QCheckBox("AI线")
            self.chk_ailines.setChecked(True)
            self.chk_ailines.toggled.connect(
                lambda v: self._chart_flag("show_ai_lines", v))
            tb.addWidget(self.chk_ailines)
            self.tools_menu_btn = QtWidgets.QPushButton("工具")
            self.tools_menu_btn.clicked.connect(self._open_tools_menu)
            tb.addWidget(self.tools_menu_btn)
            self.btn_settings = QtWidgets.QPushButton("⚙设置")
            self.btn_settings.clicked.connect(self.open_settings)
            tb.addWidget(self.btn_settings)
            # 状态信息放 statusBar（节省一整行工具栏空间）
            self.info_lbl = QtWidgets.QLabel("输入代码如 002241 / 600519")
            self.info_lbl.setStyleSheet(f"color:{C_TITLE};")
            self.progress_lbl = QtWidgets.QLabel("")
            self.progress_lbl.setStyleSheet(f"color:{C_ACCENT};")
            self.hover_lbl = QtWidgets.QLabel("")
            self.hover_lbl.setStyleSheet(f"color:{C_ACCENT};")
            sb = self.statusBar()
            sb.addWidget(self.info_lbl, 1)
            sb.addPermanentWidget(self.progress_lbl)
            sb.addPermanentWidget(self.hover_lbl)

            outer = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical)
            self.setCentralWidget(outer)
            body = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
            outer.addWidget(body)
            # 左：自选池
            left = QtWidgets.QWidget()
            ll = QtWidgets.QVBoxLayout(left)
            ll.setContentsMargins(4, 4, 4, 4)
            ll.addWidget(QtWidgets.QLabel("自选池"))
            self.watch = QtWidgets.QTableWidget(0, 4)
            self.watch.setHorizontalHeaderLabels(["代码", "名称", "现价", "涨跌%"])
            self.watch.setSelectionBehavior(
                QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
            self.watch.setEditTriggers(
                QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            self.watch.horizontalHeader().setStretchLastSection(True)
            self.watch.cellDoubleClicked.connect(self._watch_pick)
            ll.addWidget(self.watch, 1)
            row = QtWidgets.QHBoxLayout()
            for text, fn in (("+ 加自选", self._watch_add),
                             ("- 删除", self._watch_del),
                             ("刷新", self._refresh_watch_quotes)):
                b = QtWidgets.QPushButton(text)
                b.clicked.connect(fn)
                row.addWidget(b)
            ll.addLayout(row)
            ll.addWidget(QtWidgets.QLabel("今日行业 / 指数"))
            self.sector_txt = QtWidgets.QTextBrowser()
            self.sector_txt.setMaximumHeight(200)
            ll.addWidget(self.sector_txt)
            left.setMinimumWidth(190)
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
            plus = QtWidgets.QPushButton("+")
            plus.setFixedWidth(28)
            plus.setToolTip("新建标签页（新标签页 / 超图表）")
            plus.clicked.connect(self.open_home_tab)
            self.tabs.setCornerWidget(plus, QtCore.Qt.Corner.TopRightCorner)
            body.addWidget(self.tabs)
            self._tab_meta = {}
            self._tool_widgets = {}
            self._chart_pages = []

            # 右：侧栏面板
            right = QtWidgets.QWidget()
            rl = QtWidgets.QVBoxLayout(right)
            rl.setContentsMargins(4, 4, 4, 4)
            rrow = QtWidgets.QHBoxLayout()
            self.rt_combo = QtWidgets.QComboBox()
            self.rt_combo.addItems(["预测参考", "盘口", "数据表格",
                                    "AI Agent", "Fuyao盘面", "画线指导"])
            self.rt_combo.currentTextChanged.connect(self._switch_rt)
            rrow.addWidget(self.rt_combo, 1)
            rl.addLayout(rrow)
            self.rt_stack = QtWidgets.QStackedWidget()
            rl.addWidget(self.rt_stack, 1)
            self.panel_pred = PredictionPanel()
            self.panel_ob = OrderBookPanel(self)
            self.panel_dt = DataTablePanel()
            self.panel_ai = AIPanel(self)
            self.panel_fy = FuyaoPage(self)
            self.panel_dg = DrawingGuidePage(self)
            for w in (self.panel_pred, self.panel_ob, self.panel_dt,
                      self.panel_ai, self.panel_fy, self.panel_dg):
                self.rt_stack.addWidget(w)
            right.setMinimumWidth(270)
            body.addWidget(right)
            body.setSizes([200, 1000, 320])
            log_wrap = QtWidgets.QWidget()
            llog = QtWidgets.QVBoxLayout(log_wrap)
            llog.setContentsMargins(4, 2, 4, 4)
            lhead = QtWidgets.QHBoxLayout()
            lhead.addWidget(QtWidgets.QLabel("运行日志"))
            lhead.addStretch(1)
            b_clear_log = QtWidgets.QPushButton("清空日志")
            b_clear_log.clicked.connect(lambda: self.log_view.clear())
            lhead.addWidget(b_clear_log)
            llog.addLayout(lhead)
            self.log_view = QtWidgets.QPlainTextEdit()
            self.log_view.setReadOnly(True)
            self.log_view.setMaximumBlockCount(3000)
            self.log_view.setMaximumHeight(150)
            llog.addWidget(self.log_view)
            outer.addWidget(log_wrap)
            outer.setSizes([820, 110])
            self.statusBar().showMessage("就绪")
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
            m_file = mb.addMenu("文件")
            a = QtGui.QAction("打开代码…", self)
            a.triggered.connect(lambda: self.code_edit.setFocus())
            m_file.addAction(a)
            m_file.addSeparator()
            m_file.addAction("退出", self.close)
            m_view = mb.addMenu("视图")
            for label in ("预测参考", "盘口", "数据表格", "AI Agent",
                          "Fuyao盘面", "画线指导"):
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
            m_help.addAction("关于", lambda: QtWidgets.QMessageBox.about(
                self, "关于",
                f"股票形态相似度预测工具 v{getattr(_sg(), 'APP_VERSION', '?')}\n"
                f"Qt 渲染后端: {_QT_BACKEND}\n"
                "原 Tkinter 兼容渲染模式可在 设置→外观 切换。\n"
                "历史统计推断仅供参考，不构成投资建议。"))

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
                    sh.activated.connect(fn)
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

        # ---------------- 标签页管理 ----------------
        def _add_tab(self, widget, title, kind, meta=None, replace_home=False):
            if replace_home:
                i = self.tabs.currentIndex()
                cur = self.tabs.widget(i)
                if cur is not None and (self._tab_meta.get(id(cur)) or {}).get("kind") == "home":
                    self.tabs.removeTab(i)
                    self._tab_meta.pop(id(cur), None)
                    cur.deleteLater()
            idx = self.tabs.addTab(widget, title)
            self._tab_meta[id(widget)] = {"kind": kind, **(meta or {})}
            self.tabs.setCurrentIndex(idx)
            return idx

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
            if key == "热力图":
                QtCore.QTimer.singleShot(80, w.refresh)
            elif key == "行业强度":
                QtCore.QTimer.singleShot(80, w.refresh)
            elif key == "多股同屏":
                QtCore.QTimer.singleShot(80, w.refresh)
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
            m.exec(self.tools_menu_btn.mapToGlobal(
                QtCore.QPoint(0, self.tools_menu_btn.height())))

        def _tab_changed(self, idx):
            w = self.tabs.widget(idx)
            if w is None:
                return
            meta = self._tab_meta.get(id(w)) or {}
            if meta.get("kind") == "chart":
                self._last_chart_page = w
                self._sync_active_chart()
            elif meta.get("kind") == "tool":
                key = meta.get("key")
                if key == "信号胜率" and hasattr(w, "run"):
                    pass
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
            q = res.get("quote") or {}
            self.code_edit.setText((res.get("full_code") or "")[2:])
            self._set_info(res)
            p = pane or self.current_pane()
            if p:
                try:
                    v = p.chart._get_view(p.chart._cur_n(), p.chart.pan)
                    self.panel_dt.set_view(res, v)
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
            self.info_lbl.setText(
                f"{q.get('name','')} ({res.get('full_code','')})  "
                f"昨收{prev:.2f} 现价{px:.2f}({chg:+.2f}%)  "
                f"量比{res.get('vr_now')}  板块 {res.get('sector_name') or '-'}")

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
                self, "重命名标签", "布局名：", text=self.tabs.tabText(idx))
            if ok and name.strip():
                w.name = name.strip()[:12]
                self.tabs.setTabText(idx, w.name)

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
                if obj is self.tabs.tabBar() and event.type() == \
                        QtCore.QEvent.Type.MouseButtonDblClick:
                    idx = obj.tabAt(event.position().toPoint())
                    if idx >= 0 and self._tab_kind(self.tabs.widget(idx)) == "chart":
                        self._rename_tab(idx)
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
                    self.watch.setItem(i, j, QtWidgets.QTableWidgetItem(val))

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
                    item.setForeground(QtGui.QColor(col))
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
            rows = list(p.res.get("disp_rows") or [])
            if len(rows) < 40:
                self.status_msg("K线不足，无法自动画线")
                return
            self.btn_auto.setEnabled(False)
            self.status_msg("自动画线计算中（多轮精修）...")

            def work(prog):
                import auto_lines
                bars_in = rows[-400:]
                return auto_lines.auto_draw(bars_in, rounds=3, max_bars=400)

            w = Worker(work)
            w.result.connect(lambda out: self._auto_draw_done(p, out))
            w.error.connect(lambda e: self.status_msg("自动画线失败: " + e))
            w.finished.connect(lambda: self.btn_auto.setEnabled(True))
            self._keep_worker(w)
            w.start()

        def _auto_draw_done(self, pane, out):
            if not out or not pane.res:
                self.status_msg("自动画线无结果")
                return
            pane.res["auto_lines"] = out
            pane.chart.show_auto_lines = True
            try:
                self.btn_auto_eye.blockSignals(True)
                self.btn_auto_eye.setChecked(True)
                self.btn_auto_eye.blockSignals(False)
            except Exception:
                pass
            pane.chart._cache_key = None
            pane.chart.update()
            self.log(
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
                self.progress_lbl.setText(str(msg)[:90])
            except Exception:
                pass

        def log(self, msg):
            try:
                self.log_view.appendPlainText(
                    f"[{time.strftime('%H:%M:%S')}] {msg}")
                self.status_msg(msg)
            except Exception:
                self.status_msg(msg)

        def closeEvent(self, e):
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
    """启动 Qt 渲染模式：纯黑全屏启动页（圆角Logo/克制进度）+ 主窗最大化。"""
    if not QT_AVAILABLE:
        return False
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(
        argv or sys.argv)
    try:
        app.setStyle("Fusion")
    except Exception:
        pass
    t0 = time.time()
    splash = StartupSplash()
    try:
        splash.showFullScreen()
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
