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

## 13. 数据终端健康状态与异常诊断（新增需求）

### 13.1 产品目标

风控中心必须显式展示实时行情数据链路/数据终端的健康状态。行情链路是市场趋势判断的关键输入，不能只展示最终 MACD 数值而隐藏数据获取故障。状态面板用于发现故障、定位原因和判断是否允许新增风险；它不是行情 Provider 的替代监控平台，也不直接控制券商连接。

### 13.2 展示状态与颜色

每个关键数据链路单独展示，不得只给一个总状态掩盖局部故障。首期至少包括：创业板指数15m行情、创业板指数日线行情、实时行情终端/推送连接（若系统存在）、Provider主源与fallback源、数据落库/缓存/读取链路（若趋势服务依赖这些环节）。

状态枚举：
- HEALTHY：绿色。最近一次预期采集成功，Bar时间/接收时间/数据质量满足契约，延迟在动态阈值内，且无未解决的连续失败。
- DEGRADED：黄色。仍有可用数据，但发生主源切换、fallback生效、延迟接近/超过软阈值、局部字段质量下降、重试或数据补齐中。必须说明是否允许继续计算；默认不得仅凭DEGRADED状态放行新增BUY，除非对应数据契约明确证明质量仍满足要求。
- FAILED：红色。连接失败、请求持续失败、无可用Provider、数据过期超过硬阈值、数据冲突/非法、落库失败或必要数据不可读。
- UNKNOWN：灰色。尚未初始化、从未成功、状态过期或监控自身失联。不得显示为绿色，也不得允许新增BUY。

颜色只表达状态，不可作为唯一信息；每项同时显示文字状态、最后成功时间、最近Bar时间、数据延迟、当前Provider、连续失败次数和最近错误摘要。状态灯不得用“行情正常”代替明确的数据时间。

### 13.3 状态判断与数据契约

- 健康检查必须以实际数据获取/校验/持久化结果为依据，不能只检查TCP可连接、Provider对象存在、HTTP返回200或缓存中有旧数据。
- 分开记录last_attempt_at、last_success_at、last_bar_timestamp、last_received_at、source_revision、provider_id、fallback_used、consecutive_failures、latency_ms、freshness_age、quality_status、error_code。
- 15m与日线分别根据交易日历、Provider能力、预期Bar时间和各自数据新鲜度契约计算阈值；盘中、午休、收盘后、节假日不能套用一个固定秒数。非交易时段没有新Bar不应误报故障，但必须显示“非采集窗口/等待下一Bar”。
- 主Provider失败但fallback成功：状态至少DEGRADED，显示实际数据来源和切源原因；不能把fallback隐藏为主源成功。
- 请求成功但Bar未完成、时间戳缺失、source revision不明、数据落库失败或读取到旧快照：不得标记HEALTHY。
- 监控心跳自身超时、Worker未启动、Worker卡死或状态更新时间过旧：标记UNKNOWN或FAILED，不能沿用最后一次绿色状态无限期显示。

### 13.4 与风控决策联动

- 15m或日线任一关键输入为FAILED/UNKNOWN，或其DataQuality/freshness不满足契约：entry_permission=BLOCKED_DATA，trend_action=DATA_INVALID，禁止新增BUY。
- DEGRADED默认BLOCKED_DATA。仅在规则版本明确列出可容忍的降级条件、且当前Bar完整/新鲜/无冲突时才可允许计算；不得由UI或人工点击绕过。
- 数据故障不得自动推断为BEARISH，也不得屏蔽已确认EXIT、个券止损、撤单及其他风险降低通道。若无法确认新的EXIT，必须展示“市场信号数据不可用”，不能伪造无退出风险。
- 健康状态与市场趋势状态分开保存、分开展示；健康恢复不自动恢复BUY。必须先补齐缺失数据、校验完成Bar、重算指标并确认数据质量后才恢复entry permission。
- 风控审计证据必须记录本次决策引用的health_snapshot_id/version，保证历史信号可重现。

### 13.5 点击状态灯查看异常日志

每个状态项可点击打开只读诊断详情（抽屉/弹窗），包含：当前状态、数据链路名称、Provider/终端、主备源及当前生效源；最近N次采集/校验尝试的时间、耗时、结果、Bar时间和fallback情况；异常日志时间、级别、错误码、异常类型、脱敏消息、correlation ID；重试次数、连续失败次数、最后成功时间和恢复时间；影响的15m趋势/日线过滤及被阻断的entry permission；最近恢复/切源事件和当前待处理问题。

日志必须来自后端结构化日志/事件记录，按链路、时间范围和correlation ID查询；不得由前端自行拼凑，也不得将完整堆栈或敏感凭证直接暴露给普通UI。详情默认只读，不提供忽略错误、强制绿灯或绕过风控按钮。可提供复制脱敏诊断摘要。日志保留期限和分页上限沿用现有日志治理标准，先审计，不另建重复日志表。

### 13.6 API与数据模型边界

先审计现有Worker heartbeat、Provider health、market sync state、structured logging、event/audit repository，能复用则复用；P0-05/P0-06门禁完成前不得新增DDL。

建议只读应用输出：health_snapshot_id、observed_at、overall_status；components数组包含component_id、display_name、status、provider_id、active_source、last_attempt_at、last_success_at、last_bar_timestamp、last_received_at、freshness_age_ms、latency_ms、consecutive_failures、fallback_used、quality_status、reason_codes；recent_attempts/recent_errors提供分页游标、时间、级别、error_code、exception_type、sanitized_message、correlation_id、duration_ms；risk_impact提供entry_blocked、affected_timeframes、reason_codes。

API Router只做参数校验和调用Application Query Service；不得在Router/UI中探测Provider或计算健康状态。健康查询与日志查询必须只读、分页、限流并进行权限检查。

### 13.7 UI展示与验收

- 风控中心顶部/数据质量区域显示总体状态及分项状态：绿/黄/红/灰；优先显示15m、日线两条关键链路。
- 每个分项展示“15分钟指数行情：正常/降级/故障/未知”、最后成功、最近Bar、延迟、当前数据源；点击打开异常诊断。
- 总状态按最差关键组件聚合，但必须保留分项，避免一个绿色总灯掩盖日线故障。
- 有异常时明确展示“暂停新增风险/数据异常”，不能只显示红灯而不解释风控影响。
- 验收覆盖：主源成功、主源失败fallback成功、全部源失败、数据过期、Bar未完成、时间戳缺失、落库失败、Worker停止/卡死、监控心跳失联、非交易时段、午休、节假日、恢复补数、重复错误日志分页及脱敏。
- 点击状态项必须能定位对应异常日志；无异常时显示最近成功记录和健康证据，不显示空白死链。
- 所有状态必须由真实后端证据驱动；前端假数据、mock health或静态绿色状态不算验收通过。

### 13.8 第一阶段实现记录（2026-12-24，待本机验收）

- 指数15m入口：stock_analysis.bonds.fetch_index_minute -> EastMoney -> Sina -> Tencent -> application.services.market_data_sync.MarketDataSyncService -> V1 minute-bar repository。Provider异常此前主要写普通日志并在存在本地Bar时回退；现已对399006/15m记录每个Provider尝试及minute repository异常。
- 指数日线入口：stock_analysis.bonds.fetch_index_daily/_index_daily_page -> IndexDailyHistoryService.fetch_page -> EastMoney/Sina/Tencent -> V1 daily-bar repository。服务原有60秒失败冷却及保留本地数据行为不变；现增加Provider成功/失败、fallback和repository写失败的健康事件观察器。
- 新增 application.services.market_data_health.MarketDataHealthRegistry，线程安全、进程内有界事件队列（最多1000条），维护15m、日线、market_tick三类状态；记录provider、bar/receive时间、延迟、fallback、质量、连续失败、异常类型、脱敏消息和correlation ID。当前不新增DDL。
- 新增只读GET接口：/api/v1/risk/market-data/health；/api/v1/risk/market-data/health/{component_id}/diagnostics?limit=&offset=。日志/诊断分页上限100，事件按最近优先；组件ID由Literal白名单限制。
- 风控师页面增加数据健康分项灯和只读抽屉，显示状态、最近成功/Bar、来源、延迟、连续失败、fallback、异常记录和correlation ID；支持分页查看。
- RiskAdvisor只读评估增加market_data_health证据和entry_permission。15m、日线、market_tick任一非HEALTHY时报告BLOCKED_DATA/DATA_UNAVAILABLE；该服务原本声明execution_authorized=False，不是订单Admission/ExecutionGuard，因此此项仅完成评估报告门禁，不能声称已拦截所有实际下单入口。
- 安全限制：当前Provider并未提供可证明Bar完成/source revision的统一证据，健康观察器将Provider成功标记为quality_status=unknown，因此显示DEGRADED而非绿色HEALTHY；不得为了显示绿色而放宽。市场tick组件从实际market_tick表读取最新落库时间，并同时检查Worker存活。
- 诊断事件目前仅存于进程内有界队列，服务重启会丢失；现有app.log仍按7天轮转，但尚无安全的结构化日志分页查询接口。持久化事件历史需等P0-05/P0-06数据库契约审计批准后再设计，不能新增DDL。
- 尚未完成：按交易日历动态判断15m/日线新鲜度（午休/节假日/盘后）、source_revision与Bar completion完整证据、health snapshot版本持久化、将统一健康门禁接入正式RiskAssessment/ExecutionGuard及所有订单写入口。

### 13.1 首页预警中心展示与接口故障语义

- 首页预警中心复用同一个只读健康快照 API，不新建平行预警引擎。分项 UNKNOWN 以灰色“待验证”呈现，DEGRADED 以黄色提示，FAILED 以红色故障呈现；HEALTHY 不进入异常列表。
- 点击分项跳转风控师并定位对应组件诊断抽屉，保留 component_id；详情仍使用既有诊断分页 API。
- 健康 API 返回 HTTP 404 时，前端必须将其标记为“健康状态接口未注册/后端版本未更新或未重启”，不能把 Not Found 解释为行情 Provider 故障，也不能用它替代 provider diagnostic。
- 风控阻断和视觉严重级别分离：UNKNOWN/DEGRADED/FAILED 是否阻断新增风险由风险门禁契约决定；颜色只表达证据状态，不可因 UNKNOWN 使用灰色就解除 BLOCKED_DATA。退出、止损等降低风险动作不得被该状态灯禁止。
- 当前首页展示基于轮询快照，不构成持久化告警事件流；状态迁移去重、确认/解除、恢复事件、跨重启审计历史须单独设计，并遵守 P0-05/P0-06 数据库门禁。


### 13.9 持久化告警事件生命周期（第二阶段需求冻结，2026-12-24）

#### 目标与边界

首页“数据终端告警”从轮询健康快照升级为可审计事件流。健康快照回答“现在怎么样”；告警事件回答“何时发生了什么、是否仍活动、谁确认过、何时恢复”。两者必须分离：不得把每次轮询快照直接插入事件表，也不得让前端自行推断状态迁移。

P0-05/P0-06 数据库审计与契约门禁尚未通过，因此本节先冻结领域/API/验收契约；当前阶段不得执行DDL、不得把内存队列包装成持久化、不得新增未经审计的平行事件表。持久化实施必须先盘点并复用现有 risk_event、alert、audit/event repository（若存在），确认唯一权威写源、事务边界、保留策略、迁移/回滚及并发约束后再批准最小DDL或复用方案。

#### 事件状态机

告警事件生命周期状态：ACTIVE、ACKNOWLEDGED、RESOLVED。状态含义：
- ACTIVE：当前故障/降级条件成立，尚未人工确认。
- ACKNOWLEDGED：操作员已确认知晓；只改变处置状态，不改变数据健康状态、不解除 entry block。
- RESOLVED：对应条件已恢复并满足恢复判定；恢复是系统事实，不依赖人工确认。已确认事件恢复后直接转 RESOLVED，同时保留 acknowledged_by/at。

UNKNOWN 是信息状态而非故障：可产生低优先级 INFO 事件（如“监控尚未初始化”），但不得伪装成 FAILED。HEALTHY 初始/无事件不产生告警。DEGRADED 产生 WARNING；FAILED 产生 CRITICAL。状态从 FAILED 降为 DEGRADED 时不应直接视为恢复：原事件保持活动，追加状态变化记录或更新 current_severity；仅达到 HEALTHY 且通过恢复证据门槛才 RESOLVED。UNKNOWN/监控失联不自动解除既有活动事件。

#### 去重与事件身份

- 告警规则身份：rule_key + component_id + normalized_reason_group；同一组件的同类持续故障只维护一个活动事件，重复轮询只更新 last_seen_at、occurrence_count、last_evidence，不重复创建新事件。
- dedupe_key 必须确定性生成，包含 component_id、reason_group、告警规则版本；不得包含每次变化的 timestamp/correlation_id，否则无法去重。
- 同一事件中每次实际状态/严重级别变化追加不可变 transition/audit 记录；Provider 每次 attempt 仍保留为诊断证据，不等同于新告警。
- 同一组件同时存在不同根因时允许多个事件，但必须有明确 reason_group；根因消失只关闭对应事件。
- 并发 Worker、重试、进程重启不得产生重复活动事件；由数据库唯一约束/事务或等价幂等机制最终保证，不能依赖进程内锁。

#### 恢复门槛

恢复必须由后端规则评估，不能由用户点击“清除”。最低条件：组件重新满足对应数据契约；关键Bar时间、接收时间、新鲜度、完成状态和质量证据可信；必要时完成补数并校验连续性；连续成功次数/稳定窗口达到规则版本要求；Worker/监控心跳恢复。恢复事件必须记录 recovered_at、恢复证据摘要、关联原事件ID、恢复时 health_snapshot_id。Provider仅返回HTTP 200或fallback恢复不构成HEALTHY恢复证据。当前 Provider completion/source revision 缺证时不得恢复为 HEALTHY。

#### 确认操作

- API：GET 活动/历史事件分页；GET 事件详情/transition；POST 指定事件 acknowledge（带幂等 request_id、操作者身份、备注可选）。
- 不提供人工 RESOLVE、忽略、强制绿灯、关闭风控阻断接口。
- acknowledge 需鉴权、CSRF/同源策略、操作者身份、服务端时间、幂等校验；重复请求返回同一确认结果。确认只表示已读，不改变严重级别、健康状态或风险许可。
- UI展示发生时间、最近发生时间、持续时长、级别、组件、原因、影响周期、关联 correlation ID、当前状态、确认人/时间、恢复时间；支持按状态/组件/级别/时间分页筛选。历史事件只读，不允许编辑或删除。

#### 持久化模型候选（仅供审计，不是DDL授权）

优先审计复用现有表/仓储。若确实没有可复用能力，再提交最小规范化模型评审：
- alert_event：event_id、dedupe_key（活动态唯一）、source、component_id、rule_key/rule_version、reason_group/codes、severity、lifecycle_status、first_seen_at、last_seen_at、occurrence_count、resolved_at、current_evidence_json（脱敏/有大小上限）、health_snapshot_id、correlation_id、created_at/updated_at。
- alert_event_transition：transition_id、event_id、from/to status、from/to severity、transition_type（OPEN/ESCALATE/DEESCALATE/ACKNOWLEDGE/RESOLVE/REOPEN）、actor_type/id、occurred_at、reason/evidence摘要、request_id；只追加，不更新历史行。
- 如现有 audit log 已可承载 transition，不重复建第二张审计表。大体积原始日志/堆栈不写入事件表，只存脱敏摘要和可追踪引用。

所有时间使用带时区UTC存储；UI按Asia/Shanghai展示。事件保留期、归档/删除策略、用户权限范围、数据脱敏和索引必须在DB契约评审中确定。对历史事件禁止因规则升级重写原始事件；规则版本升级应新建事件关联或保留规则版本快照。

#### 应用层与 API 分层

- MarketDataHealthRegistry 只负责当前进程健康快照/短期诊断，不承担事件持久化职责。
- 新增 AlertLifecycleService（Application）：接收标准化 health transition，计算规则/去重键，事务性创建或更新活动事件，追加transition；恢复评估单独执行。
- Repository/UoW：唯一写入口，支持并发幂等、活动事件唯一性、事件与transition同事务提交；查询使用只读分页。
- Health polling/Provider callbacks 只发布规范化状态变化，不直接操作SQL或在Router里生成事件。
- API建议：GET /api/v1/alerts?status=&component_id=&severity=&limit=&cursor=；GET /api/v1/alerts/{event_id}；GET /api/v1/alerts/{event_id}/transitions；POST /api/v1/alerts/{event_id}/acknowledge。最终路径遵守P0-06 API契约冻结，不与现有预警API冲突。
- 首页通过事件API展示 ACTIVE/ACKNOWLEDGED；恢复事件进入历史列表并提供恢复通知。快照API仍负责当前状态灯，事件API负责告警生命周期，两者需用 event_id/component_id 关联。

#### UI行为

- 首页活动告警按 CRITICAL、WARNING、INFO，再按 last_seen_at 倒序；已确认事件仍显示但标记“已确认”，不得从活动列表消失。
- FAILED红色、DEGRADED黄色、UNKNOWN灰色；颜色与风险阻断独立。HTTP/API错误显示“告警服务不可用”，不得把接口错误创建成行情故障事件。
- 点击事件打开详情：当前健康快照、事件转换时间线、最近诊断、correlation ID、风险影响、确认人/时间。ACK按钮只在ACTIVE可用；确认后保持事件可见。
- 恢复通知应明确“数据链路恢复”，同时显示恢复证据；不代表策略/账户风险许可自动解除。RiskAssessment须重新取数、重新评估。

#### 验收门禁

1. 同一持续失败被轮询100次，仅创建1个活动事件，occurrence_count/last_seen更新。
2. 两个Worker并发处理相同 transition，只存在一个活动事件，transition不重复。
3. FAILED→DEGRADED仅更新严重级别/追加transition，不误标恢复。
4. HEALTHY满足稳定窗口及质量证据后产生一次RESOLVE；恢复通知只产生一次。
5. 进程重启后活动事件、确认人、历史transition仍可查询；内存队列清空不影响持久化历史。
6. ACK只改变处置状态；entry_blocked仍由健康/风险证据决定，不能因确认而放行。
7. 重复ACK请求幂等；未授权用户不能确认；不存在手工RESOLVE/忽略/强制绿灯路径。
8. 事件分页稳定、游标不漏不重；脱敏覆盖账号、token、密码和异常消息；不得返回完整堆栈。
9. API失败与行情Provider失败严格区分；事件历史与当前快照可交叉定位。
10. 用户Windows本机后端测试、前端build、UI验收完成后才能标记完成；助手不运行这些测试/构建/Actions。
