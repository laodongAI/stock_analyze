<script setup lang="ts">
/** 复盘归因：为什么亏损 / 应买未买 / 应卖未卖。点任意明细行打开当日复盘K线（带标点）。
    报告由后端对近30日回放结果生成；"应买/应卖"是事后视角，只用于复盘和调参依据。 */
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { usePolling } from "@/composables/usePolling";
import {
  fetchSetsReview, fetchSetsIterations, runSetsReview,
  type EvolutionStatus, type Review, type ReviewAvailable, type ReviewCondition, type ReviewLossItem,
  type ReviewMissedBuyItem, type ReviewMissedSellItem, type StrategySetSummary,
} from "@/api/strategySets";
import ReviewKlineDialog from "@/components/strategy-sets/ReviewKlineDialog.vue";

const props = defineProps<{ sets: StrategySetSummary[]; active: boolean }>();
/** 明细行点击：带走代码与日期打开复盘K线（亏损回合、应卖未卖两类表的公共形状）。 */
type ClickRow = { code: string; day?: string | null };

const strategyId = ref("");
const version = ref<number | null>(null);
const day = ref("");
const review = ref<Review | null>(null);
const available = ref<ReviewAvailable[]>([]);
const error = ref("");
const loading = ref(false);
const status = ref<EvolutionStatus | null>(null);
const busy = ref(false);
const wasRunning = ref(false);
const kline = ref({ visible: false, code: "", day: "", title: "" });

const current = computed(() => props.sets.find(s => s.strategy_id === strategyId.value) ?? null);
const versions = computed(() => current.value?.versions ?? []);
const days = computed(() => available.value.filter(a => a.strategy_id === strategyId.value
  && (!version.value || a.version === version.value)));

async function load() {
  if (!strategyId.value) return;
  loading.value = true;
  try {
    const result = await fetchSetsReview({ strategy_id: strategyId.value, version: version.value ?? undefined,
                                            day: day.value || undefined });
    review.value = result.review;
    available.value = result.available;
    error.value = "";
  } catch (e) {
    error.value = (e as Error).message || String(e);
  } finally {
    loading.value = false;
  }
}

/** 轮询迭代任务状态：手动触发的复盘在后台跑，结束后自动刷新报告。 */
async function tick() {
  try {
    const result = await fetchSetsIterations(strategyId.value);
    const running = result.status.running;
    status.value = result.status;
    if (wasRunning.value && !running) {
      await load();
      const failed = result.status.phase === "failed";
      (failed ? ElMessage.warning : ElMessage.success)(failed ? `复盘任务失败：${result.status.error}` : "复盘已重新生成");
    }
    wasRunning.value = running;
  } catch { /* 轮询失败不打断页面；下次再试 */ }
}
const polling = usePolling(tick, () => (status.value?.running ? 1500 : 20000), () => props.active);
polling.start();
watch(() => status.value?.running, () => polling.reschedule());

watch(() => props.sets, (sets) => {
  if (!strategyId.value && sets.length) {
    strategyId.value = sets[0].strategy_id;
    version.value = sets[0].active_version ?? sets[0].latest_version ?? null;
    load();
    tick();
  }
}, { immediate: true });
watch(() => props.active, (active) => { if (active) { load(); tick(); } });

function pickStrategy(id: string) {
  const set = props.sets.find(s => s.strategy_id === id);
  version.value = set?.active_version ?? set?.latest_version ?? null;
  day.value = "";
  load();
}
function pickVersion() { day.value = ""; load(); }
async function regenerate() {
  busy.value = true;
  try {
    status.value = await runSetsReview({ strategy_ids: strategyId.value ? [strategyId.value] : [] });
    wasRunning.value = true;
    polling.reschedule();
    ElMessage.info("复盘任务已在后台启动（约 1 分钟）：只重算复盘报告，不调参、不生成版本");
  } catch (e) {
    ElMessage.error((e as Error).message || "复盘任务启动失败");
  } finally {
    busy.value = false;
  }
}
function openKline(code: string, dayOfItem: string) {
  kline.value = { visible: true, code, day: dayOfItem, title: `复盘K线 ${code} ${dayOfItem}` };
}

const pct = (v: number | null | undefined, digits = 2) =>
  v == null ? "-" : `${v > 0 ? "+" : ""}${(Number(v) * 100).toFixed(digits)}%`;
const money = (v: number | null | undefined) =>
  v == null ? "-" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(0)}`;
const cls = (v: number | null | undefined) => v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "";
const clock = (iso: string | null | undefined) => iso ? iso.slice(11, 16) : "-";
const statusTag = (status: string) => status === "blocked" ? "warning" : status === "uncovered" ? "info" : "success";
const STATUS_LABEL: Record<string, string> = { blocked: "被拦截", uncovered: "规则未覆盖", pool: "不在监控池" };
const SAMPLE_LABEL: Record<string, string> = {
  c15_vr: "15分钟量比", vr5: "5分钟量比", j15l: "J", k15l: "K", stk_day_ret: "正股当日", stk_ret3: "正股近15分钟",
  idx_vr15: "指数量比", c15_ret: "15分钟涨跌", hist: "MACD柱", hist_prev5: "前一根柱", j15l_prev: "前一根J",
  close: "收盘", prev_low5: "前一根低点", gap: "距前低", falling_bars: "J回落的Bar数", k15l_d: "D",
};
const SAMPLE_PCT = new Set(["stk_day_ret", "stk_ret3", "c15_ret", "gap", "idx_day_ret", "day_ret"]);
function samplesText(c: ReviewCondition): string {
  const samples = (c.samples ?? {}) as Record<string, unknown>;
  const parts = Object.entries(samples).map(([key, value]) => {
    const label = SAMPLE_LABEL[key] ?? key;
    if (key === "phase_dist") return `相位分布 ${Object.entries((value ?? {}) as Record<string, unknown>).map(([k, n]) => `${k} ${n}`).join("/")}`;
    const num = Number(value);
    if (!Number.isFinite(num)) return "";
    return `${label} ${SAMPLE_PCT.has(key) ? pct(num) : key === "d15l" ? num.toFixed(1) : num.toFixed(2)}`;
  }).filter(Boolean);
  return parts.join(" · ");
}
const lossRowKey = (row: ReviewLossItem) => row.trade_id;
const buyRowKey = (row: ReviewMissedBuyItem) => `${row.code}-${row.at}`;
const sellRowKey = (row: ReviewMissedSellItem) => row.trade_id;
</script>

<template>
  <div class="review-panel">
    <el-card shadow="never">
      <div class="review-head">
        <b>复盘归因</b>
        <el-select v-model="strategyId" size="small" style="width: 200px" @change="pickStrategy">
          <el-option v-for="s in sets" :key="s.strategy_id" :label="s.name" :value="s.strategy_id" />
        </el-select>
        <el-select v-model="version" size="small" style="width: 120px" @change="pickVersion">
          <el-option v-for="v in versions" :key="v.version" :label="`v${v.version}${v.is_active ? '（主力）' : ''}`" :value="v.version" />
        </el-select>
        <el-select v-model="day" size="small" clearable placeholder="最近一次" style="width: 150px" @change="load">
          <el-option v-for="d in days" :key="`${d.strategy_id}-${d.version}-${d.day}`" :label="d.day" :value="d.day" />
        </el-select>
        <span v-if="status?.running" class="hint">后台任务 {{ status.phase }} {{ status.done }}/{{ status.total }} {{ status.label }}</span>
        <span class="spacer" />
        <el-button size="small" :loading="busy || status?.running" @click="regenerate">重新复盘（只重算报告）</el-button>
      </div>
      <el-alert v-if="error" type="warning" :closable="false" :title="error" show-icon />
      <el-empty v-else-if="!loading && !review" :image-size="70"
                :description="`还没有复盘报告：点“重新复盘”只重算报告，或到“版本迭代”页立即迭代一轮（约 1~3 分钟）`" />
    </el-card>

    <template v-if="review">
      <el-card shadow="never" v-loading="loading">
        <div class="tiles">
          <div class="tile"><span class="t-label">回放窗口</span><b class="t-value sm">{{ review.window.start?.slice(0, 10) }} → {{ review.window.end?.slice(0, 10) }}</b>
            <span class="t-sub">{{ review.window.days }} 个交易日 · 报告日 {{ review.day }}</span></div>
          <div class="tile"><span class="t-label">回合</span><b class="t-value">{{ review.summary.trades }}</b>
            <span class="t-sub">亏损 {{ review.summary.losses }} 笔 · 费用 {{ review.summary.fees.toFixed(0) }}</span></div>
          <div class="tile"><span class="t-label">回放盈亏</span><b class="t-value" :class="cls(review.summary.pnl)">{{ money(review.summary.pnl) }}</b>
            <span class="t-sub">胜率 {{ pct(review.summary.trades ? review.summary.wins / review.summary.trades : null, 0) }}</span></div>
          <div class="tile"><span class="t-label">应买未买（池内）</span><b class="t-value">{{ review.missed_buys.in_pool }}</b>
            <span class="t-sub">被拦截 {{ review.missed_buys.blocked.count }} · 规则未覆盖 {{ review.missed_buys.uncovered.count }}</span></div>
          <div class="tile"><span class="t-label">应卖未卖</span><b class="t-value">{{ review.missed_sells.count }}</b>
            <span class="t-sub">平均少赚 {{ pct(review.missed_sells.avg_gap) }} · 约 {{ review.missed_sells.gain_left.toFixed(0) }} 元</span></div>
        </div>
        <el-table :data="review.summary.exits" size="small" style="width: 100%; margin-top: 8px">
          <el-table-column label="离场类型" min-width="120"><template #default="{ row }">{{ row.label }}</template></el-table-column>
          <el-table-column label="笔数" width="72" align="right"><template #default="{ row }">{{ row.trades }}</template></el-table-column>
          <el-table-column label="胜率" width="80" align="right"><template #default="{ row }">{{ pct(row.win_rate, 0) }}</template></el-table-column>
          <el-table-column label="盈亏" width="100" align="right"><template #default="{ row }"><b :class="cls(row.pnl)">{{ money(row.pnl) }}</b></template></el-table-column>
          <el-table-column label="平均收益" width="96" align="right"><template #default="{ row }"><span :class="cls(row.avg_ret)">{{ pct(row.avg_ret) }}</span></template></el-table-column>
        </el-table>
      </el-card>

      <el-card shadow="never" v-loading="loading">
        <template #header><b>为什么亏损</b><span class="hint">每笔亏损按首要/次要原因归类；同一回合可能命中多条</span></template>
        <div class="split">
          <el-table :data="review.losses.causes" size="small" style="width: 100%">
            <el-table-column label="原因" min-width="170"><template #default="{ row }">{{ row.label }}</template></el-table-column>
            <el-table-column label="命中" width="64" align="right"><template #default="{ row }">{{ row.trades }}</template></el-table-column>
            <el-table-column label="其中首要" width="84" align="right"><template #default="{ row }">{{ row.primary }}</template></el-table-column>
            <el-table-column label="亏损额" width="96" align="right"><template #default="{ row }"><span class="down">{{ row.pnl.toFixed(0) }}</span></template></el-table-column>
            <el-table-column label="平均收益" width="96" align="right"><template #default="{ row }">{{ pct(row.avg_ret) }}</template></el-table-column>
          </el-table>
          <el-table :data="review.losses.items" size="small" :row-key="lossRowKey" max-height="360" style="width: 100%"
                    @row-click="(row: ClickRow) => openKline(row.code, row.day ?? '')">
            <el-table-column label="亏损回合明细" min-width="420">
              <template #default="{ row }">
                <div class="loss-row">
                  <el-link type="primary" :underline="false">{{ row.code }}</el-link>
                  <span class="hint">{{ row.day }} {{ clock(row.entry_at) }}→{{ clock(row.exit_at) }}</span>
                  <b :class="cls(row.pnl)">{{ pct(row.ret) }}</b>
                  <span class="hint">{{ row.exit_label }}{{ row.max_gain != null ? ` · 最高浮盈 ${pct(row.max_gain)}` : "" }}</span>
                </div>
                <div class="hint">{{ row.cause_labels.join("；") }}</div>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </el-card>

      <el-card shadow="never" v-loading="loading">
        <template #header><b>应买未买</b><span class="hint">事后看每段"低点→其后{{ review.missed_buys.horizon_bars }}根内高点 ≥{{ pct(review.missed_buys.swing_pct, 1) }}"的行情，策略为什么没吃到</span></template>
        <div class="tiles small">
          <div class="tile"><span class="t-label">事后机会总数</span><b class="t-value">{{ review.missed_buys.episodes }}</b>
            <span class="t-sub">已持有/已委托 {{ review.missed_buys.captured }} · 池内错失 {{ review.missed_buys.in_pool }}</span></div>
          <div class="tile"><span class="t-label">监控池外的机会</span><b class="t-value">{{ review.missed_buys.pool.count }}</b>
            <span class="t-sub">选债问题，与买卖规则无关 · 平均 {{ pct(review.missed_buys.pool.avg_gain) }}</span></div>
        </div>
        <div class="split three">
          <div>
            <div class="sub-title">规则已触发但被拦截（{{ review.missed_buys.blocked.count }}）</div>
            <el-table :data="review.missed_buys.blocked.by_category" size="small">
              <el-table-column label="拦截原因" min-width="150"><template #default="{ row }">{{ row.label }}</template></el-table-column>
              <el-table-column label="次数" width="64" align="right"><template #default="{ row }">{{ row.count }}</template></el-table-column>
            </el-table>
          </div>
          <div>
            <div class="sub-title">规则未覆盖：缺哪些条件（{{ review.missed_buys.uncovered.count }}）</div>
            <el-table :data="review.missed_buys.uncovered.by_condition" size="small" max-height="260">
              <el-table-column label="未满足的条件" min-width="150"><template #default="{ row }">{{ row.label }}</template></el-table-column>
              <el-table-column label="次数" width="60" align="right"><template #default="{ row }">{{ row.count }}</template></el-table-column>
              <el-table-column label="只差这一条" width="88" align="right"><template #default="{ row }">{{ row.only_missing ?? 0 }}</template></el-table-column>
              <el-table-column label="当时实际值（中位数）" min-width="200"><template #default="{ row }"><span class="hint">{{ samplesText(row) }}</span></template></el-table-column>
            </el-table>
          </div>
          <div>
            <div class="sub-title">明细（按错失幅度排序）</div>
            <el-table :data="review.missed_buys.items" size="small" :row-key="buyRowKey" max-height="260"
                      @row-click="(row: ReviewMissedBuyItem) => openKline(row.code, row.day)">
              <el-table-column label="时间" width="92"><template #default="{ row }"><span class="hint">{{ row.day.slice(5) }} {{ clock(row.at) }}</span></template></el-table-column>
              <el-table-column label="转债" width="84"><template #default="{ row }"><el-link type="primary" :underline="false">{{ row.code }}</el-link></template></el-table-column>
              <el-table-column label="错失" width="72" align="right"><template #default="{ row }"><span class="up">+{{ pct(row.gain) }}</span></template></el-table-column>
              <el-table-column label="判定" min-width="230">
                <template #default="{ row }">
                  <el-tag :type="statusTag(row.status)" size="small" effect="plain">{{ STATUS_LABEL[row.status] ?? row.status }}</el-tag>
                  <span class="hint">{{ row.reason }}</span>
                  <div v-if="row.missed.length" class="hint">缺：{{ row.missed.join("；") }}</div>
                </template>
              </el-table-column>
            </el-table>
          </div>
        </div>
      </el-card>

      <el-card shadow="never" v-loading="loading">
        <template #header><b>应卖未卖</b><span class="hint">持有期最高收盘浮盈 ≥{{ pct(review.params.swing_pct, 1) }}，最终却少赚 ≥{{ pct(review.params.sell_gap_pct, 1) }}</span></template>
        <div class="tiles small">
          <div class="tile"><span class="t-label">回合数</span><b class="t-value">{{ review.missed_sells.count }}</b>
            <span class="t-sub">平均比最高点少赚 {{ pct(review.missed_sells.avg_gap) }} · 约 {{ review.missed_sells.gain_left.toFixed(0) }} 元</span></div>
          <div class="tile"><span class="t-label">最高点次根即跌出顶部区域</span><b class="t-value">{{ review.missed_sells.too_fast }}</b>
            <span class="t-sub">拐点确认类卖点来不及；卖点成立但离场更晚 {{ review.missed_sells.late_fill }}</span></div>
          <div class="tile"><span class="t-label">若最高点当根触发止盈</span><b class="t-value up">+{{ pct(review.missed_sells.avg_tp_ret) }}</b>
            <span class="t-sub">次根开盘成交的平均收益 · 估算可多赚约 {{ review.missed_sells.tp_gain.toFixed(0) }} 元</span></div>
        </div>
        <div class="split">
          <div>
            <div class="sub-title">顶部区域里是哪个条件挡住了卖出</div>
            <el-table :data="review.missed_sells.by_condition" size="small">
              <el-table-column label="卖出条件" min-width="150"><template #default="{ row }">{{ row.label }}</template></el-table-column>
              <el-table-column label="整个区域都不满足" width="120" align="right"><template #default="{ row }">{{ row.count }}</template></el-table-column>
              <el-table-column label="区域内最接近时的值" min-width="200"><template #default="{ row }"><span class="hint">{{ samplesText(row) }}</span></template></el-table-column>
            </el-table>
          </div>
          <el-table :data="review.missed_sells.items" size="small" :row-key="sellRowKey" max-height="300"
                    @row-click="(row: ClickRow) => openKline(row.code, row.day ?? '')">
            <el-table-column label="回合明细" min-width="460">
              <template #default="{ row }">
                <div class="loss-row">
                  <el-link type="primary" :underline="false">{{ row.code }}</el-link>
                  <span class="hint">{{ row.day?.slice(5) }} 最高点 {{ clock(row.peak_at) }}</span>
                  <span class="up">最高 +{{ pct(row.max_gain) }}</span>
                  <b :class="cls(row.ret)">实际 {{ pct(row.ret) }}</b>
                  <span class="hint" v-if="row.tp_ret != null">止盈可得 {{ pct(row.tp_ret) }}</span>
                </div>
                <div class="hint">{{ row.blocking_labels?.length ? `挡住卖出：${row.blocking_labels.join("；")}` : row.note }}</div>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </el-card>

      <el-card shadow="never">
        <div class="hint notes"><div v-for="note in review.notes" :key="note">· {{ note }}</div></div>
      </el-card>
    </template>

    <ReviewKlineDialog v-model="kline.visible" :code="kline.code" :day="kline.day" :title="kline.title"
                       :strategy-id="strategyId" :version="version" source="replay" />
  </div>
</template>

<style scoped>
.review-panel { display: flex; flex-direction: column; gap: 12px; }
.review-panel :deep(.el-card__header) { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 8px 14px; }
.review-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.spacer { flex: 1; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.tiles { display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; }
.tiles.small { grid-template-columns: repeat(3, 1fr); margin-bottom: 8px; }
@media (max-width: 1300px) { .tiles, .tiles.small { grid-template-columns: repeat(2, 1fr); } }
.tile { display: flex; flex-direction: column; gap: 2px; border: 1px solid var(--el-border-color-lighter); border-radius: 8px;
  padding: 8px 10px; min-width: 0; background: var(--el-fill-color-light); }
.t-label { font-size: 11px; color: var(--el-text-color-secondary); }
.t-value { font-size: 20px; color: var(--el-text-color-primary); font-variant-numeric: tabular-nums; }
.t-value.sm { font-size: 14px; line-height: 28px; }
.t-sub { font-size: 11px; color: var(--el-text-color-secondary); }
.split { display: grid; grid-template-columns: 2fr 3fr; gap: 14px; }
.split.three { grid-template-columns: 1fr 1.2fr 1.6fr; }
@media (max-width: 1400px) { .split, .split.three { grid-template-columns: 1fr; } }
.sub-title { font-size: 12px; color: var(--el-text-color-secondary); margin: 2px 0 6px; }
.loss-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px; }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
.notes { line-height: 1.7; }
.review-panel :deep(.el-table__row) { cursor: pointer; }
</style>
