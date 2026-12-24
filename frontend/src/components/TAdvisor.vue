<script setup lang="ts">
import {computed,ref,watch} from 'vue';
import {amount,type RiskReport} from '@/api/risk';
import {evaluateT,T_LABEL,T_VERSION,simulatedLeg,completeLeg,type TSeries,type TLeg,type TTrade} from '@/utils/intradayTStrategy';
import {isFresh,type Action,type Depth} from '@/utils/resonance';
import type {Tick} from '@/utils/intraday';
const props=defineProps<{series:TSeries;now:number;gate:Action;evidence:boolean;position?:RiskReport['positions'][number];cash:number;tick:Tick|null;book?:Depth['bond'];code:string;account:string}>();
const emit=defineEmits<{focus:[time:string]}>();
type Audit={at:string;action:string;reason:string;five:string;fifteen:string;quote:string;price:number;quantity:number;version:string;gate:string;indicators:ReturnType<typeof evaluateT>['flags'];ratio:number|null;vwap:number|null;obv:number|null;depth: number};
type Paper={day:string;count:number;open?:TLeg;trades:TTrade[];events:Audit[];last:string};
const date=computed(()=>new Date(props.now).toLocaleString('sv-SE',{timeZone:'Asia/Shanghai'}));
const key=`risk-t-paper/${T_VERSION}/${props.account}/${props.code}`;
const blank=():Paper=>({day:date.value.slice(0,10),count:0,trades:[],events:[],last:''});
const load=():Paper=>{try {const v=JSON.parse(localStorage.getItem(key)??'null');if(v&&Array.isArray(v.trades)&&Array.isArray(v.events))return v;}catch{}return blank();};
const paper=ref<Paper>(load());
const enabled=ref(false), problem=ref('');
const count=computed(()=>paper.value.day===date.value.slice(0,10)?paper.value.count:0);
const input=computed(()=>({series:props.series,at:date.value,gate:props.gate,evidence:props.evidence,quantity:props.position?.quantity??0,available:props.position?.available??NaN,cash:props.cash,count:count.value,failed:paper.value.trades.some(t=>t.ended.startsWith(date.value.slice(0,10))&&t.net<0),open:paper.value.open,price:props.tick?.price}));
const signal=computed(()=>evaluateT(input.value));
const labels=(ok:boolean|null)=>ok===null?'待核':ok?'满足':'未满足';
const realized=computed(()=>paper.value.trades.reduce((n,t)=>n+t.net,0));
const volumeState=computed(()=>{const r=signal.value.ratio;return r==null?"口径缺失":r<.8?"缩量":r<1.5?"正常":r<2.5?"异动":r<5?"明显放量":"急剧放量";});
function exportAudit(){const url=URL.createObjectURL(new Blob([JSON.stringify({version:T_VERSION,code:props.code,...paper.value},null,2)],{type:"application/json"}));const a=document.createElement("a");a.href=url;a.download=props.code+"-intraday-t.json";a.click();URL.revokeObjectURL(url);}
function store(next:Paper){try{localStorage.setItem(key,JSON.stringify(next));paper.value=next;problem.value='';}catch{enabled.value=false;problem.value='浏览器记录失败，模拟已暂停';}}
watch([signal,enabled],()=>{
  if(!enabled.value||!props.evidence)return;
  const s=signal.value,p=paper.value, stamp=date.value.slice(0,10);
  if(p.day!==stamp && p.open){problem.value='存在隔日未闭合模拟腿，暂停模拟';enabled.value=false;return;}
  const state=p.day===stamp?p:{...p,day:stamp,count:0,last:''};
  if(!s.quantity||!['LOW_BUY','HIGH_SELL','BUY_BACK','CLOSE_T','STOP_T'].includes(s.action)||!props.tick)return;
  // Each completed five-minute signal is consumed once. Use the observed quote side only.
  const id=s.time+'|'+(state.open?'close':'entry');if(state.last===id||(!state.open&&state.last===s.time+'|close'))return;
  const side=state.open?(state.open.side==='buy'?'sell':'buy'):(s.action==='LOW_BUY'?'buy':'sell');
  const book=props.book, level=side==='buy'?book?.asks[0]:book?.bids[0];
  if(!book||!isFresh(book.time,props.now)||!level||!(level[0]>0)||level[1]<s.quantity)return;
  const raw=level[0];
  if(side==='buy'&&raw*s.quantity*1.01>props.cash+(state.open?.side==='sell'?state.open.price*state.open.quantity:0))return;
  const event={at:date.value,action:s.action,reason:s.reason,five:s.time,fifteen:s.confirmation,quote:book.time,price:raw,quantity:s.quantity,version:T_VERSION,gate:props.gate,indicators:s.flags,ratio:s.ratio,vwap:s.vwap,obv:s.obv,depth:level[1]};
  const next={...state,last:id,events:[...state.events,event].slice(-500)};
  if(state.open){next.trades=[...state.trades,completeLeg(state.open,raw,date.value,s.action)].slice(-500);next.open=undefined;}
  else if(s.protection!=null){next.open=simulatedLeg(side,s.quantity,raw,date.value,s.protection);next.count++;}
  else return;
  store(next);
},{flush:'post'});
</script>
<template>
  <section class="t-advisor">
    <header><b>四指标做 T · {{ T_LABEL[signal.action] }}</b><small>{{ T_VERSION }}</small></header>
    <p :class="{blocked:signal.action==='BLOCK'}">{{ signal.reason }}</p>
    <details :open="signal.action!=='BLOCK' || !!paper.open || enabled">
    <summary>{{ signal.action==='BLOCK' ? '查看历史指标与模拟记录' : '指标与模拟记录' }}</summary>
    <p :class="{aged:signal.action==='BLOCK'}">{{ signal.action==='BLOCK'?'历史参考 · ':'' }}量比 {{ amount(signal.ratio) }} · {{ volumeState }} · OBV 近5根变化 {{ amount(signal.obv,0) }} · 均价参考 {{ amount(signal.vwap,3) }}</p>
    <table v-if="signal.flags.length"><thead><tr><th>指标</th><th>低吸</th><th>高抛</th></tr></thead><tbody><tr v-for="f in signal.flags" :key="f.name"><td>{{ f.name }} {{ f.weight }}%</td><td>{{ labels(f.low) }}</td><td>{{ labels(f.high) }}</td></tr></tbody></table>
    <p v-if="signal.quantity">推演 {{ signal.quantity }} 张 · 保护 {{ amount(signal.protection,3) }} · 14:50 核对回补 · {{ Math.max(0, (14*60+50-Number(date.slice(11,13))*60-Number(date.slice(14,16)))) }} 分钟</p>
    <button v-if="signal.time" class="link" @click="emit('focus',signal.time)">5 分 {{ signal.time.slice(5,16) }} / 15 分 {{ signal.confirmation.slice(5,16) }} ›</button>
    <div class="paper"><el-checkbox v-model="enabled" size="small">实时模拟验证（本机浏览器）</el-checkbox><small>只用 15 秒内可核实买卖一档且数量充足的报价作假设成交，费用、滑点按研究配置估算，不调用券商下单。启用后才记录。</small><p>今日 {{ count }}/2 次 · 已闭合 {{ paper.trades.length }} 次 · 净收益 {{ amount(realized) }}</p><p v-if="paper.open">未闭合模拟腿 {{ paper.open.side==='buy'?'先买':'先卖' }} {{ paper.open.quantity }} 张 · {{ amount(paper.open.price,3) }} · {{ paper.open.time }}</p><small v-if="problem" class="blocked">{{ problem }}</small>
      <details v-if="paper.events.length"><summary>模拟记录 {{ paper.events.length }} 条</summary><el-button link size="small" @click="exportAudit">导出记录 JSON</el-button><p v-for="e in paper.events.slice(-8).reverse()" :key="e.at+e.action">{{ e.at }} · {{ e.action }} · {{ amount(e.price,3) }} × {{ e.quantity }} · {{ e.gate }}</p></details></div>
    </details>
  </section>
</template>
<style scoped>
.t-advisor{border:1px solid var(--el-border-color-lighter);border-radius:5px;padding:9px;margin:8px 0;font-size:12px}.t-advisor header{display:flex;justify-content:space-between;gap:6px}.t-advisor p{margin:5px 0}.t-advisor small{color:var(--el-text-color-secondary);display:block}.blocked{color:var(--el-color-danger)}.aged{color:var(--el-text-color-secondary)}table{width:100%;text-align:left;border-collapse:collapse}td,th{padding:3px;border-bottom:1px solid var(--el-border-color-lighter)}.paper{border-top:1px solid var(--el-border-color-lighter);margin-top:7px;padding-top:4px}.link{border:none;background:none;color:var(--el-color-primary);padding:2px 0;cursor:pointer}
</style>
