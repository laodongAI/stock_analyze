# V2 多标的可转债历史回测设计

> 状态：设计冻结前审查稿（2026-12-23）。当前 V2 Runner 明确只支持单标的；本文定义多标的功能的安全实施边界。本文不是“删除单标的限制即可”的变更授权。

## 1. 当前实现审计结论

已核对以下实现：

- `frontend/src/views/StrategyV2WorkbenchView.vue`：V2 历史预检与回测提交均使用一个 `preflightCode` / `code`。
- `frontend/src/modules/strategy-v2/api.ts`：`enqueueStrategyBacktest` 的请求契约只接受 `code: string`。
- `backend/strategy_v2/application/backtest_submission.py`：任务 payload 规范化为单个 `code`。
- `backend/strategy_v2/application/backtest_run_service.py`：只对单个代码调用 V1 preflight 和 `V1BacktestContextBuilder.build(bond_code=...)`；上下文校验要求每条 context.symbol 等于该单一代码，并要求 Bar 时间严格递增。
- `backend/strategy_v2/application/backtest_runner.py`：显式拒绝多 symbol，错误为“当前历史 Runner 仅支持单一可转债标的；多标的组合账本尚未验收”。
- `V1BacktestContextBuilder` 对每个代码逐 Bar 生成 PIT features、风险状态和下一可执行 Bar；`BuiltBacktestInputs.future_bars_by_timestamp` 现为按时间戳聚合的 future bars。
- 当前 Runner 在单标的下按 Bar 更新账户风险状态、记录账户状态快照、处理订单/Fill、重建 FIFO，并生成组合报告。它不是简单地把多个单券报告相加。

因此：当前页面必须继续标注“V2 单券回测”。在下述批量账户语义与测试通过前，不得把代码数组传给单标的 Runner，也不得移除 Runner 的多 symbol 拒绝条件。

## 2. 目标与首期范围

首期新增 **固定标的池组合回测**：

- 用户可从在市/历史退市档案搜索，手动多选、全选当前筛选结果、载入固定自选池或保存池。
- 首期组合上限建议 10 只；后端强制上限，不信任前端。
- 固定池成员在提交时固化为不可变 universe snapshot：成员代码、来源（manual/watchlist/saved_pool）、创建时间、内容 SHA256、选择规则/筛选条件（若有）、用户确认的样本含义。
- 运行期间只能使用服务端 V1 历史行情、历史债券档案、历史正股映射和 PIT 特征；客户端不得提交 contexts/features/future bars。
- 所有成员共享一个 Paper Backtest account、一个 starting_cash、同一费用/滑点/成交参与率、同一个策略套餐/版本快照。
- 结果必须同时提供组合级指标与按债券分组的归因，不能把 N 个独立账户的收益简单相加。

暂不在首期开放：

- 动态历史条件选债（每个历史交易日按当时可见字段重建候选集）；
- 当前自选池直接回填历史日期；
- 跨标的排序/Top-N 的策略选债 AST 语义（需单独实现横截面 Selector）；
- 不同周期混合的组合 Runner；
- 实盘或真实券商执行。

## 3. API 契约

### 3.1 提交请求

单券模式兼容现有 `code` 字段；组合模式使用互斥的 `universe`：

```json
{
  "universe": {
    "mode": "fixed_snapshot",
    "codes": ["123001", "113001"],
    "source": "saved_pool",
    "source_id": "pool-identifier",
    "snapshot_sha256": "sha256...",
    "selection_as_of": "2026-12-23T15:00:00+08:00",
    "sample_semantics": "fixed_members_not_historical_dynamic_selection"
  },
  "timeframe": "5m",
  "start": "2026-01-01T09:30:00+08:00",
  "end": "2026-06-30T15:00:00+08:00",
  "account_name": "portfolio-backtest",
  "starting_cash": 100000,
  "window_type": "in_sample",
  "idempotency_key": "..."
}
```

契约要求：

- `code` 与 `universe` 只能提供一个。
- `codes` 必须为 1–10 个唯一、规范的六位可转债代码；禁止股票代码或重复项。
- 服务端重新校验所有成员在历史区间内的数据覆盖、上市/退市有效期、正股映射和数据质量。
- universe snapshot hash 必须绑定入队 payload、run request、report 和 decision evidence。
- 幂等键必须包含 run 的完整 universe digest；相同 key 不同 universe 或参数必须冲突。
- 客户端不能指定行情、特征、未来 Bar 或 PIT stock mapping。

### 3.2 多标的预检

新增批量只读预检，按代码分别返回：

- historical bond profile / listing / delist coverage；
- 5m/15m/30m/60m/1d Bar 覆盖、首末时间、缺口、重复时间戳；
- PIT bond→stock mapping 覆盖和映射冲突；
- feature warmup、as_of、closed_bar、source_revision、quality；
- 每只债券可执行状态与阻断码。

组合预检必须返回总体结果：全部可用、部分可用但被显式排除、或整体阻断。默认严格模式：任一成员缺少必需证据则阻断；只有用户明确选择“排除不可用成员”并把排除原因写入快照时，才允许按剩余成员运行。不得静默删券。

## 4. Context Builder 设计

新增 `build_many(codes, ...)`，内部仍复用单券 PIT builder，首期可按代码顺序构建，但必须：

1. 每只债券使用相同 run_id、snapshot_id、timeframe、start/end。
2. 每条 context 的 symbol、bar_timestamp、as_of、closed_bar、source_revision 必须逐条核验。
3. 对每只债券独立验证时间严格递增；不能用全局严格递增校验，因为多个 symbol 可以共享同一时间戳。
4. context 唯一键为 `(symbol, timeframe, bar_timestamp, strategy_version)`。
5. future execution bar 唯一键为 `(symbol, timeframe, bar_timestamp)`；禁止只按 timestamp 取到其他债券的下一根 Bar。
6. 合并 provenance 时保留 per-symbol data source、profile mapping source、coverage、feature revision、缺失与排除原因。
7. 若同一代码同一时间戳出现不同内容或不同 revision，拒绝构建，不做“最后写入胜出”。

## 5. Portfolio Runner 必须改为时间戳批处理

**不能简单删除 `len(symbols) != 1` 的 guard。** 当前单 Bar 循环每个 context 都更新账户快照；多个 symbol 同一 timestamp 若仍逐条处理，会产生不完整持仓估值、重复 as_of snapshot 和 symbol 顺序偏差。

目标流程：

1. 将 contexts 按 `bar_timestamp` 分组，组内按 symbol 稳定排序。
2. 对每个时间戳批次，先收齐当时所有可用 symbol 的 completed Bar 与可信价格标记。
3. 对当前账户所有持仓逐一确认 mark 的 timestamp、source_revision、price_basis。持仓缺少当前时点 mark 时，组合市值/净值标记为 UNKNOWN；禁止用旧价伪装当前净值。
4. 先基于同一时点的市场输入生成候选决策，再统一做组合风险/资金分配。不得因字母排序先处理某只债券而抢占全部现金。
5. 资金分配需确定性、可审计：明确 selection rank、每债券仓位上限、组合总敞口、单笔 2% 风险预算、在途冻结资金、参与率与费用滑点；保留每只债券被分配/拒绝的理由。
6. 每个 symbol 只接收自身下一根可执行 completed Bar；不得跨 symbol 串用 future bars。
7. 同一 timestamp 批次处理完成后，每个账户仅写一份组合级 equity snapshot；同 timestamp 各 symbol 的决策、委托和成交分别写入，组合净值不得重复计数。
8. 同一账户的资金预留、订单状态、Fill、FIFO lots、风险状态在单个事务边界内保持一致；并发执行时有账户级锁/CAS。
9. 缺失行情、停牌、退市或数据质量恶化时，逐 symbol 降级并明确禁止风险增加；持仓退出策略不得使用未验证价格。
10. run 恢复必须从已持久化批次游标、订单、Fill、资金冻结和 equity snapshot 对账；不能重复执行已提交批次。

## 6. 横截面选债与固定池的区别

- 固定池：用户明确选择的代码集；策略在每只代码上评估信号，组合风险层统一分配资金。
- 历史条件池：每个交易日只使用当时可见的历史数据重新筛选；必须持久化每日 candidate universe snapshot。
- 策略 Top-N：需要横截面 selector 对同一 timestamp 的候选因子统一归一化、评分、排序和 tie-break；不能将 selection AST 对单只债券逐一返回 true 当成 Top-N。
- 当前自选池：只能作为当前研究样本；用于历史回测时必须显式标注“固定成员历史模拟”，不可宣称无幸存者偏差。

## 7. 报告结构

组合报告至少包括：

- portfolio equity curve、daily return、max drawdown、exposure/cash/frozen cash；
- trade count、win rate、profit factor、fee/slippage、turnover；
- 每债券的 fills、FIFO round trips、realized/unrealized PnL、MFE/MAE、贡献度；
- 每时间戳 decision batch、selected/excluded candidates、risk allocation、rejection reasons；
- universe snapshot digest、策略套餐/四类策略版本 hash、市场数据 provenance；
- 缺失 Bar、停牌/退市、历史映射、数据质量阻断及人工排除；
- 报告可重放，run_id + universe snapshot + suite snapshot + market data revisions 不变时输出一致。

## 8. 必须测试的验收矩阵

| 类别 | 测试 |
|---|---|
| Universe | 1/2/10 只；11 只拒绝；重复/非法代码拒绝；空池拒绝；固定池 digest 变化触发幂等冲突 |
| PIT | 上市前/退市后拒绝；历史正股映射只用 as_of；不得读当前 mutable profile；缺失历史 mapping fail-closed |
| 时间对齐 | 两债相同 timestamp；不同交易日历/停牌缺 Bar；重复 Bar；乱序 Bar；各 symbol warmup 不同 |
| Future Bar | 每个 signal 只匹配自身下一根完成 Bar；绝不拿其他 symbol Bar；无下一根时不成交 |
| 组合风险 | 同时买入竞争资金；排序确定；资金预留并发；单债集中度/总敞口/2% 风险预算；未知 mark 禁止风险增加 |
| Ledger | 多债券部分成交、撤单、冻结/释放、FIFO、同账户多 symbol、费用和滑点、重复/乱序 Fill |
| Equity | 同 timestamp 只产生一份组合 snapshot；缺失任一持仓 mark 时 quality=unknown；不会重复计算净值 |
| Recovery | 在批次事务前/后崩溃、commit 后响应丢失、Worker lease 丢失、重启恢复不重复下单/成交 |
| Report | portfolio + per-symbol 归因；universe/strategy/data digest 完整；相同输入可重复生成相同结果 |

## 9. 实施顺序与门禁

1. 先补齐 Builder 的 per-symbol PIT contract 和 `build_many` 测试，不改 Runner。
2. 为 Runner 抽取单 timestamp batch processor；保持单券路径结果 parity。
3. 增加多 symbol mark collection、组合风险 allocation 和单 timestamp equity snapshot。
4. 将下一可执行 Bar 索引改为 `(symbol, signal_timestamp)`。
5. 增加账户级并发/事务/恢复测试。
6. 扩展 Submission/Job/Worker/API 到固定 universe snapshot。
7. 增加批量 preflight API。
8. 最后才开放 V2 UI 多选固定池；历史条件池与 Top-N 另立阶段。
9. 先运行新增定向测试，再运行 V2 Backtest 全部测试、Paper ledger/FIFO/并发恢复测试；所有本地验收由用户 Windows 环境执行或提供日志。Actions 不触发。

## 10. 当前安全门禁

在上述测试全部通过前：

- V2 formal backtest 继续只允许一个 code。
- 页面明确显示“单券模式”，不要给 V2 任务提交接口传 codes。
- 组合/多选只在已有 V1 组合回测能力中使用，并明确其引擎/成交语义，不得宣称与 V2 Runner 等价。
- 研究回测不等于生产策略审批，任何不通过 parity/risk gate 的策略仍禁止自动 Paper 或真实交易。
