<script setup lang="ts">
/** 强势扫描与实验复盘：每次运行都可追溯原始输入、评分版本和后续表现。 */
import { computed, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { useRouter } from "vue-router";
import { apiGet, apiPost } from "@/api/http";

interface ScanItem {
  code: string; name: string; stock_code?: string; rank?: number | null;
  eligible: boolean; score?: number | null; data_coverage?: number | null;
  skip_reason?: string | null; result?: Record<string, any>;
  outcome?: Record<string, any>;
}
interface ScanRun {
  run_id: string; as_of: string; started_at: string; finished_at: string;
  status: string; algorithm_version: string; code_revision?: string;
  top_n: number; universe_count: number; scanned_count: number;
  eligible_count: number; selected_count: number;
  summary?: Record<string, any>; items?: ScanItem[];
  feedback?: { code: string; feedback_type: string; notes: string; created_at: string }[];
}
const router = useRouter();
const readiness = ref<Record<string, any> | null>(null);
const runs = ref<ScanRun[]>([]);
const selected = ref<ScanRun | null>(null);
const items = ref<ScanItem[]>([]);
const loading = ref(false);
const scanning = ref(false);
const evaluating = ref(false);
const topN = ref(10);
const selectedRunId = ref("");
const selectedItem = ref<ScanItem | null>(null);
const feedbackType = ref("good_pick");
const feedbackNotes = ref("");
const feedbackSaving = ref(false);
const feedbackLabels: Record<string, string> = {
  good_pick: "选得准确", false_positive: "误选/不应入选",
  missed_candidate: "漏选/应该入选", data_issue: "数据异常", other: "其他意见",
};
const selectedReasons = computed(() => selectedItem.value?.result?.reasons || []);
const selectedFeedback = computed(() => selected.value?.feedback?.filter(
  feedback => feedback.code === selectedItem.value?.code,
) || []);

function openBondKline(code: string) {
  const raw = String(code ?? "").trim().toUpperCase();
  const match = raw.match(/^(?:SH|SZ|BJ)?(\d{1,6})(?:\.(?:SH|SZ|BJ))?$/);
  const normalized = match?.[1]?.padStart(6, "0") || "";
  if (!/^\d{6}$/.test(normalized)) {
    ElMessage.warning("可转债代码无效，无法打开K线图");
    return;
  }
  const href = router.resolve({ name: "detail", query: { code: normalized, period: "15" } }).href;
  window.open(href, "_blank", "noopener,noreferrer");
}
function onRunRowClick(row: ScanRun) { void loadRun(row.run_id); }
function onItemRowClick(row: ScanItem) { selectedItem.value = row; }
const factorRows = computed(() => Object.entries(selectedItem.value?.result?.factors || {})
  .map(([name, value]) => ({ name, value })));
const skippedRows = computed(() => Object.entries(selected.value?.summary?.skipped || {})
  .map(([reason, count]) => ({ reason, count })));

async function loadReadiness() {
  readiness.value = await apiGet("/api/strength-scan/readiness");
}
async function loadRuns() {
  const data = await apiGet<{ items: ScanRun[] }>("/api/strength-scan/runs?limit=50");
  runs.value = data.items || [];
}
async function loadRun(runId: string) {
  const data = await apiGet<ScanRun & { items: ScanItem[] }>(
    `/api/strength-scan/runs/${encodeURIComponent(runId)}`);
  selected.value = data;
  items.value = data.items || [];
  selectedRunId.value = runId;
  selectedItem.value = items.value.find(item => item.rank === 1) || items.value[0] || null;
}
async function runScan() {
  scanning.value = true;
  try {
    const data = await apiGet<ScanRun & { items: ScanItem[] }>(
      `/api/strength-scan?top_n=${topN.value}`);
    await loadRuns();
    await loadRun(data.run_id);
    ElMessage.success(`扫描完成：扫描 ${data.universe_count} 只，入选 ${data.selected_count} 只；完整实验记录已保存`);
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    scanning.value = false;
  }
}
async function evaluateRun() {
  if (!selectedRunId.value) return;
  evaluating.value = true;
  try {
    await apiPost(`/api/strength-scan/runs/${encodeURIComponent(selectedRunId.value)}/evaluate`);
    await loadRun(selectedRunId.value);
    ElMessage.success("已更新信号后的表现评价，历史评分和原始输入未改变");
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    evaluating.value = false;
  }
}
async function saveFeedback() {
  if (!selectedRunId.value || !selectedItem.value) return;
  feedbackSaving.value = true;
  try {
    await apiPost(`/api/strength-scan/runs/${encodeURIComponent(selectedRunId.value)}/feedback`, {
      code: selectedItem.value.code, feedback_type: feedbackType.value, notes: feedbackNotes.value,
    });
    await loadRun(selectedRunId.value);
    feedbackNotes.value = "";
    ElMessage.success("人工反馈已保存，并会包含在实验包导出中");
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    feedbackSaving.value = false;
  }
}
function exportRun() {
  if (!selectedRunId.value) return;
  // 同源 Cookie 鉴权；浏览器直接下载完整 JSON 实验包。
  window.open(`/api/strength-scan/runs/${encodeURIComponent(selectedRunId.value)}/export`, "_blank");
}
function pct(value: unknown) {
  return typeof value === "number" ? `${value.toFixed(2)}%` : "-";
}
function score(value: unknown) {
  return typeof value === "number" ? value.toFixed(2) : "-";
}
onMounted(async () => {
  loading.value = true;
  try {
    await Promise.all([loadReadiness(), loadRuns()]);
    if (runs.value.length) await loadRun(runs.value[0].run_id);
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    loading.value = false;
  }
});
</script>

<template>
  <div class="view-fill strength-scan-view">
    <div class="page-head">
      <div>
        <h3>可转债强势扫描 · 实验复盘</h3>
        <div class="hint">强势硬门槛：转债15分钟MACD柱必须大于0、处于红区；绿区、零轴附近及数据不足均排除。扫描自动保存输入、评分、排除原因和后续走势，可导出实验包。</div>
      </div>
      <div class="actions">
        <el-input-number v-model="topN" :min="1" :max="30" size="small" />
        <el-button type="primary" :loading="scanning" @click="runScan">运行一次扫描并留档</el-button>
        <el-button :loading="loading" @click="loadRuns">刷新历史</el-button>
      </div>
    </div>

    <el-card shadow="never" class="audit-card" v-if="readiness">
      <template #header><b>数据准备度（本地数据库）</b></template>
      <div class="metric-row">
        <span>转债池：{{ readiness.universe?.bonds ?? "-" }}</span>
        <span>正股映射：{{ readiness.universe?.mapped ?? "-" }}</span>
        <span>转债15m：{{ readiness.minute_15m?.bond?.codes ?? "-" }} 只</span>
        <span>正股15m：{{ readiness.minute_15m?.stock?.codes ?? "-" }} 只</span>
        <span>指数日线：{{ readiness.index_daily?.bars ?? "-" }} 条</span>
      </div>
      <div class="hint">{{ readiness.note }}</div>
    </el-card>

    <div class="section-head">
      <b>扫描实验记录</b>
      <span class="hint">点击任一记录可复盘；每次扫描的原始数据与因子结果不可变</span>
    </div>
    <el-table :data="runs" size="small" stripe v-loading="loading" height="210"
              highlight-current-row @row-click="onRunRowClick">
      <el-table-column prop="as_of" label="扫描日期" width="110" />
      <el-table-column prop="started_at" label="运行时间" min-width="165" />
      <el-table-column prop="algorithm_version" label="算法版本" min-width="190" />
      <el-table-column prop="universe_count" label="扫描池" width="80" />
      <el-table-column prop="eligible_count" label="有效候选" width="90" />
      <el-table-column prop="selected_count" label="Top N" width="75" />
      <el-table-column label="状态" width="90">
        <template #default="{ row }">
          <el-tag size="small" :type="row.status === 'completed' ? 'success' : 'danger'">{{ row.status }}</el-tag>
        </template>
      </el-table-column>
    </el-table>

    <template v-if="selected">
      <div class="section-head">
        <b>本次实验详情</b>
        <span class="hint">Run ID：{{ selected.run_id }}</span>
        <span class="hint">版本：{{ selected.algorithm_version }}</span>
        <span class="spacer" />
        <el-button size="small" :loading="evaluating" @click="evaluateRun">更新后续表现评价</el-button>
        <el-button size="small" type="primary" plain @click="exportRun">导出完整实验包 JSON</el-button>
      </div>
      <div class="metric-row summary-row">
        <span>全池 {{ selected.universe_count }}</span>
        <span>有目标日数据 {{ selected.scanned_count }}</span>
        <span>有效评分 {{ selected.eligible_count }}</span>
        <span>入选 {{ selected.selected_count }}</span>
        <span>开始 {{ selected.started_at }}</span>
        <span>结束 {{ selected.finished_at }}</span>
      </div>
      <el-table :data="items" size="small" stripe height="330"
                @row-click="onItemRowClick">
        <el-table-column prop="rank" label="排名" width="65">
          <template #default="{ row }">{{ row.rank || "-" }}</template>
        </el-table-column>
        <el-table-column label="转债代码" width="110"><template #default="{ row }"><el-button link type="primary" @click.stop="openBondKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
        <el-table-column prop="name" label="名称" min-width="120" />
        <el-table-column prop="score" label="综合分" width="85">
          <template #default="{ row }">{{ score(row.score) }}</template>
        </el-table-column>
        <el-table-column label="15m MACD" width="105" align="center">
          <template #default="{ row }"><el-tag size="small" :type="row.result?.macd_zone === 'red' ? 'success' : 'danger'">{{ row.result?.macd_zone === 'red' ? '红区' : row.result?.macd_zone === 'green' ? '绿区' : '未确认' }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="data_coverage" label="数据覆盖" width="90">
          <template #default="{ row }">{{ row.data_coverage == null ? "-" : (row.data_coverage * 100).toFixed(0) + "%" }}</template>
        </el-table-column>
        <el-table-column label="状态/排除原因" min-width="220">
          <template #default="{ row }">
            <el-tag v-if="row.eligible" size="small" type="success">已评分</el-tag>
            <el-tag v-else size="small" type="info">{{ row.skip_reason || "未评分" }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="后续评价" min-width="150">
          <template #default="{ row }">
            <span v-if="row.outcome?.milestones?.['15:00']">
              收盘 {{ pct(row.outcome.milestones['15:00'].return_pct) }}
            </span>
            <span v-else class="hint">{{ row.outcome?.status || "待评价" }}</span>
          </template>
        </el-table-column>
      </el-table>

      <el-card v-if="selectedItem" shadow="never" class="detail-card">
        <template #header>
          <b>{{ selectedItem.name }}（<el-button link type="primary" @click="openBondKline(selectedItem.code)">{{ selectedItem.code }}</el-button>）</b>
          <span class="hint">排名 {{ selectedItem.rank || "-" }} · 综合分 {{ score(selectedItem.score) }}</span>
        </template>
        <div class="detail-grid">
          <div>
            <b>评分因子</b>
            <el-table :data="factorRows" size="small">
              <el-table-column prop="name" label="因子" />
              <el-table-column prop="value" label="得分">
                <template #default="{ row }">{{ score(row.value) }}</template>
              </el-table-column>
            </el-table>
          </div>
          <div>
            <b>入选理由 / 风险</b>
            <ul><li v-for="reason in selectedReasons" :key="reason">{{ reason }}</li></ul>
            <div v-if="selectedItem.result?.signal_rule" class="hint">{{ selectedItem.result.signal_rule }}</div>
            <b>人工反馈</b>
            <div class="feedback-form">
              <el-select v-model="feedbackType" size="small" style="width:180px">
                <el-option v-for="(label, key) in feedbackLabels" :key="key" :label="label" :value="key" />
              </el-select>
              <el-input v-model="feedbackNotes" type="textarea" :rows="2"
                        placeholder="补充你的判断：例如这只债为什么强/为什么不该入选，实际盘中表现如何" />
              <el-button size="small" type="primary" :loading="feedbackSaving" @click="saveFeedback">保存对该标的的反馈</el-button>
            </div>
            <div v-for="(feedback, index) in selectedFeedback"
                 :key="index" class="hint">
              {{ feedbackLabels[feedback.feedback_type] || feedback.feedback_type }}：{{ feedback.notes }}（{{ feedback.created_at }}）
            </div>
            <b>后续走势（不参与原评分）</b>
            <div class="hint">15分钟MACD：{{ selectedItem.result?.macd_zone === "red" ? "红区（强势必要条件）" : selectedItem.result?.macd_zone === "green" ? "绿区（弱势排除）" : "未确认" }} · 柱体 {{ score(selectedItem.result?.macd_hist) }}</div>
            <div class="hint">当日最大有利：{{ pct(selectedItem.outcome?.same_day_max_favorable_pct) }}</div>
            <div class="hint">当日最大不利：{{ pct(selectedItem.outcome?.same_day_max_adverse_pct) }}</div>
            <div class="hint">次日收盘：{{ pct(selectedItem.outcome?.next_session?.return_pct) }}</div>
          </div>
        </div>
      </el-card>

      <el-card v-if="skippedRows.length" shadow="never" class="detail-card">
        <template #header><b>未进入有效候选的原因分布</b></template>
        <el-table :data="skippedRows" size="small">
          <el-table-column prop="reason" label="原因" />
          <el-table-column prop="count" label="数量" width="100" />
        </el-table>
      </el-card>
    </template>
    <el-empty v-else description="暂无扫描实验记录，运行一次扫描后会自动建立完整档案" />
  </div>
</template>

<style scoped>
.strength-scan-view { overflow: auto; padding-bottom: 18px; }
.page-head,.section-head,.actions,.metric-row { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
.page-head { justify-content:space-between; margin-bottom:12px; }
.page-head h3 { margin:0 0 5px; }
.section-head { margin:14px 0 8px; }
.spacer { flex:1; }
.audit-card,.detail-card { margin:10px 0; }
.metric-row { padding:4px 0; font-size:13px; }
.metric-row span { padding-right:10px; }
.summary-row { color:var(--el-text-color-regular); }
.hint { color:var(--el-text-color-secondary); font-size:12px; }
.detail-grid { display:grid; grid-template-columns:minmax(260px,1fr) minmax(260px,1fr); gap:18px; }
.detail-grid ul { padding-left:18px; }
.feedback-form { display:grid; gap:6px; margin:8px 0; }
@media(max-width:900px) { .detail-grid { grid-template-columns:1fr; } }
</style>
