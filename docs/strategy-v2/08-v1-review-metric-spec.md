# V1 复盘指标迁移基准（Review Metric Baseline）

- 状态：STATIC_AUDIT_COMPLETE / RUNTIME_PARITY_PENDING
- 基准源码：`stock_analysis/strategy_set_review.py`、`stock_analysis/strategy_set_rules.py`
- 基准测试：`tests/test_strategy_set_review.py`
- 目标契约：`backend/strategy_v2/domain/review.py`
- 只读适配器：`backend/strategy_v2/application/legacy_review_adapter.py`
- 本文记录的是当前源码行为，不代表这些算法已被证明在所有市场情形下都合理。

## 1. 常量与版本口径

| 常量 | 当前值 | 语义 |
|---|---:|---|
| `SWING_PCT` | 0.008 | 事后机会/可落袋最低涨幅 0.8% |
| `HORIZON_BARS` | 12 | 应买未买向后观察 12 根 5 分钟 Bar，即最多 60 分钟 |
| `SELL_GAP_PCT` | 0.005 | 最高收益与实际收益至少差 0.5% |
| `NEAR_PCT` | 0.005 | 最高点后允许回落 0.5% 的顶部区域 |
| `NEAR_BARS` | 6 | 最高点后最多检查 6 根 Bar |
| `MAX_ITEMS` | 60 | 每类明细最多保留 60 条 |
| `MAX_MARKS` | 1500 | K 线复盘标点上限 |

参数来自 V1 模块级常量，不是每个策略版本独立配置。V2 应在迁移时把这些参数固化到指标定义版本中，不得只保存“当前默认值”。

## 2. 亏损归因：classify_losses

### 样本范围
- 仅处理 `trade.pnl < 0` 的回合。
- 缺少该债券决策帧时，原因直接为 `other`。
- 有决策帧时使用策略规则参数、入场决策行、持有期数据和离场类型。

### 归因顺序
1. `index_green`：离场类型是指数转绿，或持有期任一决策行 `idx_regime15 == green`。
2. `force_exit`：离场类型是尾盘强平。
3. `kdj_not_bottom`：entry_style 为 `kdj_node/intraday_habit`、入场行未满足 `kdj_at_bottom`，且持有期 J 值低于入场 J。
4. `no_volume`：持有期最高 `vr5` 未达到 `vol_ratio_min`。
5. `stock_weak`：正股近 3 根/当日收益条件走弱，且 `stk_hist15` 未转正；数据缺失只写 note，不直接归因。
6. `fake_breakout`：`ma_breakout` 入场后，持有期 low 跌破入场行 `c15_breakout_high`。
7. `support_failed`：`relative_strength` 入场后，持有期 low 跌破入场行 `c15_low_prev`。
8. `growth_sync`：如果前面没有 `index_green/stock_weak`，补充 `stock_weak`。
9. `missed_sell`：trade.max_gain 非空且至少 0.8%，同时 `max_gain - ret >= 0.5%`。
10. 若没有任何原因，按 stop_loss/max_hold 回退到 `no_rebound/range_exit`，否则 `other`。

同一笔亏损可命中多个原因，第一条为 primary。各原因 trades 数之和可以大于亏损回合数。汇总 pnl 是每个命中原因都计入整笔交易 pnl，因此跨原因求和也会重复计入；不能把原因汇总 pnl 相加当作总亏损。

### 时间语义与待核实点
- 持有期决策行从成交 entry_at 起，至 exit_at 前一根 Bar（减去 `rules.BAR_MINUTES`）止。
- 入场决策行优先使用首阶段 `signal_at`，否则回退到 entry_at 前一根 Bar。
- 本算法观察了持有期数据，属于复盘归因，绝不能作为在线决策输入。
- `trade.max_gain` 的产生口径由执行/回放引擎决定；迁移前须追溯其计算源码和费用口径。
- 对缺失值、持有期为空和 NaN 量比等情况，需以 V1 fixture 固定实际行为，不得擅自改变。

## 3. 应买未买：detect_missed_buys

### 波段识别
- 对每只债券按 `day` 分组；未来窗口不跨交易日。
- 对每个候选收盘价 close[t]，计算其后最多 12 根 Bar 的最高 close；不包含当前 t。
- `forward_max_close / close[t] - 1 >= 0.8%` 且 `mod[t] <= last_entry` 才进入候选。
- 连续满足条件的候选 t 合并成一个 episode，使用该连续区间的第一根作为代表点。
- 当天少于 3 根 Bar 的数据被跳过。

### 排除和分类顺序
1. 在候选时点已持仓，或仍在 BUY signal 的 `order_valid_minutes` 有效期内：计入 captured，不计错失。
2. 不在当天 pool event 监控池：计入 pool/outside，不归因于买入规则。
3. 在监控池内且 t1 信号触发：分类 blocked，优先识别 time/gate，否则回溯仍有效的 blocked event 类别。
4. 在监控池内但 t1 未触发：分类 uncovered，记录未满足必要条件和特征值。

### 统计口径
- `episodes = captured + in_pool + pool.count`。
- `in_pool = blocked.count + uncovered.count`。
- avg_gain 只对 in_pool 机会计算；pool 外机会单独计算。
- 标点只取监控池内的机会；明细最多 60 条、标点最多 1500 条。
- `missed` 是人类可读条件说明，`_failed` 特征值在汇总后不会进入单条 items；条件统计保留中位数/phase 分布。

### 待核实点
- `last_entry` 通过 `rules._hhmm_to_minutes` 转换，必须沿用 V1 时区和交易时段约定。
- pool event 的 day/code 格式必须与 DataFrame day/code 一致。
- held 区间采用 entry_at 和 exit_at 均包含的比较；不得在迁移时擅自改成半开区间。
- BUY signal 的有效期是分钟数，边界为 `at <= t <= at + valid_minutes`。

## 4. 应卖未卖：detect_missed_sells

### 两阶段筛选
1. 初筛：`trade.max_gain >= 0.8%` 且 `trade.max_gain - trade.ret >= 0.5%`。
2. 持有期决策行中找最高 close；重新计算 `close_gain = peak_close / entry_price - 1`。若 close_gain 小于 0.8%，剔除（盘中高点不等于收盘可落袋）。

### 顶部区域
- 从最高 close 后的 Bar 开始，最多检查后续 6 根。
- 若 close 低于 `peak_close * (1 - 0.5%)`，立即终止区域。
- 没有任何区域 Bar：计入 too_fast，不算规则漏掉顶部卖点。
- 区域非空时检查 SELL_REQUIREMENTS：
  - `require_break_prev_low=True`：KDJ top turn、MACD green、break previous 5m low 三项。
  - 否则只检查前两项。
- 某条件在整个区域都未满足，才作为 blocking 条件。
- 所有条件都满足则计入 late_fill，含义是规则卖点已出现但实际离场更晚/更差或委托未成交。
- `tp_price/tp_ret` 是最高点当根收盘触发、下一根同交易日 Bar 的 open 作为估算成交价；如果下一根已跨日或不存在则为空。

### 汇总指标
- count：通过上述筛选的回合数。
- avg_gap：close_gain - trade.ret 的平均值。
- gain_left：gap × entry_price × quantity 的求和（名义潜在差额估算，不等于可实现利润）。
- avg_tp_ret/tp_gain：用次根 open 的止盈估算；tp_gain 仅累加高于实际 ret 的正差额。
- too_fast、late_fill 独立计数。

## 5. V2 迁移规则

- 原始 V1 item 必须可逐条回溯：V2 evidence payload 保存 canonical JSON 和 SHA-256。
- 原始 report 的 window/summary/params/notes/rules_digest/version/day 必须保存在 V2 metadata。
- 旧版报告没有 NodeEvaluation ID/AST path，不得映射成某个 V2 node。
- `post_hoc` finding 只可进入 review/experiment，不可进入在线 runtime feature context。
- 每个公式的版本、窗口、价格基准、阈值和排除条件必须随报告固化。
- V1/V2 对照必须同一数据快照、同一策略参数、同一 trade/event 输入；比较逐条 findings、计数、均值、潜在差额和标点。
- 先做只读导入和对照，不迁移数据库写入，不切换用户页面，不删除 V1 源码。

## 6. 当前迁移状态

| 项目 | 状态 |
|---|---|
| V1 三类算法源码静态审计 | 完成首轮 |
| V1 现有合成行情回归测试 | 已存在于 `tests/test_strategy_set_review.py`，本轮未运行 |
| V2 Review Evidence 契约 | 已提交 |
| V1 旧报告只读适配器 | 已提交；本轮增强了 raw payload/metadata 保留和参数校验 |
| V1/V2 同输入逐条 parity fixture | 已新增三类算法 fixture，待运行 |
| V2 持久化、API、前端复盘工作流 | 待开发 |
| 在线决策隔离集成测试 | 待开发 |

GitHub Actions runner 当前未实际分配，不能将未执行测试标记为通过。


## 7. V2 纯计算迁移进度（2026-12-14）

### 7.1 亏损归因第一批端口

- 新增 `backend/strategy_v2/application/review_calculators.py`。
- 新增 `ReviewCodeData` 和 `LossReviewSettings` 输入契约：计算器接收只读 DataFrame 与已经计算好的信号数组，不导入 V1 的 `CodeData`、`StrategySet`、规则求值器或数据库。
- `classify_losses` 的有序多原因算法、首要原因、持有期范围、离场类型回退、缺数据 fallback、汇总和明细结构已移植。
- 新增 `tests/strategy_v2/test_review_calculators.py`：使用同一份 V1 合成行情帧和同一批 trades，V1 作为 oracle，要求 V2 输出完全相等；另有多原因与主因顺序测试。
- 测试文件中的 V1 import 只作为 parity oracle；生产 V2 计算模块不得反向依赖 V1。

状态：代码已提交；测试尚未运行。V2 当前尚未提供 review context builder 把正式回测 run 的决策帧/信号数组构造成该契约，因此这仍是算法端口，不是已经接入回测报告的完整功能。


## 8. 应买未买 / 应卖未卖 V2 算法端口（2026-12-14）

- `ReviewCodeData` 新增 `requirement_notes` 输入：由上游按同一决策帧和信号版本提供逐行条件说明，计算器不导入 V1 rule engine。
- 新增 `MissedBuySettings`：固化 last-entry minute、委托有效分钟数、必要条件键和条件标签。
- 新增 `MissedSellSettings`：固化是否要求跌破前一根 5 分钟低点以及条件标签。
- `detect_missed_buys` 已迁入 V2：保留同日向后 12 根 Bar、连续候选 episode 合并、持仓占用、BUY signal 委托有效期、监控池外分类、blocked event 回溯、uncovered 条件缺失统计和 K 线标点。
- `detect_missed_sells` 已迁入 V2：保留 max_gain 初筛、持有期最高收盘二次筛选、最高点后 6 根/0.5% 顶部区域、卖出条件 blocking、too_fast、late_fill 和次根同日 open 止盈估算。
- parity tests 以 V1 replay 的相同 frames、trades、events 为输入，要求完整 JSON 输出相等；测试辅助层从 V1 计算信号和条件说明，V2 生产计算模块不依赖 V1。
- 这些纯计算器目前仍未连接真实 V2 backtest context builder。上游需要提供与当前策略版本绑定的信号数组、条件解释、监控池事件和执行成交记录，才可成为真实 V2 报告链路。

状态：算法代码和 parity fixture 已提交；未运行测试，不能宣称等价已验证。

## 9. 三类算法统一 ReviewReport（2026-12-14）

- 新增 `backend/strategy_v2/application/review_report_builder.py`。
- `build_review_report` 将亏损归因、应买未买、应卖未卖的逐条结果转换为 V2 `ReviewFinding`。
- 每条 finding 保存 canonical JSON payload、SHA-256、source ID；三类 finding 均标记 `post_hoc=True`，证据范围为 `POST_HOC`。
- 三个指标定义分别固化公式、观察窗口、价格基准、future-data 标志和参数入口。
- builder 需要调用方传入 `run_id`、`snapshot_id` 和策略版本引用；不会自行猜测或创建这些实体。
- 未提供真实 `node_evaluation` evidence 时，所有 finding 均保持 `attributed=False`，不写 node_id / AST path。
- 新增 `tests/strategy_v2/test_review_report_builder.py`，验证三类 finding、证据 payload/hash、future-data 标志及禁止伪造节点归因。

状态：Report builder 和契约测试已提交，尚未运行。当前完成的是纯组装层；尚未接入正式回测 run 的 context builder、repository 持久化、API 查询和前端展示。真实 run/snapshot/version 引用必须由已有 V2 生命周期实体提供，不能仅凭字符串参数就视为已验证关联。


## 10. V2 真实回测复盘上下文与同输入 parity（2026-12-14）

### 10.1 严格上下文契约

- 新增 `backend/strategy_v2/application/review_context_builder.py`。
- Builder 只接受同一 run、snapshot、单一标的的已完成历史决策 Bar；要求每根 Bar 的 `as_of`、时间戳、来源 revision、新鲜度和 closed-bar provenance 完整。
- 市场行和信号快照必须按 `(symbol, bar_timestamp)` 精确对应；市场字段、必要信号、条件说明缺失时直接拒绝，不把 UNKNOWN 或缺失值转换为 False。
- trade/event 必须显式绑定相同 run_id/snapshot_id；策略版本引用必须完整绑定 selection/buy/sell/risk 四类。
- 新增 `ReviewContextUnavailable`，表示当前回测证据不足以进行可审计复盘。

### 10.2 三类算法执行服务

- 新增 `backend/strategy_v2/application/review_calculation_service.py`，对经过校验的上下文运行三类 V2 计算器并组装统一 `ReviewReport`。
- 新增 `backend/strategy_v2/application/review_parity.py`，按 JSON path 比较 V1/V2 三类结果，生成差异项、两侧 payload SHA-256 和汇总。
- parity 工具要求同时提供 market snapshot、strategy parameters、trade inputs、event inputs 四类 fingerprint；缺少任何一项就拒绝比较，不把不同数据集上的结果误报为算法差异或一致。

### 10.3 当前集成限制（重要）

本轮新增了真实 V2 回测证据采集，但尚未完成全部复盘输入：
- `BacktestRunner` 每个已完成决策 Bar 现在会把完整 feature snapshot、as_of、数据质量元数据、四类策略版本绑定、V2 truth/reasons、risk state、订单、成交和 pending-order 结果写入 append-only `strategy_backtest_decision_evidence` 表；每条记录有 payload hash，并绑定 run/snapshot/symbol/timeframe/bar。
- 回测报告现在包含 run-scoped orders、paper ledger execution events 和逐 Bar evidence manifest；决策证据可通过 `BacktestRunRepository.list_decision_evidence` 查询并校验 hash。
- `SQLitePaperAccountRepository` 新增 run-scoped 订单、账本事件查询；订单事件与成交事件通过 order reference 关联回当前 run。
- 新增 FIFO `trade_reconstructor.py`，从不可变 fills 重建 closed trade lots 和 open lots，按成交费用比例分摊手续费。Runner 将重建结果写入回测报告。
- 现有 runner 仍限制单一债券、单一 timeframe；尚未采集完整的监控池 membership 和 V2 节点级 evaluation trace。
- FIFO trade record 不虚构 `max_gain`。应卖未卖算法需要持有期间完整 high/low/close Bar 序列，目前 V2 feature snapshot 未保证这些数据全部存在，故 missed-sell 不能据此直接生成真实结论。
- V2 Runtime 的四类策略 truth/reasons 与 V1 的 KDJ/MACD review signal 是不同语义；本轮只持久化 V2 原生证据，没有将其映射成 V1 signals。

因此，当前已经打通“真实 V2 决策 → 不可变逐 Bar 证据 → 订单/账本事件 → FIFO 交易回合”的采集链，但尚未打通完整的“真实 V2 市场 Bar → 三类 V2 复盘计算”。ReviewContextBuilder 仍要求显式版本化适配器提供指标信号、条件说明和完整市场 Bar。不得把 V1 回放事件或 V1 rule signals 偷偷当成 V2 生产上下文。

### 10.4 本轮新增测试

- `tests/strategy_v2/test_review_context_builder.py`：完整点时输入、缺失信号拒绝、跨 run 交易证据拒绝、三类计算服务编排。
- `tests/strategy_v2/test_review_parity.py`：同输入一致、逐路径差异和缺少 fingerprint 拒绝。
- `tests/strategy_v2/test_review_calculators.py`：修正独立 fixture；新增 calculator import/helper 覆盖。
- 发现并修复 `review_calculators.py` 缺失 `dataclasses.field` 导入和 `_mean` helper 的导入期/运行期错误。

状态：代码与测试已提交，未运行。当前完成严格复盘上下文契约、计算编排与 parity 工具；真实回测数据生产与自动持久化仍是下一道集成门槛。


### 10.5 V2 执行证据采集与 FIFO 交易回合（2026-12-14）

- `strategy_backtest_decision_evidence` 是独立 append-only 表，唯一键为 run/symbol/timeframe/bar timestamp；重复写入同 hash 视为幂等重放，内容不同则冲突。
- 决策证据 payload hash 在读取时重新校验；表有 UPDATE/DELETE 防篡改触发器。
- 账本事件通过订单引用回连 run；不把账户开户事件混入某个回测运行。
- FIFO 交易重建按买入批次分摊开仓手续费、按卖出成交分摊平仓手续费；一笔卖出跨越多个买入批次时拆为多个 closed trade lot。
- 尚未平仓的买入批次作为 open_lots 保留，不伪造退出时间或收益。
- 未实现持仓的最大有利波动、完整 K 线持有区间和 V2 节点执行 trace 尚未补齐；这些数据未齐前不得声称 missed-sell 和节点归因已经迁移完成。


## 11. V2 逐 Bar 行情证据、交易区间指标与原生复盘（2026-12-14）

### 11.1 标准化 OHLCV / 指标快照

- `V1StrategyFeatureProvider` 在每个已完成 Bar 的指标特征之外，单独保存 `__market_bar__`：open/high/low/close/volume、volume unit/source/mode/period/trusted、source revision、price basis、timeframe、as_of、bar timestamp、indicator implementation version。
- `BacktestRunner` 将其规范化为逐 Bar `market_bar` evidence，并单独保存 `indicator_snapshot` 和 `data_quality`。原始行情 Bar 与指标派生值不混为一组。
- `complete` 要求 OHLCV 合法、Bar 时间与决策时间一致、Bar 已收盘、数据新鲜且有效，并具有来源 revision、source 和 price basis。缺失字段不会补零。
- 原始成交量即使存在也保留可信度标志；volume unit/source/mode/period 未通过验证时，不得把量比解释为可信量能。
- 决策证据与行情快照一起写入 append-only 表，使用同一 evidence hash 固定内容。

### 11.2 持仓区间 MFE / MAE / 持有时长

- FIFO lot 继续按成交批次匹配，手续费按成交数量分摊。
- 完整闭合回合的真实持有时长按 entry fill timestamp 到 exit fill timestamp 计算，保存秒、分钟和 Bar 数。
- MFE/MAE 只使用同一 run/snapshot 的已完成行情 Bar；严格排除入场成交 Bar 和离场成交 Bar，因为分钟内成交先后顺序不可知，纳入整根 Bar 会造成幸存者/前视偏差。
- `max_gain` / `max_favorable_excursion_pct` 使用区间内最高 high；`max_gain_close` 单独保存区间最高 close 收益；`max_adverse_excursion_pct` 使用区间最低 low。另记录 MFE/MAE 时间戳。
- 若任一决策 Bar 缺少完整 OHLCV，则整次 run 的 MFE/MAE coverage 标记不完整，不对部分行情计算结果冒充完整持有区间。
- 未平仓 lot 保存截至回测结束时的持有秒数、分钟数和已观察 Bar 数，明确标记为 open-position-as-of，不伪造退出收益。

### 11.3 V1 / V2 信号语义隔离

- `V2NativeReviewSignalAdapter` 只读取 `v2_expression_truth`，保留 selection/buy/sell/risk 四类 TRUE/FALSE/UNKNOWN、reason 和冻结策略版本。UNKNOWN 永远不会被压成 False。
- `V1IndicatorReviewSignalAdapter` 只接受显式完整的 V1 历史特征帧，并调用固定版本 V1 rule engine 产生 V1 指标信号和条件说明；adapter id/version、规则参数 SHA-256 均写入上下文。
- 旧的 `ReviewContextBuilder` 只接受明确标记的 V1 indicator signal adapter 结果。V2 原生 truth 不允许直接传给旧的 KDJ/MACD 布尔信号字段。
- V2 原生复盘通过 `V2NativeReviewContextBuilder` 独立读取持久化的逐 Bar 证据，不调用 V1 指标复盘算法。

### 11.4 决策、监控池和订单生命周期事件

- 每根 Bar 写入 `DECISION_EVALUATED` 和 `MONITOR_POOL_MEMBERSHIP_OBSERVED`，记录策略 truth、决策结果、选债 membership 与原因。
- `BUY_BLOCKED` 单独记录无持仓时被阻断的开仓决策及 buy/risk truth、reason code。
- 模拟账户账本事件保留 `ORDER_SUBMITTED`、`FILL_RECORDED`、`ORDER_BAR_PROCESSED`、`ORDER_CANCELLED`、`ORDER_EXPIRED`；成交事件记录 fill id、order status 和 remaining quantity。
- 当前历史 Runner 仍限制单债券单周期，因此 monitor-pool 事件只代表单标的在该 run 中的选入/排除状态变化，不等于全市场多债券候选池变更记录。全池成员快照需要多标的组合回测能力后再验收。

### 11.5 V2 原生复盘报告

- 新增 `POST /api/v2/strategy/backtests/runs/{run_id}/review`，从已完成 run 的不可变逐 Bar evidence、FIFO trade reconstruction、run events 和模拟账本 events 构建 V2 原生复盘报告。
- 新增 `GET /api/v2/strategy/backtests/runs/{run_id}/review` 与 `GET /api/v2/strategy/reviews/{report_id}`。
- 报告目前明确区分：`realized_loss`（真实净亏损和可用 MFE/MAE）、`blocked_buy_decision`（V2 原生开仓阻断）、`unfilled_sell_order`（卖出委托过期/取消）、`monitor_pool_transition`（单标的选入/排除状态变化）。
- blocked buy 不等同于事后盈利机会；未成交卖单不等同于“卖飞”；这些结论不会被误命名为 V1 missed-buy/missed-sell。
- ReviewReport 独立存储、Hash 校验、UPDATE/DELETE 禁止；同一 run/evidence manifest 的报告生成保持幂等。
- 当前报告不做 AST/node 归因；只有真实 node evaluation evidence 才能产生 attributed finding。

### 11.6 同历史样本 V1/V2 parity runner

- `ReviewParityRunner` 对同一组 V1 历史特征帧、冻结 RuleParams、交易记录和事件，分别执行 V1 oracle 与 V2 三类迁移计算器。
- 报告保存行情快照、规则参数、交易输入、事件输入四个 SHA-256 指纹；缺失任一指纹拒绝比较。
- finding/episode 优先按 trade_id 或稳定业务键对齐，差异输出 JSON path、差异类型、V1/V2 值及各自输出 Hash。
- 此 runner 验证的是 V1 指标语义迁移 parity，不是 V2 原生表达式策略的收益等价。两类信号不能混淆。
- 当前自动化测试只覆盖确定性 fixture。真实历史生产样本的 parity 报告仍需在本地数据库上运行并留档；未取得该报告前，不能宣称三类复盘算法已完成全量迁移验收。


## 12. 真实回测样本 parity 执行与多债券监控池（2026-12-14）

### 12.1 从 V2 run 执行 V1/V2 复盘指标对照

- `POST /api/v2/strategy/backtests/runs/{run_id}/review-parity` 要求 V2 run 已完成，并显式提供冻结的 `v1_strategy_id` 与正整数 `v1_strategy_version`。
- 服务端从不可变逐 Bar evidence 重建历史 DataFrame；仅接受 5m、closed Bar、as_of 与 Bar 时间一致、有效且新鲜的 feature snapshot、完整 OHLCV、来源 revision 和稳定的四类 V2 strategy binding。
- 服务端以该 V2 run 的历史 feature snapshot 构建 V1 `CodeData`，调用指定版本的 V1 strategy set replay 生成一组冻结的 V1 trades/events；随后 V1 oracle 与 V2 migrated calculators 使用完全相同的行情帧、交易输入和事件输入。
- parity 报告记录 V2 run/snapshot、V1 strategy id/version/rules digest、V2 四类策略版本、四个输入指纹、三类指标 Hash、逐字段 JSON path 差异，以及 V1/V2 完整原始输出。
- 该报告验证的是三类复盘计算器的迁移一致性，不代表 V1/V2 交易策略决策等价，也不将 V1 replay 的交易结果冒充 V2 回测成交。

### 12.2 差异解释与迁移验收

- parity 报告和人工评估分表、append-only、Hash 校验。
- 每条差异必须提供 metric、path、解释和可追溯 evidence_ref。
- 差异明细被截断时禁止接受迁移；存在未解释差异时禁止接受迁移。
- 已解释差异可以由指定 reviewer 留存证据后评估接受，但报告仍保留原始 `diverged` 状态；`migration_accepted` 仅表示差异已被审阅并接受，不会把算法输出改写成 parity。
- 报告与评估均不可 UPDATE/DELETE。

### 12.3 完整多债券候选池快照

- 组合选债入口 `stock_analysis.strategy_selection.run_combination_selection` 现在请求最多 1000 个候选，底层 `rank_watchlist_candidates` 不再先截断为成交额前 60 只；以本地可转债行情快照为输入，当前正常活跃池约 300+ 标的。
- 选债完成后，把本轮所有进入评分的候选、策略硬过滤排除项、综合排名未进入前 10 的标的，镜像写入 V2 `strategy_monitor_pool_snapshots` / `strategy_monitor_pool_members`。
- 每个成员保存 selected/excluded/blocked、score、rank、reason_code、完整原因、评分分项、债券快照和组合/选债策略版本。
- 每次新快照与同 pool 的上一时点快照比较，生成 added、removed、membership_changed、attributes_changed 转换记录。
- 快照、成员、转换记录均不可 UPDATE/DELETE；记录包含 as_of、universe revision、来源和内容 Hash。
- 新增逐 Bar 证据审计 API：`GET /api/v2/strategy/backtests/runs/{run_id}/decision-evidence`；默认只返回 Hash/标识清单，显式设置 `include_payload=true` 才返回完整 feature/indicator/OHLCV payload。
- V2 原生 ReviewReport 的 metadata 固定保存 decision evidence manifest、每根 Bar 的 OHLCV 来源/复权口径/完整性、指标快照 Hash、四类策略版本、FIFO closed/open lots 与 MFE/MAE coverage；原始指标快照可通过 evidence API 按需核验。
- 新增查询 API：
  - `GET /api/v2/strategy/monitor-pools/{pool_id}/snapshots`
  - `GET /api/v2/strategy/monitor-pools/snapshots/{pool_snapshot_id}`
- 当前 universe 的输入仍来自现有本地 spot/profile/分钟线扫描链；如果上游 spot 接口本身漏券、停牌状态或数据源不完整，快照会忠实记录已观测输入而不能凭空补全。全市场覆盖率必须结合当次 universe revision、输入代码数和源数据完整性另行验收。
