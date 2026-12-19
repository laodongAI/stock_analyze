# P0-04 Worker 生命周期、异常、重试、超时与恢复审计

- 审计基线：main 797c284a0480e20653394619cbfda31a2e4a2715
- 类型：远端源码静态审计；不代表真实运行测试或 Windows/数据库验收。
- 依据：backend/inventory/workers.md、backend/app/worker_supervisor.py、backend/app/lifespan.py 及 worker/runtime 源码。

## 0. 摘要结论

- Process-level supervisor 是手工顺序调用，不是 registry-driven lifecycle coordinator。
- Startup rollback 与 normal stop 均存在 stop hook 抛异常时中断后续清理的风险；rollback exception 可能覆盖原 startup exception。
- Worker stop timeout 语义不统一；有的返回 bool，有的返回 dict；部分只有 daemon thread join，没有业务 checkpoint/lease。
- 多数 legacy worker 采用 stop Event + interval wait；异常 catch 后继续循环，但没有统一错误分类、失败计数、退避上限、健康状态或 last-success watermark。
- data_scope 已有指数退避；market_sync 有基于 quote interval 的重试；V2 backtest worker 有 lease heartbeat/retry，但机制彼此独立。
- 进程级服务依赖 singleton lock；多 Uvicorn workers 不安全。ASGI lifespan 负责 worker start/stop，CLI 负责进程锁。
- 不能把线程仍活着当作交易安全；恢复前必须核对账本、在途委托、reservations、outbox 和数据 watermark。

## 1. Supervisor 启动/停止调用

### 1.1 Start 顺序

1. setup_logging
2. ops.start_supervisor
3. ops.ensure_services
4. trading calendar daemon thread（fire-and-forget，无 retained handle）
5. WAL checkpoint daemon thread
6. terms sync
7. bond announcements
8. CB lifecycle events
9. self-optimization
10. T+0 monitor
11. market sync
12. data-scope sync
13. EastMoney position auto-sync
14. AlertEngine
15. trade stop-loss monitor
16. Fusion Paper engine
17. strategy-set presets initialization
18. Strategy Set Live engine
19. strategy-set evolution

### 1.2 Stop / rollback

Stop hooks 手工反向顺序，但没有逐 hook exception isolation。rollback tuple 立即求值；第一个抛错会阻断后续清理。rollback exception 可能覆盖最初 startup exception。normal stop 同样第一个抛错就中断，导致 WAL checkpoint join、all_stopped 汇总和 ownership 状态更新可能不执行。_services_started 是单个 bool，不足以描述部分启动/停止状态。calendar thread 未保留 handle，无法确认完成或 shutdown。

## 2. Worker 机制清单

| Worker/service | Trigger / cadence | Exception handling | Retry/backoff | Stop/timeout | Recovery/checkpoint | 审计判断 |
|---|---|---|---|---|---|---|
| ops service supervisor | 周期检查 Redis/Mongo | ops.py 完整实现需继续核验 | stop-event wait；细节待核 | stop_supervisor(timeout) | 外部服务探测 | 部分核验 |
| trading calendar refresh | startup one-shot daemon | 无 retained wrapper | 无明确 retry loop | 无 thread handle | 无 checkpoint | 生命周期证据不足 |
| SQLite WAL checkpoint | 300 秒 wait 周期 | _checkpoint_loop 未捕获 checkpoint exception | 异常可杀死线程 | stop Event + join(timeout) | SQLite checkpoint | 需防静默死亡 |
| terms sync | 周期 fetch/DB upsert | catch/log；loop continues | 固定 interval，无统一 exponential backoff | join(timeout), bool | 数据 upsert；watermark 需核 | retry 不统一 |
| bond announcements | paginated HTTP, request timeout 15s, request gap | catch/log; loop continues | fixed CYCLE_SECONDS | join(timeout), bool | announcement/review queue | 分页总时长可能超过 stop timeout |
| CB lifecycle events | periodic collection | catch/log; loop continues | fixed _LOOP_INTERVAL | join(timeout), bool | idempotent insert/unique constraint | freshness watermark 需核 |
| self-optimization | scheduled daily review | catch/log | 600s/3600s waits | join(timeout), bool | review/candidate writes | 长任务可能超 join |
| T+0 monitor | intraday scan | catch/log | 60s/180s waits | join(timeout), bool | derived signal; no execution ledger | alert-only |
| market sync | tick/quote loop | provider catches + outer catch | retry after quote interval | join(timeout), bool | sync timestamps | cadence retry, not capped exponential |
| data-scope sync | scheduled scope maintenance | catch; update failure status | exponential base default 300s, max default 3600s | join(timeout), dict | failures/next_run_at/last_error | retry telemetry较完整 |
| EastMoney position auto-sync | trading-hours periodic sync | exact catch policy pending em_sync inspection | unclear | join capped 5s | OCR/client evidence | not authoritative fill |
| AlertEngine | alert scan/push | alerts module需进一步核验 | unclear | join(timeout), bool | dedupe state | singleton shared |
| Trade stop-loss monitor | STOPLOSS_INTERVAL | catch/log at multiple levels | fixed interval | join(timeout), bool | AlertEngine push/callback | alert, not auto broker exit |
| Fusion Paper engine | periodic approved signal scan | Runtime catches exception and continues | fixed interval | join(timeout), bool | ledger/idempotency watermark需验 | trading side effects need health gate |
| Strategy Set Live engine | event/bar-driven simulation | sink errors swallowed in _sink | no safe retry contract | stop(timeout) | rs_* ledger | critical P0 defect |
| Strategy-set evolution | scheduled review/iteration | catch/log | 600s/3600s waits | join(timeout), bool | strategy candidate/version writes | no durable lease proof |
| V2 Backtest worker | DB job polling, lease, heartbeat | job conflict distinct; exceptions classified | fail_or_retry | heartbeat join 2s; polling sleep | job lease/heartbeat | separate worker, not in supervisor inventory |

## 3. 具体源码发现

### 3.1 Supervisor

backend/app/worker_supervisor.py:
- Start 在真正启动 worker 前设置 _services_started=True。
- rollback tuple 是立即执行的函数调用集合；一个 stop hook 抛异常即中断后续调用。
- rollback 使用 all(rollback)；data_scope stop 返回 dict，dict 即使 stopped=False 仍为 truthy，可能误判 rollback 成功。
- normal stop 直接顺序调用；一个 hook 抛异常后，后续 hooks 和 checkpoint cleanup 不执行。
- checkpoint loop 未捕获 store.checkpoint exception；异常可能令线程退出而 supervisor 不知情。
- 没有每 Worker 结构化 stop 状态/异常/耗时/timeout。
- startup exception 应保留为主异常，rollback failures 附加记录。

### 3.2 Runtime loop

FusionPaperRuntime：Event loop，捕获异常并继续等待 interval；无统一 circuit breaker/health status。
MarketSync：外层异常重试等待当前 quote interval；provider 子步骤有独立异常处理。
T0：广义 catch 后等待；只推送预警。
Bond announcements / CB events / terms：stop Event 周期 loop，catch/log，固定间隔。
Data scope：指数退避，env 可配置 base/max，记录 failure count/next_run_at/last_error。
Selfopt/evolution：定时窗口等待；异常通常 log，无持久化 job lease 证明。

### 3.3 V2 Backtest worker

backend/strategy_v2/application/backtest_worker.py：
- DB-backed job claim/lease；heartbeat thread 更新 lease。
- Job conflict 单独处理。
- 异常按 retryable/non-retryable 分类后 fail_or_retry。
- heartbeat 固定 join 2 秒。
- poll loop 使用 poll_seconds；当前 worker inventory 未显示其注册到 process Supervisor。
- 必须测试 lease expiry、heartbeat loss、worker crash、duplicate claim、stale lease write rejection、retry exhaustion 和 restart。

## 4. 目标设计（P0-05/P0-06 前不做 DDL）

### 4.1 Worker Registry

descriptor 字段：name、start、stop、timeout、dependency order、scope、ownership token、idempotency/lease key。start outcome：started_here/already_running/failed/unknown。stop outcome：stopped/timeout/raised/unknown/not_owned。记录时间、耗时、traceback、last_success_at、last_error、retry_count、next_retry_at、watermark/checkpoint。

### 4.2 故障隔离

- hook list 是 (name, callable, timeout) 数据，不是提前调用的 tuple。
- _safe_stop 独立包裹每项；任何 hook 失败都继续执行其余 hook。
- bool/dict/None 返回值通过 per-worker adapter 规范化；禁止 bool(dict) 判定成功。
- 保留 startup exception，rollback failures 结构化附加。
- all_stopped 仅当所有 owned workers stopped 且 checkpoint thread joined。
- partial stop 保留 ownership 并禁止 unsafe restart。
- calendar refresh 应保留 handle，或明确 bounded one-shot completion contract。

### 4.3 Retry / health

错误分类：transient provider/network、rate-limit、permanent schema/contract、database unavailable、ledger write failure、broker unknown status。Provider transient 使用 bounded exponential backoff+jitter。ledger write failure、duplicate fill conflict、unknown broker order、lease loss 进入 DEGRADED/SUSPENDED，禁止新风险增加订单。记录 last-success watermark 和 freshness lag。任何非幂等 broker order 未对账前不得 retry。

### 4.4 Recovery

进程重启先 RECOVERING，不是 READY。核验 DB schema/path、strategy hash、provider freshness、clock/timezone；对账 orders/fills/reservations/cash/positions/ledger events/outbox/external mappings；从 committed watermark 恢复。SUSPENDED 需显式 operator approval 清除。线程存活不等于健康。

## 5. 故障注入矩阵

- 每个 startup stage failure；每个 stop hook 单独抛错。
- 多 hook 连续抛错，后续 hooks 仍执行。
- hook 返回 False/None/dict(stopped=False)/timeout/raised。
- checkpoint raise 或 timeout。
- repeated start/stop；非当前 lifespan ownership 的既有 worker 不得被停止。
- worker 意外退出；provider exception；DB locked/disk full；事务中进程退出。
- lease expiry/heartbeat lost/stale owner write/duplicate claim。
- Fusion/Strategy Set Live ledger write failure；partial fill/cancel race；commit response lost 后 restart。
- shutdown during in-flight order；degraded/suspended 后不得产生新风险。

## 6. P0-04 关闭标准

- [ ] 每个 worker/service 有 owner、start/stop、trigger、dependency、timeout、retry、exception、watermark、recovery 证据。
- [ ] stop hook 异常不能阻止其他 owned workers 停止。
- [ ] startup rollback 保留主异常并逐 worker 记录结果。
- [ ] ownership 明确；非 owner 不得停止既有 worker。
- [ ] retry 有界且只用于可重试/幂等操作。
- [ ] lease/heartbeat/recovery 有实际测试。
- [ ] 交易 Worker READY 前必须完成账本对账。
- [ ] Ubuntu/Windows Runner 实际执行测试并保留日志/exit code。

**当前结论：P0-04 进行中。**


## 7. 追加核验：ops / EastMoney / AlertEngine

### 7.1 ops Redis/Mongo supervisor

backend/stock_analysis/ops.py 已进一步核对：
- AUTO_RETRY_BASE=60s、AUTO_RETRY_MAX=3600s；_ensure_worker 对 Redis/Mongo 拉起失败采用 60/120/240... 秒指数退避，上限 1 小时，并记录 fails/next_try/last_msg。
- _supervisor_loop 周期调用 ensure_services，异常 catch/log 后继续；等待使用 stop Event。
- start_supervisor 幂等；stop_supervisor(timeout) join 后按 thread alive 返回 bool。
- 每个服务自动拉起使用独立 daemon runner thread；_ensure_worker finally 释放 starting 标记。
- 仍需验证进程关闭时 autostart runner 正在执行的竞态、Redis/Mongo start 过程是否可中断、启动线程退出后的资源清理和超时后服务所有权。

### 7.2 EastMoney position auto-sync

backend/stock_analysis/em_sync.py：
- 默认 60 秒周期；只在交易时段、客户端窗口存在且 GUI 非 busy 时执行。
- 快速同步失败会尝试 reanchor=True 一次；第二次失败记录 last_ok=false/last_msg，下一轮再试。
- 没有指数退避；客户端未启动或 GUI busy 时静默跳过。
- stop Event + join(timeout)，Supervisor 将 stop timeout 限制为 5 秒。
- 该线程读取/同步持仓与资金快照，不是券商成交确认，也不能作为 internal Fill 的直接来源。
- 风险：正在执行的 GUI/OCR 调用可能超过 stop timeout；超时后 thread 仍存活但 Supervisor 继续关闭其他服务，必须将 stop result 标为 incomplete，且不得清除 ownership。

### 7.3 AlertEngine

backend/stock_analysis/alerts.py：
- start 时恢复持久化去重状态和近期预警；start 幂等，stop Event + join(timeout)。
- loop 捕获扫描异常并保存 traceback；非交易时段按扫描周期等待，盘中按节点/配置等待。
- 预警持久化失败会 log 且不影响推送；这对 alert stream 可接受，但不能套用到交易 ledger write。
- 手动 scan async 使用独立 daemon thread，未纳入主 worker handle/stop join；需确认 shutdown 时是否可能继续写 recent_alert。

### 7.4 更新后的判断

ops 的服务拉起已有指数退避，不应在总表误记为“无退避”；EastMoney position sync 是固定周期 + 单次 reanchor retry；AlertEngine 有异常捕获和状态恢复，但异步手动扫描 thread 没有 retained handle。上述 worker 仍未经过真实 Windows runner 执行故障测试。


## 8. 2026-12-19 追加核验：V2 Backtest Worker 任务租约与恢复边界

依据当前 main 的 `backend/strategy_v2/application/backtest_worker.py` 与 `backend/strategy_v2/infrastructure/backtest_job_repository.py` 逐方法核对。此 Worker 是独立 CLI 进程，不由 ASGI `worker_supervisor` 管理；不得把它算作主 Supervisor 已覆盖的生命周期。

### 8.1 已确认机制

- CLI 参数：默认 poll 2 秒、lease 300 秒；poll 最低 0.2 秒，lease 范围 5–3600 秒；`--once` 可单次处理后退出。DB 路径分别读取 `STRATEGY_V2_DB_PATH` 与 `V1_MARKET_DB_PATH`。
- `claim_next` 使用 `BEGIN IMMEDIATE`，领取 queued job 或 lease 已过期的 running job；attempt_count 达 max_attempts 时转 failed；每次 claim 写 append-only job event。
- job 具有唯一 run_id/idempotency_key、request_hash、attempt_count/max_attempts、lease_owner/lease_expires_at；默认最多 3 次尝试。
- heartbeat 间隔为 lease_seconds/3，限制在 2–30 秒；heartbeat 由独立 daemon thread 执行。
- `assert_lease` 在回测运行检查点校验 running 状态、owner 和 expiry；`finish` / `fail_or_retry` 也会在事务内拒绝过期或非 owner 写入。
- 运行抛错时先查询 BacktestRun 是否已到终态；若已终态则只补写 job finish，避免重复执行。若 run 已创建但非终态，自动重放被禁止，job 进入不可重试失败路径。
- `fail_or_retry` 依据 retryable 与 attempt_count 决定回 queued 或 failed，并写 job event；lease 过期可由后续 claim 接管。

### 8.2 已发现的生命周期风险/未证明事项

1. heartbeat 捕获 `BacktestJobConflict` 会设置 `lease_lost`；其他 heartbeat exception 仅 log，不设置 lease_lost。后续 `lease_guard` 会再次检查 DB lease，但在两次 guard 之间正在执行的长任务是否能及时停止，取决于 BacktestRunService 检查点密度，必须做 lease loss fault injection。
2. heartbeat thread 在 finally 中 `join(timeout=2)`；没有检查 join 后 thread 是否仍存活，也没有把 heartbeat 未退出作为 worker job 的显式不健康结果。
3. CLI 主循环没有 stop Event / signal handler / graceful shutdown protocol；正常外部终止依赖进程退出和 lease expiry 接管。需要验证终止时 run 是否已提交、是否产生非终态 run、后续 claim 是否正确阻止重复记账。
4. Worker 独立于 ASGI Supervisor，缺统一进程 ownership、健康报告、RECOVERING/Guard scope 和启动前账户/订单/Fill 对账；Backtest job lease 不能替代 Paper/交易账本 Execution Guard。
5. `fail_or_retry` 的 retryable 分类由 worker 对 ValueError/TypeError/AccountError/SuiteRepositoryError/BacktestRunConflict 等异常作区分；需逐类确认数据库不可用、lease loss、策略数据冲突、非终态 run 等异常不会被错误地重试。
6. 任务租约过期后允许 claim 接管，但需证明旧 Worker 在所有 side-effect checkpoint 前后均被 fencing；只在特定 lease_guard 调用点检查，不足以自动证明整个回测过程无 stale-owner side effect。

### 8.3 新增整改任务与风险需求映射

- **RQ-06 / P0-04：** 将独立 CLI Worker 纳入 Worker Registry/运行清单；增加 stop signal、heartbeat thread join outcome、lease lost 状态、last-success watermark 和结构化 job health。
- **RQ-05 / P0-04：** job lease 与交易 Execution Guard 分层；lease 失效或 reconciliation mismatch 必须阻断后续风险增加操作，不能把 job lease 当账户级安全状态。
- **RQ-09 / P0-03：** Paper order/fill worker 与 Backtest job worker 分开建调用图，不能因 backtest worker 有 lease 就推断 Paper execution worker 已接通。
- **RQ-04 / P2-04：** 回测运行非终态崩溃、终态已提交但 queue ack 丢失、lease expiry、stale owner、duplicate claim 需要 V1/V2 golden-vector 与账本一致性测试。

### 8.4 当前结论

V2 Backtest Worker 具备数据库租约、heartbeat、终态 reconciliation 和有限重试；同时存在 heartbeat 非冲突异常未立即 fencing、join 超时未报告、缺少 graceful stop/统一 Guard 等待验证点。以上为源码静态发现，尚无真实 Runner 故障注入日志。P0-04 继续进行中。
