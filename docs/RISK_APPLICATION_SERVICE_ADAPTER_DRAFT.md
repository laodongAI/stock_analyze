# 统一风控 Application Service 适配设计草案

> **状态：DRAFT / NOT FROZEN**
>
> **主线：** main
>
> **目的：** 把《风控整改需求与详细设计》的统一领域契约映射到第二轮静态审计确认的真实交易写入入口、账本事务和 Worker 生命周期。
>
> **边界：** 本文只作为设计讨论草案，不冻结最终 DTO、数据库表、唯一写入源或迁移方案；不包含 DDL，不修改账本或订单代码。P0-05/P0-06 和本机数据证据门禁通过前，不实施持久化改造。

---

## 1. 设计结论

统一风控不是跨所有账本的通用 Repository，也不是把所有交易逻辑搬进 RiskAdvisor。

目标拆成四个职责：

1. **RiskAssessmentService**：读取明确账本/行情/事件证据，构造只读快照，执行纯领域规则，生成不可变诊断结果。
2. **RiskAdmissionService**：对新增风险订单做最终准入；必须在对应账本原生事务/锁内重新核验快照，并完成预算预留与订单创建。
3. **ExecutionGuardService**：管理跨请求、跨 Worker、跨重启的持久化执行状态；不把单次 assessment 的 BLOCK 等同于全局暂停。
4. **RiskReductionService**：判断卖出、撤销买单、停止自动买入等动作是否真实降低风险；不得把所有 SELL/CANCEL 无条件视为安全。

四者共享领域契约和规则版本，但不共享一个跨库事务。每个账本仍由自己的 Repository/UoW 负责原子写入和会计语义。

## 2. 不可违反的边界

- RiskAdvisor 当前仍是只读诊断；report 或 assessment_id 不能直接当成订单准入凭证。
- 只读评估和最终 admission 是两个不同用例。页面买入试算不能产生预算预留。
- ALLOW 只表示本次快照/意图在规则上通过；最终订单创建仍必须在账本写锁内重新核验账户、持仓、在途订单、规则版本和证据时效。
- Admission 不能跨 SQLite 文件或跨 PostgreSQL/SQLite 假设原子提交。账本适配器必须声明明确 DatabaseTarget；跨库需要可恢复状态机/outbox，不能假装一个事务。
- Manual Paper、Fusion Paper、V1 Run、Strategy Set Live、V2 Paper、TradeManager 旧 Paper、券商实盘是不同执行范围；不可用相同 account_id 推断账本。
- 保留 Manual/Fusion/V1 Run/Strategy Set 现有 V1 成本语义；V2 继续 FIFO lots。Risk 层统一风险口径，不统一改写成本会计。
- BUY 预算限制不能误伤真实风险降低操作；但 SELL/CANCEL 是否减险必须根据当前持仓、目标订单方向、剩余数量、其他在途订单和订单状态由服务端计算，不能信任客户端 risk_reducing=true。
- 关键证据缺失、账本不一致、成交状态不确定、预算预留不确定时，新增风险必须 fail-closed。
- Worker 线程存活不代表执行安全；lease/fencing、ExecutionGuard、账本对账是不同机制，不能互相替代。
- 不手工改数据库规则数据；规则变更仍通过版本化数据文件导入、校验、审批和审计。

## 3. 领域契约草案

### 3.1 AccountRef

逻辑字段：

- ledger_type：manual_paper | fusion_paper | v1_run | strategy_set_live | v2_paper | legacy_trade_paper | live_account
- account_id：账本内稳定 ID
- database_target：由服务端账本注册表解析，不接受客户端任意路径
- currency：CNY
- timezone：Asia/Shanghai

补充：legacy_trade_paper 是 TradeManager.mode=paper 使用的旧 PaperBroker + PositionRepo，不能与 Manual Paper 混同。Strategy Set Live 的 scope 应包含 strategy_id + version；V1 Run 应包含 run_id；V2 Paper 应包含 account_id + run_id/suite snapshot。

### 3.2 OrderIntent

逻辑字段：

- intent_id / idempotency_key
- account_ref
- instrument_id、side、quantity、limit_price、time_in_force
- origin：manual / strategy / worker / broker_reconcile
- 策略上下文：combo/version、selection snapshot、buy/sell/risk version、run_id、signal_id、Bar timestamp
- requested_at、expires_at、operator、reason
- 服务端派生 risk_action_class：INCREASE / REDUCE / NEUTRAL / UNKNOWN

风险降低分类必须读取目标账本当前状态。例如：
- BUY：通常 INCREASE。
- SELL：只有在存在可卖持仓且数量不超过有效持仓/保护/在途约束时才可能 REDUCE。
- CANCEL BUY：通常 REDUCE。
- CANCEL SELL：可能撤掉退出保护，通常不能默认 REDUCE。
- 修改价格/数量、解除止损、恢复 Worker：不能由客户端标记为 REDUCE。

### 3.3 RiskAssessment

不可变快照结果至少包含：

- assessment_id、account_ref、intent_hash、decision
- assessed_at、as_of、expires_at
- ruleset_id/version/hash
- account_snapshot_hash、position_snapshot_hash、open_orders_snapshot_hash、market_snapshot_hash、event_snapshot_hash
- rule_results[]：rule_id/version、decision、severity、actual、threshold、unit、reason_code、evidence_refs
- blockers[]、warnings[]、missing_evidence[]、conflicts[]
- 关键计算指标及各自 DataQuality；未知值必须为显式 UNKNOWN/MISSING，不能填 0
- report_hash

决策枚举：

- ALLOW：评估通过，可以继续进入最终准入事务。
- WARN：允许继续评估，但必须保留提示。
- CONFIRM：需要具名确认，确认绑定 assessment、账户、订单摘要和有效期。
- BLOCK：本次意图拒绝。
- SUSPEND：要求指定 scope 的 Guard 暂停新增风险；不等同于一次普通 BLOCK。
- DATA_UNAVAILABLE：关键证据不可用；新增风险按拒绝处理，风险降低动作进入受限核验路径。

RiskAssessment 不包含“已创建订单”语义，不隐含资金预留，也不自动修改 Guard。

### 3.4 AdmissionReceipt / Reservation

建议逻辑契约（不是数据库表设计）：

- admission_id、assessment_id、account_ref、intent_hash、ruleset_hash
- snapshot_hashes、reservation_ref、issued_at、expires_at
- status：RESERVED / CONSUMED / RELEASED / EXPIRED / RECONCILIATION_REQUIRED
- order_ref（创建订单后绑定）

AdmissionReceipt 是服务端生成的作用域凭证，不是可脱离账户/意图/规则/快照单独使用的 bearer token。提交订单时必须核对 intent hash、规则版本、Guard version、账户版本和有效期。

Reservation 生命周期：
- BUY 创建：原子 RESERVED。
- 部分成交：按真实成交消费已成交部分，未成交部分继续预留。
- 完全成交：CONSUMED。
- 撤单/过期/拒单：释放未成交部分。
- 点击/外部提交结果未知：RECONCILIATION_REQUIRED，不得直接释放预算或重试。
- 风险降低 SELL/CANCEL 不占用 BUY risk budget，但仍需数量/订单状态/并发校验。

### 3.5 ExecutionGuard

Scope 草案：GLOBAL、LEDGER、ACCOUNT、STRATEGY_VERSION/RUN、WORKER。

状态沿用现有设计的 OBSERVE_ONLY、READY、RUNNING、DEGRADED、SUSPENDED、RECOVERING。GuardTransition 必须追加记录，使用 version/CAS 防止并发覆盖。Worker 不得自行解除 SUSPENDED。

## 4. 应用服务接口草案

以下接口表达职责，不是最终 Python DTO 或冻结签名。

~~~python
class RiskAssessmentService:
    def assess_account(self, account_ref, as_of) -> RiskAssessment: ...
    def assess_positions(self, account_ref, as_of) -> list[PositionRiskAssessment]: ...
    def assess_order(self, account_ref, intent, as_of) -> RiskAssessment: ...
    def get_assessment(self, assessment_id) -> RiskAssessment: ...

class RiskAdmissionService:
    def admit_and_create_order(self, account_ref, intent, idempotency_key, operator_context):
        ...

class RiskReductionService:
    def assess_reduction(self, account_ref, reduction_intent, as_of) -> RiskAssessment: ...
    def execute_reduction(self, account_ref, reduction_intent, idempotency_key) -> ReductionResult: ...

class ExecutionGuardService:
    def get_guard(self, scope) -> ExecutionGuard: ...
    def request_transition(self, scope, target, reason, operator, evidence_refs) -> GuardTransition: ...
    def assert_worker_may_increase_risk(self, scope, worker_fence) -> None: ...
    def begin_recovery(self, scope, operator, reason) -> RecoveryCase: ...
    def complete_recovery(self, recovery_case, reconciliation_evidence, approver) -> ExecutionGuard: ...
~~~

### 4.1 Assessment 与 Admission 的边界

assess_order() 只生成诊断结果；不得持有长事务，不得锁账户，不得创建订单。

admit_and_create_order() 是命令用例：

1. 校验 AccountRef、intent、幂等键和操作者。
2. 读取 Guard；SUSPENDED/RECOVERING 时拒绝新增风险。
3. 通过账本专属 AdmissionUnitOfWork 获取该账户写锁/事务。
4. 在事务内重读账户、持仓、在途订单、保护占用和账本版本。
5. 通过纯 Domain Decision Engine 计算最终 Assessment。
6. 若 decision 不是可准入状态，记录可审计拒绝结果（持久化目标待 P0-05/P0-06 确认），不写订单、不预留资金。
7. 若允许，在同一账本事务内写 reservation + order + ledger event/outbox。
8. 提交后返回 AdmissionReceipt/OrderRef。
9. 任一步失败则整体 rollback；不能出现订单已写但预算未占用，或预算已占用但无可恢复订单。

事务接口由各 Ledger Adapter 实现；Application 不直接拼 SQL，不跨 DatabaseTarget 开事务。

### 4.2 Fill / Cancel / Expire

- Fill 是账本事实，不重新创建 admission；但需要在账本事务中核验 admission/reservation 与 order 状态仍有效。
- 部分 Fill 必须原子更新 Fill、Position、Cash、Order、Reservation、Event 和 Bar cursor。
- Cancel/Expire 必须在同一账本事务释放未成交预留并追加状态事件。
- 重复请求必须以 ledger 原生 idempotency identity 返回原结果；不能重复扣减/释放。
- 外部券商成交不能直接写内部 Fill，必须先匹配、核验和对账。

## 5. 账本适配器边界（基于当前静态审计）

| Ledger | 当前已确认写入边界 | 统一服务适配要求 | 禁止事项 |
|---|---|---|---|
| Manual Paper | ManualPaperLedgerRepository.create_order/cancel_order/expire_order/apply_manual_order_fill/apply_manual_stop_fill；账户写锁为 BEGIN IMMEDIATE | 在现有账户事务内重读 snapshot、做最终 BUY admission、预留和写订单；Fill/Stop Fill 保留现有原子账本 | 不在事务外评估后直接创建；不把 weighted-average 改成 FIFO |
| Fusion Paper | enqueue_paper_order、enqueue_paper_exit_order、apply_paper_fill、cancel_paper_order；另有 direct open/close API | 所有 BUY enqueue 和 Fill recheck 接入统一 Admission；direct open 需收敛到有 Order/Fill 的路径或明确受控；close 走减险路径 | 不只保护 Worker；不允许 direct open/close 绕过 admission/audit |
| V1 Run | queue_confirmed_signals、process_pending_orders、strategy_run_ledger.record_fill、cancel_order | 保留信号阶段预评估；queue 和 next executable Bar 前做最终 admission；Fill 事务内风险复评 | 不描述为券商实盘；不改变 V1 成本模型 |
| Strategy Set Live | Session._apply_fill → 多个 _sink → rs_* store | 先实现单一原子 commit_execution_transition 命令；提交成功后才 apply 内存状态；失败将 Session/Guard 降级 | 不保留吞错 sink；不先改内存再分别提交多个 Repository |
| V2 Paper | PaperWorker → PaperDecisionService → UnifiedExecutionEngine → SQLitePaperAccountRepository | 保留原生 Decision、task lease、fencing token；在 submit/fill/cancel 事务内绑定 admission 与 worker_fence | 不把 worker lease 当账户 Guard；不破坏 FIFO lots |
| Legacy Trade Paper | TradeManager.place_order(mode=paper) → PaperBroker → PositionRepo | 单独确定是否保留/迁移；明确固定 PAPER_CASH、旧持仓表和审计日志的语义 | 不与 Manual Paper 合并假设 |
| Live Broker | TradeManager.place_order → EMClient.place_order → verify_order | GUI 点击前创建持久化 submit intent/reservation；点击后 read-back/reconcile；UNKNOWN 保持锁定 | 不假设 GUI 点击与 DB 可原子提交；不盲目重试 |

## 6. 事务与失败处理矩阵

| 失败点 | Assessment | Reservation | Order/Fill | Guard / 后续动作 |
|---|---|---|---|---|
| 关键行情/事件缺失 | DATA_UNAVAILABLE | 不创建 | 不创建 BUY | 保留诊断；风险降低按受限路径 |
| 规则版本不一致 | 重新评估或 BLOCK | 不创建 | 不创建 BUY | 记录规则版本冲突 |
| 账户锁/DB 事务失败 | 评估结果不得被视为准入 | rollback | rollback | 存储健康降级；必要时 SUSPENDED |
| 部分 Fill | 保留原 admission lineage | 已成交消耗、剩余继续占用 | Fill/Position/Cash/Order 同事务 | 任何不一致暂停新增风险 |
| 撤单/过期 | 不重用旧 assessment | 释放未成交部分 | 终态和事件同事务 | 保留已成交部分 |
| Strategy Set sink/commit 失败 | 当前 transition 不能算成功 | 不得产生不匹配预留 | 不允许部分提交 | Session 停止推进并进入 DEGRADED/SUSPENDED |
| Worker lease 丢失 | 当前任务失去执行权 | 不允许旧 fence 修改预留 | Repository 同事务拒绝 stale fence | 新 Worker 只能在 lease/recovery 对账后接手 |
| Broker 点击后结果未知 | 评估仍可追溯但不能宣称失败 | 保留为待核预留 | UNKNOWN，不自动重发 | 锁定相关新增风险，启动 broker reconcile |

## 7. 当前实施顺序与门禁

1. 完成 RA-AUD-02~05 的静态入口/事务/Worker 矩阵；Strategy Set sink、Fusion direct open/close、Broker crash window 必须纳入 P0 整改。
2. 完成 RA-AUD-06：用户本机 SQLite safe-copy、PostgreSQL migration version/checksum/schema/index、Repository 实际写入方和事务证据。此项未通过前，不新增任何风险业务 DDL。
3. 完成 P0-06 领域契约门禁：冻结 AccountRef、OrderIntent、RiskAssessment、Evidence/DataQuality、AdmissionReceipt、Reservation、Guard scope/state、Fill identity、错误码、幂等键和时区语义。
4. 再以 ADR/契约测试冻结每个 Ledger Adapter 的 DatabaseTarget、UnitOfWork 和事务边界。
5. 第一条实现链路仍是 Manual Paper；其余顺序为 Fusion Paper → V1 Run → Strategy Set Live 原子账本 → V2 Paper → 实盘。
6. 在全部链路完成前保持 OBSERVE_ONLY；不把 UI 诊断结果接成真实执行门禁。

## 8. 未决事项（禁止猜测）

- 当前各账本实际运行数据库文件、绝对路径、PostgreSQL schema/migration 状态、读写 Repository 及启动配置，需 P0-05/P0-06 和用户本机证据确认。
- Assessment/Admission/Guard/RiskEvent 应复用哪些现有审计表、哪些记录必须持久化、是否需要 outbox，必须先做现有 schema/索引/写入方盘点。
- 多账本共享市场快照的 ID/hash 与时间对齐契约，需结合 Provider/FeatureSpec 与 as_of/bar_timestamp 规范确认。
- Guard 的 scope 优先级、人工确认角色、override 期限和恢复审批角色，需产品规则确认后冻结。
- Broker UNKNOWN 状态下的撤单/减仓可用能力依赖真实券商查询和客户端行为证据，不能凭 UI 假设。

---

**本文件是设计草案，不授权写库、不授权实盘拦截、不代表数据库迁移门禁通过。**
