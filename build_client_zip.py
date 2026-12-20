#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_client_zip.py - 生成客户端压缩包（dist/stock-analyzer-client-<日期>.zip）

客户端包 = 运行所需最小集合：GUI/CLI（含 v6.1 三档引擎与 AI 客户端）+ 插件 +
配置模板 + 说明/许可。**默认不含 stock_cache.db**（行情库体积大，
客户端首启联网回填）；需要离线库时加 --with-db。
sm70x 只打包 external/ 适配层与关于页品牌图；私有特征工程/模型/预测数据
永不进包，打包后自动做文件名与特征名双重自检（v7.3.5；v7.5.2 扩到
sm701/sm702 全系列）。

--with-db 时默认先 VACUUM 压缩数据库（需约 2 倍空闲磁盘），
可用 --no-vacuum 跳过。

用法：
  python build_client_zip.py
  python build_client_zip.py --no-vacuum --out dist/custom.zip
"""
import argparse
import os
import re
import sqlite3
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(HERE, "dist")
DB = os.path.join(HERE, "stock_cache.db")
FILES = [
    "stock_gui.py", "stock_predict.py", "stock_launcher.py", "auto_lines.py",
    "ablation_quant.py", "stock_store.py", "stock_qt.py",
    "tools/migrate_bars.py",
    "README.md", "LICENSE", "PLUGIN_API.md", "requirements-client.txt",
    "CHANGELOG.md",
    "setup_deps.py", "setup_deps.sh", "setup_deps.bat",
]
PLUGIN_DIR = "plugins"
PLUGIN_FILES = ["__init__.py", "api.py", "base.py", "trade_log.py",
                "paper_trading.py", "price_alert.py", "position_calc.py",
                "market_clock.py"]
# sm701 外接算法适配层（v7.3.0；数据/模型不入包——客户端自备桌面 sm701 目录）
EXT_DIR = "external"
EXT_FILES = ["__init__.py", "sm701_ext.py", "sm701_cloud.py",
             "sm701_quality.py"]
# 关于页品牌图（v7.5.2；仅外接模型存在时显示，不是模型/数据）
ASSET_DIR = "assets"
ASSET_FILES = ["smlogo.png"]

# 私有因子/模型/预测文件禁止入包（v7.3.5 安全自检；sm70x 目录永远只在仓库外）
# v7.5.2：正则从 sm701 扩到 sm70x 全系列（sm701/sm702/…），并补行情库名。
PRIVATE_NAME_RE = re.compile(
    r"(^|/)(sm70[0-9]*[^/]*/|sm70[0-9]*\.(?:db|txt)|features_tech\.json|"
    r"prod_[^/]*_tech\.txt|valid_predictions[^/]*\.csv(?:\.gz)?$|"
    r"lgbm_model\.txt|lgbm_train_backtest\.py|global_daily[^/]*\.db|"
    r"crypto_(?:daily|hourly)[^/]*\.db)", re.I)
# 适配层只保留“如何接入”，不打包任何私有特征名/模型内容
PRIVATE_TEXT_MARKERS = (
    b"r_ret5", b"r_ma20r", b"r_rsi14", b"r_vr20",
    b"r_vol20", b"r_logvol", b"updays20", b"bollpos",
    b"num_tree_per_iteration=",     # 改名 LightGBM 文本模型头部（v7.5.2）
)


def app_version():
    """从 stock_gui.py 读 APP_VERSION（用于包名；失败则退化为纯日期）。"""
    try:
        with open(os.path.join(HERE, "stock_gui.py"), encoding="utf-8") as f:
            m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', f.read())
        return m.group(1) if m else ""
    except Exception:
        return ""

# 客户端配置模板：**绝不打包本地 stock_gui.ini**（内含 API Key / 代理等私有配置）。
# 发布包只放这份空 Key 模板，用户首次启动自行填写。
INI_TEMPLATE = """[watchlist]
codes = sz000725

[ui]
last = 000725
theme = dark
updown = red_up

[deepseek]
api_key =
api_key_source = ini
model = claude-haiku-5-5
base_url = https://opencode.ai/inference/go/openai/v1
web_search = 1

[ollama]
enabled = 1
base_url = http://localhost:11434/v1
model = qwen3:4b
api_key =

[picks]
ai_auto_tier = 0
risk_pref = 均衡
universe = all
industries =
boards =
"""


def vacuum(db):
    con = sqlite3.connect(db, timeout=60)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        t0 = time.time()
        con.execute("VACUUM")
        con.commit()
        print(f"VACUUM 完成 {time.time() - t0:.0f}s")
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-vacuum", action="store_true")
    ap.add_argument("--with-db", action="store_true",
                    help="把本地日K库 stock_cache.db 打进客户端包（默认不含）")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    if args.with_db and not os.path.exists(DB):
        raise SystemExit("缺少 stock_cache.db（--with-db 需要）")
    if args.with_db and not args.no_vacuum:
        vacuum(DB)
    ver = app_version()
    out = args.out or os.path.join(
        DIST, f"stock-analyzer-client-{('v' + ver + '-') if ver else ''}"
              f"{time.strftime('%Y%m%d')}.zip")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    t0 = time.time()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in FILES:
            p = os.path.join(HERE, f)
            if os.path.exists(p):
                z.write(p, f)
                print(f"  + {f}")
        for f in PLUGIN_FILES:
            p = os.path.join(HERE, PLUGIN_DIR, f)
            if os.path.exists(p):
                z.write(p, f"{PLUGIN_DIR}/{f}")
                print(f"  + {PLUGIN_DIR}/{f}")
        for f in EXT_FILES:
            p = os.path.join(HERE, EXT_DIR, f)
            if os.path.exists(p):
                z.write(p, f"{EXT_DIR}/{f}")
                print(f"  + {EXT_DIR}/{f}")
        for f in ASSET_FILES:
            p = os.path.join(HERE, ASSET_DIR, f)
            if os.path.exists(p):
                z.write(p, f"{ASSET_DIR}/{f}")
                print(f"  + {ASSET_DIR}/{f}")
        # 只写空 Key 模板（安全：本地 ini 含 API Key，绝不入包）
        z.writestr("stock_gui.ini", INI_TEMPLATE)
        print("  + stock_gui.ini（空 Key 模板，非本地配置）")
        if args.with_db:
            z.write(DB, "stock_cache.db")
            print("  + stock_cache.db")
    # 打包后自检：全包扫描，确认没有任何 API Key 痕迹
    # （兼容 sk- / sk_ / oc_sk_ 前缀；v7.5.2 修正模板误留 Key）
    import re as _re
    key_re = _re.compile(r"(?:oc_)?sk[-_][A-Za-z0-9_\-]{16,}")
    with zipfile.ZipFile(out) as z:
        for name in z.namelist():
            if name == "stock_cache.db":
                continue
            try:
                txt = z.read(name).decode("utf-8", "ignore")
            except Exception:
                continue
            if key_re.search(txt):
                os.remove(out)
                raise SystemExit(
                    f"安全检查失败：{name} 内疑似含 API Key，已删除产物并终止发布")
    # v7.3.5：私有因子/模型/预测文件安全自检（名称 + 适配层特征名残留）
    with zipfile.ZipFile(out) as z:
        for name in z.namelist():
            if PRIVATE_NAME_RE.search(name):
                os.remove(out)
                raise SystemExit(
                    f"安全检查失败：包内含私有模型/因子文件 {name}，已删除产物")
            if name == "stock_cache.db":
                continue
            try:
                raw = z.read(name)
            except Exception:
                continue
            for marker in PRIVATE_TEXT_MARKERS:
                if marker in raw:
                    os.remove(out)
                    raise SystemExit(
                        f"安全检查失败：{name} 内疑似含私有特征名 "
                        f"{marker.decode()}，已删除产物并终止发布")
    print("  安全自检通过：包内无 API Key、无 sm701 私有模型/特征文件")
    print(f"写入 {out}（{os.path.getsize(out)/1e6:.0f} MB，"
          f"{time.time() - t0:.0f}s）")


if __name__ == "__main__":
    main()
