import { apiGet } from "@/api/http";
import type { StrategyNodeSummary } from "./types";

interface NodeDto {
  node_id: string;
  version: number;
  title: string;
  category: string;
  description: string;
  output_type: StrategyNodeSummary["outputType"];
  required_timeframes: string[];
  warmup_bars: number;
}
interface NodeListResponse { ok: boolean; nodes: NodeDto[] }

export async function fetchStrategyNodes(category?: string): Promise<StrategyNodeSummary[]> {
  const query = category ? `?category=${encodeURIComponent(category)}` : "";
  const response = await apiGet<NodeListResponse>(`/api/v2/strategy/nodes${query}`);
  if (!response.ok) throw new Error("策略节点目录加载失败");
  return response.nodes.map((node) => ({
    nodeId: node.node_id,
    version: node.version,
    title: node.title,
    category: node.category,
    description: node.description,
    outputType: node.output_type,
    requiredTimeframes: node.required_timeframes,
    warmupBars: node.warmup_bars,
  }));
}
