# CB5M 行情 Provider 时间语义审计（2026-12-28）

## 结论

当前 EastMoney、Sina、Tencent 三个既有 Provider 均可提供历史/分钟 K 线标签，但从仓库中的请求字段、解析逻辑和测试样例，**不能证明这些标签是带交易所时钟语义的原始事件时间**。现有解析结果也没有同时携带可信的 `exchange_ts`、独立 `ingested_ts`、`source_batch_id`、契约版本和供应商证据 ID。

因此三者当前均为：

- 历史行情/研究用途：沿用现有 Provider 能力与既有数据质量规则。
- CB5M Shadow 可信实时入口：`UNKNOWN` / 不批准。
- `EXCHANGE_EVENT` 映射：禁止。
- 盘中触发和真实交易授权：禁止；不得通过配置或 UI 手工把状态改成 VERIFIED。

本审计只核对当前 main 的代码实现和仓库测试，不代表供应商对接口字段的正式承诺，也不代表完成了盘中网络抓包或交易所时钟校验。

## 逐源审计

| Provider | 原始 K 线时间字段 | 当前解析 | 可确认的语义 | 尚缺证据 |
|---|---|---|---|---|
| EastMoney | K 线字符串首字段（`f51`）；分时字符串首字段（`f51`） | `em_kline` / `em_trends` 将其作为 `date` / `datetime`，再由 `normalize_ohlc` 转成 pandas datetime | 数据源返回的 K 线/分时标签 | 字段正式定义、时区/偏移、标签代表 bar start 还是 bar end、修订/补发规则、原始事件时间、批次 ID |
| Sina | JSONP K 线对象的 `day` 字段 | `day` 重命名为 `datetime`，`pd.to_datetime` 解析为无时区时间 | 数据源返回的 K 线标签；代码注释记载曾观察到 5 分钟 bar 结束标签，但这是实现注释/实测描述，不是供应商契约 | 官方字段定义、时区、bar 边界规则、实时/历史接口一致性、修订规则、原始事件时间、批次 ID |
| Tencent | K 线数组 `bar[0]`，分钟格式 `%Y%m%d%H%M`，日线格式 `%Y-%m-%d` | `pd.to_datetime` 按格式解析为无时区时间 | 数据源返回的分钟/日线标签 | 官方字段定义、时区、bar 边界规则、返回时间是否为交易所事件时间、修订规则、原始事件时间、批次 ID |

### 快照接口

- EastMoney 当前批量报价请求字段为价格、涨跌、成交量/额、代码、名称及开高低等字段，不包含明确的事件时间字段。
- Sina 快照响应解析目前使用报价字段；不能把 HTTP 接收时间或本地抓取时间当作交易所事件时间。
- Tencent 快照响应也不能仅凭本地请求/接收时间形成可信 `exchange_ts`。

快照时间缺失时必须保留缺失，不得用 `datetime.now()`、响应头 Date、缓存更新时间或数据库写入时间填充 `exchange_ts`。这些值如有需要只能分别记录为接收/入库时间，并明确标注其来源。

## 横切风险

1. `backend/infrastructure/market_data/normalization.py` 只做列名、类型、排序和重复时间戳处理；它不会保留原始响应、时区偏移、源端事件时间或批次身份。
2. `MarketBar.timestamp` 默认 `Asia/Shanghai`、`bar_end`，但这是领域对象默认值，不是供应商证据。不得把该默认值解释为认证。
3. Sina/Tencent/EastMoney 的现有 DataFrame 时间列是 naive datetime；直接调用 `astimezone` 或附加 UTC 时区会产生伪精度。
4. 历史 K 线标签可能用于回测/研究，但不能证明某一根 bar 在何时被供应商发布、何时完成、何时被本系统接收。
5. 当前 Provider 代码没有为 CB5M 提供完整可信的 `source_batch_id`、`ingested_ts`、完成标记和版本化供应商证据。

## CB5M 接入准入条件

某一数据源只有在独立完成并归档以下证据后，才能为特定接口/周期/字段建立新的版本化契约：

- 供应商官方接口说明或可审计的正式数据协议，明确字段含义、时区、bar 标签边界、发布/修订行为。
- 脱敏原始响应样本，记录请求接口、参数、采集时刻、响应头、原始字段和值；不能只保存标准化 DataFrame。
- 交易时段现场样本覆盖早盘、午间休市、午后、收盘及非交易日；与交易所时间/权威时钟独立对照。
- 完成 bar 的判定规则及迟到、缺失、重复、回补、修订处理规则。
- 成交量单位、累计/区间模式、周期定义和债券/正股/指数各资产映射证据。
- 原始响应批次 ID 或由采集边界生成且不可混淆的 source_batch_id；独立记录本机 ingested_ts。
- 供应商、接口、周期、字段映射、时区规则、转换代码均绑定不可变 contract_version 和 evidence_id。
- 针对时区、午休、隔夜、未来时间、迟到数据、bar 未完成、成交量口径和重放一致性的自动化测试。

若供应商不提供交易所事件时间，仍可设计“供应商 bar 标签 + 本机接收时间”的另一种研究契约，但必须使用不同语义，不能命名为 `EXCHANGE_EVENT`，也不能用于当前 CB5M 可信盘中触发门禁。

## 当前代码安全状态

- `CB5MProviderRegistry` 默认批准清单为空。
- 不能通过 Provider 自报 `VERIFIED` 绕过代码内批准的 provider_id / contract_version / evidence_id allowlist。
- `TrustedCB5MBar.from_mapping` 只接受显式 `time_semantics=EXCHANGE_EVENT`、`provider_contract_status=VERIFIED`、UTC aware 时间及完整来源证据。
- 当前 HTTP scan 路由仍未接入该 Provider，`live_scan_status=NOT_WIRED`；即使未来注册了 Provider，也不自动获得实时触发授权。
- 本次审计未修改旧 Provider 的历史行情行为，未改变 V1 SQLite 时间字段，也未执行数据库迁移。

## 复核文件

- `backend/infrastructure/market_data/providers/eastmoney.py`
- `backend/infrastructure/market_data/providers/sina.py`
- `backend/infrastructure/market_data/providers/tencent.py`
- `backend/infrastructure/market_data/contracts.py`
- `backend/infrastructure/market_data/normalization.py`
- `backend/strategy_v2/application/cb5m_provider_registry.py`
- `backend/strategy_v2/application/cb5m_provider_contract.py`
- `tests/test_sina_source.py`
- `tests/test_tencent_source.py`

## 审计状态

`CODE_REVIEW_COMPLETE / VENDOR_EVIDENCE_PENDING / LIVE_PROVIDER_NOT_APPROVED`

下一步不是把任一现有时间字段强行映射为 exchange_ts，而是取得可审计的供应商协议和盘中原始样本；在证据满足前，继续维持 UNKNOWN 和 fail-closed。
