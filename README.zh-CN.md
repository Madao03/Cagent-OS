# CagentOS v2.1 · 双人投研工作台

[English](README.md) · [开发者入口](docs/coengineering/README.md) · [AI 助手从这里读](AGENTS.md) · [贡献指南](CONTRIBUTING.md)

离开两天再回来，先看持仓变化、触发过的条件、未完成的检查和今天要推进的研究。两人可以复现同一份公开或模拟输入，各自保留判断、参数和执行记录。当前是上线前本机候选，未开放共享在线服务，不自动交易。

| 入口 | 日常任务 |
| --- | --- |
| 今日 | 看持仓与自选、变化、到期事项和日报覆盖。数据缺失时回到来源核对 |
| 研究 | 以个股和行业为主线，关联材料、课题、财务底稿、估值与个人判断 |
| 策略 | 试跑 P2b，解释候选、失效与回测差异，选择是否采纳 |
| 组合 | 管理交易假设、条件、操作记录、模拟成交和复盘 |

## 首次启动

需要 Git、macOS 或 Linux，以及 uv 或 Python 3.11。以下以维护者完成发布后的 release/v2.1 为例。核对 README 和提交号再安装。

```sh
git clone --branch release/v2.1 https://github.com/Madao03/Cagent-OS.git
cd Cagent-OS
git switch -c feature/str-001
sh dev/setup.sh
.venv/bin/python -IB scripts/dev.py demo --wait-days 3
.venv/bin/python -IB scripts/dev.py serve
```

首次安装需要可用的软件源或依赖缓存。按终端显示的本机地址和临时码注册，使用两个独立浏览器会话体验。Control+C 关闭并清理临时数据。保留开发记录请先运行 `.venv/bin/python -IB scripts/dev.py init`，再运行 `.venv/bin/python -IB scripts/dev.py serve --persist`。新克隆只带合成目录样例，不用填写密钥或接入真实账户。外部图表按次启用。

## 选择正确入口

- v2.1 使用[双人应用](src/cagent_os/research/dual.py)和上述开发命令。两台电脑分别启动会得到两套独立数据。
- [历史主站](src/cagent_os/interfaces/http/app.py)保留会话、模型和知识库能力。它的账号、环境配置和部署说明不适用于本轮双人服务。
- [个人实验室](scripts/open_research_lab.command)和[历史策略演练](scripts/try_validation.command)用于特定场景复现。双人隔离必须在双人应用验证。

[产品 PRD](docs/coengineering/PRD.md) · [架构](docs/coengineering/ARCHITECTURE.md) · [技术规范](docs/coengineering/SPEC.md) · [API](docs/coengineering/API.md) · [八分区](dev/modules.toml) · [首张任务](docs/coengineering/STR-001.md) · [路线图](docs/coengineering/ROADMAP.md) · [变更记录](CHANGELOG.md) · [部署前手册](docs/coengineering/OPERATIONS.md)
