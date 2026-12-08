import { apiGet, apiPost } from "@/api/http";

export interface CombinationPoolItem {
  code: string; name?: string; rank: number; score: number; selected?: boolean; status?: "selected" | "excluded";
  reasons: string[]; score_parts: Record<string, number>; snapshot: Record<string, unknown>;
}
export interface CombinationPoolSnapshot {
  run_id: string; combination_id: string; combination_version: number;
  selection_strategy_id: string; selection_version: number;
  as_of: string; selected_count: number; candidate_count: number; excluded_count?: number; market_state?: string;
  state: string; reason: string; created_at?: string;
  items: CombinationPoolItem[]; selected_items?: CombinationPoolItem[]; excluded_items?: CombinationPoolItem[]; rule_version: string;
}
export async function fetchCombinationSelectionPool(combinationId: string, version?: number): Promise<{
  current: CombinationPoolSnapshot | null; history: Array<Record<string, unknown>>; changes: Array<Record<string, unknown>>;
}> {
  return apiGet(`/api/strategy/combinations/${encodeURIComponent(combinationId)}/selection-pool${version ? `?version=${version}` : ""}`);
}
export async function runCombinationSelectionPool(combinationId: string, version: number): Promise<CombinationPoolSnapshot> {
  return apiPost(`/api/strategy/combinations/${encodeURIComponent(combinationId)}/selection-pool/run`, { version, actor: "operator" });
}
export async function reviewCombinationSelectionRun(combinationId: string, runId: string): Promise<Record<string, unknown>> {
  return apiGet(`/api/strategy/combinations/${encodeURIComponent(combinationId)}/selection-pool/runs/${encodeURIComponent(runId)}/review`);
}
