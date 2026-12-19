#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_cli.py - 从 stock_gui.py 自动生成独立单文件版 stock_predict.py

stock_gui.py 是唯一算法源。本脚本做三件事：
  1. 把缓存层（原 stock_cache.py 的内容，现已内嵌在 stock_gui.py 里）抽出
  2. 抽出算法主体（QT_URL 起，到 slice_view 前止，不含任何 tkinter 代码）
  3. 拼上 CLI 专属代码（推送/命令行入口），写出 stock_predict.py

改完 stock_gui.py 的算法后运行： python build_cli.py
"""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
GUI_PATH = os.path.join(HERE, "stock_gui.py")
CLI_PATH = os.path.join(HERE, "stock_predict.py")

CLI_HEADER = '''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""股票形态相似度预测 · 命令行版（不依赖 stock_gui.py；sm701 外接算法
需 external/ 与主文件同目录，数据/模型仍在仓库外）

与 stock_gui.py 共用同一套分析算法（由 build_cli.py 自动生成）：
价格形态 + 量能状态 + 大盘 + 板块 + 同行业 + 同市值层 多级加权匹配，
多算法消融选策略（10 类信号，训练/验证切分防过拟合）。
内建 SQLite 缓存（stock_cache.db），同行业/同市值层样本池只回填一次。
K线源自动切换：quant机 -> 腾讯(多域名容灾) -> 通达信 -> 新浪 -> 同花顺 -> 东财
-> Fuyao(可选，需配置 Key；A股/ETF/指数，国内期货日K兜底)；源链可在设置→
数据源调整/添加自定义源（ini [data]）；失效域自动熔断/自愈；支持代理。
每日拉取诊断：stock_fetch.log（缓存命中/拉取原因/命中源/耗时）。

用法：python stock_predict.py [--push] [--refresh-cache] [--refresh-etf] [--backfill]
                             [--clean] [--research] [--v4 [--v4-limit N]]
                             [--tiers [--tier 稳健|均衡|激进|test] [--ai-tier]]
                             [--tiers-backtest] [--universe all|main|etf|all_etf]
                             [股票代码]
  --push           分析完成后把报告推送到 Pi 量化系统收件箱（ai-quant）
  --refresh-cache  刷新全市场代码表/市值分层（约1分钟，7天有效）
  --refresh-etf    刷新东财 ETF/LOF 代码表并回填历史日K（约1500只，10~25分钟）
  --backfill       全市场深历史日K回填（目标=max(950, 设置内最大拉取样本量)，断点续传）
  --clean          数据清洗（结构异常/除权残留/退市/粘性，扫描+修复）
  --research       全A研究报告：各算法 IC/胜率/年化/回撤 跨股聚合
  --v4             v4.0 全A研究：Walk-Forward自适应ML + 三档风险回测 + 消融
  --tiers          组合档位：输出最新目标持仓/闸门状态（默认稳定三档）
  --tier 名称       显式指定档位（稳健|均衡|激进；v7.3.0 起 test 档已删除）
  --ai-tier        荐股前由AI在稳定三档内选一档
  --universe       标的池：all(全A不含ETF，默认)/main(沪深主板)/etf(仅ETF)/all_etf(全A含ETF)
  --tiers-backtest 组合回测摘要（默认稳定三档）
  --picks-backtest v6.1.5 荐股收益回测（逐笔口径，按风险偏好；--tier 过滤）
  --picks-seg      荐股回测区间：full(默认)/val/bull/2024/2025...

sm701 外接算法（v7.3.0；v7.4.0 兼容新克隆）：适配层在
             external/sm701_ext.py；sm701 目录（数据+模型）保存在仓库外，
             git 不分发。默认自动查找桌面 sm701 (副本) 与原目录（Windows
             实测桌面/OneDrive 重定向均可）；也可用 SM70_DIR / SM70_DB /
             SM70_MODEL / SM70_PRED（兼容 SM701_*）或 ini [predict]
             sm701_dir 覆盖。行情库兼容 sm701 原生表与桌面
             global_daily.db；模型 CRLF/缺失预测文件均可自动降级。A 股
             作为候选参加单股消融（ini [predict] sm701_ablation=0 可关）；
             hk/us/futures/crypto 由市场策略链直出买卖点（sm701_ext=0 则
             只看行情）。crypto 日K/盘中缓存按 UTC 切日，副本库落后时
             自动用 Yahoo 补齐最新已完成段（v7.5.2）。
"""

'''

CLI_IMPORTS = '''
import atexit
import configparser
import datetime
import heapq
import json
import logging
import math
import os
import random
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler

try:
    import numpy as np            # 数值加速（缺失时自动退回纯Python）
except ImportError:
    np = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

CACHE_OK = True      # 缓存层已内嵌，恒可用

'''

CLI_MAIN_MARKER = "# ==================== 以下为 CLI 专属 ===================="


def _need(src, marker, what):
    """锚点存在性检查：缺失时给出明确报错（而不是 ValueError: substring not found）。"""
    if marker not in src:
        raise SystemExit(f"锚点缺失（{what}）：{marker!r}；"
                         "算法块结构被改动时请同步更新 build_cli.py")
    return src.index(marker)


def extract(src, start_marker, end_marker):
    i = _need(src, start_marker, "起始")
    j = _need(src[i:], end_marker, "结束") + i
    if j <= i:
        raise SystemExit(f"锚点顺序错误：{start_marker!r} 应在 {end_marker!r} 之前")
    return src[i:j]


def extract_cache_block(gui_src):
    """缓存层：GUI 内嵌段，从 CACHE_OK = True 后的缓存标记到 QT_URL 前。"""
    start = _need(gui_src, "# ================= 内嵌缓存层", "缓存块")
    end = _need(gui_src[start:], "QT_URL = ", "缓存块结束") + start
    return gui_src[start:end]


def extract_algo_block(gui_src):
    """算法主体：QT_URL 起，slice_view 前止；并入 AI 客户端块
    （deepseek_chat 起，GUI 专属 _load_sm_brand_logo 前止，供 CLI --ai
    急救与模型列表使用）。v7.5.33：结束锚原为 class App:，会把
    _load_sm_brand_logo/_EmbedWin 等 GUI 段（tk 引用）混入生成物导致
    import 期 NameError，改用首个 GUI 专属符号作锚。"""
    block = extract(gui_src, "QT_URL = ", "def slice_view")
    ai = extract(gui_src, "# ================= AI 客户端",
                 "def _load_sm_brand_logo")
    return block + "\n\n" + ai


def extract_cli_tail(old_cli_src):
    """CLI 专属：build_payload 起到文件尾（清洗掉旧的外部模块引用）。"""
    tail = old_cli_src[old_cli_src.index("def build_payload"):]
    tail = re.sub(r"\bsca\.", "", tail)
    tail = re.sub(r"\b(sca|sc) is not None", "True", tail)
    return tail


def main():
    with open(GUI_PATH, encoding="utf-8") as f:
        gui_src = f.read()
    if not os.path.exists(CLI_PATH):
        raise SystemExit("缺少 %s：CLI 专属尾部只能从既有生成物提取" % CLI_PATH)
    with open(CLI_PATH, encoding="utf-8") as f:
        old_cli = f.read()
    _need(old_cli, "def build_payload", "CLI 专属尾部")

    cache_start = _need(gui_src, "# ================= 内嵌缓存层", "缓存块")
    cache_end = _need(gui_src[cache_start:], "QT_URL = ", "缓存块结束") \
        + cache_start
    algo_start = _need(gui_src, "QT_URL = ", "算法块起始")
    if cache_end > algo_start:
        raise SystemExit("缓存块与算法块区间重叠，拒绝生成")

    cache_block = extract_cache_block(gui_src)
    algo_block = extract_algo_block(gui_src)

    # 算法块里不应有 tkinter 残留
    if "tkinter" in algo_block:
        raise SystemExit("算法块混入了 tkinter 代码")
    # v7.5.33：tk./ImageTk 引用同样属 GUI（import 期 NameError 回归防护）
    if re.search(r"\btk\.|ImageTk", algo_block):
        raise SystemExit("算法块混入了 tk/ImageTk GUI 代码")

    cli_tail = extract_cli_tail(old_cli)

    out = (CLI_HEADER + CLI_IMPORTS + "\n" + cache_block + "\n\n"
           + algo_block.rstrip() + "\n\n"
           + CLI_MAIN_MARKER + "\n\n" + cli_tail)
    # 写入前先做语法校验，避免生成物被写坏
    try:
        compile(out, CLI_PATH, "exec")
    except SyntaxError as e:
        raise SystemExit("生成结果语法错误，未写入: %s" % e)
    tmp = CLI_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(out)
    os.replace(tmp, CLI_PATH)
    print("已生成 %s (%.1f KB, 算法+缓存内嵌；sm701 需 external/ 同目录)"
          % (CLI_PATH, len(out.encode("utf-8")) / 1024))


if __name__ == "__main__":
    main()
