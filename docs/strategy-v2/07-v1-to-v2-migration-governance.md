# V1 → V2 迁移治理与资产复用决策

- 状态：ACCEPTED（迁移路线决策）；各项代码迁移仍需逐项验收
- 生效分支：`main`
- 决策：V2 为唯一长期架构主线；V1 冻结同类新功能，作为算法、业务语义、历史数据和兼容接口的来源
- 备份：`backup/main-before-strategy-v2-20261214`（保护重构前 main；另有历史归档分支，详见 README）
- 本文不是运行验收报告。没有实际测试/运行证据的能力一律标记为待验证。

## 1. 决策与边界

采用方案 A，但按“先立契约、逐项迁移、双轨对照、切换入口、最后删除”的顺序实施。

1. V2 是节点、AST、策略资产/版本、四类策略、套装、统一运行时、复盘、实验和版本回归的唯一目标实现。
2. V1 不再新增与 V2 重叠的策略定义、执行引擎、回测/模拟账本、复盘工作流或策略演化能力。
3. V1 现有算法不得因“旧”而自动废弃。必须先提取业务语义、输入/输出、数据口径、时间因果性、边界行为和测试，再决定复用、适配或替换。
4. 迁移期间允许 V1/V2 暂时共存，但不得让两套引擎同时写同一模拟账户、订单或成交事实。
5. 历史表、运行记录、复盘报告、策略版本和用户配置先保留。不能用删除旧代码代替数据迁移。
6. 任何 V1 下线都必须具备功能级回滚开关和迁移前备份；不得直接清理数据库或做破坏性 schema 操作。

## 2. 架构决策：V2 的权威边界

| 领域 | 唯一权威实现 | V1 的定位 |
|---|---|---|
| 节点定义/版本/参数与输入输出契约 | V2 Node Registry | 旧规则和特征实现的算法来源 |
| 逻辑组合与静态类型检查 | V2 AST / Type Checker | 扁平 RuleParams 只读导入/转换来源 |
| selection / buy / sell / risk | V2 Strategy Asset + immutable Version | 旧策略配置映射，不再独立演进 |
| 四策略精确绑定 | V2 Suite Version | 旧策略集用于历史映射 |
| 决策、风险与订单执行语义 | V2 Runtime + Execution Contract | V1 仅提供对照样本/适配器 |
| 账户、订单、成交与运行审计 | V2 Run/Ledger Contract | V1 历史数据只读保留，逐项导入或查询 |
| 自动复盘/人工复盘/优化实验 | V2 Review/Evidence/Experiment | V1 归因算法和报告作为迁移基准 |
| 前端新策略工作流 | V2 六中心信息架构 | V1 页面迁移期保留，之后重定向/退役 |

禁止新建第三套策略模型或将 V1 的 RuleParams 原样复制成 V2 的平行规则体系。

## 3. V1 资产迁移清单（首轮静态映射）

以下映射基于当前 main 中的代码静态检查。列入“候选复用”不代表算法正确性或运行行为已验收。

| V1 来源 | 已知能力/价值 | V2 目标 | 迁移方式 | 当前状态 |
|---|---|---|---|---|
| `stock_analysis/strategy_set_rules.py` | RuleParams、阈值/枚举/规则计算 | Node Definition + AST 参数 | 逐字段映射；拆出独立 evaluator；保留旧配置原文和来源 ID | INVENTORY |
| `stock_analysis/strategy_fusion.py` | trend/momentum/volume/volatility/VWAP/price action/stock linkage 特征 | Feature Service + 节点 evaluator | 先统一特征名、单位、周期、as-of、warmup，再复用计算 | INVENTORY |
| `stock_analysis/paper_intraday_rules.py` | 盘中行为决策规则 | buy/sell 节点与策略编排 | 提取纯决策函数；明确状态输入和因果边界 | INVENTORY |
| `stock_analysis/strategy_sell_policy.py` | MACD/退出政策 | sell 节点与卖出策略 | 拆分条件节点、组合 AST、解释证据 | INVENTORY |
| `stock_analysis/paper_market_regime.py` | 创业板指数市场环境闸门 | market-regime 节点 + risk/buy AST | 复用公式；验证多周期对齐和缺失数据 fail-closed | INVENTORY |
| `stock_analysis/strategy_selection.py` | 候选评分、排名、入选/排除原因和快照 | selection runtime + Selection Evidence | 保留排序口径，输出候选全量证据和 point-in-time universe snapshot | INVENTORY |
| `stock_analysis/strategy_set_engine.py` | V1 replay/live 决策和账本模型 | V2 Runtime/Execution/Ledger | 仅做语义对照和契约测试，不复制第二套引擎 | INVENTORY |
| `stock_analysis/paper_strategy_runtime.py` | 历史/实时部分共用的策略决策 | V2 StrategyRuntime | 提取可验证的决策规则，逐条做双跑差异分析 | INVENTORY |
| `stock_analysis/paper_execution.py` | 参与率、价格边界、风险限量等 | V2 Execution Model | 逐规则适配并以成交契约测试锁定 | INVENTORY |
| `stock_analysis/strategy_set_review.py` | 亏损归因、应买未买、应卖未卖、卖飞/过早退出分析 | V2 Review Engine + Node Evaluation Evidence | 保留指标口径；将可解释归因映射到节点/AST/Decision Trace | INVENTORY |
| `stock_analysis/strategy_set_evolution.py` | 复盘→候选→有界参数调整→回归→模拟晋升 | V2 Optimization Task + immutable candidate version + Experiment/Approval | 复用候选生成和护栏思想；所有写入改为 V2 版本/实验契约 | INVENTORY |
| `stock_analysis/strategy_regression.py` | 历史逐 Bar 回归、成本/仓位/风险参数 | V2 Backtest/Experiment | 对齐数据池、时间窗口、费用、滑点、Bar 和成交语义后对照 | INVENTORY |
| `stock_analysis/strategy_set_store.py` | 追加式版本、摘要和审计 | V2 Strategy/Suite Repository | 只迁移历史对象/版本映射；V2 仓储为新事实源 | INVENTORY |
| V1 K 线复盘组件 | 交易点位、时间轴与图表交互 | V2 Review/K-line Replay | 复用组件和交互，绑定 V2 Decision/Order/Fill/Evidence | INVENTORY |

### 3.1 复盘算法迁移特别约束

V1 `strategy_set_review.py` 文件头已明确：应买/应卖判断会使用事后 Bar，只能用于复盘，绝不能进入实时决策。V2 必须保留这个隔离。

- 自动报告不可被人工结论覆盖；人工复盘以追加记录形式保存。
- 每条归因必须区分“当时可见证据”和“事后观察证据”。
- 卖飞率、潜在收益损失、应买未买、应卖未卖等指标必须保留公式版本、观察窗口、价格基准和过滤条件。
- 节点级归因不能简单把某个旧参数名称改成 node_id。必须保存当时 Node ID/Version、AST path、参数摘要、NodeResult、数据快照和决策时间。
- 当旧报告没有节点级证据时，标记为 legacy/unattributed；不得伪造节点归因。
- 优化建议只能生成候选版本，不能覆盖已审批版本，也不能直接启动模拟账户。

## 4. 节点库扩充路线

节点类别以目标架构文档为准。先盘点/封装已有算法，再补真正缺失的 evaluator。每个发布节点必须具备：稳定 node_id、不可变 node_version、参数 schema、输入/输出类型与单位、周期、warmup、missing/unknown 语义、质量门禁、纯度声明、解释信息、正反例和自动化测试。

| 类别 | 首批候选 | 优先级 | 备注 |
|---|---|---:|---|
| 指标/动量 | MACD DIF/DEA/柱体、KDJ K/D/J、RSI、MA/EMA、ATR | P0 | 公式必须与 V1 逐值对照 |
| 量价 | 量比、成交额、放量/缩量、量价背离 | P0 | 明确同时间段基准与成交量单位 |
| 价格行为 | 突破/跌破、均线偏离、支撑阻力、连续涨跌、回撤 | P0 | 需要窗口与前视边界 |
| 正股联动 | 正股涨跌幅、相对强弱、同步/背离 | P0 | 正股映射、交易日历、时间对齐必须有证据 |
| 市场环境 | 创业板指数 MACD/量能、趋势/震荡/风险状态 | P0 | 作为环境上下文，不把事后分类用于当时决策 |
| K 线形态 | 锤头、吞没、十字星、缺口、平台突破 | P1 | 先定义复权/影线/容差口径 |
| 可转债生命周期 | 强赎、回售、到期、最后交易日、停牌/临停 | P0 | 生命周期节点默认 fail-closed |
| 可转债估值/流动性 | 转股溢价率、转股价值、余额、成交额、买卖价差 | P0 | 需 point-in-time 数据，避免用当前状态回填历史 |
| 风控/账户 | 单笔风险、仓位、最大回撤、资金、冷却期、订单有效期 | P0 | 风控决策是独立策略类型，不得作为普通买入条件绕过 |

节点数量不作为验收目标；每类按业务价值和可靠数据逐项交付。没有可信数据或无法定义因果语义的节点不得发布。

## 5. 分阶段迁移和准入门槛

### M0 — 治理与冻结（当前）
- [x] 确认 V2 为唯一长期架构主线。
- [x] 明确 V1 停止同类新功能开发。
- [ ] 形成完整 V1→V2 模块/API/表/页面/测试清单。
- [ ] 本地备份工作区未提交内容并核对远程 Tag/归档分支。
- [ ] 完成本地 pytest、前端 typecheck/build 的可重复基线。

准入：映射清单覆盖核心业务能力；所有未验收代码显式标记。

### M1 — 节点与 AST 业务覆盖
- [ ] 建立 V1 RuleParams → V2 Node/AST 的可逆导入映射（原始值保留，不承诺语义完全等价）。
- [ ] 优先迁移指标、量价、正股联动、市场环境、转债生命周期和风控节点。
- [ ] 为每个节点补 schema/时间/单位/warmup/unknown/解释和测试。
- [ ] 增加节点单测、AST 组合测试和 V1 公式逐值对照。

准入：节点通过契约测试；同一数据快照下的差异可解释；无未解释的未来数据泄漏。

### M2 — 选债与策略套装
- [ ] 迁移 V1 选债过滤/评分/排序，产出完整候选、入选、排除证据。
- [ ] 记录历史标的池快照、映射、评级、余额、溢价率、赎回/到期等 point-in-time 状态。
- [ ] 将旧策略预设映射为 selection/buy/sell/risk 四类不可变版本。
- [ ] 精确绑定四类版本、节点依赖、执行参数、数据版本和代码 SHA。

准入：真实历史日期可重建当日候选池；配置目标 10 只时不足数量必须给出原因，不允许伪造补足。

### M3 — 统一执行和账本
- [ ] V2 回测与模拟共用 StrategyRuntime、风险决策和 ExecutionModel。
- [ ] 把 V1 成交约束按契约逐项迁移，不迁移第二套状态机。
- [ ] 同一 Bar/数据切片下 V1/V2 双跑，输出信号、订单、成交、资金、持仓差异。
- [ ] 完成重启、幂等、并发、部分成交、撤单、过期和账本重放测试。

准入：同条件差异有逐项归因；账本资金持仓可完全对平；同一账户禁止双引擎并发写。

### M4 — 复盘与策略进化
- [ ] 迁移 V1 六维复盘口径（逐项核对当前实现，不以本表描述代替代码验收）。
- [ ] 建立 Decision Trace → Node Evaluation → Review Finding 的可追溯关系。
- [ ] 迁移有界候选生成、训练/验证护栏、成本压力测试和晋升/淘汰流程。
- [ ] 人工复盘追加存储，自动报告不可覆盖。
- [ ] 复盘指标保留公式版本和事后窗口，严禁进入在线决策。

准入：V1/V2 同一历史交易样本的复盘指标差异可解释；每个节点级归因都能追溯原始证据。

### M5 — 前端六中心收敛
- [ ] 策略资产（节点库/AST画布/单节点测试/策略版本）。
- [ ] 策略套装（四类策略精确绑定/风险预审/审批/快照）。
- [ ] 实验研究（回测/OOS/消融/版本回归）。
- [ ] 模拟交易（运行/信号/委托/成交/资金/持仓）。
- [ ] 复盘优化（自动/人工复盘/K线回放/候选任务）。
- [ ] 版本追踪（节点→策略→套装→运行→报告→审批）。
- [ ] 五类共享信息面板：版本、数据、风险、运行状态、证据。

准入：用户任务流在 V2 完整闭环；V1 页面只有在 V2 对应功能验收通过后才能隐藏或重定向。

### M6 — 退役 V1 重复实现
- [ ] 代码引用、路由、API、定时任务、Worker、数据库写入方全量盘点。
- [ ] V1 入口切只读/重定向，保留回滚窗口。
- [ ] 历史数据迁移/只读兼容视图和校验报告完成。
- [ ] 删除重复实现前执行完整测试、静态依赖扫描、数据库备份和回滚演练。
- [ ] 最后删除无调用方的 V1 规则/引擎/页面/API；行情数据、历史账本、复盘记录等有价值数据不删除。

准入：连续观察窗口内无 V1 写入；所有调用方切换；历史报告可查询；V2 运行和复盘验收通过；回滚演练成功。

## 5.1 每项迁移的标准交付物

每一个迁移任务都必须同时提交：
1. 来源代码和行为说明；
2. V2 目标节点/AST/API/表/页面映射；
3. 输入输出与数据时间语义；
4. 旧、新算法同输入对照测试；
5. 正常、边界、缺失、异常和未来数据测试；
6. 迁移前后报告/数据差异；
7. feature flag、切换步骤和回滚步骤；
8. 需求→页面→API→模块→表→测试→证据追溯更新。

## 6. 删除 V1 的硬性规则

下列条件缺一不可：
- V2 对应能力已达到 VERIFIED，而不是仅有代码或 UI。
- 所有生产/本地调用方、路由、定时任务和数据写入方已切换。
- V1/V2 同条件回归达到明确阈值；关键差异已解释并经业务确认。
- 历史数据已迁移或存在稳定只读兼容查询，行数/金额/时间范围/哈希抽样核验通过。
- V1 回退路径在约定观察窗口内可用。
- 本地和远程备份已确认；不执行破坏性数据库操作作为代码清理的一部分。

## 7. 首批实施任务顺序

### 7.0 已提交的第一批迁移基础（尚未运行验收）

- 新增 `backend/strategy_v2/domain/review.py`：定义不可变 ReviewReport、ReviewFinding、ReviewMetricDefinition、EvidenceReference。
- 明确区分 `as_of_decision`、`post_hoc`、`legacy_unverified` 三类证据；节点归因必须同时有 node_id/version/AST path 和 node_evaluation 证据，禁止旧报告伪造节点归因。
- 新增 `backend/strategy_v2/application/legacy_review_adapter.py`：只读适配 V1 build_review 输出，保留损失/应买未买/应卖未卖条目和指标公式参数；要求调用方显式提供 V2 run_id/snapshot_id 映射。
- 旧版应买未买、应卖未卖和亏损归因被标记为使用事后观察数据；适配器不重跑算法、不写数据库、不接在线决策。
- 新增 `tests/strategy_v2/test_review_contracts.py` 和 `tests/strategy_v2/test_legacy_review_adapter.py`。

- 新增 `docs/strategy-v2/08-v1-review-metric-spec.md`：固定三类 V1 复盘算法的源码口径、过滤顺序、观察窗口、排除条件、汇总公式和待核实点。
- 适配器现保留每条旧 finding 的 canonical JSON + SHA-256，并在报告 metadata 中保留完整旧报告 JSON、策略版本摘要、window、summary、params、notes，避免仅迁移截断后的展示条目。
- 对应测试增加原始条目完整性、完整报告 round-trip、参数类型和非法条目校验。

状态：代码、测试和静态口径文档已提交；**pytest 尚未实际运行**。最近 GitHub Actions run `49209035072` 的后端/前端 jobs 均 `runner_id=0` 且 `steps=[]`，不能作为通过或代码失败证据。仍需 Windows 本地执行测试。


1. 完成 V1 复盘模块逐函数审计，固定卖飞率、应买未买、应卖未卖、亏损归因的公式、输入字段、时间窗口和输出 schema。
2. 定义 V2 Review Evidence 数据契约：legacy finding、decision reference、node evaluation reference、post-hoc observation 分层。
3. 从 V1 复盘算法中提取纯计算适配层，先以只读 fixture 对照 V1 报告；此步不接线上运行，不迁移数据库写入。
4. 扩充 V2 节点，优先覆盖复盘可归因的 V1 规则；记录每个节点命中/未命中和 UNKNOWN 的证据。
5. 建立 V1/V2 同区间、同标的池、同成本、同成交规则的对照报告。
6. 复盘通过后再迁移 evolution 候选生成与版本回归。

当前第一项的重点是“把 V1 复盘变成可验证的迁移基准”，而不是立即重写整套复盘或删除旧模块。
