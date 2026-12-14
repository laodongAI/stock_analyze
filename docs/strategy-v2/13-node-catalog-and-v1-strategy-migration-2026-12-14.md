# V2 节点目录扩充与 V1 策略迁移首批交付

日期：2026-12-14  
基线：main  
状态：源码已提交；运行测试/真实数据库导入尚待执行，不代表迁移验收完成。

## 1. 本轮代码交付

### 1.1 节点目录

将原先 4 个固定阈值节点扩展为 186 个版本化节点：

- 指标/趋势：可转债、正股、大盘指数、行业板块分别提供 MACD DIF/DEA/HIST、KDJ K/D/J、RSI、ATR、MA5/10/20、EMA12/26 的独立命名空间节点。
- 时间序列：MACD DIF/DEA、KDJ K/D 上穿/下穿，以及 MACD柱体、KDJ-J、RSI、量比的上升/下降节点；只使用当前与前一根已完成 Bar。
- 量价/价格行为：成交量比、涨跌幅，以及指标上升/下降方向节点。
- 正股联动：正股相对转债强度、正股价格、正股涨跌幅。
- 可转债估值/流动性：债券价格、成交额、转股溢价率。
- 可转债生命周期：剩余期限、停牌状态、强赎风险。

数值节点统一提供 GT/LT 参数化判断；节点不再按每个阈值复制实现。节点仍固定为不可变 node_id@version，使用完整 feature snapshot，要求已完成 Bar、新鲜数据；有预热要求的指标额外要求 warmup_complete。缺失/无效输入返回 UNKNOWN，不作为条件满足。

周期契约声明支持 1m/5m/15m/30m/60m/1d/daily；周期来自当前运行的 feature snapshot，不代表一个节点会同时计算所有周期。

### 1.2 数据覆盖边界

本批扩展 V1 只读行情适配器支持 bond/stock/index/sector 四类资产，并在 V1StrategyFeatureProvider 增加 stock_code、index_code、sector_code 可选输入。四类资产指标特征使用独立前缀，分别记录时间戳、新鲜度、有效性、预热和 source revision；节点只会读取实际传入的资产特征。指数/板块代码需要由运行配置明确提供，当前没有自动推断板块归属或默认创业板指数的逻辑。

本批的 MACD/KDJ/RSI/MA 等指标值由统一 IndicatorService 计算，按 bond/stock/index/sector 分别加载历史 Bar 和生成独立特征快照。没有传入对应资产代码时，该资产节点仍然返回 UNKNOWN，不会回退到可转债指标。

## 2. V1 策略来源与首批迁移

### 2.1 六套 V1 内置策略集

来源：stock_analysis/strategy_set_presets.py

| V1 ID | 原策略 | 核心规律 |
|---|---|---|
| rs_node_kdj | 节点KDJ底拐分批 | 15分钟KDJ低位拐头、5分钟确认、正股联动 |
| rs_panic_rebound | 放量暴跌反抽 | 放量急跌后KDJ底拐、收复暴跌K线中点 |
| rs_ma_breakout | 均线之上突破 | MA20上方运行、放量突破/回踩 |
| rs_relative_strength | 逆势抗跌 | 大盘下跌中转债抗跌，指数短周期转强 |
| rs_intraday_habit | 日内习惯复现 | 前一日时段规律、日内高低点与尾盘约束 |
| rs_growth_sync | 创业板红区放量同步 | 创业板15分钟MACD红区、放量、正股强联动 |

现有 stock_analysis/strategy_migration.py 会将这六套策略拆分为 24 个 selection/buy/sell/risk 类型化资产，保留 legacy ID、版本、原始规则快照、选债权重和账户参数。资产默认 research，不自动批准、不启动模拟。

本轮新增 migrate_strategy_sets_and_build_combinations()，在 24 个资产成功导入后，按每套策略创建一个四策略精确引用的组合草稿，共 6 个组合。组合 ID 为 rs_*.combo，绑定各自 .selection/.buy/.sell/.risk@v1。迁移接口为 POST /api/strategy/sets/migrate-v1，可重复调用；发现同 ID 组合绑定不一致时会拒绝覆盖。

组合只处于 draft。不会创建模拟账户、不会启动引擎、不会授予审批或模拟交易权限。

重要架构边界：上述 24 个资产和 6 个组合草稿当前由 stock_analysis.strategy_repository（现有 typed-domain 迁移层）持久化；它们尚未写入 backend/strategy_v2/infrastructure/strategy_repository.py 的独立 strategy_v2.db，也没有转换为 backend/strategy_v2 的 AST 节点依赖闭包。因此这属于 V1 规则快照拆分和组合草稿构建，不得标记为最终 V2 原生迁移完成。下一步必须完成双仓库映射/迁移，且只在规则等价转换通过后才能将策略发布到最终 V2 资产库。

另外，六套预设的 selection 是可转债候选池筛选，并不等同于完整 A 股正股选股模型。正股独立股票池、行业/指数选股排名仍需单独迁移。

### 2.2 迁移语义边界

24 个资产当前保存的是类型化规则快照和来源映射，不等于所有 V1 规则都已转换为 V2 AST 节点。尤其：
- selection 的完整候选过滤、评分、排名、10只标的快照；
- buy 的分批入场状态机、节点时间窗、5m/15m联动；
- sell 的 MACD分阶段退出、利润保护、冷却期和强制退出；
- risk 的订单参与率、资金冻结、单笔风险、最大回撤和生命周期门禁；

都必须继续逐项转换/适配并通过 V1/V2 同数据双跑，不能仅凭迁移资产存在就宣称规则可执行。

### 2.3 其他 V1 策略来源尚未完成

下列模块需要后续逐项盘点并迁移，不能以六套 preset 代表 V1 全部策略：
- stock_analysis/strategy_selection.py：候选池过滤、评分、排名、选债解释和快照。
- stock_analysis/strategy_fusion.py：趋势、动量、量价、波动率、VWAP、价格行为、正股联动。
- stock_analysis/paper_intraday_rules.py：盘中买卖行为。
- stock_analysis/strategy_sell_policy.py：5m执行、30m趋势确认的MACD分阶段退出。
- stock_analysis/strategy_lab.py / strategy_catalog.py：研究策略与事件研究。事件研究不得伪装成可交易策略。
- stock_analysis/strategy_set_review.py：事后复盘逻辑，只能用于复盘，禁止进入实时决策。

## 3. 自动化测试覆盖

新增/更新：
- tests/strategy_v2/test_builtin_nodes.py：节点目录覆盖、阈值执行、UNKNOWN、强赎/停牌状态、预热门禁。
- tests/strategy_v2/test_api_catalog.py：节点目录契约断言。
- tests/test_strategy_migration.py：六套组合生成、幂等重入、引用冲突拒绝。

这些测试尚未在当前环境实际运行。GitHub Actions Runner 最近的失败发生在 runner 分配前（runner_id=0、steps=0），不能当作测试通过或失败。

## 4. 下一批必须完成

1. 把节点扩展到独立的 bond/stock/index/sector 数据对象，先扩展只读数据适配器和历史 as-of 证据，再开放节点。
2. 增加 CROSS_UP/CROSS_DOWN、RISING/FALLING、连续Bar、窗口统计、背离、突破/跌破、支撑阻力等时间序列节点；必须定义窗口和未来数据隔离。
3. 逐项把 V1 RuleParams/纯决策函数转为 V2 节点/AST，无法表达的状态机保留为受契约约束的专用策略编排器，不伪装成简单阈值节点。
4. 构建更多组合策略，包括超跌反弹、趋势突破、逆势抗跌、创业板共振、正股联动、日内习惯；组合只进入 research，经过回测、样本外和风险审查后才可能申请审批。
5. 对同一历史区间、同一行情切片执行 V1/V2 双跑，生成逐条件、逐信号、逐订单、逐成交差异报告。
