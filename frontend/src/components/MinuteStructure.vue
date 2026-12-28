<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import AdvisorDraft from "./AdvisorDraft.vue";
import { freshness } from "@/utils/riskFreshness";
import RiskPolicies from "./RiskPolicies.vue";
import ResonancePanel from "./ResonancePanel.vue";
import { evaluateContext, stockState, transition, isFresh, type Depth, type Notices, type Memory } from "@/utils/resonance";
import type { Policy } from "@/utils/advisorGate";
import { useAdvisorDisplay } from "@/composables/useAdvisorDisplay";
import { crossing, evaluateGate, policyAt, proposals, type Badge } from "@/utils/advisorGate";
import { ElMessage, ElNotification } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import { useClientStore } from "@/stores/client";
import { amount, type RiskReport } from "@/api/risk";
import { minuteStructure, paramsForPeriod, type MinutePeriod } from "@/utils/swing";
import { interpretMinute, mergeMinutes, turningPoints, volumeText, type MinuteData, type Tick } from "@/utils/intraday";
import { protection, advanceProtection, type Protection } from "@/utils/structureStrategy";
import TAdvisor from "./TAdvisor.vue";
import MinuteChart from "./MinuteChart.vue";
import TurnPanel from "./TurnPanel.vue";

const props = defineProps<{ asset:"bond"|"stock"; code:string; period:MinutePeriod; monitor:boolean;
  report?:RiskReport; position?:RiskReport["positions"][number] }>();
const emit = defineEmits<{ fallback:[]; stock:[code:string]; signal:[message:string,time:string] }>();
const client = useClientStore();
const quickTradeBusy = ref<"buy" | "sell" | null>(null);
const chart = ref<InstanceType<typeof MinuteChart>>();
const data = shallowRef<MinuteData>();
const tick = ref<Tick|null>(null);
const issue = ref(""), sync = ref(""), streaming = ref(false);
const {effects,notify,showHints}=useAdvisorDisplay();
const now = ref(Date.now());
// Advance the local clock before checking incoming evidence between 1s timer ticks.
watch(()=>props.report?.assessed_at,()=>{now.value=Date.now();},{flush:"sync"});
const latest = computed(()=>data.value?.bars.at(-1));
const zones = computed(()=>data.value ? minuteStructure(data.value.bars, props.period) : null);
const plan = computed(()=>data.value && interpretMinute(data.value,zones.value));
const turns = computed(()=>turningPoints(data.value?.bars ?? []));
const levels = computed(()=>[...(zones.value?.supports ?? []).map((z,i)=>({...z,label:"S"+(i+1)})),
  ...(zones.value?.resistances ?? []).map((z,i)=>({...z,label:"R"+(i+1)}))]);
const cost = computed(()=>props.position?.cost);
const carry=shallowRef<Protection>();
watch(cost,()=>{carry.value=undefined;},{flush:"sync"});
const guard = computed(()=>{
  const z=zones.value, entry=cost.value;
  if (!entry || !z || data.value?.pending) return null;
  const floor=z.supports[0]?.low;
  const initial=carry.value ?? protection(entry,z.atr,floor!=null && floor<entry ? floor : undefined,z.resistances[0]?.low);
  if (!initial) return null;
  return advanceProtection(initial,z.price,z.atr,floor);
});
const ruler = computed(()=>{
  const z=zones.value;
  if (!z) return [];
  const points = [{label:"S1",value:z.supports[0]?.center},{label:"收",value:z.price},
    {label:"R1",value:z.resistances[0]?.center},{label:"保护",value:guard.value?.plan.stop}]
    .filter((p):p is {label:string;value:number}=>p.value!=null).sort((a,b)=>a.value-b.value);
  const min=points[0].value, span=points.at(-1)!.value-min;
  return points.map(p=>({...p, left:span ? (p.value-min)/span*100 : 50}));
});
const age = computed(()=>{
  if (!tick.value?.ts) return null;
  const ts=Date.parse(tick.value.ts.replace(" ","T").replace(/(?<!Z)(?<![+-]\d\d:\d\d)$/,"+08:00"));
  return Number.isFinite(ts) ? Math.floor((now.value-ts)/1000) : null;
});
const versions=shallowRef<Policy[]>([]);
const policy=computed(()=>policyAt(data.value?.checked.slice(0,10)??"",versions.value));
const depth=shallowRef<Depth>(), news=shallowRef<Notices>();
const depthError=ref(""), noticeError=ref("");
const stockLevels=computed(()=>{
  const c=data.value?.context;
  if(!c)return;
  return stockState(c,minuteStructure(c.stock_bars,props.period),minuteStructure(c.stock_bars.slice(0,-1),props.period),
    n=>minuteStructure(c.stock_bars.slice(0,-n),props.period));
});
const details=ref(false), pulse=ref("");
const lastCross=shallowRef<ReturnType<typeof crossing>>();
let pulseTimer=0;
function clearPulse() {
  window.clearTimeout(pulseTimer);
  pulse.value="";
}
const draft=ref<Badge>();
const openedBlocked=ref(true);
const baseGate=computed(()=>{
  const snapshot=data.value, t=tick.value;
  const stamp=new Date(now.value).toLocaleString("sv-SE",{timeZone:"Asia/Shanghai"});
  const hm=stamp.slice(11,16);
  const session=!!snapshot?.active && stamp.slice(0,10)===snapshot.checked.slice(0,10) &&
    ((hm>="09:30" && hm<"11:30") || (hm>="13:00" && hm<"14:57"));
  const reportAge=now.value-Date.parse(props.report?.assessed_at??"");
  const checkAge=now.value-Date.parse((snapshot?.checked??"").replace(" ","T")+"+08:00");
  const barAge=now.value-Date.parse((snapshot?.as_of??"").replace(" ","T")+"+08:00");
  return evaluateGate({policy:policy.value,evidence:snapshot?.evidence,tick:t,age:age.value,ratio:latest.value?.ratio??null,
    session,stale:!!(snapshot?.pending || issue.value || sync.value || noticeError.value || !props.monitor || !streaming.value ||
      snapshot?.as_of.slice(0,10)!==stamp.slice(0,10) || !snapshot ||
      !(checkAge>=0 && checkAge<=30000) || !(barAge>=0 && barAge<Number(props.period)*60000)),
    conflict:!!props.report?.rule_results.some(r=>r.code===props.code && r.rule_id==="EVENT_CONFLICT"),
    statusVerified:t?.status_verified===true,
    accountBlocked:!props.report || !(reportAge>=0 && reportAge<=180000) || ["SUSPEND","BLOCK","DATA_UNAVAILABLE"].includes(props.report.decision) ||
      props.report.rule_results.some(r=>(!r.code || r.code===props.code) &&
      (r.decision==="BLOCK" || r.decision==="DATA_UNAVAILABLE" ||
        ["QUOTE_TIME","LIQUIDITY","ACCOUNT_TIME","POSITION_TIME","BROKER_RECONCILIATION","INACTIVE","BALANCE"].includes(r.rule_id)))});
});
const result=computed(()=>data.value && props.asset==="bond" ? evaluateContext(data.value,depth.value,news.value,
  stockLevels.value,props.report,baseGate.value,policy.value,now.value,tick.value):undefined);
const memory=shallowRef<Memory>({action:"BLOCK",at:now.value});
watch([result,now],()=>{
  const score=result.value?.score;
  memory.value=policy.value ? transition(memory.value,score?.raw??"BLOCK",score?.total??null,policy.value.limits,now.value)
    : {action:"BLOCK",at:now.value};
},{flush:"sync"});
const gate=computed(()=>{
  const base=baseGate.value, codes=[...base.codes], action=memory.value.action;
  const exitOnly=base.exitOnly || !!result.value?.call;
  if(exitOnly && !base.exitOnly) codes.unshift({code:"CALL_TRIGGERED_EXIT",level:"CRIT",message:"公告确认赎回实施，限退出核对"});
  if(action!=="ALLOW")codes.push({code:"RESONANCE_"+action,level:action==="BLOCK"?"CRIT":"WARN",
    message:"四维 "+action+" · "+(result.value?.issues[0]??(memory.value.since?"恢复观察中":"风险约束"))});
  const blocked=base.blocked || exitOnly || action==="BLOCK";
  return {...base,codes,exitOnly,blocked,canChase:base.canChase && action==="ALLOW" && !blocked,
    canPulse:base.canPulse && !blocked && action==="ALLOW"};
});
const verifiedOrders=computed(()=>props.report?.ledger_type==="live_account" && depth.value?.connected &&
  isFresh(depth.value.broker.as_of??undefined,now.value) && isFresh(depth.value.checked,now.value)
  ? depth.value.broker.orders.filter(o=>o.matched && o.remaining && o.remaining>0):[]);
const hot=computed(()=>gate.value.codes.some(r=>r.code==="PREMIUM_EXTREME_HIGH"));
const eligible=computed(()=>props.monitor && gate.value.canPulse && props.asset==="bond");
let lastEligible=0;
watch([eligible,now],()=>{if(eligible.value) lastEligible=Date.now();});
watch(eligible,ok=>{ if(!ok) {clearPulse();lastCross.value=undefined;} },{flush:"sync"});
watch([effects,showHints],([animate,visible])=>{if(!animate || !visible) clearPulse();});
const paperOrders=computed(()=>props.report?.ledger_type==="live_account" ? [] :
  (props.report?.orders??[]).filter(o=>o.code===props.code && o.remaining>0 && ["pending","partial","open"].includes(o.status)));
const badges=computed(()=>{
  const z=zones.value, b=latest.value;
  if(!b || !z || props.asset!=="bond") return [];
  const turn=turns.value.find(t=>t.confirmed===b.time && t.status==="量价确认");
  return proposals(gate.value,{stop:guard.value?.plan.stop,target:guard.value?.plan.target,cost:cost.value,
    price:z.price,ratio:b.ratio,breakout:!!z.crossed && plan.value?.state==="动量一致偏强",
    rebound:!!turn?.up && plan.value?.title==="支撑回收",bearish:!!turn && !turn.up})
    .filter(b=>b.key!=="B" || memory.value.action==="ALLOW");
});
const half=computed(()=>props.position?.available!=null ? Math.floor(props.position.available/20)*10 : 0);
function preview(item:Badge) {
  openedBlocked.value=gate.value.blocked;
  draft.value=item;
}
watch([cost,half,()=>data.value?.as_of],()=>{draft.value=undefined;});
watch(()=>memory.value.action,action=>{if(action!=="ALLOW" && draft.value?.key==="B") draft.value=undefined;});
const confluence=ref("");
let comparison=0;
async function compare(data:MinuteData) {
  const request=++comparison;
  confluence.value="";
  if (data.pending || !["15","30"].includes(props.period) || !["00","30"].includes(data.as_of.slice(14,16))) return;
  const period=props.period==="15"?"30":"15";
  try {
    const other=await apiGet<MinuteData>("/api/v1/risk/structure/"+props.asset+"/"+props.code+"/intraday?period="+period);
    if (disposed || request!==comparison || other.pending || data.as_of!==other.as_of ||
        other.code!==data.code || other.period!==period || other.asset!==data.asset) return;
    function direction(d:MinuteData) {
      const z=minuteStructure(d.bars,d.period);
      const t=turningPoints(d.bars).find(t=>t.confirmed===d.as_of && t.status==="量价确认");
      if(z?.broken) return -1;
      if(z?.crossed && (d.bars.at(-1)?.ratio??0)>=1.5) return 1;
      return t ? (t.up ? 1 : -1) : 0;
    }
    const sign=direction(data);
    if(sign && sign===direction(other)) confluence.value="15 / 30 分同向"+(sign>0?"上行":"下行")+" · 同源参考";
  } catch { /* Optional comparison cannot promote an individual signal. */ }
}
const interval = paramsForPeriod(props.period);
const fmt = (v?:number|null)=>amount(v,3);
let timer = 0, clock = 0, disposed = false, running = false, round = 0;
const nextRefresh=ref(0), refreshed=ref(0);
let began=0;
let socket:WebSocket | undefined;
function disconnect() {
  lastEligible=0;
  socket?.close();
  socket=undefined;
  streaming.value=false;
}
function connect() {
  if (socket || !props.monitor || document.hidden || props.asset!=="bond" || !data.value) return;
  const ws = new WebSocket((location.protocol==="https:"?"wss://":"ws://")+location.host+"/api/v1/risk/watch/"+props.code);
  socket=ws;
  ws.onmessage=event=>{
    if (socket!==ws) return;
    const msg=JSON.parse(event.data);
    if (msg.code===props.code) {
      now.value=Date.now();
      if (!msg.tick) lastEligible=0;
      tick.value=msg.tick;
      streaming.value=!!msg.tick;
    }
  };
  ws.onclose=()=>{ if (socket===ws) { lastEligible=0; streaming.value=false; socket=undefined; } };
}
function inWindow() {
  const s=new Date().toLocaleString("sv-SE",{timeZone:"Asia/Shanghai"});
  const day=new Date(s.slice(0,10)+"T00:00:00Z").getUTCDay(), hm=s.slice(11,16);
  return day>0 && day<6 && ((hm>="09:30" && hm<"11:35") || (hm>="13:00" && hm<"15:05"));
}
let depthBusy=false, newsBusy=false, nextDepth=0, nextNews=0;
function evidence(initial=false) {
  if(disposed || props.asset!=="bond" || document.hidden || (!initial && !props.monitor))return;
  const time=Date.now();
  if(!depthBusy && time>=nextDepth){
    depthBusy=true;
    nextDepth=time+(inWindow()?10000:60000);
    void apiGet<Depth>("/api/v1/risk/evidence/depth/"+props.code).then(d=>{
      if(disposed || d.code!==props.code)return;
      now.value=Date.now();depth.value=d;depthError.value="";
    }).catch(()=>{depth.value=undefined;depthError.value="五档与委托核验失败";}).finally(()=>{depthBusy=false;});
  }
  if(!newsBusy && time>=nextNews){
    newsBusy=true;
    nextNews=time+900000;
    void apiGet<Notices>("/api/v1/risk/evidence/disclosures/"+props.code).then(n=>{
      if(disposed || n.code!==props.code)return;
      now.value=Date.now();news.value=n;noticeError.value="";
    }).catch(()=>{noticeError.value="公告读取失败，保留上次线索";nextNews=Date.now()+60000;})
      .finally(()=>{newsBusy=false;});
  }
}
let collecting=false;
async function collect() {
  const profile=data.value?.profile;
  const jobs = [props.period==="1"?"1":"5", ...(props.period==="1"?[]:["1"])].flatMap(p=>{
    const path=props.asset==="bond"?"/api/bond_sr?code=":"/api/sub_chart?kind=stock&code=";
    const urls=[path+props.code+"&period="+p];
    if (profile?.stock_code && /^\d{6}$/.test(profile.stock_code) && (p!=="1" || props.period==="1"))
      urls.push("/api/sub_chart?kind=stock&code="+profile.stock_code+"&period="+p);
    return urls.map(url=>apiGet(url));
  });
  if(props.asset==="bond"){
    const p=props.period==="1"?"1":"5";
    for(const kind of ["sh","sz","cyb"])jobs.push(apiGet("/api/sub_chart?kind="+kind+"&period="+p));
    jobs.push(apiGet("/api/v1/risk/evidence/sector/"+props.code+"?period="+p));
  }
  const result=await Promise.allSettled(jobs);
  if (!disposed) sync.value=result.some(r=>r.status==="rejected")?"行情同步不完整，显示本地记录":"";
}
function requestCollection() {
  if (collecting) return;
  collecting=true;
  void collect().catch(() => {
    if (!disposed) sync.value="行情采集失败，显示本地记录";
  }).finally(() => { collecting=false; });
}
function schedule() {
  window.clearTimeout(timer);
  nextRefresh.value=0;
  if (!disposed && props.monitor && !document.hidden) {
    const interval=inWindow()?10000:60000;
    nextRefresh.value=Math.max(Date.now()+100,began+interval);
    timer=window.setTimeout(()=>refresh(true),nextRefresh.value-Date.now());
  }
}
async function refresh(poll=false) {
  if (running || disposed) return;
  running=true; began=Date.now(); nextRefresh.value=0;
  try {
    const old=data.value;
    // The previous bar expires on the boundary just before the next poll.
    const priorSocket=socket, armed=eligible.value || (Date.now()-lastEligible<20000 && streaming.value && !issue.value && !sync.value);
    // External providers may take longer than the chart's local read interval.
    if (disposed) return;
    const since = poll && old && ++round%20!==0 ? "&since="+encodeURIComponent(old.as_of) : "";
    const reading=apiGet<MinuteData>("/api/v1/risk/structure/"+props.asset+"/"+props.code+"/intraday?period="+props.period+since);
    if (props.monitor && inWindow()) requestCollection();
    const result=await reading;
    if (disposed) return;
    const next=mergeMinutes(old,result);
    now.value=Date.now();
    if (old && JSON.stringify(old.bars)===JSON.stringify(next.bars)) next.bars=old.bars;
    if (old && JSON.stringify(old.forming)===JSON.stringify(next.forming)) next.forming=old.forming;
    const previousBadges=badges.value, priorZones=zones.value;
    const prior=old?.bars.at(-1), previousInUpdate=next.bars.at(-2);
    const continuous=!!old && !!prior && previousInUpdate?.time===old.as_of && next.as_of>old.as_of &&
      !next.pending && !old.pending && old.gap===next.gap &&
      JSON.stringify(previousInUpdate.ohlc)===JSON.stringify(prior.ohlc) &&
      Date.parse(next.as_of.replace(" ","T")+"+08:00")-Date.parse(old.as_of.replace(" ","T")+"+08:00")===Number(props.period)*60000;
    if (old && next.bars!==old.bars) {
      clearPulse();
      lastCross.value=undefined;
      draft.value=undefined;
    }
    if (old && next.as_of!==old.as_of) {
      carry.value=previousInUpdate?.time===old.as_of && !next.pending && !old.pending && props.monitor ? guard.value?.plan : undefined;
    }
    data.value=next; refreshed.value=Date.now();
    if (!streaming.value || !tick.value || !next.tick || tick.value.ts<=next.tick.ts) tick.value=next.tick;
    issue.value="";
    connect();
    if (next.bars!==old?.bars || next.pending!==old?.pending) void compare(next);
    const turn=turns.value.find(t=>t.confirmed===next.as_of);
    const signal=turn ? (turn.up?"反弹":"下跌")+turn.status :
      (latest.value?.ratio??0)>=2 ? "量比 "+amount(latest.value?.ratio)+" 倍" : plan.value!.title;
    emit("signal", next.pending?"行情滞后":signal,next.as_of);
    if (prior && continuous && armed && priorSocket===socket && !document.hidden) {
      const event=crossing({previous:prior.ohlc[1],price:next.bars.at(-1)!.ohlc[1],badges:previousBadges,
        support:priorZones?.supports[0]?.low,resistance:priorZones?.resistances[0]?.high,
        continuous,allowed:eligible.value,elapsedMs:Date.now()-Date.parse(next.as_of.replace(" ","T")+"+08:00")});
      lastCross.value=event;
      if (effects.value && showHints.value && event) {
        pulse.value=event.key;
        pulseTimer=window.setTimeout(clearPulse,4000);
      }
      if (notify.value && event) ElNotification({title:props.code+" · "+props.period+" 分钟",
        message:"推演 "+event.key+" "+fmt(event.price)+" · "+signal+" · "+next.as_of,type:"warning"});
    }
  } catch(e) {
    issue.value=e instanceof Error ? e.message : "行情读取失败";
    round=19;
    emit("signal","更新失败","");
  } finally { running=false; schedule(); }
}
function resume() {
  disconnect();
  window.clearTimeout(timer);
  if (props.monitor && !document.hidden) void refresh(true);
}
watch(()=>props.monitor,resume);
onMounted(()=>{
  document.addEventListener("visibilitychange",resume);
  evidence(true);
  clock=window.setInterval(()=>{now.value=Date.now();evidence();},1000);
  void refresh();
});
onUnmounted(()=>{
  disposed=true;
  clearPulse();
  disconnect();
  document.removeEventListener("visibilitychange",resume);
  window.clearTimeout(timer);
  window.clearInterval(clock);
});
const status=computed(()=>({
  action:memory.value.action,exit:gate.value.exitOnly,limit:policy.value?.limits.maxWeight,
  reasons:gate.value.codes.filter(c=>c.level==="CRIT").map(c=>c.message),
  times:[["图表收盘",data.value?.as_of,Number(props.period)*60],...(props.asset==="bond" ? [
    ["转债快照",tick.value?.ts,10],["五档",depth.value?.bond?.time,15],["正股",depth.value?.stock?.time,15],
    ...(props.report?.ledger_type==="live_account"?[["委托核验",depth.value?.broker.as_of,15]]:[])
  ]:[])] as [string,string|null|undefined,number][],
}));
const quoteAge=computed(()=>freshness(tick.value?.ts,now.value,10));
const closeAge=computed(()=>freshness(data.value?.as_of,now.value,Number(props.period)*60));
const riskSnapshotFresh=computed(()=>{
  const assessed=Date.parse(props.report?.assessed_at??"");
  const age=now.value-assessed;
  return Number.isFinite(assessed) && age>=0 && age<=180000;
});
const clientTradeReady=computed(()=>!client.lastError && !!client.status &&
  client.status.phase==="trade_ready" && !client.status.busy);
const quickTradeAvailable=computed(()=>props.asset==="bond" &&
  props.report?.ledger_type==="live_account" && riskSnapshotFresh.value &&
  !!data.value && !issue.value && !sync.value && !quoteAge.value.stale &&
  clientTradeReady.value && !quickTradeBusy.value);
const canQuickBuy=computed(()=>quickTradeAvailable.value && !gate.value.blocked &&
  memory.value.action==="ALLOW");
const canQuickSell=computed(()=>quickTradeAvailable.value &&
  (props.position?.available??0)>0);
async function quickTrade(side:"buy"|"sell") {
  if (quickTradeBusy.value || props.asset!=="bond") return;
  quickTradeBusy.value=side;
  try {
    await client.pollStatus();
    if (client.lastError || client.status?.phase!=="trade_ready" || client.status?.busy) {
      ElMessage.warning("东方财富交易端状态不可确认、未就绪或 GUI 正忙；未发送快捷键。请先完成登录/人工验证。");
      return;
    }
    // 先在券商客户端切换到当前债券，再打开原有闪买/闪卖面板。
    const opened=await apiPost<{ok?:boolean;msg?:string}>("/api/client/open-stock",{code:props.code});
    if (!opened?.ok) throw new Error(opened?.msg || "未能打开对应债券行情");
    // 等待客户端切换到目标证券，再打开闪电面板，避免两组键盘精灵指令抢焦点。
    await new Promise<void>(resolve=>window.setTimeout(resolve,500));
    await client.pollStatus();
    if (client.lastError || client.status?.phase!=="trade_ready" || client.status?.busy) {
      throw new Error("证券行情已请求切换，但交易端状态不可确认或发生变化；未发送闪买/闪卖快捷键");
    }
    const keys=side==="buy"?"21":"23";
    const sent=await client.hotkey(keys) as {ok?:boolean;msg?:string};
    if (!sent?.ok) throw new Error(sent?.msg || "快捷键未能发送");
    ElMessage.success(`${props.code} · ${sent.msg || (side==="buy"?"已打开闪买面板":"已打开闪卖面板")}；请在客户端核对价格、数量和风险后自行确认委托`);
  } catch(e) {
    ElMessage.error(`快捷交易入口失败：${(e as Error).message}`);
  } finally {
    quickTradeBusy.value=null;
    void client.pollStatus();
  }
}
defineExpose({status,focus:(time:string)=>chart.value?.focus(time)});
</script>

<template>
  <el-alert v-if="issue || sync" :title="(issue || sync) + (data ? ' · 保留上次结果' : '')" :closable="false" type="warning" />
  <el-button v-if="issue && !data && period==='1'" @click="emit('fallback')">无可用分时，改看 5 分钟</el-button>
  <el-skeleton v-if="!data && !issue" :rows="5" animated />
  <template v-if="data && latest && plan">
    <div class="desk">
      <div class="center">
        <div class="ticker">
          <strong>{{ data.profile?.name }} {{ code }}</strong>
          <span :title="data.as_of" :class="{aged:closeAge.stale}">{{ period }} 分收 {{ fmt(latest.ohlc[1]) }} · {{ data.as_of.slice(5,16) }}（{{ closeAge.text }}{{ closeAge.age!=null?'前':'' }}）</span>
          <el-button v-if="data.profile" link type="primary" @click="emit('stock',data.profile.stock_code)">{{ data.profile.stock_name }} {{ data.profile.stock_code }}</el-button>
          <span v-if="monitor">{{ data.checked.slice(11) }} · {{ streaming?'推送已连':'轮询模式' }} · {{ nextRefresh ? '下次 '+Math.max(0,Math.ceil((nextRefresh-now)/1000))+' 秒' : '同步中' }} · 末次成功 {{ refreshed?new Date(refreshed).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai'}):'—' }}</span>
        </div>
        <div class="ticker quote" v-if="data.profile && !quoteAge.stale" :title="tick?.ts">
          <span>行情快照 <b :key="tick?.price" :class="{flash:effects && eligible}">{{ fmt(tick?.price) }}</b></span>
          <span>买一 / 卖一 {{ fmt(tick?.best_bid) }} / {{ fmt(tick?.best_ask) }}</span>
          <span>溢价 {{ amount(tick?.premium) }}%</span>
          <span>距今 · {{ quoteAge.text }}</span>
        </div>
        <details v-else-if="data.profile && tick?.ts" class="quote aged">
          <summary>转债行情快照已过期 · {{ quoteAge.text }} · 查看历史值</summary>
          <div class="ticker">历史快照 {{ tick.ts }} · 价格 {{ fmt(tick.price) }} · 买一 / 卖一 {{ fmt(tick.best_bid) }} / {{ fmt(tick.best_ask) }} · 溢价 {{ amount(tick.premium) }}%</div>
        </details>
        <div v-else-if="data.profile" class="ticker quote aged">缺少转债行情快照</div>
    <div v-if="data.gap || data.pending || data.forming" class="amber">
      <span v-if="data.gap">缺口 {{ data.gap }} 后重算。 </span>
      <span v-if="data.pending">截至 {{ data.pending }} 仍缺完整 K 线。 </span>
      <span v-if="data.forming">金色 K 线形成中 · 已采至 {{ data.forming.time }}，不参与确认。</span>
    </div>
        <MinuteChart ref="chart" :data="data" :levels="levels" :turns="turns" :badges="badges" :blocked="gate.blocked"
          :projection="gate.blocked ? undefined : result?.projection"
          :pulse="effects && eligible ? pulse : ''" :cross="lastCross" :hot="hot" :exit-only="gate.exitOnly" @draft="preview">
          <template #settings>
            <el-checkbox v-model="effects" size="small">预警动效 · 仅盘中</el-checkbox>
            <el-checkbox v-if="monitor && asset==='bond'" v-model="notify" size="small">异动弹窗</el-checkbox>
            <el-button link size="small" @click="details=true">拐点与口径 ›</el-button>
          </template>
          <small v-for="(o,i) in verifiedOrders" :key="'live'+i">■ 券商已报 {{ o.side }} {{ fmt(o.price) }} × {{ o.remaining }} 张</small>
          <small v-for="(o,i) in paperOrders" :key="i">■ 模拟在途 {{ o.side }} {{ fmt(o.limit_price) }} × {{ o.remaining }} 张</small>
        </MinuteChart>
      </div>
      <aside>
        <section v-if="asset==='bond'" class="quick-risk" aria-label="当前转债风险提示">
          <div class="quick-risk-row">
            <b>买入风险</b>
            <span :class="{danger:gate.blocked,green:!gate.blocked && memory.action==='ALLOW'}">
              {{ gate.blocked ? (gate.exitOnly ? '退出优先 · 禁止新增风险' : '门禁阻断 · 暂不新增风险')
                : memory.action==='ALLOW' ? '当前证据允许继续人工评估' : '风险约束观察中' }}
            </span>
            <small>{{ gate.codes.slice(0,2).map(item=>item.message).join('；') || '仍需核对成交量、价格、资金和在途委托' }}</small>
          </div>
          <div class="quick-risk-row">
            <b>卖出风险</b>
            <span>{{ gate.exitOnly ? '强赎/退出优先 · 核对可卖数量' :
              props.position ? '有持仓 · 核对可用数量与在途卖单' : '当前账本无该券持仓' }}</span>
            <small>{{ verifiedOrders.length ? '券商在途委托已读回：' + verifiedOrders.length + ' 项' :
              paperOrders.length ? '模拟在途委托：' + paperOrders.length + ' 项' : '未发现本页可核实的在途委托记录' }}</small>
          </div>
          <div class="quick-risk-row">
            <b>持仓风险</b>
            <span v-if="props.position">
              {{ props.position.quantity }} 张 · 成本 {{ fmt(props.position.cost) }}
              <template v-if="props.position.mark!=null"> · 现价 {{ fmt(props.position.mark) }}</template>
              <template v-if="guard"> · 推演保护 {{ fmt(guard.plan.stop) }}</template>
            </span>
            <span v-else>当前账户没有该券持仓记录</span>
            <small v-if="props.position">
              可用 {{ props.position.available ?? '未知' }} 张 · 权重 {{ props.position.weight_pct!=null ? props.position.weight_pct.toFixed(1)+'%' : '未知' }}
              · 浮动估算 {{ props.position.mark!=null && props.position.cost>0 ? ((props.position.mark/props.position.cost-1)*100).toFixed(2)+'%' : '未知' }}
              · 非成交或自动止损指令
            </small>
          </div>
          <div class="quick-trade-actions" v-if="props.report?.ledger_type==='live_account'">
            <el-button size="small" type="danger" :loading="quickTradeBusy==='buy'"
              :disabled="!canQuickBuy" @click="quickTrade('buy')">打开闪买面板</el-button>
            <el-button size="small" type="success" :loading="quickTradeBusy==='sell'"
              :disabled="!canQuickSell" @click="quickTrade('sell')">打开闪卖面板</el-button>
            <small v-if="!clientTradeReady">客户端：{{ client.lastError ? '状态读取失败' : client.phaseLabel }}；需交易登录就绪且 GUI 空闲</small>
            <small v-else-if="!riskSnapshotFresh || quoteAge.stale">账户评估或行情已过期，快捷入口暂不可用</small>
            <small v-else-if="!canQuickBuy">买入面板受当前风险门禁限制</small>
            <small>仅切换债券行情并打开原有面板，不提交委托；买卖价格、数量及最终确认仍由操作者完成。</small>
          </div>
          <div v-else class="quick-trade-actions">
            <small>当前选择的是模拟账本；快速交易仅对券商实盘快照账户开放。</small>
          </div>
        </section>
    <ResonancePanel v-if="result" :data="data" :depth="depth" :news="news" :now="now" :result="result"
      :memory="memory" :levels="stockLevels" :cooldown="policy?.limits.cooldown??180" :feed-error="depthError||noticeError">
      <RiskPolicies :key="data.checked.slice(0,10)" @update="versions=$event" />
    </ResonancePanel>
        <div v-if="asset==='bond'" class="gate" :class="{danger:gate.exitOnly || gate.codes[0]?.code==='CALL_DATE_CONFLICT'}">
          <b v-if="gate.exitOnly">EXIT_ONLY · 限退出核对</b>
          <span v-else>{{ gate.blocked ? '仅限只读预览' : '只读推演' }}</span>
          <el-button link size="small" @click="details=true">门禁依据与指标口径 ›</el-button>
        </div>
        <TAdvisor v-if="asset==='bond' && data.t_strategy" :key="(report?.ledger_type??'none')+'/'+(report?.account_id??'none')+'/'+code"
          :series="data.t_strategy" :now="now" :gate="memory.action" :evidence="!gate.blocked && !issue && !sync && monitor && streaming && !gate.codes.some(c=>c.level==='WARN' && c.code!=='RESONANCE_TIGHTEN')"
          :position="position" :cash="report?.metrics.available_cash??0" :tick="tick" :book="depth?.bond" :code="code" :account="(report?.ledger_type??'none')+'/'+(report?.account_id??'none')" @focus="chart?.focus(data.bars.filter(b=>b.time<=$event).at(-1)?.time??data.as_of)" />
        <div class="technical">
        <strong :class="{pulse:effects && gate.canPulse && pulse}">{{ issue ? '行情更新失败' : (gate.blocked?'已收盘参考 · ':'')+plan.title }}</strong> · {{ plan.state }}
        <p>{{ plan.action }}</p><b v-if="confluence">{{ confluence }}</b>
        <div class="ruler" v-if="ruler.length">
          <i v-for="p in ruler" :key="p.label" :style="{left:p.left+'%'}" :title="p.label+' '+fmt(p.value)" :class="{price:p.label==='收'}"></i>
        </div>
        <small>{{ ruler.map(p=>p.label+' '+fmt(p.value)).join('　') }}</small>
        <details><summary>支撑 / 阻力评级与锚点 · {{ levels.length }} 个价区</summary>
        <details v-for="z in levels" :key="z.label">
          <summary><b :class="z.kind==='peak'?'danger':'green'">{{ z.label }}</b>　{{ fmt(z.low) }} – {{ fmt(z.high) }}　{{ z.strength.grade }} {{ z.strength.score }}</summary>
          <small>距离 {{ amount(z.distance) }}% · 时效 {{ z.strength.recency }} · 锚点 {{ z.strength.anchors }} · 极值 {{ z.strength.extreme }} · 反应 {{ z.strength.reaction }}</small>
          <div v-for="a in z.anchors" :key="a.time">{{ a.time }} · {{ fmt(a.price) }} · {{ a.source.includes('20')?'含前20根极值':'峰谷' }} · {{ a.confirmed }} 可确认</div>
        </details>
        </details>
        <div class="guard" v-if="cost">
          成本 {{ fmt(cost) }} · {{ amount((latest.ohlc[1]/cost-1)*100) }}%
          <p v-if="guard">推演保护 {{ fmt(guard.plan.stop) }} · 目标 {{ fmt(guard.plan.target) }} · {{ guard.exit ? '触及风险线' : guard.plan.trailing ? '移动保护' : '初始保护' }}</p>
          <small>按持仓成本起算，连续监控时保护价只上移。切换或缺口后重算，未计费用，未挂单。</small>
        </div>
        <template v-if="asset==='bond'">
          <div v-if="!position"><b>{{ gate.blocked?'买入证据待核验':'买入条件观察' }}</b><template v-if="!quoteAge.stale">　正股涨跌 {{ amount(tick?.stock_chg) }}%</template></div>
          <div v-if="!quoteAge.stale">快照转股价值 {{ amount(tick?.convert_value) }}</div>
          <el-button v-if="position" size="small" :link="gate.blocked" :disabled="half<10" @click="preview({key:'卖出',price:latest.ohlc[1],detail:'减仓 50%'})">{{ gate.blocked?'只读预览 · 半仓数量':'减仓 50% 草稿' }}</el-button>
          <el-button v-else size="small" :disabled="memory.action!=='ALLOW'" @click="preview({key:'B',price:latest.ohlc[1],detail:'观察价'})">查看工作台草稿</el-button>
        </template>
        <details><summary>量能与技术指标</summary>
        <p>成交量　{{ amount(latest.volume,0) }} {{ latest.unit }} · {{ volumeText(latest.ratio) }}</p>
        <p>MACD　{{ fmt(latest.hist) }} · {{ plan.indicators[0] }}</p>
        <p>KDJ　{{ [latest.k,latest.d,latest.j].map(v=>amount(v,1)).join(' / ') }} · {{ plan.indicators[1] }}</p>
        <p>RSI　{{ amount(latest.rsi,1) }} · {{ plan.indicators[2] }}</p>
        </details>
        </div>
      </aside>
    </div>
    <AdvisorDraft :preview-only="gate.blocked || openedBlocked" v-model="draft" :code="code" :name="data.profile?.name" :at="data.as_of"
      :available="position?.available" :warning="gate.codes.map(c=>c.message).join(' · ')" />
    <el-drawer v-model="details" append-to-body size="min(620px,96vw)" title="推演依据 · 仅限当前图表">
      <p v-for="r in gate.codes" :class="{danger:r.level==='CRIT',amber:r.level==='WARN'}" :key="r.code">{{ r.level }} · {{ r.code }} · {{ r.message }}</p>
      <p>{{ policy?.version }} · {{ policy?.operator }} · 生效 {{ policy?.effective_from }} · {{ gate.kind }}（未分类按平衡型展示）</p>
      <p v-if="data.evidence?.review.source">复核依据 {{ data.evidence.review.source }} · {{ data.evidence.review.operator }} · {{ data.evidence.review.reviewed_at }}</p>
      <p v-if="gate.limits">强赎预警 {{ gate.limits.callDays }}/30 或距已核实计数门槛 ≤ {{ gate.limits.callRemaining }} 天，退出核对 ≤ {{ gate.limits.exitDays }} 交易日。下修观察 {{ gate.limits.resetDays }}/30，拒绝后弱势 ≥ {{ gate.limits.weakDays }} 天或剩余不足 {{ gate.limits.floorMonths }} 个月且底价受限时警示。溢价超过 {{ gate.limits.premium }}% 且（振幅 ≥ {{ gate.limits.swing }}% 或量比 ≥ {{ gate.limits.hotRatio }}），溢价变动 ≥ {{ gate.limits.drop }} 个百分点。</p>
      <TurnPanel :turns="turns" />
    <details class="method"><summary>价区、量能与指标口径 · 仅供复核</summary>
      <p>本周期前 125 根内，峰谷左右各 {{ interval.lookbackRight }} 根确认，间隔至少 {{ interval.minDistance }} 根，合并前 20 根极值。半宽为前 14 根 ATR 的 15%（前收的 0.03% 至 0.5%）。评分按锚点 45、时效 20、极值 10、两根反应 25，70 起强、45 起中。色带是当前价区回覆历史，不能作为历史信号。</p>
      <p>三角标在拐点根，红绿为量价确认，金色为候选或仅价格确认。确认时间见悬停。MACD 12/26/9 双倍柱，KDJ 9/3/3，RSI 14（沿用项目无损失时取 50），只描述状态。均线按根数计算。</p>
      <p>最新量源 {{ latest.provider || '未知' }} · {{ latest.base }} 分钟。量柱仅显示与末根同源同单位同子周期的数据，同段前 5 日均量为基准，1.5 倍起视为放量。监控刷新行情及账户评估；券商原始快照仍须独立同步。</p>
      <p v-if="data.profile">正股按首个共同收盘点等比例叠加，缺失不补。图中历史溢价按档案转股价 {{ amount(data.profile.convert_price) }}（{{ data.profile.updated_at }}）固定估算，未还原历次调价。四维评分仅用实采收盘溢价。</p>
    </details>
    </el-drawer>
  </template>
</template>
<style scoped>
.aged {color:var(--el-text-color-secondary)}
.quick-risk { border:1px solid var(--el-border-color-lighter); border-radius:7px; padding:9px; margin-bottom:10px; }
.quick-risk-row { display:grid; grid-template-columns:70px minmax(0,1fr); gap:3px 8px; padding:5px 0; border-bottom:1px solid var(--el-border-color-lighter); }
.quick-risk-row:last-of-type { border-bottom:0; }
.quick-risk-row b { color:var(--el-text-color-primary); }
.quick-risk-row small { grid-column:2; line-height:1.4; }
.quick-trade-actions { display:flex; flex-wrap:wrap; align-items:center; gap:6px; padding-top:8px; }
.quick-trade-actions small { width:100%; }
.gate { display:flex;justify-content:space-between;align-items:center;font-size:12px; color:var(--el-text-color-secondary); background:var(--el-fill-color-light); padding:3px 8px; }
.ticker { display:flex; flex-wrap:wrap; align-items:center; gap:4px 16px; color:var(--el-text-color-secondary); margin:4px 0; }
strong { font-size:15px; color:var(--el-text-color-primary); }
.desk { display:grid; grid-template-columns:minmax(0,2fr) minmax(330px,1fr); gap:14px; align-items:start; }
.center { min-width:0;display:flex;flex-direction:column;min-height:clamp(485px,calc(100vh - 220px),1100px); }
aside {position:sticky;top:60px;min-width:0;max-height:calc(100vh - 90px);overflow:auto;font-size:12px;border-left:1px solid var(--el-border-color-lighter);padding-left:12px;}
.technical {margin-top:8px;}
.quote {font-size:12px;padding-bottom:5px;border-bottom:1px solid var(--el-border-color-lighter);}

p { margin:6px 0; }
summary { cursor:pointer; padding:4px 0; }
details,.guard { border-top:1px solid var(--el-border-color-lighter); }
.guard { padding-top:7px; }
small,.method { color:var(--el-text-color-secondary); font-size:12px; }
.amber { color:var(--el-color-warning); }
.danger { color:var(--el-color-danger); }
.gate.danger { background:var(--el-color-danger-light-9); border-left:3px solid currentColor; font-weight:600; }
.green { color:var(--el-color-success-dark-2); }
.ruler { height:5px; position:relative; margin:18px 7px 10px; border-radius:4px; background:linear-gradient(90deg,#0e9c76,#9ba8bd,#e56666); }
.ruler i { position:absolute; top:-3px; width:2px; height:11px; background:var(--el-text-color-regular); }
.ruler .price { background:var(--el-color-primary); top:-6px; width:5px; height:17px; }
@media(max-width:980px) { .desk { grid-template-columns:minmax(0,1fr); } aside { position:static; max-height:none; border:0; padding:0; } .center{height:auto} }
@media(min-width:981px) and (max-width:1090px), (min-width:1321px) and (max-width:1410px) {
  .center{min-height:clamp(460px,calc(100vh - 250px),1050px)}
}
@media(prefers-reduced-motion:no-preference) { .pulse { animation:light 1.3s ease-in-out 3; } @keyframes light { from { background:var(--el-color-primary-light-7); } } }
</style>
