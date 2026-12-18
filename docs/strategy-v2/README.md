# Strategy System V2

本目录是策略系统 V2 的正式设计与迁移工作区。V2 在独立分支 `feat/strategy-v2.0` 开发，不直接覆盖 V1 代码。

## 六阶段实施计划

详细任务分解、依赖关系和验收门槛见 [04-six-phase-delivery-plan.md](./04-six-phase-delivery-plan.md)。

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

## 当前状态（2026-12-13）

- 已建立 V1 远程归档分支和 V2 独立开发分支。
- 已完成远程 main 静态审计和 V2 代码分层规范。
- 已在 backend/strategy_v2 建立版本化节点注册、参数校验、三值逻辑 AST 解释器和静态类型校验器；支持闭合 AST 字段、节点/版本引用、参数 schema、特征白名单、运算符元数与类型兼容检查。
- 已建立独立 SQLite 策略资产/不可变版本仓储：版本追加、父版本链、依赖快照、SHA-256 内容哈希及防修改/删除触发器；默认使用 data_cache/strategy_v2.db，不写 V1 store.db。
- 已提供特征目录、表达式校验、策略资产创建、版本追加和历史读取 API；策略根表达式必须返回 boolean。
- 已在 frontend/src/modules/strategy-v2 建立类型化 API、节点目录页面和交互式 AND/OR/NOT 节点构建器。
- 已创建 Draft PR #18，尚未合并。
- 最近一次 GitHub Actions run（49094971868）中 Backend tests 与 Frontend typecheck/build 均 failure；连接器返回的 jobs 没有 logs_url/steps，根因仍未确定。不得视为通过，也不能推断为 runner 或代码问题。
- Windows 本地工作区备份、SQLite 一致性备份、完整 pytest、pnpm build、浏览器验收和真实行情验证尚未完成。

V2 当前仅为第一阶段基础切片，不代表完整策略构建、套装、回测、模拟或复盘闭环已经交付。

- [V1 → V2 迁移治理与资产复用决策](07-v1-to-v2-migration-governance.md)
- [V1 复盘指标迁移基准](08-v1-review-metric-spec.md)

## V1/V2 主线决策（2026-12-14）

- V2 是唯一长期架构与功能演进主线。
- V1 冻结同类新功能，保留为算法、历史数据、业务口径和兼容资产来源。
- 逐项迁移并完成同条件对照后，才允许切换 V1 入口；最后才清理无调用方的重复代码。
- 不删除历史数据、账本、复盘报告或策略版本；不允许 V1/V2 同时写同一模拟账户。
- 迁移治理和逐项准入门槛见 [07-v1-to-v2-migration-governance.md](07-v1-to-v2-migration-governance.md)。

- [V1 行情、特征与成交约束审计](06-v1-market-data-execution-audit.md)
- [可转债基础元素扩展与四类策略模板审计](14-convertible-bond-feature-expansion-audit.md)
- [账户状态快照与跨 Bar 信号状态机](15-account-state-and-bar-state.md)
- [账户快照与统一决策运行时接入](16-runtime-account-signal-integration.md)
- [FIFO 持仓批次与持久化账户净值曲线](17-fifo-lots-and-equity-curve.md)
- [可转债历史特征覆盖率只读审计](18-bond-feature-coverage-audit.md)
- [可转债点时特征合成 Golden Vectors](19-bond-feature-golden-vectors.md)\n- [FIFO 持仓批次与持久化账户净值曲线](17-fifo-lots-and-equity-curve.md)
