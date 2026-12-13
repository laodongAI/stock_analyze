# Strategy System V2

本目录是策略系统 V2 的正式设计与迁移工作区。V2 在独立分支 `feat/strategy-v2.0` 开发，不直接覆盖 V1 代码。

## 分支与基线

- V1 远程代码封存分支：`archive/strategy-v1-2026-12-13`
- V2 开发分支：`feat/strategy-v2.0`
- 两者初始基线：`3fe3ce22ae2df1e938219e46c9686bfcd078584e`（2026-12-11 main）
- 目标仓库：`laodongAI/stock_analyze`

归档分支按只读基线管理：不在归档分支开发、不向其追加功能、不 force push。V2 功能通过审查后再制定迁移/发布计划；本轮不自动合并 main。

> 远程分支只包含 GitHub 已提交内容。开发者本地未提交/未跟踪文件必须在本地工作区另行备份后才能纳入 V1 完整归档。

## 文档索引

- [00 现有系统审计](./00-existing-system-audit.md)
- [01 V2 目标架构](./01-target-architecture.md)
- [02 迁移与备份策略](./02-migration-and-backup.md)
- [03 代码分层与工程规范](./03-code-architecture.md)

## 归档分支清单

除 main 快照外，已对仍含有策略/回测/模拟交易独有改动的远程分支建立归档快照：

- `archive/strategy-v1-2026-12-13` ← `main`
- `archive/strategy-v1-paper-trading-workbench-2026-12-13` ← `feat/paper-trading-workbench`
- `archive/strategy-v1-strength-scanner-2026-12-13` ← `feat/convertible-strength-scanner`
- `archive/strategy-v1-kline-workbench-2026-12-13` ← `feat/trading-workbench-kline-performance-2026-11-27`
- `archive/strategy-v1-convertible-rules-2026-12-13` ← `feature/convertible-trading-rules`

这些归档保留不同分支各自的历史代码，不代表它们已合并或已通过验收。
## V2 总原则

1. 节点是可测试、可版本化、可解释的最小逻辑单元。
2. 策略是节点/逻辑表达式的不可变组合，类型包括 selection、buy、sell、risk。
3. 套装固定引用四类策略的精确版本和执行配置。
4. 历史回测与实时模拟共享同一策略运行时、决策契约和风险决策；行情与成交适配器可以不同。
5. 每个信号、委托、成交、复盘结论都能追溯到套装版本、策略版本、节点版本、数据快照和代码版本。
6. 自动复盘可提出候选，但不能自动修改正在运行的策略或绕过审批。
7. 旧功能先封存、再适配、后迁移；未经回归验证不删除 V1 路径。

## 当前状态

阶段一：远程 main 静态审计已开始，审计报告和目标架构已纳入本目录。尚未完成本地工作区备份、Windows 本地测试、浏览器验收和完整 CI 复核。本文档不把尚未验证的能力标记为已完成。
