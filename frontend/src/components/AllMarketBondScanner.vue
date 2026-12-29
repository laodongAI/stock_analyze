<script setup lang="ts">
import {computed,onMounted,onUnmounted,ref,watch} from "vue";
import {apiGet} from "@/api/http";
import {amount} from "@/api/risk";
interface Candidate{code:string;name:string;price?:number;chg_pct?:number;stock_chg?:number;premium?:number;ts?:string;issue_scale:number|null;event:string;breakout:{time:string;ratio:number;close:number;above_high:boolean}|null}
const emit=defineEmits<{select:[code:string,period:"5"|"15"]}>();
const period=ref<"5"|"15">("5"),items=ref<Candidate[]>([]),loading=ref(false),error=ref(""),search=ref("");
const mode=ref<"all"|"breakout"|"watch">("all"),autoRefresh=ref(false),lastSuccess=ref(""),lastAttempt=ref("");let sequence=0,timer:ReturnType<typeof setInterval>|undefined;
const filtered=computed(()=>items.value.filter(x=>{if(search.value&&!(x.code+x.name).includes(search.value.trim()))return false;if(mode.value==="breakout")return x.breakout?.above_high===true&&x.breakout.ratio>=2;if(mode.value==="watch")return x.event!=="未核实";return true}));
const breakoutCount=computed(()=>items.value.filter(x=>x.breakout?.above_high&&x.breakout.ratio>=2).length),eventCount=computed(()=>items.value.filter(x=>x.event!=="未核实").length),missingCount=computed(()=>items.value.filter(x=>!x.breakout).length),sampleTime=computed(()=>items.value.reduce((latest,x)=>x.ts&&x.ts>latest?x.ts:latest,""));
async function refresh(){const id=++sequence;loading.value=true;error.value="";lastAttempt.value=new Date().toLocaleTimeString();try{const r=await apiGet<{items:Candidate[]}>("/api/v1/risk/candidates?period="+period.value);if(id===sequence){items.value=Array.isArray(r.items)?r.items:[];lastSuccess.value=new Date().toLocaleTimeString()}}catch(e){if(id===sequence)error.value=e instanceof Error?e.message:"扫描池读取失败"}finally{if(id===sequence)loading.value=false}}
function stopPolling(){if(timer)clearInterval(timer);timer=undefined}function startPolling(){stopPolling();if(autoRefresh.value)timer=setInterval(()=>{if(!loading.value)void refresh()},15000)}
watch(period,()=>void refresh());watch(autoRefresh,startPolling);onMounted(()=>{void refresh();startPolling()});onUnmounted(stopPolling);
function select(x:Candidate){emit("select",x.code,period.value)}
function triggerText(x:Candidate){if(!x.breakout)return"量能证据缺失";if(x.breakout.above_high&&x.breakout.ratio>=2)return"放量突破候选";if(x.breakout.above_high)return"突破观察 · 量能未达阈值";return"未触发突破"}
</script>
<template><section class="scanner" aria-label="全市场可转债扫描池">
<div class="scanner-toolbar"><div class="scanner-tabs">
<el-radio-group v-model="period" size="small"><el-radio-button value="5">5 分钟</el-radio-button><el-radio-button value="15">15 分钟</el-radio-button></el-radio-group>
<el-radio-group v-model="mode" size="small"><el-radio-button value="all">全市场</el-radio-button><el-radio-button value="breakout">放量突破</el-radio-button><el-radio-button value="watch">事件线索</el-radio-button></el-radio-group></div>
<div class="scanner-actions"><el-input v-model.trim="search" size="small" clearable placeholder="代码 / 名称"/><el-switch v-model="autoRefresh" inline-prompt active-text="自动" inactive-text="暂停"/><el-button size="small" :loading="loading" @click="refresh">刷新快照</el-button></div></div>
<div class="refresh-status"><span :class="{failed:!!error}">● {{error?"读取失败":loading?"正在读取":"快照已读取"}}</span><span>自动刷新：{{autoRefresh?"每 15 秒重复请求":"手动快照"}}</span><span>最近成功：{{lastSuccess||"尚无"}}</span><span>最近尝试：{{lastAttempt||"尚无"}}</span><span>最新样本：{{sampleTime||"未知"}}</span></div>
<div class="scanner-kpis"><div><span>候选快照</span><b>{{items.length}}</b><small>只 · {{period}} 分钟口径</small></div><div><span>放量突破候选</span><b>{{breakoutCount}}</b><small>前高突破且同段量比 ≥ 2</small></div><div><span>事件线索</span><b>{{eventCount}}</b><small>需核对正式公告</small></div><div><span>量能证据缺失</span><b class="muted">{{missingCount}}</b><small>不得作为准入通过</small></div></div>
<el-alert v-if="error" type="warning" :closable="false" :title="error+'；扫描数据按 UNKNOWN 处理。'"/>
<el-table :data="filtered" v-loading="loading" size="small" height="360" stripe row-key="code" empty-text="当前没有可展示的候选快照">
<el-table-column label="转债 / 代码" min-width="132" fixed><template #default="{row}"><button class="bond-link" @click="emit('select',row.code,period)">{{row.name}}</button><small>{{row.code}}</small></template></el-table-column>
<el-table-column label="正股涨跌" min-width="82"><template #default="{row}">{{row.stock_chg==null?"—":amount(row.stock_chg)+"%"}}</template></el-table-column>
<el-table-column label="转债价格" min-width="90"><template #default="{row}">{{amount(row.price,3)}}</template></el-table-column>
<el-table-column label="溢价率" min-width="86"><template #default="{row}"><span :class="{hot:row.premium!=null&&row.premium>=30}">{{amount(row.premium)}}%</span></template></el-table-column>
<el-table-column label="发行规模 / 亿" min-width="96"><template #default="{row}">{{amount(row.issue_scale)}}</template></el-table-column>
<el-table-column label="触发条件" min-width="160"><template #default="{row}"><el-tag size="small" :type="row.breakout?.above_high&&row.breakout.ratio>=2?'success':'info'">{{triggerText(row)}}</el-tag><small v-if="row.breakout">量比 {{amount(row.breakout.ratio)}} · {{row.breakout.time||"时间未知"}}</small></template></el-table-column>
<el-table-column label="事件 / 否决线索" min-width="128"><template #default="{row}"><span :class="{warning:row.event!=='未核实'}">{{row.event||"未核实"}}</span><small>正式公告核验：未接入</small></template></el-table-column>
<el-table-column label="门禁状态" min-width="120"><template #default><el-tag type="warning">待核验</el-tag><small>15m契约 / 风控未证明</small></template></el-table-column>
<el-table-column label="操作" width="110" fixed="right"><template #default="{row}"><el-button link type="primary" @click.stop="select(row)">行情结构</el-button></template></el-table-column></el-table>
<div class="scanner-foot">数据来自现有本地候选计算 API，并非后台持续扫描结果。自动刷新默认关闭；开启后只是每 15 秒重复请求全市场计算接口，不启动后台扫描或采集新行情。候选、突破字段均不能替代完整蓄势指标、正股时间对齐、公告核验和准入结论。</div></section></template>
<style scoped>
.scanner{min-width:0}.refresh-status{display:flex;gap:14px;flex-wrap:wrap;padding:7px 9px;border:1px solid var(--el-border-color);border-radius:5px;font-size:10px;color:var(--el-text-color-secondary)}.refresh-status span:first-child{color:var(--el-color-success)}.refresh-status span.failed{color:var(--el-color-danger)}.scanner-toolbar,.scanner-tabs,.scanner-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.scanner-toolbar{justify-content:space-between;margin-bottom:10px}.scanner-actions :deep(.el-input){width:160px}
.scanner-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:10px 0}.scanner-kpis>div{display:flex;flex-direction:column;gap:3px;padding:9px 11px;border:1px solid var(--el-border-color);border-radius:6px;background:var(--el-fill-color-light)}
.scanner-kpis span,.scanner-kpis small,.scanner-foot,td small{font-size:10px;color:var(--el-text-color-secondary)}.scanner-kpis b{font-size:18px;color:var(--el-text-color-primary);font-variant-numeric:tabular-nums}.scanner-kpis b.muted,.muted{font-size:12px;color:var(--el-color-warning)}
.bond-link{padding:0;border:0;background:none;color:var(--el-color-primary);cursor:pointer;font:inherit;text-align:left}td small{display:block;margin-top:3px}.hot,.warning{color:var(--el-color-warning)}.scanner-foot{margin-top:8px;line-height:1.6}
@media(max-width:760px){.scanner-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.scanner-toolbar{align-items:flex-start;flex-direction:column}}
</style>