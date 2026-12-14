<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";

type Stage = "configure" | "validate" | "execute" | "review";
const props = defineProps<{ active: Stage }>();
const route = useRoute();

const stages: Array<{ id: Stage; label: string; path: string; hint: string }> = [
  { id: "configure", label: "组合配置", path: "/strategy-combinations", hint: "固定四类策略版本" },
  { id: "validate", label: "回测验证", path: "/backtest", hint: "历史数据与风险验证" },
  { id: "execute", label: "模拟执行", path: "/paper-live", hint: "运行、委托与持仓" },
  { id: "review", label: "交易复盘", path: "/strategy-v2?tab=reviews", hint: "FIFO、MFE/MAE 与决策证据" },
];
const activeIndex = computed(() => stages.findIndex(stage => stage.id === props.active));
function stateOf(index: number): "done" | "active" | "upcoming" {
  if (index < activeIndex.value) return "done";
  if (index === activeIndex.value) return "active";
  return "upcoming";
}
</script>

<template>
  <nav class="workflow-stage-nav" aria-label="策略工作流程">
    <router-link
      v-for="(stage, index) in stages"
      :key="stage.id"
      :to="stage.path"
      class="workflow-stage"
      :class="[`is-${stateOf(index)}`, { 'is-route-active': route.path === stage.path }]"
      :aria-current="active === stage.id ? 'step' : undefined"
    >
      <span class="stage-index">{{ index + 1 }}</span>
      <span class="stage-copy">
        <b>{{ stage.label }}</b>
        <small>{{ stage.hint }}</small>
      </span>
      <span v-if="index < stages.length - 1" class="stage-connector" aria-hidden="true"></span>
    </router-link>
  </nav>
</template>

<style scoped>
.workflow-stage-nav {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  margin: 2px 0 12px;
}
.workflow-stage {
  position: relative;
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
  padding: 10px 12px;
  color: var(--el-text-color-secondary);
  text-decoration: none;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  background: var(--el-bg-color);
  transition: border-color .15s ease, background .15s ease;
}
.workflow-stage:hover { border-color: var(--el-color-primary-light-5); }
.workflow-stage.is-active {
  color: var(--el-color-primary);
  border-color: var(--el-color-primary);
  background: var(--el-color-primary-light-9);
}
.workflow-stage.is-done .stage-index {
  color: var(--el-color-success);
  border-color: var(--el-color-success-light-5);
}
.stage-index {
  display: grid;
  place-items: center;
  width: 25px;
  height: 25px;
  flex: 0 0 25px;
  border: 1px solid var(--el-border-color);
  border-radius: 50%;
  font-size: 12px;
  font-weight: 700;
}
.stage-copy { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.stage-copy b { font-size: 12px; font-weight: 650; }
.stage-copy small { overflow: hidden; color: var(--el-text-color-secondary); font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.stage-connector { display: none; }
@media (max-width: 760px) {
  .workflow-stage-nav { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 420px) {
  .workflow-stage-nav { grid-template-columns: 1fr; }
}
</style>
