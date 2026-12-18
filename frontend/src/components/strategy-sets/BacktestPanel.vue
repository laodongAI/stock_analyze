<script setup lang="ts">
/** 回测验证：选策略集与窗口跑一遍历史回放（与实时模拟共用同一套决策/账本/成交代码），并与模拟实测并列对比。
    只读本地沉淀的5分钟线，不产生网络请求；结果同时出现在"策略研究中心"的实验列表。 */
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { usePolling } from "@/composables/usePolling";
import KLineMultiPanel from "@/components/KLineMultiPanel.vue";
import {
  fetchSetsBacktestResult, fetchSetsBacktestStatus, fetchSetsCompare, fetchBacktestReplayKline, runSetsBacktest,
  type BacktestResult, type BacktestStatus, type CompareRow, type StrategySetSummary, type ReplayKlineResponse,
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
const selectedTradeIndex = ref(0);
const replayPeriod = ref<"5m"|"15m"|"30m"|"60m"|"1d">("5m");
const replayData = ref<ReplayKlineResponse|null>(null);
const replayLoading = ref(false);
const replayError = ref("");
const activeTrade = computed(() => detail.value?.trades[selectedTradeIndex.value] ?? null);
const replayIndicators = computed(() => { const x=replayData.value?.indicators; if(!x) return null; const n=(a:(number|null)[])=>a.map(v=>v??Number.NaN); return {...x,dif:n(x.dif),dea:n(x.dea),hist:n(x.hist),kdj_k:n(x.kdj_k),kdj_d:n(x.kdj_d),kdj_j:n(x.kdj_j)}; });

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

watch(() => detail.value?.key, () => { selectedTradeIndex.value=0; replayData.value=null; }, { immediate:true });
watch(() => [activeTrade.value?.trade_id,replayPeriod.value], () => { void loadReplayKline(); });
async function loadReplayKline() {
 const t=activeTrade.value; if(!t){replayData.value=null;return;}
 replayLoading.value=true; replayError.value="";
 try { replayData.value=await fetchBacktestReplayKline({code:t.code,start_day:t.day,end_day:t.day,entry_time:t.entry_at,exit_time:t.exit_at,entry_price:t.entry_price,exit_price:t.exit_price,period:replayPeriod.value}); }
 catch(e){replayData.value=null;replayError.value=(e as Error).message||"K线加载失败";}
 finally{replayLoading.value=false;}
}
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
        <div class="detail-head"><b>{{ detail.name }} v{{ detail.version }}</b><span class="hint">选择交易，左侧联动显示成交点</span></div>
        <div class="replay-split">
          <section class="replay-chart">
            <div class="replay-toolbar"><b>K线回放 · {{ activeTrade?.code || "选择交易" }}</b>
              <el-select v-model="replayPeriod" size="small" style="width: 112px">
                <el-option label="5分钟" value="5m"/><el-option label="15分钟" value="15m"/>
                <el-option label="30分钟" value="30m"/><el-option label="60分钟" value="60m"/><el-option label="日线" value="1d"/>
              </el-select>
            </div>
            <div v-if="replayLoading" class="replay-placeholder">正在加载行情…</div>
            <el-alert v-else-if="replayError" :title="replayError" type="warning" :closable="false"/>
            <KLineMultiPanel v-else-if="replayData" :kline="{ times: replayData.times, ohlc: replayData.ohlc, volume: replayData.volume }"
              :indicators="replayIndicators!" :trades="activeTrade ? [{ entry_time: activeTrade.entry_at, exit_time: activeTrade.exit_at, entry_price: activeTrade.entry_price, exit_price: activeTrade.exit_price, ret: activeTrade.ret }] : []"/>
            <div v-else class="replay-placeholder">请选择右侧交易明细</div>
          </section>
          <aside class="replay-ledger"><div class="ledger-title">交易明细 · {{ detail.trades.length }}笔</div>
            <div class="ledger-scroll">
              <button v-for="(trade,index) in detail.trades" :key="trade.trade_id || index" class="trade-item"
                :class="{active:selectedTradeIndex===index}" @click="selectedTradeIndex=index">
                <div class="trade-top"><b>{{ trade.code }}</b><span>{{ trade.day }}</span><strong :class="cls(trade.pnl)">{{ money(trade.pnl) }}</strong></div>
                <div class="trade-sub">{{ clock(trade.entry_at) }} 买入 → {{ clock(trade.exit_at) }} 卖出 · {{ trade.stages.length }}批</div>
                <div class="trade-sub">买 {{ trade.entry_price.toFixed(3) }} / 卖 {{ trade.exit_price.toFixed(3) }} · 收益 {{ pct(trade.ret) }}</div>
                <div class="trade-reason">{{ trade.exit_reason || "—" }}</div>
              </button>
              <div v-if="!detail.trades.length" class="replay-placeholder">暂无已完成交易</div>
            </div>
          </aside>
        </div>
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
.detail { margin-top:12px; display:flex; flex-direction:column; gap:8px; }
.replay-split { display:grid; grid-template-columns:minmax(0,7fr) minmax(280px,3fr); gap:10px; min-height:560px; }
.replay-chart,.replay-ledger { min-width:0; border:1px solid var(--el-border-color); border-radius:6px; padding:8px; }
.replay-toolbar,.ledger-title { height:30px; display:flex; align-items:center; justify-content:space-between; font-size:12px; }
.replay-placeholder { min-height:500px; display:grid; place-items:center; color:var(--el-text-color-secondary); font-size:12px; }
.ledger-scroll { max-height:590px; overflow:auto; display:flex; flex-direction:column; gap:6px; }
.trade-item { text-align:left; color:var(--el-text-color-primary); background:transparent; border:1px solid var(--el-border-color-lighter); border-radius:5px; padding:8px; cursor:pointer; }
.trade-item.active { border-color:var(--el-color-primary); background:var(--el-fill-color-dark); box-shadow:inset 3px 0 var(--el-color-primary); }
.trade-top { display:flex; align-items:center; gap:8px; font-size:12px; } .trade-top span { flex:1; color:var(--el-text-color-secondary); }
.trade-sub,.trade-reason { margin-top:5px; font-size:11px; color:var(--el-text-color-secondary); }
@media(max-width:1050px){.replay-split{grid-template-columns:1fr}.ledger-scroll{max-height:320px}}
.detail-head { display: flex; align-items: center; gap: 10px; }
.coverage { margin-top: 12px; }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
.bt-card :deep(.el-table__row) { cursor: pointer; }
</style>
