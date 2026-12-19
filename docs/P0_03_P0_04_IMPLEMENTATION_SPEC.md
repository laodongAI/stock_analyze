# P0-03 / P0-04 后续整改实施规格（静态审计阶段）

> 基线：main 当前已读取的源码与审计报告。本文只冻结实施任务与验收规格；不代表已修改交易逻辑或通过测试。实际实现前必须再次核对 main 文件与符号，避免按过期行号施工。

## 1. Fusion Paper 执行命令与 API 路由完整映射

### FP-MAP-01：命令入口清点
- 目标模块：`stock_analysis/fusion_paper_execution_service.py`（以当前仓库实际路径/类定义为准）、Fusion Paper Router（若存在）、`backend/app/worker_supervisor.py`、Fusion Paper Engine/Runtime、Worker Service、Legacy Gateway。
- 方法清单：ExecutionService 的全部 public methods；Gateway 的全部 public methods；每个方法的所有调用点；所有 FastAPI route、startup hook、worker callback、CLI/script/test caller。
- 输出：逐方法矩阵，字段为 caller file::symbol、调用参数、账户/账本、写入表/Repository method、事务边界、幂等键、风险/审批门禁、异常传播、重试行为、恢复证据。
- 验收：每个 public method 至少有一个明确“有调用方/无调用方（全仓检索证据）”结论；所有 HTTP/worker/CLI 入口均能沿调用链追踪到具体 ledger mutation；不能以代码搜索零结果代替全仓证明。

### FP-MAP-02：订单与成交状态链
- 逐一覆盖 BUY enqueue、SELL enqueue、pending order match、partial fill、full fill、no_fill、cancel、expire、restart recovery。
- 记录 order status 转移、bar watermark、signal/order/fill event、position/cash/fee/PnL 的事务归属。
- 重点验证 signal event 与 BUY order 分两次写入的断裂窗口；写入第二步失败时必须可检测、可修复，不能静默遗失。
- 验收：状态转换表与事务时序图；每个转移有重复调用/异常/重启测试；no_fill 不得被误计为 Fill。

## 2. V2 Paper Repository 全仓调用方清单（FP-07）

### FP07-01：精确符号清点
- Repository：`backend/strategy_v2/infrastructure/paper_account_repository.py::SQLitePaperAccountRepository`。
- 目标方法：`create_account`、`submit_order`、`record_fill`、`cancel_order`、`expire_order`、`mark_order_bar_processed`、`reconcile_account`，并补充同类 public write methods。
- 搜索范围：`backend/`、`tests/`、`scripts/`、CLI/worker、兼容 router、composition root、fixtures。
- 对每个匹配读取完整上下文，区分：直接调用、依赖注入但未调用、测试调用、仅定义、动态/反射调用。
- 当前已直接确认：`backend/api/v1/routers/strategy_v2.py` 通过 composition root 暴露账户创建与只读 reconciliation 相关能力；未在该 Router 发现原生 submit/fill/cancel route。外部 broker evidence ingestion 是 candidate evidence，不是内部 Fill。
- 验收：提交 CSV/Markdown caller matrix；每个方法列出文件、符号、调用类型、参数来源、是否生产路径、账本副作用；对“零调用方”必须附完整仓库 ripgrep/AST 搜索命令与输出。

### FP07-02：Application 边界整改设计
- 不允许 Router 直接调用 repository ledger writes。
- 新增 PaperOrderApplicationService（命名可按现有 application 规范调整），由 composition root 注入；负责账户/策略快照校验、幂等、风险 admission、账户并发预留、订单状态校验和 repository transaction command。
- 外部证据路径必须经过 mapping → review/admission → explicit execution decision；OCR/evidence candidate 不可自动转内部 Fill。
- 验收：Router contract tests、Application service unit tests、repository transaction tests；BUY/SELL、部分成交、重复成交、乱序、撤单/成交竞态、账户资金不足、重启恢复均覆盖。

## 3. Worker 停止竞态、数据断点和恢复

### WK-STOP-01：Supervisor hook ownership
- 文件：`backend/app/worker_supervisor.py`。
- 将立即执行的 rollback tuple 改为延迟 hook descriptors（name/callable/timeout）；每个 hook 独立执行并捕获异常。
- 统一结果：stopped / timeout / raised / unknown；dict/bool 返回值必须经显式 adapter 解析。
- 保留 startup exception 为主异常；rollback errors 附加记录；只有所有 hook 明确 stopped 才释放 ownership。
- 测试文件：扩展 `tests/test_background_lifecycle.py`；补每个 hook 抛错、连续抛错、超时、部分启动失败、重复 stop/start、checkpoint join 超时。

### WK-THREAD-02：未受管线程
- 对 trading calendar refresh、AlertEngine async scan 及其他 ad-hoc daemon thread 保留 handle、stop signal、join timeout、结果状态。
- 不允许 shutdown 返回 all_stopped=true 时仍有 owned thread alive。
- 测试：线程阻塞、stop 时正在写 DB、重复启动、超时后再次 stop。

### WK-DATA-03：Worker watermark
- 对 Market Sync、Data Scope、Terms、Announcements、CB Events、Self Optimization、T+0、AlertEngine、Fusion Paper、Strategy Set Evolution 分别定义 last_attempt/last_success/cursor/as_of/error_count/next_retry。
- watermark 必须与实际持久化副作用一致；不能先推进 cursor 再写业务数据。
- 对分页同步采用“页面数据写入成功后推进 cursor”的事务或可恢复 receipt。
- 验收：中途 kill、provider timeout、DB busy、重复页、乱序页、数据修订、重启恢复测试；恢复后无丢页、无重复业务副作用。

### WK-RECOVER-04：交易 Worker 恢复门禁
- Fusion Paper / Strategy Set Live / V2 Backtest Worker 在重启后区分 thread alive、worker healthy、ledger reconciled、execution ready。
- 交易 Worker 恢复前核对 pending orders、fills、reservations、positions、cash、event/outbox、bar watermark；不一致进入 DEGRADED/SUSPENDED，不得继续撮合。
- V2 Backtest lease 只代表 job ownership，不代表账户账本安全。
- 验收：进程 kill、lease expiry、heartbeat loss、commit response lost、DB lock、stale owner、恢复对账失败/成功场景。

## 4. 实施顺序与硬门禁

1. 完成 FP-MAP-01/FP-MAP-02/FP07-01 静态调用图与 caller matrix。
2. 完成 WK-STOP-01/WK-THREAD-02/WK-DATA-03/WK-RECOVER-04 的状态机与接口设计评审。
3. P0-05 双数据库本地只读审计通过前，不创建新风险表、不改账本 schema、不执行大规模迁移。
4. 先实现 Worker lifecycle safety 与 Fusion Paper stage isolation，再实现 atomic ledger transitions；按独立账本分别迁移，不合并账本语义。
5. V2 Paper 新增 Application service 前，先完成 FP07-01 caller 清单和当前 repository transaction tests 盘点。
6. 每项先加失败复现测试，再改实现；运行定向测试、完整 pytest、前端 typecheck/build、Windows 回归。CI Runner 未真正分配时，测试状态保持阻塞/待本地验收。

## 5. 建议验收命令（在仓库根目录执行）

```powershell
# 全仓符号检索（必须保存完整输出）
rg -n --glob '*.py' 'submit_order|record_fill|cancel_order|expire_order|mark_order_bar_processed|reconcile_account|create_account' backend tests scripts

# Fusion Paper 全部入口/写入符号检索
rg -n --glob '*.py' 'FusionPaperExecutionService|LegacyFusionPaperExecutionGateway|enqueue_paper_order|apply_paper_fill|enqueue_paper_exit_order|apply_paper_exit_fill|record_paper_event' backend stock_analysis server tests scripts

# Worker 生命周期与断点检索
rg -n --glob '*.py' 'Thread\(|join\(|Event\(|last_success|next_run_at|watermark|checkpoint|heartbeat|lease' backend stock_analysis server tests

# 定向测试（按实际新增测试文件名调整）
pytest -q tests/test_background_lifecycle.py
pytest -q tests -k 'fusion_paper or paper_account_repository or worker_lifecycle or recovery'
# 完整验收
pytest -q
cd frontend; npm run typecheck; npm run build
```

命令只定义验收路径，不表示本轮已执行。若项目实际测试脚本/包管理命令不同，以仓库配置为准并在任务记录中注明。
