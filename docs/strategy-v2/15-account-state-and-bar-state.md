# 账户状态快照与跨 Bar 信号状态机

日期：2026-12-18  
基线：main 上的 V1/V2 独立数据库架构  
状态：领域契约与 SQLite CAS 状态仓储已实现；尚未接入统一运行时风险门禁，也未执行测试。

## 1. AccountStateSnapshot

新增 domain/account_state.py，使用不可变 dataclass 建立账户 as-of 快照：

- 账户现金、冻结现金、可用现金；
- 每个持仓的数量、冻结数量、平均成本；
- 同一 as_of 之前、来源/版本/价格口径完整且未过期的 mark；
- 持仓毛浮盈亏、组合净值和总敞口；
- 数据质量、缺失字段、source_revision、snapshot_id；
- can_increase_risk。

安全语义：

1. 任一非零持仓缺少可信 mark、mark 晚于 as_of 或超过新鲜度上限，快照降级，equity/gross_exposure/unrealized_pnl 均为 UNKNOWN，can_increase_risk=false。
2. 当前 V2 paper_positions 只有 average_price，没有 FIFO lot 开仓时间与逐笔费用分摊。本快照的 unrealized_pnl_gross 明确是按现有平均成本计算的毛浮盈亏，不冒充 FIFO 净盈亏。
3. 当前没有账户净值历史曲线，portfolio_drawdown_pct 保持 UNKNOWN，不从单笔持仓亏损推导组合回撤。
4. 快照构建是纯函数，不合并 V1/V2 DB，也不写账户账本；调用方需提供同 as_of 的行情 mark。

## 2. 连续 Bar 确认与 cooldown

新增 domain/bar_signal_state.py：

- 状态身份由 execution_mode + account_id + run_id 构成 scope_id，再与 strategy_id + strategy_version + symbol + timeframe + signal_key 隔离；
- 只处理已完成 Bar，调用方提供稳定递增 bar_index；
- TRUE 连续达到 confirm_bars 才触发；
- FALSE 或 UNKNOWN 会打断连续确认；
- bar_index 不连续时重置确认计数，避免把缺失 Bar 当作连续；
- 触发后 cooldown_bars 个后续已处理 Bar 不再累计确认；
- 相同时间戳重复 Bar 幂等忽略，乱序 Bar 不回退状态；
- 状态是不可变值对象，便于历史回放逐 Bar 重建。

这里不以 wall-clock 时间差判断 Bar 连续性，避免把午休等交易时段间隔误判为缺失 Bar；bar_index 必须来自同一标的/周期的稳定 Bar 序列。

## 3. 持久化与并发

新增 infrastructure/bar_signal_state_repository.py，写入 V2 strategy_v2.db 的 strategy_bar_signal_state：

- 新表 strategy_bar_signal_state_v2 的主键隔离 scope_id、策略精确版本、标的、周期和信号；旧 strategy_bar_signal_state 表保留，不删除、不混入新运行作用域；
- JSON 状态保留连续计数、cooldown、最后 Bar 时间戳/index 和上次三值结果；
- save 使用 BEGIN IMMEDIATE + expected_revision CAS，防止多 worker 并发覆盖；
- 不写 V1 store.db，不与 paper account ledger 合表。

## 4. 尚未完成的运行时接入

本次只建立领域契约与持久化边界，尚未把 AccountStateSnapshot 注入 DecisionContext / risk_policy，也未将 BarSignalState 接到 StrategyRuntime 的 buy/sell 信号出口。不能据此宣称账户风险快照或 cooldown 已在实盘模拟执行中生效。

下一步：
1. 将账户快照纳入统一运行上下文，风险新增仓位必须检查 can_increase_risk；退出/减仓通道不得被缺失快照误封。
2. 把状态仓储注入 StrategyRuntime/UnifiedExecutionEngine，使用稳定 bar_index 和幂等键推进状态。
3. 增加跨进程并发、重启恢复、历史回放相同 fingerprint 和策略版本隔离测试。
4. 补 FIFO lot/费用口径、mark 质量报告、账户净值历史与组合回撤契约。
5. 全部证据验证前不开放给四类策略构建器。


新增测试代码覆盖：
- 两个独立 repository 实例的恢复读取与 stale revision 写入拒绝；
- 同一 Bar 序列重复回放得到相同状态和触发轨迹；
- account/run scope 隔离。

这些是自动化测试代码，不代表已执行多进程压力测试或本机重启回归。
