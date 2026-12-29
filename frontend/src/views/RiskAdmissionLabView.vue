<script setup lang="ts">
import {computed,nextTick,ref,watch} from "vue";
import {useRoute} from "vue-router";
import CB5MGateSlot from "@/components/CB5MGateSlot.vue";
import EntryGate15mCard from "@/components/EntryGate15mCard.vue";
import PriceStructure from "@/components/PriceStructure.vue";
import AllMarketBondScanner from "@/components/AllMarketBondScanner.vue";
import RiskAdvisorView from "@/views/RiskAdvisorView.vue";
import MarketDataHealthStrip from "@/components/MarketDataHealthStrip.vue";
const route=useRoute(),initialCode=computed(()=>String(route.query.code||""));
const activeWorkspace=ref<"market"|"exit"|"gate">("market");
const chart=ref<InstanceType<typeof PriceStructure>>(),activeCode=ref(initialCode.value),activePeriod=ref<"5"|"15">("5"),chartExpanded=ref(false);
async function selectCandidate(code:string,period:"5"|"15"){activeCode.value=code;activePeriod.value=period;chartExpanded.value=true;await nextTick();chart.value?.select(code,"bond",false)}
watch(initialCode,async code=>{if(!code)return;activeCode.value=code;chartExpanded.value=true;await nextTick();chart.value?.select(code,"bond",false)},{immediate:true});
</script>
<template><main class="admission-lab">
<header class="lab-heading"><div><div class="eyebrow">RISK WORKSPACE / ALL-MARKET SCANNER</div><h1>准入与门禁实验</h1><p>全市场候选优先；选中标的联动 15m 契约与 K 线。买入仅提供预览，真实委托未授权。</p></div><div class="lab-state"><i></i> SHADOW ONLY <b>只读</b></div></header>
<section class="lab-banner"><strong>影子准入实验 · 全市场候选扫描与过滤</strong><span>缺证不评分；NOT_WIRED / UNKNOWN / PARTIAL 不得解释为审批通过。</span></section>
<nav class="workspace-tabs" aria-label="准入与门禁实验工作区">
<button :class="{active:activeWorkspace==='market'}" @click="activeWorkspace='market'"><b>01</b><span>全市场蓄势 / 起爆</span><small>机会发现</small></button>
<button :class="{active:activeWorkspace==='exit'}" @click="activeWorkspace='exit'"><b>02</b><span>持仓退出预警</span><small>风险优先</small></button>
<button :class="{active:activeWorkspace==='gate'}" @click="activeWorkspace='gate'"><b>03</b><span>准入与门禁证据</span><small>影子诊断</small></button>
</nav>

<template v-if="activeWorkspace==='market'">
<MarketDataHealthStrip/>
<section class="lab-panel scanner-panel"><div class="panel-heading"><div><span>01</span><h2>全市场可转债观察池</h2></div><small>现有候选 API · 尚非后台实时扫描</small></div><AllMarketBondScanner @select="selectCandidate"/></section>
<section class="rule-stage-grid">
<article class="rule-stage"><header><b>基础过滤 · 先排雷</b><span>PRE-FILTER</span></header><p>价格分层：低价 80–150 元、常规联动 110–260 元；超低价 30–50 元单独高风险观察。</p><p>成交额大于 3000 万、剩余规模不超过 20 亿；核验强赎公告、停牌/跌停、溢价率和流动性。</p><p>联动型要求正股走强；高溢价妖债独立分层，不与稳健联动池混合。</p><small>当前 API 未返回完整排雷字段，未提供的条件不得显示通过。</small></article>
<article class="rule-stage"><header><b>5 分钟蓄势 · 左侧观察</b><span>ACCUMULATION</span></header><p>24–48 根完整 5m Bar；区间振幅目标 4%–6%，MA5/10/20 粘合差距 1%–1.5%。</p><p>缩量 MA(V,6) / MA(V,24) 小于 0.7；MACD、BIAS 按现价归一化；KDJ 低位或拐头。</p><p>15m 低位结构与正股同步证据作为辅助，数据时间必须对齐。</p><small>指标逐项值、Bar 完成状态和正股时间对齐尚待后端接线。</small></article>
<article class="rule-stage"><header><b>5 分钟起爆 · 右侧确认</b><span>BREAKOUT</span></header><p>放量大于 MA(V,12)×2 或量比大于 3；收盘涨幅 1.5%–2% 并站上平台高点。</p><p>均线发散、MACD 转强、KDJ 金叉；六项条件至少满足四项。</p><p>联动型正股同步必选；突破后收阳确认，后续 1–2 根跌破突破阳线低点则撤销。</p><small>现有 breakout 字段不能证明六项条件，必须按真实证据计算。</small></article>
</section>
<section class="lab-panel chart-panel"><details :open="chartExpanded" @toggle="chartExpanded=($event.target as HTMLDetailsElement).open">
<summary><div><span>04</span><b>交易员视角 · 行情结构观察（折叠）</b><small>{{activeCode?activeCode+" · "+activePeriod+"m":"选择扫描标的后展开"}}</small></div><span class="chevron">⌄</span></summary>
<div class="chart-content"><PriceStructure ref="chart" :initial="activeCode" :manual="false"/><footer>图表只用于行情结构观察；不代表信号已通过验证或获得交易授权。</footer></div></details></section>
</template>
<template v-else-if="activeWorkspace==='exit'">
<section class="exit-priority-banner"><b>持仓保护优先</b><span>退出规则必须独立于买入策略；数据过期或缺失显示 UNKNOWN，不得显示正常。此处复用现有风控师持仓诊断，后续补齐逐持仓 MA10、突破阳线低点与快速下跌事件。</span></section>
<RiskAdvisorView/>
</template>
<template v-else>
<div class="gate-grid">
<section class="lab-panel gate-panel"><div class="panel-heading"><div><span>01</span><h2>CB5M 风控门禁（影子准入）</h2></div><small>两池隔离 · Shadow only</small></div><CB5MGateSlot/></section>
<section class="lab-panel gate-panel"><div class="panel-heading"><div><span>02</span><h2>15m 买入准入契约成熟度</h2></div><small>15M_FEATURE_GATE_NOT_CONNECTED</small></div><EntryGate15mCard :initial-code="activeCode"/></section>
</div>
</template>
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

.workspace-tabs{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:0 0 12px}
.workspace-tabs button{display:grid;grid-template-columns:28px 1fr;grid-template-rows:auto auto;column-gap:8px;align-items:center;text-align:left;padding:10px 12px;border:1px solid var(--el-border-color);border-radius:6px;background:var(--el-bg-color);color:var(--el-text-color-regular);cursor:pointer}
.workspace-tabs button.active{border-color:#5687c8;background:#25466a44}
.workspace-tabs button>b{grid-row:1/3;color:#73a7ff;font-size:11px}.workspace-tabs button>span{font-size:12px;font-weight:700;color:var(--el-text-color-primary)}.workspace-tabs button>small{font-size:10px;color:var(--el-text-color-secondary)}
.rule-stage-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px;margin-top:10px}
.rule-stage{min-width:0;padding:11px;border:1px solid var(--el-border-color);border-radius:7px;background:var(--el-fill-color-light)}
.rule-stage header{display:flex;justify-content:space-between;gap:8px;align-items:center}.rule-stage header b{font-size:12px;color:var(--el-text-color-primary)}.rule-stage header span{font-size:9px;letter-spacing:.08em;color:#73a7ff}
.rule-stage p{margin:8px 0;font-size:10px;line-height:1.6;color:var(--el-text-color-secondary)}.rule-stage small{display:block;padding-top:7px;border-top:1px solid var(--el-border-color);font-size:9px;line-height:1.5;color:#d7a34b}
.exit-priority-banner{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;margin-bottom:10px;padding:10px 12px;border:1px solid #76534b;background:#5b302633;border-radius:6px}
.exit-priority-banner b{font-size:12px;color:#e6a18e}.exit-priority-banner span{font-size:10px;line-height:1.5;color:var(--el-text-color-secondary)}
@media(max-width:950px){.rule-stage-grid{grid-template-columns:1fr}}@media(max-width:680px){.workspace-tabs{grid-template-columns:1fr}}
</style>