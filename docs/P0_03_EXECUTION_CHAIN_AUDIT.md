# P0-03 六条交易链路调用图与风险边界审计

- 审计基线：main 797c284a0480e20653394619cbfda31a2e4a2715
- 类型：远端源码静态审计；未运行本地测试，未连接用户本机数据库或真实券商。

## 0. 结论摘要

1. 六条链路不是同一套账本，不能合并会计语义。
2. Manual Paper 已有 Router → Matching Application Service → Ledger Repository 撮合路径；订单创建/撤销路由仍直接调用 Repository，统一风险准入尚未形成单一入口。
3. Fusion Paper 有后台 Runtime → Worker Application Service → Entry Decision / Execution / Ledger Gateway 自动扫描执行路径；仍需补齐 gateway 到所有 ledger mutation 的逐方法映射及并发/失败回滚证据。
4. V1 Strategy Run 有 create/prepare/start/stop/scan/queue/process/cancel API 与 run-scoped executor；外部券商回写/重启核对是独立适配路径，未知委托不得自动重发。
5. Strategy Set Live 独立 rs_* 账本，已确认 Session 内存先变更、多个 sink 分步写入且 sink 异常被吞；这是最高优先级账本一致性缺陷。
6. V2 Paper Repository 有 submit_order/record_fill/cancel_order，但 Router 当前未暴露原生 submit/fill/cancel use case；外部成交 ingestion 保存 evidence candidates，不等于内部 Fill。
7. Real Broker 是人工确认驱动的桌面客户端调用链；订单状态不确定时提供人工 resolve，不应自动重试下单。止损监控为提醒/回调，不等于自动平仓执行。
8. P0-03 尚不能关闭：V2 Repository 全仓直接调用方、Fusion gateway 全部写路径、真实券商客户端每个结果状态/回写边界仍需补齐。

## 1. 读图约定

HTTP=FastAPI Router；APP=Application Service/Use Case；RT=后台 Runtime/Worker；DOM=领域规则；REPO=Repository/Ledger/SQLite；EXT=行情 Provider/OCR/券商客户端。箭头代表源码可见调用，不代表异常/事务语义已验收。

## 2. 链路 A：Manual Paper

### 2.1 调用图

```text
POST /api/strategy/fusion/manual/orders
 -> backend/api/v1/routers/manual_paper.py::manual_order_create
 -> Depends(get_manual_paper_ledger_repository)
 -> ManualPaperLedgerRepository.create_order
 -> manual paper ledger

POST /api/strategy/fusion/manual/orders/{id}/cancel
 -> manual_order_cancel -> ManualPaperLedgerRepository.cancel_order

POST /api/strategy/fusion/manual/orders/match
 -> manual_order_match
 -> ManualPaperMatchingService.match_pending
 -> server local minute bars + domain matching/risk checks
 -> ManualPaperLedgerRepository transactional fill/account/position writes

GET .../orders | .../fills
 -> Router -> LedgerRepository.list_orders/list_fills
```

### 2.2 语义与缺口

BUY 冻结资金；SELL 预留可卖数量；成交、费用、现金、持仓在事务内更新。成本采用 weighted-average；不得与 V2 FIFO lots 或 Fusion Paper 成本语义混用。stop protection FIFO 是保护额度分配，不是仓位成本 FIFO。订单创建/撤销路由直接调用 Repository，撮合才经 Application Matching Service。创建订单路径需补应用层风险评估、权限、幂等和账户级并发预留。

### 2.3 验收

BUY allow/block；SELL reduce-only；资金/数量 reservation 并发；订单过期；部分成交；重复 match；撤单与成交竞态；写入中断；重启恢复。失败后现金、冻结资金、可用数量、订单状态和审计事件必须一致。

## 3. 链路 B：Fusion Paper

### 3.1 调用图

```text
ASGI lifespan
 -> app.worker_supervisor.start_background_services
 -> fusion_paper_engine.paper_engine.start
 -> FusionPaperRuntime.start / _loop
 -> FusionPaperWorkerService.scan_approved_signals_once
    -> market / bond / watchlist / strategy / preflight gateway
    -> FusionPaperEntryDecisionService
    -> approved signal + capacity + risk/market gates
    -> FusionPaperExecutionService / gateway
    -> Fusion Paper ledger repository
 -> FusionPaperRuntime.stop / join
```

### 3.2 语义与缺口

Fusion Paper 与 Manual Paper、Strategy Set Live、V2 Paper 独立账本。Worker 负责已完成分钟 Bar 扫描、策略/审批门禁、下一可执行 Bar 撮合和退出编排。Runtime 捕获异常并等待 interval 后继续，不能证明异常后账本/内存一致。必须区分单标的失败、全轮扫描失败、账本写入失败和状态不确定。stop 使用 thread join timeout；需核对执行中的 DB transaction/gateway 是否可取消及超时后是否仍写入。

### 3.3 验收

记录 scan id/bar watermark/idempotency key；策略/审批版本与订单/Fill 不可变关联；账本写失败不得继续；重启不得重放已提交成交；覆盖 partial fill、cancel/fill race、expired、duplicate bars、stale data、shutdown during fill、commit response lost。

## 4. 链路 C：V1 Strategy Run

### 4.1 调用图

```text
POST /api/strategy/runs
 -> strategy_sets.strategy_run_create -> frozen combination/strategy context

POST /runs/{id}/prepare
 -> strategy_run_prepare -> preflight / recovery audit / executor preparation

POST /runs/{id}/start | stop
 -> strategy_run_start / strategy_run_stop
 -> strategy_run_lifecycle.start_run / stop_run
 -> run-scoped executor lifecycle

POST /runs/{id}/signals/scan
 -> strategy_run_signals_scan -> strategy evaluation / signal snapshot

POST /runs/{id}/orders/queue
 -> strategy_run_orders_queue -> strategy_run_execution queue + reservation

POST /runs/{id}/orders/process
 -> strategy_run_orders_process -> executor/matching/external order adapter
 -> V1 strategy-run ledger transaction

POST /runs/{id}/orders/{order_id}/cancel
 -> strategy_run_orders_cancel -> cancel + release unfilled reservation

GET /runs/{id}/ledger | execution-audit -> read model / reconciliation evidence
```

### 4.2 语义与缺口

Run lifecycle start fail-closed：没有 run-scoped executor 时不声称 started。execution 模块含 BUY reservation release 和账本恢复审计；恢复审计失败时停止撮合。V1 Run 账本独立于 Fusion Paper 和 rs_* Strategy Set Live。外部券商成交回写必须先映射内部 run/order，不能将 broker deal 直接视作内部 Fill。

### 4.3 验收

补齐每个 endpoint→service→repository 的逐函数映射；queue/process 事务边界与状态机；signal/queue/order/fill 幂等；broker submit 成功/失败/超时/未知四种结果；未知状态必须人工/对账，不自动重发；stop/restart 对账所有 order/fill/reservation/position。

## 5. 链路 D：Strategy Set Live

### 5.1 调用图

```text
ASGI lifespan -> worker_supervisor
 -> strategy_set_live.live_engine.start
 -> StrategySetLiveEngine / Session
 -> strategy evaluation + order lifecycle
 -> Session._apply_fill / _finish_order / _close_position
 -> _persist / _persist_order
 -> RuleSetLiveEngine._sink
 -> rs_* repositories / SQLite
```

### 5.2 已确认缺陷

Session._apply_fill() 先在内存修改 position、cash、order cumulative fill、fees、fills，再分别 sink position/fill/order/account。_finish_order() 先修改内存状态并移出 pending，再写 order。_close_position() 先 append trade、更新/删除 positions，再分别写 trade/closed position。_sink() 捕获 sink exception 并仅 log；Session 不知道持久化失败，可能继续执行。这造成 partial persistence 与内存/账本分叉风险。

### 5.3 强制整改

1. 生成不可变 TransitionProposal，含 expected state/version、order/fill、cash/position deltas、fees、ledger events、idempotency key。
2. 单 repository transaction 写入相关表、event/outbox、receipt。
3. commit 成功后才 apply Session 内存状态。
4. commit 异常/响应丢失用 idempotency receipt 查询；无法确定则 Guard SUSPENDED。
5. 故障注入覆盖每个写入点、commit、响应丢失、重复重放、commit 前后崩溃、重启重建。
6. 等 P0-05 双库 schema/index/约束审计后再确定 DDL；本阶段不得新增 rs_* 表或迁移数据。

## 6. 链路 E：V2 Paper

### 6.1 调用图

```text
Current API:
 /api/v2/strategy/... account, reconciliation, external broker evidence endpoints
 -> strategy_v2 Router -> composition root services / repositories

External broker evidence:
 -> ExternalBrokerEvidenceIngestionService.ingest_deals / sync_from_ocr
 -> evidence repository.persist_candidates
 -> candidate evidence only; NOT internal Paper Fill

Repository capabilities:
 SQLitePaperAccountRepository.submit_order
 SQLitePaperAccountRepository.record_fill
 SQLitePaperAccountRepository.cancel_order
 -> V2 Paper account/order/fill/FIFO lot/ledger persistence
```

### 6.2 已确认缺口

Repository 定义原生 submit/fill/cancel 写方法。当前 V2 Router 未发现原生 Paper submit/fill/cancel 路由或对应 Application use case 接线。compatibility module backend/strategy_v2/api/router.py 只是 alias 到 api.v1.routers.strategy_v2。全仓 Python call-site 仍未完全闭合；不能声称 Repository 方法零调用方。

### 6.3 强制整改

新增 Application service：校验 account/strategy/run snapshot、risk assessment、幂等、account lock、cash reservation、order state machine、transaction、audit event。Router 不得直接执行 ledger write。External evidence→mapping/review→admitted external execution record→internal Fill 必须显式；OCR evidence 不得自动成交。保持 V2 FIFO lot accounting，覆盖 partial/multi-fill、out-of-order、duplicate、cancel/fill race、restart reconstruction。

## 7. 链路 F：Real Broker

### 7.1 调用图

```text
POST /api/trade/connect -> trade router -> TradeManager.client.connect
POST /api/trade/mode -> explicit confirm for live -> TradeManager.set_mode
POST /api/trade/estimate -> TradeManager.estimate
POST /api/trade/order -> confirm=true in live -> TradeManager.place_order
 -> client/UI automation submit + confirmation dialog
 -> broker/client response + local order audit
GET /api/trade/orders/{id}/audit -> local order audit
POST /api/trade/orders/{id}/resolve -> confirm=true
 -> TradeManager.resolve_unverified_order -> manual resolution of unknown state

TradeManager.start_monitor -> stop-loss monitor -> AlertEngine push/closed-position callback
(monitor is alert path, not proof of automatic broker sell execution)
```

### 7.2 安全边界

实盘模式切换和下单均要求显式 confirm。订单调用异常后可能处于未知状态；resolve 是人工核实入口，不能自动补发。stop-loss monitor 产生提醒/回调，不应描述为自动平仓。OCR/客户端截图不能当作权威成交回报。

### 7.3 验收

broker order id↔internal order id↔run/strategy/intent 唯一映射；覆盖 response lost、dialog timeout、partial fill、rejected、cancel pending、unknown、reconnect。人工 resolve 记录 operator/reason/evidence/time。测试使用 broker simulator/fake client；真实客户端需本地验收。

## 8. 横向风险矩阵

| 维度 | Manual | Fusion | V1 Run | Set Live | V2 Paper | Real Broker |
|---|---|---|---|---|---|---|
| 账本 | 独立 | 独立 | 独立 | rs_* | V2 DB | broker + local audit |
| 入口 | HTTP | worker | HTTP+executor | worker | API 缺原生入口 | HTTP |
| 创建订单 | Router→Repo | Worker/Service | run queue | Session | repo capability | TradeManager |
| 成交 | matching service | execution/gateway | process executor | Session | repo capability | broker/client |
| 风险准入统一 | 否 | 否 | 部分 | 否 | 未接通 | 否 |
| 幂等/恢复 | 需验收 | 需验收 | 需验收 | 原子性缺陷 | 需验收 | unknown 人工处理 |
| 验收结论 | 未验收 | 未验收 | 未验收 | 缺陷确认 | 未接通 | 未验收 |

## 9. P0-03 关闭标准

- [ ] 每个 endpoint/worker entrypoint 均映射到 Application 与 Repository 具体方法。
- [ ] 全仓直接调用点（tests/scripts/CLI/worker）清单完成，尤其 V2 Paper write methods。
- [ ] 每条链路状态机、事务边界、幂等、reservation、partial fill、cancel race、unknown broker、recovery 证据完成。
- [ ] 六链路 BUY/SELL/cancel/missing-stale/duplicate/concurrent/write failure/restart tests 在真实 Runner 执行。
- [ ] 账本语义边界由 contract tests 固定；无跨账本误写。
- [ ] 高风险缺陷修复有 fault injection 与 reconciliation tests。
- [ ] P0-05 本地双库 schema/数据审计完成后才可进入 schema 改造。

**当前结论：P0-03 进行中，不满足关闭条件。**


## 10. 2026-12-19 追加核验：V2 Paper Repository 事务与恢复语义

本节基于 main 当前文件 `backend/strategy_v2/infrastructure/paper_account_repository.py` 的逐方法源码核对。它补充 Repository 内部写入语义，但不等于已经闭合所有调用方。

### 10.1 已确认的写入方法与事务边界

| 方法 | 状态/写入行为 | 幂等与事务证据 | 仍需核验 |
|---|---|---|---|
| `create_account` | 创建账户并写 ACCOUNT_OPENED event | `BEGIN IMMEDIATE`，账户与事件同事务；event key 为 account-open:{account_id} | Application/Router 调用方与重复创建入口 |
| `submit_order` | 校验 account/run/snapshot/strategy version；BUY 冻结现金，SELL 冻结可卖数量；写 open order 和 ORDER_SUBMITTED | `BEGIN IMMEDIATE`；idempotency_key 唯一；相同 key 不同参数抛 IdempotencyConflict；冻结与订单/event 同事务 | 订单创建是否由任何 API/worker/CLI 直接调用；是否存在风险评估/Guard admission |
| `record_fill` | 校验 open/partial、成交时间晚于 signal、数量/限价；更新现金/冻结/持仓/order；写 immutable fill、FIFO lot allocation、FILL_RECORDED | `BEGIN IMMEDIATE`；fill idempotency_key 唯一；同 key 不同参数冲突；fill、position/cash、FIFO、ledger event 同事务 | 调用方、fill source authority、partial fill/duplicate/out-of-order/cancel race 的实际测试证据 |
| `cancel_order` | 释放 BUY frozen_cash 或 SELL frozen_quantity；订单转 cancelled；写 ORDER_CANCELLED | `BEGIN IMMEDIATE`；有 cancel idempotency_key，但 terminal 状态提前返回；未见独立 cancel receipt 表 | 相同 key 不同参数冲突语义、cancel/fill race、API 调用方 |
| `expire_order` | 与 cancel 类似，释放 reservation 并转 expired | `BEGIN IMMEDIATE`；event key expire:{idempotency_key} | 到期 worker/调用方及并发边界 |
| `mark_order_bar_processed` | 每个完成 Bar 只推进一次 bars_waited 与 timestamp | `BEGIN IMMEDIATE`；相同 timestamp 幂等返回，时间倒退拒绝；event key 含 order+timestamp | 撮合 Worker 实际调用位置及提交顺序 |
| `reconcile_account` | 由 immutable fills 重建现金/持仓，并检查 open order reservation、ledger event 关联 | 只读核对并返回 differences，不自动修复账本 | 是否在 Worker restart/账户启用/下单前强制执行；差异是否阻断新单 |

### 10.2 重要边界与潜在缺口

1. Repository 具备比“简单 CRUD”更完整的事务能力：submit/fill/cancel/expire/Bar progress 均在 SQLite `BEGIN IMMEDIATE` 下执行，成交同时更新 FIFO lot 与 append-only ledger event。不能把它描述成无事务写入。
2. 这些方法仍然是 Repository 层能力。当前审计尚未取得全仓 Python caller 的完整清单，也未发现 Router 中原生 Paper submit/fill/cancel Application use case 的明确接线；不能据此认定方法无人调用或已经形成可用执行链。
3. `reconcile_account` 目前是显式只读对账方法；源码存在不等于启动恢复流程必然调用，更不等于 mismatch 会自动触发 Guard SUSPENDED。
4. `cancel_order` 对已终态订单直接返回现有记录，当前实现没有验证重复 cancel key 是否绑定相同参数；该语义应进入幂等冲突与并发测试矩阵。
5. `record_fill` 对成交时间仅要求晚于 signal timestamp；是否严格按执行 Bar 顺序拒绝乱序，不能只凭该检查推断。execution_sequence 是落库时分配的序号，不等于外部市场成交时间排序证明。
6. FIFO lots/allocations 有 immutable trigger，SELL 分配不足会抛错；需要验证 legacy fill 回填遇到缺口时 schema transaction 是否整体回滚，以及历史 lot 已存在但不完整时的修复/阻断策略。

### 10.3 RQ 与整改任务映射

- **RQ-03 / P0-03：** 建立 V2 Paper Repository 全仓调用方矩阵，逐项记录 caller、account scope、risk assessment、Guard、transaction、idempotency、exception handling；在未有原生 Application use case 前，禁止将 repository method 暴露为无门禁直接写入口。
- **RQ-05 / P0-04：** Worker 恢复必须显式调用 account reconciliation；任何差异进入 DEGRADED/SUSPENDED，不得仅记录日志后继续新开仓。
- **RQ-09 / P0-03：** 设计并实现 PaperOrderApplicationService（名称可在契约评审时确定），封装 submit/cancel/expire/fill admission、reservation、状态机和审计；外部 OCR/broker evidence 先进入候选/人工映射，不得直接当内部 Fill。
- **RQ-11 / P3-03：** external order/trade id、internal order/fill id、execution sequence 与 FIFO allocation 建立可审计映射，明确乱序与重复事件规则。

### 10.4 当前结论

V2 Paper Repository 的本地事务和账本能力已进一步细化，但 API/Application caller、worker caller 和外部 evidence 到内部 Fill 的闭环仍未全部核实。P0-03 继续进行中；本节不构成实现验收或账本 schema 修改许可。


## 11. 2026-12-19 追加核验：V2 Paper Router 与外部成交证据服务

进一步逐段核对 `backend/api/v1/routers/strategy_v2.py`、`backend/app/strategy_v2_composition.py`、`backend/strategy_v2/application/external_broker_ingestion.py`：

### 11.1 当前 Router 实际暴露的 Paper 相关接口

| 路由 | 调用 | 审计判断 |
|---|---|---|
| POST `/paper/accounts` | `_paper_accounts().create_account` | Router 直接调用 Repository 创建账户；不是 submit order |
| GET `/paper/accounts/{account_id}` | `get_account` | 只读账户查询 |
| GET `/paper/accounts/{account_id}/reconciliation` | `reconcile_account` | 只读返回 reconciliation；没有发现自动将 mismatch 置 Guard SUSPENDED 的接线 |
| POST `/paper/external/order-mappings` | `ExternalBrokerEvidenceIngestionService.create_order_mapping` | 建立 external order ↔ V2 order/run 的映射，不是创建内部订单或成交 |
| POST `/paper/external/deals` | `ingest_deals` | 规范化外部成交并持久化 candidate evidence |
| POST `/paper/external/deals/sync-from-ocr` | `sync_from_ocr` | 读取 V1 `em_deal` OCR 数据并持久化 candidate evidence；不调用 GUI |
| GET `/paper/external/deals` / mappings | query service | 只读外部证据/映射 |

在该 Router 中未发现原生 Paper `submit_order`、`record_fill`、`cancel_order` API 或 Application use case。当前可确认的直接 Repository write call 是 account creation；订单/Fill Repository 方法仍需通过全仓 caller 盘点确定其他调用方。

### 11.2 外部成交导入的真实语义

`ExternalBrokerEvidenceIngestionService.ingest_deals` 与 `sync_from_ocr` 均先读取 external order mappings，再 normalize deal rows，最后调用 `evidence.persist_candidates`。这两条路径没有调用 `paper_account_repository.submit_order` 或 `record_fill`。因此候选成交证据与 V2 内部 Paper Fill 是两种不同记录；只有后续明确的审核/映射/准入/内部记账流程完成后，才能形成内部 Fill。

### 11.3 对前一节的修订

此前“Router 只暴露账户和外部成交证据接口”的概括现已细化为具体端点与调用方法。仍不能宣称全仓 Repository 调用方为零；需要继续查找 tests/scripts/CLI/worker/service 中的直接调用，并核验 Fusion Paper 的 gateway mutation 方法。


## 12. 2026-12-19 追加核验：Fusion Paper Worker / Gateway / Fill 账本路径

核验文件：
- `backend/stock_analysis/fusion_paper_engine.py`
- `backend/application/services/fusion_paper_runtime.py`
- `backend/application/services/fusion_paper_workers.py`
- `backend/application/services/fusion_paper_execution.py`
- `backend/infrastructure/legacy/fusion_paper_worker_gateway.py`
- `backend/infrastructure/legacy/fusion_paper_execution_gateway.py`
- `backend/infrastructure/repositories/fusion_paper_ledger.py`
- `backend/app/dependencies.py` 与 `backend/app/worker_supervisor.py`

### 12.1 实际调用图

1. `worker_supervisor.start_background_services` 启动 `stock_analysis.fusion_paper_engine.paper_engine`。
2. 兼容 Engine 构造 `FusionPaperRuntime`，注入扫描、持仓退出、策略委托撮合、Manual Paper 撮合、退化监控、日报和权益快照 callbacks。
3. 三个策略 Paper callbacks 经旧模块兼容函数转发到 `get_fusion_paper_worker_service()`。
4. Composition Root 组装 `FusionPaperWorkerService(LegacyFusionPaperWorkerGateway(FusionPaperLedgerRepository(...)), entry_decision_service=...)`。
5. Gateway 注入 V1 market/strategy adapters，并把 `fusion_live` 指向 `FusionPaperLedgerRepository`。Repository connection provider 为 `store.connect()`，即 V1 数据库路径，不是 V2 Paper Repository。
6. 另有 `FusionPaperExecutionService` → `LegacyFusionPaperExecutionGateway` → 同一 V1 Fusion Paper ledger 的显式命令适配器；Worker 自身主要直接经 worker gateway 的 `fusion_live` port 调用 ledger 方法。

### 12.2 Worker 分阶段调用矩阵

| 阶段 | Application 方法 | Gateway/Repository mutation | 重要状态 |
|---|---|---|---|
| 新开仓扫描 | `scan_approved_signals_once` | `ensure_schema`, `expire_pending_paper_orders`, `record_paper_event`, `enqueue_paper_order` | preflight/市场环境/策略审批/risk capacity 后创建 BUY pending order |
| 退出扫描 | `monitor_paper_exits_once` | `ensure_schema`, `list_open_paper_positions`, `record_paper_event`, `enqueue_paper_exit_order` | 止损/止盈/行为退出/尾盘退出产生 SELL pending order |
| 策略委托撮合 | `match_pending_paper_orders_once` | `expire_pending_paper_orders`, `list_pending_paper_orders`, fill/no-fill queries, `record_paper_no_fill`, `apply_paper_fill` / `apply_paper_exit_fill` | 下一根已完成 1m Bar，价格边界/成交量元数据/参与率检查后部分或全部成交 |
| 退化评估 | `FusionPaperDegradationService.evaluate_once` | closed-position query, approval evidence query, `insert_paper_degradation_alerts` | 只告警，不自动切换策略或审批 |
| 手动 Paper 撮合 | Runtime callback `manual_paper.match_pending(period="15")` | 走 Manual Paper 独立 ledger/matching path | 与 Fusion 策略账本分离，不应混算 |

### 12.3 已确认的事务与幂等保护

- BUY `enqueue_paper_order` 使用由 strategy/version/code/regime/variant/position/signal timestamp 构造的 SHA-256 signal_key；订单与 created lifecycle event 同一写入流程；唯一键冲突读取既有订单返回 idempotent reuse。
- SELL `enqueue_paper_exit_order` 在 `BEGIN IMMEDIATE` 内读取持仓、计算已有 pending SELL reservation、检查可卖数量、写订单与 created event；可避免并发退出重复占用同一持仓数量。
- BUY `apply_paper_fill` 和 SELL `apply_paper_exit_fill` 都在 `BEGIN IMMEDIATE` 后重读订单；按 (order_id, bar_at) 幂等重放；同订单成交 Bar 必须递增；校验信号时间、到期时间、剩余数量、成交量可信度与参与率。
- BUY Fill、持仓数量/均价/费用、订单累计成交、生命周期事件、entry event、Fill result_json 在同一 SQLite transaction commit；SELL Fill、持仓减量/成本费用分摊/已实现盈亏、订单累计成交、生命周期事件、exit event、Fill result_json 也在同一 transaction commit。
- SELL 的成本和入场费用按成交数量比例分摊，保留部分退出后剩余持仓及费用；卖出订单创建时按 pending SELL 数量预留可卖数量。
- no_fill 使用 (order_id, bar_at, reason) 唯一约束，写入 no_fill、paper event、order event 后提交；它不是 Fill，委托继续 pending。

### 12.4 确认的缺陷和设计风险

1. **Runtime 单个大 try/catch 造成阶段级联跳过（RQ-06，P0-04）。** 每轮顺序执行 scan → exits → match strategy orders → match manual orders → degradation → equity snapshot；任一阶段抛异常会跳到整个 loop catch，后续阶段当轮全部不执行。尤其 scan 失败可能同时跳过已有持仓退出监控和 pending order 撮合。整改为每阶段独立 fault boundary、依赖关系声明和 safety priority：exit monitoring 与已有订单撮合不能被 entry scan 异常连带跳过；账本一致性异常则应进入 degraded/suspended，而非吞掉后继续。
2. **BUY order 与 signal event 非原子（RQ-01/RQ-06，P0-03/P0-04）。** Worker 先调用 `enqueue_paper_order`（提交 order + lifecycle event），再调用 `record_paper_event(signal)`（另一写入）。若第二步失败，pending order 已存在但 signal event 缺失。应将 decision evidence 与 order/lifecycle event 放入一个原子 application command 或 transactional outbox；重试不得重复订单。
3. **部分数据异常被静默降级（RQ-03/RQ-06）。** 正股映射/行情读取异常在 entry/exit strategy evaluation 中被转换为 `stock_bars=None`，随后仍调用策略评估；策略是否 fail-closed 需明确。持仓行为退出规则异常只 log，之后仍用止损/止盈/尾盘规则继续评估，这是可接受的独立硬风控 fallback，但必须在结果里暴露 degraded evidence，不能只留日志。
4. **状态异常被计入普通 skipped（RQ-05/RQ-06）。** per-code/per-order/per-position 的广义 `except Exception` 只增加 skipped 并 log。数据库写失败、事务回滚、状态竞争、数据缺失和策略拒绝没有形成可区分的 worker health/outcome；需将 PersistenceFailure/LedgerInvariantViolation/ConcurrencyConflict 设为熔断级错误。
5. **订单到期状态的并发核验（RQ-01）。** `expire_pending_paper_orders` 先查询候选，再在事务中逐条 conditional update；update status 条件可防止重复终态更新，仍需测试 expire 与 fill/cancel 并发竞态和 lifecycle event 数量恰好一次。
6. **Worker 缺业务 watermark（RQ-06）。** Runtime 仅记录 last_scan_at/last_result/last_error，没有每个 stage 独立 last-success bar、last processed order cursor、recovery watermark；重启后依靠数据库 order/fill/no_fill 记录扫描重建。需证明大数据窗口、行情缺失和跨日情况下不会跳过或重复 Bar。
7. **stop/start race 与 stale health（RQ-06）。** stop 在 join 超时后保留 thread reference；start 只在 thread alive 时返回 False，否则替换 Event 并起新线程。需测试旧线程在超时后仍执行 callback 时再次 start 的双线程风险，以及 status/last_error 的同步可见性。

### 12.5 整改任务（可直接交给后续 AI/工程师）

- **FP-01 Runtime stage isolation：** 将每轮 stage 拆为独立执行单元，定义 entry scan、exit monitor、strategy fill matcher、manual matcher、degradation、snapshot 的优先级与依赖；entry scan 异常不得阻断 exits/matching；账本异常进入 DEGRADED/SUSPENDED。验收：逐阶段注入异常，证明其他安全关键阶段按策略继续/停止；stage outcome 独立可观测。
- **FP-02 Atomic signal/order evidence：** 将 BUY signal decision evidence、order row、created event、signal event 合并至一个 Repository transaction 或 transactional outbox；引入稳定 decision id/idempotency key。验收：在每个写入点 crash/fault injection，重启后不存在 orphan order、duplicate order 或缺失 signal evidence。
- **FP-03 Failure taxonomy and breaker：** 定义行情不可用、策略拒绝、无成交、并发冲突、数据库不可用、账本不变量破坏等 typed outcomes；持久化错误和账本不一致触发熔断。验收：异常分类表覆盖所有 worker repository calls；每类对应明确 retry/skip/suspend 策略。
- **FP-04 Fill lifecycle concurrency：** 覆盖 BUY/SELL partial fill、duplicate same bar/same args、same bar/different args、out-of-order bar、expiry-vs-fill、cancel-vs-fill、two concurrent SELL reservations、two concurrent fills、approval revoke。验收：Fill quantity = order filled_quantity = position delta；费用/PnL/FIFO 等式一致；每个状态变更仅一个 lifecycle event。
- **FP-05 Worker stage watermark/recovery：** 增加 stage-specific last-success timestamps/bar watermarks、worker generation/lease ownership、恢复 reconciliation；禁止仅以 thread running 作为 READY。验收：在 scan、fill commit 前后、snapshot 中途 kill/restart，恢复后无重复/丢失 Fill，差异使 Worker 进入 SUSPENDED。
- **FP-06 Runtime lifecycle race：** 为 stop timeout、旧线程未退出后 restart、重复 start/stop、shutdown during DB commit 建立 deterministic tests；stop 未完成必须返回结构化 timeout，start 不得创建第二个活动 worker。验收：线程数最多 1，未退出时拒绝 restart，超时清楚显示 stage/thread。
- **FP-07 V2 Paper caller inventory：** 继续用全仓 Python 静态检索确认 `SQLitePaperAccountRepository.submit_order/record_fill/cancel_order/expire_order/mark_order_bar_processed/reconcile_account` 的 tests/scripts/CLI/worker/service/API callers；当前 Router 核验只确认账户创建、外部 evidence、只读 reconciliation，不能证明全仓 caller 为零。验收：每个 method 列出所有 caller、调用目的、risk gate、idempotency、transaction、exception handling；无 caller 也必须由全仓检索结果与测试/脚本清单证明。

### 12.6 当前结论

Fusion Paper 的 V1 ledger Fill transaction 比早期高层审计描述更完整：BUY/SELL Fill 及 position/order/lifecycle/paper event 在同一 transaction 中提交；主要缺口转为 Worker 阶段隔离、decision/order event 原子性、typed failure/熔断、watermark/recovery 和并发/故障注入证据。P0-03/P0-04 继续进行中。
