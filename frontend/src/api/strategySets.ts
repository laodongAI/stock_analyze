/** 策略集实时监控 API（类型化契约；只读写 rs_* 模拟账本，不涉及真实交易）。 */
import { apiGet, apiPost } from "@/api/http";

export type Source = "paper" | "replay";
export type VerdictTag = "buy" | "sell" | "warning" | "info";

export interface NodeClock {
  now: string; market_open: boolean;
  phase: "PRE" | "AT" | "POST" | "off" | "closed" | string;
  node: string | null; minutes_to_node?: number; in_window: boolean;
  next_node: string; next_node_at: string; seconds_to_next_node: number;
}
export interface MarketGate {
  as_of: string | null; regime15: "red" | "green" | "zero" | "unknown" | string;
  hist15: number | null; hist15_prev: number | null; volume_ratio: number | null;
  hist5: number | null; day_ret: number | null; available: boolean;
  index_code: string; index_name: string;
}
export interface EngineSession {
  strategy_id: string; version: number; name: string; pool: string[];
  pool_selected_at: string | null; pool_candidates: number | null;
  positions: number; pending: number; cash: number; equity: number;
  trades: number; fills: number; last_slot: string | null;
}
export interface EngineStatus {
  running: boolean; paper_only: boolean; interval_seconds: number; decision_delay_seconds: number;
  last_tick_at: string | null; last_error: string | null; last_result: Record<string, unknown> | null;
  market_open: boolean; sessions: EngineSession[];
}
export interface TradeMetrics {
  trades: number; wins: number; pnl: number; fees: number; win_rate: number;
  avg_ret: number; best_ret: number; worst_ret: number;
}
export interface BacktestMetrics {
  total_return?: number; annualized_return?: number; max_drawdown?: number; sharpe?: number;
  trades?: number; win_rate?: number; profit_factor?: number | null; avg_trade_return?: number | null;
  expectancy?: number | null; final_equity?: number; gross_profit?: number; gross_loss?: number;
}
export interface SetVersion {
  version: number; origin: string; created_at: string; parent_version: number | null; reason: string;
  is_active: boolean; paper_enabled: boolean;
}
export interface StrategySetSummary {
  strategy_id: string; name: string; description: string; regularities: string;
  latest_version: number | null; active_version: number | null; paper_versions: number[];
  versions: SetVersion[];
  paper: { today: TradeMetrics; total: TradeMetrics; days: number };
  backtest: null | { metrics: BacktestMetrics | null; window: Record<string, unknown> | null;
                     fills: number | null; fees: number | null; events: Record<string, number> | null };
  live: EngineSession | null;
}
export interface Overview {
  ok: boolean; paper_only: boolean; as_of: string;
  node_clock: NodeClock; market_gate: MarketGate; engine: EngineStatus; sets: StrategySetSummary[];
}
export interface ConditionItem { key: string; label: string; ok: boolean; value: string }
export interface ConditionGroup { group: string; items: ConditionItem[] }
export interface BoardRow {
  code: string; name: string; close: number; phase: string; node: string;
  kdj: { k: number | null; d: number | null; j: number | null; forming: boolean };
  volume_ratio: number | null;
  position: null | { quantity: number; avg_price: number | null; stage_index: number; unrealized_pct: number | null };
  pending: null | { side: string; stage: string; remaining: number };
  verdict: string; tag: VerdictTag; checklist: ConditionGroup[];
}
export interface Board { strategy_id: string; version: number; slot: string; rows: BoardRow[] }
export interface BoardResponse { ok: boolean; paper_only: boolean; updated_at: string; boards: Board[] }

export interface Stage { stage: string; at: string; price: number; quantity: number; reason?: string }
export interface TradeRow {
  trade_id: string; source: Source; strategy_id: string; version: number; code: string;
  entry_at: string; exit_at: string; entry_price: number; exit_price: number; quantity: number;
  pnl: number; ret: number; entry_fee: number; exit_fee: number; bars_held: number;
  peak_close: number | null; max_gain: number | null; exit_reason: string; entry_reason: string;
  stages: Stage[]; day: string;
}
export interface FillRow {
  fill_id: string; source: Source; strategy_id: string; version: number; trade_id: string; code: string;
  side: "BUY" | "SELL" | string; stage: string; signal_at: string; bar_at: string; bar_end: string;
  price: number; reference_price: number; quantity: number; fee: number; reason: string; day: string;
  detail: Record<string, unknown>;
}
export interface EventRow {
  event_id: string; day: string; source: Source; strategy_id: string; version: number; code: string | null;
  event_type: string; side: string | null; stage: string | null; occurred_at: string;
  price: number | null; quantity: number | null; reason: string; detail: Record<string, unknown>;
}
export interface PositionRow {
  position_id: string; strategy_id: string; version: number; code: string; trade_id: string;
  quantity: number; amount: number; entry_fee: number; first_fill_at: string | null; signal_at: string | null;
  stage_index: number; peak_close: number | null; bars_held: number; rounds: number;
  entry_reasons: Stage[]; status: string; opened_day: string; updated_at: string;
  avg_price: number | null; pending: Record<string, unknown> | null;
}
export interface LedgerParams { source?: Source | ""; strategy_id?: string; version?: number; day?: string; limit?: number }

export interface ChangeRow { param: string; label: string; from: unknown; to: unknown; from_text: string; to_text: string }
export interface CompareRow {
  strategy_id: string; version: number; name: string; origin: string; created_at: string;
  is_active: boolean; paper_enabled: boolean; change_summary: ChangeRow[];
  backtest: null | { run_id: string; created_at: string; metrics: BacktestMetrics | null; window: string | null;
                     trades: number | null; fees: number | null; fills: number | null };
  paper: TradeMetrics & { days: number; first_day: string | null; last_day: string | null };
}
export interface VersionRecord {
  strategy_id: string; version: number; name: string; description: string; parent_version: number | null;
  origin: string; actor: string; reason: string; rules_digest: string; created_at: string;
  definition: Record<string, unknown>; change_summary: ChangeRow[]; attribution: Record<string, unknown>;
}
export interface BacktestStatus {
  ok: boolean; running: boolean; started_at: string | null; finished_at: string | null; phase: string;
  done: number; total: number; label: string; run_id: string | null; error: string | null; latest_run_id: string | null;
}
export interface BacktestResult {
  ok: boolean; run_id: string; created_at: string; bar_minutes: number; window_start: string | null;
  window_end: string | null; days: number; universe: number; note: string;
  results: {
    sets: Array<{ strategy_id: string; version: number; name: string; source: string; rules_digest: string;
                  metrics: BacktestMetrics; trades: TradeRow[]; fills: number; fees: number;
                  events: Record<string, number>; daily: Array<{ day: string; realized: number; equity?: number }>;
                  equity: Array<{ dt: string; equity: number }>; window: Record<string, unknown>;
                  open_positions: number }>;
    window: { start: string; end: string; days: number; universe: number; bar_minutes: number };
    coverage: Array<{ code: string; name: string; days: number; first: string; last: string }>;
    dataset: Record<string, unknown>;
    definitions: Record<string, { name: string; version: number; rules_digest: string;
                                 rules: Record<string, unknown>; regularities: string }>;
    trigger: string; run_id: string; created_at: string;
  };
}

function buildQuery(params: Record<string, unknown>): string {
  const parts = Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "");
  return parts.length ? "?" + parts.map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`).join("&") : "";
}

export async function fetchSetsOverview(): Promise<Overview> {
  const result = await apiGet<Overview>("/api/strategy/sets/overview");
  if (!result || !Array.isArray(result.sets) || !result.node_clock || !result.engine) {
    throw new Error("策略集总览响应格式不符合契约");
  }
  return result;
}
export async function fetchSetsBoard(): Promise<BoardResponse> {
  const result = await apiGet<BoardResponse>("/api/strategy/sets/board");
  if (!result || !Array.isArray(result.boards)) throw new Error("策略集决策看板响应格式不符合契约");
  return result;
}
export async function fetchSetsPositions(): Promise<{ ok: boolean; positions: PositionRow[]; sessions: EngineSession[] }> {
  return apiGet("/api/strategy/sets/positions");
}
export async function fetchSetsTrades(params: LedgerParams = {}): Promise<{ ok: boolean; source: string | null; trades: TradeRow[]; summary: TradeMetrics | null }> {
  return apiGet("/api/strategy/sets/trades" + buildQuery({ ...params }));
}
export async function fetchSetsFills(params: LedgerParams = {}): Promise<{ ok: boolean; fills: FillRow[] }> {
  return apiGet("/api/strategy/sets/fills" + buildQuery({ ...params }));
}
export async function fetchSetsEvents(params: LedgerParams & { event_type?: string } = {}): Promise<{ ok: boolean; events: EventRow[] }> {
  return apiGet("/api/strategy/sets/events" + buildQuery({ ...params }));
}
export async function startSetsEngine(): Promise<{ ok: boolean; started: boolean; engine: EngineStatus }> {
  return apiPost("/api/strategy/sets/engine/start", {});
}
export async function stopSetsEngine(): Promise<{ ok: boolean; stopped: boolean; engine: EngineStatus }> {
  return apiPost("/api/strategy/sets/engine/stop", {});
}
export async function runSetsBacktest(body: { strategy_ids?: string[]; versions?: Record<string, number>; window_days?: number; max_codes?: number; trigger?: string }): Promise<BacktestStatus> {
  return apiPost("/api/strategy/sets/backtest/run", body);
}
export interface ReplayKlineResponse { ok:boolean; code:string; day:string; times:string[]; ohlc:number[][]; volume:number[];
 indicators:{ma5:(number|null)[];ma10:(number|null)[];ma20:(number|null)[];dif:(number|null)[];dea:(number|null)[];hist:(number|null)[];kdj_k:(number|null)[];kdj_d:(number|null)[];kdj_j:(number|null)[];rsi:(number|null)[]};
 trades:Array<{entry_time:string;exit_time:string;entry_price:number;exit_price:number;ret:number}>; }
export async function fetchBacktestReplayKline(params:{code:string;start_day:string;end_day:string;entry_time:string;exit_time:string;entry_price:number;exit_price:number;period:string}):Promise<ReplayKlineResponse>{
 const result=await apiGet<ReplayKlineResponse>("/api/backtest/replay-kline"+buildQuery(params));
 if(!result||!Array.isArray(result.times)||!Array.isArray(result.ohlc)) throw new Error("回测K线响应格式不符合契约");
 return result;
}
export async function fetchSetsBacktestStatus(): Promise<BacktestStatus> {
  return apiGet("/api/strategy/sets/backtest/status");
}
export async function fetchSetsBacktestResult(runId?: string | null): Promise<BacktestResult> {
  return apiGet("/api/strategy/sets/backtest/result" + buildQuery({ run_id: runId || undefined }));
}
export async function fetchSetsCompare(): Promise<{ ok: boolean; rows: CompareRow[] }> {
  const result = await apiGet<{ ok: boolean; rows: CompareRow[] }>("/api/strategy/sets/compare");
  if (!result || !Array.isArray(result.rows)) throw new Error("策略集对比响应格式不符合契约");
  return result;
}
export async function fetchSetsVersions(strategyId?: string): Promise<{ ok: boolean; versions: VersionRecord[]; run_configs: Array<{ strategy_id: string; version: number; paper_enabled: boolean; is_active: boolean }> }> {
  return apiGet("/api/strategy/sets/versions" + buildQuery({ strategy_id: strategyId }));
}
export async function activateSetsVersion(strategyId: string, version: number): Promise<{ ok: boolean }> {
  return apiPost(`/api/strategy/sets/versions/${encodeURIComponent(strategyId)}/${version}/activate`, {});
}
export async function setSetsPaperEnabled(strategyId: string, version: number, enabled: boolean): Promise<{ ok: boolean }> {
  return apiPost(`/api/strategy/sets/versions/${encodeURIComponent(strategyId)}/${version}/paper`, { enabled });
}

// ---------------- 复盘归因 / 版本迭代 / 复盘K线 ----------------
export interface ReviewExitRow { kind: string; label: string; trades: number; wins: number; pnl: number; win_rate: number; avg_ret: number }
export interface ReviewLossCause { cause: string; label: string; trades: number; primary: number; pnl: number; avg_ret: number }
export interface ReviewLossItem {
  trade_id: string; code: string; name: string; day: string; entry_at: string; exit_at: string; ret: number; pnl: number;
  exit_kind: string; exit_label: string; max_gain: number | null; causes: string[]; cause_labels: string[]; notes: string[];
  stages: { stage: string; at: string; price: number }[];
}
export interface ReviewMissedBuyItem {
  code: string; name: string; day: string; at: string; price: number; phase: string; node: string;
  status: "blocked" | "uncovered" | "pool"; status_key: string; reason: string; missed: string[];
  category?: string; gain: number;
}
export interface ReviewCondition {
  key: string; label: string; count: number; only_missing?: number; phase_dist?: Record<string, number>;
  samples?: Record<string, unknown>; [key: string]: unknown;
}
export interface ReviewMissedSellItem {
  trade_id: string; code: string; name: string; day: string; entry_at: string; exit_at: string; peak_at: string;
  peak_price: number; exit_price: number; max_gain: number; ret: number; gap: number; notional: number;
  tp_price: number | null; tp_ret: number | null; zone_at?: string; zone_bars: number;
  blocking: string[]; blocking_labels?: string[]; blocking_values?: Record<string, Record<string, unknown>>;
  unmet: string[]; note: string;
}
export interface ReviewMark { code: string; day: string; at: string; price: number; kind: string; text: string }
export interface Review {
  day: string; strategy_id: string; name: string; version: number; rules_digest: string; source: string;
  window: { start: string | null; end: string | null; days: number | null };
  summary: { trades: number; wins: number; pnl: number; losses: number; fees: number; exits: ReviewExitRow[] };
  losses: { trades: number; pnl: number; causes: ReviewLossCause[]; items: ReviewLossItem[] };
  missed_buys: {
    swing_pct: number; horizon_bars: number; episodes: number; captured: number; in_pool: number; avg_gain: number;
    blocked: { count: number; by_category: { category: string; label: string; count: number }[] };
    uncovered: { count: number; by_condition: ReviewCondition[] };
    pool: { count: number; avg_gain: number; items: ReviewMissedBuyItem[] };
    items: ReviewMissedBuyItem[];
  };
  missed_sells: {
    count: number; avg_gap: number; gain_left: number; too_fast: number; late_fill: number;
    avg_tp_ret: number; tp_gain: number; by_condition: ReviewCondition[]; items: ReviewMissedSellItem[];
  };
  marks: ReviewMark[];
  params: Record<string, number>; notes: string[];
}
export interface ReviewAvailable { day: string; strategy_id: string; version: number; generated_at: string }
export interface ReviewResponse { ok: boolean; paper_only: boolean; review: Review | null; available: ReviewAvailable[] }

export interface WindowStats {
  days: number; trades: number; wins: number; pnl: number; fees: number; win_rate: number; avg_ret: number; max_drawdown: number;
}
export interface GuardRow { key: string; label: string; ok: boolean; detail: string }
export interface IterationCandidate {
  index: number; changes: ChangeRow[]; evidence: string; target: string; rules_digest: string;
  checks: GuardRow[]; passed: boolean; train?: WindowStats; test?: WindowStats; stress_test?: WindowStats;
  trades?: number; metrics?: BacktestMetrics;
}
export interface IterationRecord {
  iteration_id: string; day: string; strategy_id: string; from_version: number; to_version: number | null;
  attribution: Record<string, unknown>; candidates: IterationCandidate[]; guards: Record<string, unknown>;
  decision: string; note: string;
}
export interface EvolutionStatus {
  running: boolean; started_at: string | null; finished_at: string | null; phase: string; done: number; total: number;
  label: string; error: string | null; trigger: string | null; iterate: boolean | null;
  results: IterationRecord[]; promotions: IterationRecord[]; thread_alive: boolean; run_at: string;
  guards: Record<string, unknown>; promotion: Record<string, unknown>;
}
export interface KLineTrade {
  trade_id: string | null; strategy_id: string | null; version: number | null; entry_time: string; exit_time: string;
  entry_price: number | null; exit_price: number | null; ret: number | null; pnl: number | null;
  exit_reason: string | null; stages: { stage?: string; at?: string; price?: number }[];
}
export interface KLineResponse {
  ok: boolean; paper_only: boolean; code: string; name: string; day: string; times: string[]; ohlc: number[][];
  volume: number[];
  indicators: { ma5: (number | null)[]; ma10: (number | null)[]; ma20: (number | null)[]; dif: (number | null)[];
                dea: (number | null)[]; hist: (number | null)[]; kdj_k: (number | null)[]; kdj_d: (number | null)[];
                kdj_j: (number | null)[]; rsi: (number | null)[] };
  trades: KLineTrade[]; marks: ReviewMark[]; in_pool: boolean | null;
  kdj15: { k: (number | null)[]; d: (number | null)[]; j: (number | null)[] };
}

export async function fetchSetsReview(params: { strategy_id?: string; version?: number; day?: string } = {}): Promise<ReviewResponse> {
  const result = await apiGet<ReviewResponse>("/api/strategy/sets/review" + buildQuery({ ...params }));
  if (!result || !("review" in result) || !Array.isArray(result.available)) throw new Error("策略集复盘响应格式不符合契约");
  return result;
}
export async function runSetsReview(body: { strategy_ids?: string[] } = {}): Promise<EvolutionStatus> {
  return apiPost("/api/strategy/sets/review/run", body);
}
export async function fetchSetsIterations(strategyId?: string): Promise<{ ok: boolean; iterations: IterationRecord[]; status: EvolutionStatus }> {
  const result = await apiGet<{ ok: boolean; iterations: IterationRecord[]; status: EvolutionStatus }>(
    "/api/strategy/sets/iterations" + buildQuery({ strategy_id: strategyId }));
  if (!result || !Array.isArray(result.iterations) || !result.status) throw new Error("迭代记录响应格式不符合契约");
  return result;
}
export async function runSetsIteration(body: { strategy_ids?: string[] } = {}): Promise<EvolutionStatus> {
  return apiPost("/api/strategy/sets/iterations/run", body);
}
export async function fetchSetsKline(params: { code: string; day: string; strategy_id?: string; version?: number; source?: Source }): Promise<KLineResponse> {
  const result = await apiGet<KLineResponse>("/api/strategy/sets/kline" + buildQuery({ ...params }));
  if (!result || !Array.isArray(result.times) || !Array.isArray(result.ohlc)) throw new Error("复盘K线响应格式不符合契约");
  return result;
}
