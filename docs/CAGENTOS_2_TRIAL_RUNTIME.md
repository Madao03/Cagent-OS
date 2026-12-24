# 双人试用 · 本机运行与恢复

<!-- v21-history -->
> 历史资料 · v2.0 及更早阶段。当前需求、工作台入口和开发说明见 [v2.1 文档](coengineering/README.md)。

本轮沿用 [04D 独立成员体系](CAGENTOS_2_GOAL04D.md)，只用本机、临时库和离线样本验收。没有向任何人发送邀请，没有配置远程服务。原有工作台可以继续运行。

## 首次使用和再次登录

双击 [try_dual.command](../scripts/try_dual.command) 打开本机工作台。首次注册需要启动终端显示的未使用邀请码。两个名额各有一张码，限各自的独立内测库使用。邀请码从生成起有效 7 天，每张只能注册一次。终端标出的有效期采用 UTC。注册后用本人内测用户名和 6 位数字 PIN 登录，不沿用主站账号。

- 未收到注册结果时，先用刚才设置的用户名和 PIN 登录。若能进入，就不用重复注册。
- 邀请码过期、丢失或已被作废时，联系维护者核对名额。已经注册的名额走账号恢复，不能被补发操作替换。
- 忘记 PIN 时，维护者先核实本人身份，再通过本机终端交互重设。不要把 PIN、邀请码或私人数据发进聊天、工单或截图。
- 如果后续另获授权开放远程内测，邀请码由邀请人安排，不能把本机网址或码转交远程用户使用。

## 本机维护

维护者仅在可信终端操作。以下用一个全新的独立目录举例。普通双击的默认目录为 `$HOME/Projects/cagent-os/temp/goal04d`。已有目录可直接查看有效码，不要再次初始化。专用工具通过目录标记检查 `members.sqlite` 和研究库的对应关系，不读主站用户库。不要使用旧版主站发码脚本。

```sh
cd "$HOME/Projects/cagent-os"
root="$HOME/Projects/cagent-os/temp/dual-private-preview"
scripts/try_dual.command --root "$root" --init
scripts/try_dual.command --root "$root"
```

初始化和启动都会在本机终端展示未注册且未过期的码。把名额编号与接收人记录在受控的本机登记簿，避免记录完整邀请码。以下为独立操作示例，按目的选择一条。名额编号为 1 或 2，无需将旧邀请码作为参数传入。

| 目的 | 操作 | 生效方式 |
| --- | --- | --- |
| 查看 | `scripts/try_dual.command --root "$root" --codes` | 仅显示当前有效的未使用码和期限 |
| 作废 | `scripts/try_dual.command --root "$root" --revoke 1` | 指定名额的未用码失效，不影响另一个名额 |
| 发码 | `scripts/try_dual.command --root "$root" --issue 1` | 仅适用于空缺或到期的名额。有效码仍在时拒绝覆盖 |
| 补发 | `scripts/try_dual.command --root "$root" --reissue 1` | 在同一事务作废旧码并生成新码，重新计算 7 天有效期 |
| 账号恢复 | `scripts/try_dual.command --root "$root" --reset-pin 实际用户名` | 交互输入两次新 PIN，不回显，不接受命令行明文 PIN。旧会话及旧任务授权失效。原停用状态保留 |
| 停用或启用 | `scripts/try_dual.command --root "$root" --disable 实际用户名` 或 `--enable 实际用户名` | 停用即撤销原授权。再次启用后需要重新登录 |

维护命令只作用于指定的本机目录，不提供网页端名额列表、发码接口或远程重设入口。启动终端不应重定向到公共日志。

## 如何判断能否使用

| 接口 | 返回 | 判读 |
| --- | --- | --- |
| `GET /health/live` | 200，`live` | 进程响应 |
| `GET /health` 与 `GET /health/ready` | 200 或 503，`live`、`ready`、`members`、`research`、`sources` | 成员库、研究库和工作台初始化完成后可用。任一核心库不可用则 503。公开公告源未接入或中断单列，不阻止阅读已保存记录 |
| 登录后 `GET /api/v2/research/daily` | `g2.runtime` | 仅本人的日报和策略任务状态。可分别读取上次成功、最近检查、下次重试、是否仍在运行及是否存在可读版本 |

公开探针不返回姓名、名额数、令牌、文件路径、持仓、候选或私人任务状态。`sources` 表示主机已配置的公开公告采集，不证明实时行情、完整股票池或模型可用。未接入为 `not_connected`，准备中为 `preparing`，更新失败为 `failed`，已有数据为 `ready`，完成检查且无新结果为 `quiet`。未完成检查不能按无新结果处理。

注册和登录成功即返回，后台独立调度日报与策略。启动时已有成员并行预热，G2 最多等待 400 毫秒后继续启动。首次读取新用户今日页时，最多给两个任务合计 250 毫秒的准备时间，后续直接显示当前状态和已有结果。以上只限定等待后台计算的时间，不是整个请求的延迟承诺。重启时用户重新登录，优先保留自己的上次成功版本。

## 持久化与上线前待验

专用启动器默认只监听本机。应用工厂使用 `CAGENT_DUAL_ROOT` 指向独立的绝对目录，存在该配置时进入双人专用模式。未来预发布须单独授权，使用独立实例、受控持久目录和单个写入者。不要与主站共用应用进程、邀请库或工作目录。现有 [Dockerfile](../Dockerfile) 的 `/health` 探针已有匹配路由，本轮未构建或部署容器。

停机备份和恢复按 [04D 维护说明](CAGENTOS_2_GOAL04D.md) 进行。恢复至新目录后先核对成员，再逐个启用。旧会话不能恢复。未认领邀请码在恢复时更换，保留原到期时间。恢复和回滚测试期间只允许一个副本接收新写入。远程双机、持久卷、真实连续 48 小时信源观察和实际停机恢复时间仍待验证。

## 本轮离线核验

原始独立应用脚本在临时目录中重跑。给甲的日报增加 2 秒延迟时，修前登录用时 2.377 秒、重启就绪 2.024 秒。修后一次观测为 0.181 秒和 0.411 秒。探针从 404 变为 200。两人分别保存等待 3 天和 10 天，重启后仍各自保留。该测量使用本机 TestClient，不代表网络或设备端首屏耗时。

[运行专项](../tests/test_merge_runtime.py)覆盖阻塞中的登录与重启、探针、个人任务状态、名额生命周期和账号恢复。[成员库](../src/cagent_os/research/dual_members.py)、[探针](../src/cagent_os/research/dual_health.py)、[调度](../src/cagent_os/interfaces/http/routes_goal02.py)和[登录](../src/cagent_os/interfaces/http/routes_members.py)可分别核对。只用临时工作区复测。

```sh
.venv/bin/python -IB scripts/test_phase1_offline.py tests/test_merge_runtime.py tests/test_g4d_*.py
```
