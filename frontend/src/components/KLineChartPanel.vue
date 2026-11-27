<script setup lang="ts">
/**
 * KLineChart 10.x 双引擎验证组件。
 * 仅负责 Canvas K 线绘制；数据仍由父页面统一获取，不在图表内重复访问行情源。
 */
import { onMounted, onUnmounted, useId, watch } from "vue";
import { init, dispose } from "klinecharts";
import { recordFrontendGauge, recordFrontendTiming } from "@/utils/performance";

interface KLinePanelData {
  times: string[];
  timestamps?: number[];
  ohlc: number[][]; // 后端顺序：[open, close, low, high]
  volume: number[];
}
interface KLineBar {
  [key: string]: number;
  timestamp: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

const props = defineProps<{
  chart?: KLinePanelData;
  code: string;
  period: string;
  dataVersion?: number;
  renderVersion?: number;
}>();

let chartInstance: ReturnType<typeof init> | null = null;
let resizeObserver: ResizeObserver | null = null;
let pushLatestBar: ((bar: KLineBar) => void) | null = null;
let disposed = false;
let datasetReady = false;

const containerId = `kline-poc-${useId()}`;

function toBar(index: number): KLineBar | null {
  const data = props.chart;
  const ohlc = data?.ohlc?.[index];
  const timestamp = data?.timestamps?.[index];
  if (!data || !Number.isFinite(timestamp) || !Array.isArray(ohlc) || ohlc.length < 4) return null;
  const [open, close, low, high] = ohlc;
  if (![open, close, low, high].every(Number.isFinite)) return null;
  const volume = Number(data.volume[index] ?? 0);
  if (!Number.isFinite(volume)) return null;
  return {
    timestamp: Number(timestamp),
    open: Number(open),
    high: Number(high),
    low: Number(low),
    close: Number(close),
    volume,
  };
}

function allBars(): KLineBar[] {
  const count = Math.min(
    props.chart?.timestamps?.length ?? 0,
    props.chart?.ohlc?.length ?? 0,
    props.chart?.volume?.length ?? 0,
  );
  const bars: KLineBar[] = [];
  for (let i = 0; i < count; i++) {
    const bar = toBar(i);
    if (bar) bars.push(bar);
  }
  return bars.sort((a, b) => a.timestamp - b.timestamp)
    .filter((bar, index, rows) => index === 0 || bar.timestamp > rows[index - 1].timestamp);
}

function periodConfig(period: string) {
  if (period === "daily") return { span: 1, type: "day" as const };
  if (period === "weekly") return { span: 1, type: "week" as const };
  if (period === "monthly") return { span: 1, type: "month" as const };
  return { span: Math.max(1, Number(period) || 1), type: "minute" as const };
}

function configureSymbolAndPeriod() {
  if (!chartInstance) return;
  chartInstance.setSymbol({ ticker: props.code, pricePrecision: 3, volumePrecision: 0 });
  chartInstance.setPeriod(periodConfig(props.period));
}

function initChart() {
  if (disposed || chartInstance) return;
  datasetReady = Boolean(props.chart?.timestamps?.length);
  chartInstance = init(containerId);
  if (!chartInstance) return;
  chartInstance.setLocale("zh-CN");
  chartInstance.setTimezone("Asia/Shanghai");
  // 中国市场红涨绿跌；图表颜色与现有 ECharts 主图保持一致。
  chartInstance.setStyles({
    grid: {
      horizontal: { color: "rgba(148, 163, 184, 0.14)" },
      vertical: { color: "rgba(148, 163, 184, 0.10)" },
    },
    candle: {
      bar: {
        upColor: "#F56C6C", downColor: "#26A69A", noChangeColor: "#909399",
        upBorderColor: "#F56C6C", downBorderColor: "#26A69A", noChangeBorderColor: "#909399",
        upWickColor: "#F56C6C", downWickColor: "#26A69A", noChangeWickColor: "#909399",
      },
      priceMark: { last: { upColor: "#F56C6C", downColor: "#26A69A", noChangeColor: "#909399" } },
    },
    indicator: {
      ohlc: { upColor: "#F56C6C", downColor: "#26A69A", noChangeColor: "#909399" },
      bars: [{ upColor: "rgba(245, 108, 108, .75)", downColor: "rgba(38, 166, 154, .75)", noChangeColor: "#909399" }],
    },
  });
  configureSymbolAndPeriod();
  chartInstance.setDataLoader({
    getBars: ({ type, callback }) => {
      if (type === "init") {
        const startedAt = performance.now();
        const bars = datasetReady ? allBars() : [];
        callback(bars, { forward: false, backward: false });
        recordFrontendTiming("chart.kline.get_bars", performance.now() - startedAt);
        recordFrontendGauge("chart.kline.bar_count", bars.length);
        requestAnimationFrame(() => requestAnimationFrame(() => {
          recordFrontendTiming("chart.kline.initial_render_settle", performance.now() - startedAt);
        }));
      } else {
        // 当前后端只提供固定窗口历史；未接入 before/timestamp 分页前，明确告知没有更多历史。
        callback([], { forward: false, backward: false });
      }
    },
    subscribeBar: ({ callback }) => {
      pushLatestBar = (bar) => {
        const startedAt = performance.now();
        callback(bar);
        recordFrontendTiming("chart.kline.tail_update", performance.now() - startedAt);
      };
    },
    unsubscribeBar: () => {
      pushLatestBar = null;
    },
  });

  // 使用图表原生指标和独立 pane；业务自定义信号、SR/峰谷后续逐项接入 overlay。
  chartInstance.createIndicator("MA", true);
  chartInstance.createIndicator("VOL", false);
  chartInstance.createIndicator("MACD", false);
  chartInstance.createIndicator("KDJ", false);
  chartInstance.createIndicator("RSI", false);

  const element = document.getElementById(containerId);
  if (element && typeof ResizeObserver !== "undefined") {
    resizeObserver = new ResizeObserver(() => {
      if (!chartInstance) return;
      requestAnimationFrame(() => chartInstance?.resize());
    });
    resizeObserver.observe(element);
  }
}

watch(() => [props.code, props.period] as const, () => {
  // 切换标的/周期时先清空旧数据，等待父页面完成新数据加载后再重置图表。
  datasetReady = false;
  configureSymbolAndPeriod();
});
watch(() => props.renderVersion, () => {
  // 全量历史数据被父页面替换时，重新走 getBars；尾部更新仍只走 subscribeBar。
  datasetReady = Boolean(props.chart?.timestamps?.length);
  chartInstance?.resetData();
});

watch(() => props.dataVersion, () => {
  if (!pushLatestBar || !props.chart?.timestamps?.length) return;
  const latest = toBar(props.chart.timestamps.length - 1);
  if (latest) pushLatestBar(latest);
});

onMounted(initChart);
onUnmounted(() => {
  disposed = true;
  resizeObserver?.disconnect();
  resizeObserver = null;
  pushLatestBar = null;
  chartInstance = null;
  dispose(containerId);
});
</script>

<template>
  <div :id="containerId" class="kline-chart-poc" />
</template>

<style scoped>
.kline-chart-poc {
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 280px;
  background: #15191f;
  overflow: hidden;
}
</style>
