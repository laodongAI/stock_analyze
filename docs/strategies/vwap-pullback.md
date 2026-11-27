# 可转债日内 VWAP 回踩策略

## 1. 策略定位

新增 VWAP 不是替代现有底拐、放量突破或股债联动策略，而是补充一种适合趋势行情的“回踩均价后继续走强”机会。

适用场景：
- 市场处于上行或震荡偏强状态；
- 转债价格处于日内 VWAP 上方或重新收复 VWAP；
- 回踩过程中卖压减弱，随后出现收复和成交量确认；
- 正股走势没有明显背离，流动性满足交易门槛。

不适用场景：
- 单边下跌、指数 risk_off；
- 转债价格持续在 VWAP 下方；
- 成交量过低、盘口价差过大；
- 强赎、停牌、退市或信用事件风险未排除。

## 2. 新增特征

| 维度 | 特征 | 含义 |
|---|---|---|
| vwap | vwap_above | 当前已收盘 bar 的 close 高于当日 VWAP |
| vwap | vwap_reclaim | 近期触及 VWAP 后，当前 bar 从下方重新收复 |
| vwap | vwap_pullback | 近期回踩 VWAP、收盘重新站上、阳线确认，且 MA20 趋势向上、量比不低于 0.8 |
| vwap | vwap_slope_up | 当日 VWAP 高于 3 根 bar 前的 VWAP |

VWAP 使用典型价格 (high + low + close) / 3 乘成交量累计，再除以累计成交量；每个交易日独立重置。缺失或无效成交量按 0 处理，不跨日累积。

所有特征仅使用当前及历史 bar，不读取未来数据。历史回测使用已完成 bar；如果接入实时扫描，必须等待当前周期 bar 完成后再确认信号，真实成交仍遵循统一执行引擎的下一可执行时点规则。

## 3. 融合策略配置示例

~~~json
{
  "dimensions": {
    "trend": ["ma20_above", "ma20_rising"],
    "vwap": ["vwap_above", "vwap_reclaim", "vwap_slope_up"],
    "momentum": {
      "mode": "any",
      "conditions": ["macd_bull", "macd_turn_up", "kdj_turn_up"]
    },
    "volume": ["volume_surge"],
    "stock_linkage": ["stock_bond_aligned_up"]
  },
  "required_dimensions": ["trend", "vwap"],
  "weights": {
    "trend": 0.25,
    "vwap": 0.30,
    "momentum": 0.20,
    "volume": 0.10,
    "stock_linkage": 0.15
  },
  "score_scope": "optional_dimensions",
  "min_score": 0.60,
  "exit": {
    "mode": "any",
    "conditions": ["macd_bear", "ma20_falling"]
  }
}
~~~

配置应先在策略回测和滚动样本外验证中评估，不默认开启实盘自动下单。

## 4. 验证要求

- 至少覆盖上涨、震荡、下跌三种市场状态；
- 采用按时间顺序的训练/验证/样本外切分；
- 与现有底拐、放量突破、MACD/KDJ 策略做消融比较；
- 统计信号后 1/3/5/10 根 bar 的收益分布、最大不利波动、最大有利波动；
- 计入佣金、价差、滑点、停牌、涨跌停和部分成交；
- 单独统计转股溢价率、剩余规模、评级、剩余期限分层表现；
- 不允许只用总收益或胜率判断策略有效性。

## 5. 当前边界

VWAP 维度已加入多规律融合特征编译器，可由策略配置选择；现有默认策略和实盘自动执行路径不因此改变。是否推广为默认策略，必须由样本外结果决定。
