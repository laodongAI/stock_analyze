<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import ConvertibleBondSelector from "@/components/ConvertibleBondSelector.vue";
import { useRoute } from "vue-router";
import { ElMessage } from "element-plus";
import {
  approveStrategySuite, createStrategySuiteSnapshot, fetchBacktestDataPreflight,
  enqueueStrategyBacktest, fetchStrategyBacktestJob, fetchStrategyBacktestJobEvents,
  fetchStrategyBacktestRun, fetchStrategyBacktestReport, fetchStrategyBacktestRunEvents,
  fetchStrategySuites, reviewStrategySuite,
} from "@/modules/strategy-v2/api";
import StrategyNativeReviewPanel from "@/modules/strategy-v2/components/StrategyNativeReviewPanel.vue";
import type { BacktestDataPreflight, BacktestJobRecord, BacktestRunStartResponse, StrategySuiteRecord, SuiteApprovalRecord, SuiteRiskReport, SuiteSnapshotRecord } from "@/modules/strategy-v2/api";

type WorkspaceTab = "runs" | "reviews";
const activeTab = ref<WorkspaceTab>("runs");
const route = useRoute();
watch(() => route.query.tab, (value) => { if (value === "reviews") activeTab.value = "reviews"; }, { immediate: true });
const suites = ref<StrategySuiteRecord[]>([]);
const suiteLoading = ref(false);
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
const backtestIndexCode = ref("399006");
const backtestWindowType = ref<"in_sample" | "out_of_sample">("in_sample");
const backtestLoading = ref(false);
const backtestRunResult = ref<BacktestRunStartResponse | null>(null);
const backtestJob = ref<BacktestJobRecord | null>(null);
const backtestLookupRunId = ref("");
const backtestLookupLoading = ref(false);
const backtestRunEvents = ref<Array<Record<string, unknown>>>([]);
const reviewRunId = ref("");

const tabs: Array<{ key: WorkspaceTab; label: string; description: string }> = [
  { key: "runs", label: "回测与模拟", description: "使用已冻结的策略套餐执行历史回测和模拟运行。" },
  { key: "reviews", label: "策略复盘", description: "自动复盘、人工复盘、问题归因和版本回归。" },
];

const activeDescription = computed(() => tabs.find((tab) => tab.key === activeTab.value)?.description ?? "");

function openNativeReviewForCurrentRun(): void {
  const runId = backtestRunResult.value?.run?.run_id || backtestLookupRunId.value.trim();
  if (!runId) return;
  reviewRunId.value = runId;
  activeTab.value = "reviews";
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

const executionLabels: Record<string, string> = {
  filled: "全部成交", partial: "部分成交", blocked: "未成交", expired: "已过期",
};
const rejectionLabels: Record<string, string> = {
  STATUS_UNTRUSTED: "核查交易状态与交易阶段", LIMITS_UNTRUSTED: "核查涨跌停价及参考价",
  VOLUME_UNTRUSTED: "核查成交量来源", INVALID_VOLUME_UNIT: "核对手、张换算",
  SUSPENDED: "停牌", AT_LIMIT_UP: "涨停", AT_LIMIT_DOWN: "跌停",
  PARTIAL_FILL: "有效窗口内仅部分成交", NO_EXECUTABLE_LIQUIDITY: "核查可成交流动性",
  ORDER_LIMIT_EXCEEDED: "滑点后成交价超出委托限价",
  BELOW_LOT_SIZE: "参与率下不足一手", PRICE_OUTSIDE_BAR: "滑点后价格超出行情区间",
  PRICE_ABOVE_LIMIT: "超过涨停价", PRICE_BELOW_LIMIT: "低于跌停价",
  INVALID_FLAGS: "行情标记异常", INVALID_NUMERIC_DATA: "行情数值缺失或无效",
  INVALID_OHLCV_OR_LIMITS: "核对量价与涨跌停区间", NO_NEXT_BAR: "缺少下一根已完成行情",
};
type BuySizing = NonNullable<BacktestRunStartResponse["decisions"]>[number]["buy_sizing"];
const capLabels: Record<string, string> = {
  stop_risk: "止损风险", single_bond: "单券仓位", portfolio: "总仓位", cash: "可用资金",
};
function sizingHint(sizing: BuySizing) {
  if (!sizing) return "—";
  if (sizing.status === "DATA_UNAVAILABLE") return "预算数据不可用";
  if (sizing.status === "POSITION_EXISTS") return "已有持仓";
  const limits = Object.entries(sizing.quantity_caps ?? {})
    .filter(([, qty]) => qty === sizing.max_quantity)
    .map(([key]) => capLabels[key] ?? key);
  return [sizing.max_quantity + " 张", ...limits].join(" · ");
}

function executionHint(execution: NonNullable<BacktestRunStartResponse["decisions"]>[number]["execution"]) {
  if (!execution) return "—";
  const codes = execution.rejection_codes?.length ? execution.rejection_codes
    : execution.status === "filled" ? [] : [execution.reason_code];
  return codes.map(code => rejectionLabels[code] ?? code).join("、") || "—";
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
      ...(backtestIndexCode.value.trim()
        ? { index_code: backtestIndexCode.value.trim() }
        : {}),
    } as const;
    const job = await enqueueStrategyBacktest({
      ...request,
      ...(suiteSnapshot.value
        ? { snapshot_id: suiteSnapshot.value.snapshot_id }
        : { suite_id: selectedSuiteId.value, suite_version: Number(selectedSuite!.latest_version) }),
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

onMounted(() => { void loadSuites(); });
// 已删除遗留的 activeKind/selectedAssetId 监听：策略资产构建已迁至资产管理页，
// 这些状态在本组件中不存在，保留会导致 vue-tsc 类型检查失败。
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
        <h1>策略运行与复盘</h1>
        <p>已冻结策略套餐 · 风险预审与审批 · 历史回测 · 可追溯复盘</p>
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

      <template v-if="activeTab === 'runs'">
        <section class="run-flow" aria-label="V2 历史回测流程">
          <div :class="{ complete: !!selectedSuiteId }"><span>01</span><b>选择策略套餐</b><small>{{ selectedSuiteId ? "已选择版本" : "待选择" }}</small></div>
          <div :class="{ complete: suiteRiskReport?.status === 'passed' }"><span>02</span><b>风险预审</b><small>{{ suiteRiskReport?.status === 'passed' ? "预审通过" : suiteRiskReport ? "存在阻断项" : "待检查" }}</small></div>
          <div :class="{ complete: !!suiteSnapshot }"><span>03</span><b>冻结运行快照</b><small>{{ suiteSnapshot ? "快照已固定" : "研究回测可使用研究快照" }}</small></div>
          <div :class="{ complete: !!preflightResult?.ready }"><span>04</span><b>历史数据预检</b><small>{{ preflightResult?.ready ? "当前单券/周期/时间窗通过" : "待检查" }}</small></div>
          <div :class="{ complete: !!backtestJob }"><span>05</span><b>提交异步回测</b><small>{{ backtestJob ? backtestJob.status : "待提交" }}</small></div>
          <div :class="{ complete: !!backtestRunResult?.run?.report_id }"><span>06</span><b>查看报告与复盘</b><small>{{ backtestRunResult?.run?.report_id ? "报告已生成" : "等待运行结果" }}</small></div>
        </section>
        <el-alert type="warning" :closable="false"
          title="当前 V2 Runner 仍是单只可转债模式；多标的组合回测需要完成跨标的时点上下文、统一账户并发成交和组合级风险/FIFO 验收后再开放。请勿把当前单券预检当成组合回测。" />
        <section class="suite-runtime-panel">
          <div class="preflight-heading">
            <div><h3>运行前：选择已发布策略套餐</h3><p>套餐创建、编辑和版本管理统一在“策略资产管理”完成；此处只做风险预审、审批、快照和运行。</p></div>
            <el-tag effect="plain">不提供套餐构建</el-tag>
          </div>
          <div class="suite-runtime-select">
            <el-select v-model="selectedSuiteId" clearable filterable :loading="suiteLoading" placeholder="选择策略资产管理中已创建的套餐">
              <el-option v-for="suite in suites" :key="suite.suite_id" :label="`${suite.name} · v${suite.latest_version}${suite.lifecycle_status==='archived'?' · 已归档':''}`" :value="suite.suite_id" :disabled="suite.lifecycle_status==='archived'"/>
            </el-select>
            <el-button plain :loading="suiteLoading" @click="loadSuites">刷新套餐</el-button>
            <el-button type="primary" plain :loading="suiteReviewing" :disabled="!selectedSuiteId" @click="runSuiteRiskReview">运行真实风险预审</el-button>
          </div>
          <el-alert v-if="selectedSuiteId" type="info" :closable="false" :title="`当前套餐：${suites.find(item=>item.suite_id===selectedSuiteId)?.name || selectedSuiteId} · v${suites.find(item=>item.suite_id===selectedSuiteId)?.latest_version || '—'}。如需修改四类策略绑定，请返回策略资产管理创建新套餐版本。`"/>
          <el-alert v-if="suiteRiskReport" :title="`风险预审：${suiteRiskReport.status}`" :type="suiteRiskReport.status==='passed'?'success':'warning'" :closable="false"/>
          <el-table v-if="suiteRiskReport" :data="suiteRiskReport.checks" size="small" stripe>
            <el-table-column prop="code" label="检查项" min-width="210"/>
            <el-table-column prop="passed" label="结果" width="85"><template #default="{row}">{{row.passed?'通过':'阻断'}}</template></el-table-column>
            <el-table-column prop="detail" label="证据/原因" min-width="300"/>
          </el-table>
          <el-alert v-if="suiteRiskReport?.blockers.length" :title="`当前阻断：${suiteRiskReport.blockers.join('、')}`" type="warning" :closable="false"/>
          <div v-if="suiteRiskReport?.status==='passed'" class="suite-approval-panel">
            <el-input v-model="suiteApprover" placeholder="实际审批人/操作人"/>
            <el-button type="success" :loading="suiteApproving" :disabled="!suiteApprover.trim() || !!suiteApproval" @click="approveSuite">审批当前套餐版本</el-button>
          </div>
          <el-alert v-if="suiteApproval" :title="`审批已通过：${suiteApproval.actor} · ${suiteApproval.approval_id}`" type="success" :closable="false"/>
          <div v-if="suiteApproval" class="suite-approval-panel">
            <el-button type="primary" plain :loading="suiteSnapshotSaving" :disabled="!!suiteSnapshot" @click="saveSuiteSnapshot">创建不可变运行快照</el-button>
          </div>
          <el-descriptions v-if="suiteSnapshot" :column="1" border size="small">
            <el-descriptions-item label="运行快照 ID">{{suiteSnapshot.snapshot_id}}</el-descriptions-item>
            <el-descriptions-item label="快照 SHA-256">{{suiteSnapshot.snapshot_hash}}</el-descriptions-item>
            <el-descriptions-item label="套餐版本">{{suiteSnapshot.suite_id}} · v{{suiteSnapshot.suite_version}}</el-descriptions-item>
          </el-descriptions>
        </section>

        <section class="preflight-panel">
          <div class="preflight-heading">
            <div>
              <h3>V1 历史行情数据预检</h3>
              <p>只读检查指定可转债、周期和时间窗的历史表结构及数据覆盖，不会修改 V1 数据库。</p>
            </div>
            <el-tag type="warning" effect="plain">预检不是回测</el-tag>
          </div>
          <div class="preflight-form">
            <ConvertibleBondSelector v-model="preflightCode" mode="single" placeholder="选择历史预检可转债" />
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
              <el-descriptions-item label="行情来源" :span="2">
                {{ preflightResult.market_source === "v2_replica" ? "V2 行情副本" :
                  preflightResult.market_source === "collector" ? "采集库" :
                  preflightResult.market_source === "unavailable" ? "行情库不可用" : "未标明" }}
              </el-descriptions-item>
              <el-descriptions-item label="标的">{{ preflightResult.code }}</el-descriptions-item>
              <el-descriptions-item label="周期">{{ preflightResult.timeframe }}</el-descriptions-item>
              <el-descriptions-item label="开始">{{ preflightResult.start }}</el-descriptions-item>
              <el-descriptions-item label="结束">{{ preflightResult.end }}</el-descriptions-item>
            </el-descriptions>
            <el-table :data="Object.entries(preflightResult.tables).map(([name, value]) => ({ name, ...value }))"
              size="small" stripe>
              <el-table-column label="预检项" min-width="200">
                <template #default="{ row }">{{ row.name === "continuous_trading_ticks" ? "正常连续交易快照" : row.name }}</template>
              </el-table-column>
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
              <el-input v-model="backtestIndexCode" placeholder="市场指数代码（默认 399006 创业板指）" clearable />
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
                <el-table-column prop="reason_code" label="信号原因" min-width="190" />
                <el-table-column label="买入上限与约束" min-width="178">
                  <template #default="{ row }">
                    <el-tooltip v-if="row.buy_sizing?.quantity_caps" placement="top">
                      <template #content>
                        <div>风险预算 {{ row.buy_sizing.risk_budget }} 元，每张风险 {{ row.buy_sizing.risk_per_bond }} 元</div>
                        <div>信号价 {{ row.buy_sizing.signal_price }} 元，计划止损价 {{ row.buy_sizing.stop_price }} 元</div>
                        <div v-for="(qty, key) in row.buy_sizing.quantity_caps" :key="key">
                          {{ capLabels[String(key)] ?? key }}上限 {{ qty }} 张
                        </div>
                      </template>
                      <span tabindex="0">{{ sizingHint(row.buy_sizing) }}</span>
                    </el-tooltip>
                    <span v-else>{{ sizingHint(row.buy_sizing) }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="撮合结果" width="110">
                  <template #default="{ row }">
                    <el-tag v-if="row.execution" :type="row.execution.status === 'filled' ? 'success' : 'warning'">
                      {{ executionLabels[row.execution.status] ?? row.execution.status }}
                    </el-tag>
                    <span v-else>—</span>
                  </template>
                </el-table-column>
                <el-table-column prop="fill_count" label="成交数" width="90" />
                <el-table-column label="跳过原因与核查建议" min-width="255">
                  <template #default="{ row }">
                    <span :title="row.execution?.rejection_codes?.join(', ')">{{ executionHint(row.execution) }}</span>
                  </template>
                </el-table-column>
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
              <el-button v-if="backtestRunResult.run.report_id" type="primary" plain @click="openNativeReviewForCurrentRun">
                生成 / 查看逐笔复盘
              </el-button>
            </template>
          </section>
        </section>
      </template>
      <template v-else>
        <StrategyNativeReviewPanel :initial-run-id="reviewRunId" :key="reviewRunId || 'manual-review-entry'" />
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
.backtest-run-form { grid-template-columns: minmax(160px, 1fr) minmax(150px, .7fr) minmax(180px, 1fr) minmax(180px, 1fr) auto; }
.preflight-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.preflight-heading h3 { margin: 0 0 5px; font-size: 15px; }
.preflight-heading p { margin: 0; color: var(--el-text-color-secondary); font-size: 12px; }
.preflight-form { display: grid; grid-template-columns: minmax(150px, 1fr) 110px minmax(190px, 1fr) minmax(190px, 1fr) auto; gap: 10px; align-items: center; }
.run-flow { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; margin:4px 0 14px; }
.run-flow > div { display:grid; grid-template-columns:28px 1fr; gap:3px 8px; align-items:center; padding:10px; border:1px solid var(--el-border-color); border-radius:8px; min-width:0; }
.run-flow > div > span { grid-row:span 2; display:grid; place-items:center; width:26px; height:26px; border-radius:50%; background:var(--el-fill-color-light); color:var(--el-text-color-secondary); font-size:10px; font-weight:700; }
.run-flow b { font-size:12px; }
.run-flow small { color:var(--el-text-color-secondary); font-size:11px; }
.run-flow > div.complete { border-color:var(--el-color-success-light-5); }
.run-flow > div.complete > span { background:var(--el-color-success-light-8); color:var(--el-color-success); }
.suite-runtime-panel { display:flex; flex-direction:column; gap:12px; margin-bottom:18px; padding:16px; border:1px solid var(--el-border-color); border-radius:8px; }
.suite-runtime-select { display:grid; grid-template-columns:minmax(240px,1fr) auto auto; gap:10px; align-items:center; }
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
  .preflight-form, .backtest-run-form { grid-template-columns: 1fr; }
  .run-flow { grid-template-columns:1fr; }
  .preflight-heading { flex-direction: column; }
  .suite-runtime-select, .suite-approval-panel { grid-template-columns: 1fr; align-items: stretch; flex-direction: column; }
  .builder-toolbar, .asset-save-actions { align-items: stretch; flex-direction: column; }
  .asset-save-fields { grid-template-columns: 1fr; }
  .risk-policy-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
