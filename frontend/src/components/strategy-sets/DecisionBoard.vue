<script setup lang="ts">
/** 决策看板：监控池内每只券 × 每套启用模拟的策略集，在最新决策点的条件清单与判定。
    展开一行可以看到"为什么买 / 为什么没买"的逐条依据（与回测同一份规则输出）。 */
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import type { Board, BoardRow, ConditionGroup, StrategySetSummary } from "@/api/strategySets";

interface FlatRow extends BoardRow { rowKey: string; strategy_id: string; version: number; setName: string }

const props = defineProps<{ boards: Board[]; sets: StrategySetSummary[] }>();
const router = useRouter();
const strategyFilter = ref("");
const verdictFilter = ref("all");

const names = computed(() => Object.fromEntries(props.sets.map(s => [s.strategy_id, s.name])));
const enabledSets = computed(() => {
  const seen = new Set<string>();
  return props.boards.filter(b => !seen.has(b.strategy_id) && Boolean(seen.add(b.strategy_id)))
    .map(b => ({ strategy_id: b.strategy_id, name: names.value[b.strategy_id] || b.strategy_id, version: b.version }));
});
const latestSlot = computed(() => props.boards.map(b => b.slot).filter(Boolean).sort().pop() ?? "");

const rows = computed<FlatRow[]>(() => {
  const out: FlatRow[] = [];
  for (const board of props.boards) {
    if (strategyFilter.value && board.strategy_id !== strategyFilter.value) continue;
    for (const row of board.rows || []) {
      out.push({ ...row, rowKey: `${board.strategy_id}:${row.code}`, strategy_id: board.strategy_id,
                 version: board.version, setName: names.value[board.strategy_id] || board.strategy_id });
    }
  }
  return out.filter(r => verdictFilter.value === "all" ? true
    : verdictFilter.value === "action" ? r.tag !== "info"
    : verdictFilter.value === "holding" ? r.position != null || r.pending != null : true);
});
const counts = computed(() => ({
  buy: rows.value.filter(r => r.tag === "buy").length,
  sell: rows.value.filter(r => r.tag === "sell").length,
  warning: rows.value.filter(r => r.tag === "warning").length,
}));
const rank: Record<string, number> = { buy: 0, sell: 1, warning: 2, info: 3 };
const sortedRows = computed(() => [...rows.value].sort((a, b) =>
  (rank[a.tag] ?? 9) - (rank[b.tag] ?? 9) || a.strategy_id.localeCompare(b.strategy_id)));

const tagType = (tag: string) => tag === "buy" ? "danger" : tag === "sell" ? "success" : tag === "warning" ? "warning" : "info";
const phaseText = (phase: string) => ({ PRE: "节点前", AT: "节点", POST: "节点后" }[phase] ?? phase);
const num = (v: number | null | undefined, digits = 1) => v == null ? "-" : Number(v).toFixed(digits);
const pct = (v: number | null | undefined) => v == null ? "-" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(2)}%`;
const stageName = (stage: string | null | undefined) =>
  ({ t1: "试探", t2: "加仓", t3: "满仓", sell: "卖出" } as Record<string, string>)[stage ?? ""] ?? (stage ?? "-");

function summary(checklist: ConditionGroup[]): string {
  const items = checklist.flatMap(g => g.items);
  const ok = items.filter(i => i.ok).length;
  const missed = items.filter(i => !i.ok).slice(0, 2).map(i => i.label);
  return `已满足 ${ok}/${items.length} 项` + (missed.length ? ` · 未满足：${missed.join("、")}` : "");
}
function kdjNote(j: number | null): string {
  if (j == null) return "";
  if (j <= 25) return "近底";
  if (j >= 80) return "近顶";
  return "";
}
function openKline(code: string) {
  window.open(router.resolve({ name: "detail", query: { code, period: "5" } }).href, "_blank", "noopener,noreferrer");
}
</script>

<template>
  <el-card shadow="never" class="board-card">
    <template #header>
      <div class="board-head">
        <b>决策看板</b>
        <span class="hint">决策时点 {{ latestSlot ? latestSlot.replace("T", " ").slice(5, 19) : "尚无决策点" }} ·
          每个节点边界后约20秒更新</span>
        <span class="spacer" />
        <el-select v-model="strategyFilter" size="small" clearable placeholder="全部策略集" style="width: 190px">
          <el-option v-for="s in enabledSets" :key="s.strategy_id" :label="`${s.name} v${s.version}`" :value="s.strategy_id" />
        </el-select>
        <el-radio-group v-model="verdictFilter" size="small">
          <el-radio-button value="all">全部 {{ rows.length }}</el-radio-button>
          <el-radio-button value="action">有动作 {{ counts.buy + counts.sell + counts.warning }}</el-radio-button>
          <el-radio-button value="holding">持仓/委托</el-radio-button>
        </el-radio-group>
      </div>
    </template>

    <el-table :data="sortedRows" size="small" row-key="rowKey" style="width: 100%">
      <el-table-column type="expand" width="34">
        <template #default="{ row }">
          <div class="checklist">
            <div v-for="group in row.checklist" :key="group.group" class="ck-group">
              <div class="ck-title">{{ group.group }}</div>
              <div v-for="item in group.items" :key="item.key" class="ck-item" :class="{ ok: item.ok }">
                <span class="ck-mark">{{ item.ok ? "✓" : "✗" }}</span>
                <span class="ck-label">{{ item.label }}</span>
                <span class="ck-value">{{ item.value }}</span>
              </div>
            </div>
          </div>
        </template>
      </el-table-column>
      <el-table-column label="策略集" min-width="118">
        <template #default="{ row }">{{ row.setName }} <span class="hint">v{{ row.version }}</span></template>
      </el-table-column>
      <el-table-column label="转债" min-width="128">
        <template #default="{ row }">
          <el-link type="primary" :underline="false" @click="openKline(row.code)">{{ row.code }}</el-link>
          <span class="bond-name" :title="row.name">{{ row.name }}</span>
        </template>
      </el-table-column>
      <el-table-column label="判定" min-width="128">
        <template #default="{ row }"><el-tag :type="tagType(row.tag)" size="small" effect="dark">{{ row.verdict }}</el-tag></template>
      </el-table-column>
      <el-table-column label="现价" width="72" align="right">
        <template #default="{ row }">{{ num(row.close, 3) }}</template>
      </el-table-column>
      <el-table-column label="持仓 / 在途" min-width="132">
        <template #default="{ row }">
          <template v-if="row.pending">
            <span class="hint">{{ row.pending.side === "BUY" ? "买入" : "卖出" }}委托</span>
            <b>{{ stageName(row.pending.stage) }}</b> <span class="hint">剩 {{ row.pending.remaining }} 张</span>
          </template>
          <template v-else-if="row.position">
            <b>{{ row.position.quantity }}</b><span class="hint"> 张</span>
            <span :class="(row.position.unrealized_pct ?? 0) >= 0 ? 'up' : 'down'">{{ pct(row.position.unrealized_pct) }}</span>
          </template>
          <span v-else class="hint">空仓</span>
        </template>
      </el-table-column>
      <el-table-column label="节点相位" width="92">
        <template #default="{ row }">{{ phaseText(row.phase) }} <span class="hint">{{ row.node }}</span></template>
      </el-table-column>
      <el-table-column label="15分钟KDJ" min-width="150">
        <template #default="{ row }">
          <span class="mono">K {{ num(row.kdj.k) }} · D {{ num(row.kdj.d) }} · J {{ num(row.kdj.j) }}</span>
          <el-tag v-if="kdjNote(row.kdj.j)" size="small" effect="plain"
                  :type="row.kdj.j != null && row.kdj.j <= 25 ? 'danger' : 'success'">{{ kdjNote(row.kdj.j) }}</el-tag>
          <span v-if="row.kdj.forming" class="hint">形成中</span>
        </template>
      </el-table-column>
      <el-table-column label="量比" width="66" align="right">
        <template #default="{ row }">{{ num(row.volume_ratio) }}</template>
      </el-table-column>
      <el-table-column label="条件清单" min-width="280">
        <template #default="{ row }"><span class="hint" :title="summary(row.checklist)">{{ summary(row.checklist) }}</span></template>
      </el-table-column>
    </el-table>
    <div v-if="!rows.length" class="empty">尚无决策行：引擎在交易时段的每个5分钟边界后约20秒产出判定；非交易时段或刚启动时为空</div>
  </el-card>
</template>

<style scoped>
.board-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.board-head b { font-size: 14px; }
.spacer { flex: 1; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.bond-name { margin-left: 6px; font-size: 12px; color: var(--el-text-color-regular); }
.mono { font-variant-numeric: tabular-nums; margin-right: 6px; }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
.empty { padding: 16px 4px; font-size: 13px; color: var(--el-text-color-secondary); }
.checklist { display: flex; flex-wrap: wrap; gap: 10px 22px; padding: 6px 10px 10px 44px; }
.ck-group { min-width: 250px; }
.ck-title { font-size: 12px; color: var(--el-text-color-secondary); margin-bottom: 2px; }
.ck-item { display: flex; align-items: baseline; gap: 6px; font-size: 12px; line-height: 1.7; color: var(--el-text-color-regular); }
.ck-mark { width: 12px; color: var(--el-text-color-placeholder); }
.ck-item.ok .ck-mark { color: var(--el-color-success); font-weight: 700; }
.ck-label { white-space: nowrap; }
.ck-value { color: var(--el-text-color-secondary); }
</style>
