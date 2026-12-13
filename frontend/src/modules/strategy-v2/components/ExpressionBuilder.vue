<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { StrategyExpression, StrategyNodeSummary } from "@/modules/strategy-v2/types";

interface ParamRule {
  type?: string;
  default?: unknown;
  minimum?: number;
  maximum?: number;
  enum?: unknown[];
}
interface ConditionRow {
  id: number;
  nodeId: string;
  version: number;
  params: Record<string, unknown>;
  negate: boolean;
}

const props = defineProps<{ nodes: StrategyNodeSummary[] }>();
const emit = defineEmits<{ "update:expression": [value: StrategyExpression] }>();

let nextId = 3;
const rootOperator = ref<"AND" | "OR">("AND");
const rows = ref<ConditionRow[]>([
  { id: 1, nodeId: "indicator.macd_hist.gt", version: 1, params: { threshold: 0 }, negate: false },
  { id: 2, nodeId: "indicator.kdj_j.lt", version: 1, params: { threshold: 20 }, negate: false },
]);

const availableNodes = computed(() => props.nodes.filter(
  (node) => node.outputType === "boolean" && node.status !== "deprecated",
));
const expression = computed<StrategyExpression>(() => {
  const args: StrategyExpression[] = rows.value.map((row) => {
    const node: StrategyExpression = {
      type: "node",
      node_id: row.nodeId,
      version: row.version,
      params: { ...row.params },
    };
    return row.negate ? { type: "operator", op: "NOT", args: [node] } : node;
  });
  return { type: "operator", op: rootOperator.value, args };
});

watch(expression, (value) => emit("update:expression", value), { immediate: true, deep: true });

function parameterEntries(row: ConditionRow): Array<{ key: string; rule: ParamRule }> {
  const node = availableNodes.value.find((item) => item.nodeId === row.nodeId && item.version === row.version);
  return Object.entries(node?.parameterSchema?.properties ?? {}).map(([key, rule]) => ({
    key, rule: rule as ParamRule,
  }));
}

function defaultParams(node: StrategyNodeSummary): Record<string, unknown> {
  const properties = node.parameterSchema?.properties ?? {};
  return Object.fromEntries(Object.entries(properties).map(([key, rule]) => [
    key,
    rule.default ?? (rule.type === "boolean" ? false : rule.type === "string" ? "" : 0),
  ]));
}

function setParam(row: ConditionRow, key: string, value: unknown): void {
  row.params[key] = value;
}

function addCondition(): void {
  const first = availableNodes.value[0];
  if (!first) return;
  rows.value.push({
    id: nextId++, nodeId: first.nodeId, version: first.version,
    params: defaultParams(first), negate: false,
  });
}

function removeCondition(id: number): void {
  if (rows.value.length <= 2) return;
  rows.value = rows.value.filter((row) => row.id !== id);
}

function onNodeChange(row: ConditionRow, nodeId: string): void {
  const selected = availableNodes.value.find((node) => node.nodeId === nodeId);
  if (!selected) return;
  row.nodeId = selected.nodeId;
  row.version = selected.version;
  row.params = defaultParams(selected);
}
</script>

<template>
  <section class="expression-builder">
    <div class="builder-head">
      <div>
        <h3>条件表达式</h3>
        <p>按节点版本和参数契约组装条件；未完成 Bar、数据过期或预热不足均返回 UNKNOWN。</p>
      </div>
      <el-radio-group v-model="rootOperator" size="small">
        <el-radio-button value="AND">全部满足 AND</el-radio-button>
        <el-radio-button value="OR">任一满足 OR</el-radio-button>
      </el-radio-group>
    </div>

    <div class="condition-list">
      <article v-for="(row, index) in rows" :key="row.id" class="condition-row">
        <div class="condition-title">
          <span class="condition-index">{{ index + 1 }}</span>
          <el-select
            :model-value="row.nodeId"
            filterable
            placeholder="选择策略节点"
            class="node-select"
            @change="onNodeChange(row, $event)"
          >
            <el-option
              v-for="node in availableNodes"
              :key="node.nodeId + '@' + node.version"
              :label="node.title + ' · ' + node.nodeId + '@' + node.version"
              :value="node.nodeId"
            />
          </el-select>
        </div>
        <div class="parameter-fields">
          <template v-for="param in parameterEntries(row)" :key="param.key">
            <label class="parameter-field">
              <span>{{ param.key }}</span>
              <el-select v-if="param.rule.enum?.length" :model-value="row.params[param.key]" size="small"
                @update:model-value="setParam(row, param.key, $event)">
                <el-option v-for="option in param.rule.enum" :key="String(option)"
                  :label="String(option)" :value="option" />
              </el-select>
              <el-input-number v-else-if="['number', 'integer'].includes(param.rule.type ?? '')"
                :model-value="Number(row.params[param.key] ?? 0)" size="small" :step="param.rule.type === 'integer' ? 1 : 0.1"
                :min="param.rule.minimum" :max="param.rule.maximum" controls-position="right"
                @update:model-value="setParam(row, param.key, $event)" />
              <el-switch v-else-if="param.rule.type === 'boolean'" :model-value="Boolean(row.params[param.key])"
                @update:model-value="setParam(row, param.key, $event)" />
              <el-input v-else :model-value="String(row.params[param.key] ?? '')" size="small"
                @update:model-value="setParam(row, param.key, $event)" />
            </label>
          </template>
        </div>
        <div class="condition-actions">
          <el-checkbox v-model="row.negate">NOT</el-checkbox>
          <el-button text type="danger" :disabled="rows.length <= 2"
            aria-label="删除条件" @click="removeCondition(row.id)">删除</el-button>
        </div>
      </article>
    </div>

    <div class="builder-actions">
      <el-button plain type="primary" :disabled="availableNodes.length === 0" @click="addCondition">
        添加条件
      </el-button>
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
.condition-row { display: grid; grid-template-columns: minmax(220px, 1fr) minmax(180px, 1fr) auto; align-items: center; gap: 12px; padding: 10px; border: 1px solid var(--el-border-color); border-radius: 8px; }
.condition-title { display: flex; align-items: center; gap: 10px; min-width: 0; }
.condition-index { display: inline-grid; width: 22px; height: 22px; flex: 0 0 22px; place-items: center; border-radius: 50%; background: var(--el-fill-color); font-size: 11px; }
.node-select { min-width: 0; flex: 1; }
.parameter-fields { display: flex; flex-wrap: wrap; gap: 8px; }
.parameter-field { display: flex; align-items: center; gap: 6px; color: var(--el-text-color-secondary); font-size: 12px; }
.parameter-field :deep(.el-input-number) { width: 116px; }
.condition-actions { display: flex; align-items: center; gap: 8px; }
.ast-preview { border-top: 1px solid var(--el-border-color); padding-top: 12px; color: var(--el-text-color-secondary); font-size: 12px; }
.ast-preview pre { max-height: 240px; overflow: auto; padding: 12px; border-radius: 6px; background: var(--el-fill-color-light); color: var(--el-text-color-primary); }
@media (max-width: 900px) {
  .condition-row { grid-template-columns: 1fr; }
  .builder-head, .condition-title { align-items: stretch; flex-direction: column; }
  .node-select { min-width: 0; }
}
</style>
