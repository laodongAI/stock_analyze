<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import {
  approveStrategySuite, createStrategyAsset, createStrategySuite, createStrategySuiteSnapshot, fetchBacktestDataPreflight,
  enqueueStrategyBacktest, fetchStrategyBacktestJob, fetchStrategyBacktestJobEvents,
  fetchStrategyBacktestRun, fetchStrategyBacktestReport, fetchStrategyBacktestRunEvents,
  createStrategyBacktestReview, fetchStrategyBacktestReview,
  createStrategyVersion, fetchStrategyAssets, fetchStrategyDependencyGraph, fetchStrategyVersionDiff,
  fetchStrategyFeatures, fetchStrategyNodes, fetchStrategySuites, fetchStrategyVersions,
  reviewStrategySuite, validateStrategyExpression,
  type StrategyNativeReviewRecord,
} from "@/modules/strategy-v2/api";
import type { StrategyExpression, StrategyNodeSummary } from "@/modules/strategy-v2/types";
import ExpressionBuilder from "@/modules/strategy-v2/components/ExpressionBuilder.vue";
import { OPERATOR_CATALOG } from "@/modules/strategy-v2/operatorCatalog";
import type { StrategyKind } from "@/modules/strategy-v2/types";
import type { BacktestDataPreflight, BacktestJobRecord, BacktestRunStartResponse, StrategyAssetSummary, StrategyDependencyGraph, StrategyFeatureSummary, StrategySuiteRecord, StrategyVersionDiff, StrategyVersionRecord, SuiteApprovalRecord, SuiteRiskReport, SuiteSnapshotRecord } from "@/modules/strategy-v2/api";

type WorkspaceTab = "nodes" | "strategies" | "suites" | "runs" | "reviews";
const activeTab = ref<WorkspaceTab>("nodes");
const activeKind = ref<StrategyKind>("buy");
const nodes = ref<StrategyNodeSummary[]>([]);
const features = ref<StrategyFeatureSummary[]>([]);
const nodesLoading = ref(false);
const nodeSearch = ref("");
const nodeCategory = ref("");
const nodesError = ref("");
const builtExpression = ref<StrategyExpression | null>(null);
const assetName = ref("");
const assetDescription = ref("");
const assetSaving = ref(false);
const assetsLoading = ref(false);
const assets = ref<StrategyAssetSummary[]>([]);
const selectedAssetId = ref("");
const versions = ref<StrategyVersionRecord[]>([]);
const diffVersion = ref<number | null>(null);
const diffCompareTo = ref<number | null>(null);
const versionDiff = ref<StrategyVersionDiff | null>(null);
const dependencyGraph = ref<StrategyDependencyGraph | null>(null);
const versionInspecting = ref(false);
const validationIssues = ref<Array<{ code: string; message: string; path: string }>>([]);
const validationSummary = ref("");
const selectionTargetCount = ref(10);
const riskPolicy = ref({ max_trade_loss_pct: 2, stop_loss_pct: 1.5, max_single_bond_position_pct: 20, max_total_position_pct: 70, max_portfolio_drawdown_pct: 8 });
const suiteName = ref("");
const suiteSaving = ref(false);
const suiteLoading = ref(false);
const suiteAssets = ref<Record<StrategyKind, StrategyAssetSummary[]>>({
  selection: [], buy: [], sell: [], risk: [],
});
const suiteVersionOptions = ref<Record<StrategyKind, StrategyVersionRecord[]>>({
  selection: [], buy: [], sell: [], risk: [],
});
const suiteSelection = ref<Record<StrategyKind, { assetId: string; version: number }>>({
  selection: { assetId: "", version: 0 }, buy: { assetId: "", version: 0 },
  sell: { assetId: "", version: 0 }, risk: { assetId: "", version: 0 },
});
const suites = ref<StrategySuiteRecord[]>([]);
const selectedSuiteId = ref("");
const suiteRiskReport = ref<SuiteRiskReport | null>(null);
const suiteReviewing = ref(false);
const suiteApprover = ref("");
const suiteApproval = ref<SuiteApprovalRecord | null>(null);
const suiteSnapshot = ref<SuiteSnapshotRecord | null>(null);
const suiteApproving = ref(false);
const suiteSnapshotSaving = ref(false);
const preflightCode = ref("");
const preflightTimeframe = ref("5m");
const preflightStart = ref("");
const preflightEnd = ref("");
const preflightLoading = ref(false);
const preflightResult = ref<BacktestDataPreflight | null>(null);
const backtestAccountName = ref("strategy-v2-backtest");
const backtestStartingCash = ref(100000);
const backtestWindowType = ref<"in_sample" | "out_of_sample">("in_sample");
const backtestLoading = ref(false);
const backtestRunResult = ref<BacktestRunStartResponse | null>(null);
const backtestJob = ref<BacktestJobRecord | null>(null);
const backtestLookupRunId = ref("");
const backtestLookupLoading = ref(false);
const backtestRunEvents = ref<Array<Record<string, unknown>>>([]);
const reviewRunId = ref("");
const nativeReview = ref<StrategyNativeReviewRecord | null>(null);
const nativeReviewLoading = ref(false);
const nativeReviewGenerating = ref(false);
const nativeReviewError = ref("");
const nativeReviewMetadata = computed<Record<string, any>>(() => {
  const raw = nativeReview.value?.metadata_json;
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
});
const nativeReviewTrades = computed(() => Array.isArray(nativeReviewMetadata.value.closed_trade_lots)
  ? nativeReviewMetadata.value.closed_trade_lots : []);
const nativeReviewOpenLots = computed(() => Array.isArray(nativeReviewMetadata.value.open_lots)
  ? nativeReviewMetadata.value.open_lots : []);


const tabs: Array<{ key: WorkspaceTab; label: string; description: string }> = [
  { key: "nodes", label: "节点库", description: "管理可复用、可版本化的策略逻辑节点。" },
  { key: "strategies", label: "策略构建", description: "使用节点和逻辑表达式组装选债、买入、卖出及风控策略。" },
  { key: "suites", label: "策略套装", description: "将四类策略的精确版本绑定为不可变套装。" },
  { key: "runs", label: "回测与模拟", description: "使用同一策略运行时执行历史回测和实时模拟。" },
  { key: "reviews", label: "策略复盘", description: "自动复盘、人工复盘、问题归因和版本回归。" },
];

const kinds: Array<{ value: StrategyKind; label: string }> = [
  { value: "selection", label: "选债策略" },
  { value: "buy", label: "买入策略" },
  { value: "sell", label: "卖出策略" },
  { value: "risk", label: "风控策略" },
];

const operators = computed(() => OPERATOR_CATALOG);
const activeDescription = computed(() => tabs.find((tab) => tab.key === activeTab.value)?.description ?? "");

async function loadNativeReview(): Promise<void> {
  const runId = reviewRunId.value.trim();
  if (!runId) {
    ElMessage.warning("请输入回测运行 ID");
    return;
  }
  nativeReviewLoading.value = true;
  nativeReviewError.value = "";
  nativeReview.value = null;
  try {
    nativeReview.value = await fetchStrategyBacktestReview(runId);
  } catch (error) {
    nativeReviewError.value = error instanceof Error ? error.message : String(error);
  } finally {
    nativeReviewLoading.value = false;
  }
}

async function generateNativeReview(): Promise<void> {
  const runId = reviewRunId.value.trim();
  if (!runId) {
    ElMessage.warning("请输入回测运行 ID");
    return;
  }
  nativeReviewGenerating.value = true;
  nativeReviewError.value = "";
  try {
    nativeReview.value = await createStrategyBacktestReview(runId);
    ElMessage.success("V2 原生复盘报告已生成并持久化");
  } catch (error) {
    nativeReviewError.value = error instanceof Error ? error.message : String(error);
  } finally {
    nativeReviewGenerating.value = false;
  }
}

function openNativeReviewForCurrentRun(): void {
  const runId = backtestRunResult.value?.run?.run_id || backtestLookupRunId.value.trim();
  if (!runId) return;
  reviewRunId.value = runId;
  nativeReview.value = null;
  nativeReviewError.value = "";
  activeTab.value = "reviews";
  void loadNativeReview();
}

function reviewPercent(value: unknown): string {
  const number = Number(value);
  return Number.isFinite(number) ? `${(number * 100).toFixed(2)}%` : "—";
}

async function loadSuites(): Promise<void> {
  suiteLoading.value = true;
  try {
    suites.value = await fetchStrategySuites();
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "策略套装列表加载失败");
  } finally {
    suiteLoading.value = false;
  }
}

async function loadSuiteAssets(): Promise<void> {
  const kinds: StrategyKind[] = ["selection", "buy", "sell", "risk"];
  const entries = await Promise.all(kinds.map(async (kind) => [kind, await fetchStrategyAssets(kind)] as const));
  suiteAssets.value = Object.fromEntries(entries) as Record<StrategyKind, StrategyAssetSummary[]>;
}

async function onSuiteAssetChange(kind: StrategyKind, assetId: string): Promise<void> {
  suiteSelection.value[kind] = { assetId, version: 0 };
  suiteVersionOptions.value[kind] = [];
  if (!assetId) return;
  try {
    const versions = await fetchStrategyVersions(assetId);
    suiteVersionOptions.value[kind] = versions;
    suiteSelection.value[kind].version = versions[0]?.version ?? 0;
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "策略版本加载失败");
  }
}

async function saveSuite(): Promise<void> {
  if (!suiteName.value.trim()) {
    ElMessage.warning("请填写套装名称");
    return;
  }
  const kinds: StrategyKind[] = ["selection", "buy", "sell", "risk"];
  const bindings = {} as Record<StrategyKind, { asset_id: string; version: number; content_hash: string }>;
  for (const kind of kinds) {
    const selected = suiteSelection.value[kind];
    const version = suiteVersionOptions.value[kind].find((item) => item.version === selected.version);
    if (!selected.assetId || !version) {
      ElMessage.warning(`请为${kinds.find((item) => item === kind)}绑定精确策略版本`);
      return;
    }
    bindings[kind] = { asset_id: selected.assetId, version: version.version, content_hash: version.content_hash };
  }
  suiteSaving.value = true;
  try {
    const suite = await createStrategySuite({ name: suiteName.value.trim(), bindings });
    selectedSuiteId.value = suite.suite_id;
    suiteRiskReport.value = null;
    suiteApproval.value = null;
    suiteSnapshot.value = null;
    ElMessage.success("套装首个不可变版本已创建");
    await loadSuites();
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "套装创建失败");
  } finally {
    suiteSaving.value = false;
  }
}

async function approveSuite(): Promise<void> {
  const suite = suites.value.find((item) => item.suite_id === selectedSuiteId.value);
  if (!suite?.latest_version || !suiteRiskReport.value || suiteRiskReport.value.status !== "passed") {
    ElMessage.warning("只有风险预审通过的套装版本才能审批");
    return;
  }
  if (!suiteApprover.value.trim()) {
    ElMessage.warning("请填写实际审批人");
    return;
  }
  suiteApproving.value = true;
  try {
    suiteApproval.value = await approveStrategySuite(
      suite.suite_id, suite.latest_version, suiteRiskReport.value.report_id, suiteApprover.value.trim(),
    );
    ElMessage.success("套装版本审批通过");
    await loadSuites();
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "套装审批失败");
  } finally {
    suiteApproving.value = false;
  }
}

async function saveSuiteSnapshot(): Promise<void> {
  const suite = suites.value.find((item) => item.suite_id === selectedSuiteId.value);
  if (!suite?.latest_version || !suiteApproval.value) return;
  suiteSnapshotSaving.value = true;
  try {
    suiteSnapshot.value = await createStrategySuiteSnapshot(
      suite.suite_id, suite.latest_version, suiteApproval.value.approval_id,
    );
    ElMessage.success("不可变套装快照已创建");
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "套装快照创建失败");
  } finally {
    suiteSnapshotSaving.value = false;
  }
}

async function runSuiteRiskReview(): Promise<void> {
  const suite = suites.value.find((item) => item.suite_id === selectedSuiteId.value);
  if (!suite?.latest_version) {
    ElMessage.warning("请先选择已保存的策略套装");
    return;
  }
  suiteReviewing.value = true;
  try {
    suiteRiskReport.value = await reviewStrategySuite(
      suite.suite_id, suite.latest_version, backtestRunResult.value?.report?.report_id,
    );
    suiteApproval.value = null;
    suiteSnapshot.value = null;
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "风险预审失败");
  } finally {
    suiteReviewing.value = false;
  }
}

async function loadFeatures(): Promise<void> {
  try {
    features.value = await fetchStrategyFeatures();
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "策略特征目录加载失败");
  }
}

async function loadAssets(): Promise<void> {
  assetsLoading.value = true;
  try {
    assets.value = await fetchStrategyAssets(activeKind.value);
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "策略资产加载失败");
  } finally {
    assetsLoading.value = false;
  }
}

async function loadVersions(assetId: string): Promise<void> {
  selectedAssetId.value = assetId;
  versions.value = assetId ? await fetchStrategyVersions(assetId) : [];
  diffVersion.value = versions.value[0]?.version ?? null;
  diffCompareTo.value = versions.value[1]?.version ?? null;
  versionDiff.value = null;
  dependencyGraph.value = null;
}

async function inspectVersionDiff(): Promise<void> {
  if (!selectedAssetId.value || !diffVersion.value || !diffCompareTo.value) return;
  versionInspecting.value = true;
  try {
    versionDiff.value = await fetchStrategyVersionDiff(
      selectedAssetId.value, diffVersion.value, diffCompareTo.value,
    );
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "版本差异加载失败");
  } finally {
    versionInspecting.value = false;
  }
}

async function inspectDependencyGraph(): Promise<void> {
  if (!selectedAssetId.value || !diffVersion.value) return;
  versionInspecting.value = true;
  try {
    dependencyGraph.value = await fetchStrategyDependencyGraph(selectedAssetId.value, diffVersion.value);
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "策略依赖图加载失败");
  } finally {
    versionInspecting.value = false;
  }
}

async function saveStrategy(): Promise<void> {
  if (!builtExpression.value || (!selectedAssetId.value && !assetName.value.trim())) {
    ElMessage.warning("请填写策略名称并构建有效表达式");
    return;
  }
  assetSaving.value = true;
  validationIssues.value = [];
  validationSummary.value = "";
  try {
    const validation = await validateStrategyExpression(builtExpression.value);
    validationIssues.value = validation.issues;
    if (!validation.valid) {
      validationSummary.value = "后端静态校验未通过，不能保存策略";
      return;
    }
    const metadata: Record<string, unknown> = {
      editor: "strategy-v2-workbench",
      validation,
      expression_version: 1,
    };
    if (activeKind.value === "risk") metadata.risk_policy = { ...riskPolicy.value };
    if (activeKind.value === "selection") metadata.selection_config = { target_count: selectionTargetCount.value };
    if (selectedAssetId.value) {
      const version = await createStrategyVersion(selectedAssetId.value, {
        expression: builtExpression.value, metadata,
      });
      ElMessage.success(`已创建不可变版本 v${version.version}`);
      await loadVersions(selectedAssetId.value);
    } else {
      const created = await createStrategyAsset({
        name: assetName.value.trim(),
        strategy_type: activeKind.value,
        description: assetDescription.value.trim(),
        expression: builtExpression.value,
        metadata,
      });
      selectedAssetId.value = created.asset.asset_id;
      versions.value = [created.version];
      diffVersion.value = created.version.version;
      diffCompareTo.value = null;
      ElMessage.success("策略资产及首个不可变版本已保存");
      await loadAssets();
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "策略保存失败");
  } finally {
    assetSaving.value = false;
  }
}

async function loadNodes(): Promise<void> {
  nodesLoading.value = true;
  nodesError.value = "";
  try {
    nodes.value = await fetchStrategyNodes({ q: nodeSearch.value.trim(), category: nodeCategory.value || undefined, status: "published" });
  } catch (error) {
    nodesError.value = error instanceof Error ? error.message : "策略节点目录加载失败";
    ElMessage.error(nodesError.value);
  } finally {
    nodesLoading.value = false;
  }
}


async function loadRunReport(runId: string): Promise<void> {
  const run = await fetchStrategyBacktestRun(runId);
  try {
    backtestRunEvents.value = await fetchStrategyBacktestRunEvents(runId);
  } catch {
    backtestRunEvents.value = [];
  }
  if (run.report_id) {
    const report = await fetchStrategyBacktestReport(run.report_id);
    backtestRunResult.value = {
      status: report.status === "passed" ? "passed" : "blocked",
      run, report, decisions: report.decisions ?? [], provenance: report.data_provenance,
    };
  } else {
    backtestRunResult.value = { status: run.status === "failed" ? "failed" : "blocked", run };
  }
}

async function pollBacktestJob(jobId: string): Promise<void> {
  for (let attempt = 0; attempt < 900; attempt += 1) {
    await new Promise((resolve) => window.setTimeout(resolve, 2000));
    try {
      const job = await fetchStrategyBacktestJob(jobId);
      backtestJob.value = job;
      if (job.status === "queued" || job.status === "running") continue;
      try {
        backtestRunEvents.value = await fetchStrategyBacktestJobEvents(jobId);
      } catch {
        backtestRunEvents.value = [];
      }
      try {
        await loadRunReport(job.run_id);
      } catch {
        backtestRunResult.value = null;
      }
      if (job.status === "succeeded") ElMessage.success("异步回测完成，服务端报告已保存");
      else if (job.status === "blocked") ElMessage.warning("异步回测被数据或风险门禁阻断");
      else ElMessage.error(job.error_message || "异步回测执行失败");
      return;
    } catch (error) {
      ElMessage.error(error instanceof Error ? error.message : "回测任务状态读取失败");
      return;
    }
  }
  ElMessage.warning("回测仍在运行，可使用运行 ID 重新读取任务状态");
}

async function loadPersistedBacktestRun(): Promise<void> {
  const runId = backtestLookupRunId.value.trim();
  if (!runId) {
    ElMessage.warning("请输入回测运行 ID");
    return;
  }
  backtestLookupLoading.value = true;
  try {
    try {
      const job = await fetchStrategyBacktestJob(runId);
      backtestJob.value = job;
      if (job.status === "queued" || job.status === "running") {
        void pollBacktestJob(job.job_id);
        ElMessage.info("已恢复异步回测任务状态，正在继续轮询");
        return;
      }
    } catch {
      backtestJob.value = null;
    }
    await loadRunReport(runId);
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "回测记录读取失败");
  } finally {
    backtestLookupLoading.value = false;
  }
}

async function startHistoricalBacktest(): Promise<void> {
  const selectedSuite = suites.value.find((item) => item.suite_id === selectedSuiteId.value);
  if (!suiteSnapshot.value && (!selectedSuite?.latest_version || !selectedSuiteId.value)) {
    ElMessage.warning("请先选择一个已保存的策略套装版本；未审批版本可先进行研究回测");
    return;
  }
  if (!preflightResult.value?.ready) {
    ElMessage.warning("必须先通过当前标的和时间窗的数据预检");
    return;
  }
  const start = `${preflightStart.value}+08:00`;
  const end = `${preflightEnd.value}+08:00`;
  if (preflightResult.value.code !== preflightCode.value.trim()
      || preflightResult.value.timeframe !== preflightTimeframe.value
      || preflightResult.value.start !== start || preflightResult.value.end !== end) {
    ElMessage.warning("标的、周期或时间窗已变化，请重新执行数据预检");
    return;
  }
  backtestLoading.value = true;
  backtestRunResult.value = null;
  backtestJob.value = null;
  try {
    const request = {
      code: preflightCode.value.trim(),
      timeframe: preflightTimeframe.value,
      start,
      end,
      account_name: backtestAccountName.value.trim(),
      starting_cash: backtestStartingCash.value,
      window_type: backtestWindowType.value,
      ...(backtestWindowType.value === "out_of_sample" ? { out_of_sample_start: start } : {}),
      participation_rate: 0.05,
      slippage_bps: 5,
      fee_rate: 0.0005,
    } as const;
    const job = await enqueueStrategyBacktest({
      ...request,
      ...(suiteSnapshot.value
        ? { snapshot_id: suiteSnapshot.value.snapshot_id }
        : { suite_id: selectedSuiteId.value, suite_version: selectedSuite!.latest_version }),
      idempotency_key: crypto.randomUUID(),
    });
    backtestJob.value = job;
    backtestLookupRunId.value = job.run_id;
    ElMessage.info(
      suiteSnapshot.value
        ? "已审批快照回测已持久化入队；Worker 将异步执行"
        : "研究回测已冻结为不可变研究快照并持久化入队；Worker 将异步执行",
    );
    void pollBacktestJob(job.job_id);
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "历史回测提交失败");
  } finally {
    backtestLoading.value = false;
  }
}

async function inspectBacktestData(): Promise<void> {
  if (!preflightCode.value.trim() || !preflightStart.value || !preflightEnd.value) {
    ElMessage.warning("请填写可转债代码和完整的起止时间");
    return;
  }
  preflightLoading.value = true;
  preflightResult.value = null;
  try {
    const asExchangeTime = (value: string) => `${value}+08:00`;
    preflightResult.value = await fetchBacktestDataPreflight({
      code: preflightCode.value.trim(),
      timeframe: preflightTimeframe.value,
      start: asExchangeTime(preflightStart.value),
      end: asExchangeTime(preflightEnd.value),
    });
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : "历史数据预检失败");
  } finally {
    preflightLoading.value = false;
  }
}

onMounted(() => { void loadNodes(); void loadAssets(); void loadFeatures(); void loadSuites(); void loadSuiteAssets(); });
watch(activeKind, () => { selectedAssetId.value = ""; versions.value = []; void loadAssets(); });
watch(selectedSuiteId, () => {
  suiteRiskReport.value = null;
  suiteApproval.value = null;
  suiteSnapshot.value = null;
  backtestRunResult.value = null;
  backtestJob.value = null;
  backtestRunEvents.value = [];
});
</script>

<template>
  <main class="strategy-v2">
    <header class="workspace-header">
      <div>
        <div class="eyebrow">STRATEGY WORKSPACE / V2</div>
        <h1>策略工作台</h1>
        <p>节点化构建 · 不可变版本 · 统一回测与模拟 · 可追溯复盘</p>
      </div>
      <el-tag type="warning" effect="plain">V2 建设中 · 不连接真实下单</el-tag>
    </header>

    <nav class="workspace-tabs" aria-label="策略工作区">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        type="button"
        :class="{ active: activeTab === tab.key }"
        @click="activeTab = tab.key"
      >
        {{ tab.label }}
      </button>
    </nav>

    <section class="workspace-panel">
      <div class="panel-heading">
        <div>
          <h2>{{ tabs.find((tab) => tab.key === activeTab)?.label }}</h2>
          <p>{{ activeDescription }}</p>
        </div>
        <el-tag type="info" effect="plain">独立于 V1</el-tag>
      </div>

      <template v-if="activeTab === 'nodes'">
        <div class="principle-grid">
          <article><strong>版本固定</strong><span>每个节点以 node_id + version 固定引用。</span></article>
          <article><strong>输入有契约</strong><span>参数、数据周期、预热长度和输出类型明确。</span></article>
          <article><strong>结果可解释</strong><span>输出命中状态、实际值、原因和数据质量。</span></article>
        </div>
        <el-alert v-if="nodesError" :title="nodesError" type="error" :closable="false" show-icon />
        <div class="node-filters">
          <el-input v-model="nodeSearch" clearable placeholder="搜索节点名称、标识或标签"
            @keyup.enter="loadNodes" />
          <el-select v-model="nodeCategory" clearable placeholder="全部分类">
            <el-option label="动量" value="momentum" />
            <el-option label="成交量" value="volume" />
            <el-option label="正股联动" value="stock_linkage" />
          </el-select>
          <el-button type="primary" plain :loading="nodesLoading" @click="loadNodes">搜索节点</el-button>
        </div>
        <el-skeleton v-if="nodesLoading" :rows="3" animated />
        <el-table v-else-if="nodes.length" :data="nodes" stripe size="small" style="width: 100%">
          <el-table-column prop="title" label="节点名称" min-width="180" />
          <el-table-column prop="nodeId" label="节点标识" min-width="210" />
          <el-table-column prop="category" label="分类" width="120" />
          <el-table-column prop="version" label="版本" width="75" />
          <el-table-column prop="outputType" label="输出" width="90" />
          <el-table-column prop="outputUnit" label="单位" width="90" />
          <el-table-column prop="formula" label="计算/判断公式" min-width="180" />
          <el-table-column label="状态" width="100"><template #default="{ row }">{{ row.status }} / {{ row.testStatus }}</template></el-table-column>
          <el-table-column label="周期" min-width="120">
            <template #default="{ row }">{{ row.requiredTimeframes.join(" / ") }}</template>
          </el-table-column>
          <el-table-column prop="warmupBars" label="预热K线" width="100" />
          <el-table-column prop="description" label="说明" min-width="220" show-overflow-tooltip />
        </el-table>
        <el-empty v-else description="暂无可用策略节点" />
      </template>

      <template v-else-if="activeTab === 'strategies'">
        <div class="builder-toolbar">
          <el-radio-group v-model="activeKind">
            <el-radio-button v-for="kind in kinds" :key="kind.value" :value="kind.value">
              {{ kind.label }}
            </el-radio-button>
          </el-radio-group>
          <el-tag effect="plain">{{ activeKind.toUpperCase() }} 策略定义</el-tag>
        </div>
        <div class="operator-groups">
          <article v-for="group in ['logic', 'compare', 'set']" :key="group" class="operator-group">
            <h3>{{ group === 'logic' ? '逻辑运算' : group === 'compare' ? '比较运算' : '集合运算' }}</h3>
            <el-tag
              v-for="operator in operators.filter((item) => item.group === group)"
              :key="operator.value"
              effect="plain"
              class="operator-tag"
            >{{ operator.label }}</el-tag>
          </article>
        </div>
        <el-alert
          title="构建器采用受限 AST，不执行用户 Python 代码。"
          type="info"
          :closable="false"
          show-icon
        />
        <ExpressionBuilder :nodes="nodes" :features="features" @update:expression="builtExpression = $event" />
        <section v-if="activeKind === 'selection'" class="strategy-policy-panel">
          <strong>选债策略配置</strong>
          <label>目标入选数量
            <el-input-number v-model="selectionTargetCount" :min="1" :max="50" />
          </label>
          <span>默认筛选 10 只；最终候选、入选和排除证据由选债执行服务生成。</span>
        </section>
        <section v-if="activeKind === 'risk'" class="strategy-policy-panel">
          <strong>风险策略硬约束</strong>
          <div class="risk-policy-grid">
            <label>单笔最大亏损 %<el-input-number v-model="riskPolicy.max_trade_loss_pct" :min="0.1" :max="2" :step="0.1" /></label>
            <label>止损触发比例 %<el-input-number v-model="riskPolicy.stop_loss_pct" :min="0.1" :max="riskPolicy.max_trade_loss_pct" :step="0.1" /></label>
            <label>单债最大仓位 %<el-input-number v-model="riskPolicy.max_single_bond_position_pct" :min="1" :max="30" /></label>
            <label>总仓位上限 %<el-input-number v-model="riskPolicy.max_total_position_pct" :min="1" :max="80" /></label>
            <label>组合回撤上限 %<el-input-number v-model="riskPolicy.max_portfolio_drawdown_pct" :min="1" :max="10" /></label>
          </div>
          <span>服务端风险预审会再次检查这些参数；前端限制不构成风控边界。</span>
        </section>
        <section class="asset-save-panel">
          <div class="asset-save-heading">
            <h3>保存策略资产</h3>
            <span>服务端重新校验 · 不可变版本</span>
          </div>
          <div class="asset-save-fields">
            <el-input v-model="assetName" placeholder="策略名称，例如：15分钟超跌反弹买入" />
            <el-input v-model="assetDescription" placeholder="策略说明（可选）" />
          </div>
          <div class="asset-save-actions">
            <el-select v-model="selectedAssetId" clearable filterable placeholder="选择已有资产以追加版本"
              :loading="assetsLoading" @change="loadVersions">
              <el-option v-for="asset in assets" :key="asset.asset_id"
                :label="`${asset.name} · v${asset.latest_version}`" :value="asset.asset_id" />
            </el-select>
            <el-button type="primary" :loading="assetSaving" :disabled="!builtExpression"
              @click="saveStrategy">校验并保存</el-button>
          </div>
          <el-alert v-if="validationSummary" :title="validationSummary" type="error" :closable="false" />
          <el-table v-if="validationIssues.length" :data="validationIssues" size="small" stripe>
            <el-table-column prop="code" label="错误码" width="180" />
            <el-table-column prop="path" label="AST路径" width="180" />
            <el-table-column prop="message" label="诊断" />
          </el-table>
          <div v-if="versions.length" class="version-history">
            <strong>版本历史</strong>
            <el-tag v-for="version in versions" :key="version.version" effect="plain">
              v{{ version.version }} · {{ version.content_hash.slice(0, 10) }}
            </el-tag>
          </div>
          <section v-if="versions.length" class="version-inspector">
            <div class="version-inspector-controls">
              <el-select v-model="diffVersion" placeholder="目标版本">
                <el-option v-for="version in versions" :key="version.version"
                  :label="'目标 v' + version.version" :value="version.version" />
              </el-select>
              <el-select v-model="diffCompareTo" placeholder="对比基准版本" :disabled="versions.length < 2">
                <el-option v-for="version in versions.filter((item) => item.version < (diffVersion || Infinity))"
                  :key="version.version" :label="'对比 v' + version.version" :value="version.version" />
              </el-select>
              <el-button plain :loading="versionInspecting" :disabled="!diffCompareTo || !diffVersion || diffVersion <= diffCompareTo"
                @click="inspectVersionDiff">比较版本</el-button>
              <el-button plain :loading="versionInspecting" :disabled="!diffVersion"
                @click="inspectDependencyGraph">查看依赖图</el-button>
            </div>
            <el-table v-if="versionDiff" :data="versionDiff.changes" size="small" stripe>
              <el-table-column prop="path" label="表达式路径" min-width="240" />
              <el-table-column prop="change" label="变化" width="90" />
              <el-table-column label="旧值" min-width="180">
                <template #default="{ row }">{{ JSON.stringify(row.before) }}</template>
              </el-table-column>
              <el-table-column label="新值" min-width="180">
                <template #default="{ row }">{{ JSON.stringify(row.after) }}</template>
              </el-table-column>
            </el-table>
            <el-alert v-if="versionDiff && !versionDiff.changes.length" title="表达式未变化" type="info" :closable="false" />
            <el-alert v-if="versionDiff && (versionDiff.metadata_changes.length || Object.values(versionDiff.dependencies.added).some((items) => items.length) || Object.values(versionDiff.dependencies.removed).some((items) => items.length))"
              title="元数据或依赖发生变化，详情见版本差异" type="warning" :closable="false" />
            <pre v-if="versionDiff">{{ JSON.stringify({ metadata: versionDiff.metadata_changes, dependencies: versionDiff.dependencies }, null, 2) }}</pre>
            <el-table v-if="dependencyGraph" :data="dependencyGraph.nodes" size="small" stripe>
              <el-table-column prop="kind" label="依赖类型" width="120" />
              <el-table-column prop="label" label="依赖项" min-width="260" />
              <el-table-column prop="id" label="节点 ID" min-width="300" />
            </el-table>
          </section>
        </section>
        <el-alert v-if="builtExpression" title="表达式由前端生成受限 AST，保存前会调用服务端静态类型校验；已保存版本不可原位修改。" type="info" :closable="false" />
      </template>

      <template v-else-if="activeTab === 'suites'">
        <section class="suite-builder">
          <div class="suite-builder-heading">
            <div><h3>创建策略套装</h3><p>必须绑定四类策略的明确版本和内容哈希，禁止使用 latest 别名。</p></div>
            <el-tag effect="plain">四类精确版本</el-tag>
          </div>
          <el-input v-model="suiteName" placeholder="套装名称，例如：15分钟超跌反弹组合" />
          <div class="suite-binding-grid">
            <div v-for="kind in kinds" :key="kind.value" class="suite-binding">
              <strong>{{ kind.label }}</strong>
              <el-select :model-value="suiteSelection[kind.value].assetId" filterable clearable
                placeholder="选择策略资产" @change="onSuiteAssetChange(kind.value, $event)">
                <el-option v-for="asset in suiteAssets[kind.value]" :key="asset.asset_id"
                  :label="asset.name" :value="asset.asset_id" />
              </el-select>
              <el-select v-model="suiteSelection[kind.value].version" placeholder="策略版本"
                :disabled="!suiteVersionOptions[kind.value].length">
                <el-option v-for="version in suiteVersionOptions[kind.value]" :key="version.version"
                  :label="`v${version.version} · ${version.content_hash.slice(0, 10)}`"
                  :value="version.version" />
              </el-select>
            </div>
          </div>
          <div class="suite-actions">
            <el-button type="primary" :loading="suiteSaving" @click="saveSuite">校验并创建套装</el-button>
            <el-select v-model="selectedSuiteId" clearable filterable placeholder="选择已保存套装">
              <el-option v-for="suite in suites" :key="suite.suite_id"
                :label="`${suite.name} · v${suite.latest_version}`" :value="suite.suite_id" />
            </el-select>
            <el-button plain :loading="suiteReviewing" :disabled="!selectedSuiteId"
              @click="runSuiteRiskReview">运行真实风险预审</el-button>
          </div>
          <el-alert v-if="suiteRiskReport" :title="`风险预审：${suiteRiskReport.status}`"
            :type="suiteRiskReport.status === 'passed' ? 'success' : 'warning'" :closable="false" />
          <el-table v-if="suiteRiskReport" :data="suiteRiskReport.checks" size="small" stripe>
            <el-table-column prop="code" label="检查项" min-width="210" />
            <el-table-column prop="passed" label="结果" width="85">
              <template #default="{ row }">{{ row.passed ? "通过" : "阻断" }}</template>
            </el-table-column>
            <el-table-column prop="detail" label="证据/原因" min-width="300" />
          </el-table>
          <el-alert v-if="suiteRiskReport?.blockers.length"
            :title="`当前阻断：${suiteRiskReport.blockers.join('、')}`" type="warning" :closable="false" />
          <div v-if="suiteRiskReport?.status === 'passed'" class="suite-approval-panel">
            <el-input v-model="suiteApprover" placeholder="实际审批人/操作人" />
            <el-button type="success" :loading="suiteApproving" :disabled="!suiteApprover.trim() || !!suiteApproval"
              @click="approveSuite">审批套装版本</el-button>
          </div>
          <el-alert v-if="suiteApproval" :title="'审批已通过：' + suiteApproval.actor + ' · ' + suiteApproval.approval_id"
            type="success" :closable="false" />
          <div v-if="suiteApproval" class="suite-approval-panel">
            <el-button type="primary" plain :loading="suiteSnapshotSaving" :disabled="!!suiteSnapshot"
              @click="saveSuiteSnapshot">创建运行快照</el-button>
          </div>
          <el-descriptions v-if="suiteSnapshot" :column="1" border size="small">
            <el-descriptions-item label="运行快照 ID">{{ suiteSnapshot.snapshot_id }}</el-descriptions-item>
            <el-descriptions-item label="快照 SHA-256">{{ suiteSnapshot.snapshot_hash }}</el-descriptions-item>
            <el-descriptions-item label="套装版本">{{ suiteSnapshot.suite_id }} · v{{ suiteSnapshot.suite_version }}</el-descriptions-item>
          </el-descriptions>
          <el-table v-if="suites.length" :data="suites" size="small" stripe>
            <el-table-column prop="name" label="套装" min-width="180" />
            <el-table-column prop="suite_id" label="套装 ID" min-width="240" />
            <el-table-column prop="latest_version" label="版本" width="80" />
            <el-table-column prop="status" label="状态" width="100" />
          </el-table>
        </section>
      </template>
      <template v-else-if="activeTab === 'runs'">
        <section class="preflight-panel">
          <div class="preflight-heading">
            <div>
              <h3>V1 历史行情数据预检</h3>
              <p>只读检查指定可转债、周期和时间窗的历史表结构及数据覆盖，不会修改 V1 数据库。</p>
            </div>
            <el-tag type="warning" effect="plain">预检不是回测</el-tag>
          </div>
          <div class="preflight-form">
            <el-input v-model="preflightCode" placeholder="可转债代码，例如 123001" maxlength="16" />
            <el-select v-model="preflightTimeframe">
              <el-option v-for="period in ['5m', '15m', '30m', '60m', '1d']" :key="period"
                :label="period" :value="period" />
            </el-select>
            <el-date-picker v-model="preflightStart" type="datetime" value-format="YYYY-MM-DDTHH:mm:ss"
              placeholder="回测开始时间（北京时间）" />
            <el-date-picker v-model="preflightEnd" type="datetime" value-format="YYYY-MM-DDTHH:mm:ss"
              placeholder="回测结束时间（北京时间）" />
            <el-button type="primary" :loading="preflightLoading" @click="inspectBacktestData">
              检查历史数据
            </el-button>
          </div>
          <el-alert
            title="安全规则：历史时点缺失、数据过期或执行约束不可验证时必须阻断；不能用当前行情回填历史，也不能将预检通过等同于回测可执行。"
            type="warning" :closable="false" show-icon />
          <template v-if="preflightResult">
            <el-alert
              :title="preflightResult.ready ? '基础数据结构与覆盖检查通过（仍需逐 Bar 验证）' : '历史数据不满足回测预检条件'"
              :type="preflightResult.ready ? 'success' : 'error'" :closable="false" show-icon />
            <el-descriptions :column="2" border size="small">
              <el-descriptions-item label="标的">{{ preflightResult.code }}</el-descriptions-item>
              <el-descriptions-item label="周期">{{ preflightResult.timeframe }}</el-descriptions-item>
              <el-descriptions-item label="开始">{{ preflightResult.start }}</el-descriptions-item>
              <el-descriptions-item label="结束">{{ preflightResult.end }}</el-descriptions-item>
            </el-descriptions>
            <el-table :data="Object.entries(preflightResult.tables).map(([name, value]) => ({ name, ...value }))"
              size="small" stripe>
              <el-table-column prop="name" label="数据表" min-width="200" />
              <el-table-column label="表状态" width="100">
                <template #default="{ row }">{{ row.exists ? "存在" : "缺失" }}</template>
              </el-table-column>
              <el-table-column prop="rows_in_window" label="记录数（粗略覆盖）" width="160" />
              <el-table-column label="正股映射" min-width="150">
                <template #default="{ row }">{{ row.unique_stock_codes?.join("、") || "—" }}</template>
              </el-table-column>
              <el-table-column label="缺失映射观测" width="130">
                <template #default="{ row }">{{ row.missing_observations ?? "—" }}</template>
              </el-table-column>
              <el-table-column label="缺失字段" min-width="220">
                <template #default="{ row }">{{ row.missing_columns.join("、") || "无" }}</template>
              </el-table-column>
            </el-table>
            <el-table v-if="preflightResult.blockers.length" :data="preflightResult.blockers" size="small" stripe>
              <el-table-column prop="code" label="阻断码" min-width="220" />
              <el-table-column prop="message" label="说明" min-width="280" />
            </el-table>
            <el-alert :title="preflightResult.policy.note" type="info" :closable="false" />
          </template>
          <section class="backtest-run-panel">
            <div class="preflight-heading">
              <div>
                <h3>服务端历史回测执行</h3>
                <p>仅提交快照、标的和时间窗；历史行情、特征、风险状态及成交 Bar 均由服务端生成。</p>
              </div>
              <el-tag effect="plain" type="warning">不连接真实下单</el-tag>
            </div>
            <el-alert v-if="!suiteSnapshot"
              title="当前没有已审批快照：选择套装后可先启动研究回测；研究快照仅用于历史研究，不能用于模拟盘执行。"
              type="warning" :closable="false" />
            <el-descriptions v-else :column="1" border size="small">
              <el-descriptions-item label="运行快照">{{ suiteSnapshot.snapshot_id }}</el-descriptions-item>
              <el-descriptions-item label="套装哈希">{{ suiteSnapshot.suite_hash }}</el-descriptions-item>
            </el-descriptions>
            <div class="preflight-form backtest-run-form">
              <el-input v-model="backtestLookupRunId" placeholder="已有运行 ID，可读取历史报告" />
              <el-button :loading="backtestLookupLoading" :disabled="!backtestLookupRunId.trim()"
                @click="loadPersistedBacktestRun">读取运行记录</el-button>
            </div>
            <div class="preflight-form backtest-run-form">
              <el-input v-model="backtestAccountName" placeholder="模拟账户名称" />
              <el-input-number v-model="backtestStartingCash" :min="1000" :step="10000" />
              <el-select v-model="backtestWindowType">
                <el-option label="样本内研究" value="in_sample" />
                <el-option label="样本外验证（必须晚于版本冻结时间）" value="out_of_sample" />
              </el-select>
              <el-button type="primary" :loading="backtestLoading"
                :disabled="(!suiteSnapshot && !selectedSuiteId) || !preflightResult?.ready"
                @click="startHistoricalBacktest">{{ suiteSnapshot ? "启动已审批快照回测" : "启动研究回测" }}</el-button>
            </div>
            <template v-if="backtestJob">
              <el-alert
                :title="`异步任务：${backtestJob.status === 'queued' ? '排队中' : backtestJob.status === 'running' ? '执行中' : backtestJob.status === 'succeeded' ? '已完成' : backtestJob.status === 'blocked' ? '已阻断' : '失败'} · 尝试 ${backtestJob.attempt_count}/${backtestJob.max_attempts}`"
                :type="backtestJob.status === 'succeeded' ? 'success' : backtestJob.status === 'failed' || backtestJob.status === 'blocked' ? 'danger' : 'warning'"
                :closable="false" />
              <el-descriptions :column="2" border size="small">
                <el-descriptions-item label="任务 ID">{{ backtestJob.job_id }}</el-descriptions-item>
                <el-descriptions-item label="Worker">{{ backtestJob.lease_owner || "等待领取" }}</el-descriptions-item>
                <el-descriptions-item label="租约到期">{{ backtestJob.lease_expires_at || "—" }}</el-descriptions-item>
                <el-descriptions-item label="结束时间">{{ backtestJob.finished_at || "—" }}</el-descriptions-item>
              </el-descriptions>
              <el-alert v-if="backtestJob.error_message" :title="backtestJob.error_message" type="error" :closable="false" />
            </template>
            <template v-if="backtestRunResult">
              <el-alert
                :title="`运行状态：${backtestRunResult.run.status} · 结果：${backtestRunResult.status}`"
                :type="backtestRunResult.status === 'passed' ? 'success' : 'warning'" :closable="false" />
              <el-descriptions :column="2" border size="small">
                <el-descriptions-item label="运行 ID">{{ backtestRunResult.run.run_id }}</el-descriptions-item>
                <el-descriptions-item label="报告 ID">{{ backtestRunResult.report?.report_id || "—" }}</el-descriptions-item>
                <el-descriptions-item label="样本数">{{ backtestRunResult.report?.sample_count ?? "—" }}</el-descriptions-item>
                <el-descriptions-item label="成交笔数">{{ backtestRunResult.report?.metrics.fill_count ?? "—" }}</el-descriptions-item>
                <el-descriptions-item label="收益率">{{ backtestRunResult.report?.metrics.total_return_pct ?? "—" }}%</el-descriptions-item>
                <el-descriptions-item label="最大回撤">{{ backtestRunResult.report?.metrics.max_drawdown_pct ?? "—" }}%</el-descriptions-item>
              </el-descriptions>
              <el-table v-if="backtestRunResult.report?.blockers?.length"
                :data="backtestRunResult.report.blockers.map((code) => ({ code }))" size="small">
                <el-table-column prop="code" label="报告阻断项" />
              </el-table>
              <el-table v-if="backtestRunResult.decisions?.length"
                :data="backtestRunResult.decisions" size="small" stripe max-height="320">
                <el-table-column prop="bar_timestamp" label="信号 Bar" min-width="180" />
                <el-table-column prop="signal" label="信号" width="90" />
                <el-table-column prop="reason_code" label="原因" min-width="190" />
                <el-table-column prop="fill_count" label="成交数" width="90" />
              </el-table>
              <el-table v-if="backtestRunResult.report?.fills?.length"
                :data="backtestRunResult.report.fills" size="small" stripe max-height="260">
                <el-table-column prop="timestamp" label="成交时间" min-width="180" />
                <el-table-column prop="symbol" label="标的" width="100" />
                <el-table-column prop="side" label="方向" width="80" />
                <el-table-column prop="quantity" label="数量" width="90" />
                <el-table-column prop="price" label="成交价" width="100" />
                <el-table-column prop="fee" label="手续费" width="100" />
              </el-table>
              <el-table v-if="backtestRunEvents.length" :data="backtestRunEvents" size="small" max-height="220">
                <el-table-column prop="created_at" label="事件时间" min-width="180" />
                <el-table-column prop="event_type" label="生命周期事件" min-width="160" />
              </el-table>
            </template>
          </section>
        </section>
      </template>
      <template v-else>
        <el-empty description="自动报告与人工结论共同形成可追溯的策略优化任务，正在建设中。" />
      </template>
    </section>
  </main>
</template>

<style scoped>
.strategy-v2 { min-height: 100%; padding: 24px; color: var(--el-text-color-primary); }
.workspace-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; margin-bottom: 22px; }
.eyebrow { color: var(--el-color-primary); font-size: 11px; font-weight: 700; letter-spacing: .12em; }
h1 { margin: 8px 0 6px; font-size: 25px; font-weight: 700; }
.workspace-header p, .panel-heading p { margin: 0; color: var(--el-text-color-secondary); font-size: 13px; }
.workspace-tabs { display: flex; gap: 6px; overflow-x: auto; border-bottom: 1px solid var(--el-border-color); }
.workspace-tabs button { flex: 0 0 auto; padding: 12px 16px; border: 0; border-bottom: 2px solid transparent; background: transparent; color: var(--el-text-color-secondary); cursor: pointer; font: inherit; }
.workspace-tabs button.active { border-bottom-color: var(--el-color-primary); color: var(--el-color-primary); font-weight: 650; }
.workspace-panel { margin-top: 18px; padding: 20px; border: 1px solid var(--el-border-color); border-radius: 10px; background: var(--el-bg-color); }
.panel-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 18px; }
.panel-heading h2 { margin: 0 0 6px; font-size: 18px; }
  .preflight-panel { display: flex; flex-direction: column; gap: 14px; }
.backtest-run-panel { display: flex; flex-direction: column; gap: 12px; margin-top: 8px; padding: 16px; border: 1px solid var(--el-border-color); border-radius: 8px; }
.backtest-run-form { grid-template-columns: minmax(160px, 1fr) minmax(150px, .7fr) minmax(140px, .7fr) auto; }
.preflight-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.preflight-heading h3 { margin: 0 0 5px; font-size: 15px; }
.preflight-heading p { margin: 0; color: var(--el-text-color-secondary); font-size: 12px; }
.preflight-form { display: grid; grid-template-columns: minmax(150px, 1fr) 110px minmax(190px, 1fr) minmax(190px, 1fr) auto; gap: 10px; align-items: center; }
.suite-builder { display: flex; flex-direction: column; gap: 14px; }
.suite-builder-heading, .suite-actions { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.suite-builder-heading h3 { margin: 0 0 5px; font-size: 14px; }
.suite-builder-heading p { margin: 0; color: var(--el-text-color-secondary); font-size: 12px; }
.version-inspector { display: grid; gap: 12px; margin-top: 14px; }
.version-inspector-controls { display: flex; flex-wrap: wrap; gap: 10px; }
.version-inspector-controls .el-select { min-width: 160px; }
.version-inspector pre { max-height: 280px; overflow: auto; padding: 12px; background: var(--el-fill-color-light); border-radius: 8px; }
.suite-approval-panel { display: flex; align-items: center; gap: 10px; max-width: 620px; }
.suite-binding-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.suite-binding { display: grid; grid-template-columns: 90px 1fr 150px; align-items: center; gap: 8px; padding: 12px; border: 1px solid var(--el-border-color); border-radius: 8px; }
.node-filters { display: grid; grid-template-columns: minmax(220px, 1fr) 180px auto; gap: 10px; margin: 14px 0; }
.principle-grid, .operator-groups { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin: 18px 0; }
.principle-grid article, .operator-group { display: flex; flex-direction: column; gap: 8px; padding: 14px; border: 1px solid var(--el-border-color); border-radius: 8px; }
.principle-grid strong, .operator-group h3 { margin: 0; font-size: 13px; }
.principle-grid span { color: var(--el-text-color-secondary); font-size: 12px; line-height: 1.6; }
.operator-group { flex-direction: row; flex-wrap: wrap; align-content: flex-start; }
.operator-group h3 { flex-basis: 100%; margin-bottom: 4px; }
.operator-tag { margin: 0; }
.builder-toolbar { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
.strategy-policy-panel { display: flex; flex-direction: column; gap: 10px; margin-top: 14px; padding: 14px; border: 1px solid var(--el-border-color); border-radius: 8px; }
.strategy-policy-panel label { display: flex; align-items: center; gap: 10px; font-size: 12px; }
.strategy-policy-panel span { color: var(--el-text-color-secondary); font-size: 12px; }
 .risk-policy-grid { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; }
.asset-save-panel { display: flex; flex-direction: column; gap: 12px; margin-top: 18px; padding: 16px; border: 1px solid var(--el-border-color); border-radius: 8px; }
.asset-save-heading, .asset-save-actions, .version-history { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.asset-save-heading h3 { margin: 0; font-size: 14px; }
.asset-save-heading span { color: var(--el-text-color-secondary); font-size: 12px; }
.asset-save-fields { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.asset-save-actions .el-select { flex: 1; max-width: 520px; }
.version-history { justify-content: flex-start; flex-wrap: wrap; }
@media (max-width: 760px) {
  .strategy-v2 { padding: 14px; }
  .workspace-header, .panel-heading { flex-direction: column; }
  .principle-grid, .operator-groups { grid-template-columns: 1fr; }
  .node-filters { grid-template-columns: 1fr; }
  .suite-binding-grid { grid-template-columns: 1fr; }
  .preflight-form, .backtest-run-form { grid-template-columns: 1fr; }
  .preflight-heading { flex-direction: column; }
  .suite-binding { grid-template-columns: 1fr; }
  .suite-actions, .suite-builder-heading, .suite-approval-panel { align-items: stretch; flex-direction: column; }
  .builder-toolbar, .asset-save-actions { align-items: stretch; flex-direction: column; }
  .asset-save-fields { grid-template-columns: 1fr; }
  .risk-policy-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
