<script setup lang="ts">
/** 创业板指门禁 + 15分钟节点时钟 + 模拟引擎状态（策略集实时监控页顶栏）。
    红区=允许开仓；绿区=暂停新开仓，只做持仓风控。 */
import { computed } from "vue";
import type { EngineStatus, MarketGate, NodeClock } from "@/api/strategySets";

const props = defineProps<{ gate: MarketGate; clock: NodeClock; engine: EngineStatus }>();
defineEmits<{ (e: "toggle-engine"): void }>();

const regimeText = computed(() => {
  if (!props.gate.available) return "行情未确认";
  return { red: "红区", green: "绿区", zero: "零轴附近" }[props.gate.regime15] ?? "未知";
});
const regimeTag = computed(() => {
  if (!props.gate.available) return "info";
  return props.gate.regime15 === "red" ? "danger" : props.gate.regime15 === "green" ? "success" : "info";
});
const allowBuy = computed(() => props.gate.available && props.gate.regime15 === "red");
const modeText = computed(() => allowBuy.value ? "允许开仓" : props.gate.available ? "暂停新开仓 · 仅持仓风控" : "暂停新开仓");
const phaseText = computed(() => ({
  PRE: "节点前5分钟 · 看形成中的15分钟KDJ", AT: "节点当根 · 15分钟K线刚完成",
  POST: "节点后5分钟 · 确认", off: "节点窗口外", closed: "非交易时段",
}[props.clock.phase] ?? "-"));
const countdown = computed(() => {
  const total = Math.max(0, Number(props.clock.seconds_to_next_node ?? 0));
  return `${String(Math.floor(total / 3600)).padStart(2, "0")}:${String(Math.floor(total / 60) % 60).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
});
const num = (v: number | null | undefined, digits = 2) => v == null ? "-" : Number(v).toFixed(digits);
const pct = (v: number | null | undefined) => v == null ? "-" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(2)}%`;
</script>

<template>
  <el-card shadow="never" class="gate-card">
    <div class="gate-grid">
      <div class="gate-block regime" :class="{ red: allowBuy, green: gate.available && !allowBuy }">
        <div class="blk-title">创业板指 · 15分钟MACD</div>
        <div class="regime-row">
          <el-tag :type="regimeTag" effect="dark" size="large">{{ regimeText }}</el-tag>
          <b class="mode">{{ modeText }}</b>
        </div>
        <div class="kv"><span>柱值</span><b>{{ num(gate.hist15) }}</b>
          <span>前一根</span><b>{{ num(gate.hist15_prev) }}</b></div>
        <div class="kv"><span>同时刻量比</span><b>{{ num(gate.volume_ratio) }}</b>
          <el-tag v-if="gate.available && gate.regime15 === 'red' && (gate.volume_ratio ?? 0) >= 1.15" type="danger" size="small" effect="plain">红区放量 · 优先买点</el-tag></div>
        <div class="kv"><span>5分钟MACD柱</span><b>{{ num(gate.hist5) }}</b>
          <span>当日</span><b :class="(gate.day_ret ?? 0) >= 0 ? 'up' : 'down'">{{ pct(gate.day_ret) }}</b></div>
        <div class="hint">行情时点 {{ gate.as_of ? gate.as_of.slice(11, 19) : "尚无决策点" }}（红区可开仓；一旦转绿，转债大概率回落）</div>
      </div>

      <div class="gate-block">
        <div class="blk-title">15分钟节点时钟</div>
        <div class="clock-row">
          <div class="clock-main">
            <b class="big">{{ clock.now.slice(11, 19) }}</b>
            <el-tag :type="clock.market_open ? 'success' : 'info'" size="small" effect="dark">
              {{ clock.market_open ? "交易时段" : "非交易时段" }}</el-tag>
          </div>
          <div class="clock-phase">
            <el-tag :type="clock.in_window ? 'warning' : 'info'" size="small" effect="plain">
              {{ clock.in_window ? `节点窗口内 · ${clock.phase}` : (clock.phase === "closed" ? "已收盘" : "窗口外") }}
            </el-tag>
            <span class="hint">{{ phaseText }}</span>
          </div>
        </div>
        <div class="kv"><span>下一个节点</span><b class="big">{{ clock.next_node }}</b>
          <span>倒计时</span><b class="mono">{{ countdown }}</b></div>
        <div class="hint">每个节点前后各5分钟是建仓窗口：节点前看形成中的KDJ"快到底"开始试探，节点后等放量确认加仓</div>
      </div>

      <div class="gate-block">
        <div class="blk-title">实时模拟引擎</div>
        <div class="clock-row">
          <el-tag :type="engine.running ? 'success' : 'info'" size="large" effect="dark">
            {{ engine.running ? "运行中" : "已停止" }}</el-tag>
          <el-button size="small" :type="engine.running ? 'danger' : 'primary'" plain @click="$emit('toggle-engine')">
            {{ engine.running ? "停止" : "启动" }}</el-button>
        </div>
        <div class="kv"><span>每</span><b>{{ engine.interval_seconds }}</b><span>秒一轮 · 决策延迟</span>
          <b>{{ engine.decision_delay_seconds }}</b><span>秒</span></div>
        <div class="kv"><span>最近一轮</span><b>{{ engine.last_tick_at ? engine.last_tick_at.slice(11, 19) : "-" }}</b>
          <span>会话</span><b>{{ engine.sessions.length }}</b></div>
        <el-alert v-if="engine.last_error" type="error" :closable="false" show-icon
                  :title="`引擎异常：${engine.last_error}`" />
        <div v-else class="hint">只写模拟账本，不向东方财富客户端发送任何委托；买卖原因与回测逐字一致</div>
      </div>
    </div>
  </el-card>
</template>

<style scoped>
.gate-card :deep(.el-card__body) { padding: 12px 16px; }
.gate-grid { display: grid; grid-template-columns: 1.25fr 1fr 1fr; gap: 16px; }
@media (max-width: 1200px) { .gate-grid { grid-template-columns: 1fr; } }
.gate-block { border: 1px solid var(--el-border-color); border-radius: 8px; padding: 10px 12px;
  background: var(--el-fill-color-light); display: flex; flex-direction: column; gap: 6px; min-width: 0; }
.gate-block.red { border-color: var(--el-color-danger-light-5); }
.gate-block.green { border-color: var(--el-color-success-light-5); }
.blk-title { font-size: 12px; color: var(--el-text-color-secondary); }
.regime-row, .clock-row, .clock-main, .clock-phase { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.regime-row .mode { font-size: 14px; color: var(--el-text-color-primary); }
.clock-main .big { font-size: 22px; font-variant-numeric: tabular-nums; color: var(--el-text-color-primary); }
.kv { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 13px; color: var(--el-text-color-regular); }
.kv span { color: var(--el-text-color-secondary); font-size: 12px; }
.kv b { color: var(--el-text-color-primary); }
.kv .big { font-size: 16px; }
.mono { font-variant-numeric: tabular-nums; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); line-height: 1.5; }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
</style>
