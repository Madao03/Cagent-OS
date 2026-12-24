# v2.1 共同开发与评审

GitHub 承载代码与评审。首次开发见[环境与命令](docs/coengineering/README.md)，AI 助手从 [AGENTS.md](AGENTS.md) 开始。

## 分支约定

| 分支 | 用途 | 允许的协作路径 |
| --- | --- | --- |
| `sit` | v2.1 日常集成与共同验收 | 通过任务 PR 合入。记录验收的完整 SHA，分支更新后重新核对差异 |
| `feature/*`、`fix/*`、`docs/*` | 每项工作一条分支 | 从最新 `origin/sit` 创建，向 `sit` 提 PR，由另一人评审 |
| `release/v2.1` | 初始快照 `0ee59ea` | 保持不变，供复现和比较 |
| `main` | 默认分支，仍承载旧主站 | 不接收 v2.1 功能 PR，不与 `sit` 强行拼接历史 |

这些约定由贡献者执行。提交或合并不会自动部署 SIT。合并后按相同 SHA 在各自的隔离环境复验。未来切换主线需另行批准，先归档旧主线，等新主线与 `sit` 具有共同祖先再建立发布 PR。切换时复核默认分支、保护规则、CI 与回滚方案。

## 角色建议，待双方确认

建议产品维护人主持产品、架构、今日、研究与组合。策略维护人优先维护策略定义、选股和回测验证。公共接口、跨模块状态、身份与数据迁移由双方共同 Review。任务分工不赋予读取对方数据或发布服务的权限。

## 每次改动怎样进入集成分支

1. 在 Issue 中记录 PRD 编号、复现样例、预期、反例、非目标、负责人和验收人。讨论结论写回 Issue 和仓库文档，私人对话、邀请码、密钥及原始持仓不进入仓库。
2. 从最新 `origin/sit` 切 `feature/<任务号>`、`fix/<任务号>` 或 `docs/<任务号>`。任务号使用小写字母、数字和短横线。每人维护独立依赖、配置和库。用 `scripts/dev.py impact` 识别共享文件。先提交能复现问题的测试，再提交最小实现。
3. 优先改分区内的业务逻辑和视图。公共路由只负责装配。跨模块约定写在[技术规范](docs/coengineering/SPEC.md)。改变接口时同时提交示例、快照差异和旧客户端验证。改变算法行为时独立提高算法版本；改默认参数另核参数版本。
4. 只暂存逐项审阅的文件。核对 `git diff --cached --check`、`git diff --cached --stat` 和实际补丁。提交格式示例为 `test(strategy): explain re-lock after expiry [STR-001]`。禁止用工作区全量暂存代替检查。
5. 获准后推送本人的功能分支，在 GitHub 明确选择 base 为 `sit`，compare 为本人任务分支。检查 Files changed 是否只包含本次需求。填写 [PR 模板](.github/pull_request_template.md)，链接 Issue，列出变更前后、失败测试、兼容性、已跑命令、未测项与回退计划。测试样例只用合成或获准公开内容。
6. 另一人在干净克隆中复核差异、独立运行受影响测试并 Review。拒绝跨人读写、丢失历史、模拟值伪装实源、未说明的契约变化或无回滚的迁移。修复后重跑。双方确认共用契约改动，检查通过后由负责合并的人 Merge。代码合并与上线授权分开。
7. 冲突时在干净的功能分支上执行 `git fetch origin sit`、`git merge FETCH_HEAD`，保留双方业务意图。不要直接接受某一侧的数据库、快照或协议文件。重新生成快照，复验旧版数据和双人流程。无法确认时中止本次合并，在 PR 记录待决问题。共享分支不强推。
8. 代码回退走单独的 revert PR。涉及数据时先评估逆向兼容，在恢复副本验证旧版后再切回。功能分支删除与保护规则由维护者按 GitHub 权限决定。

## 完整示例 · STR-001

[任务卡](docs/coengineering/STR-001.md)要求回答同一次触发为何可能来自不同锁定。策略维护人独立建立 `feature/str-001`，复现合成输入，增加 `tests/test_g2_strategy_wait.py`。验证 AMD 提前到期、NVDA 同日不同候选和 MU 缺下次开盘。保持默认等待期与真实持仓不变。

```sh
git fetch origin refs/heads/sit:refs/remotes/origin/sit
git switch --no-track -c feature/str-001 origin/sit
.venv/bin/python -IB scripts/dev.py demo --wait-days 3
.venv/bin/python -IB scripts/dev.py test strategy
.venv/bin/python -IB scripts/dev.py contract
# 完成任务卡中的测试改动，再检查并提交
git add -- tests/test_g2_strategy_wait.py
git diff --cached --check
git commit -m "test(strategy): distinguish a renewed lock [STR-001]"
```

上面示例从尚未建任务分支的干净克隆开始。若已在 `feature/str-001`，从演练命令继续。先按任务卡完成测试改动，再暂存和提交。获得发布授权和仓库写权限后，只推送任务分支。以下命令假设使用已登录的 GitHub CLI。

```sh
git push -u origin feature/str-001
gh pr create --base sit --head feature/str-001 --web
```

没有仓库写权限时，先完成本地提交，再与维护者确认 Fork 或权限安排。GitHub 如未自动带出模板，手工复制[模板](.github/pull_request_template.md)。不要将自选、真实策略输入或密钥放进公开 PR。

完成后按上面的第 5–6 步发 PR 和 Review。评审人对同一输入检查两次 NVDA 的锁定日和候选编号，确认没有改日常规则。合并后记录提交号、验收输出、遗留问题并关闭 Issue。若业务决定禁止再锁定，另开规则变更任务，不能把假设塞入此回归测试。
