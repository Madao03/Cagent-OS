# P2b 策略版本与教学历史

**使用路径**　进入「策略 → 策略验证 → 试跑 P2b」。如果本人在旧版教学样例中保存过试验，页面显示「查看旧版试验与反馈」。这里可以查看当时的单边费率、规则版本、比较结果、处理理由和历次反馈。不重新计算旧试验，不提供采用、修改和追加反馈操作。

## 版本如何使用

| 字段 | 来源 | 变化条件 |
| --- | --- | --- |
| `algorithm_version` | [g2_strategy.py](../../src/cagent_os/research/g2_strategy.py) 中的 `P2B_ALGORITHM_VERSION`，初值 `P2b-1` | 变更因子计算、锁定或重锁规则、成交模拟等行为时，由开发者显式提高末尾整数。UI 不能指定 |
| `parameter_version` | 规范化后的完整 `P2bConfig` 摘要，取前 12 个十六进制字符 | 更改等待期、单边费率等参数时变化。相同参数在算法升级后保留原摘要 |
| `version` | 上述两个字段以短横线连接 | 兼容 RC1 的复合规则标识，如 `P2b-1-5d950dc1bc39`。用于候选身份、运行延续和提醒去重 |
| `edition` | 本人日常策略归档序号 | 运行产出新版本时递增。教学样例使用字符串 `lesson`，不占本人日常版次 |
| `example` | 教学输入、合成审查卡与对照规则的指纹 | 审查卡含复合规则标识。无审查卡时显式纳入规则标识。两个账号可用同一公开样例，试验各自保存 |

单纯调整费率时，保留算法版本。算法与参数同时变化时，两个字段各自更新。新增字段只投影既有身份信息，避免同一份 RC1 结果仅因字段增加产生假更新。旧代码若不认识后续算法，不能据此声称可以完全复现后续算法的行为。

## 存储与接口

- 继续使用 `p2b_lessons(owner, example, number)` 和 `p2b_lesson_events(owner, example, number, seq)`。保留旧版表结构、编号、时间和原始 JSON。新试验在 `old`、`new` 两条比较记录中独立保存算法、参数版本和 `cost_bps`。读取旧记录时从复合标识解析版本。仅已核实的 RC1 默认配置能补回 10 bp，无法可靠确定的旧值显示为未留存。
- `GET /api/v2/research/g2/lesson` 返回当前教学样例和本人的当前试验，`archived_examples` 为本人有记录的旧样例数。当前与历史试验序号都可以从 1 开始，回查时需要连同样例编号。
- `GET /api/v2/research/g2/lesson/history` 只读返回 `examples`。每项包含 `example`、`read_only`、三个版本字段、`cost_bps` 和 `trials`。每个试验的 `revision`、`action`、`reason`、`result`、`feedback` 取自原始事件。未登录返回 401，附加查询参数返回 422，无本人历史返回空列表。未提供按他人账号或样例编号查询的接口。
- 新请求若引用旧样例，试跑、选择和反馈返回 409。重发已成功的同号同内容命令只重放原回执。查历史不触发日常策略调整、提醒或持仓写入。教学历史只保存原试验已经记录的结果与事件，不凭当前规则补出当时没有封存的行情和意见。
- 相关入口见[教学路由](../../src/cagent_os/interfaces/http/routes_strategy_lesson.py)、[历史投影](../../src/cagent_os/research/strategy_lesson.py)、[日常运行](../../src/cagent_os/research/g2_desk.py)、[比较逻辑](../../src/cagent_os/research/g4c_validation.py)及[前端](../../src/cagent_os/interfaces/http/static/goal01/validation.js)。

## 升级验收

在仓库根目录运行以下命令。临时数据库、临时成员和合成样例均由测试创建。费率变更仅在测试进程中模拟。

```sh
.venv/bin/python -IB scripts/test_phase1_offline.py tests/test_g2_strategy_versions.py tests/test_merge_lesson.py tests/test_g4c_api.py tests/test_g2_strategy.py tests/test_merge_triggers.py tests/test_merge_rolling.py
node scripts/test_merge_lesson.cjs
```

1. 原版默认 10 bp。甲乙对同一教学样例分别试验、保留、反馈。用 RC1 字段重开后，本人记录仍在原样例。
2. 教学费率升至 15 bp 后，当前试验列表为空。本人旧记录显示 10 bp，两人看不到对方的理由或反馈。旧版新写请求被拒绝。再次重启后新旧试验均保留。
3. 固定全部参数，只切换算法标识，检查参数摘要不变、复合标识改变、新旧运行分版、旧试验保留。此测试验证记录身份，不宣称另一套算法已上线。
4. 浏览器在临时工作区重启服务，分别用桌面和窄屏账号检查历史入口、只读状态、反馈内容和退出清理。禁止使用个人工作区做升级实验。

[历史评分与回执回归](../../tests/test_g2_strategy_integrity.py)验证跨算法读取时不重算、不采纳过期规则，以及重复运行请求不能把后续失败改成成功。日常验证的旧评分未完整封存时按[接口约定](API.md)显示缺口。
