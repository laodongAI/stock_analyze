<script setup lang="ts">
withDefaults(defineProps<{
  label: string;
  strategyId?: string;
  version?: number;
  help: string;
}>(), {
  strategyId: "",
});
</script>

<template>
  <article class="strategy-binding-card" :class="{ 'is-missing': !strategyId || !version }">
    <div class="binding-topline">
      <span class="binding-label">{{ label }}</span>
      <el-tag v-if="strategyId && version" size="small" type="success" effect="plain">已固定版本</el-tag>
      <el-tag v-else size="small" type="warning" effect="plain">待绑定</el-tag>
    </div>
    <b class="binding-id">{{ strategyId || "未绑定" }}</b>
    <span class="binding-version">{{ strategyId && version ? `v${version}` : "缺少固定版本" }}</span>
    <small>{{ help }}</small>
  </article>
</template>

<style scoped>
.strategy-binding-card {
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
  padding: 13px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  background: var(--el-bg-color);
}
.strategy-binding-card.is-missing {
  border-style: dashed;
  background: var(--el-fill-color-lighter);
}
.binding-topline { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.binding-label { color: var(--el-color-primary); font-size: 12px; font-weight: 650; }
.binding-id { overflow-wrap: anywhere; font-size: 13px; }
.binding-version, small { color: var(--el-text-color-secondary); font-size: 11px; }
small { line-height: 1.5; }
</style>
