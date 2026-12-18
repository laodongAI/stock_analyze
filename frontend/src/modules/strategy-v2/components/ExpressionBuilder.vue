<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { StrategyExpression, StrategyNodeSummary, ExpressionOperator } from "@/modules/strategy-v2/types";
import type { StrategyFeatureSummary } from "@/modules/strategy-v2/api";

type ConditionKind = "node" | "element" | "compare" | "in" | "between";
interface ParamRule {
  type?: string;
  default?: unknown;
  minimum?: number;
  maximum?: number;
  enum?: unknown[];
}
interface ConditionRow {
  id: number;
  kind: ConditionKind;
  nodeId: string;
  version: number;
  elementId: string;
  elementVersion: number;
  params: Record<string, unknown>;
  featureKey: string;
  operator: ExpressionOperator;
  value: string;
  upperValue: string;
  negate: boolean;
}

const props = defineProps<{ nodes: StrategyNodeSummary[]; features: StrategyFeatureSummary[]; elements?: Array<{element_id:string;name:string;status:string;latest_version:number}>; initialExpression?: StrategyExpression | null }>();
const emit = defineEmits<{ "update:expression": [value: StrategyExpression] }>();
let nextId = 3;
const rootOperator = ref<"AND" | "OR">("AND");
const rows = ref<ConditionRow[]>([
  { id: 1, kind: "node", nodeId: "indicator.macd_hist.gt", version: 1, elementId: "", elementVersion: 0,
    params: { threshold: 0 }, featureKey: "macd_hist", operator: "GT",
    value: "0", upperValue: "0", negate: false },
  { id: 2, kind: "node", nodeId: "indicator.kdj_j.lt", version: 1, elementId: "", elementVersion: 0,
    params: { threshold: 20 }, featureKey: "kdj_j", operator: "LT",
    value: "20", upperValue: "20", negate: false },
]);

const availableElements = computed(() => (props.elements ?? []).filter((element) => element.status === "active"));
const comparableFeatures = computed(() => props.features.filter((feature) =>
  ["boolean", "number", "integer", "string"].includes(feature.valueType),
));
const availableNodes = computed(() => props.nodes.filter(
  (node) => node.outputType === "boolean" && node.status === "published",
));
function hydrateExpression(value: StrategyExpression): void {
  let root: StrategyExpression = value;
  if (root.type === "operator" && (root.op === "AND" || root.op === "OR")) rootOperator.value = root.op;
  else root = { type: "operator", op: "AND", args: [root] };
  const args = root.type === "operator" ? root.args : [root];
  const hydrated: ConditionRow[] = args.map((item, index) => {
    let current = item; let negate = false;
    if (current.type === "operator" && current.op === "NOT" && current.args.length === 1) { negate = true; current = current.args[0]; }
    const base: ConditionRow = { id: index + 1, kind: "compare", nodeId: "", version: 1, elementId: "", elementVersion: 0, params: {}, featureKey: props.features[0]?.key ?? "macd_hist", operator: "GT", value: "0", upperValue: "20", negate };
    if (current.type === "node") return { ...base, kind: "node", nodeId: current.node_id, version: current.version, params: { ...current.params } };
    if ((current as any).type === "element") return { ...base, kind: "element", elementId: (current as any).element_id, elementVersion: (current as any).version };
    if (current.type === "operator" && current.args[0]?.type === "feature") {
      const key = current.args[0].key;
      if ((current.op === "IN" || current.op === "NOT_IN") && current.args[1]?.type === "literal") return { ...base, kind: "in", featureKey: key, operator: current.op, value: Array.isArray(current.args[1].value) ? current.args[1].value.join(",") : String(current.args[1].value ?? "") };
      if (current.op === "BETWEEN" && current.args.length === 3 && current.args[1]?.type === "literal" && current.args[2]?.type === "literal") return { ...base, kind: "between", featureKey: key, operator: "BETWEEN", value: String(current.args[1].value ?? ""), upperValue: String(current.args[2].value ?? "") };
      if (current.args[1]?.type === "literal") return { ...base, kind: "compare", featureKey: key, operator: current.op, value: String(current.args[1].value ?? "") };
    }
    return base;
  });
  rows.value = hydrated.length ? hydrated : rows.value;
  nextId = rows.value.length + 1;
}
watch(() => props.initialExpression, (value) => { if (value) hydrateExpression(value); }, { immediate: true, deep: true });

const expression = computed<StrategyExpression>(() => {
  const args: StrategyExpression[] = rows.value.map((row) => {
    let result: StrategyExpression;
    if (row.kind === "node") {
      result = { type: "node", node_id: row.nodeId, version: row.version, params: { ...row.params } };
    } else if (row.kind === "element") {
      result = { type: "element", element_id: row.elementId, version: row.elementVersion } as unknown as StrategyExpression;
    } else {
      const feature: StrategyExpression = { type: "feature", key: row.featureKey };
      if (row.kind === "in") {
        result = { type: "operator", op: row.operator, args: [feature, {
          type: "literal", value: parseList(row.value, row.featureKey),
        }] };
      } else if (row.kind === "between") {
        result = { type: "operator", op: "BETWEEN", args: [
          feature, { type: "literal", value: parseValue(row.value, row.featureKey) },
          { type: "literal", value: parseValue(row.upperValue, row.featureKey) },
        ] };
      } else {
        result = { type: "operator", op: row.operator, args: [
          feature, { type: "literal", value: parseValue(row.value, row.featureKey) },
        ] };
      }
    }
    return row.negate ? { type: "operator", op: "NOT", args: [result] } : result;
  });
  return { type: "operator", op: rootOperator.value, args };
});

watch(expression, (value) => emit("update:expression", value), { immediate: true, deep: true });

function parseValue(raw: string, featureKey: string): string | number | boolean {
  const feature = props.features.find((item) => item.key === featureKey);
  if (feature?.valueType === "number" || feature?.valueType === "integer") {
    const parsed = Number(raw);
    return Number.isFinite(parsed) ? parsed : raw;
  }
  if (feature?.valueType === "boolean") return raw.toLowerCase() === "true";
  return raw;
}
function parseList(raw: string, featureKey: string): unknown[] {
  return raw.split(",").map((item) => parseValue(item.trim(), featureKey));
}
function parameterEntries(row: ConditionRow): Array<{ key: string; rule: ParamRule }> {
  const node = availableNodes.value.find((item) => item.nodeId === row.nodeId && item.version === row.version);
  return Object.entries(node?.parameterSchema?.properties ?? {}).map(([key, rule]) => ({
    key, rule: rule as ParamRule,
  }));
}
function defaultParams(node: StrategyNodeSummary): Record<string, unknown> {
  return Object.fromEntries(Object.entries(node.parameterSchema?.properties ?? {}).map(([key, rule]) => [
    key, rule.default ?? (rule.type === "boolean" ? false : rule.type === "string" ? "" : 0),
  ]));
}
function comparisonOptions(row: ConditionRow): ExpressionOperator[] {
  const feature = props.features.find((item) => item.key === row.featureKey);
  if (row.kind === "in") return ["IN", "NOT_IN"];
  if (feature?.valueType === "number" || feature?.valueType === "integer") {
    return ["EQ", "NE", "GT", "GTE", "LT", "LTE"];
  }
  return ["EQ", "NE"];
}
function addCondition(): void {
  const first = availableNodes.value[0];
  rows.value.push({
    id: nextId++, kind: first ? "node" : "compare",
    nodeId: first?.nodeId ?? "", version: first?.version ?? 1, elementId: "", elementVersion: 0,
    params: first ? defaultParams(first) : {},
    featureKey: comparableFeatures.value[0]?.key ?? "macd_hist", operator: "GT",
    value: "0", upperValue: "20", negate: false,
  });
}
function removeCondition(id: number): void {
  if (rows.value.length > 2) rows.value = rows.value.filter((row) => row.id !== id);
}
function setParam(row: ConditionRow, key: string, value: unknown): void {
  row.params[key] = value;
}
function onKindChange(row: ConditionRow): void {
  if (row.kind === "element" && !availableElements.value.some((item) => item.element_id === row.elementId)) {
    const first = availableElements.value[0]; if (first) { row.elementId = first.element_id; row.elementVersion = first.latest_version; }
  }
  if (row.kind === "node" && !availableNodes.value.some((n) => n.nodeId === row.nodeId)) {
    const first = availableNodes.value[0];
    if (first) { row.nodeId = first.nodeId; row.version = first.version; row.params = defaultParams(first); }
  }
  if (row.kind === "in") row.operator = "IN";
  else if (row.kind === "between") row.operator = "BETWEEN";
  else if (row.kind === "compare") row.operator = "GT";
}
function onNodeChange(row: ConditionRow, nodeId: string): void {
  const selected = availableNodes.value.find((node) => node.nodeId === nodeId);
  if (!selected) return;
  row.nodeId = selected.nodeId;
  row.version = selected.version;
  row.params = defaultParams(selected);
}
function onFeatureChange(row: ConditionRow, key: string): void {
  row.featureKey = key;
  row.operator = row.kind === "in" ? "IN" : row.kind === "between" ? "BETWEEN" :
    (props.features.find((item) => item.key === key)?.valueType === "number" ? "GT" : "EQ");
}
</script>

<template>
  <section class="expression-builder">
    <div class="builder-head">
      <div>
        <h3>条件表达式</h3>
        <p>支持节点、特征比较、IN/NOT IN、BETWEEN、NOT，以及 AND/OR 根组合。</p>
      </div>
      <el-radio-group v-model="rootOperator" size="small">
        <el-radio-button value="AND">全部满足 AND</el-radio-button>
        <el-radio-button value="OR">任一满足 OR</el-radio-button>
      </el-radio-group>
    </div>
    <div class="condition-list">
      <article v-for="(row, index) in rows" :key="row.id" class="condition-row">
        <div class="condition-head">
          <span class="condition-index">{{ index + 1 }}</span>
          <el-select v-model="row.kind" size="small" class="kind-select" @change="onKindChange(row)">
            <el-option label="策略节点" value="node" />
            <el-option label="自定义基础元素" value="element" />
            <el-option label="特征比较" value="compare" />
            <el-option label="集合 IN" value="in" />
            <el-option label="区间 BETWEEN" value="between" />
          </el-select>
          <el-select v-if="row.kind === 'element'" v-model="row.elementId" filterable class="node-select" placeholder="选择自定义基础元素" @change="(id:string)=>{const item=availableElements.find(x=>x.element_id===id);row.elementVersion=item?.latest_version??0}">
            <el-option v-for="item in availableElements" :key="item.element_id" :label="item.name + ' · v' + item.latest_version" :value="item.element_id" />
          </el-select>
          <el-select v-else-if="row.kind === 'node'" :model-value="row.nodeId" filterable
            placeholder="选择策略节点" class="node-select" @change="onNodeChange(row, $event)">
            <el-option v-for="node in availableNodes" :key="node.nodeId + '@' + node.version"
              :label="node.title + ' · ' + node.nodeId + '@' + node.version" :value="node.nodeId" />
          </el-select>
          <el-select v-else v-model="row.featureKey" filterable class="node-select"
            placeholder="选择行情特征" @change="onFeatureChange(row, $event)">
            <el-option v-for="feature in comparableFeatures" :key="feature.key"
              :label="feature.key + ' · ' + feature.valueType" :value="feature.key" />
          </el-select>
        </div>
        <div v-if="row.kind === 'node'" class="parameter-fields">
          <template v-for="param in parameterEntries(row)" :key="param.key">
            <label class="parameter-field">
              <span>{{ param.key }}</span>
              <el-select v-if="param.rule.enum?.length" :model-value="row.params[param.key]" size="small"
                @update:model-value="setParam(row, param.key, $event)">
                <el-option v-for="option in param.rule.enum" :key="String(option)"
                  :label="String(option)" :value="option" />
              </el-select>
              <el-input-number v-else-if="['number', 'integer'].includes(param.rule.type ?? '')"
                :model-value="Number(row.params[param.key] ?? 0)" size="small"
                :step="param.rule.type === 'integer' ? 1 : 0.1"
                :min="param.rule.minimum" :max="param.rule.maximum" controls-position="right"
                @update:model-value="setParam(row, param.key, $event)" />
              <el-switch v-else-if="param.rule.type === 'boolean'" :model-value="Boolean(row.params[param.key])"
                @update:model-value="setParam(row, param.key, $event)" />
              <el-input v-else :model-value="String(row.params[param.key] ?? '')" size="small"
                @update:model-value="setParam(row, param.key, $event)" />
            </label>
          </template>
        </div>
        <div v-else-if="row.kind !== 'element'" class="feature-condition">
          <el-select v-if="row.kind !== 'between'" v-model="row.operator" size="small" class="operator-select">
            <el-option v-for="operator in comparisonOptions(row)" :key="operator"
              :label="operator" :value="operator" />
          </el-select>
          <el-input v-model="row.value" size="small"
            :placeholder="row.kind === 'in' ? '逗号分隔，例如 AA,AAA' : '比较值/下限'" />
          <el-input v-if="row.kind === 'between'" v-model="row.upperValue" size="small" placeholder="上限" />
        </div>
        <div class="condition-actions">
          <el-checkbox v-model="row.negate">NOT</el-checkbox>
          <el-button text type="danger" :disabled="rows.length <= 2"
            aria-label="删除条件" @click="removeCondition(row.id)">删除</el-button>
        </div>
      </article>
    </div>
    <div class="builder-actions">
      <el-button plain type="primary" @click="addCondition">添加条件</el-button>
      <span class="condition-count">{{ rows.length }} 个条件 · {{ rootOperator }}</span>
    </div>
    <details class="ast-preview">
      <summary>查看 AST 结构（调试）</summary>
      <pre>{{ JSON.stringify(expression, null, 2) }}</pre>
    </details>
  </section>
</template>

<style scoped>
.expression-builder { display: flex; flex-direction: column; gap: 14px; }
.builder-head, .builder-actions { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.builder-head h3 { margin: 0 0 5px; font-size: 14px; }
.builder-head p, .condition-count { margin: 0; color: var(--el-text-color-secondary); font-size: 12px; }
.condition-list { display: flex; flex-direction: column; gap: 8px; }
.condition-row { display: grid; grid-template-columns: minmax(280px, 1fr) minmax(180px, 1fr) auto; align-items: center; gap: 12px; padding: 10px; border: 1px solid var(--el-border-color); border-radius: 8px; }
.condition-head { display: flex; align-items: center; gap: 8px; min-width: 0; }
.condition-index { display: inline-grid; width: 22px; height: 22px; flex: 0 0 22px; place-items: center; border-radius: 50%; background: var(--el-fill-color); font-size: 11px; }
.kind-select { width: 125px; }
.node-select { min-width: 0; flex: 1; }
.parameter-fields, .feature-condition { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.parameter-field { display: flex; align-items: center; gap: 6px; color: var(--el-text-color-secondary); font-size: 12px; }
.parameter-field :deep(.el-input-number) { width: 116px; }
.operator-select { width: 95px; }
.feature-condition :deep(.el-input) { max-width: 160px; }
.condition-actions { display: flex; align-items: center; gap: 8px; }
.ast-preview { border-top: 1px solid var(--el-border-color); padding-top: 12px; color: var(--el-text-color-secondary); font-size: 12px; }
.ast-preview pre { max-height: 240px; overflow: auto; padding: 12px; border-radius: 6px; background: var(--el-fill-color-light); color: var(--el-text-color-primary); }
@media (max-width: 900px) {
  .condition-row { grid-template-columns: 1fr; }
  .builder-head, .condition-head { align-items: stretch; flex-direction: column; }
  .node-select { min-width: 0; }
}
</style>
