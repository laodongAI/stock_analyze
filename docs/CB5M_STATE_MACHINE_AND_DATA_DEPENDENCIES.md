# CB5M「蓄势池 + 5 分钟起爆」状态机与独立数据依赖清单

> 文档类型：独立策略设计/数据盘点；不属于 RISK-P0-03 / RISK-P0-04 审计提交。
> 适用范围：可转债日内研究、信号预警与离线/影子运行。
> 当前等级：`RESEARCH_ONLY`。本文件不授权自动下单，不修改主干业务代码、数据库或策略默认值。
> 依据：`docs/CB_5M_ACCUMULATION_BREAKOUT_STRATEGY_V1.md`；`backend/stock_analysis/store.py`；`backend/infrastructure/persistence/repositories/v1_market_ticks.py`；`backend/strategy_v2/indicators/feature_specs.py`；`backend/strategy_v2/indicators/service.py`；用户于 2026-12-28 提供的 `data_cache/store.db` 只读审计结果。

## 1. 结论与边界

两阶段策略应实现为**跨 Bar 持续状态机**，而不是将“缩量蓄势”和“当前 Bar 倍量突破”写进同一条选股 AND 公式。蓄势判断在历史已完成 Bar 上形成候选；候选在后续 5m Bar 上等待首次突破、正股确认、回踩和二次上攻。每次状态变化记录输入快照、Bar 时间、策略版本、规则结果和原因。

本文件只定义状态、转移条件、失效/过期规则和数据依赖。参数范围是待研究参数，不是生产阈值。所有缺失、过期、时间错位、源单位不可信或条款事实未核实的必需数据均返回 `UNKNOWN`；不得用 0、最近值或“默认安全”替代。

当前系统不具备把 `market_tick.ts` 解释为交易所事件时间的依据。Provider 盘中事件时间仍待正常交易时段验证，因此现阶段可以做历史结构盘点、离线信号原型和只读影子记录设计；**不能把基于该 ts 的新鲜度或精确事件先后关系标记为已验收**。

## 2. 状态机

### 2.1 状态定义

| 状态 | 含义 | 进入条件 | 允许的下一状态 |
|---|---|---|---|
| `NONE` | 不在蓄势池 | 初始状态；或上轮已退出且重新评估 | `WATCH_ACCUMULATION` |
| `WATCH_ACCUMULATION` | 蓄势观察池 | 已完成 5m Bar 的收敛/缩量/结构候选条件满足；基础数据有效 | `BREAKOUT_CANDIDATE`、`EXPIRED`、`INVALIDATED`、`NONE` |
| `BREAKOUT_CANDIDATE` | 首次突破候选 | 后续某根已完成 5m Bar 突破此前平台高点，并满足候选量能条件 | `TRIGGERED`、`PULLBACK_WAIT`、`EXPIRED`、`INVALIDATED` |
| `PULLBACK_WAIT` | 等待突破后的回踩 | 首次突破成立，但策略配置要求回踩确认；保存突破 Bar 高低点、平台边界和失效位 | `RETEST_CONFIRMED`、`TRIGGERED`（仅策略允许无回踩分支）、`EXPIRED`、`INVALIDATED` |
| `RETEST_CONFIRMED` | 回踩结构确认 | 规定窗口内回踩未破结构失效位，量能收敛/卖压减弱，后续已完成 Bar 重新转强 | `TRIGGERED`、`EXPIRED`、`INVALIDATED` |
| `TRIGGERED` | 通过策略条件的数据/风险门禁后的研究信号 | 触发规则成立，所有必需数据质量和风险准入结果均非 UNKNOWN/BLOCKED | `EXIT_WATCH`、`EXPIRED`、`INVALIDATED` |
| `EXIT_WATCH` | 已触发信号的退出/保护监控 | 触发后监控时间止损、结构破坏、均价线失守和市场风险 | `CLOSED_BY_RULE`、`INVALIDATED`、`EXPIRED` |
| `CLOSED_BY_RULE` | 研究信号按退出规则结束 | 退出条件触发；只记录模拟退出意图/影子价格，不代表真实成交 | `NONE` |
| `INVALIDATED` | 关键结构或前提失效 | 跌破失效位、正股联动前提消失、债券/正股状态异常、强赎/停牌等硬事件、数据被判无效 | `NONE`（需重新评估后重新入池） |
| `EXPIRED` | 候选超时或交易窗口结束 | 入池/突破/回踩等待超过配置期限，或进入禁止产生新信号的交易时段 | `NONE`（下一交易日按新 session 重评） |

### 2.2 转移规则

1. **NONE → WATCH_ACCUMULATION**
   - 仅使用已完成 5m Bar 及此前已完成 Bar。
   - 蓄势候选由区间振幅、均线压缩、量能收缩、动能衰竭/企稳等组成；不得要求同一根 Bar 同时缩量和倍量。
   - 候选需绑定 `pool_enter_bar_ts`、`platform_high`、`platform_low`、`invalid_level`、特征值和 FeatureSpec 版本。
   - 研究参数初始范围沿用 V1 策略规格：蓄势窗口 24–48 根 5m、区间振幅 3%–6%、MA 粘合宽度 1.0%–1.5%、量能收缩比 0.60–0.80；不得当作已验证门槛。

2. **WATCH_ACCUMULATION → BREAKOUT_CANDIDATE**
   - 当前 Bar 必须已完成；突破价与平台高点比较时，平台高点只取信号 Bar 之前的窗口，不能把当前 Bar high 纳入平台。
   - 当前 Bar 的量能与前序不重叠窗口比较，基准排除当前 Bar；volume provenance、单位、周期不可信时量能条件为 UNKNOWN。
   - 股债联动型策略必须检查正股已完成 Bar，且其事件时间不晚于决策时点；正股 Bar 缺失/迟到/停牌时不得用未来正股 Bar补齐。
   - 首次突破只形成候选，不自动等于可执行触发。

3. **BREAKOUT_CANDIDATE → PULLBACK_WAIT**
   - 保存突破 Bar 的 high/low/close、突破时量能、平台边界和结构失效线。
   - 默认研究窗口 1–3 根已完成 5m Bar；可比较首根追随与回踩确认两个独立子策略，不能把它们合并统计。

4. **PULLBACK_WAIT → RETEST_CONFIRMED**
   - 回踩低点未有效跌破策略失效位；回踩量能相对突破 Bar/前序基线收敛；收盘位置和价格重新转强条件同时满足。
   - 失效位的价格比较使用一致复权/价格基准；遇到转股价调整、除权、债券条款或数据修订时重新评估，不允许沿用旧价位而不留痕。
   - 回踩窗口超时进入 EXPIRED；有效跌破进入 INVALIDATED。

5. **BREAKOUT_CANDIDATE / RETEST_CONFIRMED → TRIGGERED**
   - 触发策略的技术条件已满足，且数据质量门禁、债券条款门禁、流动性门禁、账户/组合风险评估都返回可继续状态。
   - 风险中心的 BLOCKED、UNKNOWN、客户端状态不明、行情事件时间未认证、Bar 未完成、正股对齐不确定时，不生成买入卡/可执行触发；保留候选和阻断证据。
   - TRIGGERED 仅为研究信号，不等于订单提交。

6. **TRIGGERED → EXIT_WATCH → CLOSED_BY_RULE / INVALIDATED / EXPIRED**
   - 触发后 N 根 5m Bar 未继续走强：进入时间退出观察；N 是研究参数，需样本外校准。
   - 已完成 Bar 跌破突破阳线低点、平台失效位或策略定义的 VWAP/均价线保护位：记录退出/失效原因。
   - 大盘/行业系统性走弱、正股与转债明显背离、流动性恶化、条款风险升级：策略退出建议与账户级 CIRCUIT_BREAK 分开。普通技术转弱不能直接触发账户熔断。
   - 本策略的“退出提示”只写信号/影子退出事件；真实卖出仍必须走当前执行入口、风险评估、订单/Fill 账本与撤单恢复流程，不允许策略模块旁路执行。

### 2.3 全状态通用规则

- 每次转移记录：`symbol`、`strategy_id/version/hash`、`state_from/to`、`reason_codes`、`decision_as_of`、`bar_timestamp`、`exchange_ts`（未认证时为空/UNKNOWN）、`ingested_ts`、输入快照 ID/hash、FeatureSpec 版本、风险评估引用、创建时间。
- 幂等键至少为 `strategy_version + symbol + timeframe + bar_timestamp + signal_stage`；同一完成 Bar 重复轮询不得重复迁移或重复触发。
- Bar 必须按事件时间严格递增；重复、迟到、乱序、跨 session 或源修订数据需隔离并保留原因，不静默覆盖已产生的历史决策。
- 新交易日开始时，前一日未完成的盘中状态默认 EXPIRED；若未来研究跨日蓄势，必须另建明确的跨日状态策略和数据契约。
- 停牌、临时停牌、涨跌停不可成交、交易状态未知、Bar 缺口、时钟未来偏移、交易日历未加载/不可信均阻断新触发。
- 研究阶段建议将 09:30–09:35 的开盘噪音区间排除在新触发窗口之外；14:45 之后不创建新的日内突破触发。二者是待验证的 session policy，不是交易所制度事实；必须以正式交易日历/session 配置实现，并在回测中单独比较，不允许硬编码在指标公式中。午休时段不得合成 5m Bar。

## 3. 退出、失效与超时配置清单

| 规则 | 触发条件 | 动作 | 证据要求 |
|---|---|---|---|
| 蓄势池超时 | 入池后超过配置的交易 Bar 数仍未突破 | EXPIRED，移出当前观察池 | 入池时间、最后完成 Bar、期限参数版本 |
| 首次突破失败 | 突破候选后收盘重新回到平台内，或跌破突破 Bar 低点/失效位 | INVALIDATED 或 EXIT_WATCH | 突破 Bar、失效位来源、比较价格 |
| 回踩超时 | 1–3 根（研究区间）完成 Bar 内未确认 | EXPIRED | 回踩窗口计数、每根 Bar 的 OHLCV |
| 触发后不走强 | N 根完成 Bar 内无后续结构/收益确认 | EXIT_WATCH，产生时间退出提示 | N、最高/最低路径、MFE/MAE |
| VWAP/均价线失守 | 价格按策略定义跌破当日有效 VWAP，且 Bar 已完成 | EXIT_WATCH | 当日累计成交额/量来源、单位、时间覆盖 |
| 正股联动失效 | 正股反向、停牌、重大事件或联动 Bar 不可用 | INVALIDATED 或 UNKNOWN 阻断 | 正股代码映射、事件时间、状态源 |
| 流动性失效 | Spread/Depth/Amount/Participation 任一必要约束不可满足 | BLOCKED/EXIT_WATCH | 报价源、单位、时间、盘口有效性 |
| 强赎/重大条款 | 正式公告、最后交易日/转股截止日等事实进入有效期 | 按风险规则阻断新增风险或提示退出 | 公告原文来源、发布时间、生效日、条款版本 |
| 数据失效 | Bar 缺失/未完成/未来时间/来源不可信/采集长时间无更新 | UNKNOWN/BLOCKED，不产生触发 | 数据健康快照、source、时间戳、失败原因 |
| Session 结束 | 到达当日允许触发窗口终点 | EXPIRED；影子持仓按独立隔夜规则处理 | 日历版本、session 边界 |

所有阈值（N、超时长度、VWAP 失守容差、量价条件）必须放在版本化策略文件/参数集中，通过既有策略导入机制变更，不写成 Python 常量或 UI 默认值。

## 4. 数据依赖总表

状态机只消费有明确时间、单位、来源和质量标签的数据。下表区分“store.db 已确认存在/可用字段”“store.db 有接口但本轮未确认具体 schema/覆盖率”“需外部正式来源或尚未接入”。

| 数据域 | 状态机用途 | store.db 当前证据 | 缺口/外部依赖 | 当前可用性结论 |
|---|---|---|---|---|
| 转债实时/历史快照 | 价格、涨跌幅、成交量/额、溢价、转股价值、转股价、正股快照、盘口 | `market_tick` 已由用户只读核验：4,558,750 行；字段 `ts,code,name,price,chg_pct,open,high,low,volume,amount,premium,convert_value,convert_price,stock_code,stock_price,stock_chg,trading_status,market_phase,best_bid,best_ask` | 无 provider/source_feed、exchange_ts、ingested_ts、source_tz、sequence；`ts` 是本地 `datetime.now()` 秒级写入时间，`INSERT OR REPLACE` 同秒同 code 会覆盖；不能作为交易所事件时间 | 可用于历史快照研究，不能证明源事件时间/精确新鲜度 |
| 转债 5m/1m/15m OHLCV | 蓄势、平台、量能、MACD/KDJ、VWAP、回踩 | `store.py` 有 `merge_minute/load_minute`、`load_minute_page`；历史统计曾报告 minute_bar 438,570 行；本轮未取得当前本机各周期逐表 schema/覆盖率 | 必须核实 period、asset、bar timestamp 是开始/结束时间、is_closed、source_revision、volume unit/mode、缺失/重复/修订行为；1m、5m 的可用保留期和跨日覆盖不同 | 有本地分钟线能力，但当前不能仅凭总行数证明 5m Bar 完整、时间语义可信 |
| 转债日线 | 15m/日线背景、跨日趋势、历史资格 | `store.py` 有 `merge_daily/load_daily`；历史统计曾报告 daily_bar 252,621 行 | 核实复权口径、交易日、源修订、停牌日缺失语义和 as_of 读取；不要把当前修订历史回填到历史决策 | 有日线持久化接口，具体 schema/质量需本地只读核验 |
| 正股映射 | 绑定转债与正股、行业/板块关联 | `market_tick.stock_code`、`stock_price`、`stock_chg`；`store.py` 有 universe/profile/industry repository 接口 | 映射历史有效期、正股代码市场前缀、退市/换股/更名历史、正股 5m Bar 同源对齐和交易状态需确认 | 当前快照有映射字段；历史 point-in-time 映射和分钟联动仍待核验 |
| MACD/KDJ/MA/ATR/量比 | 指标与技术状态 | V2 `IndicatorService`、`FeatureSpec` 已有 MACD/KDJ/RSI/ATR/MA/EMA/volume_ratio；volume ratio 需 source allowlist、unit=手、mode=per_bar、period 匹配 | 当前 volume_ratio 的 SMA 窗口包含当前 Bar；策略所需“当前 Bar / 前序不重叠基准”应另定义 FeatureSpec，不可误复用成相同语义；需 golden vectors 和 warmup 验收 | 可复用指标计算栈，但需新增/审查策略特征契约，不重复造指标栈 |
| 转股溢价率/转股价值/转股价 | 估值分层、异常跳变 | `market_tick.premium/convert_value/convert_price` 已确认存在 | 当前快照字段的源、单位、有效日、历史修订和 PIT 可信度未知；转股价调整/下修/除权必须有生效时间及公告版本 | 仅能作为有来源标签的快照输入；不能单靠当前值构造历史官方事实 |
| 强赎进度与公告 | 新增风险门禁、最后交易日和转股截止日 | 本轮未确认 store.db 有可用的官方强赎事实/计数表；`market_tick` 不含这些字段 | 需要发行人/交易所正式公告、条款原文、触发观察窗口、有效转股价历史、公告发布时间/生效日/最后交易日/转股截止日、撤销/不强赎承诺及后续变更 | 外部正式事件依赖；未接通前为 UNKNOWN，不得用 `COUNT(close/convert_price>1.3,30)` 代替官方进度 |
| ST/退市/面值退市风险 | 资格过滤、风险标签 | 本轮未确认 store.db 有 point-in-time ST/退市状态表 | 需正股每日 ST 状态、风险警示生效/撤销日期、面值退市规则相关交易日收盘事实、停复牌和终止上市公告 | 外部/日频历史快照依赖；缺失时 UNKNOWN，不允许默认非 ST |
| 停牌/涨跌停/临时停牌 | 是否可形成信号/成交 | `market_tick.trading_status/market_phase` 有字段；Bar 表语义未确认 | 正式证券状态、交易所临停公告、价格限制和可成交状态需按日期/证券类别核实 | 实时快照有候选字段；历史 point-in-time 证据未验收 |
| 交易日历/session | 开盘噪音、午休、尾盘、Bar 完成 | 代码有 `trading_calendar` 与 loader；当前实现历史审计显示日历失败可能退化为周末判断，session 粒度不足 | 需要正式交易日/临时休市、竞价阶段、连续竞价、午休、收盘阶段、特殊交易日和时区版本 | 当前不够作为完整 Bar/触发时钟 |
| VWAP/盘口/成交可行性 | 突破承接、流动性门禁、滑点敏感度 | `market_tick` 有 `volume/amount/best_bid/best_ask`；分钟 Bar 有量能 provenance 校验 | VWAP 要求当日累计成交额/量口径统一；盘口深度/L2/逐笔委托尚未在已确认 schema 中证明；不能仅用 bid/ask 推断 depth | 基础快照可用，真实深度/可成交量需要外部/更细粒度数据 |
| 指数/行业状态 | 系统性走弱过滤 | store 有指数/板块相关模块的历史线索，但本轮未核验具体表/时间契约 | 指数/行业 5m Bar 同步、行业成分 point-in-time、停牌/缺失处理 | 需要独立静态审计和时间对齐 |
| 账户/组合/在途订单/客户端 | 交易准入和风险退出 | 不属于 `market_tick`；由独立 Paper/实盘账本和风险服务提供 | 必须从当前选定账户/账本读取现金、持仓、在途单、客户端状态、风控规则与证据；不能用行情库推断 | 需由统一 RiskAssessment/Execution Admission 接入；研究信号可与准入结果分离 |

## 5. `store.db` 当前已确认可直接支撑的研究字段

以下只是 schema/接口存在性，不代表字段质量、历史覆盖或 PIT 语义已经通过验收。

### 5.1 `market_tick`（已核验本机表）

- 价格结构：`price/open/high/low`
- 快照变化：`chg_pct`
- 成交信息：`volume/amount`
- 转债估值：`premium/convert_value/convert_price`
- 正股关联快照：`stock_code/stock_price/stock_chg`
- 状态/阶段：`trading_status/market_phase`
- 最优报价：`best_bid/best_ask`
- 快照时间：`ts`（本地写入秒级时间，不是已认证 exchange_ts）

### 5.2 分钟线、日线和主数据接口

`backend/stock_analysis/store.py` 提供：
- `load_minute(asset, code, period)` / `load_minute_page(...)`
- `merge_minute(asset, code, period, df, volume_metadata)`
- `load_daily(asset, code)` / `load_daily_page(...)`
- `load_universe()`
- `get_bond_profile_as_of(code, as_of_date)`
- `get_bond_profile_events_as_of(code, as_of_date)`
- 行业映射读写接口

这些接口证明应用有相应的数据访问抽象，不证明当前本地库每张表均存在、字段正确、覆盖完整或历史值满足 point-in-time。正式实现前应只读输出 schema fingerprint、每周期行数、最早/最晚 Bar、缺失/重复/乱序统计和 source/volume metadata 分布。

## 6. 需要独立外部/静态日频数据的字段

以下字段不应依赖实时 tick 临时推算，必须独立维护可追溯的历史快照/事件流：

- 正式强赎状态与进度：公告事实、有效转股价、观察窗口、达到触发条件的官方说明、是否决定强赎/不强赎、最后交易日、最后转股日、赎回登记日、赎回日及变更公告。
- ST/风险警示：生效、撤销、历史区间；不能用当前 ST 标签回填历史。
- 面值退市/终止上市风险：适用规则版本、每日收盘价事实、交易日累计计数、正式风险提示/终止上市公告。
- 转股价历史：初始转股价、派息/送转/配股调整、向下修正、修正生效日和公告证据。
- 债券基本条款：到期日、回售/赎回条款、剩余规模及其有效日期、上市/退市状态。
- 正股重大事项：停复牌、ST、退市、重大重组等事件的发布时间和生效时间。

每条记录至少包含 `source`、`source_document_id/url`、`published_at`、`effective_from/to`、`observed_at`、`revision`、`confidence/status` 和原始证据 hash。正式公告与推算冲突时，以适用条款和正式公告为准；冲突未解决则 UNKNOWN/BLOCKED。

## 7. 与现有 stock_analyze 的对接边界

1. **数据入口**：复用 V1 Store/现有 Provider 和 V2 Bar/Indicator/FeatureSpec，不在策略代码中直接访问 SQLite，也不新建第二套 MACD/KDJ。
2. **策略定义**：状态机参数与策略节点进入版本化策略文件/导入流程；不写 Python 默认常量，不手改策略数据库。
3. **时间契约**：Bar 的 `bar_timestamp`、`exchange_ts`、`ingested_ts`、`decision_as_of` 必须分离；5m Bar 仅在 session 结束且源已确认完整后标记 completed。跨资产特征按严格 PIT 对齐；不允许用本地 tick `ts` 冒充 exchange_ts。
4. **数据门禁**：必需输入缺失、未来时间、重复/乱序、跨 session、volume metadata 不可信、交易日历不完整、正股映射不确定、强赎/ST/退市状态未知时，策略结果为 UNKNOWN/BLOCKED，不能产生买入卡。
5. **风险门禁**：策略信号层负责技术结构与退出信号；Risk Center 负责账户/组合/条款/流动性/客户端与准入结果。减仓/撤单/退出等风险降低动作不能被开仓门禁错误阻断。
6. **执行边界**：本阶段仅离线回测和 Shadow Mode。Shadow Mode 只记录 signal/state/decision evidence 和理论成交观察，不调用 broker、不创建真实委托、不修改现有 Paper/Live 账本。
7. **影子指标**：起爆后 5/15/30 分钟收益分布、MFE/MAE、假突破率、回踩成功率、触发到可成交价延迟、价差/滑点敏感性、无法成交比例、UNKNOWN/BLOCKED 比例、按债券类型/溢价/规模/流动性/市场状态分组。
8. **发布门槛**：先独立 scalar reference，再同输入 V2 replay parity；再做时间序列 OOS/walk-forward、成本与滑点压力、影子运行和账本/风险门禁验收。未通过前维持 RESEARCH_ONLY。

## 8. 下一步只读核验清单（不运行交易、不写库）

1. 在用户本机对 `store.db` 只读列出 `minute_bar`、`daily_bar`、profile/event 相关表的 schema、索引、周期字段和样本时间范围。
2. 按 bond/stock 分别统计 1m/5m/15m/1d 覆盖、交易日缺失、重复/乱序、Bar 时间戳是开始还是结束、完成状态、volume source/unit/mode。
3. 抽样核对同一证券的 5m Bar 与 1m 聚合 OHLCV、成交量/额单位、午休和 session 边界；不把总行数当完整性证明。
4. 核对转债—正股映射历史与转股价/溢价率 as-of 快照是否可重放；核对强赎/ST/面值退市字段是否有正式历史来源。
5. 交易日历补齐前，暂不批准按 09:30–09:35/14:45 session 规则自动触发；先把它们作为独立实验变量。

## 9. 当前交付状态

- 状态机：设计已形成，未实现、未验证。
- `market_tick` 字段盘点：基于用户本机只读审计与 main 源码，字段存在性已确认；事件时间语义未认证。
- 分钟线/日线：应用接口存在；当前本机各表 schema、5m覆盖、Bar时间语义和volume provenance分布待只读核验。
- 强赎/ST/面值退市：当前未证明有完整 point-in-time 正式事件数据，列为外部/静态日频数据依赖。
- 执行：只允许离线/影子研究；不接入自动下单。
