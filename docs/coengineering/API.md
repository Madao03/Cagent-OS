# 双人工作台 API 成功响应 · v2.1

[OpenAPI 快照](openapi.json)记录具体字段、必需性和联合类型。[响应模型](../../src/cagent_os/interfaces/http/research_responses.py)在实际 FastAPI 路由上生效。[行为测试](../../tests/test_research_responses.py)在独立临时工作区创建两个模拟账号，不读取现有账号。

## 如何使用

下文接口省略 `/api/v2/research`。使用已登录用户的 Bearer 会话，服务端确定成员。前端使用 [req](../../src/cagent_os/interfaces/http/static/workbench/app.js)，请勿在代码、请求体、示例文件或日志中保存凭据。以下响应为合成示例或注明的字段节选，实际调用应使用本人刚读取的版本和 ID。错误、认证与事务语义见[技术规范](SPEC.md)。

**覆盖范围**　原有 55 项加上只读旧试跑查询，共 56 项研究操作，成功响应空结构为 0。只统计路由的 200 响应。具有成功模型不保证每种运行模式都能成功访问，如双人离线版的 `POST /g1/check` 会拒绝启动外部采集。递增补充内部动态字段时保持对原有记录的兼容。

## 从查询到本人确认

### 今日读取、持仓和自选

`GET /daily` 返回 `DailyBoard`。下方节选展示两种不同状态。持仓存在时没有估值可留空，尚未生成策略时不能当成已核验无信号。

```json
{
  "watchlist": [{"instrument":"NASDAQ:PLTR","label":"Palantir","group_name":"测试组"}],
  "day": {"priority":["review-a"],"gaps":["awaiting-source"]},
  "g1": {"offline":true,"book":{"version":1,"positions":[{"instrument":"NASDAQ:MU","lot_id":1,"quantity":"3","market_value":null,"price":null}]}},
  "g2": {"strategy":null,"strategy_alerts":[]},
  "g4": {"items":[]}
}
```

`day.priority` 与 `day.gaps` 保存课题 ID。按 ID 查 `items` 和 `day.contexts`。普通工作台有些版本不挂载 `g1` 到 `g4b`。隐藏原判断的 `GET /desk?independent=true` 只返回 `items`、`cursor` 和 `independent`，不应从页面缓存补回私人字段。

**标的搜索在浏览器完成。** [目录构建器](../../scripts/update_watch_directory.py)批量生成三个文件。浏览器从 `/workbench/assets/` 读取 `issuer-index.json`、`pair-index.json` 的 `rows` 以及 `product-index.json` 的 `sources.*.rows`。本机的 `watchCatalog` 和 `watchMatches` 合并公共目录、已授权的别名和当前研究范围。没有独立的 ticker 搜索 API。`POST /g2/search` 检索本人可见的资料。仅查看图表不会订阅价格或建立持仓。

输入 `ena`，从多个候选中明确选择 OKX 永续。确认新增时前端补齐名称，`POST /desk/actions` 的请求示例如下。

```json
{"action":"watch","request_id":"add-watch-1","instrument":"OKX:ENA-USDT-SWAP","label":"ENA / USDT","group_name":"观察"}
```

成功响应保留原始场所标识，图表别名 `OKX:ENAUSDT.P` 只在展示时使用。

```json
{"action":"watch","request_id":"add-watch-1","instrument":"OKX:ENA-USDT-SWAP","label":"ENA / USDT","group_name":"观察","at":"2026-01-01T00:00:00+00:00","scope":null,"task_id":null,"version":null,"until":null,"note":""}
```

`POST /g1/portfolio` 的批次写入回执如 `{"version":1,"count":1,"duplicate":false}`。随后重读 `/daily` 核对 `g1.book.version` 和持仓批次。`POST /portfolio` 还支持个人材料，其回执包含 `positions`、`inbox` 与 `duplicate`。更正同一份原件应核对 `id`、`revision`、`replaces_id`，不要覆盖历史引用。

### 策略试跑、转研究和组合

1. `GET /g2/lesson` 取 `example` 与 `trials`。提交 `POST /g2/lesson/trial`，请求含原样例指纹、`expected_version=trials.length`、新 `wait_days` 和唯一 `request_id`。首次返回 `{"number":1}`。重读试验的 `old`、`new`，分开核对 `version`、`algorithm_version`、`parameter_version` 和费用。历史版本无法证明的字段保留未知。`GET /g2/lesson/history` 可读本人的旧记录，空结果是 `{"examples":[]}`。
2. `POST /g2/run` 创建日常版次后返回如 `{"edition":2}`。从 `g2.strategy.latest.signals` 读取 `instrument`、`state`、`signal_date` 和可能存在的 `trigger_date`。核对策略档案可读 `GET /g2/strategy/versions/2`，其中按天列出 `days`。触发确认 `POST /g2/triggers/ack` 返回 `event_id`、`handled`、`handled_at`，不产生模拟成交。
3. `POST /g2/act` 传 `kind=strategy`、`action=research`、可见标的、`edition`、当前处理版本、`question`、`note` 和请求号。返回如 `{"version":1,"task_id":"g2-example"}`。在 `g2.links` 查到关联，再读取 `GET /tasks/g2-example`。未创建课题的操作可返回 `task_id=null`。
4. 从本人策略进入组合，`POST /g4/decisions` 使用 `origin={"kind":"strategy","version":2}` 指向日常存档版次。提交初判时同时提供标的、`book_version`、意图、文字与条件。初判回执示例为 `{"plan":1,"version":1,"revision":0,"task_id":null}`。确认后事件版本升为 2，决策修订号升为 1。核对 `g4.items[].initial.origin` 的冻结来源。再次请求补证可以增加事件版本并返回课题 ID，修订号应保持不变。
5. `POST /notebook/{task_id}` 返回当前 `version`、`sources`、`cards`、`duplicate` 和 `task_id`。按证据版本检索，核对卡片的 `source_ids` 与 `inbox_ids`。`POST /g3/memory` 的回执如 `{"version":1}`。需要审计自动证据时读 `GET /tasks/{task_id}/replay?version=5`，比较 `evidence`、`outcome`、`recomputed` 和 `reproduced`。

## 完整操作清单

以下按影响范围分组。相同路径下不同 HTTP 方法分别计数。类型对应快照 `components.schemas`。联合分支依实际操作或读取模式选择。

### P0 跨模块读写与版本 · 34 项

| 操作 | 成功响应 |
| --- | --- |
| `GET /daily` | DailyBoard |
| `GET /desk` | Desk / IndependentDesk |
| `POST /desk/actions` | WatchReceipt / RemoveReceipt / OtherReceipt |
| `GET /desk/{task_id}` | Item |
| `POST /g1/plan` | PricePlan |
| `POST /g1/portfolio` | PortfolioUpdateReceipt |
| `POST /g2/act` | StrategyAction |
| `POST /g2/check` | Edition |
| `GET /g2/document/{doc_id}` | NewsDocument |
| `POST /g2/feed/read` | MarkRead |
| `POST /g2/feed/research` | ResearchLink |
| `POST /g2/feed/social` | DocumentReceipt |
| `GET /g2/lesson` | Lesson |
| `POST /g2/lesson/decision` | Retained / Edition |
| `POST /g2/lesson/feedback` | FeedbackRevision |
| `GET /g2/lesson/history` | LessonHistory |
| `GET /g2/lesson/missing` | Lesson |
| `POST /g2/lesson/trial` | TrialNumber |
| `POST /g2/run` | Edition |
| `POST /g2/search` | NewsSearch |
| `POST /g2/triggers/ack` | TriggerAck |
| `POST /g2/validation/decision` | Edition |
| `POST /g2/validation/trial` | ValidationTrial |
| `GET /g2/validation/{edition}` | StrategyComparison |
| `GET /g2/validation/{edition}/missing` | StrategyComparison |
| `GET /g2/{kind}/versions/{edition}` | StrategyArchive / Brief |
| `POST /g3/memory` | VersionReceipt |
| `POST /g3/reading` | VersionReceipt |
| `POST /g4/decisions` | DecisionReceipt |
| `POST /g4b/replay` | LedgerReplay |
| `POST /g4b/reports` | LedgerUpdate |
| `POST /g4b/reviews` | LedgerReview |
| `GET /portfolio` | Portfolio |
| `POST /portfolio` | PortfolioReceipt |

### P1 证据与处置 · 15 项

| 操作 | 成功响应 |
| --- | --- |
| `GET /alerts` | Alert[] |
| `POST /brief/act` | BriefAction |
| `GET /brief/document/{doc_id}` | Filing |
| `POST /brief/monitor` | MonitorReceipt |
| `POST /brief/poll` | PollReceipt |
| `POST /commands` | Task |
| `POST /g1/agenda` | AgendaReceipt |
| `GET /notebook` | DueList |
| `GET /notebook/{task_id}` | Notebook |
| `POST /notebook/{task_id}` | NoteReceipt |
| `POST /notebook/{task_id}/lookup` | EvidenceLookup |
| `GET /tasks` | Task[] |
| `GET /tasks/{task_id}` | Task |
| `GET /tasks/{task_id}/events` | TaskEvent[] |
| `GET /tasks/{task_id}/replay` | Replay |

### P2 辅助读取与演练 · 7 项

| 操作 | 成功响应 |
| --- | --- |
| `GET /context` | TargetChoice / ResumedTask |
| `GET /g1/bars/{symbol}/{period}` | Bars |
| `POST /g1/check` | MarketCheck |
| `POST /notebook/{task_id}/triage` | SuggestedGrade |
| `GET /paper/{task_id}` | PaperPlans |
| `POST /paper/{task_id}` | PaperReceipt |
| `GET /tasks/{task_id}/assignment` | Assignment |

## 剩余边界与变更验收

- P0 仍需保护个人版本、旧档和幂等。动态字段允许原样透传，报表内部的评分明细、行情指标和财务原件未全部拆成独立字段。扩展时应先给兼容样本，再收紧必需字段。
- P1 范围外的成员注册、登录、当前会话、注销由 `/api/v1/auth` 提供。鉴权和退出清理用成员行为测试核对。这四项不计入研究成功响应覆盖率。
- P2 范围外的 `/` 是跳转，`/health`、`/health/live`、`/health/ready` 是运行探针，静态目录和 TradingView 图表不计为业务 API。上述八项范围外操作的成功响应结构单独跟进。
- 更改路由时一起更新模型、真实调用断言与快照。运行 `.venv/bin/python -IB scripts/test_phase1_offline.py tests/test_research_responses.py` 和 `.venv/bin/python -IB scripts/dev.py contract`。快照相同仍需要验证身份、旧请求重试和跨用户不可见。

## 版本兼容补充

- 重放成功的 `POST /g2/run` 只返回原有回执，不会刷新最后成功时间、清零失败次数或取消其后的补查。
- `GET /g2/validation/{edition}` 的历史规则与本机算法不一致时，返回原始 `trials`、`days` 和 `history`，设置 `read_only=true` 和 `gap`，`rows=[]`、`comparison={}`。未保存的评分保持缺口，不用当前算法重算。界面显示只读，试验和选择请求返回冲突，原来已经成功的同号请求仍按原回执处理。
