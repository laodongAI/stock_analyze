import { apiGet, apiPost } from "./http";

export const ledgerNames = { live_account: "券商快照", manual_paper: "手动模拟", v2_paper: "V2 模拟" };
export type Ledger = keyof typeof ledgerNames;
export interface Account { ledger_type: Ledger; account_id: string; name: string }
export interface Intent { code: string; limit_price?: number; stop_price?: number; quantity?: number }
export interface Finding {
  rule_id: string; decision: string; code: string | null; reason: string; action: string;
  actual: unknown; threshold: unknown; source: string; as_of: string | null;
}
interface Evidence {
  tick?: { ts: string; price: number; chg_pct?: number; best_bid?: number; best_ask?: number; trading_status?: string; market_phase?: string };
  profile?: { name: string; industry?:string; expire_date?: string; updated_at: string };
  events?: { event_type: string; event_status: string; announced_date?: string; effective_date?: string;
    redemption_date?: string; last_trade_date?: string; observed_at: string; source: string }[];
}
export interface RiskExposureGroup {
  value: number; weight_pct: number | null; bond_codes: string[];
  stock_code?: string; industry?: string; stock_codes?: string[];
  profile_as_of?: string | null; mapping_conflict?: boolean;
}
export interface RiskDimension {
  status: "COMPLETE" | "PARTIAL" | "UNKNOWN";
  coverage_pct: number | null; mapped_value: number; unmapped_value: number;
  groups: RiskExposureGroup[];
}
export interface RiskDimensions {
  basis: string; as_of: string;
  stock: RiskDimension; industry: RiskDimension; unknown_value_positions: number;
}
export interface RiskReport {
  assessment_id: string; ledger_type: Ledger; account_id: string; as_of: string; assessed_at: string;
  decision: string; rule_results: Finding[]; market: Record<string, Evidence>;
  entry_permission?: "BLOCKED_DATA" | "NOT_GRANTED";
  execution_authorized?: boolean;
  guard?: { state?: string; reason?: string } | null;
  market_data_health?: MarketHealthSnapshot | null;
  risk_dimensions?: RiskDimensions;
  metrics: Record<string, number | null>;
  positions: { code: string; name?: string; quantity: number; available?: number; cost: number;
    mark: number | null; value: number | null; weight_pct: number | null; weight?: number | null;
    unrealized_pnl_amount: number | null; unrealized_pnl_pct: number | null; stop_distance_pct: number | null; as_of: string;
    protected_risk?: number; stops?: number[] }[];
  orders: { code: string; side: string; remaining: number; limit_price: number;
    reserved_cash: number; status: string; stop_price?: number }[] | null;
  trial: (Intent & { budget_max: number; max_quantity: number; cash_max: number; cash_required: number;
    risk_budget: number; new_risk: string; risk_per_bond: number; protected_risk: string;
    remaining_budget_before_order: string; pending_risk: string; commission_rate: number; slippage_rate: number }) | null;
}

export type MarketHealthStatus = "HEALTHY" | "DEGRADED" | "FAILED" | "UNKNOWN";
export interface MarketHealthComponent {
  component_id: string; display_name: string; status: MarketHealthStatus;
  provider_id?: string | null; active_source?: string | null;
  last_attempt_at?: string | null; last_success_at?: string | null;
  last_bar_timestamp?: string | null; last_received_at?: string | null;
  freshness_age_ms?: number | null; latency_ms?: number | null;
  consecutive_failures: number; fallback_used: boolean | null; quality_status: string;
  source_revision?: string | null;
  reason_codes: string[]; last_error?: string | null;
}
export interface MarketHealthSnapshot {
  health_snapshot_id: string; observed_at: string; overall_status: MarketHealthStatus;
  components: MarketHealthComponent[];
  risk_impact: { entry_blocked: boolean; affected_timeframes: string[]; reason_codes: string[] };
}
export interface MarketHealthDiagnostic {
  event_id: string; component_id: string; occurred_at: string; level: string;
  success: boolean; provider_id?: string | null; fallback_used: boolean | null;
  latency_ms: number; bar_timestamp?: string | null; error_code?: string | null;
  exception_type?: string | null; sanitized_message?: string | null; source_revision?: string | null;
  correlation_id: string;
}
export interface T0SellPosition {
  code: string; quantity: number; available_quantity: number | null; frozen_quantity: number | null;
  cost_price: number | null; mark_price: number | null; weight_pct: number | null;
  unrealized_pnl_amount: number | null; unrealized_pnl_pct: number | null;
  stop_price: number | null; stop_distance_pct: number | null;
  best_bid: number | null; best_ask: number | null; quote_ts: string | null;
  quote_time_semantics: string; trading_status: string | null; market_phase: string | null;
  redemption_status: string | null; last_trade_date: string | null; redemption_date: string | null;
  redemption_source: string | null; redemption_observed_at: string | null;
  underlying_code: string | null; industry: string | null; mapping_status: string;
  st_status: string; delist_risk_status: string; liquidity_status: string;
  best_bid_size: number | null; best_ask_size: number | null; available_notional: number | null;
  reason_codes: string[];
}
export interface T0SellRiskDTO {
  assessment_id: string; account_id: string; ledger_type: Ledger; as_of: string;
  data_status: "COMPLETE" | "PARTIAL" | "UNKNOWN";
  reason_codes: string[]; account_risk: Record<string, number | string | null>;
  positions: T0SellPosition[];
}
export interface EntryGate15mDTO {
  assessment_id: string; as_of: string; rule_version: string | null;
  data_status: "COMPLETE" | "PARTIAL" | "UNKNOWN";
  decision: "ALLOW" | "BLOCK" | "UNKNOWN"; reason_codes: string[];
  bar_timestamp: string | null; time_semantics: string | null; provider: string | null;
  source_batch_id: string | null; freshness_status: string | null;
  ohlcv: Record<string, number | null>; indicators: Record<string, number | string | null>;
  market_context: Record<string, string | number | null>;
  bond_risk: Record<string, string | number | null>;
  account_risk: Record<string, string | number | null>;
  evidence_ids: string[]; missing_fields: string[];
}
export interface RiskReadOnlyCards {
  read_only: true; order_submission: false; automatic_sell: false;
  t0_sell_risk: T0SellRiskDTO; entry_gate_15m: EntryGate15mDTO;
}
const root = "/api/v1/risk";
export const getMarketDataHealth = () => apiGet<MarketHealthSnapshot>(root + "/market-data/health");
export const getMarketDataDiagnostics = (component: string, limit = 50, offset = 0) =>
  apiGet<{ component_id: string; total: number; limit: number; offset: number;
    items: MarketHealthDiagnostic[]; current: MarketHealthComponent }>(
      `${root}/market-data/health/${encodeURIComponent(component)}/diagnostics?limit=${limit}&offset=${offset}`);
export const listAccounts = () => apiGet<{ accounts: Account[]; unavailable: Ledger[] }>(root + "/accounts");
export const assessAccount = (a: Account) => apiGet<RiskReport>(
  `${root}/accounts/${a.ledger_type}/${encodeURIComponent(a.account_id)}/assessment`);
export const getRiskReadOnlyCards = (a: Account) => apiGet<RiskReadOnlyCards>(
  `${root}/accounts/${a.ledger_type}/${encodeURIComponent(a.account_id)}/read-only-cards`);
export const get15mEntryGate = (code: string) =>
  apiGet<EntryGate15mDTO>(`${root}/entry-gate/15m/${encodeURIComponent(code)}`);
export const previewBuy = (account_id: string, { code, quantity, limit_price, stop_price }: Intent) =>
  apiPost<RiskReport>(root + "/assessments/orders", {
    ledger_type: "manual_paper", account_id, code, quantity, limit_price, stop_price,
  });

export function amount(value: unknown, digits = 2) {
  return value == null || value === "" || !Number.isFinite(Number(value)) ? "—" :
    Number(value).toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}
export function displayTime(value?: string | null) {
  if (!value) return "未知";
  if (!/(Z|[+-]\d\d:\d\d)$/.test(value)) return value.replace("T", " ").slice(0, 19);
  return new Date(value).toLocaleString("sv-SE", { timeZone: "Asia/Shanghai" });
}
