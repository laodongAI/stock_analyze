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
