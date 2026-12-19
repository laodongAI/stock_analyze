<script setup lang="ts">
import { computed, ref } from "vue";
import { amount } from "@/api/risk";
import { structureFrames, type StructureInput } from "@/utils/swing";
import { protectionPath, replayStrategy, settings } from "@/utils/structureStrategy";

const props = defineProps<{ data: StructureInput }>();
const frames = computed(() => structureFrames(props.data));
const start = ref(props.data.as_of);
const path = computed(() => protectionPath(frames.value, start.value));
const latest = computed(() => path.value.at(-1));
const review = computed(() => props.data.costs && replayStrategy(frames.value, props.data.costs));
const fixed = computed(() => props.data.costs && replayStrategy(frames.value, props.data.costs, false));
const states = computed(() => review.value?.states || []);
const current = computed(() => states.value.at(-1));
const last = computed(() => states.value.filter(s => s && s.status !== "waiting").at(-1));
const labels = { waiting:"等待回踩", confirmed:"回踩确认", expired:"观察到期", gap:"证据中断", failed:"突破失效" };
const px = (v?:number) => amount(v,3);
const pct = (v?:number|null) => v == null ? "—" : amount(v,3) + "%";
const active = ref("plan");
</script>

<template>
  <section v-if="review && data.costs" class="review">
    <div class="tracker">
      <div>
        <b>突破与回踩</b>
        <el-tag v-if="current" :type="current.status === 'confirmed' ? 'success' : current.status === 'waiting' ? 'warning' : 'info'">{{ labels[current.status] }}</el-tag>
        <span v-else>当前没有符合条件的回踩信号</span>
      </div>
      <span v-if="current">{{ current.day }} 突破 · 原阻力 {{ px(current.zone.low) }} – {{ px(current.zone.high) }} · 第 {{ current.age }} / 5 日 · {{ current.reason }}</span>
      <span v-else-if="last">最近一次 {{ last.updated }} · {{ labels[last.status] }} · {{ last.reason }}</span>
      <span v-else>中、强阻力放量突破后，跟踪原区间 5 个交易日</span>
    </div>
    <el-tabs v-model="active">
      <el-tab-pane name="plan" label="动态止盈止损">
        <div class="controls">假设按所选日收盘价入场
          <el-select v-model="start" aria-label="保护起始日" style="width:160px" size="small">
            <el-option v-for="f in [...frames].reverse()" :key="f.bar.time" :value="f.bar.time" :label="f.bar.time" />
          </el-select>
          <span>只推演价格保护，不代表实际持仓或已下单</span>
        </div>
        <template v-if="latest">
          <div class="stats">
            <div>假设入场价<b>{{ px(latest.plan.entry) }}</b></div>
            <div>初始止损<b>{{ px(latest.plan.initial) }}</b></div>
            <div>启动移动止盈<b>{{ px(latest.plan.target) }}</b></div>
            <div>最高收盘<b>{{ px(latest.plan.peak) }}</b></div>
            <div>截至 {{ latest.day }} 的保护线<b>{{ px(latest.plan.stop) }}</b></div>
          </div>
          <p><b>{{ latest.status }}</b> · 初始止损取入场价下方 2 倍 ATR 和支撑区下沿下方 0.25 倍 ATR 中较高者。盈利达到初始风险的 1 倍后，保护线不低于原入场价。触及上方阻力下沿或 2 倍初始风险时，跟踪距离从 2 倍 ATR 缩至 1 倍，只收紧不放宽。</p>
          <details v-if="path.length > 1">
            <summary>查看逐日更新（{{ path.length }} 天）</summary>
            <div class="scroll"><table><thead><tr><th>日期</th><th>收盘</th><th>最高收盘</th><th>保护线</th><th>状态</th></tr></thead>
              <tbody><tr v-for="x in path" :key="x.day"><td>{{ x.day }}</td><td>{{ px(x.close) }}</td><td>{{ px(x.plan.peak) }}</td><td>{{ px(x.plan.stop) }}</td><td>{{ x.status }}</td></tr></tbody>
            </table></div>
          </details>
        </template>
        <p v-else>所选日缺少有效波幅、成交或同日指数记录，不能生成保护线。</p>
      </el-tab-pane>
      <el-tab-pane name="replay" label="历史收益验证">
        <p>{{ review.start }} 至 {{ review.end }} · {{ frames.length }} 个交易日中 {{ review.comparable }} 日有可比量能和对齐的日线 ·
          {{ states.filter(s => s?.age === 0).length }} 次突破观察 · {{ states.filter(s => s?.status === 'confirmed').length }} 次回踩确认</p>
        <el-alert v-if="review.invalid" type="warning" :closable="false" :title="review.invalid + ' 持仓期间证据中断，停止计算完整收益'" />
        <div class="stats">
          <div>含持仓模拟净收益<b>{{ pct(review.netPct) }}</b></div>
          <div>最大回撤<b>{{ pct(review.drawdown) }}</b></div>
          <div>平仓笔数 / 胜率<b>{{ review.trades.length }} / {{ pct(review.winPct) }}</b></div>
          <div>固定止损对照<b>{{ pct(fixed?.netPct) }}</b></div>
          <div>双倍滑点压力测试<b>{{ pct(review.doubleSlipPct) }}</b></div>
        </div>
        <p v-if="!review.trades.length && !review.position">窗口内未模拟成交，暂无收益样本。</p>
        <p v-if="review.pending">末日信号待下一交易日开盘核验，未计成交。模拟范围 {{ px(review.pending.lower) }} 至 {{ px(review.pending.cap) }}，数量 {{ review.pending.qty }}。</p>
        <p v-if="review.trades.length">已平仓净损益 {{ amount(review.realized) }} 元，计入手续费和滑点。</p>
        <p v-if="review.position && !review.invalid">未平仓 · {{ review.position.entered }} 入场 {{ px(review.position.entryPrice) }} × {{ review.position.qty }}，保护线 {{ px(review.position.plan.stop) }}，{{ review.position.exit ? review.position.exit + "待次日成交" : "按末日收盘估算清算价值" }}。</p>
        <div v-if="review.trades.length" class="scroll">
          <table><thead><tr><th>确认</th><th>入场 / 数量</th><th>退出信号</th><th>模拟退出</th><th>原因</th><th>净损益（元）</th></tr></thead>
            <tbody><tr v-for="t in review.trades" :key="t.entered">
              <td>{{ t.signal }} · {{ t.grade }}</td><td>{{ t.entered }} · {{ px(t.entryPrice) }} × {{ t.qty }}</td>
              <td>{{ t.exitSignal }}</td><td>{{ t.exited }} · {{ px(t.exitPrice) }}</td><td>{{ t.exit }}</td><td>{{ amount(t.pnl) }}</td>
            </tr></tbody>
          </table>
        </div>
        <p v-for="s in review.skipped" :key="s.day">{{ s.day }} 未开仓 · {{ s.reason }}</p>
        <details v-if="states.some(Boolean)">
          <summary>查看突破与回踩过程</summary>
          <template v-for="s in states" :key="s?.updated">
            <p v-if="s">{{ s.updated }} · {{ labels[s.status] }} · {{ px(s.zone.low) }} – {{ px(s.zone.high) }} · {{ s.reason }}</p>
          </template>
        </details>
        <p>历史模拟缺少可信的停复牌、涨跌停、盘口和公告证据，无法确认真实成交。样本有限，不能据此推断未来收益。</p>
      </el-tab-pane>
    </el-tabs>
    <details class="rules">
      <summary>{{ settings.version }} · 评级、回踩和收益计算规则</summary>
      <p>日线评级满分 100，独立锚点每个 15 分、最多 45 分，距离最近锚点的时间最多 20 分，前 20 日极值 10 分，锚点后两日收盘反应相对 2 倍 ATR 的幅度最多 25 分。70 分起为强，45 分起为中，其余为弱。分值不是胜率。</p>
      <p>量比至少 1.5 且联动确认后，跟踪中强阻力。第 1 至 5 日最低价须落入原区间、收盘重回上沿之上，且同源同单位同周期的成交量不高于突破日，联动仍有效。跌破下沿、外部支撑失守或交易日中断时停止跟踪。</p>
      <p>单标的初始资金 {{ amount(settings.capital) }} 元，风险预算 2%，按 {{ data.costs.lot_size }} 的整数倍计算，最多一笔持仓。次日开盘不能低于原区下沿，计滑点后不高于确认收盘加 0.5 倍 ATR 或更近的阻力下沿。收盘触发保护、支撑失守或持有 10 日后，下一交易日开盘模拟退出。一字行情不假设成交。</p>
      <p>单边佣金 {{ pct(data.costs.commission*100) }}，最低 {{ amount(data.costs.min_commission) }} 元，卖出税费 {{ pct(data.costs.stamp_tax_sell*100) }}，单边滑点 {{ pct(data.costs.slippage*100) }}。按日收盘估算扣费后的清算净值及峰值回撤。固定止损对照关闭移动保护，保留其他退出条件。双倍滑点按原数量和原成交时点重新计价。</p>
    </details>
  </section>
</template>

<style scoped>
.review { border-top:1px solid var(--el-border-color-lighter); margin-top:12px; padding:14px 0 8px; font-size:13px; }
.tracker,.controls,.tracker div { display:flex; align-items:center; flex-wrap:wrap; gap:10px; }
.tracker { justify-content:space-between; padding:10px 14px; background:var(--el-color-primary-light-9); border-radius:6px; }
.stats { display:grid; grid-template-columns:repeat(auto-fit,minmax(155px,1fr)); gap:8px; margin:12px 0; }
.stats div { background:var(--el-fill-color-light); padding:10px 14px; border-radius:5px; }
.stats b { display:block; font-size:17px; margin-top:4px; color:var(--el-text-color-primary); }
.controls span,.rules { color:var(--el-text-color-secondary); font-size:12px; }
summary { cursor:pointer; }
.scroll { overflow:auto; max-height:280px; }
table { border-collapse:collapse; width:100%; white-space:nowrap; }
th,td { padding:6px 9px; text-align:right; border-bottom:1px solid var(--el-border-color-lighter); }
p { margin:7px 0; }
.rules { margin-top:10px; }
</style>
