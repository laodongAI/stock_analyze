# P0-03 执行入口核查 · 2026-12-19

基线 cdb86c49，Windows 当前工作区。运行 python scripts/audit_p0_callers.py 重建[逐行检索](symbols.txt)和[调用矩阵](calls.csv)。矩阵列出文件、作用域、行号与实参。tests 为测试，定义和同名调用保留供复核。范围为 rg 默认可见 Python 文件。AST 识别直接调用和字面量 getattr，别名、动态绑定及外部调用仍需人工核验。

## Fusion Paper

HTTP 位于 backend/api/v1/routers/backtest.py。FusionPaperExecutionService 经 LegacyFusionPaperExecutionGateway 同名转发至注入模块。仓储实现在 backend/infrastructure/repositories/fusion_paper_ledger.py。各 HTTP 请求无共享事务，未见 service 自动重试或统一 ExecutionGuard。

|Router 行及参数|Service → Gateway|副作用与边界|
|---|---|---|
|771 body|evaluate_candidate → select_approved_variant + record_paper_event|按快照、账户、策略与审批运行注入 policy，写 signal 或 risk_reject。Gateway.evaluate_live_candidate 仅见转发定义|
|786 body|approve_variant → approve_live_variant|更新审批，需单独审查 force|
|794 body|record_event → record_paper_event|直接记事件，不能证明成交|
|857 策略、版本、市场|select_variant → select_approved_variant|读审批|
|866 body|open_position → open_paper_position|查审批和已有仓位，直接开仓，绕开排队撮合|
|877 body|enqueue_exit_order → enqueue_paper_exit_order|SELL 在 BEGIN IMMEDIATE 内校验可卖余量，扣除 pending 占用|
|888 body|close_position → close_paper_position|按 open 状态直接平仓，绕开 SELL 队列|
|978 委托、原因|cancel_order → cancel_paper_order|pending → cancelled|
|1000 body|enqueue_order → enqueue_paper_order|BUY 校验审批、时间与整手，不强制先调 evaluate_candidate|
|1011 body|apply_fill → apply_paper_fill|按委托与 Bar 写成交，需独立核对报价来源|

Worker 经 stock_analysis/fusion_paper_engine.py 的 scan、exits、match_orders 回调进入 application/services/fusion_paper_workers.py，直接使用 worker gateway 的 fusion_live 仓储。

|阶段|持久化及恢复|
|---|---|
|扫描 252–310|风险拒绝记 risk_reject。通过后复核审批 → BUY 和 created 事件同事务提交 → 另写 signal。signal_key 含策略、版本、代码、市场、组合、仓位与信号时间。失败记 warning，已有 pending 或 idempotent_reuse 跳过补写|
|退出 579–590|检查 pending → SELL → 单独写事件，存在类似窗口，尚未注入故障|
|撮合 329–444|先过期，再读最多 200 个 pending。按末次成交 Bar 和 no_fill 时间集合过滤。无成交写 fusion_paper_no_fill，不增加 Fill。BUY 和 SELL 分别调用 apply_paper_fill 和 apply_paper_exit_fill|
|部分及全部|成交事务写 fill、仓位、累计成交量及订单事件。部分仍 pending，满量 filled。买入累积成本和费用，卖出分摊成本并结算损益|
|终止及重启|到期 expired，撤销 cancelled。重扫 pending 可继续撮合，未证明启动前完成资金、持仓和证据对账|

故障复现见 tests/test_fusion_paper_engine.py 的 test_scanner_recovers_signal_after_event_write_failure。内存触发器仅阻断 signal，回滚失败事务，移除触发器后重扫。实测 1 单 0 信号，缺失时明确 xfail。后续应验证订单与信号原子提交或可幂等恢复，并核对失败连接的事务清理。

## V2 Paper

|Repository 方法|已确认的非测试调用与参数|账本影响|
|---|---|---|
|initialize|构造器 33，app/strategy_v2_composition.py 与 backtest_run_service.py 构造|初始化 schema|
|create_account|strategy_v2.py 851 请求体，backtest_runner.py 209 名称和起始资金|创建账户|
|submit_order|unified_engine.py process_bar 272，决策、账户、快照、数量和预留价|创建订单及预留，幂等键含 run、标的、周期、Bar、策略版本和信号|
|record_fill|_process_order_bar 197，执行模型成交|更新成交、账户、仓位与 FIFO|
|mark_order_bar_processed|186、202，订单和 Bar 时间|更新进度，与成交分次调用|
|expire_order|169、188、204，订单及过期原因|终止并释放预留|
|cancel_order|未发现 V2 生产直调，Manual、Fusion、V1 同名调用已排除|撤销和释放预留|
|record_equity_snapshot|backtest_runner 303、unified_engine 105，账户与估值上下文|落权益快照|
|reconcile_account / reconcile_fifo_lots|runner 465–466，前者另有 Router 869，按账户|核对账户与批次|

BacktestRunner 122 构造 UnifiedExecutionEngine，367 调 process_bar。RealtimePaperAdapter 在 backend 仅见定义，不能据此确认在线自动交易。外部成交候选证据与内部 record_fill 分开。待核对动态调用、脚本及各方法事务故障覆盖。
