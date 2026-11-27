<script setup lang="ts">
/**
 * KLineChart 10.x 双引擎验证组件。
 * 仅负责 Canvas K 线绘制；数据仍由父页面统一获取，不在图表内重复访问行情源。
 */
import { onMounted, onUnmounted, useId, watch } from "vue";
import { init, dispose } from "klinecharts";
import { recordFrontendGauge, recordFrontendTiming } from "@/utils/performance";
import { apiGet } from "@/api/http";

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
let historyLoading = false;
let historyHasMore = true;
let historyCursor: number | null = null;
let historyRequestSeq = 0;
let historyPages = 0;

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

async function loadOlderBars(callback: (bars: KLineBar[], more: { forward: boolean; backward: boolean }) => void) {
  if (historyLoading || !historyHasMore || disposed) {
    callback([], { forward: false, backward: historyHasMore && !disposed });
    return;
  }
  const currentBars = allBars();
  const before = historyCursor ?? currentBars[0]?.timestamp ?? null;
  if (!before) {
    historyHasMore = false;
    callback([], { forward: false, backward: false });
    return;
  }
  const requestCode = props.code;
  const requestPeriod = props.period;
  const requestId = ++historyRequestSeq;
  const startedAt = performance.now();
  historyLoading = true;
  try {
    const result = await apiGet<{ bars: KLineBar[]; has_more: boolean; count: number }>(
      `/api/bond/${encodeURIComponent(requestCode)}/kline/history?period=${encodeURIComponent(requestPeriod)}&before=${before}&limit=500`
    );
    if (disposed || requestId !== historyRequestSeq ||
        requestCode !== props.code || requestPeriod !== props.period) {
      callback([], { forward: false, backward: false });
      return;
    }
    const older = (result.bars || [])
      .filter((bar) => Number.isFinite(bar.timestamp) && bar.timestamp < before)
      .sort((a, b) => a.timestamp - b.timestamp);
    historyHasMore = Boolean(result.has_more && older.length);
    if (older.length) {
      historyCursor = older[0].timestamp;
      historyPages += 1;
    }
    callback(older, { forward: false, backward: historyHasMore });
    recordFrontendTiming("chart.kline.history_page", performance.now() - startedAt);
    recordFrontendGauge("chart.kline.history_page_bars", older.length);
    recordFrontendGauge("chart.kline.history_pages", historyPages);
  } catch {
    // 失败时保留 backward=true，用户再次向左滚动仍可重试；不伪装成历史已到底。
    callback([], { forward: false, backward: true });
    recordFrontendTiming("chart.kline.history_page", performance.now() - startedAt, true);
  } finally {
    if (requestId === historyRequestSeq) historyLoading = false;
  }
}

function applyPaneLayout() {
  if (!chartInstance) return;
  const element = document.getElementById(containerId);
  const totalHeight = element?.clientHeight ?? 0;
  if (totalHeight < 220) return;

  // 与 ECharts 主图保持同一套纵向权重：主图 36，VOL 12，MACD 14，KDJ 13，RSI 11。
  // 顶部/底部留白及面板间距沿用 EastMoneyPanels 的 6% / 3% / 2% 规则。
  const top = totalHeight * 0.06;
  const bottom = totalHeight * 0.03;
  const gap = totalHeight * 0.02;
  const usable = Math.max(0, totalHeight - top - bottom - gap * 5);
  const weights = [
    ["candle_pane", 36, 72],
    ["vol-pane", 12, 32],
    ["macd-pane", 14, 32],
    ["kdj-pane", 13, 32],
    ["rsi-pane", 11, 32],
  ] as const;
  const totalWeight = weights.reduce((sum, item) => sum + item[1], 0);
  weights.forEach(([id, weight, minHeight]) => {
    chartInstance?.setPaneOptions({
      id,
      height: Math.max(minHeight, usable * weight / totalWeight),
      minHeight,
      dragEnabled: true,
    });
  });
}

function zoomByKeyboard(direction: "in" | "out") {
  if (!chartInstance) return;
  // 以绘图区中心缩放，保留当前视口中心；缩小视图时图表数据加载器会按需补齐左侧历史。
  chartInstance.zoomAtCoordinate(direction === "in" ? 1.2 : 1 / 1.2, undefined, 0);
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
        historyCursor = bars[0]?.timestamp ?? null;
        historyHasMore = bars.length > 0;
        historyPages = 0;
        callback(bars, { forward: false, backward: historyHasMore });
        recordFrontendTiming("chart.kline.get_bars", performance.now() - startedAt);
        recordFrontendGauge("chart.kline.bar_count", bars.length);
        requestAnimationFrame(() => requestAnimationFrame(() => {
          recordFrontendTiming("chart.kline.initial_render_settle", performance.now() - startedAt);
        }));
      } else if (type === "backward") {
        void loadOlderBars(callback);
      } else {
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
  chartInstance.createIndicator({ name: "VOL", id: "vol-indicator", paneId: "vol-pane" }, false);
  chartInstance.createIndicator({ name: "MACD", id: "macd-indicator", paneId: "macd-pane" }, false);
  chartInstance.createIndicator({ name: "KDJ", id: "kdj-indicator", paneId: "kdj-pane" }, false);
  chartInstance.createIndicator({ name: "RSI", id: "rsi-indicator", paneId: "rsi-pane" }, false);
  applyPaneLayout();

  const element = document.getElementById(containerId);
  if (element && typeof ResizeObserver !== "undefined") {
    resizeObserver = new ResizeObserver(() => {
      if (!chartInstance) return;
      requestAnimationFrame(() => {
        chartInstance?.resize();
        applyPaneLayout();
      });
    });
    resizeObserver.observe(element);
  }
}

watch(() => [props.code, props.period] as const, () => {
  // 切换标的/周期时先清空旧数据，等待父页面完成新数据加载后再重置图表。
  datasetReady = false;
  historyRequestSeq += 1;
  historyLoading = false;
  historyCursor = null;
  historyHasMore = true;
  historyPages = 0;
  configureSymbolAndPeriod();
});
watch(() => props.renderVersion, () => {
  // 全量历史数据被父页面替换时，重新走 getBars；尾部更新仍只走 subscribeBar。
  datasetReady = Boolean(props.chart?.timestamps?.length);
  historyRequestSeq += 1;
  historyLoading = false;
  historyCursor = allBars()[0]?.timestamp ?? null;
  historyHasMore = Boolean(historyCursor);
  historyPages = 0;
  chartInstance?.resetData();
});

watch(() => props.dataVersion, () => {
  if (!pushLatestBar || !props.chart?.timestamps?.length) return;
  const latest = toBar(props.chart.timestamps.length - 1);
  if (latest) pushLatestBar(latest);
});

onMounted(initChart);
defineExpose({ zoomByKeyboard });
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
