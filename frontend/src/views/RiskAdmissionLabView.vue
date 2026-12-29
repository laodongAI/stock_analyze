<script setup lang="ts">
import {computed,nextTick,ref,watch} from "vue";
import {useRoute} from "vue-router";
import CB5MGateSlot from "@/components/CB5MGateSlot.vue";
import EntryGate15mCard from "@/components/EntryGate15mCard.vue";
import PriceStructure from "@/components/PriceStructure.vue";
import AllMarketBondScanner from "@/components/AllMarketBondScanner.vue";
const route=useRoute(),initialCode=computed(()=>String(route.query.code||""));
const chart=ref<InstanceType<typeof PriceStructure>>(),activeCode=ref(initialCode.value),activePeriod=ref<"5"|"15">("5"),chartExpanded=ref(false);
async function selectCandidate(code:string,period:"5"|"15"){activeCode.value=code;activePeriod.value=period;chartExpanded.value=true;await nextTick();chart.value?.select(code,"bond",false)}
watch(initialCode,async code=>{if(!code)return;activeCode.value=code;chartExpanded.value=true;await nextTick();chart.value?.select(code,"bond",false)},{immediate:true});
</script>
<template><main class="admission-lab">
<header class="lab-heading"><div><div class="eyebrow">RISK WORKSPACE / ALL-MARKET SCANNER</div><h1>准入与门禁实验</h1><p>全市场候选优先；选中标的联动 15m 契约与 K 线。买入仅提供预览，真实委托未授权。</p></div><div class="lab-state"><i></i> SHADOW ONLY <b>只读</b></div></header>
<section class="lab-banner"><strong>影子准入实验 · 全市场候选扫描与过滤</strong><span>缺证不评分；NOT_WIRED / UNKNOWN / PARTIAL 不得解释为审批通过。</span></section>
<section class="lab-panel scanner-panel"><div class="panel-heading"><div><span>03</span><h2>全市场可转债扫描池</h2></div><small>All-Market Bond Scanner · 本地快照</small></div><AllMarketBondScanner @select="selectCandidate"/></section>
 <div class="gate-grid">
<section class="lab-panel gate-panel"><div class="panel-heading"><div><span>01</span><h2>CB5M 风控门禁（影子准入）</h2></div><small>两池隔离 · Shadow only</small></div><CB5MGateSlot/></section>
<section class="lab-panel gate-panel"><div class="panel-heading"><div><span>02</span><h2>15m 买入准入契约成熟度</h2></div><small>15M_FEATURE_GATE_NOT_CONNECTED</small></div><EntryGate15mCard :initial-code="activeCode"/></section>
</div>

<section class="lab-panel chart-panel"><details :open="chartExpanded" @toggle="chartExpanded=($event.target as HTMLDetailsElement).open">
<summary><div><span>04</span><b>交易员视角 · 行情与做 T 预览（折叠）</b><small>{{activeCode?activeCode+" · "+activePeriod+"m 候选联动":"选择扫描标的后展开"}}</small></div><span class="chevron">⌄</span></summary>
<div class="chart-content"><PriceStructure ref="chart" :initial="activeCode" :manual="false"/><footer>图表只用于行情结构观察；候选触发、支撑阻力和做 T 推演不代表成交事实、交易建议或执行授权。</footer></div></details></section>
<footer class="page-foot">扫描只读快照。候选接口未提供冷却状态和正式否决结论时，明确显示“未提供 / 未核验”。四个执行安全开关保持关闭。</footer>
</main></template>
<style scoped>
.admission-lab{min-width:0;padding:14px 18px 26px;color:var(--el-text-color-regular)}.lab-heading{display:flex;align-items:center;justify-content:space-between;gap:16px;margin:2px 0 13px}
.eyebrow{font-size:10px;letter-spacing:.16em;color:#8295b5;font-weight:700}h1{margin:5px 0;font-size:22px;color:var(--el-text-color-primary)}.lab-heading p{margin:0;color:var(--el-text-color-secondary);font-size:12px}
.lab-state{display:flex;align-items:center;gap:8px;padding:8px 12px;border:1px solid var(--el-border-color);border-radius:6px;font-size:11px}.lab-state i{width:7px;height:7px;border-radius:50%;background:#e0b45f;box-shadow:0 0 8px #e0b45f88}.lab-state b{padding-left:8px;border-left:1px solid var(--el-border-color);color:#e0b45f}
.lab-banner{display:flex;flex-wrap:wrap;gap:8px 16px;padding:9px 13px;margin-bottom:12px;border:1px solid #71572d;background:#49371c55;border-radius:6px;font-size:12px}.lab-banner strong{color:#e4bc70}.lab-banner span{color:#b8bdc9}
.gate-grid{display:grid;grid-template-columns:minmax(300px,.78fr) minmax(440px,1.35fr);gap:10px;align-items:stretch}.lab-panel{min-width:0;padding:12px;border:1px solid var(--el-border-color);border-radius:7px;background:var(--el-bg-color);box-shadow:0 8px 24px #0002}
.panel-heading{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:9px}.panel-heading>div{display:flex;align-items:center;gap:9px}.panel-heading>div>span{font-size:10px;color:#73a7ff;font-weight:700}h2{margin:0;font-size:13px;color:var(--el-text-color-primary)}.panel-heading small{font-size:10px;color:var(--el-text-color-secondary)}
.gate-panel :deep(.cb5m-gate-slot),.gate-panel :deep(.risk-card){margin:0;padding:0;border:0;background:transparent}.scanner-panel{margin-top:10px}.chart-panel{margin-top:10px;padding:0;overflow:hidden}
.chart-panel details>summary{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:13px 15px;cursor:pointer;list-style:none}.chart-panel details>summary::-webkit-details-marker{display:none}.chart-panel details>summary>div{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.chart-panel details>summary>div>span{font-size:10px;color:#73a7ff;font-weight:700}.chart-panel details>summary b{font-size:13px;color:var(--el-text-color-primary)}.chart-panel details>summary small{font-size:10px;color:var(--el-text-color-secondary)}
.chevron{color:var(--el-text-color-secondary);transition:transform .18s}.chart-panel details[open] .chevron{transform:rotate(180deg)}.chart-content{padding:0 14px 13px;border-top:1px solid var(--el-border-color)}.chart-content footer,.page-foot{margin-top:9px;color:var(--el-text-color-secondary);font-size:10px;line-height:1.6}.page-foot{padding:0 3px}
@media(max-width:1100px){.gate-grid{grid-template-columns:1fr}}@media(max-width:700px){.admission-lab{padding:12px 10px 22px}.lab-heading{align-items:flex-start;flex-direction:column}.panel-heading{align-items:flex-start;flex-direction:column}}
</style>