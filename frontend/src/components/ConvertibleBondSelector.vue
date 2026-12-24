<script setup lang="ts">
/** Unified single/multiple convertible-bond selector. */
import { computed, onMounted, ref, watch } from "vue";
import { apiGet } from "@/api/http";
import BacktestUniversePicker from "@/components/BacktestUniversePicker.vue";

interface BondOption { code: string; name: string; status?: string; stock_name?: string | null; price?: number | null; }
const props = withDefaults(defineProps<{
  modelValue: string | string[];
  mode?: "single" | "multiple";
  status?: "active" | "delisted" | "all";
  placeholder?: string;
  disabled?: boolean;
  options?: BondOption[];
  showStatusFilter?: boolean;
  compact?: boolean;
}>(), { mode: "single", status: "active", placeholder: "搜索可转债名称或代码", disabled: false, options: () => [], showStatusFilter: true });
const emit = defineEmits<{
  (event: "update:modelValue", value: any): void;
  (event: "pool-change", value: string | null): void;
  (event: "select", value: BondOption | null): void;
}>();
const rows = ref<BondOption[]>([...props.options]);
const loading = ref(false);
const status = ref<"active" | "delisted" | "all">(props.status);
const keyword = ref("");
let requestId = 0;
const singleValue = computed({
  get: () => typeof props.modelValue === "string" ? props.modelValue : "",
  set: (value: string) => emit("update:modelValue", value),
});
const multipleValue = computed(() => Array.isArray(props.modelValue) ? props.modelValue : []);
async function search(query = keyword.value): Promise<void> {
  keyword.value = query;
  const current = ++requestId;
  loading.value = true;
  try {
    const params = new URLSearchParams({ q: query.trim(), status: status.value, page: "1", page_size: "100" });
    let result = await apiGet<{ rows: BondOption[] }>("/api/backtest/universe?" + params.toString());
    if (current !== requestId) return;
    // A direct chart link may identify an archived bond outside the active search scope.
    if (props.compact && status.value !== "all" && query === singleValue.value && /^\d{6}$/.test(query)
      && !result.rows.some(row => row.code === query)) {
      params.set("status", "all");
      const archive = await apiGet<{ rows: BondOption[] }>("/api/backtest/universe?" + params.toString());
      result = { rows: [...result.rows, ...archive.rows.filter(row => row.code === query)] };
    }
    if (current !== requestId) return;
    const byCode = new Map<string, BondOption>();
    for (const row of rows.value) if (row.code === singleValue.value) byCode.set(row.code, row);
    for (const row of result.rows || []) byCode.set(row.code, row);
    rows.value = [...byCode.values()];
  } catch {
    // Preserve existing options and selection during transient API failures.
  } finally {
    if (current === requestId) loading.value = false;
  }
}
function changeStatus(value: string): void {
  if (value !== "active" && value !== "delisted" && value !== "all") return;
  status.value = value;
  void search(keyword.value);
}
watch(() => props.options, value => {
  const byCode = new Map(rows.value.map(row => [row.code, row]));
  for (const row of value || []) byCode.set(row.code, row);
  rows.value = [...byCode.values()];
}, { deep: true });
function onSelect(code: string): void { emit("select", rows.value.find(row => row.code === code) || null); }
watch(() => props.modelValue, value => {
  if (props.mode === "single" && typeof value === "string" && value && !rows.value.some(row => row.code === value)) void search(value);
});
onMounted(() => { if (props.mode === "single") void search(singleValue.value); });
</script>

<template>
  <div class="convertible-bond-selector">
    <div v-if="mode === 'multiple'" class="multiple-selector">
      <el-alert type="warning" :closable="false" show-icon
        title="本次多选成员（包括动态池当前预览）会冻结为固定标的池；不会在回测的每个历史交易日自动重算。历史动态选债必须有逐日 PIT 快照，缺失时应阻断。" />
      <BacktestUniversePicker
        :model-value="multipleValue"
        :initial-options="options"
        @update:model-value="emit('update:modelValue', $event)"
        @pool-change="emit('pool-change', $event)"
      />
    </div>
    <template v-else>
      <el-select v-model="singleValue" filterable remote :clearable="!compact" reserve-keyword :disabled="disabled"
        :size="compact ? 'small' : undefined" :aria-label="placeholder"
        @visible-change="(open: boolean) => { if (open && compact) search('') }"
        :remote-method="search" :loading="loading" :placeholder="placeholder" style="width:100%" @change="onSelect">
        <template v-if="compact && showStatusFilter" #header>
          <div class="search-scope">
            <span>搜索范围</span>
            <el-radio-group :model-value="status" size="small" aria-label="转债搜索范围" @update:model-value="changeStatus">
              <el-radio-button value="active">在市</el-radio-button>
              <el-radio-button value="delisted">已退市</el-radio-button>
              <el-radio-button value="all">全部</el-radio-button>
            </el-radio-group>
          </div>
        </template>
        <el-option v-for="bond in rows" :key="bond.code" :value="bond.code" :label="bond.name + ' · ' + bond.code">
          <div class="bond-option">
            <span>{{ bond.name }}</span><span class="bond-code">{{ bond.code }}</span>
            <el-tag v-if="bond.status" size="small" :type="bond.status === 'active' ? 'success' : 'info'">
              {{ bond.status === "active" ? "在市" : "已退市" }}
            </el-tag>
            <span v-if="bond.stock_name" class="bond-stock">{{ bond.stock_name }}</span>
          </div>
        </el-option>
      </el-select>
      <div v-if="!compact" class="selector-footer">
        <el-radio-group v-if="showStatusFilter" :model-value="status" size="small" @update:model-value="changeStatus">
          <el-radio-button value="active">在市</el-radio-button>
          <el-radio-button value="delisted">已退市</el-radio-button>
          <el-radio-button value="all">全部档案</el-radio-button>
        </el-radio-group>
        <span v-else>仅显示在市可转债 · 已选 {{ singleValue ? 1 : 0 }} 只</span>
        <span v-if="showStatusFilter">已选 {{ singleValue ? 1 : 0 }} 只</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.convertible-bond-selector { width:100%; min-width:0; }
.multiple-selector { display:flex; flex-direction:column; gap:8px; min-width:0; }
.selector-footer { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-top:6px; color:var(--el-text-color-secondary); font-size:12px; }
.search-scope { display:flex; flex-wrap:wrap; align-items:center; gap:6px 10px; font-size:12px; color:var(--el-text-color-secondary); }
.bond-option { display:flex; align-items:center; gap:8px; width:100%; }
.bond-code { color:var(--el-text-color-secondary); font-variant-numeric:tabular-nums; }
.bond-stock { margin-left:auto; color:var(--el-text-color-secondary); font-size:12px; }
</style>
