# Legacy `stock_analysis` responsibility inventory

The package currently contains 94 Python modules. It is a compatibility namespace, not a target architectural layer. Moves are made by responsibility, not by moving the whole package into one destination.

## Canonical modules already extracted

| Legacy module | Canonical owner | Current responsibility |
|---|---|---|
| `indicators.py` | `domains/market/indicators.py` | Canonical MACD, KDJ, RSI and ATR formulas |
| `indicator_cache.py` | `infrastructure/cache/indicator_cache.py` | Indicator-result LRU cache |
| `cache.py` | `infrastructure/cache/redis_cache.py` | Redis L2 cache and HMAC serialization |
| `http.py` | `infrastructure/market_data/http_client.py` | Shared HTTP transport |
| `source_guard.py` | `infrastructure/market_data/source_guard.py` | Circuit breaker and source rate limiting |
| `sina_source.py` | `infrastructure/market_data/providers/sina.py` | Sina market-data adapter |
| `tencent_source.py` | `infrastructure/market_data/providers/tencent.py` | Tencent market-data adapter |
| `log.py` | `infrastructure/observability/logging.py` | Logging adapter |
| `performance.py` | `infrastructure/observability/performance.py` | Timing/gauge metrics |
| `secrets.py` | `infrastructure/security/secrets.py` | DPAPI and secret masking |
| `bond_risk.py` | `domains/bonds/risk.py` | Pure bond risk scoring rules |
| `bond_trading_rules.py` | `domains/bonds/trading_rules.py` | Exchange/lot/tick/quantity rules |
| `bond_lifecycle.py` | `domains/bonds/lifecycle.py` plus `application/queries/bond_lifecycle.py` | Pure lifecycle policy separated from SQLite evidence query |
| `strategy_domain.py` | `domains/strategy/legacy_models.py` | V1 legacy strategy value objects/version model |
| `strategy_sell_policy.py` | `domains/strategy/sell_policy.py` | Versioned staged-exit policy |
| `paper_intraday_rules.py` | `domains/strategy/intraday_rules.py` | Pure intraday decision rules |

The old module names remain compatibility aliases. Their persisted runtime paths and public import identities are covered by regression tests.

## Remaining modules by responsibility

This is a first-pass ownership map, not permission to mechanically move every listed module.

| Responsibility | Current legacy modules | Intended target |
|---|---|---|
| Market-data orchestration | `data.py`, `bonds.py`, `macro.py`, `market_sync.py`, `opening.py` | Split between `application`, `domains/market`, `domains/bonds` and `infrastructure/market_data` |
| Local persistence and cache ownership | `store.py`, `terms.py`, `strategy_set_store.py`, `strategy_repository.py`, `docstore.py` | `infrastructure/persistence` repositories; application ports first |
| Bond facts and lifecycle ingestion | `bond_announcements.py`, `bond_lifecycle.py`, `bond_events.py`, `cb_events.py` | `domains/bonds` policies plus `application` use cases and infrastructure source adapters |
| Strategy selection and composition | `strategy_selection.py`, `strategy_fusion.py`, `strategy_catalog.py`, `strategy_combo_adapter.py`, `strategy_domain.py` | `domains/strategy` contracts/policies and `application` selection/composition use cases |
| Strategy runtime and execution | `strategy_run_*.py`, `fusion_live.py`, `fusion_paper_engine.py`, `paper_strategy_runtime.py`, `paper_execution.py`, `trading.py` | `domains/trading` state/ledger rules, `application` execution services and `infrastructure` adapters |
| Backtest and review | `backtest.py`, `behavior*.py`, `attribution.py`, `paper_parity.py`, `paper_reports.py`, `strategy_set_backtest.py`, `strategy_set_review.py` | `domains/backtest`, `domains/review` and application use cases |
| Alerts and operational workflows | `alerts.py`, `ops.py`, `data_audit.py`, `data_scope.py`, `eastmoney_scheduler.py`, `em_sync.py`, `em_ocr.py` | Application commands/queries, infrastructure scheduler/observability, and narrowly scoped external adapters |

## Migration order and constraints

1. Finish the EastMoney provider contract and prove EastMoney/Sina/Tencent normalized bar/quote parity, including volume units, bar-end timestamps, pre-open handling and failure/fallback behavior.
2. Extract market-data orchestration from `data.py` without changing the minute-bar accumulation, cursor paging, cache keys or trading-session grid.
3. Extract persistence adapters from `store.py` behind ports; preserve thread-local connection ownership, L1 TTL/single-flight behavior, WAL and current schema.
4. Move bond event ingestion and bond-universe services by responsibility; keep pure policies in `domains/bonds`.
5. Migrate V1 strategy selection, signal and execution models only after comparing them with Strategy V2 contracts; do not create a second canonical MACD/KDJ or strategy model.
6. Migrate backtest, paper execution, ledger and review services only with existing replay/parity and ledger-balance evidence.
7. Keep all compatibility aliases until import graph, pytest, API parity and Windows runtime checks pass.

No old module is deleted as part of this inventory. Runtime behavior, API contracts, persisted data paths, database schemas and strategy-version semantics remain compatibility constraints.


## Follow-up domain extraction status (2026-12-14)

The following additional pure bond policies are now canonical in Bonds Domain:

| Legacy entry point | Canonical owner | Compatibility behavior |
|---|---|---|
| `bonds.match_sector` | `domains/bonds/sector_matching.py` | Facade supplies the currently available board-name set; empty/unknown industry still short-circuits without a board lookup |
| `bonds._validate_minute_source_frame` | `domains/bonds/minute_validation.py` | Facade injects the canonical OHLCV normalizer; the domain owns required-field, OHLC, volume, date-window and duplicate-bar rules |

The lifecycle, risk and exchange trading-rule aliases listed above remain
canonical and covered by existing migration tests. The 1,307-line
`stock_analysis.bonds` module is still primarily a data-source/orchestration
facade: Sina/EastMoney/Tencent acquisition, bond profile/industry synchronization,
spot/comparison snapshots, board-map caching, daily/minute persistence and K-line
paging have not been mechanically moved into Domain. Those responsibilities
must be split into Application use cases and Infrastructure providers/adapters
while preserving current fallback order, cache freshness and point-in-time
semantics.

P2 market-data/persistence source extraction is structurally in place, but its
pytest and live provider parity gates remain unverified while GitHub Actions
jobs fail before runner allocation. No P2 phase is marked runtime-verified.


The rolling spot-velocity calculation used by the legacy bond monitoring
facade is now a pure `domains/bonds/market_features.py` function. The facade
continues to own the in-memory 60-snapshot history and delegates the N-minute
percentage-change calculation to Domain. Tests cover target-time selection,
insufficient history, missing codes and missing/zero baseline prices.


The paginated `bonds.sync_bond_profiles` workflow has also moved into
`application/services/bond_profile_sync.py`, depending on a
`BondProfileRepository` and `BondProfileSource` port. The EastMoney
`RPT_BOND_CB_LIST` wire request is now in
`infrastructure/market_data/providers/eastmoney_bond_profiles.py`; persistence
uses the V1 bond-profile repository. The legacy function remains a composition
wrapper. Missing security codes are now skipped instead of being accidentally
zero-filled into the synthetic code `000000`, and missing underlying-stock
codes remain `None`.


The active-bond-linked stock-industry synchronization path has moved to
`application/services/stock_industry_sync.py`, using
`IndustryMappingRepository`, `BondProfileRepository` and
`StockIndustrySource` ports. EastMoney F10 retrieval is isolated in
`infrastructure/market_data/providers/eastmoney_stock_industry.py`; the
legacy JSON mapping file is handled by the atomic
`JsonIndustryMappingRepository` adapter. The use case retains the
active-bond-linked stock scope, profile-first mapping preference, stale-cache
reuse, per-stock fallback, bulk profile update and changed-count semantics.
The old `sync_stock_industries` and `fetch_stock_industry` functions remain
compatibility wrappers.


The convertible-bond-to-underlying-stock mapping is now a
`BondStockMappingService` application use case with separate repository and
provider ports. AkShare's basic-info endpoint is in
`AkShareBondStockMappingProvider`, and the existing
`bond_stock_map.json` cache is handled by
`JsonBondStockMappingRepository`. The old `bond_stock_mapping(code)`
function remains a compatibility wrapper and preserves the cache-first
behavior.


## Selection Domain extraction

The combination-selection weighted score is now canonical in
`domains/selection/scoring.py`. It owns the seven normalized factors, the
factor-disable switches, weight clamping, fallback weights and four-decimal
score rounding. `stock_analysis.strategy_selection._weighted_score` remains
a compatibility facade. Domain tests cover the full-score fixture, factor
switches, invalid/out-of-range weights and non-mutation of the input item.


The legacy combination-selection persistence boundary has also been extracted.
`domains/selection/scoring.py` owns the weighted score and factor switches;
`domains/selection/performance.py` owns forward-return/MFE/MAE horizon
calculation. `SQLiteV1StrategySelectionRepository` now owns the three
`strategy_combo_selection_*` tables, legacy additive columns, run/item/change
writes in one `BEGIN IMMEDIATE` transaction, pool/history reads and review
candidate reads. `stock_analysis.strategy_selection` retains the selection
orchestration and V2 monitor-pool mirror but contains no direct SQL/DDL.


The remaining bond reference caches have been split from the legacy facade:
`EastMoneyBoardMapProvider` plus `JsonBoardMapCache` own the paginated
EastMoney board list, same-day cache and stale-cache/cooldown fallback;
`BondStockMappingService` plus `AkShareBondStockMappingProvider` and
`JsonBondStockMappingRepository` own the cache-first convertible-bond to
underlying-stock lookup. The legacy `_board_map()` and
`bond_stock_mapping()` functions remain wrappers. Board matching itself is
pure Selection/Bonds Domain policy and no longer performs network I/O for an
empty or unknown industry.


Selection candidate evaluation has now moved to
`domains/selection/candidate_rules.py`: amount/price/premium/stock-linkage hard
filters, minimum daily-history checks, prior-two-day price/volume scoring,
higher-high/higher-low and second-bottom score parts, profile-known gating and
market-state blocking are evaluated in one pure policy function. The legacy
orchestrator now only loads the required daily frame and delegates the decision.
The Selection Domain architecture test rejects imports from Application,
Infrastructure, legacy packages and runtime frameworks.


At this checkpoint the legacy compatibility modules are approximately
`data.py` 425 lines, `store.py` 607 lines,
`strategy_selection.py` 329 lines and `bonds.py` 1,307 lines. The Store and
selection modules no longer contain direct SQL/DDL; the remaining large bond
module still contains real-time spot/comparison acquisition, bond daily/minute
sync and historical K-line orchestration that remain to be extracted.
