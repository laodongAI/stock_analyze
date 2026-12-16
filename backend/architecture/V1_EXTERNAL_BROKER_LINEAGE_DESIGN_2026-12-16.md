# V1 external broker lineage design — 2026-12-16

## Decision and scope

This design covers the V1 four-part `strategy_run_instance` and its run-scoped
paper ledger. It does not merge the V1 run ledger, Fusion Paper, Manual Paper,
or V2 paper-account databases. Broker evidence remains external evidence; it
must never be written into internal paper fills or mutate cash/positions.

## Verified source identity

The current V1 lifecycle reads the run identity from
`strategy_run_instance`:

- `run_id`
- `combination_id`
- `combination_version`
- `state`
- `selection_run_id`

The immutable combination version is read through
`strategy_repository.get_version(combination_id, combination_version)`.
Its `snapshot.definition.refs` must contain the four exact typed references:
`selection`, `buy`, `sell`, and `risk`, each with `strategy_id` and
`version`. Run preparation separately verifies that `selection_run_id`
belongs to that combination/version and that its `selection_strategy_id`,
`selection_version`, and rule digest match the pinned selection reference.
The pinned universe must contain exactly ten unique codes.

Orders and fills are isolated by `run_id`. The order key is
`(run_id, order_id)`; the fill key is `(run_id, fill_id)`. An order has
`code`, `side`, `status`, `quantity`, `filled`, `signal_at`,
`updated_at`, and `payload_json`. A fill has `order_id`, `code`,
`side`, `bar_end`, `price`, `quantity`, `fee`, `occurred_at`,
and `payload_json`.

## Target lineage

```text
broker account + external order
    -> immutable external-order mapping
    -> V1 run_id + internal order_id
    -> strategy_run_instance
    -> immutable combination_id + combination_version
    -> selection/buy/sell/risk strategy_id + version refs
    -> selection_run_id + immutable ten-bond selection snapshot
    -> V1 internal order and persisted internal fill record(s)
    -> versioned run-scoped review report
    -> external-deal reconciliation evidence + variance findings
```

### 1. Run-context snapshot

The Application layer, not the Repository, resolves and validates the run
context when an external order mapping is created. It must:

1. Load the run by `run_id` and reject missing or inconsistent run records.
2. Load the exact immutable combination version.
3. Resolve all four typed strategy refs and verify their stored versions exist.
4. Verify the run's `selection_run_id` against the selection strategy ref and
   the persisted selection snapshot.
5. Verify the internal order belongs to this `run_id`; capture its code, side,
   requested quantity and current status as validation context.
6. Canonicalize the immutable run context and calculate a digest.

The mapping/evidence Repository persists the immutable run context
(combination ID/version, selection run ID, four strategy refs and selected
universe) with a stable run-level digest. The internal order is stored as a
separate per-mapping attestation with its own digest, including code, side,
requested quantity, filled quantity, status and signal time. This distinction
keeps one run digest stable across multiple broker orders, allowing a single
run-scoped review report to link a reconciliation batch containing many orders.
The Repository must not reach into strategy repositories or implement business
validation.

### 2. External-deal to internal-fill reconciliation

Keep the original broker deal evidence append-only. Add a separate append-only
reconciliation record keyed by the external deal identity and a reconciliation
batch/version. A matched record must point to exactly one
`run_id + internal_order_id + internal_fill_id`; it must also retain the
context digest and a normalized comparison payload.

Matching must be scoped to the exact mapped order and check:

- external account/order mapping and run identity;
- internal order code, side and requested/filled quantity bounds;
- deal code, side, quantity, price, fee and normalized occurrence time;
- no internal fill or external deal is consumed twice;
- no two internal fills are equally valid candidates.

Only one exact, unique candidate may be marked matched. Zero candidates are
unmatched; multiple candidates are ambiguous. Both remain reviewable variance
records and must not be force-matched by nearest timestamp, rounded price, or
assumed FIFO order. Missing timezone, missing fee basis, non-finite values,
or incompatible gross amounts block accounting conclusions.

The V1 run-ledger fill stream does not currently expose a persisted execution
sequence in its declared schema. The inspected table definition also does not
show database triggers enforcing append-only behavior for internal fill rows;
its current insert-oriented usage must not be overstated as database-enforced
immutability. Before relying on internal fill IDs as immutable audit evidence,
audit every update/delete path and add append-only enforcement only with a
backward-compatible migration. If same-symbol fills share a timestamp and the
ordering cannot be established from persisted source data, do not invent the
sequence or claim FIFO lineage. Reconciliation is fill-to-fill evidence
matching, not a cost-basis conversion.

### 3. Review artifact

The V1 legacy strategy-set review service is documented as pure calculation
and does not persist an immutable run-scoped ReviewReport. The K-line review
service reads trades/marks but is not itself a durable report identity. The
current `strategy_run_instance` lifecycle read contract has no review/report
ID.

Therefore, no `review_id` should be added to broker mappings until a real
review artifact exists. Introduce a separate Application use case and
append-only report repository with at least:

- `review_id`, `run_id`, combination ID/version and four strategy refs;
- `selection_run_id` and run-context digest;
- source internal fill IDs (after their append-only contract is verified) and
  optional reconciliation batch ID;
- versioned metric definitions/parameters and generation timestamp;
- canonical report JSON and content digest.

The report must distinguish pre-existing internal paper evidence from external
broker evidence and must not label post-hoc metrics as online node attribution.
A later reconciliation may create a new report revision; it must not rewrite
an already-issued report.

## Accounting and isolation invariants

- Do not change existing V1 ledger fill/cash/position calculations while
  implementing external broker lineage.
- Do not infer FIFO from the existence of immutable fills. Audit the specific
  ledger's cost-basis contract separately.
- Broker imports never create internal fills, alter positions, release
  reservations, or change realized PnL.
- One external deal identity is imported once; same identity/same raw payload
  is a replay, and same identity/different raw payload is a conflict.
- One external deal can reconcile to at most one internal fill; one internal
  fill can be consumed by at most one external deal within a reconciliation
  scope.
- Ambiguous and economically inconsistent matches remain explicit blockers.
- Fusion Paper and Manual Paper retain their own ledger identities and
  transaction boundaries. They are not aliases for `strategy_run_instance`.

## Implementation order

1. Add an Application run-context resolver and tests for missing run, missing
   combination version, incorrect strategy kind/version, selection snapshot
   mismatch, and immutable context digest.
2. Extend V1 external-order mapping persistence with the validated context
   snapshot, using an atomic schema migration and preserving existing rows.
3. Add a read-only external-deal reconciliation Application use case and
   append-only match/variance persistence.
4. Add a durable V1 run-scoped review artifact and link reconciliation batches
   to review revisions.
5. Add duplicate, ambiguous, restart, multi-process and full-lineage tests.
6. Run the complete V1/V2 regression suite in a working Windows and Linux
   runner before declaring parity.

## Explicitly not done

The first implementation slice is present, but this is not end-to-end
acceptance. Broker-source-specific export normalization/import, full V1
executor and review-calculation integration, internal fill append-only
enforcement, end-to-end API/UI exposure, full V1/V2 parity and real database
migration/cutover remain outstanding. The source tests have not been executed
successfully in a working Windows/Linux runner; current GitHub Actions jobs
return no steps or logs. Treat the implementation status above as source-level
progress, not production readiness.


## Implementation status — 2026-12-16

The first implementation slice is now present on `main`:

- `application/services/strategy_run_context.py` implements the Application
  resolver. It resolves the run's immutable combination version, requires the
  exact four strategy kinds and versions, verifies every strategy digest,
  checks the selection header against the pinned selection strategy, validates
  exactly ten unique six-digit bond codes with ranks 1–10, and verifies that
  the mapped internal order belongs to the run and is inside the pinned
  universe. Its canonical context receives a SHA-256 digest.
- `V1ExternalBrokerMappingService` resolves the context before mapping.
  `StrategyRunExternalBrokerRepository` stores the context JSON/digest in
  additive columns, verifies the digest, and cross-checks run/order/code/side/
  quantity against the order under its write transaction. Existing mapping
  rows are not updated or rewritten.
- `application/services/v1_external_broker_reconciliation.py` performs
  read-only deal-to-fill matching. It requires the explicit
  `v1-broker-fill/1` normalized units contract, verified fee, timezone-aware
  timestamps, mapped run context, internal order consistency and a unique
  exact fill candidate. It emits matched, unmatched, ambiguous or variance
  outcomes. Default matching tolerances are persisted in the comparison
  evidence and must be reviewed against each broker's actual export contract
  before production use.
- `strategy_run_external_reconciliation` persists append-only outcomes.
  Persistence rechecks the immutable external deal/mapping and verifies that
  every matched fill belongs to the mapped internal run/order. A partial unique
  index prevents one internal fill from being consumed by multiple matched
  broker deals.
- `StrategyRunReviewRepository` and `V1StrategyRunReviewService` now persist
  append-only, revisioned run reports with the run-context snapshot, source
  internal fill IDs, report digest and optional reconciliation batch. The
  service re-resolves the run context and embeds the exact persisted
  reconciliation results; the Repository checks that the batch belongs to the
  same run and that source fills exist in the run ledger.
- Composition-root factories are wired in `backend/app/dependencies.py`.

### Remaining implementation and acceptance gaps

- Broker-source-specific CSV/XLSX normalization/import is not yet implemented.
  The reconciler deliberately rejects rows that do not already satisfy the
  normalized V1 contract; do not feed raw broker exports directly to it.
- The matching tolerances and gross-amount basis need broker-specific verified
  configuration. Gross amount is only checked when the normalized row
  explicitly declares `price_times_quantity` and `bonds`.
- V1 run-scoped report persistence is implemented, but it is not yet wired to
  a complete four-part live/paper executor or a full run-specific calculation
  pipeline. The existing legacy review calculator remains a pure calculation
  component; no online node-attribution claim is made.
- The V1 run-ledger fill table now has database triggers rejecting UPDATE and
  DELETE, and the selection run/item/change snapshot tables also have
  append-only guards. This protects new writes after schema initialization;
  the remaining audit must still inspect every external SQL writer and any
  administrative reset path before treating all historical rows as tamper-proof.
- Full V1/V2 parity, end-to-end API/UI integration, real database migration and
  cutover remain outstanding.

The added source tests cover resolver failures, context persistence, exact
match, ambiguous candidates, fee variance, report revision/idempotency and
append-only triggers. They have not been executed in a local checkout.
