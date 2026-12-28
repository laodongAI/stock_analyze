# 风控 P0 Provider 双时间戳与交易日历源码审计

> 日期：2026-12-28  
> 基线：当前 main 文件内容静态审查；不代表本机数据库/运行时验收。  
> 范围：行情 Provider、market_tick 持久化、market data health、TradingCalendar、RiskAdvisor。  
> 结论：双时间戳目前没有完整落地；现有 tick 时间戳是本地写入时间。交易日历已有日期加载能力，但 session 语义和失败策略不足以作为风控新鲜度判定依据。

## 1. 关键文件与审计证据

| 文件 | 当前职责 | 关键发现 |
|---|---|---|
| `backend/infrastructure/persistence/repositories/v1_market_ticks.py` | V1 SQLite market_tick 读写 | `append_market_tick()` 使用 `datetime.now().strftime(...)` 生成 ts，再将全市场比价快照写入 `market_tick.ts`；Provider 行情事件时间未被持久化。 |
| `backend/stock_analysis/bonds.py` | 比价表主/备 Provider | EastMoney 请求字段列表未包含明确事件时间字段；DataFrame 映射只保留价格、涨跌、成交量、正股和转股字段。新浪/腾讯备用报价输出也只保留报价值，没有事件时间字段。 |
| `backend/infrastructure/market_data/providers/sina.py` | 新浪快照 | `quotes()` 解析价格、昨收、涨跌、开高低、成交量/额和 pre_open；未解析源事件时间。 |
| `backend/infrastructure/market_data/providers/tencent.py` | 腾讯快照 | `quotes()` 解析价格、昨收、涨跌、开高低、成交量/额和 pre_open；未解析源事件时间。 |
| `backend/application/services/market_data_health.py` | 进程内采集健康 | 保存 last_success_at/last_received_at/last_bar_timestamp；last_received_at 缺省时以本地 now 填充。latency_ms 是本次请求耗时（monotonic），不是 exchange→ingest 延迟。 |
| `backend/domains/market/trading_calendar.py` | 交易日与时段判断 | 仅有单一 Asia/Shanghai；交易日判断在 calendar 未加载时按周末推断；交易时段为 09:30–11:30 和 13:00–15:00 粗粒度布尔值。 |
| `backend/application/services/trading_calendar_loader.py` | 日历加载 | Provider 失败时返回 False 并降级为“按周末判断”，不能将工作日节假日标记 UNKNOWN。 |
| `backend/infrastructure/market_data/providers/akshare_calendar.py` | 交易日历 Provider | 只拉取交易日期集合，未返回日历来源版本、发布批次、session window、特殊临时休市元数据。 |
| `backend/application/services/risk_advisor.py` | 风控诊断 | `fresh()` 对 position/quote 使用固定 180 秒阈值；V2 mark/as_of 直接取 market_tick 的 ts，因此当前实质上把本地入库时间当成行情新鲜度。 |

## 2. 已确认问题

### P0-A：market_tick.ts 不是 exchange_ts

`SQLiteV1MarketTickRepository.append_market_tick()` 在写入时为整批快照生成一个本地时间戳。当前字段中没有独立 exchange_ts、ingested_ts、source_feed、ts_precision 或 is_replay。

因此：
- 连续轮询同一份旧行情也会获得新的 ts，旧行情可能被显示为新鲜。
- 该字段只能作为本地快照入库/采集时间的近似值，不能证明行情事件时间。
- 历史 market_tick.ts 不能在没有原始证据的情况下回填为 exchange_ts。
- 任何迁移都必须保留旧 ts 语义，不能静默重命名或重解释。

### P0-B：Provider 快照当前没有可用事件时间契约

主比价链 fetch_comparison 请求的 EastMoney fields 中没有已核实的交易所事件时间字段；DataFrame 映射也未保存源时间。新浪/腾讯 quotes() 的标准化输出没有源时间字段。

这意味着目前不能仅靠调整 RiskAdvisor 或扩大/缩小 MAX_AGE_SECONDS 实现可信 exchange_ts freshness。必须先在本机对真实 Provider 原始响应做只读采样，核实是否存在可用字段、字段语义、时区、精度、每只证券时间是否一致；如果 Provider 只给采集快照而不提供事件时间，应将 event_time_quality 标为 UNKNOWN，而不是伪造。

### P0-C：采集健康指标不能代替事件时间新鲜度

market_data_health 的 last_success_at 表示请求/同步成功时间；last_received_at 在调用方未传值时被本地 now 填充；latency_ms 表示请求执行耗时。它们可用于链路状态和接收侧诊断，但不是事件生成时间，也不是 ingest_lag。

需拆分：
- request_started_at / request_completed_at
- ingested_ts
- exchange_ts（仅源端确有可靠字段时）
- provider event/sequence identity
- event_age / ingest_age / ingest_lag

### P0-D：交易日历缺少风控所需的 session 与 fail-closed 语义

当前日历加载失败会按周末规则继续判断；交易日只区分 weekday/weekend + holidays。时段判断用 09:30–11:30 和 13:00–15:00，包含边界分钟，未分开 opening auction、auction break、closing auction、lunch break、after hours、special closed。单一 Asia/Shanghai 不适合多市场扩展。

风险：工作日节假日日历加载失败时可能被误判为交易日；午休/集合竞价/收盘阶段无法准确分类；盘中与非交易时段逻辑无法可靠区分。

### P0-E：风控新鲜度当前依赖固定 TTL

RiskAdvisor 的 `fresh()` 以解析后的 ts 与 now 比较，固定 MAX_AGE_SECONDS=180。对于 market_tick，这个 ts 当前是本地写入时间；对不同 feed/精度/市场阶段也没有独立策略。此实现不能满足“只认 exchange_ts”的要求。

## 3. 不应直接照搬的外部伪代码

1. `ingest_lag_sec` 应是 `ingested_ts - exchange_ts`；`now - ingested_ts` 是 ingest_age。
2. `max(0, now - exchange_ts)` 会吞掉未来时间/时钟偏差，应将负值标记 INVALID。
3. 相同 exchange_ts 重复返回不必然是卡死；轮询快照可能合法无变化，需结合 feed 心跳、序列号、报价字段和 Provider SLA。
4. 5%/15% stale exposure 阈值是候选参数，不可未经回测/审批启用。
5. CB mark 与正股联动 freshness 必须分层，正股缺失不能未经证明直接使 CB 自身估值失效。

## 4. 需要本机只读证据

远端源码无法确认当前安装的 Provider 版本、真实返回字段、历史数据库 schema 和运行时缓存状态。用户本机下一步只需采集以下只读证据，不写库：

- 当前 V1 `market_tick` 的 PRAGMA table_info、索引和最近若干行的字段样例（脱敏证券代码可保留市场前缀；不导出账户数据）。
- EastMoney 比价接口、Sina quote、Tencent quote 的原始响应字段名及一只测试证券的时间相关字段；隐藏账号/token/cookie。
- 当前交易日历是否已加载、交易日集合覆盖范围、最近刷新时间和 Provider 版本。
- 风控 API 中 tick.ts、position.as_of 和 health.last_received_at 的实际样例及其时区。

在获得上述证据前，不实现 exchange_ts 数据库字段或 DDL；先冻结 Provider event-time capability contract。

## 5. 下一独立工作包

**RISK-P0-02A：Provider 原始事件时间能力核验（待本地只读采样）**

交付：
1. 为 EastMoney/Sina/Tencent 分别建立字段能力矩阵：源字段、语义、时区、精度、标的级/批次级、是否可信。
2. 证明是否能取得逐标的 exchange_ts；如不能，明确 UNKNOWN 和可接受的替代健康语义。
3. 盘点 fetch_comparison、备用行情、market_tick append、health observer、缓存与回放/补录调用方。
4. 提供只读 PowerShell/Python 命令，不执行 DDL/写库。
5. 用户回传真实原始响应后再设计兼容性字段/存储迁移。

本包完成标准：Provider 事件时间能力有原始样本和语义证据；未具备能力的 Provider 明确标记 UNKNOWN。源码静态审查不等于本地验收。


## 6. 补充静态核查：原始快照中存在待验证的时间槽位（2026-12-28）

本次进一步检查 Provider 原始响应解析器后，发现需要在本机采样中重点核验的候选字段。以下仅是源码解析位置/接口字段线索，不构成时间语义已确认：

| Provider | 原始响应线索 | 当前解析行为 | 证据状态与限制 |
|---|---|---|---|
| EastMoney fetch_comparison() | 请求字段为 f2,f3,f5,f6,f12,f14,f15,f16,f17,f229,f230,f232,f234,f235,f236,f237；映射字段均用于价格、成交量、正股关联、转股价/价值/溢价 | 未保留时间字段 | 当前请求字段列表没有明确时间字段；需对原始 JSON 的键集合与接口实际响应做一次本机核验，不能推断某个 f 字段就是事件时间。 |
| Sina snapshot | 原始 hq_str_<symbol> 响应按逗号分隔；解析器要求至少 32 个字段 | quotes() 读取名称、价格、成交量等字段，未输出尾部日期/时间字段 | 末尾字段存在候选时间槽位，但本轮未取得原始响应样本，也未由当前代码注释确认索引/语义；必须采样确认日期、时间、时区、精度及其是否为该证券更新时间。 |
| Tencent snapshot | 原始 v_<symbol> 响应按 ~ 分隔；Provider 文档注释明确 [30] 为时间 | quotes() 读取价格等字段，未把 [30] 放入标准化 DTO | [30] 是明确的时间候选字段，但仍需本机样本验证格式、时区、更新语义（交易时间/服务器快照时间）、是否逐证券提供；不能直接视为交易所事件时间。 |
| Sina/Tencent K-line | K 线解析器把源端 day / bar 时间字段规范化为 datetime | 输出 bar 时间，不带独立接收时间与事件时间质量标记 | 这是 bar 时间，不应与 tick/quote event time 混为一谈；还需明确时间表示 bar start 还是 bar end。 |

### 本轮结论修订

1. 不应笼统表述为“新浪/腾讯原始响应没有时间字段”。更准确的结论是：当前实时快照标准化 DTO 没有保留源时间；腾讯源码明确存在 [30] 时间槽位，新浪原始响应尾部存在待核验时间槽位。
2. 这并不改变 market_tick.ts 是本地写入时间的事实，也不证明上述字段等于交易所事件生成时间。
3. RISK-P0-02A 的本机采样必须输出原始字段位置和值（仅一只公开证券样本即可），并验证格式、时区、精度、更新语义和逐标的粒度。字段语义不能由字段名或常见接口经验代替。
4. 在完成样本验证前，三个 Provider 的 event_time_quality 均不得被标记为 VERIFIED；任何未证实来源均保持 UNKNOWN。
