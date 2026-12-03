<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import StrategyRegressionPanel from "@/components/strategy/StrategyRegressionPanel.vue";

const strategies = ref<any[]>([]);
const bonds = ref<any[]>([]);
const loading = ref(false);
const loadError = ref("");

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
.guide-card { display:flex; flex-direction:column; gap:12px; }
.guide-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; }
.guide-grid > div { display:flex; flex-direction:column; gap:6px; padding:10px; background:var(--el-fill-color-lighter); border-radius:6px; min-width:0; }
.guide-grid b { font-size:13px; color:var(--el-text-color-primary); }
.guide-grid span { font-size:12px; line-height:1.6; color:var(--el-text-color-secondary); }
@media (max-width:900px) { .guide-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media (max-width:560px) { .guide-grid { grid-template-columns:1fr; } }
</style>
