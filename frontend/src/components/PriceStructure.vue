<script setup lang="ts">
import { computed, ref, watch } from "vue";
import RiskCandidates from "@/components/RiskCandidates.vue";
import ConvertibleBondSelector from "@/components/ConvertibleBondSelector.vue";
import MinuteStructure from "@/components/MinuteStructure.vue";
import AdvisorDraft from "./AdvisorDraft.vue";
import { useAdvisorDisplay } from "@/composables/useAdvisorDisplay";
import type { Badge } from "@/utils/advisorGate";
import { advanceProtection, protection } from "@/utils/structureStrategy";
import TurnPanel from "@/components/TurnPanel.vue";
import { turningPoints } from "@/utils/intraday";
import StructureReview from "@/components/StructureReview.vue";
import { apiGet } from "@/api/http";
import { amount, type RiskReport } from "@/api/risk";
import { analyseStructure, type MinutePeriod, type PriceZone, type StructureInput } from "@/utils/swing";

const props = defineProps<{ initial: string; revision?: string; manual: boolean; report?:RiskReport; ordered?:RiskReport["positions"] }>();
const emit = defineEmits<{ trial: [code: string]; signal:[code:string,period:MinutePeriod,message:string,time:string] }>();
const code = ref("");
const asset = ref<"stock" | "bond">("bond");
const lastBond = ref("");
const stockInput = ref("");
const period = ref<"daily" | MinutePeriod>("15");
const minuteCode = ref("");
const runId = ref(0);
const monitor = ref(true);
const selectedCode=computed(()=>asset.value==="bond"?code.value:"");
const eventRisk=computed(()=>props.report?.rule_results.find(r=>r.code===selectedCode.value &&
  ["EVENT_CONFLICT","SELLBACK_WINDOW","REDEMPTION"].includes(r.rule_id)));
const minute = ref<InstanceType<typeof MinuteStructure>>();
const position = computed(()=>asset.value==="bond" ? props.report?.positions.find(p=>p.code===code.value) : undefined);
function focus(symbol:string, frame:MinutePeriod, time:string) {
  if (symbol===code.value && frame===period.value && asset.value==="bond") {
    minute.value?.focus(time);
    root.value?.scrollIntoView({block:"start"});
  } else {
    period.value=frame;
    select(symbol, "bond", false);
  }
}
const data = ref<StructureInput>();
const dailyTurns = computed(() => turningPoints((data.value?.daily ?? []).map(b => ({
  ...b, ratio:data.value?.volume_windows?.[b.time]?.ratio ?? null,
}))));
const analysis = computed(() => data.value && analyseStructure(data.value));
const {showHints}=useAdvisorDisplay();
const draft=ref<Badge>();
const dailyBadges=computed<Badge[]>(()=>{
  const a=analysis.value, cost=position.value?.cost;
  if (!a || !cost || !showHints.value) return [];
  const result:Badge[]=[{key:"成本",price:cost,detail:"当前账本成本"}];
  const floor=a.supports[0]?.low;
  const initial=protection(cost,a.atr,floor!=null && floor<cost?floor:undefined,a.resistances[0]?.low);
  if (!initial) return result;
  const {plan}=advanceProtection(initial,a.price,a.atr,floor);
  result.push({key:"SL",price:plan.stop,detail:a.price<=plan.stop?"收盘触及保护":"保护"});
  if (!eventRisk.value || eventRisk.value.rule_id==="SELLBACK_WINDOW")
    result.push({key:"TP",price:plan.target,detail:a.price>=plan.target?"收盘触及止盈":"止盈"});
  return result;
});
watch([dailyBadges,()=>position.value?.available],()=>{draft.value=undefined;});
const busy = ref(false);
const error = ref("");
const root = ref<HTMLElement>();
let sequence = 0;

watch([asset, code, period], () => {
  minuteCode.value = "";
  sequence++;
  data.value = undefined;
  busy.value = false;
  error.value = "";
}, { flush:"sync" });

watch(period, () => {
  if (period.value === "daily") monitor.value = false; else monitor.value = true;
  if (code.value) load();
});
async function load() {
  if (!/^[0-9]{6}$/.test(code.value)) {
    error.value = "请输入六位证券代码";
    return;
  }
  const id = ++sequence;
  if (period.value !== "daily") {
    error.value = "";
    minuteCode.value = code.value;
    runId.value++;
    return;
  }
  busy.value = true;
  error.value = "";
  data.value = undefined;
  try {
    const response = await apiGet<StructureInput>(`/api/v1/risk/structure/${asset.value}/${code.value}`);
    if (id !== sequence) return;
    data.value = response;
    if (!analysis.value) error.value = "日线不足 21 根，暂不计算支撑、阻力或策略。";
  } catch (e) {
    if (id === sequence) error.value = e instanceof Error ? e.message : "行情不可用";
  } finally {
    if (id === sequence) busy.value = false;
  }
}
function select(symbol: string, kind: "stock" | "bond" = "bond", scroll = true) {
  asset.value = kind;
  code.value = symbol;
  if (kind === "bond") lastBond.value = symbol;
  else stockInput.value = symbol;
  if (scroll) root.value?.scrollIntoView({ behavior:"smooth", block:"start" });
  if (symbol) load();
}
function changeAsset(kind: string) {
  if (kind === "bond") select(lastBond.value, "bond", false);
  if (kind === "stock") select(stockInput.value, "stock", false);
}
function submitStock() {
  if (!/^\d{6}$/.test(stockInput.value)) {
    error.value = "请输入六位股票代码";
    return;
  }
  select(stockInput.value, "stock", false);
}
const status=computed(()=>minute.value?.status);
defineExpose({ select, focus, selectedCode, status });
watch(() => [props.initial, props.revision], () => select(props.initial, "bond", false), { immediate:true });
const price = (n?: number) => amount(n,3);
const range = (z: PriceZone) => price(z.low) + " – " + price(z.high);
const groups = computed(() => [
  { label:"支撑", key:"S", levels:analysis.value?.supports || [] },
  { label:"阻力", key:"R", levels:analysis.value?.resistances || [] },
]);
const chart = computed(() => {
  const a = analysis.value!;
  const bars = data.value!.daily.slice(-50);
  const bands = groups.value.flatMap(g => g.levels.slice(0,1).map(z => ({...z,label:g.key + "1"})));
  if (a.reference) bands.push({...a.reference,label:a.reference.kind === "peak" ? "原阻力" : "原支撑"});
  const hints=dailyBadges.value.map(b=>b.price);
  const min = Math.min(...bars.map(b => b.ohlc[2]), ...bands.map(z => z.low),...hints);
  const max = Math.max(...bars.map(b => b.ohlc[3]), ...bands.map(z => z.high),...hints);
  const y = (p: number) => 196 - (p - min) * 176 / (max - min || 1);
  return { bars, bands, y, ticks:[min, (max+min)/2, max], step:600 / bars.length };
});
</script>

<template>
  <section ref="root" class="structure">
    <div class="market-tools" aria-label="行情标的">
      <div v-if="ordered?.length" class="holding-strip">
        <span class="tool-label">持仓 <small>{{ ordered.length }}</small></span>
        <div class="pills" role="group" aria-label="持仓快捷切换">
          <button v-for="(p,i) in ordered" :key="p.code" :aria-pressed="selectedCode===p.code" @click="select(p.code,'bond',false)">
            <kbd v-if="i<9">{{ i+1 }}</kbd> {{ p.name }} <small>{{ p.code }}</small>
            <span class="alarm" v-if="report?.rule_results.some(r=>r.code===p.code && ['EVENT_CONFLICT','REDEMPTION','SELLBACK_WINDOW'].includes(r.rule_id))"
              role="img" aria-label="条款待核">⚠</span>
          </button>
        </div>
      </div>
      <div class="lookup-row">
        <span class="tool-label">查行情</span>
        <el-radio-group :model-value="asset" size="small" aria-label="资产类别" @change="changeAsset(String($event))">
          <el-radio-button value="bond">转债</el-radio-button><el-radio-button value="stock">股票</el-radio-button>
        </el-radio-group>
        <ConvertibleBondSelector v-if="asset === 'bond'" v-model="code" compact class="lookup-picker"
          placeholder="转债名称或代码" @select="lastBond=code; load()" />
        <form v-else class="stock-lookup" @submit.prevent="submitStock">
          <el-input v-model.trim="stockInput" size="small" aria-label="股票分析代码" placeholder="六位股票代码" maxlength="6" inputmode="numeric" />
          <el-button size="small" native-type="submit" :loading="busy">查看</el-button>
        </form>
        <div class="lookup-actions">
          <RiskCandidates compact @select="(symbol,frame)=>focus(symbol,frame,'')" />
          <el-button v-if="manual && asset === 'bond' && (analysis || minuteCode)" size="small" @click="emit('trial',code)">带入试算</el-button>
        </div>
      </div>
    </div>
    <div v-if="eventRisk && (period==='daily' || eventRisk.rule_id!=='SELLBACK_WINDOW')" class="warning" :class="{blocked:eventRisk.rule_id==='EVENT_CONFLICT'}">
      {{ selectedCode }} · {{ eventRisk.reason }}　{{ eventRisk.actual }} · {{ eventRisk.action }}
    </div>
    <div class="row caption">
      <el-radio-group v-model="period" size="small" aria-label="分析周期">
        <el-radio-button value="1">分时 · 1 分</el-radio-button>
        <el-radio-button v-for="n in ['5','15','30','60']" :key="n" :value="n">{{ n }} 分钟</el-radio-button>
        <el-radio-button value="daily">日线</el-radio-button>
      </el-radio-group>
      <el-switch v-if="period !== 'daily'" v-model="monitor" active-text="盘中监控" />
      <span v-if="period !== 'daily'">{{ monitor?'仅已收盘 K 线参与确认':'历史快照 · 非实时' }}</span>
    </div>
    <el-alert v-if="error" :title="error" type="warning" :closable="false" />
    <el-skeleton v-else-if="busy" :rows="3" animated />
    <MinuteStructure v-else-if="period !== 'daily' && minuteCode" :key="asset + minuteCode + period + runId"
      ref="minute" :asset="asset" :code="minuteCode" :period="period" :monitor="monitor" :position="position" :report="report"
      @fallback="period='5'" @stock="select($event,'stock')" @signal="(message,time)=>{if(period!=='daily' && asset==='bond') emit('signal',minuteCode,period,message,time)}" />
    <template v-else-if="analysis && data">
      <div class="row caption">
        <b>{{ data.name }} {{ code }} · 收盘 {{ price(analysis.price) }}</b>
        <span>{{ data.as_of }} 收盘复盘 · {{ data.daily.length }} 根日线 · 非实时</span>
        <span>量比 {{ amount(data.volume_ratio) }} · {{ analysis.volume }}</span>
        <span>上行空间 / 下行风险 {{ amount(analysis.room) }}</span>
        <el-checkbox v-if="position" v-model="showHints" size="small">建议层 · 未挂单</el-checkbox>
      </div>
      <div class="layout">
        <div>
          <div v-if="dailyBadges.length" class="daily-hints">
            <span>收盘推演 · 待核验</span>
            <button v-for="b in dailyBadges" :key="b.key" :disabled="b.key==='成本'" @click="draft=b">
              {{ b.key==='SL'?'◇':b.key==='TP'?'⚐':'┄' }} 推演 {{ b.key }} {{ price(b.price) }} · {{ b.detail }}
            </button>
          </div>
          <svg viewBox="0 0 682 228" role="img" aria-label="最近日线与最近一档支撑和阻力区">
            <g v-for="tick in chart.ticks" :key="tick">
              <line x1="1" x2="604" :y1="chart.y(tick)" :y2="chart.y(tick)" stroke="var(--el-border-color-light)" />
              <text x="612" :y="chart.y(tick)+4">{{ price(tick) }}</text>
            </g>
            <g v-for="z in chart.bands" :key="z.label" :class="z.label === 'S1' ? 'S' : z.label === 'R1' ? 'R' : 'prior'">
              <rect x="1" width="602" :y="chart.y(z.high)" :height="Math.max(2,chart.y(z.low)-chart.y(z.high))" fill="currentColor" opacity=".17"/>
              <line x1="1" x2="604" :y1="chart.y(z.center)" :y2="chart.y(z.center)" stroke="currentColor" stroke-dasharray="5 3"/>
              <title>{{ z.label }} {{ range(z) }}</title>
            </g>
            <g v-for="(b,i) in chart.bars" :key="b.time" :transform="'translate(' + ((i+.5)*chart.step) + ',0)'"
               :class="b.ohlc[1] >= b.ohlc[0] ? 'R' : 'S'">
              <line :y1="chart.y(b.ohlc[2])" :y2="chart.y(b.ohlc[3])" stroke="currentColor"/>
              <rect x="-3.5" width="7" :y="chart.y(Math.max(...b.ohlc.slice(0,2)))" fill="currentColor"
                :height="Math.max(1,Math.abs(chart.y(b.ohlc[0])-chart.y(b.ohlc[1])))" />
              <title>{{ b.time }} 开 {{ b.ohlc[0] }} 收 {{ b.ohlc[1] }} 低 {{ b.ohlc[2] }} 高 {{ b.ohlc[3] }}</title>
            </g>
            <g v-for="(b,i) in dailyBadges" :key="b.key" class="daily-line" @click="b.key!=='成本' && (draft=b)">
              <line x1="1" x2="604" :y1="chart.y(b.price)" :y2="chart.y(b.price)" stroke="currentColor" stroke-dasharray="4 4"/>
              <text :x="6+i*126" :y="chart.y(b.price)-3">推演 {{ b.key }} {{ price(b.price) }}</text>
              <title>{{ b.detail }} · 收盘推演，未挂单</title>
            </g>
            <text x="1" y="220">{{ chart.bars[0].time }}</text><text x="604" text-anchor="end" y="220">{{ data.as_of }}</text>
          </svg>
          <div class="legend"><span class="S">■ S1 支撑</span><span class="R">■ R1 阻力</span>
            <span v-if="analysis.reference" class="prior">■ 原{{ analysis.reference.kind === 'peak' ? '阻力' : '支撑' }} {{ range(analysis.reference) }}</span>
          </div>
        </div>
        <div class="plan">
          <strong>{{ analysis.next.title }}</strong>
          <p>{{ analysis.next.action }}</p><p>{{ analysis.next.invalidation }}</p>
          <p v-if="data.asset === 'bond'">正股 {{ data.stock_name }}
            <el-button v-if="data.stock_code" link type="primary" @click="select(data.stock_code,'stock')">{{ data.stock_code }}</el-button>
            <template v-if="analysis.stock"> · {{ analysis.stock.below ? "跌破前低" : analysis.stock.firm ? "联动确认" : "联动未确认" }}<br>
              收盘 {{ price(analysis.stock.price) }} · 5 日均价 {{ price(analysis.stock.ma5) }} · 前 20 日低点 {{ price(analysis.stock.floor) }}</template>
            <template v-else>日线不足或未对齐</template>
          </p>
          <p>上证指数 {{ analysis.index ? (analysis.index.below ? "跌破" : "未跌破") + "前 20 日低点 " + price(analysis.index.floor) : "缺少同日证据" }}</p>
        </div>
      </div>
      <AdvisorDraft v-model="draft" preview-only :code="code" :name="data.name" :at="data.as_of" :available="position?.available"
        :warning="'日线复盘，按当前持仓成本推演，非实时。'+(eventRisk?.reason??'')" />
      <div class="zones">
        <div v-for="g in groups" :key="g.key">
          <details v-for="(z,i) in g.levels" :key="i + z.center">
            <summary><b :class="g.key">{{ g.key }}{{ i+1 }} {{ g.label }}</b>
              <strong>{{ range(z) }}</strong>
              {{ z.distance === 0 ? "区内" : "距 " + amount(z.distance) + "%" }}
              · {{ z.strength.grade }} {{ z.strength.score }} 分
            </summary>
            <p>独立锚点 {{ z.days }} 日（{{ z.strength.anchors }} 分） · 最近锚点距前收 {{ z.strength.age }} 日（{{ z.strength.recency }} 分） · 前 20 日极值 {{ z.strength.extreme }} 分 · 两日反应 {{ z.strength.reaction }} 分（{{ z.strength.samples }} 个完整样本）</p>
            <p v-if="z.minutePeriods.length">{{ z.minutePeriods.join("/") }} 分钟峰谷重合，仅作参考</p>
            <p v-for="p in z.anchors" :key="p.time">{{ p.time }} · {{ price(p.price) }} · {{ p.source === "20" ? "前20日极值" : p.source === "daily" ? "日线峰谷" : "日线峰谷与前20日极值" }} · {{ p.confirmed }} 可确认</p>
          </details>
          <p v-if="!g.levels.length">暂无可确认的{{ g.label }}区</p>
        </div>
      </div>
      <p class="caption">分钟位置参考　支撑 {{ price(analysis.intraday.supports[0]?.price) }} · 阻力 {{ price(analysis.intraday.resistances[0]?.price) }}。分钟峰谷不单独触发交易。</p>
      <details><summary>日线拐点与口径说明</summary><TurnPanel :turns="dailyTurns" daily /></details>
      <StructureReview :key="data.asset + code + data.as_of" :data="data" />
      <details class="method">
        <summary>查看计算依据与局限 · 仅供历史复核，不授权交易</summary>
        <p>以评估日前的日线峰谷（左右各 2 根，同类间隔至少 3 根）及前 20 日极值为锚点。区间半宽为前 14 日平均真实波幅 {{ price(analysis.atr) }} 的 15%，限制在前收的 0.15% 至 1%，本次 {{ price(analysis.width) }}。相邻锚点按完整跨度合并，距收盘最近的价区排在前面。</p>
        <p>15、30、60 分钟由完整交易日的 15 分钟线聚合，重合周期共享数据来源。量比用当日总量除以前 5 日均量，仅接受同源同单位的完整时段。当前来源为 {{ data.volume_source || "缺少可比记录" }}。</p>
        <p>放量突破观察阈值为 1.5 倍，支撑反弹观察阈值为 1.2 倍。转债需正股收盘不低于前收及 5 日均价，上证指数与正股均未跌破前 20 日低点。空间比为到 R1 下沿的价差除以到 S1 下沿的价差，不含费用、滑点或跳空。阈值未经收益验证，事件和交易状态仍需核实。</p>
      </details>
    </template>
    <p v-else class="caption">选择股票或转债并输入代码，可独立查看所选周期价区及应对条件。</p>
  </section>
</template>

<style scoped>
.market-tools { display:grid; gap:6px; padding-bottom:6px; border-bottom:1px solid var(--el-border-color-lighter); }
.holding-strip,.lookup-row { display:flex; align-items:center; gap:6px 10px; min-width:0; }
.lookup-row { flex-wrap:wrap; }
.tool-label { flex:none; min-width:3.25rem; color:var(--el-text-color-secondary); font-size:12px; font-weight:600; }
.lookup-picker { flex:0 1 15rem; width:15rem; max-width:100%; }
.stock-lookup,.lookup-actions { display:flex; align-items:center; gap:6px; }
.stock-lookup { max-width:100%; }
.stock-lookup :deep(.el-input) { width:9rem; min-width:0; }
.lookup-actions :deep(.el-button+.el-button) { margin-left:0; }
.pills { display:flex; min-width:0; overflow:auto; gap:6px; padding:2px; }
.daily-hints { display:flex; align-items:center; flex-wrap:wrap; gap:6px; padding:5px; font-size:12px; background:var(--el-fill-color-light); color:var(--el-text-color-secondary); }
.daily-hints button { color:inherit; background:transparent; font:inherit; border:1px dashed; border-radius:4px; cursor:pointer; }
.daily-line { color:var(--el-text-color-secondary); cursor:pointer; }
.daily-line text { paint-order:stroke; stroke:var(--el-bg-color); stroke-width:3px; }
.pills button { flex:none; font:inherit; font-size:12px; white-space:nowrap; border-radius:5px; padding:3px 8px; color:inherit; background:var(--el-fill-color-light); border:1px solid transparent; cursor:pointer; }
.pills button[aria-pressed=true] { color:var(--el-color-primary); border-color:currentColor; }
.pills button:focus-visible { outline:2px solid var(--el-color-primary); outline-offset:0; }
.pills kbd,.pills small { color:var(--el-text-color-secondary); font-size:11px; }
.pills .alarm,.warning { color:var(--el-color-warning); }
.warning { margin-top:6px; padding:4px 9px; border-left:3px solid; background:var(--el-color-warning-light-9); }
.blocked {color:var(--el-color-danger);background:var(--el-color-danger-light-9);}
.structure { min-width:0; margin:0; padding:10px 12px; border:1px solid var(--el-border-color-lighter); border-radius:9px; background:var(--el-bg-color); }
.row,.legend { display:flex; flex-wrap:wrap; align-items:center; gap:10px; }
h2 { margin:0 12px 0 0; font-size:16px; color:var(--el-text-color-primary); }
.caption { font-size:13px; color:var(--el-text-color-secondary); margin:6px 0; gap:16px; }
.caption b { color:var(--el-text-color-primary); }
.layout,.zones { display:grid; grid-template-columns:minmax(0,1.6fr) minmax(270px,1fr); gap:20px; }
svg { width:100%; display:block; max-height:420px; }
text { font-size:12px; fill:var(--el-text-color-secondary); }
.legend { justify-content:center; font-size:12px; }
.S { color:var(--el-color-success-dark-2); }
.R { color:var(--el-color-danger); }
.prior { color:var(--el-color-warning); }
.plan { background:var(--el-fill-color-light); padding:14px 18px; border-radius:8px; }
.plan strong { color:var(--el-text-color-primary); font-size:16px; }
p { margin:7px 0; }
.zones { margin:14px 0; grid-template-columns:repeat(2,minmax(0,1fr)); }
.zones details { border-top:1px solid var(--el-border-color-lighter); padding:8px 0; }
summary { cursor:pointer; }
summary strong { margin:0 10px; }
.method { color:var(--el-text-color-secondary); font-size:12px; }
@media(max-width:1200px) { .zones,.layout { grid-template-columns:1fr; gap:8px; } }
</style>
