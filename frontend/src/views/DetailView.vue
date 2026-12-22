<script setup lang="ts">
/** 图表详情（四图联动）：转债/正股/上证/创业板 2×2 + 信息卡 + 周期切换。
    数据源 /api/quad（并行抓取）；切换转债/周期/手动刷新触发全量加载。 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { apiGet } from "@/api/http";
import { useMarketStore } from "@/stores/market";
import { useECharts } from "@/composables/useECharts";
import { recordFrontendGauge, recordFrontendTiming } from "@/utils/performance";
import PctText from "@/components/PctText.vue";
import ConvertibleBondSelector from "@/components/ConvertibleBondSelector.vue";
import EastMoneyPanels from "@/components/EastMoneyPanels.vue";
import KLineChartPanel from "@/components/KLineChartPanel.vue";
import KLineMultiPanel from "@/components/KLineMultiPanel.vue";
import type { SRLine } from "@/components/EastMoneyPanels.vue";
import { useFavBonds } from "@/composables/useFavBonds";
import { alertColor } from "@/utils/alertKind";
import { findSwingsFromOhlc, paramsForPeriod,
         pickTopNSupportResistanceWithPeriod,
         type SwingPoint, type SupportResistance } from "@/utils/swing";

const route = useRoute();
const router = useRouter();   // 快捷下单浮层跳转交易页用
const market = useMarketStore();
type RunReplayData = {
  ok: boolean; run_id?: string; code: string; day: string; timeframe?: string; fill_count?: number; provenance?: Record<string, unknown>;
  times: string[]; ohlc: number[][]; volume: number[];
  indicators: { ma5: (number|null)[]; ma10: (number|null)[]; ma20: (number|null)[];
    dif: number[]; dea: number[]; hist: number[]; kdj_k: number[]; kdj_d: number[];
    kdj_j: number[]; rsi: (number|null)[] };
  trades: { entry_time: string; exit_time: string; entry_price: number;
    exit_price: number; ret: number }[];
  marks?: { time: string; price: number; kind: string; text: string }[];
};
const runReplay = ref<RunReplayData | null>(null);
const runReplayLoading = ref(false);
const runReplayError = ref("");
const isRunReplay = computed(() => String(route.query.source || "") === "run-ledger-replay");
const isStrategySetReplay = computed(() => String(route.query.source || "") === "strategy-set-replay");
const isBacktestReplay = computed(() => String(route.query.source || "") === "backtest-replay");
const isV2BacktestReplay = computed(() => String(route.query.source || "") === "v2-backtest-replay");
const isAnyReplay = computed(() => isRunReplay.value || isStrategySetReplay.value || isBacktestReplay.value || isV2BacktestReplay.value);
let runReplayRequest = 0;
async function loadRunReplay() {
  if (!isAnyReplay.value) { runReplay.value = null; runReplayError.value = ""; return; }
  const runId = String(route.query.run_id || "");
  const replayCode = String(route.query.code || "");
  const day = String(route.query.day || "");
  const strategyId = String(route.query.strategy_id || "");
  const version = Number(route.query.version || 0);
  if ((!isRunReplay.value && !isBacktestReplay.value && !isV2BacktestReplay.value && (!strategyId || !Number.isInteger(version) || version < 1)) ||
      ((isRunReplay.value || isV2BacktestReplay.value) && !runId) || !/^\d{6}$/.test(replayCode) ||
      (!isBacktestReplay.value && !isV2BacktestReplay.value && !/^\d{4}-\d{2}-\d{2}$/.test(day)) ||
      ((isBacktestReplay.value || isV2BacktestReplay.value) && !/^\d{4}-\d{2}-\d{2}$/.test(String(route.query.start_day || ""))) ||
      (isV2BacktestReplay.value && (!Number.isFinite(Date.parse(String(route.query.start_at || ""))) ||
        !Number.isFinite(Date.parse(String(route.query.end_at || ""))) ||
        Date.parse(String(route.query.start_at || "")) >= Date.parse(String(route.query.end_at || ""))))) {
    runReplay.value = null;
    runReplayError.value = "复盘参数不完整：需要来源记录、债券代码和有效交易日期";
    return;
  }
  const request = ++runReplayRequest;
  runReplayLoading.value = true;
  runReplayError.value = "";
  try {
    let result: RunReplayData;
    if (isRunReplay.value) {
      result = await apiGet<RunReplayData>(
        `/api/strategy/runs/${encodeURIComponent(runId)}/replay-kline?code=${encodeURIComponent(replayCode)}&day=${encodeURIComponent(day)}`);
    } else if (isV2BacktestReplay.value) {
      const params = new URLSearchParams({
        code: replayCode,
        start_at: String(route.query.start_at || ""),
        end_at: String(route.query.end_at || ""),
      });
      result = await apiGet<RunReplayData>(
        `/api/v2/strategy/backtests/runs/${encodeURIComponent(runId)}/replay-kline?${params.toString()}`);
    } else if (isStrategySetReplay.value) {
      result = await apiGet<RunReplayData>(
        `/api/strategy/sets/kline?code=${encodeURIComponent(replayCode)}&day=${encodeURIComponent(day)}&strategy_id=${encodeURIComponent(strategyId)}&version=${version}&source=${encodeURIComponent(String(route.query.ledger_source || "paper"))}`);
    } else {
      const params = new URLSearchParams({
        code: replayCode, start_day: String(route.query.start_day || ""),
        end_day: String(route.query.end_day || route.query.start_day || ""),
        entry_time: String(route.query.entry_time || ""),
        exit_time: String(route.query.exit_time || ""),
        entry_price: String(route.query.entry_price || 0),
        exit_price: String(route.query.exit_price || 0),
      });
      result = await apiGet<RunReplayData>(`/api/backtest/replay-kline?${params.toString()}`);
    }
    if (request === runReplayRequest) runReplay.value = result;
  } catch (error: any) {
    if (request === runReplayRequest) {
      runReplay.value = null;
      runReplayError.value = error?.message || String(error);
    }
  } finally {
    if (request === runReplayRequest) runReplayLoading.value = false;
  }
}
const code = ref(String(route.query.code || market.currentBond || "118062"));
const period = ref(String(route.query.period || market.currentPeriod || "15"));
const chartEngine = ref<"echarts" | "kline">((() => {
  try { return localStorage.getItem("bond_chart_engine") === "kline" ? "kline" : "echarts"; }
  catch { return "echarts"; }
})());
watch(chartEngine, (value) => {
  try { localStorage.setItem("bond_chart_engine", value); } catch { /* 隐私模式忽略 */ }
});
const loading = ref(false);
const err = ref("");

interface ChartData {
  times: string[]; timestamps?: number[]; ohlc: number[][]; volume: number[];
  macd: { dif: number[]; dea: number[]; hist: number[] };
  marks?: { i: number; type: string; text: string }[];
  rsi?: (number | null)[];
  kdj?: { k: number[]; d: number[]; j: number[] };
  ma?: { ma5?: number[]; ma10?: number[]; ma20?: number[] };
  vwap?: (number | null)[];
}
interface Attribution {
  ok: boolean;
  corr_stock: number | null;
  corr_index: number | null;
  dominant: "stock" | "index" | "both" | null;
  n_days: number;
  as_of: string | null;
  reason?: string | null;
}
interface QuadResp {
  info: { bond_name: string | null; stock_code: string | null; stock_name: string | null;
          premium: number | null; convert_value: number | null; convert_price: number | null;
          stock_chg: number | null; stock_price: number | null;
          bond_chg: number | null; bond_price: number | null;
          sector: string | null; sector_chg5: number | null; attribution?: Attribution };
  charts: Record<string, ChartData>;
  errors: Record<string, string>;
  market: Record<string, number | null>;
  trading: boolean;
}
const quad = ref<QuadResp | null>(null);

interface BondRiskResult {
  score: number | null;
  level: string;
  coverage: number;
  missing_fields: string[];
  factors: { name: string; score: number; max_score: number; severity: string; detail: string }[];
  warnings: string[];
  as_of: string;
  lifecycle?: {
    status: "blocked" | "review_required" | "clear";
    block_buy: boolean;
    block_sell: boolean;
    coverage: number;
    missing_fields: string[];
    blockers: string[];
    alerts: { level: string; code: string; message: string }[];
  };
}
const bondRisk = ref<BondRiskResult | null>(null);
const riskLoading = ref(false);
let riskRequestSeq = 0;
async function loadBondRisk() {
  const requestCode = code.value;
  const requestId = ++riskRequestSeq;
  bondRisk.value = null; // 切换证券时先清空旧风险画像，避免短暂显示上一只券的评分。
  riskLoading.value = true;
  try {
    const payload = await apiGet<{ risk: BondRiskResult; lifecycle?: BondRiskResult["lifecycle"] }>(`/api/bond_risk?code=${requestCode}`);
    if (requestId === riskRequestSeq && requestCode === code.value) {
      bondRisk.value = { ...payload.risk, lifecycle: payload.lifecycle };
    }
  } catch {
    if (requestId === riskRequestSeq) bondRisk.value = null;
  } finally {
    if (requestId === riskRequestSeq) riskLoading.value = false;
  }
}

// 只有全量证券/周期数据集切换时递增；尾部行情更新不改变该版本。
const chartRenderVersion = ref(0);
// 尾部数据版本：仅通知图表组件更新数据，不触发全量 option 重建。
const chartDataVersion = ref(0);

// ---- 10 秒增量刷新（用户 2026-11-17）：/api/quad_tail 只回每图最后一根K线+现价 ----
/** quad_tail 单图增量（chart_tail 口径；ma/vwap 为末值标量）。 */
interface TailChart {
  time: string; timestamp?: number; ohlc: number[]; volume: number;
  macd: { dif: number; dea: number; hist: number };
  rsi: number | null; kdj_last?: number[];
  ma5?: number; ma10?: number; ma20?: number; vwap?: number | null;
}
interface TailResp {
  info: { bond_price: number | null; bond_chg: number | null;
          stock_price: number | null; stock_chg: number | null };
  charts: Record<string, TailChart | null>;
  trading: boolean;
}

/** 把增量末根合并进已有图数据；数据版本通知主图只更新 series，不重建图表布局：
 *  时间相同 → 覆盖末根（进行中 bar 持续刷新）；时间更新 → 追加一根；更旧 → 忽略。
 *  追加时缺值沿用旧末值，保证各指标数组与 times 等长。 */
function mergeTailIntoChart(cd: ChartData | undefined, tail: TailChart): boolean {
  if (!cd?.times?.length || !tail?.time) return false;
  const last = cd.times.length - 1;
  const currentTimestamp = cd.timestamps?.[last];
  const sameBar = tail.timestamp != null && currentTimestamp != null
    ? tail.timestamp === currentTimestamp : tail.time === cd.times[last];
  if (sameBar) {
    const sameArray = (current: number[] | undefined, incoming: number[] | undefined) =>
      (!current && !incoming) || (!!current && !!incoming && current.length === incoming.length &&
        current.every((value, index) => Object.is(value, incoming[index])));
    const unchanged =
      cd.times[last] === tail.time &&
      (tail.timestamp == null || currentTimestamp === tail.timestamp) &&
      sameArray(cd.ohlc[last], tail.ohlc) &&
      Object.is(cd.volume[last], tail.volume) &&
      Object.is(cd.macd?.dif[last], tail.macd.dif) &&
      Object.is(cd.macd?.dea[last], tail.macd.dea) &&
      Object.is(cd.macd?.hist[last], tail.macd.hist) &&
      (tail.rsi == null || Object.is(cd.rsi?.[last] ?? null, tail.rsi)) &&
      (!tail.kdj_last || (Object.is(cd.kdj?.k[last], tail.kdj_last[0]) &&
        Object.is(cd.kdj?.d[last], tail.kdj_last[1]) &&
        Object.is(cd.kdj?.j[last], tail.kdj_last[2]))) &&
      (tail.ma5 == null || Object.is(cd.ma?.ma5?.[last], tail.ma5)) &&
      (tail.ma10 == null || Object.is(cd.ma?.ma10?.[last], tail.ma10)) &&
      (tail.ma20 == null || Object.is(cd.ma?.ma20?.[last], tail.ma20)) &&
      (tail.vwap == null || Object.is(cd.vwap?.[last] ?? null, tail.vwap));
    if (unchanged) return false; // 相同 Bar 没有变化，不通知 Vue、不触发 setOption。
    if (tail.timestamp != null && cd.timestamps) cd.timestamps[last] = tail.timestamp;
    cd.ohlc[last] = tail.ohlc;
    cd.volume[last] = tail.volume;
    if (cd.macd) {
      cd.macd.dif[last] = tail.macd.dif;
      cd.macd.dea[last] = tail.macd.dea;
      cd.macd.hist[last] = tail.macd.hist;
    }
    if (cd.rsi && tail.rsi != null) cd.rsi[last] = tail.rsi;
    if (cd.kdj && tail.kdj_last) {
      cd.kdj.k[last] = tail.kdj_last[0];
      cd.kdj.d[last] = tail.kdj_last[1];
      cd.kdj.j[last] = tail.kdj_last[2];
    }
    if (cd.ma?.ma5 && tail.ma5 != null) cd.ma.ma5[last] = tail.ma5;
    if (cd.ma?.ma10 && tail.ma10 != null) cd.ma.ma10[last] = tail.ma10;
    if (cd.ma?.ma20 && tail.ma20 != null) cd.ma.ma20[last] = tail.ma20;
    if (cd.vwap && tail.vwap != null) cd.vwap[last] = tail.vwap;
    return true;
  }
  const isNewer = tail.timestamp != null && currentTimestamp != null
    ? tail.timestamp > currentTimestamp : tail.time > cd.times[last];
  if (isNewer) {
    cd.times.push(tail.time);
    if (tail.timestamp != null && cd.timestamps) cd.timestamps.push(tail.timestamp);
    cd.ohlc.push(tail.ohlc);
    cd.volume.push(tail.volume);
    cd.macd?.dif.push(tail.macd.dif);
    cd.macd?.dea.push(tail.macd.dea);
    cd.macd?.hist.push(tail.macd.hist);
    cd.rsi?.push(tail.rsi ?? cd.rsi[last] ?? null);
    cd.kdj?.k.push(tail.kdj_last?.[0] ?? cd.kdj.k[last]);
    cd.kdj?.d.push(tail.kdj_last?.[1] ?? cd.kdj.d[last]);
    cd.kdj?.j.push(tail.kdj_last?.[2] ?? cd.kdj.j[last]);
    cd.ma?.ma5?.push(tail.ma5 ?? cd.ma.ma5[last]);
    cd.ma?.ma10?.push(tail.ma10 ?? cd.ma.ma10[last]);
    cd.ma?.ma20?.push(tail.ma20 ?? cd.ma.ma20[last]);
    cd.vwap?.push(tail.vwap ?? cd.vwap[last] ?? null);
    return true;
  }
  return false;   // 更旧的时间：服务端跨周期重采样边界，忽略
}

/** 增量刷新轮次：每 30 轮（约 5 分钟）做一次全量 loadQuad，
 *  重算信号标记/峰谷/支撑阻力，避免长期增量漂移。 */
let tailRounds = 0;
let riskRefreshRounds = 0;
let quadRequestSeq = 0;
let tailRequestSeq = 0;
const subChartRequestSeq: Record<MiniKind, number> = { stock: 0, sh: 0, cyb: 0 };
let tailInFlight = false;

async function loadTail() {
  if (!quad.value || loading.value || tailInFlight) return;
  const refreshStartedAt = performance.now();
  let refreshFailed = false;
  const requestCode = code.value;
  const requestPeriod = period.value;
  const requestQuadSeq = quadRequestSeq;
  const requestId = ++tailRequestSeq;
  tailInFlight = true;
  try {
    const t = await apiGet<TailResp>(`/api/quad_tail?code=${requestCode}&period=${requestPeriod}`);
    if (requestId !== tailRequestSeq || requestQuadSeq !== quadRequestSeq ||
        requestCode !== code.value || requestPeriod !== period.value) return;
    const q = quad.value;
    if (!q) return;
    if (t.info.bond_price != null) q.info.bond_price = t.info.bond_price;
    if (t.info.bond_chg != null) q.info.bond_chg = t.info.bond_chg;
    if (t.info.stock_price != null) q.info.stock_price = t.info.stock_price;
    if (t.info.stock_chg != null) q.info.stock_chg = t.info.stock_chg;
    // 主图与跟随主图的小图增量合并；记录真正变化的小图，独立周期不参与刷新。
    const miniChanged = new Set<MiniKind>();
    let bondChanged = false;
    (["bond", "sh", "cyb"] as const).forEach((k) => {
      const current = q.charts[k];
      if (t.charts?.[k] && mergeTailIntoChart(current, t.charts[k]!)) {
        if (k === "bond") bondChanged = true;
        else miniChanged.add(k);
      }
    });
    if (miniPeriodSel.value.stock == null && t.charts?.stock) {
      const current = q.charts.stock;
      if (mergeTailIntoChart(current, t.charts.stock)) {
        miniChanged.add("stock");
      }
    }
    if (bondChanged) chartDataVersion.value++;
    // 仅刷新数据确实变化且跟随主周期的小图；独立周期图不应被无关轮询重绘。
    // 尾部刷新保留各小图自己的缩放范围，避免每 10 秒跳回默认视窗。
    (["stock", "sh", "cyb"] as MiniKind[]).forEach((k) => {
      if (miniChanged.has(k) && miniPeriodSel.value[k] == null) {
        updateMiniData(kindChart(k), q.charts[k]);
      }
    });
    if (++riskRefreshRounds % 6 === 0) void loadBondRisk(); // 风险画像每分钟随最新行情更新
    if (++tailRounds % 30 === 0) void loadQuad();
  } catch {
    refreshFailed = true;
    /* 增量失败静默：下一轮重试，周期性全量兜底 */
  } finally {
    recordFrontendTiming("refresh.tail_total", performance.now() - refreshStartedAt, refreshFailed);
    if (requestId === tailRequestSeq) tailInFlight = false;
  }
}

const stockEl = ref<HTMLDivElement>();
const shEl = ref<HTMLDivElement>();
const cybEl = ref<HTMLDivElement>();
/** O(n) 滚动均线：避免每根 K 线重复 slice/reduce 的 O(n²) 计算。 */
function movingAverage(values: number[], windowSize: number): (number | null)[] {
  const out: (number | null)[] = new Array(values.length).fill(null);
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    const value = values[i];
    sum += Number.isFinite(value) ? value : 0;
    if (i >= windowSize) {
      const expired = values[i - windowSize];
      sum -= Number.isFinite(expired) ? expired : 0;
    }
    if (i >= windowSize - 1) out[i] = sum / windowSize;
  }
  return out;
}

const stockChart = useECharts(stockEl, "chart.mini.stock");
const shChart = useECharts(shEl, "chart.mini.sh");
const cybChart = useECharts(cybEl, "chart.mini.cyb");
const bondPanelsRef = ref<InstanceType<typeof EastMoneyPanels> | null>(null);
const bondKlineRef = ref<InstanceType<typeof KLineChartPanel> | null>(null);

type ZoomChart = {
  on: (event: "datazoom" | "updateAxisPointer", handler: (payload: {
    start?: number; end?: number; batch?: { start?: number; end?: number }[];
    axesInfo?: { value?: string | number }[];
  }) => void) => void;
  dispatchAction: (payload: Record<string, unknown>, options?: { silent?: boolean }) => void;
};
const zoomSyncBound = new WeakSet<object>();
let crosshairSyncing = false;
const bondHistory = {
  cursor: null as number | null,
  hasMore: true,
  loading: false,
  requestSeq: 0,
};

const miniHistory: Record<MiniKind, { cursor: number | null; hasMore: boolean; loading: boolean; requestSeq: number }> = {
  stock: { cursor: null, hasMore: true, loading: false, requestSeq: 0 },
  sh: { cursor: null, hasMore: true, loading: false, requestSeq: 0 },
  cyb: { cursor: null, hasMore: true, loading: false, requestSeq: 0 },
};

/** 小图历史游标分页：仅在左边界附近触发，前插数据并保持用户当前视野。 */
async function loadOlderMiniBars(kind: MiniKind, chart: ZoomChart, range: { start?: number; end?: number }) {
  const state = miniHistory[kind];
  const cd = miniData(kind);
  if (!cd?.times?.length || state.loading || !state.hasMore ||
      (typeof range.start === "number" && range.start > 2)) return;
  const cursor = state.cursor ?? cd.timestamps?.[0] ?? null;
  if (!cursor) { state.hasMore = false; return; }
  const requestBond = code.value;
  const requestPeriod = miniPeriod(kind);
  const requestId = ++state.requestSeq;
  const startedAt = performance.now();
  const oldCount = cd.times.length;
  state.loading = true;
  try {
    const stockCode = kind === "stock" ? (quad.value?.info?.stock_code || "") : "";
    const pathCode = kind === "stock" ? stockCode : (kind === "sh" ? "000001" : "399006");
    if (!pathCode) { state.hasMore = false; return; }
    const result = await apiGet<{ chart: ChartData | null; has_more: boolean; next_before: number | null }>(
      `/api/chart/${kind}/${encodeURIComponent(pathCode)}/kline/history?period=${encodeURIComponent(requestPeriod)}&before=${cursor}&limit=500`);
    if (requestId !== state.requestSeq || requestBond !== code.value ||
        requestPeriod !== miniPeriod(kind) || miniData(kind) !== cd) return;
    const older = result.chart;
    if (!older?.times?.length || !older.timestamps?.length) {
      state.hasMore = false;
      return;
    }
    const firstCurrent = cd.timestamps?.[0] ?? cursor;
    const indices = older.timestamps.map((ts, i) => ({ ts, i })).filter(item => item.ts < firstCurrent).map(item => item.i);
    if (!indices.length) { state.hasMore = false; return; }
    const pick = <T,>(values: T[] | undefined): T[] =>
      values ? indices.map(i => values[i]).filter((v): v is T => v !== undefined) : [];
    const prepend = <T,>(oldValues: T[], newValues: T[]) => [...newValues, ...oldValues];
    const added = indices.length;
    cd.times = prepend(cd.times, pick(older.times));
    cd.timestamps = prepend(cd.timestamps || [], pick(older.timestamps));
    cd.ohlc = prepend(cd.ohlc, pick(older.ohlc));
    cd.volume = prepend(cd.volume, pick(older.volume));
    cd.macd = {
      dif: prepend(cd.macd.dif, pick(older.macd?.dif)),
      dea: prepend(cd.macd.dea, pick(older.macd?.dea)),
      hist: prepend(cd.macd.hist, pick(older.macd?.hist)),
    };
    if (cd.rsi && older.rsi) cd.rsi = prepend(cd.rsi, pick(older.rsi));
    if (cd.kdj && older.kdj) cd.kdj = {
      k: prepend(cd.kdj.k, pick(older.kdj.k)),
      d: prepend(cd.kdj.d, pick(older.kdj.d)),
      j: prepend(cd.kdj.j, pick(older.kdj.j)),
    };
    if (cd.ma && older.ma) cd.ma = {
      ma5: cd.ma.ma5 && older.ma.ma5 ? prepend(cd.ma.ma5, pick(older.ma.ma5)) : cd.ma.ma5,
      ma10: cd.ma.ma10 && older.ma.ma10 ? prepend(cd.ma.ma10, pick(older.ma.ma10)) : cd.ma.ma10,
      ma20: cd.ma.ma20 && older.ma.ma20 ? prepend(cd.ma.ma20, pick(older.ma.ma20)) : cd.ma.ma20,
    };
    if (cd.vwap && older.vwap) cd.vwap = prepend(cd.vwap, pick(older.vwap));
    state.cursor = older.timestamps[indices[0]];
    state.hasMore = Boolean(result.has_more);
    renderOne(kindChart(kind), cd, true, false, false, undefined, undefined, true);
    await nextTick();
    const startPct = typeof range.start === "number" ? range.start : 0;
    const endPct = typeof range.end === "number" ? range.end : 100;
    const newCount = cd.times.length;
    const nextStart = Math.max(0, Math.min(100, (added + oldCount * startPct / 100) / newCount * 100));
    const nextEnd = Math.max(nextStart, Math.min(100, (added + oldCount * endPct / 100) / newCount * 100));
    [0, 1].forEach(dataZoomIndex => chart.dispatchAction({
      type: "dataZoom", dataZoomIndex, start: nextStart, end: nextEnd,
    }, { silent: true }));
    recordFrontendTiming(`chart.echarts.history_page.${kind}`, performance.now() - startedAt);
    recordFrontendGauge(`chart.echarts.history_page_bars.${kind}`, added);
  } catch {
    recordFrontendTiming(`chart.echarts.history_page.${kind}`, performance.now() - startedAt, true);
  } finally {
    if (requestId === state.requestSeq) state.loading = false;
  }
}

async function loadOlderBondBars(chart: ZoomChart, range: { start?: number; end?: number }) {
  const cd = quad.value?.charts?.bond;
  if (!cd?.times?.length || bondHistory.loading || !bondHistory.hasMore ||
      (typeof range.start === "number" && range.start > 2)) return;
  const cursor = bondHistory.cursor ?? cd.timestamps?.[0] ?? null;
  if (!cursor) { bondHistory.hasMore = false; return; }

  const requestCode = code.value;
  const requestPeriod = period.value;
  const requestId = ++bondHistory.requestSeq;
  const oldCount = cd.times.length;
  const startedAt = performance.now();
  bondHistory.loading = true;
  try {
    const result = await apiGet<{
      chart: ChartData | null; has_more: boolean; next_before: number | null;
    }>(`/api/bond/${encodeURIComponent(requestCode)}/kline/history?period=${encodeURIComponent(requestPeriod)}&before=${cursor}&limit=500`);
    if (requestId !== bondHistory.requestSeq || requestCode !== code.value ||
        requestPeriod !== period.value || !quad.value || quad.value.charts.bond !== cd) return;

    const older = result.chart;
    if (!older?.times?.length || !older.timestamps?.length) {
      bondHistory.hasMore = false;
      return;
    }
    const firstCurrent = cd.timestamps?.[0] ?? cursor;
    const keep = older.timestamps.map((ts, i) => ({ ts, i })).filter(item => item.ts < firstCurrent);
    if (!keep.length) {
      bondHistory.hasMore = false;
      return;
    }
    const indices = keep.map(item => item.i);
    const pick = <T,>(values: T[] | undefined): T[] =>
      values ? indices.map(i => values[i]).filter((v): v is T => v !== undefined) : [];
    const prepend = <T,>(oldValues: T[], newValues: T[]) => [...newValues, ...oldValues];

    const added = indices.length;
    cd.times = prepend(cd.times, pick(older.times));
    cd.timestamps = prepend(cd.timestamps || [], pick(older.timestamps));
    cd.ohlc = prepend(cd.ohlc, pick(older.ohlc));
    cd.volume = prepend(cd.volume, pick(older.volume));
    cd.macd = {
      dif: prepend(cd.macd.dif, pick(older.macd?.dif)),
      dea: prepend(cd.macd.dea, pick(older.macd?.dea)),
      hist: prepend(cd.macd.hist, pick(older.macd?.hist)),
    };
    if (cd.rsi && older.rsi) cd.rsi = prepend(cd.rsi, pick(older.rsi));
    if (cd.kdj && older.kdj) {
      cd.kdj = {
        k: prepend(cd.kdj.k, pick(older.kdj.k)),
        d: prepend(cd.kdj.d, pick(older.kdj.d)),
        j: prepend(cd.kdj.j, pick(older.kdj.j)),
      };
    }
    if (cd.ma && older.ma) {
      cd.ma = {
        ma5: cd.ma.ma5 && older.ma.ma5 ? prepend(cd.ma.ma5, pick(older.ma.ma5)) : cd.ma.ma5,
        ma10: cd.ma.ma10 && older.ma.ma10 ? prepend(cd.ma.ma10, pick(older.ma.ma10)) : cd.ma.ma10,
        ma20: cd.ma.ma20 && older.ma.ma20 ? prepend(cd.ma.ma20, pick(older.ma.ma20)) : cd.ma.ma20,
      };
    }
    if (cd.vwap && older.vwap) cd.vwap = prepend(cd.vwap, pick(older.vwap));
    if (cd.marks) {
      const olderMarks = pick(older.marks).map(mark => ({ ...mark }));
      cd.marks = [
        ...olderMarks,
        ...cd.marks.map(mark => ({ ...mark, i: mark.i + added })),
      ];
    } else if (older.marks) {
      cd.marks = pick(older.marks).map(mark => ({ ...mark }));
    }

    bondHistory.cursor = keep[0].ts;
    bondHistory.hasMore = Boolean(result.has_more);
    if (showSwings.value) {
      bondSwings.value = findSwingsFromOhlc(cd.ohlc, paramsForPeriod(requestPeriod));
    }
    chartRenderVersion.value++;
    await nextTick();

    // 数据前插后，按新增Bar数修正 dataZoom 百分比，使用户视野保持在原来的K线上。
    const startPct = typeof range.start === "number" ? range.start : 0;
    const endPct = typeof range.end === "number" ? range.end : 100;
    const newCount = cd.times.length;
    const nextStart = Math.max(0, Math.min(100, (added + oldCount * startPct / 100) / newCount * 100));
    const nextEnd = Math.max(nextStart, Math.min(100, (added + oldCount * endPct / 100) / newCount * 100));
    [0, 1].forEach(dataZoomIndex => chart.dispatchAction({
      type: "dataZoom", dataZoomIndex, start: nextStart, end: nextEnd,
    }, { silent: true }));
    recordFrontendTiming("chart.echarts.history_page", performance.now() - startedAt);
    recordFrontendGauge("chart.echarts.history_page_bars", added);
  } catch {
    // 失败不清除旧图、不推进游标，用户再次拖到左侧时可以重试。
    recordFrontendTiming("chart.echarts.history_page", performance.now() - startedAt, true);
  } finally {
    if (requestId === bondHistory.requestSeq) bondHistory.loading = false;
  }
}

/** 同步主图与跟随主周期的小图缩放范围；独立周期图不参与，避免跨周期错位。 */
function bindZoomSync() {
  const entries: { kind: MiniKind | "bond"; chart: ZoomChart }[] = [];
  const bond = bondPanelsRef.value?.getChart() as ZoomChart | null | undefined;
  if (bond) entries.push({ kind: "bond", chart: bond });
  (["stock", "sh", "cyb"] as MiniKind[]).forEach((kind) => {
    const instance = kindChart(kind).chart.value as ZoomChart | null;
    if (instance) entries.push({ kind, chart: instance });
  });
  entries.forEach(({ kind, chart }) => {
    if (zoomSyncBound.has(chart as object)) return;
    zoomSyncBound.add(chart as object);
    chart.on("datazoom", (payload) => {
      if (kind !== "bond" && miniPeriodSel.value[kind] != null) return;
      const range = payload.batch?.[0] ?? payload;
      if (typeof range.start !== "number" || typeof range.end !== "number") return;
      if (kind === "bond" && range.start <= 2) void loadOlderBondBars(chart, range);
      if (kind !== "bond" && range.start <= 2) void loadOlderMiniBars(kind, chart, range);
      entries.forEach((target) => {
        if (target.chart === chart) return;
        if (target.kind !== "bond" && miniPeriodSel.value[target.kind] != null) return;
        // silent 防止目标图反向触发，避免多个图表间形成事件循环。
        [0, 1].forEach((dataZoomIndex) => target.chart.dispatchAction({
          type: "dataZoom", dataZoomIndex, start: range.start, end: range.end,
        }, { silent: true }));
      });
      // KLineChart 作为主图时，也把跟随周期的小图缩放范围反向同步到主图。
      if (chartEngine.value === "kline" && kind !== "bond") {
        bondKlineRef.value?.syncVisibleRange({ start: range.start, end: range.end });
      }
    });
    chart.on("updateAxisPointer", (payload) => {
      if (crosshairSyncing || (kind !== "bond" && miniPeriodSel.value[kind] != null)) return;
      const axisValue = payload.axesInfo?.[0]?.value;
      if (axisValue == null) {
        crosshairSyncing = true;
        syncEchartsCrosshair(null, chart);
        requestAnimationFrame(() => { crosshairSyncing = false; });
        return;
      }
      const sourceData = kind === "bond" ? quad.value?.charts?.bond : miniData(kind);
      if (!sourceData?.times?.length) return;
      let index = sourceData.times.indexOf(String(axisValue));
      if (index < 0 && typeof axisValue === "number" &&
          Number.isInteger(axisValue) && axisValue >= 0 && axisValue < sourceData.times.length) {
        index = axisValue;
      }
      const timestamp = index >= 0 ? sourceData.timestamps?.[index] : undefined;
      if (timestamp == null) return;
      crosshairSyncing = true;
      if (chartEngine.value === "kline") bondKlineRef.value?.syncCrosshair(timestamp);
      syncEchartsCrosshair(timestamp, chart);
      requestAnimationFrame(() => { crosshairSyncing = false; });
    });
  });
}

/** ECharts 图表之间按时间戳同步十字光标；不依赖不同标的的 bar 索引相同。 */
function syncEchartsCrosshair(timestamp: number | null, sourceChart?: ZoomChart) {
  const bondChart = chartEngine.value === "echarts"
    ? bondPanelsRef.value?.getChart() as ZoomChart | null | undefined : null;
  const bondData = quad.value?.charts?.bond;
  if (bondChart && bondChart !== sourceChart && bondData?.timestamps?.length) {
    const index = timestamp == null ? -1 : bondData.timestamps.indexOf(timestamp);
    if (index >= 0) bondChart.dispatchAction({ type: "showTip", seriesIndex: 0, dataIndex: index });
    else bondChart.dispatchAction({ type: "hideTip" });
  }
  (["stock", "sh", "cyb"] as MiniKind[]).forEach((kind) => {
    if (miniPeriodSel.value[kind] != null) return;
    const data = miniData(kind);
    const instance = kindChart(kind).chart.value as ZoomChart | null;
    if (!instance || instance === sourceChart || !data?.timestamps?.length) return;
    const index = timestamp == null ? -1 : data.timestamps.indexOf(timestamp);
    if (index >= 0) instance.dispatchAction({ type: "showTip", seriesIndex: 0, dataIndex: index });
    else instance.dispatchAction({ type: "hideTip" });
  });
}

/** KLineChart 主图十字光标事件桥接到 ECharts 图表。 */
function syncMiniCrosshair(timestamp: number | null) {
  syncEchartsCrosshair(timestamp);
}

/** KLineChart 主图十字光标事件桥接到三个同周期 ECharts 小图。 */
function onKlineCrosshairChange(timestamp: number | null) {
  if (crosshairSyncing) return;
  crosshairSyncing = true;
  syncMiniCrosshair(timestamp);
  requestAnimationFrame(() => { crosshairSyncing = false; });
}

/** KLineChart 主图可见范围变化：同步到所有跟随主周期的小图。 */
function onKlineVisibleRangeChange(range: { start: number; end: number }) {
  (["stock", "sh", "cyb"] as MiniKind[]).forEach((kind) => {
    if (miniPeriodSel.value[kind] != null) return;
    const instance = kindChart(kind).chart.value as ZoomChart | null;
    if (!instance) return;
    [0, 1].forEach((dataZoomIndex) => instance.dispatchAction({
      type: "dataZoom", dataZoomIndex, start: range.start, end: range.end,
    }, { silent: true }));
  });
}

// ---- 小图独立周期（用户 2026-11-17）：默认与主图周期同步，可独立切换 ----
type MiniKind = "stock" | "sh" | "cyb";
const miniPeriodSel = ref<Record<MiniKind, string | null>>({ stock: null, sh: null, cyb: null });
const subCharts = ref<Record<MiniKind, ChartData | undefined>>({ stock: undefined, sh: undefined, cyb: undefined });

/** 小图实际生效周期：null=跟随主图。 */
function miniPeriod(kind: MiniKind): string {
  return miniPeriodSel.value[kind] ?? period.value;
}
/** 独立周期的小图拉 /api/sub_chart；跟随主图的直接用 quad 数据（随主图刷新）。 */
async function loadSubChart(kind: MiniKind) {
  const requestId = ++subChartRequestSeq[kind];
  if (miniPeriodSel.value[kind] == null) {   // 切回跟随：清独立缓存
    subCharts.value[kind] = undefined;
    return;
  }
  const requestPeriod = miniPeriod(kind);
  const requestBond = code.value;
  const stockCode = kind === "stock" ? (quad.value?.info?.stock_code || "") : "";
  try {
    const qs = new URLSearchParams({ kind, period: requestPeriod });
    if (stockCode) qs.set("code", stockCode);
    const result = await apiGet<ChartData>(`/api/sub_chart?${qs}`);
    if (requestId !== subChartRequestSeq[kind] || requestBond !== code.value ||
        requestPeriod !== miniPeriod(kind) || miniPeriodSel.value[kind] == null) return;
    subCharts.value[kind] = result;
    miniHistory[kind].cursor = result.timestamps?.[0] ?? null;
    miniHistory[kind].hasMore = Boolean(miniHistory[kind].cursor);
    miniHistory[kind].loading = false;
  } catch { /* 小图独立拉取失败保留旧数据 */ }
}
watch(miniPeriodSel, (v) => {
  (["stock", "sh", "cyb"] as MiniKind[]).forEach((k) => {
    if (v[k] != null) void loadSubChart(k);
    else renderOne(kindChart(k), quad.value?.charts?.[k], true, false, false);   // 切回跟随重渲
  });
}, { deep: true });
watch(period, () => {
  // 主图周期变化：跟随的小图随 quad 自动更新；独立的重拉（正股/指数与主图周期无关）
  (["stock", "sh", "cyb"] as MiniKind[]).forEach((k) => {
    if (miniPeriodSel.value[k] != null) void loadSubChart(k);
  });
});
/** 小图 kind → chart 实例（渲染辅助）。 */
function kindChart(kind: MiniKind) {
  return kind === "stock" ? stockChart : kind === "sh" ? shChart : cybChart;
}
/** 小图渲染数据源：独立周期用 subCharts，跟随主图用 quad.charts。 */
function miniData(kind: MiniKind): ChartData | undefined {
  return miniPeriodSel.value[kind] != null
    ? (subCharts.value[kind] ?? quad.value?.charts?.[kind])
    : quad.value?.charts?.[kind];
}

const periods = [
  { v: "1", label: "1分" }, { v: "5", label: "5分" }, { v: "15", label: "15分" },
  { v: "30", label: "30分" }, { v: "60", label: "60分" },
  { v: "daily", label: "日线" }, { v: "weekly", label: "周线" },
];

// KLineChart 键盘操作仅在主图容器获得焦点后生效，避免抢占输入框/下拉框的方向键。
const bondChartWrapRef = ref<HTMLDivElement | null>(null);

function focusBondChart(event: PointerEvent) {
  const target = event.target as HTMLElement | null;
  if (target?.closest("button, input, textarea, select, [contenteditable='true']")) return;
  bondChartWrapRef.value?.focus({ preventScroll: true });
}

function handleBondChartKeydown(event: KeyboardEvent) {
  if (chartEngine.value !== "kline") return;
  const target = event.target as HTMLElement | null;
  if (target?.closest("input, textarea, select, button, [contenteditable='true'], .el-select")) return;

  if (event.key === "ArrowUp" || event.key === "ArrowDown") {
    event.preventDefault();
    event.stopPropagation();
    bondKlineRef.value?.zoomByKeyboard(event.key === "ArrowUp" ? "in" : "out");
    return;
  }
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    event.stopPropagation();
    const current = periods.findIndex((item) => item.v === period.value);
    const delta = event.key === "ArrowLeft" ? -1 : 1;
    const next = Math.min(periods.length - 1, Math.max(0, current + delta));
    if (next !== current && current >= 0) period.value = periods[next].v;
  }
}

// ---- 侧栏筛选与排序（恢复旧版能力，精简版）----
// 需求4（2026-12-01）：侧栏排序字段扩展到 涨幅/正股涨幅/换手率/溢价/双低/成交额，
// 点选排序条切换字段、再点切换升降序；自选券恒置顶。
// 追加「涨速」（后端 /api/bonds 的 speed5=5分钟涨速%，tick 快照差分）。
const sideSort = ref<"chg_pct" | "premium" | "amount" | "double_low" | "price"
  | "stock_chg" | "turnover_amt_pct" | "speed5">("chg_pct");
const sideDesc = ref(true);                      // true=降序（值大在前）
const filterMaxPrem = ref<number | null>(null);
const filterMinPrice = ref<number | null>(null);
const filterMinTurnover = ref<number | null>(null);  // 换手率下限（%）：筛活跃券
const showSideFilters = ref(false);              // 筛选面板开合（低频操作收进弹层）
/** 排序条选项：键 → 表头短标签（换手率/正股为需求点名的新增列；涨速=5分钟急拉急跌）。 */
const SIDE_SORTS: Array<[typeof sideSort.value, string]> = [
  ["chg_pct", "涨幅"], ["speed5", "涨速"], ["stock_chg", "正股"],
  ["turnover_amt_pct", "换手"], ["premium", "溢价"], ["double_low", "双低"],
  ["amount", "额"],
];
/** 点击排序条：同字段翻转方向，异字段切过去并默认降序。 */
function pickSideSort(key: typeof sideSort.value) {
  if (sideSort.value === key) sideDesc.value = !sideDesc.value;
  else { sideSort.value = key; sideDesc.value = true; }
}

/** 自选转债代码集合（localStorage 持久化，键=fav_bonds）。
 *  侧栏列表星标切换；开启「仅自选」后列表只展示自选券，排序时自选优先。 */
/** 侧栏折叠（localStorage 持久化）：盯盘专注模式给四图全宽。 */
const sideCollapsed = ref(
  (() => { try { return JSON.parse(localStorage.getItem("side_collapsed") || "false"); }
           catch { return false; } })());
watch(sideCollapsed, (v) => {
  try { localStorage.setItem("side_collapsed", JSON.stringify(v)); } catch { /* 忽略 */ }
});

/** 自选状态：跨页共享 composable（预警中心全市场表/图表页三处入口同一状态）。 */
const { favorites, toggleFav, isFav } = useFavBonds();

/** 仅自选开关（会话级，不持久化）。 */
const onlyFav = ref(false);

/** 仅自选模式数据源（用户反馈与预警中心自选 tab 不一致）：
 *  与预警中心自选 tab 完全同源——/api/bonds?codes= 全量拉取。
 *  （market.bonds 本身也来自 /api/bonds 同表；此前「不全」是 slice(0,40) 截断） */
interface SideBond { code: string; name: string; price: number | null;
                     chg_pct: number | null; premium: number | null;
                     stock_chg?: number | null; turnover_amt_pct?: number | null;
                     double_low?: number | null; amount?: number | null;
                     speed5?: number | null }
const favSideRows = ref<SideBond[]>([]);
async function loadFavSide() {
  if (!favorites.value.length) { favSideRows.value = []; return; }
  try {
    const qs = new URLSearchParams({ page: "1", page_size: "600",
                                     codes: favorites.value.join(",") });
    const d = await apiGet<{ rows: SideBond[] }>(`/api/bonds?${qs}`);
    favSideRows.value = d.rows;
  } catch { /* 失败保留旧数据 */ }
}
watch([onlyFav, favorites], () => { if (onlyFav.value) loadFavSide(); }, { deep: true });
watch(code, () => { if (onlyFav.value) loadFavSide(); void loadBondRisk(); });

const sideList = computed(() => {
  // 需求4：统一排序/过滤管线（仅自选模式只是数据源不同，排序规则完全一致）
  const favSet = new Set(favorites.value);
  const dir = sideDesc.value ? -1 : 1;            // 排序方向系数
  const bySort = (a: SideBond, b: SideBond) =>
    ((a[sideSort.value] ?? -1e18) - (b[sideSort.value] ?? -1e18)) * dir;
  const withFav = (a: SideBond, b: SideBond) => {
    // 自选永远排在最前（无论按什么字段排序），方便盯盘
    const fa = favSet.has(a.code) ? 1 : 0, fb = favSet.has(b.code) ? 1 : 0;
    return fa !== fb ? fb - fa : bySort(a, b);
  };
  if (onlyFav.value) return [...favSideRows.value].sort(withFav);
  // 当前券保留在列表内（active 高亮）：旧实现点选即把新券移出、旧券插回，
  // 用户看到「点的那行变成别的名字」+ 整列上下窜动（2026-11-17 用户报告）
  let rows: SideBond[] = market.bonds;
  if (filterMaxPrem.value != null && rows.some((b) => b.premium != null))
    rows = rows.filter((b) => b.premium != null && b.premium <= filterMaxPrem.value!);
  if (filterMinPrice.value != null)
    rows = rows.filter((b) => b.price != null && b.price >= filterMinPrice.value!);
  if (filterMinTurnover.value != null)
    rows = rows.filter((b) => (b.turnover_amt_pct ?? 0) >= filterMinTurnover.value!);
  return [...rows].sort(withFav);
  // 不再 slice(0,40)——312 只全量与全市场同源（用户反馈「显示不全」），
  // 侧栏 el-card overflow:auto 滚动
});
/** 生效中的筛选条件数（筛选按钮角标，避免收起面板后用户忘记有过滤）。 */
const activeFilterCount = computed(() =>
  [filterMaxPrem.value, filterMinPrice.value, filterMinTurnover.value]
    .filter((v) => v != null).length);

// ---- 四图可见性与灵活布局（用户建议 #2/#3）----
/** 每张图的显示开关；持久化到 localStorage，刷新后保持上次布局。 */
const chartVisible = ref<Record<"bond" | "stock" | "sh" | "cyb", boolean>>(
  (() => {
    const def = { bond: true, stock: true, sh: true, cyb: true };
    try { return { ...def, ...JSON.parse(localStorage.getItem("quad_visible") || "{}") }; }
    catch { return def; }
  })());

/** 布局（对标东财客户端）：转债大图独占上区（多面板），正股/上证/创业板下排小图。
 *  下排小图列数 = 可见小图数量。 */
const miniCols = computed(() =>
  (["stock", "sh", "cyb"] as const).filter((k) => chartVisible.value[k]).length);

/** 峰谷三角（ref：loadQuad/watch(showSwings) 两处赋值，组件响应式自动重渲）。 */
const bondSwings = ref<SwingPoint[]>([]);

/** 多周期支撑阻力 → 组件 srLines props（价格水平线，无下标依赖）。 */
const bondSRLines = computed<SRLine[]>(() => {
  const sr = quadMultiSR.value;
  if (!sr) return [];
  return [...sr.resistances.map((it) => ({ price: it.price, kind: "R" as const, period: it.period })),
          ...sr.supports.map((it) => ({ price: it.price, kind: "S" as const, period: it.period }))];
});

/** 1分钟 → 分时模式：前端切最后一天的数据（times 为 "MM-DD HH:MM"，
 *  找最后一个日期变更点切片；marks 下标同步偏移）。 */
const minuteChart = computed(() => {
  const cd = quad.value?.charts?.bond;
  if (!cd?.times?.length) return undefined;
  let start = 0;
  for (let i = 1; i < cd.times.length; i++) {
    if (cd.times[i].slice(0, 5) !== cd.times[i - 1].slice(0, 5)) start = i;
  }
  const cut = <T,>(a: T[] | undefined) => a?.slice(start) ?? [];
  return {
    ...cd,
    times: cd.times.slice(start),
    timestamps: cd.timestamps?.slice(start),
    ohlc: cd.ohlc.slice(start),
    volume: cd.volume.slice(start),
    macd: { dif: cut(cd.macd?.dif), dea: cut(cd.macd?.dea), hist: cut(cd.macd?.hist) },
    rsi: cut(cd.rsi),
    kdj: cd.kdj ? { k: cut(cd.kdj.k), d: cut(cd.kdj.d), j: cut(cd.kdj.j) } : undefined,
    ma: { ma5: cut(cd.ma?.ma5), ma10: cut(cd.ma?.ma10), ma20: cut(cd.ma?.ma20) },
    vwap: cut(cd.vwap),
    marks: (cd.marks ?? []).filter((mk) => mk.i >= start).map((mk) => ({ ...mk, i: mk.i - start })),
  };
});

/** 1 分钟视图切换（分时/K线）：东财 1 分钟两种都有。localStorage 持久化。 */
const minuteView = ref<"minute" | "candle">(
  (() => { try { return localStorage.getItem("minute_view") === "candle" ? "candle" : "minute"; }
           catch { return "minute"; } })());
watch(minuteView, (v) => {
  try { localStorage.setItem("minute_view", v); } catch { /* 忽略 */ }
});
watch([chartEngine, period], ([engine, selectedPeriod]) => {
  // KLineChart 当前只实现蜡烛图；1分钟分时仍由 ECharts 价格线模式负责。
  if (engine === "kline" && selectedPeriod === "1" && minuteView.value === "minute") {
    minuteView.value = "candle";
  }
}, { immediate: true });
watch(minuteView, (value) => {
  if (period.value === "1" && value === "minute" && chartEngine.value === "kline") {
    chartEngine.value = "echarts";
  }
});

/** 转债主图数据：1分+分时视图 → 当天切片；1分+K线视图 → 1分钟全量（约1.5天）；
 *  其余周期 → 全量。 */
const bondChartData = computed(() => {
  if (period.value !== "1") return quad.value?.charts?.bond;
  return minuteView.value === "minute" ? minuteChart.value : quad.value?.charts?.bond;
});
/** 主图模式：1分+分时 → minute（价格线+均价线），其余 → candle。 */
const bondMode = computed<"minute" | "candle">(() =>
  period.value === "1" && minuteView.value === "minute" ? "minute" : "candle");

/** 分时/切片后的峰谷（下标偏移；1分K线视图与其它周期用全量下标）。 */
const bondSwingsView = computed(() => {
  if (!(period.value === "1" && minuteView.value === "minute")) return bondSwings.value;
  const cd = quad.value?.charts?.bond;
  if (!cd?.times?.length) return [];
  let start = 0;
  for (let i = 1; i < cd.times.length; i++) {
    if (cd.times[i].slice(0, 5) !== cd.times[i - 1].slice(0, 5)) start = i;
  }
  return bondSwings.value
    .filter((s) => s.i >= start)
    .map((s) => ({ ...s, i: s.i - start }));
});

/** el-checkbox-group 的 v-model 需要数组 → 与 Record 状态做双向代理。
 *  get：可见图的 key 列表；set：按新列表回写 Record（不在列表里的 = 隐藏）。 */
const chartVisibleList = computed({
  get: () => (Object.keys(chartVisible.value) as Array<"bond" | "stock" | "sh" | "cyb">)
    .filter((k) => chartVisible.value[k]),
  set: (list: string[]) => {
    for (const k of Object.keys(chartVisible.value)) {
      chartVisible.value[k as "bond" | "stock" | "sh" | "cyb"] = list.includes(k);
    }
  },
});

/** 保证至少留一张图：全部取消时自动恢复转债主图。 */
watch(chartVisible, (v) => {
  if (!Object.values(v).some(Boolean)) v.bond = true;
  try { localStorage.setItem("quad_visible", JSON.stringify(v)); } catch { /* 忽略 */ }
}, { deep: true });

/** 小图尾部刷新：只更新已有坐标轴和数据系列，避免每 10 秒重建网格/tooltip/dataZoom。 */
function updateMiniData(chart: ReturnType<typeof useECharts>, cd: ChartData) {
  if (!cd.times?.length) return;
  if (!chart.chart.value) {
    renderOne(chart, cd, true, false, false);
    return;
  }
  const closes = cd.ohlc.map((bar) => bar[1]);
  const ma5 = cd.ma?.ma5 ?? movingAverage(closes, 5);
  const ma20 = cd.ma?.ma20 ?? movingAverage(closes, 20);
  chart.setOption({
    xAxis: [{ data: cd.times.slice() }, { data: cd.times.slice() }],
    series: [
      { name: "K线", data: cd.ohlc.map((bar) => bar.slice()) },
      { name: "MA5", data: ma5.slice() },
      { name: "MA20", data: ma20.slice() },
      { name: "MACD柱", data: cd.macd.hist.slice() },
      { name: "DIF", data: cd.macd.dif.slice() },
      { name: "DEA", data: cd.macd.dea.slice() },
    ],
  }, true);
}

function renderOne(chart: ReturnType<typeof useECharts>, cd: ChartData | undefined,
                   withMa: boolean, withVol: boolean, marks: boolean,
                   swings?: SwingPoint[], multiSR?: SupportResistance, preserveZoom = false) {
  if (!cd || !cd.times?.length) return;
  const previousZoom = preserveZoom && chart.chart.value
    ? (() => {
        const current = chart.chart.value!.getOption().dataZoom;
        const list = Array.isArray(current) ? current : current ? [current] : [];
        return list.slice(0, 2).map((item: Record<string, unknown>) => ({
          ...(item.start != null ? { start: item.start } : {}),
          ...(item.end != null ? { end: item.end } : {}),
          ...(item.startValue != null ? { startValue: item.startValue } : {}),
          ...(item.endValue != null ? { endValue: item.endValue } : {}),
        }));
      })()
    : [];
  // 后端 ohlc 已是 [开, 收, 低, 高]，正好等于 ECharts 蜡烛图要求的
  // [open, close, lowest, highest] 顺序——绝不能再交换后两项（旧代码把低/高对调，
  // 导致最低价>最高价、y 轴值域错乱、K 线溢出压到成交量/MACD 区并抛 TypeError）
  // chart_payload 已按 ECharts [open,close,low,high] 口径生成，直接复用数组避免重复分配。
  const candles = cd.ohlc;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const grids: any[] = [];
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const xAxes: any[] = [];
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const yAxes: any[] = [];
  const series: Record<string, unknown>[] = [];

  // 纵向分区：顶部留 6%，各区间隔 GAP，底部预留 ~10% 给 dataZoom 滑块（避免滑块压住 MACD）
  const GAP = 4;
  const TOP = 6;
  const kH = withVol ? 48 : 66;
  let top = TOP;
  grids.push({ left: 56, right: 18, top: `${top}%`, height: `${kH}%` });
  xAxes.push({ gridIndex: 0, type: "category", data: cd.times, axisLabel: { show: !withVol, fontSize: 9 } });
  // 小图同样按东财样式：主图极淡虚线网格，副面板无横线（用户反馈副面板横线乱）
  yAxes.push({ gridIndex: 0, scale: true, axisLabel: { fontSize: 9 },
               splitLine: { show: true, lineStyle: { color: "rgba(255,255,255,0.08)", type: "dashed" } } });
  series.push({
    name: "K线", type: "candlestick", xAxisIndex: 0, yAxisIndex: 0, data: candles,
    itemStyle: { color: "#e74c3c", color0: "#27ae60", borderColor: "#e74c3c", borderColor0: "#27ae60" },
  });
  if (withMa) {
    const hasServerMa = !!cd.ma?.ma5?.length && !!cd.ma?.ma20?.length;
    const closes = hasServerMa ? [] : cd.ohlc.map((o) => o[1]);
    const ma5 = cd.ma?.ma5 ?? movingAverage(closes, 5);
    const ma20 = cd.ma?.ma20 ?? movingAverage(closes, 20);
    series.push({ name: "MA5", type: "line", xAxisIndex: 0, yAxisIndex: 0,
                  data: ma5, showSymbol: false, lineStyle: { width: 1, color: "#f39c12" } });
    series.push({ name: "MA20", type: "line", xAxisIndex: 0, yAxisIndex: 0,
                  data: ma20, showSymbol: false, lineStyle: { width: 1, color: "#2f81f7" } });
  }
  if (marks && cd.marks?.length) {
    series.push({
      name: "信号", type: "scatter", xAxisIndex: 0, yAxisIndex: 0,
      data: cd.marks
        // 越界保护：标记下标必须落在可见 ohlc 范围内，否则 cd.ohlc[mk.i] 为 undefined
        .filter((mk) => mk && Number.isInteger(mk.i) && mk.i >= 0 && mk.i < cd.ohlc.length)
        .map((mk) => ({
          name: mk.text,
          // 普通 scatter 系列的数据项必须用 value:[x,y]（coord 仅 markPoint 支持，
          // 误用 coord 会让 ECharts 内部读到 undefined.type 而抛错）
          value: [mk.i, cd.ohlc[mk.i][3]],   // 标签贴在最高价上方（index 3 = high）
          label: { show: true, formatter: mk.text, fontSize: 9,
                   // 预警历史标记按买卖方向红/绿（与预警中心同口径）；信号标记沿用红（entry/上拐）绿
                   color: mk.type === "alert" ? alertColor(mk.text)
                        : (mk.type || "").includes("up") || mk.type === "entry" ? "#c0392b" : "#27ae60" },
        })),
      symbolSize: 1,
    });
  }

  // ---- 峰谷三角标记 + 支撑/阻力虚线参考线（swing.ts pivot high-low）----
  // peak = 红三角尖朝下（贴在 high 上方，阻力位）；valley = 绿三角尖朝上（贴在 low 下方，支撑位）
  // 每个峰/谷用 markLine 画一条水平虚线向右延伸，形成参考线视觉
  if (swings && swings.length) {
    const nBars = cd.times.length;
    // 越界保护：swing.i 必须落在当前 ohlc 范围内
    const valid = swings.filter((s) => s.i >= 0 && s.i < nBars);

    // 三角标记 scatter 系列（只画三角，不画横线）
    // 水平虚线参考线只来自下方的 multiSR（多周期 Top3 支撑阻力），避免一图几十条横线混乱
    series.push({
      name: "峰谷", type: "scatter", xAxisIndex: 0, yAxisIndex: 0,
      data: valid.map((s) => ({
        name: s.kind === "peak" ? "波峰" : "波谷",
        value: [s.i, s.price],
        symbol: "triangle",
        symbolRotate: s.kind === "peak" ? 180 : 0,  // peak 尖朝下，valley 尖朝上
        symbolSize: 12,
        itemStyle: {
          color: s.kind === "peak" ? "#c0392b" : "#27ae60",
          borderColor: s.kind === "peak" ? "#c0392b" : "#27ae60",
        },
        label: {
          show: true, position: s.kind === "peak" ? "top" : "bottom",
          formatter: s.price.toFixed(3), fontSize: 8,
          color: s.kind === "peak" ? "#c0392b" : "#27ae60",
        },
      })),
      tooltip: { formatter: (p: { dataIndex?: number }) =>
        p.dataIndex != null && valid[p.dataIndex]
          ? `${valid[p.dataIndex].kind === "peak" ? "波峰（阻力）" : "波谷（支撑）"}：${valid[p.dataIndex].price.toFixed(3)}`
          : "" },
    });
  }

  // ---- 多周期支撑阻力 Top3（勾选的周期合并后最接近当前价的 3 档阻力 + 3 档支撑）----
  // markLine 只需要 yAxis=price 就能画水平虚线，不依赖 bar 下标，多周期合并无压力。
  // 每条线携带来源周期（SRItem.period），鼠标悬停时 tooltip 显示「60分钟 阻力位 R1」等信息。
  if (multiSR && (multiSR.resistances.length || multiSR.supports.length)) {
    // 周期代码 → 中文标签（"60" → "60分钟"，"daily" → "日线"）
    const periodLabel = (p: string) => (p === "daily" ? "日线" : `${p}分钟`);
    const mlData: Array<Record<string, unknown>> = [];
    multiSR.resistances.forEach((it, idx) => {
      mlData.push({
        name: `R${idx + 1} ${periodLabel(it.period)}`,
        yAxis: it.price,
        lineStyle: { color: "#c0392b", width: 1.5, type: "dashed" },
        label: { show: true, position: "end",
                 formatter: `R${idx + 1} ${periodLabel(it.period)}=${it.price.toFixed(3)}`,
                 color: "#c0392b", fontSize: 9, fontWeight: "bold" },
      });
    });
    multiSR.supports.forEach((it, idx) => {
      mlData.push({
        name: `S${idx + 1} ${periodLabel(it.period)}`,
        yAxis: it.price,
        lineStyle: { color: "#27ae60", width: 1.5, type: "dashed" },
        label: { show: true, position: "end",
                 formatter: `S${idx + 1} ${periodLabel(it.period)}=${it.price.toFixed(3)}`,
                 color: "#27ae60", fontSize: 9, fontWeight: "bold" },
      });
    });
    // markLine 挂在 K 线系列上（有真实数据），不再用空 data 载体系列——
    // dataZoom action 全量 update 时，空数据系列 + markLine 组合会触发
    // dataProcessor reset 读 undefined.type（用户实测崩溃，2026-11-17）
    const candle = series.find((x) => x.name === "K线");
    if (candle) {
      candle.markLine = {
        // silent 必须为 false：true 会禁用鼠标事件，tooltip 无法跟随横线
        silent: false, symbol: "none", label: { show: false },
        lineStyle: { width: 1.5, type: "dashed" },
        emphasis: { lineStyle: { width: 2.5 } },
        data: mlData,
      };
    }
  }

  // K 线下方依次是成交量（可选）与 MACD；top 逐段累加，保证各区互不重叠
  top += kH + GAP;
  let gi = 1;
  if (withVol) {
    grids.push({ left: 56, right: 18, top: `${top}%`, height: "13%" });
    xAxes.push({ gridIndex: gi, type: "category", data: cd.times, axisLabel: { show: false } });
    yAxes.push({ gridIndex: gi, scale: true, axisLabel: { fontSize: 8 }, splitNumber: 2,
                 splitLine: { show: false } });
    series.push({ name: "成交量", type: "bar", xAxisIndex: gi, yAxisIndex: gi,
      data: cd.volume,
      itemStyle: { color: (p: { dataIndex: number }) =>
        cd.ohlc[p.dataIndex]?.[1] >= cd.ohlc[p.dataIndex]?.[0] ? "#e74c3c" : "#27ae60" } });
    top += 13 + GAP;
    gi++;
  }
  // MACD 占据剩余空间，但底部固定留 10% 给滑块
  grids.push({ left: 56, right: 18, top: `${top}%`, height: `${Math.max(10, 90 - top)}%` });
  xAxes.push({ gridIndex: gi, type: "category", data: cd.times, axisLabel: { show: false, fontSize: 9 } });
  yAxes.push({ gridIndex: gi, scale: true, axisLabel: { fontSize: 8 }, splitNumber: 2,
               splitLine: { show: false } });
  series.push({ name: "MACD柱", type: "bar", xAxisIndex: gi, yAxisIndex: gi,
    data: cd.macd.hist,
    itemStyle: { color: (p: { dataIndex: number }) =>
      (cd.macd.hist[p.dataIndex] ?? 0) >= 0 ? "#e74c3c" : "#27ae60" } });
  series.push({ name: "DIF", type: "line", xAxisIndex: gi, yAxisIndex: gi,
    data: cd.macd.dif, showSymbol: false, lineStyle: { width: 1, color: "#f39c12" } });
  series.push({ name: "DEA", type: "line", xAxisIndex: gi, yAxisIndex: gi,
    data: cd.macd.dea, showSymbol: false, lineStyle: { width: 1, color: "#8e44ad" } });

  // ---- 最终 setOption：完整替换（不 merge）避免旧 series 残留导致 ECharts 内部 type=undefined 崩溃 ----
  // series 数组防御性过滤：去掉 undefined 项并保证每项都有 type（ECharts reset 会遍历 series[i].type）
  const safeSeries = series.filter(
    (s): s is Record<string, unknown> => !!s && typeof s.type === "string",
  );
  chart.setOption({
    animation: false,
    axisPointer: { animation: false, link: [{ xAxisIndex: "all" }] },
    tooltip: { trigger: "axis", confine: true, renderMode: "html",
      axisPointer: { type: "cross", snap: true },
      formatter: (params: { dataIndex?: number }[] | { dataIndex?: number }) => {
        const list = Array.isArray(params) ? params : [params];
        const i = list.find((item) => Number.isInteger(item?.dataIndex))?.dataIndex;
        if (i == null || i < 0 || i >= cd.ohlc.length) return "";
        const bar = cd.ohlc[i];
        const [open, close, low, high] = bar;
        const previous = i > 0 ? cd.ohlc[i - 1]?.[1] : undefined;
        const change = previous != null ? close - previous : null;
        const pct = previous ? change! / previous : null;
        const fmt = (v: number) => Number.isFinite(v) ? v.toFixed(3) : "--";
        const volume = new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 2 }).format(cd.volume[i] ?? 0);
        const color = close >= open ? "#e76b68" : "#38b879";
        const row = (k: string, v: string, c = "#d7dde5") => `<span style="color:#929eac">${k}</span><b style="color:${c};margin-left:5px">${v}</b>`;
        const lines = [
          `<div>${row("开",fmt(open))} ${row("高",fmt(high))} ${row("低",fmt(low))} ${row("收",fmt(close),color)}</div>`,
          `<div>${row("涨跌",change == null ? "--" : `${change >= 0 ? "+" : ""}${fmt(change)}`,color)} ${row("涨幅",pct == null ? "--" : `${pct >= 0 ? "+" : ""}${(pct * 100).toFixed(2)}%`,color)} ${row("振幅",previous ? `${(((high-low)/previous)*100).toFixed(2)}%` : "--")} ${row("成交量",volume)}</div>`,
        ];
        const ma = cd.ma ?? {};
        [["MA5", ma.ma5], ["MA10", ma.ma10], ["MA20", ma.ma20]].forEach(([name, values]) => {
          const value = Array.isArray(values) ? values[i] : null;
          if (typeof value === "number" && Number.isFinite(value)) lines.push(`<div>${row(String(name),fmt(value))}</div>`);
        });
        if (cd.macd) lines.push(`<div>${row("DIF",(cd.macd.dif[i] ?? 0).toFixed(3))} ${row("DEA",(cd.macd.dea[i] ?? 0).toFixed(3))} ${row("MACD",(cd.macd.hist[i] ?? 0).toFixed(3))}</div>`);
        if (cd.kdj) lines.push(`<div>${row("K",(cd.kdj.k[i] ?? 0).toFixed(2))} ${row("D",(cd.kdj.d[i] ?? 0).toFixed(2))} ${row("J",(cd.kdj.j[i] ?? 0).toFixed(2))}</div>`);
        if (cd.rsi?.[i] != null) lines.push(`<div>${row("RSI",cd.rsi[i]!.toFixed(2))}</div>`);
        return `<div style="min-width:230px;line-height:1.8"><b>${cd.times[i]}</b>${lines.join("")}</div>`;
      } },
    grid: grids, xAxis: xAxes, yAxis: yAxes, series: safeSeries,
    dataZoom: [
      { type: "inside", xAxisIndex: grids.map((_, i) => i), start: 30, end: 100,
        filterMode: "filter", throttle: 30, ...(previousZoom[0] ?? {}) },
      { type: "slider", xAxisIndex: grids.map((_, i) => i), bottom: 2, height: 14,
        filterMode: "filter", throttle: 30, ...(previousZoom[1] ?? {}) },
    ],
  }, false);  // false = notMerge=true = 完整替换，杜绝 merge 导致的脏状态残留
  bindZoomSync();
}

/** 预警历史叠加到转债 K 线（UX 清单：时间轴标记哪天发了什么预警）。
 *  pushed_at 格式 "YYYY-MM-DD HH:MM:SS"：分钟级周期取 "MM-DD HH:MM"，
 *  日线/周线取 "YYYY-MM-DD"，与后端 times 口径一致；命中不了（该 bar 不在窗口）跳过。 */
async function attachAlertMarks() {
  const cd = quad.value?.charts?.bond;
  if (!cd || !cd.times?.length) return;
  try {
    const d = await apiGet<{ ok: boolean; items: { pushed_at: string; kind: string }[] }>(
      `/api/alerts/history?code=${code.value}&limit=200`);
    const daily = period.value === "daily" || period.value === "weekly";
    const pos = new Map(cd.times.map((t, i) => [t, i]));
    for (const it of d.items ?? []) {
      if (!it.pushed_at) continue;
      const key = daily ? it.pushed_at.slice(0, 10) : it.pushed_at.slice(5, 16);
      const i = pos.get(key);
      if (i !== undefined) cd.marks = [...(cd.marks ?? []), { i, type: "alert", text: it.kind }];
    }
  } catch { /* 预警历史是叠加增强，读取失败不影响主图 */ }
}

async function loadQuad() {
  const requestId = ++quadRequestSeq;
  ++srRequestSeq; // 使上一次证券/周期快照上的 SR 计算失效
  ++tailRequestSeq; // 让正在飞行的旧增量请求失效
  tailInFlight = false;
  const requestCode = code.value;
  const requestPeriod = period.value;
  loading.value = true;
  err.value = "";
  let ok = false;
  try {
    const result = await apiGet<QuadResp>(`/api/quad?code=${requestCode}&period=${requestPeriod}`);
    if (requestId !== quadRequestSeq || requestCode !== code.value || requestPeriod !== period.value) return;
    quad.value = result;
    (["stock", "sh", "cyb"] as MiniKind[]).forEach((kind) => {
      if (miniPeriodSel.value[kind] == null) {
        miniHistory[kind].cursor = result.charts?.[kind]?.timestamps?.[0] ?? null;
        miniHistory[kind].hasMore = Boolean(miniHistory[kind].cursor);
        miniHistory[kind].loading = false;
        miniHistory[kind].requestSeq += 1;
      }
    });
    bondHistory.requestSeq += 1;
    bondHistory.cursor = result.charts?.bond?.timestamps?.[0] ?? null;
    bondHistory.hasMore = Boolean(bondHistory.cursor);
    bondHistory.loading = false;
    chartRenderVersion.value++;
    ok = true;

    // ---- 渐进式渲染（修复首屏不出图）：四图先画，慢叠加层异步补 ----
    // 旧实现把 attachAlertMarks/computeMultiSR 两个 await 放在所有渲染之前，
    // SR 需要再抓 15/30/60 三份 K 线——数据源瞬断挂起时四图一张都不出。
    // 转债主图由 EastMoneyPanels 组件按 props 响应式渲染，无需手动 setOption。
    bondSwings.value = showSwings.value && quad.value.charts.bond?.ohlc?.length
      ? findSwingsFromOhlc(quad.value.charts.bond.ohlc, paramsForPeriod(period.value))
      : [];
    // 小图数据源：独立周期用 subCharts 缓存（不随主图 quad 覆盖），跟随主图用 quad.charts
    renderOne(stockChart, miniData("stock"), true, false, false);
    renderOne(shChart, miniData("sh"), true, false, false);
    renderOne(cybChart, miniData("cyb"), true, false, false);
    await nextTick();
    bindZoomSync();
    const qe = quad.value.errors;
    if (Object.keys(qe || {}).length) {
      ElMessage.warning(`部分图数据缺失：${Object.keys(qe).join("、")}`);
    }

    // ---- 慢叠加层：预警历史标记 + 多周期支撑阻力 Top3（组件按 props 自动重渲）----
    void (async () => {
      try {
        await attachAlertMarks();
        if (requestId !== quadRequestSeq || requestCode !== code.value || requestPeriod !== period.value) return;
        const bondSR = await computeMultiSR();
        if (requestId === quadRequestSeq && requestCode === code.value && requestPeriod === period.value)
          quadMultiSR.value = bondSR ?? null;
      } catch { /* 叠加失败不影响已渲染的主图 */ }
    })();
  } catch (e) {
    if (requestId === quadRequestSeq) {
      err.value = (e as Error).message;
      ElMessage.error(err.value);
    }
  } finally {
    if (requestId === quadRequestSeq) {
      loading.value = false;
      // 后端 SWR 缓存可能返回稍旧快照：全量落地后立刻增量校新末根与现价
      if (ok) void loadTail();
    }
  }
}

/** 快捷下单浮层直达交易页（预填代码与名称，交易员 80% 时间在图表页）。 */
function quickTrade(side: "buy" | "sell") {
  router.push({ path: "/trade",
                 query: { code: code.value, name: quad.value?.info?.bond_name || "", action: side } });
}

/** 侧栏/搜索选中一只券：必须回写 code ref（旧实现参数遮蔽 ref 只写了 store，
 *  loadQuad 仍读旧 code.value——侧栏点击从未真正换券，K线只是重渲旧数据）。 */
function pickBond(c: string) {
  if (!c || c === code.value) return;
  code.value = c;
  market.setCurrent(c, period.value);
  loadQuad();
}

// ---- 侧栏 hover 预热（2026-11-17 点击切换提速）：悬停 160ms 静默拉一次
// quad_tail，把该券的分钟线沉淀/TTL 提前热好——真正点击时 quad 大多走本地读。
// 同券 60s 内不重复预热；悬停即走的扫过不触发（定时器取消）。 ----
const hoverWarmAt = new Map<string, number>();
let hoverTimer: number | null = null;
function warmOnHover(c: string) {
  cancelWarm();
  if (c === code.value) return;   // 当前券数据已在页面，无需预热
  hoverTimer = window.setTimeout(() => {
    hoverTimer = null;
    const last = hoverWarmAt.get(c) ?? 0;
    if (Date.now() - last < 60_000) return;
    hoverWarmAt.set(c, Date.now());
    apiGet(`/api/quad_tail?code=${c}&period=${period.value}`)
      .catch(() => { /* 预热失败无所谓，点击时走正常链路 */ });
  }, 160);
}
function cancelWarm() {
  if (hoverTimer !== null) { window.clearTimeout(hoverTimer); hoverTimer = null; }
}

watch(period, () => loadQuad());

/** 峰谷自动标注开关（方法论总纲待落地第 2 项）。
 *  开启后 renderOne 会在转债 K 线图上叠加当前周期的 pivot high-low 三角标记。 */
const showSwings = ref(true);

/** 多周期支撑阻力叠加的周期选择。
 *  默认 15/30/60min（方法论主力周期），用户可扩展到 1/5min 或全选。
 *  变化时会重新 fetch 选中周期的 K 线 → 重新算 swing → pickTopN → 只重绘转债主图。 */
const srPeriods = ref<string[]>(["15", "30", "60"]);

/** srPeriods 可选值（与后端 QUAD_PERIODS 对齐；daily/weekly 供日线/周线图用）。 */
const SR_PERIOD_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "1", label: "1分" },
  { value: "5", label: "5分" },
  { value: "15", label: "15分" },
  { value: "30", label: "30分" },
  { value: "60", label: "60分" },
  { value: "daily", label: "日线" },
  { value: "weekly", label: "周线" },
];

/** 周期序号：用于支撑阻力线的显示周期过滤（用户规则 2026-11-17：
 *  只显示比自己大的周期 + 自己周期的支撑线，不显示比自己小的周期——
 *  例如 15 分钟图不显示 5 分钟支撑线，小周期噪声会误导位置判断）。 */
const PERIOD_RANK: Record<string, number> = {
  "1": 1, "5": 2, "15": 3, "30": 4, "60": 5, daily: 6, weekly: 7,
};

/** SR 周期勾选项是否被当前图表周期禁用（小于当前周期 → 禁用）。 */
function srRuleDisabled(p: string, cur: string): boolean {
  return (PERIOD_RANK[p] ?? 0) < (PERIOD_RANK[cur] ?? 0);
}

/** 多周期支撑阻力 Top3 缓存，供重绘时复用。 */
const quadMultiSR = ref<SupportResistance | null>(null);
// 原始峰谷结果按证券+周期短时缓存；切换勾选项时不重复请求完整 /api/bond。
const srSwingCache = new Map<string, { expiresAt: number; swings: SwingPoint[] }>();
let srRequestSeq = 0;

/** 根据 srPeriods.value 并行 fetch 选中周期 → 各算 swing → pickTopN（带周期来源）。
 *  独立函数，供 loadQuad / watch(showSwings) / watch(srPeriods) 三处复用。
 *  失败时返回 null（不阻塞主流程）。 */
async function computeMultiSR(): Promise<SupportResistance | null> {
  // 固定本轮输入快照，避免并发切券/切周期后旧结果覆盖新图。
  const requestId = ++srRequestSeq;
  const requestCode = code.value;
  const requestPeriod = period.value;
  const curRank = PERIOD_RANK[requestPeriod] ?? 0;
  const selectedPeriods = srPeriods.value.filter((p) => (PERIOD_RANK[p] ?? 0) >= curRank);
  if (!selectedPeriods.length) return null;
  const cd = quad.value?.charts?.bond;
  if (!cd) return null;
  try {
    const entries = await Promise.all(selectedPeriods.map(async (p) => {
      const key = `${requestCode}:${p}`;
      const cached = srSwingCache.get(key);
      if (cached && cached.expiresAt > Date.now()) return [p, cached.swings] as const;
      const payload = await apiGet<{ ohlc: number[][] }>(
        `/api/bond_sr?code=${requestCode}&period=${p}`);
      const swings = payload.ohlc?.length
        ? findSwingsFromOhlc(payload.ohlc, paramsForPeriod(p)) : [];
      srSwingCache.set(key, { expiresAt: Date.now() + 30_000, swings });
      // 简单有界缓存：最多保留 64 个证券-周期组合，防止长期切换累积。
      if (srSwingCache.size > 64) srSwingCache.delete(srSwingCache.keys().next().value!);
      return [p, swings] as const;
    }));
    if (requestId !== srRequestSeq || requestCode !== code.value || requestPeriod !== period.value)
      return null;
    const periodSwings: Record<string, SwingPoint[]> = Object.fromEntries(entries);
    const total = Object.values(periodSwings).reduce((acc, list) => acc + list.length, 0);
    const price = cd.ohlc?.slice(-1)[0]?.[1];
    if (total >= 2 && price != null && Number.isFinite(price)) {
      return pickTopNSupportResistanceWithPeriod(periodSwings, price, 3);
    }
  } catch { /* 失败不阻塞主图 */ }
  return null;
}

/** 峰谷开关变化 → 只重算峰谷数组（组件响应式重渲），不重新拉取全量数据。 */
watch(showSwings, () => {
  const cd = quad.value?.charts?.bond;
  if (!cd) return;
  bondSwings.value = showSwings.value && cd.ohlc?.length
    ? findSwingsFromOhlc(cd.ohlc, paramsForPeriod(period.value))
    : [];
});

/** srPeriods 变化 → 重新 fetch 选中周期 → 重新算 SR（组件按 props 自动重渲）。
 *  不触发 loadQuad（省四图重新拉取的开销）。 */
watch(srPeriods, async () => {
  const msr = await computeMultiSR();
  quadMultiSR.value = msr ?? null;
}, { deep: true });

const autoRefresh = ref(false);
let pollTimer: number | null = null;
watch(autoRefresh, (on) => {
  // 10 秒增量（quad_tail 只拉末根K线+现价，与后端 10 秒同步同频）；
  // 全量 loadQuad 只在切券/切周期/手动刷新/每 30 轮对齐时发生
  if (on) pollTimer = window.setInterval(() => { if (!document.hidden) loadTail(); }, 10000);
  else if (pollTimer !== null) { window.clearInterval(pollTimer); pollTimer = null; }
});
onUnmounted(() => {
  ++quadRequestSeq;
  ++tailRequestSeq;
  (Object.keys(subChartRequestSeq) as MiniKind[]).forEach((k) => { subChartRequestSeq[k]++; });
  if (pollTimer !== null) window.clearInterval(pollTimer);
});

onMounted(() => {
  void loadRunReplay();
  const qc = String(route.query.code || "");
  if (qc) code.value = qc;
  market.loadBonds();
  loadQuad();
  void loadBondRisk();
  // 仅自选开关在会话内保持开启时（组件重建），恢复同源数据
  if (onlyFav.value) loadFavSide();
});
watch(() => route.query.code, (c) => {
  if (c) { code.value = String(c); loadQuad(); }
});
watch(() => [route.query.source, route.query.run_id, route.query.code, route.query.day, route.query.start_day, route.query.start_at, route.query.end_at], () => { void loadRunReplay(); });
</script>

<template>
  <div class="view-fill" style="flex-direction:row; gap:12px">
    <!-- 侧栏可折叠（布局优化 2026-11-16）：收起后只剩 28px 竖条，四图获得全宽 -->
    <el-card v-if="!sideCollapsed" shadow="never" style="width:240px; flex-shrink:0; overflow:auto">
      <div style="text-align:right; margin-bottom:4px">
        <el-button size="small" text @click="sideCollapsed = true">⟨ 收起</el-button>
      </div>
      <ConvertibleBondSelector v-model="code" mode="single" placeholder="搜索转债名称或代码" @select="() => pickBond(code)" />
      <el-divider style="margin:8px 0" />
      <!-- 需求4：排序条（点字段切换、再点翻转方向）+ 筛选收进弹层，工具行不再拥挤 -->
      <div class="side-sortbar">
        <span v-for="[k, label] in SIDE_SORTS" :key="k" class="sort-chip"
              :class="{ on: sideSort === k }" @click="pickSideSort(k)">
          {{ label }}<template v-if="sideSort === k">{{ sideDesc ? "↓" : "↑" }}</template>
        </span>
        <el-popover v-model:visible="showSideFilters" placement="bottom-start" :width="210" trigger="click">
          <template #reference>
            <span class="sort-chip filter-chip" :class="{ on: activeFilterCount > 0 }">
              筛选{{ activeFilterCount ? `(${activeFilterCount})` : "" }}
            </span>
          </template>
          <div class="side-filter">
            <div class="sf-row"><span>溢价率 ≤</span>
              <el-input-number v-model="filterMaxPrem" size="small" :min="0" :max="500"
                               placeholder="不限" style="width:110px" controls-position="right" /></div>
            <div class="sf-row"><span>价格 ≥</span>
              <el-input-number v-model="filterMinPrice" size="small" :min="0" :max="1000"
                               placeholder="不限" style="width:110px" controls-position="right" /></div>
            <div class="sf-row"><span>换手率 ≥%</span>
              <el-input-number v-model="filterMinTurnover" size="small" :min="0" :max="500"
                               placeholder="不限" style="width:110px" controls-position="right" /></div>
            <el-button size="small" text @click="filterMaxPrem = null; filterMinPrice = null; filterMinTurnover = null">
              清空筛选
            </el-button>
          </div>
        </el-popover>
        <!-- 仅自选：过滤出星标券（数据与预警中心自选 tab 同源） -->
        <el-switch v-model="onlyFav" active-text="仅自选" inline-prompt size="small"
                   class="onlyfav-switch" />
      </div>
      <!-- 仅自选过滤后为空：引导用户找到加自选入口（星标太隐蔽的补偿） -->
      <div v-if="onlyFav && sideList.length === 0" class="fav-empty">
        还没有自选券——点列表行首 ☆、大图标题栏「☆ 加自选」、或预警中心全市场表加入
      </div>
      <!-- 需求4：双行紧凑布局，一行看名称+涨幅，二行看价格/正股/换手/溢价 -->
      <div v-for="b in sideList" :key="b.code" class="side-item side-item-2l"
           :class="{ active: b.code === code }" @click="pickBond(b.code)"
           @mouseenter="warmOnHover(b.code)" @mouseleave="cancelWarm">
        <div class="si-line1">
          <!-- 星标：点击切换自选（stop 防止触发选券跳转） -->
          <span class="fav-star" :class="{ on: favorites.includes(b.code) }"
                title="加自选/移出自选"
                @click.stop="toggleFav(b.code)">{{ favorites.includes(b.code) ? "★" : "☆" }}</span>
          <span class="si-name">{{ b.name }}</span>
          <PctText :value="b.chg_pct" />
        </div>
        <div class="si-line2">
          <span>{{ b.price != null ? b.price.toFixed(2) : "-" }}</span>
          <span title="正股涨幅"><PctText :value="b.stock_chg ?? null" /></span>
          <span title="5分钟涨速（tick差分）"><PctText :value="b.speed5 ?? null" /></span>
          <span title="成交额换手率">{{ b.turnover_amt_pct != null ? b.turnover_amt_pct.toFixed(1) + "%" : "-" }}</span>
          <span title="溢价率">{{ b.premium != null ? b.premium.toFixed(1) : "-" }}</span>
          <span title="双低值">{{ b.double_low != null ? b.double_low.toFixed(1) : "-" }}</span>
        </div>
      </div>
    </el-card>
    <div v-else class="side-rail" title="展开列表" @click="sideCollapsed = false">⟩</div>

    <div class="right-pane" :class="{ 'run-replay-mode': isAnyReplay }">
      <!-- 工具栏（布局优化 2026-11-16）：一行只留高频操作（周期/刷新/自动刷新），
           低频设置（峰谷/支撑阻力周期/四图显隐）收进「⚙ 设置」popover，
           窄屏不再换行挤压 -->
      <div class="toolbar">
        <el-radio-group v-model="period" size="small">
          <el-radio-button v-for="p in periods" :key="p.v" :value="p.v">{{ p.label }}</el-radio-button>
        </el-radio-group>
        <el-button size="small" :loading="loading" @click="loadQuad">刷新</el-button>
        <el-button v-if="!isAnyReplay && code" size="small" @click="router.push({ path: '/risk', query: { code } })">风控师 · 支撑阻力</el-button>
        <el-switch v-model="autoRefresh" active-text="10秒增量" inline-prompt />
        <el-radio-group v-model="chartEngine" size="small" aria-label="K线渲染引擎">
          <el-radio-button value="echarts">ECharts</el-radio-button>
          <el-radio-button value="kline">KLineChart 实验</el-radio-button>
        </el-radio-group>
        <span v-if="chartEngine === 'kline'" class="chart-key-hint">图表内点击后：↑ 放大 · ↓ 缩小 · ← 上一周期 · → 下一周期</span>
        <el-popover placement="bottom-start" :width="340" trigger="click">
          <template #reference>
            <el-button size="small">⚙ 设置</el-button>
          </template>
          <div class="settings-pane">
            <div class="settings-row">
              <span>峰谷标注</span>
              <el-switch v-model="showSwings" inline-prompt />
            </div>
            <div class="settings-row" style="flex-wrap:wrap">
              <span>支撑阻力周期</span>
              <!-- 周期过滤规则：小于当前图表周期的选项禁用（显示无意义的小周期线） -->
              <el-checkbox-group v-model="srPeriods" size="small">
                <el-checkbox v-for="o in SR_PERIOD_OPTIONS" :key="o.value" :value="o.value"
                             :disabled="srRuleDisabled(o.value, period)">
                  {{ o.label }}
                </el-checkbox>
              </el-checkbox-group>
            </div>
            <div class="settings-row" style="flex-wrap:wrap">
              <span>显示图表</span>
              <!-- 四图可见性：取消勾选即隐藏，剩余图自动放大占满（1/2/3图一行，4图2×2） -->
              <el-checkbox-group v-model="chartVisibleList" size="small">
                <el-checkbox value="bond">转债</el-checkbox>
                <el-checkbox value="stock">正股</el-checkbox>
                <el-checkbox value="sh">上证</el-checkbox>
                <el-checkbox value="cyb">创业板</el-checkbox>
              </el-checkbox-group>
            </div>
          </div>
        </el-popover>
      </div>
      <el-alert v-if="err" type="error" :closable="false" :title="err" style="margin-bottom:8px" />
      <el-card v-if="isAnyReplay" class="run-replay-card" shadow="never" style="margin-bottom:10px">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <div><b>{{ isV2BacktestReplay ? "V2 同一运行实例 K 线复盘" : isRunReplay ? "策略运行实例历史复盘" : isStrategySetReplay ? "策略集模拟历史复盘" : "回测交易历史复盘" }}</b>
            <span style="margin-left:12px;color:var(--el-text-color-secondary)">{{ (isRunReplay || isV2BacktestReplay) ? 'run_id：' + route.query.run_id : isStrategySetReplay ? '策略：' + route.query.strategy_id + ' v' + route.query.version : '回测交易' }} · {{ runReplay?.code || route.query.code }} · {{ runReplay?.day || route.query.day || route.query.start_day }}</span>
          </div>
          <div style="display:flex;align-items:center;gap:8px">
            <el-tag type="info">{{ isV2BacktestReplay ? "V2 持久化行情证据" : isRunReplay ? "独立运行账本" : isStrategySetReplay ? "策略版本账本" : "回测历史数据" }}</el-tag>
            <el-button size="small" @click="router.replace({ path: '/detail', query: { code: String(route.query.code || '') } })">退出复盘</el-button>
          </div>
        </div>
        <el-skeleton v-if="runReplayLoading" :rows="5" animated />
        <el-alert v-else-if="runReplayError" type="warning" :closable="false" :title="runReplayError" />
        <template v-else-if="runReplay">
          <div style="margin:8px 0;color:var(--el-text-color-secondary)">本图按来源记录读取 {{ runReplay.timeframe || "5m" }} 收盘Bar及买卖标记；标记 {{ runReplay.fill_count ?? runReplay.trades.length }} 笔。V2 回放仅使用当前 run/snapshot 的持久化行情证据</div>
          <KLineMultiPanel :kline="{ times: runReplay.times, ohlc: runReplay.ohlc, volume: runReplay.volume }"
            :indicators="runReplay.indicators" :trades="runReplay.trades" :marks="runReplay.marks || []" />
        </template>
      </el-card>
      <!-- 转债信息栏（用户建议 2026-11-17：从左侧栏顶部移到右侧上部，盯盘视线不用左右跳） -->
      <div v-if="quad" class="bond-info-bar">
        <span class="bi-name">{{ quad.info.bond_name || "-" }}</span>
        <span class="bi-code">{{ code }}</span>
        <span class="bi-item">现价
          <b class="bi-price">{{ quad.info.bond_price != null ? quad.info.bond_price.toFixed(3) : "-" }}</b>
          <PctText :value="quad.info.bond_chg" /></span>
        <span class="bi-item">溢价率 <PctText :value="quad.info.premium" /></span>
        <span class="bi-item">转股价值 {{ quad.info.convert_value ?? "-" }}</span>
        <span class="bi-item">转股价 {{ quad.info.convert_price ?? "-" }}</span>
        <span class="bi-item">正股 {{ quad.info.stock_name || "-" }}
          <PctText :value="quad.info.stock_chg" /></span>
        <span class="bi-item">板块 {{ quad.info.sector || "-" }}
          <PctText v-if="quad.info.sector_chg5 != null" :value="quad.info.sector_chg5" /></span>
        <!-- 归因档案：方法论待落地 #1 — 日线对齐 60 天相关性，判断「跟谁动」 -->
        <span v-if="quad.info.attribution?.ok" class="attr-badge"
              :class="quad.info.attribution.dominant === 'stock' ? 'stock'
                     : quad.info.attribution.dominant === 'index' ? 'index' : 'both'">
          {{ quad.info.attribution.dominant === "stock" ? "🟢 跟正股动"
            : quad.info.attribution.dominant === "index" ? "🔵 跟大盘动" : "⚪ 弱联动" }}
          正股{{ quad.info.attribution.corr_stock?.toFixed(2) ?? "-" }}/指数{{ quad.info.attribution.corr_index?.toFixed(2) ?? "-" }}
        </span>
      </div>
      <el-card v-if="bondRisk || riskLoading" shadow="never" class="bond-risk-card">
        <div class="risk-head">
          <b>转债风险画像</b>
          <el-tag v-if="bondRisk" :type="bondRisk.level === '高风险' ? 'danger' :
                   bondRisk.level === '中高风险' ? 'warning' :
                   bondRisk.level === '数据不足' ? 'info' : 'success'" size="small">
            {{ bondRisk.level }}{{ bondRisk.score == null ? '' : ` · ${bondRisk.score}/100` }}
          </el-tag>
          <span v-else class="hint">正在评估…</span>
          <span v-if="bondRisk" class="risk-coverage">数据覆盖 {{ Math.round(bondRisk.coverage * 100) }}%</span>
        </div>
        <div v-if="bondRisk" class="risk-factors">
          <el-tooltip v-for="factor in bondRisk.factors" :key="factor.name"
                      :content="factor.detail" placement="top">
            <el-tag size="small" effect="plain"
                    :type="factor.severity === 'high' ? 'danger' :
                           factor.severity === 'medium' ? 'warning' : 'info'">
              {{ factor.name }} {{ factor.score }}/{{ factor.max_score }}
            </el-tag>
          </el-tooltip>
        </div>
        <div v-if="bondRisk?.lifecycle" class="risk-missing">
          <b>生命周期：</b>
          <el-tag size="small" :type="bondRisk.lifecycle.status === 'blocked' ? 'danger' :
                   bondRisk.lifecycle.status === 'review_required' ? 'warning' : 'success'">
            {{ bondRisk.lifecycle.status === 'blocked' ? '交易受限' :
               bondRisk.lifecycle.status === 'review_required' ? '需核实' : '未发现硬阻断' }}
          </el-tag>
          <span>买入门禁：{{ bondRisk.lifecycle.block_buy ? '阻断' : '未触发' }}；
            卖出门禁：{{ bondRisk.lifecycle.block_sell ? '阻断' : '未触发' }}；
            事件数据覆盖 {{ Math.round(bondRisk.lifecycle.coverage * 100) }}%</span>
          <div v-for="item in bondRisk.lifecycle.blockers" :key="item">⛔ {{ item }}</div>
          <div v-for="item in bondRisk.lifecycle.alerts" :key="item.code">⚠ {{ item.message }}</div>
        </div>
        <div v-if="bondRisk?.lifecycle?.missing_fields.length" class="risk-missing">
          生命周期数据缺口：{{ bondRisk.lifecycle.missing_fields.join('、') }}
        </div>
        <div v-if="bondRisk?.missing_fields.length" class="risk-missing">
          风险评分数据缺失：{{ bondRisk.missing_fields.join('、') }}
        </div>
        <div class="risk-disclaimer">规则化风险筛查，不是违约概率或收益预测；强赎价格接近度不代表累计触发条件已满足。</div>
      </el-card>
      <!-- 布局（对标东财客户端）：转债大图独占上区（东财式多面板：K线/分时+VOL+MACD+KDJ+RSI），
           正股/上证/创业板下排小图。可见性仍由「显示图表」勾选控制。 -->
        <div v-show="chartVisible.bond" class="quad-cell bond-zone">
        <div class="quad-title">
          <span>转债 {{ code }} {{ period === "1" ? (minuteView === "minute" ? "· 分时" : "· K线") : "" }}</span>
          <!-- 1分钟视图切换：分时（价格线+均价） / K线（蜡烛+全套指标） -->
          <el-radio-group v-if="period === '1'" v-model="minuteView" size="small"
                          class="minute-view-switch">
            <el-radio-button value="minute">分时</el-radio-button>
            <el-radio-button value="candle">K线</el-radio-button>
          </el-radio-group>
          <!-- 自选主入口（用户反馈：侧栏小星标太隐蔽）——当前券一键加/删自选 -->
          <span class="fav-main" :class="{ on: isFav(code) }"
                :title="isFav(code) ? '点击移出自选' : '点击加入自选'"
                @click="toggleFav(code)">{{ isFav(code) ? "★ 已自选" : "☆ 加自选" }}</span>
        </div>
        <div ref="bondChartWrapRef" class="bond-chart-wrap" tabindex="0"
             :aria-label="chartEngine === 'kline' ? 'K线图键盘操作区域：上下缩放，左右切换周期' : '转债K线图'"
             @pointerdown="focusBondChart" @keydown="handleBondChartKeydown">
          <!-- 1分钟分时必须保留 ECharts 的价格线/均价线；KLineChart 当前验证蜡烛图模式。 -->
          <KLineChartPanel ref="bondKlineRef"
                           v-if="chartEngine === 'kline' && !(period === '1' && minuteView === 'minute')"
                           :chart="bondChartData" :code="code" :period="period"
                           :swings="showSwings ? bondSwingsView : []" :sr-lines="bondSRLines"
                           :render-version="chartRenderVersion" :data-version="chartDataVersion"
                           @visible-range-change="onKlineVisibleRangeChange"
                           @crosshair-change="onKlineCrosshairChange" />
          <EastMoneyPanels v-else ref="bondPanelsRef" :chart="bondChartData" :mode="bondMode"
                           :render-version="chartRenderVersion" :data-version="chartDataVersion"
                           :swings="showSwings ? bondSwingsView : []" :sr-lines="bondSRLines" />
          <!-- 快捷下单浮层（UX 清单：图表页直达交易，预填代码/方向） -->
          <div class="quick-trade">
            <span class="qt-price">{{ quad?.info?.bond_price != null
              ? quad.info.bond_price.toFixed(3) : "-" }}</span>
            <el-button size="small" type="danger" plain @click="quickTrade('buy')">买入</el-button>
            <el-button size="small" type="success" plain @click="quickTrade('sell')">卖出</el-button>
          </div>
        </div>
      </div>
      <div v-if="miniCols > 0" class="mini-zone"
           :style="{ gridTemplateColumns: `repeat(${miniCols}, 1fr)` }">
        <div v-show="chartVisible.stock" class="quad-cell">
          <div class="quad-title">正股 {{ quad?.info?.stock_name || "-" }}
            <!-- 小图独立周期：默认跟随主图，可单独切换 -->
            <el-select v-model="miniPeriodSel.stock" size="small" style="width:92px" placeholder="跟随主图"
                       class="mini-period" @click.stop>
              <el-option value="" label="跟随主图" />
              <el-option v-for="p in periods" :key="p.v" :value="p.v" :label="p.label" />
            </el-select>
          </div>
          <div ref="stockEl" class="quad-chart" /></div>
        <div v-show="chartVisible.sh" class="quad-cell">
          <div class="quad-title">上证指数
            <el-select v-model="miniPeriodSel.sh" size="small" style="width:92px" placeholder="跟随主图"
                       class="mini-period" @click.stop>
              <el-option value="" label="跟随主图" />
              <el-option v-for="p in periods" :key="p.v" :value="p.v" :label="p.label" />
            </el-select>
          </div>
          <div ref="shEl" class="quad-chart" /></div>
        <div v-show="chartVisible.cyb" class="quad-cell">
          <div class="quad-title">创业板指
            <el-select v-model="miniPeriodSel.cyb" size="small" style="width:92px" placeholder="跟随主图"
                       class="mini-period" @click.stop>
              <el-option value="" label="跟随主图" />
              <el-option v-for="p in periods" :key="p.v" :value="p.v" :label="p.label" />
            </el-select>
          </div>
          <div ref="cybEl" class="quad-chart" /></div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.toolbar { display: flex; gap: 8px; align-items: center; margin-bottom: 8px;
  flex-wrap: wrap; }
.settings-pane { display: flex; flex-direction: column; gap: 10px; }
.settings-row { display: flex; align-items: center; gap: 10px; font-size: 13px; }
.side-rail { width: 22px; flex-shrink: 0; cursor: pointer; user-select: none;
  display: flex; align-items: center; justify-content: center;
  background: var(--el-bg-color); border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px; color: var(--el-text-color-secondary); font-size: 14px; }
.side-rail:hover { background: var(--el-fill-color-light); }
/* 转债大图上区（flex 比例 7）+ 下排小图区（比例 3）：空间向主图倾斜 */
.bond-zone { flex: 7; min-height: 0; }
.bond-chart-wrap { flex: 1; min-height: 0; position: relative; outline: none; }
.bond-chart-wrap:focus-visible { box-shadow: inset 0 0 0 1px var(--el-color-primary); }
.chart-key-hint { color: var(--el-text-color-secondary); font-size: 11px; white-space: nowrap; }
.mini-zone { display: grid; gap: 8px; flex: 3; min-height: 0; }
.quad-cell { background: var(--el-bg-color); border-radius: 6px; position: relative;
  border: 1px solid var(--el-border-color-lighter); padding: 4px;
  display: flex; flex-direction: column; min-height: 0; }
/* 快捷下单浮层：贴在转债主图右上角，不遮挡 K 线主体 */
.quick-trade { position: absolute; top: 4px; right: 10px; z-index: 5;
  display: flex; align-items: center; gap: 6px;
  background: var(--el-bg-color-overlay); border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px; padding: 2px 8px; opacity: 0.92; }
.qt-price { font-size: 13px; font-weight: 700; }
.quad-title { font-size: 11px; color: var(--el-text-color-secondary); padding-left: 8px; flex-shrink: 0;
  display: flex; align-items: center; gap: 10px; }
/* 小图周期下拉：紧凑放在标题行内 */
.mini-period { margin-left: auto; }
.mini-period :deep(.el-input__inner) { font-size: 11px; height: 20px; line-height: 20px; }
/* 大图标题栏自选按钮：主入口，明显于侧栏小星标 */
.fav-main { font-size: 12px; cursor: pointer; user-select: none; color: var(--el-text-color-placeholder); }
.fav-main:hover { color: #f1c40f; }
.fav-main.on { color: #f1c40f; font-weight: 600; }
.fav-empty { font-size: 12px; color: var(--el-text-color-secondary); padding: 10px 8px;
  line-height: 1.6; }
.quad-chart { flex: 1; min-height: 0; width: 100%; }
.right-pane { display: flex; flex-direction: column; flex: 1; min-width: 0; min-height: 0; }
.side-item { display: flex; gap: 8px; padding: 4px 6px; font-size: 12px;
  cursor: pointer; border-radius: 4px; }
.side-item:hover { background: var(--el-fill-color-light); }
.side-item.active { background: var(--el-color-primary-light-9); }
/* 需求4（2026-12-01）：侧栏排序条 + 双行紧凑列表 */
.side-sortbar { display: flex; gap: 4px; margin-bottom: 6px; flex-wrap: wrap;
  align-items: center; }
.sort-chip { font-size: 12px; padding: 2px 7px; border-radius: 10px; cursor: pointer;
  color: var(--el-text-color-secondary); background: var(--el-fill-color-lighter);
  user-select: none; border: 1px solid transparent; }
.sort-chip:hover { color: var(--el-color-primary); }
.sort-chip.on { color: #fff; background: var(--el-color-primary); border-color: var(--el-color-primary); }
.filter-chip { border: 1px dashed var(--el-border-color); background: transparent; }
.side-filter { display: flex; flex-direction: column; gap: 8px; }
.sf-row { display: flex; align-items: center; justify-content: space-between; font-size: 12px; }
.side-item-2l { flex-direction: column; gap: 1px; padding: 5px 6px; }
.si-line1 { display: flex; gap: 6px; align-items: center; width: 100%; }
.si-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; font-weight: 500; }
.si-line2 { display: flex; gap: 8px; align-items: center; width: 100%;
  padding-left: 19px; font-size: 11px; color: var(--el-text-color-secondary);
  font-variant-numeric: tabular-nums; }
/* 自选星标：金色实心=已自选，灰色空心=未自选 */
.fav-star { cursor: pointer; font-size: 13px; color: var(--el-text-color-placeholder);
  user-select: none; }
.fav-star.on { color: #f1c40f; }
.fav-star:hover { transform: scale(1.2); }
.sr-label { font-size: 11px; color: var(--el-text-color-secondary); margin-right: 4px; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
/* 转债信息栏（右侧上部，自左侧栏移入）：一行横排关键档案，窄屏自动换行 */
.bond-info-bar { display: flex; align-items: center; gap: 14px; flex-wrap: wrap;
  font-size: 12px; padding: 5px 10px; margin-bottom: 8px;
  background: var(--el-bg-color); border: 1px solid var(--el-border-color-lighter);
  border-radius: 6px; }
.bi-name { font-size: 14px; font-weight: 700; }
.bi-code { color: var(--el-text-color-secondary); }
.bi-item { display: inline-flex; align-items: center; gap: 4px;
  color: var(--el-text-color-regular); }
.bi-price { font-size: 14px; font-variant-numeric: tabular-nums; }
/* 归因标签（方法论待落地 #1）：信息栏行内展示 dominant + 两端相关系数 */
.attr-badge { font-size: 11px; font-weight: 700; padding: 1px 6px; border-radius: 10px; }
.attr-badge.stock { background: #e8f5e9; color: #2e7d32; }
.attr-badge.index { background: #e3f2fd; color: #1565c0; }
.attr-badge.both { background: #fafafa; color: #757575; }

.bond-risk-card { margin: 6px 0 8px; }
.risk-head { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.risk-coverage { color:var(--el-text-color-secondary); font-size:12px; margin-left:auto; }
.risk-factors { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }
.risk-missing,.risk-disclaimer { color:var(--el-text-color-secondary); font-size:11px; margin-top:6px; }
.right-pane.run-replay-mode > :not(.run-replay-card) { display: none !important; }
.run-replay-card { width: 100%; }
</style>
