<script setup lang="ts">
/** 成交流水：模拟实测(paper) / 历史回放(replay) 两套账本；成交明细、完整回合、信号·拦截·未成交。
    每一行都带原因与时间点：成交给信号时间与成交 bar，回合给分批建仓各阶段的价量。 */
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { usePolling } from "@/composables/usePolling";
import {
  fetchSetsEvents, fetchSetsFills, fetchSetsTrades,
  type EventRow, type FillRow, type Source, type StrategySetSummary, type TradeMetrics, type TradeRow,
} from "@/api/strategySets";

const props = withDefaults(defineProps<{
  sets: StrategySetSummary[]; active?: boolean; source?: Source; strategyId?: string; day?: string;
}>(), { active: true, source: "paper", strategyId: "", day: "" });

const router = useRouter();
function openReplay(row: { code: string; day?: string; strategy_id: string; version: number }) {
  if (!/^\d{6}$/.test(String(row.code || "")) || !/^\d{4}-\d{2}-\d{2}$/.test(String(row.day || ""))) return;
  void router.push({ path: "/detail", query: {
    code: row.code, source: "strategy-set-replay", day: row.day,
    strategy_id: row.strategy_id, version: String(row.version), ledger_source: source.value,
  } });
}
const source = ref<Source>(props.source);
const strategyFilter = ref(props.strategyId);
const dayFilter = ref(props.day);
const tab = ref<"fills" | "trades" | "events">("fills");
const limit = 200;

const fills = ref<FillRow[]>([]);
const trades = ref<TradeRow[]>([]);
const events = ref<EventRow[]>([]);
const summary = ref<TradeMetrics | null>(null);
const err = ref("");
const loading = ref(false);

watch(() => props.source, v => { source.value = v; });
watch(() => props.strategyId, v => { strategyFilter.value = v; });
watch(() => props.day, v => { dayFilter.value = v; });

const names = computed(() => Object.fromEntries(props.sets.map(s => [s.strategy_id, s.name])));
const setLabel = (id: string, version: number) => `${names.value[id] || id} v${version}`;
const params = () => ({
  source: source.value, strategy_id: strategyFilter.value || undefined,
  day: dayFilter.value || undefined, limit,
});
const stageName = (stage: string | null | undefined) =>
  ({ t1: "试探", t2: "加仓", t3: "满仓", sell: "卖出" } as Record<string, string>)[stage ?? ""] ?? (stage ?? "-");
const eventTypeName = (t: string) => ({
  signal: "信号", blocked: "拦截", no_fill: "未成交", pool: "选池", day: "日切",
}[t] ?? t);
const eventTypeTag = (t: string) => t === "blocked" ? "warning"
  : t === "signal" ? "success" : "info";

async function load() {
  loading.value = true;
  try {
    if (tab.value === "fills") {
      fills.value = (await fetchSetsFills(params())).fills;
    } else if (tab.value === "trades") {
      const r = await fetchSetsTrades(params());
      trades.value = r.trades; summary.value = r.summary;
    } else {
      events.value = (await fetchSetsEvents(params())).events;
    }
    err.value = "";
  } catch (e) {
    err.value = (e as Error).message || String(e);
  } finally {
    loading.value = false;
  }
}
const polling = usePolling(load, () => (props.active ? 10000 : 60000), () => props.active);
polling.start();
watch([source, strategyFilter, dayFilter, tab], load);

const hm = (iso: string | null | undefined) => iso ? iso.replace("T", " ").slice(5, 16) : "-";
const clock = (iso: string | null | undefined) => iso ? iso.slice(11, 16) : "-";
const money = (v: number | null | undefined, digits = 0) =>
  v == null ? "-" : `${v > 0 ? "+" : ""}${Number(v).toFixed(digits)}`;
const pct = (v: number | null | undefined, digits = 2) =>
  v == null ? "-" : `${v > 0 ? "+" : ""}${(Number(v) * 100).toFixed(digits)}%`;
const cls = (v: number | null | undefined) => v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "";
const detailText = (d: Record<string, unknown>) => JSON.stringify(d);
const tradeKey = (t: TradeRow) => t.trade_id;
const fillKey = (f: FillRow) => f.fill_id;
</script>

<template>
  <el-card shadow="never" class="ledger-card">
    <template #header>
      <div class="ledger-head">
        <b>成交流水</b>
        <el-radio-group v-model="source" size="small">
          <el-radio-button value="paper">模拟实测</el-radio-button>
          <el-radio-button value="replay">历史回放</el-radio-button>
        </el-radio-group>
        <el-select v-model="strategyFilter" size="small" clearable placeholder="全部策略集" style="width: 180px">
          <el-option v-for="s in sets" :key="s.strategy_id" :label="s.name" :value="s.strategy_id" />
        </el-select>
        <el-date-picker v-model="dayFilter" type="date" size="small" value-format="YYYY-MM-DD" clearable
                        placeholder="全部日期" style="width: 150px" />
        <span class="spacer" />
        <el-radio-group v-model="tab" size="small">
          <el-radio-button value="fills">成交明细</el-radio-button>
          <el-radio-button value="trades">完整回合</el-radio-button>
          <el-radio-button value="events">信号·拦截·未成交</el-radio-button>
        </el-radio-group>
      </div>
    </template>
    <el-alert v-if="err" type="warning" :closable="false" :title="err" show-icon />

    <template v-if="tab === 'fills'">
      <el-table :data="fills" v-loading="loading" size="small" :row-key="fillKey" style="width: 100%">
        <el-table-column label="成交时间" width="150">
          <template #default="{ row }">{{ hm(row.bar_end) }}</template>
        </el-table-column>
        <el-table-column label="信号时间" width="92">
          <template #default="{ row }"><span class="hint">{{ clock(row.signal_at) }}</span></template>
        </el-table-column>
        <el-table-column label="转债" min-width="120">
          <template #default="{ row }"><el-button link type="primary" @click="openReplay(row)">{{ row.code }}</el-button></template>
        </el-table-column>
        <el-table-column label="策略集@版本" min-width="170">
          <template #default="{ row }">{{ setLabel(row.strategy_id, row.version) }}</template>
        </el-table-column>
        <el-table-column label="方向" width="62">
          <template #default="{ row }"><b :class="row.side === 'BUY' ? 'up' : 'down'">{{ row.side === "BUY" ? "买入" : "卖出" }}</b></template>
        </el-table-column>
        <el-table-column label="阶段" width="62">
          <template #default="{ row }">{{ stageName(row.stage) }}</template>
        </el-table-column>
        <el-table-column label="数量" width="72" align="right">
          <template #default="{ row }">{{ row.quantity }}</template>
        </el-table-column>
        <el-table-column label="价格" width="76" align="right">
          <template #default="{ row }">{{ Number(row.price).toFixed(3) }}</template>
        </el-table-column>
        <el-table-column label="费用" width="62" align="right">
          <template #default="{ row }"><span class="hint">{{ Number(row.fee).toFixed(2) }}</span></template>
        </el-table-column>
        <el-table-column label="原因" min-width="360">
          <template #default="{ row }"><span class="reason" :title="detailText(row.detail)">{{ row.reason }}</span></template>
        </el-table-column>
      </el-table>
      <div v-if="!fills.length && !loading" class="empty">暂无成交：引擎只在交易时段的节点窗口内按规则分批委托，被拦截的信号见“信号·拦截·未成交”</div>
    </template>

    <template v-else-if="tab === 'trades'">
      <div v-if="summary" class="summary">
        <span>回合 <b>{{ summary.trades }}</b></span>
        <span>盈亏 <b :class="cls(summary.pnl)">{{ money(summary.pnl, 2) }}</b></span>
        <span>胜率 <b>{{ pct(summary.win_rate, 1) }}</b></span>
        <span>平均 <b :class="cls(summary.avg_ret)">{{ pct(summary.avg_ret) }}</b></span>
        <span>最好 <b class="up">{{ pct(summary.best_ret) }}</b> / 最差 <b class="down">{{ pct(summary.worst_ret) }}</b></span>
      </div>
      <el-table :data="trades" v-loading="loading" size="small" :row-key="tradeKey" style="width: 100%">
        <el-table-column label="买入 → 卖出" width="150">
          <template #default="{ row }">{{ clock(row.entry_at) }} → {{ clock(row.exit_at) }}</template>
        </el-table-column>
        <el-table-column label="日期" width="96">
          <template #default="{ row }"><span class="hint">{{ row.day }}</span></template>
        </el-table-column>
        <el-table-column label="转债" min-width="100">
          <template #default="{ row }"><el-button link type="primary" @click="openReplay(row)">{{ row.code }}</el-button></template>
        </el-table-column>
        <el-table-column label="策略集@版本" min-width="160">
          <template #default="{ row }">{{ setLabel(row.strategy_id, row.version) }}</template>
        </el-table-column>
        <el-table-column label="建仓批次" min-width="200">
          <template #default="{ row }">
            <el-tag v-for="s in row.stages" :key="s.stage" size="small" effect="plain" class="stage-tag">
              {{ stageName(s.stage) }} {{ clock(s.at) }} @{{ Number(s.price).toFixed(3) }}×{{ s.quantity }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="卖出价" width="74" align="right">
          <template #default="{ row }">{{ Number(row.exit_price).toFixed(3) }}</template>
        </el-table-column>
        <el-table-column label="盈亏" width="86" align="right">
          <template #default="{ row }"><b :class="cls(row.pnl)">{{ money(row.pnl, 2) }}</b></template>
        </el-table-column>
        <el-table-column label="收益率" width="76" align="right">
          <template #default="{ row }"><b :class="cls(row.ret)">{{ pct(row.ret) }}</b></template>
        </el-table-column>
        <el-table-column label="持有" width="66" align="right">
          <template #default="{ row }">{{ row.bars_held }}根</template>
        </el-table-column>
        <el-table-column label="最大浮盈" width="86" align="right">
          <template #default="{ row }"><span :class="cls(row.max_gain)">{{ pct(row.max_gain) }}</span></template>
        </el-table-column>
        <el-table-column label="卖出原因" min-width="300">
          <template #default="{ row }"><span class="reason">{{ row.exit_reason }}</span></template>
        </el-table-column>
      </el-table>
      <div v-if="!trades.length && !loading" class="empty">暂无完整回合：当日买入的仓位会在规则卖点、风控或 14:55 尾盘强平后形成回合</div>
    </template>

    <template v-else>
      <el-table :data="events" v-loading="loading" size="small" style="width: 100%">
        <el-table-column label="时间" width="150">
          <template #default="{ row }">{{ hm(row.occurred_at) }}</template>
        </el-table-column>
        <el-table-column label="转债" width="96">
          <template #default="{ row }">{{ row.code || "-" }}</template>
        </el-table-column>
        <el-table-column label="策略集@版本" min-width="160">
          <template #default="{ row }">{{ setLabel(row.strategy_id, row.version) }}</template>
        </el-table-column>
        <el-table-column label="类型" width="84">
          <template #default="{ row }"><el-tag :type="eventTypeTag(row.event_type)" size="small" effect="plain">{{ eventTypeName(row.event_type) }}</el-tag></template>
        </el-table-column>
        <el-table-column label="方向/阶段" width="90">
          <template #default="{ row }">{{ row.side === "BUY" ? "买入" : row.side === "SELL" ? "卖出" : "" }} {{ stageName(row.stage) }}</template>
        </el-table-column>
        <el-table-column label="原因" min-width="420">
          <template #default="{ row }"><span class="reason" :title="detailText(row.detail)">{{ row.reason }}</span></template>
        </el-table-column>
      </el-table>
      <div v-if="!events.length && !loading" class="empty">暂无事件</div>
    </template>
  </el-card>
</template>

<style scoped>
.ledger-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.ledger-head b { font-size: 14px; }
.spacer { flex: 1; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.reason { font-size: 12px; color: var(--el-text-color-regular); display: -webkit-box; -webkit-line-clamp: 2;
  -webkit-box-orient: vertical; overflow: hidden; }
.summary { display: flex; gap: 18px; flex-wrap: wrap; font-size: 13px; color: var(--el-text-color-secondary);
  margin-bottom: 8px; }
.summary b { color: var(--el-text-color-primary); margin-left: 4px; font-variant-numeric: tabular-nums; }
.stage-tag { margin: 2px 6px 2px 0; }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
.empty { padding: 14px 4px; font-size: 13px; color: var(--el-text-color-secondary); }
</style>
