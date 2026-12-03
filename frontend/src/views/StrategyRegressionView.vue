<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import StrategyRegressionPanel from "@/components/strategy/StrategyRegressionPanel.vue";

const strategies = ref<any[]>([]);
const bonds = ref<any[]>([]);
const loading = ref(false);
const loadError = ref("");
const compareLoading = ref(false);
const compareResult = ref<any>(null);
const compareCash = ref(100000);
const maxPositions = ref(5);

async function runStrategyComparison() {
  if (compareLoading.value) return;
  compareLoading.value = true;
  compareResult.value = null;
  try {
    compareResult.value = await apiPost<any>("/api/strategy/fusion/research/compare", {
      cash: compareCash.value, max_positions: maxPositions.value,
      max_position_pct: 0.2, max_total_exposure: 0.95,
    });
    if (!compareResult.value?.runs?.length) {
      ElMessage.warning("没有策略完成有效组合回归，请检查候选池和分钟线覆盖");
    } else {
      ElMessage.success("多策略横向回归完成：" + compareResult.value.runs.length + " 套策略");
    }
  } catch (error) {
    ElMessage.error((error as Error).message || "多策略横向回归失败");
  } finally { compareLoading.value = false; }
}

async function loadWorkspace() {
  loading.value = true;
  try { await apiPost<any>("/api/strategy/fusion/research-presets/ensure", {}); }
  catch (error) { ElMessage.warning("内置策略模板初始化失败：" + ((error as Error).message || "未知错误")); }
  const results = await Promise.allSettled([
    apiGet<any>("/api/strategy/fusion/definitions/versions?limit=1000"),
    apiGet<any>("/api/bonds?page=1&page_size=600"),
  ]);
  if (results[0].status === "fulfilled") {
    const payload = results[0].value;
    strategies.value = payload?.definitions || payload?.strategies || [];
  } else {
    strategies.value = [];
  }
  if (results[1].status === "fulfilled") {
    bonds.value = results[1].value?.rows || [];
  } else {
    bonds.value = [];
  }
  const errors = [];
  if (results[0].status === "rejected") errors.push("策略版本");
  if (results[1].status === "rejected") errors.push("可转债列表");
  loadError.value = errors.length ? "加载失败：" + errors.join("、") + "。请检查服务状态后重试。" : "";
  loading.value = false;
  if (loadError.value) ElMessage.warning(loadError.value);
}

onMounted(() => { void loadWorkspace(); });
</script>

<template>
  <div class="validation-page">
    <header class="page-header">
      <div>
        <h2>历史策略回归</h2>
        <p>系统内置5套可转债研究策略，自动初始化并固定策略ID/版本；逐一回归比较收益、回撤、交易质量和决策依据。</p>
      </div>
      <el-button :loading="loading" @click="loadWorkspace">刷新策略版本与标的</el-button>
    </header>

    <el-alert v-if="loadError" type="warning" :closable="false" show-icon :title="loadError" />

    <section class="workflow">
      <div class="workflow-step active"><b>01 选择策略</b><span>固定策略ID和版本</span></div>
      <div class="workflow-arrow">→</div>
      <div class="workflow-step"><b>02 设置区间</b><span>指定历史数据范围和资金</span></div>
      <div class="workflow-arrow">→</div>
      <div class="workflow-step"><b>03 执行回归</b><span>逐Bar决策与下一Bar撮合</span></div>
      <div class="workflow-arrow">→</div>
      <div class="workflow-step"><b>04 检查结果</b><span>收益、回撤和逐笔原因</span></div>
    </section>

    <el-card shadow="never" class="compare-card">
      <template #header>
        <div class="compare-head">
          <div><b>多选股 × 多交易策略横向实验</b>
            <p>系统自动从全市场生成候选，再由5套不同选股权重分别选出10只；每套交易策略独立使用相同初始资金、风险上限和成交成本。</p>
          </div>
          <el-button type="primary" :loading="compareLoading" @click="runStrategyComparison">运行5套策略对照实验</el-button>
        </div>
      </template>
      <div class="compare-controls">
        <span>每套策略初始资金</span>
        <el-input-number v-model="compareCash" :min="10000" :max="10000000" :step="10000" />
        <span>最大同时持仓</span>
        <el-input-number v-model="maxPositions" :min="1" :max="10" />
        <span class="hint">每套策略独立资金，不共享账户</span>
      </div>
      <el-alert type="info" :closable="false" show-icon
        title="本实验使用同一份当前候选快照，按不同选股权重生成各自10只标的，再用相同历史分钟线和成交模型回放。当前不是历史时点动态选股，仍需补充历史股票池快照后才能消除幸存者偏差。" />
      <template v-if="compareResult">
        <div class="compare-meta">候选数 {{ compareResult.candidate_count }} · 完成 {{ compareResult.runs?.length || 0 }} 套 · 未完成 {{ compareResult.failures?.length || 0 }} 套</div>
        <el-table :data="compareResult.runs || []" size="small" stripe>
          <el-table-column prop="rank" label="排名" width="65" />
          <el-table-column prop="strategy_name" label="选股/交易策略" min-width="160" />
          <el-table-column label="样本可信度" width="170"><template #default="{ row }"><el-tag :type="row.rank_eligible ? 'success' : 'warning'">{{ row.sample_status }}</el-tag></template></el-table-column>
          <el-table-column label="选中转债" min-width="190">
            <template #default="{ row }">{{ (row.selected_codes || []).join("、") }}</template>
          </el-table-column>
          <el-table-column label="区间收益" width="100">
            <template #default="{ row }">
              <b :class="Number(row.metrics?.total_return) >= 0 ? 'up' : 'down'">{{ (Number(row.metrics?.total_return || 0) * 100).toFixed(2) }}%</b>
            </template>
          </el-table-column>
          <el-table-column label="最大回撤" width="100">
            <template #default="{ row }">{{ (Number(row.metrics?.max_drawdown || 0) * 100).toFixed(2) }}%</template>
          </el-table-column>
          <el-table-column label="胜率" width="85">
            <template #default="{ row }">{{ (Number(row.metrics?.win_rate || 0) * 100).toFixed(1) }}%</template>
          </el-table-column>
          <el-table-column label="平仓笔数" width="90">
            <template #default="{ row }">{{ row.metrics?.closed_trades ?? 0 }}</template>
          </el-table-column>
          <el-table-column label="期末权益" width="110">
            <template #default="{ row }">{{ Number(row.metrics?.final_equity || 0).toLocaleString("zh-CN", { maximumFractionDigits: 0 }) }}</template>
          </el-table-column>
        </el-table>
        <el-collapse>
          <el-collapse-item v-for="run in compareResult.runs || []" :key="run.strategy_id" :title="run.strategy_name + ' · ' + run.strategy_id + '@V' + run.strategy_version + ' · 选中 ' + (run.selected_codes || []).length + ' 只'">
            <div class="hint">交易数 {{ run.metrics?.closed_trades ?? 0 }} · 成交模型 {{ run.metrics?.execution_model || '统一BOND_COST模型' }}</div>
            <el-table :data="run.trades || []" size="small" max-height="220">
              <el-table-column prop="code" label="转债" width="90" />
              <el-table-column prop="entry_time" label="买入时间" min-width="150" />
              <el-table-column prop="exit_time" label="卖出时间" min-width="150" />
              <el-table-column prop="pnl" label="盈亏" width="100" />
            </el-table>
          </el-collapse-item>
        </el-collapse>
        <el-alert v-if="compareResult.caveat" type="warning" :closable="false" :title="compareResult.caveat" />
        <el-alert v-for="failure in compareResult.failures || []" :key="failure.strategy_id" type="warning" :closable="false"
          :title="failure.strategy_id + '：' + failure.reason" />
      </template>
    </el-card>

    <StrategyRegressionPanel :strategies="strategies" :bonds="bonds" />

    <el-card shadow="never" class="guide-card">
      <template #header><b>结果应该怎样判断</b></template>
      <div class="guide-grid">
        <div><b>收益率</b><span>看扣除模拟费用后的区间收益，不只看单笔盈利。</span></div>
        <div><b>最大回撤</b><span>判断策略在连续不利行情下的资金承受能力。</span></div>
        <div><b>胜率与盈亏比</b><span>联合判断交易质量，不能单独用胜率评价策略。</span></div>
        <div><b>样本外验证</b><span>本页是单次历史回归；正式评估还必须通过滚动样本外、成本压力和市场状态验证。</span></div>
      </div>
      <el-alert type="warning" :closable="false" show-icon
        title="内置策略模板只负责提供可复现的研究起点，不代表已经证明盈利。每套策略必须在相同标的、区间、资金、费用和成交规则下对照；通过样本外和人工审批后才可进入自动模拟。" />
    </el-card>
  </div>
</template>

<style scoped>
.validation-page { display:flex; flex-direction:column; gap:14px; padding:4px 0 24px; }
.page-header { display:flex; align-items:flex-start; justify-content:space-between; gap:14px; flex-wrap:wrap; }
.page-header h2 { margin:0 0 6px; font-size:19px; color:var(--el-text-color-primary); }
.page-header p { margin:0; color:var(--el-text-color-secondary); font-size:13px; }
.workflow { display:flex; align-items:center; gap:10px; flex-wrap:wrap; padding:12px 14px; border:1px solid var(--el-border-color-lighter); border-radius:8px; background:var(--el-bg-color); }
.workflow-step { display:flex; flex-direction:column; gap:4px; min-width:140px; }
.workflow-step b { font-size:13px; color:var(--el-text-color-primary); }
.workflow-step span { font-size:12px; color:var(--el-text-color-secondary); }
.workflow-step.active b { color:var(--el-color-primary); }
.workflow-arrow { color:var(--el-text-color-placeholder); }
.compare-head { display:flex; align-items:flex-start; justify-content:space-between; gap:12px; flex-wrap:wrap; }
.compare-head p { margin:5px 0 0; color:var(--el-text-color-secondary); font-size:12px; }
.compare-controls { display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin-bottom:12px; font-size:13px; }
.compare-meta { margin:12px 0; color:var(--el-text-color-secondary); font-size:12px; }
.up { color:var(--el-color-success); } .down { color:var(--el-color-danger); }
.compare-card { display:flex; flex-direction:column; gap:12px; }
.guide-card { display:flex; flex-direction:column; gap:12px; }
.guide-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; }
.guide-grid > div { display:flex; flex-direction:column; gap:6px; padding:10px; background:var(--el-fill-color-lighter); border-radius:6px; min-width:0; }
.guide-grid b { font-size:13px; color:var(--el-text-color-primary); }
.guide-grid span { font-size:12px; line-height:1.6; color:var(--el-text-color-secondary); }
@media (max-width:900px) { .guide-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media (max-width:560px) { .guide-grid { grid-template-columns:1fr; } }
</style>
