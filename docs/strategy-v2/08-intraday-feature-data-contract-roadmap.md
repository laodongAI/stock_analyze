# V2 日内特征平台：数据源、定义、时间对齐、回放与节点版本契约

> 状态：开发计划已确认；本文件不代表相关能力已经实现或通过验收。
> 基线：以 main 当前提交为准。所有实现直接进入 main，提交前必须核对最新 HEAD 并使用 expected SHA 做 CAS 更新。

## 1. 目标与边界

将 V2 从“可复用的指标/布尔节点库”提升为可审计、可回放、可用于模拟和未来实盘的特征计算平台。先建立可信数据与计算契约，再增加日内交易节点，最后构建策略模板。

目标周期分工：
- 日线：选债基础池、信用/条款/估值/流动性过滤、市场环境。
- 15m：趋势与市场状态确认。
- 5m：主要日内交易信号与执行决策。
- 1m：辅助确认，不默认替代 5m 主策略。
- L1/L2/逐笔：只有真实数据源及历史同源数据可用时才启用相应节点。

不承诺收益，不将研究参数视为实盘参数。所有阈值必须经样本外、成本、容量和影子盘验证。

## 2. 强制工程原则

1. 不使用未来数据：默认只消费已完成 Bar；信号确认与下一可执行 Bar 成交严格分离。
2. 不伪造数据能力：不能用分钟 K 线推断五档委托、撤单、主动买卖或逐笔大单。
3. 缺失不等于安全：关键输入缺失、过期、错位或质量不合格时返回 UNKNOWN/UNSUPPORTED，并由策略门禁阻断或走已审批的独立降级版本。
4. 统一时间语义：所有跨资产特征显式携带 as_of、源时间戳、Bar 时间戳和延迟。
5. 版本不可变：节点定义、特征公式、单位、参数、依赖和计算实现版本都必须可追溯。
6. 可复现：同一数据切片、节点版本、参数和策略版本应得到相同特征与决策结果。
7. 旧策略兼容：不得静默改变已有 V1/V2 节点或策略历史语义；变更以新版本发布。
8. 数据库治理：V1/V2 两套数据库继续独立；本阶段不做数据库合并，也不提前清理旧目录。

## 3. 阶段 A：数据源能力契约（P0）

### 3.1 数据域清单

| 数据域 | 最低字段/能力 | 主要用途 | 不具备时的处理 |
|---|---|---|---|
| 可转债 Bar | OHLCV、成交额、交易日、周期、完成状态 | 技术指标、涨速、VWAP | 不生成依赖该周期的信号 |
| 正股 Bar | OHLCV、成交额、交易日、周期、完成状态 | 正股联动、相对强弱 | 联动节点 UNKNOWN |
| 指数/行业 Bar | 同周期收益与成交信息 | 市场状态、板块共振 | 对应过滤/确认条件 UNKNOWN |
| 转债条款/基本面 | 强赎、回售、下修、到期、评级、剩余规模、转股价/价值 | 硬过滤与估值 | 条款红线数据缺失时阻断新开仓 |
| L1 行情 | bid1/ask1、价格、数量、源时间戳 | 点差与顶档深度 | L1 节点 unsupported |
| L2 行情 | 多档价格/数量、快照序号、源时间戳 | 多档不平衡、深度 | 不得由 K 线替代 |
| 逐笔成交 | 成交价量、时间、方向或可复算字段 | 主动买卖、大单流 | 无可靠方向时不计算主动买卖 |
| 委托/撤单事件 | 订单标识、档位、价格、数量、事件类型、时间 | 撤单突变、盘口墙 | 不得从快照差分冒充真实撤单事件，除非明确标注估算口径 |

### 3.2 Provider 接口要求

每个 Provider 必须声明：
- provider_id、provider_version、市场/品种覆盖范围；
- 支持的周期、历史起止时间、实时/历史能力；
- 数据粒度（Bar/L1/L2/逐笔/公告）；
- 时间戳时区与语义、延迟统计、复权/价格口径；
- 字段映射、单位、空值语义、质量检查；
- 限流、重试、熔断和错误分类；
- 是否允许用于回测、模拟、影子盘或实盘。

建立 capability registry；节点依赖的数据能力必须在策略校验阶段解析，不能等到交易过程中才发现不支持。

### 3.3 数据质量

统一校验缺失、重复、乱序、异常价格/数量、交易时段错位、跨日累计字段重置、源时间戳过期、正股/转债映射缺失。质量状态至少区分 VALID、STALE、MISSING、INVALID、UNSUPPORTED。

## 4. 阶段 B：特征定义与计算契约（P0）

每个 FeatureSpec 必须包含：
- feature_id、semantic_version、asset_scope；
- 输入字段、输入周期、依赖特征；
- 公式与参数、单位、值域；
- warmup_bars、窗口定义、缺失处理；
- 是否要求 completed_bar、是否允许跨交易日；
- 质量/新鲜度要求；
- 输出类型与数值精度；
- golden vectors（固定输入及预期输出）。

### 4.1 第一批基础特征

| 特征 | 定义 | 单位/注意事项 |
|---|---|---|
| speed_ret_N | (close_t / close_{t-N} - 1) × 100 | %；N 明确表示 Bar 数和周期 |
| vwap_day | 当日累计成交额 / 当日累计成交量 | 元/份；成交量单位需统一 |
| vwap_dev_pct | (price / vwap_day - 1) × 100 | % |
| vol_surge_ratio | 当前窗口成交额 / 前序同长度窗口均值 | 倍；排除当前窗口污染基准 |
| drawdown_from_high | (window_high - price) / window_high × 100 | %；窗口及是否含当前 Bar 明确 |
| rolling_beta | Cov(R_bond,R_stock) / Var(R_stock) | 无量纲；收益率对齐、方差为零时 UNKNOWN |
| rolling_corr | Corr(R_bond,R_stock) | [-1,1]；样本数不足时 UNKNOWN |
| linkage_lead_lag_spread | stock_return_N - bond_return_N | 百分点；两边相同窗口、同一 as_of |
| premium_delta | premium_t - premium_{t-N} | 百分点；不能混淆百分比与小数 |
| ob_spread_pct | (ask1-bid1)/mid × 100 | %；要求有效双边报价 |
| ob_imbalance_topK | (bid_depth-ask_depth)/(bid_depth+ask_depth) | [-1,1]；数量/金额口径必须固定 |
| taker_buy_ratio | 主动买入额/(主动买入额+主动卖出额) | [0,1]；依赖逐笔方向数据 |

所有百分比统一采用明确单位，不允许同一字段有时存 0.2、有时存 20。价格统一 CNY，成交额统一 CNY，债券数量单位在 Provider 边界转换并注明。

### 4.2 节点类别

- 原始字段节点：价格、成交额、条款、状态、盘口。
- 指标节点：MACD、KDJ、MA/EMA、ATR、VWAP、Beta、相关性。
- 窗口节点：连续 N 根、过去 N 根命中次数、窗口高低点、窗口统计。
- 比较/交叉节点：GT/LT、MA/EMA cross_up/cross_down。
- 联动节点：正股-转债收益差、板块超额、溢价变化。
- 交易制度节点：交易时段、临停、涨跌停状态、可交易状态。
- 质量节点：新鲜度、缺失、有效性、数据源能力。

节点公式展示文本必须与实际实现及 golden vectors 一致；交叉语义必须明确，例如 cross_up：prev_A <= prev_B 且 current_A > current_B。

## 5. 阶段 C：统一时间对齐（P0）

所有输入采用统一时间协议，至少记录：
- symbol、asset_type、timeframe；
- bar_start、bar_end、bar_timestamp；
- as_of_timestamp、source_timestamp、ingested_at；
- provider_id/provider_version；
- is_completed_bar、data_staleness_ms、quality_status；
- session_id/trading_date。

跨资产联动规则：
1. 只比较相同交易日、相同计算窗口、可接受时间差内的数据。
2. 明确 as_of_lag_ms 上限；不得静默向前填充过期正股/指数数据。
3. 午休、隔夜、集合竞价、连续竞价和尾盘阶段分别处理。
4. 交易日切换时重置日内 VWAP/累计量等状态。
5. 同一时间戳多条更新按源序号/版本确定顺序，拒绝重复消费。
6. 计算输出保留每个输入的来源与时间证据，支持审计。

## 6. 阶段 D：历史可回放与同源验证（P0）

### 6.1 Replay 数据包

每个回放 case 固化：
- 数据集/切片 ID、时间范围、市场日历版本；
- 转债/正股/指数/行业映射版本；
- 原始数据源及版本、数据质量摘要；
- 特征定义与节点版本；
- 策略版本、参数、as_of 对齐规则；
- Bar 完成状态、决策时间、最早执行时间；
- 成交模型、费用、滑点和流动性约束。

### 6.2 回放验收

- 同一输入重复执行，特征输出和决策 fingerprint 一致。
- 实时/历史 Provider 对相同源数据生成一致特征。
- 任何节点输出可追溯到原始输入行/快照。
- 未来数据注入测试必须失败。
- 数据延迟、缺失、重复、乱序和午休边界均有测试。
- L2/逐笔节点只有在历史存在同粒度同源数据时才纳入回测。
- 缺乏历史 L2 时，不得以 Bar 模拟结果宣称盘口策略已回测。
- 交易信号只能在完成 Bar 后产生，成交只能发生在下一可执行时点。
- 与 V1 同输入比较时，保留策略语义差异、指标差异和成交差异报告。

## 7. 阶段 E：节点版本契约（P0）

NodeSpec 至少包括：
- node_id、node_version、display_name、category；
- input_schema/output_schema、input_units/output_units；
- feature_dependencies、provider_capabilities；
- formula、parameters_schema、warmup_bars；
- timeframe_constraints、completed_bar_only；
- data_quality_policy、missing_data_policy；
- implementation_version、golden_vector_set；
- compatibility/deprecation metadata。

规则：
1. 已发布节点版本不可原地修改。
2. 公式、单位、窗口、预热、空值语义或依赖变化必须升版本。
3. 策略版本必须锁定确切 node_id + node_version 和 FeatureSpec 版本。
4. 运行记录必须保留实际解析后的节点契约摘要。
5. 禁止未知节点、隐式单位转换和无声明的数据依赖。
6. 发布前运行 schema、静态类型、golden vectors、未来函数、回放一致性测试。

## 8. 阶段 F：日内节点扩展路线

### P0：不依赖 L2 的基础日内能力
- speed_ret_1m/5m/15m；
- rolling return、连续 N 根、窗口高低点；
- VWAP 与 VWAP 偏离；
- 成交额放量倍数；
- MA/EMA 交叉；
- 正股/转债同步收益差；
- 滚动 Beta/相关性；
- 溢价率变化；
- 交易时段、临停、涨跌停/可交易状态；
- 数据新鲜度和质量节点。

### P1：增强研究能力
- 波动率分层、ATR 压缩；
- 板块相对强弱；
- 双周期（日线基础池 + 15m/5m择时）；
- 盘口能力检查和冲击成本估计；
- 可转债条款、信用与流动性风险特征的历史版本化。

### P2：依赖真实 L2/逐笔
- 多档委托不平衡；
- 买卖盘金额深度；
- 主动买卖成交占比；
- 大单净流入；
- 盘口撤单事件；
- 订单簿冲击成本与成交概率模型。

## 9. 策略模板研究方向（非默认实盘规则）

建立两个独立研究模板：
1. 5m 量价动量突破：趋势环境、VWAP、涨速、量能、正股/板块确认、成本约束。
2. 正股领先-转债滞涨：正股动量、联动稳定性、收益差、溢价变化、转债承接与流动性。

两套模板分别回测、审批和影子盘验证。不能把未经验证的固定涨速、点差、放量倍数或主动买比例写成全市场通用实盘阈值。

## 10. 实施顺序与交付门禁

| 顺序 | 工作包 | 主要交付 | 验收门禁 |
|---|---|---|---|
| 1 | Provider/数据源能力审计 | 数据源矩阵、字段映射、能力注册、质量状态 | 所有现有 Provider 有契约和测试 |
| 2 | FeatureSpec 统一 | 单位/公式/窗口/预热/空值规范 | golden vectors 与单位测试通过 |
| 3 | 时间协议与对齐服务 | as_of、bar时间、延迟、交易时段 | 跨资产错位/未来数据测试通过 |
| 4 | Replay 数据包与一致性 | 可复现数据切片、fingerprint、证据链 | 重复回放一致、实时历史同源一致 |
| 5 | NodeSpec/注册表升级 | 不可变版本、依赖校验、兼容策略 | 节点发布契约测试通过 |
| 6 | P0 日内节点 | 1m/5m/VWAP/联动/交易状态 | 历史覆盖充分且回放测试通过 |
| 7 | P1/P2 节点 | 增强统计、L2/逐笔 | 数据源与历史粒度达标 |
| 8 | 两套研究策略模板 | 动量突破、联动滞涨 | 样本外、成本、容量、影子盘验收 |

每个工作包都要输出：代码变更、测试结果、数据覆盖报告、未支持能力清单、风险与回滚方案。不能用“代码已写”代替“数据可用/回测通过/实盘可用”。

## 11. 当前明确不做的事

- 不把 L2/逐笔节点用 K 线近似实现。
- 不把建议阈值当成收益保证或实盘默认值。
- 不把盘口缺失自动降级为另一种策略；降级必须是独立审批版本。
- 不修改旧节点语义以追求统一；通过新版本迁移。
- 不在本阶段合并 V1/V2 数据库。
- 不清理 server、stock_analysis 旧目录，直到既定 V1/V2 等价迁移验收完成。

## 12. 验收状态记录

本计划保存时，上述阶段均作为开发任务，不代表已经完成。每次实施后更新本节，记录：
- 代码提交 SHA；
- 新增/修改文件；
- 本机测试命令和真实结果；
- 数据源/历史覆盖范围；
- 未完成项与阻断原因；
- 是否允许进入下一阶段。

当前状态：计划已纳入仓库；实现验收待逐阶段推进。


## 13. 实施进度（2026-12-18）

### 已提交到 main

- Provider 静态能力审计：`99021f70227a2cb85082ea18ab12909506596bcb`。
- Provider 能力声明与注册一致性校验：`d824c149281e75a5d6ad0638f74683af2f61b339`。
- 规范 `MarketBar` / `QuoteSnapshot` / `DataQuality` 数据对象：`f018ea90289625154537d57b508ef1e551cabbb2`。
- 旧 Provider 输出到规范数据对象的兼容适配层：`2d0a2b88d1c6a549f6675c812ee8c8af6f2ec990`。

以上提交只证明代码进入 main，不代表本机测试、在线行情探测或历史覆盖验收完成。

### 当前 FeatureSpec 工作

- 正在将现有 V2 IndicatorService 的实际公式、单位、窗口含当前Bar语义、预热门槛、成交量来源条件和跨资产时间匹配规则登记为不可变 FeatureSpec。
- 不改变指标计算公式或旧策略节点语义。
- 对现有 KDJ 文档描述与共享公式实现进行一致性修正：当前实现为 RSV 滚动窗口后 K=EMA(RSV, span=5)、D=EMA(K, span=5)、J=3K-2D；不再使用不准确的 alpha=1/3 描述。
- FeatureSpec 中的 warmup_bars 是可用性/就绪门槛；部分公式会在达到门槛前先输出数值，不得将“有数值”视为“预热完成”。

### 尚未验收

- Provider 在线历史覆盖、源端延迟、完成Bar状态和实时可用性。
- 用户本机 pytest / Windows 回归。
- FeatureSpec 与所有 V1/V2 历史策略节点、节点版本及数据字段的完整映射。
- 跨资产时间对齐服务和历史 fingerprint。


### FeatureSpec 首批实现记录

- 基础指标 FeatureSpec 与 IndicatorService 参数绑定：`68cf7c3b31dcb28bc1ccd1539aa45edaecc51be8`。
- 单位语义、成交量来源白名单和 Golden Vector 状态显式化：`432af5aeffdea001b09292ef07ed0dd8ad1b10bd`。
- 当前覆盖 MACD、KDJ、RSI、ATR、MA/EMA、成交量均值/比率、单Bar收益和正股-转债相对强弱。
- 已明确区分计算公式、输出单位、窗口是否包含当前Bar、预热门槛、缺失策略和成交量来源元数据。
- KDJ 以共享公式实现为准：RSV rolling window 后 K/D 分别使用 EMA span=5；J 不截断到 0–100。
- 成交量比要求来源白名单、单位“手”、per_bar 模式和周期匹配；否则为 UNKNOWN，不使用未验证成交量。
- Golden Vector 当前明确标记为 pending，未将尚未建立的固定向量冒充已验证。下一步补齐每个 FeatureSpec 的独立 golden vectors 和公式回归。

当前阶段判定：**FeatureSpec 基础目录已建立，公式/单位/窗口语义已登记；Golden Vector 与旧节点映射尚未验收，不能宣称 FeatureSpec 阶段全部完成。**


### 首批 Golden Vector 资产记录

- 固定输入与预期输出：`tests/fixtures/strategy_v2/indicator_core_ohlcv_v1.json`。
- 覆盖首批 17 个输出：MACD DIF/DEA/HIST、KDJ K/D/J、RSI、ATR、成交量均值/比率、单Bar收益、MA5/10/20、EMA12/26、正股-转债相对强弱。
- 对应回归：`tests/strategy_v2/test_indicator_feature_specs.py::test_indicator_core_golden_vector_matches_all_feature_outputs`。
- FeatureSpec 统一引用 `indicator-core-ohlcv-v1`，状态仍为 pending；只有在真实执行测试并确认预期值后才能标记 verified。
- GitHub Actions 在提交 `60afb2c663192d1960ac48cc7e46ee689c2f8304` 上，Ubuntu/Windows测试工作流和最小Runner探测均失败；重跑后仍失败。当前GitHub接口没有提供job steps/logs，无法判定测试是否启动或失败原因。不能将其当作测试通过，也不能据此断言FeatureSpec测试本身失败。

下一步先恢复可用CI runner或在用户本机执行上述定向测试；在获得真实通过结果前，不进入时间对齐阶段的验收。


## 14. CI 与 V1/V2 特征语义对照（2026-12-18）

### CI Runner 恢复调查
- 最新 main push 上 Ubuntu CI、Windows 兼容和最小 Ubuntu/Windows Runner probe 均以 failure 结束。
- GitHub Actions Jobs API 对这些失败作业返回空 steps；job log 下载端点返回 BlobNotFound/404。失败发生在任何可见 step 之前。
- 已在 CI workflow 增加独立 Provider + FeatureSpec 定向 pytest 步骤，执行后再执行完整后端测试。
- 当前 GitHub 连接权限不能读取或修改仓库 Actions 托管 Runner、billing 或组织策略设置。仓库管理员需在 Settings → Actions → General 检查 Actions 开关、组织策略及托管 Runner/额度。以作业出现真实 steps 和日志作为恢复标准。
- Windows 本机定向测试命令：
  `python -m pytest -q tests/test_market_data_provider_capabilities.py tests/test_market_data_provider_contract.py tests/test_market_data_canonical_adapter.py tests/test_market_data_canonical_registry.py tests/test_market_data_contracts.py tests/test_market_data_normalization.py tests/strategy_v2/test_indicator_feature_specs.py tests/strategy_v2/test_indicator_service.py tests/strategy_v2/test_indicator_cache_warmup.py tests/strategy_v2/test_v1_strategy_feature_provider.py tests/strategy_v2/test_v1_bond_feature_provider.py tests/strategy_v2/test_legacy_feature_semantic_mapping.py`

### V1/V2 语义映射
- 新增 `backend/strategy_v2/application/feature_semantic_mapping.py`，分开登记公式一致性、单位、早期数值发出、V2 ready 门槛和窗口定义。
- MACD DIF/DEA/HIST：共享公式相同；V1 会在早期 Bar 输出数值，V2 节点受 snapshot readiness gate 约束。默认完整快照需 35 根 Bar。
- KDJ K/D/J：共享 RSV + EMA(span=5) 公式相同；J 不截断；早期值不代表预热完成。
- RSI：共享 Wilder 等效 EWM 公式和 zero-loss=50 回退；V2 readiness 为 15 根。
- ATR：共享 TrueRange + SMA(min_periods=1) 公式；V2 readiness 为 14 根。
- V1 Strategy Lab `_vol_ratio`：前 30 根均量、不含当前 Bar，至少 5 根历史；与 V2 当前 Bar 纳入 20 根均量的 `volume_ratio` 不同。
- V1 `vr5` / `c15_vr` / `idx_vr15`：同一时钟槽与历史中位数语义，保持 V1 专属，不得映射成普通 rolling volume_ratio。
- V1 `pd_rs` 是前一交易日转债相对指数收益；V2 `stock_bond_relative_strength` 是 N-Bar 转债相对正股收益，资产和窗口均不同。
- V1 `j15l` 是形成中 15m KDJ，不能由只接受已完成 Bar 的 KDJ FeatureSpec 替代。
- V1 15m 聚合特征在跨周期 Bar 边界 Golden Vector 通过前保持 not_proven。
- MACD DIF/DEA/HIST 节点、交叉节点及 HIST 斜率节点统一为 35 根；修复此前 34 根声明与服务端默认 snapshot readiness 不一致的问题。
- FeatureSpec 的 MACD DIF warmup 现与 snapshot-wide readiness 对齐为 35；公式仍会从首根 close 发出数值。公式数值出现与策略可用状态必须分开理解。

### Golden Vector
- Fixture 17 项预期值已用独立公式复算，全部匹配；MA10/MA20 差异仅约 1.4e-14 浮点舍入。
- 独立复算不是 pytest 真实执行。Golden Vector 仍为 pending，直到新增定向测试在有日志的 CI 或本机真实运行通过。


## 15. Cross-asset alignment implementation (2026-12-18)

- Added `backend/strategy_v2/application/cross_asset_alignment.py`.
- The service aligns source-backed bond/stock/index/sector snapshots for one timeframe and decision `as_of`.
- Default policy requires exact bar-end timestamps, completed bars, same decision `as_of`, same price basis, same exchange session date, and bounded maximum age.
- Explicit tolerance mode is available only when configured; it reports `within_tolerance` and the measured skew. No forward-fill, interpolation or nearest-bar substitution is performed.
- Per-feature provenance timestamps are independently checked for timezone awareness, future leakage and staleness.
- Alignment output contains member snapshots, per-asset bar timestamps, measured skew and a deterministic SHA-256 alignment ID.
- `NativeMarketFeatureProvider.build_aligned()` now provides the integrated read-only provider entry point for one timeframe across required assets.
- Tests cover exact alignment, explicit skew tolerance, stale/forming/future bars, missing assets, as-of mismatch, price-basis mismatch, duplicate members and deterministic fingerprints.
- This is code implementation plus test authoring; actual pytest execution remains blocked by hosted Runner failures and has not been claimed.


## 16. 历史回放 fingerprint v2 与节点版本契约（2026-12-18）

### Fingerprint v2
- 在原有市场快照、策略参数、Bar 时间序列、执行参数、交易输入、事件输入、复盘配置、套装绑定、逐Bar组件和回放范围哈希之外，增加完整 OHLCV Bar 内容哈希。
- 新增 FeatureSpec、Node Contract Manifest、Provider Capability、Cross-Asset Alignment 和 Runtime Versions 五组哈希。
- V2 回放必须携带对应冻结证据；复盘比较器会重新计算证据哈希，防止只提交一组自报 hash。
- 保留 fingerprint schema v1 的读取兼容；新 SameInputReplayService 入口要求五组合同证据非空。
- Bar 原始行情内容与逐Bar决策组件分开哈希，禁止把 components 混入原始 Bar 载荷。
- Golden Vector 与节点契约版本状态会进入合同证据；任何公式、单位、预热、Provider能力或时间对齐策略变化都会改变对应哈希。

### Node Version Contract
- 新增 `backend/strategy_v2/domain/node_version_contracts.py`。
- 每个节点版本的合同哈希覆盖参数 Schema、输入/输出类型与单位、必需特征、周期、warmup、缺失策略、质量门槛、公式和 evaluator 源码哈希。
- 节点输入逐项绑定 FeatureSpec 的 semantic_version、implementation_version、formula hash、单位、单位语义、预热和窗口规则。
- `prev_` 与 stock/index/sector 命名空间被显式解析；无法绑定到 FeatureSpec 的非指标输入会标记 partial/not_in_feature_spec，不会假装已完成绑定。
- `validate_node_version_reference` 在读取持久化节点引用时校验 node_id/version/contract_hash；合同变化但版本未提升时阻断。
- ExpressionTypeChecker 的 ValidationReport 现在输出 node_contracts 和 node_contract_manifest_hash，可随不可变策略版本持久化。
- 这些代码与测试已提交，但受 GitHub Actions Runner 无 step 的基础设施失败影响，尚未获得真实 pytest 验证。

- `SQLiteStrategyRepository` 将节点合同清单及其哈希写入不可变策略版本的 dependency_json；`StrategyRuntime` 在执行前重新计算并比较合同哈希。新建 paper 执行若缺少合同清单会 BLOCK，旧版本仍允许 backtest 研究回放，但不能直接进入 paper。

- Cross-asset FeatureSnapshot 现将 values、逐特征质量标志和嵌套 provenance 转为只读映射，避免对齐结果生成后被调用方原地修改；质量标志必须是 bool。

- Cross-asset 对齐支持单周期及多周期两种入口；多周期入口按 5m/15m/30m/1d 分别执行同资产集对齐，并生成总 alignment fingerprint。这样不会把不同周期的最近 Bar 误当成同一时间点。
- NativeMarketFeatureProvider 新增 `build_multi_timeframe_aligned()`，可一次返回债券/正股/指数/行业在各周期的严格对齐快照组。

- NodeFeatureBinding 进一步校验命名资产范围、输入单位和输入类型；不匹配会标记为 partial（例如 unit_mismatch），不能以“节点已注册”代替特征语义已绑定。
- MACD DIF 的 FeatureSpec、IndicatorService、内置节点及映射表统一使用 35 根 snapshot readiness 门槛；指标公式本身仍从首根 close 产生数值。

- 节点清单哈希现同时覆盖 AST 直接引用的 FeatureSpec（不只是 NodeDefinition 的输入）；直接特征依赖逐项登记公式、单位、预热、窗口和缺失策略。尚无 FeatureSpec 的字段显式记为 `not_in_feature_spec`，不会被漏掉。
- 策略版本的 dependencies_json 同时保存 `node_contracts`、`feature_contracts`、两类清单哈希；执行时比较的总哈希同时覆盖节点版本和 AST 直接特征绑定。


## 17. 本轮验收边界（2026-12-18）

- Golden Vector 17 项使用独立 pandas 公式再次复算，所有预期值匹配（仅 MA20 有约 1e-14 浮点舍入差异）。这不是对 IndicatorService 的 pytest 执行，FeatureSpec 的 golden_vector_status 仍保持 pending。
- V1/V2 对照现已包括显式历史指标映射、全部 NativeFeatureCatalog key 的分类盘点，以及每个内置节点输入的 FeatureSpec 单位/预热一致性测试。尚无 FeatureSpec 的原始业务字段和 derived/context 特征被显式标记，不会冒充完成等价映射。
- Cross-asset 单周期/多周期对齐、FeatureSnapshot 不可变、Fingerprint v2、节点版本合同、直接 AST FeatureSpec 绑定及运行时合同哈希校验均已实现并新增测试。
- 最新 main 的 Ubuntu、Windows 和最小 Runner probe 工作流重跑仍失败；Jobs API 返回空 steps，日志 URL 为空。测试步骤没有可证明的启动记录，因此上述测试尚未真实执行。
- 目前不能把本阶段标记为测试验收通过。仓库管理员需先恢复 GitHub-hosted Runner；恢复标准是最小 probe 出现成功 step 与日志，然后再执行 CI 中的 Provider/FeatureSpec 定向测试和 Windows 回归。
- CI 恢复后，下一项代码工作是为剩余 not_in_feature_spec 的直接行情/条款字段、derived 特征补齐 FeatureSpec，再将 not_proven 的 V1 15m 聚合/形成中 Bar 特征逐项补上时间边界 Golden Vector；不得用普通 rolling 指标替代 V1 同时钟槽、形成中Bar或条款语义。
