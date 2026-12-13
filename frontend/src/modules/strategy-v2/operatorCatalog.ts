import type { ExpressionOperator } from "./types";

export interface OperatorMeta {
  value: ExpressionOperator;
  label: string;
  minArgs: number;
  maxArgs: number;
  group: "logic" | "compare" | "set";
}

export const OPERATOR_CATALOG: readonly OperatorMeta[] = [
  { value: "AND", label: "并且 AND", minArgs: 2, maxArgs: 16, group: "logic" },
  { value: "OR", label: "或者 OR", minArgs: 2, maxArgs: 16, group: "logic" },
  { value: "NOT", label: "取反 NOT", minArgs: 1, maxArgs: 1, group: "logic" },
  { value: "IN", label: "属于 IN", minArgs: 2, maxArgs: 2, group: "set" },
  { value: "NOT_IN", label: "不属于 NOT IN", minArgs: 2, maxArgs: 2, group: "set" },
  { value: "EQ", label: "等于", minArgs: 2, maxArgs: 2, group: "compare" },
  { value: "NE", label: "不等于", minArgs: 2, maxArgs: 2, group: "compare" },
  { value: "GT", label: "大于", minArgs: 2, maxArgs: 2, group: "compare" },
  { value: "GTE", label: "大于等于", minArgs: 2, maxArgs: 2, group: "compare" },
  { value: "LT", label: "小于", minArgs: 2, maxArgs: 2, group: "compare" },
  { value: "LTE", label: "小于等于", minArgs: 2, maxArgs: 2, group: "compare" },
  { value: "BETWEEN", label: "区间 BETWEEN", minArgs: 3, maxArgs: 3, group: "compare" },
] as const;
