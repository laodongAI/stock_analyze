<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { ApiError } from "@/api/http";
import ExternalBrokerReconciliationPanel from "@/modules/strategy-v2/components/ExternalBrokerReconciliationPanel.vue";
import {
  createStrategyBacktestReview, fetchStrategyBacktestReview,
  type StrategyNativeReviewRecord,
} from "@/modules/strategy-v2/api";

const props = defineProps<{ initialRunId?: string }>();
const router = useRouter();
const runId = ref(props.initialRunId || "");
const review = ref<StrategyNativeReviewRecord | null>(null);
const loading = ref(false);
const generating = ref(false);
const error = ref("");
const fifoDifferences = ref<Array<Record<string, any>>>([]);
const fifoDifferencesTruncated = ref(false);
const busy = computed(() => loading.value || generating.value);
const detailTab = ref("trades");

const metadata = computed<Record<string, any>>(() => {
  const raw = review.value?.metadata_json;
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
});
const trades = computed(() => Array.isArray(metadata.value.closed_trade_lots) ? metadata.value.closed_trade_lots : []);
const openLots = computed(() => Array.isArray(metadata.value.open_lots) ? metadata.value.open_lots : []);
const findings = computed(() => review.value?.findings || []);
const metricDefinitions = computed(() => review.value?.metric_definitions || []);
const decisionManifest = computed(() => Array.isArray(metadata.value.decision_evidence_manifest)
  ? metadata.value.decision_evidence_manifest : []);
const strategyBindings = computed(() => Object.entries(review.value?.strategy_version_refs || {})
  .map(([kind, binding]) => ({ kind, ...binding })));

function openSymbolChart(row: Record<string, any>): void {
  const code = String(row.code ?? "").trim().replace(/\.(SH|SZ|BJ)$/i, "");
  const runId = review.value?.run_id || "";
  const startAt = String(row.entry_at || "");
  const endAt = String(row.exit_at || "");
  if (!/^\d{6}$/.test(code) || !runId || !startAt || !endAt
      || !Number.isFinite(Date.parse(startAt)) || !Number.isFinite(Date.parse(endAt))
      || Date.parse(startAt) >= Date.parse(endAt)) {
    ElMessage.warning("该交易缺少有效的运行实例、标的或持仓时间，无法打开同运行 K 线回放");
    return;
  }
  const href = router.resolve({
    name: "detail",
    query: {
      code, source: "v2-backtest-replay", run_id: runId,
      start_day: startAt.slice(0, 10), start_at: startAt, end_at: endAt,
      period: "5",
    },
  }).href;
  window.open(href, "_blank", "noopener,noreferrer");
}

function displayDifferenceValue(value: unknown): string {
  if (value === undefined) return "—";
  if (value === null) return "null";
  if (typeof value === "object") {
    try { return JSON.stringify(value); } catch { return "[不可序列化]"; }
  }
  return String(value);
}

function percent(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  const number = Number(value);
  return Number.isFinite(number) ? `${(number * 100).toFixed(2)}%` : "—";
}

function captureReviewError(cause: unknown): void {
  if (cause instanceof ApiError && cause.status === 409
      && cause.detail && typeof cause.detail === "object" && !Array.isArray(cause.detail)) {
    const detail = cause.detail as Record<string, unknown>;
    if (Array.isArray(detail.differences)) {
      fifoDifferences.value = detail.differences as Array<Record<string, any>>;
      fifoDifferencesTruncated.value = detail.truncated === true;
      error.value = typeof detail.message === "string" ? detail.message : cause.message;
      return;
    }
  }
  error.value = cause instanceof Error ? cause.message : String(cause);
}

async function loadReview(): Promise<void> {
  const id = runId.value.trim();
  if (!id) {
    ElMessage.warning("请输入回测运行 ID");
    return;
  }
  loading.value = true;
  error.value = "";
  fifoDifferences.value = [];
  fifoDifferencesTruncated.value = false;
  review.value = null;
  try {
    review.value = await fetchStrategyBacktestReview(id);
  } catch (cause) {
    captureReviewError(cause);
  } finally {
    loading.value = false;
  }
}

async function generateReview(): Promise<void> {
  const id = runId.value.trim();
  if (!id) {
    ElMessage.warning("请输入回测运行 ID");
    return;
  }
  generating.value = true;
  error.value = "";
  review.value = null;
  fifoDifferences.value = [];
  fifoDifferencesTruncated.value = false;
  try {
    review.value = await createStrategyBacktestReview(id);
    ElMessage.success("V2 原生复盘报告已生成并持久化");
  } catch (cause) {
    captureReviewError(cause);
  } finally {
    generating.value = false;
  }
}

watch(() => props.initialRunId, (value) => {
  if (!value) return;
  runId.value = value;
  void loadReview();
}, { immediate: true });
</script>

<template>
  <section class="native-review-workspace">
    <div class="review-toolbar">
      <div>
        <h3>V2 原生交易复盘</h3>
        <p>按回测运行 ID 读取或生成持久化复盘；逐笔交易可打开同一 run/snapshot 的持久化 K 线回放，不回退到实时行情。</p>
      </div>
      <div class="review-run-actions">
        <el-input v-model="runId" clearable placeholder="输入回测运行 ID" />
        <el-button :loading="loading" :disabled="!runId.trim() || busy" @click="loadReview">读取复盘</el-button>
        <el-button type="primary" :loading="generating" :disabled="!runId.trim() || busy" @click="generateReview">生成复盘</el-button>
      </div>
    </div>
    <el-alert type="info" :closable="false" show-icon
      title="仅接受已完成或已阻断且具有正式报告的运行。成交 ID、账户账本、逐 Bar 决策证据或 FIFO 重建不一致时，服务端会阻断并返回差异，不会生成虚假报告。" />
    <el-alert v-if="error && fifoDifferences.length" type="error" :closable="false" show-icon
      title="FIFO 重建未通过：复盘报告未生成。请先核对以下账户成交、FIFO lot 与行情字段差异。" />
    <el-table v-if="fifoDifferences.length" :data="fifoDifferences" size="small" stripe max-height="420">
      <el-table-column prop="scope" label="差异范围" width="150" />
      <el-table-column prop="code" label="标的" width="100" />
      <el-table-column prop="trade_id" label="交易回合 ID" min-width="160" />
      <el-table-column prop="entry_fill_id" label="买入成交 ID" min-width="170" />
      <el-table-column prop="exit_fill_id" label="卖出成交 ID" min-width="170" />
      <el-table-column prop="field" label="差异字段" width="180" />
      <el-table-column label="报告值" min-width="170" show-overflow-tooltip><template #default="{ row }">{{ displayDifferenceValue(row.expected) }}</template></el-table-column>
      <el-table-column label="账户重建值" min-width="170" show-overflow-tooltip><template #default="{ row }">{{ displayDifferenceValue(row.actual) }}</template></el-table-column>
    </el-table>
    <el-alert v-if="fifoDifferencesTruncated" type="warning" :closable="false"
      title="差异超过接口返回上限，当前仅展示前200项；不能据此判断剩余差异已解决。" />
    <el-alert v-else-if="error && !fifoDifferences.length" type="warning" :closable="false" show-icon :title="error" />
    <el-skeleton v-if="loading || generating" :rows="5" animated />
    <template v-else-if="review">
      <el-descriptions :column="3" border size="small">
        <el-descriptions-item label="复盘报告 ID">{{ review.report_id }}</el-descriptions-item>
        <el-descriptions-item label="运行 ID">{{ review.run_id }}</el-descriptions-item>
        <el-descriptions-item label="快照 ID">{{ review.snapshot_id }}</el-descriptions-item>
        <el-descriptions-item label="生成时间">{{ review.generated_at }}</el-descriptions-item>
        <el-descriptions-item label="报告来源">{{ review.source }}</el-descriptions-item>
        <el-descriptions-item label="报告 Hash">{{ review.report_hash }}</el-descriptions-item>
      </el-descriptions>
      <div class="review-metrics">
        <div><span>已平仓 FIFO lot</span><b>{{ metadata.closed_trade_count ?? trades.length }}</b></div>
        <div><span>未平仓 lot</span><b>{{ metadata.open_lot_count ?? openLots.length }}</b></div>
        <div><span>已实现亏损</span><b>{{ metadata.realized_loss_count ?? "—" }}</b></div>
        <div><span>阻断买入决策</span><b>{{ metadata.blocked_buy_count ?? "—" }}</b></div>
        <div><span>未完成卖出委托</span><b>{{ metadata.unfilled_sell_count ?? "—" }}</b></div>
        <div><span>MFE/MAE 覆盖</span><b>{{ metadata.mfe_mae_covered_trade_count ?? 0 }}/{{ metadata.closed_trade_count ?? trades.length }}</b></div>
      </div>
      <el-alert :type="metadata.mfe_mae_available ? 'success' : 'warning'" :closable="false"
        :title="metadata.mfe_mae_available ? '本次复盘的 MFE/MAE 覆盖完整' : 'MFE/MAE 未达到全量覆盖；逐笔缺失值保持未知，不按零处理'" />
      <el-tabs v-model="detailTab" class="review-detail-tabs">
        <el-tab-pane label="逐笔 FIFO 交易" name="trades">
          <el-table :data="trades" size="small" stripe max-height="420">
            <el-table-column label="转债" width="130">
              <template #default="{ row }">
                <el-button link type="primary" @click="openSymbolChart(row)">{{ row.code }}</el-button>
              </template>
            </el-table-column>
            <el-table-column prop="entry_at" label="开仓时间" min-width="165" />
            <el-table-column prop="exit_at" label="平仓时间" min-width="165" />
            <el-table-column prop="quantity" label="数量" width="75" />
            <el-table-column prop="entry_fill_id" label="买入成交 ID" min-width="180" show-overflow-tooltip />
            <el-table-column prop="exit_fill_id" label="卖出成交 ID" min-width="180" show-overflow-tooltip />
            <el-table-column label="净盈亏" width="105" align="right">
              <template #default="{ row }"><span :class="Number(row.pnl) >= 0 ? 'positive' : 'negative'">{{ Number(row.pnl).toFixed(2) }}</span></template>
            </el-table-column>
            <el-table-column label="MFE" width="90" align="right"><template #default="{ row }">{{ percent(row.max_favorable_excursion_pct) }}</template></el-table-column>
            <el-table-column label="MAE" width="90" align="right"><template #default="{ row }">{{ percent(row.max_adverse_excursion_pct) }}</template></el-table-column>
            <el-table-column prop="excursion_coverage" label="行情覆盖" min-width="180" />
            <el-table-column prop="excursion_bar_count" label="持仓区间Bar" width="105" />
          </el-table>
          <el-empty v-if="!trades.length" description="本次运行没有已平仓 FIFO lot" :image-size="60" />
        </el-tab-pane>
        <el-tab-pane label="未平仓批次" name="openLots">
          <el-table :data="openLots" size="small" stripe>
            <el-table-column prop="symbol" label="转债" width="110" />
            <el-table-column prop="entry_fill_id" label="开仓成交 ID" min-width="190" />
            <el-table-column prop="entry_at" label="开仓时间" min-width="170" />
            <el-table-column prop="remaining_quantity" label="剩余数量" width="100" />
            <el-table-column prop="entry_price_with_allocated_fee" label="含分摊费用成本" width="140" />
            <el-table-column prop="holding_bar_count_as_of" label="持有Bar数" width="100" />
          </el-table>
          <el-empty v-if="!openLots.length" description="本次运行没有未平仓批次" :image-size="60" />
        </el-tab-pane>
        <el-tab-pane label="问题发现" name="findings">
          <el-table :data="findings" size="small" stripe>
            <el-table-column prop="category" label="问题类型" width="160" />
            <el-table-column prop="severity" label="级别" width="90" />
            <el-table-column prop="summary" label="说明" min-width="260" />
            <el-table-column label="归因状态" width="110"><template #default="{ row }">{{ row.attributed ? "已归因" : "未归因" }}</template></el-table-column>
            <el-table-column label="证据数量" width="100"><template #default="{ row }">{{ row.evidence?.length || 0 }}</template></el-table-column>
            <el-table-column type="expand">
              <template #default="{ row }">
                <el-table :data="row.evidence || []" size="small">
                  <el-table-column prop="evidence_id" label="证据 ID" min-width="210" />
                  <el-table-column prop="source_kind" label="来源类型" width="140" />
                  <el-table-column prop="source_id" label="来源 ID" min-width="170" />
                  <el-table-column prop="scope" label="证据时态" width="130" />
                  <el-table-column prop="payload_hash" label="Payload Hash" min-width="210" />
                </el-table>
              </template>
            </el-table-column>
          </el-table>
          <el-empty v-if="!findings.length" description="本次复盘没有问题发现；这不等于策略收益已验证" :image-size="60" />
        </el-tab-pane>
        <el-tab-pane label="指标口径" name="metrics">
          <el-table :data="metricDefinitions" size="small" stripe>
            <el-table-column prop="metric_id" label="指标" width="190" />
            <el-table-column prop="formula" label="计算公式" min-width="260" />
            <el-table-column prop="observation_window" label="观察区间" min-width="220" />
            <el-table-column prop="price_basis" label="价格口径" min-width="220" />
            <el-table-column label="使用未来数据" width="120"><template #default="{ row }">{{ row.uses_future_data ? "是（事后）" : "否" }}</template></el-table-column>
            <el-table-column label="包含成本" width="100"><template #default="{ row }">{{ row.includes_costs ? "是" : "否" }}</template></el-table-column>
          </el-table>
        </el-tab-pane>
        <el-tab-pane label="券商成交对账" name="broker">
          <ExternalBrokerReconciliationPanel
            :run-id="review.run_id"
            :timeframe="metadata.timeframe || metadata.trade_reconstruction?.timeframe || '5m'"
          />
        </el-tab-pane>
        <el-tab-pane label="策略版本与决策证据" name="evidence">
          <h4>固定策略版本</h4>
          <el-table :data="strategyBindings" size="small">
            <el-table-column prop="kind" label="策略类型" width="120" />
            <el-table-column prop="asset_id" label="资产 ID" min-width="190" />
            <el-table-column prop="version" label="版本" width="80" />
            <el-table-column prop="content_hash" label="内容 Hash" min-width="220" />
          </el-table>
          <h4>逐 Bar 决策证据 Manifest</h4>
          <el-table :data="decisionManifest" size="small" stripe max-height="380">
            <el-table-column prop="bar_timestamp" label="Bar 时间" min-width="170" />
            <el-table-column prop="symbol" label="标的" width="100" />
            <el-table-column prop="timeframe" label="周期" width="80" />
            <el-table-column prop="signal" label="信号" width="90" />
            <el-table-column prop="reason_code" label="原因码" min-width="170" />
            <el-table-column prop="evidence_id" label="证据 ID" min-width="210" />
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </template>
    <el-empty v-else-if="!loading && !generating && !error"
      description="输入已完成或已阻断的 V2 回测运行 ID，读取已有报告或生成原生逐笔复盘" :image-size="70" />
  </section>
</template>

<style scoped>
.native-review-workspace { display:flex; flex-direction:column; gap:14px; min-width:0; }
.review-toolbar { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; flex-wrap:wrap; }
.review-toolbar h3 { margin:0 0 5px; font-size:16px; }
.review-toolbar p { margin:0; color:var(--el-text-color-secondary); font-size:12px; line-height:1.6; }
.review-run-actions { display:flex; align-items:center; gap:8px; min-width:min(620px,100%); }
.review-run-actions .el-input { max-width:280px; }
.review-metrics { display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:9px; }
.review-metrics>div { display:flex; flex-direction:column; gap:7px; min-width:0; padding:12px; border:1px solid var(--el-border-color-lighter); border-radius:8px; }
.review-metrics span { color:var(--el-text-color-secondary); font-size:11px; }
.review-metrics b { font-size:18px; font-variant-numeric:tabular-nums; }
.review-detail-tabs { min-width:0; }
.review-detail-tabs :deep(.el-tabs__content) { padding-top:12px; }
.positive { color:var(--el-color-danger); font-variant-numeric:tabular-nums; }
.negative { color:var(--el-color-success); font-variant-numeric:tabular-nums; }
@media(max-width:1100px){.review-metrics{grid-template-columns:repeat(3,minmax(0,1fr));}}
@media(max-width:760px){.review-toolbar{flex-direction:column}.review-run-actions{min-width:0;width:100%;flex-wrap:wrap}.review-run-actions .el-input{max-width:none;width:100%}.review-metrics{grid-template-columns:repeat(2,minmax(0,1fr));}}
</style>
