# Strategy asset management: three layers

Date: 2026-12-18

## Canonical product hierarchy

1. **Base elements** are the trusted, versioned node registry and feature catalog. The UI exposes search, category/timeframe/type filters, a detail view, and safe deprecate/restore operations. Evaluator implementation is trusted backend code; users must not submit Python or arbitrary executable code from the browser. The catalog supports version-scoped publish/deprecate lifecycle operations with append-only audit history; deprecation blocks new strategy expressions but does not remove the evaluator needed by historical versions. Adding a node or changing its evaluator requires a reviewed backend implementation and a new node version. Existing node versions are never edited in place.
2. **Strategies** are immutable assets built from the node/feature catalog. Every asset has exactly one type: selection, buy, sell, or risk. Editing means validating the expression and appending a new immutable version. Old versions remain addressable for replay.
3. **Suites** bind exactly one version from each of the four strategy types. Each picker queries its own strategy_type; the backend independently verifies all four keys, type, version and content hash inside the write transaction.

## Management UX

The canonical navigation entry is Strategy Asset Management. It has three independent list workspaces, with search and layer-appropriate filters. Strategy creation and suite creation/versioning use dedicated dialogs. The runtime/review workbench is separate from asset construction.

The old /strategy-center path redirects to the canonical asset manager. The old /strategy-v2 builder route redirects to the runtime/review workbench; legacy combination lifecycle routes remain available for compatibility and are labelled accordingly.

## Lifecycle and reference protection

Strategy assets and suites are never physically deleted. active assets can be used for new versions and new suite bindings. deprecated and archived assets remain readable for historical suite versions and replay but cannot receive new versions or enter newly created suite versions. Existing suite snapshots continue to reference their exact immutable strategy versions. Suites have a separate lifecycle state so archival does not overwrite the existing draft/approved workflow status; archived suites cannot receive new versions, while their approvals, snapshots and run references remain intact. Lifecycle changes are recorded as append-only audit events.

The suite repository verifies that a suite contains exactly selection, buy, sell, and risk, that each referenced asset has the matching strategy type, and that the supplied content hash equals the stored version hash. This remains the final server-side authority; frontend filtering is only a usability aid.

## Verification boundary

This change is source editing and static review only. No GitHub Actions, runner, build, tests, database migration or local runtime validation is invoked. Base-element mutation is intentionally not exposed as arbitrary browser CRUD because node evaluators are trusted executable backend code; a safe node authoring workflow requires code review, evaluator implementation, immutable registration and golden-vector evidence.

## 受控复合基础元素（2026-12-18）

基础元素分为两类：

- 后端内置节点：由受信任代码注册，版本由代码发布流程管理；UI仅查看、废弃和恢复，不接受任意Python/SQL/脚本。
- 用户复合元素：由受限AST构建器创建，按不可变版本保存；只允许引用已发布节点、特征和其他active复合元素。

复合元素发布时，服务端会先解析并展开所有复合元素引用，再执行现有表达式类型校验。策略资产版本保存的是展开后的执行AST，同时在不可变元数据中保留原始source_expression、复合元素版本号和content_hash依赖。这样运行时不需要执行用户定义代码，也不依赖运行时重新解析元素；后续元素版本变化不会改变已经保存的策略版本。

循环引用和超过16层的嵌套会被拒绝。已废弃/归档的复合元素不能被新元素或新策略版本引用；历史策略保存的展开AST不受后续生命周期变更影响。复合元素版本和生命周期事件均追加保存，禁止物理删除。

新增接口：
- GET/POST /api/v2/strategy/elements
- GET /api/v2/strategy/elements/{element_id}
- GET/POST /api/v2/strategy/elements/{element_id}/versions
- POST /api/v2/strategy/elements/{element_id}/lifecycle

## 入口收敛

`/strategy-assets` 是基础元素、四类策略和策略套餐唯一管理入口。`/strategy-combinations` 与 `/strategy-selection` 兼容路由重定向到策略资产管理；运行、风险预审、审批、回测与复盘由 `/strategy-runtime` 承担。旧组件文件暂时保留以供后续历史数据迁移审计，不再作为可访问的构建页面。

**迁移边界：** 路由入口收敛不等于旧 V1 组合/策略记录已完成迁移。旧组合的策略绑定、选债快照、审批和运行引用必须先做全量盘点与逐条映射；在映射核验完成前，不删除旧数据表、旧服务或兼容组件。V1/V2 数据库继续独立。


## V1 完整历史迁移批次（2026-12-18）

策略套餐页的迁移操作改为调用统一批次 `POST /api/v2/strategy/migrations/v1/run-batch`，而不是只导入 `fusion_strategy_version`。批次顺序固定为：

1. Fusion 历史策略版本；
2. Paper Strategy Presets；
3. StrategySet 内置预设与已保存版本；
4. Strategy Lab 研究定义（trade/event 保持研究语义）；
5. V1 四类 typed strategy 定义及其历史版本；
6. RS 运行配置、事件、交易、成交、持仓、订单、账户、回测、复盘、迭代和选债快照的原始归档与显式引用/成交关系；
7. 再次执行源清单、目标清单、哈希、孤儿引用和历史关系对账。

V1 通过只读 SQLite 连接读取，V2 仅追加不可变资产、迁移清单和历史归档。迁移批次不开放任何资产执行权限。

对账状态含义：
- `imported_blocked`：已导入原生 V2 资产，但执行阻断。
- `deduplicated_alias`：经来源摘要验证后，多个来源指向同一规范目标。
- `archived_only_blocked`：无安全的一对一原生资产映射，原始版本/证据已保留在归档与迁移清单中，不计作原生资产导入。
- `excluded_*`：源记录无法安全解析或不满足迁移条件，必须在报告中单独解释。
- 其他状态：未完成对账，不能宣称来源完整。

`all_sources_accounted` 只代表每条源定义均有可解释的迁移清单状态，不代表全部变成可执行策略。`history_archive_verified` 只验证原始历史行、哈希和归档关系完整。`all_historical_links_resolved` 还要求显式策略版本引用及交易/成交关系均能解析。三者均不能替代 V1/V2 同输入回放、决策路径、成交、FIFO 成本与盈亏等价验收；`execution_enabled` 始终为 false，`acceptance` 始终为 false，直到独立验收流程完成。


## 运行工作台与资产管理职责分离（2026-12-18）

`/strategy-assets` 是唯一的三层资产配置入口。运行工作台不再提供基础节点浏览构建、策略 AST 编辑或套餐新建/绑定功能；其导航只保留“回测与模拟”和“策略复盘”。

运行工作台从统一套餐目录读取已创建的套餐，只允许选择有效套餐，然后完成服务端风险预审、审批、创建不可变运行快照、数据预检和历史回测。套餐归档后不能作为新运行的选择项。需要变更四类策略绑定时，必须返回策略资产管理创建新套餐版本，不在运行过程中修改资产。

旧 `StrategyCombinationCenterView.vue` 暂时保留为迁移审计参考，但路由已重定向且不再注册为可访问页面。旧页面中原有的 V1 组合创建、选债专用编辑和策略联动逻辑不再作为 V2 配置入口；对应职责由统一资产管理、V2 选债/运行服务和复盘工作台分别承接。待 V1 历史映射与行为等价验收完成后，再决定是否物理删除旧组件及其 V1 专用服务。


## 四类策略的领域参数与服务端校验

统一策略构建器保留受限 AST，同时按策略类别保存领域参数：

- 选债：固定目标 10 只，保存成交额、历史天数、价格/溢价过滤、正股映射要求和评分权重；V2 排序器逐项生成候选排除理由。
- 买入：保存入场风格、PRE/AT/POST 相位、KDJ/量比及正股强度约束；合约固定已完成 Bar 信号和下一可执行 Bar 成交。
- 卖出：保存 KDJ 顶部、持有时长、指数转弱和跌破前一根 5m 低点等退出参数。
- 风控：保存单笔亏损、止损、单债/总仓位、组合回撤、成交参与率和订单有效期。风控 AST 必须显式引用停牌、强赎风险、成交额、剩余期限四个硬风控特征。

创建/追加版本前，服务端重新执行表达式静态校验，并验证 `native_contract` 的类别、来源身份和目标版本号。校验报告、领域配置和原始表达式一并进入该不可变版本元数据。策略编辑仍然是创建新版本，不会覆盖旧版本。


**选债规则语义边界：** 选债配置会保留市场状态和 V1 规则开关，但只有已映射到 V2 候选字段、硬过滤或特征/AST 的规则才参与当前排序。尚未完成特征映射和同输入回放的规则仅作为版本化研究配置留存，不得宣称已等价执行；选债策略仍须通过数据快照、候选完整性和正股关联证据门禁。


历史记录引用到已识别、但没有安全原生映射的 V1 策略版本时，归档关系标记为 `archived_only_linked`：这表示来源版本身份和摘要已在迁移清单中找到，历史关系可追溯，但没有对应的可执行 V2 资产。它计入已解析引用，不计入原生资产链接；只有完全找不到来源版本的情况才计入 `unresolved_source_version`。
