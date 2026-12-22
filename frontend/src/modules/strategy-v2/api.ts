import { apiGet, apiPost } from "@/api/http";
import type { StrategyNodeSummary } from "./types";

interface NodeDto {
  node_id: string;
  version: number;
  title: string;
  category: string;
  description: string;
  output_type: StrategyNodeSummary["outputType"];
  required_timeframes: string[];
  warmup_bars: number;
  parameter_schema: StrategyNodeSummary["parameterSchema"];
  input_units: Record<string, string>;
  output_unit: string;
  quality_requirements: string[];
  formula: string;
  tags: string[];
  status: "draft" | "published" | "deprecated";
  test_status: "not_run" | "passed" | "failed";
}
interface NodeListResponse { ok: boolean; nodes: NodeDto[] }

export async function fetchStrategyNodes(filters: {
  category?: string; q?: string; timeframe?: string; outputType?: string; status?: string;
} = {}): Promise<StrategyNodeSummary[]> {
  const params = new URLSearchParams();
  if (filters.category) params.set("category", filters.category);
  if (filters.q) params.set("q", filters.q);
  if (filters.timeframe) params.set("timeframe", filters.timeframe);
  if (filters.outputType) params.set("output_type", filters.outputType);
  if (filters.status) params.set("status", filters.status);
  const query = params.size ? `?${params.toString()}` : "";
  const response = await apiGet<NodeListResponse>(`/api/v2/strategy/nodes${query}`);
  if (!response.ok) throw new Error("策略节点目录加载失败");
  return response.nodes.map((node) => ({
    nodeId: node.node_id,
    version: node.version,
    title: node.title,
    category: node.category,
    description: node.description,
    outputType: node.output_type,
    requiredTimeframes: node.required_timeframes,
    warmupBars: node.warmup_bars,
    parameterSchema: node.parameter_schema,
    inputUnits: node.input_units,
    outputUnit: node.output_unit,
    qualityRequirements: node.quality_requirements,
    formula: node.formula,
    tags: node.tags,
    status: node.status,
    testStatus: node.test_status,
  }));
}

import type { StrategyExpression, StrategyKind } from "./types";

export interface StrategyElementSummary {
  element_id: string;
  name: string;
  description: string;
  status: "active" | "deprecated" | "archived";
  latest_version: number;
  updated_at: string;
}
export interface StrategyElementVersionRecord {
  element_id: string;
  version: number;
  parent_version: number | null;
  expression: StrategyExpression;
  metadata: Record<string, unknown>;
  dependencies: Record<string, unknown>;
  content_hash: string;
  created_at: string;
}
export async function fetchStrategyElements(q?: string): Promise<StrategyElementSummary[]> {
  const query = q ? `?q=${encodeURIComponent(q)}` : "";
  const response = await apiGet<{ok:boolean;elements:StrategyElementSummary[]}>(`/api/v2/strategy/elements${query}`);
  if (!response.ok) throw new Error("基础元素列表加载失败");
  return response.elements;
}
export async function createStrategyElement(input:{name:string;description?:string;expression:StrategyExpression}):Promise<{element:StrategyElementSummary;version:StrategyElementVersionRecord}> {
  const response = await apiPost<{ok:boolean;element:StrategyElementSummary;version:StrategyElementVersionRecord}>("/api/v2/strategy/elements",input);
  if (!response.ok) throw new Error("基础元素创建失败");
  return response;
}
export async function createStrategyElementVersion(elementId:string,input:{expression:StrategyExpression;metadata?:Record<string,unknown>}):Promise<StrategyElementVersionRecord> {
  const response = await apiPost<{ok:boolean;version:StrategyElementVersionRecord}>(`/api/v2/strategy/elements/${encodeURIComponent(elementId)}/versions`,input);
  if (!response.ok) throw new Error("基础元素版本发布失败");
  return response.version;
}
export async function fetchStrategyElementVersions(elementId:string):Promise<StrategyElementVersionRecord[]> {
  const response = await apiGet<{ok:boolean;versions:StrategyElementVersionRecord[]}>(`/api/v2/strategy/elements/${encodeURIComponent(elementId)}/versions`);
  if (!response.ok) throw new Error("基础元素版本历史加载失败");
  return response.versions;
}
export async function setStrategyElementLifecycle(elementId:string,status:"active"|"deprecated"|"archived",reason:string):Promise<void> {
  const response = await apiPost<{ok:boolean}>(`/api/v2/strategy/elements/${encodeURIComponent(elementId)}/lifecycle`,{status,reason});
  if (!response.ok) throw new Error("基础元素状态更新失败");
}

export interface StrategyAssetSummary {
  asset_id: string;
  name: string;
  strategy_type: StrategyKind;
  description: string;
  status: string;
  latest_version: number;
  created_at: string;
  updated_at: string;
}

export interface StrategyVersionRecord {
  asset_id: string;
  version: number;
  parent_version: number | null;
  expression: StrategyExpression;
  metadata: Record<string, unknown>;
  dependencies: Record<string, unknown>;
  content_hash: string;
  created_at: string;
}

export interface ExpressionValidation {
  valid: boolean;
  output_type: string | null;
  issues: Array<{ code: string; message: string; path: string }>;
  node_dependencies: Array<{ node_id: string; version: number }>;
  feature_dependencies: string[];
  required_timeframes: string[];
  warmup_bars: number;
}

export async function validateStrategyExpression(expression: StrategyExpression): Promise<ExpressionValidation> {
  const response = await apiPost<{ ok: boolean; validation: ExpressionValidation }>(
    "/api/v2/strategy/expressions/validate", { expression },
  );
  if (!response.ok) throw new Error("策略表达式校验失败");
  return response.validation;
}

export async function fetchStrategyAssets(strategyType?: StrategyKind): Promise<StrategyAssetSummary[]> {
  const query = strategyType ? `?strategy_type=${encodeURIComponent(strategyType)}` : "";
  const response = await apiGet<{ ok: boolean; assets: StrategyAssetSummary[] }>(
    `/api/v2/strategy/assets${query}`,
  );
  if (!response.ok) throw new Error("策略资产加载失败");
  return response.assets;
}

export async function createStrategyAsset(input: {
  name: string;
  strategy_type: StrategyKind;
  description?: string;
  expression: StrategyExpression;
  metadata?: Record<string, unknown>;
}): Promise<{ asset: StrategyAssetSummary; version: StrategyVersionRecord }> {
  const response = await apiPost<{
    ok: boolean; asset: StrategyAssetSummary; version: StrategyVersionRecord;
  }>("/api/v2/strategy/assets", input);
  if (!response.ok) throw new Error("策略资产创建失败");
  return response;
}

export async function createStrategyVersion(assetId: string, input: {
  expression: StrategyExpression;
  metadata?: Record<string, unknown>;
}): Promise<StrategyVersionRecord> {
  const response = await apiPost<{ ok: boolean; version: StrategyVersionRecord }>(
    `/api/v2/strategy/assets/${encodeURIComponent(assetId)}/versions`, input,
  );
  if (!response.ok) throw new Error("策略版本创建失败");
  return response.version;
}

export async function fetchStrategyVersions(assetId: string): Promise<StrategyVersionRecord[]> {
  const response = await apiGet<{ ok: boolean; versions: StrategyVersionRecord[] }>(
    `/api/v2/strategy/assets/${encodeURIComponent(assetId)}/versions`,
  );
  if (!response.ok) throw new Error("策略版本历史加载失败");
  return response.versions;
}

export interface StrategyFeatureSummary {
  key: string;
  valueType: "boolean" | "number" | "integer" | "string" | "array" | "object";
}

export async function fetchStrategyFeatures(): Promise<StrategyFeatureSummary[]> {
  // 后端特征目录按蛇形字段（value_type）返回原始 JSON，
  // 因此响应泛型先声明为原始结构，再映射为前端驼峰的 StrategyFeatureSummary。
  const response = await apiGet<{ ok: boolean; features: Array<{ key: string; value_type: string }> }>(
    "/api/v2/strategy/features",
  );
  if (!response.ok) throw new Error("策略特征目录加载失败");
  // 逐条转换字段命名，并把字符串值域收窄为联合类型（后端目录来源受控，可安全断言）。
  return response.features.map((feature) => ({ key: feature.key, valueType: feature.value_type as StrategyFeatureSummary["valueType"] }));
}

export interface V1MigrationBatchSummary {
  source_inventory_before: { strategy_source_count: number; historical_record_count: number };
  migration: Record<string, unknown>;
  reconciliation: {
    expected_strategy_sources: number;
    manifested_strategy_sources: number;
    history_expected: number;
    history_manifested: number;
    history_archive_verified: boolean;
    imported_blocked: number;
    deduplicated_alias: number;
    archived_only_blocked: number;
    excluded: number;
    unaccounted_strategy_statuses: unknown[];
    missing_strategy_sources: unknown[];
    strategy_source_digest_mismatches: unknown[];
    missing_history_records: number;
    historical_link_reconciliation: {
      linked_reference_count: number;
      native_linked_reference_count: number;
      archived_only_reference_count: number;
      unresolved_reference_count: number;
      unbound_record_count: number;
      all_explicit_references_linked: boolean;
      all_historical_relationships_resolved: boolean;
    };
    all_sources_accounted: boolean;
    all_historical_links_resolved: boolean;
  };
  execution_enabled: false;
  parity_status: "not_proven";
  acceptance: false;
  acceptance_reason: string;
}
export async function runV1MigrationBatch():Promise<V1MigrationBatchSummary>{
  const response=await apiPost<{ok:boolean;migration:V1MigrationBatchSummary}>("/api/v2/strategy/migrations/v1/run-batch",{});
  if(!response.ok)throw new Error("V1完整历史迁移批次执行失败");
  return response.migration;
}

export interface V1FusionMigrationSummary {
  source_count: number;
  migrated_count: number;
  excluded_count: number;
  execution_enabled: false;
  parity_status: "not_proven";
  acceptance: false;
}
export async function importV1FusionVersions():Promise<V1FusionMigrationSummary>{
  const response=await apiPost<{ok:boolean;migration:V1FusionMigrationSummary}>("/api/v2/strategy/migrations/v1-fusion/import-native",{});
  if(!response.ok)throw new Error("旧组合版本迁移失败");
  return response.migration;
}

export interface StrategySuiteRecord {
  suite_id: string;
  name?: string;
  version?: number;
  parent_version?: number | null;
  bindings?: Record<StrategyKind, { asset_id: string; version: number; content_hash: string }>;
  dependencies?: Record<string, unknown>;
  content_hash?: string;
  latest_version?: number;
  status?: string;
  lifecycle_status?: "active" | "archived";
  lifecycle_reason?: string;
}

export interface SuiteRiskReport {
  report_id: string;
  report_hash: string;
  status: "passed" | "blocked";
  blockers: string[];
  warnings: string[];
  checks: Array<{ code: string; passed: boolean; detail: string; severity: string }>;
}

export async function fetchStrategySuites(): Promise<StrategySuiteRecord[]> {
  const response = await apiGet<{ ok: boolean; suites: StrategySuiteRecord[] }>("/api/v2/strategy/suites");
  if (!response.ok) throw new Error("策略套装列表加载失败");
  return response.suites;
}

export async function createStrategySuite(input: {
  name: string;
  bindings: Record<StrategyKind, { asset_id: string; version: number; content_hash: string }>;
}): Promise<StrategySuiteRecord> {
  const response = await apiPost<{ ok: boolean; suite: StrategySuiteRecord }>("/api/v2/strategy/suites", input);
  if (!response.ok) throw new Error("策略套装创建失败");
  return response.suite;
}

export async function reviewStrategySuite(
  suiteId: string, version: number, backtestReportId?: string,
): Promise<SuiteRiskReport> {
  const response = await apiPost<{ ok: boolean; report: SuiteRiskReport }>(
    `/api/v2/strategy/suites/${encodeURIComponent(suiteId)}/versions/${version}/risk-review`,
    backtestReportId ? { backtest_report_id: backtestReportId } : {},
  );
  if (!response.ok) throw new Error("策略套装风险预审失败");
  return response.report;
}

export interface SuiteApprovalRecord {
  approval_id: string;
  suite_id: string;
  suite_version: number;
  report_id: string;
  report_hash: string;
  actor: string;
  status: "approved";
  created_at: string;
}

export interface SuiteSnapshotRecord {
  snapshot_id: string;
  snapshot_hash: string;
  suite_id: string;
  suite_version: number;
  suite_hash: string;
  approval_id: string;
  created_at: string;
}

export async function approveStrategySuite(
  suiteId: string, version: number, reportId: string, actor: string,
): Promise<SuiteApprovalRecord> {
  const response = await apiPost<{ ok: boolean; approval: SuiteApprovalRecord }>(
    `/api/v2/strategy/suites/${encodeURIComponent(suiteId)}/versions/${version}/approve`,
    { report_id: reportId, actor },
  );
  if (!response.ok) throw new Error("策略套装审批失败");
  return response.approval;
}

export async function createStrategySuiteSnapshot(
  suiteId: string, version: number, approvalId: string,
): Promise<SuiteSnapshotRecord> {
  const response = await apiPost<{ ok: boolean; snapshot: SuiteSnapshotRecord }>(
    `/api/v2/strategy/suites/${encodeURIComponent(suiteId)}/versions/${version}/snapshots`,
    { approval_id: approvalId },
  );
  if (!response.ok) throw new Error("策略套装快照创建失败");
  return response.snapshot;
}

export interface StrategyVersionChange {
  path: string;
  change: "added" | "removed" | "changed";
  before: unknown;
  after: unknown;
}

export interface StrategyVersionDiff {
  asset_id: string;
  from_version: number;
  to_version: number;
  from_hash: string;
  to_hash: string;
  changes: StrategyVersionChange[];
  metadata_changes: StrategyVersionChange[];
  dependencies: {
    added: Record<string, unknown[]>;
    removed: Record<string, unknown[]>;
  };
}

export interface StrategyDependencyGraph {
  asset_id: string;
  version: number;
  content_hash: string;
  nodes: Array<{ id: string; kind: string; label: string }>;
  edges: Array<{ from: string; to: string; relation: string }>;
}

export async function fetchStrategyVersionDiff(
  assetId: string, version: number, compareTo: number,
): Promise<StrategyVersionDiff> {
  return apiGet<StrategyVersionDiff>(
    `/api/v2/strategy/assets/${encodeURIComponent(assetId)}/versions/${version}/diff?compare_to=${compareTo}`,
  );
}

export async function fetchStrategyDependencyGraph(
  assetId: string, version: number,
): Promise<StrategyDependencyGraph> {
  return apiGet<StrategyDependencyGraph>(
    `/api/v2/strategy/assets/${encodeURIComponent(assetId)}/dependency-graph?version=${version}`,
  );
}

export interface BacktestDataPreflight {
  market_source?: "v2_replica" | "collector" | "unavailable";
  ready: boolean;
  database: string;
  code: string;
  timeframe: string;
  start: string;
  end: string;
  tables: Record<string, {
    exists: boolean;
    missing_columns: string[];
    rows_in_window: number;
    unique_stock_codes?: string[];
    missing_observations?: number;
  }>;
  blockers: Array<{ code: string; message: string }>;
  policy: {
    read_only: boolean;
    no_current_state_backfill: boolean;
    note: string;
  };
}

export async function fetchBacktestDataPreflight(input: {
  code: string;
  timeframe: string;
  start: string;
  end: string;
}): Promise<BacktestDataPreflight> {
  const params = new URLSearchParams({
    code: input.code,
    timeframe: input.timeframe,
    start: input.start,
    end: input.end,
  });
  const response = await apiGet<{ ok: boolean; preflight: BacktestDataPreflight }>(
    `/api/v2/strategy/backtests/data-preflight?${params.toString()}`,
  );
  if (!response.ok) throw new Error("V1 历史数据预检失败");
  return response.preflight;
}


export interface BacktestRunRecord {
  run_id: string;
  snapshot_id: string;
  suite_hash: string;
  status: "created" | "running" | "completed" | "blocked" | "failed";
  account_id?: string | null;
  report_id?: string | null;
  request?: Record<string, unknown>;
  result?: Record<string, unknown>;
  error_code?: string | null;
  error_message?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface BacktestRunStartResponse {
  status: "passed" | "blocked" | "failed";
  run: BacktestRunRecord;
  report?: {
    report_id: string;
    report_hash: string;
    status: string;
    sample_count: number;
    metrics: Record<string, number | boolean>;
    blockers: string[];
    decisions?: BacktestRunStartResponse["decisions"];
    fills?: Array<{
      fill_id: string; order_id: string; timestamp: string; symbol: string;
      side: "BUY" | "SELL"; quantity: number; price: number; fee: number;
    }>;
    equity_curve?: Array<{ timestamp: string; equity: number; drawdown_pct: number }>;
  };
  account?: {
    account_id: string;
    cash: number;
    frozen_cash: number;
    positions: Array<Record<string, unknown>>;
  };
  decisions?: Array<{
    symbol: string;
    bar_timestamp: string;
    signal: string;
    reason_code: string;
    order_id: string | null;
    fill_count: number;
    buy_sizing?: {
      status: string;
      max_quantity: number;
      quantity_caps?: Record<string, number>;
      risk_budget?: string;
      risk_per_bond?: string;
      signal_price?: string;
      stop_price?: string;
      reserve_price?: string;
    };
    execution?: {
      status: string;
      reason_code: string;
      rejection_codes: string[];
    } | null;
  }>;
  preflight?: BacktestDataPreflight;
  provenance?: Record<string, unknown>;
}

export async function startStrategyBacktest(input: {
  snapshot_id?: string;
  suite_id?: string;
  suite_version?: number;
  code: string;
  timeframe: string;
  start: string;
  end: string;
  account_name: string;
  starting_cash: number;
  window_type: "in_sample" | "out_of_sample";
  out_of_sample_start?: string;
  participation_rate?: number;
  slippage_bps?: number;
  fee_rate?: number;
}): Promise<BacktestRunStartResponse> {
  const response = await apiPost<{ ok: boolean } & BacktestRunStartResponse>(
    "/api/v2/strategy/backtests/runs", input,
  );
  if (!response.ok) throw new Error("服务端回测启动失败");
  return response;
}

export interface BacktestReportRecord {
  report_id: string;
  report_hash: string;
  run_id: string;
  snapshot_id: string;
  suite_hash: string;
  status: string;
  sample_count: number;
  metrics: Record<string, number | boolean>;
  blockers: string[];
  decisions: BacktestRunStartResponse["decisions"];
  fills: NonNullable<BacktestRunStartResponse["report"]>["fills"];
  equity_curve: NonNullable<BacktestRunStartResponse["report"]>["equity_curve"];
  data_provenance: Record<string, unknown>;
}

export interface StrategyNativeReviewRecord {
  report_id: string;
  run_id: string;
  snapshot_id: string;
  strategy_version_refs: Record<string, Record<string, unknown>>;
  metric_definitions: Array<Record<string, unknown>>;
  findings: Array<Record<string, any>>;
  generated_at: string;
  source: "automatic" | "manual" | "legacy_import";
  metadata_json: string;
  report_hash: string;
  created_at: string;
}

export async function createStrategyBacktestReview(runId: string): Promise<StrategyNativeReviewRecord> {
  const response = await apiPost<{ ok: boolean; review: StrategyNativeReviewRecord }>(
    `/api/v2/strategy/backtests/runs/${encodeURIComponent(runId)}/review`, {},
  );
  if (!response.ok) throw new Error("V2 原生复盘生成失败");
  return response.review;
}

export async function fetchStrategyBacktestReview(runId: string): Promise<StrategyNativeReviewRecord> {
  const response = await apiGet<{ ok: boolean; review: StrategyNativeReviewRecord }>(
    `/api/v2/strategy/backtests/runs/${encodeURIComponent(runId)}/review`,
  );
  if (!response.ok) throw new Error("V2 原生复盘读取失败");
  return response.review;
}

export async function fetchStrategyBacktestRun(runId: string): Promise<BacktestRunRecord> {
  const response = await apiGet<{ ok: boolean; run: BacktestRunRecord }>(
    `/api/v2/strategy/backtests/runs/${encodeURIComponent(runId)}`,
  );
  if (!response.ok) throw new Error("回测运行实例读取失败");
  return response.run;
}

export async function fetchStrategyBacktestReport(reportId: string): Promise<BacktestReportRecord> {
  const response = await apiGet<{ ok: boolean; report: BacktestReportRecord }>(
    `/api/v2/strategy/backtests/reports/${encodeURIComponent(reportId)}`,
  );
  if (!response.ok) throw new Error("回测报告读取失败");
  return response.report;
}

export async function fetchStrategyBacktestRunEvents(runId: string): Promise<Array<Record<string, unknown>>> {
  const response = await apiGet<{ ok: boolean; events: Array<Record<string, unknown>> }>(
    `/api/v2/strategy/backtests/runs/${encodeURIComponent(runId)}/events`,
  );
  if (!response.ok) throw new Error("回测事件读取失败");
  return response.events;
}

export async function fetchStrategyBacktestRuns(snapshotId: string): Promise<BacktestRunRecord[]> {
  const response = await apiGet<{ ok: boolean; runs: BacktestRunRecord[] }>(
    `/api/v2/strategy/backtests/runs?snapshot_id=${encodeURIComponent(snapshotId)}`,
  );
  if (!response.ok) throw new Error("回测运行历史加载失败");
  return response.runs;
}


export interface BacktestJobRecord {
  job_id: string;
  run_id: string;
  idempotency_key: string;
  status: "queued" | "running" | "succeeded" | "failed" | "blocked";
  lease_owner?: string | null;
  lease_expires_at?: string | null;
  attempt_count: number;
  max_attempts: number;
  payload?: Record<string, unknown>;
  result?: Record<string, unknown>;
  error_code?: string | null;
  error_message?: string | null;
  created_at: string;
  updated_at: string;
  started_at?: string | null;
  finished_at?: string | null;
}

export async function enqueueStrategyBacktest(input: {
  code: string;
  timeframe: string;
  start: string;
  end: string;
  account_name: string;
  starting_cash: number;
  window_type: "in_sample" | "out_of_sample";
  out_of_sample_start?: string;
  participation_rate?: number;
  slippage_bps?: number;
  fee_rate?: number;
  index_code?: string;
  idempotency_key: string;
} & (
  | { snapshot_id: string; suite_id?: never; suite_version?: never }
  | { snapshot_id?: never; suite_id: string; suite_version: number }
)): Promise<BacktestJobRecord> {
  const response = await apiPost<{
    ok: boolean; job: BacktestJobRecord; job_id: string; run_id: string; status: string;
  }>("/api/v2/strategy/backtests/jobs", input);
  if (!response.ok) throw new Error("回测任务提交失败");
  return response.job;
}

export async function fetchStrategyBacktestJob(jobId: string): Promise<BacktestJobRecord> {
  const response = await apiGet<{ ok: boolean; job: BacktestJobRecord }>(
    `/api/v2/strategy/backtests/jobs/${encodeURIComponent(jobId)}`,
  );
  if (!response.ok) throw new Error("回测任务状态读取失败");
  return response.job;
}

export async function fetchStrategyBacktestJobEvents(jobId: string): Promise<Array<Record<string, unknown>>> {
  const response = await apiGet<{ ok: boolean; events: Array<Record<string, unknown>> }>(
    `/api/v2/strategy/backtests/jobs/${encodeURIComponent(jobId)}/events`,
  );
  if (!response.ok) throw new Error("回测任务事件读取失败");
  return response.events;
}


export async function createStrategySuiteVersion(suiteId: string, input: {
  bindings: Record<StrategyKind, { asset_id: string; version: number; content_hash: string }>;
}): Promise<StrategySuiteRecord> {
  const response = await apiPost<{ ok: boolean; suite: StrategySuiteRecord }>(
    `/api/v2/strategy/suites/${encodeURIComponent(suiteId)}/versions`, input,
  );
  if (!response.ok) throw new Error("策略套餐版本创建失败");
  return response.suite;
}


export async function setStrategyAssetLifecycle(assetId: string, status: "active" | "deprecated" | "archived", reason: string): Promise<StrategyAssetSummary> {
  const response = await apiPost<{ ok: boolean; asset: StrategyAssetSummary }>(`/api/v2/strategy/assets/${encodeURIComponent(assetId)}/lifecycle`, { status, reason });
  if (!response.ok) throw new Error("策略资产状态更新失败");
  return response.asset;
}

export async function setStrategySuiteLifecycle(suiteId: string, status: "active" | "archived", reason: string): Promise<StrategySuiteRecord> {
  const response = await apiPost<{ ok: boolean; suite: StrategySuiteRecord }>(`/api/v2/strategy/suites/${encodeURIComponent(suiteId)}/lifecycle`, { status, reason });
  if (!response.ok) throw new Error("策略套餐状态更新失败");
  return response.suite;
}

export async function setStrategyNodeLifecycle(nodeId: string, version: number, status: "published" | "deprecated", reason: string): Promise<StrategyNodeSummary> {
  const response = await apiPost<{ ok: boolean; node: StrategyNodeSummary }>(`/api/v2/strategy/nodes/${encodeURIComponent(nodeId)}/versions/${version}/lifecycle`, { status, reason });
  if (!response.ok) throw new Error("基础元素状态更新失败");
  return response.node;
}


export interface StrategyDataFilePlanItem {
  strategy_id: string;
  action: "create_asset" | "append_version" | "already_present";
  asset_id?: string;
  current_version?: number;
}
export interface StrategyDataFileScanItem {
  file_name: string;
  file_sha256: string | null;
  namespace: string | null;
  strategy_count: number;
  plan: StrategyDataFilePlanItem[];
  counts: { create_asset: number; append_version: number; already_present: number };
  status: "ready" | "invalid" | "conflict" | "database_error" | "database_unavailable";
  error: string | null;
}
export interface StrategyDataFileScan {
  ok: boolean;
  directory: string;
  database_available: boolean;
  files: StrategyDataFileScanItem[];
  summary: { file_count: number; ready_count: number; invalid_count: number; database_unavailable_count: number; conflict_count: number; database_error_count: number };
}
export async function scanStrategyDataFiles(): Promise<StrategyDataFileScan> {
  const response = await apiGet<StrategyDataFileScan>("/api/v2/strategy/data-files/scan");
  if (!response.ok) throw new Error("策略文件扫描失败");
  return response;
}
export async function importStrategyDataFile(fileName: string): Promise<Record<string, unknown>> {
  const response = await apiPost<{ ok: boolean; report: Record<string, unknown> }>(
    "/api/v2/strategy/data-files/import", { file_name: fileName, confirm: true },
  );
  if (!response.ok) throw new Error("策略文件导入失败");
  return response.report;
}
