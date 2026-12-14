<script setup lang="ts">
import WorkflowStageNav from "@/components/strategy-workbench/WorkflowStageNav.vue";
import { computed, onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { fetchResearchExperiments, fetchResearchReport, runResearchComparison, type ResearchExperiment, type ResearchReport, type ResearchComparison } from "@/api/strategyResearch";

const activeTab = ref("experiments");
const experiments = ref<ResearchExperiment[]>([]);
const loading = ref(false);
const error = ref("");
const selectedRunId = ref<number | null>(null);
const report = ref<ResearchReport | null>(null);
const reportLoading = ref(false);
const comparing = ref(false);
const comparison = ref<ResearchComparison | null>(null);
const cash = ref(100000);
const maxPositions = ref(5);
const maxPositionPct = ref(0.2);
const maxExposure = ref(0.95);
const reportText = computed(() => report.value ? JSON.stringify(report.value.report || {}, null, 2) : "");

async function loadExperiments() {
  loading.value = true;
  error.value = "";
  try {
    experiments.value = await fetchResearchExperiments(100);
    if (!selectedRunId.value && experiments.value.length) selectedRunId.value = experiments.value[0].id;
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e);
  } finally {
    loading.value = false;
  }
}
async function openReport(row: ResearchExperiment) {
  selectedRunId.value = row.id;
  activeTab.value = "reports";
  reportLoading.value = true;
  report.value = null;
  try {
    report.value = await fetchResearchReport(row.id);
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : String(e));
  } finally {
    reportLoading.value = false;
  }
}
async function loadSelectedReport() {
  if (!selectedRunId.value) return;
  const row = experiments.value.find(item => item.id === selectedRunId.value);
  if (row) await openReport(row);
}
async function compareExperiments() {
  comparing.value = true;
  comparison.value = null;
  try {
    comparison.value = await runResearchComparison({
      cash: cash.value, max_positions: maxPositions.value,
      max_position_pct: maxPositionPct.value, max_total_exposure: maxExposure.value,
    });
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : String(e));
  } finally {
    comparing.value = false;
  }
}
function pct(value: unknown): string {
  const number = Number(value);
  return Number.isFinite(number) ? (number * 100).toFixed(2) + "%" : "-";
}
onMounted(() => { void loadExperiments(); });
</script>

<template>
  <div class="research-center">
    <header class="page-head">
      <div>
        <h2>策略研究中心</h2>
        <p>把策略资产、历史实验、横向比较和验证报告分开管理。这里的研究结果不自动授予模拟交易权限。</p>
      </div>
      <el-button @click="loadExperiments" :loading="loading">刷新实验记录</el-button>
    </header>
    <WorkflowStageNav active="validate" />
    <el-alert v-if="error" type="error" :closable="false" :title="error" />
    <el-tabs v-model="activeTab" type="border-card">
      <el-tab-pane label="策略定义" name="definitions">
        <el-empty description="策略定义、不可变版本和生命周期统一在策略中心管理">
          <router-link to="/strategy-center"><el-button type="primary">进入策略中心</el-button></router-link>
        </el-empty>
      </el-tab-pane>
      <el-tab-pane label="历史实验" name="experiments">
        <div class="section-head">
          <div><b>历史实验记录</b><p>读取已落库的回测记录；记录缺少完整快照时不会补造报告。</p></div>
          <el-tag effect="plain">{{ experiments.length }} 条</el-tag>
        </div>
        <el-table v-loading="loading" :data="experiments" size="small" stripe @row-click="openReport">
          <el-table-column prop="id" label="实验 ID" width="85" />
          <el-table-column prop="ts" label="执行时间" min-width="155" />
          <el-table-column prop="kind" label="实验类型" width="110" />
          <el-table-column prop="strategy" label="策略" min-width="150" />
          <el-table-column prop="codes" label="标的" min-width="150" show-overflow-tooltip />
          <el-table-column prop="period" label="周期" width="70" />
          <el-table-column label="收益" width="90"><template #default="{ row }">{{ pct(row.total_ret) }}</template></el-table-column>
          <el-table-column label="最大回撤" width="95"><template #default="{ row }">{{ pct(row.max_dd) }}</template></el-table-column>
          <el-table-column prop="trades" label="交易数" width="75" />
          <el-table-column label="报告" width="85"><template #default="{ row }"><el-button link type="primary" @click.stop="openReport(row)">查看</el-button></template></el-table-column>
        </el-table>
      </el-tab-pane>
      <el-tab-pane label="实验比较" name="compare">
        <div class="section-head"><div><b>多策略横向比较</b><p>统一初始资金、持仓数、单券仓位和总敞口；比较接口会返回数据口径与局限说明。</p></div></div>
        <div class="compare-form">
          <label>每策略初始资金<el-input-number v-model="cash" :min="1000" :max="100000000" :step="10000" /></label>
          <label>最大持仓数<el-input-number v-model="maxPositions" :min="1" :max="10" /></label>
          <label>单券仓位上限<el-input-number v-model="maxPositionPct" :min="0.01" :max="1" :step="0.05" :precision="2" /></label>
          <label>总敞口上限<el-input-number v-model="maxExposure" :min="0.01" :max="1" :step="0.05" :precision="2" /></label>
          <el-button type="primary" :loading="comparing" @click="compareExperiments">执行比较实验</el-button>
        </div>
        <el-alert v-if="comparison?.caveat" type="warning" :closable="false" :title="comparison.caveat" />
        <el-table v-if="comparison" :data="comparison.runs" size="small">
          <el-table-column prop="rank" label="排名" width="65" />
          <el-table-column prop="strategy_name" label="策略组合" min-width="160" />
          <el-table-column label="收益" width="95"><template #default="{ row }">{{ pct((row.metrics as Record<string, unknown>)?.total_return) }}</template></el-table-column>
          <el-table-column label="最大回撤" width="95"><template #default="{ row }">{{ pct((row.metrics as Record<string, unknown>)?.max_drawdown) }}</template></el-table-column>
          <el-table-column label="胜率" width="85"><template #default="{ row }">{{ pct((row.metrics as Record<string, unknown>)?.win_rate) }}</template></el-table-column>
          <el-table-column label="平仓数" width="85"><template #default="{ row }">{{ (row.metrics as Record<string, unknown>)?.closed_trades ?? 0 }}</template></el-table-column>
          <el-table-column prop="sample_status" label="样本状态" min-width="150" />
        </el-table>
        <el-empty v-else description="尚未执行比较实验" :image-size="70" />
        <el-alert v-if="comparison?.failures?.length" type="info" :closable="false" :title="'未完成策略：' + comparison.failures.length + ' 项'" />
      </el-tab-pane>
      <el-tab-pane label="验证报告" name="reports">
        <div class="report-toolbar">
          <el-select v-model="selectedRunId" placeholder="选择历史实验" clearable filterable>
            <el-option v-for="item in experiments" :key="item.id" :label="'#' + item.id + ' · ' + item.strategy + ' · ' + item.ts" :value="item.id" />
          </el-select>
          <el-button type="primary" :disabled="!selectedRunId" :loading="reportLoading" @click="loadSelectedReport">读取报告</el-button>
        </div>
        <el-skeleton v-if="reportLoading" :rows="5" animated />
        <template v-else-if="report">
          <el-descriptions :column="3" border size="small">
            <el-descriptions-item label="实验 ID">{{ report.id }}</el-descriptions-item>
            <el-descriptions-item label="策略">{{ report.strategy || "-" }}</el-descriptions-item>
            <el-descriptions-item label="执行时间">{{ report.ts }}</el-descriptions-item>
            <el-descriptions-item label="收益">{{ pct(report.total_ret) }}</el-descriptions-item>
            <el-descriptions-item label="最大回撤">{{ pct(report.max_dd) }}</el-descriptions-item>
            <el-descriptions-item label="交易数">{{ report.trades }}</el-descriptions-item>
          </el-descriptions>
          <el-alert v-if="report.report_integrity === 'invalid_json'" type="error" :closable="false" title="报告快照 JSON 损坏，无法展示详情" />
          <pre>{{ reportText || "该历史实验未保存扩展报告快照。" }}</pre>
        </template>
        <el-empty v-else description="选择一条历史实验，查看其验证报告快照" :image-size="70" />
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<style scoped>
.research-center { display:flex; flex-direction:column; gap:14px; min-width:0; padding-bottom:24px; }
.page-head,.section-head { display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; }
.page-head h2 { margin:0 0 5px; font-size:18px; }
.page-head p,.section-head p { margin:4px 0 0; color:var(--el-text-color-secondary); font-size:12px; line-height:1.6; }
.section-head { margin:8px 0 12px; }
.compare-form { display:flex; align-items:end; flex-wrap:wrap; gap:12px; margin:14px 0; }
.compare-form label { display:flex; flex-direction:column; gap:5px; color:var(--el-text-color-secondary); font-size:12px; }
.report-toolbar { display:flex; gap:10px; margin:12px 0; }
.report-toolbar .el-select { width:min(480px,100%); }
pre { max-height:480px; overflow:auto; white-space:pre-wrap; overflow-wrap:anywhere; padding:12px; background:var(--el-fill-color-light); border-radius:6px; font-size:11px; }
</style>
