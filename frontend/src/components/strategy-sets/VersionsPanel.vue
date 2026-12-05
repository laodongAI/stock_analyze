<script setup lang="ts">
/** 版本迭代：v1→vN 时间线（每轮的归因摘要、候选、护栏逐项结果、实测晋升/淘汰）+ 版本表 + 立即迭代。
    版本只追加不修改；新版本先进入模拟并行验证，达标才自动升为主力；人工可随时指定任意版本为主力。 */
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { usePolling } from "@/composables/usePolling";
import {
  activateSetsVersion, fetchSetsCompare, fetchSetsIterations, fetchSetsVersions, runSetsIteration, runSetsReview,
  setSetsPaperEnabled,
  type ChangeRow, type CompareRow, type EvolutionStatus, type GuardRow, type IterationRecord,
  type StrategySetSummary, type VersionRecord,
} from "@/api/strategySets";

type RunConfig = { strategy_id: string; version: number; paper_enabled: boolean; is_active: boolean };
type VersionRow = VersionRecord & { paper?: CompareRow["paper"]; config?: RunConfig };

const props = defineProps<{ sets: StrategySetSummary[]; active: boolean }>();
const emit = defineEmits<{ (e: "changed"): void }>();

const iterations = ref<IterationRecord[]>([]);
const status = ref<EvolutionStatus | null>(null);
const versions = ref<VersionRow[]>([]);
const configs = ref<RunConfig[]>([]);
const filter = ref("");
const error = ref("");
const busy = ref(false);
const wasRunning = ref(false);

const DECISION: Record<string, { label: string; type: "success" | "warning" | "danger" | "info" }> = {
  new_version: { label: "生成新版本", type: "success" },
  promoted_by_paper: { label: "实测晋升为主力", type: "success" },
  paper_failed: { label: "实测未通过·已停用", type: "danger" },
  insufficient_samples: { label: "样本不足", type: "warning" },
  no_candidate_passed: { label: "候选未通过护栏", type: "info" },
  no_candidates: { label: "无可调方向", type: "info" },
  duplicate_version: { label: "参数组合已存在", type: "info" },
  pending_full: { label: "实测名额已满", type: "warning" },
  review_only: { label: "仅复盘", type: "info" },
  error: { label: "迭代异常", type: "danger" },
};
const TARGET: Record<string, string> = { loss: "针对亏损", missed_buy: "针对应买未买", missed_sell: "针对应卖未卖", explore: "探索性" };
const ORIGIN: Record<string, string> = { preset: "内置预设", evolution: "自动迭代", manual: "人工" };
const PHASE: Record<string, string> = { queued: "排队中", loading: "加载本地数据", iterating: "逐套复盘与调参",
                                        promotion: "实测晋升检查", done: "已完成", failed: "失败" };

const names = computed(() => Object.fromEntries(props.sets.map(s => [s.strategy_id, s.name])));
const nameOf = (id: string) => names.value[id] ?? id;
const running = computed(() => Boolean(status.value?.running));
const shownIterations = computed(() => iterations.value.filter(it => !filter.value || it.strategy_id === filter.value));
const versionRows = computed(() => versions.value
  .filter(v => !filter.value || v.strategy_id === filter.value)
  .map(v => ({ ...v, config: configs.value.find(c => c.strategy_id === v.strategy_id && c.version === v.version) })));

async function loadVersions() {
  const [got, compared] = await Promise.all([fetchSetsVersions(), fetchSetsCompare()]);
  configs.value = got.run_configs;
  versions.value = got.versions.map(v => ({
    ...v, paper: compared.rows.find(r => r.strategy_id === v.strategy_id && r.version === v.version)?.paper,
  }));
}
async function tick() {
  try {
    const result = await fetchSetsIterations(filter.value);
    iterations.value = result.iterations;
    status.value = result.status;
    if (wasRunning.value && !result.status.running) {
      if (result.status.phase === "failed") ElMessage.error(`迭代任务失败：${result.status.error ?? "未知错误"}`);
      else {
        const created = result.status.results.filter(r => r.decision === "new_version").length;
        const promoted = result.status.promotions?.length ?? 0;
        ElMessage.success(`迭代完成：${result.status.results.length} 套，生成 ${created} 个新版本${promoted ? `，实测晋升/淘汰 ${promoted} 个` : ""}`);
      }
      await loadVersions();
      emit("changed");
    }
    wasRunning.value = result.status.running;
    error.value = "";
  } catch (e) {
    error.value = (e as Error).message || String(e);
  }
}
const polling = usePolling(tick, () => (running.value ? 1500 : 20000), () => props.active);
polling.start();
watch(running, () => polling.reschedule());
watch(() => props.active, async (active) => {
  if (!active) return;
  await tick();
  try {
    await loadVersions();
  } catch (e) {
    error.value = (e as Error).message || String(e);
  }
}, { immediate: true });
watch(filter, () => { wasRunning.value = false; tick(); });

async function start(iterate: boolean) {
  busy.value = true;
  try {
    const body = { strategy_ids: filter.value ? [filter.value] : [] };
    status.value = iterate ? await runSetsIteration(body) : await runSetsReview(body);
    wasRunning.value = true;
    polling.reschedule();
    ElMessage.info(iterate ? "迭代已在后台启动（约 1~3 分钟）：复盘 → 候选 → 护栏回放 → 通过才生成新版本"
                           : "复盘任务已在后台启动（约 1 分钟）：只重算报告，不调参");
  } catch (e) {
    ElMessage.error((e as Error).message || "任务启动失败");
  } finally {
    busy.value = false;
  }
}
async function activate(sid: string, version: number) {
  try {
    await activateSetsVersion(sid, version);
    ElMessage.success(`${nameOf(sid)} 已指定 v${version} 为主力`);
    await Promise.all([loadVersions(), tick()]);
    emit("changed");
  } catch (e) {
    ElMessage.error((e as Error).message || "主力切换失败");
  }
}
async function togglePaper(sid: string, version: number, enabled: boolean) {
  try {
    await setSetsPaperEnabled(sid, version, enabled);
    await loadVersions();
    emit("changed");
  } catch (e) {
    ElMessage.error((e as Error).message || "模拟开关切换失败");
  }
}

const money = (v: number | null | undefined) => v == null ? "-" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(0)}`;
const pct = (v: number | null | undefined) => v == null ? "-" : `${(Number(v) * 100).toFixed(2)}%`;
const cls = (v: number | null | undefined) => v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "";
const changeText = (changes: ChangeRow[]) => changes.map(c => `${c.label} ${c.from_text}→${c.to_text}`).join("；");
const summaryText = (row: VersionRow) => row.change_summary.length ? changeText(row.change_summary) : "—";
const statsText = (s: { trades: number; pnl: number; max_drawdown: number } | undefined) =>
  s ? `${s.trades}笔 ${money(s.pnl)}` : "未评估";
const checkTitle = (check: GuardRow) => `${check.ok ? "通过" : "未通过"} · ${check.label}：${check.detail}`;
function topCauses(it: IterationRecord): string {
  const causes = (it.attribution.top_loss_causes as Array<{ label: string; primary: number }> | undefined) ?? [];
  return causes.slice(0, 3).map(c => `${c.label} ${c.primary}笔`).join("、");
}
</script>

<template>
  <div class="versions-panel">
    <el-card shadow="never">
      <div class="vp-head">
        <b>版本迭代</b>
        <span class="hint">交易日 15:20 自动跑一轮；也可立即手动触发。新版本只进模拟并行验证，达标才自动升为主力</span>
        <span class="spacer" />
        <el-select v-model="filter" size="small" clearable placeholder="全部策略集" style="width: 190px">
          <el-option v-for="s in sets" :key="s.strategy_id" :label="s.name" :value="s.strategy_id" />
        </el-select>
        <el-button size="small" :loading="busy || running" @click="start(false)">只重算复盘</el-button>
        <el-button type="primary" size="small" :loading="busy || running" @click="start(true)">立即迭代</el-button>
      </div>
      <div v-if="status" class="status-line">
        <el-tag :type="running ? 'warning' : status.phase === 'done' ? 'success' : status.phase === 'failed' ? 'danger' : 'info'"
                size="small" effect="dark">{{ PHASE[status.phase] || status.phase }}</el-tag>
        <template v-if="running">
          <el-progress :percentage="status.total ? Math.round(status.done / status.total * 100) : 0" :stroke-width="8" style="width: 260px" />
          <span class="hint">{{ status.done }}/{{ status.total }} {{ status.label }}</span>
        </template>
        <span class="hint">自动线程 {{ status.thread_alive ? "运行中" : "未启动" }} · 每日 {{ status.run_at }} ·
          护栏：训练期≥{{ status.guards.min_train_trades }}笔 / 检验期≥{{ status.guards.min_test_trades }}笔、检验期收益 > 父版本、
          成本×{{ status.guards.cost_scale }}仍为正、检验期回撤不比父版本差超过 {{ Math.round(Number(status.guards.max_drawdown_slack) * 100) }}% ·
          实测晋升：≥{{ status.promotion.min_days }} 个交易日且 ≥{{ status.promotion.min_trades }} 笔，{{ status.promotion.expire_days }} 个交易日未通过则停用</span>
      </div>
      <el-alert v-if="error" type="warning" :closable="false" :title="error" show-icon />
    </el-card>

    <el-card shadow="never">
      <template #header><b>版本列表</b><span class="hint">版本内容不可变；“主力”= 当前默认版本，“模拟”= 参与实时模拟（可多版本并行）</span></template>
      <el-table :data="versionRows" size="small" style="width: 100%">
        <el-table-column label="策略集" min-width="150"><template #default="{ row }">{{ row.name }}</template></el-table-column>
        <el-table-column label="版本" width="150">
          <template #default="{ row }">
            <b>v{{ row.version }}</b>
            <el-tag v-if="row.config?.is_active" type="danger" size="small" effect="dark" class="tag">主力</el-tag>
            <el-tag :type="row.origin === 'evolution' ? 'warning' : 'info'" size="small" effect="plain" class="tag">{{ ORIGIN[row.origin] ?? row.origin }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="父版本" width="76"><template #default="{ row }">{{ row.parent_version ? `v${row.parent_version}` : "—" }}</template></el-table-column>
        <el-table-column label="参数变更" min-width="260"><template #default="{ row }"><span class="hint">{{ summaryText(row) }}</span></template></el-table-column>
        <el-table-column label="依据 / 原因" min-width="300"><template #default="{ row }"><span class="hint">{{ row.reason }}</span></template></el-table-column>
        <el-table-column label="创建时间" width="150"><template #default="{ row }"><span class="hint">{{ row.created_at.replace("T", " ") }}</span></template></el-table-column>
        <el-table-column label="模拟实测" width="150" align="right">
          <template #default="{ row }">
            <span v-if="row.paper?.days" :class="cls(row.paper.pnl)">{{ row.paper.days }}日 {{ row.paper.trades}}笔 {{ money(row.paper.pnl) }}</span>
            <span v-else class="hint">暂无</span>
          </template>
        </el-table-column>
        <el-table-column label="模拟" width="76" align="center">
          <template #default="{ row }">
            <el-switch :model-value="row.config?.paper_enabled ?? false" size="small" :disabled="row.config?.is_active"
                       @change="(v: string | number | boolean) => togglePaper(row.strategy_id, row.version, Boolean(v))" />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="96">
          <template #default="{ row }">
            <el-button v-if="!row.config?.is_active" link type="primary" size="small" @click="activate(row.strategy_id, row.version)">设为主力</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card shadow="never">
      <template #header><b>迭代时间线</b><span class="hint">每轮：复盘摘要 → 候选（每个只动 1~2 个参数、只走一档）→ 护栏逐项结果 → 结论</span></template>
      <el-empty v-if="!shownIterations.length" :image-size="70" description="还没有迭代记录：点“立即迭代”跑第一轮（约 1~3 分钟）" />
      <el-timeline v-else>
        <el-timeline-item v-for="it in shownIterations" :key="it.iteration_id" :timestamp="it.day" placement="top"
                          :type="DECISION[it.decision]?.type ?? 'info'">
          <div class="it-head">
            <b>{{ nameOf(it.strategy_id) }}</b>
            <span class="hint">v{{ it.from_version }} → {{ it.to_version ? `v${it.to_version}` : "未生成" }}</span>
            <el-tag :type="DECISION[it.decision]?.type ?? 'info'" size="small" effect="dark">{{ DECISION[it.decision]?.label ?? it.decision }}</el-tag>
            <span v-if="topCauses(it)" class="hint">主要亏损原因：{{ topCauses(it) }}</span>
          </div>
          <div class="it-note">{{ it.note }}</div>
          <div v-for="note in (it.attribution.proposal_notes as string[] | undefined) ?? []" :key="note" class="hint">· {{ note }}</div>
          <el-table v-if="it.candidates.length" :data="it.candidates" size="small" style="width: 100%; margin-top: 6px">
            <el-table-column label="调整" min-width="230">
              <template #default="{ row }"><b>{{ changeText(row.changes) }}</b>
                <div class="hint">{{ TARGET[row.target] ?? row.target }}</div></template>
            </el-table-column>
            <el-table-column label="归因依据" min-width="300"><template #default="{ row }"><span class="hint">{{ row.evidence }}</span></template></el-table-column>
            <el-table-column label="训练期" width="110" align="right">
              <template #default="{ row }"><span :class="cls(row.train?.pnl)">{{ statsText(row.train) }}</span></template>
            </el-table-column>
            <el-table-column label="检验期" width="110" align="right">
              <template #default="{ row }"><span :class="cls(row.test?.pnl)">{{ statsText(row.test) }}</span></template>
            </el-table-column>
            <el-table-column label="检验期回撤" width="96" align="right">
              <template #default="{ row }">{{ row.test ? pct(row.test.max_drawdown) : "-" }}</template>
            </el-table-column>
            <el-table-column label="成本翻倍后" width="110" align="right">
              <template #default="{ row }"><span :class="cls(row.stress_test?.pnl)">{{ row.stress_test ? money(row.stress_test.pnl) : "-" }}</span></template>
            </el-table-column>
            <el-table-column label="护栏（逐项）" min-width="260">
              <template #default="{ row }">
                <el-tooltip v-for="check in row.checks" :key="check.key" :content="checkTitle(check)" placement="top">
                  <el-tag :type="check.ok ? 'success' : 'danger'" size="small" effect="plain" class="tag">{{ check.ok ? "✓" : "✗" }}{{ check.label }}</el-tag>
                </el-tooltip>
                <span v-if="!row.checks.length" class="hint">未评估（{{ it.decision === "insufficient_samples" ? "父版本样本不足" : "未做回放" }}）</span>
              </template>
            </el-table-column>
            <el-table-column label="结论" width="84">
              <template #default="{ row }">
                <el-tag v-if="row.checks.length" :type="row.passed ? 'success' : 'info'" size="small" effect="dark">{{ row.passed ? "通过" : "未通过" }}</el-tag>
                <span v-else class="hint">—</span>
              </template>
            </el-table-column>
          </el-table>
        </el-timeline-item>
      </el-timeline>
    </el-card>
  </div>
</template>

<style scoped>
.versions-panel { display: flex; flex-direction: column; gap: 12px; }
.versions-panel :deep(.el-card__header) { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; padding: 8px 14px; }
.vp-head, .status-line, .it-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.status-line { margin-top: 6px; }
.spacer { flex: 1; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.tag { margin-left: 6px; }
.it-note { font-size: 13px; margin-top: 2px; }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
</style>
