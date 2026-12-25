<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useECharts } from "@/composables/useECharts";
import { useAdvisorDisplay } from "@/composables/useAdvisorDisplay";
import type { MinuteData, Turn } from "@/utils/intraday";
import type { PriceZone } from "@/utils/swing";
import type { Badge, crossing } from "@/utils/advisorGate";
import type { projection } from "@/utils/resonance";
import { amount } from "@/api/risk";

const props = defineProps<{ data:MinuteData; levels:(PriceZone & {label:string})[]; turns:Turn[]; badges:Badge[];
  blocked:boolean; pulse:string; cross?:ReturnType<typeof crossing>; hot:boolean; exitOnly:boolean;
  projection?:ReturnType<typeof projection> }>();
const emit=defineEmits<{draft:[item:Badge]}>();
const {history,showHints}=useAdvisorDisplay();
const glyph={B:"△",TP:"⚐",SL:"◇",成本:"┄",卖出:"▽"};
function color(item:Badge) {
  if(props.exitOnly && item.key==="卖出") return "#ed4e60";
  return props.blocked || item.key==="成本" ? "#9098a3" :
    ({B:"#0dac77",TP:"#dd9415",SL:"#f25a35",卖出:"#ed4e60"})[item.key];
}
const el = ref<HTMLDivElement>();
const { chart, setOption } = useECharts(el, "risk.minute");
const pulseY=ref<number>();
function positionPulse() {
  const c=chart.value;
  const y=c && props.pulse && props.cross ? c.convertToPixel({yAxisIndex:0},props.cross.price) : null;
  pulseY.value=typeof y==="number" && c && y>=c.getHeight()*0.04 && y<=c.getHeight()*0.49 ? y : undefined;
}
watch(()=>props.pulse,positionPulse,{flush:"post"});
const indicator = ref("MACD"), overlay = ref(true), bands = ref(true);
const mapped = ref(false);
const dark = ref(false);
const theme = new MutationObserver(() => { dark.value = document.documentElement.classList.contains("dark"); });
const red="#e55555", green="#11a479", gold="#d99520", blue="#4899f7", violet="#ac7aea";
const conversion = computed(() => props.data.profile?.convert_price || 0);
const value = (stock: number|null) => stock && conversion.value > 0 ? stock * 100 / conversion.value : null;
const premium = (stock:number|null, close:number) => {
  const v = value(stock);
  return v ? (close/v-1)*100 : null;
};
const colors = [gold,blue,violet];
const first = computed(() => props.data.bars.find(b => b.stock && b.stock>0));

function draw(reset = false) {
  const { bars, forming } = props.data;
  const text = dark.value ? "#bbc5d4" : "#58677c", grid = dark.value ? "#28333f" : "#edf0f5";
  const times = bars.map(b => b.time);
  if (forming) times.push(forming.ends);
  const line = (name:string, axis:number, data:(number|null)[], color:string) => ({
    name, type:"line", xAxisIndex:axis, yAxisIndex:axis, showSymbol:false, data,
    lineStyle:{ width:1.35, color }, itemStyle:{ color },
  });
  const tail = bars.at(-1)!;
  const comparable = (b:typeof tail) => b.unit === tail.unit && b.provider === tail.provider && b.base === tail.base;
  const labels = props.levels.filter(z => bands.value).map(z => ({
    name:z.label, yAxis:z.center, lineStyle:{ color:z.kind === "peak" ? red : green, width:1, type:"dashed" },
    label:{ formatter:z.label, color:z.kind === "peak" ? red : green, position:"end" },
  }));
  const refBands=props.projection && mapped.value && !props.blocked ? [
    ["正股折算·防守",props.projection.conservative], ["正股折算·弹性",props.projection.base],
    ["正股折算·阻力",props.projection.ceiling],
  ] as const : [];
  if (showHints.value) for (const item of props.badges) {
    const muted=props.blocked || item.key==="成本";
    labels.push({name:item.key,yAxis:item.price,lineStyle:{color:color(item),width:muted?1:1.6,
      type:muted || item.key==="TP"?"dashed":"solid"},
      label:{formatter:glyph[item.key]+" 推演 "+item.key+" "+amount(item.price,3),
        color:color(item),position:"insideStartTop"}});
  }
  if (showHints.value && props.cross && !props.blocked && ["S1","R1"].includes(props.cross.key)) {
    labels.push({name:"穿越",yAxis:props.cross.price,lineStyle:{color:gold,width:1.5,type:"solid"},
      label:{formatter:"推演 · 原 "+props.cross.key,color:gold,position:"insideEndTop"}});
  }
  const ma = [5,10,20].map((n,i) => line("MA"+n,0,bars.map((_,j) => j+1 < n ? null :
    bars.slice(j+1-n,j+1).reduce((sum,b) => sum+b.ohlc[1],0)/n),colors[i]));
  const plots = indicator.value === "MACD" ? [
    { type:"bar", name:"MACD", xAxisIndex:2, yAxisIndex:2, data:bars.map(b => ({
      value:b.hist, itemStyle:{color:(b.hist ?? 0)>=0 ? red : green} })) },
    line("DIF",2,bars.map(b=>b.dif),gold), line("DEA",2,bars.map(b=>b.dea),blue)
  ] : indicator.value === "KDJ" ? (["k","d","j"] as const).map((key,i) =>
    line(key.toUpperCase(),2,bars.map(b=>b[key]),colors[i])) :
    [line(indicator.value,2,bars.map(b => indicator.value === "RSI" ? b.rsi : premium(b.stock,b.ohlc[1])),blue)];
  const base = first.value;
  const stock = line("正股等幅",0,bars.map(b => overlay.value && base?.stock && b.stock ?
    b.stock/base.stock*base.ohlc[1] : null),"#16b5c7");
  // 结构拐点只作为买/卖观察点，不代表策略下单或真实成交。
  const marks = props.turns.filter(t=>history.value && (t.confirmed || t.status==="候选")).map(t=>{
    const label=t.status==="量价确认" ? (t.up ? "买点观察 · 量价确认" : "卖点观察 · 量价确认")
      : (t.up ? "买点候选" : "卖点候选");
    const markColor=t.status==="量价确认" ? (t.up ? red : green) : gold;
    return {
      coord:[t.time,t.price], name:label, symbol:"triangle", symbolSize:11,
      symbolRotate:t.up ? 0 : 180, symbolOffset:[0,t.up ? 10 : -10],
      itemStyle:{color:markColor},
      label:{show:true,formatter:label,position:t.up?"bottom":"top",fontSize:9,color:markColor},
    };
  });
  function tip(items:{axisValue:string}[]) {
    const i = times.indexOf(items[0]?.axisValue);
    const b = bars[i];
    if (!b) return forming ? "形成中 · 截至 " + forming.time + "\n收 " + amount(forming.ohlc[1],3) : "";
    const turn = props.turns.find(t => t.time === b.time);
    return [b.time, "开 " + amount(b.ohlc[0],3) + "   收 " + amount(b.ohlc[1],3),
      "高 " + amount(b.ohlc[3],3) + "   低 " + amount(b.ohlc[2],3),
      "量 " + amount(b.volume,0) + (b.unit||"") + "   量比 " + amount(b.ratio),
      "DIF / DEA / 柱   " + [b.dif,b.dea,b.hist].map(x=>amount(x,3)).join(" / "),
      "K / D / J   " + [b.k,b.d,b.j].map(x=>amount(x)).join(" / ") + "   RSI " + amount(b.rsi),
      b.stock ? "正股 " + amount(b.stock) + "   估算转股价值 " + amount(value(b.stock)) +
        "   溢价 " + amount(premium(b.stock,b.ohlc[1])) + "%" : "",
      turn ? (turn.up ? "买点观察 " : "卖点观察 ") + turn.status + " · " + (turn.confirmed || "") : "",
    ].filter(Boolean).join("\n");
  }
  const indexes = [0,1,2];
  const previousZoom=(chart.value?.getOption()?.dataZoom as {start:number;end:number}[]|undefined)?.[0];
  const zoom = reset ? { start:previousZoom?.start??Math.max(0,100-8500/times.length), end:previousZoom?.end??100 } : {};
  setOption({
    animation:false, axisPointer:{link:[{xAxisIndex:"all"}]},
    tooltip:{trigger:"axis", confine:true, renderMode:"richText", formatter:tip, axisPointer:{type:"cross"}},
    grid:[["4%","45%"],["54%","14%"],["74%","15%"]].map(([top,height]) => ({top,height,left:66,right:43})),
    xAxis:indexes.map(i=>({ type:"category", gridIndex:i, data:times, axisTick:{show:false},
      axisLabel:{show:i===2,color:text,hideOverlap:true,formatter:(s:string)=>s.slice(5,16)}, axisLine:{lineStyle:{color:grid}} })),
    yAxis:indexes.map(i=>({ type:"value", gridIndex:i, scale:i!==1, splitNumber:i?2:5,
      axisLabel:{color:text,hideOverlap:true,formatter:(v:number)=>i===1 && v>=10000 ? (v/10000).toFixed(1)+"万" : String(+v.toFixed(3))},
      splitLine:{lineStyle:{color:grid}} })),
    dataZoom:[{type:"inside",xAxisIndex:indexes,...zoom},{type:"slider",xAxisIndex:indexes,height:17,bottom:1,...zoom}],
    series:[
      {type:"candlestick", name:"K线", data:[...bars.map(b=>b.ohlc),...(forming?[{value:forming.ohlc,
        itemStyle:{color:gold,color0:gold,borderColor:gold,borderColor0:gold,opacity:0.55}}]:[])],
        itemStyle:{color:red,color0:green,borderColor:red,borderColor0:green},
        markLine:{silent:false,symbol:"none",data:labels}, markPoint:{silent:true,data:marks},
        markArea:{silent:true,data:[...(bands.value ? props.levels.map(z=>[
          {yAxis:z.low,itemStyle:{color:z.kind==="peak"?red:green,opacity:0.09}},{yAxis:z.high}]) : []),
          ...refBands.map(([name,zone])=>[{name,yAxis:zone[0],itemStyle:{color:violet,opacity:.14},
            label:{color:violet,position:"insideRight",fontSize:10}}, {yAxis:zone[1]}])]}},
      ...ma,stock,
      {type:"bar",name:"成交量",xAxisIndex:1,yAxisIndex:1,data:bars.map(b=>({
        value:comparable(b)?b.volume:null, itemStyle:{color:b.ohlc[1]>=b.ohlc[0]?red:green,
          opacity:(b.ratio??0)>=1.5?1:0.55} }))},
      line("同段五日均量",1,bars.map(b=>comparable(b)?b.baseline:null),gold), ...plots,
    ],
  }, !reset);
}
function focus(time:string) {
  const i = props.data.bars.findIndex(b => b.time === time);
  if (i < 0) return;
  chart.value?.dispatchAction({type:"dataZoom",startValue:Math.max(0,i-50),endValue:Math.min(props.data.bars.length-1,i+10)});
  chart.value?.dispatchAction({type:"showTip",seriesIndex:0,dataIndex:i});
}
defineExpose({focus});
watch([indicator],()=>draw(true));
watch([() => props.data.bars, () => props.data.forming, overlay,bands,showHints,history,dark,mapped,
  ()=>JSON.stringify(props.projection),()=>JSON.stringify(props.badges),()=>props.blocked,()=>props.cross],()=>draw());
onMounted(()=>{
  dark.value = document.documentElement.classList.contains("dark");
  theme.observe(document.documentElement,{attributes:true,attributeFilter:["class"]});
  draw(true);
  chart.value?.on("finished",positionPulse);
  chart.value?.on("click",e=>{
    if(e.componentType!=="markLine") return;
    const item=props.badges.find(b=>b.key===e.name);
    if(item && item.key!=="成本") emit("draft",item);
  });
});
onUnmounted(()=>theme.disconnect());
</script>
<template>
  <div class="controls">
    <el-radio-group v-model="indicator" size="small" aria-label="副图指标">
      <el-radio-button v-for="item in ['MACD','KDJ','RSI',...(conversion ? ['溢价率'] : [])]" :key="item" :value="item">{{ item }}</el-radio-button>
    </el-radio-group>
    <el-checkbox v-model="bands" size="small">价区</el-checkbox>
    <el-checkbox v-if="data.profile" v-model="overlay" size="small">正股等幅</el-checkbox>
    <el-checkbox v-model="showHints" size="small">推演 · 未挂单</el-checkbox>
    <el-popover trigger="click" placement="bottom-end" :width="228">
      <template #reference><el-button size="small" link type="primary">图层与预警 ▾</el-button></template>
      <div class="layers">
        <el-checkbox v-if="data.profile" v-model="mapped" :disabled="!projection" size="small">正股折算{{ projection?'':' · 待核' }}</el-checkbox>
        <el-checkbox v-model="history" size="small">历史拐点</el-checkbox>
        <slot name="settings"/>
      </div>
    </el-popover>
  </div>
  <slot />
  <div v-if="showHints && (badges.length || hot || cross)" class="badges" :class="{muted:blocked}">
    <span v-if="blocked">待核验</span>
    <strong v-if="hot" :style="{color:gold}">溢价过高·慎追</strong>
    <strong v-if="cross && !blocked" :class="{pulse:!!pulse}" :style="{color:gold}">推演 {{ cross.key }} 触发 · {{ amount(cross.price,3) }}</strong>
    <button v-for="item in badges" :key="item.key" :class="{pulse:pulse===item.key && !blocked}" :disabled="item.key==='成本'"
      :style="{color:color(item)}" @click="emit('draft',item)">
      {{ glyph[item.key] }} 推演 {{ item.key }} {{ amount(item.price,3) }} · {{ item.detail }}
    </button>
  </div>
  <div class="plot">
    <div ref="el" class="graph" role="img" aria-label="分钟 K 线、价区、成交量与联动指标" />
    <div aria-hidden="true" v-if="showHints && pulse && !blocked && pulseY!=null" class="pulse-line"
      :style="{top:pulseY+'px',color:pulse==='SL'?'#f25a35':gold}"></div>
    <div class="key"><span :style="{color:gold}">MA5</span>　<span :style="{color:blue}">MA10</span>　<span :style="{color:violet}">MA20</span>　<span v-if="first && overlay" style="color:#16b5c7">正股</span></div>
    <div class="key vol">成交量 {{ data.bars.at(-1)?.unit || '口径未知' }}　<span :style="{color:gold}">同段五日均量</span></div>
    <div class="key aux">{{ indicator }}　{{ indicator === 'KDJ' ? 'K / D / J' : indicator === 'MACD' ? 'DIF / DEA / 柱' : '' }}</div>
    <div class="key aux">买点观察 / 卖点观察：已确认拐点或候选拐点，非成交记录；支撑 / 阻力水平线保留。</div>
  </div>
</template>
<style scoped>
.badges { display:flex; align-items:center; gap:5px; flex-wrap:wrap; margin:4px 0; font-size:12px; }
.muted { background:var(--el-fill-color-light); color:var(--el-text-color-secondary); padding:3px 6px; }
.pulse-line { position:absolute; pointer-events:none; left:66px; right:43px; opacity:0; border-top:2px solid; }
@media(prefers-reduced-motion:no-preference) { .pulse-line {animation:glow 1.3s ease-in-out 3;} @keyframes glow {50% {opacity:.8; box-shadow:0 0 6px currentColor;}} }
.badges button { cursor:pointer; background:transparent; border:1px dashed currentColor; border-radius:4px; font-size:12px; padding:3px 7px; }
@media(prefers-reduced-motion:no-preference) { .pulse { animation:ping 1.3s ease-in-out 3; } @keyframes ping { 50% { box-shadow:0 0 8px currentColor; } } }
.controls { display:flex; flex-wrap:wrap; gap:4px 12px; align-items:center; }
.controls :deep(.el-checkbox) { margin:0; }
.layers{display:grid;gap:6px;justify-items:start}
.plot { position:relative;flex:1;min-height:355px; }
.graph { height:100%; width:100%;position:absolute;inset:0; }
.key { position:absolute; top:0; left:66px; font-size:11px; pointer-events:none; }
.vol { top:49.5%; }
.aux { top:69%; }
</style>
