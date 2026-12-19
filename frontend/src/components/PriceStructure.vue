<script setup lang="ts">
import { computed, ref, watch } from "vue";
import StructureReview from "@/components/StructureReview.vue";
import { apiGet } from "@/api/http";
import { amount } from "@/api/risk";
import { analyseStructure, type PriceZone, type StructureInput } from "@/utils/swing";

const props = defineProps<{ initial: string; revision?: string; manual: boolean }>();
const emit = defineEmits<{ trial: [code: string] }>();
const code = ref("");
const asset = ref<"stock" | "bond">("bond");
const data = ref<StructureInput>();
const analysis = computed(() => data.value && analyseStructure(data.value));
const busy = ref(false);
const error = ref("");
const root = ref<HTMLElement>();
let sequence = 0;

watch([asset, code], () => {
  sequence++;
  data.value = undefined;
  busy.value = false;
  error.value = "";
}, { flush:"sync" });

async function load() {
  if (!/^[0-9]{6}$/.test(code.value)) {
    error.value = "请输入六位证券代码";
    return;
  }
  const id = ++sequence;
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
  if (scroll) root.value?.scrollIntoView({ behavior:"smooth", block:"start" });
  if (symbol) load();
}
defineExpose({ select });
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
  const min = Math.min(...bars.map(b => b.ohlc[2]), ...bands.map(z => z.low));
  const max = Math.max(...bars.map(b => b.ohlc[3]), ...bands.map(z => z.high));
  const y = (p: number) => 196 - (p - min) * 176 / (max - min || 1);
  return { bars, bands, y, ticks:[min, (max+min)/2, max], step:600 / bars.length };
});
</script>

<template>
  <section ref="root" class="structure">
    <div class="row">
      <h2>支撑与阻力</h2>
      <el-radio-group v-model="asset" size="small" aria-label="资产类别">
        <el-radio-button value="bond">转债</el-radio-button><el-radio-button value="stock">股票</el-radio-button>
      </el-radio-group>
      <el-input v-model.trim="code" aria-label="分析代码" placeholder="六位代码" maxlength="6" style="width:130px" @keyup.enter="load" />
      <el-button :loading="busy" @click="load">分析价位</el-button>
      <el-button v-if="manual && asset === 'bond' && analysis" type="primary" plain @click="emit('trial',code)">带入代码试算</el-button>
    </div>
    <el-alert v-if="error" :title="error" type="warning" :closable="false" />
    <el-skeleton v-else-if="busy" :rows="3" animated />
    <template v-else-if="analysis && data">
      <div class="row caption">
        <b>{{ data.name }} {{ code }} · 收盘 {{ price(analysis.price) }}</b>
        <span>{{ data.as_of }} 收盘复盘 · {{ data.daily.length }} 根日线 · 非实时</span>
        <span>量比 {{ amount(data.volume_ratio) }} · {{ analysis.volume }}</span>
        <span>上行空间 / 下行风险 {{ amount(analysis.room) }}</span>
      </div>
      <div class="layout">
        <div>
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
      <StructureReview :key="data.asset + code + data.as_of" :data="data" />
      <details class="method">
        <summary>查看计算依据与局限 · 仅供历史复核，不授权交易</summary>
        <p>以评估日前的日线峰谷（左右各 2 根，同类间隔至少 3 根）及前 20 日极值为锚点。区间半宽为前 14 日平均真实波幅 {{ price(analysis.atr) }} 的 15%，限制在前收的 0.15% 至 1%，本次 {{ price(analysis.width) }}。相邻锚点按完整跨度合并，距收盘最近的价区排在前面。</p>
        <p>15、30、60 分钟由完整交易日的 15 分钟线聚合，重合周期共享数据来源。量比用当日总量除以前 5 日均量，仅接受同源同单位的完整时段。当前来源为 {{ data.volume_source || "缺少可比记录" }}。</p>
        <p>放量突破观察阈值为 1.5 倍，支撑反弹观察阈值为 1.2 倍。转债需正股收盘不低于前收及 5 日均价，上证指数与正股均未跌破前 20 日低点。空间比为到 R1 下沿的价差除以到 S1 下沿的价差，不含费用、滑点或跳空。阈值未经收益验证，事件和交易状态仍需核实。</p>
      </details>
    </template>
    <p v-else class="caption">选择股票或转债并输入代码，可独立查看收盘价区及应对条件。</p>
  </section>
</template>

<style scoped>
.structure { margin:14px 0; padding:16px 18px; border:1px solid var(--el-border-color-lighter); border-radius:9px; background:var(--el-bg-color); }
.row,.legend { display:flex; flex-wrap:wrap; align-items:center; gap:10px; }
h2 { margin:0 auto 0 0; font-size:16px; color:var(--el-text-color-primary); }
.caption { font-size:13px; color:var(--el-text-color-secondary); margin:12px 0; gap:16px; }
.caption b { color:var(--el-text-color-primary); }
.layout,.zones { display:grid; grid-template-columns:minmax(0,1.6fr) minmax(270px,1fr); gap:20px; }
svg { width:100%; display:block; max-height:280px; }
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
