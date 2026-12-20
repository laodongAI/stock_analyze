<script setup lang="ts">
import {computed,ref} from "vue";
import {freshness} from "@/utils/riskFreshness";
import {amount} from "@/api/risk";
import {instructions,isFresh,type Depth,type Notices,type evaluateContext,type Memory,type stockState} from "@/utils/resonance";
import type {MinuteData} from "@/utils/intraday";
const props=defineProps<{data:MinuteData;depth?:Depth;news?:Notices;now:number;result:ReturnType<typeof evaluateContext>;
  memory:Memory;levels:ReturnType<typeof stockState>;cooldown:number;feedError:string}>();
const open=ref(false);
const delayed=computed(()=>freshness(props.data.as_of,props.now,Number(props.data.period)*60));
const resale=computed(()=>props.result.sellback??props.data.evidence?.sellback);
const countdown=computed(()=>{
  const period=resale.value;
  if(!period)return "";
  const today=new Date(props.now).toLocaleDateString("sv-SE",{timeZone:"Asia/Shanghai"});
  const remaining=(d:string)=>(Date.parse(d)-Date.parse(today))/86400000;
  if(today<period[0])return "距开始 "+remaining(period[0])+" 天";
  if(today>period[1])return "已结束";
  return "距结束 "+remaining(period[1])+" 天";
});
const c=computed(()=>props.data.context);
const series=computed(()=>c.value?[...c.value.indices,c.value.sector,c.value.stock]:[]);
const map=computed(()=>props.memory.action==="BLOCK"?undefined:props.result.projection);
const book=computed(()=>props.depth?.bond);
const broker=computed(()=>props.depth?.broker);
const fresh=computed(()=>isFresh(book.value?.time,props.now));
const pct=(n?:number|null)=>n==null?"—":(n>0?"+":"")+amount(n)+"%";
const band=(v:number[])=>v.map(x=>amount(x,3)).join(" – ");
function path(values:number[]){
  const low=Math.min(...values),span=Math.max(...values)-low;
  return values.map((v,i)=>[i*90/(values.length-1||1),21-19*(v-low)/(span||1)].join(",")).join(" ");
}
const narrative=computed(()=>{
  const stock=c.value?.stock.change, sector=c.value?.sector.change, breadth=c.value?.indices.filter(i=>(i.change??0)>0).length;
  const prior=[...props.data.bars].reverse().find(b=>b.time.slice(0,10)<props.data.as_of.slice(0,10));
  const close=props.data.bars.at(-1)?.ohlc[1];
  const bond=prior && close?(close/prior.ohlc[1]-1)*100:null;
  const lines:string[]=[];
  if(c.value?.indices.every(i=>i.change!=null))lines.push("三大指数 "+breadth+" 涨 "+(3-breadth!)+" 平或跌");
  if(stock!=null && sector!=null)lines.push("正股"+(stock>=sector?"强于":"弱于")+"行业 "+amount(Math.abs(stock-sector))+" 个百分点");
  if(stock!=null && bond!=null && stock<0 && bond>stock)lines.push("转债相对抗跌，复核溢价回吐风险");
  if(props.levels?.broken)lines.push("正股连续收破支撑");
  else if(props.levels?.breakout)lines.push("正股连续突破阻力");
  else if(props.levels && props.levels.buffer<0)lines.push("支撑下方，等待二次确认");
  return lines.join(" · ");
});
</script>
<template>
  <section class="resonance">
    <div class="headline">
      <b :class="memory.action==='BLOCK'?'risk':'accent'">{{ memory.action }} · {{ result.score?amount(result.score.total,1)+'/100':'缺证不评分' }}</b>
      <span>{{ instructions[memory.action] }}</span>
      <span v-if="memory.since">恢复观察 {{ Math.max(0,Math.ceil(cooldown-(now-memory.since)/1000)) }} 秒</span>
      <slot/>
    </div>
    <div v-if="result.score">指数 / 行业 / 正股 / 转债　{{ result.score.parts.map(n=>amount(n,1)).join(' / ') }}　背离扣 {{ amount(result.score.penalties[0],1) }} · 条款扣 {{ amount(result.score.penalties[1],1) }}</div>
    <div v-if="result.score?.reasons.length" class="accent">{{ result.score.reasons.join(" · ") }}</div>
    <div class="metrics">
      <div><small>溢价分位</small><b>{{ map?'P'+map.rank:'待核' }}</b><small>{{ c?.history.length??0 }}/20 日</small></div>
      <div><small>股债背离</small><b>{{ result.score?amount(result.score.penalties[0],1)+' 分':'待核' }}</b><small>最多扣 25 分</small></div>
      <div :class="{accent:result.call || resale}"><small>条款日历</small><b>{{ result.call?'强赎实施':resale?'回售':'待核' }}</b><small>{{ result.call?'限退出核对':countdown||'暂无确认窗口' }}</small></div>
    </div>
    <div v-if="resale" class="timeline">回售 {{ resale.join(' 至 ') }}{{ result.paused?' · 暂停转股':news?.items.some(n=>n.fields.conversion_paused)?' · 期间暂停转股':'' }}</div>
    <div class="markets" :class="{aged:delayed.stale}">
      <div v-for="s in series" :key="s.code" :title="s.code+' · '+(s.time||'缺行情')">
        <span>{{ s.name }}</span>
        <svg v-if="s.trend" viewBox="0 0 92 24" aria-label="近20根收盘走势"><polyline :points="path(s.trend)" fill="none" stroke="currentColor" stroke-width="2"/></svg>
        <small v-else>未对齐</small>
        <span>{{ amount(s.price,2) }}</span>
        <b :class="!delayed.stale && (s.change??0)>0?'risk':!delayed.stale && (s.change??0)<0?'down':''">{{ pct(s.change) }}</b>
      </div>
    </div>
    <div class="context-copy" :class="{aged:delayed.stale}">{{ data.as_of.slice(5,16) }} 收盘 · {{ narrative }}</div>
    <div v-if="levels" :class="{aged:delayed.stale}">正股 S1 <b :class="{down:!delayed.stale}">{{ band([levels.support.low,levels.support.high]) }}</b>
      　R1 <b :class="{risk:!delayed.stale}">{{ band([levels.resistance.low,levels.resistance.high]) }}</b>　距支撑下沿 {{ amount(levels.buffer) }} ATR
      <span v-if="result.pending" class="accent"> · 调价未生效</span></div>
    <div v-if="map">转债折算 · 防守 {{ band(map.conservative) }}（{{ pct(map.downside) }}） · 弹性 {{ band(map.base) }} · 阻力 {{ band(map.ceiling) }} · 溢价分位 P{{ map.rank }}</div>
    <div v-if="result.concentrated" class="risk">集中度超限 · 单券 {{ amount(result.weight) }}% · 同行业 {{ amount(result.sectorWeight) }}%</div>
    <button class="check" @click="open=true">核验清单 · {{ result.issues.length }} 项待核 <span>五档 / 委托 / 公告 ›</span></button>
    <el-drawer v-model="open" title="四维核验与证据" append-to-body size="min(780px,96vw)">
      <h3 v-if="result.issues.length" class="risk">阻断项</h3>
      <ul><li v-for="item in result.issues" :key="item">{{ item }}</li></ul>
      <h3>行情与委托</h3>
      <p>指数快照</p>
      <p v-for="i in c?.indices" :key="i.code">{{ i.name }} · {{ pct(depth?.indices[i.code]?.change) }} · {{ depth?.indices[i.code]?.time||'缺失' }} · {{ freshness(depth?.indices[i.code]?.time,now,15).text }}</p>
      <p v-if="feedError">{{ feedError }}</p>
      <div class="evidence">
        <div><b>新浪五档 · 价 / 张</b><p>{{ book?.time||'无快照' }} · {{ fresh?'15 秒内':'已过期或缺失' }} · 价差 {{ amount(book?.spread) }} 基点</p>
          <table :class="{aged:!fresh}"><tbody><tr v-for="i in 5" :key="i"><td>买{{ i }}</td><td>{{ amount(book?.bids[i-1]?.[0],3) }}</td><td>{{ amount(book?.bids[i-1]?.[1],0) }}</td>
            <td>卖{{ i }}</td><td>{{ amount(book?.asks[i-1]?.[0],3) }}</td><td>{{ amount(book?.asks[i-1]?.[1],0) }}</td></tr></tbody></table>
          <p>正股快照 {{ depth?.stock?.time }}　{{ amount(depth?.stock?.price) }} · {{ pct(depth?.stock?.change) }}</p>
        </div>
        <div><b>东方财富 · 券商委托</b>
          <p>{{ broker?.as_of||'无同步时间' }} · {{ broker?.reason||'未核验' }}</p>
          <p v-for="(o,i) in broker?.orders" :key="i">{{ o.side }} {{ amount(o.price,3) }} × {{ o.num }} · {{ o.status }} · {{ o.matched?'同步时成交数相符':'待核' }} · 在途 {{ isFresh(broker?.as_of??undefined,now)?o.remaining??'未知':'待核' }}</p>
          <p>仅核对已同步的当日记录。未证明完整覆盖时，禁止将空表视为零委托。</p>
          <b>巨潮资讯 · 近 90 日</b>
          <p>检索 {{ news?.fetched??'—' }} / {{ news?.total??'未知' }} {{ news?.search_complete?'':'· 覆盖待核' }}，最多核对 4 份正文前两页。未覆盖部分须人工核实。</p>
          <p v-for="n in news?.items" :key="n.url"><a :href="n.url" target="_blank" rel="noopener noreferrer" :title="n.sha256">{{ n.day }} {{ n.title }}</a> · {{ n.fields.no_call_notice?'不强赎公告':n.fields.sellback?'回售期间'+(n.fields.conversion_paused?'停止转股':''):n.fields.call?'赎回执行':n.fields.new_conversion?'转股价调整':'待核' }}</p>
        </div>
      </div>
      <p v-if="map">转股比例 {{ amount(map.ratio,5) }}　当前溢价 {{ pct(map.current) }}　20 日 P20 {{ pct(map.p20) }}　中位 {{ pct(map.target) }}　回归中位的价差 {{ pct(map.reprice) }}</p>
      <p v-if="depth?.breadth">行业上涨 {{ depth.breadth.rising }}/{{ depth.breadth.total }} · {{ depth.breadth.leader_broken?'龙头断板':'龙头未断板' }} · {{ depth.breadth.source }} {{ depth.breadth.time }}</p>
      <p>cb-risk-v1 · 涨跌按同刻收盘相对前一交易日收盘。指数均价以日内典型价按量加权估算。正股连续两根收盘越界，且量比 ≥ 1.5 或超出 0.25 ATR 才确认。评分权重为指数 20%、行业 20%、正股 30%、转债 30%，背离和条款分别最多扣 25 分。动作仅供复核。</p>
    </el-drawer>
  </section>
</template>
<style scoped>
.resonance{font-size:12px;line-height:1.55;margin-bottom:6px;}
.headline{display:flex;align-items:center;gap:2px 9px;flex-wrap:wrap;}
.headline b{font-size:15px;}
.headline span{order:2;width:100%;color:var(--el-text-color-secondary);}
.headline :deep(button){margin-left:auto;}
.metrics{display:grid;grid-template-columns:1fr 1fr 1.2fr;gap:5px;margin:8px 0;}
.metrics>div{padding:6px 8px;border-radius:5px;background:var(--el-fill-color-light);}
.metrics b,.metrics small{display:block;}
.metrics small{font-size:11px;color:var(--el-text-color-secondary);}
.metrics b{font-size:14px;}
.timeline{padding:4px 7px;border-left:2px solid currentColor;color:var(--el-color-warning);background:var(--el-color-warning-light-9);}
.markets{margin:6px 0;}
.markets>div{display:grid;grid-template-columns:1.25fr 1fr 1fr 1fr;gap:4px;align-items:center;text-align:right;line-height:1.75;}
.markets>div>span:first-child{text-align:left;}
.aged{color:var(--el-text-color-secondary)}
.context-copy{margin-bottom:4px;}
svg{width:100%;height:18px;color:var(--el-color-primary);}
.aged svg{color:inherit;}
.check{display:flex;justify-content:space-between;align-items:center;width:100%;border:0;border-top:1px solid var(--el-border-color-lighter);background:none;color:inherit;cursor:pointer;font:inherit;margin-top:6px;padding:6px 0 0;}
.check span{color:var(--el-color-primary);}
ul{padding-left:20px;line-height:1.85;}
summary,a{cursor:pointer;color:var(--el-color-primary);}
.risk{color:var(--el-color-danger)}.down{color:var(--el-color-success-dark-2)}.accent{color:var(--el-color-warning)}
.evidence{display:grid;grid-template-columns:1fr 1.35fr;gap:20px;}
table{width:100%;font-variant-numeric:tabular-nums;}td{text-align:right;padding:2px 3px;}p{margin:5px 0;}
@media(max-width:950px){.markets{grid-template-columns:repeat(2,1fr)}.evidence{grid-template-columns:1fr}}
</style>
