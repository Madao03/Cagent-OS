# CagentOS 金融工具调用与数字核验

研究问题是小鹏汽车 2025 年第四季度总营收同比如何，与全年增速相差多少。先读 [一页纸](sample.md)，再在本地重算。运行样例无需账户。自由问答使用模型，路径与结果可能变化。

## 重放

在包含 `examples`、`src` 和 `tests` 的 CagentOS 目录执行，推荐使用独立的 Python 3.11 环境。

```sh
python -m pip install beautifulsoup4==4.12.2 lxml==5.3.0
python examples/arti_review/one_page.py
python examples/arti_review/evaluate.py --output current.json
```

两条 Python 命令均使用包内 SEC HTML，无网络请求、模型调用或 API 费用。原始数据、提交日期和 accession 随 fixture 保存。报告先调用产品的 EarningsReleaseExtractor，再核对当期和可比期损益表的币种、单位、行与列。缺少唯一匹配便停止。这个校验针对指定附件版式；换一家公司需要重新核对。原始抽取记录可能同时出现摘要表的十亿元值和正式财表的元值。

## 实时路径及实测

完整仓库安装 `python -m pip install -e .`。根目录复制 `.env.example` 为 `.env`，按所选服务填写自己的密钥。本次环境使用 `LLM_PROVIDER=deepseek`、`DEFAULT_MODEL_ALIAS=deepseek-flash`、`DEEPSEEK_API_KEY`。模型名称须在账户中可用。可在空工作目录执行以下命令，使临时 SQLite、向量目录与现有研究数据隔离。此时外部 MCP 配置为空，SEC 工具仍可调用。

```sh
cagent-os chat "小鹏汽车 2025 年第四季度总营收同比如何？请用公司披露的人民币数据区分季度与全年，注明来源与证据局限。" --verbose
```

运行时由 ReAct 选择工具，获取 6-K 新闻稿和 20-F 年报，数字溯源门检查文本后允许重试。固定相同问题、模型别名与两个空工作目录，仅改动抽取器及其缓存版本，各运行一次。两次都答对季度同比 38.2%。第一次 86.990 秒、8 次工具调用（2 次报错），第二次 53.942 秒、4 次调用（1 次报错）。工具返回成功也可能没有可用记录。自由生成的调用路径不同，这两次耗时不能归因为修复。运行未提供可对账的账单或 token 总数，费用取决于模型提供方。记录含事件顺序、状态、耗时、门控和最终输出。[修复前实跑](run_before.json) · [修复后实跑](run_after.json)

两次回答均有超出问题的内容。第二次还把在运行日已经过去的 2026 年 5 月写成未来核验点。数字可匹配不保证时态、因果或结论正确。展示稿将判断限于公告实际能回答的问题。

## 同输入对照

基线 `d79b53ba587ecc306f45681ac4ba6c5f473a93bc`。取一家公司的四份公告，手工按原表确定六个期间案例（含一项不该出现的单季度），按期间存在性、CNY 及以元计的带符号精确数值判断。原抽取器把其他非经营收益等行映射为营业利润。修复限定营业利润行名，并提升缓存版本以触发重新提取。21 项字段检查从 13 项通过增至 17 项；全部字段正确的案例从 1/6 增至 5/6。剩余四项失败集中于同一个未抽出的半年记录。季度缺值须保留。该数据只评价抽取和拒绝错期的行为。

用完整 Git 历史可重建两个版本的结果。ZIP 附带前后每项原值及输入哈希，免历史即可重算当前值。

```sh
python examples/arti_review/evaluate.py --compare-base --output comparison.json
```

既有能力包括 SEC 检索、表格抽取、Agent、事件与溯源门。此次新增一页纸和独立小评测，修复营业利润字段并记录可复核的失败。产品团队负责 CagentOS 的产品设计、决策与验收，实现使用 AI 编码工具。[逐项评分](eval_results.json) · [完整项目](https://github.com/Madao03/Cagent-OS)
