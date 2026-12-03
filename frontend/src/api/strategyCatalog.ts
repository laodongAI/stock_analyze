import { apiGet } from "@/api/http";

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
  category: "research" | "fusion" | string;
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
