# -*- coding: utf-8 -*-
"""PySide6 渲染模式（v7.5.96，实验性 / 可选）。

保留原 Tkinter 界面为兼容渲染模式（默认），在 设置→外观→渲染模式 或
ini `[ui] renderer = pyside6|tk` 切换；未安装 PySide6（或启动失败）时
自动回退 Tkinter。本模块只复用 stock_gui.py 的分析/切片算法，不修改其
单一算法源地位；Qt 侧负责窗口、K线画布（QPainter 矢量绘制 + 缩放/拖拽
/右侧未来留白）与自选/摘要面板。
"""
from __future__ import annotations

import configparser
import os
import sys
import time

# 优先 PySide6；本地未装时允许 PyQt6 作为同 API 备选（仍属 Qt 渲染模式）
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


def backend_name() -> str:
    return _QT_BACKEND or "未安装"


def _sg():
    """取当前运行中的主模块（python stock_gui.py 时为 __main__），
    避免 Qt 模式二次 import stock_gui 重复初始化缓存/配置。"""
    for name in ("stock_gui", "__main__"):
        m = sys.modules.get(name)
        if m is not None and hasattr(m, "analyze") and hasattr(m, "slice_view"):
            return m
    import stock_gui as sg
    return sg


def _load_ini_codes():
    """读取自选池 A 股代码（不依赖 Tk）。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "stock_gui.ini")
    cp = configparser.ConfigParser()
    try:
        cp.read(path, encoding="utf-8")
        raw = cp.get("watchlist", "codes_cn", fallback="") or ""
        return [c.strip() for c in raw.split(",") if c.strip()]
    except Exception:
        return []


def _write_renderer_mode(mode: str) -> bool:
    """写入 ini [ui] renderer（不覆盖其它配置）。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "stock_gui.ini")
    cp = configparser.ConfigParser()
    try:
        cp.read(path, encoding="utf-8")
        if not cp.has_section("ui"):
            cp.add_section("ui")
        cp.set("ui", "renderer", "pyside6" if mode == "pyside6" else "tk")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            cp.write(f)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


if QT_AVAILABLE:
    # ------------------------------------------------------------------
    # 颜色/主题（与 Tk 暗色主题保持接近，便于跨渲染模式观感一致）
    # ------------------------------------------------------------------
    C_BG = "#0b1220"
    C_PANEL = "#111a26"
    C_FIELD = "#162131"
    C_GRID = "#1e2b3a"
    C_AXIS = "#7f8ea1"
    C_TITLE = "#e6edf5"
    C_UP = "#e8504f"
    C_DOWN = "#3cbe82"
    C_ACCENT = "#4da3ff"
    C_GOLD = "#ffd166"
    C_PRED = "#ffffff"
    C_MA = {5: "#ffb000", 10: "#00d4ff", 20: "#ff7ae0",
            60: "#ffee00"}

    class AnalyzeWorker(QtCore.QThread):
        done = Signal(object)
        failed = Signal(str)
        progress = Signal(str)

        def __init__(self, full):
            super().__init__()
            self.full = full

        def run(self):
            try:
                sg = _sg()

                def _p(msg):
                    try:
                        self.progress.emit(str(msg))
                    except Exception:
                        pass
                res = sg.analyze(self.full, progress=_p)
                self.done.emit(res)
            except Exception as e:
                self.failed.emit(f"{type(e).__name__}: {e}")


    class QtChartWidget(QtWidgets.QWidget):
        """QPainter 矢量K线：蜡烛+MA+成交量+预测幽灵+右侧未来留白。"""
        hoverChanged = Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.res = None
            self.show_n = 60
            self.pan = 0                 # >0 回看历史；<0 最新右侧留白
            self._drag = None
            self._hover = None
            self._geom = None
            self.setMinimumSize(520, 360)
            self.setMouseTracking(True)
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent,
                              True)

        def set_res(self, res):
            self.res = res or None
            self.pan = 0
            self._hover = None
            self.update()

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
            hi = max(0, total - 20)
            lo = -self._max_future(n)
            try:
                pan = int(round(float(pan)))
            except Exception:
                pan = 0
            return max(lo, min(pan, hi))

        # ---------------- 交互 ----------------
        def wheelEvent(self, e):
            if self.res is None:
                return
            d = e.angleDelta().y()
            if d == 0:
                return
            n0 = self._cur_n()
            step = max(5, int(n0 * 0.12))
            n = n0 - step if d > 0 else n0 + step
            n = max(10, min(800, int(n)))
            self.show_n = n
            self.pan = self._clamp_pan(self.pan, n)
            self.update()
            e.accept()

        def mousePressEvent(self, e):
            if e.button() == QtCore.Qt.MouseButton.LeftButton \
                    and self.res is not None:
                self._drag = {"x": e.position().x(), "pan": self.pan}
                self.setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)

        def mouseMoveEvent(self, e):
            pos = e.position()
            if self._drag is not None and self._geom:
                dx = pos.x() - self._drag["x"]
                bw = max(1e-6, self._geom["bw"])
                moved = int(dx / bw)
                np = self._clamp_pan(self._drag["pan"] + moved)
                if np != self.pan:
                    self.pan = np
                    self._hover = None
                    self.update()
                return
            if self.res is not None and self._geom:
                self._hover = (pos.x(), pos.y())
                self._update_hover_text(pos.x(), pos.y())
                self.update()

        def mouseReleaseEvent(self, e):
            if self._drag is not None:
                self._drag = None
                self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)

        def mouseDoubleClickEvent(self, e):
            if self.pan != 0:
                self.pan = 0
                self.update()

        def leaveEvent(self, e):
            self._hover = None
            self.hoverChanged.emit("")
            self.update()

        def _update_hover_text(self, x, y):
            g = self._geom or {}
            if not g:
                return
            L, R, T = g["L"], g["R"], g["T"]
            bw = g["bw"]
            n_slots = g["n_slots"]
            if not (L <= x <= g["w"] - R):
                self.hoverChanged.emit("")
                return
            idx = int((x - L) / max(1e-9, bw))
            idx = max(0, min(n_slots - 1, idx))
            v = g["view"]
            bars = v["bars"]
            if idx >= len(bars):
                self.hoverChanged.emit("")
                return
            b = bars[idx]
            try:
                px = float(b.get("close"))
            except Exception:
                self.hoverChanged.emit("")
                return
            self.hoverChanged.emit(
                f"{b.get('date','')}  开{float(b.get('open')):.2f} "
                f"高{float(b.get('high')):.2f} 低{float(b.get('low')):.2f} "
                f"收{px:.2f}  量{float(b.get('vol') or 0):.0f}")

        # ---------------- 绘制 ----------------
        def paintEvent(self, _ev):
            p = QtGui.QPainter(self)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            W, H = self.width(), self.height()
            p.fillRect(0, 0, W, H, QtGui.QColor(C_BG))
            if not self.res:
                p.setPen(QtGui.QColor(C_AXIS))
                p.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter,
                           "输入代码并点击「分析」加载K线\n"
                           "PySide6 渲染模式 · 滚轮缩放 · 拖拽平移/右侧留白")
                p.end()
                return
            n = self._cur_n()
            # 可读性上限：每根至少约 2px，与 Tk 兼容口径一致
            L, R, T, B = 64, 72, 18, 24
            cap = max(10, int(max(240, W - L - R) // 2))
            n = min(n, cap)
            pan = self._clamp_pan(self.pan, n)
            self.pan = pan
            try:
                sg = _sg()
                v = sg.slice_view(self.res, n, pan=pan)
            except Exception:
                p.end()
                return
            bars = v["bars"]
            if not bars:
                p.end()
                return
            n_slots = int(v.get("n_slots") or len(bars))
            vol_h = int((H - T - B) * 0.22)
            price_h = max(40, H - T - B - vol_h - 10)
            plot_w = max(40, W - L - R)
            bw = plot_w / max(1, n_slots)
            self._geom = {"w": W, "h": H, "L": L, "R": R, "T": T, "B": B,
                          "bw": bw, "n_slots": n_slots, "view": v}

            def xs(i):
                return L + bw * (i + 0.5)

            # 价格范围（真实K + 预测 + MA，不含未来空白）
            lows, highs = [], []
            for b in bars:
                try:
                    lows.append(float(b["low"]))
                    highs.append(float(b["high"]))
                except Exception:
                    continue
            for nn in (5, 20, 60):
                for val in (v["ma"].get(nn) or []):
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
                p.end()
                return
            lo, hi = min(lows), max(highs)
            pad = max((hi - lo) * 0.06, 0.01)
            lo, hi = lo - pad, hi + pad
            span = max(1e-9, hi - lo)

            def ymap(val):
                return T + (hi - float(val)) / span * price_h

            # 横向网格 + 价格刻度
            p.setFont(QtGui.QFont("Consolas", 8))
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
            # 纵向网格/日期
            step = max(1, n_slots // 8)
            for i in range(0, n_slots, step):
                x = xs(i)
                p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1,
                                    QtCore.Qt.PenStyle.DashLine))
                p.drawLine(int(x), int(T), int(x), int(H - B))
                ds = v["dates"][i] if i < len(v["dates"]) else ""
                if ds:
                    p.setPen(QtGui.QColor(C_AXIS))
                    p.drawText(QtCore.QRectF(x - 26, H - B + 4, 52, 16),
                               QtCore.Qt.AlignmentFlag.AlignCenter,
                               ds[5:10])

            # 成交量区
            vol_top = T + price_h + 12
            vols = v.get("vols") or []
            vmax = 0.0
            for val in vols:
                try:
                    if val is not None and float(val) > vmax:
                        vmax = float(val)
                except Exception:
                    pass
            vmax = vmax or 1.0
            p.setPen(QtGui.QPen(QtGui.QColor(C_GRID), 1))
            p.drawLine(int(L), int(vol_top), int(W - R), int(vol_top))
            for i, val in enumerate(vols):
                if val is None or i >= len(bars):
                    continue
                try:
                    b = bars[i]
                    up = float(b["close"]) >= float(b["open"])
                    hgt = max(1.0, float(val) / vmax * max(8, vol_h - 4))
                except Exception:
                    continue
                col = QtGui.QColor(C_UP if up else C_DOWN)
                p.fillRect(QtCore.QRectF(xs(i) - bw * 0.31,
                                         vol_top + (vol_h - hgt),
                                         max(1.0, bw * 0.62), hgt), col)

            # MA 折线（QPainterPath 一次绘制，跳过 None）
            for nn in (5, 20, 60):
                arr = v["ma"].get(nn) or []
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
                    pen = QtGui.QPen(QtGui.QColor(C_MA[nn]), 1.2)
                    p.setPen(pen)
                    p.drawPath(path)

            # K线/预测幽灵
            ghost_lab = ("T+1预测", "T日预测", "T+5预测", "T+10预测",
                         "今日(T)")
            cw = max(1.0, min(12.0, bw * 0.62))
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
            for i, b in enumerate(bars):
                try:
                    o = float(b["open"])
                    c = float(b["close"])
                    h = float(b["high"])
                    l = float(b["low"])
                except Exception:
                    continue
                x = xs(i)
                if str(b.get("date")) in ghost_lab:
                    pen = QtGui.QPen(QtGui.QColor(C_PRED), 1,
                                     QtCore.Qt.PenStyle.DashLine)
                    p.setPen(pen)
                    p.drawLine(QtCore.QPointF(x, ymap(h)),
                               QtCore.QPointF(x, ymap(l)))
                    p.drawRect(QtCore.QRectF(x - cw / 2, ymap(max(o, c)),
                                             cw, abs(ymap(o) - ymap(c))))
                    continue
                up = c >= o
                col = QtGui.QColor(C_UP if up else C_DOWN)
                pen = QtGui.QPen(col, 1)
                p.setPen(pen)
                p.drawLine(QtCore.QPointF(x, ymap(h)),
                           QtCore.QPointF(x, ymap(l)))
                y1, y2 = sorted((ymap(o), ymap(c)))
                if y2 - y1 < 1:
                    y2 = y1 + 1
                p.fillRect(QtCore.QRectF(x - cw / 2, y1, cw, y2 - y1), col)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

            # 最新现价标签
            pb_i = len(bars) - 1
            while pb_i >= 0 and str(bars[pb_i].get("date")) in ghost_lab:
                pb_i -= 1
            if pb_i >= 0:
                try:
                    lastc = float(bars[pb_i]["close"])
                    p.setPen(QtGui.QColor(C_ACCENT))
                    p.drawText(QtCore.QPointF(xs(pb_i), T - 4),
                               f"C:{lastc:.2f}")
                except Exception:
                    pass

            # 标题/说明
            st = (self.res.get("strategy") or {})
            q = self.res.get("quote") or {}
            head = (f"{q.get('name') or ''} {self.res.get('full_code') or ''}"
                    f"  {st.get('label') or '多维评分·稳健'}  "
                    f"K线 {n} 根")
            if pan < 0:
                head += f"  未来留白 +{-pan}格"
            p.setPen(QtGui.QColor(C_TITLE))
            p.setFont(QtGui.QFont("Microsoft YaHei", 9, QtGui.QFont.Weight.Bold))
            p.drawText(QtCore.QPointF(L, T - 4), head)

            # 十字光标
            if self._hover is not None:
                hx, hy = self._hover
                if L <= hx <= W - R and T <= hy <= H - B:
                    p.setPen(QtGui.QPen(QtGui.QColor(C_AXIS), 1,
                                        QtCore.Qt.PenStyle.DashLine))
                    p.drawLine(int(hx), int(T), int(hx), int(H - B))
                    p.drawLine(int(L), int(hy), int(W - R), int(hy))
            p.end()


    class MainWindow(QtWidgets.QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle(
                f"股票形态相似度预测工具 · Qt渲染({_QT_BACKEND})")
            self.resize(1440, 900)
            self.setStyleSheet(
                "QMainWindow,QWidget{background:#0b1220;color:#e6edf5;}"
                "QLineEdit{background:#162131;border:1px solid #26384d;"
                "padding:4px;color:#e6edf5;}"
                "QPushButton{background:#162131;border:1px solid #26384d;"
                "padding:5px 12px;color:#e6edf5;}"
                "QPushButton:hover{background:#22364d;}"
                "QListWidget{background:#111a26;border:1px solid #26384d;}"
                "QTextBrowser{background:#111a26;border:1px solid #26384d;}"
                "QStatusBar{background:#0b1220;color:#7f8ea1;}")
            self.res = None
            self.worker = None
            self._build_ui()
            self._load_watchlist()
            codes = [self.wl.item(i).text() for i in range(self.wl.count())]
            if codes:
                self.code_edit.setText(codes[0])
                self._analyze()

        def _build_ui(self):
            root = QtWidgets.QWidget()
            self.setCentralWidget(root)
            lay = QtWidgets.QVBoxLayout(root)
            lay.setContentsMargins(6, 6, 6, 4)
            bar = QtWidgets.QHBoxLayout()
            bar.addWidget(QtWidgets.QLabel("标的"))
            self.code_edit = QtWidgets.QLineEdit("600519")
            self.code_edit.setMaximumWidth(140)
            self.code_edit.returnPressed.connect(self._analyze)
            bar.addWidget(self.code_edit)
            self.btn_run = QtWidgets.QPushButton("分析")
            self.btn_run.clicked.connect(self._analyze)
            bar.addWidget(self.btn_run)
            self.status_lbl = QtWidgets.QLabel("就绪")
            self.status_lbl.setStyleSheet("color:#7f8ea1;")
            bar.addWidget(self.status_lbl, 1)
            mode = QtWidgets.QPushButton(f"渲染: {_QT_BACKEND}（Tk 兼容可选）")
            mode.clicked.connect(self._renderer_menu)
            bar.addWidget(mode)
            lay.addLayout(bar)

            split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
            lay.addWidget(split, 1)
            self.wl = QtWidgets.QListWidget()
            self.wl.setMaximumWidth(160)
            self.wl.itemClicked.connect(self._pick_watch)
            split.addWidget(self.wl)
            self.chart = QtChartWidget()
            self.chart.hoverChanged.connect(
                lambda s: self.statusBar().showMessage(s))
            split.addWidget(self.chart)
            self.info = QtWidgets.QTextBrowser()
            self.info.setMaximumWidth(340)
            split.addWidget(self.info)
            split.setStretchFactor(1, 1)
            self.setStatusBar(QtWidgets.QStatusBar())
            self._build_menu()

        def _build_menu(self):
            mb = self.menuBar()
            m_file = mb.addMenu("文件")
            m_file.addAction("退出", self.close)
            m_set = mb.addMenu("设置")
            m_set.addAction("使用 PySide6 渲染模式（重启生效）",
                            lambda: self._set_renderer("pyside6"))
            m_set.addAction("使用 Tkinter 兼容渲染模式（重启生效）",
                            lambda: self._set_renderer("tk"))

        def _renderer_menu(self):
            m = QtWidgets.QMenu(self)
            m.addAction("PySide6 渲染模式（重启生效）",
                        lambda: self._set_renderer("pyside6"))
            m.addAction("Tkinter 兼容模式（重启生效）",
                        lambda: self._set_renderer("tk"))
            m.exec(self.cursor().pos())

        def _set_renderer(self, mode):
            ok = _write_renderer_mode(mode)
            QtWidgets.QMessageBox.information(
                self, "渲染模式",
                ("已设置为 " + ("PySide6" if mode == "pyside6" else "Tkinter 兼容") +
                 " 渲染模式，重启程序后生效。")
                if ok else "写入 stock_gui.ini 失败")

        def _load_watchlist(self):
            for c in _load_ini_codes():
                self.wl.addItem(c)

        def _pick_watch(self, item):
            self.code_edit.setText(item.text())
            self._analyze()

        def _analyze(self):
            code = self.code_edit.text().strip()
            if not code or self.worker is not None:
                return
            try:
                sg = _sg()
                full = sg.normalize_code(code)
            except Exception as e:
                self.status_lbl.setText(f"代码有误: {e}")
                return
            self.btn_run.setEnabled(False)
            self.status_lbl.setText("分析中...")
            self.worker = AnalyzeWorker(full)
            self.worker.progress.connect(self.status_lbl.setText)
            self.worker.done.connect(self._done)
            self.worker.failed.connect(self._fail)
            self.worker.finished.connect(self._worker_end)
            self.worker.start()

        def _worker_end(self):
            self.worker = None
            self.btn_run.setEnabled(True)

        def _done(self, res):
            self.res = res
            self.chart.set_res(res)
            q = res.get("quote") or {}
            self.code_edit.setText(
                (res.get("full_code") or "")[2:] if
                (res.get("full_code") or "")[:2] in ("sh", "sz", "bj")
                else (res.get("full_code") or self.code_edit.text()))
            st = res.get("strategy") or {}
            tp = res.get("t_pred") or {}
            pred = res.get("pred") or {}
            sigs = res.get("signals") or []
            lines = [
                f"<h3>{q.get('name','')} ({(res.get('full_code') or '')})</h3>",
                f"现价 <b>{q.get('price','-')}</b> · 昨收 {res.get('prev_close','-')}",
                f"策略：<b>{st.get('label') or '多维评分·稳健'}</b>",
                f"量比 {res.get('vr_now') if res.get('vr_now') is not None else '-'}"
                f"（{res.get('cur_regime') or '-'}）",
                f"板块：{res.get('sector_name') or '-'} "
                f"{res.get('sector_chg_today') if res.get('sector_chg_today') is not None else '-'}",
                "<hr>",
            ]
            try:
                cl = (tp.get("cl") or {})
                if cl:
                    lines.append(
                        f"<b>今日预测</b> P50={cl.get(50)} "
                        f"区间 {cl.get(10)}~{cl.get(90)}"
                        f" 上行概率 {float(tp.get('up_prob') or 0)*100:.0f}%")
                if pred:
                    lines.append(
                        f"<b>T+1 预测</b> 开{pred.get('open')} "
                        f"高{pred.get('high')} 低{pred.get('low')} "
                        f"收{pred.get('close')}")
            except Exception:
                pass
            lines.append("<hr><b>近期信号</b>")
            for item in sigs[-10:]:
                try:
                    _i, d, typ, txt = item
                    lines.append(
                        f"<span style='color:"
                        f"{'#e8504f' if typ == 'BUY' else '#3cbe82'}'>"
                        f"[{typ}] {d} {txt}</span>")
                except Exception:
                    continue
            self.info.setHtml("<br>".join(lines))
            self.status_lbl.setText(
                f"完成 {time.strftime('%H:%M:%S')} · "
                f"渲染后端 {_QT_BACKEND}")

        def _fail(self, msg):
            self.status_lbl.setText("分析失败")
            QtWidgets.QMessageBox.warning(self, "分析失败", msg)


def run(argv=None):
    """启动 Qt 渲染模式；不可用时返回 False 让调用方回退 Tkinter。"""
    if not QT_AVAILABLE:
        return False
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(
        argv or sys.argv)
    win = MainWindow()
    win.show()
    app.exec()
    return True


if __name__ == "__main__":
    if not run():
        raise SystemExit("PySide6 未安装：请 pip install PySide6")
