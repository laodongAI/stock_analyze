# 账户快照与统一决策运行时接入

日期：2026-12-18  
基线：main  
状态：回测运行时已接入；实时模拟由 UnifiedExecutionEngine 从 paper ledger 构造账户快照；调用方必须提供稳定 Bar 序号。尚未完成 FIFO lot、持久化净值曲线及本机运行验收。

## 1. DecisionContext

新增字段：

- account_id：当前模拟账户身份；
- account_state_snapshot：不可变 AccountStateSnapshot；
- bar_index：同一标的/周期已完成 Bar 序列中的稳定递增序号。

新增仓位前必须验证：

1. 快照存在，且 account_id 与上下文完全一致；
2. 快照 as_of 与决策 as_of 完全一致；
3. 当前标的持仓数量、可用资金与决策上下文一致；
4. 快照 can_increase_risk=true，可信 mark、净值回撤及曲线 revision 均完整。

任一检查失败，BUY 返回 ACCOUNT_STATE_NOT_READY 或对应状态错误。卖出和减仓路径不要求账户快照通过，因此账户快照缺失不会封锁已有持仓退出；硬止损 MAX_TRADE_LOSS_EXIT 也不经过普通 Bar 确认。

## 2. BacktestRunner

BacktestRunner 每个已完成 Bar：

- 从 V2 paper ledger 读取现金、冻结资金和持仓；
- 使用当前 as-of Bar 更新本标的 mark；
- 为持仓构造有来源、source_revision、price_basis 和时间戳的 mark；
- 从同一顺序账本和 V2 持久化账户净值曲线计算当前回撤；
- 构造 AccountStateSnapshot，并把 account_id、snapshot、bar_index 注入 DecisionContext。

历史回测当前只支持单一可转债标的。持有其他标的但没有同一 as_of 可信 mark 时，快照降级并禁止新增风险。

历史回测的 equity_curve_revision 现由 append-only V2 账户净值快照生成的 SHA-256 revision 提供。实时模拟上下文生产方尚未接入该净值快照写入路径。

## 3. StrategyRuntime 信号状态

StrategyRuntime 默认将 SQLiteBarSignalStateRepository 指向策略仓储使用的 V2 数据库。每个信号状态按：

execution_mode + account_id + run_id + strategy asset_id + 精确 version + symbol + timeframe + signal kind

隔离。策略版本 metadata 可声明：

```json
{
  "bar_signal_policy": {
    "confirm_bars": 2,
    "cooldown_bars": 3
  }
}
```

未声明时默认 confirm_bars=1、cooldown_bars=0，保持单 Bar 信号语义。运行时按已完成 Bar 的稳定 bar_index 推进状态；FALSE/UNKNOWN 打断连续确认，缺失序号重置连续计数，重复/乱序 Bar 不推进。状态写入新表 strategy_bar_signal_state_v2，通过 SQLite BEGIN IMMEDIATE + expected_revision CAS 持久化；旧无运行作用域表保留但不参与新状态读取。并发 revision 冲突时阻断新增仓位。

表达式策略每个 Bar 都推进 buy/sell 三值状态。原生策略根据统一原生决策 action 推进对应状态；HOLD/其他动作重置候选确认。紧急止损退出绕过 cooldown/确认门槛。若 Bar 状态存储不可用或 revision 冲突，BUY fail-closed；SELL 采用 exit-bypass，避免状态仓储故障阻断退出。卖出委托不要求信号 Bar 的 bond_price，成交价格仍由后续可执行 Bar 决定。

## 4. 尚未完成与限制

- 实时模拟的上下文生产方必须提供 account_state_snapshot、account_id 和 bar_index；缺失账户快照会阻止 BUY，不影响必要退出。
- 实时账户净值曲线和持久化回撤 revision 尚未接入，因此没有可靠曲线证据时实时 BUY 应保持关闭。
- 当前持仓快照浮盈亏仍是平均成本毛浮盈亏，不是 FIFO lot 费用后净盈亏。
- 尚未建立逐笔 FIFO lot 开仓时间、入场费用分摊、卖出分配和已实现盈亏审计链。
- 尚未执行 pytest、前端构建、Actions 或 Windows 本机回归；本文记录的是代码接入与静态审查，不是运行验收。

## 5. 下一阶段

1. 增加 paper_position_lots 与 fill-lot allocation，提供 FIFO 开仓时间和费用分摊，并从历史 fills 可重复重建。
2. 建立 append-only account equity snapshots，持久化每个 as_of 的净值、峰值、回撤和数据质量，替代临时 revision。
3. 将账户快照构建器接入实时模拟上下文生产方，明确 mark 源、价格口径、最大延迟和恢复策略。
4. 对连续确认/cooldown 完成跨进程并发、重启恢复、重复 Bar、缺失 Bar、版本隔离和回放 fingerprint 测试。
5. 以上证据通过后再按 selection/buy/sell/risk 开放特征。


## 5. 风险预审的账户证据门禁

BacktestRunner 现在为每个 Bar 统计 AccountStateSnapshot readiness 和持久化 equity-curve readiness，并在报告中写入 account_state_evidence_schema_version=1、净值曲线 revision 和 FIFO lot reconciliation。

RiskReviewService 的服务端预审增加强制检查：

- 每个样本 Bar 都必须有可信账户快照，降级快照数量必须为 0；
- 每个样本 Bar 都必须有可信净值/回撤快照，且曲线 revision 必须是 SHA-256；
- FIFO lot 与 paper_positions 必须对平；
- 旧报告缺少上述证据版本或字段时，风险预审会阻断，不按“未提供即通过”处理。

必要退出的运行时旁路仍保留；但历史回测报告若账户证据不完整，不得发布为通过状态。
