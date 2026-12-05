<script setup lang="ts">
/** 复盘K线弹窗：某券某日的5分钟K线 + 回合买卖点 + 复盘标点（应买未买 / 应卖未卖）。
    只读本地沉淀；标点来自所选策略集版本最近一次复盘报告。 */
import { computed, ref, watch } from "vue";
import KLineMultiPanel from "@/components/KLineMultiPanel.vue";
import { fetchSetsKline, type KLineResponse, type Source } from "@/api/strategySets";

const props = defineProps<{
  modelValue: boolean; code: string; day: string;
  strategyId?: string; version?: number | null; source?: Source; title?: string;
}>();
const emit = defineEmits<{ (e: "update:modelValue", value: boolean): void }>();

const data = ref<KLineResponse | null>(null);
const error = ref("");
const loading = ref(false);
let requestSeq = 0;

const kline = computed(() => data.value ? { times: data.value.times, ohlc: data.value.ohlc, volume: data.value.volume } : null);
/** 组件契约要求数值数组：缺失值用 NaN 表示（图上留空）。 */
const numeric = (values: (number | null)[]) => values.map((v) => v ?? Number.NaN);
const indicators = computed(() => {
  const ind = data.value?.indicators;
  if (!ind) return null;
  return { ma5: ind.ma5, ma10: ind.ma10, ma20: ind.ma20, dif: numeric(ind.dif), dea: numeric(ind.dea),
           hist: numeric(ind.hist), kdj_k: numeric(ind.kdj_k), kdj_d: numeric(ind.kdj_d),
           kdj_j: numeric(ind.kdj_j), rsi: ind.rsi };
});
const trades = computed(() => (data.value?.trades ?? []).map((t) => ({
  entry_time: t.entry_time, exit_time: t.exit_time, entry_price: t.entry_price ?? 0,
  exit_price: t.exit_price ?? 0, ret: t.ret ?? 0 })));
const marks = computed(() => (data.value?.marks ?? []).map((m) => ({ time: m.at, price: m.price, kind: m.kind, text: m.text })));
const poolText = computed(() => data.value?.in_pool == null ? "未记录监控池" : data.value.in_pool ? "当日 在监控池内" : "当日 不在监控池");

async function load() {
  const seq = ++requestSeq;
  loading.value = true;
  error.value = "";
  try {
    const result = await fetchSetsKline({ code: props.code, day: props.day, strategy_id: props.strategyId,
      version: props.version ?? undefined, source: props.source });
    if (seq === requestSeq) data.value = result;
  } catch (e) {
    if (seq === requestSeq) error.value = (e as Error).message || String(e);
  } finally {
    if (seq === requestSeq) loading.value = false;
  }
}
watch(() => [props.modelValue, props.code, props.day, props.strategyId, props.version], ([visible]) => {
  if (visible) load();
  else { requestSeq++; data.value = null; }
}, { immediate: true });
</script>

<template>
  <el-dialog :model-value="modelValue" :title="title || `复盘K线 ${code} ${day}`" width="min(1200px, 96vw)"
             destroy-on-close @update:model-value="emit('update:modelValue', $event)">
    <div v-loading="loading" class="kline-body">
      <el-alert v-if="error" type="warning" :closable="false" :title="error" show-icon />
      <template v-else-if="kline && indicators">
        <div class="kline-head">
          <b>{{ data?.name || code }}</b><span class="hint">{{ code }} · {{ day }} · 5分钟</span>
          <el-tag size="small" :type="data?.in_pool ? 'success' : 'info'" effect="plain">{{ poolText }}</el-tag>
          <span class="hint">回合 {{ trades.length }} 个 · 复盘标点 {{ marks.length }} 个（橙=被拦截的买入机会，黄=规则未覆盖，紫=应卖未卖的最高点）</span>
        </div>
        <KLineMultiPanel :kline="kline" :indicators="indicators" :trades="trades" :marks="marks" />
      </template>
    </div>
  </el-dialog>
</template>

<style scoped>
.kline-body { min-height: 200px; }
.kline-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 6px; font-size: 13px; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
</style>
