<script setup lang="ts">
/** 回测验证：选策略集与窗口跑一遍历史回放（与实时模拟共用同一套决策/账本/成交代码），并与模拟实测并列对比。
    只读本地沉淀的5分钟线，不产生网络请求；结果同时出现在"策略研究中心"的实验列表。 */
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { usePolling } from "@/composables/usePolling";
import FusionEquityChart from "@/components/FusionEquityChart.vue";
import {
  fetchSetsBacktestResult, fetchSetsBacktestStatus, fetchSetsCompare, runSetsBacktest,
  type BacktestResult, type BacktestStatus, type CompareRow, type StrategySetSummary,
} from "@/api/strategySets";

type SetResult = BacktestResult["results"]["sets"][number];
type SetRow = SetResult & { key: string; paper?: CompareRow };

const props = defineProps<{ sets: StrategySetSummary[]; active: boolean }>();

const selected = ref<string[]>([]);
const windowDays = ref(30);
const maxCodes = ref(60);
const status = ref<BacktestStatus | null>(null);
const result = ref<BacktestResult | null>(null);
const compare = ref<CompareRow[]>([]);
const error = ref("");
const starting = ref(false);
const wasRunning = ref(false);
const pickedKey = ref("");

const rows = computed<SetRow[]>(() => (result.value?.results.sets ?? []).map(s => ({
  ...s, key: `${s.strategy_id}@v${s.version}`,
  paper: compare.value.find(c => c.strategy_id === s.strategy_id && c.version === s.version),
})));
const detail = computed<SetRow | null>(() => rows.value.find(r => r.key === pickedKey.value) ?? rows.value[0] ?? null);
const equityTimes = computed(() => (detail.value?.equity ?? []).map(e => e.dt.slice(5, 16)));
const equityValues = computed(() => (detail.value?.equity ?? []).map(e => e.equity));
const datasetInfo = computed(() => (result.value?.results.dataset ?? {}) as Record<string, unknown>);
const skipped = computed(() => Array.isArray(datasetInfo.value.skipped) ? datasetInfo.value.skipped.length : 0);
const PHASE: Record<string, string> = { queued: "排队中", loading: "加载本地数据", replaying: "逐时点回放",
                                        saving: "保存结果", done: "已完成", failed: "失败" };
const running = computed(() => Boolean(status.value?.running));

watch(() => props.sets, (sets) => {
  if (!selected.value.length) selected.value = sets.map(s => s.strategy_id);
}, { immediate: true });

async function loadResult(runId?: string | null) {
  try {
    result.value = await fetchSetsBacktestResult(runId);
    error.value = "";
  } catch (e) {
    result.value = null;
    const message = (e as Error).message || String(e);
    if (!message.includes("还没有")) error.value = message;
  }
  try {
    compare.value = (await fetchSetsCompare()).rows;
  } catch { /* 对比数据失败不影响回测结果展示 */ }
}
async function tick() {
  try {
    const next = await fetchSetsBacktestStatus();
    status.value = next;
    if (wasRunning.value && !next.running) {
      if (next.phase === "done") {
        await loadResult(next.run_id ?? next.latest_run_id);
        ElMessage.success(`回测完成：${result.value?.results.sets.length ?? 0} 套策略集，${result.value?.days ?? 0} 个交易日`);
      } else if (next.phase === "failed") {
        error.value = `回测失败：${next.error ?? "未知错误"}`;
        ElMessage.error(error.value);
      }
    }
    wasRunning.value = next.running;
  } catch { /* 轮询失败不打断页面 */ }
}
const polling = usePolling(tick, () => (running.value ? 1000 : 30000), () => props.active);
polling.start();
watch(running, () => polling.reschedule());
watch(() => props.active, async (active) => {
  if (!active) return;
  await tick();
  if (status.value?.latest_run_id && !result.value) await loadResult(status.value.latest_run_id);
}, { immediate: true });

async function run() {
  if (!selected.value.length) {
    ElMessage.warning("请至少选择一套策略集");
    return;
  }
  starting.value = true;
  try {
    status.value = await runSetsBacktest({ strategy_ids: selected.value, window_days: windowDays.value,
                                           max_codes: maxCodes.value });
    wasRunning.value = true;
    polling.reschedule();
    ElMessage.info(`回测已在后台启动：${selected.value.length} 套策略集 × 最近 ${windowDays.value} 个已收盘交易日`);
  } catch (e) {
    ElMessage.error((e as Error).message || "回测启动失败");
  } finally {
    starting.value = false;
  }
}

const pct = (v: number | null | undefined, digits = 2) =>
  v == null ? "-" : `${v > 0 ? "+" : ""}${(Number(v) * 100).toFixed(digits)}%`;
const money = (v: number | null | undefined) =>
  v == null ? "-" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(0)}`;
const cls = (v: number | null | undefined) => v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "";
const clock = (iso: string) => iso.slice(11, 16);
</script>

<template>
  <el-card shadow="never" class="bt-card">
    <template #header>
      <div class="bt-head">
        <b>回测验证</b>
        <span class="hint">回放与实时模拟共用同一套决策、账本与成交规则：信号在5分钟Bar收盘确认，下一根Bar开盘成交</span>
        <span class="spacer" />
        <el-select v-model="selected" multiple collapse-tags collapse-tags-tooltip size="small" placeholder="策略集" style="width: 300px">
          <el-option v-for="s in sets" :key="s.strategy_id" :label="s.name" :value="s.strategy_id" />
        </el-select>
        <el-select v-model="windowDays" size="small" style="width: 150px">
          <el-option :value="10" label="最近 10 个交易日" />
          <el-option :value="20" label="最近 20 个交易日" />
          <el-option :value="30" label="最近 30 个交易日" />
        </el-select>
        <el-select v-model="maxCodes" size="small" style="width: 130px">
          <el-option :value="30" label="成交额前 30 只" />
          <el-option :value="60" label="成交额前 60 只" />
          <el-option :value="90" label="成交额前 90 只" />
        </el-select>
        <el-button type="primary" size="small" :loading="starting || running" @click="run">运行回测</el-button>
      </div>
    </template>

    <div v-if="status" class="status-line">
      <el-tag :type="running ? 'warning' : status.phase === 'done' ? 'success' : status.phase === 'failed' ? 'danger' : 'info'"
              size="small" effect="dark">{{ running ? PHASE[status.phase] || status.phase : PHASE[status.phase] || status.phase }}</el-tag>
      <template v-if="running">
        <el-progress :percentage="status.total ? Math.round(status.done / status.total * 100) : 0" :stroke-width="8" style="width: 260px" />
        <span class="hint">{{ status.done }}/{{ status.total }} {{ status.label }}</span>
      </template>
      <span v-else-if="status.finished_at" class="hint">上次任务 {{ status.started_at?.replace("T", " ") }} → {{ status.finished_at.replace("T", "") }}</span>
      <span class="hint">5分钟线本地保留 30 个交易日，回测窗口以此为准</span>
    </div>
    <el-alert v-if="error" type="warning" :closable="false" :title="error" show-icon />
    <el-empty v-else-if="!result && !running" :image-size="70" description="还没有回测结果：选择策略集与窗口后点“运行回测”（约 1 分钟）" />

    <template v-if="result">
      <div class="window-line hint">
        窗口 {{ result.results.window.start?.slice(0, 10) }} → {{ result.results.window.end?.slice(0, 10) }} ·
        {{ result.results.window.days }} 个已收盘交易日 · 标的 {{ result.results.window.universe }} 只 ·
        {{ result.results.window.bar_minutes }} 分钟Bar · 任务 {{ result.run_id }}（{{ result.created_at.replace("T", " ") }}）
      </div>
      <el-table :data="rows" size="small" highlight-current-row :row-key="(row: SetRow) => row.key"
                @row-click="(row: SetRow) => pickedKey = row.key" style="width: 100%">
        <el-table-column label="策略集@版本" min-width="190">
          <template #default="{ row }"><b>{{ row.name }}</b><span class="hint"> v{{ row.version }}</span></template>
        </el-table-column>
        <el-table-column label="回测收益" width="96" align="right">
          <template #default="{ row }"><b :class="cls(row.metrics.total_return)">{{ pct(row.metrics.total_return) }}</b></template>
        </el-table-column>
        <el-table-column label="最大回撤" width="88" align="right">
          <template #default="{ row }"><span class="down">{{ pct(row.metrics.max_drawdown) }}</span></template>
        </el-table-column>
        <el-table-column label="夏普" width="66" align="right">
          <template #default="{ row }">{{ row.metrics.sharpe == null ? "-" : Number(row.metrics.sharpe).toFixed(2) }}</template>
        </el-table-column>
        <el-table-column label="回合" width="60" align="right">
          <template #default="{ row }">{{ row.metrics.trades }}</template>
        </el-table-column>
        <el-table-column label="胜率" width="70" align="right">
          <template #default="{ row }">{{ pct(row.metrics.win_rate, 0) }}</template>
        </el-table-column>
        <el-table-column label="手续费" width="84" align="right">
          <template #default="{ row }"><span class="hint">{{ Number(row.fees).toFixed(0) }}</span></template>
        </el-table-column>
        <el-table-column label="期末持仓" width="80" align="right">
          <template #default="{ row }">{{ row.open_positions }}</template>
        </el-table-column>
        <el-table-column label="模拟实测盈亏" width="110" align="right">
          <template #default="{ row }"><b :class="cls(row.paper?.paper.pnl)">{{ money(row.paper?.paper.pnl) }}</b></template>
        </el-table-column>
        <el-table-column label="实测回合 / 天数" width="120" align="right">
          <template #default="{ row }"><span class="hint">{{ row.paper?.paper.trades ?? 0 }} 笔 / {{ row.paper?.paper.days ?? 0 }} 日</span></template>
        </el-table-column>
      </el-table>

      <div v-if="detail" class="detail">
        <div class="detail-head">
          <b>{{ detail.name }} v{{ detail.version }}</b>
          <span class="hint">权益曲线（初始 100 万）· 点击表格行切换</span>
        </div>
        <FusionEquityChart :times="equityTimes" :values="equityValues" />
        <el-table :data="detail.trades" size="small" max-height="360" style="width: 100%">
          <el-table-column label="买入 → 卖出" width="120">
            <template #default="{ row }">{{ clock(row.entry_at) }} → {{ clock(row.exit_at) }}</template>
          </el-table-column>
          <el-table-column label="日期" width="96"><template #default="{ row }"><span class="hint">{{ row.day }}</span></template></el-table-column>
          <el-table-column label="转债" width="90"><template #default="{ row }"><b>{{ row.code }}</b></template></el-table-column>
          <el-table-column label="批次" width="72"><template #default="{ row }">{{ row.stages.length }} 批</template></el-table-column>
          <el-table-column label="收益率" width="84" align="right">
            <template #default="{ row }"><b :class="cls(row.ret)">{{ pct(row.ret) }}</b></template>
          </el-table-column>
          <el-table-column label="盈亏" width="90" align="right">
            <template #default="{ row }"><span :class="cls(row.pnl)">{{ money(row.pnl) }}</span></template>
          </el-table-column>
          <el-table-column label="持有" width="70" align="right"><template #default="{ row }">{{ row.bars_held }} 根</template></el-table-column>
          <el-table-column label="最高浮盈" width="86" align="right">
            <template #default="{ row }">{{ pct(row.max_gain) }}</template>
          </el-table-column>
          <el-table-column label="卖出原因" min-width="420"><template #default="{ row }"><span class="hint">{{ row.exit_reason }}</span></template></el-table-column>
        </el-table>
      </div>

      <el-collapse class="coverage">
        <el-collapse-item :title="`数据覆盖：已加载 ${datasetInfo.loaded ?? '-'} 只（含正股 ${datasetInfo.with_stock ?? '-'} 只），成交量口径不可信的Bar ${datasetInfo.untrusted_bars ?? 0} 根，跳过 ${skipped} 只`"
                          name="coverage">
          <div class="hint">成交量口径不可信的Bar不参与模拟成交（沿用模拟成交的可信口径闸门）；可在“数据审查”页回补。窗口内数据不足的券会被自动剔除并列在下方。</div>
          <el-table :data="result.results.coverage" size="small" max-height="260">
            <el-table-column label="代码" width="100"><template #default="{ row }">{{ row.code }}</template></el-table-column>
            <el-table-column label="名称" min-width="140"><template #default="{ row }">{{ row.name }}</template></el-table-column>
            <el-table-column label="天数" width="80" align="right"><template #default="{ row }">{{ row.days }}</template></el-table-column>
            <el-table-column label="首根" width="170"><template #default="{ row }">{{ row.first }}</template></el-table-column>
            <el-table-column label="末根" width="170"><template #default="{ row }">{{ row.last }}</template></el-table-column>
          </el-table>
        </el-collapse-item>
      </el-collapse>
    </template>
  </el-card>
</template>

<style scoped>
.bt-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.spacer { flex: 1; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.status-line { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }
.window-line { margin: 4px 0 8px; }
.detail { margin-top: 12px; display: flex; flex-direction: column; gap: 8px; }
.detail-head { display: flex; align-items: center; gap: 10px; }
.coverage { margin-top: 12px; }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
.bt-card :deep(.el-table__row) { cursor: pointer; }
</style>
