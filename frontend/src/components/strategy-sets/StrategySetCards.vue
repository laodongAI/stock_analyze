<script setup lang="ts">
/** 策略集卡片：主力版本、今日/累计模拟业绩、回测业绩、实时会话状态、模拟开关。 */
import { computed } from "vue";
import type { StrategySetSummary } from "@/api/strategySets";

const props = defineProps<{ sets: StrategySetSummary[] }>();
const emit = defineEmits<{ (e: "toggle-paper", strategyId: string, version: number, enabled: boolean): void }>();

const cards = computed(() => props.sets.map(item => {
  const version = item.active_version ?? item.latest_version;
  const paperOn = version != null && item.paper_versions.includes(version);
  const backtest = item.backtest?.metrics ?? null;
  const window = item.backtest?.window as { days?: number; start?: string; end?: string } | null | undefined;
  return { ...item, version, paperOn, backtest, window };
}));
const pct = (v: number | null | undefined, digits = 2) =>
  v == null ? "-" : `${v > 0 ? "+" : ""}${(Number(v) * 100).toFixed(digits)}%`;
const money = (v: number | null | undefined) =>
  v == null ? "-" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(0)}`;
const cls = (v: number | null | undefined) => v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "";
</script>

<template>
  <div class="set-grid">
    <el-card v-for="c in cards" :key="c.strategy_id" shadow="hover" class="set-card" :class="{ off: !c.paperOn }">
      <div class="set-head">
        <div class="set-title" :title="c.description">
          <b>{{ c.name }}</b>
          <el-tag size="small" effect="plain">v{{ c.version ?? "-" }}</el-tag>
          <el-tag v-if="(c.versions || []).length > 1" size="small" type="warning" effect="plain">
            已迭代 {{ c.versions.length - 1 }} 版</el-tag>
        </div>
        <el-switch :model-value="c.paperOn" size="small" inline-prompt active-text="模拟" inactive-text="停"
                   :disabled="c.version == null"
                   @change="(v: string | number | boolean) => emit('toggle-paper', c.strategy_id, c.version ?? 0, Boolean(v))" />
      </div>
      <div class="hint">{{ c.regularities || "自定义策略集" }} · {{ c.strategy_id }}</div>

      <div class="metrics">
        <div class="metric">
          <span class="m-label">今日模拟盈亏</span>
          <b class="m-value" :class="cls(c.paper.today.pnl)">{{ money(c.paper.today.pnl) }}</b>
          <span class="m-sub">{{ c.paper.today.trades }} 笔 · 胜率 {{ pct(c.paper.today.win_rate, 0) }}</span>
        </div>
        <div class="metric">
          <span class="m-label">累计模拟</span>
          <b class="m-value" :class="cls(c.paper.total.pnl)">{{ money(c.paper.total.pnl) }}</b>
          <span class="m-sub">{{ c.paper.total.trades }} 笔 / {{ c.paper.days }} 日 · 胜率 {{ pct(c.paper.total.win_rate, 0) }}</span>
        </div>
        <div class="metric">
          <span class="m-label">回测{{ c.window?.days ? `（${c.window.days}日）` : "" }}</span>
          <b class="m-value" :class="cls(c.backtest?.total_return)">{{ pct(c.backtest?.total_return) }}</b>
          <span class="m-sub" v-if="c.backtest">回撤 {{ pct(c.backtest.max_drawdown) }} · {{ c.backtest.trades }} 笔 · 胜率 {{ pct(c.backtest.win_rate, 0) }}</span>
          <span class="m-sub" v-else>尚未回测</span>
        </div>
      </div>

      <div class="live-row">
        <template v-if="c.live">
          <el-tag type="success" size="small" effect="plain">监控池 {{ c.live.pool.length }} 只</el-tag>
          <span class="hint">持仓 <b>{{ c.live.positions }}</b> · 在途 <b>{{ c.live.pending }}</b> ·
            权益 <b>{{ c.live.equity.toFixed(0) }}</b></span>
          <span class="hint">最近决策 {{ c.live.last_slot ? c.live.last_slot.slice(11, 19) : "-" }}</span>
        </template>
        <span v-else class="hint">{{ c.paperOn ? "已启用模拟 · 等待交易时段首个决策点" : "未启用实时模拟" }}</span>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.set-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
@media (max-width: 1500px) { .set-grid { grid-template-columns: repeat(2, 1fr); } }
@media (max-width: 1000px) { .set-grid { grid-template-columns: 1fr; } }
.set-card :deep(.el-card__body) { padding: 12px 14px; display: flex; flex-direction: column; gap: 6px; }
.set-card.off { opacity: 0.72; }
.set-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.set-title { display: flex; align-items: center; gap: 6px; min-width: 0; }
.set-title b { font-size: 14px; color: var(--el-text-color-primary); white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.hint b { color: var(--el-text-color-regular); }
.metrics { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
.metric { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.m-label { font-size: 11px; color: var(--el-text-color-secondary); white-space: nowrap; }
.m-value { font-size: 16px; font-variant-numeric: tabular-nums; color: var(--el-text-color-primary); }
.m-sub { font-size: 11px; color: var(--el-text-color-secondary); }
.live-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; border-top: 1px dashed var(--el-border-color-lighter);
  padding-top: 6px; min-height: 26px; }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
</style>
