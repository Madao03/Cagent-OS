# 八个开发分区 · 影响范围

以下是现有单体内的代码与测试责任面。文件、直接影响、接口、读写范围、回归清单以 [modules.toml](../../dev/modules.toml) 为准。[架构](ARCHITECTURE.md)展示具体代码和运行路径。[技术规范](SPEC.md)与[接口清单](API.md)约定字段和异常行为。业务路径省略公共前缀 `/api/v2/research`。

| 分区和独立测试 | 输入与依赖 | 输出与权限 | 下游及联测 |
| --- | --- | --- | --- |
| Platform · `test platform` | 空白或恢复的工作区、启动配置、Identity 成员库 | 应用装配、迁移、锁和健康探针。维护只用独立副本 | 全部模块。身份与研究锁、恢复、API、服务启动 |
| Identity · `test identity` | 受邀注册、会话和成员代次，依赖 Platform | 写成员资料，校验后提供服务端 owner。无业务库跨人授权 | 全部私人业务。测试注销、停用、切换、并发和过期 |
| Instruments · `test instruments` | 来源、代码表、可用行情，依赖 Platform 和 Identity | 输出完整标的、场所、时点与缺口。公共行情和个人自选分开 | Daily、Research、Strategy、Portfolio、Web。联测同名代码、映射、图表和无行情 |
| Daily · `test daily` | 本人持仓、计划、资料与策略信号，依赖 Identity、Instruments、Research、Strategy、Portfolio | 读聚合视图，写个人待办、已读与日报版本，不生成订单 | Web、Research、Portfolio。联测延迟、重启、反证和账户边界 |
| Research · `test research` | 本人原件、标的和研究课题，依赖 Instruments、Identity | 读证据，写判断、笔记和版本，不改仓位 | Daily、Strategy、Portfolio。联测撤回、修订、归属和重放 |
| Strategy · `test strategy` | 已冻结行情、成分、证据和本人参数，依赖 Instruments、Identity、Research | 候选、排除理由、模拟记录、个人试验。试跑不写日常规则 | Daily、Research、Portfolio。联测采用、触发去重、算法升级和旧反馈 |
| Portfolio · `test portfolio` | 批次、价格、回报和本人决策，依赖 Identity、Instruments 和 Research | 写私人计划与账本。策略候选不是持仓，模拟执行不改本人快照 | Daily、Research、Strategy。联测部分成交、重复号、旧版修订和到期 |
| Web · `test web` | 服务端授权快照，依赖各模块路由 | 单一工作台、表单和导航。无直接数据库访问 | 全部用户路径。联测窄屏、换人、外部授权和请求失败 |

表中的命令前加 `.venv/bin/python -IB scripts/dev.py`。命令后加 `--cross` 运行登记的直接联测，加 `--ui` 运行相关浏览器脚本。大规模变更运行全量离线、八区汇总和恢复演练。

## 如何让两个人同时工作

- 策略改动从 `g2_strategy.py`、`g2_strategy_replay.py`、`strategy_lesson.py` 和 `validation.js` 进入，使用 `tests/test_g2_strategy_*.py` 添加用例。不要为新增的计算字段直接修改全局初始状态。
- 今日主改 `morning.js` 与日报投影。研究主改 `study.js`、`industry.js` 与 g3 服务。组合主改 `decisions.js`、`execution.js` 与 g4、g4b 服务。对应测试见清单。以上只是建议分工。
- `routes_goal01.py`、`routes_daily.py`、`routes_research.py`、`research_responses.py`、`app.js`、`desk.js`、`store.py`、`contracts.py` 是共享面。先明确字段与兼容范围，再分别实现。公共契约 PR 由另一人复核。采用加法迁移，先验证空库、旧库升级、只读历史和恢复，再切换调用方。
- 登记单个新文件时检查 `impact`。未登记结果须人工审查。模块清单不阻止运行时越权，身份隔离仍由后端约束及跨用户测试保证。
