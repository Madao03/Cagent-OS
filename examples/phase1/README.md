# CagentOS 2.0 · 本地核验

本目录两份 JSON 均为虚构输入。模型、行情服务、向量服务、真实账户和外部通知都不参与。验收形态是命令行与本地 API。

## 一分钟演练

在仓库根目录用已有 Python 3.11 环境运行。第一条命令创建临时工作区，演示同一表格对两位研究者产生不同待办、BTC 盘中到收盘的变化，随后释放临时库。第二条将源码与夹具复制到独立目录，运行不依赖外网的测试。

```sh
.venv/bin/python -IB -m cagent_os.research demo
.venv/bin/python -IB scripts/test_phase1_offline.py
```

| 输入 | 预期 |
|---|---|
| [MU](mu.json) v1 只有 GAAP | 两人待补证，甲乙个人判断不变 |
| MU v2 同一财季非 GAAP 58%–60% | 中点 59%。甲的严格下限 58% 未触发，乙的严格下限 59.5% 触发一次。相等时不触发 |
| [BTC](btc.json) v1 盘中、v2 永续、v3 现货 | 等周收盘 → 缺现货依据 → 正式周收 101 超过前高 100，之后回到 97。保留“曾触发”和“现已回落” |

## 接入约定

1. 运维入口 `python -m cagent_os.research init --root /绝对路径/新工作区 --workspace 标识` 只用于显式初始化。已存在的研究库不会覆盖。首版在 macOS 或 Linux 上由单实例独占目录。重新打开需给出相同的路径与标识。跨入口使用需先关闭上一个持有该目录的实例。
2. 命令行 `session` 复用相同的根目录与标识，按行接受 JSON。身份从进程环境中已签发的 `CAGENT_RESEARCH_TOKEN` 和对应的 `JWT_SECRET_KEY` 校验。仅供可信的本机操作者使用。不把令牌写入参数、示例或研究记录。不在多个使用者间分发签名密钥。
3. 可选 Web 工厂读取 `CAGENT_RESEARCH_ROOT` 和 `CAGENT_RESEARCH_WORKSPACE`。设置 `CAGENT_RESEARCH_ONLY=1` 时只构建独立研究 API，跳过旧账户库、模型、RAG 和定时任务。独立模式沿用已签发的 Bearer 身份，未提供新账号注册。默认现有应用不挂研究库。测试只用内存 ASGI 客户端。
4. 管理员可用 `backup --root /绝对路径/工作区 --workspace 标识 --destination /绝对路径/空目录` 创建一致副本。在独立目录用同一工作区标识重新打开。备份包含所有本地研究者的私人记录，应按整库权限管理。文件系统访问者和签名服务管理员属于受信边界。
5. 首版以手工整理的表格行、周线和出处为输入，校验所给材料内部关系。调用者对材料真实性负责。证据、判断和待办均在独立 research.db，旧聊天、个人笔记与知识库没有迁移。无法跨不同物理副本自动同步。

## 研究接口

前缀 `/api/v2/research`。服务只从认证身份取 owner。并发或旧版本冲突返回 409，别人名下的事项按找不到处理。命令禁止额外字段。

| 操作 | 行为 |
|---|---|
| POST /commands | 发送 create、start、submit、cancel。写入前校验执行与任务版本。客户端丢失响应时重发相同请求体与 request_id |
| GET /tasks · GET /tasks/{id} | 当前用户的精简列表或进度。可按 instrument 过滤 |
| GET /context | 无匹配返回 empty，多条返回 choose，指定 task_id 返回 ready。independent=true 隐藏初判、条件和处置。不会把旧聊天自动注入模型 |
| GET /tasks/{id}/assignment?run_id=… | 当前执行的取证要求和任务版本。只返回取证目标，不含个人判断与阈值 |
| GET /tasks/{id}/events?after=3 | 从指定序号之后续读事件，断线后重新取进度 |
| GET /tasks/{id}/replay | 选填 version、revision、as_of。重用冻结输入复算，不发送提醒。仅给原件 revision 时取最近一次尝试。用任务 version 能回看同一原件的失败提交 |
| GET /alerts | 当前本人待办。新材料缺证不解除旧待办。已核验的更正可替代旧结论，历史仍可回查 |

命令正文格式如下，`spec` 替换为样例中的完整计划，`evidence` 替换为完整表格或周线对象。expected_version 取上一步响应的 version，run_id 取 start 响应。request_id 在同一人同一任务内唯一。

```text
create    action, task_id, request_id, spec
start     action, task_id, request_id, expected_version
submit    action, task_id, request_id, expected_version, run_id, as_of, evidence[, candidate]
cancel    action, task_id, request_id, expected_version
```

CLI 还接受一行 `{"action":"context","task_id":"mu"}`、`{"action":"tasks"}`、`{"action":"alerts"}` 或 `{"action":"replay","task_id":"mu","version":3}`。可执行的完整请求与验证见 [端到端测试](../../tests/test_research_e2e.py)。

**时间与版本。** 数值建议以十进制字符串传递。时间必须带时区。材料公开、收到、可用和实际入库各自留存。回放的 as_of 以系统实际入库时间与当次核验截止时间共同约束，无法把刚补录的材料当成历史上已经收到。复现历史样例可按 version 指定。表格按财季起止和口径识别。周线为同场所、同归一化基准、UTC 周一零时至下一周一零时的左闭右开区间。

**模型边界。** 手工录入可以直接走确定性计算。若提供可选 candidate，必须引用同一版证据且数值等于复算结果。运行失败、部分返回、超时、缺证和冲突都不能触发新提醒。当前不会自动启动长期 Agent，不会生成交易或公开发布。已发送给上游的阻塞调用可能要等到返回后才能完全结束。


**受控交接。** 本地 Python 调用者可对已认领的任务调用 `await session.run_worker(submission, worker)`。执行者只拿到指定问题、版本、截止时点和本次材料，返回 `WorkerReport`。同步、流式或 Supervisor 的终态配合结构化候选参与核验。旧执行结果须重新通过任务版本检查。普通聊天不会自动启动或修改研究任务，演练未调用外部模型。个人判断视图可通过 `/context` 显式续接。
