<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { StrategyExpression, StrategyNodeSummary } from "@/modules/strategy-v2/types";

interface ConditionRow {
  id: number;
  nodeId: string;
  version: number;
  threshold: number;
  negate: boolean;
}

const props = defineProps<{ nodes: StrategyNodeSummary[] }>();
const emit = defineEmits<{ "update:expression": [value: StrategyExpression] }>();

let nextId = 3;
const rootOperator = ref<"AND" | "OR">("AND");
const rows = ref<ConditionRow[]>([
  { id: 1, nodeId: "indicator.macd_hist.gt", version: 1, threshold: 0, negate: false },
  { id: 2, nodeId: "indicator.kdj_j.lt", version: 1, threshold: 20, negate: false },
]);

const availableNodes = computed(() => props.nodes.filter((node) => node.outputType === "boolean"));
const expression = computed<StrategyExpression>(() => {
  const args: StrategyExpression[] = rows.value.map((row) => {
    const node: StrategyExpression = {
      type: "node",
      node_id: row.nodeId,
      version: row.version,
      params: { threshold: row.threshold },
    };
    return row.negate ? { type: "operator", op: "NOT", args: [node] } : node;
  });
  return { type: "operator", op: rootOperator.value, args };
});

watch(expression, (value) => emit("update:expression", value), { immediate: true, deep: true });

function addCondition(): void {
  const first = availableNodes.value[0];
  if (!first) return;
  rows.value.push({
    id: nextId++,
    nodeId: first.nodeId,
    version: first.version,
    threshold: 0,
    negate: false,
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
  row.threshold = selected.category === "momentum" && selected.nodeId.includes("kdj") ? 20 : 0;
}
</script>

<template>
  <section class="expression-builder">
    <div class="builder-head">
      <div>
        <h3>条件表达式</h3>
        <p>组合已注册的策略节点。节点版本固定，缺失行情会返回 UNKNOWN。</p>
      </div>
      <el-radio-group v-model="rootOperator" size="small">
        <el-radio-button value="AND">全部满足 AND</el-radio-button>
        <el-radio-button value="OR">任一满足 OR</el-radio-button>
      </el-radio-group>
    </div>

    <div class="condition-list">
      <article v-for="(row, index) in rows" :key="row.id" class="condition-row">
        <span class="condition-index">{{ index + 1 }}</span>
        <el-select
          :model-value="row.nodeId"
          filterable
          placeholder="选择策略节点"
          class="node-select"
          @change="(value: string) => onNodeChange(row, value)"
        >
          <el-option
            v-for="node in availableNodes"
            :key="node.nodeId + '@' + node.version"
            :label="node.title + ' · ' + node.nodeId"
            :value="node.nodeId"
          />
        </el-select>
        <el-input-number v-model="row.threshold" :step="0.1" controls-position="right" />
        <el-checkbox v-model="row.negate">NOT</el-checkbox>
        <el-button
          text
          type="danger"
          :disabled="rows.length <= 2"
          aria-label="删除条件"
          @click="removeCondition(row.id)"
        >删除</el-button>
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
.condition-row { display: flex; align-items: center; gap: 10px; padding: 10px; border: 1px solid var(--el-border-color); border-radius: 8px; }
.condition-index { display: inline-grid; width: 22px; height: 22px; flex: 0 0 22px; place-items: center; border-radius: 50%; background: var(--el-fill-color); font-size: 11px; }
.node-select { min-width: 220px; flex: 1; }
.ast-preview { border-top: 1px solid var(--el-border-color); padding-top: 12px; color: var(--el-text-color-secondary); font-size: 12px; }
.ast-preview pre { max-height: 240px; overflow: auto; padding: 12px; border-radius: 6px; background: var(--el-fill-color-light); color: var(--el-text-color-primary); }
@media (max-width: 720px) {
  .builder-head, .condition-row { align-items: stretch; flex-direction: column; }
  .node-select { min-width: 0; }
}
</style>
