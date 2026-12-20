#!/usr/bin/env bash
# setup_deps.sh - 一键依赖安装（Linux / macOS；Windows 用 setup_deps.bat）
# 用法：bash setup_deps.sh [任意传给 setup_deps.py 的参数]
#   bash setup_deps.sh              # 创建/复用 .venv 并安装全部依赖
#   bash setup_deps.sh --skip-qt    # 不装 PySide6
#   bash setup_deps.sh --check      # 只体检
set -u
cd "$(dirname "$0")" || exit 1

PY=""
for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then PY="$cand"; break; fi
done
if [ -z "$PY" ]; then
    echo "[错误] 未找到 Python 3。请先安装 Python 3.10+："
    echo "       Debian/Ubuntu: sudo apt install python3 python3-venv python3-pip"
    echo "       Fedora:        sudo dnf install python3 python3-pip"
    echo "       Arch:          sudo pacman -S python"
    echo "       macOS:         brew install python"
    exit 127
fi
exec "$PY" setup_deps.py "$@"
