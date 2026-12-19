<script setup lang="ts">
/** 东财式多面板 K 线/分时图（对标东财客户端布局）。
 *  模式：
 *   - candle（默认）：K线+MA+峰谷标记/买卖点 + VOL + MACD + KDJ + RSI
 *   - minute（1分钟分时）：价格线+均价线(VWAP) + VOL + MACD + RSI
 *  每面板左上角参数标签（title 数组），dataZoom inside+slider 绑全部轴。 */
import { onMounted, ref, watch } from "vue";
import { useECharts } from "@/composables/useECharts";
import { recordFrontendGauge, recordFrontendTiming } from "@/utils/performance";

interface PanelChart {
  times: string[];
  ohlc: number[][];              // [open, close, low, high]
  volume: number[];
  macd?: { dif: number[]; dea: number[]; hist: number[] };
  kdj?: { k: number[]; d: number[]; j: number[] };
  rsi?: (number | null)[];
  ma?: { ma5?: number[]; ma10?: number[]; ma20?: number[] };
  vwap?: (number | null)[];
  marks?: { i: number; type: string; text: string }[];
}

/** 峰谷三角（swing.ts pivot high-low）。 */
export interface SwingMark { i: number; kind: "peak" | "valley"; price: number }
/** 多周期支撑阻力（带来源周期，悬停 tooltip 显示）。 */
export interface SRLine { price: number; kind: "R" | "S"; period: string }

const props = defineProps<{
  /** 图表数据（后端 chart_payload 形状）；未加载时为空 → 组件静默跳过渲染。 */
  chart?: PanelChart;
  /** minute = 分时价格线模式；candle = 蜡烛图模式。 */
  mode?: "candle" | "minute";
  /** 全量证券/周期切换版本；变化时重建图表结构。 */
  renderVersion?: number;
  /** 尾部数据版本；变化时只更新数据系列，不重建图表布局。 */
  dataVersion?: number;
  /** 回测成交标记（不是实盘账户成交）：entry/exit 为 bar 时间字符串，ret 为该笔回测收益率。 */
  tradeMarks?: { entry_time: string; entry_price: number; exit_time: string; exit_price: number; ret: number }[];
  /** 面板显隐。 */
  panels?: { vol?: boolean; macd?: boolean; kdj?: boolean; rsi?: boolean };
  /** 峰谷三角标注（转债主图专用）。 */
  swings?: SwingMark[];
  /** 多周期支撑阻力虚线（转债主图专用）。 */
  srLines?: SRLine[];
}>();

const el = ref<HTMLDivElement>();
const { init, setOption, chart } = useECharts(el, "chart.bond");
let axisCount = 0;
let renderedSeries = new Set<string>();
// VOL 均线只在全量渲染时完整计算；10 秒尾部更新只重算最后一个窗口。
let cachedVma5: (number | null)[] = [];
let cachedVma10: (number | null)[] = [];
let cachedVolumeLength = 0;

function pct(v: number) { return (v > 0 ? "+" : "") + (v * 100).toFixed(2) + "%"; }

/** O(n) 滚动均值，避免每根 K 线都 slice/reduce。 */
function rollingAverage(values: number[], windowSize: number): (number | null)[] {
  const result: (number | null)[] = new Array(values.length).fill(null);
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i] ?? 0;
    if (i >= windowSize) sum -= values[i - windowSize] ?? 0;
    if (i >= windowSize - 1) result[i] = sum / windowSize;
  }
  return result;
}

/** 十字光标按当前 K 线索引展示真实行情字段，而不是 ECharts 默认数组值。 */
function formatKlineTooltip(params: { dataIndex?: number }[] | { dataIndex?: number }) {
  const list = Array.isArray(params) ? params : [params];
  const index = list.find((item) => Number.isInteger(item?.dataIndex))?.dataIndex;
  if (index == null || index < 0 || index >= (props.chart?.ohlc?.length ?? 0)) return "";
  const cd = props.chart!;
  const bar = cd.ohlc[index];
  const open = bar?.[0], close = bar?.[1], low = bar?.[2], high = bar?.[3];
  if (![open, close, low, high].every((v) => Number.isFinite(v))) return "";
  const previousClose = index > 0 ? cd.ohlc[index - 1]?.[1] : undefined;
  const change = previousClose != null ? close - previousClose : null;
  const changePct = previousClose ? change! / previousClose : null;
  const price = (v: number) => v.toFixed(3);
  const volume = cd.volume[index] ?? 0;
  const compact = (v: number) => new Intl.NumberFormat("zh-CN", {
    notation: "compact", maximumFractionDigits: 2,
  }).format(v);
  const row = (label: string, value: string, color = "#d7dde5") =>
    `<span style="color:#929eac">${label}</span><b style="color:${color};margin-left:6px">${value}</b>`;
  const up = close >= open;
  const changeColor = change == null ? "#d7dde5" : change >= 0 ? "#e76b68" : "#38b879";
  const lines = [
    `<div style="font-weight:700;margin-bottom:6px">${cd.times[index] ?? ""}</div>`,
    `<div style="display:flex;gap:14px;flex-wrap:wrap">${row("开", price(open))}${row("高", price(high))}${row("低", price(low))}${row("收", price(close), up ? "#e76b68" : "#38b879")}</div>`,
    `<div style="margin-top:5px">${row("涨跌", change == null ? "--" : `${change >= 0 ? "+" : ""}${price(change)}`, changeColor)}${row("涨幅", changePct == null ? "--" : pct(changePct), changeColor)}${row("振幅", previousClose ? pct((high - low) / previousClose) : "--")}</div>`,
    `<div style="margin-top:5px">${row("成交量", compact(volume))}</div>`,
  ];
  const ma = cd.ma ?? {};
  [["MA5", ma.ma5], ["MA10", ma.ma10], ["MA20", ma.ma20]].forEach(([name, values]) => {
    const v = Array.isArray(values) ? values[index] : null;
    if (typeof v === "number" && Number.isFinite(v)) lines.push(`<div>${row(String(name), price(v))}</div>`);
  });
  if (cd.macd && [cd.macd.dif?.[index], cd.macd.dea?.[index], cd.macd.hist?.[index]].some((v) => v != null && Number.isFinite(v))) {
    lines.push(`<div style="margin-top:5px">${row("DIF", cd.macd.dif[index] == null ? "--" : cd.macd.dif[index].toFixed(3))}${row("DEA", cd.macd.dea[index] == null ? "--" : cd.macd.dea[index].toFixed(3))}${row("MACD", cd.macd.hist[index] == null ? "--" : cd.macd.hist[index].toFixed(3))}</div>`);
  }
  if (cd.kdj) lines.push(`<div>${row("K", (cd.kdj.k[index] ?? 0).toFixed(2))}${row("D", (cd.kdj.d[index] ?? 0).toFixed(2))}${row("J", (cd.kdj.j[index] ?? 0).toFixed(2))}</div>`);
  if (cd.vwap?.[index] != null) lines.push(`<div>${row("均价", price(cd.vwap[index]!))}</div>`);
  if (cd.rsi?.[index] != null) lines.push(`<div>${row("RSI", cd.rsi[index]!.toFixed(2))}</div>`);
  return `<div style="min-width:220px;line-height:1.7">${lines.join("")}</div>`;
}

function render(preserveZoom = false) {
  // 叠加层/面板配置变化不应重置用户当前的缩放与浏览位置。
  // 只保留 dataZoom 的范围字段，避免把旧轴索引等结构配置带入新 option。
  const previousZoom = preserveZoom && chart.value
    ? (() => {
        const current = chart.value!.getOption().dataZoom;
        const list = Array.isArray(current) ? current : current ? [current] : [];
        return list.slice(0, 2).map((item: Record<string, unknown>) => ({
          ...(item.start != null ? { start: item.start } : {}),
          ...(item.end != null ? { end: item.end } : {}),
          ...(item.startValue != null ? { startValue: item.startValue } : {}),
          ...(item.endValue != null ? { endValue: item.endValue } : {}),
        }));
      })()
    : [];
  const cd = props.chart;
  if (!cd?.times?.length) return;
  const renderStartedAt = performance.now();
  const isMin = (props.mode ?? "candle") === "minute";
  const closes = cd.ohlc.map((o) => o[1]);
  const pn = {
    vol: props.panels?.vol !== false,
    macd: props.panels?.macd !== false,
    kdj: !isMin && (props.panels?.kdj !== false) && !!cd.kdj,
    rsi: props.panels?.rsi !== false && !!cd.rsi,
  };

  // ---- 面板布局：权重归一化 —— 固定高度百分比累加会超 100% 把 RSI 挤出画布，
  //  这里把可用高度（100-顶部留白-底部滑块-间隙）按权重分给 主图+各副面板 ----
  const TOP = 6, BOTTOM = 3, GAP = 2;
  const defs: Array<{ key: string; label: string; w: number }> = [];
  if (pn.vol) defs.push({ key: "vol", label: "VOL(5,10)", w: 12 });
  if (pn.macd) defs.push({ key: "macd", label: "MACD(12,26,9)", w: 14 });
  if (pn.kdj) defs.push({ key: "kdj", label: "KDJ(9,3,3)", w: 13 });
  if (pn.rsi) defs.push({ key: "rsi", label: "RSI(6,12,24)", w: 11 });
  const mainW = isMin ? 46 : 36;
  const avail = 100 - TOP - BOTTOM - GAP * (defs.length + 1);
  const totalW = mainW + defs.reduce((a, d) => a + d.w, 0);
  const hOf = (w: number) => (avail * w) / totalW;

  const grids: Record<string, unknown>[] = [];
  const xAxes: Record<string, unknown>[] = [];
  const yAxes: Record<string, unknown>[] = [];
  const titles: Record<string, unknown>[] = [];

  const mainH = hOf(mainW);
  let top = TOP;
  grids.push({ left: 58, right: 58, top: `${top}%`, height: `${mainH}%` });
  xAxes.push({ gridIndex: 0, type: "category", data: cd.times,
               axisLabel: { show: false }, axisLine: { lineStyle: { color: "#444" } } });
  // 主图网格：极淡白虚线（东财样式）；副面板 splitLine 全关——
  // ECharts 默认灰色实线 y 轴分割线在 VOL/MACD/KDJ/RSI 叠出满屏横线（用户反馈 2026-11-17）
  yAxes.push({ gridIndex: 0, scale: true, position: "right", axisLabel: { fontSize: 9 },
               splitLine: { show: true, lineStyle: { color: "rgba(255,255,255,0.08)",
                                                     type: "dashed" } } });
  titles.push({ text: isMin ? "分时图" : "K线", left: 60, top: `${top}%`,
                textStyle: { fontSize: 9, color: "#8a97a5" } });

  let cur = top + mainH;
  defs.forEach((p, di) => {
    cur += GAP;
    grids.push({ left: 58, right: 58, top: `${cur}%`, height: `${hOf(p.w)}%` });
    xAxes.push({ gridIndex: grids.length - 1, type: "category", data: cd.times,
                 axisLabel: { show: di === defs.length - 1, fontSize: 8 } });
    yAxes.push({ gridIndex: grids.length - 1, scale: true, position: "right",
                 axisLabel: { fontSize: 8 }, splitNumber: 2,
                 splitLine: { show: false } });
    titles.push({ text: p.label, left: 60, top: `${cur}%`,
                  textStyle: { fontSize: 9, color: "#8a97a5" } });
    cur += hOf(p.w);
  });

  // ---- series ----
  const series: Record<string, unknown>[] = [];
  const legendData: string[] = [];

  if (isMin) {
    series.push({ name: "价格", type: "line", xAxisIndex: 0, yAxisIndex: 0,
      data: closes, showSymbol: false, lineStyle: { width: 1.2, color: "#e8e8e8" } });
    series.push({ name: "均价", type: "line", xAxisIndex: 0, yAxisIndex: 0,
      data: cd.vwap ?? [], showSymbol: false, lineStyle: { width: 1.2, color: "#f5c542" } });
    legendData.push("价格", "均价");
    // 需求1（2026-12-01）：1分钟分时图增加均线 MA5/MA10/MA20。
    // 数据来自后端 chart_payload 的全量滚动均线（分时切片已同步截取，日首根有前日预热值）。
    const minMa = cd.ma ?? {};
    ([["MA5", minMa.ma5, "#f39c12"],
      ["MA10", minMa.ma10, "#8e44ad"],
      ["MA20", minMa.ma20, "#2f81f7"]] as Array<[string, number[] | undefined, string]>)
      .forEach(([name, data, color]) => {
        if (!data?.length) return;
        series.push({ name, type: "line", xAxisIndex: 0, yAxisIndex: 0,
          data, showSymbol: false, lineStyle: { width: 1, color } });
        legendData.push(name);
      });
  } else {
    series.push({ name: "K线", type: "candlestick", xAxisIndex: 0, yAxisIndex: 0, data: cd.ohlc,
      itemStyle: { color: "#e74c3c", color0: "#27ae60",
                   borderColor: "#e74c3c", borderColor0: "#27ae60" } });
    legendData.push("K线");
    const ma = cd.ma ?? {};
    const maDefs: Array<[string, number[], string]> = [];
    if (ma.ma5?.length) maDefs.push(["MA5", ma.ma5, "#f39c12"]);
    if (ma.ma10?.length) maDefs.push(["MA10", ma.ma10, "#8e44ad"]);
    if (ma.ma20?.length) maDefs.push(["MA20", ma.ma20, "#2f81f7"]);
    maDefs.forEach(([name, data, color]) => {
      series.push({ name: name, type: "line", xAxisIndex: 0, yAxisIndex: 0,
        data: data, showSymbol: false, lineStyle: { width: 1, color: color } });
      legendData.push(name);
    });
    // 策略信号标注：独立于回测成交标记；无明确方向时用橙色，不冒充买卖点。
    if (cd.marks?.length) {
      series.push({
        name: "策略信号（非成交）", type: "scatter", xAxisIndex: 0, yAxisIndex: 0,
        data: cd.marks
          .filter((mk) => mk && Number.isInteger(mk.i) && mk.i >= 0 && mk.i < cd.ohlc.length)
          .map((mk) => ({
            name: mk.text,
            value: [mk.i, cd.ohlc[mk.i][3]],   // 贴最高价上方（ohlc[3]=high）
            symbol: "triangle",
            symbolRotate: (mk.type || "").includes("down") || mk.type === "exit" ? 180 : 0,
            symbolSize: 7,
            itemStyle: { color: (mk.type || "").includes("up") || mk.type === "entry"
              ? "#e74c3c" : (mk.type || "").includes("down") || mk.type === "exit"
                ? "#27ae60" : "#f39c12" },
            label: { show: true, formatter: mk.text, fontSize: 9,
                     color: (mk.type || "").includes("up") || mk.type === "entry" ? "#e74c3c"
                       : (mk.type || "").includes("down") || mk.type === "exit" ? "#27ae60" : "#f39c12" },
          })),
        symbolSize: 7,
      });
    }
    // 峰谷三角（swing.ts pivot）：peak 尖朝下贴 high、valley 尖朝上贴 low。
    // 只画小三角不带价格标签——满图价格文字是主要视觉噪音来源（用户反馈）
    if (props.swings?.length) {
      const nBars = cd.times.length;
      const valid = props.swings.filter((s) => s.i >= 0 && s.i < nBars);
      series.push({
        name: "峰谷", type: "scatter", xAxisIndex: 0, yAxisIndex: 0,
        data: valid.map((s) => ({
          name: s.kind === "peak" ? "波峰" : "波谷",
          value: [s.i, s.price],
          symbol: "triangle",
          symbolRotate: s.kind === "peak" ? 180 : 0,
          symbolSize: 8,
          itemStyle: { color: s.kind === "peak" ? "rgba(192,57,43,0.85)" : "rgba(39,174,96,0.85)" },
        })),
      });
    }
  }

  // 买卖点（两种模式都支持，挂在价格/K线系列上）
  const tm = props.tradeMarks ?? [];
  if (tm.length) {
    const timeIdx: Record<string, number> = {};
    cd.times.forEach((t, i) => { timeIdx[t] = i; });
    const locate = (t: string): number | undefined =>
      timeIdx[t] ?? timeIdx[t.slice(0, 16)] ?? timeIdx[t.slice(0, 10)];
    const buyPts: Record<string, unknown>[] = [];
    const sellPts: Record<string, unknown>[] = [];
    tm.forEach((t, n) => {
      const bi = locate(t.entry_time);
      const si = locate(t.exit_time);
      if (bi !== undefined) buyPts.push({ coord: [bi, t.entry_price], value: `回测买入 B${n + 1}`,
        itemStyle: { color: "#e74c3c" },
        label: { show: true, position: "bottom", fontSize: 9, color: "#e74c3c",
                 formatter: `回测买 B${n + 1}` } });
      if (si !== undefined) sellPts.push({ coord: [si, t.exit_price], value: `回测卖出 S${n + 1} ${pct(t.ret)}`,
        itemStyle: { color: "#27ae60" },
        label: { show: true, position: "top", fontSize: 9, color: "#27ae60",
                 formatter: `回测卖 S${n + 1} ${pct(t.ret)}` } });
    });
    const mainIdx = series.findIndex((s) => s.name === "K线" || s.name === "价格");
    if (mainIdx >= 0) {
      series[mainIdx].markPoint = { symbol: "triangle", symbolSize: 12,
        data: [...buyPts.map((b) => ({ ...b, symbolRotate: 0 })),
               ...sellPts.map((s2) => ({ ...s2, symbolRotate: 180 }))] };
    }
  }

  // 多周期支撑阻力虚线：markLine 挂主图系列（K线/价格线都有真实数据——
  // 空载体系列 + markLine 在 dataZoom 全量 update 时会触发 ECharts reset 崩溃）。
  // 线体浅白虚线（用户反馈：红绿粗线太扎眼）；R/S 语义只留在左侧小标签颜色上。
  // 分时图同样显示（用户规则：自己周期+更大周期的 SR 都显示）。
  if (props.srLines?.length) {
    const periodLabel = (p: string) => p === "daily" ? "日线" : p === "weekly" ? "周线" : `${p}分钟`;
    // 支撑阻力必须落在当前证券这份 K 线数据的真实价格区间内。
    // ECharts markLine 对区间外 yAxis 值可能挤压自动量程/将标签贴到绘图区边缘，
    // 造成标签显示 276.74、水平线却落在 150 一带的误导。区间外价位不画线，
    // 不篡改真实价格，也不把它钳制到边界。
    const validBars = cd.ohlc.filter((bar) =>
      Array.isArray(bar) && Number.isFinite(bar[2]) && Number.isFinite(bar[3]) &&
      bar[2] > 0 && bar[3] > 0 && bar[2] <= bar[3]);
    const priceMin = validBars.length ? Math.min(...validBars.map((bar) => bar[2])) : NaN;
    const priceMax = validBars.length ? Math.max(...validBars.map((bar) => bar[3])) : NaN;
    const inRangeSR = props.srLines.filter((it) =>
      Number.isFinite(it.price) && it.price > 0 &&
      Number.isFinite(priceMin) && Number.isFinite(priceMax) &&
      it.price >= priceMin && it.price <= priceMax);
    const mlData = inRangeSR.map((it, idx) => ({
      name: `${it.kind}${idx + 1} ${periodLabel(it.period)}`,
      yAxis: it.price,
      lineStyle: { color: "rgba(255,255,255,0.45)", width: 1, type: "dashed" as const },
      label: { show: true, position: "start",
               formatter: `${it.kind}${idx + 1} ${it.price.toFixed(3)}`,
               color: it.kind === "R" ? "#e8a49f" : "#8fd4a8", fontSize: 8 },
    }));
    const mainIdx = series.findIndex((s) => s.name === "K线" || s.name === "价格");
    if (mainIdx >= 0) {
      series[mainIdx].markLine = {
        silent: false, symbol: "none", label: { show: false },
        lineStyle: { width: 1, type: "dashed" as const },
        emphasis: { lineStyle: { width: 2 } },
        data: mlData,
      };
    }
  }

  // VOL / MACD / KDJ / RSI 面板 series（defs[i] 对应 gridIndex i+1）
  let volIdx = -1, macdIdx = -1, kdjIdx = -1, rsiIdx = -1;
  defs.forEach((p, i) => {
    if (p.key === "vol") volIdx = i + 1;
    if (p.key === "macd") macdIdx = i + 1;
    if (p.key === "kdj") kdjIdx = i + 1;
    if (p.key === "rsi") rsiIdx = i + 1;
  });

  if (volIdx > 0) {
    series.push({ name: "VOL", type: "bar", xAxisIndex: volIdx, yAxisIndex: volIdx,
      data: cd.volume,
      itemStyle: { color: (p: { dataIndex: number }) =>
        cd.ohlc[p.dataIndex]?.[1] >= cd.ohlc[p.dataIndex]?.[0] ? "#e74c3c" : "#27ae60" } });
    cachedVma5 = rollingAverage(cd.volume, 5);
    cachedVma10 = rollingAverage(cd.volume, 10);
    cachedVolumeLength = cd.volume.length;
    series.push({ name: "VMA5", type: "line", xAxisIndex: volIdx, yAxisIndex: volIdx,
      data: cachedVma5, showSymbol: false, lineStyle: { width: 1, color: "#f5c542" } });
    series.push({ name: "VMA10", type: "line", xAxisIndex: volIdx, yAxisIndex: volIdx,
      data: cachedVma10, showSymbol: false, lineStyle: { width: 1, color: "#8e44ad" } });
  }
  if (macdIdx > 0 && cd.macd) {
    // Capture the narrowed MACD payload outside the deferred ECharts callback.
    // TypeScript cannot preserve the optional-property narrowing inside callbacks.
    const macd = cd.macd;
    const macdHist = macd.hist;
    series.push({ name: "DIF", type: "line", xAxisIndex: macdIdx, yAxisIndex: macdIdx,
      data: macd.dif, showSymbol: false, lineStyle: { width: 1, color: "#f5c542" } });
    series.push({ name: "DEA", type: "line", xAxisIndex: macdIdx, yAxisIndex: macdIdx,
      data: macd.dea, showSymbol: false, lineStyle: { width: 1, color: "#8e44ad" } });
    series.push({ name: "MACD", type: "bar", xAxisIndex: macdIdx, yAxisIndex: macdIdx,
      data: macdHist,
      itemStyle: { color: (p: { dataIndex: number }) =>
        (macdHist[p.dataIndex] ?? 0) >= 0 ? "#e74c3c" : "#27ae60" } });
  }
  if (kdjIdx > 0 && cd.kdj) {
    series.push({ name: "K", type: "line", xAxisIndex: kdjIdx, yAxisIndex: kdjIdx,
      data: cd.kdj.k, showSymbol: false, lineStyle: { width: 1, color: "#f5c542" } });
    series.push({ name: "D", type: "line", xAxisIndex: kdjIdx, yAxisIndex: kdjIdx,
      data: cd.kdj.d, showSymbol: false, lineStyle: { width: 1, color: "#8e44ad" } });
    series.push({ name: "J", type: "line", xAxisIndex: kdjIdx, yAxisIndex: kdjIdx,
      data: cd.kdj.j, showSymbol: false, lineStyle: { width: 1, color: "#2f81f7" } });
  }
  if (rsiIdx > 0 && cd.rsi) {
    series.push({ name: "RSI", type: "line", xAxisIndex: rsiIdx, yAxisIndex: rsiIdx,
      data: cd.rsi, showSymbol: false, lineStyle: { width: 1, color: "#e91e9c" },
      markLine: { silent: true, symbol: "none", label: { show: false },
                  lineStyle: { color: "rgba(255,255,255,0.22)", width: 1, type: "dashed" as const },
                  data: [{ yAxis: 70 }, { yAxis: 30 }] } });
  }

  const nAxes = grids.length;
  axisCount = nAxes;
  renderedSeries = new Set(series.map((item) => String(item.name ?? "")));
  // 第二参数是 merge（false=notMerge）——必须完整替换！传 true 会让模式切换
  // 时 15 分钟的 KDJ 等系列残留在 1 分钟 option 里（数据长度错位的混合态，
  // 用户看到「1分钟下 VOL/KDJ/RSI 还是15分数据」即此）
  setOption({
    animation: false,
    legend: { show: !isMin, data: legendData, top: 0, left: 58,
              textStyle: { fontSize: 9 }, itemWidth: 14, itemHeight: 8 },
    axisPointer: { animation: false, link: [{ xAxisIndex: "all" }] },
    tooltip: { trigger: "axis", confine: true, renderMode: "html",
               formatter: formatKlineTooltip,
               axisPointer: { type: "cross", snap: true },
               backgroundColor: "rgba(20,24,32,.96)", textStyle: { fontSize: 11 } },
    grid: grids, xAxis: xAxes, yAxis: yAxes,
    title: titles,
    dataZoom: [
      { type: "inside", xAxisIndex: Array.from({ length: nAxes }, (_, i) => i),
        start: isMin ? 0 : 35, end: 100, filterMode: "filter", throttle: 30,
        ...(previousZoom[0] ?? {}) },
      { type: "slider", xAxisIndex: Array.from({ length: nAxes }, (_, i) => i),
        bottom: 0, height: 12, filterMode: "filter", throttle: 30,
        ...(previousZoom[1] ?? {}) },
    ],
    series,
  }, false);
  recordFrontendTiming("chart.bond.full_update", performance.now() - renderStartedAt);
  recordFrontendGauge("chart.bond.bar_count", cd.times.length);
}

/** 尾部行情更新：只替换现有系列的数据，不重新计算网格、坐标轴、标记和支撑阻力布局。 */
function updateData() {
  const cd = props.chart;
  if (!cd?.times?.length) return;
  const updateStartedAt = performance.now();
  // 容器尚未完成初始化时必须保留完整 option，不能用局部 option 覆盖待渲染配置。
  // 首份数据晚于挂载到达时（首页 K 线快览先开卡片后取数）同理：坐标轴与系列尚未建立，
  // 局部更新会提交空 option，图表此后一直空白——必须走完整渲染。
  if (!chart.value || !renderedSeries.size) { render(); return; }
  const updates: Record<string, unknown>[] = [];
  const add = (name: string, data: unknown) => {
    if (renderedSeries.has(name)) updates.push({ name, data });
  };
  const isMin = (props.mode ?? "candle") === "minute";
  const closes = isMin ? cd.ohlc.map((o) => o[1]) : [];
  if (isMin) {
    add("价格", closes);
    add("均价", cd.vwap ?? []);
    // 需求1：分时图均线随尾部行情同步刷新（未渲染对应系列时 add 自动跳过）
    add("MA5", cd.ma?.ma5 ?? []);
    add("MA10", cd.ma?.ma10 ?? []);
    add("MA20", cd.ma?.ma20 ?? []);
  } else {
    // 只复制外层数组，避免逐根重建 OHLC 元组；新数组引用可触发 ECharts 数据 diff。
    add("K线", cd.ohlc.slice());
    if (cd.ma?.ma5) add("MA5", cd.ma.ma5);
    if (cd.ma?.ma10) add("MA10", cd.ma.ma10);
    if (cd.ma?.ma20) add("MA20", cd.ma.ma20);
  }
  add("VOL", cd.volume);
  if (renderedSeries.has("VMA5") || renderedSeries.has("VMA10")) {
    const nextLength = cd.volume.length;
    const updateLastAverage = (windowSize: number, cache: (number | null)[]) => {
      // 历史前缀发生变化或跳跃式增量时，安全回退全量计算。
      if (cache.length !== cachedVolumeLength || nextLength < cachedVolumeLength ||
          nextLength > cachedVolumeLength + 1) {
        return rollingAverage(cd.volume, windowSize);
      }
      if (!nextLength) return [];
      let sum = 0;
      const start = Math.max(0, nextLength - windowSize);
      for (let i = start; i < nextLength; i++) sum += cd.volume[i] ?? 0;
      const value = nextLength >= windowSize ? sum / windowSize : null;
      if (nextLength === cachedVolumeLength) cache[nextLength - 1] = value;
      else cache.push(value);
      return cache;
    };
    cachedVma5 = updateLastAverage(5, cachedVma5);
    cachedVma10 = updateLastAverage(10, cachedVma10);
    cachedVolumeLength = nextLength;
    add("VMA5", cachedVma5);
    add("VMA10", cachedVma10);
  }
  add("DIF", cd.macd?.dif ?? []);
  add("DEA", cd.macd?.dea ?? []);
  add("MACD", cd.macd?.hist ?? []);
  if (cd.kdj) {
    add("K", cd.kdj.k);
    add("D", cd.kdj.d);
    add("J", cd.kdj.j);
  }
  if (cd.rsi) add("RSI", cd.rsi);
  setOption({
    xAxis: Array.from({ length: axisCount }, () => ({ data: cd.times })),
    series: updates,
  }, true);
  recordFrontendTiming("chart.bond.tail_update", performance.now() - updateStartedAt);
  recordFrontendGauge("chart.bond.bar_count", cd.times.length);
}

// 全量版本或叠加配置变化时重建；仅 chart 引用变化（尾部增量）时更新系列数据。
watch(() => [props.chart, props.renderVersion, props.dataVersion, props.tradeMarks, props.swings, props.srLines, props.panels, props.mode],
  (next, previous) => {
    if (!previous) { render(); return; }
    const [nextChart, nextVersion, nextDataVersion, nextMarks, nextSwings, nextSr, nextPanels, nextMode] = next;
    const [oldChart, oldVersion, oldDataVersion, oldMarks, oldSwings, oldSr, oldPanels, oldMode] = previous;
    if (nextVersion !== oldVersion || nextMode !== oldMode) {
      // 切换证券/周期/图表模式：使用新数据集的默认视窗。
      render(false);
    } else if (nextMarks !== oldMarks || nextSr !== oldSr ||
               nextPanels !== oldPanels || nextSwings !== oldSwings) {
      // 叠加层或面板配置变化：重建必要 option，但保留用户当前缩放范围。
      render(true);
    } else if (nextChart !== oldChart || nextDataVersion !== oldDataVersion) {
      // 尾部行情变化：只更新已有系列，保留当前 dataZoom 状态。
      updateData();
    }
  });
onMounted(() => {
  init();
  render();
});

// 父页面可获取实例，用于与同周期的小图同步缩放范围。
defineExpose({ getChart: () => chart.value });
</script>

<template><div ref="el" style="width: 100%; height: 100%" /></template>
