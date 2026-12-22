<script setup lang="ts">
import WorkflowStageNav from "@/components/strategy-workbench/WorkflowStageNav.vue";
/** 策略回测工作台：单只/组合/T+0日内回放/策略库/多规律融合。
    T+0 回放复用 KLineMultiPanel（K线+买卖点+五指标面板+每轮收益）。 */
import { computed, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import type { DaytradeResult } from "@/api/types";

interface SingleResult {
  metrics: { total_return: number; max_drawdown: number; win_rate: number; trades: number };
  equity: { times: string[]; values: number[] };
  trades: { entry_time: string; exit_time: string; entry_price: number; exit_price: number;
            shares: number; pnl: number; ret: number; reason: string }[];
  data_range: string[]; bars: number;
  kline: { times: string[]; ohlc: number[][]; volume: number[] };
  indicators: { ma5: number[]; ma20: number[]; dif: number[]; dea: number[]; hist: number[];
                kdj_k: number[]; kdj_d: number[]; kdj_j: number[]; rsi: (number | null)[] };
  trade_marks: { i: number; kind: "buy" | "sell"; price: number; ret: number }[];
}
const single = ref<SingleResult | null>(null);
import { useMarketStore } from "@/stores/market";
import ConvertibleBondSelector from "@/components/ConvertibleBondSelector.vue";
import KLineMultiPanel from "@/components/KLineMultiPanel.vue";
import FusionEquityChart from "@/components/FusionEquityChart.vue";

type Mode = "single" | "portfolio" | "daytrade" | "combo" | "lab" | "fusion" | "oversold" | "macd";
const mode = ref<Mode>("fusion");
const fusionWorkspaceTab = ref("build");

// ---- 日内组合一键回测（合成组合 = macd_only 50% + strong 50%，2026-11-20 回测定论）----
interface ComboMetrics { total_ret: number; ann_ret: number; max_dd: number; day_win: number; active_days: number }
interface ComboReport {
  combined: { dates: string[]; rets: number[]; equity: number[]; metrics: ComboMetrics };
  variants: Record<string, Record<string, { total_ret: number; ann_ret: number; max_dd: number; day_win: number }> | undefined>;
  trades: { date: string; code: string; mode?: string; ret: number; reason?: string }[];
  generated_at: string;
}
const comboJob = ref<{ running: boolean; phase: string; started_at: string | null;
                       finished_at: string | null; fresh?: Record<string, boolean> } | null>(null);
const comboReport = ref<ComboReport | null>(null);
const comboPolling = ref<number | null>(null);

async function loadComboStatus() {
  try {
    comboJob.value = await apiGet("/api/backtest/intraday-combo/status");
    const job = comboJob.value;
    if (!job) return;
    if (job.running && !comboPolling.value) return;
    if (!job.running && comboPolling.value) {
      window.clearInterval(comboPolling.value);
      comboPolling.value = null;
      await loadComboReport();   // 刚完成 → 自动拉报告
    }
  } catch { /* 服务不可达静默 */ }
}
async function loadComboReport() {
  try { comboReport.value = await apiGet("/api/backtest/intraday-combo/report"); }
  catch { comboReport.value = null; }   // 尚无结果静默
}
async function runCombo() {
  try {
    await apiPost("/api/backtest/intraday-combo/run", {});
    ElMessage.success("回测已启动，后台运行约 5~15 分钟");
    comboPolling.value = window.setInterval(loadComboStatus, 3000);
    await loadComboStatus();
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
}
function comboPct(v: number | null | undefined, digits = 2): string {
  return v == null ? "-" : (v > 0 ? "+" : "") + (v * 100).toFixed(digits) + "%";
}
const comboDailyRows = computed(() =>
  (comboReport.value?.combined.dates ?? []).map((d, i) => ({
    date: d, ret: comboReport.value?.combined.rets[i] ?? 0,
    equity: comboReport.value?.combined.equity[i] ?? 1,
  })));
const route = useRoute();
function openReplayKline(row: any) {
  const bondCode = String(typeof row === "string" ? row : row?.code || "");
  if (!/^\d{6}$/.test(bondCode)) return;
  const entryTime = String(row?.entry_time || row?.entry_at || "");
  const exitTime = String(row?.exit_time || row?.exit_at || "");
  const fallbackDay = String(row?.date || row?.day || "");
  const startDay = (entryTime || fallbackDay || exitTime).slice(0, 10);
  const endDay = (exitTime || fallbackDay || entryTime).slice(0, 10);
  const query: Record<string, string> = { code: bondCode };
  if (/^\d{4}-\d{2}-\d{2}$/.test(startDay)) {
    query.source = "backtest-replay";
    query.start_day = startDay;
    query.end_day = /^\d{4}-\d{2}-\d{2}$/.test(endDay) ? endDay : startDay;
    if (entryTime) query.entry_time = entryTime;
    if (exitTime) query.exit_time = exitTime;
    if (row?.entry_price != null) query.entry_price = String(row.entry_price);
    if (row?.exit_price != null) query.exit_price = String(row.exit_price);
  }
  void router.push({ path: "/detail", query });
}
const router = useRouter();
// 支持从其它视图跳转带 code（图表页直达等场景）
const code = ref(String(route.query.code || ""));
interface MacdCrossoverResult {
  code: string; name: string; period: string; higher_period: string; bars: number;
  warmup_bars: number; data_start: string; data_end: string;
  execution: { signal: string; fill: string; higher_timeframe_available_after_close: boolean;
    slippage: number; commission: number; min_commission: number; lot_size: number; max_loss_guard: number };
  volume_quality: { "5m_trusted_ratio": number; "30m_trusted_ratio": number };
  results: { variant: string; variant_name: string; description: string; total_return: number;
    final_equity: number; realized_pnl: number; unrealized_pnl: number; max_drawdown: number;
    exit_fills: number; win_rate: number; profit_factor: number | null; skipped_entries: number;
    open_position: { quantity: number; entry_time: string | null };
    potential_upside_after_exit: Record<string, number>;
    potential_drawdown_after_exit: Record<string, number>;
    exit_details: { signal_time: string; fill_time: string; fill_price: number; quantity: number;
      pnl: number; return: number; reason: string; potential_upside_3bar: number | null;
      potential_upside_6bar: number | null; potential_upside_12bar: number | null;
      potential_drawdown_3bar: number | null; potential_drawdown_6bar: number | null;
      potential_drawdown_12bar: number | null }[] }[];
  interpretation: { potential_upside_after_exit: string; potential_drawdown_after_exit: string; higher_timeframe_alignment: string };
}
const macdCash = ref(100000);
const macdPositionPct = ref(100);
const macdStart = ref("2026-12-04");
const macdEnd = ref("2026-12-08");
const macdLoading = ref(false);
const macdResult = ref<MacdCrossoverResult | null>(null);
async function runMacdCrossover() {
  if (!/^\d{6}$/.test(code.value)) {
    ElMessage.warning("请先选择一只可转债");
    return;
  }
  macdLoading.value = true;
  macdResult.value = null;
  try {
    macdResult.value = await apiPost("/api/backtest/macd-crossover", {
      code: code.value, period: "5", initial_cash: macdCash.value,
      position_pct: macdPositionPct.value,
      start: macdStart.value || undefined, end: macdEnd.value || undefined,
    });
    ElMessage.success("多周期MACD卖飞归因实验完成");
  } catch (e) {
    ElMessage.error((e as Error).message);
  } finally {
    macdLoading.value = false;
  }
}
function macdPct(value: number | null | undefined) {
  return value == null ? "-" : `${value >= 0 ? "+" : ""}${(value * 100).toFixed(2)}%`;
}

onMounted(() => {
  if (!code.value && market.currentBond) code.value = market.currentBond;
  const incoming = String(route.query.codes || "").split(/[,，\s]+/)
    .map(v => v.trim()).filter(v => /^\d{6}$/.test(v)).slice(0, 10);
  if (incoming.length) {
    strategyCodes.value = incoming;
    portfolioCodes.value = incoming;
    mode.value = "fusion";          // 策略库已并入策略实验室（2026-11-20 整理）
    fusionWorkspaceTab.value = "lab";
    if (incoming.length === 1) code.value = incoming[0];
  }
});
const dtDate = ref("");
const dayPeriod = ref("5");
const period = ref("daily");
const market = useMarketStore();
const running = ref(false);
const dtResult = ref<DaytradeResult | null>(null);
interface StrategyMeta {
  key: string; name: string; description: string; evidence: string;
  timeframe: string; kind: "trade" | "event"; optimizable: boolean; min_trades: number;
  params: { key: string; label: string; default: number; values: number[] }[];
}
interface StrategyRunResult {
  strategy: string; name: string; kind: "trade" | "event";
  metrics?: { total_return: number; max_drawdown: number; sharpe: number;
              trades: number; win_rate: number; profit_factor: number | null };
  per_code?: { code: string; total_return?: number; max_drawdown?: number;
               trades?: number; win_rate?: number }[];
  event?: { name: string; n: number; mean_next: number | null;
            win_rate: number | null; down_prob: number | null }[];
  trades?: { code?: string; entry_time?: string; exit_time?: string;
             pnl?: number; ret?: number; reason?: string }[];
}
interface SavedFusionStrategy {
  strategy_id: string; version: number; name: string; description: string;
  config: Record<string, unknown>; execution: Record<string, unknown>; updated_at: string;
}
interface FusionAblationResult {
  strategy_id: string; strategy_version: number; strategy_name: string;
  method: string; codes: string[]; skipped: string[];
  data_ranges: Record<string, string[]>; note: string;
  variants: { key: string; label: string; dimensions: string[]; removed_dimensions: string[];
    metrics: { total_return: number; max_drawdown: number; sharpe: number; trades: number;
      win_rate: number; profit_factor: number | null };
    trades: number; positive_trades: number; positive_bond_ratio: number | null;
    mean_bond_return: number | null; worst_bond_return: number | null;
    per_bond: { code: string; total_return: number; trades: number; win_rate: number }[];
    rejected_entries: number; max_exposure: number;
    return_delta_vs_baseline: number | null; drawdown_delta_vs_baseline: number | null;
    benchmark_buy_hold: number }[];
}
interface FusionMarketRegimeResult {
  strategy_id: string; strategy_version: number; strategy_name: string;
  method: string; index_code: string; index_bars: number; index_range: string[];
  regime_thresholds: Record<string, string>; regime_bar_counts: Record<string, number>;
  codes: string[]; skipped: string[]; note: string;
  scenarios: { regime: string; bars: number; trades: number; positive_trades: number;
    rejected_entries: number; max_exposure: number; benchmark_buy_hold: number;
    interpretation: string; metrics: { total_return: number; max_drawdown: number;
      sharpe: number; trades: number; win_rate: number; profit_factor: number | null } }[];
}
interface FusionCostStressResult {
  strategy_id: string; strategy_version: number; strategy_name: string;
  codes: string[]; skipped: string[]; note: string;
  data_ranges: Record<string, string[]>; scenarios: { cost_multiplier: number; commission: number; slippage: number;
    metrics: { total_return: number; max_drawdown: number; sharpe: number;
      trades: number; win_rate: number; profit_factor: number | null };
    trades: number; benchmark_buy_hold: number; max_exposure: number;
    rejected_entries: number }[];
}
interface FusionRegimeMatrixResult {
  strategy_id: string; strategy_version: number; strategy_name: string; index_code: string;
  method: string; cell_count: number; codes: string[]; skipped: string[];
  validation: { initial_history_ratio: number; n_splits: number; completed_folds: number;
    config_frozen: boolean; folds: { fold: number; test_start: string; test_end: string; cell_count: number }[]; note: string };
  dimensions: string[]; regimes: string[]; cost_multipliers: number[];
  summaries: { variant: string; regime: string; risk_profile: string; cost_multiplier: number;
    completed_folds: number; positive_folds: number; positive_fold_ratio: number;
    mean_return: number; median_return: number; worst_return: number;
    mean_max_drawdown: number; worst_max_drawdown: number; total_trades: number;
    mean_max_exposure: number }[];
  cells: { fold: number; variant: string; variant_label: string; regime: string;
    risk_profile: string; position_scale: number; max_position_pct: number;
    max_total_exposure: number; stop_loss: number; take_profit: number;
    max_hold_bars: number; cost_multiplier: number; trades: number;
    metrics: { total_return: number; max_drawdown: number; sharpe: number; win_rate: number } }[];
  note: string;
}
interface FusionWalkForwardResult {
  strategy_id: string; strategy_version: number; strategy_name: string;
  validation: {
    method: string; initial_history_ratio: number; total_folds: number; completed_folds: number;
    positive_folds: number; positive_fold_ratio: number | null;
    mean_fold_return: number | null; median_fold_return: number | null;
    worst_fold_return: number | null; mean_fold_max_drawdown: number | null;
    worst_fold_max_drawdown: number | null; total_trades: number; return_basis: string;
  };
  folds: { fold: number; test_start: string; test_end: string; status: string; reason?: string;
    codes?: string[]; metrics?: { total_return: number; max_drawdown: number; sharpe: number;
      trades: number; win_rate: number; profit_factor: number | null };
    trades?: number; rejected_entries?: number; max_exposure?: number }[];
  skipped: string[];
}
interface FusionPortfolioResult extends PortfolioResult {
  strategy: string; strategy_id: string; strategy_version: number;
  codes: string[]; skipped: string[]; execution: Record<string, unknown>; note: string;
  data_ranges: Record<string, string[]>; stock_linkage: Record<string, { available: boolean; match_ratio: number; data_coverage?: number; missing_bars?: number }>;
}
interface FusionResult {
  strategy: string; code: string; bars: number; signal_count: number;
  stock_linkage_available: boolean; stock_linkage_match_ratio: number;
  stock_linkage_data_coverage?: number; stock_linkage_missing_bars?: number;
  score_scope?: string; score_dimensions?: string[]; score_weights?: Record<string, number>;
  data_range: string[]; note: string;
  metrics: { total_return: number; max_drawdown: number; sharpe: number;
    trades: number; win_rate: number; profit_factor: number | null };
  execution: { cash: number; stop_loss: number; take_profit: number;
    max_hold_bars: number; intraday_only: boolean; cost_model: string; fill_rule: string };
  dimension_hits: Record<string, number>;
  trades: { entry_time?: string; exit_time?: string; entry_price?: number;
    exit_price?: number; pnl?: number; ret?: number; reason?: string }[];
  equity: { times: string[]; values: number[] };
}
interface OptimizeResult {
  error?: string; verdict?: string; passed?: boolean;
  recommended_params?: Record<string, number>;
  train?: { n: number; mean_ret: number | null; total_return: number };
  test?: { n: number; mean_ret: number | null; total_return: number };
  guards?: { name: string; ok: boolean; detail: string }[];
}
interface WalkForwardResult {
  verdict: string; return_basis: string; skipped?: string[];
  oos_summary: { valid_folds: number; total_folds: number; trades: number;
    weighted_mean_trade_return: number | null; positive_folds: number;
    positive_fold_ratio: number | null; mean_fold_security_return: number | null };
  folds: { fold: number; test_start: string; test_end: string; status: string;
    train?: { n: number; mean_ret: number | null } | null;
    test?: { n: number; mean_ret: number | null; total_return: number } | null;
    selected_params?: Record<string, number> | null }[];
}
const strategies = ref<StrategyMeta[]>([]);
const selectedStrategy = ref("");
const strategyCodes = ref<string[]>([]);
const strategyResult = ref<StrategyRunResult | null>(null);
const optimizeResult = ref<OptimizeResult | null>(null);
const walkForwardResult = ref<WalkForwardResult | null>(null);
const fusionResult = ref<FusionResult | null>(null);
const fusionTrend = ref<string[]>(["ma20_above", "ma20_rising"]);
const fusionMomentum = ref<string[]>(["macd_turn_up", "kdj_turn_up"]);
const fusionVolume = ref<string[]>(["volume_surge"]);
const fusionVwap = ref<string[]>([]);
const fusionStock = ref<string[]>(["stock_bond_aligned_up", "bond_outperforming_stock_while_stock_rising"]);
const fusionVolatility = ref<string[]>(["range_expand"]);
const fusionPriceAction = ref<string[]>([]);
const fusionModes = ref<Record<string, "all" | "any">>({ trend: "all", momentum: "any", volume: "any", vwap: "any", volatility: "any", price_action: "any", stock_linkage: "any" });
const fusionRequired = ref<string[]>(["trend", "momentum"]);
const fusionWeights = ref<Record<string, number>>({ trend: 1, momentum: 1, volume: 1, vwap: 1, volatility: 1, price_action: 1, stock_linkage: 1 });
const fusionMinScore = ref(0.5);
const fusionScoreScope = ref<"optional_dimensions" | "all_dimensions">("optional_dimensions");
const fusionExitMode = ref<"all" | "any">("any");
const fusionExitConditions = ref<string[]>(["macd_bear", "ma20_falling"]);
const fusionNormalizedWeights = computed<Record<string, number>>(() => {
  const conditions: Record<string, string[]> = {
    trend: fusionTrend.value, momentum: fusionMomentum.value, volume: fusionVolume.value,
    volatility: fusionVolatility.value, vwap: fusionVwap.value,
    price_action: fusionPriceAction.value, stock_linkage: fusionStock.value,
  };
  const scoring = Object.keys(conditions).filter(key => conditions[key].length
    && (fusionScoreScope.value === "all_dimensions" || !fusionRequired.value.includes(key)));
  const total = scoring.reduce((sum, key) => sum + Math.max(0, Number(fusionWeights.value[key] ?? 1)), 0);
  return Object.fromEntries(scoring.map(key => [
    key, total > 0 ? Math.max(0, Number(fusionWeights.value[key] ?? 1)) / total : 0,
  ]));
});
const fusionLogicPreview = computed(() => {
  const names: Record<string, string> = {
    trend: "趋势", momentum: "动量", stock_linkage: "正股联动",
    volume: "成交量", vwap: "VWAP", volatility: "波动", price_action: "价格行为",
  };
  const required = fusionRequired.value.map(key => names[key]).filter(Boolean);
  const scored = Object.keys(fusionNormalizedWeights.value).map(key =>
    names[key] + " " + (fusionNormalizedWeights.value[key] * 100).toFixed(1) + "%");
  return "硬条件：" + (required.join(" AND ") || "未设置")
    + "；评分：" + (scored.join(" + ") || "无可选评分维度")
    + "；门槛：" + (fusionScoreScope.value === "optional_dimensions" ? "可选维度" : "全部维度")
    + " ≥ " + fusionMinScore.value.toFixed(2);
});
const fusionMaxHold = ref(12);
const fusionStopLoss = ref(2);
const fusionTakeProfit = ref(3);
const fusionStrategyName = ref("趋势动量正股共振");
const fusionStrategyDescription = ref("趋势与动量作为必选硬条件；可按需启用 VWAP 回踩、正股联动、成交量、波动和价格行为参与可选维度加权评分");
const savedFusionStrategies = ref<SavedFusionStrategy[]>([]);
const selectedFusionStrategyId = ref("");
const fusionPortfolioCodes = ref<string[]>([]);
const fusionPortfolioResult = ref<FusionPortfolioResult | null>(null);
const fusionWalkForwardResult = ref<FusionWalkForwardResult | null>(null);
const fusionCostStressResult = ref<FusionCostStressResult | null>(null);
const fusionAblationResult = ref<FusionAblationResult | null>(null);
const fusionMarketRegimeResult = ref<FusionMarketRegimeResult | null>(null);
const fusionRegimeMatrixResult = ref<FusionRegimeMatrixResult | null>(null);
const fusionMarketIndex = ref("000001");
const fusionPortfolioCash = ref(100000);
const fusionPortfolioMaxPositions = ref(5);
const fusionPortfolioMaxPositionPct = ref(20);
const fusionPortfolioMaxExposurePct = ref(95);

const portfolioCodes = ref<string[]>([]);
const portfolioPoolId = ref<string | null>(null);
const portfolioPeriod = ref("daily");
const portfolioCash = ref(100000);
const portfolioMaxPositions = ref(5);
const portfolioMaxPositionPct = ref(20);
const portfolioMaxExposurePct = ref(95);
interface PortfolioResult {
  universe_model?: string;
  metrics: { total_return: number; annualized_return?: number; max_drawdown: number;
             sharpe: number; trades: number; win_rate: number; profit_factor: number | null;
             final_equity?: number; cash?: number; max_exposure?: number; rejected_entries?: number };
  account?: { model: string; initial_cash: number; ending_cash: number; open_positions: number;
              max_positions: number; max_position_pct: number; max_total_exposure: number;
              max_exposure_seen: number; rejected_entries: number;
              execution_model?: {
                signal_confirmation: string; entry_execution: string; exit_execution: string;
                daily_open_gap_limit: string; zero_volume_bar: string; partial_fills: string;
                volume_participation: string;
                costs?: { commission_rate: number; minimum_commission: number;
                  sell_stamp_tax_rate: number; slippage_rate: number; lot_size: number };
              };
              open_holdings?: { code: string; shares: number; entry_time: string;
                entry_price: number; mark_price: number; market_value: number; unrealized_pnl: number }[] };
  per_bond: { code: string; total_return: number; max_drawdown: number | null;
              sharpe: number | null; trades: number; win_rate: number; realized_pnl?: number }[];
  significance: { n: number; clusters?: number; verdict: string; p_value: number | null;
                  ci95: number[] | null; benchmark_buy_hold: number; strategy_return: number;
                  method_note?: string };
  equity: { times: string[]; values: number[] };
  trades: Record<string, unknown>[];
}
const portfolioResult = ref<PortfolioResult | null>(null);

interface MarketSourceDiagnosticRow {
  host: string; case: string; label: string; ok: boolean; http_status?: number;
  records?: number; total?: number | null; latency_ms: number;
  missing_required_fields?: string[]; error?: string;
}
interface MarketSourceDiagnostics {
  tested_at: string; note: string;
  summary: Record<string, { available_cases: number; total_cases: number; avg_latency_ms: number }>;
  results: MarketSourceDiagnosticRow[];
}
const marketSourceDiagnostics = ref<MarketSourceDiagnostics | null>(null);
const sourceDiagnosticsLoading = ref(false);
async function diagnoseMarketSources() {
  sourceDiagnosticsLoading.value = true;
  try {
    marketSourceDiagnostics.value = await apiGet<MarketSourceDiagnostics>(
      "/api/market/data-source/diagnostics"
    );
  } catch (error) {
    ElMessage.error((error as Error).message || "行情源诊断失败");
    marketSourceDiagnostics.value = null;
  } finally {
    sourceDiagnosticsLoading.value = false;
  }
}
interface UlistFieldStat {
  non_null: number; distinct_count: number; value_type: string[];
  samples: string[]; numeric_min: number | null; numeric_max: number | null;
}
interface UlistVariantResult {
  invt: string; fltt: string; ut_name: string; ok: boolean; records?: number;
  total?: number | null; latency_ms: number; error?: string;
  raw_samples?: Record<string, unknown>[]; field_stats?: Record<string, UlistFieldStat>;
}
interface UlistCrossCheckItem {
  code: string; name: string; ulist_timestamp?: unknown; clist_timestamp?: unknown;
  ulist_date?: unknown; clist_date?: unknown;
  ulist_values: Record<string, unknown>; clist_values: Record<string, unknown>;
  ulist_minus_clist: Record<string, number | null>;
}
interface UlistDiagnostics {
  tested_at: string; endpoint: string; note: string; secids: string[];
  results: UlistVariantResult[];
  clist_cross_check?: {
    ok: boolean; matched: number; clist_total?: number | null;
    clist_returned?: number; error?: string; note?: string;
    items: UlistCrossCheckItem[];
  };
}
const ulistDiagnostics = ref<UlistDiagnostics | null>(null);
const ulistDiagnosticsLoading = ref(false);
const ulistVariantIndex = ref(0);
const selectedUlistVariant = computed(() =>
  ulistDiagnostics.value?.results[ulistVariantIndex.value] || null
);
const ulistFieldRows = computed(() =>
  Object.entries(selectedUlistVariant.value?.field_stats || {})
    .map(([field, stat]) => ({ field, ...stat }))
);
async function diagnoseUlistFields() {
  ulistDiagnosticsLoading.value = true;
  try {
    const params = new URLSearchParams();
    const selectedCodes = [...new Set(portfolioCodes.value)];
    if (selectedCodes.length > 30) {
      ElMessage.info("ulist 单次诊断最多30只，已取当前选择的前30只作为样本");
    }
    selectedCodes.slice(0, 30).forEach(code =>
      params.append("secids", (code.startsWith("11") ? "1." : "0.") + code)
    );
    const suffix = params.toString() ? "?" + params.toString() : "";
    ulistDiagnostics.value = await apiGet<UlistDiagnostics>(
      "/api/market/ulist/diagnostics" + suffix
    );
    ulistVariantIndex.value = Math.max(0, ulistDiagnostics.value.results.findIndex(row => row.ok));
  } catch (error) {
    ElMessage.error((error as Error).message || "批量行情字段诊断失败");
    ulistDiagnostics.value = null;
  } finally {
    ulistDiagnosticsLoading.value = false;
  }
}
interface BondDailyCoverageItem {
  code: string; name: string; status: string; bars: number;
  first_bar_date: string | null; last_bar_date: string | null;
  has_data: boolean; fresh: boolean;
}
interface BondDailyCoverage {
  status: string; as_of: string; total: number; covered: number; missing: number;
  fresh: number; stale: number; coverage_pct: number; items: BondDailyCoverageItem[];
}
const coverageStatus = ref("active");
const dailyCoverage = ref<BondDailyCoverage | null>(null);
const coverageLoading = ref(false);
const coverageIssues = computed(() =>
  (dailyCoverage.value?.items || []).filter(item => !item.has_data || !item.fresh)
);
interface BondDailyRangeItem {
  code: string; name: string; status: string; expected_bars: number;
  actual_bars: number; missing_bars: number; complete: boolean; missing_dates: string[];
}
interface BondDailyRangeCoverage {
  start_date: string; end_date: string; calendar_loaded: boolean; calendar_note: string | null;
  trading_days: number; total: number; expected_bars: number; actual_bars: number;
  missing_bars: number; coverage_pct: number; complete_codes: number;
  incomplete_codes: number; unknown_codes: string[]; items: BondDailyRangeItem[];
}
const rangeStartDate = ref("2025-01-01");
const rangeEndDate = ref("2026-11-18");
const rangeCoverage = ref<BondDailyRangeCoverage | null>(null);
const rangeCoverageLoading = ref(false);
const rangeCoverageIssues = computed(() =>
  (rangeCoverage.value?.items || []).filter(item => !item.complete)
);
async function checkRangeCoverage() {
  if (!rangeStartDate.value || !rangeEndDate.value) {
    ElMessage.warning("请选择回测开始和结束日期");
    return;
  }
  rangeCoverageLoading.value = true;
  try {
    const params = new URLSearchParams({
      start_date: rangeStartDate.value, end_date: rangeEndDate.value,
      status: coverageStatus.value,
    });
    const selected = [...new Set(portfolioCodes.value)];
    params.set("status", selected.length ? "all" : coverageStatus.value);
    if (selected.length) params.set("codes", selected.join(","));
    rangeCoverage.value = await apiGet<BondDailyRangeCoverage>(
      "/api/backtest/universe/coverage/range?" + params.toString()
    );
  } catch (error) {
    ElMessage.error((error as Error).message || "区间覆盖检查失败");
    rangeCoverage.value = null;
  } finally {
    rangeCoverageLoading.value = false;
  }
}
async function checkDailyCoverage() {
  coverageLoading.value = true;
  try {
    dailyCoverage.value = await apiGet<BondDailyCoverage>(
      "/api/backtest/universe/coverage?status=" + encodeURIComponent(coverageStatus.value)
    );
  } catch (error) {
    ElMessage.error((error as Error).message || "日线覆盖检查失败");
    dailyCoverage.value = null;
  } finally {
    coverageLoading.value = false;
  }
}


async function runPortfolio() {
  const codes = [...new Set(portfolioCodes.value)];
  const maxCodes = ["daily", "weekly"].includes(portfolioPeriod.value) ? 1000 : 20;
  if (!portfolioPoolId.value &&
      (codes.length < 2 || codes.length > maxCodes || codes.some(c => !/^\d{6}$/.test(c)))) {
    ElMessage.warning("当前周期请选择 2~" + maxCodes + " 只有效转债；分钟线为控制计算规模最多20只");
    return;
  }
  running.value = true;
  try {
    portfolioResult.value = await apiPost<PortfolioResult>("/api/backtest_portfolio", {
      codes: codes.join(","), period: portfolioPeriod.value, cash: portfolioCash.value,
      start_date: rangeStartDate.value || undefined, end_date: rangeEndDate.value || undefined,
      pool_id: portfolioPoolId.value || undefined,
      market_mode: "any", entry_mode: "breakout",
      max_positions: portfolioMaxPositions.value,
      max_position_pct: portfolioMaxPositionPct.value / 100,
      max_total_exposure: portfolioMaxExposurePct.value / 100,
    });
  } catch (e) {
    ElMessage.error((e as Error).message);
    portfolioResult.value = null;
  } finally {
    running.value = false;
  }
}



async function runSingle() {
  if (!/^\d{6}$/.test(code.value)) { ElMessage.warning("请先选择转债"); return; }
  running.value = true;
  try {
    single.value = await apiPost<SingleResult>("/api/backtest", {
      code: code.value, period: period.value,
      stop_loss: 0.02, market_mode: "any", entry_mode: "breakout",
      cash: 100000,
    });
  } catch (e) {
    ElMessage.error((e as Error).message);
    single.value = null;
  }
  running.value = false;
}

async function loadStrategies() {
  try {
    const d = await apiGet<{ strategies: StrategyMeta[] }>("/api/strategies");
    strategies.value = d.strategies;
    if (!selectedStrategy.value && strategies.value.length) selectedStrategy.value = strategies.value[0].key;
  } catch { /* 静默 */ }
}

async function runDaytrade() {
  if (!/^\d{6}$/.test(code.value)) { ElMessage.warning("请先选择转债"); return; }
  running.value = true;
  try {
    dtResult.value = await apiPost<DaytradeResult>("/api/backtest_daytrade", {
      code: code.value, period: dayPeriod.value, date: dtDate.value,
    });
  } catch (e) {
    ElMessage.error((e as Error).message);
    dtResult.value = null;
  }
  running.value = false;
}


function selectStrategy(row: StrategyMeta) { selectedStrategy.value = row.key; }

const strategyBondOptions = computed(() => {
  const rows = market.bonds || [];
  const byCode = new Map(rows.map(row => [row.code, row]));
  // 自选中可能有暂时不在行情列表中的代码，仍保留可见选项，后端会校验数据可用性。
  for (const selected of strategyCodes.value) {
    if (!byCode.has(selected)) byCode.set(selected, {
      code: selected, name: "转债 " + selected, price: null,
    } as (typeof rows)[number]);
  }
  return [...byCode.values()];
});
async function loadFavoriteCodes() {
  try {
    const result = await apiGet<{ ok: boolean; codes: string[] }>("/api/favorites");
    const codes = [...new Set((result.codes || []).map(code => String(code).padStart(6, "0")))]
      .filter(code => /^\d{6}$/.test(code));
    if (!codes.length) {
      ElMessage.info("自选股列表为空，请先在行情页面添加自选转债");
      return;
    }
    strategyCodes.value = codes.slice(0, 10);
    if (codes.length > 10) {
      ElMessage.warning("自选股共 " + codes.length + " 只，策略验证最多选择10只，已载入前10只");
    } else {
      ElMessage.success("已载入 " + codes.length + " 只自选转债");
    }
  } catch (error) {
    ElMessage.error((error as Error).message || "读取自选股失败");
  }
}
function validStrategyCodes(): string[] | null {
  const codes = [...new Set(strategyCodes.value.map(c => String(c).trim()))];
  if (!codes.length || codes.length > 10 || codes.some(c => !/^\d{6}$/.test(c))) {
    ElMessage.warning("请选择 1~10 只有效的转债；可多选，也可一键载入自选股");
    return null;
  }
  return codes;
}
async function runStrategy() {
  const codes = validStrategyCodes();
  if (!codes) return;
  running.value = true;
  try {
    strategyResult.value = await apiPost<StrategyRunResult>("/api/strategy/run", {
      strategy: selectedStrategy.value, codes, cash: 100000,
    });
    optimizeResult.value = null;
    walkForwardResult.value = null;
  } catch (e) {
    ElMessage.error((e as Error).message);
    strategyResult.value = null;
  } finally { running.value = false; }
}
function currentFusionConfig() {
  const candidates: Record<string, string[]> = {
    trend: fusionTrend.value, momentum: fusionMomentum.value,
    volume: fusionVolume.value, vwap: fusionVwap.value,
    volatility: fusionVolatility.value, price_action: fusionPriceAction.value,
    stock_linkage: fusionStock.value,
  };
  const dimensions: Record<string, unknown> = {};
  const weights: Record<string, number> = {};
  for (const [name, conditions] of Object.entries(candidates)) {
    if (!conditions.length) continue;
    dimensions[name] = { mode: fusionModes.value[name] || "all", conditions: [...conditions] };
    weights[name] = Number(fusionWeights.value[name] ?? 1);
  }
  return {
    dimensions, required_dimensions: fusionRequired.value.filter(name => name in dimensions),
    weights, min_score: fusionMinScore.value, score_scope: fusionScoreScope.value,
    exit: fusionExitConditions.value.length
      ? { mode: fusionExitMode.value, conditions: [...fusionExitConditions.value] } : undefined,
  };
}
function validateFusionDraft(): boolean {
  const config = currentFusionConfig();
  if (!Object.keys(config.dimensions as object).length) {
    ElMessage.warning("至少选择一个规律维度"); return false;
  }
  const required = config.required_dimensions as string[];
  if (!required.length) {
    ElMessage.warning("至少设置一个必选维度，避免策略没有基础入场约束"); return false;
  }
  const optional = Object.keys(config.dimensions as object).filter(name => !required.includes(name));
  if (fusionScoreScope.value === "optional_dimensions" && optional.length
      && optional.every(name => Number(fusionWeights.value[name] ?? 0) <= 0)) {
    ElMessage.warning("参与评分的可选维度权重总和必须大于0"); return false;
  }
  return true;
}

async function loadFusionDefinitions() {
  try {
    const data = await apiGet<{ strategies: SavedFusionStrategy[] }>("/api/strategy/fusion/definitions");
    savedFusionStrategies.value = data.strategies || [];
  } catch { /* 首次部署时策略列表为空，不阻断其它回测功能 */ }
}
async function loadSelectedFusionDefinition() {
  if (!selectedFusionStrategyId.value) { ElMessage.warning("请先选择已保存策略"); return; }
  running.value = true;
  try {
    const item = await apiGet<SavedFusionStrategy>(
      "/api/strategy/fusion/definitions/" + encodeURIComponent(selectedFusionStrategyId.value));
    const config = item.config as {
      dimensions?: Record<string, string[] | { mode?: string; conditions?: string[] }>;
      required_dimensions?: string[]; weights?: Record<string, number>; min_score?: number;
      score_scope?: "all_dimensions" | "optional_dimensions";
      exit?: { mode?: "all" | "any"; conditions?: string[] };
    };
    const conditions = (key: string): string[] => {
      const spec = config.dimensions?.[key];
      return Array.isArray(spec) ? spec : (spec?.conditions || []);
    };
    fusionTrend.value = conditions("trend");
    fusionMomentum.value = conditions("momentum");
    fusionStock.value = conditions("stock_linkage");
    fusionVolume.value = conditions("volume");
    fusionVwap.value = conditions("vwap");
    fusionVolatility.value = conditions("volatility");
    fusionPriceAction.value = conditions("price_action");
    fusionRequired.value = Array.isArray(config.required_dimensions) ? config.required_dimensions : Object.keys(config.dimensions || {});
    fusionScoreScope.value = (config.score_scope as "optional_dimensions" | "all_dimensions") || "all_dimensions";
    fusionMinScore.value = Number(config.min_score ?? 1);
    for (const key of Object.keys(fusionModes.value)) {
      const spec = config.dimensions?.[key];
      fusionModes.value[key] = !Array.isArray(spec) && spec?.mode === "any" ? "any" : "all";
      fusionWeights.value[key] = Number((config.weights as Record<string, number> | undefined)?.[key] ?? 1);
    }
    fusionExitMode.value = (config.exit?.mode as "all" | "any") || "any";
    fusionExitConditions.value = config.exit?.conditions || [];
    fusionStrategyName.value = item.name;
    fusionStrategyDescription.value = item.description;
    const execution = item.execution as Record<string, number | boolean>;
    fusionPortfolioCash.value = Number(execution.cash || 100000);
    fusionStopLoss.value = Number(execution.stop_loss || 0.02) * 100;
    fusionTakeProfit.value = Number(execution.take_profit || 0) * 100;
    fusionMaxHold.value = Number(execution.max_hold_bars || 12);
    ElMessage.success("已载入策略 V" + item.version);
  } catch (error) {
    ElMessage.error((error as Error).message || "载入策略失败");
  } finally { running.value = false; }
}

async function saveFusionDefinition() {
  if (!fusionStrategyName.value.trim()) { ElMessage.warning("请输入策略名称"); return; }
  if (!validateFusionDraft()) return;
  running.value = true;
  try {
    const saved = await apiPost<{ strategy_id: string; version: number; name: string }>(
      "/api/strategy/fusion/save", {
        strategy_id: selectedFusionStrategyId.value || undefined,
        name: fusionStrategyName.value.trim(),
        description: fusionStrategyDescription.value,
        config: currentFusionConfig(),
        execution: {
          cash: fusionPortfolioCash.value,
          stop_loss: fusionStopLoss.value / 100,
          take_profit: fusionTakeProfit.value / 100,
          max_hold_bars: fusionMaxHold.value,
          intraday_only: true,
        },
      });
    selectedFusionStrategyId.value = saved.strategy_id;
    ElMessage.success("策略已保存为 V" + saved.version);
    await loadFusionDefinitions();
  } catch (error) {
    ElMessage.error((error as Error).message || "保存融合策略失败");
  } finally { running.value = false; }
}
async function runFusionPortfolio() {
  const codes = [...new Set(fusionPortfolioCodes.value)];
  if (!selectedFusionStrategyId.value) { ElMessage.warning("请先保存融合策略"); return; }
  if (codes.length < 2 || codes.length > 10) {
    ElMessage.warning("组合回测请选择2~10只可转债"); return;
  }
  running.value = true;
  try {
    fusionPortfolioResult.value = await apiPost<FusionPortfolioResult>(
      "/api/strategy/fusion/portfolio/run", {
        strategy_id: selectedFusionStrategyId.value,
        codes, cash: fusionPortfolioCash.value,
        max_positions: fusionPortfolioMaxPositions.value,
        max_position_pct: fusionPortfolioMaxPositionPct.value / 100,
        max_total_exposure: fusionPortfolioMaxExposurePct.value / 100,
      });
  } catch (error) {
    ElMessage.error((error as Error).message || "融合组合回测失败");
    fusionPortfolioResult.value = null;
  } finally { running.value = false; }
}

async function runFusionAblation() {
  const codes = [...new Set(fusionPortfolioCodes.value)];
  if (!selectedFusionStrategyId.value) { ElMessage.warning("请先保存融合策略"); return; }
  if (codes.length < 2 || codes.length > 10) {
    ElMessage.warning("消融实验请选择2~10只可转债"); return;
  }
  running.value = true;
  try {
    fusionAblationResult.value = await apiPost<FusionAblationResult>(
      "/api/strategy/fusion/ablation", {
        strategy_id: selectedFusionStrategyId.value, codes,
        cash: fusionPortfolioCash.value,
        max_positions: fusionPortfolioMaxPositions.value,
        max_position_pct: fusionPortfolioMaxPositionPct.value / 100,
        max_total_exposure: fusionPortfolioMaxExposurePct.value / 100,
        max_variants: 32,
      });
  } catch (error) {
    ElMessage.error((error as Error).message || "融合策略消融实验失败");
    fusionAblationResult.value = null;
  } finally { running.value = false; }
}

async function runFusionMarketRegimes() {
  const codes = [...new Set(fusionPortfolioCodes.value)];
  if (!selectedFusionStrategyId.value) { ElMessage.warning("请先保存融合策略"); return; }
  if (codes.length < 2 || codes.length > 10) {
    ElMessage.warning("市场状态分析请选择2~10只可转债"); return;
  }
  running.value = true;
  try {
    fusionMarketRegimeResult.value = await apiPost<FusionMarketRegimeResult>(
      "/api/strategy/fusion/market-regimes", {
        strategy_id: selectedFusionStrategyId.value, codes,
        index_code: fusionMarketIndex.value, cash: fusionPortfolioCash.value,
        max_positions: fusionPortfolioMaxPositions.value,
        max_position_pct: fusionPortfolioMaxPositionPct.value / 100,
        max_total_exposure: fusionPortfolioMaxExposurePct.value / 100,
      });
  } catch (error) {
    ElMessage.error((error as Error).message || "市场状态分析失败");
    fusionMarketRegimeResult.value = null;
  } finally { running.value = false; }
}

async function runFusionRegimeMatrix() {
  const codes = [...new Set(fusionPortfolioCodes.value)];
  if (!selectedFusionStrategyId.value) { ElMessage.warning("请先保存融合策略"); return; }
  if (codes.length < 2 || codes.length > 10) {
    ElMessage.warning("融合矩阵请选择2~10只可转债"); return;
  }
  running.value = true;
  try {
    fusionRegimeMatrixResult.value = await apiPost<FusionRegimeMatrixResult>(
      "/api/strategy/fusion/regime-matrix", {
        strategy_id: selectedFusionStrategyId.value, codes,
        index_code: fusionMarketIndex.value, cash: fusionPortfolioCash.value,
        max_positions: fusionPortfolioMaxPositions.value,
        max_position_pct: fusionPortfolioMaxPositionPct.value / 100,
        max_total_exposure: fusionPortfolioMaxExposurePct.value / 100,
        max_variants: 6, n_splits: 3, initial_history_ratio: 0.5,
      });
  } catch (error) {
    ElMessage.error((error as Error).message || "市场状态融合矩阵失败");
    fusionRegimeMatrixResult.value = null;
  } finally { running.value = false; }
}

async function runFusionCostStress() {
  const codes = [...new Set(fusionPortfolioCodes.value)];
  if (!selectedFusionStrategyId.value) { ElMessage.warning("请先保存融合策略"); return; }
  if (codes.length < 2 || codes.length > 10) {
    ElMessage.warning("成本压力测试请选择2~10只可转债"); return;
  }
  running.value = true;
  try {
    fusionCostStressResult.value = await apiPost<FusionCostStressResult>(
      "/api/strategy/fusion/cost-stress", {
        strategy_id: selectedFusionStrategyId.value, codes,
        cash: fusionPortfolioCash.value,
        max_positions: fusionPortfolioMaxPositions.value,
        max_position_pct: fusionPortfolioMaxPositionPct.value / 100,
        max_total_exposure: fusionPortfolioMaxExposurePct.value / 100,
      });
  } catch (error) {
    ElMessage.error((error as Error).message || "融合策略成本压力测试失败");
    fusionCostStressResult.value = null;
  } finally { running.value = false; }
}

async function runFusionWalkForward() {
  const codes = [...new Set(fusionPortfolioCodes.value)];
  if (!selectedFusionStrategyId.value) { ElMessage.warning("请先保存融合策略"); return; }
  if (codes.length < 2 || codes.length > 10) {
    ElMessage.warning("滚动样本外验证请选择2~10只可转债"); return;
  }
  running.value = true;
  try {
    fusionWalkForwardResult.value = await apiPost<FusionWalkForwardResult>(
      "/api/strategy/fusion/walk-forward", {
        strategy_id: selectedFusionStrategyId.value, codes,
        cash: fusionPortfolioCash.value, n_splits: 4, initial_history_ratio: 0.5,
        max_positions: fusionPortfolioMaxPositions.value,
        max_position_pct: fusionPortfolioMaxPositionPct.value / 100,
        max_total_exposure: fusionPortfolioMaxExposurePct.value / 100,
      });
  } catch (error) {
    ElMessage.error((error as Error).message || "融合策略滚动样本外验证失败");
    fusionWalkForwardResult.value = null;
  } finally { running.value = false; }
}

async function runFusion() {
  if (!/^\d{6}$/.test(code.value)) { ElMessage.warning("请先选择转债"); return; }
  if (!validateFusionDraft()) return;
  running.value = true;
  try {
    fusionResult.value = await apiPost<FusionResult>("/api/strategy/fusion/run", {
      code: code.value, cash: 100000, max_hold_bars: fusionMaxHold.value,
      intraday_only: true, stop_loss: fusionStopLoss.value / 100,
      take_profit: fusionTakeProfit.value / 100,
      config: currentFusionConfig(),
    });
    strategyResult.value = null;
    optimizeResult.value = null;
    walkForwardResult.value = null;
  } catch (error) {
    ElMessage.error((error as Error).message || "多规律融合回测失败");
    fusionResult.value = null;
  } finally {
    running.value = false;
  }
}

async function runWalkForward() {
  const codes = validStrategyCodes();
  if (!codes) return;
  if (codes.length > 6) {
    ElMessage.warning("滚动验证最多选择6只转债，以控制多窗口计算耗时");
    return;
  }
  const meta = strategies.value.find(x => x.key === selectedStrategy.value);
  if (!meta?.optimizable) { ElMessage.warning("该策略不支持交易类 Walk-forward"); return; }
  running.value = true;
  try {
    walkForwardResult.value = await apiPost<WalkForwardResult>("/api/strategy/walk-forward", {
      strategy: selectedStrategy.value, codes, cash: 100000,
      n_splits: 4, initial_train_ratio: 0.5, max_evals: 20,
    });
    optimizeResult.value = null;
  } catch (e) {
    ElMessage.error((e as Error).message);
    walkForwardResult.value = null;
  } finally { running.value = false; }
}
async function optimizeStrategy() {
  const codes = validStrategyCodes();
  if (!codes) return;
  const meta = strategies.value.find(x => x.key === selectedStrategy.value);
  if (!meta?.optimizable) { ElMessage.warning("该策略仅支持统计验证，不支持自动调参"); return; }
  running.value = true;
  try {
    walkForwardResult.value = null;
    optimizeResult.value = await apiPost<OptimizeResult>("/api/strategy/optimize", {
      strategy: selectedStrategy.value, codes, cash: 100000, split: 0.7, max_evals: 60,
    });
    if (optimizeResult.value.error) ElMessage.warning(optimizeResult.value.error);
  } catch (e) {
    ElMessage.error((e as Error).message);
    optimizeResult.value = null;
  } finally { running.value = false; }
}

const oversoldCash = ref(100000);
const oversoldStopLoss = ref(2);
const oversoldRiskBudget = ref(0.5);
const oversoldMaxPosition = ref(20);
const oversoldMaxHold = ref(16);
const oversoldResult = ref<any>(null);
const oversoldValidation = ref<any>(null);
const oversoldCostStress = ref<any>(null);

const oversoldPortfolioCodes = ref<string[]>([]);
const oversoldPortfolioResult = ref<any>(null);
async function runOversoldPortfolio() {
  const codes = [...new Set(oversoldPortfolioCodes.value)].filter(v => /^\d{6}$/.test(v));
  if (codes.length < 2) { ElMessage.warning("组合回测至少选择2只可转债"); return; }
  if (codes.length > 10) { ElMessage.warning("组合回测最多选择10只可转债"); return; }
  running.value = true;
  try {
    oversoldPortfolioResult.value = await apiPost<any>("/api/strategy/oversold-rebound/portfolio", {
      codes, cash: oversoldCash.value, max_positions: Math.min(5, codes.length),
      max_total_exposure: 0.8,
      params: { stop_loss: oversoldStopLoss.value / 100,
        risk_budget_pct: oversoldRiskBudget.value / 100,
        max_position_pct: oversoldMaxPosition.value / 100,
        max_hold_bars: oversoldMaxHold.value },
    });
    if (oversoldPortfolioResult.value.error) ElMessage.warning(oversoldPortfolioResult.value.error);
  } catch (error) {
    ElMessage.error((error as Error).message || "超跌反弹组合回测失败");
    oversoldPortfolioResult.value = null;
  } finally { running.value = false; }
}

async function runOversoldValidation() {
  if (!/^\d{6}$/.test(code.value)) { ElMessage.warning("请先选择可转债"); return; }
  running.value = true;
  try {
    oversoldValidation.value = await apiPost<any>("/api/strategy/oversold-rebound/walk-forward", {
      code: code.value, cash: oversoldCash.value, n_splits: 3, initial_history_ratio: 0.5,
      params: { stop_loss: oversoldStopLoss.value / 100,
        risk_budget_pct: oversoldRiskBudget.value / 100,
        max_position_pct: oversoldMaxPosition.value / 100,
        max_hold_bars: oversoldMaxHold.value },
    });
  } catch (error) {
    ElMessage.error((error as Error).message || "样本外验证失败");
    oversoldValidation.value = null;
  } finally { running.value = false; }
}
async function runOversoldCostStress() {
  if (!/^\d{6}$/.test(code.value)) { ElMessage.warning("请先选择可转债"); return; }
  running.value = true;
  try {
    oversoldCostStress.value = await apiPost<any>("/api/strategy/oversold-rebound/cost-stress", {
      code: code.value, cash: oversoldCash.value,
      params: { stop_loss: oversoldStopLoss.value / 100,
        risk_budget_pct: oversoldRiskBudget.value / 100,
        max_position_pct: oversoldMaxPosition.value / 100,
        max_hold_bars: oversoldMaxHold.value },
    });
  } catch (error) {
    ElMessage.error((error as Error).message || "成本压力测试失败");
    oversoldCostStress.value = null;
  } finally { running.value = false; }
}

async function runOversoldRebound() {
  if (!/^\d{6}$/.test(code.value)) { ElMessage.warning("请先选择可转债"); return; }
  running.value = true;
  try {
    oversoldResult.value = await apiPost<any>("/api/strategy/oversold-rebound/run", {
      code: code.value, cash: oversoldCash.value,
      params: { stop_loss: oversoldStopLoss.value / 100,
        risk_budget_pct: oversoldRiskBudget.value / 100,
        max_position_pct: oversoldMaxPosition.value / 100,
        max_hold_bars: oversoldMaxHold.value },
    });
  } catch (error) {
    ElMessage.error((error as Error).message || "超跌反弹策略回测失败");
    oversoldResult.value = null;
  } finally { running.value = false; }
}

const pct = (v: number | null | undefined) =>
  v == null ? "-" : (v > 0 ? "+" : "") + (v * 100).toFixed(2) + "%";

onMounted(async () => {
  if (!market.bonds.length) {
    try { await market.loadBonds(); } catch { /* 行情列表不可用时仍可手工载入自选代码 */ }
  }
  await Promise.all([loadStrategies(), loadFusionDefinitions()]);
  void loadComboStatus();
  void loadComboReport();
});
</script>

<template>
  <div class="research-page-head">
    <div><h2>策略研究与回测</h2><span>策略构建、历史数据实验、样本外验证与研究报告</span></div>
    <div class="research-page-actions">
      <el-button type="primary" @click="router.push('/strategy-runtime')">正式 V2 回测与复盘</el-button>
      <el-button @click="router.push('/strategy-assets')">策略资产管理</el-button>
      <el-button @click="router.push('/strategy-regression')">历史策略回归</el-button>
      <el-button @click="router.push('/paper-live')">Paper 模拟工作台</el-button>
    </div>
  </div>
  <WorkflowStageNav active="validate" />
  <el-alert type="info" :closable="false" style="margin-bottom:8px"
            title="本页保留 V1 兼容实验、传统单券/组合回测和研究工具；它们的成交模型与 V2/Paper 不完全相同。正式 V2 策略套餐回测请进入“正式 V2 回测与复盘”，通过套餐版本、数据预检、历史时点和异步任务完成；已批准策略的跨周期回归请使用“历史策略回归”。" />
  <el-tabs v-model="mode" type="card">

    <el-tab-pane label="MACD卖飞归因实验" name="macd">
      <el-alert type="info" :closable="false" style="margin-bottom:10px"
        title="固定5分钟执行周期 + 30分钟已收盘趋势过滤。比较纯MACD全出、死叉分批、30分钟趋势确认、多周期分批保护四种退出方法。" />
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px">
        <ConvertibleBondSelector v-model="code" mode="single" style="width:300px" />
        <span class="macd-field-label">执行周期：5分钟</span>
        <span class="macd-field-label">趋势周期：30分钟</span>
        <span class="macd-field-label">初始资金</span>
        <el-input-number v-model="macdCash" :min="1000" :max="100000000" :step="10000" />
        <span class="macd-field-label">单次仓位%</span>
        <el-input-number v-model="macdPositionPct" :min="1" :max="100" :step="5" />
        <el-date-picker v-model="macdStart" type="date" value-format="YYYY-MM-DD" placeholder="开始日期" clearable/>
        <el-date-picker v-model="macdEnd" type="date" value-format="YYYY-MM-DD" placeholder="结束日期" clearable/>
        <el-button type="primary" :loading="macdLoading" @click="runMacdCrossover">运行卖飞归因实验</el-button>
      </div>
      <el-alert v-if="macdResult" type="success" :closable="false" style="margin-bottom:10px"
        :title="`数据：${macdResult.name || macdResult.code} · 5分钟执行 / 30分钟趋势 · ${macdResult.bars}根执行Bar · 预热${macdResult.warmup_bars}根 · ${macdResult.data_start} 至 ${macdResult.data_end}`"/>
      <el-table v-if="macdResult" :data="macdResult.results" border stripe>
        <el-table-column prop="variant_name" label="策略" min-width="165"/>
        <el-table-column label="净收益率" width="105">
          <template #default="{row}"><b>{{ macdPct(row.total_return) }}</b></template>
        </el-table-column>
        <el-table-column prop="final_equity" label="期末权益" width="110"/>
        <el-table-column label="最大回撤" width="100">
          <template #default="{row}">{{ macdPct(row.max_drawdown) }}</template>
        </el-table-column>
        <el-table-column prop="exit_fills" label="卖出成交次数" width="105"/>
        <el-table-column label="胜率" width="85">
          <template #default="{row}">{{ macdPct(row.win_rate) }}</template>
        </el-table-column>
        <el-table-column prop="realized_pnl" label="已实现盈亏" width="105"/>
        <el-table-column prop="unrealized_pnl" label="未实现盈亏" width="105"/>
        <el-table-column label="卖出后3根潜在上涨额" width="145">
          <template #default="{row}">{{ row.potential_upside_after_exit['3'] ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="卖出后6根潜在上涨额" width="145">
          <template #default="{row}">{{ row.potential_upside_after_exit['6'] ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="卖出后12根潜在上涨额" width="155">
          <template #default="{row}">{{ row.potential_upside_after_exit['12'] ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="卖出后6根潜在下跌额" width="155">
          <template #default="{row}">{{ row.potential_drawdown_after_exit['6'] ?? '-' }}</template>
        </el-table-column>
      </el-table>
      <template v-if="macdResult">
        <el-collapse style="margin-top:10px">
          <el-collapse-item v-for="item in macdResult.results" :key="item.variant" :title="`${item.variant_name} · ${item.description} · ${item.exit_details.length}笔卖出`">
            <el-table :data="item.exit_details" size="small" max-height="360">
              <el-table-column prop="signal_time" label="卖出信号" min-width="155"/>
              <el-table-column prop="fill_time" label="实际成交" min-width="155"/>
              <el-table-column prop="reason" label="卖出原因" min-width="190"/>
              <el-table-column prop="fill_price" label="成交价" width="90"/>
              <el-table-column prop="quantity" label="卖出张数" width="90"/>
              <el-table-column prop="pnl" label="本次已实现盈亏" width="125"/>
              <el-table-column label="后3根潜在上涨额" width="125">
                <template #default="{row}">{{ row.potential_upside_3bar ?? '-' }}</template>
              </el-table-column>
              <el-table-column label="后6根潜在上涨额" width="125">
                <template #default="{row}">{{ row.potential_upside_6bar ?? '-' }}</template>
              </el-table-column>
              <el-table-column label="后12根潜在上涨额" width="135">
                <template #default="{row}">{{ row.potential_upside_12bar ?? '-' }}</template>
              </el-table-column>
              <el-table-column label="后3根潜在下跌额" width="130">
                <template #default="{row}">{{ row.potential_drawdown_3bar ?? '-' }}</template>
              </el-table-column>
              <el-table-column label="后6根潜在下跌额" width="130">
                <template #default="{row}">{{ row.potential_drawdown_6bar ?? '-' }}</template>
              </el-table-column>
              <el-table-column label="后12根潜在下跌额" width="140">
                <template #default="{row}">{{ row.potential_drawdown_12bar ?? '-' }}</template>
              </el-table-column>
            </el-table>
          </el-collapse-item>
        </el-collapse>
        <el-alert type="warning" :closable="false" style="margin-top:10px"
          title="卖出后上涨额/下跌额均为事后归因：分别统计未来3/6/12根5分钟Bar最高价/最低价相对卖出成交价的最大有利/不利波动乘以卖出张数，不是可实现利润，也不计入策略收益。30分钟Bar仅在结束后可用，避免未收盘数据泄漏。2%保护按收盘确认、下一根开盘成交，极端跳空仍可能超过2%。"/>
        <el-alert type="info" :closable="false" style="margin-top:8px"
          :title="`成交量来源可信比例：5分钟 ${macdPct(macdResult.volume_quality['5m_trusted_ratio'])}；30分钟 ${macdPct(macdResult.volume_quality['30m_trusted_ratio'])}。本次四组策略不依赖成交量过滤，可信比例仅供数据质量审查。`"/>
      </template>
    </el-tab-pane>

    <!-- ===== T+0 日内回放 ===== -->
    <el-tab-pane label="旧版 T+0 回放" name="daytrade">
      <el-alert type="info" :closable="false" style="margin-bottom:8px"
                title="固定内置策略（系统每日收盘自动复盘 6 个变体并选用最优）；信号收盘确认、下一根开盘成交、尾盘 14:45 强平不隔夜。" />
      <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px">
        <ConvertibleBondSelector v-model="code" mode="single" style="width:320px" />
        <el-select v-model="dayPeriod" style="width:130px">
          <el-option value="5" label="5分钟（沉淀36天）" />
          <el-option value="1" label="1分钟（仅当日）" />
        </el-select>
        <el-date-picker v-model="dtDate" type="date" value-format="YYYY-MM-DD"
                        placeholder="回放日期（留空=最近）" style="width:170px" />
        <el-button type="primary" :loading="running" @click="runDaytrade">运行回放</el-button>
      </div>

      <template v-if="dtResult">
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :span="6"><el-card shadow="never"><div class="label">策略收益</div>
            <div class="value" :class="dtResult.metrics.total_return >= 0 ? 'pct-up' : 'pct-down'">
              {{ pct(dtResult.metrics.total_return) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">买入持有</div>
            <div class="value">{{ pct(dtResult.metrics.buy_hold) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">交易 / 胜率</div>
            <div class="value">{{ dtResult.metrics.trades }} / {{ pct(dtResult.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">最大回撤</div>
            <div class="value">{{ pct(dtResult.metrics.max_drawdown) }}</div></el-card></el-col>
        </el-row>

        <el-alert type="info" :closable="false" style="margin-bottom:8px">
          <template #title>
            {{ dtResult.day }}（{{ dtResult.period }}分钟，{{ dtResult.bars }}根）·
            系统自选：{{ dtResult.auto_strategy.variant }}（近{{ dtResult.auto_strategy.days }}样本）
          </template>
        </el-alert>

        <h4>每轮操作收益</h4>
        <el-table :data="dtResult.trades" size="small" max-height="220">
          <el-table-column label="轮次" width="70">
            <template #default="{ $index }">第 {{ $index + 1 }} 轮</template>
          </el-table-column>
          <el-table-column label="买入" width="130">
            <template #default="{ row }">{{ row.entry_time.slice(11) }} @{{ row.entry_price }}</template>
          </el-table-column>
          <el-table-column label="卖出" width="130">
            <template #default="{ row }">{{ row.exit_time.slice(11) }} @{{ row.exit_price }}</template>
          </el-table-column>
          <el-table-column label="本轮收益" width="100">
            <template #default="{ row }"><b :class="row.ret >= 0 ? 'pct-up' : 'pct-down'">{{ pct(row.ret) }}</b></template>
          </el-table-column>
          <el-table-column prop="pnl" label="盈亏(元)" width="100" />
          <el-table-column prop="reason" label="退出原因" />
        </el-table>

        <h4>K线与指标（标记买卖点）</h4>
        <KLineMultiPanel :kline="dtResult.kline" :indicators="dtResult.indicators"
                         :trades="dtResult.trades" />
      </template>
      <el-empty v-else description="选择转债后运行回放" />
    </el-tab-pane>
    <!-- ===== 日内组合（合成组合一键回测，2026-11-20）===== -->
    <el-tab-pane label="旧版日内组合" name="combo">
      <el-alert type="info" :closable="false" style="margin-bottom:8px"
                title="合成组合 = 严选股 macd_only 引擎 50% + 强势横盘 strong 引擎 50%（2026-11-20 全市场回测定论：分散互补，回撤较单引擎减半）。口径：9:45 首根15分钟K选券 + 观察期禁买 + 14:45 尾盘强平，全市场 5 分钟重放，无未来函数。一键回测后台运行约 5~15 分钟。" />
      <div style="display:flex; gap:10px; align-items:center; margin-bottom:10px">
        <el-button type="primary" :loading="comboJob?.running" @click="runCombo">一键回测（全市场最新数据）</el-button>
        <span v-if="comboJob?.running" class="hint">{{ comboJob.phase }} · 启动于 {{ comboJob.started_at }}</span>
        <span v-else-if="comboJob?.finished_at" class="hint">上次完成 {{ comboJob.finished_at }}</span>
        <span v-else class="hint">尚无本轮结果；已有历史结果可直接查看</span>
      </div>

      <template v-if="comboReport">
        <el-row :gutter="12" style="margin-bottom:12px">
          <el-col :span="8">
            <el-card shadow="never">
              <div class="label">合成组合（50/50）</div>
              <div class="big">{{ comboPct(comboReport.combined.metrics.total_ret) }}</div>
              <div class="sub">年化 {{ comboPct(comboReport.combined.metrics.ann_ret) }} ·
                回撤 {{ comboPct(comboReport.combined.metrics.max_dd) }} ·
                有仓日 {{ comboReport.combined.metrics.active_days }} 天</div>
            </el-card>
          </el-col>
          <el-col :span="8" v-if="comboReport.variants?.combo">
            <el-card shadow="never">
              <div class="label">引擎A：严选股 macd_only</div>
              <div class="big">{{ comboPct(comboReport.variants.combo.macd_only?.total_ret) }}</div>
              <div class="sub">年化 {{ comboPct(comboReport.variants.combo.macd_only?.ann_ret) }} ·
                回撤 {{ comboPct(comboReport.variants.combo.macd_only?.max_dd) }}</div>
            </el-card>
          </el-col>
          <el-col :span="8" v-if="comboReport.variants?.dual">
            <el-card shadow="never">
              <div class="label">引擎B：强势横盘 strong</div>
              <div class="big">{{ comboPct(comboReport.variants.dual.strong_only?.total_ret) }}</div>
              <div class="sub">年化 {{ comboPct(comboReport.variants.dual.strong_only?.ann_ret) }} ·
                回撤 {{ comboPct(comboReport.variants.dual.strong_only?.max_dd) }}</div>
            </el-card>
          </el-col>
        </el-row>

        <h3 style="margin:8px 0">合成组合每日收益（{{ comboReport.combined.dates.length }} 日）</h3>
        <el-card shadow="never" style="margin-bottom:12px">
          <el-table :data="comboDailyRows" size="small" max-height="300">
            <el-table-column prop="date" label="日期" width="110" />
            <el-table-column label="日收益" width="100">
              <template #default="{ row }">{{ comboPct(row.ret) }}</template>
            </el-table-column>
            <el-table-column label="净值" width="100">
              <template #default="{ row }">{{ row.equity.toFixed(4) }}</template>
            </el-table-column>
          </el-table>
        </el-card>

        <h3 style="margin:8px 0">引擎B 交易明细（近 {{ Math.min(comboReport.trades.length, 100) }} 笔）</h3>
        <el-card shadow="never">
          <el-table :data="comboReport.trades" size="small" max-height="300">
            <el-table-column prop="date" label="日期" width="110" />
            <el-table-column label="代码" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
            <el-table-column label="收益" width="100">
              <template #default="{ row }">{{ comboPct(row.ret) }}</template>
            </el-table-column>
            <el-table-column prop="mode" label="引擎" width="90" />
            <el-table-column prop="reason" label="离场" min-width="140" />
          </el-table>
        </el-card>
      </template>
      <el-empty v-else description="尚无回测结果——点上方按钮跑一轮全市场回测" />
    </el-tab-pane>

    <!-- ===== 单只回测 ===== -->
    <el-tab-pane label="传统单券回测" name="single">
      <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px">
        <ConvertibleBondSelector v-model="code" mode="single" style="width:320px" />
        <el-select v-model="period" style="width:120px">
          <el-option value="daily" label="日线（推荐）" />
          <el-option value="15" label="15分钟" />
          <el-option value="5" label="5分钟" />
        </el-select>
        <el-button type="primary" :loading="running" @click="runSingle">运行回测</el-button>
        <span class="hint">放量突破/拐点入场 · 止损止盈 · 信号收盘确认下一根开盘成交</span>
      </div>

      <template v-if="single">
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :span="6"><el-card shadow="never"><div class="label">总收益</div>
            <div class="value" :class="single.metrics.total_return >= 0 ? 'pct-up' : 'pct-down'">
              {{ pct(single.metrics.total_return) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">最大回撤</div>
            <div class="value">{{ pct(single.metrics.max_drawdown) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">交易 / 胜率</div>
            <div class="value">{{ single.metrics.trades }} / {{ pct(single.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">数据范围</div>
            <div class="sub">{{ single.data_range[0] }} ~ {{ single.data_range[1].slice(5) }}</div></el-card></el-col>
        </el-row>

        <h4>K线与买卖点</h4>
        <KLineMultiPanel :kline="single.kline" :indicators="single.indicators"
                         :trades="single.trades" />

        <h4>详细操作记录</h4>
        <el-table :data="single.trades" size="small" max-height="260">
          <el-table-column label="买入" width="150">
            <template #default="{ row }">{{ row.entry_time }} @{{ row.entry_price }}</template>
          </el-table-column>
          <el-table-column label="卖出" width="150">
            <template #default="{ row }">{{ row.exit_time }} @{{ row.exit_price }}</template>
          </el-table-column>
          <el-table-column prop="shares" label="张数" width="80" />
          <el-table-column label="盈亏" width="100">
            <template #default="{ row }"><b :class="row.ret >= 0 ? 'pct-up' : 'pct-down'">{{ pct(row.ret) }}</b></template>
          </el-table-column>
          <el-table-column prop="pnl" label="盈亏(元)" width="100" />
          <el-table-column prop="reason" label="退出原因" />
        </el-table>
      </template>
      <el-empty v-else description="选择转债与周期后运行回测" />
    </el-tab-pane>

    <!-- ===== 组合回测 ===== -->
    <el-tab-pane label="传统组合回测" name="portfolio">
      <el-alert type="info" :closable="false" style="margin-bottom:8px"
                title="共享现金账户：所有转债共用初始资金；先执行卖单释放现金，再按放量强度排序分配买单。单券仓位、最大持仓数和组合总仓位均受约束。" />
      <el-card shadow="never" style="margin-bottom:10px">
        <template #header>
          <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap">
            <b>回测标的池 · 日线数据覆盖检查</b>
            <div style="display:flex; gap:8px; align-items:center">
              <el-select v-model="coverageStatus" size="small" style="width:120px">
                <el-option label="当前在市" value="active" />
                <el-option label="全部档案" value="all" />
              </el-select>
              <el-button size="small" :loading="coverageLoading" @click="checkDailyCoverage">检查数据覆盖</el-button>
              <el-button size="small" :loading="sourceDiagnosticsLoading" @click="diagnoseMarketSources">诊断东财行情源</el-button>
              <el-button size="small" :loading="ulistDiagnosticsLoading" @click="diagnoseUlistFields">诊断批量行情字段</el-button>
            </div>
          </div>
        </template>
        <template v-if="dailyCoverage">
          <el-row :gutter="10">
            <el-col :xs="12" :sm="4"><div class="label">标的总数</div><div class="value">{{ dailyCoverage.total }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">有日线数据</div><div class="value">{{ dailyCoverage.covered }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">缺失数据</div><div class="value" :class="dailyCoverage.missing ? 'pct-down' : 'pct-up'">{{ dailyCoverage.missing }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">最新日期达标</div><div class="value">{{ dailyCoverage.fresh }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">数据陈旧</div><div class="value" :class="dailyCoverage.stale ? 'pct-down' : 'pct-up'">{{ dailyCoverage.stale }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">覆盖率</div><div class="value">{{ dailyCoverage.coverage_pct.toFixed(2) }}%</div></el-col>
          </el-row>
          <el-alert type="info" :closable="false" style="margin-top:8px"
            :title="'检查基准日期：' + dailyCoverage.as_of + '。覆盖率只表示本地是否有日线及末端日期是否新鲜，不代表指定回测区间内每个交易日均无缺口。'" />
          <el-table v-if="coverageIssues.length" :data="coverageIssues.slice(0, 30)" size="small" max-height="220" style="margin-top:8px">
            <el-table-column label="代码" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
            <el-table-column prop="name" label="转债名称" min-width="140" />
            <el-table-column label="数据状态" width="110">
              <template #default="{ row }">{{ !row.has_data ? "无日线数据" : "末端日期陈旧" }}</template>
            </el-table-column>
            <el-table-column prop="bars" label="Bar数" width="80" />
            <el-table-column prop="first_bar_date" label="首日" width="110" />
            <el-table-column prop="last_bar_date" label="末日" width="110" />
          </el-table>
          <el-empty v-else description="所选标的池均有日线数据且末端日期达到检查基准" :image-size="48" />
          <div v-if="coverageIssues.length > 30" class="hint">仅展示前 30 只异常标的，共 {{ coverageIssues.length }} 只。</div>
        </template>
        <el-divider content-position="left">指定回测区间逐交易日完整性</el-divider>
        <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-bottom:8px">
          <el-date-picker v-model="rangeStartDate" type="date" value-format="YYYY-MM-DD"
            format="YYYY-MM-DD" placeholder="开始日期" size="small" style="width:150px" />
          <span>至</span>
          <el-date-picker v-model="rangeEndDate" type="date" value-format="YYYY-MM-DD"
            format="YYYY-MM-DD" placeholder="结束日期" size="small" style="width:150px" />
          <el-button size="small" type="primary" :loading="rangeCoverageLoading" @click="checkRangeCoverage">
            检查区间完整性
          </el-button>
          <span class="hint">{{ portfolioCodes.length ? "按当前已选标的检查" : "未选标的时按上方档案状态检查整个标的池" }}</span>
        </div>
        <template v-if="rangeCoverage">
          <el-row :gutter="10">
            <el-col :xs="12" :sm="4"><div class="label">交易日</div><div class="value">{{ rangeCoverage.trading_days }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">标的数</div><div class="value">{{ rangeCoverage.total }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">应有 Bar</div><div class="value">{{ rangeCoverage.expected_bars }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">实际 Bar</div><div class="value">{{ rangeCoverage.actual_bars }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">缺失 Bar</div><div class="value" :class="rangeCoverage.missing_bars ? 'pct-down' : 'pct-up'">{{ rangeCoverage.missing_bars }}</div></el-col>
            <el-col :xs="12" :sm="4"><div class="label">区间覆盖率</div><div class="value">{{ rangeCoverage.coverage_pct.toFixed(2) }}%</div></el-col>
          </el-row>
          <el-alert v-if="rangeCoverage.calendar_note" type="warning" :closable="false" style="margin-top:8px"
            :title="rangeCoverage.calendar_note" />
          <el-alert v-if="rangeCoverage.unknown_codes.length" type="warning" :closable="false" style="margin-top:8px"
            :title="'不在所选档案范围内的代码：' + rangeCoverage.unknown_codes.join('、')" />
          <el-table v-if="rangeCoverageIssues.length" :data="rangeCoverageIssues.slice(0, 30)" size="small" max-height="220" style="margin-top:8px">
            <el-table-column label="代码" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
            <el-table-column prop="name" label="转债名称" min-width="130" />
            <el-table-column prop="expected_bars" label="应有Bar" width="90" />
            <el-table-column prop="actual_bars" label="实际Bar" width="90" />
            <el-table-column prop="missing_bars" label="缺失Bar" width="90" />
            <el-table-column label="缺失日期示例" min-width="180">
              <template #default="{ row }">{{ row.missing_dates.slice(0, 5).join("、") }}</template>
            </el-table-column>
          </el-table>
          <el-empty v-else description="所选标的在该区间的日线覆盖完整" :image-size="48" />
        </template>
        <el-empty v-else description="运行回测前建议先检查标的池数据覆盖" :image-size="48" />
        <div v-if="marketSourceDiagnostics" style="margin-top:12px">
          <el-alert type="info" :closable="false" :title="marketSourceDiagnostics.note + '；诊断时间：' + marketSourceDiagnostics.tested_at" />
          <el-table :data="Object.entries(marketSourceDiagnostics.summary).map(([host, value]) => ({ host, ...value }))" size="small" style="margin-top:8px">
            <el-table-column prop="host" label="行情节点" min-width="190" />
            <el-table-column label="成功用例" width="100"><template #default="{ row }">{{ row.available_cases }} / {{ row.total_cases }}</template></el-table-column>
            <el-table-column label="平均耗时" width="110"><template #default="{ row }">{{ row.avg_latency_ms }} ms</template></el-table-column>
          </el-table>
          <el-table :data="marketSourceDiagnostics.results" size="small" max-height="260" style="margin-top:8px">
            <el-table-column prop="host" label="节点" min-width="180" />
            <el-table-column prop="label" label="数据类型" min-width="140" />
            <el-table-column label="结果" width="90"><template #default="{ row }"><el-tag :type="row.ok ? 'success' : 'danger'">{{ row.ok ? "可用" : "失败" }}</el-tag></template></el-table-column>
            <el-table-column label="记录数" width="90"><template #default="{ row }">{{ row.records ?? 0 }} / {{ row.total ?? "-" }}</template></el-table-column>
            <el-table-column label="耗时" width="90"><template #default="{ row }">{{ row.latency_ms }} ms</template></el-table-column>
            <el-table-column label="异常/缺失字段" min-width="220"><template #default="{ row }">{{ row.error || (row.missing_required_fields?.length ? "缺少：" + row.missing_required_fields.join(",") : "-") }}</template></el-table-column>
          </el-table>
        </div>
        <div v-if="ulistDiagnostics" style="margin-top:12px">
          <el-alert type="info" :closable="false"
            :title="ulistDiagnostics.note + '；诊断时间：' + ulistDiagnostics.tested_at + '；样本：' + ulistDiagnostics.secids.join('、')" />
          <el-table :data="ulistDiagnostics.results" size="small" max-height="220" style="margin-top:8px">
            <el-table-column label="invt" prop="invt" width="70" />
            <el-table-column label="fltt" prop="fltt" width="70" />
            <el-table-column label="UT参数" prop="ut_name" width="110" />
            <el-table-column label="结果" width="90"><template #default="{ row }"><el-tag :type="row.ok ? 'success' : 'danger'">{{ row.ok ? "有数据" : "失败" }}</el-tag></template></el-table-column>
            <el-table-column label="记录数" width="90"><template #default="{ row }">{{ row.records ?? 0 }} / {{ row.total ?? "-" }}</template></el-table-column>
            <el-table-column label="耗时" width="90"><template #default="{ row }">{{ row.latency_ms }} ms</template></el-table-column>
            <el-table-column label="错误" min-width="180" prop="error" />
          </el-table>
          <div style="display:flex; gap:8px; align-items:center; margin:10px 0">
            <span class="hint">字段统计参数组合：</span>
            <el-select v-model="ulistVariantIndex" size="small" style="width:220px">
              <el-option v-for="(row, index) in ulistDiagnostics.results" :key="index"
                :label="'invt=' + row.invt + ' / fltt=' + row.fltt + ' / ' + row.ut_name"
                :value="index" :disabled="!row.ok" />
            </el-select>
          </div>
          <el-table :data="ulistFieldRows" size="small" max-height="300">
            <el-table-column prop="field" label="字段" width="85" />
            <el-table-column prop="non_null" label="非空数" width="85" />
            <el-table-column prop="distinct_count" label="不同值" width="85" />
            <el-table-column label="样例原始值" min-width="180">
              <template #default="{ row }">{{ row.samples.join(" / ") }}</template>
            </el-table-column>
            <el-table-column label="数值范围" min-width="140">
              <template #default="{ row }">{{ row.numeric_min ?? "-" }} ~ {{ row.numeric_max ?? "-" }}</template>
            </el-table-column>
          </el-table>
          <el-divider content-position="left">ulist / clist 同证券字段交叉核对</el-divider>
          <el-alert :type="ulistDiagnostics.clist_cross_check?.ok ? 'success' : 'warning'" :closable="false"
            :title="ulistDiagnostics.clist_cross_check?.note || ulistDiagnostics.clist_cross_check?.error || '当前未获得可比对样本'" />
          <el-table v-if="ulistDiagnostics.clist_cross_check?.items?.length"
            :data="ulistDiagnostics.clist_cross_check.items" size="small" max-height="220">
            <el-table-column label="代码" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
            <el-table-column prop="name" label="名称" min-width="120" />
            <el-table-column label="ulist时间" prop="ulist_timestamp" min-width="120" />
            <el-table-column label="clist时间" prop="clist_timestamp" min-width="120" />
            <el-table-column label="ulist最新价" min-width="100"><template #default="{ row }">{{ row.ulist_values.f2 ?? "-" }}</template></el-table-column>
            <el-table-column label="clist最新价" min-width="100"><template #default="{ row }">{{ row.clist_values.f2 ?? "-" }}</template></el-table-column>
            <el-table-column label="f2差值" min-width="90"><template #default="{ row }">{{ row.ulist_minus_clist.f2 ?? "-" }}</template></el-table-column>
            <el-table-column label="f3差值" min-width="90"><template #default="{ row }">{{ row.ulist_minus_clist.f3 ?? "-" }}</template></el-table-column>
            <el-table-column label="f5差值" min-width="90"><template #default="{ row }">{{ row.ulist_minus_clist.f5 ?? "-" }}</template></el-table-column>
            <el-table-column label="f6差值" min-width="90"><template #default="{ row }">{{ row.ulist_minus_clist.f6 ?? "-" }}</template></el-table-column>
          </el-table>
          <el-alert type="warning" :closable="false" style="margin-top:8px"
            title="同代码字段差值仅是接口原值对照；若两个接口采样时间不同，不可据此断言字段定义或单位不同。还需与东方财富网页同一时点行情核验。" />
          <el-alert type="warning" :closable="false" style="margin-top:8px"
            title="此处显示东财原始返回值与统计信息，不代表字段单位和业务含义已确认；未经网页交叉验证的字段不得用于策略或回测。" />
        </div>
      </el-card>

      <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px">
        <ConvertibleBondSelector v-model="portfolioCodes" mode="multiple" @pool-change="portfolioPoolId = $event"
          style="width:min(100%, 560px)" />
        <el-input-number v-model="portfolioCash" :min="1000" :max="100000000" :step="10000" controls-position="right" />
        <el-input-number v-model="portfolioMaxPositions" :min="1" :max="20" controls-position="right" />
        <el-input-number v-model="portfolioMaxPositionPct" :min="1" :max="100" controls-position="right" />
        <el-input-number v-model="portfolioMaxExposurePct" :min="10" :max="100" controls-position="right" />
        <el-select v-model="portfolioPeriod" style="width:110px">
          <el-option value="daily" label="日线" />
          <el-option value="15" label="15分钟" />
          <el-option value="5" label="5分钟" />
        </el-select>
        <el-button type="primary" :loading="running" @click="runPortfolio">运行组合回测</el-button>
      </div>
      <div class="hint" style="margin:-4px 0 8px">
        初始资金（元） · 最大持仓数 · 单券开仓上限（%） · 组合总仓位上限（%）
      </div>
      <template v-if="portfolioResult">
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :span="4"><el-card shadow="never"><div class="label">组合收益</div>
            <div class="value" :class="portfolioResult.metrics.total_return >= 0 ? 'pct-up' : 'pct-down'">
              {{ pct(portfolioResult.metrics.total_return) }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">年化收益</div>
            <div class="value">{{ portfolioResult.metrics.annualized_return == null ? '-' : pct(portfolioResult.metrics.annualized_return) }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">最大回撤</div>
            <div class="value">{{ pct(portfolioResult.metrics.max_drawdown) }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">夏普比率</div>
            <div class="value">{{ portfolioResult.metrics.sharpe }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">交易 / 胜率</div>
            <div class="value">{{ portfolioResult.metrics.trades }} / {{ pct(portfolioResult.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">盈亏比</div>
            <div class="value">{{ portfolioResult.metrics.profit_factor ?? '-' }}</div></el-card></el-col>
        </el-row>
        <el-alert type="success" :closable="false" style="margin-bottom:8px">
          共享账户：初始资金 {{ portfolioResult.account?.initial_cash ?? portfolioCash }} 元 ·
          期末现金 {{ portfolioResult.account?.ending_cash ?? portfolioResult.metrics.cash ?? '-' }} 元 ·
          最大实际仓位 {{ pct(portfolioResult.account?.max_exposure_seen ?? portfolioResult.metrics.max_exposure ?? 0) }} ·
          当前持仓 {{ portfolioResult.account?.open_positions ?? 0 }} ·
          因仓位/资金约束未成交 {{ portfolioResult.account?.rejected_entries ?? 0 }} 笔
        </el-alert>
        <el-alert type="info" :closable="false" style="margin-bottom:8px">
          标的池口径：{{ portfolioResult.universe_model === "daily_historical_snapshots" ? "逐交易日历史成员快照（动态池）" : "固定代码池" }}；
          信号：收盘确认；买卖：下一可执行 Bar 开盘；
          开盘跳空：触及±20%阈值不假设开盘成交；零成交量bar不产生信号、不成交；
          部分成交：{{ portfolioResult.account?.execution_model?.partial_fills === "not_modeled" ? "尚未模拟" : "见执行模型" }}。
          <span v-if="portfolioResult.account?.execution_model?.costs">
            费用：佣金 {{ (portfolioResult.account.execution_model.costs.commission_rate * 100).toFixed(3) }}%、
            最低佣金 {{ portfolioResult.account.execution_model.costs.minimum_commission }} 元、
            卖出印花税 {{ (portfolioResult.account.execution_model.costs.sell_stamp_tax_rate * 100).toFixed(3) }}%、
            滑点 {{ (portfolioResult.account.execution_model.costs.slippage_rate * 100).toFixed(3) }}%、
            交易单位 {{ portfolioResult.account.execution_model.costs.lot_size }} 张。
          </span>
        </el-alert>
        <el-table v-if="portfolioResult.account?.open_holdings?.length"
                  :data="portfolioResult.account.open_holdings" size="small" style="margin-bottom:8px">
          <el-table-column label="未平仓转债" width="110"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column prop="shares" label="张数" width="80" />
          <el-table-column prop="entry_price" label="成本价" width="90" />
          <el-table-column prop="mark_price" label="估值价" width="90" />
          <el-table-column prop="market_value" label="市值" width="110" />
          <el-table-column label="浮动盈亏">
            <template #default="{ row }"><span :class="row.unrealized_pnl >= 0 ? 'pct-up' : 'pct-down'">
              {{ row.unrealized_pnl.toFixed(2) }}</span></template>
          </el-table-column>
        </el-table>
        <el-alert :type="portfolioResult.significance.n >= 30 && (portfolioResult.significance.clusters ?? 0) >= 20 ? 'info' : 'warning'"
                  :closable="false" style="margin-bottom:8px">
          <template #title>
            统计检验：{{ portfolioResult.significance.verdict }}；
            样本 {{ portfolioResult.significance.n }} 笔 / {{ portfolioResult.significance.clusters ?? '-' }} 个退出交易日；
            等权买入持有参考 {{ pct(portfolioResult.significance.benchmark_buy_hold) }}
            <span v-if="portfolioResult.significance.ci95">
              · 交易均值95%区间 {{ pct(portfolioResult.significance.ci95[0]) }} ~ {{ pct(portfolioResult.significance.ci95[1]) }}
            </span>
            <span v-if="portfolioResult.significance.method_note"> · {{ portfolioResult.significance.method_note }}</span>
          </template>
        </el-alert>
        <h4>单券贡献</h4>
        <el-table :data="portfolioResult.per_bond" size="small" max-height="220">
          <el-table-column label="转债代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column label="组合收益贡献" width="120">
            <template #default="{ row }">{{ pct(row.total_return) }}</template>
          </el-table-column>
          <el-table-column label="已实现盈亏" width="110">
            <template #default="{ row }">{{ row.realized_pnl == null ? '-' : row.realized_pnl.toFixed(2) }}</template>
          </el-table-column>
          <el-table-column label="最大回撤" width="100">
            <template #default="{ row }">{{ row.max_drawdown == null ? '-' : pct(row.max_drawdown) }}</template>
          </el-table-column>
          <el-table-column prop="sharpe" label="夏普" width="80">
            <template #default="{ row }">{{ row.sharpe == null ? '-' : row.sharpe }}</template>
          </el-table-column>
          <el-table-column prop="trades" label="交易数" width="80" />
          <el-table-column label="胜率">
            <template #default="{ row }">{{ pct(row.win_rate) }}</template>
          </el-table-column>
        </el-table>
        <h4>组合交易明细</h4>
        <el-table :data="portfolioResult.trades" size="small" max-height="260">
          <el-table-column label="代码" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column prop="entry_time" label="买入时间" min-width="145" />
          <el-table-column prop="exit_time" label="卖出时间" min-width="145" />
          <el-table-column prop="entry_price" label="买入价" width="90" />
          <el-table-column prop="exit_price" label="卖出价" width="90" />
          <el-table-column prop="pnl" label="盈亏(元)" width="100" />
          <el-table-column prop="reason" label="退出原因" min-width="130" />
        </el-table>
      </template>
      <el-empty v-else description="输入至少两只转债后运行组合回测" />
    </el-tab-pane>

    <!-- ===== 多规律融合 ===== -->
    <el-tab-pane label="策略实验室" name="fusion">
      <div class="fusion-flow-bar">
        <div><b>01 策略构建</b><span>定义买卖条件与风险参数</span></div>
        <div><b>02 回测执行</b><span>验证单券与组合表现</span></div>
        <div><b>03 实验比较</b><span>消融、市场状态和成本压力</span></div>
        <div><b>04 样本外验证</b><span>固定版本滚动验证</span></div>
        <div><b>05 研究报告</b><span>汇总收益、风险和交易证据</span></div>
      </div>
      <el-alert type="info" :closable="false" style="margin-bottom:10px"
        title="策略构建：先设置必选硬条件，再用可选维度评分；正股联动严格按相同时间戳匹配，缺失数据会单独报告。信号收盘确认、下一可执行bar成交。" />
      <el-tabs v-model="fusionWorkspaceTab" type="card" class="fusion-workspace-tabs">
        <el-tab-pane label="策略构建" name="build">

      <el-card shadow="never" style="margin-bottom:10px">
        <template #header><div class="fusion-section-title">第一步 · 策略基本信息与单券验证</div></template>
        <div class="fusion-toolbar">
          <ConvertibleBondSelector v-model="code" mode="single" style="width:280px" />
          <span class="hint">最长持有 Bar</span><el-input-number v-model="fusionMaxHold" :min="1" :max="48" size="small" />
          <span class="hint">止损%</span><el-input-number v-model="fusionStopLoss" :min="0.5" :max="20" :step="0.5" size="small" />
          <span class="hint">止盈%</span><el-input-number v-model="fusionTakeProfit" :min="0" :max="50" :step="0.5" size="small" />
          <el-button type="primary" :loading="running" @click="runFusion">运行单券验证</el-button>
        </div>
      </el-card>
      <el-card shadow="never" style="margin-bottom:10px">
        <template #header><div class="fusion-section-title">第二步 · 规律维度与融合逻辑</div></template>
        <el-alert type="warning" :closable="false" style="margin-bottom:10px"
          title="必选维度是入场硬门槛；可选维度只参与加权评分。评分范围默认只计算可选维度，避免必选维度权重过高使评分门槛失效。" />
        <el-row :gutter="10">
          <el-col :xs="24" :md="8">
            <el-card shadow="never" class="dimension-card">
              <template #header>趋势维度 <el-tag v-if="fusionRequired.includes('trend')" type="success">必选</el-tag></template>
              <el-checkbox-group v-model="fusionTrend">
                <el-checkbox label="ma20_above">价格站上 MA20</el-checkbox>
                <el-checkbox label="ma20_rising">MA20 向上</el-checkbox>
                <el-checkbox label="ma20_falling">MA20 向下</el-checkbox>
                <el-checkbox label="ma20_support">MA20 承接</el-checkbox>
              </el-checkbox-group>
              <div class="dimension-options">
                <el-select v-model="fusionModes.trend" size="small"><el-option label="全部满足 AND" value="all"/><el-option label="满足任一 OR" value="any"/></el-select>
                <el-input-number v-model="fusionWeights.trend" :min="0" :max="100" :step="0.1" size="small"/>
              </div>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="8">
            <el-card shadow="never" class="dimension-card">
              <template #header>动量维度 <el-tag v-if="fusionRequired.includes('momentum')" type="success">必选</el-tag></template>
              <el-checkbox-group v-model="fusionMomentum">
                <el-checkbox label="macd_turn_up">MACD 拐头向上</el-checkbox><el-checkbox label="kdj_turn_up">KDJ 拐头向上</el-checkbox>
                <el-checkbox label="macd_bull">MACD 多头</el-checkbox><el-checkbox label="kdj_oversold">KDJ 超卖</el-checkbox>
              </el-checkbox-group>
              <div class="dimension-options">
                <el-select v-model="fusionModes.momentum" size="small"><el-option label="全部满足 AND" value="all"/><el-option label="满足任一 OR" value="any"/></el-select>
                <el-input-number v-model="fusionWeights.momentum" :min="0" :max="100" :step="0.1" size="small"/>
              </div>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="8">
            <el-card shadow="never" class="dimension-card">
              <template #header>正股联动 <el-tag v-if="fusionRequired.includes('stock_linkage')" type="success">必选</el-tag><el-tag v-else>可选评分</el-tag></template>
              <el-checkbox-group v-model="fusionStock">
                <el-checkbox label="stock_rising">正股上涨</el-checkbox><el-checkbox label="stock_falling">正股下跌</el-checkbox>
                <el-checkbox label="stock_bond_aligned_up">正股与转债同步走强</el-checkbox>
                <el-checkbox label="bond_outperforming_stock">转债相对正股更强</el-checkbox>
                <el-checkbox label="bond_outperforming_stock_while_stock_rising">正股上涨且转债相对更强</el-checkbox>
                <el-checkbox label="bond_underperforming_stock">转债相对正股明显偏弱</el-checkbox>
                <el-checkbox label="stock_bond_divergence">正股涨、转债跌</el-checkbox>
              </el-checkbox-group>
              <div class="dimension-options">
                <el-select v-model="fusionModes.stock_linkage" size="small"><el-option label="全部满足 AND" value="all"/><el-option label="满足任一 OR" value="any"/></el-select>
                <el-input-number v-model="fusionWeights.stock_linkage" :min="0" :max="100" :step="0.1" size="small"/>
              </div>
              <el-text type="info" size="small">严格时间戳匹配；缺失数据不等于条件不满足。</el-text>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="8">
            <el-card shadow="never" class="dimension-card">
              <template #header>成交量维度 <el-tag v-if="fusionRequired.includes('volume')" type="success">必选</el-tag><el-tag v-else>可选评分</el-tag></template>
              <el-checkbox-group v-model="fusionVolume"><el-checkbox label="volume_surge">成交量放大</el-checkbox><el-checkbox label="volume_dry">成交量萎缩</el-checkbox></el-checkbox-group>
              <div class="dimension-options"><el-select v-model="fusionModes.volume" size="small"><el-option label="AND" value="all"/><el-option label="OR" value="any"/></el-select><el-input-number v-model="fusionWeights.volume" :min="0" :max="100" :step="0.1" size="small"/></div>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="8">
            <el-card shadow="never" class="dimension-card">
              <template #header>日内 VWAP 维度 <el-tag v-if="fusionRequired.includes('vwap')" type="success">必选</el-tag><el-tag v-else>可选评分</el-tag></template>
              <el-checkbox-group v-model="fusionVwap">
                <el-checkbox label="vwap_above">价格站上日内 VWAP</el-checkbox>
                <el-checkbox label="vwap_reclaim">回踩后重新收复 VWAP</el-checkbox>
                <el-checkbox label="vwap_pullback">VWAP 回踩确认</el-checkbox>
                <el-checkbox label="vwap_slope_up">VWAP 斜率向上</el-checkbox>
              </el-checkbox-group>
              <div class="dimension-options">
                <el-select v-model="fusionModes.vwap" size="small"><el-option label="全部满足 AND" value="all"/><el-option label="满足任一 OR" value="any"/></el-select>
                <el-input-number v-model="fusionWeights.vwap" :min="0" :max="100" :step="0.1" size="small"/>
              </div>
              <el-text type="info" size="small">按交易日重置；适合趋势行情回踩，不建议在单边下跌中单独使用。</el-text>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="8">
            <el-card shadow="never" class="dimension-card">
              <template #header>波动维度 <el-tag v-if="fusionRequired.includes('volatility')" type="success">必选</el-tag><el-tag v-else>可选评分</el-tag></template>
              <el-checkbox-group v-model="fusionVolatility"><el-checkbox label="range_expand">振幅扩张</el-checkbox></el-checkbox-group>
              <div class="dimension-options"><el-select v-model="fusionModes.volatility" size="small"><el-option label="AND" value="all"/><el-option label="OR" value="any"/></el-select><el-input-number v-model="fusionWeights.volatility" :min="0" :max="100" :step="0.1" size="small"/></div>
            </el-card>
          </el-col>
          <el-col :xs="24" :md="8">
            <el-card shadow="never" class="dimension-card">
              <template #header>价格行为维度 <el-tag v-if="fusionRequired.includes('price_action')" type="success">必选</el-tag><el-tag v-else>可选评分</el-tag></template>
              <el-checkbox-group v-model="fusionPriceAction"><el-checkbox label="ret3_up">近3 Bar 上涨</el-checkbox><el-checkbox label="ret3_down">近3 Bar 下跌</el-checkbox></el-checkbox-group>
              <div class="dimension-options"><el-select v-model="fusionModes.price_action" size="small"><el-option label="AND" value="all"/><el-option label="OR" value="any"/></el-select><el-input-number v-model="fusionWeights.price_action" :min="0" :max="100" :step="0.1" size="small"/></div>
            </el-card>
          </el-col>
        </el-row>
        <div class="fusion-logic-panel">
          <div><strong>必选硬条件</strong><el-checkbox-group v-model="fusionRequired"><el-checkbox label="trend">趋势</el-checkbox><el-checkbox label="momentum">动量</el-checkbox><el-checkbox label="vwap">VWAP</el-checkbox><el-checkbox label="stock_linkage">正股</el-checkbox><el-checkbox label="volume">成交量</el-checkbox><el-checkbox label="volatility">波动</el-checkbox><el-checkbox label="price_action">价格行为</el-checkbox></el-checkbox-group></div>
          <div class="fusion-toolbar">
            <span>评分范围</span><el-select v-model="fusionScoreScope" style="width:190px"><el-option label="仅可选维度评分" value="optional_dimensions"/><el-option label="全部配置维度评分" value="all_dimensions"/></el-select>
            <span>最低评分</span><el-slider v-model="fusionMinScore" :min="0" :max="1" :step="0.05" style="width:180px"/>
            <strong>{{ fusionMinScore.toFixed(2) }}</strong>
          </div>
          <el-alert type="info" :closable="false" class="fusion-preview" :title="fusionLogicPreview">
            <template #default>归一化评分权重：{{ JSON.stringify(fusionNormalizedWeights) }}</template>
          </el-alert>
        </div>
      </el-card>
      <el-card shadow="never" style="margin-bottom:10px">
        <template #header><div class="fusion-section-title">第三步 · 退出规则与风险控制</div></template>
        <el-checkbox-group v-model="fusionExitConditions">
          <el-checkbox label="macd_bear">MACD 转弱</el-checkbox><el-checkbox label="ma20_falling">MA20 下行</el-checkbox>
        </el-checkbox-group>
        <el-select v-model="fusionExitMode" size="small" style="width:150px;margin:8px 12px 0 0"><el-option label="全部满足 AND" value="all"/><el-option label="满足任一 OR" value="any"/></el-select>
        <el-text type="info" size="small">技术退出与止损、止盈、最长持有由统一回测执行引擎共同处理；止损优先级及成交时点沿用既有执行规则。</el-text>
      </el-card>
      <el-card shadow="never" style="margin-bottom:10px">
        <template #header><div class="fusion-section-title">第四步 · 保存策略版本</div></template>
        <div class="fusion-toolbar">
          <el-input v-model="fusionStrategyName" placeholder="策略名称" style="width:220px" />
          <el-input v-model="fusionStrategyDescription" placeholder="策略说明" style="width:320px" />
          <el-select v-model="selectedFusionStrategyId" clearable filterable placeholder="载入已保存策略版本" style="width:280px">
            <el-option v-for="item in savedFusionStrategies" :key="item.strategy_id"
              :value="item.strategy_id" :label="item.name + ' · V' + item.version" />
          </el-select>
          <el-button type="primary" :loading="running" @click="saveFusionDefinition">保存新版本</el-button>
          <el-button :loading="running" @click="loadSelectedFusionDefinition">载入策略配置</el-button>
        </div>
      </el-card>
      
        </el-tab-pane>
        <el-tab-pane label="回测执行" name="execute">
<el-card shadow="never" style="margin-bottom:10px">
        <template #header><div class="fusion-section-title">第五步 · 多转债共享资金组合回测</div></template>
        <div class="fusion-toolbar">
          <el-select v-model="fusionPortfolioCodes" multiple filterable clearable
            :multiple-limit="10" collapse-tags placeholder="选择2~10只转债"
            style="min-width:360px" :loading="market.loading">
            <el-option v-for="bond in strategyBondOptions" :key="bond.code"
              :value="bond.code" :label="bond.name + ' · ' + bond.code" />
          </el-select>
          <span class="hint">初始资金</span><el-input-number v-model="fusionPortfolioCash" :min="1000" :max="100000000" :step="10000" />
          <span class="hint">最大持仓</span><el-input-number v-model="fusionPortfolioMaxPositions" :min="1" :max="10" />
          <span class="hint">单券仓位%</span><el-input-number v-model="fusionPortfolioMaxPositionPct" :min="1" :max="100" />
          <span class="hint">总仓位%</span><el-input-number v-model="fusionPortfolioMaxExposurePct" :min="10" :max="100" />
          <el-button type="success" :loading="running" @click="runFusionPortfolio">运行组合回测</el-button>
        </div>
      </el-card>
      
        </el-tab-pane>
        <el-tab-pane label="实验比较" name="experiments">
<el-card shadow="never" style="margin-bottom:10px">
        <template #header><div class="fusion-section-title">第六步 · 策略稳健性与市场适应性研究</div></template>
        <div class="fusion-toolbar" style="margin-bottom:10px">
          <el-button :loading="running" @click="runFusionCostStress">成本压力测试</el-button>
          <el-button type="warning" plain :loading="running" @click="runFusionAblation">规律消融实验</el-button>
        </div>
        <el-divider content-position="left">市场适应性</el-divider>
        <div class="fusion-toolbar">
          <el-select v-model="fusionMarketIndex" style="width:160px">
            <el-option value="000001" label="上证指数" />
            <el-option value="399006" label="创业板指" />
          </el-select>
          <el-button type="primary" plain :loading="running" @click="runFusionMarketRegimes">市场状态分析</el-button>
          <el-button type="danger" plain :loading="running" @click="runFusionRegimeMatrix">市场×规律×风险×成本矩阵</el-button>
        </div>
        <el-text type="info" size="small">实验使用已保存的不可变策略版本。建议先完成组合回测，再依次执行样本外、成本压力和消融，最后分析市场状态及矩阵；矩阵不是自动切换策略的交易指令。</el-text>
      </el-card><template v-if="fusionAblationResult">
        <h4>规律消融实验：{{ fusionAblationResult.strategy_name }} · V{{ fusionAblationResult.strategy_version }}</h4>
        <el-alert type="info" :closable="false" style="margin-bottom:8px"
          :title="fusionAblationResult.note + '；参与标的：' + fusionAblationResult.codes.join('、')" />
        <el-table :data="fusionAblationResult.variants" size="small" stripe>
          <el-table-column prop="label" label="规则组合" min-width="180" />
          <el-table-column label="收益" width="100"><template #default="{ row }">{{ pct(row.metrics.total_return) }}</template></el-table-column>
          <el-table-column label="相对完整策略收益差" width="150"><template #default="{ row }">{{ pct(row.return_delta_vs_baseline) }}</template></el-table-column>
          <el-table-column label="最大回撤" width="110"><template #default="{ row }">{{ pct(row.metrics.max_drawdown) }}</template></el-table-column>
          <el-table-column label="回撤变化" width="110"><template #default="{ row }">{{ pct(row.drawdown_delta_vs_baseline) }}</template></el-table-column>
          <el-table-column label="夏普" prop="metrics.sharpe" width="90" />
          <el-table-column label="交易数" prop="trades" width="90" />
          <el-table-column label="胜率" width="90"><template #default="{ row }">{{ pct(row.metrics.win_rate) }}</template></el-table-column>
          <el-table-column label="正收益转债占比" width="130"><template #default="{ row }">{{ pct(row.positive_bond_ratio) }}</template></el-table-column>
          <el-table-column label="最差单券收益" width="120"><template #default="{ row }">{{ pct(row.worst_bond_return) }}</template></el-table-column>
          <el-table-column label="正收益交易" prop="positive_trades" width="110" />
        </el-table>
      </template><template v-if="fusionMarketRegimeResult">
        <h4>大盘状态识别：{{ fusionMarketRegimeResult.strategy_name }} · {{ fusionMarketRegimeResult.index_code }}</h4>
        <el-alert type="info" :closable="false" style="margin-bottom:8px"
          :title="'指数数据：' + fusionMarketRegimeResult.index_range.join(' ~ ') + '；' + fusionMarketRegimeResult.regime_thresholds.mapping + '；' + fusionMarketRegimeResult.note" />
        <el-row :gutter="10" style="margin-bottom:8px">
          <el-col :xs="12" :md="6"><el-card shadow="never"><div class="label">牛市状态bar数</div><div class="value">{{ fusionMarketRegimeResult.regime_bar_counts.bull ?? 0 }}</div></el-card></el-col>
          <el-col :xs="12" :md="6"><el-card shadow="never"><div class="label">震荡状态bar数</div><div class="value">{{ fusionMarketRegimeResult.regime_bar_counts.sideways ?? 0 }}</div></el-card></el-col>
          <el-col :xs="12" :md="6"><el-card shadow="never"><div class="label">熊市状态bar数</div><div class="value">{{ fusionMarketRegimeResult.regime_bar_counts.bear ?? 0 }}</div></el-card></el-col>
          <el-col :xs="12" :md="6"><el-card shadow="never"><div class="label">高风险状态bar数</div><div class="value">{{ fusionMarketRegimeResult.regime_bar_counts.high_risk ?? 0 }}</div></el-card></el-col>
          <el-col :xs="12" :md="6"><el-card shadow="never"><div class="label">预热/未知状态bar数</div><div class="value">{{ fusionMarketRegimeResult.regime_bar_counts.unknown ?? 0 }}</div></el-card></el-col>
        </el-row>
        <el-table :data="fusionMarketRegimeResult.scenarios" size="small" stripe>
          <el-table-column prop="regime" label="市场状态" width="110" />
          <el-table-column prop="bars" label="状态bar数" width="110" />
          <el-table-column label="策略收益" width="110"><template #default="{ row }">{{ pct(row.metrics.total_return) }}</template></el-table-column>
          <el-table-column label="最大回撤" width="110"><template #default="{ row }">{{ pct(row.metrics.max_drawdown) }}</template></el-table-column>
          <el-table-column label="夏普" prop="metrics.sharpe" width="90" />
          <el-table-column prop="trades" label="交易数" width="90" />
          <el-table-column label="胜率" width="90"><template #default="{ row }">{{ pct(row.metrics.win_rate) }}</template></el-table-column>
          <el-table-column prop="interpretation" label="观察重点" min-width="230" />
        </el-table>
      </template><template v-if="fusionRegimeMatrixResult">
        <h4>市场状态 × 规律组合 × 风险 × 成本 · 滚动样本外矩阵</h4>
        <el-alert type="info" :closable="false" style="margin-bottom:8px"
          :title="fusionRegimeMatrixResult.note + '；' + fusionRegimeMatrixResult.validation.note + '；样本外窗口：' + fusionRegimeMatrixResult.validation.completed_folds + '；矩阵单元：' + fusionRegimeMatrixResult.cell_count" />
        <el-table :data="fusionRegimeMatrixResult.summaries" size="small" stripe max-height="420">
          <el-table-column prop="variant" label="规律组合" min-width="150" />
          <el-table-column prop="regime" label="市场状态" width="100" />
          <el-table-column prop="risk_profile" label="风险画像" width="110" />
          <el-table-column label="成本倍数" width="90"><template #default="{ row }">{{ row.cost_multiplier.toFixed(1) }}x</template></el-table-column>
          <el-table-column label="正收益窗口" width="110"><template #default="{ row }">{{ row.positive_folds }}/{{ row.completed_folds }} ({{ pct(row.positive_fold_ratio) }})</template></el-table-column>
          <el-table-column label="平均收益" width="100"><template #default="{ row }">{{ pct(row.mean_return) }}</template></el-table-column>
          <el-table-column label="最差窗口" width="100"><template #default="{ row }">{{ pct(row.worst_return) }}</template></el-table-column>
          <el-table-column label="平均最大回撤" width="120"><template #default="{ row }">{{ pct(row.mean_max_drawdown) }}</template></el-table-column>
          <el-table-column label="最差回撤" width="100"><template #default="{ row }">{{ pct(row.worst_max_drawdown) }}</template></el-table-column>
          <el-table-column prop="total_trades" label="交易数" width="80" />
          <el-table-column label="平均最大仓位" width="120"><template #default="{ row }">{{ pct(row.mean_max_exposure) }}</template></el-table-column>
        </el-table>
        <h4>窗口级实验明细</h4>
        <el-table :data="fusionRegimeMatrixResult.cells" size="small" max-height="300">
          <el-table-column prop="fold" label="窗口" width="70" />
          <el-table-column prop="variant_label" label="规律组合" min-width="150" />
          <el-table-column prop="regime" label="市场状态" width="100" />
          <el-table-column prop="risk_profile" label="风险画像" width="110" />
          <el-table-column label="成本倍数" width="90"><template #default="{ row }">{{ row.cost_multiplier.toFixed(1) }}x</template></el-table-column>
          <el-table-column label="收益" width="100"><template #default="{ row }">{{ pct(row.metrics.total_return) }}</template></el-table-column>
          <el-table-column label="最大回撤" width="100"><template #default="{ row }">{{ pct(row.metrics.max_drawdown) }}</template></el-table-column>
          <el-table-column prop="trades" label="交易数" width="80" />
        </el-table>
      </template><template v-if="fusionCostStressResult">
        <h4>成本压力测试：{{ fusionCostStressResult.strategy_name }} · V{{ fusionCostStressResult.strategy_version }}</h4>
        <el-alert type="info" :closable="false" style="margin-bottom:8px"
          :title="fusionCostStressResult.note + '；参与标的：' + fusionCostStressResult!.codes.map(code => code + ' ' + fusionCostStressResult!.data_ranges[code]?.[0] + '~' + fusionCostStressResult!.data_ranges[code]?.[1]).join('；')" />
        <el-table :data="fusionCostStressResult.scenarios" size="small">
          <el-table-column label="成本倍数" width="110"><template #default="{ row }">{{ row.cost_multiplier.toFixed(1) }}x</template></el-table-column>
          <el-table-column label="佣金率" width="110"><template #default="{ row }">{{ (row.commission * 100).toFixed(4) }}%</template></el-table-column>
          <el-table-column label="滑点" width="110"><template #default="{ row }">{{ (row.slippage * 100).toFixed(3) }}%</template></el-table-column>
          <el-table-column label="组合收益" width="110"><template #default="{ row }">{{ pct(row.metrics.total_return) }}</template></el-table-column>
          <el-table-column label="最大回撤" width="110"><template #default="{ row }">{{ pct(row.metrics.max_drawdown) }}</template></el-table-column>
          <el-table-column label="夏普" prop="metrics.sharpe" width="90" />
          <el-table-column label="交易数" prop="trades" width="90" />
          <el-table-column label="胜率" width="90"><template #default="{ row }">{{ pct(row.metrics.win_rate) }}</template></el-table-column>
          <el-table-column label="买入持有基准" width="130"><template #default="{ row }">{{ pct(row.benchmark_buy_hold) }}</template></el-table-column>
        </el-table>
      </template>        </el-tab-pane>
        <el-tab-pane label="验证" name="validation">
          <el-card shadow="never" style="margin-bottom:10px">
            <template #header>固定配置样本外验证</template>
            <div class="fusion-toolbar">
              <el-button type="primary" :loading="running" @click="runFusionWalkForward">运行滚动样本外验证</el-button>
              <el-text type="info" size="small">固定已保存的策略版本，不在测试窗口重新调参；最多选择10只转债，防止验证窗口计算失控。</el-text>
            </div>
          </el-card>
          <template v-if="fusionWalkForwardResult">
        <h4>固定策略滚动样本外验证：{{ fusionWalkForwardResult.strategy_name }} · V{{ fusionWalkForwardResult.strategy_version }}</h4>
        <el-alert type="info" :closable="false" style="margin-bottom:8px"
          :title="fusionWalkForwardResult.validation.return_basis + (fusionWalkForwardResult.skipped.length ? '；跳过标的：' + fusionWalkForwardResult.skipped.join('、') : '')" />
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">有效窗口</div><div class="value">{{ fusionWalkForwardResult.validation.completed_folds }} / {{ fusionWalkForwardResult.validation.total_folds }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">正收益窗口</div><div class="value">{{ fusionWalkForwardResult.validation.positive_folds }} / {{ fusionWalkForwardResult.validation.completed_folds }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">窗口正收益率</div><div class="value">{{ pct(fusionWalkForwardResult.validation.positive_fold_ratio) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">平均窗口收益</div><div class="value">{{ pct(fusionWalkForwardResult.validation.mean_fold_return) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">最差窗口收益</div><div class="value">{{ pct(fusionWalkForwardResult.validation.worst_fold_return) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">样本外交易数</div><div class="value">{{ fusionWalkForwardResult.validation.total_trades }}</div></el-card></el-col>
        </el-row>
        <el-table :data="fusionWalkForwardResult.folds" size="small">
          <el-table-column prop="fold" label="窗口" width="70" />
          <el-table-column prop="test_start" label="测试开始" min-width="150" />
          <el-table-column prop="test_end" label="测试结束" min-width="150" />
          <el-table-column prop="status" label="状态" width="90" />
          <el-table-column label="收益" width="100"><template #default="{ row }">{{ row.metrics ? pct(row.metrics.total_return) : "-" }}</template></el-table-column>
          <el-table-column label="最大回撤" width="100"><template #default="{ row }">{{ row.metrics ? pct(row.metrics.max_drawdown) : "-" }}</template></el-table-column>
          <el-table-column label="交易数" width="90"><template #default="{ row }">{{ row.trades ?? "-" }}</template></el-table-column>
          <el-table-column prop="reason" label="说明" min-width="180" />
        </el-table>
      </template>
        </el-tab-pane>
        <el-tab-pane label="报告" name="report">
          <template v-if="fusionPortfolioResult">
        <h4>多转债组合结果：{{ fusionPortfolioResult.strategy }} · V{{ fusionPortfolioResult.strategy_version }}</h4>
        <el-alert type="info" :closable="false" style="margin-bottom:8px"
          :title="fusionPortfolioResult.note + '；数据范围：' + fusionPortfolioResult!.codes.map(code => code + ' ' + fusionPortfolioResult!.data_ranges[code]?.[0] + '~' + fusionPortfolioResult!.data_ranges[code]?.[1]).join('；') + (fusionPortfolioResult.skipped.length ? '；跳过：' + fusionPortfolioResult.skipped.join('；') : '')" />
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">组合收益</div><div class="value">{{ pct(fusionPortfolioResult.metrics.total_return) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">最大回撤</div><div class="value">{{ pct(fusionPortfolioResult.metrics.max_drawdown) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">夏普</div><div class="value">{{ fusionPortfolioResult.metrics.sharpe }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">交易 / 胜率</div><div class="value">{{ fusionPortfolioResult.metrics.trades }} / {{ pct(fusionPortfolioResult.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">盈利因子</div><div class="value">{{ fusionPortfolioResult.metrics.profit_factor ?? "-" }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">等权买入持有基准</div><div class="value">{{ pct(fusionPortfolioResult.significance.benchmark_buy_hold) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">拒绝入场</div><div class="value">{{ fusionPortfolioResult.account?.rejected_entries ?? 0 }}</div></el-card></el-col>
        </el-row>
        <FusionEquityChart :times="fusionPortfolioResult.equity.times" :values="fusionPortfolioResult.equity.values" title="共享资金组合净值曲线" />
        <h4>正股联动数据质量</h4>
        <el-table :data="Object.entries(fusionPortfolioResult.stock_linkage).map(([code, value]) => ({ code, ...value }))" size="small">
          <el-table-column label="转债" width="110"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column label="正股源数据" width="140"><template #default="{ row }">{{ !row.available ? "不可用" : row.match_ratio === 0 ? "已获取但未匹配" : row.match_ratio < 1 ? "部分匹配" : "完整匹配" }}</template></el-table-column>
          <el-table-column label="时间戳匹配率"><template #default="{ row }">{{ pct(row.data_coverage ?? row.match_ratio) }}</template></el-table-column>
          <el-table-column prop="missing_bars" label="缺失 Bar" width="100" />
        </el-table>
        <h4>各转债贡献</h4>
        <el-table :data="fusionPortfolioResult.per_bond" size="small">
          <el-table-column label="转债代码" width="110"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column label="已实现收益" width="120"><template #default="{ row }">{{ pct(row.total_return) }}</template></el-table-column>
          <el-table-column prop="trades" label="交易次数" width="100" />
          <el-table-column label="胜率" width="100"><template #default="{ row }">{{ pct(row.win_rate) }}</template></el-table-column>
          <el-table-column prop="realized_pnl" label="已实现盈亏(元)" />
        </el-table>
        <h4>组合交易明细</h4>
        <el-table :data="fusionPortfolioResult.trades" size="small" max-height="280">
          <el-table-column label="转债" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column prop="entry_time" label="买入时间" min-width="150" />
          <el-table-column prop="exit_time" label="卖出时间" min-width="150" />
          <el-table-column prop="pnl" label="盈亏(元)" width="110" />
          <el-table-column prop="ret" label="收益率" width="100"><template #default="{ row }">{{ pct(Number(row.ret)) }}</template></el-table-column>
          <el-table-column prop="reason" label="退出原因" min-width="110" />
        </el-table>
      </template>
          <template v-if="fusionResult">
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">策略收益</div><div class="value" :class="fusionResult.metrics.total_return >= 0 ? 'pct-up' : 'pct-down'">{{ pct(fusionResult.metrics.total_return) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">最大回撤</div><div class="value">{{ pct(fusionResult.metrics.max_drawdown) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">夏普比率</div><div class="value">{{ fusionResult.metrics.sharpe }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">交易 / 胜率</div><div class="value">{{ fusionResult.metrics.trades }} / {{ pct(fusionResult.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">盈亏比</div><div class="value">{{ fusionResult.metrics.profit_factor ?? "-" }}</div></el-card></el-col>
          <el-col :xs="12" :md="4"><el-card shadow="never"><div class="label">信号数 / bar数</div><div class="value">{{ fusionResult.signal_count }} / {{ fusionResult.bars }}</div></el-card></el-col>
        </el-row>
        <el-alert type="info" :closable="false" style="margin-bottom:8px">
          数据范围：{{ fusionResult.data_range[0] }} ~ {{ fusionResult.data_range[1] }}；正股源数据：{{ fusionResult.stock_linkage_available ? "已获取" : "不可用" }}；时间戳匹配率 {{ pct(fusionResult.stock_linkage_data_coverage ?? fusionResult.stock_linkage_match_ratio) }}；缺失 Bar {{ fusionResult.stock_linkage_missing_bars ?? "-" }}；评分范围 {{ fusionResult.score_scope === "optional_dimensions" ? "仅可选维度" : "全部维度" }}；成交模型：{{ fusionResult.execution.cost_model }}；{{ fusionResult.note }}
        </el-alert>
        <FusionEquityChart :times="fusionResult.equity.times" :values="fusionResult.equity.values" title="单券融合策略净值曲线" />
        <h4>各维度触发次数</h4>
        <el-descriptions :column="3" border size="small">
          <el-descriptions-item v-for="(value, key) in fusionResult.dimension_hits" :key="key" :label="String(key)">{{ value }}</el-descriptions-item>
        </el-descriptions>
        <h4>融合策略交易明细</h4>
        <el-table :data="fusionResult.trades" size="small" max-height="300">
          <el-table-column prop="entry_time" label="买入时间" min-width="150" />
          <el-table-column prop="exit_time" label="卖出时间" min-width="150" />
          <el-table-column prop="entry_price" label="买入价" width="90" />
          <el-table-column prop="exit_price" label="卖出价" width="90" />
          <el-table-column label="收益率" width="100"><template #default="{ row }"><span :class="(row.ret ?? 0) >= 0 ? 'pct-up' : 'pct-down'">{{ pct(row.ret) }}</span></template></el-table-column>
          <el-table-column prop="pnl" label="盈亏(元)" width="100" />
          <el-table-column prop="reason" label="退出原因" min-width="120" />
        </el-table>
      </template>
        
          <el-empty v-if="!fusionResult" description="完成规律配置后先运行单券验证；确认信号逻辑后再保存策略并开展组合与样本外研究" />
</el-tab-pane>
        <el-tab-pane label="传统超跌反弹" name="oversold">
      <el-alert type="warning" :closable="false" style="margin-bottom:10px"
        title="15分钟收盘确认、下一可执行bar开盘入场；指数过滤只使用前一交易日数据。计划风险预算不保证实际最大亏损。" />
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px">
        <ConvertibleBondSelector v-model="code" mode="single" style="width:260px" />
        <span>资金</span><el-input-number v-model="oversoldCash" :min="1000" :max="100000000" :step="10000" />
        <span>止损%</span><el-input-number v-model="oversoldStopLoss" :min="0.5" :max="2" :step="0.1" />
        <span>账户风险%</span><el-input-number v-model="oversoldRiskBudget" :min="0.1" :max="2" :step="0.1" />
        <span>单券仓位%</span><el-input-number v-model="oversoldMaxPosition" :min="1" :max="50" :step="1" />
        <span>最长持有bar</span><el-input-number v-model="oversoldMaxHold" :min="1" :max="64" :step="1" />
        <el-button type="primary" :loading="running" @click="runOversoldRebound">运行15分钟回测</el-button>
      </div>

      <el-divider content-position="left">多转债共享资金组合回测</el-divider>
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px">
        <el-select v-model="oversoldPortfolioCodes" multiple filterable clearable
                   :multiple-limit="10" collapse-tags :max-collapse-tags="4"
                   placeholder="选择2~10只可转债" style="width:420px" :loading="market.loading">
          <el-option v-for="bond in strategyBondOptions" :key="bond.code"
                     :value="bond.code" :label="bond.name + ' · ' + bond.code" />
        </el-select>
        <el-tag type="info">已选 {{ oversoldPortfolioCodes.length }} / 10</el-tag>
        <el-button type="primary" :loading="running" @click="runOversoldPortfolio">运行组合回测</el-button>
      </div>
      <el-alert type="info" :closable="false" style="margin-bottom:8px"
        title="组合共用一份资金；按账户风险预算和前一交易日市场状态缩放仓位，最多同时持有5只。组合版已加入bar内保护止损；成交量参与率与部分成交尚未建模。" />
      <template v-if="oversoldPortfolioResult">
        <el-row :gutter="12" style="margin-bottom:10px">
          <el-col :span="6"><el-card shadow="never"><div class="label">组合收益</div><div class="value">{{ pct(oversoldPortfolioResult.metrics.total_return) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">最大回撤</div><div class="value">{{ pct(oversoldPortfolioResult.metrics.max_drawdown) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">交易数 / 胜率</div><div class="value">{{ oversoldPortfolioResult.metrics.trades }} / {{ pct(oversoldPortfolioResult.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">最大仓位</div><div class="value">{{ pct(oversoldPortfolioResult.account.max_exposure_seen) }}</div></el-card></el-col>
        </el-row>
        <el-alert type="warning" :closable="false" style="margin-bottom:8px"
          :title="'风险预算仓位：' + pct(oversoldPortfolioResult.risk.risk_sized_position_pct) + '；实际亏损超过2%的交易：' + oversoldPortfolioResult.risk.actual_losses_over_2pct + '笔；最差单笔：' + pct(oversoldPortfolioResult.risk.worst_trade_return) + '。' + oversoldPortfolioResult.risk.note" />
        <el-table :data="oversoldPortfolioResult.per_bond" size="small" style="margin-bottom:8px">
          <el-table-column label="转债代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column label="已实现盈亏" width="120"><template #default="{ row }">{{ row.realized_pnl.toFixed(2) }}</template></el-table-column>
          <el-table-column label="交易数" prop="trades" width="80" />
          <el-table-column label="胜率" width="90"><template #default="{ row }">{{ pct(row.win_rate) }}</template></el-table-column>
        </el-table>
        <el-table :data="oversoldPortfolioResult.trades" size="small" max-height="300">
          <el-table-column label="代码" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column prop="entry_time" label="买入时间" min-width="145" />
          <el-table-column prop="exit_time" label="卖出时间" min-width="145" />
          <el-table-column prop="ret" label="收益率" width="90"><template #default="{ row }">{{ pct(row.ret) }}</template></el-table-column>
          <el-table-column prop="pnl" label="盈亏" width="100" />
          <el-table-column prop="reason" label="退出原因" min-width="130" />
        </el-table>
      </template>

      <template v-if="oversoldResult">
        <el-row :gutter="12" style="margin-bottom:10px">
          <el-col :span="6"><el-card shadow="never"><div class="label">策略收益</div><div class="value">{{ pct(oversoldResult.metrics.total_return) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">最大回撤</div><div class="value">{{ pct(oversoldResult.metrics.max_drawdown) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">交易次数 / 胜率</div><div class="value">{{ oversoldResult.metrics.trades }} / {{ pct(oversoldResult.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">入场信号</div><div class="value">{{ oversoldResult.signal_count }}</div></el-card></el-col>
        </el-row>
        <el-alert type="info" :closable="false" style="margin-bottom:8px"
          :title="'行情区间：' + oversoldResult.data_range.join(' 至 ') + '；市场状态：' + JSON.stringify(oversoldResult.market_regime)" />
        <el-alert type="warning" :closable="false" style="margin-bottom:8px"
          :title="'账户风险预算：' + (oversoldResult.risk.risk_budget_pct*100).toFixed(2) + '%；风险预算对应仓位：' + (oversoldResult.risk.risk_sized_position_pct*100).toFixed(1) + '%；实际亏损超过2%的交易：' + oversoldResult.risk.actual_losses_over_2pct + '笔；最差单笔：' + pct(oversoldResult.risk.worst_trade_return) + '。跳空可能超预算。'" />
        <div style="display:flex;gap:8px;margin:10px 0">
          <el-button :loading="running" @click="runOversoldValidation">滚动样本外验证</el-button>
          <el-button :loading="running" @click="runOversoldCostStress">成本压力测试（1/1.5/2倍）</el-button>
        </div>
        <el-card v-if="oversoldValidation" shadow="never" style="margin-bottom:8px">
          <b>样本外验证</b>
          <div>完成 {{ oversoldValidation.validation.completed_folds }} / {{ oversoldValidation.validation.total_folds }} 折；
            正收益折数 {{ oversoldValidation.validation.positive_folds }}；
            平均折收益 {{ pct(oversoldValidation.validation.mean_fold_return) }}；
            最差折收益 {{ pct(oversoldValidation.validation.worst_fold_return) }}；
            最差折回撤 {{ pct(oversoldValidation.validation.worst_fold_max_drawdown) }}</div>
          <el-table :data="oversoldValidation.folds" size="small">
            <el-table-column prop="fold" label="折" width="55" />
            <el-table-column prop="test_start" label="测试开始" min-width="150" />
            <el-table-column prop="test_end" label="测试结束" min-width="150" />
            <el-table-column label="收益" width="90"><template #default="{ row }">{{ pct(row.metrics.total_return) }}</template></el-table-column>
            <el-table-column label="最大回撤" width="100"><template #default="{ row }">{{ pct(row.metrics.max_drawdown) }}</template></el-table-column>
            <el-table-column prop="trades" label="交易数" width="80" />
          </el-table>
        </el-card>
        <el-card v-if="oversoldCostStress" shadow="never" style="margin-bottom:8px">
          <b>成本压力测试</b>
          <el-table :data="oversoldCostStress.scenarios" size="small">
            <el-table-column prop="cost_multiplier" label="成本倍数" width="100" />
            <el-table-column label="收益" width="100"><template #default="{ row }">{{ pct(row.metrics.total_return) }}</template></el-table-column>
            <el-table-column label="最大回撤" width="100"><template #default="{ row }">{{ pct(row.metrics.max_drawdown) }}</template></el-table-column>
            <el-table-column label="胜率" width="90"><template #default="{ row }">{{ pct(row.metrics.win_rate) }}</template></el-table-column>
            <el-table-column prop="trades" label="交易数" width="80" />
          </el-table>
        </el-card>
        <el-table :data="oversoldResult.trades" size="small" max-height="360">
          <el-table-column prop="entry_time" label="买入时间" min-width="155" />
          <el-table-column prop="exit_time" label="卖出时间" min-width="155" />
          <el-table-column prop="entry_price" label="买入价" width="95" />
          <el-table-column prop="exit_price" label="卖出价" width="95" />
          <el-table-column prop="ret" label="收益率" width="95"><template #default="{ row }">{{ pct(row.ret) }}</template></el-table-column>
          <el-table-column prop="pnl" label="盈亏(元)" width="110" />
          <el-table-column prop="reason" label="退出原因" min-width="160" />
        </el-table>
      </template>
    </el-tab-pane>
    <!-- ===== 策略库 ===== -->
    <el-tab-pane label="策略库" name="lab">
      <el-alert type="info" :closable="false" style="margin-bottom:8px"
                title="可从下拉框单选/多选转债，也可一键载入服务端保存的自选股；最多10只。先验证策略，再进行训练/样本外优化。优化结果默认只建议人工复核，不会自动启用。" />
      <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px">
        <el-select v-model="selectedStrategy" filterable style="width:280px" placeholder="选择策略">
          <el-option v-for="item in strategies" :key="item.key" :value="item.key"
                     :label="item.name + ' · ' + item.timeframe" />
        </el-select>
        <el-select v-model="strategyCodes" multiple filterable clearable :multiple-limit="10" collapse-tags
                   :max-collapse-tags="3" collapse-tags-tooltip
                   placeholder="选择转债（支持多选，最多10只）"
                   style="width:420px" :loading="market.loading">
          <el-option v-for="bond in strategyBondOptions" :key="bond.code"
                     :value="bond.code"
                     :label="bond.name + ' · ' + bond.code" />
        </el-select>
        <el-button @click="loadFavoriteCodes">载入我的自选股</el-button>
        <el-tag type="info">已选 {{ strategyCodes.length }} / 10</el-tag>
        <el-button type="primary" :loading="running" @click="runStrategy">验证策略</el-button>
        <el-button :loading="running" :disabled="!strategies.find(x => x.key === selectedStrategy)?.optimizable"
                   @click="optimizeStrategy">单次样本外优化</el-button>
        <el-button :loading="running" :disabled="!strategies.find(x => x.key === selectedStrategy)?.optimizable"
                   @click="runWalkForward">滚动 Walk-forward</el-button>
      </div>
      <el-table :data="strategies" size="small" max-height="240" highlight-current-row
                @row-click="selectStrategy">
        <el-table-column prop="name" label="策略" width="190" />
        <el-table-column prop="timeframe" label="周期" width="80" />
        <el-table-column label="类型" width="90">
          <template #default="{ row }">{{ row.kind === 'trade' ? '交易策略' : '事件研究' }}</template>
        </el-table-column>
        <el-table-column prop="description" label="规则说明" min-width="360" show-overflow-tooltip />
        <el-table-column prop="evidence" label="研究依据" min-width="300" show-overflow-tooltip />
        <el-table-column label="自动优化" width="100">
          <template #default="{ row }">{{ row.optimizable ? '支持' : '不支持' }}</template>
        </el-table-column>
      </el-table>
      <template v-if="strategyResult?.kind === 'trade' && strategyResult.metrics">
        <h4>策略验证结果：{{ strategyResult.name }}</h4>
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :span="5"><el-card shadow="never"><div class="label">总收益</div>
            <div class="value">{{ pct(strategyResult.metrics.total_return) }}</div></el-card></el-col>
          <el-col :span="5"><el-card shadow="never"><div class="label">最大回撤</div>
            <div class="value">{{ pct(strategyResult.metrics.max_drawdown) }}</div></el-card></el-col>
          <el-col :span="5"><el-card shadow="never"><div class="label">夏普</div>
            <div class="value">{{ strategyResult.metrics.sharpe }}</div></el-card></el-col>
          <el-col :span="5"><el-card shadow="never"><div class="label">交易 / 胜率</div>
            <div class="value">{{ strategyResult.metrics.trades }} / {{ pct(strategyResult.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">盈亏比</div>
            <div class="value">{{ strategyResult.metrics.profit_factor ?? '-' }}</div></el-card></el-col>
        </el-row>
      </template>
      <template v-if="strategyResult?.kind === 'event'">
        <h4>事件统计：{{ strategyResult.name }}</h4>
        <el-table :data="strategyResult.event || []" size="small">
          <el-table-column prop="name" label="事件" />
          <el-table-column prop="n" label="样本数" width="100" />
          <el-table-column label="后续均值" width="120">
            <template #default="{ row }">{{ row.mean_next == null ? '-' : pct(row.mean_next) }}</template>
          </el-table-column>
          <el-table-column label="上涨概率" width="120">
            <template #default="{ row }">{{ row.win_rate == null ? '-' : pct(row.win_rate) }}</template>
          </el-table-column>
          <el-table-column label="下跌概率" width="120">
            <template #default="{ row }">{{ row.down_prob == null ? '-' : pct(row.down_prob) }}</template>
          </el-table-column>
        </el-table>
      </template>
      <template v-if="walkForwardResult">
        <h4>滚动 Walk-forward：{{ walkForwardResult.verdict }}</h4>
        <el-alert type="warning" :closable="false" style="margin-bottom:8px"
          :title="'收益口径：' + walkForwardResult.return_basis + '。每个窗口独立选参，不能把各窗口收益理解为连续实盘复利。'" />
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :span="6"><el-card shadow="never"><div class="label">有效测试窗口</div>
            <div class="value">{{ walkForwardResult.oos_summary.valid_folds }} / {{ walkForwardResult.oos_summary.total_folds }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">样本外交易</div>
            <div class="value">{{ walkForwardResult.oos_summary.trades }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">加权单笔均值</div>
            <div class="value">{{ pct(walkForwardResult.oos_summary.weighted_mean_trade_return) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">正收益窗口</div>
            <div class="value">{{ walkForwardResult.oos_summary.positive_folds }} / {{ walkForwardResult.oos_summary.valid_folds }}</div></el-card></el-col>
        </el-row>
        <el-table :data="walkForwardResult.folds" size="small">
          <el-table-column prop="fold" label="窗口" width="65" />
          <el-table-column prop="test_start" label="测试开始" min-width="120" />
          <el-table-column prop="test_end" label="测试结束" min-width="120" />
          <el-table-column prop="status" label="状态" width="105" />
          <el-table-column label="训练交易" width="90">
            <template #default="{ row }">{{ row.train?.n ?? "-" }}</template>
          </el-table-column>
          <el-table-column label="测试交易" width="90">
            <template #default="{ row }">{{ row.test?.n ?? "-" }}</template>
          </el-table-column>
          <el-table-column label="样本外单笔均值" width="130">
            <template #default="{ row }">{{ pct(row.test?.mean_ret) }}</template>
          </el-table-column>
          <el-table-column label="证券平均收益" width="120">
            <template #default="{ row }">{{ pct(row.test?.total_return) }}</template>
          </el-table-column>
          <el-table-column label="该窗训练选参" min-width="190" show-overflow-tooltip>
            <template #default="{ row }">{{ JSON.stringify(row.selected_params || {}) }}</template>
          </el-table-column>
        </el-table>
      </template>
      <template v-if="optimizeResult">
        <h4>样本外优化：{{ optimizeResult.verdict || optimizeResult.error }}</h4>
        <el-alert v-if="optimizeResult.error" type="warning" :closable="false" :title="optimizeResult.error" />
        <template v-else>
          <el-row :gutter="12">
            <el-col :span="8"><el-card shadow="never"><div class="label">训练段</div>
              <div class="value">{{ optimizeResult.train?.n ?? 0 }} 笔 · {{ pct(optimizeResult.train?.mean_ret) }}</div></el-card></el-col>
            <el-col :span="8"><el-card shadow="never"><div class="label">样本外</div>
              <div class="value">{{ optimizeResult.test?.n ?? 0 }} 笔 · {{ pct(optimizeResult.test?.mean_ret) }}</div></el-card></el-col>
            <el-col :span="8"><el-card shadow="never"><div class="label">建议参数</div>
              <div class="value" style="font-size:13px">{{ JSON.stringify(optimizeResult.recommended_params || {}) }}</div></el-card></el-col>
          </el-row>
          <el-table :data="optimizeResult.guards || []" size="small" style="margin-top:8px">
            <el-table-column prop="name" label="护栏" width="130" />
            <el-table-column label="结果" width="90">
              <template #default="{ row }">{{ row.ok ? '通过' : '未通过' }}</template>
            </el-table-column>
            <el-table-column prop="detail" label="说明" />
          </el-table>
        </template>
      </template>
    </el-tab-pane>
  </el-tabs>

      
      
      
      
      
      
      
      
    </el-tab-pane>

  </el-tabs>
</template>

<style scoped>
.macd-field-label { color: var(--el-text-color-secondary); font-size: 12px; white-space: nowrap; }
.fusion-flow-bar { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:8px; margin:4px 0 12px; }
.fusion-flow-bar > div { display:flex; flex-direction:column; gap:4px; padding:9px 10px; border:1px solid var(--el-border-color-lighter); border-radius:7px; background:var(--el-fill-color-lighter); min-width:0; }
.fusion-flow-bar b { color:var(--el-text-color-primary); font-size:12px; }
.fusion-flow-bar span { color:var(--el-text-color-secondary); font-size:11px; line-height:1.4; }
@media (max-width:1100px) { .fusion-flow-bar { grid-template-columns:repeat(3,minmax(0,1fr)); } }
@media (max-width:620px) { .fusion-flow-bar { grid-template-columns:repeat(2,minmax(0,1fr)); } }
.research-page-head { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; margin:4px 0 12px; }
.research-page-head h2 { margin:0 0 4px; font-size:18px; color:var(--el-text-color-primary); }
.research-page-head span { color:var(--el-text-color-secondary); font-size:12px; }
.research-page-actions { display:flex; gap:8px; flex-wrap:wrap; }
.fusion-workspace-tabs { margin-top: 8px; }
.fusion-section-title { font-weight: 650; }
.fusion-toolbar { display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
.dimension-card { height:100%; margin-bottom:10px; }
.dimension-card :deep(.el-checkbox-group) { display:flex; flex-direction:column; gap:4px; }
.dimension-options { display:flex; gap:8px; align-items:center; margin-top:10px; }
.dimension-options .el-select { width:135px; }
.fusion-logic-panel { display:flex; justify-content:space-between; gap:16px; flex-wrap:wrap; padding:12px; background:var(--el-fill-color-light); border-radius:6px; margin-top:8px; }
.fusion-logic-panel :deep(.el-checkbox-group) { display:flex; flex-wrap:wrap; gap:10px; }
.fusion-preview { width:100%; margin-top:10px; }
.label { font-size: 12px; color: var(--el-text-color-secondary); }
.value { font-size: 20px; font-weight: 700; }
.big { font-size: 22px; font-weight: 700; margin: 4px 0; }
.sub { font-size: 12px; color: var(--el-text-color-secondary); }
.hint { color: var(--el-text-color-secondary); font-size: 12px; }
h4 { margin: 12px 0 6px; }
</style>
