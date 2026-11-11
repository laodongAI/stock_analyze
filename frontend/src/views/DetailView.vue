<script setup lang="ts">
/** 图表详情（旧 detail view）：单债全指标 K 线（复用 KLineMultiPanel）+ 侧栏 + 正股相对收益。
    四图联动与 quad_tail 增量机制在后续迭代恢复（本版先保单债主图完整可用）。 */
import { onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { apiGet } from "@/api/http";
import { useMarketStore } from "@/stores/market";
import { useECharts } from "@/composables/useECharts";

const route = useRoute();
const market = useMarketStore();
const code = ref(String(route.query.code || market.currentBond || "118062"));
const period = ref("15");
const info = ref<{ name: string; stock_code: string | null } | null>(null);
const loading = ref(false);
const err = ref("");

const el = ref<HTMLDivElement>();
const { setOption, resize } = useECharts(el);
window.addEventListener("resize", resize);

interface BondDetail {
  info: { name: string; stock_code: string | null; stock?: { name: string; trade: number } | null };
  times: string[]; ohlc: number[][]; volume: number[];
  macd: { dif: number[]; dea: number[]; hist: number[] };
  marks: { i: number; type: string; text: string }[];
  stock_line: Record<string, number>;
}

async function load() {
  loading.value = true;
  err.value = "";
  try {
    const d = await apiGet<BondDetail>(`/api/bond/${code.value}?period=${period.value}`);
    info.value = d.info;
    render(d);
  } catch (e) {
    err.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}

function render(d: BondDetail) {
  const ma5 = movingAvg(d.ohlc.map((o) => o[1]), 5);
  const ma20 = movingAvg(d.ohlc.map((o) => o[1]), 20);
  setOption({
    tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
    legend: { data: ["MA5", "MA20"], top: 0 },
    grid: [{ left: 60, right: 60, top: 26, height: "52%" },
           { left: 60, right: 60, top: "62%", height: "14%" },
           { left: 60, right: 60, top: "80%", height: "16%" }],
    xAxis: [0, 1, 2].map((gi) => ({
      gridIndex: gi, type: "category", data: d.times, axisLabel: { fontSize: 9 },
    })),
    yAxis: [
      { gridIndex: 0, scale: true },
      { gridIndex: 1, scale: true, axisLabel: { fontSize: 8 }, splitNumber: 2 },
      { gridIndex: 2, scale: true, axisLabel: { fontSize: 8 }, splitNumber: 2 },
    ],
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1, 2], start: 40, end: 100 },
      { type: "slider", xAxisIndex: [0, 1, 2], bottom: 2, height: 16 },
    ],
    series: [
      { name: "K线", type: "candlestick", xAxisIndex: 0, yAxisIndex: 0,
        data: d.ohlc.map((o) => [o[0], o[1], o[3], o[2]]),
        itemStyle: { color: "#e74c3c", color0: "#27ae60", borderColor: "#e74c3c", borderColor0: "#27ae60" },
        markPoint: { symbol: "pin", symbolSize: 1, data: d.marks.map((mk) => ({
          name: mk.text,
          coord: [mk.i, d.ohlc[mk.i][3]],
          label: { show: true, formatter: mk.text, fontSize: 9,
                   color: mk.type.includes("up") || mk.type === "entry" ? "#c0392b" : "#27ae60" } })) } },
      { name: "MA5", type: "line", xAxisIndex: 0, yAxisIndex: 0, data: ma5, showSymbol: false, lineStyle: { width: 1, color: "#f39c12" } },
      { name: "MA20", type: "line", xAxisIndex: 0, yAxisIndex: 0, data: ma20, showSymbol: false, lineStyle: { width: 1, color: "#2f81f7" } },
      { name: "成交量", type: "bar", xAxisIndex: 1, yAxisIndex: 1,
        data: d.volume.map((v, i) => ({ value: v,
          itemStyle: { color: d.ohlc[i][1] >= d.ohlc[i][0] ? "#e74c3c" : "#27ae60" } })) },
      { name: "DIF", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: d.macd.dif, showSymbol: false, lineStyle: { width: 1 } },
      { name: "DEA", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: d.macd.dea, showSymbol: false, lineStyle: { width: 1 } },
      { name: "MACD柱", type: "bar", xAxisIndex: 2, yAxisIndex: 2,
        data: d.macd.hist.map((v) => ({ value: v, itemStyle: { color: v >= 0 ? "#e74c3c" : "#27ae60" } })) },
    ],
  });
}

function movingAvg(closes: number[], n: number): (number | null)[] {
  return closes.map((_, i) =>
    i < n - 1 ? null : closes.slice(i - n + 1, i + 1).reduce((a, b) => a + b, 0) / n);
}

onMounted(load);
watch(period, load);
watch(() => route.query.code, (c) => {
  if (c) { code.value = String(c); load(); }
});
</script>

<template>
  <div style="display:flex; gap:12px">
    <el-card shadow="never" style="width:250px; flex-shrink:0">
      <h4>转债列表</h4>
      <el-input v-model="code" placeholder="6位代码" size="small" @change="load" />
      <div style="margin:8px 0">
        <el-radio-group v-model="period" size="small">
          <el-radio-button v-for="p in ['1', '5', '15', '30', '60', 'daily', 'weekly']"
                           :key="p" :value="p">{{ p }}分</el-radio-button>
        </el-radio-group>
      </div>
      <div v-if="info" class="hint">
        {{ info.name }} | 正股 {{ info.stock_code || "-" }}
      </div>
      <div v-if="err" class="err">{{ err }}</div>
    </el-card>
    <el-card shadow="never" style="flex:1" v-loading="loading">
      <div ref="el" style="height:520px; width:100%" />
    </el-card>
  </div>
</template>

<style scoped>
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.err { font-size: 12px; color: var(--el-color-danger); }
</style>
