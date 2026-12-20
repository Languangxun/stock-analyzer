#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GUI 启动路由（v7.7.8）。

桌面/dock 快捷方式统一指向本文件，不再先启动 stock_gui.py 再由其转 Qt：
- 按 --renderer / STOCK_RENDERER / ini [ui] renderer 选择渲染器；
- Qt 路径直接调用 stock_qt.run()，不先经过 stock_gui.main() 的路由；
- Tk 路径直接调用 stock_gui.run_tk()；
- Qt 不可用或启动异常时自动回退 Tkinter 兼容模式。
"""
from __future__ import annotations

import configparser
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
INI_PATH = os.path.join(HERE, "stock_gui.ini")


def configured_renderer(argv=None):
    """读取渲染模式：--renderer / STOCK_RENDERER / ini [ui] renderer。"""
    args = list(sys.argv if argv is None else argv)
    try:
        for i, a in enumerate(args):
            if a == "--renderer" and i + 1 < len(args):
                v = str(args[i + 1]).strip().lower()
                return "pyside6" if v in ("pyside6", "qt", "pyside") else "tk"
            if a.startswith("--renderer="):
                v = a.split("=", 1)[1].strip().lower()
                return "pyside6" if v in ("pyside6", "qt", "pyside") else "tk"
        env = (os.environ.get("STOCK_RENDERER") or "").strip().lower()
        if env:
            return "pyside6" if env in ("pyside6", "qt", "pyside") else "tk"
    except Exception:
        pass
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        v = str(cp.get("ui", "renderer", fallback="tk")
                or "tk").strip().lower()
        return "pyside6" if v in ("pyside6", "qt", "pyside") else "tk"
    except Exception:
        return "tk"


def _strip_renderer_args(argv):
    """去掉 --renderer 参数，避免传给 Qt/Tk 解析。"""
    out = [argv[0]] if argv else []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--renderer":
            i += 2
            continue
        if a.startswith("--renderer="):
            i += 1
            continue
        out.append(a)
        i += 1
    return out


def main(argv=None):
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    argv = list(sys.argv if argv is None else argv)
    mode = configured_renderer(argv)
    clean = _strip_renderer_args(argv)
    if mode == "pyside6":
        msg = ""
        try:
            import stock_qt
            if stock_qt.run(clean):
                return
            msg = ("PySide6 渲染模式不可用（后端："
                   f"{stock_qt.backend_name()}），已回退 Tkinter 兼容模式")
        except Exception as e:
            msg = f"PySide6 渲染模式启动失败，已回退 Tkinter 兼容模式：{e}"
        try:
            print(msg, file=sys.stderr)
        except Exception:
            pass
    import stock_gui
    stock_gui.run_tk()


if __name__ == "__main__":
    main()
