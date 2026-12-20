<script setup lang="ts">
import { computed } from "vue";
import { volumeText, type Turn } from "@/utils/intraday";

const props = defineProps<{ turns: Turn[]; daily?: boolean }>();
const latest = computed(() => [true,false].map(up => {
  const list = props.turns.filter(t => t.up === up);
  return { name:up ? "向上反弹" : "下跌起点", up, last:list.at(-1),
    confirmed:list.filter(t => t.confirmed).at(-1) };
}));
</script>
<template>
  <div class="turns">
    <div v-for="g in latest" :key="g.name">
      <strong :class="g.up ? 'up' : 'down'">{{ g.name }}</strong>
      <template v-if="g.last">
        <b>{{ g.last.status }}</b> · {{ g.last.time }} · {{ g.last.price.toFixed(3) }}
        <div>拐点量 {{ volumeText(g.last.pivotRatio) }}</div>
        <div v-if="g.last.confirmed">确认于 {{ g.last.confirmed }} · {{ volumeText(g.last.ratio) }}</div>
        <div v-else-if="g.last.status === '候选'">等待收盘{{ g.up ? '突破' : '跌破' }} {{ g.last.trigger.toFixed(3) }}，量比需 ≥ 1.2</div>
        <div v-if="g.confirmed && g.confirmed !== g.last">上次{{ g.confirmed.status }} · {{ g.confirmed.confirmed }} · {{ volumeText(g.confirmed.ratio) }}</div>
      </template>
      <span v-else>近期没有符合条件的拐点</span>
    </div>
  </div>
  <details class="method">
    <summary>拐点如何确认 · 只标记历史变化，不预测下一根</summary>
    <p>前 5 根收盘整体下行，当前创 5 根新低且收回本根振幅上方 40%，列为反弹候选。前期上行后创新高且收在下方 40%，列为下跌候选。每次只跟踪一个候选。</p>
    <p>后 3 根内收盘越过候选 K 线另一端才确认价格。若先越过原极值则失效，同根双向越界也按失效。确认根成交量达到{{ daily ? '前 5 个交易日同口径日均量' : '前 5 个交易日同一时段可比均量' }}的 1.2 倍才标为量价确认，缺量或未达标仅记价格确认。确认记录不代表趋势持续。</p>
  </details>
</template>
<style scoped>
.turns { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr)); gap:12px; margin:12px 0 6px; }
.turns > div { background:var(--el-fill-color-light); padding:10px 14px; border-radius:6px; }
strong { margin-right:10px; }
.up { color:var(--el-color-danger); }
.down { color:var(--el-color-success-dark-2); }
.method { font-size:12px; color:var(--el-text-color-secondary); }
summary { cursor:pointer; }
</style>
