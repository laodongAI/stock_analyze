import { apiGet, apiPost } from "@/api/http";

export interface ResearchExperiment {
  id: number;
  ts: string;
  kind: string;
  strategy: string;
  codes: string;
  period: string;
  total_ret: number;
  max_dd: number;
  win_rate: number;
  trades: number;
  sharpe: number;
}
export interface ResearchReport extends ResearchExperiment {
  report?: Record<string, unknown>;
  report_integrity?: string;
}
export interface ResearchComparison {
  runs: Array<Record<string, unknown>>;
  failures: Array<Record<string, unknown>>;
  candidate_count: number;
  candidate_as_of?: string;
  comparison?: Record<string, unknown>;
  caveat?: string;
}
export async function fetchResearchExperiments(limit = 100): Promise<ResearchExperiment[]> {
  const result = await apiGet<{ runs: ResearchExperiment[] }>(`/api/backtest/runs?limit=${limit}`);
  return Array.isArray(result?.runs) ? result.runs : [];
}
export async function fetchResearchReport(id: number): Promise<ResearchReport> {
  return apiGet<ResearchReport>(`/api/backtest/runs/${id}`);
}
export async function runResearchComparison(options: { cash: number; max_positions: number; max_position_pct: number; max_total_exposure: number }): Promise<ResearchComparison> {
  return apiPost<ResearchComparison>("/api/strategy/fusion/research/compare", options);
}
