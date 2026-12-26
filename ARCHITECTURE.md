# 架构说明 · 股票形态相似度预测系统

> **版本 v7.8.0　更新于 2026-12-20（Qt Fuyao 盘面四页结构化表格）**
> 配套：《README.md》（用户向：功能/快速开始/回测摘要/数据）、`CHANGELOG.md`（版本变更史）、
> `reports/回测复核报告_20260913.md`（审计报告）。
> 本文只讲两件事：**这套东西的架构**、**每个环节用的什么算法**。历史版本（v3.2/v3.3）的架构描述已被本文取代。
> 2026-09-25：**ai-quant 拆分独立仓库**（<https://github.com/Languangxun/ai-quant>，公开）——
> 模拟盘/决策链/状态页（6 图 + 休市日历）/备份均移出本仓库；第六节改写为**对接接口 + CLI 同源回测口径**。
> 2026-09-25 数据源容灾热修：2.1 节重写为**通道策略 / 快照多源 / 日K多源 / 板块多源 / 熔断口径**，
> 覆盖「VPN 一挂全源 Connection refused」与「东财整域连接重置」两类故障（变更索引见第七节）。

---

## 一、总体架构

```
 Windows 开发机（主战场）                                    可选：香橙派 / 下游系统
 ┌───────────────────────────────────────────────┐        ┌────────────────────────────┐
 │ stock_gui.py   = 唯一算法源（单体）            │        │ ~/stock_predict.py         │
 │   缓存层 │ 数据获取 │ 指标 │ 分析 │ 三档引擎 │GUI│ ──────▶│  CLI 单文件（含缓存层）      │
 │                                               │ build_ │  分析 / 回测 / --push       │
 │ stock_predict.py  （由 build_cli.py 生成）     │ cli.py │        │                    │
 ├───────────────────────────────────────────────┤        │        ▼                    │
 │ backtests/   研究脚本（回测/消融，33 个）      │        │ ~/ai-quant/memory/inbox/    │
 │ factor_lab/  因子穷举与验证框架                │        │  （JSON 报告收件箱）         │
 │ external/    sm701 外接算法适配层（数据在桌面）   │        │                            │
 │ plugins/     插件（交易记录/账户联动）         │        ├────────────────────────────┤
 │ research/    回测产物（+ legacy/results 归档） │        │ ~/webapp/stock_web.py       │
 │ reports/     生成类报告（清洗/审计/审查）      │ ──────▶│  systemd :8010              │
 │ dist/        发布包（gitignore）               │  部署  │  完整版 / 轻量 /text /lite   │
 └───────────────────────────────────────────────┘        └────────────────────────────┘
                │
                ▼  SQLite  stock_cache.db（行情缓存 + 代码表 + adjust + 元数据）
```

### 1.1 目录职责（v6.1.3 已整理）

| 路径 | 职责 |
|---|---|
| `stock_gui.py` | **唯一算法源**：内嵌缓存层 + 数据获取 + 指标 + 分析 + **三档组合引擎** + **13 类消融信号** + AI 客户端 + Tkinter GUI |
| `stock_predict.py` | CLI 生成物（`build_cli.py` 抽取拼装），**勿手改** |
| `auto_lines.py` | **纯脚本自动画线**（v7.4.6）：读缓存日K，多尺度枢轴 + ATR/成交量加权 + 多轮精修输出支撑/压力/趋势/通道/箱体；CLI 可独立运行，GUI「自动画线」按钮复用 |
| `studio_strategies/` | 从「股票策略工坊」导入的自定义策略 JSON 副本（v6.6.0；规则引擎读取，设置→外部策略维护） |
| `external/` | **外接算法适配层**（v7.3.0；v7.4.0 兼容 sm701 新克隆；v7.5.2 兼容 sm702/UTC crypto；v7.5.21 云 API 兜底）：`sm701_ext.py` 为 sm70x 桌面库（数据+模型在仓库外，git 不分发）的唯一接入入口——模型定位（CRLF 容错/Booster 缓存）/行情库只读（sm701 原生表或 `global_daily.db` 统一表）/概率复算/买卖点信号/`sm70x_series()` 关于页署名；`sm701_cloud.py` 为 StockModel 云 API 客户端（`/v1/predict` 最新一日概率、`/v1/balance`、`/health`，节流+缓存，仅本地无模型时兜底）；缺库/缺预测文件自动降级；适配层代码入库，仅 sm70x/global 数据目录不入库 |
| `assets/smlogo.png` | 关于页「Powered by」品牌图（v7.5.2；仅检测到外接 sm70x 时加载，不是模型/数据） |
| `check_open_source.py` | **开源隔离自检**（v7.5.2）：扫描 git 跟踪 + 未忽略新文件，拦截 sm70x 目录/行情库/特征/模型/预测、改名 LightGBM 模型内容与 API Key |
| `build_cli.py` | GUI → CLI 打包器；按锚点注释抽取「缓存块」「算法块」，并做 tkinter 残留 / 语法校验 |
| `run_backtest.sh` | **一键全量回测**（GUI 工具菜单/数据工具页与桌面快捷方式共用入口）：全期/样本外/强势段 → 全市场逐股，`--yearly` 加逐年；日志 `research/oneclick_backtest_*.log`，结束自动打开仪表盘；GUI 侧由 `_ext_spawn` 子进程承载、日志回流 |
| `stock_firstaid.py` | 数据源急救箱（独立于 GUI）：候选域体检 `--check` / 把实测可用K线源写回 ini / `--ai` 求救（AI 只提议 URL，实测验证后才采用） |
| `setup_deps.py` / `setup_deps.sh` / `setup_deps.bat` | **一键依赖修复**（v7.8.1，纯标准库，Win/Linux/macOS 通用）：复用或创建 `.venv`（Windows 为 `Scripts\python.exe`，POSIX 为 `bin/python`）→ 用目标解释器 pip 安装 `requirements-client.txt` → 失败按 默认源→清华→阿里云 轮换重试 → 子进程 import 自检（可选包 PySide6 缺失不阻断）→ 输出 tk/Qt 平台插件排错提示；`--check` 仅体检、`--skip-qt` 过滤 PySide6、`--system` 装当前解释器、`--venv` 指定目录；客户端包随包分发 |
| `backtests/` | 研究脚本：标准回测、三档分段、荐股逐笔、10 万组合回测、策略消融，以及历史实验（因子/退出/横截面/激进双引擎）。全部带项目根路径引导，根目录直接运行 |
| `factor_lab/` | 因子级消融框架（21 原子因子、**面板窗口 2000 交易日**（2026-09-25 由 1000 提升）、2^21 穷举、BH-FDR 过拟合治理）+ 筹码特征；**2000 日全库面板（1431 只）结论：top 1 万组合全过 BH-FDR、训练/验证相关 0.869、WF 10 折 OOS IC +0.032（9 折正），稳定因子 量能/板块/布林带** |
| `plugins/` | 插件体系（`plugins/api.py` 暴露受控 API，`trade_log.py` 做交易记录与账户联动） |
| `research/` | 回测 JSON/MD 产物；`research/legacy/` 为 v2.x→v4.0.1 归档，`research/legacy/results/` 收纳历史脚本输出 |
| `reports/` | 生成类报告：数据清洗（`清洗报告_*.md`）、复权体检（`复权体检_*.md`）、数据异常（`数据异常报告_*.md`）、回测复核审计、代码审查 |
| `dist/` | 发布包产物（`stock-analyzer-client-*.zip` / `research_v*.zip`），不入库 |
| `stock_web.py` / `pi_stock_web.py` | Web 端两个变体（弱化独立实现，见第五节） |

### 1.2 关键架构约束（为什么这么设计）

1. **单文件算法源**：算法只改 `stock_gui.py` 一处，GUI/CLI/研究脚本天然同源，杜绝口径分叉；代价是不能拆模块，靠区块注释（内嵌缓存层 / 数据获取 / 指标 / 分析 / 三档引擎 / GUI）分层弥补。
2. **生成物不可手改**：`stock_predict.py` 由脚本生成；改算法后必须 `python build_cli.py`。
3. **口径隔离（v6.1.2）**：标的池有 4 个口径（`all`/`main`/`etf`/`all_etf`），
   **横截面排名在各自基数池内做**（`tier_rank_base`），加入 ETF 后既有全A/主板数字仍逐项可比。
4. **发布安全（v6.1.1 起；v7.5.2 扩展）**：`build_client_zip.py` **绝不打包本地
   `stock_gui.ini`**（内含 API Key），改为空 Key 模板，且打包后**全包扫描
   `sk-` / `sk_` / `oc_sk_` 模式**，并用 `check_open_source.py` 扫描 git
   跟踪/未忽略文件中的 sm70x 模型、行情库、特征、预测与改名模型内容，
   命中即删除产物/失败退出。
5. **研究产物不入仓的边界**：单文件 >100MB 的逐对象消融明细（`strategy_ablation_per_stock.json`）
   加入 `.gitignore`，随 Release 研究包分发。

### 1.3 组件职责

| 组件 | 角色 | 说明 |
|---|---|---|
| `stock_gui.py` | 唯一算法源 | Tkinter GUI + 全部算法；同时是研究脚本的引擎来源 |
| `build_cli.py` | 打包器 | 保证 GUI/CLI 同源；有 assert 校验禁止 tkinter 混入算法块 |
| `stock_predict.py` | CLI 生成物 | 纯标准库单文件：分析、`--tiers`/`--tiers-backtest`/`--picks-backtest`、`--refresh-cache`、`--refresh-etf`、`--backfill`、`--clean`、`--research`、`--push` |
| `backtests/backtest_v61.py` | **标准回测** | 4 口径 × 4 类产品（稳健/均衡/激进 + 荐股），产物 `research/v61_report*.json/md`；跑完自动出图，`--charts-only`/`--compare all` 做**跨版本对比**（`backtests/v61_charts.py`，纯标准库 SVG） |
| `backtests/backtest_strategy_ablation.py` | **策略消融** | 全对象逐个消融（13 类信号 × 3 档风险），覆盖率清单 + 聚合统计 |
| `backtests/backtest_tiers.py` / `backtest_picks_v6.py` | 分段/荐股回测 | `--segment full/val/bull/yearly`、`--universe`、参数敏感性 |
| `backtests/backtest_picks10.py` | **10 万元荐股组合回测（v6.2.0）** | IC 确认层 + 综合分 Top10、组合总资金 10 万（每只约 1/10 仓）、`--capital/--top` 可调 |
| `plugins/trade_log.py` | 插件 | 交易记录、账户资金联动（荐股按可用资金算手数） |
| `~/ai-quant/` | 下游系统（独立仓库） | 常驻模拟盘，2026-09-25 起拆分至 [Languangxun/ai-quant](https://github.com/Languangxun/ai-quant)；接收 `--push` 推送的 `stock_<code>_<date>.json`（见第六节） |

---

## 二、数据层

### 2.0 多市场（v7.0.1：港股/美股/期货/加密）
- **代码前缀**：`hk00700 / usaapl / fugc（GC=F）/ cryptobtcusdt`，与 cn（sh/sz/bj）
  同库同表（daily_bars/quote_cache/minute_cache/stocks），复用全部缓存/显示/
  分时/离线降级链路；`normalize_code` 前缀直通 + 模式感知归一（顶栏市场下拉，
  ini `[market] mode` 持久化）；
- **数据源**：hk/us/futures/crypto 优先直读 sm70x 行情库——sm701 原生表
  （hk_daily/us_daily/fut_daily/crypto_daily）或桌面 `global_daily.db`
  （统一 `daily_bars(market,code,date,open,high,low,close,volume)` +
  `stocks(market,code,name)`，market=HK/US/FUT/CRYPTO）；训练数据源，
  特征口径一致（`_sm701_market_bars`，实现位于 `external/sm701_ext.py`
  外接算法适配层），无库时 Yahoo chart v8 兜底
  （`_yf_chart`，urllib 走 `_http_get` 继承节流/熔断/离线/代理路由）；
  **v7.5.2 加密 UTC / 同源补最新**：crypto 日K按 UTC 00:00 切日，缓存只收
  **已完成 UTC 日**（`_market_last_expected` 返回 UTC 昨日），盘中半根由
  `analyze` 的 UTC 快照实时 bar 合成、不写库；每个 UTC 日首次访问强制
  回补一次刚收完的昨日 bar（`_MKT_FINALIZED`，只拉一次）。sm70x 副本库最新日落后于应有完成日时，
  `_get_daily_market` 用 Yahoo 补齐缺失/最新段（重叠日仍以 sm70x 同源为准），
  避免 crypto 副本停在旧日期时反复判过期或半根K不更新；
  **美股另可选 Twelve Data（v7.1.0）**：配 key 后快照与日K优先走 TD，Yahoo 退为兜底；
  **加密分钟K（v7.5.4）**：`_fetch_minute_market` 优先 Kraken
  `/0/public/OHLC`（1m/5m/15m/30m/60m，跨日滚动 720 根，连续 OHLCV；
  `_kraken_avg_daily_vol` 取同源 5 日均量算量比），失败/未上市回落 Yahoo
  （按 interval 取 2~5 天，不再按 UTC 自然日截断）；
  **国内期货直连源（v7.5.64）**：连续合约 `fuRB0` 等（`_fut_is_domestic`：
  1~2 字母+尾 0）Yahoo 无符号（`RB0=F` 不存在），此前直连只有无效的
  Yahoo、实际全靠副本库/quant；现新增 `_fetch_sina_fut_daily`
  （新浪 `getDailyKLine`，实测 RB0 全历史）与 `_fetch_sina_fut_quote`
  （`nf_` 字段同 `_order_book_fut`）接入 `fetch_market_daily/quote`
  竞速；期货交易日口径 `_fut_trade_date`（21:00 夜盘计下一交易日、
  周五夜计周一、午夜后属当晚交易日）统一供 `_market_today`/
  `_market_last_expected`（夜盘中回退上一交易日、白盘收市取当日）（v7.5.73：`_market_today` 改回自然日口径，交易日只供新鲜度判定——映射 today 会让夜盘快照对不上、实时 bar 不出）；
  国内期货分钟线试 quant `/api/kline?period=<interval>`（不支持则
  拒收回落缓存，不拿日K冒充；新浪分钟接口已下线），国际期货改
  Yahoo 多日窗口；分钟量比补 futures 480 分钟时段；
  `stock_firstaid.py --check` 新增期货（新浪日K+报价）体检套件；
- **策略链（非 cn）**：策略工坊绑定（ini `[studio] bind_市场`，工具→策略工坊窗）
  > **sm70x 直出**（`sm701_paths(market)` 生产集
  `prod_{cn|hk|us|fut|crypto}_h{1,5,10}_tech.txt` + 各市场样本外预测文件；
  `_sm701_live_one` 同源行情实时复算）> 多维评分（无模型/无数据时回退并标注）；- **分市场配置**：自选池 `[watchlist] codes_市场`；交易账本 `{市场}:{实盘|模拟}`
  （`[trade] finance_市场 / short_市场 / leverage_市场 / adaptive_市场 /
  conf_lo_市场 / conf_hi_市场 / basepct_市场 / maxdd_crypto /
  trend_crypto`，v7.5.7 设置→交易/融资；
  v7.5.9 置信度杠杆与趋势闸门；
  T+1/整手仅 A股）；指标参数 `[inds_市场]` 覆盖
  （`INDP()` 线程本地上下文，analyze/run_ablation 入口设置）；
- 涨跌停：`_limit_pct` 非 cn 返回 None（钳制/异常校验自动放行）。

### 2.1 数据源容灾：通道策略 + 快照/日K/板块多源（2026-09-25 热修）

**通道策略 `_open_url()`**：`_PROXY_OPENER`（ini `[proxy]`，通常指向本地 VPN）不再是默认前置通道。
按域名选路：**国内行情域名直连优先（失败再走代理），国外（AI 接口）代理优先（失败再直连）**；
**Tailscale 内网地址强制直连（v7.5.17）**——`_is_tailnet_url()` 识别 `*.ts.net` 域名与
`100.64.0.0/10` CGNAT IP，本地代理转发不了 100.x，此类 URL 不进代理通道；
代理端口被拒（VPN 未开/重启中）自动旁路 120s，避免每次请求双倍超时。国内域名集合见
`_DOMESTIC_SUFFIX`（eastmoney/gtimg/qq/sina/163/sse/szse/cninfo/csindex）。
这修复了「VPN 一挂全部源报 `[Errno 111] Connection refused`」的全局故障。

**估值/交易快照（v6.2.4）**：`stocks` 表 `turnover`（换手率%）/`pe`（动态PE）/`pb` ——
东财 clist 主源（`refresh_all_codes` 字段 f8/f9/f23）+ **腾讯批量行情备用通道**
（`refresh_valuation_tx`，q[38]/[39]/[46]，60 只/批，push2 整域故障时可独立刷新）。

**行情快照 `fetch_quote_cached`**（v6.6.2）：全代码统一走 **内存缓存 → SQLite `quote_cache` → 网络多源**；
网络源为 **腾讯 `qt.gtimg.cn` → 新浪 `hq.sinajs.cn`（带 Referer、GBK）→ 东财 `ulist.np`**，
任一成功即返回并回写缓存；**v7.5.81 起配置 Fuyao Key 后追加 Fuyao 快照兜底**
（`_fetch_quote_fuyao` / `_batch_fuyao`，按股票/ETF/指数分别路由，未配 Key 不调用），
无网络时降级返回库内旧缓存，避免界面空白。自选池名称/
现价/涨幅与五大指数走 `fetch_batch_quotes`（同样缓存优先，仅缺失/过期代码才联网）。
**盘中 tick 刷新（v7.5.3）**：`App.TICK_MS=3s`，`_tick_quote_ttl()` 在 A 股
09:10~15:05 且今日为交易日时返回 2.5s，其余（休市/周末/港美期加密）60s；
高频 tick 用 `fetch_quote_cached(persist=False)` 只写内存、不写 `quote_cache`；
`_tick_done` 仅在 price/high/low/time 或交易阶段变化时更新实时 bar/预测区间
并重绘，价格未变不触发 `_rerender()`。
**左侧自选池（v7.0.6）**：`Watch.Treeview` 紧凑单列显示「代码 名称 涨跌幅」，
涨幅 ≥0 红、<0 绿（UP/DOWN），`_index_loop` 每 30s 调 `_refresh_names()`；
重绘保留选中项与滚动位置，双击行切换股票。**宽度自适应（v7.0.7）**：
`_render_watchlist()` 用 `tkfont.measure()` 量最长行，列宽=文字宽+24、栏宽=列宽+18，
随自选池内容增减（下限 184、上限屏宽 18%），长 ETF 名称不再截断。
**右键排序/置顶（v7.4.7）**：`<Button-3>` 弹出菜单——上移/下移只在置顶组或
普通组内交换（不跨分组边界），置顶项移到最前并显示「★」，再次选择
「取消置顶」后落到剩余置顶项之后；`_watch_pins[市场]` 与 `codes_<市场>`
顺序同步持久化到 ini `pinned_<市场>`；`_normalize_watch_order()` 负责去重与
置顶项前置。**自动隐藏（v7.4.8）**：菜单 `<Leave>` 后 400ms `unpost`，
`<Enter>` 取消定时；命令项先收起再执行，避免菜单长期悬浮。

**左侧「今日行业」面板（v7.0.9）**：随市场模式换内容——A股 显示行业涨跌前三
（`fetch_top_sectors`，东财 clist 板块 `fs=m:90+t:2` 三页 + 腾讯/akshare 兜底、10 分钟缓存）
并在底部追加 **全市场涨/跌/平家数**：`fetch_market_breadth()` 汇总东财
`ulist.np` 的 `f104/f105/f106`（上证指数=沪市全部、深证综指=深市全部、北证50=北交所，
三者相加即全市场口径），60s 缓存、四域轮换、东财熔断期回退上次结果；渲染为
「左绿跌 / 右红涨 + 比例条」（`_render_breadth`，标签 `dn`/`up` 用 DOWN/UP 色）。
非 A股（hk/us/futures/crypto）改为 `market_index_rows()`：走 `fetch_batch_quotes`
取该市场指数（美股 **QQQ/SPY/DIA/IWM**、港股 恒生/国企、期货 ES/NQ/YM/GC/CL、
加密 BTC/ETH/SOL），面板标题自动切「今日指数」，`_apply_market_mode()` 切换市场后
立即刷新。**多市场日涨跌口径修正（v7.0.9）**：`fetch_market_quote` 昨收改取上一交易日
收盘（`rows[-2]`），原用 `meta.chartPreviousClose`（5 日窗口起点前收盘）会把日涨跌
算成多日累计（QQQ 曾显示 -9.5%）；港股指数补 Yahoo 符号映射（hkHSI→`^HSI`、
hkHSCEI→`^HSCE`、hkHSTECH→`^HSTECH`）。

**基本面财报（v6.2.1 `fetch_f10_metrics`，v6.6.2 加持久缓存）**：东财 datacenter F10
主要指标 `RPT_F10_FINANCE_MAINFINADATA`（报告期倒序最多 12 期），双 host 容灾
（`datacenter.eastmoney.com` → `datacenter-web.eastmoney.com`），走 `_http_get`
限流退避 + 熔断器（源名 `em_f10`）；域名属 `eastmoney.com` 已在 `_DOMESTIC_SUFFIX`
（直连优先）。6 小时内存缓存 `_F10_CACHE`，并新增 **SQLite `f10_cache` 持久缓存**，
网络失败时优雅降级到旧财报数据。

**日K `_fetch_remote_rows`**（v6.5.9 扩为 8 源；**v6.6.5 改为可配置源链 + 同花顺第三梯队**）：
腾讯（配置域 `KLINE_URL`，默认 `proxy.finance.qq.com`）→ `proxy` → `ifzq.gtimg.cn`(HTTPS)
→ `ifzq.gtimg.cn`(HTTP) → `web.ifzq.gtimg.cn`(HTTPS/HTTP，v6.5.9) → **新浪
`CN_MarketData.getKLineData`**（v6.5.9，与腾讯空 fq 位同口径 × `_sina_hfq_factors`
乘法后复权，volume 股/100=手，实测单次可取 3000 根；v6.6.5 对拍澄清：×因子后与库内
2000 日重叠偏差 0.000%，无存量口径问题）→ **同花顺 `d.10jqka.com.cn/v6/line`**
（v6.6.5，JSONP 无需 cookie；个股/ETF/科创板/深证系列指数可用，上证指数无映射交回
其他源；**完整前复权口径原样入库、绝不乘新浪因子**——除权日收益≈复权真实收益，
但绝对水平与库内差时变因子（复权表黑盒），与库内不同时由 rebase 机制整段自洽替换）
→ 东财 4 host 轮询（`push2his` / `92` / `93` / `97`）→ **quant机 REST**
（v7.5.17，链尾兜底；见下「quant 机统一行情源」）。
**源链可配置（v6.6.5，设置→数据源）**：`_kline_sources()` 运行时链，内置 10 源
可启用/停用/排序（ini `[data] kline_srcs`），自定义源（`custom_kline` JSON，类型
腾讯格式/同花顺/东财/新浪/网易/Fuyao API，最多 10 个）追加链尾、熔断键 `自定义:名称`；
「腾讯」源域与固定变体 URL 相同时自动去重；全停用且无自定义保存时回默认链；
急救箱切换 `kline_url` 后联动重建（`_reload_kline_srcs`）。**内置源增补迁移
（v7.5.17）**：用户存过旧源链时，新版本把链里没有的内置源追加到链尾并回写
ini（`kline_srcs_migrated` 时间戳只跑一次，之后的停用/排序照常持久化）。

**quant 机统一行情源（v7.5.17/18/19，`_fetch_quant` / `_quant_code`）**：
Tailscale 内网 quant 机（`<quant-host>`，达事实测五市场日K全新鲜、
延迟 0.04~0.12s、无强制限频）提供 `/api/kline` REST——**五市场同构编码**
`sh600519` / `hk:00700` / `us:AAPL` / `crypto:BTC/USDT` / `fut:RB0`，读的
就是 sm70x/global_daily 同一实时库（口径与副本库/主库一致；加密按 UTC 已完成日，
与本工程 v7.5.2 口径相同）；北交所（bj）不覆盖（软失败「空数据」，不触发自愈），
`tail` 上限 800。接入位置：①**A股默认首选源（v7.5.19 提链首）**——失效/
无 tailnet 时按原链轮换（腾讯×6 → 通达信 → 新浪 → 同花顺 → 东财），存量
源链配置一次性迁移提首（`kline_srcs_migrated` 标记，之后的停用/排序照常
持久化）；②多市场 `fetch_market_daily`：港/美/期首选，加密排币安之后；
备用源全保留。base 可配 `ini [data] quant_url` > 环境变量 `QUANT_URL`
> 默认域名，`none/off/0` 显式停用；无 tailnet 的开源环境该源失败后自动
熔断跳过。

**Fuyao（同花顺金融数据 API）可选源（v7.5.81/82，`_fetch_fuyao` / `_fuyao_get`）**：
兼容 `https://fuyao.aicubes.cn` 的 REST 行情能力，**不内置任何 Key、不默认接入**。
有效 Key 优先级：环境变量 `FUYAO_API_KEY(S)` > ini `[data] fuyao_api_keys` /
`[data] fuyao_api_key`；基址
`ini [data] fuyao_base_url`（留空默认域名，`none/off/0` 停用）。**v7.5.84 起为
A股首选源**：配置 Key 后「Fuyao」在 `_kline_builtin_defs` 链首（未配置 Key 时
`_reload_kline_srcs` 直接跳过、不发起任何请求；旧 `kline_srcs` 由迁移
`2026-12-19.1` 一次性把 Fuyao 提到链首），设置→数据源可调序/停用，也可作为
自定义源（kind `fuyao`）；行情快照同理——`fetch_quote` cn 首选 Fuyao，
`fetch_batch_quotes` 批量首选 `_batch_fuyao`（缺码再由腾讯/新浪补齐）。
接口路由：A股
`/api/a-share/prices/historical?adjust=none` 再乘新浪乘法后复权因子（与库内真
后复权逐日对齐，实测 4 只 534 日 ratio 恒为 1.0；因子不可得时**软失败**，绝不
退 `adjust=forward` 把前复权当后复权写库）；ETF/LOF
`/api/fund/market/historical`（前复权，5 年窗口）；指数
`/api/a-share-index/prices/historical`（不复权，5 年窗口）；请求窗口按根数估算并
截断到源侧上限，成交量股→手 /100，日期毫秒戳按 Asia/Shanghai 转 `YYYY-MM-DD`。
快照按证券类型分别走 `/api/a-share/prices/snapshot`、`/api/fund/market/snapshot`
（≤100 代码/批）与 `/api/a-share-index/prices/snapshot`，名称取本地 `stocks`
（缺失回落代码），时间按 A 股时段合成（盘中当前/休市上一交易日 15:00）；统一处理 `ApiResponse.code` 业务错误码
（3001/3002/3004/1002 软失败为空数据，4001 限流）。`aicubes.cn` 已纳入
`_DOMESTIC_SUFFIX` 直连优先；`stock_firstaid.py --check` 在配置 Key 时追加
Fuyao 快照/历史体检套件。**v7.8.1 修订多 Key 备选池**：`[data] fuyao_api_keys`
（逗号/空格分隔）与 `fuyao_api_key`、env `FUYAO_API_KEY(S)` 合并为有序 Key 池
（`_fuyao_keys()`，最近成功的 Key 粘性排首）；`_fuyao_get()` 遇网络错误/429/4001
自动换下一把 Key 重试，失败方短冷却（60s×连败倍增，上限 6 倍），空数据类业务
码不触发轮换；设置→数据源同一输入框可填多把 Key（保存写 `fuyao_api_key` 首把
+ `fuyao_api_keys` 全量），firstaid 体检取首把 Key。**v7.5.82 提速**：`_http_get` 增加可选 `min_interval`
（Fuyao 起始间隔 0.06s，默认仍 0.16s）；快照按证券类型/大分片（A股/指数
400 代码、ETF 100 代码）用 `ThreadPoolExecutor` 最多 4 并发拉取，混合自选
3 端口并行；A股历史请求与新浪因子请求并行发出。实测 4 只跨 3 类 487→289ms、
A股完整日K 389→248ms、400 只 A股单请求约 0.32s。**国内期货日K兜底**：
`_fuyao_fut_thscode` 拉取 `/api/futures/contracts/main-continuous-list`（24h
缓存）把 `fuau0` 等连续合约映射到主连 thscode（如 `AUZL.SHF`），
`_fetch_fuyao_fut_daily` 走 `/api/futures/prices/daily`（成交量手），仅在
`fetch_market_daily` 的 quant/新浪/Yahoo 竞速全失败且配置 Key 时末位兜底。
**范围限制**：Fuyao 当前不提供港股/美股个股行情（港股仅打新递表/认购与
快讯栏目；实测 `00700.HK` 检索为空、快照/历史无效），港股/美股仍走原
quant/Yahoo/腾讯链路。
**v7.5.84 复权口径护栏（前复权写库事故修复）**：事故=同花顺前复权源整段替换
后 `_sync_adjust` 因网络失败残留旧 hfq 缩放 k（如 sh605499 显示 62.48 vs
真实 117.64）。护栏：①同花顺源命中时显式 `_set_adjust(full, 1.0)`（前复权锚定
最新不复权价）；②`_sync_adjust` 增加 `_cached_quote_ref`（本地 quote_cache
同日收盘/次交易日 prev_close）无网兜底；③`get_daily` 缓存命中前做
`_adjust_display_bad` 缩放自检（显示末价 vs 参考价偏差>2% → 强制重拉，
Fuyao 首选；远端末根更旧则不覆盖），拉取失败就地用参考价修 k；④整段替换
（bad_cache/rebase）后显式失效 `_ROWS_CACHE`（COUNT/MAX 未变时签名缓存会
返回替换前旧序列，k 被误算成 1）。批量实测 21 只错配股一次修复后显示价
均与快照一致、库内恢复后复权+正确 k。
**Fuyao 最佳实践盘面（v7.5.83→86，右侧栏「Fuyao盘面」5 子标签页）**：
`_build_fuyao_sidebar_panel` 在主界面右侧栏注册「Fuyao盘面」面板（内部
Notebook：涨停情绪 / 热股雷达 / 龙虎榜 / 异动监控 / 热力图；v7.5.84 从工具窗迁移）。
**v7.5.86 图表与交互**：右侧栏热力图复用 `_build_heatmap_page` 紧凑版
（当日实时/5日/20日/全市场·自选/刷新/大图 → 主界面工具标签热力图页）；
4 个原页面统一 `_tv_fill` 排序表格（列头 ▲/▼、数值/亿·万单位解析）、
`_pill_group` 分段按钮、状态行随宽度换行；热股雷达新增选中股近 20 日排名
走势 Canvas 折线图（选中防抖 130ms、结果缓存、刷新后保持选中、名称/首末
日期标注）；修复周期/榜单下拉切换被 60s TTL 当作自动刷新而跳过（改
`force=True`）；异动监控加「仅看有异动」筛选；龙虎榜/涨停/异动表头随排序
状态更新。
`_switch_rt` 切到面板时自动加载当前子页，子页内 `<<NotebookTabChanged>>`
懒加载（60s TTL + 刷新按钮；无 Key 提示去设置；`_fy_bind_open` 双击行
`normalize_code` 后主界面分析；`_fy_table` 带纵/横滚动，列宽按右侧栏紧凑）。
数据层：①`fetch_fuyao_limit_overview` 先取 `limit-up-statistics` 的
`trade_date` 换算 Asia/Shanghai 零点 `date_ms`（休市日/周末回补最近交易日），
再并行取 `limit-up-pool` / `limit-break-pool` / `limit-down-pool`（size 200，
排序字段连板/开板/时间）与 `limit-up-ladder`（近 30 日矩阵）；②
`fetch_fuyao_hot_radar` 并行取 `hot-stock-list` + `skyrocket-list`
（period=day/hour），`fetch_fuyao_hot_rank_trend` 查选中股近 20 自然日
`hot-stock-rank-trend`；③`fetch_fuyao_dragon_tiger` 取 `dragon-tiger-list`
（all/org 渲染 `stock_items`，hot_money 渲染 `hot_money_items` 游资聚合）；
④`fetch_fuyao_watchlist_anomaly` 并行取自选 A 股快照、`anomaly-analysis-stock`
（thscode 每批 ≤50，分片并行）与 `abnormal-monitor-list?state=current`。
A股 `limit-up-pool` 等接口周末默认自然日为空，故显式 `date_ms` 必要。

**v7.5.27 两机协同拉取 + 多市场实时K线**：
①`fetch_market_daily` / `fetch_market_quote` 改 **并行竞速**
（`_race_sources`）：quant 机与本机直连源（币安/TD/Yahoo）同时拉，
第一个有效结果即用、其余取消（`shutdown(wait=False, cancel_futures)`
不等在途慢源）；quant 连续失败 3 次轻量熔断 120s（`_MKT_RACE_CB`）。
日K纯速度优先；**快照设 prefer=quant-live + grace 2.5s**——实时性优先
（Yahoo 加密 meta 分钟级延迟，quant live 是秒级 tick）。
②quant 侧新增 **`/api/live?code=`**（`quant_live_api_patch.py` 部署到
`ai-quant/scripts/quant_status_web.py`，systemd 重启）：读
`intraday_all.db`（`data/intraday_multi.py` cron 5 分钟多源采集
港/美/期/加密快照），>8s 且开市 → 按该市场多源链**单标的按需补拉**
（腾讯 hk/us、新浪期货、币安 vision/OKX 加密），写回 quotes/ticks；
闭市返回旧快照+`closed`；每标的 3s 进程缓存防抖+锁防踩踏。
③本机 `_fetch_quant_live` → 项目 quote 结构（crypto time 用 **UTC**
与 `_market_today` 一致；prev 缺失用本地日K最近已完成收盘兜底）。
④**行情图表式实时K线**：`_tick_quote_ttl` 多市场交易时段
（`_market_live_session`：crypto 7×24 / hk 09:30-16:00 / us 21:30-05:00
北京近似 / 期货日盘+夜盘）降为 3s；analyze 实时 bar 合成门控改按市场
时段（旧版把 A股 9:30~15:00 套所有市场 → 美股/期货夜盘永远无实时 bar）；
`_tick_done` 用快照真实时段 OHLC/量原地更新实时 bar（蜡烛+量柱同步变动，
不再只增量 max/min 现价）；`market_phase_text` 港/美/期按各自时段标注。
`ini [predict] live_chart=0` 关闭（回 60s 快照、不跑 quant live）。
**本地库优先 + 后台补最新（v7.5.38）**：`_get_daily_market` 在本地已有 ≥60 根
但落后于最新交易日时直接返回本地数据，并以 `_MKT_SWR`（10 分钟防抖）起后台
线程补最新入库；HK/US 大库（hk 753 万根/2693 只、us 184 万根/503 只）秒开。
**默认 DuckDB 行情库（v7.5.85）**：`db_conn` 返回 `stock_store.DBRouter`
（`_cx()` 仍打开 SQLite 作元数据/兜底连接），按 SQL 语义路由——
涉及 `daily_bars` 且不与其他表 join 的语句走 `data/stock_cache.duckdb`
（2600 万行列存、主键 code,date），其余表仍走 SQLite；
`stock_store.py` 缺失/未装 duckdb 时自动退回 SQLite，行为不变。
**线程本地连接复用（v7.5.91）**：`DBRouter._duck_conn()` 不再每次
`db_conn` 重新 connect/close（约 25ms/次），改为每线程首次打开并复用
一个 DuckDB 连接（`_thread_duck`，首次 `ensure_schema`），`duck_owner()`
命中缓存免锁；连接由线程/进程生命周期持有，`DBRouter.close()` 只关
本次 SQLite 连接；`commit/rollback` 跳过复用连接（DuckDB autocommit）。
**多进程单写锁（v7.5.88）**：DuckDB 文件锁为进程独占，`stock_store` 用
`data/stock_cache.duckdb.lock`（`flock`/`msvcrt` 非阻塞，进程退出自动释放）
仲裁所有权——首个进程取得锁后其 `DBRouter` 走 DuckDB；其余进程 `router()`
直接返原 SQLite 连接，`daily_bars` 读写回退 `stock_cache.db` 兼容表并记录
包含持有者 PID 的告警，避免第二个 GUI/脚本弹 `Could not set lock`；
`duck_status()["mode"]` 标记 `duckdb`/`sqlite-fallback`；旧版本进程占锁时
`_open_duck` 释放本进程锁并抛中文提示，`DBRouter` 捕获后自动回退 SQLite。
迁移/导出工具：`python3 tools/migrate_bars.py`（2600 万行 86.4s；
SQLite 3.99GB → DuckDB 2.66GB；`GROUP BY code MAX(date)` 4508ms→90ms、
`GROUP BY code COUNT(*)` 1250ms→31ms、`COUNT WHERE code LIKE 'sh%'`
1269ms→15ms、单股全历史读 13ms→22ms）；
`stock_store.export_parquet()` 可导出 Parquet（`data/parquet/`）供研究/备份。
`data/` 已入 .gitignore，不在仓库内；`requirements-client.txt` 增 `duckdb>=2.0`。
**纳斯达克 23/5（v7.5.34）**：`us_235=auto` 到 2026-12-06 21:00 ET 自动生效
（`1`/`0` 强制开/关）；生效后 `_market_live_session("us")` 改按 ET 精确窗口
（`_us_235_open`：周日21:00→周五20:00，周一~周四 20:00-21:00 维护暂停、
03:55-04:00 切换暂停；节假日不识别沿用快照兜底）；`market_phase_text` 六阶段
（夜盘·计下一交易日/盘前/常规/盘后/维护/切换暂停）；夜盘不合成日级 live bar
（成交计下一交易日、源日K口径未切换），tick/1分K 仍 3s 实时；美股 live bar
日期改按 `_us_trade_date`（ET 21:00 后=下一自然日），修复跨北京零点错一天。
边界单测 `test_us235.py`。

**加密币安源（v7.5.19，`_fetch_binance_daily` / `_binance_symbol`）**：
加密市场**默认源**——免 key 公共 `/api/v3/klines`（1d，UTC 自然日切，
volume=base 币量，末根未完成 bar 由 `_keep` 过滤不入库）；
api.binance.com 非国内域名走代理优先，备 `data-api.binance.vision`
数据域，全挂抛最后异常回落 quant/Yahoo。裸基础币代码（`cryptobtc`）
统一按 `BTCUSDT` 处理，成对代码（`cryptoethbtc`→`ETHBTC`）保留。
**2026-09-26 观测**：`web.ifzq.gtimg.cn` 曾对 hfq 请求返 **501**（腾讯反爬）而 qfq
探测可通过（该域此后实测又恢复，属时段性），旧 `_probe_kline_url` 用 qfq 探测会把
死域写进 ini；现探测改 **hfq + 连测2次**，且 501 纳入熔断（死源连续2次失败冷却
60s 起，不再每只股票重试一次）；`stock_firstaid.py` 腾讯探测同步由 qfq 改 **hfq**。
v6.5.9 链路只用腾讯**不复权**，故 web.ifzq 的 hfq 501 不再影响它；新浪源同样先取
不复权再乘因子，落库口径与腾讯源一致（不做减法前复权持久化）。
全域失败时 `_auto_heal_kline()` 10 分钟限频探测候选域并写入内存+ini；仍无解才触发
AI 找源（AI 只提议 URL，`_probe_kline_url` 实测有数据才采用）。
**增量拉取瘦身（v6.6.5）**：`get_daily` 过期回补时本地 ≥120 根且非异常只拉 120 根
小窗（载荷约 1/17；首拉/异常拉满）；小窗检出基期漂移但不足以整段重定基
（cover=min(400, 库内/2)）时自动升级拉满全量重试一次，绝不新旧基期混写接缝。
同轮修复**基期漂移检测存量缺陷**：旧「命中偏差即 break 再验 checked≥5」在口径级
差异（重叠第一天就分叉）下 checked 恒=1 → 误判"重叠不足"直接混写（实测可留
+95.7% 人为跳变）；`get_daily` 与 `backfill_full_market` 均改为扫完重叠区再判。

**通达信 7709 直连源（v7.2.0，`_TdxSock` / `_fetch_tdx`）**：2026-07 起通达信服务端
对 pytdx 系旧帧（`0c 02`）停供行情（TCP 通、目录/财务照常，K线/快照/分时静默回
空 2B 载荷），官方终端改用新帧；本仓库内联实现新帧（纯标准库、不依赖 pytdx/mootdx）：

- **帧格式**：80B 静态登录帧（可跨连接重放）→ 16B 响应头 `<IIIHH`（魔数/方法/保留/
  压缩长/原始长，压缩长≠原始长则 zlib 解压）；
- **日K**：`_TDX_BARS` 模板（市场@12、代码@14、周期 u16@36=4 日线、起始偏移 u32@40、
  条数 u16@44），记录 36B `[u32 日期][u32 时间][f32 开][f32 高][f32 低][f32 收]
  [f32 成交额][f32 成交量(股)][f32 流通股本]`，载荷尾部 120B 为 GBK 名称区；
  单次上限 700 根，`start` 偏移向前翻页 → 2003 年起全历史（实测 sh600000 5600 根）；
  成交量 **股/100=手** 对齐库内口径；`_tdx_bars_raw` 额外返回 `exhausted`（末页不足
  700 根＝已到上市首根），回填据此区分「天生短历史」与「拉取失败」；
- **除权因子**：旧帧 `0x0f`（`_TDX_XDXR` + `[B6s]`）在 9 台主站仍可用，返回 category
  1（分红/送转/配股）与 11/12（扩缩股 `suogu`）；`_tdx_event_factor` 按
  `f = P×(1+送转+配股)/(P−分红+配股×配股价)`（每10股口径）与 `f = suogu` 计算，
  `_tdx_factor_series` 累乘并按**末根归一**（前复权式定基→因子与取数深度无关，
  末根=真实价、`k≈1`）。与新浪 `hfq.js` 的 `f` 逐值互逆等价（600000/000001/
  600519/300750 四点全吻合）；
- **用途**：源链第 7 位（腾讯 6 域之后、新浪之前，源名「通达信」可启停/排序），
  `_bf_fetch_one` 提到首位（8 请求即取回 2005 起全历史，腾讯需 7 页且常被限流）；
  **ETF 复权从此有了真因子**（新浪对 ETF 只给 `f=1`，旧链路退回腾讯前复权，
  新分红后整段漂移 → 回填大量「口径冲突」；份额折算 `suogu` 也能还原，
  实测 sh512220 折算日 −68% 假跳空被抹平）；
- **容错**：9 台主站轮换（每线程一条长连接），单只失败换站重试，全灭 120s 冷却
  后交回其它源（`_TDX_DOWN_UNTIL`）。

**板块**：排行 = 东财 clist（HTTPS/HTTP × 主域/延迟域 4 host 轮换）→ **腾讯行业榜
`ifzq.gtimg.cn/appstock/app/mktHs/rank`** → akshare（可选依赖 `stock_sector_spot`，未装自动跳过），
并缓存上次成功结果兜底；个股板块上下文（行业名 + 板块日K）走东财，
`东财板块` 熔断期内直接返回空（板块上下文非必需，不影响主预测）。

- **熔断器**：每源维护 `[连续失败数, 熔断截止]`；限流/封禁类连续 ≥2 次 → 冷却
  `60s × 2^(n−2)`，上限 600s。封禁类除 HTTP 429/502/503/504 外，**新增连接被重置特征**：
  `RemoteDisconnected` / `Remote end closed` / `Connection reset` / `Connection aborted`
  （东财反爬/整域故障的典型表现，此前不触发冷却导致每源反复撞墙）；
- **节流**：全局 `_MIN_INTERVAL=0.16s`；指数退避带 ±25% 抖动；限流/重置错误只重试 1 次就切源；
- **负缓存**：拉取失败记 `failed(ts, reason)`，1 小时内不再重试，反复失败按 2 倍退避（上限 24h）；
- **2026-09-25 实测**：东财 `push2/push2his` 对部分 IP 整域连接重置（体检 0/5），
  新股/停牌股腾讯返回空 K 线属数据缺失而非网络故障；腾讯/新浪链路正常时主流程不受影响。
- **快照时间语义（2026-09-25 热修）**：行情快照时间统一保留完整 `YYYYMMDDHHMMSS`
  （东财 ulist 用 `f124` 时间戳）；`market_phase_text` 对**非今日快照**标注日期
  （`MM-DD HH:MM 收盘（快照非今日）`），不再把上一交易日 16:14 显示成"今天已收盘"。
  单股分析按快照日期区分 `post_close / pre_open / live / stale_snap`：
  非今日快照（休市/停牌）时预测锚点取**快照收盘**并标注 `最近收盘(MM-DD)`，
  不能用 `prev_close`（会整体锚错一天、缺口恒 0）；`_LAST_INDEX_SNAP_DATE`（上证快照日期）
  作为**交易日锚**，配合 `_allow_today_bar()` 避免节假日空拉"当日K线"。
  **v7.0.3 盘前口径**：`live` 仅 9:30~15:00 合成，9:15~9:30 集合竞价/撮合阶段
  不再提前生成彩色 T 日 K；个股快照滞后上一交易日但指数快照表明今日交易日时，
  仍按今日(T)预测并锚定「今日之前最后一根已收盘日K」，不误标 T+1。盘中若已有
  真实 T 日 bar，`slice_view` 把 T 日预测以同 x 虚线空心叠加在真实 K 上，不再
  额外追加一根（避免视觉上像 T+1）；盘前无真实 bar 才单独画 T 日幽灵。
  **v7.3.2 快照缺失盘前判定**：行情源全失败时 `analyze` 会用最近收盘合成快照
  （`time` 为空），旧 `pre_open` 只认快照日期，08:55 盘前会漏判成收盘后、
  把 T 日预测错标成 T+1；现改为「工作日 + 15:00 前 + 日K无今日bar」即按盘前
  处理（周末由 `_today_is_session()=False` 兜住），锚昨收、`next_label` 今日(T)；
  盘前 `pred.date` 统一为「T日预测」，幽灵K绘制恢复白色虚线空心（`ghost_lab`
  同时兼容旧值「今日(T)」）。

**美股可选源 Twelve Data（v7.1.0）**：长桥 OpenAPI 需开户实名，故改用免费层只需邮箱注册的
Twelve Data（`https://api.twelvedata.com`，Basic：800 次/天、8 次/分钟，含美股实时行情与日K）。
`fetch_market_quote` / `fetch_market_daily` 在 `_market_of(full)=="us"` 时先试 `_td_quote` /
`_td_daily`（`/quote`、`/time_series?interval=1day&adjust=splits`，一次最多 5000 根，与 Yahoo
同口径拆股复权），未配 key / 限频 / 日额度用尽 / 报错一律**静默回落 Yahoo**，行为与旧版一致。
key 读取顺序：环境变量 `TWELVE_DATA_API_KEY` → `stock_gui.ini [data] twelvedata_key`（`demo` 视为
未配置）。免费层限频/额度由 `_td_acquire()` 令牌桶守卫（最小间隔 7.6s、日上限 700 次），
不阻塞 UI；实际来源记入 `stock_fetch.log`（`多市场入库 … 源=twelvedata|yahoo`）。
注意：sm701 副本库仍优先于 TD（同源训练口径不变），TD 替换的是原来的 Yahoo 兜底位置。
**v7.5.19 起多市场默认源分级**：加密 = **币安公共K线**（`_fetch_binance_daily`，免 key，
1d UTC 日切）→ quant 机 REST → Yahoo；港/美/期 = **quant 机 REST** → TD(美股) →
Yahoo——备用源全保留，任一级失败自动落下一级（达实与接入细节见 2.1 节
「quant 机统一行情源」「加密币安源」）。
**v7.5.27 起改并行竞速**（两机协同）：quant 与本机直连源同时拉、谁快用谁
（快照 prefer=quant-live 保实时性），不再串行等上一级超时；详见 2.1 节
「v7.5.27 两机协同拉取 + 多市场实时K线」。

### 2.2 SQLite 缓存（`stock_cache.db`）

| 表 | 内容 |
|---|---|
| `daily_bars(code,date)` | 日K（**统一存后复权 hfq**），主键 (code,date) |
| `stocks(code,name,industry,mktcap,tier,updated)` | 代码表：A 股 + **ETF（`industry='ETF'`）** |
| `adjust(code,k,ts)` | 复权缩放系数：`k = 同一交易日不复权收盘 / 库内收盘` |
| `meta` | 键值元数据（代码表时间、**AI 对话缓存** `ai:<code>:<model>`、策略缓存等） |
| `adj_done(code,ts,bars,last_date)` | 复权迁移进度（`data_clean.py --all-adj` 断点续传用） |
| `failed` / `delisted` | 负缓存 / 退市登记 |
| `quote_cache(code,data,ts)` | 行情快照持久缓存（`fetch_quote_cached`/`fetch_batch_quotes`），网络失败时降级 |
| `f10_cache(code,data,ts)` | 财报指标持久缓存（`fetch_f10_metrics`），财报低频、旧数据仍可读 |

- WAL + NORMAL 同步；连接统一走 `db_conn()` 上下文管理器；
- **读取口径**：`库内价 × adjust.k` = 乘法前复权（≈现价），展示与回测都用它；
- **增量回填**：本地最新一根落后才拉远端，`INSERT OR REPLACE` 合并；重叠日偏差 >0.5% 判定基期漂移 → 全量重定基。
- **手动更新缓存范围（v6.6.1）**：GUI「更新缓存」先弹窗选 **全A / 自选 / 单股**
  （默认按 当前代码→自选→全A 智能预选）。全A=`refresh_all_codes` 刷代码表后
  用 `stale_codes()` 取待回补代码、剔除 ETF/北交所，再 `prefetch` 增量拉取；
  自选=仅 `self.watchlist`；单股=输入代码（默认当前分析代码），完成回报
  最新日K日期/根数。已最新标的由 `get_daily` 快速跳过；`_cache_busy` 与
  后台 `_prefetch_tick` 互斥，避免同一批代码并发重复拉取。
- **节假日锚 `last_completed_td`（2026-09-26 热修）**：`_index_last_td()` 取库内指数
  （`sh000001`/`sz399001`/`sz399006`）最新日K日期，对"自然日历上一工作日"做**下修**——
  休市日（中秋 09-25/国庆等）不再把全库判成"缺最后一根"而反复联网空拉（此前 1.7G 缓存
  仍有 6968 只被判过期、周末全量重拉；热修后 `stale_codes` = 275：222 无缓存 +
  53 真过期含 3 指数）；指数自身用 `_index_expected_td()`：只有**收盘后**（行情快照
  确认交易日）才要求当日K线并推进锚，盘中/休市一律回到锚（5 分钟防重拉）——
  修复周末每条用到指数K线的调用（分析/市场简报/消融 regime）都联网重拉一次的问题
  （实测指数读取由 1~2s 变 6ms）；`_index_last_td` 锚值 60s 缓存。
  **锚死锁保险（v6.5.4）**：锚只允许落后自然日历 ≤5 天（覆盖长假）；超过
  （如指数K线长期断更停在 09-30）视为锚失真，`last_completed_td` /
  `_index_expected_td` 均退回自然日历口径强制全库重拉（指数自身也被判
  过期而补拉，锚自我修复）——否则指数会把全库判「新鲜」，形成整个市场
  停在旧日期、永不爬新数据的死锁。
- **负缓存补强（2026-09-26）**：拉取成功但**末日不前进**（停牌/退市整理/源侧无更新）
  记 `failed` 负缓存 `源无更新(末日)`，后台预取按 TTL 跳过（反复失败 2 倍退避，上限 24h），
  长停牌股不再每小时重拉数百根；K线源自愈/AI 找源只在**网络/限流类失败**时触发，
  全源正常应答但该代码无数据（新 ETF 未上市等）不再改写 `kline_url` 配置。
- **拉取诊断日志 `stock_fetch.log`（2026-09-26）**：`flog = stock.fetch`，独立文件滚动
  2MB×2、不向 `stock_gui.log` 冒泡；每次 `get_daily` 记录缓存判定与原因
  （直读/过期(本地末日<应有)/异常/无缓存/负缓存）、`_fetch_remote_rows` 命中源与尝试序列、
  入库根数/合并末日/耗时；`_fstat` 计数器每 200 次调用及进程退出输出累计统计；
  `stale_codes` 输出全库新鲜度扫描汇总（无缓存/过期/退市跳过/待回补）。
- **拉取深度可调（v6.1.4 热修③）**：`CFG.MAX_FETCH_BARS`（ini `[predict] max_fetch_bars`，
  默认 1000，范围 100–3000）**只限制联网拉取**（`get_daily` 增量/首拉、ETF 回填）；
  读库路径（`_db_rows`/`_display_rows`/样本池）不限深度，库内已有历史永远全量参与分析；
  `--backfill` 深历史回填目标同样取 `max(950, MAX_FETCH_BARS)`，按 800/页翻到目标
  （2000 → 3 页 ≈2400 根，`_bf_fetch_one(target=...)`；2026-09-25 起生效）。
- **快照库合并（2026-09-25）**：研究用 `stock_cache_lab.db` 合并回主库（236 只、19.3 万根深历史，
  合并后删除快照库），再从 `dist` 客户端发布包快照二次补回 69 只、4.5 万根；整段复权口径不同者
  （36 只）与硬冲突 2 只（sh600734/sz000826）一律保留主库腾讯 hfq 序列，避免接缝假跳变；
  主库 **816.6 万根**，`integrity_check=ok`。

> **回填口径（v6.1.5 热修⑩）**：`backfill_full.py` 一律拉**后复权 hfq**
> （腾讯 `hfqday`/东财 `fqt=2`），写入前与库内重叠日比对（收盘偏差>1% 拒写），
> 写后 `_sync_adjust` 刷新显示缩放 k；此前该脚本用腾讯 qfq 直写，会与 hfq 段
> 形成接缝/重定基（二轮审查 P0-1，已修）。

### 2.3 复权与数据修复（v6.0，重要）
1. **口径统一**：此前约九成代码实际存的是不复权/前复权价 → 全库迁移为腾讯**后复权**（`data_clean.py --all-adj`）；
2. **`adjust.k` 配对**：改为**同一交易日** raw/库内收盘配对，`k` 取多日比值中位数；末根与中位明显不一致（腾讯偶发毛刺）自动重拉，拉不到则删除该根；
3. **收盘后当日K入库**：`last_completed_td` 以 ≥15:05 为界，今日定型日K可直接入库；
   2026-09-26 起叠加指数日K**节假日锚**（见 2.2），休市日不再误判全库过期。
4. **异常校验误报修复（2026-09-25）**：`_bars_anomalous` 对指数（`sh000*`/`sz399*`）、
   新股上市首段（前 10 根）、长期停牌复牌（相邻 K 线日历间隔 >30 天）、退市整理（名称含「退」）、
   主板 ST 旧规 5%（按现名回溯历史会误伤，放宽到 10%）不再判异常；同时 `get_daily` 的 `bad_cache`
   全量替换须覆盖原缓存 90%（rebase 维持 ≥缓存一半）——否则 800 根短源会把 1600 根
   深历史整只清掉（当日两次误删已从快照补回）；长序列的真异常改由
   `data_clean --fix` / `--backfill` 全量重建，不再被日常 `get_daily` 清空。

### 2.4 标的池：个股 + ETF（v6.1.2）

- **A 股**：东财分页（每 7 天刷新），按市值三分位切 大盘/中盘/小盘（`tier`）；
- **ETF/LOF**：`refresh_etf_codes()` 主源东财四板块（`b:MK0021..MK0024`），
  **东财整域故障时自动改走新浪**（`Market_Center.getHQNodeData` 的 `etf_hq_fund`/`lof_hq_fund`，
  mktcap 万元→元），写入 `stocks`（`industry='ETF'`，含规模）；
  **剔除货币/现金类**（名称含 货币/快线/快钱/添益/日利/现金/理财/短融，
  或代码 5116xx/5117xx/5118xx/5119xx）——否则近零波动会霸占低波因子；
- **ETF 历史回填**：`backfill_etf_history()` 走主库 hfq 路径 + `_sync_adjust`，断点续传（≥1000 根且新鲜则跳过）、6 线程、全局节流；
  实测（2026-09-25 新浪兜底恢复 + 深拉）：代码表 **1796 只** → 有 K 线 **1500**
  （882 只 1000+ 根、253 只 2000+ 根），合计 **178.5 万根**；
- **指数**：`sh000001`（上证）、`sz399001`、`sz399006`（创业板指）、`sh000688`（**科创50**）、`bj899050`；指数不进标的池；
- **代码表刷新保护**：`refresh_all_codes` 只删 A 股行（`substr(code,3,2) NOT IN ('51','56','58','15','16','18')`），不会抹掉 ETF。

### 2.5 回填与清洗
- **后台主动预取（GUI，v6.1.3+）**：`App._prefetch_work` 启动 60s 后首轮、此后每 60 分钟一轮；
  目标顺序 =「当前股 + 自选」→ 它们的样本池（L2 同行业+ETF，`ENABLE_L3` 时含 L3）→
  `stale_codes()` 全库未更新代码（跳过北交所与最后K线早于 180 天的退市股；
  指数按"收盘后才有今日"判断（`_index_expected_td`）、个股按节假日锚，2026-09-26 起休市日候选从 6968 收敛到实际缺数据者）；
  分批 20 只、批间 sleep 1s，`get_daily` 已缓存只做新鲜度检查（收盘 15:05 后自动回补当日K）；
  状态栏显示进度；ini `[predict] auto_prefetch = 0` 关闭；
- **深历史回填（v7.2.0 重写，`backfill_full.py`）**：`--src auto|tdx|tencent|eastmoney`
  逐只回退（auto = 通达信 → 腾讯/同花顺/东财链 → 东财），目标
  `max(--min-bars, CFG.MAX_FETCH_BARS, --bar-count, 1600)` 根：
  ① **短历史不再当失败**：`_tdx_bars_raw` 的 `exhausted`（末页不足 700 根=已到
  上市首根）与 `MIN_ROWS=20` 配合，次新 ETF/新股上市首根就是源侧最早一根时
  照常入库（旧版 300 根硬门槛把这批当失败，且每轮重拉）；exhausted 记入
  `backfill_state.json`，退市/长停不再被反复拉取；
  ② **基期对齐不再一律拒绝**：`_ratio_segments` 把重叠区 new/old 比值按稳定性
  分段（整体恒定=换源定基差；个别事件日跳档=重叠窗口内又出过一次分红/份额
  折算），按段 `UPDATE … *ratio` 把存量缩到新基期后写入，收益序列不变；
  段内离散>0.4%、段太短或段数>6 才判「口径冲突」，写入
  `backfill_failed.json`（`--retry-failed` 只重试）；
  ③ **复权后收益校验**改为按停牌缺口（>10 天）切段再跑 `_bars_anomalous`
  （旧校验把股改停牌 28 天后复牌 +48.5% 误判成因子错误，未来可能误杀真实
  复牌行情）；
  ④ 失败清单/状态原子落盘（tmp + `os.replace`），6 线程 + 连续失败/限流降温。
- **回填底层（腾讯/同花顺/东财）**：GUI 设置【全市场回填】/ CLI `--backfill`；腾讯按 **`max(950, CFG.MAX_FETCH_BARS)`
  目标翻页**（主源=不复权，v6.1.5 热修⑪ 起；× 新浪复权因子入库；2000 根 → 3 页；
  **v7.1.1 起翻页上限 7 页=5600 根**，可覆盖 2005 年起，源侧无更早数据自动停，
  6 页=4800 根只回溯 ~2006-11）；
  **v7.1.4**：`backfill_full.py --src eastmoney` 东财直连模式（腾讯限流期，
  只走东财：ETF fqt=1 / 个股 fqt=0×新浪因子，与库内偏差 0.0000%；
  东财 fqt=2 实测分段仿射、日收益被缩放，禁止入库，`_bf_fetch_one`
  兜底同步修正）；2005 全 A 回填低速执行（2 线程/1s、只 sh/sz）
  + 东财兜底；**v6.6.5 扩为三级兜底**：腾讯 → **同花顺深历史**（last.js 近140根 +
  按年文件回拼，完整前复权口径原样使用，与库内口径不同时由重叠偏差检测**整只**
  替换绝不逐条混写）→ 东财，腾讯整域 501/断连时回填不再中断；
  501 全局暂停自愈 + 断点续传 + 6 线程；
  `_bf_tx_fetch` 支持 hfq/qfq/不复权三种口径（不存在复权位时不复权翻页需带 end，2026-09-27 修）；
  **v6.2.3**：每股网络请求 5→3——`_bf_fetch_one` 直接把已抓到的腾讯不复权末价
  作为第二条返回值（不再调 `_raw_last_price`），并把 raw 尾部 `date→close` 存入
  `_BF_RAW_HINT`；`_sync_adjust` 新增 `raw_map` 参数优先消费提示做**同日期配对**
  （缺失才回落网络，`_raw_last_price` 保留兜底），全市场约省 100 分钟；
- **清洗**（`data_clean.py`，默认只出报告，`--fix` 才改库；报告写入 `reports/`）：
  ① 结构异常删除；② 除权残留整只重拉——判定与 `stock_gui._bars_anomalous`
  完全同规则（新股前 10 根、相邻间隔>30 天、指数/退市整理、ST 现名回溯放宽到
  10%、ETF 折算孤立跳变放行，避免"越清理越误报"）；③ 停牌缺口只报近一年
  （不造数）；④ 退市登记（最后 bar 距今>180 天）；⑤ 价格粘性（连续 ≥20 日
  收盘不变 → 整只重拉）；⑥ 孤立代码（有 K 线、无代码表）与北交所源停更统计。
  **v6.2.3**：`scan` 改 `itertools.groupby` 游标**流式**（旧版 fetchall 把全库
  1200+ 万根一次性载入内存、峰值数 GB；流式只留单只，与旧实现逐字节对拍
  stats/问题清单零差异）。
  修复写入统一走 `migrate_one`：深度 = `max(库内根数, --depth=2400)`、按需翻页
  （≤6 页/4800 根）；新序列首根变晚且不更长、或末根变旧时**保留库内原数据**
  （`keep_head/keep_tail`，防浅迁移截断，v6.1.5 热修⑪）；`--repair` 只重拉
  「根数<2400 且首根早于 2021-01-01」的代码补齐 2016–2020 深历史；
  `adjust(code→K)` 存显示缩放系数（hfq×K=乘法前复权）。
- **复权口径（v6.1.5 热修⑪，全链）**：库内统一存**真乘法后复权** =
  腾讯不复权日K × 新浪累计复权因子（`finance.sina.com.cn/realstock/company/
  <code>/hfq.js`）；ETF/LOF 新浪无有效因子 → 腾讯 qfq（日收益保真），
  指数/无事件个股 → 不复权。落地于 `data_clean._hfq_mul`（迁移主源）、
  `stock_gui._fetch_tencent_mul`（在线拉取）、`_bf_fetch_one/_bf_tx_pages`
  （深历史）、`backfill_full.py`、`sync_adjust.py`。此前腾讯 hfq 实为分段
  仿射 `hfq≈a×raw+b`，段内日收益被逐股缩放（浦发 0.63/茅台 0.82/申华
  1.75），已弃用；体检 `--check-adj` 抽样复核（收益比中位 1.0000、越界 0）。
  全库 `--all-adj --force` 重迁（7105 只）后生效；旧口径回测/因子/策略
  缓存需重跑，证据见 `reports/数据异常报告_20260927.md`。
- **复权失真体检**（`data_clean.py --check-adj` / GUI「复权失真体检」，只读）：
  抽样对比库内收盘与腾讯不复权日K的日收益，末段 120 根拟合 `hfq≈a×raw+b`
  并取收益比中位 `s`，`|s-1|>2%` 记为失真，报告 `reports/复权体检_*.md`。

---

## 三、算法层

### 3.1 形态相似度匹配（L1）
- 特征：最近 `W` 日**对数收益率**序列做 z-score 标准化（`W` 见 3.12 的说明）；
- 距离 = 欧氏距离（`_px_distances`，numpy 向量化，较纯 Python 快约 50 倍）+ 多维权重项：
  K线结构 `0.50` / 波动率 `0.80` / RSI `0.50` / 量变 `0.40` / 周线环境 `0.60`；
- 环境惩罚：量能 `|ln(今日量比/历史量比)|`（缺失 0.30）、板块点差（上限 1.2）；
  **大盘指数项默认关闭（v6.5.3，`CFG.MATCH_IDX_ENV`）**——预测只参考自身形态/量能/板块，
  旧口径（大盘涨跌点差惩罚 + 样本分层「大盘±0.8pp」筛选 + 池匹配指数项）可用
  ini `[predict] match_idx_env=1` 恢复；上证/创业板指行情仍用于展示与 AI 市场简报；
- 取 **Top-K=10** 个最相似历史窗口；样本加权：时间衰减（>90 天权重 ×0.3）+ 动态三级权重；
- ETF 收益率序列先做 **MAD 截断平滑**（±5×MAD）消除除权跳变假形态。

### 3.2 三级样本池融合（L1/L2/L3）
| 层 | 含义 | 取样 | 权重 |
|---|---|---|---|
| L1 | 自身历史 | Top-K 形态匹配 | 0.6 |
| L2 | 同行业 | 行业内市值对数距离最近 `N=50` | 0.3 |
| L3 | 同市值层 | 同层随机抽样 `N=100`（排除 L2 已覆盖行业） | 0.1 |

输出 T 日（盘中锚今开）与 T+1 的 **P10/P25/P50/P75/P90** 区间（加权分位数）+ **上行概率**（样本次日收涨占比加权）；
多日预测 T+1..T+10 叠加均值回归衰减 `decay = max(0.6, 1 − 0.04(d−1))`。
**多日累计高/低（v7.5.1）**：不再把每日 `hi[75]`/`lo[25]` 连乘，而是对每个历史样本
把 1..d 日收盘乘成路径，逐日记录路径最高/最低（含起点，保证高≥开、低≤开），
再在样本间取**路径最高 P75 / 路径最低 P25**；单日收益先按当前标的涨跌停钳制，
跨板样本不会把路径拉出非法幅度。日线 `cl/hi/lo` 分位字段保留原口径，
幽灵K线/报告表使用路径累计高/低。
**OHLC 一致性钳制（v6.5.1 热修①）**：收/高/低三组分位数独立校准+`INTERVAL_K` 放大会致尾部分位交叉
（如 P10 收<低），`_fusion_prediction`/`_multi_day_prediction` 现逐分位强制 `lo<=cl<=hi`
且预测高≥开/收、低≤开/收（区间只向外扩，P50/上行概率/信号与回测口径不变）。
**涨跌停钳制（v6.5.2 热修②）**：样本池跨板块（20%/30%板样本次日可达 ±19%），照搬到主板股
会出现"跌停都不够跌"的预测价。现 `_analyze` 按当日 `_limit_pct` 板块口径算出
`lim`（主板10%/创业板·科创板20%/北交所30%；复牌、上市首日等不设限日为 None 跳过）传入两级：
`_fusion_prediction` 把预测**价位**钳到 昨收±lim（live 真实高低扩展后再钳价不破坏只拉宽语义），
`_multi_day_prediction` 把**单日收益**逐日钳 ±lim（幽灵 K 线为一日 bar，累计路径自然合法）。
P50/上行概率/回测口径零改动——仅砍掉物理上不可能的尾部。
**港股上行概率直取 sm701（v7.5.33）**：`mk=="hk"` 且 `_sm701_strategy_usable("hk")`
时，`_analyze_body` 用 `sm701_prob_map` 的 h1 概率（≤末根 bar 的最近概率日）覆盖
`t_pred["up_prob"]` 与 `multi_pred` 的 T+1 行，记 `prob_source="sm701"`/`prob_date`；
展示侧 `_up_prob_tag` 附 `(sm701·MM-DD)` 标签，多日表头/T+5 注明 analog。
OHLC 分位区间仍为 analog 参考；缺概率/开关关保持 analog 口径；A股/其它市场零改动。

### 3.3 打分体系（两个打分器，别混淆）

**（a）事件信号打分**（`_composite_signals`，用于买卖点与消融的 `composite` 候选）——**8 个维度**
（**v6.6.5 动态权重**：下表权重为基础值 `IND_W`，实际权重 = 基础 × 该维度
「信号对错」在线训练的质量系数——看多/看空贡献的次日方向命中率（EWMA α=0.02）
50% 保持基础、最高 ×3 / 最低 ×0.3，样本 <60 线性收缩；结算严格因果（第 i 日
只结算 i−1 日），截断等价性实测无前视；冷却日也参与训练；ini
`[predict] dyn_weights=0` 回静态口径）：

| 维度 | 权重 | 加分 | 减分 |
|---|---|---|---|
| MACD | 1.1 | 金叉 +2 / DIF>DEA +1 | 死叉 −2 / DIF<DEA −1 |
| KDJ | **0（v7.5.26 剔除）** | ~~低位金叉(K<45) +2 / K>D +1~~ | ~~高位死叉(K>65) −2 / K<D −1~~ |
| RSI6 | 0.9 | **v7.5.26 起动量口径**：>70 强势 +1 | <30 弱势 −1（旧均值回归口径 `rsi_mode="revert"` 仅研究复现用） |
| 量价 | 1.0 | 量比>1.5 且收涨 +1 | 量比>1.5 且收跌 −1 |
| MA20 | 1.0 | 站上且 MA20 上行 +1 | 跌破且下行 −1 |
| 筹码 | 0.8 | 贴近支撑峰 +1 | 逼近压力峰 −1 |
| 布林带 | 0.8 | 跌破下轨 +1 | 突破上轨 −1 |
| ADX/DMI | 0.8 | `ADX≥20` 且 +DI>−DI +1 | −DI>+DI −1 |

**v7.5.26 多维评分优化（回测验证落地）**：`backtests/backtest_composite_opt.py`
800 只A股 × 三档风险参数 × 13 变体，与消融同引擎（`_bt_events`）同切分，
训练段选型（Calmar/PF/胜率/年化 rank 0.30/0.30/0.30/0.10）+ 验证段样本外确认：
**动量 RSI + 剔除 KDJ**（`rsi_mom_no_kdj`）稳健/保守档训练选型分第一（1.000），
训练池化 PF 1.36→1.49（稳健）/1.39→1.44（激进）、均回撤 -20.8%→-18.8%，
验证段三档配对净胜（422/376、425/373、410/388）→ 落地为生产默认
（`IND_W["KDJ"]=0`、`rsi_mode` 默认 `"momentum"`，与 GUI 打分 v4.0.1 口径对齐）。
剔除布林带/筹码、MA趋势升权 1.6、静态权重均未过验证（保留原状）。
研究参数 `w_override`/`rsi_mode` 保留供复验；产物 `research/composite_opt_v*`
（r3_三档 + landed2 落地复核）。⚠ 研究脚本多进程必须显式传 mode/覆盖参数——
Python 3.14 Linux 默认 forkserver，worker 重 import 模块会丢父进程改的模块级全局。

触发（全部只用当日及以前数据，**无前视**）：得分 ≥ `buy_th` 且方向由空转多 → BUY；
≤ `SIGNAL_SCORE_SELL(−2)` 且由多转空 → SELL；**方向必须交替**，BUY后冷却 `cooldown` 天、
SELL后冷却 `sell_cooldown` 天（v6.5.1 热修③：不再写死跟随买入冷却；
默认值=买入冷却即保守/稳健8、激进3，设置→预测参数可按档调，ini 落盘，
旧策略缓存缺键自动回退买入冷却）；
**弱市加严**：当日大盘 < `WEAK_IDX_TH(−1.5%)` 时买入门槛 +1（稳健档 2→3）。
**单源（v6.5.1 热修②）**：`analyze()` 展示侧不再手搓打分循环，直接调
`_composite_signals` 全量生成再截后120根——此前分叉（BOLL回升/回落、SELL冷却写死5、
展示侧弱势加严）已消除，图上信号与消融评估同一套；弱势加严只在传入 idx 图时生效，
消融/展示均不传（与历史回测口径一致）。

**（b）多维综合评估**（`_score_action`，给 GUI 面板与 AI 的「合计分 / verdict」）——**13 个维度**（同一张 `CFG.IND_W` 权重表）：
MACD 1.1、**MA趋势 1.2**（MA20/60 多头状态，v3.3 全A实证 IC 0.228）、**形态 1.2**
（L1 形态上行概率，IC 0.265，最强）、KDJ **0（v7.5.26 剔除，0 权维度整行不显示）**、RSI 0.9、量价 1.0、MA20 1.0、
**爆发力 1.0**（20 日动量：10%~35% 加 2 分、5%~10% 加 1 分、>35% 过热 −2 分、≤−15% 弱势 −1 分）、
量能 0.9（5 日均量/20 日均量 >1.5 且收涨）、板块 1.0（行业 5 日收益强于中位 / 前 20% 领先）、
筹码 0.8、布林带 0.8、ADX 0.8。该评估**不直接产生买卖点**，只作展示与 AI 上下文。

### 3.4 波段适合度路由与策略信号展示
波动率适中(25) + 趋势斜率/乖离(30) + 量能活跃(25) + 站上 MA60(20)，≥60 用多维信号，否则整段换成 MA20/60 趋势跟踪。
单股消融选中的算法（MACD/KDJ/RSI/布林/MA/形态/**筹码峰/板块轮动**/多维）在图上按同规则回放近 250 根信号；
**连续同向信号压缩**为同向首条（回测开平仓语义不变，避免图上成串重复 B/S）；
**激进档信号密度兜底**：所选策略近 250 日信号 < 8 个时改用多维评分（沿用该档参数：激进=买点门槛 1/冷却 3），
保证震荡区间（如 5~6 元箱体）也能标出足够波段买卖点；兜底在面板「信号口径」与报告中标注，不改动消融缓存与选型。
**v7.3.0 外接算法（sm701，test 风险偏好已删除）**：风险偏好回归三档；
sm701 改为**外接算法**接入（`external/sm701_ext.py`，`init_host(globals())`
注入宿主）——
- **多市场（cn/hk/us/futures/crypto）**：市场策略链「工坊绑定 > sm70x 直出 >
  无策略（只看行情）」——`sm701_ext=0`（ini [predict]）时该市场不再直出，
  只看行情不出买卖点；直出信号的买卖点由 `_sig_sm701()` 滞回产出
  （`≥0.55` BUY、`<0.50` SELL），风控走外接参数 `_SM701_EXT_RISK`
  （=原 test 档激进宽松参数，仅作用 ATR 止损/移动止盈）；
- **A 股消融候选（可选）**：「sm701上涨概率」候选可参加单股策略消融
  （`ini [predict] sm701_ablation=0` 关）、`sm701_ext=0` 时同样剔除；
  消融候选与 CLI 导出共用 `strategy_signals_full` 同分支；
- **兜底口径**：外接算法（sm701）/外部策略（工坊）不混入
  「近250日信号过少→多维评分」回退与「异动相似覆盖」，保证纯模型/纯规则直出。

**sm701 云 API 兜底（v7.5.21，`external/sm701_cloud.py`）**：本地没有 sm70x
模型/数据时，用 StockModel 云服务（`https://<quant-host>/platform`，
官方文档 `/platform/docs`）的概率直出：
- 接口：`POST /v1/predict`（`{"codes":[…]}`，≤50 标的，Bearer `sk-sm-…`，
  ¥0.10/次、失败不计费、普通用户 2 秒/次）、`GET /v1/balance`（余额/限流）、
  `GET /health`（探活）；编码与本工程同构（`sh600519`/`hk:00700`/`us:AAPL`/
  `crypto:BTC/USDT`/`fut:RB0`，加密小时 `BTCUSDT`）。
- 配置：环境变量 `SM701_API_KEY`/`SM701_API_URL` > ini `[predict]
  sm701_cloud_key/sm701_cloud_url` > 默认地址；`sm701_cloud=0` 停用；
  `sm701_cloud_ttl` 控制结果缓存（默认 300s）。base URL 空路径自动补
  `/platform`，tailnet 复用宿主 `_open_url` 强制直连（`_is_tailnet_url`）。
- 接入点：`sm701_prob_map()` 在「该市场无本地模型」时用云端补**最新一日**
  概率（云端只发布当前数据时点，历史回测仍需本地模型；有本地模型时零
  云端调用，A股消融候选仍按 `sm701_has_model("cn")` 过滤）；
  `_sm701_available(market)` = 本地模型 or 云 Key，供多市场直出与缓存策略
  可用性判定；非 cn 无本地模型时标签标「仅最新一日；本地模型未装」。
- 可靠性：401/402/429/503 转中文提示（不回显 Key），429 按 `Retry-After`
  重试一次，结果按标的缓存避免界面刷新重复扣费；首次调用前用 `/v1/balance`
  读账号 `rate_limit_seconds` 自适应节流（管理员 0=不限，普通 2 秒/次）；
  设置→外部策略「测试连接」调 `/v1/balance` 显示余额/限流，未填 Key 时只探活
  `/health`；「试算当前股票」真调 `/v1/predict`（¥0.10）显示概率/模型/时点。
- **选股风格 + 双因子自动切换（v7.5.76）**：
  ① `external/sm701_quality.py` 新增 `STYLES`（默认1205/抄底反弹/趋势启动/
  趋势延续/低波稳健/量价突破/缩量回调）：`_style_mask_score()` 风格硬过滤 +
  因子 rank 与 1205 h10 概率 rank 混合打分，各出 Top5（行业上限 2 只）；
  `_validate` 同表输出各风格 2024+ 前向验证；荐股页风格下拉仅 sm701精选
  模式生效。`_features_at` 统一改复权价窗口（修 dist_high60 基不一致：
  原均线/高点用原始价、现价用复权价）。
  ② 单股消融（`_run_ablation_body`）：训练段 sm701 连续概率对未来5日收益
  Spearman IC（`_series_ic`）≥`CFG.SM701_DUAL_IC_MIN`（默认 0.10，
  ini `sm701_dual_ic`）时，在排除 sm701 的候选池按 `_pick_one_from_pool`
  选其他优胜，`_dual_blend` 按 60 日块 walk-forward 估权（250 日回看、
  网格 0~1 步长 0.1、样本须 `t+H<块起点` 即 embargo=H；`_causal_z`
  扩展窗严格过去标准化）生成双因子信号，双因子训练 IC ≥ 其他优胜才把
  该档候选替换为 `dual_sm701`（meta 存 IC 三值/权重轨迹尾）；门槛/组对
  只用训练段，验证段仅报告。信号生成端 `analyze`/`analyze_finish_signals`/
  `strategy_signals_full` 经 `_sig_dual_sm701` 同口径重算。
- **sm701 精选（1205）生产流动性池（v7.5.63）**：`external/sm701_quality.py`
  非 `--validate` 模式只对近 40 日日均成交额 ≥5000 万（且 ≥15 根）的股票复算
  概率，与选股层 `amount20≥5000万` 同口径——微盘股模型分再高也无法在 2 万
  模拟盘整手成交，先剔除可把 quant 的实时特征矩阵缩小约一半；验证模式
  （`--validate`）不受影响。

### 3.5 筹码分布
逐日按换手衰减历史筹码（换手率 ≈ 量/中位量 ×2%，限幅），当日筹码在 [low, high] 均匀摊到价格桶；
支撑/压力取现价上/下方**3bin 平滑后最厚的筹码带**（v6.1.5 热修⑤：原「最密集局部峰」
在现价切在主峰侧面时会把远处 0.7% 的小凸起选成压力，如 002241 全历史口径压力 27.33，
而 24~25 元厚带被判非峰）；获利盘 = P(成本 ≤ 现价)。
图表右侧筹码柱与右栏「筹码参考」统一用**全历史口径** `res["chips"]`（此前主图按可见
250 根窗口另算，支/压与右栏不一致），筹码柱按 `ymap(价格)` 绘制（修复与价格轴上下颠倒）。
**同花顺式筹码峰（v6.1.5 热修⑧）**：
- 换手率：有总股本时用**真实换手** `量(手)×100/总股本`（总股本 = `stocks.mktcap`/现价），
  否则退回 量/中位量×2% 启发式；两者再乘 `CFG.CHIP_DECAY_SCALE=0.5`（换手衰减系数，
  与同花顺 002241 剖面校准：1.0 时老筹码消失过快、现价上方仅 ~32%，0.5 时 ~45%、
  均本/获利比例与同花顺一致）。
- 布局：非紧凑屏右列按 `CFG.CHIP_W_RATIO=0.17` 加宽（上限 30%），**基线在左**
  （K线区右缘）、柱向右生长（同花顺同向），最右留 `CHIP_AXIS_STRIP=36px` 价格条
  （十字光标价格标签固定在此、横线延伸过筹码列）；**细横条**（柱高≈0.5×桶距、
  上限 3.5px，同花顺式留间隙；热修⑬ 由连片实心矩形改回），
  现价下方红/上方绿；BOLL 图例移到绘图区右缘；紧凑屏窄列（strip=6）。
- 桶数 `CFG.CHIP_NBIN=360`；信号引擎（chip_snapshots/_chip_feats_py）不随此处变化。
- **支/压叠加层级（v6.1.5 热修⑨）**：支撑/压力虚线移到 K线/信号之后绘制（压在最上层，
  不再被筹码柱盖住），标签加 `PANEL_BG` 底色框 + 线色描边（密集筹码上也可读）。
- **标签不遮峰（v6.1.5 热修⑫）**：筹码柱宽度先减去标签占位 `lab_reserve`
  （按「支/压 xx.xx」实测字宽 + 12px，右侧才排标签），标签区与筹码柱完全错开，
  峰尖/最厚带完整可见（此前柱体一直画到价格条左侧、被黑底标签压住）。

### 3.6 事件回测引擎（单股，`_bt_events` / `backtest_signals`）
T 日收盘信号 → **T+1 收盘成交**；**ATR(14) 止损** + **移动止盈**（最高价突破 `entry×trail_trigger` 后止损上移到 `最高价×trail_ratio`）；
盘中 low 触发即离场（开盘已破则按开盘价）；输出 交易数/胜率/区间收益/年化/最大回撤/盈亏比/净值曲线。
年化口径（v6.1.8 P0）：`_bt_simulate`/`_bt_events` 均用**回测区间起点**日期计算年数（下限 0.25 年），
首信号远晚于区间起点时不再虚高。
三档风险参数：保守 `(1.5, 1.01, 0.96, 3, 8)`、稳健 `(1.5, 1.015, 0.95, 3, 8)`（v6.3.1 由 `2, 5` 收紧入场；v6.4.2 由 `1.02, 0.94` 收紧止盈为早止盈：+1.5%启动、回落5%即走，只做高胜率）、激进 `(2.5, 1.05, 0.90, 1, 3)`
（v6.2.3 起三档，原第四组「高风险」(6.0, 1.15, 0.80, 1, 2) 随档位重定名删除；
才移动止盈、买点门槛 1/冷却 2；**不设最大回撤止损**，v6.1.8 的 500 日 MDD 机制已删除）
（顺序：atr_mult / trail_trigger / trail_ratio / buy_th / cooldown）。

**auto 风险偏好（v7.3.1）**：`ini [predict] risk_mode=auto` 时交易层动态解析——
上证（sh000001）收盘对 BOLL(`AUTO_RISK_WINDOW`=20, `NBDEV`=2) 的带内位置
`pos=(收盘−下轨)/带宽` 三等分：下1/3→保守（弱市贴下轨）、中1/3→稳健
（中轨附近）、上1/3→激进（贴上轨；`auto_boll_zone()` 只读最新一根及以前
日K，无前视，60s 进程内缓存；数据不足抛错由调用方回退设置档）。
解析结果只替换交易层参数与信号兜底/异动覆盖档（`_bt_events`/多维兜底/
复合打分都用解析档参数），消融选出的算法/缓存不变；AI 行为约束经
`ai_risk_mode()` 同样解析（`RISK_AI_GUIDE["auto"]`）。组合口径的同套切换
回测见 4.x `backtests/backtest_tiers_auto.py`。

**GUI 单股回测面板（工具→信号胜率，2026-09-26 升级；v6.1.6 与消融统一）**：
`backtest_signals` 内部为 `_bt_simulate`（单段）+ 组合全期/分段，用于 IC/信号后收益等
信号质量统计；面板的**全期/训练/验证指标**在 v6.1.6~v7.5.6 使用消融同引擎
`_bt_events`/`_bt_segments`（`val=max(200, n/4)`、预计算 ATR、盘中假K不计入，
GUI 面板与 `stock_backtest_export.py` 共用），
保证与「策略消融」弹窗及每只股导出逐项一致（此前两个引擎：trades 含浮仓、
固定前 75/25、分段 ATR 重算，sz002241 验证集 10 笔/-7.0% vs 弹窗 9 笔/-6.8%）；
v7.5.7 多空拆分/杠杆改用 `_bt_simulate(mode=long/short/both)`（见下条），
信号与风险参数仍同源；
`_bt_events` 同步补齐 `closed/floating/avg_win/avg_loss/profit_loss/trades_list`
（向后兼容，trades 只计已平仓）。另算 **IC(T+1)/IC(T+5)**（信号方向 +1买/-1卖 vs
未来收益的 Spearman 秩相关）与 **信号后 1/5 日收益/上涨占比**。面板回测**与消融同窗**
（`strategy_signals_full` 在近 `ABL_BARS`=1000 根上重算；主图仍只展示近 250 根），
否则指标型策略信号会落在切分之外、或训练段落在策略数据起点之前（如 L2 行业ETF 2024
才有数据 → 训练集恒空、曲线水平线）。面板上：收益曲线
**只画训练集净值**（验证集底纹+指标文本，不显示净值）、训练回撤子图、B/S 信号点；
工具窗口按屏幕自适应（最高 1320×980）。
**面板热修（2026-09-26）**：`_draw_curve` 每次重绘先 `cv.configure(bg=BG)`（主题切换后
不重建窗口也不会"黑底白块"），验证集底纹改 `AXIS_TXT` + `stipple="gray12"`（浅色/深色/
高对比通用）；`run_bt` 结束 `yview_moveto(0)`，结果文本回到顶部直接展示全期/训练/验证；
主图 MA 图例按 `cv.bbox` 实际字宽推进（HiDPI 不再重叠）。

**结果与当前分析的绑定（v7.5.20）**：同股自动重分析会**替换 `res` 对象**（盘中跨快照
`_tick_done` 重分析、应用 quant 消融策略后的 `_refresh_done`、15 分钟自动刷新），
`run_bt` 的完成回调原先用对象身份 `self.res is res` 判等——同股结果被整批丢弃，
面板永远停在「后台计算中…」（quant 批次重分析更频繁，命中率更高）。现改为：
①丢弃条件只看**代码是否已切**（`full_code` 不同才丢）；②结果键=
`(full_code, 策略签名)`，签名=算法/标签/档位/落库时间（`_strat_sig`）——签名未变
照常渲染，签名已变（用户重选策略）自动按新策略重跑；③工具窗可在分析前打开：
`run_bt` 无 `res` 时给出「请先分析预测」，`_loaded()` 调 `_maybe_refresh_tools_bt()`
在分析完成后自动补算（同签名不重复算，避免重信号算法白跑）；④结果顶部标注
「当前策略 + 回测窗口」；⑤副产物修复：`[ui] last` 改存**上一次成功分析**的正式代码
（原存搜索框原文，半截搜索词会让下次启动 `normalize_code` 失败、模态「代码有误」
卡住启动），启动时校验失败即清空。

**多空拆分 / 杠杆（v7.5.7；v7.5.9 爆仓重置与置信度杠杆）**：设置→交易/融资 按市场配置
`finance_市场`（允许融资/杠杆做多）、`short_市场`（允许做空）、
`leverage_市场`（1~20，**上限**）、`adaptive_市场`（置信度自适应）、
`conf_lo_市场/conf_hi_市场`（置信区间）、`basepct_市场`（单票基准%，
A股10/港美期19.2/加密32）、`trend_crypto`（MA60 趋势闸门），
ini `[trade]`；默认全关/1 倍保持旧口径，仅 crypto 默认 adaptive=1、
conf 0.55→0.60、trend=1。
`_bt_simulate(mode=long|short|both, leverage=, market=, adaptive=,
conf_lo=, conf_hi=, trend=)`：多头 BUY 开/SELL 平；空头 SELL 开/BUY 平
（收益 entry/exit−1，止损/移动止盈镜像）；both 为反转系统（BUY 平空开多、
SELL 平多开空，单账户）。
**v7.5.9 逐笔杠杆/爆仓/重置**：每笔开仓从信号说明解析 sm701 概率，
按 quant `ai-quant/trading/leverage.py` 口径
`lev=1+(配置杠杆-1)×clip((置信度-conf_lo)/(conf_hi-conf_lo),0,1)`
（空头置信度=1-概率；融资关闭/无概率=1×）；强平价
`entry×(1∓1/lev+0.5%)`，持仓期用 low/high 先于止损检查，触发按
（跳空时取开盘价）强平价平仓、`ret_lev=-100%`，随后**净值重置为 1.0**
继续回测（`detail.reset=True`，曲线画「爆仓重置」竖虚线）；
`detail` 新增 `ret_lev/lev/conf/liq_px/liq_hit/reset`，`trades_lev` 为
杠杆后序列（`trades_list` 仍为价格收益，兼容研究脚本），指标新增
`avg_win_lev/avg_loss_lev/profit_loss_lev/liq_count/reset_count/avg_lev/max_lev`。
**K线买卖点悬停**：`_sig_lev_text` 用同一公式算实际杠杆，状态栏与主图
浮层显示 `多/空 X.Xx（上限 Nx，置信 c）· 调仓至 B 成（名义 E 成）`；
未融资 1.0x；未开做空的 SELL 显示「平多」。
**加密回撤平仓（v7.5.12）**：`_bt_simulate(maxdd=)` **仅 `market=="crypto"`**
生效（A股/港美期传 0）；跟踪收盘权益峰值，权益回撤达到 maxdd%（默认 50）
时按阈值权益对应的价格平仓，记录「回撤N%平仓」（`dd_count/dd_hit`），
以平仓后权益为新峰值、**可继续开仓**；爆仓重置时峰值重置为 1。
ini `[trade] maxdd_crypto`（设置→交易/融资，0=关闭）。

**sm702 止损否决（v7.5.11）**：`external/sm701_ext.py` 只读
`sm702/outputs_crypto/` 的 walk-forward 预测与最新信号，
`sm702_pred_map()` 按代码/日期缓存；`sm702_veto()` 判断 crypto BUY 是否
连续 N 日处于止损概率 top-q，`sm702_mult()` 按胜率给仓位倍数
（`(胜率-0.5)×mult_scale`，上限 `mult_max`，胜率 < `min_rate` 否决）。
`_sm702_filter()` 在 `_dedup_signals`/MA60 之后给 BUY 打
「【sm702否决】」（图空心 B否），`_bt_simulate` 跳过；有效信号的实际
杠杆乘以 sm702 倍数并受设置杠杆上限约束；SELL 平仓不受影响。
设置→外部策略页含 sm702 开关与 q/persist/mult_scale/mult_max/min_rate，
sm701 总开关/消融开关/买阈/卖阈也移到该页（ini `[predict]`）。

**crypto 趋势闸门**：`_crypto_trend_filter` 在 `_dedup_signals` **之后**
给收盘跌破 MA60 的 BUY 打 `【MA60闸门】` 标记（图上空心「B闸」），
避免先丢 BUY 导致连续 SELL 被压缩、近期买卖点消失；回测层
`_bt_simulate(trend=True)` 跳过被拦截 BUY，开空同样要求跌破 MA60
（平仓不受限）。
`backtest_signals(..., full=)` 返回 `long/short/combined` 三套（顶栏 `total`
仍是数值，兼容旧报告），训练/验证/IC 分方向打包；工具→信号胜率新增「方向」
下拉（总共/多头/空头）、明细表「向/杠杆/价格收益/杠杆收益」列，顶部并排
显示三向全期收益/胜率/交易数与爆仓次数。A股默认不融资不做空；
交易记录插件 `_acc_leverage` 同步读取 `[trade]`（finance=0 强制 1 倍）。

**交易明细子页（v6.3.3）**：`_bt_events` 新增可选 `detail_out`——逐笔记录
`{entry_i/entry_date/entry_px, exit_i/exit_date/exit_px, ret, reason}`，
reason ∈ 信号卖出 / ATR止损 / 移动止盈 / 持仓中（末笔未平仓：exit_* 为 None、
exit_px=期末收盘）；`_bt_segments(..., detail=True)` 为全期/训练/验证三段结果附
`detail`（默认 False，批量研究/逐股导出口径与性能不变）；面板「交易明细」子页
Treeview 展示 段/序号/买入日价/卖出日价/收益/原因，可按段筛选、点列头排序，
盈利绿/亏损红/浮仓金色；导出 txt 追加「交易明细」CSV 段，JSON 新增
`trades_detail`（full/train/val）。

**图表预测显隐（2026-09-26）**：`slice_view` 只在视野到达最新K线（`end >= n_total`）时
追加 T+1 `pred` 与幽灵K线，翻看历史（pan>0）时整体隐藏，"预测"分界线与 T+5 标注同步隐藏；
`_build_ghosts` 独立成函数，`_apply_progressive` 增量更新时重算 T+5/T+10。
**回测导出（2026-09-26；v6.3.3 加逐笔明细）**：信号胜率页「导出回测」——`.txt` 写头部（股票/策略/参数/区间/
切分/成交口径）+ 面板明细 + **交易明细（段,买入日价,卖出日价,收益,原因）** +
净值曲线数据 + 免责声明；`.csv` 写逐日 `date,net_value,drawdown`
（UTF-8-BOM）；`.json` 新增 `trades_detail`（full/train/val），`full` 不再携带
`_rows` 原始K线与 `detail`（控制体积）。导出取当前面板结果（`_bt_last`），未计算时提示先计算。

### 3.7 三档组合引擎（v6.2.3 权威实现、v6.3.1 稳健档收紧、v6.4.2 稳健加熔断、v6.5.0 档位重构、v7.3.0 删 test 实验档，`tier_*`；激进=板块轮动策略）
> **绝对价/流动性门槛口径备案（v6.1.5 热修⑩，二轮审查 P0-2）**：`tier_load_panel`
> 用 `adjust.k` 把 hfq 缩放成「以今天为锚」的乘法前复权价，`_TIER_MIN_PRICE=1.0`、
> `_TIER_MIN_AMOUNT=3e5`（3000万）作用其上；k 含历史日之后的分红/送转信息，
> 因此历史可交易池带当前锚、跨日期重跑不完全可复现。收益率类指标（ret20/vol20/
> beta/闸门）为比值，k 可约掉；**仅可交易池/绝对阈值受损**。彻底修复需库内保存
> 历史复权因子（point-in-time），列为后续项；`daily_picks` 仙股过滤已改为显示价
> （hfq×k≥2，原比 hfq 原值形同虚设）。

标的口径 4 个 × 稳定档位 3 个（v7.3.0 起 `test` 实验档已删除，sm701 改外接算法接入，
见 3.4 节与 3.7 末）：

| 口径 | 池 | 排名基数池 |
|---|---|---|
| `all` | 全A个股（**不含 ETF**） | 个股池 |
| `main` | 沪深主板个股 | 个股池 |
| `etf` | 仅 ETF/LOF | ETF 池 |
| `all_etf` | 个股 + ETF | 合并池 |

| 档位 | 评分 | 持仓/调仓 | 闸门 |
|---|---|---|---|
| 稳健（长期持有，v6.5.0） | 四口径：`blend` = 0.5·rank(ret20) + 0.5·(1−rank(vol20))；IC 确认层 + 换仓缓冲带20 + `mdd_guard=0.08` 回撤熔断 | **Top10** / 20 日 | 上证 MA20 |
| 均衡（中期持有，v6.5.0=老稳健） | 四口径：`blend` 等权 Top10；IC 确认层 + 换仓缓冲带10 + `mdd_guard=0.08`（= v6.4.2 老稳健口径；原 beta-Top5 / blend_mom-Top20 均衡策略淘汰） | **Top10** / 10 日 | 上证 MA20 |
| **激进** | 四口径均为 `rotate` = `0.5·rank(sector_ret20) + 0.5·[0.7·rank(ret20) + 0.3·(1−rank(vol20))]`（板块轮动为主；原高风险档，v6.2.3 定名） | Top5 / 10 日 | **板块轮动闸门**：`0.6·sec_breadth + 0.4·(上证MA20) ≥ 0.35`（大盘权重 40%）；**允许涨停价买入（打板）** |

- **相位平均（tranche）**：资金分 `reb` 份、相位错开独立运行后取净值平均，并报告**相位年化区间**；
- **成交与费用**：T-1 决策 → T 日收盘成交；滑点 0.1%/边、佣金万 2.5（最低 5 元）、印花税千 1（卖出）、过户费万 0.1；
  100 股整手、涨停不买、跌停不卖、停牌顺延、连续 20 日无 K 线按最后收盘价了结；
  **激进 档例外**：`cfg.allow_limit_up=True` 跳过涨停不买判定（回测约 1.3%~1.9% 买在涨停价，
  生产端 `tier_latest_picks` 输出 `limit_up` 标记供提示；
  **v6.2.4 起生产端默认剔除动态 PE≤0（亏损）候选**（`picks_exclude_loss`，
  ini `[picks] exclude_loss=0` 可关；PE 缺失不过滤；不参与历史回测））；
- **荐股确认层（v6.2.0，`tier_ic_confirm`；v6.3.1 支持档位级开关）**：个股历史信号 IC——滚动 120 日窗计算
  「近5日收益（信号强度）→ 未来5日收益」Pearson IC（cumsum 向量化、行分块控内存，
  缓存 `_TIER_CACHE["ic"]`）；确认条件（全截至 T-1，防前视）：**IC>0 且 t≥2 且样本对≥60
  且 T-1 日 MA20/60 多头趋势在场**（IC 与指标综合考量；120/5/60/2 全为自然数、不做寻优，
  防过拟合）。`tier_sim_phase(ic_ok=)`、`tier_eval(ic_filter=)`、`tier_latest_picks(ic_filter=, top_n=)`
  三个入口共用；确认不足时宁缺毋滥（持仓可少于 TopN、余下持现金）。当期确认覆盖约
  100/6317 只——IC 显著本身是高门槛。**v6.3.1：稳健档 `TIER_CFG*["稳健"].ic_filter=True`
  为档位默认（`tier_eval`/`tier_picks_stats`/`tier_latest_picks` 均按 cfg 生效），
  全局 `ic_filter=True` 仍强制全档开启（picks10 回测）**；
- **稳健档降换手（v6.3.1，`hold_buffer`）**：调仓时在位股排名仍在 `top+buffer`
  （稳健档 10+10=Top20）内即保留，只有跌出缓冲带才被替换；配合 Top10+IC 确认后
  全A 组合交易数 9708→4180 笔（-57%），val/bull 显著增强；
  `tier_sim_phase` 同时修正「实际买入加入当期 target」——避免整手/涨停跳过后
  买入的标的次日被旧目标误卖（该修正令均衡/激进档旧批次数字小幅变化）；
- **稳健/均衡档回撤熔断（v6.4.2 稳健，v6.5.0 均衡同步，`mdd_guard=0.08`）**：`tier_sim_phase` 跟踪本相位净值峰值，
  从峰值回撤超 8% 即按收盘清仓（reason=`mdd_guard`，跌停/停牌顺延），清空目标、
  峰值重置为熔断后净值，下个调仓日才可重建；单段回撤被机械限制在 guard+跳空量级，
  连续下跌会多次触发、全期总回撤仍可能超 guard，但显著小于无熔断。
  实测（v6.4.2，全A全期）+73.5%/-19.5%/4180 笔 → **+69.4%/-16.4%/4281 笔**（-3.1pp 回撤，
  代价 -4.1pp），val +50.5%→+48.9%、bull +87.9%→+88.7%；
  10 万 picks10 口径同步 +65.6%/-19.7% → **+61.2%/-16.6%**。
  阈值取 8% 自然数、未做寻优；激进不设，保持进攻弹性；
  生产端“当前目标持仓”仍走 IC+Top10（熔断只作用回测引擎，实盘请手动同口径执行；
  v6.5.0 起稳健 reb20，长期持有请按 20 日节奏手动执行）；
- **10 万元荐股组合回测（v6.2.0，`backtests/backtest_picks10.py`）**：**组合总资金 10 万**
  （非每只 10 万）——每档 IC 确认后按综合分取 **Top10**、每只约 1/10 仓（约 1 万），
  稳健 20 日 / 均衡 10 日 / 激进 10 日调仓（v6.5.0；此前三档均 10 日），其余约束同组合引擎；
  **本金规模影响结果**（整手粒度 + 高价股预算买不进：10 万×Top20 时 >50 元股无法建仓），
  与 100 万相位平均口径数字不可直接互比。全期/样本外/强势段三档结果见
  `research/picks10_{full,val,bull}.json`；IC 层贡献对照（同本金同 Top10 无 IC）：
  稳健 +19.4%→**+61.2%**（v6.3.1 含缓冲带10；v6.4.2 含 8% 熔断，原 +65.6%）、
  均衡 +9.7%→**+33.5%**、样本外稳健 -3.4%→**+40.1%**（原 +43.5%）；
- **评分族**：`rotate`（板块轮动，v6.1.9 新增）供激进档使用——行业 20 日动量（`sector_ret20`，
  取自 `stocks.industry` 成分股等权）排名 + 个股动量/低波基准；ETF/无行业退化为自身动量。
  `blend_mom`/`mom`/`beta`/`beta_sh`/`beta_star` v6.5.0 起保留仅作研究对照（无组合档在用；
  beta 在主板池已证伪，blend_mom 旧均衡已淘汰）；
- **稳健档偏动量（v6.1.11 历史，v6.2.3 淘汰）**：该档（原「稳健」，blend_mom 0.6）
  已随 v6.2.3 档位重定名删除；现「稳健」= 原「均衡」（`blend` 等权）。历史结论：
  等权 `blend` 会因低波分位差恒定而系统性挤出高波动成长股（当时证据），
  v6.3.1 以 IC 确认层（趋势在场）弥补该缺陷；
- **稳健档收紧（v6.3.1）**：`TIER_CFG*["稳健"]` 由 Top20 改 **Top10 + `hold_buffer=10`
  + `ic_filter=True`**；全A 组合全期 +30.2%/-8.6%/9708 笔 → **+73.5%/-19.5%/4180 笔**，
  val +4.8%→**+50.5%**、bull +17.4%→**+87.9%**；代价是全期回撤扩大（IC 趋势确认在
  2023~2024 弱市更吃亏）。配对实验（全A/全期，含数据同批）：IC+Top10 无缓冲
  +83.0%/4480 笔（1M 口径），缓冲带10 换手再 -6.7%、收益 -9.5pp；Top20+缓冲仅
  -3% 交易（前 20 名换手极快，缓冲几乎不生效）；换手上限（每次最多换 N 只）可降
  换手 -35%~-50% 但全A val 收益明显受损，未采用；
- **闸门族（v6.1.9）**：`tier_make_gate`（指数 MA）用于前三档；`tier_make_rotation_gate`
  （板块轮动，大盘权重 40%）用于激进档，`cfg.gate_mode="rotation"` 时由 `tier_build_gate` 分派；
  全期开闸 1010/1636（62%）> 旧闸门（全A 创指 MA60=777、上证 MA20=857）；
- **基准（v6.2.3，v6.5.0 调整）**：稳健 / 均衡 = 上证（v6.5.0 起均衡由科创50切回上证，
  与其承接的老稳健策略同基准）；**激进 = 科创50**（不分科创板权限），报告另附创业板指/上证**三基准对照**；
- **sm701 外接算法（v7.3.0；`test` 实验档已删除）**：sm701 桌面库按「外接算法」
  隔离接入——算法本体迁移到 `external/sm701_ext.py`（适配层入库；sm701 目录
  数据+模型、约 7GB 在仓库外，`.gitignore` 排除 `sm701/`，git 不分发；
  `stock_gui.py` 一行桥 import + `init_host(globals())` 注入宿主，模块不再
  内嵌任何 sm701 代码）。口径沿用 v6.4.x~v6.6.5：
  `score="sm701"` 概率分数 kind（`sm701_score_matrix()` 显式 overrides 研究仍可用）；
  组合档位 `TIER_CFG` 只剩稳定三档（旧 `_SM701_TEST` 删除，相关组合入口/CLI
  `--tier test` 退役）；`tier_default_names()` 返回稳定三档；
  - **路径解析 `sm701_paths(market)`**（v7.5.17 Windows 优化）：桌面目录
    用 `_desktop_roots()` 实测——Windows 走 `SHGetFolderPathW`
    （OneDrive「桌面备份」重定向后真实桌面在 `~/OneDrive/Desktop|桌面`，
    硬编码桌面路径会全部落空），OneDrive 环境变量与标准桌面目录兜底；
    优先桌面 `sm701 (副本)`，其次 `sm701`，
    再查仓库同级目录与桌面其它 `sm70*`（v7.4.0）；
    `SM70_DIR` / `SM70_DB` / `SM70_MODEL` / `SM70_PRED`（兼容 `SM701_*`）
    或 ini `[predict] sm701_dir`（设置→外部策略「浏览…」选择，宿主
    `_apply_sm70_env()` 映射成 `SM70_DIR`，改后 `_sm701_ext.reset_cache()`
    立即生效；生成的 CLI 读同一 ini 同样生效）可覆盖；只要求目录内有
    `lgbm_train_backtest.py` + 该市场生产模型集
    （v7.4.0 起 `stock_cache.db` / 历史预测文件可缺失）；market=
    cn/hk/us/futures/**crypto** 按市场找 `prod_{mpre}h{1,5,10}_tech.txt`
    （无生产集时 `sm701_has_model()` 返回 False）；
  - **模型口径（v6.6.3；v7.4.0 容错）**：生产定稿三周期 tech 模型等权平均为
    分数；cn 回退旧单模型口径（`SM701_MODEL` 显式指定强制单模型）。模型文件
    若被 git 以 CRLF 检出，加载时统一规范化 LF 再用 `model_str` 解析（否则
    LightGBM 报 `Model format error`）；Booster 按 (mtime,size) 缓存，
    每模型首次 ~2.4s、后续 0ms；每个模型按自身 `feature_name` 取列，
    缺特征时跳过该模型（crypto h10 缺 `crypto_hourly` 分时特征 → 只用 h1/h5）；
  - **历史概率**：各市场 `production/valid_predictions[|_hk|_us|_fut|_crypto].csv.gz`
    （`date,code,prob_h1,prob_h5,prob_h10,prob`；`prob`=三模型等权平均）；
    文件缺失时历史段留空、只做实时复算（A 股单股复用 `sm701_score_matrix`
    的一次全市场矩阵，避免逐股重算；非 cn 单股最多复算最近 250 个交易日）；
    **v7.5.6 加密小时模型（仅本机）**：crypto 优先读
    `sm701/output/crypto_hourly_daily_probs.csv.gz`（quant 机
    `prod_crypto_hourly_k24` + `crypto_hourly.db` 本地生成，date/code/
    prob_hourly，每 UTC 日最后一小时），`sm701_prob_map` 的 crypto 分支
    用它覆盖日线 h1/h5/h10 概率；缺失/无该币/新日期才回落日线实时复算；
    模型、小时库与生成脚本均在仓库外，git 不分发、不上传；
  - **数据读取**：`_sm701_conn()` 只读 URI 打开行情库，`_sm701_stock_info()`
    补股票名/行业/PE/换手率；多市场行情直读 sm701 原生
    `hk_daily/us_daily/fut_daily/crypto_daily`，或 `global_daily.db` 的
    统一 `daily_bars.market` 表（`_sm701_market_bars` / `_sm701_read_bars`，
    训练同源；crypto `BTCUSDT` ↔ `BTC/USDT` 自动映射）；
  - **实时复算**：`_sm701_live_predict()`（cn 全市场）与 `_sm701_live_one()`
    （多市场单股，v6.6.5；v7.4.0 支持 global_daily 统一表与主库兜底）取数据
    较新的行情库（副本/主库之争见 v6.6.4），180 根预热 → sm701
    `lgbm_train_backtest._compute_feats` → 生产三模型打分等权平均；
    已对拍末交易日 2026-09-30 实时复算与落盘 prob 逐值一致（sh600000=0.42401537）；
    缓存 key 用「取数库最新日K日 + 当日 30 分钟桶 + 模型 mtime」（v6.6.5），
    `_SM701_CACHE`/`_SM701_LOCK` 移入 external 模块；v7.5.2 crypto 的
    「当日」/30 分钟桶按 **UTC** 判断（`_sm701_cache_epoch(src_max, market)`），
    主库最新日按市场代码前缀取（`_main_latest_market`，避免加密周末推进
    或 A 股收盘日互相顶高缓存 key）；
  - **开关（v7.3.0）**：`ini [predict] sm701_ext`（默认 1）外接接入——
    0 时 hk/us/futures/crypto 策略链不直出（只看行情）、A股消融剔除候选；
    `[predict] sm701_ablation`（默认 1）控制「sm701上涨概率」是否参加
    A 股单股策略消融（关 = sm701 仅多市场直出/独立使用）；
    两项均可在 设置→预测参数 勾选；`sm701_ext=0`/`sm701_ablation=0`
    时同时禁用缓存里残留的 sm701 策略并修正清理前缀（v7.3.5）；
  - **私有因子安全（v7.3.5；v7.5.2 sm70x 全系列）**：适配层只含接入逻辑，
    不含特征清单/模型/预测数据；`.gitignore` 递归排除 `sm70*/`、行情库、
    `production` 特征清单、模型/预测文件和 `lgbm_train_backtest.py`；
    `build_client_zip.py` 打包后自检私有文件名与特征名（sm70x 正则覆盖
    sm701/sm702），命中即删除产物；新增 `check_open_source.py` 对
    git 跟踪/未忽略文件做发布前自检（含改名 LightGBM 模型内容、API Key）；
    `requirements-client.txt` 补 pandas，CLI/客户端需 `external/` 与主文件
    同目录，模型/数据仍只在仓库外；
  - **关于页署名（v7.5.2）**：`sm70x_series()` 扫描真实存在的 sm70N 目录
    （或显式 `SM70_DIR`），只有存在模型/数据入口时，设置→关于才显示
    「外接算法：sm701 / sm702（已连接）」与 `assets/smlogo.png`
    「Powered by」品牌图；开源无模型环境返回空列表，不显示任何 SM 标识；
  - **口径冲突（v6.4.0 备案，历史）**：sm701 标签为
    `next_ret = close[t+1]/open[t+1] − 1`（t+1 开盘买 → t+1 收盘卖），是
    A 股 T+1 下不可实现的当日回转口径；本引擎统一「T-1 信号 → T 日收盘成交」，
    天然错开一个交易日。实测组合口径显著为负（test Top10 日调仓 -96.0% vs
    sm701 自身样本外 +49.0%，两组数字不可互推）——这也是 v7.3.0 删除 test
    组合档、sm701 仅作消融候选/多市场外接的原因；全库对照结论见
    `research/compare_tier_sm701.json`（仅稳健档稳定占优，未动三档生产配置）。

### 3.8 策略消融引擎（`backtest_strategy_ablation.py`，AI 不参与）
- **覆盖所有对象**：个股 + ETF 逐个独立消融（≥200 根），输出**覆盖率清单**（纳入/有效/跳过原因/K线不足名单）
  写入 `summary.coverage`，可核验「确实全部跑过」；
- **13 类信号**：MACD 金叉死叉 / KDJ 低位金叉高位死叉 / RSI 超买超卖 / 布林带回归 / MA20-60 趋势 /
  L1 形态上行概率 / **L2 同行业+行业ETF** / 筹码峰支撑 / 板块轮动 /
  **量比放量（v6.1.10 新增）** / **LGBM 预测（v6.1.10 新增，缺库静默回退）** /
  **异动·全市场相似（v6.3.0 新增，见 3.15）** /
  多维评分；
  - **量比（v6.1.10）**：复用 `vol_ratio_at`（近5/前15），BUY=首次放量
    （prev<1.2, vr≥1.5, 收阳）/ SELL=缩量≤0.5 或放量≥2.0 收阴；
  - **LGBM（v6.1.10）**：`LGBMRegressor` 滚动训练，每 50 根用「当日及
    以前」8 维特征（ret5/10/20 + rsi6 + boll_pct + macd_diff + kdj_diff + vr）
    重训一次预测次日收益；±0.5% 阈值 BUY/SELL，3 根冷却；`lightgbm` 包
    缺时静默返回 `[]`——回退到其他候选，**不让缺库打断消融**；
  - **sm701（v6.6.4 新增；v7.4.0 兼容新克隆）**：只读桌面 sm70x 的生产
    h1/h5/h10 三模型等权概率，≥0.55 BUY / <0.50 SELL（滞回，同向不重复）；
    历史读 `production/valid_predictions*.csv.gz`，缺失时由主库/sm701 行情
    实时复算（CRLF 模型可加载、缺库自动降级）。研究批量消融由父进程一次性
    构建 `sm701_score_matrix` 并注入各 worker，worker 只按代码×日期取值，
    避免每只股重复扫描 70MB+ 预测文件；
  - **quant 每日消融（v7.4.2；v7.4.9 quant-only）**：`ablation_quant.py`
    下载 quant 下载中心的 `public/ablation/latest.csv`（三档策略 + 验证指标）
    → 反查 algo → `research/ablation_gui_cache.json`；GUI 启动自动同步
    （12h 新鲜度）+ 数据工具手动同步/批量应用推荐档。`load_research_ablation()`
    对 `source=quant` 用「批次 ts 与文件 mtime 较新者」+30 天有效期（周更批次
    不再被 5 天本地 TTL 误杀）；`_ensure_strategy()` 在 `local_ablation=0` 时
    旧策略过期即使 quant ts 更早也强制保存推荐档并重分析；缓存缺失/过期
    `_ensure_quant_cache_for()` 自动下载；未覆盖 ETF/指数明确提示，不回退本地。
    **v7.5.90 起默认 quant**：`[predict] local_ablation` 默认 0（仅用 quant/
    导入结果），`ablation_sync=1` 自动同步；如需本地回退/重算，设置→预测参数
    勾选「允许本地消融」或 ini 设 `local_ablation=1`；`source=quant` 的 abl
    训练指标为空，三档窗显示 "-"；
    **v7.5.25 本地计算模式**：`local_ablation=1` + `ablation_sync=0` 时
    `load_research_ablation()` 对 `source=quant` 缓存直接返回 None →
    每股回退本地 `run_ablation`（真实交易笔数/训练期/牛熊评分）；
    **v7.5.89 自动选择**：`ablation_view=auto` 时按推荐档自动落策略缓存并
    重分析（详见 3.9 节 Fuyao/自动选择说明）；
    **v7.5.24**：CSV 未发布验证交易笔数 → `val.trades=None`（此前误写 0，
    每股三档窗都显示「交易0笔」），三档/全组合窗对 None 显示 "-"；
    `load_research_ablation()`/批量应用对旧缓存 `trades=0` 占位归一为 None；
    批次 CSV 若带 `{档}_验证交易数/验证交易/验证笔数` 列则自动读入；
    弹窗「本机后台重算」提示仅在 `local_ablation=1` 且无外部策略时显示；
- **L2（v6.1.3 新增）**：每个行业构造「行业指数」——**优先同名行业ETF**收盘序列，无匹配则同行业个股等权收益累乘；
  行业指数 > MA20 且 5 日动量 > 0 → BUY，反向 SELL（时序行业趋势，与板块轮动的横截面强弱互补）；
- **防过拟合**：前 ~75% 训练集选型，后 ~25% 验证集只报告；训练集上把 **Calmar/PF/胜率/年化**
  横截面 rank 后加权选优（保守/稳健 v6.4.2 起 0.30/0.30/0.30/0.10 高胜率导向，原 0.45/0.25/0.20/0.10；
  激进 0.30/0.20/0.15/0.35），并设交易活跃度下限（稳健/保守 ≥8 笔，v6.4.2 起；
  不足回退 ≥3 笔/全量；激进保持 0）；
  **近端子窗一致性（v6.1.5 热修②）**：最近 **250 根**按同权重 rank 取前 25%（下限 2）与全窗前 25%
  （下限 3）取交集，交集内取全窗得分最高；**交集为空回退该档「多维评分」**（防长期横盘/旧 regime
  选出、风格切换后沉默的策略，如 688012 于 2025-09 突破后 RSI 近一年 0 交易 → 回退多维评分）。
  近窗**只取训练段末尾**（split 前 250 根；v6.1.5 热修⑥ 修正——此前取"截至最新 250 根"，
  n=1000 时正是验证段，验证集参与了门槛筛选，验证指标偏乐观，详见
  `reports/GUI过拟合自检.md`），只做 top 门槛否决、不参与权重打分；
  **单股逐笔输出中「激进」与「均衡」选型相同**（`"激进": _bal`，二者只在组合层弱市覆盖上分化，
  见 3.7；所以 per-stock JSON 里后两档逐股相等是设计行为，不是选型故障）；
- **牛熊评分**：上证 MA120 上下分牛/熊段，分段年化；
- **numpy 加速（v6.1.3）**：ATR `cumsum` 滑窗、每对象 OHLC 平行数组复用（10 算法 × 各档共享）、
  净值曲线/牛熊分段向量化；实测 10 算法 6924 对象 **181 秒**（8 进程），较 v6.1.2 的 9 算法 251 秒更快；
- **加速等值性**：加速路径与纯 Python 实现**逐笔等值**（有等值测试）；
- **GUI 单股消融（`run_ablation`，工具→重选策略）**：与本研究脚本同口径——
  **13 算法 + 多维评分 × 3 风险参数 = 42 候选**（v6.6.4 增 sm701；
  研究脚本仍可显式跑全量模式参数，选型窗口恒定稳定三档；sm701（外接算法）
  参加单股消融候选（v7.3.0，可关），
  训练集多指标 rank 选优 + **近端子窗一致性**（`pick_ablation_consistent`，不一致回退多维评分）、
  验证集只展示；选型结论写入 `pick_notes` 与日志（`消融选型 ... [全窗+近窗一致/回退…]`）；
  档位名=选型目标（保守档限定保守/稳健参数候选；激进=年化+Calmar 目标），
  推荐档按**训练集 Calmar** 取最优（验证集不参与），年化波动 >45% 时强制在稳健/激进中取较优；
  策略缓存 5 日。返回新增 `candidates`（全部候选，v6.3.3）。
- **消融策略自动选择（v7.5.89）**：`ABLATION_VIEW="auto"`（设置→预测参数→
  消融策略选择，ini `[predict] ablation_view=auto`）。新增 `pick_auto_ablation(abl)`
  统一选档：`recommend`（本地=训练集 Calmar 最优 + 高波动规则；quant/研究=
  批次推荐/偏好匹配）有效即用；否则 `CFG.RISK_MODE`（auto 经 `auto_boll_zone`
  解析）→ 候选验证年化最高（缺训练年化用训练）→ 首个可用档。`_show_strategy_result`
  在 auto 下调 `_apply_auto_ablation` 直接 `save_strategy` 并重新分析，免弹窗；
  `_auto_reablation`（缓存过期续期）与指数本地消融推荐共用该 helper。
- **全部组合策略窗口（v6.3.3，工具→重选策略/三档弹窗「全部组合…」）**：
  打开时优先 `load_full_ablation`——流式读研究批量产物
  `research/strategy_ablation_per_stock.json`（约 600MB；按行扫描建
  `code→顶层对象字节偏移` 索引，进程内按 mtime 缓存，按需 `seek + raw_decode`
  单只，首次约 4s、之后秒开，不做 TTL 但标注文件日期）；无覆盖/读取失败才
  `_start_local_ablation` 后台本地消融。窗口列出全部 算法×风险档（12+1 × 3）
  候选，顶部「排列方式」14 选一：推荐/档位优先、按算法/风险档分组、
  训练/验证 综合评分（`_ablation_ranks`）、年化、胜率、Calmar、回撤、交易数
  （缺验证样本排末尾）；选行/双击应用 `save_strategy` 并重分析，另有
  「用推荐档」「本地重算(当前参数)」。研究缓存里的三档标记（★推荐/·档）沿用
  `mode_candidates`；缓存过期时用 `_pick_one_from_pool` 按当前口径现算标记。
- **多档同选说明（2026-09-26 备案）**：选型按指标 rank 而非档位名匹配参数，当同一候选
  在稳健（偏 Calmar/PF）与激进（偏年化）两套权重下都排第一时，各档会选到同一策略，
  属训练集选型结果（如 sz002241 各档均为「多维评分·稳健」）；抽样 40 只中 18 只同选、
  22 只有差异。每次选型写入 `stock_gui.log`（`消融选型 ...`），便于核对；若需强制分化
  须先回测验证，当前不引入。

### 3.9 AI 分析（可选，OpenAI 兼容）
- **任意 OpenAI 格式平台**：设置内填 `base_url`（DeepSeek/智谱/opencode 等），自动补 `/chat/completions` 与 `/models`；
- **Key 来源（v7.2.1）**：`get_ai_key()` 按 ini `[deepseek] api_key_source`
  （`env`/`ini`）选择，旧配置无该键时仍「环境变量 → ini → 主目录 opencode-go
  授权」；显式保存的 ini Key 不再被 `DEEPSEEK_API_KEY` 覆盖（避免用 A 平台
  环境变量请求 B 平台网关导致 401）。设置页按来源显示环境变量提示或可编辑的
  ini Key，保存时输入框有值即切回 ini；
- **上下文快照健壮性（v7.2.1）**：`fetch_batch_quotes` 的腾讯/新浪批量源补齐
  `prev_close/open/high/low`；`quote_cache` 只写完整快照，读取到旧版残缺快照时
  视为未命中并联网补齐；`_quote_ensure()` 在 `analyze` 与 tick 合并时兜底缺失
  OHLC；AI 首轮/工具两套 prompt、报告与状态栏统一安全格式化。此前批量源只缓存
  现价/涨幅，盘中 tick 覆盖 `res["quote"]` 后 AI 上下文构建报 `KeyError: 'open'`，
  首轮消息为空又触发备选供应商 `messages: at least one message is required`；
  构建异常时现回退「股票代码+工具提示」最小上下文，不再发送空内容；
- **备选 AI 供应商（2026-11-06）**：设置→AI 接口新增 `[ollama]` 节
  （`enabled/base_url/model/api_key`，默认本地 `http://localhost:11434/v1` +
  `qwen3:4b`）；`_ai_chat_json()` 在主接口抛错（网络/401/5xx/格式异常）时自动
  重试备选，去掉 DeepSeek 专属 `thinking/reasoning_effort` 字段；普通对话与
  工具调用均生效，主备都失败才把两段错误一起抛出；
- **网关兼容**：请求带自有 UA `stock-analyzer/<版本>`（Cloudflare 会以 1010 拦截通用库 UA），
  并带稳定会话头 `x-opencode-session`（opencode zen 必需，缺失报 400 MissingSessionID；同股同模型复用，
  换股/换模型/换用途区分）；其他平台忽略该头；
- **模型列表自动获取**：打开设置自动拉 `GET {base}/models`，可手动刷新，失败可手填；
- **深度思考 + 按需工具取数（2026-11-04）**：设置→AI 接口新增 `[deepseek] thinking`
  （默认开）与 `reasoning_effort`（默认 `max`，可选 low/high/max），仅官方
  `api.deepseek.com` 发送 `{"thinking":{"type":"enabled"}}` + `reasoning_effort`；
  `[deepseek] tools`（默认开）时 AI 分析首轮只发核心快照，模型通过
  OpenAI 兼容 `tools` 调用 `get_kline`/`get_indicators`/`get_prediction`/
  `get_similar_samples`/`get_market`/`get_chips_action`/`get_fundamentals`/
  `get_intraday`/`get_strategy`/`search_news`/`get_etf_constituents` 按需取数
  （`_deepseek_chat_tools` 最多 8 轮，DeepSeek 工具轮 `reasoning_content`
  必须回传）；工具异常/网关不支持自动回退完整上下文；**v7.2.2 起工具调用
  不再仅限 DeepSeek 官方**——Claude Haiku/GLM/Kimi 等 OpenAI 兼容模型同样
  首轮只发核心快照并按需调用，非 DeepSeek 网关不发送思考参数、工具轮省略
  `reasoning_content`；
- **提示词（v6.1.8 按风险偏好动态生成；v7.3.0 起 test 换 sm701 外接档）**：通用要求「直接给买/卖/观望 + 唯一首选方向 + 价位区间 + 建议仓位，禁止模棱两可，结论先行、≤3 条依据、末行风险提示」+ `RISK_AI_GUIDE` 行为约束——保守=等确认/轻仓，稳健=兼顾但须可执行，激进=突破即进攻、禁用「等企稳/观望」搪塞，**激进（最高档）=板块轮动进攻、接受大波动、可直接给打板（涨停价）与集中仓位建议、禁止等企稳措辞**；**`sm701`=外接算法直出**（多市场直出买卖点时围绕模型概率给结论，并明确提示「次日开盘→收盘」日内口径、A股 T+1 不可当日卖出）；系统提示词（`ai_system_prompt`）与首条用户上下文都带该约束（风险偏好变化 → 上下文 hash 变化 → 自动重新提问，不复用旧风险口径的缓存回答）；**AI 风险口径统一（2026-11-04）**：`ai_risk_mode()` 决定行为档——外部策略 / `sm701` 外接直出优先，其余用设置 `CFG.RISK_MODE`（不再被该股策略缓存档位覆盖）；`_send` 把同一档位传给 `ai_system_prompt`，系统提示词与首轮上下文一致；缓存档位≠设置时在首轮上下文注明；
- **数据上下文（旧/回退模式）**：快照/缺口/量比/板块、5/20/60 日收益与 60 日位置、20 日均额与波动、近 15 日 OHLCV、
  MA/MACD/KDJ/RSI/布林/ADX、形态预测分位与上行概率、近期信号、市场简报（含三档闸门+科创50）、筹码分布、多维评估；
  工具模式下不再预塞全文，改为由模型按需调用上述工具获取；
- **ETF成分股 / 当日分时（2026-11-05）**：`fetch_etf_holdings()` 调东财 F10
  基金持仓（`fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc`，带 UA/Referer，
  复用 `_http_get` 限流/熔断/代理），解析响应内各报告期；优先取行数最多的
  年报/中报完整持仓，另存最新季报前 10；内存 6h + SQLite `meta` 24h 缓存
  （`etf_hold2:<code>`），网络失败降级旧缓存。`etf_constituent_perf()` 对前 N 大
  成分股批量取行情 + 日K计算当日/5日/20日/量比并加权汇总；
  `get_etf_constituents` 工具输出统计表；`get_kline`/`get_indicators`/
  `get_intraday` 增加可选 `code`，可查成分股等其它标的（`get_intraday` 即
  当日/最近交易日分时，v7.5.4 另支持 `interval=1m/5m/15m/30m/60m`）。
- **外部环境搜索（2026-11-05；v7.5.0 多引擎）**：`get_external_env` 在
  DeepSeek 官方接口下仍调用 `/v1/tools/search`；非官方网关改走
  `ai_foreign_search()`——移植 quant（`ai-quant/scripts/foreign_search.py`）
  的检索栈：必应主搜索 + Google News / DuckDuckGo 并行抓取，无聚焦词时加
  WSJ/Investing 财经 RSS 最新流（按 `days` 过滤，最多补充约 1/4 条）；
  按检索词覆盖率 + 日期排序、URL 去重；默认两路查询——
  「黄金/原油/美股/港股/A股/美元/美债 最新走势」与「特朗普/关税/地缘政治/
  市场影响」，均带近 N 天时效（`after:` 由 `days` 接管）；支持 `query`
  聚焦、15 分钟内存缓存；成功请求计入 `usage.search_calls`；AI 提示词要求
  涉及外部环境先调用、不得臆测。
- **联网资讯（2026-11-04；v7.5.0 多引擎）**：`deepseek_search()` 封装
  DeepSeek 官方 `POST /v1/tools/search`（仅 `api.deepseek.com`）；其他
  OpenAI 兼容网关（opencode-go / Kimi / GLM / Claude 等）自动改用
  `ai_foreign_search()` 多引擎检索（必应 / Google News / DuckDuckGo，
  免 Key，纯标准库；复用 `_open_url` 代理优先/直连兜底，Bing/DDG 跳转链接
  还原、DDG lite 降级、失败按引擎跳过）。`ai_stock_news()` 检索个股近 30 天
  新闻/公告/业绩（含代码去前缀；`after:` 在搜索引擎侧转成 `when:Nd`/
  `df=` 时效参数；取 5 条 title/summary/date/site 压成短文本），同股 30 分钟
  内存缓存（失败/空结果 5 分钟）；`search_news` 工具支持 `query`/`days`/
  `count`；检索结果作为「联网资讯」段拼入上下文（提示 AI 与行情交叉验证）；
  设置→AI 接口「联网检索」开关持久化 `[deepseek] web_search`（默认 1）；
  无 Key/接口不支持/网络失败均静默返回空串，不阻断分析；官方 Search 按成功
  请求计费（约 $0.75/千次），多引擎免 Key；
- **日期锚 + 日期纠偏（v7.5.17）**：`ai_system_prompt()` 追加 `ai_date_context()`
  ——北京时间当前日期 + 库内最新已完成交易日（`last_completed_td`，60s 缓存），
  工具/全文模式都注入，强调以真实 bar 日期为准、日历今天≠交易日。修复
  `_fetch_quote_sina` 单只快照只取 `f[31]`（时分秒、丢日期）导致 `stale_snap`
  错判一天的 bug，统一拼 `YYYYMMDDHHMMSS`（与腾讯/批量同口径）。
  `AIAgent.bind_res` 现用最新 brief/full 重建首条上下文 `api_msgs[0]`（保留首个
  用户问题），跨日/刷新不再让模型看旧快照日期；
- **账本日期语义（v7.5.17）**：`account_context()` 增 `as_of`（最新交易日）/
  `last_record_date`，`today_buy` 仅在最后记录日==最新交易日时成立，否则置 0
  （历史买入不再被误标为「今日 T+1 锁定」）；`get_positions` 工具输出日期锚与
  修正后的 T+1 说明；`PluginAPI.align_trading_day` 在库日历滞后（录入日 >
  日历最大日）时尊重用户录入日期、不再静默回退到上一交易日；
- **输出可复制（v7.5.17）**：AI 侧栏「复制」按钮 + `_ai_chat` 右键菜单
  （复制选中/最后一条回复/全部对话），`_ai_transcript()` 从 `ui_msgs` 拼原始
  markdown，`_ai_clipboard_set()` 写剪贴板（复用 `copy_report` 模式）；
- **全模型计量价格·分峰谷（v7.5.17，GUI 专属）**：`_AI_PRICE_TABLE`（百炼目录
  核实价 + DeepSeek 官方峰谷价）+ `_AI_PRICE_FAMILY` 家族参考回退，
  `_ai_price_for()` 最长子串匹配解析模型；`_ai_is_peak(entry)` 仅
  `band=peak_valley`（DeepSeek 官方）区分，谷时=北京时间 00:30–08:30（约半价），
  取代旧 UTC 工作日近似；`_ai_usage_add` 补解析 OpenAI 标准
  `prompt_tokens_details.cached_tokens`（其它平台缓存命中不再被当全价未命中）；
  `_ai_cost_info` 输出币种/价源/峰谷/单价 + CNY/USD 双口径；侧栏「价格」按钮
  打开 `_ai_show_pricing` 全模型价格表 + 本会话计量明细；用量条显示模型/峰谷/价源。
  价格表/AIAgent 位于 `class App` 之后，不进 `build_cli.py` 生成物；
- **去重复载入（v7.5.17）**：`_db_rows` 加 `(COUNT(*),MAX(date))` 签名内存缓存
  （`_ROWS_CACHE`，容量 128，写库后签名失配自动失效，返回副本防调用方就地修改
  污染）；`_ai_brief_series` 60s 缓存；`get_stock_info` 6h、`industry_peers`
  30min 缓存——避免每次分析/拼上下文/工具取数重读全历史与重复全表扫描；
- **本地知识库 RAG（v7.5.17，零新依赖）**：`search_knowledge` 工具
  （`_ai_tool_knowledge`）检索项目文档（ARCHITECTURE/README/PLUGIN_API/AGENTS）
  + `reports/*.md` + `research/*/report.md` + legacy/baseline 报告 + 交易笔记
  （`plugins/_data/trade_notes.json`）。`_rag_sources`/`_rag_chunk`（按标题/段落
  ~700 字切块）/`_rag_build`（sklearn `TfidfVectorizer` char_wb 2-4gram 余弦，
  缺失回退 `_ai_srch_score` 词法；进程内 mtime 增量重建，单文件 >400KB 跳过）/
  `rag_search`（top_k 1-10，相关度降序，返回出处+标题+段落）。工具模式首轮
  提示补充该工具说明；与联网 `search_news` 互补（内部知识 vs 外部资讯）；
- **Fuyao 新数据工具（v7.5.87）**：AI Agent 新增 6 个工具并复用既有数据层：
  `get_market_heatmap`（`fetch_fuyao_heatmap`：全市场/自选、day/5d/20d、
  强弱行业、指定行业 Top 市值/涨跌前列、当前标的行业）、`get_industry_strength`
  （`fetch_industry_strength`：市场广度、强弱行业榜、指定行业曲线/热度/成分）、
  `get_limit_overview`（`fetch_fuyao_limit_overview`：封板率/晋级率/最高连板、
  涨停/炸板/跌停池、近3日连板天梯，pool 可选）、`get_hot_radar`
  （`fetch_fuyao_hot_radar` + `fetch_fuyao_hot_rank_trend`）、
  `get_dragon_tiger`（`fetch_fuyao_dragon_tiger`，全部/机构/游资/单股）、
  `get_watchlist_anomaly`（`fetch_fuyao_watchlist_anomaly`，自选池/指定代码 +
  异动 + 严重异动监控）。`_ai_fy_cached` 做 20~120s 短缓存，`_ai_fy_limit_brief`/
  `_ai_fy_hot_rows`/`_ai_fy_panorama` 复用紧凑格式化；`get_market_overview`
  配置 Key 时附 `fuyao_panorama` 摘要；`AIAgent(on_watchlist=...)` 接入主界面
  自选池回调；未配 Fuyao Key 的接口返回 `available=false` 提示而非报错，模型
  可回退本地口径工具；首轮工具提示补充各工具调用场景。
- **市场简报主线程安全（v6.5.2 热修②）**：`ai_market_brief()` 曾在 GUI 主线程直接构建激进档
  板块轮动闸门（`tier_load_panel` 冷缓存 18~170s + `tier_build_features` ~20s），AI 页点
  【开始分析】即无响应。现拆三层：`ai_market_brief()`（主线程安全）只做轻量指数简报，
  闸门读后台缓存（10 分钟 TTL）；冷缓存返回「后台预热中」并自动派 daemon 线程
  `_ai_market_brief_full()` 预热（打开 AI 页即触发，幂等防重复派线程）；
  `ai_choose_tier`（AI 自动选档）本就在后台线程，改用全量版。
- **多轮缓存**：AI Agent 会话保存在内存（`AIAgent.api_msgs/ui_msgs`；
  `_ai_trim_msgs` 保留首条上下文 + 最近 24 条，追问只追加新问题）；旧 Tk AI 页的
  SQLite `meta` 缓存函数保留但不再由 AI 页使用。
- **AI Agent 侧栏（2026-11-04，嵌入主界面右侧栏）**：主界面右侧栏新增
  「AI Agent」面板（下拉切换；Tk 原生聊天，不再打开独立窗口）。
  **v7.0.4 自适应宽度**：右侧栏不再固定 29% 屏宽，改为构建后测量各面板
  `winfo_reqwidth()`，切页时套用「内容宽 + 22px」（上限屏宽 34%）：1920 下
  预测参考 304 / 盘口 220 / AI Agent 335（原 540）/ 交易记录按内容 529；
  同时收窄自选池与 AI 数据区画布/ETF 列宽，为主图让位。
  `AIAgent` 持有 res/消息/表格/usage/事件队列，侧栏每 300ms 轮询事件
  （status/tool/tool_done/assistant/table/usage）；支持侧栏内切换股票代码
  （`normalize_code` → `run()` → `_loaded` 回调重建/绑定 agent）与切换模型；
  **模型/思考/工具/联网为一次性会话选项**（`AIAgent.set_opts`，不写 ini）；
  `_deepseek_chat_tools` 增加 `usage_sink`、工具事件与 thinking/effort 覆盖；
  `show_table` 生成结构化统计表卡片；输入栏下方显示 token（缓存命中/未命中）、
  输出 token、缓存命中率、预计成本（DeepSeek flash/v4-pro 峰谷价近似）与联网次数。
  **数据区（2026-11-05）**：分析完成自动后台加载当前标的分时 Mini 图；ETF 自动
  加载成分股前 20（与 `get_etf_constituents` 共用持仓/行情缓存）；「数据▾」按钮
  可完全收起/展开（收起后聊天区扩高），数据加载走独立 daemon 线程、切换股票按
  代号丢弃旧结果。**v7.1.2**：数据区标题行新增 ▾/▸ 折叠钮可单独收起
  「分时 / ETF成分」页签栏（信息行保留）；**ETF成分页签按标的是否 ETF 显隐**
  ——个股 `hide` 整栏消失（不再灰色「非ETF」占位、分时页自动选中），ETF 恢复
  可见并自动选中，启动即按当前代码同步。
- **AI画线（v6.5.2；2026-11-04 扩展）**：prompt 追加机器可读画线块（```ai-lines JSON：
  水平价位≤8（buy/sell/stop/support/resistance/target）+ 斜线/趋势线/通道线/射线≤6
  （起止日期价格，`extend` 向右/`"both"` 两端延伸、`dash=false` 实线、按 kind 配色）
  + 文字标注≤6（日期+价位+text，kind=note/buy/sell/warning/target）+ 区间色块≤3
  （起止日期价格，kind=zone/channel/risk/target）；价位须在近60日区间±30%内，
  日期须在已有K线范围）；`parse_ai_lines()` 校验（非法/越界静默丢弃）后存
  `res["ai_lines"]`，主图以 ACCENT/UP/DOWN/C_GOLD/C_PURPLE 绘制水平线/斜线/标注/
  点阵区间（按日期映射当前视野，越界不画）；AI完成（首轮/追问/缓存复用）即解析并
  `_rerender()`，工具栏“AI线”开关显隐，清空对话/新一轮提问/切换股票同步清线；
  当前为完成后即画，token流式未做。
  **v7.4.6 K3.1pro 兼容**：`parse_ai_lines()` 改走 `_ai_find_draw_obj()`——
  任意代码围栏（```ai-lines/```json/无标记）或裸 JSON 均可，支持嵌套对象、
  宽松日期/数字、中英文 kind、`levels/segs/notes/zones` 别名与数组/字典写法；
  系统提示新增画线硬性要求；工具模式新增 **`draw_lines`**（结构化提交画线，
  不再依赖模型输出文本块），无工具时仍回退 ai-lines 文本。
  **AI 读取用户画线**：`_sync_user_lines()` 把 `user_drawings.json` 当前股票的
  直线/方框挂到 `res["user_lines"]`（切股/增删画线同步），首轮上下文附
  方向/涨跌幅/跨度摘要，新增 **`get_user_drawings`** 工具供追问时读取；
  AI 不删除/覆盖用户画线。

### 3.10 荐股权限 / AI 自动选档（v6.1）
- **权限**（存 `stock_gui.ini [picks]`）：行业多选（128 行业）+ 板块勾选（主板/创业板/科创板/**ETF**），空选=不限制；
  作用于 GUI 荐股、三档目标持仓、CLI `--tiers`（`pick_allowed`）；
- **AI 自动选档**：按市场环境简报在**稳定三档内**选一档并给理由，失败/无 Key 回退到配置的**荐股偏好**；
  v6.4.0 起 `test` 实验档不参与自动选档——偏好为 `test` 时直接回退稳健并在荐股页注明；
- **荐股股票池**：`all`/`main`/`etf`/`all_etf` 四选一。

### 3.11 键盘搜索与自动补全（v6.1）
任意位置按键（非输入控件聚焦时）→ 聚焦搜索框并写入字符；候选下拉（代码前缀优先，最多 12 条，含行业）；
清单后台从 `stocks` 表一次加载（不联网）；↑/↓ 选择、Enter/双击分析、Esc 关闭。

### 3.12 预测参数生效与样本去重（v6.1.5 热修⑦，原「已知不一致」已修复）
- 原问题：模块后段遗留 `W_WINDOW, TOPK = 10, 10` 在导入时**覆盖** `_load_predict_cfg()`
  读入的 ini 值 → 设置界面显示 `W=20`、实际跑 `W=10`，「保存并应用」只当次进程生效。
  现该行改为 `W_WINDOW, TOPK = CFG.W_WINDOW, CFG.TOPK`（与 CFG 同步，设置即时且持久）。
- 影响面：L1 形态信号（`_sig_l1_pattern`/`_l1_up_prob_last`）；**不影响三档组合引擎**
  （它只用 `ret20/vol20/β`）。修复后按新口径（W=20）重跑消融/三档选型/每只股导出。
- **样本窗口去重（防重叠）**：单股预测的最终样本挑选间隔由 `W//2` 改为**首选 `W`**
  （窗口互不重叠），不足才逐级放宽（`W//2 → 3 → 1`）；L2 池匹配同股间隔同样改为 `W`。
  此前 W//2 会让相邻样本窗口重叠一半，同一段行情被重复计入融合权重。
- **漏斗一致性**：读取/保存设置时强制 `候选样本数 ≥ 最终样本数`（不足自动抬高并提示）；
  `_pool_match(topk=)` 改为调用时读全局（原定义期默认值在「保存并应用」后会过期）。
- **筹码桶数**：`calc_chips` 默认 `nbin=120→360`（全历史价格区间下可见窗口约 120+ 桶，
  修复右侧筹码柱稀疏；信号引擎 `chip_snapshots/_chip_feats_py` 各用 80/200 桶，不受影响）。

### 3.13 界面主题与样式（v6.1.5 UI 优化）
- **v7.5.64 顶栏画线工具 + 自动线可读性**：
  - **顶栏矢量图标**：`_icon_glyph()` 在 32×32 `tk.Canvas` 上直接绘制
    直线/水平线/方框/撤销/清空/自动/眼睛/铅笔等图形（线、圆弧、多边形；
    首版 24px 笔画 <2px 发虚，改版主笔画 ≥2.2px 并加按下态、形状重画），
    `_icon_button()` 负责悬停高亮、按下反馈、选中底色（`SEL_BG`+`ACCENT`
    描边）与 tooltip；全部随主题色重绘，**不使用 emoji 或位图**（避免缺字
    字体显示方框）。宽屏工具栏 `_build_draw_tools()` 依次为画线铅笔（左键
    直接启用直线工具、右键菜单）、直线/水平线/方框、撤销/清空、自动画线、
    自动线显隐；紧凑模式保留铅笔直达入口，原「撤销画线/清画线/自动画线/
    自动线」文本控件移除。
    **绑定根因修复**：`_draw_menu` 等 5 处调用的 `_mk_menu()` 此前未定义
    （点铅笔直接 AttributeError，已补主题化菜单方法）；且 `_bind_tip` 在
    命令绑定后绑 `<ButtonPress-1>`，因与 `<Button-1>` 同一序列把图标命令
    处理器冲掉——现改为先绑提示、命令以 `add=True` 追加（这才是首版
    「按了没反应」的真根因）。
  - **持久化工具模式（按下即用、连续画线）**：`_arm_draw_tool(kind)` 按下
    即启用（所有 pane 主图十字光标 `_apply_draw_cursor`），左键拖拽落线后
    **不退出**可连续画；再点同一图标经 `_cancel_draw_tool` 退出，Esc 经
    `_global_key` 全局退出（不再只认 `_udraw`），点其他工具直接切换；铅笔
    左键直达直线工具。`_drag_move/_drag_end` 对任意 `_udraw` 类型分发。
    `hline` 在移动/落线时锁定起点价格，最终以 `kind="line"` 且两端同价保存，
    兼容既有 `user_drawings.json` 校验；图表 `Delete` 撤销最后一条（分屏
    pane 同步补绑）。
  - **手动画线标签**：直线端点显示价格标签（靠右端点优先、越界自动换边），
    方框顶部显示 `低~高` 价格区间标签，均带 `PANEL_BG` 深色底框。
  - **分钟图画线（仅加密/期货）**：`_minute_draw_allowed` 放行 crypto/
    futures 分钟视图（A股/港美分钟仍禁）；`_draw_minute_view` 写入
    `_minute_draw_ctx`（窗口起点/全量 stamps/bars/分钟 x 参数），
    `_user_draw_snap_minute` 按 `bw=(w-L-R)/(n-1)` 反算可见序号→全量序号
    并吸 OHLC，锚点存 stamp+全量 `i`；存储按 `代码@周期` 分桶
    （`_user_lines_code`，老日K桶零迁移），`_draw_user_lines` 分钟分支用
    stamp 映射回可见序号；`_minute_draw_ctx` 已入 `PANE_ATTRS`。
    **拖拽中不重绘（v7.5.67）**：`_rerender`/`_minute_done` 在 `_udraw`
    期间只更新数据不整图重绘（加密分钟 10~20s 刷新必冲掉预览，
    即「5 分画线画不出来」根因），落线后恢复；分钟吸附价格精度
    按量级自适应（2~6 位，标签同步）、bw<4px 时 x 自由跟随（序号
    仍取最近根）。`_user_drawings_save` 覆盖前留 `.bak`。
  - **自动线长周期两段式**：`auto_draw_lines` 默认取 400 根（上限 600，
    不再随视野缩到 120）；后台 rounds=1 快速预览先缓存上图，rounds=3
    精修完成经 `_rerender` 整层擦除重绘；`_auto_gen` 丢弃过期回调，
    切股时结果仍写会话缓存。
  - **箱体含纳率 + 历史疏密（v7.5.64 末补）**：`auto_lines._detect_zones`
    方法 1 不再硬编码 60 根跨度——要求最长后缀段含纳率 ≥85%（长 ≥20）
    且上下边各触及 ≥2 次，a_idx 收缩到合格段起点（歌尔股份旧假箱体
    60 根仅 8% 在框内，现无合格箱体则不画；方法 2 窗口箱体由构造
    保证含纳 100%）；`_draw_auto_lines` 最近 45 根之外只画箱体与
    跨度 ≥40 根的大趋势线（通道须整段在近端、幽灵线/短趋势/旧标注
    须触及近端），图例按过滤后实际绘制内容生成。
  - **自动线可读性**：`_draw_auto_lines()` 改为语义分色——支撑=跌色
    （`DOWN`）、压力=涨色（`UP`）、趋势=金（`C_GOLD`）、通道=紫
    （`C_PURPLE`）、区间=蓝（`C_BLUE`）、破位提示=金；按现价找最近
    支撑/压力加粗，其余细虚线；左上角「自动线」图例先占位；`_label()`
    统一深色底框+同色描边并做碰撞避让（换边/上下错位）；注释/破位标签
    优先于趋势标签并带虚线引线；趋势标签移到线段中部；区间只用淡点阵填充。
- **v7.5.65 量图均量线**：`_draw_vol` 的「5日均量」由全窗恒定的水平
  虚线改为逐根后向 MA5 移动平均折线（橙色实线，窗口含 None 时断段），
  标签仍标注最新 MA5 值；纯显示层，量比/信号口径不变。
- **v7.5.30 排版重构（默认极简 + 右键菜单 + 设置内嵌）**：
  - 默认 `show_chips=False`、`show_boll=False`、`ma_on` 仅 5/20/60；
  - 五大指数嵌入左侧「今日行业」LabelFrame 顶部（`idx_labels` 契约
    (价格,涨跌) 不变，刷新走 `_run_rt`）；图表区不再有指数行；
  - **设置内嵌**：`_EmbedWin(tk.Frame)` 适配器（title/geometry/transient
    等空操作，destroy=移除面板+切回预测参考），`open_settings` 非小屏
    时构建进右侧栏「设置」面板（懒创建，重开=切页），`_rt_fit_width`
    对设置页加宽至 max(560, min(900, 62%屏宽))；
  - **右键菜单**：`_ind_context_menu`（cv_ind/cv_vol 右键，日K 13 指标/
    分时 6 指标 radiobutton）、`_main_context_menu`（主图右键**单击**，
    `_user_draw_end` 位移 <3px 判定；MA/BOLL/筹码峰/折叠副图
    checkbutton）；工具栏相应下拉/打钩全部移除，滚轮缩放调根数。
- **v7.5.29 面板长宽可调可折叠 / 分时指标 / 实时通道 / 网格背景**：
  - **分隔条（sash）**：图表区 grid 改 5 行（0主图/1分隔条/2量/3分隔条/
    4指标），`_make_sash/_sash_press/_sash_drag/_sash_collapse`——拖拽
    1:1 调高（`_row_hw`：minsize+weight+画布 `configure(height=)` 三同步；
    纯 weight 只分配剩余空间拖不动，画布请求高不缩则 minsize 缩不下去），
    双击折叠/恢复相邻副图；自选池/右侧栏横向分隔条调宽（双击折叠自选池，
    `pack(before=sash)` 恢复原位）；尺寸持久化 `[ui] panel_h/wf_width/
    rt_width`；手动调宽后 `_rt_width_manual` 跳过自动适配；`_apply_fold`
    兼容新行布局（折叠时 1~4 行 minsize/weight 全零）。
  - **分时指标**：`minute_ind` 下拉（MACD/KDJ/RSI/ADX/CCI/WR），分时副图
    上区按所选绘制（bars0/prices0 完整窗口计算再切片；RSI/WR 定域+参考线），
    量比保留下区；标题/读数随选择切换。
  - **实时通道**：`_RT_EX`（2 worker 专用池）+ `_run_rt`——行情 tick/
    分时/盘口不再与批量任务共用 `_BG_EX`（原 2 worker 被启动期代码表/
    板块慢重试占满 → 加密 1 分K刷新排队几十秒，图表「不会动」）；
    `_BG_EX` 提至 4。加密 1 分默认 240 根视野（720 根每根 1px 变动不可见）；
    `fetch_minute_lines` 源全挂降级缓存标 `stale=True`，`_minute_status`
    警示「数据源失败·显示上次缓存」。
  - **网格背景**：主图/量图/全部指标副图日期刻度处加纵向 GRID_C 虚线，
    与横向网格成 行情图表式网格。
  - **sm703 路由**：`_ai_route_for_model` 裸模型ID经 `_AI_PROV_CACHE`
    唯一命中非活动接口时自动路由（sm703:latest → 本地 Ollama）；AI 侧栏
    构建时后台 `fetch_all_provider_models` 填充下拉与路由缓存。
    **v7.5.66 冷缓存修复 + 自带模型**：缓存为空时路由同步补拉模型
    列表（8s 上限）再判定，避免裸名 sm703 在列表拉完前被发往主接口；
    `_ai_thinking_params` 按路由目标 base_url 门控（本地接口不带
    DeepSeek 专属字段）；响应双读 reasoning/reasoning_content。
    权重自带于仓库内 `models/sm703/*.gguf`（gitignored，GitHub 单
    文件 100MB 上限），`tools/setup_sm703.py` + `tools/Modelfile.sm703`
    一键 `ollama create sm703` 导入验证。
    **对冲知识库 + 提示词（v7.5.67）**：`knowledge/18_hedging.md`
    改写自 Hull 教材/论文与中信套保专题（基差、h\*=ρσS/σF、交叉
    对冲、四原则、股指/期权实务），RAG 同义扩展加对冲/套保/期权/
    配对；`AI_HEDGE_HINT` 注入系统提示：持仓风险/下跌保护/相关
    其他股问题时顺带提醒对冲工具（股指按 β 定手数、保护性认沽、
    板块配对看 ρ/R²）与基差/展期代价。
- **图片 RAG（v7.5.69）**：`knowledge/images/` 存自带画线指导 PDF
  提取的 16 张标准形态示意图 + `index.json`（形态名/关键词/判读
  要点）；`_pattern_image_search` 按问题检索（标题/关键词加权 +
  词法，<1.0 弱命中不进附件）；AI 侧栏带图时命中参考图随当前
  K 线图以多图消息发给多模态模型（`_deepseek_chat_tools` 的
  `image_png` 扩为多图列表，旧单 bytes 调用兼容），另有
  `search_pattern_images` 文本工具与系统提示【形态参考图】段。
- **标签页关闭修复（v7.5.72）**：分隔条 sash 建在首 pane 帧内，
  关该标签页会连带销毁 sash 使 `_layout_panes` 在 grid 处中断、
  标签条不重建（关不掉）。`_ensure_sashes` 存活自检+在当前 pane 的
  grid 内层帧重建，`_apply_fold` 同步守卫；`_close_tab` 先换活动
  pane 属性再布局（已销毁 cv_main 不再被 _row_hw 引用），关活动页
  之前页时 tab_idx 跟随左移。工具轮画线重试同步放宽触发面（问题
  含画线/形态关键词）并附真实价格区间防编造价位被量程过滤。
- **看图模型回退 + 本地放开（v7.5.70）**：`_model_supports_vision`
  判定主模型原生视觉（DeepSeek 官方/文本模型为否，gpt-4o/claude/
  gemini/qwen-vl 等为是）；无视觉时 `_vision_describe_images` 调
  本地微型视觉模型（ini `[ai] vision_model` 默认 qwen2.5vl:3b，
  经 Ollama 提供者或 localhost 直连）把 K 线图+形态参考图读成
  中文结论注入 msgs[1]，图片不直发文本模型，失败回退纯文本并状态
  提示。路由到 localhost 的请求自动 max_tokens=8192 且温度≤0.2
  （sm703 长 reasoning 不被默认上限截断）；Modelfile num_ctx
  2048→8192。带图工具轮未调 draw_lines 时自动补一轮强制画线。
- **v7.5.28 行情图表式交互与全市场盘口**：
  - **手势**：日K滚轮缩放改**光标锚定**（`_on_wheel` 按鼠标下K线绝对索引
    反算 `view_pan`，缩放时该K线保持原位）；键盘 ←/→ 平移 ±5、↑/↓/+/-
    缩放 ±10、Home 回最新（`_key_pan/_key_zoom`，点击图表 `focus_set`）；
    既有 Shift+滚轮平移/左键拖拽/双击复位保留。
  - **表格**：自选池 Treeview 改 `show="tree headings"` 多列
    （#0=★代码 | 名称 | 现价 | 涨跌%，红涨绿跌）；右侧栏新增「数据表格」
    面板（`_build_data_table_panel/_refresh_data_table`：当前视野
    OHLCV+涨跌%，最新在前，150 行上限，`_rerender` 同步 + `<Map>` 触发
    填表防 pack→mapped 竞态，不可见时跳过刷新）。
  - **全市场盘口**：`fetch_order_book` 按市场分发——cn 腾讯→新浪（原链）；
    crypto `_order_book_crypto`（币安 vision depth 五档 + 24hr ticker 补
    开高低/昨收，OKX books 兜底）；futures `_order_book_fut`（新浪 nf_
    尾部 (价,量) 对按 买价<最新<卖价 分类，最多各5档；中金所布局不同无档）；
    hk/us `_order_book_tencent_market`（腾讯同布局五档位，零量假档过滤，
    休市/无档如实提示）。涨跌停池仍 cn-only（A股特有机制）。
  - **normalize_code 修复**：市场模式包裹（crypto/us）不再吞 sh/sz/bj
    显式前缀（crypto 模式下 sh601398 曾被包成 cryptosh601398 走错市场）。
  - **插件×4**（右侧栏下拉，见 PLUGIN_API.md）：模拟交易/价格提醒/
    仓位计算/市场时钟；数据存 `plugins/_data/*.json`。
  - **AI 多接口列表**：ini `[ai_providers] list`（JSON，首次自动迁移
    [deepseek]+[ollama]）；设置「接口列表…」管理窗（增删改/设为当前/
    测试）；`fetch_all_provider_models` 并行聚合全部启用接口 /models
    （10min 缓存），下拉显示「接口名/模型ID」；`_ai_route_for_model`
    中心化路由（`_deepseek_chat/_deepseek_chat_tools` 内部解析，调用方
    零改动；模型ID自带 `/` 不误判）；显式路由不自动切 Ollama 备选。
- **三主题**：`THEMES`（dark/light/contrast），`apply_theme()` 把主题键重写到模块级常量；
  v6.1.5 新增 `BORDER/HOVER_BG/SEL_BG/ACCENT/LOG_BG`，ttk / 列表 / 选中 / 日志统一取色。
- **ttk 样式**：`App._style_ttk()`（clam）统一按钮/输入框/下拉/滚动条/标签页/分隔线/
  复选单选的 padding、边框、hover/focus 色；主操作按钮用加粗 `Tool.TButton`。
  主题切换经 `_rebuild_ui()`：重建控件 → `_style_ttk()` → `root.configure(bg=DARK_BG)`，
  三主题（含高对比）配色一致；原生 `tk.Text/Listbox/Label` 全部改为主题常量。
- **窗口**：`App._center_win()` 统一居中（工具/设置/每日荐股/样本/报告/五大指数），
  尺寸按屏幕自适应；工具窗曲线画布加主题色边框、结果区统一内边距与选中色。
- **网页仪表盘**：`v61_dashboard.py` 的 `dashboard.html` 新增明/暗主题切换（右上角按钮，
  localStorage 记忆；Canvas 配色由 `readTheme()` 从 CSS 变量读取，切换后按当前页重绘）。
- **图表轴标签让位（v6.1.5 热修⑤）**：主图 `_draw_main` 按 `_text_px`（Tk 字体实测宽度）
  计算价格轴标签所需左边距，经 `_geom(lpad=)` 扩大 `L`，副图（量/指标）复用同一
  `self._axis_lpad` 保证三面板 x 对齐；修复字体缩放（HiDPI）下 5 位数刻度首字符被画出
  画布（40.28→0.28）；筹码「支/压」标签与十字光标价格标签同样按实测宽度收回画布内。
- **设置页排版（v6.1.5 热修⑦/⑨）**：预测参数 12 行占 `grid` 9~20，而按钮行原先也在 row=20 →
  「最大拉取样本量」与「保存并应用」重叠（入口被按钮盖住）；⑦ 移到 row=30，并加
  grid 单元占用自检（同 master 下同 cell 多控件即报错）；⑨ 按钮栏移出滚动内容，
  `pack(side="bottom")` **固定窗口底部**；滚轮事件**递归绑定到全部子控件**
  （Tk 滚轮只发给指针下控件、不冒泡到画布，之前参数区滚不动）。
- **折叠副图（v6.1.5 热修⑤/⑥）**：工具条「折叠副图」勾选后 `grid_remove` 成交量/指标画布，
  并把两行 `grid_rowconfigure(weight=0)`（只 remove 会留按权重占高的空行、露出浅灰底），
  纵向空间全给主图（紧凑小屏/主图预估<380px 默认折叠，类同花顺）；`_geom` 改用
  `winfo_height()` 实际高度（折叠/网格拉伸后 `cv["height"]` 不再是真实高度）；
  窗口缩到主图 <320px 自动折叠（手动切换过则不再干预）。
- **数据工具页（v6.1.5 热修⑥）**：工具窗第三页（未分析股票也可开）——清洗/复权迁移
  （`data_clean.py`）与全库回填（`backfill_full.py`）参数表单 + 后台子进程 + 实时日志 +
  停止；回填新增 `--min-bars/--fresh-days/--bar-count` CLI 参数；「每只股回测导出 Excel」
  调用 `backtests/stock_backtest_export.py`（详见 4.1）；
  **日志回流不卡主界面（v6.5.7）**：`_ext_poll` 每轮最多抽 400 行/占用 ≤30ms，
  积压 1ms 续批、空闲 150ms 轮询，`_ext_log_many` 单次 insert 且控件只留末尾
  约 4000 行；重开工具页时保留运行中子进程句柄与队列并自动续轮询；
  **全量策略消融（v6.5.5/v6.5.6；v7.0.2 加载提速）**：`load_stocks()` 改为按
  `code` 逐只取最近 1000 根（`idx_bars_code`），避免一次性拉 2000 万行导致
  长时间卡在「加载全缓存对象」；实测加载 49s、10559 个对象全量约 111 分钟。表单（并发 0=自动/限制只数 0=全部）启动
  `backtests/backtest_strategy_ablation.py` 全市场逐只消融，勾选「跑完刷新 GUI
  策略缓存」串联 `backtests/tier_picks_from_ablation.py`（bash `&&` 链 + 独立进程组，
  【停止】按进程组 kill 避免孤儿写库）；**进度查询**：脚本每 ≤2s 原子写
  `research/ablation_progress.json`（pid/阶段/done/total/有效/跳过/ETA），
  GUI「进度查询」按钮 + 窗口存活期每 3s 自动刷新，`progress.py` ④ 同源展示
  （进程消失未标完成显示「已中断」）；同页「**更新K线源**」子进程运行
  `stock_firstaid.py` 体检+自救（实测可用域写回 ini `[data] kline_url`，重启生效）；
  产物 `research/ablation_v*/` + 根目录 `strategy_ablation_*.json` 最新副本，
  刷新后逐股「策略消融/推荐」读表秒开。
- **基本面信息页（v6.2.1）**：工具窗「基本面」页签（小屏工具菜单「基本面信息」独立窗口，
  未分析股票也可用）——`fetch_f10_metrics` 抓东财 F10 主要指标（`datacenter.eastmoney.com`
  `RPT_F10_FINANCE_MAINFINADATA`，报告期倒序最多 12 期，双 host 容灾 +
  `em_f10` 熔断 + `_DOMESTIC_SUFFIX` 直连优先，6h 缓存 `_F10_CACHE`），
  13 列表格（营收/净利及同比、扣非同比、EPS、ROE、毛利率/净利率、负债率…）+
  `fundamentals_summary` 本地规则分析（成长性同比序列/增收不增利/扣非背离、ROE 分级、
  每股现金流÷EPS、负债率（金融地产不评）、评分制综合结论，不联网不调 AI）；
  代码框回车/按钮线程抓取，已有代码进页自动抓取。
- **指标线颜色 / 粗细自定义（v6.1.10）**：设置→指标线分段——
  线粗度 Spinbox `1~3`（默认 1，比旧版 `width=2` 细一档）+ MA5/10/20/30/60
  与 BOLL 上/中/下轨共 8 个色块按钮（`tkinter.colorchooser.askcolor`）+ 「恢复默认」；
  模块级助手 `ma_color(nn)` / `boll_color(key)` / `ind_w()`；`apply_theme`
  新增 `ma_colors / boll_colors` 覆盖参数；`IND_LINE_W` / `IND_BOLL_COLORS`
  两个模块级常量；ini `[ui]` 段加 `ma_colors / boll_colors / ind_w` 三键，
  启动加载；BOLL 改独立 `show_boll` 打勾（与 MA 同位），不再占用副图——
  副图 combobox 改为 `["MACD", "KDJ", "RSI", "ADX", "量比"]`（新增量比
  `__draw_VOL_ratio`：近5/前15 量比 + 0.8/1.0/1.2 三道阈值 + `vol_regime` 标题尾标）。
  **v7.5.25 扩至 13 种**：新增 CCI/WR/BIAS/OBV/MFI/ROC/PSY/ATR——算法复用
  策略工坊 `_st_ind_*`（CCI/WR/MFI/ATR 周期14、BIAS 6、ROC/PSY 12），
  `analyze.res["ind"]` 增 8 条序列并切片入 view；通用绘制 `_draw_ext_ind`
  + 类配置表 `_EXT_IND`（参考线/值域锚点/格式/状态函数，颜色存常量名
  绘制时 `globals()` 解析跟随主题）。**图例分段着色 `_ind_legend`**：
  旧版单条 `create_text` 固定 TITLE_TXT（多空不变色、ADX 色名「绿-DI/蓝ADX」
  与实际线色不符），现数值段用对应线色、状态段随多空 UP/DOWN 变色
  （MACD 多头/空头、KDJ 超买/超卖/多头/空头、RSI 超买/超卖/中性、
  ADX 强趋势·多头占优 等）；十字光标读数改按指标显式分发（修复旧 else
  兜底把 ADX/新指标读数错显示成 RSI），主图轴左距 `_axis_lpad` 对新指标
  轴标签（OBV 亿级）同样预留。
- **设置分区导航（v6.3.2）**：设置窗口改 **PyCharm 式左分区 + 右内容页**——
  左侧 `ttk.Treeview`（`SettingsNav.Treeview` 无表头、行高 30）分区
  「外观 / 预测参数 / 指标参数 / 荐股 / AI 接口 / 关于」，右侧单 Canvas 内
  六个 `ttk.Frame` 同 cell `grid_remove` 切页；窗口高宽随当前页自适应
  （上限 `vrootheight×0.88`），底部按钮栏固定；滚轮仍递归绑定全部子控件。
  「关于」页作者信息按用户要求移到最下方（版本 → 免责声明 → 作者/邮箱/QQ）。
- **指标参数可调（v6.3.2）**：`CFG` 新增 13 个指标参数（MACD 快/慢/信号、
  KDJ N/M1/M2、RSI 短/长、BOLL 周期/倍数、ADX 周期/平滑/趋势阈值），
  ini `[inds]` 持久化（`_load_ind_cfg` + `set_ind_param` 范围钳制，
  `IND_RANGES`/`IND_DEFAULTS` 单一事实源；MACD 自动保证慢线>快线）；
  `calc_macd/calc_kdj/calc_rsi/calc_boll/calc_adx` 参数缺省改读 `CFG`
  （`calc_adx` 新增 `smooth` 参数分离 DX 平均/ADX 平滑周期，默认= `ADX_N`），
  分析页/买卖点打分/消融/逐股回测/研究脚本共用；图表与右栏标签
  （`RSI{短}/{长}`、`BOLL({N},{K})`、`ADX/DMI({N})`、`ADX≥{阈值}`）
  随参数动态显示；默认值与原硬编码一致，未改动任何历史结果。
- **非模态工具窗（v6.5.2 热修① / v6.5.8）**：工具/基本面/策略消融推荐/全部组合四窗拆除
  `grab_set`，与主窗口可同时操作（此前工具窗一开主窗口即锁死）；
  各窗以实例属性持有（`_tools_win`/`_fund_win`/`_strat_pop_win`/`_allstrat_win`），
  打开前先销毁旧实例防堆叠；**v6.5.8 起工具窗去掉 `transient`**——多数窗口管理器
  不给 transient 子窗最小化按钮，现为独立顶层窗（可最小化、任务栏独立、可切回主界面），
  其余三窗保持 transient 置顶与居中/聚焦。

- **K线手动画线（v7.4.4）**：仅日K主图生效（分时 `minute_mode` 禁用）。
  事件：`cv_main` 绑定 `<ButtonPress-3>/<B3-Motion>/<ButtonRelease-3>` 画直线；
  `<ButtonPress-1>` 在 `event.state & 0x4`（Ctrl）时改画方框，否则仍走原平移逻辑。
  `_user_draw_snap()`：X 吸附最近 K 线中心，Y 优先吸附该 K 线 OHLC（10px，
  紧凑屏 12px），否则取两位小数；第二点与起点 Y 差 ≤5px 时强制同价（水平线），
  同一根 K 时强制同 X（垂直线）。端点以 `{date, price}` 锚定存
  `user_drawings.json`（`USER_LINES_PATH`，按 `full_code` 分组、单股上限
  200 条、原子写、git 忽略）；`_draw_user_lines()` 用 `disp_rows` 日期→当前
  视野序号映射，经 Liang-Barsky 裁剪后以 `DRAW_C`（随主题）绘制，线端带小圆点、
  方框用 `gray12` 点阵填充。拖动时虚线预览 + 实时价格标签，Esc/`_rerender()`/
  切股取消；主工具栏「撤销画线 / 清画线」，工具窗口顶部「常用操作」栏收容
  **每日荐股 / 复制报告 / 导出报告 / 样本明细 / 更新缓存** 五项（主工具栏精简；
  紧凑模式仍走 `_tools_menu`）。平移缩放重启后锚点不变。

- **画线指导侧栏（v7.4.5）**：右侧栏注册 `_rt_panels["画线指导"]`，下拉自动出现；
  `_build_drawing_guide_panel()` 创建只读 `Text` + 滚动条，`_fill_drawing_guide()`
  把模块底部内嵌的 `DRAWING_GUIDE_TEXT`（桌面《金融市场技术分析.pdf》31 页的
  pdftotext 文字整理版，按缩进/短标题映射 h1/h2/h3/b1~b4 标签；CLI 不抽取）
  分层渲染；`_find_drawing_guide_pdf()` 依次查找桌面目录/
  程序目录同名 PDF，找到时面板右上角显示「打开原版PDF」（`webbrowser` 打开
  `file://`），便于查看原稿图表；找不到 PDF 仅隐藏按钮，文字版仍可用。

- **分时视图（2026-11-05；v7.0.5 价格线白色；v7.5.4 周期可选）**：分时主图价格线（`TPRED_C`，
  暗色纯白/亮色黑，与黄色虚线 VWAP 区分）/VWAP/昨收基准 + 右侧涨跌幅轴；
  `cv_vol` 分钟量；`cv_ind` 自动切换为分时 MACD（DIF/DEA/柱）+ 累计量比
  （5 日均量 × 已交易分钟/240，阈值 0.8/1.0/1.2）；`_minute_motion` 同步
  三图垂直光标 + 悬停图水平光标，读数含时间/价/涨幅/均价/分钟量/量比/MACD；
  A股时间刻度 09:30/10:30/13:00/14:00/15:00；不跟随日线指标下拉。
  **周期与缩放（v7.5.4 / v7.5.5）**：主工具栏周期下拉可选
  日K/分时/1分/5分/15分/30分/60分（「分时」与K周期同级，不再是独立勾选
  叠加层；原数字周期改名「根数」，日K时控制显示根数、分时/分钟K时控制
  可视窗口根数）；分时 `_minute_window()` 支持滚轮缩放、
  Shift+滚轮平移、左键拖拽平移、双击回到最新，MACD/量比在完整窗口计算后
  再切片，缩放不重复联网；
  `fetch_minute_lines(full, interval)` 加密优先 Kraken 公共 OHLC（跨日滚动
  最近 720 根，OHLCV 连续；失败回落 Yahoo），港美期走 Yahoo 原生 interval，
  A股取腾讯 1 分钟（失败由东财分时 `_fetch_minute_em` 接管），由
  `_aggregate_cn_minute` 按 09:30~11:30 / 13:00~15:00 聚合 OHLC；1分及以上 `_draw_minute_view` 画蜡烛K + VWAP，
  `minute_cache` 以 `code[@interval]` 分周期落库（旧 `code` 键兼容 1 分钟）；
  加密多日横轴按日期标注、主图按窗口高低点缩放，Kraken 分钟量与
  `avg5_vol` 同量纲算量比；分时刷新按周期自适应（1m 10s / 5m 20s /
  15m 30s / 30m/60m 60s），`fetch_minute_lines(ttl=)` 控制内存 TTL；
  信号胜率窗验证集底色改为纯色（原 gray12 点纹）。
  **盘口/集合竞价（v7.0.2）**：右侧栏新增「盘口」面板，`fetch_order_book()`
  走腾讯五档（`qt.gtimg.cn` 字段 9~28）+ 新浪兜底，3s 缓存；按行情时间判定
  集合竞价/竞价撮合/连续竞价/收盘竞价，显示竞价参考价、匹配量、今开、买卖
  五档与委比；切到分时视图时 `_toggle_minute()` 自动把右侧栏切到「盘口」并
  开始刷新，切股时同步重拉；指数无五档时给出提示。
  **涨跌停股（v7.3.3）**：盘口五档下方新增「涨跌停」区，`fetch_limit_stocks()`
  主源东财涨停/跌停池（`push2ex`，返回总家数/连板数），失败回退
  `clist` 涨跌幅排序 + `_limit_pct()` 板块/ST 涨停价精确过滤；60s 缓存，
  仅「盘口」面板可见时由 `_ob_tick` 触发拉取，失败回退上一轮并标「缓存」；
  列表显示总家数 + 前 30 只，固定高度 + 滚动条，支持 Linux 滚轮
  （Button-4/5）与 MouseWheel 翻动，60s 刷新保留滚动位置；股票名称带
  `zt:<full>` tag，点击回调 `_zt_open_stock()` → `run()` 一键分析。
  **v7.3.4 布局/跟随**：五档 Text 固定 20 行完整显示，涨跌停区占剩余高度；
  分析完成时若「盘口」可见，`_loaded()` 调 `_refresh_order_book()` 跟随新股票
  （原仅分时模式切股刷新）。

### 3.14 18 策略共振综合荐股（v6.1.6）
- **来源**：移植 `chaodi_strategies/et_engine`（通达信口径）进 `stock_gui.py` 算法区，
  自包含单文件（`build_cli.py` 自动并入 CLI），命名前缀 `chd_`/`CHD_`；
- **指标/信号**：TDX 语义 EMA/递推、BOLL(ddof=1)、Wilder RSI14、5/20/60 日动量、
  20 日年化波动、成交额≈量×100×价、涨停价 `round(prev×(1+limit_pct),2)` 与连板、
  60 日新高低、MA/MACD/MA20 突破信号；未用指标（KDJ/ATR/DMI 等）不移植；
- **数据口径**：hfq×adjust.k 乘法前复权；688/689 成交量「股→手」折算；
  换手率优先 `et_shares` 总股本（缺失退回 成交额/总市值）；北交所不入池；
  最后K线晚于市场最新日 3 天以上（停牌/退市边缘）跳过；
- **逐策略基础过滤**：默认价 3~300 / 市值≥10亿 / 成交额≥2000万 / 剔除 ST·退市 /
  次新 30 日；趋势突破更严（价 5~200 / 市值≥20亿 / 成交额≥1亿 / 次新 60 日）；
  套用 `pick_allowed` 权限与 `tier_universe_mask` 同口径股票池（all/main/etf/all_etf）；
- **A/H溢价候选（v7.5.71）**：`_sig_ah_premium`（`ALGO_LABEL`「A/H溢价均值回归」）
  进入 GUI 消融池、信号胜率（`strategy_signals_full`）、主分析分发与
  研究脚本 gens；配对由 stocks 表名称归一（去括号/尾缀/「中国」前缀/
  行业词）唯一匹配并优先标准港股代码（库内 hk0xxxx 与 hk8xxxx 同名
  双份），现 105 对；溢价=A收盘(CNY)/汇率(ini [predict] hkd_cny 默认
  0.92)/H收盘−1，近120观测 z 越 ±1σ 入场（港股低溢价买入、高溢价
  卖出，A股镜像）；无配对股票恒空信号自动落选，quant 消融无此候选
  （LABEL_TO_ALGO 已映射仅防混淆，实际本地计算）。
- **打分合成**：每个策略候选池内 `score=100×Σw×(x-min)/(max-min)`（单候选 0.5，
  与 chaodi 服务端一致），再合成 `综合分 = 命中策略数×100 + 命中策略均分`；
  `chd_comprehensive_picks()` 返回 `signal_date/scanned/pool/by_strategy/picks/elapsed`，
  GUI `_picks_fill_chd` 渲染（共振数/均分/命中策略，双击分析）；
- **对拍与耗时**：500 只随机样本 × 18 策略与 chaodi 引擎命中集合逐策略一致；
  全A约 35s（主板约 58s），纯本地缓存不联网；旧 `daily_picks` 仅留
  `backtests/backtest_picks.py` 使用，GUI 不再调用。

### 3.15 异动·全市场相似历史（v6.3.0，激进/均衡专属）
- **定位**：单股决策层 + 可回测信号源。个股「超出自身历史波动范围」时，
  用全市场历史异动样本类比出买卖方向；风险档为「保守」时不自动叠加，
  ini `[predict] analog_override=0` 可关，默认开启。信号生成器
  `_sig_analog` 已进入消融候选池（GUI `run_ablation`、研究脚本 `gens`）、
  `strategy_signals_full`（信号胜率工具/逐股导出）与单股 `bt_stats`，
  可被三档选型选中成为正式策略。
- **触发（`analog_scan`，因果分位）**：近 `CFG.ANALOG_LOOKBACK`（20）个交易日内
  出现「单日|涨跌| ≥ max(自身历史 99.5 分位, 5%)」或「5日累计|涨跌| ≥
  max(自身历史 99.5 分位, 10%)」即视为异动状态；分位只用事件日以前数据
  （最少 `ANALOG_MIN_HIST=120` 根），事件日取窗口内最近一次。
- **事件表（`_analog_events`，进程内缓存 + 锁）**：由 `tier_load_panel` 全A日K
  面板筛出 A 股（sh60/sh68/sz00/sz30，剔除 ETF），每股按全期 99.5 分位同口径
  取事件（全库约 7 万例）；事件特征 = 20 日对数收益 z-normalize 形态（
  `ANALOG_SHAPE_W`）、量比、换手率（`et_shares` 总股本，缺失记 NaN）、简单
  RSI14、20 日收益波动、事件 r5。构建首次数秒（面板加载 13s 已另缓存）。
- **匹配与统计（`analog_scan`）**：目标事件与候选事件距离 =
  形态 + 3×事件后路径（目标实际 k 日轨迹与候选同段轨迹平均绝对差）+ 0.8×量比
  对数差 + 0.8×换手对数差 + 1.5×RSI差/100 + 4×波动差 + 1.5×r5差；取最近
  `ANALOG_TOPK=50` 例（要求事件后第 k 日 +5 日前瞻可得、非自身），统计
  次日/3日/5日均值与次日上行概率、次日封板率（按板块涨跌停口径）。
- **改判规则**：样本数 ≥ `ANALOG_MIN_SAMPLES=12` 且「次日上行≥55% 且 1/3 日均
  收正」→ BUY；「≤45% 且 1/3 日均收负」→ SELL；方向明确则撤掉近 3 根反向
  信号并在最新 bar 标注，`band_algo` 改为「异动·全市场相似」；否则维持原
  策略。激进档 + BUY + 封板率 ≥ `ANALOG_LIMIT_P=0.30` 时附打板提示与涨停价
  （`_limit_pct`），信号文案带「打板」。
- **回测口径（`_sig_analog`）**：对每个异动事件日 e，在状态窗口
  `[e, e+ANALOG_LOOKBACK)` 内按 `ANALOG_SIG_STEP=2` 日全局逐日推进（重叠窗口
  不重复、时间有序），用 `_analog_match` 同口径评估，仅方向变化时产出
  BUY/SELL；候选前瞻以目标当日面板索引 `ti` 限制（`ej+k+5<=ti`），事件表
  分位为因果块状（见下），历史回放无未来函数。既可并入 `analyze` 的信号流
  （图表 + `bt_stats`），也作为独立算法进消融/选型（`ALGO_LABEL["analog"]`，
  候选池 13 算法 × 3 档 + 多维评分 = 42）。
- **因果事件表**：`tier_load_panel` 全A面板 → `_analog_flag_panel` 按列分块
  （每 `ANALOG_PCT_STEP=20` 列用此前历史算 99.5 分位，块内沿用）跨股
  向量化出异动 mask（只保留 mask，不落 th1/th5 全局面板）（全库约 8.6 万例，
  构建约 24s：面板 19s + 特征抽取），再逐股抽事件特征（形态/量比/RSI/波动
  按需现算、事件表不存 V/codes）；`_analog_events` 进程内缓存 + 锁。
  目标股触发改用 `_analog_triggers` 精确逐日因果分位（只看事件日以前），
  比候选块的近似更严格。
- **内存回归修复（v6.3.0）**：`tier_load_panel` 由 `fetchall()`（全库 800 万行
  一次性构造 Python 元组，单进程峰值 3.6GB，消融多 worker 各自建表触发 OOM）
  改**游标流式 + SQL 前缀过滤**，逐元素输出一致，单进程建事件表峰值
  3.6GB → **505MB**（`/usr/bin/time` 实测）。
- **全量首跑结论（v6.3.0，2026-10-04）**：全市场消融 7236 对象/7183 有效、
  5123s（6 worker），analog 入选 保守 98 / 稳健 132（1.84%）/ 激进 91（1.27%）；
  候选描述性统计（5968 只、17813 候选）：IC1 中位 +0.058（56.0% 正）、IC5 中位
  +0.041（53.5% 正），优于 LGBM（IC5 -0.005）/L2（-0.000）、低于筹码峰
  （+0.077）；逐股导出 321 行/156 只（入选偏差样本）。三档选型与 GUI 策略
  缓存同步刷新，`dashboard.html` 重建。
- **展示**：报告「异动·全市场相似历史」专区（触发日/分位/相似样本统计/
  前 5 参考案例/结论）、右侧栏结论行、K线主图买卖点；`analyze` 返回
  `res["analog"]`；历史信号并入 `signals` 后由 `backtest_signals` 统计
  （报告「回测统计」与信号胜率工具均含异动信号）。
- **显示需求（v6.3.0 同步）**：报告标题 `名称 (代码) [行业]`（行业优先
  `fetch_sector_context` 的东财 f127，其次 `stocks.industry`），现价后
  `换手 x.xx%`；顶栏信息行同步；`_fetch_quote_tencent` 解析 f38/f39/f46
  供快照携带换手率/动态PE/PB（新浪/东财兜底无该字段，退回 `stocks` 快照）。

### 3.16 外部策略导入：股票策略工坊（v6.6.0）
- **目标**：把 `stock_strategy_studio` 的「自定义策略」JSON 作为单股买卖点
  的一等信号源；启用后**不参与消融、不使用风险偏好**，风险控制改为显式参数。
- **目录与持久化**：工坊目录 `STUDIO_HOME` 默认位于桌面目录 `stock_strategy_studio`
  （`STOCK_STUDIO_DIR` 可覆盖），导入源 `strategies/custom/*.json`；导入时复制到
  仓库 `studio_strategies/<slug>.json`（`studio_import_files` 原子写，同 slug 覆盖）。
  启用项与交易参数存 ini `[studio]`：`active` / `stop_loss_pct` /
  `take_profit_pct` / `max_hold_days`，`_load_studio_cfg()` 启动时钳制读取。
  列表读取失败只记日志跳过，不影响内置策略。
- **规则引擎（`_st_*` / `studio_signals`）**：纯标准库移植工坊
  `core/indicator_catalog.py` 的 **42 个指标**（价格/趋势/动量/波动/量能/通道）、
  `AND/OR`、`gt/ge/lt/le/cross_above/cross_below/between/rising/falling`、
  右侧数值或指标比较。计算口径逐项对齐 pandas 实现（含 SMA 的
  `min_periods=n`、EMA `adjust=False`、BOLL 样本标准差 ddof=1、KDJ `alpha=1/m`、
  DMI Wilder 平滑、CCI 平均绝对偏差）；成交量单位=手，无 `amount` 时
  按 `vol×100×close` 估算成交额/VWAP。导入时 `_st_normalize_definition`
  校验并钳制参数（最多各 20 条条件）；`studio_signals` 按持仓状态过滤重复
  BUY/SELL，reason 写命中条件描述。
- **分析接入（`analyze`）**：`studio_active_strategy()` 返回
  `{"algo":"studio","mode":"外部策略","params":{...,"use_atr_stop":False},
  "definition":...}`，优先于 `test` 与消融缓存；`_sig_studio` 截近 250 根展示，
  `strategy_signals_full` 支持 `algo="studio"`（信号胜率工具近 1000 根重算）；
  跳过「信号过少→多维兜底」「波段适合度替换」「异动覆盖」「消融弹窗/重选策略」，
  报告/侧栏标注外部策略。`RISK_AI_GUIDE["外部策略"]` 同步 AI 提示词。
- **交易层**：`_bt_simulate` / `_bt_events` 识别 `use_atr_stop=False`：
  不再计算 ATR/移动止盈，改为
  `止损%`（跌破 `entry×(1-p)`，跳空按开盘价）、`止盈%`（突破
  `entry×(1+p)`，跳空按开盘价）、`最长持有`（到期当日收盘退出），0=不启用；
  同日止损/止盈同时触发按止损优先（保守口径）。交易明细 reason 为
  `止损 x%` / `止盈 x%` / `最长持有 N 天`；信号胜率面板/导出按 rp 生成退出说明。
- **范围边界**：仅工坊自定义 JSON（代码插件与模型类内置策略不导入）；
  外部策略不进入三档组合、每日荐股、消融候选池；条件内指标参数导入时固化。
- **CLI 同步**：规则引擎与 `analyze` 接入位于算法块，`stock_predict.py`
  由 `build_cli.py` 生成后同样读取 `[studio]` 与 `studio_strategies/`；
  本次同时给 CLI 生成头补 `import datetime`（`last_completed_td` 曾 NameError）。

### 3.17 纯脚本自动画线（v7.4.6，`auto_lines.py`；v7.5.31 上网学习升级）
- **定位**：纯标准库、不调 AI；既可 CLI 独立运行，也可被 GUI「自动画线」按钮
  导入；不依赖 tkinter，可直接用于研究/批量生成画线 JSON。
- **v7.5.31 升级（学 LuxAlgo/Metrify/EXCAVO/MQL5 R²/pytrendline，
  200只 walk-forward 消融定取舍，`backtests/backtest_autolines.py`）**：
  - **漏转折补点**（`_find_missed_reversals`，学 LuxAlgo Missed Reversal
    Levels）：zigzag 两个同类枢轴之间的反向极值补入枢轴集——守住率
    0.3812→0.3911（+1.0pp，60/200只两样本一致），**默认开**；
  - **破位幽灵线**（学 LuxAlgo Trendlines with Breaks / Ghost Line）：
    近 15 根内被有效破位的优质趋势线不再丢弃——虚线保留 + **角色反转**
    （跌破的支撑线标「破位支撑线·转压力」）+ 破位日 warning 标注
    （放量/缩量）；`_score_trend` 记录 break_idx/break_vol；
  - **周线 HTF 枢轴**（`_find_htf_pivots`，学 LuxAlgo Trend Lines HTF）：
    日K聚合周K找 k=2/3 枢轴映射回日线——200只消融增益不稳健，**默认关**
    （use_htf 开关保留）；
  - **贴合度/R²/影线刺穿评分 + OLS 双拟合**（学 Metrify tightness、
    MQL5 R² ValidateTrendline、EXCAVO 影线违约采样、neurotrader888 slope
    optimization）：实测略降尊重率，**默认关**（use_fit 开关保留）；
  - 特性开关 `use_htf/use_missed/use_fit` 供复验；基线快照
    `backtests/autolines_baseline.py`；验证产物 `research/autolines_opt_v*`
    （含 ablation.md）：最终 守住率 0.3812→0.3911、趋势尊重率
    0.7050→0.7080（200只，截断 t=n-20 严格样本外）。
- **数据**：`load_bars_db()` 读 `stock_cache.db` 最近 N 根（默认 240），按
  `adjust.k` 还原展示价；`load_bars_csv()` 支持外部 CSV；不足 30 根直接报错。
- **多轮优化**：每轮降低容差并重新生成/精修候选——①多尺度分形枢轴
  （2/3/5/8/13 根，ATR 突出度 + 近端权重去重）；②水平位价格聚类 +
  触及/反弹/跌破/成交量节点加权；③枢轴两点趋势线 → 触及/违约评分 →
  Theil-Sen 精修 → 非极大抑制；④对侧极值分位生成平行通道线（每侧保留最佳）；
  ⑤近期震荡箱体；`meta.round_log` 输出每轮候选数/选中数/最高分。
  **重复抑制**：趋势/通道最终每侧 1 条、同侧水平位按
  `max(1.5×容差, 1.3%现价)` 留间距、箱体交集 >70% 合并（v7.5.67 嵌套小箱保留），
  避免同一位置叠多条线。
  **箱体含纳率（v7.5.64 修复）**：方法 1（支撑/压力成箱）要求最长
  后缀段含纳率 ≥85%（长 ≥20 根、K线在框界±tol 内）且上下边各触及
  ≥2 次，`a_idx` 收缩到合格段起点；旧实现硬编码 60 根跨度、≥8 根
  在框内即可成箱（歌尔股份实测 60 根仅 5 根在框内）。方法 2 为
  窗口极值成箱，含纳率构造上 100%。方法 3「历史大箱体」：≤120 根
  长窗口、收盘含纳 ≥85%、长 ≥40、双边触及 ≥3 次、宽 ≤25%（影线
  刺穿不破箱），检出多月级大区间震荡（如歌尔 [20.04, 24.10]）。
  方法 4「全量历史箱体」（v7.5.66）：每对支撑/压力按收盘含纳切段
  （连续 >3 根收盘在框外断段），段长 ≥20 且含纳 ≥85%、双边触及 ≥2
  全部成箱（≥60 根标「历史箱体」）；去重改为价位+时间双重叠才算
  重复，`_AI_MAX_ZONES` 上限 8，GUI 同步绘 8 个（预览即带、精修
  擦除重绘校准）。
  方法 5「全窗扫描」（v7.5.68）：不依赖现价水平位——固定窗口
  （20~180 根）以 5%/95% 分位低/高点为箱边（孤峰不定义箱体），
  三等分覆盖 ≥60%、中线穿越 ≥3、双边独立触及波次 ≥2、收盘含纳
  ≥80%、宽 ≤25% 成箱；上限 12 个，覆盖任意历史时段的大/小箱。
- **开源学习优化（v7.5.64 末补）**：对照 MIT 开源 pytrendline
  （斜率/截距预计算、(斜率,末价) 分组去重）、EasyQuant 水平位聚类、
  bottrade-spot 的 ATR 区间引擎（触及波次/角色反转，与我方
  `_score_level` 波次口径一致）与 smartmoneyconcepts（结构/订单块）
  只借鉴概念、自研实现：①`_score_trend/_build_channels` 热循环改
  斜率+截距一次预计算 + 本地绑定（500 根 rounds=3：sz002241
  2.18s→1.24s、sh600000 1.50s→0.83s，约 1.8×）；②`_cluster_pivots`
  改按簇加权均值归属替代相邻链式（防 chaining 漂移）。验证
  （`backtests/backtest_autolines.py --n 200` 同宇宙对照改前引擎）：
  水平位守住率 0.3233→0.3376、趋势尊重率 0.7205 不变、幽灵线
  0.6474 不变；产物 `research/autolines_opt_v7.5.64_*_v7564opt/`。
- **输出**：与 ai-lines 同构的 `lines/segs/notes/zones` + `meta`（代码/ATR/轮次/
  耗时），GUI `parse_ai_lines()` 可直接消费；`--report` 输出每轮日志与线位。
- **GUI 接入（v7.5.64）**：顶栏「自动画线」矢量图标在独立线程调用
  `auto_draw(rows[-400:], rounds=1)` 先出快速预览并立即上图，再以
  `rounds=3` 精修、完成后整层擦除重绘（`_auto_gen` 代际号丢弃过期回调；
  周期默认 400 根、上限 600，不再随视野根数缩到 120），结果存
  `self._auto_lines[full_code]`（会话缓存，切股/刷新保留；已切股时结果
  仍进缓存、回切即可见）；眼睛图标或画线菜单勾选控制显隐
  （`show_auto_lines`），`_refresh_auto_eye()` 同步图标选中态。
  `_draw_auto_lines()` 按语义分色并打 `auto_lines` tag——支撑=跌色、
  压力=涨色、趋势=金、通道=紫、区间=蓝；最近支撑/压力加粗，左上角图例，
  标签深色底框+自动避让，破位提示带引线，区间淡点阵（详见 3.13）。
  `build_client_zip.py` 将 `auto_lines.py` 一并打包。

### 3.18 分屏标签页（v7.5.35，行情图表式）

- **多排布标签**：图表上方标签条（`_tab_bar`），每标签 = 一套布局（名称/分屏数/
  各 pane 标的），`+` 新建、右键重命名/关闭；`ini [ui] chart_tabs/chart_tab`
  持久化（JSON），重启恢复。
- **1/2/4 分屏**在工具栏 ⊞ 图标或 `Ctrl+1/2/4`，每 pane 独立标的/缩放/画线/分时，
  标题栏显示 代码+名称+阶段+聚焦标记；点击后台 pane 手势后自动聚焦，
  左侧栏/右侧栏/AI/数据表格跟随活动 pane。
- **pane 状态上下文**：`PANE_ATTRS`（res/view/view_pan/scales/画线预览/分时状态/
  canvas 等 30 项）逐 pane 持有；`_pane_ctx` 切入后台 pane 前同步活动 pane、
  退出还原；`_wrap_pane_events` 按事件 widget 归属路由鼠标/滚轮/键盘/画线事件；
  `_rerender`/`_apply_progressive`/`_signals_done` 按 res 归属路由。
- **后台加载**：每 pane 独立 `analyze` 线程 + `run_gen` 代际号防过期结果
  覆盖（换股/重复触发安全）；tick 与 15 分钟自动刷新逐 pane 轮询。
- **画线**：分屏 pane 完整绑定 右键拖拽直线 / Ctrl+左键方框 / Esc 取消 /
  B3 预览 / Delete 撤销；顶栏画线图标组（v7.5.64：铅笔左键直达直线工具、
  直线/水平线/方框/撤销/清空/自动画线/自动线显隐，均为 Canvas 矢量图标）
  提供按下即启用、可连续画线的持久工具模式，撤销/清空作用于本股
  （分钟图为当前周期分桶）；加密/期货 pane 在分钟视图下同样可画线。
- **布局细节**：pane 双层 frame（pack 标题 + grid 画布），单屏保留 sash 拖拽
  高度，分屏按 pane 高度比例分配主/量/副。

---

### 3.19 外接算法 sm701/sm702 深度架构（`external/sm701_ext.py`，v7.3.0/v7.4.0/v7.5.79）

**隔离原则**：适配层代码入库，模型/特征/预测/行情库全部在仓库外
（`本地 sm701 数据目录`、`sm701 (副本)` 或 `SM70_DIR`/`SM701_DIR` 指定）；
`check_open_source.py` 提交前自检。宿主通过 `init_host(gui_globals)`
注入 `np/db_conn/DB_PATH/_market_of/tier_load_panel` 惰性解析，本模块
不 import stock_gui（CLI 生成物同目录复用同一适配层）。

**模型工厂**：每市场一套生产三周期 LightGBM 文本模型
`production/prod_{mpre}h{1,5,10}_tech.txt`（mpre：cn 空、hk/us/fut/crypto
为市场前缀）+ 特征清单 `production/features_tech.json`（tech40）。
booster 实际特征数按市场不同：cn 仅 tech40；hk/us/futures/crypto 为
tech+micro（h1=60、h5/h10=80）。标错一行即全跳过（见下方 7.5.79 修复）。

**特征管线**（模型目录内脚本按绝对路径加载，路径缓存）：
`lgbm_train_backtest._compute_feats`（tech40：ret1/5/10/20/60、ma*r、
vol20/60、rsi、macd、kdj、bollpos、atr、gap、vr、logvol 及各自相对
指数的 `r_*` 版本等）；`features_micro.build_micro_feats`（micro31：
logamt20/amihud20/vrel60/abvol20/amt_r5_60/beta60/ivol/max/skew/hi120r/
dd60/runup60/amt_z60/dvol/hi250r/pv_corr60 等）；
`build_micro2_feats`（micro2_14）；crypto h10 额外 11 个分时特征
（`train_crypto_intraday.build_intraday`，读 `crypto_hourly` 近 60 天、
锚定当日 23:00 UTC bar；缺失时该模型自动跳过、余模型等权）。

**概率管线** `_sm701_predict_feats`：逐模型按其 `feature_name()` 选列
打分并等权平均；某模型缺列则警告跳过该模型（≥1 可用即出数，全缺才
报错）。Booster 按 (mtime,size) 缓存（上限 24），加载时 CRLF→LF
规范化（Windows git 检出防 `Model format error`），失败回落 model_file。

**历史融合** `sm701_prob_map(full, dates)`：
1. 落盘段流式读 `valid_predictions[_市场].csv.gz`（prob 列优先级
   prob>prob_lgbm>prob_fuse>prob_avg），按文件 mtime 缓存单股序列；
2. 末日之后缺失段实时复算：cn 走全市场矩阵 `sm701_score_matrix`
   （与 `tier_load_panel` 同日历对齐，历史段一次填充、缺失段一次复算，
   缓存键 = codes/cal/db_mtime/模型mtime/pred_mtime/主库最新日/30分钟桶）；
   非 cn 走单股 `_sm701_live_one`（读副本库同源表、主库补最新段、≥180
   根预热、tech+**micro**+（crypto）intraday，v7.5.79 补齐 micro 前非 cn
   三模型全部因缺特征被跳过、误报「无可用模型」）；
3. 无本地模型集时云 API（`sm701_cloud.py`，StockModel）仅补最新一日。

**只读数据接入**：副本库以 `file:...?mode=ro` URI 打开；`_sm701_db_kind`
区分原生表（cn=daily_bars、hk_daily、us_daily、fut_daily、crypto_daily）
与 `global_daily.db` 统一表（market 列）；代码口径经 `_sm701_code` 转换
（hk00700→00700、us/fut→大写、crypto→BTCUSDT）。桌面探测兼容
OneDrive 重定向（`_win_known_desktop` SHGetFolderPathW 实测桌面）。

**信号映射**：概率滞回 `_sig_sm701_from_probs`——`p≥buy_th(0.55)` BUY、
`p<sell_th(0.50)` SELL（ini `[predict] sm701_buy/sm701_sell` 可调内参，
同向不重复）；宿主侧再经 `_crypto_trend_filter`（MA60 闸门必须在信号
压缩后执行，否则 `_dedup_signals` 会把近期信号合并消失）与
`_sm702_filter`。A 股作消融候选（`sm701_ablation` 开关）；多市场市场
策略链直出（工坊绑定 > sm701 直出）。

**加密日线修复（v7.5.79）**：v7.5.6 起 `_sm701_crypto_hourly_map` 的
小时模型日聚合概率整段覆盖日线落盘（`out=dict(hourly)`），且本机无
`valid_predictions_crypto.csv.gz`、日线实时复算又因缺 micro 全跳过，
导致 crypto 日K 实际全程使用小时模型。现改为：日K 只认日线来源
（落盘+日线实时复算，含 micro 后已通），小时 map 不再参与
`sm701_prob_map`（函数保留备查）；无落盘时非 cn 单股全段日线复算
（cn 仍限最近 250 日防全市场矩阵成本）；策略标签去掉「加密小时」。

**sm702 加密风控模型**（与 sm701 机制独立）：只读
`outputs_crypto/predictions_wf.csv.gz`（历史 walk-forward）+
`latest_signals.csv`；BUY 否决 = 止损概率连续 `persist` 日处于
top-q（默认 q=0.30）；仓位倍数 `mult=(win-0.5)*scale` 截断 [0,max]，
win=1-p（多头）/p（空头），低于 `min_rate(0.55)` 返回 0 否决
（`sm702_veto`/`sm702_mult`，设置页可调，默认关）。

**开关矩阵**：`[predict] sm701_ext=0` 全断开（A股消融剔除候选、
多市场只看行情）；`sm701_ablation=0` 仅关 A 股消融候选；
`sm701_dir/sm702_dir` 手动目录经 `_apply_sm70_env` 映射环境变量并
`reset_cache()` 生效；云 API Key 环境变量优先于 ini。

### 3.20 选股风格与双因子自动切换（v7.5.76）

**风格选股**（`external/sm701_quality.py::STYLES`，荐股页仅 sm701精选
模式可选风格下拉，各风格 Top5）：
特征在 `_features_at` 以**复权价**窗口统一计算（v7.5.76 修基不一致：
此前均线/60日高用原始价、现价用复权价，`dist_high60` 被复权因子压低）：
`ret5/20/60`、`bias20=c/MA20-1`、`vol_ratio=mean(vol,5)/mean(vol,20)`、
`pos60=(c-min60)/(max60-min60)`、`rsi6`（窗内涨跌均值口径）、`vol20`。
每风格 = 硬过滤（结构约束）+ 横截面 rank 加权（风格权重见下表，
`_style_mask_score`，窗口全取文献常用值不调参）+ **1205 h10 概率
rank 权重 0.25~0.40** 混合排序，行业上限 2 只、整手预算
`min(capital/5, capital×10%)`：

| 风格 | 硬过滤要点 | 风格权重 | 概率权重 |
|---|---|---|---|
| 抄底反弹 | ret20∈[-45%,-5%]、pos60≤0.40、bias20≤-2%、ret5≥-15%、非跌停 | -ret20 .30 / -bias20 .20 / -pos60 .15 / -vol_ratio .10 | .25 |
| 趋势启动 | c>MA20、MA20≥MA60×0.99、ret20∈[-2%,25%]、距高≥75%、量比≥1.0 | ret20 .30 / dist .20 / vol_ratio .20 | .30 |
| 趋势延续 | 多头排列(c>MA20>MA60,MA20上行)、ret20∈[5%,40%]、波动≤6% | ret20 .35 / -vol20 .20 / dist .15 | .30 |
| 低波稳健 | vol20≤3%、ret20≥-5%、c≥MA60×0.98 | -vol20 .45 / ret20 .20 | .35 |
| 量价突破 | vol_ratio≥1.5、ret5≥3%、c>MA20、距高≥90% | vol_ratio .35 / ret5 .25 | .40 |
| 缩量回调 | ret20≥8%、ret5∈[-10%,1%]、c>MA20、vol_ratio≤0.85、距高≥75% | ret20 .30 / -vol_ratio .25 / -ret5 .15 | .30 |

依据：A股短期反转与低波异象强、标准动量弱（趋势类改用「贴近60日高+
温和放量」的 52 周高效应而非裸追涨幅）、`_validate` 同表输出各风格
2024+ 前向验证（7.5.78 实测各风格均弱于默认 h10，风格仅作观察入口）。

**双因子自动切换**（单股买卖点，`_run_ablation_body` 末段自动步骤，防前视）：
- 门槛：训练段（前 75%）sm701 **连续概率** 对未来 H=5 日收益的
  Spearman IC（`_series_ic`，平均秩 `_rank_avg`）≥ `SM701_DUAL_IC_MIN`
  （默认 0.10，ini `sm701_dual_ic`；`sm701_dual=0` 总关）且有效样本 ≥60。
  用连续分数而非滞回信号算 IC——后者方向翻转太少、IC 退化
  （`_signal_ic` 仅作稀疏信号口径对照）。
- 组对：排除 sm701 的候选按既有 `_pick_one_from_pool`（训练段四指标
  rank + 近端一致性，见 3.8）选每档优胜者 `other`。
- 动态权重（`_dual_blend`）：`s1=2p-1`（sm701 中心化概率）、
  `s2=_state_series(other)`（BUY 后 +1/SELL 后 -1 持仓状态）；两者经
  `_causal_z` 严格过去扩展窗标准化（z[t] 只用 x[:t] 的均值/方差）；
  权重每 60 日一块，块起点 b 的 w 在样本集
  `{t∈[b-250-H, b-H)}`（回看 250、**embargo=H**）上对网格
  w∈{0,0.1,…,1.0} 逐一算 IC 取最大（同 IC 优先 0.5）——样本 t 的
  前向收益在 t+H≤b 时才已实现，故估权时点不含任何未来信息；
  混合分 `w·z1+(1-w)·z2` 滞回出信号（BUY≥0.35 / SELL<0）。
- 切换条件：双因子因果 IC（权重逐块因果生成后的混合分 IC）≥ other
  训练 IC 才替换该档候选为 `dual_sm701`（meta 存三路 IC 与权重轨迹
  尾部，标签含 IC 与另一腿名称）；门槛/组对/权重全程不碰验证段，
  验证段内权重仍由段内已实现收益因果滚动（walk-forward 交易，非
  未来调权）。信号生成端 `analyze`（含 defer 后台补算）与
  `strategy_signals_full` 经 `_sig_dual_sm701` 同口径重算。
- 与现有 IC 口径的分工：`tier_ic_confirm` 是 120 日窗 Pearson
  「近5日收益→未来5日收益」滚动 IC（荐股确认层，T 日用 T-1 值）；
  `_series_ic` 是 Spearman 连续分数口径（双因子门槛/估权），两者
  不混用。

### 3.21 指标与信号发生器全表（`calc_*` / `_sig_*` / `_composite_signals`）

指标默认周期由 `CFG`/`INDP` 统一（设置→指标参数可调，ini 落盘）：
MACD(12,26,9)：DIF=EMA12-EMA26、DEA=EMA(DIF,9)、柱×2；
KDJ(9,3,3)：RSV=(C-L9)/(H9-L9)×100，K/D 递归平滑、J=3K-2D；
RSI：Wilder 平滑（短 6 信号打分/长 12 图表），首值取前 n 根均值；
BOLL(20,2)：中轨 SMA20，±2σ（总体标准差）；ADX(14,14)：TR/±DM Wilder
平滑 → ±DI → DX → ADX；筹码 `calc_chips`：360 桶、逐日按换手衰减
（有总股本用真实换手 `vol×100/shares`（上限 35%），否则
`2%×vol/中位量`（上限 20%），再乘 `CHIP_DECAY_SCALE=0.5`），支撑/压力取
现价上/下方 3-bin 平滑后最厚筹码带（非局部峰，防主峰侧面误判）；
量比 `vol_ratio_at` = 当日量 / 前 5 日均量。

信号发生器（均为 T 日收盘生成、回测 T+1 成交；展示侧截近 250 根）：

| algo | BUY | SELL | 备注 |
|---|---|---|---|
| macd | DIF 上穿 DEA | DIF 下穿 DEA | 无滞回，靠 `_dedup_signals` 压缩同向 |
| kdj | K 上穿 D 且 K<45 | K 下穿 D 且 K>65 | 低/高位过滤 |
| rsi | RSI6 上穿 20 | RSI6 下穿 80 | 超卖回升/超买回落 |
| boll | 前收≤下轨且收回轨上 | 前收≥上轨且跌回轨下 | 回归触发而非触轨 |
| ma_trend | MA20 上穿 MA60 | MA20 下穿 MA60 | 状态机去重（同向不重复） |
| l1_pattern | TopK 样本次日上行概率≥0.60 | ≤0.40 | step=5 因果重算（3.1 同引擎） |
| l2_ind | 行业指数>MA20 且行业5日动量>0 | 指数<MA20 且动量<0 | 行业指数优先同名行业ETF、否则等权合成，步长3 |
| chip_peak | 贴峰支撑企稳且获利盘<35% | 获利盘>90% 或跌破支撑>0.5% | 内置筹码引擎因果快照 |
| sector_rot | 行业5日动量>全行业中位且个股5日>0 | 行业动量落后且个股5日<0 | 需行业上下文 `_ind_ctx_set` |
| vol_ratio | 量比(5/前15)≥1.5 首次跨越1.2 且收阳 | ≤0.5，或 ≥2.0 收阴 | 首次跨越防重复 |
| lgbm | 预测次日收益>+0.5% | <-0.5% | 每 50 根因果滚动重训（8 特征），无库静默空 |
| analog | 异动事件后状态匹配方向为多 | 方向为空 | 全市场相似历史（3.15），ANALOG_SIG_STEP 全局推进 |
| ah_premium | 溢价 z≤-1（120 观测窗，港股侧） | z≥+1（A股侧镜像） | 需 A/H 配对与汇率 ini `hkd_cny` |
| sm701 | p≥0.55 / p<0.50 滞回 | 同左 | 3.19 |
| dual_sm701 | 混合分≥0.35 | 混合分<0 | 3.20 |
| composite | 打分≥buy_th(档位 1~3) | 打分≤-2 且过卖出冷却 | 下 |

多维评分 `_composite_signals`（消融与 GUI 展示同源；
`daily_pick_score` 为其最新一根同构快照版，另供荐股分臂）：
维度分 ±1/±2 后乘 `CFG.IND_W` 再取整累加——MACD 1.1、KDJ 0.0
（v7.5.26 800只×三档回测剔除，训练 PF 1.36→1.49 且验证三档净胜）、
RSI 0.9（动量口径：超卖不加分、强势加分）、量价/MA20/量能/板块 1.0、
MA趋势 1.4（IC 0.228 最强规则维度）、形态 1.2（L1 概率 IC 0.265）、
爆发力 1.2（20日动量 10%~35% 强势区加分、>35% 过热减分）、
筹码/布林带/ADX 0.8。触发：分≥`rp.buy_th` BUY、分≤-2（`SIGNAL_SCORE_SELL`）
SELL，买/卖独立冷却 `cooldown/sell_cooldown`（保守/稳健 8、激进 3，见 3.6）。

### 3.22 回测引擎口径全表（`_bt_events` / `_bt_simulate` / `tier_sim_phase` / 验证脚本）

**单股事件引擎 `_bt_events`**（消融/信号胜率/工具面板共用，保证三处逐笔一致）：
信号在 T 日收盘生成、**T+1 成交**（`_exec_mode` 可切开盘价；ATR 止损用
T-1 日 ATR(14) 设定防前视）；持仓中先判退出再判新开仓：ATR 止损
`entry-atr_mult×ATR`、移动止盈（最高价突破 `trail_trigger×entry` 后按
`trail_ratio` 回落）——三档参数：保守 ATR1.5/触发1.01/回落0.96、
稳健 1.5/1.015/0.95、激进 2.5/1.05/0.90（买卖触发分 buy_th 与冷却见
3.21）；外部策略改显式 `stop_loss_pct/take_profit_pct/max_hold_days`
（`use_atr_stop=False`）。引擎本身不计费用（逐笔为价格比），平仓<2 笔
返回 None（防假策略）；`arrays` 参数供批量回测传 (o,h,l,c) 平行数组
避免重复字典取值；`detail_out` 产逐笔明细（含未平仓浮盈条）。
训练/验证切分统一 `split = n-max(200,n//4)`（近窗一致性只在训练段
末尾 250 根取数，验证段不参与任何选型门槛）。

**信号回测 `_bt_simulate`/`backtest_signals`**：多/空/反转三口径打包
（无做空权限时反转=多头）；杠杆档（融资/自适应置信度按 sm701 概率
`conf_lo/conf_hi` 插值）、MA60 趋势闸门（开多需收盘站上 MA60）、
组合级 maxdd 强平、爆仓净值重置（期货/加密杠杆路径）；每侧附
train/val 分段与 `_signal_ic`（horizon 1/5 的 Spearman IC）。

**三档组合引擎 `tier_sim_phase`**（相位平均：以 reb 步长错开起点逐相位
模拟后净值对齐平均，报告相位年化区间）：费用全口径——滑点单边
0.1%（成交价）、佣金万2.5 且最低 5 元、印花税卖出 1‰、过户费沪市
十万分之一；整手、涨跌停不可成交（允许打板档除外）、停牌/退市顺延；
时点过滤 `价>1 且 上市≥250根 且 20日均额≥3000万`
（`_TIER_MIN_*`，防幸存者/仙股偏差）；换仓缓冲带（稳健20/均衡10；
跌出缓冲带外才换）、荐股 IC 确认层（`tier_ic_confirm`：120 日窗近5日
收益→未来5日收益 Pearson IC，T 日用 T-1 确认值且要求 MA20/60 多头
趋势在场，确认不足宁缺毋滥留现金）；稳健档 mdd_guard 回撤超 8%
清仓至下个调仓日并重置峰值（机械限制单段回撤，连续下跌仍可多次触发）。

**验证脚本口径**（研究报告数字来源，与生产引擎同常数）：
`selection_validation.py`：T 打分→T+1 开盘买→持有 H 日开盘卖，买入费
0.125%（佣金+滑点估算）、卖出另加印花，涨停开盘不可买、跌停顺延，
止盈+10%/止损-6%（同日双触按止损）；`--wf` 权重 walk-forward 训练段
搜权重（默认 300 组 Dirichlet）、验证段只跑一次（训练 IC 与验证 IC
之差即过拟合差）；`sm701_quality._validate`：T+1 收盘买入持有 10 日、
周度重叠 cohort（相邻两周各半仓滚动）、单边成本 0.1%；
`backtest_picks10.py`：10 万本金 IC 确认+Top10 相位平均（与
`tier_latest_picks` 同引擎，`capital` 可调做本金敏感性）。

### 3.23 性能与缓存体系（进程内 + 落盘两级）

原则：贵计算一律按「数据指纹」缓存，宁可偶尔重算一次，不重复算上百秒。
进程内存（`_TIER_CACHE` 等 dict）：tier 面板/特征/IC 确认/板块特征
（进程内单例，荐股第二次打开 ~1s）；sm701 概率矩阵与单股概率序列
（键含模型 mtime/数据最新日/当日 30 分钟桶）；Booster 实例（上限 24）；
行情行缓存 `_ROWS_CACHE`（键=(根数,最大日期)）、异动事件表
`_analog_events`（锁保护、构建一次）、板块/指数/盘口短 TTL 缓存群。

落盘缓存（均在已 gitignore 的 `_data/`，写失败静默回落现算）：
`tier_panel_v1.npz`（全A∩ETF 面板 7250×1683 全矩阵，指纹=DB 路径+
size+mtime_ns；冷构建改 pandas 批量填充与旧游标逐元素一致已实测，
约 15-40s，命中加载 ~2s——三档首次荐股 190s→冷 ~50s/热 ~6s）；
60 日 β 改 cumsum 滚动窗向量化（与逐日循环同窗/同门槛，68s→~2s）；
`sm701_val_cache_v1.json`（验证结果，指纹=db_max+预测文件+capital，
GUI 只算「默认三变体+当前风格」并 merge 存储）；
`sm701_live_cache_v1.npz`（实时补算缺失段概率长表，指纹=hist_max+
asof+三模型文件，命中跳过 ~90s 全市场复算；存定长 unicode dtype
防 object 数组 allow_pickle 不可读）。
效果（2026-12-13 实测）：三档 190s→冷 52s/热 7.6s，sm701 精选
258s→冷 ~60s/热 7.6s。DB 每日更新会使指纹失效，当天首次仍付冷构建价。

线程模型：GUI 后台任务走 `_run_bg` + `_after_q` 回投主线程队列
（不跨线程碰 Tk）；消融候选评估 ThreadPoolExecutor（≤8 worker）；
重信号（sm701/dual/lgbm）`defer_signals=True` 先渲染首屏、后台
`analyze_finish_signals` 补算后 `_rerender`；启动页构建期主窗隐藏，
`_splash_done`（最短展示 900ms、首帧 idle+150ms 后）才 deiconify；
全市场逐股类长跑（`run_backtest.sh` 第 5 步）为独立子进程脚本。

### 3.24 启动动画（`AppSplash`，v7.5.39/v7.7.2 仿 Qt 纯黑启动页）

全屏纯黑无边框置顶启动页（`overrideredirect` + `-topmost`，尺寸=屏幕宽高）：
居中 164px 圆角 Logo（`assets/logo.png` 优先，PIL LANCZOS 等比缩放 +
`rounded_rectangle` 圆角半径 0.22·min(w,h) 裁透明底，内存 PNG →
`tk.PhotoImage(data=)`，绕开无 ImageTk 的 Pillow；缺图回落 `#f0b90b`
金色字母 S）+ 12pt 细标题「股票形态相似度预测工具」+ 200×2px 极简进度条
（底槽 `#242424`、填充 `#e8e8e8`，30ms 步进 +0.022 至 100%）+ 灰色
「正在加载行情、K线与预测引擎…」。窗口 `-alpha` 280ms OutCubic 淡入
（16ms 帧步进，`_set_alpha` 写失败则 `_alpha_ok=False` 静默降级）；
关闭 `fade_out(done)` 停进度计时器后 320ms InOutCubic 淡出至 0 再回调
销毁并 deiconify 主窗（`App._splash_done`，最短展示 900ms、首帧
idle+150ms 后触发；无 alpha 支持直接回调）。

### 3.25 图表标签页与内嵌工具页（v7.5.86；v7.7.2 新标签页卡片悬浮修复）

**新标签页（v7.5.94；v7.7.2）**：`_build_home_host` 的「超级图表/新建图表
标签」卡片 + 7 个工具卡片用 `pack_propagate(False)` 固定高度（88/92px），
子控件标题/描述共用卡片悬停态；`<Leave>` 不立即复位，延迟 30ms 复查
`winfo_pointerxy()` 是否仍在卡片矩形内（`<Enter>` 取消上一任务），避免
鼠标经过第三行卡片内部子控件切换时高亮闪烁/按钮跳动。

### 3.26 Qt 高对比交易所风格（v7.7.3）

`stock_qt.py` 的 `MainWindow._apply_style()` 统一设置 9pt 中文字体回退链
（`Microsoft YaHei` → `Noto Sans CJK SC` → `Source Han Sans SC` →
`WenQuanYi Micro Hei` → `SimHei`），数字/日志/自选表用 Consolas/等宽回退；
QSS 覆盖 QToolBar / QPushButton / QToolButton / QComboBox / QLineEdit /
QSpinBox / QCheckBox / QTableWidget / QHeaderView / QTabBar / QGroupBox /
QPlainTextEdit / QSplitter / QScrollBar / QStatusBar，全部按 Tk 主题口径：
纯黑背景、1px 白/灰细边框、紧凑加粗控件、方角复选框（主题色勾号 PNG
在运行时画到系统临时目录，避免纯色块吞掉 tick）、细滚动条与暗色分隔把手。
`QMenuBar` 保留动作/快捷键但 `setVisible(False)` 隐藏整行，`工具` 按钮弹出
完整报告/回测/渲染切换/设置菜单，避免功能丢失。
顶栏与 Tk 对齐：`AI线 / 均线（单钩子同步 MA5/20/60）/ BOLL / 筹码峰 /
折叠副图 / 工具 / ⚙设置`，K线根数 spinbox 隐藏但仍供缩放同步；信息行独立
为第二工具条，statusBar 隐藏。左右侧栏改为 QGroupBox 标题框，自选表隐藏行号、
四列口径与 Tk 一致（代码/名称白字，现价/涨跌%红绿右对齐），三栏初始比例
约 18/64/18。`ChartWidget.fold_sub` 纳入绘制缓存 key，折叠时跳过成交量与
指标副图仅绘制主图（`_toggle_fold_sub` 同步所有分屏）。

### 3.27 Qt 小字号与图表信息补齐（v7.7.4）

全局字体 9→8pt，自选表 8→7pt、日志 9→8pt、主图坐标 8→7pt、指标副图
7→6pt；QSS 的 toolbar/button/header/tab/checkbox padding 与行高同步收紧。
`ChartWidget` 通过模块级 `_UI_FONT_FAMILY`/`_MONO_FONT_FAMILY` 复用
`MainWindow._apply_style()` 选出的字体回退链（此前实例未初始化导致绘制异常）。
`_paint_scene` 新增 Tk 同款文字层：`MA5/20/60` 与 `BOLL(20,2)` 图例、
`T+5 P50/区间/上行%`、`C:现价`；量图新增 `VOL(手)`、橙色 5 日均量折线与
末值标注；`_paint_indicator` 从「仅预留高度」改为真正绘制 MACD/KDJ/RSI/
ADX/量比等，图例带 DIF/DEA/MACD 最新值与多空。信息行量比格式化为两位
小数，`status_msg` 不再 90 字截断。
dock/桌面 `.desktop` 的 `Exec` 统一显式加 `--renderer=pyside6`，绕过 ini
与已运行旧 Tk 窗口的焦点复用；GUI 内设置/ini 仍保留切回 Tk 的能力。

### 3.33 Qt Fuyao 盘面结构化表格（v7.8.0）

`FuyaoPage` 四个数据子页不再输出原始 JSON，改用 `QTableWidget` 结构化渲染：
涨停情绪（视图下拉 + 统计/晋级摘要 + 明细表）、热股雷达（周期下拉 + 热股榜/
飙升榜双表）、龙虎榜（榜单下拉 + 股票 9 列表 / 游资 3 列表 QStackedWidget）、
异动监控（自选异动表 + 严重异动监控表，可仅看有异动）。统一由
`_mk_table/_fill_table` 构建只读表格，保留后台 `Worker`、60s 缓存、刷新按钮、
未配置 Key 提示；表格首列 `UserRole` 存代码，双击行调用 `main.open_code`。
热力图子页仍用 `HeatmapCanvas(compact=True)`。

### 3.33 Qt 纯黑传统交易所风格与普通启动窗（v7.8.1 修订）

`stock_qt.py` 的 Qt 终端外壳在**纯黑底**上构建传统交易所层次（独立于 Tk 主题）：
`C_BG=#000000`（K线/主画布纯黑）、`C_PANEL=#080808`、`C_FIELD=#101010`、
`C_HEADER=#151515`、`C_BORDER=#3a3a3a`、`C_EDGE=#5c5c5c`、`C_ACCENT=#f0c419`
（琥珀高亮）、`C_AXIS=#b8b8b8`、`C_TITLE=#f2f2f2`。`load_palette_from_ini()` 在深色
主题下覆盖界面/画布色，但保留从 ini 同步的涨跌、MA、BOLL、十字光标、预测等行情
语义色；显式浅色主题沿用原浅色配色。`_apply_style()` 重写 QSS：工具栏/表头/按钮
使用 `_mix()` 派生的轻微深灰垂直渐变，分组标题带独立标题条，表格交替行与细钢灰
网格，标签栏选中态琥珀下划线，直角紧凑控件替代原先刺眼的纯白边框。

`StartupSplash` 不再使用 `Qt.WindowType.SplashScreen` 与 `showFullScreen()`，
仅保留 `FramelessWindowHint` 的 400×250 普通顶层窗口并居中于
`primaryScreen().availableGeometry()`，不设 `WindowStaysOnTopHint`、不强制压在
其他窗口上方；绘制为纯黑底 + 钢灰细框/标题条 + 琥珀细进度条，`run()` 在
创建启动窗前先调用 `load_palette_from_ini()` 同步色板。

### 3.32 Qt 会话持久化（v7.7.9）

`MainWindow` 在 `[ui]` 持久化 Qt 会话：`qt_tabs`（JSON 列表，按标签顺序记录
`chart` 的 `name/split/active/symbols`、`tool` 的 `key`、`home`）、
`qt_tab_active`、`qt_rt_panel`、`qt_fy_tab`。`_save_qt_session()` 读取最新 ini
后原子写回；`_session_save_later()` 以 350ms 单次 QTimer 防抖，在 `_add_tab` /
`_close_tab` / `_tab_changed` / `_rename_tab` / `tabMoved` / `set_split` /
`ChartPane.load_code` / `_switch_rt` / `FuyaoPage._tab_changed` 触发，并在
`closeEvent` 强制落盘。启动时 `_restore_qt_session()` 在 `_restoring_session`
保护下重建各标签页（`_add_tab(..., select=False)` 避免逐页触发加载，最后恢复
活动标签）、恢复 Fuyao 子标签与右侧面板（`_switch_rt`），并回填 `code_edit`
与 `_last_chart_page`；无 `qt_tabs` 记录时回退原来的「自选首只 / 首页」逻辑。
`+` 按钮由 `_tab_plus_geometry()` 计算目标几何（末标签 `tabRect().right() + 4`、
标签高度内垂直居中、限制在标签栏内），`_place_tab_plus()` 仅在几何变化时更新以
避免重绘循环；除 `showEvent` 与标签栏 `Resize/LayoutRequest/Show` 后延迟 60ms
重排外，在 `_refresh_chart_tab_title()` 改标签文本后以及标签栏 `Paint` 兜底
（仅当目标位置与按钮当前几何不一致时）触发延迟重排，修复标签随代码/名称变宽后
「+」滞留在旧右边缘、落入末标签内的问题。

### 3.31 独立启动路由、dock 窗口归组与 Chrome 标签“+”（v7.7.8）

**启动路由**：新增顶层 `stock_launcher.py`，按 `--renderer` /
`STOCK_RENDERER` / ini `[ui] renderer` 选择渲染器，Qt 路径直接 `import
stock_qt; stock_qt.run(clean_argv)`（去掉 `--renderer` 参数），Tk 路径直接
`import stock_gui; stock_gui.run_tk()`；Qt 不可用或启动异常打印原因并回退
Tk。`stock_gui.py` 抽出 `run_tk()`（`tk.Tk(className="stock-predict")` +
`App(root).mainloop()`）供路由与 `main()` 共用；桌面 `.desktop` 统一指向
`stock_launcher.py --renderer=pyside6`，不再先经过 `stock_gui.main()` 转 Qt。

**dock 归组**：`stock_qt.run()` 在创建窗口前设置
`QApplication.setApplicationName("stock-predict")`、
`setOrganizationName("stock-predict")`、`setDesktopFileName("stock-predict")`；
Wayland 下作为 xdg app_id、X11 下作为 WM_CLASS 类名，与
`stock-predict.desktop` 的 `StartupWMClass=stock-predict` 对齐，GNOME dock
把窗口归到同一应用图标，不再显示为独立窗口/独立图标。

**Chrome 风格“+”**：`MainWindow._build_ui` 不再使用
`QTabWidget.setCornerWidget`；`+` 为 `tabBar()` 的子控件
（`QPushButton#tabPlus`），`_place_tab_plus()` 读取最后一个标签的
`tabRect()` 定位到其右侧 4px 并限制在 tabBar 内，在 `_add_tab`/`_close_tab`/
`_tab_changed`/`tabMoved` 以及 tabBar 的 Resize/LayoutRequest/Show 事件后
通过 `QTimer.singleShot(0, ...)` 重排；QSS 单独为 `#tabPlus` 设定透明背景
与 hover 边框。

### 3.30 Qt 自动画线补齐与热力图多图表（v7.7.7）

**自动画线渲染（`stock_qt.py` `ChartWidget._paint_drawings`）**：日期索引由
可见 `dates` 改为完整 `disp_rows` 相对 `view.off` 的槽位（负值/超界锚点
经 Liang-Barsky 裁剪到主图价格区仍可绘制，修复趋势线/通道/箱体因端点落在
视窗外而整条缺失）；语义与 Tk `_draw_auto_lines` 对齐：支撑=跌色/压力=涨色/
趋势=金/通道=紫/区间=蓝/破位=金，最近支撑压力加粗，区间淡填充，趋势
`extend` 延伸至右边界，虚线/幽灵线样式，破位 note 引线（同文去重），近 45
根外历史疏密过滤（仅留箱体与跨度 ≥40 根大趋势线）；标签统一在线条之后
绘制并做深色底框 + 同列上下/左右避让；`MainWindow.auto_draw` 对齐 Tk 两段式
（1 轮预览 → 3 轮精修，`n_auto=max(400,min(600,n_view*2))`，`_auto_gen`
代际校验），新增 `MainWindow._auto_lines` 按代码会话缓存并在 `ChartPane.on_res`
回填，切股/重析不丢图层。

**热力图（`HeatmapCanvas` 重写 + `HeatmapPage` 多图表）**：本地实现
`_squarify`（与 Tk `_squarify` 同算法）、`_heat_color`（中性色→UP/DOWN，
周期 cap 10/18/35%，幂次 0.72，`_contrast_text` 选黑白字）、`_fmt_big`；
`HeatmapCanvas` 外层行业按总市值 squarify、标题带独立高度并裁剪省略、内层
个股（TopN，聚焦 25）二次 squarify，全部文字按矩形裁剪防重叠；支持单击
行业下钻 / `focusChanged` 返回按钮、`equal_area` 等面积模式、悬停高亮、
底部渐变图例，紧凑版（`compact=True`，右侧栏 Fuyao 盘面）共用。工具页
`HeatmapPage` 增加 KPI 卡片（涨跌/平均/中位/成交额/样本）与 6 个共享数据
标签页：`HeatmapCanvas` 行业树图、`HeatDistCanvas` 涨跌分布直方图、
`HeatMoversCanvas` 领涨领跌 Top10、`SectorRankCanvas` 行业排行、
`SectorBubbleCanvas` 行业气泡、`SectorMatrixCanvas` 板块热力矩阵（滚轮
滚动）；各画布通过 `HeatChartCanvas` 公共基类复用命中检测/悬停明细/双击
个股 `openCode`/单击行业 `sectorClicked`（切回树图并聚焦）。

### 3.29 Qt 键盘精灵与布局标签股票名（v7.7.6）

MainWindow `_init_search` 后台线程读 `stocks(code,name,industry)` 填
`_stock_items`（不触碰 UI），并在 `QApplication` 安装事件过滤器实现 Tk
`_global_key` 同口径：非文本输入控件处可打印字符自动聚焦 `code_edit`、
清空旧代码写入首字符并弹候选；`_wiz_filter` 代码前缀优先 + 代码/名称子串
匹配，最多 12 条；`_wiz_show` 以 MainWindow 子控件 QFrame+QListWidget 浮层
显示（`WA_ShowWithoutActivating`/`NoFocus`，不抢焦点），`↑/↓` 循环选择、
`Enter` 提交并分析、`Esc` 关闭、点击条目提交；`textEdited` 在会话内刷新候选，
FocusOut 180ms 后结束会话；会话空闲 30s 失效。标签侧 `_chart_tab_display_text`
复刻 Tk `_tab_display_text`（布局名 · 代码 名称，限 26 字），
`_refresh_chart_tab_title`/`_refresh_tab_title_for_pane` 在加载/分析完成/
分屏/重命名时同步 `setTabText`/tooltip；`_rename_tab` 只编辑 `page.name`。
移除全局 Esc/Del QShortcut，避免吞掉输入框按键（画布内仍由
`ChartWidget.keyPressEvent` 处理）。

### 3.28 Qt 画线手势与菜单对齐 Tk（v7.7.5）

`ChartWidget` 鼠标分发改为 Tk 同口径：顶栏工具持续生效（画完不退出），
未启用工具时 `Ctrl+左键拖拽` 直接画方框、右键拖拽画直线、右键单击出主图
菜单；`_snap` 支持 `snap_x0`/`xs` 以兼容分钟图 x 映射，方框阈值 3px，
预览带半透明填充与端点圆点。新增 `keyPressEvent`：`Esc` 取消预览并经
`drawCancelled` 让 MainWindow 退出所有分屏工具、重置按钮态；`Delete`/
`Backspace` 撤销；`←/→` 平移、`↑/↓` 缩放、`Home` 回最新。MainWindow 侧
`_sync_draw_buttons`/`_cancel_draw_tools`/`_open_draw_menu` 负责按钮同步、
全局退出与铅笔右键完整菜单（撤销/清空/自动线/手势提示）；主图右键菜单补
「折叠副图」。`_paint_minute` 写入分钟 `_geom`（含 `dates`/`xs`/`ymap`），
使加密/期货分钟图也能保存并重绘用户画线，与 Tk 的 `_minute_draw_allowed`
一致。

### 3.25 图表标签页与内嵌工具页（v7.5.86）

**工具页内嵌**：移除独立工具窗口，`open_tools(tab=None)` 改为切换主界面
中部视图（`_show_center_view("tools")`）并在 `_tab_bar` 右端追加「工具」
标签（与图表布局标签并列，`_rebuild_tab_bar` 按 `_center_view` 着色；
`_switch_tab` 在工具视图下先切回图表）。`_build_tools_host` 在主界面
`_w_left` 内构建 `_tools_host` Frame（`_tools_win` 兼容别名），内部
Notebook 7 个子页：信号胜率/基本面/数据工具/策略工坊/热力图/行业强度/
多股同屏；首次打开懒构建、再次打开复用（`_tools_host` 复用，不销毁），
`_tools_tabs` 名字→Frame 映射供 `open_tools(tab=...)` 直达；图表子页
切换经 `_on_tools_tab_changed` 懒加载（0.35s 去重 + 子页自身缓存），
未分析股票只禁用信号胜率页（按 Frame 定位）。数据工具 `_ext_win` 取
`winfo_toplevel()`、`protocol` 仅顶层窗口注册；`_build_studio_frame`
提示 Label 改挂 `parent`，避免污染宿主。

**图表数据层**（均纯标准库、可被 CLI 生成物复用）：
- `_a_share_meta_map()`：本地 `stocks` 表 A股（sh6/sz0/sz30 排除 sz39/bj）
  → name/industry/mktcap，6min 缓存。
- `_local_market_window(n)`：本地 `daily_bars` 最近 n 个「覆盖 ≥3000 只」
  完整交易日窗口（剔除半日/盘中未回填日）→ meta/dates/bycode，120s 缓存；
  SQL 只查 daily_bars 走 DuckDB 路由。
- `_fetch_fuyao_all_snapshot()`：Fuyao `/api/a-share/prices/snapshot` 全市场
  分页（limit 1000、offset 并行 4 并发，6 页约 1.6s）。
- `fetch_fuyao_heatmap(period, codes=None, force=False)`：day=实时快照（全市场
  或自选批量），5d/20d=本地完整日K窗口（要求该股在最新日有数据，避免滞后截面）；
  `_heatmap_aggregate` 输出行业分组（市值加权/等权涨跌、涨跌家数、宽度）+
  摘要（涨跌/平、均值、中位、成交额、样本）并按总市值排序；缓存 30s/180s。
- `fetch_industry_strength(force=False)`：30 交易日逐股日收益 → 行业等权日
  收益序列 + 全市场等权基准；输出每行业 ret5/ret20、超额 excess20、5日强度
  变化 accel、strength、宽度、总市值、近20日横截面 z-score 热力带、归一化
  走势与 Top20 成分股（只取最新日有数据的股票）；120s 缓存。

**热力图 UI**（`_build_heatmap_page`，工具页大图/右侧栏紧凑共用）：
`_squarify` squarified treemap 布局（外框面积=权重），外层行业按总市值、
行业条预留标题带，内层 TopN 个股按市值；`_heat_color(chg, period)` 在
中性色（随主题亮暗）与 UP/DOWN 间按 |chg|/cap 插值、`_contrast_text` 选
黑/白文字；悬停按 Canvas item 反查元数据展示明细；单击行业头下钻、返回
按钮回全市场；双击个股 `_open_code_in_main`。大图带摘要卡与渐变图例；
紧凑版在右侧栏「Fuyao盘面」第 5 子标签，带「大图」按钮调
`_open_tools_chart("热力图")`。

**行业强度 UI**（`_build_strength_page`）：左侧气泡散点（x=excess20、
y=accel、r∝√市值、象限配色/标签避让/悬停/点击选中），底部 20 行×20 日
横截面 z-score 热力带（点击行联动）；右侧选中行业指标 + 归一化曲线/基准
折线 + Top20 成分股表（列头排序，双击主界面分析）。

**多股同屏 UI**（`_build_multichart_page`）：自选 A股 1/2/4 屏（`_window`
分页取窗口，左右翻页）；每屏日K蜡烛 + MA5/20 + 成交量（后复权数据经
`get_daily`），Canvas 网格/刻度/图例；`<Motion>` 十字光标 + OHLC 读数、
`<MouseWheel>/<Button-4/5>` 缩放 25~160 根、单击选中、双击/主图打开。

## 四、研究与发布流程

### 4.1 研究脚本与产物
| 脚本 | 作用 | 产物 |
|---|---|---|
| `backtests/backtest_v61.py` | 标准回测（4 口径 × 3 档 × 组合/荐股；`test` 实验档仅显式选择；**v6.1.8 P1：多进程并行**，`--workers` 0=自动 min(4,CPU)/1=串行，父进程预热面板+特征后 fork 继承，实测全期 127.9s→**75.6s**） | **每次运行建版本化目录** `research/backtest_v6.1.8_<时间戳>_<区间>[_tag]/`：`report.json/md`、`run_meta.json`（`elapsed_s` 含全部口径回测）、`tables/*.csv`（组合/逐笔/相位/逐笔分布/基准/净值曲线）、`charts/*.svg`；另在 `research/` 根保留 `v61_report*.json/md` 最新副本 |
| `backtests/v61_charts.py` | 图表模块（纯标准库 SVG） | 单报告：相位/逐笔箱线 + 收益柱状（写入回测目录 `charts/`）；`--compare`：跨版本对比图 |
| `backtests/v61_dashboard.py` | **本地网页仪表盘生成器**（自包含 HTML，零外部依赖；**v6.1.7 热修④ 起支持导出完整回测数据**：全量 JSON / 指标 CSV / 曲线 CSV / 当前筛选逐股 CSV / 单股记录 JSON + 全量回测命令复制；**v6.2.1 组合净值曲线下方新增两张表**——组合指标表（每档总收益/年化/回撤/Sharpe/超额/交易/相位区间/荐股统计）与消融汇总表（最新 `ablation_v*/summary.json`：年化/胜率中位 + **IC1/IC5 中位数**、IC5 为正占比、牛熊中位，`collect_ablation` 收集；**v6.3.0 消融表新增「异动相似入选」列**）） | `research/dashboard.html`：研究净值曲线/指标对比/分布箱线 + GUI 单股回测（读 `research/gui_backtests/*.json`，旧口径记录标注作废）+ **每只股回测**（读 `research/perstock_backtest_v*/` 及旧 `reports/` CSV，搜索/筛选/排序/分页 + xlsx/CSV 链接 + 运行元数据；**默认勾选「排除事件股」**，卡片/表格剔除重组复牌/长停牌等不可交易收益）+ 明细文件链接；**默认展示最新「全期 + 新复权口径」批次**，`legacy`（2026-09-27 切换前）批次醒目提示；`backtest_v61.py` 跑完自动刷新 |
| `backtests/backtest_strategy_ablation.py` | 全对象消融（**12 信号 × 3 档**——v6.2.1 起研究池补齐 量比/LGBM、v6.3.0 补 异动·全市场相似 与 GUI 一致；每候选新增描述性 `ic1`/`ic5`（全样本 Spearman，仅展示不参与选型），`summary.modes[*].ic` 聚合 IC1/IC5 中位数与 IC5 为正占比；**v6.1.8 P1**：`map+chunksize` 批量提交 + `--workers` 默认 8→16，实测 7181 只 **509s → 373s（-27%）**；v6.3.0 起各 worker 首次调用需构建异动事件表 ~24s） | 版本化目录 `research/ablation_v<版本>_<时间戳>[_tag]/`：`per_stock.json`、`summary.json`、`run_meta.json`；根目录保留 `strategy_ablation_*.json` 最新副本（硬链接，兼容下游） |
| `backtests/stock_backtest_export.py` | **每只股回测导出**（信号+事件回测逐只汇总；`--mode tiers` 默认按三档选型分表，另有 保守/稳健/激进（单档固定风险参数）/cached；**v6.2.3：删除 backtest_signals+_bt_segments 双跑、非 composite 信号按算法缓存，实测 2.4 倍（6901 只 665s→223s）**；**v6.1.6 起与消融同引擎 `_bt_segments`**；回测主体为纯 Python 循环，**v6.1.6 ③ 起 `--workers`=多进程 `ProcessPoolExecutor` 并行进程数**，任务按股票拆分、参数/库路径 initializer 注入；**v6.1.8 P1**：`map+chunksize=20` 批量提交 + 默认 workers 4→8 + **4 档共用 1 次 ATR(14) 预计算** + **composite 算法 4 档共用 1 次 `_composite_precompute`**，实测 6898 只 4 档 **260s → 204s（-22%）**；**v6.2.3**：三档参数（原高风险强制逻辑随参数组删除）；**v6.1.6 ⑤ 起事件股检测**——单日复权|涨跌|>44% 或相邻K线间隔>90天（≈停牌>60交易日）记入「事件」列并计入 `run_meta.event_codes`；跑完自动刷新 `dashboard.html`） | 版本化目录 `research/perstock_backtest_v<版本>_<时间戳>/`：`每只股回测.xlsx`（**三档=3 个工作表** + 说明）、同名 UTF-8 CSV、`run_meta.json`（含 `adj` 口径标记）；`--out` 可指定；GUI「工具→数据工具」页同入口（留空=自动目录） |
| `backtests/tier_picks_from_ablation.py` | 从消融 per-stock JSON 逐只选三档（与 GUI `_pick_one_from_pool` 同口径；v6.2.3 过滤已删除档位的旧候选）；**v6.2.2 起另写 GUI 消融批量缓存** `research/ablation_gui_cache.json`（三档全量，与 `run_ablation` 同构），GUI 弹窗优先读它、读不到才本地重算 | 写进源消融运行目录 `tier_picks.json`（并合并 `run_meta.json`），根目录挂 `research/perstock_tier_picks.json` 与 `research/ablation_gui_cache.json` 最新副本；同时刷新 GUI 策略缓存（推荐档，meta `strategy:*`，5 日 TTL） |
| `backtests/bt_common.py` | **回测统一规范工具**：`new_run_dir` / `write_run_meta` / `link_latest` | 所有回测程序共用：`research/<kind>_v<版本>_<时间戳>[_<extra>][_<tag>]/` + `run_meta.json`（版本/时间/命令行/耗时/数据规模）+ 根目录最新副本（硬链接，跨盘回退复制） |
| `backtests/backtest_tiers.py` | 三档分段/逐年/参数敏感性 | `research/tiers_*.json` |
| `backtests/backtest_picks_v6.py` | 荐股逐笔（口径/区间/逐年） | `research/picks_v6_*.json` |
| `backtests/backtest_picks10.py` | **10 万元荐股组合回测（v6.2.0）**：IC 确认层 + 综合分 Top10、每只约 1/top 仓、调仓按档位节奏（稳健20/均衡10/激进10 日）、相位平均；`--capital/--top/--tier/--universe/--yearly` | `research/picks10_*.json` |
| `backtests/`（历史） | 因子/退出/横截面/激进双引擎等 | `research/legacy/results/*.json` |

### 4.2 报告流水线（单一权威链）
```
stock_gui.py（引擎：APP_VERSION / tier_eval.phase_anns / tier_picks_stats.rets）
   └─ backtests/backtest_v61.py ──▶ research/backtest_v<版本>_<时间戳>_<区间>/
        ├─ report.json / report.md / run_meta.json（版本/时间/区间/数据规模/耗时）
        ├─ tables/*.csv（tier_metrics / picks_metrics / phase_anns /
        │                picks_returns / benchmarks / equity_curves
        │                —— 箱线图与表格的数据源）
        └─ charts/*.svg（相位箱线 / 逐笔箱线 / 总收益柱状 / 逐笔均值柱状）
   └─ 同时写 research/v61_report*.{json,md} 最新副本 ──▶ README「回测报告」摘要表
   └─ 数字核验脚本（README/报告 ↔ JSON 逐项比对，须 0 不一致）
```
- README「回测报告」摘要表的每个数字都来自回测目录（详表在 `research/v61_report.md`）；
- 数据口径变动（如 `adjust` 重定基）会让同配置数字小幅漂移 → **重跑报告并同步 README**；
- **产物版本化（2026-09-26）**：每次回测自动建 `backtest_v{APP_VERSION}_{YYYYMMDD_HHMMSS}_{segment}[_tag]/`
  文件夹，报告/明细表/图表/元数据全在里面；`--run-dir` 可指定目录、`--out` 指定 research 根；
- **生成物防漂移（v6.1.5 热修⑦）**：`build_cli.py` 增加**锚点存在性检查**
  （缓存块/算法块/CLI 尾部锚点缺失时给出明确 SystemExit 而不是 `substring not found`）
  + 生成前 `compile()` 语法校验（原已有）+ tkinter 残留检查；锚点改动必须同步该脚本。
- **回测程序统一规范（v6.1.5，`backtests/bt_common.py`）**：所有研究/回测程序一次运行 =
  一个版本化目录 `research/<kind>_v<APP_VERSION>_<YYYYMMDD_HHMMSS>[_<extra>][_<tag>]/`，
  必写 `run_meta.json`（版本/时间/argv/耗时/参数/数据规模），根目录固定名挂「最新副本」
  （默认硬链接，跨盘回退复制）供下游脚本兼容读取；已套用：`backtest_v61`（既有）、
  `backtest_strategy_ablation`（ablation_v*）、`stock_backtest_export`（perstock_backtest_v*）、
  `tier_picks_from_ablation`（写进源消融目录）；`reports/` 只保留人类报告（清洗报告等）；
- **本地网页仪表盘（2026-09-26；v6.1.6 默认批次/口径标注；v6.1.7 横线说明）**：`v61_dashboard.py` 把回测目录的
  `report.json`（含 `tier_eval` 新增的 **`curve`/`curve_dates` 降采样净值曲线（≤600点/档）+
  主基准曲线** `bench_curve`）与 GUI 单股回测留档内联进单个 `research/dashboard.html`
  （Canvas 原生绘图：折线/柱状/箱线，支持对数轴与 hover），file:// 直接打开，无 CDN/服务器；
  v6.1.6 起**默认选最新「全期 + 新复权口径」批次**（避免默认落到 `val`/`bull` 分段而与
  README 不一致），`legacy`（2026-09-27 复权切换前）批次/单股记录/每只股导出在下拉与页内
  **标注「旧复权口径」且不参与默认选择**；新产物 `run_meta`/导出带 `adj="mul_qfq_sina"`
  标记（`backtest_v61._write_meta`、`bt_common.write_run_meta`、GUI 导出 JSON），
   不再依赖时间判断；`backtest_v61.py` / `stock_backtest_export.py` 结束自动调用
   （失败不影响产物）；GUI「导出回测」自动留档
  `research/gui_backtests/gui_<代码>_<时间戳>.json`（`_slim_gui` 降采样后内嵌）；
- **图表与版本对比（2026-09-25）**：报告带 `label`/`db_stats` 元数据；跑完自动出图到回测目录
  `charts/`；`--charts-only` 只补图不跑回测，`--compare all` 扫描同 segment 的历史报告做
  跨版本箱线/柱状对比（纯 SVG，无 matplotlib）。

- **净值曲线横线语义（v6.1.7 热修③）**：水平段 = 趋势闸门关闭 → 空仓持现金（相位平均下各相位按各自调仓日依次清仓），非无数据；曲线页已加横线说明，悬浮读数自动标注「空仓·闸门关」。核验：4 口径 × 4 档 195 处平段全部闸门关 0/N。

### 4.3 发布流程
1. `python build_client_zip.py` —— 生成 `dist/stock-analyzer-client-v<版本>-<日期>.zip`
   （GUI+CLI+插件+全量 `stock_cache.db`；**空 Key 模板 + 打包后 Key 自检**）；
2. `python upload_research_release.py --pack --tag v<版本>` —— 打包 `dist/research_v<版本>.zip`
   （自动排除 `legacy/` 与 `*.pkl`）；
3. `python upload_research_release.py --upload --tag v<版本> --asset ...` —— 创建/更新 Release 并上传
   （同名资产先删后传，幂等；Token 从 `git credential` 读取，不落盘）；
4. 标签对应 Release 资产：客户端包 + 研究包；>100MB 的逐对象明细随研究包分发，不入仓。

### 4.4 CLI 单文件生成机制（`build_cli.py`）

`stock_gui.py` 是唯一算法源（改算法只改它），`stock_predict.py` 为生成物
（勿手改）。`build_cli.py` 三步拼装：①抽出内嵌 SQLite 缓存层；
②截取算法主体（`QT_URL` 起至 `slice_view` 前止，不含任何 tkinter
代码——GUI 类在 CLI 中整体剔除）；③拼 CLI 专属导入与命令行入口
（`--tiers/--tiers-backtest/--picks-backtest/--research/--v4/--push` 等）。
生成物与 GUI 同版本号、同 ini（`stock_gui.ini` 配置段共享）、同
`external/` 适配层（需同目录）、同 `_data/` 缓存体系；改完算法后必须
重跑生成并 `py_compile` 双文件。客户端包由 `build_client_zip.py`
打包（GUI+CLI+插件+全量 DB，空 Key 模板且打包后全包扫描 Key/私有
模型自检），开源隔离由 `check_open_source.py` 把关（无 sm70x 模型/
数据/预测、无 API Key，326+ 文件扫描模式）。

### 4.5 版本链
`v6.1.9`（高风险档重做为新开发的高风险策略：板块轮动选股/闸门、大盘降权、宽止损暂不控制回撤）→ `v6.1.8`（高风险档=激进复制 + 打板 + MDD 止损）→ `v6.1.7`（新增高风险档）→ `v6.1.6`（18 策略综合荐股 + 仪表盘/回测口径统一 + 旧口径重跑）→ `v6.1.5`（回测产物版本化 + 复权口径切换 + 仪表盘）→ `v6.1.4`（热修：容灾/缓存/回测面板）→ `v6.1.3`（L2 消融对象 + numpy 加速）→ `v6.1.2`（ETF 四口径）→ `v6.1.1`（激进档对标科创50 / 主板激进重做）→ `v6.2.0`（荐股 IC 确认层 + 10 万组合回测）→ `v6.2.1`（基本面工具 + 仪表盘 IC/表格 + 消融重跑）→ `v6.2.2`（研究消融打通 GUI）→ `v6.2.3`（**三档重定名：稳健/均衡/激进，去「高风险」名；三工具性能优化**）
→ `v6.1`（标准回测 + AI/设置/搜索）→ `v6.0`（三档生产化 + 全库数据修复）→ `v5.0` → `v4.0.x`。

---

## 五、Web 端（弱化独立实现）

Pi 网站 `/`（浏览器 JS 自算）与 `/text`（服务端算）：
- 匹配：同样是 logret z-score + 欧氏距离 Top-K，但只有 L1 自身历史（无三级池）、无熔断；
- 预测：同样的加权分位区间法，锚今开；预测价位按板块涨跌停钳制（v6.5.2 热修②：
  T 日锚昨收、T+1 锚 T 日 P50 收；主板 10% / 创业板·科创板 20% / 北交所 30%，
  Web 端为精简口径，不处理上市首日等不设限场景）；
- 信号：MACD/KDJ/RSI 三维事件打点 + **方向交替与冷却过滤器**（与 GUI 一致，修复了历史上"只会买"的问题）；
- `/lite` 为老设备 ES5 降级版，同样应用交替过滤。
- 设计取舍：Web 端**不引用 GUI 代码**，是「同一思想的弱化独立实现」——为免安装、抗手机低算力。

---

## 六、下游 ai-quant 常驻模拟盘（独立仓库）

`ai-quant` 已于 **2026-09-25 拆分至独立仓库（公开）**：
<https://github.com/Languangxun/ai-quant>（本地 `本地 ai-quant 克隆目录`）。
账户与交易规则、实盘决策链、`/quant/` 状态页、休市日历、备份与运维等
细节均随该仓库维护（见其 `README.md`）；本仓库只保留**对接接口**与
**CLI 同源回测口径**。

### 6.1 对接接口

```
stock_predict.py（本仓库唯一算法源生成物，部署在 Pi ~/ai-quant/scripts/cli/）
   │ ① 缓存  scripts/cli/stock_cache.db（全市场日K·后复权，约 813 万根）
   │ ② 选股  daily_pick_score 多维评分 + 空头趋势闸门 + ST/退市过滤
   │ ③ 信号  _composite_signals（因果多维评分 + 冷却 + 风险参数）
   ├─▶ --push  → ~/ai-quant/memory/inbox/stock_<code>_<date>.json
   └─▶ build_cli.py 生成物 → 部署 ai-quant/scripts/cli/（选股/回测同源）
```

- `--push` 链路（`stock_predict.py` 内 SSH 推送）不变，收件箱仍在 Pi 的
  `~/ai-quant/memory/inbox/`；
- ai-quant 的选股/信号算法与本仓库 CLI **同源**，CLI 升级后需同步部署到
  Pi 的 `~/ai-quant/scripts/cli/`。

### 6.2 同源回测口径（实测留档）

- **信号**：T 日收盘生成，T+1 成交（默认收盘价，`--exec-px open` 可换开盘价）；
- **退出**：ATR(14) 跟踪止损 —— 止损位 `entry − atr_mult×ATR`，浮盈超过
  `trail_trigger` 后按 `最高价 × trail_ratio` 移动；跳空低开按开盘价成交；
  CLI 的 SELL 信号同样 T+1 执行；
- **组合**：同日多个 BUY 按评分降序择优，SELL 先执行释放资金与名额；
  逐日按收盘价估值（停牌/数据截止沿用最近收盘）；
- **基准**：等权全市场（逐日截面平均收益），区间与回测对齐；
- **数据**：`stock_cache.db` 全量（约 4860 只），默认区间 = 最早信号日
  ~ 多数股票仍有数据的最后一日，避免个别股票更新导致尾部样本稀疏。

实测（2020-02 ~ 2026-09，稳健档、5 只、收盘成交）：

| 股票池 | 总收益 | 年化 | 回撤 | Sharpe | 相对上证 |
|---|---:|---:|---:|---:|---:|
| 市值前 300 | +82.5% | +16.1% | -26.8% | 1.01 | +63.9pp |
| 市值前 1000 | +9.5% | +2.2% | -15.9% | 0.22 | -14.8pp |
| 沪深主板 | +17.2% | +2.5% | -31.3% | 0.25 | -13.1pp |
| 全市场 | +6.9% | +1.0% | -34.6% | 0.14 | -23.5pp |

**结论：信号边际集中在高流动性大市值股**；小市值噪声/涨跌停/费用拖累显著。
ai-quant 实盘候选默认按市值前 120 只扫描，与该结论一致；
`--limit/--boards` 可复现上表（详见 ai-quant 仓库 `backtest/results/`）。

---

## 七、变更索引

| 版本 | 主要变更 |
|---|---|
| **v7.8.1 修订 · Fuyao 多 Key**<br>（2026-12-26） | **Fuyao 备选 Key 池**：`[data] fuyao_api_keys` 多把 Key（env `FUYAO_API_KEY(S)` 合并），网络/429/4001 失败自动轮换（失败冷却、成功粘性），空数据码不轮换；设置同框多 Key、firstaid 取首把；CLI 重新生成 |
| **v7.8.1 修订 · 终端风格**<br>（2026-12-25） | **Qt 纯黑传统交易所风格 + 启动窗不置顶**：纯黑画布上做深灰分层/细钢灰边线/琥珀高亮 QSS（保留 ini 行情语义色）；`StartupSplash` 改 400×250 居中普通窗口，去掉全屏与置顶窗口类型 |
| **v7.8.1 修订 · 标签“+”**<br>（2026-12-25） | **Qt 标签“+”重排修复**：`_tab_plus_geometry()` 统一计算末标签右侧位置；标签文本刷新（`_refresh_chart_tab_title`）与标签栏 `Paint` 兜底触发重排，几何未变不重绘，修复「+」落入末标签内（`stock_qt.py`） |
| **v7.8.1**<br>（2026-12-20） | **一键依赖修复脚本**：新增 `setup_deps.py` + `setup_deps.sh` + `setup_deps.bat`（Win/Linux/macOS），创建/复用 `.venv` → pip 安装 `requirements-client.txt` → 镜像轮换重试 → import 自检，`--check/--skip-qt/--system/--venv`；随客户端包分发；`APP_VERSION=7.8.1`，CLI 重新生成 |
| **v7.8.0**<br>（2026-12-20） | **Qt Fuyao 盘面表格化**：涨停情绪/热股雷达/龙虎榜/异动监控四页由原始 JSON 改为结构化 QTableWidget（视图/榜单切换、统计摘要、双表/双页、双击打开主图、60s 缓存）；`APP_VERSION=7.8.0`，CLI 重新生成 |
| **v7.7.9**<br>（2026-12-20） | **Qt 会话持久化**：`[ui] qt_tabs/qt_tab_active/qt_rt_panel/qt_fy_tab` 保存并恢复标签页（图表布局/分屏/标的、工具页、首页）、右侧面板与 Fuyao 子页（含龙虎榜）；350ms 防抖 + closeEvent 落盘；`+` 垂直居中；`APP_VERSION=7.7.9`，CLI 重新生成 |
| **v7.7.8**<br>（2026-12-20） | **dock 独立窗口修复 + Chrome 标签“+”**：新增 `stock_launcher.py` 独立启动路由（直接分发 Qt/Tk，不再 gui 转 qt）+ `stock_gui.run_tk()`；Qt 设置 `applicationName/desktopFileName=stock-predict` 对齐 `StartupWMClass` 修复 dock 归组；标签栏 `+` 改为紧贴最后一个标签右侧并随增删/拖拽重排；`APP_VERSION=7.7.8`，CLI 重新生成 |
| **v7.7.7**<br>（2026-12-20） | **Qt 自动画线补齐 + 热力图重写/多图表**：自动线完整日期索引+裁剪、语义分色/图例/避让/历史疏密/两段式+会话缓存；热力图 squarified treemap 修复重叠并支持下钻/等面积/图例；工具页新增涨跌分布/领涨领跌/行业排行/行业气泡/热力矩阵 + KPI 卡片；`APP_VERSION=7.7.7`，CLI 重新生成 |
| **v7.7.6**<br>（2026-12-20） | **Qt 键盘精灵/标签补全**：全局按键搜索股票（代码前缀/名称子串、↑↓/Enter/Esc/点击、子控件浮层不抢焦点）；图表标签显示「布局名 · 代码 名称」并随加载/分析刷新；移除吞键的全局 Esc/Del QShortcut；`APP_VERSION=7.7.6`，CLI 重新生成 |
| **v7.7.5**<br>（2026-12-20） | **Qt 画线对齐 Tk**：方框工具/Ctrl+左键真正画 rect（半透明预览），右键拖拽直线、右键单击菜单；Esc 退出所有工具、Delete 撤销、方向键平移/缩放；铅笔右键完整画线菜单；主图菜单补折叠副图；加密/期货分钟图可画线；`APP_VERSION=7.7.5`，CLI 重新生成 |
| **v7.7.4**<br>（2026-12-20） | **Qt 字号再收紧 + 图表信息补齐 + dock 强制 Qt**：全局 8pt/自选 7pt/日志 8pt/图表坐标 7pt + 紧凑 padding；主图 MA/BOLL 图例 + T+5 + C:现价，量图 VOL(手)+5日均量折线，指标副图真正绘制并带 DIF/DEA/MACD 多空图例；信息行量比格式化、进度不截断；桌面 `.desktop` Exec 显式 `--renderer=pyside6`；`APP_VERSION=7.7.4`，CLI 重新生成 |
| **v7.7.3**<br>（2026-12-20） | **Qt 视觉对齐 Tk 高对比交易所风格**：9pt 中文字体 + 重写 QSS（纯黑底/1px 细边/加粗紧凑控件/勾号复选框/细滚动条）；隐藏 QMenuBar 但工具按钮保留完整菜单；顶栏改 Tk 同款 AI线/均线单钩子/BOLL/筹码峰/折叠副图；信息行独立、statusBar 隐藏；左右 GroupBox 侧栏 + 自选表四列红绿右对齐 + 三栏 18/64/18；`ChartWidget.fold_sub` 折叠副图纳入缓存 key；`APP_VERSION=7.7.3`，CLI 重新生成 |
| **v7.7.2**<br>（2026-12-20） | **Tk 新标签页悬浮修复 + 启动动画仿 Qt**：卡片 `pack_propagate(False)` 固定 88/92px 高度、Enter/Leave 延迟复查消除经过第三行按钮跳动/高亮闪烁；`AppSplash` 改纯黑全屏 164px 圆角 Logo+200×2px 进度条+280ms 淡入/320ms 淡出；`APP_VERSION=7.7.2`，CLI 重新生成 |
| **v7.7.1**<br>（2026-12-19） | **默认渲染改回 Tkinter**：`_configured_renderer` / 设置默认 `renderer=tk`，仅显式 `pyside6/qt/pyside` 才启动 Qt；Qt 完整界面保留可选（`--renderer`/`STOCK_RENDERER`/ini/设置切换）；`APP_VERSION=7.7.1`，CLI 重新生成 |
| **v7.7.0**<br>（2026-12-19） | **Qt 全功能/信息对齐 Tk**：信号胜率页净值/回撤曲线+11列交易明细表+筛选排序+方向切换+导出+自动重算+全部组合策略表；预测参考完整分区/表格/2位小数/市场状态行；关于页 smlogo+完整声明/作者；设置9页含交易融资/外部策略/sm70x/荐股；右侧原生插件（交易记录/模拟交易/价格提醒/仓位计算/市场时钟，数据文件互通）；盘口/数据表/基本面/数据工具/AI/多股同屏/策略工坊补齐；`APP_VERSION=7.7.0`，CLI 重新生成 |
| **v7.6.1**<br>（2026-12-19） | **Qt 配色/布局/性能修正**：Qt 从 ini `[ui]` 同步旧版主题色板（MA/BOLL 自定义色、涨跌方向），K线/网格/预测线/十字光标全部对齐旧版；自选池整行涨跌色；两行工具栏合并为单行紧凑工具栏（分屏菜单、矢量图标画线/撤销/自动画线/自动线眼睛开关），状态移入状态栏；`ChartWidget` 静态场景 `QPixmap` 缓存（悬停约 0.4ms/帧）；退出收敛后台线程；`APP_VERSION=7.6.1`，CLI 重新生成 |
| **v7.6.0**<br>（2026-12-19） | **Qt 启动动画 + 性能优化**：纯黑全屏启动页（圆角 Logo/细进度条/淡入淡出，克制 Mac 风），主窗最大化+F11；QPen/QBrush/QFont 缓存、拖拽/悬停 16ms 重绘节流（200根约2.5ms/帧）；`APP_VERSION=7.6.0`，CLI 重新生成 |
| **v7.5.99**<br>（2026-12-19） | **Qt 出K线提速**：首屏切换 `analyze(quick=True,defer_signals=True)` 快速 L1 秒出K线；`ProgressiveWorker` 流式 L2/L3 样本池实时更新预测/幽灵K线；`analyze_finish_signals` 后台补重信号；悬停 16ms 节流；代际校验防过期；`APP_VERSION=7.5.99`，CLI 重新生成 |
| **v7.5.98**<br>（2026-12-19） | **纯黑交易所风格 + Qt 功能补齐**：纯黑主题/红涨绿跌/金黄强调；底部运行日志、左侧今日行业指数栏、多市场自选切换、分时/分钟K、AI线/自动线开关、工具菜单三档/回测/ETF/quant/全量回测/仪表盘、Fuyao 热力图子页、自动消融策略应用；`APP_VERSION=7.5.98`，CLI 重新生成 |
| **v7.5.97**<br>（2026-12-19） | **完整 PySide6 GUI（默认）+ Tk 兼容可选**：`stock_qt.py` 完整主界面/图表/工具页/右侧栏/设置/快捷键/画线/AI/Fuyao/自选；QPainterPath 批量绘制、可见切片缓存、后台 QThread、轻 tick；默认 `pyside6`（缺库兼容 PyQt6，再回退 Tk）；设置/ini/`--renderer`/`STOCK_RENDERER` 可切回 Tk；`APP_VERSION=7.5.97`，CLI 重新生成 |
| **v7.5.96**<br>（2026-12-19） | **PySide6 渲染模式 + Tk 兼容可选**：新增 `stock_qt.py`（QMainWindow/QPainter K线/自选/摘要/后台分析线程/渲染切换菜单）；Tkinter 保持默认兼容；设置→外观「渲染模式」+ ini `[ui] renderer=pyside6|tk`，启动 `--renderer`/`STOCK_RENDERER` 覆盖，缺库/异常自动回退 Tk；Qt 使用 QPainterPath/可见切片/opaque paint 优化；`requirements-client.txt` 增 PySide6，CLI 重新生成 |
| **v7.5.95**<br>（2026-12-19） | **K线缩放放宽 + 未来留白拖拽**：日K显示根数 20~250→10~800（自适应步长/可读上限最小柱宽2px），分钟K最少5根；`slice_view` 支持 `pan<0` 右侧空白 `pad_right/n_slots`，拖拽/滚轮/键盘平移可越过最新K线留白（预测幽灵贴附最新不跳宽），十字光标/数据表/画线未来区安全跳过；`APP_VERSION=7.5.95`，CLI 重新生成 |
| **v7.5.94**<br>（2026-12-19） | **工具拆顶层标签页 + 新标签页启动页**：取消工具单标签+内嵌 Notebook，7 个工具各自为顶部标签（可切换/拖拽/关闭/复用）；`+`/`Ctrl+T`/工具栏「工具」打开 桌面行情式新标签页（超级图表/新建图表+工具卡片）；统一标签槽 `chart/tool/home` 混排与持久化；拖拽限制条内、拖出即取消不飞出；`APP_VERSION=7.5.94`，CLI 重新生成 |
| **v7.5.93**<br>（2026-12-19） | **标签拖拽**：去掉 ‹ › 箭头，标签拖拽排序（插入指示线+边缘自动滚动+任意位移落位），空白处拖拽平移标签条；滚轮/快捷键/中键关闭/右键菜单保留；`APP_VERSION=7.5.93`，CLI 重新生成 |
| **v7.5.92**<br>（2026-12-19） | **行情图表式标签页**：标签条 Canvas 横向滚动+箭头/滚轮（+、工具固定）；活动标签强调线/悬浮；文本改为布局名·标的并修复改名不显示；双击就地重命名、中键关闭、右键重命名/新建/左右移/关闭组；Ctrl+T/W/Tab/Shift+Tab/F2 快捷键（输入框不抢键）；标签记忆 `active_pane` 并持久化；`APP_VERSION=7.5.92`，CLI 重新生成 |
| **v7.5.91**<br>（2026-12-19） | **运行速度 + UI 逻辑优化**：`stock_store.DBRouter` 线程本地复用 DuckDB 连接（100 次查询 2.5s→77ms）；`duck_owner` 热路径免锁；分屏 tick 按 pane 独立 busy+代际校验、仅时间变化不整图重绘；渐进样本池按 res 归属+代际号修切股卡基础预测；AI 事件轮询单定时器自适应 250/900ms；`_switch_rt` 安全降级；行业/指数刷新 busy 守卫+市场校验；`_ROWS_CACHE` 逐出最旧；`APP_VERSION=7.5.91`，CLI 重新生成 |
| **v7.5.90**<br>（2026-12-19） | **消融默认 quant**：`LOCAL_ABLATION` 默认 `False`（ini 缺失 `local_ablation` 回落 0），默认仅消费 quant/导入结果，本地消融需显式开启；README/ARCHITECTURE/CHANGELOG 补齐 v7.5.87~89 说明并把个人路径/私有服务地址改为通用配置/占位符；`APP_VERSION=7.5.90`，CLI 重新生成 |
| **v7.5.89**<br>（2026-12-19） | **消融策略自动选择**：设置→消融策略选择新增「自动选择」（`[predict] ablation_view=auto`），新增 `pick_auto_ablation(abl)` 按 recommend→风险偏好/auto→验证年化最高选档，`_show_strategy_result` 自动落策略缓存并重分析（免弹窗/弹表）；`_auto_reablation`/指数推荐统一复用；`APP_VERSION=7.5.89`，CLI 重新生成 |
| **v7.5.88**<br>（2026-12-19） | **DuckDB 多进程锁冲突修复**：`stock_store` 增 `stock_cache.duckdb.lock` 进程单写锁（flock/msvcrt），首个进程拥有 DuckDB，其余进程 `router()` 自动回退 SQLite `daily_bars` 兼容表并提示 PID（不再弹 `Could not set lock` IO Error）；旧版占锁时中文提示并回退；`duck_status` 增 `mode`；迁移脚本被占用时退出提示；`APP_VERSION=7.5.88`，CLI 重新生成 |
| **v7.5.87**<br>（2026-12-19） | **AI Agent 接入 Fuyao 新数据**：新增 `get_market_heatmap`/`get_industry_strength`/`get_limit_overview`/`get_hot_radar`/`get_dragon_tiger`/`get_watchlist_anomaly` 6 工具（紧凑输出+短缓存，未配 Key 明确不可用），`get_market_overview` 附 `fuyao_panorama` 摘要，`AIAgent` 增 `on_watchlist` 回调，首轮提示补充调用场景；`APP_VERSION=7.5.87`，CLI 重新生成；3.9 节同步 |
| **v7.5.86**<br>（2026-12-19） | **工具页内嵌标签页 + 热力图/行业强度/多股同屏大图标签 + Fuyao 盘面优化**：主界面 `_tab_bar` 右端新增「工具」标签（与图表布局标签并列，`_center_view` 切换，不再弹独立 Toplevel；`open_tools(tab=...)` 直达/复用/懒构建；数据工具/策略工坊适配 Frame）；工具页新增三个图表子页：热力图（squarified 矩形树图，当日 Fuyao 全市场快照并行 6 页 / 5日·20日本地完整日K窗口，行业下钻/悬停/双击主图/摘要卡/渐变图例）、行业强度（气泡散点 + 20日 z-score 热力带 + 归一化曲线 + Top20 成分股）、多股同屏（1/2/4 屏日K+MA5/20+量，十字光标/滚轮缩放/分页）；右侧栏 Fuyao 盘面新增紧凑热力图（大图按钮直达）；原有 4 页加列头排序、热股排名走势折线图、切周期/榜单强制刷新、异动筛选与响应式换行；清理第三方平台字样；`APP_VERSION=7.5.86`，CLI 重新生成 |
| **v7.5.85**<br>（2026-12-19） | **默认 DuckDB 行情库**：`daily_bars` 迁到 DuckDB 列存表（`data/stock_cache.duckdb`，主键 code,date）；`db_conn` 返回 `stock_store.DBRouter` 按SQL路由（daily_bars→DuckDB，其余→SQLite；duckdb缺失自动退回SQLite）；2600万行迁移86.4s、3.99GB→2.66GB；实测 `GROUP BY code MAX(date)` 4508ms→90ms、`COUNT(*)` 1250ms→31ms、`LIKE 'sh%'` 1269ms→15ms、单股读13ms→22ms；新增 `stock_store.py`/`tools/migrate_bars.py`、`duckdb>=2.0`、`data/` 入 .gitignore；`APP_VERSION=7.5.85`，CLI 重新生成 |
| **v7.5.84**<br>（2026-12-19） | **Fuyao 首选源 + 前复权写库事故修复**：Fuyao 提为 A股 K线/快照/批量快照首选（未配 Key 自动跳过）；修复同花顺前复权整段替换后 `adjust.k` 残留导致 K线显示价错位（sh605499 62.48 vs 117.64）——同花顺源强制 k=1、`_sync_adjust` quote_cache 兜底、`get_daily` 缓存命中缩放自检（偏差>2% 强制重拉/失败就地修 k）、远端更旧不覆盖、整段替换后失效 `_ROWS_CACHE`；批量修复 21 只错配股；Fuyao 最佳实践 4 页签迁移到右侧栏「Fuyao盘面」；`APP_VERSION=7.5.84`，CLI 重新生成 |
| **v7.5.83**<br>（2026-12-19） | **Fuyao 最佳实践盘面**：工具窗新增「涨停情绪 / 热股雷达 / 龙虎榜 / 异动监控」4 标签页（懒加载+刷新+双击分析）；涨停统计/三池/连板天梯（周末用 trade_date 回补）、热股+飙升榜+选中股20日排名走势、龙虎榜全部/机构/游资榜、自选股快照+异动原因+严重异动监控；新增 5 个并行数据函数；`APP_VERSION=7.5.83`，CLI 重新生成 |
| **v7.5.82**<br>（2026-12-18） | **Fuyao 提速 + 国内期货兜底**：`_http_get` 支持 `min_interval`（Fuyao 0.06s）；快照分片并行（最多4并发/400代码，混合类 487→289ms）、A股日K与新浪因子并行（389→248ms）；`_fetch_fuyao_fut_daily` + 主连映射缓存作国内期货 quant/新浪/Yahoo 全灭后的末位兜底；明确 Fuyao 无港股/美股个股行情；`APP_VERSION=7.5.82`，CLI 重新生成 |
| **v7.5.81**<br>（2026-12-18） | **Fuyao 可选行情源**：不内置 Key（`FUYAO_API_KEY` / ini `fuyao_api_key`，留空不启用）；`_fetch_fuyao` A股不复权×新浪因子/ETF前复权/指数不复权日K源（内置源链尾+自定义类型 `fuyao`）、`_fetch_quote_fuyao/_batch_fuyao` 快照兜底；设置→数据源 Key/Base URL、`aicubes.cn` 国内直连、firstaid 体检；`APP_VERSION=7.5.81`，CLI 重新生成 |
| **v7.5.76**<br>（2026-12-12） | **选股风格 + 双因子自动切换**：sm701_quality 新增六风格（各 Top5，h10 rank 混合）+ `_features_at` 复权基统一；单股消融训练段 sm701 IC≥0.10 自动切「sm701+其他优胜」双因子（60日块 walk-forward 动态权重，embargo=H 防前视）；`APP_VERSION=7.5.76`，CLI 重新生成 |
| **v7.5.75**<br>（2026-12-12） | **sm703 文本伪调用兜底 + 本地输出放开**：`_salvage_text_tool_call` 解析文本形式工具调用（`draw_lines [...]`/函数式/裸画线 JSON/sm703 原生 `draw_lines` 序列协议/句子数字提取）并按真实工具执行；重试指令改死模板+只输出 JSON；localhost 路由 max_tokens 8192（工具轮配 300s 下限、已画线后收尾收窄 2048）；输出清除模板控制符残片；`APP_VERSION=7.5.75`，CLI 重新生成 |
| **v7.5.74**<br>（2026-12-12） | **v4 预测缓存 HMAC 防伪造（并行合入）**：`research/v4_preds.pkl` 改 HMAC-SHA256 校验后才 unpickle（密钥 `~/.config/stock-analyzer/v4_cache_key` 600、边车 `.hmac`），失败/缺失自动重算，未改因子/模型逻辑 |
| **v7.5.73**<br>（2026-12-12） | **审计修复批**：①期货 `_market_today` 交易日映射致夜盘实时bar不出→改回自然日（交易日口径仅 `_market_last_expected`）；②图标 Enter/Leave 被 _bind_tip 后绑冲掉致 hover 失效→先 tip 后 add=True 追加+Leave 清按下态；③AH 配对缓存加 stocks 内容签名自动失效；④画线重试已有 ai-lines 块时跳过；⑤`_draw_minute_view` 拖拽守卫；`APP_VERSION=7.5.73`，CLI 重新生成 |
| **v7.5.72**<br>（2026-12-12） | **标签页关闭修复**：关含首 pane 的标签页会连带销毁其帧内 sash，`_layout_panes` 抛 TclError 中断标签条重建（关不掉）；`_ensure_sashes` 存活自检+grid 内层帧重建、`_close_tab` 先换活动 pane 再布局+索引跟随、 `_apply_fold/_row_hw` 销毁守卫；附带画线重试触发放宽（问题含画线/形态关键词）+真实价格区间注入+describe/重试落日志；`APP_VERSION=7.5.72`，CLI 重新生成 |
| **v7.5.71**<br>（2026-12-12） | **新增 A/H 溢价消融候选**：`_sig_ah_premium`（溢价=A(CNY)/0.92/H−1 近120观测 z 越±1σ，港股低溢价买入/A股镜像）进 GUI 消融池、信号胜率、主分析与研究 gens；配对由 stocks 名称归一唯一匹配（去括号/尾缀/中国前缀/行业词，优先 hk0xxxx 标准代码破双份），实测 105 对（平安/工行/中移动等），无配对恒空落选；3.8 节同步，`APP_VERSION=7.5.71`，CLI 重新生成 |
| **v7.5.70**<br>（2026-12-12） | **微型看图模型 + sm703 放开输出与必画线**：主模型无原生视觉时由本地视觉小模型（默认 qwen2.5vl:3b）读图转文字再注入文本主模型（失败回退纯文本+状态提示）；本地路由自动 max_tokens=8192/温度≤0.2，Modelfile num_ctx 2048→8192；带图工具轮漏调 draw_lines 自动补一轮强制重试；3.9 节同步，`APP_VERSION=7.5.70`，CLI 重新生成 |
| **v7.5.69**<br>（2026-12-12） | **图片 RAG（经典形态参考图）**：自带《金融市场技术分析》PDF 提取 16 张标准形态图入 `knowledge/images/`+`index.json`；`_pattern_image_search` 检索（标题/关键词加权+词法，弱命中过滤）；AI 侧栏带图时参考图随 K 线图多图附件发多模态模型对照判读，`search_pattern_images` 工具 + 提示【形态参考图】段；3.9 节同步，`APP_VERSION=7.5.69`，CLI 重新生成 |
| **v7.5.68**<br>（2026-12-12） | **全量历史箱体扫描补齐**：`_detect_zones` 方法 5 全窗扫描（固定窗口 20~180 根、5%/95% 分位箱边、三等分覆盖≥60%、中线穿越≥3、双边独立触及波次≥2、收盘含纳≥80%、宽≤25%），不再依赖现价水平位，上限 12 个与 GUI 同步（歌尔 6 箱连续覆盖 2025-04→2026-12）；3.17 节与 README/CHANGELOG 同步，`APP_VERSION=7.5.68`，CLI 重新生成 |
| **v7.5.67**<br>（2026-12-12） | **对冲知识库 + 提示词提醒 + 分钟画线修复 + 嵌套箱体**：①`knowledge/18_hedging.md` 改写自 Hull《期权、期货及其他衍生产品》/Hull & White/Johnson·Ederington/中信套保专题/中金所办法（基差、最小方差对冲比、交叉对冲、四原则、股指与期权实务、MV Delta、MG 流动性教训），RAG 同义扩展加对冲词条；②`AI_HEDGE_HINT` 注入系统提示（持仓风险/相关其他股时提醒对冲工具与代价）；③加密 5 分画线根因修复（tick/分钟刷新在拖拽中不再整图重绘）+ 分钟自适应精度/密 bars 自由 x + 存档 `.bak`；④箱体去重阈值 0.35→0.7 保留嵌套小箱；3.9/3.13/3.17 节与 README/CHANGELOG 同步，`APP_VERSION=7.5.67`，CLI 重新生成 |
| **v7.5.66**<br>（2026-12-12） | **sm703 自带 + 拉起修复 + 全量历史箱体**：①权重拷入 `models/sm703/` 本机自带（1.1GB 超 GitHub 100MB 不入 git，`*.gguf`/`/models/` gitignore），`tools/setup_sm703.py`+`tools/Modelfile.sm703` 一键导入 Ollama 验证；②修冷缓存竞态（`_ai_route_for_model` 空缓存同步补拉再路由）+ thinking 参数按目标接口门控 + reasoning/reasoning_content 双读，实测冷路由命中本地 Ollama、聊天正常；③`_detect_zones` 方法 4 全量历史箱体（收盘含纳切段，段长≥20/含纳≥85%/双边触及≥2），去重改价位+时间双重叠、`_AI_MAX_ZONES` 1→8 与 GUI 同步，预览即带箱体；3.9/3.17 节与 README/CHANGELOG 同步，`APP_VERSION=7.5.66`，CLI 重新生成 |
| **v7.5.65**<br>（2026-12-12） | **量图均量线改移动平均线**：`_draw_vol` 的「5日均量」由全窗恒定水平虚线（单常数）改为逐根后向 MA5 移动平均折线（橙色实线，含当根，窗口含 None 时断段），标签标注最新 MA5 值；纯显示层，量比/信号口径不变；3.13 节与 README/CHANGELOG 同步，`APP_VERSION=7.5.65`，CLI 重新生成 |
| **v7.5.64**<br>（2026-12-12） | **顶栏画线工具 + 自动线长周期可读性 + 分钟画线 + 期货源完善**：①手动画线顶栏化——`_icon_glyph/_icon_button` 用 Canvas 矢量绘制铅笔/直线/水平线/方框/撤销/清空/自动/眼睛（无 emoji，32px 重画+按下态），宽屏工具栏新增完整图标组、紧凑模式保留铅笔直达入口，原文本控件移除；②**按下即用持久工具**——修根因双 bug（`_mk_menu` 未定义 + `_bind_tip` 的 `<ButtonPress-1>` 冲掉图标命令绑定），`_arm_draw_tool` 按下启用、连续画线、Esc/再点退出、点其他直接切换，铅笔左键直达直线/右键菜单；`hline` 锁定起点价格以 `kind="line"` 两端同价保存（兼容 `user_drawings.json`），图表 `Delete` 撤销（pane 同步）；③手动画线端点/方框增加价格与区间标签；④`_draw_auto_lines` 语义分色（支撑=跌色/压力=涨色/趋势=金/通道=紫/区间=蓝）、最近支撑压力加粗、左上角图例、标签避让、破位引线、区间淡点阵，自动画线改默认 400 根长周期两段式懒加载（1 轮预览即显→3 轮精修擦除重绘，`_auto_gen` 防过期）；⑤分钟图画线对加密/期货开放（`_minute_draw_ctx` + stamp/序号锚点 + `代码@周期` 分桶，A股/港美分钟仍禁）；⑥期货数据源：国内连续合约新增新浪日K（`getDailyKLine`）+`nf_` 报价竞速、期货交易日口径（夜盘计下一交易日）、quant 分钟K、量比 480 时段、firstaid 期货体检套件；⑦箱体含纳率校验（≥85% 后缀段+双边触及，假箱不画）+历史疏密（近端 45 根外只画箱体与跨度≥40 根的大趋势线）；⑧开源学习优化（学 pytrendline/EasyQuant/bottrade-spot：热循环斜率截距预计算 1.8×、枢轴按簇均值聚类，200 只消融守住率 +1.4pp）；2.0/3.13/3.17/3.18 节与 README/CHANGELOG 同步，`APP_VERSION=7.5.64`，CLI 重新生成 |
| **v7.5.63**<br>（2026-12-12） | **README 同步 + 版本号补齐 + sm701 精选生产流动性池**：①README 同步至 v7.5.63（选股验证三臂 mf/dps/sm701 与权重 walk-forward 摘要、quant 消融 quant 优先 + 3 次失败回退、指数成交量单位修复、数据与缓存实测 2796 万根/11,015 代码、已知局限第 16 条）；②`APP_VERSION` 7.5.55→7.5.63（v7.5.56~63 提交未同步；关于页 2026-12），`stock_predict.py` 重新生成；③`external/sm701_quality.py` 生产模式加流动性池（近 40 日日均额 ≥5000 万且 ≥15 根，与选股层 amount20 同口径，`--validate` 不受影响）；3.4 节与 README/CHANGELOG 同步 |
| **v7.5.50**<br>（2026-12-06） | **sm701精选(1205)**：`external/sm701_quality.py` 独立引擎（1205 生产三模型 h10 排序 Top5 / 持有 10 日 / 周度调仓；可执行/流动性/ST/涨停/整手过滤，不做趋势/低波主观过滤）；荐股页新增强制前向验证行（2024+ 年化/MDD/10日胜率/超额/分年）；GUI 后台线程跑全市场评分，输出 `reports/sm701_quality_picks.json/.md`；`APP_VERSION=7.5.50`，CLI 重新生成 |
| **v7.5.80**<br>（2026-12-13） | **技术文档扩写**：新增 3.19 外接算法深度（模型工厂/特征/概率融合/加密日线修复）、3.20 风格公式+双因子数学口径、3.21 指标与信号发生器全表、3.22 回测引擎口径全表、3.23 缓存与性能体系、3.24 启动动画实现，及 4.4 CLI 生成机制（版本链顺延 4.5）；纯文档，本行与 3.19-3.24/4.4 同步 |
| **v7.5.79**<br>（2026-12-13） | **加密日K日线模型 + 回测数据刷新**：`sm701_prob_map` 取消小时概率覆盖/兜底（无落盘时非 cn 单股全段日线复算）、`_sm701_live_one` 补 micro 特征（非 cn 模型 60-80 特征不再全跳过）；README 回测报告按 2026-12-13 批次全节重写（含等权基准/逐年/sm701风格验证）；`APP_VERSION=7.5.79`，CLI 重新生成 |
| **v7.5.78**<br>（2026-12-13） | **荐股提速**：tier 面板 pandas 填充+`_data/tier_panel_v1.npz` 磁盘缓存、60日β cumsum 向量化、验证特征按日共享、GUI 验证变体收窄（默认三+当前风格）、sm701 验证/补算结果落盘缓存；三档 190s→冷50s/热6s、sm701 258s→冷~65s/热8s；`APP_VERSION=7.5.78`，CLI 重新生成 |
| **v7.5.77**<br>（2026-12-13） | **启动页呼吸式**：`AppSplash` 重做（520×340）——旋转光环改 Logo 五档呼吸缩放（PIL→内存PNG→`tk.PhotoImage(data=)`，绕开无 ImageTk 环境）+ 三圈光晕扩散渐隐 + 窗口 `-alpha` 0.90~1.0 呼吸 + 呼吸横条/省略号；底部 powered-by 行距底 34px、smlogo 平滑 40px 高确保可见；关闭加 ~180ms 淡出（`fade_out`）；`APP_VERSION=7.5.77`，CLI 重新生成 |
| **v7.5.41**<br>（2026-12-06） | 启动动画改全窗口覆盖层（alpha 0.97/topmost），先绘制再加载，首帧后关闭，最短 900ms |
| **v7.5.40**<br>（2026-12-06） | 启动动画延至首帧渲染完成（idle+150ms）；数据池 8→12、实时池 2→3；动画期间暂停预取 |
| **v7.5.39**<br>（2026-12-06） | 启动动画（iOS 圆角 logo/旋转光环/powered by sm701，加载完成销毁）；pane 标题栏副图指标下拉 + 指标名单击松手弹菜单；本地库 SWR 秒开 |
| **v7.5.38**<br>（2026-12-06） | **指标菜单单击 + 本地库 SWR**：副图指标名单击弹菜单；多市场日K本地库落后时立即返回+后台补最新（`_MKT_SWR` 防抖 10min），HK/US 本地库秒开；pane 启动错峰 0.2s |
| **v7.5.37**<br>（2026-12-06） | **标签页/分屏 TV 化 + 菜单热修**：标签条活动高亮/代码+名称/×关闭/关闭其他；4 屏默认自选前四自动加载；每 pane 独立 `ind_name` 副图指标；右键菜单去 `grab_release`（可点外部关闭）+ `selectcolor` 高对比对钩 + Esc；工具栏纯汉字「分屏」「画线」 |
| **v7.5.36**<br>（2026-12-06） | **分屏热修 + AI Agent 升级**：①四屏溢出/重叠热修（pane 行权重+sticky）、新 pane 空标的防重复分析、悬停提示延迟+自动消失；②AI 新工具 `open_stock`（切换任意标的 K线页）/`get_order_book`（盘口五档）/`get_market_overview`（涨跌停家数 `market_limit_stats` + 涨跌家数 + 板块前/后三 + 指数 + 简报）；③画线 levels/segs/notes/zones 全支持并实测落图；3.9/3.18 节与 README/CHANGELOG 同步 |
| **v7.5.35**<br>（2026-12-06） | **分屏标签页（行情图表式）**：图表上方布局标签（新建/重命名/关闭，`ini [ui] chart_tabs` 持久化）；1/2/4 分屏在工具栏 ⊞ 图标与 `Ctrl+1/2/4`；每 pane 独立标的/缩放/画线/分时/分析（`PANE_ATTRS` + `_pane_ctx` 上下文交换、事件按 widget 路由、`run_gen` 防过期回调、tick/自动刷新逐 pane）；侧栏/AI/数据表格跟随活动 pane；修复分屏 pane 画线绑定缺失（右键直线/Ctrl+方框/Esc），工具栏新增 ✎ 画线图标（悬停显示手势快捷键，撤销/清空）；3.18 节与 README/CHANGELOG 同步 |
| **v7.5.34**<br>（2026-12-05） | **纳斯达克 23/5 交易提前准备**：`ini [predict] us_235=auto/1/0`，auto 到 2026-12-06 21:00 ET 自动生效；美股时段改 ET 精确窗口（周日21:00→周五20:00、20:00-21:00 维护暂停、03:55-04:00 切换暂停）；六阶段标注（夜盘·计下一交易日等）；夜盘不合成日级 live bar（tick/1分K 仍实时）；美股 live bar 日期按 ET 交易日修复跨北京零点错一天；`test_us235.py` 边界单测；2.1b 节与 README/CHANGELOG 同步 |
| **v7.5.33**<br>（2026-12-05） | **CLI 生成物 import 回归修复 + 港股上行概率直取 sm701**：①`build_cli.py` AI 客户端块结束锚原为 `class App:`，把 GUI 专属 `_load_sm_brand_logo`/`_EmbedWin`（tk 引用）混入生成物致 import 期 NameError；改锚 `def _load_sm_brand_logo` 并加 `tk.`/ImageTk 残留检查；②港股 sm701 接入时 T+1 上行概率取其 h1 概率（带概率日期标签），OHLC 区间仍 analog，A股不受影响；`APP_VERSION=7.5.33`，`stock_predict.py` 重新生成；3.2 节与 README/CHANGELOG 同步 |
| **v7.5.31**<br>（2026-12-05） | **自动画线优化（上网学习 LuxAlgo/Metrify/EXCAVO/MQL5 R² 方法 + 200只 walk-forward 消融验证）**：①漏转折补点（zigzag 同类枢轴间反向极值，守住率 +1.0pp 两样本稳健，默认开）；②破位幽灵线——近15根内有效破位的优质趋势线虚线保留+角色反转（支撑→压力）+破位日放量/缩量 warning 标注；③周线 HTF 枢轴与贴合度/R²/影线刺穿评分+OLS双拟合实现但消融不稳健/略负→默认关（use_htf/use_missed/use_fit 开关保留）；验证框架 `backtests/backtest_autolines.py`（截断 t=n-20 严格样本外：水平位守住率+趋势线外推尊重率+幽灵线反转尊重率），基线快照 autolines_baseline.py；最终 200只：守住率 0.3812→0.3911、尊重率 0.7050→0.7080；`APP_VERSION=7.5.31`，`stock_predict.py` 重新生成；3.17 节与 CHANGELOG 同步 |
| **v7.5.30**<br>（2026-12-05） | **排版重构**：①默认筹码峰/BOLL 收起、均线只开 MA5/20/60；②五大指数并入左侧「今日行业」面板顶部（修复 v7.5.29 指数条与分隔条 grid 行冲突；指数刷新走 `_run_rt` 实时池）；③设置内嵌右侧栏——`_EmbedWin` Frame 适配器伪装 Toplevel API，1900 行设置代码零改动复用，设置页右栏自动加宽≤900px，保存/关闭销毁面板切回预测参考（小屏保留独立窗口）；④工具栏删根数/副图/分时指标下拉与 MA/BOLL/筹码打钩——右键副图=指标切换菜单（日K13/分时6），右键主图单击=显示开关菜单（拖拽≥3px 仍为画线）；`APP_VERSION=7.5.30`，`stock_predict.py` 重新生成；3.13 节与 README/CHANGELOG 同步 |
| **v7.5.29**<br>（2026-12-05） | **面板可调可折叠 + 分时指标 + 加密1分K实时修复 + 网格背景 + sm703 路由**：①图表区 5 行 grid + 拖拽分隔条 1:1 调高（minsize+weight+画布请求高三同步）/双击折叠副图；自选池/右侧栏横向分隔条调宽/双击折叠自选池；尺寸持久化 [ui] panel_h/wf_width/rt_width；②分时指标下拉 MACD/KDJ/RSI/ADX/CCI/WR（完整窗口算再切片，量比保留下区）；③加密1分K不动根因=_BG_EX 2 worker 被启动慢网络任务占满→新增实时专用池 _RT_EX（tick/分时/盘口），_BG_EX 提 4；加密1分默认 240 根视野；降级缓存标 stale+状态栏警示；④主图/量图/副图日期刻度处加纵向网格线（GRID_C 虚线）；⑤sm703 裸模型名经聚合缓存自动路由到本地 Ollama（此前发往主接口报模型不存在），AI 侧栏启动后台聚合模型；`APP_VERSION=7.5.29`，`stock_predict.py` 重新生成；3.13 节与 README/CHANGELOG 同步 |
| **v7.5.28**<br>（2026-12-05） | **全市场盘口 + 行情图表式 UI + 4 新插件 + AI 多接口列表**：①盘口全市场——加密币安 depth 五档（OKX 兜底）/期货新浪 nf_ 多档/港美腾讯五档位（休市如实提示）；修复 normalize_code 市场模式吞 sh/sz/bj 显式前缀 bug；②UI——光标锚定滚轮缩放、键盘手势（←→平移/↑↓+-缩放/Home 回最新）、自选池多列行情表（代码/名称/现价/涨跌%）、右侧栏新增「数据表格」面板（视野 OHLCV 同步）；③新插件×4——模拟交易（分市场账户/一键现价买卖/持仓浮盈净值/费率）、价格提醒（≥≤目标价 tick 触发弹窗响铃）、仓位计算（风险定仓+R:R）、市场时钟（五市场时段+倒计时）；④AI 多接口——ini [ai_providers] 列表（自动迁移 deepseek+ollama）、设置「接口列表…」管理窗（增删改/设为当前/测试）、模型下拉聚合全部接口 /models（接口名/模型ID 自动路由 base+key，`_ai_route_for_model` 中心化）、显式路由不切备选；`APP_VERSION=7.5.28`，`stock_predict.py` 重新生成；3.5/3.13 节与 README/CHANGELOG/PLUGIN_API 同步 |
| **v7.5.27**<br>（2026-12-05） | **期货/加密/美股两机协同拉取 + 行情图表式实时K线**：①quant 侧新增 `/api/live?code=`（`quant_live_api_patch.py` 部署脚本）——读 `intraday_all.db` 5分钟采集快照，>8s 且开市按市场多源链单标的按需补拉（腾讯港美/新浪期货/币安vision·OKX），闭市回旧快照+closed，3s 防抖+锁；②本机 `fetch_market_daily/quote` 改 `_race_sources` 并行竞速（quant+币安/TD/Yahoo 同时拉，首个有效即用，`cancel_futures` 不等慢源；quant 3连败熔断120s；快照 prefer=quant-live grace2.5s 保实时性）；③`_fetch_quant_live`（crypto time=UTC、prev 缺失用日K兜底）；④实时K线：`_market_live_session` 各市场时段（crypto 7×24/港/美 21:30-05:00/期货夜盘），`_tick_quote_ttl` 时段内 3s，analyze 实时bar门控按市场（修复旧版 A股 9:30-15:00 套所有市场致美/期夜盘无实时bar），`_tick_done` 用快照真实 OHLC/量原地更新蜡烛+量柱，`market_phase_text` 多市场时段标注；`ini [predict] live_chart=0` 可关；实测日K 0.8~1.9s、快照 quant-live 秒级 tick；`APP_VERSION=7.5.27`，`stock_predict.py` 重新生成；2.1/2.1b 节与 README/CHANGELOG 同步 |
| **v7.5.26**<br>（2026-12-05） | **多维评分优化（800只×三档回测验证落地）**：新增 `backtests/backtest_composite_opt.py`（与消融同引擎同切分，训练段 rank 选型/验证段配对确认，13 变体）；胜出 `rsi_mom_no_kdj` 落地——`IND_W["KDJ"]=0`（剔除 KDJ 维度）、`_composite_signals` RSI 默认改动量口径（与 GUI v4.0.1 对齐，`rsi_mode="revert"` 仅研究复现）；训练 PF 1.36→1.49（稳健）/1.39→1.44（激进）、均回撤 -20.8%→-18.8%，验证段三档配对净胜 422/376、425/373、410/388；`daily_pick_score` 0 权维度不列理由、综合评估面板 0 权维度整行剔除；研究参数 `w_override`/`rsi_mode` 保留；修复研究脚本 forkserver 丢 mode/默认口径两处 bug；`APP_VERSION=7.5.26`，`stock_predict.py` 重新生成；3.3 节与 CHANGELOG 同步 |
| **v7.5.25**<br>（2026-12-05） | **消融改本地计算 + 副图图例颜色修复 + 新增 8 副图指标**：①ini `local_ablation=1`+`ablation_sync=0`，`load_research_ablation()` 该模式下不消费 quant 缓存 → 每股本地 `run_ablation`（真实笔数/训练期/牛熊评分）；②`_ind_legend` 分段着色图例（数值=线色、状态随多空 UP/DOWN 变色；修复 ADX 色名与线色不符、固定 TITLE_TXT 不变色），十字光标读数显式分发（修复 ADX 错显示 RSI）；③副图 5→13：CCI/WR/BIAS/OBV/MFI/ROC/PSY/ATR 复用 `_st_ind_*`，`_EXT_IND` 配置表 + `_draw_ext_ind` 通用绘制（参考线/状态标注/轴左距），`res["ind"]`+view 增 8 序列；`APP_VERSION=7.5.25`，`stock_predict.py` 重新生成；3.8/3.13 节与 README/CHANGELOG 同步 |
| **v7.5.24**<br>（2026-12-05） | **修复每股消融都显示「交易0笔」**：quant CSV 未发布交易笔数，`ablation_quant.py` 转换硬编码 `val.trades=0` → quant-only 模式（`local_ablation=0`）下 5461 只 × 三档全显示 0 笔；改记 `trades=None`（支持 `{档}_验证交易数/验证交易/验证笔数` 可选列），三档窗/全组合大表 None 显示 "-"；`load_research_ablation()`/批量应用对旧缓存 quant `trades=0` 占位归一 None；弹窗「本机后台重算」提示仅在 `local_ablation=1` 且无外部策略时显示；`--offline` 重建 GUI 缓存；`APP_VERSION=7.5.24`，`stock_predict.py` 重新生成；3.8 节 quant 消融小节与 CHANGELOG 同步 |
| **v7.5.23**<br>（2026-12-04） | **AI Agent 日期纠偏 + 输出可复制 + 全模型计量价格 + 去重复载入 + 本地 RAG**：①系统提示词注入「日期锚」（北京时间今天 + `last_completed_td`，60s 缓存），修复 `_fetch_quote_sina` 单只快照丢日期（`f[31]`→拼 `YYYYMMDDHHMMSS`）致 `stale_snap` 错判一天，`AIAgent.bind_res` 重建首条上下文（跨日不再看旧快照）；②账本 `account_context` 增 `as_of/last_record_date`，`today_buy` 按真实最新交易日判定 T+1，`align_trading_day` 日历滞后时不回退录入日期，`get_positions` 显示日期锚；③AI 侧栏「复制」按钮 + 右键菜单（选中/最后回复/全部对话，原始 markdown）；④`_AI_PRICE_TABLE`+家族参考回退（`_ai_price_for` 最长子串匹配），峰谷改北京时间日窗口（谷时 00:30–08:30，仅 DeepSeek 官方），`_ai_usage_add` 补 `cached_tokens`，`_ai_cost_info` 出币种/价源/峰谷/单价，「价格」按钮开全模型价格表+会话计量窗口；⑤`_db_rows` (COUNT,MAX) 签名缓存（容量128/写库失效/返回副本）、`_ai_brief_series` 60s、`get_stock_info` 6h、`industry_peers` 30min 缓存；⑥`search_knowledge` 工具：sklearn TF-IDF（char_wb 2-4gram，缺失回退词法）检索文档/reports/research 报告/交易笔记，mtime 增量建索引。`stock_gui.py`+`plugins/trade_log.py`+`plugins/api.py`；`stock_predict.py` 重新生成（价格表/AIAgent 仍 GUI 专属）；3.9 节与 CHANGELOG 同步 |
| **v7.5.22**<br>（2026-11-29） | **sm701 云 API 限流自适应**：`predict()` 首次调用前用 `/v1/balance`（免费）读取账号 `rate_limit_seconds`——管理员（0=不限）不等待，普通账号仍 2 秒/次；实测管理员 Key 连续两次预测间隔 0.08s、缓存命中 0ms；设置页「试算当前股票」真调 `/v1/predict`（¥0.10）显示概率/数据时点/模型/阈值；`APP_VERSION=7.5.22`，`stock_predict.py` 重新生成 |
| **v7.5.21**<br>（2026-11-28） | **sm701 云 API 接入 + Key 支持**：新增 `external/sm701_cloud.py`——`POST /v1/predict`（≤50 标的、Bearer `sk-sm-…`、¥0.10/次、失败不计费、2 秒/次）、`GET /v1/balance`、`GET /health`；编码同构（sh600519/hk:00700/us:AAPL/crypto:BTC/USDT/fut:RB0/小时 BTCUSDT）；**仅作本地无模型兜底**——`sm701_prob_map` 在该市场无本地模型时补最新一日概率（历史回测仍需本地模型，有模型时零云端调用），非 cn 无模型也能直出并标注「仅最新一日」；`_sm701_available`=本地模型 or 云 Key；2 秒节流 + 5 分钟结果缓存（`sm701_cloud_ttl`）、429 按 Retry-After 重试、401/402/503 中文提示且不回显 Key；设置→外部策略新增云兜底开关/Key/地址/测试连接（`/v1/balance` 显示余额；无 Key 时探活 `/health`）/试算当前股票（真调 `/v1/predict`），环境变量 `SM701_API_KEY`/`SM701_API_URL` 优先；`APP_VERSION=7.5.21`，`stock_predict.py` 重新生成；3.4 节与 README/CHANGELOG 同步 |
| **v7.5.20**<br>（2026-11-28） | **工具→信号胜率「点了没结果」修复**：①根因——同股重分析替换 `res` 对象（tick 跨快照重分析 / 应用 quant 策略后重分析 / 15 分钟自动刷新），`run_bt` 完成回调按 `self.res is res` 判等，同股结果被整批丢弃、页面停在「后台计算中…」（quant 批次重分析更频繁更易命中）；②改按「代码 + 策略签名（`_strat_sig`：算法/标签/档位/落库时间）」比对，签名未变照常渲染、已变自动重跑；③分析前打开工具窗给提示，`_loaded()`→`_maybe_refresh_tools_bt()` 分析完成后自动补算（同签名不重复算）；④结果顶部标注「当前策略 + 回测窗口」；⑤`[ui] last` 改存上一次成功分析的正式代码（半截搜索词会让下次启动 `normalize_code` 失败、模态「代码有误」卡住启动），启动校验失败即清空；⑥`APP_VERSION=7.5.20`，`stock_predict.py` 重新生成；3.6 节与 README/CHANGELOG 同步 |
| **v7.5.19**<br>（2026-11-28） | **默认源分级**：①A股默认源=quant机（提链首；失效/无 tailnet 按原链轮换 腾讯×6→通达信→新浪→同花顺→东财，实测 `tries=[quant机,腾讯]` 降级正常）；存量源链一次性迁移提首（`kline_srcs_migrated=2026-11-28.2`）；②加密默认=币安（新增 `_fetch_binance_daily`/`_binance_symbol`：免 key `/api/v3/klines` 1d UTC 日切，api.binance.com 代理优先 + data-api.binance.vision 备域，末根未完成 bar 由 `_keep` 过滤）；多市场分级=加密 币安→quant→Yahoo / 港美期 quant→TD→Yahoo，备用源全保留；③裸币修复：`cryptobtc`→`BTCUSDT`/`BTC/USDT`（`_binance_symbol`/`_quant_code`）；④`APP_VERSION=7.5.19`，`stock_predict.py` 重新生成；2.0/2.1 节与 README/CHANGELOG 同步 |
| **v7.5.18**<br>（2026-11-28） | **quant 机（Tailscale）统一行情源接入**：达标实测（/health ok、五市场日K全新鲜至 11-27、加密按 UTC 已完成日与工程口径一致、延迟 0.04~0.12s、Range 断点续传可用、bj 不覆盖）后统一接入——①新增 `_quant_code/_fetch_quant` REST 日K源（`/api/kline` 五市场同构编码 `sh600519`/`hk:00700`/`us:AAPL`/`crypto:BTC/USDT`/`fut:RB0`，读 sm70x/global_daily 同一实时库，tail≤800，无数据=软失败不触发自愈）；②A股源链链尾新增「quant机」内置源（既有熔断/节流复用）+ 内置源增补一次性迁移（`kline_srcs_migrated`，老配置自动补新源、后续停用照常持久化）；③多市场 `fetch_market_daily` 改 **quant → TD(美股) → Yahoo** 三级（同源实时库优先于公网）；④base 可配 `ini [data] quant_url`/环境变量 `QUANT_URL`（none/off/0 停用；无 tailnet 环境自动熔断跳过）；⑤`_is_tailnet_url`（*.ts.net / 100.64.0.0/10）强制直连（代理转发不了 100.x）；⑥`APP_VERSION=7.5.18`，`stock_predict.py` 重新生成；2.0/2.1 节与 README/CHANGELOG 同步 |
| **v7.5.17**<br>（2026-11-28） | **Windows 桌面目录实测 + sm70x 模型目录可选**：①`external/sm701_ext.py` 桌面目录改 `_desktop_roots()`——Windows `SHGetFolderPathW(CSIDL_DESKTOPDIRECTORY)` 实测 + OneDrive 变体 + 标准桌面目录兜底（OneDrive 桌面备份重定向后原硬编码全部落空），`_sm701_dirs`/`_sm701_pick_db`/`sm702_dir` 共用；GUI `desktop_dir()` 同口径用于报告/回测导出、品牌图、画线 PDF 查找；②设置→外部策略新增「sm701/sm702 模型目录」（浏览…/清除，ini `[predict] sm701_dir/sm702_dir`，空=自动探测；保存即 `_apply_sm70_env()` 映射 `SM70_DIR/SM702_DIR` + `reset_cache()` 生效）+ sm701 连接状态显示；③`check_open_source.py` GBK 控制台 `UnicodeEncodeError` 修复（stdout/stderr 重配 UTF-8）；④`APP_VERSION=7.5.17`，`stock_predict.py` 重新生成；3.7 节与 CHANGELOG 同步 |
| **v7.5.12**<br>（2026-11-22） | **加密回撤平仓 + 回测现生成**：删除 v7.5.10 净值保本强平（会过早停手导致曲线平），改为仅 crypto 的最大回撤平仓——权益从峰值回撤达到 maxdd%（默认 50，ini `[trade] maxdd_crypto`）时平仓，`dd_count/dd_hit`，以平仓后权益为新峰值可继续开仓；A股/港美期不生效；工具→信号胜率回测改为后台 `get_daily` 现取日K、现算信号，不复用 `analyze` 的 `disp_rows/signals` 缓存（结果标「现生成」）；`APP_VERSION=7.5.12`，`stock_predict.py` 重新生成 |
| **v7.5.11**<br>（2026-11-22） | **sm702 止损否决 + sm 设置外部策略页**：`external/sm701_ext.py` 只读 `sm702/outputs_crypto/predictions_wf.csv.gz`/`latest_signals.csv`，新增 `sm702_pred_map/sm702_mult/sm702_veto`；crypto BUY 连续 N 日 top-q 止损概率或胜率不足时标「【sm702否决】」（图空心 B否、回测跳过），有效信号按 sm702 胜率乘仓位倍数；设置→外部策略页新增 sm702 开关与 q/persist/mult_scale/mult_max/min_rate，sm701 开关与买/卖阈同页（ini `[predict] sm702_*`/`sm701_buy|sell`）；`APP_VERSION=7.5.11`，`stock_predict.py` 重新生成 |
| **v7.5.10**<br>（2026-11-22） | **净值保本强平**：`_bt_simulate(breakeven=True)` 跟踪权益峰值，曾 >1 后回落到 1.0 时按净值=1 的价格强平并停止后续开仓（`be_count/be_halt`，明细「保本强平（净值1.0）」）；排在普通止损前，爆仓重置时峰值重置；设置→交易/融资新增开关（ini `[trade] breakeven`，默认开）；`APP_VERSION=7.5.10`，`stock_predict.py` 重新生成；3.6 节与 README/CHANGELOG 同步 |
| **v7.5.9**<br>（2026-11-22） | **爆仓净值重置 + quant 置信度杠杆 + 买卖点悬停**：`_bt_simulate` 爆仓后 `ret_lev=-100%`、`reset=True`，净值重置为 1 继续回测；曲线标「爆仓重置」、明细标「爆仓（净值重置）」。自适应杠杆改用 quant `trading/leverage.py` 口径 `1+(上限-1)×clip((概率-conf_lo)/(conf_hi-conf_lo))`，空头用 1-概率，设置倍数为上限；设置→交易/融资「单笔风险%」改为「置信低/高」（`conf_lo_市场/conf_hi_市场`），crypto 默认 0.55→0.60。K线 B/S/多/空悬停显示实际杠杆与「调仓至 B 成（名义 E 成）」（`_sig_lev_text`）；MA60 闸门在 `_dedup_signals` 之后标记（空心 B闸），修复连续 SELL 被压缩导致近期无买卖点；保存设置后重载 `[trade]`。本机 `crypto_hourly.db` 从 quant 快照拷贝/校验并重算日聚合概率（1,223,156 行，至 2026-11-22 06:00 UTC）。`APP_VERSION=7.5.9`，`stock_predict.py` 重新生成；3.6 节与 README/CHANGELOG 同步 |
| **v7.5.8**<br>（2026-11-22） | **回测逐笔杠杆 + 爆仓 + 加密趋势闸门**：`_bt_simulate` 每笔按实际杠杆记录 `ret_lev`，按 0.5% 维持保证金用日内 low/high 检查强平；设置→交易/融资新增「自适应」与「加密 MA60 趋势闸门」；crypto 默认自适应、BUY 需站上 MA60、开空需跌破 MA60（平仓不受限）；信号胜率明细表新增「杠杆/价格收益/杠杆收益」列与爆仓计数；`APP_VERSION=7.5.8`，`stock_predict.py` 重新生成 |
| **v7.5.7**<br>（2026-11-22） | **分市场融资/杠杆 + 多空回测/K线**：设置→交易/融资 按 A股/港股/美股/期货/加密配置 `finance_市场`/`short_市场`/`leverage_市场`（ini `[trade]`，默认关/1倍）；K线多头 B/S，开启做空后 BUY=多（平空）、SELL=空（开空）；`_bt_simulate(mode=long/short/both, leverage=)`，`backtest_signals` 返回 `long/short/combined`（总=反转系统、多空不叠加；顶栏 `total` 仍是数值），工具→信号胜率新增方向下拉与「向」列；交易记录插件同步 `[trade]`；`APP_VERSION=7.5.7`，`stock_predict.py` 重新生成；3.6 节与 README/CHANGELOG 同步 |
| **v7.5.6**<br>（2026-11-22） | **加密买点修复 + quant 小时模型本机接入**：定位「无买点」根因——本地 crypto 仅日线 h1/h5/h10 实时复算最近 250 日，状态机在最左沿 BUY 后长期持有；从 quant 机拉取 `prod_crypto_hourly_k24`/`crypto_hourly.db` 到 `本地 sm701 数据目录`（仓库外、不上传），本机生成 `output/crypto_hourly_daily_probs.csv.gz`；`external/sm701_ext.py` 的 crypto `sm701_prob_map` 优先读该文件，信号 tag 改「sm701小时概率」；BTC 最近 11-06 BUY / 11-14 SELL / 11-15 BUY；`APP_VERSION=7.5.6`，`stock_predict.py` 重新生成；3.4 节与 README/CHANGELOG 同步 |
| **v7.5.5**<br>（2026-11-22） | **分时并入周期 + 滚轮缩放**：周期下拉统一为 日K/分时/1分/5分/15分/30分/60分，「分时」不再是独立勾选叠加层；数字周期改名「根数」（日K根数/分时窗口根数）；分时 `_minute_window()` 支持滚轮缩放/Shift+滚轮平移/左键拖拽/双击回最新，MACD 与量比在完整窗口计算后切片，缩放不重复联网；A股分时腾讯→东财兜底；`APP_VERSION=7.5.5`，`stock_predict.py` 重新生成；3.13 节与 README/CHANGELOG 同步 |
| **v7.5.4**<br>（2026-11-22） | **分时周期可选 1/5/15/30/60 分钟**：主工具栏「分时」旁新增下拉（分时/1分/5分/15分/30分/60分），1分及以上画蜡烛K + VWAP；`fetch_minute_lines(full, interval)` 支持 1m/5m/15m/30m/60m，加密优先 Kraken 公共 OHLC（跨日滚动 720 根、OHLCV 连续，失败回落 Yahoo），港美期走 Yahoo，A股腾讯 1 分钟经 `_aggregate_cn_minute` 聚合 OHLC；`minute_cache` 改 `code[@interval]` 分周期缓存；加密不再按 UTC 自然日截断，多日横轴按日期标注、窗口高低点缩放，成交量与 `avg5_vol` 同源同量纲；信号胜率窗验证集底色改纯色；`get_intraday` 新增 `interval` 参数；`APP_VERSION=7.5.4`，`stock_predict.py` 重新生成；3.13 节与 README/CHANGELOG 同步 |
| **v7.5.3**<br>（2026-11-22） | **盘中行情 3 秒刷新**：`App.TICK_MS` 60s→3s；新增 `_tick_quote_ttl()`（A股 09:10~15:05 且交易日→2.5s，其余 60s）；`fetch_quote_cached(..., persist=False)` 高频 tick 只写内存不落库；`_tick_done` 仅在价格/时间/阶段变化时更新实时 bar 与重绘；单次行情源实测约 0.2s，3s 轮询与盘口同频；`APP_VERSION=7.5.3`，`stock_predict.py` 重新生成；2.1 节与 README/CHANGELOG 同步 |
| **v7.5.2**<br>（2026-11-21） | **加密盘中 UTC + 关于页外接品牌 + 开源模型隔离**：①crypto 日K/实时 bar/缓存桶全部按 UTC 切日——`_market_last_expected` 返回 UTC 昨日，`_get_daily_market` 只缓存已完成 UTC 日并清理旧半根，盘中实时 bar 由 UTC 快照 7×24 合成，`market_phase_text` 显示 UTC 盘中；②`_sm701_cache_epoch(src_max, market)` 对 crypto 用 UTC 30 分钟桶，`_main_latest_market` 按市场前缀取主库最新日；③sm70x 副本库落后时 Yahoo 补齐最新已完成段（重叠日同源优先）；④`sm70x_series()` + 关于页「已连接 / Powered by」品牌图（`assets/smlogo.png`，仅外接模型存在时）；⑤`.gitignore`/`build_client_zip.py` 扩到 sm70x 全系列，新增 `check_open_source.py`（模型内容/密钥自检）；`APP_VERSION=7.5.2`，`stock_predict.py` 重新生成；2.0/3.7 节与 README/CHANGELOG 同步 |
| **v7.5.1**<br>（2026-11-21） | **多日幽灵K线影线修正**：`_multi_day_prediction()` 的累计高/低由「每日 `hi[75]`/`lo[25]` 连乘」改为「逐样本路径累计最高/最低后取 P75/P25」——对每个历史样本乘出 1..d 日收盘路径，逐日记录路径最高/最低（含起点，单日先按当前标的涨跌停钳制），再跨样本取分位；`cum_cl_raw` 也改用路径累计 P50。日线 `cl/hi/lo` 分位保留原口径；T+5/T+10 幽灵K与报告表影线明显收敛；3.2 节与 README/CHANGELOG 同步 |
| **v7.5.0**<br>（2026-11-21） | **AI Agent 接入 quant 多引擎搜索**：移植 `ai-quant/scripts/foreign_search.py` 检索栈到 `stock_gui.py`——`ai_foreign_search()` 并行抓取必应 / Google News / DuckDuckGo（宏观另加 WSJ/Investing RSS），Bing/DDG 跳转还原、DDG lite 降级、按检索词覆盖率+日期排序、URL 去重；RSS 按 `days` 过滤且最多补充约 1/4；非 DeepSeek 官方网关的 `deepseek_search()` 由「Google News RSS 单源」改走该多引擎（免 Key）；`ai_stock_news`/`search_news`/`get_external_env` 接 `days`/`engines`，`after:` 自动转 `when:Nd`/`df=`；会话「联网」开关显式传入 `ai_stock_news`；DeepSeek 官方仍走 `/v1/tools/search`；3.9 节与 README/CHANGELOG 同步 |
| **v7.4.9**<br>（2026-11-21） | **本机消融固定走 quant**：本机 ini `local_ablation=0`+`ablation_sync=1`；`load_research_ablation()` 对 quant 批次按 ts/文件 mtime 取新+30天有效期（修复周更批次被 5 天 TTL 整批误杀）；`local_ablation=0` 旧策略过期强制换 quant 推荐档；缓存缺失/过期自动下载，未覆盖 ETF/指数明确提示；3.8 节与 README/CHANGELOG 同步 |
| **v7.4.8**<br>（2026-11-21） | **自选股右键菜单自动隐藏**：菜单 `<Leave>` 400ms 后 `unpost`，`<Enter>` 取消定时；命令项先收起再执行；新增 `_watch_menu_schedule_hide/_hide_watch_menu`；2.1 节与 README/CHANGELOG 同步 |
| **v7.4.7**<br>（2026-11-21） | **自选股右键上移/下移/置顶**：`<Button-3>` 菜单，置顶项置前并显示「★」，已置顶时菜单变「取消置顶」；上移/下移限制在置顶组/普通组内；`pinned_<市场>` 与 `codes_<市场>` 同步存 ini；`_normalize_watch_order` 去重+置顶前置；2.1 节与 README/CHANGELOG 同步 |
| **v7.4.6**<br>（2026-11-21） | **AI画线兼容 K3.1pro + AI读取用户画线 + 纯脚本自动画线**：①`parse_ai_lines` 支持任意围栏/裸 JSON/嵌套/宽松日期数字/中英文 kind，system 加硬性画线要求，新增 `draw_lines` 工具；②`res["user_lines"]` + 首轮摘要 + `get_user_drawings` 工具，让 AI 读取手工直线/方框；③新增 `auto_lines.py`（多尺度枢轴、水平位/趋势线/通道/箱体、多轮精修与轮次日志、趋势/通道每侧1条+水平位最小间距+箱体合并去重），GUI「自动画线」+ orange「自动线」图层，CLI 可独立运行；`auto_lines.py` 入客户端包；3.9/3.17 节与 README/CHANGELOG 同步 |
| **v7.4.5**<br>（2026-11-21） | **右侧栏「画线指导」**：下拉开源新增面板，内置桌面《金融市场技术分析.pdf》31页文字整理版（`DRAWING_GUIDE_TEXT`，缩进/短标题映射 h1/h2/h3/b1~b4，只读滚动）；`_find_drawing_guide_pdf()` 依次查桌面目录/程序目录，命中则显示「打开原版PDF」（`webbrowser file://`）看图表，缺失不影响文字版；侧栏宽度自适应；3.13 节与 README/CHANGELOG 同步 |
| **v7.4.4**<br>（2026-11-21） | **K线手动画线**：主图右键拖拽=直线、Ctrl+左键拖拽=方框，端点自动吸附最近K线中心与 OHLC（10/12px），第二点靠近起点强制水平/同K；`{date,price}` 锚定、平移缩放重启保持，`user_drawings.json` 按代码持久化（git 忽略）；Liang-Barsky 越界裁剪 + 拖动虚线预览 + Esc 取消；主工具栏「撤销画线 / 清画线」，每日荐股/复制报告/导出报告/样本明细/更新缓存移入工具窗顶部「常用操作」（小屏工具菜单）；分时禁用；3.13 节与 README/CHANGELOG 同步 |
| **v7.4.3**<br>（2026-11-20） | **合并本地 v7.3.2–7.3.5 热修线**：涨跌停列表/盘口跟随/盘前 T+1 热修并入；sm701 多市场截面复算以 v7.4.0 `_sm701_live_predict` 口径为准（`_sm701_live_market` 不再引入）；私有因子安全并入（`.gitignore` 递归排除 + `build_client_zip.py` 自检 + requirements 补 pandas）；设置页 sm701 开关 + 关断禁用缓存残留策略（清理前缀 `strat:`→`strategy:`）；`APP_VERSION=7.4.3`，`stock_predict.py` 重新生成 |
| | **v7.4.2**<br>（2026-11-15） | **quant 每日消融接入**：新增 `ablation_quant.py`——下载 `https://<quant-host>/downloads` 的 `public/ablation/latest.csv`（5460 只 × 三档策略 + 验证指标）与 `latest.json`，按「策略名·风险档」反查 `algo`，生成与 `run_ablation()` 同构的 `research/ablation_gui_cache.json`（原始数据留档 `research/ablation_quant/`，均忽略）；GUI 数据工具新增「立即同步最新消融 / 应用推荐档到全部策略缓存」，启动 4s 后自动同步（12h 新鲜度、`[predict] ablation_sync/ablation_url` 可配）；`_ensure_strategy()` 在 quant 批次比旧缓存新时直接换推荐档并重分析（不跑本地消融），三档/全组合窗标注数据源=quant；`APP_VERSION=7.4.2`，`stock_predict.py` 重新生成 |
| **v7.4.1**<br>（2026-11-15） | **修复消融选型崩溃 + 本地消融开关**：①`_pick_one_from_pool()` 保守档误用未定义 `p`（应为 `pool`）→ 全量消融必崩 `cannot access local variable 'p'`，修复后 42 候选选型恢复；②ini `[predict] local_ablation`（默认 1）+ 设置→预测参数「允许本地消融」：0 时 GUI 不跑 `run_ablation`（过期缓存沿用旧策略、无缓存提示从 quant 导入 `research/ablation_gui_cache.json` / `strategy_ablation_per_stock.json`），CLI/研究脚本不受影响；`APP_VERSION=7.4.1`，`stock_predict.py` 重新生成 |
| **v7.4.0**<br>（2026-11-14） | **sm 系列模型接入优化（sm701 新克隆）**：①`external/sm701_ext.py` 模型加载兼容 CRLF（Windows git 检出的 `production/prod_*.txt` 原会被 LightGBM 判为 Model format error）+ Booster 按 (mtime,size) 缓存（首次 ~2.4s/个→0ms）；②数据/预测缺失降级：`sm701_paths()` 不再强制要求 `stock_cache.db` / `valid_predictions*.csv.gz`——A股用主库行情实时复算（单股复用 `sm701_score_matrix` 一次全市场矩阵，无历史时最多 250 日）、非 cn 读取 sm701 原生表或桌面 `global_daily.db`（统一 `daily_bars.market` + `stocks` 名称，crypto `BTCUSDT↔BTC/USDT` 映射），最后回退主库同前缀行情；③新增 **crypto** 生产三模型（`prod_crypto_h{1,5,10}_tech.txt`；h10 需 `crypto_hourly` 的 11 个分时特征，缺失时跳过、h1/h5 等权）；④路径新增 `SM70_DIR/DB/MODEL/PRED` 别名并探测桌面其它 `sm70*`；⑤`_sm701_market_bars/_sm701_market_pool` 支持 global 统一表（hk 2667/us 3000（上限）/fut 82 只）；⑥`fetch_sector_context()` 非 cn 直接跳过（原东财 secid 仅沪深口径，会报 NoneType 警告）；`APP_VERSION=7.4.0`，`stock_predict.py` 重新生成；2.0/2.1/3.4/3.7/3.8 节与 README/CHANGELOG 同步 |
| **v7.3.5**<br>（2026-11-09） | **sm701 多市场实时口径热修 + 私有因子安全加固**：①`_sm701_live_market()` 全市场截面复算（修复单股横截面排名恒 1.0；只读副本库，去掉主库代码前缀/港股价格口径混用）；②booster 路径+mtime 缓存、生产特征列序运行时校验、`sm701_score_matrix` key 改数据日期、特征工程按 mtime 复用、`sm701_has_model` 60s 刷新；③`sm701_ext=0`/`sm701_ablation=0` 禁用缓存残留 sm701 策略，修策略缓存清理 `strategy:` 前缀，设置页加两开关；④安全：`.gitignore` 递归排除私有模型/特征/预测/训练脚本，`build_client_zip.py` 私有名称+特征名自检，requirements 补 pandas；`APP_VERSION=7.3.5`，`stock_predict.py` 重新生成；3.7 节与 README/CHANGELOG 同步 |
| **v7.3.4**<br>（2026-11-09） | **盘口涨跌停列表滚动/布局修正 + 盘口跟随切股**：①五档 Text 固定 20 行完整显示，涨跌停区占剩余高度（不再压缩五档/底部留白）；列表前6→前30，固定高度+滚动条，滚轮 Button-4/5/MouseWheel 可翻，60s 刷新保留滚动位置；②分析完成/点击涨跌停切股时，若盘口面板可见，`_loaded()` 自动 `_refresh_order_book()` 跟随新股票（原仅分时模式）；`APP_VERSION=7.3.4`，`stock_predict.py` 重新生成；3.13 节与 README/CHANGELOG 同步 |
| **v7.3.3**<br>（2026-11-09） | **盘口侧栏新增涨跌停股列表**：五档下方「涨跌停」区，`fetch_limit_stocks()` 主源东财 `push2ex` 涨停/跌停池（总家数/连板），失败回退 `clist` 涨跌幅排序 + `_limit_pct()` 本地涨停价过滤；60s 缓存、仅盘口可见时拉取、失败回退上轮标「缓存」；显示总家数+前6只，点名称经 `_zt_open_stock()` → `run()` 一键分析；`APP_VERSION=7.3.3`，`stock_predict.py` 重新生成；3.13 节与 README/CHANGELOG 同步 |
| **v7.3.2**<br>（2026-11-09） | **盘前快照缺时间 T+1 错标热修**：①行情源全失败→合成快照 `time=""` 时，`pre_open` 改按「工作日 + 15:00 前 + 日K无今日bar」判定，08:55 盘前不再把 T 日预测/幽灵K错标 T+1，锚昨收、标「今日(T)」；②盘前 `pred.date` 由「今日(T)」统一为「T日预测」，`ghost_lab` 兼容旧值，预测K恢复白色虚线空心 + 「T日」标签；`APP_VERSION=7.3.2`，`stock_predict.py` 重新生成；2.1 节与 README 同步 || **v7.3.1**<br>（2026-11-08） | **风险偏好新增 auto（大盘 BOLL 三等分）**：①`[predict] risk_mode=auto`——`auto_boll_zone()` 用上证收盘 BOLL(20,2) 带内位置三等分解析风险档（下1/3→保守/中1/3→稳健/上1/3→激进；无前视、60s 缓存），覆盖交易层参数与信号兜底/异动覆盖档；消融算法不变；`RISK_AI_GUIDE["auto"]` + `ai_risk_mode()` 解析 auto；②`backtests/backtest_tiers_auto.py` 组合切换回测（同套三等分逐日映射三档、切换日换仓，费用/整手/闸门/熔断全复用 tier_sim_phase，含**最低 5 元佣金**；固定三档同引擎基线），产物 `research/tiers_auto.*`；3.2/4.x 节更新 |
| **v7.3.0**<br>（2026-11-08） | **sm701 隔离为外接算法 + test 实验档删除**：①算法本体（模型定位/副本库只读/概率复算/买卖点信号，~620 行）从 `stock_gui.py` 迁出到 `external/sm701_ext.py`（唯一入口；`init_host(globals())` 惰性注入宿主 np/db_conn/_market_of/tier_load_panel，模块不反向 import 主程序；适配层入库，sm701 数据+模型目录 `.gitignore` 排除、git 不分发）；②`test`（sm701 实验组合档 + 风险偏好）删除——TIER_CFG×4/TIER_BENCH/RISK_PARAMS/荐股窗/工具菜单/CLI --tier test 全部退役，旧 ini `risk_mode=test` 自动迁移回稳健；A股消融子的「排除 test」漏斗删除；③**外接算法开关（可选参加 A股消融或指定市场）**：`[predict] sm701_ext`（默认 1；0=hk/us/futures 只看行情、A股消融剔除候选）+ `[predict] sm701_ablation`（默认 1；0=不参加 A股单股消融）；多市场直出风控改 `external/sm701_ext.EXT_RISK`（=原 test 宽松参数）；④港股外接算法**全库回测**（`backtest_sm701_markets.py --market hk --top 0`：主库 ≥300 根 2596 只，落盘样本外概率直出滞回信号）产物 `research/sm701_markets_full.*`；⑤`backtests/compare_tier_sm701.py` test 行退出；2.0/3.4/3.7/1.1 节更新 |
| **v7.2.2**<br>（2026-11-07） | **非 DeepSeek 模型工具取数**：`AIAgent.use_tools` 去掉 `_ai_is_deepseek()` 限制，`[deepseek] tools` 开启时 Claude Haiku/GLM/Kimi 等 OpenAI 兼容模型同走「首轮核心快照 + tools 按需取数」；工具轮仅 DeepSeek 回传 `reasoning_content`，其他网关省略以避免 400；不支持 tools 时自动回退全文上下文；实测 `claude-haiku-5-5` 调用 `get_prediction` 并基于结果作答；3.9 节与 README/CHANGELOG 同步 |
| **v7.2.1**<br>（2026-11-07） | **AI 分析报错修复**：①`KeyError: 'open'` 根因——`_batch_tencent`/`_batch_sina` 只缓存现价/涨幅，tick 覆盖 `res["quote"]` 后 AI prompt/报告取 `q["open"]` 崩溃、首轮上下文变空；批量源补齐 OHLC、`quote_cache` 只写完整快照、残缺缓存视为未命中、`_quote_ensure()` 分析/tick 兜底、prompt/报告安全格式化；上下文异常回退最小股票快照；②`get_ai_key()` 按 ini `api_key_source` 选 Key，环境变量不再覆盖显式 ini Key（修 opencode 网关 401）；③修复设置保存 `_ind_mk` 自我赋值 `UnboundLocalError`；3.9 节更新 |
| **v7.2.0**<br>（2026-11-07） | **通达信直连源 + 回填程序重写**：①`_TdxSock/_tdx_bars_raw/_tdx_xdxr_events/_tdx_event_factor/_tdx_factor_series/_fetch_tdx`——7709 新帧（80B 静态登录帧 + 36B 日K、700 根/请求、start 翻页）2003 起全历史不复权 + 除权旧帧 `0x0f` 自算乘法因子（含 `suogu` 折算；与新浪 hfq 因子逐值互逆，四个标的四点对拍全吻合）；源链第7位（腾讯6域后、新浪前），ini `kline_srcs` 加入，「通达信」可启停/排序/实测；`_bf_fetch_one` 提到首位；**ETF 首次有真复权**（修掉前复权基期漂移导致的回填「口径冲突」）；②`backfill_full.py` 重写：`--src auto|tdx|tencent|eastmoney` 逐只回退、取消 300 根门槛（exhausted + ≥20 根入库并记 `backfill_state.json`）、`_ratio_segments` 分段定基对齐（重叠比值跳档=新分红，不再弃码）、停牌缺口切段校验（修 4/60 误杀）、`backfill_failed.json`+`--retry-failed`；③GUI `backfill_full_market` 的 mismatch 分支不再用东财 fqt=2 整只覆盖；`APP_VERSION=7.2.0`，`stock_predict.py` 重新生成；2.1/2.5 节与 README/CHANGELOG 同步 |
| **v7.1.4**<br>（2026-11-07） | **东财直连回填模式（腾讯限流期）+ fqt=2 失真兜底修正**：`--src eastmoney` 只走东财：ETF fqt=1（与库内 qfq 0.0000%）、个股 fqt=0×新浪因子真后复权（与库内 0.0000%、5300 根至 2004）；实测东财 fqt=2 分段仿射（7.87×raw+26.84，日收益被缩放）禁止入库；`_bf_fetch_one` 东财兜底同口径修正；2005 全 A 回填低速执行（2 线程/1s、只 sh/sz）；`APP_VERSION=7.1.4`，`stock_predict.py` 重新生成；2.5 节与 CHANGELOG 同步 |
| **v7.1.3**<br>（2026-11-07） | **回填仅 cn + 连续失败熔断 + 桌面一键同步脚本**：①`backfill_full.py` 队列「排除bj」→「仅sh/sz」（剔除 hk/us/fu/crypto 约3569只空烧国内源，队列10931→7362只）；②连续≥8只失败全局暂停180s（原仅501/429暂停），防温和限流激成硬封；③桌面 `一键更新数据库.sh/.desktop`：主库A股日K同步至 sm701（特有表保留）/ai-quant cli 库，旧库 `.bak` 备份，`--dry-run`；`APP_VERSION=7.1.3`，`stock_predict.py` 重新生成；2.5 节与 CHANGELOG 同步 |
| **v7.1.2**<br>（2026-11-07） | **AI 数据区栏内折叠 + ETF成分个股自动隐藏**：①AI Agent 数据区标题行新增 ▾/▸ 折叠钮——单独收起/展开「分时 / ETF成分」页签栏（信息行保留、后台加载照跑；顶部「数据▾」整体折叠不变）；②个股分析时 ETF成分页签整栏 `hide`（不再灰色「非ETF」占位、分时页自动选中），ETF 恢复可见并自动选中；启动即按当前代码同步；纯 GUI 行为零数据口径变化；`APP_VERSION=7.1.2`，`stock_predict.py` 重新生成；3.9 节与 CHANGELOG 同步 |
| **v7.1.1**<br>（2026-11-07） | **周六休市日 T+1 错标热修 + 窄屏 K 根数自适应 + 回填深度扩到 2005**：①`_today_is_session()` 快照缺失/落后时周末日返回 False（旧逻辑返回 None 被 analyze 误判「今日盘前」，T 日预测凭空占位、上下文与阶段文案自相矛盾；实测周六 08:00 sh600000「今日(T)」误标），周末调休仍由快照 d≥today 覆盖；②新增 `App._n_read_cap()`——按主图实宽（扣左轴+筹码列）反算每根≥6px（紧凑 5px）的可读根数上限，`_rerender` 用 min(用户根数, 上限) 生效、窗口变宽自动放宽、不改写 `show_n` 设置并状态栏提示；③`_bf_tx_pages(max_pages)` 6→7 页（4800 根只到 2006-11 →  5600 根覆盖 2005，源侧无更早自动停；实测 sh600000 5600 根首根 2003-05-16）；`backfill_full.py --bar-count/--min-bars 5300` 执行全市场 2005 起回填 + `data_clean.py` 清洗；`APP_VERSION=7.1.1`，`stock_predict.py` 重新生成；2.5 节与 CHANGELOG 同步 |
| **v7.1.0**<br>（2026-11-06） | **美股可选源 Twelve Data**：长桥需实名，改接免费层只需邮箱注册的 Twelve Data（Basic 800 次/天、8 次/分，含美股实时行情+日K）；`fetch_market_quote`/`fetch_market_daily` 美股先试 `_td_quote`/`_td_daily`（`/quote`、`/time_series adjust=splits`，≤5000 根），未配 key/限频/超额/报错静默回落 Yahoo；key 取环境变量 `TWELVE_DATA_API_KEY` 或 `[data] twelvedata_key`；`_td_acquire()` 令牌桶守频（7.6s/次、700 次/天）不阻塞 UI；sm701 副本库仍优先；`APP_VERSION=7.1.0`，2.0/2.1 节与 CHANGELOG 同步 |
| **v7.0.9**<br>（2026-11-06） | **今日行业面板按市场切换 + 全市场涨跌家数**：A股 底部新增全市场涨/跌/平家数（`fetch_market_breadth()` 汇总东财 ulist.np 上证指数/深证综指/北证50 的 f104/f105/f106，60s 缓存+四域轮换+熔断回退），渲染左绿跌/右红涨+比例条；hk/us/futures/crypto 改显该市场指数（`market_index_rows()`：美股 QQQ/SPY/DIA/IWM 等），标题切「今日指数」、切换即时刷新；修正多市场昨收口径（`chartPreviousClose`→上一交易日收盘，QQQ 曾 -9.5%）并补港股指数 Yahoo 符号映射；`APP_VERSION=7.0.9`，2.1 节与 README/CHANGELOG 同步 |
| **v7.0.7**<br>（2026-11-06） | **左侧自选池按最长行自动加宽**：`tkfont.measure()` 量最长「代码 名称 涨幅」，列宽=文字+24、栏宽=列宽+18，随内容增减（下限184/上限屏宽18%）；159516 半导体设备ETF国泰 不再截断；`APP_VERSION=7.0.7`，2.1 节与 README/CHANGELOG 同步 |
| **v7.0.6**<br>（2026-11-06） | **左侧自选池实时涨幅/红绿**：`tk.Listbox`→`Watch.Treeview`（字号 8/行高 19），行「代码 名称 涨跌幅」，涨红跌绿；`_refresh_names()` 批量取快照名称/现价/涨幅并接入 30s `_index_loop`；重绘保留选中/滚动；池宽下限 184px；`APP_VERSION=7.0.6`，2.1 节与 README/CHANGELOG 同步 |
| **v7.0.5**<br>（2026-11-06） | **分时价格线改白色**：主图分时价格线 `ACCENT`→`TPRED_C`（暗色纯白/亮色黑），与黄色虚线均价线区分；AI 侧栏分时 Mini 图同步；`APP_VERSION=7.0.5`，3.13 节与 CHANGELOG 同步 |
| **v7.0.4**<br>（2026-11-06） | **右侧栏按面板内容自适应宽度**：`_rt_fit_width()` 读取各面板 `winfo_reqwidth()` +22px，切页套用（上限屏宽 34%）；1920 下预测参考 304 / 盘口 220 / AI Agent 335（原固定 540）/ 交易记录 529；自选池 192→174，AI 数据区画布与 ETF 列宽同步收窄；`APP_VERSION=7.0.4`，3.9/3.13 节与 README/CHANGELOG 同步 |
| **v7.0.3 热修**<br>（2026-11-06） | **盘前 T 日 K / 幽灵K位置修复**：①`live` 合成阈值 9:25→9:30，集合竞价阶段不再提前上色 T 日 K；②盘中 T 日预测改为叠加在真实 T 日 K 上（同 x 虚线空心），不再额外占下一格；③快照滞后上一交易日但指数表明今日为交易日时仍标今日(T)，昨收取今日之前最后一根已收盘日K；④市场阶段补「集合竞价撮合」「收盘集合竞价」；`APP_VERSION=7.0.3`，2.1/3.13 节与 README/CHANGELOG 同步 |
| **v7.0.2**<br>（2026-11-06） | **全量消融加载修复 + 备选 Ollama + 盘口/集合竞价**：①`load_stocks()` 按代码逐只取最近 1000 根，2145 万行全表扫描（~255s）降至 ~49s，全量 10559 对象/10472 有效跑通；②设置→AI 接口新增 `[ollama]` 备选供应商（默认 `http://localhost:11434/v1` + `qwen3:4b`），`_ai_chat_json()` 主接口失败自动回退（对话/工具均生效）；③右侧栏「盘口」面板：腾讯五档+集合竞价+委比，3s 刷新、新浪兜底；分时视图自动切侧栏、切股重拉；④`APP_VERSION=7.0.2`；3.9/3.13 节与 README/CHANGELOG 同步 |
| **AI Agent 侧栏/工具取数/思考/画线**<br>（2026-11-04） | **AI 分析嵌入主界面右侧栏**：①右侧栏新增「AI Agent」（竖栏约 29%，Tk 原生，不再独立窗口）；`AIAgent` 事件轮询；侧栏可切换股票/模型；②模型/思考/工具/联网为一次性会话选项（`set_opts`，不写 ini）；输入栏下方 token/缓存命中率/预计成本/联网次数；③`_deepseek_chat_tools` + 13 个工具（12 数据 + `show_table`；含 ETF 成分股/外部环境），首轮核心快照、最多 8 轮、用量 `usage_sink`、工具事件；④`parse_ai_lines`/绘制扩展：水平线≤8、斜线/射线≤6、标注≤6、区间≤3；3.9 节更新 |
| **DeepSeek 联网检索**<br>（2026-11-04） | **AI 分析自动联网资讯**：`deepseek_search()` 封装官方 `/v1/tools/search`（仅 `api.deepseek.com`），`ai_stock_news()` 首轮前后台检索个股近 30 天新闻/公告/业绩（5 条、30 分钟缓存、失败 5 分钟）并注入上下文；设置开关 `[deepseek] web_search`（默认开）；检索失败不阻断分析；**同轮修复 AI 风险偏好口径**：`ai_risk_mode()` 设置优先（外部策略/test/sm701 除外），系统提示词与首轮上下文统一，缓存档位不同时注明；3.9 节更新 |
| **v7.0.1**<br>（2026-10-25） | **多市场正式版（合并 market-sniper）**：①市场前缀代码（hk/us/fu/crypto）与 cn 同库同表，顶栏市场下拉+模式感知 normalize；②sm701 多市场直出（副本库同源行情 + 各市场生产三模型 + 样本外概率文件，`_sm701_live_one` 单股复算，策略链 工坊绑定>sm701>多维）；③工坊按市场应用（`[studio] bind_*`）；④交易插件分市场账本+杠杆+T+0（`{市场}:{实盘|模拟}`，`leverage_市场`）；⑤指标参数分市场（`[inds_市场]` 覆盖 + `INDP()` 线程上下文）；⑥自选池按市场分开；⑦`backtest_sm701_markets.py` 三市场回测（hk 胜率60%/us 55.6%/fut 53.1%）+ 网页面板「多市场 sm701 信号概览」节；⑧`APP_VERSION=7.0.1`；2.0 节新增 |
| **v6.6.5**<br>（2026-10-24） | **日K 同花顺第三梯队源 + 源链可配置 + 回填多源兜底 + 增量瘦身 + 基期检测缺陷修复**：①`_fetch_ths`（`d.10jqka.com.cn/v6/line` JSONP，last.js 近140根 + 按年文件回拼~20年，`_ths_symbol` 映射个股/ETF/科创板/深指、上证指数无映射）——**完整前复权口径原样入库不乘因子**，排新浪后东财前；同轮对拍澄清新浪源口径与库内一致（0.000%）；②源链注册层 `_kline_builtin_defs/_kline_sources/_reload_kline_srcs/_load_kline_src_cfg/_apply_kline_src_cfg/_probe_kline_src`（ini `[data] kline_srcs/custom_kline`），设置新增「数据源」分区（内置源启停/排序/测试 + 自定义源增删测，类型 tx/ths/em/sina/163），同 URL 去重、全停用回默认、急救箱联动；③`_bf_fetch_one` 腾讯→同花顺→东财三级兜底（`_bf_hint_set` 复用）；④`get_daily` 增量只拉 120 根小窗、漂移时自动升级全量重定基；⑤**修复 P0**：基期漂移检测 break-early 缺陷（口径级差异 checked 恒=1 误判重叠不足→混写接缝，实测 +95.7% 跳变），`get_daily`/`backfill_full_market` 均改扫完再判；⑥`_DOMESTIC_SUFFIX`+`10jqka.com.cn`，firstaid 增同花顺套件；⑦**修复「分析后 K 线长时间不显示」**：`_SM701_CACHE` 三个缓存 key 由库文件 mtime 改为数据内容指纹（`_db_latest_date()` + 当日 30 分钟桶 `_sm701_cache_epoch`）——mtime 随每轮预取写库必变，致 sm701 选型股（全库 ~4200 只）每次分析都触发 ~110s 全市场实时复算、主图空白（实测首算 115s→二次 5.3s→模拟写库后 2.4s）；⑧**买卖点懒加载**：`analyze(defer_signals=)` + `analyze_finish_signals()`——GUI 五入口先渲染K线（实测首屏 1.2s）、sm701/lgbm 信号后台补算后 `_signals_done` 重绘叠画，CLI 默认不 defer 口径零变化；`APP_VERSION=6.6.5`，`stock_predict.py` 重新生成；2.1/2.5 节与 README/CHANGELOG 同步 |
| **v6.6.4**<br>（2026-10-20） | **荐股 sm701 数据源修复 + 代码表防截断 + sm701 并入消融 + 全库三档对照**：①`_sm701_live_predict()` 新增取数库选择（sm701 副本日K落后时用主库，`_db_latest_date()`；缓存 key 加取数库/主库 mtime），修复 test 荐股最新信号日全 NaN、列表 0 只；荐股空结果提示与数据源日期同步；②`refresh_all_codes()` 仅在 ≥5000 只且 ≥现有 A 股 90% 时全量替换，部分拉取改为合并保留旧表（修复 5799→3396 截断）；③`run_ablation`/`backtest_strategy_ablation.py` 新增 `sm701` 候选（13 算法；GUI 42 候选），新增 `_sig_sm701_from_probs()`，研究父进程一次性构建概率矩阵注入 worker；④`backtests/compare_tier_sm701.py` 全库对照（2024-03-12~2026-10-19）：稳健 sm701 胜、均衡/激进当前胜、test 原生负 → 不整体替换；全库消融 7198 有效对象中 sm701 入选稳健 2326（32.3%）/均衡 1911（26.6%），候选层 IC5 +0.105 vs LGBM -0.002；`research/compare_tier_sm701.json`；⑤`APP_VERSION=6.6.4`，`stock_predict.py` 重新生成；3.7/3.8 节与 README/CHANGELOG 同步 |
| **v6.6.3**<br>（2026-10-18） | **test 档 sm701 切换生产定稿三周期模型**：`_sm701_production_set()` 探测副本 `production/`（`features_tech.json` + `prod_h1\|h5\|h10_tech.txt`），命中即用生产三周期 tech 模型、历史改读 `production/valid_predictions.csv.gz`，否则回退旧单模型（`SM701_MODEL` 显式指定强制单模型）；`_sm701_predict_feats()` 按 `features_tech.json` 列序对三模型打分、**等权平均**（`sm701_score_matrix`/`_sm701_live_predict`/`sm701_prob_map` 共用）；缓存 key 改 `_sm701_model_mtimes()`（三模型逐个 mtime），`sm701_status()` 增 `prod_*`；副本侧新增 `production/make_predictions.py` 生成历史预测；对拍末交易日 2026-09-30 逐元素一致（sh600000 0.42401537），生产 h1 模型 2024+ AUC 0.5446；`APP_VERSION=6.6.3`，`stock_predict.py` 重新生成；3.7 节与 README/CHANGELOG 同步 |
| **v6.6.2**<br>（2026-10-18） | **数据层缓存优先 + 无网络优雅降级**：`fetch_daily` 改走 `get_daily`，禁止绕过本地库；`fetch_quote_cached` 扩展为通用入口（内存 → SQLite `quote_cache` → 网络，失败降级旧缓存）；`fetch_batch_quotes` 缓存优先、仅缺失/过期代码联网、失败返回缓存；`fetch_f10_metrics` 新增 SQLite `f10_cache` 持久缓存；GUI 实时行情与未上市判定切到缓存入口；`APP_VERSION=6.6.2`，`stock_predict.py` 重新生成；2.1/2.2 节与 CHANGELOG 同步 |
| **v6.6.1**<br>（2026-10-17） | **更新缓存范围弹窗**：`refresh_cache` 先弹窗选 全A/自选/单股（默认 当前代码→自选→全A）；全A=`refresh_all_codes`+`stale_codes` 剔除 ETF/北交后 `prefetch` 增量，自选=仅 watchlist，单股=默认当前代码并回报最新日K；`_cache_busy` 与后台主动预取互斥；纯缓存调度，信号/回测零改动；`APP_VERSION=6.6.1`，`stock_predict.py` 重新生成；2.2 节与 README/CHANGELOG 同步 |
| **v6.6.0**<br>（2026-10-17） | **导入股票策略工坊自定义策略**：新增 `studio_strategies/` 与 ini `[studio]`；纯标准库移植工坊 42 指标/AND-OR/9 类操作符（与 pandas 实现逐点对拍一致），导入 JSON 后单股 `analyze` 走 `algo="studio"`，跳过消融与风险偏好，交易层改用止损%/止盈%/最长持有（`_bt_simulate`/`_bt_events` 新增 `use_atr_stop=False` 路径，交易明细同步）；设置新增「外部策略」分区（扫描工坊目录/导入 JSON/删除/刷新/参数），`RISK_AI_GUIDE` 与报告标注；信号胜率工具支持 `strategy_signals_full` 外部分支；同时修复 CLI 生成头缺 `import datetime`；`APP_VERSION=6.6.0`，`stock_predict.py` 重新生成；1.1 目录、3.16 节与 README/CHANGELOG 同步 |
| **v6.5.9**<br>（2026-10-17） | **日K多源扩容（8 源）**：`_fetch_remote_rows` 腾讯 4 域后新增 `web.ifzq.gtimg.cn`（HTTPS/HTTP，本链路只用不复权）与**新浪日K** `CN_MarketData.getKLineData`（不复权 × `_sina_hfq_factors`，volume 股/100=手，单次取 3000 根），再接东财 4 host 兜底；熔断/代理/负缓存机制复用；验证腾讯全域熔断时新浪接管（`info["src"]="新浪"`）；`APP_VERSION=6.5.9`，`stock_predict.py` 重新生成；2.1 节与 README/CHANGELOG 同步 |
| **v6.5.8**<br>（2026-10-17） | **工具窗可最小化**：`open_tools` 去掉 `transient(self.root)`——多数窗口管理器不给 transient 子窗最小化按钮；现为独立顶层窗，可最小化/任务栏切换，同时保持非模态不锁主界面（基本面/消融推荐/全部组合三窗不动）；纯 GUI 行为，回测/信号零改动；`APP_VERSION=6.5.8`，`stock_predict.py` 重新生成；3.13 节与 CHANGELOG/README 同步 |
| **v6.5.7**<br>（2026-10-17） | **回测运行中主界面保持可用**：`_ext_poll` 日志回流由「每 120ms 无上限逐行 insert」改为限量限时批量（每轮 ≤400 行/≤30ms，积压 1ms 续批、空闲 150ms 轮询），`_ext_log_many` 单次 insert + 日志控件保留末尾约 4000 行；重开工具页时有任务在跑则保留子进程句柄/日志队列并自动续轮询（旧实现会重置 `_ext_proc` 丢句柄）；`APP_VERSION=6.5.7`，`stock_predict.py` 重新生成；3.13 节与 README/CHANGELOG 同步 |
| **v6.5.6**<br>（2026-10-17） | **全量消融进度查询 + 更新K线源**：消融脚本每 ≤2s 原子写 `research/ablation_progress.json`（pid/阶段/done/total/ok/skipped/ETA/完成标记）；GUI 数据工具「进度查询」按钮 + 每 3s 自动刷新标签（进程消失提示已中断），`progress.py` 新增 ④ 同源展示；同页新增「更新K线源」按钮调 `stock_firstaid.py` 体检+自救（实测可用域写回 ini `[data] kline_url`；本次实测东财/网易挂、腾讯 5/5、新浪 1/1，kline_url 已切 `https://ifzq.gtimg.cn/appstock/app/fqkline/get`）；`APP_VERSION=6.5.6`，`stock_predict.py` 重新生成；3.13 节与 README/CHANGELOG 同步 |
| **v6.5.5**<br>（2026-10-17） | **数据工具新增「全量策略消融」**：表单（并发 0=自动取 min(16，cpu)、限制只数 0=全部、可选刷新 GUI 策略缓存）一键运行 `backtest_strategy_ablation.py`（全市场逐只 12算法×3档）并可选串联 `tier_picks_from_ablation.py`（bash `&&` 链；`_ext_spawn/_ext_stop` 支持 `group` 独立进程组杀除，防孤儿进程写库）；产物与「策略消融/荐股读缓存」链路零改动；`APP_VERSION=6.5.5`，`stock_predict.py` 重新生成；3.13 数据工具页小节与 CHANGELOG/README 同步 |
| **v6.5.4**<br>（2026-10-17） | **修复「不爬新数据」死锁**：节假日锚（库内指数最新日K）若落后自然日历 >5 天（本库实测指数停在 09-30，全库被判「新鲜」两周不更新、指数自身也永不重拉）判为锚失真，`last_completed_td`/`_index_expected_td`（新增 `_anchor_dead`）退回自然日历口径，强制回补 10 月缺根并自我修复锚；≤5 天窗口保留（长假不误判）；定位单元验证各边界；`APP_VERSION=6.5.4`，`stock_predict.py` 重新生成；2.2 节更新 |
| **v6.5.3**<br>（2026-10-17） | **预测匹配只参考自身**：`CFG.MATCH_IDX_ENV`（ini `[predict] match_idx_env`，默认关）——关闭时 L1 打分去掉大盘涨跌点差项、样本分层筛选去掉「大盘±0.8pp」（量能/板块/缺口照旧）、L2/L3 池匹配去掉指数权重（`distance_idx=0`）；上证/创业板指行情继续用于展示与 AI 简报不参与预测；`match_idx_env=1` 恢复旧口径；`APP_VERSION=6.5.3`，`stock_predict.py` 重新生成；3.1/3.2 节、README 与 CHANGELOG 同步 |
| **v6.5.2 热修②**<br>（2026-10-17） | **预测K线涨跌停钳制 + AI市场简报后台预热**：①样本池跨板块使主板股预测出"跌停都不够跌"的非法价位——`_fusion_prediction`/`_multi_day_prediction` 新增 `lim`（当日 `_limit_pct` 板块口径；复牌/上市首日 None 跳过）与 `prev_close`：t_pred/pred 价位钳到昨收±lim、幽灵K线单日收益钳 ±lim，`analyze`/`load_pools_progressive`（ctx 增 `limit`）与 `stock_web.py` 均传入；②AI页点【开始分析】主线程卡死——`ai_market_brief` 曾在 UI 线程构建激进档轮动闸门（tier_load_panel 18~170s+tier_build_features），拆分：主线程只算轻量指数简报，闸门读后台缓存（10min TTL）+ 冷缓存自动派 `_ai_market_brief_full`（daemon）预热（AI 页打开即触发）；`ai_choose_tier` 改全量版；回测/信号口径零改动；`stock_predict.py` 重新生成；3.2/3.9 节、README 局限与 CHANGELOG 同步 |
| **v6.5.2 热修①**<br>（2026-10-11） | **工具窗非模态化**：工具/基本面/策略消融推荐/全部组合四窗拆除 `grab_set`，与主窗口可同时操作；打开前先销毁旧实例防堆叠；纯GUI行为，回测/信号零改动；`stock_predict.py` 重新生成；3.13 节与 CHANGELOG 同步 |
| **v6.5.2**<br>（2026-10-11） | **AI画线落图**：prompt 追加 ```ai-lines JSON 画线块（6水平价位+2趋势段），`parse_ai_lines()` 校验后存 `res["ai_lines"]`，主图 ACCENT 虚线+AI标签绘制；AI完成即解析重绘，工具栏“AI线”开关，清空/换股同步清线；`APP_VERSION=6.5.2`，`stock_predict.py` 重新生成；3.9 节与 README/CHANGELOG 同步 |
| **v6.5.1 热修③**<br>（2026-10-11） | **SELL冷却独立可配**：`RISK_PARAMS` 每档新增 `sell_cooldown`（默认=买入冷却8/8/3，行为零变化），`_composite_signals`·SELL分支经 `_sell_cd()` 取值（旧缓存缺键回退）；设置→预测参数三档可调（0-30天）、ini 落盘；回测/消融/研究同传 `rp` 自动一致；`stock_predict.py` 重新生成；3.3 节与 CHANGELOG 同步 |
| **v6.5.1 热修②**<br>（2026-10-11） | **多维评分展示与回测单源化**：`analyze()` 展示侧手搓120根循环与 `_composite_signals` 分叉（BOLL回升/回落±1、SELL冷却写死5、展示侧弱势BUY+1），现展示侧直调 `_composite_signals` 全量生成再截后120根；回测/消融零改动，旧缓存与历史数字不变；`stock_predict.py` 重新生成；3.3 节与 CHANGELOG 同步 |
| **v6.5.1 热修①**<br>（2026-10-11） | **预测分位数 OHLC 一致性钳制**：收/高/低独立分位+`INTERVAL_K` 放大致尾部交叉（如 P10 收<低），`_fusion_prediction` 逐分位强制 `lo<=cl<=hi` 且高≥开/收、低≤开/收，`_multi_day_prediction` 逐分位+累计价格双钳制，`live` 钳制后显式再钳；区间只向外扩，P50/上行概率/信号与回测口径不变；`stock_predict.py` 重新生成；3.2 节与 CHANGELOG 同步 |
| **v6.5.0**<br>（2026-10-10） | **档位重构（均衡接管老稳健，新稳健拉长持有）**：①原 beta-Top5 / blend_mom-Top20 均衡策略淘汰（`blend_mom`/`beta*` 评分保留仅研究对照）；均衡接管 v6.4.2 老稳健口径（四口径 `blend` Top10/reb10/buffer10/IC/熔断8%/上证MA20，中期档）；新稳健=老稳健拉长持有（reb10→20、buffer10→20，Top10/IC/熔断8%/上证MA20 不变，长期档；reb/buffer 取自然数未寻优）。②`TIER_BENCH` 四口径均衡切上证（与老稳健同基准；激进仍科创50）；`ai_choose_tier` 提示词 + `RISK_AI_GUIDE` 新增均衡条、稳健条追加 20 日/缓冲20 说明；`backtests/backtest_v61.py` 报告脚注同步（删主板 blend_mom 旧注）。③**全量重跑**（数据截至 2026-09-30）：标准回测 full/val/bull（`research/backtest_v6.5.0_20261010_*`）+ picks10 full/val/bull。全A全期稳健 **+22.1%/-15.5%**、均衡 **+69.3%/-16.4%**（=老稳健）；val +16.1%/+48.9%、bull +45.5%/+88.7%；picks10 全期 +11.3%/+61.2%、val +12.4%/+40.1%、bull +38.4%/+76.4%。**拉长持有在动量策略上全面跑输**（20 日动量配 20 日调仓=信号过期；reb20 相位平均 20 相位、区间起点晚 10 交易日致跨档不完全可比）。④`APP_VERSION=6.5.0`，`stock_predict.py` 重新生成；3.7 节与 README/CHANGELOG 同步 |
| **v6.4.2**<br>（2026-10-07） | **稳健档只做高胜率 + 严格控制回撤**：①`_ablation_weights("稳健")` 0.45/0.25/0.20/0.10→**0.30/0.30/0.30/0.10**（胜率+PF 0.60 主导，Calmar 0.30 保回撤；保守档映射同步，激进不变）；`_pick_one_from_pool` 对保守/稳健强制训练段 **≥8 笔**参选（防 1~2 笔 100% 胜率假策略，回退 ≥3 笔/全量），并兜底过滤 test 候选。②`CFG.RISK_PARAMS["稳健"]` (1.5/1.02/0.94/3/8)→**(1.5/1.015/0.95/3/8)**（+1.5%启动、回落5%即走；仍宽于保守 1%/4%、严于激进 5%/10%）。③四口径 `TIER_CFG*["稳健"]` 新增 **`mdd_guard=0.08`**；`tier_sim_phase` 跟踪相位净值峰值、回撤超 8% 按收盘清仓（`mdd_guard`，跌停/停牌顺延）、清空目标、峰值重置，下个调仓日重建。④**全量重跑**：标准回测 full/val/bull（全A稳健全期 **+69.4%/-16.4%/4281 笔**，原 +73.5%/-19.5%/4180 笔；val +48.9%、bull +88.7%）、picks10 full/val/bull（稳健 +61.2%/-16.6%、val +40.1%、bull +76.4%）。⑤`APP_VERSION=6.4.2`，`stock_predict.py` 重新生成；`RISK_AI_GUIDE["稳健"]` 同步；3.6/3.7/3.8 节与 README/CHANGELOG 同步 |
| **v6.4.1**<br>（2026-10-07） | **预测参数·风险偏好新增 `test`（sm701 模型直出、不消融）+ sm701 新版本代码同步**：①`CFG.RISK_PARAMS["test"]`（ATR 2.5/触发1.05/回落0.90，仅作风控；买卖点不消融），设置页风险偏好下拉自动含 test；`analyze()` 在 test 下跳过消融策略缓存与自动消融弹窗，`strat={"algo":"sm701","mode":"test"}`，信号由 `_sig_sm701()` 概率滞回产出（≥0.55 BUY/<0.50 SELL），并关闭「信号过少→多维兜底」与异动覆盖；新增 `ABLATION_MODES`/`ablation_risk_params()`，消融任务、全量候选过滤、「重选策略」入口显式排除 test；`RISK_AI_GUIDE["test"]`、报告/信息栏、设置页说明同步。②新增 `sm701_prob_map()`（单股历史概率流式读取+mtime 缓存；尾部交易日 `_sm701_live_predict()` 实时复算）与 `_sm701_live_predict()`（`_sm701_live_fill()` 重构为写入包装，实时结果跨单股/组合共用缓存）；`strategy_signals_full` 加 sm701 分支。③**同步 sm701 主文件夹新版本代码到副本**（仅 .py：`train_ablation.py` horizon T+1/T+5/T+10+flow/margin/lhb/events、`eval_calibrate.py`），未复制 7GB 库与在跑回测产物。④`APP_VERSION=6.4.1`，`stock_predict.py` 重新生成；3.4/3.7/3.9 节与 README/CHANGELOG 同步 |
| **v6.4.0**<br>（2026-10-07） | **新增独立实验风险档 `test`（接入桌面 sm701 副本与模型数据）**：①`TIER_CFG*` 四口径新增 `test`（`score="sm701"`、Top10、reb=1 每日重排、无闸门、参考止损 2×20日波动、`experimental=True`）；新增 `tier_default_names()`，默认研究/回测与 AI 自动选档仍只跑稳定三档，`test` 仅显式选择（偏好为 test 时 AI 回退稳健）。②sm701 只读桥接：`sm701_paths()`（默认 `桌面 sm701 (副本)`，`SM701_DIR`/`SM701_DB`/`SM701_MODEL`/`SM701_PRED` 可覆盖）、`_sm701_conn()`（SQLite `mode=ro`，不复制 7GB 扩展库）、`_sm701_stock_info()`（副本 stocks+stock_industry 补名称/行业/PE/换手率）、`sm701_score_matrix()`（历史流式读 `lgbm_output/valid_predictions.csv.gz`；新交易日按副本 `lgbm_model.txt` + `_compute_feats` 实时复算，已对拍 2026-09-29 误差 5.55e-17/相关 1.0；缓存 key 含库/模型/预测 mtime）。③GUI 每日荐股下拉、设置→荐股偏好、工具→test(sm701) 当前目标持仓提供手动入口，持仓页标注 sm701 数据源与日K日期；CLI `--tiers --tier test`。④**口径冲突备案**：sm701 标签为次日 open→close 截面 alpha（A股 T+1 不可当日卖出），与本引擎 T 收盘成交错位；实测 test（Top10 日调仓、全A、含费用、2024-01-02~2026-09-30）总收益 -96.0%/年化 -69.1%/回撤 -96.0%，同区间 sm701 自报样本外 Top10 年化净 +49.0%，两组数字不可互推，GUI 报告/荐股页与 README 已加显著提示。⑤`APP_VERSION=6.4.0`，`stock_predict.py` 由 `build_cli.py` 重新生成；3.7/3.10 节与 README/CHANGELOG 同步 |
| **v6.3.3**<br>（2026-10-06） | **信号胜率加「交易明细」子页 + 重选策略改「全部组合」窗口**：①`_bt_events` 新增可选 `detail_out`（逐笔记 买入/卖出日期·价格·收益·原因：信号卖出/ATR止损/移动止盈/持仓中），`_bt_segments(detail=True)` 为全期/训练/验证附 `detail`（默认 False 口径/性能不变）；工具→信号胜率新增「交易明细」子页 Treeview（按段筛选、点列头排序、盈亏着色），导出 txt 追加明细段、JSON 新增 `trades_detail`（full/train/val，`full` 不再带 `_rows`）。②`run_ablation` 返回新增 `candidates`；新增 `load_full_ablation` 流式读 `strategy_ablation_per_stock.json`（约600MB：行扫 code→偏移索引 + 按需 raw_decode，首次~4s、随后秒开）；「重选策略」改开「全部策略组合」窗口——全部算法×风险档候选 + 14 种排列方式（推荐/算法/风险档分组、训练/验证综合评分/年化/胜率/Calmar/回撤/交易数），任选应用或窗口内本地重算，无研究覆盖自动回退本地消融；三档弹窗加「全部组合…」入口。③`APP_VERSION=6.3.3`，`stock_predict.py` 重新生成；3.6/3.8 节与 README/CHANGELOG 同步 |
| **v6.3.2**<br>（2026-10-05） | **设置窗口 PyCharm 式分区导航 + 指标参数可调**：①设置由单页滚动改「左分区 Treeview + 右内容页」，分区=外观/预测参数/指标参数/荐股/AI 接口/关于，窗口随页自适应、底栏固定、滚轮递归绑定；作者信息移至关于页最下方。②`CFG` 新增 13 个指标参数（MACD 快/慢/信号 12/26/9、KDJ 9/3/3、RSI 6/12、BOLL 20/2.0、ADX 周期/平滑/阈值 14/14/20），ini `[inds]` 持久化（`_load_ind_cfg`/`set_ind_param`/`IND_RANGES`/`IND_DEFAULTS`，MACD 自动慢线>快线）；`calc_macd/kdj/rsi/boll/adx` 缺省读 `CFG`，`calc_adx` 新增 `smooth` 分离 DX 平均与 Wilder 周期；分析/打分/消融/逐股回测/研究脚本共用，标签动态显示；默认值与旧硬编码逐元素一致（回归对照通过），历史结果不变、未重跑。③`APP_VERSION=6.3.2`，`stock_predict.py` 重新生成；3.13 节与 README/CHANGELOG 同步 |
| **v6.3.1**<br>（2026-10-05） | **稳健档收紧（IC 确认层 + Top10 + 换仓缓冲带）+ 买卖点稳健档更严格**：①`TIER_CFG*["稳健"]` 四口径由 `blend` Top20 改 **Top10 + `hold_buffer=10` + `ic_filter=True`**；`tier_eval`/`tier_picks_stats`/`tier_latest_picks` 支持**档位级 ic_filter**（全局 `ic_filter=True` 仍强制全档），`tier_sim_phase` 新增 `hold_buffer`（在位股排名 `top+buf` 内保留）；②`tier_sim_phase` 修正「实际买入加入 target」——原实现下整手/涨停跳过后买入的标的次日被旧目标误卖（该修正令均衡/激进旧数字小幅变化，全A 均衡 +56.2→+61.6%）；③`CFG.RISK_PARAMS["稳健"]` `buy_th 2→3、cooldown 5→8`（与保守档同入场门槛、止盈更宽，n=300 实测买点信号 -28%、中位年化基本不变）；④**全量重跑**：标准回测 full/val/bull 四口径（全A 稳健全期 **+73.5%/-19.5%/4180 笔**，原 +30.2%/-8.6%/9708 笔；val **+50.5%**、bull **+87.9%**；主板 +49.7%/-22.5%、ETF +9.5%、全A含ETF +69.6%）、picks10 full/val/bull（10 万口径稳健 +65.6%/-19.7%、val +43.5%、bull +78.7%）、`dashboard.html` 重建；配对实验备案：IC+Top10 无缓冲 +83.0%/4480 笔（1M），缓冲带10 = +73.5%/4180 笔；Top20 加缓冲仅 -3% 交易（前 20 名换手极快）；换手上限方案降换手 -35%~-50% 但全A val 受损未采用；⑤`APP_VERSION=6.3.1`，`stock_predict.py` 由 `build_cli.py` 重新生成；3.6/3.7 节、README/CHANGELOG 同步 |
| **v6.3.0**<br>（2026-10-04） | **异动·全市场相似历史（可回测）+ 分析页行业/换手率显示**：①新增 3.15 节——`analog_scan` 检测近 20 日「单日/5日累计超自身历史 99.5 分位（底线 5%/10%）」的异动（精确逐日因果分位，无前视）；`_analog_events` 全A（剔 ETF）因果异动事件表（`_analog_flag_panel` 每 20 日重算、跨股向量化，约 8.6 万例，构建 ~24s，进程内缓存 + 锁），按 K线形态/事件后路径/量比/换手率（`et_shares`）/RSI14/波动率/r5 加权距离取 Top50，统计「事件后第 k 日」未来 1/3/5 日与封板率；激进/均衡档方向明确（≥55% 且均收正 / ≤45% 且均收负）时覆盖近端买卖点并改 `band_algo`，激进档封板率≥30% 附打板价，样本分歧维持原策略；设置页可关（ini `[predict] analog_override`）。②**参与回测**：`_sig_analog` 因果生成历史信号（状态窗口步长 2 日、仅方向变化），并入图表/单股 `bt_stats`，并进消融候选池（GUI + 研究 gens、`strategy_signals_full`、逐股导出、三档选型），候选池 12 算法 × 3 档 + 多维评分 = 39；研究消融 `--limit 40` 冒烟通过。③报告标题 `名称(代码)[行业]` + 现价后换手率，顶栏/侧栏同步；`_fetch_quote_tencent` 解析 f38/f39/f46。④`tier_load_panel` 改游标流式 + SQL 前缀过滤（全库 800 万行不再 fetchall），输出逐元素一致、单进程峰值 3.6GB→505MB（消融多 worker OOM 回归修复）。⑤**全量产物重跑**：消融 7236 对象/7183 有效 5123s（analog 入选 保守 98/稳健 132=1.84%/激进 91=1.27%；候选 IC1 中位 +0.058、IC5 +0.041）、三档选型刷新 GUI 缓存与 `ablation_gui_cache.json`、逐股导出 6901 只（analog 321 行/156 只）、标准回测 full/val/bull 三段（数字与昨日一致）、`dashboard.html` 重建且消融表加「异动相似入选」列。⑥`APP_VERSION=6.3.0`，`stock_predict.py` 重新生成；CHANGELOG/README 同步 |
| **v6.2.4**<br>（2026-10-03） | **换手率/动态PE/PB 入库 + 生产端亏损过滤 + IC 中位卡片**：①`stocks` 表加 `turnover/pe/pb`（启动迁移），东财 clist 扩字段 f8/f9/f23，新增腾讯行情备用通道 `refresh_valuation_tx`（60只/批，7285 只实测全部入库），代码表刷新尾部自动 only_missing 补缺；②`tier_latest_picks` 默认剔除动态 PE≤0（`picks_exclude_loss`，ini `[picks] exclude_loss=0` 可关；缺失不过滤），picks 增 `pe/turnover`，实测剔除 1765 只亏损股；**不参与历史回测**（无时点估值数据）；基本面工具加估值快照行；③仪表盘每只股回测页新增「IC 中位（T+1/T+5）」卡片（与收益中位分开）；`APP_VERSION=6.2.4`，`stock_predict.py` 重新生成；README/CHANGELOG 同步 |
| **v6.2.3**<br>（2026-10-03） | **档位重定名（四档 → 三档，全库去除「高风险」名）+ 三工具性能优化**：①组合档 `TIER_CFG*` 四键改三键——原「稳健」（blend_mom 0.6）策略淘汰；原「均衡」→ 稳健（blend 等权/10 日）、原「激进」→ 均衡（全A β / 其余 blend_mom0.7）、原「高风险」→ 激进（rotate + 轮动闸门 + 打板，策略逐字段未改）；`TIER_BENCH`/GUI 每日荐股 MODES/设置偏好/AI 引导与选档提示/弹窗/导出下拉/菜单标签全部三档化；`CFG.RISK_PARAMS` 删第四组「高风险」(6.0,1.15,0.80,1,2)，买卖点/消融/逐股回测改三档（保守/稳健/激进），消融候选 12 算法 × 3 档 = 39；`_ablation_weights`/`_pick_one_from_pool`/推荐档/高波动回退同步；研究脚本与仪表盘档位列表三档化，旧四档批次归档 `research/legacy_batches/`；全量产物重跑（消融 7183 只/1404s、tier_picks+GUI 缓存 7183 只、逐股导出 3 档 20703 行/223s、标准回测 full/val/bull 三档批次、10 万组合三档）；②三工具性能——`stock_backtest_export.py` 删双跑+信号缓存（**2.4 倍**，400 行对拍零差异）、回填每股请求 **5→3**（`_BF_RAW_HINT`，约省 100 分钟）、`data_clean.scan` 游标流式（stats/问题清单与旧实现逐字节一致）、`backtest_v61.py` 并行粒度升为口径×档位（默认拉满 CPU）；`APP_VERSION=6.2.3`，`stock_predict.py` 重新生成；CHANGELOG/README 同步 |
| **v6.2.2**<br>（2026-10-03） | **GUI 打通研究消融（四档批量缓存 + 弹窗优先读研究结果）**：`tier_picks_from_ablation.py` 新增写 `research/ablation_gui_cache.json`（四档全量，与 `run_ablation` 返回同构：mode_candidates/recommend/bars/train_n/val_n/vol_ann，train/val 精简 ann/mdd/winrate/trades/pf；7184 只 14.5MB）；`stock_gui.py` 新增 `load_research_ablation`（mtime 自动重载、5 日 TTL、缺失回退），`_ensure_strategy` 无策略缓存时优先读它弹窗免本地重算（读不到才本地消融 3~5 分钟/只），「策略消融」手动重选同样秒开研究四档；`APP_VERSION=6.2.2`，`stock_predict.py` 重新生成；ARCHITECTURE 4.1 与 README 同步 |
| **v6.2.1**<br>（2026-10-03） | **基本面信息工具 + 仪表盘 IC 中位数/指标表格 + 消融重跑（量比/LGBM 入研究池）**：①工具窗新增「基本面」页签——`fetch_f10_metrics`（东财 datacenter F10 主要指标 `RPT_F10_FINANCE_MAINFINADATA`，12 期报告期倒序，双 host 容灾 + `em_f10` 熔断 + 6h 缓存）+ `fundamentals_summary` 本地规则分析（成长/增收不增利/扣非背离/ROE 分级/现金流覆盖/负债率、评分制结论），GUI 表格 + 分析文本 + 小屏菜单入口；②`v61_dashboard.py` 组合净值曲线下方新增组合指标表与消融汇总表（`collect_ablation` 读最新 `ablation_v*/summary.json`，含 **IC1/IC5 中位数**、IC5 为正占比、训练/验证年化中位、牛熊中位）；③`backtest_strategy_ablation.py` 研究池 `gens` 补齐 v6.1.10 只加了 GUI 的 量比/LGBM（9→12 信号），每候选新增描述性 `ic1`/`ic5`（不参与选型），summary 聚合 IC 中位数；**安装 lightgbm 4.7.0 + scikit-learn 1.9.1**（此前 sklearn 缺失致 LGBM fit 静默失败、lgbm 候选恒空）；**全量消融重跑**（7236 对象、有效 7184、1382s）：稳健档 lgbm 入选 784 只（10.9%）、IC1 中位 +0.018 / IC5 中位 +0.081（75.3% 为正），`tier_picks.json` 与 GUI 策略缓存刷新、dashboard 重建；④`APP_VERSION=6.2.1`，`stock_predict.py` 由 `build_cli.py` 重新生成。2.1/3.13/4.1 节与 README/CHANGELOG 同步。**热修①**：v61_dashboard 模板 JS 注释内 `v*/` 提前闭合块注释致整页语法错误（批次/图表全空，node --check 把关）；`_style_ttk` 补 Treeview/Heading 深色样式（修复基本面表格白底白字不可读） |
| **v6.2.0**<br>（2026-10-03） | **荐股确认层 + 10 万元荐股组合回测**：①**荐股逻辑改造**——新增 `tier_ic_confirm`（个股历史信号 IC 确认层：滚动 120 日窗「近5日收益→未来5日收益」Pearson IC，cumsum 向量化 + 行分块控内存，缓存 `_TIER_CACHE["ic"]`；确认 = IC>0 且 t≥2 且样本对≥60 且 T-1 日 MA20/60 多头趋势在场——IC 与指标综合考量、自然数阈值防过拟合，当期覆盖约 100/6317 只）；`tier_sim_phase` 增 `ic_ok` 参数（调仓候选先过确认再按评分取 TopN，不足宁缺毋滥）、`tier_eval` 增 `ic_filter`/`capital`、`tier_latest_picks` 增 `ic_filter`/`top_n`（picks 输出 `ic` 字段）；GUI 每日荐股四档模式改走 IC 确认 + **Top10**（资金按 top 均分，10 万=10 只×约1万，组合口径而非每只 10 万）；②**新回测项目** `backtests/backtest_picks10.py`——10 万元组合总资金荐股回测（Top10、每档各自调仓节奏 稳健20/均衡10/激进10 日、相位平均、全部费用约束）；**本金规模影响结果**（整手粒度+高价股预算约束，与 100 万口径不可直接互比）；全期三档：稳健 +7.1%/均衡 **+69.1%**（超额+49pp）/激进 +33.9%，样本外 均衡 **+48.2%**（Sharpe 2.96）/激进 +28.1%/稳健 +9.1%，强势段 均衡 **+81.1%**/激进 +44.9%/稳健 +32.9%；IC 层贡献对照（同本金同 Top10 无 IC）：均衡 +18.8%→+69.1%、激进 +4.0%→+33.9%、稳健 full +14.6%→+7.1%（回撤变差但 val/bull 更优）；③`APP_VERSION=6.2.0`，`stock_predict.py` 由 `build_cli.py` 重新生成。3.7/4.1 节与 README/CHANGELOG 同步 |
| **v6.1.11**<br>（2026-10-03） | **稳健档偏动量重做（四口径 blend 等权 → blend_mom 0.6/0.4）**：等权低波会系统性挤出医药/科技等高波动成长股（低波分位差恒定，动量再强也进不了 Top20，当期 Top20 长期被青岛港/煤炭/银行/电力类霸占）；四口径 `TIER_CFG*["稳健"]` 改 `score="blend_mom", mom_w=0.6`（top/reb/闸门不变）。回测依据（全A/主板/ETF/全A含ETF，相位平均含费用）：全期 +14.6→+18.4%、+18.8→+21.8%、+10.5→+14.8%、+25.9→+26.7%，样本外 +0.8→+3.1%、+2.7→+4.9%、+1.6→+2.4%、+1.4→+1.5%，强势段 +11.4→+15.7%、+11.2→+15.1%、+24.2→+30.7%、+21.9→+21.3%，回撤基本不变（ETF -10.7→-12.3%）；**动量短名单（Top50/80/120 内低波精选，全期 -51%~-17.7%）与 60 日动量口径（全期 +10.4%、样本外为负）经回测证伪**——A 股 20 日动量 Top 全为妖股/ST，低波项是崩盘过滤器，故仅做权重平移不做结构改动；`tier_make_score` docstring 与 GUI 荐股文案、`backtests/backtest_tiers.py` 注释同步，`blend` 评分保留（均衡档/研究对照用）。`APP_VERSION=6.1.11`，`stock_predict.py` 由 `build_cli.py` 重新生成；README 全期/分段表稳健行与策略原理同步（research/v61_report* 批次未重跑）。3.7 节与 README/CHANGELOG 同步 |
| **v6.1.10**<br>（2026-10-02） | **消融增「量比 / LGBM」 + BOLL 独立打勾 + 指标线颜色 / 粗细自定义**：①`ALGO_LABEL` 加 `vol_ratio="量比放量"` 与 `lgbm="LGBM预测"`（新增 `_sig_vol_ratio` 复用 `vol_ratio_at` 阈值 ±1.5/0.5；新增 `_sig_lgbm` 用 `LGBMRegressor` 因果滚动训练，每 50 根用「当日及以前」8 维特征 ret5/10/20+rsi6+boll_pct+macd_diff+kdj_diff+vr 重训一次预测次日收益，±0.5% 阈值 BUY/SELL，**lightgbm 缺库静默返回 []**——当前环境未装亦能正常消融，仅这一个候选空集）；`gens` 池 11 算法 × 4 风险参数 + 4 多维评分 = 48 候选；`strategy_signals_full` 与主图策略信号重算两处同步；弹窗文案「9 算法」→「11 算法」；②BOLL 改独立 `self.show_boll = BooleanVar(True)`（工具栏 `MA5/10/20/30/60` 旁加 BOLL 复选框，**不再占用副图**），三轨分别 `boll_on[up/mid/low]`；副图 combobox 移除 BOLL，新增「量比」`__draw_vol_ratio`（近5/前15 量比折线 + 0.8/1.0/1.2 三道阈值 + `vol_regime` 标题尾标），`analyze.res["ind"]` 加 `vr_arr` 并切片入 view，十字光标 hover 加「量比:X.XX」；废弃的 `_draw_bollpct` 删除；③设置页新增「指标线：颜色 / 粗细（自定义）」——线粗度 Spinbox `1~3`（默认 1，比旧版 `width=2` 细一档）+ MA5/10/20/30/60 与 BOLL 上/中/下轨共 8 个色块按钮（`tkinter.colorchooser.askcolor`）+ 「恢复默认」按当前主题刷回；模块级助手 `ma_color(nn)`/`boll_color(key)`/`ind_w()`，`apply_theme` 新增 `ma_colors`/`boll_colors` 覆盖参数；模块级常量 `IND_LINE_W=1` 与 `IND_BOLL_COLORS={up/mid/low}`；ini `[ui]` 段加 `ma_colors`/`boll_colors`/`ind_w` 三键启动加载；`_line(width=2)` 改为默认 `ind_w()`，旧固定 `width=2` 的支撑/压力线、5日均量线、ADX 线统一收窄；`APP_VERSION=6.1.10`，`stock_predict.py` 由 `build_cli.py` 重新生成，**本轮按用户要求不重跑**回测（沿用 v6.1.9 批次）。3.8/3.13 节与 README/CHANGELOG 同步 |
| **v6.1.9**<br>（2026-10-01） | **高风险档重做为「新开发的高风险策略」（板块轮动 + 大盘降权 + 高风险偏好）**：①组合层四口径 `TIER_CFG*["高风险"]` 改为 `rotate` 评分（`0.5·rank(sector_ret20)+0.5·[0.7·rank(ret20)+0.3·(1−rank(vol20))]`）+ 板块轮动闸门（`tier_make_rotation_gate`：`0.6·行业广度+0.4·上证MA20 ≥ 0.35`，大盘权重由 100% 降至 40%，全期开闸 1010/1636=62% > 旧闸门 777/857）+ Top5/10 日 + 打板；新增 `tier_sector_features`（行业等权 `ret20`、行业广度，缓存 `_TIER_CACHE["sec"]`）、`tier_build_gate` 分派、`cfg.gate_mode="rotation"`；②`CFG.RISK_PARAMS["高风险"] = (6.0, 1.15, 0.80, 1, 2)`——宽止损/慢止盈/快再入场，**删除 500 日 MDD 止损机制**（`_mdd_stop_dist` 及 `dd_window` 分支）与旧档位实现；③旧档位名统一重命名为「高风险」（GUI/CLI/AI 文案/回测脚本/仪表盘/文档），删除废弃的旧选型扫描脚本与留档产物，`stock_predict.py` 由 `build_cli.py` 重新生成，`APP_VERSION=6.1.9`；④全期/样本外/强势段/逐年/逐股回测重跑。3.6/3.7/3.8/4.1/4.4 节与 README/CHANGELOG 同步 |
| **v6.1.8 热修①**<br>（2026-09-30） | **键盘精灵默认清空搜索栏 + 设置界面适配 dock/任务栏**：①**同花顺式键盘精灵**——按下可打印字符自动聚焦搜索框时，**新一次搜索先清空搜索栏**再从该字符开始（搜索框自身有焦点时同样生效，如启动预填/上次分析残留的 `002241`，此前会被拼成 `0022416`）；同一次会话内连续输入正常追加，Backspace/粘贴等手动编辑视为会话内继续；回车与小键盘回车（`<Return>`/`<KP_Enter>`）均可选中候选或开始分析；Esc/焦点离开/开始分析（`run()`）结束会话，下次输入重新清空。实现：新增 `_wiz_active` 会话标记与 `_search_end()`（关下拉+会话复位），`_global_key` 不再对搜索框自身直接跳过，`_search_key` 在文本非空时维持会话并排除 `KP_Enter`，同时过滤不可打印键（顺带修复非输入控件下 Backspace 会把 `\x08` 写进搜索框的隐患）；②设置界面布局——`open_settings` 的 `maxh` 从 `int(screenheight*0.88)` 改为基于 **`winfo.vrootheight`**（已扣除任务栏/菜单栏的可用区）×0.88 再扣 40px 给标题栏/阴影，`_center_win` 同步切换到 `vrootheight` 算 y，保证窗口底部不被 dock/任务栏遮挡（小屏分支仍强制全屏）；其他对话框（信号胜率/工具/关于 等较小窗口）同步受益。`APP_VERSION=6.1.8` 不变；`stock_predict.py` 由 `build_cli.py` 重新生成。CHANGELOG 顶部新增 ㊺条 |
| **v6.1.8**<br>（2026-09-28/29/30） | **高风险 档改激进破甲版（配置复制激进 + 打板 + 按历史最大回撤止损）+ P0/P1 性能口径 + P0 二轮修复**：①组合层四口径 `TIER_CFG*["高风险"] = dict(TIER_CFG*["激进"], allow_limit_up=True)`（该实现于 v6.1.9 重做并删除）；②`CFG.RISK_PARAMS["高风险"]` 入场同激进（买点门槛1/冷却3），止损改**入场前 500 日个股历史最大回撤**（新增 `_mdd_stop_dist`，限幅 8%~50%；未盈利=入场价−MDD、盈利后=峰值−MDD；历史不足 60 根回退 ATR4.0/回落12%），`_bt_events`/`_bt_simulate` 双引擎支持，生产端 `tier_latest_picks` 的 高风险 参考止损同步为 MDD 口径；③`_ablation_weights`/`_pick_one_from_pool` 的 高风险 目标改与激进一致（偏年化+Calmar）；GUI/AI 文案（`RISK_AI_GUIDE`、`ai_choose_tier`、设置页/消融弹窗/菜单版本号）同步「激进破甲」并升 `APP_VERSION=6.1.8`；④P0：`_bt_simulate` 年化口径与 `_bt_events` 对齐（区间起点、下限 0.25 年）；⑤P1：三大回测脚本并行 + 跨档指标复用——`backtest_v61.py` 4 口径多进程并行（父进程预热面板+特征后 fork 继承，全期 **127.9s→74s**）+ `stock_backtest_export.py` 逐股 `map+chunksize=20` + 默认 workers 4→8 + 4 档共用 ATR(14) + composite 4 档共用 `_composite_precompute`（**260s→204s**）+ `backtest_strategy_ablation.py` `map+chunksize` + 默认 workers 8→16（**509s→373s**）；⑥P0 二轮修复（2026-09-30）：高风险 档强制 `RISK_PARAMS["高风险"]`（v6.1.7 高风险 改激进破甲版起 高风险 档实际可能跑激进 ATR 止损、500 日 MDD 形同虚设，perstock 高风险 与激进数字完全相等）+ 生产端 高风险 MDD 改用 `d+2` 与回测引擎口径对齐 + 过拟合相关 docstring 修复。组合引擎无止损，组合层数字与 v6.1.7 高风险 改激进破甲版完全一致（浮点 <0.01pp）；perstock 高风险 修复后总收益中位 +63.22%→+37.24%（-25.98pp），胜率 50%→56%（+6pp），盈亏比 2.21→1.48（-0.73），验证段 -1.87%→-2.62%，其他档不受影响。3.6/3.7/3.8/4.1/4.4 节与 README/CHANGELOG 同步 |
| **v6.1.7 热修④**<br>（2026-09-28） | **仪表盘导出完整回测数据 + 全量回测命令**：顶部「导出全量数据(JSON) / 导出指标CSV / 导出曲线CSV / 全量回测命令」；每只股页「导出当前筛选CSV」（尊重筛选排序）、单股页「导出本记录JSON」（含曲线与 T+1/T+5）；文件页命令块（全期+val+bull+yearly+逐股）；浏览器端 Blob 下载，gjs 运行级验证。4.1/4.2 节与 README/CHANGELOG 同步 |
| **v6.1.7 热修②**<br>（2026-09-28） | **AI 提示词按风险偏好 + 风险偏好入口补 高风险**：`RISK_AI_GUIDE`/`ai_system_prompt()`（保守<稳健<激进<高风险；激进/高风险 禁用「等企稳/观望」搪塞，高风险 允许打板与集中仓位），系统提示词与首轮上下文均注入且随风险偏好变化使 hash 变化（自动重问、不复用旧答案），`ai_choose_tier` 用基础提示词；逐股导出 `tiers` 加 高风险（4 工作表）、单档模式修正为固定该档参数并支持 高风险，`tier_picks_from_ablation` 四档选型/推荐、GUI 导出下拉「四档(分表)+高风险」、激进档多交易兜底扩至 高风险。3.9/3.6/4.1 节与 README/CHANGELOG 同步 |
| **v6.1.7 热修①**<br>（2026-09-28） | **买卖点风险偏好新增 高风险 档（高赔率·低频）**：`CFG.RISK_PARAMS["高风险"] = (atr3.5 / 触发+5% / 回落10% / buy_th2 / cd8)`——宽止损 + 慢止盈、比稳健更少交易；`_ablation_weights` 增 高风险 目标（PF 0.45 / Calmar 0.25 / 年化 0.20 / 胜率 0.10，偏赔率），`_pick_one_from_pool` 按档映射目标，`run_ablation` 输出四档 `mode_candidates` + 日志 + 推荐，弹窗 `order` 与高波动回退加入 高风险，设置页风险偏好下拉自动含 高风险；参数由 300 只 × 400 根同源对照选出（赔率中位 1.73 / 年化 +2.0% / 均笔 11.7，对照稳健 1.69/-1.0%/14.1 笔）。3.6/3.8 节与 README/CHANGELOG 同步 |
| **v6.1.7**<br>（2026-09-27） | **新增第四档 高风险（高赔率·低频·允许打板，四口径）**：`TIER_CFG`/`_MAIN`/`_ETF`/`_ALLETF` 各加 `高风险`，统一 `blend_mom`／Top5／20 日调仓／MA60 闸门（全A/主板/全A含ETF=科创50门，ETF=创业板指门），主基准科创50、`allow_limit_up=True` 解除「涨停不买」（回测 1.3%~1.9% 买在涨停价）；`tier_sim_phase` 辨识 `cfg.allow_limit_up`，`tier_build_features` 增 `beta60_star`（对科创50 β）、`tier_make_score` 增 `mom`/`beta_star`（扫描后证伪/弃用）；`ai_market_brief` 增科创50 与四档闸门、`ai_choose_tier`/GUI 荐股 MODES/设置偏好加 高风险；生产端 `tier_latest_picks` 输出 `limit_up` 标记并在报告/列表提示打板口径；新增初版高风险档选型扫描脚本（100+ 组合扫描 + 闸门/邻域复核；已随 v6.1.9 档位重做删除）；`APP_VERSION=6.1.7`，全期/样本外/强势段四口径重跑（`research/backtest_v6.1.7_*`），`v61_charts`/`v61_dashboard` 档位列表加 高风险。3.7/4.1/4.2 节与 README/CHANGELOG 同步 |
| **v6.1.6 ⑤**<br>（2026-09-27） | **每只股回测事件股检测 + 仪表盘默认剔除**：`sz000578` 全期 +2564% 核查为 2007-07-20→2008-03-11 借壳复牌（复权 +603%，不复权约 4.8→30.2）的停牌穿越收益；`stock_backtest_export.py` 加「事件」列（单日复权\|涨跌\|>44% 或相邻K线间隔>90天，`run_meta.event_codes`=180/6897），`v61_dashboard.py` 每只股页加「排除事件股」勾选（默认开）并从卡片/表格统计剔除；新批次 `perstock_backtest_v6.1.6_20260927_220255`（8 进程 329s）。4.1 节更新 |
| **v6.1.6 ④**<br>（2026-09-27） | **标准回测批次补齐 + README 同步**：`backtest_v61.py` 全期四口径重跑生成 `research/backtest_v6.1.6_20260927_213721_full/`（125s，`adj=mul_qfq_sina`），仪表盘「回测批次」默认与 `v61_report.*` 最新副本切到 v6.1.6；`all`/`main` 与 v6.1.5 全期批次逐项一致，`etf`/`all_etf` 因 20:40-20:42 GUI 预取修订部分 ETF/LOF 复权数据而小幅漂移（ETF 激进 +28.8%→+28.2%）；README 第四节 ETF/全A含ETF 单元格与版本化目录同步。4.1/4.2 节流程不变 |
| **v6.1.6 ③**<br>（2026-09-27） | **每只股回测导出改多进程 + 自动刷新仪表盘**：`backtests/stock_backtest_export.py` 回测主体是纯 Python 逐根循环（GIL 串行），原 `ThreadPoolExecutor` 下 GUI「并发」开再大也只用约 1 核；改 `ProcessPoolExecutor`，`--workers`=并行进程数（默认 4），任务按股票拆分（每只只读库、无共享状态），mode/bars/db 经 initializer 注入（兼容 forkserver/fork/spawn），进度改 `as_completed`；60 只三档实测 5s→2s，workers=1/4 产物逐行一致；跑完自动刷新 `dashboard.html`「每只股回测」页（同 `backtest_v61` 刷新链，失败不影响产物；页内选择器标注「导出批次」，与「回测批次」区分）；GUI/CLI 算法链未动。4.1/4.2 节更新 |
| **v6.1.6 ②**<br>（2026-09-27） | **仪表盘默认批次 + 面板/消融口径统一**：`dashboard.html` 默认改选最新「全期+新复权口径」批次（原默认最新 ts=分段 val/bull，与 README 不一致），2026-09-27 切换前的批次/`gui_backtests`/`perstock` 导出打 `legacy` 标并标注作废；产物新增 `adj="mul_qfq_sina"` 口径标记（`backtest_v61`/`bt_common`/GUI 导出 JSON）。抽出 `_bt_segments`（`_bt_events` 同引擎，val=max(200,n/4)）供「信号胜率」面板与每只股导出共用，`_bt_events` 补 closed/floating/avg/盈亏比/逐笔字段（向后兼容），弹窗/面板/导出逐项一致（sz002241 验证集由 10 笔/-7.0% 对齐为 9 笔/-6.95%）。旧口径产物已重跑：消融 `ablation_v6.1.6_*` + 选型（7179 条策略缓存）+ `perstock_backtest_v6.1.6_*`。3.6/4.1/4.2 节更新 |
| **v6.1.6 ①**<br>（2026-09-27） | **荐股新增 18 策略共振综合**：GUI 荐股下拉「综合(旧评分)」→「综合(18策略)」，移植 chaodi 通达信口径 18 策略引擎进 `stock_gui.py`（自包含、CLI 同步）：全市场单次扫描（500 根、乘法前复权、真实换手、逐策略基础过滤、权限/股票池）→ 各策略候选池 min-max 打分 → 综合分=命中策略数×100+均分；500 只×18 策略与源引擎对拍一致；旧 `daily_picks` 保留供 `backtest_picks.py` 历史回测；`APP_VERSION=6.1.6`。3.14 节新增 |
| **v6.1.5 热修⑬**<br>（2026-09-27，版本收尾） | **筹码峰柱改细横条**：柱高由 `≈1.15×桶距、上限 8px`（连片实心楔形，视觉过粗）改为 **`0.5×桶距、上限 3.5px`**（同花顺式细条+间隙），峰形更清晰；支/压标签预留宽度保持不变。3.5 节更新；版本收尾 tag `v6.1.5` |
| **v6.1.5 热修⑫**<br>（2026-09-27） | **筹码峰标签遮峰修复 + 文档规范化 + 新口径回测重跑**：①K线图「支/压」标签（黑底框）原右对齐到价格条左侧，会压住筹码峰最厚带/峰尖——现筹码柱先为标签预留宽度（`lab_reserve`，标签区与柱体完全错开，仍是最后绘制不被柱体盖住）；②README 重构为**用户向**（功能/快速开始/回测摘要/数据/局限 + 文档索引），历史变更流水迁入新增 `CHANGELOG.md`（`AGENTS.md` 约定同步改为写 CHANGELOG）；③数据层切换新浪因子乘法口径后全量重跑标准回测（全期 118s / 样本外 / 强势段，四口径×三档），README「回测报告」同步新数字，旧 hfq 仿射口径数字全部作废。3.5/4.2 节更新 |
| **v6.1.5 热修⑪**<br>（2026-09-27） | **清洗程序防截断 + 降误报 + 截断修复 + 复权口径全链切换**：`data_clean.py` 迁移深度改 `max(库内根数, --depth=2400)` 按需翻页（旧版固定 2 页 ≤1600 根，热修⑩ force 修复把约 370 只长历史股截断、全库少 28.2 万根），新增 `keep_head/keep_tail` 防缩水守卫（`--allow-shrink` 才可覆盖）；扫描判定与 `stock_gui._bars_anomalous` 完全同规则（新股前10根/停牌复牌/现名回溯ST/ETF折算/指数豁免），越界 779→59 只、low_price 40→0、停牌 1316→41，新增孤立代码与北交所停更统计，扫描 238s→40s；新增 `--repair`（GUI 数据工具「截断修复」）重拉浅历史；新增 `--check-adj`「复权失真体检」检出腾讯 hfq 为分段仿射（浦发 0.63/茅台 0.82/申华 1.75），随后**全链切换**为「腾讯不复权 × 新浪累计复权因子」真乘法后复权（`stock_gui._fetch_tencent_mul/_bf_fetch_one`、`backfill_full.py`、`sync_adjust.py`、`data_clean._hfq_mul`；ETF/LOF 退 qfq，指数用不复权），全库 `--all-adj --force` 重迁**完成 7103/7105**（2 只防缩水保留），完工 `--check-adj` 300 只**失真 0**、全库扫描结构异常 0/越界 10 只；旧口径回测/因子/策略缓存需重跑。2.5 节与 `reports/数据异常报告_20260927.md` 更新 |
| **v6.1.5**<br>（2026-09-26） | **版本 6.1.5 + 回测产物版本化 + 全样本重跑 + 本地网页仪表盘**：新增 `APP_VERSION=6.1.5`（关于页/AI UA/回测目录共用）；`backtest_v61.py` 每次运行自动建 `research/backtest_v<版本>_<时间戳>_<区间>/`（report/run_meta/tables CSV 含 `equity_curves.csv`/charts SVG），并在 research 根保留最新副本；`tier_eval` 新增相位平均净值曲线；新增 `v61_dashboard.py` → 自包含 `research/dashboard.html`（研究收益曲线/指标对比/箱线 + GUI 单股回测，file:// 直开）；GUI 导出新增 JSON 并留档 `research/gui_backtests/`；全样本四口径重跑（数据截至 2026-09-24，109s，10 图/6 表）。4.1/4.2/4.4 节更新 |
| **v6.1.5 热修①**<br>（2026-09-26） | **工具→信号胜率面板显示修复**：`_draw_curve` 重绘前 `cv.configure(bg=BG)` 跟随主题（修复切主题后画布保持旧底色、验证区变"白块"/黑底的问题），验证集底纹改 `AXIS_TXT`+`stipple="gray12"`（三种主题通用）；`run_bt` 结束 `yview_moveto(0)` 结果文本回顶，直接展示全期/训练/验证三段。3.6 节更新 |
| **v6.1.5 热修②**<br>（2026-09-26） | **消融选型加"近端子窗一致性"**：`_ablation_ranks` 抽出打分（train/recent 两窗口），`_ablation_recent` 取最近 250 根回测，`pick_ablation_consistent` 要求全窗前 25%（下限3）∩近窗前 25%（下限2），交集内取全窗最优；交集为空回退该档「多维评分」（防旧 regime 选型在风格切换后沉默，实测 688012 由 RSI·稳健回退为多维评分）；`run_ablation` 输出 `pick_notes` + 日志；全库研究脚本 `backtest_strategy_ablation.py` 同步；策略缓存 5 日不变。2.7/3.8 节更新 |
| **v6.1.5 热修③**<br>（2026-09-26） | **UI 优化（三主题统一，参照主流桌面软件）**：主题新增 `BORDER/HOVER_BG/SEL_BG/ACCENT/LOG_BG`；`_style_ttk` 全量升级（按钮/输入/下拉/滚动条/标签页/分隔线/复选单选 的内边距·边框·hover/focus 色，主按钮 `Tool.TButton`）；主界面日志/自选池/侧栏/状态栏去硬编码色，列表选中与 Text 内边距统一；`_center_win` 统一弹窗居中；工具窗画布加主题边框；`dashboard.html` 增明/暗切换（CSS 变量+localStorage，Canvas 随主题重绘）。3.13 节新增 |
| **v6.1.5 热修⑥**<br>（2026-09-26） | **折叠白带 + 分辨率自动折叠 + 数据工具GUI + 过拟合自检 + 每只股回测Excel**：①折叠副图时两行 `grid_rowconfigure(weight=0)`（只 grid_remove 会留浅灰空带），`body/left` 补底色；主图预估<380px 默认折叠、缩窗<320px 自动折叠（手动后不干预）；②工具窗新增「数据工具」页：清洗/复权迁移 + 回填 参数表单（并发/目标根数/过期天数/单次根数/节流/limit/force）后台子进程 + 实时日志 + 停止，`backfill_full.py` 补 `--min-bars/--fresh-days/--bar-count`；③**过拟合自检**发现验证段参与消融近端门槛（`_ablation_recent` 原取截至最新250根=验证段），改为训练段末尾（split 前），GUI+研究脚本同步，报告 `reports/GUI过拟合自检.md`；④`backtests/stock_backtest_export.py` 每只股回测导出 xlsx（内置最小 xlsx 写入，无 openpyxl 依赖）+ CSV，GUI 同入口，并新增 `dashboard.html`「每只股回测」页（自动收录 reports CSV：搜索/档位/正收益筛选、列排序、分页、卡片统计、下载链接）；⑤**修复后重跑全库消融**（7235 对象 371s）+ 新增 `backtests/tier_picks_from_ablation.py`（三档选型 `research/perstock_tier_picks.json` 7178 只 + 刷新 GUI 策略缓存，推荐档 保守2846/稳健3863/激进469）；导出默认 **tiers 三档分表**（xlsx 三工作表 + 合并 CSV 带档位列），仪表盘三档默认筛稳健；⑥**标准组合回测重跑** `research/backtest_v6.1.5_20260926_202114_full/`（122s，四口径与 16:30 批次逐项一致——组合引擎不依赖逐股消融选型），仪表盘第 5 批次；⑦**回测程序统一规范** `backtests/bt_common.py`：版本化运行目录 + `run_meta.json` + 根目录最新副本（硬链接），套用消融（`ablation_v*`）/每只股导出（`perstock_backtest_v*`）/三档选型（写入源消融目录），历史产物已归档三目录，仪表盘识别新路径并显示运行元数据；⑧**热修⑦**：筹码桶 120→360（右侧不再稀疏）；预测样本窗口去重间隔 `W//2→W`（不再重叠）；修复遗留行 `W_WINDOW, TOPK = 10, 10` 覆盖 ini（界面 W=20 实际跑 10、保存只当次生效）→ 与 CFG 同步；漏斗一致性（候选≥最终自动抬高）；`_pool_match` 调用时读全局 TOPK；因 W 变更按新口径重跑消融/选型/三档导出；⑨**设置页 grid 重叠修复**（按钮行 row20→30，新增单元占用自检）；⑩**`reports/代码审查.md` 处理**：本仓可修项——pi_stock_web 补限流/`/api` 失败改 400、死常数 `MAX_DAILY_CHANGE` 删除（涨跌停统一板块口径）、`build_cli.py` 锚点存在性检查、设置页免责声明确认在位（ai-quant 条目随拆仓转独立仓库）；⑪**过拟合二轮复检**（`reports/GUI过拟合自检.md` 第二~八节）：样本窗口重叠属伪重复（已修）、W 口径修正后重跑结论稳健（验证段中位 -0.7~-0.8%/正 46%）；⑫**热修⑧ 筹码峰同花顺式**：右列按画布 17% 加宽（上限 30%）+ 最右 36px 价格条（光标价格标签固定于此、横线延伸过筹码列），筹码柱改实心矩形（柱高≈桶距连成楔形），BOLL 图例移绘图区右缘，紧凑屏保持窄列；参数 `CFG.CHIP_W_RATIO/CHIP_AXIS_STRIP`；⑬**筹码算法对齐同花顺**：换手率改真实换手（量×100/总股本，mktcap/现价推得），新增 `CFG.CHIP_DECAY_SCALE=0.5`（002241 实测现价上方筹码 32%→45%、均本 24.46、获利 55%，与同花顺剖面一致），绘制改基线在左/柱向右，桶数参数化 `CHIP_NBIN`；信号引擎不变、既有回测口径不变；⑭**热修⑨**：支/压虚线移到 K线/信号之后绘制（不再被筹码峰盖住）+ 标签加底色框；设置页按钮栏 `pack(side=bottom)` 固定窗口底部（不再需要滚到底）+ 滚轮递归绑定全部子控件（Tk 滚轮不冒泡问题）；⑮**热修⑩ 二轮审查 P0 处理**：`backfill_full` 主源 qfq→**hfq** + 重叠日口径校验（偏差>1% 拒写）+ 写后 `_sync_adjust`；`daily_picks` 仙股过滤改显示价 hfq×k；`_TIER_MIN_*` 门槛加「今天为锚」口径备案；`factor_lab.list_codes` 不再要求行业非空（退市股纳入，229/232 实测）+ L2/L3 排除未知分组 + 全量重跑 `research/factor_lab/full2000_nosurv/`。2.2/3.7 节与 `reports/代码审查.md` 第 6 节更新 |
| **v6.1.5 热修⑤**<br>（2026-09-26） | **K线价格轴数字裁位修复 + 筹码峰修正 + 副图折叠**：①HiDPI 下固定 `L=58px` 装不下 5 位刻度，首位数字被画出画布（`40.28`→`0.28`）——`_text_px` 实测 + `_geom(lpad=)` 动态让位，副图共用 `_axis_lpad` 保 x 对齐，支/压与光标价格标签收回画布内；②主图筹码柱原先按 bin 序号均匀排列，与价格轴**上下颠倒**且用可见 250 根窗口另算（图上 23.33/24.75 vs 右栏 23.69/27.33）——改按 `ymap(价格)` 绘制、统一全历史 `res["chips"]`；`calc_chips` 支/压从「最密集局部峰」改「3bin 平滑最厚带」（修复 002241 压力 27.33 仅 0.7% 筹码的错峰）；③工具条「折叠副图」（紧凑小屏默认折叠）+ `_geom` 改用实际高度，小屏纵向空间全给主图。3.5/3.13 节更新 |
| **v6.1.5 热修④**<br>（2026-09-26） | **工具→信号胜率回测窗口与消融对齐**：`run_bt` 改用近 `ABL_BARS`=1000 根（与 `run_ablation` 同窗、同 75/25 切分），曲线/分段文本/导出日期随 `bt["_rows"]`；修复全历史切分导致训练段落在策略数据起点之前（L2 行业ETF 2024 才有数据 → 训练集恒空、水平线，688012/002491 实测；歌尔"长横线"同因）；主图 MA 图例改按 `cv.bbox` 字宽推进（HiDPI 不重叠）。3.6/2.9 节更新 |
| **v6.1.4 热修⑩**<br>（2026-09-26） | **单股回测面板升级 + 幽灵K线显隐**：`backtest_signals` 扩展训练/验证分段、IC(T+1/T+5)、信号后收益、净值曲线（旧字段兼容）；面板回测改用 `strategy_signals_full` **全历史信号**（修复指标型策略信号全在验证段、训练集恒"信号不足"）；收益曲线**只画训练集净值**（验证集仅指标文本），工具窗口放大到最高 1320×980；信号胜率页新增「**导出回测**」（.txt 完整明细+净值数据 / .csv 逐日净值+回撤）；`slice_view` 翻看历史（pan>0）时**整体隐藏** T+1/幽灵K线与"预测"分界线，回到最新自动恢复；`_build_ghosts` 独立并在增量加载时重算。3.6 节更新 |
| **v6.1.4 热修⑨**<br>（2026-09-26） | **缓存重复拉取修复 + 拉取诊断日志 + 数据源热修**：`last_completed_td` 以库内指数日K为**节假日锚**（中秋休市后 `stale_codes` 6968→275，1.7G 缓存 0.01s 直读）；指数改"收盘后才要今日"（`_index_expected_td`，周末重复拉取 1~2s→6ms）；拉取成功末日不前进记 `源无更新` 负缓存（停牌股不再每小时重拉）；新 ETF 空数据不再触发 K 线源自愈；新增 **`stock_fetch.log`** 逐条记录缓存判定/命中源/入库根数/耗时 + 每 200 次累计统计；`_probe_kline_url` 改测 **hfq + 连测2次**（web.ifzq 501 死域不再被自愈写入）、**501 纳入熔断**、源列表补 `ifzq.gtimg.cn`；单股消融三档同选备案（40 只抽样 18 同选）。2.1/2.2/2.3/2.5/3.8 节更新 |
| **v6.1.4 热修⑧**<br>（2026-09-25 夜） | **回测标准化 + 图表化版本对比**：`tier_eval` 输出 `phase_anns`、`tier_picks_stats` 输出 `rets`；新增 `backtests/v61_charts.py`（纯标准库 SVG：相位/逐笔箱线 + 收益柱状）；`backtest_v61.py` 自动出图 + `--charts-only`/`--compare all`/`--label`/`--no-charts`，报告带 `label`/`db_stats`；产物 `research/charts/`（gitignore）；4.1/4.2 节更新 |
| **v6.1.4 热修⑦**<br>（2026-09-25 夜） | **2000 日全库回归 + 因子实验室结论**：深拉 6806/7277（库内 1266 万根、≥2000 根 3774 只，指数 2400 根）；`_pull2000` 四口径报告**提升为第三节权威**；全库面板（1431 只 × 2000 日）top 1 万组合全过 BH-FDR、WF OOS IC +0.032（9/10 折正），稳定因子 量能/板块/布林带；新增 `progress.py` 进度看板；**版本号保持 v6.1.4** |
| **v6.1.4 热修⑥**<br>（2026-09-25） | **深挖修复 + 2000 日回填**：`_bf_tx_fetch` 改解析 `hfqday`（存量 bug）；回填目标 = `max(950, 最大拉取样本量)`，2000 → 3 页/≈2400 根；后台「全市场拉取 → 四口径回测」产物另存 `research/v61_report*_pull2000.*`；2.5 节更新 |
| **v6.1.4 热修⑤**<br>（2026-09-25） | **ETF 宇宙恢复 + 图表可读性**：`refresh_etf_codes` 新增新浪兜底（东财故障时）；恢复 1796 只 ETF/LOF、1500 只有 K 线（主库 924 万根）；四口径回测重跑再同步 README 第三节；图表指标线 2px + 主题化提亮（RSI/均线/MACD/KDJ/ADX/BOLL）；2.4 节更新 |
| **v6.1.4 热修④**<br>（2026-09-25） | **异常校验误报修复 + 2000 日面板 + 回测重跑**：`_bars_anomalous` 豁免新股首段/停牌复牌/退市整理/ST旧规，`get_daily` 短源不得清空长缓存；主库从 dist 快照补回 69 只 4.5 万根（816.6 万根）；指数补齐科创50/深证成指/创业板指；`backtest_v61` 全期/样本外/强势段重跑同步 README 第三节；factor_lab `EVAL_DAYS=2000`；2.3 节更新 |
| **v6.1.4 热修③**<br>（2026-09-25） | **数据整理 + 拉取量设置**：`stock_cache_lab.db` 快照库合并回主库（236 只补 19.3 万根；口径冲突保留主库）后删除；新增 `[predict] max_fetch_bars`（设置页「最大拉取样本量」，默认 1000）限制单只联网拉取根数、不影响读库；2.2 节更新 |
| **v6.1.4 热修②**<br>（2026-09-25） | **时间与选型修正**：快照时间语义（非今日快照标注日期 + `stale_snap` 锚改用快照收盘，修复锚错一天/缺口恒 0）；`_LAST_INDEX_SNAP_DATE` 交易日锚避免节假日空拉当日K线；GUI 单股消融补 `l2_ind`（30 候选）；推荐口径文案改训练集 Calmar + 高波动股推荐与提示统一；2.1/3.8 节更新 |
| **拆分 ai-quant**<br>（2026-09-25） | ai-quant 移出本仓库，独立为 [Languangxun/ai-quant](https://github.com/Languangxun/ai-quant)（公开）；主库只保留 `--push` 对接与 `build_cli.py` 同源部署；第六节改写。迁出前最后一版能力：`/quant/` 看板（6 图 + 指标总表 + ★实盘同口径 + 休市顶栏）、`config/holidays.json` 休市日历与 `sim.run` 交易日闸门 |
| **ai-quant 看板/日历**<br>（2026-09-25） | （已随仓库拆分）新增 `scripts/gen_status.py`：`/quant/` 升级为股票模拟盘 + 回测看板（6 张内联 SVG）+ 指标总表；新增 `config/holidays.json`（2026 交易所休市），`TradingCalendar` 默认加载，`sim.run` 非交易日跳过（`--force` 强制） |
| **v6.1.4 热修**<br>（2026-09-25） | **数据源容灾**：`fetch_quote` 改腾讯→新浪→东财多源、批量行情加新浪兜底；国内域名直连优先 / 代理被拒自动旁路 120s；`RemoteDisconnected`/连接重置纳入熔断；板块榜腾讯→akshare 兜底、板块上下文熔断期跳过；2.1 节重写 |
| **v6.1.4** | AI 网关兼容（自有 UA + `x-opencode-session`）；修复保存设置覆盖 ini（base_url/model/predict/picks/data 丢失）；单股买卖点支持筹码峰/板块轮动 + 连续同向压缩 + 激进档信号密度兜底；后台主动预取未分析股K线；factor_lab 大样本支持（`--db`/`--out-dir`、筹码缺失中性填充、`--stage all` 补 panel） |
| v6.1.3 | 消融新增 **L2（同行业+行业ETF）** 对象；消融回测 **numpy 加速**（181s vs 251s，结果逐笔等值）；README 补齐算法细则（2.5–2.8 节） |
| v6.1.2 | **ETF 全量接入**：东财代码表 1491 只 + 历史回填 1202 只；新增 `etf`/`all_etf` 口径（共四口径）与 `tier_rank_base` 排名隔离；消融**覆盖所有对象**（含 ETF，门槛 200 根）+ 覆盖率清单 |
| v6.1.1 | 激进档**统一对标科创50** + 三基准对照；**主板激进档重做**（β 口径经四项过拟合诊断证伪 → `blend_mom`，全期 −24.2% → +29.2%，交易 ×5.5） |
| v6.1 | 标准回测（两口径 × 四类产品）；AI 分析升级为 OpenAI 兼容（模型列表/果断提示词/更多数据/多轮缓存）；设置内荐股权限 + AI 自动选档；消融多指标结合 + 筹码峰/板块轮动；键盘搜索自动补全；仓库整理 `backtests/` |
| v6.0 | 三档组合策略（稳健/均衡/激进）生产化（GUI/CLI）；**全库复权口径迁移**（不复权 → hfq）+ `adjust.k` 同日配对 + 收盘后当日K入库；修复 v5 激进双引擎前视 bug |
| v5.0 | 新三档（稳健/均衡/激进）+ 激进双引擎（核心+低价彩票）+ 小资金 ETF 方案 + 基准对标 + 插件账户联动 |
| v4.0.2 | 行业动量离散度择时、板块轮动门槛、T10only 变体、审计修正（组合模拟 highest 未逐日更新 bug） |
| v4.0.1 | 回测去佣金/印花税、hybrid 混合退出、退出消融、荐股优化、预测缓存签名化 |
| v4.0 | 自适应 ML 系统（Walk-Forward）+ 全A 回测框架 |
| v3.3 | 全市场 1000 交易日缓存 + 数据清洗 + 多算法消融选策略（训练/验证切分）+ 幽灵K线 + numpy 向量化 + 全A实证报告 |
| v3.2.x | 线程锁/连接管理/日志/前视偏差/熔断统一/自适应布局；网站信号交替修复；CLI 部署与 SSH 推送链路 |

*免责声明：本系统所有输出仅为历史数据的统计推断与研究用途，不构成任何投资建议。*
