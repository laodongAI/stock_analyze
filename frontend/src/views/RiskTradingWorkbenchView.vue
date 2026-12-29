<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import AllMarketBondScanner from "@/components/AllMarketBondScanner.vue";
import RiskAdvisorView from "@/views/RiskAdvisorView.vue";
import RiskAdmissionLabView from "@/views/RiskAdmissionLabView.vue";

const route = useRoute();
const router = useRouter();
type WorkspaceTab = "market" | "exit" | "admission";
const activeTab = ref<WorkspaceTab>((["market","exit","admission"].includes(String(route.query.tab))
  ? String(route.query.tab) : "market") as WorkspaceTab);
const tabTitle = computed(() => ({
  market: "全市场蓄势与起爆",
  exit: "持仓退出与风险保护",
  admission: "准入门禁与证据诊断",
}[activeTab.value]));
function selectTab(value: string) {
  if (value !== "market" && value !== "exit" && value !== "admission") return;
  activeTab.value = value;
  void router.replace({ path: "/risk", query: value === "market" ? {} : { tab: value } });
}
watch(() => route.query.tab, value => {
  const next = String(value || "market");
  if (next === "market" || next === "exit" || next === "admission") activeTab.value = next;
});
</script>

<template>
  <main class="risk-workbench">
    <header class="workbench-head">
      <div>
        <div class="eyebrow">STOCK ANALYZE / CONVERTIBLE BOND RISK DESK</div>
        <h1>可转债实时监控与风控工作台</h1>
        <p>全市场发现机会，持仓独立保护；信号必须有行情时间、规则依据和失效状态。</p>
      </div>
      <div class="safety-state"><i></i><span>SHADOW / READ ONLY</span><b>实盘执行关闭</b></div>
    </header>

    <section class="workbench-notice">
      <strong>当前阶段：前端工作区重构</strong>
      <span>现有扫描接口尚不是后台实时扫描服务；页面不会把快照候选显示为已确认蓄势或起爆信号。</span>
    </section>

    <nav class="workspace-nav" aria-label="风控工作区">
      <button :class="{active: activeTab === 'market'}" @click="selectTab('market')">
        <span class="nav-index">01</span><b>全市场蓄势池</b><small>基础过滤 · 5m / 15m</small>
      </button>
      <button :class="{active: activeTab === 'exit'}" @click="selectTab('exit')">
        <span class="nav-index">02</span><b>持仓退出预警</b><small>止损 · 止盈 · 下跌保护</small>
      </button>
      <button :class="{active: activeTab === 'admission'}" @click="selectTab('admission')">
        <span class="nav-index">03</span><b>准入与证据诊断</b><small>数据质量 · 规则门禁</small>
      </button>
    </nav>

    <section class="workspace-content">
      <header class="content-head">
        <div><span>ACTIVE WORKSPACE</span><h2>{{ tabTitle }}</h2></div>
        <span class="readonly-tag">只读观察 · 不自动下单</span>
      </header>

      <div v-if="activeTab === 'market'" class="market-workspace">
        <div class="market-intro">
          <div><b>发现机会，不提前埋单</b><p>先基础排雷，再识别蓄势；只有满足起爆条件并完成收盘确认，才形成右侧预警。</p></div>
          <div class="stage-flow"><span>基础过滤</span><i>→</i><span>蓄势观察</span><i>→</i><span>起爆确认</span></div>
        </div>
        <AllMarketBondScanner />
        <div class="criteria-grid">
          <article><b>基础过滤</b><p>价格区间、成交额、剩余规模、强赎公告、正股停牌/跌停、溢价率和高风险妖债分层。</p><small>后端规则与逐券排除原因待接入</small></article>
          <article><b>蓄势条件</b><p>24–48 根 5m Bar；振幅收敛、MA5/10/20 粘合、缩量、归一化 MACD、低位 KDJ、BIAS 收敛。</p><small>指标逐项证据与状态机待接入</small></article>
          <article><b>起爆条件</b><p>放量、平台突破、均线发散、MACD、KDJ、正股同步；至少 4 项并满足联动型强制条件。</p><small>信号去重、冷却和假突破撤销待接入</small></article>
        </div>
      </div>

      <div v-else-if="activeTab === 'exit'" class="exit-workspace">
        <div class="exit-priority">
          <b>持仓风险优先于新增机会</b>
          <span>退出信号独立于买入策略；数据缺失或过期必须显示 UNKNOWN，不得静默显示正常。</span>
        </div>
        <RiskAdvisorView />
      </div>

      <div v-else class="admission-workspace">
        <RiskAdmissionLabView />
      </div>
    </section>
    <footer class="workbench-foot">
      安全边界：feature_evaluation_wired=false · live_signal_eligible=false · execution_authorized=false · order_submission=false
    </footer>
  </main>
</template>

<style scoped>
.risk-workbench{min-width:0;padding:16px 18px 28px;color:var(--el-text-color-regular)}
.workbench-head{display:flex;justify-content:space-between;align-items:center;gap:18px;margin:0 0 14px}
.eyebrow{font-size:10px;letter-spacing:.16em;color:#8295b5;font-weight:700}
h1{margin:5px 0;font-size:23px;color:var(--el-text-color-primary)}
.workbench-head p{margin:0;font-size:12px;color:var(--el-text-color-secondary)}
.safety-state{display:flex;align-items:center;gap:9px;padding:9px 12px;border:1px solid var(--el-border-color);border-radius:7px;font-size:10px;white-space:nowrap}
.safety-state i{width:7px;height:7px;border-radius:50%;background:#d7a34b;box-shadow:0 0 8px #d7a34b88}
.safety-state b{padding-left:9px;border-left:1px solid var(--el-border-color);color:#d7a34b}
.workbench-notice{display:flex;flex-wrap:wrap;gap:8px 14px;padding:10px 13px;margin-bottom:12px;border:1px solid #735b31;background:#49371c44;border-radius:7px;font-size:11px}
.workbench-notice strong{color:#e2bd79}.workbench-notice span{color:var(--el-text-color-secondary)}
.workspace-nav{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-bottom:12px}
.workspace-nav button{display:grid;grid-template-columns:28px 1fr;grid-template-rows:auto auto;align-items:center;column-gap:8px;text-align:left;padding:11px 13px;border:1px solid var(--el-border-color);border-radius:7px;background:var(--el-bg-color);color:var(--el-text-color-regular);cursor:pointer}
.workspace-nav button.active{border-color:#5687c8;background:linear-gradient(110deg,#25466a55,transparent)}
.nav-index{grid-row:1/3;font-size:11px;color:#73a7ff;font-weight:700}
.workspace-nav b{font-size:12px;color:var(--el-text-color-primary)}
.workspace-nav small{font-size:10px;color:var(--el-text-color-secondary);margin-top:3px}
.workspace-content{min-width:0;border:1px solid var(--el-border-color);border-radius:8px;background:var(--el-bg-color);padding:13px;box-shadow:0 8px 24px #0002}
.content-head{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid var(--el-border-color)}
.content-head>div>span{font-size:9px;letter-spacing:.13em;color:#8295b5}.content-head h2{margin:3px 0 0;font-size:15px;color:var(--el-text-color-primary)}
.readonly-tag{font-size:10px;color:#d7a34b;border:1px solid #735b31;padding:5px 8px;border-radius:5px}
.market-intro{display:flex;justify-content:space-between;align-items:center;gap:14px;margin-bottom:12px}
.market-intro b,.exit-priority b{font-size:13px;color:var(--el-text-color-primary)}
.market-intro p{margin:4px 0 0;font-size:11px;color:var(--el-text-color-secondary)}
.stage-flow{display:flex;align-items:center;gap:8px;white-space:nowrap;font-size:10px}
.stage-flow span{padding:6px 8px;border:1px solid var(--el-border-color);border-radius:5px}.stage-flow i{font-style:normal;color:#73a7ff}
.criteria-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-top:12px}
.criteria-grid article{padding:10px;border:1px solid var(--el-border-color);border-radius:6px;background:var(--el-fill-color-light)}
.criteria-grid b{font-size:11px;color:var(--el-text-color-primary)}
.criteria-grid p{min-height:54px;margin:6px 0;font-size:10px;line-height:1.55;color:var(--el-text-color-secondary)}
.criteria-grid small{font-size:9px;color:#d7a34b}
.exit-priority{display:flex;justify-content:space-between;gap:12px;align-items:center;margin-bottom:10px;padding:9px 11px;border:1px solid #76534b;background:#5b302633;border-radius:6px}
.exit-priority span{font-size:10px;color:var(--el-text-color-secondary)}
.admission-workspace{min-width:0}.admission-workspace :deep(.admission-lab){padding:0}
.workbench-foot{margin-top:10px;font-size:9px;color:var(--el-text-color-secondary);line-height:1.6}
@media(max-width:900px){.market-intro{align-items:flex-start;flex-direction:column}.criteria-grid{grid-template-columns:1fr}.criteria-grid p{min-height:0}}
@media(max-width:680px){.risk-workbench{padding:12px 9px 22px}.workbench-head{align-items:flex-start;flex-direction:column}.workspace-nav{grid-template-columns:1fr}.exit-priority{align-items:flex-start;flex-direction:column}.stage-flow{flex-wrap:wrap}}
</style>
