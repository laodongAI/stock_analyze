<script setup lang="ts">
/** 融合策略净值曲线：复用统一 ECharts 生命周期管理，避免重复初始化和泄漏。 */
import { onMounted, ref, watch } from "vue";
import { useECharts } from "@/composables/useECharts";

const props = defineProps<{ times: string[]; values: number[]; title?: string }>();
const el = ref<HTMLDivElement>();
const { init, setOption } = useECharts(el, "fusion.equity");

function render() {
  const length = Math.min(props.times.length, props.values.length);
  const times = props.times.slice(0, length);
  const values = props.values.slice(0, length);
  setOption({
    title: props.title ? { text: props.title, left: 8, textStyle: { fontSize: 13, fontWeight: 600 } } : undefined,
    animation: false,
    grid: { left: 58, right: 20, top: props.title ? 42 : 20, bottom: 54 },
    tooltip: { trigger: "axis", valueFormatter: (value: unknown) => Number(value).toLocaleString("zh-CN", { maximumFractionDigits: 2 }) },
    xAxis: { type: "category", data: times, boundaryGap: false, axisLabel: { hideOverlap: true } },
    yAxis: { type: "value", scale: true, axisLabel: { formatter: (value: number) => value.toLocaleString("zh-CN") } },
    dataZoom: [{ type: "inside" }, { type: "slider", height: 16, bottom: 8 }],
    series: [{ name: "组合净值", type: "line", data: values, showSymbol: false, smooth: false,
      lineStyle: { width: 2 }, areaStyle: { opacity: 0.08 } }],
  });
}
onMounted(() => { init(); render(); });
watch(() => [props.times, props.values, props.title], render);
</script>

<template><div ref="el" class="fusion-equity-chart" /></template>

<style scoped>
.fusion-equity-chart { width: 100%; height: 300px; min-width: 0; }
</style>
