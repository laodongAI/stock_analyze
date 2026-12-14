# V1 现有策略系统审计（远程 main 静态审计）

- 审计对象：`laodongAI/stock_analyze` 的 GitHub `main`
- 基线：`3fe3ce22ae2df1e938219e46c9686bfcd078584e`
- 基线提交时间：2026-12-11 16:35:05 UTC
- 审计方式：仓库目录树、关键设计文档、核心 Python 模块和 Vue 页面静态检查
- 重要限制：未访问用户 Windows 本地工作区；未执行 pytest、pnpm build、浏览器 E2E 或本地数据库验收。因此本报告是静态审计，不是功能验收结论。

## 1. 现有资产清单

### 1.1 策略领域与版本

已存在：
- `stock_analysis/strategy_domain.py`：Selection/Trading/Buy/Sell/Risk/Combination 等领域对象；生命周期枚举；不可变版本摘要；组合兼容旧 trading 引用及四类引用。
- `stock_analysis/strategy_repository.py`：SQLite 策略定义、不可变版本、生命周期事件和验证证据仓储；版本递增和快照摘要。
- `stock_analysis/strategy_catalog.py`：聚合 strategy_lab、fusion_strategy_version 和领域仓储的只读目录。
- `server/routers/strategy_sets.py` 及相关 API：策略集、复盘、回测、版本和监控接口。
- `frontend/src/views/StrategyCombinationCenterView.vue`：组合中心已存在四类策略资产选择、版本绑定、选债池、生命周期、风险预审和证据等交互。

边界：
- `docs/strategy-center-acceptance.md` 明确策略目录当前是只读目录，不能将目录可见等同于策略可编辑/可执行。
- `docs/strategy-domain-model.md` 明确领域仓储本身尚不等于统一执行器；历史 StrategySpec 和 fusion_strategy_version 仍独立保留。
- `docs/strategy-combination-center-ui-contract.md` 说明组合级真实回测/模拟报告和执行闭环仍有未完成项。应以当前 API 和测试重新验收，不能仅凭文档描述认定已完成。

### 1.2 策略逻辑和指标

已存在：
- `stock_analysis/strategy_fusion.py`：trend/momentum/volume/volatility/VWAP/price_action/stock_linkage 等特征掩码；条件组支持 all/any；特征使用已完成行情数据。
- `stock_analysis/paper_intraday_rules.py`：盘中行为规则。
- `stock_analysis/strategy_set_rules.py`：规则参数及信号计算。
- `stock_analysis/strategy_sell_policy.py`：卖出策略政策及 MACD 退出逻辑。
- `stock_analysis/paper_market_regime.py`：创业板指数环境闸门。
- `stock_analysis/strategy_selection.py`：选债候选、排名、入选/排除记录和快照。

缺口：
- 未发现统一的 `strategy_nodes` 注册中心、节点版本注册契约或通用 evaluator 接口。
- 融合特征集合并不等于完整节点库：尚需统一参数 schema、输入/输出 schema、周期/预热要求、缺失值策略、解释结果和节点测试元数据。
- all/any 条件组不能替代通用 AST；需要补齐 AND/OR/NOT/IN、比较、区间、交叉、连续满足、嵌套、短路/错误语义和静态类型检查。
- 不应把已有特征全部直接包装成节点而不检查计算口径、因果性和缺失数据行为。

### 1.3 回测和实时模拟

已存在的执行相关模块：
- `stock_analysis/backtest.py`、`strategy_regression.py`、`strategy_set_backtest.py`：多条历史研究/回测路径。
- `stock_analysis/paper_strategy_runtime.py`：实时与历史回放共用的盘中策略决策逻辑。
- `stock_analysis/strategy_set_engine.py`：策略集 replay/live 共用的决策、账本、成交和风控会话模型。
- `stock_analysis/fusion_paper_engine.py`：融合策略实时扫描、退出监控和模拟撮合。
- `stock_analysis/paper_execution.py`：成交量参与率、价格边界、风险限量等执行约束。
- `stock_analysis/strategy_run_*.py`：运行生命周期、信号、市场、Bar、执行和账本分模块。
- `stock_analysis/strategy_set_review.py`、`strategy_set_evolution.py`：复盘、候选优化和模拟晋升相关能力。

关键风险：
- 当前不是单一的策略运行时。至少存在 paper_strategy_runtime、strategy_set_engine、fusion_paper_engine 等不同执行入口。
- 文档 `docs/strategy-runtime-unification.md` 已记录实时与历史在部分决策层统一，但部分成交、成交量口径、订单有效期、资金冻结/账本、多标的共享资金和逐笔差异仍待严格对照。
- `strategy_regression.py` 与 `strategy_set_engine.py` 的时间粒度/成交适配规则并不完全相同；V2 必须显式定义统一事件与成交语义，不能仅复用函数名就认定一致。
- 复盘/自动演化能力目前分散在不同策略集和模拟流程中，尚需统一报告、人工复盘、问题归因和优化任务的数据契约。

### 1.4 前端现有页面

已存在的主要页面：
- `StrategyCatalogView.vue`：策略资产只读目录。
- `StrategyCombinationCenterView.vue`：策略组合中心。
- `StrategyResearchCenterView.vue`、`StrategySelectionCenterView.vue`：策略研究与选债相关页面。
- `BacktestView.vue`、`StrategyRegressionView.vue`：历史回测/回归页面。
- `PaperLiveView.vue`、`StrategySetMonitorView.vue`、`TradeView.vue`：实时模拟、策略集监控和交易账本。
- `StrategyLoopView.vue`：策略循环/复盘相关页面。
- `ReviewKlineDialog.vue`、`KLineMultiPanel.vue` 等：K 线回放和图表组件。

风险：
- 多个页面承载相邻业务职责，需通过用户任务流和 API 使用情况确认重叠，不能仅凭菜单名称删除。
- 回测/模拟页面已有部分 K 线和交易记录跳转，但需验收买卖信号、节点判定、指标快照、成交点和策略版本是否可在同一时间轴上追溯。
- V2 先增加独立工作区路由/组件，再按迁移清单逐步切换；不覆盖现有页面。

## 2. V2 迁移分类

| 资产 | 处置 | 原因 |
|---|---|---|
| 行情数据接入、历史 K 线存储 | 保留并适配 | 是行情事实源，不应重写 |
| 指标计算函数 | 审计后复用 | 统一指标口径、预热和时间戳 |
| 选债筛选/评分算法 | 适配 | 保留业务有效逻辑，输出统一候选证据 |
| strategy_fusion 特征掩码 | 适配 | 可作为节点 evaluator 的计算来源 |
| 旧策略配置/预设 | 只读迁移 | 保留来源和参数，不能伪装为新 AST |
| strategy_repository | 演进 | 保留不可变版本思想，扩展 node/AST 引用与校验 |
| strategy_set_engine | 对照参考/逐步替换 | 作为现有执行模型参考，不直接复制为第二套 V2 |
| paper_strategy_runtime | 对照参考/提取共用逻辑 | 保留因果处理和指标适配，避免双运行时并行增长 |
| fusion_paper_engine | 适配器/迁移候选 | 逐步将执行委托给 V2 runtime |
| 旧回测与模拟 API | 兼容适配 | 迁移期间保持旧页面可用 |
| 旧前端页面 | 保留 | 新页面验收后再决定隐藏/重定向 |
| 历史数据库表和账本 | 保留 | 不破坏历史数据与审计证据 |

## 3. 静态审计结论

当前项目不是从零开始：已有领域版本、四类策略资产、组合、选债快照、因果回放、模拟订单/成交账本和复盘演化等基础。

但尚不能认定已达到用户要求的 V2：
1. 没有统一的版本化策略节点注册和 AST 表达式执行体系。
2. 组合版本、节点依赖、执行运行时之间还没有完整的一致性闭环。
3. 回测和实时模拟存在多个执行路径，必须建立同一套 runtime contract 和差异测试。
4. 自动/人工复盘尚未形成跨回测与模拟的一致证据模型。
5. 前端可见数据多，但策略逻辑、节点判定、数据快照、版本依赖和 K 线事件仍需统一追溯体验。

## 4. 阶段一剩余工作

- 在用户 Windows 工作区备份所有未提交和未跟踪文件。
- 对当前 main 和所有相关分支进行完整差异盘点，防止遗漏未合并功能。
- 在本地执行完整 pytest、frontend typecheck/build，并记录基线。
- 运行本地 FastAPI/SQLite，验证关键 API、表结构、真实策略套装和 10 只标的选债快照。
- 浏览器逐页检查策略中心、组合中心、回测、模拟交易和 K 线复盘。
- 补充模块依赖图、API/数据表/页面映射和实际测试证据。

上述工作未完成前，不迁移/删除旧代码，不发布 V2 执行能力。


## 5. 相关远程分支与 CI 基线补充

### 5.1 相关分支不是可直接整体合并的状态

以当前 main 为 base 比较相关策略/交易工作分支，发现多个分支与 main 已明显分叉：

| 分支 | 相对 main 状态 | ahead / behind | 审计处理 |
|---|---|---:|---|
| `feat/paper-trading-workbench` | diverged | 76 / 1015 | 逐文件/逐提交审计，不整体合并 |
| `feat/convertible-strength-scanner` | diverged | 29 / 1014 | 扫描器代码作为业务资产评估，择优移植 |
| `feat/trading-workbench-kline-performance-2026-11-27` | diverged | 47 / 1163 | K线/交易/策略改动逐项比对 |
| `feature/convertible-trading-rules` | diverged | 12 / 1141 | 规则引擎和测试择优适配 |
| `feature/convertible-lifecycle-risk-engine` | behind | 0 / 1141 | 当前没有领先 main 的独有提交 |

这些比较反映提交图已经分叉，不能用“分支同名模块存在”推断功能已经合并。V2 只吸收经过代码、测试和数据契约验证的业务逻辑；禁止把这些分支直接 merge 到 V2 或 main。

### 5.2 CI 基线

GitHub Actions 最近一次 main CI：
- Run：`48826642946`
- Commit：`3fe3ce22ae2df1e938219e46c9686bfcd078584e`
- 时间：2026-12-11
- Backend tests (Ubuntu)：failure
- Frontend typecheck and build (Ubuntu)：failure

因此当前 main 没有绿色 CI 基线。V2 不能将 CI 失败归因于本次文档提交；阶段一必须先取得失败 job 的具体日志，分类为既存失败、环境问题或真实回归，再建立可重复的基线。

另：GitHub main 分支当前 API 元数据报告 `protected=false`，没有启用 required status checks。后续建议在明确现有发布流程后启用分支保护，至少要求后端测试、前端 typecheck/build 和 PR review 通过。

## 6. V2 第一阶段代码审计

新增文件/入口：
- backend/README.md
- backend/strategy_v2/domain/node_registry.py
- backend/strategy_v2/domain/builtin_nodes.py
- backend/strategy_v2/domain/expressions.py
- backend/strategy_v2/api/router.py
- frontend/src/modules/strategy-v2/*
- frontend/src/modules/strategy-v2/components/ExpressionBuilder.vue
- frontend/src/views/StrategyV2WorkbenchView.vue
- tests/strategy_v2/*

现有应用组装通过 server/app.py 挂载 V2 只读 API；V1 server 与 stock_analysis 保持原位。前端通过独立 /strategy-v2 路由和菜单进入，不覆盖旧策略中心。

当前 AST evaluator 支持 AND/OR/NOT、IN/NOT_IN、EQ/NE/GT/GTE/LT/LTE/BETWEEN，并采用 TRUE/FALSE/UNKNOWN 三值逻辑。节点注册按 node_id + version 固定，参数校验为 JSON Schema 的有限子集。当前内置节点消费已计算好的 point-in-time features，并不负责 MACD/KDJ/成交量指标计算；指标计算统一服务尚未实现。

当前节点目录 API 是只读接口；策略 AST 还未持久化，也没有策略版本/套装版本仓储。因此 UI 的交互式构建器目前生成前端 AST，不可保存、回测或运行。

## 7. 本次远程工作区变更与验证边界

代码和文档已提交到 feat/strategy-v2.0，并创建 Draft PR #18：
- docs/strategy-v2/README.md
- docs/strategy-v2/00-existing-system-audit.md
- docs/strategy-v2/01-target-architecture.md
- docs/strategy-v2/02-migration-and-backup.md
- docs/strategy-v2/03-code-architecture.md
- backend/README.md
- backend/strategy_v2/*
- frontend/src/modules/strategy-v2/*
- frontend/src/views/StrategyV2WorkbenchView.vue
- frontend/src/router/index.ts
- frontend/src/App.vue
- server/app.py（只增加 V2 router 挂载）
- tests/strategy_v2/*
- scripts/backup_strategy_v1_worktree.ps1

CI 在 PR #18 当前 head 上报告后端和前端 job failure；连接器未返回 job steps/logs（logs_url 为空），故无法从当前证据判断失败根因。不得宣称通过，也不应在没有日志时归因于新增代码。下一步需取得 Actions 原始日志或在 Windows 本地执行独立测试。

未修改 main、V1 归档分支、V1 数据库 schema 或线上运行配置；未删除任何旧页面/旧代码。
