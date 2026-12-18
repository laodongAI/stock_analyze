# FIFO 持仓批次与持久化账户净值曲线

日期：2026-12-18  
基线：main  
状态：V2 paper ledger 已增加 FIFO lots、卖出费用分摊、历史成交回填和 append-only equity snapshots；本轮把 lot 级持仓快照接入 BacktestRunner/UnifiedExecutionEngine。未执行测试或本机数据库迁移。

## 1. FIFO lots

新增表：

- paper_position_lots：每笔 BUY fill 对应一个独立 lot，记录 source_fill_id、opened_at、execution_sequence、original_quantity、remaining_quantity 和 unit_cost。
- paper_fill_lot_allocations：每笔 SELL fill 对各 FIFO lot 的数量、入场成本、卖出费用和已实现盈亏分配。

成本口径：

- 买入 lot 的 unit_cost = (成交数量 × 成交价 + 买入费用) / 成交数量。
- 卖出按 execution_sequence、opened_at、lot_id 从旧到新分配。
- 卖出费用按本次成交分配数量占比摊入各 lot；最后一个 lot 承接浮点余数，保证分配费用合计等于该笔卖出费用。
- 每个 lot 的 realized_pnl = 分配卖出收入 - 分配卖出费用 - 分配入场成本。

同一订单的多次部分成交各自形成独立 fill；部分卖出可以跨多个 lot。fill 幂等键仍由原有 paper_fills 唯一约束负责，FIFO 分配与 fill 记录处于同一 SQLite 事务。

FIFO allocation 记录禁止 UPDATE/DELETE。Lot 的身份、开仓时间和单位成本不可变；remaining_quantity 只允许减少，禁止删除 lot。

## 2. 历史数据迁移

初始化时在同一 schema transaction 中创建 FIFO 表，并在 FIFO lot 表为空时按历史 fill 的 execution_sequence/rowid 顺序回放旧成交：

- BUY fill 重建 lot 和含入场费用的单位成本；
- SELL fill 从已重建的旧 lot FIFO 扣减，并生成费用/盈亏分配；
- 历史 paper_fills 行不改写；
- 新成交序号大于历史 execution_sequence 与 rowid 的最大值，避免旧记录 sequence 为空时新成交排到旧 lot 前面。

如果历史 SELL 数量无法由先前 BUY lots 覆盖，迁移会失败回滚，不伪造 lot 或成本。

新增 list_position_lots、list_fill_lot_allocations 和 reconcile_fifo_lots 供审计读取。原有 paper_positions.average_price 保留兼容，不把 FIFO 新口径静默写回旧平均成本字段。AccountStateSnapshot 逐 lot 保存开仓时间、执行序号、剩余数量、含买入费用单位成本、剩余成本、持有秒数/自然日、市值和浮盈亏；该浮盈亏扣入场费用但未扣未来卖出费用。

## 3. 持久化账户净值曲线

新增 append-only paper_account_equity_snapshots：

- account_id + as_of 唯一；
- 保存 cash、frozen_cash、market_value、equity、peak_equity、drawdown_pct、marks、source_revision、quality_status 和 curve_revision；
- 冻结资金仍属于账户资产，净值按 cash + market_value 计算；
- 同一 as_of、相同输入重复提交幂等返回；同一 as_of 输入不同则冲突；
- 时间倒退被拒绝；
- 缺少任一持仓可信 mark 时，market_value/equity/drawdown 保持 UNKNOWN，快照标记 degraded，不用零值填补；
- curve_revision 是规范化快照内容的 SHA-256。

BacktestRunner 已改为逐 Bar 写入账户净值快照，并把持久化 drawdown、curve_revision 和 FIFO lots 用于 AccountStateSnapshot 与风险门禁。UnifiedExecutionEngine paper 模式也读取 FIFO lots；lot 数量不平、缺失或孤立时 FIFO PnL 为 UNKNOWN，can_increase_risk=false。UnifiedExecutionEngine 的 paper 模式已在每个完成 Bar 写入账户净值快照；缺失持仓 mark、快照冲突或存储失败会使曲线质量降级并阻止新增风险。其他直接调用 StrategyRuntime 的入口仍须自行提供账户快照。

## 4. 未完成事项

- FIFO lots 尚未运行真实 SQLite 迁移或本机回归；新增测试代码覆盖部分成交、多 lot 卖出、费用分摊、历史回填、序号延续和净值曲线幂等。
- 需要把 FIFO 已实现盈亏与 V1 trade_reconstructor、现有 review report 的 realized PnL 口径做同输入对照。
- 当前 AccountStateSnapshot.unrealized_pnl_gross 仍按 paper_positions.average_price 计算；后续需提供 FIFO lot 级未实现盈亏并明确是否含费用。
- 实时账户净值快照写入与账户上下文生产方集成尚未完成。
- 不声称 pytest、构建、Actions 或 Windows 回归通过。


## 5. FIFO lot 级快照（2026-12-19）

非零持仓必须满足 FIFO lots 剩余数量合计等于 paper_positions 数量。lot 的 opened_at 不得晚于 as_of；重复身份、孤立 lot、缺失 source_fill_id 或无效数量/成本均阻断新增风险。持有时长使用自然日小数，交易日持有时长须另行绑定版本化日历。当前只完成代码与测试定义，未运行测试或数据库迁移。
