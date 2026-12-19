# stock_analyze 风险整改需求与详细设计

> 状态：需求/架构设计基线，待 P0 审计与契约冻结后分阶段实现。  
> 适用范围：Manual Paper、Fusion Paper、V1 Run、Strategy Set Live、V2 Paper、实盘交易，以及所有相关 Worker、数据源和数据库。  
> 关联总表：`docs/MASTER_TASK_TRACKER.md`。  
> 重要边界：本文是可交接给其他 AI/工程师的设计规格，不代表功能已经实现或验收。禁止因本文出现表/字段/API 设计就提前执行数据库 DDL。P0-05 双库审计和 P0-06 契约冻结完成前，不新增风险表、不改账本结构、不执行历史数据批量迁移。

---

## 0. 设计目标与不可违反约束

### 0.1 目标

建立统一风险评估和执行安全体系，使任一订单从产生到最终成交/撤销/过期都具备：

1. 可识别的账户、账本、策略组合版本、策略版本、运行实例和市场数据快照。
2. 可复现的订单前风险评估，明确允许、警告、人工确认、阻断或暂停。
3. 每条风险结论都有规则版本、输入证据、缺失证据、时间戳和决策摘要。
4. 所有自动执行 Worker 在异常、数据陈旧、账本不一致、进程重启时有持久化安全状态，不得默默继续下单。
5. 成交只按真实 Fill 事实更新账本；订单不能冒充成交，信号不能冒充订单。
6. 风险降低操作（卖出减仓、撤单、停止自动交易、解除资金占用等）有安全通道，不被普通买入限制误伤。
7. 可转债强赎、回售、到期、停牌、流动性、正股联动和市场数据质量进入风险评估。
8. 风险拦截后可做可信的反事实复盘，区分避免亏损和错失盈利。
9. 兼容多个独立账本，统一风险语义但不统一/篡改会计语义。

### 0.2 全局约束

- 继续在 `main` 开发，不创建功能分支。
- V1 行情/业务数据库与 V2 策略数据库继续分离；Manual/Fusion/V1/V2/Strategy Set/实盘账本的成本、费用、FIFO、冻结资金和成交语义分别保留。
- 所有策略/风控规则配置以数据库为准。规则初始数据和变更必须通过版本化 JSON/YAML 数据文件及可审计、可重复执行的 importer 导入，含 dry-run、哈希、冲突检测、导入回执；不能只改代码默认值或手工 SQL。
- 先只读审计和服务契约，后 DDL；P0 未完成不建新表。
- 风控评估服务先做纯评估（无下单、无账本写入副作用），各执行入口接入后才允许自动执行。
- 任何规则/数据不可用都不能被解释成“无风险”。风险数据缺失时按动作和策略类型 fail-closed；风险降低操作可走受限安全通道。
- 风控服务不能代替交易所/券商的最终合法性校验，也不能声称保证成交或保证最大亏损。
- 所有时间使用明确时区的 UTC 存储 + Asia/Shanghai 交易日语义；每个决策保存 as_of，不得混用未来数据。

### 0.3 术语

- AccountRef：逻辑账户引用，包含 ledger_type 和 account_id。
- Ledger：实际保存资金、委托、成交、持仓的账本。不同 ledger_type 绝不混写。
- OrderIntent：尚未提交的意图，不代表已创建订单。
- Order：执行链创建的委托。
- Fill：实际成交事实，可部分成交、多笔成交。
- RiskAssessment：某一 OrderIntent/账户/持仓在指定 as_of 下的风险结论。
- ExecutionGuard：某个执行范围的持久化自动执行安全状态。
- Evidence：风险结论使用的行情、账户、事件、策略、规则、订单和对账证据。
- Risk-reducing action：减少风险敞口或停止风险增长的操作，例如卖出减仓、撤单、停机。

---

## 1. 风险决策模型（R-02，P4-01）

### 1.1 决策枚举

统一枚举：

- `ALLOW`：证据完整且规则通过，可进入后续执行步骤。
- `WARN`：可继续，但必须把警告显示给操作者并记录；自动执行是否可继续由规则配置决定，默认自动执行不得忽略高等级警告。
- `CONFIRM`：必须有具名操作者明确确认，确认内容绑定 assessment_id、订单摘要和有效期；不能用普通 HTTP 请求成功、页面打开或策略自动 tick 代替确认。
- `BLOCK`：只阻止当前订单/动作，不自动把整个账户或引擎暂停。
- `SUSPEND`：暂停指定执行范围的自动执行能力；风险降低操作仍允许。
- `DATA_UNAVAILABLE`：无法取得关键证据或证据已过期/冲突。对增加风险的动作按 BLOCK 处理；对减仓/撤单按受限安全路径评估。

### 1.2 Decision 与 Guard 分离

RiskAssessment 是单次评估结果；ExecutionGuard 是跨请求、跨 Worker、重启后仍生效的执行安全状态。不得把一次 BLOCK 等同于全局 SUSPEND，也不得用一次 ALLOW 自动清除已持久化 SUSPEND。

### 1.3 决策优先级

`SUSPEND > DATA_UNAVAILABLE > BLOCK > CONFIRM > WARN > ALLOW` 作为合并显示优先级；实际聚合应保留所有 rule_result，不得只保留最高级而丢失原因。规则冲突时采用更严格结果，并报告冲突。

### 1.4 风险降低操作

- 默认不因买入资金不足、买入额度、单笔风险预算或新增敞口限制而阻止卖出减仓/撤单。
- 卖出仍需检查账户/持仓归属、可卖数量、未成交卖单占用、停牌/交易时段、券商合法性、价格保护和成交事实。
- 无法读取持仓时不得凭空卖出；但应允许撤销已知未成交买单、停止自动执行和发起人工核实。
- 允许卖出不等于保证能成交；停牌、跌停、流动性不足等需明确显示。

---

## 2. 统一领域契约（P0-06 / P4-01）

以下是逻辑契约；最终字段需结合 P0-03/05 审计后冻结。

### 2.1 AccountRef

建议字段：

- `ledger_type`: `manual_paper | fusion_paper | v1_run | strategy_set_live | v2_paper | live_account`
- `account_id`: 账本内稳定 ID
- `broker_account_ref`: 可选脱敏外部账户引用，不存明文密码/令牌
- `currency`: 默认 CNY
- `timezone`: Asia/Shanghai

任何查询/命令都必须显式指定 ledger_type，禁止仅用 account_id 跨账本猜测账户。

### 2.2 OrderIntent

至少包含：

- intent_id（调用方幂等 ID）
- account_ref
- instrument_id、instrument_type（convertible_bond 等）
- side（BUY/SELL）
- quantity、price_type、limit_price
- origin（manual/strategy/worker/broker_reconcile）
- strategy_combo_version_id、selection_version_id、buy_version_id、sell_version_id、risk_version_id（有则绑定）
- run_id、signal_id、selection_snapshot_id
- market_snapshot_id、as_of、bar_timestamp、timeframe
- risk_reducing 标记由服务端根据 side/订单目的判定，不能信任客户端单独传 true
- client/operator identity 和 reason

不得允许调用方伪造 strategy version 或风险降低标记来绕过门禁。

### 2.3 RiskAssessment

至少包含：

- assessment_id、account_ref、intent_hash、decision、assessed_at、as_of
- ruleset_id、ruleset_version、ruleset_hash
- account_snapshot_ref、position_snapshot_ref、market_snapshot_ref、event_snapshot_ref
- rule_results[]：rule_id/version、decision、severity、actual、threshold、unit、reason_code
- blockers[]、warnings[]、missing_evidence[]、conflicts[]
- calculated_metrics：equity、available_cash、reserved_cash、position_value、gross_exposure、single_trade_max_loss、single_instrument_exposure、daily_loss、drawdown、liquidity_estimate 等（字段可空并带质量状态）
- expires_at / freshness_budget
- report_hash（规范化 JSON 哈希）
- policy_context（自动/人工、执行范围、风险降低操作分类）

必须保存足以重放决策的证据引用或不可变快照摘要；不允许只保存“通过/失败”布尔值。

### 2.4 Evidence / DataQuality

每条 Evidence 至少包含 source、source_record_id、observed_at、published_at（如适用）、effective_at（如适用）、as_of、received_at、provider_version、quality、confidence、payload_hash、stale_after、raw_payload_ref（安全存储引用）。

DataQuality 至少表达：`OK | STALE | MISSING | PARTIAL | CONFLICTED | INVALID | SUSPENDED`，并记录原因。缺失和陈旧必须是显式状态，不得用 0、空数组或默认值伪装成正常值。

---

## 3. 单笔风险预算与仓位计算（R-02，P4-03）

### 3.1 默认规则

单笔新增风险预算默认不超过下单前账户净清算权益（Net Liquidation Equity）的 2%。这是系统默认风险上限，不是盈利/止损保证；可由更严格的账户/组合规则覆盖，放宽必须经过规则版本审批与显式授权。

### 3.2 计算口径

- `equity` = 账本可核验现金 + 按 as_of 可用行情估值的持仓市值 − 已知负债/费用调整；不同账本应提供各自适配器，不得跨账本拼接。
- `risk_per_unit` = max(0, entry_price − protective_exit_price) + 预估单份手续费/滑点/冲击成本；买入时没有可验证保护退出价，不能声称单笔风险可计算。
- `max_loss_budget` = equity × configured_risk_fraction（默认 0.02）。
- `quantity_by_risk` = floor(max_loss_budget / risk_per_unit / lot_size) × lot_size。
- 最终数量取以下限制的最小值：风险预算数量、可用资金数量、单券敞口数量、流动性参与率数量、账户/组合总敞口剩余额度、规则允许数量。
- 对可转债需正确处理交易单位、价格单位、费用、最小申报数量和券商实际约束；参数由市场/券商契约提供，不能硬编码假定所有市场相同。

### 3.3 不可计算场景

如果 equity、入场价格、保护退出价、费用/滑点模型或持仓/在途委托数据缺失/陈旧/冲突：
- 自动 BUY：`DATA_UNAVAILABLE`，默认 BLOCK。
- 人工 BUY：最多 `CONFIRM` 仅限明确配置的低风险例外；关键账户权益/持仓/委托未知时仍 BLOCK。
- SELL/撤单：按风险降低规则继续做可行性检查，不因买入预算不可计算而一刀切阻断。
- 任何 override 必须记录操作者、原因、assessment_id、过期时间和规则版本；不能允许 override 绕过账本不一致或未知在途委托。

### 3.4 同一账户并发买单

风险额度必须把已持仓、已成交未结算、未成交买单剩余量、冻结资金和并发预留纳入计算。仅靠“先评估再提交”会产生竞态；最终 admission 必须在账户级事务/锁/版本检查下原子预留预算，或在账本支持的事务中重新评估并写入。预留释放需覆盖撤单、拒单、过期、部分成交和不确定状态核实。

---

## 4. 风控规则与版本管理（P4-02）

### 4.1 作用域和覆盖

规则作用域：global、account、strategy_combo、instrument；可选 instrument_group/market_regime 需评审后再加入。优先级为 instrument/account/combo 覆盖 global 的方式必须明确定义；默认不允许更宽松子规则覆盖更严格的全局硬约束。

每个规则版本不可变，包含 rule_id、version、scope、effective_from/to、status（draft/approved/retired）、severity、parameters、evidence_requirements、decision_behavior、created_by、approved_by、source_file_hash。

### 4.2 导入工作流

- 规则文件存放在 `risk_data/rulesets/`，含 JSON Schema。
- importer 支持 validate、dry-run、import、verify、receipt。
- 通过文件 SHA256 + 规范化内容哈希识别重复导入。
- 同一 rule_id/version 内容冲突必须失败，不得覆盖历史版本。
- 每次导入写入审计回执：文件哈希、规则数、插入/跳过/冲突数、数据库快照摘要、导入人、时间。
- 数据库为运行时权威；代码默认值只用于空库 bootstrap 文件，不可作为第二套动态规则来源。
- 导入规则不得自动激活；审批和生效是独立动作，并记录审批人/生效窗口。

---

## 5. 统一 Risk Application Service（P4-03）

建议应用服务接口：

```python
class RiskApplicationService:
    def assess_account(self, account_ref, as_of) -> RiskAssessment: ...
    def assess_positions(self, account_ref, as_of) -> list[PositionRiskAssessment]: ...
    def assess_order(self, account_ref, order_intent, as_of) -> RiskAssessment: ...
    def get_execution_guard(self, scope, as_of) -> ExecutionGuard: ...
    def request_guard_transition(self, scope, target_state, reason, operator) -> GuardTransition: ...
    def record_override(self, assessment_id, action, reason, operator, expires_at) -> OverrideReceipt: ...
    def get_risk_report(self, report_id) -> RiskReport: ...
```

### 5.1 架构分层

- Domain：纯规则、计算、决策聚合、状态迁移，不直接连 SQLite/HTTP/券商。
- Application：读取 AccountSnapshot/PositionSnapshot/OpenOrderSnapshot/MarketSnapshot/CBEventSnapshot，调用 Domain，形成不可变 assessment。
- Ports：各账本只读适配器、MarketDataProvider、EventProvider、RuleRepository、EvidenceRepository、Clock、OperatorIdentity。
- Infrastructure：分别实现各账本适配器；严禁用一个“通用 SQL”跨库读取不同 ledger。
- API：只暴露 DTO；不在 Router 内重复计算风控。
- UI：展示规则、证据、缺失项和最终决定，不自行推导“通过”。

### 5.2 幂等和并发

- assessment_id 可由 UUID 生成；调用方提供 idempotency_key。
- 相同 idempotency_key + 相同 intent_hash + 相同快照版本返回同一 assessment；快照变化需生成新 assessment。
- admission token 绑定 account_ref、intent_hash、ruleset_hash、market_snapshot_id、expires_at。
- 提交订单时重新验证 token 未过期、规则版本未变化、账户版本未变化、行情未过期；变化则重新评估。
- 订单预留和账本写入必须同一事务或通过可恢复 outbox/状态机实现；不得有“风险检查通过但预留没写入”或“订单已提交但预算没占用”的窗口。

---

## 6. 所有执行入口接入设计（R-02 / R-09，P4-04）

必须按 P0-03 形成的真实调用图逐个接入；以下是目标约束，不预设现有入口实现完全一致。

### 6.1 Manual Paper

入口：Manual Paper create order / cancel / matcher / fill writeback。
- 创建买单：RiskApplicationService 评估账户、持仓、在途委托、市场数据和事件；通过后由 Manual Paper 账本原子预留资金/风险预算。
- 创建卖单：执行可卖数量、在途卖单和风险降低检查。
- 每次 partial fill：按实际成交量更新预算/冻结资金；不重复扣减。
- 撤单/过期：释放未成交部分预留；保留已成交部分。
- 不得把 Manual Paper 的 weighted-average cost 语义改成 V2 FIFO。

### 6.2 Fusion Paper

入口：Fusion candidate evaluation、EntryDecision、enqueue、matcher、gateway fill/cancel。
- 保留现有 EntryDecision，但它必须消费统一 RiskAssessment，不得重复定义冲突的风险阈值。
- 任何直接调用 gateway 的开仓入口都必须要求有效 admission token。
- Exit monitor 与 buy gate 分离；减仓/止损退出允许风险降低通道。
- Fill/cancel 回写按 Fusion 账本自身幂等键和事务边界执行。
- 对单标的异常可隔离继续扫描其他标的；若账户账本或持久化状态不可信，必须暂停该账户自动执行，而非只跳过当前标的。

### 6.3 V1 Run

入口：signal confirmation、queue、process_pending_orders、cancel、fill。
- V1 Run 仅为独立模拟账本，不得把它描述为实盘或 broker execution。
- 信号确认时可做预评估；真正订单 admission 在 next executable bar 之前再次评估。
- 订单使用已绑定的组合/策略版本/选债快照；版本或快照缺失则按策略状态阻断。
- Fill 按现有 V1 Run 账本事务语义执行，不迁移到其他账本。

### 6.4 Strategy Set Live

入口：Session tick、decision、_apply_fill、_sink、start/stop/recovery。
- Session 内存变化不能先于持久化提交成为不可逆事实。
- 将多个 sink（position/fill/order/account/event）改为单个原子仓储命令/事务性 Unit of Work；只有 commit 成功后才能发布内存状态。
- 若必须保留事件驱动：使用 transactional outbox，账本变更和 outbox event 同事务提交，消费端按 event_id 幂等。
- 任一关键账本写入失败：当前 Session/账户进入 DEGRADED 或 SUSPENDED；不得 catch 后继续 tick、继续发新买单或把内存 Fill 当作已成交。
- 重启时先从持久化账本重建 Session，校验 account/position/order/fill totals 和事件序号；不一致则 SUSPENDED，需人工对账。

### 6.5 V2 Paper（R-09）

- 先完成仓储写操作全仓调用点搜索，确定 `submit_order/record_fill/cancel_order` 是否有真实 Application caller。
- 若无调用方，明确补齐 V2 Paper Application Service、Router/Worker 和 UI 操作流；不能仅暴露 Repository。
- Application Service 负责策略上下文校验、风险评估、幂等键、账户锁/事务、Order lifecycle 和事件写入。
- 外部 broker evidence ingestion 仅是候选证据，不可直接当内部 Fill；必须完成 external order/trade ID → internal order → fill 的唯一匹配、人工确认/自动置信规则、重复/乱序处理。
- 对账差异要能阻断自动执行，不能在未匹配时悄悄生成内部 Fill。
- 保留 V2 FIFO lots 和 fill-lot allocation；不得以 Manual/Fusion 加权平均成本替代。

### 6.6 实盘

- 所有实盘下单路径在 broker GUI/API submit 前进行统一 assessment。
- 未核实委托、未知券商状态、账户/持仓不一致、行情过期、规则/事件数据缺失时，禁止增加风险。
- 用户明确确认需绑定具体 assessment_id、订单摘要、账户、标的、价格/数量和过期时间；任何参数变化必须重新确认。
- 提交后必须 read-back/reconcile；点击后异常视为 UNKNOWN，不得推测失败或成功。
- UNKNOWN 订单锁定相关标的/账户的新增风险动作，直到券商查询/人工核实完成；撤单/减仓按受限路径。
- 止损提醒与自动止损执行必须分开标识；若当前只是提醒，UI 不得显示为已自动保护。

### 6.7 全入口覆盖验收矩阵

对每个入口至少测试：BUY allow、BUY block、missing/stale data、SELL reduce、cancel、partial fill、duplicate request、concurrent requests、persistence failure、restart recovery。任何一个订单创建/提交/撮合/回写路径未接入即 P4-04 不通过。

---

## 7. Execution Guard 持久化状态机（R-04/R-06，P4-05）

### 7.1 Scope

至少支持 global、ledger/account、strategy_combo/run、worker。账户级 guard 不得因单标的普通 BLOCK 被自动全局暂停；worker 停机不代表账户 guard 已安全。

### 7.2 状态

- OBSERVE_ONLY：只采集/评估，不允许自动增加风险；允许人工受控操作。
- READY：已完成恢复对账，允许启动自动执行。
- RUNNING：自动执行中。
- DEGRADED：数据源/worker/存储出现可恢复异常；停止新开仓，继续允许安全退出和撤单。
- SUSPENDED：硬风险/账本不一致/人工暂停；禁止新增风险。
- RECOVERING：重启或断线恢复中；只允许对账、核实、撤单等安全操作。

### 7.3 允许状态迁移

- OBSERVE_ONLY → READY：规则/数据/账本/策略版本检查全部通过，具名审批。
- READY → RUNNING：用户/策略调度显式启动，启动前重新核验。
- RUNNING → DEGRADED：短暂数据/Worker/存储故障；记录故障和恢复期限。
- RUNNING/DEGRADED/READY → SUSPENDED：硬风险、账本不一致、未知券商委托、关键数据失真、重复成交冲突或人工紧急暂停。
- DEGRADED → RECOVERING：依赖恢复，禁止立即恢复交易。
- SUSPENDED → RECOVERING：必须有明确恢复申请和操作者。
- RECOVERING → READY：所有 reconciliation、数据新鲜度、策略绑定、在途订单核验通过；需审批。
- 任何状态 → SUSPENDED：紧急停机动作。
- 不允许 Worker 自动把 SUSPENDED 改回 RUNNING；禁止只因线程重启成功就恢复交易。

### 7.4 状态记录

GuardTransition 至少包含 scope、from_state、to_state、reason_code、evidence_refs、operator、created_at、process_instance_id、worker_id、transition_id、approval_ref。状态记录必须持久化、追加审计，不允许直接覆盖丢历史。

### 7.5 Worker 生命周期

Worker 启动流程：
1. 读取 Guard；若 SUSPENDED/RECOVERING 不得开始自动交易。
2. 检查 DB 可读写、数据源健康、时钟/时区、策略版本、账户状态。
3. 对账所有未完成 Order、Fill、reserved cash/quantity、outbox。
4. 完成后由应用层申请 RECOVERING→READY，再由显式启动动作进入 RUNNING。

Worker 异常：
- 网络短暂失败：按有界指数退避重试，达到阈值后 DEGRADED。
- 关键账本写失败、重复 Fill 冲突、订单状态未知：SUSPENDED。
- 行情过期/缺失：暂停新增风险；退出路径按可用证据评估。
- 线程死亡：Supervisor 记录 worker heartbeat/liveness；交易 Worker 不可仅自动拉起并继续交易，必须先恢复对账。
- shutdown：每个 stop hook 独立 try/finally，收集所有异常并继续清理；停止超时必须报告未停止 Worker，禁止宣称干净关闭。

### 7.6 幂等与租约

- 每个 Worker 持有唯一 process_instance_id 和带过期时间的 lease/heartbeat。
- 防止多进程同时运行同一 account/strategy scope；租约丢失时停止新增风险。
- 事件/动作幂等键至少包含 scope + operation + source event id/version。
- Worker checkpoint 必须持久化；内存 cursor 不得作为唯一恢复依据。

---

## 8. Strategy Set Live 原子账本与一致性整改（R-01）

### 8.1 现状问题

现有 Session 的 Fill 路径先改变内存 position/cash/order/fills，再调用多个 sink；sink 捕获异常只记日志。可能出现内存认为成交而数据库未完整记录，或 position/fill/order/account 部分成功。

### 8.2 目标设计

建议新增一个明确的 repository command，例如：

```python
commit_execution_transition(
    account_id,
    expected_account_version,
    order_transition,
    fill_records,
    position_deltas,
    cash_delta,
    event_records,
    idempotency_key,
) -> CommitResult
```

该命令在单一事务中：
1. 校验 expected version 和幂等键。
2. 校验订单状态迁移合法。
3. 插入 Fill（唯一外部/内部 fill identity）。
4. 更新 position、cash、order aggregate。
5. 写 account snapshot/version。
6. 写 append-only ledger event/outbox。
7. 提交后返回持久化版本和事件 ID。

Session 使用两阶段本地状态模式：
- 先基于当前状态生成不可变 transition proposal，不直接修改可观察状态。
- repository commit 成功后 apply transition 到内存 Session。
- commit 失败则丢弃 proposal，保持旧状态，并把 guard 设为 DEGRADED/SUSPENDED。
- 重启只从持久化记录重建；不使用崩溃前内存快照。

### 8.3 故障注入测试

分别在 Fill 插入、Position 更新、Order 更新、Account 更新、Event/Outbox 插入、事务 commit 前后注入异常；验证：
- 事务失败时没有部分账本写入。
- 内存 Session 未提前变化。
- 同一 idempotency key 重放不会重复成交。
- 事务已提交但响应丢失时，重试返回既有 CommitResult。
- 重启重建状态与账本完全一致。
- guard 在不确定状态下阻止新买单。

---

## 9. V1/V2 数据库路径与账本边界（R-05/R-08）

### 9.1 路径解析

- V1 Store 当前固定路径 `data_cache/store.db`。
- V2 Composition Root 读取 `V1_MARKET_DB_PATH`，默认也是 `data_cache/store.db`。
- V2 Strategy DB 读取 `STRATEGY_V2_DB_PATH`，默认 `data_cache/strategy_v2.db`。

风险：V1 Store 与 V2 Composition Root 的 V1 market path 若被配置成不同文件，系统会出现两个 V1 行情库视图。

### 9.2 整改要求

1. P0-05 记录所有环境变量、绝对规范路径、文件大小、schema fingerprint、journal mode、user_version。
2. 启动时解析并规范化路径，明确 V1 Store 与 V1 market provider 是否同一文件；不一致默认启动失败或至少禁止交易 Worker。
3. V1/V2 数据库必须有显式 DatabaseTarget/配置对象，不允许模块各自拼默认路径。
4. 禁止把 V1 行情库、V2 策略库、各 Paper 账本当成一个库。
5. 每个 Repository 声明所属 DatabaseTarget；跨库事务不假设 SQLite 能原子提交。
6. 备份按库分别做 online backup + integrity_check；恢复演练必须记录恢复点和校验结果。

---

## 10. V2 Paper 执行链闭环（R-09）

### 10.1 先审计后实现

先做全仓调用图：`SQLitePaperAccountRepository.submit_order/record_fill/cancel_order` 的所有引用、依赖注入、API、Worker、测试和 UI。确认是 dead code、测试专用或存在未识别调用方。

### 10.2 若确认未接线，补齐应用服务

建议接口：
- `create_paper_order(account_ref, intent, idempotency_key)`
- `cancel_paper_order(account_ref, order_id, reason, idempotency_key)`
- `apply_paper_fill(account_ref, fill_evidence, idempotency_key)`
- `reconcile_paper_account(account_ref, as_of)`
- `list_open_orders(account_ref)`

服务必须执行 RiskAssessment、策略上下文验证、账户/订单状态检查、原子预算预留和审计事件；Router 不得直接调用 repository 写方法。

### 10.3 外部成交证据处理

状态建议：RECEIVED → NORMALIZED → MATCH_CANDIDATE → MATCHED → APPLIED；另有 REJECTED/CONFLICT/NEEDS_REVIEW。
- 外部成交 ID 唯一约束按 broker + account + trade_id。
- 匹配需要 broker order ID、证券、方向、数量、价格、时间窗口和内部订单映射。
- 部分成交与多笔成交允许；乱序事件按 event time + ingestion sequence 处理。
- 证据不充分或冲突时进入 NEEDS_REVIEW，不得写内部 Fill。
- 匹配应用后记录映射和审计回执，重复事件幂等返回。
- V2 FIFO lot allocation 只在内部 Fill 成功提交事务中生成。

---

## 11. 可转债专项风险与事件数据（P4-06）

事件种类至少包括：强赎提示/决定/停止交易/赎回登记/最后交易日/赎回日、回售提示/申报/登记/付款、到期提示/最后交易日/到期兑付、停牌/复牌、评级变化、重大公告。

每条事件必须记录：
- issuer/instrument identifiers、event_type、event_status
- source/provider、source_url/document_id、raw payload hash
- published_at、effective_at、last_trade_at、redemption_date/maturity_date（适用时）
- first_seen_at、last_verified_at、as_of、expires_at
- confidence、review_status、manual_override and operator
- contradictory_sources / stale flag

风险计算必须区分：
- 价格接近强赎触发条件（市场/条款风险提示）；
- 公司已发布强赎公告（公告事实）；
- 已进入停止交易/赎回阶段（生命周期事实）。

不得把 call-price proximity 误标成 confirmed call event。事件缺失/冲突时标为 DATA_UNAVAILABLE 或 CONFIRM/BLOCK，按新增风险动作处理。

---

## 12. T+0 Fill 配对和成本模型（P4-07）

### 12.1 账本前提

必须以实际 Fill 为输入，不以委托/信号/意图作为成交。保留：
- broker original cost / ledger accounting cost
- strategy base position cost
- T+0 adjusted cost（独立派生指标）

不得覆盖原始成本字段或用调整成本改写税务/账本成本。

### 12.2 配对

支持部分成交、一对多、多对一、乱序、重复、撤单、跨日边界、重启恢复。每条 allocation 记录 buy_fill_id、sell_fill_id、quantity、fee allocation、matched_at、algorithm_version、source ledger。

匹配算法必须明确 FIFO 或用户批准的配对规则；不得混合不同账户/标的/交易方向。未配对数量始终可查询。配对结果可重建、可审计，不直接改原始 Fill。

---

## 13. 风控复盘和反事实评估（P4-08）

被拦截订单的“如果放行会怎样”不是简单用之后的收盘价计算。至少区分：
- 避免亏损：在可成交假设下原本可能发生的损失；
- 错失盈利：被拦截后市场上涨导致的机会成本；
- 不可判定：没有足够流动性/成交数据，不能声称拦截有效。

必须记录假设：提交时间、可成交价格、成交概率/成交量、滑点、手续费、持有期限、退出规则、基准、市场状态、置信度。输出区间/情景，不只给单一精确数字。与真实成交结果分开标记。

---

## 14. 风险中心前端（P5-01）

六个工作区，必须由后端真实数据驱动：

1. 风险总览：账户/执行范围 Guard 状态、净值、风险敞口、今日损益、数据健康、阻断事件。
2. 持仓健康：逐券风险、集中度、流动性、强赎/到期事件、止损保护可用性。
3. T+0 降本：真实 Fill 配对、未配对数量、原始成本/调整成本、费用影响。
4. 规则管理：规则版本、作用域、生效时间、审批、导入回执、冲突和变更审计。
5. 交易复盘：实际订单/成交、评估报告、规则命中、异常与人工 override。
6. 风险复盘：拦截/警告/确认结果，避免亏损/错失盈利反事实分析和置信度。

关键交互：
- 每个阻断可展开查看规则、输入值、阈值、数据时间、来源和缺失项。
- Guard SUSPENDED 需显示范围、原因、时间、证据和恢复条件。
- 手动确认必须展示订单摘要并二次确认，参数改变后确认失效。
- 规则管理不能在前端直接编辑数据库；导入文件和审批流程通过 API。
- 风险降低操作保持独立入口并显示“允许尝试/券商待确认”，不能显示保证成交。

---

## 15. API 建议（待 P0-06 冻结）

建议在 `/api/v1/risk` 下提供：

- `GET /accounts/{ledger_type}/{account_id}/assessment`
- `GET /accounts/{ledger_type}/{account_id}/positions`
- `POST /assessments/orders`
- `GET /assessments/{assessment_id}`
- `GET /guards?scope_type=&scope_id=`
- `POST /guards/{scope_type}/{scope_id}/transitions`
- `POST /assessments/{assessment_id}/confirm`
- `POST /assessments/{assessment_id}/override`
- `GET /reports/{report_id}`
- `GET /events/convertible-bonds/{instrument_id}`
- `GET /rulesets/versions`
- `POST /rulesets/import/validate`
- `POST /rulesets/import/dry-run`
- `POST /rulesets/import/execute`

所有写 API 需鉴权、角色授权、CSRF/请求签名策略、幂等键、审计操作者、输入校验和速率限制。API 返回统一 decision、assessment_id、reason codes、evidence refs、expires_at；不能只返回布尔值。

---

## 16. 数据持久化候选模型（仅供 P0-05 后评审，不可提前建表）

逻辑实体候选：

- risk_ruleset / risk_rule_version / risk_rule_scope
- risk_assessment / risk_rule_result / risk_evidence_ref
- execution_guard / execution_guard_transition
- risk_override / risk_confirmation
- account_risk_reservation
- convertible_event_evidence / convertible_event_state
- t0_pair_session / t0_fill_allocation
- risk_review_case / counterfactual_scenario

建模前必须确认：哪些已有表可扩展、哪些数据可从 ledger 重建、哪些必须追加记录、两库边界、事务需求、索引和 retention。禁止为每个逻辑实体机械地创建一张表。风险决策快照和审计事件不可因缓存清理而丢失；行情原始数据按既有数据策略管理。

---

## 17. 分阶段实施任务与完成定义

### Phase A — P0 审计与设计冻结（先行，不写风险 DDL）

**A1 执行入口闭环审计**
- 产出每个入口的 API → Router → Application Service → Domain → Repository → DB target 调用图。
- 对所有 create/submit/cancel/match/fill/resolve/reconcile/worker tick 搜索调用方。
- 记录 risk checks、guard checks、事务范围、幂等键、失败行为和绕过路径。
- 交付入口覆盖矩阵，任何未知入口标为阻塞。

**A2 Worker 故障边界审计**
- 逐个 Worker 记录 trigger、scope、heartbeat、lease、checkpoint、retry/backoff、exception policy、stop timeout、recovery reconcile。
- 识别内存状态、持久化状态和实际交易动作的先后顺序。
- 对 start rollback / stop hooks 的异常隔离提出统一生命周期契约。
- 不得仅通过线程存活判定交易安全。

**A3 双库和账本审计**
- 取得 V1/V2 真实路径、环境变量、schema、index/FK、journal/WAL、user_version、row counts。
- 分账本列出 cash、reserved cash、orders、fills、positions、fees、FIFO/weighted cost 语义。
- 备份并验证 integrity_check；账本平衡和引用完整性另做独立报告。
- 用户本机数据未核验前不宣称完成。

**A4 契约冻结**
- 冻结 AccountRef、OrderIntent、RiskAssessment、Evidence/DataQuality、ExecutionGuard、RiskRuleVersion、Fill identity。
- 明确 API DTO、错误码、事务边界、幂等键和时区语义。
- 形成 ADR/契约测试。

### Phase B — 只读风险评估核心

1. 实现各 ledger read adapter，所有 adapter 声明 ledger_type/database target。
2. 实现规则仓储和版本解析；先支持导入、验证和只读加载。
3. 实现风险计算和 decision aggregation，纯函数、无写账本副作用。
4. 实现 evidence snapshot/hash 和 assessment report。
5. 建立 golden vector：相同输入+规则版本输出完全一致。
6. 先以 OBSERVE_ONLY 运行，不拦截真实交易；对比旧风控输出和新评估差异。

完成条件：全部规则结果可解释；缺失数据显式；不同账本无串读；回放确定性通过。

### Phase C — Execution Guard

1. 设计 guard scope、状态迁移、transition audit 和审批角色。
2. 实现持久化状态仓储和 CAS/version 防并发更新。
3. 接入 Worker startup gate、heartbeat、lease、checkpoint。
4. 实现异常分级：短暂依赖故障 DEGRADED；账本/成交不一致 SUSPENDED。
5. 实现恢复对账服务，确认所有 open/unknown orders、fills、reservations、outbox。
6. Worker 重启后只能进入 RECOVERING，绝不自动跳 RUNNING。
7. 完成全状态迁移和进程崩溃故障测试。

### Phase D — 逐执行链路接入

顺序建议：Manual Paper → Fusion Paper → V1 Run → Strategy Set Live 原子账本 → V2 Paper 执行闭环 → 实盘。
每个链路：
- 接入 preflight assessment；
- 在订单提交事务中校验 admission token 和版本；
- 预留/释放风险预算；
- 成交/撤单更新 reservation；
- 异常更新 Guard；
- 增加 BUY/SELL/CANCEL/partial-fill/concurrency/restart/failure tests；
- 在 OBSERVE_ONLY 比对稳定后，经过审批逐步启用拦截。

任何链路未完成不能标记 P4-04 完成。

### Phase E — 可转债事件、T+0 和复盘

1. 事件证据来源、发布时间、生效时间、可信度和失效机制。
2. 事件到 position/order assessment 的完整闭环。
3. T+0 fill pairing 独立派生，不覆盖原始成本。
4. 反事实评估使用成交可行性和成本模型。
5. 以历史案例回放和真实成交对照验收。

### Phase F — UI 和交付

1. 按六个工作区实现 API-driven UI。
2. 显示每个决策的 evidence / missing evidence / rule version。
3. 完成前端状态、权限、确认、override、guard recovery 交互。
4. 后端/前端/Windows/双库/并发/恢复全量验收。
5. 最终报告逐条引用需求 ID、测试、提交 SHA 和遗留问题。

---

## 18. 测试与验收矩阵

### 18.1 规则测试
- 每个规则 ALLOW/WARN/CONFIRM/BLOCK/SUSPEND/DATA_UNAVAILABLE 边界。
- 规则版本冲突、有效期边界、scope override、规则导入幂等和哈希冲突。
- 同输入同版本确定性输出。

### 18.2 订单和风险预算测试
- 1.99% / 2.00% / 2.01% 风险边界。
- 无止损价、过期行情、缺失权益、在途订单未知。
- 并发买单争抢额度、重复 idempotency key、预留释放。
- 部分成交后剩余风险预算正确变化。
- 卖出减仓和撤单不被买入预算阻断。

### 18.3 账本原子性测试
- 每个 SQL 写入点前后故障注入。
- commit 成功响应丢失后重试不重复。
- 事务 rollback 后资金/订单/成交/持仓一致。
- FIFO 和 weighted-average 各自语义不变。
- 不同 ledger_type 不得串账。

### 18.4 Guard/Worker 测试
- 每个状态迁移合法/非法路径。
- Worker 启动中途失败，已启动服务全部按逆序停止；stop hook 自身失败不阻断其他清理。
- Worker tick exception、线程死亡、lease 丢失、checkpoint 损坏、数据库锁超时。
- 断线/重启进入 RECOVERING，完成对账前不能下单。
- SUSPENDED 不能自动清除；需具名审批恢复。

### 18.5 外部券商和 V2
- 重复/乱序/缺失 broker order/trade ID。
- 外部成交多笔对应内部订单、部分成交和数量冲突。
- UNKNOWN broker order 状态锁定新增风险。
- read-back 不一致进入 NEEDS_REVIEW/SUSPENDED。
- 外部 evidence 不得在未匹配时直接变内部 Fill。

### 18.6 可转债事件
- 已发布/未生效、已生效、过期、撤销、冲突公告、缺少来源。
- 价格触及赎回触发价但无公告，不得判定为已公告强赎。
- 事件变更后历史 assessment 保持原始 as_of，可另生成新 assessment。

### 18.7 完成门槛
- 单测、集成、并发、恢复和 Windows 回归全通过。
- 数据库迁移 dry-run、备份、导入回执、回滚/恢复验证通过。
- P4-04 六类执行链路逐一签收。
- P6-01/02/03/04 全部通过。
- 任何未执行测试必须明确列为未验收，不得用静态审查代替。

---

## 19. 需求到风险追踪矩阵

| 风险 | 对应需求 | 任务 |
|---|---|---|
| R-01 Strategy Set Live 写库吞错/内存账本分叉 | 原子 transition commit、outbox、失败隔离、重启重建 | P0-03/P0-04、P3-04、P4-04、P4-05 |
| R-02 多执行链路风控不一致/实盘缺少统一风险预算 | 统一 RiskAssessment、2% 默认单笔预算、所有入口 admission、减仓安全通道 | P0-03/P0-06、P4-01/P4-03/P4-04 |
| R-03 V1/V2 策略迁移不等价 | 版本绑定、parity golden vectors、未证明禁执行 | P2-01 至 P2-05、P3-01 |
| R-04 Worker Supervisor 不等于执行安全状态机 | Guard 持久化、RECOVERING、reconciliation gate | P0-04、P4-05 |
| R-05 本地两库未审计 | 双库只读备份、schema/账本/引用/恢复审计 | P0-05、P6-03 |
| R-06 Worker retry/stop/持久化异常不一致 | 统一 worker lifecycle、异常分级、故障隔离和恢复测试 | P0-04、P4-05、P6-01/P6-04 |
| R-07 Actions Runner 未分配 | 恢复 hosted runner 可用性或提供可验证自托管 runner；job 必须真实执行 steps | P6-01/P6-02 |
| R-08 V1 DB path 双入口 | 统一 DatabaseTarget 配置、启动路径一致性检查 | P0-05/P0-06、P1-03、P6-03 |
| R-09 V2 Paper repo 写操作未接通 | 完整调用图、V2 Paper application service/API/worker/UI、外部成交匹配闭环 | P0-03、P3-02/P3-03/P3-04、P4-04、P5-03 |

---

## 20. 给后续 AI/工程师的执行指令

1. 先读取本文、`docs/MASTER_TASK_TRACKER.md`、`docs/LOCAL_DB_AUDIT_RUNBOOK.md` 和对应代码，不要只看任务标题。
2. 开始任何实现前，核对当前 `main` SHA、目标文件和测试；不得基于旧上下文假设代码未变化。
3. 先完成 P0 审计和契约冻结；P0-05 未通过不得创建风险 DDL 或改账本。
4. 先补测试再改执行链；尤其 R-01 先加失败注入，R-02 先做所有入口 coverage，R-06 先做 Worker 故障矩阵，R-09 先做全仓调用图。
5. 每次只完成一个可审计子任务，提交后更新总任务表的状态、证据、SHA 和下一步。
6. 不得删除旧执行链或合并账本来“简化”工作；必须保留历史数据、兼容性和账务语义。
7. 不得把模拟账户、V1 Run 或外部成交候选证据描述成实盘成交。
8. 不得以“代码编译通过”替代风险功能验收；必须有边界、并发、异常、恢复和本地数据库证据。
9. 若需求冲突或证据不足，先停止该子任务并明确指出阻塞，不要猜测用户意图或自行放宽风险限制。
