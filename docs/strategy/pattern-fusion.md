# 规律质量评价与多维融合策略

## 1. 研究边界

规律发现结果是历史事件统计，不等于交易策略。发现阶段使用的未来 3/6 根 bar 收益为毛收益，不包含交易成本，也不模拟真实成交。MFE/MAE 是信号后窗口内的最高/最低价极值，不代表可成交价格。

策略回测必须使用统一事件驱动执行引擎。信号在当前 bar 收盘后确认，下一可执行 bar 开盘成交；费用、止损、止盈、最长持有和 T+0 日内平仓由回测执行层处理。

## 2. 规律质量指标

候选规律在 evidence 中提供：

- sample_count：去重且持有窗口不重叠的事件数。
- win_rate_3 / win_rate_6：未来 3/6 根 bar 收益大于零的比例。
- mean_return_3 / mean_return_6、median_return_6：毛收益均值/中位数。
- mean_max_favorable_6：未来 6 根 bar 最高价相对信号 bar 收盘价的平均有利波动（MFE）。
- mean_max_adverse_6：未来 6 根 bar 最低价相对信号 bar 收盘价的平均不利波动（MAE）。
- average_win_6 / average_loss_6：正收益与负收益事件的平均收益。
- profit_factor_6：正收益总和 / 负收益绝对值总和；没有负收益样本时返回 null，不用无穷大冒充确定性。
- payoff_ratio_6：平均盈利 / 平均亏损绝对值。
- expectancy_6：每次事件平均毛收益。

上述均为发现阶段描述性统计，不能替代按实际成交规则计算的回测收益。

## 3. 跨转债发现稳定性

GET /api/behavior/research/candidates 为每条规律返回 cross_bond_discovery：

- 每只转债、每种规律仅取最新一版发现结果。
- 以每只转债的 mean_return_6 等权统计，避免事件数多的单券主导总体结果。
- bond_count 是有有效收益均值的转债数量。
- positive_bond_ratio 是单券均值为正的转债比例。
- mean_bond_return_6 / median_bond_return_6 是跨券等权收益均值/中位数。

这只是跨券发现稳定性观察，不是独立样本外验证。单券验证通过仍需在其他转债、其他时间窗口复现。

## 4. 多维规律融合配置

首版支持六个维度：

| 维度 | 可用特征 |
|---|---|
| trend | ma20_above、ma20_rising、ma20_falling、ma20_support |
| momentum | macd_bull、macd_bear、macd_turn_up、kdj_oversold、kdj_turn_up |
| volume | volume_surge、volume_dry |
| volatility | range_expand |
| price_action | ret3_up、ret3_down |
| stock_linkage | stock_rising、stock_falling、bond_outperforming_stock、bond_outperforming_stock_while_stock_rising、bond_underperforming_stock、stock_bond_aligned_up、stock_bond_divergence |

维度内部支持 all / any；维度之间默认 AND。required_dimensions 指定必须满足的维度；weights 与 min_score 提供额外加权门槛。权重仅影响综合分，不会覆盖 required dimension 的硬条件。

配置示例：

```json
{
  "dimensions": {
    "trend": {"mode": "all", "conditions": ["ma20_above", "ma20_rising"]},
    "momentum": {"mode": "any", "conditions": ["macd_turn_up", "kdj_turn_up"]},
    "volume": ["volume_surge"]
  },
  "required_dimensions": ["trend", "momentum"],
  "weights": {"trend": 0.4, "momentum": 0.4, "volume": 0.2},
  "min_score": 0.8,
  "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]}
}
```

## 5. 单券融合回测 API

POST /api/strategy/fusion/run

请求示例：

```json
{
  "code": "123456",
  "cash": 100000,
  "max_hold_bars": 12,
  "intraday_only": true,
  "stop_loss": 0.02,
  "take_profit": 0.03,
  "config": {
    "dimensions": {
      "trend": ["ma20_above", "ma20_rising"],
      "momentum": {"mode": "any", "conditions": ["macd_turn_up", "kdj_turn_up"]},
      "volume": ["volume_surge"]
    },
    "required_dimensions": ["trend", "momentum"],
    "weights": {"trend": 0.4, "momentum": 0.4, "volume": 0.2},
    "min_score": 0.8,
    "exit": {"mode": "any", "conditions": ["macd_bear", "ma20_falling"]}
  }
}
```

接口读取转债5分钟行情，并尝试读取对应正股5分钟行情；正股特征只按相同时间戳对齐，缺失时正股联动特征全部为 false（fail-closed）。它返回历史回测结果、成交明细、净值曲线、各维度触发次数和正股分钟数据可用性。该接口用于单标的研究；策略持久化和共享资金组合回测见第6节。

## 6. 策略版本与多转债共享资金组合

### 策略定义持久化

- `GET /api/strategy/fusion/definitions`：列出每个策略的最新版本。
- `GET /api/strategy/fusion/definitions/{strategy_id}?version=N`：读取指定版本；不传版本读取最新版本。
- `POST /api/strategy/fusion/save`：创建策略或追加一个不可变版本。每次保存保留旧版本，不覆盖历史定义。
- 版本记录包含策略名称、说明、融合条件、维度权重、评分门槛、退出条件、资金、止损止盈、最长持有bar和执行口径。

### 共享资金组合回测

`POST /api/strategy/fusion/portfolio/run` 请求：

```json
{
  "strategy_id": "已保存的策略ID",
  "version": 1,
  "codes": ["110001", "110002"],
  "cash": 100000,
  "max_positions": 5,
  "max_position_pct": 0.2,
  "max_total_exposure": 0.95
}
```

组合引擎复用现有 `stock_analysis.portfolio.run_portfolio`，不是把单券收益率相加。全部标的共享同一个现金余额和持仓账本；同时刻的入场信号按成交量强度降序、代码升序分配资金，保证排序可复现；受最大持仓数、单券仓位和总仓位约束。卖出释放的现金可被后续信号使用。退出信号在收盘确认，下一可执行bar开盘执行；止损、止盈、最长持有bar和已有可交易性检查仍在组合执行层处理。若策略设置为日内持有，14:45后不再创建新仓，并在14:45收盘确认日内退出信号，下一可执行bar开盘平仓；若当日后续bar缺失而下一根数据已跨交易日，则按14:45信号bar收盘价（扣滑点）退出，不把日内仓位带入下一交易日；数据末根仍按组合引擎的末端平仓规则处理。

组合结果包括净值、组合绩效、逐券已实现盈亏、交易明细、拒绝入场次数和未平仓持仓。每券收益贡献以初始组合资金为分母，不能把它解释为该券独立账户收益。

组合回测首版限制为最多10只转债，且每只至少60根本地5分钟bar。正股联动仍使用严格时间戳匹配；缺失数据时相应入场条件不成立。

### 维度消融与组合对照实验

`POST /api/strategy/fusion/ablation` 对已保存策略执行受控对照。实验至少使用2只转债，最多10只；最多生成32种组合。对照组包括完整策略、优先删除正股联动/动量/成交量的逐维消融，以及可用维度子集组合。

公平性约束：
- 每个变体使用相同转债列表、每只转债相同历史数据范围、相同初始资金和共享资金账户。
- 最大持仓、单券仓位、总仓位、止损止盈、最长持有、日内约束、成本和下一可执行bar成交规则全部相同。
- 只调整规律维度；剩余维度权重由现有评分逻辑按剩余权重和重新归一化。
- 被删除维度若是原必选维度，则从必选条件中移除；其它原必选维度保持不变。若某组合不再包含任何原必选维度，则不生成该组合。
- 返回相对完整策略的收益差和回撤差，以及正收益转债占比、平均单券收益、最差单券收益和逐券统计。收益差为变体收益减完整策略收益；回撤差为变体最大回撤减完整策略最大回撤。正收益转债占比用于观察跨券一致性，不代表时间维度的样本外稳定性。

消融实验用于观察某维度的边际贡献和维度间互补关系，不是自动选出最优配置。全区间结果可能受行情阶段影响，必须结合固定配置滚动样本外验证和成本压力测试。若某维度删除后收益上升，也不能立即断言该维度无效，还要看交易数、回撤、样本外窗口和不同转债的一致性。

### 大盘趋势与市场风险状态分析

`POST /api/strategy/fusion/market-regimes` 使用上证指数 `000001` 或创业板指 `399006` 日线，把市场划分为牛市、震荡、熊市和高风险四种状态，并分别运行共享资金组合回测。

状态定义（首版透明规则）：
- 牛市：指数收盘价高于MA20，且MA20高于5个交易日前的MA20。
- 熊市：指数收盘价低于MA20，且MA20低于5个交易日前的MA20。
- 高风险：20日波动率超过60日波动率的1.35倍，或20日回撤不高于-6%，或单日跌幅不高于-2.5%。高风险优先级高于牛/熊趋势。
- 震荡：不满足以上状态的其它有效日期。
- 未知/预热：MA20或MA20五日斜率尚不可计算的日期，明确标记为unknown，不参与四种市场状态的入场过滤；结果单独返回unknown bar数。

**防未来数据泄漏**：转债分钟bar只使用前一个已完成交易日的指数状态（严格按日期向后对齐，不包含当天指数日线）。因此某日大盘收盘后的信息最早只会影响下一交易日分钟bar。

每个状态场景仅允许该状态下产生新入场，原策略退出信号、止损止盈和持仓规则保持不变。持仓可以跨越市场状态，收益归因于开仓时的市场状态；各状态场景分别以相同初始资金独立运行，不拼接复利。结果用于回答“策略在哪种环境下更适合开仓”，不是自动证明状态切换后立即平仓更优。

首版只用一个宽基指数作为市场环境代理；后续应比较上证/创业板、正股市场广度、波动率和可转债整体成交/涨跌分布，并检验状态分类在不同指数与时间段的稳健性。

### 市场状态 × 规律组合 × 风险画像 × 成本滚动样本外矩阵

`POST /api/strategy/fusion/regime-matrix` 将消融实验、市场状态分析、固定配置滚动样本外验证和成本压力测试合并为同一个矩阵实验。

实验维度：
- 规律组合：完整策略、优先逐维消融及有限的维度子集组合，默认最多6种，避免矩阵规模失控。
- 市场状态：牛市、震荡、熊市、高风险。只允许前一已完成交易日确认的状态触发新入场。
- 风险画像：牛市趋势积极、震荡均衡、熊市弱势防守、高风险保护。每种画像预先固定仓位缩放、止损、止盈和最长持有bar。
- 成本压力：基础成本、1.5倍、2倍佣金与滑点。
- 时间验证：初始历史段仅用于指标预热，后续按时间顺序分成2~5个独立样本外窗口。每个窗口重新以相同资金开始，不拼接复利。

首版提供三档风险画像，并在每一种市场状态下都交叉测试，避免预先把某种仓位绑定某个市场状态：
| 风险画像 | 仓位缩放 | 止损 | 止盈 | 最长持有bar |
|---|---:|---:|---:|---:|
| 保守 | 0.25 | 1.2% | 1.8% | 6 |
| 均衡 | 0.50 | 1.8% | 2.5% | 10 |
| 积极 | 0.75 | 2.5% | 3.5% | 14 |

上述画像均为实验假设。每种画像会与牛市、震荡、熊市、高风险四种状态分别交叉，比较同一规律组合在不同风险约束下的样本外表现。仓位缩放乘以用户设置的单券和总仓位上限；受组合引擎最小仓位校验约束，极低的总仓位上限会被抬到10%，结果会在参数中体现。

矩阵结果按规律组合、市场状态、风险画像、成本倍数聚合，提供正收益窗口比例、平均/中位/最差窗口收益、平均/最差最大回撤、交易数量和实际最大仓位；同时保留窗口级实验明细。

**解释边界：**
- 各市场状态的样本外窗口交易独立运行，状态样本不足时不应仅凭高收益判断有效。
- 风险画像参数是预先声明的对照方案，不允许按本轮测试收益挑选后再报告同一测试结果。
- 规律组合和成本档位在矩阵中分别对照；矩阵结果不是实时策略自动切换指令。
- 若需要选出最终组合，必须再留出完全未参与本轮比较的最终封存测试集，避免对矩阵结果过拟合。

### 成本压力测试

`POST /api/strategy/fusion/cost-stress` 使用同一策略版本、同一组行情和同一组已编译信号，分别按基础成本、1.5倍佣金/滑点、2倍佣金/滑点执行共享资金组合回测。对比组合收益、回撤、夏普、交易数、胜率和买入持有基准。该实验只改变成本，不重新计算信号或优化参数，用来判断策略是否依赖过低的成本假设。

### 固定配置滚动样本外验证

`POST /api/strategy/fusion/walk-forward` 使用已保存的策略版本，在多只转债上执行共享资金组合的滚动测试。参数包括 `strategy_id`、可选 `version`、`codes`、`n_splits`（2~8）和 `initial_history_ratio`（0.3~0.8）。

此首版采用**固定配置**：策略条件和权重在所有测试窗口开始前冻结，不在测试窗口内优化参数。初始历史段用于指标预热和时间切分，后续区间按时间顺序划分为多个独立测试窗口。每个窗口重新以相同初始资金开始组合回测，窗口末端平仓，不把各窗口收益拼成复利曲线。返回每个窗口的收益、回撤、交易数、拒绝入场数，以及正收益窗口比例、平均/中位/最差窗口收益。

这是检验固定规则跨时间稳定性的滚动样本外实验，不等同于“每个训练窗口自动选参”的完整 Walk-forward 优化。未来如增加自动调参，训练参数只能使用对应测试窗口之前的数据，不能回看测试段。

## 7. 验收与后续工作

先执行：

```powershell
python -m pytest tests/test_behavior_research.py tests/test_strategy_fusion.py tests/test_behavior_research_routes.py tests/test_strategy_lab.py tests/test_fusion_strategy_store.py tests/test_fusion_portfolio.py tests/test_fusion_experiments.py -q
cd frontend
npm run build
```

后续迭代按顺序补齐：多指数/市场广度状态识别、训练窗口自动选参的严格 Walk-forward、独立封存测试集、实时模拟交易。所有实验必须保存数据截止时间、规则配置、成本参数和代码版本。


## 8. 实时决策、模拟交易与策略退化监控（首版）

本阶段增加 `stock_analysis/fusion_live.py`，并通过以下 API 提供受控实时评估和模拟交易账本：

- `POST /api/strategy/fusion/live/evaluate`：提交单券行情快照、策略版本、市场状态、信号评分、账户权益/现金/仓位/当日亏损及风险政策，返回是否允许模拟开仓、建议数量和拒绝原因。每次评估自动追加 signal 或 risk_reject 事件。
- `POST /api/strategy/fusion/live/approval`：人工批准或撤销某策略版本在某市场状态下的规律组合和风险画像。默认未批准，未批准策略不得开仓。
- `POST /api/strategy/fusion/paper/event`：追加模拟 entry/exit 事件，保存时间、市场状态、策略版本、价格、数量、金额和已实现盈亏。
- `GET /api/strategy/fusion/paper/summary`：读取模拟交易事件数量、事件盈亏汇总和最近500条事件。
- `POST /api/strategy/fusion/paper/compare`：将模拟交易与调用方提供的样本外基准进行对照；只有相同资金、成本、标的池、观察区间和成交口径时才允许解释差值。

实时评估安全闸门包括行情时间戳新鲜度、未来时间戳、市场状态未知、成交量、成交额、转股溢价率、剩余规模、价格异常、账户总仓位、当日亏损和最小交易单位。仓位按市场风险缩放、信号评分、单券上限、总仓位剩余空间和可用现金共同约束。高风险状态默认不新开仓。

**关键边界与未完成项：**
1. 当前实时评估 API 接收调用方提供的行情快照；尚未接入后台实时行情同步线程的统一快照推送，也不应把用户传入的任意数据视为可信行情。生产启用前必须由服务端行情源生成快照并附源时间戳。
2. 策略批准是人工显式动作，服务端不会因回测收益高而自动批准。批准证据应包含策略版本、样本外窗口、正收益窗口比例、最差窗口回撤和成本压力结果。
3. 模拟交易账本为追加事件模型，不连接券商、不发真实订单。entry/exit 事件应由后续模拟撮合器生成；当前 API 可用于记录和审计事件，但尚未实现完整自动撮合循环。
4. 模拟交易与样本外回测退化比较当前提供对照接口和口径约束；尚未实现按日/按周自动滚动的显著性检验、漂移告警和策略自动熔断。
5. 剩余规模、转股溢价率、成交额等必须来自服务端可信数据源并校验 as_of；缺字段/过期字段应拒绝，而不是默认通过。
6. 这套功能只面向模拟交易。真实交易执行、券商连接和实盘授权不在本阶段范围。

### 实时评估请求示例

```json
{
  "snapshot": {
    "code": "123456",
    "as_of": "2026-11-17T10:15:00+08:00",
    "price": 120.5,
    "volume": 50000,
    "amount": 8000000,
    "premium": 12.5,
    "remaining_scale": 5.0,
    "signal_score": 0.85,
    "market_regime": "bull",
    "strategy_id": "strategy-id",
    "strategy_version": 2,
    "variant_key": "baseline",
    "price_anomaly": false
  },
  "account": {
    "equity": 100000,
    "available_cash": 50000,
    "exposure_ratio": 0.1,
    "daily_loss_ratio": 0
  },
  "policy": {
    "max_quote_age_seconds": 30,
    "min_volume": 1000,
    "min_amount": 1000000,
    "max_premium": 35,
    "min_remaining_scale": 1,
    "max_total_exposure": 0.6,
    "max_single_position": 0.1,
    "max_daily_loss": 0.03
  }
}
```


## 9. 模拟持仓生命周期与动态组合查询

进一步增加以下能力：

- `GET /api/strategy/fusion/live/selection?strategy_id=...&version=...&regime=...`：只选择完全匹配策略版本和市场状态的已批准组合；没有批准记录时明确返回不可交易。
- `POST /api/strategy/fusion/paper/position/open`：创建模拟持仓，记录入场价格、数量、费用、策略版本、规律组合和市场状态。
- `POST /api/strategy/fusion/paper/position/close`：平仓并计算扣除入场/退出费用后的已实现盈亏。
- `GET /api/strategy/fusion/paper/positions`：查询模拟持仓及历史平仓记录。

模拟数量按10张整数倍校验；同一策略同一转债不允许重复建立未平仓持仓；已平仓持仓不可再次平仓。

**当前仍是模拟成交记账接口，而不是自动撮合器。** 入场/退出价格由调用方提供，不能把它误认为按下一可执行bar自动成交。下一阶段要实现后台模拟撮合服务：从实时行情快照读取信号，记录信号时刻；使用信号之后的首个可成交报价/分钟bar模拟成交；处理部分成交、涨跌停/停牌不可成交、滑点、手续费、持仓止损止盈和收盘强制退出。撮合器应只读取已发生的行情，不允许回填使用未来bar。


## 10. 模拟委托队列与因果成交登记（撮合基础层）

新增接口：

- `POST /api/strategy/fusion/paper/order`：按策略版本、市场状态和已批准规律组合创建待撮合委托，数量必须为10张整数倍，并要求失效时间晚于信号时间。
- `POST /api/strategy/fusion/paper/order/fill`：登记行情适配器计算出的部分成交或全部成交；同一委托同一bar不可重复登记，累计成交量不可超过委托量。

委托状态为 pending/filled，保存原始信号时间、失效时间、请求数量、累计成交数量和更新时间；成交记录独立保存 bar 时间、价格、数量、费用和滑点。

**因果约束**：成交 bar 时间必须严格晚于信号时间；同一信号 bar 成交会被拒绝。部分成交后委托保持 pending，全部成交后变为 filled。委托创建必须再次校验精确策略版本、市场状态和人工批准的 variant。

**本阶段边界**：当前填单接口是撮合适配器的持久化入口，不是自动行情扫描器。调用方传入的成交数量必须由适配器按已确认的行情成交量单位、参与率、可交易状态和剩余委托量计算；服务端尚未自动读取 minute_bar 并驱动撮合，也尚未把多笔部分成交自动合并为正式持仓。不能将该基础层描述为已完成自动模拟交易闭环。
