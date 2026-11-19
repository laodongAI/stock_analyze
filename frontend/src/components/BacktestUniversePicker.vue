<script setup lang="ts">
/** 回测标的选择器：从完整转债档案检索，包含当前在市与历史退市标的。 */
import { computed, onMounted, ref } from "vue";
import { apiGet } from "@/api/http";

interface BondProfileOption {
  code: string;
  name: string;
  status: "active" | "delisted" | string;
  listing_date?: string | null;
  delist_date?: string | null;
  expire_date?: string | null;
  rating?: string | null;
  stock_name?: string | null;
}

const props = defineProps<{ modelValue: string[] }>();
const emit = defineEmits<{ (event: "update:modelValue", value: string[]): void }>();
const selected = computed({
  get: () => props.modelValue,
  set: (value: string[]) => emit("update:modelValue", value),
});
const status = ref("active");
const options = ref<BondProfileOption[]>([]);
const loading = ref(false);
const keyword = ref("");
let requestId = 0;

async function search(query = keyword.value) {
  keyword.value = query;
  const currentRequest = ++requestId;
  loading.value = true;
  try {
    const params = new URLSearchParams({
      q: query.trim(),
      status: status.value,
      page: "1",
      page_size: "100",
    });
    const result = await apiGet<{ rows: BondProfileOption[] }>(
      "/api/backtest/universe?" + params.toString(),
    );
    if (currentRequest !== requestId) return;
    const byCode = new Map<string, BondProfileOption>();
    for (const row of options.value) {
      if (selected.value.includes(row.code)) byCode.set(row.code, row);
    }
    for (const row of result.rows || []) byCode.set(row.code, row);
    options.value = [...byCode.values()];
  } catch {
    // 请求失败时保留已加载选项和当前选择，避免清空用户输入。
  } finally {
    if (currentRequest === requestId) loading.value = false;
  }
}

function changeStatus(value: string) {
  status.value = value;
  void search(keyword.value);
}
async function selectAllCurrentPool() {
  loading.value = true;
  try {
    const result = await apiGet<{ codes: string[]; total: number; rows: BondProfileOption[] }>(
      "/api/backtest/universe/codes?status=" + encodeURIComponent(status.value),
    );
    const byCode = new Map(options.value.map(row => [row.code, row]));
    for (const row of result.rows || []) byCode.set(row.code, row);
    options.value = [...byCode.values()];
    selected.value = [...new Set([...selected.value, ...(result.codes || [])])];
  } catch {
    // 保留已有选择，避免网络失败时清空。
  } finally {
    loading.value = false;
  }
}

onMounted(() => { void search(""); });
</script>

<template>
  <div class="backtest-universe-picker">
    <el-select
      v-model="selected"
      multiple
      filterable
      remote
      reserve-keyword
      clearable
      collapse-tags
      :max-collapse-tags="3"
      :remote-method="search"
      :loading="loading"
      placeholder="搜索转债名称、代码或正股名称，支持多选"
      style="width: 100%"
    >
      <el-option
        v-for="bond in options"
        :key="bond.code"
        :value="bond.code"
        :label="bond.name + ' · ' + bond.code"
      >
        <div class="bond-option">
          <span>{{ bond.name }}</span>
          <span class="bond-code">{{ bond.code }}</span>
          <el-tag size="small" :type="bond.status === 'active' ? 'success' : 'info'">
            {{ bond.status === "active" ? "在市" : "已退市" }}
          </el-tag>
          <span v-if="bond.stock_name" class="bond-stock">{{ bond.stock_name }}</span>
        </div>
      </el-option>
    </el-select>
    <div class="picker-footer">
      <el-radio-group :model-value="status" size="small" @update:model-value="changeStatus">
        <el-radio-button value="active">在市</el-radio-button>
        <el-radio-button value="delisted">已退市</el-radio-button>
        <el-radio-button value="all">全部档案</el-radio-button>
      </el-radio-group>
      <div style="display:flex; align-items:center; gap:8px">
        <el-button size="small" text :loading="loading" @click="selectAllCurrentPool">全选当前档案池</el-button>
        <span>已选 {{ selected.length }} 只</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.backtest-universe-picker { width: 100%; min-width: 280px; }
.picker-footer { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 6px; color: var(--el-text-color-secondary); font-size: 12px; }
.bond-option { display: flex; align-items: center; gap: 8px; width: 100%; }
.bond-code { color: var(--el-text-color-secondary); font-variant-numeric: tabular-nums; }
.bond-stock { margin-left: auto; color: var(--el-text-color-secondary); font-size: 12px; }
</style>
