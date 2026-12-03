# 策略领域模型与持久化契约 v1

## 目标与边界

将“选股”“交易”“组合”和“版本”分开建模。此阶段先建立可测试的领域对象和 SQLite 仓储，不迁移既有回测/模拟执行器，不更改旧表含义。

## 核心对象

- `SelectionStrategy`：选择标的，包含 universe、filters、factors、ranking、target_count。
- `TradingStrategy`：定义 entry、exit、position、risk 与 timeframe。
- `StrategyCombination`：只引用选股策略和交易策略的精确版本，并保存 execution/account 配置。
- `StrategyVersion`：包含 kind、lifecycle、definition、parameters、parent_version、schema_version；规范化 JSON 后计算 SHA-256。
- `StrategyLifecycle`：draft → research → backtest_validated → paper_validating → pending_approval → approved；任一阶段可按规则 disabled，disabled 可回到 research。

## 持久化

新增三张表（通过 `strategy_repository.ensure_schema()` `CREATE TABLE IF NOT EXISTS` 惰性初始化）：

1. `strategy_definition`：策略身份、类型、名称和描述。
2. `strategy_definition_version`：不可覆盖的版本快照、类型、当前生命周期投影、摘要和创建时间。
3. `strategy_lifecycle_event`：生命周期变更审计，记录前后状态、操作者、原因和证据 JSON。

版本创建使用 SQLite `BEGIN IMMEDIATE`，要求新版本号严格等于当前最大版本 + 1；同一 strategy_id 不允许改变 kind。版本快照和摘要不可因生命周期变更而重写；生命周期当前状态保存在版本表投影中，历史变化追加到事件表。

## 审批约束

进入 `approved` 必须提供三类可追溯证据 ID：
- `backtest_report_id`
- `paper_report_id`
- `risk_review_id`

仓储只校验证据字段存在并记录，不替代报告真实性验证、审批角色鉴权或生产交易授权。API 层尚未开放审批操作。

## 旧数据兼容

- 旧 `strategy_lab.STRATEGIES` / `StrategySpec` 保持原样。
- 旧 `fusion_strategy_version` 表、写入函数和运行路径保持原样。
- `version_from_legacy_fusion()` 仅提供只读领域适配，不自动复制旧记录、不自动审批。
- 当前新仓储不把旧策略伪装成已迁移数据。后续迁移必须显式记录来源、原始 ID/version 和校验摘要。

## 当前未覆盖

- HTTP 写入/读取 API 与用户/角色鉴权；
- 验证报告 ID 的真实存在性与报告状态校验；
- 组合引用完整性和独立模拟账户绑定；
- 回测与模拟交易执行器统一；
- 历史融合策略自动迁移。

## 验收

运行：
```bash
pytest -q tests/test_strategy_domain.py tests/test_strategy_repository.py tests/test_strategy_catalog.py
```

并以 GitHub Actions 全量后端测试、前端 typecheck/build 结果作为 CI 证据。不能以本地单测替代 Windows 服务与浏览器端到端验收。


## 组合版本的精确引用约束

组合策略版本不能只保存选股/交易策略的名称或“最新版本”指针。仓储层的
`create_combination_version()` 要求组合分别固定 `selection_strategy_id +
selection_version` 和 `trading_strategy_id + trading_version`，并在创建组合版本的
同一 SQLite 写事务中检查：

- 被引用的策略版本必须真实存在；
- 选股引用的版本类型必须为 `selection`；
- 交易引用的版本类型必须为 `trading`；
- 版本号必须是正整数，不能用“最新版本”动态解析；
- 任一引用无效时，组合定义、版本和生命周期事件均不落库。

因此后续即使选股或交易策略追加新版本，既有组合仍绑定原版本，不会静默漂移。
当前接口仍只开放读取；组合写入由领域仓储内部契约承载，尚未开放给前端或自动交易运行时。
