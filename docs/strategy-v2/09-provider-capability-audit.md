# Provider 能力审计与能力契约

> 审计基线：main `99021f70227a2cb85082ea18ab12909506596bcb`
> 当前状态：能力声明和基础规范数据对象已加入代码；声明依据静态适配器实现，不代表线上可用性。
> 未连接用户本机行情环境，未执行在线探测、pytest、数据库读写或迁移。

## 1. Provider 注册

当前统一注册表包含三路 Provider：

- `eastmoney`
- `sina`
- `tencent`

AkShare适配器仍未纳入统一注册链；独立 bid/ask 查询不能被解释为全市场L1/L2或逐笔能力。

## 2. 机器可读能力契约

新增 `backend/infrastructure/market_data/providers/capabilities.py`：

- 不可变 `ProviderCapabilitySpec`，声明资产、分钟周期、日线、单次历史请求根数上限、请求/裁剪模式、数据粒度、字段、单位和时间语义。
- 能力标注 `verification=static_code` 与 `live_availability=not_runtime_verified`，防止把代码存在误报为线上可用。
- `completed_bar_status=not_provided`：现有适配器未向统一契约提供Bar完成状态，调用方不能据此推断最后一根Bar已收盘。
- L1、L2、逐笔、委托事件和撤单事件明确列入不支持能力。
- 注册表初始化时校验Provider与能力声明一一对应；未知Provider或声明漂移失败关闭。

### 当前声明矩阵

| Provider | 分钟周期 | 单次历史根数上限 | K线成交额 | 统一成交量 | 时间标签 | 线上验证 |
|---|---|---:|---|---|---|---|
| EastMoney | 1/5/15/30/60 | 5000（1m trends另受ndays窗口约束） | 未保留 | 手 | Bar结束时间 | 未验证 |
| Sina | 1/5/15/30/60 | 1970 | 有 | 手（minute_window/daily） | Bar结束时间 | 未验证 |
| Tencent | 1/5/15/30/60 | 800 | 未保留 | 手 | Bar结束时间 | 未验证 |

以上上限是适配器单次请求上限，不是数据源对任意标的、任意时期都具备对应历史覆盖的保证。Sina/Tencent按最近N根请求后本地裁剪；不能保证较早窗口完整。EastMoney 1m 使用分时 trends 路径，当前默认窗口有限。

## 3. 字段与单位解释

- `minute_window()` / `daily()` 的成交量出口按现有实现归一为“手”。
- 低层 `kline()` 不应被视为统一单位出口；尤其 Sina 原始K线成交量仍是数据源单位。
- Sina K线含 amount；EastMoney与Tencent当前规范化K线解析未保留 amount。因此不能把 amount-based 特征声明为三源通用能力。
- quote接口不同：统一能力矩阵对通用 `quotes()` 的成交量单位保守标为 provider-native；部分 `bond_quotes()` 已单独归一，不能把这个结果推广到所有快照接口。
- 时间戳按 Asia/Shanghai 的交易所本地时间解释，现有返回通常为无时区 pandas 时间；本契约没有伪造 timezone-aware 时间戳。
- 现有适配器未统一提供Bar完成状态、源端时间戳、采集时间和延迟指标。

## 4. 规范数据对象

新增 `backend/infrastructure/market_data/contracts.py`：

- `MarketBar`：统一OHLCV、成交量单位、可选成交额及单位、时间戳时区/开始结束语义、source timestamp、ingested_at、completed、source/conversion version。
- `QuoteSnapshot`：统一快照价格、可选成交量/成交额及单位、时间来源和质量状态。
- `DataQuality`：完整/部分/过期/未知状态、缺失字段、警告和可选延迟。
- 三类对象均不可变；校验数值、单位、资产和OHLC关系。
- 上游没有提供的 `source_timestamp`、`ingested_at`、`completed` 保持 None/unknown，不从本地抓取时间或Bar位置推断。

本轮只建立规范数据对象和校验，不改动现有Provider返回类型，不把旧调用方强制切换到新模型，避免破坏现有回测/存储语义。

## 5. 本次代码变更

- 新增不可变 ProviderCapabilitySpec 和能力查询函数。
- Provider registry 暴露 `get_market_data_provider_spec()` / `list_market_data_provider_specs()`。
- 注册时强制校验Provider与能力声明一致。
- 新增规范化 `MarketBar`、`QuoteSnapshot`、`DataQuality`。
- 新增契约测试覆盖注册一一对应、不可变性、历史上限、成交额字段、周期、单位、时间语义、不支持能力、OHLC校验和缺失元数据语义。

## 6. 尚未完成的工作

1. 将三路Provider的实际输出适配到规范模型，同时保持旧接口兼容并补同输入回归测试。
2. 对规范数据对象加入源字段映射和明确的volume conversion version，确认Sina分资产转换和实时快照的单位边界。
3. 用用户本机运行结果验证实际历史覆盖、字段缺失率、时间标签和实时可用性，再更新 verification 状态。
4. 将能力契约接入策略编译/运行准入，禁止依赖不满足的数据粒度或字段。
5. 之后进入 FeatureSpec，修复特征单位、公式和窗口语义。

**准入原则：** 未验证的线上能力不能用于策略运行承诺；没有历史L1/L2/逐笔数据的微观结构特征不得进入历史回测；缺失的成交额、Bar完成状态或时间戳证据不得用猜测填补。
