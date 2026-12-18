# Provider 能力审计（静态代码审计）

> 审计基线：main `e58cef5a5e9079fc4a446de60595b2a8f7c1ff23`
> 状态：静态代码审计已完成；未连接用户本机行情环境，未验证实时可用性、历史实际覆盖区间或供应商当前服务状态。
> 本文是第一阶段交付，不代表统一 Provider 能力契约已经实现。

## 1. 当前 Provider 结构

### 已注册的统一行情 Provider

`backend/infrastructure/market_data/providers/registry.py` 当前注册三路：

- `eastmoney`
- `sina`
- `tencent`

统一接口定义位于 `backend/application/ports/market_data.py`（`MarketDataProvider`）。接口包含股票/转债代码转换、K线、分钟窗口、日线、报价及股票/转债/指数报价方法。

### 尚未纳入统一注册表的适配器

- `AkShareBondProvider`：提供转债实时现货、分钟历史、日线历史、指数日线和正股 bid/ask 查询。
- `AkShareDailyProvider`：提供正股/指数日线。
- 这些适配器目前不是 `MarketDataProvider` 注册表成员，不能被视为统一 Provider 链路已具备的能力。

## 2. 能力矩阵（按代码声明/实现，不代表线上可用性）

| Provider | 日线 | 分钟K线 | 快照报价 | 成交额字段 | 盘口/L2/逐笔 | 代码层历史限制 |
|---|---|---|---|---|---|---|
| EastMoney | 支持 | 1/5/15/30/60等；1m走 trends 接口 | 支持 | 当前K线解析只取前6列，未纳入 amount | 统一接口未提供 | K线请求上限5000；1m trends 默认 ndays=5 |
| Sina | 支持 | 1/5/15/30/60 | 支持 | K线解析含 amount；统一契约未定义字段保证 | 统一接口未提供 | 单次最多1970根，分钟窗口按最近根数估算后裁剪 |
| Tencent | 支持 | 1/5/15/30/60 | 支持 | K线解析只保留OHLCV，未保留amount | 统一接口未提供 | 单次最多800根 |
| AkShare adapters | 日线 | 转债分钟历史 | 转债实时现货/正股bid-ask方法 | 依赖具体AKShare端点 | 仅有单独bid/ask查询入口；未形成统一盘口/逐笔契约 | 端点/客户端版本相关，尚无统一能力声明 |

周期支持不能简单理解为历史深度相同。尤其 1m 历史覆盖，Sina/Tencent单次根数限制与EastMoney trends接口窗口均可能不足以支撑长区间样本外回测。

## 3. 发现的契约缺口

### P0-A：Provider Protocol 缺少能力声明

当前 Protocol 只规定方法签名，没有机器可读声明：

- 市场、品种、代码覆盖范围；
- 支持周期和每周期历史深度；
- 历史起止范围、分页/窗口截断语义；
- 实时/历史、Bar/L1/L2/逐笔/公告等粒度；
- 时间戳时区、Bar时间标签（开始/结束）、数据延迟；
- 价格复权口径；
- 字段映射、单位、空值语义；
- 回测、模拟、影子盘、实盘用途许可。

因此策略编译/准入阶段无法可靠判断依赖能力是否被当前 Provider 满足。

### P0-B：规范化返回类型不够严格

Protocol 返回 `Any` 或通用 `dict`，没有明确 Bar/Quote schema。不同 Provider 的 DataFrame 列存在差异；EastMoney与Tencent的K线解析路径没有保留成交额字段，而Sina K线包含 amount。不能在没有统一字段契约时假定所有 Provider 都可计算成交额放量或成交额VWAP。

### P0-C：成交量单位已做部分归一，但仍需把口径绑定到数据记录

Protocol 文档规定 `minute_window()` 与 `daily()` 的成交量统一为“手”，而低层 `kline()` 保留 Provider 原生单位。Sina/Tencent实现中包含单位换算说明与代码。仍需在规范数据对象中携带 asset、unit、conversion_version，防止低层接口结果被误持久化或跨源比较。

### P0-D：时间语义尚未进入 Provider 统一返回契约

Sina/Tencent/EastMoney注释均描述分钟Bar时间标签为Bar结束时间，但 Protocol 未将该语义表达为类型字段。现有 Indicator `Bar.timestamp` 要求 timezone-aware，而上游 pandas 时间列通常先解析为无时区时间。需要在边界明确交易所时区、Bar结束时间、as_of、source_timestamp、ingested_at、completed状态，不能依赖调用方猜测。

### P0-E：缺少统一的L1/L2/逐笔能力接口

当前统一 MarketDataProvider Protocol 没有 order book、trade tick、order/cancel event 方法。AKShare有独立的正股 bid/ask 入口，但不能据此宣称转债全市场L1、五档L2、主动买卖方向或撤单事件可用。相关节点在能力注册完成前必须标记 unsupported。

### P0-F：AkShare适配器未进入统一注册链

AkShare相关类位于独立适配器，接口形态和异常语义与三路已注册Provider不同。需先确定哪些端点真实被生产流程调用，再决定纳入统一契约或明确标记为legacy-only；不可仅因类存在就纳入能力矩阵的可执行来源。

## 4. 第一阶段建议交付

1. 引入不可变 `ProviderCapabilitySpec`：provider_id/version、资产/市场、粒度、周期、历史限制、字段、单位、时间语义、价格口径、用途许可。
2. 引入统一的规范数据模型：`MarketBar`、`QuoteSnapshot`、`DataQuality`，保留源字段和转换证据。
3. Provider registry 同时暴露实例和 capability spec；注册时验证实现与声明一致。
4. 对三路 Provider 建立契约测试：列、单位、时间标签、重复/乱序、空数据、历史窗口截断、成交额字段。
5. 将 AkShare 适配器标记为未统一注册，逐项确认调用方和端点后再纳入。
6. 对当前无法提供的L1/L2/逐笔/公告能力显式返回 `UNSUPPORTED`，禁止策略运行时静默降级。

## 5. 本次审计结论

- 已确认：三路统一注册Provider为EastMoney、Sina、Tencent。
- 已确认：统一Protocol目前没有能力元数据和严格返回类型。
- 已确认：Provider之间历史根数限制和成交额字段保留情况不同。
- 已确认：统一Protocol没有L1/L2/逐笔接口；AkShare的独立bid/ask方法不等于完整统一盘口能力。
- 尚未确认：用户本机运行时各Provider是否可访问、各市场/标的实际历史起止时间、真实缺失率、供应商当前限流/故障状态。
- 未执行：本机数据覆盖扫描、Provider在线探测、pytest、数据库读写或迁移。

**准入原则：** 在能力声明、字段单位、时间语义和历史覆盖得到机器可验证前，不把某个特征标记为可用于回测或实盘；不具备历史同粒度数据的盘口/逐笔特征一律不纳入历史回测。
