<script setup lang="ts">
/** 回测标的选择器：从完整转债档案检索，包含当前在市与历史退市标的。 */
import { computed, onMounted, reactive, ref, watch } from "vue";
import { apiGet, apiPost } from "@/api/http";
import { ElMessage } from "element-plus";

interface BondProfileOption {
  code: string;
  name: string;
  status?: "active" | "delisted" | string;
  listing_date?: string | null;
  delist_date?: string | null;
  expire_date?: string | null;
  rating?: string | null;
  stock_name?: string | null;
}

const props = defineProps<{ modelValue: string[]; initialOptions?: BondProfileOption[] }>();
const emit = defineEmits<{
  (event: "update:modelValue", value: string[]): void;
  (event: "pool-change", value: string | null): void;
}>();
const selected = computed({
  get: () => props.modelValue,
  set: (value: string[]) => {
    emit("update:modelValue", value);
    emit("pool-change", null);
  },
});
const status = ref("active");
const options = ref<BondProfileOption[]>([...(props.initialOptions || [])]);
watch(() => props.initialOptions, rows => {
  const byCode = new Map(options.value.map(row => [row.code, row]));
  for (const row of rows || []) byCode.set(row.code, row);
  options.value = [...byCode.values()];
}, { deep: true });
watch(() => props.modelValue, async codes => {
  const missing = (codes || []).filter(code => !options.value.some(row => row.code === code));
  if (!missing.length) return;
  try {
    const catalog = await apiGet<{ rows: BondProfileOption[] }>("/api/backtest/universe/codes?status=all");
    const byCode = new Map(options.value.map(row => [row.code, row]));
    for (const row of catalog.rows || []) if (missing.includes(row.code)) byCode.set(row.code, row);
    options.value = [...byCode.values()];
  } catch {
    // Keep selected codes visible by value if the profile catalog is temporarily unavailable.
  }
}, { immediate: true });
const loading = ref(false);
const keyword = ref("");
interface SavedUniversePool { id: string; name: string; pool_type: string; count: number; updated_at: string; }
const poolName = ref("");
const savedPools = ref<SavedUniversePool[]>([]);
const selectedPoolId = ref("");
const dynamicMode = ref(false);
const dynamicName = ref("");
const dynamicRatings = ref<string[]>(["AAA", "AA+", "AA"]);
const dynamicRanges = reactive({
  priceMin: "", priceMax: "",
  premiumMin: "", premiumMax: "",
  amountMin: "", amountMax: "",
  remainingMin: "", remainingMax: "",
  scaleMin: "", scaleMax: "",
});
const dynamicPreview = ref<{
  count: number; candidate_count: number; codes: string[];
  unknown_metrics: Record<string, number>; snapshot_date: string;
  snapshot_available: boolean; snapshot_complete: boolean;
} | null>(null);
let requestId = 0;

async function loadSavedPools() {
  try {
    const result = await apiGet<{ pools: SavedUniversePool[] }>("/api/backtest/universe/pools");
    savedPools.value = result.pools || [];
    if (!savedPools.value.some(pool => pool.id === selectedPoolId.value)) {
      selectedPoolId.value = savedPools.value[0]?.id || "";
    }
  } catch {
    // 保存池列表不可用时不影响手工选券。
  }
}
async function saveSelectedPool() {
  if (!poolName.value.trim()) { ElMessage.warning("请填写标的池名称"); return; }
  if (!selected.value.length) { ElMessage.warning("请先选择要保存的转债"); return; }
  try {
    const result = await apiPost<{ pool: SavedUniversePool }>("/api/backtest/universe/pools", {
      name: poolName.value.trim(), codes: selected.value,
    });
    ElMessage.success("标的池已保存，并记录当前成员快照");
    poolName.value = "";
    await loadSavedPools();
    selectedPoolId.value = result.pool.id;
    emit("pool-change", result.pool.id);
  } catch (error) {
    ElMessage.error((error as Error).message || "保存标的池失败");
  }
}

function buildDynamicFilters() {
  const filters: Record<string, unknown> = {};
  const addRange = (key: string, min: string, max: string) => {
    const spec: Record<string, number> = {};
    if (min.trim() !== "") spec.min = Number(min);
    if (max.trim() !== "") spec.max = Number(max);
    if (Object.keys(spec).length) filters[key] = spec;
  };
  addRange("price", dynamicRanges.priceMin, dynamicRanges.priceMax);
  addRange("premium", dynamicRanges.premiumMin, dynamicRanges.premiumMax);
  addRange("amount", dynamicRanges.amountMin, dynamicRanges.amountMax);
  addRange("remaining_days", dynamicRanges.remainingMin, dynamicRanges.remainingMax);
  addRange("issue_scale", dynamicRanges.scaleMin, dynamicRanges.scaleMax);
  if (dynamicRatings.value.length) filters.ratings = dynamicRatings.value;
  return filters;
}
async function saveDynamicPool() {
  if (!dynamicName.value.trim()) { ElMessage.warning("请填写动态池名称"); return; }
  const filters = buildDynamicFilters();
  if (!Object.keys(filters).length) { ElMessage.warning("请至少设置一项筛选条件"); return; }
  try {
    const result = await apiPost<{ pool: SavedUniversePool }>("/api/backtest/universe/pools/dynamic", {
      name: dynamicName.value.trim(), filters,
    });
    ElMessage.success("动态标的池规则已保存；收盘后将自动沉淀成员快照");
    dynamicName.value = "";
    await loadSavedPools();
    selectedPoolId.value = result.pool.id;
    dynamicMode.value = true;
    await previewDynamicPool();
  } catch (error) {
    ElMessage.error((error as Error).message || "保存动态池失败");
  }
}
async function previewDynamicPool() {
  if (!selectedPoolId.value) return;
  try {
    const result = await apiPost<{ preview: typeof dynamicPreview.value }>(
      "/api/backtest/universe/pools/" + encodeURIComponent(selectedPoolId.value) + "/preview", {},
    );
    dynamicPreview.value = result.preview;
    selected.value = result.preview?.codes || [];
    emit("pool-change", selectedPoolId.value);
    ElMessage.success("动态池预览完成：" + (result.preview?.count || 0) + " 只");
  } catch (error) {
    ElMessage.error((error as Error).message || "动态池预览失败");
  }
}

async function loadSelectedPool() {
  if (!selectedPoolId.value) return;
  try {
    const result = await apiGet<{ pool: { codes: string[] } }>(
      "/api/backtest/universe/pools/" + encodeURIComponent(selectedPoolId.value),
    );
    if ((result.pool as { pool_type?: string }).pool_type === "dynamic") {
      dynamicMode.value = true;
      await previewDynamicPool();
      return;
    }
    dynamicMode.value = false;
    selected.value = result.pool.codes || [];
    emit("pool-change", selectedPoolId.value);
    const catalog = await apiGet<{ rows: BondProfileOption[] }>(
      "/api/backtest/universe/codes?status=all",
    );
    const byCode = new Map(options.value.map(row => [row.code, row]));
    for (const row of catalog.rows || []) {
      if (selected.value.includes(row.code)) byCode.set(row.code, row);
    }
    options.value = [...byCode.values()];
    ElMessage.success("已载入 " + selected.value.length + " 只转债");
  } catch (error) {
    ElMessage.error((error as Error).message || "载入标的池失败");
  }
}
async function deleteSelectedPool() {
  if (!selectedPoolId.value) return;
  try {
    await apiPost("/api/backtest/universe/pools/" + encodeURIComponent(selectedPoolId.value) + "/delete", {});
    selectedPoolId.value = "";
    emit("pool-change", null);
    await loadSavedPools();
    ElMessage.success("已删除标的池");
  } catch (error) {
    ElMessage.error((error as Error).message || "删除标的池失败");
  }
}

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

onMounted(() => { void search(""); void loadSavedPools(); });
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
    <div class="picker-saved-pools">
      <el-input v-model="poolName" size="small" placeholder="输入名称，保存当前标的池" style="max-width:220px" />
      <el-button size="small" :disabled="!selected.length" @click="saveSelectedPool">保存标的池</el-button>
      <el-select v-model="selectedPoolId" size="small" placeholder="我的标的池" style="min-width:180px">
        <el-option v-for="pool in savedPools" :key="pool.id" :value="pool.id"
          :label="pool.name + (pool.pool_type === 'dynamic' ? ' · 动态' : ' · ' + pool.count + '只')" />
      </el-select>
      <el-button size="small" :disabled="!selectedPoolId" @click="loadSelectedPool">载入</el-button>
      <el-button size="small" text type="danger" :disabled="!selectedPoolId" @click="deleteSelectedPool">删除</el-button>
    </div>
    <el-collapse class="dynamic-pool-editor">
      <el-collapse-item title="创建动态标的池（收盘后自动快照）" name="dynamic">
        <el-input v-model="dynamicName" size="small" placeholder="动态池名称" style="max-width:240px; margin-bottom:8px" />
        <div class="dynamic-range-grid">
          <div v-for="item in [
            {key:'price',label:'价格',min:'priceMin',max:'priceMax',step:0.01},
            {key:'premium',label:'转股溢价率（接口原值）',min:'premiumMin',max:'premiumMax',step:0.1},
            {key:'amount',label:'成交额（接口原值）',min:'amountMin',max:'amountMax',step:100000},
            {key:'remaining',label:'剩余期限(天)',min:'remainingMin',max:'remainingMax',step:1},
            {key:'scale',label:'发行规模',min:'scaleMin',max:'scaleMax',step:1}
          ]" :key="item.key" class="dynamic-range-item">
            <span>{{ item.label }}</span>
            <el-input v-model="dynamicRanges[item.min as keyof typeof dynamicRanges]" size="small" placeholder="最小" />
            <el-input v-model="dynamicRanges[item.max as keyof typeof dynamicRanges]" size="small" placeholder="最大" />
          </div>
        </div>
        <div class="dynamic-rating">
          <span>评级：</span>
          <el-select v-model="dynamicRatings" multiple collapse-tags size="small" placeholder="不限评级" style="min-width:240px">
            <el-option v-for="rating in ['AAA','AA+','AA','AA-','A+','A']" :key="rating" :label="rating" :value="rating" />
          </el-select>
          <el-button size="small" type="primary" @click="saveDynamicPool">保存动态池</el-button>
          <el-button size="small" :disabled="!selectedPoolId" @click="previewDynamicPool">预览当前动态池</el-button>
        </div>
        <div v-if="dynamicPreview" class="dynamic-preview">
          {{ dynamicPreview.snapshot_date }}：
          <template v-if="dynamicPreview.snapshot_available">
            筛选 {{ dynamicPreview.count }}/{{ dynamicPreview.candidate_count }} 只
          </template>
          <template v-else>当日数据不完整，暂不能生成有效成员快照</template>；
          未知字段 {{ Object.keys(dynamicPreview.unknown_metrics || {}).length }} 类
        </div>
        <el-alert v-if="dynamicPreview && !dynamicPreview.snapshot_available"
          type="error" :closable="false" title="本次预览不完整，收盘任务不会保存该日期快照；请先补齐当日行情或档案字段。" />
        <el-alert v-else-if="dynamicPreview && Object.keys(dynamicPreview.unknown_metrics || {}).length"
          type="warning" :closable="false" title="部分标的缺少条件所需数据，已排除；请检查行情覆盖后再用于回测。" />
      </el-collapse-item>
    </el-collapse>
  </div>
</template>

<style scoped>
.backtest-universe-picker { width: 100%; min-width: 280px; }
.picker-saved-pools { display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-top:8px; }
.dynamic-pool-editor { margin-top: 8px; }
.dynamic-range-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(240px,1fr)); gap:8px; }
.dynamic-range-item { display:grid; grid-template-columns:1fr 1fr 1fr; align-items:center; gap:6px; font-size:12px; }
.dynamic-rating { display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-top:10px; }
.dynamic-preview { margin:8px 0; color:var(--el-text-color-secondary); font-size:12px; }
.picker-footer { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 6px; color: var(--el-text-color-secondary); font-size: 12px; }
.bond-option { display: flex; align-items: center; gap: 8px; width: 100%; }
.bond-code { color: var(--el-text-color-secondary); font-variant-numeric: tabular-nums; }
.bond-stock { margin-left: auto; color: var(--el-text-color-secondary); font-size: 12px; }
</style>
