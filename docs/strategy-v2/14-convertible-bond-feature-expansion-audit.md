# 可转债基础元素扩展与四类策略模板审计

日期：2026-12-18  
基线：main `869f865ce659b8cc42d446287ae96f4e511c1d94`  
状态：源码静态审计与实施规格；尚未新增特征实现、运行测试或验证真实数据库覆盖。

## 1. 目标与约束

吸收外部评审中有价值的可转债估值、条款、流动性、账户状态及四类策略模板建议，但不把建议字段直接注册为可执行节点。

必须遵守：

1. 先确认原始数据字段、历史 as-of 语义、单位和来源，再建立 FeatureSpec。
2. 只有真实可重算、可回放的派生值才能进入数值特征目录；不得用当前状态回填历史。
3. 行情特征与账户/持仓状态分离，账户上下文不得伪装成 K 线特征。
4. 现有策略类别持久化标识保持 `selection`、`buy`、`sell`、`risk`，不迁移为外部建议的 `universe`、`entry`、`exit`、`guard`。
5. V1 与 V2 数据库保持独立；本阶段不修改 V1 历史数据、不执行数据库迁移。
6. 新特征/节点未经过 Golden Vector、历史回放及来源验证时，不得标记为 verified/published，不得用于生产策略。

## 2. 当前实现基线（源码核对）

### 2.1 已有 FeatureSpec

`backend/strategy_v2/indicators/feature_specs.py` 当前首批目录覆盖 17 个指标/派生值：

- MACD DIF/DEA/HIST；
- KDJ K/D/J；
- RSI、ATR；
- 成交量 SMA、量比；
- 单 Bar 收益；
- MA5/10/20、EMA12/26；
- 正股与转债 N-Bar 相对收益差。

FeatureSpec 已声明输入资产范围、输入字段、请求周期、公式、参数、单位、预热门槛、窗口语义、缺失策略、完成 Bar 要求和 Golden Vector 状态。该目录当前只接受 number 输出；状态/枚举类特征需要独立类型化契约，不能硬塞成数值。

### 2.2 已有点时债券特征来源

`backend/strategy_v2/infrastructure/v1_bond_feature_provider.py` 目前从 V1 历史表读取：

- `bond_profile_history`：按 as_of 选择历史债券档案；当前明确提取评级和到期日；
- `bond_profile_event_history`：当前查询范围聚焦赎回/强赎相关事件，保留事件状态、公告/生效/最后交易/赎回日期等列；
- `market_tick`：当前读取价格、成交额、溢价、正股代码/价格/涨跌幅、交易状态、市场阶段、best_bid、best_ask。

现有输出包含 `bond_rating`、`remaining_years`、`is_redeem_risk`、`is_suspended`、`bond_amount`、`bond_price`、`premium_rate`、`stock_code`、`stock_price`、`stock_chg` 等。

注意：代码查询了 best_bid/best_ask，但当前构建逻辑尚未将其输出为可用特征；事件表查询字段存在，不代表回售事件已被查询、解析或建立状态机。

### 2.3 已有账户账本边界

`backend/strategy_v2/infrastructure/paper_account_repository.py` 当前持久化账户现金、冻结资金、证券持仓数量/冻结数量/平均价格、订单、成交和追加式账本事件。

当前持仓表的核心字段没有明确的开仓时间/FIFO lot 级别持有日期，也没有独立的行情 mark、浮盈亏和组合净值时间序列契约。因此不能直接声称已有可靠的 `holding_days`、`position_pnl_pct` 或组合回撤特征。

### 2.4 现有类型与表达式能力

- 表达式 AST 已支持 AND/OR/NOT、IN/NOT_IN、BETWEEN 和数值比较。
- 静态校验报告已包含特征依赖、节点依赖、所需周期和 warmup。
- NodeDefinition 已有 required_features、input_units、missing_policy、quality_requirements。
- 表达式执行有 TRUE/FALSE/UNKNOWN 三值语义。

因此无需另建一套 all/any/not DSL。连续 N 根确认、cooldown 和跨 Bar 状态必须进入可持久化/可重放的状态机语义，不能只作为普通 AST 布尔组合。

## 3. 外部建议特征逐项审计

状态含义：

- **已有**：当前有可识别字段或特征输出；仍需验证历史覆盖/质量。
- **可派生待实现**：现有历史字段可能支持计算，但尚未建立正式 FeatureSpec、单位和回放证据。
- **来源待确认**：字段/事件语义尚未证明可用，不注册节点。
- **账户上下文**：只能从账户/持仓/成交状态构建，不能从行情 Bar 直接生成。

| 建议特征 | 当前证据 | 审计状态 | 实施要求 |
|---|---|---|---|
| 转股价值 | market_tick 持久化 convert_value；东财 f236 映射及备用源 100 / convert_price * stock_price 公式已在源码确认 | 已建立历史特征契约，待数据质量验证 | 使用 as_of 前同一 Tick 的 convert_value；核实历史覆盖率和源间一致性 |
| 纯债价值 | 未见债底估值模型、现金流/信用曲线契约 | 来源待确认 | 需要票息/赎回现金流、剩余期限、信用利差/贴现曲线及估值日 |
| 到期收益率 YTM | 仅有剩余期限及行情价格不足以确定全部现金流 | 来源待确认 | 明确税前/税后、票息、到期兑付、回售/赎回假设及求解方法 |
| 双低值 | 价格和 premium_rate 已存在，但组合公式及 premium 单位仍需固定 | 可派生待实现 | 先统一公式、溢价率单位、价格口径和异常值处理，再建立 FeatureSpec |
| 回售状态 | V1 事件采集器在 IS_SELLBACK 为真时写入 event_type=resale、event_status=sellback_active；无回售生效/结束日期 | 已建立点时 active 状态契约，倒计时仍待补 | Provider 按 observed_at 选取历史版本；只能表示采集器观察到的 active，不推断窗口起止 |
| 强赎倒计时 | 赎回事件行含 last_trade_date/redemption_date，但当前未输出倒计时 | 可派生待实现 | 必须基于当时已公告事件与交易日历，区分自然日/交易日及实施阶段 |
| 剩余期限 | 已有 remaining_years，由 expire_date 按 365.25 天折算 | 已有 | 保留原语义；如需剩余交易日，新增独立 feature_id，不替换旧值 |
| 换手率 | 当前已审计 tick 字段未包含流通余额/换手率字段 | 来源待确认 | 需要可信成交量与可转债流通规模的点时历史数据；不得用成交额替代 |
| 买卖价差 bps | market_tick 查询 best_bid/best_ask，但未暴露到 features | 可派生待实现 | 校验 bid/ask 正值、交叉盘口、报价时间一致性和新鲜度；定义 mid 价差公式 |
| 隐含波动率差 | 未见可转债期权模型、波动率曲面或可靠反解输入 | 来源待确认 | 需要转股价、期限、利率、信用/赎回/回售假设及数值求解模型；暂不列入首批 |
| 持仓浮盈亏比例 | 账本有平均价格/持仓，尚无统一点时 mark 契约 | 账户上下文 | 绑定账户、标的、as_of、mark 来源、费用和成本口径；不得用于选债行情特征 |
| 持仓天数 | 当前持仓结构没有 lot 开仓时间字段 | 账户上下文 | 需要 FIFO lot/持仓批次及交易日历；不能从当前平均成本反推 |
| 组合回撤超限 | 账本存在现金/持仓/成交事件，尚需净值序列与回撤口径 | 账户上下文 | 需要按 as_of 估值的账户净值序列、峰值、回撤口径和风险策略阈值 |

### 3.1 双低公式与 premium_rate 单位核实

源码链路已核实：backend/stock_analysis/bonds.py 的东财比价表将 f237 映射为 premium；备用行情链路 _fetch_alt_comparison 明确按 (price / convert_value - 1) * 100 计算，并注明“溢价率为百分数”。SQLiteV1MarketTickRepository.append_market_tick 将 premium 原样写入 market_tick.premium，没有再次缩放。因此当前 Provider 的 premium_rate 语义为百分数百分点：例如 12.3 表示 12.3%，不是 0.123。

固定公式：double_low = bond_price + premium_rate。bond_price 为每百元面值转债价格，premium_rate 为百分数百分点。两项必须来自同一条 as-of 历史 market_tick；缺失任一项则 UNKNOWN。该值是筛选分数，不是货币金额。仍需用本机只读历史样例核实东财 f237 实际返回值与备用源口径一致性及异常值分布；本次确认的是代码单位链路，不代表已完成数据库分布核验。

### 3.2 价差公式准入

候选定义：

`spread_bps = (best_ask - best_bid) / ((best_ask + best_bid) / 2) * 10000`

只在 bid/ask 均为正、ask 不低于 bid、两边报价属于同一快照且质量/新鲜度通过时输出。任何条件不满足均为 UNKNOWN，不以 last price 或 K 线振幅代替盘口价差。

## 4. 第一批实施优先级

### P0：可从已知字段安全推进

1. `remaining_years`：核对并保留现有契约，不重复造节点。
2. `days_to_maturity_calendar`：从历史 expire_date 派生自然日；需明确 as_of 时区和日期边界。
3. `redeem_days_to_last_trade` / `redeem_days_to_redemption`：仅在赎回事件状态、日期和交易日历完整时计算；自然日与交易日分别命名。
4. `bid_ask_spread_bps`：从已有 tick bid/ask 字段输出，并增加质量/新鲜度证据。
5. `double_low`：等 premium_rate 单位与历史样例核实后实施。

### P1：需要扩展数据源或历史档案解析

- conversion_price、conversion_value；
- putback event/state；
- turnover_rate；
- pure_bond_value、YTM。

### P2：需要独立模型/账户状态能力

- implied_vol_spread；
- position_pnl_pct；
- holding_days；
- portfolio_drawdown_breach。

## 5. 账户上下文契约（独立于行情 FeatureSpec）

建议建立不可变 `AccountStateSnapshot`，最少包含：

- account_id、snapshot_id、as_of；
- cash、frozen_cash、equity、gross_exposure、net_exposure；
- positions：symbol、quantity、frozen_quantity、cost_lots、mark_price、mark_source、mark_timestamp；
- position_pnl：成本口径、未实现盈亏、费用口径；
- portfolio_peak_equity、drawdown_pct；
- source_revision、quality_status、missing_fields。

准入要求：

1. 持仓浮盈亏必须基于同一 as_of 的可信 mark；停牌/过期报价不得静默沿用旧价。
2. holding_days 必须有 lot 开仓时间和交易日历版本；自然日/交易日分别定义。
3. 组合回撤必须基于账户净值序列，不可仅由单笔持仓亏损推算。
4. 账户状态缺失时，风险层必须阻止新增风险敞口；允许风险降低的例外必须由执行层明确处理。
5. 账户状态快照与行情快照、策略版本、决策记录分别保存 fingerprint，运行记录绑定三者。
6. 不能把 V1 与 V2 两套数据库合并；账户迁移需单独遵循账本迁移和 FIFO 对账验收。

## 6. 四类策略模板：研究种子，不是已发布策略

以下仅作为待构建研究模板的稳定标识建议。必须在 FeatureSpec、节点依赖和状态机完成后，逐条生成当前 V2 AST/native contract；不得直接导入外部评审 JSON。

| 类别 | 建议模板 ID | 名称 | 核心研究假设 | 必需门禁 |
|---|---|---|---|---|
| selection | `selection.cb_double_low_defense` | 双低防守池 | 价格/溢价/债底/期限/流动性综合筛选 | 双低公式与债底数据有效；固定输出 Top 10 和排除证据 |
| selection | `selection.cb_active_momentum` | 活跃股性进攻池 | 成交额、正股强度、趋势和量能共振 | 成交额单位、跨资产 as_of 对齐和数据新鲜度 |
| selection | `selection.cb_sector_resonance` | 板块共振轮动池 | 正股、板块、指数相对强度共振 | 行业映射版本与板块数据真实可用 |
| buy | `buy.cb_pullback_rebound` | 回踩均线企稳 | 15m 趋势过滤 + 5m KDJ/量价确认 | 已完成 Bar、预热、下一可执行 Bar 成交 |
| buy | `buy.cb_breakout_follow` | 放量突破跟随 | 趋势突破、量能和正股确认 | 成交量来源可信、滑点/参与率约束 |
| buy | `buy.cb_regime_dip_buy` | 市场企稳低吸 | 指数环境改善 + 转债超跌企稳 | 指数时间对齐、硬风控优先 |
| sell | `sell.cb_redeem_guard` | 强赎风险退出 | 强赎公告阶段触发风险降低 | 退出意图与可成交性分离；停牌不可假定成交 |
| sell | `sell.cb_momentum_exhaustion` | 动量衰竭止盈 | 多周期动量衰减/反转 | 防抖、状态转换、已完成 Bar |
| sell | `sell.cb_stop_loss_guard` | 破位止损 | 单笔风险与结构破位退出 | 单笔风险上限由 risk 执行层强制检查 |
| risk | `risk.market_regime_gate` | 市场环境闸门 | 弱势环境限制新增进攻仓位 | 只限制新增风险，不阻断必要退出 |
| risk | `risk.portfolio_circuit_breaker` | 组合回撤熔断 | 账户回撤触发熔断 | 可信账户净值快照、回撤和恢复状态机 |

四类类别仍使用当前的 `selection/buy/sell/risk`。所有模板初始状态为 research/draft；不得因为创建资产或通过静态表达式校验就授予执行权限。

## 7. DSL/运行时增强清单

| 能力 | 当前状态 | 后续实现要求 |
|---|---|---|
| AND/OR/NOT 嵌套 | 已支持 | 保持现有 AST，不重复造 all/any/not |
| 三值逻辑 UNKNOWN | 已支持 | 明确按策略类别和执行阶段处理 UNKNOWN |
| 连续满足 N 根 Bar | 未确认有统一持久化状态契约 | 建立跨 Bar 状态、窗口边界、缺 Bar/重复 Bar 语义 |
| cooldown_bars | 未确认有统一持久化状态契约 | 与策略版本绑定；明确按标的/信号类型/方向隔离 |
| timeframe 声明 | AST 校验报告有 required_timeframes | 策略发布时核对 Provider 实际周期能力和执行器输入 |
| on_missing | 节点级 missing_policy 已有 | 不允许用户配置覆盖硬风控；策略级策略只能收紧不能放宽 |
| draft/verified/published/deprecated | 节点有生命周期；策略/套餐需核对独立状态机 | 验证证据与发布审批分离；版本不可变 |
| v1/v2 对比 | 已有迁移/复盘基础但需补策略级报告 | 信号重叠、决策差异、成交差异、成本、回撤和样本外结果 |

### 7.1 缺失数据的安全默认

- selection 缺少关键过滤/评分字段：候选不入选，并记录排除原因。
- buy 缺少关键输入：阻止新开仓。
- sell 缺少信号输入：不能将 UNKNOWN 当作卖出信号；必须继续执行独立硬风控和风险降低检查。
- risk 缺少账户、条款、停牌或流动性关键数据：阻止新增风险；不得因此禁用必要的风险降低流程。
- 停牌只表示不可交易/不可成交，不等于已成功退出。

## 8. 实施步骤与验收门禁

1. 审计 V1 历史档案/事件/tick 的实际字段分布、空值率、时间跨度和历史修订行为（只读）。
2. 明确 premium、成交额、bid/ask、日期和交易日历单位。
3. 为 P0 数值特征建立 FeatureSpec；状态特征建立类型化 point-in-time contract。
4. 将 FeatureSpec 接入 feature contract manifest/fingerprint 和策略节点依赖解析。
5. 建立 Golden Vector：正常、缺失、过期、未来时间、事件状态变化、交易日边界、报价异常。
6. 建立历史回放一致性与 V1/V2 语义对照。
7. 完成后才开放节点目录和四类策略构建器的对应选项。
8. 账户上下文另行实现并完成账本/FIFO/净值对账，不与行情 FeatureSpec 混合。

## 9. 本轮状态与未完成事项

本轮完成：

- 新增 `days_to_maturity_calendar`，从 as_of 之前的历史债券档案到期日计算交易所本地自然日差；保留负数以表达已过期，不替换原有 `remaining_years`。
- 新增 `bid_ask_spread_bps`，从同一历史 Tick 的 best_bid/best_ask 计算中间价基点价差；缺失、非正、交叉盘口返回 UNKNOWN，并单独记录新鲜度。
- 将两项数值 FeatureSpec 纳入统一 FeatureSpec 清单、节点版本契约 manifest/fingerprint 和静态特征类型目录；两项 Golden Vector 均保持 pending。
- 增加 Provider 和 FeatureSpec 测试代码，覆盖正常值、缺失/交叉盘口、报价过期和单位。
- 未新增可执行节点，也未把这两个字段加入现有策略默认规则；需要后续基于节点目录和真实历史样例再开放。

本阶段已完成：强赎自然日倒计时、交易日倒计时安全注入契约、事件阶段，以及双低值 FeatureSpec/Provider 实现。新增测试代码但未运行。仍未读取用户本机数据库；未运行 pytest、前端构建、Actions、Runner 或 Windows 回归；未验证事件历史覆盖率、真实交易日历注入、premium 历史分布或双低异常值率。代码已提交不代表测试通过。

下一步：扩展回售事件和转股价值的历史特征契约；随后实现 AccountStateSnapshot 与跨 Bar 连续确认/cooldown 状态机；最后完成特征质量、Golden Vector 和历史回放验证后再逐类开放策略构建器。


## 6. 历史覆盖率核验入口（只读）

源码口径已进一步核实：

- premium 直接映射 EastMoney 比价字段 f237；fallback 计算为 (bond_price / convert_value - 1) * 100。因此统一单位为 percentage_point，不能把 5.0 当作 0.05。
- convert_value 的 fallback 公式为 100 / convert_price * stock_price，单位 CNY_per_100_face。
- bond_profile_event_history 的写入契约允许 call、redemption、put、resale 四种规范类型。V1 Provider 此前漏选 call 与 put，现已补充规范类型匹配。
- bond_profile_event_history 不包含稳定的发行人事件 ID；相同 code/type 的多行只能作为多版本/多事件候选，不能直接断言是同一公告修订。

新增只读覆盖率审计：

```powershell
python scripts/audit_bond_feature_coverage.py --database data_cache/store.db --start 2026-01-01 --end 2026-12-18
```

也可用多个 --code 123001 --code 123002 限定标的。报告包括：

- market_tick 总行数、标的数、premium/convert_value/bid/ask 非空率；
- premium 与 (price / convert_value - 1) * 100 的样本一致率，用于诊断 percentage-point/fraction 单位；
- premium 分布、convert_value 非正值、交叉盘口数量；
- 事件类型/状态、日期字段覆盖、观察时间范围和 code/type 多行候选；
- 历史债券档案 expire_date 样本覆盖率。

**没有在当前环境读取或运行用户本机 store.db，因此真实覆盖率仍未知。** 只有执行上述只读报告并审阅源数据样本后，才能确认历史事件覆盖、溢价异常值和转股价值覆盖率；报告通过前不开放相关策略节点。


## 7. 合成 Golden Vector 契约

新增 tests/strategy_v2/fixtures/bond_point_in_time_golden_vectors.json，覆盖：

- 到期自然日；
- 同一 Tick 的 bid/ask spread、premium、double-low 和 conversion value；
- 强赎最后交易日/赎回日自然日与交易日倒计时；
- 规范 call/put 事件及阶段。

八项数值 FeatureSpec，以及 is_resale_active、redeem_event_stage、resale_event_stage 三项布尔/枚举 FeatureSpec，均已关联独立 golden_vector_id。当前向量使用明确的合成输入和合成交易日历，只验证公式、单位、点时选择和 UNKNOWN 边界；不是交易所历史数据证据。

因此 FeatureSpec.golden_vector_status 仍全部为 pending，DEFAULT_FEATURE_TYPES 仍关闭这些新特征。必须先运行 Golden Vector、真实历史覆盖审计和历史回放对照，才能逐项将状态提升为 verified。
