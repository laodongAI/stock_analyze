<script setup lang="ts">
import { computed } from "vue";
import type { CombinationPoolItem } from "@/api/strategySelection";

const props = defineProps<{
  items: CombinationPoolItem[];
  formatScoreParts: (parts?: Record<string, number>) => string;
}>();
const selectedRows = computed(() => props.items.filter(item => item.selected));
const excludedRows = computed(() => props.items.filter(item => !item.selected));
</script>

<template>
  <el-tabs v-if="items.length" class="selection-result-tabs">
    <el-tab-pane :label="`入选名单（${selectedRows.length}）`" name="selected">
      <el-table :data="selectedRows" size="small" max-height="300">
        <el-table-column prop="rank" label="排名" width="65" />
        <el-table-column prop="code" label="债券代码" width="100" />
        <el-table-column prop="name" label="名称" min-width="120" />
        <el-table-column prop="score" label="综合评分" width="95" />
        <el-table-column label="因子评分" min-width="240">
          <template #default="{ row }">{{ formatScoreParts(row.score_parts) }}</template>
        </el-table-column>
        <el-table-column label="入选依据/提示" min-width="240">
          <template #default="{ row }">{{ row.reasons?.join("；") || "通过当前硬过滤，按综合评分排序入选" }}</template>
        </el-table-column>
      </el-table>
    </el-tab-pane>
    <el-tab-pane :label="`排除名单（${excludedRows.length}）`" name="excluded">
      <el-table :data="excludedRows" size="small" max-height="340">
        <el-table-column prop="rank" label="候选序号" width="85" />
        <el-table-column prop="code" label="债券代码" width="100" />
        <el-table-column prop="name" label="名称" min-width="120" />
        <el-table-column prop="score" label="参考评分" width="95" />
        <el-table-column label="排除原因" min-width="300">
          <template #default="{ row }">
            <el-tag v-for="reason in (row.reasons?.length ? row.reasons : ['未进入综合评分前10名'])" :key="reason" type="warning" size="small" class="reason-tag">{{ reason }}</el-tag>
          </template>
        </el-table-column>
      </el-table>
    </el-tab-pane>
    <el-tab-pane :label="`全部候选（${items.length}）`" name="all">
      <el-table :data="items" size="small" max-height="340">
        <el-table-column label="结果" width="85">
          <template #default="{ row }"><el-tag :type="row.selected ? 'success' : 'warning'">{{ row.selected ? "入选" : "排除" }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="code" label="债券代码" width="100" />
        <el-table-column prop="name" label="名称" min-width="120" />
        <el-table-column prop="score" label="评分" width="90" />
        <el-table-column label="判定原因" min-width="300">
          <template #default="{ row }">{{ row.reasons?.join("；") || (row.selected ? "通过过滤并进入前10名" : "未进入前10名") }}</template>
        </el-table-column>
      </el-table>
    </el-tab-pane>
  </el-tabs>
  <el-empty v-else description="暂无选债候选结果" :image-size="65" />
</template>

<style scoped>
.selection-result-tabs { margin-top: 12px; }
.reason-tag { margin: 2px 4px 2px 0; }
</style>
