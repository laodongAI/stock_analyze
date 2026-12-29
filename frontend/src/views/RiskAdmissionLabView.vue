<script setup lang="ts">
import { computed, ref } from "vue";
import { useRoute } from "vue-router";
import CB5MGateSlot from "@/components/CB5MGateSlot.vue";
import EntryGate15mCard from "@/components/EntryGate15mCard.vue";
import PriceStructure from "@/components/PriceStructure.vue";
const route = useRoute();
const initialCode = computed(() => String(route.query.code || ""));
const chart = ref<InstanceType<typeof PriceStructure>>();
const activeCode = ref(initialCode.value);
function onSignal(code: string) { activeCode.value = code; }
</script>

<template>
  <main class="admission-lab">
    <header class="lab-heading">
      <div><div class="eyebrow">RISK WORKSPACE / SHADOW & RESEARCH</div><h1>准入与门禁实验</h1><p>观察候选信号、门禁证据与盘中结构；不产生交易授权。</p></div>
      <div class="lab-state"><i></i> SHADOW ONLY <b>只读</b></div>
    </header>
    <section class="lab-banner"><strong>实验环境 · 未接入实盘准入</strong><span>缺失证据按 UNKNOWN / PARTIAL 展示；候选状态不构成买入、卖出或委托授权。</span></section>
    <div class="lab-grid">
      <section class="lab-panel">
        <div class="panel-heading"><div><span>01</span><h2>CB5M Shadow 门禁</h2></div><small>两池独立 · 影子观测</small></div>
        <CB5MGateSlot />
      </section>
      <section class="lab-panel">
        <div class="panel-heading"><div><span>02</span><h2>15m 买入准入闸门</h2></div><small>15M_FEATURES · NOT CONNECTED</small></div>
        <EntryGate15mCard />
      </section>
    </div>
    <section class="lab-panel chart-panel">
      <div class="panel-heading"><div><span>03</span><h2>行情图表与做 T 预览</h2></div><small>交易员视角 · 仅作结构分析</small></div>
      <PriceStructure ref="chart" :initial="initialCode" :manual="false" @signal="onSignal" />
      <footer>当前关注：{{ activeCode || "尚未选择标的" }} · 图表信号、支撑阻力及做 T 预览不代表成交事实或执行建议。</footer>
    </section>
  </main>
</template>

<style scoped>
.admission-lab{min-width:0;padding:14px 18px 28px;color:var(--el-text-color-regular)}
.lab-heading{display:flex;align-items:center;justify-content:space-between;gap:16px;margin:2px 0 16px}
.eyebrow{font-size:10px;letter-spacing:.16em;color:#8295b5;font-weight:700}
h1{margin:5px 0;font-size:23px;color:var(--el-text-color-primary)}
.lab-heading p{margin:0;color:var(--el-text-color-secondary);font-size:12px}
.lab-state{display:flex;align-items:center;gap:8px;padding:8px 12px;border:1px solid var(--el-border-color);border-radius:6px;font-size:11px}
.lab-state i{width:7px;height:7px;border-radius:50%;background:#e0b45f;box-shadow:0 0 8px #e0b45f88}
.lab-state b{padding-left:8px;border-left:1px solid var(--el-border-color);color:#e0b45f}
.lab-banner{display:flex;flex-wrap:wrap;gap:8px 16px;padding:10px 14px;margin-bottom:14px;border:1px solid #71572d;background:#49371c55;border-radius:6px;font-size:12px}
.lab-banner strong{color:#e4bc70}.lab-banner span{color:#b8bdc9}
.lab-grid{display:grid;grid-template-columns:minmax(300px,.9fr) minmax(420px,1.35fr);gap:12px;align-items:start}
.lab-panel{min-width:0;padding:14px;border:1px solid var(--el-border-color);border-radius:8px;background:var(--el-bg-color);box-shadow:0 8px 24px #0002}
.panel-heading{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px}
.panel-heading>div{display:flex;align-items:center;gap:9px}.panel-heading>div>span{font-size:10px;color:#73a7ff;font-weight:700}
h2{margin:0;font-size:14px;color:var(--el-text-color-primary)}.panel-heading small{font-size:10px;color:var(--el-text-color-secondary)}
.lab-panel :deep(.cb5m-gate-slot){margin:0;padding:0;border:0;background:transparent}
.chart-panel{margin-top:12px}.chart-panel footer{margin-top:12px;color:var(--el-text-color-secondary);font-size:11px}
@media(max-width:1050px){.lab-grid{grid-template-columns:1fr}}
@media(max-width:700px){.admission-lab{padding:12px 10px 24px}.lab-heading{align-items:flex-start;flex-direction:column}.panel-heading{align-items:flex-start;flex-direction:column}}
</style>