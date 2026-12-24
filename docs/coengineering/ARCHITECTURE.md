# CagentOS v2.1 · 开发者架构地图

适用于 v2.1 双人工作台，代码分工见[八分区](MODULES.md)。首次改动先读[产品需求](PRD.md)与[技术规范](SPEC.md)，再按下表找到写入点、读取点和回归测试。产品的长期范围见[产品地图](../CAGENTOS_2_PRODUCT_MAP.md)，演进顺序见[路线图](ROADMAP.md)。

**当前实现是模块化单体。** 双人工作台在一个 FastAPI 进程中装配多个路由，主要业务共用一个 SQLite 工作区和一次首页聚合读取。下述八个分区用于定位修改范围。它们仍有跨分区调用，没有独立部署、热插拔或逐模块授权的运行时。

## 先确认正在运行哪一套

- [双人启动器](../../scripts/try_dual.command)运行 [dual.py](../../src/cagent_os/research/dual.py) 的 `create_dual_app`。本机启动器只监听回环地址，使用独立的成员库，访问 `/workbench`。首次开发用空的临时根目录，避免使用他人的运行数据。
- [主站应用工厂](../../src/cagent_os/interfaces/http/app.py)配置 `CAGENT_DUAL_ROOT` 后直接返回同一个双人应用。常规主站另行装配原有账号、对话、知识库、RAG、模型调用和运行记录。仓库中的 [agents](../../src/cagent_os/agents/)、[multi_agent](../../src/cagent_os/multi_agent/)、[plugins](../../src/cagent_os/plugins/) 和 [data_layer](../../src/cagent_os/data_layer/) 还服务于这些路径。主站能用的会话、模型或供应商凭据不会因此自动接入双人版。
- 个人演练启动器和历史 HTML 原型可用于复现特定场景。核对双人身份时使用双人入口。页面实际加载的脚本以 [routes_research.py](../../src/cagent_os/interfaces/http/routes_research.py) 和 [workbench/index.html](../../src/cagent_os/interfaces/http/static/workbench/index.html) 为准。

## 四个入口与八个开发分区

[分区清单](../../dev/modules.toml)列出文件和对应的回归测试。运行 `scripts/dev.py impact` 时同一个公共文件可能命中多个分区。

入口的内部标识仍沿用旧命名。今日为 `today`，研究为 `tasks`，策略为 `watch`，组合为 `log`。左栏自选由工作台单独维护。查策略页面时尤其注意 `watch` 的含义。

下表使用[业务源码](../../src/cagent_os/research/)、[HTTP 路由](../../src/cagent_os/interfaces/http/)、[工作台脚本](../../src/cagent_os/interfaces/http/static/workbench/)与[投研界面脚本](../../src/cagent_os/interfaces/http/static/goal01/)中的文件名。业务接口省略公共前缀 `/api/v2/research`。

| 分区 | 职责与关键实现 | 调用点和界面 | 回归起点 |
| --- | --- | --- | --- |
| platform | 应用装配、工作区锁、备份恢复、健康检查。见 `dual.py`、`store.py`、`dual_backup.py`、`dual_health.py` | `/health/ready` 独立于业务接口。路由生命周期装配 `app.state` | `test_g4d_restore.py`、`test_merge_runtime.py` |
| identity | `dual_members.py` 管理邀请码、会话与成员状态，`routes_members.py` 校验会话 | `/api/v1/auth` 下的注册、登录、当前用户与登出。前端为 `members.js` | `test_g4d_members.py`、`test_g4d_isolation.py` |
| instruments | [目录构建器](../../scripts/update_watch_directory.py)按来源批量生成公开代码。结构化行情及历史成分分别见 `g1_market.py`、`g1_universe.py` | `app.js` 合并目录与本人可见记录，`chart.js` 映射看图代码，`market-status.js` 显示覆盖。自选写入 `POST /desk/actions` | `scripts/test_watch_products.py`、`test_watch_charts.cjs` |
| daily | 今日聚合、来源检查、持仓日报、到期待办。见 `daily.py`、`active_brief.py`、`brief_rules.py`、`g1_agenda.py` | `GET /daily`、`POST /brief/act`、`POST /g1/agenda`。界面为 `morning.js`、`morning_queue.js` | `test_daily_workspace.py`、`test_brief_return.py` |
| research | 事项及证据、笔记、个股财务、研究记忆。见 `service.py`、`notebook.py`、`g3_financial.py`、`g3_memory.py` | `/notebook`、`POST /g3/memory`、`POST /g3/reading`。个股与行业见 `study.js`、`industry.js`，事项见 `workspace.js` | `test_g3_api.py`、`test_g3_memory.py` |
| strategy | P2b 计算、样本、验证与触发记录。见 `g2_strategy.py`、`g2_strategy_data.py`、`g4c_validation.py`、`strategy_alerts.py` | 日常策略见 `routes_goal02.py`。教学样例见 `routes_strategy_lesson.py`。界面为 `intelligence.js`、`validation.js` | `test_g2_strategy.py`、`test_merge_lesson.py` |
| portfolio | 持仓快照、价格计划、六维决策、模拟回报与复盘。见 `g1_portfolio.py`、`g1_plans.py`、`g4_decisions.py`、`g4b_ledger.py` | `POST /g1/plan`、`POST /g4/decisions`、`POST /g4b/reviews`。界面为 `decisions.js`、`execution.js` | `test_g1_portfolio.py`、`scripts/test_g4b_ui.cjs` |
| web | 公共导航、表单、主题、刷新与窗口宽度适配。见 `app.js`、`workspace.js`、`desk.js` | `/workbench/assets/` 与 `/goal-assets/` 两组静态资源，按依赖顺序加载 | `scripts/test_merge_login.cjs`、`scripts/test_g3_navigation.cjs` |

Python 测试默认位于 [tests](../../tests/)，浏览器脚本均位于 [scripts](../../scripts/)。文件名里的 Goal 号记录开发历史，同一个业务分区可能跨越多轮交付。

## 追一条真实请求

```text
浏览器 /workbench
  ├─ 成员会话 → routes_members → request.state.member_id
  ├─ GET /api/v2/research/daily → routes_daily.daily(owner)
  │    ├─ read_board → Workbench、个人资料、持仓、笔记、行情与研究
  │    ├─ project_day、project_brief → 今日内容
  │    └─ g2、g4、g4b → 策略、决策、执行记录
  └─ 明确的个人操作 → 对应 POST 路由 → 业务校验与写入 → 刷新相关视图
```

[聚合读取](../../src/cagent_os/interfaces/http/routes_daily.py)里的 `read_board` 同时供后台任务使用。个人常规页面调用 `/daily`，隐藏原判断时使用单独的 `/desk?independent=true` 路径。身份校验仍由服务端完成。只给一个页面加字段时，先判断它是否需要进入全局聚合，尤其避免把昂贵计算或外部请求放到持有研究锁的路径中。

**以修改 P2b 等待期为例。** 在 [validation.js](../../src/cagent_os/interfaces/http/static/goal01/validation.js) 区分教学样例与个人策略。教学试跑走 [POST /g2/lesson/trial](../../src/cagent_os/interfaces/http/routes_strategy_lesson.py)，[try_wait](../../src/cagent_os/research/strategy_lesson.py) 使用固定样本比对参数，按本人身份和版本保存结果。选择保留旧版或采纳另走 `/g2/lesson/decision`。采纳才进入日常策略重算。修改回踩算法时从 [run_strategy](../../src/cagent_os/research/g2_strategy.py) 入手，并同时检查[试跑回归](../../tests/test_merge_lesson.py)和[信号边界](../../tests/test_g2_strategy.py)。70 日合成样例只能验证流程。

## 数据落点与外部依赖

| 数据 | 位置或边界 | 开发时应核对 |
| --- | --- | --- |
| 成员、会话 | 成员资料存入 `members.sqlite`。会话在进程内存中，浏览器临时保存令牌，服务重启需要重新登录 | 从 [成员中间件](../../src/cagent_os/interfaces/http/routes_members.py) 到服务端 owner，换人后旧请求、临时搜索和页面状态不能残留 |
| 个人工作记录 | `desk/research.db`，由 [ResearchStore](../../src/cagent_os/research/store.py) 管理 | 同库按身份隔离。新查询、联表、缓存、导入、回放都要核对所属用户。工作区按单进程打开 |
| 本地材料 | `inputs/<owner>/` | [定期检查](../../src/cagent_os/interfaces/http/routes_daily.py)逐人读取。目录缺失或读取失败应区分于没有更新 |
| 行情与目录 | `public-bars.sqlite` 保存结构化行情。三个 `*-index.json` 提供本机搜索参考 | 目录更新在工作台进程之外运行。完整场所与品种决定身份。查到代码不代表有价格、能估值或能触发条件 |
| 外部图表 | 用户启用后，浏览器按选中的标的请求 TradingView iframe | 不把账户和判断放入图表请求。图表不能作为策略、价格条件或回测的数据源。双人默认启动不接入真实交易账户或公开公告采集 |

单机两个账号可验证同一进程内的隔离。两台机器分别解压试用包会得到两份数据。共享环境仍须验证跨设备访问、持久化、备份恢复和双人并发，详见[运行说明](../CAGENTOS_2_TRIAL_RUNTIME.md)。

## 下一次拆分建议

以下按实际冲突风险排序，尚未作为已实现接口交付。

1. **先收窄公共装配。** [routes_goal01.py](../../src/cagent_os/interfaces/http/routes_goal01.py) 同时挂载研究、策略和组合。新增业务优先在对应路由与服务中实现，公共入口只做注册。跨分区改动单列受影响的读取字段与回归场景。
2. **再隔离策略计算与保存。** 教学和日常策略仍通过 `g2_desk` 的内部函数共享回执和写入逻辑。先用重复提交、旧版本拒绝和双人隔离测试固化行为，再提取公开的策略存储接口。不要让纯计算函数自行读写个人数据。
3. **最后缩小页面共享状态。** 当前脚本使用全局 `board` 和页面级事件。先让各视图只接收需要的字段与动作，再考虑拆包。保留同一标的一致选码、单一活动图表和登出清理这三项浏览器检查。
