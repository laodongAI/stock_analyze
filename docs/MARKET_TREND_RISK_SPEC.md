# 创业板指数市场趋势风控师规格

> 状态：需求已确认；规格冻结候选；实现受独立 Scalar Reference 本地验收及 P0 契约门禁约束。
> 主干：main。本文是可交接的实现规格，不代表代码、数据库迁移或交易执行已经实现。
> 关联：`docs/MASTER_TASK_TRACKER.md`、`docs/RISK_REQUIREMENTS_AND_DESIGN.md`。

## 1. 用户确认的业务目标

建立市场级趋势过滤器，为可转债交易工作台提供显著的 BUY / HOLD / EXIT / WAIT 指令。市场方向基于创业板指数，默认指数标识按 Provider 的正式 instrument mapping 解析（预期为 399006.SZ；实现前必须审计，不得在代码中散落硬编码）。

- 主周期：15分钟。
- 过滤周期：日线，启用。
- 指标：MACD(12, 26, 9)。
- 日线只过滤新增风险/新开仓；不得屏蔽 15 分钟退出、个券止损、撤单等风险降低动作。
- BUY 是“市场允许寻找买入机会”的市场许可，不是针对某只可转债的买入建议，更不是直接下单。
- EXIT 是市场退出提醒/风险降低信号；是否生成卖单仍需查询真实账户持仓、可卖数量、在途委托及对应账本规则。

## 2. 指标定义

在每个周期独立计算，不得跨周期复用 EMA 状态：

- DIF = EMA(12, close) - EMA(26, close)
- DEA = EMA(9, DIF)
- histogram = 2 * (DIF - DEA)

本规格中的“红区”严格定义为 histogram > 0，“绿区”为 histogram < 0；histogram = 0 单独视为零轴边界，不得擅自归入红区。MACD 参数、EMA 初始化方法、历史预热长度、缺失数据处理及算法版本必须进入 FeatureSpec/规则版本，且与现有指标库口径核对一致。不得仅凭本文件推定现有系统的 EMA seed 与预热口径。

## 3. 周期职责与时间对齐

### 3.1 15分钟主周期

只消费已完成的 15 分钟 K 线。当前未完成 Bar 不得用于 BUY/HOLD/EXIT 状态转换。Bar 时间采用交易所交易日历及 Asia/Shanghai 语义，持久化时间统一使用 UTC；午休、开收盘、节假日、临时停牌和缺失 Bar 必须由统一日历/Provider 契约处理，不得按简单连续 15 分钟推算。

### 3.2 日线过滤周期

只消费最近一根已完成日线。交易日盘中不能把当天尚未完成的日线当作过滤证据；盘中应使用最近一个已完成交易日的日线状态。日线与 15 分钟信号必须保存各自 bar_timestamp、as_of、received_at、provider/source revision 和 DataQuality，明确展示过滤数据所属交易日。

### 3.3 数据质量

任何周期缺失、陈旧、冲突、非法、预热不足、时间错位或 Provider 不健康时，市场过滤状态为 DATA_INVALID / DATA_UNAVAILABLE：
- 禁止产生新的 BUY 许可；
- 不得将数据异常伪装为 BEARISH；
- 不得因此屏蔽已知持仓的受限退出、撤单、停机和人工核实通道；
- 数据恢复后先补齐并重算，再从已完成 Bar 幂等恢复，不得重放重复交易动作。
新鲜度阈值由 Provider 能力和交易日历契约定义，不能在业务代码中随意写固定秒数。

## 4. 日线过滤器

默认条件：

`DAILY_BULLISH = daily.DIF > daily.DEA AND daily.histogram > 0`

输出：
- BULLISH：允许 15 分钟 BUY 信号进入后续选债/个券/账户风险评估；
- NON_BULLISH：禁止新增开仓；
- DATA_INVALID：证据不可用，禁止新增开仓。

DIF > DEA 与 histogram > 0 在本规格的柱定义下数学上等价；仍保留两个显式条件以符合用户确认的规则并便于证据展示。若两者计算结果不一致，视为指标/数据契约错误，输出 DATA_INVALID，而不是选择其中一个放行。

日线过滤仅是开仓门禁，不构成独立卖出规则。日线从 BULLISH 转为 NON_BULLISH 时：
- 立即撤销新的 BUY 许可；
- 若 15 分钟仍处于多头，市场趋势显示为 HOLD_WITH_ENTRY_BLOCK / 持仓观察、禁止新开仓；
- 不得仅因日线过滤转弱就伪造 15 分钟 EXIT；
- 15 分钟死叉和个券/账户止损仍照常触发风险降低处理。

## 5. 15分钟信号规则

所有条件基于相邻两根已完成 15 分钟 Bar，且指标属于同一 FeatureSpec 版本：

### 5.1 BUY（多头启动事件）

必须同时满足：
1. 前一根 histogram <= 0，当前 histogram > 0（绿转红；零轴前值允许作为边界）；
2. 当前 DIF > DEA > 0；
3. 日线过滤为 BULLISH；
4. 日线和 15 分钟数据质量均为 OK，且时间对齐有效；
5. 当前市场状态不是已处于同一轮多头周期，且该 Bar/规则版本尚未生成相同事件。

结果：发出一次 BUY 市场许可，文案必须是“允许寻找买入机会”，随后进入 BULLISH_ACTIVE。不得直接创建订单。

### 5.2 HOLD（多头延续状态）

当前 15 分钟 DIF > DEA 且 histogram > 0，且没有触发 EXIT：
- 日线 BULLISH：HOLD；
- 日线 NON_BULLISH：HOLD_WITH_ENTRY_BLOCK（已有持仓趋势观察，但禁止新增开仓）；
- 红柱缩短只增加 MOMENTUM_WEAKENING 提示，不单独触发 EXIT；
- 若 DIF/DEA 与 histogram 出现不一致，转 DATA_INVALID。

HOLD 是持续状态/快照，不应每个轮询周期产生一条新的交易事件。可按 Bar 产生可审计状态快照，但 UI 通知需去重。

### 5.3 EXIT（死叉事件）

前一根已完成 Bar 满足 DIF > DEA，当前已完成 Bar 满足 DIF <= DEA，即确认 DIF 从上方向下穿越/触及 DEA：
- 产生一次 EXIT 事件；
- EXIT 优先于日线过滤、HOLD 和动能减弱提示；
- 日线仍多头也不得抑制 EXIT；
- EXIT 不等于已成交平仓。UI 应区分“市场退出信号”“已生成卖单”“已成交”。

若仅 MACD histogram 从正转负但没有满足 DIF/DEA 死叉条件，不得伪造 EXIT；显示防守/数据核验提示。

### 5.4 其他状态

- WAIT：未形成有效多头启动，且没有活动多头周期。
- BEARISH：15 分钟 DIF <= DEA 且 histogram <= 0；禁止新开仓。
- DATA_INVALID：数据/特征不可用；不是市场方向。
- RISK_BLOCKED：账户、个券、Guard 或执行风险阻断；与市场趋势状态正交。
- EXIT 是事件，不应永久成为状态；事件处理后回到 WAIT/BEARISH，具体由最新已完成 Bar 决定。

## 6. 状态与决策分离

不得把所有维度压缩成一个枚举。后端输出至少包含：
- `market_regime`: WAIT / BULLISH_ACTIVE / BEARISH / DATA_INVALID
- `entry_permission`: ALLOWED / BLOCKED_DAILY_FILTER / BLOCKED_DATA / BLOCKED_RISK
- `trend_action`: BUY / HOLD / HOLD_WITH_ENTRY_BLOCK / EXIT / WAIT / DATA_INVALID
- `risk_guard`: 当前统一 ExecutionGuard 状态引用
- `position_action`: NO_POSITION / REVIEW_OPEN_POSITIONS / EXIT_SIGNAL_PENDING / ORDER_PENDING / PARTIALLY_FILLED / CLOSED（从指定 ledger/account 读取，不得由指数指标猜测）

优先级：
1. 已确认的 EXIT 与独立风险降低动作不能被日线过滤屏蔽；
2. DATA_INVALID 阻止新增风险许可；
3. RISK_BLOCKED 阻止新增风险；
4. 日线过滤控制 BUY 许可；
5. 15 分钟 BUY/HOLD/WAIT 只决定市场趋势提示。

市场信号和账户/个券状态必须分别展示，不能因为指数 BUY 就对无关个券自动下单，也不能因为市场 HOLD 就覆盖个券止损。

## 7. 信号身份、幂等和审计

每个事件至少绑定：
- instrument_id / provider instrument mapping；
- timeframe、bar_timestamp、as_of、received_at；
- DIF、DEA、histogram、前一 Bar 指标；
- daily_filter_state 及其日线 bar_timestamp；
- source/provider/source_revision、DataQuality；
- feature_spec_id/version/hash、ruleset_id/version/hash；
- market_regime_before/after、signal_type、reason_codes；
- created_at、event_id、dedupe_key。

建议去重键由 instrument + timeframe + bar_timestamp + rule_version + feature_version + event_type 构成。相同已完成 Bar 重扫、Worker 重启或并发执行不得产生重复通知、订单或账本副作用。HOLD 快照与 BUY/EXIT 事件分开建模。

历史事件不可被新规则重算覆盖；规则升级后应产生新版本的回放结果，并与原始事件并存。

## 8. 规则文件与持久化

- 规则运行时以数据库为权威；初始/变更配置必须通过版本化数据文件导入。
- 文件放入既有风险规则目录规划（当前设计为 risk_data/rulesets/），具体目录和 Schema 需先审计现有目录后确定，避免重复 importer。
- importer 必须支持 schema validate、hash、dry-run、冲突检测、幂等 import、verify 和 receipt；导入不自动激活，审批/生效独立记录。
- 规则版本至少包含 MACD 参数、指数映射、周期、红绿区口径、状态转换规则、数据质量要求、有效期和审批信息。
- P0-05 双库审计和 P0-06 契约冻结完成前，不新增风险 DDL、不改账本结构、不执行历史数据迁移。
- 先审计是否已有 market snapshot、feature snapshot、risk event、signal event 表可复用；禁止机械地为每个逻辑对象新建表。

## 9. 架构边界与建议组件

在现有分层中实现，不另建平行风险引擎：
- Provider/Infrastructure：创业板指数日线、15分钟行情读取和数据质量。
- Feature：MACD FeatureSpec/计算器，复用统一预热与 as_of 契约。
- Domain：DailyTrendFilter、MarketTrendEvaluator、MarketRegimeStateMachine（纯函数/纯领域逻辑）。
- Application：MarketTrendRiskService，读取行情与规则快照，生成不可变结果；不直接写订单或账本。
- Risk Application：将 market entry permission 作为统一 RiskAssessment 的一项 evidence/rule_result。
- Persistence：复用经审计确认的规则、特征快照和风险事件仓储；账本仍由各自 ledger adapter 负责。
- API：提供市场趋势当前快照、历史事件、证据详情；Router 不计算 MACD。
- UI：只展示后端统一结果，不在 Vue 端重算规则。

禁止 MarketTrendEvaluator 直接依赖 FastAPI、SQLite、Redis、券商或 UI。

## 10. 交易链路集成约束

目标链路：Index Provider → completed-bar Feature → Daily Filter + 15m Evaluator → MarketTrendRiskService → unified RiskAssessment → existing entry/exit application path → ledger-specific order/fill.

- BUY 只允许继续进入选债、个券策略、资金/风险评估和 admission；必须通过所有现有门禁。
- 日线非多头或数据不可用时，禁止新增风险；不能只在 UI 隐藏买入按钮。
- EXIT 通过风险降低通道通知当前指定账户的真实持仓管理；没有持仓则只记录市场 EXIT 事件。
- EXIT 不得被普通 BUY block、日线 filter 或普通 Guard BLOCK 误伤；但卖出仍需做持仓归属、可卖数量、停牌、交易时段、券商合法性及未知订单检查。
- 不改变 Manual/Fusion/V1/V2/Strategy Set/实盘各自账本会计语义。
- 首阶段必须 OBSERVE_ONLY，不得自动实盘下单；Paper 接入也须在对应账本和并发/恢复门禁通过后启用。

## 11. API/UI 输出契约

建议只读 API（最终路由依 P0-06 冻结）：
- 当前趋势快照：market regime、entry permission、trend action、日线/15m 指标与各自 Bar 时间、数据质量、规则版本；
- 历史信号：BUY/EXIT 事件、状态变更、动能减弱提示、撤销/重算关联；
- 指定 ledger/account 的持仓影响：持仓/在途订单/可卖数量/订单状态与对应市场信号 ID。

工作台显著区域至少展示：
1. 大字指令：允许寻找买入机会 / 持仓观察 / 退出提醒 / 暂停新增风险 / 数据异常；
2. 日线过滤通过/未通过及其对应交易日；
3. 15 分钟 DIF、DEA、histogram、MACD 金叉/死叉、Bar 完成时间；
4. 数据源、更新时间、数据质量和规则版本；
5. 区分市场信号、风险阻断、订单状态和真实成交；
6. 当前账户持仓受影响列表；无账户上下文时只显示市场级结论，不推断用户持仓。

## 12. 测试与验收

### 指标/时间
- MACD golden vectors、EMA 初始化、预热、缺失值、histogram 正负/零轴边界；
- 日线盘中只读最近已完成日线；
- 15 分钟未完成 Bar 不触发信号；
- 午休、收盘、节假日、停牌、缺失/重复/乱序 Bar；
- 日线与 15 分钟 as_of 对齐、时区和未来数据泄漏；
- Provider 过期、切源、修订和恢复。

### 规则边界
- histogram 前值 = 0、当前 > 0；
- DIF = DEA、DEA = 0、DIF > DEA > 0；
- 日线过滤通过/失败/数据不可用；
- 红柱缩短不 EXIT；
- 15 分钟死叉在日线多头和非多头下均 EXIT；
- histogram 转负但未死叉不伪造 EXIT；
- 日线过滤转弱阻止新 BUY，但不自动平掉已有持仓；
- 同 Bar 重扫、并发、重启不重复事件/订单；
- 数据异常与 BEARISH 不混淆；
- BUY 市场许可不直接创建订单；
- EXIT 与真实订单/成交状态分离。

### 端到端
- 纯 Domain golden tests；
- Provider/FeatureSpec 契约测试；
- 独立回放与字段级结果；
- RiskAssessment 集成测试；
- 每个 ledger 的 Paper 风险降低/部分成交/撤单/恢复测试；
- Windows 本地测试与 UI 冒烟由用户执行并回传日志。

完成标准：所有规则、数据、时间、幂等、风险集成、审计和前端验收通过；只有代码存在或单元测试通过不得标记完成。