@echo off
rem setup_deps.bat - 一键依赖安装（Windows；Linux/macOS 用 setup_deps.sh）
rem 用法：双击，或 setup_deps.bat [任意传给 setup_deps.py 的参数]
rem   setup_deps.bat              / 创建或复用 .venv 并安装全部依赖
rem   setup_deps.bat --skip-qt    / 不装 PySide6
rem   setup_deps.bat --check      / 只体检
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo [错误] 未找到 Python。请从 https://www.python.org/downloads/ 安装 Python 3.10+，
    echo        安装时勾选 "Add python.exe to PATH"，然后重新运行本脚本。
    echo.
    pause
    exit /b 9009
)

%PY% setup_deps.py %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (
    echo 依赖已就绪。可用 .venv\Scripts\python.exe stock_gui.py 启动界面。
) else (
    echo 安装未完成（退出码 %RC%）。请查看上方提示。
)
if "%~1"=="" pause
exit /b %RC%
