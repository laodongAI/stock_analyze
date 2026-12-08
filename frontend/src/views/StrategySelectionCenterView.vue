<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { apiGet, apiPost, apiPut } from "@/api/http";
import {
  fetchDomainStrategyAssets, createDomainStrategyAsset, fetchStrategyVersions,
  transitionStrategyAssetLifecycle, fetchCombinationOverview,
  type DomainStrategyAsset, type StrategyVersionRecord, type CombinationOverviewItem,
} from "@/api/strategyCatalog";
import { fetchSetsOverview, type Overview } from "@/api/strategySets";
import { fetchCombinationSelectionPool, runCombinationSelectionPool, reviewCombinationSelectionRun, type CombinationPoolItem } from "@/api/strategySelection";

type Candidate = { code: string; name?: string; score?: number; reason?: string; reasons?: string[]; detail?: Record<string, unknown> };
const loading = ref(false);
const busy = ref(false);
const loadError = ref("");
const activeTab = ref("assets");
const assets = ref<DomainStrategyAsset[]>([]);
const combinations = ref<CombinationOverviewItem[]>([]);
const combinationPools = ref<Record<string, any>>({});
const poolBusy = ref<Record<string, boolean>>({});
const selectedPoolComboId = ref("");
const poolReview = ref<any>(null);
const legacyOverview = ref<Overview | null>(null);
const selectedAssetId = ref("");
const assetVersions = ref<StrategyVersionRecord[]>([]);
const watchlist = ref<any>(null);
const watchlistHistory = ref<any[]>([]);
const rollingReview = ref<any>(null);
const selectionResult = ref<any>(null);
const selectedCandidates = ref<Candidate[]>([]);
const editorVisible = ref(false);
const saving = ref(false);
const lifecycleBusy = ref(false);
const ruleDefinitions = [
  { key: "opening_15m_strength", label: "开盘15分钟强弱", description: "识别高开走弱、先跌后站回开盘价等早盘结构", timeframe: "15m" },
  { key: "prior_2day_price_volume", label: "前两日K线与成交量", description: "对比前两日量价结构和短线位置", timeframe: "daily" },
  { key: "macd_acceleration", label: "MACD加速", description: "观察15分钟MACD柱体变化和加速度", timeframe: "15m" },
  { key: "kdj_bottom_turn", label: "KDJ底部拐头", description: "识别低位J值拐头并结合量能确认", timeframe: "15m" },
  { key: "higher_high_higher_low", label: "高低点逐步抬高", description: "确认波段结构改善，过滤下降趋势反抽", timeframe: "15m" },
  { key: "stock_bond_relative_strength", label: "正股转债联动", description: "排除正股走弱而转债滞涨或逆向的标的", timeframe: "5m+15m" },
  { key: "second_bottom_confirmation", label: "二次探底确认", description: "结合量能、MACD/KDJ和支撑位识别二次探底", timeframe: "15m" },
  { key: "market_regime", label: "市场环境过滤", description: "基于创业板指15分钟MACD与量能状态，叠加5分钟风险提示", timeframe: "5m+15m" },
];
const defaultRules = {
  opening_15m_strength: true, prior_2day_price_volume: true, macd_acceleration: true,
  kdj_bottom_turn: true, higher_high_higher_low: true,
  stock_bond_relative_strength: true, second_bottom_confirmation: true, market_regime: false,
};
const ruleLibraryRows = computed(() => ruleDefinitions.map(rule => ({
  ...rule,
  enabled_count: selectionAssets.value.filter(asset => {
    const factors = (asset.snapshot as any)?.definition?.factors || {};
    return factors[rule.key] === true;
  }).length,
  asset_count: selectionAssets.value.length,
})));
const form = reactive({
  strategy_id: "", name: "", description: "", reason: "创建选债策略",
  target_count: 10, timeframe: "15m",
  min_amount: 20000000, min_price: 90, max_price: 150, max_premium: 30,
  min_history_days: 3, require_stock_linkage: true, market_states: ["bull", "range"], enabled_rules: Object.keys(defaultRules),
  weights: { amount: 0.2, relative_strength: 0.2, support: 0.15, momentum: 0.15, volume: 0.1, prior_2day: 0.1, structure: 0.1 },
});
const selectionAssets = computed(() => assets.value.filter(x => x.kind === "selection"));
const selectedAsset = computed(() => selectionAssets.value.find(x => x.strategy_id === selectedAssetId.value) || null);
const selectedAssetDefinition = computed<Record<string, any>>(() =>
  (selectedAsset.value?.snapshot as any)?.definition || {});
const monitorRows = computed(() => combinations.value.map(combo => {
  const def = (combo.snapshot as any)?.definition || {};
  const ref = def.refs?.selection;
  const asset = selectionAssets.value.find(x => x.strategy_id === ref?.strategy_id && x.version === ref?.version);
  const legacyId = (asset?.snapshot as any)?.definition?.legacy_strategy_id;
  const session = legacyOverview.value?.engine?.sessions?.find(x => x.strategy_id === legacyId);
  const pool = session?.pool || [];
  return {
    combination_id: combo.strategy_id, combination_name: combo.name, combination_version: combo.version,
    selection_id: ref?.strategy_id || "未绑定", selection_version: ref?.version || null,
    legacy_id: legacyId || null, pool, pool_count: pool.length,
    pool_selected_at: session?.pool_selected_at || null,
    state: session ? (pool.length === 10 ? "legacy_pool_ready" : "legacy_pool_size_mismatch") : "not_connected",
  };
}));
const legacySetRows = computed(() => legacyOverview.value?.sets || []);
const combinationPoolRows = computed(() => combinations.value.map(combo => {
  const pool = combinationPools.value[combo.strategy_id]?.current;
  const selectionRef = (combo.snapshot as any)?.definition?.refs?.selection || {};
  return { ...combo, pool, selection_strategy_id: selectionRef.strategy_id || "未绑定",
    selection_version: selectionRef.version || null, selected_count: pool?.selected_count || 0,
    pool_codes: (pool?.items || []).map((item: CombinationPoolItem) => item.code) };
}));
const selectedPoolCurrent = computed(() => combinationPools.value[selectedPoolComboId.value]?.current || null);
const selectedPoolItems = computed<CombinationPoolItem[]>(() => selectedPoolCurrent.value?.items || []);
const selectedPoolHistory = computed(() => combinationPools.value[selectedPoolComboId.value]?.history || []);
const selectedPoolChanges = computed(() => combinationPools.value[selectedPoolComboId.value]?.changes || []);
const poolReviewSelectedRows = computed(() => poolReview.value?.candidates?.filter((item: any) => item.selected) || []);
function selectPoolRow(row: { strategy_id: string }) { selectedPoolComboId.value = row.strategy_id; poolReview.value = null; }
function marketStateLabel(value?: string) {
  return ({ bull: "上涨", range: "震荡", bear: "下跌", high_risk: "高风险",
    not_checked: "未启用", unknown: "未知" } as Record<string, string>)[value || ""] || "未检查";
}
function formatScoreParts(parts?: Record<string, number>) {
  const labels: Record<string, string> = {
    liquidity: "流动性", opening_15m_strength: "开盘15分", stock_strength: "正股强度",
    stock_linkage_15m: "股债联动", bond_momentum: "债券动量", kdj_15m: "KDJ",
    second_bottom_15m: "二次探底", macd_acceleration_15m: "15分MACD",
    macd_5m: "5分MACD", volume: "量能", prior_2day_price_volume: "前两日量价",
    higher_high_higher_low: "波段结构",
  };
  return Object.entries(parts || {}).map(([key, value]) => `${labels[key] || key} ${Number(value).toFixed(1)}`).join("；");
}
async function reviewCombinationPool(runId = selectedPoolCurrent.value?.run_id) {
  if (!selectedPoolComboId.value || !runId) return;
  try {
    poolReview.value = await reviewCombinationSelectionRun(selectedPoolComboId.value, runId);
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
}
const latestSelectionReview = computed(() => rollingReview.value?.rule_versions || []);
const assetLifecycleTargets = computed(() => selectedAsset.value?.lifecycle === "draft"
  ? ["research", "disabled"] : selectedAsset.value?.lifecycle === "disabled" ? ["research"] : ["disabled"]);
const historyCount = computed(() => watchlistHistory.value.length);

function assetTargetCount(asset: DomainStrategyAsset): number { return Number((asset.snapshot as any)?.definition?.target_count || 10); }
function openCreate(asset?: DomainStrategyAsset) {
  const definition = (asset?.snapshot as any)?.definition || {};
  Object.assign(form, {
    strategy_id: asset?.strategy_id || `selection_${Date.now().toString(36)}`,
    name: asset?.name || "", description: asset?.description || "",
    reason: asset ? "基于现有选债策略调整规则" : "创建选债策略",
    target_count: 10, timeframe: definition.timeframe || "15m",
    min_amount: Number(definition.filters?.min_amount ?? 20000000),
    min_price: Number(definition.filters?.min_price ?? 90),
    max_price: Number(definition.filters?.max_price ?? 150),
    max_premium: Number(definition.filters?.max_premium ?? 30),
    min_history_days: Number(definition.filters?.min_history_days ?? 3),
    require_stock_linkage: definition.filters?.require_stock_linkage !== false,
    market_states: definition.market_states || ["bull", "range"], enabled_rules: ruleDefinitions.filter(rule => definition.factors?.[rule.key] !== false).map(rule => rule.key),
    weights: { amount: 0.2, relative_strength: 0.2, support: 0.15, momentum: 0.15, volume: 0.1, prior_2day: 0.1, structure: 0.1,
      ...(definition.ranking?.weights || {}) },
  });
  editorVisible.value = true;
}
async function loadAssetVersions(id: string) {
  selectedAssetId.value = id;
  assetVersions.value = await fetchStrategyVersions(id);
}
async function loadAll() {
  loading.value = true; loadError.value = "";
  const results = await Promise.allSettled([
    fetchDomainStrategyAssets(),
    fetchCombinationOverview(),
    fetchSetsOverview(),
    apiGet<any>("/api/strategy/fusion/paper/watchlist"),
    apiGet<any>("/api/strategy/fusion/paper/watchlist/history?limit=30"),
    apiGet<any>("/api/strategy/fusion/paper/watchlist/history/review?limit=20&candidate_limit=30"),
  ]);
  if (results[0].status === "fulfilled") assets.value = results[0].value;
  if (results[1].status === "fulfilled") {
    combinations.value = results[1].value.combinations;
    if (!selectedPoolComboId.value && combinations.value.length) selectedPoolComboId.value = combinations.value[0].strategy_id;
    const pools = await Promise.allSettled(combinations.value.map(x => fetchCombinationSelectionPool(x.strategy_id, x.version)));
    combinations.value.forEach((combo, index) => {
      if (pools[index].status === "fulfilled") combinationPools.value[combo.strategy_id] = pools[index].value;
    });
  }
  if (results[2].status === "fulfilled") legacyOverview.value = results[2].value;
  if (results[3].status === "fulfilled") watchlist.value = results[3].value;
  if (results[4].status === "fulfilled") watchlistHistory.value = results[4].value.runs || [];
  if (results[5].status === "fulfilled") rollingReview.value = results[5].value;
  const failures = results.filter(x => x.status === "rejected") as PromiseRejectedResult[];
  if (failures.length) loadError.value = failures.map(x => String(x.reason?.message || x.reason)).join("；");
  if (!selectedAssetId.value && selectionAssets.value.length) await loadAssetVersions(selectionAssets.value[0].strategy_id);
  loading.value = false;
}
async function saveSelectionAsset() {
  if (!form.name.trim()) return ElMessage.warning("请填写选债策略名称");
  if (form.target_count !== 10) return ElMessage.warning("每套组合监控池固定为10只");
  if (form.min_price >= form.max_price) return ElMessage.warning("最低价格必须小于最高价格");
  const weightTotal = Object.values(form.weights).reduce((sum, value) => sum + Number(value), 0);
  if (Math.abs(weightTotal - 1) > 0.0001) return ElMessage.warning("因子权重合计必须等于100%");
  saving.value = true;
  try {
    const definition = {
      timeframe: form.timeframe, target_count: 10,
      universe: { market: "convertible_bonds", scope: "active_bond_pool" },
      filters: {
        min_amount: form.min_amount, min_price: form.min_price, max_price: form.max_price,
        max_premium: form.max_premium, min_history_days: form.min_history_days,
        require_stock_linkage: form.require_stock_linkage,
      },
      factors: Object.fromEntries(ruleDefinitions.map(rule => [rule.key, form.enabled_rules.includes(rule.key)])),
      market_states: [...form.market_states],
      ranking: { weights: form.weights, score_mode: "weighted_evidence", explain_each_factor: true },
      exclusions: ["stock_rebound_bond_lag", "stale_quote", "insufficient_liquidity", "abnormal_premium"],
      source: "strategy_selection_center",
    };
    const saved = await createDomainStrategyAsset({
      strategy_id: form.strategy_id, kind: "selection", name: form.name.trim(),
      description: form.description.trim(), definition, parameters: definition.filters,
      actor: "operator", reason: form.reason.trim(),
    });
    editorVisible.value = false;
    await loadAll();
    await loadAssetVersions(saved.strategy_id);
    ElMessage.success(`选债策略版本 v${saved.version} 已保存`);
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { saving.value = false; }
}
async function transitionAsset(target: string) {
  if (!selectedAsset.value) return;
  const strategyId = selectedAsset.value.strategy_id;
  const version = selectedAsset.value.version;
  const reason = window.prompt("请输入状态变更原因");
  if (!reason?.trim()) return;
  lifecycleBusy.value = true;
  try {
    await transitionStrategyAssetLifecycle(strategyId, version, {
      target, actor: "operator", reason,
    });
    await loadAll();
    await loadAssetVersions(strategyId);
    ElMessage.success("选债策略生命周期已更新");
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { lifecycleBusy.value = false; }
}
async function runSelectionForCombination(combinationId: string, version: number) {
  poolBusy.value = { ...poolBusy.value, [combinationId]: true };
  try {
    const result = await runCombinationSelectionPool(combinationId, version);
    const current = await fetchCombinationSelectionPool(combinationId, version);
    combinationPools.value = { ...combinationPools.value, [combinationId]: current };
    selectedPoolComboId.value = combinationId;
    poolReview.value = null;
    if (result.state === "ready") ElMessage.success(`组合${combinationId}独立选债完成：${result.selected_count}/10只`);
    else ElMessage.warning(result.reason || "候选不足10只，本次池未达到运行要求");
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { poolBusy.value = { ...poolBusy.value, [combinationId]: false }; }
}
async function runAutoSelect() {
  busy.value = true;
  try {
    selectionResult.value = await apiPost<any>("/api/strategy/fusion/paper/watchlist/auto-select", {});
    const selectedCodes = new Set<string>(selectionResult.value.selected || []);
    selectedCandidates.value = (selectionResult.value.candidates || [])
      .filter((item: Candidate) => selectedCodes.has(String(item.code))).slice(0, 10);
    ElMessage.success(`旧版共享监控池候选生成完成：${selectedCandidates.value.length}只`);
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { busy.value = false; }
}
async function saveLegacyWatchlist() {
  const codes = selectedCandidates.value.map(x => String(x.code));
  if (codes.length !== 10) return ElMessage.warning("保存旧版共享监控池必须恰好选择10只");
  busy.value = true;
  try {
    await apiPut("/api/strategy/fusion/paper/watchlist", {
      codes, items: selectedCandidates.value, rule_version: "legacy_auto_v1",
      as_of: selectionResult.value?.as_of || null,
    });
    await loadAll();
    ElMessage.success("旧版共享监控池已保存；该池仍不是每个组合独立的监控池");
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { busy.value = false; }
}
async function reviewWatchlistRun(runId: string) {
  try {
    const result = await apiGet<any>(`/api/strategy/fusion/paper/watchlist/history/${encodeURIComponent(runId)}/review`);
    ElMessageBox.alert(JSON.stringify(result, null, 2), `选债快照复盘 · ${runId}`, { confirmButtonText: "关闭" });
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
}
onMounted(() => { void loadAll(); });
</script>

<template>
  <div class="selection-page">
    <header class="page-head">
      <div><h2>智能选债中心</h2><p>统一管理选债策略、经验规则、组合监控池和历史选债表现</p></div>
      <div class="head-actions">
        <el-tag type="success" effect="plain">组合独立监控池已接入</el-tag>
        <el-button @click="loadAll" :loading="loading">刷新</el-button>
        <el-button type="primary" @click="openCreate()">新建选债策略</el-button>
      </div>
    </header>
    <el-alert v-if="loadError" type="warning" :closable="false" :title="loadError" show-icon />
    <section class="metric-grid">
      <div class="metric"><span>选债策略资产</span><b>{{ selectionAssets.length }}</b></div>
      <div class="metric"><span>已创建组合</span><b>{{ combinations.length }}</b></div>
      <div class="metric"><span>旧策略集</span><b>{{ legacySetRows.length }}</b></div>
      <div class="metric"><span>旧版共享监控池</span><b>{{ watchlist?.codes?.length || 0 }}/10</b></div>
      <div class="metric"><span>历史选债快照</span><b>{{ historyCount }}</b></div>
    </section>
    <el-tabs v-model="activeTab">
      <el-tab-pane label="选债策略库" name="assets">
        <div class="asset-layout">
          <el-card shadow="never" class="asset-list">
            <template #header><div class="card-head"><b>四类体系中的选债策略</b><el-tag>{{ selectionAssets.length }}</el-tag></div></template>
            <el-empty v-if="!selectionAssets.length" description="暂无选债策略资产，请先迁移六套旧策略或新建策略"/>
            <div v-for="asset in selectionAssets" :key="asset.strategy_id" class="asset-row"
              :class="{active: asset.strategy_id===selectedAssetId}" @click="loadAssetVersions(asset.strategy_id)">
              <div class="asset-row-head"><b>{{ asset.name }}</b><el-tag size="small">v{{ asset.version }}</el-tag></div>
              <div class="muted">{{ asset.strategy_id }}</div>
              <div class="asset-row-foot"><span>{{ asset.lifecycle }}</span><span>{{ assetTargetCount(asset) }}只监控</span></div>
            </div>
          </el-card>
          <el-card shadow="never" class="asset-detail">
            <template #header><div class="card-head"><b>选债策略详情</b><el-button size="small" type="primary" :disabled="!selectedAsset" @click="openCreate(selectedAsset || undefined)">基于当前版本创建新版本</el-button></div></template>
            <el-empty v-if="!selectedAsset" description="选择一项选债策略资产"/>
            <template v-else>
              <h3>{{ selectedAsset.name }}</h3>
              <p class="muted">{{ selectedAsset.strategy_id }} · v{{ selectedAsset.version }} · {{ selectedAsset.lifecycle }}</p>
              <div class="detail-grid">
                <div><span>监控数量</span><b>{{ selectedAssetDefinition.target_count || 10 }}</b></div>
                <div><span>周期</span><b>{{ selectedAssetDefinition.timeframe || "15m" }}</b></div>
                <div><span>来源</span><b>{{ selectedAssetDefinition.legacy_strategy_id || "新建策略" }}</b></div>
                <div><span>版本摘要</span><b class="digest">{{ selectedAsset.digest }}</b></div>
              </div>
              <h4>筛选规则</h4>
              <pre>{{ JSON.stringify(selectedAssetDefinition.filters || {}, null, 2) }}</pre>
              <h4>因子与权重</h4>
              <pre>{{ JSON.stringify({factors:selectedAssetDefinition.factors,ranking:selectedAssetDefinition.ranking}, null, 2) }}</pre>
              <h4>版本历史</h4>
              <el-table :data="assetVersions" size="small">
                <el-table-column prop="version" label="版本" width="70"/>
                <el-table-column prop="lifecycle" label="状态" width="110"/>
                <el-table-column prop="digest" label="摘要" min-width="200"/>
                <el-table-column prop="created_at" label="创建时间" min-width="150"/>
              </el-table>
              <div class="lifecycle-actions">
                <el-button v-for="target in assetLifecycleTargets" :key="target" size="small" :loading="lifecycleBusy" @click="transitionAsset(target)">
                  {{ target === "research" ? "提交研究 / 恢复" : "停用版本" }}
                </el-button>
              </div>
            </template>
          </el-card>
        </div>
      </el-tab-pane>
      <el-tab-pane label="经验规则库" name="rules">
        <el-alert type="info" :closable="false" title="规则库以策略版本快照保存。启停规则或调整参数必须生成新版本，历史规则和回测结果不会被覆盖。"/>
        <el-table :data="ruleLibraryRows" size="small">
          <el-table-column prop="label" label="经验规则" min-width="160"/>
          <el-table-column prop="description" label="判断内容" min-width="260"/>
          <el-table-column prop="timeframe" label="周期" width="110"/>
          <el-table-column label="启用策略数" width="120"><template #default="{row}">{{ row.enabled_count }}/{{ row.asset_count }}</template></el-table-column>
        </el-table>
        <p class="muted">在“选债策略库”中选择策略并创建新版本，即可单独启停规则、调整过滤条件和因子权重。</p>
      </el-tab-pane>
      <el-tab-pane label="组合监控池" name="pools">
        <el-alert type="info" :closable="false" title="新组合独立池按组合ID和组合版本保存，允许不同组合选中相同债券但不会覆盖彼此。旧策略集池作为兼容监控继续展示。"/> 
        <h4>组合独立动态监控池</h4>
        <el-table :data="combinationPoolRows" size="small" @row-click="selectPoolRow">
          <el-table-column prop="name" label="组合" min-width="150"/>
          <el-table-column prop="version" label="版本" width="75"/>
          <el-table-column prop="selection_strategy_id" label="选债策略" min-width="170"/>
          <el-table-column prop="selection_version" label="策略版本" width="85"/>
          <el-table-column label="市场状态" width="95"><template #default="{row}">{{ marketStateLabel(row.pool?.market_state) }}</template></el-table-column>
          <el-table-column label="入选名单" width="145"><template #default="{row}">
            <el-button link type="primary" @click.stop="selectPoolRow(row)">查看 {{ row.selected_count }} 只 / 10</el-button>
          </template></el-table-column>
          <el-table-column label="更新时间" min-width="160"><template #default="{row}">{{ row.pool?.as_of || "尚未运行" }}</template></el-table-column>
          <el-table-column label="操作" width="130"><template #default="{row}">
            <el-button size="small" type="primary" :loading="poolBusy[row.strategy_id]" :disabled="!row.selection_strategy_id || row.selection_strategy_id==='未绑定'" @click.stop="runSelectionForCombination(row.strategy_id,row.version)">运行选债</el-button>
          </template></el-table-column>
        </el-table>
        <h4>本次选债结果 · {{ selectedPoolComboId || "请先选择组合" }}</h4>
        <el-alert v-if="selectedPoolCurrent && selectedPoolCurrent.selected_count !== 10"
          type="warning" :closable="false" show-icon
          :title="`本次实际入选 ${selectedPoolCurrent.selected_count}/10 只，未达到有效运行池要求。下方名单可查看已入选债券，但不能据此启动策略运行。`" />
        <div class="review-actions">
          <span class="muted">实际入选 {{ selectedPoolCurrent?.selected_count ?? 0 }}/10 只 · 候选 {{ selectedPoolCurrent?.candidate_count ?? 0 }} 只 · 排除 {{ selectedPoolCurrent?.excluded_count ?? 0 }} 只
            · 快照 {{ selectedPoolCurrent?.run_id || "尚无" }} · {{ selectedPoolCurrent?.state || "未运行" }}</span>
          <el-button size="small" type="primary" :disabled="!selectedPoolCurrent?.run_id" @click="reviewCombinationPool()">复盘1/3/5日表现</el-button>
        </div>
        <el-empty v-if="!selectedPoolComboId" description="点击上方组合行或“查看名单”查看该组合实际选中的可转债"/>
        <el-empty v-else-if="!selectedPoolItems.length" description="本次快照没有入选债券；可查看下方历史快照及排除原因"/>

        <el-table :data="selectedPoolItems" size="small">
          <el-table-column prop="rank" label="排名" width="65"/>
          <el-table-column prop="code" label="代码" width="95"/>
          <el-table-column prop="name" label="名称" width="120"/>
          <el-table-column prop="score" label="评分" width="85"/>
          <el-table-column label="因子评分" min-width="280"><template #default="{row}">{{ formatScoreParts(row.score_parts) }}</template></el-table-column>
          <el-table-column label="入选理由" min-width="250"><template #default="{row}">{{ row.reasons?.join("；") }}</template></el-table-column>
        </el-table>
        <h4>独立选债历史快照</h4>
        <el-table :data="selectedPoolHistory" size="small">
          <el-table-column prop="as_of" label="行情时点" min-width="155"/>
          <el-table-column prop="combination_version" label="组合版本" width="85"/>
          <el-table-column prop="selection_version" label="选债版本" width="85"/>
          <el-table-column label="市场状态" width="95"><template #default="{row}">{{ marketStateLabel(row.market_state) }}</template></el-table-column>
          <el-table-column prop="candidate_count" label="候选数" width="75"/>
          <el-table-column prop="excluded_count" label="排除数" width="75"/>
          <el-table-column label="入选数" width="75"><template #default="{row}">{{ row.selected_count }}/10</template></el-table-column>
          <el-table-column prop="state" label="状态" width="135"/>
          <el-table-column label="操作" width="90"><template #default="{row}">
            <el-button link type="primary" @click="reviewCombinationPool(row.run_id)">复盘</el-button>
          </template></el-table-column>
        </el-table>
        <h4>监控池替换与排名变化</h4>
        <el-table :data="selectedPoolChanges" size="small">
          <el-table-column prop="created_at" label="变更时间" min-width="155"/>
          <el-table-column prop="code" label="债券代码" width="105"/>
          <el-table-column label="变更类型" width="110"><template #default="{row}">
            {{ row.change_type === "entered" ? "新进入" : row.change_type === "removed" ? "移出监控" : "排名变化" }}
          </template></el-table-column>
          <el-table-column label="原排名" width="80"><template #default="{row}">{{ row.previous_rank ?? "—" }}</template></el-table-column>
          <el-table-column label="新排名" width="80"><template #default="{row}">{{ row.new_rank ?? "—" }}</template></el-table-column>
          <el-table-column prop="reason" label="变更原因" min-width="240"/>
        </el-table>
        <template v-if="poolReview">
          <h4>入选债券后续表现</h4>
          <div class="review-summary">
            <el-tag v-for="horizon in ['1d','3d','5d']" :key="horizon" type="info">
              {{ horizon }}：{{ poolReview.selected_performance_summary?.[horizon]?.average_close_return_pct ?? "待观察" }}%
              （样本{{ poolReview.selected_performance_summary?.[horizon]?.sample_count || 0 }}）
            </el-tag>
          </div>
          <el-table :data="poolReviewSelectedRows" size="small">
            <el-table-column prop="code" label="代码" width="95"/>
            <el-table-column prop="rank" label="排名" width="70"/>
            <el-table-column label="1日收益" width="100"><template #default="{row}">{{ row.forward_performance?.horizons?.['1d']?.close_return_pct ?? "待观察" }}</template></el-table-column>
            <el-table-column label="3日收益" width="100"><template #default="{row}">{{ row.forward_performance?.horizons?.['3d']?.close_return_pct ?? "待观察" }}</template></el-table-column>
            <el-table-column label="5日收益" width="100"><template #default="{row}">{{ row.forward_performance?.horizons?.['5d']?.close_return_pct ?? "待观察" }}</template></el-table-column>
            <el-table-column label="5日最大涨幅" width="115"><template #default="{row}">{{ row.forward_performance?.horizons?.['5d']?.max_return_pct ?? "待观察" }}</template></el-table-column>
            <el-table-column label="5日区间最低收益" width="115"><template #default="{row}">{{ row.forward_performance?.horizons?.['5d']?.min_return_pct ?? "待观察" }}</template></el-table-column>
          </el-table>
          <p class="muted">{{ poolReview.performance_basis }}</p>
        </template>
        <el-table :data="monitorRows" size="small">
          <el-table-column prop="combination_name" label="组合" min-width="150"/>
          <el-table-column prop="combination_version" label="组合版本" width="90"/>
          <el-table-column prop="selection_id" label="选债策略" min-width="190"/>
          <el-table-column prop="selection_version" label="策略版本" width="90"/>
          <el-table-column label="旧引擎池数量" width="120"><template #default="{row}">{{ row.pool_count }}/10</template></el-table-column>
          <el-table-column prop="pool_selected_at" label="旧池更新时间" min-width="170"/>
          <el-table-column label="状态" width="150"><template #default="{row}">
            <el-tag :type="row.state==='legacy_pool_ready'?'success':'warning'">{{ row.state==='legacy_pool_ready'?'旧池数量达标':row.state==='not_connected'?'尚未连接':'旧池数量不匹配' }}</el-tag>
          </template></el-table-column>
        </el-table>
        <h4>六套旧策略集监控会话</h4>
        <el-table :data="legacySetRows" size="small">
          <el-table-column prop="name" label="策略集" min-width="170"/>
          <el-table-column prop="strategy_id" label="ID" min-width="170"/>
          <el-table-column prop="live.positions" label="持仓数" width="90"/>
          <el-table-column prop="live.pending" label="待成交委托" width="110"/>
          <el-table-column label="监控池"><template #default="{row}">{{ row.live?.pool?.length || 0 }}只</template></el-table-column>
          <el-table-column label="回测收益"><template #default="{row}">{{ row.backtest?.metrics?.total_return ?? "暂无" }}</template></el-table-column>
        </el-table>
      </el-tab-pane>
      <el-tab-pane label="选债表现复盘" name="review">
        <div class="review-actions">
          <div><b>旧版共享监控池自动选债</b><p class="muted">复用现有候选排序服务；此功能不会覆盖新组合的独立监控池。</p></div>
          <el-button type="primary" :loading="busy" @click="runAutoSelect">生成候选</el-button>
          <el-button :disabled="selectedCandidates.length!==10" :loading="busy" @click="saveLegacyWatchlist">保存旧共享池</el-button>
        </div>
        <el-table v-if="selectedCandidates.length" :data="selectedCandidates" size="small">
          <el-table-column prop="code" label="代码" width="100"/>
          <el-table-column prop="name" label="名称" width="120"/>
          <el-table-column prop="score" label="评分" width="90"/>
          <el-table-column label="原因" min-width="220"><template #default="{row}">{{ row.reason || row.reasons?.join("；") || JSON.stringify(row.detail || {}) }}</template></el-table-column>
        </el-table>
        <h4>历史选债快照</h4>
        <el-table :data="watchlistHistory" size="small">
          <el-table-column prop="as_of" label="快照日期" width="120"/>
          <el-table-column prop="rule_version" label="规则版本" min-width="140"/>
          <el-table-column prop="selected_count" label="入选数量" width="100"/>
          <el-table-column prop="created_at" label="生成时间" min-width="170"/>
          <el-table-column label="操作" width="100"><template #default="{row}">
            <el-button link type="primary" @click="reviewWatchlistRun(row.run_id)">复盘</el-button>
          </template></el-table-column>
        </el-table>
        <h4>滚动复盘摘要</h4>
        <el-table v-if="latestSelectionReview.length" :data="latestSelectionReview" size="small">
          <el-table-column prop="rule_version" label="规则版本"/>
          <el-table-column prop="run_count" label="快照次数"/>
          <el-table-column prop="selected_average_240m_pct" label="入选平均收益(240m)"/>
          <el-table-column prop="selected_positive_ratio" label="入选正收益比例"/><el-table-column prop="selection_edge_240m_pct" label="相对落选收益差"/><el-table-column prop="interpretation" label="结论" min-width="160"/>
        </el-table>
        <el-empty v-else description="暂无可复盘的历史快照"/>
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="editorVisible" title="创建 / 追加选债策略版本" width="min(860px,94vw)" top="4vh" destroy-on-close>
      <el-form label-position="top">
        <div class="form-grid">
          <el-form-item label="策略ID"><el-input v-model="form.strategy_id" :disabled="selectionAssets.some(x=>x.strategy_id===form.strategy_id)"/></el-form-item>
          <el-form-item label="策略名称"><el-input v-model="form.name" maxlength="80"/></el-form-item>
        </div>
        <el-form-item label="说明"><el-input v-model="form.description" type="textarea" :rows="2"/></el-form-item>
        <el-divider content-position="left">监控池与基础过滤</el-divider>
        <div class="form-grid three">
          <el-form-item label="监控数量"><el-input-number v-model="form.target_count" :min="10" :max="10"/></el-form-item>
          <el-form-item label="决策周期"><el-select v-model="form.timeframe"><el-option label="15分钟" value="15m"/><el-option label="5分钟 + 15分钟" value="5m+15m"/></el-select></el-form-item>
          <el-form-item label="最低成交额（元）"><el-input-number v-model="form.min_amount" :min="0" :step="1000000"/></el-form-item>
          <el-form-item label="最低价格"><el-input-number v-model="form.min_price" :min="50" :max="200"/></el-form-item>
          <el-form-item label="最高价格"><el-input-number v-model="form.max_price" :min="50" :max="300"/></el-form-item>
          <el-form-item label="最高溢价率(%)"><el-input-number v-model="form.max_premium" :min="-100" :max="200"/></el-form-item>
          <el-form-item label="最少历史天数"><el-input-number v-model="form.min_history_days" :min="1" :max="250"/></el-form-item>
        </div>
        <el-form-item label="正股联动要求"><el-switch v-model="form.require_stock_linkage" active-text="排除正股走弱或转债滞涨"/></el-form-item>
        <el-divider content-position="left">经验规则启停与市场状态</el-divider>
        <el-checkbox-group v-model="form.enabled_rules" class="rule-check-grid">
          <el-checkbox v-for="rule in ruleDefinitions" :key="rule.key" :label="rule.key">
            <span><b>{{ rule.label }}</b><small>{{ rule.description }} · {{ rule.timeframe }}</small></span>
          </el-checkbox>
        </el-checkbox-group>
        <el-alert type="warning" :closable="false" title="市场状态过滤尚未接入指数实时行情与风险状态判定，暂不开放配置；不会把未计算的市场状态伪装成有效筛选条件。"/>
        <el-form-item label="适用市场状态">
          <el-checkbox-group v-model="form.market_states">
            <el-checkbox label="bull">上涨</el-checkbox>
            <el-checkbox label="range">震荡</el-checkbox>
            <el-checkbox label="bear">下跌</el-checkbox>
            <el-checkbox label="high_risk">高风险</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-divider content-position="left">因子权重</el-divider>
        <div class="form-grid three">
          <el-form-item label="成交额权重"><el-input-number v-model="form.weights.amount" :min="0" :max="1" :step="0.05"/></el-form-item>
          <el-form-item label="相对强度权重"><el-input-number v-model="form.weights.relative_strength" :min="0" :max="1" :step="0.05"/></el-form-item>
          <el-form-item label="支撑结构权重"><el-input-number v-model="form.weights.support" :min="0" :max="1" :step="0.05"/></el-form-item>
          <el-form-item label="动量权重"><el-input-number v-model="form.weights.momentum" :min="0" :max="1" :step="0.05"/></el-form-item>
          <el-form-item label="量能权重"><el-input-number v-model="form.weights.volume" :min="0" :max="1" :step="0.05"/></el-form-item>
          <el-form-item label="前两日量价权重"><el-input-number v-model="form.weights.prior_2day" :min="0" :max="1" :step="0.05"/></el-form-item>
          <el-form-item label="波段结构权重"><el-input-number v-model="form.weights.structure" :min="0" :max="1" :step="0.05"/></el-form-item>
        </div>
        <el-form-item label="修改原因"><el-input v-model="form.reason" maxlength="240"/></el-form-item>
      </el-form>
      <template #footer><el-button @click="editorVisible=false">取消</el-button><el-button type="primary" :loading="saving" @click="saveSelectionAsset">保存不可变版本</el-button></template>
    </el-dialog>
  </div>
</template>

<style scoped>
.selection-page{display:flex;flex-direction:column;gap:14px;min-width:0}.page-head,.head-actions,.card-head,.asset-row-head,.asset-row-foot,.review-actions{display:flex;align-items:center;justify-content:space-between;gap:10px}.page-head h2{margin:0 0 4px;font-size:20px}.page-head p,.muted{margin:0;color:var(--el-text-color-secondary);font-size:12px}.head-actions{flex-wrap:wrap}.metric-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px}.metric{padding:12px;border:1px solid var(--el-border-color-lighter);border-radius:8px}.metric span{display:block;color:var(--el-text-color-secondary);font-size:12px}.metric b{display:block;font-size:22px;margin-top:5px}.asset-layout{display:grid;grid-template-columns:minmax(250px,.8fr) minmax(0,2fr);gap:12px;align-items:start}.asset-row{padding:12px;border:1px solid var(--el-border-color-lighter);border-radius:8px;margin-bottom:8px;cursor:pointer}.asset-row.active{border-color:var(--el-color-primary);background:var(--el-color-primary-light-9)}.asset-row-head{margin-bottom:6px}.asset-row-foot{font-size:11px;color:var(--el-text-color-secondary);margin-top:9px}.asset-detail h3{margin:0 0 4px}.detail-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:14px 0}.detail-grid>div{padding:10px;border:1px solid var(--el-border-color-lighter);border-radius:6px;min-width:0}.detail-grid span{display:block;color:var(--el-text-color-secondary);font-size:11px}.detail-grid b{display:block;margin-top:5px;overflow-wrap:anywhere;font-size:12px}.digest{font-size:10px!important}h4{margin:18px 0 9px;font-size:13px}pre{white-space:pre-wrap;word-break:break-word;max-height:180px;overflow:auto;padding:10px;background:var(--el-fill-color-light);border-radius:6px;font-size:11px}.lifecycle-actions{display:flex;gap:8px;margin-top:12px}.review-actions{padding:12px;border:1px solid var(--el-border-color-lighter);border-radius:8px;margin-bottom:12px}.review-actions p{margin-top:4px}.review-summary{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}.rule-check-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.rule-check-grid .el-checkbox{display:flex;align-items:flex-start;margin:0;padding:10px;border:1px solid var(--el-border-color-lighter);border-radius:7px}.rule-check-grid b,.rule-check-grid small{display:block}.rule-check-grid small{margin-top:4px;color:var(--el-text-color-secondary);font-size:11px;white-space:normal}.form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.form-grid.three{grid-template-columns:repeat(3,minmax(0,1fr))}@media(max-width:1000px){.asset-layout{grid-template-columns:1fr}.metric-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}@media(max-width:650px){.page-head{align-items:flex-start;flex-direction:column}.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.detail-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.form-grid,.form-grid.three,.rule-check-grid{grid-template-columns:1fr}.review-actions{align-items:flex-start;flex-direction:column}}
</style>
