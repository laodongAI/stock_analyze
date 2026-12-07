# 第一批策略体系盘点与整合决策（main）

- 盘点基准：`main`
- 当前开发基准提交：以本文件更新所在提交为准
- 日期：2026-12-07
- 范围：GitHub `main` 静态源码与 CI；不代表用户本地 Windows 浏览器/数据库验收。

## 1. 结论

当前主干存在多套策略定义和执行路径，必须渐进统一，不能直接删除旧引擎或将它们伪装成同一运行时。

1. 研究策略目录：`strategy_lab.StrategySpec`，经 `strategy_catalog.py` 聚合展示，包含交易研究与事件研究。
2. 旧融合策略：`fusion_strategy_version`、`strategy_fusion.py`，提供多维信号配置、回测和消融分析。
3. 旧固定监控池：`paper_watchlist.py`、`paper_strategy_presets.py`、`PaperLiveView.vue`，包含候选过滤、评分、解释、快照和旧模拟工作台。
4. 新策略集体系：`strategy_set_presets.py`、`strategy_set_rules.py`、`strategy_set_engine.py`、`strategy_set_store.py`、`strategy_set_live.py`、`strategy_set_backtest.py`、`strategy_set_review.py`、`strategy_set_evolution.py`，包含六套盘面规律策略、实时/回放共用规则、模拟账本、回测、归因和演化。
5. 旧模拟执行路径：`paper_strategy_runtime.py`、`strategy_regression.py`、`fusion_live.py`、`fusion_paper_engine.py`。其中包含实时/历史共享决策、已批准策略扫描、模拟委托/持仓/成交等能力；与 rs_* 账本不是同一套账户系统。
6. 新领域模型：`strategy_domain.py`、`strategy_repository.py`、`strategy_catalog.py`，负责类型化策略版本、不可变快照、组合引用、生命周期事件、审批证据和模拟运行实例。第一批已将类型扩展为 selection/buy/sell/risk，并保留 trading 作为旧版兼容类型。

## 2. 新旧功能取舍

| 现有实现 | 决策 | 迁移原则 |
|---|---|---|
| `strategy_lab.py` / StrategySpec | 保留并适配 | 保留原始ID、研究参数、事件研究能力；后续按能力映射到新领域资产，不把事件研究伪装成交易策略 |
| `strategy_fusion.py` / fusion版本 | 保留并迁移 | 先做 legacy adapter 和规则对照；不删除原回测/模拟入口 |
| `paper_watchlist.py` / PaperLiveView | 保留能力、迁移入口 | 迁移选债规则、解释和历史快照；旧页面在新流程稳定前继续兼容 |
| 六套 `strategy_set_presets.py` | 核心保留并拆分 | 第一批提供四类资产导入适配；保留原 rs_* ID、版本、规则快照和账本 |
| `strategy_set_* `运行时、回测、复盘、演化 | 保留并逐步适配 | 不重写成熟回放/实时规则；后续让运行和报告绑定组合固定版本 |
| `paper_strategy_runtime.py` / `strategy_regression.py` | 保留为因果规则基准 | 新买卖规则必须复用或逐项对照，继续保持已完成Bar与下一可执行Bar约束 |
| `fusion_live.py` / `fusion_paper_engine.py` | 保留并适配 | 保护审批门禁、模拟委托与成交账本；不与 rs_* 账本直接混表 |
| `strategy_domain.py` / `strategy_repository.py` | 作为统一组合领域基础 | 新组合固定绑定四类不可变策略版本；旧 trading 组合读取继续兼容 |
| `StrategyCatalogView.vue` | 保留为策略资产目录 | 负责浏览、详情、来源与版本查看，不承担组合编辑流程 |
| `StrategyCombinationCenterView.vue` | 新增并作为组合定义入口 | 负责四类绑定、组合版本、生命周期、证据和模拟账户入口 |
| `StrategyLoopView.vue` / `StrategySetMonitorView.vue` | 保留 | 分别承担研究流程驾驶舱、运行监控，不与组合定义中心重复 |

### 废弃原则

第一批不删除旧引擎、旧表、旧API或旧页面。只有完成历史数据映射、规则输出对照、组合版本回测/模拟一致性验证、调用方迁移和回归验收后，才允许将旧入口标记 deprecated；经过兼容周期后再评估删除。

## 3. 第一批领域模型与数据库改造

### 3.1 四类类型

`StrategyKind` 当前包括：
- `selection`：选债与监控池规则；
- `buy`：买入信号与建仓规则；
- `sell`：止损、止盈、利润保护和退出规则；
- `risk`：单笔风险、仓位、回撤和异常保护；
- `trading`：旧版聚合交易类型兼容；
- `combination`：固定引用四类策略版本的组合。

### 3.2 组合快照

四类组合必须精确引用 `strategy_id + version`，并固定保存账户和执行参数。创建组合/新版本时在 SQLite 事务内校验四个引用存在、类型正确、版本有效；禁止使用动态 latest 指针。版本追加不可覆盖历史快照。

### 3.3 旧策略迁移

新增 `strategy_migration.py` 和 `POST /api/strategy/assets/import-legacy`，可将六套 `rs_*` 预设拆分为24项类型化资产（每套 selection/buy/sell/risk 各一项）。迁移：
- 保留原策略集及 rs_* 表，不改写原始配置；
- 记录 legacy_strategy_id、legacy_version、规则快照和规律来源；
- 迁移资产默认 research，不授予审批或模拟权限；
- 当前选债资产目标池字段默认10，同时保留原 legacy_pool_size；该字段映射尚未替代旧策略集运行时的原始池大小，后续选债引擎迁移需统一口径。

旧研究策略与融合策略尚未全部迁移为四类资产；本批不伪造其映射，后续按规则能力逐类适配。

## 4. 第一批前后端实现状态

### 已实现

- `StrategyCombinationCenterView.vue`：真实 API 页面，不再用本地数组假装持久化。
- 组合总览、四类策略固定版本选择、组合创建、追加新版本、版本切换。
- 账户资金、单债仓位、总仓位、单笔风险（不超过2%）、组合回撤参数校验。
- 组合生命周期操作入口、审计一致性展示、生命周期事件时间线。
- 证据列表、服务端风控预审；只有预审通过才登记风险审查证据。
- 创建独立模拟账户的入口；明确显示“账户创建不等于启动模拟交易引擎”。
- 后端资产创建、旧策略迁移、组合创建/追加版本、生命周期、总览、风险预审API。
- 组合引用四类版本的数据库事务校验；模拟账户与组合版本固定绑定。
- 四类策略迁移、组合创建、错类型引用、版本追加、模拟账户隔离和风控预审测试。

### 尚未完成（不得误报）

- 组合级真实回测报告生成和回测证据自动登记；
- 组合级真实模拟运行报告生成和 paper 证据自动登记；
- 因此在上述报告未产生前，组合不能通过审批；输入任意证据字符串不会通过服务端校验；
- 模拟账户目前创建为 configured 独立账户，不代表自动交易引擎已绑定或运行；
- 本地 Windows 浏览器操作、真实数据库写入、Playwright端到端、交易时段性能验收尚未执行。

## 5. 生命周期与审批安全

- 组合快照不可变；修改规则必须创建新版本。
- 生命周期事件与状态投影需保持一致。
- 四类组合进入回测验证前必须提供当前组合版本范围内的有效 backtest 证据。
- 进入模拟验证仍需有效 backtest 证据。
- 申请审批/批准必须同时具备当前版本的 backtest、paper、risk_review 三类有效证据。
- 风控预审由服务端读取组合快照及四类策略引用执行，失败报告不会登记为有效证据。
- 已批准版本不可修改；回滚只能复制历史配置生成新版本。
- 真实券商交易不在本批范围；模拟账户与真实券商执行隔离。

## 6. CI 与验收边界

- GitHub Actions 对提交 `665569a2` 的前端构建和后端全量测试通过。
- 后续增加了服务端风险预审、四类组合生命周期证据门禁、迁移API测试和版本差异界面。最新几次 Actions 运行在 Runner 分配前即结束（runner_id=0、steps为空），不是已执行测试后的代码失败；需在 GitHub Actions 恢复分配 Runner 后重新跑最新主干。
- GitHub CI 通过不等于本地 Windows 服务启动、真实数据库联调或浏览器操作验收。
- 未执行的本地验收项目必须保留为未完成，不得标记 VERIFIED。
