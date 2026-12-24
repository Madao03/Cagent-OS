# CagentOS v2.1 双人工作台开发规范

适用于 v2.1 双人工作台，兼容 M01 RC1 历史。前四节说明已实现的接口与行为。第五节是协作评审建议，尚待两位开发者确认。产品范围见 [PRD](PRD.md)，业务口径见 [P2b 规则](../CAGENTOS_2_P2B.md) 与 [合并验收](../CAGENTOS_2_STRATEGY_MERGE.md)。

## 接口基线和适用范围

[OpenAPI 3.1 快照](openapi.json)从空白双人应用生成，记录 61 条路径和 164 个结构定义。使用 `.venv/bin/python -IB scripts/dev.py contract` 可在本机检查增删和字段变化，不需要启动服务或读取已有用户库。没有公开在线文档端点。鉴权由中间件实施，全部 56 项研究操作已声明成功结构，部分嵌套字段仍为动态字典。成员与探针单列。以行为测试核实身份、回执、调用顺序和副作用。

新增模块时先在[模块清单](../../dev/modules.toml)登记业务文件、路由、页面与测试。公共入口允许多项归属。计算层只接受结构化输入，成员授权和写入由现有服务完成。P2b 的直接导入检查覆盖三个计算文件，不检测动态导入、间接调用或全部业务权限。跨模块写入仍需单独评审。

## 1. 从需求定位写入点

双人版由 [create_dual_app](../../src/cagent_os/research/dual.py) 装配。一个 FastAPI 进程持有工作区，功能模块共享研究库与事务锁。模块边界由路由、业务方法、数据归属和测试维持，尚未独立部署。阅读时以 [HTTP 目录](../../src/cagent_os/interfaces/http/) 和 [业务目录](../../src/cagent_os/research/) 为根。下表 API 均省略 `/api/v2/research`。

| 需求 | 接口及业务写入点 | 读侧及副作用边界 |
| --- | --- | --- |
| 今日总览 | `GET /daily`，`routes_daily.read_board` 提供基础快照，路由再装入 g2、g4、g4b | `day`、`g1`、`g3` 与个人状态按相同身份投影。后台任务读取基础快照，避免递归消费自己的输出 |
| 自选与标的 | `POST /desk/actions`，`workbench.Follow` 或 `Remove` | 新增界面只输入 Ticker 和分组。前端填充标签，提交 `action=watch`、`request_id`、`instrument`、`label` 和 `group_name`。此命令没有 `expected_version`，不可照搬策略请求体。只预览不写入 |
| 公告与研究 | `POST /brief/monitor`、`/brief/act` 管公告跟踪。`POST /g3/reading`、`/g3/memory` 分别进 `g3_desk`、`g3_memory` | 保留证据、财季、口径和个人判断版本。今日待办、稍后读、研究课题各有状态 |
| 策略 | `POST /g2/run` 执行个人配置，`/g2/act` 记录审查。`/g2/lesson/*` 管教学样例，`/g2/validation/*` 管个人策略验证 | `GET /g2/strategy/versions/{edition}` 读取本人存档。`POST /g2/triggers/ack` 确认提醒，不能据此登记成交 |
| 组合与执行 | `POST /g1/portfolio`、`/g1/plan`、`/g4/decisions`、`/g4b/reports`、`/g4b/reviews` | 持仓、计划、决策、成交与复盘分别维护。今日和研究引用同一计划。候选无权直接改变仓位 |

前端由 [workbench/app.js](../../src/cagent_os/interfaces/http/static/workbench/app.js) 协调会话、请求、刷新和视图，业务视图在 [static/goal01](../../src/cagent_os/interfaces/http/static/goal01/)。目录名是历史编号，策略改动优先看 `intelligence.js` 和 `validation.js`。组件只读当前已授权快照，写入走已有请求函数，收到成功回执后再读服务端结果。

## 2. 身份、存储与失败

- [成员路由](../../src/cagent_os/interfaces/http/routes_members.py) 提供 `POST /api/v1/auth/register`、`/login`、`/logout` 与 `GET /api/v1/auth/me`。注册使用一次性邀请码、用户名和六位 PIN。使用专用内测会话。研究请求只接受一个 Bearer 头，服务端从会话解析 `owner`，写到 `request.state.member_id`，由 `require_principal_id` 或其包装依赖取得。教学演示身份接口在双人版不可用。
- [成员保护](../../src/cagent_os/research/dual_members.py) 的 `guard` 核对会话和账号代次。[研究库](../../src/cagent_os/research/store.py) 的 `_access(write=True)` 在锁内开启 `BEGIN IMMEDIATE`，事务前后执行已绑定的权限检查。查询、关联、更新都按本人限定，数字编号可在不同账号重复。停用或撤销期间不得提交过期身份的写入。
- [后台调度](../../src/cagent_os/interfaces/http/routes_goal02.py) 按 `(owner, kind)` 合并运行中任务。登录成功后异步准备策略和日报。成员状态、参数、课题、分组、意见和反馈均属私人信息。可复用公开代码表与冻结的合成输入。切换账号要中止旧请求并清理画面、对话框、图表和内存选择，参考 [members.js](../../src/cagent_os/interfaces/http/static/workbench/members.js)。
- 401 重新登录，403 检查邀请状态，404 检查资源是否仍可见，409 重读版本后请本人重新核对，422 修正请求格式，429 等待限流解除，503 显示不可用。禁止把失败翻译为“没有触发”。对已支持幂等回执的写操作，响应丢失时重发同一请求编号和原载荷。变更内容时生成新编号。日志和测试报告不含凭据、原始请求体和个人资料。

## 3. P2b 参考改动　比较 10 日和 3 日的等待期

先读 [策略配置](../../src/cagent_os/research/g2_strategy.py)、[教学路由](../../src/cagent_os/interfaces/http/routes_strategy_lesson.py)、[教学业务](../../src/cagent_os/research/strategy_lesson.py) 和 [验证界面](../../src/cagent_os/interfaces/http/static/goal01/validation.js)。下表路径相对 `/api/v2/research/g2/lesson`。所有 POST 带独立的 `request_id`，并沿用 GET 返回的 `example` 指纹。所有版本均取自当次读取的本人数据。

| 操作 | 载荷和并发控制 | 成功回执 |
| --- | --- | --- |
| GET 根路径 | 固定 70 个交易日的合成输入。读取 `example`、`config`、`trials`。个人日常初始配置默认 40 个交易日 | 两人可见相同样例，各自拥有试验历史 |
| GET `/history` | 只读当前登录者的旧样例，拒绝额外查询参数 | `examples` 按旧样例返回试验、选择和反馈。详见[版本契约](STRATEGY_VERSIONS.md) |
| POST `/trial` | `wait_days=3`，严格整数 1 至 30 且与原版不同。`expected_version=trials.length` | `{"number":1}` 为首次试验。只保存比较，日常规则不变 |
| POST `/decision` | `trial` 取回执编号，附 `action`、`reason`。界面传日常策略 `edition` 作 `expected_version`。采纳时校验日报中本人策略版次，保留时检查该试验未处理 | `keep` 返回 `{"kept":true}`。显式 `adopt` 成功返回新 `edition`，只替换本人当前规则的等待天数 |
| POST `/feedback` | 已做选择才可提交，携带 `trial`、`note` 与 `expected_version=trial.revision` | 返回递增的 `revision`，不改日常参数 |

[策略服务](../../src/cagent_os/research/g2_desk.py) 在 `g2_receipts` 按本人和请求编号比对摘要。同号同载荷取回旧结果，同号不同内容冲突。试验按 `(owner, example, number)` 存入 `p2b_lessons`，决定与反馈追加到 `p2b_lesson_events`。采纳时持有本人策略锁，生成新版时在同一写事务归档、记录提醒与决策来源、提交采纳和回执。计算规则的 `P2bConfig.version` 由算法版本和独立参数摘要组合而成，和存档版次 `edition`、反馈修订号 `revision` 分开使用。

**复现实例**　[教学测试](../../tests/test_merge_lesson.py) 中，合成数据原版交易 4 次，试验版 2 次。AMD 原版于 2026-10-29 触发，试验版未触发。NVDA 两版均于 2026-11-02 触发，但锁定日从 10-23 变成 10-30，候选编号必须改变。这里核对的是事件路径，不能据此推断未来收益。

## 4. 行情与可复现性

- [目录更新器](../../scripts/update_watch_directory.py) 批量导入公开参考数据。跨场所使用完整标识。现货与永续在 [图表适配](../../src/cagent_os/interfaces/http/static/workbench/chart.js) 中分别转换，保存键不随显示代码变化。目录更新不自动合并旧自选。
- 外部图表默认关闭，本人确认后只供当前页面查看。Widget 展示不等于已获得结构化报价。指标、价格条件、估值与回测不能读取图表像素或 DOM 作为行情。
- [行情帧](../../src/cagent_os/research/g2_strategy_data.py) 区分 `demo` 合成、`sample` 样本和 `local` 本地数据。`sample` 读取当前可用历史，不构成严格逐时点历史可得性证明。改因子时检查交易日、截止时点、原始可用时间、修订与缺口。回放还要核对 [持仓延续](../../src/cagent_os/research/g2_strategy_replay.py) 和 [证据归档](../../src/cagent_os/research/g4c_validation.py)。

## 5. 建议的变更与验收流程 · 待评审

1. 每个改动说明用户问题、受影响模块、输入输出、私人数据范围和不改变的行为。纯展示调整可局限于视图。改因子或参数时同时检查配置摘要、历史回放、试验与日常运行、告警去重和页面解释。算法行为变化时显式提高 P2B_ALGORITHM_VERSION，验证同参数的旧存档与新结果仍可区分。
2. 改存储时附旧结构到新结构的升级步骤、空库与旧库测试、失败回滚路径。新增列或表要检查历史数据默认值、按人索引和复合外键。先在独立临时目录备份、恢复并重开，参照 [恢复测试](../../tests/test_g4d_restore.py)。禁止通过清空现有工作区解决迁移失败。
3. 在仓库根目录用下列命令验证策略改动。Python 命令在隔离目录禁网运行，排除标记为 `sec` 的在线用例。浏览器脚本需要 Node、Playwright、Chrome 和工作区的 Python 环境。

```sh
.venv/bin/python -IB scripts/test_phase1_offline.py tests/test_merge_lesson.py tests/test_g2_strategy.py tests/test_merge_triggers.py tests/test_g4d_isolation.py
node scripts/test_merge_lesson.cjs
```

4. 修改鉴权、跨模块写入或共享存储时，补跑 `.venv/bin/python -IB scripts/test_phase1_offline.py tests` 及相关浏览器脚本。提交记录列出实际结果、未测项、演练与真实数据边界、回退方式。建议以两个隔离账号验证同输入不同决定、重复请求、旧版本冲突、并发及重开，明确另一人的自选、告警和仓位均无变化。双浏览器成功与异地双机联调分别记录。

## 6. 信号与模拟成交的日期口径

[STR-001](STR-001.md) 中 `signals[].signal_date` 是周五锁定日，`signals[].date` 是该次触发、到期或失效日。`score.fills[].signal_date` 是买入或卖出决定日，`score.fills[].date` 是下一次实际可模拟的开盘日。不能仅按股票、字段同名或同一触发日把两条记录合并。结合完整代码、候选编号和规则版本回查。对照末日即使满足触发条件，缺下次开盘也没有对应成交。

原版 AMD 在 10 月 23 日锁定，10 月 29 日触发。3 日版在 10 月 28 日到期，后来可以再次锁定但没有再触发。NVDA 的旧锁定到期后可重锁，最终仍于 11 月 2 日触发。两版交易结果必须按实际成交记录逐笔核对。
