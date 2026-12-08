<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { fetchStrategyCatalog, fetchStrategyVersions, fetchStrategyLifecycleEvents, fetchStrategyEvidence, fetchStrategyLifecycleAudit, fetchStrategyPaperRuns, createStrategyPaperRun, fetchMacdSellPolicyVersions, createMacdSellPolicyVersion, type MacdSellPolicy, type MacdSellPolicyVersion, type StrategyPaperRun, type StrategyCatalogItem, type StrategyCategory, type StrategyVersionRecord, type StrategyLifecycleEvent, type StrategyEvidenceRecord, type StrategyLifecycleAudit } from "@/api/strategyCatalog";
import StrategyCatalogFilters from "@/components/strategy-catalog/StrategyCatalogFilters.vue";
import StrategyCatalogDetail from "@/components/strategy-catalog/StrategyCatalogDetail.vue";

const category = ref<StrategyCategory>("all");
const keyword = ref("");
const items = ref<StrategyCatalogItem[]>([]);
const selectedId = ref("");
const loading = ref(false);
const loadError = ref("");
const contractVersion = ref<number | null>(null);
const writable = ref(false);
const note = ref("");
const categoryCounts = ref<Record<string, number>>({});
const versionHistory = ref<StrategyVersionRecord[]>([]);
const lifecycleEvents = ref<StrategyLifecycleEvent[]>([]);
const historyLoading = ref(false);
const historyError = ref("");
const evidenceRecords = ref<StrategyEvidenceRecord[]>([]);
const lifecycleAudit = ref<StrategyLifecycleAudit | null>(null);
const paperRuns = ref<StrategyPaperRun[]>([]);
const runInitialCash = ref(100000);
const creatingRun = ref(false);
const sellPolicyVersions = ref<MacdSellPolicyVersion[]>([]);
const sellPolicyLoading = ref(false);
const sellPolicySaving = ref(false);
const sellPolicyId = ref("");
const sellPolicyName = ref("MACD多周期分批退出");
const sellFirstExit = ref<"half" | "all">("half");
const sellFirstExitRatio = ref(0.5);
const sellStopLossPct = ref(2);
const sellKdjConfirm = ref(false);
const sellProfitProtection = ref<MacdSellPolicy["profit_protection"]>("break_even_after_first_exit");
const sellTrailingDrawdownPct = ref(1);
const sellTrendConfirm = ref<MacdSellPolicy["remaining_exit_confirmation"]>("higher_tf_dead_cross");
let requestSequence = 0;
let historySequence = 0;

const filteredItems = computed(() => {
  const query = keyword.value.trim().toLocaleLowerCase();
  return items.value.filter(item => {
    const categoryMatches = category.value === "all" || item.category === category.value;
    const queryMatches = !query || [item.name, item.strategy_id, item.description, item.strategy_type, item.source]
      .some(value => String(value ?? "").toLocaleLowerCase().includes(query));
    return categoryMatches && queryMatches;
  });
});
const selected = computed(() => filteredItems.value.find(item => item.strategy_id === selectedId.value)
  ?? filteredItems.value[0] ?? null);

async function load() {
  const sequence = ++requestSequence;
  loading.value = true;
  loadError.value = "";
  try {
    const result = await fetchStrategyCatalog("all");
    if (sequence !== requestSequence) return;
    items.value = result.items;
    contractVersion.value = result.contract_version;
    writable.value = result.writable;
    note.value = result.note || "";
    categoryCounts.value = result.categories || {};
    if (!items.value.some(item => item.strategy_id === selectedId.value)) {
      selectedId.value = items.value[0]?.strategy_id || "";
    }
  } catch (error) {
    if (sequence !== requestSequence) return;
    loadError.value = error instanceof Error ? error.message : String(error);
    items.value = [];
    selectedId.value = "";
  } finally {
    if (sequence === requestSequence) loading.value = false;
  }
}
watch([category, keyword], () => {
  if (!filteredItems.value.some(item => item.strategy_id === selectedId.value)) {
    selectedId.value = filteredItems.value[0]?.strategy_id || "";
  }
});
watch(selected, async (item) => {
  const sequence = ++historySequence;
  versionHistory.value = [];
  lifecycleEvents.value = [];
  evidenceRecords.value = [];
  lifecycleAudit.value = null;
  paperRuns.value = [];
  historyError.value = "";
  if (!item || item.category !== "domain") return;
  historyLoading.value = true;
  try {
    const versions = await fetchStrategyVersions(item.strategy_id);
    if (sequence !== historySequence) return;
    versionHistory.value = versions;
    const selectedVersion = versions.find(version => version.version === item.version) ?? versions[0];
    if (selectedVersion) {
      const [events, evidence, audit] = await Promise.all([
        fetchStrategyLifecycleEvents(item.strategy_id, selectedVersion.version),
        fetchStrategyEvidence(item.strategy_id, selectedVersion.version),
        fetchStrategyLifecycleAudit(item.strategy_id, selectedVersion.version),
      ]);
      if (sequence !== historySequence) return;
      lifecycleEvents.value = events;
      evidenceRecords.value = evidence;
      lifecycleAudit.value = audit;
      if (item.strategy_type === "combination") {
        paperRuns.value = await fetchStrategyPaperRuns(item.strategy_id);
      }
    }
  } catch (error) {
    if (sequence !== historySequence) return;
    historyError.value = error instanceof Error ? error.message : String(error);
  } finally {
    if (sequence === historySequence) historyLoading.value = false;
  }
}, { immediate: true });
onMounted(() => { void load(); void loadSellPolicyVersions(); });


async function loadSellPolicyVersions() {
  sellPolicyLoading.value = true;
  try {
    sellPolicyVersions.value = await fetchMacdSellPolicyVersions();
    if (!sellPolicyVersions.value.some(item => item.strategy_id === sellPolicyId.value)) {
      sellPolicyId.value = sellPolicyVersions.value[0]?.strategy_id || "";
    }
  }
  catch (error) { ElMessage.error(error instanceof Error ? error.message : "卖出策略版本读取失败"); }
  finally { sellPolicyLoading.value = false; }
}
async function createSellPolicyVersion() {
  sellPolicySaving.value = true;
  try {
    const policy: MacdSellPolicy = {
      policy_type: "macd_staged_trend", execution_timeframe: "5m", trend_timeframe: "30m",
      macd_fast: 12, macd_slow: 26, macd_signal: 9,
      first_exit_on_dead_cross: sellFirstExit.value,
      first_exit_ratio: sellFirstExit.value === "all" ? 1 : sellFirstExitRatio.value,
      remaining_exit_confirmation: sellTrendConfirm.value, kdj_overbought_j: 80,
      use_kdj_confirmation: sellKdjConfirm.value, stop_loss_pct: sellStopLossPct.value,
      profit_protection: sellProfitProtection.value,
      trailing_drawdown_pct: sellTrailingDrawdownPct.value,
    };
    await createMacdSellPolicyVersion({
      strategy_id: sellPolicyId.value.trim(), name: sellPolicyName.value.trim(),
      description: "5分钟MACD死叉分批退出，30分钟趋势确认剩余仓位",
      macd_exit_policy: policy, actor: "operator", reason: "创建可版本化的MACD卖出规则",
    });
    ElMessage.success("卖出策略草稿版本已保存；尚未启用模拟执行");
    await loadSellPolicyVersions();
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : "卖出策略版本保存失败"); }
  finally { sellPolicySaving.value = false; }
}

async function createPaperRun() {
  if (!selected.value || selected.value.strategy_type !== "combination") return;
  creatingRun.value = true;
  try {
    const created = await createStrategyPaperRun(selected.value.strategy_id, selected.value.version, runInitialCash.value);
    paperRuns.value = [created, ...paperRuns.value];
    ElMessage.success("已创建独立模拟账户实例；当前仅完成配置，尚未启动自动交易");
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : String(error));
  } finally {
    creatingRun.value = false;
  }
}
function capabilityText(item: StrategyCatalogItem): string {
  const caps = item.capabilities || {};
  const names = [];
  if (caps.backtest) names.push("回测");
  if (caps.event_study) names.push("事件研究");
  if (caps.paper) names.push("模拟");
  return names.length ? names.join(" / ") : "仅定义/研究";
}
function selectItem(item: StrategyCatalogItem) { selectedId.value = item.strategy_id; }
function notifyReadOnly() { ElMessage.info("当前策略目录为只读视图，编辑和审批能力尚未开放"); }
</script>

<template>
  <div class="strategy-center">
    <div class="page-head">
      <div>
        <h2>策略中心</h2>
        <p>统一浏览选股、交易与融合策略资产；策略定义、历史研究和实时运行分别管理。</p>
      </div>
      <div class="head-state">
        <el-tag type="info" effect="plain">只读目录</el-tag>
        <el-tag v-if="contractVersion !== null" effect="plain">契约 v{{ contractVersion }}</el-tag>
      </div>
    </div>

    <el-alert v-if="note" :title="note" type="info" :closable="false" show-icon />
    <div class="summary-strip">
      <div><span>当前分类结果</span><strong>{{ filteredItems.length }}</strong></div>
      <div><span>研究策略</span><strong>{{ categoryCounts.research ?? 0 }}</strong></div>
      <div><span>融合策略</span><strong>{{ categoryCounts.fusion ?? 0 }}</strong></div>
      <div><span>领域策略</span><strong>{{ categoryCounts.domain ?? 0 }}</strong></div>
      <div><span>可写入</span><strong>{{ writable ? "是" : "否" }}</strong></div>
    </div>

    <StrategyCatalogFilters v-model:category="category" v-model:keyword="keyword"
      :counts="categoryCounts" :total="items.length" @refresh="load" />

    <el-alert v-if="loadError" class="load-error" type="error" :closable="false"
      :title="'策略目录加载失败：' + loadError">
      <template #default><el-button size="small" @click="load">重试</el-button></template>
    </el-alert>

    <el-card v-if="selected?.category === 'domain' && selected.strategy_type === 'combination'" shadow="never">
      <div class="run-toolbar">
        <div>
          <strong>组合模拟账户</strong>
          <p>运行实例固定绑定当前组合版本，每个实例拥有独立账户。创建仅完成账户与实例配置，不会启动自动交易。</p>
        </div>
        <el-input-number v-model="runInitialCash" :min="1000" :max="100000000" :step="10000" :step-strictly="true" />
        <el-button type="primary" :loading="creatingRun"
          :disabled="!['paper_validating','approved'].includes(selected.lifecycle_status || '')"
          @click="createPaperRun">创建独立模拟实例</el-button>
      </div>
      <el-table :data="paperRuns" size="small" empty-text="当前组合尚无模拟账户实例">
        <el-table-column prop="run_id" label="运行实例 ID" min-width="160" />
        <el-table-column prop="account_id" label="独立账户 ID" min-width="150" />
        <el-table-column prop="combination_version" label="组合版本" width="85" />
        <el-table-column prop="initial_cash" label="初始资金" width="110" />
        <el-table-column prop="state" label="实例状态" width="95" />
        <el-table-column label="执行连接" width="100"><template #default="{ row }">{{ row.execution_connected ? "已连接" : "未连接" }}</template></el-table-column>
      </el-table>
    </el-card>

    <el-card shadow="never" class="sell-policy-card">
      <template #header><div class="list-head"><strong>MACD多周期卖出策略版本</strong><el-tag type="warning" effect="plain">仅保存草稿，不启动交易</el-tag></div></template>
      <el-alert type="info" :closable="false" show-icon
        title="必须基于已有卖出策略资产创建子版本，保留原始策略规则和来源快照。新版本初始为draft，仍需回测、模拟验证和审批。" />
      <div class="sell-policy-form">
        <el-select v-model="sellPolicyId" placeholder="选择已有的卖出策略资产" filterable>
          <el-option v-for="item in sellPolicyVersions" :key="item.strategy_id" :label="item.strategy_id + ' · v' + item.version" :value="item.strategy_id" />
        </el-select>
        <el-input v-model="sellPolicyName" placeholder="策略名称" />
        <el-form-item label="首次5分钟MACD死叉">
          <el-select v-model="sellFirstExit"><el-option label="先卖出一半" value="half" /><el-option label="全部退出" value="all" /></el-select>
        </el-form-item>
        <el-form-item label="首次退出比例">
          <el-input-number v-model="sellFirstExitRatio" :min="0.1" :max="0.9" :step="0.1" :disabled="sellFirstExit === 'all'" />
        </el-form-item>
        <el-form-item label="剩余仓位确认">
          <el-select v-model="sellTrendConfirm">
            <el-option label="30分钟MACD死叉" value="higher_tf_dead_cross" />
            <el-option label="30分钟MACD柱走弱" value="higher_tf_hist_weakening" />
            <el-option label="任一条件满足" value="either" />
          </el-select>
        </el-form-item>
        <el-form-item label="止损上限（%）"><el-input-number v-model="sellStopLossPct" :min="0.1" :max="2" :step="0.1" /></el-form-item>
        <el-form-item label="首次退出后利润保护">
          <el-select v-model="sellProfitProtection">
            <el-option label="回本保护" value="break_even_after_first_exit" />
            <el-option label="移动止盈" value="trailing_after_first_exit" />
            <el-option label="不启用" value="none" />
          </el-select>
        </el-form-item>
        <el-form-item label="移动止盈回撤（%）">
          <el-input-number v-model="sellTrailingDrawdownPct" :min="0.1" :max="5" :step="0.1" :disabled="sellProfitProtection !== 'trailing_after_first_exit'" />
        </el-form-item>
        <el-checkbox v-model="sellKdjConfirm">首次退出同时要求KDJ J值处于超买区</el-checkbox>
        <el-button type="primary" :loading="sellPolicySaving" @click="createSellPolicyVersion" :disabled="!sellPolicyId">保存为新策略版本</el-button>
      </div>
      <el-table v-loading="sellPolicyLoading" :data="sellPolicyVersions" size="small" empty-text="尚无MACD卖出策略版本">
        <el-table-column prop="strategy_id" label="策略ID" min-width="160" />
        <el-table-column prop="version" label="版本" width="70" />
        <el-table-column prop="lifecycle" label="生命周期" width="110" />
        <el-table-column label="首次退出" min-width="110">
          <template #default="{ row }">{{ row.snapshot.definition?.macd_exit_policy?.first_exit_on_dead_cross === "all" ? "全部退出" : "分批退出" }}</template>
        </el-table-column>
        <el-table-column label="止损上限" width="100"><template #default="{ row }">{{ row.snapshot.definition?.macd_exit_policy?.stop_loss_pct ?? "-" }}%</template></el-table-column>
        <el-table-column prop="digest" label="版本摘要" min-width="150" />
      </el-table>
    </el-card>

    <div v-loading="loading" class="catalog-layout">
      <el-card shadow="never" class="list-card">
        <template #header>
          <div class="list-head"><strong>策略列表</strong><span>{{ filteredItems.length }} 项</span></div>
        </template>
        <el-empty v-if="!loading && !loadError && filteredItems.length === 0"
          description="没有符合条件的策略" :image-size="80" />
        <button v-for="item in filteredItems" :key="item.strategy_id + ':' + item.version"
          type="button" class="strategy-row" :class="{ active: selectedId === item.strategy_id }"
          @click="selectItem(item)">
          <div class="row-top">
            <strong>{{ item.name }}</strong>
            <el-tag size="small" effect="plain">{{ item.category === "fusion" ? "融合" : item.category === "domain" ? "领域" : "研究" }}</el-tag>
          </div>
          <div class="row-meta">
            <code>{{ item.strategy_id }}</code>
            <span>v{{ item.version }}</span>
            <span>{{ item.timeframe || "周期未指定" }}</span>
          </div>
          <p>{{ item.description || "暂无描述" }}</p>
          <div class="row-bottom">
            <span>{{ item.strategy_type }}</span>
            <span>{{ capabilityText(item) }}</span>
          </div>
        </button>
      </el-card>

      <StrategyCatalogDetail :item="selected" :versions="versionHistory" :events="lifecycleEvents" :history-loading="historyLoading" :history-error="historyError" :evidence="evidenceRecords" :audit="lifecycleAudit" />
    </div>

    <div class="footer-actions">
      <span>目录数据来自后端实时接口；此页面不会创建、修改、审批或启动策略。</span>
      <el-button text @click="notifyReadOnly">为什么只读？</el-button>
    </div>
  </div>
</template>

<style scoped>
.strategy-center { display:flex; flex-direction:column; gap:14px; padding-bottom:24px; min-width:0; }
.page-head { display:flex; justify-content:space-between; align-items:flex-start; gap:16px; flex-wrap:wrap; }
.page-head h2 { margin:0 0 5px; font-size:18px; color:var(--el-text-color-primary); }
.page-head p { margin:0; color:var(--el-text-color-secondary); font-size:12px; line-height:1.6; }
.head-state { display:flex; gap:8px; }
.summary-strip { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:10px; }
.summary-strip > div { border:1px solid var(--el-border-color); border-radius:8px; padding:10px 12px;
  display:flex; justify-content:space-between; align-items:center; background:var(--el-bg-color); }
.summary-strip span { color:var(--el-text-color-secondary); font-size:12px; }
.summary-strip strong { color:var(--el-text-color-primary); font-size:17px; }
.sell-policy-form { display:grid; grid-template-columns:repeat(3,minmax(180px,1fr)); gap:8px 12px; align-items:center; margin:14px 0; }
.sell-policy-form :deep(.el-form-item) { margin-bottom:0; }
.sell-policy-card { min-width:0; }
.catalog-layout { display:grid; grid-template-columns:minmax(340px,0.95fr) minmax(420px,1.25fr); gap:14px; align-items:start; min-width:0; }
.list-card { min-width:0; }
.list-head { display:flex; justify-content:space-between; align-items:center; }
.list-head span { color:var(--el-text-color-secondary); font-size:12px; }
.strategy-row { display:block; width:100%; padding:11px 10px; text-align:left; border:0;
  border-bottom:1px solid var(--el-border-color-lighter); background:transparent; cursor:pointer; color:inherit; }
.strategy-row:hover,.strategy-row.active { background:var(--el-fill-color-light); }
.strategy-row.active { box-shadow:inset 3px 0 var(--el-color-primary); }
.row-top,.row-meta,.row-bottom { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.row-top { justify-content:space-between; }
.row-top strong { color:var(--el-text-color-primary); font-size:13px; }
.row-meta { margin-top:6px; color:var(--el-text-color-secondary); font-size:11px; }
.row-meta code { overflow-wrap:anywhere; }
.strategy-row p { margin:7px 0; color:var(--el-text-color-regular); font-size:12px; line-height:1.5;
  display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
.row-bottom { justify-content:space-between; color:var(--el-text-color-secondary); font-size:11px; }
.load-error { margin-top:-4px; }\n.run-toolbar { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }\n.run-toolbar > div { flex:1; min-width:260px; }\n.run-toolbar p { margin:4px 0 0; font-size:12px; color:var(--el-text-color-secondary); }
.footer-actions { display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;
  color:var(--el-text-color-secondary); font-size:11px; }
@media(max-width:1050px) { .catalog-layout { grid-template-columns:1fr; } }
@media(max-width:600px) { .summary-strip { grid-template-columns:repeat(2,minmax(0,1fr)); } }
</style>
