<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import AdvisorDraft from "./AdvisorDraft.vue";
import { useAdvisorDisplay } from "@/composables/useAdvisorDisplay";
import { crossing, evaluateGate, policyAt, proposals, type Badge } from "@/utils/advisorGate";
import { ElNotification } from "element-plus";
import { apiGet } from "@/api/http";
import { amount, type RiskReport } from "@/api/risk";
import { minuteStructure, paramsForPeriod, type MinutePeriod } from "@/utils/swing";
import { interpretMinute, mergeMinutes, turningPoints, volumeText, type MinuteData, type Tick } from "@/utils/intraday";
import { protection, advanceProtection, type Protection } from "@/utils/structureStrategy";
import MinuteChart from "./MinuteChart.vue";
import TurnPanel from "./TurnPanel.vue";

const props = defineProps<{ asset:"bond"|"stock"; code:string; period:MinutePeriod; monitor:boolean;
  report?:RiskReport; position?:RiskReport["positions"][number] }>();
const emit = defineEmits<{ fallback:[]; stock:[code:string]; signal:[message:string,time:string] }>();
const chart = ref<InstanceType<typeof MinuteChart>>();
const data = shallowRef<MinuteData>();
const tick = ref<Tick|null>(null);
const issue = ref(""), sync = ref(""), streaming = ref(false);
const {effects,notify,showHints}=useAdvisorDisplay();
const now = ref(Date.now());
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
const policy=shallowRef<ReturnType<typeof policyAt>>();
const details=ref(false), pulse=ref("");
const lastCross=shallowRef<ReturnType<typeof crossing>>();
let pulseTimer=0;
function clearPulse() {
  window.clearTimeout(pulseTimer);
  pulse.value="";
}
const draft=ref<Badge>();
const gate=computed(()=>{
  const snapshot=data.value, t=tick.value;
  const stamp=new Date(now.value).toLocaleString("sv-SE",{timeZone:"Asia/Shanghai"});
  const hm=stamp.slice(11,16);
  const session=!!snapshot?.active && stamp.slice(0,10)===snapshot.checked.slice(0,10) &&
    ((hm>="09:30" && hm<"11:30") || (hm>="13:00" && hm<"14:57"));
  const reportAge=now.value-Date.parse(props.report?.assessed_at??"");
  const checkAge=now.value-Date.parse((snapshot?.checked??"").replace(" ","T")+"+08:00");
  const barAge=now.value-Date.parse((snapshot?.as_of??"").replace(" ","T")+"+08:00");
  return evaluateGate({policy:policy.value,evidence:snapshot?.evidence,tick:t,age:age.value,ratio:latest.value?.ratio??null,
    session,stale:!!(snapshot?.pending || issue.value || sync.value || !props.monitor || !streaming.value ||
      snapshot?.as_of.slice(0,10)!==stamp.slice(0,10) || !snapshot ||
      !(checkAge>=0 && checkAge<=30000) || !(barAge>=0 && barAge<Number(props.period)*60000)),
    conflict:!!props.report?.rule_results.some(r=>r.code===props.code && r.rule_id==="EVENT_CONFLICT"),
    statusVerified:t?.status_verified===true,
    accountBlocked:!props.report || !(reportAge>=0 && reportAge<=180000) || props.report.decision==="BLOCK" || props.report.decision==="DATA_UNAVAILABLE" ||
      props.report.rule_results.some(r=>(!r.code || r.code===props.code) &&
      (r.decision==="BLOCK" || r.decision==="DATA_UNAVAILABLE" ||
        ["QUOTE_TIME","LIQUIDITY","ACCOUNT_TIME","POSITION_TIME","BROKER_RECONCILIATION","INACTIVE","BALANCE"].includes(r.rule_id)))});
});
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
    rebound:!!turn?.up && plan.value?.title==="支撑回收",bearish:!!turn && !turn.up});
});
const half=computed(()=>props.position?.available!=null ? Math.floor(props.position.available/20)*10 : 0);
function preview(item:Badge) {
  draft.value=item;
}
watch([cost,half,()=>data.value?.as_of],()=>{draft.value=undefined;});
watch(()=>gate.value.blocked,blocked=>{if(blocked && draft.value?.key==="B") draft.value=undefined;});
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
async function collect() {
  const profile=data.value?.profile;
  const jobs = [props.period==="1"?"1":"5", ...(props.period==="1"?[]:["1"])].flatMap(p=>{
    const path=props.asset==="bond"?"/api/bond_sr?code=":"/api/sub_chart?kind=stock&code=";
    const urls=[path+props.code+"&period="+p];
    if (profile?.stock_code && /^\d{6}$/.test(profile.stock_code) && (p!=="1" || props.period==="1"))
      urls.push("/api/sub_chart?kind=stock&code="+profile.stock_code+"&period="+p);
    return urls.map(url=>apiGet(url));
  });
  const result=await Promise.allSettled(jobs);
  sync.value=result.some(r=>r.status==="rejected")?"行情同步不完整，显示本地记录":"";
}
function schedule() {
  window.clearTimeout(timer);
  if (!disposed && props.monitor && !document.hidden)
    timer=window.setTimeout(()=>refresh(true),data.value?.active===false ? 60000 : 15000);
}
async function refresh(poll=false) {
  if (running || disposed) return;
  running=true;
  try {
    const old=data.value;
    // The previous bar expires on the boundary just before the next poll.
    const priorSocket=socket, armed=eligible.value || (Date.now()-lastEligible<20000 && streaming.value && !issue.value && !sync.value);
    if (poll && props.monitor && (old?.active || (!old && inWindow()))) await collect();
    if (disposed) return;
    const since = poll && old && ++round%20!==0 ? "&since="+encodeURIComponent(old.as_of) : "";
    const result=await apiGet<MinuteData>("/api/v1/risk/structure/"+props.asset+"/"+props.code+"/intraday?period="+props.period+since);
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
    if (!old || old.checked.slice(0,10)!==next.checked.slice(0,10)) policy.value=policyAt(next.checked.slice(0,10));
    data.value=next;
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
  clock=window.setInterval(()=>now.value=Date.now(),1000);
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
defineExpose({focus:(time:string)=>chart.value?.focus(time)});
</script>

<template>
  <el-alert v-if="issue || sync" :title="(issue || sync) + (data ? ' · 保留上次结果' : '')" :closable="false" type="warning" />
  <el-button v-if="issue && !data && period==='1'" @click="emit('fallback')">无可用分时，改看 5 分钟</el-button>
  <el-skeleton v-if="!data && !issue" :rows="5" animated />
  <template v-if="data && latest && plan">
    <div class="ticker">
      <strong>{{ data.profile?.name }} {{ code }}　{{ period }} 分 · 收 {{ fmt(latest.ohlc[1]) }}</strong>
      <span>{{ data.as_of }} · {{ data.bars.length }} 根</span>
      <span>{{ monitor ? (data.active ? '同步窗口 · 15 秒轮询' : '非同步时段 · 60 秒检查') : '历史快照 · 非实时' }}</span>
      <span v-if="monitor">检查 {{ data.checked.slice(11) }} {{ asset==='bond' ? (streaming?'· 推送已连':'· 轮询模式') : '' }}</span>
      <el-checkbox v-if="monitor && asset==='bond'" v-model="notify" size="small">异动弹窗</el-checkbox>
    </div>
    <div class="ticker" v-if="data.profile">
      <el-button link type="primary" @click="emit('stock',data.profile.stock_code)">{{ data.profile.stock_name }} {{ data.profile.stock_code }}</el-button>
      <span>同刻收 {{ amount(latest.stock) }}</span>
      <span v-if="tick">快照 <b :key="tick.price" :class="{flash:effects && eligible}">{{ fmt(tick.price) }}</b> · {{ tick.ts }}　买一 / 卖一 {{ fmt(tick.best_bid) }} / {{ fmt(tick.best_ask) }}　溢价 {{ amount(tick.premium) }}%</span>
      <b v-if="age==null || age<0 || age>10" class="danger">快照缺失或过期</b>
      <b v-else :class="{amber:age>3}">快照距今 {{ age }} 秒</b>
    </div>
    <div v-if="data.gap || data.pending || data.forming" class="amber">
      <span v-if="data.gap">缺口 {{ data.gap }} 后重算。 </span>
      <span v-if="data.pending">截至 {{ data.pending }} 仍缺完整 K 线。 </span>
      <span v-if="data.forming">金色 K 线形成中 · 已采至 {{ data.forming.time }}，不参与确认。</span>
    </div>
    <div v-if="asset==='bond'" class="gate" :class="{danger:gate.exitOnly || gate.codes[0]?.code==='CALL_DATE_CONFLICT'}">
      <b>{{ gate.exitOnly ? 'EXIT_ONLY · 限退出核对' : gate.blocked ? 'BLOCK · 待核验' : '只读推演' }}</b>
      {{ gate.codes.slice(0,3).map(c=>c.message).join(' · ') }}
      <span v-if="gate.exitOnly"> · 请核对减仓与转股截止时间</span>
      <span v-if="data.evidence?.sellback && !report?.rule_results.some(r=>r.code===code && r.rule_id==='SELLBACK_WINDOW')">　回售 {{ data.evidence.sellback.join(' 至 ') }}</span>
      <el-button link size="small" @click="details=true">全部原因 {{ gate.codes.length }} ›</el-button>
    </div>
    <div class="desk">
      <div class="center">
        <MinuteChart ref="chart" :data="data" :levels="levels" :turns="turns" :badges="badges" :blocked="gate.blocked"
          :pulse="effects && eligible ? pulse : ''" :cross="lastCross" :hot="hot" :exit-only="gate.exitOnly" @draft="preview">
          <el-checkbox v-model="effects" size="small">预警动效 · 仅盘中</el-checkbox>
          <small v-if="report?.ledger_type==='live_account'">券商挂单未核实</small>
          <small v-for="(o,i) in paperOrders" :key="i">■ 模拟在途 {{ o.side }} {{ fmt(o.limit_price) }} × {{ o.remaining }} 张</small>
          <el-button link size="small" @click="details=true">? 拐点与口径</el-button>
        </MinuteChart>
      </div>
      <aside>
        <strong :class="{pulse:effects && gate.canPulse && pulse}">{{ issue ? '行情更新失败' : plan.title }}</strong> · {{ plan.state }}
        <p>{{ plan.action }}</p><b v-if="confluence">{{ confluence }}</b>
        <div class="ruler" v-if="ruler.length">
          <i v-for="p in ruler" :key="p.label" :style="{left:p.left+'%'}" :title="p.label+' '+fmt(p.value)" :class="{price:p.label==='收'}"></i>
        </div>
        <small>{{ ruler.map(p=>p.label+' '+fmt(p.value)).join('　') }}</small>
        <details v-for="z in levels" :key="z.label">
          <summary><b :class="z.kind==='peak'?'danger':'green'">{{ z.label }}</b>　{{ fmt(z.low) }} – {{ fmt(z.high) }}　{{ z.strength.grade }} {{ z.strength.score }}</summary>
          <small>距离 {{ amount(z.distance) }}% · 时效 {{ z.strength.recency }} · 锚点 {{ z.strength.anchors }} · 极值 {{ z.strength.extreme }} · 反应 {{ z.strength.reaction }}</small>
          <div v-for="a in z.anchors" :key="a.time">{{ a.time }} · {{ fmt(a.price) }} · {{ a.source.includes('20')?'含前20根极值':'峰谷' }} · {{ a.confirmed }} 可确认</div>
        </details>
        <div class="guard" v-if="cost">
          成本 {{ fmt(cost) }} · {{ amount((latest.ohlc[1]/cost-1)*100) }}%
          <p v-if="guard">推演保护 {{ fmt(guard.plan.stop) }} · 目标 {{ fmt(guard.plan.target) }} · {{ guard.exit ? '触及风险线' : guard.plan.trailing ? '移动保护' : '初始保护' }}</p>
          <small>按持仓成本起算，连续监控时保护价只上移。切换或缺口后重算，未计费用，未挂单。</small>
        </div>
        <template v-if="asset==='bond'">
          <div v-if="!position"><b>买入评估 · {{ gate.blocked?'待核验':'观察' }}</b>　正股涨跌 {{ amount(tick?.stock_chg) }}%</div>
          <div>转股价值 {{ amount(tick?.convert_value) }} · 五档深度未接入</div>
          <el-button v-if="position" size="small" :disabled="half<10" @click="preview({key:'卖出',price:latest.ohlc[1],detail:'减仓 50%'})">减仓 50% 草稿</el-button>
          <el-button v-else size="small" @click="preview({key:'B',price:latest.ohlc[1],detail:'观察价'})">查看工作台草稿</el-button>
        </template>
        <p>成交量　{{ amount(latest.volume,0) }} {{ latest.unit }} · {{ volumeText(latest.ratio) }}</p>
        <p>MACD　{{ fmt(latest.hist) }} · {{ plan.indicators[0] }}</p>
        <p>KDJ　{{ [latest.k,latest.d,latest.j].map(v=>amount(v,1)).join(' / ') }} · {{ plan.indicators[1] }}</p>
        <p>RSI　{{ amount(latest.rsi,1) }} · {{ plan.indicators[2] }}</p>
      </aside>
    </div>
    <AdvisorDraft v-model="draft" :code="code" :name="data.profile?.name" :at="data.as_of"
      :available="position?.available" :warning="gate.codes.map(c=>c.message).join(' · ')" />
    <el-drawer v-model="details" append-to-body size="min(620px,96vw)" title="推演依据 · 仅限当前图表">
      <p v-for="r in gate.codes" :key="r.code">{{ r.level }} · {{ r.code }} · {{ r.message }}</p>
      <p>{{ policy?.version }} · {{ policy?.operator }} · 生效 {{ policy?.effective_from }} · {{ gate.kind }}（未分类按平衡型展示）</p>
      <p v-if="data.evidence?.review.source">复核依据 {{ data.evidence.review.source }} · {{ data.evidence.review.operator }} · {{ data.evidence.review.reviewed_at }}</p>
      <p v-if="gate.limits">强赎预警 {{ gate.limits.callDays }}/30 或距已核实计数门槛 ≤ {{ gate.limits.callRemaining }} 天，退出核对 ≤ {{ gate.limits.exitDays }} 交易日。下修观察 {{ gate.limits.resetDays }}/30，拒绝后弱势 ≥ {{ gate.limits.weakDays }} 天或剩余不足 {{ gate.limits.floorMonths }} 个月且底价受限时警示。溢价超过 {{ gate.limits.premium }}% 且（振幅 ≥ {{ gate.limits.swing }}% 或量比 ≥ {{ gate.limits.hotRatio }}），溢价变动 ≥ {{ gate.limits.drop }} 个百分点。</p>
      <TurnPanel :turns="turns" />
    <details class="method"><summary>价区、量能与指标口径 · 仅供复核</summary>
      <p>本周期前 125 根内，峰谷左右各 {{ interval.lookbackRight }} 根确认，间隔至少 {{ interval.minDistance }} 根，合并前 20 根极值。半宽为前 14 根 ATR 的 15%（前收的 0.03% 至 0.5%）。评分按锚点 45、时效 20、极值 10、两根反应 25，70 起强、45 起中。色带是当前价区回覆历史，不能作为历史信号。</p>
      <p>三角标在拐点根，红绿为量价确认，金色为候选或仅价格确认。确认时间见悬停。MACD 12/26/9 双倍柱，KDJ 9/3/3，RSI 14（沿用项目无损失时取 50），只描述状态。均线按根数计算。</p>
      <p>最新量源 {{ latest.provider || '未知' }} · {{ latest.base }} 分钟。量柱仅显示与末根同源同单位同子周期的数据，同段前 5 日均量为基准，1.5 倍起视为放量。监控只同步行情，不代表券商账户更新。</p>
      <p v-if="data.profile">正股按首个共同收盘点等比例叠加，缺失不补。历史溢价按档案转股价 {{ amount(data.profile.convert_price) }}（{{ data.profile.updated_at }}）固定估算，未还原历次调价，盘口数量未接入。</p>
    </details>
    </el-drawer>
  </template>
</template>
<style scoped>
.gate { font-size:12px; color:var(--el-text-color-secondary); background:var(--el-fill-color-light); padding:3px 8px; }
.ticker { display:flex; flex-wrap:wrap; align-items:center; gap:4px 16px; color:var(--el-text-color-secondary); margin:4px 0; }
strong { font-size:15px; color:var(--el-text-color-primary); }
.desk { display:grid; grid-template-columns:minmax(0,1fr) clamp(275px,21vw,390px); gap:14px; margin-top:10px; }
.center { min-width:0; }
aside { background:var(--el-fill-color-light); border-radius:8px; padding:12px; font-size:12px; overflow:auto; max-height:clamp(460px,56vh,840px); }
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
@media(max-width:1240px) { .desk { grid-template-columns:minmax(0,1fr); } aside { max-height:none; } }
@media(prefers-reduced-motion:no-preference) { .pulse { animation:light 1.3s ease-in-out 3; } @keyframes light { from { background:var(--el-color-primary-light-7); } } }
</style>
