<script setup lang="ts">
/** 多面板 K 线（T+0 回放/单债详情/策略集复盘共用）：K线+MA+买卖点标记/量/MACD/KDJ/RSI 五区联动。
    旧 app.js drawDaytradeChart 的组件化重写；useECharts 负责 resize/dispose 生命周期。
    marks 为可选的复盘标点（应买未买/应卖未卖），不传时行为与原来完全一致。 */
import { onMounted, onUnmounted, ref, watch } from "vue";
import { useECharts } from "@/composables/useECharts";

const props = defineProps<{
  kline: [string, number, number, number, number, number][] | { times: string[];
        ohlc: number[][]; volume: number[] };
  indicators: { ma5?: (number | null)[]; ma10?: (number | null)[]; ma20?: (number | null)[];
                dif: number[]; dea: number[]; hist: number[];
                kdj_k: number[]; kdj_d: number[]; kdj_j: number[]; rsi: (number | null)[] };
  trades: { entry_time: string; exit_time: string; entry_price: number;
            exit_price: number; ret: number }[];
  marks?: { time: string; price: number; kind: string; text: string }[];
}>();

const el = ref<HTMLDivElement>();
const { init, setOption, resize } = useECharts(el);

onMounted(() => { init(); render(); });
// 行情/回放结果按整体引用替换；避免 deep watch 遍历大型 K 线与指标数组。
watch(() => [props.kline, props.indicators, props.trades, props.marks], render);
onMounted(() => window.addEventListener("resize", resize));
onUnmounted(() => window.removeEventListener("resize", resize));

// 复盘标点样式：橙色=被拦截的买入机会，黄色=规则未覆盖的买入机会，紫色=应卖未卖的持有期最高点
const MARK_STYLE: Record<string, { color: string; symbol: string; position: string }> = {
  missed_buy_blocked: { color: "#e67e22", symbol: "diamond", position: "bottom" },
  missed_buy_uncovered: { color: "#d4a017", symbol: "diamond", position: "bottom" },
  missed_sell_peak: { color: "#8e44ad", symbol: "circle", position: "top" },
  mfe_peak: { color: "#16a085", symbol: "pin", position: "top" },
  mae_trough: { color: "#c0392b", symbol: "pin", position: "bottom" },
};

function render() {
  let times: string[];
  let candles: number[][];
  let vols: number[];
  if (Array.isArray(props.kline)) {
    // 数组口径：[time, open, close, high, low, volume]（high 在 low 前）
    // → ECharts 需 [开,收,低,高]，故取 k[4]=low、k[3]=high
    times = props.kline.map((k) => k[0]);
    candles = props.kline.map((k) => [k[1], k[2], k[4], k[3]]);
    vols = props.kline.map((k) => k[5]);
  } else {
    // 对象口径：后端 ohlc 已是 [open, close, low, high]，直接透传，切勿再交换低/高
    times = props.kline.times;
    candles = props.kline.ohlc.map((o) => [o[0], o[1], o[2], o[3]]);
    vols = props.kline.volume;
  }
  const ind = {
    ma5: props.indicators.ma5 ?? [], ma10: props.indicators.ma10 ?? [],
    ma20: props.indicators.ma20 ?? [], dif: props.indicators.dif,
    dea: props.indicators.dea, hist: props.indicators.hist,
    kdj_k: props.indicators.kdj_k, kdj_d: props.indicators.kdj_d,
    kdj_j: props.indicators.kdj_j, rsi: props.indicators.rsi,
  };
  const timeIdx: Record<string, number> = {};
  times.forEach((t, i) => { timeIdx[t] = i; });
  const locate = (t: string | null | undefined): number | undefined => {
    if (!t) return undefined;
    return timeIdx[t] ?? timeIdx[t.slice(0, 16)] ?? timeIdx[t.slice(0, 10)];
  };
  const buys: { coord: [number, number]; round: number }[] = [];
  const sells: { coord: [number, number]; round: number; ret: number }[] = [];
  props.trades.forEach((t, n) => {
    const bi = locate(t.entry_time);
    const si = locate(t.exit_time);
    if (bi !== undefined) buys.push({ coord: [bi, t.entry_price], round: n + 1 });
    if (si !== undefined) sells.push({ coord: [si, t.exit_price], round: n + 1, ret: t.ret });
  });
  const pct = (v: number) => (v > 0 ? "+" : "") + (v * 100).toFixed(2) + "%";
  const markPoints = (props.marks ?? []).flatMap((m) => {
    const i = locate(m.time);
    if (i === undefined) return [];
    const style = MARK_STYLE[m.kind] ?? MARK_STYLE.missed_buy_uncovered;
    return [{ value: [i, m.price], name: m.text, symbol: style.symbol, symbolSize: 11, z: 6,
              itemStyle: { color: style.color, borderColor: "#fff", borderWidth: 1 },
              label: { show: true, position: style.position, fontSize: 9, color: style.color, formatter: m.text } }];
  });

  setOption({
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
    grid: [
      { left: 64, right: 20, top: 26, height: "34%" },
      { left: 64, right: 20, top: "44%", height: "10%" },
      { left: 64, right: 20, top: "57%", height: "11%" },
      { left: 64, right: 20, top: "70%", height: "11%" },
      { left: 64, right: 20, top: "83%", height: "10%" },
    ],
    xAxis: [0, 1, 2, 3, 4].map((gi) => ({
      gridIndex: gi, type: "category", data: times,
      axisLabel: { show: gi === 0 || gi === 4, fontSize: 9 },
    })),
    yAxis: [
      { gridIndex: 0, scale: true, axisLabel: { fontSize: 9 } },
      { gridIndex: 1, scale: true, axisLabel: { fontSize: 8 }, splitNumber: 2 },
      { gridIndex: 2, scale: true, axisLabel: { fontSize: 8 }, splitNumber: 2 },
      { gridIndex: 3, scale: true, axisLabel: { fontSize: 8 }, splitNumber: 2 },
      { gridIndex: 4, min: 0, max: 100, axisLabel: { fontSize: 8 }, splitNumber: 2 },
    ],
    dataZoom: [
      // 鼠标滚轮缩放；按住鼠标在主图/副图横向拖动平移，底部滑块可拖拽选择区间。
      { type: "inside", xAxisIndex: [0, 1, 2, 3, 4], start: 0, end: 100,
        zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false,
        preventDefaultMouseMove: true },
      { type: "slider", xAxisIndex: [0, 1, 2, 3, 4], bottom: 2, height: 16 },
    ],
    series: [
      { name: "K线", type: "candlestick", xAxisIndex: 0, yAxisIndex: 0, data: candles,
        itemStyle: { color: "#e74c3c", color0: "#27ae60", borderColor: "#e74c3c", borderColor0: "#27ae60" },
        markPoint: { symbol: "triangle", symbolSize: 13, data: [
          ...buys.map((b) => ({ coord: b.coord, name: `买${b.round}`, value: `买${b.round}`,
            itemStyle: { color: "#e74c3c" },
            label: { show: true, position: "bottom", fontSize: 9, color: "#c0392b",
                     formatter: `{b|${b.coord[1]}}\n{r|买${b.round}}` } })),
          ...sells.map((s) => ({ coord: s.coord, name: `卖${s.round}`, symbolRotate: 180,
            itemStyle: { color: "#27ae60" },
            label: { show: true, position: "top", fontSize: 9, color: "#1e8449",
                     formatter: `卖${s.round} ${pct(s.ret)}` } })),
        ] } },
      { name: "MA5", type: "line", xAxisIndex: 0, yAxisIndex: 0, data: ind.ma5, showSymbol: false, lineStyle: { width: 1, color: "#f39c12" } },
      { name: "MA10", type: "line", xAxisIndex: 0, yAxisIndex: 0, data: ind.ma10, showSymbol: false, lineStyle: { width: 1, color: "#8e44ad" } },
      { name: "MA20", type: "line", xAxisIndex: 0, yAxisIndex: 0, data: ind.ma20, showSymbol: false, lineStyle: { width: 1, color: "#2f81f7" } },
      ...(markPoints.length ? [{
        name: "复盘标点", type: "scatter", xAxisIndex: 0, yAxisIndex: 0, data: markPoints,
        tooltip: { trigger: "item", formatter: (p: { name: string; value: (number | string)[] }) =>
          `${times[Number(p.value[0])]?.slice(5, 16)}<br/>${p.name}` },
      }] : []),
      { name: "成交量", type: "bar", xAxisIndex: 1, yAxisIndex: 1,
        data: vols.map((v, i) => ({ value: v,
          itemStyle: { color: (candles[i] as number[])[1] >= (candles[i] as number[])[0]
                               ? "#e74c3c" : "#27ae60" } })) },
      { name: "DIF", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: ind.dif, showSymbol: false, lineStyle: { width: 1, color: "#f39c12" } },
      { name: "DEA", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: ind.dea, showSymbol: false, lineStyle: { width: 1, color: "#8e44ad" } },
      { name: "MACD柱", type: "bar", xAxisIndex: 2, yAxisIndex: 2,
        data: ind.hist.map((v) => ({ value: v, itemStyle: { color: v >= 0 ? "#e74c3c" : "#27ae60" } })) },
      { name: "K", type: "line", xAxisIndex: 3, yAxisIndex: 3, data: ind.kdj_k, showSymbol: false, lineStyle: { width: 1, color: "#f39c12" } },
      { name: "D", type: "line", xAxisIndex: 3, yAxisIndex: 3, data: ind.kdj_d, showSymbol: false, lineStyle: { width: 1, color: "#8e44ad" } },
      { name: "J", type: "line", xAxisIndex: 3, yAxisIndex: 3, data: ind.kdj_j, showSymbol: false, lineStyle: { width: 1, color: "#2f81f7" } },
      { name: "RSI", type: "line", xAxisIndex: 4, yAxisIndex: 4, data: ind.rsi, showSymbol: false, lineStyle: { width: 1, color: "#c0392b" },
        markLine: { silent: true, symbol: "none", label: { fontSize: 8 },
                    data: [{ yAxis: 70 }, { yAxis: 30 }] } },
    ] as never,
  });
}
</script>
<template><div ref="el" style="height: 560px; width: 100%" /></template>
