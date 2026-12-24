# CagentOS 2.0 · 本机研究演练开发与复测

<!-- v21-history -->
> 历史资料 · v2.0 及更早阶段。当前需求、工作台入口和开发说明见 [v2.1 文档](coengineering/README.md)。

[路线图](CAGENTOS_2_WORKFLOW_GUIDE.html#roadmap) · [验收手册](CAGENTOS_2_PHASE2B_ACCEPTANCE.html) · [上一轮记录](CAGENTOS_2_PHASE2_LOG.md)

本地基线为 `codex/cagentos-2-phase1` 的 `ebcb1fa5ae09` 加既有未提交工作区。本轮沿用本地原型，分阶段交付可独立演练的功能。未部署、未推送、未连接真实账户、付费模型或外部行情源。自动化全部使用临时资料。没有读取或迁移原有用户数据库。

## 1　入口与数据保留

- 在访达中双击 [open_research_lab.command](../scripts/open_research_lab.command)。如文件关联了编辑器，右键选择“打开方式 → 终端”。保留弹出的窗口。浏览器自动进入“自选池 → 指标核验”。关停时在启动器打开的终端按 Control+C。不要在同一目录同时启动两个实例。
- 新入口使用 `--lab`，仅监听随机本机回环端口。首次启动创建 `temp/research-lab/workspace/research.db`，以后保留同一批次的私有演练资料。旧版 [open_workbench.command](../scripts/open_workbench.command) 沿用 2A 目录，重新启动可体验指标页，资料、判断和模拟执行只挂在新入口。旧进程刷新不会取得新增的后端路由。
- 每次启动在独立临时目录重建合成行情 `market.db`，退出即清理。为保证可复现，输入由 [market_demo.py](../src/cagent_os/research/market_demo.py) 固定，日线和周线各 70 根，另有 MU 更正 1 条。存储实现支持关闭后重开已有行情文件，演练不保留自定义行情导入。
- 两个模拟身份按令牌、事项和批次分别授权，同一持有演练启动密钥的人可以切换甲乙。仅用于测试，不能拿来托管两个人的真实隐私数据。切换身份或进入独立判断后，旧资料和对话框会清空。
- 浏览器进入原有行情视图仍会按所选代码请求外部 TradingView 图表，收起可卸载。自动化只对官方图表子框架返回本地占位页。行情服务不读图表或交易账户，不联网更新。2024 年演练行情与随本机日期生成的研究任务是独立样本，不能做跨时点归因。

## 2　阶段与验收证据

| 入口 | 已验证 | 暂未覆盖 |
|---|---|---|
| 2B 自选池 | 只读工具、时点筛选、交易时段、版本与价格追溯，重算最近 20 根收盘价 | 持续行情采集、完整市场日历、真实复权因子和后台条件调度 |
| 03 资料与判断 | 粘贴原文、规则建议与本人确认，同文去重和同出处更正，按提问找原句、出处和行号 | 自动抓取、语义检索、自由对话、未经核验的原文自动升级为事实 |
| 04 判断卡 | 维持、修订、等待或放弃，引用独立版本，记录反证、下次观察和 UTC 到期日，按事项保存一次复盘 | 共同编辑、消息推送、自动改判 |
| 05 模拟执行 | 在 MU 未放弃、未复盘的卡片中手填整股买入。计划 10 股，以 105.25 美元成交 4 股，取消 6 股。重复回报不多计 | 卖出、账户同步、成本费用、真实委托、自动对账和组合盈亏 |
| 06 逐期回放 | 只做规则验证。MU 日线最近 12 期当时命中 9 期、未命中 3 期，更正改变 1 期。BTC 周线当时 1 期命中、11 期未命中 | 历史成分、交易撮合、基准、成本滑点、收益曲线和样本外策略评价 |

### 为什么有两种回放结果

选择 MU（NASDAQ:MU，未复权、美元、股），检查 2024-05-06。20:00 UTC 收盘，v1 在 20:01:10 可用。当日 20:30 比较 103 与 105.95，未命中。21:00:10 更正可用，22:00 比较 109 与 106.25，命中。将截止时点调回 20:30 仍只读 v1。2024-02-08 的 MU 只有 10 根，缺少 20 期均线，结果是待补证。COINBASE:BTCUSD 为美元现货，成交量用 BTC 表示，周线在周一 00:00 UTC 划界。

[行情存储](../src/cagent_os/research/market_store.py) 按品种、周期、收盘时点和修订唯一标识，批次原子提交。先按可用时间过滤，再选最高可见修订。仅纳入已收盘、已发布、已收到且已可用的行情。口径不符、缺失周期和错误版本不会补零。均线条件使用严格大于和未舍入的值。EMA 以首段算术平均起算，RSI14 采用 Wilder 平滑，MACD 使用 12、26、9，柱值为快慢线差减信号线。定义和输入指纹在 [指标实现](../src/cagent_os/research/market_indicators.py) 与页面“计算口径与版本”可查。

[逐期回放](../src/cagent_os/research/market_replay.py) 的“当时”列锁定每个收盘后 30 分钟的已知版本，“重算”列只允许同一截止时点内的更正，且剔除该期之后的价格。按初次检查统计命中数，缺口单列。筛选范围取当前个人自选池，不能据此推断历史组合或收益。

## 3　接口和研究记录

- [行情只读工具](../src/cagent_os/research/market_tools.py) 在按身份绑定的独立 ToolRegistry 中注册 `research_market_snapshot`，由 ToolDispatcher 和 ToolGuard 执行。模型只传 `symbol`、`timeframe`、带时区的 `as_of`。每次检查当前自选授权。禁止覆盖身份、路径、SQL 和截止边界。工具返回结构化数值、缺口、规则、来源、算法版本、输入指纹和最近至多 20 根收盘原值。没有将模拟工具注册到线上全局会话。
- [行情路由](../src/cagent_os/interfaces/http/routes_market.py) 使用 `/api/v2/research/market` 前缀。GET `/screen?window=latest` 支持 latest、before、short。GET `/snapshot` 与 `/replay` 用相同三项参数。屏幕与客户端取数经同一工具核对。受鉴权保护，只在演练服务提供。
- [资料与判断](../src/cagent_os/research/notebook.py) 用新事件和请求回执追加版本。引用绑定本人当前批次的资料 ID，原文更正后保留旧判断。恢复历史文字需要显式从最新版发起更正。只允许本人提交复盘。到期列表按 UTC 日期生成，在进入或刷新“今日工作台”时读取，页面打开期间跨 UTC 日期也会刷新。
- [分诊与检索](../src/cagent_os/research/notebook_lookup.py) 以关键词建议阅读价值和研究影响，保存前由本人修改或确认。每个出处只查最新版，最多返回 8 行。固定问题会过滤预测与混合口径，不能保证自然语言歧义都识别。引用不能替代财报核验，不打开粘贴的 URL。
- [模拟台账](../src/cagent_os/research/paper_ledger.py) 与真实账户隔离。登记计划后才可模拟执行，回报编号在同一身份下唯一。数量超过剩余或相同编号的价格有冲突则拒绝。均价按成交数量加权，未成交留空。复盘后禁止新模拟成交，可取消剩余计划。

## 4　自动化复测

本次共 343 项 Python 测试通过，含此前的 279 项和本轮新增 64 项。0 失败，0 跳过，41 项 SEC 外部测试按离线约束未运行。保留原独立验收文件。旧测试仍有正则转义和 pytest-asyncio 弃用提示。

- 价格侧包括时区、未收盘、缺线、修订、重开、平价不触发、平盘 RSI、独立数值向量、模拟模型走真实 AgentRuntime 取数与跨用户隔离。
- 资料侧包括同文转载、更正后恢复旧文、同一资料两个窗口、版本冲突、重试、批次隔离、原文定位、过期与重复复盘。
- 桌面与移动端 Chrome 另验旧工作台、三类丢包、亮暗切换、新工作流完整重启、10 个路线图视图、旧 52 项与 4 个热区、6 步手册。报告截图来自隔离演练库。

在仓库根目录复测。独立测试路径是本机交接资料的原始位置。

```sh
review="${CAGENT_LOCAL_REVIEW_DIR:?Private historical fixture not included}"
.venv/bin/python -IB scripts/test_phase1_offline.py tests "$review"
export NODE_PATH="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules"
node scripts/test_workbench_ui.cjs
node scripts/test_research_lab.cjs
node scripts/test_workflow_guide.cjs
```

下一轮先收集两人独立使用时的漏报、错报和复核耗时，确认第一条低频条件和日历口径。随后评估授权的只读行情源和小范围持续监控。Cagent Research 仍为独立作者审核方向，详见 [需求稿](CAGENT_RESEARCH_PRD.md)。
