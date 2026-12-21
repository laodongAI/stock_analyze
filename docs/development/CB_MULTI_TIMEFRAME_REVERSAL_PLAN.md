# 可转债多周期反转策略开发跟踪

> 目标：将“15m 下跌背景 + 5m 先行反转 + 15m 确认/持有 + 30m/60m 趋势过滤 + 量能与支撑阻力验证”落入 V2 的 selection/buy/sell/risk 四类策略体系。
>
> 约束：所有变更只提交到 `main`；策略定义只通过 `strategy_data/v2/strategies.json` 和专用 importer 进入 V2 数据库；不直接编辑数据库；不连接实盘；不触发 Actions/CI/构建/测试工作流。

## 当前阶段状态

| ID | 状态 | 任务 | 实施范围 / 验收条件 |
|---|---|---|---|
| MTR-001 | 已提交，待本地验收 | 为多周期装配器增加 60m 支持 | `multi_timeframe_features.py` 支持 5m/15m/30m/60m/1d；未来 Bar、未完成 Bar、as_of 不一致仍必须阻断。 |
| MTR-002 | 已提交，待本地验收 | 为 60m Provider 增加独立快照和默认新鲜度窗口 | `native_market_feature_provider.py` 对 60m 单独请求、计算指标；默认最大年龄 75 分钟；自定义 max_age 可局部覆盖而不丢失其他周期默认值。 |
| MTR-003 | 已提交，待本地验收 | 建立周期限定 FeatureSpec | `feature_specs.py` 新增显式 `*_5m`/`*_15m`/`*_30m`/`*_60m` 合同，周期写入 input_timeframes，语义版本为 `v2-mtf-indicators-1`。 |
| MTR-004 | 已提交，待本地验收 | 建立周期限定特征别名 | `native_feature_catalog.py` 增加周期别名，分别映射到各自周期的 IndicatorSnapshot，不允许把 5m 值复用为 15m/30m/60m 值。 |
| MTR-005 | 已提交，待本地验收 | 静态校验记录周期依赖 | `type_checker.py` 将周期限定特征的 timeframe 写入 ValidationReport.required_timeframes；前一根 Bar 特征以 series_offset=-1 绑定同周期指标。 |
| MTR-006 | 已提交，待本地验收 | 增加多周期契约测试 | 新增 `tests/strategy_v2/test_multitimeframe_reversal_contract.py`，覆盖 60m 装配、独立 Provider 快照、别名、周期依赖和前一根 Bar 绑定。尚未运行测试。 |

## 后续开发顺序

| ID | 状态 | 任务 | 设计要求 / 验收条件 |
|---|---|---|---|
| MTR-007 | 已提交，待本地验收 | 同时段量能特征 | 已增加 `volume_ratio_same_slot_{tf}`；按 Asia/Shanghai 的 HH:MM 槽位，只比较此前最多 10 个交易日的同槽已完成 Bar，至少 3 个样本，使用中位数；要求可信来源、单位=手、per_bar 和周期匹配；不可信或样本不足返回 UNKNOWN，不回退普通滚动均量。代码：`native_market_feature_provider.py`、`feature_specs.py`、`native_feature_catalog.py`、`type_checker.py`。 |
| MTR-008 | 部分完成，待本地验收 | 支撑/阻力与成交密集区 | 已保留 3 左 + 2 右已完成 Bar 的 swing 高低点确认；新增最多 120 根已完成 OHLCV Bar 的 HLC3 典型价成交量代理分布，输出 POC、70% value area、上下高量节点、量能支撑/阻力及距离。**这是 Bar 级代理，不是逐笔成交量分布**；仅接受可信 per-bar 手数来源，缺失时 UNKNOWN。后续仍需真实逐笔/分价成交数据、参数稳健性与更多边界测试。 |
| MTR-009 | 部分完成 | 多周期特征组装进入策略决策上下文 | 已新增 `build_strategy_suite_feature_view()`，并接入 `V1BacktestContextBuilder`：BacktestRunService 从冻结套装依赖提取四类表达式，历史 Context Builder 以 5m 主 Bar 组装 5m/15m/30m/60m 特征并合并逐特征质量/来源元数据。时间门禁按交易时间扣除午休，以债券主 5m Bar 为锚。**仍未接入实时 Paper Context Builder，也未完成全市场 candidate_universe 快照**；历史构建目前逐 Bar 计算，尚需性能缓存/增量优化。 |
| MTR-010 | 部分完成 | 5m/15m 反转状态机 | 新增 `application/multi_timeframe_reversal.py`，阶段包括 15m 下跌背景、5m 候选/早期反转、15m 确认、趋势持有、回踩加仓与顶部退出；已接入 `native_decision_pipeline.py`。仍需把状态快照和成交推进持久化接入 Paper/Backtest 账本，完成恢复与并发验收。 |
| MTR-011 | 部分完成 | MACD 语义与分级买入 | DIF/DEA 金叉死叉、HIST 正负和变化方向独立处理。5m 先行信号可先开 10% 试探仓；15m HIST 转正且 DIF>DEA 后目标仓位可升至 20%；已完成 5m 支撑回踩且动能恢复后才允许第三档，最高 30%，与单债 30% 风控上限一致。30m/60m 趋势评级控制仓位上限；双周期逆风只允许试探仓，不允许确认加仓。成交阶段只允许由 `apply_reversal_fill()` 在实际成交后推进。 |
| MTR-012 | 部分完成 | 卖出与保护利润 | 已实现优先级：账户硬风险退出 > 支撑结构失守 > 15m 反转失败 > 5m 死叉分批退出 > 动能缩短预警 > 阻力位盈利减仓。5m 首次死叉默认减半，执行层按 REDUCE.exit_ratio 计算 10 张整数倍数量；first_exit_filled 持久化和部分成交恢复仍待完成。仍需将减仓比例、成交数量和 FIFO lot 变更接入真实账本回执；风险硬退出增加缺失行情特征旁路。 |
| MTR-013 | 部分完成 | 选债评分与 Top-N | 已把 10 个反转因子接入既有百分位评分：15m 超跌、5m 动能、同槽量比、摆动支撑接近度、上方空间、盈亏比、成交量代理支撑接近度、成交量代理阻力空间、支撑反复测试强度、上方阻力拥挤惩罚；Top-10、流动性/债券生命周期硬过滤保留。新增 required_factor_evidence，关键因子缺失直接排除，不得按 0 分排名。仍需把全市场候选行情 Provider 稳定产出 `reversal_features` 并绑定同一 market_snapshot_id；当前正股联动只作为必需硬过滤，尚未纳入正股趋势/相对强弱评分因子。 |
| MTR-014 | 部分完成 | 风控策略衔接 | 四类策略文件中已定义单笔亏损 2%、单债 30%、总敞口 80%、参与率 5%、日亏损 3% 的初始策略级约束，并复用现有 `risk_policy`。账户风控 `stop_triggered` 可在市场特征缺失时强制退出；Paper/Backtest 已补齐单笔浮亏、日内亏损、单债/组合敞口和参与率证据，硬亏损达到冻结风险合同上限时可绕过策略 parity/行情特征门禁执行退出。阈值仍是研究初始值，须结合账户约束、回测与风险审批校准。 |
| MTR-015 | 部分完成 | 四类策略数据文件 | 已在 `strategy_data/v2/strategies.json` 写入 selection/buy/sell/risk 四个策略定义，包含 FeatureSpec 依赖、原生契约、阈值、状态机、仓位档位、退出优先级和风险边界。距离类阈值按 FeatureSpec 的小数比例单位配置（0.01=1%），风险收益比和量比保持无量纲。所有版本均显式 `native_evaluator_ready=false`、parity=`not_proven`、execution_gate=`blocked`；不能直接投入执行。 |
| MTR-016 | 待本地执行 | 导入前审查 | 尚未运行 dry-run。需在用户本机使用真实 `data_cache/strategy_v2.db`，先检查 importer 的只读计划、文件 SHA256、FeatureSpec/Node 合同清单、版本追加和重复导入回执；通过后再单独批准正式导入。 |
| MTR-017 | 待开发/待数据 | 历史回测与验收 | 多周期 Provider 已接入历史 Context Builder，但同一 market_snapshot_id 的全市场 candidate_universe 尚未生成，实时 Paper Context Builder 也未接入；因此尚不能完成可执行历史回测。待补候选池和性能优化后，对比单周期基线、5m先行、15m确认、30m/60m过滤、量能/成交密集区过滤和提前退出，统计胜率、盈亏比、回撤、MFE/MAE、持有时间、费用滑点及市场环境分组。V1/V2 parity 未证明前 execution_ready 必须为 false。 |
| MTR-018 | 待用户本地验收 | 本地验收与发布门禁 | 本轮未运行 pytest、构建、GitHub Actions 或数据库导入。需用户本机执行定向测试、完整后端/前端回归和 dry-run；测试结果回传后再修复。策略导入、回测和 parity 全部通过前不接模拟盘/实盘。 |

## 本轮实现细节（2026-12-21）

### 状态机与仓位

- S0 `DOWNTREND_15M`：15m HIST<0，进入观察。
- S1 `BOTTOM_CANDIDATE_5M`：5m HIST 改善但尚未完成 DIF/DEA 金叉，不允许开仓。
- S2 `EARLY_REVERSAL`：5m 已完成 Bar 金叉、HIST 改善，同时同槽量比≥1.15、摆动支撑/成交量代理支撑距离≤1.5%、上方空间≥1.0%、盈亏比≥1.5；目标 10% 试探仓。
- S3 `CONFIRMED_15M`：15m HIST 转正且改善、DIF>DEA；目标仓位 20%。
- S4 `TREND_HOLD`：等待 5m 回踩支撑并收回、HIST 再改善且 DIF>DEA；才允许第三档加仓，目标最高 30%。
- S5 `TOP_WARNING/EXIT`：5m HIST 缩短先预警；5m 死叉先减半，减仓成交后再次触发则退出余仓。

30m/60m 不要求先翻红。两个周期都呈空头时只允许 10% 试探仓，禁止确认加仓；一个周期逆风时限制加仓评级；任何环境均受单债 30% 硬上限约束。所有仓位均为账户权益敞口比例。BacktestRunner 已支持已有持仓的追加仓位，并按剩余止损预算、单债额度、组合额度、现金和参与率限制最大可买数量；UnifiedExecutionEngine 按 requested_add_exposure_pct 对风险预算数量缩放，并按 REDUCE.exit_ratio 计算部分卖出数量。单债敞口上限为 30%，三档目标统一调整为 10%/20%/30%，避免与风控上限冲突。当前阶段由真实账本敞口推导 filled_stage，完整的持久化 first_exit_filled/订单成交状态仍待接入，不能标记为完全验收。

### 选债因子与成交密集区

选债使用横截面百分位排名，权重：15m 超跌 10%、5m 动能 18%、同槽量比 15%、摆动支撑接近度 10%、摆动阻力空间 10%、摆动盈亏比 15%、成交量代理支撑接近度 8%、成交量代理阻力空间 9%、支撑触碰强度 3%、阻力触碰惩罚 2%。关键因子缺失直接排除候选，不以 0 分代替未知。

成交量分布当前采用最多 120 根已完成 Bar 的 HLC3 典型价分箱，把每根 Bar 的成交量归属到典型价附近，计算 POC 与 70% value area。它不能冒充逐笔成交量分布；后续接入逐笔成交或更细粒度成交数据后，必须提升特征实现版本并重新回放。

### 卖出与安全

退出优先级固定为：账户硬风险退出、支撑结构失守、15m 反转失败、5m 顶部死叉、动能缩短预警、阻力位盈利减仓。策略缺失数据阻断新增仓位；账户风控明确触发 `stop_triggered` 时，运行时允许在行情特征缺失时执行风险退出。任何部分退出都必须以真实成交数量更新持仓和 FIFO 成本，不得在发出减仓信号时直接改写仓位状态。

### 历史回测接入进度与限制

- `BacktestRunService` 从冻结的 suite snapshot `dependencies[kind].expression` 提取四类表达式；只有策略声明需要 60m 时才启用多周期构建，旧策略回测路径不变。
- `V1BacktestContextBuilder` 以 `V1SQLiteMarketDataAdapter` 作为只读行情源，通过 `NativeMarketFeatureProvider` 计算四个周期的 OHLCV、指标、同槽量比、摆动结构和 Bar 级成交量代理，再合并到同一个 DecisionContext。
- 当前尚未为 native selection 构建同一 `market_snapshot_id` 的全市场候选池；正股联动只有 hard filter，没有正股趋势/相对强弱因子。没有 candidate_universe 时，DecisionRuntime 会阻断新开仓/加仓，这是正确的 fail-closed 行为。
- 当前 MTF Provider 在每个历史 Bar 上重复读取/计算多个周期，尚未完成高周期快照缓存、批量读取和性能压测；在优化前不应直接对超长历史窗口宣称可用。
- 实时 Paper Context Builder 还没有使用同一套表达式驱动的 MTF feature builder，因此目前不能接 Paper 自动执行。

### 导入和执行门禁

四类 JSON 已创建，但四类 native contract 的 parity 均为 `not_proven`，执行门禁为 `blocked`。当前没有连接 V2 数据库，没有 dry-run、正式导入、历史回测、pytest、前端构建或 CI 执行记录。文件通过代码阅读/静态设计并不等于导入器实际校验成功。

## 关键语义约定

1. 周期键采用 `{feature}_{timeframe}`，例如 `macd_hist_5m`、`macd_hist_15m`、`macd_hist_30m`、`macd_hist_60m`；前一根已完成 Bar 使用 `prev_{feature}_{timeframe}`。
2. MACD HIST 正负区间、HIST 变长/缩短、DIF/DEA 金叉死叉和零轴位置是不同条件，不能混用。
3. 普通滚动 `volume_ratio` 不等于同一交易时刻量比；同槽量比必须单独定义。
4. 所有正式决策使用已完成 Bar；形成中的 Bar 只能输出非执行预警。
5. 缺失、陈旧、未预热、来源/单位不可信、跨周期 as_of 不一致，均不能被当成 0 或自动填充。
6. 策略配置导入成功不等于策略已具备可执行性，更不代表策略盈利；回测、同输入 parity 和执行门禁是独立验收项。

## 后续未完成工作拆解（2026-12-21 晚间续作）

本节是执行清单，不代表以下任务已经验收。P0 必须形成同一时点的实时决策闭环；P1 必须在 P0 的数据契约稳定后再进行性能和历史验证。

### P0：全市场候选池、正股联动和统一快照

**当前状态：未完成，设计门禁已明确。**

1. 新增只读 V1MarketUniverseSnapshotProvider（建议放在 backend/strategy_v2/infrastructure/），不得让 Application 层直接查询 SQLite。
2. Universe 输入必须包含：债券代码/名称、正股代码/名称、上市/退市/强赎/停牌状态、剩余规模、成交额/流动性、行业、数据来源、来源修订号和观测时间。每个字段都要有字段级质量证据。
3. 当前 V1 universe 是可变的最新清单，universe_snapshot 只有日期和数量，不包含历史成分明细；不能将它伪装成历史 point-in-time universe。实时模式可使用同一 as_of 下已验证的当前快照；历史回测必须先有可重放的历史成分快照，否则明确阻断，不允许用今天的债券池回填过去。
4. 新增应用层 CandidateUniverseSnapshotBuilder：输入 market_snapshot_id、as_of、债券 Universe、债券/正股多周期快照、行业/指数上下文；输出完整候选集及快照摘要。候选记录至少包含 symbol、stock_code、amount、history_days、生命周期状态、stock_linkage、reversal_features、factor_values、逐字段 provenance/validity/freshness/warmup。
5. 正股联动从硬过滤升级为明确因子：正股 5m/15m 趋势方向、短周期收益/相对强弱、MACD 动能、债券与正股同向性/背离；债券与正股映射必须是 as-of 有效映射。缺映射或行情不可信为 UNKNOWN 并排除候选，不能按 0 分。
6. 全市场候选统一使用同一个 market_snapshot_id，并保存 universe revision、行情源 revision、映射 revision、特征版本、as_of、候选数、排除原因统计和内容哈希。候选池排序后 Top-10 必须可重放。
7. DecisionRuntime 已有 candidate_universe_snapshot_id == market_snapshot_id 门禁，必须继续保留；不允许以“只有当前债券的单条特征”冒充全市场候选池。

验收：同一输入重复构建哈希一致；缺字段/过期/跨时点/正股映射冲突全部产生明确排除原因；历史 universe 缺档时回测 blocked；Top-10 可复现；所有候选共享唯一 market snapshot。

### P0：Paper 5m/15m/30m/60m Context Builder

**当前状态：未完成。** V1BacktestContextBuilder 已能为历史 5m 主 Bar 组装 MTF 特征，但 Paper 实时入口尚未接入；不得将 Backtest Builder 直接当作 Paper Builder 使用。

1. 新增 V1PaperContextBuilder（Infrastructure），复用只读 V1SQLiteMarketDataAdapter、NativeMarketFeatureProvider 和 build_strategy_suite_feature_view，但显式接收实时 as_of、已完成 5m 决策 Bar、冻结四类策略表达式、市场快照 ID 和数据源证据。
2. 一次构建同时读取债券、正股、指数的 5m/15m/30m/60m（以及策略合同声明的日线）数据；周期必须各自独立计算 EMA/MACD、预热和质量，不得将 5m 指标复制到其他周期。
3. 对齐规则：5m 已完成 Bar 是主决策锚；15m/30m/60m 只允许使用不晚于主 Bar 的最近已完成 Bar；所有快照 as_of 一致；校验最大市场年龄、交易时段/午休、未来 Bar、源修订号、价格复权口径、成交量单位。
4. Context 的 features.__meta__ 必须提供 market_snapshot_id、as_of、主 Bar 时间、各周期/各资产 source revision、逐特征 provenance/validity/freshness/warmup、closed_bar 和候选池 snapshot ID。
5. Context Builder 只负责只读行情和特征，不读取账户余额、不计算交易仓位、不提交订单；账户和 FIFO 证据仍由 UnifiedExecutionEngine.prepare_account_context 从 Paper Ledger 装配。
6. 已有持仓风险退出可在必要行情特征缺失时走风险专用路径；缺失 MTF 特征不得授权新开仓或加仓。

验收：与历史 Builder 使用同一 FeatureSpec/特征实现版本；固定 as_of 重复构建一致；未来/未完成/陈旧/跨周期错位均阻断；Paper 每个已完成 5m Bar 只评估一次；无未完成 Bar 执行。

### P0：Paper 分批成交状态、恢复和并发

**当前状态：部分实现。** 2026-12-21 新增 paper_orders.decision_reason_code（兼容旧库迁移）并在订单提交时保存策略决策原因；新增 SQLitePaperAccountRepository.get_reversal_fill_state()，从不可变 paper_fills + paper_orders 重建 first_exit_filled，并与 paper_positions 数量核对。UnifiedExecutionEngine.prepare_account_context() 将恢复状态传入风险/决策上下文。对于旧订单缺少决策原因、成交账本与持仓不一致、数据库不可读等情况，返回 UNKNOWN；5m 顶部退出状态未知时阻断该分批退出，避免重复执行第一次减仓。新增测试覆盖部分成交后重启恢复和清仓重置，尚未运行。

后续仍需：
1. 将 requested_stage、decision_reason_code、冻结 suite/snapshot hash、信号 Bar、订单幂等键与成交关联作为订单审计证据；禁止仅凭“订单已提交”推进阶段。
2. 阶段推进必须以真实成交数量为依据。部分成交不得将 10%/20%/30% 阶段直接跳满；加仓阶段需同时检查实际敞口和该阶段剩余目标。
3. 当前 first_exit_filled 是从不可变成交账本派生的恢复状态，不是独立可编辑状态表；继续以成交账本作为唯一事实源。若后续引入状态快照，必须可从 fills 重建并通过 revision/CAS 或同一事务保证并发安全。
4. 核对并发 Bar Worker：同账户/同债券相同 Bar 只能有一个决策/推进者；成交记录、FIFO lot、订单剩余量、冻结资金/持仓更新必须保持同一事务边界和幂等性。
5. 对“成交已提交、订单 Bar 进度未提交”“成交回执重复”“进程在部分成交后重启”“两 Worker 同时推进同一 Bar”“撤单与成交竞态”逐项做故障注入。
6. get_reversal_fill_state 必须继续核对重建数量与当前持仓；历史旧订单的卖出原因不明时保持 UNKNOWN，不能猜测为首次顶部减仓。

验收：重启前后状态相同；相同成交重复提交不重复记账；并发推进不重复成交；FIFO 与持仓、现金、冻结量核对一致；未知状态不允许重复顶部减仓，但硬风险退出仍可用。

### P1：历史 MTF 计算性能

**当前状态：未完成。**

- 当前 V1BacktestContextBuilder 在每根 5m Bar 上调用 Provider，反复读取 5m/15m/30m/60m 历史。先建立性能基线和 SQL 读取计数，再优化。
- 首选按回测窗口批量读取每个资产/周期的 OHLCV，一次加载后在内存中按 as_of 游标增量推进指标状态；高周期只在其 Bar 完成时更新一次。
- 缓存键必须包含数据库/数据源 revision、asset、symbol、timeframe、price_basis、FeatureSpec/indicator semantic version 和历史窗口边界；缓存不得跨不同 as_of 泄漏未来 Bar。
- 增量 MACD/EMA 必须与当前完整历史计算逐 Bar 对照，warmup 起点、午休聚合、跨交易日和缺失 Bar 规则保持一致。
- 不允许用全窗口预计算的未来高周期值回填较早的 5m 决策时点。

验收：相同历史输入下逐 Bar 特征值和 provenance 与基线一致；数据库读取次数显著下降；内存有上限；缓存失效和源修订号变化能正确重建。

### P1：真实数据库策略文件 dry-run

**当前状态：待用户本机执行。** 助手不连接用户本地 SQLite，也不执行 dry-run 或正式导入。

本地命令（仅 dry-run）：
```powershell
python scripts/import_strategy_data.py --file strategy_data/v2/strategies.json --v2-db data_cache/strategy_v2.db --dry-run
```

需要保存完整日志和摘要，核对文件 SHA256、四类策略数量、FeatureSpec/Node 合同、版本追加/重复导入计划、别名、unsupported 项、parity 和 execution gate。dry-run 成功也不代表可执行；在 native evaluator/parity/execution gate 仍 blocked 时不得正式导入生产版本或启动 Paper。

### P1：历史回测、费用滑点、MFE/MAE 和 V1/V2 同输入 parity

**当前状态：未完成，依赖 P0 候选池和历史 universe。**

1. 先建立可重放的历史 universe 和同一 market_snapshot_id 的完整候选池，再执行多标的回测；缺少历史成分快照时必须 blocked。
2. 同一输入数据、同一 as_of、同一正股映射、同一策略冻结版本分别进入 V1/V2；保存输入哈希和逐 Bar 决策 trace。
3. 对照基线：原策略、5m 先行反转、15m 确认、30m/60m 过滤、同槽量比、摆动支撑阻力、Bar 级成交量代理、提前顶部退出；逐项 ablation，避免无法解释的多条件叠加。
4. 统一使用下一根已完成可执行 Bar 成交模型，纳入手续费、滑点、涨跌停/停牌、参与率、最小 10 张手数、部分成交、撤单/过期和 FIFO lot。
5. 报告：交易数、胜率、平均盈亏、盈亏比、期望值、最大回撤、净值曲线、MFE/MAE、持有时间、费用/滑点占比、分市场环境/流动性/正股联动状态的表现，以及未成交/被阻断订单统计。
6. V1/V2 parity 不只比较最终收益，必须比较候选 Top-N、信号方向、触发原因、目标仓位、订单、成交数量/价格、FIFO lot 分配、退出原因和风险门禁；差异逐项归因。
7. 所有统计必须使用样本外时间段和冻结版本；参数搜索需控制多重试验和过拟合风险。

验收：回测数据完整性通过、无未来数据、费用滑点已计、账本对账通过、同输入 parity 差异可解释并达到审批门槛；否则 execution_ready 继续为 false。

### 本轮续作增量（2026-12-21）

- Paper 分批退出恢复：订单新增 decision_reason_code，旧 SQLite 表通过初始化迁移增加该列；订单提交幂等校验同时核对决策原因。新增 get_reversal_fill_state()，仅从不可变成交记录重建第一次顶部减仓状态，并与当前 paper_positions 数量对账。旧订单缺失原因且仍有残余持仓、账本数量不一致时返回 UNKNOWN；5m 顶部退出遇到 UNKNOWN 明确阻断。该方案不引入第二份可变状态源，重启后从 fills 重建。
- Paper MTF Context Builder：新增 V1PaperContextBuilder，要求明确传入已完成 5m Bar、冻结四类策略表达式和快照身份；复用与历史回测相同的 V1BacktestContextBuilder/NativeMarketFeatureProvider 特征路径，强制恰好构建指定时点的一根 Bar，并把 execution_mode 设置为 paper。
- 当前 Paper Builder 明确不附带 candidate_universe，provenance 标记 candidate_universe_status=not_attached_fail_closed、entry_authorized=false。因此它只补齐单债 Paper MTF 上下文的入口，不代表全市场候选池已完成；新开仓/加仓仍应被现有 market_snapshot/candidate_universe 门禁阻断。
- 新增测试覆盖 Paper MTF Builder 的单 Bar/as_of/模式切换，以及 Paper 首次顶部减仓部分成交后重启恢复、清仓后状态重置。测试文件已提交但没有运行。
- 仍未完成：真实全市场 Universe Provider/统一 market_snapshot 持久化/正股联动评分；Paper Builder 的生产装配和候选池注入；多 Worker 同 Bar 并发故障注入；历史 MTF 批量/增量缓存；用户本机数据库 dry-run；完整多标的历史回测与 V1/V2 parity。


## 2026-12-21 后续执行记录：P0 Universe / Candidate Snapshot

### 已提交的实现

1. SQLiteV1UniverseRepository.upsert_universe() 现在在更新可变当前 universe 的同一事务内，追加 universe_snapshot_history 和 universe_member_snapshot 两张表。每日第一次成功同步形成不可变成员清单、捕获时间、schema version、成员数、内容哈希和 snapshot ID；同一天后续同步只更新当前清单，不覆盖已经捕获的历史快照。
2. 新增 load_snapshot_as_of()：只返回不晚于查询日期的最近一份已观测成员快照，并在读取时核对成员数和内容哈希。没有历史记录返回 None，不会回退到当前 universe。新机制只从部署后开始积累，不能恢复部署前历史成分。
3. UniverseRepository Port 和 BondUniverseQueryService.snapshot_as_of() 已暴露该读取能力。
4. 新增 CandidateUniverseSnapshotBuilder：要求一个明确的 universe snapshot、market_snapshot_id、as_of、冻结选债评分合同、MTF特征加载器和 point-in-time 元数据解析器；统一验证 bond/stock/index 的 5m/15m/30m/60m 完成Bar、时间对齐、字段质量、正股映射、债券生命周期、流动性/规模/评级/强赎等硬过滤证据。
5. 正股联动目前是债券/正股 5m、15m MACD柱方向一致性评分，并明确标记它不是收益相关系数。后续应增加收益率/相对强弱、趋势和行业联动，但不能把此简化代理描述成完整正股相关性模型。
6. 候选排序复用 rank_candidates() 的冻结合同百分位和权重规则，而不是对不同量纲的原始因子简单求和；输出 Top-N、排除原因、字段级来源/质量、统一 market_snapshot_id 和内容哈希。
7. 即使候选构建成功，也只有 native_evaluator_ready=true、parity=proven、execution_gate=approved 时才可能标记 entry_authorized。当前策略 JSON 的执行门禁仍为 blocked，因此真实策略不能开仓。

### 本阶段明确缺口

- universe_snapshot_history 只记录当前每日同步结果，从此之后可积累历史成员；没有历史成分明细的旧日期仍然不可回测。
- 当前 universe 记录只有债券/正股代码、名称、行业和转股价，尚无完整 point-in-time amount、5日均额、剩余规模、溢价率、评级、强赎状态、ST/停牌/退市风险、到期月份等全部硬过滤字段。Candidate builder 通过必填 metadata_resolver 注入这些证据；缺失即排除，不能拿当前档案或当前行情回填。
- 新增 V1AlignedCandidateFeatureLoader，可用只读 V1 MarketDataAdapter + NativeMarketFeatureProvider 为债券、正股、指数计算并对齐四周期特征；尚未装配真实历史元数据解析器和全市场批量任务。
- 目前候选构建按债券逐个调用 Provider，尚未实现全市场批量读取/缓存；性能优化仍是 P1。
- 以上代码及新增测试均已提交，但未运行测试、构建或 Actions。

### 新增验收覆盖（待本机执行）

- Universe 每日成员快照写入、同日不可变、as-of 不使用未来快照、哈希/成员数完整性。
- Candidate Top-N 对同一输入确定性、市场快照绑定、缺少正股映射/元数据时排除、未来 Universe 快照拒绝。
- Candidate entry_authorized 需要显式执行门禁审批；当前策略门禁 blocked 时保持 false。


## 2026-12-21 后续执行记录：Paper 入口装配

1. 新增 V1AlignedCandidateFeatureLoader：使用只读 V1SQLiteMarketDataAdapter + NativeMarketFeatureProvider，为单只债券、其正股和指定指数分别计算并严格对齐 5m/15m/30m/60m；各周期保留各自 source revision、bar timestamp、validity/freshness/warmup。该 Loader 还不是全市场批量缓存实现。
2. 新增 PaperDecisionService：统一要求已完成 5m Bar、冻结策略快照和市场快照 ID；先由 V1PaperContextBuilder 构建 MTF Context，再将同一 market_snapshot_id 的、entry_authorized=true 的 Candidate Snapshot 注入 RealtimePaperAdapter。缺少候选池、候选池市场快照不一致、as_of 不一致或 entry_authorized=false 时不附加候选，保持新开仓 fail-closed；已有持仓风险路径仍可评估。
3. 在 backend/app/strategy_v2_composition.py 增加 candidate_universe_snapshot_builder、v1_paper_context_builder、realtime_paper_adapter、paper_decision_service 工厂，依赖装配集中在 Composition Root。
4. 新增 PaperDecisionService 测试，覆盖候选快照错配时阻断注入，以及同一快照且明确批准时绑定候选池。测试尚未执行。
5. 这建立了可调用的 Application/Composition Root 入口，但目前仓库尚无一个实际调度 V2 RealtimePaperAdapter 的 Paper Worker/HTTP 执行入口接入该服务；因此不能声称已完成生产实时 Worker 接入。下一步应新增专用 V2 Paper Worker 或把该服务接入明确的现有 Paper Worker，带租约/心跳/每账户每标的每 Bar 唯一执行锁，并将同 Bar 决策结果持久化。

## 后续工作状态校正

- P0 Universe 成分历史：从新代码部署后的首次 UniverseSync 起，按日记录不可变成分快照；历史更早日期没有成员档案，仍不可回测。
- P0 Candidate Builder：纯 Application 构建器和 V1 多周期特征 Loader 已有；缺少完整历史元数据 Resolver（尤其剩余规模、5日均额、ST/退市风险、强赎/停牌等字段的 point-in-time 来源），所以真实候选可能被大量 fail-closed 排除；没有资格标记生产可用。
- P0 Paper Context：Context Builder、PaperDecisionService 和 Composition Root 已提交；实际 Worker 接入和多 Worker 竞争保护仍未完成。
- P0 Paper 成交状态：first_exit_filled 的成交账本派生恢复已完成代码实现；分批建仓目标/阶段的真实成交推进、并发唯一性、撤单成交竞态和故障注入未完成。
- P1 历史 MTF 缓存/增量：未开始。先确保 market_snapshot_id 包含可靠数据源 revision，再做缓存，不能以可能陈旧的 as_of 缓存掩盖行情修订。
- P1 dry-run、历史回测、费用滑点、MFE/MAE、V1/V2 parity：均未执行/未验收。当前策略 execution_gate 仍 blocked。


### Universe/Paper 本轮后续校正（2026-12-21）

- Universe 快照表结构已移入 V1 数据库统一 schema bootstrap（v1_database.py），不再由 Repository 运行时自行建表；新表包含每日 header、成员明细、内容哈希和按债券/日期查询索引。
- UniverseSyncService 的采集时间改为 Asia/Shanghai 带时区时间戳。CandidateUniverseSnapshotBuilder 现在要求 Universe 快照日期必须与决策 Bar 的交易所日期完全一致，且 captured_at 必须有时区并不晚于 as_of；不能拿前一天的快照自动延用，也不能使用决策时点之后才采集的成分。
- Repository 读取快照时校验 member_count 和 content_sha256；数据库尚未初始化新快照表时返回 None，不回退当前 universe。
- Candidate snapshot 输出保留完整 ranked_candidates 和 Top-N candidates，使用冻结 rank_candidates 百分位规则；entry_authorized 额外要求 native evaluator、V1/V2 parity 和 execution gate 显式批准。策略当前仍 blocked。
- PaperDecisionService 已在 Composition Root 装配为可调用服务，但尚未接入长期运行的 V2 Paper Worker；此项仍列为 P0 未完成。
- 最新提交（本轮检查时 main HEAD）：4cc6ee332160f4d2a709e9caafdec878576a13da。所有本轮提交均带 [skip ci]；没有运行 Actions、pytest、构建、dry-run 或导入。


## 2026-12-21 续作：Point-in-time 元数据来源审计与 fail-closed 接入

### 本轮代码提交

- 新增 `backend/strategy_v2/infrastructure/v1_point_in_time_metadata.py`，通过 V1 SQLite 只读连接读取 `bond_profile_history`、`bond_profile_event_history` 和 `market_tick`，所有查询限定在决策时点 `as_of` 之前。
- 档案评级、上市/到期/退市日期仅来自当时已观测的 `bond_profile_history` 版本；强赎/赎回公告仅来自当时已观测的事件记录；当前成交额与五个交易日成交额均从 `market_tick.amount` 的逐日最后观测计算，不用 OHLCV 推算金额。
- 新增 Composition Root 工厂 `point_in_time_bond_metadata_resolver()`，可传入 `candidate_universe_snapshot_builder(...)`。
- Candidate Builder 现在在构建入选列表前始终执行 `evaluate_hard_filters`；即使策略合同没有启用可配置 hard-filter 节点，默认硬过滤仍 fail-closed。缺少字段会被排除，并保留逐字段 metadata provenance 与不可用原因。
- 未将发行规模冒充剩余规模；未将没有公告记录解释为“没有强赎”；未将未知 ST、退市风险、停牌或转股溢价标记为 False。

### 硬过滤字段来源/时间有效性矩阵

| 字段 | 当前来源 | 时间规则 | 当前状态 |
|---|---|---|---|
| `is_redeem_announced` | `bond_profile_event_history` 的 call/redemption 公告日期 | 事件 observed_at 不晚于 as_of，公告日不晚于交易日 | 有对应事件观测时可判断；没有 call/redemption 覆盖时 UNKNOWN |
| `redeem_days_remaining` | 同一事件表的 last_trade/effective/redemption date | 只使用 as_of 前已观测且日期不早于决策日的公告 | 有明确日期才可用；否则 UNKNOWN |
| `avg_amount_5d` | `market_tick.amount`，每交易日最后一条观测 | 必须恰好有五个不同交易日，所有记录 ts 不晚于 as_of | 可计算；不足五日即缺失 |
| `remaining_size` | 当前 V1 没有可信历史剩余规模来源 | 不允许使用当前规模或 issue_scale 回填 | UNKNOWN，阻断 |
| `price` | 已完成 5m Bond Feature Snapshot 的 close | 受 market snapshot 与 Bar 完成时间约束 | 沿用 MTF feature provenance |
| `premium_pct` | 当前 market_tick.premium 单位/语义尚未形成稳定数据契约 | 必须先确认是百分比、比值还是其他口径，并记录 source revision | UNKNOWN，阻断 |
| `is_stock_st` | 当前没有可验证的历史 ST 状态版本表 | 必须使用公告/状态历史的 observed_at 与生效日期 | UNKNOWN，阻断 |
| `credit_rating` | `bond_profile_history.rating` | 取 observed_at 不晚于 as_of 的最近版本 | 有历史档案版本时可用；否则 UNKNOWN |
| `delisting_risk` | 当前没有正股退市风险历史证据 | 不能用当前股票状态反推历史 | UNKNOWN，阻断 |
| `is_suspended` | 当前 tick 的 trading_status 尚无完整、稳定的历史状态枚举合同 | 需先标准化停牌状态和市场阶段 | UNKNOWN，阻断 |
| `months_to_maturity` | `bond_profile_history.expire_date` | 仅用 as_of 前已观测的档案版本计算 | 有有效到期日时可用 |
| `failed_repricing_consecutive_limit_down` | 当前没有可验证的历史重定价失败事件序列 | 需建立带公告/生效时间的重定价事件源 | UNKNOWN，阻断 |

**重要结果：** 解析器已经建立并接入 Composition Root，但目前数据源只能证明部分字段。由于剩余规模、转股溢价、正股 ST/退市/停牌和连续重定价失败等证据尚缺，默认硬过滤会将这些债券排除；因此不能宣称全市场 Top-10 已达到可交易质量，也不能打开 entry_authorized。下一步不是用估算值填洞，而是补齐对应历史数据采集和版本化存储。

### 后续执行状态

- [x] 新增 V1 point-in-time 元数据解析器及只读查询。
- [x] 暴露 Composition Root 工厂。
- [x] Candidate Builder 强制执行 fail-closed 硬过滤并保留字段来源证据。
- [ ] 为剩余规模、premium 单位、ST/退市/停牌、重定价失败建立真实历史采集、observed_at/effective_at、source revision 和完整性状态。
- [~] 新增 Strategy V2 不可变 market/candidate snapshot Repository（哈希、同 ID 幂等、冲突检测、as_of 绑定、只读回放）；尚未由 Candidate/Paper 构建流程端到端调用，也尚未实现统一 market snapshot assembler。
- [ ] 批量加载全市场 MTF 和元数据，完成可复现 Top-10。
- [ ] 新增 V2 Paper Worker、账户/标的/Bar 唯一执行键、租约、心跳、fencing token 和故障恢复。
- [ ] 完成 Paper 部分成交阶段推进、撤单/成交竞态与重启恢复对照。
- [ ] 完成 MTF 批量/缓存/增量计算及逐 Bar parity。
- [ ] 用户本机 dry-run、历史回测和 V1/V2 同输入对照；助手不代跑本机命令。

本轮提交均直接进入 `main` 并带 `[skip ci]`。未运行 GitHub Actions、pytest、构建、dry-run、正式导入或回测。


### 统一快照持久化增量

- 新增 `backend/strategy_v2/infrastructure/market_snapshot_repository.py`，在 Strategy V2 数据库新增不可变 market snapshot 与 candidate snapshot 表。
- Market snapshot 要求 market_snapshot_id、as_of、Universe snapshot ID、非空 source revision 集合、Feature Contract 和 payload；候选快照必须引用已持久化且 as_of 一致的 market snapshot。
- 同一 snapshot ID + 同一内容哈希为幂等重放；同一 ID 不同内容抛出冲突；表级触发器禁止更新/删除；读取时重新校验内容哈希。
- Composition Root 已暴露 `market_snapshot_repository()`。
- 尚未完成：从真实 V1行情/档案/映射/Universe 统一组装 market snapshot、Candidate Builder 端到端持久化调用、批量候选计算与回放执行入口。不能把 Repository 存在等同于全流程已接通。


## 2026-12-21 继续推进：快照端到端接入与 Paper Worker 基础

### 本轮已提交到 main

- 新增 `backend/strategy_v2/infrastructure/v1_hard_filter_observations.py`：
  - 对剩余规模、转股溢价率、正股 ST、退市风险、停牌、连续重定价失败建立统一 append-only 观测表。
  - 每条记录必须包含 bond_code、字段、值、单位、effective_at、observed_at、source、source_revision 和 raw source evidence。
  - 仅允许字段对应的标准单位；拒绝无时区时间、非法单位、非有限值和不合法布尔值。
  - 同一内容指纹幂等，记录不可更新/删除；as-of 查询同时要求 observed_at 和 effective_at 均不晚于决策时间。
- `V1PointInTimeBondMetadataResolver` 已接入上述历史观测仓库；真实来源适配器写入后才会覆盖 UNKNOWN。没有数据时仍然 fail-closed。
- `CandidateUniverseSnapshotBuilder` 支持注入 MarketSnapshotRepository；构建后汇总 Universe 内容哈希、MTF source revisions、元数据观测版本，先持久化 Market Snapshot，再持久化 Candidate Snapshot。
- Composition Root 默认给 Candidate Builder 注入持久化 Repository。
- `PaperDecisionService` 支持按 candidate snapshot ID 从持久化仓库加载候选快照，并继续校验 market_snapshot_id、as_of 和 entry_authorized。
- 新增 `backend/strategy_v2/infrastructure/paper_worker_repository.py`：
  - 每账户＋标的＋Bar 唯一任务；
  - BEGIN IMMEDIATE 领取；
  - 有期限租约、心跳、递增 fencing token；
  - 旧 fencing token 不能续租或完成任务；
  - 任务事件 append-only。
- 新增 `backend/strategy_v2/application/paper_worker.py`，提供带心跳和 lease_guard 的 worker runner；PaperDecisionService 可接收 lease_guard，在决策执行前检查租约。
- Composition Root 增加 Paper Worker Repository 工厂。
- 新增测试文件 `tests/strategy_v2/test_paper_worker_and_hard_filter_observations.py`，覆盖唯一键、幂等、fencing、字段单位和 as-of 观测行为；未执行。

### 必须保留的工程限制

1. **历史元数据采集尚未完成。** 本轮建立了规范化、可审计、不可变的历史观测落库接口，但尚未完成各字段真实上游采集器和定时同步。不能把接口建好误报为数据已采齐。剩余规模、premium、ST、停牌、退市风险、重定价失败仍然可能 UNKNOWN。
2. **Market Snapshot 端到端持久化已有接入，但来源覆盖仍需加强。** 当前持久化的 revision 汇总以 Universe 内容哈希、有效候选的 MTF source revision、元数据观测版本为主；必须进一步确保被排除标的、原始行情修订、股票映射修订、指数版本、供应商批次/分页状态也进入统一 source revision index。市场快照组装器尚未完全独立化。
3. **全市场批量计算尚未完成。** 当前 Candidate Builder 仍按成员调用 feature_loader，V1 loader 仍逐标的/周期读取。当前代码可持久化一次候选结果，但还不是高效批量行情加载器，也未证明完整市场覆盖或 Top-10 稳定性。
4. **Paper Worker 执行器尚未完全绑定真实任务解析。** 已建立持久化队列、租约/fencing 和 runner，但业务 processor 仍是注入接口，尚未由长期运行的 V2 Paper Worker 完成策略快照/Bar/行情快照/候选快照的加载与执行编排。
5. **fencing 的最后一道边界仍需下沉账本事务。** runner 会在调用 processor 前后及 PaperDecisionService 进入执行适配器前检查 lease_guard；但这不是与账户账本写入处于同一个 SQLite 事务。真正防止租约过期后旧 Worker 写账，必须把 task idempotency/fencing token 在 paper order/fill 账本事务内校验。当前不能宣称该竞态已彻底关闭。
6. **分批成交和恢复仍需补齐。** 现有 PaperAccountRepository 已有订单、成交、FIFO lot、取消/过期和账本重建能力，但本轮没有完成订单阶段状态的独立持久化、部分成交/撤单并发竞态的全路径审计，以及 Worker 重启后未终态任务与账户账本的自动协调。
7. **MTF 增量计算未开始。** 尚未引入按 source revision 与 Feature Contract 版本绑定的滚动状态缓存，也未完成逐 Bar 对照原始全量计算的 parity 证明；不能先上可能掩盖数据修订的缓存。

### 六项任务状态（本轮结束）

- [~] 1. 建立硬过滤历史观测 schema、严格单位/时间校验、as-of 解析。真实数据采集器仍待完成。
- [~] 2. Candidate Builder 已调用 Market Snapshot Repository 并持久化 Candidate Snapshot。统一 assembler、完整 revision 覆盖和回放执行仍待完成。
- [~] 3. Paper Worker queue/runner 已建立，具备 lease、heartbeat、fencing token 和账户/标的/Bar 唯一任务。真实 processor、账本事务 fencing 和长期运行入口待完成。
- [ ] 4. 完成 Paper 分批成交阶段、撤单/成交竞态和重启自动恢复。
- [ ] 5. 完成全市场批量加载、MTF 增量计算与逐 Bar parity。
- [ ] 6. 本机 dry-run、历史回测、费用滑点、MFE/MAE、FIFO 和 V1/V2 同输入对照，待用户本机执行。

本轮所有提交直接进入 `main`，提交消息带 `[skip ci]`。没有运行 Actions、pytest、build、dry-run、导入或回测。


## 2026-12-21 继续执行：全市场批量读取、Paper Worker 执行链与账本 fencing

### 本轮已提交实现

1. **全市场行情批量读取**
   - V1SQLiteMarketDataAdapter.load_many() 对同一资产类型、周期和 as_of 使用一条 IN SQL 查询加载多个标的，并按标的独立排序、计算 OHLCV 内容 revision。
   - prefetch_indicator_requests() 将批量结果按 asset/code/timeframe/as_of/history_limit 缓存；缓存只在当前 Adapter 实例内有效，不跨 as_of 复用。
   - NativeMarketFeatureProvider 通过批量 request 接口消费预取结果。
   - V1AlignedCandidateFeatureLoader.load_many() 对全 Universe 的债券代码、去重正股代码和指数代码预取四周期数据；相同正股及指数不会因为映射多只债券而重复读取。
   - CandidateUniverseSnapshotBuilder 优先走全市场批量入口。批量失败或单债特征失败时记录排除，不回退到逐债重复读取。
   - 新增 Adapter 批量结果与单标的读取 revision/Bar 一致性测试，以及预取缓存复用测试；均未执行。

2. **Paper Worker 接入实际策略执行服务**
   - 新增 StrategyV2PaperTaskProcessor：读取 Worker task 中的完成 Bar，按 strategy_snapshot_id 加载不可变策略套装快照；只接受已审批快照；从四类策略版本库读取 selection/buy/sell/risk 表达式，并核对每个策略版本的 content_hash 与套装绑定一致。
   - Processor 调用 PaperDecisionService.process_completed_bar()，传入 account/run/strategy snapshot/market snapshot/candidate snapshot、Bar、费用滑点参数和租约 guard。
   - Composition Root 增加 paper_worker_processor() 和 paper_worker(worker_id=...) 工厂，形成真实的 Worker → Suite Snapshot → Versioned Expressions → PaperDecisionService → RealtimePaperAdapter → UnifiedExecutionEngine 调用链。
   - Worker task payload 的 Bar 合同为 bar 对象，包含 ExecutionBar 字段；时间戳必须与 task identity 的 bar_timestamp 完全一致。策略表达式不允许从队列 payload 注入。

3. **账本事务 fencing**
   - SQLitePaperAccountRepository 增加 _assert_worker_fence()，在账本自己的 BEGIN IMMEDIATE 事务内查询 Worker task 的 status、lease_owner、lease_expires_at 和 fencing_token。
   - 订单提交、成交记账、撤单、过期和订单 Bar 推进均支持 worker_fence，并在对应账本事务内校验。过期租约、旧 token 或 owner 不匹配会拒绝写入。
   - PaperDecisionService → RealtimePaperAdapter → UnifiedExecutionEngine 将 task_id/worker_id/fencing_token 传递到订单/成交/撤单/过期/Bar 推进事务；这将“先检查租约、后写账本”的竞态收敛到同一 SQLite 事务边界。
   - 新增旧 Worker token 在账本成交事务被拒绝、新 token 可完成后续记账的测试；未执行。

4. **Paper 部分成交与重启恢复**
   - 新增 recover_open_orders(account_id, run_id=...) 只读恢复入口：逐笔汇总已持久化 fills，校验与 order.quantity - remaining_quantity 一致，验证 open/partial 状态与已成交数量相符，并返回可在下一根完成 Bar 继续推进的订单及 last_processed_bar_timestamp/bars_waited。
   - 现有成交写入已在单一事务中完成：成交幂等校验、现金/冻结资金或持仓变更、订单剩余量/status、fill、FIFO lot/allocations、账本事件。相同 fill idempotency key 重试不重复记账。
   - 撤单与成交都通过 BEGIN IMMEDIATE 串行化：成交先提交时撤单只释放剩余数量；撤单先提交时后续成交因订单终态被拒绝。部分成交后的剩余冻结资金/持仓由撤单事务释放。
   - 进程在成交事务提交后、Bar 等待计数推进前崩溃时，已有 _process_order_bar() 会通过同一 Bar 的已持久化 fills 识别并只补推进状态，不再次成交。
   - 新增部分成交→恢复检查→撤销剩余订单测试；未执行。

### 尚未完成/不可宣称的事项

- 本轮实现的是批量读取和实例级 revision 缓存，不是完整的跨 Bar MTF 增量计算；尚无 rolling state，也没有逐 Bar 与全量计算 parity。
- 全市场 Top-10 的批量结果持久化仍受历史硬过滤字段完整性、完整 Market Snapshot revision 覆盖和真实元数据采集器限制；本轮没有放开 entry_authorized。
- Worker 现有 factory 可创建可执行 Worker，但没有擅自把长期 Worker 自动启动到 FastAPI lifespan。部署调度/进程 supervisor、退出排空、运行监控和本机实盘前故障注入验收仍需完成。
- Worker 任务必须提供完整的 bar 字段和已审批的 strategy_snapshot_id；缺少任何字段、快照非 approved、策略 hash 不一致都会 fail closed。
- 账本 fencing 通过同一 SQLite 数据库事务校验 Worker queue 行；生产部署必须确保 Worker Repository 与 Paper Account Repository 指向同一个 Strategy V2 数据库文件。若分库部署，当前事务 fencing 不能跨库原子化，必须先统一数据库或采用共享事务数据库设计。
- 当前新增测试尚未执行；没有运行 Actions、pytest、构建、dry-run、导入或回测。所有变更均直接提交 main，提交消息带 [skip ci]。

### 本轮状态

- [x] 全市场债券/去重正股/指数多周期批量 SQL 预取与 revision 缓存。
- [x] Candidate Builder 使用批量入口，批量错误 fail-closed。
- [x] Paper Worker 真实策略套装/版本加载与 PaperDecisionService 调用链。
- [x] Worker fencing 传递至 Paper 订单、成交、撤单、过期和 Bar 状态事务。
- [~] Paper 部分成交、撤单/成交并发、重启恢复：事务机制和只读恢复入口已覆盖，仍需并发故障注入、进程重启和 FIFO 账本完整性本机验收。
- [~] Worker supervisor 已支持环境变量显式启停及 join 超时报告；任务生产调度、队列入队来源、优雅排空/故障监控仍待完成。
- [ ] MTF rolling incremental cache 与逐 Bar parity。
- [ ] 用户本机定向测试、完整回归和策略历史回测。


### Worker 生命周期接入补充

- backend/app/worker_supervisor.py 已增加 V2 Paper Worker 的受控启动/停止：只有环境变量 SA_V2_PAPER_WORKER_ENABLED=1/true/yes 时才启动；默认关闭，避免未完成数据/策略门禁验收时意外运行。
- Worker 线程由现有进程级 supervisor 统一持有；stop 时设置 stop_event 并 join，停止超时会在后台服务停止结果中体现，不伪报已停止。
- 可通过 SA_V2_PAPER_WORKER_ID 指定稳定 worker ID；未指定时使用进程 ID + 随机后缀，避免多进程误用相同 owner。
- 该开关仅控制模拟 Paper worker，不代表实盘权限。当前策略 execution_gate 仍 blocked；新开仓仍必须由策略执行门禁明确批准。
