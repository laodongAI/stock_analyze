<script setup lang="ts">
import type { StrategyCategory } from "@/api/strategyCatalog";
defineProps<{
  category: StrategyCategory;
  keyword: string;
  counts: Record<string, number>;
  total: number;
}>();
const emit = defineEmits<{
  "update:category": [value: StrategyCategory];
  "update:keyword": [value: string];
  refresh: [];
}>();
</script>

<template>
  <div class="filters">
    <el-radio-group :model-value="category" size="default"
      @update:model-value="emit('update:category', $event as StrategyCategory)">
      <el-radio-button value="all">全部 {{ counts.all ?? total }}</el-radio-button>
      <el-radio-button value="research">研究策略 {{ counts.research ?? 0 }}</el-radio-button>
      <el-radio-button value="fusion">融合策略 {{ counts.fusion ?? 0 }}</el-radio-button>
      <el-radio-button value="domain">领域策略 {{ counts.domain ?? 0 }}</el-radio-button>
    </el-radio-group>
    <el-input :model-value="keyword" clearable placeholder="搜索策略名称或 ID"
      class="keyword" @update:model-value="emit('update:keyword', String($event ?? ''))">
      <template #prefix>⌕</template>
    </el-input>
    <el-button @click="emit('refresh')">刷新</el-button>
  </div>
</template>

<style scoped>
.filters { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
.keyword { width:min(320px, 100%); margin-left:auto; }
@media(max-width:760px) { .keyword { width:100%; margin-left:0; } }
</style>
