/** Strategy V2 frontend contracts. Keep these aligned with backend Pydantic schemas. */
export type StrategyKind = "selection" | "buy" | "sell" | "risk";
export type ExpressionOperator =
  | "AND" | "OR" | "NOT" | "IN" | "NOT_IN"
  | "EQ" | "NE" | "GT" | "GTE" | "LT" | "LTE" | "BETWEEN";

export interface StrategyNodeSummary {
  nodeId: string;
  version: number;
  title: string;
  category: string;
  description: string;
  outputType: "boolean" | "number" | "string" | "object";
  requiredTimeframes: string[];
  warmupBars: number;
  parameterSchema?: { type?: string; properties?: Record<string, { type?: string; default?: unknown; minimum?: number; maximum?: number; enum?: unknown[] }> };
  inputUnits?: Record<string, string>;
  outputUnit?: string;
  qualityRequirements?: string[];
  formula?: string;
  tags?: string[];
  status?: "draft" | "published" | "deprecated";
  testStatus?: "not_run" | "passed" | "failed";
}

export interface LiteralExpression {
  type: "literal";
  value: string | number | boolean | null | unknown[];
}
export interface FeatureExpression {
  type: "feature";
  key: string;
}
export interface NodeExpression {
  type: "node";
  node_id: string;
  version: number;
  params: Record<string, unknown>;
}
export interface OperatorExpression {
  type: "operator";
  op: ExpressionOperator;
  args: StrategyExpression[];
}
export type StrategyExpression =
  | LiteralExpression
  | FeatureExpression
  | NodeExpression
  | OperatorExpression;

export interface StrategyVersionRef {
  strategyId: string;
  version: number;
  digest: string;
}
export interface StrategySuiteDraft {
  suiteId: string;
  name: string;
  selection: StrategyVersionRef | null;
  buy: StrategyVersionRef | null;
  sell: StrategyVersionRef | null;
  risk: StrategyVersionRef | null;
}
