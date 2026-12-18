# 可转债点时特征合成 Golden Vectors

日期：2026-12-18  
状态：合成输入/输出契约已添加；Golden Vector 状态仍为 pending，尚未运行测试，也没有真实历史回放证据。

## Vector 文件

tests/strategy_v2/fixtures/bond_point_in_time_golden_vectors.json

单一向量包含历史 profile、market_tick、call/put 事件、版本化合成交易日历、八项数值输出，以及回售状态和两种事件阶段输出。每个 FeatureSpec 的 golden_vector_id 与 fixture 对应。

| Feature | 合成预期 | 单位 |
|---|---:|---|
| days_to_maturity_calendar | 730 | calendar_day |
| bid_ask_spread_bps | 16.6666667 | bps |
| double_low | 145.5 | bond_price_plus_premium_points |
| conversion_value | 95.61752988 | CNY_per_100_face |
| redeem_days_to_last_trade_calendar | 5 | calendar_day |
| redeem_days_to_redemption_calendar | 7 | calendar_day |
| redeem_days_to_last_trade_trading | 3 | trading_day |
| redeem_days_to_redemption_trading | 5 | trading_day |\n| is_resale_active | true | boolean |\n| redeem_event_stage | announced | event_stage |\n| resale_event_stage | active | event_stage |

合成交易日历明确列出 2026-04-02、04-03、04-06、04-07、04-08；它不代表真实交易所节假日安排。

## 验证边界

新增测试会通过 V1BondFeatureProvider 的真实 SQLite 查询路径加载 fixture，核对点时 profile、Tick、事件阶段、单位和数值；另有事件观察时间回放测试，验证同一 as_of 的 fingerprint 稳定，未来状态修订不污染历史视图。当前没有运行测试。

这些合成 vectors 只能验证代码公式和契约，不验证历史行情覆盖率、数据源修订、事件采集完整性或真实交易日历。故所有新 FeatureSpec 继续保持 golden_vector_status=pending，且不加入 DEFAULT_FEATURE_TYPES。
