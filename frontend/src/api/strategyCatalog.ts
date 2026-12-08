import { apiGet, apiPost } from "@/api/http";

export type StrategyCategory = "research" | "fusion" | "domain" | "all";
export interface StrategyCapabilities {
  backtest?: boolean;
  event_study?: boolean;
  paper?: boolean;
}
export interface StrategyCatalogItem {
  strategy_id: string;
  version: number;
  strategy_type: "selection" | "trading" | "combination" | "event" | string;
  category: "research" | "fusion" | "domain" | string;
  name: string;
  description?: string;
  timeframe?: string;
  evidence?: string;
  parameters?: Record<string, unknown>;
  config?: Record<string, unknown>;
  execution?: Record<string, unknown>;
  lifecycle_status?: string;
  immutable?: boolean;
  source?: string;
  capabilities?: StrategyCapabilities;
  created_at?: string;
}
export interface StrategyVersionRecord {
  strategy_id: string;
  version: number;
  kind: string;
  lifecycle: string;
  snapshot: Record<string, unknown>;
  digest: string;
  created_at: string;
}
export interface StrategyLifecycleEvent {
  from_status: string | null;
  to_status: string;
  actor: string;
  reason: string;
  evidence: Record<string, unknown>;
  created_at: string;
}
export interface StrategyCatalogResponse {
  items: StrategyCatalogItem[];
  total: number;
  categories: Record<string, number>;
  contract_version: number;
  writable: boolean;
  note?: string;
}
export async function fetchStrategyCatalog(category: StrategyCategory = "all"): Promise<StrategyCatalogResponse> {
  const query = category === "all" ? "" : `?category=${encodeURIComponent(category)}`;
  const result = await apiGet<StrategyCatalogResponse>(`/api/strategy/catalog${query}`);
  if (!result || !Array.isArray(result.items) || typeof result.total !== "number") {
    throw new Error("策略目录响应格式不符合 contract_version=1");
  }
  return result;
}
export async function fetchStrategyVersions(strategyId: string): Promise<StrategyVersionRecord[]> {
  const result = await apiGet<{ strategy_id: string; versions: StrategyVersionRecord[] }>(
    `/api/strategy/definitions/${encodeURIComponent(strategyId)}/versions?limit=100`,
  );
  return Array.isArray(result?.versions) ? result.versions : [];
}
export async function fetchStrategyLifecycleEvents(strategyId: string, version: number): Promise<StrategyLifecycleEvent[]> {
  const result = await apiGet<{ strategy_id: string; version: number; events: StrategyLifecycleEvent[] }>(
    `/api/strategy/definitions/${encodeURIComponent(strategyId)}/versions/${version}/events`,
  );
  return Array.isArray(result?.events) ? result.events : [];
}

export interface StrategyEvidenceRecord {
  evidence_id: string;
  evidence_kind: "backtest" | "paper" | "risk_review" | string;
  source_type: string;
  source_id: string;
  content_digest: string;
  status: string;
  created_at: string;
}
export interface StrategyLifecycleAudit {
  strategy_id: string;
  version: number;
  projected_status: string;
  event_status: string | null;
  event_count: number;
  consistent: boolean;
  errors: string[];
}
export async function fetchStrategyEvidence(strategyId: string, version: number): Promise<StrategyEvidenceRecord[]> {
  const result = await apiGet<{ strategy_id: string; version: number; evidence: StrategyEvidenceRecord[] }>(
    `/api/strategy/definitions/${encodeURIComponent(strategyId)}/versions/${version}/evidence`,
  );
  return Array.isArray(result?.evidence) ? result.evidence : [];
}
export async function fetchStrategyLifecycleAudit(strategyId: string, version: number): Promise<StrategyLifecycleAudit> {
  return apiGet<StrategyLifecycleAudit>(
    `/api/strategy/definitions/${encodeURIComponent(strategyId)}/versions/${version}/audit`,
  );
}

export interface StrategyPaperRun {
  run_id: string;
  combination_id: string;
  combination_version: number;
  account_id: string;
  state: string;
  initial_cash: number;
  available_cash?: number;
  realized_pnl?: number;
  execution_connected: boolean;
  ledger_ready?: boolean;
  selection_run_id?: string;
  created_at: string;
}
export async function createStrategyPaperRun(strategyId: string, version: number, initialCash: number): Promise<StrategyPaperRun> {
  return apiPost<StrategyPaperRun>(
    `/api/strategy/definitions/${encodeURIComponent(strategyId)}/versions/${version}/paper-runs`,
    { initial_cash: initialCash },
  );
}
export async function fetchStrategyPaperRuns(strategyId: string): Promise<StrategyPaperRun[]> {
  const result = await apiGet<{ strategy_id: string; instances: StrategyPaperRun[] }>(
    `/api/strategy/definitions/${encodeURIComponent(strategyId)}/paper-runs`,
  );
  return Array.isArray(result?.instances) ? result.instances : [];
}


export type StrategyPartKind = "selection" | "buy" | "sell" | "risk";
export interface DomainStrategyAsset {
  strategy_id: string; kind: StrategyPartKind; name: string; description: string;
  version: number; lifecycle: string; snapshot: Record<string, unknown>;
  digest: string; created_at: string;
}
export interface StrategyCombinationPayload {
  strategy_id: string; name: string; description?: string;
  refs: Record<StrategyPartKind, { strategy_id: string; version: number }>;
  account: { initial_cash: number; max_single_position_pct: number; max_total_exposure_pct: number; max_trade_loss_pct: number; max_drawdown_pct: number };
  execution?: Record<string, unknown>; actor?: string; reason: string;
}
export interface StrategyCombinationVersion {
  strategy_id: string; version: number; kind: string; lifecycle: string;
  snapshot: Record<string, unknown>; digest: string; created_at: string;
}
export async function fetchDomainStrategyAssets(): Promise<DomainStrategyAsset[]> {
  const result = await apiGet<{ items: DomainStrategyAsset[] }>("/api/strategy/assets");
  return Array.isArray(result?.items) ? result.items : [];
}
export async function createDomainStrategyAsset(payload: {
  strategy_id: string; kind: StrategyPartKind; name: string; description?: string;
  definition: Record<string, unknown>; parameters?: Record<string, unknown>; actor?: string; reason: string;
}): Promise<DomainStrategyAsset> {
  return apiPost<DomainStrategyAsset>("/api/strategy/assets", payload);
}
export interface CombinationOverviewItem {
  strategy_id: string; kind: "combination"; name: string; description: string;
  version: number; lifecycle: string; snapshot: Record<string, unknown>;
  digest: string; created_at: string;
}
export async function fetchCombinationOverview(): Promise<{
  combinations: CombinationOverviewItem[]; assets: DomainStrategyAsset[]; paper_runs: StrategyPaperRun[];
}> {
  return apiGet("/api/strategy/combination-center/overview");
}
export async function createCombination(payload: StrategyCombinationPayload): Promise<StrategyCombinationVersion> {
  return apiPost("/api/strategy/combinations", payload);
}

export interface AtomicSelectionBindingPayload {
  name: string; description?: string; parent_version: number;
  refs: Record<StrategyPartKind, { strategy_id: string; version: number }>;
  account: StrategyCombinationPayload["account"];
  execution?: Record<string, unknown>; actor?: string; reason: string;
  selection: {
    strategy_id: string; name: string; description?: string;
    definition: Record<string, unknown>; parameters?: Record<string, unknown>;
    expected_parent_version: number;
  };
}
export interface AtomicPartBindingPayload {
  part: "buy" | "sell" | "risk";
  name: string; description?: string; parent_version: number;
  refs: Record<StrategyPartKind, { strategy_id: string; version: number }>;
  account: StrategyCombinationPayload["account"];
  execution?: Record<string, unknown>; actor?: string; reason: string;
  strategy: {
    strategy_id: string; name: string; description?: string;
    definition: Record<string, unknown>; parameters?: Record<string, unknown>;
    expected_parent_version: number;
  };
}
export async function createCombinationVersionWithPart(
  combinationId: string, payload: AtomicPartBindingPayload,
): Promise<{ ok: boolean; strategy: StrategyVersionRecord; combination: StrategyCombinationVersion; transactional: true }> {
  return apiPost(
    `/api/strategy/combinations/${encodeURIComponent(combinationId)}/versions/with-part`,
    payload,
  );
}
export async function createCombinationVersionWithSelection(
  combinationId: string, payload: AtomicSelectionBindingPayload,
): Promise<{ ok: boolean; selection: StrategyVersionRecord; combination: StrategyCombinationVersion; transactional: true }> {
  return apiPost<{ ok: boolean; selection: StrategyVersionRecord; combination: StrategyCombinationVersion; transactional: true }>(
    `/api/strategy/combinations/${encodeURIComponent(combinationId)}/versions/with-selection`,
    payload,
  );
}

export async function createCombinationVersion(combinationId: string, payload: Omit<StrategyCombinationPayload, "strategy_id"> & { parent_version: number }): Promise<StrategyCombinationVersion> {
  return apiPost(`/api/strategy/combinations/${encodeURIComponent(combinationId)}/versions`, payload);
}
export async function fetchCombinationVersions(combinationId: string): Promise<StrategyCombinationVersion[]> {
  return fetchStrategyVersions(combinationId);
}
export async function transitionCombinationLifecycle(combinationId: string, version: number, payload: {
  target: string; actor?: string; reason: string; evidence?: Record<string, string>;
}): Promise<StrategyCombinationVersion> {
  return apiPost(`/api/strategy/combinations/${encodeURIComponent(combinationId)}/versions/${version}/lifecycle`, payload);
}

export async function importLegacyStrategyAssets(): Promise<{ created: number; total: number; approval_granted: boolean; paper_enabled: boolean }> {
  return apiPost("/api/strategy/assets/import-legacy", {});
}

export interface StrategyRiskReview {
  report: { report_id: string; strategy_id: string; version: number; passed: boolean; checks: Array<Record<string, unknown>> };
  evidence: StrategyEvidenceRecord | null;
}
export interface StrategyRunInstance {
  run_id: string; combination_id: string; combination_version: number;
  account_id: string; selection_run_id: string; state: string;
  initial_cash: number; ledger_ready: boolean; execution_connected: boolean;
  prepared: boolean; paper_only: true;
}
export async function fetchCombinationStrategyRuns(combinationId?: string): Promise<StrategyRunInstance[]> {
  const query = combinationId ? `?combination_id=${encodeURIComponent(combinationId)}` : "";
  const result = await apiGet<{ ok: boolean; items: StrategyRunInstance[] }>(`/api/strategy/runs${query}`);
  return Array.isArray(result?.items) ? result.items : [];
}
export async function createCombinationStrategyRun(payload: {
  combination_id: string; combination_version: number; initial_cash?: number; actor?: string;
}): Promise<StrategyRunInstance> {
  return apiPost<StrategyRunInstance>("/api/strategy/runs", payload);
}

export async function runCombinationRiskReview(combinationId: string, version: number): Promise<StrategyRiskReview> {
  return apiPost(`/api/strategy/combinations/${encodeURIComponent(combinationId)}/versions/${version}/risk-review`, { actor: "operator" });
}

export async function transitionStrategyAssetLifecycle(strategyId: string, version: number, payload: {
  target: string; actor?: string; reason: string; evidence?: Record<string, string>;
}): Promise<StrategyVersionRecord> {
  return apiPost(`/api/strategy/assets/${encodeURIComponent(strategyId)}/versions/${version}/lifecycle`, payload);
}


export interface MacdSellPolicy {
  policy_type: "macd_staged_trend";
  execution_timeframe: "5m";
  trend_timeframe: "30m";
  macd_fast: number;
  macd_slow: number;
  macd_signal: number;
  first_exit_on_dead_cross: "half" | "all";
  first_exit_ratio: number;
  remaining_exit_confirmation: "higher_tf_dead_cross" | "higher_tf_hist_weakening" | "either";
  kdj_overbought_j: number;
  use_kdj_confirmation: boolean;
  stop_loss_pct: number;
  profit_protection: "none" | "break_even_after_first_exit" | "trailing_after_first_exit";
  trailing_drawdown_pct: number;
}
export interface MacdSellPolicyVersion {
  strategy_id: string; version: number; kind: "sell"; lifecycle: string;
  snapshot: { definition?: { policy_schema?: string; macd_exit_policy?: MacdSellPolicy } };
  digest: string; created_at: string;
}
export async function createMacdSellPolicyVersion(payload: {
  strategy_id: string; name: string; description?: string; macd_exit_policy: MacdSellPolicy;
  actor?: string; reason?: string;
}): Promise<{ ok: boolean; item: MacdSellPolicyVersion; execution_enabled: false }> {
  return apiPost("/api/strategy/sets/sell-policies", payload);
}
export async function fetchMacdSellPolicyVersions(): Promise<MacdSellPolicyVersion[]> {
  const result = await apiGet<{ ok: boolean; items: MacdSellPolicyVersion[] }>("/api/strategy/sets/sell-policies");
  return Array.isArray(result?.items) ? result.items : [];
}
