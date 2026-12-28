import { apiGet } from "@/api/http";

export type CB5MPool = "LINKAGE_CORE" | "SPECULATIVE_GAMBLE";
export interface CB5MShadowEvent {
  event_id?: string;
  event_type?: string;
  signal_id?: string | null;
  pool_tier?: CB5MPool | string | null;
  strategy_version?: string | null;
  source_batch_id?: string | null;
  exchange_ts?: string | null;
  payload?: Record<string, unknown>;
}
export interface CB5MPoolGate {
  pool_tier?: string;
  status?: string;
  signal_count?: number;
  triggered_signal_count?: number;
  valid_triggered_signal_count?: number;
  distinct_exchange_trading_days?: number;
  morning_window_covered?: boolean;
  afternoon_window_covered?: boolean;
  stale_leak_cnt?: number;
  audit_traceability_pct?: number | null;
  hard_filter_coverage_pct?: number | null;
  false_breakout_rate_pct?: number | null;
  false_breakout_counts?: Record<string, number>;
  false_breakout_unclassified_count?: number;
  mfe_30m_p50_pct?: number | null;
  mfe_30m_p25_pct?: number | null;
  mae_30m_p50_pct?: number | null;
  mae_30m_p90_pct?: number | null;
  slippage_adjusted_economics_status?: string;
  slippage_adjusted_win_rate_pct?: number | null;
  expectancy_after_costs_pct?: number | null;
  expectancy_before_fees_after_spread_slippage_pct?: number | null;
  average_round_trip_spread_bps?: number | null;
  average_round_trip_slippage_bps?: number | null;
  average_round_trip_fee_bps?: number | null;
  round_trip_win_count?: number;
  round_trip_loss_count?: number;
  round_trip_sample_count?: number;
  paired_evaluation_event_ids?: string[];
  economics_missing_reason?: string | null;
  gate_checks?: Record<string, boolean>;
  missing_evidence?: string[];
}
export interface CB5MGateResponse {
  ok?: boolean;
  mode?: string;
  order_submission?: boolean;
  overall_status?: string;
  events_scanned?: number;
  event_scan_limit?: number;
  truncated_possible?: boolean;
  pools?: Partial<Record<CB5MPool, CB5MPoolGate>>;
}
export interface CB5MEvidenceResponse {
  ok?: boolean;
  mode?: string;
  order_submission?: boolean;
  count?: number;
  events?: CB5MShadowEvent[];
}
export interface CB5MProviderStatusResponse {
  ok?: boolean;
  provider?: {
    status?: string;
    provider_id?: string | null;
    contract_version?: string | null;
    evidence_id?: string | null;
    reason_code?: string;
    live_signal_eligible?: boolean;
    live_scan_status?: string;
    replay_worker_eligible?: boolean;
  };
  replay_worker?: {
    status?: string;
    enabled_by_config?: boolean;
    thread_alive?: boolean;
    stop_requested?: boolean;
    execution_authorized?: boolean;
  };
  execution_authorized?: boolean;
  order_submission?: boolean;
}
export interface CB5MScanReadinessComponent {
  status?: string;
  reason_code?: string;
  [key: string]: unknown;
}
export interface CB5MScanReadiness {
  status?: string;
  bond_code?: string;
  as_of_utc?: string;
  components?: Partial<Record<"provider" | "bars" | "calendar" | "instrument_mapping" | "risk_snapshot", CB5MScanReadinessComponent>>;
  reason_codes?: string[];
  feature_evaluation_wired?: boolean;
  live_signal_eligible?: boolean;
  execution_authorized?: boolean;
  order_submission?: boolean;
}
export interface CB5MScanResponse {
  ok?: boolean;
  mode?: string;
  order_submission?: boolean;
  execution_authorized_snapshot?: boolean;
  signal_id?: string;
  signal_event_written?: boolean;
  transition_persisted?: boolean;
  transition?: Record<string, unknown>;
  freshness_status?: string;
  data_completeness?: string;
  risk_gate_result?: string;
  blocked_reasons?: string[];
  source_batch_id?: string | null;
  exchange_ts?: string | null;
  replay_tasks_scheduled?: number;
  replay_schedule_errors?: string[];
  market_data?: {
    source_provider?: string;
    contract_version?: string;
    time_semantics?: string;
    provider_contract_status?: string;
    source_batch_id?: string | null;
    bond_bar_count?: number;
    stock_bar_count?: number;
    underlying_code?: string | null;
  };
  scan_readiness?: CB5MScanReadiness;
  next_gate?: string;
  [key: string]: unknown;
}

export function fetchCB5MProviderStatus() {
  return apiGet<CB5MProviderStatusResponse>("/api/v2/strategy/cb5m/shadow/provider");
}

export function fetchCB5MGate() {
  return apiGet<CB5MGateResponse>("/api/v2/strategy/cb5m/shadow/gate");
}
export function fetchCB5MEvidence(limit = 200) {
  return apiGet<CB5MEvidenceResponse>(`/api/v2/strategy/cb5m/shadow/evidence?limit=${limit}`);
}
export function scanCB5MSymbol(input: {
  symbol: string; strategyId: string; strategyVersion: number; pool: CB5MPool;
}) {
  const query = new URLSearchParams({
    strategy_id: input.strategyId,
    strategy_version: String(input.strategyVersion),
    pool_tier: input.pool,
  });
  return apiGet<CB5MScanResponse>(
    `/api/v2/strategy/cb5m/shadow/scan/${encodeURIComponent(input.symbol)}?${query.toString()}`,
  );
}
