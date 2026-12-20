#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""setup_deps.py - 一键修复依赖（Windows / Linux / macOS 通用，纯标准库）

流程：
  1. 复用已有的 `.venv`；没有就用当前 Python 创建（`--system` 跳过虚拟环境）；
  2. 用目标解释器的 pip 安装 `requirements-client.txt`
     （numpy / pandas / scipy / scikit-learn / lightgbm / duckdb / PySide6）；
     失败自动换国内镜像重试（默认源 → 清华 → 阿里云，`--no-mirror` 关闭）；
  3. 装完逐个 import 自检，报告 OK / 缺失 / 版本；
  4. Linux 缺 tk 或 Qt 平台插件加载失败时给出系统级排查提示（不自动 sudo）。

用法：
  python setup_deps.py                    # 一键创建/复用 .venv 并安装全部依赖
  python setup_deps.py --check            # 只体检，不安装
  python setup_deps.py --skip-qt          # 不装 PySide6（仅核心算法依赖）
  python setup_deps.py --no-mirror        # 只用 pip 默认源（切换镜像重试关闭）
  python setup_deps.py --pip-args "-i https://mirror/simple"
  python setup_deps.py --venv D:/stockenv # 指定虚拟环境目录
  python setup_deps.py --system           # 直接装到当前 Python
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REQ_FILE = os.path.join(HERE, "requirements-client.txt")
DEFAULT_VENV = os.path.join(HERE, ".venv")
IS_WIN = os.name == "nt"

# 可选包（缺失不阻断，装不上不算失败）→ 校验用 import 名
OPTIONAL_IMPORT = {"pyside6", "pyqt6"}
# 镜像轮换顺序（失败自动下一个）；第一个为 pip 默认源
MIRRORS = [
    ("默认源", []),
    ("清华源", ["-i", "https://pypi.tuna.tsinghua.edu.cn/simple"]),
    ("阿里云源", ["-i", "https://mirrors.aliyun.com/pypi/simple"]),
]

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def say(msg=""):
    print(msg, flush=True)


def venv_python(venv_dir):
    """虚拟环境内的 python 路径；不存在返回 None。"""
    cands = ([os.path.join(venv_dir, "Scripts", "python.exe"),
              os.path.join(venv_dir, "Scripts", "python")] if IS_WIN else
             [os.path.join(venv_dir, "bin", "python3"),
              os.path.join(venv_dir, "bin", "python")])
    for p in cands:
        if os.path.exists(p):
            return p
    return None


def in_venv():
    """当前解释器是否运行在虚拟环境内。"""
    return (hasattr(sys, "real_prefix")
            or getattr(sys, "base_prefix", sys.prefix) != sys.prefix)


def parse_requirements():
    """解析 requirements-client.txt → [(pip 包名, import 名, 版本约束)]。"""
    alias = {"scikit-learn": "sklearn", "pyside6": "PySide6",
             "pyqt6": "PyQt6", "pillow": "PIL", "opencv-python": "cv2"}
    out = []
    if not os.path.exists(REQ_FILE):
        return out
    with open(REQ_FILE, encoding="utf-8") as f:
        for ln in f:
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            for sep in (">=", "==", "~=", "<="):
                if sep in s:
                    name, ver = s.split(sep, 1)
                    name, need = name.strip(), sep + ver.strip()
                    break
            else:
                name, need = s, ""
            imp = alias.get(name.lower(), name.replace("-", "_"))
            out.append((name, imp, need))
    return out


def is_optional(name):
    return name.lower() in OPTIONAL_IMPORT


def probe_interpreter(py):
    """在 py 这个解释器里 import 全部依赖，返回 {pip名: [ok, 版本/错误]}。"""
    code = r"""
import importlib, json, sys
out = {}
for pip_name, imp in json.loads(sys.argv[1]):
    try:
        m = importlib.import_module(imp)
        out[pip_name] = [True, str(getattr(m, "__version__", "") or "")]
    except Exception as e:
        out[pip_name] = [False, f"{type(e).__name__}: {e}"]
print("__DEPS_JSON__" + json.dumps(out, ensure_ascii=False))
"""
    items = [[n, i] for n, i, _ in parse_requirements()]
    try:
        r = subprocess.run([py, "-c", code, json.dumps(items)],
                           capture_output=True, text=True, timeout=180)
    except Exception as e:
        say(f"[体检] 自检子进程失败：{e}")
        return None
    for ln in (r.stdout or "").splitlines():
        if ln.startswith("__DEPS_JSON__"):
            try:
                return json.loads(ln[len("__DEPS_JSON__"):])
            except Exception:
                pass
    say("[体检] 自检输出解析失败：")
    say(((r.stderr or "") + (r.stdout or ""))[-500:])
    return None


def print_status(res):
    say("\n[体检] 依赖状态：")
    for name, _, need in parse_requirements():
        ok, info = res.get(name, [False, "未知"])
        tag = "（可选）" if is_optional(name) else ""
        if ok:
            say(f"  [OK]   {name}{tag} {need} → {info or '已安装'}")
        else:
            say(f"  [缺失] {name}{tag} {need} ← {info}")
    return [n for n, (ok, _) in res.items() if not ok]


def check_python_version():
    if sys.version_info < (3, 10):
        say(f"[错误] 需要 Python 3.10+，当前 {platform.python_version()}；"
            "请从 https://www.python.org/downloads/ 安装新版后重试。")
        return False
    return True


def make_venv(venv_dir, base_py):
    """创建虚拟环境；已存在直接复用。返回可用 python 路径或 None。"""
    py = venv_python(venv_dir)
    if py:
        say(f"[环境] 复用已有虚拟环境：{venv_dir}")
        return py
    say(f"[环境] 创建虚拟环境：{venv_dir}")
    try:
        r = subprocess.run([base_py, "-m", "venv", venv_dir])
    except Exception as e:
        say(f"[错误] 创建虚拟环境失败：{e}")
        return None
    if r.returncode != 0:
        say("[错误] 创建虚拟环境失败。")
        say("       Linux 缺少 venv 模块：sudo apt install python3-venv "
            "（Fedora: python3-virtualenv，Arch: python-virtualenv）")
        return None
    py = venv_python(venv_dir)
    if not py:
        say("[错误] 虚拟环境已创建但找不到 python 解释器。")
    return py


def has_pip(py):
    try:
        return subprocess.run([py, "-m", "pip", "--version"],
                              stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 0
    except Exception:
        return False


def ensure_pip(py):
    if has_pip(py):
        return True
    say("[pip] 未检测到 pip，尝试 ensurepip 引导…")
    try:
        if subprocess.run([py, "-m", "ensurepip", "--upgrade"]).returncode == 0 \
                and has_pip(py):
            return True
    except Exception as e:
        say(f"[pip] ensurepip 失败：{e}")
    say("[错误] 没有可用的 pip；Linux 可先 `sudo apt install python3-pip`。")
    return False


def write_req_without_qt(path):
    kept = []
    with open(REQ_FILE, encoding="utf-8") as f:
        for ln in f:
            s = ln.strip()
            if s and not s.startswith("#") and not is_optional(s.split(">")[0]
                                                                 .split("=")[0]
                                                                 .split("<")[0]):
                kept.append(ln)
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(kept)


def pip_install(py, extra_pip, skip_qt, use_mirrors):
    """pip 安装依赖，失败换镜像重试。返回是否成功。"""
    if not os.path.exists(REQ_FILE):
        say(f"[错误] 找不到依赖清单：{REQ_FILE}")
        return False
    req_path = REQ_FILE
    tmp_path = None
    if skip_qt:
        fd, tmp_path = tempfile.mkstemp(prefix="stock_req_", suffix=".txt")
        os.close(fd)
        write_req_without_qt(tmp_path)
        req_path = tmp_path
        say("[pip] --skip-qt：跳过 PySide6/PyQt6")
    try:
        base = [py, "-m", "pip", "install", "--disable-pip-version-check",
                "-r", req_path] + list(extra_pip)
        user_has_index = any(a in ("-i", "--index-url", "--extra-index-url")
                             or a.startswith(("-i=", "--index-url="))
                             for a in extra_pip)
        attempts = MIRRORS if (use_mirrors and not user_has_index) else \
            [MIRRORS[0]]
        for i, (label, extra) in enumerate(attempts):
            cmd = base + extra
            say(f"\n[pip] 使用{label}安装依赖（第 {i + 1}/{len(attempts)} 次）…")
            say("      " + " ".join(cmd))
            if subprocess.run(cmd).returncode == 0:
                return True
            if i + 1 < len(attempts):
                say(f"[pip] {label}失败，自动换镜像重试…")
        return False
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def system_hints(py, res):
    say("\n[下一步] 启动方式：")
    say(f"  GUI:  {py} stock_gui.py")
    say(f"  CLI:  {py} stock_predict.py 600519")
    if IS_WIN:
        say("  说明：Windows 请用上面的完整路径（虚拟环境里的 python）；")
        say("        PySide6 依赖 VC++ 运行库（Win10+ 一般已自带）。")
        return
    say("  说明：Linux/macOS 请用上面虚拟环境里的 python 启动。")
    if res and not res.get("PySide6", [True])[0]:
        say("  没装 PySide6 会自动用 Tkinter 兼容界面；Tk 也缺时：")
        say("    Debian/Ubuntu: sudo apt install python3-tk")
        say("    Fedora:        sudo dnf install python3-tkinter")
        say("    Arch:          sudo pacman -S tk")
        say("    macOS:         brew install python-tk")
    elif res:
        say("  Qt 报 'could not load the Qt platform plugin \"xcb\"' 时：")
        say("    Debian/Ubuntu: sudo apt install libxcb-cursor0 libxkbcommon-x11-0 "
            "libegl1 libgl1")
        say("    Wayland 下异常可试：QT_QPA_PLATFORM=xcb " + py + " stock_gui.py")
    say("  基础功能（数据/CLI）纯标准库即可跑，缺包只影响界面/引擎/回测。")


def cmd_check(args):
    if args.system:
        py = sys.executable
    else:
        # 优先体检即将使用的 venv；不存在则退回当前（或 venv 内）解释器
        py = venv_python(args.venv) or sys.executable
    say(f"[体检] 解释器：{py}")
    res = probe_interpreter(py)
    if res is None:
        return 2
    missing = print_status(res)
    hard = [m for m in missing if not is_optional(m)]
    if not missing:
        say("\n[完成] 全部依赖已就绪。")
        system_hints(py, res)
        return 0
    if not hard:
        say("\n[完成] 核心依赖已就绪（仅可选包未装）。")
        system_hints(py, res)
        return 0
    say(f"\n[缺失] {', '.join(hard)} → 运行 `python setup_deps.py` 自动安装。")
    return 1


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="一键创建虚拟环境并安装/修复 stock-analyzer 依赖（Win/Linux 通用）")
    ap.add_argument("--venv", default=DEFAULT_VENV,
                    help="虚拟环境目录（默认项目下 .venv）")
    ap.add_argument("--system", action="store_true",
                    help="不建虚拟环境，直接装到当前 Python")
    ap.add_argument("--check", action="store_true", help="只体检，不安装")
    ap.add_argument("--skip-qt", action="store_true",
                    help="不安装 PySide6（仅核心算法依赖）")
    ap.add_argument("--no-mirror", action="store_true",
                    help="只用 pip 默认源，失败不自动换国内镜像")
    ap.add_argument("--pip-args", default="",
                    help="追加给 pip 的参数（空格分隔，如 \"-i 自定义源 --proxy ...\"）")
    args = ap.parse_args(argv)
    extra_pip = args.pip_args.split()

    say(f"stock-analyzer 依赖一键安装 · Python {platform.python_version()} "
        f"on {platform.system()}")

    if args.check:
        return cmd_check(args)

    if not check_python_version():
        return 2

    if args.system:
        py = sys.executable
        say(f"[环境] 使用当前 Python：{py}")
    else:
        py = venv_python(args.venv)
        if not py:
            if in_venv():
                # 已经在某个虚拟环境里（如默认 .venv），直接装进当前环境
                py = sys.executable
                say(f"[环境] 使用当前虚拟环境：{py}")
            else:
                py = make_venv(args.venv, sys.executable)
                if not py:
                    say("       可加 --system 直接装到当前 Python。")
                    return 2
        else:
            say(f"[环境] 复用已有虚拟环境：{args.venv}")
    say(f"[目标] 解释器：{py}")

    if not ensure_pip(py):
        return 2

    if not pip_install(py, extra_pip, args.skip_qt, not args.no_mirror):
        say("\n[失败] 依赖安装未成功。常见原因：")
        say("  - 网络/代理：设置 HTTP_PROXY/HTTPS_PROXY，或 --pip-args \"--proxy ...\"；")
        say("  - 镜像：已自动轮换默认/清华/阿里云源仍失败时，检查网络或防火墙；")
        say("  - 权限/磁盘：换虚拟环境目录 --venv ~/stock_venv；")
        say("  - 只要基础功能可加 --skip-qt 跳过界面库。")
        return 1

    res = probe_interpreter(py)
    if res is None:
        return 1
    missing = print_status(res)
    hard = [m for m in missing if not is_optional(m)]
    if hard:
        say(f"\n[警告] 装完后仍缺失：{', '.join(hard)}；可重试或换个镜像再试。")
        return 1
    say("\n[完成] 依赖安装完成。")
    system_hints(py, res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
