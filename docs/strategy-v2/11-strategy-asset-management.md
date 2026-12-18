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