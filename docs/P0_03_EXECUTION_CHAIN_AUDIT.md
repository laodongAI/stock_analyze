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
