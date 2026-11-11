<script setup lang="ts">
/** 图表详情（四图联动）：转债/正股/上证/创业板 2×2 + 信息卡 + 周期切换。
    数据源 /api/quad（并行抓取）；切换转债/周期/手动刷新触发全量加载。 */
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { ElMessage } from "element-plus";
import { apiGet } from "@/api/http";
import { useMarketStore } from "@/stores/market";
import { useECharts } from "@/composables/useECharts";
import PctText from "@/components/PctText.vue";
import BondPicker from "@/components/BondPicker.vue";

const route = useRoute();
const market = useMarketStore();
const code = ref(String(route.query.code || market.currentBond || "118062"));
const period = ref(String(route.query.period || market.currentPeriod || "15"));
const loading = ref(false);
const err = ref("");

interface ChartData {
  times: string[]; ohlc: number[][]; volume: number[];
  macd: { dif: number[]; dea: number[]; hist: number[] };
  marks?: { i: number; type: string; text: string }[];
}
interface QuadResp {
  info: { bond_name: string | null; stock_code: string | null; stock_name: string | null;
          premium: number | null; convert_value: number | null; convert_price: number | null;
          stock_chg: number | null; bond_chg: number | null;
          sector: string | null; sector_chg5: number | null };
  charts: Record<string, ChartData>;
  errors: Record<string, string>;
  market: Record<string, number | null>;
  trading: boolean;
}
const quad = ref<QuadResp | null>(null);

const bondEl = ref<HTMLDivElement>();
const stockEl = ref<HTMLDivElement>();
const shEl = ref<HTMLDivElement>();
const cybEl = ref<HTMLDivElement>();
const bondChart = useECharts(bondEl);
const stockChart = useECharts(stockEl);
const shChart = useECharts(shEl);
const cybChart = useECharts(cybEl);

const periods = [
  { v: "1", label: "1分" }, { v: "5", label: "5分" }, { v: "15", label: "15分" },
  { v: "30", label: "30分" }, { v: "60", label: "60分" },
  { v: "daily", label: "日线" }, { v: "weekly", label: "周线" },
];

// ---- 侧栏筛选与排序（恢复旧版能力，精简版）----
const sideSort = ref<"chg_pct" | "premium" | "amount" | "double_low" | "price">("chg_pct");
const filterMaxPrem = ref<number | null>(null);
const filterMinPrice = ref<number | null>(null);
const sideList = computed(() => {
  let rows = market.bonds.filter((b) => b.code !== code.value);
  if (filterMaxPrem.value != null && rows.some((b) => b.premium != null))
    rows = rows.filter((b) => b.premium != null && b.premium <= filterMaxPrem.value!);
  if (filterMinPrice.value != null)
    rows = rows.filter((b) => b.price != null && b.price >= filterMinPrice.value!);
  return [...rows].sort((a, b) =>
    ((a[sideSort.value] ?? -1e18) - (b[sideSort.value] ?? -1e18)) * -1).slice(0, 40);
});

function renderOne(chart: ReturnType<typeof useECharts>, cd: ChartData | undefined,
                   withMa: boolean, withVol: boolean, marks: boolean) {
  if (!cd || !cd.times?.length) return;
  const candles = cd.ohlc.map((o) => [o[0], o[1], o[3], o[2]]);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const grids: any[] = [];
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const xAxes: any[] = [];
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const yAxes: any[] = [];
  const series: Record<string, unknown>[] = [];
  let top = 8;
  const kH = withVol ? 52 : 70;
  grids.push({ left: 56, right: 18, top: `${top}%`, height: `${kH}%` });
  xAxes.push({ gridIndex: 0, type: "category", data: cd.times, axisLabel: { show: !withVol, fontSize: 9 } });
  yAxes.push({ gridIndex: 0, scale: true, axisLabel: { fontSize: 9 } });
  series.push({
    name: "K线", type: "candlestick", xAxisIndex: 0, yAxisIndex: 0, data: candles,
    itemStyle: { color: "#e74c3c", color0: "#27ae60", borderColor: "#e74c3c", borderColor0: "#27ae60" },
  });
  if (withMa) {
    const closes = cd.ohlc.map((o) => o[1]);
    const ma = (n: number) => closes.map((_, i) =>
      i < n - 1 ? null : closes.slice(i - n + 1, i + 1).reduce((a, b) => a + b, 0) / n);
    series.push({ name: "MA5", type: "line", xAxisIndex: 0, yAxisIndex: 0,
                  data: ma(5), showSymbol: false, lineStyle: { width: 1, color: "#f39c12" } });
    series.push({ name: "MA20", type: "line", xAxisIndex: 0, yAxisIndex: 0,
                  data: ma(20), showSymbol: false, lineStyle: { width: 1, color: "#2f81f7" } });
  }
  if (marks && cd.marks?.length) {
    series.push({
      name: "信号", type: "scatter", xAxisIndex: 0, yAxisIndex: 0,
      data: cd.marks.map((mk) => ({
        name: mk.text,
        coord: [mk.i, cd.ohlc[mk.i][3]],
        label: { show: true, formatter: mk.text, fontSize: 9,
                 color: mk.type.includes("up") || mk.type === "entry" ? "#c0392b" : "#27ae60" },
      })),
      symbolSize: 1,
    });
  }
  let gi = 1;
  if (withVol) {
    top += kH + 4;
    grids.push({ left: 56, right: 18, top: `${top}%`, height: "14%" });
    xAxes.push({ gridIndex: gi, type: "category", data: cd.times, axisLabel: { show: false } });
    yAxes.push({ gridIndex: gi, scale: true, axisLabel: { fontSize: 8 }, splitNumber: 2 });
    series.push({ name: "成交量", type: "bar", xAxisIndex: gi, yAxisIndex: gi,
      data: cd.volume.map((v, i) => ({ value: v,
        itemStyle: { color: cd.ohlc[i][1] >= cd.ohlc[i][0] ? "#e74c3c" : "#27ae60" } })) });
    gi++;
  }
  top += (withVol ? 14 : 4) + 4;
  grids.push({ left: 56, right: 18, top: `${top}%`, height: `${Math.max(12, 100 - top - 2)}%` });
  xAxes.push({ gridIndex: gi, type: "category", data: cd.times, axisLabel: { show: false, fontSize: 9 } });
  yAxes.push({ gridIndex: gi, scale: true, axisLabel: { fontSize: 8 }, splitNumber: 2 });
  series.push({ name: "MACD柱", type: "bar", xAxisIndex: gi, yAxisIndex: gi,
    data: cd.macd.hist.map((v) => ({ value: v, itemStyle: { color: v >= 0 ? "#e74c3c" : "#27ae60" } })) });
  series.push({ name: "DIF", type: "line", xAxisIndex: gi, yAxisIndex: gi,
    data: cd.macd.dif, showSymbol: false, lineStyle: { width: 1, color: "#f39c12" } });
  series.push({ name: "DEA", type: "line", xAxisIndex: gi, yAxisIndex: gi,
    data: cd.macd.dea, showSymbol: false, lineStyle: { width: 1, color: "#8e44ad" } });

  chart.setOption({
    animation: false,
    tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
    grid: grids, xAxis: xAxes, yAxis: yAxes, series,
    dataZoom: [
      { type: "inside", xAxisIndex: grids.map((_, i) => i), start: 30, end: 100 },
      { type: "slider", xAxisIndex: grids.map((_, i) => i), bottom: 2, height: 16 },
    ],
  }, true);
}

async function loadQuad() {
  loading.value = true;
  err.value = "";
  try {
    quad.value = await apiGet<QuadResp>(`/api/quad?code=${code.value}&period=${period.value}`);
    renderOne(bondChart, quad.value.charts.bond, true, true, true);
    renderOne(stockChart, quad.value.charts.stock, true, false, false);
    renderOne(shChart, quad.value.charts.sh, true, false, false);
    renderOne(cybChart, quad.value.charts.cyb, true, false, false);
    const qe = quad.value.errors;
    if (Object.keys(qe || {}).length) {
      ElMessage.warning(`部分图数据缺失：${Object.keys(qe).join("、")}`);
    }
  } catch (e) {
    err.value = (e as Error).message;
    ElMessage.error(err.value);
  } finally {
    loading.value = false;
  }
}

function pickBond(code: string) {
  market.setCurrent(code, period.value);
  loadQuad();
}

watch(period, () => loadQuad());

const autoRefresh = ref(false);
let pollTimer: number | null = null;
watch(autoRefresh, (on) => {
  if (on) pollTimer = window.setInterval(() => { if (!document.hidden) loadQuad(); }, 10000);
  else if (pollTimer !== null) { window.clearInterval(pollTimer); pollTimer = null; }
});
onUnmounted(() => { if (pollTimer !== null) window.clearInterval(pollTimer); });

onMounted(() => {
  const qc = String(route.query.code || "");
  if (qc) code.value = qc;
  market.loadBonds();
  loadQuad();
});
watch(() => route.query.code, (c) => {
  if (c) { code.value = String(c); loadQuad(); }
});
</script>

<template>
  <div class="view-fill" style="flex-direction:row; gap:12px">
    <el-card shadow="never" style="width:240px; flex-shrink:0; overflow:auto">
      <BondPicker v-model="code" label="代码/名称搜索" @select="() => pickBond(code)" />
      <div v-if="quad" style="margin-top:8px; font-size:12px; line-height:1.9">
        <div><b>{{ quad.info.bond_name }}</b> {{ code }}</div>
        <div>溢价率 <PctText :value="quad.info.premium" /> · 转股价值 {{ quad.info.convert_value ?? "-" }}</div>
        <div>正股 {{ quad.info.stock_name }}（{{ quad.info.stock_code }}）
          <PctText :value="quad.info.stock_chg" /></div>
        <div>板块 {{ quad.info.sector || "-" }}
          <PctText v-if="quad.info.sector_chg5 != null" :value="quad.info.sector_chg5" /></div>
      </div>
      <el-divider style="margin:8px 0" />
      <div style="display:flex; gap:6px; margin-bottom:6px; flex-wrap:wrap">
        <el-select v-model="sideSort" size="small" style="width:110px">
          <el-option value="chg_pct" label="按涨幅" />
          <el-option value="premium" label="按溢价率" />
          <el-option value="double_low" label="按双低" />
          <el-option value="amount" label="按成交额" />
        </el-select>
        <el-input-number v-model="filterMaxPrem" size="small" :min="0" :max="500"
                         placeholder="溢价上限" style="width:120px" controls-position="right" />
        <el-input-number v-model="filterMinPrice" size="small" :min="0" :max="1000"
                         placeholder="价格下限" style="width:120px" controls-position="right" />
      </div>
      <div v-for="b in sideList" :key="b.code" class="side-item"
           :class="{ active: b.code === code }" @click="pickBond(b.code)">
        <span>{{ b.name }}</span>
        <span>{{ b.price != null ? b.price.toFixed(3) : "-" }}</span>
        <PctText :value="b.chg_pct" />
      </div>
    </el-card>

    <div class="right-pane">
      <div style="display:flex; gap:8px; align-items:center; margin-bottom:8px">
        <el-radio-group v-model="period" size="small">
          <el-radio-button v-for="p in periods" :key="p.v" :value="p.v">{{ p.label }}</el-radio-button>
        </el-radio-group>
        <el-button size="small" :loading="loading" @click="loadQuad">刷新</el-button>
        <el-switch v-model="autoRefresh" active-text="10秒刷新" inline-prompt />
        <span class="hint">转债（信号标记+量）/ 正股 / 上证 / 创业板</span>
      </div>
      <el-alert v-if="err" type="error" :closable="false" :title="err" style="margin-bottom:8px" />
      <div class="quad-grid">
        <div class="quad-cell"><div class="quad-title">转债 {{ code }}</div>
          <div ref="bondEl" class="quad-chart" /></div>
        <div class="quad-cell"><div class="quad-title">正股 {{ quad?.info?.stock_name || "-" }}</div>
          <div ref="stockEl" class="quad-chart" /></div>
        <div class="quad-cell"><div class="quad-title">上证指数</div>
          <div ref="shEl" class="quad-chart" /></div>
        <div class="quad-cell"><div class="quad-title">创业板指</div>
          <div ref="cybEl" class="quad-chart" /></div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.quad-grid { display: grid; grid-template-columns: 1fr 1fr;
  grid-template-rows: 1fr 1fr; gap: 8px; flex: 1; min-height: 0; }
.quad-cell { background: var(--el-bg-color); border-radius: 6px;
  border: 1px solid var(--el-border-color-lighter); padding: 4px;
  display: flex; flex-direction: column; min-height: 0; }
.quad-title { font-size: 11px; color: var(--el-text-color-secondary); padding-left: 8px; flex-shrink: 0; }
.quad-chart { flex: 1; min-height: 0; width: 100%; }
.right-pane { display: flex; flex-direction: column; flex: 1; min-width: 0; min-height: 0; }
.side-item { display: flex; gap: 8px; padding: 4px 6px; font-size: 12px;
  cursor: pointer; border-radius: 4px; }
.side-item:hover { background: var(--el-fill-color-light); }
.side-item.active { background: var(--el-color-primary-light-9); }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
</style>
