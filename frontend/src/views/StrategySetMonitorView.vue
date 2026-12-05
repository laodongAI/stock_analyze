<script setup lang="ts">
/** 策略实时监控：6 套策略集在模拟盘上的每一步操作——为什么买、为什么卖、在哪个时间点；
    外加回测验证、复盘归因（为什么亏 / 应买未买 / 应卖未卖）与版本迭代闭环。
    数据全部来自策略集引擎的模拟账本（rs_*），只提醒不下单。 */
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { usePolling } from "@/composables/usePolling";
import {
  fetchSetsBoard, fetchSetsFills, fetchSetsOverview, setSetsPaperEnabled, startSetsEngine, stopSetsEngine,
  type Board, type EngineStatus, type FillRow, type MarketGate, type NodeClock, type Overview, type StrategySetSummary,
} from "@/api/strategySets";
import MarketGateCard from "@/components/strategy-sets/MarketGateCard.vue";
import StrategySetCards from "@/components/strategy-sets/StrategySetCards.vue";
import DecisionBoard from "@/components/strategy-sets/DecisionBoard.vue";
import TradeLedger from "@/components/strategy-sets/TradeLedger.vue";
import BacktestPanel from "@/components/strategy-sets/BacktestPanel.vue";
import ReviewPanel from "@/components/strategy-sets/ReviewPanel.vue";
import VersionsPanel from "@/components/strategy-sets/VersionsPanel.vue";

const tab = ref("live");
const overview = ref<Overview | null>(null);
const boards = ref<Board[]>([]);
const loadErr = ref("");
const busy = ref(false);
const seenFills = new Set<string>();

const sets = computed<StrategySetSummary[]>(() => overview.value?.sets ?? []);
const engine = computed<EngineStatus | null>(() => overview.value?.engine ?? null);
const gate = computed<MarketGate | null>(() => overview.value?.market_gate ?? null);
const clock = computed<NodeClock | null>(() => overview.value?.node_clock ?? null);
const marketOpen = computed(() => Boolean(overview.value?.node_clock?.market_open));

async function refresh() {
  try {
    const [o, b] = await Promise.all([fetchSetsOverview(), tab.value === "live" ? fetchSetsBoard() : Promise.resolve(null)]);
    overview.value = o;
    if (b) boards.value = b.boards;
    loadErr.value = "";
    if (tab.value === "live") await checkNewFills();
  } catch (e) {
    loadErr.value = (e as Error).message || String(e);
  }
}
const polling = usePolling(refresh, () => (marketOpen.value && tab.value === "live" ? 5000 : 15000));
polling.start();
watch([marketOpen, tab], () => polling.reschedule());
refresh();

/** 新成交提示：按 fill_id 去重；首轮只登记不弹窗，避免打开页面时刷屏。 */
async function checkNewFills() {
  try {
    const { fills } = await fetchSetsFills({ source: "paper", limit: 20 });
    const fresh = seenFills.size === 0 ? [] : fills.filter(f => !seenFills.has(f.fill_id));
    fills.forEach(f => seenFills.add(f.fill_id));
    fresh.slice(0, 5).forEach((f: FillRow) => ElMessage.info({
      message: `${f.side === "BUY" ? "买入" : "卖出"} ${f.code} ${f.quantity}张 @${Number(f.price).toFixed(3)} · ${f.reason}`,
      duration: 6000,
    }));
  } catch { /* 提示失败不影响主刷新 */ }
}

async function toggleEngine() {
  if (!engine.value) return;
  busy.value = true;
  try {
    const fn = engine.value.running ? stopSetsEngine : startSetsEngine;
    const r = await fn();
    overview.value = { ...(overview.value as Overview), engine: r.engine };
    ElMessage.success(r.engine.running ? "策略集模拟引擎已启动（交易时段每5分钟边界后约20秒决策）" : "策略集模拟引擎已停止");
  } catch (e) {
    ElMessage.error((e as Error).message || "引擎操作失败");
  } finally {
    busy.value = false;
  }
}

async function togglePaper(strategyId: string, version: number, enabled: boolean) {
  try {
    await setSetsPaperEnabled(strategyId, version, enabled);
    ElMessage.success(`${enabled ? "已启用" : "已停止"}模拟：${strategyId} v${version}`);
    await refresh();
  } catch (e) {
    ElMessage.error((e as Error).message || "模拟开关切换失败");
  }
}
</script>

<template>
  <div class="sm-page">
    <div class="sm-head">
      <div>
        <h2>策略实时监控</h2>
        <span class="hint">6 套策略集的模拟账本：每个节点为什么买 / 为什么没买 / 为什么卖，原因与时间点和回测逐字一致 · 仅模拟，不发送真实委托</span>
      </div>
    </div>
    <el-alert v-if="loadErr" type="warning" :closable="false" :title="loadErr" show-icon />

    <el-tabs v-model="tab" class="sm-tabs">
      <el-tab-pane label="实时监控" name="live" />
      <el-tab-pane label="回测验证" name="backtest" />
      <el-tab-pane label="复盘归因" name="review" />
      <el-tab-pane label="版本迭代" name="versions" />
    </el-tabs>

    <template v-if="tab === 'live'">
      <MarketGateCard v-if="gate && clock && engine" :gate="gate" :clock="clock" :engine="engine" @toggle-engine="toggleEngine" />
      <StrategySetCards :sets="sets" @toggle-paper="togglePaper" />
      <DecisionBoard :boards="boards" :sets="sets" />
      <TradeLedger :sets="sets" source="paper" />
    </template>
    <BacktestPanel v-else-if="tab === 'backtest'" :sets="sets" :active="tab === 'backtest'" />
    <ReviewPanel v-else-if="tab === 'review'" :sets="sets" :active="tab === 'review'" />
    <VersionsPanel v-else :sets="sets" :active="tab === 'versions'" @changed="refresh" />
  </div>
</template>

<style scoped>
.sm-page { padding: 12px 16px 20px; display: flex; flex-direction: column; gap: 12px; }
.sm-head h2 { margin: 0 0 4px; font-size: 18px; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.sm-tabs :deep(.el-tabs__header) { margin-bottom: 0; }
</style>
