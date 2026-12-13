# Strategy System V2 目标架构

## 1. 产品对象模型

V2 明确区分五种对象：

1. **Node Definition / Node Version**：最小可执行逻辑，具有参数、输入/输出、周期、预热、缺失值和解释契约。
2. **Strategy Asset / Strategy Version**：某一策略类型下的 AST 根表达式、参数和固定节点版本依赖。
3. **Strategy Suite / Suite Version**：固定引用 selection、buy、sell、risk 四类策略精确版本，以及资金、执行和市场配置。
4. **Run / Run Snapshot**：一次回测或模拟运行，固定套装版本、数据切片、标的池、引擎版本、代码 SHA 和执行参数。
5. **Review / Experiment / Promotion**：自动报告、人工复盘、优化候选、回归实验和审批晋升记录。

命名和 ID 均稳定；历史版本不可变。生命周期投影可以变化，但版本定义、参数、AST、节点依赖和摘要不能覆盖。

## 2. 节点契约

建议接口：

```python
class StrategyNode:
    node_type: str
    node_version: str
    parameter_schema: dict
    input_schema: dict
    output_schema: dict

    def validate_params(self, params, context) -> ValidationResult: ...
    def required_history(self, params) -> HistoryRequirement: ...
    def evaluate(self, context, params) -> NodeResult: ...
    def explain(self, result) -> Explanation: ...
```

NodeResult 至少包括：
- `matched`：true / false / unknown；unknown 不可隐式当作 true。
- `value` 和 `actual_values`：实际指标/比较值。
- `bar_timestamp`、`timeframe`、`data_as_of`。
- `reason_code`、`reason_text`。
- `node_id`、`node_version`、参数摘要。
- `data_quality`、`missing_inputs`、`warmup_remaining`。

节点类别：指标、K 线形态、量价、价格行为、正股联动、市场环境、时间窗口、可转债生命周期/估值/流动性、账户/持仓/风控。先审计并包装已有实现，缺失项才新增实现。

## 3. 表达式 AST

支持：
- 布尔：AND、OR、NOT。
- 集合：IN、NOT_IN。
- 比较：GT、GTE、LT、LTE、EQ、NE、BETWEEN。
- 时间序列：CROSS_UP、CROSS_DOWN、RISING、FALLING、CONSECUTIVE、WITHIN_WINDOW。
- 聚合：COUNT、ANY、ALL、AT_LEAST（仅在定义了窗口和空值语义时）。
- 嵌套表达式和有界深度/节点数。

静态校验必须检查：
- 节点/版本是否存在且可用；
- 参数类型、范围和枚举；
- 输入输出类型兼容；
- 周期是否可用、数据频率能否支撑；
- 历史预热是否足够；
- unknown/missing 数据的传播规则；
- AST 最大深度、节点数量和执行成本。

NOT/IN 不能只按字符串操作；所有运算必须有明确的三值逻辑语义。默认 fail-closed：关键行情/风险输入 unknown 时不产生开仓许可。

## 4. 策略类型与套装

策略类型：
- selection：候选池过滤、评分、排序、入选/排除原因，目标监控数量可配置；本项目默认套装监控目标 10 只，必须记录不足 10 只的原因，不能伪造补足。
- buy：入场确认、分批建仓和信号有效期。
- sell：止盈、止损、利润保护、减仓和退出。
- risk：单笔风险不超过 2%、单债/总仓位、最大回撤、流动性、停牌、行情陈旧、赎回/到期等门禁。

套装版本必须固定四类 `strategy_id + version + digest`，以及：
- AST 和节点版本闭包；
- 账户/资金/仓位/交易成本配置；
- 行情与数据快照策略；
- 成交模型、时间周期和市场环境配置；
- 策略运行时版本、执行模型版本和代码 SHA。

套装不能引用动态 latest。策略或节点更新不会改变历史套装。

## 5. 统一策略运行时

架构：

```text
Market/Data Adapter
       |
Completed-Bar & Data-Quality Gate
       |
Feature/Indicator Service
       |
Versioned Node Evaluators
       |
Typed AST Evaluator
       |
Selection / Buy / Sell / Risk Orchestrator
       |
Decision + Explanation + Evidence
       |
Execution Port
  |                 |
Historical Fill     Paper Fill
  Adapter           Adapter
  |                 |
Shared Ledger Contract / Event Model
       |
Run Snapshot + Review Evidence
```

回测和实时模拟共用：
- 节点计算及 AST；
- 策略编排；
- 风控决策；
- 信号结构、原因码和审计事件；
- 资金/持仓/费用/绩效口径；
- 订单生命周期语义。

允许不同：
- 行情来源和数据加载方式；
- 历史逐 Bar 驱动与实时事件驱动；
- 成交适配器的输入数据源。

成交模型规则必须由同一执行策略配置定义，并通过同一套契约测试。信号确认后，只能在下一可执行时点成交；对 5 分钟策略使用下一可执行 5 分钟 Bar，除非策略明确声明其他周期。不能把信号 Bar 自身价格当作成交价。

## 6. 复盘与版本优化

自动复盘以不可覆盖的 Run Snapshot、Decision Trace、Order/Fill 和市场数据快照为输入，输出：
- 选债命中/遗漏；
- 买入及时性和错过机会；
- 卖出质量、卖飞/过早退出/回撤保护；
- 风控触发与绕过检查；
- 节点贡献、失败条件和数据质量；
- 市场环境分层表现；
- 成本、滑点和流动性归因。

人工复盘追加用户结论、标签、备注和证据引用，不覆盖自动报告。

优化流程：复盘问题 → 创建候选定义/新版本 → 同区间同口径回归 → 样本外/滚动验证 → 版本差异报告 → 审批 → 模拟发布。AI 建议不具备直接改写已批准版本或直接开仓权限。

## 7. 主要数据实体

建议逻辑实体（物理表名在 schema review 后确定）：
- `strategy_node`, `strategy_node_version`
- `strategy_asset`, `strategy_version`, `strategy_version_node_ref`
- `strategy_suite`, `strategy_suite_version`, `strategy_suite_part_ref`
- `strategy_run`, `strategy_run_snapshot`, `strategy_decision`, `strategy_node_evaluation`
- `strategy_order`, `strategy_fill`, `strategy_position_event`, `strategy_account_event`
- `strategy_review`, `strategy_manual_review`, `strategy_optimization_task`
- `strategy_experiment`, `strategy_experiment_variant`, `strategy_regression_result`
- `strategy_approval_event`, `strategy_audit_event`

不得直接复制旧表结构后另建一套重复事实表。先定义实体边界、主键、唯一约束、外键、索引、迁移和幂等规则。

## 8. 前端信息架构

V2 工作区先以独立路由和组件交付，不覆盖 V1：
- 策略资产：节点库、策略库、可视化 AST 编辑器、节点测试、版本差异。
- 套装中心：四类策略精确绑定、套装版本、风险预审和依赖图。
- 实验中心：回测、样本外、消融、参数实验、版本比较。
- 模拟中心：运行实例、实时信号、订单、成交、持仓、资金和健康状态。
- 复盘中心：自动报告、人工复盘、K 线回放、优化任务。
- 版本追踪：策略/节点/套装/运行/审批关系。

所有交易信号和成交都可跳转同一 K 线组件，并展示对应时间点的行情、指标、节点判定、AST 路径、策略版本、风控结果和成交事实。

## 9. 安全与正确性约束

- 不允许执行任意 Python、eval、动态导入或用户提供代码；AST 只允许注册的节点类型和运算符。
- 节点计算必须确定性、可测试、可观测；外部数据调用不放在 evaluator 内。
- 使用已完成 K 线；正股/指数按决策时间截断，禁止未来数据。
- unknown 数据按显式策略处理；关键开仓条件 fail-closed。
- 未批准版本不可新开仓；撤销批准后在扫描、委托创建、成交前重新校验。
- 运行实例固定 suite version 和独立 PAPER_ONLY 账户；不接真实下单。
- 每个 run 使用幂等键和事件账本，重启可恢复。
