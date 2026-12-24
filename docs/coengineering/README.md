# CagentOS v2.1 · 共同开发指南

[产品需求](PRD.md) · [架构](ARCHITECTURE.md) · [八分区](MODULES.md) · [技术规范](SPEC.md) · [接口清单](API.md) · [策略版本](STRATEGY_VERSIONS.md) · [部署前手册](OPERATIONS.md) · [路线图](ROADMAP.md) · [变更记录](../../CHANGELOG.md)

这是 v2.1 开发文档的唯一入口。业务细节以本目录为准，协作流程见 [CONTRIBUTING](../../CONTRIBUTING.md)。历史验收材料只说明当时版本的行为。产品改动要一起更新对应条目、接口与测试。发现文档与实际行为矛盾时，先用隔离环境复现并在 PR 中指出差异。

## 策略维护人第一次接手

1. 在 GitHub 确认双方约定的集成分支与提交。以下以 `release/v2.1` 已发布为例。发布前可用相同分支的本地 Git 仓库路径替代地址。不要从历史主站的默认分支猜测当前版本。
2. 需要 Git、macOS 或 Linux、Python 3.11 或 uv。Windows 请使用 Linux 环境。首次安装需公共依赖源或缓存。浏览器测试另需 Node 22 或 24、npm 和 Google Chrome。执行前确认 Git 的签名身份属于本人。
3. 读 [AGENTS.md](../../AGENTS.md) 和 [STR-001](STR-001.md)，在自己的电脑运行下列命令。不需要模型、交易所、券商或另一位成员的密钥。

```sh
git clone --branch release/v2.1 https://github.com/Madao03/Cagent-OS.git
cd Cagent-OS
git log -1 --oneline
git switch -c feature/str-001
sh dev/setup.sh
.venv/bin/python -IB scripts/dev.py doctor
.venv/bin/python -IB scripts/dev.py demo --wait-days 3
.venv/bin/python -IB scripts/dev.py test strategy
```

安装程序会在当前克隆创建隔离环境、从[配置模板](../../dev/config.example.toml)复制缺少的本地配置并生成最小离线检索样本。首次运行的样本不能代表交易所覆盖。公开数据快照、真实账户、内部验收和历史对话不随代码交付。开发环境不可用时的排查方法见下文。

**演练结果**　固定 70 个交易日，用末 40 日作对照。等待期 10 日与 3 日的模拟买入次数分别是 2 和 1，买卖合计分别是 4 和 2。到期、重新锁定、触发和模拟成交要分开解释。

## 数据库与启动

| 命令，均以 `.venv/bin/python -IB scripts/dev.py` 开头 | 行为 |
| --- | --- |
| `serve` | 在空白临时目录创建双人库，终端显示本机网址和临时码。用两个独立浏览器会话注册测试身份。Control+C 后清理目录 |
| `init` | 按本机配置初始化独立持久目录，已有数据和配置不覆盖。默认路径为 `temp/dev-developer` |
| `serve --persist` | 只使用该开发目录。重启后用测试用户名和 PIN 登录。可加 `--no-browser` |
| `list`、`check` | 查看分区；检查清单、测试入口和 P2b 直接导入 |
| `impact --base origin/release/v2.1` | 按本地 Git 基准和工作区改动列出直接影响。也可以接一个或多个相对路径 |
| `test strategy --cross` | 同时运行策略和登记的跨模块回归。`test all` 合并八分区测试并去重 |
| `contract` | 与[受版本控制的 OpenAPI](openapi.json)核对。加 `--base` 比较旧提交的接口，报告字段差异，包括兼容性扩展 |

若要同时开发两项需求，优先每人一个克隆，或在自己的仓库用 Git worktree 分开分支。每个目录重新安装依赖和创建自己的临时数据库，单个工作区只允许一个写入进程。

## 变更和验证

```sh
.venv/bin/python -IB scripts/dev.py impact src/cagent_os/research/g2_strategy.py src/cagent_os/interfaces/http/routes_daily.py
.venv/bin/python -IB scripts/dev.py check
.venv/bin/python -IB scripts/dev.py contract
.venv/bin/python -IB scripts/test_dev_tools.py
.venv/bin/python -IB scripts/check_docs.py
.venv/bin/python -IB scripts/test_phase1_offline.py tests
```

最后一条在临时目录运行仓库 Python 测试，禁用外网，排除原有 sec 联网标记。部署启动、浏览器、目录更新器和开发工具有额外脚本。修改标的目录时运行 `test instruments`。修改身份、备份或迁移时运行 [部署前检查](OPERATIONS.md)。浏览器测试拦截外部服务，用合成数据核对行为。

```sh
npm ci --prefix dev --ignore-scripts --no-audit --no-fund
.venv/bin/python -IB scripts/dev.py test strategy --ui
```

浏览器依赖在 dev 下独立安装，[版本和完整性](../../dev/package-lock.json)随仓库维护。没有 Node 时仍可独立修改策略计算和运行 Python 回归。外部图表只有明确启用时才会从用户浏览器发出请求。

## Pull 后的安全更新

1. 在干净集成分支执行 `git pull --ff-only`。先看 [Changelog](../../CHANGELOG.md) 与 PR 的数据兼容说明，保留原提交号。功能分支按[协作规范](../../CONTRIBUTING.md)同步。
2. Python 依赖变化时使用 `sh dev/setup.sh --update`。它只更新同一次克隆创建并登记的 .venv，不清空其他环境。新旧版本差异大时优先新建干净克隆。Node 锁变化时重新执行 npm ci。
3. 对照配置模板手动合并新增字段。`init` 只补缺失文件，不覆盖已初始化的私有配置或行情目录。目录来源的实际授权、采集和再分发需单独核实。不要把批量目录提交到 Git。
4. 数据结构变化前，先停自己的持久实例。用下方命令备份到新路径，在另一个新路径恢复，验证版本、模块迁移及隔离。保留原目录以便原版本回退。恢复的成员默认停用，按需在本机重新启用。托管环境使用[独立运维流程](OPERATIONS.md)。
5. 更新后重跑 doctor、contract、受影响分区测试和双人验收。兼容性不明时先使用空白临时库，不把旧库直接交给新进程。

```sh
scripts/try_dual.command --root "$PWD/temp/dev-developer" --backup "$PWD/temp/pre-upgrade"
scripts/try_dual.command --root "$PWD/temp/dev-restore-check" --restore "$PWD/temp/pre-upgrade"
```

## 故障排查

| 现象 | 操作 |
| --- | --- |
| 提示已有环境或导入其他目录 | 确认当前克隆，检查 .venv 是否指向其他 worktree。使用全新克隆安装，不删除未知环境 |
| 工作区已打开 | 回到已有实例，或用 `serve` 建临时实例。不要删锁文件、批量关闭终端 |
| 登录失败 | 确认是本机正确实例、使用独立成员账号。进程重启后旧令牌失效。账号维护见[手册](OPERATIONS.md) |
| 页面无行情 | 先看来源是否为演练。默认没有实时源。已选图表不代表指标已更新 |
| 合同检查失败 | 先确认 Python 依赖版本和响应差异。明确兼容策略、验证旧调用方后执行 `contract --write` 并审阅差异 |
| 找不到 Playwright 或 Chrome | 确认 npm 在 dev 目录安装依赖，Chrome 可用，Node 至少 20。记录浏览器环境未测时不要宣称通过 |

## AI 接入提示词

> 先读本仓库 AGENTS.md 和 docs/coengineering/README.md，然后只按 STR-001 任务卡在独立功能分支工作。复现 70 日合成样例和末 40 日中等待 10 日与 3 日的变化，逐项核对 AMD、NVDA、MU 的锁定日、触发与模拟成交。增加一条有业务意义的回归测试。运行模块、接口和隔离检查，按 PR 模板提供可复现的本地提交、结果、未测项及需要澄清的问题。不改业务规则，不接触真实数据、凭据和外部模型，不推送、部署或发邀请。
