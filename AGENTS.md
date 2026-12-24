# CagentOS v2.1 · AI 开发助手入口

从仓库内容恢复上下文。无需历史聊天、私人笔记或任何成员的本机路径。当前交付双人投研工作台。面向用户和协作者优先使用中文，保留代码和协议的原名。

## 分支与授权

v2.1 的集成分支是 `sit`。先检查 `git status -sb` 和 `git branch --show-current`。新任务从最新 `origin/sit` 创建独立任务分支。已有工作先保留并核对基线，不要直接切换有未保存改动的工作区。评审时核对 PR 的 base 是 `sit`，并记录实际验收的提交号。

`release/v2.1` 保留初始快照。默认分支 `main` 属于旧主站，历史独立，当前不向它提 PR。禁止直接推送共享分支、强制合并无关历史或随合并自动部署。分支保护是否启用以仓库实际设置为准。

## 阅读顺序

1. [中文首页](README.zh-CN.md)和[开发入口](docs/coengineering/README.md)。确认当前分支、基线提交和用户指定的任务号，先看 `git status --short`。
2. [产品 PRD](docs/coengineering/PRD.md)和[路线图](docs/coengineering/ROADMAP.md)。明确业务目标、当前能力、模拟边界、未做项。
3. [架构](docs/coengineering/ARCHITECTURE.md)、[分区清单](dev/modules.toml)、[技术规范](docs/coengineering/SPEC.md)和[接口](docs/coengineering/API.md)。对照具体源码和测试，文档冲突须在 PR 标明。
4. [贡献规范](CONTRIBUTING.md)、对应任务和[变更模板](docs/coengineering/CHANGE.md)。首次参与可从 [STR-001](docs/coengineering/STR-001.md) 开始。历史版本文档仅用于追溯。

## 边界

- 今日管理变化与待办，研究管理证据与判断，策略管理试验与信号，组合管理计划与执行。跨入口复用标的和版本标识。同名标的必须明确选择市场和品种。
- 保持模块化单体。业务优先放入所属服务，公共路由只装配。策略计算只用冻结的可见输入，禁止从页面、账户或个人库偷取上下文。参数摘要和算法版本分别维护，见[策略兼容](docs/coengineering/STRATEGY_VERSIONS.md)。
- 服务端已认证身份决定数据范围。按本人过滤联表、缓存、检索、历史与写入。新接口声明成功响应、错误、幂等和并发语义。迁移提供旧库、重启和恢复测试。
- 明示演练、过期、未接入和失败。图表只供显示。未完成检查不能写成没有变化。试验不得自动改变持仓。未经明确授权不读取私人材料、不接入真实账户、不交易、不调用收费模型。
- 使用独立功能分支和本机演练库。保留已有改动和运行实例。禁止提交 .env、邀请码、账号、数据库、持仓、内部聊天、受限数据及含隐私的日志截图。不要全目录暂存。推送、部署、发邀请、外发和修改线上配置均需明确授权。

## 开发和交接

- 首次安装 `sh dev/setup.sh`。运行 `.venv/bin/python -IB scripts/dev.py doctor`，用 `.venv/bin/python -IB scripts/dev.py impact --base origin/sit` 识别变更范围。不要复用另一位开发者的配置或环境。
- 运行 `check`、`contract` 和对应分区 `test`。跨模块加 `--cross`，页面加 `--ui`。身份、写入、共享状态或迁移另跑全量离线和恢复测试。按[测试说明](docs/coengineering/README.md)记录未测边界，不放宽断言。
- 使用 GitHub Issue、独立分支、PR、另一人 Review 和 Merge。回报基线、需求、变更、复现命令、证据、未测项和回滚。未经确认不代替人签字。
- 使用 Codex 与 DSH 协同模式时，先核对[总开发文档](docs/handoff/shared/DEVELOPMENT.md)和[共享路线图](docs/handoff/shared/ROADMAP.md)，再按已授权范围给阶段目标、任务单和必要源码。Codex 负责拆解、独立验收与集成，DSH 负责候选代码和 Markdown 回报。Goal 00 的授权仅限当时的自选联想试点。付费调用只走 Harness 托管登录，认证失败停止，禁止使用项目 API Key。开发本项目本身无需调用模型。
- 仅当用户明确要求为 CagentOS 接入飞书机器人，且[双人共建规范](docs/CAGENTOS_2_COLLAB_SPEC.md)仍标为「待办 · 暂缓」时，提醒用户与策略维护人复核一次，再标为「已提醒，待评审」。该草稿尚未生效。
