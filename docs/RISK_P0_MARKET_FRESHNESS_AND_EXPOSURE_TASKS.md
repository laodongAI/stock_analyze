# 风控 P0 行情时点、组合新鲜度与映射完整性任务规格

> 日期：2026-12-28  
> 适用范围：stock_analysis 风控模块；首期覆盖 A 股/可转债，契约需支持多市场扩展。  
> 状态：设计规格已登记；代码实现与本地验收未完成。  
> 数据库约束：本规格不授权安装数据库、执行 DDL、迁移数据或切换在线读写源。

## 1. 不可妥协的语义

1. 行情事件新鲜度只使用可信的 `exchange_ts`。禁止用本地采集/入库时间替代交易所事件时间。
2. 采集链路活性、入库延迟和重采诊断使用 `ingested_ts` 及其相对 `exchange_ts` 的差值。
3. 交易日、交易阶段、节假日、临时休市和集合竞价窗口由后端版本化 TradingCalendar 服务判定。
4. 任何时间字段缺失、时区不明、未来时间、源时间倒退或来源不可信，都必须显式返回 UNKNOWN/INVALID，不得默认健康。
5. 实时告警必须排除显式 replay/backfill 数据；但 replay 数据也不得覆盖实时最新值或清除既有告警。
6. 历史映射、行业分类和风险报告必须绑定当时可见的版本/快照；禁止用当前档案回写历史。
7. 组合结果必须暴露最弱有效时间锚点、未知/过期成分、阻断成分、映射覆盖率及降级原因。

## 2. 双时间戳与行情身份契约

### 2.1 字段

- `exchange_ts`: 源端事件时间，规范化为 UTC；源端只有本地时间时必须显式解析源时区，保留 `source_tz` 和原始时间文本。不能解析时为空并标记 UNKNOWN。
- `ingested_ts`: 本地接收/持久化时间，UTC；由可信系统时钟生成。
- `ts_precision`: `TICK_MS | SECOND | MINUTE_BAR | DAILY_CLOSE`。必须同时定义 timestamp 表示 bar start、bar end 还是事件生成时刻。
- `source_feed`: 行情通道/Provider 标识，如 websocket、poll、bar snapshot。
- `is_replay`: 明确标记回放、补录和历史重放。
- 建议保留 `source_tz`、`raw_timestamp`、`source_event_id`、`source_sequence`、`event_time_quality`、`batch_id`、`symbol`、`market`、`asset_type`。

### 2.2 派生时间量（不可混用）

- `event_age_sec = now_utc - exchange_ts`：事件年龄，只用于行情新鲜度。
- `ingest_age_sec = now_utc - ingested_ts`：本地记录年龄，只用于链路活性/存储诊断。
- `ingest_lag_sec = ingested_ts - exchange_ts`：事件到本地接收的链路延迟。不得错误计算为 `now_utc - ingested_ts`。
- 若任一差值为负，返回时钟/时间契约异常；不能用 `max(0, delta)` 静默吞掉。

### 2.3 持久化边界

- 先审计当前 SQLite/其他在线库的 schema、写入方、读取方和历史数据语义。
- `market_tick_latest` 可作为目标“最新值”逻辑模型，但不能直接照搬为 DDL；现有存储引擎和唯一写源未冻结前不创建表、不改 schema。
- 最新值表与追加式审计历史分离。审计历史至少保留 batch/source identity、两时间戳、精度、replay 标志、原始时间、lag、解析结果和拒绝原因。
- 幂等键必须依据 Provider 的事件身份契约制定；不能仅按相同时间戳去重，避免合法同毫秒多事件被误删。
- replay/backfill 不得覆盖实时最新值；如需历史修订，保留修订来源及版本。

## 3. TradingCalendar 服务

统一接口至少提供：

- `get_session_state(market, now_utc)`
- `get_session_windows(market, trade_date)`
- `get_current_session_open_utc(market, now_utc)`
- `get_last_session_close_utc(market, now_utc)`
- `get_next_session_transition(market, now_utc)`
- `is_trading_day(market, trade_date)`

返回交易所/市场、交易日、日历版本、时区、session state、当前窗口起止和来源。状态至少区分：
`CALENDAR_UNKNOWN`、`NON_TRADING_DAY`、`PRE_MARKET`、`OPENING_AUCTION`、`AUCTION_BREAK`、`MORNING_SESSION`、`LUNCH_BREAK`、`AFTERNOON_SESSION`、`CLOSING_AUCTION`、`AFTER_HOURS`、`SPECIAL_CLOSED`。

A 股首期窗口按正式交易所规则配置并版本化，不能将时间常量散落在服务或前端。用户建议的 09:15–09:25、09:30–11:30、13:00–14:57、14:57–15:00 作为待核对配置；必须显式处理 09:25–09:30 等集合竞价间隔。不同交易所、资产和 feed 的可用阶段可能不同。

多市场扩展必须以 market/exchange calendar profile 配置，不能假设所有市场都使用 Asia/Shanghai 或同一时段。日历缺失时返回 UNKNOWN，禁止自动推断为休市。

## 4. Freshness 评估规则

### 4.1 结果契约

统一输出：
`session_state`、`freshness_status`、`exchange_ts`、`ingested_ts`、`event_age_sec`、`ingest_age_sec`、`ingest_lag_sec`、`ts_precision`、`source_feed`、`is_replay`、`is_trading_blocking`、`reason_code`、`calendar_version`、`threshold_policy_version`。

状态至少包含：
`FRESH`、`DEGRADED_LAG`、`STALE_ALERT`、`STALE_EXPECTED_CLOSED`、`REPLAY_STUCK`、`MISSING_DATA`、`UNKNOWN`、`INVALID_TIMESTAMP`。

### 4.2 判定顺序

1. 先验证时间解析、UTC/时区、未来时间、事件时间倒退、来源质量、replay 标志。
2. 通过 TradingCalendar 获取市场当前阶段。
3. 休市/午休/节假日：显示最后有效交易事件时间，状态为 EXPECTED_CLOSED 或 MISSING_DATA；不按盘中 TTL 报警，但不能把缺失数据标为 FRESH。
4. 交易窗口：按 `exchange_ts`、feed 类型、精度、市场阶段及可配置阈值判定 FRESH/DEGRADED/STALE。
5. `ingested_ts` 只用于诊断链路是否仍在接收、接收延迟是否异常。
6. `is_replay=true` 的记录不参与实时告警恢复或实时 latest 覆盖；历史回放需走独立评估模式。

### 4.3 重采/冻结检测

仅比较两次相同 `exchange_ts` 不足以证明卡死：轮询源在无新成交时可能合法返回同一行情快照。必须根据 feed 语义、序列号/事件 ID、源端心跳、报价字段变化和交易窗口建立检测规则。检测输出需区分：
- Provider 没有新事件但连接心跳正常；
- Provider/采集器连接中断；
- 重复旧响应持续入库；
- 事件时间冻结或倒退；
- replay/backfill 注入实时通道。

`REPLAY_STUCK` 必须有可审计证据，不能仅因同一时间戳重复两次就触发。

### 4.4 阈值策略

外部建议的 TICK_MS/SECOND/MINUTE_BAR/DAILY_CLOSE 阈值只作为候选初值，不直接成为全市场固定规则。阈值按 market、asset_type、source_feed、ts_precision、session_state 和 Provider SLA 版本化。DAILY_CLOSE 不应用 tick 级实时阈值。盘中 warn/stale 及延迟容忍需使用真实源分布验证后启用。

## 5. 组合最弱新鲜度传播

### 5.1 分层而非一个时间戳包打天下

分别计算并返回：
- NAV/持仓估值新鲜度；
- 转债行情新鲜度；
- 正股联动行情新鲜度；
- 行业/信用/发行人分类快照新鲜度；
- 组合交易准入状态。

转债自身 mark-to-market 通常依赖转债报价；正股行情缺失应降级正股联动/压力模型，不应在未经领域证明时自动把转债自身估值也判为失效。

### 5.2 组合锚点

对参与某一特定计算的有效成分，取该计算所需输入的最弱 `exchange_ts` 作为 `effective_as_of_exchange_ts`，并返回 `weakest_symbol`、`weakest_input_type`、`max_ingest_lag_sec`、`missing_symbols`、`blocking_symbols`。不同市场/不同 session 的事件时间不可不加说明地直接比较；必须保留 market/timezone/calendar version 和输入类型。

估值未知、时间未知的正市值成分不能被静默排除。清仓/非正市值成分按账本状态排除并保留排除原因。组合总市值与映射覆盖率的分母必须说明是否含估值未知项。

### 5.3 状态传播

硬阻断、累计 stale 权重、缺失/延迟降级、休市预期状态分别输出。外部建议的单券 5% / 累计 15% 仅登记为候选风险参数，必须经过真实持仓分布回测、误阻断评估、版本审批后才能生效。任何 `is_trading_blocking=true` 的输入都应传播到相应依赖该输入的准入门禁；但诊断状态与实际交易 Guard 的授权边界仍须分离。

每个正股/行业/信用分组独立计算 `group_as_of_exchange_ts`、`mapped_coverage_pct`、`freshness_status` 和缺失成员。映射覆盖率低于 100% 时至少 PARTIAL，不输出完整分散度结论。

## 6. 正股映射与行业分类 PIT 契约

每条转债风控视图需包含：
- `cb_symbol`
- `underlying_symbol`
- `underlying_status`: MAPPED / FALLBACK_CACHE / UNMAPPED / DELISTED_OR_SUSPENDED
- `underlying_source`: MASTER_TABLE / LAST_KNOWN_SNAPSHOT / MANUAL_OVERRIDE / NONE
- `underlying_effective_date`、`observed_at`、`source_batch_id`
- `industry_taxonomy`、`taxonomy_version`、`industry_code`、`industry_name`
- `industry_status`: ACTIVE / PENDING_RECLASS / UNCLASSIFIED
- `industry_change_flag`: NONE / TAXONOMY_SHIFT / VERSION_UPGRADE / MANUAL_FIX
- `industry_effective_date`、`pending_industry_code`、`fallback_reason_code`

回退优先级：
1. 当前时点已生效且经审批的人工覆盖（必须含审批人、有效期、原因）。
2. 当前时点有效的权威主档。
3. 最近一次有效历史快照（必须标记 FALLBACK_CACHE 和 stale mapping）。
4. 无证据则 UNMAPPED，underlying_symbol=null。

行业变更生效前按旧分类聚合并提示待生效变更；生效后按新分类聚合。历史报告只使用当时有效且当时已观测的分类版本，禁止回写。缺失分类进入独立 UNCLASSIFIED 桶，不能塞入“其他”。

映射缺失/冲突/回退、行业变更、人工覆盖与过期必须追加式审计。审计应包含账户/标的、事件类型、严重度、旧新映射/分类、有效日、观测时间、源批次、当时权重、证据快照、操作者和关联报告。幂等键需包含源批次及事件身份；人工覆盖过期应追加 OVERRIDE_EXPIRED，不更新覆盖旧审计事件。

## 7. API / 前端契约

后端生成语义状态、label/tone、原因码、格式化 tooltip 和阻断标志；前端只展示，不计算 session、不自行算 freshness、不二次缩放百分比。

徽标最少字段：
`label`、`tone`、`session_state`、`freshness_status`、`is_trading_blocking`、`exchange_ts`、`ingested_ts`、`event_age_sec`、`ingest_age_sec`、`ingest_lag_sec`、`weakest_symbol`、`blocking_symbols`、`mapped_coverage_pct`、`reason_code`、`tooltip`。

Pydantic/OpenAPI 与 TypeScript DTO 必须字段逐项对照，枚举一致，nullable/optional、百分数单位和 UTC 格式一致。前端禁止使用 `new Date()` 推断交易阶段，禁止自行计算时间差，禁止重复乘 100。

## 8. 压力测试依赖与确定性范围

- 先实现可解释的转债自身价格直接冲击（例如 -5/-10/-20%），结果绑定持仓输入快照、价格时间锚点、公式版本、场景版本、费用假设和输入 hash。
- 正股冲击联动模型必须有经过校准的模型版本、训练/验证样本、Delta/Gamma/溢价/流动性等参数来源；否则返回 MODEL_NOT_CALIBRATED / UNKNOWN，不生成账户损失数值。
- 报告必须绑定 mapping/taxonomy 版本、source_batch_id、freshness 降级和 mapping_audit_ids。

## 9. 实施顺序与任务拆分

### P0 — 当前必须先收口
- RISK-P0-01：审计百分比/金额/时间字段契约；仅核对，不重开已被用户否定的“持仓比例重复乘 100”问题。
- RISK-P0-02：Provider 原始时间字段盘点；列出所有行情写入口、源时间解析、接收时间、缓存覆盖、补录和 replay 路径。
- RISK-P0-03：TradingCalendar 正式日历与 session profile 审计；覆盖交易日、调休、节假日、午休、集合竞价、特殊休市和多市场配置来源。
- RISK-P0-04：定义 FreshnessResult 和双时间戳契约；区分 event_age、ingest_age、ingest_lag。
- RISK-P0-05：实现单标的 freshness evaluator；先纯函数和契约测试，不接 Guard、不改数据库 schema。
- RISK-P0-06：分别验证休市静默、午休、盘中断流、源时间冻结、重采、乱序、未来时间、缺失时间和 replay 隔离。
- RISK-P0-07：组合 NAV/持仓估值/正股联动/行业映射 freshness 分层传播设计和测试。
- RISK-P0-08：Pydantic/OpenAPI 与 TypeScript DTO 契约对照。
- RISK-P0-09：使用真实本地账户数据验收；未验收前状态只能为待本地验收，禁止宣称风控门禁完成。

### P1 — P0 验收通过后恢复
- RISK-P1-01：组合分层最弱时间传播与分组 coverage。
- RISK-P1-02：PIT underlying mapping / industry taxonomy 版本化读取。
- RISK-P1-03：UNMAPPED/UNCLASSIFIED/FALLBACK/TRANSITIONING 分桶和前端展示。
- RISK-P1-04：追加式 mapping/taxonomy audit log。
- RISK-P1-05：直接价格冲击压力测试与不可变输入快照。
- RISK-P1-06：校准后的正股联动模型（没有足够数据前保持 UNKNOWN）。
- RISK-P1-07：风险解除追加式历史与止损券商证据。
- RISK-P1-08：前端风控总览优化与真实账户验收。

## 10. 重要设计纠偏与禁止事项

1. 不能把 `ingest_lag_sec` 和 `ingest_age_sec` 混为一谈。
2. 不能将同一 `exchange_ts` 重复两次直接认定为重采冻结；必须遵循 Provider feed 事件语义。
3. 不能把跨市场、跨交易阶段的最小时间戳不加上下文地当成全组合新鲜度。
4. 不能把正股行情缺失直接等同于转债自身 mark 无效；需按计算依赖分层。
5. 不能让 `is_replay` 绕过数据缺失门禁或覆盖实时最新记录。
6. 不得直接启用未经验证的 5%/15% stale 权重阈值。
7. 不得把用户建议的示例时间/阈值直接写死为全市场规则。
8. 不执行 MySQL/SQLite DDL、数据迁移或在线数据库切换，除非用户另行明确授权并通过数据库门禁。
9. 不运行 pytest、前端 build 或 GitHub Actions；提供本地命令由用户执行并回传结果。
10. 一个工作包一个可独立审查的提交；用户本地验收前不叠加下一个需要依赖该结果的代码包。
