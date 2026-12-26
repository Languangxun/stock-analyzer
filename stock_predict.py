#!/usr/bin/env python3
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


# ================= 内嵌缓存层（原 stock_cache.py，单文件化）
# 库路径：环境变量 STOCK_DB 可指向另一份库（研究/回测隔离用，避免与正在
# 运行的 GUI 争用主库）；缺省仍是项目目录内 stock_cache.db
DB_PATH = (os.environ.get("STOCK_DB") or "").strip() or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "stock_cache.db")
INI_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "stock_gui.ini")


def _write_ini_atomic(cp, path=None):
    """原子写 ini（P0-5）：tmp + os.replace，断电/被杀不再截断配置。"""
    path = path or INI_PATH
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        cp.write(f)
        f.flush()
        try:
            os.fsync(f.fileno())
        except Exception:
            pass
    os.replace(tmp, path)


def desktop_dir():
    """Windows 桌面真实目录（报告导出/品牌图/画线 PDF 查找共用）。

    OneDrive「桌面备份」开启后真实桌面在 ~/OneDrive/Desktop（中文系统
    常为 ~/OneDrive/桌面），expanduser("~") 拼 Desktop/桌面 都猜不中——
    Windows 走 SHGetFolderPathW(CSIDL_DESKTOPDIRECTORY) 取实测值，再按
    OneDrive 环境变量/标准桌面目录兜底；都不可用回退 ~。结果缓存。
    """
    cands = _DESKTOP_DIR_CACHE
    if cands:
        return cands[0]
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(260)
            if ctypes.windll.shell32.SHGetFolderPathW(
                    None, 0x00, None, 0, buf) == 0 and buf.value:
                cands.append(buf.value)
        except Exception:
            pass
        for env in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            od = (os.environ.get(env) or "").strip()
            if od:
                cands.extend((os.path.join(od, "桌面"),
                              os.path.join(od, "Desktop")))
    home = os.path.expanduser("~")
    cands.append(os.path.join(home, "Desktop"))
    cands.append(os.path.join(home, "桌面"))
    cands.append(home)
    for p in cands:
        try:
            if p and os.path.isdir(p):
                _DESKTOP_DIR_CACHE[:] = [p]
                return p
        except OSError:
            continue
    _DESKTOP_DIR_CACHE[:] = [home]
    return home


_DESKTOP_DIR_CACHE = []        # desktop_dir() 实测缓存（首个=已验证存在）

# ---- 日志（#10）：文件 INFO+（滚动5MBx2），控制台 WARNING+ ----
from logging.handlers import RotatingFileHandler  # noqa: E402

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "stock_gui.log")
# 数据层专项日志（诊断"1.7G缓存为何还联网拉取"）：只记缓存判定/拉取/数据源，
# 不落通用噪声，独立滚动2MBx2；不想看时直接删文件即可（会自动重建）。
FETCH_LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "stock_fetch.log")
log = logging.getLogger("stock")
flog = logging.getLogger("stock.fetch")     # 缓存/拉取/源诊断


def setup_logging():
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s %(threadName)s %(name)s %(message)s")
    try:
        fh = RotatingFileHandler(LOG_PATH, maxBytes=5 * 1024 * 1024,
                                 backupCount=2, encoding="utf-8")
        fh.setFormatter(fmt)
        fh.setLevel(logging.INFO)
        log.addHandler(fh)
    except OSError:
        pass                      # 文件不可写时退化为仅控制台
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.setLevel(logging.WARNING)
    log.addHandler(sh)
    # 拉取诊断日志：独立文件，不向 stock_gui.log 冒泡
    flog.setLevel(logging.INFO)
    flog.propagate = False
    if not flog.handlers:
        try:
            fh2 = RotatingFileHandler(FETCH_LOG_PATH,
                                      maxBytes=2 * 1024 * 1024,
                                      backupCount=2, encoding="utf-8")
            fh2.setFormatter(fmt)
            fh2.setLevel(logging.INFO)
            flog.addHandler(fh2)
        except OSError:
            flog.addHandler(logging.NullHandler())
    return log


setup_logging()

# 应用版本号（回测产物目录/关于/UA 共用；2026-12-12 审计修复批:期货today口径/图标hover/配对缓存/重试去重）
APP_VERSION = "7.8.1"


# ---- 缓存/拉取统计：定期汇总，回答"缓存够新为何还联网" ----
_FSTAT = {"calls": 0, "hit": 0, "stale": 0, "anomaly": 0, "empty": 0,
          "neg": 0, "pull_ok": 0, "pull_fail": 0, "pull_rows": 0}
_FSTAT_LOCK = threading.Lock()
_FSTAT_EVERY = 200              # 每 N 次 get_daily 打一行汇总


def _fstat_inc(key, n=1):
    with _FSTAT_LOCK:
        _FSTAT[key] = _FSTAT.get(key, 0) + n


def _fstat_log(force=False):
    """输出缓存命中/联网拉取累计统计（force=True 时忽略采样间隔）。"""
    with _FSTAT_LOCK:
        s = dict(_FSTAT)
    if s["calls"] == 0:
        return
    if not force and s["calls"] % _FSTAT_EVERY:
        return
    flog.info("统计: 调用=%d 直读缓存=%d 过期拉取=%d 异常拉取=%d 无缓存=%d "
              "负缓存=%d | 联网成功=%d 失败=%d 入库根数=%d",
              s["calls"], s["hit"], s["stale"], s["anomaly"],
              s["empty"], s["neg"], s["pull_ok"], s["pull_fail"],
              s["pull_rows"])


try:
    atexit.register(_fstat_log, True)   # 退出时落最后一行累计统计
except Exception:
    pass

KLINE_URL = ("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/"
             "fqkline/get")

# DeepSeek API Key 读取优先级：环境变量 > ini 文件
# 强烈建议通过环境变量 DEEPSEEK_API_KEY 设置，不要在磁盘留存明文 Key。
ENV_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()

# 急救箱(stock_firstaid.py)写入的备用源覆盖默认值：
# ini [data] kline_url = 完整接口URL（须以http(s)开头，否则忽略）
try:
    import configparser as _cp_firstaid
    _fa_cp = _cp_firstaid.ConfigParser()
    _fa_cp.read(INI_PATH, encoding="utf-8")
    _fa_url = _fa_cp.get("data", "kline_url", fallback="").strip()
    if _fa_url.startswith(("http://", "https://")):
        KLINE_URL = _fa_url
except Exception:
    pass

# quant 机（Tailscale 内网）统一行情源（v7.5.17）：/api/kline 五市场同构
# 编码（sh600519 / hk:00700 / us:AAPL / crypto:BTC/USDT / fut:RB0），读的
# 就是 sm70x/global_daily 同一实时库，无强制限频。优先级：ini [data]
# quant_url > 环境变量 QUANT_URL > 默认 Tailscale 域名；填 none/off/0
# 显式停用（无 tailnet 的开源环境该源会自动熔断跳过，不碍事）。
QUANT_URL = "https://quant.tail6a6cc8.ts.net"
try:
    import configparser as _cp_quant
    _q_cp = _cp_quant.ConfigParser()
    _q_cp.read(INI_PATH, encoding="utf-8")
    if _q_cp.has_option("data", "quant_url"):
        _q_url = _q_cp.get("data", "quant_url", fallback="").strip()
    else:
        _q_url = (os.environ.get("QUANT_URL") or "").strip()
    if _q_url.lower() in ("none", "off", "0"):
        QUANT_URL = ""                  # 显式停用
    elif _q_url:
        QUANT_URL = _q_url.rstrip("/")
    del _q_url
except Exception:
    pass

# Fuyao（同花顺金融数据 API）可选行情源（v7.5.81）：
# 兼容该源但不内置任何 Key，留空不启用、不改默认源行为。运行时有效 Key
# 优先级：环境变量 FUYAO_API_KEY(S) > ini [data] fuyao_api_keys / fuyao_api_key；
# 基址可配 ini [data] fuyao_base_url（填 none/off/0 停用，留空用默认域名）。
# v7.8.1 修订：支持逗号/空格分隔的多把 Key（备选池），请求失败/限流自动
# 轮换到下一把，失败方短冷却，成功方粘性优先。
FUYAO_DEFAULT_BASE = "https://fuyao.aicubes.cn"
FUYAO_BASE_URL = FUYAO_DEFAULT_BASE
FUYAO_API_KEY = ""                 # 仅 ini 值（主 Key/设置页单格）；池由 _fuyao_keys() 合并
FUYAO_API_KEYS = []                # 备选 Key 池（ini fuyao_api_keys）

def _split_keys(s):
    """逗号/空白分隔的 Key 串 → 去重有序列表。"""
    out, seen = [], set()
    for k in re.split(r"[,\s]+", str(s or "")):
        k = (k or "").strip()
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out

try:
    _f_cp = configparser.ConfigParser()
    _f_cp.read(INI_PATH, encoding="utf-8")
    _f_base = _f_cp.get("data", "fuyao_base_url", fallback="").strip()
    if _f_base.lower() in ("none", "off", "0"):
        FUYAO_BASE_URL = ""
    elif _f_base:
        FUYAO_BASE_URL = _f_base.rstrip("/")
    FUYAO_API_KEY = _f_cp.get("data", "fuyao_api_key",
                              fallback="").strip()
    FUYAO_API_KEYS = _split_keys(
        _f_cp.get("data", "fuyao_api_keys", fallback=""))
    del _f_base
except Exception:
    pass
UT = "fa5fd1943c7b386f172d6893dbfba10b"
TIERS = ("大盘", "中盘", "小盘")
STOCKS_TTL = 7 * 86400          # 全市场代码表缓存7天
INIT_LOCK = threading.Lock()
REFRESH_LOCK = threading.Lock()

# 默认池大小（可被 analyze 的参数覆盖）
L2_DEFAULT_N = 50               # 同行业同伴数
L3_DEFAULT_N = 100              # 同市值层抽样数

# 全局共享可变状态锁：所有缓存字典的读-改-写必须持有本锁
_STATE_LOCK = threading.RLock()

# 共享线程池：预取/分析/后台任务复用，避免每次新建线程池开销
_SHARED_EX = ThreadPoolExecutor(max_workers=12, thread_name_prefix="data")
_BG_EX = ThreadPoolExecutor(max_workers=4, thread_name_prefix="bg")
# v7.5.29：实时通道专用池——行情 tick/分时/盘口不与批量任务（代码表预热/
# 板块排行等慢网络重试）抢同一个池。此前 max_workers=2 被启动期网络任务
# 占满，加密 1 分钟K的刷新任务排队几十秒不执行 → 图表「不会动」。
_RT_EX = ThreadPoolExecutor(max_workers=3, thread_name_prefix="rt")


class CFG:
    """集中调参（原散落各处的魔数收敛于此；模块级别名保持兼容）。"""
    W_WINDOW = 20                       # 形态匹配窗口长度（小样本扫描 W20 略优；
                                        # 全市场样本外 L1 增量≈0，见 README 研究
                                        # 结论——勿据样本内 IC 调参）
    TOPK = 10                           # Top-K 相似样本数（显示用）
    CANDIDATE_TOPK = 50                 # 候选样本数（扩大后再筛选）
    LV_W = {"L1": 0.6, "L2": 0.3, "L3": 0.1}    # 三级样本池权重
    SIGNAL_SCORE_BUY = 2                # 多头信号触发分
    SIGNAL_SCORE_SELL = -2              # 空头信号触发分
    SIGNAL_COOLDOWN = 5                 # 相邻信号最小间隔(交易日)
    WEAK_IDX_TH = -1.5                  # 大盘弱势阈值(%)
    WEAK_SEC_TH = -2.0                  # 板块弱势阈值(%)
    # ---- 多维评分动态权重（v6.6.5）：IND_W 作基础权重，乘以「信号对错」
    # 在线训练出的质量系数。判定=该维度看多/看空贡献的次日方向命中率
    # （HORIZON 日后收盘，第 i 日才可知 → 严格因果无前视）；命中率 50% =
    # 保持基础权重，越高放大（上限 ×3）、越低缩小（下限 ×0.3）；样本少时
    # 按样本数线性收缩到基础权重（防早期噪声）。ini [predict] dyn_weights=0
    # 关闭（回到静态 IND_W，历史口径可复现）。
    DYN_WEIGHTS = True
    DYN_W_HORIZON = 1                   # 信号对错判定视界（交易日）
    DYN_W_ALPHA = 0.02                  # 命中率 EWMA 平滑（越大适应越快）
    DYN_W_WARMUP = 60                   # 质量系数完全生效所需已判定样本数
    DYN_W_MIN = 0.3                     # 权重倍数下限
    DYN_W_MAX = 3.0                     # 权重倍数上限
    # ---- 多市场实时K线（v7.5.27）：quant /api/live + 本机源并行竞速，
    # 交易时段 3 秒级快照更新实时bar（行情图表式）；ini live_chart=0 关。
    LIVE_CHART = True
    # ---- 纳斯达克 23/5 交易（v7.5.34 提前准备）----
    # 官方口径：2026-12-06 21:00 ET 开新夜盘（周日 21:00 → 周五 20:00 ET；
    # 周一~周四 20:00-21:00 ET 维护暂停；03:55-04:00 ET 五分钟时段切换）；
    # 夜盘成交计入**下一交易日**；官方收盘仍由 16:00 ET Closing Cross 决定。
    # us_235：auto=到启动时刻自动生效；1=强制开；0=强制关（回 16 小时口径）。
    US_235_LAUNCH = (2026, 12, 6, 21, 0)   # ET
    US_235 = "auto"
    # ---- 指标计算参数（v6.3.2 起可调；ini [inds] 持久化，设置→指标参数）----
    # 作用于分析页指标/买卖点打分/消融/逐股回测；改动后需重新分析生效。
    # 范围：快线2-60 / 慢线3-120 / 信号2-60；KDJ 2-60/2-20/2-20；
    # RSI 2-60；BOLL 5-120/0.5-4.0；ADX 2-60/2-60/10-60。
    MACD_FAST = 12                      # MACD 快线 EMA 周期
    MACD_SLOW = 26                      # MACD 慢线 EMA 周期
    MACD_SIGNAL = 9                     # MACD DEA 信号线周期
    KDJ_N = 9                           # KDJ RSV 回看周期
    KDJ_M1 = 3                          # K 值平滑（k=(m1-1)/m1·k+rsv/m1）
    KDJ_M2 = 3                          # D 值平滑
    RSI_SHORT = 6                       # 短 RSI（信号打分/图表用）
    RSI_LONG = 12                       # 长 RSI（图表用）
    BOLL_N = 20                         # 布林带周期
    BOLL_K = 2.0                        # 布林带标准差倍数
    ADX_N = 14                          # DMI/ADX 周期（TR/±DM Wilder 平滑）
    ADX_SMOOTH = 14                     # ADX 平滑周期（DX 平均；默认=ADX_N）
    ADX_TH = 20                         # ADX 趋势阈值（≥此值算趋势形成）
    BAND_FIT_MIN = 60.0                 # 波段适合度门槛
    PRED_MAX_DAYS = 10                  # 多日预测天数
    # 单只股票K线联网拉取根数（默认1000；只限制联网拉取，不限制读库/分析，
    # 库内已有历史永远全量参与计算；深历史回填 --backfill 另有 950+ 目标）
    MAX_FETCH_BARS = 1000
    # 后台主动预取未分析个股K线（样本池优先→全库滚动；ini [predict] auto_prefetch=0 关）
    AUTO_PREFETCH = True
    # ---- 异动·全市场相似历史（v6.3.0，激进/均衡专属，默认开启）----
    # 触发（近 ANALOG_LOOKBACK 个交易日内出现过）：
    #   单日|涨跌| ≥ max(自身历史99.5分位, 5%)  或
    #   5日累计|涨跌| ≥ max(自身历史99.5分位, 10%)
    # 触发后把该异动日与全市场历史异动事件按【K线形态+事件后路径+量比+
    # 换手率+RSI+波动率】匹配，取最相似 ANALOG_TOPK 例，统计它们在
    # 「事件后第 k 日」（k=目标股距异动日天数）的次日/3日/5日表现；
    # 方向明确时覆盖原策略买卖点（激进档附打板提示）。
    # ini [predict] analog_override=0 关闭。
    ANALOG_OVERRIDE = True
    # 消融策略选择：three=三档推荐窗 / all=全部组合大表 /
    # auto=自动选择（不弹窗，直接应用推荐档并重分析）。
    # 设置→预测参数→消融策略选择；ini [predict] ablation_view=all/auto。
    ABLATION_VIEW = "three"
    ANALOG_LOOKBACK = 20        # 异动事件在近 N 个交易日内视为「异动状态」
    ANALOG_PCT = 99.5           # 自身历史分位阈值（单日/5日各算）
    ANALOG_MIN_HIST = 120       # 分位统计最少历史根数
    ANALOG_PCT_STEP = 20        # 候选事件因果分位重算步长（交易日，块内沿用）
    ANALOG_SIG_STEP = 2         # 历史信号状态检查步长（交易日）
    ANALOG_SHAPE_W = 20         # K线形态匹配窗口（对数收益 z-normalize）
    ANALOG_TOPK = 50            # 相似异动样本数（聚合统计）
    ANALOG_MIN_SAMPLES = 12     # 相似样本少于该数不给结论（只提示触发）
    ANALOG_LIMIT_P = 0.30       # 激进档：相似样本次日封板概率达此值提示打板
    # ---- 预测匹配是否参考大盘指数（v6.5.3：默认关闭=只参考自身）----
    # 关闭时：L1 打分去掉「大盘涨跌点差」项、样本分层筛选去掉「大盘 ±0.8pp」
    # 条件（量能/板块/缺口照旧）；L2/L3 池匹配同口径去掉指数项。
    # 上证/创业板指行情另继续用于展示与 AI 市场简报，不参与预测。
    # ini [predict] match_idx_env=1 可恢复旧口径（三项惩罚/筛选全上）。
    MATCH_IDX_ENV = False
    # 筹码峰右列（同花顺式，v6.1.5 热修⑧）：显示宽度占画布比例（非紧凑屏生效）
    # + 右侧价格条宽度（留给十字光标价格标签，筹码柱向左生长不压住它）
    CHIP_W_RATIO = 0.17
    CHIP_AXIS_STRIP = 36
    # 筹码分布算法（显示口径，v6.1.5 热修⑧）：
    # 价格桶数 + 换手衰减系数。衰减系数 × 当日换手率（有市值时用真实换手
    # =量×100/总股本，缺市值退回 量/中位量×2% 启发式）；0.5 与同花顺
    # 002241 剖面（现价上下筹码≈50/50）对齐——1.0 时老筹码消失过快、
    # 现价上方只剩 ~32%。信号引擎（chip_snapshots/_chip_feats_py）不随此处变化。
    CHIP_NBIN = 360
    CHIP_DECAY_SCALE = 0.5
    
    # 样本质量筛选与加权参数
    SIMILARITY_WEIGHTING = False        # 指数相似度加权（消融回测证实拖后腿：
                                        # 关闭后 命中50.4%→52.4%, IC -0.043→+0.020）
    QUALITY_FILTER = True               # 是否启用样本质量筛选
    # 注：原 MAX_DAILY_CHANGE=10 已删除（死常数、且不区分板块涨跌停；
    # 清洗层/回测层另有按板块的涨跌停判定，见 _limit_pct/_v4_limit_pct）
    MIN_SAMPLES_REQUIRED = 3            # 最少样本数要求 - 少于则降低置信度
    SIMILARITY_CUTOFF = 2.5             # 相似度截断阈值 - 超过则降低权重
    TIME_DECAY_ENABLED = True           # 是否启用时间衰减
    TIME_DECAY_DAYS = 90                # 时间衰减天数 - 超过此天数的样本权重衰减
    TIME_DECAY_RATE = 0.3               # 时间衰减率 - 超过天数的样本权重乘数
    
    # 置信度系统参数
    CONFIDENCE_ENABLED = True           # 是否启用置信度系统
    LOW_CONFIDENCE_SCORE = 0.3          # 低置信度阈值
    MEDIUM_CONFIDENCE_SCORE = 0.6       # 中置信度阈值

    # 多维形态匹配扩展（K线结构/波动率/RSI/量变/周线环境）
    STRUCT_W = 0.50                     # K线结构距离权重
    VOLA_W = 0.80                       # 波动率距离权重
    RSI_W = 0.50                        # RSI距离权重
    VOLCHG_W = 0.40                     # 量变(近5日/前5日)距离权重
    WEEKLY_W = 0.60                     # 周线环境距离权重
    WEEKLY_N = 4                        # 周线环境回看周数

    # 动态三级权重
    DYNAMIC_LV_W = True                 # 是否按各层最优相似度动态调整 L1/L2/L3 权重
    DYN_LV_STRENGTH = 0.5               # 动态混合强度(0=固定先验,1=完全按样本质量)
    # 层级消融回测(n=225)：L1+L2 命中56.9%/IC+0.057 最优；
    # L3(同市值层)拖后腿(并入后IC降至-0.001)，默认关闭
    ENABLE_L3 = False
    # 区间校准系数（n=4500实测：样本分位区间系统性过窄41%/70%，
    # 偏离P50放大1.3倍后 P25-P75→51.8%(名义50)、P10-P90→80.0%(名义80)）
    INTERVAL_K = 1.3
    # T+5 区间校准系数（n=4500标定 1.4最优：51.6%/79.2%）
    INTERVAL_K5 = 1.4

    # ---- 风险偏好（v6.2.3 起三档；原「高风险」名与参数已删除）----
    # 保守=信号严(评分3+冷却8)+止损紧(ATR1.5/回落4%即走)
    # 稳健=信号严(评分3+冷却8，v6.3.1 由 2/5 收紧、交易数约-28%)
    #      +止损同保守、止盈更宽(ATR1.5/回落5%，v6.4.2 由 2%/6%收紧：
    #      +1.5%即启动保护、回落5%即走，只做高胜率、严控单笔回撤；
    #      仍宽于保守(1%/4%)、严于激进(5%/10%)，保持三档单调)
    # 激进=捕捉机会(评分1+冷却3)+止损松(ATR2.5/回落10%)
    # 数据源：n=300/6000回测网格，详见 报告_买卖点收益回测.md
    RISK_MODE = "稳健"
    # sell_cooldown（v6.5.1 热修③）：SELL 信号独立冷却，不再写死跟随买入冷却；
    # 默认值=买入冷却（行为零变化），设置→预测参数可按档调整、ini 落盘。
    RISK_PARAMS = {
        "保守": {"atr_mult": 1.5, "trail_trigger": 1.01,
                 "trail_ratio": 0.96, "buy_th": 3, "cooldown": 8,
                 "sell_cooldown": 8},
        "稳健": {"atr_mult": 1.5, "trail_trigger": 1.015,
                 "trail_ratio": 0.95, "buy_th": 3, "cooldown": 8,
                 "sell_cooldown": 8},
        "激进": {"atr_mult": 2.5, "trail_trigger": 1.05,
                 "trail_ratio": 0.90, "buy_th": 1, "cooldown": 3,
                 "sell_cooldown": 3},
        # v7.3.0：test（sm701 模型直出实验档，v6.4.1）已删除——sm701 按
        # **外接算法**接入（external/sm701_ext.py）：A 股作为候选参加单股
        # 消融（[predict] sm701_ablation 可关），多市场（hk/us/futures）由
        # 市场策略链直出（[predict] sm701_ext=0 时只看行情）；外接风控参数
        # 见 external/sm701_ext.EXT_RISK，不再占用风险偏好档位。
    }
    # ---- sm701 外接算法开关（v7.3.0，ini [predict] 可改）----
    # sm701_ext=1      外接算法接入：hk/us/futures 直出买卖点；0=断开，
    #                  其他市场只看行情不出买卖点（A股消融也剔除候选）。
    # sm701_ablation=1 sm701 参加 A股单股策略消融候选；0=不参加（A股用
    #                  其他算法消融，sm701 仅多市场直出/独立调用）。
    SM701_EXT_ON = True
    SM701_JOIN_ABLATION = True
    # v7.5.11：sm701 信号滞回阈值（内调参；默认 0.55/0.50）
    SM701_SIG_BUY = 0.55
    SM701_SIG_SELL = 0.50
    # v7.5.76：双因子自动切换——单股训练段 sm701 连续概率 IC≥阈值时，
    # 用「sm701 + 消融选出的最佳其他算法」双因子、权重 walk-forward 动态
    # 寻优（只用当时已实现收益估权重，禁前视）；ini [predict]
    # sm701_dual / sm701_dual_ic 可关/调阈值。
    SM701_DUAL = True
    SM701_DUAL_IC_MIN = 0.10
    # v7.5.21：sm701 云 API（StockModel /platform）——本地无模型时用云端
    # 最新一日概率（ini [predict] sm701_cloud_key/url；环境变量 SM701_API_KEY
    # /SM701_API_URL 优先，避免明文落盘）
    SM701_CLOUD_KEY = ""
    SM701_CLOUD_URL = ""
    # v7.5.11：sm702 加密止损/否决模型（只读 sm702 outputs_crypto）
    SM702_ON = False
    SM702_Q = 0.30          # 止损概率 top-q 视为高风险
    SM702_PERSIST = 1       # 连续 N 日 top-q 才否决
    SM702_MULT_SCALE = 10.0 # 胜率每超 0.5 一个百分点对应倍数
    SM702_MULT_MAX = 3.0
    SM702_MIN_RATE = 0.55
    # v7.5.17：sm70x 模型目录手动指定（设置→外部策略「浏览…」选择；
    # 空=自动探测桌面 sm70*）。存 ini [predict] sm701_dir/sm702_dir，
    # 运行时经 _apply_sm70_env() 映射成 SM70_DIR/SM702_DIR 供
    # external/sm701_ext.py 读取（生成的 CLI 读同一 ini 同样生效）。
    SM701_DIR = ""
    SM702_DIR = ""
    # ---- 分市场交易/融资配置（v7.5.7，ini [trade]）----
    # 回测与交易记录共用：finance=允许融资/杠杆做多，short=允许做空，
    # leverage=杠杆倍数（finance=0 时回测强制 1 倍）。默认全部关闭，
    # 保持旧口径；在 设置→交易/融资 按市场勾选。
    TRADE_FINANCE = {"cn": False, "hk": False, "us": False,
                     "futures": False, "crypto": False}
    TRADE_SHORT = {"cn": False, "hk": False, "us": False,
                   "futures": False, "crypto": False}
    TRADE_LEVERAGE = {"cn": 1.0, "hk": 1.0, "us": 1.0,
                      "futures": 1.0, "crypto": 1.0}
    # v7.5.8：置信度自适应杠杆（参数取自 quant ai-quant：trading/leverage.py
    # 与 config/markets.yaml 的 crypto 段，2026-11-22）：
    #   lev = 1 + (上限杠杆-1) × clip((置信度-conf_lo)/(conf_hi-conf_lo), 0, 1)
    # 置信度=sm701 概率（空头用 1-概率）；低于 conf_lo 不融资（1×），
    # 高于 conf_hi 用满设置杠杆。crypto 默认 conf 0.55→0.60（quant 口径）。
    TRADE_ADAPTIVE = {"cn": False, "hk": False, "us": False,
                      "futures": False, "crypto": True}
    TRADE_CONF_LOW = {"cn": 0.55, "hk": 0.55, "us": 0.55,
                      "futures": 0.55, "crypto": 0.55}
    TRADE_CONF_HIGH = {"cn": 0.60, "hk": 0.60, "us": 0.60,
                       "futures": 0.60, "crypto": 0.60}
    # v7.5.9：quant 单票基准仓位（占总资产%）。取自 ai-quant：
    # A股 10仓×10%→10%；港美期 5仓×20%→min(20,96/5)=19.2%；
    # 加密 3仓×40%→min(40,96/3)=32%。名义敞口=基准×杠杆。
    TRADE_BASE_PCT = {"cn": 10.0, "hk": 19.2, "us": 19.2,
                      "futures": 19.2, "crypto": 32.0}
    # v7.5.12：加密最大回撤平仓（仅 crypto）。权益从峰值回撤达到设定%
    # 时平仓，平仓后权益为新峰值、可继续开仓；0=关闭。
    # ini [trade] maxdd_crypto。
    TRADE_MAXDD_CRYPTO = 50.0
    # v7.5.8：加密 MA60 趋势闸门（ini [trade] trend_crypto）。
    # BUY 需收盘站上 MA60；反向系统开空需收盘跌破 MA60（平仓不受限）。
    # 加密无涨跌停，跌破 MA60 后常出现连续急跌，逆势抄底/追空是主要
    # 亏损来源；默认仅加密开启。
    TRADE_TREND = {"cn": False, "hk": False, "us": False,
                   "futures": False, "crypto": True}
    # ---- 本地策略消融开关（v7.4.1，ini [predict] local_ablation）----
    # v7.5.90：默认 0（消融默认走 quant 批次/导入结果，本地不跑 run_ablation）。
    # 0 = GUI 不再在本地跑 run_ablation（缓存过期/无缓存/「全部组合」重算
    #     都不跑）——只沿用旧策略或读取导入的研究消融结果
    #     （research/ablation_gui_cache.json / strategy_ablation_per_stock.json）。
    # 1 = 允许本地 run_ablation 回退/重算（可在设置→预测参数勾选）。
    LOCAL_ABLATION = False
    # ---- quant 每日消融数据接入（v7.4.2，ini [predict] ablation_sync/url）
    # v7.5.60：默认 quant 优先（ablation_sync=1）；v7.5.90 起默认仅用
    # quant/导入结果（local_ablation=0），本地消融需显式开启。
    # 启动后后台同步 quant 数据服务的
    # public/ablation/latest.csv → research/ablation_gui_cache.json；
    # 本地文件 12h 内新鲜则跳过，失败静默（工具菜单可手动同步）。
    ABLATION_SYNC = True
    ABLATION_URL = "https://quant.tail6a6cc8.ts.net"
    ABLATION_RETRIES = 3       # quant 连续失败次数上限（仅本地消融开启时回退）
    # ---- auto 风险偏好（v7.3.1，ini [predict] risk_mode=auto）----
    # 大盘（上证）BOLL(AUTO_RISK_WINDOW, AUTO_RISK_NBDEV) 带内位置三等分
    # 动态解析风险档：下 1/3→保守、中 1/3→稳健、上 1/3→激进；恒只用最新
    # 一根及以前的日K（无前视）。单股分析的交易层参数与信号兜底档随解析
    # 结果切换；消融选出的算法不变。auto 也作为组合档位切换口径参与回测
    # （backtests/backtest_tiers_auto.py，组合引擎按档位映射 稳健/均衡/激进）。
    AUTO_RISK_WINDOW = 20
    AUTO_RISK_NBDEV = 2.0

    # ---- 外部策略（股票策略工坊，v6.6.0）----
    # 选择后：单股买卖点直接用导入的工坊规则，不再消融、不使用风险偏好；
    # 改为下方显式交易参数（0=不启用），设置→外部策略，ini [studio] 持久化。
    STUDIO_ACTIVE = ""
    STUDIO_STOP_LOSS = 5.0
    STUDIO_TAKE_PROFIT = 0.0
    STUDIO_MAX_HOLD = 0

    def risk_params(mode=None):
        m = mode or CFG.RISK_MODE
        if m == "auto":
            # v7.3.1 auto：解析成保守/稳健/激进后取对应参数；解析失败回退稳健
            try:
                m = auto_boll_zone()["mode"]
            except Exception:
                m = "稳健"
        return CFG.RISK_PARAMS.get(m, CFG.RISK_PARAMS["稳健"])
    
    # 各技术维度在信号打分中的权重（1.0=标准；<1 降权、>1 升权）
    IND_W = {
        "MACD": 1.1,        # 趋势主指标，加权
        "KDJ": 0.0,         # v7.5.26 剔除：800只×三档回测（composite_opt），
                            # 训练PF 1.36→1.49(稳健)/1.39→1.44(激进)、回撤更小，
                            # 验证段三档配对均净胜（422/376、425/373、410/388）
        "RSI": 0.9,         # 摆动指标；消融口径 v7.5.26 起动量（见 _composite_signals）
        "量价": 1.0,
        "MA20": 1.0,
        "MA趋势": 1.4,      # MA20/60趋势状态（IC 0.228 最强规则信号；v7.0 升权并并入买卖点）
        "形态": 1.2,        # L1形态上行概率（IC 0.265，全A实证最强）
        "爆发力": 1.2,      # 20日动量（10%~35%强势区加分，>35%过热减分；v7.0 升权）
        "量能": 1.0,        # 量能扩张（v7.0 并入买卖点并升权）
        "板块": 1.0,        # 板块轮动（行业5日收益强势/前20%领先，v4.0.2 全A实证 Rot 变体显著增益）
        "筹码": 0.8,
        "布林带": 0.8,      # 均值回归维度，震荡市才准，降权
        "ADX": 0.8,         # 趋势强度过滤器维度
    }


# v6.4.1：消融/选型只跑稳定三档；v7.3.0：test（sm701 实验档）已删除——
# sm701 改为外接算法，作为候选参加 A 股单股消融（[predict] sm701_ablation 可关）。
ABLATION_MODES = ("保守", "稳健", "激进")

# ---- auto 风险偏好（v7.3.1）：大盘 BOLL 带内位置三等分动态解析 ----
_AUTO_RISK_CACHE = {}


def auto_boll_zone(refresh=False):
    """大盘收盘的 BOLL 带内位置 → 风险档（v7.3.1 auto 风险偏好）。

    上证指数（sh000001）日K BOLL(CFG.AUTO_RISK_WINDOW, CFG.AUTO_RISK_NBDEV)：
      pos = (收盘 − 下轨) / 带宽（0~1），三等分：
        下 1/3 → 保守（弱市/贴下轨）、中 1/3 → 稳健、上 1/3 → 激进（贴上轨）；
    恒只用**最新一根及以前**的收盘序列（无前视），60s 进程内缓存。
    返回 {mode,pos,close,boll_mid,boll_lower,boll_upper,date}；
    指数数据不足时抛异常，由调用方回退默认档。"""
    hit = _AUTO_RISK_CACHE.get("zone")
    now = time.time()
    if not refresh and hit and now - hit[0] < 60:
        return dict(hit[1])
    with db_conn() as conn:
        rows = conn.execute(
            "select date, close from daily_bars where code='sh000001' "
            "order by date desc limit ?", (int(CFG.AUTO_RISK_WINDOW) * 3 + 10,)).fetchall()
    rows = [(d, float(c)) for d, c in reversed(rows) if c]
    w = max(10, int(CFG.AUTO_RISK_WINDOW))
    k = float(CFG.AUTO_RISK_NBDEV)
    if len(rows) < w:
        raise RuntimeError("上证指数日K不足 BOLL 窗口")
    closes = [c for _, c in rows[-(w + 1):]]      # 预热 1 根用于差分安定
    win = closes[-w:]
    ma = sum(win) / w
    var = sum((c - ma) ** 2 for c in win) / w
    sd = var ** 0.5
    lower, upper = ma - k * sd, ma + k * sd
    span = upper - lower
    c = closes[-1]
    pos = 0.5 if span <= 1e-12 else \
        max(0.0, min(1.0, (c - lower) / span))
    mode = "保守" if pos < 1.0 / 3 else ("稳健" if pos < 2.0 / 3 else "激进")
    out = {"mode": mode, "pos": pos, "close": c,
           "boll_mid": ma, "boll_lower": lower, "boll_upper": upper,
           "date": rows[-1][0] if rows else ""}
    _AUTO_RISK_CACHE["zone"] = (now, dict(out))
    return dict(out)

# ---- 外部策略（股票策略工坊）目录与严格 ID 规则（v6.6.0）----
# 默认工坊目录：环境变量 STOCK_STUDIO_DIR 可覆盖；导入后复制到本目录
# studio_strategies/（与项目同目录，CLI 独立版也能读到）。
STUDIO_HOME = (os.environ.get("STOCK_STUDIO_DIR") or "").strip()
if not STUDIO_HOME:
    STUDIO_HOME = os.path.join(os.path.expanduser("~"), "桌面",
                               "stock_strategy_studio")
    if not os.path.isdir(STUDIO_HOME):
        _studio_alt = os.path.join(os.path.expanduser("~"), "Desktop",
                                   "stock_strategy_studio")
        if os.path.isdir(_studio_alt):
            STUDIO_HOME = _studio_alt
STUDIO_CUSTOM_DIR = os.path.join(STUDIO_HOME, "strategies", "custom")
STUDIO_STORE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "studio_strategies")
STUDIO_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{3,80}$")
STUDIO_MAX_CONDITIONS = 20


def ablation_risk_params():
    """消融/选型用的风险参数（v7.3.0：稳定三档）。"""
    return {m: rp for m, rp in CFG.RISK_PARAMS.items()
            if m in ABLATION_MODES}


# 启动时的原始 SM70_DIR/SM702_DIR（_apply_sm70_env 还原用；ini 清空时
# 恢复用户自己的环境变量，而不是留下我们设置过的旧值）
_SM70_ENV_ORIG = {k: os.environ.get(k) for k in ("SM70_DIR", "SM702_DIR")}


def _apply_sm70_env():
    """把 CFG 里的 sm70x 模型目录映射到 SM70_DIR/SM702_DIR 环境变量。

    external/sm701_ext.py 只认环境变量（SM70_DIR/SM702_DIR 优先于自动
    探测），这里让 ini [predict] sm701_dir/sm702_dir 的 GUI 选择对其
    生效；清空设置则还原启动前的环境变量状态。"""
    for attr, env in (("SM701_DIR", "SM70_DIR"), ("SM702_DIR", "SM702_DIR")):
        v = (getattr(CFG, attr, "") or "").strip()
        if v:
            os.environ[env] = v
        elif _SM70_ENV_ORIG.get(env) is None:
            os.environ.pop(env, None)
        else:
            os.environ[env] = _SM70_ENV_ORIG[env]


def _load_predict_cfg():
    """从 stock_gui.ini [predict] 读取用户调过的预测参数（带范围钳制）。
    必须在模块级别名 W_WINDOW/TOPK 赋值之前执行。"""
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        if not cp.has_section("predict"):
            cp.add_section("predict")   # 缺节时 get 才不会抛 NoSectionError

        def gi(key, dflt, lo, hi):
            try:
                return max(lo, min(hi, int(cp.get("predict", key,
                                                  fallback=dflt))))
            except (ValueError, TypeError):
                return dflt

        def gf(key, dflt, lo, hi):
            try:
                return max(lo, min(hi, float(cp.get("predict", key,
                                                    fallback=dflt))))
            except (ValueError, TypeError):
                return dflt

        CFG.W_WINDOW = gi("w_window", CFG.W_WINDOW, 5, 30)
        CFG.TOPK = gi("topk", CFG.TOPK, 3, 30)
        CFG.CANDIDATE_TOPK = gi("candidate_topk", CFG.CANDIDATE_TOPK, 10, 100)
        # 漏斗一致性：候选样本数不得小于最终样本数（否则筛选后取不满/参数打架）
        CFG.CANDIDATE_TOPK = max(CFG.CANDIDATE_TOPK, CFG.TOPK)
        CFG.TIME_DECAY_DAYS = gi("time_decay_days", CFG.TIME_DECAY_DAYS,
                                 0, 1095)
        CFG.TIME_DECAY_RATE = gf("time_decay_rate", CFG.TIME_DECAY_RATE,
                                 0.0, 1.0)
        CFG.DYN_LV_STRENGTH = gf("dyn_lv_strength", CFG.DYN_LV_STRENGTH,
                                 0.0, 1.0)
        CFG.WEEKLY_N = gi("weekly_n", CFG.WEEKLY_N, 2, 8)
        CFG.STRUCT_W = gf("struct_w", CFG.STRUCT_W, 0.0, 3.0)
        CFG.VOLA_W = gf("vola_w", CFG.VOLA_W, 0.0, 3.0)
        CFG.RSI_W = gf("rsi_w", CFG.RSI_W, 0.0, 3.0)
        CFG.VOLCHG_W = gf("volchg_w", CFG.VOLCHG_W, 0.0, 3.0)
        CFG.WEEKLY_W = gf("weekly_w", CFG.WEEKLY_W, 0.0, 3.0)
        rm = cp.get("predict", "risk_mode", fallback=CFG.RISK_MODE)
        if rm in ("test", "sm701"):
            # v7.3.0 迁移：test（sm701 实验档）已删除；sm701 直出不占用
            # 风险偏好档位。旧 ini 值自动改回稳健（外接算法看下方开关）。
            rm = "稳健"
        # v7.3.1：接受 auto（大盘 BOLL 带内位置三等分动态切换，见 auto_boll_zone）
        if rm in CFG.RISK_PARAMS or rm == "auto":
            CFG.RISK_MODE = rm
        # sm701 外接算法开关（v7.3.0；默认开，行为与 v7.2.x一致）
        CFG.SM701_EXT_ON = bool(gi("sm701_ext",
                                   1 if CFG.SM701_EXT_ON else 0, 0, 1))
        CFG.SM701_JOIN_ABLATION = bool(gi("sm701_ablation",
                                          1 if CFG.SM701_JOIN_ABLATION
                                          else 0, 0, 1))
        CFG.SM701_SIG_BUY = gf("sm701_buy", CFG.SM701_SIG_BUY, 0.50, 0.99)
        CFG.SM701_SIG_SELL = gf("sm701_sell", CFG.SM701_SIG_SELL, 0.01, 0.50)
        if CFG.SM701_SIG_SELL >= CFG.SM701_SIG_BUY:
            CFG.SM701_SIG_SELL = max(0.01, CFG.SM701_SIG_BUY - 0.01)
        CFG.SM701_DUAL = bool(gi("sm701_dual",
                                 1 if CFG.SM701_DUAL else 0, 0, 1))
        CFG.SM701_DUAL_IC_MIN = gf("sm701_dual_ic", CFG.SM701_DUAL_IC_MIN,
                                   0.0, 0.9)
        # v7.5.11：sm702 止损/否决模型（默认关；外部策略页可开/调参）
        CFG.SM702_ON = bool(gi("sm702_ext", 0, 0, 1))
        CFG.SM702_Q = gf("sm702_q", CFG.SM702_Q, 0.01, 0.99)
        CFG.SM702_PERSIST = gi("sm702_persist", CFG.SM702_PERSIST, 1, 10)
        CFG.SM702_MULT_SCALE = gf("sm702_mult_scale",
                                  CFG.SM702_MULT_SCALE, 0.0, 100.0)
        CFG.SM702_MULT_MAX = gf("sm702_mult_max",
                                CFG.SM702_MULT_MAX, 0.0, 20.0)
        CFG.SM702_MIN_RATE = gf("sm702_min_rate",
                                CFG.SM702_MIN_RATE, 0.50, 0.99)
        # v7.5.17：sm70x 模型目录（设置→外部策略浏览选择；空=自动探测；
        # 读取后由 _apply_sm70_env() 映射成 SM70_DIR/SM702_DIR）
        CFG.SM701_DIR = (cp.get("predict", "sm701_dir",
                                fallback=CFG.SM701_DIR) or "").strip()
        CFG.SM702_DIR = (cp.get("predict", "sm702_dir",
                                fallback=CFG.SM702_DIR) or "").strip()
        # v7.5.21：sm701 云 API Key/地址（环境变量 SM701_API_KEY 优先，
        # 由 external/sm701_cloud.py 统一解析；这里只给设置页回显 ini 值）
        CFG.SM701_CLOUD_KEY = (cp.get("predict", "sm701_cloud_key",
                                      fallback=CFG.SM701_CLOUD_KEY)
                               or "").strip()
        CFG.SM701_CLOUD_URL = (cp.get("predict", "sm701_cloud_url",
                                      fallback=CFG.SM701_CLOUD_URL)
                               or "").strip()
        # v7.4.1：本地消融开关（0=GUI 不跑 run_ablation，只用导入/旧策略）
        # v7.5.90：默认 0（消融默认走 quant），缺失该键时不再回退为本地
        CFG.LOCAL_ABLATION = bool(gi("local_ablation", 0, 0, 1))
        # v7.4.2：quant 消融数据自动同步（启动后台拉 latest.csv）
        CFG.ABLATION_RETRIES = gi("ablation_retries",
                                  getattr(CFG, "ABLATION_RETRIES", 3), 1, 10)
        CFG.ABLATION_SYNC = bool(gi("ablation_sync",
                                    1 if CFG.ABLATION_SYNC else 0, 0, 1))
        _au = (cp.get("predict", "ablation_url",
                      fallback=CFG.ABLATION_URL) or "").strip()
        if _au:
            CFG.ABLATION_URL = _au.rstrip("/")
        CFG.ENABLE_L3 = bool(gi("enable_l3", 0 if not CFG.ENABLE_L3 else 1,
                                0, 1))
        CFG.AUTO_PREFETCH = bool(gi("auto_prefetch",
                                    1 if CFG.AUTO_PREFETCH else 0, 0, 1))
        CFG.ANALOG_OVERRIDE = bool(gi("analog_override",
                                      1 if CFG.ANALOG_OVERRIDE else 0, 0, 1))
        # 预测匹配是否参考大盘指数（v6.5.3 默认关=只参考自身）：
        # 打分大盘项 + 样本分层「大盘±0.8pp」筛选 + 池匹配指数项。
        CFG.MATCH_IDX_ENV = bool(gi("match_idx_env",
                                    1 if CFG.MATCH_IDX_ENV else 0, 0, 1))
        # 多维评分动态权重开关（v6.6.5）：0=回静态 IND_W（历史口径复现）
        CFG.DYN_WEIGHTS = bool(gi("dyn_weights",
                                  1 if CFG.DYN_WEIGHTS else 0, 0, 1))
        # 多市场实时K线开关（v7.5.27）：0=回 60 秒快照（不跑 quant live）
        CFG.LIVE_CHART = bool(gi("live_chart",
                                 1 if CFG.LIVE_CHART else 0, 0, 1))
        # 纳斯达克 23/5 交易开关（v7.5.34）：auto/1/0
        _u235 = cp.get("predict", "us_235",
                       fallback=getattr(CFG, "US_235", "auto"))
        CFG.US_235 = _u235 if _u235 in ("auto", "1", "0") else "auto"
        _av = cp.get("predict", "ablation_view",
                     fallback=getattr(CFG, "ABLATION_VIEW", "three"))
        CFG.ABLATION_VIEW = _av if _av in ("three", "all", "auto") else "three"
        CFG.MAX_FETCH_BARS = gi("max_fetch_bars", CFG.MAX_FETCH_BARS,
                                100, 3000)
        # SELL 独立冷却（v6.5.1 热修③）：按档可调，缺省=买入冷却；
        # 旧 ini 无此键时沿用买入冷却，行为不变。
        for _m in CFG.RISK_PARAMS:
            _rp = CFG.RISK_PARAMS[_m]
            _rp["sell_cooldown"] = gi(
                f"sell_cooldown_{_m}", _rp.get("sell_cooldown",
                                              _rp.get("cooldown", 5)), 0, 30)
    except Exception:
        log.exception("读取预测参数失败(使用默认)")
    # sm70x 模型目录 → SM70_DIR/SM702_DIR（读取成败都要执行，
    # 早于任何 sm701_paths()/sm702_dir() 调用）
    _apply_sm70_env()


def _load_studio_cfg():
    """从 stock_gui.ini [studio] 读取外部策略选择与交易参数（v6.6.0）。
    外部策略启用后单股分析不再使用风险偏好，改用显式止损/止盈/最长持有。"""
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        if not cp.has_section("studio"):
            cp.add_section("studio")
        slug = (cp.get("studio", "active", fallback="") or "").strip()
        CFG.STUDIO_ACTIVE = slug if STUDIO_SLUG_RE.match(slug) else ""

        def gf(key, dflt, lo, hi):
            try:
                return max(lo, min(hi, float(cp.get(
                    "studio", key, fallback=dflt))))
            except (ValueError, TypeError):
                return dflt

        CFG.STUDIO_STOP_LOSS = gf("stop_loss_pct",
                                  CFG.STUDIO_STOP_LOSS, 0.0, 50.0)
        CFG.STUDIO_TAKE_PROFIT = gf("take_profit_pct",
                                    CFG.STUDIO_TAKE_PROFIT, 0.0, 200.0)
        CFG.STUDIO_MAX_HOLD = int(gf("max_hold_days",
                                     CFG.STUDIO_MAX_HOLD, 0, 250))
    except Exception:
        log.exception("读取外部策略参数失败(使用默认)")



def _load_trade_cfg():
    """从 ini [trade] 读取分市场融资/做空/杠杆（v7.5.7）。"""
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        if not cp.has_section("trade"):
            cp.add_section("trade")

        def gb(key, dflt):
            raw = (cp.get("trade", key, fallback="1" if dflt else "0")
                   or "").strip().lower()
            return raw in ("1", "true", "yes", "on", "是")

        def gf(key, dflt):
            try:
                return max(1.0, min(20.0, float(cp.get(
                    "trade", key, fallback=dflt))))
            except (TypeError, ValueError):
                return dflt

        def gcf(key, dflt):
            """置信度阈值，0.05~0.95。"""
            try:
                return max(0.05, min(0.95, float(cp.get(
                    "trade", key, fallback=dflt))))
            except (TypeError, ValueError):
                return dflt

        for mk in ("cn", "hk", "us", "futures", "crypto"):
            CFG.TRADE_FINANCE[mk] = gb(
                f"finance_{mk}", CFG.TRADE_FINANCE.get(mk, False))
            CFG.TRADE_SHORT[mk] = gb(
                f"short_{mk}", CFG.TRADE_SHORT.get(mk, False))
            CFG.TRADE_LEVERAGE[mk] = gf(
                f"leverage_{mk}", CFG.TRADE_LEVERAGE.get(mk, 1.0))
            CFG.TRADE_ADAPTIVE[mk] = gb(
                f"adaptive_{mk}", CFG.TRADE_ADAPTIVE.get(mk, False))
            _lo = gcf(f"conf_lo_{mk}", CFG.TRADE_CONF_LOW.get(mk, 0.55))
            _hi = gcf(f"conf_hi_{mk}", CFG.TRADE_CONF_HIGH.get(mk, 0.60))
            CFG.TRADE_CONF_LOW[mk] = _lo
            CFG.TRADE_CONF_HIGH[mk] = max(
                _lo + 0.01, _hi)
            CFG.TRADE_TREND[mk] = gb(
                f"trend_{mk}", CFG.TRADE_TREND.get(mk, False))
            if mk == "crypto":
                try:
                    CFG.TRADE_MAXDD_CRYPTO = max(0.0, min(
                        95.0, float(cp.get("trade", "maxdd_crypto",
                                           fallback=CFG.TRADE_MAXDD_CRYPTO))))
                except (TypeError, ValueError):
                    pass
            try:
                CFG.TRADE_BASE_PCT[mk] = max(0.5, min(100.0, float(cp.get(
                    "trade", f"basepct_{mk}",
                    fallback=CFG.TRADE_BASE_PCT.get(mk, 10.0)))))
            except (TypeError, ValueError):
                pass
    except Exception:
        log.exception("读取分市场交易配置失败(使用默认)")


def _trade_cfg(full):
    """当前代码所属市场的有效交易配置（融资/做空/杠杆/自适应风控）。"""
    mk = _market_of(full)
    fin = bool(CFG.TRADE_FINANCE.get(mk, False))
    short = bool(CFG.TRADE_SHORT.get(mk, False))
    lev = float(CFG.TRADE_LEVERAGE.get(mk, 1.0) or 1.0)
    if not fin:
        lev = 1.0
    return {"market": mk, "finance": fin, "short": short,
            "adaptive": bool(CFG.TRADE_ADAPTIVE.get(mk, False)),
            "conf_lo": float(CFG.TRADE_CONF_LOW.get(mk, 0.55)),
            "conf_hi": float(CFG.TRADE_CONF_HIGH.get(mk, 0.60)),
            "trend": bool(CFG.TRADE_TREND.get(mk, False)),
            "maxdd": (float(CFG.TRADE_MAXDD_CRYPTO)
                      if mk == "crypto" else 0.0),
            "base_pct": float(CFG.TRADE_BASE_PCT.get(mk, 10.0)),
            "leverage": max(1.0, min(20.0, lev))}


# ---- 指标参数分市场（v7.0.1）：ini [inds] 为A股，[inds_市场] 为覆盖；
# calc_* 经 INDP() 读取：优先当前线程上下文市场（analyze/消融入口设置），
# 无上下文用 A股。实现线程本地，避免并发分析互相串参数。
_IND_TLS = threading.local()


def _ind_ctx_market():
    return getattr(_IND_TLS, "market", None)


def _ind_ctx_set(market):
    _IND_TLS.market = market if market in _MARKET_LABELS else None


def _ind_ctx_clear():
    if getattr(_IND_TLS, "market", None) is not None:
        _IND_TLS.market = None


_IND_BY_MARKET = {}     # market -> {attr: value}（_load_ind_cfg 填充）


def INDP(attr):
    """当前生效的指标参数：线程上下文市场的覆盖值 > A股值。"""
    mk = getattr(_IND_TLS, "market", None)
    if mk and mk != "cn":
        ov = _IND_BY_MARKET.get(mk)
        if ov and attr in ov:
            return ov[attr]
    return getattr(CFG, attr)


def _load_ind_cfg():
    """从 stock_gui.ini [inds] 读取指标参数（带范围钳制，v6.3.2）。"""
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        if not cp.has_section("inds"):
            cp.add_section("inds")

        def gi(key, dflt, lo, hi):
            try:
                return max(lo, min(hi, int(cp.get("inds", key,
                                                  fallback=dflt))))
            except (ValueError, TypeError):
                return dflt

        def gf(key, dflt, lo, hi):
            try:
                return max(lo, min(hi, float(cp.get("inds", key,
                                                    fallback=dflt))))
            except (ValueError, TypeError):
                return dflt

        CFG.MACD_FAST = gi("macd_fast", INDP("MACD_FAST"), 2, 60)
        CFG.MACD_SLOW = gi("macd_slow", INDP("MACD_SLOW"), 3, 120)
        if INDP("MACD_SLOW") <= INDP("MACD_FAST"):      # 慢线须大于快线
            CFG.MACD_SLOW = INDP("MACD_FAST") + 1
        CFG.MACD_SIGNAL = gi("macd_signal", INDP("MACD_SIGNAL"), 2, 60)
        CFG.KDJ_N = gi("kdj_n", INDP("KDJ_N"), 2, 60)
        CFG.KDJ_M1 = gi("kdj_m1", INDP("KDJ_M1"), 2, 20)
        CFG.KDJ_M2 = gi("kdj_m2", INDP("KDJ_M2"), 2, 20)
        CFG.RSI_SHORT = gi("rsi_short", INDP("RSI_SHORT"), 2, 60)
        CFG.RSI_LONG = gi("rsi_long", INDP("RSI_LONG"), 2, 60)
        CFG.BOLL_N = gi("boll_n", INDP("BOLL_N"), 5, 120)
        CFG.BOLL_K = gf("boll_k", INDP("BOLL_K"), 0.5, 4.0)
        CFG.ADX_N = gi("adx_n", INDP("ADX_N"), 2, 60)
        CFG.ADX_SMOOTH = gi("adx_smooth", INDP("ADX_SMOOTH"), 2, 60)
        CFG.ADX_TH = gi("adx_th", INDP("ADX_TH"), 10, 60)
    except Exception:
        log.exception("读取指标参数失败(使用默认)")
    # v7.0.1 分市场覆盖：[inds_hk]/[inds_us]/[inds_futures]/[inds_crypto]
    # （键与 [inds] 相同；未设项继承 A股值）
    _IND_BY_MARKET.clear()
    for mk in ("hk", "us", "futures", "crypto"):
        sec = f"inds_{mk}"
        ov = {}
        try:
            cp = configparser.ConfigParser()
            cp.read(INI_PATH, encoding="utf-8")
            if cp.has_section(sec):
                for key in ("macd_fast", "macd_slow", "macd_signal",
                            "kdj_n", "kdj_m1", "kdj_m2", "rsi_short",
                            "rsi_long", "boll_n", "boll_k", "adx_n",
                            "adx_smooth", "adx_th"):
                    raw = cp.get(sec, key, fallback="").strip()
                    if not raw:
                        continue
                    attr = key.upper()
                    lo, hi = IND_RANGES[attr]
                    try:
                        v = float(raw) if attr == "BOLL_K" else int(float(raw))
                    except (ValueError, TypeError):
                        continue
                    ov[attr] = max(lo, min(hi, v))
        except Exception:
            log.exception("读取 %s 指标覆盖失败(忽略)" % sec)
        if ov:
            _IND_BY_MARKET[mk] = ov
    if _IND_BY_MARKET:
        log.info("指标参数分市场覆盖: %s",
                 {k: len(v) for k, v in _IND_BY_MARKET.items()})


# 指标参数范围/类型（设置→指标参数 与 ini [inds] 共用）
IND_RANGES = {
    "MACD_FAST": (2, 60), "MACD_SLOW": (3, 120), "MACD_SIGNAL": (2, 60),
    "KDJ_N": (2, 60), "KDJ_M1": (2, 20), "KDJ_M2": (2, 20),
    "RSI_SHORT": (2, 60), "RSI_LONG": (2, 60),
    "BOLL_N": (5, 120), "BOLL_K": (0.5, 4.0),
    "ADX_N": (2, 60), "ADX_SMOOTH": (2, 60), "ADX_TH": (10, 60),
}
# 出厂默认（「恢复默认指标参数」按钮用）
IND_DEFAULTS = {
    "MACD_FAST": 12, "MACD_SLOW": 26, "MACD_SIGNAL": 9,
    "KDJ_N": 9, "KDJ_M1": 3, "KDJ_M2": 3,
    "RSI_SHORT": 6, "RSI_LONG": 12,
    "BOLL_N": 20, "BOLL_K": 2.0,
    "ADX_N": 14, "ADX_SMOOTH": 14, "ADX_TH": 20,
}


def set_ind_param(attr, value):
    """钳制并写入单个指标参数；返回生效值（非法输入返回 None）。
    MACD 自动保证 慢线 > 快线（v6.3.2）。"""
    if attr not in IND_RANGES:
        return None
    lo, hi = IND_RANGES[attr]
    try:
        v = float(value) if attr == "BOLL_K" else int(float(value))
    except (ValueError, TypeError):
        return None
    v = max(lo, min(hi, v))
    setattr(CFG, attr, v)
    if attr == "MACD_FAST" and INDP("MACD_SLOW") <= v:
        CFG.MACD_SLOW = min(120, v + 1)
    return v


_load_predict_cfg()
_load_ind_cfg()
_load_studio_cfg()
_load_trade_cfg()


W_WINDOW: int = CFG.W_WINDOW
TOPK: int = CFG.TOPK


# ================= 基础 =================

def _cx():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def db_conn(commit: bool = False):
    """SQLite 连接上下文管理器：保证提交/回滚并关闭，杜绝连接泄露。

    v7.5.85 起默认走 DuckDB 路由（`stock_cache.duckdb`）：daily_bars
    SQL 走 DuckDB，其余表仍走 SQLite；duckdb 不可用时自动退回 SQLite。
    """
    conn = _cx()
    try:
        try:
            from stock_store import router          # 新存储层（可选）
            conn = router(conn)
        except Exception:
            pass                                    # 没装 duckdb 就退回 SQLite
        yield conn
        if commit:
            conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            log.exception("db rollback failed")
        raise
    finally:
        try:
            conn.close()
        except Exception:
            pass


def init_db() -> None:
    with INIT_LOCK:
        with db_conn(commit=True) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS daily_bars(
                    code TEXT NOT NULL, date TEXT NOT NULL,
                    open REAL, high REAL, low REAL, close REAL, vol REAL,
                    PRIMARY KEY(code, date));
                CREATE INDEX IF NOT EXISTS idx_bars_code
                    ON daily_bars(code, date);
                CREATE TABLE IF NOT EXISTS stocks(
                    code TEXT PRIMARY KEY, name TEXT, industry TEXT,
                    mktcap REAL, tier TEXT, updated TEXT,
                    turnover REAL, pe REAL, pb REAL);
                CREATE INDEX IF NOT EXISTS idx_stocks_industry
                    ON stocks(industry);
                CREATE INDEX IF NOT EXISTS idx_stocks_tier
                    ON stocks(tier);
                CREATE TABLE IF NOT EXISTS meta(
                    key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS failed(
                    code TEXT PRIMARY KEY, ts REAL, reason TEXT);
                CREATE TABLE IF NOT EXISTS quote_cache(
                    code TEXT PRIMARY KEY, data TEXT, ts REAL);
                CREATE TABLE IF NOT EXISTS f10_cache(
                    code TEXT PRIMARY KEY, data TEXT, ts REAL);
                CREATE TABLE IF NOT EXISTS minute_cache(
                    code TEXT PRIMARY KEY, day TEXT, data TEXT, ts REAL);
            """)
            # 迁移：旧库 failed 表若无 reason 列则补列
            try:
                cols = [r[1] for r in conn.execute(
                    "PRAGMA table_info(failed)").fetchall()]
                if cols and "reason" not in cols:
                    conn.execute("ALTER TABLE failed ADD COLUMN reason TEXT")
            except Exception:
                log.exception("failed 表迁移失败(忽略)")
            # 迁移（v6.2.4）：stocks 表补 换手率/动态PE/PB 列
            try:
                scols = [r[1] for r in conn.execute(
                    "PRAGMA table_info(stocks)").fetchall()]
                for _c, _t in (("turnover", "REAL"), ("pe", "REAL"),
                               ("pb", "REAL")):
                    if scols and _c not in scols:
                        conn.execute(
                            f"ALTER TABLE stocks ADD COLUMN {_c} {_t}")
            except Exception:
                log.exception("stocks 表迁移失败(忽略)")


init_db()


def _get_meta(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _set_meta(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                 (key, str(value)))


# ================= 代理 =================

_PROXY_OPENER = None            # 仅K线等 stock_cache 内部请求走代理


def set_proxy(url):
    """设置K线数据源代理（只影响 stock_cache 的请求；
    行情快照/板块等国内接口保持直连）。url 形如 http://127.0.0.1:7890。"""
    global _PROXY_OPENER
    url = (url or "").strip()
    try:
        if not url:
            _PROXY_OPENER = None
            return ""
        if not url.startswith("http"):
            url = "http://" + url
        handler = urllib.request.ProxyHandler({"http": url, "https": url})
        _PROXY_OPENER = urllib.request.build_opener(handler)
        return url
    except Exception:
        _PROXY_OPENER = None
        return ""


def _load_proxy_ini():
    try:
        import configparser
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        return cp.get("proxy", "url", fallback="")
    except Exception:
        return ""


set_proxy(_load_proxy_ini())    # 导入即生效（GUI/CLI通用）


# ================= AI 模型配置（OpenAI 兼容：DeepSeek/智谱/opencode 等） =================

AI_MODEL_DEFAULT = "deepseek-v4-pro"
AI_BASE_DEFAULT = "https://api.deepseek.com"

# 未配置 ini Key 时回退主目录 opencode 授权（opencode-go，免配置开箱即用）
OPENCODE_AUTH_PATH = os.path.expanduser(
    "~/.local/share/opencode/auth.json")
OPENCODE_GO_BASE = "https://opencode.ai/zen/go/v1"
OPENCODE_GO_MODEL = "kimi-k3"


def _ai_ini_get(section, key, default=""):
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        return (cp.get(section, key, fallback=default) or "").strip()
    except Exception:
        return default


def _opencode_go_key() -> str:
    """主目录 opencode 授权文件里的 opencode-go Key（读取失败返回空串）。"""
    try:
        with open(OPENCODE_AUTH_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return ((d.get("opencode-go") or {}).get("key") or "").strip()
    except Exception:
        return ""


def _use_opencode_go() -> bool:
    """ini/环境变量均未提供 Key 时，回退使用主目录 opencode-go 授权。"""
    return (not ENV_API_KEY
            and not _ai_ini_get("deepseek", "api_key", "")
            and bool(_opencode_go_key()))


def _load_ai_model() -> str:
    """ini [deepseek] model；缺省时若走 opencode-go 回退则用其默认模型。"""
    m = _ai_ini_get("deepseek", "model", "")
    if m:
        return m
    return OPENCODE_GO_MODEL if _use_opencode_go() else AI_MODEL_DEFAULT


def _load_ai_base() -> str:
    """ini [deepseek] base_url；缺省时若走 opencode-go 回退则用 zen/go 接口。"""
    b = _ai_ini_get("deepseek", "base_url", "")
    if b:
        return b
    return OPENCODE_GO_BASE if _use_opencode_go() else AI_BASE_DEFAULT


def _normalize_ai_base(base: str) -> str:
    """接口地址规范化：去尾斜杠；允许填到 /v1 或完整 /chat/completions。"""
    b = (base or "").strip().rstrip("/")
    return b or AI_BASE_DEFAULT


AI_MODEL = _load_ai_model()
AI_BASE_URL = _normalize_ai_base(_load_ai_base())
AI_MODEL_CHOICES = ["deepseek-flash", "deepseek-v4-pro",
                    "deepseek-chat", "deepseek-reasoner"]


AI_EFFORTS = ("max", "high", "low")


def _save_ai_conf(model=None, base=None, thinking=None, effort=None,
                  tools=None, web_search=None, vision=None,
                  ai_account=None) -> None:
    """持久化 AI 模型/接口/思考/工具开关到 ini（None 表示不改）。"""
    global AI_MODEL, AI_BASE_URL
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        if not cp.has_section("deepseek"):
            cp.add_section("deepseek")
        if model is not None:
            AI_MODEL = (model or "").strip() or AI_MODEL_DEFAULT
            cp.set("deepseek", "model", AI_MODEL)
        if base is not None:
            AI_BASE_URL = _normalize_ai_base(base)
            cp.set("deepseek", "base_url", AI_BASE_URL)
        if thinking is not None:
            cp.set("deepseek", "thinking", "1" if thinking else "0")
        if effort is not None:
            e = str(effort).strip().lower()
            cp.set("deepseek", "reasoning_effort",
                   e if e in AI_EFFORTS else "max")
        if tools is not None:
            cp.set("deepseek", "tools", "1" if tools else "0")
        if web_search is not None:
            cp.set("deepseek", "web_search", "1" if web_search else "0")
        if vision is not None:
            cp.set("deepseek", "vision", "1" if vision else "0")
        if ai_account is not None:
            cp.set("deepseek", "ai_account", "1" if ai_account else "0")
        _write_ini_atomic(cp)
    except Exception:
        log.exception("保存AI设置失败")


def set_ai_model(model: str) -> None:
    """运行时切换AI模型并持久化到 ini。"""
    _save_ai_conf(model=model)


def set_ai_base(base: str) -> None:
    """运行时切换OpenAI兼容接口地址并持久化到 ini。"""
    _save_ai_conf(base=base)


def _ai_key_source() -> str:
    """ini [deepseek] api_key_source：env/ini（空=兼容旧版，环境变量优先）。"""
    return _ai_ini_get("deepseek", "api_key_source", "").lower()


def get_ai_key() -> str:
    """当前可用 Key：按 ini 记录的来源 env/ini 选择；旧配置仍 env > ini
    > 主目录 opencode-go 授权。这样环境变量里的其他平台 Key 不会覆盖
    用户显式保存的 ini Key（否则换 base_url 后常见 401）。"""
    ini_key = _ai_ini_get("deepseek", "api_key", "")
    src = _ai_key_source()
    if src == "ini" and ini_key:
        return ini_key
    if src == "env" and ENV_API_KEY:
        return ENV_API_KEY
    return (ENV_API_KEY or ini_key or _opencode_go_key()).strip()


def _ai_web_search_enabled() -> bool:
    """ini [deepseek] web_search：AI 分析前自动联网检索个股资讯。
    默认开（DeepSeek 官方走 Search API；其他 OpenAI 兼容网关走 quant
    多引擎检索：必应 / Google News / DuckDuckGo）。"""
    return _ai_ini_get("deepseek", "web_search", "1") != "0"


def set_ai_web_search(on: bool) -> None:
    """持久化「AI 分析自动联网检索」开关到 ini。"""
    _save_ai_conf(web_search=on)


def _ai_thinking_enabled() -> bool:
    """ini [deepseek] thinking：深度思考默认开（DeepSeek 官方接口生效）。"""
    return _ai_ini_get("deepseek", "thinking", "1") != "0"


def _ai_reasoning_effort() -> str:
    """ini [deepseek] reasoning_effort：low/high/max，默认 max。"""
    e = (_ai_ini_get("deepseek", "reasoning_effort", "max") or "max").lower()
    return e if e in AI_EFFORTS else "max"


def set_ai_thinking(on: bool, effort=None) -> None:
    """持久化深度思考开关/强度。"""
    _save_ai_conf(thinking=on, effort=effort)


def _ai_account_allowed() -> bool:
    """P0-3：是否允许 AI 读取实盘持仓/交易记录（默认关，需显式开启）。"""
    return _ai_ini_get("deepseek", "ai_account", "0") == "1"


def _ai_tools_enabled() -> bool:
    """ini [deepseek] tools：AI 分析按需调用工具取数（默认开）。"""
    return _ai_ini_get("deepseek", "tools", "1") != "0"


def set_ai_tools(on: bool) -> None:
    """持久化「AI 按需工具取数」开关。"""
    _save_ai_conf(tools=on)


# ---- v7.5.28 AI 多接口列表：任意添加/编辑/删除 OpenAI 兼容接口，
# 模型下拉聚合**所有接口**的 /models；选择「接口名/模型ID」自动路由到
# 对应接口（base+key），不再单接口写死。ini [ai_providers] list=JSON。----

AI_PROVIDERS = []               # [{id,name,base_url,api_key,enabled}]
AI_PROVIDER_ACTIVE = "main"     # 当前接口 id（base/key 镜像到 [deepseek]）
_AI_PROV_CACHE = {"ts": 0.0, "labels": [], "map": {}}


def _load_ai_providers():
    """读 ini 接口列表；首次运行自动迁移 [deepseek] 主接口 + [ollama] 备选。"""
    global AI_PROVIDERS, AI_PROVIDER_ACTIVE
    raw = _ai_ini_get("ai_providers", "list", "")
    if raw:
        try:
            AI_PROVIDERS = [p for p in json.loads(raw)
                            if isinstance(p, dict) and p.get("base_url")]
        except Exception:
            AI_PROVIDERS = []
    AI_PROVIDER_ACTIVE = _ai_ini_get("ai_providers", "active", "main")
    if not AI_PROVIDERS:
        AI_PROVIDERS = [{
            "id": "main", "name": "主接口", "base_url": AI_BASE_URL,
            "api_key": _ai_ini_get("deepseek", "api_key", ""),
            "enabled": True}]
        _fb_base = _ai_ini_get("ollama", "base_url", "")
        if _fb_base:
            AI_PROVIDERS.append({
                "id": "fallback", "name": "Ollama备选",
                "base_url": _fb_base,
                "api_key": _ai_ini_get("ollama", "api_key", ""),
                "enabled": _ai_ini_get("ollama", "enabled", "1") != "0"})
        _save_ai_providers()
    if not any(p.get("id") == AI_PROVIDER_ACTIVE for p in AI_PROVIDERS):
        AI_PROVIDER_ACTIVE = AI_PROVIDERS[0]["id"]


def _save_ai_providers():
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        if not cp.has_section("ai_providers"):
            cp.add_section("ai_providers")
        cp.set("ai_providers", "list",
               json.dumps(AI_PROVIDERS, ensure_ascii=False))
        cp.set("ai_providers", "active", AI_PROVIDER_ACTIVE)
        _write_ini_atomic(cp)
    except Exception:
        log.exception("保存AI接口列表失败")


def _ai_provider(pid):
    return next((p for p in AI_PROVIDERS if p.get("id") == pid), None)


def _ai_route_for_model(model):
    """模型串路由：'接口名/模型ID' → (base, key, 模型ID, True)；
    无前缀/前缀不匹配任何接口 → 当前活动接口 (AI_BASE_URL, get_ai_key(),
    原串, False)。模型ID本身含 '/'（如 meta-llama/…）不误判。
    v7.5.29：裸模型ID经聚合缓存自动解析——唯一命中某接口时路由过去
    （如 sm703:latest 只在本地 Ollama，此前被发往主接口报模型不存在）；
    命中的是活动接口自身时保持非路由（保留失败自动切备选行为）。"""
    m = (model or "").strip()
    if "/" in m:
        pname, mid = m.split("/", 1)
        p = next((p for p in AI_PROVIDERS
                  if p.get("name") == pname and mid), None)
        if p:
            return (_normalize_ai_base(p["base_url"]),
                    (p.get("api_key") or "").strip(), mid, True)
    if m:
        # 冷缓存兜底（v7.5.66）：模型列表还没后台拉完就用裸名聊天时，
        # 缓存为空会误判未命中、把 sm703:latest 发往活动接口（DeepSeek）
        # 报“模型不存在”——即用户感知的“sm703 拉不起来”。缓存为空时
        # 同步补拉一次（并行、8s 上限；10 分钟缓存使此路只走第一次）。
        if not _AI_PROV_CACHE.get("map"):
            try:
                fetch_all_provider_models(timeout=8)
            except Exception:
                pass
        hits = [p for p in AI_PROVIDERS
                if m in (_AI_PROV_CACHE["map"].get(p.get("id")) or [])]
        if len(hits) == 1 and hits[0].get("id") != AI_PROVIDER_ACTIVE:
            p = hits[0]
            return (_normalize_ai_base(p["base_url"]),
                    (p.get("api_key") or "").strip(), m, True)
    return AI_BASE_URL, get_ai_key(), m or AI_MODEL, False


def fetch_all_provider_models(force=False, timeout=15):
    """聚合所有启用接口的 /models → ['接口名/模型ID', ...]（10分钟缓存，
    并行拉取；单接口失败不影响其它）。活动接口的裸模型ID也保留（兼容）。"""
    now = time.time()
    if not force and now - _AI_PROV_CACHE["ts"] < 600 \
            and _AI_PROV_CACHE["labels"]:
        return list(_AI_PROV_CACHE["labels"])
    from concurrent.futures import ThreadPoolExecutor
    provs = [p for p in AI_PROVIDERS if p.get("enabled", True)]
    if not provs:
        return []

    def _one(p):
        try:
            key = (p.get("api_key") or "").strip() or get_ai_key()
            return p["id"], fetch_ai_models(key, p["base_url"], timeout)
        except Exception:         # noqa: BLE001 - 单接口失败静默
            return p["id"], []

    mp = {}
    with ThreadPoolExecutor(max_workers=min(6, len(provs))) as ex:
        for pid, models in ex.map(_one, provs):
            mp[pid] = models
    labels = []
    for p in provs:
        for m in mp.get(p["id"]) or []:
            labels.append(f"{p['name']}/{m}")
    act = _ai_provider(AI_PROVIDER_ACTIVE)
    if act:
        labels += [m for m in mp.get(act["id"]) or []]   # 裸ID兼容
    labels = list(dict.fromkeys(labels))
    _AI_PROV_CACHE.update(ts=now, labels=labels, map=mp)
    return labels


_load_ai_providers()


# ================= 荐股权限（板块/行业，供设置与荐股过滤共用） =================

PICK_PERMS = {"industries": set(), "boards": set()}


def _load_pick_perms():
    """从 ini [picks] 读取荐股权限；空集=不限制。"""
    inds = {x.strip() for x in
            _ai_ini_get("picks", "industries", "").split(",") if x.strip()}
    boards = {x.strip() for x in
              _ai_ini_get("picks", "boards", "").split(",") if x.strip()}
    PICK_PERMS["industries"] = inds
    PICK_PERMS["boards"] = boards
    return PICK_PERMS


_load_pick_perms()


def picks_conf() -> dict:
    """荐股设置：AI自动选档 / 风险偏好 / 股票池口径。"""
    _tiers = ("稳健", "均衡", "激进")
    return {
        "ai_auto_tier": _ai_ini_get("picks", "ai_auto_tier", "0") == "1",
        "risk_pref": (_ai_ini_get("picks", "risk_pref", "稳健") or "稳健")
        if _ai_ini_get("picks", "risk_pref", "稳健") in _tiers
        else "稳健",
        "universe": (_ai_ini_get("picks", "universe", "all") or "all")
        if _ai_ini_get("picks", "universe", "all")
        in ("all", "main", "etf", "all_etf")
        else "all",
    }


def picks_exclude_loss() -> bool:
    """v6.2.4：生产端荐股/目标持仓是否剔除亏损股（动态 PE≤0）。
    默认开；ini [picks] exclude_loss=0 关闭；PE 缺失的标的不受影响。"""
    try:
        return _ai_ini_get("picks", "exclude_loss", "1") != "0"
    except Exception:
        return True


def pick_allowed(code: str, industry: str = "") -> bool:
    """荐股权限判断：板块集合/行业集合为空表示不限制该项。"""
    boards = PICK_PERMS.get("boards") or set()
    if boards:
        if _is_etf(code):
            b = "ETF"
        elif code.startswith(("sh60", "sz00")):
            b = "主板"
        elif code.startswith("sz30"):
            b = "创业板"
        elif code.startswith("sh68"):
            b = "科创板"
        else:
            b = "其他"
        if b not in boards:
            return False
    inds = PICK_PERMS.get("industries") or set()
    if inds and (industry or "").strip() not in inds:
        return False
    return True


# ================= 数据源熔断器（针对503限流） =================

_SRC_CB = {}                    # 源名 -> [连续失败数, 熔断截止时间戳]
_CB_LOCK = threading.Lock()
_CB_THRESHOLD = 2               # 连续失败N次触发熔断
_CB_BASE_COOLDOWN = 60.0        # 首次熔断冷却60秒
_CB_MAX_COOLDOWN = 600.0        # 冷却上限10分钟


def _cb_ok(name):
    """源当前是否可用（未熔断）。"""
    st = _SRC_CB.get(name)
    return not (st and st[1] > 0 and time.time() < st[1])


def _cb_record(name, ok, err=None):
    """上报数据源一次请求结果。

    - 成功 → 计数清零，立即结束熔断（半开探测成功）；
    - 失败且属限流类(503等) → 连续失败数+1，达到阈值按
      cooldown = min(BASE * 2^(n-THRESHOLD), MAX) 指数延长熔断时间；
    - 普通网络错误只累计失败数，不单独延长冷却。"""
    ratelimited = (not ok) and _is_ratelimit_err(err) if err is not None \
        else False
    with _CB_LOCK:
        st = _SRC_CB.setdefault(name, [0, 0.0])
        if ok:
            st[0], st[1] = 0, 0.0
            return
        st[0] += 1
        if ratelimited and st[0] >= _CB_THRESHOLD:
            cd = min(_CB_BASE_COOLDOWN *
                     (2 ** (st[0] - _CB_THRESHOLD)), _CB_MAX_COOLDOWN)
            st[1] = max(st[1], time.time() + cd)


def _is_ratelimit_err(e):
    """识别服务端限流/封禁类错误：HTTP 429/501/502/503/504 或连接被重置。

    东财反爬/整域故障表现为 RemoteDisconnected / Connection reset
    （非 HTTP 状态码），同样应触发熔断降级，避免每个源反复撞墙；
    腾讯对反爬域名（如 web.ifzq 的 hfq 请求）返回 501，若不纳入熔断，
    配置里的死源会每只股票都被重试一次。"""
    code = getattr(e, "code", None)
    if code is not None:
        return code in (429, 501, 502, 503, 504)
    s = str(e)
    if any(c in s for c in ("RemoteDisconnected", "Remote end closed",
                            "Connection reset", "Connection aborted",
                            "连接被重置")):
        return True
    return any(c in s for c in ("501", "502", "503", "504", "429",
                                "Service Unavailable", "rate_limited",
                                "Fuyao限流"))


def _backoff_delay(attempt, base=0.5, cap=6.0):
    """指数退避 + 抖动：base * 2^attempt，上限cap，±25%随机抖动防雪崩。"""
    d = min(base * (2 ** attempt), cap)
    import random
    return d * (0.75 + random.random() * 0.5)


# ---- 代理路由策略：国内行情直连优先，代理故障自动旁路 ----
_PROXY_DEAD_UNTIL = [0.0]       # 代理连接失败后的旁路截止时间
_PROXY_LOCK = threading.Lock()

# 国内行情域名：走本地代理会绕境外节点，易被服务端重置/限流
_DOMESTIC_SUFFIX = (
    "eastmoney.com", "gtimg.cn", "qq.com", "sinajs.cn", "sina.com.cn",
    "sina.com", "163.com", "126.net", "sse.com.cn", "szse.cn",
    "cninfo.com.cn", "csindex.com.cn", "10jqka.com.cn",
    "aicubes.cn",
)


def _is_domestic_url(url):
    """国内行情域名判断（含子域）。"""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except Exception:
        return False
    return any(host == s or host.endswith("." + s)
               for s in _DOMESTIC_SUFFIX)


def _is_tailnet_url(url):
    """Tailscale 内网地址（v7.5.17）：*.ts.net MagicDNS 域名或
    100.64.0.0/10 CGNAT IP。本地代理转发不了 100.x，这类地址必须直连。"""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except Exception:
        return False
    if host == "ts.net" or host.endswith(".ts.net"):
        return True
    m = re.match(r"^100\.(\d+)\.", host)
    return bool(m and 64 <= int(m.group(1)) <= 127)


def _proxy_dead():
    with _PROXY_LOCK:
        return time.time() < _PROXY_DEAD_UNTIL[0]


def _mark_proxy_dead(seconds=120):
    """代理被拒（软件未开/端口关闭）后暂时旁路，避免每次双倍超时。"""
    with _PROXY_LOCK:
        _PROXY_DEAD_UNTIL[0] = time.time() + seconds


def _open_url(req, url, timeout):
    """按源类型选通道：国内直连优先，国外代理优先；代理被拒自动旁路。

    返回响应字节；两个通道都失败时抛最后一个异常。"""
    can_proxy = _PROXY_OPENER is not None and not _proxy_dead()
    if _is_tailnet_url(url):
        order = [None]                 # tailnet 内网必须直连（代理到不了 100.x）
    elif not can_proxy:
        order = [None]
    elif _is_domestic_url(url):
        order = [None, _PROXY_OPENER]      # 国内：直连失败再试代理
    else:
        order = [_PROXY_OPENER, None]      # 国外（AI接口等）：代理优先
    last = None
    for opener in order:
        try:
            if opener is None:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return r.read()
            with opener.open(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            if last is None:
                last = e      # 保留首选通道的错误（更具代表性）
            if opener is not None and "refused" in str(e).lower():
                _mark_proxy_dead()
                log.debug("代理不可用，改为直连 %s: %s", url[:60], e)
            continue
    raise last if last is not None else RuntimeError("无可用网络通道")


def _is_net_down_err(e):
    """连接类失败（目标不可达/DNS失败/超时）——离线熔断判定依据。

    服务器可达的错误**不算**：HTTP 4xx/5xx（有响应）与 Connection reset
    （东财反爬典型表现）都不计入，避免把单源反爬误判成整机离线。"""
    if e is None:
        return False
    if getattr(e, "code", None) is not None:
        return False
    s = str(e).lower()
    for key in ("connection refused", "timed out", "timeout",
                "temporary failure", "name or service not known",
                "nodename nor servname", "unknown host",
                "network is unreachable", "no route to host",
                "网络不可达"):
        if key in s:
            return True
    return False


# ---- 离线熔断（v6.6.5 无网启动优化）----
# 连续 ≥3 次连接类失败 → 判定网络离线 120s：期间 _http_get 直接快速失败
# （毫秒级），不再逐源等 15-20s 超时×重试，启动/分析立即走缓存。
# 任一请求成功即恢复；离线到期后自动半开放行探测。
_NET_DOWN_UNTIL = [0.0]
_NET_FAILS = [0]
_NET_LOCK = threading.Lock()
_NET_FAIL_TH = 3
_NET_DOWN_SECONDS = 120.0


def _net_gate():
    """离线期内快速失败（抛出即放弃本次请求）。"""
    with _NET_LOCK:
        if time.time() < _NET_DOWN_UNTIL[0]:
            raise RuntimeError("网络不可达(离线快速失败)")


def _net_record(ok, err=None):
    """上报请求结果给离线熔断器（成功清零；连接类失败累计判定）。"""
    with _NET_LOCK:
        if ok:
            if _NET_FAILS[0] or _NET_DOWN_UNTIL[0]:
                log.info("网络恢复，退出离线模式")
            _NET_FAILS[0] = 0
            _NET_DOWN_UNTIL[0] = 0.0
            return
        if _is_net_down_err(err):
            _NET_FAILS[0] += 1
            if _NET_FAILS[0] >= _NET_FAIL_TH:
                if time.time() >= _NET_DOWN_UNTIL[0]:
                    log.warning("连续 %d 次连接失败，判定网络离线 %.0f 秒"
                                "（期间直接走缓存，到时自动重试）",
                                _NET_FAILS[0], _NET_DOWN_SECONDS)
                _NET_DOWN_UNTIL[0] = time.time() + _NET_DOWN_SECONDS


def _http_get(url, retries=3, timeout=15, decode="utf-8", headers=None,
              src_name=None, min_interval=None):
    """HTTP GET（带限流感知重试 + 离线熔断）。

    - 普通错误：指数退避+抖动后原URL重试；
    - 503/429等限流：只做最多1次退避重试就抛出，
      让上层多源切换/熔断机制接管，避免反复撞同一限流IP。
    - 离线（连续连接类失败）：直接快速失败，让上层走缓存降级；
    - src_name 非空时向数据源熔断器上报成败。"""
    last = None
    hdr = {"User-Agent": "Mozilla/5.0"}
    if headers:
        hdr.update(headers)
    ok_flag = False
    try:
        _net_gate()
        interval = (_MIN_INTERVAL if min_interval is None
                    else max(0.0, float(min_interval)))
        for a in range(retries):
            with _THROTTLE_LOCK:
                wait = interval - (time.time() - _LAST_REQ[0])
                if wait > 0:
                    time.sleep(wait)
                _LAST_REQ[0] = time.time()
            try:
                req = urllib.request.Request(url, headers=hdr)
                txt = _open_url(req, url, timeout).decode(
                    decode, errors="ignore")
                ok_flag = True
                return txt
            except Exception as e:
                last = e
                # 限流类错误：退避后仅再试一次即放弃（快速切源）
                eff_retries = min(retries, 2) if _is_ratelimit_err(e) \
                    else retries
                if a + 1 >= eff_retries:
                    break
                time.sleep(_backoff_delay(a))
        raise RuntimeError(f"网络请求失败: {last}")
    finally:
        if src_name:
            _cb_record(src_name, ok_flag, last)
        _net_record(ok_flag, last)


# ================= 交易日辅助 =================

def _dstr(d):
    return d.strftime("%Y-%m-%d")


def _prev_weekday(d):
    import datetime
    d -= datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d


def _is_index_code(code: str) -> bool:
    """是否指数代码（sh000* / sz399*）：指数日K用作全库交易日历锚。"""
    return code.startswith(("sh000", "sz399"))


_INDEX_TD_CACHE = {"ts": 0.0, "date": ""}
_INDEX_PULL_TS = [0.0]          # 最近一次指数拉取尝试（防收盘后重复空拉）


def _index_last_td(max_age=60.0):
    """库内指数日K的最新日期（=真实上一交易日，节假日安全），60s 缓存。
    指数只有 3 只且由 stale_codes/analyze 持续回补，适合做全库日历锚。"""
    now = time.time()
    if now - _INDEX_TD_CACHE["ts"] < max_age:
        return _INDEX_TD_CACHE["date"]
    d = ""
    try:
        with db_conn() as conn:
            row = conn.execute(
                "SELECT MAX(date) FROM daily_bars WHERE code IN "
                "('sh000001','sz399001','sz399006')").fetchone()
        d = (row[0] or "") if row else ""
    except Exception:
        log.debug("指数日历锚读取失败", exc_info=True)
    _INDEX_TD_CACHE["date"], _INDEX_TD_CACHE["ts"] = d, now
    return d


def _index_expected_td():
    """指数应有最新日K：收盘后（当日确为交易日）为今日，否则维持库内锚。

    指数是交易日历锚，不能像个股那样用锚否定自身更新；这里用行情快照
    （`_allow_today_bar`）判定"收盘后"才要求今日数据，盘中/休市一律回到锚。
    修复 2026-09-26：此前按自然日历把休市日（中秋 09-25）当应有交易日，
    周末每次用到指数K线（分析/市场简报/消融 regime）都联网重拉一遍。
    v6.5.4：锚死（落后上一工作日 >5 自然日，指数K线长期断更）时退回
    自然日历口径，让指数自身被判过期而联网补拉，锚得以自我修复；
    否则指数会永远「新鲜」，整个市场的日历锚也被锁死在旧日期。"""
    if _allow_today_bar() and time.time() - _INDEX_PULL_TS[0] >= 300:
        return _dstr(datetime.date.today())
    naive = _dstr(_prev_weekday(datetime.date.today()))
    anchor = _index_last_td()
    if anchor and anchor < naive and not _anchor_dead(anchor, naive):
        return anchor
    return naive


def _anchor_dead(anchor: str, naive: str, max_lag: int = 5) -> bool:
    """v6.5.4：指数日历锚是否严重失真（！=节假日）。

    锚只允许落后 naive ≤ max_lag 个自然日（覆盖中秋/国庆长假）；
    落后更多说明指数K线本身断了更新（比如指数拉取长期失败后，锚停在
    旧日期），此时锚会把全库判「新鲜」——个股停在下载数据前、指数也
    永不重拉，形成「不爬新数据」的死锁。判死则改用自然日历口径强制
    全库重拉（指数也会被判过期而补上）。"""
    import datetime
    a = "".join(ch for ch in (anchor or "") if ch.isdigit())
    n = "".join(ch for ch in (naive or "") if ch.isdigit())
    if len(a) != 8 or len(n) != 8:
        return False
    try:
        a = datetime.date(int(a[:4]), int(a[4:6]), int(a[6:8]))
        n = datetime.date(int(n[:4]), int(n[4:6]), int(n[6:8]))
    except Exception:
        return False
    return (n - a).days > max_lag


def last_completed_td():
    """库中最后一天日K应为的日期（节假日安全）。

    自然日历（收盘后≥15:05取今日，否则上一工作日）只作上界；当上一"应该
    交易日"实际休市（中秋/国庆调休）时，以库内指数日K最新日期为准——但
    仅当锚没死（见 `_anchor_dead`）：锚落后自然日历 >5 天时按自然日历
    强制拉取，防止指数断更新把整个市场锁死在旧数据上（v6.5.4）。
    修复 2026-09-26：休市日 prev_weekday 指向未开市的日历工作日（如中秋
    09-25），全库 7000+ 对象被判"过期"而反复联网空拉（1.7G 缓存仍拉取）。"""
    if _allow_today_bar():
        return _dstr(datetime.date.today())
    naive = _dstr(_prev_weekday(datetime.date.today()))
    anchor = _index_last_td()
    if anchor and anchor < naive and not _anchor_dead(anchor, naive):
        return anchor
    return naive


# 上证指数最近一次行情快照日期（YYYYMMDD）：判定今日是否交易日
# （节假日/休市时快照日期会停在上一交易日，避免把今天当交易日空拉K线）
_LAST_INDEX_SNAP_DATE = [""]


def _note_index_snap(t):
    """记录上证指数快照日期（只由指数行情调用，个股停牌不影响休市判定）。"""
    d = (t or "")[:8].replace("-", "")
    if len(d) == 8 and d.isdigit() and d > _LAST_INDEX_SNAP_DATE[0]:
        _LAST_INDEX_SNAP_DATE[0] = d


def _today_is_session():
    """今日是否交易日：有今日指数快照→是；快照落后且已过开盘→否；
    快照缺失或时间戳非法时，周六/周日按非交易日处理（v7.1.1）。

    修复「周六早间打开程序（指数快照尚未加载/未更新到今日）时，
    T 日预测被错标为『今日(T)』、锚定又按未开盘处理」的 K 线异常：
    旧逻辑两分支都不命中 → 返回 None → analyze 误判今日开盘中。
    周末调休开市的极端场景仍由指数快照 d>=today 分支覆盖（快照优先）。"""
    d = _LAST_INDEX_SNAP_DATE[0]
    today = time.strftime("%Y%m%d")
    if d and d >= today:
        return True
    try:
        import datetime
        wd = datetime.date.today().weekday()
    except Exception:
        wd = 0
    if d:
        if 0 <= wd < 5:
            pass
        else:
            return False     # 快照落后 + 周末 → 必非交易日
        if time.strftime("%H%M") >= "0915":
            return False
        return None
    # 快照未知：周六日直接按非交易日（周一~周五维持 None 等快照）
    if wd >= 5:
        return False
    return None


def _allow_today_bar():
    """是否允许今日日K入库：工作日且已过 15:05（数据已收盘定型），
    且指数快照未表明今日休市（节假日/周末调休）。"""
    import datetime
    if not (datetime.date.today().weekday() < 5
            and time.strftime("%H:%M") >= "15:05"):
        return False
    return _today_is_session() is not False


# ================= 日K增量缓存 =================

_ROWS_CACHE = {}              # code -> (sig, rows)；sig=(count,maxdate)
_ROWS_CACHE_MAX = 128         # 容量上限（满则清空，简单 LRU 替代）


def _db_rows(conn, code):
    # 不要重复载入：先用轻量聚合(COUNT/MAX，走 code 索引)探测是否变化，
    # 未变则复用内存副本，避免每次全历史重读 SQLite（get_daily 一次调用
    # 会多处读同一股）。写库后 count/maxdate 变化 → 签名失配自动失效。
    try:
        s = conn.execute(
            "SELECT COUNT(*), MAX(date) FROM daily_bars WHERE code=?",
            (code,)).fetchone()
        sig = (s[0], s[1]) if s else (0, None)
    except Exception:
        sig = None
    if sig is not None:
        ent = _ROWS_CACHE.get(code)
        if ent and ent[0] == sig:
            return [dict(r) for r in ent[1]]   # 副本，防调用方就地修改污染缓存
    rows = conn.execute(
        "SELECT date,open,high,low,close,vol FROM daily_bars "
        "WHERE code=? ORDER BY date", (code,)).fetchall()
    out = [{"date": r[0], "open": r[1], "high": r[2], "low": r[3],
             "close": r[4], "vol": r[5] or 0.0} for r in rows]
    if sig is not None:
        if len(_ROWS_CACHE) >= _ROWS_CACHE_MAX:
            try:
                _ROWS_CACHE.pop(next(iter(_ROWS_CACHE)), None)
            except Exception:
                _ROWS_CACHE.clear()
        _ROWS_CACHE[code] = (sig, out)
    return out


def db_hist_count(code: str) -> int:
    """快速返回该股缓存的日K总根数（仅查库，不联网）。"""
    try:
        with db_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM daily_bars WHERE code=?",
                (code,)).fetchone()
            return row[0] if row else 0
    except Exception:
        log.exception("db_hist_count failed: %s", code)
        return 0


def _db_rows_batch(conn, codes):
    """批量读取多只股票缓存，返回 {code: [row_dict,...]}。单次连接。"""
    placeholders = ",".join("?" for _ in codes)
    cur = conn.execute(
        f"SELECT code,date,open,high,low,close,vol FROM daily_bars "
        f"WHERE code IN ({placeholders}) ORDER BY code,date", codes)
    out = {}
    for r in cur:
        code = r[0]
        if code not in out:
            out[code] = []
        out[code].append({"date": r[1], "open": r[2], "high": r[3],
                          "low": r[4], "close": r[5], "vol": r[6] or 0.0})
    return out


def _bar_ok(r):
    """K线数据结构合法性校验：剔除脏数据（缺失/非正价/高低颠倒）。
    影线比例不再作为剔除依据——低价股分值效应下正常K线会被大量误杀
    （实测老数据误杀率30%+），价格异常由 _bars_anomalous 涨跌幅校验兜底。"""
    o, h, l, c = r["open"], r["high"], r["low"], r["close"]
    if None in (o, h, l, c):
        return False
    if min(o, h, l, c) <= 0:
        return False
    if h < l:
        return False
    return True


def sanitize_daily_db() -> None:
    """历史脏数据清理（仅手动调用；缓存默认不自动清理，保持大数据量提升准头）。"""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT code,date,open,high,low,close FROM daily_bars").fetchall()
        bad = [(c, d) for c, d, o, h, l, cl in rows
               if not _bar_ok({"open": o, "high": h, "low": l, "close": cl})]
        if bad:
            conn.executemany(
                "DELETE FROM daily_bars WHERE code=? AND date=?", bad)
            conn.commit()


def _limit_pct(code, name, date):
    """该股当日允许的涨跌幅限制(%)，无限制返回None。
    - 港股/美股/期货/加密无涨跌停限制（v6.6.5 多市场）；
    - 主板普通股10%；主板ST在2026-07-06新规实施前为5%，之后统一10%
    - 创业板2020-08-24注册制改革后20%（含ST）、科创板20%（含ST）
    - 北交所30%
    - 1996-12-16涨跌停板制度实施前不限"""
    if _market_of(code) != "cn":
        return None              # 港美期市无涨跌停（加密 7×24）
    if date < "1996-12-16":
        return None
    if code.startswith("bj"):
        return 30.0
    board = code[2:4] if len(code) >= 4 else ""
    if board == "68":              # 科创板
        return 20.0
    if board == "30":              # 创业板
        return 20.0 if date >= "2020-08-24" else 10.0
    if (name and "ST" in name.upper()
            and date < "2026-07-06"):   # 主板ST旧规5%
        return 5.0
    return 10.0


def _is_etf(code):
    """是否ETF/LOF代码：沪 51/56/58，深 15/16/18 开头。"""
    pre = code[2:4] if len(code) >= 4 else ""
    return pre in ("51", "56", "58", "15", "16", "18")


def _bars_anomalous(rows, code, name=""):
    """相邻日涨跌幅超出涨跌停允许范围即视为数据异常。

    - 个股：容差 涨跌停+3pp。
    - ETF/LOF：除权除息、份额折算/拆分会产生单根K线的大跳变
      （分红 ±10%+、折算可能 ±66%/±200%），但折算通常只影响单日，
      跳变后价格恢复连续。因此对 ETF 采用「孤立跳变放行」策略：
      只有**连续**出现超阈值大跳变（≥2次相邻）才判为数据错误；
      单次孤立大跳变视为合法除权/折算。
    - 历史不足30根的新股跳过检查。
    - 2026-09-25 误报豁免（曾把深历史整只误替换为短数据）：退市整理期整体跳过；
      序列前10根（注册制新股前5日不设限）；相邻两根日历间隔>30天（长期停牌复牌/
      退市整理首日不设限）；主板ST旧规5%按现名回溯会误伤非ST历史段，放宽到10%。
    """
    if len(rows) < 30:
        return False
    if code.startswith(("sh000", "sz399")):   # 指数不受涨跌停约束
        return False
    if "退" in (name or ""):       # 退市整理：首日不设限且数据不再用于决策
        return False
    import datetime
    is_etf = _is_etf(code)
    threshold_extra = 12.0 if is_etf else 0.0
    # 记录每根是否超阈值
    flags = []
    for idx, (prev, r) in enumerate(zip(rows, rows[1:])):
        pc = prev.get("close")
        c = r.get("close")
        if not pc or pc <= 0 or not c or c <= 0:
            flags.append(False)
            continue
        if idx < 10:               # 新股上市初段（前5个交易日不设涨跌幅）
            flags.append(False)
            continue
        try:                       # 长期停牌复牌/退市整理首日
            d0 = datetime.date.fromisoformat(prev["date"])
            d1 = datetime.date.fromisoformat(r["date"])
            if (d1 - d0).days > 30:
                flags.append(False)
                continue
        except (ValueError, KeyError, TypeError):
            pass
        lim = _limit_pct(code, name, r["date"])
        if lim is None:
            flags.append(False)
            continue
        if lim < 10.0:             # 主板ST旧规5%：现名回溯历史会误伤，放宽到10%
            lim = 10.0
        chg = abs(c / pc - 1) * 100
        flags.append(chg > lim + 3.0 + threshold_extra)
    if not any(flags):
        return False
    # 非ETF：任一超阈值即异常
    if not is_etf:
        return True
    # ETF：连续超阈值（相邻两根都异常）才判异常；孤立单次跳变放行
    for i in range(1, len(flags)):
        if flags[i] and flags[i - 1]:
            return True
    return False


# ================= 多源日K获取 =================

def _code_to_163(full):
    """腾讯代码 → 网易163代码：sh600519 → 0600519, sz002241 → 1002241"""
    if full.startswith("sh"):
        return "0" + full[2:]
    if full.startswith("sz"):
        return "1" + full[2:]
    return None


def _code_to_em(full):
    """腾讯代码 → 东财代码：sh600519 → 1.600519, sz002241 → 0.002241"""
    if full.startswith("sh"):
        return "1." + full[2:]
    if full.startswith("sz"):
        return "0." + full[2:]
    return None


def _fetch_tencent(full, count=600, host=None, fq="hfq"):
    """腾讯K线。host 可换备用域名（主域被限流时走代理域/HTTP域）。

    fq='hfq'（默认，后复权，永远为正、乘法口径）；fq='qfq' 为腾讯
    除权公式前复权（现金分红做减法，长期高分红股会趋近 0/为负——
    已证实为此前全库假跳变根因，勿再入库）；fq='' 为不复权。
    返回 rows；原始实时价从响应 qt 字段解析（_tx_last_raw）。
    """
    host = host or KLINE_URL
    param = (f"?param={full},day,,,{count},{fq}" if fq
             else f"?param={full},day,,,{count},")
    txt = _http_get(host + param, decode="utf-8", retries=1, timeout=8)
    kd = json.loads(txt)
    d = (kd.get("data") or {}).get(full) or {}
    key = {"hfq": "hfqday", "qfq": "qfqday"}.get(fq, "day")
    bars = d.get(key) or d.get("day") or []
    out = []
    for b in bars:
        try:
            if float(b[2]) <= 0:
                continue
            out.append({"date": b[0], "open": float(b[1]),
                        "close": float(b[2]), "high": float(b[3]),
                        "low": float(b[4]), "vol": float(b[5])})
        except (ValueError, IndexError):
            continue
    try:
        _tx_raw_cache[full] = _tx_quote_raw(d.get("qt"))
    except Exception:
        pass
    return out


_tx_raw_cache = {}
_LAST_RAW = {}

# v6.2.3：回填链路「已取到的腾讯不复权尾部」提示表——`_bf_fetch_one` 写入、
# `_sync_adjust` 优先消费，省掉两处逐股重复网络请求（原：_raw_last_price +
# _sync_adjust 各拉一次腾讯 raw，每股 5 次请求 → 3 次）。
_BF_RAW_HINT = {}


_SINA_FQ_CACHE = {}


def _sina_hfq_factors(full, min_interval=None):
    """新浪后复权因子 [(date,factor)] 升序；无数据返回 []；解析失败抛异常。

    v6.1.5 热修⑪：腾讯 hfq 实测为分段仿射 `hfq≈a×不复权价+b`，段内日收益
    被缩放（浦发 0.63/茅台 0.82/申华 1.75），不能作为收益口径。新浪
    `/realstock/company/<code>/hfq.js` 给出乘法累计因子，×不复权日K 才是真
    后复权（段内收益=不复权收益、除权日按因子跳变）。"""
    if full in _SINA_FQ_CACHE:
        return _SINA_FQ_CACHE[full]
    import re
    url = ("https://finance.sina.com.cn/realstock/company/"
           f"{full}/hfq.js")
    txt = _http_get(url, retries=2, timeout=15, decode="utf-8",
                    headers={"Referer": "https://finance.sina.com.cn/"},
                    min_interval=min_interval)
    m = re.search(r"=\s*(\{.*\})", txt, re.S)
    if not m:
        raise RuntimeError("新浪复权因子解析失败")
    data = (json.loads(m.group(1)).get("data") or [])
    ev = sorted((it["d"], float(it["f"])) for it in data if it.get("d"))
    _SINA_FQ_CACHE[full] = ev
    return ev


def _apply_hfq_factors(rows, factors):
    """不复权 rows × 因子 → 后复权 rows（价×f，量不变）。"""
    import bisect
    ds = [d for d, _ in factors]
    fs = [f for _, f in factors]
    out = []
    for r in rows:
        i = bisect.bisect_right(ds, r["date"]) - 1
        f = fs[i] if i >= 0 else fs[0]
        out.append({"date": r["date"], "open": r["open"] * f,
                    "close": r["close"] * f, "high": r["high"] * f,
                    "low": r["low"] * f, "vol": r["vol"]})
    return out


def _fetch_tencent_mul(full, count=600, host=None, page=800):
    """腾讯不复权 + 新浪因子 = 真乘法后复权（替代腾讯 hfq 仿射口径）。

    ETF/LOF 新浪无有效因子 → 退腾讯 qfq（日收益同样与不复权一致）；
    指数/无事件个股 → 不复权即后复权。新浪因子不可得时抛异常，
    调用方保留本地缓存，绝不回写仿射 hfq。"""
    rows = _fetch_tencent(full, count=count, host=host, fq="")
    if not rows:
        return []
    factors = _sina_hfq_factors(full)
    if any(abs(f - 1.0) > 1e-9 for _, f in factors):
        return _apply_hfq_factors(rows, factors)
    if _is_etf(full):
        return _fetch_tencent(full, count=count, host=host, fq="qfq") or rows
    return rows


def _tx_quote_raw(qt):
    """从腾讯若快照 qt 里取最新原始价（不复权）。"""
    if not isinstance(qt, dict):
        return None
    for v in qt.values():
        if isinstance(v, (list, tuple)) and len(v) > 3:
            try:
                p = float(v[3])
                if p > 0:
                    return p
            except (TypeError, ValueError):
                continue
    return None


def _raw_last_price(full):
    """最新不复权收盘价（腾讯快照优先，其次东财 fqt=0，最后缓存）。
    用于把后复权价缩放到"乘法前复权"显示口径。失败返回 None。"""
    p = _tx_raw_cache.get(full)
    if p:
        return p
    try:
        rows = _fetch_tencent(full, count=5, fq="")
        if rows:
            return rows[-1]["close"]
    except Exception:
        pass
    try:
        rows = _fetch_eastmoney(full, count=5, fqt=0)
        if rows:
            return rows[-1]["close"]
    except Exception:
        pass
    v = _LAST_RAW.get(full)
    return v


def _set_adjust(full, k):
    """记录显示缩放系数 K=真实现价/后复权末价，供 get_daily 转乘法前复权。"""
    if not k or k <= 0:
        return
    try:
        with db_conn(commit=True) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS adjust("
                         "code TEXT PRIMARY KEY, k REAL, ts REAL)")
            conn.execute("INSERT OR REPLACE INTO adjust VALUES(?,?,?)",
                         (full, float(k), time.time()))
    except Exception:
        log.exception("adjust 写入失败 %s", full)


def _get_adjust(full):
    try:
        with db_conn() as conn:
            r = conn.execute("SELECT k FROM adjust WHERE code=?",
                             (full,)).fetchone()
        return float(r[0]) if r and r[0] else None
    except Exception:
        return None


def _sync_adjust(full, rows, raw_map=None):
    """按「同一交易日」配对刷新显示缩放系数 k=raw_close/hfq_close。

    修复 2026-09-16：旧实现用实时价配库内最后 hfq bar，若日K落后数日
    （盘中/未回填），会把整段历史价格按「最新价/落后日价」缩放错
    （如京东方A显示昨收=今日价）。现在优先用远端不复权日K与 hfq 日K
    的同一日期配对；仅当 hfq 末 bar 就是今天时才允许用实时价兜底。
    v6.2.3：raw_map 可由调用方传入（回填链路复用 `_bf_fetch_one` 已抓到的
    腾讯不复权数据，走 `_BF_RAW_HINT`），省一次逐股网络请求。"""
    if not rows:
        return
    try:
        if raw_map is None:
            raw_map = _BF_RAW_HINT.pop(full, None)
        if not raw_map:
            raw_map = {}
            try:
                for r in (_fetch_tencent(full, count=6, fq="") or []):
                    if r.get("close") and r.get("date"):
                        raw_map[r["date"]] = r["close"]
            except Exception:
                pass
        k = None
        for r in reversed(rows[-8:]):
            rc = raw_map.get(r["date"])
            if rc and r.get("close") and r["close"] > 0:
                k = rc / r["close"]
                break
        if k is None:
            # v7.5.84：腾讯 raw 拉不到时用本地 quote_cache 参考价兜底
            #（周末/网络抖动不再残留旧 k——前复权整段替换后 k 会正确置 1）。
            ref = _cached_quote_ref(full, rows[-1]["date"])
            last = rows[-1]["close"]
            if ref and last and last > 0:
                k = ref / last
        if k is None:
            raw = _raw_last_price(full)
            last = rows[-1]["close"]
            if (raw and last and last > 0
                    and rows[-1]["date"] == time.strftime("%Y-%m-%d")):
                k = raw / last
        if k and k > 0:
            _set_adjust(full, k)
    except Exception:
        log.debug("sync_adjust 失败 %s", full, exc_info=True)


def _fetch_163(full, count=600, base=None):
    """网易163财经（免费，稳定性好，返回CSV）"""
    code163 = _code_to_163(full)
    if not code163:
        return []
    import datetime
    base = base or "http://quotes.money.163.com/service/chddata.html"
    end = datetime.date.today().strftime("%Y%m%d")
    start = (datetime.date.today() - datetime.timedelta(days=count * 2)
             ).strftime("%Y%m%d")
    url = (f"{base}"
           f"?code={code163}&start={start}&end={end}"
           f"&fields=TCLOSE;HIGH;LOW;TOPEN;VOTURNOVER")
    txt = _http_get(url, retries=2, timeout=15, decode="gbk")
    out = []
    for line in txt.strip().split("\n"):
        if not line.strip() or line.startswith("日期"):
            continue
        parts = line.strip().split(",")
        if len(parts) < 7:
            continue
        try:
            date = parts[0].strip().strip("'")
            close = float(parts[3]) if parts[3].strip() else 0
            high = float(parts[4]) if parts[4].strip() else 0
            low = float(parts[5]) if parts[5].strip() else 0
            opn = float(parts[6]) if parts[6].strip() else 0
            vol = float(parts[11]) if len(parts) > 11 and parts[11].strip() else 0
            if close <= 0:
                continue
            out.append({"date": date, "open": opn, "close": close,
                        "high": high, "low": low, "vol": vol})
        except (ValueError, IndexError):
            continue
    out.reverse()  # 网易返回倒序，翻转
    return out[-count:]


def _fetch_eastmoney(full, count=600, fqt=2):
    """东方财富K线（免费，JSON格式）。多 host 轮询防限流。

    fqt: 0=不复权, 1=东财前复权(除权公式/减法，高分红股会为负，勿入库),
    2=后复权(默认)。"""
    secid = _code_to_em(full)
    if not secid:
        return []
    hosts = ("push2his.eastmoney.com",
             "92.push2his.eastmoney.com",
             "93.push2his.eastmoney.com",
             "97.push2his.eastmoney.com")
    last_err = None
    for host in hosts:
        url = (f"https://{host}/api/qt/stock/kline/get"
               f"?secid={secid}&fields1=f1,f2,f3"
               f"&fields2=f51,f52,f53,f54,f55,f56"
               f"&klt=101&fqt={fqt}&beg=0&end=20500101&lmt={count}")
        try:
            txt = _http_get(url, retries=2, timeout=20,
                            headers={"Referer": "https://quote.eastmoney.com/"})
            kd = json.loads(txt)
            klines = (kd.get("data") or {}).get("klines") or []
            out = []
            for line in klines:
                parts = line.split(",")
                if len(parts) < 6:
                    continue
                try:
                    close = float(parts[2])
                    if close <= 0:
                        continue
                    out.append({"date": parts[0], "open": float(parts[1]),
                                "close": close, "high": float(parts[3]),
                                "low": float(parts[4]), "vol": float(parts[5])})
                except (ValueError, IndexError):
                    continue
            if out:
                # 东财 lmt 实际返回全量，取最近 count 根
                return out[-count:]
            last_err = RuntimeError("东财返回空K线")
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"东财所有host均失败: {last_err}")


def _fetch_sina(full, count=600):
    """新浪财经K线（免费，稳定，返回JSON）"""
    url = (f"https://money.finance.sina.com.cn/quotes_service/api/"
           f"json_v2.php/CN_MarketData.getKLineData"
           f"?symbol={full}&scale=240&ma=no&datalen={count}")
    txt = _http_get(url, retries=2, timeout=15, decode="utf-8",
                   headers={"Referer": "https://finance.sina.com.cn/"})
    # 新浪返回的不是标准JSON（key没引号），做简单修复
    import re
    txt = re.sub(r'(?<=[{,])(\w+):', r'"\1":', txt)
    bars = json.loads(txt)
    out = []
    for b in bars:
        try:
            close = float(b.get("close", 0))
            if close <= 0:
                continue
            out.append({"date": b["day"], "open": float(b["open"]),
                        "close": close, "high": float(b["high"]),
                        "low": float(b["low"]),
                        "vol": float(b.get("volume", 0))})
        except (ValueError, KeyError):
            continue
    return out


def _fetch_sina_kline(full, count=600, base=None):
    """新浪日K（不复权）× 新浪因子 = 真乘法后复权（v6.5.9 多源兜底）。

    接口：`CN_MarketData.getKLineData`（免费、无需 key，实测单次可取 3000 根）。
    返回 volume 单位为股，/100 对齐腾讯「手」口径；ETF/指数无因子时原样返回。
    与腾讯链路共用 `_sina_hfq_factors`，绝不回写仿射 hfq。
    base：自定义源可换镜像基址（v6.6.5）。"""
    n = max(5, min(3000, int(count or 600)))
    base = (base or "https://money.finance.sina.com.cn/quotes_service/api/"
            "json_v2.php/CN_MarketData.getKLineData").rstrip("/")
    url = f"{base}?symbol={full}&scale=240&ma=no&datalen={n}"
    txt = _http_get(url, retries=1, timeout=10, decode="utf-8",
                    headers={"Referer": "https://finance.sina.com.cn/"})
    data = json.loads(txt)
    rows = []
    for it in data or []:
        try:
            if float(it["close"]) <= 0:
                continue
            rows.append({"date": it["day"],
                         "open": float(it["open"]),
                         "close": float(it["close"]),
                         "high": float(it["high"]),
                         "low": float(it["low"]),
                         "vol": float(it["volume"]) / 100.0})
        except (KeyError, TypeError, ValueError):
            continue
    if not rows:
        return []
    try:
        factors = _sina_hfq_factors(full)
    except Exception:
        factors = []
    if any(abs(f - 1.0) > 1e-9 for _, f in factors):
        return _apply_hfq_factors(rows, factors)
    return rows


# ---- 同花顺 v6 line（v6.6.5 新源：免费、无需 cookie，全历史单请求）----

_THS_LINE_BASE = "https://d.10jqka.com.cn/v6/line"


def _ths_symbol(full):
    """腾讯代码 → 同花顺 v6 line 的 `市场_代码`；无映射返回 None。

    实测（2026-10）：hs_600000 / hs_688001 / hs_510300 / hs_399001 /
    hs_399006 均可用；上证指数（sh000*）无 v6 line 映射——hs_000001 是
    平安银行，绝不能当成上证指数用，一律交回其他源。北交所同无映射。"""
    num = full[2:]
    if full.startswith("sh") and num.startswith(("60", "68")):
        return "hs_" + num
    if full.startswith("sz") and num.startswith(("00", "30", "39")):
        return "hs_" + num
    if num[:2] in ("51", "56", "58", "15", "16", "18"):   # ETF/LOF
        return "hs_" + num
    return None


def _fetch_ths_raw(full, count=600, base=None):
    """同花顺不复权日K。接口 `{base}/{市场}_{代码}/01/{last,YYYY}.js`（JSONP）：

    last=近 140 根（保证覆盖最新交易日）；更早历史按年文件 `YYYY.js`
    逐年回拼（明文 `date,open,high,low,close,volume(股),…`，与 last 同格式）。
    注意 `all.js` 虽为全历史但是同花顺私有压缩格式（price/volumn/dates
    差分编码 + priceFactor），不可直接解析，故不使用。
    量/100 对齐腾讯「手」；与新浪逐值对拍一致（2026-10 实测）。"""
    sym = _ths_symbol(full)
    if not sym:
        return []
    base = (base or _THS_LINE_BASE).rstrip("/")
    n = max(5, int(count or 600))
    rows = _ths_parse(_ths_get(f"{base}/{sym}/01/last.js"))
    if n <= 140 or not rows:
        return rows[-n:] if n < len(rows) else rows
    have = {r["date"] for r in rows}
    year = datetime.date.today().year
    empty_streak = 0
    while len(rows) < n and year >= 1990:
        try:
            seg = _ths_parse(_ths_get(f"{base}/{sym}/01/{year}.js"))
        except Exception:
            break                 # 年份文件缺失/失败：更早更不会有，保守停止
        new = [r for r in seg if r["date"] not in have]
        if not new:
            # 同花顺年文件只保留最近约20年（更早文件存在但 data 为空）；
            # 连续3个空年即认为到头（容忍个别整年停牌），不再空拉到1990。
            empty_streak += 1
            if empty_streak >= 3:
                break
            year -= 1
            continue
        empty_streak = 0
        have.update(r["date"] for r in new)
        rows = sorted(rows + new, key=lambda r: r["date"])
        year -= 1
    return rows[-n:] if n < len(rows) else rows


def _ths_get(url):
    return _http_get(url, retries=1, timeout=10,
                     headers={"Referer": "https://quote.10jqka.com.cn/"})


def _ths_parse(txt):
    """同花顺 JSONP 行数据解析 → [{date,open,high,low,close,vol(手)}]。"""
    m = re.search(r"\((\{.*\})\)", txt or "", re.S)
    if not m:
        raise RuntimeError("同花顺响应解析失败")
    d = json.loads(m.group(1))
    out = []
    for seg in (d.get("data") or "").split(";"):
        p = seg.split(",")
        if len(p) < 6:
            continue
        try:
            ds = p[0].strip()
            if len(ds) != 8 or not ds.isdigit():
                continue
            close = float(p[4])
            if close <= 0:
                continue
            out.append({"date": f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}",
                        "open": float(p[1]), "high": float(p[2]),
                        "low": float(p[3]), "close": close,
                        "vol": float(p[5]) / 100.0})
        except (ValueError, IndexError):
            continue
    return out


def _fetch_ths(full, count=600, base=None):
    """同花顺日K：**完整前复权**口径，原样返回（不乘新浪因子）。

    实测（2026-10，002241 多除权日对拍）：同花顺 v6 line 历史段已按送转
    +分红折减（前复权），除权日收益≈复权真实收益（与库内差 0.03% 内），
    但绝对水平与库内「真乘法后复权」差一个时变因子（复权表黑盒，无法
    用新浪因子重构，2016→2026 累计约 10%）。故：
    - 绝不乘新浪分红因子（会双重补偿分红，除权日收益错）；
    - 与库内重叠偏差 >0.5% 时由 get_daily 的 rebase/cover 机制**整段**
      自洽替换（v6.6.5 起小窗检出漂移会自动升级全量重拉，绝不混写接缝）；
    - 因此排在新浪之后：仅当腾讯+新浪都不可用时才接管，避免常见故障
      触发不必要的全库重定基。首拉（无库内历史）则天然自洽。"""
    return _fetch_ths_raw(full, count=count, base=base)


# ================= 通达信（TDX）7709 直连源（v7.2.0） =================
# 2026-07 起通达信服务端对 pytdx 系旧帧（0c 02 系）停供行情：TCP 可连、
# 目录/财务照常应答，但 K线/快照/分时静默返回空 2 字节载荷。官方终端改用
# 新帧，本段内联实现（纯标准库、无第三方依赖、无需安装 pytdx/mootdx）：
#   - 登录帧 80B 静态字节串，可跨连接重放；响应帧 16B 头（zlib 标志）
#     `<IIIHH` = 魔数/方法/保留/压缩长/原始长；
#   - 日K记录 36B：[u32 日期][u32 时间][f32 开][f32 高][f32 低][f32 收]
#     [f32 成交额][f32 成交量(股)][f32 流通股本]，载荷尾部 120B 为 GBK 名称；
#     单次上限 700 根，start 偏移向前翻页 → 2003 年起全历史（600000 实测
#     5600 根、首根 2003-05-19）；日K为**不复权**原始价，成交量需 /100 对齐
#     库内「手」口径；
#   - 除权除息：旧帧 0x0f 在各主站仍可用（category 1 分红送配 / 11 扩缩股），
#     据此自算乘法后复权因子。实测与新浪 hfq.js 的 f 逐值互逆等价
#     （600000/000001/600519/300750 四点全吻合），且能还原 ETF 的份额折算
#     （suogu）——新浪对 ETF 只给 f=1，这正是此前 ETF 只能退回「腾讯前复权」
#     并随新分红整体漂移、进而在回填里撞「口径冲突」的根因。
# 源名「通达信」同时是熔断器键。

_TDX_HOSTS = [
    "121.36.248.138",     # 主站（实测 2026-11 可用）
    "180.153.18.170",
    "115.238.56.198",
    "115.238.90.165",
    "218.75.126.9",
    "60.191.117.167",
    "60.12.136.250",
    "59.36.5.11",
    "117.34.114.13",
]                         # 2026-11 实测能答新帧的 9 台；轮换用
_TDX_MAX_PAGE = 700       # 服务端单次上限（载荷 u16 长度字段约束）

# 登录帧（80B，官方客户端建连后原样重放即可）
_TDX_LOGIN = bytes.fromhex(
    "000300010001460046000f1204002d3100000000000000000027100e00000000"
    "0000000000000000000000000000000000000000000000000000000000000000"
    "00000000000000000000000000000000")
# 日K请求帧（58B）：市场@12 代码@14（哨兵 C0DE00）周期u16@36（4=日线）
# 起始偏移u32@40 条数u16@44
_TDX_BARS = bytes.fromhex(
    "000a00681301300030002e120000433044453030000000000000000000000000"
    "000000000400010000000000bc02000001010001000000000000")
# 除权除息请求帧（旧协议 0x0f，尾部追加 <B6s 市场+6位代码>）
_TDX_XDXR = bytes.fromhex("0c1f187600010b000b000f000100")

_TDX_ROT = [0]                 # 主站轮换下标
_TDX_TLS = threading.local()   # 每线程一条长连接（翻页复用）
_TDX_DOWN_UNTIL = [0.0]        # 全主站失败后的冷却截止（避免逐股空烧）
_TDX_XDXR_CACHE = {}           # {code: [事件]}，进程内缓存


def _tdx_market(full):
    """腾讯代码 → 通达信市场字节（1=沪 0=深）；其它市场返回 None。"""
    if full.startswith("sh"):
        return 1
    if full.startswith("sz"):
        return 0
    return None


class _TdxSock:
    """通达信 7709 裸 TCP 客户端（一连接一用，非线程安全）。"""

    def __init__(self, host, timeout=6.0):
        self.host = host
        self.timeout = timeout
        self.sock = None

    def connect(self):
        import socket
        self.sock = socket.create_connection((self.host, 7709),
                                            timeout=self.timeout)
        self.sock.settimeout(self.timeout)
        self._send(_TDX_LOGIN)
        self._recv()                       # 登录应答（约 203B 载荷）

    def close(self):
        s, self.sock = self.sock, None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    def _send(self, data):
        if self.sock is None:
            raise RuntimeError("通达信连接未建立")
        self.sock.sendall(data)

    def _recv(self):
        import struct
        import zlib
        head = b""
        while len(head) < 16:
            chunk = self.sock.recv(16 - len(head))
            if not chunk:
                raise RuntimeError("通达信连接被服务端关闭")
            head += chunk
        _, _, _, zsize, usize = struct.unpack("<IIIHH", head)
        body = b""
        while len(body) < zsize:
            chunk = self.sock.recv(zsize - len(body))
            if not chunk:
                raise RuntimeError("通达信载荷不完整")
            body += chunk
        if body and zsize != usize:
            body = zlib.decompress(body)
        return body

    def bars(self, market, code, start, count):
        import struct
        f = bytearray(_TDX_BARS)
        f[12] = market
        f[14:20] = code.encode()
        f[36:38] = struct.pack("<H", 4)               # 4=日线
        f[40:44] = struct.pack("<I", int(start))
        f[44:46] = struct.pack("<H", int(count))
        self._send(bytes(f))
        return _tdx_parse_bars(self._recv(), code)

    def xdxr(self, market, code):
        import struct
        f = bytearray(_TDX_XDXR)
        f.extend(struct.pack("<B6s", market, code.encode()))
        self._send(bytes(f))
        return _tdx_parse_xdxr(self._recv())


def _tdx_parse_bars(payload, code):
    """日K载荷 → [{date,open,high,low,close,vol(手)}]（升序）。"""
    import struct
    if not payload or len(payload) < 40:
        return []
    if payload[2:8] != code.encode():
        raise RuntimeError("通达信日K代码回显不匹配")
    end = len(payload) - 120          # 载荷尾部 120B 为 GBK 名称区
    if end < 33:
        end = len(payload)
    out = []
    pos = 33
    while pos + 36 <= end:
        rec = payload[pos:pos + 36]
        pos += 36
        (zipday,) = struct.unpack("<I", rec[:4])
        o, h, l, c, _amount, vol = struct.unpack("<6f", rec[8:32])
        if zipday < 19900101 or c <= 0 or l <= 0:
            continue
        out.append({"date": "%04d-%02d-%02d" % (zipday // 10000,
                                                zipday // 100 % 100,
                                                zipday % 100),
                    "open": o, "close": c, "high": h, "low": l,
                    "vol": vol / 100.0})
    return out


def _tdx_parse_xdxr(payload):
    """除权除息载荷 → [{date,cat,fenhong,songzhuangu,peigu,peigujia,suogu}]。

    帧体：9B 头 + u16 条数 + 每条[7B 市场代码回显][1B 保留][u32 日期]
    [u8 类别][16B 类别载荷]。只保留 1（除权除息）与 11/12（扩缩股）。"""
    import struct
    if not payload or len(payload) < 11:
        return []
    pos = 9
    (num,) = struct.unpack("<H", payload[pos:pos + 2])
    pos += 2
    out = []
    for _ in range(num):
        pos += 8
        if pos + 21 > len(payload):
            break
        (zipday,) = struct.unpack("<I", payload[pos:pos + 4])
        pos += 4
        cat = payload[pos]
        pos += 1
        raw = payload[pos:pos + 16]
        pos += 16
        if zipday < 19900101:
            continue
        ev = {"date": "%04d-%02d-%02d" % (zipday // 10000,
                                         zipday // 100 % 100, zipday % 100),
              "cat": cat}
        if cat == 1:
            fh, pgp, szg, pg = struct.unpack("<ffff", raw)
            ev.update(fenhong=fh, peigujia=pgp, songzhuangu=szg, peigu=pg)
        elif cat in (11, 12):
            (_a, _b, suogu, _c) = struct.unpack("<IIfI", raw)
            ev["suogu"] = suogu
        else:
            continue
        out.append(ev)
    return out


def _tdx_reset(rotate=True):
    """丢弃本线程连接；rotate=True 时换下一台主站。"""
    conn = getattr(_TDX_TLS, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
    _TDX_TLS.conn = None
    if rotate:
        _TDX_ROT[0] = (_TDX_ROT[0] + 1) % len(_TDX_HOSTS)


def _tdx_conn():
    """本线程的连接（不存在则按轮换序建连）。"""
    conn = getattr(_TDX_TLS, "conn", None)
    if conn is not None:
        return conn
    conn = _TdxSock(_TDX_HOSTS[_TDX_ROT[0] % len(_TDX_HOSTS)])
    conn.connect()
    _TDX_TLS.conn = conn
    return conn


def _tdx_call(fn, tries=None):
    """在当前线程连接上执行 fn(conn)；失败换主站，全灭进入 120s 冷却。"""
    if time.time() < _TDX_DOWN_UNTIL[0]:
        raise RuntimeError("通达信源冷却中")
    tries = tries or min(len(_TDX_HOSTS), 4)
    last = None
    for _ in range(tries):
        try:
            return fn(_tdx_conn())
        except Exception as e:
            last = e
            _tdx_reset()
    _TDX_DOWN_UNTIL[0] = time.time() + 120
    raise RuntimeError(f"通达信主站全部失败: {str(last)[:60]}")


def _tdx_bars_raw(full, count=600, max_pages=10):
    """通达信**不复权**日K（升序）。返回 (rows, exhausted)。

    exhausted=True 表示已取到该标的上市首根（末页不足 700 根）——回填据此
    判断「短历史是天生短，不是拉取失败」，新 ETF/次新股不再每次重拉。"""
    m = _tdx_market(full)
    if m is None:
        return [], True
    need = max(1, int(count or 600))
    code = full[2:]
    rows, start, exhausted = [], 0, False
    for _ in range(max_pages):
        seg = _tdx_call(lambda c: c.bars(m, code, start, _TDX_MAX_PAGE))
        if not seg:
            exhausted = True
            break
        rows = seg + rows
        if len(seg) < _TDX_MAX_PAGE:
            exhausted = True
            break
        if len(rows) >= need:
            break
        start += _TDX_MAX_PAGE
    seen, uniq = set(), []
    for r in rows:                    # 翻页重叠/服务端补记去重
        if r["date"] in seen:
            continue
        seen.add(r["date"])
        uniq.append(r)
    uniq.sort(key=lambda r: r["date"])
    if _is_index_code(full):
        # v7.5.63：通达信指数成交量以「手」上报，而通用解析按个股「股」/100；
        # 这里补回 ×100，与腾讯/新浪指数口径一致（此前上证成交量被缩小 100 倍）
        for r in uniq:
            r["vol"] = float(r.get("vol") or 0.0) * 100.0
    return (uniq[-need:] if need < len(uniq) else uniq), exhausted


def _tdx_xdxr_events(full):
    """该标的除权除息事件（进程内缓存；取不到返回 []）。"""
    if full in _TDX_XDXR_CACHE:
        return _TDX_XDXR_CACHE[full]
    m = _tdx_market(full)
    if m is None:
        return []
    try:
        ev = _tdx_call(lambda c: c.xdxr(m, full[2:]))
    except Exception:
        ev = []
    if len(_TDX_XDXR_CACHE) > 4000:       # 防无限增长（全市场约 7400 只）
        for k in list(_TDX_XDXR_CACHE)[:800]:
            _TDX_XDXR_CACHE.pop(k, None)
    _TDX_XDXR_CACHE[full] = ev
    return ev


def _tdx_event_factor(ev, prev_close):
    """单个除权事件的乘法因子 f：事件前价格 × f = 后复权价。

    - 除权除息：f = P×(1+送转+配股) / (P - 现金分红 + 配股×配股价)（每10股口径）；
    - 扩缩股：f = suogu（512220 实测 suogu=3 → 折算日价格 /3，前段 ×3 后才连续）。
    因子越界（<=0.2 或 >=50）判为脏事件丢弃，交由调用方保留原值。"""
    if ev["cat"] in (11, 12):
        s = float(ev.get("suogu") or 0)
        return s if 0.01 < s < 100 else None
    p = prev_close
    if not p or p <= 0:
        return None
    fh = float(ev.get("fenhong") or 0) / 10.0
    szg = float(ev.get("songzhuangu") or 0) / 10.0
    pg = float(ev.get("peigu") or 0) / 10.0
    pgp = float(ev.get("peigujia") or 0)
    den = p - fh + pg * pgp
    if den <= 0 or (1 + szg + pg) <= 0:
        return None
    f = p * (1 + szg + pg) / den
    return f if 0.2 < f < 50 else None


def _tdx_factor_series(full, rows):
    """[(事件日, 归一化累计因子)]：自算乘法复权因子（升序）。

    事件日 <= K线日 即计入（除权日当天开盘已是除权价，故当天起乘因子）。
    早于本地首根的事件没有昨收、无法定因子 —— 直接跳过：这类事件对段内
    收益无影响，只差一个常数因子。

    归一口径：全部因子除以**最后一根K线当天**的累计值，即前复权式定基
    （末根 = 真实价、k≈1）。这样得到的因子与取多深的历史无关（早于窗口
    的事件在分子分母里同时消失），不会因子窗口长度不同而把序列按不同
    基期写入；新分红引起的基期漂移由回填/读库的重叠比对与整只重定基吃掉。
    返回首项为哨兵 ("0000-00-00", 1/norm)，供早于首个事件的日子取值。"""
    import bisect
    ev = _tdx_xdxr_events(full)
    if not ev or not rows:
        return []
    ds = [r["date"] for r in rows]
    out, cum = [], 1.0
    for e in sorted(ev, key=lambda x: x["date"]):
        i = bisect.bisect_left(ds, e["date"]) - 1
        if i < 0:
            continue
        f = _tdx_event_factor(e, rows[i]["close"])
        if not f:
            continue
        cum *= f
        out.append((e["date"], cum))
    if not out:
        return []
    norm = 1.0
    for d, c in out:                 # 末根当天已生效的累计值
        if d <= ds[-1]:
            norm = c
    if norm <= 0:
        return []
    return [("0000-00-00", 1.0 / norm)] + [(d, c / norm) for d, c in out]


def _apply_factor_series(rows, series):
    """按 [(日期, 累计因子)] 缩放 rows（价×f，量不变）。"""
    if not series:
        return rows
    import bisect
    ds = [d for d, _ in series]
    fs = [f for _, f in series]
    out = []
    for r in rows:
        i = bisect.bisect_right(ds, r["date"]) - 1
        f = fs[i] if i >= 0 else 1.0
        if abs(f - 1.0) < 1e-12:
            out.append(r)
        else:
            out.append({"date": r["date"], "open": r["open"] * f,
                        "close": r["close"] * f, "high": r["high"] * f,
                        "low": r["low"] * f, "vol": r["vol"]})
    return out


def _tdx_adjust(full, raw):
    """通达信不复权 rows → 库内口径（真乘法后复权）。

    个股优先新浪 hfq 因子（与既有全库同口径、绝对基期一致）；ETF/指数/无
    分红个股的新浪因子恒等，改用通达信除权事件自算（含份额折算）——
    这是修掉「ETF 只能退回腾讯前复权、新分红后整段漂移」的关键：折算与
    分红都按乘法因子还原，日收益不失真，且因子不随取数深度变化。"""
    if not raw:
        return []
    try:
        factors = _sina_hfq_factors(full)
    except Exception:
        factors = []
    if any(abs(f - 1.0) > 1e-9 for _, f in factors):
        return _apply_hfq_factors(raw, factors)
    return _apply_factor_series(raw, _tdx_factor_series(full, raw))


def _fetch_tdx(full, count=600):
    """通达信日K（后复权口径，与库内一致）。单次最多 max_pages×700 根。"""
    raw, _ = _tdx_bars_raw(full, count=count)
    return _tdx_adjust(full, raw)


# ================= K线源链配置（v6.6.5：设置→数据源，ini [data]） =================
# 内置源顺序/启用 + 自定义源（腾讯/同花顺/东财/新浪/网易格式），运行时
# 组装为 [(源名, fetcher工厂)] 供 _fetch_remote_rows 遍历；源名同时是
# 熔断器键。自定义源一律追加在内置源之后，源名记作「自定义:名称」。

# 自定义源类型：kind -> 设置页显示名
_KLINE_KIND_LABELS = {"tx": "腾讯格式", "ths": "同花顺", "em": "东财",
                      "sina": "新浪", "163": "网易", "fuyao": "Fuyao API"}
_KLINE_ORDER = []        # 启用的内置源名（顺序=优先级）；空=全部默认
_KLINE_MIGRATE_TS = "2026-12-19.1"  # 新增/调整内置源时递增（v7.5.84 Fuyao提链首）
_KLINE_CUSTOM = []       # [{"name","kind","url"}]，最多 10 个
_KLINE_SRC_RUNTIME = []  # 运行时源链，配置变更时整体原子重建


def _binance_symbol(full):
    """cryptobtcusdt → 'BTCUSDT'；裸基础币 cryptobtc → 'BTCUSDT'；
    成对代码 cryptoethbtc → 'ETHBTC' 保留。"""
    body = full[6:].upper()
    for q in ("USDT", "USD", "BTC", "ETH"):
        if body.endswith(q) and len(body) > len(q):
            return body             # 已含报价币：BTCUSDT / ETHBTC
    return body + "USDT"            # 裸基础币：BTC → BTCUSDT


_BINANCE_HOSTS = ("https://api.binance.com",
                  "https://data-api.binance.vision")


def _fetch_binance_daily(full, count=600):
    """币安公共日K源（v7.5.18 加密默认）。

    GET /api/v3/klines（免 key）：1d 线 UTC 自然日切（openTime=当日
    00:00 UTC，与工程「已完成 UTC 日」口径一致；末根为未完成 bar，由
    _get_daily_market 的 _keep 过滤），volume=base 币量。api.binance.com
    国内直连常被墙——走 _http_get（非国内域名代理优先），备
    data-api.binance.vision 公共数据域；全挂抛最后异常交回上层链。"""
    sym = _binance_symbol(full)
    n = max(30, min(1000, int(count or 600)))
    last = None
    for host in _BINANCE_HOSTS:
        url = (host + "/api/v3/klines?symbol=" + urllib.parse.quote(sym)
               + "&interval=1d&limit=" + str(n))
        try:
            arr = json.loads(_http_get(url, retries=2, timeout=15))
        except Exception as e:      # noqa: BLE001 - 换下一个域名重试
            last = e
            continue
        out = []
        for k in arr:
            try:
                close = float(k[4])
                if close <= 0:
                    continue
                out.append({"date": time.strftime(
                                "%Y-%m-%d", time.gmtime(int(k[0]) / 1000)),
                            "open": float(k[1]), "close": close,
                            "high": float(k[2]), "low": float(k[3]),
                            "vol": float(k[5])})
            except (IndexError, TypeError, ValueError):
                continue
        if len(out) >= 5:
            return out[-n:]
        last = RuntimeError(f"币安返回K线不足 {sym}: {len(out)}")
    raise last or RuntimeError(f"币安无数据 {sym}")


def _quant_code(full):
    """本项目代码 → quant REST code（同构映射，quant docs/API.md §4）：
    sh600519 原样；hk00700→'hk:00700'、usaapl→'us:AAPL'、
    cryptobtcusdt→'crypto:BTC/USDT'、fua0→'fut:A0'。
    北交所（bj）quant 不覆盖返回 None。"""
    mk = _market_of(full)
    if mk == "cn":
        return None if full.startswith("bj") else full
    if mk == "hk":
        return "hk:" + full[2:].zfill(5)
    if mk == "us":
        return "us:" + full[2:].upper()
    if mk == "futures":
        return "fut:" + full[2:].upper()
    if mk == "crypto":
        body = full[6:].upper()
        for q in ("USDT", "USD", "BTC", "ETH"):
            if body.endswith(q) and len(body) > len(q):
                return "crypto:" + body[:-len(q)] + "/" + q
        return "crypto:" + body + "/USDT"       # 裸基础币：BTC → BTC/USDT
    return None


def _fetch_quant(full, count=600, base=""):
    """quant 机 REST 日K源（v7.5.17 统一接入）。

    GET /api/kline?code=<code>&period=day&tail=N → bars[{date,open,high,
    low,close,vol}]，读 sm70x/global_daily 同一实时库（收盘后 cron 更新，
    加密按 UTC 日），与副本库/主库口径一致、无强制限频；tail 上限 800。
    无该标的返回 {"error":"no data"} —— 按「空数据」软失败处理（不触发
    自愈/AI 找源），北交所等不覆盖市场同理。"""
    base = (base or QUANT_URL).rstrip("/")
    if not base:
        raise RuntimeError("quant 源未配置(空数据)")
    qc = _quant_code(full)
    if not qc:
        raise RuntimeError(f"quant 源不覆盖 {full}（空数据）")
    n = max(30, min(800, int(count or 600)))
    url = (base + "/api/kline?code=" + urllib.parse.quote(qc, safe=":")
           + "&period=day&tail=" + str(n))
    txt = _http_get(url, retries=2, timeout=15)
    d = json.loads(txt)
    if d.get("error"):
        raise RuntimeError(f"quant 空数据 {qc}: {d.get('error')}")
    out = []
    for b in (d.get("bars") or []):
        try:
            close = float(b["close"])
            if close <= 0:
                continue
            out.append({"date": str(b["date"]), "open": float(b["open"]),
                        "close": close, "high": float(b["high"]),
                        "low": float(b["low"]),
                        "vol": float(b.get("vol") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    if len(out) < 5:
        raise RuntimeError(f"quant 返回K线不足 {qc}: {len(out)}")
    return out[-n:]


def _fetch_quant_live(full):
    """quant 机 /api/live 实时快照（v7.5.27 两机协同拉取）。

    tailnet 单标的按需补拉（DB 快照 8s 内直回，开市过期则现拉上游），
    返回本项目 quote 结构：crypto 的 time 用 **UTC**（与 _market_today/
    日K UTC 口径一致），其余市场用北京 ts。prev 缺失（币安 24h ticker
    无昨收）用本地日K库最近已完成收盘兜底。closed=闭市旧快照。"""
    base = QUANT_URL.rstrip("/")
    if not base:
        raise RuntimeError("quant 源未配置")
    qc = _quant_code(full)
    if not qc:
        raise RuntimeError(f"quant 不覆盖 {full}")
    url = base + "/api/live?code=" + urllib.parse.quote(qc, safe=":")
    d = json.loads(_http_get(url, retries=1, timeout=8))
    if d.get("error") or not d.get("last"):
        raise RuntimeError(f"quant live 空数据: {d.get('error') or 'no last'}")
    mk = _market_of(full)
    ts = d.get("ts_utc") if mk == "crypto" else d.get("ts")
    try:
        import datetime as _dt
        tstr = _dt.datetime.fromisoformat(ts).strftime("%Y%m%d%H%M%S")
    except (TypeError, ValueError):
        tstr = time.strftime("%Y%m%d%H%M%S",
                             time.gmtime() if mk == "crypto" else time.localtime())
    prev = float(d.get("prev") or 0)
    if prev <= 0:
        try:
            with db_conn() as conn:
                r = conn.execute(
                    "SELECT close FROM daily_bars WHERE code=? "
                    "ORDER BY date DESC LIMIT 1", (full,)).fetchone()
            prev = float(r[0]) if r else 0.0
            # v7.5.32：库内为后复权价，×adjust.k 还原展示价（与报价同量纲）
            _k = _get_adjust(full)
            if _k and _k > 0:
                prev *= _k
        except Exception:
            prev = 0.0
    return {"name": d.get("name") or "", "price": float(d["last"]),
            "prev_close": prev, "open": float(d.get("open") or 0),
            "high": float(d.get("high") or 0),
            "low": float(d.get("low") or 0),
            "vol": float(d.get("volume") or 0),
            "time": tstr, "market": mk,
            "closed": bool(d.get("closed")), "src": "quant-live"}


# ================= Fuyao（同花顺金融数据 API）可选源（v7.5.81/82） =================
# 兼容 REST 源但不内置 Key：有效 Key / 基址均运行时读取（设置页保存后
# 立即重建源链；未配置 Key 时内置源与行情兜底都不发起任何请求）。
# v7.5.85 起日K缓存默认走 DuckDB（`data/stock_cache.duckdb`）：
# `_cx()` 只负责 SQLite（stocks/adjust/failed/meta 等元数据），
# `db_conn` 返回 `stock_store.DBRouter`，按 SQL 语义自动路由——
# 涉及 `daily_bars` 且不与其他表 join 的语句走 DuckDB，其余仍走 SQLite。
# `stock_store.py` 缺失/未装 duckdb 时自动退回 SQLite，行为不变。
# 速度优化（v7.5.82）：快照按资产类型/大分片并行（最多 4 并发、A股/指数
# 单请求 400 代码、ETF 100 代码），A股历史与新浪因子并行拉取；Fuyao 专用
# 请求起始间隔 0.06s（原全局 0.16s），429/4001 仍由熔断与退避兜底。
_FUYAO_MIN_INTERVAL = 0.06
_FUYAO_MAX_WORKERS = 4
_FUYAO_SNAP_CHUNK_STOCK = 400
_FUYAO_SNAP_CHUNK_INDEX = 400
_FUYAO_SNAP_CHUNK_FUND = 100
# v7.8.1 修订：备选 Key 池——失败/限流自动换下一把，冷却随连败倍增，成功粘性
_FUYAO_KEY_COOLDOWN = 60.0
_FUYAO_KEY_STATE = {}             # {key: {"fail_until": float, "fails": int}}
_FUYAO_ACTIVE_KEY = ""            # 最近一次成功使用的 Key（粘性优先）


def _fuyao_keys():
    """有效 Key 池：env FUYAO_API_KEY(S) > ini fuyao_api_keys / fuyao_api_key。

    顺序：最近成功的 Key（粘性）最前，其余按配置顺序。"""
    seen, out = set(), []
    env_keys = _split_keys(os.environ.get("FUYAO_API_KEYS", ""))
    env_keys += _split_keys(os.environ.get("FUYAO_API_KEY", ""))
    cfg_keys = list(FUYAO_API_KEYS) + ([FUYAO_API_KEY] if FUYAO_API_KEY else [])
    for k in env_keys + cfg_keys:
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    if _FUYAO_ACTIVE_KEY in seen:
        out.remove(_FUYAO_ACTIVE_KEY)
        out.insert(0, _FUYAO_ACTIVE_KEY)
    return out


def _fuyao_key():
    """兼容旧调用：返回优先 Key（冷却中的排后；全冷却时仍返回首把）。"""
    ks = _fuyao_keys()
    now = time.time()
    for k in ks:
        if (_FUYAO_KEY_STATE.get(k) or {}).get("fail_until", 0) <= now:
            return k
    return ks[0] if ks else ""


def _fuyao_key_fail(key, err=None):
    st = _FUYAO_KEY_STATE.setdefault(key, {"fail_until": 0.0, "fails": 0})
    st["fails"] = int(st.get("fails", 0)) + 1
    st["fail_until"] = time.time() + _FUYAO_KEY_COOLDOWN * min(st["fails"], 6)
    try:
        log.info("Fuyao Key …%s 失败(%s)，冷却 %.0fs 后可复用",
                 str(key)[-8:], err, _FUYAO_KEY_COOLDOWN * min(st["fails"], 6))
    except Exception:
        pass


def _fuyao_key_ok(key):
    global _FUYAO_ACTIVE_KEY
    prev = _FUYAO_ACTIVE_KEY
    _FUYAO_KEY_STATE[key] = {"fail_until": 0.0, "fails": 0}
    _FUYAO_ACTIVE_KEY = key
    if prev and prev != key:
        try:
            log.info("Fuyao 切换备选 Key …%s 成功", str(key)[-8:])
        except Exception:
            pass


def _fuyao_base():
    return (FUYAO_BASE_URL or "").strip().rstrip("/")


def _fuyao_ready():
    return bool(_fuyao_key() and _fuyao_base())


def _fuyao_set_cfg(key, base):
    """设置页保存：更新内存配置并重建源链（ini 由调用方统一落盘）。

    key 支持逗号/空格分隔的多把 Key：第一把为主 Key，其余进备选池。"""
    global FUYAO_API_KEY, FUYAO_API_KEYS, _FUYAO_KEY_STATE, _FUYAO_ACTIVE_KEY
    ks = _split_keys(key)
    FUYAO_API_KEY = ks[0] if ks else ""
    FUYAO_API_KEYS = ks[1:]
    _FUYAO_KEY_STATE = {}
    _FUYAO_ACTIVE_KEY = ""
    b = (base or "").strip().rstrip("/")
    if b.lower() in ("none", "off", "0"):
        b = ""
    elif not b:
        b = FUYAO_DEFAULT_BASE
    FUYAO_BASE_URL = b
    _reload_kline_srcs()


def _fuyao_get(path, params=None, base=None, timeout=15, retries=2):
    """调用 Fuyao REST（统一 ApiResponse 信封 + X-api-key）。

    返回 data 容器；业务错误按码转异常（3001/3002/3004 视为空数据软失败，
    4001 视为限流）。网络/限流错误自动切换备选 Key 重试（v7.8.1 修订），
    失败方进入短冷却；不向熔断器上报（调用方统一记录源级成败，避免一次
    业务错误先重置成功计数）。"""
    b = (base or _fuyao_base() or "").rstrip("/")
    keys = _fuyao_keys()
    if not b:
        raise RuntimeError("Fuyao源已停用（空数据）")
    if not keys:
        raise RuntimeError("Fuyao未配置API Key（空数据）")
    url = b + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    now = time.time()
    ready = [k for k in keys
             if (_FUYAO_KEY_STATE.get(k) or {}).get("fail_until", 0) <= now]
    order = ready + [k for k in keys if k not in ready]
    last_err = None
    for i, key in enumerate(order):
        try:
            txt = _http_get(url, retries=(retries if i == 0 else 1),
                            timeout=timeout,
                            headers={"X-api-key": key,
                                     "Accept": "application/json"},
                            min_interval=_FUYAO_MIN_INTERVAL)
        except Exception as e:
            _fuyao_key_fail(key, e)
            last_err = e
            continue
        try:
            d = json.loads(txt)
        except Exception as e:
            raise RuntimeError(f"Fuyao响应解析失败: {e}") from e
        code = d.get("code")
        if code != 0:
            msg = str(d.get("message") or "")
            if code in (3001, 3002, 3004, 1002):
                raise RuntimeError(f"Fuyao空数据 code={code}: {msg}")
            if code == 4001:
                # 限流：该 Key 冷却并尝试下一把；全失败时抛最后一次限流错误
                _fuyao_key_fail(key, RuntimeError(f"限流 code=4001: {msg}"))
                last_err = RuntimeError(f"Fuyao限流 code=4001: {msg}")
                continue
            raise RuntimeError(f"Fuyao API错误 code={code}: {msg}")
        _fuyao_key_ok(key)
        return d.get("data") or {}
    if last_err is not None:
        raise last_err
    raise RuntimeError("Fuyao未配置API Key（空数据）")


def _fuyao_thscode(full):
    """项目代码 → 同花顺 thscode：sh600519→600519.SH / sz002241→002241.SZ。"""
    s = (full or "").strip().lower()
    if len(s) == 8 and s[:2] in ("sh", "sz", "bj") and s[2:].isdigit():
        return s[2:] + "." + s[:2].upper()
    return None


def _fuyao_code_from_thscode(thscode):
    t = str(thscode or "").strip().upper()
    if "." not in t:
        return None
    num, suf = t.rsplit(".", 1)
    if suf in ("SH", "SZ", "BJ") and len(num) == 6 and num.isdigit():
        return suf.lower() + num
    return None


def _fuyao_dt(ms):
    """毫秒 Unix 时间戳 → Asia/Shanghai 本地时间（不依赖本机时区/夏令时）。"""
    return (datetime.datetime(1970, 1, 1)
            + datetime.timedelta(milliseconds=int(ms), hours=8))


def _fuyao_hist_rows(items):
    """Fuyao 历史 K 线 item → 项目 rows（成交量股→手 /100，日期按沪时区）。"""
    out = []
    for it in (items or []):
        try:
            ms = it.get("date_ms")
            if ms is None:
                continue
            o = float(it.get("open_price"))
            h = float(it.get("high_price"))
            l = float(it.get("low_price"))
            c = float(it.get("close_price"))
            v = float(it.get("volume") or 0) / 100.0
            if c <= 0 or not all(math.isfinite(x) for x in (o, h, l, c, v)):
                continue
            out.append({"date": _fuyao_dt(ms).strftime("%Y-%m-%d"),
                        "open": o, "close": c, "high": h, "low": l,
                        "vol": v})
        except (TypeError, ValueError, OverflowError, KeyError):
            continue
    out.sort(key=lambda r: r["date"])
    dedup, seen = [], set()
    for r in reversed(out):
        if r["date"] not in seen:
            seen.add(r["date"])
            dedup.append(r)
    dedup.reverse()
    return dedup


def _fetch_fuyao(full, count=600, base=None):
    """Fuyao 日K源（v7.5.81，需配置 API Key；可选源，不内置 Key）。

    路由：A股 `/api/a-share/prices/historical`（不复权 × 新浪乘法后复权
    因子，与库内真后复权同口径，避免换源重定基）；ETF/LOF
    `/api/fund/market/historical`（前复权，5 年窗口）；指数
    `/api/a-share-index/prices/historical`（不复权，5 年窗口）。
    A股不复权因子不可得时软失败（绝不把前复权/不复权当后复权写库，
    v7.5.84）。
    成交量接口为股，入库统一 /100 为手。"""
    s = (full or "").strip().lower()
    thscode = _fuyao_thscode(s)
    if not thscode:
        raise RuntimeError(f"Fuyao源不覆盖 {full}（空数据）")
    n = max(5, min(3000, int(count or 600)))
    end_ms = int(time.time() * 1000)
    is_idx = _is_index_code(s)
    is_etf = (not is_idx) and _is_etf(s)
    max_days = (5 if (is_idx or is_etf) else 10) * 365 - 10
    span_days = min(max_days, max(30, int(n * 1.6) + 30))
    start_ms = end_ms - span_days * 86400000
    q = {"thscode": thscode, "interval": "1d",
         "start": str(start_ms), "end": str(end_ms)}
    if is_idx:
        data = _fuyao_get("/api/a-share-index/prices/historical",
                          q, base=base)
        rows = _fuyao_hist_rows(data.get("item"))
    elif is_etf:
        data = _fuyao_get("/api/fund/market/historical", q, base=base)
        rows = _fuyao_hist_rows(data.get("item"))
    else:
        if s.startswith("bj"):
            q["adjust"] = "forward"
            data = _fuyao_get("/api/a-share/prices/historical", q, base=base)
            rows = _fuyao_hist_rows(data.get("item"))
        else:
            q["adjust"] = "none"

            def _fac():
                try:
                    return _sina_hfq_factors(
                        s, min_interval=_FUYAO_MIN_INTERVAL)
                except Exception:
                    return None

            # 历史K线与新浪复权因子相互独立：并行发出，首拉延迟约减半
            with ThreadPoolExecutor(max_workers=2) as ex:
                f_hist = ex.submit(
                    _fuyao_get, "/api/a-share/prices/historical",
                    q, base=base)
                f_fac = ex.submit(_fac)
                data = f_hist.result()
                factors = f_fac.result()
            rows = _fuyao_hist_rows(data.get("item"))
            if rows:
                if factors:
                    if any(abs(f - 1.0) > 1e-9 for _, f in factors):
                        rows = _apply_hfq_factors(rows, factors)
                elif factors is None:
                    # v7.5.84：新浪因子不可得时不再退 Fuyao 前复权写库
                    #（会把前复权当后复权入库，复权因子错位）——直接软失败，
                    # 让源链落到腾讯/通达信/新浪等同样"不复权×新浪因子"的源。
                    raise RuntimeError("Fuyao A股日K缺新浪复权因子（空数据）")
    rows.sort(key=lambda r: r["date"])
    return rows[-n:] if rows else rows


def _fuyao_names(codes):
    """快照不返回中文名：取本地 stocks 表（缺失回落代码），不额外联网。"""
    out = {}
    if not codes:
        return out
    try:
        with db_conn() as conn:
            for i in range(0, len(codes), 80):
                chunk = codes[i:i + 80]
                ph = ",".join("?" for _ in chunk)
                for c, n in conn.execute(
                        f"SELECT code,name FROM stocks WHERE code IN ({ph})",
                        chunk):
                    if c and n:
                        out[c] = n
    except Exception:
        log.debug("Fuyao名称读取失败(忽略)", exc_info=True)
    return out


def _fuyao_quote_time():
    """合成 A 股快照时间（YYYYMMDDHHMMSS）。

    快照响应没有逐笔成交时间，data.timestamp 是数据就绪时间（服务器当前
    时刻），不能直接当 quote.time——否则休市/周末会把日期标成当前日，误导
    _note_index_snap 交易日锚与休市判定。盘中用当前北京时间；收盘后/休市
    回落到最近已完成交易日 15:00。"""
    now = datetime.datetime.now()
    today = now.strftime("%Y-%m-%d")
    hm = now.strftime("%H%M")
    try:
        sess = _today_is_session()
    except Exception:
        sess = None
    if now.weekday() < 5 and "0915" <= hm <= "1500" and sess is not False:
        return now.strftime("%Y%m%d%H%M%S")
    if now.weekday() < 5 and hm > "1500" and sess is not False:
        return today.replace("-", "") + "150000"
    try:
        last = last_completed_td()
        return last.replace("-", "") + "150000"
    except Exception:
        return today.replace("-", "") + "150000"


def _fuyao_quote_from_item(item, code, name):
    try:
        price = float(item.get("last_price") or 0)
    except (TypeError, ValueError):
        price = 0.0
    if price <= 0:
        return None

    def fv(k):
        try:
            return float(item.get(k) or 0)
        except (TypeError, ValueError):
            return 0.0

    prev = fv("prev_price")
    tstr = _fuyao_quote_time()
    q = {"name": name or code, "price": price, "prev_close": prev,
         "open": fv("open_price"), "high": fv("high_price"),
         "low": fv("low_price"), "time": tstr,
         "chg": (price / prev * 100 - 100) if prev else 0.0}
    try:
        if item.get("turnover_ratio_pct") is not None:
            q["turnover"] = float(item.get("turnover_ratio_pct"))
    except (TypeError, ValueError):
        pass
    return q


def _fuyao_snapshot_map(codes, base=None):
    """按股票/ETF/指数分别调用 Fuyao 快照接口并映射为 quote dict。"""
    codes = list(dict.fromkeys(c for c in (codes or []) if c))
    groups = {"stock": [], "fund": [], "index": []}
    for c in codes:
        s = (c or "").strip().lower()
        th = _fuyao_thscode(s)
        if not th:
            continue
        if _is_index_code(s):
            groups["index"].append((s, th))
        elif _is_etf(s):
            groups["fund"].append((s, th))
        else:
            groups["stock"].append((s, th))
    wanted = {th: c for grp in groups.values() for c, th in grp}
    names = _fuyao_names(list(wanted.values()))
    jobs = []
    for kind, items in groups.items():
        if not items:
            continue
        if kind == "fund":
            chunk_size = _FUYAO_SNAP_CHUNK_FUND
        elif kind == "index":
            chunk_size = _FUYAO_SNAP_CHUNK_INDEX
        else:
            chunk_size = _FUYAO_SNAP_CHUNK_STOCK
        for i in range(0, len(items), chunk_size):
            chunk = items[i:i + chunk_size]
            jobs.append((kind, [th for _c, th in chunk]))
    if not jobs:
        return {}

    def fetch_job(job):
        kind, ths = job
        if kind == "fund":
            return _fuyao_get("/api/fund/market/snapshot",
                              {"thscode": ",".join(ths)},
                              base=base, timeout=10)
        if kind == "index":
            return _fuyao_get("/api/a-share-index/prices/snapshot",
                              {"thscodes": ",".join(ths)},
                              base=base, timeout=10)
        return _fuyao_get("/api/a-share/prices/snapshot",
                          {"thscodes": ",".join(ths)},
                          base=base, timeout=10)

    out, last_err = {}, None
    ex = ThreadPoolExecutor(
        max_workers=max(1, min(_FUYAO_MAX_WORKERS, len(jobs))))
    futs = [ex.submit(fetch_job, j) for j in jobs]
    try:
        for fu in as_completed(futs):
            try:
                data = fu.result()
            except Exception as e:
                last_err = e
                continue
            for it in (data.get("item") or []):
                th = str(it.get("thscode") or "").strip().upper()
                c = wanted.get(th) or _fuyao_code_from_thscode(th)
                if not c:
                    continue
                q = _fuyao_quote_from_item(
                    it, c, names.get(c) or c)
                if q:
                    out[c] = q
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    if not out and last_err is not None:
        raise last_err
    return out


def _fetch_quote_fuyao(full):
    s = (full or "").strip().lower()
    q = _fuyao_snapshot_map([s]).get(s)
    if not q:
        raise ValueError("Fuyao未查询到该股票")
    return q


def _batch_fuyao(codes):
    return _fuyao_snapshot_map(list(codes or []))


# ---- Fuyao 最佳实践盘面数据（v7.5.83：涨停情绪/热股雷达/龙虎榜/异动监控） ----

def _fuyao_fmt_money(v):
    """金额/成交额普通值 → 亿/万短文本（缺失返回 '-'）。"""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "-"
    ax = abs(x)
    if ax >= 1e8:
        return f"{x / 1e8:+.2f}亿" if x < 0 else f"{x / 1e8:.2f}亿"
    if ax >= 1e4:
        return f"{x / 1e4:+.1f}万" if x < 0 else f"{x / 1e4:.1f}万"
    return f"{x:.0f}"


def _fuyao_limit_date_ms(date_str):
    """YYYY-MM-DD → Asia/Shanghai 当日零点毫秒戳；非法返回 None。"""
    try:
        d = datetime.datetime.strptime(str(date_str)[:10], "%Y-%m-%d")
        dt = d.replace(tzinfo=datetime.timezone(
            datetime.timedelta(hours=8)))
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def _fuyao_limit_pool(kind, date_ms=None, size=200):
    """涨停/跌停/炸板股票池（kind: up/down/break；按连板/开板/时间排序）。"""
    paths = {
        "up": "/api/a-share/special-data/limit-up-pool",
        "down": "/api/a-share/special-data/limit-down-pool",
        "break": "/api/a-share/special-data/limit-break-pool",
    }
    sort = {"up": ("continue_day_cnt", "desc"),
            "down": ("last_limit_time", "desc"),
            "break": ("open_times", "desc")}[kind]
    params = {"page": "1", "size": str(max(1, min(200, int(size or 200)))),
              "sort_field": sort[0], "sort_dir": sort[1]}
    if date_ms:
        params["date_ms"] = str(int(date_ms))
    return _fuyao_get(paths[kind], params, timeout=10)


def fetch_fuyao_limit_overview(with_ladder=True):
    """涨停情绪总览：市场统计（含最近交易日）+ 三池 + 连板天梯并行拉取。

    周末/节假日池接口默认自然日会为空，故先用统计接口的 trade_date
    （最近交易日）换算 date_ms 显式传入，保证休市日仍显示上一交易日。"""
    stats = _fuyao_get("/api/a-share/special-data/limit-up-statistics",
                       timeout=10) or {}
    date_ms = _fuyao_limit_date_ms(stats.get("trade_date"))
    jobs = {
        "up": lambda: _fuyao_limit_pool("up", date_ms),
        "break": lambda: _fuyao_limit_pool("break", date_ms),
        "down": lambda: _fuyao_limit_pool("down", date_ms),
    }
    if with_ladder:
        jobs["ladder"] = lambda: _fuyao_get(
            "/api/a-share/special-data/limit-up-ladder", timeout=15)
    out = {"stats": stats,
           "trade_date": stats.get("trade_date") or "",
           "pool_date_ms": date_ms}
    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as ex:
        futs = {ex.submit(fn): k for k, fn in jobs.items()}
        for fu in as_completed(futs):
            k = futs[fu]
            try:
                out[k] = fu.result()
            except Exception as e:
                out[k] = {}
                out[k + "_err"] = str(e)[:160]
    return out


def fetch_fuyao_hot_radar(period="day", limit=30):
    """热股榜 + 飙升榜（period: day=24h/小时; hour=小时榜）。"""
    per = "hour" if str(period) == "hour" else "day"
    n = max(1, min(100, int(limit or 30)))
    q = {"period": per, "limit": str(n)}

    def _hot():
        return _fuyao_get("/api/a-share/special-data/hot-stock-list",
                          q, timeout=10)

    def _sky():
        return _fuyao_get("/api/a-share/special-data/skyrocket-list",
                          q, timeout=10)

    out = {"period": per}
    with ThreadPoolExecutor(max_workers=2) as ex:
        fh = ex.submit(_hot)
        fs = ex.submit(_sky)
        try:
            out["hot"] = fh.result()
        except Exception as e:
            out["hot"] = {}
            out["hot_err"] = str(e)[:160]
        try:
            out["skyrocket"] = fs.result()
        except Exception as e:
            out["skyrocket"] = {}
            out["skyrocket_err"] = str(e)[:160]
    if not out.get("hot") and not out.get("skyrocket"):
        raise RuntimeError(out.get("hot_err") or out.get("skyrocket_err")
                           or "热股榜暂无数据")
    return out


def fetch_fuyao_hot_rank_trend(thscode, days=20):
    """单只 A 股近 N 个自然日热榜排名走势（用于热股雷达选中详情）。"""
    th = str(thscode or "").strip().upper()
    if not th:
        return {}
    try:
        end = datetime.datetime.now().date()
        start = end - datetime.timedelta(days=max(1, min(365, int(days or 20))) - 1)
        data = _fuyao_get(
            "/api/a-share/special-data/hot-stock-rank-trend",
            {"thscode": th,
             "start_date": start.strftime("%Y-%m-%d"),
             "end_date": end.strftime("%Y-%m-%d")}, timeout=10)
        return {"thscode": th, "item": data.get("item") or []}
    except Exception as e:
        return {"thscode": th, "item": [], "error": str(e)[:160]}


def fetch_fuyao_dragon_tiger(board_type="all"):
    """龙虎榜榜单（all/org/hot_money）；省略 date 取最近交易日。"""
    bt = board_type if board_type in ("all", "org", "hot_money") else "all"
    return _fuyao_get("/api/a-share/special-data/dragon-tiger-list",
                      {"board_type": bt}, timeout=10)


def _fuyao_anomaly_stock_list(thscodes):
    """按同花顺代码批量查当日异动原因（单请求最多 50，分片并行）。"""
    ths = list(dict.fromkeys(str(x or "").strip().upper()
                             for x in (thscodes or [])
                             if str(x or "").strip()))
    if not ths:
        return []
    chunks = [ths[i:i + 50] for i in range(0, len(ths), 50)]
    out = []

    def one(chunk):
        d = _fuyao_get("/api/a-share/special-data/anomaly-analysis-stock",
                       {"thscodes": ",".join(chunk)}, timeout=10)
        return d.get("item") or []

    with ThreadPoolExecutor(max_workers=max(1, min(4, len(chunks)))) as ex:
        futs = [ex.submit(one, c) for c in chunks]
        for fu in futs:
            try:
                out.extend(fu.result() or [])
            except Exception:
                continue
    return out


def fetch_fuyao_watchlist_anomaly(codes):
    """自选股异动监控：行情快照 + 当日异动原因 + 严重异动监控名单。"""
    codes = [c for c in dict.fromkeys(codes or []) if _fuyao_thscode(c)]
    ths = [_fuyao_thscode(c) for c in codes]
    out = {"quotes": {}, "anomalies": [], "monitor": {}, "errors": {}}
    tasks = []
    if codes:
        tasks.append(("quotes", _fuyao_snapshot_map, (codes,)))
    if ths:
        tasks.append(("anomalies", _fuyao_anomaly_stock_list, (ths,)))
    tasks.append(("monitor", _fuyao_get,
                  ("/api/a-share/special-data/abnormal-monitor-list",
                   {"state": "current", "page": "1", "size": "30"})))
    if not tasks:
        return out
    with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
        futs = {}
        for item in tasks:
            key, fn, args = item
            if key == "monitor":
                futs[ex.submit(fn, args[0], args[1], timeout=10)] = key
            else:
                futs[ex.submit(fn, *args)] = key
        for fu in as_completed(futs):
            key = futs[fu]
            try:
                out[key] = fu.result()
            except Exception as e:
                out["errors"][key] = str(e)[:160]
    if not out["quotes"] and not out["anomalies"] \
            and not (out.get("monitor") or {}).get("item") \
            and out["errors"]:
        raise RuntimeError(next(iter(out["errors"].values())))
    return out


# ---- v7.5.86：行情图表式盘面图表数据（热力图 / 行业强度矩阵） ----

_FY_CHART_CACHE = {}          # key -> (ts, value)
_FY_CHART_TTL = {"day": 30.0, "5d": 180.0, "20d": 180.0,
                 "strength": 120.0, "window": 120.0}
_FY_CHART_LOCK = threading.Lock()


def _fy_chart_cache_get(key, ttl):
    with _FY_CHART_LOCK:
        ent = _FY_CHART_CACHE.get(key)
    if ent and time.time() - ent[0] < max(0.0, float(ttl)):
        return ent[1]
    return None


def _fy_chart_cache_put(key, val):
    with _FY_CHART_LOCK:
        _FY_CHART_CACHE[key] = (time.time(), val)


def _thscode_to_code(thscode):
    """'600519.SH' → 'sh600519'（仅沪深北股票；其它市场返回空串）。"""
    s = str(thscode or "").strip().upper()
    if "." not in s:
        return ""
    ticker, suf = s.split(".", 1)
    pre = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(suf)
    if not pre or not ticker.isdigit():
        return ""
    return pre + ticker


def _a_share_meta_map(force=False):
    """A股代码→{name,industry,mktcap}（读本地 stocks 表，6min 缓存）。

    仅沪深京 A 股（sh6/sz0/sz3/bj4/bj8），不含 ETF/指数/港美股。"""
    now = time.time()
    key = "meta:a"
    if not force:
        hit = _fy_chart_cache_get(key, 360.0)
        if hit is not None:
            return hit
    try:
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT code,name,industry,mktcap FROM stocks WHERE "
                "code LIKE 'sh6%' OR code LIKE 'sz0%' OR "
                "(code LIKE 'sz30%' AND code NOT LIKE 'sz39%') "
                "OR code LIKE 'bj4%' OR code LIKE 'bj8%'").fetchall()
    except Exception:
        rows = []
    out = {}
    for code, name, ind, cap in rows:
        try:
            capv = float(cap or 0.0)
        except (TypeError, ValueError):
            capv = 0.0
        out[str(code).lower()] = {
            "code": str(code).lower(), "name": name or str(code),
            "industry": (ind or "").strip() or "未分类",
            "mktcap": capv,
        }
    _fy_chart_cache_put(key, out)
    return out


def _local_market_window(n_dates=30, force=False):
    """本地日K全市场窗口：(meta, dates, bycode)。

    dates = 截至最近一个「A股全市场完整交易日」的最近 n_dates 个交易日
    （当日覆盖 >=3000 只才算完整；盘中/当日未回填的日期不参与，避免
    半日样本把横截面算偏）。bycode[code]={date: (close, vol)}。"""
    n_dates = max(5, min(90, int(n_dates or 30)))
    key = f"window:{n_dates}"
    if not force:
        hit = _fy_chart_cache_get(key, _FY_CHART_TTL["window"])
        if hit is not None:
            return hit
    meta = _a_share_meta_map()
    dates, bycode = [], {}
    try:
        with db_conn() as conn:
            r = conn.execute("SELECT MAX(date) FROM daily_bars").fetchone()
            maxd = str(r[0] or "") if r else ""
            if not maxd:
                return meta, [], {}
            try:
                dt = datetime.datetime.strptime(maxd[:10], "%Y-%m-%d")
                cut = (dt - datetime.timedelta(days=150)).strftime("%Y-%m-%d")
            except Exception:
                cut = maxd
            drows = conn.execute(
                "SELECT date, COUNT(*) AS c FROM daily_bars "
                "WHERE date>=? AND date<=? GROUP BY date ORDER BY date DESC",
                (cut, maxd)).fetchall()
            good = sorted(str(d) for d, c in drows if int(c or 0) >= 3000)
            dates = good[-n_dates:]
            if not dates:
                return meta, [], {}
            rows = conn.execute(
                "SELECT code,date,close,vol FROM daily_bars "
                "WHERE date>=? AND date<=?",
                (dates[0], dates[-1])).fetchall()
    except Exception:
        log.warning("本地日K窗口读取失败", exc_info=True)
        return meta, [], {}
    for code, date, close, vol in rows:
        c = str(code).lower()
        if c not in meta:
            continue
        try:
            cl = float(close or 0.0)
        except (TypeError, ValueError):
            continue
        if cl <= 0:
            continue
        try:
            vv = float(vol or 0.0)
        except (TypeError, ValueError):
            vv = 0.0
        bycode.setdefault(c, {})[str(date)] = (cl, vv)
    res = (meta, dates, bycode)
    _fy_chart_cache_put(key, res)
    return res


def _fetch_fuyao_all_snapshot(page=1000, workers=4):
    """分页并行拉取全市场 A 股快照（约 5600 只 / 6 页，~1.5s）。"""
    page = max(100, min(1000, int(page or 1000)))
    first = _fuyao_get("/api/a-share/prices/snapshot",
                       {"limit": str(page), "offset": "0"}, timeout=15) or {}
    items = list(first.get("item") or [])
    total = int(first.get("total") or len(items) or 0)
    ts_ms = first.get("timestamp")
    offs = list(range(len(items), total, page)) if total > len(items) else []
    errs = []
    if offs:
        with ThreadPoolExecutor(
                max_workers=max(1, min(int(workers or 4), len(offs)))) as ex:
            futs = {
                ex.submit(_fuyao_get, "/api/a-share/prices/snapshot",
                          {"limit": str(page), "offset": str(off)},
                          base=None, timeout=15): off
                for off in offs
            }
            for fu, off in futs.items():
                try:
                    d = fu.result() or {}
                    items.extend(d.get("item") or [])
                except Exception as e:
                    errs.append(f"offset{off}: {str(e)[:60]}")
    if not items:
        raise RuntimeError("全市场快照为空" + (f"（{'; '.join(errs)}）" if errs else ""))
    return items, ts_ms, errs


def _heatmap_aggregate(period, date_label, source, scope, items):
    """把逐股涨跌聚合为行业分组 + 汇总指标（UI 热力图/摘要共用）。"""
    sectors = {}
    for it in items:
        ind = it.get("industry") or "未分类"
        g = sectors.get(ind)
        if g is None:
            g = sectors[ind] = {
                "name": ind, "items": [], "count": 0, "up": 0, "down": 0,
                "flat": 0, "mktcap": 0.0, "turnover": 0.0,
                "sum_chg": 0.0, "cap_chg": 0.0, "has_turnover": False,
            }
        chg = float(it.get("chg") or 0.0)
        cap = max(0.0, float(it.get("mktcap") or 0.0))
        to = it.get("turnover")
        try:
            tov = max(0.0, float(to)) if to is not None else None
        except (TypeError, ValueError):
            tov = None
        it["_cap_w"] = cap
        g["items"].append(it)
        g["count"] += 1
        if chg > 0:
            g["up"] += 1
        elif chg < 0:
            g["down"] += 1
        else:
            g["flat"] += 1
        g["mktcap"] += cap
        g["sum_chg"] += chg
        g["cap_chg"] += chg * cap
        if tov is not None:
            g["turnover"] += tov
            g["has_turnover"] = True
    for g in sectors.values():
        cnt = max(1, g["count"])
        g["chg_eq"] = g["sum_chg"] / cnt
        g["chg_cap"] = (g["cap_chg"] / g["mktcap"]) if g["mktcap"] > 0 \
            else g["chg_eq"]
        g["breadth"] = g["up"] / cnt * 100.0
        g["items"].sort(key=lambda x: (-(x.get("mktcap") or 0.0),
                                       -(abs(x.get("chg") or 0.0))))
    sector_list = sorted(
        sectors.values(),
        key=lambda g: (-(g.get("mktcap") or 0.0), -g["count"]))
    for i, g in enumerate(sector_list, 1):
        g["rank"] = i
    chgs = sorted(float(it.get("chg") or 0.0) for it in items)
    n = len(items)
    med = chgs[n // 2] if n else 0.0
    if n and n % 2 == 0:
        med = (chgs[n // 2 - 1] + chgs[n // 2]) / 2.0
    up = sum(1 for x in chgs if x > 0)
    down = sum(1 for x in chgs if x < 0)
    flat = n - up - down
    total_to = sum(g["turnover"] for g in sector_list if g.get("has_turnover"))
    summary = {
        "n": n, "up": up, "down": down, "flat": flat,
        "avg": (sum(chgs) / n) if n else 0.0,
        "median": med,
        "turnover": total_to if total_to > 0 else None,
        "limit_up_approx": sum(1 for x in chgs if x >= 9.8),
        "limit_down_approx": sum(1 for x in chgs if x <= -9.8),
    }
    return {
        "period": period, "date": date_label, "source": source,
        "scope": scope, "items": items, "sectors": sector_list,
        "summary": summary, "ts": time.time(),
    }


def fetch_fuyao_heatmap(period="day", codes=None, force=False):
    """行情图表式热力图数据（period: day=实时快照 / 5d / 20d=本地日K）。

    codes=None → 全市场 A 股；codes=[...] → 自选/指定 A 股（当日走 Fuyao
    批量快照，5/20 日走本地库）。返回 {period,date,source,scope,items,
    sectors,summary,ts}；sectors 按总市值降序，内置涨跌计数/加权涨跌。"""
    period = period if period in ("day", "5d", "20d") else "day"
    watch_codes = None
    if codes is not None:
        watch_codes = []
        for c in codes:
            try:
                full = normalize_code(c)
            except Exception:
                continue
            if full[:2] in ("sh", "sz", "bj") and not _is_etf(full) \
                    and not _is_index_code(full):
                if full not in watch_codes:
                    watch_codes.append(full)
    scope = "watch" if codes is not None else "all"
    key = f"heat:{period}:{scope}:{','.join(watch_codes or [])[:400]}"
    if not force:
        hit = _fy_chart_cache_get(key, _FY_CHART_TTL.get(period, 60.0))
        if hit is not None:
            return hit
    meta = _a_share_meta_map()
    if period == "day":
        if watch_codes is not None:
            if not watch_codes:
                raise RuntimeError("自选池没有 A 股标的，请先添加自选")
            quotes = _fuyao_snapshot_map(watch_codes)
            if not quotes:
                raise RuntimeError("未获取到自选股快照（检查 Fuyao Key/网络）")
            items = []
            for c in watch_codes:
                q = quotes.get(c)
                if not q:
                    continue
                m = meta.get(c) or {}
                try:
                    px = float(q.get("price") or 0.0)
                except (TypeError, ValueError):
                    px = 0.0
                if px <= 0:
                    continue
                try:
                    chg = float(q.get("chg"))
                except (TypeError, ValueError):
                    chg = 0.0
                items.append({
                    "code": c, "ticker": c[2:],
                    "name": q.get("name") or m.get("name") or c,
                    "industry": m.get("industry") or "未分类",
                    "chg": chg, "price": px,
                    "mktcap": float(m.get("mktcap") or 0.0),
                    "turnover": None,
                })
            if not items:
                raise RuntimeError("自选股快照为空")
            date_label = time.strftime("%Y-%m-%d %H:%M")
            source = "Fuyao自选快照"
        else:
            if not _fuyao_ready():
                raise RuntimeError(
                    "未配置 Fuyao API Key：设置→数据源填写（当日热力图需实时"
                    "快照；5日/20日走本地日K，无需 Key）")
            raw, ts_ms, errs = _fetch_fuyao_all_snapshot()
            items = []
            for it in raw:
                th = str(it.get("thscode") or "").strip().upper()
                code = _thscode_to_code(th)
                if not code:
                    continue
                m = meta.get(code) or {}
                try:
                    px = float(it.get("last_price") or 0.0)
                except (TypeError, ValueError):
                    px = 0.0
                if px <= 0:
                    continue
                try:
                    chg = float(it.get("price_change_ratio_pct"))
                except (TypeError, ValueError):
                    chg = 0.0
                try:
                    to = float(it.get("turnover") or 0.0)
                except (TypeError, ValueError):
                    to = 0.0
                items.append({
                    "code": code, "ticker": str(it.get("ticker") or code[2:]),
                    "name": m.get("name") or str(it.get("ticker") or code),
                    "industry": m.get("industry") or "未分类",
                    "chg": chg, "price": px,
                    "mktcap": float(m.get("mktcap") or 0.0),
                    "turnover": to,
                })
            if not items:
                raise RuntimeError("全市场快照为空")
            try:
                dt = datetime.datetime.fromtimestamp(
                    float(ts_ms) / 1000.0,
                    tz=datetime.timezone(datetime.timedelta(hours=8)))
                date_label = dt.strftime("%Y-%m-%d %H:%M")
            except Exception:
                date_label = time.strftime("%Y-%m-%d %H:%M")
            source = "Fuyao全市场快照"
    else:
        n = 5 if period == "5d" else 20
        meta, dates, bycode = _local_market_window(max(30, n + 8))
        if not dates or not bycode:
            raise RuntimeError("本地日K为空：请先更新缓存（工具→数据工具）")
        target = set(watch_codes) if watch_codes is not None else None
        items = []
        for code, dc in bycode.items():
            if target is not None and code not in target:
                continue
            if dates[-1] not in dc:
                continue                         # 库内该股数据滞后，不计入截面
            seq = [dc[d][0] for d in dates if d in dc]
            if len(seq) < n + 1:
                continue
            c1, c0 = seq[-1], seq[-1 - n]
            if c1 <= 0 or c0 <= 0:
                continue
            chg = (c1 / c0 - 1.0) * 100.0
            m = meta.get(code) or {}
            items.append({
                "code": code, "ticker": code[2:],
                "name": m.get("name") or code,
                "industry": m.get("industry") or "未分类",
                "chg": chg, "price": c1,
                "mktcap": float(m.get("mktcap") or 0.0),
                "turnover": None,
            })
        if not items:
            raise RuntimeError(
                f"自选股缺少足够日K（需要 >{n} 个交易日）"
                if target is not None else "本地日K窗口不足")
        date_label = f"{dates[-1]}（库内完整日）"
        source = "本地日K"
    out = _heatmap_aggregate(period, date_label, source, scope, items)
    _fy_chart_cache_put(key, out)
    return out


def fetch_industry_strength(force=False):
    """行业强度作战矩阵数据（v7.5.86；本地全市场日K等权口径）。

    返回 {date, market, industries, heat_dates}：
    - industries 按强度降序，每项含 ret5/ret20/excess20/accel/strength/
      breadth/count/mktcap/amount/heat(近20日横截面 z-score)/curve(归一化
      30日走势)/stocks(按市值 Top20 成分即时统计)；
    - 截至本地日K最近完整交易日（覆盖 >=3000 只）。"""
    key = "strength:v1"
    if not force:
        hit = _fy_chart_cache_get(key, _FY_CHART_TTL["strength"])
        if hit is not None:
            return hit
    meta, dates, bycode = _local_market_window(30)
    if len(dates) < 6 or not bycode:
        raise RuntimeError("本地日K不足：请先更新缓存（工具→数据工具）")
    nd = len(dates)
    dpos = {d: i for i, d in enumerate(dates)}
    day_ret = [dict() for _ in range(nd)]     # day index -> {ind: [returns]}
    day_mkt = [[] for _ in range(nd)]
    day_amt = [dict() for _ in range(nd)]     # day -> {ind: amount}

    # 逐股日收益 → 行业等权日收益、市场等权日收益；同时累积个股指标
    stock_stat = {}
    for code, dc in bycode.items():
        m = meta.get(code) or {}
        ind = m.get("industry") or "未分类"
        seq = [(d, dc[d][0], dc[d][1]) for d in dates if d in dc]
        if len(seq) < 2:
            continue
        prev = None
        for d, c, v in seq:
            if prev and prev > 0 and c > 0:
                r = c / prev - 1.0
                if abs(r) < 0.5:               # 剔除异常除权脏数据
                    day_ret[dpos[d]].setdefault(ind, []).append(r)
                    day_mkt[dpos[d]].append(r)
            day_amt[dpos[d]][ind] = (day_amt[dpos[d]].get(ind, 0.0)
                                     + c * max(0.0, v))
            prev = c
        last_d, last_c, last_v = seq[-1]
        if last_d != dates[-1]:
            continue                             # 成分/截面只用最新交易日样本
        chg = (last_c / seq[-2][1] - 1.0) * 100.0 if seq[-2][1] > 0 else 0.0
        r5 = ((last_c / seq[-6][1] - 1.0) * 100.0
              if len(seq) >= 6 and seq[-6][1] > 0 else None)
        r20 = ((last_c / seq[-21][1] - 1.0) * 100.0
               if len(seq) >= 21 and seq[-21][1] > 0 else None)
        stock_stat.setdefault(ind, []).append({
            "code": code, "name": m.get("name") or code, "price": last_c,
            "chg": chg, "ret5": r5, "ret20": r20,
            "mktcap": float(m.get("mktcap") or 0.0),
            "amount": last_c * max(0.0, last_v), "date": last_d,
        })

    # 行业等权日收益序列（None=当日无样本）
    all_inds = sorted({(meta.get(c) or {}).get("industry") or "未分类"
                       for c in bycode})
    inds = [x for x in all_inds if x != "未分类"]
    if not inds:
        inds = all_inds
    series = {}
    for ind in inds:
        arr = []
        for i in range(nd):
            vals = day_ret[i].get(ind) or []
            arr.append(sum(vals) / len(vals) if vals else None)
        series[ind] = arr
    mkt_day = []
    for i in range(nd):
        vals = day_mkt[i]
        mkt_day.append(sum(vals) / len(vals) if vals else 0.0)

    def prod(arr, lo, hi):
        p = 1.0
        for x in arr[lo:hi]:
            if x is not None:
                p *= (1.0 + x)
        return p - 1.0

    def curve(arr, base=100.0, days=30):
        out = []
        v = float(base)
        for x in arr[-days:]:
            if x is not None:
                v *= (1.0 + x)
            out.append(v)
        return out

    r20_lo, r20_hi = max(0, nd - 20), nd
    r5_lo, r5_hi = max(0, nd - 5), nd
    r5p_lo, r5p_hi = max(0, nd - 10), max(0, nd - 5)
    mkt20 = prod(mkt_day, r20_lo, r20_hi)
    mkt5 = prod(mkt_day, r5_lo, r5_hi)
    mkt_curve = curve(mkt_day)
    # 每日行业收益横截面 z-score（近20日热力带用）
    hd = min(20, nd)
    heat_slice = day_ret[nd - hd:]
    z_by_day = []
    for dct in heat_slice:
        vals = {}
        for ind in inds:
            xs = dct.get(ind) or []
            if xs:
                vals[ind] = sum(xs) / len(xs)
        if vals:
            mean = sum(vals.values()) / len(vals)
            var = sum((v - mean) ** 2 for v in vals.values()) / len(vals)
            std = math.sqrt(var)
        else:
            mean, std = 0.0, 0.0
        if std > 1e-9:
            z_by_day.append({k: max(-3.0, min(3.0, (v - mean) / std))
                             for k, v in vals.items()})
        else:
            z_by_day.append({k: 0.0 for k in vals})

    cap_by_ind, amt_last = {}, {}
    for code, m in meta.items():
        ind = m.get("industry") or "未分类"
        cap_by_ind[ind] = cap_by_ind.get(ind, 0.0) + float(m.get("mktcap") or 0.0)
    for ind, dct in day_amt[-1].items():
        amt_last[ind] = dct
    total_amt = sum(amt_last.values())
    top3_share = None
    if cap_by_ind:
        top3_cap = sorted(cap_by_ind.values(), reverse=True)[:3]
        total_cap = sum(v for k, v in cap_by_ind.items() if k != "未分类")
        if total_cap > 0:
            top3_share = sum(top3_cap) / total_cap * 100.0

    ind_rows = []
    for ind in inds:
        arr = series[ind]
        r20 = prod(arr, r20_lo, r20_hi)
        r5 = prod(arr, r5_lo, r5_hi)
        r5_prev = prod(arr, r5p_lo, r5p_hi)
        excess20 = (r20 - mkt20) * 100.0
        accel = (r5 - r5_prev) * 100.0
        strength = max(1.0, min(99.0, 50.0 + 3.2 * excess20 + 1.6 * accel))
        dvals = day_ret[-1].get(ind) or []
        if dvals:
            breadth = sum(1 for x in dvals if x > 0) / len(dvals) * 100.0
        else:
            breadth = None
        heat = [z_by_day[i].get(ind) for i in range(hd)]
        sts = sorted(stock_stat.get(ind) or [],
                     key=lambda x: -(x.get("mktcap") or 0.0))
        ind_rows.append({
            "name": ind, "ret20": r20 * 100.0, "ret5": r5 * 100.0,
            "excess20": excess20, "accel": accel, "strength": strength,
            "breadth": breadth, "count": len(sts),
            "mktcap": float(cap_by_ind.get(ind, 0.0)),
            "amount": float(amt_last.get(ind, 0.0)),
            "chg": (sum(day_ret[-1].get(ind) or []) /
                    max(1, len(day_ret[-1].get(ind) or [])) * 100.0),
            "heat": heat, "curve": curve(arr), "stocks": sts[:20],
        })
    ind_rows.sort(key=lambda x: -x["strength"])
    for i, row in enumerate(ind_rows, 1):
        row["rank"] = i
    breadth_up = sum(1 for x in day_mkt[-1] if x > 0)
    breadth_n = len(day_mkt[-1])
    out = {
        "date": dates[-1], "source": "本地全市场日K（行业等权）",
        "market": {
            "ret20": mkt20 * 100.0, "ret5": mkt5 * 100.0,
            "breadth": (breadth_up / breadth_n * 100.0) if breadth_n else None,
            "up": breadth_up, "n": breadth_n,
            "top3_share": top3_share, "curve": mkt_curve,
        },
        "industries": ind_rows,
        "heat_dates": dates[-hd:],
        "ts": time.time(),
    }
    _fy_chart_cache_put(key, out)
    return out


def _kline_builtin_defs():
    """内置K线源定义（顺序=默认优先级）。名称是熔断器键，勿随意改动。"""
    tx = "appstock/app/fqkline/get"
    return [
        # v7.5.84：Fuyao 提为 A 股首选源（限流宽、口径与库内一致；未配
        # Key 时 _reload_kline_srcs 自动跳过，链首回落 quant 机）。
        ("Fuyao", "同花顺金融数据API（需配置 Key；A股/ETF/指数日K；未配置自动跳过）",
         _fetch_fuyao),
        ("quant机", "tailnet quant /api/kline（五市场同源实时库，"
                    "A股+ETF；北交不覆盖；失效按后续源轮换）",
         _fetch_quant),
        ("腾讯", "ini [data] kline_url 配置域（急救箱可自动切换）",
         lambda f, c: _fetch_tencent_mul(f, c)),
        ("腾讯代理", "proxy.finance.qq.com",
         lambda f, c: _fetch_tencent_mul(
             f, c, "https://proxy.finance.qq.com/ifzqgtimg/" + tx)),
        ("腾讯ifzq", "ifzq.gtimg.cn (HTTPS)",
         lambda f, c: _fetch_tencent_mul(
             f, c, "https://ifzq.gtimg.cn/" + tx)),
        ("腾讯HTTP", "ifzq.gtimg.cn (HTTP)",
         lambda f, c: _fetch_tencent_mul(
             f, c, "http://ifzq.gtimg.cn/" + tx)),
        ("腾讯web", "web.ifzq.gtimg.cn (HTTPS)",
         lambda f, c: _fetch_tencent_mul(
             f, c, "https://web.ifzq.gtimg.cn/" + tx)),
        ("腾讯webHTTP", "web.ifzq.gtimg.cn (HTTP)",
         lambda f, c: _fetch_tencent_mul(
             f, c, "http://web.ifzq.gtimg.cn/" + tx)),
        ("通达信", "7709 直连新帧（700根/请求，2003起全历史，不惧腾讯限流）",
         _fetch_tdx),
        ("新浪", "money.finance.sina.com.cn CN_MarketData",
         _fetch_sina_kline),
        ("同花顺", "d.10jqka.com.cn（前复权口径，新浪后东财前的第三源）",
         _fetch_ths),
        ("东财", "push2his 多host轮询",
         _fetch_eastmoney),
    ]


def _tx_variant_urls():
    """各腾讯域当前生效 URL（「腾讯」源用 KLINE_URL 动态域，用于去重）。"""
    tx = "appstock/app/fqkline/get"
    return {"腾讯": KLINE_URL,
            "腾讯代理": "https://proxy.finance.qq.com/ifzqgtimg/" + tx,
            "腾讯ifzq": "https://ifzq.gtimg.cn/" + tx,
            "腾讯HTTP": "http://ifzq.gtimg.cn/" + tx,
            "腾讯web": "https://web.ifzq.gtimg.cn/" + tx,
            "腾讯webHTTP": "http://web.ifzq.gtimg.cn/" + tx}


def _fetch_em_custom(full, count=600, base=""):
    """东财K线（自定义 host/前缀；fqt=2 后复权，与内置东财源同口径）。"""
    secid = _code_to_em(full)
    if not secid:
        return []
    u = (base or "").strip().rstrip("/")
    if not u.lower().endswith("/api/qt/stock/kline/get"):
        if "://" not in u:
            u = "https://" + u
        u += "/api/qt/stock/kline/get"
    url = (f"{u}?secid={secid}&fields1=f1,f2,f3"
           f"&fields2=f51,f52,f53,f54,f55,f56"
           f"&klt=101&fqt=2&beg=0&end=20500101&lmt={count}")
    txt = _http_get(url, retries=2, timeout=20,
                    headers={"Referer": "https://quote.eastmoney.com/"})
    klines = (json.loads(txt).get("data") or {}).get("klines") or []
    out = []
    for line in klines:
        parts = line.split(",")
        if len(parts) < 6:
            continue
        try:
            close = float(parts[2])
            if close <= 0:
                continue
            out.append({"date": parts[0], "open": float(parts[1]),
                        "close": close, "high": float(parts[3]),
                        "low": float(parts[4]), "vol": float(parts[5])})
        except (ValueError, IndexError):
            continue
    return out[-count:]


def _custom_kline_fetcher(kind, url):
    """自定义源配置 → fetcher(full, count)->rows。配置非法抛 ValueError。"""
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("URL 须以 http:// 或 https:// 开头")
    if kind == "tx":
        if "?" in url or "{" in url:
            raise ValueError("腾讯格式填接口基址（不带 ?param=… 查询串）")
        return lambda f, c: _fetch_tencent_mul(f, c, host=url)
    if kind == "ths":
        return lambda f, c: _fetch_ths(f, c, base=url)
    if kind == "em":
        return lambda f, c: _fetch_em_custom(f, c, url)
    if kind == "sina":
        return lambda f, c: _fetch_sina_kline(f, c, base=url)
    if kind == "163":
        return lambda f, c: _fetch_163(f, c, base=url)
    if kind == "fuyao":
        return lambda f, c: _fetch_fuyao(f, c, base=url)
    raise ValueError(f"未知源类型: {kind}")


def _reload_kline_srcs():
    """按当前配置重建运行时源链（内置去重 + 自定义追加）。

    「腾讯」源的域是 ini kline_url（急救箱可热切换）；当它与某个固定
    变体重复时只保留先出现者，避免同 URL 撞两次（v6.6.5）。"""
    global _KLINE_SRC_RUNTIME
    defs = _kline_builtin_defs()
    by_name = dict((d[0], d) for d in defs)
    order = _KLINE_ORDER or [d[0] for d in defs]
    vu = _tx_variant_urls()
    out, seen_url = [], set()
    for n in order:
        d = by_name.get(n)
        if not d:
            continue
        if n == "Fuyao" and not _fuyao_ready():
            continue          # 未配置 Key/基址：不发起默认请求
        u = vu.get(n)
        if u is not None:
            if u in seen_url:
                continue          # 与「腾讯」当前域重复的固定变体不再重试
            seen_url.add(u)
        out.append((n, d[2]))
    for e in _KLINE_CUSTOM:
        try:
            f = _custom_kline_fetcher(e.get("kind"), e.get("url"))
        except Exception:
            log.warning("自定义K线源配置无效，已跳过: %r", e)
            continue
        out.append((f"自定义:{e.get('name')}", f))
    _KLINE_SRC_RUNTIME = out
    return out


def _kline_sources():
    """当前生效的K线源链 [(名称, fetcher工厂)]。"""
    if _KLINE_SRC_RUNTIME:
        return _KLINE_SRC_RUNTIME
    return [(d[0], d[2]) for d in _kline_builtin_defs()
            if d[0] != "Fuyao" or _fuyao_ready()]


def _load_kline_src_cfg():
    """读 ini [data] 源链配置（v6.6.5）。

    kline_srcs：启用的内置源名逗号串（顺序=优先级）；缺省/为空=全部默认。
    custom_kline：自定义源 JSON 数组 [{"name","kind","url"}]。"""
    global _KLINE_ORDER, _KLINE_CUSTOM
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        names = {d[0] for d in _kline_builtin_defs()}
        raw = (cp.get("data", "kline_srcs", fallback="")
               if cp.has_section("data") else "")
        order = [s.strip() for s in raw.split(",") if s.strip()]
        order = [s for s in order if s in names]
        # 内置源增补/排序迁移（v7.5.17 增补；v7.5.18 quant机提链首；
        # v7.5.81 增补可选源 Fuyao）：用户存过旧源链时，把链里没有的内置源
        # 追加到链尾、并把 quant机移到链首（默认首选源），回写 ini——只跑
        # 一次（kline_srcs_migrated 标记），之后停用/排序照常持久化。
        _migrated = (cp.get("data", "kline_srcs_migrated", fallback="")
                     if cp.has_section("data") else "")
        if order and _migrated != _KLINE_MIGRATE_TS:
            missing = [d[0] for d in _kline_builtin_defs()
                       if d[0] not in order]
            if missing:
                order = order + missing
                flog.info("K线源链增补迁移（v7.5.84）: + %s", missing)
            # v7.5.84：Fuyao 提为链首（未配 Key 运行时仍自动跳过）
            if "Fuyao" in order:
                order = ["Fuyao"] + [n for n in order if n != "Fuyao"]
                flog.info("K线源链迁移：Fuyao 提为首选源（v7.5.84）")
            try:
                cp.set("data", "kline_srcs", ",".join(order))
                cp.set("data", "kline_srcs_migrated", _KLINE_MIGRATE_TS)
                _write_ini_atomic(cp)
            except Exception:
                log.exception("K线源链迁移写回失败(忽略)")
        _KLINE_ORDER = order            # 空列表=全默认
        customs = []
        try:
            data = json.loads(cp.get("data", "custom_kline",
                                     fallback="[]"))
        except Exception:
            data = []
        if isinstance(data, list):
            seen = set()
            for e in data[:10]:
                if not isinstance(e, dict):
                    continue
                name = str(e.get("name") or "").strip()[:24]
                kind = str(e.get("kind") or "")
                url = str(e.get("url") or "").strip()[:300]
                if (name and name not in seen
                        and kind in _KLINE_KIND_LABELS and url):
                    seen.add(name)
                    customs.append({"name": name, "kind": kind, "url": url})
        _KLINE_CUSTOM = customs
    except Exception:
        log.exception("读取K线源配置失败(使用默认)")


def _apply_kline_src_cfg(order, customs):
    """校验并暂存源链配置（立即生效），返回待写 ini 的键值对列表。

    全部内置源被停用且无自定义源时回退默认链——否则程序将无源可用。"""
    global _KLINE_ORDER, _KLINE_CUSTOM
    names = {d[0] for d in _kline_builtin_defs()}
    order = [s for s in order if s in names]
    if not order and not customs:
        order = [d[0] for d in _kline_builtin_defs()]
    out, seen = [], set()
    for e in (customs or [])[:10]:
        if not isinstance(e, dict):
            continue
        name = str(e.get("name") or "").strip()[:24]
        kind = str(e.get("kind") or "")
        url = str(e.get("url") or "").strip()[:300]
        if not name or name in seen:
            continue
        try:
            _custom_kline_fetcher(kind, url)     # 只校验配置，不联网
        except Exception as ex:
            log.warning("自定义源配置被丢弃 %r: %s", e, ex)
            continue
        seen.add(name)
        out.append({"name": name, "kind": kind, "url": url})
    _KLINE_ORDER, _KLINE_CUSTOM = order, out
    _reload_kline_srcs()
    return [("kline_srcs", ",".join(order)),
            ("custom_kline", json.dumps(out, ensure_ascii=False)),
            ("kline_srcs_updated", time.strftime("%Y-%m-%d %H:%M"))]


def _kline_src_state():
    """设置页展示用：(内置源 [(名称,说明,是否启用)] 按当前顺序, 未启用者殿后),
    自定义源列表副本。"""
    defs = _kline_builtin_defs()
    by_name = dict((d[0], d) for d in defs)
    if _KLINE_ORDER:
        enabled = [n for n in _KLINE_ORDER if n in by_name]
        disabled = [d[0] for d in defs if d[0] not in enabled]
        lst = [(n, by_name[n][1], True) for n in enabled]
        lst += [(n, by_name[n][1], False) for n in disabled]
    else:
        lst = [(d[0], d[1], True) for d in defs]
    return lst, [dict(e) for e in _KLINE_CUSTOM]


def _probe_kline_src(name=None, kind=None, url=None):
    """实测一个K线源（内置按名 / 自定义按 kind+url）：拉 sz002241 近5根。
    返回 (ok, 说明)。走 _http_get（共享节流/熔断），不绕过多源机制。"""
    try:
        if name is not None:
            fac = dict((d[0], d[2]) for d in _kline_builtin_defs()).get(name)
            if fac is None:
                return False, f"未知内置源 {name}"
        else:
            fac = _custom_kline_fetcher(kind, url)
        rows = fac("sz002241", 5)
        if rows and len(rows) >= 5:
            return True, (f"sz002241 返回 {len(rows)} 根"
                          f"（最新 {rows[-1]['date']} 收 "
                          f"{rows[-1]['close']:.2f}）")
        return False, f"仅返回 {len(rows)} 根（无数据或格式不符）"
    except Exception as e:
        return False, str(e)[:160]


_load_kline_src_cfg()
_reload_kline_srcs()


def _fetch_remote_rows(full, count=600, info=None):
    """多源自动切换 + 熔断调度：源链来自 `_kline_sources()`
    （默认 quant机(tailnet 同源库，v7.5.18 链首) → 腾讯(配置域+固定域×5)
    → 通达信 → 新浪 → 同花顺(前复权口径) → 东财；quant机失效/无 tailnet
    时按后续源轮换，熔断器自动跳过冷却中的源）。

    v6.6.5：源链可在设置→数据源调整（启用/排序/自定义源，存 ini [data]）；
    「腾讯」源与固定变体当前域重复时已在链构建时去重。
    2026-09 实测：web.ifzq.gtimg.cn 对 hfq 返回 501（腾讯反爬），
    但**不复权**请求正常（v6.5.9 起本链路只用不复权+新浪因子，故纳入）；
    新浪 K 线为独立免费源（v6.5.9，与腾讯同为送转调整价口径），同花顺
    v6 line 为 v6.6.5 新源（完整前复权口径，原样入库、由 rebase 机制
    整段自洽替换），东财 push2his 连接重置/502 属时段性故障，熔断后
    自动降级。
    运行逻辑：
    1. 按优先级遍历数据源，跳过处于熔断冷却期的源；
    2. 若所有源都在冷却（极端503风暴），退化为「半开探测」：
       选冷却结束最早的源强行试一次，成功即重置熔断；
    3. 单次调用内只对一个源做至多2次限流重试，
       失败立刻切下一源，避免整体请求被单源拖死。
    info：可选 dict，返回实际命中源（info["src"]）与尝试序列（info["tries"]）。
    口径（v6.1.5 热修⑪）：腾讯只作为**不复权**源，落库前乘新浪后复权因子；
    腾讯 hfq 是仿射失真口径，不再直接入库。东财仅作最后兜底。"""
    sources = [(name, (lambda fac: lambda: fac(full, count))(fac))
               for name, fac in _kline_sources()]
    last_err = None
    usable = [(n, f) for n, f in sources if _cb_ok(n)]
    if len(usable) < len(sources):
        flog.debug("%s 熔断跳过源: %s", full,
                   [n for n, _ in sources if not _cb_ok(n)])
    if not usable:
        # 半开探测：挑最早解禁的源
        probe = min(sources,
                    key=lambda nf: _SRC_CB.get(nf[0], [0, 0.0])[1])
        usable = [probe]
        flog.info("%s 全源熔断，半开探测 %s", full, probe[0])
    tried = []
    saw_soft = False            # 源正常应答但该股无数据（新股/退市）
    saw_hard = False            # 网络/限流类失败
    for name, fetcher in usable:
        tried.append(name)
        try:
            rows = fetcher()
            _cb_record(name, True)
            # 新股可能只有几根K线：>=5 即视为有效（分析层另有30根门槛）
            if rows and len(rows) >= 5:
                if info is not None:
                    info["src"], info["tries"] = name, tried
                if len(tried) > 1:
                    flog.info("%s 首源失败，%s 接管（尝试序列 %s）",
                              full, name, tried)
                return rows
            saw_soft = True
            last_err = RuntimeError(f"{name}返回空K线")
            flog.debug("%s 源%s返回空K线", full, name)
        except Exception as e:
            if "空K线" in str(e) or "空数据" in str(e):
                saw_soft = True
            else:
                saw_hard = True
            _cb_record(name, False, e)
            last_err = e
            flog.debug("%s 源%s失败: %s", full, name, e)
            continue
    # 只有"确实连不上源"才自愈/AI找源；全源正常应答但无此代码数据
    # （新 ETF 未上市、退市股）不应改写 K 线源配置（2026-09-26 修复）。
    if saw_hard and not saw_soft:
        _auto_heal_kline()      # 全灭时自动探测候选域并切换
        _maybe_ai_rescue()      # 仍无解：弹窗询问是否让AI找源(GUI)
    if info is not None:
        info["tries"] = tried
    raise RuntimeError(f"所有数据源均失败: {last_err}")


FAIL_TTL = 3600                 # 拉取失败记忆期1小时
_MIN_INTERVAL = 0.16            # 全局HTTP最小间隔，防腾讯限速
_THROTTLE_LOCK = threading.Lock()
_LAST_REQ = [0.0]


# ---- K线源自动容灾（急救箱逻辑内嵌，无人工参与）----
_KLINE_HEAL_TS = [0.0]          # 上次自愈探测时间（10分钟限频）
_KLINE_HEAL_LOCK = threading.Lock()
_KLINE_DEFAULTS = (
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get",
    "https://ifzq.gtimg.cn/appstock/app/fqkline/get",
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
    "http://ifzq.gtimg.cn/appstock/app/fqkline/get",
)


def _probe_kline_url(base):
    """实测一个K线接口是否真的有数据（近5根**后复权**日K + JSON合法）。

    生产入库口径是 hfq：部分腾讯域对 qfq 正常但对 hfq 返回 501，
    若用 qfq 探测会把"持久化不可用"的域名写进配置（2026-09-26 实测
    web.ifzq 就是这种域）。连测2次都成功才判活，避免瞬时抖动误判。"""
    for _ in range(2):
        try:
            txt = _http_get(base + "?param=sz002241,day,,,5,hfq",
                            retries=1, timeout=6)
            d0 = (json.loads(txt).get("data") or {}).get("sz002241") or {}
            bars = d0.get("hfqday") or d0.get("day") or []
            if len(bars) >= 5:
                return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def _persist_kline_url(u):
    """把可用K线源写入内存与 ini（重启后仍生效）。"""
    globals()["KLINE_URL"] = u
    _reload_kline_srcs()          # v6.6.5：切换域后重建源链（去重随之更新）
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        if not cp.has_section("data"):
            cp.add_section("data")
        cp.set("data", "kline_url", u)
        cp.set("data", "kline_url_updated", time.strftime("%Y-%m-%d %H:%M"))
        _write_ini_atomic(cp)
    except Exception:
        log.exception("kline_url 持久化失败(忽略)")


def _auto_heal_kline():
    """全部K线源失败时自动探测候选域并切换（内存+ini持久化）。
    10分钟限频，探测失败不影响原流程。"""
    with _KLINE_HEAL_LOCK:
        if time.time() - _KLINE_HEAL_TS[0] < 600:
            return False
        _KLINE_HEAL_TS[0] = time.time()
    cands = [u for u in _KLINE_DEFAULTS if u != KLINE_URL]
    for u in cands:
        if _probe_kline_url(u):
            _persist_kline_url(u)
            log.warning("K线源自动切换: %s", u)
            return True
    return False


# ---- AI 找源（需用户弹窗确认；AI只提议URL，程序实测验证后才启用）----
_AI_RESCUE_HOOK = None          # App.__init__ 注册的GUI确认回调
_AI_RESCUE_TS = [0.0]           # 30分钟内不重复触发
_AI_RESCUE_LOCK = threading.Lock()
_AI_URL_RE = re.compile(r"https?://[^\s\"'<>)\\]]+", re.I)


def ai_rescue_kline(api_key, model=None):
    """让 DeepSeek 提议候选K线接口URL，逐个实测验证，采用第一个通过者。
    返回 (ok, 提示消息)。绝不执行模型输出的代码，只做 GET 探测。"""
    import re as _re
    if not api_key:
        return False, "未配置DeepSeek Key，无法AI找源"
    prompt = (
        "我有一个A股工具，所有已知K线数据接口都失效了。"
        f"请给我最多5个【可以直接HTTP GET】获取A股 sz002241 日K线数据的"
        "候选接口完整URL（免费、无需key，返回JSON或CSV均可），"
        "一行一个URL，不要解释，不要markdown代码块，只输出URL列表。")
    try:
        txt = deepseek_chat(api_key, prompt, model=model, timeout=60,
                            session=_ai_session_id("kline-rescue"))
    except Exception as e:
        return False, f"AI调用失败: {e}"
    urls = []
    for u in _AI_URL_RE.findall(txt or ""):
        u = u.rstrip(".,;，。；")
        if u not in urls:
            urls.append(u)
    urls = urls[:5]
    if not urls:
        return False, "AI未给出可用URL"
    log.info("AI找源: 验证 %d 个候选", len(urls))
    for u in urls:
        if _probe_kline_url(u):
            _persist_kline_url(u)
            log.warning("K线源已采用AI提议: %s", u)
            return True, f"已采用AI提议源: {u}"
    return False, f"AI提议{len(urls)}个均未通过验证(已丢弃)"


def _maybe_ai_rescue():
    """全灭后触发AI找源确认弹窗（经App注册的钩子转到主线程）。
    30分钟限频；无钩子（CLI）或无Key时只在日志提示。"""
    global _AI_RESCUE_HOOK
    with _AI_RESCUE_LOCK:
        if time.time() - _AI_RESCUE_TS[0] < 1800:
            return False
        _AI_RESCUE_TS[0] = time.time()
    if _AI_RESCUE_HOOK is None:
        log.info("所有K线源失效；可运行 python stock_firstaid.py --ai 手动找源")
        return False
    try:
        _AI_RESCUE_HOOK()
    except Exception:
        log.exception("AI找源弹窗触发失败")
    return True


def _cached_quote_ref(full, date_str):
    """本地 quote_cache 的不复权参考价（同日收盘 / 次交易日 prev_close）。

    用于 `_sync_adjust` 无网兜底与 `get_daily` 缓存命中的缩放自检：
    - quote.time 日期 == 日K末根日期 → 直接用 price/prev_close；
    - quote 是次交易日（qd > rd 且 qd==今天）且日K末根就是上一交易日
      → 用 prev_close（=前收盘）；
    - 其余（老快照/隔多日）不作为参考，避免错配。"""
    try:
        _ts, q = _quote_cache_get(full)
    except Exception:
        return None
    if not isinstance(q, dict):
        return None
    t = str(q.get("time") or "")
    qd = t[:8]
    rd = str(date_str or "").replace("-", "")
    if not qd or not rd:
        return None
    if qd == rd:
        for k in ("price", "prev_close"):
            try:
                v = float(q.get(k) or 0)
            except (TypeError, ValueError):
                v = 0.0
            if v > 0:
                return v
        return None
    if qd > rd and qd == time.strftime("%Y%m%d"):
        try:
            if date_str == last_completed_td():
                v = float(q.get("prev_close") or 0)
                if v > 0:
                    return v
        except Exception:
            pass
    return None


def _adjust_display_bad(full, rows):
    """显示末价与本地快照参考价偏差>2% → adjust.k 残留/口径错位。

    典型：前复权源整段替换后 `_sync_adjust` 未刷新 k（周末/网络失败时
    旧值残留），导致 K 线末根显示价与真实价按固定比例偏离（如 62.48 vs
    117.64）。quote_cache 无同日参考价时不误判。"""
    if not rows:
        return False
    k = _get_adjust(full)
    if not k or k <= 0:
        return False
    ref = _cached_quote_ref(full, rows[-1]["date"])
    if not ref:
        return False
    close = rows[-1].get("close") or 0
    if close <= 0:
        return False
    try:
        return abs(close * k / ref - 1) > 0.02
    except (TypeError, ValueError, ZeroDivisionError):
        return False


def _display_rows(full, rows, tail=None):
    """把库内后复权(hfq)价格按 adjust 系数转成"乘法前复权"供展示/分析。

    收益率在两种口径下完全一致；仅价格水平不同。无 adjust 记录时原样返回。"""
    k = _get_adjust(full)
    if k and k > 0 and rows:
        rows = [{"date": r["date"], "open": r["open"] * k,
                 "high": r["high"] * k, "low": r["low"] * k,
                 "close": r["close"] * k, "vol": r["vol"]} for r in rows]
    return rows[-tail:] if (tail and len(rows) > tail) else rows


def _record_fail(full, reason):
    """写入负缓存（prefetch 按 TTL 跳过；反复失败 2 倍退避，上限 24h）。

    用于两类"拉不到更新"：网络失败、以及源侧停牌/退市导致末日不前进
    （2026-09-26：后者此前每小时都重拉一次，长停牌股每次几百根）。"""
    new_ttl = FAIL_TTL
    try:
        with db_conn() as conn:
            row = conn.execute("SELECT ts FROM failed WHERE code=?",
                               (full,)).fetchone()
        if row:
            prev_ttl = max(FAIL_TTL - (time.time() - row[0]), FAIL_TTL)
            new_ttl = min(prev_ttl * 2, 86400)
    except Exception:
        log.exception("负缓存退避计算失败(忽略)")
    with db_conn(commit=True) as conn:
        # 存 ts 使 ts+FAIL_TTL = now+new_ttl，无需改表结构
        conn.execute(
            "INSERT OR REPLACE INTO failed(code,ts,reason) VALUES(?,?,?)",
            (full, time.time() - (FAIL_TTL - new_ttl), str(reason)[:120]))


def get_daily(full: str, min_bars: int = 100, tail=None):
    """带缓存的日K：本地够新且无异常直接返回，否则增量爬一次并入库。
    加载缓存后校验每日涨跌幅是否超出该股允许的涨跌停范围，
    数据异常则删除本地缓存全量重新下载。
    有缓存数据的股票永远返回数据（即使过期），不抛异常。
    只有从未成功获取过的代码才会触发网络请求和负缓存。
    tail: 非空时只返回最近 tail 根（用于启动快速预览，走缓存秒开）。
    库内一律存后复权(hfq)；返回前按 adjust 缩放为乘法前复权显示。
    2026-09-26：缓存判定/拉取/来源写入 stock_fetch.log（见 flog）。
    v6.6.5：hk/us/fu/crypto 前缀走多市场链路（Yahoo，独立新鲜度/口径）。"""
    if _market_of(full) != "cn":
        return _get_daily_market(full, tail=tail)
    _fstat_inc("calls")
    today = time.strftime("%Y-%m-%d")
    # 指数用"收盘后才有今日"口径（自身是日历锚），个股用节假日安全口径
    fresh = _index_expected_td() if _is_index_code(full) \
        else last_completed_td()
    allow_today = _allow_today_bar()
    with db_conn() as conn:
        rows = _db_rows(conn, full)
        nrow = conn.execute("SELECT name FROM stocks WHERE code=?",
                            (full,)).fetchone()
    name = nrow[0] if nrow else ""
    bad_cache = bool(rows) and _bars_anomalous(rows, full, name)
    # v7.5.84：缩放自检——adjust.k 残留/口径错位时不走缓存命中，强制重拉
    #（Fuyao 首选；拉取失败再就地用 quote_cache 参考价修 k）。
    scale_bad = bool(rows) and _adjust_display_bad(full, rows)
    # 1) 有数据、够新且涨跌幅无异常 → 直接返回
    if (rows and rows[-1]["date"] >= fresh and not bad_cache
            and not scale_bad):
        _fstat_inc("hit")
        _fstat_log()
        return _display_rows(full, rows, tail)
    # 2) 有数据但过期或涨幅异常 → 拉远端（异常时清空全量替换）
    if rows:
        old_last = rows[-1]["date"]
        reason = ("异常" if bad_cache
                  else ("缩放错位(k残留)" if scale_bad
                        else f"过期(本地末日{old_last}<应有{fresh})"))
        _fstat_inc("anomaly" if bad_cache
                   else ("scale" if scale_bad else "stale"))
        t_pull = time.time()
        info = {}
        if _is_index_code(full):
            _INDEX_PULL_TS[0] = t_pull
        flog.info("拉取 %s 原因=%s 本地=%d根(末日%s)",
                  full, reason, len(rows), old_last)
        try:
            # v6.6.5 增量瘦身：本地已有≥120根且非异常缓存时先拉小窗
            # （120根，载荷约为全量的1/17），足够回补缺口并做基期漂移
            # 校验（≥5个重叠日）；首拉/异常缓存仍拉满 MAX_FETCH_BARS。
            small = (min(CFG.MAX_FETCH_BARS, 120)
                     if (not bad_cache and len(rows) >= 120)
                     else CFG.MAX_FETCH_BARS)
            attempts = ((small, CFG.MAX_FETCH_BARS)
                        if small < CFG.MAX_FETCH_BARS else (small,))
            for cnt in attempts:
                remote = [r for r in _fetch_remote_rows(
                    full, count=cnt, info=info)
                          if (r["date"] < today
                              or (allow_today and r["date"] == today))
                          and _bar_ok(r)]
                # 基期一致性校验：前复权序列每次分红整体重定基，增量合并会在
                # 缓存接缝处留下人造跳空。重叠日期收盘价偏差>0.5% → 全量替换。
                # v6.6.5 修复存量缺陷：旧逻辑命中偏差即 break，若分叉从重叠
                # 第一天就开始（口径级差异，如换源），checked 恒=1，
                # `rebase and checked>=5` 把确凿的口径不同误判成"重叠不足"
                # → 直接混写接缝。现扫完重叠区再判：bad≥1 且 checked≥5。
                rebase = False
                if rows and remote:
                    newmap = {r["date"]: r["close"] for r in remote}
                    checked = 0
                    bad = 0
                    for r in rows[-200:]:
                        c2 = newmap.get(r["date"])
                        if c2 and r["close"]:
                            checked += 1
                            if abs(c2 / r["close"] - 1) > 0.005:
                                bad += 1
                    rebase = bad > 0 and checked >= 5
                cover = (max(400, int(len(rows) * 0.9)) if bad_cache
                         else min(400, len(rows) // 2))
                if not (rebase and len(remote) < cover):
                    break
                # 基期漂移且小窗不足以整段重定基（cover 口径）→ 拉满全量
                # 重试一次，绝不把新旧基期混写在接缝处（v6.6.5）。
                flog.info("%s 基期漂移且小窗不足(%d<%d)，改拉全量%d根",
                          full, len(remote), cover, CFG.MAX_FETCH_BARS)
            # v7.5.84：远端末根比本地还旧（源落后/负缓存误判）时不覆盖，
            # 避免用更旧口径/更旧日期整段替换掉更新的本地数据。
            if remote and rows and remote[-1]["date"] < rows[-1]["date"]:
                flog.info("%s 远端末日%s<本地%s（源落后，不覆盖）",
                          full, remote[-1]["date"], rows[-1]["date"])
                remote = []
                rebase = False
            with db_conn(commit=True) as conn2:
                # 只有新数据足够长才允许全量替换，防止短源摧毁深历史。
                # bad_cache 存在误报（新股/停牌/ST历史）：必须覆盖90%才清空；
                # rebase（复权基期真变了）维持原「≥缓存一半」口径，保证口径统一。
                if (bad_cache or rebase) and len(remote) >= cover:
                    conn2.execute("DELETE FROM daily_bars WHERE code=?",
                                  (full,))
                if remote:
                    conn2.executemany(
                        "INSERT OR REPLACE INTO daily_bars"
                        "(code,date,open,high,low,close,vol) "
                        "VALUES(?,?,?,?,?,?,?)",
                        [(full, r["date"], r["open"], r["high"], r["low"],
                          r["close"], r["vol"]) for r in remote])
                # v7.5.84：整段替换可能不改变 COUNT/MAX(date)，`_db_rows`
                # 的签名缓存会继续返回替换前的旧序列（qfq 残留）→ k 被算成 1。
                # 显式失效，确保后续读到新写入的 hfq 序列。
                if bad_cache or rebase:
                    _ROWS_CACHE.pop(full, None)
            if rebase:
                log.info("%s 前复权基期漂移，已全量重定基", full)
            # 重新读取合并后的数据
            with db_conn() as conn3:
                rows = _db_rows(conn3, full)
            _sync_adjust(full, rows)
            # v7.5.84：同花顺源是完整前复权（锚定最新不复权价），k 恒为 1；
            # 显式落库，避免 `_sync_adjust` 网络失败时残留旧 hfq 系数。
            if (info.get("src") == "同花顺" and rows
                    and rows[-1].get("close", 0) > 0):
                _set_adjust(full, 1.0)
            _fstat_inc("pull_ok")
            _fstat_inc("pull_rows", len(remote))
            new_last = rows[-1]["date"] if rows else ""
            flog.info("入库 %s 源=%s 采用=%d根 合并后=%d根(末日%s) 耗时=%.0fms",
                      full, info.get("src") or "-", len(remote), len(rows),
                      new_last or "-", (time.time() - t_pull) * 1000)
            # 源侧也没更新（停牌/退市整理/新退市）：记负缓存，避免每小时重拉
            if (not _is_index_code(full) and new_last == old_last
                    and new_last < fresh):
                _record_fail(full, f"源无更新({old_last})")
                flog.info("无新数据 %s 末日=%s<应有%s（负缓存，预取将跳过）",
                          full, old_last, fresh)
        except Exception:
            _fstat_inc("pull_fail")
            log.warning("get_daily 增量拉取失败 %s，回退本地缓存",
                        full, exc_info=True)  # 网络失败就用旧缓存，不报错
            # v7.5.84：缩放错位且拉取失败时，用本地 quote_cache 参考价
            # 就地修 k（display 立即对齐真实价，下次拉取再还原后复权口径）。
            if scale_bad and not bad_cache and rows:
                try:
                    ref = _cached_quote_ref(full, rows[-1]["date"])
                    close = rows[-1].get("close") or 0
                    if ref and close > 0:
                        _set_adjust(full, ref / close)
                except Exception:
                    log.debug("缩放兜底修复失败 %s", full, exc_info=True)
        _fstat_log()
        return _display_rows(full, rows, tail)
    # 3) 无数据 → 检查负缓存
    _fstat_inc("empty")
    with db_conn() as conn:
        frow = conn.execute("SELECT ts, reason FROM failed WHERE code=?",
                            (full,)).fetchone()
        if frow and time.time() - frow[0] < FAIL_TTL:
            reason = (frow[1] or "网络失败") if len(frow) > 1 else "网络失败"
            _fstat_inc("neg")
            flog.info("跳过 %s 负缓存剩余%.0f分钟: %s", full,
                      (FAIL_TTL - (time.time() - frow[0])) / 60, reason)
            raise RuntimeError(f"{full} 近期拉取失败(负缓存中) [{reason}]")

    # 4) 从未获取过 → 网络请求
    t_pull = time.time()
    info = {}
    flog.info("拉取 %s 原因=无缓存", full)
    try:
        remote = _fetch_remote_rows(full, count=CFG.MAX_FETCH_BARS, info=info)
    except Exception as e:
        # 未上市/无数据识别：行情快照也拿不到有效价 → 静默记为未上市
        listed = True
        try:
            qq = fetch_quote_cached(full)
            listed = bool(qq and qq.get("price") and qq["price"] > 0)
        except Exception:
            listed = False
        if not listed:
            log.info("%s 未上市或无行情数据，跳过", full)
            with db_conn(commit=True) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO failed(code,ts,reason) "
                    "VALUES(?,?,?)",
                    (full, time.time(), "未上市或无数据"))
            raise RuntimeError(f"{full} 未上市或无行情数据")
        _fstat_inc("pull_fail")
        log.warning("get_daily 首次拉取失败 %s: %s", full, e)
        flog.warning("拉取失败 %s 原因=无缓存 源尝试=%s: %s", full,
                     info.get("tries") or "-", e)
        _record_fail(full, e)
        raise
    with db_conn(commit=True) as conn:
        conn.execute("DELETE FROM failed WHERE code=?", (full,))
        conn.executemany(
            "INSERT OR REPLACE INTO daily_bars"
            "(code,date,open,high,low,close,vol) VALUES(?,?,?,?,?,?,?)",
            [(full, r["date"], r["open"], r["high"], r["low"],
              r["close"], r["vol"]) for r in remote
             if (r["date"] < today or (_allow_today_bar()
                                       and r["date"] == today))
             and _bar_ok(r)])
        rows = [r for r in _db_rows(conn, full)]
    _sync_adjust(full, rows)
    # v7.5.84：同花顺源是完整前复权（锚定最新不复权价），k 恒为 1
    if (info.get("src") == "同花顺" and rows
            and rows[-1].get("close", 0) > 0):
        _set_adjust(full, 1.0)
    _fstat_inc("pull_ok")
    _fstat_inc("pull_rows", len(remote))
    flog.info("入库 %s 源=%s 远端=%d根 合并后=%d根(末日%s) 耗时=%.0fms",
              full, info.get("src") or "-", len(remote), len(rows),
              rows[-1]["date"] if rows else "-",
              (time.time() - t_pull) * 1000)
    _fstat_log()
    return _display_rows(full, rows, tail)


def prefetch(codes, workers=6, progress=None):
    """并发预取一批代码的日K入库（首次回填用）。"""
    # 先排除已知失败的代码（10分钟内不再重试），记录原因
    with db_conn() as conn:
        now = time.time()
        failed = {r[0] for r in
                  conn.execute("SELECT code FROM failed WHERE ts > ?",
                               (now - FAIL_TTL,)).fetchall()}
        fail_reasons = {}
        try:
            for r in conn.execute(
                    "SELECT code, reason FROM failed WHERE ts > ?",
                    (now - FAIL_TTL,)).fetchall():
                fail_reasons[r[0]] = r[1] or "网络失败"
        except Exception:
            log.exception("failed 表读取失败(忽略)")
    codes = [c for c in codes if c not in failed]
    if failed and progress:
        # 显示前3个失败原因，避免刷屏
        sample = [f"{c}({fail_reasons.get(c, '网络失败')})"
                  for c in list(failed)[:3]]
        progress(f"跳过{len(failed)}个近期失败代码: " + "; ".join(sample))
    done = [0]
    total = len(codes)
    if total == 0:
        flog.info("预取: 目标=0 全部跳过（负缓存%d）", len(failed))
        return
    flog.info("预取: 目标=%d 跳过负缓存=%d", total, len(failed))
    # 进度上报粒度：大批量约每5%报一次，小批量每只都报
    step = max(1, min(10, total // 20 or 1))

    def one(c):
        try:
            get_daily(c)
        except Exception:
            log.debug("prefetch 跳过 %s", c, exc_info=True)
        done[0] += 1
        if progress and (done[0] % step == 0 or done[0] == total):
            progress(f"缓存回填 {done[0]}/{total} "
                     f"({done[0] * 100 // total}%)")

    ex = _SHARED_EX                # 全局共享线程池，不再每次新建
    list(ex.map(one, codes))
    flog.info("预取完成: %d 只", total)


def stale_codes(limit=None, skip_bj=True, skip_delisted=True):
    """返回库内K线尚未更新到最新应有交易日（last_completed_td）的代码。

    只查 stocks/daily_bars（不联网），供后台主动预取挑选目标：
    收盘（15:05）后返回全市场，用于当日K线回补；盘中只返回缺昨日数据的。
    指数按"收盘后才有今日"口径判断，保证交易日历锚能推进又不空拉。
    skip_bj：排除北交所（与样本池/研究口径一致）；
    skip_delisted：已有数据但最后K线早于180天视为退市，不再重试。"""
    import datetime
    fresh = last_completed_td()
    fresh_idx = _index_expected_td()
    cutoff = _dstr(datetime.date.today() - datetime.timedelta(days=180))
    with db_conn() as conn:
        codes = [r[0] for r in conn.execute("SELECT code FROM stocks")]
        have = dict(conn.execute(
            "SELECT code, MAX(date) FROM daily_bars "
            "GROUP BY code").fetchall())
    out = []
    n_nodata = n_old = n_delisted = n_bj = 0
    for c in codes:
        if skip_bj and c.startswith("bj"):
            n_bj += 1
            continue
        d = have.get(c)
        fr = fresh_idx if _is_index_code(c) else fresh
        if d is None:                   # 无缓存：可能新股，值得拉
            n_nodata += 1
            out.append(c)
        elif d < fr:
            if skip_delisted and d < cutoff:
                n_delisted += 1
            else:
                n_old += 1
                out.append(c)
    flog.info("全库新鲜度扫描: 个股应有=%s 指数应有=%s 对象=%d 北交跳过=%d "
              "无缓存=%d 过期=%d 退市跳过=%d → 待回补=%d",
              fresh, fresh_idx, len(codes), n_bj, n_nodata, n_old,
              n_delisted, len(out))
    return out[:limit] if limit else out


# ================= 全市场深历史回填（集成版，原 backfill_full.py） =================
# 腾讯单次上限800根 → 两页翻取1600根(≥1000目标)；三域名轮换；
# 免费源有IP配额(东财批量~500只断连、腾讯每窗口~200请求501)：
# 501 全局暂停自愈 + 断点续传，数晚跑满全市场。CLI: --backfill

_BF_TX_HOSTS = [
    "https://ifzq.gtimg.cn/appstock/app/fqkline/get",
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
    "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get",
]
_BF_TX_I = [0]
_BF_PAUSE = [0.0, 0]            # [暂停截止时间, 连续限流次数]


def _bf_tx_fetch(full, end, count, fq="hfq"):
    """腾讯K线单页（fq=hfq/qfq/''）：三域名轮换，全部失败才抛（触发全局暂停）。

    不复权（fq=''）翻页必须带 end 参数与空复权位（v6.1.5 热修⑪）。"""
    if fq:
        param = (f"?param={full},day,,{end},{count},{fq}" if end
                 else f"?param={full},day,,,{count},{fq}")
    else:
        param = (f"?param={full},day,,{end},{count}," if end
                 else f"?param={full},day,,,{count},")
    last = None
    for k in range(len(_BF_TX_HOSTS)):
        u = _BF_TX_HOSTS[(_BF_TX_I[0] + k) % len(_BF_TX_HOSTS)]
        try:
            txt = _http_get(u + param, decode="utf-8", retries=1, timeout=8)
            _BF_TX_I[0] = (_BF_TX_I[0] + k + 1) % len(_BF_TX_HOSTS)
            d = (json.loads(txt).get("data") or {}).get(full) or {}
            key = {"hfq": "hfqday", "qfq": "qfqday"}.get(fq, "day")
            bars = d.get(key) or d.get("day") or []
            out = []
            for b in bars:
                try:
                    if float(b[2]) <= 0:
                        continue
                    out.append({"date": b[0], "open": float(b[1]),
                                "close": float(b[2]), "high": float(b[3]),
                                "low": float(b[4]), "vol": float(b[5])})
                except (ValueError, IndexError):
                    continue
            return out
        except Exception as e:
            last = e
    raise last


def _bf_tx_pages(full, page=800, target=None, fq="hfq", max_pages=7):
    """腾讯深历史按需翻页（fq='' 不复权 / 'hfq' / 'qfq'）。

    v7.1.1：max_pages 6→7（目标≥2005 年起回填：2005-01~今约 5300 个
    交易日，6 页=4800 根只到 2006 年底；7 页=5600 根覆盖 2005 年并
    略有富余，翻页在源侧无更早数据时自动停）。"""
    import datetime
    target = target or max(CFG.MAX_FETCH_BARS, page * 2)
    rows = _bf_tx_fetch(full, "", page, fq)
    pages = 1
    have = {r["date"] for r in rows}
    while (rows and len(rows) < target and pages < max_pages
           and len(rows) >= page - 10):
        d0 = datetime.date.fromisoformat(rows[0]["date"])
        end = (d0 - datetime.timedelta(days=1)).isoformat()
        try:
            older = _bf_tx_fetch(full, end, page, fq)
        except Exception:
            break                               # 更早一页失败就保留已有
        new = [r for r in older if r["date"] not in have]
        if not new:
            break                               # 源侧已无更早数据
        rows = new + rows
        have.update(r["date"] for r in new)
        pages += 1
    return rows


def _to_hfq_mul(full, raw, page=800, target=None):
    """不复权 rows → 真乘法后复权。

    有新浪因子（个股）→ raw×因子；ETF/LOF 无有效因子 → 腾讯 qfq（日收益
    同样保真）；指数/无除权事件个股 → 不复权即后复权。因子不可得时抛异常，
    调用方保留原数据，绝不回写腾讯 hfq 仿射口径（v6.1.5 热修⑪）。"""
    factors = _sina_hfq_factors(full)
    if any(abs(f - 1.0) > 1e-9 for _, f in factors):
        return _apply_hfq_factors(raw, factors)
    if _is_etf(full):
        q = _bf_tx_pages(full, page=page, target=target, fq="qfq")
        return q or raw
    return raw


def _bf_hint_set(full, raw):
    """记录不复权尾部（date→close）供 _sync_adjust 配对显示缩放 K；
    同时末价直接取自本批数据——省掉 _raw_last_price 的逐股网络请求
    （v6.2.3；v6.6.5 抽成函数供腾讯/同花顺两路复用）。"""
    _BF_RAW_HINT[full] = {r.get("date"): r.get("close")
                          for r in raw[-12:]
                          if r.get("date") and r.get("close")}
    if len(_BF_RAW_HINT) > 1000:      # 非常规路径未消费时防无限增长
        for _k in list(_BF_RAW_HINT)[:200]:
            _BF_RAW_HINT.pop(_k, None)
    return raw[-1].get("close")


def _bf_fetch_one(full, page=800, target=None):
    """单只深历史回填：通达信直连 → 腾讯不复权翻页 → 同花顺 → 东财。

    target: 目标根数（默认 max(CFG.MAX_FETCH_BARS, 2页)）。
    口径（v6.1.5 热修⑪）：主源一律取**不复权** × 新浪因子=真乘法后复权，
    绝不回写腾讯 hfq 仿射口径。
    v6.6.5：腾讯整域 501/断连或浅返回(<300根)时，改走同花顺深历史
    （完整前复权口径原样使用，与库内口径不同时由上层重叠偏差检测
    **整只**替换，绝不逐条混写），回填不再随腾讯单点故障中断。
    v7.2.0：通达信 7709 新帧提到首位——单只 8 个请求就拿回 2003 年起
    全历史（腾讯需 7 页且常被限流），且是唯一能给出 ETF 折算因子的源。"""
    target = target or max(CFG.MAX_FETCH_BARS, page * 2)
    raw_last = None
    # 主源0：通达信（不复权全历史 × 复权因子）
    try:
        raw, _exhausted = _tdx_bars_raw(full, count=target)
        if raw:
            raw_last = _bf_hint_set(full, raw)
            rows0 = _tdx_adjust(full, raw)
            if len(rows0) >= 20:
                return rows0, raw_last
    except Exception:
        pass          # 通达信整体不可用：退回腾讯/同花顺/东财
    try:
        raw = _bf_tx_pages(full, page=page, target=target, fq="")
    except Exception:
        raw = []
    if raw:
        raw_last = _bf_hint_set(full, raw)
        try:
            rows1 = _to_hfq_mul(full, raw, page=page, target=target)
            if len(rows1) >= 300:
                return rows1, raw_last
        except Exception:
            pass          # 新浪因子不可得：保住本地数据，转兜底源
    # 兜底A：同花顺深历史（last+按年，完整前复权口径原样使用——与库内
    # 腾讯口径不同时由 backfill 的重叠偏差检测整只替换，绝不逐条混写）
    try:
        rows2 = _fetch_ths_raw(full, count=max(target, 800))
        if len(rows2) >= 300:
            _bf_hint_set(full, rows2)
            return rows2, rows2[-1].get("close")
    except Exception:
        pass
    # 兜底B：东财（v7.1.4：不用 fqt=2——实测分段仿射、日收益被逐股
    # 缩放；ETF 用 fqt=1 前复权直存，个股用不复权 × 新浪因子真后复权）
    try:
        if _is_etf(full):
            rows = _fetch_eastmoney(full, count=max(target, 800), fqt=1)
        else:
            _raw = _fetch_eastmoney(full, count=max(target, 800), fqt=0)
            rows = _to_hfq_mul(full, _raw, page=page, target=target)
        if len(rows) >= 300:
            return rows, raw_last
    except Exception:
        pass
    raise RuntimeError("腾讯/同花顺/东财均无有效数据")


def backfill_full_market(progress=None, force=False, limit=0,
                         workers=6, throttle=0.45, min_bars=None):
    """全市场日K批量回填（≥min_bars根，断点续传）。返回统计dict。

    min_bars 缺省 = max(950, CFG.MAX_FETCH_BARS)：设置页「最大拉取样本量」调到
    2000 时，回填会自动翻到 3 页（≈2400 根上限）直到 2000 根目标。"""
    min_bars = min_bars or max(950, CFG.MAX_FETCH_BARS)
    global _MIN_INTERVAL
    old_iv = _MIN_INTERVAL
    _MIN_INTERVAL = throttle
    try:
        today = time.strftime("%Y-%m-%d")
        import datetime
        fresh = (datetime.date.today()
                 - datetime.timedelta(days=6)).isoformat()
        with db_conn() as conn:
            codes = [r[0] for r in conn.execute(
                "SELECT code FROM stocks WHERE code NOT LIKE 'bj%' "
                "ORDER BY code").fetchall()]
            if not codes:
                refresh_all_codes(progress=progress)
                with db_conn() as conn:
                    codes = [r[0] for r in conn.execute(
                        "SELECT code FROM stocks WHERE code NOT LIKE 'bj%' "
                        "ORDER BY code").fetchall()]
        if limit:
            codes = codes[:limit]
        have = {}
        if not force:
            with db_conn() as conn:
                for c, n, d in conn.execute(
                        "SELECT code, COUNT(*), MAX(date) FROM daily_bars "
                        "GROUP BY code"):
                    have[c] = (n, d or "")
        todo = [c for c in codes
                if not (have.get(c, (0, ""))[0] >= min_bars
                        and have.get(c, (0, ""))[1] >= fresh)]
        stat = {"total": len(codes), "todo": len(todo), "ok": 0,
                "fail": 0, "codes": len(have)}
        if not todo:
            if progress:
                progress(f"回填：全市场已达标，无需继续")
            return stat
        if progress:
            progress(f"回填：待处理 {len(todo)}/{len(codes)} 只")
        t0 = time.time()
        done_n = [0]

        def work(c):
            if time.time() < _BF_PAUSE[0]:
                time.sleep(_BF_PAUSE[0] - time.time())
            try:
                fetched, raw_last = _bf_fetch_one(c, target=min_bars)
                rows = [r for r in fetched
                        if (r["date"] < today
                            or (_allow_today_bar() and r["date"] == today))
                        and _bar_ok(r)]
                if not rows:
                    raise RuntimeError("过滤后无有效数据")
                # 基期一致性：与库内重叠收盘偏差>0.5% 说明旧数据是别的
                # 复权口径（或旧口径污染），此时不能逐条 upsert，须整只替换
                with db_conn() as conn:
                    old = conn.execute(
                        "SELECT date, close FROM daily_bars WHERE code=? "
                        "ORDER BY date", (c,)).fetchall()
                newmap = {r["date"]: r["close"] for r in rows}
                # v6.6.5 修复存量缺陷：旧逻辑命中偏差即 break，口径级差异
                # （重叠第一天就分叉，如换源）时 checked<5 被 mis判为"重叠
                # 不足" → 逐条混写。现扫完再判（与 get_daily 同口径）。
                mismatch, checked, bad = False, 0, 0
                for d, cl in old[-200:]:
                    c2 = newmap.get(d)
                    if c2 and cl:
                        checked += 1
                        if abs(c2 / cl - 1) > 0.005:
                            bad += 1
                if checked < 5:
                    bad = 0
                mismatch = bad > 0
                if mismatch:
                    full = []
                    try:
                        # v7.2.0：改用同口径多源整只重拉（原为东财 fqt=2，
                        # 属加法仿射口径，会把整只写成失真收益）
                        full, _rl = _bf_fetch_one(c, target=8000)
                    except Exception:
                        full = []
                    if len(full) >= 200 and len(full) >= min(len(old), 400):
                        conn_rows = [r for r in full if r["date"] < today
                                     and _bar_ok(r)]
                        with db_conn(commit=True) as conn:
                            conn.execute(
                                "DELETE FROM daily_bars WHERE code=?", (c,))
                            conn.executemany(
                                "INSERT OR REPLACE INTO daily_bars"
                                "(code,date,open,high,low,close,vol) "
                                "VALUES(?,?,?,?,?,?,?)",
                                [(c, r["date"], r["open"], r["high"],
                                  r["low"], r["close"], r["vol"])
                                 for r in conn_rows])
                        stat["replaced"] = stat.get("replaced", 0) + 1
                    elif len(old) <= len(rows):
                        with db_conn(commit=True) as conn:
                            conn.execute(
                                "DELETE FROM daily_bars WHERE code=?", (c,))
                            conn.executemany(
                                "INSERT OR REPLACE INTO daily_bars"
                                "(code,date,open,high,low,close,vol) "
                                "VALUES(?,?,?,?,?,?,?)",
                                [(c, r["date"], r["open"], r["high"],
                                  r["low"], r["close"], r["vol"])
                                 for r in rows])
                        stat["replaced"] = stat.get("replaced", 0) + 1
                    else:
                        stat["need_migrate"] = stat.get("need_migrate", 0) + 1
                else:
                    with db_conn(commit=True) as conn:
                        conn.executemany(
                            "INSERT OR REPLACE INTO daily_bars"
                            "(code,date,open,high,low,close,vol) "
                            "VALUES(?,?,?,?,?,?,?)",
                            [(c, r["date"], r["open"], r["high"], r["low"],
                              r["close"], r["vol"]) for r in rows])
                if raw_last and rows[-1]["close"] > 0:
                    _set_adjust(c, raw_last / rows[-1]["close"])
                _BF_PAUSE[1] = 0
                stat["ok"] += 1
            except Exception as e:
                msg = str(e)
                if "501" in msg or "429" in msg or "503" in msg:
                    _BF_PAUSE[1] = min(_BF_PAUSE[1] + 1, 4)
                    wait = 120 if _BF_PAUSE[1] < 3 else 300
                    _BF_PAUSE[0] = max(_BF_PAUSE[0], time.time() + wait)
                stat["fail"] += 1
            done_n[0] += 1
            if progress and (done_n[0] % 20 == 0
                             or done_n[0] == len(todo)):
                el = time.time() - t0
                eta = el / done_n[0] * (len(todo) - done_n[0])
                progress(f"全市场回填 {done_n[0]}/{len(todo)} "
                         f"({done_n[0] * 100 // len(todo)}%) "
                         f"成功{stat['ok']} 失败{stat['fail']} "
                         f"ETA {eta / 60:.0f}分")

        from concurrent.futures import ThreadPoolExecutor as _TPE
        with _TPE(max_workers=workers) as ex2:
            list(ex2.map(work, todo))
        if progress:
            progress(f"回填完成：成功{stat['ok']} 失败{stat['fail']}"
                     f"（失败的下次运行自动续传）")
        return stat
    finally:
        _MIN_INTERVAL = old_iv


# ================= 数据清洗（集成版；独立版见 data_clean.py） =================

def _clean_bar_valid(r):
    """单根bar结构校验（只查硬错误，不查影线比例——低价股分值效应会误杀）。"""
    o, h, l, c = r[1], r[2], r[3], r[4]
    if None in (o, h, l, c) or min(x for x in (o, h, l, c)) <= 0:
        return False
    if h < l or h < max(o, c) or l > min(o, c):
        return False
    return True


def clean_daily_db(fix=True, progress=None):
    """扫描并（可选）修复全库日K：结构异常/涨跌幅越界(除权残留)/
    停牌缺口/退市/价格粘性。返回统计dict。与 data_clean.py 同规则。"""
    import datetime as _dt
    _today = _dt.date.today()
    stats = {"codes": 0, "bad_bars": 0, "refetch": 0, "suspend": 0,
             "delisted": 0, "stale": 0, "deleted": 0, "refetched": 0}
    issues = {}
    with db_conn(commit=bool(fix)) as conn:
        names = {r[0]: (r[1] or "") for r in
                 conn.execute("SELECT code, name FROM stocks").fetchall()}
        if fix:
            conn.execute("CREATE TABLE IF NOT EXISTS delisted("
                         "code TEXT PRIMARY KEY, last_date TEXT, ts REAL)")
        rows = conn.execute(
            "SELECT code,date,open,high,low,close,vol FROM daily_bars "
            "ORDER BY code,date").fetchall()
        by = {}
        for c, d, o, h, l, cl, v in rows:
            by.setdefault(c, []).append((d, o, h, l, cl, v or 0.0))
        stats["codes"] = len(by)
        for ci, (c, bars) in enumerate(by.items()):
            if progress and ci % 300 == 0:
                progress(f"清洗扫描 {ci}/{len(by)}")
            n = len(bars)
            name = names.get(c, "")
            bad = [b for b in bars if not _clean_bar_valid(b)]
            if bad:
                issues.setdefault(c, []).append("bad")
                stats["bad_bars"] += len(bad)
            # 涨跌幅越界：统一走 _bars_anomalous（新股前10根/停牌复牌/指数/
            # 退市整理/ST现名回溯/ETF折算全豁免），不再裸比涨跌停——旧规则
            # 会把科创板ETF 20%涨跌与新股首日误判为坏数据（v6.1.5 热修⑪）
            viol = _bars_anomalous(
                [{"date": b[0], "close": b[4]} for b in bars], c, name)
            if viol:
                issues.setdefault(c, []).append("refetch")
                stats["refetch"] += 1
            d1 = bars[-1][0]
            try:
                age = (_today - _dt.datetime.strptime(
                    d1, "%Y-%m-%d").date()).days
            except ValueError:
                age = 0
            if age > 180:
                issues.setdefault(c, []).append(f"delisted:{d1}")
                stats["delisted"] += 1
            elif (bars[-1][4] is not None and bars[-1][4] < 0.5
                  and not _is_etf(c) and "退" not in name
                  and not c.startswith(("sh000", "sz399"))):
                # 低价基金/退市整理股是真实价格；只对非ETF活跃股怀疑失真
                issues.setdefault(c, []).append("refetch")
                stats["refetch"] += 1
                stats["low_price"] = stats.get("low_price", 0) + 1
            gaps = 0
            for a, b in zip(bars, bars[1:]):
                try:
                    da = _dt.datetime.strptime(a[0], "%Y-%m-%d").date()
                    db2 = _dt.datetime.strptime(b[0], "%Y-%m-%d").date()
                    if (db2 - da).days > 20:
                        gaps += 1
                except ValueError:
                    continue
            if gaps:
                stats["suspend"] += 1
            run = 1
            for a, b in zip(bars, bars[1:]):
                run = run + 1 if a[4] == b[4] and a[4] else 1
                if run >= 20:
                    issues.setdefault(c, []).append("stale")
                    stats["stale"] += 1
                    break
        if fix:
            for c, kinds in issues.items():
                kinds_set = set(kinds)
                if "bad" in kinds_set:
                    bars = conn.execute(
                        "SELECT date,open,high,low,close FROM daily_bars "
                        "WHERE code=? ORDER BY date", (c,)).fetchall()
                    dels = [(c, b[0]) for b in bars
                            if not _clean_bar_valid(b)]
                    if dels:
                        conn.executemany(
                            "DELETE FROM daily_bars WHERE code=? AND date=?",
                            dels)
                        stats["deleted"] += len(dels)
                if ("refetch" in kinds_set or "stale" in kinds_set) \
                        and not c.startswith("bj"):
                    try:
                        old_n, old_first, old_last = conn.execute(
                            "SELECT COUNT(*), MIN(date), MAX(date) "
                            "FROM daily_bars WHERE code=?", (c,)).fetchone()
                        # 迁移深度不缩水（v6.1.5 热修⑪）：旧版按设置（默认
                        # 1600根）重拉会把 2400 根长历史截断
                        fresh, raw_last = _bf_fetch_one(
                            c, target=max(old_n or 0, 2400))
                        fd = [r for r in fresh
                              if r["date"] < time.strftime("%Y-%m-%d")]
                        ok = len(fd) >= 200
                        if old_n:
                            if (old_first and fd
                                    and fd[0]["date"] > old_first
                                    and len(fd) <= old_n):
                                ok = False     # 首根变晚且没更长 → 丢头
                            if (old_last and fd
                                    and fd[-1]["date"] < old_last):
                                ok = False     # 末根变旧 → 丢新
                        if ok:
                            conn.execute(
                                "DELETE FROM daily_bars WHERE code=?", (c,))
                            conn.executemany(
                                "INSERT OR REPLACE INTO daily_bars"
                                "(code,date,open,high,low,close,vol) "
                                "VALUES(?,?,?,?,?,?,?)",
                                [(c, r["date"], r["open"], r["high"],
                                  r["low"], r["close"], r["vol"])
                                 for r in fd])
                            if raw_last and fd[-1]["close"] > 0:
                                _set_adjust(c, raw_last / fd[-1]["close"])
                            stats["refetched"] += 1
                        else:
                            stats["kept"] = stats.get("kept", 0) + 1
                    except Exception:
                        pass            # 源不可用时保留原数据，下次再修
                dl = next((k.split(":", 1)[1] for k in kinds
                           if k.startswith("delisted:")), None)
                if dl:
                    conn.execute(
                        "INSERT OR REPLACE INTO delisted VALUES(?,?,?)",
                        (c, dl, time.time()))
    return stats


# ================= 全市场代码表 / 分层 =================

def stocks_age() -> float:
    with db_conn() as conn:
        ts = _get_meta(conn, "stocks_updated")
        if not ts:
            return 1e18
        try:
            return time.time() - float(ts)
        except ValueError:
            return 1e18


def refresh_all_codes(progress=None, force=False):
    """拉取全A代码表（代码/名称/总市值/东财行业/换手率/动态PE/PB，v6.2.4），
    按市值三分位分层。force=True 忽略新鲜度强制刷新（新列补数据用）。"""
    with REFRESH_LOCK:
        if stocks_age() < STOCKS_TTL and not force:
            if progress:
                progress("代码表仍新鲜，跳过")
            return False
        # 不含北交所(m:0+t:81)，腾讯K线不支持且用户不需要
        fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
        hosts = ("https://push2delay.eastmoney.com",
                 "https://push2.eastmoney.com",
                 "http://push2.eastmoney.com")
        items = []
        pn = 1
        while pn <= 90:
            u = (f"{hosts[(pn - 1) % len(hosts)]}/api/qt/clist/get"
                 f"?pn={pn}&pz=100&po=1&np=1&fltt=2&invariant=0"
                 f"&fields=f12,f14,f8,f9,f20,f23,f100&fs={fs}&ut={UT}")
            got = False
            for host in hosts:
                uu = u.replace(u.split("/api/")[0], host)
                try:
                    data = json.loads(_http_get(
                        uu, retries=3, timeout=20,
                        headers={"Referer":
                                 "https://quote.eastmoney.com/"})
                    ).get("data") or {}
                    got = True
                    break
                except Exception:
                    time.sleep(1.5)
            if not got:
                if len(items) >= 500 or pn > 1:
                    break           # 已拿到足够数据，容忍个别页失败
                raise RuntimeError("代码表首页拉取失败")
            diff = data.get("diff") or {}
            batch = list(diff.values()) if isinstance(diff, dict) else diff
            if not batch:
                break
            for it in batch:
                code, name = it.get("f12"), it.get("f14")
                cap = it.get("f20")
                ind = it.get("f100")
                if not code or len(code) != 6 or not isinstance(cap, (int, float)):
                    continue
                if code.startswith(("4", "8", "92")):
                    full = "bj" + code
                elif code[0] in "69" or code[:2] in ("51", "56", "58"):
                    full = "sh" + code
                else:
                    full = "sz" + code

                def _fv(x):     # v6.2.4：换手率/动态PE/PB（缺失为 "-" → None）
                    return float(x) if isinstance(x, (int, float)) else None

                items.append((full, name or "",
                              ind if isinstance(ind, str) else None,
                              float(cap), _fv(it.get("f8")),
                              _fv(it.get("f9")), _fv(it.get("f23"))))
            if progress:
                progress(f"代码表 {len(items)} 只 (第{pn}页)")
            pn += 1
            time.sleep(0.6)
        if len(items) < 500:
            raise RuntimeError(f"代码表异常: 仅{len(items)}只")

        # 市值三分位分层
        caps = sorted(it[3] for it in items)
        q1, q2 = caps[len(caps) // 3], caps[2 * len(caps) // 3]

        def tier_of(cap):
            if cap >= q2:
                return TIERS[0]
            if cap >= q1:
                return TIERS[1]
            return TIERS[2]

        today = time.strftime("%Y-%m-%d")
        with db_conn() as conn:
            _cur_a = conn.execute(
                "select count(*) from stocks where substr(code,3,2) "
                "not in ('51','56','58','15','16','18')").fetchone()[0] or 0
        # v6.6.4：免费源常在翻页中途断流；残缺列表（如只拿到三千多只）若
        # 直接 DELETE+INSERT 会把全市场代码表截断，后续增量只更新残表。
        # 仅在拿到足够完整的列表时全量替换，否则合并保留旧行并下次重试。
        _full = len(items) >= 5000 and len(items) >= int(_cur_a * 0.9)
        if not _full:
            log.warning("代码表仅拉到 %d 只（现有A股 %d），保留旧表并合并",
                        len(items), _cur_a)
        with db_conn(commit=True) as conn:
            # 只清 A 股行，保留 ETF/LOF 行（v6.1.2：ETF 宇宙独立维护）
            if _full:
                conn.execute(
                    "DELETE FROM stocks WHERE substr(code,3,2) "
                    "NOT IN ('51','56','58','15','16','18')")
            conn.executemany(
                "INSERT OR REPLACE INTO stocks"
                "(code,name,industry,mktcap,tier,updated,turnover,pe,pb) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                [(c, n, i, cap, tier_of(cap), today, tu, pe, pb)
                 for c, n, i, cap, tu, pe, pb in items])
            if _full:
                _set_meta(conn, "stocks_updated", repr(time.time()))
        if progress:
            progress(f"代码表完成: {len(items)}只, 分界 "
                     f"{q1/1e8:.0f}/{q2/1e8:.0f}亿")
        # v6.2.4：估值快照补缺（EM 已带 f8/f9/f23；push2 故障或字段缺失时
        # 由腾讯行情通道兜底补 换手率/动态PE/PB）
        try:
            refresh_valuation_tx(progress=progress, only_missing=True)
        except Exception:
            log.exception("估值快照补缺失败(忽略)")
        return True


def ensure_codes(progress=None) -> None:
    """代码表过期则自动刷新。"""
    if stocks_age() >= STOCKS_TTL:
        try:
            refresh_all_codes(progress)
        except Exception:
            log.exception("ensure_codes 刷新失败")
            if stocks_age() >= STOCKS_TTL * 4:
                raise           # 完全没有可用代码表时才向上抛


# ---- ETF 宇宙（v6.1.2）：东财 ETF 代码表 + 历史回填 ----

ETF_BOARD_FS = "b:MK0021,b:MK0022,b:MK0023,b:MK0024"   # 沪深 ETF/LOF 板块
_MMF_KW = ("货币", "快线", "快钱", "添益", "日利", "现金", "理财", "短融")
_MMF_PRE = ("5116", "5117", "5118", "5119", "159001", "159003", "159005")


def _is_money_etf(code, name=""):
    """货币/现金类（场内货基）：价格近乎不动、会污染低波因子，必须剔除。"""
    if any(k in (name or "") for k in _MMF_KW):
        return True
    return any(code.startswith(p) for p in _MMF_PRE)


def _refresh_etf_codes_sina(progress=None, exclude_mmf=True):
    """新浪 ETF/LOF 代码表兜底（东财整域故障时）：node=etf_hq_fund/lof_hq_fund。

    新浪 mktcap 单位为万元，×1e4 转成元，与东财 f20 口径一致。"""
    import re
    items = []
    for node in ("etf_hq_fund", "lof_hq_fund"):
        for page in range(1, 31):
            u = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/"
                 "json_v2.php/Market_Center.getHQNodeData"
                 f"?page={page}&num=100&sort=symbol&asc=1&node={node}")
            try:
                txt = _http_get(
                    u, retries=2, timeout=15, decode="gbk",
                    headers={"Referer": "https://finance.sina.com.cn/"},
                    src_name="新浪ETF表")
            except Exception as e:
                log.debug("新浪ETF表 %s 第%d页失败: %s", node, page, e)
                break
            try:
                batch = json.loads(re.sub(r'(?<=[{,])(\w+):', r'"\1":', txt)
                                   or "[]")
            except Exception:
                log.debug("新浪ETF表 %s 第%d页解析失败", node, page)
                break
            if not batch:
                break
            for it in batch:
                full = (it.get("symbol") or "").lower()
                name = it.get("name") or ""
                if len(full) != 8 or not _is_etf(full):
                    continue
                if exclude_mmf and _is_money_etf(full, name):
                    continue
                cap = it.get("mktcap")
                items.append((full, name,
                              float(cap) * 1e4
                              if isinstance(cap, (int, float)) else None))
            if progress and page % 3 == 0:
                progress(f"新浪ETF表 {len(items)} 只 ({node} 第{page}页)")
            if len(batch) < 100:
                break
            time.sleep(0.3)
    if not items:
        raise RuntimeError("新浪 ETF 代码表拉取失败")
    uniq = {}
    for full, name, cap in items:
        uniq[full] = (full, name, "ETF", cap, None, time.strftime("%Y-%m-%d"))
    with db_conn(commit=True) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO stocks(code,name,industry,mktcap,tier,updated) "
            "VALUES(?,?,?,?,?,?)", list(uniq.values()))
    if progress:
        progress(f"ETF 代码表完成(新浪): {len(uniq)} 只（已排除货币类）")
    return len(uniq)


def _refresh_etf_codes_em(progress=None, exclude_mmf=True):
    """东财 ETF/LOF 代码表（主源）。返回写入条数。"""
    hosts = ("https://push2delay.eastmoney.com", "https://push2.eastmoney.com",
             "http://push2.eastmoney.com")
    UT = "fa5fd1943c7b386f172d6893dbfba10b"
    items, pn, total = [], 1, None
    while pn <= 25:
        got, data = False, {}
        for host in hosts:
            u = (f"{host}/api/qt/clist/get?pn={pn}&pz=100&po=1&np=1"
                 f"&fltt=2&invt=2&fields=f12,f13,f14,f20&fs={ETF_BOARD_FS}"
                 f"&ut={UT}")
            try:
                data = json.loads(_http_get(
                    u, retries=2, timeout=20,
                    headers={"Referer": "https://quote.eastmoney.com/"}
                )).get("data") or {}
                got = True
                break
            except Exception:
                time.sleep(1.0)
        if not got:
            break
        if total is None:
            total = data.get("total")
            log.info("ETF 代码表 total=%s", total)
        diff = data.get("diff") or {}
        batch = list(diff.values()) if isinstance(diff, dict) else diff
        if not batch:
            break
        for it in batch:
            code, name = it.get("f12"), it.get("f14") or ""
            if not code or len(code) != 6:
                continue
            full = ("sh" if code[0] == "5" else "sz") + code
            if not _is_etf(full):
                continue
            if exclude_mmf and _is_money_etf(full, name):
                continue
            cap = it.get("f20")
            items.append((full, name, float(cap) if isinstance(cap, (int, float))
                          else None))
        if progress and pn % 3 == 0:
            progress(f"ETF 代码表 {len(items)} 只 (第{pn}页)")
        pn += 1
        time.sleep(0.4)
    if not items:
        raise RuntimeError("ETF 代码表拉取失败")

    # 去重（同代码只留一条）
    uniq = {}
    for full, name, cap in items:
        uniq[full] = (full, name, "ETF", cap, None, time.strftime("%Y-%m-%d"))
    with db_conn(commit=True) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO stocks(code,name,industry,mktcap,tier,updated) "
            "VALUES(?,?,?,?,?,?)", list(uniq.values()))
    if progress:
        progress(f"ETF 代码表完成: {len(uniq)} 只（已排除货币类）")
    return len(uniq)


def refresh_etf_codes(progress=None, exclude_mmf=True):
    """拉取 ETF/LOF 代码表写入 stocks（industry='ETF'），保留原有 A 股行。

    主源东财，整域故障（连接重置/超时）时自动改走新浪 ETF/LOF 列表兜底。"""
    try:
        return _refresh_etf_codes_em(progress, exclude_mmf)
    except Exception as e:
        log.warning("东财 ETF 代码表失败，改走新浪: %s", e)
    if progress:
        progress("东财 ETF 代码表不可用，改用新浪 ...")
    return _refresh_etf_codes_sina(progress, exclude_mmf)


def backfill_etf_history(codes=None, progress=None, workers=6,
                         min_rows=200, only_stale=True):
    """回填 ETF 日K（hfg 口径，与主库一致）。返回统计 dict。

    codes 为空时取 stocks 表内 industry='ETF' 的全部代码。"""
    if codes is None:
        with db_conn() as conn:
            codes = [c for (c,) in conn.execute(
                "select code from stocks where industry='ETF' order by code")]
    codes = list(codes)
    if not codes:
        return {"total": 0, "ok": 0, "skip": 0, "fail": 0, "bar_ok": 0}
    have = {}
    with db_conn() as conn:
        for c, n, mx in conn.execute(
                "select code,count(*),max(date) from daily_bars "
                "group by code"):
            have[c] = (n, mx)
    fresh = last_completed_td()
    todo = []
    for c in codes:
        n, mx = have.get(c, (0, ""))
        if only_stale and n >= 1000 and mx >= fresh:
            continue
        todo.append(c)
    stat = {"total": len(codes), "todo": len(todo), "ok": 0, "fail": 0,
            "bar_ok": 0, "fail_list": []}
    if not todo:
        stat["bar_ok"] = sum(1 for c in codes if have.get(c, (0,))[0] >= min_rows)
        return stat
    lock = threading.Lock()
    done = [0]

    def work(code):
        try:
            rows = _fetch_remote_rows(code, count=CFG.MAX_FETCH_BARS)
            if not rows:
                raise RuntimeError("空数据")
            data = [r for r in rows if _bar_ok(r)]
            if len(data) < min_rows:
                raise RuntimeError(f"有效数据仅{len(data)}根")
            with db_conn(commit=True) as conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO daily_bars"
                    "(code,date,open,high,low,close,vol) VALUES(?,?,?,?,?,?,?)",
                    [(code, r["date"], r["open"], r["high"], r["low"],
                      r["close"], r["vol"]) for r in data])
            with db_conn() as conn:
                allrows = _db_rows(conn, code)
            try:
                _sync_adjust(code, allrows)
            except Exception:
                log.debug("ETF adjust 同步失败 %s", code, exc_info=True)
            return code, len(data), None
        except Exception as e:
            return code, 0, str(e)[:80]

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(work, c) for c in todo]
        for fut in as_completed(futs):
            code, n, err = fut.result()
            with lock:
                done[0] += 1
                if err:
                    stat["fail"] += 1
                    stat["fail_list"].append((code, err))
                else:
                    stat["ok"] += 1
                    if n >= min_rows:
                        stat["bar_ok"] += 1
                if progress and done[0] % 50 == 0:
                    progress(f"ETF 回填 {done[0]}/{len(todo)}"
                             f"（成功{stat['ok']} 失败{stat['fail']}）")
    return stat


# ---- ETF/LOF 成分股（2026-11-05）：东财 F10 基金持仓 ----
# 数据源：fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc
# 返回最新报告期前 N 大股票持仓（代码/名称/权重/持股数/市值）。
# 内存 6h + SQLite meta 24h 缓存；网络失败降级旧缓存。
_ETF_HOLD_CACHE = {}
_ETF_HOLD_LOCK = threading.Lock()
_ETF_HOLD_TTL = 6 * 3600
_ETF_HOLD_DB_TTL = 24 * 3600


def _etf_hold_db_get(code6):
    try:
        with db_conn() as conn:
            row = conn.execute(
                "select value from meta where key=?",
                (f"etf_hold2:{code6}",)).fetchone()
        if row:
            d = json.loads(row[0])
            if isinstance(d, dict) and isinstance(d.get("rows"), list):
                return d
    except Exception:
        log.debug("ETF成分股缓存读取失败", exc_info=True)
    return None


def _etf_hold_db_set(code6, data):
    try:
        with db_conn(commit=True) as conn:
            conn.execute(
                "insert or replace into meta(key,value) values(?,?)",
                (f"etf_hold2:{code6}",
                 json.dumps(data, ensure_ascii=False)))
    except Exception:
        log.debug("ETF成分股缓存写入失败", exc_info=True)


def _strip_html_cell(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    return (s.replace("&nbsp;", " ").replace("&amp;", "&")
             .replace("&lt;", "<").replace("&gt;", ">").strip())


def _parse_etf_holdings(txt):
    """解析东财 F10 持仓 JS/HTML：返回各报告期 [{period,date,rows}]。"""
    out = []
    parts = re.split(r"<div class=['\"]boxitem", txt or "")
    for part in parts[1:]:
        pm = re.search(r"(\d{4}年\d季度)股票投资明细", part)
        dm = re.search(r"截止至：<font[^>]*>([0-9-]+)</font>", part)
        tm = re.search(r"<table[^>]*>(.*?)</table>", part, re.S)
        if not tm:
            continue
        rows = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", tm.group(1), re.S):
            cells = [_strip_html_cell(c) for c in
                     re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
            if len(cells) < 5:
                continue
            code6 = cells[1].strip()
            name = cells[2].strip()
            if not re.fullmatch(r"\d{5,6}", code6):
                continue
            weight = None
            for c in cells[3:]:
                if c.endswith("%"):
                    try:
                        weight = float(c.rstrip("%"))
                    except ValueError:
                        pass
                    break
            if weight is None:
                continue
            try:
                shares = float(cells[-2].replace(",", ""))
            except (ValueError, IndexError):
                shares = None
            try:
                value = float(cells[-1].replace(",", ""))
            except (ValueError, IndexError):
                value = None
            try:
                full = (normalize_code(code6) if len(code6) == 6
                        else "hk" + code6.zfill(5))
            except ValueError:
                continue
            rows.append({"code": full, "code6": code6, "name": name,
                         "weight": weight, "shares_wan": shares,
                         "value_wan": value})
        if rows:
            out.append({"period": pm.group(1) if pm else "",
                        "date": dm.group(1) if dm else "", "rows": rows})
    return out


def fetch_etf_holdings(full, refresh=False):
    """ETF/LOF 成分股（最新季报前10 + 最近年报/中报完整持仓）。

    数据源：东财 F10 基金持仓。优先取行数最多的报告期作为完整成分股，
    同时保留最新季报前10；内存 6h + SQLite meta 24h 缓存。
    返回 {period,date,rows,latest_period,latest_date,latest_rows,...}。
    """
    full = normalize_code(full)
    if _market_of(full) != "cn" or not _is_etf(full):
        raise ValueError("仅支持 A 股 ETF/LOF")
    code6 = full[2:]
    now = time.time()
    with _ETF_HOLD_LOCK:
        hit = _ETF_HOLD_CACHE.get(code6)
    if hit and not refresh and now - hit.get("ts", 0) < _ETF_HOLD_TTL:
        return hit
    db = None if refresh else _etf_hold_db_get(code6)
    if db and now - db.get("ts", 0) < _ETF_HOLD_DB_TTL:
        with _ETF_HOLD_LOCK:
            _ETF_HOLD_CACHE[code6] = db
        return db
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/120.0 Safari/537.36"),
        "Referer": f"https://fundf10.eastmoney.com/ccmx_{code6}.html",
    }
    tables = {}
    last = None
    this_year = datetime.date.today().year
    for year in (this_year, this_year - 1, this_year - 2):
        url = ("https://fundf10.eastmoney.com/FundArchivesDatas.aspx"
               f"?type=jjcc&code={code6}&topline=200&year={year}&month=12"
               f"&rt={random.random():.6f}")
        try:
            txt = _http_get(url, retries=2, timeout=20, headers=headers,
                            src_name="em_etf_hold")
            for t in _parse_etf_holdings(txt):
                key = (t.get("period") or "", t.get("date") or "")
                if key not in tables:
                    tables[key] = t
            # 找到完整持仓（年报/中报通常 >20 行）即可停止补年份
            if tables and max(len(t["rows"]) for t in tables.values()) >= 20:
                break
        except Exception as e:
            last = e
    if not tables:
        if db:
            log.warning("ETF成分股网络失败，降级旧缓存 %s: %s", full, last)
            return db
        raise RuntimeError(f"ETF成分股获取失败 {full}: {last}")
    latest = max(tables.values(), key=lambda t: (t.get("date") or "",
                                                 len(t["rows"])))
    full_t = max(tables.values(), key=lambda t: (len(t["rows"]),
                                                 t.get("date") or ""))
    data = {"ts": now, "period": full_t.get("period") or "",
            "date": full_t.get("date") or "", "rows": full_t["rows"],
            "latest_period": latest.get("period") or "",
            "latest_date": latest.get("date") or "",
            "latest_rows": latest["rows"]}
    with _ETF_HOLD_LOCK:
        _ETF_HOLD_CACHE[code6] = data
    _etf_hold_db_set(code6, data)
    log.info("ETF成分股 %s: 完整 %s %s %d只 / 最新 %s 前%d",
             full, data["period"], data["date"], len(data["rows"]),
             data["latest_period"], len(data["latest_rows"]))
    return data


def etf_constituent_perf(full, limit=20, refresh=False):
    """ETF前N大成分股 + 现价/当日/5日/20日涨跌/量比 + 加权汇总。

    返回 (meta, rows)；meta 含 period/date/name/code。
    """
    full = normalize_code(full)
    data = fetch_etf_holdings(full, refresh=refresh)
    all_rows = sorted(data.get("rows") or [],
                      key=lambda r: r.get("weight") or 0, reverse=True)
    rows = all_rows[:max(1, int(limit))]
    codes = [r["code"] for r in rows]
    quotes = {}
    if codes:
        try:
            quotes = fetch_batch_quotes(codes) or {}
        except Exception:
            log.warning("ETF成分股批量行情失败(忽略)", exc_info=True)
    out = []
    for r in rows:
        code = r["code"]
        q = quotes.get(code) or {}
        bars = []
        try:
            bars = get_daily(code, min_bars=30) or []
        except Exception:
            pass
        closes = [b.get("close") for b in bars if b.get("close")]
        chg = None
        px = q.get("price")
        pc = q.get("prev_close")
        if px and pc:
            chg = (px / pc - 1.0) * 100
        elif len(closes) >= 2 and closes[-2]:
            chg = (closes[-1] / closes[-2] - 1.0) * 100
        ret5 = ((closes[-1] / closes[-6] - 1.0) * 100
                if len(closes) >= 6 and closes[-6] else None)
        ret20 = ((closes[-1] / closes[-21] - 1.0) * 100
                 if len(closes) >= 21 and closes[-21] else None)
        vr = None
        if bars:
            vols = [b.get("vol") or 0 for b in bars]
            if len(vols) >= 20:
                vr = vol_ratio_at(vols, len(vols) - 1)
        out.append({"code": code, "name": r.get("name") or "",
                    "weight": r.get("weight"),
                    "price": px if px is not None else
                    (closes[-1] if closes else None),
                    "chg": chg, "ret5": ret5, "ret20": ret20, "vr": vr})
    wsum = sum((r.get("weight") or 0) for r in out
               if r.get("chg") is not None)
    wchg = (sum((r.get("weight") or 0) * r["chg"] for r in out
                if r.get("chg") is not None) / wsum) if wsum else None
    up = sum(1 for r in out if (r.get("chg") or 0) > 0)
    down = sum(1 for r in out if (r.get("chg") or 0) < 0)
    info = get_stock_info(full) or {}
    meta = {"code": full, "name": info.get("name") or full,
            "period": data.get("period") or "",
            "date": data.get("date") or "",
            "latest_period": data.get("latest_period") or "",
            "latest_date": data.get("latest_date") or "",
            "latest_count": len(data.get("latest_rows") or []),
            "total": len(all_rows), "shown": len(out),
            "weight_sum": sum((r.get("weight") or 0) for r in out),
            "weighted_chg": wchg, "up": up, "down": down}
    return meta, out


_STOCK_INFO_CACHE = {}        # code -> (ts, info)；stocks 表低频，6h 缓存
_STOCK_INFO_TTL = 6 * 3600.0
_PEERS_CACHE = {}             # (code,limit) -> (ts, (codes, industry))
_PEERS_TTL = 1800.0


def get_stock_info(full: str):
    """股票基础信息（含 v6.2.4 起的换手率/动态PE/PB 快照；缺失为 None）。
    不要重复载入：6h 内存缓存（stocks 表仅刷新代码表时变动）。"""
    now = time.time()
    ent = _STOCK_INFO_CACHE.get(full)
    if ent and now - ent[0] < _STOCK_INFO_TTL:
        return dict(ent[1]) if ent[1] else None
    with db_conn() as conn:
        row = conn.execute(
            "SELECT name,industry,mktcap,tier,turnover,pe,pb "
            "FROM stocks WHERE code=?",
            (full,)).fetchone()
    info = ({"name": row[0], "industry": row[1], "mktcap": row[2],
             "tier": row[3], "turnover": row[4], "pe": row[5],
             "pb": row[6]} if row else None)
    _STOCK_INFO_CACHE[full] = (now, info)
    return dict(info) if info else None


def industry_peers(full: str, limit: int = L2_DEFAULT_N):
    """L2池：同行业、市值最接近目标股的 N 只（不含自身）。
    不要重复载入：30min 缓存（同行业全表扫描较重）。"""
    now = time.time()
    ck = (full, limit)
    ent = _PEERS_CACHE.get(ck)
    if ent and now - ent[0] < _PEERS_TTL:
        return list(ent[1][0]), ent[1][1]
    info = get_stock_info(full)
    if not info or not info.get("industry"):
        return [], None
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT code,name,mktcap FROM stocks "
            "WHERE industry=? AND code!=? AND code NOT LIKE 'bj%'",
            (info["industry"], full)).fetchall()
    if not rows:
        return [], info["industry"]
    my_cap = info.get("mktcap") or 0.0
    lg = math.log(max(my_cap, 1e8))

    def near(r):
        return abs(math.log(max(r[2] or 1e8, 1e8)) - lg)

    rows.sort(key=near)
    res = ([r[0] for r in rows[:limit]], info["industry"])
    _PEERS_CACHE[ck] = (now, res)
    return list(res[0]), res[1]


# ================= 基本面信息（v6.2.1：东财 F10 历史财报关键数据） =================

_F10_CACHE = {}                 # code -> (ts, rows)；财报低频，6h 缓存
_F10_TTL = 6 * 3600.0

# RPT_F10_FINANCE_MAINFINADATA 关键字段（东财 F10 主要指标，单位见注释）
_F10_FIELDS = {
    "date_name": "REPORT_DATE_NAME",      # 2026中报
    "rtype": "REPORT_TYPE",               # 中报/年报
    "notice": "NOTICE_DATE",              # 公告日
    "rev": "TOTALOPERATEREVE",            # 营业总收入（元）
    "rev_yoy": "TOTALOPERATEREVETZ",      # 营收同比（%）
    "np": "PARENTNETPROFIT",              # 归母净利（元）
    "np_yoy": "PARENTNETPROFITTZ",        # 归母净利同比（%）
    "kf_yoy": "KCFJCXSYJLRTZ",            # 扣非净利同比（%）
    "eps": "EPSJB",                       # 基本每股收益（元）
    "eps_yoy": "EPSJBTZ",                 # EPS 同比（%）
    "bps": "BPS",                         # 每股净资产（元）
    "roe": "ROEJQ",                       # 加权净资产收益率（%）
    "gm": "XSMLL",                        # 销售毛利率（%）
    "nm": "XSJLL",                        # 销售净利率（%）
    "debt": "ZCFZL",                      # 资产负债率（%）
    "ocf_ps": "MGJYXJJE",                 # 每股经营现金流（元）
}


def _secucode(full):
    """sh600519 -> 600519.SH（东财 F10 接口口径）。"""
    c = (full or "").lower()
    suf = ".SH" if c.startswith("sh") else ".BJ" if c.startswith("bj") \
        else ".SZ"
    return c[-6:] + suf


def _f10_cache_get(full):
    """读取财报缓存，返回 (ts, rows) 或 (None, None)。"""
    try:
        with db_conn() as conn:
            r = conn.execute(
                "SELECT ts, data FROM f10_cache WHERE code=?",
                (full,)).fetchone()
        if r:
            return float(r[0]), json.loads(r[1])
    except Exception:
        log.debug("f10_cache 读取失败 %s", full, exc_info=True)
    return None, None


def _f10_cache_set(full, rows):
    """持久化财报缓存。"""
    try:
        with db_conn(commit=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO f10_cache(code,data,ts) VALUES(?,?,?)",
                (full, json.dumps(rows, ensure_ascii=False), time.time()))
    except Exception:
        log.debug("f10_cache 写入失败 %s", full, exc_info=True)


def fetch_f10_metrics(full, periods=12):
    """抓取历史财报关键数据（东财 F10 主要指标，最多 periods 期，报告期倒序）。

    缓存优先：内存 → SQLite；无网络时返回库内旧缓存（财报低频，旧数据仍可读）。
    复用 _http_get（限流退避）+ 数据源熔断器（src_name=em_f10）+ 代理路由。
    返回 dict 列表（新→旧），字段见 _F10_FIELDS；缺字段/停牌期容忍缺失。
    抛 RuntimeError 表示无缓存且网络失败。"""
    full = (full or "").strip().lower()
    now = time.time()
    # 1) 内存缓存
    cached = _F10_CACHE.get(full)
    if cached and now - cached[0] <= _F10_TTL:
        return cached[1]
    # 2) 数据库缓存
    db_ts, db_rows = _f10_cache_get(full)
    if db_ts and now - db_ts <= _F10_TTL:
        _F10_CACHE[full] = (db_ts, db_rows)
        return db_rows
    # 3) 网络拉取
    sec = _secucode(full)
    q = urllib.parse.quote(f'(SECUCODE="{sec}")')
    hosts = ("https://datacenter.eastmoney.com",
             "https://datacenter-web.eastmoney.com")
    path = ("/securities/api/data/v1/get?reportName=RPT_F10_FINANCE_MAINFINADATA"
            f"&columns=ALL&filter={q}&pageNumber=1&pageSize={periods}"
            "&sortTypes=-1&sortColumns=REPORT_DATE&source=HSF10&client=PC")
    data, last = None, None
    for i, host in enumerate(hosts):
        try:
            txt = _http_get(host + path, retries=3, timeout=20,
                            headers={"Referer":
                                     "https://emweb.securities.eastmoney.com/"},
                            src_name="em_f10")
            d = json.loads(txt)
            data = ((d.get("result") or {}).get("data")
                    or d.get("data") or [])
            break
        except Exception as e:
            last = e
            if _cb_ok("em_f10") and i + 1 < len(hosts):
                continue
    if data is None:
        # 无网络时优雅降级到旧缓存
        if db_rows is not None:
            log.debug("财报网络失败，降级缓存 %s: %s", full, last)
            _F10_CACHE[full] = (db_ts, db_rows)
            return db_rows
        raise RuntimeError(f"财报数据源失败: {last}")
    rows = []
    for it in data:
        row = {}
        for k, f in _F10_FIELDS.items():
            v = it.get(f)
            if isinstance(v, (int, float)):
                row[k] = float(v)
            elif isinstance(v, str):
                row[k] = v.strip() or None
            else:
                row[k] = None
        if row.get("date_name") or row.get("rtype"):
            rows.append(row)
    if not rows:
        if db_rows is not None:
            log.debug("财报接口返回空，降级缓存 %s", full)
            _F10_CACHE[full] = (db_ts, db_rows)
            return db_rows
        raise RuntimeError("财报接口返回空（可能非上市公司/新上市无历史）")
    _F10_CACHE[full] = (now, rows)
    _f10_cache_set(full, rows)
    return rows


def fundamentals_summary(full, rows):
    """财报关键数据分析（规则引擎，直接脚本输出，不联网不调AI）。

    输入 fetch_f10_metrics 结果（报告期倒序），返回文本行列表：
    成长性（营收/净利同比序列 + 增收不增利 + 扣非背离）、盈利质量
    （ROE/毛利率/净利率/现金流）、财务风险（负债率，金融地产不评）、
    综合结论（偏多/中性/偏空 + 依据）。仅财报数据参考，非投资建议。"""
    n = len(rows)
    info = get_stock_info(full) or {}
    name = info.get("name") or full
    out = [f"【{name} {full}】近 {n} 期财报关键数据分析", ""]
    _val = []
    if info.get("pe") is not None:
        _val.append(f"动态PE {info['pe']:.1f}")
    if info.get("pb") is not None:
        _val.append(f"PB {info['pb']:.2f}")
    if info.get("turnover") is not None:
        _val.append(f"换手率 {info['turnover']:.2f}%")
    if _val:
        out.append("估值/交易快照（代码表刷新日）：" + " · ".join(_val))

    def f2(v, suf=""):
        return f"{v:.2f}{suf}" if isinstance(v, (int, float)) else "-"

    r0 = rows[0]
    out.append(f"最新报告期：{r0.get('date_name') or r0.get('rtype') or '-'}"
               f"（公告 {str(r0.get('notice') or '-')[:10]}）")
    out.append(f"  营收 {f2((r0.get('rev') or 0) / 1e8)}亿 "
               f"(同比 {f2(r0.get('rev_yoy'), '%')})  "
               f"归母净利 {f2((r0.get('np') or 0) / 1e8)}亿 "
               f"(同比 {f2(r0.get('np_yoy'), '%')})")
    out.append(f"  扣非同比 {f2(r0.get('kf_yoy'), '%')}  EPS "
               f"{f2(r0.get('eps'))}元  ROE {f2(r0.get('roe'), '%')}  "
               f"毛利率 {f2(r0.get('gm'), '%')}  净利率 {f2(r0.get('nm'), '%')}")
    out.append(f"  负债率 {f2(r0.get('debt'), '%')}  每股经营现金流 "
               f"{f2(r0.get('ocf_ps'))}元")
    out.append("")

    # ---- 成长性：最近4期同比序列 ----
    def yoy_series(key, k=4):
        vals = [r.get(key) for r in rows[:k] if isinstance(r.get(key),
                                                           (int, float))]
        return vals

    score = 0
    out.append("▍成长性")
    for key, label in (("rev_yoy", "营收"), ("np_yoy", "归母净利")):
        vs = yoy_series(key)
        if not vs:
            out.append(f"  {label}同比：数据缺失")
            continue
        seq = "、".join(f"{v:+.1f}%" for v in vs)
        pos = sum(1 for v in vs if v > 0)
        avg = sum(vs) / len(vs)
        trend = "连续为正" if pos == len(vs) else \
            "转正" if vs[0] > 0 and len(vs) > 1 and all(v <= 0 for v in vs[1:]) \
            else "连续为负" if pos == 0 else "波动"
        out.append(f"  {label}同比（新→旧）：{seq}  近{len(vs)}期均值 "
                   f"{avg:+.1f}%，{trend}（{pos}/{len(vs)} 期为正）")
        score += 1 if avg > 5 else (-1 if avg < -5 else 0)
    ry, ny = (r0.get("rev_yoy"), r0.get("np_yoy"))
    if isinstance(ry, (int, float)) and isinstance(ny, (int, float)) \
            and ry > 10 and ny < 0:
        out.append("  ⚠ 增收不增利：营收双位数增长但净利同比为负（盈利质量存疑）")
        score -= 1
    ky, ny2 = r0.get("kf_yoy"), r0.get("np_yoy")
    if isinstance(ky, (int, float)) and isinstance(ny2, (int, float)) \
            and ny2 - ky > 10:
        out.append(f"  ⚠ 净利同比({ny2:+.1f}%)显著高于扣非同比({ky:+.1f}%)："
                   "利润含非经常性损益较多")
    out.append("")

    # ---- 盈利质量 ----
    out.append("▍盈利质量")
    roe = r0.get("roe")
    if isinstance(roe, (int, float)):
        grade = "优秀" if roe >= 15 else "良好" if roe >= 8 else \
            "一般" if roe >= 4 else "偏弱"
        out.append(f"  ROE {roe:.2f}%（{grade}）")
        score += 1 if roe >= 15 else (0 if roe >= 8 else -1)
    else:
        out.append("  ROE：数据缺失")
    gm, nm_ = r0.get("gm"), r0.get("nm")
    if isinstance(gm, (int, float)):
        out.append(f"  毛利率 {gm:.2f}%  净利率 "
                   f"{f2(nm_, '%')}（净利/毛利 = "
                   f"{f2(nm_ / gm * 100 if gm else None, '%')}）")
    ocf, eps = r0.get("ocf_ps"), r0.get("eps")
    if isinstance(ocf, (int, float)) and isinstance(eps, (int, float)) \
            and eps > 0:
        ratio = ocf / eps
        note = "现金流充沛" if ratio >= 0.8 else \
            "偏弱，留意应收/存货" if ratio < 0.4 else "正常"
        out.append(f"  每股经营现金流/EPS = {ratio:.2f}（{note}）")
        if ratio < 0.4:
            score -= 1
    out.append("")

    # ---- 财务风险 ----
    out.append("▍财务风险")
    ind = (get_stock_info(full) or {}).get("industry") or ""
    debt = r0.get("debt")
    if ind and any(w in ind for w in ("银行", "证券", "保险", "房地产")):
        out.append(f"  负债率 {f2(debt, '%')}（{ind}行业高负债为常态，不评）")
    elif isinstance(debt, (int, float)):
        lvl = "偏高，留意利息压力" if debt > 70 else \
            "中等" if debt > 40 else "较低"
        out.append(f"  资产负债率 {debt:.2f}%（{lvl}）")
        if debt > 70:
            score -= 1
    else:
        out.append("  负债率：数据缺失")
    out.append("")

    verdict = "偏多" if score >= 2 else "中性" if score >= -1 else "偏空"
    out.append(f"▍综合结论：基本面{verdict}（评分 {score:+d}，"
               "规则汇总自上列数据，仅供参考，不构成投资建议）")
    return out


_TIER_POOL_CACHE = {}       # (tier, 日期) -> L3样本代码列表（同日共享，避免重复拉取）
_TIER_POOL_TS = {}


def tier_sample(full: str, n: int = 0, exclude_industries=()):
    """L3池：同市值层样本，**缓存优先、不固定数量**。

    - 命中本地缓存的同层代码排前面（分析立刻可用）；
    - 未缓存的排后面，由后台渐进回填，拉到多少用多少；
    - 不再固定截取 N 只（n<=0 时返回全层）。
    缓存读写全程持有 _STATE_LOCK，多线程下不会互相污染。"""
    info = get_stock_info(full)
    if not info or not info.get("tier"):
        return [], None
    tier = info["tier"]
    today = time.strftime("%Y%m%d")
    key = (tier, today)
    now = time.time()
    pool = None
    with _STATE_LOCK:
        cached = _TIER_POOL_CACHE.get(key)
        if cached is not None and now - _TIER_POOL_TS.get(key, 0) <= 86400:
            pool = cached
        else:
            # 内存缓存跨天失效后重新计算（锁内查库+回写，保证原子性）
            with db_conn() as conn:
                q = ("SELECT code,industry FROM stocks "
                     "WHERE tier=? AND code NOT LIKE 'bj%'")
                rows = conn.execute(q, (tier,)).fetchall()
                have = {r[0] for r in conn.execute(
                    "SELECT DISTINCT code FROM daily_bars").fetchall()}
            # 缓存优先：已回填过日K的排前面，其余排后面
            rnd = random.Random(today + tier)
            head = [r for r in rows if r[0] in have]
            tail = [r for r in rows if r[0] not in have]
            rnd.shuffle(head)
            rnd.shuffle(tail)
            pool = head + tail
            _TIER_POOL_CACHE[key] = pool
            _TIER_POOL_TS[key] = now
    # 排除自身与 L2 已覆盖的行业（industry 名字，非代码）
    exclude = set(exclude_industries or ())
    if exclude:
        pool = [r for r in pool if (r[1] or "") not in exclude]
    out = [c for c, _ in pool if c != full]
    if n and n > 0:
        out = out[:n]
    return out, tier


# 题材行业（交易回测证实：这些行业L2无增益，只用L1）+ 传统行业ETF池
THEME_KW = ("软件", "计算机", "半导体", "元件", "电子", "通信", "光电",
            "IT", "互联网", "游戏", "传媒", "数字", "消费电子", "光学",
            "医药", "中药", "生物", "医疗", "制药", "疫苗")
ETF_POOL = ("sh510300", "sh510500", "sz159915", "sh588000", "sh510050",
            "sh512100", "sh510880", "sz159922", "sh512880", "sh512690")


def _is_theme_industry(industry):
    """科技/医药等题材行业：L2跨股池无增益，只参考L1自身历史。"""
    return any(k in (industry or "") for k in THEME_KW)


def pool_codes(full, l2_n=L2_DEFAULT_N, l3_n=0):
    """一次拿到两级样本池。l3_n<=0 表示 L3 不限量（缓存优先排序）。

    - 题材行业/ETF 目标：返回空池（只用 L1）
    - 传统行业：L2 = 精确同行业 + 宽基/行业ETF池（交易回测胜率+2.2pp）"""
    if _is_etf(full):
        return {"l2": [], "l3": [], "industry": None, "tier": None}
    peers, industry = industry_peers(full, l2_n)
    if _is_theme_industry(industry):
        return {"l2": [], "l3": [], "industry": industry, "tier": None}
    l3, tier = tier_sample(full, l3_n, exclude_industries=(industry,))
    seen = {full}
    l3 = [c for c in l3 if c not in seen and not seen.add(c)]
    # 传统行业：L2 并入 ETF 池（市场beta形态样本）
    if peers:
        eseen = set(peers) | {full}
        peers = peers + [e for e in ETF_POOL if e not in eseen]
    return {"l2": peers, "l3": l3,
            "industry": industry, "tier": tier}


# 注意：KLINE_URL / INI_PATH 等常量统一定义在文件头部内嵌缓存层，此处不再重复


QT_URL = "https://qt.gtimg.cn/q="
AUTHOR = "獨白"
AUTHOR_EMAIL = "kingrux106@gmail.com"
AUTHOR_QQ = "2180287399"
DISCLAIMER = ("免责声明：本程序所有输出仅为历史数据的技术统计与研究用途，"
              "不构成任何投资建议或收益承诺。股市有风险，据此操作盈亏自负。")
INDEX_CODES = [
    ("sh000001", "上证指数"),
    ("sz399001", "深证成指"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
    ("bj899050", "北证50"),
]

UP, DOWN, PRED_C = "#ff5252", "#26c281", "#4da3ff"
TPRED_C = "#ffffff"   # 暗色主题下白色虚线；亮色主题自动切换为黑色
# 指标线配色（随主题切换，见 THEMES；高对比主题用更亮的线）
MA_COLORS = {5: "#ffb86b", 10: "#7cc4ff", 20: "#f0a6ff", 30: "#7bf08b", 60: "#e8c14a"}
C_ORANGE, C_BLUE = "#ffa94d", "#5dade2"      # RSI6/DIF/K 与 RSI12/DEA/D
C_PURPLE, C_GOLD = "#d0a9f5", "#e8c14a"      # KDJ·J/BOLL中轨 与 BOLL轨道/BOLL%
BG = "#14181e"
GRID_C = "#232b34"
GUIDE_C = "#39434e"
AXIS_TXT = "#8fa0ad"
TITLE_TXT = "#aebccb"
CROSS_C = "#9fb3c8"
DARK_BG = "#101418"
PANEL_BG = "#171c22"
FIELD_BG = "#1c232b"
FG_MAIN = "#d7dee6"
BTN_BG = "#222a33"
BTN_FG = "#d7dee6"
BTN_HOVER = "#2b3540"
BTN_BORDER = "#333e4a"
# v6.1.5 UI 优化：统一边框/悬停/选中/强调/日志底色（随主题切换）
BORDER = "#2a3340"
HOVER_BG = "#222a34"
SEL_BG = "#2b3a4d"
ACCENT = "#4da3ff"
LOG_BG = "#0d1116"
DRAW_C = "#00d4ff"   # 用户手动画线/方框（随主题切换，区别于 AI 线的 ACCENT）

# ---- 可切换主题 ----
THEMES = {
    "dark": dict(
        UP="#ff5252", DOWN="#26c281", PRED_C="#4da3ff", TPRED_C="#ffffff",
        BG="#14181e", GRID_C="#232b34", GUIDE_C="#39434e",
        AXIS_TXT="#8fa0ad", TITLE_TXT="#aebccb", CROSS_C="#9fb3c8",
        DARK_BG="#101418", PANEL_BG="#171c22", FIELD_BG="#1c232b",
        FG_MAIN="#d7dee6",
        BTN_BG="#222a33", BTN_FG="#d7dee6", BTN_HOVER="#2b3540",
        BTN_BORDER="#333e4a",
        BORDER="#2a3340", HOVER_BG="#222a34", SEL_BG="#2b3a4d",
        ACCENT="#4da3ff", LOG_BG="#0d1116", DRAW_C="#00d4ff",
        MA_COLORS={5: "#ffb86b", 10: "#7cc4ff", 20: "#f0a6ff",
                   30: "#7bf08b", 60: "#e8c14a"},
        C_ORANGE="#ffa94d", C_BLUE="#5dade2",
        C_PURPLE="#d0a9f5", C_GOLD="#e8c14a",
    ),
    "light": dict(
        UP="#e03131", DOWN="#0ca678", PRED_C="#1971c2", TPRED_C="#111111",
        BG="#ffffff", GRID_C="#ececec", GUIDE_C="#eef1f4",
        AXIS_TXT="#6b7684", TITLE_TXT="#3b444e", CROSS_C="#999999",
        DARK_BG="#f2f4f7", PANEL_BG="#ffffff", FIELD_BG="#f8f9fb",
        FG_MAIN="#1f2933",
        BTN_BG="#ffffff", BTN_FG="#1f2933", BTN_HOVER="#eef2f7",
        BTN_BORDER="#c9d1d9",
        BORDER="#d9dee5", HOVER_BG="#eef2f7", SEL_BG="#d8e8ff",
        ACCENT="#1971c2", LOG_BG="#f7f8fa", DRAW_C="#0b7285",
        MA_COLORS={5: "#e8590c", 10: "#1971c2", 20: "#ae3ec9",
                   30: "#2f9e44", 60: "#b08900"},
        C_ORANGE="#e8590c", C_BLUE="#1971c2",
        C_PURPLE="#9c36b5", C_GOLD="#b08900",
    ),
    # 高对比：纯黑底 + 纯白字 + 亮边框/亮黄光标，适合弱光或视力不佳场景
    "contrast": dict(
        UP="#ff2d2d", DOWN="#00e676", PRED_C="#40c4ff", TPRED_C="#ffffff",
        BG="#000000", GRID_C="#3a3a3a", GUIDE_C="#6b6b6b",
        AXIS_TXT="#ffffff", TITLE_TXT="#ffffff", CROSS_C="#ffff00",
        DARK_BG="#000000", PANEL_BG="#0a0a0a", FIELD_BG="#111111",
        FG_MAIN="#ffffff",
        BTN_BG="#000000", BTN_FG="#ffffff", BTN_HOVER="#2a2a2a",
        BTN_BORDER="#ffffff",
        BORDER="#ffffff", HOVER_BG="#2a2a2a", SEL_BG="#555500",
        ACCENT="#ffee00", LOG_BG="#000000", DRAW_C="#00ffff",
        MA_COLORS={5: "#ffb000", 10: "#00d4ff", 20: "#ff7ae0",
                   30: "#39ff88", 60: "#ffee00"},
        C_ORANGE="#ffb000", C_BLUE="#00b7ff",
        C_PURPLE="#ff7ae0", C_GOLD="#ffee00",
    ),
}


def apply_theme(theme, updown, ma_colors=None, boll_colors=None):
    """按设置重写模块级颜色常量；绘图函数读取全局值。
    ma_colors / boll_colors 提供时覆盖主题默认（设置→自定义颜色）。"""
    t = dict(THEMES.get(theme, THEMES["dark"]))
    if updown == "green_up":
        t["UP"], t["DOWN"] = t["DOWN"], t["UP"]
    for k, v in t.items():
        globals()[k] = v
    if ma_colors:
        mc = dict(MA_COLORS)
        mc.update({int(k): v for k, v in ma_colors.items()})
        globals()["MA_COLORS"] = mc
    if boll_colors:
        bc = {"up": globals().get("C_GOLD", "#e8c14a"),
              "mid": globals().get("C_PURPLE", "#d0a9f5"),
              "low": globals().get("C_GOLD", "#e8c14a")}
        bc.update(boll_colors)
        globals()["IND_BOLL_COLORS"] = bc
    else:
        globals()["IND_BOLL_COLORS"] = {
            "up": globals().get("C_GOLD", "#e8c14a"),
            "mid": globals().get("C_PURPLE", "#d0a9f5"),
            "low": globals().get("C_GOLD", "#e8c14a"),
        }


# 指标线宽（默认 1，比旧的 width=2 稍细；设置页允许调整 1~3）
IND_LINE_W = 1
IND_BOLL_COLORS = {"up": "#e8c14a", "mid": "#d0a9f5", "low": "#e8c14a"}


def ind_w():
    """当前指标线宽（主图 MA / BOLL / 副图 MACD/KDJ/RSI/ADX/量比）。"""
    return max(1, min(3, int(IND_LINE_W)))


def ma_color(nn):
    """MA 颜色读取（设置页允许覆盖；fallback 灰）。"""
    m = globals().get("MA_COLORS") or {}
    return m.get(int(nn), "#cccccc")


def boll_color(key):
    """BOLL 三轨颜色读取（设置页允许覆盖）。"""
    bc = globals().get("IND_BOLL_COLORS") or IND_BOLL_COLORS
    return bc.get(key, "#e8c14a")


# ================= 数据获取 =================

def http_get(url: str, retries: int = 3) -> str:
    """腾讯行情文本接口（GBK）。统一走带熔断上报的 _http_get。"""
    return _http_get(url, retries=retries, timeout=15, decode="gbk",
                     src_name="腾讯行情")


def normalize_code(code):
    code = code.strip().lower()
    # 触摸屏/输入法常见：全角字符折叠为半角
    code = "".join(
        chr(ord(ch) - 0xFEE0) if 0xFF01 <= ord(ch) <= 0xFF5E else ch
        for ch in code)
    # 只保留ASCII字母数字：零宽/NBSP/控制字符/中文标点一次性清除
    code = "".join(ch for ch in code if ch.isascii() and ch.isalnum())
    # ---- 多市场（v6.6.5）：hk00700 / usaapl / fugc / cryptobtcusdt ----
    for p in ("crypto", "hk", "us", "fu"):
        if code.startswith(p) and len(code) > len(p):
            body = code[len(p):]
            if p == "hk" and body.isdigit() and 1 <= len(body) <= 5:
                return "hk" + body.zfill(5)
            if p == "us" and body.isalnum():
                return "us" + body
            if p == "fu" and body.isalnum():
                return "fu" + body
            if p == "crypto" and body.isalnum():
                return "crypto" + body
    # 当前市场模式下的无前缀输入（GUI 市场下拉切换后生效）
    # v7.5.28：显式 sh/sz/bj 前缀不被市场模式吞掉（crypto 模式下
    # sh601398 曾被包成 cryptosh601398 → 盘口/分析全走错市场）
    _explicit_cn = code[:2] in ("sh", "sz", "bj") and code[2:].isdigit()
    mk = _CUR_MARKET[0]
    if mk == "hk" and code.isdigit() and 1 <= len(code) <= 5:
        return "hk" + code.zfill(5)
    if mk == "us" and code.isalnum() and not code.isdigit() \
            and len(code) <= 6 and not _explicit_cn:
        return "us" + code
    if mk == "futures" and code.isalnum() and 1 <= len(code) <= 3:
        return "fu" + code
    if mk == "crypto" and 5 < len(code) <= 12 and code.isalnum() \
            and not _explicit_cn:
        return "crypto" + code
    # 兼容 002241sz / sz.002241 / sh-600519 / 600519.SH 等变体
    if len(code) == 8 and code[-2:] in ("sh", "sz", "bj"):
        code = code[-2:] + code[:6]    # 002241sz → sz002241
    # 触摸屏 O/I/L 与 0/1 误触：'O00725'→'000725'（仅当整体为纯数字时替换）
    if any(ch in code for ch in "oil"):
        code2 = (code.replace("o", "0").replace("i", "1")
                     .replace("l", "1"))
        if code2.isdigit() or code2[:2] in ("sh", "sz", "bj"):
            code = code2
    for p in ("sh", "sz", "bj"):
        if code.startswith(p):
            return p + code[2:]
    d = "".join(ch for ch in code if ch.isdigit())
    if len(d) != 6:
        # !r 显示原始输入（含隐藏字符），便于远程排查
        raise ValueError(
            f"代码格式不对: {code!r}\n"
            "支持：002241 / 600519 / sh600519 / sz002241 / 002241.sz")
    if d[0] in "69" or d[:2] in ("51", "56", "58"):      # 沪股/沪ETF
        return "sh" + d
    if d[0] in "03" or d[:2] in ("15", "16", "18"):      # 深股/深ETF/LOF
        return "sz" + d
    if d[0] in "48":
        return "bj" + d
    raise ValueError(
        f"不支持的代码: {code!r}\n"
        "支持：沪深A股/ETF（0/3/6/5开头）与北交所（4/8开头）")


def vol_ratio_at(vols, i):
    """截至第 i 日（含）的量能状态：近5日均量 / 前15日均量。"""
    if i < 19:
        return None
    r5 = sum(vols[i - 4:i + 1]) / 5
    p15 = sum(vols[i - 19:i - 4]) / 15
    return (r5 / p15) if p15 > 0 else None


def vol_regime(vr):
    if vr is None:
        return "?"
    if vr > 1.2:
        return "放量"
    if vr < 0.8:
        return "缩量"
    return "平量"


def fmt_vol_cn(v):
    if v >= 1e8:
        return f"{v/1e8:.2f}亿"
    if v >= 1e4:
        return f"{v/1e4:.1f}万"
    return f"{v:.0f}"


_SECTOR_CACHE = {}          # code -> (timestamp, 结果三元组)
_SECTOR_CACHE_TTL = 1800    # 30 分钟
_BK_LIST_CACHE = {}         # 板块名 -> BK代码（全局，行业名单变化慢）
_BK_LIST_TS = 0.0

_IDX_QUOTE_CACHE = {}       # 上证指数行情快照，跨多股共享（避免重复拉取）
_IDX_QUOTE_TTL = 60         # 60 秒

_TOP_SECTORS_CACHE = None
_TOP_SECTORS_TS = 0.0
_TOP_SECTORS_LAST = ([], [])    # 最近一次成功结果（网络全挂时回退用）
_TOP_SECTORS_WARN_TS = 0.0      # 失败警告降噪：10分钟内只警告一次


def _fetch_top_sectors_tencent():
    """腾讯行业板块榜（东财整域故障时兜底）：返回 [(name, pct), ...]。
    o=0 涨幅榜 / o=1 跌幅榜，各取前10。"""
    out = []
    for o in (0, 1):
        try:
            txt = _http_get(
                "https://ifzq.gtimg.cn/appstock/app/mktHs/rank"
                f"?l=10&p=1&t=01/averatio&o={o}",
                retries=1, timeout=8, src_name="腾讯板块")
            for it in (json.loads(txt).get("data") or []):
                name = it.get("bd_name")
                pct = it.get("bd_zdf")
                if name and pct is not None:
                    out.append((name, float(pct)))
        except Exception as e:
            log.debug("腾讯板块榜 o=%s 失败: %s", o, e)
    return out


_AKSHARE_MOD = [None, 0]        # [模块, 状态] 状态: 0=未探测 1=可用 -1=不可用


def _akshare():
    """懒加载 akshare（可选依赖：未安装/导入失败返回 None，只探测一次）。

    客户端默认不依赖 akshare；装了则自动作为末位兜底源启用。"""
    if _AKSHARE_MOD[1] != 0:
        return _AKSHARE_MOD[0]
    try:
        import akshare as ak
        _AKSHARE_MOD[0] = ak
        _AKSHARE_MOD[1] = 1
        log.info("akshare 兜底源可用: %s", getattr(ak, "__version__", "?"))
    except Exception as e:
        _AKSHARE_MOD[1] = -1
        log.info("未安装 akshare，跳过末位兜底（%s）", e)
    return _AKSHARE_MOD[0]


def _fetch_top_sectors_akshare():
    """akshare（Sina 行业线路）板块榜兜底：返回 [(name, pct), ...]。
    东财/腾讯全挂且本机已安装 akshare 时才会走到这里。"""
    ak = _akshare()
    if ak is None:
        return []
    try:
        df = ak.stock_sector_spot(indicator="行业")
        out = []
        for _, row in df.iterrows():
            name = str(row.get("板块") or "").strip()
            pct = row.get("涨跌幅")
            if name and pct is not None:
                out.append((name, float(pct)))
        return out
    except Exception as e:
        log.debug("akshare 行业榜失败: %s", e)
        return []


def fetch_top_sectors():
    """获取今日行业板块涨跌幅排行（Top3涨/Top3跌）。
    返回 [(name, pct), ...] 的两个列表，带10分钟缓存。
    缓存读写持有 _STATE_LOCK；请求统一走熔断 _http_get。
    网络全挂时回退最近一次成功结果（可能滞后，但好于空白）。"""
    global _TOP_SECTORS_CACHE, _TOP_SECTORS_TS, _TOP_SECTORS_WARN_TS
    global _TOP_SECTORS_LAST
    now = time.time()
    with _STATE_LOCK:
        if _TOP_SECTORS_CACHE and now - _TOP_SECTORS_TS < 600:
            return _TOP_SECTORS_CACHE
    UT = "fa5fd1943c7b386f172d6893dbfba10b"
    hdr = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
    # HTTPS/HTTP × 主域/延迟域：连接被重置时逐个轮换；
    # 熔断期内直接跳过东财（改走腾讯/akshare兜底），避免每轮白等数秒
    hosts = () if not _cb_ok("东财板块") else (
        "https://push2delay.eastmoney.com",
        "https://push2.eastmoney.com",
        "http://push2delay.eastmoney.com",
        "http://push2.eastmoney.com")
    items = []
    vals = []
    fail_cnt = 0
    for pn in (1, 2, 3):
        u = (f"/api/qt/clist/get"
             f"?pn={pn}&pz=100&po=1&np=1&fltt=2&invariant=0"
             f"&fields=f12,f14,f3&fs=m:90+t:2&ut={UT}")
        done = False
        for host in hosts:
            try:
                data = json.loads(_http_get(
                    host + u, retries=3, timeout=8, headers=dict(hdr),
                    src_name="东财板块"))
                diff = data.get("data", {}).get("diff") or {}
                vals = list(diff.values()) if isinstance(diff, dict) else diff
                for it in vals:
                    name = it.get("f14", "")
                    pct = it.get("f3")
                    if name and pct is not None:
                        items.append((name, float(pct)))
                done = True
                break
            except Exception as e:
                fail_cnt += 1
                if now - _TOP_SECTORS_WARN_TS > 600:
                    log.warning("板块排行第%d页 %s 失败: %s", pn, host, e)
                else:
                    log.debug("板块排行第%d页 %s 失败: %s", pn, host, e)
                continue
        if not done:
            break
        if len(vals) < 100:
            break
    if now - _TOP_SECTORS_WARN_TS > 600:
        _TOP_SECTORS_WARN_TS = now
    if not items:
        # 东财整域故障（连接被重置/502）时改走腾讯行业板块榜兜底
        items = _fetch_top_sectors_tencent()
    if not items:
        # 腾讯也挂：akshare（Sina 线路）末位兜底；未装 akshare 自动跳过
        items = _fetch_top_sectors_akshare()
    if items:
        items.sort(key=lambda x: x[1], reverse=True)
        result = (items[:3], items[-3:][::-1])
        with _STATE_LOCK:
            _TOP_SECTORS_CACHE = result
            _TOP_SECTORS_TS = now
            _TOP_SECTORS_LAST = result
        return result
    # 全部失败：回退最近一次成功结果，避免界面板块栏空白
    log.info("板块排行本轮全部失败(%d次请求)，回退上次结果", fail_cnt)
    return _TOP_SECTORS_LAST


# ---------------- 全市场涨跌家数 + 分市场指数（今日行业面板用） ----------------

_MARKET_BREADTH_CACHE = None    # (ts, (up, down, flat))
_MARKET_BREADTH_TTL = 60.0
_MARKET_BREADTH_LOCK = threading.Lock()

# 各市场「今日行业」位置展示的指数（项目前缀口径；美股含 QQQ/SPY/DIA/IWM）
_MARKET_INDEX_PANELS = {
    "us": [("usQQQ", "纳指100"), ("usSPY", "标普500"),
           ("usDIA", "道琼斯"), ("usIWM", "罗素2000")],
    "hk": [("hkHSI", "恒生指数"), ("hkHSCEI", "国企指数")],
    "futures": [("fuES", "标普500期货"), ("fuNQ", "纳指100期货"),
                ("fuYM", "道指期货"), ("fuGC", "黄金"), ("fuCL", "原油")],
    "crypto": [("cryptoBTCUSDT", "比特币"), ("cryptoETHUSDT", "以太坊"),
               ("cryptoSOLUSDT", "Solana")],
}


def fetch_market_breadth():
    """A股全市场涨/跌/平家数（沪+深+北合计），供涨跌家数条使用。

    东财 ulist.np 的 f104/f105/f106 即指数覆盖个股的涨/跌/平家数：
    上证指数覆盖沪市全部、深证综指覆盖深市全部、北证50 覆盖北交所，
    三者相加＝全市场口径（同花顺/东财首页「涨跌家数」口径）。
    60 秒缓存；东财熔断期或请求失败返回上次结果，无结果返回 None。
    """
    global _MARKET_BREADTH_CACHE
    now = time.time()
    with _MARKET_BREADTH_LOCK:
        hit = _MARKET_BREADTH_CACHE
    if hit and now - hit[0] < _MARKET_BREADTH_TTL:
        return hit[1]
    if not _cb_ok("东财板块"):
        return hit[1] if hit else None
    UT = "fa5fd1943c7b386f172d6893dbfba10b"
    hdr = {"User-Agent": "Mozilla/5.0",
           "Referer": "https://quote.eastmoney.com/"}
    u = ("/api/qt/ulist.np/get?fltt=2&invt=2"
         "&fields=f12,f104,f105,f106&secids=1.000001,0.399106,0.899050"
         f"&ut={UT}")
    for host in ("https://push2delay.eastmoney.com",
                 "https://push2.eastmoney.com",
                 "http://push2delay.eastmoney.com",
                 "http://push2.eastmoney.com"):
        try:
            data = json.loads(_http_get(host + u, retries=2, timeout=8,
                                        headers=dict(hdr),
                                        src_name="东财板块"))
            diff = (data.get("data") or {}).get("diff") or []
            if isinstance(diff, dict):
                diff = list(diff.values())
            up = sum(int(v.get("f104") or 0) for v in diff)
            down = sum(int(v.get("f105") or 0) for v in diff)
            flat = sum(int(v.get("f106") or 0) for v in diff)
            if up or down:
                res = (up, down, flat)
                with _MARKET_BREADTH_LOCK:
                    _MARKET_BREADTH_CACHE = (now, res)
                return res
        except Exception as e:
            log.debug("涨跌家数 %s 失败: %s", host, e)
            continue
    return hit[1] if hit else None


def market_index_rows(market):
    """某市场主要指数快照 → [(名称, 现价, 涨跌%)]，缺失项为 None。

    us 含 QQQ（纳指100）/SPY（标普500）/DIA（道指）/IWM（罗素2000）；
    统一走 fetch_batch_quotes → Yahoo 多市场链路（带缓存与降级）。
    """
    items = _MARKET_INDEX_PANELS.get(market) or []
    if not items:
        return []
    data = fetch_batch_quotes([c for c, _ in items], ttl=60) or {}
    rows = []
    for code, name in items:
        q = data.get(code) or {}
        px = q.get("price")
        prev = q.get("prev_close")
        chg = None
        try:
            if px is not None and prev:
                chg = (float(px) / float(prev) - 1) * 100
        except (TypeError, ValueError):
            chg = None
        rows.append((name, float(px) if px is not None else None, chg))
    return rows


def fetch_sector_context(full):
    """个股所属行业板块指数上下文。

    返回 (板块名, {date: 当日涨跌%}, 板块今日涨跌%)；失败返回 (None, {}, None)。
    带 30 分钟缓存：板块日内变化不大，命中缓存零耗时。
    v7.4.0：仅 A 股适用（东财 secid 为沪深口径）——hk/us/fut/crypto 直接跳过，
    避免每轮分析发出无效请求并在日志里报 NoneType 警告。
    """
    if _market_of(full) != "cn":
        return None, {}, None
    now = time.time()
    with _STATE_LOCK:
        hit = _SECTOR_CACHE.get(full)
        if hit and now - hit[0] < _SECTOR_CACHE_TTL:
            return hit[1]
    if not _cb_ok("东财板块"):
        # 东财板块接口熔断期内：板块上下文不是必需项，直接跳过省时
        return None, {}, None
    UT = "fa5fd1943c7b386f172d6893dbfba10b"
    hdr = {"User-Agent": "Mozilla/5.0",
           "Referer": "https://quote.eastmoney.com/"}

    def get(u, timeout=4):
        # 东财接口对部分网络直连被重置：按 URL 类型做主机轮询容灾；
        # 有些主机会返回 200 的反爬 HTML 页，需校验内容是 JSON
        if "push2his" in u:
            hosts = ("push2delay.eastmoney.com", "push2his.eastmoney.com",
                     "92.push2his.eastmoney.com")
            base = "push2his.eastmoney.com"
        else:
            hosts = ("push2delay.eastmoney.com", "push2.eastmoney.com",
                     "push2his.eastmoney.com")
            base = "push2.eastmoney.com"
        last = None
        for host in hosts:
            uu = u.replace(base, host)
            try:
                txt = _http_get(uu, retries=1, timeout=timeout,
                                headers=dict(hdr), src_name="东财板块")
                txt = txt.lstrip("\ufeff")
                if txt.lstrip().startswith("{"):
                    return txt
                last = RuntimeError("反爬HTML页")
                log.debug("板块接口 %s 返回非JSON", host)
            except Exception as e:
                last = e
                log.debug("板块接口 %s 失败: %s", host, e)
        raise last

    try:
        global _BK_LIST_CACHE, _BK_LIST_TS
        code = full[2:]
        mkt = "1" if full.startswith("sh") else "0"
        # 1) 个股行业名
        u = (f"https://push2.eastmoney.com/api/qt/stock/get"
             f"?secid={mkt}.{code}&fields=f127&ut={UT}")
        ind_name = json.loads(get(u))["data"].get("f127")
        if not ind_name:
            return None, {}, None
        # 2) 行业板块列表（分页，全局缓存 30 分钟），按名称匹配 BK 代码
        bk_code = None
        with _STATE_LOCK:
            if _BK_LIST_CACHE and now - _BK_LIST_TS < _SECTOR_CACHE_TTL:
                bk_code = _BK_LIST_CACHE.get(ind_name)
            else:
                new_bk = {}
                for pn in (1, 2, 3):
                    u = (f"https://push2.eastmoney.com/api/qt/clist/get"
                         f"?pn={pn}&pz=100&po=1&np=1&fltt=2&invariant=0"
                         f"&fields=f12,f14&fs=m:90+t:2&ut={UT}")
                    diff = json.loads(get(u)).get("data", {}).get("diff") or {}
                    items = list(diff.values()) if isinstance(diff, dict) else diff
                    for it in items:
                        new_bk[it.get("f14")] = it.get("f12")
                    if len(items) < 100:
                        break
                _BK_LIST_CACHE = new_bk
                _BK_LIST_TS = now
                bk_code = _BK_LIST_CACHE.get(ind_name)
        if not bk_code:
            return ind_name, {}, None
        # 3) 板块日K（收盘价）—— 必须带 ut，否则部分主机返回反爬页
        u = (f"https://push2his.eastmoney.com/api/qt/stock/kline/get"
             f"?secid=90.{bk_code}&fields1=f1,f2,f3&fields2=f51,f53"
             f"&klt=101&fqt=0&beg=20240101&end=20500101&ut={UT}")
        kl = json.loads(get(u, timeout=8))["data"]["klines"]
        bars = [(s.split(",")[0], float(s.split(",")[1])) for s in kl]
        if not bars:
            # 部分板块指数日K在部分主机返回空：降级取今日板块涨跌幅
            # （历史留空，评分按缺数据处理）
            u3 = (f"https://push2.eastmoney.com/api/qt/clist/get"
                  f"?pn=1&pz=100&po=1&np=1&fltt=2&invariant=0"
                  f"&fields=f12,f14,f3&fs=m:90+t:2&ut={UT}")
            diff = (json.loads(get(u3, timeout=8)).get("data") or {}).get(
                "diff") or {}
            items = list(diff.values()) if isinstance(diff, dict) else diff
            today_chg = None
            for it in items:
                if it.get("f12") == bk_code and it.get("f3") is not None:
                    today_chg = float(it["f3"])
                    break
            log.info("板块 %s(%s) 日K为空，降级仅用今日涨跌 %s",
                     ind_name, bk_code, today_chg)
            with _STATE_LOCK:
                _SECTOR_CACHE[full] = (time.time(),
                                       (ind_name, {}, today_chg))
            return ind_name, {}, today_chg
        if len(bars) < 2:
            log.info("板块 %s(%s) 日K数据不足2天", ind_name, bk_code)
            return ind_name, {}, None
        chg_by_date = {
            b[0]: (b[1] / a[1]) * 100 - 100
            for a, b in zip(bars, bars[1:])
        }
        today_chg = chg_by_date.get(bars[-1][0])
        with _STATE_LOCK:
            _SECTOR_CACHE[full] = (time.time(),
                                   (ind_name, chg_by_date, today_chg))
        return ind_name, chg_by_date, today_chg
    except Exception as e:
        # 东财整域故障时属预期失败，降噪为单行（板块上下文缺失不影响主预测）
        log.warning("fetch_sector_context 失败 %s（忽略）: %s", full, e)
        return None, {}, None


def _fetch_quote_tencent(full):
    f = http_get(QT_URL + full).split("~")
    if len(f) < 35 or not f[3]:
        raise ValueError("腾讯未查询到该股票")

    def _fv(i):                 # v6.3.0：换手率/动态PE/PB（缺失为 "-"）
        try:
            v = f[i].strip()
            return float(v) if v and v != "-" else None
        except (ValueError, IndexError):
            return None

    return {"name": f[1], "price": float(f[3]), "prev_close": float(f[4]),
            "open": float(f[5]), "high": float(f[33]), "low": float(f[34]),
            "time": f[30], "turnover": _fv(38), "pe": _fv(39), "pb": _fv(46)}


def _fetch_quote_sina(full):
    """新浪行情快照（GBK，需带 Referer）。字段与腾讯同序：
    name/open/prev_close/price/high/low/date/time。"""
    txt = _http_get("https://hq.sinajs.cn/list=" + full, retries=2,
                    timeout=10, decode="gbk",
                    headers={"Referer": "https://finance.sina.com.cn/"},
                    src_name="新浪行情")
    body = txt.split('"')[1] if '"' in txt else ""
    f = body.split(",")
    if len(f) < 32 or not f[3] or float(f[3] or 0) <= 0:
        raise ValueError("新浪未查询到该股票")
    # 修复：单只快照此前只取 f[31]（HH:MM:SS，无日期），与批量版 _batch_sina
    # 不一致；腾讯失败回退新浪时 prompt 显示"快照15:00:03"，analyze 据
    # snap_d<today 误判 stale_snap，把当日数据错标成上一交易日（AI 读错日期）。
    # 统一拼成 YYYYMMDDHHMMSS（f[30]=日期, f[31]=时间），与腾讯/批量同口径。
    tstr = ""
    if len(f) > 31 and f[30]:
        tstr = f[30].replace("-", "") + f[31].replace(":", "")
    return {"name": f[0], "price": float(f[3]), "prev_close": float(f[2]),
            "open": float(f[1]), "high": float(f[4]), "low": float(f[5]),
            "time": tstr or f[31]}


def _fetch_quote_em(full):
    """东财 ulist 行情快照（push2 整域故障时通常也挂，作末位兜底）。"""
    secid = _code_to_em(full)
    if not secid:
        raise ValueError("不支持的市场")
    u = ("https://push2.eastmoney.com/api/qt/ulist.np/get"
         f"?secids={secid}&fltt=2&invt=2"
         f"&fields=f2,f12,f14,f15,f16,f17,f18,f124&ut={UT}")
    d = json.loads(_http_get(
        u, retries=2, timeout=8,
        headers={"Referer": "https://quote.eastmoney.com/"},
        src_name="东财行情"))
    diff = (d.get("data") or {}).get("diff") or {}
    it = (list(diff.values())[0] if isinstance(diff, dict)
          else (diff[0] if diff else None))
    if not it or it.get("f2") in (None, "-"):
        raise ValueError("东财未查询到该股票")
    try:
        # f124 为最后行情时间戳（秒），保留完整日期供休市/盘前判定
        qtime = time.strftime("%Y%m%d%H%M%S",
                              time.localtime(float(it.get("f124"))))
    except (TypeError, ValueError, OSError):
        qtime = time.strftime("%Y%m%d%H%M%S")
    return {"name": it.get("f14") or full, "price": float(it["f2"]),
            "prev_close": float(it.get("f18") or 0),
            "open": float(it.get("f17") or 0),
            "high": float(it.get("f15") or 0),
            "low": float(it.get("f16") or 0),
            "time": qtime}


def fetch_quote(full):
    """行情快照多源容灾：腾讯 → 新浪 → 东财，任一成功即返回。
    v6.6.5：hk/us/fu/crypto 走 Yahoo 快照（多市场）。"""
    if _market_of(full) != "cn":
        return fetch_market_quote(full)
    last = None
    # v7.5.84：Fuyao 快照提为 cn 首选（限流宽、字段齐全；未配 Key 自动跳过）
    quote_srcs = []
    if _fuyao_ready():
        quote_srcs.append(("Fuyao行情", _fetch_quote_fuyao))
    quote_srcs += [("腾讯行情", _fetch_quote_tencent),
                   ("新浪行情", _fetch_quote_sina),
                   ("东财行情", _fetch_quote_em)]
    for name, fetcher in quote_srcs:
        try:
            q = fetcher(full)
            if full == "sh000001":
                _note_index_snap(q.get("time"))    # 休市判定锚
            return q
        except Exception as e:
            last = e
            log.debug("%s失败 %s: %s", name, full, e)
    raise RuntimeError(f"所有行情源均失败: {last}")


# ---- 盘口 / 集合竞价（v7.0.2）：腾讯五档 + 新浪兜底 ----
_ORDER_BOOK_CACHE = {}
_ORDER_BOOK_LOCK = threading.Lock()
_ORDER_BOOK_TTL = 3.0


def _parse_cn_phase(txt, open_px):
    """根据行情时间判定交易阶段；返回 (phase, auction)。"""
    s = (txt or "").strip()
    hhmm = s[8:12] if len(s) >= 12 else ""
    if not hhmm:
        hhmm = time.strftime("%H%M")
    if "0915" <= hhmm < "0925":
        return "集合竞价", True
    if "0925" <= hhmm < "0930":
        return "竞价撮合", True
    if "1457" <= hhmm <= "1500":
        return "收盘竞价", True
    if "0930" <= hhmm < "1130" or "1300" <= hhmm < "1457":
        return "连续竞价", False
    if "1130" <= hhmm < "1300":
        return "午间休市", False
    return ("开盘前" if (open_px or 0) <= 0 else "已收盘"), False


def _order_book_tencent(full):
    txt = http_get(QT_URL + full, retries=1)
    body = txt.split('"')[1] if '"' in txt else ""
    f = body.split("~")
    if len(f) < 30 or not f[3]:
        raise ValueError("腾讯盘口为空")

    def fv(i):
        try:
            v = f[i].strip()
            return float(v) if v and v != "-" else 0.0
        except (ValueError, IndexError):
            return 0.0

    bids = [(fv(9 + i * 2), fv(10 + i * 2)) for i in range(5)]
    asks = [(fv(19 + i * 2), fv(20 + i * 2)) for i in range(5)]
    bids = [x for x in bids if x[0] > 0]
    asks = [x for x in asks if x[0] > 0]
    price, prev = fv(3), fv(4)
    open_px = fv(5)
    phase, auction = _parse_cn_phase(f[30] if len(f) > 30 else "", open_px)
    bv = sum(v for _p, v in bids)
    av = sum(v for _p, v in asks)
    wei = (bv - av) / (bv + av) * 100 if (bv + av) else 0.0
    return {
        "code": full, "name": f[1], "price": price, "prev_close": prev,
        "open": open_px, "high": fv(33), "low": fv(34),
        "time": f[30] if len(f) > 30 else "", "phase": phase,
        "auction": auction, "bids": bids, "asks": asks,
        "bid_vol": bv, "ask_vol": av, "wei_bi": wei,
        "vol": fv(6), "amount": fv(37),
        "limit_up": fv(47), "limit_down": fv(48),
    }


def _order_book_sina(full):
    txt = _http_get("https://hq.sinajs.cn/list=" + full, retries=1, timeout=6,
                    decode="gbk",
                    headers={"Referer": "https://finance.sina.com.cn/"},
                    src_name="新浪盘口")
    body = txt.split('"')[1] if '"' in txt else ""
    f = body.split(",")
    if len(f) < 30 or not f[3] or float(f[3] or 0) <= 0:
        raise ValueError("新浪盘口为空")

    def fv(i):
        try:
            return float(f[i] or 0)
        except (ValueError, IndexError):
            return 0.0

    bids = [(fv(11 + i * 2), fv(10 + i * 2)) for i in range(5)]
    asks = [(fv(21 + i * 2), fv(20 + i * 2)) for i in range(5)]
    bids = [x for x in bids if x[0] > 0]
    asks = [x for x in asks if x[0] > 0]
    price, prev = fv(3), fv(2)
    open_px = fv(1)
    phase, auction = _parse_cn_phase(f[31] if len(f) > 31 else "", open_px)
    bv = sum(v for _p, v in bids)
    av = sum(v for _p, v in asks)
    return {
        "code": full, "name": f[0], "price": price, "prev_close": prev,
        "open": open_px, "high": fv(4), "low": fv(5),
        "time": f[31] if len(f) > 31 else "", "phase": phase,
        "auction": auction, "bids": bids, "asks": asks,
        "bid_vol": bv, "ask_vol": av,
        "wei_bi": (bv - av) / (bv + av) * 100 if (bv + av) else 0.0,
        "vol": fv(8), "amount": fv(9),
        "limit_up": 0.0, "limit_down": 0.0,
    }


# ---- v7.5.28 全市场盘口：加密/期货/港股/美股 ----

def _ob_prev_from_db(full):
    """昨收兜底：本地日K最近已完成收盘（depth 类源不带昨收）。"""
    try:
        with db_conn() as conn:
            r = conn.execute(
                "SELECT close FROM daily_bars WHERE code=? "
                "ORDER BY date DESC LIMIT 1", (full,)).fetchone()
        return float(r[0]) if r else 0.0
    except Exception:
        return 0.0


def _order_book_crypto(full):
    """加密五档：币安公共 depth（vision 数据域优先，免 key），OKX 兜底。
    现价=买一卖一中点；24hr ticker 补开高低/昨收（best-effort）。"""
    sym = _binance_symbol(full)
    last = None
    d = None
    for host in ("https://data-api.binance.vision", "https://api.binance.com"):
        try:
            d = json.loads(_http_get(
                host + f"/api/v3/depth?symbol={sym}&limit=10",
                retries=1, timeout=8))
            if d.get("bids") or d.get("asks"):
                break
        except Exception as e:        # noqa: BLE001
            last = e
            d = None
    src = "币安depth"
    if not d:
        # OKX 兜底：BTC-USDT 形式
        inst = (sym[:-4] + "-USDT") if sym.endswith("USDT") else sym
        try:
            j = json.loads(_http_get(
                "https://www.okx.com/api/v5/market/books?instId="
                + inst + "&sz=5", retries=1, timeout=8))
            dd = (j.get("data") or [{}])[0]
            d = {"bids": dd.get("bids"), "asks": dd.get("asks")}
            src = "OKXdepth"
        except Exception as e:        # noqa: BLE001
            raise RuntimeError(f"加密盘口全失败: {last or e}")
    bids = [(float(p), float(v)) for p, v in (d.get("bids") or [])[:5]]
    asks = [(float(p), float(v)) for p, v in (d.get("asks") or [])[:5]]
    if not bids and not asks:
        raise RuntimeError("加密盘口为空")
    price = ((bids[0][0] + asks[0][0]) / 2 if bids and asks
             else (bids or asks)[0][0])
    open_px = high = low = prev = 0.0
    try:
        t = json.loads(_http_get(
            "https://data-api.binance.vision/api/v3/ticker/24hr?symbol="
            + sym, retries=1, timeout=6))
        price = float(t.get("lastPrice") or price)
        open_px = float(t.get("openPrice") or 0)
        high = float(t.get("highPrice") or 0)
        low = float(t.get("lowPrice") or 0)
        prev = float(t.get("prevClosePrice") or 0)
    except Exception:                 # noqa: BLE001 - ticker 仅补充展示
        pass
    if prev <= 0:
        prev = _ob_prev_from_db(full)
    bv = sum(v for _p, v in bids)
    av = sum(v for _p, v in asks)
    return {"code": full, "name": sym, "price": price, "prev_close": prev,
            "open": open_px, "high": high, "low": low,
            "time": time.strftime("%Y%m%d%H%M%S", time.gmtime()),
            "phase": "7×24 UTC", "auction": False,
            "bids": bids, "asks": asks, "bid_vol": bv, "ask_vol": av,
            "wei_bi": (bv - av) / (bv + av) * 100 if (bv + av) else 0.0,
            "vol": 0.0, "amount": 0.0, "limit_up": 0.0, "limit_down": 0.0,
            "src": src, "unit": "币"}


def _order_book_fut(full):
    """国内期货盘口：新浪 nf_ 尾部多档（买价<最新<卖价分类，最多各5档）。
    中金所（IF/IH/IC/IM/国债）布局不同无档 → 空盘口如实提示。"""
    sym = full[2:].upper()
    txt = _http_get("https://hq.sinajs.cn/list=nf_" + sym, retries=1,
                    timeout=6, decode="gbk",
                    headers={"Referer": "https://finance.sina.com.cn/"},
                    src_name="新浪期货盘口")
    body = txt.split('"')[1] if '"' in txt else ""
    f = body.split(",")
    if len(f) < 15 or not f[8]:
        raise ValueError("新浪期货盘口为空")

    def fv(i):
        try:
            return float(f[i] or 0)
        except (ValueError, IndexError):
            return 0.0
    price = fv(8)
    pairs = []
    i = 28
    while i + 1 < len(f):
        try:
            p, v = float(f[i] or 0), float(f[i + 1] or 0)
        except ValueError:
            break
        if p <= 0:
            break
        pairs.append((p, v))
        i += 2
    bids = sorted((x for x in pairs if x[0] < price),
                  key=lambda x: -x[0])[:5]
    asks = sorted((x for x in pairs if x[0] > price),
                  key=lambda x: x[0])[:5]
    bv = sum(v for _p, v in bids)
    av = sum(v for _p, v in asks)
    return {"code": full, "name": f[0], "price": price,
            "prev_close": fv(10), "open": fv(2), "high": fv(3),
            "low": fv(4), "time": (f[17] + " " + f[1]) if len(f) > 17 else "",
            "phase": "盘中" if _market_live_session("futures") else "休市",
            "auction": False, "bids": bids, "asks": asks,
            "bid_vol": bv, "ask_vol": av,
            "wei_bi": (bv - av) / (bv + av) * 100 if (bv + av) else 0.0,
            "vol": fv(13), "amount": 0.0,
            "limit_up": 0.0, "limit_down": 0.0,
            "src": "新浪期货", "unit": "手"}


def _order_book_tencent_market(full, prefix, mk):
    """港/美股：腾讯报价与 A股同布局的五档位（f9~f28）；休市/源无档时
    全 0 → 返回空 bids/asks，面板如实提示（不假装支持）。"""
    sym = (prefix + full[2:].zfill(5)) if mk == "hk" \
        else (prefix + full[2:].upper())
    txt = http_get(QT_URL + sym, retries=1)
    body = txt.split('"')[1] if '"' in txt else ""
    f = body.split("~")
    if len(f) < 35 or not f[3]:
        raise ValueError("腾讯港美股盘口为空")

    def fv(i):
        try:
            v = f[i].strip()
            return float(v) if v and v != "-" else 0.0
        except (ValueError, IndexError):
            return 0.0
    bids = [(fv(9 + i * 2), fv(10 + i * 2)) for i in range(5)]
    asks = [(fv(19 + i * 2), fv(20 + i * 2)) for i in range(5)]
    # 港股休市时 f[9] 等位是现价残留（量=0），过滤零量档防假盘口
    bids = [x for x in bids if x[0] > 0 and x[1] > 0]
    asks = [x for x in asks if x[0] > 0 and x[1] > 0]
    bv = sum(v for _p, v in bids)
    av = sum(v for _p, v in asks)
    return {"code": full, "name": f[1], "price": fv(3),
            "prev_close": fv(4), "open": fv(5), "high": fv(33),
            "low": fv(34), "time": f[30] if len(f) > 30 else "",
            "phase": "盘中" if _market_live_session(mk) else "休市",
            "auction": False, "bids": bids, "asks": asks,
            "bid_vol": bv, "ask_vol": av,
            "wei_bi": (bv - av) / (bv + av) * 100 if (bv + av) else 0.0,
            "vol": fv(6), "amount": fv(37),
            "limit_up": 0.0, "limit_down": 0.0,
            "src": "腾讯" + ("港股" if mk == "hk" else "美股"),
            "unit": "股"}


def _order_book_hk(full):
    return _order_book_tencent_market(full, "hk", "hk")


def _order_book_us(full):
    return _order_book_tencent_market(full, "us", "us")


def fetch_order_book(full, ttl=_ORDER_BOOK_TTL):
    """盘口（v7.5.28 全市场）：A股五档+集合竞价（腾讯→新浪）；加密=币安
    depth 五档（OKX 兜底）；期货=新浪 nf_ 多档；港/美=腾讯报价五档位
    （休市/源无盘口时为空，面板如实提示）。3s 缓存，失败回退过期缓存。

    auction=True 时 price 为竞价参考价、open 可能仍为 0；盘中 open 即
    当日开盘集合竞价成交价，vol 为集合竞价成交量（手）。"""
    full = normalize_code(full)
    mk = _market_of(full)
    chains = {"cn": (_order_book_tencent, _order_book_sina),
              "crypto": (_order_book_crypto,),
              "futures": (_order_book_fut,),
              "hk": (_order_book_hk,),
              "us": (_order_book_us,)}
    fns = chains.get(mk)
    if not fns:
        raise ValueError(f"盘口不支持市场 {mk}")
    now = time.time()
    with _ORDER_BOOK_LOCK:
        hit = _ORDER_BOOK_CACHE.get(full)
        if hit and now - hit.get("ts", 0) < ttl:
            return hit
    last = None
    for fn in fns:
        try:
            d = fn(full)
            d["ts"] = now
            with _ORDER_BOOK_LOCK:
                _ORDER_BOOK_CACHE[full] = d
            return d
        except Exception as e:
            last = e
    if hit:
        return hit
    raise RuntimeError(f"盘口获取失败: {last}")


# ---- 涨跌停股（盘口侧栏；v7.3.3）----
# 主源东财涨停/跌停池（push2ex，含封板时间/连板数/总家数），失败回退
# clist 涨跌幅排序 + 本地按板块/ST 涨停价过滤。缓存 60s，失败回退上一轮。
_ZT_UT = "7eea3edcaed734bea9cbfc24409ed989"
_ZT_CACHE = {"ts": 0.0, "data": None}
_ZT_LOCK = threading.Lock()
_ZT_TTL = 60.0


def _zt_full_code(code):
    """涨停池 6 位代码 → 项目 full code（sh/sz/bj）。"""
    code = str(code or "")
    if code.startswith("6"):
        return "sh" + code
    if code.startswith(("4", "8", "9")):
        return "bj" + code
    return "sz" + code


def _zt_pool(kind, n, date):
    """东财涨停/跌停池：返回 (rows, total, qdate)。"""
    path = "getTopicZTPool" if kind == "up" else "getTopicDTPool"
    sort = "fbt:asc" if kind == "up" else "fund:desc"
    u = (f"https://push2ex.eastmoney.com/{path}?ut={_ZT_UT}"
         f"&dpt=wz.ztzt&Pageindex=0&pagesize={n}"
         f"&sort={sort}&date={date}")
    raw = _http_get(u, retries=2, timeout=8,
                    headers={"Referer": "https://quote.eastmoney.com/"},
                    src_name="东财涨跌停")
    d = json.loads(raw)
    if d.get("rc") not in (0, None):
        raise RuntimeError(f"东财涨跌停 rc={d.get('rc')}")
    box = d.get("data") or {}
    rows = []
    for it in (box.get("pool") or [])[:n]:
        code = str(it.get("c") or "")
        if len(code) != 6:
            continue
        rows.append({
            "code": _zt_full_code(code),
            "name": it.get("n") or code,
            "pct": float(it.get("zdp") or 0.0),
            "boards": it.get("lbc"),
        })
    total = box.get("tc")
    return rows, int(total if total is not None else len(rows)), \
        str(box.get("qdate") or date)


def _zt_clist_fallback(n):
    """涨停池不可用时：按 f3 排序取前 100，再按板块涨停价精确过滤。"""
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
    hosts = ("https://push2delay.eastmoney.com",
             "https://push2.eastmoney.com",
             "http://push2.eastmoney.com")
    today = time.strftime("%Y-%m-%d")
    out = {"up": [], "down": []}
    for po, direction in ((1, "up"), (0, "down")):
        u = ("/api/qt/clist/get?pn=1&pz=100&po=" + str(po) +
             "&np=1&fltt=2&invt=2&fid=f3&fs=" + fs +
             f"&fields=f2,f3,f12,f14,f18&ut={UT}")
        diff = []
        for host in hosts:
            try:
                d = json.loads(_http_get(
                    host + u, retries=1, timeout=8,
                    headers={"Referer": "https://quote.eastmoney.com/"},
                    src_name="东财涨跌停"))
                diff = (d.get("data") or {}).get("diff") or []
                if isinstance(diff, dict):
                    diff = list(diff.values())
                if diff:
                    break
            except Exception:
                continue
        for it in diff:
            code = str(it.get("f12") or "")
            if len(code) != 6:
                continue
            full = _zt_full_code(code)
            name = it.get("f14") or code
            lim = _limit_pct(full, name, today)
            try:
                px = float(it.get("f2") or 0)
                prev = float(it.get("f18") or 0)
            except (TypeError, ValueError):
                continue
            if not lim or px <= 0 or prev <= 0:
                continue
            if direction == "up":
                hit_px = prev * (1 + lim / 100.0)
                ok = px >= round(hit_px + 1e-8, 2) - 0.005
            else:
                hit_px = prev * (1 - lim / 100.0)
                ok = px <= round(hit_px + 1e-8, 2) + 0.005
            if ok:
                out[direction].append({
                    "code": full, "name": name,
                    "pct": (px / prev - 1) * 100, "boards": None})
        out[direction].sort(key=lambda x: x["pct"],
                            reverse=(direction == "up"))
    return {
        "up": out["up"][:n], "down": out["down"][:n],
        "n_up": len(out["up"]), "n_down": len(out["down"]),
        "qdate": time.strftime("%Y%m%d"), "stale": False, "approx": True,
    }


def fetch_limit_stocks(limit_n=30, ttl=_ZT_TTL):
    """A股涨跌停股（60s 缓存；东财涨停池优先，clist 过滤兜底）。

    返回 {up/down:[{code,name,pct,boards}], n_up, n_down, qdate, stale}；
    网络全失败时返回上一轮缓存并标 stale，无缓存返回 None。"""
    now = time.time()
    with _ZT_LOCK:
        hit = _ZT_CACHE["data"]
        hit_ts = _ZT_CACHE["ts"]
    if hit and now - hit_ts < ttl:
        return hit

    today = time.strftime("%Y%m%d")
    data = None
    try:
        up, n_up, qd = _zt_pool("up", limit_n, today)
        down, n_down, qd2 = _zt_pool("down", limit_n, today)
        data = {"up": up, "down": down, "n_up": n_up,
                "n_down": n_down, "qdate": qd2 or qd, "stale": False,
                "approx": False}
        if not up and not down:
            if n_up or n_down:
                raise RuntimeError("涨跌停池有总数无明细")
            # 盘前/节假日当天池为空：回退最近交易日池（指数快照/库内锚）
            prev = _LAST_INDEX_SNAP_DATE[0] or \
                _index_last_td().replace("-", "")
            if prev and prev < today:
                up, n_up, qd = _zt_pool("up", limit_n, prev)
                down, n_down, qd2 = _zt_pool("down", limit_n, prev)
                data = {"up": up, "down": down, "n_up": n_up,
                        "n_down": n_down, "qdate": qd2 or qd,
                        "stale": False, "approx": False}
    except Exception as e:
        log.debug("涨跌停池获取失败，回退 clist: %s", e)
        try:
            data = _zt_clist_fallback(limit_n)
        except Exception as e2:
            log.debug("涨跌停 clist 兜底失败: %s", e2)

    if data is not None:
        with _ZT_LOCK:
            _ZT_CACHE["ts"], _ZT_CACHE["data"] = now, data
        return data
    if hit:
        return {**hit, "stale": True}
    return None


def _batch_tencent(codes):
    """腾讯批量行情。v6.2.4：附带 换手率(38)/动态PE(39)/PB(46) 快照字段。"""
    raw = http_get(QT_URL + ",".join(codes))
    out = {}

    def _fv(f, i):
        try:
            v = f[i].strip()
            return float(v) if v and v != "-" else None
        except (ValueError, IndexError):
            return None

    for seg in raw.split(";"):
        seg = seg.strip()
        if "=" not in seg or "~" not in seg:
            continue
        code = seg.split("=")[0].strip().replace("v_", "", 1).lower()
        f = seg.split("~")
        if len(f) < 35 or not f[3]:
            continue
        try:
            out[code] = {"name": f[1], "price": float(f[3]),
                         "prev_close": float(f[4]), "open": float(f[5]),
                         "high": float(f[33]), "low": float(f[34]),
                         "chg": float(f[32]), "time": f[30],
                         "turnover": _fv(f, 38), "pe": _fv(f, 39),
                         "pb": _fv(f, 46)}
        except ValueError:
            continue
    return out


def _batch_sina(codes):
    txt = _http_get("https://hq.sinajs.cn/list=" + ",".join(codes),
                    retries=2, timeout=10, decode="gbk",
                    headers={"Referer": "https://finance.sina.com.cn/"},
                    src_name="新浪行情")
    out = {}
    for line in txt.split(";"):
        if '"' not in line:
            continue
        code = (line.split("=")[0].strip()
                .replace("var hq_str_", "").lower())
        f = line.split('"')[1].split(",")
        if not code or len(f) < 6 or not f[3]:
            continue
        try:
            price = float(f[3])
            prev = float(f[2] or 0)
            op = float(f[1] or 0)
            high = float(f[4] or 0)
            low = float(f[5] or 0)
        except ValueError:
            continue
        if price <= 0:
            continue
        tstr = ""
        if len(f) > 31 and f[30]:
            tstr = f[30].replace("-", "") + f[31].replace(":", "")
        out[code] = {"name": f[0], "price": price,
                     "prev_close": prev, "open": op,
                     "high": high, "low": low,
                     "chg": (price / prev * 100 - 100) if prev else 0.0,
                     "time": tstr}
    return out


def refresh_valuation_tx(progress=None, batch=60, only_missing=False):
    """v6.2.4：用腾讯行情批量刷新 stocks 表 换手率/动态PE/PB 快照。

    EM push2 clist 的备用通道（整域故障时估值快照仍可更新）；
    only_missing=True 只补 pe 为空的代码（EM 刷新后自动补缺用）。
    返回更新只数。"""
    sql = "SELECT code FROM stocks WHERE code NOT LIKE 'bj%'"
    if only_missing:
        sql += " AND pe IS NULL"
    with db_conn() as conn:
        codes = [r[0] for r in conn.execute(sql).fetchall()]
    n_ok = 0
    for i in range(0, len(codes), batch):
        chunk = codes[i:i + batch]
        try:
            d = fetch_batch_quotes(chunk)
        except Exception:
            d = {}
        rows = [(q.get("turnover"), q.get("pe"), q.get("pb"), c)
                for c, q in d.items()
                if q.get("pe") is not None or q.get("turnover") is not None]
        if rows:
            with db_conn(commit=True) as conn:
                conn.executemany(
                    "UPDATE stocks SET turnover=?, pe=?, pb=? WHERE code=?",
                    rows)
            n_ok += len(rows)
        if progress and (i // batch) % 10 == 0:
            progress(f"估值快照 {min(i + batch, len(codes))}/{len(codes)} "
                     f"(更新 {n_ok})")
    if progress:
        progress(f"估值快照完成：更新 {n_ok}/{len(codes)} 只")
    return n_ok


def _quote_complete(q):
    """快照是否含完整 OHLC 字段（批量行情曾只写现价/涨幅，
    污染共享 quote_cache 后会让 AI 上下文/报告取值 KeyError）。"""
    return (isinstance(q, dict)
            and all(q.get(k) is not None
                    for k in ("price", "prev_close", "open", "high", "low")))


def _quote_ensure(q, fallback_px=0.0):
    """补齐快照缺失/非法的 OHLC 字段，避免下游格式化与提示词崩溃。"""
    q = dict(q or {})
    px = q.get("price")
    try:
        px = float(px) if px is not None else float(fallback_px or 0)
    except (TypeError, ValueError):
        px = float(fallback_px or 0)
    if px <= 0:
        px = float(fallback_px or 0)
    q["price"] = px
    for k in ("prev_close", "open", "high", "low"):
        try:
            v = float(q.get(k))
        except (TypeError, ValueError):
            v = 0.0
        if v <= 0:
            v = px
        q[k] = v
    q.setdefault("name", "")
    q.setdefault("time", "")
    return q


def fetch_batch_quotes(codes, ttl=_IDX_QUOTE_TTL):
    """批量行情快照（自选池名称/指数栏用）：缓存优先，网络兜底，无网则降级。

    对每只股票先查内存/数据库缓存；仅缓存缺失或过期才参与网络请求。
    网络失败时返回已有缓存（可能滞后），绝不直接返回空字典导致界面空白。
    """
    codes = [c for c in codes if c]
    if not codes:
        return {}
    now = time.time()
    out = {}
    need_fetch = []
    # 1) 内存缓存
    with _STATE_LOCK:
        for c in codes:
            hit = _IDX_QUOTE_CACHE.get(c)
            if hit and now - hit[0] < ttl and _quote_complete(hit[1]):
                out[c] = hit[1]
            else:
                need_fetch.append(c)
    # 2) 数据库持久缓存
    still_need = []
    for c in need_fetch:
        ts, cached = _quote_cache_get(c)
        if ts and now - ts < ttl * 4:
            out[c] = cached
            # 旧版批量源只缓存现价/涨幅（无 OHLC），视为未命中以便补齐
            if now - ts < ttl and _quote_complete(cached):
                continue
        still_need.append(c)
    if not still_need:
        return out
    # 3) 网络批量拉取（只拉缺失/过期的）
    fetched = {}
    last = None
    if any(_market_of(c) != "cn" for c in still_need):
        # v6.6.5 多市场：腾讯批量仅支持 cn（hk/us 需逐只），走市场路由缓存
        for c in still_need:
            try:
                fetched[c] = fetch_quote_cached(c)
            except Exception as e:
                last = e
        if not fetched:
            fetched = {}
    else:
        # v7.5.84：Fuyao 批量快照提为首选（400码/请求、4 并发；缺哪只由
        # 后续源补），未配 Key 自动跳过。
        batch_srcs = []
        if _fuyao_ready():
            batch_srcs.append(_batch_fuyao)
        batch_srcs += [_batch_tencent, _batch_sina]
        fetched = {}
        for fetcher in batch_srcs:
            missing = [c for c in still_need if c not in fetched]
            if not missing:
                break
            try:
                fetched.update(fetcher(missing) or {})
            except Exception as e:
                last = e
                continue
    if fetched:
        with _STATE_LOCK:
            for c, q in fetched.items():
                _IDX_QUOTE_CACHE[c] = (now, q)
        for c, q in fetched.items():
            _quote_cache_set(c, q)
        out.update(fetched)
        if "sh000001" in fetched:
            _note_index_snap(fetched["sh000001"].get("time"))
        return out
    # 4) 网络全失败：只要有缓存就返回缓存，否则记录日志
    if out:
        log.debug("批量行情全失败，降级返回 %d/%d 只缓存: %s",
                  len(out), len(codes), last)
        return out
    log.debug("批量行情全失败且无缓存: %s", last)
    return {}


def _quote_cache_get(full):
    """读取行情快照持久化缓存，返回 (ts, dict) 或 (None, None)。"""
    try:
        with db_conn() as conn:
            r = conn.execute(
                "SELECT ts, data FROM quote_cache WHERE code=?",
                (full,)).fetchone()
        if r:
            return float(r[0]), json.loads(r[1])
    except Exception:
        log.debug("quote_cache 读取失败 %s", full, exc_info=True)
    return None, None


def _quote_cache_set(full, data):
    """持久化行情快照缓存（只写完整快照，避免污染共享缓存）。"""
    if not _quote_complete(data):
        log.debug("跳过不完整行情快照缓存 %s: %s", full,
                  sorted((data or {}).keys()) if isinstance(data, dict) else data)
        return
    try:
        with db_conn(commit=True) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO quote_cache(code,data,ts) VALUES(?,?,?)",
                (full, json.dumps(data, ensure_ascii=False), time.time()))
    except Exception:
        log.debug("quote_cache 写入失败 %s", full, exc_info=True)


def fetch_quote_cached(full: str, ttl=_IDX_QUOTE_TTL, persist=True):
    """带缓存的行情快照：内存 → 数据库 → 网络；无网络时优雅降级到缓存。

    所有行情快照调用应优先走本函数，避免盘中每次刷新都联网。
    persist=False 时只更新内存缓存（3 秒级 tick 用），避免高频写 SQLite。
    """
    now = time.time()
    hit = None
    with _STATE_LOCK:
        hit = _IDX_QUOTE_CACHE.get(full)
        if hit and now - hit[0] < ttl and _quote_complete(hit[1]):
            return hit[1]
    # 数据库持久化缓存（跨启动仍可用）
    ts, cached = _quote_cache_get(full)
    if ts and now - ts < ttl * 4 and _quote_complete(cached):
        with _STATE_LOCK:
            _IDX_QUOTE_CACHE[full] = (ts, cached)
        if now - ts < ttl:
            return cached
    try:
        q = fetch_quote(full)
    except Exception as e:
        # 网络失败：返回库内/内存旧缓存，避免界面空白（残缺快照由
        # 调用方 _quote_ensure 补齐 OHLC 后再展示）
        fallback = cached if cached is not None else (hit[1] if hit else None)
        if fallback is not None:
            log.debug("行情快照网络失败，降级缓存 %s: %s", full, e)
            return fallback
        raise
    with _STATE_LOCK:
        _IDX_QUOTE_CACHE[full] = (now, q)
    if persist:
        _quote_cache_set(full, q)
    return q


def _tick_quote_ttl(full):
    """当前股票的行情快照 TTL（v7.5.3；v7.5.27 多市场实时K线）。

    A 股交易时段 2.5 秒；crypto 7×24、港/美/期各自交易时段
    （_market_live_session）同样 3 秒级——配合 quant /api/live 按需补拉
    做到 行情图表式实时变动K线；休市/周末保持 60 秒。
    ini [predict] live_chart=0 关闭多市场实时（回 60 秒）。
    """
    mk = _market_of(full)
    if mk != "cn":
        if getattr(CFG, "LIVE_CHART", True) and _market_live_session(mk):
            return 3.0
        return _IDX_QUOTE_TTL
    hm = time.strftime("%H%M")
    if "0910" <= hm <= "1505" and _today_is_session() is not False:
        return 2.5
    return _IDX_QUOTE_TTL


# ================= 分时线（A股一个交易日；加密跨日滚动，v7.5.4） =================
# 数据源：腾讯 minute/query（今日/最近交易日 1 分钟：HHMM 价格 累计量 累计额）；
# 加密优先 Kraken 公共 OHLC（跨日滚动），港美期走 Yahoo 对应周期（v7.5.4）。
# 缓存：内存（盘中 60s TTL，收盘后当日定型）+ SQLite minute_cache（每代码
# 每个周期保留最近一次结果，离线可显示）。均价线 = 周期增量 VWAP
# （Σprice×Δvol / ΣΔvol，与量纲无关、必然落在当日价格区间内）。

_MINUTE_MEM = {}                # code[@interval] -> data dict（含 ts）
_MINUTE_TTL_LIVE = 60.0         # 盘中重拉间隔（秒）
_MINUTE_LOCK = threading.Lock()

# 分时周期（v7.5.4）：内部 interval -> (界面标签, 分钟数)。
_MINUTE_INTERVALS = {"1m": ("1分", 1), "5m": ("5分", 5),
                     "15m": ("15分", 15), "30m": ("30分", 30),
                     "60m": ("60分", 60)}
MINUTE_VIEWS = ("日K", "分时", "1分", "5分", "15分", "30分", "60分")
_MINUTE_VIEW_MAP = {"日K": (None, False), "分时": ("1m", False),
                    "1分": ("1m", True),
                    "5分": ("5m", True), "15分": ("15m", True),
                    "30分": ("30m", True), "60分": ("60m", True)}


def _minute_interval(interval):
    return interval if interval in _MINUTE_INTERVALS else "1m"


def _minute_view_parts(label):
    """界面选项 -> (interval, 是否蜡烛K)。"""
    return _MINUTE_VIEW_MAP.get(label or "分时", ("1m", False))


def _minute_cache_key(full, interval):
    """1 分钟沿用旧 key（兼容既有库），其它周期追加 @interval。"""
    interval = _minute_interval(interval)
    return full if interval == "1m" else f"{full}@{interval}"


def _minute_active():
    """是否可能产生新的分钟数据（9:15~15:05 且指数快照表明今日为交易日）。"""
    if not ("0915" <= time.strftime("%H%M") < "1505"):
        return False
    return _today_is_session() is not False


def _fetch_minute_tx(full):
    """腾讯分时原始数据：{"day","rows":[(hhmm,price,cum_vol,cum_amount)],
    "prev_close"}；失败抛异常。"""
    txt = _http_get("https://ifzq.gtimg.cn/appstock/app/minute/query?code="
                    + full, retries=1, timeout=8)
    d = (json.loads(txt).get("data") or {}).get(full) or {}
    inner = d.get("data") or {}
    day = str(inner.get("date") or "")
    rows = []
    for seg in inner.get("data") or []:
        p = seg.split()
        if len(p) < 3:
            continue
        try:
            rows.append((p[0], float(p[1]), float(p[2]),
                         float(p[3]) if len(p) > 3 else 0.0))
        except (ValueError, IndexError):
            continue
    prev = None
    qt = (d.get("qt") or {}).get(full) or []
    try:
        prev = float(qt[4])
    except (ValueError, IndexError, TypeError):
        prev = None
    if not rows or len(day) != 8:
        raise RuntimeError("分时数据为空")
    return {"day": f"{day[:4]}-{day[4:6]}-{day[6:8]}", "rows": rows,
            "prev_close": prev, "src": "tencent"}


def _fetch_minute_em(full):
    """东财分时 1 分钟（腾讯失败时接管）：OHLC/成交量更完整。

    返回与腾讯同构 rows[(hhmm, close, cum_vol, cum_amt)] + bars(OHLC)；
    v7.5.5 作为 A股分时第二源，复用熔断/代理/限流。
    """
    secid = _code_to_em(full)
    if not secid:
        raise RuntimeError("东财分时不支持该代码")
    if not _cb_ok("东财分时"):
        raise RuntimeError("东财分时熔断中")
    path = ("/api/qt/stock/trends2/get"
            f"?secid={secid}&fields1=f1,f2,f3,f4,f5,f6,f7,f8"
            "&fields2=f51,f52,f53,f54,f55,f56,f57,f58&iscr=0&ndays=1")
    hosts = ("push2his.eastmoney.com", "92.push2his.eastmoney.com")
    txt = None
    last = None
    for host in hosts:
        try:
            txt = _http_get(f"https://{host}{path}", retries=1, timeout=4,
                            headers={"Accept": "application/json"},
                            src_name="东财分时")
            break
        except Exception as e:
            last = e
    if txt is None:
        raise RuntimeError(f"东财分时请求失败: {last}")
    j = json.loads(txt)
    data = j.get("data") or {}
    trends = data.get("trends") or []
    rows, bars, cum, cum_amt = [], [], 0.0, 0.0
    day = ""
    for seg in trends:
        p = str(seg).split(",")
        if len(p) < 7 or len(p[0]) < 16:
            continue
        try:
            day = p[0][:10]
            hhmm = p[0][11:13] + p[0][14:16]
            o, c, h, l = (float(p[1]), float(p[2]),
                          float(p[3]), float(p[4]))
            vol, amt = float(p[5]), float(p[6])
        except (ValueError, IndexError):
            continue
        if c <= 0:
            continue
        cum += vol
        cum_amt += amt
        rows.append((hhmm, c, cum, cum_amt))
        bars.append({"t": hhmm, "open": o, "high": h, "low": l,
                     "close": c, "vol": vol})
    if len(rows) < 2 or len(day) != 10:
        raise RuntimeError("东财分时数据为空")
    try:
        prev = float(data.get("preClose"))
    except (TypeError, ValueError):
        prev = None
    return {"day": day, "rows": rows, "bars": bars, "prev_close": prev,
            "interval": "1m", "src": "eastmoney"}


def _minute_derive(rows):
    """分钟增量量（cum_vol 差分，负差分归零防毛刺）与 VWAP 均价序列。"""
    vols, avg = [], []
    pv = 0.0
    ca = cv_ = 0.0
    for _t, price, cumv, _a in rows:
        dv = max(0.0, cumv - pv)
        pv = cumv
        vols.append(dv)
        ca += price * dv
        cv_ += dv
        avg.append(ca / cv_ if cv_ > 0 else price)
    return vols, avg


def _minute_bars_from_rows(rows, vols=None):
    """无 OHLC 源时用分钟收盘价构造近似K（A股分时/旧缓存降级）。"""
    bars = []
    prev = None
    for i, row in enumerate(rows):
        try:
            t, price = str(row[0]), float(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        o = prev if prev is not None else price
        bars.append({"t": t, "open": o, "high": max(o, price),
                     "low": min(o, price), "close": price,
                     "vol": float(vols[i]) if vols and i < len(vols) else 0.0})
        prev = price
    return bars


def _cn_minute_bucket(t, step):
    """A股分钟时间串 -> 忽略午休的连续分钟序号 // step。"""
    try:
        hh, mm = int(str(t)[:2]), int(str(t)[2:4])
    except (TypeError, ValueError):
        return 0
    mins = hh * 60 + mm
    if 570 <= mins <= 690:              # 09:30~11:30
        pos = min(119, mins - 570)      # 11:30 归入 11:26~11:30 桶
    elif 780 <= mins <= 900:            # 13:00~15:00
        pos = 120 + min(119, mins - 780)  # 15:00 归入 14:56~15:00 桶
    else:
        pos = max(0, mins - 570)
    return pos // max(1, int(step))


def _aggregate_cn_minute(data, interval):
    """腾讯只有 1 分钟：按周期聚合成 OHLC，累计量保留给 _minute_derive。"""
    step = _MINUTE_INTERVALS[_minute_interval(interval)][1]
    if step <= 1:
        return data
    out, bars = [], []
    cur = None

    def _flush():
        if cur is None:
            return
        out.append((cur["t"], cur["close"], cur["cum"], cur["amt"]))
        bars.append({k: cur[k] for k in
                     ("t", "open", "high", "low", "close")})
        bars[-1]["vol"] = 0.0

    src_bars = data.get("bars") or []
    use_bars = len(src_bars) == len(data["rows"])
    for idx, (t, p, cum, amt) in enumerate(data["rows"]):
        o = h = l = p
        if use_bars:
            try:
                b = src_bars[idx]
                o, h, l = (float(b["open"]), float(b["high"]),
                           float(b["low"]))
            except (KeyError, TypeError, ValueError):
                pass
        bucket = _cn_minute_bucket(t, step)
        if cur is None or bucket != cur["bucket"]:
            _flush()
            cur = {"bucket": bucket, "t": str(t), "open": o, "high": h,
                   "low": l, "close": p, "cum": cum, "amt": amt}
        else:
            cur["high"] = max(cur["high"], h)
            cur["low"] = min(cur["low"], l)
            cur["close"] = p
            cur["cum"] = cum
            cur["amt"] = amt
    _flush()
    if not out:
        return data
    return {"day": data.get("day"), "rows": out, "bars": bars,
            "prev_close": data.get("prev_close"),
            "interval": _minute_interval(interval),
            "src": data.get("src") or "tencent"}


def _minute_cache_read(key):
    try:
        with db_conn() as conn:
            row = conn.execute(
                "SELECT data FROM minute_cache WHERE code=?",
                (key,)).fetchone()
        return json.loads(row[0]) if row else None
    except Exception:
        return None


def _minute_cache_write(key, data, now):
    try:
        blob = json.dumps({k: data[k] for k in
                           ("day", "rows", "bars", "stamps", "prev_close",
                            "vols", "avg", "interval", "market", "src",
                            "avg5_vol") if k in data},
                          ensure_ascii=False, separators=(",", ":"))
        with db_conn(commit=True) as conn:
            conn.execute("DELETE FROM minute_cache WHERE code=?", (key,))
            conn.execute(
                "INSERT OR REPLACE INTO minute_cache VALUES(?,?,?,?)",
                (key, data["day"], blob, now))
    except Exception:
        log.debug("分时缓存写库失败", exc_info=True)


def fetch_minute_lines(full, interval="1m", ttl=None):
    """分时/分钟K线（A股一个交易日；加密跨日滚动）。返回 dict：
    {"day","rows","bars","prev_close","vols","avg","ts","interval","market"}。

    interval：1m/5m/15m/30m/60m（v7.5.4）；A股由腾讯 1 分钟聚合，加密优先
    Kraken 公共 OHLC（跨日滚动 720 根，失败回落 Yahoo），港美期走 Yahoo
    对应 interval。内存 TTL 默认 60s，可传 ttl 覆盖（分时视图按周期
    10~60s 自适应）；收盘/休市读 SQLite 定型缓存；
    minute_cache 以 code[@interval] 为键，各周期互不覆盖。
    """
    interval = _minute_interval(interval)
    key = _minute_cache_key(full, interval)
    now = time.time()
    market = _market_of(full)
    active = True if market != "cn" else _minute_active()
    ttl = _MINUTE_TTL_LIVE if ttl is None else max(0.0, float(ttl))
    with _MINUTE_LOCK:
        hit = _MINUTE_MEM.get(key)
        if hit and (not active or now - hit.get("ts", 0) < ttl):
            return hit
    cached = _minute_cache_read(key)
    if cached and not active:
        data = dict(cached, ts=now, interval=interval, market=market)
        if not data.get("bars"):
            data["bars"] = _minute_bars_from_rows(
                data.get("rows") or [], data.get("vols"))
        with _MINUTE_LOCK:
            _MINUTE_MEM[key] = data
        return data
    try:
        if market == "cn":
            try:
                data = _fetch_minute_tx(full)
            except Exception as e:
                flog.info("腾讯分时失败，东财分时接管 %s: %s", full, e)
                data = _fetch_minute_em(full)
            if interval != "1m":
                data = _aggregate_cn_minute(data, interval)
        else:
            data = _fetch_minute_market(full, interval)
    except Exception:
        # v7.5.29：降级缓存显式标 stale——此前沿用旧 hit 不标记，源全挂时
        # 图表静默「不会动」且状态栏无任何提示
        if hit:
            return dict(hit, stale=True)
        if cached:
            data = dict(cached, ts=now, interval=interval, market=market,
                        stale=True)
            if not data.get("bars"):
                data["bars"] = _minute_bars_from_rows(
                    data.get("rows") or [], data.get("vols"))
            return data
        raise
    data["vols"], data["avg"] = _minute_derive(data["rows"])
    data["interval"] = interval
    data["market"] = market
    if not data.get("bars"):
        data["bars"] = _minute_bars_from_rows(data["rows"], data["vols"])
    data["ts"] = now
    with _MINUTE_LOCK:
        _MINUTE_MEM[key] = data
    _minute_cache_write(key, data, now)
    return data


def fetch_daily(full):
    """日K统一走缓存优先的 get_daily，禁止绕过本地库直接联网。"""
    return get_daily(full, min_bars=100)


# ================= 多市场（v6.6.5：港股/美股/期货/加密 快速切换） =================
# 合并桌面 market-sniper 的多市场能力（HK/US/CRYPTO + 期货），用本项目 UI。
# 代码前缀：hk00700 / usaapl / fugc（GC=F）/ cryptobtcusdt（BTC-USD）；
# cn（sh/sz/bj）原链路完全不动。日K/分钟/报价统一走 Yahoo chart v8
# （经 _http_get：复用节流/数据源熔断/离线快速失败/代理路由——国外域名代理
# 优先）。sniper 原库不读不写，池子与符号映射内联（含 sniper 默认池）。

_MARKET_LABELS = {"cn": "A股", "hk": "港股", "us": "美股",
                  "futures": "期货", "crypto": "加密"}
_CUR_MARKET = ["cn"]            # 当前模式（normalize 的无前缀输入归一用）
# crypto 每个 UTC 日首次访问：强制回补一次刚收完的 UTC 昨日 bar（兼容旧
# 版本留下的半根，也吸收数据源在 00:00 后的最终修订）。
# {code: (utc_today, 下次允许重试的 epoch)}——成功=两天后（本日不再拉），
# 失败=10 分钟后（离线时不至于每次刷新都撞网络）。
_MKT_FINALIZED = {}
_MKT_SWR = {}    # v7.5.38：本地库落后时的后台补最新防抖

_MARKET_POOLS = {
    "hk": [("00700", "腾讯控股"), ("09988", "阿里巴巴-W"),
           ("03690", "美团-W"), ("01810", "小米集团-W"),
           ("02318", "中国平安"), ("01211", "比亚迪股份"),
           ("00939", "建设银行"), ("01398", "工商银行"),
           ("00388", "香港交易所"), ("00005", "汇丰控股"),
           ("00941", "中国移动"), ("02020", "安踏体育"),
           ("01024", "快手-W"), ("09618", "京东集团-SW"),
           ("09961", "携程集团-S"), ("02628", "中国人寿"),
           ("02269", "药明生物-W")],
    "us": [("AAPL", "Apple Inc."), ("MSFT", "Microsoft"),
           ("GOOGL", "Alphabet A"), ("AMZN", "Amazon"),
           ("NVDA", "NVIDIA"), ("META", "Meta Platforms"),
           ("TSLA", "Tesla"), ("NFLX", "Netflix"),
           ("AMD", "AMD"), ("INTC", "Intel"),
           ("BABA", "Alibaba ADR"), ("PDD", "PDD Holdings"),
           ("NIO", "NIO"), ("XOM", "Exxon"),
           ("JPM", "JPMorgan"), ("V", "Visa"),
           ("MA", "Mastercard"), ("DIS", "Disney"),
           ("COIN", "Coinbase"), ("MSTR", "MicroStrategy")],
    "futures": [("GC", "COMEX黄金"), ("SI", "COMEX白银"),
                ("CL", "NYMEX原油"), ("NG", "NYMEX天然气"),
                ("HG", "COMEX铜"), ("PL", "COMEX铂金"),
                ("ES", "标普500期货"), ("NQ", "纳斯达克100期货"),
                ("YM", "道指期货"), ("RTY", "罗素2000期货"),
                ("ZN", "美10年期国债"), ("6E", "欧元期货"),
                ("6J", "日元期货"), ("BTC", "比特币期货")],
    "crypto": [("BTCUSDT", "Bitcoin"), ("ETHUSDT", "Ethereum"),
               ("SOLUSDT", "Solana"), ("BNBUSDT", "BNB"),
               ("XRPUSDT", "XRP"), ("DOGEUSDT", "Dogecoin"),
               ("ADAUSDT", "Cardano"), ("AVAXUSDT", "Avalanche"),
               ("TRXUSDT", "TRON"), ("DOTUSDT", "Polkadot"),
               ("LINKUSDT", "Chainlink"), ("LTCUSDT", "Litecoin"),
               ("BCHUSDT", "Bitcoin Cash"), ("ETCUSDT", "Ethereum Classic"),
               ("UNIUSDT", "Uniswap"), ("APTUSDT", "Aptos"),
               ("ARBUSDT", "Arbitrum"), ("OPUSDT", "Optimism")],
}


def set_market_mode(market):
    """设置当前市场模式（normalize 无前缀输入的归一口径；GUI 下拉/CLI 默认 cn）。"""
    if market in _MARKET_LABELS:
        _CUR_MARKET[0] = market
    return _CUR_MARKET[0]


def _market_of(full):
    """代码所属市场：hk/us/fu(crypto 前缀另判)/cn。"""
    s = (full or "").strip().lower()
    if s.startswith("crypto") and len(s) > 6:
        return "crypto"
    if s[:2] in ("hk", "us") and len(s) > 2:
        return s[:2]
    if s[:2] == "fu" and len(s) > 2:
        return "futures"
    return "cn"


def _market_yf_symbol(full):
    """本项目前缀代码 → Yahoo 符号：hk00700→0700.HK、usaapl→AAPL、
    fugc→GC=F、cryptobtcusdt→BTC-USD。"""
    s = (full or "").strip().lower()
    mk = _market_of(s)
    body = s[2:] if mk != "crypto" else s[6:]
    if mk == "hk":
        if body in ("hsi", "hscei", "hstech"):
            return {"hsi": "^HSI", "hscei": "^HSCE",
                    "hstech": "^HSTECH"}[body]
        digits = body.lstrip("0") or "0"
        return digits.zfill(4) + ".HK"
    if mk == "us":
        return body.upper()
    if mk == "futures":
        return body.upper() + "=F"
    # crypto：BASEQUOTE → BASE-QUOTE（USDT 计价 → USD，Yahoo 惯例）
    body = body.upper()
    for q in ("USDT", "USD", "BTC", "ETH"):
        if body.endswith(q) and len(body) > len(q):
            base = body[:-len(q)]
            return base + "-" + ("USD" if q == "USDT" else q)
    return body


def _sm701_market_bars(full):
    """多市场日K**同源数据**：直读 sm70x/global 库行情表（hk_daily/us_daily/
    fut_daily/crypto_daily 或统一 daily_bars.market——sm701 训练数据源，
    特征口径一致）。无该股/无库返回 []（调用方走 Yahoo 兜底）。"""
    mk = _market_of(full)
    if mk not in _SM701_MK or mk == "cn":
        return []
    try:
        paths = sm701_paths(market=mk)
    except Exception:
        return []
    db = paths.get("db")
    if not db:
        return []
    df = _sm701_read_bars(db, mk, _sm701_code(full))
    out = []
    if df is None or df.empty:
        return out
    cols = ["code", "date", "open", "high", "low", "close", "vol"]
    for _, d, o, h, l, c, v in df[cols].itertuples(index=False, name=None):
        if c and c > 0:
            out.append({"date": str(d), "open": float(o), "high": float(h),
                        "low": float(l), "close": float(c),
                        "vol": float(v or 0)})
    return out


def _sniper_names(market):
    """sniper 库 stocks 表的市场名称映射（只读；{code: name}）。"""
    cache = _SNIPER_NAMES.get(market)
    if cache is not None:
        return cache
    out = {}
    try:
        home = os.path.expanduser("~")
        db = os.path.join(home, "桌面", "market-sniper", "data",
                          "market_cache.db")
        if os.path.isfile(db):
            uri = ("file:" + urllib.parse.quote(db) + "?mode=ro")
            con = sqlite3.connect(uri, uri=True, timeout=10)
            try:
                for c, n in con.execute(
                        "SELECT code, name FROM stocks WHERE market=? "
                        "AND name IS NOT NULL AND name<>''", (market.upper(),)):
                    out[c] = n
            finally:
                con.close()
    except Exception:
        log.debug("sniper 名称表读取失败(忽略)", exc_info=True)
    _SNIPER_NAMES[market] = out
    return out


_SNIPER_NAMES = {}


# 国内期货主力连续品种中文名（郑商所/大商所/上期所/中金所/上能源；未列出的回退代码）
_FUT_NAMES = {
    "A0": "豆一", "AD0": "豆一专", "AG0": "沪银", "AL0": "沪铝", "AO0": "氧化铝",
    "AP0": "苹果", "AU0": "沪金", "B0": "豆二", "BC0": "国际铜", "BR0": "丁二烯胶",
    "BU0": "沥青", "BZ0": "苯乙烯专", "C0": "玉米", "CF0": "棉花", "CJ0": "红枣",
    "CS0": "玉米淀粉", "CU0": "沪铜", "CY0": "棉纱", "EB0": "苯乙烯",
    "EC0": "欧线集运", "EG0": "乙二醇", "FB0": "纤维板", "FG0": "玻璃",
    "FU0": "燃油", "HC0": "热卷", "I0": "铁矿石", "IC0": "中证500期货",
    "IF0": "沪深300期货", "IH0": "上证50期货", "IM0": "中证1000期货",
    "J0": "焦炭", "JD0": "鸡蛋", "JM0": "焦煤", "JR0": "粳稻",
    "L0": "塑料", "LC0": "碳酸锂", "LG0": "原木", "LH0": "生猪",
    "LR0": "籼稻", "LU0": "低硫燃油", "M0": "豆粕", "MA0": "甲醇",
    "NI0": "沪镍", "NR0": "20号胶", "OI0": "菜油", "OP0": "菜油专",
    "P0": "棕榈油", "PB0": "沪铅", "PD0": "钯金", "PF0": "短纤",
    "PG0": "LPG", "PK0": "花生", "PL0": " Dix", "PP0": "聚丙烯",
    "PR0": "数据专", "PS0": "数据PS", "PT0": "PTA专", "PX0": "对二甲苯",
    "RB0": "螺纹钢", "RI0": "早籼稻", "RM0": "菜粕", "RR0": "粳米",
    "RS0": "菜籽", "RU0": "橡胶", "SA0": "纯碱", "SC0": "原油",
    "SF0": "硅铁", "SH0": "烧碱", "SI0": "工业硅", "SM0": "锰硅",
    "SN0": "沪锡", "SP0": "纸浆", "SR0": "白糖", "SS0": "不锈钢",
    "TA0": "PTA", "TF0": "二债期货", "TS0": "短融期货", "UR0": "尿素",
    "V0": "PVC", "WH0": "小麦", "Y0": "豆油", "ZN0": "沪锌",
}


def _sm701_market_pool(market):
    """多市场池（sm70x/global 库内有 ≥200 根日K 的代码，名称取库内 stocks
    或 sniper/期货名表）。futures=库 FUT 市场 82 只国内期货品种（A0 等）；
    无库返回 None。"""
    mk = market
    if mk not in ("hk", "us", "futures"):
        return None
    try:
        rows = sm701_market_pool(mk)
    except Exception:
        return None
    if not rows:
        return None
    names = _sniper_names({"hk": "HK", "us": "US"}.get(mk, ""))
    out = []
    for code, db_name in rows:
        full = (mk[:2] if mk != "futures" else "fu") + code.lower()
        name = names.get(code) or db_name
        if mk == "futures":
            name = name if name and name != code else _FUT_NAMES.get(code, code)
        out.append((full, name))
    return out


def _fut_is_domestic(full):
    """国内连续期货（fuRB0/fuA0/fuIF0：1~2 字母 + 0 结尾）。

    国际期货 fuGC/fuES 无尾 0、走 Yahoo "=F"；国内合约 Yahoo 无符号
    （RB0=F 不存在），日K/报价/分钟必须走新浪/quant 国内源。"""
    s = (full or "").strip().lower()
    if _market_of(s) != "futures":
        return False
    return bool(re.fullmatch(r"[A-Za-z]{1,2}0", s[2:]))


def _fut_trade_date(dt=None):
    """期货交易日（本地时区）：21:00 起夜盘成交计入下一交易日；
    周五夜盘计周一，午夜后（<02:30）仍属当晚交易日，Sat/Sun 白天归
    下周一。节假日不识别（沿用快照新鲜度兜底）。纯日期口径，不涉
    具体合约月份（连续合约的换月缺口见 README 已知局限）。"""
    import datetime as _dt
    now = dt or _dt.datetime.now()
    d, hm, wd = now.date(), now.hour * 100 + now.minute, now.weekday()
    if hm >= 2100:
        add = 3 if wd == 4 else (2 if wd == 5 else 1)
        d += _dt.timedelta(days=add)
    elif hm < 230:
        if wd == 5:
            d += _dt.timedelta(days=2)
        elif wd == 6:
            d += _dt.timedelta(days=1)
    else:
        if wd == 5:
            d += _dt.timedelta(days=2)
        elif wd == 6:
            d += _dt.timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def _prev_trade_day_str(ds):
    """YYYY-MM-DD 往前推到上一工作日（周一~周五）。

    注意与既有 _prev_weekday(date)->date 区分（此函数吃/吐字符串）。"""
    import datetime as _dt
    try:
        d = _dt.datetime.strptime(str(ds)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return time.strftime("%Y-%m-%d")
    d -= _dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= _dt.timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def _fetch_sina_fut_daily(full, count=600):
    """国内连续期货日K：新浪 InnerFuturesNewService.getDailyKLine
    （实测 RB0 全历史 2009-至今，字段 d/o/h/l/c/v/p/s）。
    与 quant/Yahoo 并行竞速——Yahoo 对 RB0=F 无数据，国内合约此前
    只能靠 sm701 副本库/quant，现补齐本机直连源。"""
    body = (full or "").strip().lower()
    sym = (body[2:] if body.startswith("fu") else body).upper()
    url = ("https://stock2.finance.sina.com.cn/futures/api/jsonp.php"
           "/var%20_" + sym
           + "=/InnerFuturesNewService.getDailyKLine?symbol=" + sym)
    txt = _http_get(url, retries=2, timeout=15,
                    headers={"Referer": "https://finance.sina.com.cn/"},
                    src_name="新浪期货日K")
    i, j = txt.find("("), txt.rfind(")")
    if i < 0 or j <= i:
        raise RuntimeError("新浪期货日K解析失败")
    arr = json.loads(txt[i + 1:j])
    if not isinstance(arr, list):
        raise RuntimeError("新浪期货日K无数据")
    out = []
    for b in arr:
        try:
            c = float(b["c"])
            o, h, l = float(b["o"]), float(b["h"]), float(b["l"])
        except (KeyError, TypeError, ValueError):
            continue
        if c <= 0 or not all(math.isfinite(x) for x in (o, h, l, c)):
            continue
        out.append({"date": str(b.get("d") or "")[:10], "open": o,
                    "high": h, "low": l, "close": c,
                    "vol": float(b.get("v") or 0)})
    if len(out) < 5:
        raise RuntimeError(f"新浪期货日K不足 {sym}")
    n = int(count or 0)
    return out[-n:] if n > 0 else out


_FUYAO_FUT_MAP = {"ts": 0.0, "map": {}}
_FUYAO_FUT_LOCK = threading.Lock()


def _fuyao_fut_thscode(full):
    """项目国内连续期货代码 → Fuyao 主连 thscode：fuau0→AUZL.SHF。

    映射来自 `/api/futures/contracts/main-continuous-list`（24 小时缓存；
    接口失败不缓存）。非国内连续期货（国际 fuGC / 具体月份合约）返回 None。"""
    s = (full or "").strip().lower()
    if _market_of(s) != "futures" \
            or not re.fullmatch(r"[A-Za-z]{1,2}0", s[2:]):
        return None
    var = s[2:-1].upper()
    now = time.time()
    with _FUYAO_FUT_LOCK:
        if _FUYAO_FUT_MAP["map"] and now - _FUYAO_FUT_MAP["ts"] < 86400:
            return _FUYAO_FUT_MAP["map"].get(var)
    data = _fuyao_get("/api/futures/contracts/main-continuous-list",
                      timeout=10)
    mp = {}
    for it in (data.get("item") or []):
        ts = str(it.get("thscode") or "").upper()
        if not ts:
            continue
        pfx = ts.split(".")[0]
        if pfx.endswith(("ZL", "L8")):
            v = pfx[:-2]
        else:
            v = str(it.get("variety_code") or "").upper()
        if v and v not in mp:
            mp[v] = ts
    if mp:
        with _FUYAO_FUT_LOCK:
            _FUYAO_FUT_MAP.update(ts=time.time(), map=mp)
    return mp.get(var)


def _fetch_fuyao_fut_daily(full, count=600):
    """Fuyao 国内期货主连日K兜底（v7.5.82）。

    仅作 quant/新浪/Yahoo 竞速全失败后的可选兜底，不占竞速名额；
    字段 volume 为手（与库内/新浪口径一致），时间戳按 Asia/Shanghai 转日期。"""
    th = _fuyao_fut_thscode(full)
    if not th:
        raise RuntimeError(f"Fuyao未覆盖期货 {full}（空数据）")
    n = max(5, min(3000, int(count or 600)))
    end_ms = int(time.time() * 1000)
    span_days = min(20 * 365, max(30, int(n * 1.7) + 30))
    start_ms = end_ms - span_days * 86400000
    data = _fuyao_get("/api/futures/prices/daily", {
        "thscode": th, "time_period": "day_1",
        "start": str(start_ms), "end": str(end_ms)}, timeout=20)
    out = []
    for it in (data.get("item") or []):
        try:
            ms = it.get("timestamp")
            if ms is None:
                continue
            o = float(it.get("open_price"))
            h = float(it.get("high_price"))
            l = float(it.get("low_price"))
            c = float(it.get("close_price"))
            v = float(it.get("volume") or 0)
            if c <= 0 or not all(math.isfinite(x) for x in (o, h, l, c, v)):
                continue
            out.append({"date": _fuyao_dt(ms).strftime("%Y-%m-%d"),
                        "open": o, "high": h, "low": l, "close": c,
                        "vol": v})
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    out.sort(key=lambda r: r["date"])
    dedup, seen = [], set()
    for r in reversed(out):
        if r["date"] not in seen:
            seen.add(r["date"])
            dedup.append(r)
    dedup.reverse()
    if len(dedup) < 5:
        raise RuntimeError(f"Fuyao期货日K不足 {th}")
    return dedup[-n:]


def _fetch_sina_fut_quote(full):
    """国内期货快照：新浪 nf_ 报价（字段口径同盘口 _order_book_fut）；
    返回 fetch_market_quote 同构 dict。"""
    ob = _order_book_fut(full)
    t = str(ob.get("time") or "")
    t = (t.replace("-", "").replace(":", "").replace(" ", ""))
    return {"name": ob.get("name") or "",
            "price": float(ob.get("price") or 0),
            "prev_close": float(ob.get("prev_close") or 0),
            "open": float(ob.get("open") or 0),
            "high": float(ob.get("high") or 0),
            "low": float(ob.get("low") or 0),
            "time": t, "currency": "CNY", "market": "futures",
            "vol": float(ob.get("vol") or 0), "src": "新浪期货"}


def _fetch_quant_minute(full, interval="1m"):
    """quant /api/kline 分钟K（period=<interval>，tail=720）。

    服务端支持分钟周期时返回带时分秒的 bars；不支持则期别回落日K
    （date 仅 10 位），此处直接拒收走上层缓存回落，不拿日K冒充分时。"""
    base = (QUANT_URL or "").rstrip("/")
    if not base:
        raise RuntimeError("quant 源未配置(空数据)")
    qc = _quant_code(full)
    if not qc:
        raise RuntimeError(f"quant 源不覆盖 {full}（空数据）")
    url = (base + "/api/kline?code=" + urllib.parse.quote(qc, safe=":")
           + "&period=" + _minute_interval(interval) + "&tail=720")
    d = json.loads(_http_get(url, retries=1, timeout=12))
    if d.get("error"):
        raise RuntimeError(f"quant 分钟空数据 {qc}: {d.get('error')}")
    out = []
    for b in (d.get("bars") or []):
        dt = str(b.get("date") or b.get("datetime") or b.get("ts") or "")
        dt = dt.replace("T", " ")[:16]
        if len(dt) < 16:
            continue
        try:
            c = float(b["close"])
            if c <= 0:
                continue
            out.append({"date": dt, "open": float(b["open"]),
                        "close": c, "high": float(b["high"]),
                        "low": float(b["low"]),
                        "vol": float(b.get("vol") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    if len(out) < 10:
        raise RuntimeError(f"quant 分钟K不足 {qc}")
    return out


def _market_today(full=""):
    """市场“今天”的日期串：crypto 按 UTC 自然日，其余按本机时区。

    v7.5.2：加密 7×24，日K以 UTC 00:00 切日（sm701 crypto 训练口径），
    不能再用北京日期——否则 00:00~08:00 北京时会把 UTC 当日未完成 bar
    当成“昨日”写入缓存，或把“应有最新日”多算一天导致每刷必联网。
    """
    if full and _market_of(full) == "crypto":
        return time.strftime("%Y-%m-%d", time.gmtime())
    # 期货刻意不用 _fut_trade_date（v7.5.73 回退）：本函数供盘中实时
    # bar 与快照日期比较（analyze 的 snap_d == today 门控），快照时间
    # 是自然时刻；映射成交易日会让夜盘（自然日≠交易日）永远对不上、
    # 实时K线不出。交易日口径只在 _market_last_expected 里用。
    return time.strftime("%Y-%m-%d")


def _market_last_expected(full):
    """多市场日K应最新的**已完成**交易日。

    - crypto：UTC 昨日。当日 UTC 日K要到次日 00:00 UTC 才收完，盘中
      只用于内存实时 bar，不写入日K缓存（避免把半根K当成已收盘）；
    - 其余市场：周六日回退到周五（本机自然日口径）；
    - futures：按交易日口径——夜盘（21:00~次日 02:30）属下一交易日，
      该交易日日K未走完故回退上一交易日；白盘收市后（15:00~21:00）
      为定型点，取当日交易日（周末按周五）。
    """
    import datetime
    if _market_of(full) == "crypto":
        return time.strftime("%Y-%m-%d", time.gmtime(time.time() - 86400))
    if _market_of(full) == "futures":
        now = datetime.datetime.now()
        hm, wd = now.hour * 100 + now.minute, now.weekday()
        td = _fut_trade_date(now)
        if 1500 <= hm < 2100 and wd < 5:
            return td
        return _prev_trade_day_str(td)
    d = datetime.date.today()
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def _us_et_now():
    """美东现在（zoneinfo 自动冬夏令时；v7.5.34 23/5 时段判定用）。"""
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo("America/New_York"))


def _us_235_active(now_et=None):
    """23/5 口径是否生效：auto=到官方启动时刻(2026-12-06 21:00 ET)自动开。"""
    mode = getattr(CFG, "US_235", "auto")
    if mode == "1":
        return True
    if mode == "0":
        return False
    et = now_et or _us_et_now()
    y, mo, d, h, mi = CFG.US_235_LAUNCH
    launch = datetime.datetime(y, mo, d, h, mi, tzinfo=et.tzinfo)
    return et >= launch


def _us_235_open(et):
    """23/5 连续交易窗口（ET，纯函数供测试）：周日 21:00 → 周五 20:00；
    周一~周四 20:00-21:00 维护暂停；每日 03:55-04:00 夜盘→盘前切换暂停。
    节假日不识别（沿用快照日期/新鲜度兜底）：周一~周四休市日晚间仍开。"""
    wd, hm = et.weekday(), et.hour * 100 + et.minute
    if wd == 5:
        return False                      # 周六全休
    if wd == 6:
        return hm >= 2100                 # 周日 21:00 开盘
    if wd == 4:
        return hm < 2000                  # 周五 20:00 收周
    if 2000 <= hm < 2100:
        return False                      # 周一~周四维护暂停
    if 355 <= hm < 400:
        return False                      # 五分钟时段切换
    return True


def _us_overnight(et):
    """是否夜盘时段（21:00-03:55 ET）：成交计入下一交易日。"""
    hm = et.hour * 100 + et.minute
    return hm >= 2100 or hm < 355


def _us_trade_date(et):
    """ET 现在对应的交易日：21:00 后成交计下一自然日（周日夜→周一）。"""
    d = et.date() + datetime.timedelta(days=1) if et.hour >= 21 else et.date()
    return d.strftime("%Y-%m-%d")


def _us_235_phase(et):
    """23/5 口径美股阶段标签（ET）。"""
    wd, hm = et.weekday(), et.hour * 100 + et.minute
    if wd == 5 or (wd == 6 and hm < 2100) or (wd == 4 and hm >= 2000):
        return "休市（23/5）"
    if wd < 4 and 2000 <= hm < 2100:
        return "维护暂停（23/5）"
    if 355 <= hm < 400:
        return "时段切换暂停（23/5）"
    if _us_overnight(et):
        return "夜盘·计下一交易日（23/5）"
    if hm < 930:
        return "盘前（23/5）"
    if hm < 1600:
        return "常规盘中"
    return "盘后（23/5）"


def _market_live_session(mk):
    """该市场此刻是否连续交易时段（v7.5.27 实时K线；北京时间近似）。

    crypto 7×24；港股 09:30-12:00/13:00-16:00；美股 21:30-次日05:00
    （冬夏令时通吃）；期货 09:00-15:00 + 夜盘 21:00-次日02:30（周五夜盘
    到周六凌晨，周日无夜盘）。节假日不识别——由快照日期/新鲜度兜底。
    v7.5.34：美股 23/5 生效后改按 ET 精确窗口（周日21:00→周五20:00，
    每日 20:00-21:00 维护暂停 + 03:55-04:00 切换暂停），us_235=0 回旧口径。"""
    if mk == "crypto":
        return True
    lt = time.localtime()
    hm, wd = lt.tm_hour * 100 + lt.tm_min, lt.tm_wday
    if mk == "hk":
        return wd < 5 and (930 <= hm < 1200 or 1300 <= hm < 1600)
    if mk == "us":
        if _us_235_active():
            return _us_235_open(_us_et_now())
        return (wd < 5 and hm >= 2130) or (0 < wd < 6 and hm < 500)
    if mk == "futures":
        return (wd < 5 and (900 <= hm < 1500 or hm >= 2100)) \
            or (0 < wd < 6 and hm < 230)
    return False


_YF_BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
_YF_INTERVALS = {"1m", "2m", "5m", "15m", "30m", "60m", "1h", "1d", "1wk",
                 "1mo"}


def _yf_chart(yf_symbol, interval="1d", period="1mo"):
    """Yahoo chart v8（urllib 走 _http_get：节流/熔断/离线快速失败/代理路由）。
    429 时退避重试一次。返回解析后的 chart json。"""
    if interval not in _YF_INTERVALS:
        raise ValueError(f"bad interval: {interval}")
    url = (f"{_YF_BASE}/{urllib.parse.quote(yf_symbol)}"
           f"?interval={interval}&range={period}&includePrePost=false")
    last = None
    for attempt in range(2):
        try:
            txt = _http_get(url, retries=2, timeout=15,
                            headers={"Accept": "application/json",
                                     "Accept-Language": "en-US"})
            j = json.loads(txt)
            err = (j.get("chart") or {}).get("error")
            if err:
                raise RuntimeError(f"yahoo error: {err}")
            return j
        except Exception as e:
            last = e
            if _is_ratelimit_err(e) and attempt == 0:
                time.sleep(1.0)
                continue
            break
    raise RuntimeError(f"yahoo fetch failed: {last}")


def _yf_rows(j, interval):
    """chart json → [{date, open, high, low, close, vol}]（升序）。"""
    res = (j.get("chart") or {}).get("result") or []
    if not res:
        return []
    r0 = res[0]
    ts_list = r0.get("timestamp") or []
    ind = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
    meta = r0.get("meta") or {}
    out = []
    for i, ts in enumerate(ts_list):
        o, h, l, c, v = (ind.get("open") or [None] * len(ts_list))[i], \
            (ind.get("high") or [None] * len(ts_list))[i], \
            (ind.get("low") or [None] * len(ts_list))[i], \
            (ind.get("close") or [None] * len(ts_list))[i], \
            (ind.get("volume") or [0] * len(ts_list))[i]
        if o is None or c is None or c <= 0:
            continue
        if interval == "1d":
            date = time.strftime("%Y-%m-%d", time.gmtime(ts))
        else:
            date = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts))
        out.append({"date": date, "open": float(o), "high": float(h),
                    "low": float(l), "close": float(c),
                    "vol": float(v or 0)})
    return out


# ---------------- Kraken：加密分时/K线首选源（v7.5.4） ----------------
# Yahoo 加密分钟线的成交量存在大量 0 值与跨日跳变（60m 首根偶发数十倍），
# 分时量/量比失真；Kraken 公共 OHLC 返回连续 OHLCV，且天然是跨日滚动窗口。
# 仅用于 crypto，失败/未上市自动回落 Yahoo。
_KRAKEN_OHLC = "https://api.kraken.com/0/public/OHLC"
_KRAKEN_INTERVALS = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60}
_KRAKEN_ALIAS = {"BTC": "XBT", "DOGE": "XDG"}
_KRAKEN_AVG_CACHE = {}          # full -> (ts, 5日均量)
_KRAKEN_AVG_LOCK = threading.Lock()


def _kraken_pair(full):
    """cryptobtcusdt -> XBTUSD；cryptoethusdt -> ETHUSD。"""
    body = (full or "")[6:].upper()
    quote = next((q for q in ("USDT", "USDC", "USD")
                  if body.endswith(q)), "")
    if not body or not quote:
        raise ValueError(f"无法映射 Kraken 交易对: {full}")
    base = body[:-len(quote)]
    return _KRAKEN_ALIAS.get(base, base) + "USD"


def _kraken_ohlc(full, kraken_iv, limit=720):
    """Kraken 公共 OHLC → [{date,open,high,low,close,vol}]（升序）。"""
    if not _cb_ok("kraken"):
        raise RuntimeError("kraken 熔断中")
    pair = _kraken_pair(full)
    url = (f"{_KRAKEN_OHLC}?pair={urllib.parse.quote(pair)}"
           f"&interval={int(kraken_iv)}")
    txt = _http_get(url, retries=1, timeout=12,
                    headers={"Accept": "application/json"},
                    src_name="kraken")
    j = json.loads(txt)
    errs = j.get("error") or []
    if errs:
        raise RuntimeError(f"kraken: {errs}")
    res = j.get("result") or {}
    key = next((k for k in res if k != "last"), None)
    rows = res.get(key) or []
    out = []
    for r in rows:
        try:
            ts = int(float(r[0]))
            o, h, l, c = (float(r[1]), float(r[2]),
                          float(r[3]), float(r[4]))
            v = float(r[6])
        except (TypeError, ValueError, IndexError):
            continue
        if c <= 0:
            continue
        out.append({
            "date": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)),
            "open": o, "high": h, "low": l, "close": c, "vol": v})
    out.sort(key=lambda r: r["date"])
    return out[-limit:] if limit and len(out) > limit else out


def _kraken_avg_daily_vol(full):
    """Kraken 近 5 个完整 UTC 日成交量均值（与分钟量同量纲，1h 缓存）。"""
    now = time.time()
    with _KRAKEN_AVG_LOCK:
        hit = _KRAKEN_AVG_CACHE.get(full)
        if hit and now - hit[0] < 3600:
            return hit[1]
    avg = None
    try:
        rows = _kraken_ohlc(full, 1440, limit=7)
        vols = [float(r["vol"]) for r in rows
                if r.get("vol") and r["vol"] > 0]
        if len(vols) >= 6:
            vols = vols[-6:-1]      # 去掉当日未完成 bar
        vols = vols[-5:]
        if vols:
            avg = sum(vols) / len(vols)
    except Exception as e:
        flog.info("kraken 日均量失败 %s: %s", full, e)
    with _KRAKEN_AVG_LOCK:
        _KRAKEN_AVG_CACHE[full] = (now, avg)
    return avg


# ---------------- Twelve Data：美股可选源（免费层邮箱注册即可，无需实名） ----------------
_TD_BASE = "https://api.twelvedata.com"
_TD_MIN_INTERVAL = 7.6        # 免费层 8 次/分钟，留一点余量
_TD_DAY_CAP = 700             # 免费层 800 次/天，余下的留给手动调试
_TD_STATE = {"day": "", "used": 0, "last": 0.0}
_TD_LOCK = threading.Lock()
_TD_KEY_CACHE = {"ts": 0.0, "key": ""}
_MKT_DAILY_SRC = {"src": "yahoo"}     # 最近一次多市场日K实际来源（日志用）

# ---- v7.5.27 两机协同拉取：quant 机与本机直连源**并行竞速** ----
_MKT_RACE_CB = {"fails": 0, "until": 0.0}   # quant 连续失败轻量熔断


def _mkt_race_skip():
    return time.time() < _MKT_RACE_CB["until"]


def _mkt_race_note(ok):
    if ok:
        _MKT_RACE_CB.update(fails=0, until=0.0)
    else:
        _MKT_RACE_CB["fails"] += 1
        if _MKT_RACE_CB["fails"] >= 3:
            _MKT_RACE_CB["until"] = time.time() + 120


def _race_sources(fns, timeout=30, prefer=None, grace=0.0):
    """多源并行竞速：fns=[(name, fn)]，第一个有效（非空）结果即返回
    (name, result)，其余任务取消（不等待在途请求，避免慢源拖住快源）。
    全部失败抛 RuntimeError（附最后异常）。

    prefer/grace（v7.5.27 实时快照用）：竞速冠军非 prefer 且 prefer 仍在途
    时，最多再等 grace 秒——prefer 有效则改用 prefer（实时性优先于速度：
    Yahoo 加密 meta 有分钟级延迟，quant live 是秒级 tick）；失败/超时
    仍用冠军。日K等定型数据不设 prefer，纯速度优先。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    ex = ThreadPoolExecutor(max_workers=max(1, len(fns)))
    futs = {ex.submit(fn): name for name, fn in fns}
    last = None
    try:
        for fu in as_completed(futs, timeout=timeout):
            try:
                r = fu.result()
            except Exception as e:        # noqa: BLE001 - 单源失败继续竞速
                last = e
                continue
            if r:
                name = futs[fu]
                if prefer and name != prefer and grace > 0:
                    pf = next((f for f, n in futs.items()
                               if n == prefer and not f.done()), None)
                    if pf is not None:
                        try:
                            pr = pf.result(timeout=grace)
                            if pr:
                                return prefer, pr
                        except Exception:   # noqa: BLE001
                            pass
                return name, r
    except TimeoutError:
        pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    raise RuntimeError(f"多源竞速全失败: {last}")


def _td_key():
    """Twelve Data API key（60 秒缓存）；空串＝未配置，美股走 Yahoo。"""
    now = time.time()
    if _TD_KEY_CACHE["key"] and now - _TD_KEY_CACHE["ts"] < 60:
        return _TD_KEY_CACHE["key"]
    key = (os.environ.get("TWELVE_DATA_API_KEY") or "").strip()
    if not key:
        try:
            cp = configparser.ConfigParser()
            cp.read(INI_PATH, encoding="utf-8")
            key = (cp.get("data", "twelvedata_key", fallback="") or "").strip()
        except Exception:
            key = ""
    if key.lower() in ("", "none", "your_key", "demo"):
        key = ""             # demo 只覆盖 AAPL/MSFT 等，当未配置处理
    _TD_KEY_CACHE.update(ts=now, key=key)
    return key


def _td_acquire():
    """免费层限频/日额度闸门：不满足返回 False，调用方回落 Yahoo（不阻塞）。"""
    day = time.strftime("%Y-%m-%d")
    with _TD_LOCK:
        if _TD_STATE["day"] != day:
            _TD_STATE.update(day=day, used=0, last=0.0)
        if _TD_STATE["used"] >= _TD_DAY_CAP:
            return False
        now = time.time()
        if now - _TD_STATE["last"] < _TD_MIN_INTERVAL:
            return False
        _TD_STATE.update(last=now, used=_TD_STATE["used"] + 1)
        return True


def _td_get(path, params):
    """Twelve Data REST（走 _http_get：节流/熔断/代理路由）；异常由上层回落。"""
    key = _td_key()
    if not key:
        raise RuntimeError("twelvedata 未配置 key")
    if not _td_acquire():
        raise RuntimeError("twelvedata 限频或日额度已用尽")
    q = dict(params)
    q["apikey"] = key
    url = _TD_BASE + path + "?" + urllib.parse.urlencode(q)
    j = json.loads(_http_get(url, retries=1, timeout=15,
                            headers={"Accept": "application/json"},
                            src_name="twelvedata"))
    if isinstance(j, dict) and (j.get("status") == "error" or j.get("code")):
        raise RuntimeError(f"twelvedata: {j.get('message') or j}")
    return j


def _td_daily(sym, n):
    """Twelve Data 日K → [{date,open,high,low,close,vol}]（升序）。

    adjust=splits 与 Yahoo chart 收盘同口径（拆股复权、不含分红），
    免费层单次最多 5000 根。"""
    size = max(500, min(5000, int(n or 5000)))
    j = _td_get("/time_series", {"symbol": sym, "interval": "1day",
                                 "outputsize": size, "adjust": "splits"})
    out = []
    for v in j.get("values") or []:
        try:
            c = float(v.get("close"))
        except (TypeError, ValueError):
            continue
        if c <= 0 or not v.get("datetime"):
            continue
        out.append({"date": v["datetime"][:10],
                    "open": float(v.get("open") or c),
                    "high": float(v.get("high") or c),
                    "low": float(v.get("low") or c),
                    "close": c,
                    "vol": float(v.get("volume") or 0)})
    out.sort(key=lambda r: r["date"])
    return out


def _td_quote(sym):
    """Twelve Data 快照 → 与 fetch_market_quote 同构 dict（无数据返回 {}）。"""
    q = _td_get("/quote", {"symbol": sym})
    try:
        price = float(q.get("close") or 0)
    except (TypeError, ValueError):
        price = 0.0
    if price <= 0:
        return {}
    try:
        prev = float(q.get("previous_close") or 0)
    except (TypeError, ValueError):
        prev = 0.0
    ts = int(q.get("timestamp") or 0)
    return {
        "name": q.get("name") or "",
        "price": price,
        "prev_close": prev,
        "open": float(q.get("open") or price),
        "high": float(q.get("high") or price),
        "low": float(q.get("low") or price),
        "time": (time.strftime("%Y%m%d%H%M%S", time.gmtime(ts)) if ts
                 else (q.get("datetime") or "").replace("-", "")),
        "currency": q.get("currency"),
        "market": "us",
    }


def fetch_market_daily(full, count=None):
    """多市场日K（v7.5.27 两机协同）：quant 机与本机直连源**并行竞速**，
    第一个有效结果即用——quant 读 tailnet 同源实时库，本机同时拉
    币安(crypto)/TD(美股有key)/Yahoo，谁快用谁，不再串行等 quant 超时。

    quant 连续失败 3 次轻量熔断 120s（期间只跑本机源）；竞速全失败
    抛异常，上层 _get_daily_market 照旧回退本地缓存。
    口径不变：币安 1d UTC 自然日；TD/Yahoo 拆股复权；差量入库整只替换。"""
    n = int(count or CFG.MAX_FETCH_BARS * 2)
    mk = _market_of(full)
    yf = _market_yf_symbol(full)

    def _quant_guarded():
        try:
            r = _fetch_quant(full, n)
            _mkt_race_note(True)
            return r
        except Exception:
            _mkt_race_note(False)
            raise

    fns = []
    if QUANT_URL and not _mkt_race_skip():
        fns.append(("quant", _quant_guarded))
    if mk == "crypto":
        fns.append(("binance", lambda: _fetch_binance_daily(full, n)))
    if mk == "us" and _td_key():
        fns.append(("twelvedata",
                    lambda: _td_daily(_market_yf_symbol(full), n)))
    if mk == "futures" and _fut_is_domestic(full):
        # 国内连续合约 Yahoo 无符号（RB0=F），走新浪直连竞速
        fns.append(("sina", lambda: _fetch_sina_fut_daily(full, n)))
    else:
        fns.append(("yahoo", lambda: _yf_rows(_yf_chart(yf, "1d", "10y"), "1d")))
    try:
        name, rows = _race_sources(fns, timeout=40)
    except Exception:
        # v7.5.82：国内期货竞速全失败时，配置了 Fuyao Key 可作末位兜底
        if _fuyao_ready() and mk == "futures" and _fut_is_domestic(full):
            try:
                rows = _fetch_fuyao_fut_daily(full, n)
                name = "fuyao"
            except Exception as e2:
                flog.info("Fuyao 期货日K兜底失败 %s: %s", full, e2)
                raise
        else:
            raise
    _MKT_DAILY_SRC["src"] = name
    return rows[-n:] if n and len(rows) > n else rows


def fetch_market_quote(full):
    """多市场快照（v7.5.27 两机协同）：quant /api/live 与 Yahoo 并行竞速，
    第一个有效结果即用；quant 实时快照开市按需补拉（8s 新鲜度），闭市
    返回旧快照。竞速全失败时美股再试 TD（不占竞速名额，护免费层额度）。"""
    mk = _market_of(full)
    yf = _market_yf_symbol(full)

    def _yahoo():
        j = _yf_chart(yf, interval="1d", period="5d")
        rows = _yf_rows(j, "1d")
        if not rows:
            raise RuntimeError(f"{full} yahoo 无数据")
        meta = ((j.get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
        last_row = rows[-1]
        prev = 0.0
        # 上一交易日收盘优先（meta.chartPreviousClose 是 5 日窗口起点前的
        # 收盘，直接当昨收会把日涨跌算成多日累计）
        if len(rows) > 1:
            prev = rows[-2]["close"]
        if not prev:
            try:
                prev = float(meta.get("chartPreviousClose") or 0)
            except (TypeError, ValueError):
                prev = 0.0
        if not prev:
            prev = last_row["open"] or last_row["close"]
        ts = int(meta.get("regularMarketTime") or 0)
        return {
            "name": (meta.get("longName") or meta.get("shortName") or ""),
            "price": float(last_row["close"]),
            "prev_close": float(prev),
            "open": float(meta.get("regularMarketOpen") or last_row["open"]),
            "high": float(meta.get("regularMarketDayHigh") or last_row["high"]),
            "low": float(meta.get("regularMarketDayLow") or last_row["low"]),
            "time": (time.strftime("%Y%m%d%H%M%S", time.gmtime(ts))
                     if ts else last_row["date"].replace("-", "")),
            "currency": meta.get("currency"),
            "market": mk,
        }

    def _quant_guarded():
        try:
            r = _fetch_quant_live(full)
            _mkt_race_note(True)
            return r
        except Exception:
            _mkt_race_note(False)
            raise

    fns = []
    if QUANT_URL and getattr(CFG, "LIVE_CHART", True) \
            and not _mkt_race_skip():
        fns.append(("quant-live", _quant_guarded))
    if mk == "futures" and _fut_is_domestic(full):
        fns.append(("sina-fut", lambda: _fetch_sina_fut_quote(full)))
    else:
        fns.append(("yahoo", _yahoo))
    try:
        name, q = _race_sources(fns, timeout=25,
                                prefer="quant-live" if len(fns) > 1 else None,
                                grace=2.5)
        q.setdefault("src", name)
        if mk == "futures" and _fut_is_domestic(full) \
                and not q.get("prev_close"):
            # quant-live 快照缺 prev 且主库无此连续合约行时昨收为 0，
            # 用新浪 nf_ 报价补（同为国内源、字段口径一致）
            try:
                sq = _fetch_sina_fut_quote(full)
                if sq.get("prev_close"):
                    q["prev_close"] = sq["prev_close"]
            except Exception as e2:
                flog.info("新浪期货昨收补齐失败 %s: %s", full, e2)
        return q
    except Exception as e:
        if mk == "us" and _td_key():
            try:
                q = _td_quote(yf)
                if q:
                    q["src"] = "twelvedata"
                    return q
            except Exception as e2:
                flog.info("twelvedata 快照兜底也失败 %s: %s", full, e2)
        raise


def _get_daily_market(full, tail=None):
    """多市场日K（hk/us/fu/crypto）：库缓存 → 同源库/Yahoo → 入库。

    复用 daily_bars（code 前缀区分市场；vol 单位为股，同市场自洽）；
    新鲜判定按市场日历（周六日回退周五）；yf 返回全历史，差量时整只替换
    （同源同口径，无接缝风险）。失败回退本地缓存。

    v7.5.2 加密 UTC：日K缓存只收**已完成**的 UTC 日（UTC 昨日）——当日
    00:00 UTC 才收完，盘中半根由 analyze 的快照实时 bar 合成，绝不写库；
    sm70x 副本库落后时用 Yahoo 补齐最新已完成段（原实现副本非空即不再
    走 Yahoo，crypto 副本停在 11-07 时会每天反复判过期）。"""
    _fstat_inc("calls")
    mk = _market_of(full)
    today = _market_today(full)
    fresh = _market_last_expected(full)
    with db_conn() as conn:
        rows = _db_rows(conn, full)
    if mk == "crypto":
        # 旧版本可能写入 UTC 当日半根日K（本地日期口径），先清掉，避免
        # 次日被当成“已完成”永久沿用。
        stale = [r for r in rows if r["date"] >= today]
        if stale:
            with db_conn(commit=True) as conn:
                conn.execute(
                    "DELETE FROM daily_bars WHERE code=? AND date>=?",
                    (full, today))
            rows = [r for r in rows if r["date"] < today]
    # 每个 UTC 日首次访问：强制回补一次刚收完的 UTC 昨日 bar——兼容旧
    # 版本留下的半根，也吸收数据源在 00:00 后的最终修订；只拉这一次。
    _fin = _MKT_FINALIZED.get(full)
    finalize = bool(mk == "crypto" and rows
                    and rows[-1]["date"] == fresh
                    and not (_fin and _fin[0] == today
                             and time.time() < _fin[1]))
    need = (not rows or len(rows) < 60 or rows[-1]["date"] < fresh
            or finalize)
    if rows and not need:
        _fstat_inc("hit")
        return _display_rows(full, rows, tail)
    if rows and len(rows) >= 60 and rows[-1]["date"] < fresh:
        # v7.5.38：本地库已有历史只是落后 → 立即用本地显示，后台静默补最新，
        # 不再阻塞在网络竞速/超时上（quant/Yahoo 挂时尤其明显）。
        last = _MKT_SWR.get(full)
        if not last or time.time() - last > 600:
            _MKT_SWR[full] = time.time()

            def _bg_pull(code=full):
                try:
                    data = [r for r in fetch_market_daily(code) if _keep(r)]
                    if data:
                        with db_conn(commit=True) as conn:
                            conn.executemany(
                                "INSERT OR REPLACE INTO daily_bars"
                                "(code,date,open,high,low,close,vol) "
                                "VALUES(?,?,?,?,?,?,?)",
                                [(code, r["date"], r["open"], r["high"],
                                  r["low"], r["close"], r["vol"])
                                 for r in data])
                except Exception as e:
                    flog.debug("后台补最新失败 %s: %s", code, e)

            threading.Thread(target=_bg_pull, daemon=True).start()
        _fstat_inc("hit_stale")
        return _display_rows(full, rows, tail)

    def _keep(r):
        """日K是否可入库：crypto 仅已完成 UTC 日；其余收盘后允许今日。"""
        if mk == "crypto":
            return r["date"] < today
        return (r["date"] < today
                or (_allow_today_bar() and r["date"] == today))

    t_pull = time.time()
    info = {}
    try:
        # v6.6.5 同源优先：hk/us/fut 直读 sm701 副本库（训练数据源，特征
        # 口径与模型一致）；副本无该股/落后 → quant 机（v7.5.17，同源
        # 实时库）→ Yahoo 补齐。crypto 同日K只取已完成 UTC 日（副本库
        # 较新时仍优先同源）。
        remote = [r for r in _sm701_market_bars(full) if _keep(r)]
        if remote and remote[-1]["date"] < fresh:
            try:
                yahoo = [r for r in fetch_market_daily(full) if _keep(r)]
            except Exception as e:
                flog.info("多市场 quant/Yahoo 补最新失败 %s: %s", full, e)
                yahoo = []
            if yahoo:
                # 重叠日以 sm70x 同源数据为准，quant/Yahoo 只补缺口/更新日。
                merged = {r["date"]: r for r in remote}
                for r in yahoo:
                    merged.setdefault(r["date"], r)
                remote = [merged[d] for d in sorted(merged)]
                info["src"] = ("sm701副本库+"
                               + (_MKT_DAILY_SRC.get("src") or "yahoo"))
            else:
                info["src"] = "sm701副本库"
        elif remote:
            info["src"] = "sm701副本库"
        else:
            remote = [r for r in fetch_market_daily(full) if _keep(r)]
            if not remote:
                raise RuntimeError("多市场空K线")
            info["src"] = _MKT_DAILY_SRC["src"]
    except Exception as e:
        _fstat_inc("pull_fail")
        flog.info("多市场拉取失败 %s: %s", full, e)
        if rows:
            return _display_rows(full, rows, tail)      # 离线回退缓存
        _record_fail(full, e)
        raise
    with db_conn(commit=True) as conn:
        conn.execute("DELETE FROM failed WHERE code=?", (full,))
        if len(remote) >= len(rows):
            conn.execute("DELETE FROM daily_bars WHERE code=?", (full,))
        conn.executemany(
            "INSERT OR REPLACE INTO daily_bars"
            "(code,date,open,high,low,close,vol) VALUES(?,?,?,?,?,?,?)",
            [(full, r["date"], r["open"], r["high"], r["low"],
              r["close"], r["vol"]) for r in remote])
        rows = _db_rows(conn, full)
    _fstat_inc("pull_ok")
    if mk == "crypto":
        ok = any(r["date"] >= fresh for r in remote)
        _MKT_FINALIZED[full] = (today, time.time() + (172800 if ok else 600))
    flog.info("多市场入库 %s 源=%s %d根 合并后=%d根(末日%s) 耗时=%.0fms",
              full, info.get("src") or "?", len(remote), len(rows),
              rows[-1]["date"] if rows else "-",
              (time.time() - t_pull) * 1000)
    return _display_rows(full, rows, tail)


def _minute_data_from_bars(full, raw, interval="1m", src=""):
    """Bars（[{date,open,high,low,close,vol}] 升序）→ 分时同构数据。

    rows 保留 HHMM 兼容旧绘制；stamps 为 "MM-DD HH:MM"（跨日横轴/光标用）。
    """
    if len(raw) < 2:
        raise RuntimeError("分时数据过短")
    rows, bars, stamps, cum = [], [], [], 0.0
    for b in raw:
        d = str(b.get("date") or "")
        if len(d) < 16:
            continue
        hhmm = d[11:13] + d[14:16]
        stamp = d[5:10] + " " + d[11:16]
        cum += float(b.get("vol") or 0.0)
        rows.append((hhmm, b["close"], cum, 0.0))
        bars.append({"t": hhmm, "stamp": stamp, "open": b["open"],
                     "high": b["high"], "low": b["low"],
                     "close": b["close"], "vol": float(b.get("vol") or 0)})
        stamps.append(stamp)
    if len(rows) < 2:
        raise RuntimeError("分时数据过短")
    day = str(raw[-1].get("date") or "")[:10]
    prev = None
    try:
        with db_conn() as conn:
            r = conn.execute(
                "SELECT close FROM daily_bars WHERE code=? AND date<? "
                "ORDER BY date DESC LIMIT 1",
                (full, day)).fetchone()
        prev = float(r[0]) if r else None
    except Exception:
        prev = None
    return {"day": day, "rows": rows, "bars": bars, "stamps": stamps,
            "prev_close": prev, "interval": interval, "src": src}


def _fetch_minute_market(full, interval="1m"):
    """多市场分时/分钟K（v7.5.4）。

    - crypto：Kraken 公共 OHLC 优先（连续 OHLCV、跨日滚动 720 根），失败
      回落 Yahoo；Yahoo 加密按 interval 取 2~5 天并只保留最近 720 根，
      不再按 UTC 自然日截断；
    - hk/us/futures：Yahoo 对应 interval，period=1d。
    prev_close 取库内前一交易日收盘。
    """
    interval = _minute_interval(interval)
    crypto = _market_of(full) == "crypto"
    if crypto:
        try:
            raw = _kraken_ohlc(full, _KRAKEN_INTERVALS[interval], limit=720)
            data = _minute_data_from_bars(full, raw, interval, src="kraken")
            data["avg5_vol"] = _kraken_avg_daily_vol(full)
            return data
        except Exception as e:
            flog.info("kraken 分时回落 yahoo %s %s: %s", full, interval, e)
    if _market_of(full) == "futures":
        if _fut_is_domestic(full):
            # 国内合约：新浪分钟接口已下线，先试 quant 分钟K
            # （period=<interval>）；无覆盖时抛错走上层缓存回落
            try:
                raw = _fetch_quant_minute(full, interval)
            except Exception as e:
                flog.info("国内期货分钟线无可用源 %s %s: %s",
                          full, interval, e)
                raise RuntimeError(
                    "国内期货分钟线暂无可用数据源（quant 未覆盖分钟K）"
                ) from e
            return _minute_data_from_bars(full, raw, interval,
                                          src="quant-min")
        # 国际期货（GC=F 等）：Yahoo 多日窗口 + 截断，避免只看当日、
        # 夜盘被 period=1d 切掉
        period = {"1m": "2d", "5m": "5d", "15m": "5d",
                  "30m": "5d", "60m": "5d"}.get(interval, "5d")
        raw = _yf_rows(_yf_chart(_market_yf_symbol(full),
                                 interval=interval, period=period),
                       interval)
        return _minute_data_from_bars(full, raw[-720:], interval,
                                      src="yahoo")
    yf = _market_yf_symbol(full)
    period = "1d"
    if crypto:
        period = {"1m": "2d", "5m": "5d", "15m": "5d",
                  "30m": "5d", "60m": "5d"}.get(interval, "5d")
    j = _yf_chart(yf, interval=interval, period=period)
    raw = _yf_rows(j, interval)
    if crypto:
        raw = raw[-720:]
    return _minute_data_from_bars(full, raw, interval, src="yahoo")


def set_market_pool(market):
    """把该市场池写入 stocks 表（搜索补全/预取即用；幂等）。

    v6.6.5：hk/us/futures 优先从 sm701 副本库动态取（实际有数据的代码，
    名称借 sniper 库；futures=82 只国内期货品种 A0 等），fallback 内置池。"""
    dyn = _sm701_market_pool(market)
    pool = dyn if dyn else _MARKET_POOLS.get(market) or []
    label = _MARKET_LABELS.get(market, market)
    n = 0
    try:
        with db_conn(commit=True) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS stocks("
                "code TEXT PRIMARY KEY, name TEXT, industry TEXT, "
                "mktcap REAL, tier TEXT, updated TEXT, "
                "turnover REAL, pe REAL, pb REAL)")
            for code, name in pool:
                conn.execute(
                    "INSERT OR REPLACE INTO stocks VALUES(?,?,?,?,?,?,?,?,?)",
                    (code, name, label, None, None,
                     time.strftime("%Y-%m-%d"), None, None, None))
                n += 1
            # 池替换：清除该市场旧行（如旧 GC=F 池；用户手输代码重输即可）
            if pool:
                marks = ",".join("?" * len(pool))
                conn.execute(
                    f"DELETE FROM stocks WHERE industry=? AND code NOT IN "
                    f"({marks})", (label, *[c for c, _ in pool]))
    except Exception:
        log.exception("市场池写入失败 %s", market)
    return n


def _load_market_mode():
    """启动时从 ini [market] mode 恢复市场模式（A股/港股/美股/期货/加密）。"""
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        set_market_mode(cp.get("market", "mode", fallback="cn").strip())
    except Exception:
        pass


_load_market_mode()


# ================= 指标计算 =================

def sma_period(vals, n):
    out = [None] * len(vals)
    s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= n:
            s -= vals[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(vals, n):
    out, k, e = [], 2 / (n + 1), None
    for v in vals:
        e = v if e is None else v * k + e * (1 - k)
        out.append(e)
    return out


def calc_macd(closes, fast=None, slow=None, signal=None):
    """MACD：EMA(快)-EMA(慢)=DIF、DEA=EMA(DIF,信号)、柱=2(DIF-DEA)。
    周期默认取 CFG（v6.3.2 可调，设置→指标参数）。"""
    fast = int(fast or INDP("MACD_FAST"))
    slow = int(slow or INDP("MACD_SLOW"))
    signal = int(signal or INDP("MACD_SIGNAL"))
    dif = [a - b for a, b in zip(ema(closes, fast), ema(closes, slow))]
    dea_raw = ema(dif, signal)
    dea = [None] * (signal - 1) + dea_raw[signal - 1:]
    hist = [None if dd is None else 2 * (a - dd) for a, dd in zip(dif, dea)]
    return dif, dea, hist


def calc_kdj(rows, n=None, m1=None, m2=None):
    """KDJ：RSV(n) 回看，K/D 分别按 m1/m2 平滑（默认 9/3/3，CFG 可调）。"""
    n = int(n or INDP("KDJ_N"))
    m1 = int(m1 or INDP("KDJ_M1"))
    m2 = int(m2 or INDP("KDJ_M2"))
    ks, ds = [], []
    k = d = 50.0
    for i in range(len(rows)):
        seg = rows[max(0, i - n + 1):i + 1]
        lo = min(r["low"] for r in seg)
        hi = max(r["high"] for r in seg)
        rsv = (rows[i]["close"] - lo) / (hi - lo) * 100 if hi > lo else 50.0
        k = k * (m1 - 1) / m1 + rsv / m1
        d = d * (m2 - 1) / m2 + k / m2
        ks.append(k)
        ds.append(d)
    return ks, ds, [3 * a - 2 * b for a, b in zip(ks, ds)]


def calc_rsi(closes, n=None):
    """RSI（Wilder 平滑）；n 缺省取 INDP("RSI_SHORT")（短周期，信号打分用）。"""
    n = int(n or INDP("RSI_SHORT"))
    out = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(closes)):
        ag = (ag * (n - 1) + gains[i - 1]) / n
        al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def calc_chips(rows, cur_price=None, nbin=None, shares=None):
    """筹码分布：逐日按换手衰减历史筹码，当日成交量在[低,高]区间均匀摊分。

    换手率：shares（总股本，股）给定时用真实换手 = 成交量(手)*100/shares；
    否则退回 量/中位量*2% 启发式（限幅）。两者再乘 CFG.CHIP_DECAY_SCALE
    （v6.1.5 热修⑧：0.5 与同花顺剖面形状对齐——1.0 时老筹码消失过快）。
    nbin 默认 CFG.CHIP_NBIN=360：全历史价格区间下可见窗口约 120+ 桶、柱距 ~3px
    （信号引擎 chip_snapshots/_chip_feats_py 各自用 80/200 桶，不随此处变化）。"""
    nbin = int(nbin or CFG.CHIP_NBIN)
    bars = [r for r in rows
            if r.get("vol") and r.get("low") and r["low"] > 0
            and r["high"] >= r["low"]]
    if len(bars) < 30:
        return None
    lo_p = min(r["low"] for r in bars)
    hi_p = max(r["high"] for r in bars)
    if hi_p <= lo_p:
        return None
    step = (hi_p - lo_p) / nbin
    chips = [0.0] * (nbin + 1)
    med_vol = sorted(r["vol"] for r in bars)[len(bars) // 2] or 1.0
    scale = max(0.05, float(getattr(CFG, "CHIP_DECAY_SCALE", 0.5)))
    use_shares = bool(shares and shares > 0)
    for r in bars:
        if use_shares:
            t = min(0.35, max(0.0005,
                             (r["vol"] * 100.0 / shares) * scale))
        else:
            t = min(0.20, max(0.002,
                             0.02 * (r["vol"] / med_vol) * scale))
        chips = [c * (1.0 - t) for c in chips]
        b_lo = max(0, int((r["low"] - lo_p) / step))
        b_hi = min(nbin, int((r["high"] - lo_p) / step))
        if b_hi <= b_lo:
            chips[b_hi] += r["vol"]
        else:
            share = r["vol"] / (b_hi - b_lo + 1)
            for k in range(b_lo, b_hi + 1):
                chips[k] += share
    tot = sum(chips)
    if tot <= 0:
        return None
    mids = [lo_p + step * (k + 0.5) for k in range(nbin + 1)]
    if cur_price is None or cur_price <= 0:
        cur_price = bars[-1]["close"]
    avg_cost = sum(m * w for m, w in zip(mids, chips)) / tot
    profit = sum(w for m, w in zip(mids, chips) if m <= cur_price) / tot
    p5 = p95 = None
    cum = 0.0
    for m, w in zip(mids, chips):
        cum += w
        if p5 is None and cum >= tot * 0.05:
            p5 = m
        if cum >= tot * 0.95:
            p95 = m
            break

    # 支撑/压力：现价下方/上方“最密集的筹码带”。先做 3bin 平滑，
    # 避免单 bin 噪声；不用“局部极大值”是因为现价切在主峰侧面时，
    # 主力筹码带会落在下降坡上而非局部峰，反而被远处的小凸起压过
    # （实测 002241：全历史口径 压力 27.33 只有 0.7% 筹码，而
    # 24~25 元的厚筹码带被判为“非峰”）。
    def _strongest(below):
        sm = [(chips[max(0, k - 1)] + chips[k]
               + chips[min(nbin, k + 1)]) / 3.0 for k in range(nbin + 1)]
        best_w, best_m = -1.0, None
        for k, m in enumerate(mids):
            if (m < cur_price) == below and sm[k] > best_w:
                best_w, best_m = sm[k], m
        return best_m

    return {"bins": list(zip(mids, chips)),
            "avg_cost": round(avg_cost, 3), "profit": profit,
            "p5": p5, "p95": p95,
            "peak": max(zip(chips, mids))[1],
            "sup": _strongest(True), "res": _strongest(False),
            "cur": cur_price}


def calc_adx(rows, n=None, smooth=None):
    """DMI/ADX：+DI、-DI、ADX。
    n = TR/±DM 的 Wilder 平滑周期，smooth = ADX（DX 平均）平滑周期；
    两者缺省取 INDP("ADX_N") / INDP("ADX_SMOOTH")（v6.3.2 可调）。
    返回 (pdi, mdi, adx) 三条序列，预热期为 None。"""
    n = int(n or INDP("ADX_N"))
    sm = int(smooth or INDP("ADX_SMOOTH"))
    m = len(rows)
    pdi = [None] * m
    mdi = [None] * m
    adx = [None] * m
    if m < n + sm + 1:
        return pdi, mdi, adx
    tr_s = pdm_s = ndm_s = 0.0
    dxs = []
    for i in range(1, m):
        h, l = rows[i]["high"], rows[i]["low"]
        hp, lp = rows[i - 1]["high"], rows[i - 1]["low"]
        pc = rows[i - 1]["close"]
        up = h - hp
        dn = lp - l
        pdm = up if (up > dn and up > 0) else 0.0
        ndm = dn if (dn > up and dn > 0) else 0.0
        tr = max(h - l, abs(h - pc), abs(l - pc))
        if i <= n:
            tr_s += tr
            pdm_s += pdm
            ndm_s += ndm
        else:
            # Wilder 平滑
            tr_s = tr_s - tr_s / n + tr
            pdm_s = pdm_s - pdm_s / n + pdm
            ndm_s = ndm_s - ndm_s / n + ndm
        if i >= n and tr_s > 0:
            pdi[i] = 100.0 * pdm_s / tr_s
            mdi[i] = 100.0 * ndm_s / tr_s
            s = pdi[i] + mdi[i]
            dxs.append(100.0 * abs(pdi[i] - mdi[i]) / s if s > 0 else 0.0)
            if len(dxs) >= sm:
                if adx[i - 1] is None:
                    adx[i] = sum(dxs[-sm:]) / sm
                else:
                    adx[i] = (adx[i - 1] * (sm - 1) + dxs[-1]) / sm
    return pdi, mdi, adx


def calc_boll(closes, n=None, k=None):
    """布林带：中轨=n日SMA，上下轨=中轨±k倍标准差（默认/范围取 CFG）。
    返回 (mid, up, low) 三条序列，预热期为 None。"""
    n = int(n or INDP("BOLL_N"))
    k = float(INDP("BOLL_K") if k is None else k)
    mid = sma_period(closes, n)
    up = [None] * len(closes)
    low = [None] * len(closes)
    for i in range(n - 1, len(closes)):
        seg = closes[i - n + 1:i + 1]
        m = mid[i]
        sd = (sum((x - m) ** 2 for x in seg) / n) ** 0.5
        up[i] = m + k * sd
        low[i] = m - k * sd
    return mid, up, low


def _band_fit_score(rows, mas, vr_arr):
    """波段适合度评分（0-100）：用实时技术特征判断该股是否适合做短线波段。

    适合波段的特征：波动率适中、趋势明确、量能活跃、非单边阴跌。
    返回分越高越适合波段（≥60 判为适合）。
    """
    try:
        if len(rows) < 60:
            return 50.0
        closes = [r["close"] for r in rows]
        c = closes[-1]
        # 1) 波动率（近20日日收益标准差年化）：适中偏高加分
        rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
        r20 = rets[-20:]
        import statistics
        vol = statistics.stdev(r20) if len(r20) > 1 else 0
        vol_score = 0.0
        # 日均波动 1%~3% 视为波段友好区间
        if 0.008 <= vol <= 0.04:
            vol_score = 25.0
        elif vol < 0.008:
            vol_score = 5.0          # 太死水，无波段空间
        else:
            vol_score = 15.0          # 波动过大，风险高
        # 2) 趋势强度：MA20 斜率 + 价格相对 MA20 位置
        ma20 = mas[20][-1] if mas[20][-1] else c
        ma20p = mas[20][-6] if len(mas[20]) > 6 and mas[20][-6] else ma20
        slope = (ma20 - ma20p) / ma20p if ma20p else 0
        dist = (c - ma20) / ma20 if ma20 else 0
        trend = 0.0
        if slope > 0.002 and 0 < dist < 0.06:      # 温和上行且未过度偏离
            trend = 30.0
        elif slope > 0 and dist > -0.03:
            trend = 20.0
        elif slope < -0.002:
            trend = 5.0                             # 单边下行，不适合波段
        else:
            trend = 15.0
        # 3) 量能活跃度：近期量比
        vr = vr_arr[-1] if vr_arr else None
        vol_active = 0.0
        if vr is None:
            vol_active = 15.0
        elif 0.8 <= vr <= 2.5:
            vol_active = 25.0                       # 量能活跃且未过度
        elif vr > 2.5:
            vol_active = 12.0                       # 放量过猛，注意见顶
        else:
            vol_active = 8.0                        # 缩量，波段乏力
        # 4) 非单边阴跌：近60日整体趋势
        ma60 = mas[60][-1] if mas[60][-1] else c
        long_trend = 0.0
        if c >= ma60:
            long_trend = 20.0
        else:
            long_trend = 5.0
        return round(vol_score + trend + vol_active + long_trend, 1)
    except Exception:
        return 50.0


def _trend_track_signals(disp_rows, mas, idx_chg_by_date, idx_chg_today):
    """长周期趋势跟踪信号（用于不适合波段的标的）。

    以 MA20 与 MA60 的金叉/死叉为主信号，叠加 MA20 斜率与大盘环境过滤；
    信号少而稳，持有周期长，避免阴跌中被频繁套牢。
    返回与现有多维信号相同格式的列表 [(index, date, "BUY"/"SELL", 理由)]。
    """
    signals = []
    if len(disp_rows) < 60:
        return signals
    closes = [r["close"] for r in disp_rows]
    ma20 = mas[20]
    ma60 = mas[60]
    prev_state = None          # 0=空仓/无趋势, 1=多头持有
    # 从近 120 根开始扫描
    start = max(1, len(disp_rows) - 120)
    for i in range(start, len(disp_rows)):
        m20 = ma20[i]
        m60 = ma60[i]
        if m20 is None or m60 is None or m20 <= 0 or m60 <= 0:
            continue
        c = closes[i]
        # MA20 斜率
        m20p = ma20[i - 1] if i >= 1 and ma20[i - 1] else m20
        slope20 = (m20 - m20p) / m20p if m20p else 0
        # MA60 前值
        m60p = ma60[i - 1] if i >= 1 and ma60[i - 1] else m60
        # 大盘环境过滤（只用当日大盘涨跌，避免引用“今日”数据造成前视）
        ic = idx_chg_by_date.get(disp_rows[i]["date"])
        idx_ok = True
        if ic is not None:
            idx_ok = ic > -1.2     # 当日大盘未大幅走弱
        # 金叉：MA20 上穿 MA60 且斜率向上
        if (m20 > m60 and m20p <= m60p
                and slope20 > 0 and idx_ok):
            if prev_state != 1:
                signals.append((i, disp_rows[i]["date"], "BUY",
                                "趋势金叉 MA20上穿MA60 且斜率向上"))
                prev_state = 1
        # 死叉：MA20 下穿 MA60，或趋势破坏
        elif m20 < m60 and m20p >= m60p:
            if prev_state == 1:
                signals.append((i, disp_rows[i]["date"], "SELL",
                                "趋势死叉 MA20下穿MA60"))
                prev_state = 0
    return signals


def _dedup_signals(signals):
    """压缩连续同向信号（同一方向只保留首条）。

    回测中持仓期的重复 BUY / 空仓期的重复 SELL 本就会被忽略，
    压缩后图上标注与「最近买卖信号」不再出现成串重复 B/S。"""
    out = []
    prev = None
    for s in signals:
        if s[2] != prev:
            out.append(s)
            prev = s[2]
    return out


def _exec_mode():
    """成交价口径（环境变量 EXEC_PX，默认 close）：
    close = 信号次日收盘成交（早盘信号，默认）；open = 信号次日开盘成交。"""
    return os.environ.get("EXEC_PX", "close").lower()


_SIG_CONF_RE = re.compile(r"概率\s*([0-9]*\.?[0-9]+)")


def _signal_conf(txt, typ="BUY"):
    """从 sm701 信号说明解析置信度（概率）；空头用 1-概率（quant 口径）。

    非 sm701 信号没有概率 → None（自适应杠杆时不加杠杆，按 1×）。"""
    m = _SIG_CONF_RE.search(txt or "")
    if not m:
        return None
    try:
        p = max(0.0, min(1.0, float(m.group(1))))
    except ValueError:
        return None
    return p if typ != "SELL" else 1.0 - p


def _conf_leverage(conf, max_lev, lo=0.55, hi=0.60):
    """quant 置信度杠杆：lev=1+(max-1)*clip((conf-lo)/(hi-lo),0,1)。"""
    try:
        max_lev = max(1.0, min(20.0, float(max_lev or 1.0)))
        lo = float(lo)
        hi = max(lo + 1e-9, float(hi))
        if conf is None:
            return 1.0
        x = (float(conf) - lo) / (hi - lo)
        x = max(0.0, min(1.0, x))
        return max(1.0, min(20.0, 1.0 + (max_lev - 1.0) * x))
    except (TypeError, ValueError):
        return 1.0


def _entry_lev(cfg, typ, txt):
    """按市场配置 + 信号置信度算实际杠杆；融资关闭/无置信度=1×。"""
    max_lev = float((cfg or {}).get("leverage") or 1.0)
    if not (cfg or {}).get("finance"):
        return 1.0, None
    if not (cfg or {}).get("adaptive"):
        return max_lev, _signal_conf(txt, typ)
    conf = _signal_conf(txt, typ)
    return _conf_leverage(conf, max_lev,
                          (cfg or {}).get("conf_lo", 0.55),
                          (cfg or {}).get("conf_hi", 0.60)), conf


_TREND_BLOCK = "【MA60闸门】"
_SM702_BLOCK = "【sm702否决】"
_BLOCK_MARKS = (_TREND_BLOCK, _SM702_BLOCK)


def _sm702_mult_at(full, typ, date):
    """sm702 仓位倍数（无模型/未开启/无该日预测 = 1.0；0 = 否决）。"""
    if not CFG.SM702_ON or not date:
        return 1.0
    try:
        rec = sm702_pred_map(full).get(str(date)[:10])
        if not rec:
            return 1.0
        return float(sm702_mult(rec, typ, CFG.SM702_MULT_SCALE,
                                CFG.SM702_MULT_MAX, CFG.SM702_MIN_RATE))
    except Exception:
        return 1.0


def _sm702_filter(signals, rows, full):
    """crypto BUY 的 sm702 否决层（v7.5.11）：top-q 止损概率/胜率不足时标记。

    与 MA60 闸门一样保留信号并打标（图上空心 B），回测层跳过开仓；
    SELL 保留用于离场（空头开仓倍数由 sm702_mults 控制）。
    """
    if not signals or not rows or not CFG.SM702_ON:
        return signals
    if _market_of(full) != "crypto":
        return signals
    try:
        mp = sm702_pred_map(full)
    except Exception:
        return signals
    if not mp:
        return signals
    out = []
    for s in signals:
        s2 = s
        if s[2] == "BUY" and s[0] < len(rows):
            rec = mp.get(rows[s[0]].get("date"))
            veto = sm702_veto(rows, s[0], full, CFG.SM702_Q,
                              CFG.SM702_PERSIST)
            mul = 1.0 if not rec else sm702_mult(
                rec, "BUY", CFG.SM702_MULT_SCALE, CFG.SM702_MULT_MAX,
                CFG.SM702_MIN_RATE)
            if veto or mul <= 0:
                s2 = (s[0], s[1], s[2],
                      _SM702_BLOCK + (s[3] if len(s) > 3 else ""))
        out.append(s2)
    return out


def _crypto_trend_filter(signals, rows, full):
    """crypto MA60 趋势闸门（v7.5.10）：压缩后给跌破 MA60 的 BUY 打标记。

    必须在 `_dedup_signals` 之后执行：先丢 BUY 会让连续 SELL 被压缩成一条，
    图上近期买卖点消失。这里保留 BUY（图上画空心 B + 标注），由
    `_bt_simulate(trend=True)` 跳过开仓；SELL 保留用于离场。"""
    if not signals or not rows:
        return signals
    if _market_of(full) != "crypto" or not CFG.TRADE_TREND.get("crypto"):
        return signals
    out = []
    for s in signals:
        s2 = s
        if s[2] == "BUY" and s[0] < len(rows):
            i = s[0]
            if i >= 59:
                m60 = sum(r.get("close") or 0.0
                          for r in rows[i - 59:i + 1]) / 60.0
                if (rows[i].get("close") or 0.0) < m60:
                    s2 = (s[0], s[1], s[2],
                          _TREND_BLOCK + (s[3] if len(s) > 3 else ""))
        out.append(s2)
    return out


def _sig_lev_text(full, typ, txt, date=None):
    """K线买卖点悬停说明：实际杠杆（quant 置信度公式）与调仓成数。"""
    cfg = _trade_cfg(full)
    if (txt or "").startswith(_TREND_BLOCK):
        return "MA60 下方·趋势闸门拦截（不交易）"
    if (txt or "").startswith(_SM702_BLOCK):
        return "sm702 止损概率高·否决买入（不交易）"
    if typ == "SELL" and not cfg.get("short"):
        return "平多（未开启做空）"
    lev, conf = _entry_lev(cfg, typ, txt)
    _smul = _sm702_mult_at(full, typ, date) if date else 1.0
    _sm_txt = ""
    if _smul <= 0:
        return "sm702 胜率不足·否决（不交易）"
    if abs(_smul - 1.0) > 1e-9:
        lev = max(1.0, min(cfg.get("leverage", lev), lev * _smul))
        _sm_txt = f"×sm702 {_smul:.1f}"
    side = "多" if typ == "BUY" else "空"
    if not cfg.get("finance"):
        _bp = float(cfg.get("base_pct") or 10.0) / 10.0
        return f"{side} 1.0x（未融资）· 调仓至{_bp:.1f}成（名义{_bp:.1f}成）"
    cs = (f"，置信{conf:.2f}" if conf is not None
          else "，无概率→1x")
    base = float(cfg.get("base_pct") or 10.0)
    return (f"{side} {lev:.1f}x（上限{cfg.get('leverage', 1):g}x{cs}{_sm_txt}）"
            f" · 调仓至{base / 10.0:.1f}成（名义{base * lev / 10.0:.1f}成）")


def _bt_simulate(rows, signals, rp, mode="long", leverage=1.0,
                 market="", adaptive=False, conf_lo=0.55, conf_hi=0.60,
                 trend=False, maxdd=0.0, sm702_mults=None):
    """单段事件回测：支持多头/空头/双向（v7.5.7；v7.5.9 逐笔杠杆/重置）。

    mode:
      - long  ：BUY 开多 / SELL 平多（原口径）
      - short ：SELL 开空 / BUY 平空；空头收益 = entry/exit - 1
      - both  ：BUY 平空并开多、SELL 平多并开空（反转系统，单账户）
    leverage：配置杠杆上限（融资/杠杆倍数）。
    maxdd（v7.5.12）：**仅 crypto** 生效。权益从峰值回撤达到 maxdd%（默认
      50）时，按回撤阈值对应的价格平仓并停止后续开仓；0=关闭。
    adaptive/conf_lo/conf_hi（v7.5.9）：置信度自适应——每笔开仓从信号
      说明解析 sm701 概率，按 quant 口径
      `lev = 1+(leverage-1)×clip((conf-conf_lo)/(conf_hi-conf_lo),0,1)`
      计算实际杠杆；空头置信度=1-概率；无概率/融资关闭时 1×。
    爆仓（v7.5.9）：逐笔按实际杠杆含维持保证金 0.5% 计算强平价，持仓
      期间用 low/high 检查；触发即按强平价平仓、ret_lev=-100%，随后
      **净值重置为 1.0** 继续回测（detail.reset=True，curves 标注断点）。
    逐笔：detail 同时给出价格收益 ret 与杠杆后收益 ret_lev；
      trades_list 仍为价格收益（兼容），trades_lev 为杠杆后收益。
    早盘信号：T 日收盘生成、T+1 日收盘成交；止损单用 T-1 日 ATR 设定。
    rp["use_atr_stop"]=False 时用 stop_loss_pct/take_profit_pct/max_hold_days。
    返回指标 dict（curve/trades_list/trades_lev/detail 等）。"""
    n = len(rows)
    mode = mode if mode in ("long", "short", "both") else "long"
    try:
        lev = max(1.0, min(20.0, float(leverage or 1.0)))
    except (TypeError, ValueError):
        lev = 1.0
    try:
        conf_lo = max(0.0, min(0.99, float(conf_lo)))
        conf_hi = max(conf_lo + 1e-9, min(1.0, float(conf_hi)))
    except (TypeError, ValueError):
        conf_lo, conf_hi = 0.55, 0.60
    adaptive = bool(adaptive)
    mmr = 0.005             # 维持保证金率：强平价 = 1/lev - mmr
    # v7.5.9：MA60 趋势闸门（加密默认开；平仓不受限）
    ma60 = [None] * n
    if trend:
        run = 0.0
        for i in range(n):
            run += rows[i]["close"]
            if i >= 60:
                run -= rows[i - 60]["close"]
            if i >= 59:
                ma60[i] = run / 60.0
    sig_map = {s[0] + 1: s[2] for s in signals if s[0] + 1 < n}
    sig_txt = {s[0] + 1: (s[3] if len(s) > 3 else "")
               for s in signals if s[0] + 1 < n}
    atrs = [0.0] * n
    for i in range(14, n):
        atrs[i] = sum(max(rows[j]["high"] - rows[j]["low"],
                          abs(rows[j]["high"] - rows[j-1]["close"]),
                          abs(rows[j]["low"] - rows[j-1]["close"]))
                      for j in range(i - 13, i + 1)) / 14
    exec_open = _exec_mode() == "open"
    pct_exit = rp.get("use_atr_stop") is False
    stop_pct = max(0.0, _st_num(rp.get("stop_loss_pct"), 0.0) or 0.0)
    take_pct = max(0.0, _st_num(rp.get("take_profit_pct"), 0.0) or 0.0)
    max_hold = max(0, int(_st_num(rp.get("max_hold_days"), 0) or 0))
    atr_mult = rp["atr_mult"]
    trail_ratio = rp["trail_ratio"]
    trail_trig = rp["trail_trigger"]
    eq = 1.0
    pos = 0                 # 0=空仓，1=多，-1=空
    entry = None
    entry_i = None
    extreme = None          # 多头最高价 / 空头最低价
    trade_lev = lev         # 当前持仓实际杠杆（自适应后）
    trade_conf = None       # 当前持仓信号置信度
    liq_px = None           # 当前持仓强平价
    trades = []             # 价格收益（兼容）
    trades_lev = []         # 杠杆后收益
    details = []
    curve = []
    liq_count = 0
    reset_count = 0
    dd_count = 0
    dd_hit = False
    peak_eq = 1.0
    bankrupt = False

    def _eff_lev(i, typ):
        """开仓实际杠杆：quant 置信度公式 × sm702 倍数；0=否决。"""
        conf = _signal_conf(sig_txt.get(i, ""), typ)
        if adaptive and conf is not None:
            x = (conf - conf_lo) / max(conf_hi - conf_lo, 1e-9)
            x = max(0.0, min(1.0, x))
            lv = 1.0 + (lev - 1.0) * x
        elif adaptive:
            lv = 1.0
        else:
            lv = lev
        _m = float((sm702_mults or {}).get(
            rows[i].get("date") if i < len(rows) else "", 1.0) or 0.0)
        if _m <= 0:
            return 0.0, conf
        lv = min(lev, max(1.0, lv * _m))
        return max(1.0, min(20.0, lv)), conf

    def _liq_price(px, side, lv):
        """强平价：多 = entry*(1-1/lev+mmr)，空 = entry*(1+1/lev-mmr)。"""
        if side == 1:
            return px * (1.0 - 1.0 / lv + mmr)
        return px * (1.0 + 1.0 / lv - mmr)

    def _close(i, px, reason, forced=False):
        nonlocal eq, pos, entry, entry_i, extreme, trade_lev, liq_px, trade_conf
        if pos == 0 or entry is None or not px:
            return
        side = "多" if pos == 1 else "空"
        ret = (px / entry - 1.0) if pos == 1 else (entry / px - 1.0)
        ret_lev = -1.0 if forced else trade_lev * ret
        trades.append(ret)
        trades_lev.append(ret_lev)
        eq = max(0.0, eq * (1.0 + ret_lev))
        details.append({
            "entry_i": entry_i, "entry_date": rows[entry_i]["date"],
            "entry_px": entry, "exit_i": i, "exit_date": rows[i]["date"],
            "exit_px": px, "ret": ret, "ret_lev": ret_lev,
            "lev": trade_lev, "conf": trade_conf,
            "liq_px": liq_px, "liq_hit": bool(forced), "reset": bool(forced),
            "maxdd": ("回撤" in (reason or "")),
            "side": side, "reason": reason})
        pos = 0
        entry = entry_i = extreme = None
        trade_lev = lev
        trade_conf = None
        liq_px = None

    def _long_exit(i, c, h, l, o, prev_ext):
        if pct_exit:
            stop_px = entry * (1.0 - stop_pct / 100.0) \
                if stop_pct > 0 else None
            take_px = entry * (1.0 + take_pct / 100.0) \
                if take_pct > 0 else None
            if stop_px is not None and l <= stop_px:
                return (o if (o and o <= stop_px) else stop_px), \
                    f"止损 {stop_pct:g}%"
            if take_px is not None and h >= take_px:
                return (o if (o and o >= take_px) else take_px), \
                    f"止盈 {take_pct:g}%"
            if max_hold > 0 and entry_i is not None \
                    and (i - entry_i) >= max_hold:
                return c, f"最长持有 {max_hold} 天"
            return None, ""
        atr_prev = atrs[i - 1] if i > 0 else 0.0
        atr_stop = (entry - atr_mult * atr_prev) if atr_prev > 0 \
            else entry * 0.95
        trailing = prev_ext > entry * trail_trig
        trail_stop = prev_ext * trail_ratio if trailing else atr_stop
        if l <= trail_stop:
            return (o if (o and o <= trail_stop) else trail_stop), \
                ("移动止盈" if trailing else "ATR止损")
        return None, ""

    def _short_exit(i, c, h, l, o, prev_ext):
        if pct_exit:
            stop_px = entry * (1.0 + stop_pct / 100.0) \
                if stop_pct > 0 else None
            take_px = entry * (1.0 - take_pct / 100.0) \
                if take_pct > 0 else None
            if stop_px is not None and h >= stop_px:
                return (o if (o and o >= stop_px) else stop_px), \
                    f"止损 {stop_pct:g}%"
            if take_px is not None and l <= take_px:
                return (o if (o and o <= take_px) else take_px), \
                    f"止盈 {take_pct:g}%"
            if max_hold > 0 and entry_i is not None \
                    and (i - entry_i) >= max_hold:
                return c, f"最长持有 {max_hold} 天"
            return None, ""
        atr_prev = atrs[i - 1] if i > 0 else 0.0
        atr_stop = (entry + atr_mult * atr_prev) if atr_prev > 0 \
            else entry * 1.05
        trailing = prev_ext < entry * (2.0 - trail_trig)
        trail_stop = (prev_ext * (2.0 - trail_ratio)) \
            if trailing else atr_stop
        if h >= trail_stop:
            return (o if (o and o >= trail_stop) else trail_stop), \
                ("移动止盈" if trailing else "ATR止损")
        return None, ""

    for i, r in enumerate(rows):
        c = r["close"]
        h = r["high"]
        l = r["low"]
        o = r.get("open") or c
        typ = sig_map.get(i)
        px_fill = o if exec_open else c
        if pos == 0:
            peak_eq = max(peak_eq, eq)

        if pos != 0:
            # ① 先查强平（交易所先于止损成交）：用当日 low/high 触发
            if liq_px is not None and (
                    (pos == 1 and l <= liq_px) or
                    (pos == -1 and h >= liq_px)):
                # 跳空穿过强平价时按开盘价成交（现实更差，亏幅仍封顶 -100%）
                fill = (min(o, liq_px) if pos == 1 else max(o, liq_px))
                _close(i, fill, "爆仓（净值重置）", forced=True)
                liq_count += 1
                reset_count += 1
                bankrupt = True
                curve.append(0.0)
                eq = 1.0            # 爆仓后净值归 1，继续观察后续信号
                peak_eq = 1.0
                continue
            # ② 加密最大回撤平仓：仅 crypto；峰值按收盘权益确认
            if market == "crypto" and maxdd > 0:
                if pos == 1:
                    peak_eq = max(peak_eq,
                                  eq * (1.0 + trade_lev * (c / entry - 1.0)))
                    bad_eq = eq * (1.0 + trade_lev * (l / entry - 1.0))
                else:
                    peak_eq = max(peak_eq,
                                  eq * (1.0 + trade_lev * (1.0 - c / entry)))
                    bad_eq = eq * (1.0 + trade_lev * (1.0 - h / entry))
                stop_eq = peak_eq * (1.0 - maxdd / 100.0)
                if peak_eq > 0 and bad_eq <= stop_eq and eq > 0:
                    if pos == 1:
                        dd_px = entry * (1.0 + (stop_eq / eq - 1.0)
                                          / trade_lev)
                    else:
                        dd_px = entry / (1.0 + (stop_eq / eq - 1.0)
                                          / trade_lev)
                    eq0 = eq
                    _close(i, dd_px, f"回撤{maxdd:g}%平仓")
                    tgt = (stop_eq / eq0 - 1.0) if eq0 > 0 else -1.0
                    tgt = max(-1.0, min(0.0, tgt))
                    if trades_lev:
                        trades_lev[-1] = tgt
                    if details:
                        details[-1]["ret_lev"] = tgt
                    eq = max(0.0, stop_eq)
                    dd_count += 1
                    dd_hit = True
                    peak_eq = eq      # 以平仓后权益为新峰值，可继续开仓
                    curve.append(eq)
                    continue
            # ③ 再查策略止损/止盈
            prev_ext = extreme if extreme is not None else entry
            if pos == 1:
                extreme = max(prev_ext, h)
                exit_px, reason = _long_exit(i, c, h, l, o, prev_ext)
            else:
                extreme = min(prev_ext, l)
                exit_px, reason = _short_exit(i, c, h, l, o, prev_ext)
            if exit_px is not None:
                _close(i, exit_px, reason)
                curve.append(eq)
                continue

        if typ == "BUY":
            if pos == -1:
                _close(i, px_fill, "信号平空")
            _trend_ok = (not trend or ma60[i] is None
                         or c >= ma60[i])
            _blk = any((sig_txt.get(i) or "").startswith(_m)
                       for _m in _BLOCK_MARKS)
            if pos == 0 and mode in ("long", "both") and c and _trend_ok \
                    and not _blk:
                trade_lev, trade_conf = _eff_lev(i, "BUY")
                if trade_lev > 0:
                    liq_px = _liq_price(px_fill, 1, trade_lev)
                    pos, entry, entry_i, extreme = 1, px_fill, i, px_fill
        elif typ == "SELL":
            if pos == 1:
                _close(i, px_fill, "信号卖出")
            _trend_ok = (not trend or ma60[i] is None
                         or c < ma60[i])
            if pos == 0 and mode in ("short", "both") and c and _trend_ok:
                trade_lev, trade_conf = _eff_lev(i, "SELL")
                if trade_lev > 0:
                    liq_px = _liq_price(px_fill, -1, trade_lev)
                    pos, entry, entry_i, extreme = -1, px_fill, i, px_fill

        # 开盘成交时同日盘中仍可能强平（收盘成交时 low/high 在成交前，跳过）
        if exec_open and pos != 0 and liq_px is not None and (
                (pos == 1 and l <= liq_px) or
                (pos == -1 and h >= liq_px)):
            fill = (min(o, liq_px) if pos == 1 else max(o, liq_px))
            _close(i, fill, "爆仓（净值重置）", forced=True)
            liq_count += 1
            reset_count += 1
            bankrupt = True
            curve.append(0.0)
            eq = 1.0
            continue

        if pos == 1:
            curve.append(eq * max(0.0, 1.0 + trade_lev * (c / entry - 1.0)))
        elif pos == -1:
            curve.append(eq * max(0.0, 1.0 + trade_lev * (1.0 - c / entry)))
        else:
            curve.append(eq)

    floating = None
    if pos == 1:
        floating = rows[-1]["close"] / entry - 1.0
    elif pos == -1:
        floating = entry / rows[-1]["close"] - 1.0
    if floating is not None and entry_i is not None:
        last_c = rows[-1]["close"]
        details.append({
            "entry_i": entry_i, "entry_date": rows[entry_i]["date"],
            "entry_px": entry, "exit_i": None, "exit_date": None,
            "exit_px": last_c, "ret": floating,
            "ret_lev": trade_lev * floating, "lev": trade_lev,
            "conf": trade_conf, "liq_px": liq_px, "liq_hit": False,
            "reset": False, "maxdd": False,
            "side": "多" if pos == 1 else "空", "reason": "持仓中"})

    wins = len([t for t in trades if t > 0])
    losses = len([t for t in trades if t <= 0])
    import datetime
    d0 = datetime.date.fromisoformat(rows[0]["date"])
    d1 = datetime.date.fromisoformat(rows[-1]["date"])
    years = max((d1 - d0).days / 365.25, 0.25)
    total = curve[-1] if curve else 1.0
    ann = total ** (1 / years) - 1 if total > 0 else -1.0
    peak = 0.0
    mdd = 0.0
    for v in curve:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1)
    avg_win = sum(t for t in trades if t > 0) / wins if wins else 0
    avg_loss = sum(t for t in trades if t <= 0) / losses if losses else 0
    # 杠杆后口径（v7.5.8）：盈亏比与均盈/均亏按逐笔 ret_lev 统计
    lw = [t for t in trades_lev if t > 0]
    ll = [t for t in trades_lev if t <= 0]
    avg_win_lev = sum(lw) / len(lw) if lw else 0
    avg_loss_lev = sum(ll) / len(ll) if ll else 0
    eff = [d.get("lev") for d in details if d.get("lev")]
    return {
        "trades": len(trades) + (1 if floating is not None else 0),
        "closed": len(trades), "wins": wins, "losses": losses,
        "winrate": wins / len(trades) if trades else None,
        "total": total - 1, "ann": ann, "mdd": mdd,
        "floating": floating, "avg_win": avg_win, "avg_loss": avg_loss,
        "profit_loss": avg_win / abs(avg_loss) if avg_loss != 0 else float('inf'),
        "avg_win_lev": avg_win_lev, "avg_loss_lev": avg_loss_lev,
        "profit_loss_lev": (avg_win_lev / abs(avg_loss_lev)
                            if avg_loss_lev != 0 else float('inf')),
        "liq_count": liq_count, "reset_count": reset_count,
        "dd_count": dd_count, "dd_hit": bool(dd_hit),
        "bankrupt": bool(bankrupt),
        "avg_lev": (sum(eff) / len(eff)) if eff else lev,
        "max_lev": max(eff) if eff else lev,
        "adaptive": adaptive, "conf_lo": conf_lo, "conf_hi": conf_hi,
        "trend": bool(trend), "maxdd": float(maxdd),
        "curve": curve, "trades_list": trades, "trades_lev": trades_lev,
        "detail": details, "mode": mode, "market": market,
        "leverage": lev,
    }

def _bt_exit_note(rp):
    """回测退出规则说明（外部策略用显式百分比参数，v6.6.0）。"""
    rp = rp or {}
    if rp.get("use_atr_stop") is False:
        bits = []
        if rp.get("stop_loss_pct"):
            bits.append(f"止损{rp['stop_loss_pct']:g}%")
        if rp.get("take_profit_pct"):
            bits.append(f"止盈{rp['take_profit_pct']:g}%")
        if rp.get("max_hold_days"):
            bits.append(f"最长持有{int(rp['max_hold_days'])}天")
        return "、".join(bits) if bits else "无额外止损（仅策略信号）"
    return "ATR止损+移动止盈"


def _rank_avg(vals):
    """平均秩（并列取平均），用于 Spearman IC。"""
    n = len(vals)
    order = sorted(range(n), key=lambda k: vals[k])
    r = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            r[order[k]] = avg
        i = j + 1
    return r


def _signal_ic(rows, signals, horizon=5, invert=False):
    """信号方向(+1买/-1卖) 与未来 horizon 日收益的 Spearman IC。

    返回 (ic, n)：ic 为 None 表示样本不足/无区分度。"""
    pairs = []
    n_all = len(rows)
    for s in signals:
        i = s[0]
        if i + horizon >= n_all:
            continue
        c0, c1 = rows[i].get("close"), rows[i + horizon].get("close")
        if not c0 or not c1 or c0 <= 0:
            continue
        sgn = 1.0 if s[2] == "BUY" else -1.0
        if invert:
            sgn = -sgn
        pairs.append((sgn, c1 / c0 - 1.0))
    n = len(pairs)
    if n < 5:
        return None, n
    rx = _rank_avg([p[0] for p in pairs])
    ry = _rank_avg([p[1] for p in pairs])
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx <= 1e-12 or dy <= 1e-12:
        return None, n
    return num / (dx * dy), n


# ---- v7.5.76 双因子（sm701 + 消融优胜，动态权重，严格防前视）----
# 口径：单股连续分数对未来 H 日收益的 Spearman IC（与 _signal_ic 同秩口径，
# 但用连续分数而非稀疏买卖点，后者方向翻转太少 IC 退化）。
# 权重估计：每 BLOCK 日为一段，w 只在「t+H < 段起点」的已实现样本上网格
# 寻优（embargo=H），再用于本段——任意时点权重只依赖当时已收盘可知的数据；
# 标准化亦用扩展窗严格过去段（t 之前）均值/方差。验证段信号同此因果规则
# 滚动生成（walk-forward 交易，非用未来调权重）。
DUAL_H = 5               # IC 预测窗（与 sm701 h5/荐股 IC 确认同窗）
DUAL_BLOCK = 60          # 权重更新块（交易日）
DUAL_LOOKBACK = 250      # 单次估权回看窗
DUAL_GRID = tuple(round(0.1 * k, 2) for k in range(11))
DUAL_BUY_TH, DUAL_SELL_TH = 0.35, 0.0


def _fwd_ret_series(rows, horizon=DUAL_H):
    """fwd[t] = close[t+H]/close[t]-1（仅供 IC 配对；t+H 越界为 None）。"""
    n = len(rows)
    out = [None] * n
    for t in range(n - horizon):
        c0, c1 = rows[t].get("close"), rows[t + horizon].get("close")
        if c0 and c1 and c0 > 0:
            out[t] = c1 / c0 - 1.0
    return out


def _series_ic(score, fwd, i0=0, i1=None):
    """连续分数 vs 未来收益 Spearman IC，区间 [i0,i1)。返回 (ic, n)。"""
    n = len(score)
    i1 = n if i1 is None else min(i1, n)
    pairs = [(score[t], fwd[t]) for t in range(max(0, i0), i1)
             if score[t] is not None and fwd[t] is not None]
    if len(pairs) < 20:
        return None, len(pairs)
    rx = _rank_avg([p[0] for p in pairs])
    ry = _rank_avg([p[1] for p in pairs])
    m = len(pairs)
    mx, my = sum(rx) / m, sum(ry) / m
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx <= 1e-12 or dy <= 1e-12:
        return None, m
    return num / (dx * dy), m


def _causal_z(x, min_n=20):
    """扩展窗标准化：z[t] 只用 x[:t]（t 不含自身）均值/方差，防前视。"""
    n = len(x)
    out = [None] * n
    s = s2 = 0.0
    cnt = 0
    for t in range(n):
        if cnt >= min_n and x[t] is not None:
            mu = s / cnt
            var = max(s2 / cnt - mu * mu, 1e-12)
            out[t] = (x[t] - mu) / math.sqrt(var)
        if x[t] is not None:
            s += x[t]
            s2 += x[t] * x[t]
            cnt += 1
    return out


def _state_series(signals, n):
    """买卖点 → 持仓状态分数：BUY 后 +1、SELL 后 -1、首信号前 0（因果）。"""
    by_i = {}
    for s in signals or []:
        if 0 <= s[0] < n:
            by_i[s[0]] = 1.0 if s[2] == "BUY" else -1.0
    out = []
    cur = 0.0
    for t in range(n):
        if t in by_i:
            cur = by_i[t]
        out.append(cur)
    return out


def _dual_blend(rows, prob_series, other_signals, horizon=DUAL_H,
                block=DUAL_BLOCK, lookback=DUAL_LOOKBACK):
    """sm701 概率 + 其他算法状态双因子混合（动态权重，防前视）。

    返回 (signals, blend, meta)：signals 为滞回买卖点；
    meta 含逐块权重轨迹与因果 IC（IC 只计权重已由过去选出的样本）。
    """
    n = len(rows)
    fwd = _fwd_ret_series(rows, horizon)
    centered = [(2.0 * p - 1.0) if p is not None else None
                for p in prob_series]
    z1 = _causal_z(centered)
    z2 = _causal_z(_state_series(other_signals, n))
    blend = [None] * n
    w_of_t = [0.5] * n
    w_path = []
    start = min(n, lookback)
    b = start
    while b < n:
        hi = min(n, b + horizon)
        cand = [t for t in range(max(0, b - lookback - horizon),
                                 max(0, b - horizon))
                if z1[t] is not None and z2[t] is not None
                and fwd[t] is not None]
        w = 0.5
        ic_est = None
        if len(cand) >= 60:
            best = None
            for gw in DUAL_GRID:
                sc = [gw * z1[t] + (1.0 - gw) * z2[t] for t in cand]
                fw = [fwd[t] for t in cand]
                ic, _n = _series_ic(sc, fw)
                if ic is None:
                    continue
                key = (ic, -abs(gw - 0.5))          # 同 IC 优先等权
                if best is None or key > best[0]:
                    best = (key, gw, ic)
            if best is not None:
                w, ic_est = best[1], best[2]
        for t in range(b, min(n, b + block)):
            if z1[t] is not None and z2[t] is not None:
                blend[t] = w * z1[t] + (1.0 - w) * z2[t]
            elif z1[t] is not None:
                blend[t] = w * z1[t]
            elif z2[t] is not None:
                blend[t] = (1.0 - w) * z2[t]
            w_of_t[t] = w
        w_path.append({"i": b, "date": rows[b].get("date"), "w_sm701": w,
                       "ic_est": ic_est})
        b += block
    ic_dual, n_dual = _series_ic(blend, fwd)
    signals = []
    state = 0
    for t in range(n):
        v = blend[t]
        if v is None:
            continue
        if state <= 0 and v >= DUAL_BUY_TH:
            signals.append((t, rows[t]["date"], "BUY",
                            f"双因子分{v:+.2f}≥{DUAL_BUY_TH:.2f}"
                            f"(w701={w_of_t[t]:.1f}·因果估权)"))
            state = 1
        elif state >= 1 and v < DUAL_SELL_TH:
            signals.append((t, rows[t]["date"], "SELL",
                            f"双因子分{v:+.2f}<{DUAL_SELL_TH:.2f}"))
            state = 0
    meta = {"ic_dual": ic_dual, "n_dual": n_dual, "w_path": w_path,
            "w_latest": w_path[-1]["w_sm701"] if w_path else None,
            "horizon": horizon, "block": block, "lookback": lookback}
    return signals, blend, meta


def _sm701_prob_series(rows, full):
    """与 rows 对齐的 sm701 概率序列（缺失为 None）。"""
    if not full:
        return [None] * len(rows)
    try:
        pm = sm701_prob_map(full, [r.get("date") for r in rows])
    except Exception:
        log.exception("sm701 概率序列读取失败(双因子降级)")
        return [None] * len(rows)
    return [pm.get(r.get("date")) for r in rows]


def _sig_dual_sm701(rows, full, strat=None):
    """双因子买卖点：sm701 概率 + strat.dual.other_algo 的信号状态混合。

    权重轨迹由 _dual_blend 因果生成；生成端（analyze/回测）与消融评估共用。
    """
    strat = strat or {}
    dual = strat.get("dual") or {}
    other_algo = dual.get("other_algo") or "composite"
    rp = strat.get("params") or CFG.risk_params(
        mode=strat.get("mode") or CFG.RISK_MODE)
    if other_algo == "composite":
        other_sigs = _composite_signals(rows, rp)
    else:
        other_sigs = strategy_signals_full(
            rows, {"algo": other_algo, "params": rp}, full=full)
    probs = _sm701_prob_series(rows, full)
    sigs, _blend, _meta = _dual_blend(rows, probs, other_sigs)
    return sigs


def _signal_forward_stats(rows, signals, horizons=(1, 5)):
    """BUY/SELL 信号后 H 日平均收益与上涨占比（方向验证）。"""
    out = {}
    n_all = len(rows)
    for typ in ("BUY", "SELL"):
        sigs = [s[0] for s in signals if s[2] == typ]
        rec = {}
        for h in horizons:
            rs = []
            for i in sigs:
                if i + h < n_all:
                    c0, c1 = rows[i].get("close"), rows[i + h].get("close")
                    if c0 and c1 and c0 > 0:
                        rs.append(c1 / c0 - 1.0)
            rec[h] = (len(rs),
                      (sum(rs) / len(rs)) if rs else None,
                      (len([x for x in rs if x > 0]) / len(rs)) if rs else None)
        out[typ] = rec
    return out


def _bt_pack_side(rows, signals, rp, mode, leverage, market="",
                  adaptive=False, conf_lo=0.55, conf_hi=0.60, trend=False,
                  maxdd=0.0, sm702_mults=None):
    """单方向回测 + 训练/验证/IC 打包（v7.5.7；v7.5.9 逐笔杠杆/重置）。"""
    out = _bt_simulate(rows, signals, rp, mode=mode, leverage=leverage,
                       market=market, adaptive=adaptive, conf_lo=conf_lo,
                       conf_hi=conf_hi, trend=trend, maxdd=maxdd,
                       sm702_mults=sm702_mults)
    n = len(rows)
    split = max(30, int(n * 0.75))
    out["split_i"] = split if 0 < split < n else None
    out["train"] = out["val"] = None
    if 0 < split < n:
        tr_sigs = [s for s in signals if s[0] < split]
        va_sigs = [(s[0] - split,) + tuple(s[1:])
                   for s in signals if split <= s[0] < n]
        if tr_sigs:
            out["train"] = _bt_simulate(
                rows[:split], tr_sigs, rp, mode=mode, leverage=leverage,
                market=market, adaptive=adaptive, conf_lo=conf_lo,
                conf_hi=conf_hi, trend=trend, maxdd=maxdd,
                sm702_mults=sm702_mults)
        if va_sigs:
            out["val"] = _bt_simulate(
                rows[split:], va_sigs, rp, mode=mode, leverage=leverage,
                market=market, adaptive=adaptive, conf_lo=conf_lo,
                conf_hi=conf_hi, trend=trend, maxdd=maxdd,
                sm702_mults=sm702_mults)
    inv = mode == "short"
    out["ic1"] = _signal_ic(rows, signals, 1, invert=inv)
    out["ic5"] = _signal_ic(rows, signals, 5, invert=inv)
    out["fwd"] = _signal_forward_stats(rows, signals)
    return out


def backtest_signals(rows, signals, rp=None, full="", leverage=None,
                     allow_short=None):
    """按买卖点信号模拟交易（早盘信号：T 日收盘生成，T+1 日成交）。

    v7.5.7：同时返回多头/空头/总共三套结果（顶栏字段=总共，兼容旧调用）：
      out["long"]  BUY 开多/SELL 平多
      out["short"] SELL 开空/BUY 平空（市场允许做空时才有）
      out["total"] 反转系统：BUY 平空开多、SELL 平多开空；无做空权限时=多头
    `full` 用于读取分市场 设置→交易/融资（做空/杠杆/自适应）；leverage/
    allow_short 可显式覆盖（研究脚本）。v7.5.9：逐笔明细含杠杆后收益
    ret_lev 与强平价；自适应开启时按 quant 置信度公式压低/放大杠杆。
    """
    try:
        if not signals or len(rows) < 30:
            return None
        rp = rp or CFG.risk_params()
        cfg = _trade_cfg(full) if full else {
            "market": "cn", "finance": False, "short": False,
            "leverage": 1.0, "adaptive": False,
            "conf_lo": 0.55, "conf_hi": 0.60, "trend": False,
            "maxdd": 0.0}
        lev = cfg["leverage"] if leverage is None else max(
            1.0, min(20.0, float(leverage or 1.0)))
        short_ok = (bool(cfg.get("short")) if allow_short is None
                    else bool(allow_short))
        adp = bool(cfg.get("adaptive"))
        clo = float(cfg.get("conf_lo") or 0.55)
        chi = float(cfg.get("conf_hi") or 0.60)
        trd = bool(cfg.get("trend"))
        dd = float(cfg.get("maxdd") or 0.0)
        mkt = cfg.get("market") or ""
        smm = {}
        if CFG.SM702_ON and mkt == "crypto":
            try:
                _mp = sm702_pred_map(full)
                for _s in signals:
                    if _s[0] + 1 >= len(rows):
                        continue
                    _rec = _mp.get(rows[_s[0]].get("date"))
                    if _rec:
                        smm[rows[_s[0] + 1].get("date")] = sm702_mult(
                            _rec, _s[2], CFG.SM702_MULT_SCALE,
                            CFG.SM702_MULT_MAX, CFG.SM702_MIN_RATE)
            except Exception:
                log.exception("sm702 倍数映射失败(忽略)")
        long_bt = _bt_pack_side(rows, signals, rp, "long", lev,
                                market=mkt, adaptive=adp, conf_lo=clo,
                                conf_hi=chi, trend=trd, maxdd=dd,
                                sm702_mults=smm)
        short_bt = (_bt_pack_side(rows, signals, rp, "short", lev,
                                  market=mkt, adaptive=adp, conf_lo=clo,
                                  conf_hi=chi, trend=trd, maxdd=dd,
                                sm702_mults=smm)
                    if short_ok else None)
        total_bt = (_bt_pack_side(rows, signals, rp, "both", lev,
                                  market=mkt, adaptive=adp, conf_lo=clo,
                                  conf_hi=chi, trend=trd, maxdd=dd,
                                sm702_mults=smm)
                    if short_ok else long_bt)
        out = dict(total_bt)
        out["long"] = long_bt
        out["short"] = short_bt
        out["combined"] = total_bt
        out["allow_short"] = short_ok
        out["finance"] = bool(cfg.get("finance"))
        out["adaptive"] = adp
        out["conf_lo"] = clo
        out["conf_hi"] = chi
        out["trend"] = trd
        out["maxdd"] = dd
        out["sm702"] = bool(CFG.SM702_ON and mkt == "crypto")
        out["leverage"] = lev
        out["market"] = mkt
        return out
    except Exception:
        log.exception("backtest_signals 回测失败")
        return None

def strategy_signals_full(rows, strat, industry="", full=""):
    """按所选策略在传入 rows 上重算信号（工具→信号胜率回测用）。

    主图买卖点只展示近 250 根（性能/可读性），若直接拿展示信号做 75/25
    训练/验证切分，指标型策略信号会全部落在尾部；这里按消融选型同口径
    重算 raw 信号（调用方传近1000根，与 run_ablation 同窗），不做展示端压缩。
    `full` 供异动·全市场相似（analog）识别自身与取总股本。"""
    algo = (strat or {}).get("algo", "composite")
    rp = (strat or {}).get("params") or CFG.risk_params()
    try:
        if algo == "composite":
            pre = _composite_precompute(rows)
            return _composite_signals(rows, rp, pre=pre)
        if algo == "l2_ind":
            return _sig_l2_industry(rows, industry=industry)
        if algo == "sector_rot":
            return _sig_sector_rot(rows, industry=industry)
        if algo == "dual_sm701":
            return _sig_dual_sm701(rows, full, strat)
        if algo == "sm701":
            return _sm702_filter(
                _crypto_trend_filter(_sig_sm701(rows, full), rows, full),
                rows, full)
        if algo == "analog":
            return _sig_analog(rows, full or None)
        if algo == "ah_premium":
            return _sig_ah_premium(rows, full)
        if algo == "studio":
            definition = (strat or {}).get("definition") \
                or studio_get_definition(CFG.STUDIO_ACTIVE)
            return _sig_studio(rows, definition)
        gen = {"macd": _sig_macd, "kdj": _sig_kdj, "rsi": _sig_rsi,
               "boll": _sig_boll, "ma_trend": _sig_ma_trend,
               "l1_pattern": _sig_l1_pattern,
               "chip_peak": _sig_chip_peak,
               "vol_ratio": _sig_vol_ratio,
               "lgbm": _sig_lgbm}.get(algo)
        return gen(rows) if gen else []
    except Exception:
        log.exception("策略信号生成失败 %s", algo)
        return []


def _l1_up_prob_last(rows):
    """最新一日的 L1 形态上行概率（与 v4 因子 l1_up 完全同口径，防前视）。
    样本不足返回 None。"""
    n = len(rows)
    closes = [r["close"] for r in rows]
    L = logret(closes)
    W = W_WINDOW
    t = n - 1
    if len(L) < 2 * W + 3 or t - W < W:
        return None
    cur = znorm(L[t - W:t])
    d_arr = _px_distances(L[:t], cur, W)    # 仅用 t 以前窗口（防前视）
    ks = [k for k in range(len(d_arr)) if k + W <= t - W]
    if len(ks) < 6:
        return None
    ks.sort(key=lambda k: d_arr[k])
    ups = tot = 0.0
    for k in ks[:CFG.TOPK]:
        j = k + W
        if j + 1 < n:
            tot += 1.0
            ups += 1.0 if closes[j + 1] > closes[j] else 0.0
    if tot < 5:
        return None
    return ups / tot


def _picks_ind_ctx(days=14):
    """最新行业5日等权收益（板块轮动荐股用）。
    返回 (map={industry: ret5}, med=全行业中位数, lead=前20%行业集合)。"""
    with db_conn() as conn:
        dates = [r[0] for r in conn.execute(
            "SELECT DISTINCT date FROM daily_bars ORDER BY date DESC LIMIT ?",
            (days + 6,))]
        if len(dates) < 7:
            return {}, 0.0, set()
        ind_of = {c: (i or "") for c, i in
                  conn.execute("SELECT code, industry FROM stocks")}
        acc = {}
        for c, d, cl in conn.execute(
                "SELECT code, date, close FROM daily_bars "
                "WHERE date >= ? AND date <= ? ORDER BY code, date",
                (min(dates), dates[0])):
            acc.setdefault(c, []).append((d, cl))
    latest = dates[0]
    rets = {}
    for c, seq in acc.items():
        dd = [x[0] for x in seq]
        if latest not in dd:
            continue
        k = dd.index(latest)
        if k < 5:
            continue
        p0, p5 = seq[k][1], seq[k - 5][1]
        x = ind_of.get(c, "")
        if p0 and p5 and p0 > 0 and p5 > 0 and x:
            rets.setdefault(x, []).append(p0 / p5 - 1.0)
    m = {x: sum(v) / len(v) for x, v in rets.items() if v}
    vals = sorted(m.values())
    med = vals[len(vals) // 2] if vals else 0.0
    lead = set()
    if m:
        srt = sorted(m.items(), key=lambda kv: -kv[1])
        lead = {x for x, _ in srt[:max(1, len(srt) // 5)]}
    return m, med, lead


def daily_pick_score(rows, ind_ctx=None):
    """对最新一根K线做多维打分（与买卖点信号同构，权重同 CFG.IND_W）。
    v4.0.1 荐股优化（依据 v3.3/v4 全A实证，定位"以小博大"）：
    - RSI 改动量口径：超卖反弹假设不成立（反向状态 IC -0.098，仅13.8%个股为正），
      超卖不再加分，强势状态加分；
    - 新增 MA20/60 趋势维度（IC 0.228）与 L1 形态上行概率维度（IC 0.265）；
    - 新增爆发力（20日动量，10%~35%强势区加分、>35%过热减分）与量能扩张维度；
    - ind_ctx 非 None 时新增板块轮动维度（行业5日收益强势/前20%领先）；
    - 返回第4元素 gates：{"ma_trend": ±2/0} 供 daily_picks 做空头趋势闸门。
    返回 (score, reasons, band_fit_score, gates)。"""
    n = len(rows)
    if n < 60:
        return None
    closes = [r["close"] for r in rows]
    dif, dea, _ = calc_macd(closes)
    k_, d_, _ = calc_kdj(rows)
    r6 = calc_rsi(closes, INDP("RSI_SHORT"))
    b_mid, b_up, b_low = calc_boll(closes)
    pdi_a, mdi_a, adx_a = calc_adx(rows)
    mas = {20: sma_period(closes, 20), 60: sma_period(closes, 60)}
    vols_d = [r.get("vol") or 0.0 for r in rows]
    vr_arr = [vol_ratio_at(vols_d, k) for k in range(n)]
    i = n - 1
    if None in (dif[i], dea[i], dif[i - 1], dea[i - 1]):
        return None
    sc = 0
    reasons = []

    def _wadd(dim, pts, reason=None):
        nonlocal sc
        w = CFG.IND_W.get(dim, 1.0)
        sc += int(round(pts * w))
        if reason and pts and w:      # 0 权维度（如 v7.5.26 KDJ）不再列理由
            reasons.append(reason)

    if dif[i - 1] <= dea[i - 1] and dif[i] > dea[i]:
        _wadd("MACD", 2, "MACD金叉")
    elif dif[i] > dea[i]:
        _wadd("MACD", 1, "DIF>DEA")
    elif dif[i - 1] >= dea[i - 1] and dif[i] < dea[i]:
        _wadd("MACD", -2, "MACD死叉")
    else:
        _wadd("MACD", -1)
    if k_[i - 1] <= d_[i - 1] and k_[i] > d_[i] and k_[i] < 45:
        _wadd("KDJ", 2, "KDJ低位金叉")
    elif k_[i] > d_[i]:
        _wadd("KDJ", 1)
    elif k_[i - 1] >= d_[i - 1] and k_[i] < d_[i] and k_[i] > 65:
        _wadd("KDJ", -2, "KDJ高位死叉")
    else:
        _wadd("KDJ", -1)
    if r6[i] is not None and r6[i - 1] is not None:
        # v4.0.1：动量口径（超卖=弱势延续不加分，强势=延续加分）
        if r6[i] < 30:
            _wadd("RSI", -1, "RSI超卖弱势(动量)")
        elif r6[i] > 70:
            _wadd("RSI", 1, "RSI强势(动量)")
    c, cp = rows[i]["close"], rows[i - 1]["close"]
    v5 = sum(vols_d[max(0, i - 5):i]) / max(1, min(5, i))
    vr_d = vols_d[i] / v5 if v5 > 0 else 0.0
    if vr_d > 1.5 and c > cp:
        _wadd("量价", 1, "放量上涨")
    elif vr_d > 1.5 and c < cp:
        _wadd("量价", -1, "放量下跌")
    ma20, ma20p = mas[20][i], mas[20][i - 1]
    if ma20 and ma20p:
        if c > ma20 and ma20 > ma20p:
            _wadd("MA20", 1)
        elif c < ma20 and ma20 < ma20p:
            _wadd("MA20", -1)
    ma60, ma60p = mas[60][i], mas[60][i - 1]
    ma_trend = 0
    if ma20 and ma20p and ma60 and ma60p:
        # v3.3 全A实证：MA20/60趋势状态 IC 0.228（87%个股为正）
        if c > ma20 > ma60 and ma20 > ma20p:
            ma_trend = 2
            _wadd("MA趋势", 2, "MA20/60多头趋势")
        elif c < ma20 < ma60 and ma20 < ma20p:
            ma_trend = -2
            _wadd("MA趋势", -2, "MA20/60空头趋势")
    # 爆发力：20日动量（以小博大核心；极端过热反向，bias20 极端延伸 IC 为负）
    if i >= 20 and closes[i - 20]:
        c20 = c / closes[i - 20] - 1.0
        if 0.10 <= c20 < 0.35:
            _wadd("爆发力", 2, "20日强势+%.0f%%" % (c20 * 100))
        elif 0.05 <= c20 < 0.10:
            _wadd("爆发力", 1, "20日强势+%.0f%%" % (c20 * 100))
        elif c20 >= 0.35:
            _wadd("爆发力", -2, "20日过热+%.0f%%" % (c20 * 100))
        elif c20 <= -0.15:
            _wadd("爆发力", -1, "20日弱势%.0f%%" % (c20 * 100))
    # 量能扩张：5日均量显著放大且收涨（突破期特征）
    if i >= 20:
        v20m = sum(vols_d[i - 19:i + 1]) / 20.0
        v5m = sum(vols_d[max(0, i - 4):i + 1]) / max(1, min(5, i + 1))
        if v20m > 0 and v5m / v20m > 1.5 and c > cp:
            _wadd("量能", 1, "量能扩张")
    # 板块轮动：行业5日收益强势 / 前20%领先
    if ind_ctx:
        r5 = ind_ctx.get("r5")
        if r5 is not None:
            if r5 > ind_ctx.get("med", 0.0):
                _wadd("板块", 1, "板块强势")
            if ind_ctx.get("lead"):
                _wadd("板块", 1, "板块前20%")
    try:
        # 只用尾部160根算筹码快照：全量算1600只需数分钟且饿死GIL卡界面
        snap = chip_snapshots(rows[-160:], tail=1).get(rows[i]["date"])
        if snap:
            sup_i, res_i = snap[0], snap[1]
            if sup_i and c <= sup_i * 1.01:
                _wadd("筹码", 1, "贴近支撑")
            elif res_i and c >= res_i * 0.99:
                _wadd("筹码", -1, "贴近压力")
    except Exception:
        pass
    if None not in (b_up[i], b_low[i]):
        if c < b_low[i]:
            _wadd("布林带", 1, "布林下轨超卖")
        elif c > b_up[i]:
            _wadd("布林带", -1, "布林上轨超买")
    a_i, p_i, m_i = adx_a[i], pdi_a[i], mdi_a[i]
    if None not in (a_i, p_i, m_i) and a_i >= INDP("ADX_TH"):
        if p_i > m_i:
            _wadd("ADX", 1, "ADX趋势偏多" if a_i >= 25 else None)
        elif m_i > p_i:
            _wadd("ADX", -1)
    try:
        # L1 形态上行概率（v4 因子同口径，IC 0.265 全A最强）
        p_up = _l1_up_prob_last(rows)
        if p_up is not None:
            if p_up >= 0.6:
                _wadd("形态", 2, "L1形态上行%d%%" % round(p_up * 100))
            elif p_up <= 0.4:
                _wadd("形态", -2, "L1形态上行%d%%" % round(p_up * 100))
    except Exception:
        pass
    band = _band_fit_score(rows, mas, vr_arr)
    return sc, reasons, band, {"ma_trend": ma_trend}


def daily_picks(progress=None, top_n=20, min_bars=120):
    """每日荐股：纯本地缓存扫描，不联网。
    返回 [(code, name, close, chg_pct, score, reasons, band)] 按 score 降序。
    深历史库（全市场×1000+根）不能整库载入内存：先按根数初筛，
    再分块只取每只尾部400根。"""
    with db_conn() as conn:
        names = {r[0]: r[1] for r in conn.execute(
            "SELECT code, name FROM stocks").fetchall()}
        ind_of = {c: (i or "") for c, i in
                  conn.execute("SELECT code, industry FROM stocks")}
        codes = [r[0] for r in conn.execute(
            "SELECT code FROM daily_bars GROUP BY code "
            "HAVING COUNT(*) >= ? AND MAX(date) >= "
            "(SELECT date(MAX(date), '-10 day') FROM daily_bars)",
            (min_bars,)).fetchall()]
        try:
            delisted = {r[0] for r in conn.execute(
                "SELECT code FROM delisted").fetchall()}
        except sqlite3.OperationalError:
            delisted = set()
        try:                    # 显示缩放系数（hfq→乘法前复权，仙股过滤用）
            adj = {r[0]: r[1] for r in conn.execute(
                "SELECT code, k FROM adjust WHERE k>0").fetchall()}
        except sqlite3.OperationalError:
            adj = {}
    ind5_map, ind5_med, ind5_lead = _picks_ind_ctx()
    CH = 500
    cands = []
    for i in range(0, len(codes), CH):
        chunk = codes[i:i + CH]
        with db_conn() as conn:
            ph = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT code,date,open,high,low,close,vol FROM ("
                f"  SELECT code,date,open,high,low,close,vol,"
                f"         ROW_NUMBER() OVER (PARTITION BY code "
                f"                            ORDER BY date DESC) rn"
                f"  FROM daily_bars WHERE code IN ({ph})"
                f") WHERE rn<=400 ORDER BY code, date", chunk).fetchall()
        by = {}
        for c, d, o, h, l, cl, v in rows:
            by.setdefault(c, []).append(
                {"date": d, "open": o, "high": h, "low": l,
                 "close": cl, "vol": v or 0.0})
        cands += [(c, r) for c, r in by.items()
                  if len(r) >= min_bars and not _is_etf(c)
                  and not c.startswith('bj')          # 北交所K线源不支持
                  and c not in delisted               # 退市登记
                  # 剔除仙股：库内是 hfq，须乘显示缩放 k 还原现价口径
                  # （v6.1.5 热修⑩；原直接比较 hfq 值，阈值形同虚设）
                  and (r[-1]['close'] or 0) * (adj.get(c) or 1.0) >= 2]
        if progress:
            progress(f"荐股载入 {min(i + CH, len(codes))}/{len(codes)}")
    picks = []
    total = len(cands)
    t_start = time.time()
    for k, (code, rws) in enumerate(cands):
        if progress and k % 40 == 0:
            progress(f"荐股扫描 {k}/{total}")
            time.sleep(0.01)          # 让出GIL，防止界面卡死
        if time.time() - t_start > 120:
            break                     # 2分钟硬熔断：宁可少扫不卡界面
        try:
            _ic = ind_of.get(code, "")
            r = daily_pick_score(rws[-400:], ind_ctx={
                "r5": ind5_map.get(_ic), "med": ind5_med,
                "lead": _ic in ind5_lead})
        except Exception:
            continue
        if r is None:
            continue
        score, reasons, band, gates = r
        nm = names.get(code, "")
        if "ST" in nm.upper() or "退" in nm:
            continue             # ST/退市：流动性风险，以小博大不碰
        if not pick_allowed(code, ind_of.get(code, "")):
            continue             # 荐股权限（设置内配置的板块/行业）
        if gates.get("ma_trend", 0) <= -2:
            continue             # 空头趋势闸门（MA20/60趋势 IC 0.228，最强信号）
        if score < CFG.risk_params()["buy_th"]:
            continue
        chg = (rws[-1]["close"] / rws[-2]["close"] - 1) * 100 \
            if rws[-1]["close"] and rws[-2]["close"] else 0.0
        picks.append((code, names.get(code, code[-6:]),
                      rws[-1]["close"], chg, score,
                      " ".join(reasons) or "-", band))
    picks.sort(key=lambda x: -x[4])
    if progress:
        progress(f"荐股完成：{len(picks)} 只入围，取Top{top_n}")
    return picks[:top_n]


# ================= 18 策略综合荐股（v6.1.6，chaodi 引擎移植） =================
# 语义与 chaodi_strategies/et_engine 一致（通达信口径，已逐策略对拍）：
#   · 单次全市场扫描 → 每只股票按 18 策略过滤 → 各策略候选池内 min-max 归一化打分
#   · 综合分 = 命中策略数 × 100 + 命中策略均分（共振优先，均分破同）
# 数据层复用本地缓存：hfq × adjust.k = 乘法前复权（与三档面板同口径）；
# 换手率优先取 et_shares（总股本），缺失退回 成交额/总市值；北交所不入池
# （与样本池/研究口径一致）；ST/退市/次新/低价/低市值/低成交额走逐策略基础过滤
# （趋势突破门槛更高：价 5~200 / 市值≥20亿 / 成交额≥1亿 / 次新 60 日）。
CHD_MIN_BARS = 250
CHD_LIMIT_BARS = 500
CHD_BASIC = {
    "price_min": 3.0, "price_max": 300.0,
    "market_cap_min": 1_000_000_000.0,
    "amount_min": 20_000_000.0,
    "exclude_new_days": 30,
}
_CHD_BASIC_TREND = {**CHD_BASIC, "price_min": 5.0, "price_max": 200.0,
                    "market_cap_min": 2_000_000_000.0,
                    "amount_min": 100_000_000.0, "exclude_new_days": 60}
_CHD_INDEX_PREFIX = ("sh000", "sh880", "sz399", "bj899")

try:
    from numpy.lib.stride_tricks import sliding_window_view as _chd_win
except Exception:                                       # pragma: no cover
    _chd_win = None
try:
    from scipy.signal import lfilter as _chd_lfilter
except Exception:                                       # pragma: no cover
    _chd_lfilter = None

_SQRT252 = math.sqrt(252.0)


# ---------------- 指标工具（TDX 口径） ----------------

def _chd_shift(a, n=1):
    out = np.full(len(a), np.nan)
    if n < len(a):
        out[n:] = a[:-n]
    return out


def _chd_ma(a, n):
    out = np.full(len(a), np.nan)
    if len(a) >= n:
        cs = np.cumsum(np.insert(np.nan_to_num(a, nan=0.0), 0, 0.0))
        out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def _chd_recur(a, alpha, y0=None):
    """y[i] = alpha*x[i] + (1-alpha)*y[i-1]；y0=None 时首值取 x[0]。"""
    a = np.asarray(a, dtype=np.float64)
    n = len(a)
    if n == 0:
        return a.copy()
    if _chd_lfilter is not None and not np.isnan(a).any():
        zi = (1.0 - alpha) * (a[0] if y0 is None else y0)
        y, _ = _chd_lfilter([alpha], [1.0, -(1.0 - alpha)], a, zi=[zi])
        return y
    out = np.full(n, np.nan)
    prev = np.nan if y0 is None else y0
    for i in range(n):
        x = a[i]
        if np.isnan(x):
            continue
        prev = x if np.isnan(prev) else alpha * x + (1 - alpha) * prev
        out[i] = prev
    return out


def _chd_ema(a, n):
    return _chd_recur(a, 2.0 / (n + 1.0))


def _chd_rolling_std(a, n, ddof=1):
    out = np.full(len(a), np.nan)
    if len(a) >= n:
        out[n - 1:] = _chd_win(a, n).std(axis=1, ddof=ddof)
    return out


def _chd_prev_extreme(a, n, kind="max"):
    """前 n 根（不含当日）最大/最小值。"""
    a = np.asarray(a, dtype=np.float64)
    m = len(a)
    out = np.full(m, np.nan)
    if m < 2:
        return out
    acc = (np.maximum.accumulate(a) if kind == "max"
           else np.minimum.accumulate(a))
    upto = min(n, m)
    out[1:upto] = acc[:upto - 1]
    if m > n:
        w = _chd_win(a, n)
        out[n:] = (w[:m - n].max(axis=1) if kind == "max"
                   else w[:m - n].min(axis=1))
    return out


def _chd_cross_up(a, b):
    out = (a > b) & (_chd_shift(a, 1) <= _chd_shift(b, 1))
    out[0] = False
    return np.nan_to_num(out).astype(bool)


def _chd_cross_dn(a, b):
    out = (a < b) & (_chd_shift(a, 1) >= _chd_shift(b, 1))
    out[0] = False
    return np.nan_to_num(out).astype(bool)


def _chd_limit_pct(code, name=""):
    """涨跌幅限制（小数）：创业板/科创板 20%，北交所 30%，ST 5%，主板 10%。"""
    code6 = code[2:] if code[:2] in ("sh", "sz", "bj") else code
    if "ST" in (name or "").upper():
        return 0.05
    if code6.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith("bj") or code6.startswith(("92", "83", "87", "43")):
        return 0.30
    return 0.10


def _chd_indicators(bars):
    """18 策略所需指标（lite 子集）：MA/EMA/MACD/BOLL/RSI14/动量/波动/成交额。"""
    o = bars["open"]
    h = bars["high"]
    low = bars["low"]
    c = bars["close"]
    v = bars["volume"]
    n = len(c)
    d = {"open": o, "high": h, "low": low, "close": c, "volume": v}
    d["prev_close"] = _chd_shift(c, 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        d["change_pct"] = c / d["prev_close"] - 1.0
        d["amplitude"] = (h - low) / d["prev_close"]
    for k in (5, 10, 20, 60):
        d["ma%d" % k] = _chd_ma(c, k)
    d["ema12"] = _chd_ema(c, 12)
    d["ema26"] = _chd_ema(c, 26)
    d["vol_ma5"] = _chd_ma(v, 5)
    with np.errstate(invalid="ignore", divide="ignore"):
        d["vol_ratio_5d"] = v / d["vol_ma5"]
    dif = d["ema12"] - d["ema26"]
    d["macd_dif"] = dif
    d["macd_dea"] = _chd_ema(dif, 9)
    std20 = _chd_rolling_std(c, 20, ddof=1)
    d["boll_mid"] = d["ma20"]
    d["boll_upper"] = d["ma20"] + 2.0 * std20
    d["boll_lower"] = d["ma20"] - 2.0 * std20
    # RSI14（Wilder）
    delta = np.full(n, np.nan)
    delta[1:] = np.diff(c)
    up = np.where(delta > 0, delta, 0.0)
    dn = np.where(delta < 0, -delta, 0.0)
    up[0] = dn[0] = np.nan
    k = 14
    au = np.full(n, np.nan)
    ad = np.full(n, np.nan)
    if n > k:
        au[k] = np.nanmean(up[1:k + 1])
        ad[k] = np.nanmean(dn[1:k + 1])
        au[k + 1:] = _chd_recur(up[k + 1:], 1.0 / k, y0=au[k])
        ad[k + 1:] = _chd_recur(dn[k + 1:], 1.0 / k, y0=ad[k])
    with np.errstate(invalid="ignore", divide="ignore"):
        rs = au / np.where(ad == 0, np.nan, ad)
    d["rsi_14"] = 100.0 - 100.0 / (1.0 + rs)
    # 动量
    for k in (5, 20, 60):
        with np.errstate(invalid="ignore", divide="ignore"):
            d["momentum_%dd" % k] = c / _chd_shift(c, k) - 1.0
    # 年化波动（20 日日收益 std ddof=1 × sqrt(252)）
    ret = np.full(n, np.nan)
    ret[1:] = c[1:] / c[:-1] - 1.0
    av = np.full(n, np.nan)
    if n >= 20:
        av[19:] = np.nanstd(_chd_win(ret, 20), axis=1, ddof=1) * _SQRT252
    d["annual_vol_20d"] = av
    d["amount"] = v * 100.0 * c
    return d


def _chd_signals(ind, code, name):
    c = ind["close"]
    n = len(c)
    lp = _chd_limit_pct(code, name)
    ind["signal_ma_golden_5_20"] = _chd_cross_up(ind["ma5"], ind["ma20"])
    ind["signal_macd_golden"] = _chd_cross_up(ind["macd_dif"], ind["macd_dea"])
    ind["signal_ma20_breakout"] = _chd_cross_up(c, ind["ma20"])
    ind["signal_boll_breakout_upper"] = c > ind["boll_upper"]
    ind["signal_n_day_high"] = np.nan_to_num(
        c >= _chd_prev_extreme(c, 60, "max")).astype(bool)
    ind["signal_n_day_low"] = np.nan_to_num(
        c <= _chd_prev_extreme(c, 60, "min")).astype(bool)
    prev = ind["prev_close"]
    up_price = np.round(prev * (1.0 + lp), 2)
    limit_up = np.nan_to_num(c >= up_price - 1e-9).astype(bool)
    limit_up[0] = False
    ind["signal_limit_up"] = limit_up
    streak = np.zeros(n, dtype=np.int64)
    run = 0
    for i in range(n):
        run = run + 1 if limit_up[i] else 0
        streak[i] = run
    ind["consecutive_limit_ups"] = streak
    ind["limit_pct"] = np.full(n, lp)
    ind["turnover_rate"] = np.full(n, np.nan)
    return ind


def _chd_last_map(ind):
    out = {}
    for k, v in ind.items():
        out[k] = v[-1] if isinstance(v, np.ndarray) else v
    return out


# ---------------- 18 策略定义（filter/scoring 与 chaodi 逐条一致） ----

def _chd_p(p, key, dflt):
    v = p.get(key, dflt)
    return dflt if v is None else v


def _chd_opt(cond, enabled):
    return cond if enabled else True


def _chd_and(*conds):
    out = None
    for c in conds:
        out = c if out is None else (out & c)
    return out


def _chd_sig(ind, name):
    return bool(ind[name])


CHD_STRATEGIES = [
    {"id": "boll_breakout", "name": "布林突破",
     "scoring": {"vol_ratio_5d": 0.4, "change_pct": 0.3, "momentum_20d": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(ind["close"] > ind["boll_upper"],
                  _chd_p(p, "require_boll_breakout", True)),
         _chd_opt(ind["vol_ratio_5d"] >= _chd_p(p, "vol_ratio_min", 1.5),
                  _chd_p(p, "use_volume_filter", True)))},
    {"id": "broken_board_recovery", "name": "断板反包",
     "scoring": {"change_pct": 0.4, "vol_ratio_5d": 0.3, "momentum_5d": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(_chd_sig(ind, "signal_limit_up"),
                  _chd_p(p, "require_limit_up", True)),
         _chd_opt(ind["vol_ratio_5d"] >= _chd_p(p, "vol_ratio_min", 1.5),
                  _chd_p(p, "use_volume_filter", True)),
         _chd_opt(ind["change_pct"] > _chd_p(p, "change_pct_min", 0.03),
                  _chd_p(p, "use_change_filter", True)))},
    {"id": "bullish_alignment", "name": "均线多头",
     "scoring": {"momentum_60d": 0.4, "momentum_20d": 0.3,
                 "turnover_rate": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt((ind["ma5"] > ind["ma10"]) & (ind["ma10"] > ind["ma20"])
                  & (ind["ma20"] > ind["ma60"]),
                  _chd_p(p, "require_ma_alignment", True)),
         _chd_opt(ind["momentum_20d"] > 0,
                  _chd_p(p, "require_positive_momentum", True)))},
    {"id": "consecutive_limit_ups", "name": "连板股",
     "scoring": {"consecutive_limit_ups": 0.5, "change_pct": 0.3,
                 "amount": 0.2},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(_chd_sig(ind, "signal_limit_up"),
                  _chd_p(p, "require_limit_up", True)),
         _chd_opt(ind["consecutive_limit_ups"] >= _chd_p(p, "min_boards", 2),
                  _chd_p(p, "use_boards_filter", True)))},
    {"id": "high_turnover_surge", "name": "高换手拉升",
     "scoring": {"turnover_rate": 0.4, "change_pct": 0.3, "momentum_5d": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(ind["turnover_rate"] > _chd_p(p, "min_turnover", 5.0) / 100.0,
                  _chd_p(p, "use_turnover_filter", True)),
         _chd_opt(ind["change_pct"] > _chd_p(p, "min_change", 3.0) / 100.0,
                  _chd_p(p, "use_change_filter", True)))},
    {"id": "limit_up_momentum", "name": "连板接力",
     "scoring": {"consecutive_limit_ups": 0.4, "change_pct": 0.3,
                 "amount": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(ind["change_pct"] > _chd_p(p, "min_change", 5.0) / 100.0,
                  _chd_p(p, "use_change_filter", True)),
         _chd_opt(ind["consecutive_limit_ups"] >= _chd_p(p, "min_boards", 1),
                  _chd_p(p, "use_boards_filter", True)))},
    {"id": "low_volatility_leader", "name": "低波动龙头",
     "scoring": {"momentum_60d": 0.4, "momentum_20d": 0.3,
                 "turnover_rate": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(ind["momentum_20d"] > 0,
                  _chd_p(p, "require_positive_momentum", True)),
         _chd_opt(ind["annual_vol_20d"] < _chd_p(p, "vol_max", 0.30),
                  _chd_p(p, "use_volatility_filter", True)),
         _chd_opt(ind["close"] > ind["ma20"],
                  _chd_p(p, "require_above_ma20", True)))},
    {"id": "ma_golden_cross", "name": "MA 金叉",
     "scoring": {"momentum_20d": 0.5, "vol_ratio_5d": 0.3,
                 "change_pct": 0.2},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(_chd_sig(ind, "signal_ma_golden_5_20"),
                  _chd_p(p, "require_ma_golden", True)),
         _chd_opt(ind["vol_ratio_5d"] >= _chd_p(p, "vol_ratio_min", 1.2),
                  _chd_p(p, "use_volume_filter", True)),
         _chd_opt(ind["close"] > ind["ma60"],
                  _chd_p(p, "require_above_ma60", True)))},
    {"id": "macd_golden", "name": "MACD 金叉放量",
     "scoring": {"momentum_60d": 0.4, "vol_ratio_5d": 0.3,
                 "change_pct": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(_chd_sig(ind, "signal_macd_golden"),
                  _chd_p(p, "require_macd_golden", True)),
         _chd_opt(ind["vol_ratio_5d"] >= _chd_p(p, "vol_ratio_min", 1.5),
                  _chd_p(p, "use_volume_filter", True)))},
    {"id": "n_day_low_reversal", "name": "新低反转",
     "scoring": {"change_pct": 0.4, "vol_ratio_5d": 0.3, "momentum_5d": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(_chd_sig(ind, "signal_n_day_low"),
                  _chd_p(p, "require_n_day_low", True)),
         _chd_opt(ind["close"] > ind["open"],
                  _chd_p(p, "require_bullish_candle", True)),
         _chd_opt(ind["vol_ratio_5d"] >= _chd_p(p, "vol_ratio_min", 1.5),
                  _chd_p(p, "use_volume_filter", True)))},
    {"id": "near_limit_up", "name": "逼近涨停",
     "scoring": {"change_pct": 0.5, "amount": 0.3, "momentum_5d": 0.2},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(ind["change_pct"] > _chd_p(p, "min_change", 7.0) / 100.0,
                  _chd_p(p, "use_change_filter", True)),
         _chd_opt(ind["change_pct"] < ind["limit_pct"]
                  - _chd_p(p, "limit_gap", 3.0) / 100.0,
                  _chd_p(p, "use_limit_gap_filter", True)))},
    {"id": "oversold_bounce", "name": "超跌反弹",
     "scoring": {"change_pct": 0.3, "vol_ratio_5d": 0.3,
                 "momentum_5d": 0.2, "rsi_14": 0.2},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(ind["rsi_14"] < _chd_p(p, "rsi_max", 30.0),
                  _chd_p(p, "use_rsi_filter", True)),
         _chd_opt(ind["close"] > ind["open"],
                  _chd_p(p, "require_bullish_candle", True)),
         _chd_opt(ind["vol_ratio_5d"] >= _chd_p(p, "vol_ratio_min", 1.2),
                  _chd_p(p, "use_volume_filter", True)))},
    {"id": "oversold_reversal", "name": "超跌反转",
     "scoring": {"change_pct": 0.4, "rsi_14": 0.3, "vol_ratio_5d": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(ind["rsi_14"] < _chd_p(p, "rsi_max", 30.0),
                  _chd_p(p, "use_rsi_filter", True)),
         _chd_opt(ind["change_pct"] > _chd_p(p, "min_change", 1.0) / 100.0,
                  _chd_p(p, "use_change_filter", True)),
         _chd_opt(ind["close"] > ind["ma5"],
                  _chd_p(p, "require_above_ma5", True)))},
    {"id": "pullback_ma20_bounce", "name": "均线回踩反弹",
     "scoring": {"momentum_60d": 0.4, "change_pct": 0.3,
                 "momentum_20d": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt((ind["close"] >
                   ind["ma20"] * (1 - _chd_p(p, "ma_proximity", 2.0) / 100.0))
                  & (ind["close"] <
                     ind["ma20"] * (1 + _chd_p(p, "ma_proximity", 2.0) / 100.0)),
                  _chd_p(p, "use_ma20_proximity", True)),
         _chd_opt((ind["ma5"] > ind["ma20"]) & (ind["ma20"] > ind["ma60"]),
                  _chd_p(p, "require_ma_alignment", True)),
         _chd_opt(ind["change_pct"] > 0,
                  _chd_p(p, "require_positive_change", True)))},
    {"id": "pullback_to_support", "name": "缩量回踩",
     "scoring": {"momentum_60d": 0.4, "momentum_20d": 0.3,
                 "turnover_rate": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt((ind["close"] >
                   ind["ma20"] * (1 - _chd_p(p, "ma_proximity", 0.02)))
                  & (ind["close"] <
                     ind["ma20"] * (1 + _chd_p(p, "ma_proximity", 0.02))),
                  _chd_p(p, "use_ma20_proximity", True)),
         _chd_opt(ind["vol_ratio_5d"] < _chd_p(p, "vol_ratio_max", 0.8),
                  _chd_p(p, "use_volume_filter", True)),
         _chd_opt(ind["close"] > ind["ma60"],
                  _chd_p(p, "require_above_ma60", True)),
         _chd_opt(ind["momentum_20d"] > 0,
                  _chd_p(p, "require_positive_momentum", True)))},
    {"id": "strong_open", "name": "强势高开",
     "scoring": {"change_pct": 0.4, "amplitude": 0.2, "amount": 0.4},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(ind["open"] > ind["prev_close"]
                  * (1 + _chd_p(p, "min_open_gap", 3.0) / 100.0),
                  _chd_p(p, "use_open_gap_filter", True)),
         _chd_opt(ind["close"] > ind["open"],
                  _chd_p(p, "require_close_above_open", True)),
         _chd_opt(ind["change_pct"] > _chd_p(p, "min_change", 3.0) / 100.0,
                  _chd_p(p, "use_change_filter", True)))},
    {"id": "trend_breakout", "name": "趋势突破",
     "basic": dict(_CHD_BASIC_TREND),
     "scoring": {"momentum_60d": 0.4, "vol_ratio_5d": 0.3,
                 "change_pct": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(ind["close"] > ind["ma60"],
                  _chd_p(p, "require_above_ma60", True)),
         _chd_opt(_chd_sig(ind, "signal_n_day_high"),
                  _chd_p(p, "require_n_day_high", True)),
         _chd_opt(ind["vol_ratio_5d"] >= _chd_p(p, "vol_ratio_min", 2.0),
                  _chd_p(p, "use_volume_filter", True)))},
    {"id": "volume_price_surge", "name": "量价齐升",
     "scoring": {"vol_ratio_5d": 0.4, "change_pct": 0.3,
                 "momentum_20d": 0.3},
     "filter": lambda ind, p: _chd_and(
         _chd_opt(_chd_sig(ind, "signal_ma20_breakout"),
                  _chd_p(p, "require_ma20_breakout", True)),
         _chd_opt(ind["vol_ratio_5d"] >= _chd_p(p, "vol_ratio_min", 2.0),
                  _chd_p(p, "use_volume_filter", True)),
         _chd_opt(ind["close"] > ind["open"],
                  _chd_p(p, "require_bullish_candle", True)))},
]

# 各策略参数默认值（与 chaodi 默认一致；后续 GUI 调参用）
CHD_DEFAULTS = {
    "boll_breakout": {"require_boll_breakout": True, "use_volume_filter": True,
                      "vol_ratio_min": 1.5},
    "broken_board_recovery": {"require_limit_up": True,
                              "use_volume_filter": True, "vol_ratio_min": 1.5,
                              "use_change_filter": True, "change_pct_min": 0.03},
    "bullish_alignment": {"require_ma_alignment": True,
                          "require_positive_momentum": True},
    "consecutive_limit_ups": {"require_limit_up": True,
                              "use_boards_filter": True, "min_boards": 2},
    "high_turnover_surge": {"use_turnover_filter": True, "min_turnover": 5.0,
                            "use_change_filter": True, "min_change": 3.0},
    "limit_up_momentum": {"use_change_filter": True, "min_change": 5.0,
                          "use_boards_filter": True, "min_boards": 1},
    "low_volatility_leader": {"require_positive_momentum": True,
                              "use_volatility_filter": True, "vol_max": 0.30,
                              "require_above_ma20": True},
    "ma_golden_cross": {"require_ma_golden": True, "use_volume_filter": True,
                        "vol_ratio_min": 1.2, "require_above_ma60": True},
    "macd_golden": {"require_macd_golden": True, "use_volume_filter": True,
                    "vol_ratio_min": 1.5},
    "n_day_low_reversal": {"require_n_day_low": True,
                           "require_bullish_candle": True,
                           "use_volume_filter": True, "vol_ratio_min": 1.5},
    "near_limit_up": {"use_change_filter": True, "min_change": 7.0,
                      "use_limit_gap_filter": True, "limit_gap": 3.0},
    "oversold_bounce": {"use_rsi_filter": True, "rsi_max": 30.0,
                        "require_bullish_candle": True,
                        "use_volume_filter": True, "vol_ratio_min": 1.2},
    "oversold_reversal": {"use_rsi_filter": True, "rsi_max": 30.0,
                          "use_change_filter": True, "min_change": 1.0,
                          "require_above_ma5": True},
    "pullback_ma20_bounce": {"use_ma20_proximity": True, "ma_proximity": 2.0,
                             "require_ma_alignment": True,
                             "require_positive_change": True},
    "pullback_to_support": {"use_ma20_proximity": True, "ma_proximity": 0.02,
                            "use_volume_filter": True, "vol_ratio_max": 0.8,
                            "require_above_ma60": True,
                            "require_positive_momentum": True},
    "strong_open": {"use_open_gap_filter": True, "min_open_gap": 3.0,
                    "require_close_above_open": True, "use_change_filter": True,
                    "min_change": 3.0},
    "trend_breakout": {"require_above_ma60": True, "require_n_day_high": True,
                       "use_volume_filter": True, "vol_ratio_min": 2.0},
    "volume_price_surge": {"require_ma20_breakout": True,
                           "use_volume_filter": True, "vol_ratio_min": 2.0,
                           "require_bullish_candle": True},
}


def _chd_basic_ok(name, close, mktcap, amt, basic, listing, scan_date):
    """与 chaodi universe.apply_basic 同序同口径（NaN 比较放行）。"""
    from datetime import date
    if basic.get("exclude_st", True) and "ST" in name.upper():
        return False
    if "退" in name or "PT" in name.upper():
        return False
    if not np.isfinite(close) or close <= 0:
        return False
    pmin = basic.get("price_min")
    if pmin is not None and close < pmin:
        return False
    pmax = basic.get("price_max")
    if pmax is not None and close > pmax:
        return False
    cmin = basic.get("market_cap_min")
    if cmin is not None and (mktcap <= 0 or mktcap < cmin):
        return False
    amin = basic.get("amount_min")
    if amin is not None and amt < amin:
        return False
    amax = basic.get("amount_max")
    if amax is not None and amt > amax:
        return False
    nd = basic.get("exclude_new_days")
    if nd and listing and scan_date:
        try:
            y, m, d = (int(x) for x in listing.split("-"))
            y2, m2, d2 = (int(x) for x in scan_date.split("-"))
            if (date(y2, m2, d2) - date(y, m, d)).days < nd:
                return False
        except Exception:
            pass
    return True


def _chd_eval_one(code, seq, meta, shares, k, params_by_sid,
                  min_bars=CHD_MIN_BARS, limit_bars=CHD_LIMIT_BARS,
                  scan_date=None):
    """单只股票：指标/信号/逐策略基础过滤/18 策略过滤（只看最后一根）。
    返回 {sid: fields}；全部未通过时返回 {}。"""
    n = len(seq)
    if n < min_bars:
        return None
    dates = [r[0] for r in seq]
    o = np.array([r[1] or np.nan for r in seq], dtype=np.float64)
    h = np.array([r[2] or np.nan for r in seq], dtype=np.float64)
    low = np.array([r[3] or np.nan for r in seq], dtype=np.float64)
    c = np.array([r[4] or np.nan for r in seq], dtype=np.float64)
    v = np.array([r[5] or 0.0 for r in seq], dtype=np.float64)
    if k and k > 0:
        o, h, low, c = o * k, h * k, low * k, c * k
    code6 = code[2:] if code[:2] in ("sh", "sz", "bj") else code
    if code6.startswith(("688", "689")):
        v = v / 100.0
    name, industry, mktcap = meta.get(code, ("", "", 0.0))
    ind = _chd_indicators({"open": o, "high": h, "low": low,
                           "close": c, "volume": v})
    _chd_signals(ind, code, name)
    sh = shares.get(code) or 0.0
    if sh > 0:
        ind["turnover_rate"] = v * 100.0 / sh * 100.0
    elif mktcap > 0:
        with np.errstate(invalid="ignore", divide="ignore"):
            ind["turnover_rate"] = ind["amount"] / mktcap * 100.0
    close = float(c[-1])
    amt = float(ind["amount"][-1])
    listing = dates[0] if n < limit_bars else ""
    last = _chd_last_map(ind)
    hits = {}
    for spec in CHD_STRATEGIES:
        basic = spec.get("basic") or CHD_BASIC
        if not _chd_basic_ok(name, close, mktcap, amt, basic,
                             listing, scan_date):
            continue
        p = params_by_sid[spec["id"]]
        try:
            mask = spec["filter"](last, p)
        except Exception:
            continue
        if not bool(mask):
            continue
        fields = {"code": code, "name": name, "industry": industry,
                  "mktcap": mktcap, "close": close,
                  "chg": float(last["change_pct"]) * 100.0
                  if np.isfinite(last["change_pct"]) else 0.0}
        for f in spec["scoring"]:
            val = last.get(f)
            try:
                fields[f] = float(val)
            except (TypeError, ValueError):
                fields[f] = None
        hits[spec["id"]] = fields
    return hits


def _chd_universe_ok(code, universe):
    if universe == "main":
        return code.startswith(("sh60", "sz00"))
    if universe == "etf":
        return _is_etf(code)
    if universe == "all_etf":
        return True
    return not _is_etf(code)


def chd_comprehensive_picks(progress=None, top_n=30, universe="all",
                            apply_perms=True, min_bars=CHD_MIN_BARS,
                            limit_bars=CHD_LIMIT_BARS, time_budget=300):
    """全市场 18 策略共振综合荐股（纯本地缓存，不联网）。

    返回 {signal_date, universe, scanned, eligible, pool, truncated,
          by_strategy, picks, elapsed}；picks 按综合分降序：
    综合分 = hit_n×100 + mean_score（命中策略数优先，命中策略均分破同）。
    """
    if np is None:
        raise RuntimeError("18 策略综合需要 numpy（pip install numpy）")
    from datetime import date
    t0 = time.time()
    with db_conn() as conn:
        meta = {c: (nm or "", ind or "", float(cap or 0.0))
                for c, nm, ind, cap in conn.execute(
                    "SELECT code,name,industry,mktcap FROM stocks")}
        try:
            shares = {c: float(s) for c, s in conn.execute(
                "SELECT code,shares FROM et_shares") if s}
        except sqlite3.OperationalError:
            shares = {}
        adj = {c: k for c, k in conn.execute(
            "SELECT code,k FROM adjust WHERE k>0")}
        try:
            delisted = {r[0] for r in conn.execute("SELECT code FROM delisted")}
        except sqlite3.OperationalError:
            delisted = set()
        last_by_code = {c: (nb, last) for c, nb, last in conn.execute(
            "SELECT code, COUNT(*), MAX(date) FROM daily_bars "
            "GROUP BY code HAVING COUNT(*)>=?", (min_bars,))}
    if not last_by_code:
        raise RuntimeError("缓存为空：请先更新行情")
    cnt = {}
    for _c, (_nb, last) in last_by_code.items():
        cnt[last] = cnt.get(last, 0) + 1
    mkt_date = max(cnt.items(), key=lambda kv: kv[1])[0]
    codes = []
    for c, (nb, last) in last_by_code.items():
        if c.startswith(_CHD_INDEX_PREFIX) or c in delisted:
            continue
        if c.startswith("bj"):          # 北交所：与样本池/研究口径一致不入池
            continue
        if not _chd_universe_ok(c, universe):
            continue
        if apply_perms and not pick_allowed(c, meta.get(c, ("", "", 0.0))[1]):
            continue
        try:
            y, m, d = (int(x) for x in last.split("-"))
            y2, m2, d2 = (int(x) for x in mkt_date.split("-"))
            if (date(y2, m2, d2) - date(y, m, d)).days > 3:
                continue                # 停牌/退市边缘：最后K线过旧
        except Exception:
            pass
        codes.append(c)
    codes.sort()
    params_by_sid = {s["id"]: dict(CHD_DEFAULTS[s["id"]])
                     for s in CHD_STRATEGIES}
    cands = {s["id"]: [] for s in CHD_STRATEGIES}
    scanned = 0
    truncated = False
    ch = 400
    for i in range(0, len(codes), ch):
        chunk = codes[i:i + ch]
        with db_conn() as conn:
            ph = ",".join("?" for _ in chunk)
            rows = conn.execute(
                "SELECT code,date,open,high,low,close,vol FROM ("
                "  SELECT code,date,open,high,low,close,vol,"
                "         ROW_NUMBER() OVER (PARTITION BY code "
                "                            ORDER BY date DESC) rn"
                "  FROM daily_bars WHERE code IN (%s)"
                ") WHERE rn<=? ORDER BY code, date" % ph,
                chunk + [limit_bars]).fetchall()
        by = {}
        for c, d, o, h, l, cl, v in rows:
            by.setdefault(c, []).append((d, o, h, l, cl, v))
        for c, seq in by.items():
            hits = _chd_eval_one(c, seq, meta, shares,
                                 adj.get(c) or 1.0, params_by_sid,
                                 min_bars, limit_bars, mkt_date)
            scanned += 1
            if not hits:
                continue
            for sid, fields in hits.items():
                cands[sid].append(fields)
        if progress:
            progress("综合扫描 %d/%d，命中池 %d 只（%.0fs）" % (
                min(i + ch, len(codes)), len(codes),
                len({r["code"] for rs in cands.values() for r in rs}),
                time.time() - t0))
        if time.time() - t0 > time_budget:
            truncated = True
            break
    # 各策略候选池内 min-max 归一化打分（score = 100 × Σ w×norm）
    for spec in CHD_STRATEGIES:
        rows_s = cands[spec["id"]]
        for f, w in spec["scoring"].items():
            vals = np.array([r.get(f) if r.get(f) is not None else np.nan
                             for r in rows_s], dtype=np.float64)
            finite = np.isfinite(vals)
            if finite.sum() == 0:
                continue
            mn, mx = vals[finite].min(), vals[finite].max()
            norm = np.zeros(len(rows_s))
            if mx > mn:
                norm[finite] = (vals[finite] - mn) / (mx - mn)
            else:
                norm[finite] = 0.5      # 单候选：与 chaodi 服务端口径一致
            for r, nv in zip(rows_s, norm):
                r["score"] = (r.get("score") or 0.0) + w * float(nv)
        for r in rows_s:
            r["score"] = round(float(r.get("score") or 0.0) * 100.0, 4)
    merged = {}
    for spec in CHD_STRATEGIES:
        for r in cands[spec["id"]]:
            m = merged.setdefault(r["code"], {
                "code": r["code"], "name": r["name"],
                "industry": r["industry"], "close": r["close"],
                "chg": r["chg"], "hits": []})
            m["hits"].append({"sid": spec["id"], "name": spec["name"],
                              "score": r["score"]})
    picks = list(merged.values())
    for m in picks:
        m["hits"].sort(key=lambda x: -x["score"])
        m["hit_n"] = len(m["hits"])
        m["mean_score"] = sum(h["score"] for h in m["hits"]) / m["hit_n"]
        m["score"] = m["hit_n"] * 100.0 + m["mean_score"]
        m["hit_names"] = [h["name"] for h in m["hits"]]
    picks.sort(key=lambda m: (-m["score"], -m["mean_score"], m["code"]))
    return {"signal_date": mkt_date, "universe": universe,
            "scanned": scanned, "eligible": len(codes),
            "pool": len(merged), "truncated": truncated,
            "by_strategy": {s["id"]: {"name": s["name"],
                                      "n": len(cands[s["id"]])}
                            for s in CHD_STRATEGIES},
            "picks": picks[:top_n], "elapsed": time.time() - t0}


def chip_snapshots(rows, nbin=80, tail=120):
    """逐日演化筹码分布，返回 {日期: (支撑价, 压力价, 获利比例)}（仅尾部tail天）。"""
    bars = [r for r in rows
            if r.get("vol") and r.get("low") and r["low"] > 0
            and r["high"] >= r["low"]]
    if len(bars) < 30:
        return {}
    # 因果网格：bin 边界/换手基准只用评估窗口之前的热身历史，
    # 不用未来价格极值（否则历史某日的筹码分布含未来信息）
    rec_from = len(bars) - min(tail, len(bars))
    base = bars[:rec_from] if rec_from >= 30 else []
    if not base:
        return {}
    lo_p = min(r["low"] for r in base)
    hi_p = max(r["high"] for r in base)
    if hi_p <= lo_p:
        return {}
    step = (hi_p - lo_p) / nbin
    mids = [lo_p + step * (k + 0.5) for k in range(nbin + 1)]
    chips = [0.0] * (nbin + 1)
    med_vol = sorted(r["vol"] for r in base)[len(base) // 2] or 1.0
    out = {}
    for idx, r in enumerate(bars):
        t = min(0.20, max(0.002, 0.02 * (r["vol"] / med_vol)))
        chips = [c * (1.0 - t) for c in chips]
        b_lo = max(0, int((r["low"] - lo_p) / step))
        b_hi = min(nbin, int((r["high"] - lo_p) / step))
        if b_hi <= b_lo:
            chips[b_hi] += r["vol"]
        else:
            share = r["vol"] / (b_hi - b_lo + 1)
            for k in range(b_lo, b_hi + 1):
                chips[k] += share
        if idx < rec_from:
            continue
        tot = sum(chips)
        if tot <= 0:
            continue
        c = r["close"]
        profit = sum(w for m, w in zip(mids, chips) if m <= c) / tot

        def _peaks():
            return [(mids[k], chips[k])
                    for k in range(1, nbin)
                    if chips[k] > chips[k - 1] and chips[k] >= chips[k + 1]
                    and chips[k] > 0]

        def _strongest(below):
            pk = _peaks()
            cand = [(m, w) for m, w in pk
                    if (m < c) == below]
            if not cand:
                bw, bm = -1.0, None
                for w, m in zip(chips, mids):
                    if (m < c) == below and w > bw:
                        bw, bm = w, m
                return bm
            return max(cand, key=lambda x: x[1])[0]

        out[r["date"]] = (_strongest(True), _strongest(False), profit)
    return out


def pct(vals, p):
    s = sorted(vals)
    k = (len(s) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    f = k - lo
    return s[lo] * (1 - f) + s[hi] * f


def znorm(win):
    m = sum(win) / len(win)
    sd = (sum((x - m) ** 2 for x in win) / len(win)) ** 0.5 or 1e-12
    return [(x - m) / sd for x in win]


def logret(seq, is_etf=False):
    """计算对数收益率序列。
    对于ETF，除权除息会导致前复权价格跳变，对异常跳变进行平滑处理。"""
    rets = [math.log(seq[i + 1] / seq[i]) for i in range(len(seq) - 1)]
    if is_etf and len(rets) > 0:
        # 计算收益率的中位数和标准差
        import statistics
        median = statistics.median(rets)
        # 计算绝对偏差的中位数（MAD），比标准差更稳健
        mad = statistics.median([abs(r - median) for r in rets])
        # 对超过5倍MAD的异常收益率进行平滑（截断到±5倍MAD）
        threshold = 5 * mad if mad > 0 else 0.1
        rets = [max(min(r, median + threshold), median - threshold) for r in rets]
    return rets


# v6.1.5 热修⑦：原为 `W_WINDOW, TOPK = 10, 10`，会在导入时覆盖
# _load_predict_cfg() 读入的 ini 值 → 设置界面显示 W=20 实际跑 W=10，
# 且「保存并应用」只在当次进程生效、重启又回 10。现改为与 CFG 同步。
W_WINDOW, TOPK = CFG.W_WINDOW, CFG.TOPK

# ---- 三级样本池：L1自身 / L2同行业 / L3同市值层，融合权重 ----
LV_W = dict(CFG.LV_W)
LV_LABEL = {"L1": "自身历史", "L2": "同行业", "L3": "同市值层"}


def wpct(pairs, p):
    """加权分位数：pairs=[(值,权重)]，p∈{10..90}。"""
    pairs = sorted(pairs)
    tot = sum(w for _, w in pairs) or 1.0
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= p / 100 * tot:
            return v
    return pairs[-1][0]


# ---- 多维匹配扩展特征 ----

def rsi_at(closes, i, n=14):
    """截至第 i 日（含）的简单RSI。样本不足返回 None。"""
    if i < n or n <= 0:
        return None
    gains = losses = 0.0
    for k in range(i - n + 1, i + 1):
        ch = closes[k] - closes[k - 1]
        if ch > 0:
            gains += ch
        else:
            losses -= ch
    if gains + losses <= 0:
        return None
    if losses <= 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


def vola_at(rets, i, n=10):
    """截至第 i 日（含）近 n 日对数收益标准差（日波动率）。"""
    if i < n - 1 or n <= 1:
        return None
    seg = rets[i - n + 1:i + 1]
    m = sum(seg) / n
    return (sum((x - m) ** 2 for x in seg) / n) ** 0.5


def candle_feats(rows, i):
    """第 i 根K线结构特征：(实体方向占比, 上影占比, 下影占比, 收盘位置)。
    全部归一到 -1..1 / 0..1，量纲无关。"""
    r = rows[i]
    o, h, l, c = r.get("open"), r.get("high"), r.get("low"), r.get("close")
    if None in (o, h, l, c) or o <= 0 or c <= 0:
        return None
    rng = h - l
    if rng <= 1e-9:
        return (0.0, 0.0, 0.0, 0.5)
    body = (c - o) / rng
    up_sh = (h - max(o, c)) / rng
    dn_sh = (min(o, c) - l) / rng
    pos = (c - l) / rng
    return (body, up_sh, dn_sh, pos)


def volchg_at(vols, i, n=5):
    """量变特征：log(近n日均量 / 前n日均量)。"""
    if i < 2 * n - 1:
        return None
    cur = sum(vols[i - n + 1:i + 1]) / n
    prev = sum(vols[i - 2 * n + 1:i - n + 1]) / n
    if prev <= 0 or cur <= 0:
        return None
    return math.log(cur / prev)


def weekly_ctx(rows, i, n=4):
    """周线环境：截至第 i 日最近 n 周（每周5根K线近似）的周收益列表，
    最近一周在前。样本不足返回 None。"""
    if i + 1 < n * 5:
        return None
    out = []
    for k in range(n):
        e = i + 1 - 5 * k
        s = e - 5
        if s < 0:
            return None
        c0 = rows[s].get("close")
        c1 = rows[e - 1].get("close")
        if not c0 or c0 <= 0 or not c1:
            return None
        out.append(c1 / c0 - 1)
    return out


def _cur_context(rows, rets, vols, closes):
    """计算「今日」的多维匹配特征向量（供 L1/L2/L3 共用）。"""
    i = len(rows) - 1
    return {
        "struct": candle_feats(rows, i),
        "vola": vola_at(rets, i),
        "rsi": rsi_at(closes, i),
        "volchg": volchg_at(vols, i),
        "weekly": weekly_ctx(rows, i, CFG.WEEKLY_N),
    }


def _dist_extra(d_cur, d_i):
    """样本与今日的扩展特征距离（结构+波动率+RSI+量变+周线）。
    任一特征缺失时该项取中性惩罚值，保证不同样本分数可比。
    d_cur 为 None（如渐进加载早期未计算今日特征）时全部按缺失处理。"""
    d = 0.0
    d_cur = d_cur or {}
    # K线结构（4维欧氏距离/4）
    if d_cur.get("struct") is not None and d_i.get("struct") is not None:
        a, b = d_cur["struct"], d_i["struct"]
        d += CFG.STRUCT_W * (sum((x - y) ** 2 for x, y in zip(a, b)) / len(a)) ** 0.5
    else:
        d += CFG.STRUCT_W * 0.5
    # 波动率（对数比，封顶1.5）
    if d_cur.get("vola") is not None and d_i.get("vola") is not None \
            and d_cur["vola"] > 0 and d_i["vola"] > 0:
        d += CFG.VOLA_W * min(abs(math.log(d_cur["vola"] / d_i["vola"])), 1.5)
    else:
        d += CFG.VOLA_W * 0.5
    # RSI（0-100 差 / 100）
    if d_cur.get("rsi") is not None and d_i.get("rsi") is not None:
        d += CFG.RSI_W * abs(d_cur["rsi"] - d_i["rsi"]) / 100.0
    else:
        d += CFG.RSI_W * 0.5
    # 量变（对数比，封顶1.5）
    if d_cur.get("volchg") is not None and d_i.get("volchg") is not None:
        d += CFG.VOLCHG_W * min(abs(d_cur["volchg"] - d_i["volchg"]), 1.5)
    else:
        d += CFG.VOLCHG_W * 0.5
    # 周线环境（周收益欧氏距离，×5 放大到日级别量纲附近）
    if d_cur.get("weekly") is not None and d_i.get("weekly") is not None:
        a, b = d_cur["weekly"], d_i["weekly"]
        d += CFG.WEEKLY_W * min((sum((x - y) ** 2 for x, y in zip(a, b))
                                 / len(a)) ** 0.5 * 5, 1.5)
    else:
        d += CFG.WEEKLY_W * 0.5
    return d


def _dynamic_lv_weights(levels):
    """按层级的有效样本质量动态分配权重，使用Top-K中位距离而非单个best。"""
    keys = ("L1", "L2", "L3")
    pri_tot = sum(max(0.0, LV_W.get(k, 0.0)) for k in keys) or 1.0
    pri = {k: max(0.0, LV_W.get(k, 0.0)) / pri_tot for k in keys}
    if not CFG.DYNAMIC_LV_W:
        return pri
    raw = {}
    for k, smp in levels:
        scores = sorted(float(s.get("similarity_score", 9.0)) for s in smp
                        if math.isfinite(float(s.get("similarity_score", 9.0))))
        if not scores:
            raw[k] = 0.0
            continue
        med = scores[len(scores) // 2]
        quality = math.exp(-min(med, 6.0) / 1.25)
        n_factor = min(1.0, math.sqrt(len(scores) / 6.0))
        raw[k] = quality * (0.65 + 0.35 * n_factor)
    tot = sum(raw.values())
    if tot <= 0:
        return pri
    dyn = {k: raw.get(k, 0.0) / tot for k in keys}
    st = min(max(CFG.DYN_LV_STRENGTH, 0.0), 1.0)
    return {k: (1.0 - st) * pri[k] + st * dyn.get(k, 0.0) for k in keys}


def _pool_match(pool_rows, cur, vr_now, idx_chg_by_date, idx_chg_today,
                topk=None, candidate_topk=None, cur_ctx=None):
    """多股票池历史窗口匹配；只用样本T及以前的信息，目标收益绝不参与筛选。
    topk 缺省在调用时读全局 TOPK（定义期默认值会在「保存并应用」后过期）。"""
    W = W_WINDOW
    topk = topk or TOPK
    candidate_topk = candidate_topk or CFG.CANDIDATE_TOPK
    info, sims = {}, []
    for code, rows in pool_rows:
        closes = [r["close"] for r in rows]
        rets = logret(closes, is_etf=_is_etf(code))
        if len(rets) < W + 3:
            continue
        vols = [r.get("vol") or 0.0 for r in rows]
        vr_arr = [vol_ratio_at(vols, k) for k in range(len(vols))]
        info[code] = (rows, vr_arr)
        smp_ctx = {
            "struct": [candle_feats(rows, k) for k in range(len(rows))],
            "vola": [vola_at(rets, k) for k in range(len(rets))],
            "rsi": [rsi_at(closes, k) for k in range(len(closes))],
            "volchg": [volchg_at(vols, k) for k in range(len(vols))],
            "weekly": [weekly_ctx(rows, k, CFG.WEEKLY_N) for k in range(len(rows))],
        }
        last_i = len(rets) - W
        # d_px 向量化（_px_distances 内部 numpy 可用时快约50倍）；
        # s_v/s_i 廉价可全量算；d_x 较贵 → 先按 d_px+s_v+s_i 预筛
        # top(4K+80) 再补算 d_x（d_x 上界约3.6，截断误差可忽略）
        d_px_arr = _px_distances(rets, cur, W)
        pre = []
        for k, d_px in enumerate(d_px_arr):
            i = k + W
            if i > last_i:
                break
            vr_i = vr_arr[i]
            s_v = 0.6 * min(abs(math.log(max(vr_now,1e-6)/max(vr_i,1e-6))),2.5) if vr_now is not None and vr_i is not None else 0.30
            # 大盘指数项（v6.5.3 默认关：池匹配也只参考自身；
            # 旧口径 ini [predict] match_idx_env=1，缺数据按 0.40 平均惩罚）
            if CFG.MATCH_IDX_ENV:
                ic = idx_chg_by_date.get(rows[i]["date"])
                s_i = min(1.5,0.3*abs(ic-idx_chg_today)) if ic is not None and idx_chg_today is not None else 0.40
            else:
                s_i = 0.0
            pre.append((d_px + s_v + s_i, i, d_px, s_v, s_i))
        pre.sort(key=lambda x: x[0])
        for base_s, i, d_px, s_v, s_i in pre[:candidate_topk * 4 + 80]:
            d_x = _dist_extra(cur_ctx,{k:smp_ctx[k][i] for k in smp_ctx})
            sims.append((base_s+d_x,i,code,d_px,s_v,s_i))
    if not info:
        return []
    candidate = heapq.nsmallest(candidate_topk,sims,key=lambda x:x[0])
    if not candidate:
        return []
    best = candidate[0][0]
    out=[]
    for score,i,code,d_px,s_v,s_i in candidate:
        rows,vr_arr=info[code]; r=rows[i]; ic=idx_chg_by_date.get(r["date"])
        # 消融回测(n=1480)：指数加权命中50.4%/IC-0.043 → 等权52.4%/IC+0.020，
        # 默认关闭；如需启用把 CFG.SIMILARITY_WEIGHTING 改回 True
        weight = math.exp(-min(max(0.0, score - best), 6.0) / 0.9) \
            if CFG.SIMILARITY_WEIGHTING else 1.0
        if CFG.QUALITY_FILTER and d_px>CFG.SIMILARITY_CUTOFF:
            weight*=0.35
        # 时间衰减（消融回测：保留衰减 IC+0.020 vs 无衰减 -0.024）
        if CFG.TIME_DECAY_ENABLED:
            try:
                age=(time.mktime(time.strptime(time.strftime("%Y-%m-%d"),"%Y-%m-%d"))
                     -time.mktime(time.strptime(r["date"],"%Y-%m-%d")))/86400.0
                if age>CFG.TIME_DECAY_DAYS:
                    weight*=max(CFG.TIME_DECAY_RATE,
                                1.0-(age-CFG.TIME_DECAY_DAYS)/365.0*0.5)
            except (ValueError, TypeError):
                pass
        s={"t_date":r["date"],"vr":vr_arr[i],
           "idx_chg":ic-idx_chg_today if ic is not None and idx_chg_today is not None else None,
           "gap":rows[i+1]["open"]/r["close"]-1 if i+1<len(rows) else None,
           "code":code,"_match_i":i,"similarity_score":score,
           "distance_px":d_px,"distance_vol":s_v,"distance_idx":s_i,"weight":weight}
        for d in range(1,11):
            if i+d<len(rows):
                nd=rows[i+d]; prev_c=rows[i+d-1]["close"]; op=nd.get("open") or prev_c
                s[f"n{d}_date"]=nd["date"]; s[f"n{d}_cl"]=nd["close"]/prev_c-1
                s[f"n{d}_hi"]=nd["high"]/prev_c-1; s[f"n{d}_lo"]=nd["low"]/prev_c-1
                s[f"n{d}_oc"]=nd["close"]/op-1 if op>0 else None
                s[f"n{d}_oh"]=nd["high"]/op-1 if op>0 else None
                s[f"n{d}_ol"]=nd["low"]/op-1 if op>0 else None
            else:
                for suf in ("date","cl","hi","lo","oc","oh","ol"): s[f"n{d}_{suf}"]=None
        out.append(s)
    # v6.1.5 热修⑦：同股样本窗口间隔取 W（互不重叠；原 W//2 重叠一半）
    selected=[]; per_code={}; min_gap=max(3,W)
    for s in sorted(out,key=lambda x:x["similarity_score"]):
        c=s["code"]; i=s["_match_i"]
        if any(abs(i-j)<min_gap for j in per_code.get(c,[])): continue
        per_code.setdefault(c,[]).append(i); selected.append(s)
        if len(selected)>=topk: break
    return selected


def market_phase_text(time_str, market=None):
    """行情快照时间(YYYYMMDDHHMMSS...) -> 'HH:MM 市场阶段'。

    快照日期非今日时（休市/停牌/数据未更新）标注日期，避免把上一交易日的
    16:14 显示成"今天已收盘"（时间不匹配的观感问题）。
    v7.5.2：crypto 的 Yahoo 快照/日K均为 UTC，按 UTC 日显示 7×24 盘中，
    不再套 A 股 9:30~15:00 的交易阶段。"""
    s = time_str or ""
    try:
        hhmm = int(s[8:12])
    except ValueError:
        return "时间未知"
    hm = f"{hhmm // 100}:{hhmm % 100:02d}"
    snap_d = s[:8].replace("-", "")
    today = (_market_today("crypto") if market == "crypto"
             else time.strftime("%Y-%m-%d")).replace("-", "")
    if (len(snap_d) == 8 and snap_d.isdigit() and snap_d != today):
        suffix = "行情" if market and market != "cn" else "收盘"
        return f"{snap_d[4:6]}-{snap_d[6:8]} {hm} {suffix}（快照非今日）"
    if market == "crypto":
        return hm + " UTC 盘中（7×24）"
    if market == "us" and _us_235_active():
        # v7.5.34：23/5 六阶段标注（夜盘/盘前/常规/盘后/维护/切换暂停）
        return hm + " " + _us_235_phase(_us_et_now())
    if market in ("hk", "us", "futures"):
        # v7.5.27：港/美/期按各自时段标注，不再套 A 股阶段
        return hm + (" 盘中" if _market_live_session(market) else " 休市")
    if hhmm < 915:
        return hm + " 盘前"
    if hhmm < 925:
        return hm + " 集合竞价"
    if hhmm < 930:
        return hm + " 集合竞价撮合（待开盘）"
    if 1457 <= hhmm < 1500:
        return hm + " 收盘集合竞价"
    if hhmm < 1130 or 1300 <= hhmm < 1457:
        return hm + " 盘中交易"
    if hhmm < 1300:
        return hm + " 午间休市"
    return hm + " 已收盘"


def _load_pools(pool_info, cur, vr_now, idx_chg_by_date, idx_chg_today,
                progress=None, cur_ctx=None):
    """取 L2/L3 池K线（走缓存增量）并跑匹配，返回 {"L2":[...], "L3":[...]}。"""
    out = {}
    t0 = time.time()
    lv_keys = ("L2", "L3") if CFG.ENABLE_L3 else ("L2",)
    for key in lv_keys:
        if time.time() - t0 > 60:
            break
        codes = pool_info.get(key.lower()) or []
        if not codes:
            continue
        try:
            if progress:
                progress(f"回填{LV_LABEL[key]}池 {len(codes)}只...")
            prefetch(codes, workers=10, progress=progress)
            # 批量读缓存（单次连接）
            with db_conn() as conn:
                cached = _db_rows_batch(conn, codes)
            pool_rows = [(c, r) for c, r in cached.items() if len(r) >= 130]
            smp = _pool_match(pool_rows, cur, vr_now, idx_chg_by_date,
                              idx_chg_today, cur_ctx=cur_ctx)
            if smp:
                out[key] = smp
        except Exception:
            log.warning("加载%s池失败(跳过)", LV_LABEL[key], exc_info=True)
            continue
    return out


def load_pools_progressive(full, ctx, progress=None, batch=12):
    """逐步加载 L2/L3 样本池并实时产出融合预测。

    ctx 为 analyze 返回的 _ctx（含 o_today/pre_open/live/src/cur/vr_now/
    idx_chg_by_date/idx_chg_today/gap_today/prev_close/limit 等，
    limit=当日单日涨跌停小数、None=不设限）。
    每加载完一批 L2 或 L3，就用已累计的样本重算一次预测并 yield
    (level_map, t_pred, pred, clamped, tpred_bar, pool_note)；
    调用方在 GUI 主线程据此刷新预测K线，实现“边跑边更新”。
    """
    o_today = ctx["o_today"]
    pre_open = ctx["pre_open"]
    live = ctx["live"]
    src = ctx["src"]
    # 取样本池代码（复用缓存/失败记忆）
    pool_info = None
    try:
        pool_info = pool_codes(full)
    except Exception:
        log.warning("load_pools_progressive: pool_codes 失败 %s",
                    full, exc_info=True)
        pool_info = None
    if not pool_info:
        return
    level_map = {}
    order = ([("L2", pool_info.get("l2") or [])]
             + ([("L3", pool_info.get("l3") or [])] if CFG.ENABLE_L3 else []))
    for key, codes in order:
        if not codes:
            continue
        t0 = time.time()
        acc_rows = []       # 本级的累计池K线，逐批变大，匹配随之变准
        matched_n = 0       # 上次跑匹配时的池大小（自适应降频）
        n_batches = (len(codes) + batch - 1) // batch
        for bi, i in enumerate(range(0, len(codes), batch), 1):
            chunk = codes[i:i + batch]
            if progress:
                progress(f"后台加载{LV_LABEL[key]}样本 "
                         f"{min(i + batch, len(codes))}/{len(codes)}只 "
                         f"({min((i + batch) * 100 // len(codes), 100)}%) "
                         f"第{bi}/{n_batches}批...")
            try:
                # 进度由上面的批次消息统一汇报，避免内层"缓存回填"刷屏
                prefetch(chunk, workers=8)
            except Exception:
                log.warning("样本池回填失败 %s(跳过)", chunk, exc_info=True)
            # 批量读缓存
            try:
                with db_conn() as conn:
                    cached = _db_rows_batch(conn, chunk)
            except Exception:
                cached = {}
            acc_rows += [(c, r) for c, r in cached.items() if len(r) >= 130]
            if progress:
                progress(f"后台加载{LV_LABEL[key]}样本 "
                         f"{len(acc_rows)}/{len(codes)}只有效 "
                         f"(第{bi}/{n_batches}批，"
                         f"{bi * 100 // n_batches}%)")
            # 池大了以后每批全量匹配太慢：新增≥24只有效K线才重跑一次
            if len(acc_rows) < matched_n + 24:
                continue
            matched_n = len(acc_rows)
            # 用已累计的全部本池K线跑匹配，样本随加载增多而变准
            try:
                smp = _pool_match(acc_rows, ctx["cur"], ctx["vr_now"],
                                  ctx["idx_chg_by_date"], ctx["idx_chg_today"],
                                  cur_ctx=ctx.get("cur_ctx"))
                if smp:
                    level_map[key] = smp
            except Exception:
                log.warning("池匹配失败 %s %s(跳过)", key, full,
                            exc_info=True)
            # 每次有新增样本就产出一次更新
            if level_map.get(key):
                levels = [("L1", src)] + [
                    (k, v) for k, v in sorted(level_map.items()) if v]
                t_pred, pred, clamped, tpred_bar = _fusion_prediction(
                    o_today, pre_open, live, levels,
                    lim=ctx.get("limit"), prev_close=ctx.get("prev_close"))
                # 多日预测
                multi_pred = _multi_day_prediction(
                    o_today, levels, max_days=CFG.PRED_MAX_DAYS,
                    lim=ctx.get("limit"))
                parts = [f"{LV_LABEL['L1']}{len(src)}"]
                parts += [f"{LV_LABEL[k]}{len(v)}"
                          for k, v in sorted(level_map.items()) if v]
                pool_note = "样本池: " + "+".join(parts)
                yield level_map, t_pred, pred, clamped, tpred_bar, pool_note, multi_pred
            if time.time() - t0 > 60:   # 单级超时保护（L3不限量后池更大）
                if progress:
                    progress(f"{LV_LABEL[key]}池加载超时(60s)，"
                             f"已用{len(acc_rows)}只K线继续")
                break
        if progress:
            progress(f"{LV_LABEL[key]}池完成: {len(level_map.get(key, []))}个匹配样本")


# ================= 策略消融引擎（多算法回测+防过拟合选型） =================
# 每次分析对该股近1000交易日做一次多算法消融回测：
#   候选 = MACD / KDJ / RSI / 布林带 / MA20-60趋势 / L1形态 / L2同行业+行业ETF /
#          筹码峰 / 板块轮动 / 量比 / LGBM / sm701 / 多维评分（全部 × 3 档风险参数：
#          保守/稳健/激进；v6.2.3 起原「高风险」档及其参数已删除；
#          v6.6.4 起 sm701 作为独立候选参与消融）
# 防过拟合：前~75%训练集选策略，后~25%验证集只报告不参与选择（前视零容忍：
# 信号只用 T 日及以前数据，信号日收盘成交）。v6.1.5 热修②：选型再加"近端子窗
# 一致性"——最近 ~250 根也须排前列，否则回退该档「多维评分」（防风格切换失配；
# 近窗为时点可观测数据，n=1000 时即验证段，只做 top 门槛否决、不参与 rank 打分）。
# 结果缓存 meta 表，5日过期。

STRAT_TTL = 5 * 86400


def _strat_key(full):
    return "strategy:" + full


def _strat_sig(strat):
    """策略签名字（v7.5.20）：判「工具→信号胜率」结果是否对应当前策略。

    分析重跑会替换 res 对象（tick 跨快照自动重分析、应用 quant 策略后
    重分析），旧逻辑用对象身份判等会把同股结果整批丢弃——改用策略签名
    （算法/标签/档位/落库时间）比对，策略没变就照常渲染。"""
    s = strat or {}
    try:
        ts = round(float(s.get("ts") or 0), 3)
    except (TypeError, ValueError):
        ts = 0.0
    return (s.get("algo"), s.get("label"), s.get("mode"), ts)


def load_strategy(full, allow_stale=False):
    """读策略缓存（meta表），5日过期返回 None。

    v6.6.5：allow_stale=True 时过期缓存不再丢弃——返回旧策略并附
    "_stale": True（analyze 沿用旧策略出买卖点，同时 _ensure_strategy
    后台跑新一轮消融，完成后自动替换并清理，绝不在消融期间回退默认
    多维评分丢掉用户已选策略）。"""
    try:
        with db_conn() as conn:
            v = _get_meta(conn, _strat_key(full))
        if not v:
            return None
        d = json.loads(v)
        if time.time() - float(d.get("ts", 0)) > STRAT_TTL:
            if not allow_stale:
                return None
            d = dict(d)
            d["_stale"] = True
        return d
    except Exception:
        log.exception("load_strategy 失败(忽略)")
        return None


def save_strategy(full, strat):
    try:
        strat = dict(strat)
        strat.pop("_stale", None)
        strat["ts"] = time.time()
        with db_conn(commit=True) as conn:
            _set_meta(conn, _strat_key(full),
                      json.dumps(strat, ensure_ascii=False))
            # v6.6.5：新策略落库即清理旧值（覆盖同键）+ 顺手清掉全库已过期
            # 的策略缓存，防止旧策略在别的股票上被 allow_stale 沿用后
            # 长期滞留 meta。
            try:
                stale_cut = time.time() - STRAT_TTL
                purged = 0
                for k, v in conn.execute(
                        "SELECT key, value FROM meta "
                        "WHERE key LIKE 'strategy:%'").fetchall():
                    try:
                        ts = float(json.loads(v).get("ts", 0))
                    except Exception:
                        continue
                    if ts < stale_cut:
                        conn.execute("DELETE FROM meta WHERE key=?", (k,))
                        purged += 1
                if purged:
                    log.info("策略缓存清理: 移除 %d 只过期策略", purged)
            except Exception:
                log.debug("过期策略缓存清理失败(忽略)", exc_info=True)
    except Exception:
        log.exception("save_strategy 失败(忽略)")


# v6.2.2：研究消融批量结果（tier_picks_from_ablation.py 产物），
# GUI 消融弹窗优先读它（三档全量），读不到才本地重跑（近1000日，3~5分钟/只）。
_RESEARCH_ABL = {"mtime": 0.0, "ts": 0.0, "source": "", "codes": {}}


def load_research_ablation(full):
    """读 research/ablation_gui_cache.json 中该股的三档消融结果（与 run_ablation
    返回同构）。文件变更自动重载；超过 STRAT_TTL（5日）视为过期返回 None；
    文件缺失/该股不在批量覆盖内返回 None（调用方回退本地消融）。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "research", "ablation_gui_cache.json")
    try:
        mt = os.path.getmtime(path)
        if mt != _RESEARCH_ABL["mtime"]:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            _RESEARCH_ABL.update(mtime=mt, ts=float(d.get("ts") or 0.0),
                                 source=str(d.get("source") or ""),
                                 codes=d.get("codes") or {})
        # quant 每日/每周批次：内部 ts 是批次发布日，可能比下载时间早几天；
        # 不能沿用本地研究缓存的 5 日 TTL（周更批次会整批被判过期）。
        # 对 quant 以「批次 ts 与文件 mtime 较新者」为准，给 30 天有效期。
        is_quant = str(_RESEARCH_ABL.get("source") or "") == "quant"
        # v7.5.25：本地计算模式（local_ablation=1 且 ablation_sync=0）不消费
        # quant 批次缓存 → 回退本地消融（真实交易笔数/训练期/牛熊评分）。
        if is_quant and getattr(CFG, "LOCAL_ABLATION", True) \
                and not getattr(CFG, "ABLATION_SYNC", True):
            return None
        ttl = 30 * 86400 if is_quant else STRAT_TTL
        fresh_ts = max(float(_RESEARCH_ABL["ts"] or 0.0),
                       float(_RESEARCH_ABL["mtime"] or 0.0)) \
            if is_quant else float(_RESEARCH_ABL["ts"] or 0.0)
        if time.time() - fresh_ts > ttl:
            return None
        c = _RESEARCH_ABL["codes"].get(full)
        if not c:
            return None
        c = dict(c)
        c.setdefault("ts", _RESEARCH_ABL["ts"])
        # v7.5.24：旧 quant 批次 val.trades=0 是占位（CSV 未发布交易笔数），
        # 归一为 None，弹窗显示 "-" 而非误导性的「交易0笔」。
        if str(c.get("source") or "") == "quant":
            for _v in (list((c.get("mode_candidates") or {}).values())
                       + list(c.get("candidates") or [])):
                _va = (_v or {}).get("val")
                if isinstance(_va, dict) and _va.get("trades") == 0:
                    _va["trades"] = None
        return c
    except Exception:
        return None


# v6.3.3：研究消融「全量候选」（research/strategy_ablation_per_stock.json，
# 约 600MB，每只股含 all_candidates 全部算法×风险档）。整文件 json.load 会占
# 数 GB 内存且卡顿，这里按行扫描建立 code→顶层对象起始偏移索引（进程内缓存，
# 文件 mtime 变化自动重建），再按需 seek + raw_decode 单只对象，秒开。
_FULL_ABL_IDX = {"path": "", "mtime": 0.0, "index": {}}
_FULL_ABL_LOCK = threading.Lock()


def _full_abl_index(path):
    """返回 (index, mtime)；index = {code: 字节偏移}。文件缺失返回 ({}, 0)。"""
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return {}, 0.0
    with _FULL_ABL_LOCK:
        if (_FULL_ABL_IDX.get("path") == path
                and _FULL_ABL_IDX.get("mtime") == mt):
            return _FULL_ABL_IDX["index"], mt
        index = {}
        expect_code = False
        obj_pos = -1
        pos = 0
        try:
            with open(path, "rb") as f:
                for line in f:
                    s = line.rstrip(b"\r\n")
                    if s == b" {":
                        expect_code = True
                        obj_pos = pos
                    elif expect_code and s.startswith(b'  "code":'):
                        try:
                            code = (s.split(b":", 1)[1].strip()
                                    .rstrip(b",").strip(b'"').decode())
                        except Exception:
                            code = ""
                        if code:
                            index[code] = obj_pos
                        expect_code = False
                    elif s:
                        expect_code = False
                    pos += len(line)
        except OSError:
            return {}, 0.0
        _FULL_ABL_IDX.update(path=path, mtime=mt, index=index)
        return index, mt


def load_full_ablation(full):
    """读研究批量消融中该股的全部候选（与 run_ablation candidates 同构）。

    文件缺失/该股不在覆盖内/解析失败返回 None（调用方回退本地消融）。
    返回 {"candidates", "bars", "train_n", "val_n", "mtime", "source"}；
    mtime 供界面标注数据日期，不做 TTL（研究批量结果是明确留档产物）。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "research", "strategy_ablation_per_stock.json")
    index, mt = _full_abl_index(path)
    if not index or full not in index:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(index[full])
            buf = f.read(8 << 20)
        text = buf.decode("utf-8", "ignore")
        # raw_decode 不跳前导空白：定位到对象起始的 "{"
        start = len(text) - len(text.lstrip())
        obj, _ = json.JSONDecoder().raw_decode(text, start)
        cands = [c for c in (obj.get("all_candidates") or [])
                 if c.get("mode") in ABLATION_MODES and c.get("train")]
        if not cands:
            return None
        return {"candidates": cands, "bars": obj.get("bars"),
                "train_n": obj.get("train_n"), "val_n": obj.get("val_n"),
                "mtime": mt, "source": os.path.basename(path)}
    except Exception:
        log.exception("读取研究全量消融失败(忽略)")
        return None


# ---- 各算法信号发生器（只用 T 日及以前数据，杜绝前视）----

def _sig_macd(rows):
    closes = [r["close"] for r in rows]
    dif, dea, _ = calc_macd(closes)
    out = []
    for i in range(9, len(rows)):
        if None in (dif[i], dea[i], dif[i - 1], dea[i - 1]):
            continue
        if dif[i - 1] <= dea[i - 1] and dif[i] > dea[i]:
            out.append((i, rows[i]["date"], "BUY", "MACD金叉"))
        elif dif[i - 1] >= dea[i - 1] and dif[i] < dea[i]:
            out.append((i, rows[i]["date"], "SELL", "MACD死叉"))
    return out


def _sig_kdj(rows):
    k, d, _ = calc_kdj(rows)
    out = []
    for i in range(3, len(rows)):
        if None in (k[i], d[i], k[i - 1], d[i - 1]):
            continue
        if k[i - 1] <= d[i - 1] and k[i] > d[i] and k[i] < 45:
            out.append((i, rows[i]["date"], "BUY", "KDJ低位金叉"))
        elif k[i - 1] >= d[i - 1] and k[i] < d[i] and k[i] > 65:
            out.append((i, rows[i]["date"], "SELL", "KDJ高位死叉"))
    return out


def _sig_rsi(rows):
    closes = [r["close"] for r in rows]
    r6 = calc_rsi(closes, INDP("RSI_SHORT"))
    out = []
    for i in range(1, len(rows)):
        if r6[i] is None or r6[i - 1] is None:
            continue
        if r6[i - 1] < 20 <= r6[i]:
            out.append((i, rows[i]["date"], "BUY", "RSI超卖回升"))
        elif r6[i - 1] > 80 >= r6[i]:
            out.append((i, rows[i]["date"], "SELL", "RSI超买回落"))
    return out


def _sig_boll(rows):
    closes = [r["close"] for r in rows]
    _, up, low = calc_boll(closes)
    out = []
    for i in range(1, len(rows)):
        if None in (up[i], low[i], up[i - 1], low[i - 1]):
            continue
        pc = rows[i - 1]["close"]
        c = rows[i]["close"]
        if pc <= low[i - 1] and c > low[i]:
            out.append((i, rows[i]["date"], "BUY", "布林下轨回升"))
        elif pc >= up[i - 1] and c < up[i]:
            out.append((i, rows[i]["date"], "SELL", "布林上轨回落"))
    return out


def _sig_ma_trend(rows):
    closes = [r["close"] for r in rows]
    ma20 = sma_period(closes, 20)
    ma60 = sma_period(closes, 60)
    out = []
    state = 0
    for i in range(60, len(rows)):
        if None in (ma20[i], ma60[i], ma20[i - 1], ma60[i - 1]):
            continue
        if ma20[i - 1] <= ma60[i - 1] and ma20[i] > ma60[i] and state != 1:
            out.append((i, rows[i]["date"], "BUY", "MA20上穿MA60"))
            state = 1
        elif ma20[i - 1] >= ma60[i - 1] and ma20[i] < ma60[i] and state != -1:
            out.append((i, rows[i]["date"], "SELL", "MA20下穿MA60"))
            state = -1
    return out


def _composite_precompute(rows, chip_tail=400, use_chips=True):
    """预计算多维评分所需指标，供同一只股票多档风险复用。"""
    closes = [r["close"] for r in rows]
    dif, dea, _ = calc_macd(closes)
    k_, d_, _ = calc_kdj(rows)
    r6 = calc_rsi(closes, INDP("RSI_SHORT"))
    _, b_up, b_low = calc_boll(closes)
    pdi_a, mdi_a, adx_a = calc_adx(rows)
    ma20 = sma_period(closes, 20)
    ma60 = sma_period(closes, 60)          # MA趋势维度（IC 0.228，最强规则信号）
    vols_d = [r.get("vol") or 0.0 for r in rows]
    try:
        chip_snaps = chip_snapshots(rows, tail=chip_tail) if use_chips \
            else {}
    except Exception:
        chip_snaps = {}
    return (dif, dea, k_, d_, r6, b_up, b_low, pdi_a, mdi_a, adx_a,
            ma20, ma60, vols_d, chip_snaps)


def _sell_cd(rp):
    """SELL 信号冷却天数（v6.5.1 热修③，不再写死）。
    取 rp["sell_cooldown"]；旧策略缓存无此键时回退买入冷却（行为不变）。"""
    try:
        return max(0, int((rp or {}).get(
            "sell_cooldown", (rp or {}).get("cooldown", 5))))
    except (ValueError, TypeError):
        return 5


def _composite_signals(rows, rp, idx_chg_by_date=None, chip_tail=400,
                       use_chips=True, pre=None, w_override=None,
                       rsi_mode="momentum"):
    """多维评分信号（消融用，与GUI打分同构；筹码维度限尾段提速）。
    rp: 风险参数（buy_th/cooldown/sell_cooldown）。pre 为 _composite_precompute 结果，
    同一只股票多档复用可避免重复计算指标。返回 [(i,date,"BUY"/"SELL",reason)]。

    v6.6.5 动态权重：IND_W 作基础权重，每个维度乘以「信号对错」在线训练出的
    质量系数——该维度的看多/看空贡献在 DYN_W_HORIZON 日后收盘方向上的命中率
    （EWMA），50% 保持基础权重、越高放大（≤×3）、越低缩小（≥×0.3），样本数
    不足 DYN_W_WARMUP 时按比例收缩到基础权重。结算严格因果：第 i 日只结算
    i-HORIZON 日的贡献（其结果收盘此时才可知），对消融/回测无前视污染。
    ini [predict] dyn_weights=0 关闭（回静态 IND_W）。

    v7.5.26 优化（800只A股×三档回测验证，research/composite_opt_*）：
      · RSI 默认改 **momentum 动量口径**（与 GUI 打分 v4.0.1 对齐）：
        训练段选型分稳健/保守档第一（PF 1.36→1.49），验证段三档配对净胜；
      · KDJ 维度剔除（IND_W["KDJ"]=0）：训练 PF/回撤三档全改善。
    研究口径参数（backtests/backtest_composite_opt.py 变体回测用）：
      w_override: {维度: 权重} 覆盖 IND_W 基础权重（0=剔除该维度）；
      rsi_mode:  "momentum"=动量（默认：<30 弱势-1 / >70 强势+1）
                 "revert"=均值回归（v7.5.25 前旧口径：超卖回升+2/超买回落-2）。"""
    n = len(rows)
    if n < 60:
        return []
    if pre is None:
        pre = _composite_precompute(rows, chip_tail, use_chips)
    (dif, dea, k_, d_, r6, b_up, b_low, pdi_a, mdi_a, adx_a,
     ma20, ma60, vols_d, chip_snaps) = pre
    weak = idx_chg_by_date or {}
    buy_th = rp["buy_th"]

    def _raw_scores(i):
        """第 i 日各维度原始分（未加权，±2/±1/0），判定条件与历史口径一致。"""
        s = {}
        s["MACD"] = (2 if (dif[i - 1] <= dea[i - 1] and dif[i] > dea[i])
                     else -2 if (dif[i - 1] >= dea[i - 1]
                                 and dif[i] < dea[i])
                     else 1 if dif[i] > dea[i] else -1)
        s["KDJ"] = (2 if (k_[i - 1] <= d_[i - 1] and k_[i] > d_[i]
                          and k_[i] < 45)
                    else -2 if (k_[i - 1] >= d_[i - 1] and k_[i] < d_[i]
                                and k_[i] > 65)
                    else 1 if k_[i] > d_[i] else -1)
        if r6[i] is not None and r6[i - 1] is not None:
            if rsi_mode == "momentum":
                # GUI v4.0.1 动量口径：超卖=弱势延续不加分，强势=延续加分
                s["RSI"] = (-1 if r6[i] < 30
                            else 1 if r6[i] > 70 else 0)
            else:
                s["RSI"] = (2 if (r6[i - 1] < 20 and r6[i] >= 20)
                            else -2 if (r6[i - 1] > 80 and r6[i] <= 80)
                            else 1 if r6[i] < 30
                            else -1 if r6[i] > 70 else 0)
        c, cp = rows[i]["close"], rows[i - 1]["close"]
        v5 = sum(vols_d[max(0, i - 5):i]) / max(1, min(5, i))
        vr_d = vols_d[i] / v5 if v5 > 0 else 0.0
        if vr_d > 1.5:
            s["量价"] = 1 if c > cp else -1 if c < cp else 0
        m20, m20p = ma20[i], ma20[i - 1]
        if m20 and m20p and (c > m20 or c < m20):
            s["MA20"] = (1 if (c > m20 and m20 > m20p)
                         else -1 if (c < m20 and m20 < m20p) else 0)
        snap = chip_snaps.get(rows[i]["date"])
        if snap:
            sup_i, res_i = snap[0], snap[1]
            if sup_i and c <= sup_i * 1.01:
                s["筹码"] = 1
            elif res_i and c >= res_i * 0.99:
                s["筹码"] = -1
        if None not in (b_up[i], b_low[i]) and \
                (c < b_low[i] or c > b_up[i]):
            s["布林带"] = 1 if c < b_low[i] else -1
        a_i, p_i, m_i = adx_a[i], pdi_a[i], mdi_a[i]
        if None not in (a_i, p_i, m_i) and a_i >= INDP("ADX_TH") and p_i != m_i:
            s["ADX"] = 1 if p_i > m_i else -1
        # v7.0 analyzer 升权：MA20/60 趋势状态（v3.3 全A实证 IC 0.228，
        # 与 daily_pick_score 同口径并入买卖点评分）
        m60 = ma60[i] if i < len(ma60) else None
        if m20 and m20p and m60 and c > 0 and m60 > 0:
            if c > m20 > m60 and m20 > m20p:
                s["MA趋势"] = 2
            elif c < m20 < m60 and m20 < m20p:
                s["MA趋势"] = -2
        # 爆发力：20日动量（10%~35% 强势区加分；≥35% 过热反向减分）
        if i >= 20:
            c20 = rows[i - 20]["close"]
            if c20 and c20 > 0:
                bias20 = c / c20 - 1.0
                if 0.10 <= bias20 < 0.35:
                    s["爆发力"] = 2
                elif 0.05 <= bias20 < 0.10:
                    s["爆发力"] = 1
                elif bias20 >= 0.35:
                    s["爆发力"] = -2
                elif bias20 <= -0.15:
                    s["爆发力"] = -1
        # 量能扩张：5日均量/20日均量 显著放大且收涨
        v20 = sum(vols_d[max(0, i - 20):i]) / max(1, min(20, i))
        if v20 > 0:
            ve = (vols_d[max(0, i - 5):i])
            ve_avg = sum(ve) / max(1, len(ve))
            expansion = ve_avg / v20
            if expansion >= 1.5 and c > cp:
                s["量能"] = 1
            elif expansion >= 1.5 and c < cp:
                s["量能"] = -1
        return s

    start = max(1, n - 1000)
    # 每日原始分只算一次（判定条件与动态权重共用；冷却日也参与训练）
    raw = {}
    for i in range(start, n):
        if None not in (dif[i], dea[i], dif[i - 1], dea[i - 1]):
            raw[i] = _raw_scores(i)

    # ---- 在线训练：每维度「看对率」EWMA + 样本数收缩 ----
    base_w = dict(CFG.IND_W)
    if w_override:
        base_w.update(w_override)
    hits = {d: 0.5 for d in base_w}
    nsamp = {d: 0 for d in base_w}

    def _dyn_w(dim):
        base = base_w.get(dim, 1.0)
        if not CFG.DYN_WEIGHTS:
            return base
        q = hits.get(dim, 0.5) - 0.5           # -0.5 ~ +0.5
        shrink = min(1.0, nsamp.get(dim, 0) / max(1, CFG.DYN_W_WARMUP))
        mult = 1.0 + 4.0 * q * shrink
        return base * max(CFG.DYN_W_MIN, min(CFG.DYN_W_MAX, mult))

    def _wadd(dim, pts):
        return int(round(pts * _dyn_w(dim)))

    out = []
    prev_dir = 0
    cooldown = 0
    H = max(1, int(CFG.DYN_W_HORIZON))
    for i in range(start, n):
        # 1) 结算 i-H 日的维度贡献对错（其结果收盘在第 i 日才可知，因果）
        j = i - H
        if CFG.DYN_WEIGHTS and j >= start:
            pr = raw.get(j)
            cj = rows[j]["close"]
            ci = rows[i]["close"]
            if pr and cj and ci:
                ret = ci / cj - 1
                o = 1 if ret > 0 else (-1 if ret < 0 else 0)
                if o:
                    a = CFG.DYN_W_ALPHA
                    for dim, sv in pr.items():
                        if not sv:
                            continue
                        hit = 1.0 if (1 if sv > 0 else -1) == o else 0.0
                        hits[dim] = (1 - a) * hits[dim] + a * hit
                        nsamp[dim] += 1
        # 2) 冷却期内跳过信号生成（训练不受影响，已在步骤1完成）
        if cooldown > 0:
            cooldown -= 1
            continue
        sc = 0
        for dim, sv in (raw.get(i) or {}).items():
            if sv:
                sc += _wadd(dim, sv)
        day_weak = (weak.get(rows[i]["date"]) is not None
                    and weak[rows[i]["date"]] < CFG.WEAK_IDX_TH)
        th = buy_th + 1 if day_weak else buy_th
        if sc >= th and prev_dir <= 0:
            out.append((i, rows[i]["date"], "BUY",
                        f"多维偏多({sc})" + ("·动态权重" if CFG.DYN_WEIGHTS
                                             else "")))
            prev_dir = 1
            cooldown = rp["cooldown"]
        elif sc <= CFG.SIGNAL_SCORE_SELL and prev_dir >= 0:
            out.append((i, rows[i]["date"], "SELL",
                        f"多维偏空({sc})" + ("·动态权重" if CFG.DYN_WEIGHTS
                                             else "")))
            prev_dir = -1
            cooldown = _sell_cd(rp)
    return out


ALGO_LABEL = {
    "l1_pattern": "L1形态上行概率",
    "l2_ind": "L2同行业+行业ETF",
    "macd": "MACD金叉/死叉",
    "kdj": "KDJ金叉/死叉",
    "rsi": "RSI超买超卖",
    "boll": "布林带回归",
    "ma_trend": "MA20/60趋势",
    "chip_peak": "筹码峰支撑",
    "sector_rot": "板块轮动",
    "vol_ratio": "量比放量",
    "lgbm": "LGBM预测",
    "sm701": "sm701上涨概率",
    "dual_sm701": "双因子(sm701+消融优胜·动态权重)",
    "analog": "异动·全市场相似",
    "ah_premium": "A/H溢价均值回归",
    "composite": "多维评分",
    "studio": "策略工坊·外部策略",
}


# ================= 外部策略引擎：股票策略工坊 JSON（v6.6.0） =================
# 与 stock_strategy_studio/core/indicator_catalog.py 同口径的纯标准库实现：
#   · 支持工坊「自定义策略」全部 42 个技术指标、AND/OR、数值/指标比较、
#     上穿/下穿、区间、较前值上升/下降；
#   · 成交量单位=手；无成交额时用 vol*100*close 估算（VWAP/成交额）；
#   · 信号仍按 T 日收盘生成、T+1 成交，回测口径与本程序一致；
#   · 启用外部策略后不使用风险偏好，改用止损%/止盈%/最长持有显式参数。

def _st_num(value, default=None):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _st_col(rows, key):
    return [float(r.get(key) or 0.0) for r in rows]


def _st_vol(rows):
    return [float(r.get("vol") if r.get("vol") is not None
                  else (r.get("volume") or 0.0)) for r in rows]


def _st_amount(rows):
    out = []
    for r in rows:
        val = r.get("amount")
        if val is None:
            val = (r.get("vol") or 0.0) * 100.0 * (r.get("close") or 0.0)
        out.append(float(val or 0.0))
    return out


def _st_roll(vals, n, fn):
    """pandas rolling(n, min_periods=n) 等价；窗口内 None 则该点 None。"""
    n = max(1, int(n))
    out = [None] * len(vals)
    for i in range(n - 1, len(vals)):
        win = vals[i - n + 1:i + 1]
        if any(v is None for v in win):
            continue
        out[i] = fn(win)
    return out


def _st_mean(vals):
    return sum(vals) / len(vals) if vals else None


def _st_sma(vals, n):
    return _st_roll(vals, n, _st_mean)


def _st_std(vals):
    """样本标准差（ddof=1），与 pandas Series.rolling().std() 一致。"""
    if len(vals) < 2:
        return None
    m = sum(vals) / len(vals)
    var = sum((v - m) ** 2 for v in vals) / (len(vals) - 1)
    return math.sqrt(var)


def _st_ema(vals, span):
    """pandas ewm(span=..., adjust=False).mean() 等价。"""
    span = max(1, int(span))
    alpha = 2.0 / (span + 1.0)
    out = [None] * len(vals)
    prev = None
    for i, v in enumerate(vals):
        if v is None:
            out[i] = prev
            continue
        prev = v if prev is None else (1.0 - alpha) * prev + alpha * v
        out[i] = prev
    return out


def _st_ewm_alpha(vals, alpha):
    out = [None] * len(vals)
    prev = None
    for i, v in enumerate(vals):
        if v is None:
            out[i] = prev
            continue
        prev = v if prev is None else (1.0 - alpha) * prev + alpha * v
        out[i] = prev
    return out


def _st_true_range(rows):
    high, low, close = _st_col(rows, "high"), _st_col(rows, "low"), \
        _st_col(rows, "close")
    out = []
    for i in range(len(rows)):
        if i == 0:
            out.append(high[i] - low[i])
        else:
            pc = close[i - 1]
            out.append(max(high[i] - low[i], abs(high[i] - pc),
                           abs(low[i] - pc)))
    return out


def _st_ind_change_pct(rows, params):
    close = _st_col(rows, "close")
    out = [None] * len(close)
    for i in range(1, len(close)):
        if close[i - 1]:
            out[i] = (close[i] / close[i - 1] - 1.0) * 100.0
    return out


def _st_ind_amplitude(rows, params):
    high, low, close = _st_col(rows, "high"), _st_col(rows, "low"), \
        _st_col(rows, "close")
    out = [None] * len(rows)
    for i in range(1, len(rows)):
        base = close[i - 1]
        out[i] = (high[i] - low[i]) / (base + 1e-12) * 100.0 if base else None
    return out


def _st_ind_gap(rows, params):
    op, close = _st_col(rows, "open"), _st_col(rows, "close")
    out = [None] * len(rows)
    for i in range(1, len(rows)):
        base = close[i - 1]
        out[i] = (op[i] / (base + 1e-12) - 1.0) * 100.0 if base else None
    return out


def _st_ind_ma(rows, params):
    return _st_sma(_st_col(rows, "close"), int(params["period"]))


def _st_ind_ema(rows, params):
    return _st_ema(_st_col(rows, "close"), int(params["period"]))


def _st_macd_lines(rows, params):
    close = _st_col(rows, "close")
    fast = _st_ema(close, int(params["fast"]))
    slow = _st_ema(close, int(params["slow"]))
    dif = [None if (a is None or b is None) else a - b
           for a, b in zip(fast, slow)]
    dea = _st_ema(dif, int(params["signal"]))
    hist = [None if (a is None or b is None) else (a - b) * 2.0
            for a, b in zip(dif, dea)]
    return dif, dea, hist


def _st_ind_macd_dif(rows, params):
    return _st_macd_lines(rows, params)[0]


def _st_ind_macd_dea(rows, params):
    return _st_macd_lines(rows, params)[1]


def _st_ind_macd_hist(rows, params):
    return _st_macd_lines(rows, params)[2]


def _st_ind_rsi(rows, params):
    close = _st_col(rows, "close")
    gains, losses = [None], [None]
    for i in range(1, len(close)):
        delta = close[i] - close[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    n = int(params["period"])
    avg_gain = _st_sma(gains, n)
    avg_loss = _st_sma(losses, n)
    out = [None] * len(close)
    for i in range(len(close)):
        if avg_gain[i] is None or avg_loss[i] is None:
            continue
        out[i] = 100.0 - 100.0 / (1.0 + avg_gain[i] / (avg_loss[i] + 1e-12))
    return out


def _st_kdj_lines(rows, params):
    n = int(params["n"])
    m1 = max(int(params["m1"]), 1)
    m2 = max(int(params["m2"]), 1)
    high, low, close = _st_col(rows, "high"), _st_col(rows, "low"), \
        _st_col(rows, "close")
    hh = _st_roll(high, n, max)
    ll = _st_roll(low, n, min)
    rsv = [None] * len(rows)
    for i in range(len(rows)):
        if hh[i] is None or ll[i] is None:
            continue
        rsv[i] = (close[i] - ll[i]) / (hh[i] - ll[i] + 1e-12) * 100.0
    k = _st_ewm_alpha(rsv, 1.0 / m1)
    d = _st_ewm_alpha(k, 1.0 / m2)
    j = [None if (a is None or b is None) else 3.0 * a - 2.0 * b
         for a, b in zip(k, d)]
    return k, d, j


def _st_ind_kdj_k(rows, params):
    return _st_kdj_lines(rows, params)[0]


def _st_ind_kdj_d(rows, params):
    return _st_kdj_lines(rows, params)[1]


def _st_ind_kdj_j(rows, params):
    return _st_kdj_lines(rows, params)[2]


def _st_boll_lines(rows, params):
    close = _st_col(rows, "close")
    n = int(params["period"])
    width = float(params["width"])
    mid = _st_sma(close, n)
    std = _st_roll(close, n, _st_std)
    up = [None] * len(close)
    low = [None] * len(close)
    for i in range(len(close)):
        if mid[i] is None or std[i] is None:
            continue
        up[i] = mid[i] + width * std[i]
        low[i] = mid[i] - width * std[i]
    return up, mid, low


def _st_ind_boll_upper(rows, params):
    return _st_boll_lines(rows, params)[0]


def _st_ind_boll_mid(rows, params):
    return _st_boll_lines(rows, params)[1]


def _st_ind_boll_lower(rows, params):
    return _st_boll_lines(rows, params)[2]


def _st_ind_boll_width(rows, params):
    up, mid, low = _st_boll_lines(rows, params)
    return [None if (a is None or b is None or c is None)
            else (a - c) / (b + 1e-12) * 100.0
            for a, b, c in zip(up, mid, low)]


def _st_ind_atr(rows, params):
    return _st_sma(_st_true_range(rows), int(params["period"]))


def _st_ind_atr_pct(rows, params):
    atr = _st_ind_atr(rows, params)
    close = _st_col(rows, "close")
    return [None if v is None else v / (close[i] + 1e-12) * 100.0
            for i, v in enumerate(atr)]


def _st_ind_volume_ma(rows, params):
    return _st_sma(_st_vol(rows), int(params["period"]))


def _st_ind_volume_ratio(rows, params):
    vols = _st_vol(rows)
    n = int(params["period"])
    out = [None] * len(vols)
    for i in range(n, len(vols)):
        base = sum(vols[i - n:i]) / n
        out[i] = vols[i] / (base + 1e-12)
    return out


def _st_ind_obv(rows, params):
    close, vols = _st_col(rows, "close"), _st_vol(rows)
    out = [0.0] * len(rows)
    total = 0.0
    for i in range(len(rows)):
        if i:
            diff = close[i] - close[i - 1]
            total += (1.0 if diff > 0 else -1.0 if diff < 0 else 0.0) \
                * vols[i]
        out[i] = total
    return out


def _st_ind_obv_ma(rows, params):
    return _st_sma(_st_ind_obv(rows, params), int(params["period"]))


def _st_ind_cci(rows, params):
    n = int(params["period"])
    high, low, close = _st_col(rows, "high"), _st_col(rows, "low"), \
        _st_col(rows, "close")
    tp = [(high[i] + low[i] + close[i]) / 3.0 for i in range(len(rows))]
    out = [None] * len(rows)
    for i in range(n - 1, len(rows)):
        win = tp[i - n + 1:i + 1]
        ma = sum(win) / n
        md = sum(abs(v - ma) for v in win) / n
        out[i] = (tp[i] - ma) / (0.015 * md + 1e-12)
    return out


def _st_ind_williams_r(rows, params):
    n = int(params["period"])
    high, low, close = _st_col(rows, "high"), _st_col(rows, "low"), \
        _st_col(rows, "close")
    hh, ll = _st_roll(high, n, max), _st_roll(low, n, min)
    return [None if (hh[i] is None or ll[i] is None)
            else (hh[i] - close[i]) / (hh[i] - ll[i] + 1e-12) * -100.0
            for i in range(len(rows))]


def _st_ind_roc(rows, params):
    close = _st_col(rows, "close")
    n = int(params["period"])
    out = [None] * len(close)
    for i in range(n, len(close)):
        if close[i - n]:
            out[i] = (close[i] / close[i - n] - 1.0) * 100.0
    return out


def _st_ind_momentum(rows, params):
    close = _st_col(rows, "close")
    n = int(params["period"])
    out = [None] * len(close)
    for i in range(n, len(close)):
        out[i] = close[i] - close[i - n]
    return out


def _st_dmi_lines(rows, params):
    n = max(int(params["period"]), 1)
    high, low = _st_col(rows, "high"), _st_col(rows, "low")
    plus_dm, minus_dm = [0.0], [0.0]
    for i in range(1, len(rows)):
        up, down = high[i] - high[i - 1], low[i - 1] - low[i]
        plus_dm.append(up if (up > down and up > 0) else 0.0)
        minus_dm.append(down if (down > up and down > 0) else 0.0)
    tr = _st_true_range(rows)
    alpha = 1.0 / n
    atr_w = _st_ewm_alpha(tr, alpha)
    plus_s = _st_ewm_alpha(plus_dm, alpha)
    minus_s = _st_ewm_alpha(minus_dm, alpha)
    plus_di, minus_di = [None] * len(rows), [None] * len(rows)
    for i in range(len(rows)):
        if atr_w[i] is None:
            continue
        plus_di[i] = 100.0 * plus_s[i] / (atr_w[i] + 1e-12)
        minus_di[i] = 100.0 * minus_s[i] / (atr_w[i] + 1e-12)
    dx = [None] * len(rows)
    for i in range(len(rows)):
        if plus_di[i] is None or minus_di[i] is None:
            continue
        dx[i] = 100.0 * abs(plus_di[i] - minus_di[i]) \
            / (plus_di[i] + minus_di[i] + 1e-12)
    adx = _st_ewm_alpha(dx, alpha)
    return adx, plus_di, minus_di


def _st_ind_adx(rows, params):
    return _st_dmi_lines(rows, params)[0]


def _st_ind_plus_di(rows, params):
    return _st_dmi_lines(rows, params)[1]


def _st_ind_minus_di(rows, params):
    return _st_dmi_lines(rows, params)[2]


def _st_ind_mfi(rows, params):
    n = int(params["period"])
    high, low, close = _st_col(rows, "high"), _st_col(rows, "low"), \
        _st_col(rows, "close")
    vols = _st_vol(rows)
    tp = [(high[i] + low[i] + close[i]) / 3.0 for i in range(len(rows))]
    flow = [tp[i] * vols[i] for i in range(len(rows))]
    pos, neg = [0.0], [0.0]
    for i in range(1, len(rows)):
        delta = tp[i] - tp[i - 1]
        pos.append(flow[i] if delta > 0 else 0.0)
        neg.append(flow[i] if delta < 0 else 0.0)
    pos_sum = _st_roll(pos, n, sum)
    neg_sum = _st_roll(neg, n, sum)
    out = [None] * len(rows)
    for i in range(len(rows)):
        if pos_sum[i] is None or neg_sum[i] is None:
            continue
        out[i] = 100.0 - 100.0 / (1.0 + pos_sum[i] / (neg_sum[i] + 1e-12))
    return out


def _st_ind_bias(rows, params):
    close = _st_col(rows, "close")
    ma = _st_sma(close, int(params["period"]))
    return [None if ma[i] is None else (close[i] - ma[i]) / (ma[i] + 1e-12)
            * 100.0 for i in range(len(rows))]


def _st_ind_psy(rows, params):
    close = _st_col(rows, "close")
    up = [0.0] + [1.0 if close[i] > close[i - 1] else 0.0
                  for i in range(1, len(close))]
    avg = _st_sma(up, int(params["period"]))
    return [None if v is None else v * 100.0 for v in avg]


def _st_ind_vwap(rows, params):
    amount, vols = _st_amount(rows), _st_vol(rows)
    n = int(params["period"])
    a_sum = _st_roll(amount, n, sum)
    v_sum = _st_roll([v * 100.0 for v in vols], n, sum)
    return [None if (a_sum[i] is None or v_sum[i] is None)
            else a_sum[i] / (v_sum[i] + 1e-12) for i in range(len(rows))]


def _st_ind_n_high_prev(rows, params):
    n = int(params["period"])
    high = _st_col(rows, "high")
    out = [None] * len(rows)
    for i in range(n, len(rows)):
        out[i] = max(high[i - n:i])
    return out


def _st_ind_n_low_prev(rows, params):
    n = int(params["period"])
    low = _st_col(rows, "low")
    out = [None] * len(rows)
    for i in range(n, len(rows)):
        out[i] = min(low[i - n:i])
    return out


def _st_ind_range_position(rows, params):
    n = int(params["period"])
    high, low, close = _st_col(rows, "high"), _st_col(rows, "low"), \
        _st_col(rows, "close")
    hh, ll = _st_roll(high, n, max), _st_roll(low, n, min)
    return [None if (hh[i] is None or ll[i] is None)
            else (close[i] - ll[i]) / (hh[i] - ll[i] + 1e-12) * 100.0
            for i in range(len(rows))]


def _st_p(default=20, label="周期", lo=1, hi=500, kind="int"):
    return (("period", label, kind, default, lo, hi),)


_STUDIO_INDICATORS = {
    "close": ("收盘价", "价格", (),
              lambda rows, p: _st_col(rows, "close")),
    "open": ("开盘价", "价格", (), lambda rows, p: _st_col(rows, "open")),
    "high": ("最高价", "价格", (), lambda rows, p: _st_col(rows, "high")),
    "low": ("最低价", "价格", (), lambda rows, p: _st_col(rows, "low")),
    "change_pct": ("涨跌幅", "价格", (), _st_ind_change_pct),
    "amplitude": ("振幅", "价格", (), _st_ind_amplitude),
    "gap_pct": ("跳空幅度", "价格", (), _st_ind_gap),
    "ma": ("简单均线 SMA", "趋势", _st_p(20), _st_ind_ma),
    "ema": ("指数均线 EMA", "趋势", _st_p(20), _st_ind_ema),
    "macd_dif": ("MACD DIF", "趋势",
                 (("fast", "快线", "int", 12, 1, 100),
                  ("slow", "慢线", "int", 26, 2, 200),
                  ("signal", "信号线", "int", 9, 1, 100)),
                 _st_ind_macd_dif),
    "macd_dea": ("MACD DEA", "趋势",
                 (("fast", "快线", "int", 12, 1, 100),
                  ("slow", "慢线", "int", 26, 2, 200),
                  ("signal", "信号线", "int", 9, 1, 100)),
                 _st_ind_macd_dea),
    "macd_hist": ("MACD 柱", "趋势",
                  (("fast", "快线", "int", 12, 1, 100),
                   ("slow", "慢线", "int", 26, 2, 200),
                   ("signal", "信号线", "int", 9, 1, 100)),
                  _st_ind_macd_hist),
    "rsi": ("RSI 相对强弱", "动量", _st_p(14), _st_ind_rsi),
    "kdj_k": ("KDJ K 值", "动量",
              (("n", "N", "int", 9, 1, 100),
               ("m1", "M1", "int", 3, 1, 100),
               ("m2", "M2", "int", 3, 1, 100)), _st_ind_kdj_k),
    "kdj_d": ("KDJ D 值", "动量",
              (("n", "N", "int", 9, 1, 100),
               ("m1", "M1", "int", 3, 1, 100),
               ("m2", "M2", "int", 3, 1, 100)), _st_ind_kdj_d),
    "kdj_j": ("KDJ J 值", "动量",
              (("n", "N", "int", 9, 1, 100),
               ("m1", "M1", "int", 3, 1, 100),
               ("m2", "M2", "int", 3, 1, 100)), _st_ind_kdj_j),
    "boll_upper": ("布林上轨", "波动",
                   _st_p(20) + (("width", "倍宽", "float", 2.0, 0.1, 10.0),),
                   _st_ind_boll_upper),
    "boll_mid": ("布林中轨", "波动",
                 _st_p(20) + (("width", "倍宽", "float", 2.0, 0.1, 10.0),),
                 _st_ind_boll_mid),
    "boll_lower": ("布林下轨", "波动",
                   _st_p(20) + (("width", "倍宽", "float", 2.0, 0.1, 10.0),),
                   _st_ind_boll_lower),
    "boll_width": ("布林带宽", "波动",
                   _st_p(20) + (("width", "倍宽", "float", 2.0, 0.1, 10.0),),
                   _st_ind_boll_width),
    "atr": ("ATR 真实波幅", "波动", _st_p(14), _st_ind_atr),
    "atr_pct": ("ATR 占比", "波动", _st_p(14), _st_ind_atr_pct),
    "volume": ("成交量", "量能", (), lambda rows, p: _st_vol(rows)),
    "amount": ("成交额", "量能", (), lambda rows, p: _st_amount(rows)),
    "volume_ma": ("成交量均线", "量能", _st_p(5), _st_ind_volume_ma),
    "volume_ratio": ("量比", "量能", _st_p(5), _st_ind_volume_ratio),
    "obv": ("OBV 能量潮", "量能", (), _st_ind_obv),
    "obv_ma": ("OBV 均线", "量能", _st_p(20), _st_ind_obv_ma),
    "mfi": ("MFI 资金流量", "量能", _st_p(14), _st_ind_mfi),
    "cci": ("CCI 顺势指标", "动量", _st_p(14), _st_ind_cci),
    "williams_r": ("Williams %R", "动量", _st_p(14), _st_ind_williams_r),
    "roc": ("ROC 变动率", "动量", _st_p(12), _st_ind_roc),
    "momentum": ("Momentum 动量", "动量", _st_p(10), _st_ind_momentum),
    "adx": ("ADX 趋势强度", "趋势", _st_p(14), _st_ind_adx),
    "plus_di": ("+DI 上升方向", "趋势", _st_p(14), _st_ind_plus_di),
    "minus_di": ("-DI 下降方向", "趋势", _st_p(14), _st_ind_minus_di),
    "bias": ("BIAS 乖离率", "趋势", _st_p(6), _st_ind_bias),
    "psy": ("PSY 心理线", "动量", _st_p(12), _st_ind_psy),
    "vwap": ("VWAP 成交量加权价", "量能", _st_p(20), _st_ind_vwap),
    "n_high_prev": ("前 N 日最高", "通道", _st_p(20), _st_ind_n_high_prev),
    "n_low_prev": ("前 N 日最低", "通道", _st_p(20), _st_ind_n_low_prev),
    "range_position": ("区间位置", "通道", _st_p(20), _st_ind_range_position),
}

_STUDIO_OPS = ("gt", "ge", "lt", "le", "cross_above", "cross_below",
               "between", "rising", "falling")
_STUDIO_OP_TEXT = {
    "gt": ">", "ge": "≥", "lt": "<", "le": "≤",
    "cross_above": "上穿", "cross_below": "下穿",
    "rising": "较前值上升", "falling": "较前值下降",
}


def _st_normalize_indicator(raw):
    if not isinstance(raw, dict):
        raise ValueError("指标配置必须是对象")
    key = str(raw.get("indicator", ""))
    spec = _STUDIO_INDICATORS.get(key)
    if spec is None:
        raise ValueError(f"未知指标: {key or '(空)'}")
    raw_params = raw.get("params") or {}
    if not isinstance(raw_params, dict):
        raw_params = {}
    params = {}
    for pkey, _label, kind, default, lo, hi in spec[2]:
        try:
            val = float(raw_params.get(pkey, default))
        except (TypeError, ValueError):
            val = float(default)
        val = max(float(lo), min(float(hi), val))
        params[pkey] = val if kind == "float" else int(val)
    return {"indicator": key, "params": params}


def _st_normalize_condition(raw):
    if not isinstance(raw, dict):
        raise ValueError("条件必须是对象")
    left = _st_normalize_indicator(raw.get("left"))
    op = str(raw.get("op", "gt"))
    if op not in _STUDIO_OPS:
        raise ValueError(f"未知操作符: {op}")
    if op in ("rising", "falling"):
        return {"left": left, "op": op, "right": None}
    right_raw = raw.get("right")
    if op == "between":
        if not isinstance(right_raw, dict):
            raise ValueError("介于区间需要填写下限和上限")
        try:
            low = float(right_raw.get("value"))
            high = float(right_raw.get("value2"))
        except (TypeError, ValueError) as exc:
            raise ValueError("介于区间需要有效的下限和上限") from exc
        if low > high:
            low, high = high, low
        return {"left": left, "op": op,
                "right": {"type": "value", "value": low, "value2": high}}
    if not isinstance(right_raw, dict):
        raise ValueError("当前操作符需要设置比较对象")
    if str(right_raw.get("type", "value")) == "indicator":
        return {"left": left, "op": op,
                "right": {"type": "indicator",
                          **_st_normalize_indicator(right_raw)}}
    try:
        value = float(right_raw.get("value"))
    except (TypeError, ValueError) as exc:
        raise ValueError("比较数值无效") from exc
    return {"left": left, "op": op,
            "right": {"type": "value", "value": value}}


def _st_normalize_definition(raw):
    if not isinstance(raw, dict):
        raise ValueError("策略定义必须是 JSON 对象")
    name = str(raw.get("name", "")).strip()
    if not name:
        raise ValueError("策略名称不能为空")
    entry_raw = raw.get("entry_conditions") or []
    exit_raw = raw.get("exit_conditions") or []
    if not isinstance(entry_raw, list) or not isinstance(exit_raw, list):
        raise ValueError("入场/离场条件必须是列表")
    if len(entry_raw) > STUDIO_MAX_CONDITIONS \
            or len(exit_raw) > STUDIO_MAX_CONDITIONS:
        raise ValueError(f"入场/离场条件最多各 {STUDIO_MAX_CONDITIONS} 条")
    entry_logic = "any" if str(raw.get("entry_logic", "all")) == "any" else "all"
    exit_logic = "any" if str(raw.get("exit_logic", "all")) == "any" else "all"
    slug = str(raw.get("slug", "")).strip()
    return {
        "slug": slug,
        "name": name[:60],
        "description": str(raw.get("description", "")).strip()[:240],
        "entry_logic": entry_logic,
        "exit_logic": exit_logic,
        "entry_conditions": [_st_normalize_condition(c) for c in entry_raw],
        "exit_conditions": [_st_normalize_condition(c) for c in exit_raw],
        "created_at": str(raw.get("created_at") or
                          time.strftime("%Y-%m-%d %H:%M:%S")),
        "updated_at": str(raw.get("updated_at") or
                          time.strftime("%Y-%m-%d %H:%M:%S")),
    }


def _st_describe_indicator(config):
    spec = _STUDIO_INDICATORS.get(config.get("indicator"))
    if spec is None:
        return "未知指标"
    params = config.get("params") or {}
    pieces = [f"{label}={params.get(key, default):g}"
              for key, label, _kind, default, _lo, _hi in spec[2]]
    return spec[0] + (f"({', '.join(pieces)})" if pieces else "")


def _st_describe_condition(condition):
    left = _st_describe_indicator(condition["left"])
    op = condition["op"]
    if op in ("rising", "falling"):
        return f"{left} {_STUDIO_OP_TEXT[op]}"
    right = condition.get("right") or {}
    if op == "between":
        return (f"{left} 介于 {float(right.get('value', 0)):g} ~ "
                f"{float(right.get('value2', 0)):g}")
    if right.get("type") == "indicator":
        return f"{left} {_STUDIO_OP_TEXT[op]} {_st_describe_indicator(right)}"
    return f"{left} {_STUDIO_OP_TEXT[op]} {float(right.get('value', 0)):g}"


def studio_describe_definition(definition):
    if not definition:
        return ""
    entry = [_st_describe_condition(c)
             for c in (definition.get("entry_conditions") or [])]
    exit_ = [_st_describe_condition(c)
             for c in (definition.get("exit_conditions") or [])]
    entry_join = " 或 " if definition.get("entry_logic") == "any" else " 且 "
    exit_join = " 或 " if definition.get("exit_logic") == "any" else " 且 "
    lines = [definition.get("description") or definition.get("name", "")]
    lines.append("入场: " + (entry_join.join(entry) if entry else "未设置"))
    lines.append("离场: " + (exit_join.join(exit_) if exit_ else "未设置"))
    return "\n".join(lines)


def _st_series(rows, config, cache):
    key = json.dumps(config, sort_keys=True, ensure_ascii=False)
    if key in cache:
        return cache[key]
    spec = _STUDIO_INDICATORS.get(config.get("indicator"))
    if spec is None:
        raise ValueError(f"未知指标: {config.get('indicator')}")
    vals = spec[3](rows, config.get("params") or {})
    vals = [_st_num(v) for v in vals]
    cache[key] = vals
    return vals


def _st_eval_condition(rows, condition, cache):
    left = _st_series(rows, condition["left"], cache)
    op = condition["op"]
    out = [False] * len(rows)
    if op in ("rising", "falling"):
        for i in range(1, len(rows)):
            if left[i] is None or left[i - 1] is None:
                continue
            out[i] = left[i] > left[i - 1] if op == "rising" \
                else left[i] < left[i - 1]
        return out
    right = condition.get("right") or {}
    if op == "between":
        low = float(right.get("value", 0.0))
        high = float(right.get("value2", 0.0))
        return [v is not None and low <= v <= high for v in left]
    if right.get("type") == "indicator":
        right_vals = _st_series(rows, right, cache)
    else:
        scalar = float(right.get("value", 0.0))
        right_vals = [scalar] * len(rows)
    for i in range(len(rows)):
        cur = left[i]
        rv = right_vals[i]
        if cur is None or rv is None:
            continue
        if op == "gt":
            out[i] = cur > rv
        elif op == "ge":
            out[i] = cur >= rv
        elif op == "lt":
            out[i] = cur < rv
        elif op == "le":
            out[i] = cur <= rv
        elif op == "cross_above":
            out[i] = i > 0 and left[i - 1] is not None \
                and right_vals[i - 1] is not None \
                and cur > rv and left[i - 1] <= right_vals[i - 1]
        elif op == "cross_below":
            out[i] = i > 0 and left[i - 1] is not None \
                and right_vals[i - 1] is not None \
                and cur < rv and left[i - 1] >= right_vals[i - 1]
    return out


def _st_condition_signal(rows, conditions, logic, cache):
    if not conditions:
        return [False] * len(rows), [], []
    matrix = [_st_eval_condition(rows, cond, cache) for cond in conditions]
    descriptions = [_st_describe_condition(cond) for cond in conditions]
    if logic == "any":
        signal = [any(matrix[k][i] for k in range(len(matrix)))
                  for i in range(len(rows))]
    else:
        signal = [all(matrix[k][i] for k in range(len(matrix)))
                  for i in range(len(rows))]
    return signal, matrix, descriptions


def studio_signals(rows, definition):
    """工坊规则 → [(i, date, BUY/SELL, reason)]，按持仓状态过滤重复信号。"""
    if not rows or not definition:
        return []
    cache = {}
    entry, entry_mat, entry_desc = _st_condition_signal(
        rows, definition.get("entry_conditions") or [],
        definition.get("entry_logic", "all"), cache)
    exit_, exit_mat, exit_desc = _st_condition_signal(
        rows, definition.get("exit_conditions") or [],
        definition.get("exit_logic", "all"), cache)

    def _reason(matrix, descriptions, logic, i):
        hits = [desc for desc, col in zip(descriptions, matrix) if col[i]]
        if not hits:
            return "外部策略"
        return (" 或 " if logic == "any" else " 且 ").join(hits)

    out = []
    in_pos = False
    for i, row in enumerate(rows):
        if not in_pos and entry[i]:
            out.append((i, row.get("date", ""), "BUY",
                        _reason(entry_mat, entry_desc,
                                definition.get("entry_logic", "all"), i)))
            in_pos = True
        elif in_pos and exit_[i]:
            out.append((i, row.get("date", ""), "SELL",
                        _reason(exit_mat, exit_desc,
                                definition.get("exit_logic", "all"), i)))
            in_pos = False
    return out


def _sig_studio(rows, definition=None, **_kw):
    return studio_signals(rows, definition) if definition else []


def _studio_definition_path(slug):
    if not STUDIO_SLUG_RE.match(str(slug or "")):
        return ""
    return os.path.join(STUDIO_STORE, f"{slug}.json")


def studio_list_strategies():
    """列出已导入的外部策略（按名称排序；损坏文件跳过并记日志）。"""
    try:
        os.makedirs(STUDIO_STORE, exist_ok=True)
    except OSError:
        return []
    out = []
    for name in sorted(os.listdir(STUDIO_STORE)):
        if not name.endswith(".json") or name.startswith("."):
            continue
        path = os.path.join(STUDIO_STORE, name)
        stem = os.path.splitext(name)[0]
        try:
            with open(path, encoding="utf-8-sig") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("JSON 根节点必须是对象")
            raw["slug"] = stem      # 文件名即存储 slug，避免内外 ID 不一致
            definition = _st_normalize_definition(raw)
            if not STUDIO_SLUG_RE.match(definition["slug"]):
                raise ValueError("slug 无效")
            definition["_path"] = path
            out.append(definition)
        except Exception as exc:
            log.warning("外部策略载入失败 %s: %s", name, exc)
    out.sort(key=lambda d: (d.get("name", ""), d.get("slug", "")))
    return out


def studio_get_definition(slug):
    path = _studio_definition_path(slug)
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8-sig") as f:
            raw = json.load(f)
        raw.setdefault("slug", slug)
        definition = _st_normalize_definition(raw)
        if definition["slug"] != slug:
            definition["slug"] = slug
        return definition
    except Exception as exc:
        log.warning("外部策略读取失败 %s: %s", slug, exc)
        return None


def studio_import_files(paths):
    """导入工坊 JSON（文件或目录）。返回 (成功定义列表, 错误列表)。

    复制到 studio_strategies/<slug>.json；同 slug 覆盖（便于工坊改版后重导）。
    """
    try:
        os.makedirs(STUDIO_STORE, exist_ok=True)
    except OSError as exc:
        return [], [f"无法创建 {STUDIO_STORE}: {exc}"]
    files = []
    for raw in paths or []:
        path = os.path.abspath(str(raw))
        if os.path.isdir(path):
            files.extend(os.path.join(path, n)
                         for n in sorted(os.listdir(path))
                         if n.lower().endswith(".json")
                         and not n.startswith("."))
        elif os.path.isfile(path) and path.lower().endswith(".json"):
            files.append(path)
    imported, errors = [], []
    for path in files:
        try:
            with open(path, encoding="utf-8-sig") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("JSON 根节点必须是对象")
            definition = _st_normalize_definition(raw)
            slug = definition.get("slug") or ""
            if not STUDIO_SLUG_RE.match(slug):
                stem = os.path.splitext(os.path.basename(path))[0]
                slug = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_")
                if not STUDIO_SLUG_RE.match(slug):
                    slug = "custom_" + time.strftime("%Y%m%d_%H%M%S")
            definition["slug"] = slug
            target = _studio_definition_path(slug)
            temp = target + ".tmp"
            with open(temp, "w", encoding="utf-8") as f:
                json.dump(definition, f, ensure_ascii=False, indent=2)
            os.replace(temp, target)
            imported.append(definition)
        except Exception as exc:
            errors.append(f"{os.path.basename(path)}: {exc}")
    return imported, errors


def studio_delete_strategy(slug):
    path = _studio_definition_path(slug)
    if not path:
        return False
    try:
        if os.path.isfile(path):
            os.remove(path)
            return True
    except OSError as exc:
        log.warning("删除外部策略失败 %s: %s", slug, exc)
    return False


def studio_active_strategy():
    """当前启用的外部策略记录；未启用/文件缺失返回 None。"""
    slug = (CFG.STUDIO_ACTIVE or "").strip()
    if not slug:
        return None
    definition = studio_get_definition(slug)
    if not definition:
        log.warning("外部策略不存在或损坏: %s（回退内置消融）", slug)
        return None
    params = dict(CFG.RISK_PARAMS.get("稳健", {}))
    params.update({
        "stop_loss_pct": float(CFG.STUDIO_STOP_LOSS or 0.0),
        "take_profit_pct": float(CFG.STUDIO_TAKE_PROFIT or 0.0),
        "max_hold_days": int(CFG.STUDIO_MAX_HOLD or 0),
        "use_atr_stop": False,
    })
    return {
        "algo": "studio",
        "mode": "外部策略",
        "params": params,
        "label": f"策略工坊·{definition['name']}",
        "definition": definition,
        "ts": time.time(),
    }


# ---- 策略工坊按市场绑定（v6.6.5）：ini [studio] bind_hk/us/futures/crypto ----
_STUDIO_BIND_KEYS = {"hk": "bind_hk", "us": "bind_us",
                     "futures": "bind_futures", "crypto": "bind_crypto"}


def _load_studio_binds():
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        out = {}
        for mk, key in _STUDIO_BIND_KEYS.items():
            out[mk] = (cp.get("studio", key, fallback="") or "").strip()
        return out
    except Exception:
        return {}


def studio_bound_strategy(market):
    """该市场绑定的策略工坊策略（未绑定/文件缺失返回 None）。

    多市场策略链最高优先级：绑定 > sm701 直出（hk/us/fut）> 默认多维。"""
    if market not in _STUDIO_BIND_KEYS:
        return None
    slug = _load_studio_binds().get(market) or ""
    if not slug:
        return None
    definition = studio_get_definition(slug)
    if not definition:
        return None
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")

        def gf(key, dflt):
            try:
                return float(cp.get("studio", key, fallback=dflt))
            except (ValueError, TypeError):
                return dflt
        params = dict(CFG.RISK_PARAMS.get("稳健", {}))
        params.update({
            "stop_loss_pct": gf(f"stop_loss_pct_{market}", 5.0),
            "take_profit_pct": gf(f"take_profit_pct_{market}", 0.0),
            "max_hold_days": int(gf(f"max_hold_days_{market}", 0)),
            "use_atr_stop": False,
        })
    except Exception:
        params = dict(CFG.RISK_PARAMS.get("稳健", {}))
        params["use_atr_stop"] = False
    return {
        "algo": "studio", "mode": "外部策略",
        "params": params,
        "label": f"策略工坊·{definition['name']}·{_MARKET_LABELS.get(market, market)}",
        "definition": definition, "ts": time.time(),
    }


def studio_bind_market(market, slug):
    """把工坊策略绑定到市场（slug 空串=解绑），写 ini 并立即生效。"""
    if market not in _STUDIO_BIND_KEYS:
        return
    try:
        cp = configparser.ConfigParser()
        cp.read(INI_PATH, encoding="utf-8")
        if not cp.has_section("studio"):
            cp.add_section("studio")
        cp.set("studio", _STUDIO_BIND_KEYS[market], (slug or "").strip())
        _write_ini_atomic(cp)
    except Exception:
        log.exception("工坊策略绑定保存失败 %s", market)




def _px_distances(rets, cur, W):
    """滑窗z-normalize后与cur的欧氏距离：返回数组（窗口k=rets[k:k+W]）。
    numpy可用时向量化（快约50倍），否则退回纯Python循环。"""
    n = len(rets)
    if n < W:
        return []
    if np is not None:
        a = np.asarray(rets, dtype=np.float64)
        wins = np.lib.stride_tricks.sliding_window_view(a, W)
        mu = wins.mean(axis=1, keepdims=True)
        sd = wins.std(axis=1, keepdims=True)
        zn = (wins - mu) / np.maximum(sd, 1e-12)
        d = np.sqrt(((zn - np.asarray(cur)) ** 2).sum(axis=1))
        return d.tolist()
    out = []
    for k in range(n - W + 1):
        w = znorm(rets[k:k + W])
        out.append(math.sqrt(sum((a - b) ** 2 for a, b in zip(cur, w))))
    return out


def _sig_l1_pattern(rows, W=None, step=5, up_th=0.6, dn_th=0.4):
    """L1形态信号：每隔step日做一次自身历史形态匹配（只用该日以前数据），
    Top-K样本次日上行概率≥60%→BUY，≤40%→SELL。"""
    W = W or W_WINDOW
    closes = [r["close"] for r in rows]
    rets = logret(closes)
    if len(rets) < 2 * W + 3:
        return []
    out = []
    for i in range(W, len(rets) - W + 1, step):
        cur = znorm(rets[i - W:i])
        d_arr = _px_distances(rets[:i], cur, W)   # 仅用 i 以前窗口（防前视）
        cand = [(d_arr[k], k) for k in range(len(d_arr))
                if k + W <= i - W]                # 样本窗口完整结束于 i 之前
        if len(cand) < 6:
            continue
        cand.sort()
        tops = cand[:CFG.TOPK]
        ups = tot = 0
        for _, k in tops:
            j = k + W                              # 窗口次日起算结果
            if j < len(rows) - 1:
                tot += 1
                if rows[j + 1]["close"] > rows[j]["close"]:
                    ups += 1
        if tot < 5:
            continue
        p = ups / tot
        if p >= up_th:
            out.append((i, rows[i]["date"], "BUY",
                        f"L1形态上行{p*100:.0f}%"))
        elif p <= dn_th:
            out.append((i, rows[i]["date"], "SELL",
                        f"L1形态上行{p*100:.0f}%"))
    return out


# ---- v6.1 消融新增信号源：筹码峰 / 板块轮动（本地计算，AI 不参与）----

# 注意：与上面的 _SECTOR_CACHE（个股板块上下文缓存）区分，勿重名
_SECTOR_MOM_CACHE = {"ts": 0.0, "data": None}


_SECTOR_L2_CACHE = {"ts": 0.0, "data": None}

# 行业名与 ETF 简称匹配时要去掉的发行商后缀/噪声词
_ETF_VENDOR = ("ETF", "基金", "国泰", "华夏", "华宝", "易方达", "南方", "广发",
               "嘉实", "富国", "汇添富", "银华", "工银", "博时", "天弘", "华安",
               "招商", "鹏华", "建信", "景顺", "中欧", "万家", "摩根", "国联安",
               "中证", "上证", "深证", "指数", "LOF", "联接")


def _match_industry_etf(ind_names, etf_names):
    """行业 → 行业ETF 代码的启发式匹配（v6.1.3）。

    规则：ETF 名称去掉发行商/指数噪声词后，与行业名（去掉 Ⅱ/Ⅲ 后缀）互相包含，
    取名称最长的匹配（更具体）。返回 {industry: etf_code}。"""
    def norm(s):
        t = s or ""
        for w in _ETF_VENDOR:
            t = t.replace(w, "")
        return t.replace("Ⅱ", "").replace("Ⅲ", "").strip()
    out = {}
    for ind in ind_names:
        ni = norm(ind)
        if len(ni) < 2:
            continue
        best, best_len = None, -1
        for code, name in etf_names.items():
            ne = norm(name)
            if len(ne) < 2:
                continue
            if (ni in ne or ne in ni) and len(ne) > best_len:
                best, best_len = code, len(ne)
        if best:
            out[ind] = best
    return out


def sector_l2_series(max_age=1800):
    """L2 参照序列（同行业 + 行业ETF）（v6.1.3）。

    每个行业构造一条「行业指数」日收盘序列，优先用**同名行业ETF**（可直接交易、
    无成分股停牌噪声）；找不到匹配 ETF 时用**同行业个股等权收益累乘**合成。
    返回 (cal, {industry: close数组(归一化到首个有效值)}, {industry: etf_code或''})，
    仅用截至当日数据（因果）。"""
    now = time.time()
    if (_SECTOR_L2_CACHE["data"] is not None
            and now - _SECTOR_L2_CACHE["ts"] < max_age):
        return _SECTOR_L2_CACHE["data"]
    codes, cal, C, V = tier_load_panel()
    with db_conn() as conn:
        info = {c2: ((n or ""), (i or "")) for c2, n, i in
                conn.execute("select code,name,industry from stocks")}
    idx_of = {c: k for k, c in enumerate(codes)}
    groups, etf_names = {}, {}
    for k, code in enumerate(codes):
        nm, ind = info.get(code, ("", ""))
        if _is_etf(code):
            if nm:
                etf_names[code] = nm
            continue
        if ind:
            groups.setdefault(ind, []).append(k)
    ind_etfs = _match_industry_etf(list(groups), etf_names)
    series, used_etf = {}, {}
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for ind, ks in groups.items():
            if len(ks) < 3:
                continue
            etf = ind_etfs.get(ind)
            if etf is not None:
                ei = idx_of.get(etf)
                if ei is not None:
                    arr = C[ei, :].astype(float)
                    fin = np.isfinite(arr) & (arr > 0)
                    if int(fin.sum()) >= 60:
                        base = arr[fin][0]
                        series[ind] = arr / base
                        used_etf[ind] = etf
                        continue
            # 回退：同行业个股等权收益累乘合成
            sub = C[ks, :].astype(float)
            with np.errstate(invalid="ignore", divide="ignore"):
                r = np.where(sub[:, :-1] > 0, sub[:, 1:] / sub[:, :-1] - 1.0,
                             np.nan)
            r = np.hstack([np.full((len(ks), 1), np.nan), r])
            m = np.nanmean(r, axis=0)
            m = np.where(np.isfinite(m), m, 0.0)
            series[ind] = np.cumprod(1.0 + m)
            used_etf[ind] = ""
    _SECTOR_L2_CACHE["data"] = (cal, series, used_etf)
    _SECTOR_L2_CACHE["ts"] = now
    return _SECTOR_L2_CACHE["data"]


def _sig_l2_industry(rows, industry="", step=3, **_kw):
    """L2 信号（同行业 + 行业ETF，v6.1.3）：

    用行业的「行业指数」（优先同名行业ETF）做择时——
    · BUY：行业指数在 MA20 上方 **且** 行业 5 日动量 > 0（行业走强）；
    · SELL：行业指数在 MA20 下方 **且** 行业 5 日动量 < 0（行业转弱）。
    即「同行业/行业ETF 先转强，再买该行业个股」，与 `sector_rot`（行业之间比强弱）
    互补：L2 看**行业自身的时序趋势**，sector_rot 看**横截面排名**。"""
    if not industry:
        return []
    try:
        cal, series, _used = sector_l2_series()
    except Exception:
        return []
    arr = series.get(industry)
    if arr is None or len(arr) < 25:
        return []
    ma20 = np.full(len(arr), np.nan)
    ma20[19:] = np.convolve(arr, np.ones(20) / 20.0, "valid")
    r5 = np.full(len(arr), np.nan)
    r5[5:] = arr[5:] / arr[:-5] - 1.0
    didx = {d: i for i, d in enumerate(cal)}
    out = []
    for i in range(5, len(rows), step):
        j = didx.get(rows[i].get("date"))
        if j is None or j < 20:
            continue
        up = np.isfinite(ma20[j]) and arr[j] > ma20[j]
        dn = np.isfinite(ma20[j]) and arr[j] < ma20[j]
        if up and np.isfinite(r5[j]) and r5[j] > 0:
            out.append((i, rows[i]["date"], "BUY", "行业(ETF)走强"))
        elif dn and np.isfinite(r5[j]) and r5[j] < 0:
            out.append((i, rows[i]["date"], "SELL", "行业(ETF)转弱"))
    return out


def sector_mom_series(max_age=1800):
    """行业5日动量序列（面板 numpy 一次构建并缓存）：
    返回 (cal, {industry: r5数组}, 全行业中位r5数组)，仅用截至当日数据。"""
    now = time.time()
    if (_SECTOR_MOM_CACHE["data"] is not None
            and now - _SECTOR_MOM_CACHE["ts"] < max_age):
        return _SECTOR_MOM_CACHE["data"]
    codes, cal, C, V = tier_load_panel()
    with db_conn() as conn:
        ind_of = {c2: (i or "") for c2, i in
                  conn.execute("select code,industry from stocks")}
    r5 = np.full_like(C, np.nan)
    r5[:, 5:] = C[:, 5:] / C[:, :-5] - 1.0
    groups = {}
    for k, code in enumerate(codes):
        if _is_etf(code):
            continue          # 板块轮动用个股行业，ETF 不参与（避免伪"ETF行业"）
        ind = ind_of.get(code)
        if ind:
            groups.setdefault(ind, []).append(k)
    import warnings
    series = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for ind, ks in groups.items():
            if len(ks) < 3:
                continue
            series[ind] = np.nanmean(r5[ks, :], axis=0)
        med5 = (np.nanmedian(np.vstack(list(series.values())), axis=0)
                if series else np.full(len(cal), np.nan))
    _SECTOR_MOM_CACHE["data"] = (cal, series, med5)
    _SECTOR_MOM_CACHE["ts"] = now
    return _SECTOR_MOM_CACHE["data"]


def _is_finite(x):
    try:
        return math.isfinite(x)
    except (TypeError, ValueError):
        return False


def _chip_feats_py(rows, start_idx, params=None):
    """内置纯 Python 筹码因子引擎（口径同 factor_lab.chips，因果）。

    价格网格摊分成交量、按换手率衰减演化；局部峰中取筹码最重者作为
    支撑/压力（无峰退化最密集 bin）。返回 (feats, valid)，feats[i] =
    (支撑距离, 压力距离, 获利占比)，valid[i] 标记输出窗口内的有效日；
    不足 30 根或热身段不足返回全空。不依赖 factor_lab / numpy。"""
    p = {"nbin": 200, "decay_a": 0.02, "cap": 0.20, "floor": 0.002,
         "prom": 0.0}
    if params:
        p.update(params)
    nbin = int(p["nbin"])
    nan = float("nan")
    n_all = len(rows)
    feats = [(nan, nan, nan)] * n_all
    valid = [False] * n_all
    keep = [i for i, b in enumerate(rows)
            if b.get("vol") and b.get("low") and b["low"] > 0
            and b.get("high") and b["high"] >= b["low"]]
    if len(keep) < 30 or start_idx < 30:
        return feats, valid
    bars = [rows[i] for i in keep]
    base = [b for i, b in zip(keep, bars) if i < start_idx]
    if not base:
        return feats, valid
    lo = min(b["low"] for b in base)
    hi = max(b["high"] for b in base)
    if hi <= lo:
        return feats, valid
    step = (hi - lo) / nbin
    mids = [lo + step * (j + 0.5) for j in range(nbin + 1)]
    chips = [0.0] * (nbin + 1)
    med_vol = sorted(b["vol"] for b in base)[len(base) // 2] or 1.0
    a, cap, floor, prom = (p["decay_a"], p["cap"], p["floor"], p["prom"])
    for k, b in enumerate(bars):
        i = keep[k]
        t = min(cap, max(floor, a * (b["vol"] / med_vol)))
        d = 1.0 - t
        chips = [v * d for v in chips]
        b_lo = min(nbin, max(0, int((b["low"] - lo) / step)))
        b_hi = min(nbin, max(0, int((b["high"] - lo) / step)))
        if b_hi <= b_lo:
            chips[b_hi] += b["vol"]
        else:
            per = b["vol"] / (b_hi - b_lo + 1)
            for j in range(b_lo, b_hi + 1):
                chips[j] += per
        if i < start_idx:
            continue
        tot = 0.0
        for v in chips:
            tot += v
        if tot <= 0:
            continue
        c = b["close"]
        valid[i] = True
        thr = prom * max(chips)
        pk_mid, pk_mass = [], []
        prev, cur = chips[0], chips[1]
        for j in range(1, nbin):
            nxt = chips[j + 1]
            if cur > prev and cur >= nxt and cur > thr:
                pk_mid.append(mids[j])
                pk_mass.append(cur)
            prev, cur = cur, nxt
        sup = res = nan
        best = -1.0
        for m, v in zip(pk_mid, pk_mass):
            if m < c and v > best:
                best, sup = v, m
        if best < 0:
            for m, v in zip(mids, chips):
                if m < c and v > best:
                    best, sup = v, m
        best = -1.0
        for m, v in zip(pk_mid, pk_mass):
            if m >= c and v > best:
                best, res = v, m
        if best < 0:
            for m, v in zip(mids, chips):
                if m >= c and v > best:
                    best, res = v, m
        profit = 0.0
        for m, v in zip(mids, chips):
            if m <= c:
                profit += v
        profit /= tot
        feats[i] = (-(c - sup) / c if _is_finite(sup) else nan,
                    -(res - c) / c if _is_finite(res) else nan,
                    profit)
    return feats, valid


def _sig_chip_peak(rows, **_kw):
    """筹码峰信号：贴近峰支撑企稳（获利盘<35%）→BUY；
    获利盘过重(>90%)或跌破支撑(>0.5%)→SELL。内置筹码引擎（因果）。"""
    try:
        feats, valid = _chip_feats_py(rows, min(250, len(rows) // 4))
    except Exception:
        return []
    out = []
    for i, r in enumerate(rows):
        if not valid[i]:
            continue
        sup_dist, _res_dist, profit = feats[i]
        if not _is_finite(profit):
            continue
        if _is_finite(sup_dist) and profit < 0.35 and sup_dist > -0.04:
            out.append((i, r["date"], "BUY", "筹码峰支撑企稳"))
        elif profit > 0.90 or (_is_finite(sup_dist) and sup_dist > 0.005):
            out.append((i, r["date"], "SELL", "获利盘过重/跌破筹码峰"))
    return out


def _sig_sector_rot(rows, industry="", step=3, **_kw):
    """板块轮动信号：行业5日动量>全行业中位 且个股5日为正 → BUY；
    行业动量落后且个股5日转负 → SELL。"""
    if not industry:
        return []
    try:
        cal, series, med5 = sector_mom_series()
    except Exception:
        return []
    arr = series.get(industry)
    if arr is None:
        return []
    didx = {d: i for i, d in enumerate(cal)}
    closes = [r.get("close") or 0.0 for r in rows]
    out = []
    for i in range(5, len(rows), step):
        j = didx.get(rows[i].get("date"))
        if j is None or not np.isfinite(arr[j]) or not np.isfinite(med5[j]):
            continue
        if not closes[i - 5]:
            continue
        sr5 = closes[i] / closes[i - 5] - 1.0
        if arr[j] > med5[j] and sr5 > 0.01:
            out.append((i, rows[i]["date"], "BUY", "板块动量领先"))
        elif arr[j] < med5[j] and sr5 < 0:
            out.append((i, rows[i]["date"], "SELL", "板块动量落后"))
    return out


def _sig_vol_ratio(rows, **_kw):
    """量比信号：近5日均量/前15日均量。

    放量（≥1.5）首次跨越 1.2 阈值且收阳 → BUY；
    缩量（≤0.5）或 放量（≥2.0）收阴 → SELL。仅用截至当日的 vol_ratio_at（因果）。"""
    vols = [r.get("vol") or 0.0 for r in rows]
    out = []
    for i in range(19, len(rows)):
        vr = vol_ratio_at(vols, i)
        prev = vol_ratio_at(vols, i - 1)
        if vr is None or prev is None:
            continue
        c, pc = rows[i]["close"], rows[i - 1]["close"]
        if vr >= 1.5 and prev < 1.2 and c > pc:
            out.append((i, rows[i]["date"], "BUY", f"量比放量{vr:.2f}"))
        elif (vr <= 0.5 or (vr >= 2.0 and c < pc)) and c < pc:
            out.append((i, rows[i]["date"], "SELL", f"量能异动{vr:.2f}"))
    return out


# ---- A/H 溢价均值回归（消融候选，v7.5.71）----
# 同一公司 A 股（人民币）与 H 股（港元）双重上市，价差长期均值回归：
# 溢价 = A股收盘(展示价,CNY)/HKD汇率 / H股收盘(HKD) − 1。
# 信号取溢价的滚动 z 分数（近120个溢价观测）：H股在 z≤−1（H 相对
# 低估）时 BUY、z≥+1 时 SELL；A股侧镜像。配对由 stocks 表名称
# 归一唯一匹配自动识别（无配对的股票恒返回 []，不影响其他候选）。
_AH_PAIR_CACHE = {}


def _ah_norm_name(name):
    """配对归一：去括号注记→剥公司尾缀→去「中国」前缀→去行业尾词。
    例：中国平安保险(集团)股份有限公司→平安；中国平安→平安。
    工商银行/中国工商银行→工商银行；中国神华能源股份→神华。"""
    s = re.sub(r"[（(][^）)]*[）)]", "", name or "")
    s = re.sub(r"\s+", "", s)
    _SUFS = ("股份有限公司", "有限责任公司", "控股有限公司",
             "集团股份有限公司", "集团有限公司", "有限公司",
             "股份", "控股", "集团")
    changed = True
    while changed:
        changed = False
        for suf in _SUFS:
            if s.endswith(suf) and len(s) > len(suf):
                s = s[:-len(suf)]
                changed = True
    if s.startswith("中国"):
        s = s[2:]
    for w in ("保险", "能源", "国际", "金融", "实业", "发展"):
        if s.endswith(w) and len(s) > len(w) + 1:
            s = s[:-len(w)]
            break
    return s.strip()


def _ah_pair_map():
    """{full_code: 配对 full_code}（H↔A 双向），进程内缓存（stocks 表
    内容签名变化时自动重建，v7.5.73）。名称归一后唯一匹配才成对
    （多对多/同名歧义不配对，宁缺毋滥）。"""
    try:
        with db_conn() as conn:
            _sig_row = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(rowid),0) FROM stocks"
            ).fetchone()
        _sig = tuple(_sig_row) if _sig_row else None
    except Exception:
        _sig = None
    if _AH_PAIR_CACHE and _AH_PAIR_CACHE.get("__sig__") == _sig:
        return _AH_PAIR_CACHE
    _AH_PAIR_CACHE.pop("__sig__", None)
    _AH_PAIR_CACHE.clear()
    if _sig is not None:
        _AH_PAIR_CACHE["__sig__"] = _sig
    try:
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT code, name FROM stocks WHERE "
                "code LIKE 'hk%' OR code LIKE 'sh%' "
                "OR code LIKE 'sz%' OR code LIKE 'bj%'").fetchall()
    except Exception:
        return _AH_PAIR_CACHE
    hk, cn = {}, {}
    for code, name in rows:
        n = _ah_norm_name(name)
        if not n:
            continue
        (hk if code.startswith("hk") else cn).setdefault(n, []) \
            .append(code)
    for n, hcodes in hk.items():
        ccodes = cn.get(n) or []
        # 库内同名双份港股代码（hk00941 与 hk80941 同公司两套代码，
        # 源自 sm701 副本库并入）→ 优先标准 5 位代码 hk0xxxx
        h_pref = [c for c in hcodes if re.fullmatch(r"hk0\d{4}", c)]
        if len(h_pref) == 1:
            hcodes = h_pref
        if len(hcodes) == 1 and len(ccodes) == 1:
            _AH_PAIR_CACHE[hcodes[0]] = ccodes[0]
            _AH_PAIR_CACHE[ccodes[0]] = hcodes[0]
    return _AH_PAIR_CACHE


def _sig_ah_premium(rows, full="", **_kw):
    """A/H 溢价均值回归信号：溢价 z 分数（近120观测）越 ±1σ 入场。

    港股侧：溢价低位（z≤−1，H 相对便宜）BUY、溢价高位 SELL；
    A股侧镜像。无 AH 配对/配对行情不可得返回 []（消融中自动落选）。
    汇率 ini [predict] hkd_cny（默认 0.92，港元兑人民币近似）。"""
    full = (full or "").strip().lower()
    if not rows or not full:
        return []
    pair = _ah_pair_map().get(full)
    if not pair:
        return []
    try:
        fx = float(_ai_ini_get("predict", "hkd_cny", "0.92") or 0.92)
        if not (0.5 < fx < 1.5):
            fx = 0.92
    except Exception:
        fx = 0.92
    try:
        prows = get_daily(pair)
    except Exception:
        return []
    pmap = {r.get("date"): float(r["close"]) for r in (prows or [])
            if r.get("date") and r.get("close")}
    if not pmap:
        return []
    is_hk = _market_of(full) == "hk"
    a_code = pair if is_hk else full
    prem = []
    for r in rows:
        # prem 恒以 A(人民币折港元)/H(港元) 定义，与分析侧无关
        if is_hk:
            pa = pmap.get(r.get("date"))    # A 股收盘（CNY）
            ph = r.get("close")             # H 股收盘（HKD）
        else:
            pa = r.get("close")             # A 股收盘（CNY）
            ph = pmap.get(r.get("date"))    # H 股收盘（HKD）
        if pa and ph:
            prem.append((pa / fx) / ph - 1.0)
        else:
            prem.append(None)
    out = []
    prev_zone = 0
    hist = []
    for i, p in enumerate(prem):
        if p is None:
            continue
        hist.append(p)
        if len(hist) < 40:
            continue
        win = hist[-120:]
        mu = sum(win) / len(win)
        var = sum((x - mu) ** 2 for x in win) / len(win)
        sd = math.sqrt(var)
        if sd <= 1e-9:
            continue
        z = (p - mu) / sd
        zone = 1 if z >= 1.0 else (-1 if z <= -1.0 else 0)
        if zone and zone != prev_zone:
            if is_hk:
                if zone < 0:
                    out.append((i, rows[i]["date"], "BUY",
                                f"H股相对低估(溢价z{z:+.1f})"))
                else:
                    out.append((i, rows[i]["date"], "SELL",
                                f"H股溢价偏高(z{z:+.1f})"))
            else:
                if zone > 0:
                    out.append((i, rows[i]["date"], "BUY",
                                f"A股相对低估(溢价z{z:+.1f})"))
                else:
                    out.append((i, rows[i]["date"], "SELL",
                                f"A股溢价偏高(z{z:+.1f})"))
        prev_zone = zone
    return out


# LightGBM 信号（消融候选）：因果——每 50 根在「当日及以前」数据上重训
# LGBMRegressor 预测次日收益；缺库静默回退（不刷错误日志，避免重复触发提示）
_V4_LGBM_ABLATION = {"objective": "regression", "num_leaves": 15,
                     "max_depth": 4, "learning_rate": 0.05,
                     "n_estimators": 100, "min_child_samples": 40,
                     "subsample": 0.8, "subsample_freq": 1,
                     "colsample_bytree": 0.8, "reg_lambda": 1.0,
                     "reg_alpha": 0.0, "random_state": 42, "n_jobs": 1,
                     "verbose": -1}


def _sig_lgbm(rows, **_kw):
    """LightGBM 信号：LGBMRegressor 预测次日收益（因果滚动训练）。
    每 50 根重训一次（仅用当日及以前数据），BUY/SELL 阈值 ±0.5%。
    缺 lightgbm 库静默返回 []，回退到其他候选。"""
    try:
        from lightgbm import LGBMRegressor
    except ImportError:
        return []
    n = len(rows)
    if n < 220:
        return []
    closes = [r["close"] for r in rows]
    vols = [r.get("vol") or 0.0 for r in rows]
    dif_, dea_, _ = calc_macd(closes)
    k_, d_, _ = calc_kdj(rows)
    r6 = calc_rsi(closes, INDP("RSI_SHORT"))
    _, b_up, b_low = calc_boll(closes)
    vr_arr = [vol_ratio_at(vols, k) for k in range(n)]

    def _feats(i):
        if i < 60 or i + 1 >= n:
            return None
        if closes[i] <= 0 or closes[i-5] <= 0 or closes[i-10] <= 0 \
                or closes[i-20] <= 0:
            return None
        ret5 = closes[i] / closes[i-5] - 1
        ret10 = closes[i] / closes[i-10] - 1
        ret20 = closes[i] / closes[i-20] - 1
        if None in (r6[i], dif_[i], dea_[i], k_[i], d_[i],
                    b_up[i], b_low[i]):
            return None
        boll_pct = ((closes[i] - b_low[i]) / (b_up[i] - b_low[i])
                    if b_up[i] > b_low[i] else 0.5)
        return [ret5, ret10, ret20, (r6[i] or 0) / 100, vr_arr[i] or 0,
                boll_pct, (dif_[i] or 0) - (dea_[i] or 0),
                (k_[i] or 0) - (d_[i] or 0)]

    preds = [None] * n
    model = None
    last_train_i = -100
    RETRAIN_EVERY = 50
    for i in range(60, n - 1):
        f = _feats(i)
        if f is None:
            continue
        if model is None or i - last_train_i >= RETRAIN_EVERY:
            X, Y = [], []
            for j in range(60, i):
                fj = _feats(j)
                if fj is None or j + 1 >= n or closes[j] <= 0 \
                        or closes[j + 1] <= 0:
                    continue
                X.append(fj)
                Y.append(closes[j + 1] / closes[j] - 1)
            if len(X) < 100:
                continue
            try:
                model = LGBMRegressor(**_V4_LGBM_ABLATION)
                model.fit(X, Y)
                last_train_i = i
            except Exception:
                log.debug("LGBM 训练失败 %d", i, exc_info=True)
                continue
        try:
            preds[i + 1] = float(model.predict([f])[0])
        except Exception:
            pass

    th_buy, th_sell = 0.005, -0.005
    cooldown = 0
    out = []
    last_dir = 0
    for i in range(60, n):
        p = preds[i]
        if p is None or cooldown > 0:
            if cooldown > 0:
                cooldown -= 1
            continue
        if p > th_buy and last_dir <= 0:
            out.append((i, rows[i]["date"], "BUY",
                        f"LGBM预测{p*100:+.2f}%"))
            last_dir = 1
            cooldown = 3
        elif p < th_sell and last_dir >= 0:
            out.append((i, rows[i]["date"], "SELL",
                        f"LGBM预测{p*100:+.2f}%"))
            last_dir = -1
            cooldown = 3
    return out


def _rank01(vals):
    """带 None 值的横截面 rank（0~1），None 记 0。"""
    m = sum(1 for v in vals if v is not None)
    rk = [0.0] * len(vals)
    if not m:
        return rk
    order = sorted(range(len(vals)),
                   key=lambda i: (vals[i] is not None, vals[i]))
    pos = 0
    for i in order:
        if vals[i] is not None:
            pos += 1
            rk[i] = pos / m
    return rk


def _ablation_pool(cands, min_trades):
    """交易活跃度下限池：优先 >=min_trades，不足降到 3 笔，再不足全量。"""
    pool = [c for c in cands if c["train"].get("trades", 0) >= min_trades]
    if not pool:
        pool = [c for c in cands if c["train"].get("trades", 0) >= 3]
    if not pool:
        pool = list(cands)
    return pool


def _ablation_weights(objective):
    """目标权重：稳健/保守偏胜率+PF+Calmar（v6.4.2 高胜率导向）；激进偏年化+Calmar。

    稳健档只做高胜率：winrate 0.30 + pf 0.30 合计 0.60 主导选型，
    calmar 0.30 保留回撤约束，ann 0.10 不追收益（原 0.45/0.25/0.20/0.10
    偏 Calmar，胜率话语权不足）。保守档经 _pick_one_from_pool 映射到
    同一目标，同步受益；激进档保持偏年化+Calmar 不变。"""
    return ({"calmar": 0.30, "pf": 0.30, "winrate": 0.30, "ann": 0.10}
            if objective == "稳健" else
            {"calmar": 0.30, "pf": 0.20, "winrate": 0.15, "ann": 0.35})


def _ablation_ranks(pool, objective, key="train"):
    """4 指标横截面 rank(0~1) 加权得分（与 pick_ablation_multi 同口径）。
    key="train" 用训练段指标，key="recent" 用近端子窗指标。"""

    def calmar(m):
        return m.get("ann", 0) / max(abs(m.get("mdd", 0.05)), 0.05)

    def pf(m):
        return min(m.get("pf") or 0.0, 5.0)

    def wr(m):
        return m.get("winrate") or 0.0

    def ann(m):
        return m.get("ann") or 0.0

    r = {
        "calmar": _rank01([calmar(c[key]) for c in pool]),
        "pf": _rank01([pf(c[key]) for c in pool]),
        "winrate": _rank01([wr(c[key]) for c in pool]),
        "ann": _rank01([ann(c[key]) for c in pool]),
    }
    w = _ablation_weights(objective)
    return [sum(w[mk] * r[mk][k] for mk in w) for k in range(len(pool))]


def pick_ablation_multi(cands, objective="稳健", min_trades=8):
    """消融多指标结合选优（v6.1，仅用训练集指标，防前视）：
    稳健 = 偏胜率+PF+Calmar（v6.4.2 高胜率导向）；均衡/激进 = 偏年化+Calmar；
    四个指标各自横截面 rank 后加权，避免量纲/单指标过拟合。"""
    pool = _ablation_pool(cands, min_trades)
    if not pool:
        return None
    sc = _ablation_ranks(pool, objective)
    return dict(pool[max(range(len(pool)), key=lambda k: sc[k])])


def pick_ablation_consistent(cands, objective="稳健", min_trades=8,
                             recent_of=None, fallback=True):
    """全窗选优 + 近端子窗一致性（v6.1.5 热修②，防风格切换失配；v6.1.5 热修⑥
    修复数据泄漏：近窗**严格只用训练段末尾** `RECENT_ABL_BARS` 根，
    不含验证段）。

    在全训练窗（`c['train']`，前 75%）和近端子窗（`c['recent']`，训练段末尾
    `RECENT_ABL_BARS` 根）里，各自按同一权重 rank 取前 25%（下限 3 个）；
    两窗同时在前列者中取全窗得分最高。交集为空（近端 regime 与全窗不一致）
    → 回退该档「多维评分」候选；近窗可评估候选 <3 个时视为无法判断，
    按纯全窗选优。

    ⚠ 重要（v6.1.5 热修⑥）：**验证段不参与任何选型门槛**——
    全窗打分仅用训练段，近窗指标取自 `_ablation_recent(rows, sigs, rp, split, ...)`
    即训练段末尾 `split-RECENT_ABL_BARS..split`，不接触验证段。
    旧版本（v6.1.5 热修⑥ 前）docstring 误称「近窗 = 验证段」，已与实现同步。

    recent_of(c) 返回候选的近窗指标 dict（trades>=2），无则 None。
    返回 (picked, note)。"""
    pool = _ablation_pool(cands, min_trades)
    if not pool:
        return None, "无候选"
    full = _ablation_ranks(pool, objective)
    if recent_of is None:
        i = max(range(len(pool)), key=lambda k: full[k])
        return dict(pool[i]), "仅全窗"
    rpool = [i for i, c in enumerate(pool) if recent_of(c)]
    if len(rpool) < 3:
        i = max(range(len(pool)), key=lambda k: full[k])
        return dict(pool[i]), "近窗样本不足，按全窗"
    rs = _ablation_ranks([pool[i] for i in rpool], objective, key="recent")
    kf = max(3, (len(pool) + 3) // 4)
    kr = max(2, (len(rpool) + 3) // 4)
    ftop = set(sorted(range(len(pool)), key=lambda k: -full[k])[:kf])
    rtop = {rpool[j]
            for j in sorted(range(len(rpool)), key=lambda k: -rs[k])[:kr]}
    both = ftop & rtop
    if both:
        i = max(both, key=lambda k: full[k])
        return dict(pool[i]), "全窗+近窗一致"
    if not fallback:
        i = max(range(len(pool)), key=lambda k: full[k])
        return dict(pool[i]), "近窗不一致（未回退）"
    comp = [c for c in pool if c.get("algo") == "composite"]
    if comp:
        cs = _ablation_ranks(comp, objective)
        i = max(range(len(comp)), key=lambda k: cs[k])
        return dict(comp[i]), "近窗不一致→回退多维评分"
    i = max(range(len(pool)), key=lambda k: full[k])
    return dict(pool[i]), "近窗不一致→无多维候选，按全窗"


def _pick_one_from_pool(pool, key):
    """从候选池按某档目标选优（GUI run_ablation 与研究导出共用，口径一致）。

    key: 保守/稳健/激进（买卖点风险档；v6.2.3 起原「高风险」档已删除）；
    保守档限定「保守/稳健参数」候选；
    目标权重：保守/稳健=偏胜率+PF+Calmar（v6.4.2 高胜率导向，见 _ablation_weights），
    激进=偏年化+Calmar。
    交易样本门槛（v6.4.2 稳健严控）：保守/稳健要求训练段 ≥8 笔才可参选
    （防“1~2 笔 100% 胜率”假策略；不足自动回退到 ≥3 笔，再不足全量，
    见 _ablation_pool），激进保持 0（允许低频高赔率）。
    返回 (picked, note)。"""
    if key == "保守":
        p2 = [c for c in pool if c.get("mode") in ("保守", "稳健")]
        if p2:
            pool = p2
    obj = {"激进": "激进"}.get(key, "稳健")
    mt = 8 if key in ("保守", "稳健") else 0
    picked, note = pick_ablation_consistent(
        pool, obj, min_trades=mt, recent_of=lambda c: c.get("recent"))
    if not picked:
        return dict(pool[0]), "回退池内首个"
    return picked, note


def pick_auto_ablation(abl, prefer=None):
    """消融策略自动选择（v7.5.89，设置→消融策略选择=自动选择）。

    不新增拟合/前视，仅从消融结果现有信息选一档：
      1) 首选 abl["recommend"]（本地消融=训练集 Calmar 最优并按高波动股
         规则修正；quant/研究批次=批次推荐档/当前偏好匹配档）；
      2) recommend 缺失/无效 → prefer（默认 CFG.RISK_MODE，auto 时按
         auto_boll_zone 解析）→ 候选池内验证年化最高（缺失用训练年化）→
         首个可用档。
    返回 (mode, candidate_dict) 或 (None, None)。"""
    abl = abl if isinstance(abl, dict) else {}
    cands = abl.get("mode_candidates") or {}
    if not isinstance(cands, dict) or not cands:
        return None, None
    rec = str(abl.get("recommend") or "").strip()
    if rec in ABLATION_MODES and cands.get(rec):
        return rec, cands[rec]
    pref = str(prefer if prefer is not None
               else getattr(CFG, "RISK_MODE", "")).strip()
    if pref == "auto":
        try:
            pref = auto_boll_zone().get("mode") or "稳健"
        except Exception:
            pref = "稳健"
    if pref in ABLATION_MODES and cands.get(pref):
        return pref, cands[pref]
    best_m, best_c, best_score = None, None, None
    for mode in ("保守", "稳健", "激进"):
        c = cands.get(mode)
        if not isinstance(c, dict) or not c:
            continue
        score = None
        for seg in ("val", "train"):
            m = c.get(seg)
            if isinstance(m, dict) and m.get("ann") is not None:
                try:
                    score = float(m["ann"])
                    break
                except (TypeError, ValueError):
                    pass
        if best_c is None or (
                score is not None
                and (best_score is None or score > best_score)):
            best_m, best_c, best_score = mode, c, score
    if best_c is not None:
        return best_m, best_c
    return None, None


def _ablation_pf(trades):
    """由逐笔收益算盈亏比。"""
    gp = sum(x for x in trades if x > 0)
    gl = -sum(x for x in trades if x <= 0)
    return (gp / gl) if gl > 1e-9 else None


# ---- 区间事件回测（信号日收盘成交 + ATR止损/移动止盈，防前视）----

def _bt_events(rows, signals, rp, i0=0, i1=None, atrs=None, trade_out=None,
               arrays=None, detail_out=None):
    """在 rows[i0:i1] 上模拟交易。返回指标dict；交易数不足返回 None。
    早盘信号：信号在 T 日收盘生成，T+1 日收盘执行；止损单用 T-1 日 ATR 设定
    （见 CFG.RISK_PARAMS，各档 ATR/移动止盈参数）。
    rp["use_atr_stop"]=False（外部策略，v6.6.0）时改用显式
    stop_loss_pct/take_profit_pct/max_hold_days。
    atrs 可外部预计算加速。
    arrays（v6.1.3，numpy 加速）：(o,h,l,c) 平行列表，已由调用方从 rows 抽出，
      供批量回测复用，避免每次回测重复做 4×N 次字典取值。
    trade_out（可选 list）：追加逐笔收益率。
    detail_out（可选 list，v6.3.3）：追加逐笔交易明细 dict——
      {entry_i, entry_date, entry_px, exit_i, exit_date, exit_px, ret, reason}；
      末笔未平仓也记一条（exit_i/exit_date 为 None，exit_px=期末收盘，
      reason="持仓中"）。仅在有效回测（平仓≥2）时填充。"""
    i1 = len(rows) if i1 is None else min(i1, len(rows))
    if i1 - i0 < 30:
        return None
    # 早盘信号：执行日 = 信号日 + 1（信号日+1 须落在评估区间内）
    sig_map = {s[0] + 1: s[2] for s in signals if i0 <= s[0] + 1 < i1}
    # ATR(14) 预计算（若未传入）
    if atrs is None:
        atrs = _precompute_atr(rows, i0, i1)
    # OHLC 平行数组（numpy 加速路径：调用方传入；否则就地抽取一次）
    if arrays is not None:
        o_a, h_a, l_a, c_a = arrays
    else:
        o_a = [(r.get("open") or 0.0) for r in rows]
        h_a = [(r.get("high") or 0.0) for r in rows]
        l_a = [(r.get("low") or 0.0) for r in rows]
        c_a = [(r.get("close") or 0.0) for r in rows]
    eq = 1.0
    exec_open = _exec_mode() == "open"
    atr_mult = rp["atr_mult"]
    trail_ratio = rp["trail_ratio"]
    trail_trig = rp["trail_trigger"]
    # 外部策略（v6.6.0）：显式百分比止损/止盈/最长持有（0=不启用）
    pct_exit = rp.get("use_atr_stop") is False
    stop_pct = max(0.0, _st_num(rp.get("stop_loss_pct"), 0.0) or 0.0)
    take_pct = max(0.0, _st_num(rp.get("take_profit_pct"), 0.0) or 0.0)
    max_hold = max(0, int(_st_num(rp.get("max_hold_days"), 0) or 0))
    entry = None
    highest = None
    entry_i = None
    trades = []
    details = []
    curve = []
    sig_get = sig_map.get
    for i in range(i0, i1):
        c = c_a[i]
        h = h_a[i]
        l = l_a[i]
        px_fill = (o_a[i] or c) if exec_open else c
        typ = sig_get(i)
        if entry is not None:
            prev_high = highest
            highest = max(highest, h) if highest else h
            exit_px = None
            exit_reason = ""
            if pct_exit:
                stop_px = entry * (1.0 - stop_pct / 100.0) \
                    if stop_pct > 0 else None
                take_px = entry * (1.0 + take_pct / 100.0) \
                    if take_pct > 0 else None
                if stop_px is not None and l <= stop_px:
                    o_i = o_a[i]
                    exit_px = o_i if (o_i and o_i <= stop_px) else stop_px
                    exit_reason = f"止损 {stop_pct:g}%"
                elif take_px is not None and h >= take_px:
                    o_i = o_a[i]
                    exit_px = o_i if (o_i and o_i >= take_px) else take_px
                    exit_reason = f"止盈 {take_pct:g}%"
                elif max_hold > 0 and entry_i is not None \
                        and (i - entry_i) >= max_hold:
                    exit_px = c
                    exit_reason = f"最长持有 {max_hold} 天"
            else:
                atr_prev = atrs[i - 1] if i > 0 else 0.0
                atr_stop = (entry - atr_mult * atr_prev) if atr_prev > 0 \
                    else entry * 0.95
                trailing = prev_high > entry * trail_trig
                trail_stop = prev_high * trail_ratio if trailing else atr_stop
                if l <= trail_stop:
                    o_i = o_a[i]
                    exit_px = o_i if (o_i and o_i <= trail_stop) \
                        else trail_stop
                    exit_reason = "移动止盈" if trailing else "ATR止损"
            if exit_px is not None:
                trades.append(exit_px / entry - 1)
                eq *= exit_px / entry
                if detail_out is not None:
                    details.append({
                        "entry_i": entry_i, "entry_date": rows[entry_i]["date"],
                        "entry_px": entry,
                        "exit_i": i, "exit_date": rows[i]["date"],
                        "exit_px": exit_px, "ret": exit_px / entry - 1,
                        "reason": exit_reason})
                entry = None
                highest = None
                entry_i = None
        if typ == "BUY" and entry is None and c:
            entry = px_fill
            highest = px_fill         # 成交时点之前的盘中高点不计入
            entry_i = i
        elif typ == "SELL" and entry:
            trades.append(px_fill / entry - 1)
            eq *= px_fill / entry
            if detail_out is not None:
                details.append({
                    "entry_i": entry_i, "entry_date": rows[entry_i]["date"],
                    "entry_px": entry,
                    "exit_i": i, "exit_date": rows[i]["date"],
                    "exit_px": px_fill, "ret": px_fill / entry - 1,
                    "reason": "信号卖出"})
            entry = None
            highest = None
            entry_i = None
        curve.append(eq * (c / entry) if entry else eq)
    if len(trades) < 2:
        return None
    if trade_out is not None:
        trade_out.extend(trades)
    import datetime
    try:
        d0 = datetime.date.fromisoformat(rows[i0]["date"])
        d1 = datetime.date.fromisoformat(rows[i1 - 1]["date"])
        years = max((d1 - d0).days / 365.25, 0.25)
    except Exception:
        years = max((i1 - i0) / 250.0, 0.25)
    if np is not None:
        # numpy 加速：累计峰值/回撤/胜率一次算完
        cur = np.asarray(curve, float)
        tr = np.asarray(trades, float)
        total = float(cur[-1]) if cur.size else 1.0
        wins = int((tr > 0).sum())
        peak = np.maximum.accumulate(cur)
        mdd = float(np.min(cur / peak - 1.0)) if cur.size else 0.0
    else:
        total = curve[-1] if curve else 1.0
        wins = len([t for t in trades if t > 0])
        peak, mdd = 0.0, 0.0
        for v in curve:
            peak = max(peak, v)
            if peak > 0:
                mdd = min(mdd, v / peak - 1)
    ann = total ** (1 / years) - 1 if total > 0 else -1.0
    # v6.1.6：补齐「信号胜率」面板/导出所需字段，与 _bt_simulate 同义
    # （trades 只计已平仓；浮动仓单独给 floating；面板与消融逐项一致）。
    closed = len(trades)
    losses = closed - wins
    floating = (c_a[i1 - 1] / entry - 1.0) if entry else None
    _wins = [t for t in trades if t > 0]
    _loss = [t for t in trades if t <= 0]
    avg_win = (sum(_wins) / len(_wins)) if _wins else 0.0
    avg_loss = (sum(_loss) / len(_loss)) if _loss else 0.0
    if detail_out is not None:
        if entry is not None:
            last_c = c_a[i1 - 1]
            details.append({
                "entry_i": entry_i, "entry_date": rows[entry_i]["date"],
                "entry_px": entry, "exit_i": None, "exit_date": None,
                "exit_px": last_c,
                "ret": (last_c / entry - 1.0) if entry else None,
                "reason": "持仓中"})
        detail_out.extend(details)
    return {"trades": closed, "closed": closed, "wins": wins,
            "losses": losses,
            "winrate": wins / closed if closed else None,
            "total": total - 1, "ann": ann, "mdd": mdd,
            "floating": floating,
            "avg_win": avg_win, "avg_loss": avg_loss,
            "profit_loss": (avg_win / abs(avg_loss) if avg_loss
                            else float("inf")),
            "trades_list": trades,
            "curve": curve, "i0": i0}


RECENT_ABL_BARS = 250       # 选型一致性子窗长度（取训练段末尾，不碰验证段）
ABL_BARS = 1000             # 消融/工具面板回测窗口（与 run_ablation 一致）


def _bt_segments(rows, signals, rp, atrs=None, detail=False):
    """全期/训练/验证三段回测（v6.1.6）：与 `run_ablation` 同引擎（`_bt_events`）
    同切分（val=max(200, n/4)、预计算 ATR），供 GUI 面板与每只股导出复用，
    保证与「策略消融」弹窗的交易/胜率/年化/回撤逐项一致。
    返回 (full, train, val, split)；full 可能为 None（平仓交易 <2）。
    v6.1.8 P1：可外部传入预计算的 atrs（perstock 多档共享，省 ~75% ATR 算量）。
    v6.3.3：detail=True 时每段结果附带 "detail" 逐笔明细（GUI 交易明细子页用）；
    默认 False，批量研究/导出口径与性能不变。"""
    nb = len(rows)
    split = nb - max(200, nb // 4)
    if atrs is None:
        atrs = _precompute_atr(rows, 0, nb)

    def _seg(i0, i1):
        d = [] if detail else None
        m = _bt_events(rows, signals, rp, i0, i1, atrs=atrs, detail_out=d)
        if m is not None and d is not None:
            m["detail"] = d
        return m

    full = _seg(0, nb)
    tr = _seg(0, split) if split >= 30 else None
    va = _seg(split, nb) if nb - split >= 30 else None
    return full, tr, va, split


def _ablation_recent(rows, sigs, rp, n, atrs, arrays=None):
    """近端 regime 回测指标（v6.1.5 热修⑥修复数据泄漏）；交易<2 返回 None。

    参数 `n` 由调用方传**训练段结束位置 split**（不是 len(rows)）：
      `r0 = max(0, n - RECENT_ABL_BARS)`，取 rows[r0:n] = 训练段末尾 250 根。
    用途：`pick_ablation_consistent` 的近端一致性否决——防"长期横盘/老 regime
    选出在当下风格里沉默的策略"（如 688012 于 2025-09 突破后的失配）。

    ⚠ 重要：原版 v6.1.5 热修⑥前取 `n = len(rows)`，子窗即验证段 → 验证集参与
    top25% 否决门槛，验证段指标偏乐观（过拟合）。v6.1.5 热修⑥ 改传 split，
    严格只用训练段末尾 250 根，验证段不参与任何选型门槛（与 ARCHITECTURE 3.8
    一致）。docstring 旧版本描述已与实现同步。"""
    r0 = max(0, n - RECENT_ABL_BARS)
    if r0 <= 0 or n - r0 < 100:
        return None
    tr_out = []
    rc = _bt_events(rows, sigs, rp, r0, n, atrs=atrs, trade_out=tr_out,
                    arrays=arrays)
    if not rc:
        return None
    rc = {k: v for k, v in rc.items() if k != "curve"}
    if tr_out:
        rc["pf"] = _ablation_pf(tr_out)
    return rc


def _regime_map(idx_rows, n):
    """牛市/熊市日历：指数收盘 ≥ MA120 视为牛市。返回 {date: bool}。"""
    closes = [r["close"] for r in (idx_rows or [])]
    if len(closes) < 130:
        return {}
    ma = sma_period(closes, 120)
    out = {}
    for r, m in zip(idx_rows, ma):
        if m:
            out[r["date"]] = r["close"] >= m
    return out


def _bull_bear_score(rows, curve, i0, regime, dates=None):
    """分段年化收益：牛市段/熊市段（无数据段返回 None）。

    v6.1.3：改为 numpy 向量化（逐日收益、区间掩码、对数求和一次性算完）；
    dates 可选传入日期列表（与 curve 前 len 项对齐），避免重复做 rows[i] 取值。"""
    if not regime or not curve:
        return None, None
    m = min(i0 + len(curve), len(rows))
    n_idx = m - i0
    if n_idx < 21:
        return None, None
    if dates is None:
        dates = [rows[i]["date"] for i in range(i0, m)]
    else:
        dates = dates[i0:m]        # 只取本区间（train/val 曲线可能短于全量）
    if len(dates) != n_idx:
        return None, None
    cur = np.asarray(curve[:n_idx], float) if np is not None else None
    if cur is None:                       # 无 numpy 的纯 Python 回退
        bull_r, bear_r, prev = [], [], None
        for k, i in enumerate(range(i0, m)):
            reg = regime.get(rows[i]["date"])
            if prev is not None and prev[1] > 0:
                r = curve[k] / prev[1] - 1
                if reg is True:
                    bull_r.append(r)
                elif reg is False:
                    bear_r.append(r)
            prev = (rows[i]["date"], curve[k])
        def _ann0(rets):
            if len(rets) < 20:
                return None
            s = 0.0
            for r in rets:
                s += math.log1p(max(-0.95, min(r, 0.95)))
            return math.expm1(s * 252.0 / len(rets))
        return _ann0(bull_r), _ann0(bear_r)
    prev = cur[:-1]
    with np.errstate(invalid="ignore", divide="ignore"):
        ret = np.where(prev > 0, cur[1:] / np.where(prev > 0, prev, 1.0) - 1.0,
                       np.nan)
    regs = [regime.get(d) for d in dates[1:]]
    is_bull = np.fromiter((r is True for r in regs), bool, len(regs))
    is_bear = np.fromiter((r is False for r in regs), bool, len(regs))
    valid = np.isfinite(ret)

    def _ann(mask):
        x = ret[valid & mask]
        if x.size < 20:
            return None
        s = float(np.log1p(np.clip(x, -0.95, 0.95)).sum())
        return math.expm1(s * 252.0 / x.size)

    return _ann(is_bull), _ann(is_bear)


def _precompute_atr(rows, i0=0, i1=None):
    """预计算 ATR(14)，供 run_ablation 批量回测复用（numpy 向量化）。"""
    i1 = len(rows) if i1 is None else min(i1, len(rows))
    n = len(rows)
    start = i0 + 14
    if i1 <= start:
        return [0.0] * n
    if np is None:
        atrs = [0.0] * n
        for i in range(start, i1):
            s = 0.0
            for j in range(i - 13, i + 1):
                h, l, pc = rows[j]["high"], rows[j]["low"], rows[j - 1]["close"]
                s += max(h - l, abs(h - pc), abs(l - pc))
            atrs[i] = s / 14
        return atrs
    h = np.array([(r.get("high") or 0.0) for r in rows], float)
    l = np.array([(r.get("low") or 0.0) for r in rows], float)
    c = np.array([(r.get("close") or 0.0) for r in rows], float)
    pc = np.empty(n, float)
    pc[1:] = c[:-1]
    pc[0] = c[0]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    cs = np.insert(np.cumsum(tr), 0, 0.0)
    atrs = np.zeros(n, float)
    atrs[start:i1] = (cs[start + 1:i1 + 1] - cs[start - 13:i1 - 13]) / 14.0
    return atrs.tolist()


def _annualized_vol(rows, lookback=250):
    """近 lookback 日对数收益年化波动率（无数据返回 None）。"""
    closes = [r["close"] for r in rows[-lookback:] if r.get("close")]
    if len(closes) < 30:
        return None
    rets = [math.log(closes[i] / closes[i - 1])
            for i in range(1, len(closes)) if closes[i - 1] > 0]
    if len(rets) < 20:
        return None
    mu = sum(rets) / len(rets)
    var = sum((x - mu) ** 2 for x in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(252.0)


def run_ablation(full, rows, idx_rows=None, progress=None):
    _ind_ctx_set(_market_of(full))
    try:
        return _run_ablation_body(full, rows, idx_rows=idx_rows,
                                  progress=progress)
    finally:
        _ind_ctx_clear()


def _run_ablation_body(full, rows, idx_rows=None, progress=None):
    """多算法消融回测（近1000交易日）。训练集选策略/验证集验证，防过拟合。
    v2026-09-12: 预计算ATR + 线程池并行候选评估，速度提升。

    返回 {"mode_candidates": {保守:strat, 稳健:strat, 激进:strat},
          "ts": ..., "bars": n, "train_n":, "val_n":} 或 None。
    strat = {"algo","mode","params","train","val","bull","bear","label"}"""
    rows = [r for r in rows if r.get("close") and r["close"] > 0]
    if len(rows) > ABL_BARS:
        rows = rows[-ABL_BARS:]
    if len(rows) < 200:
        return None
    n = len(rows)
    val_n = max(200, n // 4)
    split = n - val_n
    regime = _regime_map(idx_rows, n)
    # 预计算ATR，所有候选复用
    atrs = _precompute_atr(rows, 0, n)
    if progress:
        progress("策略消融回测中(近1000交易日)...")

    # 行业（板块轮动信号用；本地缓存表，AI 不参与）
    industry = ""
    try:
        with db_conn() as conn:
            row = conn.execute("select industry from stocks where code=?",
                               (full,)).fetchone()
            industry = (row[0] or "") if row else ""
    except Exception:
        pass

    # 生成所有基础信号（只生成一次）
    # v6.6.5：逐个报进度——sm701/lgbm/analog 单个就可能要几十秒到几分钟，
    # 此前 13 个信号 + 42 候选评估全程静默（GUI 手动消融像卡死）。
    sig_cache = {}
    # v7.3.0：sm701（外接算法）候选可选参加 A 股消融（[predict] sm701_ablation；
    # 接入总开关 sm701_ext=0 时同样剔除）。其余候选不受影响。
    _include_701 = (CFG.SM701_JOIN_ABLATION and CFG.SM701_EXT_ON
                    and sm701_has_model("cn"))
    gens = {k: v for k, v in (
        {"macd": lambda: _sig_macd(rows),
        "kdj": lambda: _sig_kdj(rows),
        "rsi": lambda: _sig_rsi(rows),
        "boll": lambda: _sig_boll(rows),
        "ma_trend": lambda: _sig_ma_trend(rows),
        "l1_pattern": lambda: _sig_l1_pattern(rows),
        "l2_ind": lambda: _sig_l2_industry(rows, industry=industry),
        "chip_peak": lambda: _sig_chip_peak(rows),
        "sector_rot": lambda: _sig_sector_rot(rows, industry=industry),
        "vol_ratio": lambda: _sig_vol_ratio(rows),
        "lgbm": lambda: _sig_lgbm(rows),
        "sm701": lambda: _sig_sm701(rows, full),
        "analog": lambda: _sig_analog(rows, full),
        "ah_premium": lambda: _sig_ah_premium(rows, full),
        }.items()) if (k != "sm701" or _include_701)}
    for i, (algo, gen) in enumerate(gens.items(), 1):
        if progress:
            progress(f"消融进度: 生成信号 {i}/{len(gens)} "
                     f"({ALGO_LABEL.get(algo, algo)})...")
        try:
            sig_cache[algo] = gen()
        except Exception:
            log.warning("消融信号生成失败 %s", algo, exc_info=True)
            sig_cache[algo] = []

    # 任务列表：(algo, mode, rp, is_composite)
    tasks = []
    for algo in gens:
        for mode, rp in ablation_risk_params().items():
            tasks.append((algo, mode, rp, False))
    for mode, rp in ablation_risk_params().items():
        tasks.append(("composite", mode, rp, True))

    comp_pre = _composite_precompute(rows)

    def _eval_task(task):
        algo, mode, rp, is_comp = task
        if is_comp:
            try:
                sigs = _composite_signals(rows, rp, idx_chg_by_date=None,
                                          pre=comp_pre)
            except Exception:
                log.warning("composite信号生成失败 %s", mode, exc_info=True)
                return None
        else:
            sigs = sig_cache.get(algo)
            if not sigs:
                return None
        tr_tr, va_tr = [], []
        tr = _bt_events(rows, sigs, rp, 0, split, atrs=atrs, trade_out=tr_tr)
        va = _bt_events(rows, sigs, rp, split, n, atrs=atrs, trade_out=va_tr)
        if not tr:
            return None
        bull, bear = _bull_bear_score(rows, tr["curve"], tr["i0"], regime)
        label = (f"多维评分·{mode}" if is_comp
                 else f"{ALGO_LABEL.get(algo, algo)}·{mode}")
        train = {k: v for k, v in tr.items() if k != "curve"}
        val = ({k: v for k, v in va.items() if k != "curve"} if va else None)
        if tr_tr:
            train["pf"] = _ablation_pf(tr_tr)
        if va_tr and val is not None:
            val["pf"] = _ablation_pf(va_tr)
        # 近端一致性门槛只用「训练段末尾」(split 前) 的数据：
        # 此前用 rows[0:n] 的最近 250 根，而 n=1000 时那正是验证段 →
        # 验证集参与了选型门槛（top25% 否决），验证段指标偏乐观（过拟合）。
        rc = _ablation_recent(rows, sigs, rp, split, atrs)
        return {"algo": algo, "mode": mode, "params": dict(rp),
                "label": label, "train": train, "val": val,
                "recent": rc, "bull": bull, "bear": bear}

    cands = []
    # 使用线程池并行评估候选（I/O轻、计算密集，GIL会部分释放）
    from concurrent.futures import ThreadPoolExecutor
    n_tasks = len(tasks)
    if progress:
        progress(f"消融进度: 候选评估 0/{n_tasks}...")
    _ev_done = [0]
    with ThreadPoolExecutor(max_workers=min(8, len(tasks))) as exe:
        for r in exe.map(_eval_task, tasks):
            _ev_done[0] += 1
            if progress:
                progress(f"消融进度: 候选评估 {_ev_done[0]}/{n_tasks} "
                         f"({_ev_done[0] * 100 // n_tasks}%)")
            if r is not None:
                cands.append(r)

    if not cands:
        return None
    # ---- 完整消融：每档在【全部候选】(算法 × 风险参数) 上按其目标选优 ----
    def _calmar(m):
        return m.get("ann", 0) / max(abs(m.get("mdd", 0.05)), 0.05)

    # 交易活跃度下限：避免选到“几乎不交易、回撤自然为 0”的假策略
    _MIN_TR = 8
    _pick_notes = {}

    def _pick(key):
        pool = _ablation_pool(cands, _MIN_TR)
        if not pool:
            _pick_notes[key] = "样本不足"
            return {"algo": "composite", "mode": key,
                    "params": dict(CFG.RISK_PARAMS.get(
                        key, CFG.RISK_PARAMS["稳健"])),
                    "label": f"多维评分·{key}（样本不足，固定回退）",
                    "train": {}, "val": {}}
        # v6.1：多指标结合（Calmar/PF/胜率/年化 rank 加权，仅训练集）；
        # v6.1.5 热修②：+近端子窗一致性（训练段末尾），不一致回退该档「多维评分」
        picked, note = _pick_one_from_pool(pool, key)
        _pick_notes[key] = note
        return picked

    mode_candidates = {"保守": _pick("保守"), "稳健": _pick("稳健"),
                       "激进": _pick("激进")}
    # 三档可能选中同一候选（同一算法×参数在两个加权目标下都排第一，
    # 属训练集选型结果而非故障）；记录选型与一致性结论，便于日志核对。
    log.info("消融选型 %s: 保守=%s[%s] | 稳健=%s[%s] | 激进=%s[%s]", full,
             mode_candidates["保守"]["label"], _pick_notes.get("保守"),
             mode_candidates["稳健"]["label"], _pick_notes.get("稳健"),
             mode_candidates["激进"]["label"], _pick_notes.get("激进"))

    # ---- v7.5.76 双因子自动切换（sm701 训练段 IC≥阈值时）----
    # 门槛与组对选择只用训练段：sm701 连续概率 IC（训练段、 embargo 于
    # fwd 窗）、以及「最佳其他算法」按既有 _pick_one_from_pool（训练段
    # 指标 rank + 近窗一致性）选出；双因子权重逐块 walk-forward（见
    # _dual_blend），切换条件为双因子因果 IC ≥ 其他算法训练 IC（混合
    # 不增益则保留单因子）。验证段指标只报告，不参与门槛/组对/权重选择
    # 之外的任何决策（验证段内权重仍由段内已实现收益因果滚动，与策略
    # 上线后的实盘滚动一致）。
    dual_info = {}
    if CFG.SM701_DUAL and _include_701 and sig_cache.get("sm701"):
        try:
            _probs = _sm701_prob_series(rows, full)
            _fwd = _fwd_ret_series(rows, DUAL_H)
            _ic701, _n701 = _series_ic(_probs, _fwd, 0, split)
            dual_info = {"ic_sm701_train": _ic701, "n_train": _n701,
                         "ic_min": CFG.SM701_DUAL_IC_MIN, "switched": {}}
            if _ic701 is not None and _n701 >= 60 \
                    and _ic701 >= CFG.SM701_DUAL_IC_MIN:
                _others = [c for c in cands if c.get("algo") != "sm701"]
                for _key in ("保守", "稳健", "激进"):
                    _pool_o = _ablation_pool(_others, _MIN_TR)
                    if not _pool_o:
                        continue
                    _picked_o, _note_o = _pick_one_from_pool(_pool_o, _key)
                    _rp_o = _picked_o.get("params") or {}
                    if _picked_o.get("algo") == "composite":
                        _o_sigs = _composite_signals(rows, _rp_o, pre=comp_pre)
                    else:
                        _o_sigs = sig_cache.get(_picked_o.get("algo")) or []
                    if not _o_sigs:
                        continue
                    _d_sigs, _blend, _meta = _dual_blend(
                        rows, _probs, _o_sigs)
                    _ic_o, _ = _series_ic(
                        _state_series(_o_sigs, n), _fwd, 0, split)
                    _ic_d_tr, _ = _series_ic(_blend, _fwd, 0, split)
                    dual_info[_key] = {
                        "other": _picked_o.get("label"),
                        "other_algo": _picked_o.get("algo"),
                        "ic_other_train": _ic_o, "ic_dual_train": _ic_d_tr,
                        "w_latest": _meta.get("w_latest")}
                    if _ic_d_tr is None or (_ic_o is not None
                                            and _ic_d_tr < _ic_o):
                        continue            # 混合无增益：保留单因子优胜
                    _tr_d = _bt_events(rows, _d_sigs, _rp_o, 0, split,
                                       atrs=atrs)
                    _va_d = _bt_events(rows, _d_sigs, _rp_o, split, n,
                                       atrs=atrs)
                    _bull_d, _bear_d = (
                        _bull_bear_score(rows, _tr_d["curve"], _tr_d["i0"],
                                         regime) if _tr_d else (None, None))
                    _trm = ({k: v for k, v in _tr_d.items() if k != "curve"}
                            if _tr_d else {})
                    dual_meta = {
                        "other_algo": _picked_o.get("algo"),
                        "other_label": _picked_o.get("label"),
                        "ic_sm701_train": round(float(_ic701), 4),
                        "ic_other_train": (round(float(_ic_o), 4)
                                           if _ic_o is not None else None),
                        "ic_dual_train": round(float(_ic_d_tr), 4),
                        "w_latest": _meta.get("w_latest"),
                        "w_path_tail": _meta["w_path"][-6:]}
                    mode_candidates[_key] = {
                        "algo": "dual_sm701", "mode": _key,
                        "params": dict(_rp_o),
                        "label": (f"双因子·sm701+{_picked_o.get('label')}"
                                  f"(动态权重，IC701={_ic701:.2f}≥"
                                  f"{CFG.SM701_DUAL_IC_MIN:.2f})"),
                        "train": _trm,
                        "val": ({k: v for k, v in _va_d.items()
                                 if k != "curve"} if _va_d else None),
                        "recent": None,
                        "bull": _bull_d, "bear": _bear_d,
                        "dual": dual_meta}
                    dual_info["switched"][_key] = dual_meta
                    _pick_notes[_key] = (
                        _pick_notes.get(_key, "") +
                        f"；双因子自动切换(sm701+{_picked_o.get('label')})")
                    log.info("双因子自动切换 %s %s档: IC701=%.3f "
                             "IC_other=%.3f IC_dual=%.3f w=%.1f", full, _key,
                             _ic701, _ic_o or 0.0, _ic_d_tr,
                             _meta.get("w_latest") or 0.5)
        except Exception:
            log.exception("双因子自动切换失败(保留单因子消融选型)")
            dual_info = {"error": "见日志"}

    # ---- 风险档推荐：只用训练集 Calmar 选（验证集仅报告，不参与选择）----
    def _tc(t):
        tr = (mode_candidates.get(t) or {}).get("train") or {}
        if not tr or tr.get("trades", 0) < 3:
            return None
        return _calmar(tr)
    scored = [(t, _tc(t)) for t in ("保守", "稳健", "激进")]
    scored = [(t, s) for t, s in scored if s is not None]
    recommend = max(scored, key=lambda x: x[1])[0] if scored else "稳健"
    vol = _annualized_vol(rows)
    high_vol = bool(vol is not None and vol > 0.45)
    # 高波动股保守档紧止损易被反复触发：推荐改在 稳健/激进 中取较优，
    # 与弹窗提示保持一致（否则会出现"推荐保守但提示别选保守"的自相矛盾）
    if high_vol and recommend == "保守":
        alt = [(t, s) for t, s in scored if t in ("稳健", "激进")]
        if alt:
            recommend = max(alt, key=lambda x: x[1])[0]

    out = {"mode_candidates": mode_candidates,
           "recommend": recommend,
           "dual": dual_info,
           "pick_notes": dict(_pick_notes),
           "vol_ann": vol,
           "high_vol": high_vol,
           "candidates": cands,
           "ts": time.time(), "bars": n, "train_n": split,
           "val_n": n - split}
    if progress:
        progress(f"策略消融完成：{len(cands)}个候选 (训练{split}/验证{n - split})")
    return out


# ================= 分析 =================

def _up_prob_tag(tp):
    """v7.5.33：上行概率来源标签（港股 sm701 直取时带概率日期）；analog 口径空串。"""
    src = (tp or {}).get("prob_source")
    if not src:
        return ""
    d = ((tp or {}).get("prob_date") or "")[5:]
    return f"({src}" + (f"·{d}" if d else "") + ")"


def _fusion_prediction(o_today, pre_open, live, levels,
                       lim=None, prev_close=None):
    """三级融合。盘中用open->close分布；盘前/收盘后用close->next-close分布。

    lim/prev_close（v6.5.2热修①）：昨收±涨跌停幅度钳制预测OHLC。
    样本池跨板块（20%/30%板样本的次日跌 幅可达 -19%），主板股照搬到
    预测K线会出现"跌停都不够跌"的非法价位；lim=当日单日涨跌停(小数，
    如0.10)，None（复牌/上市首日不设限等）不钳制。"""
    """三级融合。盘中用open->close分布；盘前/收盘后用close->next-close分布。"""
    LW=_dynamic_lv_weights(levels); tot_w=sum(LW.get(k,0.0) for k,_ in levels) or 1.0
    target=("oc","oh","ol") if live is not None else ("cl","hi","lo")
    def _wfield(field):
        pairs=[]
        for k,smp in levels:
            lw=LW.get(k,0.0)/tot_w; valid=[s for s in smp if s.get(field) is not None]
            tw=sum(max(1e-9,s.get("weight",1.0)) for s in valid) or 1.0
            pairs.extend((s[field],lw*s.get("weight",1.0)/tw) for s in valid)
        return pairs
    PS=(10,25,50,75,90); cf,hf,lf=(f"n1_{x}" for x in target)
    cp,hp,lp=_wfield(cf),_wfield(hf),_wfield(lf)
    if not cp:
        # 无有效样本：输出平线预测而非空区间，保证报告/图表不崩
        ps=(10,25,50,75,90)
        flat={"cl":{p:o_today for p in ps},"hi":{p:o_today for p in ps},
              "lo":{p:o_today for p in ps},"up_prob":0.5,"confidence":None}
        return (flat,
                {"date":"T+1预测","open":o_today,"close":o_today,
                 "high":o_today,"low":o_today,"vol":None,
                 "confidence":None},
                False, None)
    # 区间校准（INTERVAL_K，n=4500标定）：分位偏离P50放大，消除过窄
    K=CFG.INTERVAL_K
    c50=wpct(cp,50); h50=wpct(hp or cp,50); l50=wpct(lp or cp,50)
    t_pred={"cl":{p:o_today*(1+c50+K*(wpct(cp,p)-c50)) for p in PS},
            "hi":{p:o_today*(1+h50+K*(wpct(hp or cp,p)-h50)) for p in PS},
            "lo":{p:o_today*(1+l50+K*(wpct(lp or cp,p)-l50)) for p in PS},
            "up_prob":sum(w for v,w in cp if v>0)}
    # OHLC一致性钳制：收/高/低三组分位数独立校准，尾部必然交叉
    # （如截图 P10 收5.41 < 低5.42）。逐分位强制 lo<=cl<=hi，
    # 且高>=开/收、低<=开/收，否则预测K线自身就不成立。
    for pp in PS:
        _cl = t_pred["cl"][pp]
        _hi = max(t_pred["hi"][pp], _cl, o_today)
        _lo = min(t_pred["lo"][pp], _cl, o_today)
        t_pred["hi"][pp] = _hi
        t_pred["lo"][pp] = _lo
    # 涨跌停钳制（v6.5.2热修①）：预测价必须落在 昨收±单日涨跌停 内，
    # 否则预测K线会出现超过跌停的非法跌幅。live 扩展的真实高低价本身
    # 就在板内（无板场景 lim=None 跳过），钳制发生在两者之间时不破坏锚定。
    if lim and lim > 0 and prev_close and prev_close > 0:
        _pl = prev_close * (1.0 - lim)
        _ph = prev_close * (1.0 + lim)
        for pp in PS:
            cl2 = min(max(t_pred["cl"][pp], _pl), _ph)
            hi2 = min(max(t_pred["hi"][pp], cl2), _ph)
            lo2 = max(min(t_pred["lo"][pp], cl2), _pl)
            t_pred["cl"][pp] = cl2
            t_pred["hi"][pp] = hi2
            t_pred["lo"][pp] = lo2
    confidence=_calculate_confidence(levels); t_pred["confidence"]=confidence
    # ---- T+5 累计预测：样本 close→close 5日累计（n1..n5全有才计入）----
    def _cum5(s):
        f=[s.get(f"n{d}_cl") for d in range(1,6)]
        if any(x is None for x in f):
            return None
        c=1.0
        for x in f:
            c*=(1+x)
        return c-1.0
    t5pairs=[]
    for k,smp in levels:
        lw=LW.get(k,0.0)/tot_w
        v=[(c,s.get("weight",1.0)) for s in smp if (c:=_cum5(s)) is not None]
        if not v:
            continue
        tw=sum(w for _,w in v) or 1.0
        t5pairs.extend((c, lw*w/tw) for c,w in v)
    if t5pairs:
        K5=CFG.INTERVAL_K5
        c50=wpct(t5pairs,50)
        t5={"cl":{p:o_today*(1+c50+K5*(wpct(t5pairs,p)-c50)) for p in PS},
            "up_prob":sum(w for v,w in t5pairs if v>0),"n":len(t5pairs)}
        t_pred["t5"]=t5
    else:
        t_pred["t5"]=None
    clamped=False
    if live is not None:
        clamped=True
        for pp in PS:
            t_pred["hi"][pp]=round(max(t_pred["hi"][pp],live["high"]),2); t_pred["lo"][pp]=round(min(t_pred["lo"][pp],live["low"]),2)
            # round单调不破坏顺序，但显式再钳一次防浮点/显示反转
            t_pred["hi"][pp]=max(t_pred["hi"][pp], t_pred["cl"][pp])
            t_pred["lo"][pp]=min(t_pred["lo"][pp], t_pred["cl"][pp])
    # 盘前与盘中都落到「T日预测」：幽灵K线绘制按该 date 识别为虚线空心，
    # 旧值「今日(T)」不在 ghost_lab，会被当成真实K画成实心（08:55 盘前
    # 看起来像凭空多出一根 T+1）。展示文案仍由 next_label 承担。
    pred={"date":"T日预测" if (live is not None or pre_open) else "T+1预测","open":o_today,"close":t_pred["cl"][50],"high":t_pred["hi"][50],"low":t_pred["lo"][50],"vol":None,"confidence":confidence}
    tpred_bar={"date":"T日预测","open":o_today,"close":t_pred["cl"][50],"high":t_pred["hi"][50],"low":t_pred["lo"][50],"vol":None,"confidence":confidence} if live is not None else None
    return t_pred,pred,clamped,tpred_bar


def _calculate_confidence(levels):
    """计算预测置信度，基于多个维度评估样本质量。"""
    if not CFG.CONFIDENCE_ENABLED:
        return None
    
    confidence_score = 1.0
    total_samples = sum(len(smp) for _, smp in levels)
    
    # 1. 样本数量因子
    if total_samples < CFG.MIN_SAMPLES_REQUIRED:
        confidence_score *= 0.5
    elif total_samples < CFG.MIN_SAMPLES_REQUIRED * 2:
        confidence_score *= 0.8
    
    # 2. 相似度一致性因子（所有样本的相似度分数方差）
    if CFG.SIMILARITY_WEIGHTING and total_samples > 0:
        all_scores = []
        for _, smp in levels:
            all_scores.extend([s.get("similarity_score", float('inf')) for s in smp])
        
        if len(all_scores) > 1:
            mean_score = sum(all_scores) / len(all_scores)
            variance = sum((s - mean_score) ** 2 for s in all_scores) / len(all_scores)
            std_dev = variance ** 0.5
            
            # 相似度方差越小，置信度越高
            consistency_factor = max(0.6, 1.0 - min(std_dev / 2.0, 0.4))
            confidence_score *= consistency_factor
    
    # 3. 权重分布因子（有效权重占比）
    if CFG.SIMILARITY_WEIGHTING and total_samples > 0:
        all_weights = []
        for _, smp in levels:
            all_weights.extend([s.get("weight", 1.0) for s in smp])
        
        # 计算高权重样本占比（权重>1.0的样本）
        high_weight_count = sum(1 for w in all_weights if w > 1.0)
        weight_quality = high_weight_count / len(all_weights) if all_weights else 0.5
        confidence_score *= (0.7 + 0.3 * weight_quality)  # 范围0.7-1.0
    
    # 4. 层级完整性因子（三个层级是否都有样本）
    active_levels = sum(1 for _, smp in levels if smp)
    if active_levels == 3:
        confidence_score *= 1.0  # 完整的三级样本
    elif active_levels == 2:
        confidence_score *= 0.9  # 缺少一个层级
    elif active_levels == 1:
        confidence_score *= 0.7  # 只有一个层级
    
    # 归一化置信度分数到0-1范围
    confidence_score = max(0.0, min(1.0, confidence_score))
    
    # 根据置信度分数返回等级
    if confidence_score >= CFG.MEDIUM_CONFIDENCE_SCORE:
        confidence_level = "高"
    elif confidence_score >= CFG.LOW_CONFIDENCE_SCORE:
        confidence_level = "中"
    else:
        confidence_level = "低"
    
    return {
        "score": confidence_score,
        "level": confidence_level,
        "total_samples": total_samples,
        "active_levels": active_levels,
    }


def _multi_day_prediction(o_today, levels, max_days=10, lim=None):
    """多日预测：基于样本的统计分布，预测T+1到T+max_days的走势。
    带均值回归修正：长期预测向零回归，减少累积误差。
    使用动态三级权重 + 样本质量权重。

    v7.5.1：累计高/低改为「按样本路径取分位」——对每个历史样本把
    1..d 日的收盘乘成路径、逐日记录路径最高/最低，再在样本间取
    P75 高 / P25 低；不再把每日分位连乘（P75×P75×… 不是累计 P75，
    会把 T+5/T+10 幽灵K的影线放得过大）。日线 cl/hi/lo 分位保留原口径。"""
    LW = _dynamic_lv_weights(levels)
    tot_w = sum(LW.get(k, 0.0) for k, _ in levels) or 1.0

    def _wfield(field):
        pairs = []
        for k, smp in levels:
            lw = LW.get(k, 0.0) / tot_w
            if CFG.SIMILARITY_WEIGHTING and smp:
                tw = sum(s.get("weight", 1.0) for s in smp
                         if s.get(field) is not None) or 1.0
                for s in smp:
                    if s.get(field) is not None:
                        pairs.append((s[field], lw * s.get("weight", 1.0) / tw))
            else:
                w = lw / len(smp) if smp else 0
                pairs.extend((s[field], w) for s in smp if s.get(field) is not None)
        return pairs

    # 逐样本路径：收盘乘数、路径最高/最低（含起点，保证高≥开、低≤开）。
    # 单日收益先按当前标的涨跌停钳制，避免跨板样本把路径拉出非法幅度。
    def _path_pairs():
        out = {d: {"cl": [], "hi": [], "lo": []}
               for d in range(1, max_days + 1)}
        for k, smp in levels:
            lw = LW.get(k, 0.0) / tot_w
            if not smp:
                continue
            if CFG.SIMILARITY_WEIGHTING:
                tw = sum(s.get("weight", 1.0) for s in smp) or 1.0
                weighted = [(s, lw * s.get("weight", 1.0) / tw)
                            for s in smp]
            else:
                w = lw / len(smp)
                weighted = [(s, w) for s in smp]
            for s, w in weighted:
                close_mult = 1.0
                hi_mult = 1.0
                lo_mult = 1.0
                for d in range(1, max_days + 1):
                    cl = s.get(f"n{d}_cl")
                    if cl is None:
                        break
                    hi = s.get(f"n{d}_hi")
                    lo = s.get(f"n{d}_lo")
                    hi = cl if hi is None else hi
                    lo = cl if lo is None else lo
                    if lim and lim > 0:
                        cl = min(max(cl, -lim), lim)
                        hi = min(max(hi, cl), lim)
                        lo = max(min(lo, cl), -lim)
                    prev_mult = close_mult
                    close_mult = prev_mult * (1.0 + cl)
                    hi_mult = max(hi_mult, (1.0 + hi) * prev_mult)
                    lo_mult = min(lo_mult, (1.0 + lo) * prev_mult)
                    out[d]["cl"].append((close_mult - 1.0, w))
                    out[d]["hi"].append((hi_mult - 1.0, w))
                    out[d]["lo"].append((lo_mult - 1.0, w))
        return out

    cum_pairs = _path_pairs()
    PS = (10, 25, 50, 75, 90)
    multi_pred = []

    for d in range(1, max_days + 1):
        cl_field = f"n{d}_cl"
        hi_field = f"n{d}_hi"
        lo_field = f"n{d}_lo"
        
        cl_pairs = _wfield(cl_field)
        hi_pairs = _wfield(hi_field)
        lo_pairs = _wfield(lo_field)
        
        if not cl_pairs:
            break
        
        # 区间校准：分位偏离P50放大 INTERVAL_K 倍
        K = CFG.INTERVAL_K
        c50 = wpct(cl_pairs, 50)
        h50 = wpct(hi_pairs or cl_pairs, 50)
        l50 = wpct(lo_pairs or cl_pairs, 50)
        day_pred = {
            "day": d,
            "label": f"T+{d}",
            "cl": {p: c50 + K * (wpct(cl_pairs, p) - c50) for p in PS},
            "hi": {p: h50 + K * (wpct(hi_pairs or cl_pairs, p) - h50)
                   for p in PS},
            "lo": {p: l50 + K * (wpct(lo_pairs or cl_pairs, p) - l50)
                   for p in PS},
            "up_prob": sum(w for p, w in cl_pairs if p > 0) if cl_pairs else 0.5,
        }
        # OHLC一致性：与 _fusion_prediction 同因（独立分位+K放大致交叉），
        # 逐分位强制 lo<=cl<=hi，否则多日表格会出现 收<低/收>高。
        for pp in PS:
            _c = day_pred["cl"][pp]
            day_pred["hi"][pp] = max(day_pred["hi"][pp], _c)
            day_pred["lo"][pp] = min(day_pred["lo"][pp], _c)
        # 单日涨跌停钳制（v6.5.2热修①）：day_pred 的 cl/hi/lo 是"该预测日
        # 单日"收益序列，样本来自20%/30%板时单日可达 ±19%，跨板块照搬会让
        # 主板股幽灵K线的路径出现连续超跌停。逐日钳到 ±lim（与 t_pred 不同：
        # 这里是收益不是价格，锚定前日收盘）。None（不设限日）跳过。
        if lim and lim > 0:
            for pp in PS:
                cl2 = min(max(day_pred["cl"][pp], -lim), lim)
                hi2 = min(max(day_pred["hi"][pp], cl2), lim)
                lo2 = max(min(day_pred["lo"][pp], cl2), -lim)
                day_pred["cl"][pp] = cl2
                day_pred["hi"][pp] = hi2
                day_pred["lo"][pp] = lo2
        
        # 均值回归修正：预测天数越多，向零回归越强
        decay = 1.0 - 0.04 * (d - 1)
        decay = max(0.6, decay)
        
        # 累计涨跌幅：优先用样本路径分位（P50 收 / P75 路径高 / P25 路径低）；
        # 路径缺失时回退旧口径（逐日分位连乘），保证表格不空。
        cp = cum_pairs.get(d) or {}
        if cp.get("cl"):
            day_pred["cum_cl_raw"] = wpct(cp["cl"], 50)
            day_pred["cum_hi_raw"] = (wpct(cp["hi"], 75)
                                      if cp.get("hi")
                                      else day_pred["cum_cl_raw"])
            day_pred["cum_lo_raw"] = (wpct(cp["lo"], 25)
                                      if cp.get("lo")
                                      else day_pred["cum_cl_raw"])
        elif d == 1:
            day_pred["cum_cl_raw"] = day_pred["cl"][50]
            day_pred["cum_hi_raw"] = day_pred["hi"][75]
            day_pred["cum_lo_raw"] = day_pred["lo"][25]
        else:
            prev = multi_pred[-1]
            day_pred["cum_cl_raw"] = (
                (1 + prev["cum_cl_raw"]) * (1 + day_pred["cl"][50]) - 1)
            day_pred["cum_hi_raw"] = (
                (1 + prev["cum_hi_raw"]) * (1 + day_pred["hi"][75]) - 1)
            day_pred["cum_lo_raw"] = (
                (1 + prev["cum_lo_raw"]) * (1 + day_pred["lo"][25]) - 1)

        # 应用均值回归修正
        day_pred["cum_cl"] = day_pred["cum_cl_raw"] * decay
        day_pred["cum_hi"] = day_pred["cum_hi_raw"] * decay
        day_pred["cum_lo"] = day_pred["cum_lo_raw"] * decay

        # 预测价格
        day_pred["price_cl"] = o_today * (1 + day_pred["cum_cl"])
        day_pred["price_hi"] = o_today * (1 + day_pred["cum_hi"])
        day_pred["price_lo"] = o_today * (1 + day_pred["cum_lo"])
        # 多日价格一致性：路径高/低理论上已包住收盘，浮点/衰减后仍显式钳制。
        day_pred["price_hi"] = max(day_pred["price_hi"], day_pred["price_cl"])
        day_pred["price_lo"] = min(day_pred["price_lo"], day_pred["price_cl"])
        
        multi_pred.append(day_pred)
    
    return multi_pred


def _build_ghosts(o_today, multi_pred):
    """由多日预测构造幽灵K线（T+5/T+10；T+1 由 pred 承担）。

    2026-09-26：抽成独立函数，增量加载（_apply_progressive）也会重算，
    避免快速分析后幽灵K线与更新后的多日预测脱节/缺失。"""
    def _ghost(day_pred, label):
        if not day_pred:
            return None
        o = o_today
        if label != "T+1" and multi_pred:
            idx = int(label[2:]) - 2
            if 0 <= idx < len(multi_pred):
                o = multi_pred[idx]["price_cl"]      # 前一预测日收盘为开
        cl = (day_pred.get("price_cl")
              or (day_pred.get("cl") or {}).get(50) or 0)
        hi = day_pred.get("price_hi") or cl
        lo = day_pred.get("price_lo") or cl
        hi = max(hi, o, cl)
        lo = min(lo, o, cl)
        return {"date": f"{label}预测", "open": round(o, 2),
                "close": round(cl, 2), "high": round(hi, 2),
                "low": round(lo, 2), "vol": None}
    ghosts = []
    for dd in (5, 10):
        if multi_pred and len(multi_pred) >= dd:
            g = _ghost(multi_pred[dd - 1], f"T+{dd}")
            if g:
                ghosts.append(g)
    return ghosts


def analyze(full, progress=None, quick=False, defer_signals=False):
    """入口：按代码所属市场设置指标参数上下文（v7.0.1 分市场指标）。"""
    _ind_ctx_set(_market_of(full))
    try:
        return _analyze_body(full, progress=progress, quick=quick,
                             defer_signals=defer_signals)
    finally:
        _ind_ctx_clear()


def _analyze_body(full, progress=None, quick=False, defer_signals=False):
    """全量分析，切片交给GUI。
    quick=True 只做快速预览（本股缓存 + L1预测，秒开），完整历史/样本池
    由后台增量加载器继续补齐并实时更新预测K线。"""
    W = W_WINDOW
    # ---- 并发拉取全部数据源（个股行情/K线、上证行情/K线、板块、样本池）----
    now_ts = time.time()
    with _STATE_LOCK:
        sec_cached = _SECTOR_CACHE.get(full)
        sec_hit = bool(sec_cached and now_ts - sec_cached[0] < _SECTOR_CACHE_TTL)
    ex = _SHARED_EX              # 全局共享线程池
    f_q = ex.submit(fetch_quote, full)
    if CACHE_OK:
        f_rows = ex.submit(get_daily, full)
    else:
        f_rows = ex.submit(fetch_daily, full)
    f_iq = ex.submit(fetch_quote_cached, "sh000001")
    if CACHE_OK:
        f_ir = ex.submit(get_daily, "sh000001")
    else:
        f_ir = ex.submit(fetch_daily, "sh000001")
    f_sec = None if sec_hit else ex.submit(fetch_sector_context, full)
    pool_info = None
    if CACHE_OK and not quick and stocks_age() < STOCKS_TTL * 4:
        try:
            pool_info = ex.submit(pool_codes, full).result(timeout=15)
        except Exception:
            log.warning("analyze: pool_codes 失败 %s", full, exc_info=True)
            pool_info = None
    # v6.6.5 无网启动：行情快照三级降级（网络 → quote_cache 持久快照 →
    # 最近收盘合成最小快照），K线缓存照常显示；旧快照由既有 stale_snap
    # 机制锚定"最近收盘"，报告/侧栏自动标注快照日期。
    offline = False
    try:
        q = f_q.result()
    except Exception:
        try:
            q = fetch_quote_cached(full)
        except Exception:
            rows = f_rows.result()
            last_close = (rows[-1]["close"] if rows else 0.0)
            q = {"name": "", "price": last_close,
                 "prev_close": last_close, "open": last_close,
                 "high": last_close, "low": last_close, "time": ""}
            offline = True
            log.info("无网络且无 %s 快照缓存，用最近收盘合成快照", full)
    rows = f_rows.result()
    # 缓存/降级快照可能缺少 OHLC（旧版批量行情只存现价），统一补齐
    q = _quote_ensure(q, rows[-1]["close"] if rows else 0.0)

    # 识别今日盘中bar（缓存库只存已收盘日K，实时bar由快照合成）
    mk = _market_of(full)
    today_str = _market_today(full)
    today_compact = today_str.replace("-", "")
    live = None
    snap_full = (q.get("time") or "")
    snap_d = snap_full[:8]
    try:
        hhmm = int(snap_full[8:12])
    except ValueError:
        hhmm = 0
    # A股/港美期：盘中 live 仅限连续竞价（9:30~15:00）；9:15~9:30 集合
    # 竞价/撮合阶段没有真实日K，不能再合成 T 日 bar（否则 T 日 K 提前上色，
    # 预测错位一天）。crypto 7×24：Yahoo 时间戳为 UTC，UTC 当日任何时刻
    # 都可合成实时 bar（v7.5.2）。
    live_ok = bool(snap_d == today_compact and q["price"] > 0)
    if mk == "cn":
        live_ok = live_ok and 930 <= hhmm < 1500
    elif mk != "crypto":
        # v7.5.27：港/美/期按各自交易时段（北京近似）合成实时bar——
        # 旧版把 A股 9:30~15:00 套所有市场，美股/期货夜盘永远没有实时K线
        live_ok = live_ok and _market_live_session(mk)
        if mk == "us" and _us_235_active():
            # v7.5.34：夜盘成交计下一交易日，源日K OHLC 口径未切换 →
            # 不合成日级 live bar（tick/1分K 仍实时）；官方收盘锚不变
            live_ok = live_ok and not _us_overnight(_us_et_now())
    # v7.5.34：美股 live bar 日期按 ET 交易日（修复跨北京零点后把盘后/
    # 常规尾段合成北京新日的错一天；23/5 夜盘已被门控排除）
    _live_date = _us_trade_date(_us_et_now()) if mk == "us" else today_str
    if live_ok and not (rows and rows[-1]["date"] == _live_date):
        pc0 = q["prev_close"] or (rows[-1]["close"] if rows else 0)
        lo0 = q["low"] if q["low"] > 0 else min(q["price"], q["open"] or q["price"])
        live = {"date": _live_date, "open": q["open"] or pc0,
                "close": q["price"],
                "high": max(q["high"], q["price"]),
                "low": min(lo0, q["price"]), "vol": 0.0}
    had_today_bar = bool(live is not None
                         or (rows and rows[-1]["date"] == _live_date))
    # crypto 无收盘概念；今日 UTC 日K由实时 bar 表示，不算 post_close。
    post_close = bool(mk != "crypto" and snap_d == today_compact
                      and q["price"] > 0 and hhmm >= 1500)
    if len(rows) < 30:
        raise ValueError(
            f"该股上市不足30个交易日(现仅{len(rows)}根日K)，"
            "暂无法统计预测，请过阵子再来")

    try:
        iq = f_iq.result()
        idx_chg_today = ((iq["price"] / iq["prev_close"]) * 100 - 100
                         if iq["prev_close"] else 0.0)
    except Exception:
        idx_chg_today = None
    try:
        idx_rows = f_ir.result()
        idx_chg_by_date = {
            b["date"]: (b["close"] / a["close"]) * 100 - 100
            for a, b in zip(idx_rows, idx_rows[1:])
        }
    except Exception:
        idx_chg_by_date = {}
    try:
        if sec_hit:
            sec_name, sec_chg_by_date, sec_chg_today = sec_cached[1]
        else:
            sec_name, sec_chg_by_date, sec_chg_today = f_sec.result(
                timeout=8)
            if sec_name:
                _SECTOR_CACHE[full] = (
                    time.time(),
                    (sec_name, sec_chg_by_date, sec_chg_today))
    except Exception:
        sec_name, sec_chg_by_date, sec_chg_today = None, {}, None

    closes_m = [r["close"] for r in rows]
    rets = logret(closes_m, is_etf=_is_etf(full))

    vols_m = [r.get("vol") or 0.0 for r in rows]
    vr_arr = [vol_ratio_at(vols_m, k) for k in range(len(vols_m))]
    vr_now = vr_arr[-1]
    cur_regime = vol_regime(vr_now)

    # 新股自适应：历史不足时缩短匹配窗口（最低5日）。
    # 不重叠匹配要求窗口数 = len(rets) - 2W + 1，至少保留2个样本窗口
    while W > 5 and len(rets) - 2 * W + 1 < 2:
        W -= 1
    if len(rets) - 2 * W + 1 < 1:
        raise ValueError("历史K线过短，暂无法统计预测")

    def _dist_vol(i):
        vr_i = vr_arr[i]
        if vr_now is None or vr_i is None:
            return None
        return abs(math.log(max(vr_now, 1e-6) / max(vr_i, 1e-6)))

    def _dist_idx(i):
        ic = idx_chg_by_date.get(rows[i]["date"])
        if ic is None or idx_chg_today is None:
            return None
        return abs(ic - idx_chg_today)          # 百分点差

    def _dist_sec(i):
        sc = sec_chg_by_date.get(rows[i]["date"])
        if sc is None or sec_chg_today is None:
            return None
        return abs(sc - sec_chg_today)

    cur = znorm(rets[-W:])
    # 今日侧多维特征（供 L1/L2/L3 匹配共用）
    cur_ctx = _cur_context(rows, rets, vols_m, closes_m)
    # 样本侧特征预计算（O(1)查表，避免逐日重复计算）
    _l1_rsi = [rsi_at(closes_m, k) for k in range(len(closes_m))]
    _l1_vola = [vola_at(rets, k) for k in range(len(rets))]
    _l1_volchg = [volchg_at(vols_m, k) for k in range(len(vols_m))]
    _l1_weekly = [weekly_ctx(rows, k, CFG.WEEKLY_N) for k in range(len(rows))]
    _l1_struct = [candle_feats(rows, k) for k in range(len(rows))]
    sims = []
    d_px_arr = _px_distances(rets, cur, W)   # numpy向量化（可用时）
    for i in range(W, len(rets) - W + 1):
        d_px = d_px_arr[i - W]
        d_v = _dist_vol(i)
        d_s = _dist_sec(i)
        d_x = _dist_extra(cur_ctx, {
            "struct": _l1_struct[i], "vola": _l1_vola[i],
            "rsi": _l1_rsi[i], "volchg": _l1_volchg[i],
            "weekly": _l1_weekly[i]})
        score = (d_px
                 + (0.6 * min(d_v, 2.5) if d_v is not None else 0.30)
                 + (min(1.2, 0.25 * d_s) if d_s is not None else 0.30)
                 + d_x)
        # 大盘指数项（v6.5.3 默认关：预测只参考自身）；
        # 旧口径见 ini [predict] match_idx_env=1（缺数据按 0.40 平均惩罚）。
        if CFG.MATCH_IDX_ENV:
            d_i = _dist_idx(i)
            score += min(1.5, 0.3 * d_i) if d_i is not None else 0.40
        sims.append((score, i))
    top = heapq.nsmallest(CFG.CANDIDATE_TOPK, sims, key=lambda x: x[0])

    # 昨收必须取"今日之前最后一根已收盘日K"：个股快照偶尔滞后到上一交易日，
    # 此时 q["prev_close"] 是再前一日收盘，直接锚定会把预测整体错一天。
    if rows and rows[-1]["date"] < today_str:
        prev_close = rows[-1]["close"]
    else:
        prev_close = (q["prev_close"]
                      or (rows[-2]["close"] if len(rows) > 1
                          else closes_m[-1]))
    # 盘前检测：快照日期已切到今日，但日K还没有今日bar → 尚未开盘，
    # 无今开可锚，改锚昨收（否则会把上一交易日的开价误当"今开"）。
    # 个股快照可能仍停在上一交易日：若指数快照表明今日为交易日且未收盘，
    # 仍按"今日 T 日"处理，避免把 T 日预测标成 T+1。
    snap_d = (q.get("time") or "")[:8].replace("-", "")
    today_compact = today_str.replace("-", "")
    now_hm = time.strftime("%H%M")
    session_today = (True if mk == "crypto"
                     else _today_is_session() is not False)
    # 快照时间缺失（无网合成快照/残缺批量源）时没有日期可判盘前：
    # 工作日未到 15:00 且日K尚无今日bar → 按"今日尚未有行情"处理并锚昨收。
    # 否则 08:55 盘前会漏判成收盘后，T 日预测/幽灵K被错标成 T+1。
    no_snap = not snap_d
    stale_today = (((bool(snap_d) and snap_d < today_compact) or no_snap)
                   and now_hm < "1500" and session_today)
    pre_open = (not had_today_bar and not post_close
                and (snap_d >= today_compact or stale_today))
    stale_snap = bool(snap_d) and snap_d < today_compact
    if post_close:
        o_today = q["price"] or prev_close
        anchor = "今收"
    elif pre_open:
        o_today = prev_close
        anchor = "昨收(未开盘)"
    elif live is not None:
        o_today = q["open"] or prev_close
        anchor = "今开"
    elif stale_snap:
        # 快照停在上一交易日（休市/停牌/数据未更新）：以快照收盘为锚。
        # 不能再用 q["prev_close"]（那是再前一日收盘，会把预测整体锚错一天）
        o_today = q["price"] or prev_close
        anchor = f"最近收盘({snap_d[4:6]}-{snap_d[6:8]})"
    else:
        o_today = prev_close
        anchor = "今收"
    gap_today = (o_today / prev_close - 1) * 100

    # 市场阶段（按行情快照时间；crypto 用 UTC 7×24 口径）
    phase = market_phase_text(q.get("time"), _market_of(full))
    # 标签必须跟 pred 的实际目标一致：盘前/盘中共用「今日(T)」，
    # 收盘后/非今日快照才是下一交易日，避免把 T 日预测写成 T+1。
    next_label = ("今日(T)" if ((pre_open or live is not None)
                                and not post_close)
                  else ("下一交易日(T+1)" if stale_snap else "次日(T+1)"))
    t_pred_label = ("下一交易日收盘预测"
                    if (stale_snap and not pre_open)
                    else "今日(T)收盘预测")

    samples = []
    max_pred_days = 10  # 最多预测10天
    for score, i in top:
        r = rows[i]
        ic = idx_chg_by_date.get(r["date"])
        sc = sec_chg_by_date.get(r["date"])
        sample = {
            "t_date": r["date"],
            "vr": vr_arr[i],
            "idx_chg": (ic - idx_chg_today
                        if (ic is not None and idx_chg_today is not None)
                        else None),
            "sec_d": (sc - sec_chg_today
                      if (sc is not None and sec_chg_today is not None)
                      else None),
            "gap": rows[i + 1]["open"] / r["close"] - 1 if i + 1 < len(rows) else None,
            "similarity_score": score,
            "weight": (math.exp(-min(max(0.0, score - top[0][0]), 6.0) / 0.9)
                       if CFG.SIMILARITY_WEIGHTING else 1.0),
            "_match_i": i,        }
        # 时间衰减（L1样本；与_pool_match同款，消融回测证实有益）
        if CFG.TIME_DECAY_ENABLED:
            try:
                age = (time.mktime(time.strptime(
                    time.strftime("%Y-%m-%d"), "%Y-%m-%d"))
                    - time.mktime(time.strptime(r["date"], "%Y-%m-%d"))) / 86400.0
                if age > CFG.TIME_DECAY_DAYS:
                    sample["weight"] *= max(
                        CFG.TIME_DECAY_RATE,
                        1.0 - (age - CFG.TIME_DECAY_DAYS) / 365.0 * 0.5)
            except (ValueError, TypeError):
                pass
        # 扩展样本：记录T+1到T+max_pred_days的相对前日收盘涨跌幅
        # 与 Open→Close/High/Low（盘中预测用，逻辑与今开锚定一致）
        for d in range(1, max_pred_days + 1):
            if i + d < len(rows):
                nd = rows[i + d]
                prev_c = rows[i + d - 1]["close"] if i + d - 1 >= 0 else r["close"]
                op = nd.get("open") or prev_c
                sample[f"n{d}_date"] = nd["date"]
                sample[f"n{d}_cl"] = nd["close"] / prev_c - 1
                sample[f"n{d}_hi"] = nd["high"] / prev_c - 1
                sample[f"n{d}_lo"] = nd["low"] / prev_c - 1
                sample[f"n{d}_oc"] = nd["close"] / op - 1 if op > 0 else None
                sample[f"n{d}_oh"] = nd["high"] / op - 1 if op > 0 else None
                sample[f"n{d}_ol"] = nd["low"] / op - 1 if op > 0 else None
            else:
                for suf in ("date", "cl", "hi", "lo", "oc", "oh", "ol"):
                    sample[f"n{d}_{suf}"] = None
        samples.append(sample)
    # 样本分层筛选：① 量能状态+板块接近 ② 开盘缺口接近 ③ 全部
    # （v6.5.3 大盘±0.8pp 条件默认关——预测只参考自身；开启见 match_idx_env）
    for s in samples:
        s["regime"] = vol_regime(s.get("vr"))
    sel_ctx = [s for s in samples
               if s["regime"] == cur_regime
               and (s["sec_d"] is None or abs(s["sec_d"]) <= 1.2)]
    if CFG.MATCH_IDX_ENV:
        sel_ctx = [s for s in sel_ctx
                   if s["idx_chg"] is not None and abs(s["idx_chg"]) <= 0.8]
    sel_gap = [s for s in samples if abs(s["gap"] * 100 - gap_today) <= 1.0]
    if len(sel_ctx) >= 3:
        src, filter_note = (sel_ctx,
                            f"量能({cur_regime})筛选" if not CFG.MATCH_IDX_ENV
                            else f"量能({cur_regime})+大盘(±0.8pp)筛选")
    elif len(sel_gap) >= 3:
        src, filter_note = sel_gap, "按开盘缺口筛选"
    else:
        src, filter_note = samples, "使用全部样本"
    # 去重挑选：间隔 W//2 → 不足则分级放宽(3/1)，避免样本被砍光
    src_sorted = sorted(src, key=lambda x: x.get("similarity_score", 9.0))
    picked = []

    def _pick(gap):
        pl, used = [], []
        for s in src_sorted:
            ii = s.get("_match_i")
            if ii is not None and any(abs(ii - j) < gap for j in used):
                continue
            pl.append(s)
            if ii is not None:
                used.append(ii)
            if len(pl) >= TOPK:
                break
        return pl

    # v6.1.5 热修⑦：首选 W（样本窗口互不重叠），不足再逐级放宽；
    # 原来首档就 W//2，选出的样本窗口彼此重叠一半（同一次波动被重复计入，
    # 融合权重被同一行情灌水）。
    for gap in (W, max(3, W // 2), 3, 1):
        picked = _pick(gap)
        if len(picked) >= min(TOPK, 6):
            break
    if picked:
        src = picked

    # ---- 二三级样本池：L2 同行业(传统行业+ETF) / L3 已删 ----
    # 题材行业/ETF 只用 L1（交易回测：题材L2无增益，ETF L2劣于持有）
    level_map = {}
    pool_note = ""
    my_info = get_stock_info(full) or {}
    solo_l1 = _is_etf(full) or _is_theme_industry(my_info.get("industry"))
    if solo_l1:
        pool_note = "样本池: 题材/ETF仅L1"
    elif CACHE_OK and pool_info:
        try:
            if progress:
                progress("拉取同行/同市值层K线(首次回填较慢)...")
            level_map = _load_pools(pool_info, cur, vr_now,
                                    idx_chg_by_date, idx_chg_today,
                                    progress, cur_ctx=cur_ctx)
            parts = [f"{LV_LABEL['L1']}{len(src)}"]
            parts += [f"{LV_LABEL[k]}{len(v)}"
                      for k, v in sorted(level_map.items()) if v]
            pool_note = "样本池: " + "+".join(parts)
        except Exception as e:
            pool_note = f"样本池不可用({e.__class__.__name__})"

    # ---- 三级加权融合：L1 0.6 / L2 0.3 / L3 0.1 ----
    levels = [("L1", src)] + [(k, v) for k, v in sorted(level_map.items())
                              if v]
    # 当日涨跌停幅度（f小数；复牌/上市首日不设限等 → None 不钳制）
    lim_pct = _limit_pct(full, (q.get("name") or ""), today_str)
    limit_frac = (lim_pct / 100.0) if lim_pct else None
    t_pred, pred, clamped, tpred_bar = _fusion_prediction(
        o_today, pre_open, live, levels,
        lim=limit_frac, prev_close=prev_close)
    
    # ---- 多日预测：T+1到T+10 ----
    multi_pred = _multi_day_prediction(o_today, levels,
                                       max_days=CFG.PRED_MAX_DAYS,
                                       lim=limit_frac)

    # 指标基于 匹配历史(+今日盘中) 计算
    disp_rows = rows + ([live] if live else [])
    closes_i = [r["close"] for r in disp_rows]
    dif, dea, mhist = calc_macd(closes_i)
    k_, d_, j_ = calc_kdj(disp_rows)
    r6, r12 = (calc_rsi(closes_i, INDP("RSI_SHORT")),
               calc_rsi(closes_i, INDP("RSI_LONG")))
    b_mid, b_up, b_low = calc_boll(closes_i)
    pdi_a, mdi_a, adx_a = calc_adx(disp_rows)
    mas = {n: sma_period(closes_i, n) for n in MA_COLORS}

    # ---- 所选策略（meta缓存，5日过期；无缓存用默认多维·稳健）----
    # v6.6.0：启用外部策略（股票策略工坊）→ 直接用导入规则，不读消融缓存、
    # 不参与消融；风险偏好不生效，交易层改用止损/止盈/最长持有参数。
    # v7.3.0：test（sm701 实验档）已删除——A 股走消融/缓存；多市场
    # （hk/us/futures/crypto）由外接算法直出（[predict] sm701_ext 开关；
    # 接入才出买卖点，断开只看行情）。
    strat = None
    mk = _market_of(full)
    if mk != "cn":
        # v6.6.5 多市场策略链：工坊绑定（显式）> sm70x 直出（默认）。
        # v7.4.0：crypto 生产三模型已接入（h10 分时特征缺失时自动 h1/h5）。
        bound = studio_bound_strategy(mk)
        if bound:
            strat = bound
        elif (CFG.SM701_EXT_ON and mk in _SM701_MK
              and _sm701_available(mk)):
            _local = False
            try:
                _local = bool(sm701_has_model(mk))
            except Exception:
                _local = False
            if _local:
                _label = f"sm70x外接算法·{_MARKET_LABELS[mk]}（直出，不消融）"
            else:
                # v7.5.21：无本地模型 → 云 API 最新一日概率（历史段无信号）
                _label = (f"sm70x云端·{_MARKET_LABELS[mk]}"
                          "（仅最新一日；本地模型未装）")
            # v7.5.79：加密日K走日线模型（加密小时概率仅日线缺失时兜底，
            # 不再把策略标成「加密小时」）
            strat = {"algo": "sm701", "mode": "sm701",
                     "params": dict(_SM701_EXT_RISK),
                     "label": _label}
        # 未接入外接算法：strat 保持 None → 只看行情不出买卖点
    if not strat:
        strat = studio_active_strategy()
    if not strat:
        # v6.6.5：缓存过期不再丢弃旧策略——沿用出买卖点（_stale 标记），
        # 同时 _ensure_strategy 后台跑新一轮消融，完成后自动替换。
        strat = load_strategy(full, allow_stale=True)
    if strat and strat.get("_stale"):
        strat = dict(strat)
        strat["label"] = ((strat.get("label") or "旧策略")
                          + "·缓存已过期(沿用)")
    rp = dict(strat["params"]) if (strat and strat.get("params")) \
        else CFG.risk_params()
    sel_algo = (strat or {}).get("algo", "composite")
    if sel_algo not in ALGO_LABEL:
        sel_algo = "composite"
    sel_mode = (strat or {}).get("mode") or CFG.RISK_MODE
    # v7.3.5：缓存里的 sm701 策略若已被开关关闭/模型缺失，不再沿用，
    # 回退多维评分（否则图上无买卖点且不触发兜底）。
    if sel_algo == "sm701" and not _sm701_strategy_usable(mk):
        log.info("sm701 策略不可用（开关关闭/模型缺失），%s 回退多维评分", full)
        strat = None
        sel_algo = "composite"
        sel_mode = CFG.RISK_MODE
        rp = CFG.risk_params()
    # ---- v7.5.33：港股上行概率直取 sm701（用户口径）----
    # 港股 T+1 上行概率不再用 analog 样本融合：sm701 接入可用时取其 h1
    # 概率（历史落盘+实时复算，与买卖点同口径）；OHLC 分位区间仍为 analog
    # 参考。prob_source/prob_date 供展示侧标注来源与概率日期（模型换版
    # 复算未接通时概率停在落盘末日，日期标签可见）。缺概率/开关关→保持
    # analog 口径不变。A股/其它市场不受影响。
    if mk == "hk" and _sm701_strategy_usable("hk"):
        try:
            _hk_probs = sm701_prob_map(
                full, [r.get("date") for r in disp_rows[-10:]])
            _hk_last = disp_rows[-1]["date"]
            _hk_d = max((d for d in _hk_probs if d and d <= _hk_last),
                        default=None)
            if _hk_d is not None:
                t_pred["up_prob"] = float(_hk_probs[_hk_d])
                t_pred["prob_source"] = "sm701"
                t_pred["prob_date"] = _hk_d
                if multi_pred:
                    multi_pred[0]["up_prob"] = t_pred["up_prob"]
        except Exception:
            log.exception("港股 sm701 上行概率读取失败(保持 analog)")
    # ---- auto 风险偏好（v7.3.1）：大盘 BOLL 带内位置三等分动态解析 ----
    # 覆盖交易层参数与 sel_mode（信号兜底/异动覆盖跟随解析档）；算法仍来自
    # 消融缓存（缓存档=选股参考）。选用 hd auto 时消融选型环节不变，
    # 解析结果在「信号口径/波段提示」标注（无前视：只用最新一根日K）。
    _auto_risk = None
    if sel_mode == "auto" or CFG.RISK_MODE == "auto":
        try:
            _auto_risk = auto_boll_zone()
        except Exception:
            log.exception("auto 风险偏好解析失败(回退设置档)")
        if _auto_risk:
            sel_mode = _auto_risk["mode"]
            rp = dict(CFG.risk_params(mode=sel_mode))

    signals = []
    # ---- 懒加载（v6.6.5）：重信号算法（sm701/lgbm，需全市场模型复算/
    # 滚动训练）由 GUI 传 defer_signals=True 跳过，先渲染K线/预测区间，
    # 再由 analyze_finish_signals 后台补算（App._signals_done 重绘）。
    # CLI 与完整报告路径默认 False，口径不变。analog 与异动覆盖块耦合深
    # （覆盖改判/报告专区），不在延后集合内。
    _defer_heavy = bool(defer_signals
                        and sel_algo in ("sm701", "dual_sm701", "lgbm"))
    # ---- 指标型策略：直接按该算法规则生成历史买卖点（近250根，同策略）----
    if sel_algo in ("macd", "kdj", "rsi", "boll", "ma_trend", "l1_pattern",
                    "chip_peak", "sector_rot", "vol_ratio", "lgbm",
                    "analog", "sm701", "dual_sm701", "studio") \
            and not _defer_heavy:
        try:
            if sel_algo == "chip_peak":
                raw = _sig_chip_peak(disp_rows)
            elif sel_algo == "sector_rot":
                raw = _sig_sector_rot(
                    disp_rows, industry=(my_info.get("industry") or ""))
            elif sel_algo == "analog":
                raw = _sig_analog(disp_rows, full)
            elif sel_algo == "dual_sm701":
                raw = _sig_dual_sm701(disp_rows, full, strat)
            elif sel_algo == "sm701":
                raw = _sig_sm701(disp_rows, full)
            elif sel_algo == "studio":
                raw = _sig_studio(disp_rows,
                                  (strat or {}).get("definition"))
            else:
                raw = {"macd": _sig_macd, "kdj": _sig_kdj, "rsi": _sig_rsi,
                       "boll": _sig_boll, "ma_trend": _sig_ma_trend,
                       "l1_pattern": _sig_l1_pattern,
                       "vol_ratio": _sig_vol_ratio,
                       "lgbm": _sig_lgbm,
                       "ah_premium": lambda r: _sig_ah_premium(r, full)}[sel_algo](disp_rows)
            cut = max(1, len(disp_rows) - 250)
            signals = [s for s in raw if s[0] >= cut]
        except Exception:
            log.exception("策略%s信号生成失败(回退多维评分)", sel_algo)
            sel_algo = "composite"
    # ---- 多维打分：与消融/回测同一口径（单源 _composite_signals）----
    # v6.5.1 热修②：展示侧不再手搓120根打分循环。旧循环与 _composite_signals
    # 分叉三处：BOLL多算下轨回升/上轨回落±1、SELL冷却写死5（回测用 rp）、
    # 弱势BUY+1只在展示侧生效——图上信号与消融评估的不是同一套。
    # 现全量生成再截后120根；弱势过滤与消融一致（不传 idx 图，不加严）。
    if sel_algo == "composite":
        try:
            _comp_all = _composite_signals(disp_rows, rp)
        except Exception:
            log.exception("多维评分信号生成失败")
            _comp_all = []
        _cut = max(1, len(disp_rows) - 120)
        signals = [s for s in _comp_all if s[0] >= _cut]

    # ---- 波段适合度路由：仅多维评分策略时替换信号；指标型策略尊重用户选择 ----
    band_score = _band_fit_score(disp_rows, mas, vr_arr)
    band_fit = band_score >= CFG.BAND_FIT_MIN
    if sel_algo == "studio":
        _sdef = (strat or {}).get("definition") or {}
        band_algo = f"外部策略·{_sdef.get('name', '策略工坊')}"
    elif sel_algo != "composite":
        band_algo = f"策略·{ALGO_LABEL.get(sel_algo, sel_algo)}"
    elif band_fit:
        band_algo = "波段·多维融合"
    else:
        # 不适合波段：改用长周期 MA20/MA60 趋势跟踪，信号少而稳
        t_signals = _trend_track_signals(disp_rows, mas,
                                         idx_chg_by_date, idx_chg_today)
        if t_signals:
            signals = t_signals
            band_algo = "趋势跟踪·MA20/60"
        else:
            # 趋势跟踪零信号（震荡股无MA金叉）→ 回退多维信号，避免无买卖点
            band_algo = "趋势跟踪·MA20/60（无信号→回退多维）"
    # 连续同向信号压缩：同一轮机会只保留首个 B/S 标注（回测开平仓语义不变）
    signals = _dedup_signals(signals)
    # ---- 激进档「多交易」兜底：所选策略近250日信号过少时改用多维评分 ----
    # （沿用该档风险参数：激进买点门槛1），保证震荡区间
    # （如 5~6 元箱体）也能标出足够波段买卖点。只影响展示与样本内统计，不改动消融缓存。
    _win = max(1, len(disp_rows) - 250)
    _recent_n = len([s for s in signals if s[0] >= _win])
    _min_need = 8 if sel_mode == "激进" else 2
    # 外接算法（sm701）/外部策略显式规则：信号少也不混入多维评分；
    # 懒加载延后时同样跳过（后台补算后再按同规则兜底，避免先画兜底信号
    # 又被外接算法信号替换造成误导）。
    if sel_mode not in ("sm701", "外部策略") and sel_algo != "dual_sm701" \
            and not _defer_heavy and _recent_n < _min_need:
        try:
            _fb = [s for s in _composite_signals(disp_rows, rp)
                   if s[0] >= max(1, len(disp_rows) - 120)]
        except Exception:
            log.exception("信号过少兜底失败")
            _fb = []
        if _fb:
            signals = _dedup_signals(_fb)
            _why = (f"近250日仅{_recent_n}个信号" if _recent_n
                    else "近250日无信号")
            band_algo += f"（{_why} → 兜底改用多维评分·{sel_mode}）"
    band_note = f"波段适合度 {band_score:.0f}/100 → {band_algo}"
    if _auto_risk:
        band_note += (f"｜auto 风险偏好：BOLL位置 {_auto_risk['pos']:.0%} → "
                      f"{_auto_risk['mode']}（{_auto_risk['date']}）")
    if sel_algo == "studio":
        _bits = []
        if rp.get("stop_loss_pct"):
            _bits.append(f"止损{rp['stop_loss_pct']:g}%")
        if rp.get("take_profit_pct"):
            _bits.append(f"止盈{rp['take_profit_pct']:g}%")
        if rp.get("max_hold_days"):
            _bits.append(f"最长持有{int(rp['max_hold_days'])}天")
        band_note += "｜交易参数: " + ("、".join(_bits) if _bits
                                       else "仅按策略信号")

    # ---- v6.3.0 异动·全市场相似（激进/均衡专属，默认开启）----
    # ①历史异动信号并入图表/回测（因果生成，可参与消融与单股 bt_stats）；
    # ②最新一日方向明确时覆盖近端相反信号；分歧维持原策略。
    analog = None
    if (not quick and CFG.ANALOG_OVERRIDE
            and sel_mode not in ("保守", "sm701", "外部策略")):
        _asigs = []
        if sel_algo != "analog":      # 策略本身就是 analog 时避免重复生成
            try:
                _asigs = _sig_analog(disp_rows, full, mode=sel_mode)
            except Exception:
                log.exception("异动历史信号生成失败(忽略)")
        if _asigs:
            signals = _dedup_signals(
                sorted(signals + _asigs, key=lambda s: s[0]))
            band_algo = f"异动·全市场相似（{sel_mode}）+ 原策略"
        try:
            analog = analog_scan(full, disp_rows, mode=sel_mode,
                                 progress=progress)
        except Exception:
            log.exception("异动相似分析失败(忽略)")
            analog = None
    if analog and analog.get("trigger"):
        _verdict = analog.get("verdict")
        if _verdict in ("BUY", "SELL"):
            _li = len(disp_rows) - 1
            signals = [s for s in signals
                       if not (s[0] >= _li - 2 and s[2] != _verdict)]
            _same_recent = any(s[2] == _verdict for s in signals
                               if s[0] >= _li - 2)
            if not _same_recent:
                signals.append((_li, disp_rows[_li]["date"], _verdict,
                                analog["reason"]))
            band_algo = f"异动·全市场相似（{sel_mode}）"
            band_note = (f"异动触发 {analog['event_date']}（{analog['kind']}）"
                         f"→ 全市场相似 {analog['n']} 例，覆盖原策略："
                         f"{'买入' if _verdict == 'BUY' else '卖出'} "
                         f"{analog.get('advice', '')}")
        else:
            band_note += (f" | 异动触发但相似样本分歧"
                          f"（{analog.get('n', 0)}例），维持原策略")

    # v7.5.10：压缩后再做 crypto MA60 闸门（避免连续 SELL 被 dedup 吞掉）
    signals = _sm702_filter(
        _crypto_trend_filter(signals, disp_rows, full), disp_rows, full)

    vols = [r["vol"] for r in disp_rows]
    cur_px = q["price"] if q and q.get("price") else disp_rows[-1]["close"]
    chips = None
    try:
        # 真实换手（总股本取自 stocks.mktcap / 现价；缺失时 calc_chips 退回启发式）
        _mk = (get_stock_info(full) or {}).get("mktcap") or 0
        _shares = (_mk / cur_px) if (_mk > 0 and cur_px and cur_px > 0) \
            else None
        chips = calc_chips(disp_rows, cur_px, shares=_shares)
    except Exception:
        pass

    # ---- 综合评估：多维打分，作为买卖点综合参考 ----
    action = None
    try:
        i = len(disp_rows) - 1
        c = disp_rows[i]["close"]
        pc = disp_rows[i - 1]["close"] if i else c
        items = []
        vols_d = [r.get("vol") or 0.0 for r in disp_rows]
        ma20, ma20p = mas[20][i], mas[20][i - 1] if i else None
        if ma20 and ma20p:
            if c > ma20 and ma20 > ma20p:
                items.append(("MA20趋势", 1, "价站上MA20且MA20向上"))
            elif c < ma20 and ma20 < ma20p:
                items.append(("MA20趋势", -1, "价跌破MA20且MA20向下"))
            else:
                items.append(("MA20趋势", 0, "MA20方向不明"))
        dif_i, dea_i = dif[i], dea[i]
        mh_i, mh_p = mhist[i], mhist[i - 1] if i else None
        if None not in (dif_i, dea_i, mh_i, mh_p):
            if dif_i > dea_i and mh_i >= mh_p:
                items.append(("MACD", 1, "DIF>DEA且柱体走强"))
            elif dif_i < dea_i and mh_i <= mh_p:
                items.append(("MACD", -1, "DIF<DEA且柱体走弱"))
            else:
                items.append(("MACD", 0, "多空转换中"))
        k_i, d_i, j_i = k_[i], d_[i], j_[i]
        if None not in (k_i, d_i):
            if k_i > d_i and j_i < 90:
                items.append(("KDJ", 1, f"K{k_i:.0f}>D{d_i:.0f}"))
            elif k_i < d_i and j_i > 10:
                items.append(("KDJ", -1, f"K{k_i:.0f}<D{d_i:.0f}"))
            else:
                items.append(("KDJ", 0, "超买超卖区待修复"))
        r6_i = r6[i]
        if r6_i is not None:
            if r6_i < 30:
                items.append(("RSI", 1, f"RSI{INDP('RSI_SHORT')}={r6_i:.0f} 超卖"))
            elif r6_i > 70:
                items.append(("RSI", -1, f"RSI{INDP('RSI_SHORT')}={r6_i:.0f} 超买"))
            else:
                items.append(("RSI", 0, f"RSI{INDP('RSI_SHORT')}={r6_i:.0f} 中性"))
        v_i = vols_d[i] if disp_rows[i].get("vol") else 0.0
        v5 = (sum(vols_d[max(0, i - 5):i]) / 5) if i >= 5 else 0.0
        if v_i and v5 and v_i > v5 * 1.2:
            if c > pc:
                items.append(("量价", 1, "放量上涨"))
            else:
                items.append(("量价", -1, "放量下跌"))
        else:
            items.append(("量价", 0, "量能平稳"))
        if chips:
            sup_i, res_i = chips.get("sup"), chips.get("res")
            if sup_i and c <= sup_i * 1.01:
                items.append(("筹码", 1, f"贴近支撑{sup_i:.2f}"))
            elif res_i and c >= res_i * 0.99:
                items.append(("筹码", -1, f"贴近压力{res_i:.2f}"))
            elif chips["p5"] <= c <= chips["p95"]:
                items.append(("筹码", 0, "处于筹码密集区中部"))
        # 布林带：位置 + 中轨方向
        bu_i, bl_i, bm_i = b_up[i], b_low[i], b_mid[i]
        if None not in (bu_i, bl_i, bm_i):
            bm_p = b_mid[i - 1] if i else None
            mid_up = (bm_p is not None and bm_i > bm_p)
            if c > bu_i:
                items.append(("布林带", -1,
                              f"高于上轨{bu_i:.2f} 超买注意回落"))
            elif c < bl_i:
                items.append(("布林带", 1,
                              f"低于下轨{bl_i:.2f} 超卖关注反弹"))
            elif c > bm_i and mid_up:
                items.append(("布林带", 1,
                              f"中轨{bm_i:.2f}上方且中轨向上"))
            elif c < bm_i and not mid_up:
                items.append(("布林带", -1,
                              f"中轨{bm_i:.2f}下方且中轨向下"))
            else:
                items.append(("布林带", 0,
                              f"中轨{bm_i:.2f}附近 方向不明"))
        # ADX：趋势强度
        a_i, p_i, m_i = adx_a[i], pdi_a[i], mdi_a[i]
        if None not in (a_i, p_i, m_i):
            if a_i >= 25:
                items.append(("ADX", 1 if p_i > m_i else -1,
                              f"ADX={a_i:.0f} 强趋势"
                              f"{'偏多' if p_i > m_i else '偏空'}"))
            elif a_i >= INDP("ADX_TH"):
                items.append(("ADX", 1 if p_i > m_i else -1 if p_i != m_i else 0,
                              f"ADX={a_i:.0f} 趋势形成中"))
            else:
                items.append(("ADX", 0, f"ADX={a_i:.0f} 无趋势震荡"))
        up_p = t_pred["up_prob"]
        _up_lab = "sm701预测" if t_pred.get("prob_source") == "sm701" \
            else "统计预测"
        if up_p >= 0.55:
            items.append((_up_lab, 1, f"上行概率{up_p*100:.0f}%"))
        elif up_p <= 0.45:
            items.append((_up_lab, -1, f"上行概率{up_p*100:.0f}%"))
        else:
            items.append((_up_lab, 0, f"上行概率{up_p*100:.0f}%"))
        # 多日预测趋势评估
        if multi_pred and len(multi_pred) >= 3:
            short_trend = multi_pred[2]["cum_cl"] if len(multi_pred) >= 3 else 0
            mid_trend = multi_pred[min(4, len(multi_pred) - 1)]["cum_cl"] if len(multi_pred) >= 5 else short_trend
            
            if short_trend > 0.02 and mid_trend > 0.03:
                items.append(("多日预测", 1, f"短期+{short_trend*100:.1f}% 中期+{mid_trend*100:.1f}% 看涨"))
            elif short_trend < -0.02 and mid_trend < -0.03:
                items.append(("多日预测", -1, f"短期{short_trend*100:.1f}% 中期{mid_trend*100:.1f}% 看跌"))
            elif short_trend > 0.01:
                items.append(("多日预测", 1, f"短期+{short_trend*100:.1f}% 偏多"))
            elif short_trend < -0.01:
                items.append(("多日预测", -1, f"短期{short_trend*100:.1f}% 偏空"))
            else:
                items.append(("多日预测", 0, f"短期{short_trend*100:+.1f}% 震荡"))
        if samples:
            avg1 = sum(x["n1_cl"] for x in samples if x.get("n1_cl") is not None) / len(samples)
            items.append(("相似样本", 1 if avg1 > 0 else -1,
                          f"次日均涨跌{avg1*100:+.1f}%"))
        # 各维度加权求和（权重与信号打分共用 CFG.IND_W）；
        # v7.5.26：0 权维度（KDJ）整行剔除，避免 [+]/[-] 标记误导有贡献
        items = [it for it in items
                 if CFG.IND_W.get(it[0], 1.0) != 0 or it[0] not in CFG.IND_W]
        score = sum(int(round(s * CFG.IND_W.get(lab, 1.0)))
                    for lab, s, _ in items)
        if score >= 4:
            verdict = "多维共振偏多·买点参考"
        elif score >= 2:
            verdict = "略偏多·轻仓试探"
        elif score > -2:
            verdict = "多空交织·观望"
        elif score > -4:
            verdict = "略偏空·减仓留意"
        else:
            verdict = "多维共振偏空·卖点参考"
        action = {"score": score, "verdict": verdict, "items": items,
                  "band_fit": band_fit, "band_score": band_score,
                  "band_note": band_note}
    except Exception:
        log.exception("综合评估计算失败(action=None)")

    # ---- 回测统计：基于全部历史信号计算胜率/盈亏/年化（按所选策略参数）----
    bt_stats = None
    if signals and len(signals) >= 2:
        try:
            bt_stats = backtest_signals(disp_rows, signals, rp=rp, full=full)
        except Exception:
            log.exception("回测统计失败(bt_stats=None)")

    # ---- 幽灵K线：T+5 / T+10（白色虚线边框，随所选策略融合预测）----
    # T+1 已由 pred 承担（slice_view 追加）；增量加载时同口径重算（见 _apply_progressive）
    ghosts = _build_ghosts(o_today, multi_pred)

    # ---- v7.5.25：新增副图指标（复用策略工坊算法，与工坊同源同参数默认）----
    # CCI/WR/MFI/ATR 周期14、BIAS 6、ROC/PSY 12、OBV 累计；预热期 None。
    ind_ext = {}
    try:
        _p14 = {"period": 14}
        ind_ext = {
            "cci": _st_ind_cci(disp_rows, _p14),
            "wr": _st_ind_williams_r(disp_rows, _p14),
            "bias": _st_ind_bias(disp_rows, {"period": 6}),
            "obv": _st_ind_obv(disp_rows, {}),
            "mfi": _st_ind_mfi(disp_rows, _p14),
            "roc": _st_ind_roc(disp_rows, {"period": 12}),
            "psy": _st_ind_psy(disp_rows, {"period": 12}),
            "atr": _st_ind_atr(disp_rows, _p14),
        }
    except Exception:
        log.exception("新增副图指标计算失败(忽略)")

    return {
        "quote": q, "full_code": full, "disp_rows": disp_rows,
        "anchor": anchor, "pre_open": pre_open, "stale_snap": stale_snap,
        "industry": (sec_name or (my_info.get("industry") or "")),
        "turnover": (q.get("turnover") if q.get("turnover") is not None
                     else my_info.get("turnover")),
        "analog": analog,
        "t_pred_label": t_pred_label,
        "phase": phase, "next_label": next_label,
        "tpred_bar": tpred_bar,
        "t5_pred": t_pred.get("t5"),
        "pred": pred, "t_pred": t_pred, "multi_pred": multi_pred,
        "ghosts": ghosts, "o_today": o_today,
        "strategy": strat,
        "risk_mode": (strat or {}).get("mode",
                                       CFG.RISK_MODE if sel_algo == "composite"
                                       else "稳健"),
        "sel_algo": sel_algo,
        "samples": samples, "src_n": len(src),
        "filtered": src is not samples,
        "filter_note": filter_note,
        "levels": [{"key": k, "label": LV_LABEL[k], "n": len(smp),
                    "samples": smp,
                    "up_prob": (len([s for s in smp if s.get("n1_cl") is not None and s["n1_cl"] > 0])
                                / len(smp)) if smp else 0.5}
                   for k, smp in levels],
        "pool_note": pool_note,
        "idx_chg_today": idx_chg_today, "vr_now": vr_now,
        "cur_regime": cur_regime,
        "sector_name": sec_name, "sector_chg_today": sec_chg_today,
        "ind": {"ma": mas, "dif": dif, "dea": dea, "mhist": mhist,
                "k": k_, "d": d_, "j": j_, "rsi6": r6, "rsi12": r12,
                "boll_mid": b_mid, "boll_up": b_up, "boll_low": b_low, "pdi": pdi_a, "mdi": mdi_a, "adx": adx_a,
                "vr_arr": vr_arr, **ind_ext},
        "vols": vols,
        "chips": chips,
        "action": action,
        "signals": signals,
        "bt_stats": bt_stats,
        "band_fit": band_fit, "band_score": band_score,
        "band_algo": band_algo, "band_note": band_note,
        "gap_today": gap_today, "prev_close": prev_close,
        "has_live": bool(live),
        "live_high": live["high"] if live else None,
        "live_low": live["low"] if live else None,
        "clamped": clamped,
        "quick": bool(quick),
        "pending_signals": _defer_heavy,
        "offline": bool(offline),
        "_ctx": {
            "full": full, "o_today": o_today, "pre_open": pre_open,
            "live": live, "src": src, "cur": cur,
            "cur_ctx": cur_ctx,
            "vr_now": vr_now, "idx_chg_by_date": idx_chg_by_date,
            "idx_chg_today": idx_chg_today, "gap_today": gap_today,
            "prev_close": prev_close, "pool_info": pool_info,
            "limit": limit_frac,
        },
    }


def analyze_finish_signals(res, progress=None):
    """懒加载第二段（v6.6.5）：补算被 defer_signals 跳过的策略信号与回测统计。

    App 先用 `analyze(..., defer_signals=True)` 渲染K线/预测区间（重算法如
    sm701 全市场复算 ~110s 不再阻塞首屏），再由后台线程调本函数补齐
    `res["signals"]/["bt_stats"]` 与波段兜底标注；GUI 收到后 `_rerender()`
    叠画买卖点。信号生成器、250 根截断、密度兜底与 analyze 主路径同口径；
    失败时回退多维评分（同主路径）。仅处理 sm701/lgbm 两种延后算法，
    其他算法直接原样返回。"""
    if not res.get("pending_signals"):
        return res
    disp_rows = res.get("disp_rows") or []
    if not disp_rows:
        res["pending_signals"] = False
        return res
    strat = res.get("strategy") or {}
    sel_algo = res.get("sel_algo") or "composite"
    rp = dict(strat["params"]) if strat.get("params") else CFG.risk_params()
    sel_mode = strat.get("mode") or CFG.RISK_MODE
    full = res.get("full_code") or ""
    try:
        if sel_algo == "dual_sm701":
            raw = _sig_dual_sm701(disp_rows, full, strat)
        elif sel_algo == "sm701":
            raw = _sig_sm701(disp_rows, full)
        else:
            raw = _sig_lgbm(disp_rows)
        cut = max(1, len(disp_rows) - 250)
        signals = [s for s in raw if s[0] >= cut]
    except Exception:
        log.exception("策略%s信号后台生成失败(回退多维评分)", sel_algo)
        sel_algo = "composite"
        signals = []
    if sel_algo == "composite":
        try:
            _comp_all = _composite_signals(disp_rows, rp)
        except Exception:
            log.exception("后台多维评分信号生成失败")
            _comp_all = []
        signals = [s for s in _comp_all
                   if s[0] >= max(1, len(disp_rows) - 120)]
        res["sel_algo"] = "composite"
    # 连续同向压缩 + 密度兜底（与 analyze 主路径同规则）
    signals = _dedup_signals(signals)
    _win = max(1, len(disp_rows) - 250)
    _recent_n = len([s for s in signals if s[0] >= _win])
    _min_need = 8 if sel_mode == "激进" else 2
    _fb_applied = False
    if sel_mode not in ("sm701", "外部策略") and sel_algo != "dual_sm701" \
            and _recent_n < _min_need:
        try:
            _fb = [s for s in _composite_signals(disp_rows, rp)
                   if s[0] >= max(1, len(disp_rows) - 120)]
        except Exception:
            log.exception("后台信号过少兜底失败")
            _fb = []
        if _fb:
            signals = _dedup_signals(_fb)
            _why = (f"近250日仅{_recent_n}个信号" if _recent_n
                    else "近250日无信号")
            res["band_algo"] = res.get("band_algo", "") + \
                f"（{_why} → 兜底改用多维评分·{sel_mode}）"
            _fb_applied = True
    signals = _sm702_filter(
        _crypto_trend_filter(signals, disp_rows, full), disp_rows, full)
    res["signals"] = signals
    bt_stats = None
    if len(signals) >= 2:
        try:
            bt_stats = backtest_signals(disp_rows, signals, rp=rp,
                                         full=res.get("full_code") or "")
        except Exception:
            log.exception("后台回测统计失败(bt_stats=None)")
    res["bt_stats"] = bt_stats
    if _fb_applied:
        res["band_note"] = (f"波段适合度 {res.get('band_score', 0):.0f}/100"
                            f" → {res.get('band_algo', '')}")
        if isinstance(res.get("action"), dict):
            res["action"]["band_note"] = res["band_note"]
    res["pending_signals"] = False
    return res


# ================= v4.0 自适应ML研究引擎 =================
# 设计约束（防数据泄漏）：
#   1. 特征只用 T 日及以前数据；标签 = Close[T+H]/Close[T]-1 仅作训练目标
#   2. StandardScaler / Lasso 因子筛选 / Horizon 选择 全部只看训练段
#   3. Walk-Forward 扩展窗：每折用折前全部数据训练，折内预测，折间不重叠
#   4. LightGBM 超参先验固定（浅树/少叶/强正则/子采样），不用 Test 调参
#   5. ATR/移动止盈风控保留为对照退出（消融 + 极端行情防火墙），不删除

_V4_FACTORS = ("l1_up", "l1_ret", "bias20", "bias60", "ret5", "ret10",
               "ret20", "rsi14", "atr_pct", "vola20", "volchg",
               "mkt5", "ind5")
_V4_HORIZONS = (1, 5, 10)
_V4_FOLD = 40            # Walk-Forward 折大小（交易日）
_V4_WARMUP = 60          # 因子预热期
_V4_TRAIN_MIN = 180      # 首折最少训练样本
_V4_EMBARGO = 5          # 训练/测试折间 embargo（根），防标签通过自相关泄漏
_V4_QTS = (10, 25, 50, 75, 90)
# v4.0.1：去掉佣金/印花税（记 0），只保留滑点——用户实际交易成本以滑点为主；
# 键名保留以兼容旧报告结构，数值为 0 时乘法天然退化
_V4_COST = {"slip": 0.001, "commission": 0.0, "stamp": 0.0}
_V4_CAPITAL = 1_000_000.0
# 预测缓存版本：**改因子/模型/折参数代码后必须 +1**，否则旧缓存被误用
_V4_CACHE_VER = "3"

# 三档风险：同一套 v4 模型输出上的不同决策层参数（不分别训练）
# a_th 为自适应分数的 σ 阈值（训练段标准化后）
_V4_TIERS = {
    "保守": {"p_th": 0.62, "r_th": 0.012, "a_th": 1.00,
             "frac": 0.12, "max_pos": 10, "exit_p": 0.50},
    "平衡": {"p_th": 0.55, "r_th": 0.006, "a_th": 0.70,
             "frac": 0.20, "max_pos": 6, "exit_p": 0.45},
    "激进": {"p_th": 0.52, "r_th": 0.000, "a_th": 0.40,
             "frac": 0.33, "max_pos": 4, "exit_p": 0.45},
}

# LightGBM 先验超参（防过拟合：浅树/少叶/强正则/子采样，不按Test调）
_V4_LGBM = {"objective": "regression", "num_leaves": 15, "max_depth": 4,
            "learning_rate": 0.05, "n_estimators": 200,
            "min_child_samples": 40, "subsample": 0.8, "subsample_freq": 1,
            "colsample_bytree": 0.8, "reg_lambda": 1.0, "reg_alpha": 0.0,
            "random_state": 42, "n_jobs": 1, "verbose": -1}


# 分档默认规则补丁（backtest_v4_entry_exit_opt.py 进入/退出专项，2026-09-13）：
# - 保守：新增低分化入场闸门 disp_max=0.5（行业离散度因果分位≤0.5 才开新仓）。
#   T12选参 / S3留出切片 / 5折滚动WF / 连续滚动 四口径一致改善，且
#   disp_max 0.4~0.7 为平台非孤峰（见 research/v4_entry_exit_opt.json）。
#   另叠加 Rot-T10only（h_only=10+冷却5+最短持有5+行业前30%）：连续滚动
#   P50 -10.8%→+6.3%、最差窗 -20.5%→-4.6%、逐折 3/5 胜且两处巨亏折修复
#   （validate：研究脚本 / README 进入退出专节）。
# - 平衡：p_up 退出阈值 0.45→0.50（各口径一致小幅改善）。
# - 激进：无稳健胜出候选（weak 止损切片口径好、连续口径差，属口径矛盾），
#   维持默认；Rot-T10only 对激进削左尾但压上限（逐折中位反而略降），保留
#   为 _V4_VARIANTS 可选变体，不写死默认。详见 opt 报告与 README。
# - 同时修正 disp_rank 前视：原全样本 argsort 排名 → 截至当日的扩张窗口
#   分位（60 个有效日起），旧 disp 系变体（如 RotT10+DispHi）成绩作废。
# 注：每股「多算法消融选策略」是独立机制（run_ablation /
# backtest_strategy_ablation.py），本补丁只作用于 v4 组合默认。
_V4_TIER_EXTRA = {
    "保守": {"weak_q": 25, "weak_mkt": -0.006, "disp_max": 0.5,
             "h_only": 10, "cooldown": 5, "min_hold": 5, "rot_top": 0.70},
    "平衡": {"weak_q": 25, "weak_mkt": -0.006, "exit_p": 0.50},
    "激进": {},
}


def _v4_deps():
    """依赖探测：缺库时如实记录，不偷偷换模型。"""
    out = {}
    for m in ("numpy", "sklearn", "lightgbm", "scipy"):
        try:
            mod = __import__(m)
            out[m] = getattr(mod, "__version__", "?")
        except ImportError:
            out[m] = None
    return out


def _v4_rankic(a, b):
    """Spearman 秩相关（numpy 实现）。样本不足/无差异返回 None。"""
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    m = np.isfinite(a) & np.isfinite(b)
    a, b = a[m], b[m]
    if len(a) < 25:
        return None
    ra = a.argsort().argsort().astype(np.float64)
    rb = b.argsort().argsort().astype(np.float64)
    ra -= ra.mean()
    rb -= rb.mean()
    den = math.sqrt(float((ra * ra).sum()) * float((rb * rb).sum()))
    return float((ra * rb).sum() / den) if den > 0 else None


def _v4_roll_mean(a, w):
    """滚动均值（NaN 感知：窗口内跳过缺失，不向后续传播）。"""
    a = np.asarray(a, float)
    n = len(a)
    out = np.full(n, np.nan)
    if n >= w:
        x = np.nan_to_num(a, nan=0.0)
        v = np.isfinite(a).astype(float)
        cx = np.insert(np.cumsum(x), 0, 0.0)
        cv = np.insert(np.cumsum(v), 0, 0.0)
        cnt = cv[w:] - cv[:-w]
        s = cx[w:] - cx[:-w]
        out[w - 1:] = np.divide(s, cnt,
                                out=np.full_like(s, np.nan), where=cnt > 0)
    return out


def _v4_roll_std(a, w):
    m = _v4_roll_mean(a, w)
    m2 = _v4_roll_mean(np.asarray(a, float) ** 2, w)
    return np.sqrt(np.maximum(m2 - m * m, 0.0))


# ---- 市场/行业日收益上下文（worker 进程初始化时注入，只读） ----
_V4_MKT_CTX = None      # (dates, cumsum, bisect_right)
_V4_IND_CTX = None      # {industry: (dates, cumsum, bisect_right)}


def _v4_worker_init(mkt, ind):
    global _V4_MKT_CTX, _V4_IND_CTX
    from bisect import bisect_right as _br

    def _ctx(dct):
        if not dct:
            return None
        dates = sorted(dct)
        rets = np.array([dct[x] for x in dates], float)
        c = np.cumsum(np.insert(rets, 0, 0.0))
        return (dates, c, _br)

    _V4_MKT_CTX = _ctx(mkt)
    _V4_IND_CTX = {k: _ctx(v) for k, v in (ind or {}).items() if v}


def _v4_roll5_ret(ctx, d):
    """截至日期 d（含）近5个交易日的等权累计收益；不足按实际天数；缺→0。"""
    if ctx is None:
        return 0.0
    dates, c, br = ctx
    i = br(dates, d) - 1
    if i < 0:
        return 0.0
    j0 = max(0, i - 4)
    return float((c[i + 1] - c[j0]) / (i + 1 - j0))


def _v4_factor_matrix(bars, industry):
    """T 日因子矩阵（仅用 T 及以前数据）。返回 (F[n×13], aux dict)。

    因子：L1形态上行概率/相似样本收益（逐日匹配，与 _sig_l1_pattern 同口径）、
    MA20/60 乖离、5/10/20 日收益、RSI14、ATR14/Close、20日波动、量变(5/20)、
    大盘5日收益、行业5日收益（市场日历口径，停牌日不产生缺口）。"""
    n = len(bars)
    dates = [b["date"] for b in bars]
    close = np.array([(b["close"] if b["close"] else np.nan)
                      for b in bars], float)
    high = np.array([(b["high"] if b["high"] else np.nan)
                     for b in bars], float)
    low = np.array([(b["low"] if b["low"] else np.nan)
                    for b in bars], float)
    vol = np.array([(b.get("vol") or 0.0) for b in bars], float)
    F = np.full((n, len(_V4_FACTORS)), np.nan)
    fi = {f: k for k, f in enumerate(_V4_FACTORS)}

    lr = np.zeros(n)                    # lr[t]=log(c[t]/c[t-1])，与logret同口径
    lr[1:] = np.diff(np.log(np.maximum(close, 1e-9)))
    ret1 = np.zeros(n)
    ret1[1:] = close[1:] / close[:-1] - 1.0

    ma20 = _v4_roll_mean(close, 20)
    ma60 = _v4_roll_mean(close, 60)
    F[:, fi["bias20"]] = close / np.maximum(ma20, 1e-9) - 1.0
    F[:, fi["bias60"]] = close / np.maximum(ma60, 1e-9) - 1.0
    for k, f in ((5, "ret5"), (10, "ret10"), (20, "ret20")):
        F[k:, fi[f]] = close[k:] / np.maximum(close[:-k], 1e-9) - 1.0

    d1 = np.diff(close, prepend=close[:1])
    up = _v4_roll_mean(np.where(d1 > 0, d1, 0.0), 14)
    dn = _v4_roll_mean(np.where(d1 < 0, -d1, 0.0), 14)
    rsi = 100.0 - 100.0 / (1.0 + up / np.maximum(dn, 1e-12))
    rsi[(up + dn) <= 0] = 50.0
    F[:, fi["rsi14"]] = rsi

    tr = np.zeros(n)
    tr[1:] = np.maximum(high[1:] - low[1:], np.maximum(
        np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])))
    atr = _v4_roll_mean(tr, 14)
    F[:, fi["atr_pct"]] = atr / np.maximum(close, 1e-9)
    F[:, fi["vola20"]] = _v4_roll_std(lr, 20)
    v5 = _v4_roll_mean(vol, 5)
    v20 = _v4_roll_mean(vol, 20)
    F[:, fi["volchg"]] = v5 / np.maximum(v20, 1e-9) - 1.0

    if _V4_MKT_CTX is not None:
        F[:, fi["mkt5"]] = [_v4_roll5_ret(_V4_MKT_CTX, x) for x in dates]
    ictx = _V4_IND_CTX.get(industry) if _V4_IND_CTX else None
    if ictx is not None:
        F[:, fi["ind5"]] = [_v4_roll5_ret(ictx, x) for x in dates]
    else:
        F[:, fi["ind5"]] = 0.0

    # L1 形态两因子：逐日自身历史匹配（只用当日以前窗口，防前视）
    W = W_WINDOW
    L = lr[1:]                          # 与 logret(closes) 完全同口径
    for t in range(2 * W + 1, n - 1):
        cur = znorm(L[t - W:t])
        d_arr = _px_distances(L[:t], cur, W)
        ks = [k for k in range(len(d_arr)) if k + W <= t - W]
        if len(ks) < 6:
            continue
        ks.sort(key=lambda k: d_arr[k])
        ups = tot = sret = 0.0
        for k in ks[:CFG.TOPK]:
            j = k + W
            if j + 1 < n:
                tot += 1.0
                o = close[j + 1] / close[j] - 1.0
                sret += o
                ups += 1.0 if o > 0 else 0.0
        if tot >= 5:
            F[t, fi["l1_up"]] = ups / tot
            F[t, fi["l1_ret"]] = sret / tot

    aux = {"dates": dates, "close": close, "high": high, "low": low,
           "open": np.array([(b["open"] if b["open"] else np.nan)
                             for b in bars], float),
           "atr": atr, "ret1": ret1}
    return F, aux


def _v4_mkt_ind_ctx(ind_of):
    """市场/行业等权日收益（一遍扫描全库）：
    返回 (mkt={date: ret}, ind={date: {industry: ret}})。"""
    mkt_acc, ind_acc, prev_px = {}, {}, {}
    with db_conn() as conn:
        cur = conn.execute(
            "SELECT code, date, close FROM daily_bars ORDER BY date")
        for code, d, cl in cur:
            pv = prev_px.get(code)
            if pv and pv > 0 and cl and cl > 0:
                r = cl / pv - 1.0
                a = mkt_acc.get(d)
                if a is None:
                    mkt_acc[d] = [r, 1]
                else:
                    a[0] += r
                    a[1] += 1
                b = ind_acc.setdefault(d, {}).setdefault(
                    ind_of.get(code, ""), [0.0, 0])
                b[0] += r
                b[1] += 1
            if cl:
                prev_px[code] = cl
    mkt = {d: s / c for d, (s, c) in mkt_acc.items() if c}
    ind = {d: {k: s / c for k, (s, c) in v.items() if c}
           for d, v in ind_acc.items()}
    return mkt, ind


def _v4_walkforward_one(job):
    """多进程 worker：单股 Walk-Forward 训练+预测（顶层函数可 pickle）。"""
    code, bars, industry = job
    try:
        return _v4_wf_impl(code, bars, industry)
    except Exception:
        log.exception("v4 worker 失败 %s", code)
        return None


def _v4_wf_impl(code, bars, industry):
    from sklearn.linear_model import (Lasso, LogisticRegression,
                                      QuantileRegressor)
    try:
        from lightgbm import LGBMRegressor
        has_lgbm = True
    except ImportError:
        has_lgbm = False

    n = len(bars)
    if n < _V4_WARMUP + _V4_TRAIN_MIN + _V4_FOLD + max(_V4_HORIZONS):
        return None
    F, aux = _v4_factor_matrix(bars, industry)
    dates, close, high, low, open_, atr, ret1 = (
        aux["dates"], aux["close"], aux["high"], aux["low"], aux["open"],
        aux["atr"], aux["ret1"])
    y = {}
    for H in _V4_HORIZONS:
        a = np.full(n, np.nan)
        a[:n - H] = close[H:] / close[:n - H] - 1.0
        y[H] = a

    # 有效区间：因子全 finite 的最长连续尾段
    finite = np.all(np.isfinite(F), axis=1)
    t0 = _V4_WARMUP
    last_ok = n - 1 - max(_V4_HORIZONS)
    while t0 <= last_ok and not finite[t0]:
        t0 += 1
    t1 = last_ok
    while t1 >= t0 and not finite[t1]:
        t1 -= 1
    S = t1 - t0 + 1
    if S < _V4_TRAIN_MIN + _V4_FOLD:
        return None
    n_folds = max(1, int(S * 0.4) // _V4_FOLD)
    if S - n_folds * _V4_FOLD < _V4_TRAIN_MIN:
        n_folds -= 1
    if n_folds < 1:
        return None
    fa = S - n_folds * _V4_FOLD
    TS = S - fa

    Fc = F[t0:t1 + 1].copy()
    bad = ~np.isfinite(Fc)
    if bad.any():
        Fc[bad] = 0.0                   # 中段孤立缺失中性填充
    Yc = {H: y[H][t0:t1 + 1] for H in _V4_HORIZONS}
    base_sigs = {}
    try:
        for i, d_, typ, _rs in _composite_signals(
                bars, CFG.RISK_PARAMS["稳健"], use_chips=False):
            if i - t0 >= fa:
                base_sigs[d_] = typ
    except Exception:
        base_sigs = {}

    ml = {H: np.full(TS, np.nan) for H in _V4_HORIZONS}
    ml_dyn = np.full(TS, np.nan)        # 逐日按 h_choice 取对应H的预测
    p_up = np.full(TS, np.nan)
    adaptive = np.full(TS, np.nan)
    qpred = {q: np.full(TS, np.nan) for q in _V4_QTS}
    hch = np.zeros(TS, dtype=np.int32)
    ins_ic = []                         # LGBM 训练段内IC（过拟合检查）
    q_cross_raw = [0, 0]                # 违反序的相邻对数 / 总对数
    factor_table = None
    feat_imp = None
    per_stock_ic = {H: [] for H in _V4_HORIZONS}

    for j in range(n_folds):
        b = S - j * _V4_FOLD
        a = b - _V4_FOLD
        ta, tb = a - fa, b - fa         # 测试段输出数组内的偏移索引
        # Purge + embargo：训练标签 close[t+H] 不得跨越测试折起点 a
        maxH = max(_V4_HORIZONS)
        tr_end = max(0, a - maxH - _V4_EMBARGO)
        if tr_end < _V4_TRAIN_MIN:
            continue                    # 数据不足，该折不产出预测
        tr = np.arange(0, tr_end)
        mu = Fc[tr].mean(axis=0)
        sd = Fc[tr].std(axis=0)
        sd[sd < 1e-9] = 1.0
        Z = (Fc - mu) / sd              # 仅训练段统计量，测试行同缩放
        # 1) Horizon 选择：训练段内层 75/25 时序切分的 LGBM IC（不看测试）
        cut = int(len(tr) * 0.75)
        h_ic = {}
        for H in _V4_HORIZONS:
            # 内层训练同样要 purge，避免训练标签泄漏到内层验证集
            inner_tr_end = max(0, cut - maxH - _V4_EMBARGO)
            if not has_lgbm or inner_tr_end < 60 or len(tr) - cut < 30:
                h_ic[H] = 0.0
                continue
            try:
                m_ = LGBMRegressor(**_V4_LGBM).fit(Z[tr[:inner_tr_end]],
                                                   Yc[H][tr[:inner_tr_end]])
                h_ic[H] = _v4_rankic(m_.predict(Z[tr[cut:]]),
                                     Yc[H][tr[cut:]]) or 0.0
            except Exception:
                h_ic[H] = 0.0
        h_star = max(_V4_HORIZONS, key=lambda H: h_ic[H])
        hch[ta:tb] = h_star
        yh = Yc[h_star][tr]
        # 2) Lasso 因子筛选/权重（标准化后，训练段 only）
        las = Lasso(alpha=0.005, max_iter=5000).fit(Z[tr], yh)
        coef = np.asarray(las.coef_, float)
        ic_m = np.zeros(len(_V4_FACTORS))
        icir = np.zeros(len(_V4_FACTORS))
        segs = np.array_split(tr, 4)
        for i in range(len(_V4_FACTORS)):
            ics = [_v4_rankic(Z[s_, i], yh[s_]) for s_ in segs]
            ics = [x for x in ics if x is not None]
            if ics:
                ic_m[i] = float(np.mean(ics))
                icir[i] = ic_m[i] / max(float(np.std(ics)), 1e-6)
        sel = np.array([
            (coef[i] != 0.0) or (abs(ic_m[i]) > 0.02 and icir[i] > 0.2)
            for i in range(len(_V4_FACTORS))])
        if sel.sum() < 3:
            sel = np.ones(len(_V4_FACTORS), bool)
        # 自适应权重：Lasso 稀疏权重优先；若被全量收缩为零，
        # 退回 IC×稳定性 加权（同样只看训练段）
        if np.any(coef != 0.0):
            w_eff = coef.copy()
        else:
            w_eff = np.array([
                ic_m[i] * min(icir[i], 3.0)
                if (abs(ic_m[i]) > 0.02 and icir[i] > 0.2) else 0.0
                for i in range(len(_V4_FACTORS))])
        Xs = Z[:, sel]
        # 3) LightGBM：全训练段拟合，折内预测（各 H 都要，Horizon 实验用）
        if has_lgbm:
            for H in _V4_HORIZONS:
                try:
                    m_ = LGBMRegressor(**_V4_LGBM).fit(Xs[tr], Yc[H][tr])
                    ml[H][ta:tb] = m_.predict(Xs[a:b])
                    if H == h_star:
                        ml_dyn[ta:tb] = ml[H][ta:tb]
                        ins_ic.append(_v4_rankic(m_.predict(Xs[tr]),
                                                 yh) or 0.0)
                        if j == 0:
                            feat_imp = sorted(
                                zip([f for i_, f in enumerate(_V4_FACTORS)
                                     if sel[i_]],
                                    m_.booster_.feature_importance("gain")),
                                key=lambda x: -x[1])
                except Exception:
                    pass
            for H in _V4_HORIZONS:
                ic = _v4_rankic(ml[H][ta:tb], Yc[H][a:b])
                if ic is not None:
                    per_stock_ic[H].append(ic)
        else:
            for H in _V4_HORIZONS:
                ml[H][ta:tb] = 0.0      # 缺库占位（如实标记，不偷偷换模型）
            ml_dyn[ta:tb] = 0.0
        # 4) Logistic 方向概率
        try:
            lg = LogisticRegression(C=1.0, max_iter=500).fit(
                Xs[tr], (yh > 0))
            p_up[ta:tb] = lg.predict_proba(Xs[a:b])[:, 1]
        except Exception:
            pass
        # 5) Quantile Regression（训练段；排序消除交叉并记录原始交叉率）
        try:
            qs = []
            for q in _V4_QTS:
                qm = QuantileRegressor(quantile=q / 100.0, alpha=0.01,
                                       solver="highs").fit(Xs[tr], yh)
                qs.append(qm.predict(Xs[a:b]))
            Q = np.column_stack(qs)
            for r_ in range(Q.shape[0]):
                for c_ in range(Q.shape[1] - 1):
                    q_cross_raw[1] += 1
                    if Q[r_, c_] > Q[r_, c_ + 1] + 1e-12:
                        q_cross_raw[0] += 1
            Q = np.sort(Q, axis=1)      # 投影到非交叉（保守修复，如实记录）
            for qi, q in enumerate(_V4_QTS):
                qpred[q][ta:tb] = Q[:, qi]
        except Exception:
            pass
        adaptive[ta:tb] = (Z[a:b] @ w_eff) / max(float((Z[tr] @ w_eff).std()),
                                                 1e-9)  # 训练段σ归一
        if j == 0:
            factor_table = [{"factor": f, "weight": float(w_eff[i]),
                             "train_ic": float(ic_m[i]),
                             "stability": float(icir[i]),
                             "selected": bool(sel[i])}
                            for i, f in enumerate(_V4_FACTORS)]

    # 注：此处不再按「测试折 IC」逐股弃用 LightGBM 预测。
    # 原过拟合 guard 用同一测试折的 OOS IC 决定是否使用该折预测，属于
    # 测试集泄漏（后视选模型），且会把 train(0.6)/oos(0) 的股票几乎全部误杀。
    # 模型是否有效交由报告中的 Train/Test IC 与 "Full - LightGBM" 消融如实呈现。

    if not np.isfinite(p_up).any() and not any(
            np.isfinite(ml[H]).any() for H in _V4_HORIZONS):
        return None
    out = {
        "code": code,
        "dates": dates[t0 + fa:t0 + S],
        "close": close[t0 + fa:t0 + S].astype(np.float32),
        "open": open_[t0 + fa:t0 + S].astype(np.float32),
        "high": high[t0 + fa:t0 + S].astype(np.float32),
        "low": low[t0 + fa:t0 + S].astype(np.float32),
        "atr": atr[t0 + fa:t0 + S].astype(np.float32),
        "ret1": ret1[t0 + fa:t0 + S].astype(np.float32),
        "l1_up": F[t0 + fa:t0 + S, 0].astype(np.float32),
        "l1_ret": F[t0 + fa:t0 + S, 1].astype(np.float32),
        "y": {H: Yc[H][fa:].astype(np.float32) for H in _V4_HORIZONS},
        "ml": {H: ml[H].astype(np.float32) for H in _V4_HORIZONS},
        "ml_dyn": ml_dyn.astype(np.float32),
        "p_up": p_up.astype(np.float32),
        "adaptive": adaptive.astype(np.float32),
        "q": {str(q): qpred[q].astype(np.float32) for q in _V4_QTS},
        "h_choice": hch,
        "base_sigs": base_sigs,
        "ins_ic": float(np.mean(ins_ic)) if ins_ic else None,
        "q_cross": (q_cross_raw[0] / q_cross_raw[1]) if q_cross_raw[1] else 0.0,
        "factor_table": factor_table,
        "feat_imp": feat_imp,
        "per_stock_ic": per_stock_ic,
        "n_folds": n_folds,
        "train_last": int(t0 + fa),
    }
    return out


# ---- v4 组合级回测（统一：初始资金/成本/滑点/成交时点/涨跌停/停牌） ----

def _v4_limit_pct(code):
    """涨跌停幅度：创业板/科创板20%，主板10%（北交所不参与回测）。"""
    if code.startswith(("sz30", "sh68")):
        return 0.20
    return 0.10


def _v4_metrics(eq_curve, dates, trades, stock_days=0):
    """组合绩效：总收益/年化/最大回撤/Calmar/Sharpe/胜率/盈亏比/交易数/
    平均持仓天数/最大连续亏损/收益波动率。"""
    import datetime as _dt
    eq = np.asarray(eq_curve, float)
    n = len(eq)
    out = {"total": 0.0, "ann": 0.0, "mdd": 0.0, "calmar": None,
           "sharpe": None, "vol": 0.0, "winrate": None, "pf": None,
           "trades": len(trades), "avg_hold": None,
           "max_consec_loss": 0, "stock_days": stock_days, "days": n}
    if n < 2 or eq[0] <= 0:
        return out
    total_mult = float(eq[-1] / eq[0])
    out["total"] = total_mult - 1.0
    try:
        d0 = _dt.date.fromisoformat(dates[0])
        d1 = _dt.date.fromisoformat(dates[-1])
        years = max((d1 - d0).days / 365.25, 1e-6)
    except Exception:
        years = max(n / 252.0, 1e-6)
    out["ann"] = total_mult ** (1.0 / years) - 1.0 if total_mult > 0 else -1.0
    daily = np.diff(eq) / eq[:-1]
    sd = float(daily.std())
    out["vol"] = sd * math.sqrt(252.0) if n > 2 else 0.0
    if sd > 1e-12:
        out["sharpe"] = float(daily.mean()) / sd * math.sqrt(252.0)
    peak = eq[0]
    mdd = 0.0
    for v in eq:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1.0)
    out["mdd"] = float(mdd)
    if out["mdd"] < -1e-9:
        out["calmar"] = out["ann"] / abs(out["mdd"])
    if trades:
        wins = [t for t in trades if t["ret"] > 0]
        losses = [t for t in trades if t["ret"] <= 0]
        out["winrate"] = len(wins) / len(trades)
        gp = sum(t["pnl"] for t in wins)
        gl = -sum(t["pnl"] for t in losses)
        out["pf"] = (gp / gl) if gl > 1e-9 else (None if gp <= 0 else 99.0)
        out["avg_hold"] = float(np.mean([t["hold"] for t in trades]))
        consec = worst = 0
        for t in trades:
            consec = consec + 1 if t["ret"] <= 0 else 0
            worst = max(worst, consec)
        out["max_consec_loss"] = worst
    return out


# 消融变体（决策层开关；同一套 Walk-Forward 预测输出，不重训）
_V4_VARIANTS = {
    "Full v4": {},
    "Full - Adaptive": {"use_adaptive": False},
    "Full - Logistic": {"use_logistic": False},
    "Full - LightGBM": {"use_lgbm": False},
    "Full - Quantile": {"use_quantile": False, "use_dist_exit": False},
    "Full - DistributionExit": {"use_dist_exit": False},
    "Adaptive+Horizon": {"use_logistic": False, "use_lgbm": False},
    "Adaptive+LightGBM": {"use_logistic": False, "use_dist_exit": False},
    "Logistic+LightGBM": {"use_adaptive": False, "use_dist_exit": False},
    "LightGBM+Quantile": {"use_logistic": False, "use_adaptive": False},
    "Adaptive+Horizon+LightGBM": {"use_logistic": False,
                                  "use_dist_exit": False},
    # v4.0.1 退出结构消融（hybrid = Q10棘轮 + 移动止盈 + p_up）：
    "Exit: Dist(v4.0)": {"exit_mode": "dist", "cooldown": 0,
                         "min_hold": 0},  # 忠实复现 v4.0 纯分布退出（含旧高频）
    "Hybrid - Trailing": {"use_trailing": False},    # 去移动止盈
    "Hybrid - Q10Stop": {"use_q10_stop": False},     # 去Q10棘轮
    "Hybrid - Cooldown5": {"cooldown": 5, "min_hold": 5},  # 降频实验（全策略下有害）
    "Hybrid - T10only": {"h_only": 10, "cooldown": 5,
                         "min_hold": 5},  # 只交易 T+10+冷却：低频低回撤首选
    # 以小博大 / 交易后升档再入场（reentry_tier 已设为 full 模式默认开）：
    "Reentry-Off": {"reentry_tier": False},   # 隔离升档再入场的贡献
    "TrailSlow": {"trail_slow": True},
    "T10only+Reentry": {"h_only": 10, "cooldown": 5,
                        "min_hold": 5, "reentry_tier": True},
    "Dist+Reentry": {"exit_mode": "dist", "reentry_tier": True},
    "Dist+Reentry+Cd5": {"exit_mode": "dist", "reentry_tier": True,
                         "cooldown": 5, "min_hold": 5},
    "Hybrid (v4.0.1)": {"exit_mode": "hybrid"},   # 隔离默认 dist vs hybrid
    # Exit Ablation 头部候选（2026-09-13，激进档为主；详见
    # backtest_exit_ablation.py / research/v4_exit_ablation_all.json）：
    "Exit: Q25+Q90": {"stop_q": 25, "target_q": 90},
    "Exit: Q25+Q90+NoReentry": {"stop_q": 25, "target_q": 90,
                                "reentry_tier": False},
    "Exit: Q25+Q90+MinHold5": {"stop_q": 25, "target_q": 90, "min_hold": 5},
    "Exit: Q25+Q90+ExitP55": {"stop_q": 25, "target_q": 90, "exit_p": 0.55},
    "Exit: Q25+Q90+NoPup+Cd10": {"stop_q": 25, "target_q": 90,
                                 "use_logistic": False, "cooldown": 10},
    # regime 条件化止损（连续口径复核：平衡档有效、激进档无稳健增益）：
    "RegimeStop: Q25 mkt<-0.6%": {"weak_q": 25, "weak_mkt": -0.006},
    "RegimeStop: Q25 mkt<-1.0%": {"weak_q": 25, "weak_mkt": -0.010},
    # 板块轮动（行业5日收益动量门槛）：
    "Rot-Top30": {"rot_top": 0.70},               # 只买行业强度前30%的个股
    "Rot-Top50": {"rot_top": 0.50},
    "Rot-Strong": {"rot_strong": True},           # 只买跑赢大盘的行业
    "Rot-T10only": {"h_only": 10, "cooldown": 5, "min_hold": 5,
                    "rot_top": 0.70},             # T10王牌+板块轮动叠加
    "RotT10+DispHi": {"h_only": 10, "cooldown": 5, "min_hold": 5,
                      "rot_top": 0.70,
                      "disp_min": 0.5, "disp_max": None},  # regime：仅高分化
    # （disp_max=None 显式清掉保守档新默认的低分化闸门，否则两闸门互斥 0 交易）
    # ⚠️ 2026-09-13：disp_rank 全样本排名前视已修（改因果扩张分位），
    # 本变体原成绩作废、尚未按修正口径重评，仅保留作对照。
}


def _v4_entry_score(mats, rules):
    """与入场逻辑一致的 (score, label) pooled IC/MAE（矩阵向量化）。"""
    cal, M, codes = mats
    if rules.get("use_lgbm", True):
        x, y = M["ml_dyn"], M["y_dyn"]
    elif rules.get("use_quantile", True):
        x, y = M["q50"], M["y5"]
    else:
        return {"ic": None, "mae": None, "n": 0}
    return _v4_pool_eval(x, y)


def _v4_pool_eval(x, y, th=None):
    """矩阵 pooled IC / MAE / 方向命中率（finite 掩码）。"""
    m = np.isfinite(x) & np.isfinite(y)
    n = int(m.sum())
    out = {"ic": None, "mae": None, "hit": None, "n": n, "ic_ir": None}
    if n < 25:
        return out
    xs = x[m].astype(np.float64)
    ys = y[m].astype(np.float64)
    out["ic"] = _v4_rankic(xs, ys)
    out["mae"] = float(np.mean(np.abs(xs - ys)))
    if th is not None:
        out["hit"] = float(np.mean((xs > th) == (ys > 0)))
    return out


def _v4_stack(preds):
    """把逐股测试段堆叠为日历对齐矩阵（一次构建，指标/回测共用）。

    返回 (cal, M, codes)。M 各键为 (n_stocks × n_days) 矩阵；
    无 bar 处为 NaN。"""
    cal = sorted({d for r in preds for d in r["dates"]})
    idx = {d: k for k, d in enumerate(cal)}
    ns, nc = len(preds), len(cal)

    def mk():
        return np.full((ns, nc), np.nan, np.float32)

    keys = ("close", "open", "high", "low", "ret1", "atr", "p_up",
            "adaptive", "ml_dyn", "l1_up", "l1_ret")
    M = {k: mk() for k in keys}
    for H in _V4_HORIZONS:
        M["ml%d" % H] = mk()
        M["y%d" % H] = mk()
    for q in _V4_QTS:
        M["q%d" % q] = mk()
    M["h_choice"] = np.full((ns, nc), -1, np.int16)
    M["base_buy"] = np.zeros((ns, nc), bool)
    M["base_sell"] = np.zeros((ns, nc), bool)
    codes = []
    lim_rows = np.full(ns, 0.10, np.float64)
    for k, r in enumerate(preds):
        codes.append(r["code"])
        cols = np.array([idx[d] for d in r["dates"]], np.int64)
        for key in keys:
            M[key][k, cols] = r[key]
        for H in _V4_HORIZONS:
            M["ml%d" % H][k, cols] = r["ml"][H]
            M["y%d" % H][k, cols] = r["y"][H]
        for q in _V4_QTS:
            M["q%d" % q][k, cols] = r["q"][str(q)]
        M["h_choice"][k, cols] = r["h_choice"]
        for i, d in enumerate(r["dates"]):
            typ = r["base_sigs"].get(d)
            if typ == "BUY":
                M["base_buy"][k, idx[d]] = True
            elif typ == "SELL":
                M["base_sell"][k, idx[d]] = True
        lim_rows[k] = _v4_limit_pct(r["code"])
    # 动态 H 的标签 y_dyn
    M["y_dyn"] = mk()
    for H in _V4_HORIZONS:
        m = M["h_choice"] == H
        M["y_dyn"][m] = M["y%d" % H][m]
    # 涨跌停掩码
    with np.errstate(invalid="ignore"):
        M["limit_up"] = M["ret1"] >= (lim_rows[:, None] - 0.005)
        M["limit_dn"] = M["ret1"] <= -(lim_rows[:, None] - 0.005)
    M["has_bar"] = np.isfinite(M["close"])
    return cal, M, codes


def _v4_stack_subset(preds_sub):
    """为时间对齐子样本重建堆叠矩阵（日历轴也重建，避免旧日期稀释）。"""
    return _v4_stack(preds_sub)


def _v4_icir_rows(Mx, My, min_n=30):
    """逐行 IC 序列 → IC_IR。"""
    ics = []
    for i in range(Mx.shape[0]):
        ic = _v4_rankic(Mx[i], My[i])
        if ic is not None:
            ics.append(ic)
    return _v4_icir(ics)


def _v4_icir(ics):
    if not ics:
        return None
    m = float(np.mean(ics))
    s = float(np.std(ics))
    return m / max(s, 1e-6)


def _v4_quantile_diag_m(M):
    """Pinball / 覆盖率 / 交叉率（矩阵向量化）。"""
    y = M["y_dyn"]
    out = {}
    for q in _V4_QTS:
        pred = M["q%d" % q]
        m = np.isfinite(pred) & np.isfinite(y)
        if m.sum() < 25:
            out["pinball_%d" % q] = None
            continue
        a = y[m].astype(np.float64) - pred[m].astype(np.float64)
        loss = np.where(a > 0, a * (q / 100.0), -a * (1 - q / 100.0))
        out["pinball_%d" % q] = float(np.mean(loss))
    m10 = np.isfinite(M["q10"]) & np.isfinite(M["q90"]) & np.isfinite(y)
    out["coverage_10_90"] = (float(np.mean(
        (M["q10"][m10] <= y[m10]) & (y[m10] <= M["q90"][m10])))
        if int(m10.sum()) else None)
    out["n"] = int(m10.sum())
    return out


def _v4_factor_agg(preds):
    """跨股聚合因子表：中位 train_ic / 稳定性 / 入选率 / 中位|权重|。"""
    agg = {f: {"ic": [], "stab": [], "sel": 0, "w": [], "n": 0}
           for f in _V4_FACTORS}
    n_st = 0
    for r in preds:
        ft = r.get("factor_table")
        if not ft:
            continue
        n_st += 1
        for row in ft:
            a = agg[row["factor"]]
            a["n"] += 1
            a["ic"].append(row["train_ic"])
            a["stab"].append(row["stability"])
            if row["selected"]:
                a["sel"] += 1
                a["w"].append(abs(row["weight"]))
    out = {}
    for f, a in agg.items():
        if not a["n"]:
            continue
        out[f] = {
            "train_ic_med": float(np.median(a["ic"])),
            "stability_med": float(np.median(a["stab"])),
            "sel_pct": a["sel"] / a["n"],
            "weight_med": float(np.median(a["w"])) if a["w"] else 0.0,
        }
    out["_n_stocks"] = n_st
    return out


def _v4_entry_mask(M, rules, tier):
    """入场资格矩阵（向量化；NaN 比较为 False）。"""
    mode = rules.get("mode", "full")
    with np.errstate(invalid="ignore"):
        if mode == "baseline":
            ok = M["base_buy"].copy()
        else:
            ok = M["has_bar"].copy()
            if rules.get("use_logistic", True):
                ok &= (M["p_up"] >= tier["p_th"])
            if rules.get("use_lgbm", True):
                ok &= (M["ml_dyn"] >= tier["r_th"])
                if rules.get("use_quantile", True) \
                        and rules.get("q50_entry", True):
                    ok &= (M["q50"] > 0)
            elif rules.get("use_quantile", True):
                ok &= (M["q50"] >= tier["r_th"])
            if rules.get("use_adaptive", True):
                ok &= (M["adaptive"] >= tier["a_th"])
            h_only = rules.get("h_only")        # 只交易指定 Horizon（如 T+10）
            if h_only:
                ok &= (M["h_choice"] == int(h_only))
            rot_top = rules.get("rot_top")      # 板块轮动：行业5日收益排名前 N%
            if rot_top and "ind_rank5" in M:
                with np.errstate(invalid="ignore"):
                    ok &= (M["ind_rank5"] >= float(rot_top))
            if rules.get("rot_strong") and "ind5" in M and "mkt5" in M:
                with np.errstate(invalid="ignore"):
                    ok &= (M["ind5"] > M["mkt5"])   # 行业跑赢大盘
            disp_min = rules.get("disp_min")    # regime：离散度分位门槛
            if disp_min and "disp_rank" in M:
                with np.errstate(invalid="ignore"):
                    ok &= (M["disp_rank"] >= float(disp_min))
            disp_max = rules.get("disp_max")    # regime：只在高/低分化环境交易
            if disp_max is not None and "disp_rank" in M:
                with np.errstate(invalid="ignore"):
                    ok &= (M["disp_rank"] <= float(disp_max))
        ok &= ~M["limit_up"]
    return ok & M["has_bar"]


def _v4_entry_ok_cell(M, ks, t, tier, rules):
    """单格入场判定（与 _v4_entry_mask 同逻辑，供平仓后升档再入场用）。"""
    if not M["has_bar"][ks, t] or M["limit_up"][ks, t]:
        return False
    if rules.get("use_logistic", True) \
            and not (M["p_up"][ks, t] >= tier["p_th"]):
        return False
    if rules.get("use_lgbm", True):
        if not (M["ml_dyn"][ks, t] >= tier["r_th"]):
            return False
        if rules.get("use_quantile", True) and rules.get("q50_entry", True) \
                and not (M["q50"][ks, t] > 0):
            return False
    elif rules.get("use_quantile", True) \
            and not (M["q50"][ks, t] >= tier["r_th"]):
        return False
    if rules.get("use_adaptive", True) \
            and not (M["adaptive"][ks, t] >= tier["a_th"]):
        return False
    h_only = rules.get("h_only")
    if h_only and M["h_choice"][ks, t] != int(h_only):
        return False
    rot_top = rules.get("rot_top")
    if rot_top and "ind_rank5" in M:
        v = M["ind_rank5"][ks, t]
        if not np.isfinite(v) or v < float(rot_top):
            return False
    if rules.get("rot_strong") and "ind5" in M and "mkt5" in M:
        if not (M["ind5"][ks, t] > M["mkt5"][ks, t]):
            return False
    disp_min = rules.get("disp_min")
    if disp_min and "disp_rank" in M:
        v = M["disp_rank"][ks, t]
        if not np.isfinite(v) or v < float(disp_min):
            return False
    disp_max = rules.get("disp_max")
    if disp_max is not None and "disp_rank" in M:
        v = M["disp_rank"][ks, t]
        if not np.isfinite(v) or v > float(disp_max):
            return False
    return True


def _v4_attach_rotation(M, cal, codes_s, ind_of, mkt, ind):
    """往堆叠矩阵注入板块轮动上下文：
    ind_rank5（行业5日收益当日横截面百分位 0~1）、ind5、mkt5。"""
    ind_names = [ind_of.get(c, "") for c in codes_s]
    uniq = sorted({x for x in ind_names if x})
    if not uniq:
        return
    jdx = {x: j for j, x in enumerate(uniq)}
    didx = {d: k for k, d in enumerate(cal)}
    IR = np.zeros((len(cal), len(uniq)))
    CNT = np.zeros((len(cal), len(uniq)))
    for d, dmap in ind.items():
        k = didx.get(d)
        if k is None:
            continue
        for x, r in dmap.items():
            j = jdx.get(x)
            if j is not None:
                IR[k, j] = r
                CNT[k, j] = 1.0
    c = np.cumsum(IR, 0)
    cc = np.cumsum(CNT, 0)
    S5 = c.copy()
    S5[5:] -= c[:-5]
    N5 = cc.copy()
    N5[5:] -= cc[:-5]
    R5 = np.where(N5 > 0, S5 / np.maximum(N5, 1.0), np.nan)
    marr = np.array([mkt.get(d, np.nan) for d in cal], float)
    m0 = np.where(np.isfinite(marr), marr, 0.0)
    cm = np.cumsum(m0)
    MS5 = cm.copy()
    MS5[5:] -= cm[:-5]
    mn = np.isfinite(marr).astype(float)
    ccn = np.cumsum(mn)
    NN5 = ccn.copy()
    NN5[5:] -= ccn[:-5]
    MR5 = np.where(NN5 > 0, MS5 / np.maximum(NN5, 1.0), np.nan)
    RANK = np.full(R5.shape, np.nan)
    for k in range(R5.shape[0]):
        row = R5[k]
        m = np.isfinite(row)
        n = int(m.sum())
        if n >= 3:
            v = row[m]
            RANK[k, m] = v.argsort().argsort() / max(n - 1, 1)
    # 行业动量离散度（轮动富集度）：行业5日收益横截面 std。
    # 分位必须因果：只与「截至当日」的扩张窗口历史比较（至少 60 个有效日）。
    # 原全样本 argsort 排名会看到未来，使 disp_min/disp_max/weak_disp 类
    # regime 闸门产生前视高估（2026-09-13 修正）。
    DISP = np.array([np.nanstd(R5[k]) if np.isfinite(R5[k]).sum() >= 3
                     else np.nan for k in range(R5.shape[0])])
    DRANK = np.full(len(DISP), np.nan)
    _hist = []
    _MIN_HIST = 60
    for _k in range(len(DISP)):
        _v = DISP[_k]
        if not np.isfinite(_v):
            continue
        _hist.append(_v)
        _n = len(_hist)
        if _n >= _MIN_HIST:
            _a = np.asarray(_hist)
            DRANK[_k] = ((_a < _v).sum() + 0.5 * (_a == _v).sum()) / _n
    ns, nc = M["close"].shape
    M["ind_rank5"] = np.full((ns, nc), np.nan)
    M["ind5"] = np.full((ns, nc), np.nan)
    M["mkt5"] = np.broadcast_to(MR5[None, :], (ns, nc)).copy()
    M["disp_rank"] = np.broadcast_to(DRANK[None, :], (ns, nc)).copy()
    for k, x in enumerate(ind_names):
        j = jdx.get(x)
        if j is not None:
            M["ind_rank5"][k] = RANK[:, j]
            M["ind5"][k] = R5[:, j]


def _v4_morning_view(M):
    """早盘视图：决策/模型列整体后移一日。

    T 日早盘只能看到 T-1 收盘及以前的因子与预测，故 p_up/q*/ml_dyn/adaptive/
    base_buy/base_sell/atr/regime 等决策列取 T-1 值；价格、涨跌停、停牌等
    执行日字段保持当日不变，供 T 日收盘执行。"""
    keys = ["p_up", "adaptive", "ml_dyn", "l1_up", "l1_ret",
            "base_buy", "base_sell", "atr", "h_choice",
            "ind_rank5", "ind5", "mkt5", "disp_rank"]
    keys += ["q%d" % q for q in _V4_QTS]
    out = dict(M)
    for k in keys:
        A = M.get(k)
        if A is None:
            continue
        if A.dtype == bool:
            B = np.zeros_like(A)
        elif np.issubdtype(A.dtype, np.integer):
            B = np.full_like(A, -1)
        else:
            B = np.full_like(A, np.nan)
        B[:, 1:] = A[:, :-1]
        out[k] = B
    return out


# 退市/长期停牌持仓：连续 N 根无 bar 后按最后已知收盘价了结
_V4_STALE_BARS = 20


def _v4_portfolio_sim(mats, tier, rules, initial=_V4_CAPITAL):
    """组合级事件回测（矩阵版，唯一实现）。

    早盘信号：因子/预测只用 T-1 收盘信息（_v4_morning_view），T 日收盘执行；
    止损单在前一日收盘后设定（T-1 的 q/ATR），T 日盘中触发才是可执行的挂单。
    - 买入=收盘×(1+滑点)(1+佣金)；卖出=×(1-滑点)(1-佣金-印花税)
      （v4.0.1 起佣金/印花税记 0，仅保留滑点）
    - 涨停禁买、跌停顺延；停牌持仓顺延；期末强平；退市/长停超 _V4_STALE_BARS
      根按最后收盘价了结
    - dist 分布退出（默认）：Q10棘轮止损（只收紧）+ Q75目标 + p_up 信号退出
    - hybrid 混合退出（消融对照）：Q10棘轮 + 移动止盈棘轮 + p_up（修正 bug 后实证劣于 dist）
    - 对照退出：ATR止损/移动止盈（v3.3 稳健参数，highest 逐日更新）
    - baseline：v3.3 多维评分信号进出
    """
    cal, M, codes = mats
    M = _v4_morning_view(M)             # 早盘信号：决策列只到 T-1
    # 成交价口径：close=信号次日收盘（默认）；open=信号次日开盘
    exec_open = (rules.get("exec") or _exec_mode()) == "open"
    rp = CFG.RISK_PARAMS["稳健"]
    mode = rules.get("mode", "full")
    use_dist = rules.get("use_dist_exit", True) \
        and rules.get("use_quantile", True)
    # 默认 dist（v4.0 纯分布退出）：修正 highest 逐日更新 bug 后的全量实证
    # 显示 1.02/0.94 移动止盈在组合级是最大拖累（-13pp vs dist），dist 全场最优
    exit_mode = rules.get("exit_mode", "dist")
    # 降频开关（默认关闭！300只实测：冷却5根反而把年化 +10.6%→-3.1%——
    # 退出后信号仍有效时快速再入场是收益来源之一，勿硬压频率）。
    # cooldown=平仓后同股再入场冷却根数；min_hold=p_up 信号退出前最少持仓根数
    # （止损/移动止盈不受 min_hold 限制）。baseline 信号自带冷却，不重复加。
    cd = 0 if mode == "baseline" else int(rules.get("cooldown", 0))
    mh = 0 if mode == "baseline" else int(rules.get("min_hold", 0))
    cool = {}                           # code_idx -> 最后一卖出的 t
    # 以小博大选项：stop_q=止损参考分位(10/25, 越小越宽/越大越紧)；
    # trail_slow=移动止盈用激进参数(触发1.05/回落10%, 让盈利跑更久)；
    # reentry_tier=平仓后 reentry_bars 根内按更高一档阈值再入场（质量门槛替代时间门槛）
    _sq = int(rules.get("stop_q", 10))
    qstop = M["q%d" % _sq] if _sq in _V4_QTS else M["q10"]
    trp = CFG.RISK_PARAMS["激进"] if rules.get("trail_slow") else rp
    # 退出参数覆盖（Exit Ablation 用；未指定时保持原行为不变）
    trail_trigger = float(rules.get("trail_trigger", trp["trail_trigger"]))
    trail_ratio = float(rules.get("trail_ratio", trp["trail_ratio"]))
    atr_mult = float(rules.get("atr_mult", rp["atr_mult"]))
    exit_p = float(rules.get("exit_p", tier["exit_p"]))
    _tq = int(rules.get("target_q", 75))
    qkey = "q%d" % _tq if _tq in _V4_QTS else "q75"
    # ---- regime 条件化止损（默认全关，不影响原有行为）----
    # weak_q: 弱市时改用更紧的止损分位（如 25/50）
    # weak_mkt: 弱市判定一：M["mkt5"] < weak_mkt（大盘5日累计收益阈值）
    # weak_disp: 弱市判定二：M["disp_rank"] >= weak_disp（行业分化度分位）
    # weak_exit_p: 弱市时提高 p_up 退出阈值（更易退出）
    weak_q = int(rules.get("weak_q", 0) or 0)
    weak_qstop = M["q%d" % weak_q] if (weak_q and weak_q in _V4_QTS) \
        else None
    weak_mkt = rules.get("weak_mkt")
    weak_disp = rules.get("weak_disp")
    weak_exit_p = rules.get("weak_exit_p")
    weak_mask = None
    if weak_qstop is not None or weak_exit_p is not None:
        weak_mask = np.zeros(M["has_bar"].shape, dtype=bool)
        if weak_mkt is not None and "mkt5" in M:
            weak_mask |= (M["mkt5"] < float(weak_mkt))
        if weak_disp is not None and "disp_rank" in M:
            weak_mask |= (M["disp_rank"] >= float(weak_disp))
    _strict = _V4_TIERS.get({"平衡": "保守", "激进": "平衡"}
                            .get(rules.get("tier_name", "")))
    re_bars = int(rules.get("reentry_bars", 8) or 8)
    cost = _V4_COST
    buy_mult = (1 + cost["slip"]) * (1 + cost["commission"])
    sell_mult = (1 - cost["slip"]) * (1 - cost["commission"]
                                      - cost["stamp"])
    ns, nc = M["close"].shape
    ok_entry = _v4_entry_mask(M, rules, tier)
    cash = initial
    pos = {}
    last_px = np.zeros(ns, np.float64)
    eq_curve = []
    trades = []
    for t in range(nc):
        col = M["close"][:, t]
        upd = np.isfinite(col)
        last_px[upd] = col[upd].astype(np.float64)
        # ---- 退出 ----
        for ks in sorted(pos):
            if not M["has_bar"][ks, t]:
                p = pos[ks]
                p["miss"] = p.get("miss", 0) + 1
                if p["miss"] >= _V4_STALE_BARS:
                    # 退市/长期停牌：按最后已知收盘价了结（不再等复牌）
                    px = last_px[ks] if last_px[ks] > 0 else p["entry"]
                    net = px * sell_mult
                    cash += p["shares"] * net
                    trades.append({"code": codes[ks],
                                   "ret": net / p["buy_net"] - 1.0,
                                   "pnl": p["shares"] * (net - p["buy_net"]),
                                   "hold": t - p["t_in"]})
                    del pos[ks]
                continue                # 停牌顺延
            p = pos[ks]
            px_c = float(col[ks])
            px_o = float(M["open"][ks, t])
            hi = float(M["high"][ks, t])
            lo = float(M["low"][ks, t])
            # 用昨日最高价判定今日止损，收盘后再更新 highest，
            # 避免“同日先看 high 再看 low”的日内顺序前视
            prev_high = p["highest"]
            sold = False
            if not M["limit_dn"][ks, t]:
                if mode == "baseline" or p["atr_fallback"] or not use_dist:
                    atr_t = float(M["atr"][ks, t])
                    if prev_high > p["entry"] * trail_trigger:
                        stop = prev_high * trail_ratio
                    else:
                        stop = p["entry"] - atr_mult * max(atr_t, 1e-9)
                    if lo <= stop:
                        px = px_o if px_o <= stop else min(stop, hi)
                        sold = True
                    elif mode == "baseline" and M["base_sell"][ks, t]:
                        px = px_o if exec_open else px_c
                        sold = True
                else:
                    # Q 棘轮止损（只收紧不放宽；弱市可切换更紧分位）
                    qsel, ep = qstop, exit_p
                    if weak_mask is not None and weak_mask[ks, t]:
                        if weak_qstop is not None:
                            qsel = weak_qstop
                        if weak_exit_p is not None:
                            ep = float(weak_exit_p)
                    if rules.get("use_q10_stop", True):
                        qs = qsel[ks, t]
                        if np.isfinite(qs):
                            p["stop"] = max(p["stop"], p["entry"]
                                            * (1.0 + float(qs)))
                    # 移动止盈棘轮：浮盈触发后随最高价上移（拉长持仓）
                    if exit_mode == "hybrid" \
                            and rules.get("use_trailing", True) \
                            and prev_high > p["entry"] * trail_trigger:
                        p["stop"] = max(p["stop"],
                                        prev_high * trail_ratio)
                    if lo <= p["stop"]:
                        px = px_o if px_o <= p["stop"] else min(p["stop"], hi)
                        sold = True
                    elif exit_mode == "dist" and hi >= p["target"]:
                        px = px_o if px_o >= p["target"] else p["target"]
                        sold = True
                    elif t - p["t_in"] >= mh \
                            and rules.get("use_logistic", True) \
                            and np.isfinite(M["p_up"][ks, t]) \
                            and float(M["p_up"][ks, t]) < ep:
                        px = px_o if exec_open else px_c
                        sold = True
            if sold:
                cool[ks] = t
                net = px * sell_mult
                cash += p["shares"] * net
                trades.append({"code": codes[ks],
                               "ret": net / p["buy_net"] - 1.0,
                               "pnl": p["shares"] * (net - p["buy_net"]),
                               "hold": t - p["t_in"]})
                del pos[ks]
            else:
                p["highest"] = max(prev_high, hi)   # 收盘后更新最高价
        # ---- 入场 ----
        if len(pos) < tier["max_pos"]:
            cand = np.nonzero(ok_entry[:, t])[0]
            # 名额不足时按信号强度排序，而非数据库行序（保证可复现）
            if len(cand) > 1:
                if rules.get("use_lgbm", True):
                    sc = M["ml_dyn"][cand, t]
                elif rules.get("use_quantile", True):
                    sc = M["q50"][cand, t]
                else:
                    sc = M["p_up"][cand, t]
                sc = np.where(np.isfinite(sc), sc, -np.inf)
                cand = cand[np.argsort(-sc, kind="stable")]
            for ks in cand:
                if len(pos) >= tier["max_pos"]:
                    break
                if ks in pos:
                    continue
                if t - cool.get(ks, -10**9) < cd:
                    continue             # 平仓冷却，防同股频繁进出
                if mode == "full" \
                        and rules.get("reentry_tier", True) \
                        and _strict is not None \
                        and t - cool.get(ks, -10**9) < re_bars \
                        and not _v4_entry_ok_cell(M, ks, t, _strict, rules):
                    continue             # 交易后再入场：按更高一档信号要求
                px_c = float(M["close"][ks, t])
                # 开盘成交口径：信号次日开盘价买入（open 缺失时退回收盘）
                px_fill = (float(M["open"][ks, t]) if exec_open else px_c)
                if not (px_fill and px_fill > 0):
                    px_fill = px_c
                buy_net = px_fill * buy_mult
                eq0 = cash + sum(pp["shares"] * last_px[k2]
                                 for k2, pp in pos.items())
                shares = int(eq0 * tier["frac"] / buy_net / 100.0) * 100
                if shares <= 0 or shares * buy_net > cash:
                    continue
                cash -= shares * buy_net
                p = {"t_in": t, "shares": shares, "buy_net": buy_net,
                     "entry": px_fill,
                     "highest": px_fill}   # 成交时点之前的盘中高点不计入
                _qset = qstop
                if weak_qstop is not None and weak_mask is not None \
                        and weak_mask[ks, t]:
                    _qset = weak_qstop
                if use_dist and np.isfinite(_qset[ks, t]) \
                        and np.isfinite(M[qkey][ks, t]):
                    if rules.get("use_q10_stop", True):
                        p["stop"] = p["entry"] * (1.0 + float(_qset[ks, t]))
                    else:
                        p["stop"] = 0.0     # 无初始止损，随棘轮/移动止盈上移
                    p["target"] = p["entry"] * (1.0 + float(M[qkey][ks, t]))
                    p["atr_fallback"] = False
                else:
                    p["stop"] = None
                    p["target"] = None
                    p["atr_fallback"] = True
                pos[ks] = p
        # ---- 收盘权益 ----
        eq = cash + sum(pp["shares"] * last_px[k2]
                        for k2, pp in pos.items())
        eq_curve.append(eq)
    # 期末强平
    n_forced = 0
    for ks in sorted(pos):
        pp = pos[ks]
        px = last_px[ks] if last_px[ks] > 0 else pp["entry"]
        net = px * sell_mult
        cash += pp["shares"] * net
        trades.append({"code": codes[ks], "ret": net / pp["buy_net"] - 1.0,
                       "pnl": pp["shares"] * (net - pp["buy_net"]),
                       "hold": nc - 1 - pp["t_in"]})
        n_forced += 1
    stock_days = int(M["has_bar"].sum())
    m = _v4_metrics(eq_curve, cal, trades, stock_days=stock_days)
    m["forced_closes"] = n_forced
    m["equity"] = eq_curve              # 权益曲线（报告层 _strip 会剔除）
    m["dates"] = cal
    return m


def _v4_cache_key():
    """v4 预测缓存 HMAC 密钥：存 ~/.config/stock-analyzer/v4_cache_key（600）。

    缓存文件（research/v4_preds.pkl）用 pickle 落盘，任何能写该目录的人若
    未经校验直接加载即可任意代码执行；先以本机密钥做 HMAC-SHA256 并把摘要
    存到同名 .hmac 边车文件，加载前校验通过才允许 unpickle。密钥不可用时
    返回 None（禁用缓存，自动重算）。"""
    import secrets as _secrets
    _dir = os.path.join(os.path.expanduser("~"), ".config", "stock-analyzer")
    _path = os.path.join(_dir, "v4_cache_key")
    try:
        with open(_path, "rb") as f:
            return f.read().strip() or None
    except OSError:
        pass
    try:
        os.makedirs(_dir, mode=0o700, exist_ok=True)
        _key = _secrets.token_bytes(32)
        _fd = os.open(_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(_fd, _key)
        finally:
            os.close(_fd)
        return _key
    except OSError:
        try:
            with open(_path, "rb") as f:
                return f.read().strip() or None
        except OSError:
            return None


def run_v4_research(min_bars=400, limit=0, progress=None):
    """v4.0 全A研究：Walk-Forward 自适应ML + 三档风险回测 + 消融。

    返回 report dict（同时落盘 research/v4_report.json 与
    research/v4_factors.json）。"""
    from concurrent.futures import ProcessPoolExecutor
    p = progress or (lambda s: None)
    deps = _v4_deps()
    if np is None or deps.get("numpy") is None:
        raise RuntimeError("v4.0 需要 numpy：pip install numpy")
    if deps.get("sklearn") is None:
        raise RuntimeError("v4.0 需要 scikit-learn：pip install scikit-learn")
    p("v4.0：加载股票池与市场/行业上下文 ...")
    with db_conn() as conn:
        codes = [r[0] for r in conn.execute(
            "SELECT code FROM daily_bars GROUP BY code "
            "HAVING COUNT(*) >= ? AND (code LIKE 'sh60%' OR code LIKE 'sh68%'"
            " OR code LIKE 'sz00%' OR code LIKE 'sz30%')",
            (min_bars,)).fetchall()]
        ind_of = {c: (i or "") for c, i in
                  conn.execute("SELECT code, industry FROM stocks")}
    if limit:
        codes = codes[:limit]
    # ---- 预测缓存：Walk-Forward 结果与退出规则/成本无关，命中则跳过重训练 ----
    # sig 绑定 股票池+min_bars+数据指纹+因子版本，任一变化自动失效；
    # V4_NO_CACHE=1 强制重算
    _cache = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "research", "v4_preds.pkl")
    _sig = None
    preds = None
    if os.environ.get("V4_NO_CACHE") != "1":
        try:
            with db_conn() as _c:
                _dmax = _c.execute(
                    "SELECT MAX(date) FROM daily_bars").fetchone()[0] or ""
                _nbars = _c.execute(
                    "SELECT COUNT(*) FROM daily_bars").fetchone()[0]
            _sig = {"codes": codes, "min_bars": min_bars,
                    "dmax": _dmax, "nbars": _nbars, "ver": _V4_CACHE_VER}
            if os.path.exists(_cache):
                import hashlib as _hl
                import hmac as _hm
                import pickle as _pk
                _key = _v4_cache_key()
                if _key is None:
                    raise ValueError("v4 缓存密钥不可用，忽略缓存")
                with open(_cache, "rb") as f:
                    _raw = f.read()
                with open(_cache + ".hmac", encoding="utf-8") as f:
                    _want = f.read().strip()
                _got = _hm.new(_key, _raw, _hl.sha256).hexdigest()
                if not _hm.compare_digest(_got, _want):
                    raise ValueError("v4 预测缓存 HMAC 校验失败，忽略缓存")
                _blob = _pk.loads(_raw)
                if _blob.get("sig") == _sig and _blob.get("preds"):
                    preds = _blob["preds"]
                    p("v4.0：命中预测缓存 research/v4_preds.pkl（%d 只，"
                      "跳过重训练）" % len(preds))
        except Exception:
            log.exception("v4 预测缓存读取失败（忽略，重新计算）")
            preds = None
    # 市场/行业等权日收益（一遍扫描；无论命中缓存与否都要——板块轮动门槛用）
    mkt, ind = _v4_mkt_ind_ctx(ind_of)
    while preds is None:            # 未命中缓存：完整重算（最多执行一次）
        # ---- 分块多进程 Walk-Forward ----
        preds = []
        n_done = 0
        CH = 120
        workers = max(1, min(8, os.cpu_count() or 2))
        p(f"v4.0：Walk-Forward 全A计算（{len(codes)}只 × {len(_V4_HORIZONS)}周期, "
          f"{workers}进程）...")
        with ProcessPoolExecutor(max_workers=workers,
                                 initializer=_v4_worker_init,
                                 initargs=(mkt, ind)) as ex:
            for ci in range(0, len(codes), CH):
                chunk = codes[ci:ci + CH]
                bars_map = {}
                with db_conn() as conn:
                    ph = ",".join("?" for _ in chunk)
                    rws = conn.execute(
                        f"SELECT code,date,open,high,low,close,vol FROM ("
                        f" SELECT *, ROW_NUMBER() OVER (PARTITION BY code "
                        f" ORDER BY date DESC) rn FROM daily_bars "
                        f" WHERE code IN ({ph})"
                        f") WHERE rn<=1000 ORDER BY code, date", chunk).fetchall()
                for c, d, o, h, l, cl, v in rws:
                    bars_map.setdefault(c, []).append(
                        {"date": d, "open": o, "high": h, "low": l,
                         "close": cl, "vol": v or 0.0})
                jobs = [(c, b, ind_of.get(c, ""))
                        for c, b in bars_map.items() if len(b) >= min_bars]
                for res in ex.map(_v4_walkforward_one, jobs):
                    if res:
                        preds.append(res)
                        n_done += 1
                p(f"v4.0 进度 {min(ci + CH, len(codes))}/{len(codes)}"
                  f"（有效 {n_done}）")
        if not preds:
            raise RuntimeError("v4.0：无有效股票（缓存不足或依赖缺失）")
        try:
            os.makedirs(os.path.dirname(_cache), exist_ok=True)
            import hashlib as _hl
            import hmac as _hm
            import pickle as _pk
            _key = _v4_cache_key()
            if _key is not None:
                _raw = _pk.dumps({"sig": _sig, "preds": preds}, protocol=4)
                _tmp = _cache + ".tmp"
                with open(_tmp, "wb") as f:
                    f.write(_raw)
                os.replace(_tmp, _cache)
                _mac = _hm.new(_key, _raw, _hl.sha256).hexdigest()
                _mtmp = _cache + ".hmac.tmp"
                with open(_mtmp, "w", encoding="utf-8") as f:
                    f.write(_mac)
                os.replace(_mtmp, _cache + ".hmac")
            p("v4.0：预测已缓存 research/v4_preds.pkl（同股票池/数据下规则迭代秒级重跑）")
        except Exception:
            log.exception("v4 预测缓存落盘失败（忽略）")
        break

    # ---- 堆叠矩阵（一次构建，全部指标/回测共用） ----
    p("v4.0：汇总 Horizon / 模型 / 分位数 指标 ...")
    mats = _v4_stack(preds)
    cal, M, codes_s = mats
    _v4_attach_rotation(M, cal, codes_s, ind_of, mkt, ind)

    # Horizon 实验（矩阵向量化 + 逐股IC序列）
    horizon = {}
    for H in _V4_HORIZONS:
        e = _v4_pool_eval(M["ml%d" % H], M["y%d" % H])
        e["ic_ir"] = _v4_icir_rows(M["ml%d" % H], M["y%d" % H])
        horizon[str(H)] = e
    hh = M["h_choice"][M["h_choice"] > 0]
    cnt = np.bincount(hh.astype(np.int64), minlength=11)
    horizon["h_choice_dist"] = {str(H): int(cnt[H]) for H in _V4_HORIZONS}

    # 模型比较（vs 当日所选 Horizon 标签）
    models = {
        "ml": _v4_pool_eval(M["ml_dyn"], M["y_dyn"], th=0.0),
        "q50": _v4_pool_eval(M["q50"], M["y_dyn"], th=0.0),
        "adaptive": _v4_pool_eval(M["adaptive"], M["y_dyn"], th=0.0),
        "p_up": _v4_pool_eval(M["p_up"], M["y_dyn"], th=0.5),
        "l1_up": _v4_pool_eval(M["l1_up"], M["y_dyn"], th=0.5),
        "l1_ret": _v4_pool_eval(M["l1_ret"], M["y_dyn"], th=0.0),
    }
    models["p_up"]["mae"] = None           # 概率模型 MAE 无意义
    models["l1_up"]["mae"] = None
    # v3.3 多维评分信号状态 pooled IC（事件日，vs T+1 收益）
    mev = M["base_buy"] | M["base_sell"]
    if int(mev.sum()) >= 25:
        xs_e = np.where(M["base_buy"][mev], 1.0, -1.0)
        models["baseline_composite"] = _v4_pool_eval(
            xs_e.astype(np.float32), M["y1"][mev], th=0.0)
    else:
        models["baseline_composite"] = {"ic": None, "mae": None,
                                        "hit": None, "n": int(mev.sum()),
                                        "ic_ir": None}
    models["baseline_composite"]["mae"] = None

    # Quantile 诊断 / 过拟合检查
    qdiag = _v4_quantile_diag_m(M)
    cross = [r["q_cross"] for r in preds if r.get("q_cross") is not None]
    qdiag["crossing_raw_med"] = float(np.median(cross)) if cross else None
    ins = [r["ins_ic"] for r in preds if r.get("ins_ic") is not None]
    overfit = {
        "lgbm_train_ic_med": float(np.median(ins)) if ins else None,
        "lgbm_test_ic": models["ml"]["ic"],
        "flag": None, "note": "Train IC 显著高于 Test IC → 过拟合标记",
    }
    if overfit["lgbm_train_ic_med"] is not None \
            and models["ml"]["ic"] is not None:
        overfit["flag"] = bool(
            overfit["lgbm_train_ic_med"] - models["ml"]["ic"] > 0.15)
    feat_imp_top = {}
    for r in preds:
        if r.get("feat_imp"):
            for f, g in r["feat_imp"]:
                feat_imp_top[f] = feat_imp_top.get(f, 0.0) + float(g)
    feat_imp_top = dict(sorted(feat_imp_top.items(), key=lambda x: -x[1]))

    # 因子聚合
    factors = _v4_factor_agg(preds)

    # ---- 组合回测：Baseline / Adaptive / Full 三档 + 消融 ----
    # 生存者偏差修复：不再按"测试段结束日距最新日 ≤45 天"剔除退市股，
    # 改为统一近端窗口（252 个交易日），窗口内仍存续的股票全部纳入；
    # 窗口内退市/长停的持仓由 _V4_STALE_BARS 规则按最后收盘价了结。
    all_cal_bt = sorted({d for r in preds for d in r["dates"]})
    bt_start = all_cal_bt[-252] if len(all_cal_bt) > 252 else all_cal_bt[0]
    rows_bt = [k for k, r in enumerate(preds)
               if r["dates"] and r["dates"][-1] >= bt_start]
    mats_bt = _v4_stack_subset([preds[k] for k in rows_bt])
    _v4_attach_rotation(mats_bt[1], mats_bt[0], mats_bt[2], ind_of, mkt, ind)
    _j0 = next((i for i, d in enumerate(mats_bt[0]) if d >= bt_start), 0)
    if _j0:
        mats_bt = (mats_bt[0][_j0:],
                   {k: v[:, _j0:] for k, v in mats_bt[1].items()},
                   mats_bt[2])
    p("v4.0：组合级回测（三档风险 × 策略 × 消融，"
      f"{len(rows_bt)}/{len(preds)} 只，窗口 {mats_bt[0][0]}~{mats_bt[0][-1]}）...")
    sims = {}
    tier_of_mode = {"保守": "保守", "稳健": "平衡", "激进": "激进"}
    for mode in ("保守", "稳健", "激进"):
        rules = {"mode": "baseline", "use_logistic": False,
                 "use_adaptive": False, "use_lgbm": False,
                 "use_quantile": False, "use_dist_exit": False}
        sims["baseline:" + mode] = _v4_portfolio_sim(
            mats_bt, _V4_TIERS[tier_of_mode[mode]], rules)
    for tn in ("保守", "平衡", "激进"):
        rules = {"mode": "adaptive", "use_logistic": False,
                 "use_lgbm": False, "use_quantile": False,
                 "use_dist_exit": False}
        sims["adaptive:" + tn] = _v4_portfolio_sim(
            mats_bt, _V4_TIERS[tn], rules)
        full_rules = {"mode": "full", "tier_name": tn}
        full_rules.update(_V4_TIER_EXTRA.get(tn, {}))
        sims["full:" + tn] = _v4_portfolio_sim(
            mats_bt, _V4_TIERS[tn], full_rules)
    for vname, vr in _V4_VARIANTS.items():
        for tn in ("保守", "平衡", "激进"):
            rules = {"mode": "full", "tier_name": tn}
            rules.update(_V4_TIER_EXTRA.get(tn, {}))
            rules.update(vr)
            sims["abl:%s:%s" % (vname, tn)] = _v4_portfolio_sim(
                mats_bt, _V4_TIERS[tn], rules)

    def _strip(m):
        return {k: v for k, v in m.items()
                if k not in ("equity", "dates", "trade_list")}

    strategies = {k: _strip(v) for k, v in sims.items()
                  if not k.startswith("abl:")}
    ablation = {}
    for vname, vr in _V4_VARIANTS.items():
        rules = {"mode": "full"}
        rules.update(vr)
        ic_m = _v4_entry_score(mats, rules)
        ablation[vname] = {
            "tier": {tn: _strip(sims["abl:%s:%s" % (vname, tn)])
                     for tn in ("保守", "平衡", "激进")},
            "entry_score_ic": ic_m["ic"],
            "entry_score_mae": ic_m["mae"],
        }

    # ---- 元信息 / 泄漏检查 ----
    all_dates = [d for r in preds for d in (r["dates"][0], r["dates"][-1])]
    spans = [len(r["dates"]) for r in preds]
    report = {
        "meta": {
            "ts": time.strftime("%Y-%m-%d %H:%M"),
            "deps": deps,
            "n_codes_pool": len(codes),
            "n_valid": len(preds),
            "n_valid_bt": len(rows_bt),
            "bt_align_note": "组合回测使用统一近端窗口（最后252个交易日），"
                             "窗口内退市/长停持仓按最后收盘价了结",
            "min_bars": min_bars,
            "date_min": min(all_dates),
            "date_max": max(all_dates),
            "span_med": int(np.median(spans)),
            "fold": _V4_FOLD,
            "warmup": _V4_WARMUP,
            "train_min": _V4_TRAIN_MIN,
            "cost": _V4_COST,
            "capital": _V4_CAPITAL,
            "lgbm_params": _V4_LGBM,
            "note_data": "回测范围为本地缓存可用数据；"
                         "见 n_codes_pool/n_valid。",
        },
        "horizon": horizon,
        "models": models,
        "quantile": qdiag,
        "overfit": overfit,
        "feat_imp_top": feat_imp_top,
        "factors": factors,
        "strategies": strategies,
        "ablation": ablation,
        "leakage_check": [
            "特征仅用 T 日及以前数据（形态匹配样本窗口结束于 T-W 之前）",
            "标签 Close[T+H]/Close[T]-1 仅作训练目标，不进特征",
            "StandardScaler/Lasso筛选/Horizon选择均只在训练段完成",
            "Walk-Forward 扩展窗：每折仅用折前数据训练，折间不重叠",
            "LightGBM 超参先验固定，未用 Test 调参",
            "三档风险为同一模型输出上的决策层参数，未分别训练",
            "组合回测为早盘信号：p_up/q*/ml_dyn/ATR 等决策列取 T-1，"
            "T 日收盘执行；止损由前一日设定、T 日盘中触发",
            "组合回测统一初始资金/手续费/滑点/成交时点/涨跌停/停牌规则",
            "组合回测使用统一近端窗口，窗口内退市/长停持仓按最后收盘价了结",
        ],
    }

    # ---- 落盘 ----
    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "research")
    try:
        os.makedirs(out_dir, exist_ok=True)

        def _jb(o):
            if isinstance(o, dict):
                return {str(k): _jb(v) for k, v in o.items()}
            if isinstance(o, (list, tuple)):
                return [_jb(v) for v in o]
            if isinstance(o, (np.floating, np.integer)):
                return o.item()
            if isinstance(o, float) and not np.isfinite(o):
                return None
            if isinstance(o, np.bool_):
                return bool(o)
            return o

        with open(os.path.join(out_dir, "v4_report.json"), "w",
                  encoding="utf-8") as f:
            json.dump(_jb(report), f, ensure_ascii=False, indent=1)
        with open(os.path.join(out_dir, "v4_factors.json"), "w",
                  encoding="utf-8") as f:
            json.dump(_jb({r["code"]: r["factor_table"] for r in preds
                           if r.get("factor_table")}),
                      f, ensure_ascii=False, indent=1)
        p("v4.0：报告已写入 research/v4_report.json")
    except Exception:
        log.exception("v4 报告落盘失败")
    return report


def _v4_print_report(r):
    """控制台摘要（CLI --v4）。"""
    m = r["meta"]
    print("=" * 76)
    print(f"v4.0 全A研究  {m['ts']}  股票池 {m['n_codes_pool']} 只 / "
          f"有效 {m['n_valid']} 只  "
          f"区间 {m['date_min']} ~ {m['date_max']}（中位{m['span_med']}日）")
    print(f"依赖: numpy={m['deps'].get('numpy')} "
          f"sklearn={m['deps'].get('sklearn')} "
          f"lightgbm={m['deps'].get('lightgbm')}")
    print("-" * 76)
    print("Horizon 实验（LightGBM 预测 vs 真实收益）")
    print(f"{'H':>4}{'IC':>9}{'IC_IR':>8}{'MAE':>9}{'方向命中':>9}{'样本':>9}")
    for H in ("1", "5", "10"):
        e = r["horizon"].get(H, {})
        f = lambda v, k=100: "-" if v is None else f"{v*k:+.3f}"
        print(f"{H:>4}{f(e.get('ic'), 1):>9}{f(e.get('ic_ir'), 1):>8}"
              f"{f(e.get('mae'), 1):>9}"
              f"{f(e.get('hit')):>9}{e.get('n', 0):>9}")
    print("Horizon 自适应选择分布: " + str(r["horizon"].get("h_choice_dist")))
    print("-" * 76)
    print("模型比较（vs 当日所选 Horizon 真实收益）")
    print(f"{'模型':<20}{'IC':>9}{'MAE':>9}{'方向命中':>9}{'样本':>9}")
    NM = {"ml": "LightGBM", "q50": "Quantile Q50", "adaptive": "Lasso得分",
          "p_up": "Logistic p_up", "l1_up": "L1形态up_prob",
          "l1_ret": "L1相似样本收益", "baseline_composite": "v3.3多维评分"}
    for k, e in r["models"].items():
        f = lambda v, k2=100: "-" if v is None else f"{v*k2:+.3f}"
        print(f"{NM.get(k, k):<20}{f(e.get('ic'), 1):>9}"
              f"{f(e.get('mae'), 1):>9}{f(e.get('hit')):>9}{e['n']:>9}")
    q = r["quantile"]
    print("-" * 76)
    print("Quantile 诊断: " + "  ".join(
        f"P{qk.split('_')[1]}={v:.4f}" if v is not None else "-"
        for qk, v in q.items() if qk.startswith("pinball"))
        + f"  覆盖率[10,90]={q.get('coverage_10_90')}"
        + f"  原始交叉率={q.get('crossing_raw_med')}")
    o = r["overfit"]
    print(f"LightGBM 过拟合检查: Train IC 中位 {o['lgbm_train_ic_med']} "
          f"vs Test IC {o['lgbm_test_ic']} → "
          f"{'⚠️疑似过拟合' if o['flag'] else '未见明显过拟合'}")
    print("-" * 76)
    print("因子有效性（跨股聚合）")
    print(f"{'因子':<10}{'IC中位':>9}{'稳定性':>8}{'入选率':>8}{'中位|权重|':>10}")
    for f_, a in r["factors"].items():
        if f_.startswith("_"):
            continue
        print(f"{f_:<10}{a['train_ic_med']:+9.3f}{a['stability_med']:8.2f}"
              f"{a['sel_pct']*100:7.0f}%{a['weight_med']:10.4f}")
    print("-" * 76)
    _c = _V4_COST
    print("组合回测（成本：滑点%.2f%%/佣金%.3f%%/印花税%.2f%%；初始%d万）"
          % (_c["slip"] * 100, _c["commission"] * 100, _c["stamp"] * 100,
             int(_V4_CAPITAL / 10000)))
    print(f"{'策略':<24}{'年化':>9}{'回撤':>9}{'Calmar':>8}{'Sharpe':>8}"
          f"{'胜率':>7}{'盈亏比':>7}{'交易':>6}{'均持仓':>7}")
    for k, v in r["strategies"].items():
        g = lambda v_, d=1: "-" if v_ is None else f"{v_*100:+.{d}f}%"
        g2 = lambda v_: "-" if v_ is None else f"{v_:.2f}"
        hold = "-" if v["avg_hold"] is None else f"{v['avg_hold']:.1f}"
        print(f"{k:<24}{g(v['ann']):>9}{g(v['mdd']):>9}"
              f"{g2(v['calmar']):>8}{g2(v['sharpe']):>8}"
              f"{g(v['winrate']):>7}{g2(v['pf']):>7}{v['trades']:>6}"
              f"{hold:>7}")
    print("-" * 76)
    print("消融实验（平衡档；IC=该变体入场分数 pooled IC）")
    print(f"{'变体':<28}{'年化':>9}{'回撤':>9}{'Calmar':>8}{'Sharpe':>8}"
          f"{'胜率':>7}{'交易':>6}{'IC':>8}")
    for vn, a in r["ablation"].items():
        v = a["tier"]["平衡"]
        g = lambda v_, d=1: "-" if v_ is None else f"{v_*100:+.{d}f}%"
        g2 = lambda v_: "-" if v_ is None else f"{v_:.2f}"
        ic = a.get("entry_score_ic")
        print(f"{vn:<28}{g(v['ann']):>9}{g(v['mdd']):>9}"
              f"{g2(v['calmar']):>8}{g2(v['sharpe']):>8}{g(v['winrate']):>7}"
              f"{v['trades']:>6}{('-' if ic is None else f'{ic:+.3f}'):>8}")
    print("=" * 76)
    print("注：全部为历史统计研究，不构成投资建议。")


# ============ v6.1.3 组合策略引擎（稳健/均衡/激进；全A/主板/ETF/全A含ETF） ============
# v6.2.3 起激进档=原「高风险」板块轮动策略（进攻优先，不靠大盘择时）：
#   ① 选股评分 rotate：所属行业 20 日动量排名（sec_w=0.5）为主，
#      叠加个股动量/低波基准（mom_w=0.7）——强势板块内的强势股优先；
#   ② 闸门 rotation：大盘均线权重降到 40%（_ROT_MARKET_W，旧口径为 100%），
#      板块广度（20 日动量为正的行业占比）占 60%，阈值 0.35 → 大盘在均线上
#      阀门恒开，大盘走弱时约六成行业动量为正仍持仓：阀门开得更久
#      （全期 1010/1636=62% vs 旧闸门 777/857），只在板块间来回切换，
#      而不是空仓避险；
#   ③ 个股池按口径（全A/主板/ETF/全A含ETF），Top5、每 10 日调仓；
#   ④ 解除「涨停不买」allow_limit_up=True（信号日封板也按涨停价买入）。
#
# 原理（详见 README 第二节；v6.2.3 起三档，去「高风险」名）：
#   稳健 = 「20日动量 + 20日低波」横截面等权 Top10 + IC 确认层 +
#          换仓缓冲带20，每20日调仓，上证 MA20 闸门（T-1 收盘在均线上才
#          持仓）——长期持有低换手档（v6.5.0 由 reb10/buffer10 拉长）。
#   均衡 = 老稳健算法（v6.4.2 口径）：blend 等权 Top10 + IC 确认层 +
#          换仓缓冲带10，每10日调仓，上证 MA20 闸门——中期持有档；
#          原 beta-Top5 / blend_mom-Top20 均衡策略 v6.5.0 淘汰。
#   激进 = 板块轮动 rotate（行业20日动量0.5 + 个股动量/低波0.5）Top5/10日，
#          板块轮动闸门 + 允许打板——原「高风险」档（v6.1.9 新开发）
#   稳健/均衡档基准统一对标上证（sh000001），
#   激进档对标科创50（sh000688，原 v6.1.1 口径）。
# 防前视：信号/闸门/流动性过滤全部截止 T-1，T 日收盘成交；涨停不买、
#         跌停不卖、停牌顺延；退市/长停 20 日后按最后收盘价了结。
# 调仓相位：资金分 reb 份错开相位同时运行后平均（tranche averaging），
#         消除单一调仓日的运气；tier_backtest 报告相位年化区间。

# 激进档公共模板（v6.2.3 起＝原高风险/板块轮动策略）：板块轮动评分 + 板块轮动闸门 + 打板
# （各口径仅换 universe）。top5/reb10/sec_w0.5 与闸门 40/35 由全期+样本外+强势段扫参选定
# （CHANGELOG v6.1.9）：all 全期 +117.5%、val +31.4%、bull +66.7%；开闸 1010/1636（62%）。
_ROT = dict(score="rotate", sec_w=0.5, mom_w=0.7, top=5, reb=10,
            gate="sh000001", ma=20, gate_mode="rotation",
            allow_limit_up=True)

# v6.2.3 档位重定名（四档 → 三档）：原「稳健」（blend_mom 0.6/Top20/20日）
# 策略淘汰；原「均衡」→ 稳健、原「激进」→ 均衡、原「高风险」→ 激进。
# 自此不存在「高风险」这个名字。
# v6.3.1 稳健档收紧：IC 确认层 + Top10 + 换仓缓冲带10（原 Top20、无确认），
# 交易数约 -57%、样本外（val/bull）显著增强；候选须过 tier_ic_confirm
# 「历史信号 IC 显著为正 + MA20/60 趋势在场」，确认不足宁缺毋滥。
# v6.4.0 曾新增 test：sm701 实验档（Top10/每日重排、无闸门）；
# v7.3.0 删除 test——sm701 改为外接算法（external/sm701_ext.py）：A 股
# 作为「sm701上涨概率」候选参加单股消融（可选关），多市场由市场策略链
# 直出；不再以组合档位形式占用 TIER_CFG。
# v6.4.2 稳健档再收紧（只做高胜率、严控回撤）：四口径稳健统一加
# mdd_guard=0.08——本相位净值从峰值回撤超 8% 即清仓熔断（reason="mdd_guard"，
# 峰值重置、下个调仓日才可重建；跌停/停牌顺延），把最大回撤机械地压在
# 8%+单日跳空量级，代价是可能踏空反弹。
# v6.5.0 档位重构：原 beta-Top5 / blend_mom-Top20 均衡策略淘汰；
# 均衡接管 v6.4.2 老稳健口径（blend-Top10/reb10/buffer10/IC/熔断8%），
# 新稳健在老稳健基础上拉长持有（reb10→20、buffer10→20，换手更低）；
# 熔断改为稳健/均衡两档配置，激进不设，保持进攻弹性。
TIER_CFG = {
    "稳健": dict(universe="all", score="blend", top=10, reb=20,
                 gate="sh000001", ma=20, hold_buffer=20, ic_filter=True,
                 mdd_guard=0.08),
    "均衡": dict(universe="all", score="blend", top=10, reb=10,
                 gate="sh000001", ma=20, hold_buffer=10, ic_filter=True,
                 mdd_guard=0.08),
    "激进": dict(_ROT, universe="all"),
}
# 主板口径：稳健长期持有（reb20/buffer20），均衡为老稳健中期口径
# （blend 等权 Top10/reb10/buffer10/IC/熔断8%/上证MA20）。
# 原 blend_mom 均衡（动量0.7/低波0.3 Top20 高换手）v6.5.0 淘汰，
# blend_mom 评分保留仅作研究对照。
TIER_CFG_MAIN = {
    "稳健": dict(universe="main", score="blend", top=10, reb=20,
                 gate="sh000001", ma=20, hold_buffer=20, ic_filter=True,
                 mdd_guard=0.08),
    "均衡": dict(universe="main", score="blend", top=10, reb=10,
                 gate="sh000001", ma=20, hold_buffer=10, ic_filter=True,
                 mdd_guard=0.08),
    "激进": dict(_ROT, universe="main"),
}
# ETF 口径：稳健长期持有（reb20/buffer20），均衡为老稳健中期口径
# （blend 等权 Top10/reb10/buffer10/IC/熔断8%/上证MA20）；
# 激进仍用 rotate（ETF 无行业时板块动量退化为自身动量，
# 见 tier_sector_features），闸门一律板块轮动口径。
TIER_CFG_ETF = {
    "稳健": dict(universe="etf", score="blend", top=10, reb=20,
                 gate="sh000001", ma=20, hold_buffer=20, ic_filter=True,
                 mdd_guard=0.08),
    "均衡": dict(universe="etf", score="blend", top=10, reb=10,
                 gate="sh000001", ma=20, hold_buffer=10, ic_filter=True,
                 mdd_guard=0.08),
    "激进": dict(_ROT, universe="etf"),
}
# 全A含ETF 口径：稳健长期持有（reb20/buffer20），均衡为老稳健中期口径
# （blend 等权 Top10/reb10/buffer10/IC/熔断8%/上证MA20）。
TIER_CFG_ALLETF = {
    "稳健": dict(universe="all_etf", score="blend", top=10, reb=20,
                 gate="sh000001", ma=20, hold_buffer=20, ic_filter=True,
                 mdd_guard=0.08),
    "均衡": dict(universe="all_etf", score="blend", top=10, reb=10,
                 gate="sh000001", ma=20, hold_buffer=10, ic_filter=True,
                 mdd_guard=0.08),
    "激进": dict(_ROT, universe="all_etf"),
}
TIER_UNIVERSES = {"all": TIER_CFG, "main": TIER_CFG_MAIN,
                  "etf": TIER_CFG_ETF, "all_etf": TIER_CFG_ALLETF}
UNIVERSE_NAME = {"all": "全A", "main": "沪深主板", "etf": "ETF",
                 "all_etf": "全A含ETF"}
# 稳健/均衡档统一对标上证（sh000001，v6.5.0 起均衡由科创50切回上证，
# 与其承接的老稳健策略同基准）；激进档对标科创50。
# ETF 因池内无科创语义，主基准同样统一用上证/科创50（闸门是另一回事，
# 池内实测用上证 MA20）。
TIER_BENCH = {
    ("all", "稳健"): "sh000001", ("all", "均衡"): "sh000001",
    ("all", "激进"): "sh000688",
    ("main", "稳健"): "sh000001", ("main", "均衡"): "sh000001",
    ("main", "激进"): "sh000688",
    ("etf", "稳健"): "sh000001", ("etf", "均衡"): "sh000001",
    ("etf", "激进"): "sh000688",
    ("all_etf", "稳健"): "sh000001", ("all_etf", "均衡"): "sh000001",
    ("all_etf", "激进"): "sh000688",
}
# 基准指数中文名（报告/对照用）
BENCH_NAME = {"sh000001": "上证指数", "sz399006": "创业板指",
              "sh000688": "科创50", "sz399001": "深证成指"}


def tier_cfg(tier, universe="all"):
    """按口径取某档配置（all=全A / main=主板 / etf=ETF / all_etf=全A含ETF）。"""
    return dict(TIER_UNIVERSES.get(universe, TIER_CFG).get(tier) or
                TIER_CFG.get(tier) or {})


def tier_default_names(universe="all"):
    """默认研究/回测档位：稳定三档。"""
    base = TIER_UNIVERSES.get(universe, TIER_CFG)
    return [t for t in base
            if not (base.get(t) or {}).get("experimental")]


def tier_gate_label(cfg):
    """档位闸门短标签。"""
    if not cfg.get("gate"):
        return "无闸门"
    return f"闸门 {cfg['gate']} MA{cfg.get('ma')}"


def tier_universe_mask(codes, kind):
    """标的池掩码（v6.1.2）：
      all      = 全A个股（**不含** ETF，保持历史口径不变）
      all_etf  = 全A个股 + ETF
      main     = 沪深主板个股
      chinext  = 创业板个股
      etf      = 仅 ETF/LOF"""
    if kind == "chinext":
        return np.array([c.startswith("sz30") for c in codes])
    if kind == "main":
        return np.array([c.startswith(("sh60", "sz00")) for c in codes])
    if kind == "etf":
        return np.array([_is_etf(c) for c in codes])
    if kind == "all_etf":
        return np.ones(len(codes), bool)
    # all（默认）：显式排除 ETF，保证 2026-09 之前的口径可比
    return np.array([not _is_etf(c) for c in codes])
_TIER_PREFIXES = ("sh60", "sh68", "sz00", "sz30",
                  "sh51", "sh56", "sh58", "sz15", "sz16", "sz18")
_TIER_MIN_PRICE = 1.0
_TIER_MIN_BARS = 250
_TIER_MIN_AMOUNT = 3e5            # V(手)×价 = 成交额/100，3e5 → 3000万元
# ⚠ 口径说明（v6.1.5 审查 P0-2，未引入新数据无法消除，特此备案）：
# 上面的绝对价/流动性门槛作用在「以今天为锚的乘法前复权价」上（tier_load_panel
# 用 adjust.k 缩放 hfq）。k 由最新日 raw/hfq 配对算出，含 t 之后的分红/送转信息，
# 因此历史交易日的绝对价与成交额门槛带**当前锚**：同一回测在不同日期重跑，
# k 变化会轻微改变历史可交易池（不可完全复现）。收益率类指标（ret20/vol20/
# beta/闸门）是比值，受 k 影响可约掉；受损面仅限可交易池/绝对阈值。
# 彻底修复需库内保存**历史复权因子**（point-in-time），届时门槛改用当日 raw 价。
_TIER_STALE_DAYS = 20
_TIER_SLIP = 0.001
_TIER_COMMISSION = 0.00025
_TIER_MIN_COMMISSION = 5.0
_TIER_STAMP = 0.001
_TIER_TRANSFER = 0.00001
_TIER_LOT = 100
_TIER_CACHE = {}

# ---- sm70x 外接算法桥接（v7.3.0 隔离；v7.4.0 兼容 sm701 新克隆）----
# 本文件不再内嵌 sm701 模型/特征/副本库代码；sm701 目录（数据+模型）仍是
# 仓库外资产，git 不分发（详见 external/sm701_ext.py 与 .gitignore）。
# 接入开关：ini [predict] sm701_ext=0 → 其他市场只看行情、A 股消融剔除
# sm701 候选；消融开关：[predict] sm701_ablation=0 → 不参加 A 股消融。
# 路径可用 SM70_DIR / SM70_DB / SM70_MODEL / SM70_PRED（兼容 SM701_*）覆盖；
# 行情库兼容 sm701 原生表与桌面 global_daily.db（market 列统一表）。
import external.sm701_ext as _sm701_ext
import external.sm701_cloud as _sm701_cloud

_sm701_ext.init_host(globals())
from external.sm701_ext import (  # noqa: E402,F401
    _SM701_MK, _SM701_SIG_BUY, _SM701_SIG_SELL,
    _db_latest_date, _sig_sm701, _sig_sm701_from_probs,
    _sm701_cache_epoch, _sm701_code, _sm701_conn, _sm701_module,
    _sm701_predict_feats, _sm701_live_one, _sm701_live_predict,
    _sm701_read_bars, _sm701_stock_info, sm701_has_model, sm701_market_pool,
    sm701_paths, sm701_prob_map, sm701_score_matrix, sm701_status,
    sm702_dir, sm702_mult, sm702_pred_map, sm702_veto, sm70x_series)
from external.sm701_ext import (  # noqa: E402,F401
    EXT_RISK as _SM701_EXT_RISK)


def _sm701_cloud_ready():
    """云端 sm701 是否可用（Key 已配置；v7.5.21）。"""
    try:
        return bool(_sm701_cloud.enabled())
    except Exception:
        return False


def _sm701_available(market):
    """sm70x 是否有可用输出：本地模型优先，其次云 API（仅最新一日）。"""
    try:
        if sm701_has_model(market):
            return True
    except Exception:
        pass
    return _sm701_cloud_ready()


def _sm701_strategy_usable(market):
    """当前配置下 sm701 策略是否可用：总开关 + A股消融开关 + 模型/云存在。

    v7.3.5：用于忽略缓存里残留的 sm701 策略（旧版 sm701_ext=0 只影响
    新一轮消融/多市场直出，已缓存策略仍会被 load_strategy 沿用）。
    v7.5.21：云 API 已配置时也视为可用（云端只出最新一日信号）。"""
    if not CFG.SM701_EXT_ON:
        return False
    if market == "cn" and not CFG.SM701_JOIN_ABLATION:
        return False
    return _sm701_available(market)


def tier_segments(cal):
    """回测段定义（tranche 起点由各档 reb 决定，见 tier_eval）。"""
    return {
        "full": ("2022-09-01", cal[-1]),
        "train": (cal[0], "2024-12-31"),
        "val": ("2025-08-29", cal[-1]),
        "val2025": ("2025-01-02", "2025-08-28"),
        "bull": ("2025-03-18", "2026-09-04"),
        # v6.6.4：与 sm701 历史预测同起点的公平对照区间（研究/对比脚本用）
        "sm701": ("2024-03-12", cal[-1]),
    }


def tier_load_panel():
    """全A日K面板（hfq × adjust = 乘法前复权≈现价）。结果缓存。

    v6.3.0：全库约 800 万行改**游标流式 + SQL 前缀过滤**填充——原
    `fetchall()` 一次性构造数百万 Python 元组（单进程峰值 ~3.6GB），
    消融多个 worker 各自建表会 OOM。输出与旧实现逐元素一致。"""
    if np is None:
        raise RuntimeError("组合引擎需要 numpy")
    if _TIER_CACHE.get("panel") is not None:
        return _TIER_CACHE["panel"]
    # v7.5.78：面板磁盘缓存（_data/，已 gitignore）——全库流式填充 ~90s，
    # 跨进程复用可把每日首次打开的荐股从 ~190s 降到秒级。指纹 = DB 路径 +
    # (size, mtime_ns)，任一写库都会失效自动重建；读写失败静默回落现算。
    _cache_f = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "_data", "tier_panel_v1.npz")
    _fp = None
    try:
        _st = os.stat(DB_PATH)
        _fp = (os.path.abspath(DB_PATH), str(_st.st_size),
               str(_st.st_mtime_ns))
        if os.path.isfile(_cache_f):
            _z = np.load(_cache_f, allow_pickle=False)
            if (tuple(str(s) for s in _z["fp"]) == _fp
                    and _z["C"].shape == _z["V"].shape):
                _panel = (list(_z["codes"]), list(_z["cal"]),
                          _z["C"], _z["V"])
                _TIER_CACHE["panel"] = _panel
                log.info("tier panel 磁盘缓存命中 %d 只 × %d 日",
                         len(_panel[0]), len(_panel[1]))
                return _panel
    except Exception:
        log.debug("tier panel 磁盘缓存读取失败(现算)", exc_info=True)
    t0 = time.time()
    like = " OR ".join(["code LIKE ?"] * len(_TIER_PREFIXES))
    pres = [p + "%" for p in _TIER_PREFIXES]
    with db_conn() as conn:
        adj = {c: (k or 1.0) for c, k in
               conn.execute("select code,k from adjust")}
        codes = [c for (c,) in conn.execute(
            f"select distinct code from daily_bars where date>=? "
            f"and ({like}) order by code", ("2020-01-01", *pres))]
        cal = [d for (d,) in conn.execute(
            f"select distinct date from daily_bars where date>=? "
            f"and ({like}) order by date", ("2020-01-01", *pres))]
        didx = {d: i for i, d in enumerate(cal)}
        n, nc = len(codes), len(cal)
        C = np.full((n, nc), np.nan, np.float32)
        V = np.zeros((n, nc), np.float32)
        code_pos = {c: i for i, c in enumerate(codes)}
        # v7.5.78：pandas 批量读入 + 向量下标填充（与旧游标循环逐元素一致，
        # 已实测 C/V 完全相等；填充段 ~90s→~15-40s）。pandas 不可用回落循环。
        _filled = False
        try:
            import pandas as _pd
            _df = _pd.read_sql_query(
                f"select code,date,close,vol from daily_bars where date>=? "
                f"and ({like}) order by code,date", conn,
                params=["2020-01-01", *pres])
            _ci = _df["code"].map(code_pos).to_numpy()
            _di = _df["date"].map(didx).to_numpy()
            _kv = np.array([adj.get(c, 1.0) for c in codes],
                           dtype=np.float64)
            _cl = _df["close"].to_numpy(np.float64)
            _vals = np.where(_cl != 0, _cl * _kv[_ci], np.nan)
            C[_ci, _di] = _vals.astype(np.float32)
            V[_ci, _di] = _df["vol"].fillna(0).to_numpy(np.float32)
            _filled = True
        except Exception:
            log.debug("tier panel pandas 填充失败，回落游标循环", exc_info=True)
        if not _filled:
            cur = conn.execute(
                f"select code,date,close,vol from daily_bars where date>=? "
                f"and ({like}) order by code,date", ("2020-01-01", *pres))
            ci, cur_code = -1, None
            for c, d, cl, v in cur:
                if c != cur_code:
                    cur_code = c
                    ci = code_pos.get(c, -1)
                    if ci < 0:
                        continue
                elif ci < 0:
                    continue
                k = adj.get(c, 1.0)
                col = didx[d]
                C[ci, col] = (cl * k) if cl else np.nan
                V[ci, col] = v or 0.0
    log.info("tier panel %d 只 × %d 日 (%.0fs)", len(codes), len(cal),
             time.time() - t0)
    _TIER_CACHE["panel"] = (codes, cal, C, V)
    if _fp is not None:
        try:
            os.makedirs(os.path.dirname(_cache_f), exist_ok=True)
            _tmp = _cache_f + ".tmp.npz"
            np.savez(_tmp, codes=np.array(codes), cal=np.array(cal),
                     C=C, V=V, fp=np.array(_fp))
            os.replace(_tmp, _cache_f)
        except Exception:
            log.debug("tier panel 磁盘缓存写入失败(忽略)", exc_info=True)
    return codes, cal, C, V


# ================= v6.3.0 异动·全市场相似历史（激进/均衡专属） =================
# 逻辑：①目标股近端出现「超出自身历史波动范围」的异动事件（因果分位，无前视）；
# ②把该异动与全市场历史异动事件按 K线形态/事件后路径/量比/换手率/RSI/波动率
# 匹配；③统计相似事件在「事件后第 k 日」（k=目标股距异动日交易日数）的次日/
# 3日/5日表现与封板率；④方向明确时覆盖原策略信号，激进档附打板提示。
# 仅用于单股分析展示/决策提示，不参与消融选型与组合回测（见 ARCHITECTURE 3.15）。

_ANALOG_CACHE = {"events": None}
_ANALOG_LOCK = threading.Lock()


def _analog_roll_stats(r1, C, n_rsi=14, n_vola=20):
    """单股简单RSI / 近n_vola日收益波动率数组（向量化，NaN传播）。"""
    T = C.size
    rsi = np.full(T, np.nan, np.float32)
    vol = np.full(T, np.nan, np.float32)
    d = np.diff(C)
    up = np.where(d > 0, d, 0.0)
    dn = np.where(d < 0, -d, 0.0)
    cu = np.concatenate(([0.0], np.cumsum(up)))
    cd = np.concatenate(([0.0], np.cumsum(dn)))
    g = cu[n_rsi:] - cu[:-n_rsi]
    l = cd[n_rsi:] - cd[:-n_rsi]
    den = g + l
    with np.errstate(invalid="ignore", divide="ignore"):
        rsi[n_rsi:] = np.where(den > 0, 100.0 * g / den, np.nan)
    x = np.nan_to_num(r1, nan=0.0)
    fin = np.isfinite(r1).astype(float)
    cx = np.concatenate(([0.0], np.cumsum(x)))
    cxx = np.concatenate(([0.0], np.cumsum(x * x)))
    cf = np.concatenate(([0.0], np.cumsum(fin)))
    cnt = cf[n_vola:] - cf[:-n_vola]
    sx = cx[n_vola:] - cx[:-n_vola]
    sxx = cxx[n_vola:] - cxx[:-n_vola]
    with np.errstate(invalid="ignore", divide="ignore"):
        m = sx / np.maximum(cnt, 1)
        var = np.where(cnt >= 2, sxx / np.maximum(cnt, 1) - m * m, np.nan)
    vol[n_vola - 1:] = np.sqrt(np.maximum(var, 0.0))
    return rsi, vol


def _analog_events():
    """全市场A股异动事件表（进程内缓存，构建一次约数秒；多线程安全）。"""
    if _ANALOG_CACHE.get("events") is not None:
        return _ANALOG_CACHE["events"]
    if np is None:
        return None
    with _ANALOG_LOCK:
        if _ANALOG_CACHE.get("events") is None:
            _ANALOG_CACHE["events"] = _analog_events_build()
        return _ANALOG_CACHE["events"]


def _analog_flag_panel(A1, A5):
    """全市场因果异动标记（列=市场日历，分块跨股向量化，只返回 mask）。

    每 ANALOG_PCT_STEP 列用该列以前的历史算 99.5 分位（块内沿用，因果近似）；
    |单日| ≥ max(分位,5%) 或 |5日| ≥ max(分位,10%) 记事件。
    分位用「NaN→inf 后按行排序 + 每行有限个数的 99.5% 索引」实现，
    比 np.nanpercentile(axis=1)（内部 apply_along_axis 逐行 Python 循环）快 ~6 倍；
    不落 th1/th5 全局面板以省内存（OOM 回归修复）。"""
    N, T = A1.shape
    mask = np.zeros((N, T), bool)
    step = max(5, int(CFG.ANALOG_PCT_STEP))
    frac = CFG.ANALOG_PCT / 100.0

    def _pct(sub):
        fin = np.isfinite(sub)
        cnt = fin.sum(axis=1)
        s = np.where(fin, sub, np.inf)
        s.sort(axis=1)
        k = np.clip((np.ceil(frac * cnt).astype(np.int64) - 1),
                    0, np.maximum(cnt - 1, 0))
        q = np.take_along_axis(s, k[:, None], axis=1)[:, 0]
        return np.where(np.isfinite(q), q, np.nan), cnt

    with np.errstate(invalid="ignore"):
        for b in range(CFG.ANALOG_MIN_HIST, T, step):
            e = min(b + step, T)
            q1, cnt1 = _pct(A1[:, :b])
            q5, cnt5 = _pct(A5[:, :b])
            q1 = np.where(cnt1 >= CFG.ANALOG_MIN_HIST,
                          np.maximum(q1, 0.05), np.nan)
            q5 = np.where(cnt5 >= CFG.ANALOG_MIN_HIST,
                          np.maximum(q5, 0.10), np.nan)
            s1, s5 = A1[:, b:e], A5[:, b:e]
            m1 = np.isfinite(s1) & (s1 >= q1[:, None])
            m5 = np.isfinite(s5) & (s5 >= q5[:, None])
            mask[:, b:e] = m1 | m5
    return mask


def _analog_events_build():
    """事件定义（因果分位，见 `_analog_flag_panel`）：|单日收益| ≥
    max(99.5分位, 5%) 或 |5日累计| ≥ max(99.5分位, 10%)。事件特征：
    K线形态(W日对数收益 z-normalize)/量比/换手率/RSI14/20日波动/事件r5。"""
    codes, cal, C, V = tier_load_panel()
    keep = np.array([(str(c).startswith(("sh60", "sh68", "sz00", "sz30"))
                      and not _is_etf(c)) for c in codes])
    codes = [c for c, k2 in zip(codes, keep.tolist()) if k2]
    C, V = C[keep], V[keep]
    if C.shape[0] == 0:
        _ANALOG_CACHE["events"] = {"empty": True}
        return _ANALOG_CACHE["events"]
    N, T = C.shape
    W = CFG.ANALOG_SHAPE_W
    with np.errstate(invalid="ignore", divide="ignore"):
        r1 = np.full_like(C, np.nan)
        r1[:, 1:] = C[:, 1:] / C[:, :-1] - 1.0
        r5 = np.full_like(C, np.nan)
        r5[:, 5:] = C[:, 5:] / C[:, :-5] - 1.0
        A1 = np.abs(r1).astype(np.float32)
        A5 = np.abs(r5).astype(np.float32)
    # 因果异动标记（跨股向量化）→ 立即释放大面板（OOM 回归修复）
    mask = _analog_flag_panel(A1, A5)
    del A1, A5, r1, r5
    shares = {}
    try:
        with db_conn() as conn:
            shares = {c: s for c, s in conn.execute(
                "select code,shares from et_shares") if s and s > 0}
    except Exception:
        log.warning("异动相似: 读取总股本失败", exc_info=True)
    s_list, j_list, shape_list = [], [], []
    vr_list, to_list, rsi_list, vol_list, r5_list = [], [], [], [], []
    arange_w = np.arange(W)
    for s in range(N):
        days = np.where(mask[s])[0]
        days = days[days >= W]
        if days.size == 0:
            continue
        # K线形态：事件日前 W 日对数收益（价格窗口现算，不落 L 面板）
        col0 = days[:, None] - W + arange_w[None, :]
        with np.errstate(invalid="ignore", divide="ignore"):
            win = np.log(C[s, col0 + 1] / C[s, col0])
        ok = np.all(np.isfinite(win), axis=1)
        if not ok.any():
            continue
        win_ok = win[ok]
        mu = win_ok.mean(axis=1, keepdims=True)
        sd = win_ok.std(axis=1, keepdims=True)
        good = sd[:, 0] > 1e-9
        if not good.any():
            continue
        days = days[ok][good]
        zshape = (win_ok[good] - mu[good]) / sd[good]
        # 量比（前20日均量，不含当日；逐股 cumsum 现算）
        v0 = V[s, days]
        cntd = np.minimum(days, 20)
        cv = np.concatenate(([0.0], np.cumsum(V[s], dtype=np.float64)))
        vsum = cv[days] - cv[days - cntd]
        with np.errstate(invalid="ignore", divide="ignore"):
            vb = vsum / np.maximum(cntd, 1)
            vr = np.where(vb > 0, v0 / vb, np.nan)
        sh = shares.get(codes[s])
        to = (v0 * 10000.0 / sh) if sh else np.full(days.size, np.nan)
        # 当日 r1/r5/RSI/波动 按需现算（省 r1/r5 全局面板）
        rs1 = np.full(T, np.nan, np.float64)
        with np.errstate(invalid="ignore", divide="ignore"):
            rs1[1:] = C[s, 1:] / C[s, :-1] - 1.0
        rsi_a, vol_a = _analog_roll_stats(rs1, C[s])
        rs5 = np.full(T, np.nan, np.float64)
        with np.errstate(invalid="ignore", divide="ignore"):
            rs5[5:] = C[s, 5:] / C[s, :-5] - 1.0
        s_list.extend([s] * days.size)
        j_list.append(days)
        shape_list.append(zshape.astype(np.float32))
        vr_list.append(vr.astype(np.float32))
        to_list.append(np.asarray(to, dtype=np.float32))
        rsi_list.append(rsi_a[days])
        vol_list.append(vol_a[days])
        r5_list.append(rs5[days])
    if not j_list:
        _ANALOG_CACHE["events"] = {"empty": True}
        return _ANALOG_CACHE["events"]
    out = {
        "cal": cal, "C": C,
        "s": np.asarray(s_list, np.int32),
        "j": np.concatenate(j_list).astype(np.int32),
        "shape": np.vstack(shape_list),
        "vr": np.concatenate(vr_list),
        "to": np.concatenate(to_list),
        "rsi": np.concatenate(rsi_list),
        "vola": np.concatenate(vol_list),
        "r5": np.concatenate(r5_list),
    }
    out["code"] = np.array([codes[k2] for k2 in out["s"]])
    _ANALOG_CACHE["events"] = out
    log.info("异动事件表 %d 例（A股 %d 只）", out["j"].size, len(codes))
    return out


def _analog_series(rows):
    """rows → (closes, vols, r1, r5)；numpy 缺失/历史过短/数据非法返回 None。"""
    n = len(rows)
    if np is None or n < CFG.ANALOG_MIN_HIST + 10:
        return None
    try:
        closes = np.asarray([float(r["close"]) for r in rows], float)
    except (TypeError, ValueError):
        return None
    if not np.all(np.isfinite(closes)) or closes[-1] <= 0:
        return None
    vols = np.asarray([float(r.get("vol") or 0.0) for r in rows], float)
    with np.errstate(invalid="ignore", divide="ignore"):
        r1 = np.full(n, np.nan)
        r1[1:] = closes[1:] / closes[:-1] - 1.0
        r5 = np.full(n, np.nan)
        r5[5:] = closes[5:] / closes[:-5] - 1.0
    return closes, vols, r1, r5


def _analog_triggers(rows, closes, r1, r5, lo=None):
    """目标股因果异动事件（阈值只用事件日以前数据，无前视）。

    lo=None → 全历史（从 ANALOG_MIN_HIST 起）；否则从 lo 起扫。
    返回事件 dict 列表（时间升序），与 `analog_scan` 判定完全同口径。"""
    n = len(rows)
    start = max(0, CFG.ANALOG_MIN_HIST if lo is None else lo)
    out = []
    for t in range(start, n):
        if not np.isfinite(r1[t]):
            continue
        b1 = np.abs(r1[:t]); b1 = b1[np.isfinite(b1)]
        if b1.size < CFG.ANALOG_MIN_HIST:
            continue
        b5 = np.abs(r5[:t]); b5 = b5[np.isfinite(b5)]
        q1 = max(float(np.percentile(b1, CFG.ANALOG_PCT)), 0.05)
        q5 = (max(float(np.percentile(b5, CFG.ANALOG_PCT)), 0.10)
              if b5.size >= CFG.ANALOG_MIN_HIST else 1.0)
        hit1 = abs(r1[t]) >= q1
        hit5 = bool(np.isfinite(r5[t]) and abs(r5[t]) >= q5)
        if hit1 or hit5:
            out.append({"i": t, "date": rows[t]["date"],
                        "r1": float(r1[t]),
                        "r5": float(r5[t]) if np.isfinite(r5[t]) else 0.0,
                        "th1": q1, "th5": q5,
                        "kind": ("单日+5日" if hit1 and hit5
                                 else "单日" if hit1 else "5日")})
    return out


def _analog_shares(full):
    """目标股总股本（et_shares）；缺失返回 None。"""
    if not full:
        return None
    try:
        with db_conn() as conn:
            row = conn.execute("select shares from et_shares where code=?",
                               (full,)).fetchone()
            return float(row[0]) if row and row[0] else None
    except Exception:
        return None


def _analog_query(closes, vols, e_i, rsi_a, vol_a, sh_q, r5ev):
    """异动事件日查询特征（形态/量比/换手/RSI/波动/r5）。"""
    W = CFG.ANALOG_SHAPE_W
    lc = np.log(closes[e_i - W:e_i])
    sd_q = float(lc.std())
    qshape = ((lc - lc.mean()) / sd_q) if sd_q > 1e-9 else np.zeros(W)
    vbase = vols[max(0, e_i - 20):e_i]
    qvr = (vols[e_i] / float(vbase.mean())
           if vbase.size and vbase.mean() > 0 else 1.0)
    qto = (vols[e_i] * 10000.0 / sh_q) if sh_q else None
    q_rsi = float(np.nan_to_num(rsi_a[e_i], nan=50.0))
    q_vola = float(np.nan_to_num(vol_a[e_i], nan=0.0))
    return qshape, qvr, qto, q_rsi, q_vola, float(r5ev)


def _analog_match(ev, full, ti, k, qf, path_q, topk=None):
    """在事件表中匹配并聚合（纯计算，无 I/O）。

    qf=(qshape,qvr,qto,q_rsi,q_vola,q_r5)，path_q=事件后 k 日实际路径。
    候选限制：事件后第 k 日 +5 日前瞻在面板索引 ti 前已实现（因果）。
    返回统计 dict（n/up1/mean1/mean3/mean5/limit_p/verdict/reason/samples）
    或 None（无有效候选）。"""
    topk = topk or CFG.ANALOG_TOPK
    qshape, qvr, qto, q_rsi, q_vola, q_r5 = qf
    cal, C = ev["cal"], ev["C"]
    ej, es = ev["j"], ev["s"]
    valid = (ej + k + 5 <= ti) & (ev["code"] != full)
    vidx = np.where(valid)[0]
    if vidx.size < 5:
        return None
    d = np.sqrt(((ev["shape"][vidx] - qshape[None, :]) ** 2).sum(axis=1))
    if k > 0:
        ar = np.arange(1, k + 1)
        cpath = (C[es[vidx][:, None], ej[vidx][:, None] + ar[None, :]]
                 / C[es[vidx], ej[vidx]][:, None] - 1.0)
        okp = np.all(np.isfinite(cpath), axis=1)
        dp = np.full(vidx.size, 0.05)
        if okp.any():
            dp[okp] = np.mean(np.abs(cpath[okp] - path_q[None, :]), axis=1)
        d = d + 3.0 * dp
    with np.errstate(invalid="ignore", divide="ignore"):
        dvr = np.abs(np.log((ev["vr"][vidx] + 1e-6) / (qvr + 1e-6)))
        d = d + 0.8 * np.nan_to_num(dvr, nan=0.3)
        if qto is not None:
            dto = np.abs(np.log((ev["to"][vidx] + 1e-9) / (qto + 1e-9)))
            d = d + 0.8 * np.nan_to_num(dto, nan=0.3)
        drsi = np.abs(np.nan_to_num(ev["rsi"][vidx], nan=50.0) - q_rsi) / 100.0
        d = d + 1.5 * drsi
        dvola = np.abs(np.nan_to_num(ev["vola"][vidx], nan=0.0) - q_vola)
        d = d + 4.0 * dvola
        dr5 = np.abs(np.nan_to_num(ev["r5"][vidx], nan=0.0) - q_r5)
        d = d + 1.5 * dr5
    order = np.argsort(d)[:topk]
    sel = vidx[order]
    b_idx = ej[sel] + k
    with np.errstate(invalid="ignore", divide="ignore"):
        bpx = C[es[sel], b_idx]
        f1 = C[es[sel], b_idx + 1] / bpx - 1.0
        f3 = C[es[sel], b_idx + 3] / bpx - 1.0
        f5 = C[es[sel], b_idx + 5] / bpx - 1.0
    okf = np.isfinite(f1) & np.isfinite(f3) & np.isfinite(f5) & (bpx > 0)
    f1f, f3f, f5f = f1[okf], f3[okf], f5[okf]
    n_s = int(f1f.size)
    if n_s == 0:
        return None
    up1 = float((f1f > 0).mean())
    m1, m3, m5 = float(f1f.mean()), float(f3f.mean()), float(f5f.mean())
    lims = np.array([_v4_limit_pct(c) for c in ev["code"][sel][okf]])
    lim_p = float((f1f >= lims - 0.005).mean())
    if up1 >= 0.55 and m1 > 0 and m3 > 0:
        verdict = "BUY"
    elif up1 <= 0.45 and m1 < 0 and m3 < 0:
        verdict = "SELL"
    else:
        verdict = "观察"
    reason = (f"异动相似 次日上行{up1*100:.0f}%(n={n_s}) "
              f"3日{m3*100:+.1f}%")
    samples = []
    for oi in np.where(okf)[0][:5]:
        samples.append({"code": str(ev["code"][sel[oi]]),
                        "date": cal[int(ej[sel[oi]])],
                        "elapsed_date": cal[int(b_idx[oi])],
                        "f1": float(f1[oi]), "f3": float(f3[oi])})
    return {"n": n_s, "up1": up1, "mean1": m1, "mean3": m3, "mean5": m5,
            "limit_p": lim_p, "verdict": verdict, "reason": reason,
            "samples": samples}


def analog_scan(full, rows, mode="稳健", progress=None):
    """目标股异动检测 + 全市场相似历史扫描（因果，只用当日及以前数据）。

    返回 None（numpy缺失/历史过短）或 dict；trigger=False 表示近端无
    「超出自身历史波动范围」事件。"""
    n = len(rows)
    ser = _analog_series(rows)
    if ser is None:
        return None
    closes, vols_q, r1, r5 = ser
    # ① 目标股：近 ANALOG_LOOKBACK 内最近一次因果异动（分位只用事件日以前）
    lo = max(CFG.ANALOG_MIN_HIST, n - CFG.ANALOG_LOOKBACK)
    trigs = _analog_triggers(rows, closes, r1, r5, lo=lo)
    trig = trigs[-1] if trigs else None
    if trig is None:
        return {"trigger": False}
    k = n - 1 - trig["i"]
    base = {"trigger": True, "event_date": trig["date"], "kind": trig["kind"],
            "r1": trig["r1"], "r5": trig["r5"], "th1": trig["th1"],
            "th5": trig["th5"], "elapsed": k, "n": 0,
            "verdict": "观察", "advice": "", "samples": []}
    if progress:
        progress("异动触发：匹配全市场相似历史…")
    ev = _analog_events()
    if not ev or ev.get("empty"):
        base["advice"] = "全市场异动事件表不可用（数据不足）"
        return base
    W = CFG.ANALOG_SHAPE_W
    t_i = trig["i"]
    if t_i < W:
        base["advice"] = "事件日历史过短，无法做形态匹配"
        return base
    # ② 目标事件特征
    lc = np.log(closes[t_i - W:t_i])
    sd_q = float(lc.std())
    qshape = ((lc - lc.mean()) / sd_q) if sd_q > 1e-9 else np.zeros(W)
    vbase = vols_q[max(0, t_i - 20):t_i]
    qvr = (vols_q[t_i] / float(vbase.mean())
           if vbase.size and vbase.mean() > 0 else 1.0)
    sh_q = None
    try:
        with db_conn() as conn:
            row = conn.execute("select shares from et_shares where code=?",
                               (full,)).fetchone()
            sh_q = float(row[0]) if row and row[0] else None
    except Exception:
        sh_q = None
    qto = (vols_q[t_i] * 10000.0 / sh_q) if sh_q else None
    rsi_q, vol_q = _analog_roll_stats(r1, closes)
    q_rsi = float(np.nan_to_num(rsi_q[t_i], nan=50.0))
    q_vola = float(np.nan_to_num(vol_q[t_i], nan=0.0))
    path_q = (closes[t_i + 1:t_i + 1 + k] / closes[t_i] - 1.0
              if k > 0 else np.zeros(0))
    # ③ 候选匹配（因果：ti 限制事件后第 k 日+5 日前瞻已在目标最新bar前实现）
    cal = ev["cal"]
    ti = int(np.searchsorted(cal, str(rows[-1].get("date") or ""),
                             side="right")) - 1
    if ti < 0:
        ti = len(cal) - 1
    qf = (qshape, qvr, qto, q_rsi, q_vola, trig["r5"])
    st = _analog_match(ev, full, ti, k, qf, path_q)
    if not st:
        base["advice"] = "全市场相似样本不足"
        return base
    base["n"] = st["n"]
    if st["n"] < CFG.ANALOG_MIN_SAMPLES:
        base["advice"] = (f"相似样本仅{st['n']}例"
                          f"（<{CFG.ANALOG_MIN_SAMPLES}），不给结论")
        return base
    lp = None
    if (st["verdict"] == "BUY" and mode == "激进"
            and st["limit_p"] >= CFG.ANALOG_LIMIT_P):
        lpc = _limit_pct(full, "", str(rows[-1].get("date") or ""))
        if lpc:
            lp = round(float(closes[-1]) * (1 + lpc / 100.0) + 1e-9, 2)
    if st["verdict"] == "BUY":
        advice = ("相似样本偏多"
                  + (f"；激进可打板（涨停价约{lp:.2f}，样本次日封板率"
                     f"{st['limit_p']*100:.0f}%）" if lp else ""))
    elif st["verdict"] == "SELL":
        advice = "相似样本偏空，回避/减仓"
    else:
        advice = "相似样本分歧，维持观察"
    reason = st["reason"]
    if lp:
        reason += f" 打板{lp:.2f}"
    base.update({"up1": st["up1"], "mean1": st["mean1"],
                 "mean3": st["mean3"], "mean5": st["mean5"],
                 "limit_p": st["limit_p"], "verdict": st["verdict"],
                 "advice": advice, "reason": reason,
                 "limit_price": lp, "samples": st["samples"]})
    return base


def _sig_analog(rows, full=None, mode="稳健", **_kw):
    """异动·全市场相似历史信号（因果；供图表/单股回测/消融池）。

    对每个异动事件日 e，在状态窗口 [e, e+ANALOG_LOOKBACK) 内按
    ANALOG_SIG_STEP 步长全局逐日推进（重叠窗口不重复、时间有序），用
    `_analog_match` 同口径给出方向，仅方向变化时产出信号
    （与 _dedup_signals 同语义）。"""
    ser = _analog_series(rows)
    if ser is None:
        return []
    closes, vols, r1, r5 = ser
    trigs = _analog_triggers(rows, closes, r1, r5, lo=None)
    if not trigs:
        return []
    ev = _analog_events()
    if not ev or ev.get("empty"):
        return []
    n = len(rows)
    W = CFG.ANALOG_SHAPE_W
    full = full or ""
    rsi_a, vol_a = _analog_roll_stats(r1, closes)
    sh_q = _analog_shares(full)
    edays = [tr["i"] for tr in trigs if tr["i"] >= W]
    if not edays:
        return []
    qmap = {e_i: _analog_query(closes, vols, e_i, rsi_a, vol_a, sh_q,
                               r5[e_i]) for e_i in edays}
    # 全局按状态日推进：cur=当前最近事件，超过 LOOKBACK 则状态结束
    ptr, cur = 0, None
    out, last_dir = [], 0
    step = max(1, int(CFG.ANALOG_SIG_STEP))
    for t in range(edays[0], n, step):
        while ptr < len(edays) and edays[ptr] <= t:
            cur = edays[ptr]
            ptr += 1
        if cur is None or t - cur >= CFG.ANALOG_LOOKBACK:
            continue
        k = t - cur
        ti = int(np.searchsorted(
            ev["cal"], str(rows[t].get("date") or ""), side="right")) - 1
        if ti < 0:
            continue
        path_q = (closes[cur + 1:t + 1] / closes[cur] - 1.0
                  if k > 0 else np.zeros(0))
        st = _analog_match(ev, full, ti, k, qmap[cur], path_q)
        if not st or st["n"] < CFG.ANALOG_MIN_SAMPLES:
            continue
        v = st["verdict"]
        if v in ("BUY", "SELL") and v != last_dir:
            out.append((t, rows[t]["date"], v, st["reason"]))
            last_dir = v
    return out


def tier_idx_series(cal, code):
    """指数收盘序列（按面板日历对齐、前向填充）与日收益。"""
    with db_conn() as conn:
        rows = conn.execute("select date,close from daily_bars where code=? "
                            "order by date", (code,)).fetchall()
    m = {d: c for d, c in rows if c}
    cl = np.full(len(cal), np.nan)
    last = np.nan
    for i, d in enumerate(cal):
        v = m.get(d)
        if v:
            last = v
        cl[i] = last
    r = np.full(len(cal), np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        r[1:] = np.where(cl[:-1] > 0, cl[1:] / cl[:-1] - 1.0, np.nan)
    return cl, r


def tier_build_features(cal, C, V):
    """因果特征：20日波动 / 20日均额 / 上市根数 / 60日β（对创业板指）。"""
    NST, NDT = C.shape
    ret1 = np.full_like(C, np.nan)
    ret1[:, 1:] = C[:, 1:] / C[:, :-1] - 1.0
    ret20 = np.full_like(C, np.nan)
    ret20[:, 20:] = C[:, 20:] / C[:, :-20] - 1.0
    x = np.nan_to_num(ret1, nan=0.0)
    v = np.isfinite(ret1).astype(float)
    cx = np.cumsum(np.insert(x, 0, 0, 1), axis=1)
    cv = np.cumsum(np.insert(v, 0, 0, 1), axis=1)
    cxx = np.cumsum(np.insert(x * x, 0, 0, 1), axis=1)
    n20 = cv[:, 20:] - cv[:, :-20]
    s20 = cx[:, 20:] - cx[:, :-20]
    s220 = cxx[:, 20:] - cxx[:, :-20]
    vol20 = np.full_like(C, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        m20 = s20 / np.maximum(n20, 1)
        var = np.where(n20 > 1, s220 / np.maximum(n20, 1) - m20 * m20, np.nan)
        vol20[:, 19:] = np.sqrt(np.maximum(var, 0))
    amt = V * C
    ca = np.cumsum(np.insert(np.nan_to_num(amt), 0, 0, 1), axis=1)
    cva = np.cumsum(np.insert(np.isfinite(amt).astype(float), 0, 0, 1), axis=1)
    amt20 = np.full_like(amt, np.nan)
    amt20[:, 19:] = ((ca[:, 20:] - ca[:, :-20])
                     / np.maximum(cva[:, 20:] - cva[:, :-20], 1))
    barcount = np.cumsum(np.isfinite(C), axis=1)

    def _beta(idx_code):
        # v7.5.78：cumsum 滚动窗向量化（与原逐日循环同口径：窗 60、有效≥48、
        # 方差>1e-12、β=cov/var_y）；原循环对 3 个指数共 ~68s，现 ~2s。
        _, idx_ret = tier_idx_series(cal, idx_code)
        b = np.full_like(C, np.nan)
        if NDT < 60:
            return b
        fin_r = np.isfinite(ret1)
        fin_y = np.isfinite(idx_ret)
        m_all = fin_r & fin_y[None, :]
        xm = np.where(m_all, x, 0.0)
        ym = np.where(fin_y, idx_ret, 0.0)
        ym_b = np.where(m_all, ym[None, :], 0.0)

        def _roll(mat):
            cs = np.cumsum(np.insert(mat, 0, 0.0, axis=1), axis=1,
                           dtype=np.float64)
            return cs[:, 60:] - cs[:, :-60]
        nn = _roll(m_all.astype(np.float64))
        sx = _roll(xm)
        sy = _roll(ym_b)
        sxy = _roll(xm * ym_b)
        syy = _roll(ym_b * ym_b)
        with np.errstate(invalid="ignore", divide="ignore"):
            n_safe = np.maximum(nn, 1.0)
            cov = sxy / n_safe - (sx / n_safe) * (sy / n_safe)
            vr = syy / n_safe - (sy / n_safe) ** 2
            ok = (nn >= 48) & (vr > 1e-12)
            vals = np.where(ok, cov / np.where(vr > 1e-12, vr, 1.0), np.nan)
        b[:, 59:] = vals.astype(np.float32)
        b[:, 59] = np.nan          # 原循环自 t=60 起算（窗 60,..,t-?)，保持口径
        return b

    beta60 = _beta("sz399006")        # 对创业板指（全A 激进档用）
    beta60_sh = _beta("sh000001")     # 对上证（主板激进档用）
    beta60_star = _beta("sh000688")   # 对科创50（历史研究对照，无档位使用）
    return dict(ret20=ret20, vol20=vol20, amt20=amt20, barcount=barcount,
                beta60=beta60, beta60_sh=beta60_sh,
                beta60_star=beta60_star)


def tier_ic_confirm(C):
    """个股历史信号 IC 确认层（v6.2.0 荐股逻辑；结果缓存 `_TIER_CACHE["ic"]`）。

    每只股票滚动计算「动量信号强度 → 未来收益」的历史预测力（Spearman 思路
    用 Pearson 实现，滚动窗口 cumsum 向量化，按行分块控制峰值内存）：
      a_i = C_i/C_{i-5} − 1（近5日收益 = 信号强度）
      b_i = C_{i+5}/C_i − 1（未来5日收益 = 结果）
      窗口 120 日：ic（相关系数）、n（有效样本对数）、t = r·√((n−2)/(1−r²))
    确认掩码 ok[:, t]（T 日决策用 T-1 及以前，防前视）：
      ic(T-1) > 0 且 t(T-1) ≥ 2 且 n(T-1) ≥ 60 且 信号在场
    信号在场 = T-1 日 MA20/60 多头趋势（c>ma20>ma60 且 ma20 上行；
      全A 实证 IC 0.228 最强规则维度）——IC 与指标综合考量、
      窗宽/阈值全取自然数（120/5/60/2）不做寻优，防过拟合。
    返回 dict(ok=bool[NST,NDT], ic=float32[NST,NDT])，ic 供荐股展示。"""
    if _TIER_CACHE.get("ic") is not None:
        return _TIER_CACHE["ic"]
    NST, NDT = C.shape
    W, H, NMIN, TMIN = 120, 5, 60, 2.0
    ok = np.zeros((NST, NDT), bool)
    ic_out = np.full((NST, NDT), np.nan, dtype=np.float32)

    def _roll(x):
        cs = np.cumsum(x, axis=1)
        out = np.full_like(x, np.nan)
        out[:, W:] = cs[:, W:] - cs[:, :-W]
        return out

    CH = 1024                            # 行分块：峰值内存 ~15MB/中间量
    for s in range(0, NST, CH):
        e = min(s + CH, NST)
        Cc = C[s:e]
        a = np.full_like(Cc, np.nan)     # 近5日收益（信号强度）
        a[:, 5:] = Cc[:, 5:] / Cc[:, :-5] - 1.0
        b = np.full_like(Cc, np.nan)     # 未来5日收益（结果）
        b[:, :-H] = Cc[:, H:] / Cc[:, :-H] - 1.0
        v = np.isfinite(a) & np.isfinite(b)
        av = np.where(v, np.nan_to_num(a), 0.0)
        bv = np.where(v, np.nan_to_num(b), 0.0)
        S1, S2 = _roll(av), _roll(av * av)
        S3, S4 = _roll(bv), _roll(bv * bv)
        S5, N = _roll(av * bv), _roll(v.astype(np.float64))
        with np.errstate(invalid="ignore", divide="ignore"):
            r = (S5 - S1 * S3 / N) / np.sqrt(
                np.maximum((S2 - S1 * S1 / N) * (S4 - S3 * S3 / N), 0.0))
            r = np.where((S2 - S1 * S1 / N > 1e-12)
                         & (S4 - S3 * S3 / N > 1e-12) & (N >= NMIN),
                         r, np.nan)
            t = r * np.sqrt((N - 2.0) / np.maximum(1.0 - r * r, 1e-12))
        # 信号在场：MA20/60 多头趋势（c>ma20>ma60 且 ma20 上行）
        def _ma(n):
            cs = np.cumsum(np.insert(np.nan_to_num(Cc, nan=0.0),
                                     0, 0.0, axis=1), axis=1)
            cn = np.cumsum(np.insert(np.isfinite(Cc).astype(float),
                                     0, 0.0, axis=1), axis=1)
            m = np.full_like(Cc, np.nan)
            m[:, n - 1:] = ((cs[:, n:] - cs[:, :-n])
                            / np.maximum(cn[:, n:] - cn[:, :-n], 1.0))
            return m
        ma20, ma60 = _ma(20), _ma(60)
        ma20p = np.full_like(Cc, np.nan)
        ma20p[:, 1:] = ma20[:, :-1]
        ins = ((Cc > ma20) & (ma20 > ma60) & (ma20 > ma20p)
               & np.isfinite(ma20) & np.isfinite(ma60))
        conf = (r > 0) & (t >= TMIN) & (N >= NMIN) & ins
        ok[s:e, 1:] = conf[:, :-1]       # T 日用 T-1 确认
        ic_out[s:e] = r.astype(np.float32)
    out = {"ok": ok, "ic": ic_out}
    _TIER_CACHE["ic"] = out
    return out


def tier_sector_features(feat):
    """板块轮动特征（激进档；结果缓存 `_TIER_CACHE["sec"]`）。

    · sector_ret20[stock, t]：所属行业成分股 20 日收益的等权均值
      （因果，t 日收盘可得）；用于选股评分 rotate 的「板块动量」项；
    · sec_breadth[t]：20 日收益为正的行业占比；用于闸门 rotation
      （主参考板块轮动、大盘权重降低）。
    行业口径来自 stocks.industry（仅个股）；ETF/行业缺失退化为自身 ret20
    （各自视作独立板块），保证 etf / all_etf 口径仍可排序。"""
    if _TIER_CACHE.get("sec") is not None:
        return _TIER_CACHE["sec"]
    codes = tier_load_panel()[0]
    ret20 = feat["ret20"]
    with db_conn() as conn:
        rows = conn.execute("select code, industry from stocks").fetchall()
    meta = {c: (ind or "").strip() for c, ind in rows}
    groups = {}
    for i, c in enumerate(codes):
        if _is_etf(c):
            continue
        ind = meta.get(c, "")
        if ind:
            groups.setdefault(ind, []).append(i)
    sec = np.full_like(ret20, np.nan)
    sec_avgs = []
    for idxs in groups.values():
        sub = ret20[idxs]
        m = np.isfinite(sub)
        cnt = m.sum(axis=0)
        s = np.where(m, sub, 0.0).sum(axis=0)
        avg = np.where(cnt > 0, s / np.maximum(cnt, 1), np.nan)
        sec[idxs] = avg
        sec_avgs.append(avg)
    breadth = np.zeros(ret20.shape[1], np.float32)
    if sec_avgs:
        A = np.vstack(sec_avgs)
        ok = np.isfinite(A)
        n_ok = ok.sum(axis=0)
        n_pos = ((A > 0) & ok).sum(axis=0)
        breadth = np.where(n_ok > 0, n_pos / np.maximum(n_ok, 1),
                           0.0).astype(np.float32)
    miss = ~np.isfinite(sec)
    sec[miss] = ret20[miss]     # ETF/无行业：退化为自身动量
    out = {"sector_ret20": sec, "sec_breadth": breadth}
    _TIER_CACHE["sec"] = out
    log.info("tier sector features %d 个行业", len(groups))
    return out


def _tier_rank01(x):
    m = np.isfinite(x)
    out = np.full(len(x), np.nan)
    n = int(m.sum())
    if n > 5:
        out[m] = x[m].argsort().argsort() / max(1, n - 1)
    return out


def tier_rank_base(codes, universe):
    """横截面排名的**基数池**（v6.1.2）。

    历史口径：个股排名在全A个股池内做，再按口径筛持仓。加入 ETF 后若
    仍按整个面板排名，会污染既有全A/主板数字，故这里显式区分：
      all / main  → 个股池（保持 2026-09 之前口径不变）
      etf         → ETF 池
      all_etf     → 个股 + ETF 合并池
    """
    arr = np.array(codes)
    etf = np.array([_is_etf(c) for c in arr])
    if universe == "etf":
        return etf
    if universe == "all_etf":
        return np.ones(len(arr), bool)
    return ~etf


def tier_make_score(feat, kind, mom_w=None, base=None, sec_w=None):
    """合成打分：
      blend      = 动量20 与 低波20 百分位等权（稳健/均衡两档在用）
      blend_mom  = 偏动量弹性（动量 mom_w、低波 1-mom_w；v6.5.0 起无组合档在用，
                   仅研究对照）
      rotate     = 板块轮动（激进档）：板块 20 日动量排名 sec_w 为主，
                   叠加个股动量/低波基准（1-sec_w）；板块动量见
                   tier_sector_features 的 sector_ret20
      mom        = 纯 20 日动量百分位（历史研究对照）
      beta       = 60日β（对创业板指）
      beta_sh    = 60日β（对上证，主板口径）
      beta_star  = 60日β（对科创50，历史研究对照）
      sm701      = sm701 外接算法 LightGBM 概率（历史落盘预测 +
                   缺失最新日实时复算；v7.3.0 起为待选分数 kind）
    base：横截面排名基数掩码（None=全面板）；见 tier_rank_base。
    注：beta 两口径在主板池已证伪（全期年化为负、回撤 40%+），仅保留作研究对照。"""
    NST, NDT = feat["vol20"].shape
    if kind == "sm701":
        score = sm701_score_matrix()
        if base is not None:
            score = np.where(base[:, None], score, np.nan)
        return score
    if kind == "beta":
        return feat["beta60"]
    if kind == "beta_sh":
        return feat.get("beta60_sh", feat["beta60"])
    if kind == "beta_star":
        return feat.get("beta60_star", feat["beta60"])
    if kind in ("blend", "blend_mom", "mom", "rotate"):
        if kind == "blend_mom":
            mw = 0.7 if mom_w is None else float(mom_w)
        elif kind == "mom":
            mw = 1.0
        elif kind == "rotate":
            mw = 0.7 if mom_w is None else float(mom_w)
        else:
            mw = 0.5
        ret = feat["ret20"]
        vol = feat["vol20"]
        sec = None
        if kind == "rotate":
            sec = tier_sector_features(feat)["sector_ret20"]
        if base is not None and not bool(base.all()):
            b2 = base[:, None]
            ret = np.where(b2, ret, np.nan)
            vol = np.where(b2, vol, np.nan)
            if sec is not None:
                sec = np.where(b2, sec, np.nan)
        r1 = np.zeros_like(feat["vol20"])
        r2 = np.zeros_like(feat["vol20"])
        r3 = np.zeros_like(feat["vol20"]) if sec is not None else None
        for t in range(NDT):
            r1[:, t] = _tier_rank01(ret[:, t])
            r2[:, t] = _tier_rank01(vol[:, t])
            if r3 is not None:
                r3[:, t] = _tier_rank01(sec[:, t])
        base_score = mw * r1 + (1.0 - mw) * (1.0 - r2)
        if r3 is None:
            return base_score
        sw = 0.5 if sec_w is None else float(sec_w)
        return sw * r3 + (1.0 - sw) * base_score
    raise ValueError("未知评分: " + kind)


def tier_make_gate(cal, code, ma_w):
    """指数趋势闸门：第 t 日可持仓 = T-1 收盘 > MA(ma_w)（截至 T-1）。"""
    cl, _ = tier_idx_series(cal, code)
    ma = np.full(len(cal), np.nan)
    ma[ma_w - 1:] = np.convolve(cl, np.ones(ma_w) / ma_w, "valid")
    gate = np.zeros(len(cal), bool)
    with np.errstate(invalid="ignore"):
        gate[1:] = (cl[:-1] > ma[:-1]) & np.isfinite(ma[:-1])
    return gate


# 板块轮动闸门参数（激进档）：大盘均线权重 40%（较旧口径的 100% 大幅
# 降低），板块广度 60%，阈值 0.35 → 大盘在均线上时阀门恒开；大盘走弱时约六成
# 行业 20 日动量为正仍持仓。全期开闸 1010/1636（62%），明显长于旧闸门
# （全A 创业板指 MA60=777、上证 MA20=857），只做板块轮动切换而非空仓避险。
_ROT_MARKET_W = 0.40
_ROT_GATE_TH = 0.35


def tier_make_rotation_gate(cal, code, ma_w, sec_breadth,
                            market_w=_ROT_MARKET_W, th=_ROT_GATE_TH):
    """板块轮动闸门（激进档）：大盘权重降低，主参考板块广度。

    第 t 日闸门 = (1-market_w)×板块广度(T-1) + market_w×大盘均线状态(T-1)
    ≥ th；默认 0.6/0.4、阈值 0.35（见 _ROT_MARKET_W/_ROT_GATE_TH）——
    大盘在均线上恒开、大盘走弱时约六成行业动量为正仍开，
    阀门打开时间更长，只在板块间来回切换而非空仓避险。
    market_w/th 可由 cfg（gate_market_w/gate_th）覆盖，供研究扫参。"""
    mkt = tier_make_gate(cal, code, ma_w).astype(float)
    br = np.zeros(len(cal), float)
    if sec_breadth is not None:
        br[1:] = np.nan_to_num(
            np.asarray(sec_breadth, float)[:-1], nan=0.0)
    score = (1.0 - market_w) * br + market_w * mkt
    return score >= th


def tier_build_gate(cal, cfg, feat=None):
    """按 cfg 构建闸门（gate_mode=rotation → 板块轮动闸门，否则指数均线）。"""
    if not cfg.get("gate"):
        return None
    if cfg.get("gate_mode") == "rotation":
        sec = tier_sector_features(feat).get("sec_breadth") \
            if feat is not None else None
        return tier_make_rotation_gate(
            cal, cfg["gate"], cfg["ma"], sec,
            market_w=float(cfg.get("gate_market_w", _ROT_MARKET_W)),
            th=float(cfg.get("gate_th", _ROT_GATE_TH)))
    return tier_make_gate(cal, cfg["gate"], cfg["ma"])


def _tier_limit_pct(code):
    return 0.20 if (code.startswith("sz30") or code.startswith("sh68")) else 0.10


def tier_sim_phase(codes, cal, C, feat, score, gate, i0, i1, cfg, phase=0,
                   capital=1e6, ic_ok=None):
    """单相位组合模拟：T-1 决策、T 收盘成交、完整费用与整手约束。
    ic_ok：v6.2.0 荐股确认层（tier_ic_confirm 的 ok 掩码）——非 None 时
    调仓候选须先过「历史信号 IC 显著为正 + 指标在场」确认，再按评分取 TopN；
    确认数不足时宁可少持仓/持现金，不降低门槛凑数。
    mdd_guard（v6.4.2 稳健档严控回撤）：cfg.mdd_guard=0.08 表示本相位净值
    从峰值回撤超 8% 即触发熔断——按 T 收盘清仓全部持仓（reason="mdd_guard"，
    含正常费用与滑点；跌停/停牌顺延），清空目标并把峰值重置为熔断后净值
    （重启风险预算，否则现金横盘永远无法恢复、会永久空仓），
    下个调仓日才允许重新建仓。单段回撤被机械地限制在“guard + 单日跳空”量级；
    连续下跌中会多次触发、全期总回撤仍可能超 guard（实测全A稳健 -19.5%→-16.4%），
    但显著小于无熔断；代价是熔断后可能踏空反弹（属预期内的保守行为）。
    其他档不设此键，行为与旧版逐项一致。"""
    NST = C.shape[0]
    top, reb = cfg["top"], cfg["reb"]
    # 换仓缓冲带（hold_buffer）：在位股排名在 top+buffer 内即保留，
    # 只有跌出缓冲带才被替换——v6.3.1 稳健档启用（提高换入门槛、压低换手）。
    buf = int(cfg.get("hold_buffer", 0) or 0)
    mdd_guard = cfg.get("mdd_guard")
    try:
        mdd_guard = float(mdd_guard) if mdd_guard else None
    except (TypeError, ValueError):
        mdd_guard = None
    if mdd_guard is not None and not (0.02 <= mdd_guard <= 0.30):
        mdd_guard = None           # 非法值直接关闭，避免误触发/永不触发
    uni = tier_universe_mask(codes, cfg.get("universe", "all"))
    elig = (np.isfinite(C) & (C > _TIER_MIN_PRICE)
            & (feat["barcount"] >= _TIER_MIN_BARS)
            & (feat["amt20"] >= _TIER_MIN_AMOUNT) & uni[:, None])
    lim = np.array([_tier_limit_pct(c) for c in codes])[:, None]
    r1 = np.full_like(C, np.nan)
    r1[:, 1:] = C[:, 1:] / C[:, :-1] - 1.0
    limit_up = r1 >= lim - 0.005
    limit_dn = r1 <= -(lim - 0.005)
    cash = float(capital)
    shares = np.zeros(NST)
    entry = np.zeros(NST)
    t_in = np.zeros(NST, int)
    last = np.full(NST, np.nan)
    miss = np.zeros(NST, int)
    holding = np.zeros(NST, bool)
    target = set()
    trades = []
    eq, eq_cal = [], []

    def sell_fee(amount):
        return (max(amount * _TIER_COMMISSION, _TIER_MIN_COMMISSION)
                + amount * _TIER_STAMP + amount * _TIER_TRANSFER)

    def close_pos(k, t, px, reason):
        nonlocal cash
        amount = shares[k] * px
        net = amount - sell_fee(amount)
        cash += net
        trades.append({"code": str(codes[k]),
                       "ret": net / (shares[k] * entry[k]) - 1.0,
                       "hold": int(t - t_in[k]), "t_in": int(t_in[k]),
                       "t_out": int(t), "entry_px": float(entry[k]),
                       "exit_px": float(px), "reason": reason})
        holding[k] = False
        shares[k] = 0.0
        target.discard(int(k))

    start = i0 + phase
    for j in range(max(0, start - 40), start + 1):
        f = np.isfinite(C[:, j])
        last[f] = C[f, j]
    peak = float(capital)      # mdd_guard 用：本相位净值峰值（熔断后重置）
    for t in range(start, i1):
        col = C[:, t]
        fin = np.isfinite(col)
        last[fin] = col[fin]
        miss = np.where(holding & ~fin, miss + 1, 0)
        for k in np.nonzero(holding & (miss >= _TIER_STALE_DAYS))[0]:
            close_pos(k, t, last[k] if last[k] > 0 else entry[k], "delist")
        on = bool(gate[t]) if gate is not None else True
        if (t - start) % reb == 0 and t > start:
            d = t - 1
            cand = np.nonzero(elig[:, d])[0]
            s = score[cand, d]
            m = np.isfinite(s)
            cand, s = cand[m], s[m]
            if ic_ok is not None:
                keep = ic_ok[cand, d]
                cand, s = cand[keep], s[keep]
            order = cand[np.argsort(-s, kind="stable")]
            if on and buf > 0:
                rank_of = {int(k): r for r, k in enumerate(order)}
                INF = 1 << 30
                keep = [int(k) for k in np.nonzero(holding)[0]
                        if rank_of.get(int(k), INF) < top + buf]
                keep_set = set(keep)
                room = max(0, top - len(keep))
                add = [int(k) for k in order
                       if int(k) not in keep_set][:room]
                target = keep_set | set(add)
            else:
                target = set(order[:top].tolist()) if on else set()
        for k in np.nonzero(holding)[0]:
            if int(k) in target or not fin[k] or limit_dn[k, t]:
                continue
            close_pos(k, t, col[k] * (1 - _TIER_SLIP),
                      "target" if on else "gate")
        if (t - start) % reb == 0 and t > start and on:
            equity = cash + float(np.nansum(np.where(holding,
                                                     shares * last, 0.0)))
            for k in order:
                if int(holding.sum()) >= top:
                    break
                if holding[k] or not fin[k] or \
                        (limit_up[k, t] and not cfg.get("allow_limit_up")):
                    continue
                px = col[k] * (1 + _TIER_SLIP)
                budget = min(equity / top, cash)
                n_lot = int(budget / (px * _TIER_LOT))
                if n_lot <= 0:
                    continue
                amount = n_lot * _TIER_LOT * px
                fee = max(amount * _TIER_COMMISSION, _TIER_MIN_COMMISSION) \
                    + amount * _TIER_TRANSFER
                if amount + fee > cash:
                    continue
                cash -= amount + fee
                shares[k] = n_lot * _TIER_LOT
                entry[k] = (amount + fee) / shares[k]
                t_in[k] = t
                holding[k] = True
                target.add(int(k))      # 新买入纳入目标，防止次日被旧目标误卖
        eq_v = cash + float(np.nansum(np.where(holding,
                                               shares * last, 0.0)))
        eq.append(eq_v)
        eq_cal.append(cal[t])
        if peak <= 0:
            peak = eq_v if eq_v > 0 else peak
        elif eq_v > peak:
            peak = eq_v
        elif mdd_guard is not None and peak > 0 \
                and (peak - eq_v) / peak > mdd_guard and holding.any():
            # 组合回撤熔断（仅稳健档配置）：清仓→清空目标→重置峰值。
            # 用 last（当日收盘快照，已处理停牌顺延）按收盘价离场，
            # 跌停当日按引擎既有约束顺延（limit_dn 在持仓保留分支已处理，
            # 此处复用同一判定：跌停不卖，留待次日）。
            for k in np.nonzero(holding)[0]:
                if not fin[k] or limit_dn[k, t]:
                    continue
                close_pos(k, t, col[k] * (1 - _TIER_SLIP), "mdd_guard")
            target = set()
            peak = cash + float(np.nansum(np.where(holding,
                                                   shares * last, 0.0)))
    return np.array(eq), eq_cal, trades


def _tier_metrics(eq, dates, trades=None):
    eq = np.asarray(eq, float)
    out = {"total": None, "ann": None, "mdd": None, "sharpe": None,
           "trades": 0, "winrate": None, "pf": None, "days": len(eq)}
    if len(eq) < 2 or eq[0] <= 0:
        return out
    import datetime as _d
    out["total"] = float(eq[-1] / eq[0] - 1.0)
    years = max((_d.date.fromisoformat(dates[-1])
                 - _d.date.fromisoformat(dates[0])).days / 365.25, 0.05)
    mult = eq[-1] / eq[0]
    out["ann"] = float(mult ** (1 / years) - 1.0) if mult > 0 else -1.0
    peak = np.maximum.accumulate(eq)
    out["mdd"] = float((eq / peak - 1.0).min())
    dr = np.diff(eq) / eq[:-1]
    sd = float(dr.std())
    out["sharpe"] = float(dr.mean() / sd * math.sqrt(252.0)) \
        if sd > 1e-12 else None
    if trades:
        rr = np.array([t["ret"] for t in trades])
        out["trades"] = len(rr)
        out["winrate"] = float((rr > 0).mean())
        gp = rr[rr > 0].sum()
        gl = -rr[rr <= 0].sum()
        out["pf"] = float(gp / gl) if gl > 1e-9 else None
    return out


def tier_eval(segment="full", tiers=None, phases=None, progress=None,
              overrides=None, universe="all", ic_filter=False, capital=None):
    """组合档回测（相位平均主口径；稳定三档）。
    overrides 可覆盖 cfg（研究用）。
    universe: all=全A / main=沪深主板。返回 {tier: metrics}。
    v6.2.0：ic_filter=True 启用荐股确认层（tier_ic_confirm：历史信号 IC 显著
    为正 + 指标在场，候选不足时宁缺毋滥）；capital 覆盖本金（10 万组合荐股
    回测用，整手约束随本金变化），None=默认 100 万口径不变。
    v6.3.1：确认层可由档位 cfg 的 ic_filter 开启（稳健档默认开启），
    全局 ic_filter=True 仍对全部档生效；v7.3.0 起 test 档已删除（sm701 概率分数 kind 保留供显式 overrides 研究）。"""
    codes, cal, C, V = tier_load_panel()
    if progress:
        progress("组合引擎：构建特征 ...")
    key = "feat"
    if _TIER_CACHE.get(key) is None:
        _TIER_CACHE[key] = tier_build_features(cal, C, V)
    feat = _TIER_CACHE[key]
    segs = tier_segments(cal)
    if segment in ("2022", "2023", "2024", "2025", "2026"):
        a = f"{segment}-01-01" if segment != "2022" else "2022-09-01"
        b = f"{segment}-12-31" if segment != "2026" else cal[-1]
    elif segment in segs:
        a, b = segs[segment]
    else:
        raise ValueError("未知区间: " + segment)
    i0 = int(np.searchsorted(cal, a))
    i1 = int(np.searchsorted(cal, b, side="right"))
    cap = float(capital) if capital else 1e6
    base = TIER_UNIVERSES.get(universe, TIER_CFG)
    tiers = (tier_default_names(universe) if not tiers else
             [t for t in tiers if t in base])
    # v6.3.1：IC 确认层支持档位级配置（cfg.ic_filter），
    # 全局 ic_filter=True（荐股10万回测）仍对全部档生效。
    cfgs = {}
    for tier in tiers:
        cfg = tier_cfg(tier, universe)
        if overrides:
            cfg.update(overrides)
        cfgs[tier] = cfg
    need_ic = bool(ic_filter) or any(c.get("ic_filter") for c in cfgs.values())
    ic_ok_all = tier_ic_confirm(C)["ok"] if need_ic else None
    out = {}
    for tier in tiers:
        cfg = cfgs[tier]
        ic_ok = ic_ok_all if (ic_filter or cfg.get("ic_filter")) else None
        _base = tier_rank_base(codes, universe)
        score = tier_make_score(feat, cfg["score"], cfg.get("mom_w"),
                                base=_base, sec_w=cfg.get("sec_w"))
        tier_i0 = i0
        if cfg.get("score_start_from_data"):
            ok_cols = np.flatnonzero(np.isfinite(score).any(axis=0))
            if len(ok_cols):
                tier_i0 = max(tier_i0, int(ok_cols[0]))
            else:
                continue
        gate = tier_build_gate(cal, cfg, feat)
        n_ph = min(phases or cfg["reb"], cfg["reb"])
        norms, dates, all_trades = [], None, []
        for p in range(n_ph):
            eq, ec, tr = tier_sim_phase(codes, cal, C, feat, score, gate,
                                        tier_i0, i1, cfg, phase=p, capital=cap,
                                        ic_ok=ic_ok)
            j0 = cfg["reb"] - 1 - p
            if j0 >= len(eq) or eq[j0] <= 0:
                continue
            norms.append(eq[j0:] / eq[j0])
            dates = ec[j0:]
            all_trades.extend(tr)
            if progress and p == 0:
                progress(f"[{tier}] {ec[j0]} ~ {ec[-1]} 相位计算中 ...")
        if not norms:
            continue
        L = min(len(e) for e in norms)
        E = np.mean([e[:L] for e in norms], axis=0) * cap
        dates = dates[:L]
        m = _tier_metrics(E, dates, all_trades)
        anns = [_tier_metrics(e[:L], dates)["ann"] for e in norms]
        m["phase_ann_min"] = min(anns)
        m["phase_ann_max"] = max(anns)
        m["phase_anns"] = [float(x) for x in anns]   # 箱线图/版本对比用
        # 相位平均净值曲线（降采样≤600点，网页/绘图用；首值=1）
        cd, cv = _sample_series(dates, E)
        m["curve_dates"], m["curve"] = cd, cv
        bench_code = (TIER_BENCH.get((universe, tier))
                      or TIER_BENCH[("all", tier)])
        # 多基准对照（v6.1.1）：主基准 + 其余指数，避免单一强基准让超额恒负
        extra = [c for c in ("sh000001", "sz399006", "sh000688")
                 if c != bench_code]
        benches = {}
        bseries = {}
        for code in [bench_code] + extra:
            try:
                bcl, _ = tier_idx_series(cal, code)
                bmap = {d: v for d, v in zip(cal, bcl)}
                bseg = np.array([bmap.get(d, np.nan) for d in dates], float)
                bseries[code] = bseg
                benches[code] = _tier_metrics(bseg, dates)
            except Exception:
                continue
        bm = benches.get(bench_code)
        m["benchmark"] = bench_code
        m["bench"] = bm
        m["benches"] = benches
        if bench_code in bseries:
            bd, bv = _sample_series(dates, bseries[bench_code])
            m["bench_curve_dates"], m["bench_curve"] = bd, bv
        m["excess_total"] = (m["total"] - bm["total"]) \
            if bm and bm["total"] is not None else None
        m["range"] = [dates[0], dates[-1]]
        out[tier] = m
    return out


def _sample_returns(rr, cap=1500):
    """箱线图用收益分布：超过 cap 时等步长抽样后升序返回（保留两端尾部）。"""
    a = np.sort(np.asarray(rr, float))
    if len(a) > cap:
        a = a[np.linspace(0, len(a) - 1, cap).astype(int)]
    return [float(round(x, 6)) for x in a]


def _sample_series(dates, arr, cap=600):
    """曲线降采样（保留首尾），净值归一化到首值=1；返回 (dates, values)。
    供报告/网页画收益曲线（控制 JSON 体积）。"""
    a = np.asarray(arr, float)
    n = len(a)
    if n == 0:
        return [], []
    idx = (np.linspace(0, n - 1, cap).astype(int) if n > cap
           else np.arange(n))
    base = a[0] if a[0] else 1.0
    ds = [dates[i] for i in idx] if dates is not None else []
    return ds, [float(round(a[i] / base, 6)) for i in idx]


def tier_picks_stats(segment="full", tiers=None, phases=None, progress=None,
                     overrides=None, universe="all"):
    """荐股收益回测：把各档策略的每一次「推荐→平仓」当一笔交易统计。

    与 tier_eval 同引擎（相位平均），区别是输出逐笔荐股口径：
    推荐次数/平均收益/胜率/盈亏比/持有期/右尾占比/退出原因分布。
    v6.3.1：档位 cfg.ic_filter=True（稳健档）时同样过 IC 确认层。
"""
    codes, cal, C, V = tier_load_panel()
    if _TIER_CACHE.get("feat") is None:
        _TIER_CACHE["feat"] = tier_build_features(cal, C, V)
    feat = _TIER_CACHE["feat"]
    segs = tier_segments(cal)
    if segment in ("2022", "2023", "2024", "2025", "2026"):
        a = f"{segment}-01-01" if segment != "2022" else "2022-09-01"
        b = f"{segment}-12-31" if segment != "2026" else cal[-1]
    elif segment in segs:
        a, b = segs[segment]
    else:
        raise ValueError("未知区间: " + segment)
    i0 = int(np.searchsorted(cal, a))
    i1 = int(np.searchsorted(cal, b, side="right"))
    base = TIER_UNIVERSES.get(universe, TIER_CFG)
    tiers = (tier_default_names(universe) if not tiers else
             [t for t in tiers if t in base])
    # v6.3.1：与 tier_eval 同口径——档位 cfg.ic_filter 开启时逐笔荐股也过确认层
    cfgs = {}
    for tier in tiers:
        cfg = tier_cfg(tier, universe)
        if overrides:
            cfg.update(overrides)
        cfgs[tier] = cfg
    need_ic = any(c.get("ic_filter") for c in cfgs.values())
    ic_ok_all = tier_ic_confirm(C)["ok"] if need_ic else None
    out = {}
    for tier in tiers:
        cfg = cfgs[tier]
        ic_ok = ic_ok_all if cfg.get("ic_filter") else None
        _base = tier_rank_base(codes, universe)
        score = tier_make_score(feat, cfg["score"], cfg.get("mom_w"),
                                base=_base, sec_w=cfg.get("sec_w"))
        tier_i0 = i0
        if cfg.get("score_start_from_data"):
            ok_cols = np.flatnonzero(np.isfinite(score).any(axis=0))
            if len(ok_cols):
                tier_i0 = max(tier_i0, int(ok_cols[0]))
            else:
                continue
        gate = tier_build_gate(cal, cfg, feat)
        n_ph = min(phases or cfg["reb"], cfg["reb"])
        trades = []
        for p in range(n_ph):
            _, _, tr = tier_sim_phase(codes, cal, C, feat, score, gate,
                                      tier_i0, i1, cfg, phase=p, capital=1e6,
                                      ic_ok=ic_ok)
            trades.extend(tr)
            if progress and p == 0:
                progress(f"[{tier}] 荐股回测 {cal[tier_i0 + p]} ~ "
                         f"{cal[i1 - 1]} ...")
        if not trades:
            out[tier] = {"n": 0, "range": [cal[tier_i0], cal[i1 - 1]]}
            continue
        rr = np.array([t["ret"] for t in trades], float)
        holds = np.array([t["hold"] for t in trades], float)
        wins = rr[rr > 0]
        losses = rr[rr <= 0]
        reasons = {}
        for t in trades:
            reasons[t.get("reason", "?")] = reasons.get(t.get("reason", "?"), 0) + 1
        out[tier] = {
            "n": len(rr), "range": [cal[tier_i0], cal[i1 - 1]],
            "avg_ret": float(rr.mean()), "med_ret": float(np.median(rr)),
            "winrate": float((rr > 0).mean()),
            "avg_win": float(wins.mean()) if len(wins) else None,
            "avg_loss": float(losses.mean()) if len(losses) else None,
            "payoff": float(wins.mean() / abs(losses.mean()))
            if len(wins) and len(losses) else None,
            "pf": float(wins.sum() / -losses.sum())
            if len(losses) and losses.sum() < 0 else None,
            "avg_hold": float(holds.mean()), "med_hold": float(np.median(holds)),
            "best": float(rr.max()), "worst": float(rr.min()),
            "tail20": float((rr > 0.20).mean()),
            "tail50": float((rr > 0.50).mean()),
            "by_reason": reasons,
            "rets": _sample_returns(rr),      # 逐笔收益分布（箱线图/对比用）
        }
    return out


def tier_picks_report_text(segment="full", tiers=None, capital=0.0,
                           universe="all", overrides=None):
    """GUI/CLI 共用：按风险偏好的荐股收益回测文本表。"""
    st = tier_picks_stats(segment=segment, tiers=tiers, overrides=overrides,
                          universe=universe)
    uni_name = UNIVERSE_NAME.get(universe, universe)
    lines = [f"v6.1.2 荐股收益回测 · {segment} · {uni_name} · "
             f"按风险偏好（逐笔口径）",
             "口径：T-1 打分 → T 日收盘买入 → 调仓/闸门/退市平仓；"
             "含滑点/佣金/印花税/整手；每档分 reb 个相位并行，"
             "笔数为全部相位交易合计、单笔等权",
             ""]
    hdr = (f"{'档位':<5}{'推荐笔数':>8}{'平均收益':>9}{'中位':>8}"
           f"{'胜率':>7}{'盈亏比':>8}{'PF':>6}{'均持有':>7}"
           f"{'最好':>8}{'最差':>8}{'>20%':>7}{'>50%':>7}")
    lines.append(hdr)
    for tier, s in st.items():
        if not s.get("n"):
            lines.append(f"{tier:<5}{'0（闸门长期关闭/无信号）':>40}")
            continue
        lines.append(
            f"{tier:<5}{s['n']:>8}{s['avg_ret']*100:>+8.2f}%"
            f"{s['med_ret']*100:>+7.2f}%{s['winrate']*100:>6.1f}%"
            f"{(s['payoff'] or 0):>8.2f}{(s['pf'] or 0):>6.2f}"
            f"{s['avg_hold']:>7.1f}{s['best']*100:>+7.1f}%"
            f"{s['worst']*100:>+7.1f}%{s['tail20']*100:>6.1f}%"
            f"{s['tail50']*100:>6.1f}%")
    lines.append("")
    for tier, s in st.items():
        if s.get("n"):
            r = s["by_reason"]
            lines.append(f"[{tier}] 退出原因: 调仓 {r.get('target', 0)} / "
                         f"闸门 {r.get('gate', 0)} / 退市 {r.get('delist', 0)}"
                         f"    区间 {s['range'][0]} ~ {s['range'][1]}")
    lines.append("")
    lines.append("组合收益（等权跟买）见 `backtests/backtest_tiers.py --segment " +
                 segment + "`；注：历史统计研究，不构成投资建议。")
    return "\n".join(lines)


def tier_latest_picks(capital=100000.0, min_active=300, tiers=None,
                      universe="all", apply_perms=True, ic_filter=False,
                      top_n=None):
    """生产端：按最新可用交易日给出目标持仓（含闸门状态/板块权限过滤）。
    universe: all=全A / main=沪深主板。apply_perms 开启时套用设置里的荐股权限。
    v6.2.0：ic_filter=True 启用荐股确认层——候选须过 tier_ic_confirm 的
    「历史信号 IC 显著为正 + 指标在场」确认（T-1 口径），确认不足宁缺毋滥；
    top_n 覆盖档位 top（荐股页 IC 确认后综合分 Top10）；picks 增加 ic 字段
    （该股 T-1 信号 IC，仅供展示）。资金按 top 均分（10 万 = 10 只 × 约1万，
    组合口径而非每只 10 万）。
    v6.2.4：生产端默认剔除亏损股——动态 PE≤0 的候选不入选（PE 缺失不过滤；
    设置 ini [picks] exclude_loss=0 可关）；picks 增加 pe/turnover 字段。
    v6.3.1：档位 cfg.ic_filter=True（稳健档）时即使调用方未开 ic_filter
    也强制过确认层（档位定义内的严格指标要求）。
    v7.3.0：source=sm701 的显式档位仍可从 sm701 副本补全名称/行业/PE。"""
    codes, cal, C, V = tier_load_panel()
    if _TIER_CACHE.get("feat") is None:
        _TIER_CACHE["feat"] = tier_build_features(cal, C, V)
    feat = _TIER_CACHE["feat"]
    NST, NDT = C.shape
    # 最后一个「足够多股票有数据」的交易日作为信号日
    elig_n = (np.isfinite(C) & (C > _TIER_MIN_PRICE)
              & (feat["barcount"] >= _TIER_MIN_BARS)
              & (feat["amt20"] >= _TIER_MIN_AMOUNT)).sum(axis=0)
    good = np.nonzero(elig_n >= min_active)[0]
    if not len(good):
        raise RuntimeError("没有可用交易日")
    d = int(good[-1])
    signal_date = cal[d]
    with db_conn() as conn:
        info = {c: (n or c, ind or "", pe, tu)
                for c, n, ind, pe, tu in
                conn.execute("select code,name,industry,pe,turnover "
                             "from stocks")}
    base = TIER_UNIVERSES.get(universe, TIER_CFG)
    tiers_sel = [t for t in (tiers or tier_default_names(universe))
                 if t in base]
    if any(tier_cfg(t, universe).get("source") == "sm701"
           for t in tiers_sel):
        try:
            for code, val in _sm701_stock_info().items():
                info.setdefault(code, val)
        except Exception:
            log.exception("读取 sm701 股票元数据失败")
    names = {c: v[0] for c, v in info.items()}
    risky = np.array([("ST" in names.get(c, "").upper()
                       or "退" in names.get(c, "")) for c in codes])
    need_ic = bool(ic_filter) or any(
        tier_cfg(t, universe).get("ic_filter") for t in tiers_sel)
    icp = tier_ic_confirm(C) if need_ic else None
    out = {"signal_date": signal_date, "capital": capital,
           "universe": universe, "tiers": {}}
    for tier in tiers_sel:
        cfg = dict(tier_cfg(tier, universe))
        if top_n:
            cfg["top"] = int(top_n)
        gate = tier_build_gate(cal, cfg, feat)
        on = bool(gate[d]) if gate is not None else True
        _base = tier_rank_base(codes, universe)
        score = tier_make_score(feat, cfg["score"], cfg.get("mom_w"),
                                base=_base, sec_w=cfg.get("sec_w"))
        m = tier_universe_mask(codes, cfg.get("universe", "all"))
        if apply_perms:
            m = m & np.array([pick_allowed(c, info.get(c, ("", ""))[1])
                              for c in codes])
        ok = (np.isfinite(C[:, d]) & (C[:, d] > _TIER_MIN_PRICE)
              & (feat["barcount"][:, d] >= _TIER_MIN_BARS)
              & (feat["amt20"][:, d] >= _TIER_MIN_AMOUNT) & m
              & np.isfinite(score[:, d]) & ~risky)
        if icp is not None and (ic_filter or cfg.get("ic_filter")):
            ok = ok & icp["ok"][:, d]
        if picks_exclude_loss():
            # v6.2.4：动态 PE≤0（亏损）剔除；PE 缺失（NaN）视为未知不过滤
            _pe = np.array([(info.get(c) or (None, None, None, None))[2]
                            for c in codes], float)
            ok = ok & (~np.isfinite(_pe) | (_pe > 0))
        cand = np.nonzero(ok)[0]
        order = cand[np.argsort(-score[cand, d], kind="stable")]
        r1d = np.full(NST, np.nan)
        if d > 0:
            with np.errstate(invalid="ignore", divide="ignore"):
                r1d = np.where(C[:, d - 1] > 0, C[:, d] / C[:, d - 1] - 1.0,
                               np.nan)
        limd = np.array([_tier_limit_pct(c) for c in codes])
        up_d = np.isfinite(r1d) & (r1d >= limd - 0.005)
        picks = []
        per = capital / cfg["top"] if on else 0.0
        for k in order:
            if len(picks) >= cfg["top"]:
                break
            px = float(C[k, d])
            lots = int(per / (px * 100)) if per > 0 and px > 0 else 0
            v20 = float(feat["vol20"][k, d]) \
                if np.isfinite(feat["vol20"][k, d]) else None
            bkey = "beta60_sh" if cfg["score"] == "beta_sh" else "beta60"
            # 参考止损（仅提示，回测未用）：2×20日波动；
            # 激进档（板块轮动）风险偏好最高，提示止损放宽到 3×20日波动。
            stop_ref = None
            if v20:
                _k_stop = float(cfg.get(
                    "stop_k", 3.0 if tier == "激进" else 2.0))
                stop_ref = px * (1 - _k_stop * v20)
            _inf = info.get(codes[k]) or ("", "", None, None)
            picks.append({
                "code": str(codes[k]), "name": names.get(codes[k], ""),
                "industry": _inf[1],
                "pe": _inf[2], "turnover": _inf[3],
                "price": px, "score": float(score[k, d]),
                "ic": (float(icp["ic"][k, d])
                       if icp is not None
                       and np.isfinite(icp["ic"][k, d]) else None),
                "vol20": v20,
                "stop_ref": stop_ref,
                "beta60": float(feat[bkey][k, d])
                if np.isfinite(feat[bkey][k, d]) else None,
                "lots": lots, "cost": lots * 100 * px,
                "day_ret": float(r1d[k]) if np.isfinite(r1d[k]) else None,
                "limit_up": bool(up_d[k]),
            })
        out["tiers"][tier] = {"gate_on": on, "cfg": cfg, "picks": picks,
                              "allow_limit_up": bool(cfg.get("allow_limit_up")),
                              "source": cfg.get("source") or ""}
        if on and picks and picks[0]["cost"] > 0:
            total = sum(p["cost"] for p in picks)
            out["tiers"][tier]["suggested_cost"] = total
    return out


def tier_report_text(capital=100000.0, tiers=None, universe="all"):
    """GUI/CLI 共用：最新目标持仓 + 闸门状态的文本报告。"""
    p = tier_latest_picks(capital=capital, tiers=tiers, universe=universe)
    uni_name = UNIVERSE_NAME.get(universe, universe)
    lines = [f"v6.4.0 组合档位 · {uni_name} · 信号日 {p['signal_date']} · "
             f"建议资金 {capital:,.0f}",
             "口径：T-1 信号 → 下一交易日收盘成交；整手/费用/涨跌停/退市已计入",
             "荐股权限（设置内配置，空=全部）：已按板块/行业过滤",
             ""]
    for tier, d in p["tiers"].items():
        cfg = d["cfg"]
        flag = "在场" if d["gate_on"] else "空仓（闸门关闭→持现金）"
        allow_up = d.get("allow_limit_up")
        lines.append(f"【{tier}】{cfg['score']} · top{cfg['top']} · "
                     f"{cfg['reb']}日调仓 · {tier_gate_label(cfg)}"
                     + (" · 允许打板" if allow_up else "")
                     + f" → {flag}")
        if d.get("source") == "sm701":
            status = sm701_status()
            src = status.get("db") or "主库回退"
            lines.append(
                f"  数据源：{status.get('series', 'sm70x')} {status.get('dir', '-')}"
                f"（库 {src}，日K至 {status.get('live_db_date') or status.get('db_date', '-')}；"
                f"{'可用' if status.get('ok') else status.get('error', '不可用')}）")
            if not status.get("pred_ok"):
                lines.append("  提示：历史预测文件缺失，sm701 分数为实时全量复算"
                             "（首次较慢，之后按数据指纹缓存）。")
            lines.append(
                "  注意：sm701 信号为「次日开盘买→收盘卖」的日频截面 alpha"
                "（A股 T+1 无法当日卖出）；本工具 T 收盘集合口径回测显著为负"
                "（2024-01~2026-09 年化约 -69%）；仅供研究观察。")
        if not d["gate_on"]:
            lines.append("")
            continue
        lines.append(f"  {'代码':<9}{'名称':<10}{'现价':>8}{'手数':>6}"
                     f"{'金额':>10}{'分数':>8}{'20日波动':>9}{'β60':>7}"
                     f"{'参考止损':>9}")
        for x in d["picks"]:
            nm = x["name"][:8] + ("[涨停]" if x.get("limit_up") else "")
            lines.append(
                f"  {x['code']:<9}{nm:<10}{x['price']:>8.2f}"
                f"{x['lots']:>6}{x['cost']:>10.0f}{x['score']:>8.3f}"
                f"{(x['vol20']*100 if x['vol20'] is not None else 0):>8.1f}%"
                f"{(x['beta60'] if x['beta60'] is not None else 0):>7.2f}"
                f"{(x['stop_ref'] if x['stop_ref'] else 0):>9.2f}")
        if d.get("suggested_cost"):
            lines.append(f"  合计约 {d['suggested_cost']:,.0f} 元"
                         f"（{d['suggested_cost']/capital*100:.0f}% 仓位，"
                         f"买不起的票自动跳过）")
        if allow_up:
            lines.append("  打板提示：本档解除「涨停不买」——次日若封涨停，"
                         "回测口径按涨停价成交；名后标 [涨停] = 信号日已封板，"
                         "追板风险自负。")
        _k_stop = float(cfg.get("stop_k", 3.0 if tier == "激进" else 2.0))
        lines.append(f"  出局规则（回测同口径）：跌出 Top{cfg['top']} / "
                     + ("闸门关闭 / " if cfg.get("gate") else "")
                     + f"退市；预计持有 ~{cfg['reb']} 个交易日；"
                     f"参考止损=现价−{_k_stop:.0f}×20日波动"
                     f"（仅风险提示，回测未用）")
        lines.append("")
    lines.append("注：历史统计研究，不构成投资建议。")
    return "\n".join(lines)




# ================= AI 客户端（OpenAI 兼容：DeepSeek/智谱/opencode 等） =================

AI_SYSTEM_PROMPT = (
    "你是专业A股短线分析师。必须给出明确、果断的结论：直接说买/卖/观望"
    "（或加仓/持有/减仓），给出唯一首选方向、具体价位区间与建议仓位；"
    "禁止模棱两可、禁止罗列所有可能性。结论先行，再用不超过3条核心依据支撑，"
    "最后一行给风险提示。回答简洁，不写套话。")

# 画线硬性要求（v7.4.6）：Kimi 等模型常忽略正文末尾的 schema，放到 system
# 提示里可显著提高遵从率；工具模式优先调用 draw_lines，无工具再输出文本块。
AI_DRAW_SYSTEM_HINT = (
    "\n【画线硬性要求】只要回答涉及行情/买卖点/支撑压力，最终回答前必须完成"
    "画线：工具列表中存在 draw_lines 时必须调用它（至少1条水平价位 + 1条"
    "斜线/趋势线）；没有工具能力时，在正文末尾输出 ```ai-lines JSON 代码块。"
    "日期用 YYYY-MM-DD，价位用数字；不要只在正文描述而不提交画线。")

# 对冲提醒（v7.5.67）：分析涉及持仓风险/下跌保护、或用户问到与本股
# 相关的其他股票/板块/ETF 时，顺带提醒组合层面系统性风险的对冲工具
# 与代价（口径同知识库 knowledge/18_hedging.md，源自 Hull 等）。
AI_HEDGE_HINT = (
    "\n【对冲提醒】当回答涉及持仓风险、下跌保护、或用户问到与本股"
    "相关的其他股票/板块/ETF 时，除个股结论外必须顺带提醒对冲："
    "①大盘系统性风险可用股指期货（IF/IC/IM，按 β×市值÷合约价值"
    "定手数）或 ETF 期权保护性认沽对冲，并提示基差贴水与展期成本；"
    "②同板块龙头/板块 ETF 配对做多空对冲属交叉对冲，须先看回归 β"
    "与相关性 R²，相关性低时对冲效果差、不要当保险卖；③对冲是付费"
    "保险（放弃部分上涨收益、权利金/展期/保证金占用），提醒按敞口"
    "核对比例、勿超量对冲。需要细节时调用 search_knowledge 检索"
    "「对冲 套期保值 基差」引用知识库口径。")

# 形态参考图提示（v7.5.69 图片 RAG）：带图时问题涉及经典形态，可
# 调用 search_pattern_images 检索要点；参考图已随本轮图片附上时
# 直接对照判读（颈线/突破/量能确认），禁止仅凭名称臆断形态成立。
AI_PATTERN_HINT = (
    "\n【形态参考图】用户问题涉及经典形态（头肩/双重或三重顶底/三角形/"
    "旗形三角旗/楔形/矩形/圆弧/V形/扩散等）时，先调用 "
    "search_pattern_images 获取判读要点；本轮已附经典形态参考图时，"
    "直接对照当前K线图逐项核对（颈线位置、突破确认、量能配合、"
    "目标位量度），形态不成立要直说，不要仅凭名称臆断。")

# 风险偏好 → AI 行为约束（v6.1.7 热修②）。
# 档次排序：保守 < 稳健 < 激进（v6.2.3 起三档）。
# 目的：AI 结论必须随所选风险偏好变化，不再一律"等趋势企稳再观望"。
RISK_AI_GUIDE = {
    "保守": "风险偏好=保守（最低档）：重确认、轻仓位；等待趋势企稳／突破确认"
            "或回踩支撑再介入，宁可错过不可做错，严格控制回撤，仓位建议 ≤2 成。",
    "稳健": "风险偏好=稳健：只做高胜率、严控回撤；长期持有低换手（20日调仓+"
            "缓冲带20），兼顾趋势与风险，可接受回踩确认，"
            "但必须给出可执行的买点/卖点/止损，仓位建议 2~4 成，不要只给『观望』。"
            "选股须过历史信号 IC 确认+趋势在场（宁缺毋滥），组合回撤超 8% 熔断空仓，"
            "单笔走 ATR 止损与早止盈（+1.5%启动、回落5%即走）。",
    "均衡": "风险偏好=均衡（中期持有）：老稳健口径——动量+低波 Top10、"
            "IC 确认+趋势在场（宁缺毋滥）、换仓缓冲带10、组合回撤超 8% 熔断空仓，"
            "10日调仓、上证MA20闸门；仓位建议 3~5 成，给出可执行买卖点与止损。",
    "激进": "风险偏好=激进（最高档，进攻优先）：以板块轮动为进攻主线——只做"
            "强势板块中的强势股，不因大盘走弱轻易空仓；趋势启动/放量突破即可"
            "给出买入或加仓，接受大波动与大幅回撤、仓位可更集中（4~8 成）。"
            "强势突破/加速/涨停附近可直接给出买入或打板（涨停价）建议；"
            "禁止用『等待趋势企稳/等待确认/观望』搪塞，必须给出明确的进攻性"
            "动作与具体价位。",
    "sm701": "风险偏好=sm701 外接算法直出档（多市场）：买卖点不做策略消融，直接来自"
             " sm701 模型概率（≥0.55 买入 / <0.50 卖出，滞回）。请围绕模型概率"
             "与趋势给结论，仍须给出可执行价位/仓位，不要用『观望』搪塞。",
    "auto": "风险偏好=auto（v7.3.1）：按大盘 BOLL 带内位置三等分动态解析为"
            " 保守/稳健/激进（下1/3→保守、中1/3→稳健、上1/3→激进）。请依据解析后的"
            "档位行为约束给结论，并在结论中注明当前档位与解析依据。",
    "外部策略": "外部策略模式（股票策略工坊）：买卖点来自用户导入的策略规则，"
                "不适用风险偏好；退出按设置→外部策略中的止损/止盈/最长持有执行。"
                "请围绕该策略规则与显式风控参数给结论，不要套用内置三档偏好。",
}


def ai_risk_guide(mode=""):
    """按风险偏好返回 AI 行为约束（未知/空回退稳健）。"""
    return RISK_AI_GUIDE.get(mode or CFG.RISK_MODE,
                             RISK_AI_GUIDE["稳健"])


def ai_risk_mode(res=None):
    """AI 行为约束口径：外部策略/模型直出等特殊档优先，其余用**设置里**
    的风险偏好（`CFG.RISK_MODE`）。策略缓存档位（`res["risk_mode"]`）是
    该股消融时选中的回测档，可能和当前设置不同，不能覆盖用户设置。"""
    rm = ((res or {}).get("risk_mode") or "").strip()
    if rm in ("外部策略", "sm701"):
        return rm
    prefer = CFG.RISK_MODE
    if prefer == "auto":
        # v7.3.1 auto：解析成保守/稳健/激进取对应行为约束
        try:
            prefer = auto_boll_zone()["mode"]
        except Exception:
            prefer = "稳健"
    return prefer if prefer in RISK_AI_GUIDE else "稳健"


_AI_DATE_CTX = {"s": "", "ts": 0.0}


def ai_date_context():
    """给 AI 的显式日期锚（修复"agent 读取的日期不对"）。

    此前系统提示词与工具模式首轮上下文都不含任何"今天"，模型只能凭快照
    时间或自身先验猜日期，跨日/休市/快照缺日期时必然错位。这里统一注入：
    北京时间当前日期 + 库内最新已完成交易日，并强调以真实 bar 日期为准。
    结果缓存 60s，避免每轮对话重复查库（last_completed_td 会读指数日K）。"""
    now = time.time()
    if _AI_DATE_CTX["s"] and now - _AI_DATE_CTX["ts"] < 60:
        return _AI_DATE_CTX["s"]
    try:
        bj = (datetime.datetime.now(datetime.timezone.utc)
              + datetime.timedelta(hours=8))
        now_s = bj.strftime("%Y-%m-%d %H:%M")
        wk = "一二三四五六日"[bj.weekday()]
    except Exception:
        now_s, wk = time.strftime("%Y-%m-%d %H:%M"), ""
    try:
        td = last_completed_td()
    except Exception:
        td = ""
    parts = [f"【日期锚】当前北京时间 {now_s}" + (f"（周{wk}）" if wk else "") + "。"]
    if td:
        parts.append(f"最新已完成交易日（库内指数日K锚）：{td}。")
    parts.append("行情/K线/画线日期一律以工具返回的真实 bar 日期为准；日历今天"
                 "不一定是交易日（周末/节假日休市），不要把今天臆测为最新交易日，"
                 "也不要把上一交易日的数据当成今日。")
    s = "\n".join(parts)
    _AI_DATE_CTX.update(s=s, ts=now)
    return s


def ai_system_prompt(mode=""):
    """AI 系统提示词 = 通用分析要求 + 风险偏好约束 + 日期锚 + 画线硬性要求。"""
    return (AI_SYSTEM_PROMPT + "\n" + ai_risk_guide(mode) + "\n"
            + ai_date_context() + AI_DRAW_SYSTEM_HINT + AI_HEDGE_HINT
            + AI_PATTERN_HINT)

AI_CACHE_MAX = 24          # 单股缓存对话条数上限（含首条数据上下文）

# 自有客户端标识：opencode zen 等网关要求非通用 HTTP 库 UA（否则 Cloudflare
# 以 error code 1010 拦截），并推荐以客户端名标识
AI_UA = f"stock-analyzer/{APP_VERSION}"


def _ai_session_id(*parts) -> str:
    """稳定会话 ID（请求头 x-opencode-session）：opencode zen 据此做路由与
    提示词缓存；同股同模型跨请求复用，换股/换模型/换用途自然区分。"""
    import hashlib
    raw = "stock-analyzer|" + "|".join(str(p) for p in parts)
    return "sa-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _ai_chat_url(base_url="") -> str:
    base = _normalize_ai_base(base_url or AI_BASE_URL)
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _ai_models_url(base_url="") -> str:
    base = _normalize_ai_base(base_url or AI_BASE_URL)
    if base.endswith("/chat/completions"):
        base = base[:-len("/chat/completions")]
    if base.endswith("/models"):
        return base
    return base + "/models"


def _ai_http_json(url, payload=None, api_key="", timeout=60, session=""):
    """OpenAI 兼容请求：代理失败自动回退直连；429/5xx 重试一次。
    session 非空时携带 x-opencode-session（opencode zen 必需，缺省报 400
    MissingSessionID；其他平台忽略该头）。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") \
        if payload is not None else None

    def one(opener):
        hdr = {"Content-Type": "application/json",
               "User-Agent": AI_UA,
               "Authorization": f"Bearer {api_key}"}
        # OpenCode Go（go/zen 网关）要求每个请求都带 x-opencode-session；
        # 其他 OpenAI 兼容平台会忽略该头，因此缺省时补一个全局稳定 ID。
        hdr["x-opencode-session"] = (session or "").strip() \
            or _ai_session_id("global")
        req = urllib.request.Request(url, data=data, headers=hdr)
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    openers = ([_PROXY_OPENER]
               if _PROXY_OPENER is not None and not _proxy_dead() else []) \
        + [urllib.request.build_opener()]
    last = None
    for attempt in range(2):
        for opener in openers:
            try:
                return one(opener)
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8")[:200]
                except Exception:
                    pass
                if e.code == 401:
                    raise RuntimeError("API Key 无效 (401)，请检查设置中的"
                                       " Key 与接口地址是否匹配")
                last = RuntimeError(f"HTTP {e.code}: {detail or e.reason}")
                if e.code in (429, 500, 502, 503, 504):
                    continue        # 换通道/重试
                raise last from e
            except urllib.error.URLError as e:
                last = RuntimeError(f"网络错误: {e.reason}")
                continue            # 代理失败回退直连
        if attempt == 0:
            time.sleep(1.5)
    raise last or RuntimeError("AI 请求失败")


def ai_fallback_config():
    """备选 AI 供应商（默认本地 Ollama）：(enabled, base_url, model, key)。"""
    enabled = _ai_ini_get("ollama", "enabled", "1") != "0"
    base = (_ai_ini_get("ollama", "base_url",
                        "http://localhost:11434/v1") or "").strip()
    model = (_ai_ini_get("ollama", "model", "qwen3:4b") or "").strip()
    key = (_ai_ini_get("ollama", "api_key", "") or "").strip()
    return enabled, base, model, key


_AI_LAST_FALLBACK = {}


def _ai_chat_json(payload, api_key, timeout=90, session="", allow_fallback=True,
                  base_url=""):
    """主 AI 接口调用；失败自动切备选供应商（Ollama 等 OpenAI 兼容）。

    base_url 非空=显式路由到指定接口（v7.5.28 多接口列表），不再自动
    切备选（用户明确选了接口）。备选请求会去掉 DeepSeek 专属
    thinking/reasoning_effort 字段，避免本地模型拒绝未知参数。"""
    _AI_LAST_FALLBACK.clear()
    try:
        return _ai_http_json(_ai_chat_url(base_url), payload, api_key, timeout,
                             session=session)
    except Exception as exc:
        enabled, base, model, key = ai_fallback_config()
        if base_url or not allow_fallback or not enabled or not base \
                or not model:
            raise
        p2 = dict(payload)
        p2["model"] = model
        for k in ("thinking", "reasoning_effort"):
            p2.pop(k, None)
        log.warning("主 AI 接口失败，切换备选供应商 %s (%s): %s",
                    base, model, exc)
        try:
            d = _ai_http_json(_ai_chat_url(base), p2, key,
                              max(120, int(timeout or 0)))
            _AI_LAST_FALLBACK.update(
                {"reason": str(exc)[:160], "model": model, "base": base})
            return d
        except Exception as exc2:
            raise RuntimeError(
                f"主接口失败（{exc}）；备选 {model} 也失败（{exc2}）") from exc2


def fetch_ai_models(api_key: str, base_url: str = "", timeout: int = 20) -> list:
    """获取 OpenAI 兼容接口模型列表（GET {base}/models）。"""
    d = _ai_http_json(_ai_models_url(base_url), None, api_key, timeout)
    items = []
    if isinstance(d, dict):
        items = d.get("data") or d.get("models") or []
    out = []
    for it in items if isinstance(items, list) else []:
        mid = it.get("id") if isinstance(it, dict) else it
        if mid:
            out.append(str(mid))
    return sorted(set(out))


# ================= 联网检索（AI 分析自动资讯；DeepSeek 官方 + 多引擎） =================
# 文档：https://api-docs.deepseek.com/guides/search
# DeepSeek 官方接口提供 /v1/tools/search；其他 OpenAI 兼容网关走多引擎检索。
# 多引擎检索移植自 ai-quant/scripts/foreign_search.py（quant 侧验证过的检索栈）：
# 必应主搜索 + Google News / DuckDuckGo + WSJ/Investing 财经 RSS，纯标准库，
# 复用 _open_url 的代理优先/直连兜底，结果统一压成既有 title/summary/date 结构。
AI_SEARCH_COUNT = 5
AI_SEARCH_TTL = 1800          # 同股资讯缓存 30 分钟（避免重复检索）
AI_SEARCH_FAIL_TTL = 300      # 失败/空结果缓存 5 分钟，网络恢复后尽快重试
_AI_SEARCH_CACHE = {}         # code -> {"exp": float, "txt": str}
_AI_SEARCH_LOCK = threading.Lock()

# 个股/新闻查询用搜索引擎（RSS 源不按检索词过滤，不参与个股查询）
AI_SEARCH_ENGINES = ("bing", "google-news", "duckduckgo")
# 宏观/地缘环境用完整 quant 栈（财经 RSS 提供最新市场流）
AI_SEARCH_MACRO_ENGINES = ("bing", "wsj", "investing", "google-news",
                           "duckduckgo")
_AI_SEARCH_RSS = {
    "wsj": [
        ("https://feeds.content.dowjones.io/public/rss/RSSMarketsMain",
         "WSJ Markets"),
        ("https://feeds.content.dowjones.io/public/rss/RSSWorldNews",
         "WSJ World"),
        ("https://feeds.content.dowjones.io/public/rss/WSJcomUSBusiness",
         "WSJ Business"),
    ],
    "investing": [
        ("https://www.investing.com/rss/news.rss", "Investing All"),
        ("https://www.investing.com/rss/news_25.rss", "Investing Stocks"),
        ("https://www.investing.com/rss/news_14.rss", "Investing Forex"),
        ("https://www.investing.com/rss/news_20.rss",
         "Investing Commodities"),
    ],
}


def _ai_is_deepseek(base_url="") -> bool:
    """当前接口是否 DeepSeek 官方（Search/思考参数仅官方协议；工具调用
    为 OpenAI 兼容标准，其它网关也可用）。"""
    import urllib.parse
    p = urllib.parse.urlsplit(_normalize_ai_base(base_url or AI_BASE_URL))
    return (p.hostname or "").lower() == "api.deepseek.com"


def _ai_search_url(base_url="") -> str:
    """DeepSeek 官方 Search API 地址；非官方接口返回空串（不支持）。"""
    import urllib.parse
    base = _normalize_ai_base(base_url or AI_BASE_URL)
    if not _ai_is_deepseek(base):
        return ""
    p = urllib.parse.urlsplit(base)
    return urllib.parse.urlunsplit((p.scheme or "https", p.netloc,
                                    "/v1/tools/search", "", ""))


def _ai_thinking_params(thinking=None, effort=None, base_url="") -> dict:
    """DeepSeek 官方思考参数：默认取全局设置；窗口可传一次性覆盖。
    非官方接口不发送（部分网关会拒绝未知字段）。base_url 给路由后的
    目标接口（v7.5.66）：显式选中的 Ollama 等本地接口不再误带
    DeepSeek 专属 thinking/reasoning_effort（此前只看活动接口）。"""
    if not _ai_is_deepseek(base_url):
        return {}
    think = _ai_thinking_enabled() if thinking is None else bool(thinking)
    if not think:
        return {"thinking": {"type": "disabled"}}
    eff = str(effort or _ai_reasoning_effort()).lower()
    if eff not in AI_EFFORTS:
        eff = _ai_reasoning_effort()
    return {"thinking": {"type": "enabled"}, "reasoning_effort": eff}


def _ai_srch_query(q):
    """清理检索词：去掉 after:/before:（时效改由 days 控制）并压缩空白。"""
    q = re.sub(r"\b(?:after|before):\S+", " ", str(q or ""))
    return re.sub(r"\s+", " ", q).strip()[:128]


def _ai_srch_cjk(q):
    return bool(re.search(r"[\u4e00-\u9fff]", q or ""))


def _ai_srch_text(raw):
    """HTML/XML 片段转纯文本（去脚本/样式/标签 + 反转义）。"""
    import html as _html
    text = re.sub(r"<script[^>]*>.*?</script>", " ", raw or "",
                  flags=re.S | re.I)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text,
                  flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", _html.unescape(text)).strip()


def _ai_srch_clean_url(url):
    """还原 Bing /url?q=、/ck/a?u=a1... 与 DDG /l/?uddg= 跳转链接。"""
    import base64
    import html as _html
    url = _html.unescape(str(url or "")).strip()
    if url.startswith("/url?q="):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        url = (qs.get("q") or [""])[0]
    if url.startswith("//"):
        url = "https:" + url
    try:
        p = urllib.parse.urlparse(url)
        if p.netloc.endswith("duckduckgo.com") and p.path.startswith("/l/"):
            url = (urllib.parse.parse_qs(p.query).get("uddg") or [""])[0] \
                or url
    except Exception:
        pass
    try:
        p = urllib.parse.urlparse(url)
        if "bing.com" in p.netloc and p.path.startswith("/ck/"):
            u = (urllib.parse.parse_qs(p.query).get("u") or [""])[0]
            if u.startswith("a1"):
                raw = u[2:]
                raw += "=" * (-len(raw) % 4)
                url = base64.urlsafe_b64decode(
                    raw).decode("utf-8", "replace")
    except Exception:
        pass
    return url


def _ai_srch_site(link, fallback=""):
    try:
        host = (urllib.parse.urlsplit(link).hostname or "").lower()
    except Exception:
        host = ""
    if host.startswith("www."):
        host = host[4:]
    return host or fallback


_AI_SRCH_STOP = ("最新消息", "最新", "消息", "公告", "业绩", "新闻", "行情",
                 "走势", "宏观", "市场影响", "相关", "今日", "今天")


def _ai_srch_score(q, text):
    """检索词覆盖率（0~1）：中文按 2 字滑窗、英文按词，长词权重更高。
    用于把「贵州省百科」这类只命中半个词的泛结果排到相关新闻之后。"""
    text = str(text or "").lower()
    if not text:
        return 0.0
    ql = str(q or "").lower()
    for w in _AI_SRCH_STOP:
        ql = ql.replace(w, " ")
    ql = re.sub(r"[^\w\u4e00-\u9fff]+", " ", ql)
    total = hit = 0
    for w in ql.split():
        if re.fullmatch(r"[\u4e00-\u9fff]+", w):
            parts = ([w] if len(w) <= 2
                     else [w[i:i + 2] for i in range(len(w) - 1)])
        else:
            parts = [w] if len(w) >= 2 else []
        for part in parts:
            total += len(part)
            if part in text:
                hit += len(part)
    return (hit / total) if total else 0.0


def _ai_srch_parse_bing(raw):
    out = []
    for m in re.finditer(r'<li[^>]+class="[^"]*b_algo[^"]*"[^>]*>(.*?)</li>',
                         raw or "", flags=re.S | re.I):
        block = m.group(1)
        am = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
                       block, flags=re.S | re.I)
        if not am:
            continue
        url = _ai_srch_clean_url(am.group(1))
        title = _ai_srch_text(am.group(2))
        sm = re.search(r'<p[^>]*>(.*?)</p>', block, flags=re.S | re.I)
        summary = _ai_srch_text(sm.group(1)) if sm \
            else _ai_srch_text(block)[:300]
        if title and url.startswith("http"):
            out.append({"title": title, "url": url, "summary": summary,
                        "engine": "bing"})
    return out


def _ai_srch_parse_ddg(raw):
    out = []
    for m in re.finditer(
            r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="([^"]+)"[^>]*>'
            r'(.*?)</a>(.*?)(?=<a[^>]+class="[^"]*result__a|$)',
            raw or "", flags=re.S | re.I):
        url = _ai_srch_clean_url(m.group(1))
        title = _ai_srch_text(m.group(2))
        block = m.group(3) or ""
        sm = re.search(r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</',
                       block, flags=re.S | re.I)
        summary = _ai_srch_text(sm.group(1)) if sm \
            else _ai_srch_text(block)[:300]
        if title and url.startswith("http"):
            out.append({"title": title, "url": url, "summary": summary,
                        "engine": "duckduckgo"})
    return out


def _ai_srch_parse_ddg_lite(raw):
    out = []
    for m in re.finditer(
            r'<a[^>]+href="([^"]+)"[^>]*class=[\'"][^\'"]*result-link[^\'"]*'
            r'[\'"][^>]*>(.*?)</a>', raw or "", flags=re.S | re.I):
        url = _ai_srch_clean_url(m.group(1))
        title = _ai_srch_text(m.group(2))
        if title and url.startswith("http"):
            out.append({"title": title, "url": url, "summary": "",
                        "engine": "duckduckgo"})
    return out


def _ai_srch_date(pub):
    import email.utils as _em
    pub = (pub or "").strip()
    try:
        return _em.parsedate_to_datetime(pub).strftime("%Y-%m-%d")
    except Exception:
        pass
    m = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", pub)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return ""


def _ai_srch_parse_google_news(raw):
    import xml.etree.ElementTree as ET
    out = []
    try:
        root = ET.fromstring(raw or "")
    except Exception:
        return out
    for item in root.iter("item"):
        title = _ai_srch_text(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        desc = _ai_srch_text(item.findtext("description") or "")
        source = _ai_srch_text(item.findtext("source") or "")
        if source and title.endswith(" - " + source):
            title = title[:-len(source) - 3].strip()
        if desc and source and desc.endswith(source):
            desc = desc[:-len(source)].strip()
        if title and link.startswith("http"):
            out.append({"title": title, "url": link,
                        "summary": desc[:600],
                        "date": _ai_srch_date(item.findtext("pubDate")),
                        "site": source[:40], "engine": "google-news"})
    return out


def _ai_srch_parse_rss(raw, engine, source_name=""):
    """通用 RSS 2.0 解析（WSJ/Investing 等财经源共用）。"""
    import xml.etree.ElementTree as ET
    out = []
    try:
        root = ET.fromstring(raw or "")
    except Exception:
        return out
    for item in root.iter("item"):
        title = _ai_srch_text(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        desc = _ai_srch_text(item.findtext("description") or "")
        if title and link.startswith("http"):
            out.append({"title": title, "url": link,
                        "summary": desc[:600],
                        "date": _ai_srch_date(item.findtext("pubDate")),
                        "site": source_name or engine, "engine": engine})
    return out


def _ai_srch_parse(engine, raw):
    if engine == "google-news":
        return _ai_srch_parse_google_news(raw)
    if engine == "duckduckgo":
        return _ai_srch_parse_ddg(raw) or _ai_srch_parse_ddg_lite(raw)
    if engine == "bing":
        return _ai_srch_parse_bing(raw)
    return []


def _ai_srch_engine_url(engine, q, count, days, cjk):
    if engine == "google-news":
        loc = ("hl=zh-CN&gl=CN&ceid=CN:zh" if cjk
               else "hl=en-US&gl=US&ceid=US:en")
        return ("https://news.google.com/rss/search?q="
                + urllib.parse.quote_plus(f"{q} when:{days}d")
                + "&" + loc)
    if engine == "bing":
        return ("https://www.bing.com/search?q="
                + urllib.parse.quote_plus(q)
                + f"&count={max(10, count)}&setlang="
                + ("zh-Hans" if cjk else "en"))
    if engine == "duckduckgo":
        df = "d" if days <= 1 else "w" if days <= 7 else "m"
        return ("https://html.duckduckgo.com/html/?q="
                + urllib.parse.quote_plus(q) + f"&df={df}")
    return ""


def _ai_srch_fetch(url, timeout):
    """检索请求：复用 _open_url 的代理优先/直连兜底，返回解码文本。"""
    req = urllib.request.Request(url, headers={
        "User-Agent": AI_UA,
        "Accept": ("text/html,application/xhtml+xml,application/xml;"
                   "q=0.9,*/*;q=0.8"),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
    })
    raw = _open_url(req, url, timeout)
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _ai_srch_recent(date, days):
    """RSS 条目是否在近 N 天内；无日期/解析失败时保留（无法判断）。"""
    d = str(date or "")[:10]
    if not d:
        return True
    try:
        dt = datetime.date.fromisoformat(d)
    except ValueError:
        return True
    return dt >= datetime.date.today() - datetime.timedelta(days=days)


def _ai_srch_rss(engine, timeout, per_feed, days=7):
    """并行抓取一组财经 RSS（WSJ/Investing），按日期排序并按 days 过滤。"""
    feeds = _AI_SEARCH_RSS.get(engine) or []
    if not feeds:
        return []
    out = []
    with ThreadPoolExecutor(max_workers=min(4, len(feeds))) as ex:
        futs = {ex.submit(_ai_srch_fetch, url, timeout): name
                for url, name in feeds}
        for fut in as_completed(futs):
            name = futs[fut]
            try:
                rows = _ai_srch_parse_rss(fut.result(), engine, name)
            except Exception as e:
                log.info("联网检索 %s(%s) 失败: %s", engine, name, e)
                continue
            rows = [r for r in rows if _ai_srch_recent(r.get("date"), days)]
            rows.sort(key=lambda r: r.get("date") or "", reverse=True)
            out.extend(rows[:per_feed])
    out.sort(key=lambda r: r.get("date") or "", reverse=True)
    return out


def _ai_srch_engine(engine, q, count, days, cjk, timeout):
    """单引擎检索；失败重试一次，DDG 空结果再降级到 lite 版。"""
    url = _ai_srch_engine_url(engine, q, count, days, cjk)
    if not url:
        return []
    rows = []
    for attempt in range(2):
        try:
            rows = _ai_srch_parse(engine, _ai_srch_fetch(url, timeout))
        except Exception as e:
            log.info("联网检索 %s 失败(%d/2): %s", engine, attempt + 1, e)
            rows = []
        if rows:
            break
        time.sleep(0.4)
    if engine == "duckduckgo" and not rows:
        try:
            lite = ("https://lite.duckduckgo.com/lite/?q="
                    + urllib.parse.quote_plus(q)
                    + ("&df=d" if days <= 1 else
                       "&df=w" if days <= 7 else "&df=m"))
            rows = _ai_srch_parse_ddg_lite(
                _ai_srch_fetch(lite, timeout))
        except Exception as e:
            log.info("联网检索 duckduckgo-lite 失败: %s", e)
    return rows


def ai_foreign_search(query, engines=None, count=AI_SEARCH_COUNT, days=7,
                      timeout=10):
    """多引擎联网检索（移植 quant 的 foreign_search 检索栈）。

    引擎：bing（主搜索）/ google-news / duckduckgo / wsj / investing。
    各引擎并行抓取，按检索词覆盖率 + 日期排序、URL 去重；财经 RSS 只作
    补充（每次最多约 1/4 条），避免无关头条刷屏。
    返回 [{title, summary, snippet, date, site_name, link, engine}]。
    任何引擎失败都只跳过该源，全部失败返回 []。"""
    q = _ai_srch_query(query)
    if not q:
        return []
    count = max(1, min(20, int(count or AI_SEARCH_COUNT)))
    days = max(1, min(365, int(days or 7)))
    timeout = max(3.0, min(30.0, float(timeout or 10)))
    engines = [str(e).strip().lower() for e in
               (engines or AI_SEARCH_ENGINES) if str(e).strip()]
    if not engines:
        engines = list(AI_SEARCH_ENGINES)
    cjk = _ai_srch_cjk(q)
    buckets = {}
    with ThreadPoolExecutor(max_workers=min(5, len(engines))) as ex:
        futs = {}
        for engine in engines:
            if engine in _AI_SEARCH_RSS:
                fut = ex.submit(_ai_srch_rss, engine, timeout,
                                max(3, count // 2), days)
            else:
                fut = ex.submit(_ai_srch_engine, engine, q, count, days,
                                cjk, timeout)
            futs[fut] = engine
        for fut in as_completed(futs):
            engine = futs[fut]
            try:
                buckets[engine] = fut.result() or []
            except Exception as e:
                log.info("联网检索 %s 失败: %s", engine, e)
                buckets[engine] = []
    # 全局按检索词覆盖率排序（同分按日期，再按引擎顺序）：
    # 非 RSS 结果用实际覆盖率；RSS 财经流不按检索词过滤，给固定中性分
    # 0.4（高于半词垃圾、低于命中部分关键词的新闻），并限制补充条数。
    scored = []
    for engine in engines:
        is_rss = engine in _AI_SEARCH_RSS
        for row in buckets.get(engine) or []:
            if is_rss:
                sc = 0.4
            else:
                sc = _ai_srch_score(
                    q, str(row.get("title") or "") + " "
                    + str(row.get("summary") or row.get("snippet") or ""))
            scored.append((sc, str(row.get("date") or ""), is_rss, row))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out, seen, low = [], set(), 0
    rss_cap = max(1, count // 4)
    rss_n = 0
    for _sc, _date, is_rss, row in scored:
        # 低相关度（半词命中）最多补 2 条，避免「贵州省旅游」这类泛结果
        # 把结果列表刷满；RSS 财经流最多补 count/4 条。
        if is_rss:
            if rss_n >= rss_cap:
                continue
        elif _sc < 0.5:
            if low >= 2:
                break
            low += 1
        title = re.sub(r"\s+", " ",
                       str(row.get("title") or "")).strip()
        summary = re.sub(r"\s+", " ",
                         str(row.get("summary")
                             or row.get("snippet") or "")).strip()
        link = str(row.get("url") or row.get("link") or "").strip()
        if not title and not summary:
            continue
        key = (re.sub(r"[?#].*$", "", link).lower().rstrip("/")
               if link else title.lower())
        if not key or key in seen:
            continue
        seen.add(key)
        if is_rss:
            rss_n += 1
        site = str(row.get("site") or row.get("site_name") or "")
        out.append({
            "title": title, "summary": summary, "snippet": summary,
            "date": str(row.get("date") or "")[:10],
            "site_name": site[:40] or _ai_srch_site(link),
            "link": link, "url": link,
            "engine": str(row.get("engine") or ""),
        })
        if len(out) >= count:
            return out
    return out


def deepseek_search(api_key, query, count=AI_SEARCH_COUNT, timeout=12,
                    base_url="", days=7, engines=None):
    """联网检索（纯标准库）。DeepSeek 官方 → /v1/tools/search；
    其他 OpenAI 兼容网关（opencode-go 等）→ quant 多引擎检索（免 Key）。
    返回 results 列表；网络异常抛给调用方兜底，静默失败返回 []。"""
    q = (query or "").strip()
    if not q:
        return []
    url = _ai_search_url(base_url)
    if url and api_key:
        d = _ai_http_json(url, {"query": q, "count": count},
                          api_key, timeout)
        rs = d.get("results") if isinstance(d, dict) else []
        if isinstance(rs, list) and rs:
            return rs
        return []          # DeepSeek 官方正常响应但无结果：不再兜底
    if not url and not _ai_is_deepseek(base_url):
        # 非 DeepSeek 官方（例如 opencode-go）→ 多引擎检索，不需要 Key
        return ai_foreign_search(q, engines=engines, count=count,
                                 days=days, timeout=timeout)
    return []


def _fmt_search_results(results, limit=None):
    """把 Search API / 多引擎结果压成适合塞进 prompt 的短文本。"""
    lines = []
    for i, r in enumerate((results or [])[:limit or AI_SEARCH_COUNT], 1):
        if not isinstance(r, dict):
            continue
        title = re.sub(r"\s+", " ", str(r.get("title") or "")).strip()
        summary = re.sub(r"\s+", " ", str(r.get("summary")
                                          or r.get("snippet") or "")).strip()
        if not title and not summary:
            continue
        if len(summary) > 360:
            summary = summary[:360].rstrip() + "…"
        site = (str(r.get("site_name") or "").strip()
                or _ai_srch_site(str(r.get("link") or r.get("url") or "")))
        meta = "，".join(x for x in (str(r.get("date") or "")[:10], site)
                         if x)
        line = f"{i}. {title or summary[:40]}"
        if meta:
            line += f"（{meta}）"
        if summary and summary != title:
            line += f"：{summary}"
        lines.append(line)
    return "\n".join(lines)


def ai_stock_news(code="", name="", timeout=12, enabled=None):
    """AI 分析前自动检索个股近期资讯（官方 Search / quant 多引擎）。

    enabled=None 读 ini；AI Agent 会话内“联网”开关可显式传入。
    返回可直接拼入 prompt 的格式化文本；未开启/无结果/失败均返回空串，
    绝不阻断分析。同股 30 分钟内复用缓存，避免重复检索。"""
    ck = (code or name or "").strip()
    if enabled is None:
        enabled = _ai_web_search_enabled()
    if not ck or not enabled:
        return ""
    key = get_ai_key()
    # 非官方网关（opencode-go 等）走 quant 多引擎检索，不需要 Key
    now = time.time()
    with _AI_SEARCH_LOCK:
        ent = _AI_SEARCH_CACHE.get(ck)
        if ent and now < ent.get("exp", 0):
            return ent.get("txt", "")
    since = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    code_q, low = (code or "").strip(), (code or "").strip().lower()
    if low.startswith("crypto"):
        code_q = code_q[6:]
    elif low[:2] in ("sh", "sz", "bj", "hk", "us", "fu"):
        code_q = code_q[2:]
    name_q = (name or "").replace('"', "").strip()
    q = " ".join([x for x in (f'"{name_q}"' if name_q else "", code_q,
                              "最新消息 公告 业绩", f"after:{since}") if x])
    txt = ""
    try:
        results = deepseek_search(key, q, timeout=timeout, days=30,
                                  engines=AI_SEARCH_ENGINES)
        txt = _fmt_search_results(results)
        log.info("联网检索 %s：%d 条资讯", ck, len(results or []))
    except Exception as e:
        log.warning("联网检索失败(忽略): %s", e)
    ttl = AI_SEARCH_TTL if txt else AI_SEARCH_FAIL_TTL
    with _AI_SEARCH_LOCK:
        _AI_SEARCH_CACHE[ck] = {"exp": now + ttl, "txt": txt}
        if len(_AI_SEARCH_CACHE) > 200:
            for k in [k for k, v in _AI_SEARCH_CACHE.items()
                      if v.get("exp", 0) < now]:
                _AI_SEARCH_CACHE.pop(k, None)
    return txt


def deepseek_chat(api_key: str, prompt: str, model=None, timeout: int = 90,
                  session="", system=None):
    """单轮调用 OpenAI 兼容 chat 接口（纯标准库）。model 缺省用 AI_MODEL。
    system 缺省用 ai_system_prompt()（含当前风险偏好行为约束）。"""
    return _deepseek_chat(api_key, [{"role": "user", "content": prompt}],
                          model, timeout, session=session, system=system)


_AI_USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens",
                  "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
                  "reasoning_tokens")


def _ai_usage_add(sink, usage):
    """累加 OpenAI usage（DeepSeek 含 cache hit/miss/reasoning 细分）。"""
    if sink is None or not isinstance(usage, dict):
        return
    for k in _AI_USAGE_KEYS:
        try:
            sink[k] = int(sink.get(k, 0)) + int(usage.get(k) or 0)
        except (TypeError, ValueError):
            pass
    try:
        det = usage.get("completion_tokens_details") or {}
        rt = int(det.get("reasoning_tokens") or 0)
        if rt:
            sink["reasoning_tokens"] = int(sink.get("reasoning_tokens", 0)) + rt
    except (TypeError, ValueError):
        pass
    # OpenAI 标准缓存细分（百炼/智谱/OpenAI 等）：prompt_tokens_details.cached_tokens
    # 此前只认 DeepSeek 专属 hit/miss，导致其它平台缓存命中被当成全价未命中。
    try:
        if not int(usage.get("prompt_cache_hit_tokens") or 0):
            pd = usage.get("prompt_tokens_details") or {}
            ct = int(pd.get("cached_tokens") or 0)
            if ct:
                pt = int(usage.get("prompt_tokens") or 0)
                sink["prompt_cache_hit_tokens"] = \
                    int(sink.get("prompt_cache_hit_tokens", 0)) + ct
                sink["prompt_cache_miss_tokens"] = \
                    int(sink.get("prompt_cache_miss_tokens", 0)) + max(0, pt - ct)
    except (TypeError, ValueError):
        pass


def _deepseek_chat(api_key, messages, model=None, timeout=90, session="",
                   system=None, return_message=False, usage_sink=None,
                   thinking=None, effort=None):
    """多轮调用 OpenAI 兼容 chat 接口。messages 为 [{role,content},...]，
    首条 user 消息应携带完整共享数据上下文，后续追问只追加新问题，
    从而复用同一份数据（不重复拼装）。model 缺省用 ini 配置的 AI_MODEL。
    system 缺省用 ai_system_prompt()（通用要求+当前风险偏好约束）。
    session 见 _ai_session_id（opencode zen 必需）。
    return_message=True 时返回原始 message dict（含 reasoning_content）。
    v7.5.28：model 支持「接口名/模型ID」自动路由到对应接口。"""
    _rb, _rk, _rm, _routed = _ai_route_for_model(model or AI_MODEL)
    payload = {
        "model": _rm,
        "messages": [{"role": "system",
                      "content": system or ai_system_prompt()}]
                    + list(messages),
        "temperature": 0.3,
    }
    payload.update(_ai_thinking_params(thinking, effort, base_url=_rb))
    if "localhost" in _rb or "127.0.0.1" in _rb:
        # 本地模型放开输出（v7.5.70）：本地不限 token，小模型推理链长，
        # 默认截断会只剩 reasoning、正文被饿死（sm703 实测）。
        payload["max_tokens"] = 8192
        payload["temperature"] = min(payload.get("temperature", 0.3), 0.2)
    d = _ai_chat_json(payload, (_rk or api_key) if _routed else api_key,
                      timeout, session=session,
                      base_url=_rb if _routed else "")
    _ai_usage_add(usage_sink, d.get("usage"))
    try:
        msg = d["choices"][0]["message"]
        return msg if return_message else _ai_clean_sm_text(
            msg.get("content") or "")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise RuntimeError(f"接口返回格式异常: {str(d)[:200]}")


def _ai_trim_msgs(msgs, keep=None):
    """多轮缓存截断：保留首条数据上下文 + 最近 keep 条（默认 AI_CACHE_MAX）。"""
    keep = AI_CACHE_MAX if keep is None else keep
    if len(msgs) <= keep + 1:
        return list(msgs)
    return [msgs[0]] + list(msgs[-keep:])


def _ai_prompt_hash(text: str) -> str:
    import hashlib
    return hashlib.md5((text or "").encode("utf-8")).hexdigest()[:12]


def _ai_cache_key(code, model=""):
    return f"ai:{code}:{model or AI_MODEL}"


# AI画线（v6.5.2；2026-11-04 扩展）：AI 在正文末尾附机器可读块
# （```ai-lines {...}```），解析后存 res["ai_lines"]，主图绘制：
# 水平价位 lines + 斜线段/射线 segs + 文字标注 notes + 区间 zones。
_AI_LINE_KINDS = ("buy", "sell", "stop", "support", "resistance", "target")
_AI_SEG_KINDS = ("trend", "support", "resistance", "channel", "ray")
_AI_NOTE_KINDS = ("note", "buy", "sell", "warning", "target")
_AI_ZONE_KINDS = ("zone", "channel", "risk", "target")
_AI_LINES_MAX = 8
_AI_SEGS_MAX = 6
_AI_NOTES_MAX = 6
_AI_ZONES_MAX = 3
_AI_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

AI_DRAW_SCHEMA = (
    "\n【画线/标注输出】优先调用 draw_lines 工具提交（工具模式下最终回答前"
    "必须调用一次）；没有工具能力时，在正文结束后另起一段只输出以下代码块，"
    "无其它文字：\n"
    "```ai-lines\n"
    '{"lines": [{"price": 5.32, "label": "买点", "kind": "buy"}],\n'
    ' "segs": [{"a": {"date": "2026-09-01", "price": 4.80},\n'
    '           "b": {"date": "2026-10-20", "price": 5.60},\n'
    '           "label": "上升趋势", "kind": "trend",\n'
    '           "extend": true, "dash": true}],\n'
    ' "notes": [{"date": "2026-10-20", "price": 5.60,\n'
    '            "text": "放量突破", "kind": "note"}],\n'
    ' "zones": [{"a": {"date": "2026-09-01", "price": 4.80},\n'
    '            "b": {"date": "2026-10-20", "price": 5.60},\n'
    '            "label": "震荡区间", "kind": "zone"}]}\n'
    "```\n"
    "规则：lines≤8（buy/sell/stop/support/resistance/target）；"
    "segs≤6（斜线/趋势线/通道线，kind=trend/support/resistance/channel/ray，"
    "extend=true 向右延伸、\"both\" 向两端延伸，dash=false 实线）；"
    "notes≤6（在图上日期+价位处加文字标注，text≤20字，"
    "kind=note/buy/sell/warning/target）；zones≤3（矩形区间，"
    "kind=zone/channel/risk/target）；日期用 YYYY-MM-DD 且须在最近60个"
    "交易日（当前图可见范围）内；价位须在近60日区间正负30%内；必须是合法JSON"
    "（数字不加引号、无注释、无尾逗号）。"
)


_AI_KIND_ALIAS = {
    "buy": "buy", "买": "buy", "买点": "buy", "买入": "buy",
    "sell": "sell", "卖": "sell", "卖点": "sell", "卖出": "sell",
    "stop": "stop", "止损": "stop", "止损位": "stop",
    "support": "support", "支撑": "support", "支撑位": "support",
    "支撑线": "support",
    "resistance": "resistance", "阻力": "resistance", "压力": "resistance",
    "压力位": "resistance", "阻力位": "resistance",
    "target": "target", "目标": "target", "目标位": "target",
    "trend": "trend", "趋势": "trend", "趋势线": "trend",
    "channel": "channel", "通道": "channel", "通道线": "channel",
    "ray": "ray", "射线": "ray",
    "zone": "zone", "区间": "zone", "箱体": "zone", "矩形": "zone",
    "risk": "risk", "风险": "risk", "风险区": "risk",
    "note": "note", "标注": "note", "备注": "note", "文字": "note",
    "warning": "warning", "警告": "warning",
}
_AI_KIND_LABEL = {
    "buy": "买点", "sell": "卖点", "stop": "止损", "support": "支撑",
    "resistance": "压力", "target": "目标", "trend": "趋势线",
    "channel": "通道", "ray": "射线", "zone": "区间", "risk": "风险",
    "note": "标注", "warning": "警告",
}
_AI_DRAW_KEYS = (
    "lines", "levels", "horizontal", "price_levels",
    "segs", "segments", "trend_lines", "trendlines", "channels",
    "notes", "labels", "marks", "texts",
    "zones", "rects", "boxes", "ranges", "areas",
)


def _ai_num(v):
    """宽松数字：支持 5.32 / \"5.32\" / \"5.32元\" / \"1,234.5\"。"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if math.isfinite(f) else None
    s = str(v).strip()
    if not s or "%" in s:
        return None
    s = s.replace(",", "").replace("，", "")
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        f = float(m.group(0))
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _ai_norm_date(s):
    """宽松日期：2026-09-01 / 2026/9/1 / 2026.09.01 / 20260901。"""
    s = str(s or "").strip()
    if not s:
        return ""
    m = re.search(r"(\d{4})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def _ai_date_ok(s):
    return bool(_ai_norm_date(s))


def _ai_norm_kind(kind, allowed, default):
    k = str(kind or "").strip().lower().replace("_", "-")
    if k in allowed:
        return k
    if k in _AI_KIND_ALIAS and _AI_KIND_ALIAS[k] in allowed:
        return _AI_KIND_ALIAS[k]
    for key, val in _AI_KIND_ALIAS.items():
        if key and key in k and val in allowed:
            return val
    return default


def _ai_norm_point(p, other=None):
    """返回 (date, price)；兼容 dict/两点数组/单价格。"""
    date = price = None
    if isinstance(p, dict):
        date = p.get("date") or p.get("day") or p.get("time")
        price = p.get("price")
        if price is None:
            price = p.get("level")
        if price is None:
            price = p.get("value")
        if price is None:
            price = p.get("p")
        if price is None:
            price = p.get("y")
        if date is None and isinstance(p.get("x"), str):
            date = p.get("x")
    elif isinstance(p, (list, tuple)) and len(p) >= 2:
        a, b = p[0], p[1]
        da, db = _ai_norm_date(a), _ai_norm_date(b)
        if da:
            date, price = a, b
        elif db:
            date, price = b, a
        else:
            price = a if _ai_num(a) is not None else b
            date = other
    else:
        price = p
        date = other
    if date is None and other is not None:
        if isinstance(other, dict):
            date = other.get("date") or other.get("day") or other.get("time")
            if price is None:
                price = other.get("price", other.get("level"))
        else:
            date = other
    return _ai_norm_date(date), _ai_num(price)


def _ai_list(d, keys):
    """读取数组字段；兼容 {"items":[...]} 与 {标签: 价位} 两种写法。"""
    for k in keys:
        v = d.get(k)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            if isinstance(v.get("items"), list):
                return v["items"]
            out = []
            for kk, vv in v.items():
                if isinstance(vv, (int, float, str)):
                    out.append({"price": vv, "label": kk})
                elif isinstance(vv, dict):
                    e = dict(vv)
                    e.setdefault("label", kk)
                    out.append(e)
            if out:
                return out
    return []


def _ai_looks_like_draw(d):
    """判断 dict 是否像画线对象（避免把普通 lines 文本数组误当画线）。"""
    if not isinstance(d, dict):
        return False
    for k in ("segs", "segments", "trend_lines", "trendlines", "channels",
              "notes", "labels", "marks", "texts",
              "zones", "rects", "boxes", "ranges", "areas",
              "levels", "horizontal", "price_levels"):
        if k in d:
            return True
    v = d.get("lines")
    if isinstance(v, list):
        for e in v[:5]:
            if isinstance(e, (int, float)):
                return True
            if isinstance(e, str) and _ai_num(e) is not None:
                return True
            if isinstance(e, dict) and any(
                    k in e for k in ("price", "level", "value", "y")):
                return True
        return False
    return isinstance(v, dict)


def _ai_draw_obj(d):
    """判断/拆出含画线字段的 JSON 对象（也接受数组包裹）。"""
    if isinstance(d, list):
        for it in d:
            got = _ai_draw_obj(it)
            if got is not None:
                return got
        return None
    if not _ai_looks_like_draw(d):
        if isinstance(d, dict):
            for k in ("ai_lines", "drawing", "chart", "result", "data"):
                v = d.get(k)
                if isinstance(v, dict):
                    got = _ai_draw_obj(v)
                    if got is not None:
                        return got
        return None
    return d


def _ai_parse_json_fragment(s):
    s = (s or "").strip()
    if not s:
        return None
    for txt in (s, re.sub(r",\s*([}\]])", r"\1", s)):
        try:
            d = json.loads(txt)
        except Exception:
            m = re.search(r"\{", txt)
            if not m:
                continue
            try:
                d, _ = json.JSONDecoder().raw_decode(txt, m.start())
            except Exception:
                continue
        got = _ai_draw_obj(d)
        if got is not None:
            return got
    return None


def _ai_find_draw_obj(text, span=False):
    """从任意文本中找画线 JSON（任意代码围栏/裸 JSON 均可）。"""
    empty = (None, None, None) if span else None
    if not text or not isinstance(text, str):
        return empty
    # 1) 代码块：```ai-lines / ```json / 无语言标记 都接受
    for m in re.finditer(r"```[ \t]*([A-Za-z0-9_+\-]*)[ \t]*\n?(.*?)```",
                         text, re.S):
        obj = _ai_parse_json_fragment(m.group(2))
        if obj is not None:
            return (obj, m.start(), m.end()) if span else obj
    # 2) 裸 JSON：从每个 { 尝试平衡解析（兼容嵌套 objects；限次数防长文）
    dec = json.JSONDecoder()
    tries = 0
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        tries += 1
        if tries > 200:
            break
        try:
            obj, end = dec.raw_decode(text, i)
        except Exception:
            continue
        got = _ai_draw_obj(obj)
        if got is not None:
            return (got, i, end) if span else got
    return empty


def _ai_has_draw_obj(text):
    return _ai_find_draw_obj(text) is not None


def parse_ai_lines_obj(d, lo, hi):
    """校验/归一化画线 dict，返回 (levels, segs, notes, zones)。"""
    levels, segs, notes, zones = [], [], [], []
    d = _ai_draw_obj(d)
    if not d or not (lo and hi) or hi <= 0 or lo <= 0:
        return levels, segs, notes, zones

    for e in _ai_list(d, ("lines", "levels", "horizontal",
                          "price_levels"))[:_AI_LINES_MAX]:
        if isinstance(e, (int, float, str)):
            e = {"price": e}
        if not isinstance(e, dict):
            continue
        px = _ai_num(e.get("price", e.get("level", e.get("value",
                                                       e.get("y")))))
        if px is None or not (lo <= px <= hi):
            continue
        kind = _ai_norm_kind(e.get("kind") or e.get("type")
                             or e.get("label") or e.get("name"),
                             _AI_LINE_KINDS, "support")
        lab = str(e.get("label") or e.get("text") or e.get("name")
                  or _AI_KIND_LABEL.get(kind, "线"))[:10]
        if lab:
            levels.append({"price": round(px, 2), "label": lab,
                           "kind": kind})

    for s in _ai_list(d, ("segs", "segments", "trend_lines", "trendlines",
                          "channels"))[:_AI_SEGS_MAX]:
        if not isinstance(s, dict):
            continue
        da, pa = _ai_norm_point(
            s.get("a", s.get("start", s.get("p1", s.get("from")))))
        db, pb = _ai_norm_point(
            s.get("b", s.get("end", s.get("p2", s.get("to")))))
        if not (da and db and pa is not None and pb is not None):
            continue
        if not (math.isfinite(pa) and math.isfinite(pb)):
            continue
        if not (lo <= pa <= hi and lo <= pb <= hi):
            continue
        kind = _ai_norm_kind(s.get("kind") or s.get("type")
                             or s.get("label") or s.get("name"),
                             _AI_SEG_KINDS, "trend")
        lab = str(s.get("label") or s.get("text") or s.get("name")
                  or _AI_KIND_LABEL.get(kind, "趋势线"))[:10]
        ext = s.get("extend", False)
        if isinstance(ext, str):
            ext_l = ext.strip().lower()
            extend = ext_l in ("1", "true", "yes", "right", "both")
            extend_both = ext_l == "both"
        else:
            extend = bool(ext)
            extend_both = False
        segs.append({"a": {"date": da, "price": round(pa, 2)},
                     "b": {"date": db, "price": round(pb, 2)},
                     "label": lab, "kind": kind, "extend": extend,
                     "extend_both": extend_both,
                     "dash": bool(s.get("dash", True))})

    for n in _ai_list(d, ("notes", "labels", "marks", "texts"))[:_AI_NOTES_MAX]:
        txt = ""
        if isinstance(n, (list, tuple)) and len(n) >= 3:
            date, px = _ai_norm_point(n[:2])
            txt = str(n[2] or "")[:20]
        elif isinstance(n, dict):
            date, px = _ai_norm_point(n)
            txt = str(n.get("text") or n.get("label") or n.get("content")
                      or n.get("note") or "")[:20]
        else:
            continue
        txt = re.sub(r"\s+", " ", txt).strip()
        if not (date and px is not None and txt):
            continue
        if not (math.isfinite(px) and lo <= px <= hi):
            continue
        kind = _ai_norm_kind(
            (n.get("kind") or n.get("label") or n.get("content"))
            if isinstance(n, dict) else "",
            _AI_NOTE_KINDS, "note")
        notes.append({"date": date, "price": round(px, 2),
                      "text": txt[:20], "kind": kind})

    for z in _ai_list(d, ("zones", "rects", "boxes", "ranges",
                          "areas"))[:_AI_ZONES_MAX]:
        if not isinstance(z, dict):
            continue
        da, pa = _ai_norm_point(
            z.get("a", z.get("start", z.get("from", z.get("p1")))))
        db, pb = _ai_norm_point(
            z.get("b", z.get("end", z.get("to", z.get("p2")))))
        if (not da or not db) and ("top" in z or "bottom" in z):
            da = _ai_norm_date(z.get("start_date") or z.get("start")
                               or z.get("from"))
            db = _ai_norm_date(z.get("end_date") or z.get("end")
                               or z.get("to"))
            pa = _ai_num(z.get("top", z.get("high", z.get("y1"))))
            pb = _ai_num(z.get("bottom", z.get("low", z.get("y2"))))
        if not (da and db and pa is not None and pb is not None):
            continue
        if not (math.isfinite(pa) and math.isfinite(pb)):
            continue
        if not (lo <= pa <= hi and lo <= pb <= hi):
            continue
        kind = _ai_norm_kind(z.get("kind") or z.get("label") or z.get("name"),
                             _AI_ZONE_KINDS, "zone")
        lab = str(z.get("label") or z.get("text") or z.get("name")
                  or _AI_KIND_LABEL.get(kind, "区间"))[:10]
        zones.append({"a": {"date": da, "price": round(pa, 2)},
                      "b": {"date": db, "price": round(pb, 2)},
                      "label": lab, "kind": kind})
    return levels, segs, notes, zones


def parse_ai_lines(text, lo, hi):
    """解析AI画线数据（兼容 ai-lines/json 围栏与裸 JSON）。"""
    d = _ai_find_draw_obj(text)
    if d is None:
        return [], [], [], []
    return parse_ai_lines_obj(d, lo, hi)


def ai_session_load(code, model=""):
    """从 SQLite meta 读取缓存的对话（JSON），无则返回 None。"""
    try:
        with db_conn() as conn:
            row = conn.execute("select value from meta where key=?",
                               (_ai_cache_key(code, model),)).fetchone()
        if row:
            d = json.loads(row[0])
            if isinstance(d, dict) and isinstance(d.get("msgs"), list):
                return d
    except Exception:
        log.exception("读取AI对话缓存失败")
    return None


def ai_session_save(code, msgs, prompt_hash="", model=""):
    """把对话缓存写入 SQLite meta（截断后），失败不影响主流程。"""
    try:
        with db_conn(commit=True) as conn:
            conn.execute(
                "insert or replace into meta(key,value) values(?,?)",
                (_ai_cache_key(code, model),
                 json.dumps({"hash": prompt_hash,
                             "msgs": _ai_trim_msgs(msgs),
                             "ts": time.strftime("%Y-%m-%d %H:%M")},
                            ensure_ascii=False)))
    except Exception:
        log.exception("写入AI对话缓存失败")


_AI_BRIEF_SERIES = {"ts": 0.0, "data": None}


def _ai_brief_series():
    """指数近90日序列（轻量，单次DB查询；主线程可安全调用）。
    不要重复载入：60s 内复用，避免每次拼上下文/get_market 都重查三指数。"""
    now = time.time()
    c = _AI_BRIEF_SERIES
    if c["data"] is not None and now - c["ts"] < 60:
        return c["data"]
    series = {}
    try:
        with db_conn() as conn:
            for code in ("sh000001", "sz399006", "sh000688"):
                rows = conn.execute(
                    "select date,close from daily_bars where code=? "
                    "order by date desc limit 90", (code,)).fetchall()
                series[code] = [(d, c2) for d, c2 in reversed(rows) if c2]
    except Exception:
        log.exception("AI市场简报失败")
    c["data"], c["ts"] = series, now
    return series


def _ai_brief_idx_lines(series):
    """指数均线/涨跌简报（轻量纯计算，主线程可安全调用）。"""
    lines = ["市场环境（截至最新交易日收盘）："]
    for code, name in (("sh000001", "上证指数"), ("sz399006", "创业板指"),
                       ("sh000688", "科创50")):
        rows = series.get(code) or []
        if len(rows) < 61:
            lines.append(f"· {name}：数据不足")
            continue
        cl = [c for _, c in rows]
        last = cl[-1]
        a20 = sum(cl[-20:]) / 20
        a60 = sum(cl[-60:]) / 60
        r20 = last / cl[-21] - 1.0
        r60 = last / cl[-61] - 1.0
        lines.append(
            f"· {name} {rows[-1][0]} 收{last:.2f}；MA20 {a20:.2f}"
            f"（{'上方' if last > a20 else '下方'}）、MA60 {a60:.2f}"
            f"（{'上方' if last > a60 else '下方'}）；近20日{r20*100:+.1f}%、"
            f"近60日{r60*100:+.1f}%")
    return lines


def _ai_brief_gates_txt(series):
    """各档闸门状态（v6.5.2热修②：**重活，仅后台线程调用**）。

    激进档板块轮动闸门需 tier_load_panel + tier_build_features（冷缓存
    首次可达数十秒~分钟级），曾直接在GUI主线程执行导致AI页点
    【开始分析】卡死；现由 _ai_market_brief_full 后台构建并缓存供UI读取。"""
    gates = []
    _rot_gate = None          # 旋转闸门共用（激进档；板块广度需组合面板）
    _rot_ok = None
    for tier, cfg in TIER_CFG.items():
        if not cfg.get("gate"):
            gates.append(f"{tier}=sm701实时概率（无闸门）")
            continue
        if cfg.get("gate_mode") == "rotation":
            if _rot_ok is None:
                try:
                    codes, cal, C, V = tier_load_panel()
                    if _TIER_CACHE.get("feat") is None:
                        _TIER_CACHE["feat"] = tier_build_features(cal, C, V)
                    _rot_gate = tier_build_gate(cal, cfg,
                                                _TIER_CACHE["feat"])
                    _rot_ok = True
                except Exception:
                    log.exception("板块轮动闸门计算失败")
                    _rot_ok = False
            if _rot_ok:
                gates.append(f"{tier}"
                             f"{'开(可持仓)' if _rot_gate[-1] else '关(空仓)'}"
                             "(板块轮动闸门)")
            else:
                gates.append(f"{tier}=板块广度数据不足")
            continue
        rows = series.get(cfg.get("gate")) or []
        ma_w = cfg.get("ma") or 20
        if len(rows) < ma_w + 1:
            gates.append(f"{tier}=数据不足")
            continue
        cl = [c for _, c in rows]
        ma_v = sum(cl[-ma_w:]) / ma_w
        gates.append(f"{tier}{'开(可持仓)' if cl[-1] > ma_v else '关(空仓)'}")
    return "；".join(gates)


# 各档闸门缓存（后台构建 → UI 只读）：TTL 10分钟；ts 冷缓存=0
_AIBRIEF_GATE_TTL = 600.0
_AIBRIEF_GATE = {"ts": 0.0, "txt": None}
_AIBRIEF_LOCK = threading.Lock()
_AIBRIEF_WARM = {"ts": 0.0, "running": False}


def _ai_market_brief_full():
    """完整市场简报（指数+各档闸门）。**仅后台线程调用**：
    激进档板块轮动闸门要构建全市场面板/特征，冷缓存可达数十秒~分钟级，
    严禁在 GUI 主线程执行（曾致 AI 页点【开始分析】界面无响应）。
    CLI/后台（AI自动选档、预热线程）直接用本函数。"""
    with _AIBRIEF_LOCK:
        series = _ai_brief_series()
        gates_txt = _ai_brief_gates_txt(series)
        _AIBRIEF_GATE.update(ts=time.time(), txt=gates_txt)
    return "\n".join(_ai_brief_idx_lines(series)
                     + [f"· {len(TIER_CFG)}档状态（T-1）：{gates_txt}"])


def _ai_brief_warm_async():
    """后台预热闸门缓存（幂等：构建中/TTL内不重复派线程）。"""
    now = time.time()
    if (_AIBRIEF_GATE["txt"] is not None
            and now - _AIBRIEF_GATE["ts"] < _AIBRIEF_GATE_TTL):
        return
    if _AIBRIEF_WARM["running"]:
        return
    if _AIBRIEF_WARM["ts"] and now - _AIBRIEF_WARM["ts"] < 60.0:
        return                      # 刚派过但还没结果，避免刷线程
    _AIBRIEF_WARM.update(ts=now, running=True)

    def work():
        try:
            _ai_market_brief_full()
        except Exception:
            log.exception("AI市场简报预热失败")
        finally:
            _AIBRIEF_WARM["running"] = False
    threading.Thread(target=work, daemon=True,
                     name="ai-brief-warm").start()


def ai_market_brief():
    """给AI的市场环境简报（**GUI主线程安全**）：指数均线位置/近段涨跌
    即时轻量计算；各档闸门只读后台预热缓存，冷缓存返回提示并自动派
    后台线程构建（v6.5.2热修②：不再于UI线程执行 tier_load_panel/特征，
    修复点【开始分析】卡死）。后台线程请改用 _ai_market_brief_full()。"""
    series = _ai_brief_series()
    lines = _ai_brief_idx_lines(series)
    now = time.time()
    if _AIBRIEF_GATE["txt"] is not None \
            and now - _AIBRIEF_GATE["ts"] < _AIBRIEF_GATE_TTL:
        gates_txt = _AIBRIEF_GATE["txt"]
    else:
        gates_txt = "各档闸门后台预热中（首次约1~3分钟，不影响分析）"
        _ai_brief_warm_async()
    lines.append(f"· {len(TIER_CFG)}档状态（T-1）：{gates_txt}")
    return "\n".join(lines)


def ai_choose_tier(model="", pref="均衡", timeout=60):
    """AI 在各风险档内选一档（按市场环境+用户风险偏好），失败回退 pref。
    返回 (tier, reason)。"""
    pref = pref if pref in TIER_CFG else "均衡"
    key = get_ai_key()
    if not key:
        return pref, "未配置 API Key，按配置风险偏好回退"
    prompt = (
        "你是量化组合风控官。下面是当前市场环境与各档策略定义：\n"
        f"{_ai_market_brief_full()}\n\n"
        "策略档位：\n"
        "· 稳健：全A动量+低波Top10（IC确认层+换仓缓冲带20+8%熔断），20日调仓，"
        "上证MA20闸门，长期持有低换手\n"
        "· 均衡：老稳健中期口径（动量+低波Top10+IC确认+缓冲带10+8%熔断），10日调仓，"
        "上证MA20闸门\n"
        "· 激进：板块轮动为主参考——选强势行业里的强势股，闸门以行业广度为主"
        "（大盘权重仅40%，阀门开得更久），Top5/10日调仓，允许涨停价买入（打板），"
        "波动最大、进攻性最强\n\n"
        f"用户风险偏好：{pref}（作为默认与锚定）。\n"
        "请判断当前市场环境最适合哪一档；可以偏离偏好，但必须给出一句理由。\n"
        "只输出一行严格 JSON（不要代码块、不要多余文字）："
        '{"tier": "稳健|均衡|激进", "reason": "不超过40字"}')
    try:
        text = deepseek_chat(key, prompt, model=model or AI_MODEL,
                             timeout=timeout, system=AI_SYSTEM_PROMPT,
                             session=_ai_session_id("tier", model or AI_MODEL))
        m = re.search(r'"tier"\s*:\s*"([^"]+)"', text or "")
        tier = m.group(1).strip() if m else ""
        r = re.search(r'"reason"\s*:\s*"([^"]*)"', text or "")
        reason = (r.group(1).strip() if r else "") or "AI 判断"
        if tier in TIER_CFG:
            return tier, reason
        return pref, f"AI 输出无法解析，回退 {pref}"
    except Exception as e:
        return pref, f"AI 选档失败，回退 {pref}（{e}）"


# ================= AI 工具取数（按需调用，不预塞全文） =================
# 仅 DeepSeek 官方接口（思考模式支持 tool calls）；其他网关回退完整上下文。

def _ai_tool_int(v, dflt, lo, hi):
    try:
        return max(lo, min(hi, int(float(v))))
    except (TypeError, ValueError):
        return dflt


def _ai_tool_f(v, nd=2):
    try:
        f = float(v)
        return f"{f:.{nd}f}" if math.isfinite(f) else "-"
    except (TypeError, ValueError):
        return "-"


def _ai_tool_pct(v, nd=2):
    try:
        return f"{float(v) * 100:.{nd}f}%"
    except (TypeError, ValueError):
        return "-"


def _ai_tool_spct(v, nd=2):
    try:
        return f"{float(v):+.{nd}f}%"
    except (TypeError, ValueError):
        return "-"


def _ai_tool_json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"),
                      default=str)


def _ai_tool_rows(res, days, end=None):
    code = res.get("full_code") or ""
    disp = res.get("disp_rows") or []
    rows = disp
    _end = str(end or "").strip()[:10]
    if days > len(disp) or (_end and disp
                            and _end < (disp[0].get("date") or "")):
        try:
            more = get_daily(code, min_bars=max(100, days)) or []
        except Exception:
            more = []
        if more:
            rows = more
            if disp and (disp[-1].get("date") or "") > \
                    (rows[-1].get("date") or ""):
                rows = list(rows) + [disp[-1]]
    if _end:
        rows = [r for r in rows if (r.get("date") or "") <= _end]
    return rows[-days:]


def _ai_tool_rows_code(code, days, end=None):
    try:
        rows = get_daily(code, min_bars=max(100, days)) or []
    except Exception:
        rows = []
    _end = str(end or "").strip()[:10]
    if _end:
        rows = [r for r in rows if (r.get("date") or "") <= _end]
    return rows[-days:]


def _ai_tool_positions(ctx, args):
    """持仓工具（v7.5.15）：读取交易记录插件实盘账户（本金/现金/持仓）。

    插件 ``account_context()`` 经 ctx["account"] 回调取得；联动关闭/
    未设本金时 available=False，按提示返回（不编造）。"""
    if not _ai_account_allowed():
        return _ai_tool_json({
            "available": False,
            "note": "未授权 AI 读取实盘持仓：设置→AI 接口→「实盘数据」勾选后才可用；"
                    "关闭时不会向任何第三方接口发送本金/持仓/成本价。"})
    get_acc = (ctx or {}).get("account")
    acc = None
    if callable(get_acc):
        try:
            acc = get_acc()
        except Exception:
            log.exception("读取账本持仓失败")
    if not acc or not acc.get("available"):
        return ("暂无可用持仓数据：交易记录插件未启用、联动已关闭或"
                "实盘本金未设置（右侧栏账本→本金填写后可用）。")
    lines = [f"账户 {acc.get('account')}（{acc.get('source')}）；"
             f"本金 ¥{float(acc.get('capital') or 0):,.0f}，"
             f"现金 ¥{float(acc.get('cash') or 0):,.2f}，"
             f"市值 ¥{float(acc.get('market_value') or 0):,.2f}",
             f"最新交易日 {acc.get('as_of') or '-'}；"
             f"账本最后记录日 {acc.get('last_record_date') or '-'}"]
    positions = acc.get("positions") or {}
    if not positions:
        lines.append("当前无持仓。")
    else:
        lines.append("代码,名称,持仓,成本价,现价,市值,浮动盈亏,盈亏%,最新交易日买入")
        for code, p in positions.items():
            lines.append(
                f"{code},{p.get('name')},{p.get('volume')},"
                f"{_ai_tool_f(p.get('avg_cost'), 3)},"
                f"{_ai_tool_f(p.get('last_price'), 3)},"
                f"{_ai_tool_f(p.get('market_value'), 2)},"
                f"{_ai_tool_f(p.get('pnl'), 2)},"
                f"{_ai_tool_f(p.get('pnl_pct'), 2)},"
                f"{p.get('today_buy') or 0}")
        lines.append(
            f"注：A股 T+1；today_buy=最新交易日({acc.get('as_of') or '-'})当天买入量，"
            ">0 则下一交易日才可卖；账本最后记录日早于最新交易日时 today_buy=0"
            "（持仓均可卖，不要误判为今日锁定）。")
    return "\n".join(lines)


def _ai_tool_kline(ctx, args):
    days = _ai_tool_int(args.get("days"), 60, 1, 240)
    code = str(args.get("code") or "").strip()
    cur = (ctx.get("res") or {}).get("full_code") or ""
    if code:
        try:
            code = normalize_code(code)
        except ValueError:
            return f"代码格式不对: {code}"
        rows = (_ai_tool_rows(ctx.get("res") or {}, days, args.get("end"))
                if code == cur
                else _ai_tool_rows_code(code, days, args.get("end")))
    else:
        code = cur
        rows = _ai_tool_rows(ctx.get("res") or {}, days, args.get("end"))
    if not rows:
        return f"无日K数据 {code}"
    out = [f"{code} 日K {rows[0]['date']}~{rows[-1]['date']} "
           f"共{len(rows)}根（列：日期,开,高,低,收,量）"]
    out.extend(
        f"{r['date']},{_ai_tool_f(r.get('open'))},"
        f"{_ai_tool_f(r.get('high'))},{_ai_tool_f(r.get('low'))},"
        f"{_ai_tool_f(r.get('close'))},{_ai_tool_f(r.get('vol'), 0)}"
        for r in rows)
    return "\n".join(out)


_AI_IND_COLS = {
    "ma": lambda ind: [(f"MA{k}", (ind.get("ma") or {}).get(k))
                       for k in sorted(ind.get("ma") or {})],
    "macd": lambda ind: [("DIF", ind.get("dif")), ("DEA", ind.get("dea")),
                         ("HIST", ind.get("mhist"))],
    "kdj": lambda ind: [("K", ind.get("k")), ("D", ind.get("d")),
                        ("J", ind.get("j"))],
    "rsi": lambda ind: [("RSI6", ind.get("rsi6")),
                        ("RSI12", ind.get("rsi12"))],
    "boll": lambda ind: [("UP", ind.get("boll_up")),
                         ("MID", ind.get("boll_mid")),
                         ("LOW", ind.get("boll_low"))],
    "adx": lambda ind: [("ADX", ind.get("adx")), ("PDI", ind.get("pdi")),
                        ("MDI", ind.get("mdi"))],
}


def _ai_build_ind(rows):
    """任意代码的指标序列（与 get_daily 行对齐）。"""
    closes = [r.get("close") for r in rows if r.get("close") is not None]
    ma = {n: sma_period(closes, n) for n in MA_COLORS}
    dif, dea, mhist = calc_macd(closes)
    k, d, j = calc_kdj(rows)
    rsi6 = calc_rsi(closes, INDP("RSI_SHORT"))
    rsi12 = calc_rsi(closes, INDP("RSI_LONG"))
    bmid, bup, blow = calc_boll(closes)
    pdi, mdi, adx = calc_adx(rows)
    return {"ma": ma, "dif": dif, "dea": dea, "mhist": mhist,
            "k": k, "d": d, "j": j, "rsi6": rsi6, "rsi12": rsi12,
            "boll_up": bup, "boll_mid": bmid, "boll_low": blow,
            "pdi": pdi, "mdi": mdi, "adx": adx}


def _ai_tool_indicators(ctx, args):
    res = ctx.get("res") or {}
    cur = res.get("full_code") or ""
    code = str(args.get("code") or "").strip()
    if code:
        try:
            code = normalize_code(code)
        except ValueError:
            return f"代码格式不对: {code}"
    else:
        code = cur
    days = _ai_tool_int(args.get("days"), 30, 1, 240)
    if code != cur:
        rows = _ai_tool_rows_code(code, max(days, 120))
        ind = _ai_build_ind(rows) if rows else {}
    else:
        rows = res.get("disp_rows") or []
        ind = res.get("ind") or {}
    if not rows or not ind:
        return f"无指标数据 {code}"
    names = [x.strip().lower() for x in
             str(args.get("names") or "ma,macd,kdj,rsi,boll,adx").split(",")
             if x.strip()]
    cols = []
    for nm in names:
        if nm == "vol":
            cols.append(("VOL", [r.get("vol") for r in rows]))
        elif nm in _AI_IND_COLS:
            cols.extend((h, arr) for h, arr in _AI_IND_COLS[nm](ind) if arr)
    if not cols:
        return "无可返回指标"
    n = min([len(rows)] + [len(a) for _, a in cols if a])
    out = [f"指标 {code}", "日期," + ",".join(h for h, _ in cols)]
    for i in range(max(0, n - days), n):
        vals = [_ai_tool_f((a[i] if a and i < len(a) else None), 3)
                for _, a in cols]
        out.append(f"{rows[i]['date']}," + ",".join(vals))
    return "\n".join(out)


def _ai_tool_prediction(ctx, args):
    res = ctx.get("res") or {}
    tp = res.get("t_pred") or {}
    sm = res.get("samples") or []
    vals = [s.get("n1_cl") for s in sm if s.get("n1_cl") is not None]
    vs = sorted(vals)
    stats = {
        "n": len(vals),
        "avg_n1_pct": round(sum(vals) / len(vals) * 100, 2) if vals else None,
        "up_rate_pct": (round(len([v for v in vals if v > 0]) / len(vals)
                              * 100, 1) if vals else None),
        "n1_p25_pct": (round(vs[len(vs) // 4] * 100, 2)
                       if len(vs) >= 4 else None),
        "n1_p75_pct": (round(vs[(len(vs) * 3) // 4] * 100, 2)
                       if len(vs) >= 4 else None),
    }
    multi = []
    for d in (res.get("multi_pred") or []):
        try:
            multi.append({
                "label": d.get("label"),
                "cl50": round(d["cl"][50], 2),
                "hi75": round(d["hi"][75], 2),
                "lo25": round(d["lo"][25], 2),
                "up_prob": round(d.get("up_prob") or 0, 3),
                "cum_cl_pct": round((d.get("cum_cl") or 0) * 100, 2),
                "cum_hi_pct": round((d.get("cum_hi") or 0) * 100, 2),
                "cum_lo_pct": round((d.get("cum_lo") or 0) * 100, 2),
                "price_cl": round(d.get("price_cl") or 0, 2),
                "price_hi": round(d.get("price_hi") or 0, 2),
                "price_lo": round(d.get("price_lo") or 0, 2),
            })
        except (KeyError, TypeError):
            continue
    return _ai_tool_json({
        "anchor": res.get("anchor"),
        "next_label": res.get("next_label"),
        "today_close": tp.get("cl"),
        "today_up_prob": tp.get("up_prob"),
        "today_up_prob_source": tp.get("prob_source"),
        "today_up_prob_date": tp.get("prob_date"),
        "next_day": res.get("pred"),
        "t5": res.get("t5_pred"),
        "multi_day_note": ("最高/最低为 1..N 日路径累计 P75/P25；"
                           "hi75/lo25 为单日分位"),
        "multi_day": multi,
        "ghosts": res.get("ghosts"),
        "sample_stats": stats,
    })


def _ai_tool_samples(ctx, args):
    res = ctx.get("res") or {}
    limit = _ai_tool_int(args.get("limit"), 10, 1, 30)
    rows = (res.get("samples") or [])[:limit]
    out = ["T日,T+1日,次日%,T+2%,T+3%,缺口%,量比,相似度,权重,量能状态"]
    for s in rows:
        out.append(",".join([
            str(s.get("t_date") or ""), str(s.get("n1_date") or ""),
            _ai_tool_pct(s.get("n1_cl")), _ai_tool_pct(s.get("n2_cl")),
            _ai_tool_pct(s.get("n3_cl")), _ai_tool_pct(s.get("gap")),
            _ai_tool_f(s.get("vr"), 2),
            _ai_tool_f(s.get("similarity_score"), 3),
            _ai_tool_f(s.get("weight"), 2), str(s.get("regime") or ""),
        ]))
    return "\n".join(out) if len(out) > 1 else "无相似样本"


def _ai_tool_market(ctx, args):
    res = ctx.get("res") or {}
    try:
        brief = _ai_market_brief_full()
    except Exception as e:
        brief = f"市场简报构建失败: {e}"
    head = (f"上证今日 {_ai_tool_spct(res.get('idx_chg_today'))}；"
            f"板块 {res.get('sector_name') or '-'} "
            f"{_ai_tool_spct(res.get('sector_chg_today'))}；"
            f"量比 {_ai_tool_f(res.get('vr_now'), 2)}"
            f"（{res.get('cur_regime') or '-'}）")
    return head + "\n" + brief


def _ai_tool_chips(ctx, args):
    res = ctx.get("res") or {}
    out = []
    cp = res.get("chips")
    if cp:
        out.append(
            f"筹码：平均成本{_ai_tool_f(cp.get('avg_cost'))} "
            f"获利盘{_ai_tool_f((cp.get('profit') or 0) * 100, 0)}% "
            f"90%区间{_ai_tool_f(cp.get('p5'))}~{_ai_tool_f(cp.get('p95'))}"
            + (f" 支撑{_ai_tool_f(cp.get('sup'))}" if cp.get("sup") else "")
            + (f" 压力{_ai_tool_f(cp.get('res'))}" if cp.get("res") else ""))
    act = res.get("action")
    if act:
        items = "; ".join(f"{lab}{sc:+d}({note})"
                          for lab, sc, note in (act.get("items") or []))
        out.append(f"多维评分 {int(act.get('score') or 0):+d} "
                   f"{act.get('verdict')} [{items}]")
    sigs = res.get("signals") or []
    if sigs:
        out.append("近期信号：" + "; ".join(
            f"{d}[{t}]{x}" for _, d, t, x in sigs[-12:]))
    bt = res.get("bt_stats") or {}
    if bt:
        _drop = ("curve", "trades_list", "trades_lev", "detail", "train",
                 "long", "short", "combined")
        clean = {k: v for k, v in bt.items() if k not in _drop}
        for _side in ("long", "short", "combined"):
            _m = bt.get(_side)
            if isinstance(_m, dict):
                clean[_side] = {k: v for k, v in _m.items()
                                if k not in ("curve", "trades_list", "trades_lev",
                                             "detail", "train", "val")}
        out.append("回测统计：" + _ai_tool_json(clean))
    if res.get("band_note"):
        out.append("波段：" + str(res.get("band_note")))
    return "\n".join(out) or "无筹码/评分数据"


def _ai_tool_fundamentals(ctx, args):
    res = ctx.get("res") or {}
    full = res.get("full_code") or ""
    rows = fetch_f10_metrics(full, periods=8)
    out = ["\n".join(fundamentals_summary(full, rows)),
           "报告期,营收亿,营收同比%,净利亿,净利同比%,扣非同比%,EPS,ROE%,"
           "毛利率%,净利率%,负债率%"]
    for r in rows[:8]:
        out.append(",".join([
            str(r.get("date_name") or r.get("notice") or "")[:10],
            _ai_tool_f((r.get("rev") or 0) / 1e8),
            _ai_tool_f(r.get("rev_yoy")),
            _ai_tool_f((r.get("np") or 0) / 1e8),
            _ai_tool_f(r.get("np_yoy")), _ai_tool_f(r.get("kf_yoy")),
            _ai_tool_f(r.get("eps"), 3), _ai_tool_f(r.get("roe")),
            _ai_tool_f(r.get("gm")), _ai_tool_f(r.get("nm")),
            _ai_tool_f(r.get("debt")),
        ]))
    return "\n".join(out)


def _ai_tool_intraday(ctx, args):
    code = str(args.get("code") or "").strip()
    if code:
        try:
            code = normalize_code(code)
        except ValueError:
            return f"代码格式不对: {code}"
    else:
        code = (ctx.get("res") or {}).get("full_code") or ""
    interval = _minute_interval(str(args.get("interval") or "1m").strip())
    label = _MINUTE_INTERVALS[interval][0]
    try:
        data = fetch_minute_lines(code, interval)
    except Exception as e:
        return f"分时获取失败 {code}: {e}"
    rows = data.get("rows") or []
    vols = data.get("vols") or []
    avg = data.get("avg") or []
    points = _ai_tool_int(args.get("points"), 60, 10, 240)
    out = [f"{label}K {code} {data.get('day') or '-'} 昨收 "
           f"{_ai_tool_f(data.get('prev_close'))}"
           "（时间,价格,均价,周期量）"]
    for i in range(max(0, len(rows) - points), len(rows)):
        row = rows[i]
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            t, px = row[0], row[1]
        elif isinstance(row, dict):
            t, px = (row.get("t") or row.get("time")), row.get("price")
        else:
            continue
        out.append(f"{t},{_ai_tool_f(px)},"
                   f"{_ai_tool_f(avg[i] if i < len(avg) else None)},"
                   f"{_ai_tool_f(vols[i] if i < len(vols) else None, 0)}")
    return "\n".join(out) if len(out) > 1 else f"无分时数据 {code}"


def _ai_tool_strategy(ctx, args):
    res = ctx.get("res") or {}
    strat = res.get("strategy") or {}
    return _ai_tool_json({
        "algo": strat.get("algo"), "mode": strat.get("mode"),
        "label": strat.get("label"), "params": strat.get("params"),
        "train": strat.get("train"), "val": strat.get("val"),
        "recent": strat.get("recent"),
        "risk_mode": res.get("risk_mode"), "sel_algo": res.get("sel_algo"),
        "band_fit": res.get("band_fit"),
        "band_score": res.get("band_score"),
        "band_note": res.get("band_note"),
    })


def _ai_tool_news(ctx, args):
    search_on = ctx.get("search")
    if search_on is None:
        search_on = _ai_web_search_enabled()
    if not search_on:
        return "联网检索已在本次会话关闭。"
    q = str(args.get("query") or "").strip()[:128]
    count = _ai_tool_int(args.get("count"), 5, 1, 10)
    days = _ai_tool_int(args.get("days"), 30, 1, 90)
    if not q:
        txt = ctx.get("news")
        if txt is None:
            txt = ai_stock_news(ctx.get("code") or "", ctx.get("name") or "",
                                enabled=bool(search_on))
        return txt or "（近30天未检索到相关资讯）"
    key = get_ai_key()
    # 非官方网关（opencode-go 等）走 quant 多引擎检索，不再一律拒绝
    try:
        rs = deepseek_search(key, q, count=count, days=days,
                             engines=AI_SEARCH_ENGINES)
        if rs and isinstance(ctx.get("usage"), dict):
            ctx["usage"]["search_calls"] = int(
                ctx["usage"].get("search_calls", 0)) + 1
        return _fmt_search_results(rs, limit=count) or "（未检索到结果）"
    except Exception as e:
        return f"联网检索失败: {e}"


def _ai_tool_show_table(ctx, args):
    """在 AI 窗口单独渲染一张统计表（结构化事件，不进模型上下文）。"""
    title = str(args.get("title") or "统计表")[:40]
    cols = [str(x)[:30] for x in (args.get("columns") or [])][:20]
    rows = []
    for r in (args.get("rows") or [])[:200]:
        if isinstance(r, (list, tuple)):
            rows.append([str(x)[:80] for x in r][:len(cols)])
    if not cols or not rows:
        return "表格为空：需要 columns 与 rows。"
    table = {"title": title, "columns": cols, "rows": rows}
    cb = ctx.get("on_table")
    if callable(cb):
        try:
            cb(table)
        except Exception:
            log.exception("AI统计表回调失败(忽略)")
    md = ("| " + " | ".join(cols) + " |\n| "
          + " | ".join(["---"] * len(cols)) + " |\n")
    for r in rows[:20]:
        md += "| " + " | ".join(r) + " |\n"
    return "已生成统计表并在界面单独展示。\n" + md


_AI_EXT_CACHE = {}
_AI_EXT_LOCK = threading.Lock()
_AI_EXT_TTL = 900


def _ai_ext_query(q, days):
    q = (q or "").strip()[:100]
    if "after:" in q or "before:" in q:
        return q
    since = (datetime.date.today()
             - datetime.timedelta(days=max(1, days))).isoformat()
    return f"{q} after:{since}"


def _ai_tool_external(ctx, args):
    """外部宏观/地缘环境：DeepSeek 官方 Search 或 quant 多引擎检索。"""
    search_on = ctx.get("search")
    if search_on is None:
        search_on = _ai_web_search_enabled()
    if not search_on:
        return "联网检索已在本次会话关闭。"
    key = get_ai_key()
    # 非官方网关（opencode-go 等）走 quant 多引擎检索，不再一律拒绝
    q = str(args.get("query") or "").strip()[:128]
    days = _ai_tool_int(args.get("days"), 7, 1, 30)
    count = _ai_tool_int(args.get("count"), 10, 5, 15)
    ck = (q or "__default__", days, count)
    now = time.time()
    with _AI_EXT_LOCK:
        hit = _AI_EXT_CACHE.get(ck)
        if hit and now - hit.get("ts", 0) < _AI_EXT_TTL:
            return hit.get("txt", "")
    if q:
        queries = [(f"聚焦：{q[:24]}", _ai_ext_query(q, days))]
    else:
        queries = [
            ("全球市场/商品",
             _ai_ext_query("黄金 原油 美股 港股 A股 美元 美债 最新 走势 宏观",
                           days)),
            ("地缘政治/特朗普",
             _ai_ext_query("特朗普 最新 政策 关税 地缘政治 市场影响", days)),
        ]
    sections = []
    seen = set()
    n_ok = 0
    # 无聚焦词时用完整 quant 栈（含 WSJ/Investing 财经 RSS 最新流）；
    # 有聚焦词则只走按检索词过滤的搜索引，避免无关财经头条混入。
    engines = AI_SEARCH_ENGINES if q else AI_SEARCH_MACRO_ENGINES
    for title, query in queries:
        try:
            rs = deepseek_search(key, query, count=count, days=days,
                                 engines=engines)
        except Exception as e:
            sections.append(f"【{title}】检索失败: {e}")
            continue
        uniq = []
        for r in rs or []:
            k = ((r.get("title") or "") + "|" + (r.get("url") or ""))
            if k in seen:
                continue
            seen.add(k)
            uniq.append(r)
        if not uniq:
            sections.append(f"【{title}】近{days}天未检索到结果")
            continue
        n_ok += 1
        txt = _fmt_search_results(uniq, limit=count)
        if txt:
            sections.append(f"【{title}】\n{txt}")
    if n_ok and isinstance(ctx.get("usage"), dict):
        ctx["usage"]["search_calls"] = int(
            ctx["usage"].get("search_calls", 0)) + n_ok
    out = f"联网搜索（近{days}天）\n" + "\n\n".join(sections)
    with _AI_EXT_LOCK:
        _AI_EXT_CACHE[ck] = {"ts": now, "txt": out}
        if len(_AI_EXT_CACHE) > 100:
            for k in [k for k, v in _AI_EXT_CACHE.items()
                      if now - v.get("ts", 0) > _AI_EXT_TTL]:
                _AI_EXT_CACHE.pop(k, None)
    return out


def _ai_tool_etf(ctx, args):
    code = str(args.get("code") or "").strip()
    if code:
        try:
            full = normalize_code(code)
        except ValueError:
            return f"代码格式不对: {code}"
    else:
        full = (ctx.get("res") or {}).get("full_code") or ""
    if not full or _market_of(full) != "cn" or not _is_etf(full):
        return "当前不是 ETF/LOF；可传 code 指定，如 510300。"
    limit = _ai_tool_int(args.get("limit"), 20, 5, 50)
    try:
        meta, rows = etf_constituent_perf(full, limit)
    except Exception as e:
        return f"ETF成分股获取失败 {full}: {e}"
    cols = ["代码", "名称", "权重%", "现价", "当日%", "5日%", "20日%",
            "量比"]
    trows = []
    for r in rows:
        trows.append([
            r.get("code") or "", r.get("name") or "",
            _ai_tool_f(r.get("weight")), _ai_tool_f(r.get("price")),
            _ai_tool_spct(r.get("chg")), _ai_tool_spct(r.get("ret5")),
            _ai_tool_spct(r.get("ret20")), _ai_tool_f(r.get("vr")),
        ])
    title = (f"{meta['name']} 成分股 · {meta['period']} {meta['date']} "
             f"（前{meta['shown']}大权重）")
    cb = ctx.get("on_table")
    if callable(cb):
        try:
            cb({"title": title, "columns": cols, "rows": trows})
        except Exception:
            log.exception("ETF成分股表格回传失败(忽略)")
    latest = ""
    if (meta.get("latest_period")
            and meta.get("latest_period") != meta.get("period")):
        latest = (f"；最新季报 {meta['latest_period']} "
                  f"{meta.get('latest_date') or ''} 仅前"
                  f"{meta.get('latest_count', 0)}")
    header = (f"ETF {meta['name']} ({meta['code']}) 成分股：完整持仓 "
              f"{meta['period']} {meta['date']} 共{meta['total']}只{latest}。"
              f"展示前{meta['shown']}大权重"
              f"（合计{meta['weight_sum']:.2f}%）。")
    summary = (f"前{meta['shown']}大加权当日 "
               f"{_ai_tool_spct(meta.get('weighted_chg'))}"
               f" · 上涨{meta['up']}/下跌{meta['down']}")
    lines = [header, summary, "序号," + ",".join(cols)]
    for i, r in enumerate(trows, 1):
        lines.append(str(i) + "," + ",".join(r))
    return "\n".join(lines)


def _ai_user_lines_txt(res, limit=16):
    """用户手动画线的紧凑文字摘要（给 AI 首轮上下文）。"""
    res = res or {}
    items = res.get("user_lines") or []
    if not items:
        return ""
    rows = res.get("disp_rows") or []
    idx = {r.get("date"): i for i, r in enumerate(rows)}
    out = ["【用户手动画线（只读；代表用户关注的支撑/压力/趋势）】"]
    shown = items[-max(1, int(limit)):]
    for it in shown:
        try:
            a, b = it.get("a") or {}, it.get("b") or {}
            da, db = str(a.get("date") or ""), str(b.get("date") or "")
            pa, pb = float(a.get("price")), float(b.get("price"))
        except (TypeError, ValueError, AttributeError):
            continue
        if it.get("kind") == "rect":
            lo, hi = sorted((pa, pb))
            w = (hi / lo - 1) * 100 if lo > 0 else 0
            out.append(f"- 方框：{da} ~ {db}，价格 {lo:.2f}~{hi:.2f}"
                       f"（宽度{w:.1f}%）")
        else:
            chg = (pb / pa - 1) * 100 if pa > 0 else 0
            direction = ("上升" if chg > 0.5
                         else ("下降" if chg < -0.5 else "水平"))
            ia, ib = idx.get(da[:10]), idx.get(db[:10])
            span = (f"，{abs(ib - ia)}个交易日" if ia is not None
                    and ib is not None else "")
            out.append(f"- 直线（{direction}）：{da} {pa:.2f} → {db} "
                       f"{pb:.2f}（{chg:+.1f}%{span}）")
    if len(items) > len(shown):
        out.append(f"（共{len(items)}条，仅列最近{len(shown)}条）")
    out.append("请结合这些线分析；不要删除或覆盖用户画线。")
    return "\n".join(out)


def _ai_tool_user_lines(ctx, args):
    """返回用户手动画线（日期+价格），供 AI 判断用户关注位。"""
    res = (ctx or {}).get("res") or {}
    items = res.get("user_lines") or []
    return _ai_tool_json({
        "code": res.get("full_code") or "",
        "count": len(items),
        "items": items,
        "summary": _ai_user_lines_txt(res, limit=40),
    })


def _ai_tool_order_book(ctx, args):
    """order book tool: five levels + auction + price/prev_close."""
    res = (ctx or {}).get("res") or {}
    code = (args or {}).get("code") or res.get("full_code") or ""
    if not code:
        return _ai_tool_json({"error": "缺少代码：请先分析一只股票"})
    full = normalize_code(str(code))
    d = fetch_order_book(full, ttl=3) or {}
    out = {
        "code": d.get("code") or full, "name": d.get("name") or "",
        "price": d.get("price"), "prev_close": d.get("prev_close"),
        "open": d.get("open"), "phase": d.get("phase") or "",
        "bids": [{"price": p, "vol": v} for p, v in (d.get("bids") or [])],
        "asks": [{"price": p, "vol": v} for p, v in (d.get("asks") or [])],
        "bid_vol": d.get("bid_vol"), "ask_vol": d.get("ask_vol"),
        "note": "vol 单位为手；休市时可能为空/为最近快照。",
    }
    return _ai_tool_json(out)


_LIMIT_STATS_CACHE = {"t": 0.0, "v": None}


def market_limit_stats(ttl=300):
    """A股最新交易日涨停/跌停家数（本地库近似口径：|涨跌|≥9.8%）。

    主板 10% / 创业板科创板 20% / 北交所 30% 未分离，仅作情绪参考；
    5 分钟缓存。返回 {date, up_limit, down_limit, stocks, note}。"""
    now = time.time()
    hit = _LIMIT_STATS_CACHE
    if hit["v"] is not None and now - hit["t"] < ttl:
        return hit["v"]
    try:
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT date, COUNT(*) FROM daily_bars GROUP BY date "
                "ORDER BY date DESC LIMIT 2").fetchall()
            if len(rows) < 2:
                return None
            d1, d0 = rows[0][0], rows[1][0]
            cur = dict(conn.execute(
                "SELECT code, close FROM daily_bars WHERE date=?", (d1,)))
            prev = dict(conn.execute(
                "SELECT code, close FROM daily_bars WHERE date=?", (d0,)))
    except Exception:
        log.exception("涨跌停统计失败")
        return None
    up = down = total = 0
    for code, c in cur.items():
        p = prev.get(code)
        if not p or not c or p <= 0:
            continue
        if code.startswith(("sh000", "sz399", "sh950", "bj")):
            continue
        try:
            if _is_etf(code):
                continue
        except Exception:
            pass
        chg = (c / p - 1) * 100
        total += 1
        if chg >= 9.8:
            up += 1
        elif chg <= -9.8:
            down += 1
    v = {"date": d1, "up_limit": up, "down_limit": down,
         "stocks": total,
         "note": "|涨跌|≥9.8% 近似（主板10%/双创20%/北交所30%未分离）"}
    _LIMIT_STATS_CACHE.update(t=now, v=v)
    return v


# ---- v7.5.87：Fuyao 新数据 AI Agent 工具（热力图/行业强度/涨停情绪/
# 热股雷达/龙虎榜/自选异动）。统一紧凑输出 + 短缓存，避免一轮内重复请求
# 与 token 膨胀；未配置 Fuyao Key 时返回明确不可用提示（可回退本地口径）。 ----
_AI_FY_CACHE = {}
_AI_FY_LOCK = threading.Lock()


def _ai_fy_cached(key, ttl, fn):
    now = time.time()
    with _AI_FY_LOCK:
        hit = _AI_FY_CACHE.get(key)
        if hit and now - hit[0] < max(1.0, float(ttl)):
            return hit[1]
    val = fn()
    with _AI_FY_LOCK:
        _AI_FY_CACHE[key] = (time.time(), val)
        if len(_AI_FY_CACHE) > 64:
            cut = time.time() - 900
            for k in list(_AI_FY_CACHE):
                if _AI_FY_CACHE[k][0] < cut:
                    _AI_FY_CACHE.pop(k, None)
    return val


def _ai_r(v, nd=2):
    try:
        f = float(v)
        return round(f, nd) if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _ai_fy_unavailable():
    return ("未配置 Fuyao API Key（设置→数据源填写 fuyao_api_key 或环境变量 "
            "FUYAO_API_KEY），该数据不可用；不要编造，可改用 get_market_overview "
            "或 get_market_heatmap(period=5d/20d) 等本地数据。")


def _ai_fy_limit_brief(lo, limit=12, pool="all"):
    lo = lo or {}
    st = lo.get("stats") or {}
    exact = st.get("exact_boards") or []
    try:
        max_board = max((int(x.get("board_num") or 0) for x in exact),
                        default=0)
    except Exception:
        max_board = 0
    seal = st.get("seal_rate")
    boards = []
    for b in st.get("page_boards") or []:
        pr = b.get("promotion_rate")
        boards.append({
            "level": b.get("board_level"),
            "count": b.get("stock_count"),
            "promotion_pct": (_ai_r(float(pr) * 100, 1)
                              if pr is not None else None),
        })
    out = {
        "trade_date": lo.get("trade_date") or st.get("trade_date"),
        "limit_up": st.get("limit_up_stock_count"),
        "broken": st.get("open_stock_count"),
        "touched_limit_up": st.get("touched_limit_up_stock_count"),
        "seal_rate_pct": (_ai_r(float(seal) * 100, 1)
                          if seal is not None else None),
        "max_board": max_board,
        "promotion": boards,
    }
    if pool in ("all", "up"):
        rows = []
        for it in ((lo.get("up") or {}).get("item") or [])[:limit]:
            rows.append({
                "code": str(it.get("thscode") or "").split(".")[0],
                "name": it.get("name"),
                "board": (it.get("continue_day_text")
                          or it.get("continue_day_cnt")),
                "time": it.get("limit_up_time"),
                "seal_money_yi": _ai_r(
                    float(it.get("seal_money") or 0) / 1e8, 2),
                "open_times": it.get("open_times"),
                "reason": str(it.get("limit_up_reason") or "")[:60],
            })
        out["up"] = rows
        out["up_count"] = len(((lo.get("up") or {}).get("item") or []))
    if pool in ("all", "break"):
        rows = []
        for it in ((lo.get("break") or {}).get("item") or [])[:limit]:
            rows.append({
                "code": str(it.get("thscode") or "").split(".")[0],
                "name": it.get("name"),
                "chg_pct": _ai_r(it.get("price_change_ratio_pct")),
                "open_times": it.get("open_times"),
                "first_seal": it.get("first_seal_time"),
                "last_seal": it.get("last_seal_time"),
                "turnover_yi": _ai_r(
                    float(it.get("turnover") or 0) / 1e8, 2),
                "turnover_pct": _ai_r(it.get("turnover_ratio_pct")),
            })
        out["break"] = rows
    if pool in ("all", "down"):
        rows = []
        for it in ((lo.get("down") or {}).get("item") or [])[:limit]:
            rows.append({
                "code": str(it.get("thscode") or "").split(".")[0],
                "name": it.get("name"),
                "chg_pct": _ai_r(it.get("price_change_ratio_pct")),
                "first_limit": it.get("first_limit_time"),
                "last_limit": it.get("last_limit_time"),
                "turnover_pct": _ai_r(it.get("turnover_ratio_pct")),
            })
        out["down"] = rows
    if pool in ("all", "ladder"):
        days = sorted(((lo.get("ladder") or {}).get("item") or []),
                      key=lambda x: str(x.get("date") or ""), reverse=True)
        ladder = []
        for day in days[:3]:
            bd = {}
            for key, label in (("two_board", "2板"), ("three_board", "3板"),
                               ("four_board", "4板"), ("five_board", "5板"),
                               ("six_board", "6板"),
                               ("seven_over", "7板+")):
                arr = (day.get("boards") or {}).get(key) or []
                if not arr:
                    continue
                bd[label] = {
                    "count": len(arr),
                    "names": [str(x.get("name") or x.get("ticker") or "")
                              for x in arr[:10]],
                }
            if bd:
                ladder.append({"date": day.get("date"), "boards": bd})
        out["ladder"] = ladder
    return out


def _ai_fy_hot_rows(data, key, n):
    rows = []
    for it in ((data.get(key) or {}).get("item") or [])[:n]:
        th = str(it.get("thscode") or "").upper()
        rows.append({
            "rank": it.get("rank"),
            "code": it.get("ticker")
            or (_fuyao_code_from_thscode(th) or "")[2:],
            "name": it.get("name"),
            "heat": it.get("heat"),
            "rank_change": it.get("rank_change"),
            "trend": it.get("rank_trend"),
        })
    return rows


def _ai_tool_market_heatmap(ctx, args):
    """全市场/自选热力图：行业涨跌聚合 + 摘要 + 行业/个股明细。"""
    period = str(args.get("period") or "day").lower()
    if period not in ("day", "5d", "20d"):
        period = "day"
    scope = str(args.get("scope") or "all").lower()
    if scope not in ("all", "watch"):
        scope = "all"
    codes = None
    if scope == "watch":
        get_w = (ctx or {}).get("watchlist")
        codes = []
        if callable(get_w):
            try:
                codes = list(get_w() or [])
            except Exception:
                codes = []
        if not codes:
            return _ai_tool_json({
                "available": False,
                "note": "自选池为空：请先在左侧自选池添加 A 股，或用 scope=all。"})
    if period == "day" and not _fuyao_ready():
        return _ai_tool_json({
            "available": False,
            "note": "当日热力图需 Fuyao API Key（设置→数据源）；无 Key 可用 "
                    "period=5d/20d 走本地全市场日K，或 get_industry_strength。"})
    try:
        data = fetch_fuyao_heatmap(period, codes=codes)
    except Exception as e:
        return _ai_tool_json({
            "available": False, "note": f"热力图获取失败: {str(e)[:160]}"})
    summ = data.get("summary") or {}
    out = {
        "period": data.get("period"), "date": data.get("date"),
        "source": data.get("source"), "scope": data.get("scope"),
        "summary": {
            "n": summ.get("n"), "up": summ.get("up"),
            "down": summ.get("down"), "flat": summ.get("flat"),
            "avg_pct": _ai_r(summ.get("avg")),
            "median_pct": _ai_r(summ.get("median")),
            "turnover_yi": (_ai_r(float(summ.get("turnover") or 0) / 1e8, 1)
                            if summ.get("turnover") is not None else None),
            "limit_up_approx": summ.get("limit_up_approx"),
            "limit_down_approx": summ.get("limit_down_approx"),
        },
    }

    def _stk(x):
        return {
            "code": x.get("ticker") or x.get("code"),
            "name": x.get("name"),
            "price": _ai_r(x.get("price")),
            "chg_pct": _ai_r(x.get("chg")),
            "mktcap_yi": _ai_r(float(x.get("mktcap") or 0) / 1e8, 1),
        }

    def _sec(g, detail=False):
        o = {
            "name": g.get("name"), "rank_by_mktcap": g.get("rank"),
            "count": g.get("count"),
            "chg_cap_pct": _ai_r(g.get("chg_cap")),
            "chg_eq_pct": _ai_r(g.get("chg_eq")),
            "breadth_pct": _ai_r(g.get("breadth"), 1),
            "up": g.get("up"), "down": g.get("down"),
            "mktcap_yi": _ai_r(float(g.get("mktcap") or 0) / 1e8, 0),
        }
        if detail:
            its = g.get("items") or []
            o["top_by_cap"] = [
                _stk(x) for x in sorted(
                    its, key=lambda x: -(x.get("mktcap") or 0))[:8]]
            o["top_gainers"] = [
                _stk(x) for x in sorted(
                    its, key=lambda x: -(x.get("chg") or 0))[:5]]
            o["top_losers"] = [
                _stk(x) for x in sorted(
                    its, key=lambda x: (x.get("chg") or 0))[:5]]
        return o

    sectors = data.get("sectors") or []
    if scope == "watch":
        top = _ai_tool_int(args.get("top"), 20, 1, 50)
        items = sorted(data.get("items") or [],
                       key=lambda x: -(x.get("chg") or 0))
        out["items"] = [dict(_stk(x), industry=x.get("industry"))
                        for x in items[:top]]
    else:
        top = _ai_tool_int(args.get("top"), 10, 1, 30)
        ranked = sorted(sectors, key=lambda g: -(g.get("chg_cap") or 0))
        out["sectors_strong"] = [_sec(g) for g in ranked[:top]]
        out["sectors_weak"] = [
            _sec(g) for g in sorted(
                sectors, key=lambda g: (g.get("chg_cap") or 0))[:top]]
        sect_arg = str(args.get("sector") or "").strip()
        if sect_arg:
            s_l = sect_arg.lower()
            matches = [g for g in sectors
                       if s_l in str(g.get("name") or "").lower()]
            if not matches:
                out["sector_note"] = (
                    f"未找到行业「{sect_arg}」；可参考 sectors_strong/"
                    "sectors_weak 中的行业名称重试")
            else:
                out["sector_detail"] = [
                    _sec(g, detail=True) for g in matches[:2]]
        else:
            out["sectors_by_cap_top"] = [
                _sec(g) for g in sectors[:min(8, len(sectors))]]
    cur = str((ctx or {}).get("res", {}).get("full_code") or "")
    try:
        ind_cur = ((_a_share_meta_map().get(cur) or {}).get("industry")
                   if cur else "")
    except Exception:
        ind_cur = ""
    if ind_cur:
        hit = next((g for g in sectors if g.get("name") == ind_cur), None)
        if hit:
            out["current_industry"] = _sec(hit)
    return _ai_tool_json(out)


def _ai_tool_industry_strength(ctx, args):
    """行业强度矩阵（本地全市场日K等权）：强势/弱势行业 + 选中行业明细。"""
    top = _ai_tool_int(args.get("top"), 10, 1, 30)
    try:
        data = fetch_industry_strength()
    except Exception as e:
        return _ai_tool_json({
            "available": False, "note": f"行业强度获取失败: {str(e)[:160]}"})
    mkt = data.get("market") or {}
    inds = data.get("industries") or []

    def _stk(s):
        return {
            "code": s.get("code"), "name": s.get("name"),
            "price": _ai_r(s.get("price")),
            "chg_pct": _ai_r(s.get("chg")),
            "ret5_pct": _ai_r(s.get("ret5")),
            "ret20_pct": _ai_r(s.get("ret20")),
            "mktcap_yi": _ai_r(float(s.get("mktcap") or 0) / 1e8, 1),
        }

    def _ind(row, detail=False):
        o = {
            "name": row.get("name"), "rank": row.get("rank"),
            "strength": _ai_r(row.get("strength"), 1),
            "chg_pct": _ai_r(row.get("chg")),
            "ret5_pct": _ai_r(row.get("ret5")),
            "ret20_pct": _ai_r(row.get("ret20")),
            "excess20_pp": _ai_r(row.get("excess20")),
            "accel_pp": _ai_r(row.get("accel")),
            "breadth_pct": _ai_r(row.get("breadth"), 1),
            "count": row.get("count"),
            "mktcap_yi": _ai_r(float(row.get("mktcap") or 0) / 1e8, 0),
        }
        heat = row.get("heat") or []
        hv = next((x for x in reversed(heat) if x is not None), None)
        o["heat_z_latest"] = _ai_r(hv)
        if detail:
            cv = [x for x in (row.get("curve") or []) if x is not None]
            if len(cv) >= 2 and cv[0]:
                o["curve_ret_pct"] = _ai_r((cv[-1] / cv[0] - 1) * 100)
            o["heat_5d"] = [_ai_r(x) for x in heat[-5:]]
            o["stocks_top_by_cap"] = [
                _stk(s) for s in (row.get("stocks") or [])[:12]]
        return o

    out = {
        "date": data.get("date"), "source": data.get("source"),
        "market": {
            "ret5_pct": _ai_r(mkt.get("ret5")),
            "ret20_pct": _ai_r(mkt.get("ret20")),
            "breadth_pct": _ai_r(mkt.get("breadth"), 1),
            "up": mkt.get("up"), "n": mkt.get("n"),
            "top3_share_pct": _ai_r(mkt.get("top3_share"), 1),
        },
        "industries_strong": [_ind(x) for x in inds[:top]],
        "industries_weak": [_ind(x) for x in list(reversed(inds))[:min(top, 10)]],
    }
    ind_arg = str(args.get("industry") or "").strip()
    if ind_arg:
        s_l = ind_arg.lower()
        matches = [x for x in inds
                   if s_l in str(x.get("name") or "").lower()]
        if matches:
            out["industry_detail"] = [
                _ind(x, detail=True) for x in matches[:2]]
        else:
            out["industry_note"] = (
                f"未找到行业「{ind_arg}」；可参考 industries_strong/"
                "industries_weak 中的行业名称重试")
    cur = str((ctx or {}).get("res", {}).get("full_code") or "")
    try:
        ind_cur = ((_a_share_meta_map().get(cur) or {}).get("industry")
                   if cur else "")
    except Exception:
        ind_cur = ""
    if ind_cur:
        hit = next((x for x in inds if x.get("name") == ind_cur), None)
        if hit:
            out["current_industry"] = _ind(hit)
    return _ai_tool_json(out)


def _ai_tool_limit_overview(ctx, args):
    """Fuyao 涨停情绪：统计/晋级率/涨停池/炸板池/跌停池/连板天梯。"""
    if not _fuyao_ready():
        return _ai_tool_json({"available": False,
                              "note": _ai_fy_unavailable()})
    pool = str(args.get("pool") or "all").lower()
    if pool not in ("all", "up", "break", "down", "ladder"):
        pool = "all"
    limit = _ai_tool_int(args.get("limit"), 12, 1, 50)
    try:
        lo = _ai_fy_cached("limit_overview", 45,
                           lambda: fetch_fuyao_limit_overview(True))
    except Exception as e:
        return _ai_tool_json({
            "available": False, "note": f"涨停情绪获取失败: {str(e)[:160]}"})
    out = _ai_fy_limit_brief(lo, limit=limit, pool=pool)
    errs = [f"{k}={lo.get(k + '_err')}" for k in
            ("up", "break", "down", "ladder") if lo.get(k + "_err")]
    if errs:
        out["partial_errors"] = errs
    return _ai_tool_json(out)


def _ai_tool_hot_radar(ctx, args):
    """Fuyao 热股雷达：热股榜 + 飙升榜 + 可选个股近20日排名走势。"""
    if not _fuyao_ready():
        return _ai_tool_json({"available": False,
                              "note": _ai_fy_unavailable()})
    period = str(args.get("period") or "day").lower()
    period = "hour" if period in ("hour", "1h", "小时", "小时榜") else "day"
    limit = _ai_tool_int(args.get("limit"), 15, 1, 50)
    try:
        data = _ai_fy_cached(
            f"hot:{period}", 45,
            lambda: fetch_fuyao_hot_radar(period, 50))
    except Exception as e:
        return _ai_tool_json({
            "available": False, "note": f"热股榜获取失败: {str(e)[:160]}"})
    out = {
        "period": data.get("period"),
        "hot": _ai_fy_hot_rows(data, "hot", limit),
        "skyrocket": _ai_fy_hot_rows(data, "skyrocket", limit),
    }
    code = str(args.get("code") or "").strip()
    cur = str((ctx or {}).get("res", {}).get("full_code") or "")
    full = ""
    if code:
        try:
            full = normalize_code(code)
        except Exception:
            full = ""
    elif cur:
        full = cur
    th = _fuyao_thscode(full) if full else None
    if code and not th:
        out["trend_note"] = "热榜排名走势仅支持沪深京 A 股代码"
    elif th:
        try:
            tr = _ai_fy_cached(
                f"hot_trend:{th}", 120,
                lambda: fetch_fuyao_hot_rank_trend(th, 20))
            if tr.get("error"):
                out["trend_error"] = str(tr.get("error"))[:120]
            else:
                items = [x for x in (tr.get("item") or [])
                         if x.get("rank") is not None]
                out["trend"] = {
                    "code": full,
                    "latest_rank": (items[-1].get("rank")
                                    if items else None),
                    "recent": [{"date": str(x.get("date") or "")[5:],
                                "rank": x.get("rank")}
                               for x in items[-10:]],
                }
        except Exception as e:
            out["trend_error"] = str(e)[:120]
    return _ai_tool_json(out)


def _ai_tool_dragon_tiger(ctx, args):
    """Fuyao 龙虎榜（全部/机构/游资榜），可按 code 查单股上榜记录。"""
    if not _fuyao_ready():
        return _ai_tool_json({"available": False,
                              "note": _ai_fy_unavailable()})
    bt = str(args.get("board_type") or "all").strip().lower()
    bt = {"all": "all", "全部": "all", "org": "org", "机构": "org",
          "机构榜": "org", "hot_money": "hot_money", "游资": "hot_money",
          "游资榜": "hot_money"}.get(bt, "all")
    limit = _ai_tool_int(args.get("limit"), 15, 1, 30)
    try:
        data = _ai_fy_cached(
            f"dragon:{bt}", 60,
            lambda: fetch_fuyao_dragon_tiger(bt))
    except Exception as e:
        return _ai_tool_json({
            "available": False, "note": f"龙虎榜获取失败: {str(e)[:160]}"})
    out = {
        "trade_date": data.get("trade_date"), "board_type": bt,
        "count": data.get("count"), "stock_count": data.get("stock_count"),
    }
    code = str(args.get("code") or "").strip()
    th_filter = None
    if code:
        try:
            th_filter = _fuyao_thscode(normalize_code(code))
        except Exception:
            th_filter = None
    if bt == "hot_money":
        rows = []
        for it in (data.get("hot_money_items") or [])[:limit]:
            rows.append({
                "name": it.get("name"),
                "buying_yi": _ai_r(float(it.get("buying") or 0) / 1e8, 2),
                "stocks": [
                    f"{r.get('name')}({r.get('ticker')})"
                    for r in (it.get("rows") or [])[:10]],
            })
        out["hot_money"] = rows
        if th_filter:
            hit = []
            for it in (data.get("hot_money_items") or []):
                for r in (it.get("rows") or []):
                    if str(r.get("thscode") or "").upper() == th_filter:
                        hit.append({
                            "hot_money": it.get("name"),
                            "stock": r.get("name"),
                            "net_buy_yi": _ai_r(
                                float(r.get("net_value") or 0) / 1e8, 2),
                            "hot_money_net_yi": _ai_r(
                                float(r.get("hot_money_item_net_value")
                                      or r.get("hot_money_net_value") or 0)
                                / 1e8, 2),
                        })
            out["code_matches"] = hit
    else:
        items = data.get("stock_items") or []
        if th_filter:
            items = [x for x in items
                     if str(x.get("thscode") or "").upper() == th_filter]
        rows = []
        for it in items[:limit]:
            chg = it.get("change")
            nr = it.get("net_rate")
            orr = it.get("org_net_rate")
            row = {
                "code": it.get("ticker"), "name": it.get("name"),
                "chg_pct": (_ai_r(float(chg) * 100)
                            if chg is not None else None),
                "net_buy_yi": _ai_r(
                    float(it.get("net_value") or 0) / 1e8, 2),
                "net_rate_pct": (_ai_r(float(nr) * 100)
                                 if nr is not None else None),
                "org_net_yi": (_ai_r(
                    float(it.get("org_net_value") or 0) / 1e8, 2)
                    if it.get("org_net_value") is not None else None),
                "hot_money_net_yi": (_ai_r(
                    float(it.get("hot_money_net_value") or 0) / 1e8, 2)
                    if it.get("hot_money_net_value") is not None else None),
                "range_days": it.get("range_days"),
                "reason": str(it.get("limit_reason") or "")[:60],
                "concepts": [
                    str(c.get("name")) for c in (it.get("concept_list") or [])
                    if isinstance(c, dict) and c.get("name")][:4],
            }
            if bt == "org":
                row["org_net_rate_pct"] = (
                    _ai_r(float(orr) * 100) if orr is not None else None)
                row["org_buy_num"] = it.get("org_buy_num")
                row["org_sell_num"] = it.get("org_sell_num")
            rows.append(row)
        out["stocks"] = rows
        if th_filter and not rows:
            out["note"] = f"该榜单中未找到 {code}"
    return _ai_tool_json(out)


def _ai_tool_watchlist_anomaly(ctx, args):
    """Fuyao 自选股异动监控：行情快照 + 当日异动原因 + 严重异动名单。"""
    if not _fuyao_ready():
        return _ai_tool_json({"available": False,
                              "note": _ai_fy_unavailable()})
    raw = args.get("codes")
    if isinstance(raw, str):
        parts = [x.strip() for x in
                 re.split(r"[,，\s;；]+", raw) if x.strip()]
    elif isinstance(raw, (list, tuple)):
        parts = [str(x).strip() for x in raw if str(x).strip()]
    else:
        parts = []
    source = "指定代码"
    if not parts:
        get_w = (ctx or {}).get("watchlist")
        if callable(get_w):
            try:
                parts = [str(x) for x in (get_w() or [])]
            except Exception:
                parts = []
        source = "自选池"
        if not parts:
            cur = str((ctx or {}).get("res", {}).get("full_code") or "")
            if cur and _fuyao_thscode(cur):
                parts = [cur]
                source = "当前标的（自选池为空）"
    codes = []
    for c in parts:
        try:
            full = normalize_code(c)
        except Exception:
            continue
        if not _fuyao_thscode(full):
            continue
        try:
            if _is_etf(full):
                continue
        except Exception:
            pass
        if full not in codes:
            codes.append(full)
    if not codes:
        return _ai_tool_json({
            "available": False,
            "note": "没有可用的 A 股代码（自选池为空、指定代码非沪深京 A 股或均为 ETF）。"})
    limit = _ai_tool_int(args.get("limit"), 30, 1, 80)
    only = bool(args.get("only_anomaly"))
    try:
        data = _ai_fy_cached(
            "watch_anom:" + ",".join(codes[:80]), 20,
            lambda: fetch_fuyao_watchlist_anomaly(codes))
    except Exception as e:
        return _ai_tool_json({
            "available": False, "note": f"自选异动获取失败: {str(e)[:160]}"})
    quotes = data.get("quotes") or {}
    by_th = {}
    for it in (data.get("anomalies") or []):
        th = str(it.get("thscode") or "").upper()
        if not th:
            continue
        rec = by_th.setdefault(th, {"tags": [], "content": [],
                                    "keywords": []})
        tg = it.get("tag_name")
        if tg and tg not in rec["tags"]:
            rec["tags"].append(tg)
        ct = it.get("analysis_content")
        if ct and ct not in rec["content"]:
            rec["content"].append(ct)
        for k in (it.get("keyword_list") or []):
            if k and k not in rec["keywords"]:
                rec["keywords"].append(k)
    rows = []
    n_anom = 0
    for c in codes[:limit]:
        q = quotes.get(c) or quotes.get(c[2:]) or {}
        th = (_fuyao_thscode(c) or "").upper()
        rec = by_th.get(th) or {}
        has = bool(rec.get("tags") or rec.get("content")
                   or rec.get("keywords"))
        if has:
            n_anom += 1
        if only and not has:
            continue
        row = {
            "code": c, "name": q.get("name") or "",
            "price": _ai_r(q.get("price")), "chg_pct": _ai_r(q.get("chg")),
        }
        if has:
            row["anomaly"] = {
                "tags": rec["tags"],
                "content": rec["content"][:3],
                "keywords": rec["keywords"][:6],
            }
        rows.append(row)
    mon = ((data.get("monitor") or {}).get("item") or [])
    mon_rows = []
    for it in mon[:15]:
        th = str(it.get("thscode") or "").upper()
        code = _fuyao_code_from_thscode(th) or th

        def _ds(ms):
            try:
                return (_fuyao_dt(ms).strftime("%Y-%m-%d")
                        if ms else "-")
            except Exception:
                return "-"
        mon_rows.append({
            "code": code, "name": it.get("name"),
            "label": it.get("monitor_label"),
            "start": _ds(it.get("start_date_ms")),
            "end": _ds(it.get("end_date_ms")),
        })
    out = {
        "source": source, "n_codes": len(codes),
        "n_with_anomaly": n_anom, "quotes": rows,
        "monitor": mon_rows, "monitor_total": len(mon),
    }
    if data.get("errors"):
        out["errors"] = data["errors"]
    return _ai_tool_json(out)


def _ai_fy_panorama():
    """Fuyao 盘面摘要（供 get_market_overview 一次拿到情绪/热股/行业）。"""
    out = {}
    try:
        lo = _ai_fy_cached("limit_overview", 45,
                           lambda: fetch_fuyao_limit_overview(True))
        out["limit"] = _ai_fy_limit_brief(lo, limit=5, pool="up")
    except Exception as e:
        out["limit_error"] = str(e)[:100]
    try:
        hot = _ai_fy_cached(
            "hot:day", 45, lambda: fetch_fuyao_hot_radar("day", 50))
        out["hot_top"] = _ai_fy_hot_rows(hot, "hot", 8)
        out["skyrocket_top"] = _ai_fy_hot_rows(hot, "skyrocket", 5)
    except Exception as e:
        out["hot_error"] = str(e)[:100]
    try:
        st = fetch_industry_strength()
        inds = st.get("industries") or []
        out["industries_top"] = [
            {"name": x.get("name"), "rank": x.get("rank"),
             "strength": _ai_r(x.get("strength"), 1),
             "chg_pct": _ai_r(x.get("chg")),
             "ret5_pct": _ai_r(x.get("ret5")),
             "ret20_pct": _ai_r(x.get("ret20")),
             "excess20_pp": _ai_r(x.get("excess20")),
             "accel_pp": _ai_r(x.get("accel")),
             "breadth_pct": _ai_r(x.get("breadth"), 1)}
            for x in inds[:5]]
        out["industries_bottom"] = [
            {"name": x.get("name"), "rank": x.get("rank"),
             "strength": _ai_r(x.get("strength"), 1),
             "ret5_pct": _ai_r(x.get("ret5")),
             "excess20_pp": _ai_r(x.get("excess20"))}
            for x in list(reversed(inds))[:3]]
    except Exception as e:
        out["industry_error"] = str(e)[:100]
    return out


def _ai_tool_market_overview(ctx, args):
    """Market panorama: breadth + limit stats + sector leaders/laggards + indices."""
    res = (ctx or {}).get("res") or {}
    mk = _market_of(res.get("full_code") or "") or "cn"
    out = {"market": mk}
    try:
        out["breadth"] = fetch_market_breadth()
    except Exception as e:
        out["breadth_error"] = str(e)[:80]
    if mk == "cn":
        try:
            lead, lag = fetch_top_sectors()
            out["sectors_up"] = lead
            out["sectors_down"] = lag
        except Exception as e:
            out["sectors_error"] = str(e)[:80]
        st = market_limit_stats()
        if st:
            out["limit"] = st
        if _fuyao_ready():
            try:
                out["fuyao_panorama"] = _ai_fy_panorama()
                out["fuyao_note"] = (
                    "Fuyao 盘面摘要；明细按需调用 get_limit_overview / "
                    "get_hot_radar / get_dragon_tiger / "
                    "get_watchlist_anomaly / get_industry_strength / "
                    "get_market_heatmap")
            except Exception as e:
                out["fuyao_error"] = str(e)[:120]
    try:
        out["indices"] = market_index_rows(mk)
    except Exception as e:
        out["indices_error"] = str(e)[:80]
    try:
        out["market_brief"] = _ai_market_brief_full()
    except Exception:
        pass
    return _ai_tool_json(out)


def _ai_tool_open_stock(ctx, args):
    """open_stock tool: switch the main chart to another symbol (GUI only)."""
    cb = (ctx or {}).get("on_open")
    if not callable(cb):
        return "当前会话不支持切换标的（仅 GUI 可用）。"
    code = (args or {}).get("code") or ""
    if not code:
        return "请提供 code（如 600519 / hk00700 / usAAPL）。"
    try:
        cb(code)
    except Exception as e:
        return f"切换失败：{type(e).__name__}: {e}"[:200]
    return (f"已请求主界面切换到 {code}；K线与预测将在后台加载完成后更新。"
            "如需基于新标的分析，可再次调用 get_kline/get_indicators。")


def _ai_tool_draw_lines(ctx, args):
    """draw_lines 工具：把模型的结构化画线交给主线程落图。"""
    cb = (ctx or {}).get("on_lines")
    if not callable(cb):
        return "当前会话未启用主图画线（仅 GUI 可用）。"
    if not isinstance(args, dict) or not any(k in args
                                             for k in _AI_DRAW_KEYS):
        return "参数为空：请提供 lines / segs / notes / zones。"
    lv, sg_, nt, zn = parse_ai_lines_obj(args, 0.01, 1e12)
    if not (lv or sg_ or nt or zn):
        return ("画线参数校验失败：请检查日期 YYYY-MM-DD、价格数字，"
                "以及 a/b 均含 date+price。")
    try:
        cb(args)
    except Exception as e:
        log.exception("draw_lines 工具落图失败")
        return f"画线提交失败：{type(e).__name__}: {e}"[:300]
    return (f"已提交主图画线：水平线{len(lv)}、斜线{len(sg_)}、"
            f"标注{len(nt)}、区间{len(zn)}。请继续给出最终结论；"
            "不要重复提交相同画线。")


# ============ 本地知识库 RAG（零新依赖：sklearn TF-IDF，缺失回退词法） ============
# 语料：项目文档(ARCHITECTURE/README/PLUGIN_API/AGENTS) + reports/*.md +
# research/*/report.md + legacy/baseline 报告 + 交易笔记。按标题/段落切块，
# char_wb 2-4gram TF-IDF 余弦检索；进程内 mtime 增量重建（不要重复载入）。
_RAG_ROOT = os.path.dirname(os.path.abspath(__file__))
_RAG_INDEX = {"sig": None, "chunks": [], "vec": None, "matrix": None,
              "mode": ""}
_RAG_MAX_FILE = 400000      # 单文件上限（跳过超大清洗日志）
_RAG_CHUNK = 700


def _rag_sources():
    import glob
    root = _RAG_ROOT
    paths = []
    for name in ("ARCHITECTURE.md", "README.md", "PLUGIN_API.md", "AGENTS.md",
                 "CHANGELOG.md"):
        p = os.path.join(root, name)
        if os.path.isfile(p):
            paths.append(p)
    kn = os.path.join(root, "knowledge")
    if os.path.isdir(kn):
        paths += sorted(glob.glob(os.path.join(kn, "*.md")))
        paths += sorted(glob.glob(os.path.join(kn, "*", "*.md")))
    rep = os.path.join(root, "reports")
    if os.path.isdir(rep):
        paths += sorted(glob.glob(os.path.join(rep, "*.md")))
    res = os.path.join(root, "research")
    if os.path.isdir(res):
        paths += sorted(glob.glob(os.path.join(res, "*", "report.md")))
        paths += sorted(glob.glob(os.path.join(res, "legacy", "*.md")))
        paths += sorted(glob.glob(os.path.join(res, "baseline", "*.md")))
    notes = os.path.join(root, "plugins", "_data", "trade_notes.json")
    if os.path.isfile(notes):
        paths.append(notes)
    seen = set()
    out = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _rag_chunk(text, source):
    """按标题切分知识块（v7.5.53）：每个 H1/H2/H3 开新块，块内超长再按
    700 字切分但保留当前标题；检索结果带「来源 · 标题」上下文。"""
    chunks = []
    head = ""
    buf, size = [], 0

    def flush():
        nonlocal buf, size
        t = "\n".join(buf).strip()
        if len(t) >= 40:
            chunks.append({"src": source, "head": head, "text": t})
        buf, size = [], 0

    for line in str(text).splitlines():
        st = line.strip()
        if st.startswith("#"):
            if buf:
                flush()
            head = st.lstrip("#").strip()[:60]
            buf.append(line)
            size += len(line) + 1
            continue
        buf.append(line)
        size += len(line) + 1
        if size >= _RAG_CHUNK:
            flush()
    if buf:
        flush()
    return chunks


def _rag_build():
    idx = _RAG_INDEX
    paths = _rag_sources()
    sig = []
    for p in paths:
        try:
            sig.append((p, os.path.getmtime(p)))
        except OSError:
            pass
    sig = tuple(sig)
    if idx["sig"] == sig and idx["chunks"]:
        return idx
    chunks = []
    for p in paths:
        try:
            if os.path.getsize(p) > _RAG_MAX_FILE:
                continue
            with open(p, encoding="utf-8", errors="ignore") as f:
                txt = f.read()
        except OSError:
            continue
        if p.endswith(".json"):
            try:
                data = json.loads(txt)
                txt = "\n".join(
                    (n.get("content") or n.get("text") or str(n))
                    if isinstance(n, dict) else str(n)
                    for n in (data if isinstance(data, list) else [data]))
            except Exception:
                pass
        chunks += _rag_chunk(txt, os.path.relpath(p, _RAG_ROOT))
    mode, vec, mat = "lexical", None, None
    if chunks:
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer
            vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4),
                                  sublinear_tf=True, max_features=60000)
            mat = vec.fit_transform([c["text"] for c in chunks])
            mode = "tfidf"
        except Exception:
            log.info("RAG：sklearn 不可用，回退词法检索")
    idx.update(sig=sig, chunks=chunks, vec=vec, matrix=mat, mode=mode)
    return idx


def rag_search(query, top_k=5):
    """本地知识库检索：返回 [{source,head,text,score}]（相关度降序）。"""
    q = str(query or "").strip()
    if not q:
        return []
    idx = _rag_build()
    chunks = idx["chunks"]
    if not chunks:
        return []
    top_k = max(1, min(int(top_k or 5), 10))
    # v7.5.53：中文同义扩展（TF-IDF 字符 n-gram 对近义词不敏感）
    _SYN = {"仓位": "仓位 头寸 资金管理 风险", "止损": "止损 ATR 风险",
            "支撑": "支撑 支撑位 水平位 压力", "压力": "压力 支撑 水平位",
            "突破": "突破 放量 确认 假突破", "量能": "量能 成交量 量比 换手",
            "板块": "板块 轮动 行业 主线", "回撤": "回撤 资金管理 风险",
            "涨停": "涨停 跌停 涨跌家数 情绪", "回测": "回测 验证 未来函数 过拟合",
            "对冲": "对冲 套期保值 套保 基差 Beta 期货 指数期货",
            "套期": "套期保值 对冲 基差 最小方差 对冲比",
            "期权": "期权 认沽 Delta 对冲 保护性 Gamma",
            "配对": "配对 对冲 相关性 Beta 交叉对冲 基差"}
    qx = q + " " + " ".join(v for k, v in _SYN.items() if k in q)
    scores = []
    if idx["mode"] == "tfidf" and idx["matrix"] is not None:
        try:
            qv = idx["vec"].transform([qx])
            sims = (idx["matrix"] @ qv.T).toarray().ravel()
            scores = [(float(s), i) for i, s in enumerate(sims)]
        except Exception:
            scores = []
    if not scores:
        scores = [(_ai_srch_score(q, c["text"]), i)
                  for i, c in enumerate(chunks)]
    def _w(src):
        src = (src or "").replace("\\", "/").lower()
        if src.startswith("knowledge/") or "/knowledge/" in src:
            return 1.30                     # 交易知识库优先
        if src.endswith("changelog.md"):
            return 0.55                     # 变更流水降权
        if src.startswith("reports/") or "/reports/" in src:
            return 0.95
        return 1.0
    scores = [(s * _w(chunks[i]["src"]), i) for s, i in scores if s > 0]
    scores.sort(key=lambda x: -x[0])
    return [{"source": chunks[i]["src"], "head": chunks[i]["head"],
             "text": chunks[i]["text"], "score": round(s, 4)}
            for s, i in scores[:top_k]]


# ============ 图片 RAG（经典形态参考图 → 多模态附件，v7.5.69） ============
_IMG_RAG_CACHE = {"sig": None, "items": []}


def _pattern_index():
    """形态图索引（knowledge/images/index.json，mtime 缓存）。"""
    p = os.path.join(_RAG_ROOT, "knowledge", "images", "index.json")
    try:
        sig = (p, os.path.getmtime(p))
    except OSError:
        return []
    if _IMG_RAG_CACHE.get("sig") == sig:
        return _IMG_RAG_CACHE["items"]
    try:
        with open(p, encoding="utf-8") as f:
            items = (json.load(f).get("items") or [])
    except Exception:
        items = []
    _IMG_RAG_CACHE.update(sig=sig, items=items)
    return items


def _pattern_image_search(query, top_k=2):
    """经典形态参考图检索：问题文本 → 最相关形态图（[{...,path,score}]）。

    评分：标题/关键词直接命中加权 + 词法相关度（_ai_srch_score）；
    只返回本地文件确实存在的条目（图缺失自动跳过）。"""
    q = str(query or "")
    if not q.strip():
        return []
    ql = q.lower()
    hits = []
    for it in _pattern_index():
        title = it.get("title") or ""
        score = 0.0
        if title and title in q:
            score += 3.0
        for kw in it.get("keywords") or []:
            if kw and kw.lower() in ql:
                score += 2.0
        score += _ai_srch_score(
            q, " ".join([title] + list(it.get("keywords") or [])
                        + [it.get("desc") or ""]))
        if score < 1.0:      # 弱词法命中（无标题/关键词命中）不进附件
            continue
        fpath = os.path.join(_RAG_ROOT, "knowledge", "images",
                             it.get("file") or "")
        if os.path.isfile(fpath):
            hits.append({**it, "path": fpath, "score": round(score, 3)})
    hits.sort(key=lambda x: -x["score"])
    return hits[:max(1, min(int(top_k or 2), 4))]


def _ai_tool_pattern_images(ctx, args):
    """图片 RAG 工具：按问题检索经典形态要点。带图开启时对应参考图
    已附在对话开头（由 _chat 组装多图消息），本工具只回文本要点。"""
    q = str((args or {}).get("query") or "").strip()
    if not q:
        return "请提供形态问题或关键词 query。"
    try:
        hits = _pattern_image_search(
            q, _ai_tool_int((args or {}).get("top_k"), 2, 1, 4))
    except Exception as e:
        return f"图片检索失败：{e}"
    if not hits:
        return ("图片RAG未检索到匹配的经典形态（可换关键词，"
                "如头肩顶/双重底/三角形/旗形）。")
    out = [f"经典形态参考图检索「{q}」命中 {len(hits)} 个："]
    for h in hits:
        out.append(f"· {h.get('title')}：{h.get('desc')}")
    out.append("注：带图开启时对应参考图已附在对话开头的图片中，请对照"
               "当前K线图判读形态是否成立（见颈线/突破/量能确认）；"
               "未附图时仅按上述要点文字判断。")
    return "\n".join(out)


def _ai_tool_knowledge(ctx, args):
    """本地知识库 RAG 工具：检索交易知识库（道氏/价格行为/K线/趋势/量价/
    威科夫/风险仓位/宽度板块/心理/回测验证/对冲与套期保值，源自经典书籍与公开文章的
    要点综述）+ 项目文档/研究报告/交易笔记。"""
    q = str((args or {}).get("query") or "").strip()
    k = _ai_tool_int((args or {}).get("top_k"), 5, 1, 10)
    if not q:
        return "请提供检索关键词 query。"
    try:
        hits = rag_search(q, k)
    except Exception as e:
        return f"本地知识库检索失败：{e}"
    if not hits:
        return ("本地知识库未检索到相关内容（可换关键词，或改用 search_news "
                "联网检索）。")
    out = [f"本地知识库检索「{q}」命中 {len(hits)} 段（相关度降序）："]
    for h in hits:
        out.append(f"〔{h['source']} · {h['head'] or '正文'}〕"
                   f"(相关度 {h['score']:.3f})\n{h['text']}")
    return "\n\n".join(out)


_AI_TOOL_FUNCS = {
    "open_stock": _ai_tool_open_stock,
    "get_order_book": _ai_tool_order_book,
    "get_market_overview": _ai_tool_market_overview,
    "get_market_heatmap": _ai_tool_market_heatmap,
    "get_industry_strength": _ai_tool_industry_strength,
    "get_limit_overview": _ai_tool_limit_overview,
    "get_hot_radar": _ai_tool_hot_radar,
    "get_dragon_tiger": _ai_tool_dragon_tiger,
    "get_watchlist_anomaly": _ai_tool_watchlist_anomaly,
    "get_kline": _ai_tool_kline,
    "get_positions": _ai_tool_positions,
    "get_indicators": _ai_tool_indicators,
    "get_prediction": _ai_tool_prediction,
    "get_similar_samples": _ai_tool_samples,
    "get_market": _ai_tool_market,
    "get_chips_action": _ai_tool_chips,
    "get_fundamentals": _ai_tool_fundamentals,
    "get_intraday": _ai_tool_intraday,
    "get_strategy": _ai_tool_strategy,
    "search_news": _ai_tool_news,
    "search_knowledge": _ai_tool_knowledge,
    "search_pattern_images": _ai_tool_pattern_images,
    "get_external_env": _ai_tool_external,
    "get_etf_constituents": _ai_tool_etf,
    "get_user_drawings": _ai_tool_user_lines,
    "draw_lines": _ai_tool_draw_lines,
    "show_table": _ai_tool_show_table,
}


def ai_tool_specs():
    """OpenAI 兼容工具定义：让模型按需取数，而不是首轮塞满上下文。"""
    return [
        {"type": "function", "function": {
            "name": "get_positions",
            "description": "读取本地账本（交易记录插件）实盘账户：本金/现金/"
                           "持仓明细（成本价/现价/市值/浮动盈亏/今日买入）。"
                           "涉及仓位管理、加减仓建议、风险控制或“我现在持有什么”"
                           "时调用。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "open_stock",
            "description": "切换主界面到另一只股票/ETF/港股/美股/期货/加密并开始"
                           "分析（打开其K线页）。用户说“打开某某的K线”“看看另一只”"
                           "“对比某某”时调用。",
            "parameters": {"type": "object", "properties": {
                "code": {"type": "string",
                         "description": "代码，如 600519 / hk00700 / usAAPL / cryptobtcusdt"}},
                "required": ["code"]}}},
        {"type": "function", "function": {
            "name": "get_order_book",
            "description": "获取盘口五档：买卖价与挂单量、集合竞价、现价/昨收。"
                           "判断短线买卖力量、支撑压力、冲板/破位时调用。",
            "parameters": {"type": "object", "properties": {
                "code": {"type": "string",
                         "description": "可选代码，默认当前标的"}}}}},
        {"type": "function", "function": {
            "name": "get_market_overview",
            "description": "获取大盘全景：涨跌家数、涨停/跌停家数（A股本地库近似）、"
                           "行业板块涨幅前/后三、主要指数涨跌与市场简报；配置 "
                           "Fuyao Key 时还附 Fuyao 盘面摘要（涨停情绪/热股榜/"
                           "行业强度）。判断市场情绪、风险偏好、板块轮动时调用；"
                           "需要涨停池/龙虎榜/热榜走势/异动/行业明细/热力图时"
                           "再调对应专用工具。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "get_market_heatmap",
            "description": "获取全市场/自选热力图数据：涨跌家数/平均/中位/"
                           "成交额/涨跌停近似，行业涨跌聚合（市值加权与等权、"
                           "广度、市值）与强弱行业榜，可指定行业看 Top 成分与"
                           "涨跌幅前列，并附当前标的所属行业。period=day 走 "
                           "Fuyao 全市场实时快照（需 Key），5d/20d 走本地全"
                           "市场日K；判断赚钱效应、行业热度和风格轮动时调用。",
            "parameters": {"type": "object", "properties": {
                "period": {"type": "string", "enum": ["day", "5d", "20d"],
                           "description": "周期：day=当日实时 / 5d / 20d",
                           "default": "day"},
                "scope": {"type": "string", "enum": ["all", "watch"],
                          "description": "all=全市场，watch=左侧自选池 A 股",
                          "default": "all"},
                "sector": {"type": "string",
                           "description": "可选行业名称（支持子串匹配），返回"
                                          "该行业 Top 市值/涨幅/跌幅成分"},
                "top": {"type": "integer", "description": "各榜单条数，1-30",
                        "default": 10}}}}},
        {"type": "function", "function": {
            "name": "get_industry_strength",
            "description": "获取行业强度矩阵（本地全市场完整日K等权口径）："
                           "全市场5/20日收益与广度、强势/弱势行业榜（强度分、"
                           "20日超额、5日强度变化、宽度、成交/市值），可指定"
                           " industry 查看近30日相对曲线、近5日横截面热度与"
                           "Top20 成分股；自动附当前标的行业排名。判断板块"
                           "轮动、选强势行业与风格时调用。",
            "parameters": {"type": "object", "properties": {
                "industry": {"type": "string",
                             "description": "可选行业名称（子串匹配）看明细"},
                "top": {"type": "integer", "description": "强弱榜条数，1-30",
                        "default": 10}}}}},
        {"type": "function", "function": {
            "name": "get_limit_overview",
            "description": "获取 A 股涨停情绪（Fuyao，需配置 Key；休市日自动"
                           "回补最近交易日）：涨停/开板/触及/封板率/最高连板/"
                           "晋级率，涨停池（连板/时间/封单/原因）、炸板池、"
                           "跌停池、近3日连板天梯。判断短线情绪、打板环境、"
                           "连板生态时调用；可按 pool 只取所需池子省 token。",
            "parameters": {"type": "object", "properties": {
                "pool": {"type": "string",
                         "enum": ["all", "up", "break", "down", "ladder"],
                         "description": "池子：all/up=涨停/break=炸板/"
                                        "down=跌停/ladder=连板天梯",
                         "default": "all"},
                "limit": {"type": "integer",
                          "description": "各池条数，1-50", "default": 12}}}}},
        {"type": "function", "function": {
            "name": "get_hot_radar",
            "description": "获取 A 股热股雷达（Fuyao，需配置 Key）：热股榜"
                           "与飙升榜（排名/热度/排名变动），并可查单只 A 股"
                           "近20日热榜排名走势（未传 code 时默认当前标的）。"
                           "判断市场关注度、题材人气与异动热度时调用。",
            "parameters": {"type": "object", "properties": {
                "period": {"type": "string", "enum": ["day", "hour"],
                           "description": "day=24小时榜，hour=小时榜",
                           "default": "day"},
                "limit": {"type": "integer", "description": "榜单条数，1-50",
                          "default": 15},
                "code": {"type": "string",
                         "description": "可选 A 股代码，查其近20日热榜走势"}}}}},
        {"type": "function", "function": {
            "name": "get_dragon_tiger",
            "description": "获取 A 股龙虎榜（Fuyao，需配置 Key；最近交易日）："
                           "全部/机构榜/游资榜，含涨跌幅、净买入额与净占比、"
                           "机构净买、游资净买、上榜原因/概念、区间天数；游资榜"
                           "按游资聚合关联股票。可传 code 查单股上榜记录。判断"
                           "主力资金、机构/游资偏好时调用。",
            "parameters": {"type": "object", "properties": {
                "board_type": {"type": "string",
                               "enum": ["all", "org", "hot_money"],
                               "description": "all=全部/org=机构榜/"
                                              "hot_money=游资榜",
                               "default": "all"},
                "code": {"type": "string",
                         "description": "可选代码，仅返回该股上榜记录"},
                "limit": {"type": "integer", "description": "条数，1-30",
                          "default": 15}}}}},
        {"type": "function", "function": {
            "name": "get_watchlist_anomaly",
            "description": "获取自选 A 股异动监控（Fuyao，需配置 Key）：自选"
                           "池（或指定 codes）行情快照 + 当日异动标签/解读/"
                           "关键词 + 当前严重异动/重点监控名单。判断自选股"
                           "突发异动、监管监控风险时调用；自选池为空时回退"
                           "当前 A 股标的。",
            "parameters": {"type": "object", "properties": {
                "codes": {"type": "string",
                          "description": "可选代码串（逗号/空格分隔），留空=自选池"},
                "only_anomaly": {"type": "boolean",
                                 "description": "只返回有异动的股票",
                                 "default": False},
                "limit": {"type": "integer",
                          "description": "最多返回股票数，1-80", "default": 30}}}}},
        {"type": "function", "function": {
            "name": "get_kline",
            "description": "获取任意股票/ETF日K线（默认当前标的，可用 code "
                           "指定成分股等其它代码）。判断形态、趋势、支撑压力、"
                           "量价关系时调用；可用 end 指定截止日期。",
            "parameters": {"type": "object", "properties": {
                "days": {"type": "integer", "description": "最近多少根，1-240",
                         "default": 60},
                "end": {"type": "string",
                        "description": "可选截止日期 YYYY-MM-DD"},
                "code": {"type": "string",
                         "description": "可选代码，如成分股 600519"}}}}},
        {"type": "function", "function": {
            "name": "get_indicators",
            "description": "获取技术指标序列（与日K对齐）：ma/macd/kdj/rsi/"
                           "boll/adx/vol；可用 code 指定其它代码（如成分股）。",
            "parameters": {"type": "object", "properties": {
                "names": {"type": "string",
                          "description": "逗号分隔，默认 ma,macd,kdj,rsi,boll,adx"},
                "days": {"type": "integer", "description": "最近多少天，1-240",
                         "default": 30},
                "code": {"type": "string",
                         "description": "可选代码，如成分股 600519"}}}}},
        {"type": "function", "function": {
            "name": "get_prediction",
            "description": "获取形态预测：当日收盘分位/上行概率、T+1 预测、"
                           "T+1~T+10 多日分位、T+5、相似样本统计。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "get_similar_samples",
            "description": "获取相似历史样本明细（T+1~T+3 涨跌/缺口/量比/"
                           "相似度/权重）。",
            "parameters": {"type": "object", "properties": {
                "limit": {"type": "integer", "description": "条数，1-30",
                          "default": 10}}}}},
        {"type": "function", "function": {
            "name": "get_market",
            "description": "获取大盘指数、三档闸门市场简报与板块环境。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "get_chips_action",
            "description": "获取筹码分布、多维综合评分、近期买卖信号与回测统计。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "get_fundamentals",
            "description": "获取最近财报关键指标与规则分析（营收/净利/ROE/"
                           "毛利率/负债率等）。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "get_intraday",
            "description": "获取当日/最近交易日分时或分钟K（价格/均价/周期量），"
                           "可用 code 指定成分股等其它代码；用于盘中判断。",
            "parameters": {"type": "object", "properties": {
                "points": {"type": "integer", "description": "最近多少根，10-240",
                           "default": 60},
                "interval": {"type": "string",
                             "enum": ["1m", "5m", "15m", "30m", "60m"],
                             "description": "K线周期，默认 1m；加密等市场支持"
                                            " 5m/15m/30m/60m",
                             "default": "1m"},
                "code": {"type": "string",
                         "description": "可选代码，如成分股 600519"}}}}},
        {"type": "function", "function": {
            "name": "get_strategy",
            "description": "获取当前选中策略（算法/档位/风险参数/训练验证指标）。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "search_news",
            "description": "联网检索个股近期新闻/公告/业绩/主题事件；可自定义"
                           "检索词。多引擎（必应/Google News/DuckDuckGo），"
                           "DeepSeek 官方接口则走官方 Search。",
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string",
                          "description": "检索词，≤128字；留空=默认近30天个股资讯"},
                "days": {"type": "integer", "description": "近N天，1-90",
                         "default": 30},
                "count": {"type": "integer", "description": "结果数，1-10",
                          "default": 5}}}}},
        {"type": "function", "function": {
            "name": "search_knowledge",
            "description": "检索本地知识库（交易知识库：道氏/价格行为/K线/趋势/"
                           "量价/威科夫/风险仓位/宽度板块/心理/回测验证/"
                           "对冲与套期保值；加项目文档 ARCHITECTURE/README、"
                           "研究报告 reports/research、交易笔记）。"
                           "当用户问“为什么这样设计/某策略/算法/参数依据/"
                           "历史结论/笔记/对冲怎么做/套保比例”等需要知识时"
                           "调用；返回相关段落与出处。与联网 search_news 互补。",
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string",
                          "description": "检索关键词或问题，≤128字"},
                "top_k": {"type": "integer", "description": "返回段数，1-10",
                          "default": 5}}}}},
        {"type": "function", "function": {
            "name": "search_pattern_images",
            "description": "检索经典形态参考图（头肩顶/底、双重与三重顶底、"
                           "三角旗形、楔形、矩形、圆弧、V形、扩散、管道等"
                           "标准形态示意图）。当用户问当前走势像什么形态、"
                           "或要求对照经典形态判读时调用；带图开启时参考图"
                           "已附在对话开头图片中，本工具返回形态判读要点。",
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string",
                          "description": "形态问题或关键词，≤128字"},
                "top_k": {"type": "integer", "description": "返回个数，1-4",
                          "default": 2}}}}},
        {"type": "function", "function": {
            "name": "get_external_env",
            "description": "查询外部宏观/地缘环境（黄金/原油/美股/港股/A股/美元/"
                           "美债/特朗普/关税/美联储等），多引擎联网检索（必应/"
                           "Google News/DuckDuckGo；无聚焦词时加 WSJ/Investing"
                           "财经 RSS），返回近N天新闻摘要。可传 query 聚焦事件，"
                           "如“特朗普 关税”。",
            "parameters": {"type": "object", "properties": {
                "query": {"type": "string",
                          "description": "可选聚焦检索词，≤128字"},
                "days": {"type": "integer", "description": "近N天，1-30",
                         "default": 7},
                "count": {"type": "integer", "description": "每类结果数，5-15",
                          "default": 10}}}}},
        {"type": "function", "function": {
            "name": "get_etf_constituents",
            "description": "获取ETF/LOF成分股（最近年报/中报完整持仓 + 最新"
                           "季报前10）及权重、现价、当日/5日/20日涨跌、量比，"
                           "并自动在界面生成统计表。分析ETF时优先调用；可用 "
                           "code 指定其他ETF，如 510300。",
            "parameters": {"type": "object", "properties": {
                "limit": {"type": "integer", "description": "前N大权重，5-50",
                          "default": 20},
                "code": {"type": "string",
                         "description": "可选ETF代码，如 510300"}}}}},
        {"type": "function", "function": {
            "name": "get_user_drawings",
            "description": "读取用户在主图上手动画的直线/方框（日期+价格）。"
                           "分析用户关注位、支撑压力或趋势意图时调用。",
            "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {
            "name": "draw_lines",
            "description": "在K线主图提交画线/标注（涉及行情/买卖点时，最终"
                           "回答前优先调用）。支持水平价位、趋势线/射线、文字"
                           "标注、矩形区间；日期 YYYY-MM-DD、价格用数字。",
            "parameters": {"type": "object", "properties": {
                "lines": {"type": "array", "description": "水平价位≤8",
                          "items": {"type": "object", "properties": {
                              "price": {"type": "number"},
                              "label": {"type": "string"},
                              "kind": {"type": "string",
                                       "enum": list(_AI_LINE_KINDS)}},
                              "required": ["price"]}},
                "segs": {"type": "array", "description": "斜线/趋势线/通道/"
                          "射线≤6",
                         "items": {"type": "object", "properties": {
                             "a": {"type": "object", "properties": {
                                 "date": {"type": "string"},
                                 "price": {"type": "number"}},
                                 "required": ["date", "price"]},
                             "b": {"type": "object", "properties": {
                                 "date": {"type": "string"},
                                 "price": {"type": "number"}},
                                 "required": ["date", "price"]},
                             "label": {"type": "string"},
                             "kind": {"type": "string",
                                      "enum": list(_AI_SEG_KINDS)},
                             "extend": {"type": "boolean"},
                             "dash": {"type": "boolean"}},
                             "required": ["a", "b"]}},
                "notes": {"type": "array", "description": "文字标注≤6",
                          "items": {"type": "object", "properties": {
                              "date": {"type": "string"},
                              "price": {"type": "number"},
                              "text": {"type": "string"},
                              "kind": {"type": "string",
                                       "enum": list(_AI_NOTE_KINDS)}},
                              "required": ["date", "price", "text"]}},
                "zones": {"type": "array", "description": "矩形区间≤3",
                          "items": {"type": "object", "properties": {
                              "a": {"type": "object", "properties": {
                                  "date": {"type": "string"},
                                  "price": {"type": "number"}},
                                  "required": ["date", "price"]},
                              "b": {"type": "object", "properties": {
                                  "date": {"type": "string"},
                                  "price": {"type": "number"}},
                                  "required": ["date", "price"]},
                              "label": {"type": "string"},
                              "kind": {"type": "string",
                                       "enum": list(_AI_ZONE_KINDS)}},
                              "required": ["a", "b"]}},
            }}}},
        {"type": "function", "function": {
            "name": "show_table",
            "description": "在 AI 窗口单独渲染一张统计表（如预测分位、回测统计、"
                           "多周期对比、支撑压力清单）。列≤20、行≤200。",
            "parameters": {"type": "object", "properties": {
                "title": {"type": "string", "description": "表格标题"},
                "columns": {"type": "array",
                            "items": {"type": "string"},
                            "description": "列名列表"},
                "rows": {"type": "array",
                         "items": {"type": "array",
                                   "items": {"type": "string"}},
                         "description": "行数据（二维字符串数组）"}},
                "required": ["title", "columns", "rows"]}}},
    ]


def ai_tool_call(ctx, name, args):
    """执行模型工具调用，返回字符串（tool message content）。"""
    fn = _AI_TOOL_FUNCS.get(name)
    if fn is None:
        return _ai_tool_json({"error": f"未知工具: {name}"})
    try:
        out = fn(ctx or {}, args if isinstance(args, dict) else {})
        return out if isinstance(out, str) else _ai_tool_json(out)
    except Exception as e:
        log.exception("AI工具 %s 调用失败", name)
        return _ai_tool_json({"error": f"{type(e).__name__}: {e}"[:300]})


def _ai_vision_model():
    """本地微型看图模型名（ini [ai] vision_model，默认 qwen2.5vl:3b）。

    供没有多模态的主模型（如 DeepSeek 官方文本模型）看图：官方版
    默认主模型纯文本，带图时先由本地小视觉模型读图转文字（v7.5.70）。"""
    return (_ai_ini_get("ai", "vision_model", "qwen2.5vl:3b")
            or "qwen2.5vl:3b").strip()


def _ai_vision_base():
    """看图模型接口：优先已配置的本地 Ollama 提供者，否则直连本机。"""
    for p in AI_PROVIDERS:
        b = (p.get("base_url") or "").lower()
        if "11434" in b or "localhost" in b or "127.0.0.1" in b:
            return (_normalize_ai_base(p["base_url"]),
                    (p.get("api_key") or "").strip())
    return "http://localhost:11434/v1", ""


_VISION_MODEL_HINTS = ("gpt-4o", "gpt-5", "claude", "gemini", "qwen-vl",
                       "qwen2.5-vl", "qwen3-vl", "glm-4v", "llava",
                       "moondream", "minicpm-v", "vision")


def _model_supports_vision(model, base_url=""):
    """主模型是否原生支持图片输入（DeepSeek 官方文本模型不支持）。"""
    b = (base_url or "").lower()
    m = (model or "").lower()
    if "api.deepseek.com" in b or m.startswith("deepseek"):
        return False
    return any(h in m for h in _VISION_MODEL_HINTS)


def _vision_describe_images(images, question="", timeout=180):
    """微型看图模型读图：[(标签, png_bytes)] → (中文读图结论, 错误)。

    本地 Ollama 视觉模型（默认 qwen2.5vl:3b）读当前K线图 + 经典形态
    参考图，输出结构化文字结论供纯文本主模型使用；失败返回 ("", 原因)。"""
    import base64 as _b64
    vm = _ai_vision_model()
    base, key = _ai_vision_base()
    _instr = ("你是看图助手。依次查看图片：第一张是当前K线图（含 "
              "MA5/20/60 与成交量），其后是经典形态参考图。用中文逐项"
              "描述第一张图：1)整体趋势与结构 2)出现的经典形态及颈线/"
              "突破是否成立 3)支撑压力位（大致价位）4)量价配合 "
              "5)明显异常点。参考形态图只作对照样式，不要把参考图"
              "本身当成当前走势。只描述图上可见事实，简洁分条，"
              "不做买卖结论。")
    if question:
        _instr += f"\n用户问题：{question}"
    parts = [{"type": "text", "text": _instr}]
    for lab, bts in images or []:
        if not bts:
            continue
        parts.append({"type": "text", "text": str(lab)})
        parts.append({"type": "image_url", "image_url": {
            "url": "data:image/png;base64,"
                   + _b64.b64encode(bytes(bts)).decode("ascii")}})
    if len(parts) < 3:
        return "", "无可用图片"
    payload = {"model": vm,
               "messages": [{"role": "user", "content": parts}],
               "temperature": 0.2, "max_tokens": 1500}
    try:
        d = _ai_http_json(_ai_chat_url(base), payload, key, timeout)
    except Exception as e:
        return "", f"{type(e).__name__}: {str(e)[:140]}"
    try:
        msg = d["choices"][0]["message"]
        txt = (msg.get("content") or msg.get("reasoning") or "").strip()
        return txt, ("" if txt else "看图模型返回空内容")
    except Exception:
        return "", "看图模型返回格式异常"


def _series_to_seg(entry, data, dates):
    """sm703 原生画线格式归一：{"type":"line","data":[价格序列]} →
    trend seg（端点取序列首尾；纯数字序列按最近交易日尾部对齐）。"""
    pts = []
    try:
        if data and all(isinstance(x, (int, float)) for x in data):
            if not dates or len(dates) < 2:
                return None
            ds = dates[-len(data):] if len(dates) >= len(data) \
                else dates[:len(data)]
            pts = [(d, float(x)) for d, x in zip(ds, data)]
        elif data and all(isinstance(x, (list, tuple))
                          and len(x) >= 2 for x in data):
            pts = [(str(x[0])[:10], float(x[1])) for x in data]
        elif data and all(isinstance(x, dict) for x in data):
            pts = [(str(x.get("date"))[:10], float(x.get("price")))
                   for x in data
                   if x.get("date") and x.get("price") is not None]
    except Exception:
        return None
    if len(pts) < 2:
        return None
    return {"a": {"date": pts[0][0], "price": pts[0][1]},
            "b": {"date": pts[-1][0], "price": pts[-1][1]},
            "label": str(entry.get("label") or "趋势线")[:10],
            "kind": "trend"}


def _ai_clean_sm_text(s):
    """清除小模型输出里的模板控制符残片（v7.5.74）。

    sm703 收尾轮会把 <｜tool outputs begin｜> 之类 R1 系模板标记写进
    正文（实测），侧栏直接展示会很难看；返回前统一剥除。
    """
    if not s:
        return s or ""
    s = re.sub(r"<｜[^｜>]*｜>", "", s)
    s = re.sub(r"<\|[^>]*\|>", "", s)
    return s.strip()


def _salvage_normalize_args(name, obj, dates=None):
    """文本伪调用参数归一为工具 dict args；不可信/不合规返回 None。"""
    if isinstance(obj, dict):
        if name == "draw_lines" and isinstance(
                obj.get("draw_lines"), list):
            return _salvage_normalize_args(name, obj["draw_lines"], dates)
        return obj or None
    if isinstance(obj, list):
        if name == "draw_lines":
            lines = [e for e in obj if isinstance(e, dict)
                     and ("price" in e or "level" in e or "value" in e
                          or "y" in e)]
            segs = [e for e in obj if isinstance(e, dict)
                    and ("a" in e or "start" in e or "p1" in e)
                    and "price" not in e]
            for e in obj:
                if isinstance(e, str):
                    # 句子型伪画线（如 "4.52画支撑线，6.73是买点高点"）：
                    # 数字邻近关键词（支撑/压力/买点/卖点/高点/低点）→ 水平线
                    for _m in re.finditer(r"\d+(?:\.\d+)?", e):
                        _near = e[max(0, _m.start() - 12):_m.end() + 12]
                        if re.search(r"\d{4}-\d{2}",
                                     e[max(0, _m.start() - 1):
                                       _m.end() + 3]):
                            continue          # 日期数字不算价位
                        _lab = None
                        _best = 10 ** 9
                        for _kw, _kind in (
                                ("支撑", "support"), ("买点", "buy"),
                                ("卖点", "sell"), ("压力", "resistance"),
                                ("高点", "resistance"), ("低点", "support")):
                            for _km in re.finditer(re.escape(_kw), e):
                                _d = (max(_km.start() - _m.end(),
                                          _m.start() - _km.end(), 0))
                                if _d <= 12 and _d < _best:
                                    _best, _lab = _d, (_kw, _kind)
                        if _lab:
                            lines.append({
                                "price": float(_m.group()),
                                "label": _lab[0][:10], "kind": _lab[1]})
                    continue
                if not isinstance(e, dict) or e in lines or e in segs:
                    continue
                data = (e.get("data") or e.get("points")
                        or e.get("prices"))
                if isinstance(data, list) and data:
                    seg = _series_to_seg(e, data, dates)
                    if seg:
                        segs.append(seg)
            out = {}
            if lines:
                out["lines"] = lines
            if segs:
                out["segs"] = segs
            return out or None
        if name in ("search_knowledge", "search_pattern_images",
                    "search_news"):
            return {"query": str(obj)}
        return None
    if isinstance(obj, (str, int, float)) and name in (
            "search_knowledge", "search_pattern_images", "search_news"):
        return {"query": str(obj)}
    return None


def _salvage_text_tool_call(text, dates=None):
    """小模型文本形式“工具调用”解析（v7.5.74）。

    sm703（1.8B 微调）不会用原生 function calling，而是把调用写成
    正文文本（如 `draw_lines [{"price": 6.73, ...}]`，图证）。在
    工具循环里识别 `工具名 + JSON` 后按真实工具执行，让其落图/
    检索照常工作。仅当能解析出结构化参数时才触发，纯文字提及
    工具名不误触。返回 (name, args) 或 None。"""
    if not text or not isinstance(text, str):
        return None
    dec = json.JSONDecoder()
    for name in sorted(_AI_TOOL_FUNCS.keys(), key=len, reverse=True):
        i = text.find(name)
        if i < 0:
            continue
        j = i + len(name)
        m = re.search(r"[\[{\(]", text[j:j + 24])
        if not m:
            continue
        start = j + m.start()
        if text[start] == "(":
            j2 = text.find("{", start)
            if j2 < 0:
                continue
            start = j2
        try:
            obj, _end = dec.raw_decode(text, start)
        except Exception:
            continue
        args = _salvage_normalize_args(name, obj, dates)
        if args is not None:
            return name, args
    # 裸画线 JSON（sm703 按模板输出 {"lines": [...], "segs": [...]}，
    # 无工具名前缀时按 draw_lines 兜底执行，v7.5.74）
    i = text.find("{")
    if i >= 0:
        try:
            obj, _end = dec.raw_decode(text, i)
        except Exception:
            obj = None
        if isinstance(obj, dict) and (
                "lines" in obj or "segs" in obj or "levels" in obj):
            args = _salvage_normalize_args("draw_lines", obj, dates)
            if args is not None:
                return "draw_lines", args
    return None


def _deepseek_chat_tools(api_key, messages, tool_ctx, model=None,
                         timeout=120, session="", system=None,
                         max_rounds=8, on_event=None, usage_sink=None,
                         thinking=None, effort=None, image_png=None):
    """带工具调用的多轮 chat（OpenAI 兼容，DeepSeek/Claude/GLM 等均可用）。
    返回 (content, reasoning_content)。DeepSeek 工具轮内必须回传
    reasoning_content；其它网关无该字段时省略。
    v7.5.28：model 支持「接口名/模型ID」自动路由。"""
    _rb, _rk, _rm, _routed = _ai_route_for_model(model or AI_MODEL)
    _key = (_rk or api_key) if _routed else api_key
    _base = _rb if _routed else ""
    msgs = [{"role": "system", "content": system or ai_system_prompt()}]
    msgs += [dict(m) for m in messages]
    tools = [t for t in ai_tool_specs()
             if t.get("function", {}).get("name") != "get_positions"
             or _ai_account_allowed()]
    if image_png:
        try:
            import base64 as _b64
            # image_png 可为 bytes（旧调用）或 [(标签, bytes), ...]
            # （v7.5.69 图片 RAG：当前K线图 + 经典形态参考图）
            if isinstance(image_png, (bytes, bytearray)):
                _imgs = [("这是当前标的最近K线图（含 MA5/20/60 与成交量），"
                          "请结合图形判断形态、支撑压力与量价关系。",
                          bytes(image_png))]
            else:
                _imgs = [(str(_lab), bytes(_b))
                         for _lab, _b in image_png if _b]
            _parts = []
            for _lab, _b in _imgs:
                _parts.append({"type": "text", "text": _lab})
                _parts.append({"type": "image_url", "image_url": {
                    "url": "data:image/png;base64,"
                           + _b64.b64encode(_b).decode("ascii")}})
            if _parts:
                msgs.insert(1, {"role": "user", "content": _parts})
        except Exception:
            log.exception("K线图片附加失败(忽略)")
    last = ""
    _drew = False
    _draw_retried = False
    # 伪调用归一用的交易日序列（纯数字价格序列按尾部对齐，v7.5.74）
    _res_dates = []
    try:
        _res_dates = [r.get("date") for r in
                      ((tool_ctx or {}).get("res") or {}).get(
                          "disp_rows") or [] if r.get("date")]
    except Exception:
        _res_dates = []
    # 带图分析上下文：直发图片或看图模型转写的读图文本（v7.5.70）；
    # v7.5.72：问题文本明确要求画线/形态/支撑压力时也算预期画线
    # （转写失败回退纯文本时 ask 仍应触发重试，否则必画场景漏网）。
    _last_q = ""
    for _m in reversed(msgs):
        if _m.get("role") == "user" and isinstance(_m.get("content"), str):
            _last_q = _m["content"]
            break
    _vision_ctx = bool(image_png) or any(
        "看图模型读图结果" in str(m.get("content") or "") for m in msgs) \
        or any(k in _last_q for k in
               ("画出", "画线", "箱体", "支撑位", "压力位", "趋势线",
                "头肩", "双重顶", "双重底", "三角形", "楔形", "矩形"))
    for rnd in range(max_rounds):
        if on_event:
            on_event("round", str(rnd + 1))
        payload = {
            "model": _rm,
            "messages": msgs,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": 0.3,
        }
        payload.update(_ai_thinking_params(thinking, effort, base_url=_rb))
        if "localhost" in _rb or "127.0.0.1" in _rb:
            # 本地模型放开输出（v7.5.70/74）：同 _deepseek_chat；
            # 工具轮长输出配 300s 下限超时，防 8192 上限下慢生成被砍。
            payload["max_tokens"] = 8192
            payload["temperature"] = min(
                payload.get("temperature", 0.3), 0.2)
            timeout = max(int(timeout or 0), 300)
            if _drew:
                # 已完成画线：收尾轮不需要长输出，防小模型在 8192 上限
                # 下无限续写拖到超时（v7.5.74 实测踩坑）。
                payload["max_tokens"] = 2048
        d = _ai_chat_json(payload, _key, timeout, session=session,
                          base_url=_base)
        if _AI_LAST_FALLBACK and on_event:
            on_event("fallback",
                     f"主接口失败（{_AI_LAST_FALLBACK.get('reason', '')[:90]}）"
                     f"→ 已回退备选 {_AI_LAST_FALLBACK.get('model', '')}"
                     "（备选可能不支持工具调用）")
            _AI_LAST_FALLBACK.clear()
        _ai_usage_add(usage_sink, d.get("usage"))
        try:
            msg = d["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(f"接口返回格式异常: {str(d)[:200]}")
        content = msg.get("content") or ""
        # reasoning 字段：DeepSeek 用 reasoning_content，Ollama（如
        # sm703）用 reasoning——双读，界面思考区与工具轮上下文才完整
        reasoning = (msg.get("reasoning_content")
                     or msg.get("reasoning") or "")
        calls = msg.get("tool_calls") or []
        if not calls:
            # 文本伪工具调用兜底（v7.5.74）：sm703 等小模型把调用写成
            # 正文（如 draw_lines [...]），解析后按真实工具执行一轮。
            _salv = _salvage_text_tool_call(content, dates=_res_dates)
            if _salv is not None:
                _nm, _sa = _salv
                calls = [{"id": f"salvage-{rnd + 1}", "type": "function",
                          "function": {
                              "name": _nm,
                              "arguments": json.dumps(
                                  _sa, ensure_ascii=False)}}]
                log.warning("文本伪工具调用已解析执行: %s (model=%s)",
                            _nm, _rm)
        last = content or last
        if on_event and reasoning:
            on_event("reasoning", reasoning)
        if not calls:
            if _vision_ctx and not _drew and not _draw_retried \
                    and not _ai_has_draw_obj(content):
                # 带图分析必须画线（v7.5.70）：小模型（sm703）常只写文字
                # 不调 draw_lines——补一轮强制指令再给一次机会。
                # v7.5.72：附上真实可见价格区间，防小模型编造价位被
                # parse_ai_lines_obj 的量程校验过滤掉（一行不剩）。
                _draw_retried = True
                _rng = ""
                try:
                    _rows = ((tool_ctx or {}).get("res") or {}).get(
                        "disp_rows") or []
                    _cls = [float(r["close"]) for r in _rows[-250:]
                            if r.get("close")]
                    if _cls:
                        _rng = (f"当前可见价格区间约 "
                                f"{min(_cls):.2f}~{max(_cls):.2f}，"
                                f"现价 {_cls[-1]:.2f}，价位必须在此区间内。")
                except Exception:
                    pass
                log.warning("工具轮未画线，补一轮强制画线重试 (model=%s)",
                            _rm)
                msgs.append({"role": "assistant", "content": content})
                msgs.append({"role": "user", "content":
                             "【画线未完成】上一轮没有完成画线。"
                             "本轮必须完成画线：优先调用 draw_lines "
                             "工具（至少 1 条水平价位 lines + 1 条斜线 "
                             "segs，价位与日期取当前K线图可见范围）；"
                             "不便调用工具时，在正文末尾输出 "
                             "```ai-lines 代码块（同样含 lines/segs "
                             "JSON）。" + _rng +
                             "输出严格按此模板（不要改字段名、不要用"
                             "自然语言代替）："
                             '{"lines":[{"price":数字,'
                             '"label":"支撑","kind":"support"}],'
                             '"segs":[{"a":{"date":"YYYY-MM-DD",'
                             '"price":数字},"b":{"date":"YYYY-MM-DD",'
                             '"price":数字},"label":"趋势线",'
                             '"kind":"trend"}]}。'
                             "这一轮只输出JSON对象本身，不要任何解释"
                             "文字（后续轮会补文字结论）。"})
                continue
            return _ai_clean_sm_text(content), reasoning
        asst = {"role": "assistant", "content": content,
                "tool_calls": calls}
        if msg.get("reasoning_content") is not None \
                or _ai_is_deepseek(_base):
            # DeepSeek 工具轮要求回传该字段（即使为空）；其他网关无此字段
            # 时省略，避免严格校验的 OpenAI 兼容服务报 400。（Ollama 的
            # reasoning 只读不回传，避免把本地字段塞回请求。）
            asst["reasoning_content"] = reasoning
        msgs.append(asst)
        for tc in calls:
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            if name == "draw_lines":
                _drew = True
            cid = tc.get("id") or name
            try:
                targs = json.loads(fn.get("arguments") or "{}")
            except Exception:
                targs = {}
            if not isinstance(targs, dict):
                targs = {}
            if on_event:
                on_event("tool", name, targs, cid)
            result = ai_tool_call(tool_ctx, name, targs)
            if on_event:
                on_event("tool_done", name, {"len": len(result)}, cid)
            msgs.append({
                "role": "tool",
                "tool_call_id": cid,
                "content": result,
            })
    return _ai_clean_sm_text(last) or "（工具调用轮次已达上限，请重试。）", ""

# ==================== 以下为 CLI 专属 ====================

def build_payload(full, res):
    q, tp, pred = res["quote"], res["t_pred"], res["pred"]
    return {
        "source": "stock_predict_cli",
        "code": full,
        "name": q["name"],
        "snapshot_time": q["time"],
        "price": q["price"],
        "prev_close": res["prev_close"],
        "gap_today_pct": round(res["gap_today"], 2),
        "market_pct": round(res["idx_chg_today"], 2)
        if res["idx_chg_today"] is not None else None,
        "volume_regime": res["cur_regime"],
        "sector": res["sector_name"],
        "sector_pct": round(res["sector_chg_today"], 2)
        if res["sector_chg_today"] is not None else None,
        "t_pred": {
            "close_p50": tp["cl"][50], "close_p10": tp["cl"][10],
            "close_p90": tp["cl"][90],
            "up_prob": round(tp["up_prob"] * 100, 1),
        },
        "t5_pred": ({
            "close_p50": t5["cl"][50], "close_p25": t5["cl"][25],
            "close_p75": t5["cl"][75],
            "up_prob": round(t5["up_prob"] * 100, 1), "n": t5["n"],
        } if (t5 := tp.get("t5")) else None),
        "next_day_pred": pred,
        "signals": [
            {"date": d, "type": t, "reason": x}
            for _, d, t, x in res["signals"][-6:]
        ],
        "filter_note": res["filter_note"],
        "disclaimer": DISCLAIMER,
    }


def push_report(full, res):
    """把分析报告 JSON 推到 Pi 的 ai-quant 收件箱（SSH 免密需已配置）。

    PUSH_HOST / PUSH_USER 可经环境变量覆盖，默认推到 Orangepi ai-quant。"""
    import os as _os
    push_user = _os.environ.get("PUSH_USER", "orangepi")
    push_host = _os.environ.get("PUSH_HOST", "192.168.3.28")
    inbox_dir = _os.environ.get(
        "INBOX_DIR", "~/ai-quant/memory/inbox")
    target = f"{push_user}@{push_host}"
    payload = build_payload(full, res)
    fd, tmp = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        fname = ("stock_%s_%s.json"
                 % (full, time.strftime("%Y%m%d")))
        subprocess.run(["ssh", target, f"mkdir -p {inbox_dir}"],
                       check=True, timeout=20, capture_output=True)
        r = subprocess.run(
            ["scp", tmp, f"{target}:{inbox_dir}/{fname}"],
            timeout=30, capture_output=True, text=True)
        if r.returncode == 0:
            print(f"[push] 已推送 -> {target}:{inbox_dir}/{fname}")
        else:
            print(f"[push] 推送失败: {r.stderr.strip()}")
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


# ==================== 全A研究报告跑批（--research） ====================

def _rank_ic(a, b):
    """Spearman 秩相关（numpy 实现，无 scipy 依赖）。"""
    import numpy as _np
    a, b = _np.asarray(a, float), _np.asarray(b, float)
    m = ~( _np.isnan(a) | _np.isnan(b))
    a, b = a[m], b[m]
    if len(a) < 30:
        return None
    ra = _np.argsort(_np.argsort(a)).astype(float)
    rb = _np.argsort(_np.argsort(b)).astype(float)
    ra -= ra.mean(); rb -= rb.mean()
    den = (_np.sqrt((ra ** 2).sum()) * _np.sqrt((rb ** 2).sum()))
    return float((ra * rb).sum() / den) if den > 0 else None


def _research_daily_scores(rows):
    """每日多维评分（无冷却/无筹码，跨股IC用）。返回 [score,...]（与rows对齐）。"""
    closes = [r["close"] for r in rows]
    dif, dea, _ = calc_macd(closes)
    k_, d_, _ = calc_kdj(rows)
    r6 = calc_rsi(closes, 6)
    _, b_up, b_low = calc_boll(closes)
    pdi_a, mdi_a, adx_a = calc_adx(rows)
    ma20 = sma_period(closes, 20)
    vols = [r.get("vol") or 0.0 for r in rows]
    out = []
    for i in range(len(rows)):
        if None in (dif[i], dea[i], dif[i - 1], dea[i - 1]):
            out.append(None)
            continue
        sc = 0.0
        sc += CFG.IND_W["MACD"] * (
            2 if (dif[i - 1] <= dea[i - 1] and dif[i] > dea[i])
            else -2 if (dif[i - 1] >= dea[i - 1] and dif[i] < dea[i])
            else 1 if dif[i] > dea[i] else -1)
        if None not in (k_[i], d_[i], k_[i - 1], d_[i - 1]):
            sc += CFG.IND_W["KDJ"] * (
                2 if (k_[i - 1] <= d_[i - 1] and k_[i] > d_[i] and k_[i] < 45)
                else -2 if (k_[i - 1] >= d_[i - 1] and k_[i] < d_[i]
                            and k_[i] > 65)
                else 1 if k_[i] > d_[i] else -1)
        if r6[i] is not None and r6[i - 1] is not None:
            sc += CFG.IND_W["RSI"] * (
                2 if (r6[i - 1] < 20 and r6[i] >= 20)
                else -2 if (r6[i - 1] > 80 and r6[i] <= 80)
                else 1 if r6[i] < 30 else -1 if r6[i] > 70 else 0)
        c, cp = closes[i], closes[i - 1]
        v5 = sum(vols[max(0, i - 5):i]) / max(1, min(5, i))
        vr = vols[i] / v5 if v5 > 0 else 0.0
        sc += CFG.IND_W["量价"] * (1 if (vr > 1.5 and c > cp)
                                  else -1 if (vr > 1.5 and c < cp) else 0)
        if ma20[i] and ma20[i - 1]:
            sc += CFG.IND_W["MA20"] * (
                1 if (c > ma20[i] and ma20[i] > ma20[i - 1])
                else -1 if (c < ma20[i] and ma20[i] < ma20[i - 1]) else 0)
        if None not in (b_up[i], b_low[i]):
            sc += CFG.IND_W["布林带"] * (1 if c < b_low[i]
                                        else -1 if c > b_up[i] else 0)
        a_i, p_i, m_i = adx_a[i], pdi_a[i], mdi_a[i]
        if None not in (a_i, p_i, m_i) and a_i >= 20:
            sc += CFG.IND_W["ADX"] * (1 if p_i > m_i else -1)
        out.append(sc)
    return out


def _research_one(bars):
    """单只股票全算法研究计算（多进程worker，顶层函数可pickle）。
    返回 {key: (ic, wr, ann, mdd, trades), ..., "bh": (ann, mdd)}。"""
    import datetime as _dt
    try:
        out = {}
        closes = [r["close"] for r in bars]
        rets = logret(closes)
        if len(rets) < 60:
            return None
        nxt = closes[1:]

        def _pack(key, ic=None, bt=None, wr=None):
            out[key] = (ic,
                        bt["winrate"] if bt else wr,
                        bt["ann"] if bt else None,
                        bt["mdd"] if bt else None,
                        bt["trades"] if bt else None)

        # 状态序列（日线IC用）
        dif_s, dea_s, _ = calc_macd(closes)
        kd, dd, _ = calc_kdj(bars)
        r6s = calc_rsi(closes, 6)
        _, bu_s, bl_s = calc_boll(closes)
        ma60s = sma_period(closes, 60)
        states = {
            "macd": [1 if (a is not None and b is not None and a > b)
                     else -1 for a, b in zip(dif_s, dea_s)],
            "kdj": [1 if (a is not None and b is not None and a > b)
                    else -1 for a, b in zip(kd, dd)],
            "rsi": [(-1 if v is None else (1 if v < 50 else -1))
                    for v in r6s],
            "boll": [(1 if (lo is not None and cl < lo)
                      else -1 if (up is not None and cl > up) else 0)
                     for cl, up, lo in zip(closes, bu_s, bl_s)],
            "ma_trend": [1 if (m is not None and c > m) else -1
                         for c, m in zip(closes, ma60s)],
            "composite": _research_daily_scores(bars),
        }
        sigs_all = {"macd": _sig_macd(bars), "kdj": _sig_kdj(bars),
                    "rsi": _sig_rsi(bars), "boll": _sig_boll(bars),
                    "ma_trend": _sig_ma_trend(bars)}
        rp0 = CFG.RISK_PARAMS["稳健"]
        for key in ("macd", "kdj", "rsi", "boll", "ma_trend"):
            ic = _rank_ic(states[key][:-1], nxt)
            bt = _bt_events(bars, sigs_all[key], rp0) if sigs_all[key] \
                else None
            _pack(key, ic=ic, bt=bt)
        # composite：状态IC + 三档事件回测
        stc = states["composite"]
        ic = _rank_ic([s for s in stc[:-1] if s is not None],
                      [r for s, r in zip(stc[:-1], nxt) if s is not None])
        _pack("composite", ic=ic)
        for mode, rp in CFG.RISK_PARAMS.items():
            sg_ = _composite_signals(bars, rp, use_chips=False)
            bt = _bt_events(bars, sg_, rp) if sg_ else None
            _pack(f"composite:{mode}", bt=bt)
        # L1形态：逐步匹配 up_prob 的 IC 与方向命中率
        W = W_WINDOW
        ups, nxts = [], []
        for i in range(W, len(rets) - W + 1, 5):
            cur = znorm(rets[i - W:i])
            d_arr = _px_distances(rets[:i], cur, W)
            cand = [d_arr[k] for k in range(len(d_arr))
                    if k + W <= i - W]
            if len(cand) < 6:
                continue
            cand.sort()
            idxs = sorted(range(len(d_arr)),
                          key=lambda k2: d_arr[k2])[:CFG.TOPK]
            tot = ups_n = 0
            for k2 in idxs:
                j = k2 + W
                if j < len(bars) - 1:
                    tot += 1
                    ups_n += 1 if bars[j + 1]["close"] > bars[j]["close"] \
                        else 0
            if tot >= 5:
                ups.append(ups_n / tot)
                nxts.append(bars[i + 1]["close"] / bars[i]["close"] - 1)
        if len(ups) >= 20:
            ic = _rank_ic(ups, nxts)
            dirhit = sum(1 for u, r in zip(ups, nxts)
                         if (u > 0.5) == (r > 0)) / len(ups)
            out["l1_pattern"] = (ic, dirhit, None, None, None)
        # 买入持有基准
        years = max((_dt.date.fromisoformat(bars[-1]["date"])
                     - _dt.date.fromisoformat(bars[0]["date"])
                     ).days / 365.25, 0.5)
        tot_ret = bars[-1]["close"] / bars[0]["close"] - 1
        bh_ann = (1 + tot_ret) ** (1 / years) - 1 if tot_ret > -1 else -1.0
        peak = mdd = eq = 0.0
        eq = 1.0
        for a, b in zip(closes, closes[1:]):
            eq *= b / a
            peak = max(peak, eq)
            if peak > 0:
                mdd = min(mdd, eq / peak - 1)
        out["bh"] = (bh_ann, mdd)
        return out
    except Exception:
        log.exception("research_one 失败")
        return None


def run_full_a_research(min_bars=400, limit=0, progress=print):
    """全A样本研究：逐股回测7类算法 + 信号IC，跨股票聚合统计。

    返回 {"meta": {...}, "algos": {key: {...}}, "buyhold": {...}}。
    指标口径：
    - IC = 每股 spearman(信号状态T, 次日收益率T+1) 的中位数（跨股聚合）
    - 胜率/年化/回撤 = 每股事件回测（信号日收盘成交+ATR止损）后取中位数
    - 买入持有为同区间基准（中位年化/中位回撤）"""
    with db_conn() as conn:
        codes = [r[0] for r in conn.execute(
            "SELECT code FROM daily_bars GROUP BY code "
            "HAVING COUNT(*) >= ? AND code NOT LIKE 'bj%'",
            (min_bars,)).fetchall()]
    if limit:
        codes = codes[:limit]
    if progress:
        progress(f"研究样本：{len(codes)} 只（≥{min_bars}根日K）")
    algo_stats = {}       # key -> dict of lists
    bh_ann, bh_mdd = [], []
    ALGOS = (("macd", "MACD金叉死叉"), ("kdj", "KDJ金叉死叉"),
             ("rsi", "RSI超买超卖"), ("boll", "布林带回归"),
             ("ma_trend", "MA20/60趋势"), ("composite", "多维评分"),
             ("l1_pattern", "L1形态up_prob"))

    def _acc(key):
        return algo_stats.setdefault(key, {
            "ic": [], "wr": [], "ann": [], "mdd": [], "trades": []})

    # ---- 多进程分块跑全A ----
    from concurrent.futures import ProcessPoolExecutor
    CH = 400
    n_done = [0]
    for ci in range(0, len(codes), CH):
        chunk = codes[ci:ci + CH]
        with db_conn() as conn:
            ph = ",".join("?" for _ in chunk)
            rws = conn.execute(
                f"SELECT code,date,open,high,low,close,vol FROM ("
                f" SELECT *, ROW_NUMBER() OVER (PARTITION BY code "
                f" ORDER BY date DESC) rn FROM daily_bars "
                f" WHERE code IN ({ph})"
                f") WHERE rn<=1000 ORDER BY code, date", chunk).fetchall()
        by = {}
        for c, d, o, h, l, cl, v in rws:
            by.setdefault(c, []).append(
                {"date": d, "open": o, "high": h, "low": l,
                 "close": cl, "vol": v or 0.0})
        bars_list = [b for b in by.values() if len(b) >= min_bars]
        del rws, by
        try:
            with ProcessPoolExecutor(max_workers=6) as ex:
                for res in ex.map(_research_one, bars_list):
                    if not res:
                        continue
                    n_done[0] += 1
                    for key, vals in res.items():
                        if key == "bh":
                            if vals[0] is not None:
                                bh_ann.append(vals[0])
                                bh_mdd.append(vals[1])
                            continue
                        a = _acc(key)
                        ic, wr, ann, mdd, trades = vals
                        if ic is not None:
                            a["ic"].append(ic)
                        if wr is not None:
                            a["wr"].append(wr)
                        if ann is not None:
                            a["ann"].append(ann)
                        if mdd is not None:
                            a["mdd"].append(mdd)
                        if trades is not None:
                            a["trades"].append(trades)
        except Exception:
            log.exception("研究多进程失败，退回单进程")
            for bars in bars_list:
                res = _research_one(bars)
                if not res:
                    continue
                for key, vals in res.items():
                    if key == "bh":
                        if vals[0] is not None:
                            bh_ann.append(vals[0])
                            bh_mdd.append(vals[1])
                    else:
                        a = _acc(key)
                        ic, wr, ann, mdd, trades = vals
                        if ic is not None:
                            a["ic"].append(ic)
                        if wr is not None:
                            a["wr"].append(wr)
                        if ann is not None:
                            a["ann"].append(ann)
                        if mdd is not None:
                            a["mdd"].append(mdd)
                        if trades is not None:
                            a["trades"].append(trades)
        if progress:
            progress(f"研究进度 {min(ci + CH, len(codes))}/{len(codes)} "
                     f"(有效{n_done[0]})")

    def _med(lst):
        if not lst:
            return None
        s = sorted(lst)
        n = len(s)
        return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2

    out = {"meta": {"n_codes": n_done[0], "min_bars": min_bars,
                    "ts": time.strftime("%Y-%m-%d %H:%M")}, "algos": {}}
    for key, label in ALGOS:
        a = algo_stats.get(key, {})
        out["algos"][key] = {
            "label": label,
            "n_ic": len(a.get("ic", [])),
            "ic_med": _med(a.get("ic", [])),
            "ic_pos": (sum(1 for x in a.get("ic", []) if x > 0)
                       / len(a["ic"])) if a.get("ic") else None,
            "wr_med": _med(a.get("wr", [])),
            "ann_med": _med(a.get("ann", [])),
            "mdd_med": _med(a.get("mdd", [])),
            "trades_med": _med(a.get("trades", [])),
        }
    for mode in CFG.RISK_PARAMS:
        a = algo_stats.get(f"composite:{mode}", {})
        out["algos"][f"composite:{mode}"] = {
            "label": f"多维评分·{mode}",
            "n_ic": len(a.get("ic", [])), "ic_med": None, "ic_pos": None,
            "wr_med": _med(a.get("wr", [])),
            "ann_med": _med(a.get("ann", [])),
            "mdd_med": _med(a.get("mdd", [])),
            "trades_med": _med(a.get("trades", [])),
        }
    out["buyhold"] = {"ann_med": _med(bh_ann), "mdd_med": _med(bh_mdd),
                      "n": len(bh_ann)}
    return out


def main():
    try:    # GBK 控制台无法编码的字符（如 ⚠️）降级为 ?，防打印崩溃
        sys.stdout.reconfigure(errors="replace")
        sys.stderr.reconfigure(errors="replace")
    except Exception:
        pass
    argv = sys.argv[1:]
    do_push = "--push" in argv
    argv = [a for a in argv if a != "--push"]
    do_refresh = "--refresh-cache" in argv
    argv = [a for a in argv if a != "--refresh-cache"]
    do_ablation = "--ablation" in argv
    argv = [a for a in argv if a != "--ablation"]
    ablation_limit = 0
    if "--ablation-limit" in argv:
        try:
            ablation_limit = int(argv[argv.index("--ablation-limit") + 1])
            del argv[argv.index("--ablation-limit"):argv.index("--ablation-limit") + 2]
        except (ValueError, IndexError):
            _i = argv.index("--ablation-limit")
            del argv[_i:_i + 2]
    ablation_workers = 3
    if "--ablation-workers" in argv:
        try:
            ablation_workers = max(1, int(argv[argv.index("--ablation-workers") + 1]))
            del argv[argv.index("--ablation-workers"):argv.index("--ablation-workers") + 2]
        except (ValueError, IndexError):
            _i = argv.index("--ablation-workers")
            del argv[_i:_i + 2]
    do_backfill = "--backfill" in argv
    argv = [a for a in argv if a != "--backfill"]
    do_clean = "--clean" in argv
    argv = [a for a in argv if a != "--clean"]
    do_research = "--research" in argv
    argv = [a for a in argv if a != "--research"]
    do_v4 = "--v4" in argv
    argv = [a for a in argv if a != "--v4"]
    do_tiers = "--tiers" in argv
    argv = [a for a in argv if a != "--tiers"]
    do_tiers_bt = "--tiers-backtest" in argv
    argv = [a for a in argv if a != "--tiers-backtest"]
    do_picks_bt = "--picks-backtest" in argv
    argv = [a for a in argv if a != "--picks-backtest"]
    picks_seg = "full"
    if "--picks-seg" in argv:
        _i = argv.index("--picks-seg")
        if _i + 1 < len(argv) and not argv[_i + 1].startswith("-"):
            picks_seg = argv[_i + 1]
            del argv[_i:_i + 2]
        else:
            del argv[_i]
    tier_filter = []
    while "--tier" in argv:
        _i = argv.index("--tier")
        if _i + 1 < len(argv) and not argv[_i + 1].startswith("-"):
            tier_filter.append(argv[_i + 1])
            del argv[_i:_i + 2]
        else:
            del argv[_i]
    universe = "all"
    if "--universe" in argv:
        _i = argv.index("--universe")
        if _i + 1 < len(argv) and argv[_i + 1] in ("all", "main", "etf",
                                                   "all_etf"):
            universe = argv[_i + 1]
            del argv[_i:_i + 2]
        else:
            del argv[_i]
    do_ai_tier = "--ai-tier" in argv
    argv = [a for a in argv if a != "--ai-tier"]
    do_refresh_etf = "--refresh-etf" in argv
    argv = [a for a in argv if a != "--refresh-etf"]
    v4_limit = 0
    if "--v4-limit" in argv:
        _i = argv.index("--v4-limit")
        try:
            v4_limit = int(argv[_i + 1])
            del argv[_i:_i + 2]
        except (ValueError, IndexError):
            del argv[_i]
    if do_ablation and True:
        run_cli_ablation(limit=ablation_limit, workers=ablation_workers,
                         progress=print)
        if not argv:
            return
    if do_refresh_etf:
        n = refresh_etf_codes(progress=print)
        print(f"ETF 代码表: {n} 只")
        st = backfill_etf_history(progress=print, workers=6)
        print(f"ETF 回填: 待处理{st.get('todo', 0)} 成功{st.get('ok', 0)} "
              f"失败{st.get('fail', 0)} 可用(≥200根){st.get('bar_ok', 0)}")
        if not argv:
            return
    if do_backfill and True:
        backfill_full_market(progress=print)
        if not argv:
            return
    if do_clean and True:
        st = clean_daily_db(fix=True, progress=print)
        print(f"清洗完成: 删除{st['deleted']}根 重拉{st['refetched']}只 "
              f"退市{st['delisted']}只 停牌{st['suspend']}只")
        if not argv:
            return
    if do_research and True:
        import json as _json
        r = run_full_a_research(progress=print)
        print("\n" + "=" * 72)
        print(f"全A研究 (n={r['meta']['n_codes']}只, "
              f"≥{r['meta']['min_bars']}根K)  {r['meta']['ts']}")
        print(f"{'算法':<18}{'IC中位':>8}{'IC>0占比':>9}{'胜率中位':>9}"
              f"{'年化中位':>9}{'回撤中位':>9}{'交易中位':>8}")
        for key, a in r["algos"].items():
            f = lambda v, m=100, d="%": "-" if v is None else f"{v * m:+.2f}{d}"
            print(f"{a['label']:<18}"
                  f"{f(a['ic_med'], 100, ''):>8}"
                  f"{f(a['ic_pos'], 100):>9}"
                  f"{f(a['wr_med']):>9}"
                  f"{f(a['ann_med']):>9}"
                  f"{f(a['mdd_med']):>9}"
                  f"{a['trades_med'] if a['trades_med'] is not None else '-':>8}")
        bh = r["buyhold"]
        print(f"{'买入持有(基准)':<18}{'-':>8}{'-':>9}{'-':>9}"
              f"{bh['ann_med']*100:+.2f}%{bh['mdd_med']*100:+.2f}%{'-':>8}")
        print("注：IC=信号状态与次日收益的spearman相关(跨股中位)；"
              "胜率/年化/回撤为每股事件回测后跨股中位（含样本内成分，"
              "实际选策略请用消融的训练/验证口径）")
        if not argv:
            return
    if do_v4 and True:
        r = run_v4_research(limit=v4_limit, progress=print)
        _v4_print_report(r)
        if not argv:
            return
    if do_tiers and True:
        if do_ai_tier:
            _conf = picks_conf()
            _tier, _why = ai_choose_tier(pref=_conf["risk_pref"])
            print(f"AI 选中档位：{_tier}（{_why}）")
            tier_filter = [_tier]
        print(tier_report_text(tiers=tier_filter or None, universe=universe))
        if not argv:
            return
    if do_tiers_bt and True:
        res = tier_eval(segment="full", tiers=tier_filter or None,
                        progress=print, universe=universe)
        _uni = "全A" if universe == "all" else "主板"
        print("\n" + "=" * 76)
        print(f"v6.1 三档回测（全期 2022-09 ~ 最新 · {_uni}，"
              f"相位平均，含全部费用）")
        for tier, m in res.items():
            b = m.get("bench") or {}
            print(f"[{tier}] {m['range'][0]} ~ {m['range'][1]}  "
                  f"年化 {m['ann']*100:+.1f}%  回撤 {m['mdd']*100:+.1f}%  "
                  f"Sharpe {(m['sharpe'] or 0):+.2f}  交易 {m['trades']}")
            if b.get("ann") is not None:
                print(f"    基准 {m['benchmark']}  年化 {b['ann']*100:+.1f}%  "
                      f"超额 {(m['excess_total'] or 0)*100:+.1f}pp  "
                      f"（相位区间 {m['phase_ann_min']*100:+.1f}% ~ "
                      f"{m['phase_ann_max']*100:+.1f}%）")
        print("=" * 76)
        print("注：历史统计研究，不构成投资建议。")
        if not argv:
            return
    if do_picks_bt and True:
        print(tier_picks_report_text(segment=picks_seg,
                                     tiers=tier_filter or None,
                                     universe=universe))
        if not argv:
            return
    if do_refresh and True:
        print("刷新缓存数据库（全市场代码表/分层）...")
        refresh_all_codes(print)
        print("完成。")
        if not argv:
            return
    if argv:
        code_in = " ".join(argv)
    else:
        try:
            code_in = input("请输入股票代码（如 002241 / 600519）：")
        except EOFError:
            return
    try:
        full = normalize_code(code_in)
    except ValueError as e:
        print(f"错误: {e}")
        sys.exit(1)

    print("\n拉取数据并计算中...")
    res = analyze(full, progress=print)
    q, tp, pred = res["quote"], res["t_pred"], res["pred"]

    print("=" * 68)
    print(f"{q['name']} ({res['full_code']})  快照 {q['time']}")
    if res.get("pre_open"):
        print(f"昨收 {res['prev_close']:.2f} | [未开盘·T日预测锚定昨收] "
              f"| 现价 {q['price']:.2f} "
              f"({(q['price']/res['prev_close']-1)*100:+.2f}%)")
    else:
        print(f"昨收 {res['prev_close']:.2f} | 今开 {q['open']:.2f} "
              f"(缺口 {res['gap_today']:+.2f}%) | 现价 {q['price']:.2f} "
              f"({(q['price']/res['prev_close']-1)*100:+.2f}%)"
              + ("  [含盘中实时bar]" if res["has_live"] else ""))
    idx_txt = (f"{res['idx_chg_today']:+.2f}%"
               if res["idx_chg_today"] is not None else "未知")
    vr_txt = (f"量比 {res['vr_now']:.2f}（{res['cur_regime']}）"
              if res["vr_now"] is not None else "数据不足")
    sec_txt = (f"{res['sector_name']} {res['sector_chg_today']:+.2f}%"
               if res["sector_name"] and res["sector_chg_today"] is not None
               else "未知")
    print(f"大盘(上证) {idx_txt} | 板块 {sec_txt} | 本股量能 {vr_txt}")
    print(f"市场状态: {res.get('phase', '未知')}")

    print("-" * 68)
    print(f"今日(T)预测 [锚定{res.get('anchor', '今开')}]")
    print(f"{'分位':<6}{'收盘':>10}{'最高':>10}{'最低':>10}")
    for p in (10, 25, 50, 75, 90):
        print(f"P{p:<5}{tp['cl'][p]:>10.2f}{tp['hi'][p]:>10.2f}{tp['lo'][p]:>10.2f}")
    print(f"开盘->收盘 上行概率 {tp['up_prob']*100:.0f}%{_up_prob_tag(tp)}   "
          f"有效样本 {res['src_n']}/{len(res['samples'])}"
          f"（{res['filter_note']}）")
    lv = res.get("levels") or []
    if len(lv) > 1:
        print("分层上行概率: " + " | ".join(
            f"{x['label']} {x['up_prob']*100:.0f}%(n={x['n']})" for x in lv)
             + "  [融合权重 L1 0.6 L2 0.3 L3 0.1]")
    if res.get("pool_note"):
        print(res["pool_note"])
    if res["has_live"] and res["clamped"]:
        print(f"[盘中实时修正] 已实现最高 {res['live_high']:.2f} / "
              f"最低 {res['live_low']:.2f}，已并入预测区间")

    print("-" * 68)
    print("-" * 68)
    print(f"{res.get('next_label', '次日(T+1)')}预测: 开{pred['open']:.2f} 收{pred['close']:.2f} "
          f"高{pred['high']:.2f} 低{pred['low']:.2f}")
    
    # 多日预测
    multi = res.get("multi_pred")
    if multi:
        print("-" * 68)
        print("多日预测趋势（基于相似样本统计分布"
              + ("，T+1上行概率取sm701" if tp.get("prob_source") else "")
              + "）")
        print(f"{'周期':<8}{'收盘预测':>10}{'最高预测':>10}{'最低预测':>10}{'上行概率':>10}{'累计涨跌':>10}")
        for mp in multi:
            print(f"{mp['label']:<8}"
                  f"{mp['price_cl']:>10.2f}"
                  f"{mp['price_hi']:>10.2f}"
                  f"{mp['price_lo']:>10.2f}"
                  f"{mp['up_prob']*100:>9.0f}%"
                  f"{mp['cum_cl']*100:>+9.1f}%")

    cp_ = res.get("chips")
    if cp_:
        print("-" * 68)
        print("筹码参考")
        print(f"  平均成本 {cp_['avg_cost']:.2f} | 现价 {cp_['cur']:.2f} "
              f"| 获利盘 {cp_['profit']*100:.0f}%")
        if cp_["p5"] and cp_["p95"]:
            print(f"  90%筹码区间 {cp_['p5']:.2f} ~ {cp_['p95']:.2f}")
        lv_txt = []
        if cp_["sup"]:
            lv_txt.append(f"支撑位 {cp_['sup']:.2f}")
        if cp_["res"]:
            lv_txt.append(f"压力位 {cp_['res']:.2f}")
        if lv_txt:
            print("  " + " | ".join(lv_txt))

    act = res.get("action")
    if act:
        print("-" * 68)
        print("综合评估(买卖点)")
        if act.get("band_note"):
            print("  ◆ " + act["band_note"])
        for lab, sc, note in act["items"]:
            mark = "+" if sc > 0 else ("-" if sc < 0 else "·")
            print(f"  [{mark}] {lab}  {note}")
        print(f"  合计 {act['score']:+d} → {act['verdict']}")

    print("-" * 68)
    print("相似历史参考日期（含 量能/大盘 匹配）")
    print(f"{'T日':<12}{'T+1日':<12}{'次日涨跌':>10}  标记")
    for s in res["samples"]:
        mark = ""
        if s.get("regime") == res.get("cur_regime"):
            mark += "[量]"
        if s.get("idx_chg") is not None and abs(s["idx_chg"]) <= 0.8:
            mark += "[盘]"
        n1_cl = s.get("n1_cl")
        n1_cl_str = f"{n1_cl*100:>+8.2f}%" if n1_cl is not None else "N/A"
        print(f"{s['t_date']:<12}{s.get('n1_date', 'N/A'):<12}"
              f"{n1_cl_str:>10}  {mark}")

    print("-" * 68)
    sigs = res["signals"]
    print(f"近期买卖信号（每日一个，按优先级合并）")
    for i, day, typ, txt in sigs[-12:]:
        tag = "买" if typ == "BUY" else "卖"
        print(f"  {day} [{tag}] {txt}")
    if not sigs:
        print("  近期无")
    
    # 回测统计
    bt = res.get("bt_stats")
    if bt:
        print("-" * 68)
        print("回测统计（样本内全部信号）")
        print(f"  总交易 {bt['trades']} 笔 | 已平仓 {bt['closed']} 笔 | 盈利 {bt['wins']} 笔")
        if bt.get("winrate") is not None:
            print(f"  胜率 {bt['winrate']*100:.1f}% | 区间收益 {bt['total']*100:+.1f}%"
                  f" | 年化收益 {bt['ann']*100:+.1f}%"
                  f" | 最大回撤 {bt['mdd']*100:.1f}%")
        if bt.get("floating") is not None:
            print(f"  未平仓浮盈 {bt['floating']*100:+.1f}%")

    print("=" * 68)
    print(f"作者：{AUTHOR}  邮箱：{AUTHOR_EMAIL}  QQ：{AUTHOR_QQ}")
    print(DISCLAIMER)

    if do_push:
        print("-" * 68)
        push_report(full, res)


def _cli_ablation_one(item, idx, total, progress, t0, counter, lock):
    """单股消融工作单元：读缓存近千根K并跑 run_ablation。"""
    import time as _time
    code, name, _cap = item
    try:
        with db_conn() as conn:
            bars = _db_rows(conn, code)[-ABL_BARS:]
    except Exception as e:
        progress(f"[{idx}/{total}] {code} 读取缓存失败 {type(e).__name__}: {e}")
        return None
    if len(bars) < 250:
        return None
    try:
        r = run_ablation(code, bars)
    except Exception as e:
        with lock:
            progress(f"[{idx}/{total}] {code} {type(e).__name__}: {e}")
        return None
    with lock:
        counter[0] += 1
        if counter[0] % 10 == 0 or counter[0] == total:
            progress(f"进度 {counter[0]}/{total}  用时 {_time.time()-t0:.0f}s")
    if r and r.get("mode_candidates"):
        return {"code": code, "name": name, "res": r}
    return None


def run_cli_ablation(limit=0, workers=3, progress=None):
    """周末全A消融（CLI）：limit>0 取市值前 N 只，<=0 跑全市场非 ST 个股；
    workers>1 时线程池并行（run_ablation 内部指标/信号计算本就串行，
    外层并行使每批互不争锁）。聚合各风险档验证段中位 + 最佳策略票选，
    结果写 logs/ablation-<日期>.json/.md。只读缓存不联网。"""
    import time as _time
    from collections import Counter, defaultdict
    from concurrent.futures import ThreadPoolExecutor
    import json as _json
    progress = progress or (lambda m: print(m, flush=True))
    workers = max(1, int(workers))
    ts = _time.strftime("%Y%m%d")
    with db_conn() as conn:
        if limit and limit > 0:
            pool = conn.execute(
                "select code, name, mktcap from stocks "
                "where tier in ('大盘','中盘','小盘') and mktcap > 0 "
                "order by mktcap desc limit ?", (int(limit),)).fetchall()
        else:
            pool = conn.execute(
                "select code, name, mktcap from stocks "
                "where tier in ('大盘','中盘','小盘') and mktcap > 0 "
                "order by mktcap desc").fetchall()
    if not pool:
        progress("股票池为空")
        return
    progress(f"消融股票池: {len(pool)} 只（workers={workers}）")
    per = []
    t0 = _time.time()
    counter = [0]
    lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_cli_ablation_one, item, i + 1, len(pool), progress,
                          t0, counter, lock)
                for i, item in enumerate(pool)]
        for fut in futs:
            r = fut.result()
            if r:
                per.append(r)
    if not per:
        progress("全池消融失败（缓存波动不足/数据不足）")
        return
    progress(f"消融完成 {len(per)}/{len(pool)}（用时 {_time.time()-t0:.0f}s），聚合中…")

    def _med(vals):
        vals = sorted(v for v in vals if v is not None)
        if not vals:
            return None
        n_ = len(vals)
        return vals[n_ // 2] if n_ % 2 else (vals[n_ // 2 - 1] + vals[n_ // 2]) / 2

    stats = {}
    counts = {m: Counter() for m in ("保守", "稳健", "激进")}
    ann_by_mode = defaultdict(list)
    for item in per:
        r = item["res"]
        for mode, strat in (r.get("mode_candidates") or {}).items():
            if not strat:
                continue
            counts[mode][strat.get("label") or strat.get("algo") or "?"] += 1
            v = strat.get("val") or {}
            if v.get("ann") is not None:
                ann_by_mode[mode].append(float(v["ann"]))
    for mode in ("保守", "稳健", "激进"):
        stats[mode] = {
            "top_strategies": counts[mode].most_common(8),
            "val_ann_median": _med(ann_by_mode[mode]),
            "n_val": len(ann_by_mode[mode]),
        }
    summary = {
        "ts": _time.strftime("%Y-%m-%d %H:%M:%S"),
        "pool_n": len(pool),
        "ran_n": len(per),
        "limited_to": limit or "全A",
        "workers": workers,
        "by_mode": stats,
        "per_code": [
            {"code": x["code"], "name": x["name"],
             "picked": {m: ({"label": s.get("label"),
                             "val_ann": (s.get("val") or {}).get("ann"),
                             "val_wr": (s.get("val") or {}).get("winrate"),
                             "val_mdd": (s.get("val") or {}).get("mdd")}
                            if s else None)
                        for m, s in (x["res"].get("mode_candidates") or {}).items()}}
            for x in per],
    }
    os.makedirs("logs", exist_ok=True)
    with open(f"logs/ablation-{ts}.json", "w", encoding="utf-8") as f:
        _json.dump(summary, f, ensure_ascii=False, indent=2)
    md = [f"# 周末全A消融报告 {summary['ts']}",
          "",
          "- 股票池：%s %d 只（实际消融 %d 只，workers=%d）" % (
              "全市场非ST" if not limit else f"市值前 {summary['pool_n']}",
              summary['pool_n'], summary['ran_n'], workers),
          "",
          "| 风险档 | 验证段年化中位 | 样本 | 最佳策略票选 Top |", "|---|---:|---:|---|"]
    for mode in ("保守", "稳健", "激进"):
        s = stats[mode]
        top = "; ".join(f"{k} ×{v}" for k, v in s["top_strategies"][:4]) or "-"
        md.append(f"| {mode} | {'%+.2f%%' % (s['val_ann_median']*100) if s['val_ann_median'] is not None else '-'} "
                  f"| {s['n_val']} | {top} |")
    md.append("")
    md.append("*近 1000 根K，训练/验证 3:1 切分，动态权重因果在线更新；"
              "历史统计研究，不构成投资建议。*")
    with open(f"logs/ablation-{ts}.md", "w", encoding="utf-8") as f:
        f.write("\n".join(md))
    progress(f"报告: logs/ablation-{ts}.md（总用时 {_time.time()-t0:.0f}s）")


def _cleanup():
    """程序退出时清理线程池，避免僵尸线程。"""
    try:
        _SHARED_EX.shutdown(wait=False)
    except Exception:
        pass
    try:
        _BG_EX.shutdown(wait=False)
    except Exception:
        pass


atexit.register(_cleanup)


if __name__ == "__main__":
    main()
