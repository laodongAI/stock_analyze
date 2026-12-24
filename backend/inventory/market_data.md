# Market-data and cache ownership inventory

## Canonical ownership moved in this slice

| Legacy import path | Canonical module | Responsibility |
|---|---|---|
| `stock_analysis.indicators` | `domains.market.indicators` | MACD, KDJ, RSI and ATR calculation functions |
| `stock_analysis.indicator_cache` | `infrastructure.cache.indicator_cache` | Bounded, content-addressed in-process indicator-result cache |
| `stock_analysis.cache` | `infrastructure.cache.redis_cache` | Optional Redis L2 cache, HMAC-protected serialization and cooldown/fallback |
| `stock_analysis.http` | `infrastructure.market_data.http_client` | Shared requests session, connection pool, host serialization and redacted diagnostics |
| `stock_analysis.source_guard` | `infrastructure.market_data.source_guard` | Per-source circuit breaker, priority token bucket, recovery ramp and persisted state |
| `stock_analysis.sina_source` | `infrastructure.market_data.providers.sina` | Sina K-line, snapshot and normalized quote adapter |
| `stock_analysis.tencent_source` | `infrastructure.market_data.providers.tencent` | Tencent K-line, snapshot and normalized quote adapter |

Legacy paths are module-identity-preserving aliases. Existing consumers, tests, monkeypatches and external scripts can continue importing the old names during the transition.

## Provider contract and registry

- `backend/application/ports/market_data.py` defines the shared `MarketDataProvider` protocol.
- `backend/infrastructure/market_data/providers/registry.py` registers EastMoney, Sina and Tencent under stable provider names.
- `backend/infrastructure/market_data/providers/eastmoney.py` owns EastMoney K-line, minute-window, daily and quote request/response adaptation; `stock_analysis.data` retains compatibility wrappers for legacy imports and monkeypatch seams.
- The V1 `stock_analysis.data` and `stock_analysis.bonds` orchestration modules resolve provider implementations through the registry.
- Provider-specific response parsing, symbol conventions, volume-unit conversions and source-guard policies remain inside each provider adapter. These encode upstream protocol differences, not duplicate business rules.
- Three-provider registry presence is source-verified; live source parity, upstream fault-injection and runtime fallback behavior remain unverified until tests execute.

## Runtime path preservation

- Redis HMAC key: repository-root `data_cache/cache_mac.key`.
- Source circuit-breaker state: repository-root `data_cache/source_guard.json`.

Both paths are asserted by regression tests after module relocation. Do not move these files, rotate the key, or reset circuit-breaker state as a side effect of package migration.

## Remaining ownership boundaries

- `stock_analysis.data` remains a transitional compatibility facade with residual responsibilities: AkShare daily/index fetches and fallback, historical stock-Kline page orchestration, daily-bar incremental synchronization, bulk stock-daily synchronization and legacy cache-file access. EastMoney wire protocol, minute accumulation orchestration, stock-minute fallback, bar schedule/aggregation and OHLC normalization have canonical modules. Move the remaining use cases behind Application services and persistence/provider ports; keep the facade signatures during migration.
- `stock_analysis.bonds` still mixes bond-universe operations, quote aggregation, sector/industry mapping and market-data orchestration. It needs a responsibility map before extraction.
- `stock_analysis.store` is now a compatibility facade over Infrastructure-owned L1 TTL cache, V1 SQLite connection/schema lifecycle, and extracted V1 market-bar, bond-profile, market-tick, snapshot, universe, sync-state, fusion-strategy and static backtest-pool repositories. Remaining dynamic-pool use cases, bond coverage queries, calendar state and schema lifecycle still need explicit ownership boundaries.
- `stock_analysis.performance` and `stock_analysis.log` remain transitional observability dependencies.
- AkShare remains a provider dependency for legacy daily/index fetches, Sina daily fallback and the private code-map compatibility patch. Move those calls behind provider adapters while preserving lazy patching, retry/source-guard behavior and existing adjustment/volume units.

## Compatibility and verification gates

New tests cover module identity for indicator functions/cache, Redis cache, HTTP transport, source guard and both quote providers; provider Protocol conformance; and the two persisted runtime paths.

These tests are committed but have not executed because GitHub Actions jobs are still failing before runner allocation. No runtime/provider-parity success is claimed.


## Cross-cutting infrastructure extracted in the same slice

| Legacy import path | Canonical module | Responsibility |
|---|---|---|
| `stock_analysis.log` | `infrastructure.observability.logging` | Structured application logging and rotating file output |
| `stock_analysis.performance` | `infrastructure.observability.performance` | Bounded timing/gauge metrics and function timing decorator |
| `stock_analysis.secrets` | `infrastructure.security.secrets` | Windows DPAPI protection and account masking |

The logging directory remains repository-root `data_cache/logs`. All three old imports remain module aliases; infrastructure modules now import the canonical logging/security implementations directly.


## Indicator formula ownership

`domains/market/indicators.py` is the canonical vectorized indicator implementation. MACD now exposes explicit per-EMA `min_periods` controls: default values preserve the historical general indicator output, while staged-exit callers request the V1 12/26/9 warm-up contract. The strategy sell policy and Strategy V2 completed-30m exit adapter both call this formula; the latter converts its output to the native feature representation. An independent pandas EMA golden-vector test remains in the V2 30m feature tests.

`stock_analysis.incremental_indicators` remains an optimized incremental cache/update algorithm. Its recurrence updates only the appended bar and retains internal EMA state; it is not a second public MACD definition. Its full-refresh path continues to call the canonical market indicator function.


The formula core is now `domains/market/indicator_math.py`, a pure sequence-based implementation of EMA, MACD, RSI, KDJ, SMA and ATR. The pandas facade `domains/market/indicators.py` and Strategy V2 `IndicatorService` both delegate to it. This removes the parallel V2 implementations of MACD/KDJ/RSI/ATR while retaining a separate incremental update algorithm for streaming cache performance. Strategy V2's indicator implementation version was advanced to `v2-indicators-2` so new snapshots identify the shared-core implementation; historical snapshots keep their recorded version.


## EastMoney scheduler ownership

The process-wide EastMoney request scheduler now lives in
`infrastructure/scheduler/eastmoney.py`. The legacy
`stock_analysis.eastmoney_scheduler` path is a module-identity alias, and
market-data orchestration imports the canonical infrastructure module directly.
Concurrency limits, per-source pacing, priority ordering and environment-variable
names are unchanged. This moves only the scheduler mechanism; EastMoney HTTP
protocol parsing and retry/fallback orchestration remain transitional in
`stock_analysis.data` pending dedicated provider parity tests.

## Three-provider contract: EastMoney extraction

EastMoney now has a dedicated adapter at
`backend/infrastructure/market_data/providers/eastmoney.py` and is registered
alongside Sina and Tencent. It owns the EastMoney wire protocol, mirror selection,
HTTP/JSON validation, source-guard interaction, K-line/trends parsing, symbol
mapping, quote parsing and volume/amount fields. The legacy
`stock_analysis.data` module delegates its public `em_get_json`, `em_kline`
and `em_trends` entry points to the adapter; its wrappers preserve the existing
monkeypatch seam for tests and external callers.

The registry order is EastMoney, Sina, Tencent. This is provider registration
order, not a change to fallback policy: existing orchestration continues to
select EastMoney first, then Sina, then Tencent where its current code specifies.

EastMoney's quote adapter uses the same normalized quote keys as the other
providers, maps exchange-prefixed symbols to EastMoney secids, and preserves
EastMoney's convertible-bond volume unit (lots/"手"). Historical K-line
normalization retains the source's bar-end timestamps and the established
open/close/high/low field ordering.

Added offline tests cover Protocol conformance, registry lookup, exchange-symbol
mapping, K-line normalization, quote normalization and minute-window parameters.
These tests do not establish live provider availability or cross-source market
data parity; those still require fixture comparisons and controlled runtime checks.

## Market-data orchestration split: pure bar schedule extracted

The pure A-share session bar schedule now belongs to
`domains/market/bar_schedule.py`: bar-end grids, per-day bar counts, expected
last fully closed bar, missing-bar counting (including the currently forming
bar), and initial whole-day fetch-window calculation. Trading-calendar lookups
are injected as callbacks; the domain policy has no SQLite or FastAPI dependency.

`stock_analysis.data` retains compatibility wrappers and supplies the existing
store-backed trading-calendar callbacks. This preserves the current cache,
gap-cooldown and fetch orchestration behavior while establishing a domain-owned
policy boundary. At this extraction stage `accumulate_minute` still belonged to the legacy module. It was subsequently moved to Application after the V1 minute-bar adapter and repository port were established.

## Application-owned minute-bar synchronization

The minute-bar accumulation workflow has moved from `stock_analysis.data` to
`application/services/market_data_sync.py`. Its persistence dependency is now
the `MinuteBarRepository` Protocol in `application/ports/minute_bars.py`.
The legacy `accumulate_minute` function is a compatibility entry point that
constructs the use case with the existing V1 `stock_analysis.store` adapter.

The use case retains the existing semantics: TTL caching, page-limited reads,
off-hours complete-snapshot short-circuit, gap counting, overlap fetch windows,
large-gap handling, source-busy short retry, source-unavailable local fallback,
gap cooldown, volume provenance propagation, and merge/readback behavior.
The Application service contains no SQLite, Redis, FastAPI, or provider-specific imports. The later `V1MinuteBarRepositoryAdapter` replaced the transitional structural injection of the whole Store module.

This was an intermediate boundary. P2-3 subsequently introduced the named Infrastructure adapter, leaving the Store module as a compatibility facade.

## Stock-minute provider orchestration extraction

The stock-minute fallback chain has moved to
`application/services/stock_market_data.py`. It consumes the shared
`MarketDataProvider` contract and preserves the production order
EastMoney → Sina → Tencent. The legacy `stock_analysis.data.fetch_minute`
entry point lazily constructs this service and remains source-compatible.

The Application use case owns only fallback orchestration. Bar persistence,
incremental gap handling and TTL behavior are delegated to
`MarketDataSyncService`; provider wire formats remain in Infrastructure.
Offline tests cover all three fallback outcomes and verify that later providers
are called only after preceding providers fail.

The remaining `stock_analysis.data` module at this checkpoint contained legacy AkShare daily fetching, local CSV compatibility, stock/index history pagination and wrappers. The follow-up sections below record the subsequent extraction of those daily and history paths; the compatibility facade remains by design.

## Pure OHLCV aggregation moved into Market Domain

`domains/market/bar_aggregation.py` now owns 5-minute-to-higher-period
aggregation and natural-week aggregation. The legacy `data.resample_*`
functions are compatibility wrappers only. The extraction preserves the
existing bar-end bucketing rule, lunch-session separation, partial current-bar
emission, OHLC first/max/min/last semantics, summed volume, and weekly labels
at the last trading date.

Offline golden examples cover intraday boundaries, OHLCV aggregation and week
labels. This completes another pure-rule boundary; it does not yet remove the
remaining legacy history pagination and AkShare daily-data orchestration.

## Shared OHLCV normalization

`infrastructure/market_data/normalization.py` now owns the common DataFrame
normalizer used by the EastMoney adapter and legacy V1 data facade. It retains
the existing Chinese-to-English field mapping, numeric conversion, selected
OHLCV columns, timestamp sort and duplicate-timestamp keep-last behavior.
`stock_analysis.data.normalize_ohlc` is now a compatibility wrapper. Provider-
specific raw parsing remains inside each provider adapter.


## P2-2 follow-up status (2026-12-14)

EastMoney and the three-provider registry are present. Daily/index fallback, bounded stock-history pagination, incremental daily stock synchronization and AkShare compatibility now have Application/Infrastructure owners, while the legacy function names remain as facades. P2-2 is structurally close to complete; live three-source parity and automated test execution remain outstanding.

GitHub Actions continues to fail before runner allocation (zero steps executed) on the latest checked run `49342138412`. No test, typecheck or build success is claimed.


## P2-3 persistence facade status

The legacy L1 TTL implementation has moved to
`infrastructure.cache.local_ttl`; `stock_analysis.store` preserves its old
module attributes as aliases. Dedicated V1 repositories now own market bars
(including retention pruning), bond profiles/history/events, market ticks,
snapshots/selection snapshots, universe/fetch markers, sync-state documents,
fusion-strategy versions and static backtest pools. These are incremental extractions. Dynamic-pool evaluation/capture and bond coverage queries have since moved to an Application service and dedicated repositories; trading-calendar policy now lives in Market Domain and its AkShare provider in Infrastructure. V1 schema initialization remains an Infrastructure lifecycle responsibility.


## P2-2 daily-history and AkShare compatibility extraction

Daily-history cache and fallback orchestration now lives in
`application/services/daily_market_data.py`. It coordinates the established
EastMoney→Sina fallback for bounded A-share daily fetches, the EastMoney→Sina
→Tencent full-stock-daily fallback, Sina share-to-lot volume conversion and
cached index daily reads. Legacy `stock_analysis.data` functions remain
wrappers; AkShare function resolution and EastMoney/Tencent calls are injected
at the compatibility boundary so existing monkeypatch seams remain usable.

The version-sensitive AkShare private code-map patch now lives in
`infrastructure/market_data/providers/akshare_compat.py`. It remains lazy,
fail-soft and exposed through the legacy `data._CodeIdMap`,
`data._patch_code_id_map` and `ensure_akshare_patch()` entry points.

New application-service tests cover source fallback, requested date windows,
cache reuse, index filtering, volume conversion, bounded cursor pagination,
incremental daily-bar persistence and bulk failure isolation. These tests are
committed but still await a CI runner. The old pagination and daily-sync
functions now delegate to their extracted services; live provider parity and
runtime verification remain open.


## Follow-up: bounded stock-history reads and daily synchronization

The remaining stock-history read/write orchestration has been separated from
the legacy facade:

- `application/services/stock_kline_history.py` owns cursor-based local
  pagination for daily, weekly, 1m, 5m, 15m, 30m and 60m bars. It reads only
  bounded pages and explicitly keeps historical pagination network-free.
- `application/ports/stock_bars.py` defines the read contract.
- `application/services/stock_daily_sync.py` owns the daily-bar incremental
  synchronization and bulk stock-universe sync workflow.
- `application/ports/daily_bars.py` defines the persistence contract.
- `stock_analysis.data` keeps the old callable names and injects the V1 Store
  facade as the repository adapter.

Regression tests cover cursor exclusivity, bounded page sizes, resampling
warm-up reads, EastMoney-to-fallback daily synchronization, local persistence,
bulk symbol deduplication and per-symbol failure isolation. These tests are
committed but are not yet executed because the GitHub Actions jobs still lack
runners. The legacy full-history `fetch_stock_kline` entry point remains for
compatibility; UI/replay code should prefer the bounded initial-page, tail and
cursor-page entry points.


## Trading calendar ownership

Exchange timezone conversion, weekday/holiday evaluation, trading-session
boundaries, opening-window detection, last-closed-trading-day calculation and
holiday-set construction now live in `domains/market/trading_calendar.py`.
The AkShare version-sensitive trade-date call lives in
`infrastructure/market_data/providers/akshare_calendar.py`. The legacy
`stock_analysis.store` facade keeps the existing calendar state names and
function signatures so fixed-calendar tests and existing consumers can still
inject holiday fixtures. Refresh orchestration remains behind that facade for
now; domain policy is independently tested.


## Universe synchronization ownership

The once-per-day V1 universe write workflow now lives in
`application/services/universe_sync.py`, depending on the
`UniverseRepository` port. It retains the existing fetch-marker guard,
industry JSON enrichment, null convert-price handling, timestamp format and
daily snapshot date. `stock_analysis.store.save_universe` remains the
compatibility entry point. Tests cover mapping, one-time persistence and the
already-fetched short circuit.


The minute-sync port no longer receives the `stock_analysis.store` module
directly. `V1MinuteBarRepositoryAdapter` composes the extracted market-bar
repository with the existing TTL and exchange-calendar policies. The legacy
data facade constructs this Infrastructure adapter; the Application service
depends only on `MinuteBarRepository`. Protocol conformance and delegation
have dedicated tests.


AkShare daily endpoint details now live in
`infrastructure/market_data/providers/akshare_daily.py`: EastMoney daily
history, Sina full-history fallback, Sina stock-symbol formatting and Shanghai
Composite index history. The legacy facade retains its imported `data.ak`
module object and wrapper names for compatibility/monkeypatching, but the
provider owns the endpoint selection and market-prefix mapping. Provider tests
cover EastMoney arguments, Shanghai/Shenzhen/Beijing prefixes and index lookup.


The bounded daemon-thread timeout and shared retry loop have also moved to
`infrastructure/market_data/retry.py`. Source-guard callbacks, EastMoney
scheduler admission, retry backoff, and timeout execution are injected into the
Infrastructure executor. `stock_analysis.data.retry_call` and
`_call_bounded` remain compatibility wrappers and pass their current module
callbacks at invocation time, preserving the existing source-guard monkeypatch
tests and external imports.


A final static review found and corrected a quote-field omission: the EastMoney
`ulist` request now explicitly asks for `f13` (market identifier), which the
parser uses to distinguish Shanghai from Shenzhen/Beijing securities and to
match returned rows against requested `secid` values. Without requesting this
field, real Shanghai quote rows could be dropped or misclassified even though
fixtures supplied `f13`. The provider regression test now asserts that the
wire request includes it.


The initial stock-K-line page entry point now shares the same cursor-page reader
as subsequent history loads. It performs only the required bounded provider
sync (minute warm-up or one daily-sync trigger), then delegates local reads and
higher-period aggregation to `StockKlineHistoryService`; this removes a second
copy of pagination/resampling logic from the compatibility facade.


The maximum-page warm-up budget was corrected during review: 60-minute pages
now request up to 20,000 underlying 5-minute bars (enough for the 1,000-bar
page cap), and weekly pages can read up to 10,000 daily bars. The previous
5,000-row cap could silently return fewer than 500 60-minute bars while
reporting no further history. Regression tests cover the 1,000-bar 60m and
weekly request budgets.


Weekly cursor pagination was also tightened: a weekly cursor now moves the
daily-history query boundary to the Monday of the cursor week before resampling.
This prevents Monday-through-Thursday fragments from being emitted as a
duplicate partial week when the cursor is a Friday weekly-bar label.


Daily stock synchronization now also receives an Infrastructure-owned
`V1DailyBarRepositoryAdapter`, composing the V1 market-bar and universe
repositories with the exchange-calendar callback. The Application
`StockDailySyncService` no longer receives the legacy Store module directly;
its daily-bar and universe dependencies are expressed by
`DailyBarRepository`.


Cursor-based stock-history reads now receive
`V1StockBarRepositoryAdapter` rather than the Store module. This completes
the Infrastructure implementation of the `StockBarRepository` port used by
`StockKlineHistoryService`; the legacy data facade only composes adapters and
keeps the public function signatures.


The architecture migration suite now asserts that the three Application market
data services are composed with named V1 Infrastructure adapters
(`V1MinuteBarRepositoryAdapter`, `V1DailyBarRepositoryAdapter` and
`V1StockBarRepositoryAdapter`) rather than receiving the Store module. These
composition checks do not open the database or issue network requests.


Daily CSV cache file access has moved behind the `DailyHistoryCache` port and
the Infrastructure `CsvDailyHistoryCache` adapter. The adapter preserves the
legacy `daily_{symbol}_{start}_{end}.csv` and
`index_sh000001_{start}_{end}.csv` filenames and parsed-date behavior. The
Application daily-history service no longer imports `os` or performs direct
CSV reads/writes.


The daily universe sync use case no longer opens or parses
`stock_industry.json` itself. It depends on an
`IndustryMappingRepository` port, implemented by
`JsonIndustryMappingRepository` in Infrastructure. The market-data
architecture test now forbids the Application services from importing SQLite,
AkShare, FastAPI, Redis, or direct JSON/OS/path file-I/O modules.


## P2-2 follow-up reconciliation

The earlier note that stock-history pagination and incremental daily sync were
still in `stock_analysis.data` is stale. Current `data.py` is now a
compatibility/composition facade for these workflows:

- `StockKlineHistoryService` reads persisted stock K-line pages through the
  V1 stock-bar port adapter.
- `StockDailySyncService` coordinates bounded EastMoney daily fetches,
  fallback history, V1 daily-bar persistence and cursor-based page reads.
- `V1MinuteBarRepositoryAdapter`, `V1DailyBarRepositoryAdapter` and
  `V1StockBarRepositoryAdapter` bridge the legacy V1 Repository to the
  Application ports.
- `MarketDataSyncService` owns minute-bar gap fill, cooldown, TTL, paging and
  fallback coordination; `data.accumulate_minute` remains the compatibility
  entry point.
- `DailyMarketDataService` owns daily/index history cache and provider
  fallback; AkShare wire calls are delegated to
  `AkShareDailyProvider`, and CSV cache handling to
  `CsvDailyHistoryCache`.

P2-2 is therefore at the facade-hardening and behavior-parity stage, not at the
initial extraction stage. Remaining checks are legacy signature parity,
monkeypatch seam compatibility, provider fallback semantics, bounded paging,
and end-to-end persisted-bar consistency. CI has not yet executed the new
regression tests.


## P2-1 EastMoney adapter compatibility hardening

Static review found that the extracted EastMoney Provider referenced the shared
HTTP client and OHLCV normalizer without importing them. The provider now
resolves the shared HTTP client lazily and imports the canonical normalizer.
Its HTTP entry point accepts optional injected HTTP, guard and scheduler
callables; the legacy `stock_analysis.data.em_get_json` facade passes its
existing `before_request`, `after_request` and `block_source` seams through
to the provider. This preserves the old ingestion tests' monkeypatch behavior
while keeping the default provider path independent of the legacy facade.

A direct provider test now verifies shared HTTP-client resolution, scheduler
entry, guard callbacks and successful payload validation. Existing provider
K-line tests exercise the canonical OHLCV normalizer; legacy ingestion tests
cover 429 retry-after, business rc errors and malformed payloads. These tests
are committed but remain unexecuted while Actions has no allocated Runner.


## Provider contract clarification (2026-12-15)

The registry's `MarketDataProvider.kline()` method is a low-level compatibility
query, not the normalized persistence boundary. Its `volume` may retain the
provider-native unit: Sina's raw `kline()` intentionally returns unconverted
volume, while `minute_window()` and `daily()` convert it to the canonical
application unit `手`. EastMoney and Tencent also expose low-level `kline()`
methods, but application synchronization and persistence must use the
asset-aware `minute_window()` / `daily()` methods.

The Protocol documentation now states this distinction explicitly. A registry
contract test checks that EastMoney, Sina and Tencent all satisfy the same
application-facing method contract and that all three remain registered.
Existing provider-specific tests continue to own the exact volume-conversion,
bar-order and timestamp semantics. This clarification changes no runtime
conversion and preserves the legacy raw Sina `kline()` behavior.


A provider golden-vector regression now feeds equivalent stock, Shenzhen
convertible-bond and index minute bars through all three adapters. It locks the
OHLC values, end-of-bar timestamp and canonical volume unit (`手`) to the same
result while supplying source-native Sina volumes (shares for stocks/indexes,
sheets for Shenzhen convertible bonds). This complements the individual
provider parser tests and catches a future accidental double-conversion or
missing conversion at the adapter boundary. The test is committed but awaits
execution on a real runner.

## Risk-center market-data health diagnostics

The read-only registry lives at `application.services.market_data_health`. It tracks the 399006 15m and daily acquisition paths plus the all-market `market_tick` sync. The 15m facade reports EastMoney/Sina/Tencent attempts around the existing `MarketDataSyncService` call; the daily `IndexDailyHistoryService` reports provider validation/fallback and repository write failures. Health query endpoints are owned by `api/v1/routers/risk.py`; the UI consumes them from `RiskAdvisorView.vue`.

The current diagnostic event buffer is bounded and process-local (1000 events); it is not a durable log store and is cleared on restart. Do not present it as historical audit storage. No DDL was added. Provider success remains DEGRADED while bar completion/source revision evidence is unknown; only verified quality may become HEALTHY. The RiskAdvisor integration is read-only assessment evidence, not a central order-admission guard. Full ExecutionGuard integration remains gated by the risk/DB contract work.