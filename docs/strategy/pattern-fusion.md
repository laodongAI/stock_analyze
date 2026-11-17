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

首版支持五个维度：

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

## 5. 融合回测 API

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

接口读取转债5分钟行情，并尝试读取对应正股5分钟行情；正股特征只按相同时间戳对齐，缺失时正股联动特征全部为 false（fail-closed）。它返回历史回测结果、成交明细、净值曲线、各维度触发次数和正股分钟数据可用性。当前版本是单标的融合回测入口，尚未提供策略定义持久化、跨标的组合资金分配、策略版本管理和完整滚动样本外实验；不得将它描述为完整策略实验室。

## 6. 验收与后续工作

先执行：

```powershell
python -m pytest tests/test_behavior_research.py tests/test_strategy_fusion.py tests/test_behavior_research_routes.py tests/test_strategy_lab.py -q
cd frontend
npm run build
```

后续迭代按顺序补齐：正股/市场联动特征、跨标的组合资金账本、策略定义与版本持久化、时间滚动样本外、成本压力测试、消融实验、实时模拟交易。所有实验必须保存数据截止时间、规则配置、成本参数和代码版本。
