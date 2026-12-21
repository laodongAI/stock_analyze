# 可转债多周期反转策略开发跟踪

> 目标：将“15m 下跌背景 + 5m 先行反转 + 15m 确认/持有 + 30m/60m 趋势过滤 + 量能与支撑阻力验证”落入 V2 的 selection/buy/sell/risk 四类策略体系。
>
> 约束：所有变更只提交到 `main`；策略定义只通过 `strategy_data/v2/strategies.json` 和专用 importer 进入 V2 数据库；不直接编辑数据库；不连接实盘；不触发 Actions/CI/构建/测试工作流。

## 当前阶段状态

| ID | 状态 | 任务 | 实施范围 / 验收条件 |
|---|---|---|---|
| MTR-001 | 已提交，待本地验收 | 为多周期装配器增加 60m 支持 | `multi_timeframe_features.py` 支持 5m/15m/30m/60m/1d；未来 Bar、未完成 Bar、as_of 不一致仍必须阻断。 |
| MTR-002 | 已提交，待本地验收 | 为 60m Provider 增加独立快照和默认新鲜度窗口 | `native_market_feature_provider.py` 对 60m 单独请求、计算指标；默认最大年龄 75 分钟；自定义 max_age 可局部覆盖而不丢失其他周期默认值。 |
| MTR-003 | 已提交，待本地验收 | 建立周期限定 FeatureSpec | `feature_specs.py` 新增显式 `*_5m`/`*_15m`/`*_30m`/`*_60m` 合同，周期写入 input_timeframes，语义版本为 `v2-mtf-indicators-1`。 |
| MTR-004 | 已提交，待本地验收 | 建立周期限定特征别名 | `native_feature_catalog.py` 增加周期别名，分别映射到各自周期的 IndicatorSnapshot，不允许把 5m 值复用为 15m/30m/60m 值。 |
| MTR-005 | 已提交，待本地验收 | 静态校验记录周期依赖 | `type_checker.py` 将周期限定特征的 timeframe 写入 ValidationReport.required_timeframes；前一根 Bar 特征以 series_offset=-1 绑定同周期指标。 |
| MTR-006 | 已提交，待本地验收 | 增加多周期契约测试 | 新增 `tests/strategy_v2/test_multitimeframe_reversal_contract.py`，覆盖 60m 装配、独立 Provider 快照、别名、周期依赖和前一根 Bar 绑定。尚未运行测试。 |

## 后续开发顺序

| ID | 状态 | 任务 | 设计要求 / 验收条件 |
|---|---|---|---|
| MTR-007 | 已提交，待本地验收 | 同时段量能特征 | 已增加 `volume_ratio_same_slot_{tf}`；按 Asia/Shanghai 的 HH:MM 槽位，只比较此前最多 10 个交易日的同槽已完成 Bar，至少 3 个样本，使用中位数；要求可信来源、单位=手、per_bar 和周期匹配；不可信或样本不足返回 UNKNOWN，不回退普通滚动均量。代码：`native_market_feature_provider.py`、`feature_specs.py`、`native_feature_catalog.py`、`type_checker.py`。 |
| MTR-008 | 部分完成，待本地验收 | 支撑/阻力与空间评估 | 已在 `native_market_feature_provider.py` 增加 3 根左侧 + 2 根右侧确认的 swing high/low，输出最近支撑/阻力、距离比例、跨交易日触碰次数和到阻力位的空间/风险比；证据包含 pivot 时间和 `confirmed_at`，未完成右侧确认的拐点不参与计算。仍需补充成交密集区/成交量分布带、参数稳健性和更多边界测试。FeatureSpec/目录/静态类型已登记。 |
| MTR-009 | 部分完成 | 多周期特征组装进入策略决策上下文 | 已新增 `build_strategy_suite_feature_view()`：从 selection/buy/sell/risk 四个表达式的 FeatureSpec 自动推导所需周期，按 5m 主周期组装独立快照；`decision_runtime.py` 校验每个特征的来源周期、时间戳，前一根 Bar 必须早于 as_of；Provider、装配器和跨资产对齐的新鲜度按交易时间计算并扣除 11:30–13:00 午休，但跨交易日仍按墙钟时间判陈旧；装配器以债券主 5m Bar 为锚，拒绝任何晚于主决策 Bar 的高周期/跨资产快照。仍需把 builder 接入回测/模拟盘 DecisionContext 构造入口，并验证真实 Provider 完整调用链。缺周期、as_of 不一致、未来/未完成 Bar、陈旧或质量不足均 fail-closed。 |
| MTR-010 | 待开发 | 5m/15m 反转状态机 | 明确 S0 15m 下跌、S1 5m 底部候选、S2 5m 初步反转、S3 15m 确认、S4 持有、S5 5m 顶部退出；早期试探和确认后加仓必须区分状态与仓位档位，不能只用一个 Boolean 信号伪装成完整状态机。 |
| MTR-011 | 待开发 | MACD 语义与买入策略 | 分开判断 DIF/DEA 交叉、HIST 正负区间、HIST 连续变化、DIF/DEA 零轴位置；5m 先行反转可早于 15m 转红，但须满足风险批准和更小试探仓位；15m 确认后才能升级仓位；30m/60m 用于趋势评级/逆势限制，不得要求高周期先翻红而造成信号过晚。 |
| MTR-012 | 待开发 | 卖出与保护利润 | 5m HIST 缩短/顶部结构先预警，确认顶部或死叉时允许提前退出；15m 动能转弱用于持仓保护；支撑失守、硬止损和风险退出优先级高于普通持有信号；支持分批止盈/减仓并保持 FIFO 账本正确。 |
| MTR-013 | 待开发 | 选债策略 | 15m 超跌/下跌环境作为候选池；5m 动能改善、量能、流动性、正股联动、支撑距离和上方阻力空间共同评分；输出 Top-N、入选理由、排除理由和 as_of 快照；禁止只因单一 MACD 信号入选。 |
| MTR-014 | 待开发 | 风控策略衔接 | 复用现有账户风控中心，不重复实现账户风险；增加策略级单笔风险、可承受止损距离、流动性/行情新鲜度和早期试探仓位上限；任何未知状态禁止新增仓位，但不能阻止降低已有风险。 |
| MTR-015 | 待开发 | 四类策略数据文件 | 生成 selection/buy/sell/risk 四个策略定义，写入 `strategy_data/v2/strategies.json`；每个表达式依赖都必须已注册并具有周期 FeatureSpec；metadata 写明状态机、执行时点、阈值单位、缺失策略和风险边界。 |
| MTR-016 | 待开发 | 导入前审查 | 使用 `scripts/import_strategy_data.py --dry-run` 对真实本地 V2 DB 做只读计划；检查节点/特征合同哈希、依赖周期、导入身份和版本追加计划。未通过不得正式导入。 |
| MTR-017 | 待开发 | 历史回测与验收 | 对比单周期基线、5m先行、15m确认、30m/60m过滤、同槽量能、支撑阻力过滤和提前退出；统计胜率、盈亏比、最大回撤、MFE/MAE、持有时间、费用滑点和市场环境分组；与 V1 同输入 parity 通过前保持 execution_ready=false。 |
| MTR-018 | 待开发 | 本地验收与发布门禁 | 用户本机执行定向 pytest、完整后端测试和前端构建；助手不触发 GitHub Actions/CI。策略导入、回测和 parity 均通过后，再讨论模拟盘接入；本阶段不接实盘。 |

## 关键语义约定

1. 周期键采用 `{feature}_{timeframe}`，例如 `macd_hist_5m`、`macd_hist_15m`、`macd_hist_30m`、`macd_hist_60m`；前一根已完成 Bar 使用 `prev_{feature}_{timeframe}`。
2. MACD HIST 正负区间、HIST 变长/缩短、DIF/DEA 金叉死叉和零轴位置是不同条件，不能混用。
3. 普通滚动 `volume_ratio` 不等于同一交易时刻量比；同槽量比必须单独定义。
4. 所有正式决策使用已完成 Bar；形成中的 Bar 只能输出非执行预警。
5. 缺失、陈旧、未预热、来源/单位不可信、跨周期 as_of 不一致，均不能被当成 0 或自动填充。
6. 策略配置导入成功不等于策略已具备可执行性，更不代表策略盈利；回测、同输入 parity 和执行门禁是独立验收项。
