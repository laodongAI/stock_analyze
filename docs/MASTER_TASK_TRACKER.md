# stock_analyze 主线开发总任务跟踪表

> **唯一开发主线：** `main`  
> **跟踪文件：** `docs/MASTER_TASK_TRACKER.md`  
> **最近核对基线：** `bcd559339325ded210d6739b7a0528669821a28e`  
> **最近更新：** 2026-12-28
> **风险需求设计：** `docs/RISK_REQUIREMENTS_AND_DESIGN.md`（风险整改的详细需求、架构、API、数据契约、实施顺序和测试验收规格）。  
**原则：** 本文件是项目任务状态的单一跟踪入口。每次完成、阻塞、发现新问题或调整顺序，都必须同步更新状态、备注、证据和下一步；不能只在聊天中口头更新。

## 1. 状态定义

| 状态 | 含义 |
|---|---|
| 未开始 | 尚未进行实质工作 |
| 进行中 | 正在审计、设计、实现或测试 |
| 部分完成 | 已有部分代码/工具/测试，但未达到验收标准 |
| 待本地验收 | 远端代码审查无法证明；需在用户 Windows/本地数据库环境验证 |
| 阻塞 | 有明确前置条件或问题阻止继续 |
| 已完成 | 验收标准全部满足，且有可追溯证据 |
| 已废弃 | 取消原目标，保留历史证据，不计为通过 |
| 已合并 | 由指定任务承接，按承接任务验收 |
| 不适用 | 经审计确认不适用，并在备注中说明理由 |

**完成规则：** 文件存在、代码已提交或单测通过，不等于任务完成。必须满足该行验收标准，并记录提交 SHA、测试/审计证据和未解决问题。远端源码审查不能替代本地数据库和 Windows 回归。

## 2. 全局开发约束

1. 所有开发直接在 `main` 进行，不创建功能分支。
2. 策略库、行情库、历史档案及当前在线旧库独立；不得合并数据库或混淆不同模拟账本/实盘账本的会计语义。
3. 所有策略相关数据以数据库为准。任何策略数据变更必须通过可审计、可重复执行的数据文件导入流程，并提供导入脚本；禁止只手工改数据库或只改代码默认值。
4. 按 2026-12-19 用户指示优先执行 V1→V2 数据迁移及验证。其余 P0 门禁保留，不创建风控新表、不改交易账本结构。
5. 统一风控可以统一评估契约，但不能擅自统一/重写 Fusion Paper、Manual Paper、V1/V2 Paper 和实盘的账本会计语义。
6. 每项实现均需有定向测试；涉及并发、幂等、重启恢复和数据库的功能必须有相应回归证据。
7. 不能从远端 GitHub 检查推断本地 Windows、SQLite 或运行环境已通过验收。

## 3. 总任务表

### P0 — 现状审计与契约冻结（所有后续工作的前置门禁）

| ID | 任务 | 状态 | 验收标准 | 备注 / 当前证据 | 下一步 |
|---|---|---|---|---|---|
| P0-01 | 固定 main 基线、目录和模块依赖 | 部分完成 | 核对最新 main SHA；形成目录、模块依赖和迁移边界清单 | 本轮核对基线为 `fc9d711e52c993a1857930b398aedf67731bb816`；已核对执行服务、Worker、账本仓储与 V2 Paper Router；目录/模块依赖图仍未完成 | 补模块依赖图 |
| P0-02 | 策略来源与历史版本盘点 | 部分完成 | 覆盖 Fusion、Strategy Lab、Paper Presets、typed definitions/versions、组合、快照、回测和 Paper run 引用；逐条对账 | 61 条来源全部对账，详见第 15 节 | 增量清单并入 P2-01，执行资格见 P2-05 |
| P0-03 | 全部交易执行入口审计 | 进行中 | 形成入口→风险检查→订单→撮合→Fill→账本的完整调用图，覆盖 Manual/Fusion/V1/V2/Strategy Set/实盘；每个入口列明调用方、账户/账本、事务边界、幂等键、风险检查、Guard 检查、错误处理、恢复和可绕过路径 | 已进一步核对：Manual Paper 由 `manual_paper.py` → `ManualPaperMatchingService` → `ManualPaperLedgerRepository`，下单/撮合/成交事务独立；Fusion Paper 由 `FusionPaperWorkers` 扫描→EntryDecision 风控→enqueue→next-completed-Bar 撮合→gateway fill；V1 Run 的 `queue_confirmed_signals`/`process_pending_orders` 只连接独立模拟账本，模块明确无 broker integration；Strategy Set Live 由 `legacy_strategy_set_engine.Session` 回调 `_sink` 写 `rs_*`；实盘由 `TradeManager.place_order` → GUI broker → `verify_order` 读回，异常状态锁定标的并要求人工核实 | 见[调用矩阵](p0-evidence/README.md)，已确认 V2 回测写入与 Fusion 信号缺失。第 25 节新增统一账户敞口及券商证据读取核对，未覆盖所有交易入口。继续核对动态调用、SELL 故障及重启恢复 |
| P0-04 | Worker、自动执行、断线和恢复审计 | 进行中 | 每个 Worker 记录触发源、scope、heartbeat/lease、checkpoint、幂等键、异常分级、退避、停止超时、启动回滚、持久化副作用、恢复对账；形成完整故障矩阵 | 已核对 Market Sync 固定周期失败重试；Data Scope 指数退避并维护内存状态；EM 持仓同步失败后锚定页签重试一次；公告/CB Events 固定间隔重试；Terms/Selfopt/T+0/Alert/Trade monitor 各自循环；Fusion Paper 与 Strategy Set Live 捕获异常后继续循环；Strategy Set Evolution 每日自动复盘/候选/版本/晋升。`worker_supervisor.py` 管理线程启停，但无持久化执行安全状态机。启动回滚 tuple 和停止流程未对每个 stop hook 做异常隔离，单个 stop hook 抛异常可能中断后续清理。`tests/test_background_lifecycle.py` 仅覆盖部分线程幂等启停/重启，未见全量启动失败/线程异常/账本恢复故障矩阵 | 核对线程启动失败回滚、异常继续/重试、停止超时及恢复后账本对账；补真实 Runner 故障测试 |
| P0-05 | 两套数据库与账本审计 | 部分完成 | 两库分别形成 schema、表/索引、写入方、事务、锁、备份和历史数据报告；账本语义逐项明确 | 第 14 至 16 节。双库备份、行情增量、RS 已平仓账实核验通过 | 继续核对其他账本、写入方、锁及重启恢复 |
| P0-06 | 冻结领域/接口契约 | 未开始 | 冻结 Provider/DataQuality/FeatureSpec/时间对齐/AccountRef/OrderIntent/RiskAssessment/Evidence/ExecutionGuard/RuleVersion/Fill identity 契约；明确决策枚举、时区、事务、幂等和错误码 | 依赖 P0-03 至 P0-05 的完整结果 | P0 审计完成后统一评审并冻结 |

### P1 — 数据源、特征和历史回放底座

| ID | 任务 | 状态 | 验收标准 | 备注 / 当前证据 | 下一步 |
|---|---|---|---|---|---|
| P1-01 | EastMoney Provider 能力审计与统一契约 | 未开始 | 明确各资产/周期/复权/实时性/分页/限流/失败语义和能力声明；有契约测试 | 依赖 P0 契约冻结 | 审计 Provider 实现与真实调用 |
| P1-02 | 收敛 stock_analysis.data | 部分完成 | 行情读取统一经过 Provider/应用服务；消除重复实现和隐式降级 | 已移除 8 个未引用的私有日线函数，保留实际注入的数据源与公共入口 | 依赖 P1-01 |
| P1-03 | 收敛 stock_analysis.store | 未开始 | Repository/UoW/事务边界清晰；兼容层不再承担业务逻辑 | 两套数据库仍独立 | 依赖 P0-05 |
| P1-04 | 跨资产时间对齐 | 未开始 | 转债、正股、指数共享可验证 as_of；处理时区、Bar 完成状态、停牌和未来数据 | 需要统一 DataQuality 和 FeatureSpec | 依赖 P1-01/P1-05 |
| P1-05 | FeatureSpec 与节点特征定义 | 部分完成 | 特征有类型、周期、预热长度、来源、缺失语义、版本和计算契约；KDJ 等预热口径一致 | 已有节点契约/FeatureSpec 修复工作方向；需核验全部节点类别和特征定义 | 完成工厂、契约测试和节点覆盖审计 |
| P1-06 | 历史数据完整性与确定性回放 | 部分完成 | 数据缺口/来源/修订可追踪；同一数据快照和策略版本可重复回放 | M-02 已定位行情缺口，M-03 已覆盖部分撮合回归，仍需跨资产同一 as_of | 依赖 P1-01 至 P1-05 |

### P2 — 策略迁移与逐版本启用资格

| ID | 任务 | 状态 | 验收标准 | 备注 / 当前证据 | 下一步 |
|---|---|---|---|---|---|
| P2-01 | V1 全量策略与历史版本清单 | 部分完成 | 所有来源、每个历史版本均有唯一 ID、摘要、引用关系和迁移分类；无未知遗漏 | 6 类来源共 61 条，50 条禁用导入、11 条别名，0 条遗漏 | 持续核验历史版本及来源变动 |
| P2-02 | V1→V2 原生库文件导入工作流 | 部分完成 | 数据文件驱动；dry-run、幂等、冲突检测、哈希校验、前后快照、导入回执齐全 | 61 条来源完成导入，重跑 1,263 条映射一致，详见第 15 节 | 验证并发写入下的切换与回滚 |
| P2-03 | 组合/快照/回测/Paper 历史引用迁移 | 部分完成 | 旧 ID 与新 ID 可双向追溯；引用数量和内容核对一致 | 1,202 条历史记录，2,270 条链接记录、562 条关系边，孤立项为 0 | RS 已平仓核验见 M-03，继续检查其他账本及新增引用 |
| P2-04 | 所有版本同输入逐笔双跑 | 已废弃 | 取消全量跨引擎相等目标 | 成交价、费率及证据要求不同，详见第 20、21 节。旧工具保留 | 仅拟启用的迁移版本按 P2-05 验证，V2 自身回归归 M-03 |
| P2-05 | 迁移策略启用门禁 | 部分完成 | 迁移版本必须精确绑定、通过既有 parity、数据和风险门禁，未证明或不支持时禁止执行 | 保留 combo_parity、运行时阻断和差异证据 | 有启用需求再做对应版本验证，继续核实全入口阻断 |

### P3 — 统一执行上下文、订单和成交生命周期

| ID | 任务 | 状态 | 验收标准 | 备注 / 当前证据 | 下一步 |
|---|---|---|---|---|---|
| P3-01 | 不可变策略执行上下文 | 部分完成 | 组合版本、选债/买入/卖出/风控版本、选债快照和市场快照完整绑定 | V2 有运行上下文相关实现；需核对 V1/Fusion/手动路径 | 完成跨引擎引用核对 |
| P3-02 | 统一信号/订单生命周期契约 | 部分完成 | 明确 next executable bar、订单状态、部分成交、撤单、过期、重复信号和幂等键 | 第 22 至 24 节验证双适配器部分成交、重启、跳空过期、费用、FIFO 和同券在途拦截 | 继续撤单、乱序及并发验证 |
| P3-03 | Fill 与外部券商委托映射 | 部分完成 | 外部 order/trade ID 与内部订单、Fill、策略 run、FIFO allocation 唯一映射；可对账 | 已有部分外部委托映射与人工核实流程；完整覆盖未证明 | 盘点遗漏路径并补唯一性约束/测试 |
| P3-04 | 并发、乱序和恢复 | 部分完成 | 覆盖重复/乱序成交、部分成交、断线、重启、锁冲突和恢复对账 | 第 24、25 节覆盖拆单、V2 跨运行并发、部分成交、预留释放和重启。跨链路乱序与恢复仍待验证 | 建立跨账本故障矩阵和测试 |

### P4 — 统一风控服务与风险师能力

| ID | 任务 | 状态 | 验收标准 | 备注 / 当前证据 | 下一步 |
|---|---|---|---|---|---|
| P4-01 | 冻结风险决策与证据模型 | 部分完成 | 按详细设计冻结 AccountRef、OrderIntent、RiskAssessment、Evidence/DataQuality、rule_results、report_hash、freshness；支持 ALLOW/WARN/CONFIRM/BLOCK/SUSPEND/DATA_UNAVAILABLE；区分单笔阻断与 Guard 暂停；风险降低操作有独立通道 | 第 26 节只读评估已返回账户引用、判断、时间与逐条依据，未冻结 | 依赖 P0-06，补齐哈希、有效期和可重放快照 |
| P4-02 | 风控规则版本与导入 | 未开始 | 规则按 global/account/combo/instrument 作用域版本化且不可变；定义覆盖优先级、有效期、审批、生效/退役；JSON Schema + 文件 SHA256 + dry-run/import/verify/receipt；冲突拒绝、重复幂等；DB 为运行时权威 | 遵守策略数据 DB-authoritative 约束 | 依赖 P4-01 |
| P4-03 | 账户/持仓/订单风险评估 | 部分完成 | 纯只读 RiskApplicationService；默认单笔风险预算≤下单前净清算权益 2%，按保护退出价+费用/滑点计算数量；计入持仓/在途订单/冻结资金/并发预留；覆盖敞口/集中度/资金/流动性/行情质量/停牌/强赎/回售/到期；缺证据显式 DATA_UNAVAILABLE | 第 24 至 26 节统一敞口、预留和手动试算，风控师接入券商快照、手动模拟及 V2 模拟，尚无实盘准入 | P0 契约冻结后继续统一账户风险、时点估值、流动性与事件风险 |
| P4-04 | 风控接入全部交易入口 | 未开始 | Manual/Fusion/V1 Run/Strategy Set Live/V2 Paper/实盘所有 create/submit/match/fill/cancel/resolve 入口接入 assessment + admission token + reservation；逐入口测试 BUY/SELL/CANCEL/partial fill/concurrency/failure/restart；风险降低通道可用；任何漏接入口均不通过 | 当前存在多条独立执行链路；禁止仅接入一个入口即宣称完成 | 按 P0-03 调用图逐条接入 |
| P4-05 | Execution Guard 状态机 | 未开始 | 按 scope 持久化 OBSERVE_ONLY/READY/RUNNING/DEGRADED/SUSPENDED/RECOVERING；CAS/version 并发迁移；worker lease/heartbeat/checkpoint；重启先 RECOVERING，完成 orders/fills/reservations/outbox/data reconciliation 和审批才 READY；SUSPENDED 不得自动恢复 | Worker Supervisor 不是该状态机 | 设计状态迁移和恢复对账 |
| P4-06 | 可转债事件风险闭环 | 部分完成 | 强赎/赎回/回售/到期/停复牌/评级事件有原始来源、发布时间、生效时间、last verified/as_of、状态、可信度、冲突和过期处理；价格触发提示不得等同正式公告；事件进入持仓风险、订单评估和 Guard | 第 26 节持仓可查看事件采集线索及最后交易日与赎回日冲突，缺可信公告和执行闭环 | 核验事件→特征→账户风险→订单决策链 |
| P4-07 | T+0 Fill 配对与成本优化 | 未开始 | 仅基于真实 Fill；支持部分成交、一对多/多对一、乱序/重复/撤单/跨日/恢复；保留 broker 原始成本、账本成本、策略基准成本，T+0 adjusted cost 仅为独立派生值；allocation 可审计重建 | 现有 T+0 信号监控不等于 Fill 配对账本 | P0 账本审计后设计新服务 |
| P4-08 | 风控复盘/反事实评估 | 未开始 | 拦截案例区分避免亏损/错失盈利/不可判定；按可成交价格、成交概率/数量、滑点、费用、退出规则、期限、基准和置信度做情景区间；不能简单用未来收盘价声称风控有效 | 未实现 | 依赖 P4-03/P4-04 |
| P4-09 | 风控审计与证据追溯 | 未开始 | 每次评估、确认、override、Guard transition、订单 admission、成交和恢复均追溯规则版本/哈希、输入快照/数据质量、缺失证据、操作者、理由、时间和最终动作；assessment 可重放 | 未实现统一证据链 | 随 P4-01/P4-05 设计 |
| P4-10 | 风控师支撑阻力与应对策略 | 部分完成 | 在已有峰谷基础上分级分析股票、转债和关联正股，给出价区依据、确认及失效条件，试算核对限价和止损 | 第 26–29 节完成价区评级、分钟推演、三指数与行业对照、正股折算和四级降级。五档已接入，日线历史模拟净亏损，分钟规则未验证收益 | 补齐同源量能、20 日真实溢价、行业扩散度及可信交易状态，独立样本回放后再评估准入 |

### P5 — 前端工作台与交互体验

| ID | 任务 | 状态 | 验收标准 | 备注 / 当前证据 | 下一步 |
|---|---|---|---|---|---|
| P5-01 | 六个风控工作区 | 部分完成 | 风控总览/持仓健康/T+0 降本/规则管理/交易复盘/风险复盘；展示 Guard scope/status、风险证据、缺失项、规则版本、确认/override/恢复条件；全部由真实 API 驱动 | 第 26–29 节已接入总览、持仓巡检、候选池、分钟监控、日线复盘、时效与核验抽屉、分层阈值版本管理。阻断时只读预览 | 继续接入券商全量在途及冻结、保护回执、公告覆盖复核、T+0、交易与风险复盘及统一 Guard |
| P5-02 | 策略工作台职责收敛 | 部分完成 | 选债/买入/卖出/风控四类版本在唯一策略组合中心配置和绑定 | 第 23 节工作台显示买入上限、限制因素和委托限价拒绝原因 | 完成页面/API 对照表 |
| P5-03 | 交易工作台统一 | 未开始 | 模拟/实盘账户、委托、成交、持仓和风险提示职责清楚；不重复入口 | 依赖 P3/P4 | 形成交互和状态设计 |
| P5-04 | K 线性能和历史游标加载 | 部分完成 | 首屏有限窗口、尾部增量、历史游标分页；转债/正股/指数各周期均覆盖 | 用户反馈拖动/缩放/指标计算仍慢 | 建立性能基准并逐项优化 |
| P5-05 | K 线回放与信号/成交标记 | 部分完成 | 所有相关工作台共享回放；信号与实际成交分离标记；支持拖动缩放与键盘操作 | 已有部分图表能力；完整回归未完成 | 核对各页面复用情况 |
| P5-06 | API/页面已知问题修复 | 未开始 | sub_chart、bond_sr、behavior research、strategy run 等已知问题有复现和回归测试 | 历史上有 404/500 和性能问题报告；当前状态待复核 | 逐接口复现和建立测试 |
| P5-07 | 策略迁移核对 | 未开始 | 在资产管理按旧 ID 反查新版本、原始定义、别名和阻断原因，草稿不可一键执行 | 61 条来源与 96 个资产口径不同，仅展示已有差异证据 | 先做来源反查与状态筛选 |
| P5-08 | 回测阻断诊断 | 部分完成 | 同一任务保留运行 ID、冻结版本、数据截止时间、阻断规则、缺失字段与修复入口；刷新后可继续查询 | 已显示实际行情来源、交易状态预检、撮合结果和跳过原因 | 补刷新恢复、版本资格和修复入口 |
| P5-09 | 股票与转债联动核验 | 未开始 | 选债和详情按同一时点展示正股、转债、转股价生效日、溢价率、强赎公告及各自更新时间；缺失、停牌、过期明确标记，禁止跨日静默补值 | 两类资产覆盖不同，行情快照不是实时流 | 覆盖改价日、公告后、停牌及缺失分钟线用例 |
| P5-10 | 从信号到成交的可追溯交互 | 未开始 | PaperLiveView 按订单展开信号、风控决定、部分成交、剩余数量、费用和撤单；信号缺失单列异常且可追踪 | 已复现委托存在但信号丢失，撮合汇总不能说明单笔状态 | 关联 FP-MAP-02，测试部分成交后撤单和重启 |
| P5-11 | 下单确认与异常核实 | 未开始 |
| P5-12 | CB5M Shadow 只读观测面板 | 待本地验收 | 两池独立展示 Gate、事件证据、MFE/MAE、假突破、UNKNOWN/PARTIAL/LEGACY 降级；410 明确提示；T+0 卖出和15m买入卡只读置灰；不接真实下单 | 2026-12-28 新增独立页面与 API 客户端，待本机 build/API 联调 | 核对两池样本不混算、无 exchange_ts 不绿灯、真实 API 返回及窄屏布局 | TradeView 确认页固定展示模拟或实盘、账户、单位、报价时间、预计费用和成交后敞口；结果未知进入核实，禁重复提交 | 现有估算及客户端状态分布在不同区域 | 模拟断线、重复点击及部分成交，禁止真实下单测试 |

### P6 — 全量验收与交付

| ID | 任务 | 状态 | 验收标准 | 备注 / 当前证据 | 下一步 |
|---|---|---|---|---|---|
| P6-01 | 后端定向与全量测试 | 部分完成 | 新增测试、全量 pytest、并发/恢复测试通过；记录完整日志 | 此前 main `08dd9047...` 对应 CI run `50443412618` 的 backend/frontend jobs、Windows run `50443412612` 的 backend job、runner probe `50443412601` 的 Ubuntu/Windows jobs 均 `runner_id=0`、`runner_name` 为空、`steps=[]`，属于 Runner 未分配，不能视为 pytest/build 失败或通过；本地定向结果见第 25 节 | 继续本地全量测试，另核对远端 Runner |
| P6-02 | 前端类型检查与构建 | 部分完成 | TypeScript 检查、构建、关键页面冒烟通过 | 第 23 节本机类型检查、隔离构建及工作台模拟响应浏览器冒烟通过 | 补登录态真实接口、其他关键页面和远端验证 |
| P6-03 | 两套数据库本地验收 | 部分完成 | 备份、schema、迁移、行数、账本平衡、引用完整性和恢复验证通过 | 第 24、25 节已核对本机分钟表、归档独立回放、行情及券商读取切换回退、服务恢复 | 待完成在线切换、增量追平和故障恢复验证 |
| P6-04 | Windows 运行回归 | 待本地验收 | FastAPI/Worker/Redis/前端在 Windows 环境启动；核心流程无异常 | 远端源码检查不能替代 | 按最终验收清单执行 |
| P6-05 | 最终验收报告 | 未开始 | 记录任务状态、提交 SHA、测试日志、迁移回执、差异报告和遗留风险 | 依赖全部阶段结果 | 汇总交付 |

## 4. 风险整改需求分解（与详细设计逐条对应）

详细设计见 `docs/RISK_REQUIREMENTS_AND_DESIGN.md`。以下子任务必须分别验收，不能只完成父任务标题：

| 需求 ID | 关联风险 | 必须交付的设计/实现结果 | 依赖 | 验收证据 |
|---|---|---|---|---|
| RQ-01 原子账本 transition | R-01 | Strategy Set Live 由多 sink 改为单事务 transition command 或 transactional outbox；先持久化成功再 apply Session 内存状态；写入失败隔离 Session/Guard | P0-03/P0-05 | 每个写入点故障注入、事务回滚、重放幂等、响应丢失、重启账本重建一致 |
| RQ-02 统一订单风险评估 | R-02 | 统一 RiskAssessment 和规则聚合；明确 2% 风险预算的 equity/stop/fee/slippage 口径；计入持仓、在途单、冻结资金和并发预留 | P0-06 | golden vectors、1.99/2/2.01% 边界、并发额度预留、缺数据 fail-closed |
| RQ-03 全执行入口 admission | R-02/R-09 | Manual/Fusion/V1/Strategy Set/V2/实盘每个订单入口接 admission token；所有写路径逐项映射，不得只在 UI 或一个 Router 检查 | P0-03/RQ-02 | 入口覆盖矩阵、BUY/SELL/CANCEL/partial fill/绕过路径测试 |
| RQ-04 策略迁移 parity gate | R-03 | 迁移完整性对全部来源验收，行为对照仅针对申请启用的迁移版本，未证明禁止执行 | P2-01..03、P2-05 | 清单、导入回执、版本级差异报告和阻断测试 |
| RQ-05 持久化 Execution Guard | R-04/R-06 | scope 状态机、迁移审计、CAS、审批、worker lease/heartbeat/checkpoint；重启 RECOVERING+对账，不允许自动恢复 | P0-04/P0-06 | 全状态迁移测试、并发迁移、重启/断线/账本差异恢复测试 |
| RQ-06 Worker 故障安全 | R-06 | Worker 异常分级、指数退避、停止超时、启动回滚；stop hook 单点失败不阻断其他清理；交易 worker 异常后先隔离再对账 | P0-04/RQ-05 | 启动失败矩阵、stop hook 故障矩阵、线程死亡/lease 丢失/DB locked 故障测试 |
| RQ-07 CI Runner 证据恢复 | R-07 | 修复 hosted runner 分配或建立可验证 self-hosted runner；确保 backend/frontend/Windows jobs 真正执行 steps，不得把 runner 未分配当代码失败/通过 | P6-01/P6-02 | job runner_id 非 0、steps 非空、pytest/typecheck/build 日志和 exit code |
| RQ-08 数据库路径单一配置 | R-08 | 统一 DatabaseTarget/path resolver；V1 Store 与 V2 Composition Root 不得静默指向不同 V1 market DB；启动时做规范路径检查 | P0-05/P0-06/P1-03 | 环境变量矩阵测试、启动冲突拒绝、两库路径/备份报告 |
| RQ-09 V2 Paper 执行闭环 | R-09 | 先全仓调用图；若 repository 写操作未接线，补 Application Service/API/Worker/UI；外部成交证据先匹配后应用，绝不直接当 Fill | P0-03/P3-02..04 | 调用图、订单生命周期集成测试、外部 ID 唯一匹配/乱序/重复/部分成交测试 |
| RQ-10 可转债事件可信度 | R-02 | 公告来源/发布时间/生效时间/置信度/冲突/过期完整进入风险评估；区分触发价接近和正式强赎公告 | P4-06 | 事件生命周期 golden cases、缺失/冲突/过期拒绝新增风险测试 |
| RQ-11 T+0 派生配对账本 | R-02 | 基于 Fill 做配对分配，原始成本不变，adjusted cost 独立计算，可恢复/重建 | P0-05/P4-07 | 部分成交、一对多、多对一、乱序、重复和恢复测试 |
| RQ-12 风险反事实复盘 | R-02 | 评估拦截后的避免亏损/错失盈利/不可判定，计入成交可行性和成本/置信度 | P4-03/P4-04 | 历史案例回放、情景边界和置信度验证 |
| RQ-13 风控中心 UI | R-02/R-04 | 六工作区真实 API；显示证据、Guard 状态、确认/override/恢复条件，风险降低动作单独呈现 | P4 API 完成 | 页面 API contract tests、权限测试、关键流程冒烟 |

## 5. 当前优先执行队列

当前顺序以本节和第 21 节为准。第 8 至 20 节保留当时的验证记录及当时的下一步。

1. M-02 补齐交易状态、涨跌停和分钟线证据，核对关联板块与行情冲突，验证在线追平、切换和回退。
2. M-03 继续 V2 同版本回测与模拟验证，P5-08 复用诊断结果。P2-01 至 P2-03 保留增量清单与账本对账，P2-05 保留迁移版本启用门禁。
3. M-04 依赖写入方、券商证据、回滚与重启验证。等待切换期间推进 P0-03 至 P0-06，不等待旧策略逐个通过启用审批。
4. 接续 P1、P3、P4、P5 和 P6，分别按数据、执行、风险、交互和交付标准验收。

## 6. 重点风险与备注

| 风险 ID | 风险描述 | 状态 | 备注 / 处理要求 |
|---|---|---|---|
| R-01 | Strategy Set Live 的 `_sink()` 对部分账本写入异常仅记录日志，可能造成内存 Session 与持久化账本不一致 | 已确认代码路径，高优先级 | `legacy_strategy_set_engine.Session._apply_fill` 先更新内存 position/cash/order/fills，再依次调用 position、fill、order、account 等 sink；`RuleSetLiveEngine._sink` 捕获异常后仅 log。多个独立写入不是一个原子 Fill bundle；需设计原子仓储命令、失败后隔离 Session/禁止继续交易，并做每个写入点故障注入和重启对账。源码：`backend/application/services/legacy_strategy_set_engine.py`、`backend/application/services/strategy_set_live_engine.py`。 |
| R-02 | 多套执行链路存在不同风险检查，可能有入口绕过统一风控 | 已确认，待全入口门禁设计 | Manual Paper 有 2% 买入风险预算；Fusion Paper 有独立 EntryDecision/preflight；V1 Run 有单笔/敞口/回撤/行情/事件门禁；Strategy Set Session 有内部风控；实盘 `TradeManager.place_order` 检查未核实委托、交易时段、行情新鲜度、生命周期和可转债数量，但源码路径未见统一账户权益/单笔 2% 风险预算评估；Strategy Set Live 仅在会话内部决策。需要统一只读风险评估契约并逐入口接入，不能假设已有风险检查等价。 |
| R-03 | V1→V2 策略迁移的完整性和行为等价性尚未证明 | 已发现 | parity 未证明/不同/不支持的策略不得开放执行 |
| R-04 | Worker 管理与执行安全状态机不是同一能力 | 已发现 | 需要持久化状态、重启恢复和对账门禁 |
| R-05 | 本地两套 SQLite 数据库未由本轮远端检查核验 | 待本地验收 | 不得假设 schema、历史数据或账本平衡正常 |
| R-06 | Worker 异常处理策略不一致，线程可能在持久化失败后继续执行，且缺少统一恢复门禁 | 已发现，待故障验证 | Market Sync/Data Scope/EM Sync/公告/CB Events/Terms/Selfopt/T+0/Alert/Trade monitor/Fusion Paper/Strategy Set Live/Evolution 的 retry/skip 行为不同；Fusion 与 Strategy Set 可能在持久化失败后继续循环。`start_background_services` rollback tuple 和 `stop_background_services` 顺序调用未对每个 stop hook 做异常隔离，单个 hook 抛异常可能中断后续清理。需统一定义 degraded/suspended、重启对账与人工恢复条件，并补启动失败/停止失败/线程异常故障注入。 |
| R-07 | GitHub Actions hosted Runner 未分配，CI job 在步骤执行前失败 | 已确认，阻塞 CI 证据 | 基线 `8d056ed6bfd9b2cef71b3aca01db7abfc3cae987` 的 CI backend/frontend jobs 和 runner-probe Ubuntu/Windows jobs 均 `runner_id=0`、`runner_name` 为空、`steps=[]`；后续提交 `b989f48c628bf974e905d61fba2089e12fe824db` 的 CI/Windows jobs 仍同样失败。不是代码测试失败，也不是测试通过。需恢复 Actions Runner 分配后重跑。 |
| R-08 | V1 行情数据库路径配置存在双入口 | 已发现，待本地配置核对 | `stock_analysis.store.DB_PATH` 固定为 `data_cache/store.db`；`app.strategy_v2_composition.market_database_path()` 读取 `V1_MARKET_DB_PATH`，默认也是 `data_cache/store.db`。若环境变量被设置为不同文件，V1 与 V2 会读取不同的行情库。审计时必须核对环境变量与真实文件路径。 |
| R-09 | V2 Paper 仓储操作与 API/应用层执行链未闭环 | 已发现，待调用方核实 | `SQLitePaperAccountRepository` 有 `submit_order`/`record_fill`/`cancel_order`；当前 V2 router 暴露账户创建/查询/对账、外部委托映射和外部成交证据导入；`ExternalBrokerEvidenceIngestionService` 仅持久化外部成交候选，不将其写成 V2 内部 Fill。Composition Root 注入 Paper repo 的服务主要用于时间线/证据/复盘查询。需确认仓储写操作是否存在其他调用方，不能把 repo 方法存在视为 V2 Paper 执行已接通。 |

## 7. 每次更新任务表的规则

每次继续开发或审计后，必须更新本文件：

- 状态发生变化：更新状态。
- 有新证据：写明文件路径、测试名称、日志/报告或提交 SHA。
- 发现新问题：新增风险 ID，并关联任务 ID。
- 被阻塞：写明阻塞原因、解除条件和责任边界。
- 完成任务：必须写明验收证据，不能只写“已完成”。
- 每次提交：更新“最近核对基线”和“最近更新”。
- 若本地无法执行：标记“待本地验收”，不得伪装成通过。

**本轮审计证据（远端源码静态核对，尚未运行测试）：**
- `backend/application/services/legacy_strategy_set_engine.py`：Session 成交先改内存状态，再分步 sink position/fill/order/account；`_emit` 也先 append 内存 events 再 sink。
- `backend/application/services/strategy_set_live_engine.py`：`_sink` 捕获写库异常并只记录日志；loop 捕获 tick 异常后继续。
- `backend/application/services/fusion_paper_workers.py`：开仓前置检查 fail-closed；EntryDecision 风控后创建幂等委托；撮合只使用信号之后的完成 Bar；退出监控独立运行；单标的异常捕获后继续其他标的。
- `backend/application/services/fusion_paper_runtime.py`：同一 runtime loop 调用 Fusion 与 Manual Paper matcher，异常记录后进入下一轮。
- `backend/application/services/manual_paper_matching.py` + `backend/infrastructure/repositories/manual_paper_ledger.py`：撮合服务计算 Fill，仓储在 SQLite `BEGIN IMMEDIATE` 下原子更新订单/资金/持仓/Fill；止损触发游标与成交事务有恢复考虑。
- `backend/stock_analysis/strategy_run_execution.py`：V1 Run 只使用独立模拟账本；有恢复前只读账本审计、`BEGIN IMMEDIATE` 买入预检、next-bar 撮合和成交原子写入；模块声明无 broker integration。
- `backend/stock_analysis/trading.py`：实盘 GUI 提交前检查未核实委托/行情/生命周期；提交后通过券商读回验证；异常可能发生在点击后时记为状态不确定并锁定标的；止损监控只提醒。
- `backend/api/v1/routers/trade.py`：`/api/trade/order`、`/api/trade/orders/{order_id}/resolve`、`/api/trade/stoploss` 等实盘入口。
- `backend/api/v1/routers/manual_paper.py`：Manual Paper create/cancel/match/stop-event-ack 入口。
- `backend/api/v1/routers/strategy_sets.py`：V1 Run create/prepare/start/stop/signals/queue/process/cancel；Strategy Set engine start/stop 与 paper version activation。
- `backend/api/v1/routers/strategy_v2.py`：V2 backtest/paper accounts、external order mappings/deals sync/reconciliation 与 V1 migration endpoints。
- `backend/api/v1/routers/paper_methods.py`：Fusion Paper 方法配置/账户查询；自动扫描与撮合由后台 Worker 驱动。
- `tests/test_strategy_set_live.py`：现有覆盖正常启动/决策/成交/重启恢复/在途委托恢复，但未见 `_sink` 持久化异常故障注入测试；`tests/test_strategy_set_live_application.py` 仅覆盖 composition ports/calendar。
- `tests/test_strategy_run_execution.py`：源码包含 Fill 事务失败回滚、子进程在成交事务提交前崩溃恢复、部分成交后撤单/过期等用例；`tests/test_manual_paper_sqlite_concurrency.py` 包含并发卖出/止损与 Worker 重启后 outbox 恢复用例。此处仅审阅测试源码，未执行。
- `tests/test_fusion_paper_runtime.py` 目前主要覆盖 runtime orchestration/status；需继续核对 worker 的异常、并发和 ledger 失败用例。
- `backend/app/worker_supervisor.py` + `backend/stock_analysis/ops.py`：监督线程启动/停止与 Redis/Mongo 自动拉起，不是交易执行持久化状态机。
- `backend/app/lifespan.py`：ASGI lifespan 获取 Worker 所有权，finally 中停止本轮启动的服务；PostgreSQL pool 另行打开/关闭。
- `tests/test_background_lifecycle.py`：覆盖 terms/selfopt/T+0/alert/trade/CB events/ops supervisor 的重复启动、停止、重启；未覆盖全量 Worker 启动中途失败的回滚矩阵。
- `backend/infrastructure/persistence/sqlite/schema_audit.py`：已有只读 SQLite schema/index/FK/fingerprint/可选全表行数快照和在线备份工具；`docs/LOCAL_DB_AUDIT_RUNBOOK.md` 提供双库 PowerShell 操作命令，但本轮未连接用户本机数据库。

**证据边界：** 以上为 `main` 源码和测试定义静态审计，不代表测试已执行，也不能证明本地 SQLite 账本、真实券商或 Windows Runner 的行为。工作流已确认配置并触发；CI/Windows jobs 多次在分配 Runner 前失败（`runner_id=0`、无 steps），因此 CI 结果不能评价代码。另发现 V1 数据库存在 `V1_MARKET_DB_PATH` 与固定 `store.DB_PATH` 双入口，需本机环境核对。

**任务状态以本文件为准；聊天中的进度说明必须与本文件一致。**


## 8. 2026-12-19 追加审计：Strategy Set Live / V2 Paper / Worker 生命周期

本节是对第 7 节远端静态证据的增量补充，核对基线为本节对应提交。只记录源码可直接证明的事实；未运行测试，不代表运行时验收。

### 8.1 Strategy Set Live：确认内存先变更、账本分步写入

核对文件：
- `backend/application/services/strategy_set_live_engine.py`
- `backend/application/services/legacy_strategy_set_engine.py`

已确认的执行顺序：
1. `Session._apply_fill()` 在内存中创建/修改 Position、数量、成本、费用、现金、订单累计成交量，并将 Fill append 到 `self.fills`、更新计数。
2. 随后分别调用 `_persist("position")`、`_persist("fill")`、`_persist_order()`、`_persist("account")`；平仓还会另外写 trade 与 closed position。
3. `_finish_order()` 在内存先改订单状态并从 pending 移除，再写订单。
4. `_close_position()` 先 append trade，再写 trade，随后更新 exit_slot、从 positions 删除，再写 closed position。
5. 上层 `RuleSetLiveEngine._sink()` 对各写入分支捕获异常，仅记录日志，不向 Session 传播；因此 Session 不知道某个 sink 是否失败，可能继续下一轮。

结论：RQ-01 不只是“给现有 sink 加 try/except 或重试”。必须将一次成交/订单状态转换建模为不可变 TransitionProposal，由单一 repository transaction 写入所有相关账本行及 outbox/idempotency receipt；只有 commit 成功后才 apply 内存状态。任何写入/commit 失败时，Session 不得继续执行该 transition，且对应 strategy scope 至少 DEGRADED，出现账本状态不确定时 SUSPENDED。由于 `rs_*` 表结构、约束和现有写入方必须结合 P0-05 本地 DB 审计后才能确定，本阶段禁止直接改 DDL 或迁移账本。

必须新增故障测试：position 写失败、fill 写失败、order 写失败、account 写失败、trade/closed-position 写失败、commit 失败、commit 成功但响应丢失、重复重放、进程在 commit 前/后崩溃、重启重建内存与账本逐字段一致。已有 `tests/test_strategy_set_live.py` 正常恢复测试不能替代上述故障矩阵。

### 8.2 V2 Paper：当前 Router 未提供原生 submit/fill/cancel 写入 API

核对文件：
- `backend/strategy_v2/infrastructure/paper_account_repository.py`
- `backend/api/v1/routers/strategy_v2.py`
- `backend/strategy_v2/application/external_broker_ingestion.py`
- `backend/app/strategy_v2_composition.py`

源码核对结果：
- Repository 定义 `submit_order()`、`record_fill()`、`cancel_order()`，这些是写入能力，不等于已接入执行链。
- 当前 `strategy_v2.py` 的 Paper 路由可见账户创建/查询/对账、外部委托映射、外部成交证据导入/同步和 run reconciliation；没有调用上述三个原生订单写方法的 API 路由。
- `ExternalBrokerEvidenceIngestionService.ingest_deals()/sync_from_ocr()` 调用 `evidence.persist_candidates()`，只持久化外部成交候选证据；不会调用 `paper_account_repository.record_fill()`，也不会将候选直接转为内部 Fill。
- Composition Root 将 Paper repository 注入 timeline/review/reconciliation 等查询或重建服务；仅有依赖注入不证明原生订单执行已接通。

结论：P0-03 的 V2 Paper 写路径核对可收敛为“当前 Router 未暴露原生 submit/fill/cancel，现有外部成交导入是 evidence-only”。仍需完成全仓调用方核对（包括测试、非 Router service、脚本和潜在 Worker），然后将 RQ-09 明确为缺失的 Application execution use case，而非直接把 Repository 方法暴露给 API。未来执行服务必须负责策略上下文校验、风险 assessment/admission、账户/订单锁、幂等、预留资金、状态机、事务和事件；外部成交需经过唯一映射及人工/自动准入审核，再按真实成交拆分写 Fill。不能直接把 OCR/券商候选当内部成交。

### 8.3 Worker Supervisor：启动回滚与停止链路仍有单点中断风险

核对文件：`backend/app/worker_supervisor.py`

已确认：
- `start_background_services()` 的异常回滚将多个 `stop_*()` 调用直接放入 tuple。Python 会在构造 tuple 时按顺序立即执行；任一 stop hook 抛异常，后续元素不会执行，且原始启动异常可能被回滚异常遮蔽。
- `stop_background_services()` 也是直接顺序调用 stop hooks，没有逐 hook try/except 隔离；某一 stop hook 抛异常时，后续 Worker、WAL checkpoint 和最终状态汇总都可能无法执行。
- 正常返回 False/timeout 的停止结果有汇总，但“stop hook 抛异常”与“线程未在 timeout 内结束”是不同故障，当前处理不等价。
- `_services_started` 的最终值依赖所有停止结果；需要验证部分启动失败、回滚不完整后是否仍可安全重入，以及新 lifespan 是否会误认为服务已启动。

RQ-06 必须实现独立 `_safe_stop(name, hook, timeout)` 包装：捕获每个 hook 的异常、记录完整异常类型/堆栈/耗时/返回值；无论前一个 hook 成败，都继续执行其余 hook；返回结构区分 stopped、timeout、raised、unknown。启动失败时保留原始 startup exception，并把 rollback failures 附加为结构化信息；回滚未完全成功时保持 ownership/health 状态为 degraded，禁止误报 all_stopped。测试要覆盖每个 stop hook 单独抛错、多个 hook 连续抛错、join timeout、重复 start/stop、部分启动失败、checkpoint 线程未退出。

### 8.4 本轮状态变化

- P0-03：仍为“进行中”。已进一步确认 Strategy Set Live 原子性缺陷和 V2 Paper 原生写入口缺失；尚未形成所有路由/服务/仓储/Worker 的全仓完整调用图。
- P0-04：仍为“进行中”。Supervisor 启动回滚/停止流程单点异常中断已由源码直接确认；尚未核对每个 Worker 的 heartbeat/lease/checkpoint/重试与业务副作用。
- RQ-01、RQ-06：需求更具体，但仍未实现。
- RQ-09：进一步确认 V2 Router 当前没有原生 submit/fill/cancel 路由，外部成交 ingestion 仅保存证据候选。
- P0-05：仍为“待本地验收”；本轮未读取本机 SQLite 文件。
- P6-01/P6-02：仍为“阻塞”；最新 main 的 CI run `50443412618`、Windows run `50443412612`、Runner probe `50443412601` 均未分配 Runner（`runner_id=0`、`steps=[]`），没有执行 pytest/typecheck/build。

**禁止误读：** 本节是远端源码静态审计，不是测试执行报告；不代表任何本地数据库、Windows、真实券商或 CI 验收通过。


**最新 CI 核验（main `08dd9047b6ce5d1a0fe26f141f412925ce9b2912`）：** GitHub Actions run `50443412618`（CI）、`50443412612`（Windows compatibility）、`50443412601`（Runner allocation probe）均为 failure；逐 job 读取后确认所有 job 的 `runner_id=0`、`runner_name` 为空、`steps=[]`。这是 Runner allocation failure，不是代码测试结果。

## 9. 2026-12-19 增量核验：main 48cf957adefe6460632331460800bdad8068a526

### 9.1 V2 Paper 原生写操作调用边界进一步确认

本次重新读取当前 main 的 backend/strategy_v2/infrastructure/paper_account_repository.py、backend/api/v1/routers/strategy_v2.py、backend/strategy_v2/api/router.py、backend/app/strategy_v2_composition.py。

- SQLitePaperAccountRepository 仍定义原生 submit_order()、record_fill()、cancel_order()，并在 repository 内执行订单/Fill/FIFO/ledger 的事务性写入。
- 当前 V2 API Router 暴露账户、外部委托映射、外部成交 evidence、reconciliation 等功能，但未发现原生 Paper submit/fill/cancel 的 Router 入口。
- 兼容 backend/strategy_v2/api/router.py 只是转发至 V1 Router 实现，不是第二套独立 Paper API。
- Composition Root 对 repository 的注入不能证明执行服务被调用。仍需继续核查所有 Python 源码、测试、脚本和动态依赖装配中的直接调用点；GitHub 代码搜索本轮未返回可用索引结果，因此不能把“搜索无结果”作为“零调用方”的证明。

RQ-09 当前应标记为“Repository 写能力存在、Router 原生写入口缺失、完整调用方清点未完成”。后续实现必须新增 Application use case，不允许 Router 直接调用 repository 写方法；也不得把 external evidence candidate 直接转换成内部 Fill。

### 9.2 Worker Supervisor 具体故障语义

当前 worker_supervisor.py 的 rollback tuple 是立即求值的 tuple expression，不是延迟执行的 hook 清单。任何一个 stop hook 抛异常都会中断 tuple 构造，后续 hooks 不会执行；rollback exception 还可能覆盖最初的 startup exception。

正常 stop 同样逐条直接调用，某个 hook 抛异常后不会生成最终 result，也不会执行后续 checkpoint join 和 _services_started 汇总。返回 False/timeout 的 hook 与抛异常是不同故障类别，当前代码没有统一的结构化结果模型。

RQ-06 实现设计补充：
1. 把 hook 表定义成 (name, callable, timeout) 数据，不在构造表时调用函数。
2. 用单一 _safe_stop 执行每项；每项独立 try/except，记录开始/结束时间、耗时、返回值、异常类型、异常消息和 traceback。
3. 标准结果状态至少为 stopped / timeout / raised / unknown；不能将 truthy/falsey 未解释结果直接折叠成一个布尔值。
4. 对 data_scope 这种返回 dict 的 stop hook，使用显式 adapter 将 stopped、错误信息和未知字段保留，不可直接 bool(dict) 判定成功。
5. 所有 stop hooks 执行完毕后再停止/等待 WAL checkpoint，最后统一计算 all_stopped。
6. 启动失败时保留 startup exception 为主异常；rollback failures 作为结构化附加信息记录，绝不覆盖主异常。
7. 任一 hook raised/timeout/unknown 时 all_stopped=false，服务 ownership 不得清除；重入 start 必须明确拒绝或进入恢复流程，不能只依赖一个布尔变量。
8. 对每个 hook 注入抛错和超时测试；覆盖多个 hook 连续失败、部分启动失败、checkpoint 未退出、重复 start/stop。

### 9.3 CI 最新状态（当前 main SHA）

当前 main 对应最新三个 workflow runs：CI 50443808349；Windows compatibility 50443808350；Runner allocation probe 50443808395。

Runner probe 的两个 Job：Ubuntu job 155646071830，runner_id=0、runner_name 为空、steps=[]；Windows job 155646072025，runner_id=0、runner_name 为空、steps=[]。

三个 workflow 均为 completed/failure，但 probe 已直接证明没有分配 Runner、没有执行 steps；CI/Windows 对应 jobs 也必须以 job 级 runner_id/steps 核验，不得仅凭 workflow conclusion 推断代码失败或通过。

### 9.4 本轮状态

- P0-03：继续进行中；V2 Paper Router 边界已复核，但所有仓储方法调用方/六条链路的完整调用图尚未全部闭合。
- P0-04：继续进行中；Supervisor 的 stop hook 抛错中断、启动异常遮蔽风险已明确到实现级要求；其他 Worker 的逐项重试/lease/checkpoint/副作用审计仍需完成。
- RQ-06：设计细化，尚未实现。
- RQ-09：设计细化，尚未实现。
- P0-05：仍待本地验收；没有访问本地 SQLite。
- P6-01/P6-02：仍阻塞；当前 main 对应 workflow 未提供真实 Runner 执行证据。

本轮只做源码与 workflow 元数据核验，没有修改交易逻辑、数据库 schema 或自动交易开关，也没有运行本地测试。


补充核验：CI run 50443808349 的 Backend tests (Ubuntu) job 155646071854 与 Frontend typecheck and build (Ubuntu) job 155646072034 均 runner_id=0、steps=[]；Windows run 50443808350 的 Backend tests (Windows) job 155646071560 同样 runner_id=0、steps=[]。因此当前 main 的 pytest、前端 typecheck/build、Windows backend tests 均没有真实执行证据。


## 10. 2026-12-19 P0-03/P0-04 正式审计报告与 Runner 重试

### 10.1 正式审计报告

- P0-03 六条交易链路调用图与风险边界审计：docs/P0_03_EXECUTION_CHAIN_AUDIT.md
- P0-04 Worker 生命周期、异常、重试、超时与恢复审计：docs/P0_04_WORKER_LIFECYCLE_AUDIT.md

两份报告均以当前主干源码为依据，明确区分源码可见关系、已确认缺陷、未闭合证据和关闭标准。它们是正式静态审计交付物，不是运行验收报告。

### 10.2 P0-03 当前判定

- 六条链路均已整理入口和主要执行边界：Manual Paper、Fusion Paper、V1 Strategy Run、Strategy Set Live、V2 Paper、Real Broker。
- Strategy Set Live 的内存先变更/多 sink 分步写/吞异常缺陷已确认，必须先设计单事务 TransitionProposal + receipt/outbox。
- V2 Paper 原生 repository write methods 存在，但当前 Router 没有原生 submit/fill/cancel use case 接线；全仓调用点仍未完全闭合，不能宣称零调用方。
- Manual Paper 创建/撤单 API 直接触及 repository，撮合才经 Application Matching Service；需补统一应用层风险入口。
- Real Broker unknown order 需人工 resolve，不允许自动重试；stop-loss monitor 是 alert path，不是自动卖出。
- P0-03 仍为进行中，关闭标准见正式报告第 9 节。

### 10.3 P0-04 当前判定

- 已形成 worker 清单及机制表，覆盖 supervisor 管理的 legacy workers 与 V2 Backtest worker。
- 已确认 supervisor rollback tuple 立即求值、stop hook 抛异常中断后续清理、rollback dict truthiness 风险、checkpoint exception 可能令线程静默退出、calendar refresh 无 retained handle。
- 已明确 Worker Registry、per-hook safe stop、结构化 outcome、bounded retry、RECOVERING/对账门禁设计。
- ops 与 EastMoney position sync 的部分异常细节仍需继续逐函数核验；worker 运行时健康/账本恢复尚未实测。
- P0-04 仍为进行中，关闭标准见正式报告第 6 节。

### 10.4 Runner 重试

对 main SHA 797c284a0480e20653394619cbfda31a2e4a2715 的三个失败 workflow 已请求 rerun failed jobs。最新由新提交触发的 runs：CI 50445375775、Windows compatibility 50445375765、Runner allocation probe 50445375804，当前状态 queued。尚未分配 Runner，因此暂不能记录测试执行结果；后续需轮询 job runner_id/steps/logs/exit code。

### 10.5 状态与门禁

- P0-03：进行中（报告已形成，调用方/执行故障矩阵未闭合）。
- P0-04：进行中（报告已形成，部分 Worker 细节及真实运行验收未完成）。
- P0-05：待本地验收；未访问本地双 SQLite 数据库。
- P0-06：未开始；不得冻结最终统一领域契约，直至 P0-03/P0-04/P0-05 证据齐备并完成评审。
- P6-01/P6-02：等待当前 queued workflow 分配 Runner。

本轮未改交易逻辑、未改数据库 schema、未启用自动交易、未运行本地 pytest/typecheck/build。


### P0-04 追加核验（ops / EastMoney / AlertEngine）

正式报告 docs/P0_04_WORKER_LIFECYCLE_AUDIT.md 已追加第 7 节：ops Redis/Mongo supervisor 实际采用 60s 起步、指数退避至 3600s；EastMoney position auto-sync 为 60s 固定周期、快速同步失败后 reanchor retry 一次、stop join 上限 5s；AlertEngine 恢复持久化去重状态、扫描异常记录 traceback，但手动 scan async daemon thread 未保留 handle。由此修正之前过于笼统的“ops retry 细节待核”结论。以上仍是静态审计，不代表故障注入测试通过。

当前 P0-04 仍进行中：尚需逐项审计剩余 worker 的业务 checkpoint/watermark 和并发停止语义，并且需要实际 Runner 执行测试。P0-03/P0-04 报告链接保持第 10 节；P0-06 领域契约冻结继续等待审计证据与本地双库报告。


### Runner allocation 复测结果（main 354468717f74957f49b3a9d5fa52acc51c6e9226）

本轮再次核验该 SHA 的 CI/Windows/Runner Probe job：CI run 50445423583 的 Ubuntu backend job 155651256258、frontend job 155651256431 均 runner_id=0、steps=[]；Windows run 50445423606 的 job 155651256227 同样 runner_id=0、steps=[]；Runner Probe run 50445423608 的 Windows job 155651255875 已 failure 且 runner_id=0、steps=[]，Ubuntu probe job 155651256241 当时仍 queued。已再次请求 rerun failed jobs；重试是否能成功分配 runner 尚待后续检查。当前证据仍指向 hosted runner allocation failure，而非项目代码测试失败。若重复重试仍 runner_id=0，需仓库管理员检查 GitHub Actions/组织 runner policy、billing/usage limits、repository Actions permissions、runner group access 或 GitHub service incident；这些账户级配置不能由本次仓库源码提交修复。


## 11. 2026-12-19 追加审计记录（V2 Paper Repository / V2 Backtest Worker）

本轮基于当前 main 逐方法补充静态审计，文档证据：
- `docs/P0_03_EXECUTION_CHAIN_AUDIT.md` 第 10 节：V2 Paper `create_account/submit_order/record_fill/cancel_order/expire_order/mark_order_bar_processed/reconcile_account` 的事务、reservation、idempotency、FIFO、ledger event 和恢复边界。
- `docs/P0_04_WORKER_LIFECYCLE_AUDIT.md` 第 8 节：独立 V2 Backtest CLI Worker 的 job lease、heartbeat、终态 reconciliation、retry、stale owner 和 shutdown 缺口。

### 11.1 状态更新

- **P0-03 仍进行中。** V2 Paper Repository 的事务内部语义已逐方法补充；但全仓 Python callers、API/Application 接线、Fusion Paper 所有 gateway/repository mutation call sites、V1/Strategy Set/Real Broker 逐方法调用方矩阵尚未全部闭合。不得将 Repository 能力等同于可用执行链。
- **P0-04 仍进行中。** V2 Backtest Worker 已补充独立 CLI 生命周期核验；heartbeat 非冲突异常只 log、heartbeat join 超时未检查、无 graceful stop/统一 Guard 等问题纳入 RQ-05/RQ-06。其他 Worker 的完整故障注入与恢复对账仍未执行。
- **RQ-03/RQ-05/RQ-06/RQ-09/RQ-11** 已在两份正式审计报告中细化到本轮新增发现；没有提前冻结领域契约或创建新风险表。

### 11.2 Runner 最新复测（main d1a9e6d87f41c2ff3bfed466a3561cfd477115b9）

最新三个 workflow 已从 queued 转为 completed/failure：
- Windows compatibility run `50445454919`：job `155651348548`。
- CI run `50445454862`：frontend job `155651348873`，backend job `155651349018`。
- Runner allocation probe run `50445454891`：Windows job `155651348491`，Ubuntu job `155651348727`。

五个 Job 的 steps 接口均返回空数组。job metadata wrapper 未返回 runner_id/runner_name；因此本轮不能确认是否已分配 Runner，也没有可用 pytest/typecheck/build 日志或退出码。Job logs 下载返回 BlobNotFound。**结论：测试执行证据仍缺失，不能把 workflow failure 归因为代码测试失败，也不能记为测试通过。** 下一步需解决 Actions job 日志/runner metadata 可观测性，并由仓库管理员核查 hosted runner 配置/服务状态。

### 11.3 本轮提交与门禁

- P0-03 报告更新提交：`8a450cbd4707553e4769153dd95e0a144bf989b3`。
- P0-04 报告更新提交：`5cc8eecfc324267efafddfe804b74cce5031c901`。
- P0-05 仍待 Windows 本地双库只读审计 JSON；没有访问用户本地 SQLite。
- P0-06 仍未开始；必须等待 P0-03/P0-04/P0-05 证据齐备并评审。
- 未修改交易逻辑、未修改数据库 schema、未启用自动交易；本轮只更新审计文档和任务追踪。


### 11.4 V2 Paper Router 逐端点核验补充

继续核对 `backend/api/v1/routers/strategy_v2.py` 与 `backend/strategy_v2/application/external_broker_ingestion.py`，并已写入 P0-03 报告第 11 节：当前 Router 的 Paper 写入口包括账户创建（Repository.create_account）及 external order mapping/evidence candidate ingestion；另有账户/订单证据查询和只读 reconciliation。没有发现原生 Paper submit/fill/cancel API/Application use case。外部成交导入只执行 normalize + evidence.persist_candidates，不调用 Paper Repository 的 submit_order/record_fill。仍需全仓 caller 搜索，不能将未发现 Router 接线扩大解释为 Repository 方法零调用方。

对应风险需求：RQ-03（全入口 admission）、RQ-05（对账 mismatch 的 Guard 行为）、RQ-09（Paper 原生执行应用服务与外部 evidence 转 Fill 的显式流程）。P0-03 继续进行中。


## 12. 2026-12-19 追加审计：Fusion Paper 执行链路、Worker 矩阵与 Runner

### 12.1 本轮审计交付

- P0-03 报告第 12 节：逐层确认 FusionPaperRuntime → FusionPaperWorkerService → LegacyFusionPaperWorkerGateway → FusionPaperLedgerRepository 的实际调用结构；明确它使用 V1 `store.connect()`，不是 V2 Paper repository。
- P0-03 第 12 节：确认 BUY/SELL order creation、partial Fill、no_fill、order lifecycle event、position、fee/PnL 的事务边界；新增 FP-01..FP-07 整改任务。
- P0-04 第 9 节：补齐 Fusion Paper runtime 的 stage-level exception coupling，以及 Market Sync、Data Scope、Terms、Announcements、CB Events、Self Optimization、T+0、AlertEngine、Trade Stop-loss、Ops、Strategy Set Evolution、V2 Backtest CLI Worker 生命周期摘要；新增 WK-01..WK-06 整改任务。

### 12.2 本轮确证风险与需求映射

| 风险/问题 | 需求 | 任务 | 当前状态 |
|---|---|---|---|
| Fusion Runtime 任一 stage 异常会跳过后续 stage；scan 异常可连带跳过 exits/matching | RQ-05/RQ-06 | FP-01 / WK-02 | 已确证，待实现 |
| BUY pending order 与 signal event 分两次写入 | RQ-01/RQ-06 | FP-02 | 已确证，待实现 |
| Worker 广义 catch 只 log/skipped，未区分 DB/账本异常 | RQ-05/RQ-06 | FP-03 / WK-05 | 已确证，待实现 |
| Fill concurrency/expiry/cancel/revoke 需故障注入 | RQ-01/RQ-06 | FP-04 | 待测试 |
| 缺 stage watermark/恢复对账 | RQ-05/RQ-06 | FP-05 / WK-03/WK-06 | 已确认缺统一机制，待实现 |
| stop timeout / restart race / ad-hoc daemon handle | RQ-06 | FP-06 / WK-04 | 已确认待测 |
| V2 Paper repository 全仓 caller 尚未闭合 | RQ-03/RQ-09 | FP-07 | 待继续静态检索 |

### 12.3 V2 Paper 全仓调用方核验边界

已确认 `backend/api/v1/routers/strategy_v2.py` 当前显式调用：
- `create_account`（账户创建）
- `reconcile_account`（只读对账）
- 外部成交映射和 candidate evidence ingestion（不是 submit/fill/cancel）

尚未完成 repository methods 在所有 tests/scripts/CLI/worker/service/API 文件中的全仓 caller 逐项枚举。当前代码搜索接口没有返回可用匹配结果，故不把“未发现”当作“没有调用方”。继续任务 FP-07；需要在可用的仓库检索环境做精确符号搜索并逐 caller 读取上下文。

### 12.4 Actions Runner 最新复测

针对 main commit `1a0107905659253cdb559345c3abc166a523b1e0`：
- Windows compatibility run `50446971389`，job `155656148543`。
- CI run `50446971339`，frontend job `155656148787`，backend job `155656148940`。
- Runner allocation probe run `50446971395`，Ubuntu job `155656148385`，Windows job `155656148593`。

三个 workflow 均 completed/failure；五个 job steps 均为空，jobs metadata 未提供 runner_id/runner_name，logs_url=null；逐 job 下载日志均返回 BlobNotFound。故没有测试步骤、runner 分配、pytest/typecheck/build 或 exit code 的有效证据。不能将其归类为代码测试失败或通过；需要仓库管理员/Actions 维护方检查 Runner 和日志可观测性。

### 12.5 本轮提交与后续门禁

- P0-03 Fusion Paper 追加审计：`3f007aeb09624195bc6ec7454750ee6adc79e1ce`。
- P0-04 Worker fault matrix 追加审计：`b272e50d67232730b3e75780dff5ddd43607db7b`。
- P0-03/P0-04 仍为进行中；审计文档形成不代表整改完成。
- P0-05 仍待用户 Windows 本地双库只读审计 JSON；P0-06 继续未开始。
- 本轮未改交易代码/数据库 schema/自动交易开关，未运行本地测试。


### 12.6 最新 main 提交触发的 CI 观察（commit 1c3a4e2b69ba6ff13c553787e42d82a7ef18cf89）

本次文档提交触发 CI run `50451358270`：frontend job `155670011171` 当时仍 queued；backend job `155670011315` completed/failure。两者 steps 均为空；backend logs 下载返回 BlobNotFound。此状态仍无测试执行证据。后续应继续轮询 queued frontend job；backend failure 不得归因于代码测试失败，除非取得实际 steps/log/exit code。


## 13. 2026-12-19 P0-03/P0-04 实施规格追加

- 新增 `docs/P0_03_P0_04_IMPLEMENTATION_SPEC.md`（commit `3b6c5bb22eacb94493f96b43084754456974f0d4`），把 FP-MAP-01/02、FP07-01/02、WK-STOP-01、WK-THREAD-02、WK-DATA-03、WK-RECOVER-04 细化到目标模块、方法范围、状态/事务要求、测试场景和验收命令。
- 当前仍是设计/静态审计交付，不是代码修复或测试通过；P0-03/P0-04 继续进行中。
- V2 Paper Repository caller matrix 尚未闭合。GitHub code search 对本仓库相关符号查询均返回空结果，不能据此断言零调用方；必须在可执行仓库环境保存 `rg` 输出，并读取每个命中上下文。
- Fusion Paper 执行 Service/Gateway 的完整 public method → API/worker/CLI caller 映射尚未闭合；下一步需按新增实施规格逐符号核验，避免以审计摘要代替完整调用图。
- Actions run `50451358270` 复查：Frontend job `155670011171`、Backend job `155670011315` 均 completed/failure；steps 接口均为空数组，jobs wrapper 未提供 runner_id/runner_name，logs_url=null。没有 pytest/typecheck/build 的执行证据，不能归因为代码失败或通过。
- 本轮未修改交易逻辑、数据库 schema 或自动交易开关；未运行本地测试。P0-05 仍需 Windows 本地双库只读审计 JSON；P0-06 维持未开始。

## 14. 2026-12-19 Windows 本地核查

- main 快进到 cdb86c49。P0-03 见[入口、状态与故障证据](p0-evidence/README.md)。P0-04 仍需评审停止与恢复方案，P0-06 未冻结。
- P0-05 / P6-03 两个路径环境变量均未设置。以 capture_database_snapshot(include_row_counts=True) 只读核对默认现库与 data_cache/audit_reports 下 store.schema.json、strategy_v2.schema.json，除文件路径外所有字段一致。audit_backups 下两份副本独立执行 PRAGMA integrity_check 均为 ok。结构和行数一致不证明逐行数据一致。
- V1 共 88 表，strategy_definition 与 strategy_definition_version 各 25 行，fusion_strategy_version 10 行，rs_strategy_version 8 行，各来源可能重叠。V2 共 34 表，strategy_assets、strategy_versions、strategy_data_imports 均为 0，监控池快照 4 行。未执行导入，迁移未验收。
- 新增故障用例前执行 python -m pytest -q tests -k "fusion_paper or paper_account or unified_engine or backtest_runner or background_lifecycle"。96 项中 9 项失败，涉及 V2 决策阻断 3、回放指纹参数 1、Fusion 入场决策 3、并发买卖成交 2。日志位于本机 .tmp-tmp/p0check.log。新增用例后单跑 test_fusion_paper_engine.py，29 通过、1 预期失败。未做全量回归。

## 15. 2026-12-19 数据迁移与退役

第 14 节描述迁移前状态。本次基线 cdb86c49，所有本地回执位于 data_cache/migration-20261219，不上传账户数据。最终使用 canonical-v1.json、canonical-receipt.json、coverage.json，早期 receipt.json 未对 5 条 Paper 预设去重，已被替代。正式 strategy_v2.db 由通过数据验收的 verified.db 发布，发布时文件 SHA-256 一致，原监控池 4 个快照、48 条成员及 48 条变更保留。原库备份及首轮导入结果保留用于回滚。

| ID | 任务 | 状态 | 证据与下一步 |
|---|---|---|---|
| M-01 | 全量快照与策略导入 | 部分完成 | 88 表 5,256,115 行。market_v2.db 覆盖 21 表 5,251,297 行，history_v2.db 覆盖其余 67 表 4,818 行，独立归档，不作为实时交易账户。96 个资产、19 个草稿套餐、7 条研究定义。迁移接受数据，执行继续关闭。 |
| M-02 | 行情读写切换 | 进行中 | 第 25 节两库分钟表 775,718 行一致。保留 9 组时效告警，离线交易状态核验工具通过样本测试，318 条仍缺真实证据，主服务未切换。 |
| M-03 | 历史账实核验与 V2 独立回放 | 部分完成 | 11 表 1,062 行三方一致、7 账户对平。第 24 节完成 KDJ 首仓与 RS 归档复跑。第 25 节核对 244 笔成交的窗口起止时点。缺真实状态、限价和审批，未完成全链路验证。 |
| M-04 | 删除旧代码及旧库 | 部分完成 | 已清理无引用的行情私有函数和空文件。第 24 节 RS 归档回放可脱离旧库，已清理重复保留期定义。第 25 节券商独立读取切换回退通过。在线写入与快照刷新仍依赖旧库，保留 store.db。迁走依赖，确认归档可恢复、无旧模块调用、重启不重建旧库且可回滚后再清理。无需全量双跑或重建历史账户。 |

### 复跑和恢复记录

- 2026-12-19 使用正式库副本重新导出清单并重跑。replay-receipt.json 通过数据门禁。业务表双向 EXCEPT 无差异，1,263 条映射的身份、摘要、目标、状态一致。清单更新时间与本次创建计数按预期变化。published.json 保存发布时的文件摘要和监控池保留验证。定向迁移及配置测试 60 项通过，不代表全量功能通过。
- 重建行情和档案时使用同一个冻结源。执行 python scripts/migrate_market_v2.py SOURCE NEW_MARKET 和 python scripts/migrate_market_v2.py SOURCE NEW_HISTORY --archive，目标必须为新路径。运行 python scripts/verify_v2_snapshot.py SOURCE NEW_MARKET NEW_HISTORY STRATEGY --as-of 2026-12-19T15:00:00+08:00 核验覆盖和抽样。运行时市场数据源和券商证据源必须分开配置。
- 恢复前先停止写入、备份当前状态并核对发布后增量。策略库迁移前副本是 data_cache/strategy_v2.db.pre-v1-migration-20261219T073706Z.bak，已实际用于重建。仅在独立路径还原、核验完整性及监控池后切换。first-import.db 为去重前的中间结果，不能替代原始备份。在线旧库没有切换，不能删除。

## 16. 2026-12-19 增量同步与历史交易核验

本轮在 main 的 cdb86c49 基线上执行。以下回执均位于本机 data_cache/migration-20261219。第 15 节 published.json 中的行情摘要对应首次发布，更新后的摘要见 refresh-evidence.json。

| 项目 | 结果 | 证据与限制 |
|---|---|---|
| M-02 批量差异同步 | 本机通过 | scripts/migrate_market_v2.py 的 --refresh 固定只读源快照，逐表比较行标识、值和类型，在单个事务中写入变化。默认拒绝删除，发现结构差异或写入失败则回滚。副本试跑约 24 秒，全表扫描不放入实时行情轮询。 |
| 正式行情库 | 已更新 | 备份 market-before-refresh.db 与原发布摘要一致。更新公告 35,319 行和同步状态 20 行，无新增或删除。重复运行无变更，quick_check 通过。live-refresh.json、live-repeat.json、current-coverage.json 记录明细，20 组行情抽样一致。 |
| 历史 RS 模拟账户 | 已平仓部分对平 | scripts/audit_rs_native_ledger_mapping.py 以只读方式核验。rs-native.json 显示 240 笔委托、244 笔成交、78 笔交易、78 条已关闭持仓及 7 个账户。按 V1 精度核算费用与损益，持仓、成交量和现金对平。 |
| V2 原生交易映射 | 阻塞 | 缺少部分 account_id、run_id、snapshot_id 等身份信息。脚本返回 2 表示未达到映射门禁。不能据旧单生成假运行或假快照，未写入原生订单与成交。 |
| P2-04 回放适配 | 部分完成 | 主流程与适配器共用 15 项指纹输入。V1 保留事件类型，V2 按成交载荷中的订单 ID 归单。测试夹具补足 OHLCV 与版本信息，分离 V1/V2 选债样本。尚无全量真实策略同输入等价结论，执行保持关闭。 |
| 定向回归 | 173 项通过 | combined.log 覆盖迁移、行情快照、RS 映射、回放、策略对比、交易重建和组合根测试。未执行全仓测试及前端构建。 |

复验命令在仓库根目录运行。首条命令会写入目标库，操作前核验备份。最后一条命令只生成审计报告。

~~~powershell
python scripts/migrate_market_v2.py data_cache/store.db data_cache/market_v2.db --refresh
python scripts/verify_v2_snapshot.py data_cache/store.db data_cache/market_v2.db data_cache/history_v2.db data_cache/strategy_v2.db --as-of 2026-12-19T15:00:00+08:00
python scripts/audit_rs_native_ledger_mapping.py --v1-db data_cache/store.db --v2-db data_cache/strategy_v2.db --output data_cache/migration-20261219/rs-native.json
~~~

## 17. M-02 行情同步与切换演练（2026-12-19）

首批迁移和回放改动已推送 main，提交 d31447b5。本轮 178 项定向测试通过，未跑全仓和前端构建。

| 项目 | 状态 | 备注与证据 |
|---|---|---|
| 独立同步 | 单次实库通过，常驻未启用 | 默认每次扫描全表，目标缺失时建库。--watch 在完成后等待 300 秒，失败逐次加倍至 16 倍。目标旁的 .sync.sqlite 保存上次成功水位和失败记录，并用事务锁互斥。 |
| 删除保护 | 已修复 | 首次拦截 minute_bar 行号变化。核实 48 条可转债 5 分钟线复合主键均存在。改为核验变更前的业务主键，行号复用也不能绕过删除保护。重跑耗时 22 秒，48 行换位，公告更新 35,319 行，同步状态更新 20 行。 |
| 时效 | 存在告警 | 16:13 同步成功。股票和转债分钟线截至 12 月 18 日 15:00，逐笔截至 12 月 17 日 23:14:12，板块日线截至 12 月 3 日、分钟线截至 11 月 10 日。默认按自然时间 48 小时检查各资产类别最新值，板块两项告警。仍需按交易日、品种、周期及代码核验完整性。 |
| 读取与回退 | 隔离进程通过 | 本机 data_cache/migration-20261219/rehearse.json 记录 88 表 5,256,115 行，行情 5,251,297 行。模拟 V1 → V2 → V1，API 和回测 Worker 路径一致，20 组读取结果一致，券商证据沿用 V1。未验证交易行为等价。 |
| 下一步 | 待执行 | 查明板块和逐笔更新滞后原因，接入采集端增量水位和迟到修正，验证在线运行及回退。M-03 身份映射仍阻塞，M-04 保留在线旧库及其依赖。 |

首条命令执行一次同步，可追加 --watch 独立调度。第二条只读状态，上次成功快照起点超过 900 秒即过期。退出码 0 表示检查通过，2 表示失败或同步过期，3 表示已有同步任务，4 表示同步成功但行情时间触发告警。

~~~powershell
python -m scripts.sync_market_v2 data_cache/store.db data_cache/market_v2.db
python -m scripts.sync_market_v2 data_cache/store.db data_cache/market_v2.db --check
python scripts/verify_v2_snapshot.py data_cache/store.db data_cache/market_v2.db data_cache/history_v2.db data_cache/strategy_v2.db --as-of 2026-12-19T15:00:00+08:00 --rehearse
~~~

## 18. M-02 行情采集与增量同步（2026-12-19）

| 项目 | 状态 | 备注与证据 |
|---|---|---|
| 收盘补采 | 已修复，待在线验证 | 12 月 18 日启动日志有收盘选券记录，库内最后一批 tick 仍为 12 月 17 日。原逻辑会因比价表缓存较新跳过补采，无法仅凭日志断定当日原因。改为检查当日 15 点后实际落库记录，要求本轮网络刷新成功，失败间隔 15 分钟重试。未倒填历史 tick。 |
| 板块 | 部分完成 | 数据范围任务维护行业映射，板块 K 线依赖按需请求。日线请求失败、空响应或落库未到最近交易日时不标记已完成。尚未批量补采板块历史。 |
| 增量复制 | 实库无变化复跑通过 | python -m scripts.sync_market_v2 data_cache/store.db data_cache/market_v2.db --incremental 可与 --watch 合用。按目标库最大 rowid 跟踪 market_tick、daily_bar、minute_bar 的新增及替换，迟到修正按业务主键覆盖。原位更新和低位行号复用依靠周期全量核对，默认 900 秒。其他表仍走全量。行数异常回滚，未开启自动删除。 |
| 时效检查 | 告警 | 16:22 按已有代码逐周期统计，自然时间 48 小时窗口内，板块日线 33/33、板块 5 分钟线 12/12、转债日线 320/322、股票 5 分钟线 133/150 超龄。包含历史标的，未按交易日、停牌或退市过滤，不能直接作为漏采数量。 |
| 测试与证据 | 241 项定向测试通过 | 本机 data_cache/migration-20261219 下 anchor.json 记录全量 22 秒，incremental.json 和 periods.json 记录无变化增量约 1 秒，post-incremental.json 记录 20 组切换回退一致。迟到替换、删除回滚和周期核对采用离线夹具。修正行情 HTTP 依赖装配、隔离路径和预警快照测试。未跑全仓或前端构建。 |
| 下一步 | 待执行 | 按交易日历及有效标的池生成缺口清单，优先补齐策略所需周期。验证采集修复、交易时段复制延迟和在线回退后再切换。常驻任务未启动，M-03、M-04 阻塞条件不变。 |

## 19. M-02 交易日缺口核验和转债补采（2026-12-19）

项目日历加载成功。本轮选取最近三个已收盘交易日，使用当前 bond_profile 的有效状态和各日上市、到期日期过滤。每天 305 只转债、303 只关联正股。由于上市信息或市场未确认，3 只转债未纳入分钟线核对。当前档案无法完整还原历史停复牌状态。策略版本中有 12 处 5m+15m 配置，优先核对该组合。

| 交易日 | 转债日线缺口（前 → 后） | 转债 5 分钟线缺口（前 → 后） | 正股日线缺口 | 15 / 30 分钟缺口标的数 |
|---|---:|---:|---:|---:|
| 2026-12-16 | 291 → 105 | 193 → 97 | 5 | 2 / 2 |
| 2026-12-17 | 299 → 94 | 13,440 → 147 | 5 | 2 / 2 |
| 2026-12-18 | 303 → 94 | 13,584 → 126 | 5 | 2 / 2 |

- **已补采**。日线 600 条，使用腾讯手数，新浪日线按本次样本沪市 10 倍、深市 1 倍核验，同时要求开高低收一致。分数手差异未取整。16 条双源确认后与既有日线冲突的记录仅列入复核。
- **已补采**。新浪 5 分钟线 26,847 条，逐组三根聚合后匹配库存 15 分钟线的开高低收和成交量。两周期可能同源，仍需独立行情核对。没有推算缺失的历史逐笔行情。
- **已验证**。固定读事务备份两库，quick_check 通过。副本试写、实库写入及 V2 同步完成。逐行比较两库原日线和分钟线的值及类型，修改和删除均为 0。重跑可写入数为 0。V2 行情库 5,278,744 行，20 组读取切换和回退一致。255 项定向测试通过，未执行全仓和前端构建。
- **本机证据**。data_cache/migration-20261219 下的 store-pinned.db、market_v2-pinned.db、daily-pairs.jsonl、5m.jsonl、preview.json、applied.json、postfill.json、postfill-sync.json、postfill-originals.json 和 postfill-rehearse.json 均不提交。复验时使用同一交易日窗口，脚本默认跟随最新收盘日。
- **下一步**。核实深市不足一手的量差和历史日线单位、缺口标的交易状态，再补正股及行业板块。常驻同步、在线切换和旧库退役仍未执行。

在新目录分别运行下列采集和预览命令。核验预览并完成备份后，第三条追加 --apply 仅插入缺失记录。随后按第 17 节同步和复验。

~~~powershell
python scripts/backfill_market_v2.py data_cache/store.db data_cache/market-review --collect daily
python scripts/backfill_market_v2.py data_cache/store.db data_cache/market-review --collect 5m
python scripts/backfill_market_v2.py data_cache/store.db data_cache/market-review
~~~

## 20. M-02 补采和在线读取验证、M-03 历史模拟委托回放（2026-12-19）

### 三个收盘日的增量结果

范围为 2026-12-16 至 2026-12-18。只写缺失主键。有效池来自当期档案，沪深市场和行业名称匹配范围有限，未把缺失直接认定为漏采。

| 类别 | 新增日线 | 新增 5 分钟线 | 核验与未解决事项 |
|---|---:|---:|---|
| 转债 | 278 | 0 | 304 个沪深代码共 912 个标的日，616 个按第 19 节口径一致，284 个深市样本的新浪小数手按半手向上取整后与腾讯整数手一致。东财样本 123104 在 12 月 18 日为 20,880 手，新浪为 20,880.4 手。只在价格完全相同且满足取整关系时采用腾讯手数。另 12 个标的日缺双源数据。 |
| 关联正股 | 6 | 39,818 | 302 个沪深代码，新浪来源。301611、603213 三日均无新日线，400266 未纳入沪深采集。5 分钟线仍缺 528 个时间点，含缺日线标的。 |
| 行业板块 | 315 | 13,152 | 108 个已知行业中，106 个精确匹配本地板块映射，东财返回 105 个板块日线。光伏主材请求失败。5 分钟线缺失或未通过日内价格区间核验的时间点共 2,112 个。 |

- 两库分别与写前备份逐行对比，原日线和分钟线修改或删除均为 0。双源可核的 900 个转债标的日中，878 条匹配，8 条价格差异、14 条成交量差异待复核。未覆盖这些既有值。第 19 节的转债 5 分钟线 370 个剩余时间点未推算填充。
- V2 行情库 5,332,313 行。重复补采和增量同步均无新增。20 组抽样一致。时效检查仍返回 4，有 18 个序列触发告警，含历史代码。未认定全部实时可用。

### 在线同步和读取切换

原服务预检要求登录，未修改其配置。独立进程通过本机临时 HTTP 端口调用实际行情适配器，检查 API、Worker 和券商路径。只切换该进程的环境变量。测试标的为 601717，窗口为三日 5 分钟线。

| 场景 | 状态与证据 |
|---|---|
| 原日志模式 | 同步已落库，读取超过 10 秒超时。 |
| 备份副本启用 WAL | 重放 53,569 行新增，84 次并发读取只返回写前或写后完整结果，最慢 32 毫秒。样本从 0 变为 144 根，切换及回退摘要一致。 |
| 正式 market_v2.db 启用 WAL | 73 次并发读取，最慢 46 毫秒，本次全量核对没有差异。144 根摘要一致。后续备份需使用 SQLite 一致性备份。未启动常驻同步，仍需交易时段和主服务登录态验证。 |

### M-03 历史单据及撮合

- 11 张 RS 表的 1,062 行按主键、内容及摘要核对，store.db、history_v2.db 与 strategy_v2.db 历史记录一致。240 单、244 笔成交、78 笔已关闭交易和 7 个模拟账户对平。原生账本仍缺 account_id、run_id、snapshot_id 等证据。
- 以历史委托信号为输入，V2 默认撮合仅运行至最后一笔已记录成交。默认开端标签下 56 单缺 Bar、184 单被拦截。显式结束标签下 52 单缺 Bar、188 单被拦截。12 月 8 日的 53 笔成交缺 1 分钟线。其余 191 笔的结束标签对应开盘价全部匹配参考价，收盘价匹配 0 笔。120 秒内有逐笔记录，但交易状态和市场阶段字段为空。未伪造状态或放宽风控。
- 244 笔历史成交均符合 5 基点滑点、0.5 基点费率。V2 默认按收盘价代理、5 基点费率。时间口径仅供显式诊断。尚未证明策略信号或原生交易行为等价，保持执行关闭。
- 下一步核对缺失标的交易状态、板块映射及冲突记录，补齐历史状态来源与交易身份。制定分数据源的时间标签约定和显式费用配置，再进行真实策略信号双跑（此项已由第 21 节调整为按需验证）。M-04 暂不退役旧库。

269 项定向测试通过，未跑全仓或前端构建。本机 data_cache/migration-20261219 下保留 stock.jsonl、sector.jsonl、linked-applied.json、linked-repeat.json、linked-originals.json、wal-trial.json、wal-live.json、linked-rehearse.json、linked-incremental.json、rs-linked.json、replay-orders.json 和 linked-close.json。采集文件仅适用于该窗口，另一个窗口需新目录和对应 daily-pairs.jsonl。以下第一条只预览，第二条只读回放，第三条会同步已有副本并启用 WAL。

~~~powershell
python -X utf8 -m scripts.fill_linked_market data_cache/store.db data_cache/migration-20261219
python scripts/check_rs_replay.py data_cache --minute-label close
python -m scripts.live_market_drill data_cache 601717 2026-12-16T09:30:00+08:00 2026-12-18T15:10:00+08:00 --enable-wal
~~~


## 21. 2026-12-19 主线收敛与 V2 回测验收

| 范围 | 状态 | 依据及后续验收 |
|---|---|---|
| P2-04 全量双跑 | 已废弃 | 历史参考价及费用与 V2 模型不同。逐笔强求相等会混淆模型差异和缺陷。保留历史诊断、已有回归与审批证据，禁止以归档代替启用审批。 |
| P0-02 重复盘点 | 已合并 | 来源和版本增量归 P2-01，引用核对归 P2-03。P0 仍核查入口覆盖。 |
| M-03 缺身份的历史订单重建 | 不适用 | 旧记录缺少可证实的原生身份，按只读归档验收。仅在取得真实身份且确需续接时重评。未结订单、资金、券商证据和持仓必须独立核对。 |
| M-03 V2 自身回放 | 部分完成 | 固定策略版本、输入及费用，分别核验信号、成交、持仓、FIFO 和权益。回测和模拟仅在相同契约下比对，标识符与写入时间单独追踪。 |
| P5-08 阻断诊断 | 部分完成 | 回测报告和持久化决策证据新增 execution，保留策略信号与原始原因码。rejection_codes 记录有效窗口内跳过的原因，按委托去重，部分或最终成交也可能有跳过记录。待接入页面及修复提示。 |

- 只读复核命令 `python scripts/check_rs_replay.py data_cache --minute-label close`。本地回执 `data_cache/migration-20261219/rejection-close.json`。240 单中 52 单缺分钟线，其余 188 单同时命中 STATUS_UNTRUSTED 和 LIMITS_UNTRUSTED，不能把两个计数相加。此结果仅对应结束标签诊断，未修改生产标签、费率或交易权限。
- V2 修复了从持久化成交记录读取时间、可信估价先于 FIFO 盈亏计算、已平仓历史批次误报孤立和同时间事件乱序。只有通过校验且余额为零的历史批次可无当前持仓。未结余额、身份缺失和未来批次仍阻断。类型检查显式传入完整特征目录。
- 回归覆盖 `test_backtest_runner.py` 的 100 根 Bar 样本与拒绝证据重读、`test_execution_and_paper_ledger.py` 的撮合窗口和幂等恢复、`test_account_state_snapshot.py` 的 FIFO 盈亏和孤立批次、`test_backtest_run_repository.py` 的相同时间戳写入顺序。测试样本补齐账户、特征质量、节点版本和来源证明，时间线通过当前查询服务注入。
- 基线 `982689ce`，代码提交 `3c0b28e0`。在独立导出的 Git 索引副本中设置 PYTHONPATH 为项目根和 backend，Windows 定向测试 355 项通过（41.21 秒）。未跑全仓、前端构建或生产切换。下一步优先 M-02 行情证据补齐，M-03 增加同输入跨回测与模拟的端到端测试。


## 22. 2026-12-19 行情修复、切换恢复与 V2 执行回归

### M-02 行情证据

- 写前对 store.db 与 market_v2.db 分别执行 SQLite 在线备份和 quick_check。回执、行情切片和备份留在本机 data_cache/migration-20261219/next。原始数据不提交。
- `python -m scripts.recover_rs_minutes data_cache/store.db <证据目录> <日期>` 默认预览。先用 `--collect` 采集，预览后 `--apply` 仅插入缺失主键。正股每步加 `--stock`，按当日历史映射取数，每个日期和资产使用独立目录。
- 新浪 1 分钟数据按完整 5 分钟窗口校验开高低收和手数，正股另核对本地 5 分钟价格。12 月 8 日转债 +445 根。正股 12 月 8、15、16 日分别 +505、+2,520、+1,835 根。复跑 0 新增。两个库各与备份做双向 EXCEPT，分钟表原记录无修改或删除。
- 结束标签只读回放缺 Bar 委托从 52 降到 34，缺参考线成交从 53 降到 34。210 笔可核对成交的开盘价均与历史参考价一致。206 单因状态和涨跌停未获验证而阻断。生产时间标签未变。
- 30 个标的日均有前收盘候选。正股完全无分钟线从 27 个标的日降为 0，预检窗口仅有 25 至 238 根，不能宣称全覆盖。30 个标的日均无可信连续交易状态，其中 17 个还缺时点事件历史。采集库 3,654,694 条快照的 trading_status 与 market_phase 均为空。比价表请求没有这两个字段，不能用成交、交易时段或最新状态推断。板块重试遇到东财连接中断及熔断，无新增。
- 预检与撮合共享连续交易状态和前收盘验证，拒绝无效价格、已知跨交易日缺口，撮合另查上市日期和开闭时点涨跌停一致性。缺库返回只读阻断及恢复提示。下一步接入含时点的可信状态与事件源，继续核查缺失分钟、行业和冲突日线。

### M-02 在线演练及恢复

- 隔离进程运行 `python -m scripts.live_market_drill data_cache 601717 2026-12-16T09:30:00+08:00 2026-12-18T15:10:00+08:00`。三轮并发读取 111、91、99 次，144 根样本切换/回退摘要均一致。同步状态 4 表示时效告警，未作为生产就绪。
- FastAPI TestClient 调用实际预检路由，采集库 → V2 → 缺库 → 采集库 → V2，五轮共 150 次。可用库结果除来源外一致，缺库全部阻断且未创建文件。未改已运行主服务配置，仍需登录态、交易时段和常驻增量验证。

### M-03、M-04 与风控交互

- 固定信号用例使用独立 SQLite 账户，每根 Bar 重建引擎。修复历史适配器在待成交订单推进后沿用旧持仓的问题。两端先拒绝一次，再买入 50+30、卖出 50+30，核对实际成交、费率、滑点、冻结资金、持仓及 FIFO 已实现盈亏。信号为夹具，未证明完整策略双端相同。
- 清理 stock_analysis/data.py 中 8 个无调用的私有日线函数与闲置缓存引用，保留实际依赖的 Provider。删除文档注明弃用且确认为零字节的 data_cache/stock_analysis.db。store.db、历史归档、迁移工具和券商读取保留。
- 工作台区分信号原因、撮合结果及跳过原因，标明采集库、V2 副本或缺库。历史适配器与模拟共用成交后的账户准备逻辑；统一风控服务和全入口接入仍待 P0 契约冻结。
- 基线 `3b50122e`，代码提交 `493f55be`。Windows 定向回归 444 项通过，1 条 Starlette TestClient 依赖弃用警告。日志 final-backend.log。前端 vue-tsc --noEmit 和 Vite 隔离构建通过，未覆盖现有 dist。未执行全仓测试、浏览器页面冒烟或实盘下单。

## 23. 2026-12-19 买入预算、限价撮合和行情证据复核

本轮从 main 的 `04c14130` 开始，代码提交 `fc9d711e`。本机回执位于 `data_cache/migration-20261219/budget/`，未上传数据库、账户、构建产物或回执。

### M-02 行情时效与执行证据

- 首次同步耗时 23 秒，失败数为 0，更新公告 35,319 条和同步状态 20 条。末次演练同步后仍有 18 组时效告警。该统计按各序列最近时间与墙钟比较，不能直接作为缺失交易日数量。
- 新增只读命令 `python -m scripts.check_market_execution data_cache/store.db data_cache/market_v2.db`。返回 2 表示同步或读取异常，4 表示行情时效告警，5 表示同步和时效通过但最新批次执行证据不足。多个问题同时存在时优先返回同步或时效错误，详见 execution_evidence。仅核查同一批次，不代表标的池覆盖、完整历史或上线许可。
- 最新批次为 2026-12-17 23:14:12，318 条均缺状态或阶段，验证通过 0 条。检查报告同时标记过期和执行证据不足。沿用 120 秒有效期，对新鲜的连续交易记录复用撮合端档案、事件和涨跌停检查。未推断或补写状态。
- 隔离 HTTP 演练复查 601717 的 144 根 5 分钟线，切换、同步、回退摘要一致。同步中 91 次并发读取，最慢 47 毫秒。分钟表有 48 个旧 rowid 被替换，未开启业务键删除。同步后以只读事务双向 EXCEPT 核对全部字段，两库各 767,835 行，双向差异均为 0。见 drill.json、minute-verification.json、evidence.json。
- 生产切换仍阻塞。继续核实第 22 节的 34 单分钟缺口、行业映射和 17 个标的日事件历史，接入带时间的可信行情状态。在交易时段验证常驻增量、登录态读取和恢复。

### M-03、P0-03、P3-02 和 P4-03

- 手动模拟与 V2 回测共用只读 Decimal 买入预算，止损价差加入双向佣金和滑点，手动保留额外缓冲。按 10 张向下取整，单笔比例不超过 2%。手动在原事务中按最大数量拦截，验证 1.99%、2%、2.01% 以及预算 2,000 元时风险 2,000.004 元不会冻结现金。拒绝小数张数和无效输入。未变更账本结构。
- 回测数量只使用信号时点数据，记录止损风险、单券、总仓位和扣除冻结后可用资金四个上限。缺预算输入时保留 DATA_UNAVAILABLE，减仓仍走独立路径。下一根收盘从 100 改到 110 时下单量均为 200 张，超出委托限价的候选成交记录 ORDER_LIMIT_EXCEEDED。账本保留二次校验，最后一次成交精确释放本单剩余冻结额。
- 测试以同一审批快照、独立 SQLite 账户和合成行情驱动 StrategyRuntime。两个适配器均经历买入信号、跳空拒绝及过期解冻、再次买入、持有、卖出、清仓。逐步比较表达式结果、信号、版本、成交、余额、冻结、持仓及 FIFO 已实现盈亏，两端对账通过。另验证重启后窗口内恢复成交。未验证迁移策略在真实历史数据上的全链路一致性。
- 统一风险服务仍待契约冻结。目前未统一各入口的净清算估值、在途订单、并发风险预留和事件风险。V2 模拟适配器测试使用固定委托量，不能据此认定自动仓位计算已全入口接入。

### M-04、P5-02 与 P6 验证

- 复核 stock_analysis/store.py 的在线连接、strategy_v2_composition.py 的券商成交读取及副本同步源，均继续依赖 store.db。本轮无新增可安全删除的库或模块。
- 工作台展示买入上限和约束，悬停可查看每张风险、预算及各项数量上限，区分数据不可用和委托价格超限。vue-tsc --noEmit 和 Vite 隔离构建通过。Playwright 用模拟接口读取历史报告，验证 190 张单券上限、预算提示、缺失数据、跳空拒绝和旧版记录兼容，未出现页面异常。未连接线上账户。
- 原基线独立复现 3 项手动模拟测试失败。调整重复止损成交和触发事件断言，验证幂等回放与唯一记录。成交重放用例的原止损价 45 会先超预算，改用 95。导出暂存区后独立执行 Windows 定向回归，510 项通过，用时 67.96 秒，1 条 Starlette TestClient 依赖弃用警告。日志 backend-review.log。未执行全仓测试、生产切换或实盘下单。

## 24. 2026-12-19 正式补采、迁移策略首仓回放与在途风险

基线 `676d7957`，代码提交 `cf6fbf2d569b563c1d902aece97a4c7e4cae1220`。本地回执与清理前备份在 `data_cache/migration-20261219/reservations/`，未上传。

### M-02 行情与服务恢复

- 采集库多次写锁超时，公告采集上一批全部失败。经用户授权，核实本机无在执行任务、无活动网页请求，委托疑点来自 11 月 9 日的历史记录。18:41 至 18:42 短停 8000 后端，保留原工作目录、解释器、绑定地址、端口和启动参数恢复。健康检查、数据库、Redis、MongoDB、日历正常，写事务探测可用，恢复后首批公告 20/20 成功。未变更券商委托。启动日志另报东财历史行情熔断、AKShare 兼容模块缺失及每日策略评估 0/15 成功，仍需单独诊断。恢复动作早于最终代码提交，未再次重启发布。
- 新浪请求 120 组，返回 117 组。按完整窗口核对开高低收、成交量、单位与来源，拒绝 215 个不完整或冲突窗口。12 月 18 日新增 16,529 根，按 1/5/15/30/60 分钟分别为 15,965、36、448、32、48 根。重复预览新增 0。见 write.json。
- 启动后采集库按最近五个在库日期清理 12 月 8 日的 950 根和 10 日的 7,870 根 1 分钟线。默认同步拦截了删除。单次全量同步增加 `--minute-backup`，对本次过期行逐字段核实独立备份，保留其他业务键删除保护。同步记录另有 48 个行标识更换。与清理前备份双向比较，两库均只增加上述行情并移除 8,820 根过期线。两库分钟表均为 775,544 行，双向 EXCEPT 差异为 0。见 comparison.json、sync.json。末次同步仅公告及其同步状态有变化，失败数 0，保留时效告警，见 final-sync.json。保留两份备份，已清理隔离试写副本。
- 601717 在 12 月 16 至 18 日的 144 根 5 分钟线，隔离 HTTP 演练切换、同步及回退摘要一致。80 次并发读取最慢 32 毫秒。见 drill-complete.json。主服务仍使用原配置，尚未通过交易时段常驻同步和登录态切换验收。
- 按原 48 小时墙钟规则，时效告警由 18 组降至 9 组。剩余转债、正股、行业日线，转债 1/5/15/30 分钟和正股、行业 5 分钟。另用 `scripts.recover_market_periods --audit` 按当前档案检查指定收盘日，覆盖此前完全没有序列的代码。12 月 18 日有完整 48 个时点的转债 295/305、正股 298/303、行业 99/108。见 coverage.json。档案范围与时效告警口径不同，缺少记录无法证明停牌。
- 缺日线和 5 分钟线的转债为 113071、113681、113713、123267、404005，正股为 301611、400266、603213。继续核实市场归属与数据源覆盖。111024 的 1 分钟与既有 5 分钟记录不一致，002598、688533 各只核验通过 7、29 根 5 分钟线。待行业来源恢复后复采并核对行业映射。
- 12 月 17 日 23:14:12 最新批次已过期，318 条全部缺交易状态和市场阶段，可信 0 条。未发现同一时点可信原始字段，继续阻断。需接入附有标的、交易时点和来源的历史状态、阶段与涨跌停证据。禁止以当期档案、时段或成交量代填。见 execution-last.json。

### M-03 真实历史验证与 M-04 退役

- `scripts.replay_migrated_kdj` 核对套装、买入资产摘要及迁移绑定。使用 12 月 9、10、11、14、15、16 日真实收盘标签行情，前五日预热，指数 399006 和 11 只转债。最后一天按 528 个时点独立空仓评估，两个版本分别确认 185、179 个首仓信号。复跑摘要一致，见 kdj.json、kdj-checked.json。候选下一根行情并集 185 根，成交量可信 185，状态及涨跌停可信均为 0。19 个迁移套装为草稿，无审批快照。未验证历史选池、连续持仓、退出、成交与收益。
- `python -m scripts.check_rs_replay data_cache --minute-label close` 使用滚动库，240 单中 52 单缺分钟线，188 单因证据阻断。增加 `--archive-only --market-snapshot data_cache/migration-20261219/reservations/market_v2-before.db` 后只读历史归档、V2 策略和固定行情快照，无需连接 store.db。归档与迁移记录核对通过，34 单缺分钟线、206 单缺可信状态及涨跌停。244 笔成交的价格滑点和费用复算一致。差异来自保留期，见 rs.json、rs-archive.json。后续应在清理前固定研究快照，保留可恢复的历史行情。
- 移除快照仓储未引用的分钟保留期副本，保留 K 线仓储的实际规则。在线写入、行情同步源、券商成交读取仍依赖 store.db。待迁移采集入口及券商证据、验收回滚和重启不重建后再退役旧库。

### P0、P3、P4、P6 风控与验证

- 手动模拟买入在原写事务中核对冻结额、剩余买单、止损和持仓。同账户同券共用 2% 额度，跨券分别计算。已成交保护和未成交预留分别计入，创建事件留存证据。合并浮点现金余额后再用 Decimal 算风险，0.004 元超限仍阻断。修复部分买入、卖光、原单再成交时新持仓未恢复止损的问题。
- V2 模拟账本先核对幂等键，再核验冻结资金与活动买单。保守限制同账户同券同时只有一笔未结买单，跨运行同样生效。拒绝码为 BUY_ALREADY_PENDING 或 DATA_UNAVAILABLE。回测扣减在途冻结对组合仓位的占用。撤单和卖出保留原通道。尚未统一所有交易入口的账户总风险、净清算估值与事件风控，未更改账本结构或启用实盘。
- Windows 暂存区独立导出后定向回归 541 项通过，Starlette/AnyIO 弃用警告 1 条。清理重复定义后另测仓储和行情诊断 11 项通过。尚未完成全量测试和远端 CI 验收。

## 25. 2026-12-19 离线交易状态、行情交叉核对和账户敞口

基线 `62054cbc`，代码提交 `c7c7b93bb7758bd6c97986641f8e14952fef0d0a`。本机回执和写入前备份在 `data_cache/migration-20261219/offline/`。命令和字段见[离线证据核验说明](OFFLINE_MARKET_EVIDENCE.md)。

### M-02、M-03

- 按用户选择先做离线验证。新增 `scripts.audit_xtp_status`，读取规范化 XTP-Pro 一档 JSONL。分别检查沪深代码与状态、交易所时间、实际接收时间、摘要、重复事件、120 秒时效及午休边界。使用测试样本验证只读时点匹配。无真实导出，12 月 17 日 23:14:12 最新 318 条快照与 244 笔历史成交分钟窗口的起止时点均无外部状态证据。未改写历史状态、未启用成交。见 xtp.json。后续需真实授权样本、数据来源核验、连续性、交易日历和限价证据。
- 12 月 18 日补采后实际新增 174 根。111024 有 28 个完整窗口与东财及腾讯 5 分钟线一致，新增 140 根腾讯 1 分钟原始记录。集合竞价只参加全天成交量核对。其余 20 个窗口未通过。腾讯来源未加入 V2 撮合可信量白名单。新浪和腾讯交叉验证后，113049、123196、127093 各补 2、1、1 根 5 分钟线，002598、688533 各补 24、6 根。688533 腾讯成交量合计 1,414,767，除以 100 与日线 14,147.67 手一致，仅在与新浪同价同量时使用新浪原记录。见 apply.json。
- 复跑新增 0。两库分钟表各 775,718 行，双向 EXCEPT 为 0，两份写前备份与当前库对比均无旧行缺失。同步有 48 个旧行标识更换。末次全量同步失败数 0，返回 4。见 comparison.json、final-sync.json。111024 不再超时，转债 1 分钟组仍有 113615 超时，保留 9 组墙钟告警。正股 002598、688533 分别为 31、35 根。按当前档案的完整 5 分钟序列仍为转债 295/305、正股 298/303、行业 99/108。行业接口断连后熔断，待来源恢复。无交易证据的缺口保持空缺。

### P0、P3、P4

- 手动模拟、V2 回测和 V2 模拟共用只读账户敞口评估。手动账本可用现金与冻结分列，V2 现金已含冻结。按持仓市值和含费在途预留计算组合及同券占比，预留不重复加入权益。V2 从同一读事务获取现金、持仓和按券汇总的未成交预留，冻结与明细不符时敞口不可用，买入事务仍独立复核。手动创建事件保留评估依据。
- 以权益 100,000、持仓 20,000、冻结 7,000 的两种账本输入验证，同券市值 10,000 加预留 3,000 后占比 13%，组合占比 27%。另测部分成交前后占用 3%，撤销余单后占用 1%。未冻结统一净清算权益、流动性、事件风险或跨全部交易入口的准入契约。

### M-04、P6

- 增加独立券商 OCR 快照和 `V2_BROKER_EVIDENCE_DB_PATH` 路由。导入 15 条，复跑新增 0，新旧读取结果一致。15 条均无成交编号，可入候选 0 条。隔离进程设置无效旧库路径后，V2 仍可独立读取，撤销配置后回退一致。快照超过 900 秒、内容漂移等均拒读。见 broker.json、broker-repeat.json、broker-route.json。尚未部署常驻刷新，默认路由保留。行情写入、同步源及券商上游仍依赖 store.db，保留旧库。
- 暂存区独立导出的 Windows 定向回归最终 637 项通过，Starlette/AnyIO 弃用警告 1 条。修正旧测试对已拆分行情服务和缓存的替换位置，券商对账样例新增低于卖出限价的拒绝断言并验证限价成交。未修改生产限价规则。8000 健康检查、数据库及日历正常。未重启发布、未实盘下单，未完成全量测试及远端 CI 验收。

## 26. 2026-12-19 风控师、支撑阻力与收盘应对策略

### P4-01、P4-03、P4-06、P5-01

- `59012837` 增加主导航「风控师」和鉴权只读接口。东方财富快照、手动模拟、V2 模拟按账本和账号隔离。展示权益、可用资金、市值、集中度、在途预留、止损保护、数据时间、异常及处理建议。券商未知冻结与在途不按零计算。180 秒为本轮诊断提示阈值。无交易放行、自动停机或恢复权限。
- 手动模拟买入试算复用 2% 预算和同券持仓、在途风险占用，分列资金和预算数量上限。改变参数后旧结果失效。实盘和 V2 不套用手动模拟的下单规则。
- 本机 2026-12-16 15:01 券商数据有两笔非零持仓。118064 的采集记录中最后交易日与赎回日期先后冲突，只提示核对原始公告。尚缺可信交易阶段、实时执行状态及跨入口风控门禁。保留旧库，行情读取尊重既有库路径配置。

### P4-10

- `e0666604` 沿用行情图的 `swing.ts`。从持仓、行情图或六位代码进入，股票与转债独立查询。评估日之前的已确认日线峰谷与前 20 日极值聚合为上下各至多三档，展示来源日期、确认日、距收盘幅度及 15/30/60 分钟重合情况。原支撑跌破和原阻力突破单列。可在图中查看最近价区及逐根日线。
- 默认价区半宽为前 14 日平均真实波幅的 15%，限制在前收的 0.15% 至 1%。量能取同源同单位、每个完整交易日 16 根 15 分钟量之和，对比此前五日均值，不拼接数量级变化的日成交量。突破观察取 1.5 倍、支撑反弹观察取 1.2 倍，叠加同日正股和上证指数检查。分钟信息仅作位置说明。试算核对止损与 S1、限价与 R1 的关系。以上是未经过收益验证的观察参数。
- 111024 和 118064 截至 2026-12-18 的各 20 个收盘截面逐日验证。40 个截面中跌破 14、支撑 7、阻力 7、区间 8、突破待确认 3、放量后观察回踩 1。所有日线锚点在评估日前确认。本轮未验证真实历史成交通道、策略盈亏或样本外表现，不将结构观察直接作为买卖指令。

### 验证及运行状态

- 独立导出定向回归 202 项通过，含 29 项新增风控与行情输入测试。前端 8 项峰谷与情景测试、类型检查及独立 Vite 构建通过。浏览器实测切换持仓、正股、展开证据、手动试算和参数失效。没有下单。
- 首轮扩大回归 738 通过、31 失败。在改动前的 `cedb6a4a` 独立复测 `test_contract_fastapi.py`，相同 31 项失败，涉及历史 K 线、旧行情替换位置和模拟预检。需另行修复。未验收全量测试或远端 CI。
- 8000 原服务保持运行，重启命令被自动审批拒绝。当前本机 5174 预览将风控请求交给 8016 只读接口，其余请求沿用 8000。未覆盖原 dist。临时预览不随机器重启恢复。后续常规发布需加载新版后端并重新构建前端。验证回执位于本机 data_cache/risk-advisor-1219 下，不入库。

## 27. 2026-12-19 价区评级、回踩、动态保护与历史收益验证

### P4-10、P5-01

- `e3bc2b72` 在风控师的「支撑与阻力」中增加逐区评级、回踩时间线、可选起始日的保护推演和历史收益验证。SR-1 仅做收盘研究，不修改账本、止损委托或执行许可。评级使用评估日前的独立锚点、最近锚点年龄、前 20 日极值、锚点后两日已完成的收盘反应，分别至多 45、20、10、25 分。70 分起为强，45 分起为中。共享数据的分钟周期不重复加分。分值不表示胜率。
- 突破中强阻力需量比至少 1.5 及同日联动确认。冻结原区间，次日起观察 5 个交易日。最低价落在原区、收盘收回上沿、同源同周期同单位量不超过突破日、联动仍有效才确认。行情中断、跌破和到期分别记录。量比优先使用 15 分钟，缺少完整窗口时尝试 5 分钟，六个交易日必须全部可比。未把缺失值当成缩量。
- 初始线取入场价减 2 倍 ATR 与支撑区下沿减 0.25 倍 ATR 的较高值。最高收盘浮盈达到 1 倍初始风险后保护原价，触及更近的上方阻力下沿或 2 倍初始风险后，跟踪宽度由 2 倍 ATR 收至 1 倍。保护线只升不降。收盘确认，下一可模拟交易日开盘处理，跳空可能导致损失超过预算。独立价格推演与策略信号分开显示。
- 模拟按每个标的 10 万元独立起始资金、2% 风险预算、整手和项目配置的佣金、最低收费、卖出税费及滑点计算。每个标的最多一笔持仓，次日开盘超限跳过，一字行情不假设成交，持有满 10 日或触发保护、支撑失守后等待开盘退出。固定止损对照保留其他退出条件。滑点压力测试固定原成交时点及数量，仅将滑点翻倍。

### 2026-11-09 至 2026-12-18 收盘模拟结果

以本机库上证指数 30 个交易日为基准。选取窗口内有日线的标的，再筛除交易日不完整或预热不足的标的，存在样本选择偏差。滚动截取最多 125 根日线，每个时点只使用截至当日的正股、指数、量能和已确认峰谷。历史股票关联沿用当前本地档案，尚未复原历史映射、公告、交易状态、盘口及涨跌停，不能据此证明可成交或稳定盈利。

| 项目 | 转债 | 股票 |
|---|---:|---:|
| 纳入 / 排除 | 282 / 35 | 311 / 6 |
| 至少一天量能可比且日期对齐 | 281 | 76 |
| 可比标的日 | 3,378 | 344 |
| 突破观察 / 回踩确认 | 53 / 8 | 3 / 1 |
| 模拟开仓 / 已平仓 / 未平仓 | 5 / 3 / 2 | 0 / 0 / 0 |

转债另有 2 次因空间或预算不足跳过，末日 1 次待开盘。股票唯一的确认未满足模拟入场条件，无成交收益样本。转债 3 笔平仓中 1 盈 2 亏，已实现合计 -1,013.81 元。2 笔未平仓按末日收盘扣除估算退出成本后合计 -2,190.26 元。按 282 个标的全部起始资金 2,820 万元计算，含闲置现金的期末净损益为 -3,204.07 元，收益率 -0.01136%，最大回撤 0.01136%。固定止损对照相同，双倍滑点为 -3,426.42 元（-0.01215%）。仅 5 个发生交易的独立账户等权净收益为 -0.64081%，该口径为事后筛选，仅用于说明资金利用率。当前样本未显示动态退出优势。

| 转债 | 确认日 | 开仓日 | 张数 | 期末状态 | 净损益（元） |
|---|---|---|---:|---|---:|
| 113708 | 12-08 | 12-09 | 320 | 保护触发，尚未退出 | -1,740.44 |
| 118015 | 12-10 | 12-11 | 710 | 12-14 支撑失守退出 | +352.24 |
| 123275 | 11-30 | 12-01 | 70 | 12-11 保护止损退出 | -1,343.95 |
| 127050 | 12-08 | 12-09 | 410 | 12-16 保护止损退出 | -22.10 |
| 127070 | 12-16 | 12-17 | 180 | 未平仓 | -449.82 |

### 复核与剩余工作

- 在项目根运行 `python -X utf8 scripts/replay_price_structure.py --through 2026-12-18 --asset bond`，股票使用 `--asset stock`。脚本通过支持 TypeScript 类型剥离的 Node 运行前端同一份规则，本次使用 Node 22.19.0。输出含逐日权益、信号、跳过原因和交易明细。回执保留在本机 `data_cache/risk-advisor-1219/{bond,stock}-results.json`。
- 独立导出 204 项后端定向回归通过，1 条 Starlette/AnyIO 弃用警告。前端 18 项测试、类型检查和独立构建通过。浏览器核对 123275 平仓损益、123160 末日待开、118064 无交易、113708 未平仓以及保护路径。未做全量 CI，前节原有失败未在本轮修复。5174 临时预览及 8016 只读风控接口已更新，原 8000 服务和用户 dist 保持原状。
- 下一步扩充同一数据口径的历史窗口，冻结规则后做独立样本验证。补齐成交条件与事件证据前，保留研究用途，不接自动执行。

## 28. 2026-12-20 风控师分钟监控、图上推演与条款复核

### 已完成的只读功能

- P4-10 支持 1、5、15、30、60 分钟独立价区和强度，MA5/10/20、同段五日量比、MACD、RSI、KDJ 和同刻正股对照。历史溢价按档案转股价估算。缺少完整子周期不合成，午休分段，形成中不确认。反弹与下跌拐点经后续收盘确认，保留候选、失效和到期时间。15 与 30 分钟须同一结束时间才显示同向提示。
- P5-01 持仓和风险提示独立显示，支持持仓标签、方向键和数字键切换、风险或涨跌幅或仓位排序，以及自选、双低、高弹性和放量突破筛选。高弹性使用发行规模代理。候选池本机样本 319 只，其中 274 只有可比 5 分钟量能。部分标的缺 1 分钟数据，可切换至 5 分钟。
- 分钟图空心推演标记与价线覆盖 B、卖出、SL、TP、成本。持仓按账本成本推算，单个保护位和单个目标位。日线仅展示静态成本与保护、止盈参考。历史拐点默认关闭。仅在连续监控、证据通过且相邻收盘刚穿越原 SL、TP、S1 或 R1 时短暂脉冲，约 4 秒后留下标记。支持关闭建议层、预警和可选弹窗。休市、过期、断线、缺口和重复修订禁止新脉冲。
- 点击推演标记后需确认，草稿携带代码、时间、显示价和可用数量的半仓整手参考，数量不足时留空。交易页只读，禁止直接提交。已知模拟在途委托单列，券商委托未核实。盘口、交易状态、条款、账户或量能缺失时不显示有效买点。未授权交易，未挂单，未自动止损。

### 数据与规则

- `53c5921f` 移除行情审计和回补对旧 `_MAP_FILE` 的依赖，统一使用在市转债关联正股去重清单。修复 V2 历史回放读取 SQLite 事件行、转股价值缺失及赎回执行期顺序。旧事件保持原始记录，按当时已观测字段区分 SH 赎回和 HS 回售。118064 的 2026-12-24 至 2026-12-30 识别为回售窗口，不再与 2032-01-07 拼成强赎冲突。冲突未排除或日期异常时不据此授予许可。
- `frontend/src/utils/advisorGate.ts` 中 SR-M1 按偏股、平衡、偏债分层，校验操作人、版本、生效日和数值范围，按日固定配置快照。强赎冲突与限退出优先，其次为溢价异常、基础行情和账户证据、限制追高及下修提示。六个独立原因码为 `CALL_COUNTDOWN_ALERT`、`CALL_TRIGGERED_EXIT`、`DOWNWARD_RESET_WATCH`、`DOWNWARD_RESET_FAIL_RISK`、`PREMIUM_EXTREME_HIGH`、`PREMIUM_ANOMALY_DROP`。
- 可选离线复核文件 `data_cache/risk_terms_review.json` 按上海日期和证券代码两层索引，使用同日且不晚于检查时刻的 `reviewed_at`，须有 `source`、`operator`。分类 `type` 为 equity / balanced / debt，核验字段包括 `terms_verified`、`call_announced`、`call_days`、`call_required_days`、`days_to_exit`、`reset_days`、`weak_days_after_refusal`、`months_to_maturity`、`floor_limited`。无可信复核文件时保持缺证。阈值为研究参数，不能代替个券公告。

### 验证和待办

- 暂存区独立导出后 265 项后端定向测试通过，1 条依赖弃用警告。按已有逐特征时效契约修正旧测试，补充过期快照、闰年和历史回售窗口断言。前端 26 项测试、独立 Vite 构建和当前工作区类型检查通过。单独导出的主干仍有策略资产页的两处旧类型错误，工作区该页已有独立未提交修改，本次不纳入。未执行全量 CI，第 26 节旧问题另行跟踪。
- 浏览器用本机快照核对休市 BLOCK、持仓切换、候选池、指标、缩放及只读草稿。隔离模拟数据验证收盘穿越、短脉冲停止、强赎限退出与断线，未发交易写请求。5174 临时预览通过 8016 读取本机数据，未覆盖原 dist。WebSocket 每 2 秒读取本地快照，盘中每 15 秒补查分钟线，非同步窗口每 60 秒检查。未验证真实盘中端到端延迟。
- 下一步接入可信交易阶段和盘口深度、券商在途委托与保护回执、公告自动核验及阈值管理界面。继续补齐分钟历史行情、同源量能和可成交性证据，开展独立样本回放。第 27 节日线亏损结论不变，分钟策略尚无收益验证。

## 29. 2026-12-20 风控师三指数联动、四维评分与桌面布局

### P4-10、P5-01 进度

| 项目 | 状态 | 实现和限制 |
| --- | --- | --- |
| 大盘、行业、正股联动 | 已实现 | 仅上证指数 000001、深证成指 399001、创业板指 399006。行业按转债档案与正股代码关联。收盘对照截断至同一根已完成 K 线，缺项不前填。已补采深证成指日线和 5 分钟线。 |
| 四维评分和正股折算 | 已实现，待实盘验证 | cb-risk-v1 仅供只读评估。盘中监控按约 10 秒轮询、每秒检查时效。断线、缺证或原门禁阻断时不评分，隐藏折算带与买点，关闭脉冲。日线维持复盘模式。 |
| 阈值管理 | 已实现 | 分钟图右栏可查看、追加版本和按偏股、平衡、偏债调整阈值。SR-M1 为初始快照。同源提交至 /api/v1/risk/policies，校验操作人、唯一版本和递增生效日，最早次日生效。操作人由用户填写，未绑定独立身份系统。记录存于本机 advisor_policies.db。 |
| 新浪五档 | 已接入 | 展示买卖五档价、张数、时间和价差。15 秒时效检查，盘口为空、交叉或价差超限不放行。已核对休市返回数据，真实盘中延迟待验。 |
| 东方财富委托 | 部分完成 | 同日、同批次可见记录按委托号、证券、方向、唯一成交编号及数量核对。修正多笔成交去重及零成交保存。仅同步窗口内逐笔对账，不能证明全账户覆盖，旧记录和空表不作无在途证明。券商账户保留原有保护、冻结、交易状态和公告门禁。 |
| 发行人公告 | 部分完成 | 巨潮资讯近 90 日检索，最多 3 页、4 份 PDF 前两页。核对正股与转债代码、日期标签和文档摘要，保留原文链接。异常总数、缺页和未核实正文需复核。不能据检索结果证明无其他公告。118064 的 2026-12-24 至 12-30 为回售申报期，期间停止转股，未按强赎处理。 |
| 异常置顶与空间调整 | 已实现 | 首栏最多两条阻断原因，资金行展示最大单券占比和最旧快照来源。持仓巡检、最近查看、核验与时效详情收进抽屉。桌面主图和决策栏约 2∶1，右栏显示分位、背离、条款日历与行业正股对照。BLOCK 与日线复盘只显示预览，不提供转至交易的确认按钮。 |

### 规则和证据

- 指数、行业、正股、转债按 20%、20%、30%、30% 加权，背离和条款各最多扣 25 分。默认分界 35 / 55 / 75，依次为 BLOCK、REDUCE_ONLY、TIGHTEN、ALLOW。条款扣分达到 15、集中度超限等可直接收紧。降级立即执行，恢复需高出对应分界 3 分并连续满足默认 180 秒。首次启动从 BLOCK 观察。评分不能授予交易权限。
- 正股连续两根收盘越界并满足量比至少 1.5 或超出 0.25 ATR。折算用已生效转股价及此前 20 个交易日的实际收盘溢价，防守用当前和中位数较低值，弹性用当前和 P20 较低值，阻力用当前和中位数较高值乘折扣系数。支撑向下、阻力向上按档位取整并应用已核实条款上下界。待生效调整不提前使用。跨日跳空、调价当日及停牌封板冻结折算。
- 第 28 节同日复核文件可追加 effective_conversion、effective_date、pending_adjustment、conversion_open、clause_cap、clause_floor、tick_size、coverage、rating_warning、delist_warning、ex_date_today。行业与正股状态外部证据使用 data_cache/risk_context_snapshot.json，按正股代码索引，含上海时间 time（YYYY-MM-DD HH:mm:ss）、source、sector、rising、total、leader_broken、stock_status（continuous / suspended / locked）。只接受 15 秒内同一行业的可信输入。本机未生成替代证据。
- 本机 118064 截至 2026-12-18 15:00 的 15 分钟收盘对照可用，近 20 个交易日只有 10 个实际收盘溢价样本。行情、账户、委托时效和行业扩散等证据不齐，维持 BLOCK。未开启券商操作，未更改真实阈值或切换行情数据库。

### 验证记录

- 选择性暂存后独立导出，后端定向 273 项、前端 33 项测试通过，Vite 生产构建和当前工作区类型检查通过。独立导出的策略资产管理页仍有第 28 节提到的两处既有类型错误，其独立修改未纳入。本轮未做全量 CI。
- 浏览器以真实快照验证核验与阈值抽屉、持仓切换、缩放、监控和阻断预览。六种桌面尺寸（1024×768 至 1920×1080）检查主图、成交量和指标副图。隔离行情与账户夹具验证恢复冷却、四级降级、折算带和强赎限退出。没有发送交易请求。
- 本机 5174 临时预览使用 8016 接口，仅允许用户提交阈值版本及手动试算。原 8000 和原 dist 保持不变。后续仍需可信行业状态、全量券商回执、公告覆盖证明和盘中实测。

## 30. 2026-12-21 风控师 10 秒监控与四指标日内做 T 验证

| 任务 | 状态 | 说明 |
| --- | --- | --- |
| P4-10 盘中监控 | 已实现，待实盘时段验证 | 分钟图默认监控，盘中按 10 秒发起收集/分析，非交易窗口约 60 秒；账户评估盘中 10 秒、其他时段 60 秒。图上显示本次成功和下次更新，WebSocket 仍每 2 秒读取库快照，1 秒检查门禁。请求超时或采集源滞后时不会承诺 10 秒内新行情。 |
| P4-11 四指标做 T | 已实现 | `intraday-t-v1` 独立获取完整 5/15 分钟线，前 20 日线不含当日。成交量 40%、均线和形态 30%、MACD 20%、KDJ 10%；量比采用同源同单位同交易时段前五日，OBV 近五根变化作为辅助展示，未声明大单资金方向。四项全部满足才给出只读推演。日线弱势、单边下跌、缺证、BLOCK、REDUCE_ONLY 或条款限制禁止新增做 T。默认底仓 20%，至少 10 张、最多两次，首次模拟亏损停止新增；14:45 后不新增，14:50 核对闭合。 |
| P5-02 历史验证 | 已运行，证据待补 | `python scripts/replay_intraday_t.py --through 2026-12-18 --sessions 10 --codes 118064 111024 110081 110084 110085 110086 110087 110090 110092 110093 110095 110097 110098 110099`。140 个券日，6720 根 5 分钟线，完整当日 5/15 分钟价格记录。真实严格门禁缺历史委托、盘口、交易阶段，阻断 6720 根。OHLC 技术研究单独模拟，952 次指标/时段证据不全；6 条动作信号，3 笔闭合，无未闭合或拒绝成交。100 张假设底仓，5 万元假设现金，下一根开盘价假设执行，研究费率 0.02%、最低 1 元、单边滑点 0.05%；净模拟价差收益约 38.39 元、费用 6 元、滑点 9.67 元，最大单日模拟差价回撤约 5.69 元。样本量不足以推断胜率或可实盘盈利。输出本机 `results/intraday_t_replay_20261218.json`。 |
| P5-03 实盘模拟验证 | 已接入，待真实盘中证据 | 风控师做 T 卡片可手动启用同一函数的实时影子测试。使用 15 秒内买卖一档及足够报价数量、按研究费率假设成交，按账户/代码隔离浏览器审计记录，支持 JSON 导出。不写真实账户、委托或策略账本；断线或门禁阻断停止模拟，已有模拟腿保留核对。需页面持续打开；实际成交与券商回执尚未经实盘验证。 |

验证：后端分钟接口定向测试 17 项，前端原有 33 项 + 做 T 规则 3 项通过。类型检查和隔离 Vite 构建通过。继续验证真实连续交易状态、行业扩散覆盖、券商全量委托证明、真实盘口延迟、样本外回测，扩大样本前保留原规则版本。

实际页面验收（12:27 北京时间，午休）：8016 隔离预览读取 118064 的 180 根 5 分钟、180 根 15 分钟及 20 个前日收盘；最新完整 15 分钟线为 11:00，截至 11:30 仍有缺口。页面显示 BLOCK、历史参考量比及更新倒计时；切换实时模拟开关后仍为 0 次，未产生虚拟或真实成交。预览禁止非 GET/HEAD 请求，性能日志上报被限制，原 8000 服务未改动。真实时段 10 秒采集延迟、有效信号和影子成交仍须观察。


## 30. 2026-12-23：策略文件自动导入、回测/Paper 工作台与统一债券选择器

本阶段按用户确认直接在 `main` 开发；GitHub Actions 已由仓库管理员禁用。本阶段不手动触发任何 Actions，不把远端 CI 状态当验收证据。所有策略数据仍以 V2 数据库为运行时权威，策略定义变更只能通过版本化 JSON 文件导入器写入。

### 30.1 需求与任务状态

| ID | 任务 | 状态 | 实施要求与验收标准 | 备注 / 下一步 |
|---|---|---|---|---|
| ST-01 | 策略数据文件自动发现 | 进行中 | 扫描固定的 `strategy_data/v2/`；排除 catalog/schema 元数据；逐文件校验 JSON schema 及 AST/节点契约；显示文件名、SHA256、命名空间、策略数量、错误；不得扫描任意用户路径 | 本次新增只读扫描 Application 函数和 API；待本地 API/Windows 验收 |
| ST-02 | 数据库差异预览 | 进行中 | 通过稳定 `namespace + strategy_id` 比对 DB；区分新增资产、追加不可变版本、内容已存在、类型冲突、文件无效；显示每条策略动作及当前版本；扫描不能初始化或写入 DB | 本次扫描在 V2 DB 已存在时生成差异；数据库缺失时只做文件校验并明确标记 |
| ST-03 | 一键确认导入 | 进行中 | 必须由用户逐文件确认；服务端只接受固定目录内文件名，拒绝路径穿越；重新读取并校验文件；使用既有 importer；保留 SHA256 回执、事务/幂等/并发恢复和导入后核对 | 本次增加确认导入 API 与 UI；后续补路由集成测试及冲突展示 |
| ST-04 | 策略资产管理界面 | 进行中 | 扫描入口、扫描摘要、逐文件差异、策略明细、错误详情、确认导入、导入后刷新；禁止手工 DB 写入和静默覆盖 | 本次已接入基础交互，待本地视觉/权限/错误态验收 |
| ST-05 | 回测页面职责与信息架构 | 未开始 | 分离策略组合/版本、标的池、历史区间、资金成本、成交模型、数据质量/未来数据门禁、提交任务；运行中/完成/失败/阻断状态清晰 | 先盘点现有 Backtest API/组件和数据模型，保留可复用能力 |
| ST-06 | 回测结果与复盘 | 未开始 | 总览指标、资金曲线、回撤、交易列表、K线成交标记、单笔 FIFO/费用、决策证据、MFE/MAE、失败原因；每项结果绑定 run_id、策略版本和数据快照 | 不以 UI 页面存在替代结果数据完整性 |
| ST-07 | Paper 页面职责与状态 | 未开始 | 区分配置、启动/停止、运行健康、选债、信号、模拟订单、成交、持仓、风险、日志；明确 STOPPED/STARTING/RUNNING/DEGRADED/STOPPING/FAILED；没有策略实际执行证据不得显示 RUNNING | 仅 Paper，不接真实券商下单 |
| ST-08 | Backtest/Paper 共用策略上下文 | 未开始 | 共用四类策略精确版本绑定和不可变快照；回测使用历史数据，Paper 使用实时数据；Runner/Ledger/执行状态明确隔离 | 核对现有 Suite/Run/Paper Repository 与 API，不复制第二套运行时 |
| ST-09 | 统一可转债选择器盘点 | 进行中 | 全仓枚举所有代码输入、债券多选、标的池、选债策略入口；记录页面、API、时间语义、是否历史可回放 | 已发现 `BacktestUniversePicker.vue` 已有多选/保存池/动态池/历史退市档案能力；仍需全仓调用方清单 |
| ST-10 | 统一债券选择器组件 | 未开始 | 统一搜索、在市/退市/全部、筛选、多选、全选当前结果、排除、固定池、动态池、策略选债；单位/数据时点/缺失值清楚；所有入口复用同一契约 | 不重复创建与现有选择器竞争的组件 |
| ST-11 | 债券筛选条件与风险字段 | 未开始 | 覆盖价格、转股溢价率、双低、剩余规模、成交额/换手率、正股涨跌、ST、停牌、退市风险、强赎/回售/到期；字段有单位、as_of、来源、缺失策略 | 先审计数据覆盖与 Provider，不把缺字段当 0 |
| ST-12 | 历史时点选债与幸存者偏差 | 未开始 | 支持当前样本（显式标注不可用于无偏历史结论）、固定池、历史条件选债、历史策略选债；按回测日重建当时在市样本与当时可见字段；严禁用当前自选池冒充历史池 | 作为回测验收硬门禁，补未来函数/退市债/上市日期边界测试 |
| ST-13 | Backtest/Paper/选择器集成回归 | 未开始 | API contract、组件、历史选债、run snapshot、状态机、FIFO/部分成交/撤单/重启、重复请求、异常恢复均有定向测试 | 先新增定向测试，再由用户本机运行；不调用 Actions |
| ST-14 | Windows 本地验收与交付 | 待本地验收 | PowerShell、FastAPI、SQLite、前端 build/关键页面冒烟；记录命令、日志、SHA、遗留风险；不得将远端静态审查描述为本地通过 | 需要用户本地运行环境；助手提供精确命令并分析日志 |

### 30.2 本次代码改动范围

**本次提交：** `4af719f3cb716561f6301e254353be5c332c9c2f`（策略文件扫描/导入 UI 第一阶段；未执行测试）。

- `backend/strategy_v2/application/strategy_file_import.py`：新增只读 `scan_strategy_data_files()`，复用既有文件解析、AST 校验和数据库差异计划；扫描不执行导入。
- `backend/api/v1/routers/strategy_v2.py`：新增 `GET /api/v2/strategy/data-files/scan` 和 `POST /api/v2/strategy/data-files/import`。服务端将扫描/导入路径固定到仓库 `strategy_data/v2`，只接受文件名；导入要求显式 `confirm=true` 并复用专用导入器。
- `frontend/src/modules/strategy-v2/api.ts`：新增扫描报告类型、扫描和导入 API client。
- `frontend/src/views/StrategyAssetManagementView.vue`：策略资产层增加扫描入口、差异表、哈希、逐策略动作和确认导入交互。
- `tests/test_strategy_data_file_scan.py`：新增扫描只读性、重复导入差异、无效文件和元数据排除测试。

**验收边界：** 本次尚未执行 pytest、前端 build、FastAPI 路由集成或 Windows 数据库操作；任务状态保持“进行中/待本地验收”，不宣称通过。回测/Paper 信息架构和全仓债券选择入口统一仍在后续任务中。

 
### 30.3 统一可转债选择入口增量

| ID | 状态 | 本次结果 / 证据 | 下一步 |
|---|---|---|---|
| ST-09 | 进行中 | 已确认旧单券入口使用本地 MarketStore 搜索，回测组合入口使用 BacktestUniversePicker，手动 Paper 使用受限的 watchlist 下拉，V2 历史数据预检使用裸代码输入。 | 继续扫描全仓其他 Vue 页面和表单，形成完整调用方清单。 |
| ST-10 | 进行中 | 新增 ConvertibleBondSelector.vue 统一入口；单选使用完整可转债档案 API，支持在市/退市/全部；多选复用既有完整标的池选择器，保留固定池/动态池/快照能力。已替换 BacktestView 的单券/组合选择器、手动 Paper 委托标的选择和 V2 历史数据预检代码输入。 | 前端类型检查和页面冒烟；核对所有其他代码输入与选择入口，继续迁移。 |

**本次代码边界：** 统一组件当前是单选/多选的共同入口；多选模式明确复用原有高级标的池组件，避免丢失保存池、动态池和历史退市债档案能力。尚未宣称全仓所有页面已替换，也尚未完成历史时点选债的语义验收。


**ST-10 修正：** 统一单选组件合并调用方已有债券选项，手动 Paper 继续利用已知行情价格自动填充限价；组件事件统一清理为选择行回调。多选子组件不接收无效的 disabled 属性。

**提交记录：** `703778761de3c08ec37b513d2b9e0d67ef913963`（选择器入口统一）；`a604e8956ac0a77dd86d088cac466aa9fa68c09f`（保留手动 Paper 行情选项及选择事件）。以上均为代码提交，未运行前端构建或本地页面测试。

 
### 30.4 回测与 Paper 页面职责梳理增量

| ID | 状态 | 本次结果 / 证据 | 下一步 |
|---|---|---|---|
| ST-05 | 进行中 | 已核对正式 V2 路由 /strategy-runtime 与兼容研究页 /backtest 并存；正式 V2 流程包含套餐、预审、快照、单券数据预检、异步 Job、Run/Report。旧 BacktestView 仍包含多个 V1/实验 tab。 | 继续将正式 V2 作为主入口，收敛兼容实验的分组与说明；设计多标的组合 Runner 前不在 UI 暴露伪多选。 |
| ST-07 | 进行中 | PaperLiveView 已有自动/手动隔离、策略准入、持仓、委托事件、Worker 启停和监控池；本次将 Worker 进程状态与策略扫描回执分开展示，加入四步运行流程提示。 | 继续核对状态 API 的 heartbeat/last_scan 语义、异常/停止状态、委托/成交链和无扫描回执时的告警；不能仅以 running 标志证明策略执行。 |
| ST-08 | 进行中 | 发现 V2 BacktestSubmissionService、BacktestRunService、BacktestRunner 当前强制单一 code；Runner 明确拒绝多个 symbol，V2 页面也只预检/提交单券。 | 多标的功能必须作为后端新能力设计：逐标的 PIT 上下文、跨标的 Bar 合并排序、同一账户并发成交、组合风险敞口、资金冻结、FIFO 与报告归因；验收通过前保持单券模式。 |

**本次界面改动：** BacktestView 增加正式 V2 工作台与策略资产管理入口，并明确自身是 V1 兼容/实验页面；StrategyV2WorkbenchView 增加六步流程和当前单券能力边界；PaperLiveView 增加四步流程，将后台 Worker 启动与真实扫描回执分开显示。未运行前端 build/浏览器冒烟。

**最近提交：** `3970c204e45e1b2b440cae285826bad8d8a3f6b1`（回测/Paper 工作流程界面增量；未运行前端构建）。


### 30.5 V2 多标的回测审计与安全门禁

- 新增设计文档：`docs/strategy-v2/multi-symbol-backtest-design.md`，定义固定池首期范围、universe snapshot、批量 PIT 预检、跨标的时间戳批处理、组合风险资金分配、per-symbol next-bar、组合 equity snapshot、FIFO/恢复和报告验收。
- 当前代码证据：`BacktestSubmissionService.enqueue()` 只规范化单个 `code`；`BacktestRunService.run()` 只构建单个代码上下文并校验全局时间递增；`BacktestRunner.run()` 明确拒绝多个 symbol。不得只删除 Runner guard。
- 当前任务状态：ST-08 继续“进行中”；V2 UI 保持单券模式并显示限制。先实现 PIT Builder 多代码输入，再改 Runner 时间戳批处理，最后扩展 API/UI。

**最近提交：** `a1cd07adf8fecb3a7cea2b94e3d87376f37eb076`（V2 多标的回测安全设计；明确保留单券门禁）。


**ST-08 Builder 阶段增量：** 新增 V1BacktestContextBuilder.build_many()，在不修改现有单标的 build() 行为的前提下，按代码构建 PIT 上下文、稳定排序并建立 (symbol, timestamp) future-Bar 索引；新增测试覆盖双标的合并与空池/重复/非法/超10只拒绝。该提交不解除 BacktestRunner 单 symbol 限制，尚未执行 pytest。

**最近提交：** `0d0612ebb6ace289e8ac1e57e6e37e88fcfb45a0`（V1 PIT Builder 固定池 build_many 初始实现；新增测试源码尚未执行）。


**ST-01/ST-02 扫描报告修正：** 将文件 schema/AST 错误、数据库身份冲突、数据库读取异常、数据库不存在分别分类；避免把合法策略文件的类型冲突误报为 JSON 格式错误，也避免把 DB 故障误报为策略文件损坏。UI 同步显示身份冲突与 DB 错误，只有 ready 状态允许确认导入。

**最近提交：** `1cb6b2cf2129992847f0b3531e9657eb5a54d20a`（策略导入扫描错误分类与 UI 状态修正；未执行后端/前端测试）。


**ST-09 全仓入口盘点增量：** 进一步发现 DetailView、TradeView、RiskAdvisorView 仍有旧 BondPicker 或裸六位代码输入；本次已改为 ConvertibleBondSelector 单选模式。TradeView 默认只展示在市档案，RiskAdvisorView/DetailView 保留档案搜索语义。仍需继续检查未枚举的嵌套组件、弹窗和命令面板。


**ST-09 补充：** BacktestView 的“传统超跌反弹”组合实验也存在独立的原生多选下拉，本次已替换为 ConvertibleBondSelector 多选模式，并明确提示当前固定池并非历史动态选债，不能声称无幸存者偏差。


**ST-09 嵌套组件盘点增量：** 将 PriceStructure 的债券分析输入改为共享选择器（股票模式仍保留股票代码输入），并将 StrategyRegressionPanel 的单债回归下拉改为共享选择器。RiskCandidates 的“名称或代码”是候选列表搜索过滤器，不是标的提交字段，保留为文本过滤。

**最近提交：** `4b1c3d3a5e8ca67a61e7195a7f36ecdf37f9ca09`（统一债券输入扩展到详情、交易、风控、价格结构与历史回归；股票分析输入保留股票代码模式）。


**ST-03 API 验收补充：** 抽取固定策略数据目录/数据库路径解析函数，新增路由层测试覆盖扫描不创建数据库、确认参数、路径穿越拒绝、确认导入复用版本化 importer、扫描差异不写库。测试源码已提交，尚未执行。

**最近提交：** `ff2669677d6bc63fc248c40cee259225f39f1a28`（策略文件扫描/导入 API 路由测试）。


**ST-08 Runner 索引阶段增量：** BacktestRunner 增加可选的 (symbol, signal_bar_timestamp) future-Bar 索引，并由 BacktestRunService 传递 Builder 的 per-symbol 索引；旧单券映射仍兼容。现有 Runner 多 symbol 拒绝门禁未移除，时间戳批处理/组合风险尚未实现。

**最近提交：** `d91a10d1d3a2fccb6f060a3907e37d5fdf64f218`（Runner 使用按 symbol/time 的 next-Bar 索引，仍保持单券门禁）。


**ST-10 安全边界修正：** 统一选择器新增可隐藏档案状态切换的配置；TradeView 实际交易入口强制只展示在市可转债，避免用户切换到退市档案后误选下单。Paper 手动选券在代码清空或选中无本地行情价的档案时清空旧限价/止损，避免沿用上一只债券的价格。

**最近提交：** `66c5d09abbda011a620f8ce9480e6e00c1446c29`（实盘交易选券仅允许在市档案；Paper 选券切换时重置旧价格）。


**ST-09 Backtest 多选入口补全：** BacktestView 的 Fusion 组合回测与策略库多债券实验仍有两个原生 el-select 多选，本次改为 ConvertibleBondSelector。BacktestUniversePicker 增加外部初始选项合并和对外部自选代码补齐档案名称，避免载入自选池后标签只显示裸代码。

**最近提交：** `3fa048d7164435d31a021d3a70381151facfce45`（BacktestView 所有发现的单选/多选债券输入改为统一选择器入口；档案状态字段兼容外部选项类型）。

**全仓入口盘点阶段结果：** 已逐页检查 frontend/src/views 下 21 个 Vue 页面，并逐组件检查 frontend/src/components 与 strategy-v2 模块中的 Vue 组件。已发现并迁移的可转债入口包括 BacktestView（单券、Fusion组合、传统超跌反弹组合、策略库多选）、PaperLiveView 手动模拟委托、StrategyV2Workbench 历史预检、TradeView 实际交易、DetailView、RiskAdvisorView、PriceStructure（仅债券模式）、StrategyRegressionPanel。RiskCandidates 的名称/代码字段是候选过滤文本框，不作为提交标的；PriceStructure 股票模式仍保留股票代码输入。未发现其他需要迁移的转债多选输入。此盘点基于当前 Vue 文件，不等同于运行时全量交互验收。


### 30.6 动态标的池历史数据防未来污染

审计发现 V1 DynamicBacktestPoolService 虽按历史日读取 daily_bar/market_tick，但候选的 rating、issue_scale、listing/delist/expire 等字段直接来自当前可变 bond_profile；对历史日期回算会使用当前档案，存在历史数据穿越。已改为仅使用 bond_profile_history 中 observed_at 不晚于目标日期的最近版本；缺少历史观测档案时计入 profile unknown 并阻断完整快照，不回退当前档案。动态池每日快照写入改为不可覆盖：相同内容幂等，不同内容冲突。


**ST-12 动态池验证补充：** 动态池候选查询现在从历史档案观测表取 as-of profile；同日动态池快照改为内容幂等且禁止覆盖；新增测试覆盖档案版本按日变化、缺历史档案 fail-closed、快照幂等与冲突。测试源码已提交，未执行。

**动态池测试修正：** 历史评级版本测试分别用 AAA/AA 条件验证 11-18 与 11-19 的可见版本，避免从未入选候选的 metrics 字典读取数据。

**动态池历史档案边界补充：** 历史候选代码集合同时纳入当前档案目录与已观测历史档案目录；listing/delist/expiry 日期必须是可解析 ISO 日期，缺失或格式错误时 fail-closed，不以字符串比较猜测生命周期。

**动态池生命周期校验补充：** listing_date 与 expire_date 均为历史成员资格必需字段；缺少任一字段或日期格式错误时将档案计入 unknown 并阻断完整快照。

**动态档案时间戳格式修正：** bond_profile_history.observed_at 由现有 repository 使用 ISO 的 T 分隔格式；历史查询改为比较日期前缀并以 SQLite datetime() 排序，测试夹具改用真实 T 格式，避免用空格格式的测试数据掩盖历史档案被错误过滤的问题。


**ST-12 UI 安全提示：** 所有多选回测入口统一显示固定成员语义提示：即使选择动态池的当前预览，也只冻结为本次固定池，不会自动逐历史交易日重算；历史动态选债需要逐日 PIT 快照，缺失必须阻断。

**历史状态回归夹具修正：** 110004 当前 bond_profile 状态为 delisted，但 2026-11-18 的历史 profile version 状态设为 active、delist_date 为 11-20，验证动态池按历史观测版本而非当前状态判断历史在市成员。

**最近提交：** `44699c4f09e810146daf94be80b0d056d36f1319`（历史动态池使用 profile history as-of 日期，快照不可覆盖；补充历史评级/状态回归测试）。

**当前开发基线：** `af4aba24337973db156c7f40059eec294e945647`。本轮只读审计与增量提交均在 main，Actions 不触发；本地测试仍待用户运行。

**ST-08 元数据措辞修正：** build_many 的 provenance 明确标记组合风险状态“需要由 Runner 提供”，不提前声称多标的 Runner/组合账本已实现。


### 30.7 本地定向验收命令（尚未执行）

在 Windows PowerShell 项目根目录运行：

```powershell
python -m pytest -q `
  tests/test_strategy_data_file_scan.py `
  tests/test_strategy_data_file_import_api.py `
  tests/strategy_v2/test_v1_backtest_context_builder.py `
  tests/strategy_v2/test_backtest_runner.py `
  tests/test_dynamic_backtest_pool_service.py `
  tests/test_dynamic_backtest_universe.py
```

前端构建：

```powershell
cd frontend
pnpm run build
```

若定向测试通过，再安排后端全量 pytest、前端关键页面冒烟、Paper FIFO/并发/重启恢复回归。上述命令未由助手执行；不得以 GitHub Actions 状态替代本地验收。

**当前未完成门禁：** V2 多标的 Runner 时间戳批处理/组合资金分配/FIFO/恢复；历史逐日动态池快照与回测 Run 的集成；Paper Worker heartbeat/扫描回执/异常状态全生命周期；Backtest/Paper 页面完整交互验收。

**动态池数据质量补充：** 数值筛选字段拒绝 NaN/Infinity，计入 unknown，不允许非有限数通过 min/max 比较后进入快照。

**动态池非有限数回归：** 新增 Infinity 金额输入测试，验证其被标记 unknown 且阻止快照，不会因浮点比较语义进入成员池。

**当前 main 代码基线：** `3bd0c5a1ff50a732672a28afe8b9c8072fd01833`。本轮提交未触发 GitHub Actions，未执行 pytest 或前端 build；待本地验收命令结果回传后继续修复并推进多标的 Runner。


## 2026-12-23 四项未完成主线状态确认

本次按用户确认的状态维护，不将代码已提交或静态审查误记为验收通过：

| 任务 | 当前状态 | 关闭门禁 |
|---|---|---|
| V2 多标的组合 Runner | 进行中 | 完成同一 timestamp 批处理、同一 pre-trade portfolio snapshot、组合级资金分配、逐标的下一根 Bar、单 timestamp equity snapshot；补齐多标的 FIFO/部分成交/撤单/并发/幂等/崩溃恢复测试。未通过前保留 Runner 单标的 guard。 |
| 历史逐日动态选债接入回测 | 未完成 | 以每个历史交易日的 PIT 动态成员快照驱动候选池；快照必须不可变、带来源/过滤条件/摘要；缺失任一必需交易日快照或历史档案证据时 fail-closed，禁止使用当前动态池预览或当前 profile 回填历史。 |
| Paper Worker 生命周期和恢复验收 | 未完成 | 完成 Worker caller/stop hook 清单、启动回滚和停止异常隔离、heartbeat/lease/checkpoint、停止超时、数据同步 watermark、订单/Fill/资金冻结/FIFO 对账及重启恢复故障矩阵；有真实定向回归和本地运行证据。 |
| 完整 Backtest/Paper 页面重构 | 未完成 | Backtest 页面覆盖配置→策略/版本→标的池→日期/资金/成本→预检→运行→报告/归因/复盘；Paper 页面覆盖 Worker/行情/扫描/信号/风控/订单/成交/账本/复盘的可观测生命周期。所有状态由真实 API 驱动，不能以 Worker running 代替策略扫描/执行成功。 |

### 本轮执行约束与证据

- 当前 main 基线：`42f376c791881a4f2e50920b21613cbbb816a7a6`（V2 Runner timestamp-batch scaffold + decision/execution separation + multi-symbol guard regression case）。
- 多标的设计基准：`docs/strategy-v2/multi-symbol-backtest-design.md`。该设计明确首期只做固定池组合回测；历史动态池、横截面 Top-N、混合周期不混入首期。
- 当前 `V1BacktestContextBuilder.build_many()` 仅完成多标的 PIT 输入组装；`BacktestRunner.run()` 仍拒绝多 symbol。不得删除该 guard，也不得将多标的结果按独立账户收益相加。
- 动态池 PIT profile 历史读取与不可覆盖快照已实现，但尚未把逐日快照绑定到 V2 Run 的逐日/逐 Bar candidate universe；此项继续保持未完成。
- Paper Worker 及页面已有部分流程提示和扫描回执区分，但尚无完整 Worker 恢复/账本对账证据，页面也未达到完整流程重构标准。
- 本次仅更新任务跟踪，不运行 pytest、前端 build 或 GitHub Actions；不触发收费 workflow。

### 下一步固定顺序

1. 先完成 V2 Runner 的 timestamp-batch 纯决策阶段抽取，并证明单标的输出 parity；在此之前不接入多标的提交 API。
2. 实现组合级 mark collection、风险/资金 allocation、订单执行和单 timestamp equity snapshot；随后补 ledger/FIFO/并发/恢复测试。
3. 将不可变的逐日 PIT 动态池快照接入 Run 的历史候选集；缺快照阻断，不回退当前成员。
4. 按 `docs/P0_04_WORKER_LIFECYCLE_AUDIT.md` 和 `docs/P0_03_P0_04_IMPLEMENTATION_SPEC.md` 逐项实现 Paper Worker 生命周期与恢复门禁。
5. 最后完成 Backtest/Paper 页面完整流程重构，并以真实 API 契约和本地 Windows 验收关闭。



### V2 Runner 阶段 1 增量：时间戳批次边界（静态提交，待本地验收）

- 新增 `BacktestTimestampBatch` 与纯函数 `_group_contexts_by_timestamp()`，按 `bar_timestamp` 分组、组内按 symbol 稳定排序，并在组装阶段拒绝重复 `(symbol, bar_timestamp)`。
- `BacktestRunner.run()` 现在先构造 canonical timestamp batches，再按原来的 `(bar_timestamp, symbol)` 顺序展平执行。对当前合法单券输入，执行顺序与旧实现一致；单标的 guard 保持不变。
- 新增测试：相同 timestamp 的多 symbol 被放入同一 batch、batch 顺序确定、展平顺序稳定、重复 symbol/bar identity 被拒绝；另验证多标的 Runner 在读取快照/创建账户前仍明确拒绝执行。
- **边界声明：** 这是时间戳批处理的安全结构入口，不是多标的组合执行完成。现有执行主体仍逐 context 更新账本/风险/权益快照；多标的 guard 不得删除。下一增量必须把决策评估与成交副作用分离，确保一个 timestamp 的所有标的先共享同一 pre-trade portfolio snapshot，再进入组合资金分配与执行。
- 本轮没有运行 pytest 或 build；单券 parity 仍待 Windows 本地定向测试证明。新增本地命令见本节下一次验收清单。


### V2 Runner 阶段 1 追加：决策评估与执行副作用分离

本轮继续在 main 实施，静态代码改动如下：

- `UnifiedExecutionEngine.evaluate_context()`：将 prepared DecisionContext 的参与率风险上下文规范化后调用 StrategyRuntime，返回规范化上下文和 DecisionResult；该阶段不提交订单、不记录 Fill。
- `UnifiedExecutionEngine.execute_decision()`：接收已计算的 DecisionResult，负责订单冲突处理、撤单、资金预留、订单提交和下一根 Bar 成交。
- 兼容方法 `process_bar()` 保留原有 API，内部按 evaluate_context → execute_decision 调用，Paper/其他旧调用方不需要立即迁移。
- `BacktestRunner` 改为显式调用 evaluate_context 与 execute_decision。单券路径仍按每个 Bar 先评估、再执行；未来 timestamp batch 可以先评估整批 contexts，再统一分配数量和执行。
- timestamp batch grouping 和决策/执行分离尚未证明单券结果 parity；必须由本地测试验证后才能继续打开多标的执行。

**当前阶段判定：** 阶段 1 的结构拆分进行中，尚未完成组合级 batch evaluation。当前多标的拒绝 guard 保持有效；V2 Submission/API 仍不得接受固定多券 universe。

**本地验收（Windows PowerShell，在项目根目录执行）：**

```powershell
python -m pytest -q tests/strategy_v2/test_backtest_runner.py tests/strategy_v2/test_v1_backtest_context_builder.py
```

此后再执行完整 V2 Backtest、Paper ledger/FIFO/并发恢复测试。前端 build 暂不属于本阶段。以上命令未由助手执行；当前没有测试通过结论。


### V2 Runner 阶段 1 追加：统一 timestamp decision batch 入口（静态提交，待本机验收）

本轮 main 增量：

- `UnifiedExecutionEngine.evaluate_batch()` 新增确定性批量决策入口：拒绝空批次、混合 bar_timestamp、混合 as_of、run/snapshot/timeframe/execution_mode/account_id 不一致、可用资金或执行前账户快照不一致，以及重复 symbol。
- 批次按 symbol 稳定排序后调用既有 `evaluate_context()`，返回每个成员的 prepared context + DecisionResult。该入口不调用订单提交、资金预留、撤单或 Fill 写入。
- `BacktestRunner` 当前单券路径已改为调用 `evaluate_batch((execution_context,))`，因此合法单券输入仍是一元素批次；多标的 guard 保持不变。
- 新增单条 batch 与 scalar evaluate 结果相同、批次稳定排序、混合时间戳和重复 symbol 拒绝测试。

**重要边界：** 当前 Runner 仍逐 context 准备账户状态、记录 equity/account snapshot 并执行订单；本轮尚未实现一个 timestamp 的所有 symbol 共享同一份 pre-trade portfolio snapshot，也没有批次级统一风险分配/执行事务。因此阶段 1 仍为进行中，不能宣称批量决策与单券端到端 parity 已验收。另需处理 `StrategyRuntime.evaluate()` 对 Bar signal state 的持久化推进，明确批次评估失败/重试时的幂等与恢复规则。

**下一增量：** 抽取单 timestamp 的 mark collection 与 pre-trade snapshot builder；先在单券路径把“准备批次→evaluate_batch→execute”分层，确保一元素批次与既有逐 Bar 行为一致；补 decision/order/fill/cash/frozen cash/FIFO/equity/report 的基准 parity 证据后，再开放多 symbol batch preparation。

### 策略前端深度审计：重复入口与 V1 退役规格

新增 `docs/strategy-v2/frontend-consolidation-audit.md`，记录路由、页面职责、重复功能、数据源冲突、目标导航、V1 删除门禁和 FE-01 至 FE-07 任务。

核心审计结论：

- `/backtest` 的 `BacktestView.vue` 同时承载多个 V1 单券/组合/日内/融合/实验回测模式，并调用多套旧 API；不能再作为正式策略定义/运行主入口。
- `/strategy-assets` 的 `StrategyAssetManagementView.vue` 应成为唯一正式策略定义、版本、套餐和数据文件导入入口。
- `/strategy-runtime` 的 `StrategyV2WorkbenchView.vue` 应成为唯一正式 V2 运行/报告/复盘入口；目前后端仍单券，页面需保留能力提示。
- `/paper-live` 仍混合 Fusion 自动 Paper 与 Manual Paper API；在 V2 Worker、账本、恢复验收前不能直接删除或把旧状态伪装成 V2。
- `/strategy-v2`、`/strategy-center`、`/strategy-combinations`、`/strategy-selection` 应保留为兼容 redirect，不应作为重复一级导航。
- 先完成前端 route/component/API/DB lineage 依赖清单，再隐藏旧导航、只读归档、验证无调用，最后分批删除 V1 组件；本轮未删除页面、接口或历史数据。

前端任务状态：
- FE-01 路由/菜单/组件/API 全量依赖清单：进行中（已完成核心策略页面首轮审查，其他研究/监控/闭环页面仍需逐一读取）。
- FE-02 正式策略定义入口收敛：未开始。
- FE-03 正式回测入口与 V1 只读归档：未开始。
- FE-04 研究/监控/闭环/回归面板合并：未开始。
- FE-05 Paper 页面重构：未开始，等待 Worker/账本门禁。
- FE-06 API client/DTO/状态统一：未开始。
- FE-07 无引用 V1 组件清理：未开始。

本轮没有运行 pytest、前端 build 或 GitHub Actions。Windows 本机定向验收仍需用户执行并回传日志。


### 2026-12-23 FeatureSpec 预热与买入预算 Decimal 修复（待本机验收）

- 修复 FeatureSpec 预热契约：新增 warmup_required 明确区分源行情字段与计算特征。原始 OHLCV 多周期字段允许 warmup_bars=0 且必须显式 warmup_required=False；计算型特征仍要求正整数预热；负数、bool、非整数及契约矛盾均拒绝。
- 修复 BacktestRunner._buy_sizing() 的类型边界：预算输入统一规范化为 Decimal；持仓均价、止损价、已占风险、剩余风险、仓位上限、冻结资金和可用现金全部使用 Decimal 运算；非 Mapping 账户/持仓和非法持仓数据 fail-closed。
- 新增回归覆盖：原始字段零预热、计算指标正预热、负数/bool/计算指标零预热拒绝；无持仓/已有持仓、冻结资金、现金上限、仓位上限和非法账户/持仓输入。
- 未修改 Runner 的信号评估、订单提交、成交 Bar 选择和 FIFO 执行顺序；仍需本机测试验证行为与数值结果。多标的 guard 保持不变，时间戳批处理仍未达到统一账户快照/组合执行。
- 前端 pnpm run build：用户已提供成功日志（2369 modules transformed，14.48s）。后端 pytest：用户此前提供 12 failed 的日志，本次修复尚未由用户重新运行。
- 本轮未运行 pytest、前端 build 或 GitHub Actions。
- 下一步：用户 Windows 本地定向测试通过后，继续单券端到端 parity（decisions/traces/orders/fills/cash/frozen cash/FIFO/equity/report），再抽取真正 timestamp prepare/evaluate/execute；在组合账本门禁通过前保留多标的拒绝。


### 2026-12-23 单券 Parity 与 Timestamp Batch 严格门禁

**规格更新：** `docs/strategy-v2/multi-symbol-backtest-design.md` 第 11 节（提交 `723a422c7c219637c146f68f2e9c1a756201d610`）。

**当前代码审计结论：**
- timestamp grouping 已存在，但 Runner 仍将 batch 展平后逐 context 执行。
- Runner 每个 context 独立读取账户、更新 Mark、写 equity snapshot、构建账户快照并立即 evaluate/execute；同一 timestamp 的多个 symbol 尚未共享唯一 pre-trade snapshot。
- `evaluate_batch()` 仍是输入校验/排序/逐项 runtime.evaluate wrapper，没有组合资金分配；runtime signal state 的批次失败与重试语义未解决。
- 顺序排序不能消除资金分配的先后偏差；当前订单执行仍逐 symbol 发生。
- 多标的 guard 保持，不得删除。

| 子任务 | 状态 | 关闭条件 |
|---|---|---|
| 独立单券 scalar oracle | 未开始 | 恢复 timestamp batch 改造前的独立 scalar 执行路径；固定输入、策略快照和输出基准，不能用当前 Runner 自比。 |
| 单券完整 parity | 未开始 | 独立 DB/runtime 比较决策/证据/订单/成交/现金/冻结资金/FIFO/权益/报告指标，输出字段级 diff。 |
| 统一 Prepare 与 pre-trade snapshot | 未开始 | 每 timestamp 只读一次账户账本；全部 contexts 引用同一 snapshot hash；持仓 Mark 同 timestamp，缺失 fail-closed。 |
| 批量 Evaluate | 进行中（仅入口） | 纯决策无交易副作用；runtime 状态推进支持原子提交与幂等重试。 |
| 组合 Allocate | 未开始 | 风险与资金统一分配；优先级/tie-break 明确且版本化；原序/逆序/shuffle 输出一致。 |
| Execute/Commit | 未开始 | 账户级锁/CAS/事务；订单、冻结、Fill、FIFO 一致；每 timestamp 只写一份组合 equity snapshot。 |
| 组合账本、并发、恢复 | 未开始 | 真实 DB 测试覆盖资金竞争、部分成交/撤单竞态、重复 Bar、关键阶段崩溃与重启对账。 |
| 移除多标的 guard | 禁止启动 | 上述单券 parity 与所有组合账本/并发/恢复门禁全部通过后再评审。 |

**下一步固定顺序：** 独立 scalar oracle → 单券完整 parity → Prepare → Evaluate → Allocate → Execute/Commit → 组合账本/FIFO → 并发/恢复 → 最后评估 guard。

本次只完成代码审计与详细规格补充，不宣称 parity 或真正 timestamp batch 已实现/验收。未运行 pytest、前端 build 或 GitHub Actions；后续只在 main 修改，Windows 本地验收由用户执行并回传日志。


### 2026-12-23 本机回归：止损原因码被紧急绕过路径覆盖

**用户本机结果：** `test_backtest_runner.py` + `test_v1_backtest_context_builder.py`：45 passed、1 failed。失败为 `test_runner_derives_stop_trigger_from_paper_position_not_context_risk`，预期 `MAX_TRADE_LOSS_EXIT`，实际 `RISK_EMERGENCY_EXIT_FEATURE_BYPASS`。

**根因：** `StrategyRuntime.evaluate()` 在任何特征质量/时间戳校验前，只要 `position_quantity > 0` 且 `stop_triggered=True` 就立即返回 `RISK_EMERGENCY_EXIT_FEATURE_BYPASS`。这使可信、完整的 completed-Bar 特征也绕过了原生风险评估，覆盖了规范的 `MAX_TRADE_LOSS_EXIT` 原因码。后续 risk-policy emergency bypass 也没有限制在特征快照不可用的场景。

**修复提交：** `ae9b5218e56baab5a49302b0af51f7732f6a3ef6`。
- 在 `decision_runtime.py` 统一判定特征快照是否可信：completed Bar、fresh、valid/partial、warmup、source/source_revision/price_basis、timeframe、bar_timestamp、as_of。
- 只有特征快照不可用时，才允许 emergency feature bypass；可信快照继续走原生决策路径，保留 `MAX_TRADE_LOSS_EXIT` 的规范原因码和证据。
- 保留缺失/陈旧/无效特征下的紧急退出能力，避免为修复原因码而削弱风险降低通道。

**验收状态：** 代码已提交；未运行测试。等待用户重跑定向 pytest，重点确认本次失败用例和 `test_trusted_emergency_exit_bypasses_missing_or_stale_market_features` 均通过。

### 2026-12-23 独立 Scalar Reference 恢复（静态提交，待本地验收）

**恢复依据：**
- 已定位 timestamp-batch 改造前的历史实现：`backend/strategy_v2/application/backtest_runner.py`，基线提交 `8115d03427da64f1561508d0d40688c32d4dba9d`，源文件 blob `23fc6b071739dba09f9781236f8e91d292d08ab4`。
- 历史 Runner 的核心执行循环逐 Bar 调用 `UnifiedExecutionEngine.process_bar()`；当前 Runner 则显式走 `evaluate_batch() → execute_decision()`。该历史调用路径可作为独立 scalar orchestration 的恢复依据。
- 新增 `tests/strategy_v2/scalar_reference_runner.py`，恢复历史 Runner 实现并命名为 `ScalarReferenceBacktestRunner`。不继承、不导入当前 `BacktestRunner`，不调用 timestamp batch API。
- 为避免把已修复的数值缺陷误当成 parity 差异，仅将当前已修复的 Decimal 版 `_buy_sizing()` 同步到 reference；逐 Bar 执行顺序、信号→执行时序和历史 Runner 的 report/ledger 组装流程保持历史版本。
- 新增 `test_scalar_reference_runner.py`，静态保护 reference 与当前 Runner 的类隔离，以及其逐 Bar `process_bar()` 调用路径。

**隔离要求与当前边界：**
- 该文件是测试专用的冻结 reference，不作为正式应用入口，不替换当前 Runner。
- 后续 parity harness 必须分别创建两套临时数据库、两套 repository graph 和两套独立 `StrategyRuntime`；两侧使用同一份只读输入包、相同 suite snapshot/hash、策略版本、contexts、行情及执行参数。禁止共享账户状态、DB 文件或 runtime 实例。
- Reference 允许复用确定性领域组件（StrategyRuntime、ExecutionModel、Repository 实现），但不得复用当前 Runner 的编排代码或用当前 Runner 生成 expected。
- 历史版本与当前版本在 FeatureSpec、Decimal sizing、紧急止损原因码等后续正确性修复上存在演进；本次只显式同步 Decimal sizing，运行 parity 前还需逐项审查这些差异，不能把差异自动解释为 batch 回归。
- 当前仅恢复了 scalar 执行器和独立性契约测试；固定输入包、独立 DB/runtime 双跑、八类输出规范化与字段级 diff 尚未实现。故 scalar oracle 状态为**部分完成**，单券完整 parity 仍未开始/未验收。

**本地验收（Windows PowerShell，项目根目录；助手未执行）：**

```powershell
python -m pytest -q tests/strategy_v2/test_scalar_reference_runner.py
```

该测试通过后，下一增量先建立固定输入包 schema/hash 与双数据库执行 fixture，再接入 decisions/evidence/orders/fills/cash/frozen/FIFO/equity/report 的字段级 parity diff。多标的 guard 保持不变。未运行 pytest、前端 build 或 GitHub Actions。

**Scalar oracle 深化：历史执行引擎独立恢复**
- 静态复核发现仅复制旧 Runner 仍会经当前 `UnifiedExecutionEngine.process_bar()` 委托到当前 `evaluate_context()/execute_decision()`，这不足以恢复真正独立的旧执行路径。
- 已进一步从相同历史基线 `8115d03427da64f1561508d0d40688c32d4dba9d` 恢复 `UnifiedExecutionEngine`，新增 `tests/strategy_v2/scalar_reference_engine.py` 并重命名为 `ScalarReferenceExecutionEngine`；其 `process_bar()` 保留历史的直接 `StrategyRuntime.evaluate()` → 订单冲突/预留/执行流程，不调用当前拆分方法。
- `ScalarReferenceBacktestRunner` 已改为实例化该历史引擎。Runner 与 Engine 均为测试专用副本，当前应用 Runner/Engine 不被引用；StrategyRuntime、ExecutionModel、Repository 和数据库驱动仍作为底层确定性依赖共享代码，但每次 parity 执行必须分别实例化并使用不同 DB/runtime。
- 独立性契约测试已增强：检查 Runner 与 Engine 均非当前类子类，Runner 逐 Bar 调用历史 engine，历史 engine 直接调用 runtime.evaluate，且 reference 模块不导入当前 Runner/Engine。
- **重要限制：** 当前恢复的是 timestamp-batch / evaluate-execute 拆分前的编排与执行引擎；StrategyRuntime 和 ExecutionModel 使用当前版本，因此在真正双跑前仍需盘点这两个依赖从历史基线至今的行为变化，并将必要的安全修复显式纳入两侧。尚未生成固定输入基准或 parity diff。
**Reference 包导入与类型隔离修正：**
- 为适配当前测试目录不是 Python package 的布局，reference Runner 使用 pytest 将测试目录加入 import path 后的模块导入（`from scalar_reference_engine import ...`），避免依赖不存在的 `tests/__init__.py`。
- 历史引擎中的 EngineResult 与 Adapter 类型注解统一重命名为 ScalarReferenceEngineResult / ScalarReferenceExecutionEngine，避免测试 reference 与正式引擎类型混淆。
- 修复 reference Runner 模块文档字符串的换行格式。

**Scalar engine 类型名静态复核：** 修正历史 EngineResult 重命名时产生的重复前缀，所有返回值与 Adapter 注解统一使用 `ScalarReferenceEngineResult`；未执行测试。


**Scalar reference 双层基线身份补充：** 测试现同时断言 Runner 与 Engine 的历史基线提交相同，并检查 Runner 构造函数实际实例化 `ScalarReferenceExecutionEngine`；engine 内部历史直接 `runtime.evaluate()` 路径由独立契约测试保护。未执行测试。


---

## 30. 创业板指数市场趋势风控师（RISK-MARKET-TREND）

**需求来源：** 用户确认主周期为 15 分钟，日线过滤启用。详细规格见 `docs/MARKET_TREND_RISK_SPEC.md`（提交 `8108f7e83af059ff15658992a499b9587872f053`）。

**定位：** 15 分钟 MACD(12,26,9) 产生市场 BUY/HOLD/EXIT 趋势信号；日线 MACD 只过滤新增开仓。BUY 是市场许可，不是直接下单；EXIT 是市场退出提醒，实际卖出必须基于指定账本的真实持仓和风险降低通道。不得新建平行风险引擎，不得绕过 P4 统一 RiskAssessment/ExecutionGuard。

### 30.1 子任务与状态

| ID | 任务 | 状态 | 依赖 / 验收要求 | 下一步 |
|---|---|---|---|---|
| MT-00 | Scalar Reference 独立基准本地验收 | 部分通过 | 当前 main 已恢复独立 Runner/Engine，但用户本机测试尚无结果；先运行 `python -m pytest -q tests/strategy_v2/test_scalar_reference_runner.py`，失败先修复。不得以静态检查替代 | 等待用户回传完整日志 |
| MT-01 | 创业板指数 Provider 能力审计 | 审计中（发现阻断项） | 审计指数代码映射、日线/15m历史覆盖、实时性、分页/限流、数据修订、失败语义、Bar 完成标记、交易日历；形成真实调用链和契约测试。指数代码不得散落硬编码 | MT-00 通过后，依 P1-01 执行 |
| MT-02 | 日线/15m 时间对齐与 FeatureSpec | 未开始 | 复用 P1-04/P1-05；MACD(12,26,9) 两周期独立计算；冻结 EMA seed、warmup、histogram=2*(DIF-DEA)、as_of、Asia/Shanghai 交易日历和 UTC 持久化；禁止未完成 Bar/未来日线 | 依 MT-01 与 P0-06 |
| MT-03 | DailyTrendFilter | 未开始 | 日线最近已完成 Bar：DIF>DEA 且 histogram>0 才 BULLISH；NON_BULLISH/DATA_INVALID 均禁止新增风险；不得仅因日线转弱伪造 EXIT | 依 MT-02 |
| MT-04 | 15m MarketTrendEvaluator 与状态机 | 未开始 | BUY：前值 histogram<=0、当前>0 且 DIF>DEA>0、日线通过；HOLD：DIF>DEA 且 histogram>0；红柱缩短只提示动能减弱；EXIT：前值 DIF>DEA、当前 DIF<=DEA，且不受日线过滤屏蔽；同 Bar 幂等 | 依 MT-02/03 |
| MT-05 | 信号证据、规则版本与持久化审计 | 未开始 | 复用 P4-02 版本化规则文件/importer 和现有事件/快照仓储；先审计可复用表，P0-05/P0-06 前禁止 DDL；保存 Bar 时间、as_of、DIF/DEA/MACD、daily filter、数据质量、source revision、feature/rule hash | 依 P0-05/P0-06/P4-02 |
| MT-06 | 统一 RiskAssessment 接入 | 未开始 | BUY 许可进入选债/个券/账户风险门禁，不得直接下单；日线失败/数据异常阻止新增风险；EXIT 走风险降低通道并查询真实持仓/可卖数量；不得改变 Manual/Fusion/V1/V2/Live 账本语义 | 依 P0-03/P0-06/P4-03/P4-04 |
| MT-07 | 风控中心显著展示 | 未开始 | 展示市场状态、日线过滤、15m指标、Bar完成时间、数据质量、规则版本；区分市场信号/账户阻断/委托/成交；前端不得重算 MACD | 依 MT-03 至 MT-06 |
| MT-08 | 回放、并发、恢复和 Windows 验收 | 未开始 | 覆盖金叉/死叉边界、未完成Bar、日线未完成、未来数据、数据缺失/过期、同Bar重复、Worker重启、Paper退出和部分成交；用户本地 Windows 回归通过并保存日志 | 依全部前置任务 |

### 30.2 不可变业务规则

1. 日线过滤：最近已完成日线 DIF>DEA 且 histogram>0。
2. 15m BUY：前一根 histogram<=0、当前>0，且当前 DIF>DEA>0，并且日线通过。
3. 15m HOLD：DIF>DEA 且 histogram>0；红柱缩短只发提示。
4. 15m EXIT：前一根 DIF>DEA，当前 DIF<=DEA；日线状态不能抑制 EXIT。
5. 数据缺失/过期/冲突/预热不足时为 DATA_INVALID，不等同 BEARISH；禁止新增风险。
6. BUY 不等于订单；EXIT 不等于成交；市场状态不得覆盖个券止损和账户风险。
7. 首阶段 OBSERVE_ONLY；未通过统一风控、账本、并发及恢复门禁不得启用自动下单。
8. MACD 指标口径、指数映射、数据新鲜度和规则版本须通过现有数据/规则治理流程管理，不允许只改代码常量。

### 30.4 2026-12-24 本地验收与 Provider 静态审计补充

**Scalar Reference 用户本地结果：**
- 命令：`python -m pytest -q tests/strategy_v2/test_scalar_reference_runner.py`
- 结果：`4 passed`（用户在 Windows PowerShell / E:\\stock-analysis 执行）。
- MT-00 更新为“基础契约测试通过；完整独立基准仍未验收”。不得将 4 项契约测试解释为固定输入包、双 DB/Runtime 或字段级 Parity 已通过。

**MT-01 Provider 静态审计发现（基于 main 当前代码）：**
1. Provider 注册表已有 EastMoney/Sina/Tencent，能力声明允许 asset=index、15m、daily；EastMoney 每次请求上限声明 5000 根，历史窗口走日期参数，1m 走近期 trends。该能力声明明确是 static_code、not_runtime_verified，不能证明实时可用或历史覆盖。
2. EastMoney 低层 `minute_window(asset, symbol, period_min, beg, end)` 可将 15 分钟周期传入 K 线接口；`daily(symbol, asset, bars)` 可请求日线。代码路径上具备初步调用能力，但尚无创业板指数运行时数据证据。
3. `_secid()` 对 399006 这类 3 开头代码映射到深市市场前缀，符合需要进一步验证的预期；不得仅凭字符串规则就视为指数映射已验收。
4. 当前活跃的指数日线路径不是 `AkShareDailyProvider.fetch_index_daily()`：`stock_analysis.bonds.fetch_index_daily(code)` 走 `IndexDailyHistoryService`，代码参数贯穿分页、仓储和 Provider fallback；其中 AkShare 的无参 `fetch_index_daily()` 固定 `sh000001`，但当前该 AkShare adapter 并未装入指数历史 fallback 链，不能误判为创业板活跃路径，也不应被新功能复用。
5. `DailyMarketDataService.fetch_index_daily()` 的旧式缓存键固定为 `index_sh000001` 且无 code 参数；目前创业板实现应走 `bonds.fetch_index_daily(code)`，不得误用这个旧 helper。若后续复用，先改成 code-scoped cache key。
6. 活跃 `IndexDailyHistoryService` 使用 `fetch_eastmoney(code,beg,end)`，并按顺序 fallback 到 Sina/Tencent；调用处用 `_index_secid(code)`，对 399006 映射为 `0.399006`，Sina/Tencent 使用 `sz399006`。代码静态路径正确，但尚未用 mock 契约测试和本机运行时行情证明响应字段、历史覆盖及 fallback 实际可用。
7. Provider capability 明确 `completed_bar_status="not_provided"`；Canonical adapter 虽把 OHLCV 包装成 `DataQuality(status="complete")`，同时 warning 明确 source timestamp / bar completion 未提供，且 `MarketBar.completed=None`。对交易信号而言不能把 OHLCV 结构完整误当作 K 线已完成。必须增加可信完成状态判定（基于交易日历+当前交易所时间+bar_end 语义，或其他有证据的数据源字段），未知时禁止新 BUY。
8. canonical MarketBar 目前保留 Asia/Shanghai、bar_end、source_timestamp=None、ingested_at=None、source_version 可空；市场风控事件需要补齐来源修订/抓取时间/质量证据，或在上层明确将缺失信息标为 unknown，不可伪造。
9. 已有共享 MACD 纯函数 `domains.market.indicator_math.macd_values` 与 pandas facade `domains.market.indicators.macd`，默认 12/26/9，hist=2*(DIF-DEA)，EMA 使用 pandas-compatible adjust=False；但 warmup 参数默认 0。实现前须核对现有 FeatureSpec 对 raw/indicator warmup 的规则，明确 risk 专用 FeatureSpec，不能直接假定预热充足。

**MT-01 当前结论：** 活跃指数历史路径具备按代码取数及多源 fallback 的静态实现，399006 的代码映射路径可追踪；但 15m/日线运行时覆盖、完成 Bar 语义和数据质量仍未通过验收。另有旧式 AkShare/CSV helper 固定上证指数，必须避免误用。下一步完成 Composition Root / provider callable / repository 的完整映射和 Mock 契约测试，再进行本地运行时验证。暂不开发交易信号，不进行 DB DDL。
11. `fetch_index_kline_initial_page` 对 15/30/60 周期当前以 5m 数据重采样构造首屏；而直接 15m 历史链可单独抓取。风控师应选定一个统一的 15m canonical source path（优先统一到持久化后的标准 15m Bar），不得把 UI 首屏临时重采样结果和后台信号引擎的另一条路径混用。
12. `_index_secid(code)` 当前仅特殊处理 000001，其余代码统一按深市前缀；对当前 399006 可得到预期 secid，但该规则对其他交易所指数并不通用。风控师必须通过正式 instrument mapping/显式 exchange 字段解析，不把该兼容函数推广为通用指数映射。
**MT-01 当前结论：** 部分代码能力存在，但创业板指数数据链路尚未通过；当前至少有指数日线硬编码上证、缓存键硬编码上证、完成 Bar 状态缺失三项阻断性问题。下一步先完成 Composition Root / provider callable / repository 的完整调用映射，再设计最小修复和运行时验证。暂不开发交易信号，不进行 DB DDL。

### 30.3 本轮已完成与未完成

- 已完成：在 main 新增详细需求规格 `docs/MARKET_TREND_RISK_SPEC.md`，提交 `8108f7e83af059ff15658992a499b9587872f053`。
- 已完成：本任务拆解及依赖门禁写入本跟踪文件。
- 未完成：Provider 审计、FeatureSpec、信号引擎、持久化、RiskAssessment 接入、UI 和测试。
- 未运行：pytest、前端 build、GitHub Actions；未执行数据库 DDL 或账本变更。
- 当前阻塞：MT-00 基础契约测试已由用户本地通过（4 passed），完整独立基准仍未验收；MT-01 Provider 运行时与完成 Bar 契约待验证；P0-05/P0-06 风控契约门禁仍未完成。


### 2026-12-24 MT-01 增量：未知 Provider 契约修复与 399006 分钟链路测试

- 用户本机 Provider 定向测试发现 get_market_data_provider_spec("unknown") 异常消息与既有测试正则不一致。已修复 backend/infrastructure/market_data/providers/registry.py，恢复稳定错误文本 unknown market-data provider capability: <name>；拒绝行为未改变。提交：d4e73074090de0b9849f94e5d38e63de2dbaa7ff。
- 继续核对创业板指数分钟入口：活跃兼容入口 stock_analysis.bonds.fetch_index_minute("399006", "15") 将指数代码转为 EastMoney secid 0.399006，分钟周期作为 15 传入，并以 ("index","399006","15") 写入累计存储；Sina/Tencent fallback 使用 sz399006。该映射目前来自兼容函数的代码前缀约定，仍不是正式 instrument mapping 契约。
- 新增应用兼容层契约测试：验证 399006 → EastMoney 0.399006、15m 周期和持久化 scope；验证 EastMoney 失败时 fallback 的 Sina symbol 为 sz399006。测试尚未由用户本地执行。
- 发现仍未解决的路径差异：后台可直接请求 15m；指数图表首屏 fetch_index_kline_initial_page 对 15/30/60 当前使用 5m 重采样；fetch_index_kline 同样由 5m 重采样。MT-01/02 必须统一后台信号与图表的 canonical 15m source，不能直接宣称已统一。
- 日线链路已有 IndexDailyHistoryService 按 code 分页和 EastMoney→Sina→Tencent fallback；399006 的 runtime Provider 请求、日线 symbol、历史覆盖及真实本机可用性仍待验证。
- Bar completion 仍未解决：canonical adapter 的 DataQuality(status="complete") 同时带有 source_timestamp_not_provided 与 bar_completion_not_provided warning，且 MarketBar.completed=None。结构完整不等于已收盘；当前不能据此放行风控 BUY。
- 本轮未运行 pytest、前端 build 或 GitHub Actions；未做数据库 DDL/账本修改。下一步：用户先重跑 Provider 定向测试与新增的 tests/test_bonds_application_facades.py；通过后继续统一 15m canonical path、明确 Bar completion 判定依赖和 FeatureSpec warmup 契约。

- 测试后续修订提交：b6db7bf900c1662af5f99fbdc86fa0cb5d8b4332；fallback 用例现验证 EastMoney→Sina（失败）→Tencent 成功的完整顺序，两个备用源均收到 sz399006 与 15 分钟参数。


### 2026-12-24 MT-01 测试断言修正

- 用户执行新增测试后发现 399006 15m 测试失败，原因是测试误假设 Provider 回调先于 accumulate_minute。实际生产调用契约是 accumulate_minute 先接收 fetch_window 回调，再由累计流程调用回调取数；因此先记录 persist 参数、再记录 EastMoney 参数才是正确顺序。
- 已仅修正测试断言顺序，未改生产代码。新提交：76f75e98b87d9cb19cde40d69612c23044edf10f。需用户本机重跑确认。

### 2026-12-24 MT-01 增量：指数图表统一读取原生分钟周期

- 用户本机执行 Provider 定向测试：54 passed，0 failed。覆盖 Provider capabilities、EastMoney、Provider contract、canonical adapter、market data contracts、指数日线历史/实时行情及 bonds application facades。该结果仅证明现有测试契约通过，不代表外部行情运行时可用。
- 静态审计确认指数图表首屏 fetch_index_kline_initial_page 和完整读取 fetch_index_kline 对 15/30/60 分钟均从 5m 重采样；而后台可直接调用 fetch_index_minute(code, period)。这会导致图表与后台 evaluator 可能使用不同的 Bar 聚合/修订路径。
- 已在 main 修正：15/30/60 分钟图表入口改为读取相同周期的原生持久化分钟 Bar，不再临时从 5m 重采样；首屏仍保留有限窗口分页。提交：564d30f4a0bae25b2c74c7aa66c9ec488e96fe7d。
- 新增两个 facade 回归用例，分别验证首屏与完整读取均将 period="15" 原样传给 fetch_index_minute，不降级为 5m。提交：badaeda264af89cdf552d019079a6c6d01b567ba。尚待用户本机执行。
- 重要限制：本次只统一了图表入口和后台可用的原生周期读取方式；尚未证明 Worker 实际消费同一 Repository/数据快照，也未解决 MarketBar.completed=None / Provider completion metadata 缺失。未知完成状态仍必须阻断 BUY。399006 正式 instrument mapping、日线真实覆盖和外部 Provider 运行时仍待验收。
- 本轮未运行 pytest、前端 build 或 GitHub Actions；未执行 DDL、账本写入或实盘操作。下一步继续审计交易时段 Bar 完成判定，不进入信号状态机。

### 2026-12-24 MT-01 增量：Bar 完成状态保守判定

- 复核发现 canonical legacy adapter 虽保留 MarketBar.completed=None，但 DataQuality.status 仍标记 complete，容易让调用方把 OHLCV 字段齐全误解为时间质量与收盘状态可信。
- 已将 legacy canonical Bar 的 quality.status 改为 unknown，并显式记录 missing_fields=(source_timestamp, completed)；不再把结构完整误报为整体数据质量 complete。MarketBar.completed 仍为 None，不制造 Provider 未提供的事实。提交：4537234d8b9b08a4f823e7649f075149874fc8e6。
- 新增纯领域策略 is_completed_intraday_bar：要求时间戳为 Asia/Shanghai 交易日的合法 session bar-end、周期与 bar_grid 对齐，且 as_of 严格晚于 bar_end；缺少交易日历、无效时间戳、非交易日或非网格时间均返回 false。提交：8f029deccb8ab14bd408a5e2fb851cec7f871c24；时区归一修正提交：c8bdd5be820366c4acc1352b26fa0cb9db9ddacc。
- 新增 canonical quality 断言与 Bar completion 边界/时区测试，提交：8b0bdea78b0bd43160745d7635875156617fe54a、995f15e09ddcb63308f7827e3dce5f848ddb46b6。均待用户本机执行。
- 该函数目前是保守判定策略，不代表已接入所有策略 Worker 或 API；日线完成状态、source timestamp/revision、provider delay/修订窗口，以及数据质量到 BUY gate 的端到端传递仍待审计。完成接入和集成测试前，MT-03/04 不得放行 BUY。
- 本轮未运行 pytest、前端 build 或 GitHub Actions；未执行 DDL、账本写入或实盘操作。

### 2026-12-24 新增需求：风控中心数据终端健康状态与异常日志

- 用户确认需要在风控建模/风控中心显示关键实时数据获取链路状态：正常绿色、失败红色，点击可查看异常日志。
- 已扩展 docs/MARKET_TREND_RISK_SPEC.md 第13节，明确绿/黄/红/灰四态（HEALTHY/DEGRADED/FAILED/UNKNOWN），15m、日线、终端连接、Provider主备源、落库/缓存链路分项展示；显示最后成功、最近Bar、延迟、当前Provider、fallback、连续失败次数和错误摘要。
- 已明确健康监控必须基于真实采集、Bar时间/完成状态、质量校验和持久化结果；非交易时段/午休/节假日按交易日历处理，不能因无新Bar误报故障，也不能无限沿用旧绿色状态。
- 风控联动：关键输入FAILED/UNKNOWN或质量/新鲜度不合格时BLOCKED_DATA + DATA_INVALID；DEGRADED默认阻断新增BUY，只有版本化规则明确容忍且证据完整时才可例外。数据故障不得转成BEARISH，不得屏蔽风险降低通道；恢复后需补数、校验、重算。
- 点击状态项打开只读诊断详情，展示最近采集尝试、脱敏异常日志、correlation ID、切源/fallback、重试和恢复记录及风控影响；不允许强制绿灯/忽略错误/绕过门禁。复用既有heartbeat、Provider health、sync state、结构化日志与审计设施；P0-05/P0-06完成前不新增DDL。
- 当前仅完成需求规格和任务记录，尚未审计现有实现、未新增API/表/UI、未声称运行时可用。下一步先盘点现有健康监控、Worker心跳、同步状态和日志查询能力，再细化到文件/方法/API与测试。

### 2026-12-24 数据健康监控现状初审

- 已发现可复用基础：backend/stock_analysis/market_sync.py 的 MarketTickSync.status() 暴露 thread_alive、last_ts、last_rows、total_rows、error、interval；sync_once() 检查 comparison_last_ok_age 并在旧数据时跳过 market_tick 落库；backend/stock_analysis/store.py 有 market_tick_health()，测试确认它直接查 market_tick 数据库而非只信 sync_state。
- 已发现能力缺口：当前 market_sync.status() 只覆盖全市场 market_tick 同步，不覆盖创业板指数专属15m/日线链路；last_ts代表最近落库时间，不能替代 last_bar_timestamp/last_received_at；status()没有last_attempt、last_success、source revision、fallback、quality、latency、连续失败计数和状态更新时间。
- backend/app/worker_supervisor.py 负责启动/停止多个后台Worker，但当前没有统一可查询的Worker health registry/heartbeat；backend/inventory/workers.md也将结构化健康报告列为后续生命周期改进。
- backend/infrastructure/observability/logging.py 目前是按天轮转文件日志（7天），有账号/密码脱敏过滤；本轮未发现可直接按component/correlation_id分页查询的结构化日志API。不能仅把日志文件路径暴露给前端。
- backend/infrastructure/persistence/repositories/v1_sync_state.py 是通用sync_state KV仓储，可用于读取现有同步状态，但不应把它误当作完整健康事件历史。
- 初审结论：可以复用market_tick数据库新鲜度诊断、现有sync status、Worker生命周期边界和日志系统；但必须先实现统一的只读Health Query/Application层和结构化诊断记录/日志查询适配。先继续查找指数日线/15m各自同步入口及其异常日志归属，再冻结API契约；P0-05/P0-06前不新增DDL。
- 本初审为静态代码审计，未执行本地测试或验证实时行情终端连接。

### 2026-12-24 风控数据健康监控实施进展（第一阶段，待本机验收）

#### 六项任务状态

| 项目 | 状态 | 本轮交付 / 剩余门禁 |
|---|---|---|
| 1. 盘点指数15m/日线采集入口与异常处理 | 静态审计完成 | 15m：bonds.fetch_index_minute → EastMoney/Sina/Tencent → MarketDataSyncService → V1 minute repository；日线：IndexDailyHistoryService → EastMoney/Sina/Tencent → V1 daily repository。确认原有fallback/冷却/本地数据回退，之前没有统一健康状态。真实运行时仍待本机验收。 |
| 2. 统一数据健康查询服务 | 第一阶段完成 | 新增 application/services/market_data_health.py，复用现有采集路径和market_tick实际落库查询，不新增DDL。进程内线程安全状态、组件状态及总体风险影响。交易日历动态新鲜度和完成Bar证据未完成。 |
| 3. 异常记录查询、脱敏、分页、关联ID | 第一阶段完成 | Provider每次尝试/回退/repository失败形成结构化诊断事件；消息脱敏、correlation ID、最近优先分页、单页最多100条。事件队列最多1000条且仅进程内，重启丢失；不是持久化审计日志。 |
| 4. 只读API | 第一阶段完成 | GET /api/v1/risk/market-data/health；GET /api/v1/risk/market-data/health/{component_id}/diagnostics。组件ID白名单、limit/offset边界、no-store响应。 |
| 5. 风控中心状态灯与异常详情 | 已实现，待前端验收 | RiskAdvisorView增加绿/黄/红/灰状态标签、15m/日线/market_tick分项、最后成功/Bar/延迟/来源/fallback/连续失败、点击抽屉查看异常及correlation ID、分页。当前Provider质量证据unknown，正常请求也只能DEGRADED，不能提前显示绿灯。 |
| 6. 接入RiskAssessment并阻断新增风险 | 部分完成，执行门禁未完成 | RiskAdvisor只读报告增加market_data_health、MARKET_DATA_HEALTH和entry_permission=BLOCKED_DATA；15m/daily/market_tick任一非HEALTHY时报告DATA_UNAVAILABLE。全仓未发现统一RiskAssessment/ExecutionGuard实现；RiskAdvisor自身execution_authorized=False，因此尚不能声称实际订单写入口已被统一阻断。需依赖P0-06/RQ-02/RQ-03完成正式Admission接入。 |

#### 关键实现提交

- d83580fb：新增进程内MarketDataHealthRegistry。
- 3469fafc、faa71845、1df5fc66：399006/15m Provider尝试、Bar时间、fallback与持久化异常监控。
- c7232c3f、d67366aa、129901e7、0d895703：指数日线Provider/fallback/repository监控与请求关联ID。
- e84ec4e2、15029ffe、4e50c986、8e305f67：health dependency、market_tick实际落库时间、时区规范。
- 45aae1f6、65071ceb：RiskAdvisor评估健康门禁和entry_permission。
- e9b00639：只读健康状态/诊断API。
- 6ae49134、080a4062、326cff2d、c45ee805、90433b2b：前端API类型、风险报告类型、状态面板/诊断抽屉及分页处理。
- fa677c86、52359034、eefb2e2b、54972665：健康注册表、API、RiskAdvisor和日线fallback关联测试。
- 7e1abd94：规格实现记录；1bba6839：market-data inventory更新。

#### 验收边界与下一步

- 本轮没有运行pytest、前端build、GitHub Actions，也没有运行本地服务器或真实行情请求。所有新增测试待用户Windows本机执行。
- 当前诊断事件是内存环形队列，重启会丢失；不可称为持久化异常日志。P0-05/P0-06前不新增DDL。
- 目前Provider成功仅证明请求和规范化通过；Bar completion/source_revision未证实，quality_status保持unknown，状态为DEGRADED。不得手工标绿。
- 风险报告层已阻断entry_permission，但实际订单Admission/ExecutionGuard并不存在统一实现；下一阶段必须盘点全部BUY写入口并依赖RQ-02/RQ-03做统一门禁，不得新建平行风控引擎。
- 下一步：本机执行新增回归测试和前端build；修复结果后继续实现交易日历感知的新鲜度判定、source revision/Bar完成证据，以及在P0-06允许后把健康快照接入正式RiskAssessment/ExecutionGuard。
- 本轮所有修改均直接提交main；无分支、无DDL、无订单/账本写入。

### 2026-12-24 实施后静态复核补充

- 399006/15m每次Provider调用共享correlation ID，记录EastMoney/Sina/Tencent尝试、实际返回Bar时间；minute repository抛错时单独记录失败。日线Provider尝试及daily repository失败也共享一次同步correlation ID。
- 健康查询同步读取market_tick实际数据库最新ts，而不只依赖Worker内存last_ts；旧的无时区本地时间按Asia/Shanghai解释。market_tick Worker未运行或异常时标记FAILED。
- RiskAdvisor创建时先刷新market_tick Worker/数据库状态，再将15m、daily、market_tick三项全部纳入entry_permission健康门禁。该门禁仍只影响只读RiskAdvisor报告；没有伪称实际订单写入口已接Admission。
- 新增/扩展测试：tests/test_market_data_health_registry.py；tests/test_index_daily_history_service.py（provider fallback correlation）；tests/test_bonds_application_facades.py（15m fallback diagnostics correlation）；tests/test_risk_advisor.py（只读API分页及三项健康门禁）；原有tests/test_market_sync.py与tests/test_market_tick_health.py建议一并回归。
- 最新静态核对基线：main 2a99175cb35993602e2cfb06b5b5ffc1615c349c；其后补充提交：aa9db16b8698c231c78165af243185cda3f121c7。未运行任何本地测试或前端build。

### 2026-12-24 首页预警中心接入数据终端健康告警与 404 诊断

- 用户提供运行截图：风控师页面的“行情数据终端健康状态”显示 HTTP 错误文本 Not Found，顶部另有“行情过期”和 BLOCK·缺证不评分。截图只能证明健康查询接口访问失败，不能证明某个行情 Provider 已失败。
- 对 main 当前代码进行静态核对：前端 `frontend/src/api/risk.ts` 请求 `GET /api/v1/risk/market-data/health`；后端 `backend/api/v1/routers/risk.py` 定义同一路径；`backend/app/routers.py` 将 `risk.bp` 注册到 FastAPI；`backend/app/main.py` 调用 `include_routers(app)`。现有 `tests/test_risk_advisor.py` 已包含健康 API 200、诊断分页测试。因此仓库当前代码不存在明显路径拼写或漏注册问题。
- 初步根因判断：若本机确实对该路径返回 HTTP 404，优先怀疑 8000 端口仍由更新前启动的旧 FastAPI 进程提供服务、运行目录/端口不是当前仓库，或本机没有拉取到包含路由的 main。静态检查不能确认用户本机运行进程；必须通过重启后请求接口验证。
- 已在首页 `frontend/src/views/HomeView.vue` 增加“数据终端告警”区，显示 UNKNOWN（灰/待验证）、DEGRADED（黄）、FAILED（红）组件；健康接口 404 单独显示“接口未注册/需更新并重启后端”，明确这不是 Provider 故障结论。点击分项跳转 `/risk?health_component=<component_id>`。
- 已在 `frontend/src/views/RiskAdvisorView.vue` 增加 404 可操作诊断提示；支持从首页告警跳转后自动打开对应组件诊断抽屉。风险门禁提示颜色调整：只有明确 FAILED 才显示红色故障，其余未验证/降级状态用黄色说明；entry_blocked 仍保持阻断，不因视觉颜色变化放行。
- 本轮提交：`3640fce5dc0a817afda526630876e4a13d0e7f2f`（首页预警中心健康告警）；`a4a12b335b8eaccfe7165ff54c1ca91e3a87acf4`（404诊断与状态语义）。均直接提交 main。
- 未运行 pytest、前端 build、GitHub Actions 或用户本机服务；未做 DDL、账本修改或交易操作。当前告警中心集成是对健康快照的只读展示，不是持久化告警事件/确认工作流；尚未实现状态迁移去重、acknowledge、恢复事件和跨重启历史。
- 本机验收命令：先更新 main 并完整重启 FastAPI，再执行 `Invoke-RestMethod http://127.0.0.1:8000/api/v1/risk/market-data/health`；预期 HTTP 200 且 JSON 包含 `overall_status`、`components`、`risk_impact`。再执行 `Invoke-RestMethod http://127.0.0.1:8000/api/v1/risk/market-data/health/index_399006_15m/diagnostics?limit=10&offset=0`；预期 HTTP 200。最后运行前端 build 并在首页检查数据终端告警卡，点击后应进入风控师对应诊断抽屉。
- 验收前状态：代码已提交，运行时与前端构建均待用户 Windows 本机确认；不得将静态实现标记为验收完成。

### 2026-12-24 P4-10 风控师首屏整理与盘中验证

| 优先级 | 工作 | 状态 | 验收与备注 |
| --- | --- | --- | --- |
| P0 | 区分行情源检查、已收盘 K 线和原始交易状态 | 部分完成 | 过期报价只在历史详情中展示。图表本地读数与外部采集分开计时，外采单轮不重叠，避免慢源阻塞轮询。保持既有门禁。13:01 左右两券检查时间前进，但逐笔快照仍停在 12-21。约 13:06 新浪备用源每轮写入 318 只转债，两只样本出现新快照和较新盘口。原始交易状态未核实，账户评估为 DATA_UNAVAILABLE，券商在途、委托核对、流动性和事件覆盖仍待核。 |
| P0 | 首屏按持仓切换、查行情和图表分区 | 已实现 | 持仓切换固定在搜索上方，编号与键盘对应。转债选中即切图，股票明确提交；在市、已退市、全部收进搜索下拉，历史证券链接继续可用。候选和自选合用一个抽屉，行情健康诊断移入状态入口，受阻时默认折叠做 T 历史指标。 |
| P0 | 给出最先核对的动作与证据时刻 | 待完善 | 顶部优先呈现账户敞口、数据/委托故障和临期条款。分别明确「暂停增加敞口」「核对保护委托」「复核公告日期」和恢复所需条件，标明指导属于账户还是选中标的。阻断不得导致真实减仓动作被误认为可一键执行。 |
| P1 | 整理右侧个券风险顺序 | 待完善 | 先展示流动性、强赎/回售、保护委托和最近有效价区，再展示正股支撑阻力、溢价背离与板块，保留上证指数、深证成指、创业板指的市场背景。因子和技术指标展开查看，无证据的字段标「待核」。 |
| P1 | 做 T 影子验证 | 待核验证据 | 恢复前需确认原始交易状态、报价时效及券商在途委托，保留阻断原因与模拟状态。午后抽样未满足这些条件，未执行真实委托。 |

- 页面验收覆盖 1336、1024、768、390 像素视口，查行情工具条及页面无横向溢出。实测归档券直达与下拉切换、股票切换后恢复原转债、持仓数字键，及折叠过期报价。运行的 8000 进程早于健康路由更新，线上路径仍返回 404；当前代码的独立健康 API 测试通过。保留正在采集的服务，未在盘中重启。
- 北京时间 13:16:03，118058 和 118064 的最新完整 15 分钟线都更新至 13:15，13:16 仍形成中；行情快照为 13:15:54，交易状态未验证。持有慢板块响应的浏览器测试观察到 3 次本地 15 分钟读请求，相邻间隔 10.0 秒、13.2 秒，并且只有 1 次未完成外采。10 秒是轮询目标，受本地服务耗时影响，不能视为行情延迟保证。
- 前端类型检查、36 项单元测试和构建通过。后端定向回归 36 通过、1 失败。现有空账本测试预期 WARN，当前门禁返回 DATA_UNAVAILABLE；本轮未改该规则。


### 2026-12-24 数据终端告警事件生命周期（第二阶段任务拆解）

| ID | 优先级 | 任务 | 状态 | 依赖/验收 |
|---|---|---|---|---|
| AL-01 | P0 | 审计全仓既有 alert/risk_event/audit/event 表、Repository/UoW、权限与保留策略 | 待执行 | 输出表结构/调用方/唯一写源/事务边界；不得先新增DDL |
| AL-02 | P0 | 冻结告警领域状态机 ACTIVE/ACKNOWLEDGED/RESOLVED、严重级别与 reason_group 规范 | 规格已冻结 | 按 MARKET_TREND_RISK_SPEC.md 13.9；UNKNOWN为灰色信息，不能伪造FAILED |
| AL-03 | P0 | 设计确定性 dedupe_key、活动事件唯一性、并发幂等和transition追加语义 | 规格已冻结 | 同一持续故障一个活动事件；重试/双Worker/重启不重复 |
| AL-04 | P0 | 设计恢复门槛：质量、完成Bar、新鲜度、补数、连续成功窗口、Worker心跳 | 规格已冻结 | Provider HTTP成功/fallback成功不能单独触发恢复；当前completion/source revision缺证时不得HEALTHY |
| AL-05 | P0 | P0-05/P0-06完成后评审复用既有持久化设施或最小DDL | 阻塞 | 未批准前禁止DDL；确认UTC、保留、索引、脱敏、权限、归档/回滚 |
| AL-06 | P0 | 实现 AlertLifecycleService + Repository/UoW事务写入及只读查询 | 阻塞 | 依赖AL-01/05；健康Registry不直接写SQL；事件与transition同事务 |
| AL-07 | P0 | 实现状态迁移事件生成、降级/升级、恢复、reopen和去重 | 阻塞 | 依赖AL-02/03/04/06；每次迁移只追加一条审计transition |
| AL-08 | P0 | 实现只读列表/详情/transition API与鉴权分页 | 阻塞 | 路径最终遵守P0-06；错误响应不冒充行情源故障 |
| AL-09 | P1 | 实现ACK API（幂等、身份、审计），禁止手工RESOLVE/忽略/强制绿灯 | 阻塞 | ACK不改变健康状态/entry block；未授权测试 |
| AL-10 | P1 | 首页告警列表改读持久化事件，保留快照状态灯，支持筛选/详情/确认/恢复通知 | 待执行 | 活动事件包含已确认项；历史事件分页；API故障与Provider故障区分 |
| AL-11 | P1 | 事件详情时间线、correlation ID、风险影响、恢复证据和脱敏诊断 | 待执行 | 与既有健康诊断接口关联；无堆栈/凭证泄露 |
| AL-12 | P0 | 后端状态机/并发/重启/幂等/权限/脱敏/分页测试 | 待执行 | 助手不运行pytest；用户Windows验收 |
| AL-13 | P1 | 前端组件/路由/ACK/恢复通知交互测试与build | 待执行 | 助手不运行npm build；用户Windows验收 |
| AL-14 | P0 | Windows端到端验收及tracker证据归档 | 待执行 | 重启后历史保留、告警去重、确认不解除风控、恢复一次性通知 |

当前决策：本轮只冻结生命周期规格与任务依赖；因P0-05/P0-06尚未通过，未新增DDL、未伪造持久化、未把进程内队列当审计日志。下一步先执行AL-01全仓数据模型/仓储审计，再提出复用方案与最小数据库契约评审。


### 2026-12-24 AL-01 全仓告警持久化设施审计（静态）

**审计范围：** main 当前递归 Git tree（1,963 个路径）及告警核心实现、应用查询服务、Repository、Risk API、PostgreSQL migration目录与相关测试。未连接用户本地数据库，未执行SQL/pytest/build/Actions。

#### 已发现可复用设施

1. **现有预警引擎与SQLite持久化：** `backend/stock_analysis/alerts.py` 的 `AlertEngine` 使用 `alert_seen(key, ts)` 保存去重窗口，使用 `recent_alert(id,pushed_at,code,name,kind,detail,dedup_extra)` 保存预警展示记录；启动时恢复近期预警与去重状态；扫描周期清理过期数据。预警快照文件存于数据库同目录 `alert_snapshots/<sha256>.json`，记录 point-in-time 输入上下文。
2. **现有应用查询层：** `backend/application/services/alert_history.py` 提供 `AlertHistoryQueryService`，目前仅封装 list_recent/get_snapshot。
3. **现有Repository：** `backend/infrastructure/persistence/repositories/v1_alert_history.py` 的 `SQLiteV1AlertHistoryRepository` 读取 recent_alert 并检查快照文件是否存在；当前只读，不支持状态更新、确认、transition或游标分页。
4. **相关测试：** `tests/test_alert_history_evidence.py` 覆盖历史预警与不可变点时快照；`tests/test_alerts.py` 覆盖部分扫描、去重、保留清理等行为。
5. **PostgreSQL审计Schema：** migration `0006_audit_schema.sql` 仅执行 `CREATE SCHEMA IF NOT EXISTS audit`。migration runner 自身创建 `audit.schema_migrations` 记录迁移版本/校验和；这不是业务告警事件表，也不能当作告警历史。
6. **风险API：** `backend/api/v1/routers/risk.py` 目前有市场健康快照和诊断只读接口，没有统一的 alerts list/detail/acknowledge API。主Router组合注册 risk.bp。

#### 已确认的关键缺口

- `recent_alert` 是V1扫描推送记录，不是规范生命周期事件：没有 source/component_id/rule_key/rule_version/severity/lifecycle_status/dedupe_key/first_seen/last_seen/resolved_at/ack actor等字段。
- 当前去重主要是 `AlertEngine._seen` + `alert_seen` 的时间窗口（常规同券同类30分钟）；不是“一个持续故障对应一个活动事件”的跨Worker数据库唯一约束。不能直接复用为健康告警的事件去重保证。
- 预警记录写入是 best-effort；持久化失败只记录warning，不回滚或阻止内存推送，因此不能作为关键风控事件的强一致写源。
- 当前清理策略默认24小时、可配1至168小时，且 recent_alert 另有500条硬上限；快照孤儿清理会删除未被recent_alert引用的文件。它不满足永久/长期审计留存，不能直接承载不可变告警transition历史。
- 快照JSON是文件系统证据，不是事件状态变更审计；不能用它替代状态迁移表/审计日志。
- `AlertHistoryQueryService` 仅有 list/get，无事务性命令服务；Repository固定读取SQLite V1 store，没有PostgreSQL/UoW接入。
- 本次仓库路径搜索未发现独立 alert_event/notification/acknowledge 业务模块；这属于仓库静态检索结论，不代表用户本机数据库绝对不存在未迁移表。

#### AL-01 结论与设计决策建议

**结论：存在可复用的“普通预警展示历史 + 30分钟去重 + 点时证据快照”，但不存在可直接复用的“告警事件生命周期/确认/恢复/长期审计”设施。** 因此不得把 recent_alert 改名或扩列后直接宣称满足生命周期，也不得把 audit.schema_migrations 当业务审计。

建议：
1. 保留现有 AlertEngine/recent_alert 处理既有交易信号预警，不改变其30分钟去重和现有清理语义。
2. 健康告警在应用层接入正式 AlertLifecycleService，但其持久化后端必须由P0-05/P0-06审计后的唯一权威写源决定；目标优先PostgreSQL（若该门禁已确定PostgreSQL为唯一权威写源），不得写入V1 SQLite再异步猜测同步。
3. 复用现有统一审计设施（若后续盘点发现）记录ACK操作者和transition；如无则评审最小事件表与transition表。状态事件、transition、ACK必须在同一事务边界内幂等提交。
4. 需要用户本地只读数据库schema报告确认V1 SQLite表结构/数量和PostgreSQL实际迁移版本；当前代码DDL仅证明应用会创建/使用recent_alert与alert_seen，不证明用户本机实际库结构及数据量。

**AL-01 状态：静态代码审计完成；本地数据库实况核对待用户执行。** AL-05仍阻塞，未新增DDL或改生产告警代码。


### 2026-12-25 风控师完整建设：第一轮静态代码审计与任务拆解

**审计基线：** `main` / `72bb7abd18e00721bfb810d20afcaa98959b34b5`（2026-12-24 09:57:50Z，最新提交为告警持久化审计记录）。本节为 GitHub 当前源码静态审计，不代表用户 Windows 工作区、SQLite/PostgreSQL 实际数据库、运行服务或测试已经验收。未运行 pytest、前端 build、Actions、真实委托或数据库写入。

#### A. 本轮确认的现状与调用边界

| 子系统 | 当前真实入口/调用关系 | 已有风险控制 | 统一风控缺口 |
|---|---|---|---|
| RiskAdvisor 诊断 | `backend/api/v1/routers/risk.py` → `get_risk_advisor()` → `RiskAdvisor.assess()`；数据由 `RiskReader` 从 manual_paper、v2_paper、live_account 读取 | 180 秒新鲜度、行情健康、报价/交易状态、事件线索、持仓估值、实盘资金/市值对齐、手动模拟风险试算 | 类 docstring 明确只读；返回 `execution_authorized=False`、`guard=None`；`entry_permission` 仅 BLOCKED_DATA/NOT_GRANTED，不产生 admission token，也不改变订单/Guard |
| 风控 API | `/api/v1/risk` 提供 policies、evidence、structure、intraday、market-data health/diagnostics、accounts assessment、orders assessment preview | policies 有历史读取/排期写入；订单试算模型只接受 manual_paper | `POST /assessments/orders` 是预览，不是委托入口；未见统一交易准入/Guard 查询与状态迁移 API |
| Manual Paper | `/api/strategy/fusion/manual/orders` → `ManualPaperLedgerRepository.create_order/cancel_order`；撮合由 `ManualPaperMatchingService` → Repository fill | Repository 在 `BEGIN IMMEDIATE` 内重读账户、持仓、在途买单和保护单；BUY 调用独立 `assess_manual_buy_risk`，校验 2% 预算并冻结资金；订单与 created event 同事务；撤单释放冻结资金；SELL 校验可卖余量并扣除其他 SELL 预留 | 不消费 RiskAdvisor assessment；API 直达 Repository；风险评估与准入无统一规则版本/证据链。后续必须把统一准入放进现有账户锁/事务边界，不能在事务外先评估再下单 |
| Fusion Paper | `backtest.py` 路由 → `FusionPaperExecutionService` → `LegacyFusionPaperExecutionGateway` → V1 `fusion_live`/账本 Repository；Worker 由 `FusionPaperEngine` 调 `FusionPaperWorkerService` | 候选评估有独立策略风险；Worker 扫描有 EntryDecision 风险检查；BUY/SELL enqueue、Fill、部分成交、撤单分别有账本事务 | 公开 `enqueue_order/open_position/close_position/apply_fill` 等入口不能假设一定先调用 `evaluate_candidate`；Worker 直接走 gateway；无统一 RiskAssessment/ExecutionGuard。信号事件与订单存在分离写入及恢复缺口，需纳入 P0-03/P0-04 |
| V2 Paper | `PaperWorker` → `StrategyV2PaperTaskProcessor` → `PaperDecisionService` → `PaperAdapter/UnifiedExecutionEngine` → V2 Repository | 完成 Bar、不可变策略快照/哈希、候选快照 entry_authorized、lease heartbeat/fencing token；原生 `evaluate_risk_policy` 对缺失字段 fail-closed，提供 allow_risk_reduction | V2 风险策略是独立契约，不调用 RiskAdvisor；Worker lease 不是账户级 ExecutionGuard；需保持 V2 FIFO 与现有订单幂等语义 |
| Strategy Set Run | `strategy_run_create` 先要求精确版本的 server risk review，再创建独立 paper run 并 prepare；运行、信号、订单处理/撤单由 Strategy Set API/Engine 路径驱动 | 精确组合版本风控预审；运行实例准备失败有补偿清理 | 预审不等于逐笔订单 admission；须继续核实 Session/`_sink`、队列、撮合和后台 Worker 的所有写入口，不得把该路径误称为券商实盘 |
| 券商实盘 | `POST /api/trade/order` → `TradeManager.place_order` → `EMClient.place_order` → `verify_order` 读回；GUI 操作受 `gui_session` 互斥 | 显式实盘确认、数量/价格/滑点、开盘观察期、重复冷却、交易时段、行情时效、生命周期检查、未核实委托锁定；异常状态不确定时禁止重复下单 | 没有消费 RiskAdvisor/统一 Admission/ExecutionGuard；当前安全校验是分散规则。SELL 也有生命周期检查，须单独审查其是否会错误阻止必要风险降低 |
| 行情健康/诊断事件 | `MarketDataHealthRegistry` 进程内状态 + 实际 market_tick 读取；诊断事件队列上限 1000 | 状态灯、correlation ID、脱敏、分页、失败/降级诊断 | Registry/诊断队列不是持久化告警事件；重启丢失。AL-01 已确认 recent_alert 不满足生命周期审计，AL-05/AL-06 仍受数据库门禁约束 |

**关键审计结论：**

1. 现有风控并非“完全没有下单保护”：Manual Paper、Fusion Paper、V2 Paper、Strategy Set 和实盘各有局部风控/校验；但它们是不同入口、不同数据契约和不同事务边界，不能把这些局部规则等同于统一风控执行系统。
2. RiskAdvisor 是只读聚合报告；它与各交易写入口没有强制调用关系。仅改 UI 文案不能形成真实拦截，仅在 API 层增加一次评估也无法消除并发超预算竞态。
3. Manual Paper 是首个接入对象，但不能破坏其 `BEGIN IMMEDIATE` 内预算核验、现金冻结、订单创建和事件写入的原子性；统一 Admission/Reservation 必须在同一物理账本事务中完成，或提供经过证明的等价锁定协议。
4. Fusion Paper 的直接 API 与 Worker 是两组入口；V2 的 lease/fencing 与风险准入职责不同；Strategy Set 的预审与订单准入职责不同；券商实盘还有 GUI 点击后读回和状态不确定处理。接入清单必须覆盖所有写入方法，而不是只接一个“下单 API”。
5. V1 Manual/Fusion 与 V2 Paper 账本会计语义不可统一改写。Risk 层只统一风险契约和证据表达，不能统一成本核算或跨库事务。
6. PostgreSQL 实际应用迁移版本/结构尚未由用户本机证据证明；0001–0006 仍是 schema 基础，0007–0010 是迁移控制基础设施。P0-05/P0-06 未通过前，禁止新增风险业务 DDL、告警事件 DDL或切换唯一写入源。

#### B. 任务拆解与依赖顺序

| ID | 优先级 | 任务 | 状态 | 依赖 | 完成/验收标准 |
|---|---|---|---|---|---|
| RA-AUD-01 | P0 | 完成 RiskAdvisor/API/Reader/Policies 源码审计 | 静态审计完成，运行时证据待验收 | 无 | 固定类、方法、路由、输入输出、数据源、刷新时效、异常语义；补齐调用图与测试引用 |
| RA-AUD-02 | P0 | 完成 Manual Paper 全入口与事务审计 | 静态调用/事务审计完成，故障注入待验收 | RA-AUD-01 | 覆盖 create/cancel/match/expire/stop trigger/stop fill/order fill/ACK；列出账户锁、幂等键、资金冻结释放、并发和重启恢复 |
| RA-AUD-03 | P0 | 完成 Fusion Paper API + Worker 全入口审计 | 静态调用/事务审计完成，故障注入待验收 | RA-AUD-01 | 覆盖 evaluate/approve/open/enqueue BUY/enqueue SELL/direct close/apply fill/cancel/scan/match/exit/expire；核对绕过、事件写入和恢复 |
| RA-AUD-04 | P0 | 完成 V2 Paper、Strategy Set、券商实盘调用图 | 静态调用图完成，运行时证据待验收 | RA-AUD-01 | 每个订单写入/成交/撤单/人工核实入口列明调用方、账户、Repository、事务、幂等、fencing、异常和恢复 |
| RA-AUD-05 | P0 | 完成 Worker/断线/启动失败/停止/重启故障矩阵 | 静态生命周期矩阵完成，故障注入待验收 | P0-04、RA-AUD-02~04 | 覆盖所有相关 Worker 的触发、lease/heartbeat、checkpoint、stop timeout、失败回滚、持久化副作用及恢复对账 |
| RA-AUD-06 | P0 | 完成数据库写入源与迁移门禁复核 | 阻塞 | P0-05、P0-06 | 用户本机 SQLite safe-copy 报告、PostgreSQL 实际 migration version/checksum/schema/index、Repository 写入方和事务证据齐全；门禁通过前不新增 DDL |
| RA-UI-01 | P0 | 拆分诊断结论、交易准入、执行守卫三种语义 | 代码已提交，待本机验收 | RA-AUD-01 | API/TS 类型/UI 字段明确分开；固定只读说明；不得把 critical/blocking_reasons 显示成“已拦截实盘” |
| RA-UI-02 | P1 | 风控师改为持仓风险优先布局 | 代码已提交，待本机验收 | RA-UI-01 | 默认展示风险排序持仓和必须处理事项；单券结构图/规则/试算进入选中详情；账户/账本能力不对称显式标识 |
| RA-UI-03 | P1 | 风险事项分层与处置导航 | 未开始 | RA-UI-02 | 分为立即核验/可稍后/仅提示；链接只导航到已有同步/交易功能，不伪造一键处置或执行成功 |
| RA-APP-01 | P0 | 冻结统一 RiskAssessment/OrderIntent/Evidence/Decision 契约 | 适配设计草案已提交，冻结待 P0-06 | P0-03~06、RA-AUD-02~04 | 决策区分 ALLOW/WARN/CONFIRM/BLOCK/SUSPEND/DATA_UNAVAILABLE；含 account/ledger scope、as_of、freshness、rule version/hash、evidence、reason、expires_at、assessment hash；明确 BUY/SELL/CANCEL 风险方向 |
| RA-APP-02 | P0 | 冻结 RuleVersion 文件导入和审批生效契约 | 未开始 | RA-APP-01 | JSON Schema、文件 SHA256、dry-run/import/verify/receipt、不可变版本、作用域优先级、审批/生效/退役；数据库为运行时权威，不手改 DB/代码默认值 |
| RA-MAN-01 | P0 | Manual Paper 接入 Admission + 原子预算预留 | 未开始 | RA-APP-01/02、RA-AUD-02、RA-AUD-06 | 在现有 `BEGIN IMMEDIATE` 事务内复核最新账户/持仓/在途/保护占用并原子预留；重复请求幂等；评估失败不创建订单、不冻结资金；撤单/过期/部分成交/重启正确释放或消耗预留 |
| RA-MAN-02 | P0 | Manual Paper 风险降低通道 | 未开始 | RA-MAN-01 | SELL/CANCEL 使用独立减险判定；不被 BUY 2% 风险预算误伤；仍校验可卖数量、已有卖单占用、成交状态和止损触发状态 |
| RA-FUS-01 | P0 | Fusion Paper 所有 API/Worker 写入口接统一准入 | 未开始 | RA-APP-01/02、RA-AUD-03、RA-AUD-06 | 所有 BUY 创建路径均不能绕过 admission；SELL/close/cancel 走减险契约；Worker 复核 token 与版本；订单、风险证据、事件关联可恢复 |
| RA-V2-01 | P0 | V2 Paper 风险契约适配 | 未开始 | RA-APP-01、RA-AUD-04 | 保留原生 RiskDecision、候选快照、Bar 时间、strategy snapshot、lease/fencing 和 FIFO；明确统一契约映射，不重复扣预算、不丢失本地幂等 |
| RA-SET-01 | P0 | Strategy Set Run/Engine 风控接入 | 未开始 | RA-APP-01、RA-AUD-04 | 预审与每次 BUY admission 分离；覆盖 Session/`_sink`、队列、后台 Engine、SELL、撤单和重启 |
| RA-LIVE-01 | P0 | 券商实盘准入适配 | 未开始 | RA-APP-01、RA-AUD-04、RA-AUD-06 | 客户端点击前校验并原子预留可证明；提交后核验仍沿用 baseline/verify_order；未知结果锁定；禁止盲重试；实盘证据缺失 fail-closed |
| RA-GUARD-01 | P0 | 持久化 ExecutionGuard 状态机 | 未开始 | RA-APP-01、RA-AUD-05/06 | scope/version/CAS、NORMAL/CAUTION/ENTRY_BLOCKED/SUSPENDED/RECOVERING；启动先恢复核对；SUSPENDED 不自动解除；状态变更有审计证据 |
| RA-GUARD-02 | P0 | Guard 与所有 Worker 生命周期联动 | 未开始 | RA-GUARD-01、RA-AUD-05 | 所有新增风险 Worker 在副作用前校验 Guard/lease；暂停买入不停止风险降低；启动/停止/租约丢失/异常均有确定行为 |
| RA-REDUCE-01 | P0 | 卖出/撤单/止损专用减险通道 | 未开始 | RA-MAN-02、RA-FUS-01、RA-V2-01、RA-SET-01 | 明确风险减少分类、数量上限和冲突订单；禁止被买入预算误伤；不能允许超持仓卖出或重复撤单副作用 |
| RA-AUDIT-01 | P1 | 风险评估、准入、Guard、成交和恢复统一审计链 | 未开始 | RA-APP-01、RA-GUARD-01、各入口适配 | 关联 assessment/admission/reservation/order/fill/run/rule version/evidence/operator/correlation ID；不可变、可查询、可重放 |
| RA-REVIEW-01 | P2 | 交易风险复盘与反事实评估 | 未开始 | RA-AUDIT-01 | 区分避免亏损/错失盈利/不可判定；使用可成交价格、概率、数量、滑点、费用、退出规则和置信区间，不用未来收盘价简单归因 |
| RA-TEST-01 | P0 | 准入/预算/Guard/风险降低故障注入测试矩阵 | 未开始 | RA-MAN-01 至 RA-LIVE-01 | 覆盖并发、重复、乱序 Fill、部分成交、撤单竞态、过期、数据缺失、DB 锁/故障、Worker lease 丢失、崩溃和重启；每个入口有证据 |
| RA-TEST-02 | P0 | Windows 本地端到端验收与 tracker 归档 | 未开始 | RA-TEST-01 | 用户本机执行定向/全量后端、前端 build、API/数据库/GUI 客户端冒烟；日志真实归档，未执行不得标已完成 |

#### C. 本轮未做事项与下一步

- 本轮仅完成远端源码静态审计和任务拆解；未修改业务代码、数据库 schema、账本、实盘订单或策略数据。
- P0-03/P0-04 仍是进行中；P0-05 部分完成、P0-06 未开始。AL-01 告警持久化静态审计已完成，但 AL-05/AL-06 仍阻塞，不能将风险事件表/告警表提前落库。
- 继续顺序：先补齐 RA-AUD-02~05 的入口/事务/Worker 故障矩阵和 RA-AUD-06 数据库证据门禁；并行准备 RA-UI-01/02 的纯前端信息语义改造设计。统一 Application Service 与数据库写入实现必须等待契约和存储门禁评审。
- 静态审计的限制：GitHub AST/文本调用检索不能完整证明动态注入、运行时依赖、外部脚本/启动器、用户本机进程和真实 DB 状态；需把本机调用扫描、测试和安全副本报告作为后续验收证据。

**本轮审计结论：** 风控师的首要问题不是再增加一条规则，而是让分散在 Manual/Fusion/V2/Strategy Set/实盘的风险规则、预算与执行状态形成可验证的统一契约，同时保留各账本和各执行引擎的独立性。



### 2026-12-25 风控师第二轮深度审计与 P0/P1 UI 实施记录

**本轮远端源码基线：** `main` / `8420d0194b54fa90af230a6f3cb0f2bf547963a6`。本轮新增代码仅涉及风控师前端展示与类型定义；未改后端交易、账本、数据库或策略数据，未运行本机测试/构建/Actions。

#### D. 补齐的调用、事务与 Worker 证据

**D1. Fusion Paper 直接写入 API 与事务边界**

| 入口 | Application / Repository | 事务和安全证据 | 审计结论 |
|---|---|---|---|
| `POST /api/strategy/fusion/paper/order` | `FusionPaperExecutionService.enqueue_order` → `LegacyFusionPaperExecutionGateway.enqueue_paper_order` → `fusion_paper_ledger.enqueue_paper_order` | 审批/variant 在事务前读取；`signal_key` 唯一约束防重复；订单与 created order-event 同事务提交 | 不调用 RiskAdvisor admission；审批检查与插入不是同一锁内，但成交时会在写事务中重新核对审批 |
| `POST /paper/position/exit-order` | `enqueue_exit_order` | `BEGIN IMMEDIATE`；锁内重读持仓、计算已有 SELL 剩余预留、插入订单/订单事件/信号事件同事务 | SELL 减险路径相对完整；仍未关联统一风险事件/Admission |
| `POST /paper/order/fill` | `apply_paper_fill` | `BEGIN IMMEDIATE` 后重读订单、复核审批/有效期/剩余量/账户资金；Fill、Position、Order、OrderEvent、PaperEvent 同事务；按 order+Bar 幂等重放 | 有较强账本原子性；直接 API 调用仍可绕过统一准入 |
| Worker 自动撮合 BUY/SELL | `FusionPaperWorkerService.scan_approved_signals_once`、`match_pending_paper_orders_once`、`monitor_paper_exits_once` | BUY 经 `FusionPaperEntryDecisionService`；成交走相应 Fill Repository；Bar/no-fill 游标和退出信号持久化 | Worker 有局部 EntryDecision，但不是唯一写入口，不能替代所有 API 的强制准入 |
| `POST /paper/position/open` | `open_position` → `open_paper_position` | 读取审批和持仓后插入 Position 并 commit，随后另行写入 PaperEvent | 直接开仓绕过标准 Order/Fill 生命周期；Position 与 Event 非同一事务 |
| `POST /paper/position/close` | `close_position` → `close_paper_position` | 条件更新 open position 后 commit，随后另行写 PaperEvent | 直接平仓绕过标准 SELL Order/Fill；Position 与 Event 非同一事务，必须在入口统一治理 |
| `POST /paper/orders/{id}/cancel` / 过期 | `cancel_paper_order` / `expire_pending_paper_orders` | 撤单/过期在 Repository 写事务内更新状态并追加订单事件；过期保留已成交部分 | 撤单与过期有独立状态机；需与 Admission reservation 生命周期对齐 |

**补充结论：** Fusion Paper 的标准 enqueue/fill 路径已有 signal_key、成交幂等、写锁和订单事件；最明显的旁路是直接 open/close API。不能因 Worker 路径经过 EntryDecision 就宣称 Fusion Paper 全链路已经风控。当前 FusionPaperRuntime 执行顺序为 scan → exits → match BUY/SELL → match manual → degradation → equity snapshot；循环捕获整轮异常后继续下一轮。停止事件只在整轮之间检查，stop timeout 时线程可能仍存活；没有进程外持久化 lease/fencing 阻止旧线程在 stop 请求后完成当前轮副作用。

**D2. Strategy Set Engine / Session / _sink**

- 组合实时模拟的唯一进程对象由 `backend/app/strategy_set_live_composition.py` 创建；`worker_supervisor.start_background_services()` 会自动启动它，`/api/strategy/sets/engine/start|stop` 也可操作同一实例。
- `RuleSetLiveEngine` 加载 `paper_enabled_versions`，为每个 `(strategy_id,version)` 创建内存 `Session`，注入 `sink=self._sink`；`Session.on_slot` 生成订单，`Session.on_exec_bar` 撮合，`Session._apply_fill` 更新内存持仓/现金/订单并调用 sink。
- **确认的 P0 一致性问题：** `_sink` 捕获所有 Repository 写入异常，仅记录日志，不向 Session 传播。Session 不会因持久化失败回滚内存状态，执行线程可能继续推进 last_bar、成交和订单状态。
- **确认的 P0 原子性问题：** 一笔 Session Fill 会分别调用 position、fill、order、account、trade/event 等 Repository 方法；V1 `rs_*` store 每个方法各自使用独立连接/上下文提交，不存在跨这些写入的单笔成交原子事务。崩溃/数据库错误可能形成部分账本。
- 恢复时从 `rs_account` 读取 cash、`rs_position` 恢复 open positions、`rs_order` 恢复 pending orders、`rs_fill` 中对应 order 的最后 Bar 恢复撮合游标，并恢复当日 rounds/daily_realized；不补跑历史决策时点。该恢复不是对所有 Session 内存状态的完整快照重建，事件/板块/历史显示缓存不恢复。
- `stop(timeout)` 通过 Event + join 实施；join 超时返回 false，旧线程仍可能存活。单实例 start 检查 alive 可防止同一对象重复启动，但没有持久化 fencing 阻止旧线程在停止请求后继续当前 tick。
- `strategy_run_lifecycle.start_run()` 是另一条独立 run-scoped 路径；当前明确因自动订阅、调度循环、暂停/恢复/重启、完整风险复评等未完成而 fail-closed 返回 blocked，不能与上面的 Strategy Set Live Engine 混为一谈。

**D3. 券商实盘与 TradeManager 旧 Paper 路径**

- 真实订单唯一已确认路由：`POST /api/trade/order` → `TradeManager.place_order` → `EMClient.place_order` → `TradeManager.verify_order`。BUY/SELL 共用入口，但没有消费 RiskAdvisor assessment、Admission token 或 ExecutionGuard。
- 点击前现有校验包括显式实盘确认、代码/方向/仓位/价格精度、可转债数量规则、滑点、同券同方向进程内冷却、未核实委托锁定、交易时段、行情新鲜度和生命周期字段。
- BUY 会受开盘观察期和 `lifecycle.block_buy` 限制；SELL 也会受 `lifecycle.block_sell` 限制。后续必须验证 SELL 生命周期限制是否会阻断必要风险降低，不能把“所有 SELL 都放行”作为替代方案。
- `EMClient.place_order` 对客户端账户/面板方向/代码/可买卖数量/价格进行 OCR 校验，单次点击无自动重试；确认弹窗后优先用成功回执，随后通过同步前基线差异、时间、数量和价格进行读回确认。GUI 点击与读回由 `gui_session` 互斥。
- 点击链路异常会记录“状态不确定”并锁定同券，要求人工核实，不会自动补发。仍有外部副作用与本地审计的 crash window：客户端点击成功后、`_log_order` 落库前进程崩溃，可能缺少本地 intent/audit 记录；目前没有点击前持久化的 submit intent 与 broker reconciliation 状态机。进程内 `_last_order` 冷却也不是跨进程预算预留。
- `TradeManager.mode=paper` 使用旧 `PaperBroker + PositionRepo`，直接 upsert/reduce 旧 paper 持仓；它与 `/api/strategy/fusion/manual/orders` 的 Manual Paper 账本、Fusion Paper 账本、V2 Paper 账本均不同。后续准入清单必须把它单独列为订单写入入口。
- `trade_manager.start_monitor` 仅生成止损提醒/清理提醒，不提交卖单、不自动止损；不得把止损提醒线程当作执行熔断或自动风险降低通道。

**D4. Worker 启动、停止、重启与 fencing**

| Worker / 服务 | 启动方式 | 停止/故障语义 | 重启与账本恢复证据 |
|---|---|---|---|
| Fusion Paper Runtime | Worker Supervisor 启动；也可通过 Fusion Paper engine API 启动 | daemon 单线程；stop Event 在当前整轮结束后才被观察；join timeout 返回 false；无持久化 lease/fencing | 订单/Fill/Position 持久化；pending order 按 DB 查询继续撮合；无统一 worker generation fence |
| Strategy Set Live Engine | Worker Supervisor 启动；策略集 engine API 可重复 start/stop 同一对象 | daemon 单线程；tick lock 串行；stop timeout 旧线程仍活；sink 失败吞掉 | 恢复 cash/open position/pending order/last fill Bar；非完整 Session 快照；无 fencing |
| V2 Paper Worker | 仅 `SA_V2_PAPER_WORKER_ENABLED=1/true/yes` 启动；Supervisor 持有线程 | stop_event 在当前 process_one 结束后检查；heartbeat 独立续租；stop timeout 报告 false | durable task + lease expiry + fencing token；processor 在副作用前/后调用 lease_guard，订单/Fill/Cancel 等传 worker_fence；过期任务可重领，旧 fence 应被拒绝 |
| Trade Stop-loss Monitor | Worker Supervisor 启动 | Event + join timeout；仅提醒，不执行订单 | 监控输入为本地持仓快照与客户端同步持仓校验；无订单恢复责任 |
| ASGI Worker Supervisor | FastAPI lifespan 单一拥有者 | 逐个 stop 并汇总 all_stopped；有超时则不谎报全部停止 | 进程级 singleton 锁；仍有 calendar fire-and-forget 等边界需本机生命周期验收 |

**D6. Strategy Run（run-scoped V1 Paper）不是仅有 blocked start 的空壳**

- `strategy_run_lifecycle.start_run()` 确实因后台调度/订阅/暂停恢复未完成而 fail-closed；但这不代表 run-scoped Paper 没有可执行路径。
- `strategy_run_create` 创建并 `prepare_run` 后，实例状态为 `prepared`。`strategy_run_execution._compiled()` 明确允许 prepared 状态；因此 `POST /api/strategy/runs/{run_id}/orders/queue` 和 `/orders/process` 可以由操作者手动触发，不需要 `start_run`，也没有后台循环或券商连接。
- `queue_confirmed_signals` 先检查组合编译、风险政策和账本恢复一致性，再逐信号执行事件/生命周期/行情/仓位/在途委托/资金/风险预算检查；BUY 订单与现金预留、事件在写事务中创建，SELL 使用独立可卖数量检查和在途 SELL 冲突检查。
- `process_pending_orders` 只寻找信号之后的下一根可执行 Bar；对交易状态、Bar、价格边界、成交量参与率和风险字段进行检查；BUY 在提交 Fill 时把 `_risk_context` 传入 `strategy_run_ledger.record_fill`，后者在 `BEGIN IMMEDIATE` 中重新读取账户/持仓/在途 BUY/预留并复评风险，再原子提交 Fill、Position、Order、现金、事件和 Bar 游标。
- `cancel_order` 是独立风险降低路径，使用事务释放未成交 BUY 预留并追加取消事件；它不应被新增 BUY 预算门禁阻断。
- `audit_run_execution_state` 在 queue/process 前做账本一致性检查；失败会停止该 run 的撮合。该路径使用 V1 `strategy_run_ledger`，不得将其加权平均成本/账本语义改写成 V2 FIFO。
- 因此需要将它纳入 RA-AUD-04 的独立入口矩阵：`signals/scan → orders/queue → orders/process → orders/cancel → ledger detail/recovery audit`。它是 run-scoped 手动 Paper 执行，不是券商实盘，也不是 Strategy Set Live Engine 的 `Session/_sink`。

**D5. Manual Paper 完整静态事务证据补充**

- 订单创建 `ManualPaperLedgerRepository.create_order` 在 `BEGIN IMMEDIATE` 内读取账户状态、可用/冻结资金、持仓、未完成 BUY 风险预留、保护单以及其他 SELL 数量预留；BUY 调用 `assess_manual_buy_risk` 并在同一事务冻结资金/数量、写订单和不可变 order event。SELL 独立校验可卖持仓及其他 SELL 占用，不使用 BUY 2% 风险预算。
- `cancel_order` / `expire_order` 在同一 `BEGIN IMMEDIATE` 事务释放剩余冻结资金和数量、更新终态并追加 order event；重复终态操作按幂等/冲突语义处理。
- 普通订单成交 `apply_manual_order_fill` 在写锁内重读订单/持仓，按 order+Bar 检查重复 Fill 和时间游标，执行 Application 注入的纯 Fill calculator，校验剩余量/资金预留/持仓数量，更新账户、持仓、保护单、Fill、订单和事件后一次提交。SELL 成交会通过 `ManualPaperStopProtectionRepository.reduce_active_stops_fifo` 同事务按 FIFO 调整保护数量。
- 保护止损触发 `trigger_manual_stop` 在同一写事务内标记 triggered、取消冲突 SELL 和未成交 parent BUY、释放 parent BUY 冻结资金并写入持久化 stop event。触发时不提前推进 last_checked_at，避免崩溃后丢失该 Bar 的止损成交机会。
- 保护止损成交 `apply_manual_stop_fill` 在写事务内重读 stop/position、校验 stop 已触发和 Bar 游标、幂等检查、计算成交、更新资金/持仓/保护单/stop fill/event，并原子推进 last_checked_at。
- stop event ACK 由 `acknowledge_manual_stop_event` 通过带 account scope 的条件 UPDATE 实现，返回是否首次确认；事件在 ACK 前可重复查询。
- 手动撮合 API 与 Fusion Paper Runtime 的手动撮合回调最终都委托同一个 `ManualPaperMatchingService`（旧 `stock_analysis.manual_paper.match_pending` 是兼容 facade），不是两套撮合算法。两条调用路径可能并发触发，但 Repository 的 `BEGIN IMMEDIATE` + 锁内状态重读、Bar 幂等约束负责防重复写入。

**Manual Paper 静态审计结论：** 这是目前局部事务边界最完整的 V1 入口之一；后续统一准入应复用并扩展现有账户写锁，不要在 Repository 事务外做预评估后再创建订单。静态代码仍不能替代并发/崩溃故障注入和本机 SQLite 账本对账。

**本轮仍未闭合：** Manual Paper stop trigger/部分成交/并发撤单/重启恢复的故障注入与 Windows 实际日志；Fusion direct open/close 与标准 Fill 的差异测试；Strategy Set sink 失败注入与部分写入恢复；V2 Worker stop during in-flight task 的本机验证；实盘点击成功后进程崩溃的 broker reconciliation；所有 Worker 的 Windows 实际停止日志和 DB 对账。Fusion direct open/close 与标准 Fill 的差异测试；Strategy Set sink 失败注入与部分写入恢复；V2 Worker stop during in-flight task 的本机验证；实盘点击成功后进程崩溃的 broker reconciliation；所有 Worker 的 Windows 实际停止日志和 DB 对账。

#### D7. Strategy Set Session 成交写入顺序的具体故障窗口

`backend/application/services/legacy_strategy_set_engine.py` 的 `Session.on_exec_bar()` 在撮合前先推进 `last_bar[code]`；`Session._apply_fill()` 先修改内存 Position/Cash，再按不同 kind 调用 sink：BUY Position → Fill → Order → Account；SELL Position（未清仓时）→ Fill → Order → Account，清仓另写 Trade/Position/Order。每个 sink 方法由 `v1_strategy_set_store` 独立连接/提交，且外层 `RuleSetLiveEngine._sink` 捕获异常不传播。

故障结果：
- Position 成功、Fill 失败：持仓数量已落库但缺少来源 Fill；部分成交的 pending Order 若仍落库，重启游标可能因无 Fill 而回退并重复撮合同一 Bar。
- Position 失败、Fill 成功：Fill 存在但恢复时只从 `rs_position` 读取持仓，可能出现成交历史与当前持仓不一致。
- Fill 成功、Order/Account 失败：成交记录与订单剩余量/现金快照不一致。
- Session 内存的 last_bar 已前移，当前进程不会重试同一 Bar；重启时却只从已持久化 Fill 恢复 last_bar，恢复结果取决于哪些独立写入成功。

整改方向必须是一个单笔成交的原子账本命令（Position/Fill/Order/Account/Trade/Event 同一事务），并且 sink 失败必须让 Session 停止推进/进入持久化故障状态；不可仅加 retry 或继续吞错。实施前需先确认 store connection injection 与数据库主写源门禁。

#### D8. Fusion Paper API 精确路由清单

- `POST /api/strategy/fusion/paper/event`：直接写 PaperEvent。
- `POST /api/strategy/fusion/paper/position/open`：直接写开仓 Position + 另行 Event。
- `POST /api/strategy/fusion/paper/position/exit-order`：标准 SELL exit order。
- `POST /api/strategy/fusion/paper/position/close`：直接平仓 Position + 另行 Event。
- `POST /api/strategy/fusion/paper/order`：BUY/常规订单 enqueue。
- `POST /api/strategy/fusion/paper/order/fill`：直接登记 Fill。
- `POST /api/strategy/fusion/paper/orders/{order_id}/cancel`：撤单。
- `POST /api/strategy/fusion/live/evaluate`、`/live/approval` 是候选评估/版本审批，不是订单准入；不能视为以上写入口的强制前置。
- Worker 自动路径由 `FusionPaperRuntime` 调用 scan → exit monitor → pending order match → manual match → degradation → equity snapshot。Worker service 经显式 Gateway 访问 V1 fusion_live 模块；直接 open/close/event API 则由 ExecutionService 直接转发。后续所有写入口必须统一盘点、接入，不能只保护 Worker。

#### E. P0/P1 UI 已提交，等待 Windows 本机验收

本轮只修改：
- `frontend/src/views/RiskAdvisorView.vue`
- `frontend/src/api/risk.ts`

提交记录（均在 `main`）：
- `df676aafa64a7734a0958abe4b78edffc555941d`：诊断摘要拆分为诊断结论/执行准入/执行守卫；固定只读边界提示；持仓风险巡检前置并按风险优先排序；移除持仓巡检抽屉；结构图共享风险排序；保留最近查看列表。
- `b4e1447aeb4fc760f09e65b636515b52b0b25e1d`：补充 RiskReport 的 execution_authorized/guard 类型。
- `8420d0194b54fa90af230a6f3cb0f2bf547963a6`：明确 live_account、manual_paper、v2_paper 三种账本的能力边界；行情健康 entry_blocked 改为诊断建议措辞。
- `e54a9d012b211b7a516503b19d242af7c4581a21`：持仓风险排序不再依赖用户最近查看图表产生的临时信号，避免浏览行为改变风险优先级。

| UI 任务 | 当前状态 | 未完成门禁 |
|---|---|---|
| RA-UI-01 诊断/准入/守卫语义分离 | 代码已提交，待本机验收 | 需要运行前端 type-check/build，检查所有状态与 API 响应匹配 |
| RA-UI-02 持仓风险优先布局 | 代码已提交，待本机验收 | 需要桌面/窄屏检查表格横向滚动、风险排序、选中联动、无持仓状态 |
| RA-UI-03 风险事项分层与处置导航 | 未开始 | 先完成 UI-01/02 本机验收，再把立即核验/稍后/提示分层；只链接已有页面，不伪造动作 |

#### F. 下一步顺序（不跳过门禁）

1. 静态调用图和事务边界已形成；继续对 Manual Paper 的普通/止损部分成交、并发撤单、ACK、重复 Bar 和重启恢复执行故障注入与 Windows 本机账本对账。
2. 对 Fusion Paper direct open/close 与标准 Order/Fill 的差异、enqueue/cancel/expire 竞态、Worker stop 中途副作用和重启恢复执行验证；任何未接入 admission 的写入口在门禁上线前必须收敛或受控。
3. 对 Strategy Set _sink 失败注入、成交部分提交/重启恢复、V2 Worker in-flight stop/lease loss/stale fencing、Strategy Run queue/process/cancel，以及券商点击后进程崩溃的 UNKNOWN reconcile 形成运行时证据。
4. 完成 RA-AUD-06 本机 SQLite/PostgreSQL 证据门禁；按修正后的 LOCAL_DB_AUDIT_RUNBOOK 回传 safe-copy 报告、迁移版本/checksum 和 schema inventory。在此之前不新增风险业务 DDL。
5. RA-UI-01/02 代码已提交，等待用户 Windows type-check/build 与桌面/窄屏视觉验收；通过后再做 RA-UI-03。
6. 评审 RISK_APPLICATION_SERVICE_ADAPTER_DRAFT.md；P0-05/P0-06 和领域契约门禁通过后，才冻结最终接口、DatabaseTarget、UoW、事务边界和 ADR；不提前写入风险表或改造订单账本。

**第二轮结论：** 当前最需要优先治理的不是“再增加一条风险规则”，而是 Strategy Set `_sink` 的吞错和多次独立提交、Fusion Paper 的 direct open/close 旁路、实盘外部点击与本地审计之间的崩溃窗口，以及不同 Worker 缺少一致的停止/恢复 fencing。统一风控必须接在这些已查明的真实写入边界上。


### 2026-12-25 统一 Risk Application Service 适配设计草案

**文档：** `docs/RISK_APPLICATION_SERVICE_ADAPTER_DRAFT.md`  
**提交：** `c610bf5860d39a9c6fc97811d0fb1d2cb7e038ca`

本草案将既有《RISK_REQUIREMENTS_AND_DESIGN.md》中的抽象契约映射到本轮确认的真实账本边界，明确四项应用职责：

1. RiskAssessmentService：只读证据快照与纯规则决策。
2. RiskAdmissionService：账本原生事务内最终复核、预算预留与订单创建。
3. RiskReductionService：服务端派生风险降低分类，防止 BUY 限制误伤减仓；也防止把撤销 SELL 错判为减险。
4. ExecutionGuardService：独立持久化执行状态、CAS 迁移和 Worker 恢复门禁。

草案明确了 AccountRef、OrderIntent、RiskAssessment、AdmissionReceipt/Reservation、ExecutionGuard 的逻辑字段；逐账本列明 Manual/Fusion/V1 Run/Strategy Set/V2/Legacy Trade Paper/Live Broker 的适配边界；并给出 Fill/Cancel/Expire、Worker lease 丢失、券商 UNKNOWN 和 Strategy Set sink 失败的事务/失败矩阵。

**设计状态：未冻结。** 这份草案没有新增数据库表或 DDL，没有更改 Repository、交易入口、账本或策略数据。P0-05 实际数据库证据和 P0-06 领域契约门禁通过前，只允许评审和修订逻辑契约；不得开始持久化实现。



### 2026-12-25 P0-05/P0-06 本机数据库证据手册修正

**文件：** `docs/LOCAL_DB_AUDIT_RUNBOOK.md`  
**提交：** `4f2e020ec9be69c86c33bb10d0f069e48f5e33a6`

本轮发现原手册在设置 V1_MARKET_DB_PATH 时，会将变量路径赋给单一 $v1，从而可能漏审 V1 Store 固定使用的 data_cache/store.db。已修正为分别核验 V1 Store、V1_MARKET_DB_PATH（若不同）和 STRATEGY_V2_DB_PATH，并对每个实际文件单独 online backup、integrity_check、schema/row-count 审计。

同时补充 PostgreSQL 只读核验步骤：读取当前数据库身份、audit.schema_migrations 实际版本/checksum、information_schema 列、索引和约束；本地迁移文件 checksum 使用与 migration_runner 相同的 strip()+SHA256 算法生成。明确禁止运行 PostgresMigrationRunner.apply()，不得为了审计而创建 migration 表或执行迁移。

**门禁状态不变：** P0-05/P0-06 仍阻塞，直到用户 Windows 本机回传 SQLite 报告和 PostgreSQL 实际只读状态证据。Runbook 修正不等于数据库审计已完成。

### 2026-12-25 风控师快捷交易、选券 MACD 筛选与 K 线联动

**本轮 main 基线：** `6e88d38d9de387d5fd54b0080ab25dc9ed8ff8bf`。本轮仅修改行情查询 API、前端展示和定向测试；未修改数据库 schema、策略数据、交易账本或自动下单逻辑；未运行本机 pytest、前端 build、GitHub Actions 或真实客户端交易。

#### 本轮确认的既有能力与实现边界

1. **快捷键已存在并且是白名单导航命令：** `backend/stock_analysis/em_client.py` 的 `HOTKEY_COMMANDS` 明确将 `21` 映射为闪买面板、`23` 映射为闪卖面板；`send_hotkey` 只打开面板，不提交委托。目标证券通过既有 `POST /api/client/open-stock` 打开。
2. **选股监控页面：** 实际页面是预警中心的“策略选券”Tab（`frontend/src/views/HomeView.vue`），其候选池由 `POST /api/macro/select` 生成；盘中强势扫描页不是本需求的主要入口。
3. **MACD 数据契约：** 风控分钟图使用 `intraday_inputs`，其中 `_closed_bars` 生成已完成 Bar，`_enrich` 使用项目统一 `macd_values` 计算 DIF/DEA；形成中 Bar 不进入 `bars`。新增筛选通过 `get_intraday_macd_query` 调用轻量 `intraday_macd_inputs`，复用同一 `_closed_bars` / `_enrich` / `macd_values`，只读 MACD 必需字段，避免为 30 只候选重复构造完整风控图表，也避免误用未完成 K 线。
4. **图表语义：** 风控师现有 `MinuteChart` 已有支撑/阻力水平线、价区、峰谷与量价确认；本轮将峰谷标签明确为“买点观察/卖点观察”，它们仍是结构拐点提示，不是策略订单或真实成交。

#### 本轮实现记录

| ID | 任务 | 状态 | 实现与证据 | 下一步 |
|---|---|---|---|---|
| RISK-UI-04 | 风控师右侧增加买入、卖出、持仓风险摘要 | 部分完成 | `MinuteStructure.vue` 复用现有 `gate`、RiskReport、position、verifiedOrders/paperOrders 和保护价；未增加虚构风险源 | 本机检查桌面/窄屏布局、不同账本与无持仓状态 |
| RISK-TRADE-01 | 快速交易复用客户端开证券与快捷键 | 部分完成 | 先调用 `/api/client/open-stock`，等待客户端切换，再调用 `client.hotkey("21"|"23")`；仅 live_account、风险快照与行情新鲜、客户端 `trade_ready` 且 GUI 空闲时开放；买入另受当前风险门禁限制，卖出要求有可用持仓；只打开原有面板，不提交委托 | 使用真实客户端验证证券切换、面板焦点、客户端状态变化、重复点击和失败提示；确认无任何自动委托 |
| SEL-MACD-01 | 为当前策略选券候选池增加 DIF > DEA > 0 查询 API | 部分完成 | 新增 `POST /api/macro/select/macd`；默认 15 分钟；复用 `get_intraday_macd_query` / `intraday_macd_inputs` 的已完成 Bar 与统一 MACD；缺指标数据 fail-closed，存在历史缺口标记 degraded 并排除；返回每券 DIF、DEA、Bar 时间和原因 | 运行定向 pytest；检查 5/15/30/60 周期边界、缺口/停牌/盘后和分钟线覆盖情况 |
| SEL-MACD-02 | 策略选券页展示与过滤 MACD 合格候选 | 部分完成 | 增加“查询 DIF > DEA > 0”、仅显示符合条件、DIF/DEA/Bar 时间；筛选不改变原有选券评分；历史候选快照禁止与当前 MACD 混用 | 本机验证筛选、取消筛选、刷新候选池、历史快照切换和选择集同步 |
| SEL-RISK-01 | 候选点击后在风控师展示对应 K 线 | 部分完成 | 策略选券行点击及“风控 K 线”按钮导航至 `/risk?code=...`；RiskAdvisor 的 `initialCode` 已读取 query，PriceStructure 默认 15 分钟图 | 本机验证路由切换、账户报告未就绪/无持仓时图表仍可显示、代码切换无旧图残留 |
| RISK-CHART-01 | K 线增加买卖点提示并保留支撑阻力线 | 部分完成 | `MinuteChart.vue` 将已确认拐点和候选拐点分别标为买点观察/卖点观察；既有支撑阻力 `markLine` 和价区 `markArea` 保留；未将结构点伪装为成交 | 本机检查标签遮挡、缩放、悬停详情；后续如接入真实成交必须以账本 Fill 证据独立绘制 |

**本轮提交（均直接进入 main）：**

- `c1d0df02e14203990fc4be1a7b8c061f856b12a8` — 新增闭合 Bar MACD 查询 API。
- `4e452077bb1263265b52f3324334fa9c19465636` — 新增 MACD 筛选定向测试。
- `9e502052e4061a0a75183b555685a33679068cd0` — 策略选券页 MACD 查询和风控图表入口。
- `09bcf34e47f9bd940cf81a2b679bec4da165dce9` — 固定 15 分钟筛选周期，与风险图表默认周期一致。
- `d09efb32d4a8d6150afbfef0d39459262bf3c842` — 风控右侧风险摘要与快捷交易入口。
- `ba6356f537d5bd35133441a1e13842756e77658b` — 图表买点/卖点观察标记。
- `6f4f59df65f731799c241436dd751928df4949cf` — 打开证券后等待，再发闪买/闪卖快捷键。
- `6e88d38d9de387d5fd54b0080ab25dc9ed8ff8bf` — MACD 筛选时间与表格选择状态修正。
- `036de49ee8f72b2ac67065ee7d56476564d66a61` — 增加轻量闭合 Bar MACD 读取函数。
- `5f79d441f0342b158d5e06e4ac81bf7aad8a568c` — 注册轻量 MACD 查询 Application 依赖。
- `573a2a53b592640f8711b5cb53bcd8fe6fcfcb24` — API 改用轻量 MACD 查询，避免重复读取完整风险图表数据。
- `da71445b226cbd98f69d4da451ecbd1a4631c3bb` — 调整定向测试以验证轻量读取契约。
- `9641fb92f2e5913268dbb9b85eaee9da1ee34085` — 持仓风险摘要补充现价、权重和成本浮动估算。
- `a09116e00278c1c059418772e1b086243e76ae66` — 客户端状态读取失败时快捷交易 fail-closed。
- `c17bad3e6b252c9c6893c8413cba950e81f7ea70` — 状态读取失败时显示准确的客户端不可用提示。
- `f12839891e092a4721d3cf40cbd17414f9e72d95` — 增加轻量 MACD 读取器的定向单元测试。

#### 2026-12-25 本机验收回报（用户执行）

用户在 Windows PowerShell 本机回传以下结果：

- `python -m pytest -q tests/test_macro_selection_macd.py`：`3 passed`。
- `cd frontend; npm run build`：`vue-tsc --noEmit` 通过，Vite `2369 modules transformed`，`built in 14.43s`。
- `git pull --ff-only origin main`：因连接 GitHub 443 超时失败；执行前 Git 显示本地 `main` 与本地缓存的 `origin/main` 同步，因此本次测试结果只证明当前本机 checkout 的状态，不能替代网络恢复后的远端同步核验。
- 构建后 `git status --short` 显示 `backend/server/dist` 中旧哈希资源被删除、新哈希资源未跟踪、`index.html` 被修改。这是构建产物变化，不得把删除/新增混入业务代码提交；应先判断该目录是否要求随版本控制发布，再决定保留构建产物或恢复到仓库状态。
- 同时出现未跟踪文件 `backend/_common.ps1`、`backend/setup_env.ps1`、`backend/start.ps1`、`backend/stop.ps1`（实际回传日志列出其中四个路径）；这些不属于 Vite 构建产物，必须保留，不得用宽泛 `git clean` 清除。

**验收状态更新：** SEL-MACD-01 的定向测试通过；前端类型检查与生产构建通过。RISK-UI-04、RISK-TRADE-01、SEL-MACD-02、SEL-RISK-01、RISK-CHART-01 仍需浏览器视觉/交互和真实客户端无委托冒烟验收，不能仅凭构建通过而关闭。远端同步待网络恢复后复核。

#### 验收门禁与未完成事项

- **尚未通过任何本机门禁。** 本轮没有运行 pytest、TypeScript 检查、npm build、浏览器视觉验收或 Windows 客户端 GUI 操作；远端提交不能代替本机验收。
- 当前 MACD 查询范围是“策略选券”生成的最多 30 只候选，不是全市场独立扫描；如需求要扩展到全市场，必须另做有覆盖率、数据缺口和查询性能证明的批量扫描服务。
- 快捷交易只导航到目标证券并打开原有闪买/闪卖面板；不自动提交委托。实盘客户端未就绪、账户报告/行情过期、GUI 忙碌时必须保持禁用。
- “买点观察/卖点观察”来自结构拐点，不能当作已执行策略信号或成交。真实成交标记必须以后续真实账本 Fill 为唯一证据源。
- 继续顺序：先本机执行定向测试和前端 build；再做风险页面视觉与真实客户端无委托冒烟；修复失败后才标记相应任务已完成。既有 P0 数据库迁移门禁与交易账本审计顺序不变。



### 2026-12-26 本机数据库服务管理与只读审计工具（DB-SVC / DB-AUDIT）

**实施范围：** 新增 `scripts/db/` 本机 PowerShell 工具；只面向开发机服务进程和元数据审计，不触及业务数据、数据库结构或迁移。

**已提交文件（均直接进入 main）：**
- `scripts/db/_common.ps1`（`d527803253bedbe7826e4b1e6cf8fcc6a25f659a`）：按 my.ini 的 `[mysqld]` / `[server]` 段解析端口、datadir、错误日志、PID 文件；提供精确进程识别和 TCP 探测。
- `scripts/db/status_mysql.ps1`（`b2563706377e5efd4d7539ac2efd4d608bd775a0`）：输出目标进程、监听 PID、端口、datadir、日志和同一服务段重复选项。
- `scripts/db/start_mysql.ps1`（`ede2a8400c8ed3f343a90a08b2a010061d46cb2f`）：按用户给定的 mysqld.exe + my.ini 启动；目标实例已运行则跳过；端口被其他 PID 占用则 fail-closed；要求监听 PID 对应目标进程。
- `scripts/db/stop_mysql.ps1`（`a41e1759a2770286348d2fb3dc41e9d7f24f7712`）：只对精确识别的目标实例请求 `mysqladmin shutdown`；不使用强制结束进程。默认交互式密码提示，也支持 mysql_config_editor login-path。
- `scripts/db/manage_database_services.ps1`（`d69fabda205ad2746b5dea0cd003046c3423f820`）：统一 status/start/stop；MySQL → MongoDB → Redis 启动，反向停止；MongoDB/Redis 只按明确 Windows 服务名识别，不能安全识别时跳过并报告，不猜测可执行文件或运行未知脚本。
- `scripts/db/audit_database_environment.ps1`（`4f17ac571858e73e70012ddd27532ef7045625bd`）：只读采集 MySQL、MongoDB、Redis 连接与元数据；MySQL 可通过只读 login-path 查询版本、数据库表引擎分布；MongoDB 只查询 listDatabases/hello；Redis 只查询 INFO/DBSIZE，不读 key 名和值。
- `scripts/db/README.md`（`e41ee98e616464804b17cec053c3c50936e7f3fc`）：使用说明、认证建议和边界。

**本机环境已知输入：** MySQL Server `D:\Program Files\MySQL\MySQL Server 8.3\bin\mysqld.exe`；配置 `F:\mysql_data\my.ini`；端口 3306；datadir `F:/mysql_data\Data`；log-error `DESKTOP-TN903P3.err`。my.ini 有两处 port 行，脚本按服务段解析，不把不同配置段误判为重复。

**尚未完成 / 验收门禁：**
1. 用户需在 Windows 本机执行 status/start/stop 的安全冒烟，确认启动后目标 PID、监听 PID 与错误日志路径；停止必须正常退出。
2. MongoDB / Redis 的本机既有管理脚本路径尚未从当前仓库的 `scripts/` 目录清单中识别；统一管理器目前只支持精确 Windows 服务名。若用户通过脚本启动，需回传脚本路径/内容，再纳入显式配置，不能猜测调用参数。
3. 需要配置 MySQL 只读审计 login-path；MongoDB/Redis 若启用认证，需后续设计安全凭据接入。未认证/客户端缺失会显示 skipped/error，不代表无数据库。
4. 用户执行 `audit_database_environment.ps1` 并回传 JSON/TXT；核对数据库清单、存储引擎、MongoDB standalone/replica 信息和 Redis 持久化状态。
5. 本轮未在用户机器运行脚本，未运行 pytest/build/Actions；未安装 PostgreSQL、未执行 DDL/迁移、未改 SQLite 或业务表。

| 子任务 | 当前状态 | 下一步 |
|---|---|---|
| DB-SVC-01 MySQL 启停与状态识别 | 待本地验收 | 用户执行 status/start/stop，检查目标 PID、端口归属、正常关闭 |
| DB-SVC-02 MongoDB/Redis 统一启停 | 部分完成 | 确认本机服务名或提供既有脚本路径/内容后，补齐脚本型服务适配 |
| DB-AUDIT-01 MySQL/MongoDB/Redis 只读环境审计 | 待本地验收 | 配置只读连接后运行脚本并审阅报告 |


**2026-12-26 安全复核补丁：** `start_mysql.ps1` 现在发现任何未能按指定配置识别的其他 `mysqld.exe` 进程时都会拒绝再启动，避免未知实例/共享 datadir 下重复拉起；`stop_mysql.ps1` 在发送 shutdown 前必须确认 3306 监听 PID 属于本脚本识别的目标实例，避免对同端口的其他实例发出关闭命令。更新提交：`ede2a8400c8ed3f343a90a08b2a010061d46cb2f`、`a41e1759a2770286348d2fb3dc41e9d7f24f7712`。


**2026-12-26 DB-AUDIT-01 PowerShell 5.1 编码兼容修正：** 用户首次执行 `audit_database_environment.ps1` 时，在末尾中文 `Write-Host` 字符串处发生 ParserError（字符串缺少终止符）；审计主体尚未运行。已将两条控制台提示改为 ASCII 文本，避免 Windows PowerShell 5.1 对无 BOM UTF-8 脚本的本地代码页解码影响提示字符串。提交：`aee3333d2e69b5ede63d11cb1ca5abe16a498308`。该修改尚未经过用户本机复验；仍需重新拉取 main 后运行脚本并审阅报告。该错误不能视为数据库服务故障或审计结果。


**2026-12-26 DB-AUDIT-01 首轮本机报告与可执行文件发现修复：** 用户回传 `database_environment_audit.json/.txt`（生成时间 `2026-12-26T13:37:39+08:00`）。MySQL 配置识别成功，3306 无监听/目标进程，在线 SQL inventory 未执行；MongoDB 与 Redis 两项均因脚本将 `Get-Command` 结果读取为不存在的 `.Source` 属性而进入 ERROR，故二者运行状态仍未知。已在 main 增加 `Get-ApplicationPath`，限定发现 Application 命令并读取 `.Path`，并为 mongosh 缺失增加明确状态；替换所有旧 `.Source` 访问。修复提交：`02c61bc4e85aa22f90b2db0cb941fb8676f287e8`。GitHub 源码回读确认三处调用均已替换且无旧 `.Source`。**尚未在 Windows PowerShell 5.1 本机执行复验**；DB-AUDIT-01 仍待重新拉取 main、运行脚本并审阅第二轮报告。此报告不证明 MongoDB/Redis 未安装或未运行。


### 2026-12-26 DB-SVC-02 / DB-AUDIT-01 MongoDB、Redis 显式路径与非服务进程适配

**用户确认的本机路径：**
- MongoDB：D:\Program Files\MongoDB\Server\7.0\bin\mongod.exe
- MongoDB 配置：D:\Program Files\MongoDB\Server\7.0\bin\mongod.cfg
- Redis：D:\tools\Redis-x64-3.2.100\redis-server.exe
- 用户确认 Redis 当前没有配置文件；已新增 `scripts/db/ensure_redis_config.ps1`，先查找安装目录标准配置，若不存在则创建受限本机配置。

**本轮实现：**
1. _common.ps1 增加 MongoDB/Redis 可执行文件解析、配置端口读取、按 executable path + 命令行配置路径识别目标进程、等待目标 PID 成为端口监听 PID 的通用函数。
2. audit_database_environment.ps1 改为使用 MongoDB/Redis 显式绝对路径；MongoDB 通过目标 mongod.exe 执行 --version 并读取 mongod.cfg 端口；Redis 通过安装目录的 redis-cli.exe 查询 INFO server、INFO persistence、DBSIZE。审计仍不读取 Redis key 或 MongoDB document。
3. manage_database_services.ps1 增加显式路径参数，支持 Windows 服务及非 Windows 服务进程；状态、启动、停止均核验进程 executable、命令行配置与端口 PID。停止使用 MongoDB admin shutdown / Redis SHUTDOWN；不调用强制结束进程。
4. README 增加默认路径、Redis 配置自动发现/初始化、认证限制和首次仅执行 status 的验收步骤。

**安全与验收边界：**
- 本轮只修改脚本/文档；没有启动或停止任何数据库，没有连接并修改业务数据，没有 DDL/迁移，没有读取 MongoDB 文档或 Redis key。
- Windows 服务若其实际 ImagePath/配置与指定路径不一致，进程身份校验会阻止误停；需先审查真实服务配置再适配。
- MongoDB Shell 和 Redis CLI 默认不传密码。若实例启用认证，graceful shutdown 可能失败；不能把认证失败解释为服务停止。
- 初始版本未配置 Redis 文件；本轮已改为标准配置自动发现，且管理器在未找到配置时 fail-closed，不再无配置启动。首次创建的配置尚待用户检查并验收。
- 所有代码尚待用户 Windows PowerShell 5.1 本机验收；助手没有运行 pytest、服务启动/停止或 GitHub Actions。

| 子任务 | 状态 | 验收 |
|---|---|---|
| DB-SVC-02A 显式路径与进程识别 | 已实现，待本机验收 | status 中 executable/config/target PID 与 listener PID 对照 |
| DB-SVC-02B 非 Windows 服务启停 | 已实现，待本机验收 | 用户确认后分别执行单服务 start/stop，验证 graceful exit |
| DB-AUDIT-01 MongoDB/Redis 绝对路径审计 | 已实现，待本机验收 | 重新运行只读审计，确认 version/INFO 元数据状态 |


**追加安全复核：** Windows 服务启动/停止前增加 ImagePath 与显式 executable/config 一致性检查；停止时必须确认目标进程拥有配置端口的 listener PID。只读审计也增加 target_listener_match，只有目标进程拥有监听 PID 才查询 MongoDB/Redis 元数据；端口被其他进程占用时标记 SKIPPED_FOREIGN_LISTENER。提交：服务 ImagePath 检查 b974ef5c099d15bbe5f5d1ef764a83680fa3fce1；停止 listener 所有权门禁 f591265c459d80845c5c9672db6a4c809b1e7687；审计 listener 所有权门禁 ce4c098f4921257794d31f207e48c430152af903。


**重复实例保护补充：** MongoDB/Redis 启动前，除检查目标端口监听 PID 外，还会枚举同名服务进程；只要存在无法按显式 executable/config 识别的实例，就拒绝再启动第二实例。提交：2bf6d1533494a3e9d4dc7442d32bc33aed61dd85。该门禁是 fail-closed，不会终止或接管未知实例。


**2026-12-26 Redis 配置文件初始化与自动发现补充（用户确认当前无配置文件）：**

用户确认 Redis 3.2.100 安装目录为 `D:\tools\Redis-x64-3.2.100`，目前没有配置文件。已在 main 增加：
- `scripts/db/ensure_redis_config.ps1`：先查找 `redis.windows.conf`、`redis.conf`、`redis.windows-service.conf`，发现现有文件只选择、不覆盖；均不存在时才在 Redis 安装目录创建 `redis.windows.conf` 和 `data` 目录。新配置只绑定 `127.0.0.1`、端口 6379，启用 RDB 快照，AOF 关闭，日志和数据放在安装目录，不启动 Redis。
- `scripts/db/_common.ps1`：增加 `Resolve-RedisConfigPath`，按显式路径或安装目录标准文件名解析配置。
- `scripts/db/manage_database_services.ps1`：自动发现配置；没有配置时 fail-closed 并提示先运行初始化脚本，不再以空参数启动 Redis。
- `scripts/db/audit_database_environment.ps1`：自动发现已有配置；尚无配置时仍按默认 6379 做只读状态检查，不写配置、不启动服务。
- `scripts/db/README.md`：记录配置发现和初始化行为。

本轮提交均直接进入 main：
- `09ba8e02bb413afc89c903739c85e2fbf8b36157` — Redis 配置路径自动发现函数。
- `cfecf38fdbcbe0feedbd5ef0634c36b4089c8cd3` — 新增安全配置发现/初始化脚本。
- `d6280b83ea6195338bc16116930dde69897c28bd` — 只读审计自动发现 Redis 配置。
- `0fa7028e089de43ebc883ca53cce41c3477c6387` — 统一管理器要求明确配置并自动发现。
- `d40911772aaa824fa154ab4b6be9ee64f72cde4e` — README 更新。

**本机审计证据：** 用户上传的第二轮报告（2026-12-26 15:00:15）显示 MongoDB 7.0.8 版本读取成功，27017 无监听；mongosh 在配置路径未找到，因此 database inventory 未执行。Redis 6379 无监听，元数据状态为 `SKIPPED_NOT_LISTENING`；报告未证明 Redis CLI 缺失。MySQL 3306 无监听，SQL inventory 因 login-path/client 条件跳过。报告标记 `READ_ONLY_NO_DDL_NO_MIGRATION_NO_DATA_CHANGES`。

**未完成与验收门禁：**
1. 用户拉取最新 main 后先执行 `ensure_redis_config.ps1`，检查其输出的配置路径、127.0.0.1 绑定、6379 端口、RDB 数据目录；该脚本只创建本地配置/目录，不启动 Redis。
2. 再执行 `manage_database_services.ps1 -Action status` 和只读审计，确认 Redis config_file 已识别；仍不启动任何数据库。
3. MongoDB mongosh 实际安装路径待用户确认；不得把 mongosh 缺失解释为 MongoDB 服务不可用。
4. 单服务 Redis/MongoDB 启停验收仍需用户明确执行；启动前再次核对配置、数据目录和端口归属。没有用户本机输出前，所有 DB-SVC/DB-AUDIT 任务仍标记为“代码已实现、待本机验收”。
5. 未执行数据库启动/停止、未读取 Redis key 或 MongoDB document、未执行 DDL/迁移、未安装 PostgreSQL；助手未运行用户本机测试或服务操作。


### 2026-12-28 风控师 12 项强制验收门禁（RISK-ACC）

**用户确认：** 以下 12 项是风控师升级的强制验收标准，不是建议项。任何一项没有可追溯的代码、测试/审计和本地真实数据证据，都不得标记为已完成；页面截图、接口存在、模拟数据和单元测试不能单独替代最终验收。

**开发约束：** 仅在 `main` 主干推进；不创建分支；保留用户本地未提交文件；不运行 GitHub Actions、CI、pytest、前端构建或测试，以上由用户在 Windows 本机执行并回传结果。本轮只更新任务规格，不执行数据库 DDL、账本写入或交易操作。

| ID | 强制验收项 | 状态 | 实施要求 / 验收证据 | 关联现有任务 |
|---|---|---|---|---|
| RISK-ACC-01 | 持仓比例不得重复乘 100 | 部分完成（代码与定向断言已提交，待本机验收） | 后端新增明确的 `weight_pct` 百分数口径（value × 100 / equity），保留 `weight` 兼容别名；RiskAdvisorView 和 MinuteStructure 统一消费 `weight_pct`，删除右侧摘要重复乘 100。新增测试断言 40% 与缺失估值时 null。相关提交：`37d5aa1`、`b0148b6`、`96bee0a`、`0a6cd1f`、`742a26c`、`21615a8`。仍需本地 build/pytest 和真实账户快照核对。 | P4-03、P5-01 |
| RISK-ACC-02 | 休市期间不产生错误行情断流报警 | 未开始（待专项核查） | 使用正式交易日历及交易阶段识别连续交易、午休、集合竞价、盘后、周末和法定节假日；休市期间按最近有效 Bar/报价与数据源规则进入静默/休市状态，不把正常无新 Bar 判为 FAILED；仍需标记数据年龄，不能无限保持 HEALTHY。 | P1-04、P4-03、P5-01 |
| RISK-ACC-03 | 交易期间行情中断能够及时识别 | 未开始（待专项核查） | 按资产、周期、Provider、交易阶段和预期更新间隔计算 freshness；结合最近尝试/成功、Bar event time、received_at、连续失败次数和 fallback 结果；定义检测延迟、恢复条件和告警去抖。交易时段中断必须在约定 SLA 内降级/失败并阻断依赖该行情的新增风险评估。 | P1-01、P1-04、P4-03 |
| RISK-ACC-04 | 账户、行情、委托、持仓分别判断数据有效性 | 部分完成（存在分项规则，口径未分离） | 四类证据分别维护 source、as_of/event_time、received_at、recorded_at、freshness、完整性、冲突和来源状态；不可用一个全局时间或行情状态代替账户/委托/持仓校验。报告逐域给出 OK/STALE/MISSING/PARTIAL/CONFLICTED/INVALID/UNKNOWN 与原因。 | P0-06、P4-01、P4-03 |
| RISK-ACC-05 | 单券、正股、行业、组合风险关联分析 | 部分完成（当前映射聚合已实现，时间有效性/相关性待完成） | 已从 bond_profile 读取 stock_code/industry，后端按同一账户持仓市值聚合正股与行业敞口，返回覆盖率、未映射市值、未知估值数量及映射冲突；前端新增组合关联敞口面板。当前使用当前档案映射，不代表历史有效映射；尚未实现正股因子相关性/组合风险贡献/跨期对齐。 | P4-03、P4-06、P5-01、P5-09 |
| RISK-ACC-06 | 压力测试可追溯模型、输入和计算依据 | 未开始 | 每次压力测试记录 scenario/model/version/hash、输入快照引用及 as_of、冲击假设、参数单位、计算方法、输出、缺失项和可信度；区分正股冲击、转债估值/溢价/债底/信用冲击和流动性冲击，不得将正股跌幅简单等同转债跌幅；可按相同输入重放。 | P4-01、P4-03、P4-09 |
| RISK-ACC-07 | 止损保护必须有真实证据 | 部分完成（模拟账本有保护核算，券商保护证据未接入） | 配置存在不等于保护有效。验证账户、证券、方向、数量覆盖、保护价格/触发条件、有效期、券商委托 ID、券商确认/查询回执、当前委托状态及撤单/拒单/部分成交变化；无法读取真实委托时为 UNKNOWN/待核，不显示已保护。 | P0-03、P3-03、P4-03、P4-09、P5-01 |
| RISK-ACC-08 | 风险解除必须保留历史记录 | 未开始 | 风险从触发、持续、确认、缓解到解除采用追加式生命周期记录；保存事件 ID、规则版本、首次/最近发现时间、证据快照、操作者/原因、解除条件、解除时间及关联 correlation ID。恢复行情或刷新页面不得删除/覆盖历史事件；重启后仍可查询。 | P4-01、P4-09、P5-01 |
| RISK-ACC-09 | 风控诊断不能冒充交易准入拦截 | 部分完成（待专项复核） | RiskAssessment/只读报告与交易 Admission/ExecutionGuard 明确分离；页面文案准确表达诊断状态，不声称实际订单入口已拦截。若宣称交易准入受控，必须按 P0-03 调用图证明所有 BUY/订单提交入口均接入正式 admission；SELL 减仓、撤单和停机有独立风险降低通道。 | P0-03、P4-01、P4-04、P4-05、P5-01 |
| RISK-ACC-10 | 前端不得自行计算与后端口径不一致的风险结果 | 部分完成（持仓派生指标已迁至后端，待本机验收） | 风险数值、决策、阈值、风险等级和证据由后端统一服务计算并返回带单位/口径/质量状态的 DTO；前端仅做展示格式化和交互，不复制风险公式、不用本地估算覆盖权威值。对字段缺失、版本不匹配和 API 失败必须 fail-closed 展示。 | P0-06、P4-01、P4-03、P5-01 |
| RISK-ACC-11 | 缺失数据必须显示未知，不能默认安全 | 部分完成（部分字段 fail-closed，需全量 DTO/组件审计） | 对数值、状态、来源、时间和关系映射统一使用显式质量状态；缺失不得填 0、空数组、绿色、ALLOW 或“无风险”。区分真实为零与未知；风险聚合保留 blockers/missing_evidence/conflicts，不因其他规则通过而抹去缺证。 | P4-01、P4-03、P5-01 |
| RISK-ACC-12 | 使用真实本地账户数据完成验收 | 未开始（最终门禁） | 在用户 Windows 本机、真实运行服务和真实本地账户/账本快照上完成验收；记录脱敏账户/账本类型、数据 as_of、运行版本/commit、接口原始响应、页面核对、异常场景及用户回传日志。模拟账户/fixture 仅用于测试，不得作为真实账户验收证据；不得执行真实委托来验证。 | P6-01、P6-02、P6-03、P6-04 |

#### RISK-ACC 执行顺序与关闭规则

1. 先静态审计现有 RiskAdvisor API、RiskApplicationService、market-data health、账户/持仓/委托适配器和前端 ViewModel，逐项记录现有字段、单位、时间基准、真实数据来源及缺口；不先新增重复计算服务。
2. 先处理 RISK-ACC-01/02/03/04/09/10/11 的数据正确性、交易时段、数据质量和职责边界；随后实现 RISK-ACC-05/06/07/08 的组合分析、压力测试、保护证据和事件历史。
3. 严格遵守 P0-05/P0-06 数据库门禁。若风险历史需要持久化表，先审计现有 alert/risk_event/audit 表、Repository/UoW、保留策略和唯一写源；没有完成审计及契约冻结前不得新增 DDL。
4. 12 项均须分别给出实现证据、定向测试证据、真实数据/本地验收证据及遗留问题。RISK-ACC-12 依赖其余项目完成；任何一项缺证都保持未完成。
5. 仅用户本机执行测试、构建、浏览器和运行时验收；助手不运行 Actions/CI/pytest/build。构建生成的 `backend/server/dist` 变更不得与业务修改混合；用户本地未提交脚本和文件必须保留。

**本次状态说明（2026-12-28）：** 已把用户确认的 12 项标准写入总任务表；本次仅固化验收规格，没有修改业务代码，也没有把任何验收项标记为已完成。下一步按第 1 条开展逐文件静态审计，先确认风险比例、健康门禁、数据质量 DTO 和页面计算的真实实现。


**2026-12-28 RISK-ACC-01 首轮代码核查与修复：**

- 静态核对 `backend/application/services/risk_advisor.py`：持仓 `weight` 由 `value * 100 / equity` 生成，单位是百分数（例如 77.62），不是 0–1 ratio。
- `frontend/src/views/RiskAdvisorView.vue` 持仓表按百分数直接显示；`frontend/src/components/MinuteStructure.vue` 右侧摘要原先再次乘以 100，导致 77.62 被显示成 7762.0% 左右。已删除重复乘法，改为直接格式化后端百分数。
- 修复提交：`37d5aa108d20070e1410d0dfa44ce8c37c5568a6`（仅修改展示表达式，未改后端计算口径）。
- **仍未验收：** 未运行前端 build/测试；需用户拉取 main 后检查持仓表与右侧摘要一致，使用本地真实账户数据核对 77.62% 等值，并补充 0、null、边界值测试。RISK-ACC-01 暂为部分完成，不得关闭。
- 同一轮静态审计确认 `risk_advisor.py` 对行情、账户快照和持仓估值均采用统一 180 秒阈值；前端交易时段仅为本地时钟推算，不能用于后端门禁。RISK-ACC-02/03/04 后续需先审计交易日历、数据源预期更新间隔及各类快照语义，再修改规则。


**2026-12-28 RISK-ACC-01 百分比契约统一补充：**

- 后端位置风险字段新增 `weight_pct`，语义固定为 0–100 的百分数；例如 `77.62` 即 77.62%。保留旧 `weight` 作为兼容别名，避免未盘点调用方破坏。
- 前端 `RiskReport` 类型声明 `weight_pct`，持仓排序、最大持仓 KPI、持仓表、MinuteStructure 右侧摘要全部改用该字段；不再由组件猜测单位或再次乘 100。
- `tests/test_risk_advisor.py` 增加真实服务 DTO 的百分数与 null 断言。
- 相关 main 提交：`37d5aa108d20070e1410d0dfa44ce8c37c5568a6`、`b0148b668e24f5102ed612223ed6136f1384054b`、`96bee0a922984ba466ba99dda0d90b9c0f627dc1`、`0a6cd1f605d26ab2f3aabc107d10a0acf51e1039`、`742a26cfe6cc084fae4c64db632107379bdaba77`、`21615a884f38b4a1c794ffbd4658c1b4b3d8b5be`。
- 本机 pytest/build/浏览器和真实账户核验均未执行；RISK-ACC-01 仍保持部分完成。


**2026-12-28 RISK-ACC-10 前端风险派生指标收敛：**

- 审计发现前端 `RiskAdvisorView.vue` 原先自行计算浮动盈亏金额/比例和距保护线百分比；这类风险相关数值应由后端统一计算。
- `backend/application/services/risk_advisor.py` 现为每个持仓返回 `unrealized_pnl_amount`、`unrealized_pnl_pct`、`stop_distance_pct`，成本/估值/保护线缺失时返回 null。
- `RiskAdvisorView.vue` 与 `MinuteStructure.vue` 改为消费后端字段，不再自行计算上述盈亏和保护距离；进度条仅将已返回百分比映射为视觉宽度。
- `frontend/src/api/risk.ts` 增加 DTO 字段类型；`tests/test_risk_advisor.py` 增加真实 RiskAdvisor 输出的盈亏金额、比例及缺失值断言。
- 相关提交：`9ecd9d7eadfa0548af2a4d148f5e35bba24e9da5`、`793d39ba2d18294e7b7c175fa4df7f246c3454fd`、`610afcd5456177de01eaf1f0be5345594db45377`、`7fef4866477d9027c0b3ccd40db4eed8eb6913f4`、`45d526aa400b2de800b5ab1b51483ed61c4bd8cc`、`3fcee910f38b08139520b5e3c4071aabb9601b69`。
- 本机 pytest/build 未运行。RISK-ACC-10 仍为部分完成，待本地测试及真实账户页面核对。

**2026-12-28 RISK-ACC-02/03/04/07/08/11 进一步静态审计：**

1. `risk_advisor.py` 当前 `fresh()` 对行情、账户、持仓统一使用 180 秒；QUOTE_TIME、ACCOUNT_TIME、POSITION_TIME 虽有分项规则，但阈值/时间语义尚未按数据域分离。
2. `domains/market/trading_calendar.py` 已有交易日、连续交易时段、午休和最近交易日纯函数；但 RiskAdvisor 尚未使用它。前端 `phase` 是本地时钟估计，不能作为后端门禁依据。
3. `risk_reader.py` 的市场快照目前读取 `market_tick.ts`，没有同时提供独立的 market event time、received_at 和 source revision；因此不能直接把休市时 180 秒放宽为“最近记录日期相同”或按入库时间推断行情事件新鲜度。必须先核对 market_tick 写入语义与 Provider 原始时间字段，防止把旧行情重新采集后伪装成新行情。
4. `RiskReader._live()` 读取券商资金/持仓快照，但实盘 `orders` 仍返回空列表，RiskAdvisor 将券商委托状态列为 `BROKER_ORDERS` 未核实；Manual/V2 虽读取订单，但当前没有各自独立的订单时间有效性校验。因此 RISK-ACC-04 仍未通过。
5. Manual Paper 的止损来自内部 `fusion_manual_stop` 与父订单关联，具备模拟账本保护风险计算；Live/V2 仍统一发出 `STOP_UNKNOWN`，没有券商保护委托 ID、券商读回回执及真实数量覆盖证明。因此 RISK-ACC-07 仍未通过。
6. 健康诊断事件仍保存在 `MarketDataHealthRegistry` 的进程内 deque，重启即丢失；未发现风险事件触发/确认/缓解/解除的持久化追加历史。RISK-ACC-08 未开始，需先完成现有 alert/risk_event/audit 表盘点和 P0-05/P0-06 门禁，不得直接新增 DDL。
7. 当前若行情/账户/持仓/委托数据缺失，部分 API 字段使用 null，页面部分位置显示“未知/—”；但尚未证明所有指标和聚合路径都区分真实 0 与缺失，RISK-ACC-11 保持部分完成。

**当前推进判断：** 先继续审计 `market_tick` 的时间戳写入和 Provider 原始字段，再决定 RISK-ACC-02/03 的安全实现；不能在缺少 event_time 的情况下仅通过调大 TTL 来消除休市报警。以上均为远端源码静态核查，不代表用户本机运行状态。


**2026-12-28 RISK-ACC-02/03 时间戳写入语义核实：**

- 已检查 `backend/infrastructure/persistence/repositories/v1_market_ticks.py`：`append_market_tick()` 在写入时使用 `datetime.now()` 生成 `market_tick.ts`，该列是本地入库/采集轮次时间；当前保存字段没有独立 Provider 行情事件时间（event_time）、接收时间（received_at）或源修订号。
- 因此 `market_tick.ts` 不能直接当作交易所报价时间；休市时若重新抓取旧行情并以当前时间入库，180 秒 TTL 会把旧行情误认为新行情。反过来，单纯把 TTL 放宽也无法判断盘中旧行情是否被重复刷新。
- 当前 `fetch_comparison()` 请求字段和 V1 MarketTick Repository 均未建立可验证的源事件时间契约。RISK-ACC-02/03 的正确实现前置为：先核对 Provider 是否能提供原始行情时间/修订字段；若不能，需在 P0-05/P0-06 审计及契约冻结后评估向后兼容的数据结构迁移，不能在本轮绕过 DDL 门禁。
- 在此之前保持 fail-closed：交易时段旧数据继续阻断依赖行情的评估；非交易时段不能仅凭 `ts` 新鲜就显示行情健康。应明确标注“源行情时间未验证”，而不是伪造休市静默通过。


**2026-12-28 RISK-ACC-05 第一阶段实现（转债市值关联聚合）：**

- `RiskReader._market()` 在读取转债档案时增加 `stock_code`，保留 `industry` 可选列兼容判断；数据仍来自同一 store DB 的 bond_profile 当前档案。
- `RiskAdvisor.assess()` 为每个持仓附加正股代码、行业和档案更新时间；在服务端按正股及行业聚合**转债持仓市值**，计算相对账户权益的 `weight_pct`，并返回映射覆盖率、未映射市值、估值未知数量和同一正股行业映射冲突状态。
- 缺少映射或映射冲突会产生 `UNDERLYING_MAPPING / DATA_UNAVAILABLE`，不把未知持仓视为分散风险。该结果明确标注 basis 为 current underlying profile；它不是正股穿透市值，也不是正股跌幅敏感度。
- `frontend/src/api/risk.ts` 增加 RiskDimensions DTO；`RiskAdvisorView.vue` 在持仓巡检前增加正股/行业关联敞口面板，展示覆盖率、前五组敞口及未映射金额。
- `tests/test_risk_advisor.py` 增加服务端正股/行业敞口聚合定向测试（使用固定输入 reader）；本机测试尚未运行。
- 相关提交：`ecfac55e`、`7de7c3d9`、`6a19c1b4`、`8199315e`、`dba9ee1d`、`254f3fd7`、`3aab4e40`、`c936adbd`、`05ad9f07`。
- **未完成部分：** 当前档案是最新可见版本，未用 as-of 历史档案确认映射在持仓时间点有效；未计算正股/行业收益率相关性、转债 beta 或组合风险贡献；不支持跨账户合并。RISK-ACC-05 保持部分完成。
- **RISK-ACC-06 审计结果：** 全仓代码搜索未找到可复用的组合压力测试场景/模型/重放服务。现阶段不能用“正股下跌 x% = 转债下跌 x%”代替定价模型。压力测试模型需先定义转债价格响应、溢价率/债底/信用/流动性冲击及参数校准证据，再开发可重放 scenario run；当前仍未开始。
- 本轮仅更新 Python/TypeScript/Vue 源码、测试源码及任务文档；未执行 pytest、前端 build、CI 或数据库迁移。


**2026-12-28 RISK-ACC-05 补充定向覆盖：**

- 增加缺失正股/行业档案的测试，要求两个维度均为 PARTIAL、映射覆盖率为 0，并产生 `UNDERLYING_MAPPING` 数据不可用规则；避免把缺失映射当成零敞口或安全分散。
- 增加同一正股对应多个行业值时的冲突识别，状态降为 PARTIAL 并生成阻断诊断。
- 最新相关提交：`ae816c27`（缺失映射测试）、`4c4d4670`（前端可选字段兼容）。
- 仍未运行用户本机 pytest/build；代码提交不等于验收通过。


**2026-12-28 RISK-ACC-06 压力测试输入能力审计：**

- `backend/stock_analysis/bonds.py` 的东财比价表包含转债 `price`、正股 `stock_price`、`stock_chg`、`convert_price`、`convert_value`、`premium`；备用源按 `convert_value = 100 / convert_price * stock_price` 计算转股价值，并按 `premium = price / convert_value - 1` 计算溢价率。
- 这些字段足以构造当前转股平价/溢价快照，但不足以直接推断正股冲击下的转债价格响应：缺少经校准的 delta/gamma、债底/利率/信用利差、溢价压缩和流动性冲击参数及验证样本。
- 因此模型应至少分为两类：A) 可直接解释的转债价格平行冲击（如转债自身价格 -5%/-10%，不声称是正股冲击）；B) 正股冲击场景（必须引用版本化、可校准的转债响应模型，否则输出 UNKNOWN，不给账户回撤数字）。
- 当前没有发现可复用的压力测试持久化 run/replay 服务；实现前须审计现有审计/事件表与 DB 唯一写源，确认 scenario/model/input hash 的保存位置。不能仅把一次性计算结果放进前端或只读响应后宣称已满足可追溯要求。


## 2026-12-28 风控 P0 收口与双时间戳/组合数据质量任务增补

本节承接 `docs/RISK_P0_MARKET_FRESHNESS_AND_EXPOSURE_TASKS.md`。本轮吸收外部 AI 建议，但对时间差、Provider 语义、跨市场聚合和风险阈值作了必要校正。

### 开发节奏调整

- P0 数据可信度门禁优先；P0-02/03/04/11/12 未经真实本地数据验收前，冻结新的 P1 风险分析功能扩展。已提交的 P1 代码保留，不回退。
- 每个工作包只处理一个可独立审查/验收的闭环；不在用户回传本地验收前叠加依赖该结果的代码包。
- 每包必须给出文件/方法范围、契约对照、精确 PowerShell 命令、SQL 只读核验语句、预期结果和失败处理。
- 测试/build/CI 未执行时明确标记待本地验证；不以源码存在或接口返回代替验收。
- MySQL 服务管理与 MySQL 数据迁移分开跟踪。数据库迁移、DDL、安装、切换不在本轮授权范围。

### 新增风控任务（优先级高于 P1 分析功能）

| ID | 任务 | 状态 | 验收标准 | 当前限制 / 下一步 |
|---|---|---|---|---|
| RISK-P0-02 | Provider 双时间戳来源审计 | 进行中 | 逐行情入口列出原始事件时间字段、source timezone、ingested time、精度、feed、replay/backfill、写入/覆盖策略及调用方 | 当前已知 v1 market_tick 的 ts 由本地时间写入；下一步全仓枚举 Provider→Repository→缓存→风险读取链 |
| RISK-P0-03 | 正式交易日历与市场 session 审计 | 未开始 | 交易日/调休/节假日/临时休市/集合竞价/午休/连续竞价按 market 版本化；后端统一判定 | 核实已有 Calendar 服务及 A 股交易所差异；禁止用工作日或固定 TTL 推断 |
| RISK-P0-04 | 双时间戳 Freshness 契约 | 设计完成，待评审 | event_age=now-exchange_ts；ingest_age=now-ingested_ts；ingest_lag=ingested_ts-exchange_ts；负值/未来时间显式 INVALID | 不得把 ingest_lag 误算为 now-ingested_ts；源时间未知不得伪造 |
| RISK-P0-05 | 单标的 freshness evaluator | 未开始 | 纯函数、可注入日历/阈值版本；输出 FRESH/DEGRADED/STALE/EXPECTED_CLOSED/MISSING/UNKNOWN/INVALID/REPLAY 状态 | 先完成 Provider 和 Calendar 审计，不接 Guard、不改 DDL |
| RISK-P0-06 | Freshness 边界与 replay 回归 | 未开始 | 覆盖休市、午休、盘中断流、重复重采、源时间冻结/倒退、未来时间、缺失时间、乱序和 replay 隔离 | 同一 exchange_ts 不足以单独证明卡死；须依据 feed 心跳/序列语义 |
| RISK-P0-07 | 组合最弱时点传播 | 设计待完善 | 分别计算 NAV/CB mark/正股联动/行业映射新鲜度；返回最弱输入、weakest symbol、阻断清单、coverage 和原因 | 正股行情缺失不自动使 CB 自身估值失效；跨市场时间需保留 market/session 上下文 |
| RISK-P0-08 | 后端/前端契约一致性 | 未开始 | Pydantic/OpenAPI 与 TypeScript DTO 的字段、枚举、nullable、UTC、百分数单位逐项对齐 | 前端只展示，不计算 session/freshness、不二次缩放 |
| RISK-P0-09 | 真实账户验收 | 未开始 | 真实本地账户/行情/委托/持仓证据覆盖所有 P0 门禁；缺失必须 UNKNOWN | 未验收不得宣称风险门禁或风控界面完成 |
| RISK-P1-02 | PIT 正股映射与行业分类 | 暂缓 | underlying 与 taxonomy 有 effective_date/observed_at/source_batch/version；历史报告只读当时可见快照 | P0 完成前冻结新增实现 |
| RISK-P1-03 | 映射回退与独立分桶 | 暂缓 | MAPPED/FALLBACK_CACHE/UNMAPPED；ACTIVE/PENDING_RECLASS/UNCLASSIFIED；UNMAPPED_CB/UNCLASSIFIED 独立列示 | 禁止静默丢仓位或归入“其他” |
| RISK-P1-04 | 映射/分类追加式审计 | 暂缓 | 缺失、回退、变更、人工覆盖/到期均追加事件；报告绑定 batch/audit IDs | 不建表，先审计现有审计表和唯一写源 |
| RISK-P1-05 | 直接冲击压力测试 | 暂缓 | 转债自身价格 -5/-10/-20% 确定性情景，绑定持仓/价格快照、公式/场景版本和输入 hash | 正股联动未校准前必须 UNKNOWN |
| RISK-P1-06 | 正股联动模型 | 暂缓 | 有模型版本、校准/验证样本、参数来源和误差报告 | 不得用固定系数伪造损失 |
| RISK-P1-07 | 风险解除与止损证据 | 暂缓 | 风险解除 append-only；止损状态必须有真实券商委托/成交证据 | 先审计现有 alert history、broker order 读取和审计表 |
| RISK-P1-08 | 风控界面最终优化 | 暂缓 | 后端生成状态徽标；展示 session、事件时间、入库时间、最弱标的、阻断标的、映射覆盖率和原因 | P0 数据门禁及真实账户验收通过后恢复 |

### 外部建议采纳时的必要修正

1. `ingest_lag_sec` 定义为 `ingested_ts - exchange_ts`；`ingest_age_sec` 才是 `now - ingested_ts`。
2. 同一 `exchange_ts` 重复入库可能是合法轮询快照；只有结合 feed 心跳、序列号、事件 ID 和报价语义才能判定 REPLAY_STUCK。
3. 5% 单券/15% 累计 stale 权重是候选参数，未回测和审批前不得启用。
4. 组合最弱时间必须按具体计算依赖分层；正股行情缺失可阻断正股联动分析，但不能未经证明直接使转债 mark 无效。
5. 多市场时间比较需保留市场时区、session、日历版本和输入类型；未知时间作为最弱/未知输入显式呈现。
6. 用户已纠正持仓比例不存在重复乘 100 问题；仅核对单位契约，不重开该错误诊断。

**本轮文档提交：** f5b01b5dc3deeb54a7252f04126d280eb80ee1c4（新增规格文件；本任务跟踪增补随本次提交后的下一次文档提交记录）。未运行 pytest、前端 build、GitHub Actions；未执行 DDL、迁移或数据库切换。


## 2026-12-28 RISK-P0-02/03 源码审计结果（静态审查，待本地证据）

详见 `docs/RISK_P0_PROVIDER_CALENDAR_AUDIT.md`。本轮确认：

- `v1_market_ticks.py::append_market_tick()` 使用本地 `datetime.now()` 生成 market_tick.ts；当前该列不是 exchange_ts，历史值禁止回填/重解释为交易所事件时间。
- `bonds.py::fetch_comparison()` 主链 EastMoney 字段映射未保留已核实事件时间；Sina/Tencent quotes 标准化输出同样没有 event timestamp。Provider 是否有可用原始字段必须由本机原始响应只读采样确认。
- `market_data_health.py` 的 last_success_at/last_received_at 是请求/接收侧本地时间，latency_ms 是请求耗时，不是 exchange→ingest lag。
- `trading_calendar.py` 目前是单一 Asia/Shanghai、周末+节假日集合和粗粒度 09:30–11:30/13:00–15:00；`TradingCalendarLoader` 加载失败时退化为按周末判断，工作日节假日可能被误判，不能作为风控 session fail-closed 服务。
- `risk_advisor.py` 使用固定 180 秒 `fresh()`；V2 mark/as_of 直接来自 market_tick.ts，因此当前会把本地入库时间用于行情新鲜度判断。

**本轮结论：** RISK-P0-02/03 仍为进行中；已确认语义缺口，尚未取得本机 Provider 原始响应/数据库 schema/运行时日历证据。不能直接加 exchange_ts 列、执行 DDL 或用固定 TTL 修补。下一工作包为 RISK-P0-02A：用户本机只读采样 EastMoney/Sina/Tencent 原始时间字段和 market_tick schema；确认 Provider 能力后再冻结字段映射。交易日历实现改造排在 Provider 能力契约之后。

**本轮审计提交：** ab738f79fb84073aa66d9917afdf3d10648e3221。未运行 pytest/build/Actions，未执行 DDL、迁移或在线数据库写入。


**2026-12-28 RISK-P0-02A 补充静态核查（本机原始样本仍待回传）：**

- 进一步检查 EastMoney/Sina/Tencent 快照解析器后，修正此前过于笼统的描述：当前标准化 DTO 均未保留可验证的源事件时间；但 Tencent 原始快照源码注释明确 [30] 是时间字段，Sina 原始响应解析器保留了尾部时间槽位但未输出；EastMoney 当前请求字段列表没有明确时间字段。
- 上述仅是源码线索，不代表时间语义、时区、精度和逐标的粒度已经验证。不能据此将任何字段直接写入 exchange_ts。
- docs/RISK_P0_PROVIDER_CALENDAR_AUDIT.md 已增加候选字段矩阵和证据限制。下一步仍需用户本机只读采样真实原始响应，验证日期/时间格式、时区、更新语义、逐标的粒度及 Provider 版本。
- 当前没有用户回传的本机 market_tick schema/样本和 Provider 原始响应；因此 RISK-P0-02A 状态保持“待本机只读采样”，未修改业务代码、未执行 DDL/迁移，未运行 pytest/build/Actions。


## 2026-12-28 可转债 5 分钟蓄势—起爆策略 V1 纳入主线

需求规格：`docs/CB_5M_ACCUMULATION_BREAKOUT_STRATEGY_V1.md`。
策略定位：V2 统一节点/FeatureSpec/回测引擎中的研究策略；第一阶段只做研究、选股、预警和回测，不接实盘自动下单。
策略家族：A 股债联动突破、B 高弹性动量、C 超跌反转/蓄势；共用节点和数据契约，分开参数、信号门槛与风险预算。

| ID | 任务 | 状态 | 验收标准 | 依赖/下一步 |
|---|---|---|---|---|
| CB5M-01 | 5 分钟策略需求与边界冻结 | 已完成（规格提交） | 三类策略、信号状态机、FeatureSpec、单位/预热/缺失语义、风险边界、回测与 OOS 验收均有版本化文档 | 提交 `520be3272aa15cac5a88983c7ad47389caf0d104`；规格为 RESEARCH_ONLY |
| CB5M-02 | Provider/Bar 时间语义和 5m 数据集审计 | 阻塞 | 取得本机 Provider 原始事件时间、market_tick schema、5m/15m Bar 完成状态/时间戳/来源/缺口证据；历史数据不得伪造 exchange_ts | 依赖 RISK-P0-02A 用户回传采样；P1-04 跨资产对齐 |
| CB5M-03 | 现有节点与 FeatureSpec 能力映射 | 未开始 | 对每个所需节点映射现有 feature_id/实现/单位/预热/来源/质量状态；列出缺失和重复实现；不得另建 MACD/KDJ 口径 | 依赖 P1-05 节点契约审计 |
| CB5M-04 | 三套策略文件化定义与版本导入 | 未开始 | 以版本化数据文件定义参数、条件、风险策略；schema/hash/dry-run/idempotency/receipt；DB 为运行时权威，不手改 DB | 依赖 CB5M-02/03、现有 strategy_file_import |
| CB5M-05 | 蓄势/突破/回踩/二次上攻状态机 | 未开始 | 使用已完成 Bar；状态转换可重放、幂等；平台窗口排除当前 Bar；forming Bar 不触发正式信号 | 依赖 CB5M-03/04 |
| CB5M-06 | 风险中心评估接入 | 未开始 | 行情质量、债券条款、流动性、账户/组合、委托和执行状态独立给出证据；诊断不冒充全入口交易拦截 | 依赖 P4-01/P4-03/P4-04；先只读评估 |
| CB5M-07 | 独立 scalar reference 与同输入正确性回归 | 未开始 | 独立 runtime/数据库；对照信号、订单、Fill、费用、FIFO、报告和证据；防未来数据及异常 Bar 用例通过 | 依赖 CB5M-05、现有 scalar reference 前置任务 |
| CB5M-08 | 历史 OOS / walk-forward 回测 | 未开始 | 至少 3–6 个月真实 5m 数据；时间序列切分；成本/滑点/参与率；报告收益、回撤、MFE/MAE、假突破率、回踩成功率、分组表现和置信度 | 依赖 CB5M-02/05/07；不得用 fixture 结果冒充真实历史表现 |
| CB5M-09 | 选股/预警工作台 | 未开始 | 蓄势池、突破观察、回踩确认、失效/过期；显示证据、数据质量、风险标签；信号与成交分离 | 依赖 CB5M-05/06/08 |
| CB5M-10 | 发布等级评审 | 未开始 | 按 RESEARCH_ONLY → ALERT_ONLY → PAPER_ELIGIBLE → LIVE_REVIEW_REQUIRED 分级；OOS/风险/账本证据不满足不升级 | 依赖全部前置任务和用户审批 |

**策略规格中的关键修正：**
- MACD 绿柱收敛必须满足 hist<0 且向零轴递增；零轴距离用 abs(hist/close)，不能使用带符号的单边比较。
- 平台高点只取当前信号 Bar 之前的数据；量能基准排除当前 Bar。
- 强赎进度必须由具体募集说明书条款、有效转股价、交易日观察窗口和正式公告计算，不能用通用 COUNT(close/convert_price>1.3,30) 替代。
- 成交量单位、来源和每 Bar 语义不可信时输出 UNKNOWN；未完成 Bar 不生成正式回测信号。
- 突破信号在 Bar 完成后产生，成交遵循现有 NextBarExecutionModel；不能用信号 Bar 收盘价假设成交。
- 固定 0.5% 止损、1.5% 止盈、价格/成交额/规模过滤均仅作参数研究，不作为未经验证的默认实盘阈值。

**当前执行门禁：** 用户此前已确认 P0 数据可信度优先；RISK-P0-02A 尚待本机只读 Provider 原始响应和 market_tick schema。故本次只建立策略规格和任务跟踪，不改业务代码、不建表/DDL、不运行 pytest/build/Actions，也不声称已经完成真实历史回测。收到本机采样证据并通过时间契约审查后，按 CB5M-02 → CB5M-03 顺序继续。


## 2026-12-28 RISK-P0-02A 连续 Provider 时间字段采样工具

- 新增只读诊断脚本：`scripts/diagnostics/sample_provider_snapshot_timestamps.py`。
- 默认对同一转债连续采样 3 轮、间隔 30 秒；每轮分别记录本机上海时区采样开始/响应接收时间及 UTC 时间。
- Sina 原样记录字段 [30]/[31]/[32]，并记录价格、成交量、成交额原始字段；Tencent 原样记录字段 [30]，并记录价格、成交量、成交额及涨跌幅原始字段。
- 脚本不把原始时间字段解析成 UTC，不认定其为 exchange_ts，不写数据库，不调用交易/风控接口；单个 Provider 失败会记录错误并继续采样另一个 Provider。
- EastMoney 本轮不在脚本中重试；此前采样的 RemoteDisconnected 作为独立失败证据保留，待网络链路稳定后单独复核。
- 运行命令（仓库根目录 PowerShell）：
  `python scripts/diagnostics/sample_provider_snapshot_timestamps.py --code 113712 --rounds 3 --interval 30`
- 提交：脚本 `2096888ffe64cffe0569d6ad24547a93838e2300`；本跟踪记录为后续提交。
- **状态仍为部分完成/待本机连续采样**：工具提交不代表 Provider 时间语义通过。采样后仍需验证字段时区、精度、是否随报价更新、盘中/收盘行为和不同 Provider 时间口径；在证据通过前禁止映射为 exchange_ts。
- 本轮未运行 pytest、前端 build、CI/Actions；未执行 DDL、数据库迁移或在线数据库写入。


### RISK-P0-02A 连续采样证据补充（2026-12-28）

用户在 Windows 本机成功执行：
`python scripts/diagnostics/sample_provider_snapshot_timestamps.py --code 113712 --rounds 3 --interval 30`。

- 三轮 Sina/Tencent 请求全部成功；采样窗口为上海时间 17:06:23—17:07:30，处于正常交易时段之外。
- Sina 原始字段 [30]/[31] 三轮均为 `2026-12-28 15:00:01`；Tencent 原始字段 [30] 三轮均为 `20261228161452`。
- 三轮价格均为 196.528；Sina 成交量/成交额原始值均为 16016940 / 3000949939.000；Tencent 对应原始值均为 1601694 / 300095（万元字段）。
- 两个时间字段按原样解析相差 1 小时 14 分 51 秒；两者均不是本轮 HTTP 接收时间。收盘后 30 秒轮询未观察到字段或报价变化。
- 证据边界：这是收盘后静态快照证据，不能推断盘中刷新行为，也不能确认时间字段是交易所成交时间、行情快照生成时间或上游更新时间；不能用固定时区偏移强行对齐。
- 当前处置：Sina/Tencent 原始时间字段继续标记为 RAW/UNVERIFIED；不得映射为 exchange_ts。market_tick.ts 仍仅为本地记录时间。EastMoney 仍待单独重试。
- 下一步：安排正常交易日盘中采样（至少覆盖开盘后、连续交易中段、午后和收盘附近），同时观察时间字段、价格、成交量/额是否变化；再结合 Provider 官方/实现语义确认字段含义。若无法证明事件时间语义，统一契约应明确标为 provider_snapshot_time 或 source_update_time，而不是 exchange_ts。
- 本次只更新证据记录；未修改业务代码、数据库、风险阈值；未运行 pytest、前端 build、CI/Actions。


### RISK-P0-02A 字段语义外部交叉核对（2026-12-28）

- 对公开可检索的非官方接口字段说明做了交叉核对：多个腾讯 qt.gtimg.cn 格式说明将分隔后的字段 [30] 标为“时间/数据更新时间”，格式为 yyyyMMddHHmmss；这与本次原始值 `20261228161452` 的格式一致，但这些资料不是腾讯官方数据契约，不能据此认定为交易所事件时间。参考：社区字段指南、开发者文章及接口格式示例（外部资料仅作线索）。
- Sina hq_str 的公开解析示例将字段 [30]/[31] 组合为日期和时间；另一份非官方字段说明将其标为日期/时间。当前只能确认格式与本次样本一致，尚无权威契约证明其代表交易所逐笔事件时间。
- 当前证据等级：字段位置/格式有多来源交叉印证；时间语义和时区仍未认证。保守契约仍为 raw_provider_timestamp，不得直接映射 exchange_ts。
- 盘中采样必须补齐，建议同一交易日分时段重复采样，并与接收时间、报价/成交量变化一起记录。若字段 [30] 只是快照更新时间，应单独建模为 source_snapshot_ts/provider_update_ts；不能冒充 exchange_ts。


### RISK-P0-02A EastMoney 原始快照字段诊断工具

- 新增只读脚本：`scripts/diagnostics/sample_eastmoney_snapshot_raw.py`，提交 `b5683a6ad39ff6ae62ee697814611a352afd7224`。
- 使用项目现有 `eastmoney.em_get_json`、`EM_LIST_HOSTS`、`EAST_LIST` 和 source_guard/镜像降级机制；请求单券 `ulist.np/get` 原始 JSON。
- 请求常规行情字段及 f48-f60、f86-f90、f124-f150 候选元数据字段，原样打印返回行；不对 fNN 字段命名或解释，不改正式 quotes() 字段映射。
- 不写数据库、不改交易/风控状态。异常会以 JSON 记录，不吞掉错误原因。
- 本机执行：`python scripts/diagnostics/sample_eastmoney_snapshot_raw.py --code 113712`。
- 外部第三方字段映射仅提示可能存在“更新时间戳”，不是官方契约；实际 fNN 编号和语义必须以本次原始响应及后续验证为准。
- 当前状态仍为部分完成：待用户本机执行 EastMoney 原始采样，并在正常交易时段做 Sina/Tencent/EastMoney 同标的连续采样。任何字段均不得在语义、时区、精度和更新行为未验证前映射为 exchange_ts。


### RISK-P0-02A EastMoney 原始快照采样结果（2026-12-28 17:09:32 上海时间）

- 本机脚本 `sample_eastmoney_snapshot_raw.py --code 113712` 成功；`ulist.np/get` 返回1条原始记录，EastMoney通道本次可用。
- 返回候选字段 `f124=1798445512`。按Unix秒解释为 `2026-12-28T08:11:52Z` / `2026-12-28 16:11:52+08:00`；本机响应接收时间 `17:09:32.663+08:00`，差约57分40秒。
- 该字段存在重要外部交叉线索：第三方开源库 efinance 的实时行情代码将字段“更新时间戳”经 `datetime.fromtimestamp()` 转为“更新时间”，但当前检索到的代码片段未能完整展示该映射字典的具体字段键；因此它支持“行情更新时间戳”的社区解释，不构成EastMoney官方契约，也不能证明其为交易所事件时间。参考 GitHub efinance getter.py 的 get_latest_quote 路径及返回字段转换。
- 该采样发生在收盘后；57分40秒的差值表明该字段可能是最后行情更新时刻/缓存快照时间，而非本次请求时间。尚不能区分交易所行情更新时间、源端缓存更新时间或其他服务端更新时间。
- 与同标的 Tencent 候选时间 `2026-12-28 16:14:52` 相差3分钟；与 Sina `15:00:01` 相差71分51秒。三者不能用固定偏移对齐。成交量/成交额单位需独立核对，不能据数值外观判断时间语义。
- 本次 f48-f60 全为0；f86-f90、f124-f150中出现多个统计/元数据字段，但当前不赋予未经证实的含义。正式 quotes() 未请求 f124，仍未将其用于生产数据。
- 当前判定：`f124` 提升为 `CANDIDATE_PROVIDER_UPDATE_TIMESTAMP`（社区资料支持、语义未认证）；禁止直接映射为 `exchange_ts`。下一步盘中同一标的连续采样，并对照官方数据说明或抓包页面字段定义，检验 f124 与报价/成交量变化的同步性及跨标的更新行为。


- 诊断脚本增强：`sample_eastmoney_snapshot_raw.py` 现支持 `--rounds` 与 `--interval`，可在同一交易时段连续采样；提交 `646eace594d512d7353880725cb2353912e5aedb`。默认仍为单轮，避免无意增加请求。
- 下一次盘中采样建议：三路脚本都使用同一代码 `113712`，每轮间隔30秒、连续3轮；EastMoney命令为 `python scripts/diagnostics/sample_eastmoney_snapshot_raw.py --code 113712 --rounds 3 --interval 30`。


### RISK-P0-02A 三路 Provider 收盘后连续采样补充（2026-12-28）

用户在 Windows 本机再次执行三路同标的连续只读采样，标的为 `113712`，每路均为3轮、约30秒间隔。

**Sina/Tencent：**
- 采样窗口：上海时间 17:10:28.372—17:11:35.727（UTC 09:10:28—09:11:35）；两路请求三轮均成功。
- Sina 字段 [30]/[31] 三轮均为 `2026-12-28 15:00:01`，字段 [32]=`00`；价格均为 `196.528`，成交量/成交额均为 `16016940 / 3000949939.000`。
- Tencent 字段 [30] 三轮均为 `20261228161452`；价格均为 `196.528`，成交量/成交额字段均为 `1601694 / 300095`（成交额字段单位为万元）。
- 两路在本轮采样期间，候选时间字段、价格、成交量和成交额均未变化；本机请求/响应接收时间持续递增。

**EastMoney：**
- 采样窗口：上海时间 17:11:54.682—17:12:57.505（UTC 09:11:54—09:12:57）；三轮请求均成功，`ulist.np/get` 每轮返回1条记录。
- 候选字段 `f124=1798445512` 三轮完全不变；价格 `f2=196.528`、成交量 `f5=1601694`、成交额 `f6=3000949939.0` 及其他本次记录字段均未见变化。
- 本轮 EastMoney 连续请求成功，说明此前记录的 RemoteDisconnected 是一次历史链路失败，不代表本次采样窗口持续不可用；历史失败证据仍保留。

**综合判断与证据边界：**
- 本次三路采样均发生在正常交易时段之外（17:10—17:13），只能证明收盘后请求可用且快照静止，不能验证盘中更新时间行为。
- 三路候选时间字段继续保持 RAW/UNVERIFIED；EastMoney `f124` 仍为 `CANDIDATE_PROVIDER_UPDATE_TIMESTAMP`，Sina [30]/[31] 与 Tencent [30] 仍为原始候选时间字段。任何字段均不得映射为 `exchange_ts`。
- 三路数值字段存在单位表达差异：Sina成交量原始值约为另外两路的10倍，Tencent成交额字段明确以万元表达；EastMoney成交额原始值与Sina数值接近。正式契约必须分别记录 provider 原始字段、单位、换算规则和精度，不能仅凭数值相似认定口径相同。
- 本轮再次确认：HTTP响应成功、ingested_ts递增、provider候选时间不变是三个不同事实。不能把本地接收时间当作源更新时间，也不能仅凭同一候选时间重复出现就判定行情断流。
- **RISK-P0-02A 状态保持部分完成/待盘中验收。** 下一步在正常交易日同一标的分时段执行三路连续采样，至少覆盖开盘后、上午连续交易中段、午后和收盘附近；重点观察时间字段是否递进、是否与报价/成交量变化同步，以及跨标的/镜像一致性。随后仍需补充本机 `market_tick` schema/样本核验。
- 本轮未修改业务代码、生产数据映射、数据库或风险阈值；未执行 DDL/迁移；未运行 pytest、前端 build 或 GitHub Actions。

### RISK-P0-02A 三路 Provider 第二轮收盘后连续采样补充（2026-12-28）

用户在 Windows 本机再次执行三路同标的只读连续采样，标的为 `113712`，每路 3 轮、间隔约 30 秒。

**Sina/Tencent：**
- 采样窗口：上海时间 17:10:28.372—17:11:35.727（UTC 09:10:28.372—09:11:35.727）；Sina 与 Tencent 三轮请求均成功。
- Sina 字段 [30]/[31] 三轮均为 `2026-12-28 15:00:01`，字段 [32]=`00`；价格均为 `196.528`，成交量/成交额均为 `16016940 / 3000949939.000`。
- Tencent 字段 [30] 三轮均为 `20261228161452`；价格均为 `196.528`，成交量/成交额字段均为 `1601694 / 300095`（成交额字段以万元表达）。
- 两路请求开始/响应接收时间持续递增，但候选源时间、价格、成交量和成交额均不变。

**EastMoney：**
- 采样窗口：上海时间 17:11:54.682—17:12:57.505（UTC 09:11:54.682—09:12:57.505）；三轮请求均成功，每轮返回 1 条记录。
- 候选字段 `f124=1798445512` 三轮完全不变；价格 `f2=196.528`、成交量 `f5=1601694`、成交额 `f6=3000949939.0` 均不变，其余返回字段本轮亦未见变化。

**结论与状态：**
- 本轮全部采样发生在正常交易时段之外，继续证明收盘后快照静止及三路接口可成功响应；不能用于验证盘中更新时间行为、字段事件语义或交易所时间精度。
- Sina [30]/[31]、Tencent [30] 保持 `RAW/UNVERIFIED`；EastMoney `f124` 保持 `CANDIDATE_PROVIDER_UPDATE_TIMESTAMP`，尚未认证。均不得映射为 `exchange_ts`。
- HTTP 请求成功、接收时间递增、源字段不变是不同事实；本轮不据此判定盘中行情断流，也不将重复时间字段直接判为 REPLAY_STUCK。
- RISK-P0-02A 继续保持部分完成/待盘中验收。下一步必须在正常交易日盘中按同一证券、同一采样窗口完成三路对照，并补充本机 SQLite `market_tick` 的只读 schema/样本及运行时交易日历状态。若无法获得可证明的交易所事件时间，应将 Provider 时间能力明确标记 UNKNOWN 或 provider snapshot/update time，不得伪造 `exchange_ts`。
- 未修改业务代码、生产映射、风险阈值或数据库；未执行 DDL/迁移；未运行 pytest、前端 build 或 GitHub Actions。

### RISK-P0-02A / P0-05 本机 SQLite market_tick 只读核验（用户回传，2026-12-28）

用户在 Windows 本机以 SQLite read-only URI 检查 `data_cache/store.db` 与 `data_cache/stock_analysis.db`，未执行写操作。

**本机结果：**
- `data_cache/store.db` 存在 `market_tick`；`data_cache/stock_analysis.db` 不存在该表。
- 表共 4,558,750 行；`MAX(ts)=2026-12-28 15:01:00`。
- 字段共 20 个：`ts TEXT NOT NULL`、`code TEXT NOT NULL`、`name`、`price`、`chg_pct`、`open/high/low`、`volume/amount`、`premium`、`convert_value`、`convert_price`、`stock_code`、`stock_price`、`stock_chg`、`trading_status`、`market_phase`、`best_bid`、`best_ask`。
- 复合主键为 `(ts, code)`；索引包括 `idx_tick_stock_ts`、`idx_tick_code_ts`、`idx_tick_ts` 及主键自动索引。
- 用户提供的最新样本为 `2026-12-28 15:01:00`，证券代码 `113712`，价格 `196.528`；其余最新样本代码为 `111027`、`128138`。
- 该表没有 `provider/source_feed/exchange_ts/ingested_ts/source_tz/sequence` 等字段，历史行无法按记录追溯行情源或源端事件时间。

**与当前 main 源码交叉核对：**
- `backend/infrastructure/persistence/repositories/v1_market_ticks.py` 的 `append_market_tick()` 使用本机 `datetime.now().strftime("%Y-%m-%d %H:%M:%S")` 生成 `ts`，没有时区偏移；精度为秒。
- 写入语句为 `INSERT OR REPLACE`，主键为 `(ts, code)`。因此同一证券同一秒重复写入会替换该秒已有行；不能将其理解为严格 append-only 的逐事件审计流。
- `market_tick_health()` 以本机墙上时钟和 `MAX(ts)` 计算 latest_age，并按本地时间统计最近一小时；这只能反映本地快照落库活动，不能证明 Provider 事件新鲜度。
- 当前 Repository 写入列不包含 Provider ID 或源时间；表结构和写入路径共同证明历史 `ts` 应按本地快照采集/写入时间解释，不可回填或重新解释成 `exchange_ts`。

**任务状态与边界：**
- RISK-P0-02A：SQLite schema/写入语义核验已补齐；Provider 时间字段的盘中更新行为和交易所事件时间语义仍待正常交易日采样/独立证据，故整体仍为部分完成。
- P0-05：`store.db` 中 `market_tick` 的本机结构和样本已核验；这不等于双库全量 schema、全部写入方、备份/锁/账本及恢复审计完成，P0-05 不得标记已完成。
- 不新增/修改数据库字段，不做 DDL，不回填历史时间，不改变 180 秒风险阈值。后续若设计双时间戳，应先冻结 Provider/DataQuality 契约和兼容/迁移策略，再另行评审。
- 本次未运行 pytest、前端 build 或 GitHub Actions。


## 2026-12-28 RISK-P0-03 / RISK-P0-04 增量静态审计：Fusion SELL 与 Worker 故障边界

本节核对基线：`bcd559339325ded210d6739b7a0528669821a28e`（main）。仅做远端源码静态审计；没有执行测试、没有访问本机数据库，也没有运行 CI/Actions。

### P0-03：Fusion Paper SELL 路径必须区分“队列撮合”与“直接平仓”

核对文件：`backend/infrastructure/repositories/fusion_paper_ledger.py`、`backend/application/services/fusion_paper_execution.py`、`backend/api/v1/routers/backtest.py`、`backend/application/services/fusion_paper_workers.py`。

- 正常排队 SELL：`enqueue_paper_exit_order()` 使用 `BEGIN IMMEDIATE`，在同一事务内读取持仓、计算其他 SELL 在途占用、预留可卖数量、创建订单并写入订单生命周期事件；并发卖出创建不会基于同一份未锁定持仓重复预留。
- 正常 SELL Fill：`apply_paper_exit_fill()` 在写事务内重新读取订单和持仓，校验订单剩余量、持仓可卖量及 Bar 顺序；Fill、持仓数量/成本/已实现盈亏、订单累计成交量/状态、订单事件和退出事件在同一事务内提交。并发 SELL Fill 的关键重读位于 `BEGIN IMMEDIATE` 之后。
- 队列撤单：`cancel_paper_order()` 使用 `BEGIN IMMEDIATE`，订单状态变更与 cancelled 生命周期事件同事务提交；已成交部分保留。
- **直接平仓旁路：** Router 的 `close_position` → Service `close_position` → Repository `close_paper_position()` 不经过 SELL 委托/Fill 生命周期。该方法先更新持仓为 closed 并 commit，随后另行调用 `record_paper_event()`。若事件写入失败，会留下“持仓已平、退出事件缺失”的账本证据断层。直接开仓 `open_paper_position()` 也先提交持仓，再单独写 entry event。
- 因此不能把 Fusion Paper 整体笼统判为 SELL 事务不安全：排队 SELL 的预留、Fill 和撤单路径已有事务保护；风险集中在直接开/平仓 API 旁路及其事件原子性。后续需明确这些 API 是仅供人工修复/管理的独立操作，还是应废弃并统一走订单生命周期；若保留，必须把持仓变更和事件写入纳入同一事务，并提供故障注入与并发测试。
- 既有 P0 证据矩阵还确认：`enqueue_order` 路由可直接创建订单，不强制先调用 `evaluate_candidate`；策略审批校验不等同于完整 EntryDecision 风险评估。Fusion 的各 HTTP 操作彼此没有共享事务或统一 ExecutionGuard。

### P0-04：新增确认的 Worker 生命周期问题

核对文件：`backend/app/worker_supervisor.py`、`backend/app/lifespan.py`、`backend/stock_analysis/em_sync.py`、`backend/application/services/fusion_paper_runtime.py`、`backend/application/services/strategy_set_live_engine.py`、`backend/stock_analysis/data_scope.py`。

1. **Supervisor 启动回滚/停止单点中断（已在第 8、9 节确认）：** rollback tuple 中的 stop 函数在 tuple 构造时立即执行；任一 hook 抛异常会跳过后续 hook，并可能覆盖原始 startup exception。正常 stop 同样未逐 hook 隔离异常，后续 Worker 和 WAL checkpoint 可能不执行。
2. **EM 持仓自动同步超时丢失线程句柄：** `stop_position_auto_sync()` 设置旧 stop Event 并 join，但不论线程是否退出都把 `_auto_sync_thread` 设为 `None`。若 join 超时且旧线程仍在执行 GUI/OCR 操作，下一次 start 会创建新线程；旧线程虽持有已 set 的旧 Event，但正在进行的同步不会被强制中断，存在短暂并行和 GUI 争用窗口。修复应在确认线程退出后才清空句柄；超时保留句柄并报告 stopping/timeout，禁止重启第二个实例。
3. **Fusion Runtime 单个阶段异常会跳过本轮后续阶段：** `FusionPaperRuntime._loop()` 把 scan → exits → match_orders → match_manual_orders → degradation → equity snapshot 放在一个 try 中。若 scan 抛异常，本轮退出监控和委托撮合都不会执行；若 exits 抛异常，后续撮合同样跳过。外层只记录内存 `last_error`，按固定 interval 再试，没有按阶段隔离或持久化失败游标。需要将风险降低/退出与新开仓扫描隔离，至少保证 scan 失败不阻止已有仓位退出和在途委托撮合；各阶段独立记录结果和错误。
4. **Data Scope 的退避相对完整：** `data_scope._scope_loop()` 失败后采用有上限指数退避，并在状态中记录 attempts/successes/failures/next_run_at；停止超时会保留线程引用和 stopping 状态。该实现可作为其他 Worker 设计参考，但状态仍为进程内存，不是跨进程 lease。
5. **Strategy Set Live 与账本故障耦合：** `RuleSetLiveEngine._loop()` 捕获 tick 异常后继续循环，但 `_sink()` 自身吞掉 Repository 写入异常；`Session` 可能已改变内存订单/持仓/现金后继续运行，而数据库只持久化了部分实体。线程继续运行并不代表账本成功或恢复安全。该项同时属于 P0-03 的成交原子性问题。
6. **所有权边界：** `lifespan` 只按当前 ASGI 进程调用模块级 Supervisor；当前没有统一持久化 Worker 状态机、跨进程 lease/fencing、checkpoint 和启动前账本/订单/预留对账。不能把模块级单例或线程 alive 当作执行所有权和恢复完成的证明。

### 当前结论与下一步

- P0-03 仍为进行中：已进一步区分 Fusion 排队 SELL 的事务安全路径与直接平仓旁路；Strategy Set Live 的内存先变更、`_sink` 吞异常问题仍是高优先级账本风险；V2 原生 Paper 执行 use case 仍缺失。
- P0-04 仍为进行中：新增 EM 持仓自动同步超时丢失句柄、Fusion Runtime 阶段异常级联两项明确问题；Supervisor hook 异常隔离仍未实现。
- 下一步继续完成 Worker 清单（每个 start/stop、stop Event、join timeout、异常/重试、持久化副作用、恢复游标和所有权），并把 P0-03 的 BUY/SELL/CANCEL/partial fill/restart 路径逐入口闭合。随后形成 P0-03/P0-04 统一故障矩阵与修复任务拆分。
- 本轮没有修改交易逻辑、账本结构、数据库 schema、风险阈值或自动交易开关；没有执行 DDL/迁移；没有运行 pytest、前端 build 或 GitHub Actions。


### 2026-12-28 P0-04 增量：V2 Paper Worker lease / polling failure boundary

核对文件：`backend/strategy_v2/application/paper_worker.py`、`backend/strategy_v2/infrastructure/paper_worker_repository.py`、`backend/app/worker_supervisor.py`。

**已确认的正向保护：**
- `PaperWorkerRepository.claim_next()` 使用 `BEGIN IMMEDIATE` 原子领取 queued 或 lease 已过期的任务；每次领取递增 `fencing_token`、更新 owner/expiry/attempt_count，并追加不可变 `LEASE_ACQUIRED` 事件。
- `heartbeat()` 与 `finish()` 均在写事务内验证 task status、lease owner、fencing token 和 lease expiry；旧 worker 不能用过期 token 完成新 worker 已接管的任务。
- `StrategyV2PaperTaskProcessor` 要求任务 Bar 时间带时区且必须 completed；策略组合快照必须 approved，并核对 selection/buy/sell/risk 四类版本的 content_hash；在执行前调用 lease_guard，并把 task_id/worker_id/fencing_token 传给下游决策服务。
- `PaperWorker.process_one()` 为单任务启动 heartbeat 子线程；租约丢失后设置 lost 标记，旧 worker 不确认/覆盖已被新 token 接管的任务。任务状态与 lease 事件具有持久化记录。
- 这套 lease/fencing 明显比 V1/Fusion/Strategy Set Live 的进程内线程状态更完整。随后已沿 `PaperDecisionService` → `RealtimePaperAdapter` → `UnifiedExecutionEngine` → `SQLitePaperAccountRepository` 核验：worker_fence 被继续传递到 pending order advance、submit_order、record_fill、cancel_order、expire_order 和 mark_order_bar_processed；上述写方法均在各自 `BEGIN IMMEDIATE` 事务内调用 `_assert_worker_fence()`，后者检查 task status、lease_owner、fencing_token 和 lease expiry。当前静态调用链已证明 V2 worker 的订单/成交/撤单/过期/Bar推进写入具备事务内 fencing；仍需定向故障测试验证运行时竞态。

**新增故障边界：**
- `PaperWorker.process_one()` 的 `repository.claim_next()` 在 try/except 之外；数据库暂时不可用、锁错误或 claim 查询异常会直接从 `process_one()` 抛出。
- `run_forever()` 没有外围异常隔离，只在无任务时 wait；因此 claim_next 异常会终止整个 V2 Paper Worker 线程，后续不会自动轮询恢复。
- 处理异常后，失败分支调用 `repository.finish(status='failed')`；除 `PaperWorkerConflict` 外的持久化异常没有再兜底，会继续向上抛出并终止 Worker。
- heartbeat 失败会把任务留给 lease expiry/reclaim 机制，这是合理的恢复策略；但 Worker 主循环仍需要对 claim/finish 基础设施异常做可观测、有限退避和持续存活处理。
- 代码注释明确要求账本适配器在自身 `BEGIN IMMEDIATE` 事务内验证幂等键；同样，worker fence 必须下沉到账户/订单/Fill 的实际写事务。仅在副作用前调用 lease_guard 仍存在“检查后租约过期、写入前被接管”的竞态。

**后续核验：**
1. 追踪 `worker_fence` 从 `StrategyV2PaperTaskProcessor` 到 Decision/Application/Repository 的完整传播，确认账户、订单、Fill、FIFO allocation 的每个写事务都验证 token。
2. 为 `claim_next`、`finish` 注入数据库异常，确认 Worker 不会静默死亡，且任务最终可由租约到期后重领。
3. 将 Worker 线程存活、最近 claim/heartbeat/finish、连续异常和退避状态暴露为可查询健康证据；不能只依赖 task row 或线程句柄。

本增量仍属静态审计；未运行 Worker、pytest 或数据库故障测试。


### 2026-12-28 P0-04 V2 Paper fencing 传播链闭合（静态源码）

继续核对文件：`backend/strategy_v2/application/paper_decision_service.py`、`backend/strategy_v2/application/unified_engine.py`、`backend/strategy_v2/infrastructure/paper_account_repository.py`。

- `StrategyV2PaperTaskProcessor` 生成 worker_fence 后传入 `PaperDecisionService.process_completed_bar()`。
- DecisionService 在进入 adapter 前再次执行 lease_guard，并把 worker_fence 传给 `RealtimePaperAdapter`。
- RealtimePaperAdapter 将 worker_fence 同时传入 `advance_pending_orders()` 和 `process_bar()`。
- UnifiedExecutionEngine 将其继续传入订单提交、成交记录、撤单、过期和 Bar 进度推进。
- `SQLitePaperAccountRepository._assert_worker_fence()` 在每个相应写事务中读取 worker task 行并核对 running 状态、lease_owner、fencing_token 和未过期 lease；`submit_order`、`record_fill`、`cancel_order`、`expire_order`、`mark_order_bar_processed` 都在 `BEGIN IMMEDIATE` 后、修改账本前调用该检查。
- 这闭合了“只做事务外 lease_guard、未将 fencing 下沉账本写事务”的静态风险；但 worker task 的 `finish()` 是后续独立事务，若账本写入成功而 finish 失败，依赖订单/Fill 幂等键及任务租约到期重领实现恢复，仍需故障注入证明。
- 因此 V2 Paper 当前可记录为：**源码层 fencing 传播已核实；Worker claim/finish 基础设施异常导致主循环退出的风险仍存在；运行时并发/崩溃恢复未验收。**

下一步不再重复追踪 fencing 传递；改为核对 task ledger 与 account ledger 在“成交提交成功、task finish 失败、lease 过期重领”时的幂等恢复测试定义，并补齐 Worker claim/finish 异常隔离的实现级任务。


## 2026-12-28 CB5M 开始代码实现（独立于 RISK-P0-03/P0-04）

**CB5M-IMPL-01 状态机与影子状态持久化：代码已提交，等待本机定向测试。**

已在 main 落地以下代码，不再停留在设计文档：
- `backend/strategy_v2/domain/cb5m_state_machine.py`：跨 5m Bar 的蓄势、突破候选、回踩、风险门禁、触发、退出观察、失效、超时和重新入池状态流；重复/乱序/未完成 Bar 不推进；UNKNOWN/BLOCKED 不产生触发。
- `backend/strategy_v2/infrastructure/cb5m_state_repository.py`：独立写入 Strategy V2 DB，CAS revision、防并发覆盖、状态与 append-only transition event 同事务提交、事件幂等。
- `backend/strategy_v2/application/cb5m_shadow_service.py`：应用服务；只接受已导入的精确策略资产版本，从该版本 metadata 读取参数；无下单调用。
- `backend/app/strategy_v2_composition.py`：注册 CB5M repository/service factory。
- `backend/api/v1/routers/strategy_v2.py`：新增 `POST /api/v2/strategy/cb5m/shadow/advance` 和 `GET /api/v2/strategy/cb5m/shadow/{symbol}`；响应明确 `mode=SHADOW`、`order_submission=false`。
- `strategy_data/v2/strategies.json`：增加 `cb5m_accumulation_breakout_v1` 研究版策略资产和版本化研究参数；必须经现有 data-file importer 导入 DB，禁止手工改 DB。
- `tests/strategy_v2/test_cb5m_state_machine.py`：增加状态生命周期、UNKNOWN/BLOCKED、重复/乱序、超时、失效、重入池、CAS 和持久化幂等测试（本轮未执行）。

**重要边界：**
- 当前完成的是状态机、版本化配置入口、持久化和 Shadow API 的第一段垂直切片；还没有把 V1 `minute_bar` 读取、蓄势/放量/正股确认特征计算、交易日历和强赎/ST/退市风险数据接入该服务。
- API 不接受客户端自报数据契约状态；当前服务端适配器尚未接入，因此强制将外部请求质量降为 UNKNOWN。下一个实现包必须由服务端只读数据适配器产生质量状态后，才允许状态机消费 VALID 输入。
- 策略参数是研究初值（24根窗口、6%区间、1.5%均线压缩、0.8量能收缩、1.5倍突破量等），未做回测校准，不是实盘阈值；自动交易仍禁止。
- CB5M 实现不并入 RISK-P0-03/P0-04 交易执行/Worker 审计范围。

**下一实现包 CB5M-IMPL-02（直接开发，不再新增设计文档）：**
1. 用现有只读 `V1SQLiteMarketDataAdapter` 加载债券 5m、正股 5m 和指数 5m Bar，验证完成Bar、时间标签、source_revision、volume metadata 与跨资产对齐。
2. 实现版本化 Feature Evaluator：蓄势区间/均线压缩/量能收缩、突破量价、正股确认、回踩、退出条件；只消费已完成 Bar。
3. 将数据质量、session、交易日历、外部条款/风险未知映射为 UNKNOWN/BLOCKED；风险门禁从服务端 RiskAssessment 取证，不接受请求体直接伪造 PASS。
4. 加入历史回放入口，生成可复现的 state transition / shadow signal 结果和 MFE/MAE 观察；不写 Paper/Live 账本。
5. 用户本机先执行新增定向测试，修复通过后再接入真实本地 store.db 回放。



### 2026-12-28 CB5M-IMPL-02/03/04 第一批实现落地（代码，不是设计文档）

**状态：核心计算与审计组件已提交；真实数据源契约和 API 接线尚未完成；等待本机定向测试。**

本轮在 main 新增/修改：
- `backend/strategy_v2/application/cb5m_feature_evaluator.py`：服务端 24 根已完成 5m Bar 特征计算；检查 exchange_ts/ingested_ts、provider、source_batch_id、时间单调性、Bar 完成状态、量能 provenance、正股 exchange_ts 精确对齐、session/calendar、强赎/ST/退市/流动性和服务端 RiskAssessment；缺失/异常返回 UNKNOWN/BLOCKED，不接受 legacy market_tick.ts。
- `backend/strategy_v2/infrastructure/cb5m_v1_store_reader.py`：只读复用现有 `store.load_minute_page(asset, code, "5")` 读取真实 minute_bar 和成交量元数据；明确标记 `LEGACY_INGEST_ONLY`、无 source_batch_id、无 exchange_ts、live_signal_eligible=false。它只用于离线数据盘点/研究，不能转成盘中 FRESH。
- `backend/strategy_v2/application/cb5m_shadow_execution.py`：合成成交按买卖方向使用卖一/买一、价差、额外滑点、单边费率和可成交额门槛；固定 3/6 根窗口计算 15m/30m MFE/MAE、收益及 STRUCT/FADE/NO_FOLLOW，窗口未满返回 PENDING。
- `backend/strategy_v2/infrastructure/cb5m_shadow_ledger.py`：在 Strategy V2 DB 建 append-only Shadow event ledger，事件类型 SIGNAL/SYNTHETIC_EXECUTION/EVALUATION/STRATEGY_ROLLBACK；按 event_id 幂等，禁止 execution_authorized_snapshot=true，记录 mode=SHADOW/order_submission=false。
- `backend/strategy_v2/application/cb5m_shadow_pipeline.py`：将服务端特征、既有状态服务、合成成交与追加式事件账本串接；只写影子事件，不导入/调用 Paper、Live、Broker 或订单执行模块；支持追加式固定窗口评估事件。
- `cb5m_shadow_service.py` 增加只读版本化配置访问方法。
- `cb5m_state_repository.py` 修正 transition commit 中 next_state 赋值顺序错误。
- 新增 `tests/strategy_v2/test_cb5m_shadow_pipeline.py` 覆盖合成成交、流动性/报价缺失、结构假突破、固定窗口未完成、事件幂等、execution_authorized 锁和 legacy 数据降级。**尚未执行 pytest。**


- 追加修正 `7897d8ea26f68d41afbf5f87e226e925572ec037` / `915fd88610519e0c024bb4a04c69bfec3c13b5d9`：事件时间/入库时间必须是UTC；校验事件时间新鲜度、入库延迟、正股同一 exchange_ts 对齐、session 与 Bar 时间一致、午休阻断；成交量元数据改为逐Bar调用现有 `validate_minute_volume_metadata` 白名单验证，不再信任布尔型 `volume_metadata_valid`；RiskAssessment 必须带 assessment_id。追加 `e09007ea872fe55ebb34edc09f4fa98073f4f2c5` 提供显式追加式 STRATEGY_ROLLBACK 事件入口。15m 与30m MFE/MAE现已分字段，3根Bar不伪装成30分钟数据。

**明确未完成/不可越过的边界：**
1. V1 `minute_bar.dt` 没有双时间戳/源批次；Reader 只能读取 legacy bar 时间，不可生成合格实时信号。正常盘中触发必须等 Provider/Data Contract 提供经认证的 exchange_ts、ingested_ts、source_batch_id。
2. 当前 5m Reader 未把 15m/指数 Bar、交易日历正式交易日批次、强赎公告完整历史、ST/退市 PIT 快照接入；相关缺项必须 UNKNOWN/PARTIAL。
3. `CB5MShadowPipeline` 目前是应用服务组件，尚未注册 Composition Root，也未替换现有外部请求 Shadow API；API 仍不能接受客户端自报时间/质量/风险 PASS。完成可信服务端数据 Provider 前，不开放盘中信号入口。
4. 合成成交目前是基于盘口快照和固定额外滑点的参考模型，不是完整队列/深度撮合；需要在有可信盘口历史后增加分档冲击、成交概率和部分成交模拟。
5. 15/30m 评估组件已独立追加事件，但尚未有历史回放调度器自动收集后续 Bar 并回填事件。
6. 池级10交易日/150触发样本、两个时段覆盖、胜率/期望值/假突破率、异常泄漏率和回滚阈值尚未运行验证；不得宣称 Shadow Gate 通过。
7. 不做 DB 手工改写/迁移，不写 Paper/Live 账本，不触发真实委托，不改 execution_authorized。

**本轮提交：**
- `b50476ddc2eb6d86ee1ea302d073da3b32ee1c90` 修复 state repository transition commit。
- `2fe5b20e126b333f1e61ecf988737ec04ad7b06c` 服务端特征评估器。
- `bac1f4c62234782bf6b22967882859a37736cf94` 追加式 Shadow Ledger。
- `1ee20fd2ce21c7cd146b10ba0f711b533fcd0a1b` 合成成交与固定窗口评估。
- `3a0153933d5f48a0b70a0ac3f2b82a0f2cfb486a` V1 store 只读 5m Reader。
- `86c00a09fc1d707a65dcc60a4049f4d5ec0a2ec6` 新增定向测试。
- `256673e0d644d66fb96fdcf7f1513d4eeba3fe89` Shadow Pipeline。
- 后续修正：`35d291f024da205cc11fd0786916e6649e5ebd7d`、`8d87401248f107418f185ef038ea9df27b513bec`、`0951ed90d2e0de452be90b454cb446581f9bcd99`、`b8d17369ef85ec448c0d76e5dfa94f9d016c4b72`。

**下一步直接实现：**
A. 补齐可信 Provider 适配器契约（bar close/exchange_ts/ingested_ts/source_provider/source_batch_id/completed/volume metadata）；旧 V1 Bar reader 保持离线-only。
B. 增加基于正式交易日历和可信 as-of 快照的 server-side risk/data quality provider；RiskAssessment 不能由 API body 构造。
C. 在 Composition Root 注册 Shadow Pipeline，新增只读 Shadow 事件查询 API；advance API 只能从服务端数据 Provider 拉取数据，不接收客户端 observation。
D. 增加历史 replay runner 和自动 3/6 Bar evaluation worker，结果只追加事件。
E. 先让用户本机运行新增定向测试，修复后再跑本地 store.db 离线覆盖率报告；不运行 Actions/build。


- 继续接线（2026-12-28）：`58cb7e9aee47a9cce30e6262b0d8f81b259b5e94` 新增 `CB5MShadowMarketDataProbe`，复用现有只读 `V1SQLiteMarketDataAdapter` 检查真实5m Bar覆盖、数据revision和成交量元数据，但强制输出 `LEGACY_BAR_TIME_ONLY` / `exchange_ts_available=false` / `live_signal_eligible=false`。
- `535a2d364d49a120e09dd14e9157d897d9037a54` 在 Composition Root 注册 Shadow Ledger、Pipeline 和 V1 probe。
- `e5f1ebdbd4c3e970fb41dee238b913a38d17429b` 停用客户端提交 observation 的旧 `POST /cb5m/shadow/advance`（410）；新增服务端 `GET /cb5m/shadow/scan/{symbol}`，仅从V1只读库探测Bar并写入UNKNOWN影子证据，不会把 legacy dt 送进特征计算；新增 `GET /cb5m/shadow/evidence` 按 signal/batch 查询追加式账本。
- `294707edc92e6210367560a0d47ca43562b1dcca` 修复 Pipeline 触发证据中 breakout_bar_low 丢失。
- `926a9507e551dac4bbc33bd2d04e394652ff2ff4` 增加 legacy probe 不得晋升为实时信号的定向测试。
- 当前API已具备服务端读取和UNKNOWN审计闭环，但由于 V1 数据缺少真实 exchange_ts/ingested_ts/source_batch_id、正股Bar可信映射、正式交易日历与PIT风险快照，预期只返回UNKNOWN；这不是盘中Shadow Gate通过。下一步补Provider契约/认证源适配，不得用V1 bar label伪造。

- 后续加固：`17b65b1848829e2db0d3f683166351da3836e0b6` 修复 Composition Root 导出格式；`358c060be40344bde1514ca0798af237b56de16b` 将 pool_tier 纳入 signal_id，避免两个池同一行情批次发生身份碰撞；`d141ee194627e9db42426ab39ded533fa454c283` 让账本幂等比较覆盖 event_type/signal_id/pool_tier/strategy_version/source_batch_id/exchange_ts/payload 全部身份字段；`62f10f8ec71cd56643576efe358794efffd9b338` 增加跨池身份冲突测试。
- 风险门禁再收紧：`92d0baf3d67480461a6ae1370ebefcde942f5754` 将强赎临界状态 `CALL_NEAR_THRESHOLD` 和任何非PASS流动性（包括WARN_THIN）列为硬阻断，并校验ingested_ts单调和不晚于当前时刻；`430199f0380b6db4fa38f879a5e5aab22d1bf25f` 增加高溢价博弈池仍必须遵守强赎/流动性硬门禁的测试。
- `6dcde3c163745c28b1779b5225ee9b3150582868` 新增两池独立Shadow Gate评估器，按“10个交易日 OR 150条TRIGGERED信号”检查样本，另外强制覆盖早盘/午后窗口、stale leak=0、审计追溯100%、硬过滤覆盖≥99%；精确分位数统计MFE/MAE和假突破率。由于目前没有完整合成平仓成交/双边净收益，经济门禁明确为NOT_EVALUABLE，不能通过。
- `3a663ba28b1fb63679bdf22045bf6d30376b91a2` 新增 `GET /api/v2/strategy/cb5m/shadow/gate`；`c60eb8cef860ab322c3fc727f5fd996c320e9dd1` 增加两池隔离和经济证据必需测试；`2420de7dfcce06064df832ac89fa652be7e3b6be` / `fd5ae4a76e57f92a433f4e1155ca0d6b3a6838cc` 让Gate读取最近5000条事件，而非从最早事件开始。
- 新增服务端只读扫描入口：`GET /api/v2/strategy/cb5m/shadow/scan/{symbol}?strategy_id=...&strategy_version=...&pool_tier=LINKAGE_CORE`；旧客户端 `POST /cb5m/shadow/advance` 返回410。扫描只读取真实V1 5m Bar覆盖和revision，并明确legacy时间语义，随后记录UNKNOWN证据。注意：当前Gate报告基于最近5000条事件，达到5000条会提示可能截断；尚无分页/聚合索引。

- Gate评估器再收紧：`7189c9794349206e81b9c5efe19e7c8b5f2837d9` 仅把同时满足FRESH、FULL、risk_gate PASS、source_batch_id和exchange_ts齐全的TRIGGERED计入样本与时段覆盖；`d984313ebc65691f9e3d4580113348588c895ec7` / `1b286baf01641e8505727b68893e238a1e7c1db9` / `37f28a2242fede0e3202e2ced76350e23cd005de` 修正对应验收测试和报告字段格式。Gate报告因此不会被UNKNOWN或不可追溯信号凑够样本。
- `2420de7dfcce06064df832ac89fa652be7e3b6be` 增加账本 newest_first 查询，`fd5ae4a76e57f92a433f4e1155ca0d6b3a6838cc` Gate API读取最新5000条；`79c101b6dccf43c00829cb8dbe256f0a280c19db` 清理probe无用import。

- Gate报告补全：`3e0be6444c4513b46049a56c722cf5211859b611` / `7449c095cdea48429f07337bd42b635f820fa0be` 增加 STRUCT/FADE/NO_FOLLOW 分类计数，并显式输出滑点后胜率、费用后期望值为NOT_EVALUABLE及缺少配对合成退出成交的原因；报告不会把尚未实现的净收益字段省略或填0冒充结果。

- 假突破参数版本化：`b8b9b5df0d65c214a8654c7364967222e973ca8b` 扩展 `CB5MConfig`，兼容历史策略版本（旧版本参数保持None，不允许执行窗口评估）；`fb74eaf0a0b6fd5f582d8f61d45d7f323829f067` 在 `strategy_data/v2/strategies.json` 增加新版本配置字段：6根观察窗、MFE最小1%、量能收缩0.65、价格停滞0.15%、正股弱势阈值0%；导入器识别文件摘要变化后应追加不可变策略版本，不覆盖旧版本。尚未执行导入。
- `f2925ffac965e90a6a33ed25c2830db132119200` 让假突破函数接收价格停滞/正股弱势阈值；`3b8b7c61b08bc2a255a626bbf022d634c0f9cff9` 将自动评估改为读取精确导入策略版本中的全部阈值，旧版本缺少参数时明确拒绝评估，不使用代码默认值；`0bc199c2ebbbbdceba6ece007552a64a696d919a` 增加旧版本拒绝未版本化评估参数的测试。

- 增加版本化评估正向测试：`35d7e7e8c9cb932d717c8e6e01a024a7f6521a7e` 验证 Shadow Pipeline 从精确导入版本读取假突破参数，并把评估作为独立EVALUATION事件追加。新 `strategies.json` 内容尚未导入DB，故需要先通过现有 `strategy_file_import` dry-run/正式导入流程产生新版本；旧版本继续保留，不能手改数据库。


## CB5M Shadow 后续实现记录（2026-12-28，测试基线之后的新增代码）

**本轮基线说明：** 用户已反馈上一轮测试全部通过；该反馈仅覆盖本轮修改前的代码。本轮新增代码未运行 pytest、build 或 Actions，状态为“待本地验收”，不得沿用上一轮通过结论。

### 已实现

1. **可信 Provider / 风险快照契约**
   - 新增 `backend/strategy_v2/application/cb5m_provider_contract.py`：定义 `TrustedCB5MBar`、`TrustedCB5MRiskSnapshot` 和 `CB5MDataProvider` Protocol。
   - Bar 必须提供 UTC aware exchange_ts/ingested_ts、完成状态、来源批次、Provider 契约版本、Provider 证据 ID、成交量来源/单位/模式/周期；仅 `time_semantics=EXCHANGE_EVENT` 且 `provider_contract_status=VERIFIED` 才可进入特征计算。
   - 风险快照必须有版本化 Provider 证据、assessment_id、来源证据列表和 UTC as-of；缺失/未认证/过期/未来快照 fail closed。
   - 显式提供 `legacy_time_semantics() = LEGACY_INGEST_ONLY`；没有把 V1 SQLite ts 或 bar label 转成 exchange_ts，也没有声称已认证 EastMoney/Sina/Tencent 时间字段。
   - 特征追踪保留债券、正股、风险快照的 Provider 版本及 evidence IDs。
   - 当前没有经过认证的在线 Provider 实现，故真实盘中入口仍不可用；这属于预期安全状态，不可用测试样例冒充真实 Provider。

2. **配对合成退出成交**
   - `CB5MShadowPipeline.append_window_evaluation` 在6根窗口完成后，从同 signal_id 的 BUY `SYNTHETIC_EXECUTION` 读取真实影子入场证据。
   - 仅在入场可执行时，使用窗口末 Bar 的 best_bid/best_ask/available_notional 模拟 SELL；报价/深度缺失或退出不可成交时，明确记录失败原因，不使用 close 价替代盘口。
   - 退出成交独立追加 `SYNTHETIC_EXECUTION` 事件，记录配对入场 event ID；EVALUATION 追加 round_trip_executable、round_trip_reason、双边手续费合计和 net_return_after_costs_pct，不回写原信号/入场事件。
   - 费用后净收益基于买卖两端合成执行价，并分别扣除入场与退出手续费；不把 spread/slippage 重复扣费。
   - Gate 现可统计已配对样本的费用后胜率、期望值和样本数；由于收益门槛尚未作为策略版本参数导入，经济 Gate 仍保持 false，并明确显示 `VERSIONED_ECONOMIC_THRESHOLDS_REQUIRED`，不会擅自定义盈利门槛。

3. **新增回归用例（尚未运行）**
   - Provider 未认证/legacy 时间语义拒绝。
   - 特征评估器对 Provider contract 未认证 fail closed。
   - 入场/退出配对、SELL 盘口报价、双边费用和独立退出事件。
   - 现有策略版本阈值读取及池隔离用例保留。

### 本轮提交

- `171faacc8a951bc7052e6339f8a160b599a72c00`：可信 Provider 与风险快照契约。
- `a62102780f32c0b2d905dd5ed02cac3a2385b7cd`：特征评估强制校验 Provider / 风险证据。
- `8923be16b2142893fee9a76608e0c27a6be8ab2f`：配对合成退出成交。
- `26439219a11dcd40d019fc4830a70e986eea3505`：Gate 统计配对费用后经济指标但不臆造门槛。
- `1f805896efb2c602e89fc412f8977be309854e48`：更新可信输入测试样例。
- `dc4af567ddd18af449981eef19b36ef3f3cc0da9`：新增 Provider 与 round-trip 定向测试。
- `3eaff175d79d61d38d43cd0cd861f480f7d52a37`：保留 Provider/risk evidence identity 到特征追踪。

### 尚未完成 / 下一步

- **P1 Provider 真实适配器**：审计 EastMoney/Sina/Tencent 原始响应、字段语义、时区、批次、完成Bar和成交量单位；没有权威契约证据前继续 UNKNOWN，不得启用盘中触发。
- **配对经济 Gate**：把允许使用的 round-trip win-rate / expectancy / 样本量等门槛加入版本化策略资产，经 dry-run/正式导入生成不可变版本后才可参与 Gate 判定。
- **回放评估调度器**：新增持久化 3/6 Bar 任务队列、租约/fencing、迟到Bar/缺Bar/午休/节假日处理、重启恢复和幂等评估；调度与实时扫描解耦，异常不得阻塞主循环。
- **VWAP 反抽假突破条件**：需先接入可信 VWAP 和版本化阈值，不得从不完整Bar推导。
- 本轮所有新增测试由用户在 Windows 本机执行；回传结果后再修复。盘中实时 Provider 验收在有认证适配器后进行。


### 回放调度与执行成本版本化（2026-12-28，继续实现）

1. **持久化 3/6 Bar 回放任务队列**
   - 新增 `backend/strategy_v2/infrastructure/cb5m_replay_task_repository.py`，在 Strategy V2 DB 创建独立任务表；以 `signal_id + window_bars` 唯一约束实现幂等入队。
   - 任务记录池、策略 ID/版本、标的、scope、触发 exchange_ts、批次、参考入场价和突破失效价。
   - 使用 `BEGIN IMMEDIATE` 原子领取、lease owner/expiry/fencing_token、attempt_count；过期租约可重领，旧 Worker token 无法完成或覆盖新 Worker 的任务。
   - 任务状态 PENDING/CLAIMED/COMPLETED/FAILED，失败按有限次数退避，任务和评估结果事件分离。

2. **独立回放 Worker**
   - 新增 `backend/strategy_v2/application/cb5m_replay_scheduler.py`，提供 `run_once` 和独立 `run_forever`，不进入实时扫描主循环。
   - 仅接收可信、已完成的债券Bar及同时间戳正股证据；校验 Provider 版本一致、exchange_ts严格递增、触发后第一根必须为下一根5m Bar、窗口Bar间隔连续5分钟、ingested_ts单调、成交量来源可信、正股时间对齐。
   - 午休/隔夜/缺Bar导致窗口断裂时不拼接为连续15/30分钟窗口；任务进入退避重试，达到最大尝试次数后FAILED。
   - Worker 只有在追加完成的EVALUATION事件后才将任务置为COMPLETED；异常隔离、有限退避；完成/重试时重新核验租约，避免耗时任务越过lease仍写成功。
   - Composition Root 新增 replay repository/scheduler factory；Pipeline 在触发后幂等排入3根和6根窗口任务。没有可信 Provider 时不会产生真实触发任务，context_loader仍需由认证 Provider 适配器提供。

3. **回放进度事件与版本化执行成本**
   - 窗口未完成时，EVALUATION事件使用基于已观察Bar时间戳的进度 event_id；后续窗口完成时追加独立 complete 事件，不覆盖/冲突覆盖旧事件。
   - `CB5MConfig` 新增版本化 `shadow_extra_slippage_bps`、`shadow_fee_bps_per_side`、`shadow_minimum_notional`，要求三项完整提供；历史策略版本缺少参数时合成入场明确不可执行。
   - `strategy_data/v2/strategies.json` 暂加研究假设：额外滑点15bps、单边手续费5bps、最小盘口名义金额10000；这些是待校准参数，不代表真实券商费率/冲击模型，且文件尚未导入DB。必须通过既有策略文件导入流程生成不可变版本。
   - 入场/退出事件均保留盘口价、可用名义金额、参考价、最小名义金额及配对事件ID，供复核；费用后收益只在双腿均可执行时计算。

4. **新增回归测试（未运行）**
   - `tests/strategy_v2/test_cb5m_shadow_replay_scheduler.py`：幂等入队、租约过期重领、旧 fencing token 拒绝、窗口未就绪退避、可信连续窗口完成。
   - `tests/strategy_v2/test_cb5m_shadow_pipeline.py`：补充 Provider 认证和配对退出/双边费用用例。

**当前真实边界：** 调度队列、Worker 核心和Composition factory 已实现；还没有认证的在线 Provider/context_loader 实现，也没有把 run_forever 自动启动到现有 WorkerSupervisor。因此当前属于“调度核心已实现、运行时 Provider/生命周期接线待完成”，不能宣称自动盘中回放已上线。新成本参数文件未导入DB。本轮新增代码未运行 pytest/build/Actions，等待用户本机定向验收。

**本批提交：**
- `98c439b2b57e351179c11edcedb9a2c9507a9b3f`：持久化、租约与 fencing 回放任务仓储。
- `7c58011af0733ca762eddea767ce5ff43d9514cc`：回放任务处理 Worker。
- `a9d328c92bd98eb7f0b401fdaa27d8c0c3c9a53e`：Pipeline 触发时排入3/6 Bar任务。
- `074370c2801151bcd8e197e34a8433d19a2e417b`：Composition Root注册。
- `0e674a2c639b5bcd91a7dbf9daa388e673b0b1b2` / `bca201e3d602349c530571fcc748ee6e5c66ac0c`：调度队列测试。
- `f47159761816f665e119b251f3722d0475dbd0ac` / `88954f68e706c9810f8b68a527c20e5e2544a9f1`：回放窗口可信度与连续性校验。
- `996646b8d15de950980fda8b4c2133791f4ab6d3`：修正Worker异常隔离和完成时租约复核。
- `e200775b3f697d73aa522e2f00d3b260ed75b71d` / `17888cc0d1b2e9bb4603345ba8e09c93442dacc6` / `097fbd5e10a732ad61ab1c7352b7cc83161f632c`：执行成本参数版本化及盘口证据。
- `ad4ebf4f9be94886155cec5615a178336f603de6` / `a039cee7efe09e2ecb31ada7c1e40c7232721330`：配对成交测试和事件追溯修正。


### CB5M Shadow 前端只读闭环（2026-12-28）

- 新增 `frontend/src/api/cb5mShadow.ts`：对 scan/evidence/gate 三个现有接口提供独立、带类型的 API 客户端；扫描参数明确绑定 symbol、策略 ID/版本和 pool_tier。
- 新增 `frontend/src/views/CB5MShadowView.vue`：展示 `LINKAGE_CORE` / `SPECULATIVE_GAMBLE` 独立 Gate、样本数、早盘/午后覆盖、审计追溯、硬过滤、假突破分类、MFE/MAE 分位数、费用后经济性状态和追加式证据列表。
- 数据质量显示区显式区分 exchange event time、`LEGACY_INGEST_ONLY`、`UNKNOWN`、`PARTIAL`、`FRESH`；缺少交易所事件时间时不显示实时通过状态。所有百分比、统计、门禁结论均直接展示服务端值，前端不重算。
- 页面提供服务端只读 scan 操作，默认策略 ID 为 `cb5m_accumulation_breakout_v1`、版本1（实际能否读取取决于本机策略资产导入状态，可编辑）；不调用 observation 写入接口。
- 预留 T+0 卖出风险卡与15m买入准入卡，明确阻断/只读，按钮禁用，不接交易下单接口。
- `frontend/src/router/index.ts` 注册 `/cb5m-shadow`；`frontend/src/App.vue` 将其加入“实验与验证”导航。
- `frontend/src/api/http.ts` 对旧 `/cb5m/shadow/advance` 的 HTTP 410 给出明确迁移提示；没有为410增加重试。
- 本批直接提交 main，未运行 npm build、pytest 或 GitHub Actions；需用户本机验收。另需检查后端是否已部署包含三个 Shadow API 的同一 main 版本。
- 提交：`05edf112f151be44f38b81f5da55fb6bba0e48df`（API client）、`0a6e5f216f0713051f1ae17c3c8e9b523dbeeafc`（页面）、`b87e466a5a9214f0264d62b34976ee1b439cb46c`（路由）、`f378e53b3c5a538ade2f615cc4f576b4488e2536`（导航）、`f726cdea1f9acb7145f9aa16676fe467d5bcd003`（410提示）。

- 页面静态复核修正：旧 V1 探测返回的真实语义是 `LEGACY_BAR_TIME_ONLY`，前端现按该值原样展示；未执行扫描时语义显示 UNKNOWN。切换两池时清空上一池扫描结果，避免把一个池的 scan 结果误显示在另一个池。
- 补充提交：`a2b0ffa2088d66b7e7d8857210f758e8c1b83c08`（旧 Bar 时间语义标签）、`c4f05ffee34ffd6644978f2a7825ce91dc2150de`（切池清空 scan 结果）。

- 前端静态检查调整：将两池切换 watcher 放到响应式状态声明之后，避免引用声明顺序问题。提交：`28b361f0b78d8514a933a5695a2c3fb6ea4d6a47`。该修改仍待本机 TypeScript/build 验证。


### CB5M Provider 注册与 Replay Worker 生命周期接线（2026-12-28，继续实现）

1. **Provider 注册边界**
   - 新增 `CB5MProviderRegistry`：默认无 Provider，健康状态为 UNKNOWN；仅允许通过应用组合层显式注册。
   - 注册时必须同时核对 Provider 自报 VERIFIED、契约版本和 evidence ID，且具备 `load_completed_bars`、`load_risk_snapshot`、`load_replay_context` 三个接口；不提供任何 HTTP 注册入口。
   - 重要边界：即使未来注册了 VERIFIED Provider，当前 scan HTTP 路由仍在使用 legacy V1 probe，因此 registry 的 `live_signal_eligible` 始终为 false，`live_scan_status=NOT_WIRED`。不能仅凭 Provider 注册就放开盘中触发。
   - 当前没有任何真实供应商适配器注册；默认 API 必须返回 UNKNOWN。

2. **Replay Worker 生命周期**
   - 将独立 CB5M Replay Scheduler 接入 `worker_supervisor`，使用 `SA_CB5M_REPLAY_WORKER_ENABLED=1` 显式启用。
   - 只有已注册且 VERIFIED、具备 replay context loader 的 Provider 才能启动 Worker；未配置 Provider 时明确记录日志并保持不启动，不会用 V1 legacy bars 运行回放。
   - Worker 使用独立 stop Event/thread；停止超时保留存活线程句柄，阻止重复启动；停止成功后才清空句柄。
   - Replay Worker 是可选研究服务，启动失败单独记录，不应拖垮行情同步、告警和其他 Paper 服务。
   - 生命周期停止结果加入 `stop_background_services` 返回值；新增只读 `GET /api/v2/strategy/cb5m/shadow/provider`，返回 Provider 状态、Replay Worker 状态和始终关闭的 execution authorization。
   - 扩展 `CB5MDataProvider` 契约，增加 `load_replay_context(task)`。

3. **前端 Provider/Worker 健康展示**
   - Shadow 页面新增 Provider 契约状态、盘中扫描接线状态、Replay Worker 状态。
   - Provider 即使为 VERIFIED，若盘中 scan 尚未通过 Provider composition 接线，仍显示 `NOT_WIRED`，不能误解为可盘中触发。

4. **新增测试（未运行）**
   - `tests/strategy_v2/test_cb5m_provider_registry.py` 覆盖默认 UNKNOWN、拒绝未认证 Provider、契约版本/evidence ID不匹配、显式注册和注销。
   - 本批未运行 pytest、npm build 或 GitHub Actions；由用户本机验收。

**本批提交：**
- `1858e26ad1ed052ee00d5ef5891e4de09622985b`：Provider registry。
- `66fa323e47592ed90e71226f154081df55315e78`：Provider replay context port。
- `7ba2a45b3c9c64cac8bedb72aaabb80bd418a93e`：Composition Root 注册。
- `5b34ba832f85c437c560775ec719021c14187a8d`：Worker lifecycle 初接线。
- `c8a674409dc2911a7366f7a3ae89050b5b59ffe4`：修正 Worker supervisor 全局状态声明位置。
- `522f628d1facf61df6d3fd5cea2932664731ec12`：Provider/Worker 只读状态 API。
- `9abed732bf55ddf485a7b000518295f0b6404f98`：Provider registry 测试。
- `3cddac342a6f9cb46a5359ce368e0a008e17b81e`：保持 live scan 未接线时绝不授权。
- `b6459b78ce64043592da31986e3773c789ecbeca`：更新 Provider fail-closed 测试。
- `996cf55ab4ef292a0a46cfb9eb6919175109467c`：前端 Provider/Worker API client。
- `d6aeac8aa9f30231cc1eb9c40adbfc40d9699008`、`896842828461404049c72a81348bda36360cedb9`：前端 Provider/Worker 健康展示。
- `efbcac23ee03359dbfce917af0775dc2477da832`：隔离可选 Replay Worker 启动失败。

**剩余真实工作：**
- 仍需基于官方/可验证数据契约完成具体供应商适配器，不能以 registry 或模拟 Provider 代替。
- 仍需将 scan 服务端路由改为读取可信 Provider、交易日历、正股映射和独立风险快照；此项完成前 `live_signal_eligible=false`。
- Worker 当前仅具备生命周期接线点；无 Provider 时不会启动。提供真实 Provider 后再做端到端回放、lease/恢复和 shutdown 验收。

- Worker 生命周期并发收口：增加独立 `_cb5m_replay_lock` 串行化 start/stop/status；停止超时保留 thread 句柄，避免 shutdown/start race 产生重复 Worker。提交：`f65e38439bdb7102f4398e91b781bc0587547128`、`3a42f86a541bb2684de7ec512fcdf700021472fb`。

- 最终收口：Replay Worker start/stop/status 由独立锁保护，前端刷新会清除旧 Provider 错误提示。提交：`f65e38439bdb7102f4398e91b781bc0587547128`、`3a42f86a541bb2684de7ec512fcdf700021472fb`、`10b8d5560f126a17e74dcf6d39d9816244125c27`。当前 main 最新 SHA：`10b8d5560f126a17e74dcf6d39d9816244125c27`。

- Provider 注册安全加固：Registry 现在必须同时命中代码内显式批准的 provider_id / contract_version / evidence_id allowlist；默认 Composition Root 的批准清单为空，因此目前任何供应商都不能仅凭自报 VERIFIED 注册。即使后续登记，盘中 scan 仍为 NOT_WIRED，只有 replay context 可作为 Worker 启动条件。测试补充覆盖未列入批准清单及证据不匹配。
- 追加提交：`d3910d373267276f60d719d63aa5c044835960de`（批准证据 allowlist）、`6c38b45e5768ce241b4582997e8cf88c12fc1a4c`（allowlist 测试）、`d233923f1d91d85f47af37a8be22ff87825a247b`（测试 provider_id 修正）。


### CB5M 既有行情源时间语义审计（2026-12-28）

- 审阅 EastMoney / Sina / Tencent 的原始 K 线解析与现有源测试：三者当前均输出数据源 K 线时间标签，未提供足以证明其为交易所事件时间的正式字段契约；Sina/Tencent 解析为无时区 datetime，EastMoney 标准化也未保留原始时区/批次/接收时间证据。
- EastMoney 快照请求字段不含明确事件时间；Sina/Tencent 快照解析同样不能以本地接收时间代替 exchange_ts。
- 明确 `MarketBar.timestamp_timezone` / `timestamp_semantics` 默认值只是领域对象默认，不是供应商认证；现有标准化不生成 source_batch_id、ingested_ts 或 bar 完成证据。
- 新增 `docs/CB5M_PROVIDER_TIME_SEMANTICS_AUDIT.md`，列明逐源字段、已知/未知语义、风险、接入准入证据清单和当前安全状态。
- 当前结论：`CODE_REVIEW_COMPLETE / VENDOR_EVIDENCE_PENDING / LIVE_PROVIDER_NOT_APPROVED`。不将任一现有时间标签映射为 `EXCHANGE_EVENT`；Provider allowlist 保持空；CB5M live scan 仍为 `NOT_WIRED`。未改变旧行情行为、未迁移数据库。
- 本轮只做代码审计与文档固化，未运行 pytest、npm build 或 GitHub Actions；本机验收仍由用户执行。
- 提交：`96fd5ec6534d2bfde1b2363d373d7ffa1af3eb09`（Provider 时间语义审计文档）。


### CB5M 服务端扫描上下文准入装配（2026-12-28，继续实现）

**已实现：**

1. 新增 `backend/strategy_v2/application/cb5m_scan_readiness.py`，将扫描前置证据独立为应用服务，逐项返回 Provider、已完成5分钟Bar、交易日历、债券—正股映射、独立风险快照的状态和 reason_code。
2. Bar 准入强制：
   - 仅接受 `TrustedCB5MBar` 或满足 `EXCHANGE_EVENT`、`VERIFIED` 的原始映射；
   - 每根 Bar 的 provider_id / contract_version / evidence_id 必须与注册表批准身份一致；
   - 24根 Bar 必须按交易所时间严格递增、无重复、连续300秒；ingested_ts 单调且不早于 exchange_ts；
   - 拒绝未来Bar和超过420秒的陈旧Bar；陈旧状态单独显示 `STALE_ALERT`。
3. 风险快照必须是可信类型/映射、契约版本和 evidence_id 与当前批准 Provider 一致、时间不晚于最后一根Bar且不陈旧，并且风险状态必须为 PASS；否则 UNKNOWN / STALE_ALERT / BLOCKED。
4. 日历适配端口要求 VERIFIED、calendar_version、evidence_id、valid_for_date、trading_day 和有效交易时段；日期必须与上海本地当前交易日一致。非交易时段显示 CLOSED，不当作行情断流。
5. 正股映射端口要求 VERIFIED、债券代码精确匹配、有效六位正股代码、mapping_version 和 evidence_id。
6. Composition Root 已提供 `cb5m_scan_readiness_service()`。目前日历与映射端口仍显式为 None；Provider allowlist 默认空，所以生产环境仍然返回 UNKNOWN。这是预期状态，不用 V1 字段补齐可信上下文。
7. `GET /cb5m/shadow/scan/{symbol}` 已返回 `scan_readiness.components` 和逐项阻断原因；旧 V1 probe 仍只做覆盖展示，传入 Pipeline 的仍是空 Bar、UNKNOWN session、未验证日历和 UNKNOWN 风险，不会产生有效触发。
8. 前端 API 类型和 Shadow 页面已增加五项准入状态卡片，展示各自状态与原因码；即使上下文检查全部 PASS，页面也明确提示特征评估尚未接线。

**新增测试（未运行）：**
- `tests/strategy_v2/test_cb5m_scan_readiness.py` 覆盖默认 UNKNOWN、无日历/映射时拒绝就绪、拒绝 legacy 时间语义、上下文就绪也不授权执行、拒绝跨 Provider 证据。
- 本轮未运行 pytest、npm build、GitHub Actions；请在 Windows 本机执行验收后回传日志。

**边界和后续：**
- 当前只是扫描上下文准入装配，不是实时特征评估接线；`feature_evaluation_wired=false`、`live_signal_eligible=false`、`execution_authorized=false`、`order_submission=false` 固定关闭。
- 下一步应先审计并复用现有债券—正股映射数据的 PIT 有效期/来源证据，再建立有版本与证据的交易日历 Resolver；不得把当前 V1 静态映射直接标为 VERIFIED。随后才可将可信 Provider 的债券/正股 Bar 和风险快照传入 Feature Evaluator，并逐项验证池隔离、午休/节假日、数据迟到和回放连续性。
- 未修改现有 EastMoney/Sina/Tencent 历史行情逻辑；未执行数据库写入、迁移或交易动作。

**本批提交：**
- `c644553a4f7548e8479289eb2cefa24975104d42`：新增 CB5M scan readiness application service。
- `1fbcac2ba5353e90f254a309aa52865d6dcfe5b5`：Composition Root 装配。
- `8f1f39ca64862c2aff8ff230a5afd8ec4b398b23`：Scan API 返回逐项 readiness。
- `b21c45afac8d0b0a20f5f792b7939fff129eedc9`：新增准入服务测试。
- `9c25850cebaf370210c2c1a6a1d40a1381a3f8d2`、`ce7a6cc300e46de0b8d561c19e7edb976f9d73be`、`b447b9adcdf922d5255dba628578e6040e2727ef`、`03bb9d7cb48bb5c5531f75e18c1d3923b3d2adc5`、`36003fe381c68461f893f2aca02ba94f613db7d8`、`e4e54f31885ccde4c8ce05deca0410a237ca6fad`、`8998dcad3420bd0efd2604d0c3d92f4190198df3`：Provider 身份绑定、可信对象验证、Bar 连续性、风险/休市状态硬化。
- `6b6141999b11e728fe974a82ac70677d89d517d6`：前端 API 类型。
- `5b20442a3fd651fdc1d6708f01356d941f7e272f`：前端准入状态展示。

- 准入回归用例进一步补充：Bar 超过420秒标记 `STALE_ALERT`；交易日历返回 CLOSED 时显示 `CLOSED`，不会误报为行情断流。测试仍未运行。提交：`81dfd61160ebd0d88cdb7c67e550373219140ff9`、`e598f29dca4ff4670b019f79fdc639fb25ce1daa`。


### CB5M 交易日历与债券—正股 PIT Resolver（2026-12-28）

**源码审计结论：**

1. 交易日历：
   - `backend/domains/market/trading_calendar.py` 只按 weekday + holidays 判断交易日；日历未加载时仍可能把工作日假日视为交易日。
   - `backend/infrastructure/market_data/providers/akshare_calendar.py` 只返回交易日期集合，没有日历版本、发布批次、逐日有效日期、特殊休市和 session schedule。
   - `backend/application/services/trading_calendar_loader.py` 加载失败后仅警告并允许周末回退；此策略只能用于一般业务兼容，不可用于 CB5M 交易准入。
   - 原有 `is_trading_time` 只返回粗粒度 09:30–11:30 / 13:00–15:00，不能区分集合竞价、午休、收盘竞价、盘后和临时休市。
2. 债券—正股映射：
   - `BondStockMappingService` 直接返回 JSON cache hit；`bond_stock_map.json` 是当前值缓存，不包含有效起止日期、记录入库时间、来源版本、映射变更 ID。
   - `AkShareBondStockMappingProvider` 只读取 `bond_zh_cov_info` 基本信息第一行，输出 stock_code / bond_name，无法重建历史变更。
   - 现有 V1 历史 profile/event 数据不是已经证明的债券—正股映射 bitemporal ledger；不能仅因存在历史表或当前静态映射就标记 VERIFIED。

**本轮实现：**

- 新增 `backend/strategy_v2/application/cb5m_trading_calendar_resolver.py`：
  - 要求显式日历版本、证据 ID、发布时间、适用日期、交易日标志及 session 列表。
  - 验证发布时间不晚于查询时点；验证上海本地有效日期；要求 MORNING_SESSION / LUNCH_BREAK / AFTERNOON_SESSION 语义齐全。
  - 支持 PRE_OPEN_AUCTION、MORNING_SESSION、LUNCH_BREAK、AFTERNOON_SESSION、CLOSING_AUCTION、AFTER_HOURS 分类；区间重叠或格式不合法返回 UNKNOWN；非交易日返回 HOLIDAY。
  - 不把 AkShare date-only 结果自动提升为可信日历。
- 新增 `backend/strategy_v2/application/cb5m_bond_underlying_resolver.py`：
  - 仅从显式历史仓储 `get_history(bond_code=...)` 读取记录。
  - 要求 valid_from / valid_to、recorded_at、source_id、source_version、mapping_id、change_id 完整；按上海交易日计算有效期，按 recorded_at 排除查询时点之后才获知的记录。
  - 无有效记录、过期记录、来源字段缺失或同一最新记录时点出现冲突，均返回 UNKNOWN。
  - 明确拒绝只有 bond_code / stock_code / bond_name 的静态 JSON cache 形状。
- Composition Root 已装配两个 Resolver，但 source/history_repository 显式为 None；因此当前生产仍为 UNKNOWN，不会伪造 VERIFIED。
- Scan Readiness 现在将同一 `as_of` 传入 PIT 映射解析，确保历史时点查询不会使用“当前正股映射”替代。
- 新增 `tests/strategy_v2/test_cb5m_calendar_and_mapping_resolvers.py`，覆盖日历缺证据、午休/收盘竞价分类、date-only 拒绝、映射来源缺失、PIT + 来源证据通过、静态缓存/过期映射拒绝。并更新原 readiness 测试 mapper 接口以接收 as_of。

**状态与限制：**

- 源码审计：已完成（静态审查）。
- Resolver 代码：已新增，待本机测试。
- 生产数据源：未接入。AkShare 当前日历接口与静态 JSON 映射均不满足可信证据契约；不得改成 VERIFIED。
- 本轮未运行 pytest、npm build、GitHub Actions；未执行 DB DDL/写入/迁移或交易动作。
- 下一步：先用只读审计确认是否存在带有效期/来源/变更记录的真实映射历史表或原始公告归档；若没有，建立可版本化导入的映射历史文件/仓储方案，并取得有发布版本及 session 证据的交易日历源，再接入生产 Composition Root。

**本批提交：**
- `c94d231f37e24b0add6c43280af2acde48e863eb`：交易日历 Resolver。
- `31aa354fc692e57ace441ef8c8a1f0f4b33bfc7f`：债券—正股 PIT Resolver。
- `348632f6aee4a0033a375ea1628c1948856dfae6`：Resolver 测试。
- `0ebf539e830e49933835bf6475803eec8e55c432`：Scan Readiness 传递 PIT as_of。
- `2b035d0b1a6802bc0b661c445a0e5e13dd141d49`：更新 readiness mapper 测试端口。
- `baa1c44ae7b00ad78a79113dbeeff3173056a4d5`：Composition Root 装配。
- `c043b750fa7bb4b09af35cdf0713412a28eea68f`、`35d6e1fbfda1b8f90f61d16eb671bee0ccfb0988`：强化 session 语义和上海时区 PIT 日期。

- 后续硬化：Scan Readiness 现在保留 Resolver 返回的 UNKNOWN reason_code；午休、集合竞价、收盘竞价、假日和盘后不会折叠成行情故障，非连续竞价时段显示 CLOSED 并携带 session_state。新增午休准入回归用例（未运行）。提交：`3ab9ec2351968a157c5b9436d9f8a29834f7b703`、`0a8a621c05a47da6fee7f02f4250c4def66125aa`。


**补充：复用现有 V1 档案历史（只读）**

- 深入审计发现 bond_profile_history 确实保存了 stock_code 的历史快照、observed_at、source、change_fields_json 和 fingerprint。它是有价值的历史观测证据，不应忽略。
- 但它只有系统观测时间，没有业务有效期 valid_from/valid_to；写入代码使用无时区 datetime.now().strftime(...)，不能证明观测时间的时区。source=eastmoney_profile_sync 也只是同步来源标签，不是供应商发布版本或原始公告 ID。
- 新增 backend/strategy_v2/infrastructure/v1_bond_profile_mapping_history.py，以 SQLite mode=ro 只读读取 bond_profile_history，不创建表、不写库；输出 stock_code、source、fingerprint、change_fields 和 observed_at。
- CB5MBondUnderlyingResolver 可复用带时区的历史观测记录作为 PARTIAL 诊断，但因缺少业务有效期仍不返回 VERIFIED；若 observed_at 无时区，则返回 PARTIAL / BOND_MAPPING_OBSERVED_AT_TIMEZONE_UNKNOWN，不按 UTC 或上海时间擅自解释，也不把它用于 as-of 映射。
- Composition Root 已接入该只读适配器。若本机数据库缺少 bond_profile_history 表，读取失败会被 Resolver 收敛为 UNKNOWN，不触发建表或迁移。
- 新增测试覆盖 V1 历史快照只读读取、无时区标记、观测历史 PARTIAL。未运行测试。

补充提交：01139e4369f62a9fa93f14f79b9f251d4fcd9586、0576d5871027d88865a08f96a6c3ee77aa545dea、9cf89614d7a3d423ada1995283af55250a1d2e79、1e90977876f0f6683568a720ac47d2831be7d71e、b69f9b22ce29904e8cf570633452a1ac2da7ad9c、a3820e6cf3b6c18796b9064e8f6c5b504908fdc9、c4fba7cadda84111c1250f918efdcd94fa282d29、8c44697f33bc0fb749fa382463cc84f7007e81cb。


### CB5M 本机首轮验证反馈与修复（2026-12-28）

用户在本机对 c84eef49 版本执行 `pytest tests/strategy_v2/test_cb5m_scan_readiness.py tests/strategy_v2/test_cb5m_provider_registry.py`：11 passed、2 failed。失败原因分开处理：

1. Scan Readiness 测试桩的 `resolve_underlying` 已要求 `as_of`，但当时拉取版本的服务调用未传递该参数，导致映射组件异常并使总状态 UNKNOWN。后续主干已将扫描时点传入 PIT Resolver；本次复核确认当前 main 包含 `resolve_underlying(bond_code=bond_code, as_of=as_of)`。
2. Provider registry 测试将未在 approved catalog 的 provider_id 与已登记 provider 的版本/证据不匹配混为一个错误。实现保留两个不同且更精确的错误码；本次更新测试，分别断言 `not_in_approved_contract_catalog` 和 `approval_evidence_mismatch`。

用户在本机执行 `npm run build`，报告 CB5MShadowView.vue 两处 TS 错误：scanResult 可能为 null、模板内 pools.find 参数隐式 any。本次新增 `scanRiskGateResult` 和 `activePoolLabel` 计算属性，并显式声明 `PoolTab` 类型，避免模板中直接解引用可空 ref 和模板内类型推断。

**验证状态：** 上述修复已提交 main，尚未由用户重新拉取验证。助手未运行 pytest / npm build / Actions。

**本次修复提交：** `1641389021b26d47b6e4e37d57a0f37636c0eed7`（前端模板类型）；`da925ca8a2463f7a1e2028107d05e3c8239d3d9a`（Provider registry 测试断言）。


### CB5M Scan Readiness 总状态汇总修复（2026-12-28）

- 用户本机诊断确认 Provider=VERIFIED，bars/calendar/instrument_mapping/risk_snapshot 均为 PASS，reason_codes 为空，但总状态错误返回 UNKNOWN。
- 根因：总状态判定错误地要求所有组件都等于 PASS；Provider 的认证状态按契约应为 VERIFIED。
- 修复：总状态要求 Provider=VERIFIED，其余四项均为 PASS；不把 VERIFIED 改写成 PASS，不放宽 Provider 认证。
- 回归测试同步断言 Provider=VERIFIED、其余组件 PASS，并继续确认 feature evaluation 未接线、live signal、execution 和 order submission 均关闭。
- 本次未运行 pytest、npm build 或 GitHub Actions；等待用户本机验证。


### CB5M Shadow 前端只读落地（2026-12-28）

- 新增 `frontend/src/components/CB5MGateSlot.vue`：在风控师页面展示 15m 买入准入与 T+0 卖出风险两个独立只读槽位；只读取现有 CB5M Gate / Provider 状态，不提交扫描、不调用订单接口。
- `frontend/src/views/RiskAdvisorView.vue` 引入门禁槽位；买卖侧尚无可信专属风险数据时明确显示未授权/未知，不以静态占位推断 PASS。
- `frontend/src/router/index.ts` 将 Shadow 页面规范路径设为 `/strategy/cb5m-shadow`，旧 `/cb5m-shadow` 保留重定向。
- 既有 `CB5MShadowView.vue` 和 `cb5mShadow.ts` 继续复用；未新增后端 API。
- 四个安全开关保持关闭：feature evaluation、live signal、execution authorization、order submission。
- 本轮未运行 pytest、npm build 或 GitHub Actions；需用户本机拉取后执行定向测试和前端 build。


### 第二批 15m 入场证据与第三批 CB5M Shadow 统计（2026-12-28，开发中）

**第二批：15m 入场门禁（诊断层第一阶段）**
- 新增 `backend/strategy_v2/application/cb15m_entry_gate.py`：从已结束 15m Bar 的只读查询结果提取 OHLCV、MACD、KDJ、量能比值；缺失指标列明缺口。
- 新增只读 API `GET /api/v1/risk/entry-gate/15m/{code}`，复用既有 `intraday_inputs`，不接收客户端伪造的 Provider、风险快照或准入字段。
- 15m 当前 V1 K线只证明本地已结束 Bar，不能证明供应商契约、交易所事件时间、PIT 正股映射、独立强赎/流动性/账户风险。故即使指标可计算，`data_status=PARTIAL`、`decision=UNKNOWN`；数据不可读时仍 UNKNOWN。
- `EntryGate15mCard.vue` 增加可转债代码输入和只读读取按钮；展示指标和缺失证据，不提供 ALLOW，不调用买入接口。
- 新增 `tests/test_cb15m_entry_gate.py` 覆盖指标诊断、未认证时间语义、接口失败降级。
- **未完成项**：真实且经过审核的 15m Provider contract、交易所事件时间、PIT 正股映射、独立债券风险快照、账户风险预算和可版本化准入规则仍未接入。当前交付是可观测诊断，不是可用的买入准入，也不应显示为通过。

**第三批：CB5M Shadow 统计（证据完整性第一阶段）**
- 强化 `cb5m_shadow_gate_evaluator.py`：只有带批次 ID 且带时区的有效 exchange_ts 才进入有效触发样本和审计追溯率；缺少/非法硬过滤覆盖率的任一 SIGNAL 会使覆盖率 UNKNOWN，而不是从有值子集计算。
- MFE/MAE 只统计已完成的评估窗口；无效/缺失的假突破分类单独计数，且未分类的已完成评估使假突破率 UNKNOWN、Gate 不通过。
- 增加配对合成进出场成本展示：合成成交价已包含模型点差与滑点，费用后收益只再扣双边费用，避免重复扣减；明确展示点差后费用前期望、往返点差/滑点/费用及胜负笔数。
- Shadow 页面同步展示成本拆分和未分类评估数；新增回归覆盖无时区时间、覆盖率缺失、未完成窗口、假突破未分类及配对成本重建。
- 既有经济性 Gate 仍要求策略数据中导入版本化收益门槛；未导入门槛时不能 PASS。样本数、早盘/午后覆盖、风险过滤、审计链和收益条件仍按既有 Gate 逐项校验。

**安全边界与验证**
- `feature_evaluation_wired=false`、`live_signal_eligible=false`、`execution_authorized=false`、`order_submission=false`。
- 未改真实订单路径；未启用自动买卖；未执行数据库 DDL、迁移或策略数据导入。
- 本轮未运行 pytest、npm build 或 GitHub Actions。上述代码和测试需用户本机复测；未通过前不标记第二、第三批验收完成。


**本轮主干提交索引（均已直接提交 main，测试未运行）：**
- 15m：`8a370251ee1716b0786842c7f7ca0648f65f0a2d`（只读指标诊断器）、`c61e2e59ac9ec6e30e2cd5c372f17dade19388f2`（只读 API）、`21016ff3a9f50086e5fb3c935aa44f983d1ecbf9`（前端 API client）、`ed49e5581c5847064e7a6162ec977cc1401eefaf`（卡片代码查询）、`444a50e4e71b5717dae6ddc82284f99f9cfe5503`、`eb1552d6710e442add2a6b56cd93dd76252f681e`（单元/路由降级测试）。
- Shadow：`de70c733c547bf26ccf564cc7d979993e8922e67`、`27c4528b0807fd424b36d68055b0eb2f9e5a85d7`（统计口径硬化）、`72694158be70e8e66676a305422da844f20566a8`、`f3e4510956f98589b45c3917ba6451f9ba173ead`、`e35ab811465c5df09e25e306fb620d9f138c9130`（回归覆盖）、`36f61f40a1d89e0b68855c46a43da2c39801a21c`、`effeddc072af13c922a80686594afb0f2c552bbc`、`0862e929571cb9391275e19766bfb2ad7eaed03f`、`4af239fbc0fbb8d891d3ffce8eadca101d4c3c0a`（前端统计字段与展示）。
- 第一批补充硬化：`eeadea80c4d2637685a73a2b4b72af452b803e8e`、`ac203d671bc8931f8d856b2dc264a104317d8957`、`41e66fee580bdff3857c6912997f4a0801899c16`（仅统计有效卖单冻结、按实际表结构检查可选列/表）、`f96d0f27e4664f9f8b5b6606f699b4b9427b0f8c`（旧表结构回归测试）。
- 任务跟踪：`e7ee7f24a971514030def61d6c86e5f47c319b2a`。


- 后续安全性修正：手动模拟可卖数量只扣除 `pending/partial` 卖单冻结；对 `fusion_manual_order.reserved_quantity` 使用 PRAGMA 检查，旧库缺字段但存在活动卖单、或缺少委托表时均保持可卖数量 UNKNOWN，不按零冻结处理。提交：`eeadea80c4d2637685a73a2b4b72af452b803e8e`、`ac203d671bc8931f8d856b2dc264a104317d8957`、`41e66fee580bdff3857c6912997f4a0801899c16`、`f96d0f27e4664f9f8b5b6606f699b4b9427b0f8c`。
- Shadow 成本字段 UI 标签明确为“点差/滑点后、费用前期望”。提交：`933257b14d622dabef71ab52cc561781ac2d533b`。


### 本机定向回归记录（2026-12-28，main 278836c9）

- 用户在 Windows 项目根目录 `E:\\stock-analysis` 执行以下定向命令，结果 **71 passed**，无失败：
  `pytest tests/test_risk_advisor.py tests/test_cb15m_entry_gate.py tests/strategy_v2/test_cb5m_shadow_pipeline.py tests/strategy_v2/test_cb5m_scan_readiness.py tests/strategy_v2/test_cb5m_provider_registry.py -q`。
- 覆盖风控只读卡片、15m 入场诊断、CB5M Shadow Pipeline/成本统计/配对合成成交、扫描就绪和 Provider 合约测试。仅有 Starlette/AnyIO 弃用警告。
- 该证据只代表上述定向 pytest 通过；不代表全量 pytest、前端 build、真实 API/浏览器、真实数据覆盖或 Shadow Gate 验收通过。
- 第二批 15m 仍为只读诊断，第三批 Shadow 仍不得 PASS；四个安全开关继续保持 false，未改变真实订单路径。
- 下一步：用户本机执行 `cd E:\\stock-analysis\\frontend; npm run build` 并回传完整结果；随后继续 CB5M Shadow 面板/API 本机联调和真实 Provider/交易日历证据核验。


### 本机前端构建记录（2026-12-28，main）

- 用户在 Windows 本机 `E:\\stock-analysis\\frontend` 执行 `npm run build`，输出 `✓ built in 15.54s`，构建成功。
- 与本节前述 71 项定向 pytest 通过结果合并看，第二批 15m 诊断与第三批 CB5M Shadow 统计的当前定向后端测试和前端生产构建均通过。
- 尚未证明真实服务/API 联调、登录态浏览器冒烟、真实 Provider/交易日历可信度、历史 Shadow 样本门槛或 Shadow Gate PASS；不能据此启用策略评估、信号资格或执行。
- 下一步：进行本机只读 API 与 Shadow 面板联调，重点核对两池隔离、Gate 明细/UNKNOWN 降级、无可信 exchange_ts 不得绿灯、旧 `/advance` 返回 410、GET evidence/gate 不写数据，以及 15m 卡片不出现 ALLOW/买入入口。联调只读，不触发真实委托。

## 风控 UI 参考图重构（2026-12-29）

- [x] 已按参考图建立深色交易工作台主题：深海军蓝背景、蓝灰面板、琥珀风险提示、状态色和分组导航；仅作用于 `/risk*` 路由。
- [x] 新增 `/risk/admission`「准入与门禁实验」，复用 CB5M Shadow、15m Entry Gate 与 PriceStructure，不改风险计算 API。
- [x] 将 CB5M 与 15m 准入卡从 `/risk` 主巡检页移出，避免两页重复展示。
- [ ] 后续继续拆分主巡检页：账户/行情/时钟分层、组合敞口、持仓与 T+0 同源退出风险、P0/P1 证据抽屉；完成视觉细节与本机验收。
- 安全边界：四个开关保持 false；不增加下单、自动卖出、自动撤单，不改风险判定与交易 API。
- 本轮只提交前端结构与主题代码，未运行 pytest、npm build 或 GitHub Actions；须由用户在 Windows 本机执行验收。

### 风控准入页第二轮重排（2026-12-29）

- [x] 准入页重排为顶部 CB5M Shadow + 15m 契约成熟度、中部全市场候选扫描、底部默认折叠的行情/做 T 联动预览。
- [x] 新增 `AllMarketBondScanner.vue`，只读复用现有 `GET /api/v1/risk/candidates?period=5|15`，支持周期、全市场/放量突破/事件线索筛选、代码搜索和选中标的联动图表。
- [x] 扫描表只呈现 API 已返回字段：价格、正股涨跌、溢价率、发行规模、量能突破和事件线索。接口未提供冷却状态、正式否决原因和公告核验结果，界面明确标记未提供/未核验，不伪造。
- [x] 15m 契约卡可接收扫描选中代码作为默认查询代码；读取仍需用户主动点击。
- [ ] 下一步审计候选 API 的字段口径、全市场覆盖率、刷新时点和分页/限流；需要冷却状态及正式否决依据时先定义后端只读证据契约。
- [ ] 完成主巡检页持仓与 T+0 风险同源合并、P0/P1 证据抽屉及时间语义分层。
- 安全边界：不调用 scan/advance 等可能追加 Shadow Ledger 证据的端点；不接交易 API。四个安全开关保持 false。
- 本轮未运行 pytest、npm build 或 GitHub Actions；等待用户 Windows 本机验证。


### 真实委托链路 P0-0：统一执行授权硬门禁（2026-12-29）

- [x] 新增 `backend/stock_analysis/execution_authorization.py`：四个执行开关采用 fail-closed 环境配置读取；未显式设置时全部 false，不提供默认授权或自动启用逻辑。
- [x] 人工发起的实盘委托必须同时满足 `EXECUTION_AUTHORIZED=true` 与 `ORDER_SUBMISSION=true`；策略信号发起的委托还必须满足 `FEATURE_EVALUATION_WIRED=true` 与 `LIVE_SIGNAL_ELIGIBLE=true`。
- [x] `TradeManager.set_mode("live")` 与 `TradeManager.place_order(...)` 两处均在真实交易动作前执行授权检查，避免只保护 HTTP 路由而被内部调用绕过。
- [x] `GET /api/trade/status` 增加有效授权状态与阻断原因；切换 live 被拒绝时返回业务错误。
- [x] 新增授权 Guard 单元测试：默认关闭、人工委托双开关、策略信号四开关。
- [ ] 用户本机执行新增授权测试及交易路由相关回归；本轮助手未运行 pytest、build 或 Actions。
- [ ] 后续 P0：持久化 Order Intent/幂等键、订单事件状态机、券商委托 ID 映射、部分成交/撤单/UNKNOWN 恢复；本次尚未实现这些能力。
- 安全限制：四个开关保持 false；没有启用 live 模式、没有调用券商客户端、没有下单、没有数据库写入或 DDL。
- 配置名（部署环境变量）：`FEATURE_EVALUATION_WIRED`、`LIVE_SIGNAL_ELIGIBLE`、`EXECUTION_AUTHORIZED`、`ORDER_SUBMISSION`。不设置或设置为非 true 值均视为 false。


### 准入页扫描工作区优化（2026-12-29，远端源码修改待本机验收）

- [x] 将全市场扫描池提升到准入页首屏优先位置，CB5M 与 15m 契约区下移，K 线区继续折叠。
- [x] 扫描池增加 15 秒自动读取快照/暂停、最近成功与最近尝试时间、最新样本时间；请求失败保留上次成功快照并显示错误，不清空候选。
- [x] 增加量能证据缺失计数；候选行统一显示“待核验”，不把扫描触发等同于准入 PASS。
- [x] 增加 10%/20%/30%/50% 买入比例预设与行内“买入预览”；预览明确不读取账户可用资金、不计算可执行数量、不创建订单、不调用券商；真实买入按钮禁用。
- [x] 行内全量 K 线入口与点击整行联动现有图表；选中候选继续传递到 15m 契约卡。
- [ ] 本机验收：Vue/TypeScript 构建、页面交互、15 秒轮询停止/恢复、API 失败保留快照。
- 边界：当前后端 `GET /api/v1/risk/candidates` 仍是本地快照查询；本次 15 秒机制只是前端重复读取，不代表后台全市场扫描任务或实时行情采集已经接通。冷却字段、正式公告核验、候选准入分层与账户风险预览仍待建设。
- 安全：四个执行开关保持 false；无订单 API 调用、无 Shadow scan 调用、无数据库写入/DDL、无券商交互。本轮未运行测试、前端构建或 Actions。
- 修改基线：`ce393ff2e336864edba3d0d8119814f19403ed2a`；仅修改 `frontend/src/views/RiskAdmissionLabView.vue`、`frontend/src/components/AllMarketBondScanner.vue` 与本任务表。


### 准入与门禁实验原页面重构（2026-12-29，待本机验收）

- [x] 按用户纠正，不新建风控工作台；保留原路由（`/risk` 仍为 `RiskAdvisorView.vue`，`/risk/admission` 仍为 `RiskAdmissionLabView.vue`），只在原准入页面内增加“全市场蓄势/起爆、持仓退出预警、准入与门禁证据”三个工作区。
- [x] 全市场工作区展示基础排雷、5m 蓄势、5m 起爆的用户规则范围，并明确当前候选 API 未返回完整证据，不将缺失条件标记为通过。
- [x] 持仓退出工作区复用既有 `RiskAdvisorView.vue`；明确现阶段尚未证明逐持仓 MA10、突破阳线低点和快速下跌事件链已接通。
- [x] 移除扫描表中没有实际账户风险预算支撑的买入比例/买入预览入口；自动重复请求默认关闭，避免把每15秒重复执行全市场候选计算误当成后台实时监控。
- [ ] 后续按页面顺序接真实后端数据：全市场覆盖/行情时效 → 基础排雷 → 蓄势指标证据 → 起爆六项证据与状态机 → 持仓退出事件 → 统一事件推送。
- [ ] 本机验收：`npm run build`；验证三个工作区切换、扫描候选联动 K 线、持仓风险页面加载、准入卡片加载及窄屏布局。
- 说明：本次仅做原页面的信息架构和展示边界调整；尚未实现后台实时扫描、蓄势/起爆状态机或新增卖出预警计算。未运行构建、pytest 或 Actions。
- 安全：四个执行开关保持 false；无订单调用、无自动买卖、无数据库写入/DDL、无券商交互。
- 更正：此前误创建的独立 `RiskTradingWorkbenchView.vue` 已删除；原 `/risk` 与 `/risk/admission` 路由均已恢复为基线定义，不增加第二套风控工作台。


### 阶段1：行情覆盖与时间语义（2026-12-29）

- [x] 在原 `RiskAdmissionLabView.vue` 的全市场工作区增加行情健康条，不新建工作台或改变既有路由。
- [x] 展示现有健康接口返回的组件状态、最近同步落库时间、尝试时间、连续失败等字段。
- [x] 对当前接口尚未提供的全市场逐券覆盖率、正股映射覆盖率、交易所事件时间/完成Bar时间明确显示 UNKNOWN；不将缺失数据推断为健康。
- [x] 修正 `get_market_data_health()` 装配及 `MarketDataHealthRegistry.set_runtime_state()`：`market_tick.last_ts` 仅作为最近同步落库/接收时间，不再回填 `last_bar_timestamp`；未提供经核验的 Bar 时间时保持 UNKNOWN。
- [x] 将 market_sync 每轮 attempt/success/failure 接入进程内健康诊断事件注册表；新鲜结果成功落库记 success，过期/未确认来源或零行落库记失败，异常记失败后继续向上抛出。Provider 链实际来源和 fallback_used 仍保持 UNKNOWN，不伪造东财/新浪/腾讯归属。\n- [ ] 将健康诊断事件历史持久化并增加稳定 batch_id；当前事件注册表仍是进程内有界队列，重启后不保留。
- [ ] 建立全市场覆盖报告：universe总数、有效tick数、缺失代码、价格无效数、正股代码缺失数、正股报价缺失数、样本批次时间与批次ID。
- [ ] 核对 market_tick、minute_bar 的时间语义和完成状态；不得将同步落库时间当作交易所事件时间。
- [ ] 建立正股映射与报价对齐审计：债券代码→stock_code映射覆盖率、重复/冲突映射、正股样本时间差、停牌/异常状态。
- [ ] 本机验收：`npm run build`；浏览器核对行情健康区状态、错误/UNKNOWN呈现；只读 GET 健康接口与 diagnostics，不调用候选扫描或 Shadow scan。
- 说明：`risk_candidates.candidates()` 当前按 universe 全量循环，取最新 market_tick 并逐券计算突破候选；当前不是后台快照服务。其结果不能代表蓄势状态或全市场实时覆盖达标。
- 安全：无业务数据库写入/DDL、无券商调用、无订单、无 Shadow scan；四个执行开关继续 false。本轮未运行构建、pytest 或 Actions。
