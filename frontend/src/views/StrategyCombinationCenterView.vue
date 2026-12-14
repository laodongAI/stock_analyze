<script setup lang="ts">
import WorkflowStageNav from "@/components/strategy-workbench/WorkflowStageNav.vue";
import StrategyBindingCard from "@/components/strategy-workbench/StrategyBindingCard.vue";
import SelectionResultTabs from "@/components/strategy-workbench/SelectionResultTabs.vue";
import { computed, onMounted, reactive, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  fetchDomainStrategyAssets, fetchCombinationOverview, createCombination,
  createCombinationVersion, createCombinationVersionWithSelection, fetchCombinationVersions, transitionCombinationLifecycle,
  importLegacyStrategyAssets, runCombinationRiskReview, fetchStrategyLifecycleEvents,
  fetchStrategyLifecycleAudit, fetchStrategyEvidence, createCombinationStrategyRun, fetchCombinationStrategyRuns, fetchStrategyVersions, createCombinationVersionWithPart,
  type DomainStrategyAsset, type StrategyPartKind, type StrategyCombinationVersion,
  type StrategyLifecycleEvent, type StrategyLifecycleAudit, type StrategyEvidenceRecord, type StrategyVersionRecord,
} from "@/api/strategyCatalog";
import {
  fetchCombinationSelectionPool, runCombinationSelectionPool, reviewCombinationSelectionRun,
  type CombinationPoolSnapshot, type CombinationPoolItem,
} from "@/api/strategySelection";

type StrategyRef = { strategy_id: string; version: number };
type ComboRow = { strategy_id: string; name: string; description?: string; version: number; lifecycle: string; digest: string; snapshot: Record<string, any>; created_at: string };
type KindMeta = { label: string; help: string };
const kinds: StrategyPartKind[] = ["selection", "buy", "sell", "risk"];
const kindMeta: Record<StrategyPartKind, KindMeta> = {
  selection: { label: "选债策略", help: "候选池过滤、因子评分、排序和每日监控池" },
  buy: { label: "买入策略", help: "入场信号、确认条件、分批建仓与成交约束" },
  sell: { label: "卖出策略", help: "止损止盈、利润保护、减仓和退出规则" },
  risk: { label: "风控策略", help: "单笔风险、仓位上限、组合回撤和异常行情保护" },
};
const assets = ref<DomainStrategyAsset[]>([]);
const combinations = ref<ComboRow[]>([]);
const comboQuery = ref("");
const filteredCombinations = computed(() => {
  const query = comboQuery.value.trim().toLocaleLowerCase();
  if (!query) return combinations.value;
  return combinations.value.filter(item => [item.name, item.strategy_id, item.lifecycle, String(item.version)]
    .some(value => String(value || "").toLocaleLowerCase().includes(query)));
});
const versions = ref<StrategyCombinationVersion[]>([]);
const paperRuns = ref<any[]>([]);
const loading = ref(false);
const saving = ref(false);
const loadError = ref("");
const selectedId = ref("");
const detailTab = ref<"overview" | "selection" | "risk" | "lifecycle" | "runs">("overview");
const activeVersion = ref(0);
const editorVisible = ref(false);
const lifecycleBusy = ref(false);
const riskReviewBusy = ref(false);
const riskReviewReport = ref<any>(null);
const lifecycleEvents = ref<StrategyLifecycleEvent[]>([]);
const lifecycleAudit = ref<StrategyLifecycleAudit | null>(null);
const validationEvidence = ref<StrategyEvidenceRecord[]>([]);
const selectionPool = ref<{ current: CombinationPoolSnapshot | null; history: Array<Record<string, any>>; changes: Array<Record<string, any>> }>({ current: null, history: [], changes: [] });
const selectionPoolBusy = ref(false);
const selectionReview = ref<any>(null);
const selectionReviewBusy = ref(false);
const selectionEditorVisible = ref(false);
const selectionSaving = ref(false);
const partEditorVisible = ref(false);
const partSaving = ref(false);
const partKind = ref<"buy" | "sell" | "risk">("buy");
const partForm = reactive({ strategy_id: "", name: "", description: "", reason: "在组合中心更新策略规则", entry_style: "kdj_node", entry_phases: ["PRE","AT","POST"] as string[], j_bottom: 25, vol_ratio_min: 1.25, require_above_ma20: true, require_stock_strong: true, j_top: 80, stop_loss_pct: 1.5, take_profit_pct: 0, max_hold_bars: 24, green_mode: "state", exit_on_index_green: "all", require_break_prev_low: true, max_trade_risk_pct: 2, max_single_position_pct: 15, max_total_exposure_pct: 60, max_drawdown_pct: 8, max_participation_pct: 5, order_valid_minutes: 3, lot_size: 10 });
const partAssetSnapshot = ref<Record<string, any>>({});
const partVersionHistory = ref<StrategyVersionRecord[]>([]);
const selectionForm = reactive({
  strategy_id: "", name: "", description: "", reason: "在组合中心创建选债策略版本",
  timeframe: "15m", min_amount: 20000000, min_price: 90, max_price: 150,
  max_premium: 30, min_history_days: 3, require_stock_linkage: true,
  market_states: ["bull", "range"] as string[],
  enabled_rules: ["opening_15m_strength","prior_2day_price_volume","macd_acceleration","kdj_bottom_turn","higher_high_higher_low","stock_bond_relative_strength","second_bottom_confirmation"] as string[],
  weights: { amount: 0.2, relative_strength: 0.2, support: 0.15, momentum: 0.15, volume: 0.1, prior_2day: 0.1, structure: 0.1 },
});
const selectionRuleDefinitions = [
  {key:"opening_15m_strength",label:"开盘15分钟强弱",desc:"识别高开走弱、先跌后站回开盘价等早盘结构"},
  {key:"prior_2day_price_volume",label:"前两日K线与成交量",desc:"对比前两日量价结构和短线位置"},
  {key:"macd_acceleration",label:"MACD加速",desc:"观察15分钟MACD柱体变化和加速度"},
  {key:"kdj_bottom_turn",label:"KDJ底部拐头",desc:"识别低位J值拐头并结合量能确认"},
  {key:"higher_high_higher_low",label:"高低点逐步抬高",desc:"确认波段结构改善，过滤下降趋势反抽"},
  {key:"stock_bond_relative_strength",label:"正股转债联动",desc:"排除正股走弱而转债滞涨或逆向的标的"},
  {key:"second_bottom_confirmation",label:"二次探底确认",desc:"结合量能、MACD/KDJ和支撑位识别二次探底"},
  {key:"market_regime",label:"市场环境过滤",desc:"基于创业板指MACD与量能状态叠加风险提示"},
];
const selectionWeightTotal = computed(() => Object.values(selectionForm.weights).reduce((sum,value)=>sum+Number(value||0),0));

const selectedSelectionAsset = computed(() => {
  const ref = selectedRefs.value.selection;
  return ref ? assets.value.find(a => a.kind === "selection" && a.strategy_id === ref.strategy_id && a.version === ref.version) || null : null;
});
const selectedSelectionDefinition = computed<Record<string, any>>(() => (selectedSelectionAsset.value?.snapshot as any)?.definition || {});
const selectionPoolItems = computed<CombinationPoolItem[]>(() => selectionPool.value.current?.items || []);
const selectionSelectedItems = computed(() => selectionPoolItems.value.filter(item => item.selected));
const selectionExcludedItems = computed(() => selectionPoolItems.value.filter(item => !item.selected));
const selectedSelectionReviewRows = computed(() => selectionReview.value?.candidates?.filter((item: any) => item.selected) || []);
const failedRiskChecks = computed(() => (riskReviewReport.value?.checks || []).filter((check: { passed: boolean }) => !check.passed));
const workflowReadiness = computed(() => {
  const boundKinds = kinds.filter(kind => {
    const binding = selectedRefs.value[kind];
    return Boolean(binding?.strategy_id && Number.isInteger(binding.version) && binding.version > 0);
  });
  const snapshot = selectionPool.value.current;
  const exactTen = snapshot?.selected_count === 10 && snapshot?.state === "ready";
  const riskEvidenceReady = validationEvidence.value.some(
    item => item.evidence_kind === "risk_review" && item.status === "valid",
  );
  const approved = ["approved", "paper_validating"].includes(String(selectedVersion.value?.lifecycle || ""));
  const preparedRun = paperRuns.value.some(run =>
    run.combination_id === selectedId.value
    && Number(run.combination_version) === Number(selectedVersion.value?.version)
    && Boolean(snapshot?.run_id && run.selection_run_id === snapshot.run_id),
  );
  return [
    { key: "bindings", label: "四类策略绑定", ready: boundKinds.length === 4,
      detail: `${boundKinds.length}/4 类策略已固定精确版本` },
    { key: "selection", label: "选债快照", ready: Boolean(exactTen),
      detail: snapshot ? `${snapshot.selected_count}/10 只 · ${snapshot.state || "状态未知"}` : "尚未生成当前版本快照" },
    { key: "risk", label: "风险预审证据", ready: riskEvidenceReady,
      detail: riskEvidenceReady ? "当前版本存在有效服务端预审证据" : "缺少当前版本有效风险预审证据" },
    { key: "approval", label: "版本审批", ready: approved,
      detail: approved ? lifecycleLabel(String(selectedVersion.value?.lifecycle)) : "当前版本尚未完成审批" },
    { key: "run", label: "运行实例", ready: preparedRun,
      detail: preparedRun ? "已创建绑定当前版本与选债快照的准备实例" : "尚无匹配当前版本和快照的准备实例" },
  ];
});
const form = reactive({
  strategy_id: "", name: "", description: "", reason: "创建策略组合",
  selection: "", buy: "", sell: "", risk: "",
  initial_cash: 1000000, max_single_position_pct: 15, max_total_exposure_pct: 60,
  max_trade_loss_pct: 2, max_drawdown_pct: 8,
});
const selectedCombo = computed(() => combinations.value.find(x => x.strategy_id === selectedId.value) || null);
const selectedVersion = computed(() => versions.value.find(x => x.version === activeVersion.value) || null);
const selectedDefinition = computed<Record<string, any>>(() => (selectedVersion.value?.snapshot?.definition || {}) as Record<string, any>);
const selectedRefs = computed<Record<string, StrategyRef>>(() => selectedDefinition.value.refs || {});
const selectedAccount = computed<Record<string, number>>(() => selectedDefinition.value.account || {});
const versionDiff = computed(() => {
  const current = selectedVersion.value;
  if (!current) return [];
  const parentNumber = Number((current.snapshot as any).parent_version || 0);
  if (!parentNumber) return [];
  const parent = versions.value.find(item => item.version === parentNumber);
  if (!parent) return [];
  const before = ((parent.snapshot as any).definition || {}) as Record<string, unknown>;
  const after = ((current.snapshot as any).definition || {}) as Record<string, unknown>;
  const keys = new Set([...Object.keys(before), ...Object.keys(after)]);
  return [...keys].filter(key => JSON.stringify(before[key]) !== JSON.stringify(after[key]))
    .map(key => ({ field: key, before: JSON.stringify(before[key] ?? null), after: JSON.stringify(after[key] ?? null) }));
});
const counts = computed(() => Object.fromEntries(kinds.map(k => [k, assets.value.filter(a => a.kind === k).length])) as Record<StrategyPartKind, number>);
const strategyOptions = (kind: StrategyPartKind) => assets.value.filter(a => a.kind === kind)
  .map(a => ({ label: `${a.name} · ${a.strategy_id} · v${a.version} · ${a.lifecycle}`, value: `${a.strategy_id}@${a.version}` }));
function splitRef(value: string): StrategyRef | null {
  const pos = value.lastIndexOf("@");
  if (pos <= 0) return null;
  const strategy_id = value.slice(0, pos), version = Number(value.slice(pos + 1));
  return Number.isInteger(version) && version > 0 ? { strategy_id, version } : null;
}
function lifecycleLabel(value: string) {
  return ({ draft: "草稿", research: "研究中", backtest_validated: "回测验证", paper_validating: "模拟验证",
    pending_approval: "待审批", approved: "已批准", disabled: "已停用" } as Record<string, string>)[value] || value;
}
function refsFromForm() {
  return { selection: splitRef(form.selection), buy: splitRef(form.buy), sell: splitRef(form.sell), risk: splitRef(form.risk) };
}
async function loadAll() {
  loading.value = true; loadError.value = "";
  try {
    const [overview, strategyAssets, runs] = await Promise.all([fetchCombinationOverview(), fetchDomainStrategyAssets(), fetchCombinationStrategyRuns()]);
    assets.value = strategyAssets;
    combinations.value = overview.combinations.map((x: any) => ({
      strategy_id: x.strategy_id, name: x.name, description: x.description, version: x.version,
      lifecycle: x.lifecycle, digest: x.digest, snapshot: x.snapshot, created_at: x.created_at,
    }));
    paperRuns.value = runs;
    if (selectedId.value && !combinations.value.some(x => x.strategy_id === selectedId.value)) selectedId.value = "";
    if (!selectedId.value && combinations.value.length) selectedId.value = combinations.value[0].strategy_id;
    if (selectedId.value) { await loadVersions(selectedId.value); await loadSelectionPool(); }
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error);
  } finally { loading.value = false; }
}
async function migrateLegacyAssets() {
  try {
    const result = await importLegacyStrategyAssets();
    await loadAll();
    ElMessage.success(`旧策略资产迁移完成：新增 ${result.created}/${result.total} 项；未授予审批或模拟权限`);
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
}
async function refreshLifecycleDetail() {
  if (!selectedId.value || !activeVersion.value) {
    lifecycleEvents.value = []; lifecycleAudit.value = null; validationEvidence.value = [];
    return;
  }
  const id = selectedId.value, version = activeVersion.value;
  try {
    const [events, audit, evidence] = await Promise.all([
      fetchStrategyLifecycleEvents(id, version),
      fetchStrategyLifecycleAudit(id, version),
      fetchStrategyEvidence(id, version),
    ]);
    if (id === selectedId.value && version === activeVersion.value) {
      lifecycleEvents.value = events;
      lifecycleAudit.value = audit;
      validationEvidence.value = evidence;
    }
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : String(error));
  }
}

async function openPartEditor(kind: "buy" | "sell" | "risk") {
  const pinned = selectedRefs.value[kind];
  if (!pinned) return ElMessage.warning("当前组合版本未绑定该类策略，请先完成四类策略资产迁移并绑定");
  try {
    const history = await fetchStrategyVersions(pinned.strategy_id);
    partVersionHistory.value = history;
    const record = history.find(item => item.version === pinned.version);
    if (!record) throw new Error(`找不到组合绑定的${kind}策略版本 ${pinned.strategy_id}@${pinned.version}`);
    const definition = (record.snapshot?.definition || {}) as Record<string, any>;
    if ((kind === "buy" || kind === "sell") && !definition.legacy_rules_snapshot) throw new Error("当前策略资产不是可执行的旧策略规则迁移版本，暂不能在此编辑器中修改；请先迁移对应策略集资产。");
    if (kind === "risk" && (!definition.account || !definition.risk_rules)) throw new Error("当前风控资产缺少账户与风险规则快照，暂不能作为可执行风控策略编辑。");
    const rules = definition.legacy_rules_snapshot || {};
    const account = definition.account || {};
    const riskRules = definition.risk_rules || {};
    partKind.value = kind;
    partAssetSnapshot.value = definition;
    Object.assign(partForm, {
      strategy_id: pinned.strategy_id, name: assets.value.find(x=>x.strategy_id===pinned.strategy_id)?.name || pinned.strategy_id,
      description: assets.value.find(x=>x.strategy_id===pinned.strategy_id)?.description || "",
      reason: `基于组合绑定的${kind}策略v${pinned.version}创建新版本`,
      entry_style: rules.entry_style || "kdj_node", entry_phases: [...(rules.entry_phases || ["PRE","AT","POST"])],
      j_bottom: Number(rules.j_bottom ?? 25), vol_ratio_min: Number(rules.vol_ratio_min ?? 1.25),
      require_above_ma20: rules.require_above_ma20 !== false, require_stock_strong: rules.require_stock_strong !== false,
      j_top: Number(rules.j_top ?? 80), stop_loss_pct: Number(rules.stop_loss_pct ?? 0.015)*100,
      take_profit_pct: Number(rules.take_profit_pct ?? 0)*100, max_hold_bars: Number(rules.max_hold_bars ?? 24),
      green_mode: rules.green_mode || "state", exit_on_index_green: rules.exit_on_index_green || "all",
      require_break_prev_low: rules.require_break_prev_low !== false,
      max_trade_risk_pct: Number((riskRules.max_trade_risk_ratio ?? account.max_trade_risk_ratio ?? 0.02)*100),
      max_single_position_pct: Number((account.max_single_position_ratio ?? 0.15)*100),
      max_total_exposure_pct: Number((account.max_total_exposure ?? 0.6)*100),
      max_participation_pct: Number((account.max_participation ?? 0.05)*100),
      order_valid_minutes: Number(account.order_valid_minutes ?? 3), lot_size: Number(account.lot_size ?? 10),
    });
    partEditorVisible.value = true;
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
}
async function savePartStrategyAndBind() {
  if (!selectedVersion.value || !selectedCombo.value) return ElMessage.warning("请先选择组合版本");
  if (selectedVersion.value.version !== selectedCombo.value.version) return ElMessage.warning("只能从当前组合最新版本创建策略更新，避免基于旧版本覆盖");
  if (!partForm.name.trim() || !partForm.reason.trim()) return ElMessage.warning("策略名称和修改原因不能为空");
  if (partKind.value === "risk" && (partForm.max_trade_risk_pct <= 0 || partForm.max_trade_risk_pct > 2)) return ElMessage.warning("单笔风险必须大于0且不超过2%");
  if (partKind.value === "sell" && (partForm.stop_loss_pct <= 0 || partForm.stop_loss_pct > 2)) return ElMessage.warning("卖出止损阈值必须大于0且不超过2%");
  if (partKind.value === "buy" && !partForm.entry_phases.length) return ElMessage.warning("至少选择一个买入确认相位");
  partSaving.value = true;
  try {
    const latestAssets = await fetchDomainStrategyAssets();
    const latest = latestAssets.find(item => item.strategy_id === partForm.strategy_id && item.kind === partKind.value);
    const expectedParent = selectedRefs.value[partKind.value]?.version || 0;
    if ((latest?.version || 0) !== expectedParent) throw new Error("策略资产最新版本已变化，请刷新组合后再编辑");
    const definition = { ...partAssetSnapshot.value };
    const rules = { ...(definition.legacy_rules_snapshot || {}) };
    if (partKind.value === "buy") {
      Object.assign(rules, { entry_style: partForm.entry_style, entry_phases: [...partForm.entry_phases], j_bottom: partForm.j_bottom, vol_ratio_min: partForm.vol_ratio_min, require_above_ma20: partForm.require_above_ma20, require_stock_strong: partForm.require_stock_strong });
      definition.entry_rules = Object.fromEntries(["entry_style","entry_phases","j_bottom","vol_ratio_min","require_above_ma20","require_stock_strong"].map(key=>[key,(rules as any)[key]]));
    } else if (partKind.value === "sell") {
      Object.assign(rules, { j_top: partForm.j_top, stop_loss_pct: partForm.stop_loss_pct/100, take_profit_pct: partForm.take_profit_pct/100, max_hold_bars: partForm.max_hold_bars, green_mode: partForm.green_mode, exit_on_index_green: partForm.exit_on_index_green, require_break_prev_low: partForm.require_break_prev_low });
      definition.exit_rules = Object.fromEntries(["j_top","stop_loss_pct","take_profit_pct","max_hold_bars","green_mode","exit_on_index_green","require_break_prev_low"].map(key=>[key,(rules as any)[key]]));
    } else {
      const account = { ...(definition.account || {}) };
      Object.assign(account, { max_trade_risk_ratio: partForm.max_trade_risk_pct/100, max_single_position_ratio: partForm.max_single_position_pct/100, max_total_exposure: partForm.max_total_exposure_pct/100, max_participation: partForm.max_participation_pct/100, order_valid_minutes: partForm.order_valid_minutes, lot_size: partForm.lot_size });
      definition.account = account;
      definition.risk_rules = { ...(definition.risk_rules || {}), max_trade_risk_ratio: partForm.max_trade_risk_pct/100 };
    }
    if (partKind.value !== "risk") definition.legacy_rules_snapshot = rules;
    const refs = { ...selectedRefs.value, [partKind.value]: { strategy_id: partForm.strategy_id, version: expectedParent+1 } };
    const result = await createCombinationVersionWithPart(selectedId.value, {
      part: partKind.value, name: selectedCombo.value.name, description: selectedCombo.value.description || "",
      parent_version: selectedVersion.value.version, refs: refs as any,
      account: { initial_cash:Number(selectedAccount.value.initial_cash || 1000000), max_single_position_pct:partKind.value==="risk"?partForm.max_single_position_pct:Number(selectedAccount.value.max_single_position_pct || 15), max_total_exposure_pct:partKind.value==="risk"?partForm.max_total_exposure_pct:Number(selectedAccount.value.max_total_exposure_pct || 60), max_trade_loss_pct:partKind.value==="risk"?partForm.max_trade_risk_pct:Number(selectedAccount.value.max_trade_loss_pct || 2), max_drawdown_pct:partKind.value==="risk"?partForm.max_drawdown_pct:Number(selectedAccount.value.max_drawdown_pct || 8) },
      actor: "operator", reason: partForm.reason.trim(),
      strategy: { strategy_id: partForm.strategy_id, name: partForm.name.trim(), description: partForm.description.trim(), definition, parameters: {}, expected_parent_version: expectedParent },
    });
    partEditorVisible.value = false;
    activeVersion.value = result.combination.version;
    await loadAll(); await loadVersions(selectedId.value); await refreshLifecycleDetail();
    ElMessage.success(`已原子保存${kindMeta[partKind.value].label}v${result.strategy.version}并绑定组合v${result.combination.version}`);
  } catch(error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { partSaving.value = false; }
}

function openSelectionEditor() {
  const current = selectedSelectionDefinition.value;
  const filters = current.filters || {};
  const factors = current.factors || {};
  Object.assign(selectionForm, {
    strategy_id: selectedRefs.value.selection?.strategy_id || `selection_${Date.now().toString(36)}`,
    name: selectedSelectionAsset.value?.name || "",
    description: selectedSelectionAsset.value?.description || "",
    reason: selectedRefs.value.selection ? "基于当前组合绑定的选债策略创建新版本" : "在组合中心创建选债策略",
    timeframe: current.timeframe || "15m",
    min_amount: Number(filters.min_amount ?? 20000000), min_price: Number(filters.min_price ?? 90),
    max_price: Number(filters.max_price ?? 150), max_premium: Number(filters.max_premium ?? 30),
    min_history_days: Number(filters.min_history_days ?? 3), require_stock_linkage: filters.require_stock_linkage !== false,
    market_states: [...(current.market_states || ["bull","range"])],
    enabled_rules: selectionRuleDefinitions.filter(rule => factors[rule.key] !== false).map(rule=>rule.key),
    weights: {amount:0.2,relative_strength:0.2,support:0.15,momentum:0.15,volume:0.1,prior_2day:0.1,structure:0.1,...(current.ranking?.weights || {})},
  });
  selectionEditorVisible.value = true;
}
async function saveSelectionStrategyAndBind() {
  if (!selectionForm.name.trim()) return ElMessage.warning("请填写选债策略名称");
  if (selectionForm.min_price >= selectionForm.max_price) return ElMessage.warning("最低价格必须小于最高价格");
  if (!selectionForm.market_states.length) return ElMessage.warning("至少选择一种允许的市场状态");
  if (Math.abs(selectionWeightTotal.value-1)>0.0001) return ElMessage.warning("因子权重合计必须等于100%");
  if (!selectedVersion.value || !selectedCombo.value) return ElMessage.warning("请先选择一个已保存的组合版本");
  selectionSaving.value = true;
  try {
    const definition = {
      timeframe: selectionForm.timeframe, target_count: 10,
      universe:{market:"convertible_bonds",scope:"active_bond_pool"},
      filters:{min_amount:selectionForm.min_amount,min_price:selectionForm.min_price,max_price:selectionForm.max_price,
        max_premium:selectionForm.max_premium,min_history_days:selectionForm.min_history_days,
        require_stock_linkage:selectionForm.require_stock_linkage},
      factors:Object.fromEntries(selectionRuleDefinitions.map(rule=>[rule.key,selectionForm.enabled_rules.includes(rule.key)])),
      market_states:[...selectionForm.market_states],
      ranking:{weights:{...selectionForm.weights},score_mode:"weighted_evidence",explain_each_factor:true},
      exclusions:["stock_rebound_bond_lag","stale_quote","insufficient_liquidity","abnormal_premium"],
      source:"strategy_combination_center",
    };
    // Optimistic concurrency guard: do not branch from a stale pinned version.
    const latestAssets = await fetchDomainStrategyAssets();
    const latestSelection = latestAssets.find(item =>
      item.kind === "selection" && item.strategy_id === selectionForm.strategy_id
    );
    const pinnedVersion = selectedRefs.value.selection?.strategy_id === selectionForm.strategy_id
      ? Number(selectedRefs.value.selection.version) : 0;
    if ((latestSelection?.version || 0) !== pinnedVersion) {
      throw new Error(`选债策略版本已变化：组合绑定v${pinnedVersion || "无"}，当前最新v${latestSelection?.version || "不存在"}。请刷新组合后重新编辑，避免覆盖其他人的版本更新。`);
    }
    const account = {...selectedAccount.value};
    const next = await createCombinationVersionWithSelection(selectedId.value,{
      name:selectedCombo.value.name,description:selectedCombo.value.description || "",
      refs:{...selectedRefs.value,selection:{strategy_id:selectionForm.strategy_id,version:pinnedVersion+1}} as any,
      account:{
        initial_cash:Number(account.initial_cash || 1000000),
        max_single_position_pct:Number(account.max_single_position_pct || 15),
        max_total_exposure_pct:Number(account.max_total_exposure_pct || 60),
        max_trade_loss_pct:Number(account.max_trade_loss_pct || 2),
        max_drawdown_pct:Number(account.max_drawdown_pct || 8),
      },
      actor:"operator",reason:"更新组合绑定的选债策略版本："+selectionForm.reason.trim(),
      parent_version:selectedVersion.value.version,
      selection:{
        strategy_id:selectionForm.strategy_id, name:selectionForm.name.trim(),
        description:selectionForm.description.trim(), definition, parameters:definition.filters,
        expected_parent_version:pinnedVersion,
      },
    });
    selectionEditorVisible.value=false;
    activeVersion.value=next.combination.version;
    await loadAll();
    await loadVersions(selectedId.value);
    await loadSelectionPool();
    ElMessage.success(`选债策略 v${next.selection.version} 与组合 v${next.combination.version} 已在同一事务中保存并固定绑定`);
  } catch(error){
    const message = error instanceof Error ? error.message : String(error);
    ElMessage.error(message.includes("选债策略版本已变化") || message.includes("版本冲突") || message.includes("父版本")
      ? message : "原子保存未成功。若发生网络中断或响应超时，请先刷新核对策略与组合版本，再决定是否重试，避免重复提交。服务端事务内部失败会整体回滚。原因："+message);
  }
  finally{selectionSaving.value=false;}
}
async function loadSelectionPool() {
  if (!selectedId.value || !activeVersion.value) { selectionPool.value = { current: null, history: [], changes: [] }; return; }
  try { selectionPool.value = await fetchCombinationSelectionPool(selectedId.value, activeVersion.value); selectionReview.value = null; }
  catch (error) { selectionPool.value = { current: null, history: [], changes: [] }; ElMessage.error(error instanceof Error ? error.message : String(error)); }
}
async function runSelectionPool() {
  if (!selectedId.value || !activeVersion.value) return;
  if (!selectedRefs.value.selection) return ElMessage.warning("当前组合版本尚未绑定选债策略");
  selectionPoolBusy.value = true;
  try {
    const result = await runCombinationSelectionPool(selectedId.value, activeVersion.value);
    await loadSelectionPool();
    if (result.state === "ready" && result.selected_count === 10) ElMessage.success(`选债完成：${result.selected_count}/10只，快照已固定`);
    else ElMessage.warning(result.reason || `本次入选${result.selected_count}/10只，不能作为有效运行池`);
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { selectionPoolBusy.value = false; }
}
async function reviewSelectionPool(runId?: string) {
  const target = runId || selectionPool.value.current?.run_id;
  if (!selectedId.value || !target) return;
  selectionReviewBusy.value = true;
  try { selectionReview.value = await reviewCombinationSelectionRun(selectedId.value, target); }
  catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { selectionReviewBusy.value = false; }
}
function marketStateLabel(state: string) {
  return ({ bull: "上涨", range: "震荡", bear: "下跌", high_risk: "高风险" } as Record<string, string>)[state] || state;
}
function selectionWeightLabel(key: string) {
  return ({
    amount: "流动性", relative_strength: "相对强度", support: "支撑质量",
    momentum: "动量", volume: "量能", prior_2day: "前两日量价", structure: "波段结构",
  } as Record<string, string>)[key] || key;
}
function exclusionRuleLabel(rule: string) {
  return ({
    stock_rebound_bond_lag: "正股反弹但转债滞涨",
    stale_quote: "行情过期",
    insufficient_liquidity: "流动性不足",
    abnormal_premium: "溢价率异常",
  } as Record<string, string>)[rule] || rule;
}
function selectionScoreParts(parts?: Record<string, number>) {
  const labels: Record<string, string> = { liquidity:"流动性", opening_15m_strength:"开盘15分", stock_strength:"正股强度",
    stock_linkage_15m:"股债联动", bond_momentum:"债券动量", kdj_15m:"KDJ", second_bottom_15m:"二次探底",
    macd_acceleration_15m:"15分MACD", macd_5m:"5分MACD", volume:"量能", prior_2day_price_volume:"前两日量价",
    higher_high_higher_low:"波段结构" };
  return Object.entries(parts || {}).map(([key,value]) => `${labels[key] || key} ${Number(value).toFixed(1)}`).join("；");
}
async function runRiskReview() {
  if (!selectedVersion.value) return;
  riskReviewBusy.value = true;
  try {
    const result = await runCombinationRiskReview(selectedId.value, selectedVersion.value.version);
    riskReviewReport.value = result.report;
    await refreshLifecycleDetail();
    if (result.report.passed) ElMessage.success("风控预审通过，已登记当前组合版本的风控证据");
    else ElMessage.warning("风控预审未通过，请检查未通过项目");
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : String(error));
  } finally {
    riskReviewBusy.value = false;
  }
}
async function loadVersions(id: string) {
  versions.value = await fetchCombinationVersions(id);
  const latest = combinations.value.find(x => x.strategy_id === id)?.version || versions.value[0]?.version || 0;
  if (!versions.value.some(x => x.version === activeVersion.value)) activeVersion.value = latest;
}
function selectCombo(id: string) {
  selectedId.value = id; activeVersion.value = 0; detailTab.value = "overview"; void loadVersions(id).catch(e => ElMessage.error(String(e)));
}
function openCreate() {
  Object.assign(form, {
    strategy_id: `combo_${Date.now().toString(36)}`, name: "", description: "", reason: "创建策略组合",
    selection: "", buy: "", sell: "", risk: "", initial_cash: 1000000,
    max_single_position_pct: 15, max_total_exposure_pct: 60, max_trade_loss_pct: 2, max_drawdown_pct: 8,
  });
  editorVisible.value = true;
}
function openNewVersion() {
  if (!selectedVersion.value || !selectedCombo.value) return;
  const d: Record<string, any> = (selectedVersion.value.snapshot.definition || {}) as Record<string, any>;
  Object.assign(form, {
    strategy_id: selectedId.value, name: selectedCombo.value.name, description: selectedCombo.value.description || "",
    reason: "基于当前版本调整组合参数",
    selection: d.refs?.selection ? `${d.refs.selection.strategy_id}@${d.refs.selection.version}` : "",
    buy: d.refs?.buy ? `${d.refs.buy.strategy_id}@${d.refs.buy.version}` : "",
    sell: d.refs?.sell ? `${d.refs.sell.strategy_id}@${d.refs.sell.version}` : "",
    risk: d.refs?.risk ? `${d.refs.risk.strategy_id}@${d.refs.risk.version}` : "",
    initial_cash: d.account?.initial_cash ?? 1000000,
    max_single_position_pct: d.account?.max_single_position_pct ?? 15,
    max_total_exposure_pct: d.account?.max_total_exposure_pct ?? 60,
    max_trade_loss_pct: d.account?.max_trade_loss_pct ?? 2,
    max_drawdown_pct: d.account?.max_drawdown_pct ?? 8,
  });
  editorVisible.value = true;
}
async function saveCombination() {
  if (!form.name.trim()) return ElMessage.warning("请填写组合名称");
  const refs = refsFromForm();
  if (kinds.some(k => !refs[k])) return ElMessage.warning("必须分别绑定四类策略的精确版本");
  if (form.max_trade_loss_pct <= 0 || form.max_trade_loss_pct > 2) return ElMessage.warning("单笔风险上限必须大于0且不超过2%");
  saving.value = true;
  try {
    const payload = {
      name: form.name.trim(), description: form.description.trim(), refs: refs as Record<StrategyPartKind, StrategyRef>,
      account: { initial_cash: form.initial_cash, max_single_position_pct: form.max_single_position_pct,
        max_total_exposure_pct: form.max_total_exposure_pct, max_trade_loss_pct: form.max_trade_loss_pct,
        max_drawdown_pct: form.max_drawdown_pct },
      actor: "operator", reason: form.reason.trim(),
    };
    let saved: StrategyCombinationVersion;
    if (combinations.value.some(x => x.strategy_id === form.strategy_id)) {
      const latest = combinations.value.find(x => x.strategy_id === form.strategy_id)!;
      saved = await createCombinationVersion(form.strategy_id, { ...payload, parent_version: latest.version });
    } else {
      saved = await createCombination({ strategy_id: form.strategy_id, ...payload });
    }
    editorVisible.value = false; selectedId.value = form.strategy_id; activeVersion.value = saved.version;
    await loadAll();
    await refreshLifecycleDetail();
    ElMessage.success(`组合版本 v${saved.version} 已写入数据库`);
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { saving.value = false; }
}
async function changeLifecycle(target: string) {
  if (!selectedVersion.value) return;
  const reason = await ElMessageBox.prompt("请输入本次生命周期变更原因", "生命周期变更", {
    inputPlaceholder: "说明变更依据", inputValidator: value => !!value?.trim() || "原因不能为空",
  }).then(x => x.value).catch(() => "");
  if (!reason) return;
  const validEvidence = (kind: string) =>
    validationEvidence.value.find(item => item.evidence_kind === kind && item.status === "valid")?.evidence_id || "";
  const evidence: Record<string, string> = {};
  if (["backtest_validated", "paper_validating", "pending_approval", "approved"].includes(target)) {
    evidence.backtest_report_id = validEvidence("backtest");
    if (!evidence.backtest_report_id) return ElMessage.warning("当前组合版本缺少有效回测报告，不能推进生命周期");
  }
  if (["pending_approval", "approved"].includes(target)) {
    evidence.paper_report_id = validEvidence("paper");
    evidence.risk_review_id = validEvidence("risk_review");
    if (!evidence.paper_report_id || !evidence.risk_review_id) {
      return ElMessage.warning("申请审批前必须具备当前版本的模拟报告和风控审查证据");
    }
  }
  if (target === "approved") {
    const confirmed = await ElMessageBox.confirm("确认使用当前组合版本登记的回测、模拟和风控证据申请批准？", "审批确认", { type: "warning" })
      .then(() => true).catch(() => false);
    if (!confirmed) return;
  }
  lifecycleBusy.value = true;
  try {
    await transitionCombinationLifecycle(selectedId.value, selectedVersion.value.version, {
      target, actor: "operator", reason, evidence,
    });
    await loadAll(); await loadVersions(selectedId.value); await refreshLifecycleDetail();
    ElMessage.success("生命周期已由服务端更新");
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
  finally { lifecycleBusy.value = false; }
}
const allowedTargets = computed(() => {
  const state = selectedVersion.value?.lifecycle;
  const map: Record<string, string[]> = {
    draft: ["research", "disabled"], research: ["backtest_validated", "disabled"],
    backtest_validated: ["paper_validating", "disabled"],
    paper_validating: ["pending_approval", "research", "disabled"],
    pending_approval: ["approved", "research", "disabled"], approved: ["disabled"], disabled: ["research"],
  };
  return map[state || ""] || [];
});
const targetLabels: Record<string, string> = {
  research: "提交研究", backtest_validated: "回测验证", paper_validating: "模拟验证",
  pending_approval: "申请审批", approved: "批准", disabled: "停用",
};
async function createPaperRun() {
  if (!selectedVersion.value) return;
  const hasRiskEvidence = validationEvidence.value.some(x => x.evidence_kind === "risk_review" && x.status === "valid");
  if (!hasRiskEvidence) { ElMessage.warning("请先对当前组合版本执行并通过风控预审"); return; }
  if (selectionPool.value.current?.selected_count !== 10 || selectionPool.value.current?.state !== "ready") {
    ElMessage.warning("当前组合版本必须先生成状态为ready且恰好10只的选债快照"); return;
  }
  try {
    const result = await createCombinationStrategyRun({ combination_id: selectedId.value, combination_version: selectedVersion.value.version, initial_cash: Number(selectedAccount.value.initial_cash || 0), actor: "operator" });
    await loadAll();
    ElMessage.success("模拟运行实例已创建并准备完成：" + result.run_id + "；交易执行器仍未启动");
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
}
watch(() => [selectedId.value, activeVersion.value] as const, () => { detailTab.value = "overview"; riskReviewReport.value = null; void refreshLifecycleDetail(); void loadSelectionPool(); });
onMounted(() => { void loadAll(); });
</script>

<template>
  <div class="combination-page">
    <header class="page-head">
      <div><h2>策略组合中心</h2><p>以不可变版本固定绑定选债、买入、卖出和风控策略</p></div>
      <div class="head-actions">
        <el-tag type="success" effect="plain">真实 API · 数据库持久化</el-tag>
        <el-button @click="migrateLegacyAssets" :loading="loading">迁移六套旧策略</el-button><el-button @click="loadAll" :loading="loading">刷新</el-button>
        <el-button type="primary" @click="openCreate">新建组合</el-button>
      </div>
    </header>
    <WorkflowStageNav active="configure" />
    <el-card v-if="selectedVersion" shadow="never" class="workflow-readiness-card">
      <div class="readiness-head">
        <div><b>当前版本工作流状态</b><span>组合 {{ selectedId }} · v{{ selectedVersion.version }} · 不满足前置条件时不会放行下一阶段</span></div>
        <el-tag :type="workflowReadiness.every(item => item.ready) ? 'success' : 'warning'">
          {{ workflowReadiness.filter(item => item.ready).length }}/{{ workflowReadiness.length }} 阶段就绪
        </el-tag>
      </div>
      <div class="readiness-grid">
        <div v-for="(item,index) in workflowReadiness" :key="item.key" class="readiness-step">
          <div class="readiness-step-top">
            <span class="readiness-index">{{ index + 1 }}</span>
            <b>{{ item.label }}</b>
            <el-tag size="small" effect="plain" :type="item.ready ? 'success' : 'warning'">{{ item.ready ? "已满足" : "待完成" }}</el-tag>
          </div>
          <small>{{ item.detail }}</small>
        </div>
      </div>
      <p class="readiness-foot">“运行实例”仅表示已准备并绑定固定快照，不代表后台执行器已启动或允许真实交易。</p>
    </el-card>
    <el-alert v-if="loadError" type="error" :closable="false" :title="'加载失败：' + loadError" show-icon />
    <section class="metric-grid">
      <div class="metric"><span>策略资产</span><b>{{ assets.length }}</b></div>
      <div v-for="kind in kinds" :key="kind" class="metric"><span>{{ kindMeta[kind].label }}</span><b>{{ counts[kind] }}</b></div>
      <div class="metric"><span>组合数量</span><b>{{ combinations.length }}</b></div>
    </section>
    <section class="content-grid">
      <el-card shadow="never" class="list-card">
        <template #header><div class="card-head"><b>组合列表</b><el-tag>{{ combinations.length }} 个组合</el-tag></div></template>
        <el-input v-model="comboQuery" size="small" clearable placeholder="搜索组合名称、ID、版本或状态" class="combo-search" />
        <el-empty v-if="!combinations.length && !loading" description="暂无策略组合，请创建第一个组合" :image-size="80" />
        <el-empty v-if="combinations.length && !filteredCombinations.length" description="没有匹配的策略组合" :image-size="65" />
        <div v-for="item in filteredCombinations" :key="item.strategy_id" class="combo-row" :class="{active:item.strategy_id===selectedId}" @click="selectCombo(item.strategy_id)">
          <div class="combo-row-top"><b>{{ item.name }}</b><el-tag size="small">v{{ item.version }}</el-tag></div>
          <div class="muted">{{ item.strategy_id }}</div>
          <div class="combo-row-bottom"><span>{{ lifecycleLabel(item.lifecycle) }}</span><span>{{ item.created_at }}</span></div>
        </div>
      </el-card>
      <el-card shadow="never" class="detail-card">
        <template #header><div class="card-head"><b>组合版本详情</b><el-select v-if="versions.length" v-model="activeVersion" size="small" style="width:120px">
          <el-option v-for="v in versions" :key="v.version" :label="'v'+v.version" :value="v.version" />
        </el-select></div></template>
        <el-empty v-if="!selectedVersion" description="选择或创建一个组合以查看版本详情" :image-size="80" />
        <template v-else>
          <el-tabs v-model="detailTab" class="combination-detail-tabs" type="border-card">
            <el-tab-pane label="组合概览" name="overview">
          <div class="detail-title"><div><h3>{{ selectedCombo?.name || selectedId }}</h3><span class="muted">{{ selectedId }} · v{{ selectedVersion.version }} · {{ lifecycleLabel(selectedVersion.lifecycle) }}</span></div>
            <el-button size="small" @click="openNewVersion">基于此版本创建新版本</el-button></div>
          <div class="lifecycle-actions" style="margin:10px 0">
            <el-button size="small" @click="openPartEditor('buy')">编辑买入规则</el-button>
            <el-button size="small" @click="openPartEditor('sell')">编辑卖出规则</el-button>
            <el-button size="small" @click="openPartEditor('risk')">编辑风控规则</el-button>
          </div>
          <div class="binding-grid">
            <StrategyBindingCard
              v-for="kind in kinds"
              :key="kind"
              :label="kindMeta[kind].label"
              :strategy-id="selectedRefs[kind]?.strategy_id"
              :version="selectedRefs[kind]?.version"
              :help="kindMeta[kind].help"
            />
          </div>
            </el-tab-pane>
            <el-tab-pane label="选债结果" name="selection">
          <section class="selection-panel">
            <div class="selection-panel-head">
              <div><h4>组合选债池</h4><p class="muted">当前组合版本绑定的选债策略、规则和独立快照；结果只属于 {{ selectedId }} · v{{ selectedVersion.version }}</p></div>
              <div class="selection-panel-actions">
                <el-button size="small" @click="openSelectionEditor">{{ selectedRefs.selection ? "编辑选债规则并生成新版本" : "创建并绑定选债策略" }}</el-button>
                <el-tag v-if="selectionPool.current" :type="selectionPool.current.selected_count===10 ? 'success' : 'warning'">入选 {{ selectionPool.current.selected_count }}/10</el-tag>
                <el-button size="small" @click="loadSelectionPool">刷新快照</el-button>
                <el-button size="small" type="primary" :loading="selectionPoolBusy" :disabled="!selectedRefs.selection" @click="runSelectionPool">按当前版本运行选债</el-button>
              </div>
            </div>
            <el-alert v-if="!selectedRefs.selection" type="warning" :closable="false" title="当前组合版本没有绑定选债策略。请创建新组合版本并绑定精确的选债策略版本。" />
            <template v-else>
              <div class="selection-rule-summary">
                <div><span>选债策略</span><b>{{ selectedSelectionAsset?.name || selectedRefs.selection.strategy_id }}</b><small>{{ selectedRefs.selection.strategy_id }} · v{{ selectedRefs.selection.version }}</small></div>
                <div><span>目标数量</span><b>{{ selectedSelectionDefinition.target_count || 10 }} 只</b><small>有效运行要求恰好10只</small></div>
                <div><span>周期</span><b>{{ selectedSelectionDefinition.timeframe || "15m" }}</b><small>规则版本由组合绑定固定</small></div>
                <div><span>启用因子</span><b>{{ Object.values(selectedSelectionDefinition.factors || {}).filter(Boolean).length }} 项</b><small>过滤条件、市场状态和权重来自固定版本</small></div>
              </div>
              <el-collapse>
                <el-collapse-item title="查看选债规则详情" name="rules">
                  <el-descriptions :column="2" border size="small" class="selection-rule-descriptions">
                    <el-descriptions-item label="最低成交额">{{ Number(selectedSelectionDefinition.filters?.min_amount ?? 0).toLocaleString() }}</el-descriptions-item>
                    <el-descriptions-item label="价格区间">{{ selectedSelectionDefinition.filters?.min_price ?? "—" }} ～ {{ selectedSelectionDefinition.filters?.max_price ?? "—" }}</el-descriptions-item>
                    <el-descriptions-item label="最高溢价率">{{ selectedSelectionDefinition.filters?.max_premium ?? "—" }}%</el-descriptions-item>
                    <el-descriptions-item label="最少历史天数">{{ selectedSelectionDefinition.filters?.min_history_days ?? "—" }} 天</el-descriptions-item>
                    <el-descriptions-item label="正股联动">{{ selectedSelectionDefinition.filters?.require_stock_linkage === false ? "不启用" : "启用" }}</el-descriptions-item>
                    <el-descriptions-item label="计算周期">{{ selectedSelectionDefinition.timeframe || "—" }}</el-descriptions-item>
                    <el-descriptions-item label="允许市场状态" :span="2">
                      <el-tag v-for="state in (selectedSelectionDefinition.market_states || [])" :key="state" size="small" effect="plain" class="rule-tag">
                        {{ marketStateLabel(state) }}
                      </el-tag>
                    </el-descriptions-item>
                    <el-descriptions-item label="启用因子" :span="2">
                      <el-tag v-for="rule in selectionRuleDefinitions.filter(item => selectedSelectionDefinition.factors?.[item.key])" :key="rule.key" size="small" type="success" effect="plain" class="rule-tag">{{ rule.label }}</el-tag>
                    </el-descriptions-item>
                    <el-descriptions-item label="因子权重" :span="2">
                      <span v-for="(weight,key) in (selectedSelectionDefinition.ranking?.weights || {})" :key="key" class="weight-item">{{ selectionWeightLabel(String(key)) }} {{ (Number(weight)*100).toFixed(0) }}%</span>
                    </el-descriptions-item>
                    <el-descriptions-item label="硬过滤/排除条件" :span="2">
                      <el-tag v-for="rule in (selectedSelectionDefinition.exclusions || [])" :key="rule" size="small" type="warning" effect="plain" class="rule-tag">{{ exclusionRuleLabel(rule) }}</el-tag>
                    </el-descriptions-item>
                  </el-descriptions>
                </el-collapse-item>
              </el-collapse>
              <div v-if="selectionPool.current" class="selection-pool-summary">
                <span>候选 {{ selectionPool.current.candidate_count }}</span><span>排除 {{ selectionPool.current.excluded_count }}</span>
                <span>市场状态 {{ selectionPool.current.market_state }}</span><span>规则版本 {{ selectionPool.current.rule_version }}</span>
                <span>快照 {{ selectionPool.current.run_id }}</span>
                <el-button link type="primary" :loading="selectionReviewBusy" @click="reviewSelectionPool()">复盘1/3/5日表现</el-button>
              </div>
              <el-alert v-if="selectionPool.current && selectionPool.current.selected_count!==10" type="warning" :closable="false"
                :title="`当前只选出 ${selectionPool.current.selected_count}/10 只，不能创建有效运行池；请检查候选数量、过滤条件和市场状态限制。`" />
              <SelectionResultTabs :items="selectionPoolItems" :format-score-parts="selectionScoreParts" />

              <h5>历史选债快照</h5>
              <el-table :data="selectionPool.history" size="small" max-height="220">
                <el-table-column prop="created_at" label="运行时间" min-width="155"/><el-table-column prop="as_of" label="行情时点" min-width="155"/>
                <el-table-column prop="combination_version" label="组合版本" width="85"/><el-table-column prop="selection_version" label="选债版本" width="85"/>
                <el-table-column prop="candidate_count" label="候选" width="70"/><el-table-column prop="excluded_count" label="排除" width="70"/>
                <el-table-column label="入选" width="75"><template #default="{row}">{{ row.selected_count }}/10</template></el-table-column>
                <el-table-column prop="state" label="状态" width="100"/>
                <el-table-column label="操作" width="85"><template #default="{row}"><el-button link type="primary" @click="reviewSelectionPool(row.run_id)">复盘</el-button></template></el-table-column>
              </el-table>
              <h5>名单变化记录</h5>
              <el-table :data="selectionPool.changes" size="small" max-height="180">
                <el-table-column prop="created_at" label="变更时间" min-width="155"/><el-table-column prop="code" label="债券" width="100"/>
                <el-table-column prop="change_type" label="变化" width="100"/><el-table-column prop="previous_rank" label="原排名" width="80"/>
                <el-table-column prop="new_rank" label="新排名" width="80"/><el-table-column prop="reason" label="原因" min-width="200"/>
              </el-table>
              <template v-if="selectionReview">
                <h5>入选结果后续表现</h5>
                <div class="selection-pool-summary"><el-tag v-for="h in ['1d','3d','5d']" :key="h" type="info">
                  {{ h }}：{{ selectionReview.selected_performance_summary?.[h]?.average_close_return_pct ?? "待观察" }}%（样本 {{ selectionReview.selected_performance_summary?.[h]?.sample_count || 0 }}）
                </el-tag></div>
                <el-table :data="selectedSelectionReviewRows" size="small">
                  <el-table-column prop="code" label="代码" width="100"/><el-table-column prop="rank" label="排名" width="70"/>
                  <el-table-column label="1日收益" width="100"><template #default="{row}">{{ row.forward_performance?.horizons?.['1d']?.close_return_pct ?? "待观察" }}</template></el-table-column>
                  <el-table-column label="3日收益" width="100"><template #default="{row}">{{ row.forward_performance?.horizons?.['3d']?.close_return_pct ?? "待观察" }}</template></el-table-column>
                  <el-table-column label="5日收益" width="100"><template #default="{row}">{{ row.forward_performance?.horizons?.['5d']?.close_return_pct ?? "待观察" }}</template></el-table-column>
                </el-table>
                <p class="muted">{{ selectionReview.performance_basis }}</p>
              </template>
            </template>
          </section>
            </el-tab-pane>
            <el-tab-pane label="风险与版本" name="risk">
          <h4>账户与风险约束</h4>
          <div class="risk-grid">
            <div><span>初始资金</span><b>{{ (selectedAccount.initial_cash || 0).toLocaleString() }}</b></div>
            <div><span>单债仓位上限</span><b>{{ selectedAccount.max_single_position_pct }}%</b></div>
            <div><span>总仓位上限</span><b>{{ selectedAccount.max_total_exposure_pct }}%</b></div>
            <div><span>单笔风险上限</span><b>{{ selectedAccount.max_trade_loss_pct }}%</b></div>
            <div><span>组合回撤上限</span><b>{{ selectedAccount.max_drawdown_pct }}%</b></div>
          </div>
          <div class="version-meta"><span>父版本：{{ selectedVersion.snapshot.parent_version ?? "无" }}</span><span>SHA-256：<code>{{ selectedVersion.digest }}</code></span></div>
          <h4>版本差异</h4>
          <el-table v-if="versionDiff.length" :data="versionDiff" size="small" max-height="220">
            <el-table-column prop="field" label="字段" width="150"/>
            <el-table-column prop="before" label="父版本值" min-width="180"/>
            <el-table-column prop="after" label="当前版本值" min-width="180"/>
          </el-table>
          <el-empty v-else description="当前为初始版本或与父版本配置相同" :image-size="45"/>
            </el-tab-pane>
            <el-tab-pane label="审批与证据" name="lifecycle">
          <h4>生命周期管理</h4>
          <div class="version-meta">
            <el-tag :type="lifecycleAudit?.consistent ? 'success' : 'danger'" effect="plain">审计链{{ lifecycleAudit?.consistent ? '一致' : '待检查' }}</el-tag>
            <span>事件数：{{ lifecycleAudit?.event_count ?? 0 }}</span>
            <span>有效证据：{{ validationEvidence.filter(x=>x.status==='valid').length }}</span>
          </div>
          <div class="lifecycle-actions">
            <el-button v-for="target in allowedTargets" :key="target" size="small" :loading="lifecycleBusy" @click="changeLifecycle(target)">{{ targetLabels[target] }}</el-button>
          </div>
          <el-alert v-if="selectedVersion.lifecycle==='pending_approval'" type="warning" :closable="false" title="批准必须提交当前版本真实登记的回测、模拟和风控审查证据ID；服务端会再次校验证据归属与状态。" />
          <h4>验证证据</h4>
          <div class="lifecycle-actions">
            <el-button size="small" :loading="riskReviewBusy" @click="runRiskReview">执行服务端风控预审</el-button>
            <span class="muted">回测与模拟证据必须由对应真实运行报告产生，不能手工伪造</span>
          </div>
          <el-table v-if="validationEvidence.length" :data="validationEvidence" size="small">
            <el-table-column prop="evidence_kind" label="类型" width="110"/>
            <el-table-column prop="evidence_id" label="证据ID" min-width="220"/>
            <el-table-column prop="status" label="状态" width="90"/>
            <el-table-column prop="source_type" label="来源" min-width="150"/>
          </el-table>
          <el-alert v-if="riskReviewReport && !riskReviewReport.passed" type="error" :closable="false" title="风控预审未通过">
            <ul><li v-for="check in failedRiskChecks" :key="check.check">{{ check.check }}：{{ check.detail || check.value }}</li></ul>
          </el-alert>
          <h4>生命周期事件时间线</h4>
          <el-timeline v-if="lifecycleEvents.length">
            <el-timeline-item v-for="(event,index) in lifecycleEvents" :key="index" :timestamp="event.created_at" placement="top">
              <b>{{ lifecycleLabel(event.to_status) }}</b><p>{{ event.actor }} · {{ event.reason }}</p>
            </el-timeline-item>
          </el-timeline>
          <el-empty v-else description="暂无生命周期事件" :image-size="55"/>
            </el-tab-pane>
            <el-tab-pane label="模拟运行实例" name="runs">
          <h4>模拟账户</h4>
          <div class="lifecycle-actions">
            <el-button size="small" type="primary" :disabled="!(['paper_validating','approved'].includes(selectedVersion.lifecycle) && validationEvidence.some(x=>x.evidence_kind==='risk_review' && x.status==='valid') && selectionPool.current?.selected_count===10 && selectionPool.current?.state==='ready')" @click="createPaperRun">风控通过后创建并准备运行实例</el-button>
            <span class="muted">必须通过当前版本风控预审并固定10只标的；创建后初始化独立账本和不可变运行清单，不会启动交易执行器。</span>
          </div>
          <el-alert type="warning" :closable="false" show-icon
            title="运行实例使用独立账本和固定10只标的清单；后台自动执行循环尚未接通，启动请求会经过失败关闭门禁。"/>
          <el-table :data="paperRuns.filter(r=>r.combination_id===selectedId)" size="small" v-if="paperRuns.some(r=>r.combination_id===selectedId)">
            <el-table-column prop="run_id" label="运行实例" min-width="180"/>
            <el-table-column prop="combination_version" label="组合版本" width="90"/>
            <el-table-column prop="selection_run_id" label="固定选债快照" min-width="180">
              <template #default="{row}"><span>{{ row.selection_run_id || "旧版组合/未固定" }}</span></template>
            </el-table-column>
            <el-table-column prop="account_id" label="独立账户ID" min-width="160"/>
            <el-table-column prop="state" label="实例状态" width="100"/>
            <el-table-column label="独立账本" width="110">
              <template #default="{row}">
                <el-tag :type="row.ledger_ready ? 'success' : 'danger'" effect="plain">
                  {{ row.ledger_ready ? "已初始化" : "未初始化" }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="initial_cash" label="初始资金" width="120"/>
            <el-table-column label="执行状态" width="120">
              <template #default="{row}">
                <el-tag :type="row.execution_connected ? 'success' : 'warning'" effect="plain">
                  {{ row.execution_connected ? "执行已连接" : "未连接·禁止启动" }}
                </el-tag>
              </template>
            </el-table-column>
          </el-table>
            </el-tab-pane>
          </el-tabs>
        </template>
      </el-card>
    </section>
    <el-dialog v-model="editorVisible" title="创建 / 更新策略组合版本" width="min(900px,94vw)" top="4vh" destroy-on-close>
      <el-form label-position="top">
        <div class="form-grid">
          <el-form-item label="组合ID"><el-input v-model="form.strategy_id" :disabled="combinations.some(x=>x.strategy_id===form.strategy_id)"/></el-form-item>
          <el-form-item label="组合名称"><el-input v-model="form.name" maxlength="80"/></el-form-item>
        </div>
        <el-form-item label="组合说明"><el-input v-model="form.description" type="textarea" :rows="2"/></el-form-item>
        <el-divider content-position="left">四类策略精确版本绑定</el-divider>
        <div v-for="kind in kinds" :key="kind" class="bind-form-card">
          <div><b>{{ kindMeta[kind].label }}</b><p>{{ kindMeta[kind].help }}</p></div>
          <el-select v-model="form[kind]" filterable clearable style="width:100%" :placeholder="'选择'+kindMeta[kind].label">
            <el-option v-for="option in strategyOptions(kind)" :key="option.value" :label="option.label" :value="option.value"/>
          </el-select>
          <el-alert v-if="!strategyOptions(kind).length" type="warning" :closable="false" :title="'当前没有'+kindMeta[kind].label+'领域策略资产，请先迁移/创建该类策略'"/>
        </div>
        <el-divider content-position="left">模拟账户与风控参数</el-divider>
        <div class="form-grid three">
          <el-form-item label="初始资金"><el-input-number v-model="form.initial_cash" :min="1000" :max="100000000" :step="100000"/></el-form-item>
          <el-form-item label="单债仓位上限(%)"><el-input-number v-model="form.max_single_position_pct" :min="1" :max="100"/></el-form-item>
          <el-form-item label="总仓位上限(%)"><el-input-number v-model="form.max_total_exposure_pct" :min="1" :max="100"/></el-form-item>
          <el-form-item label="单笔风险上限(%)"><el-input-number v-model="form.max_trade_loss_pct" :min="0.1" :max="2" :step="0.1"/></el-form-item>
          <el-form-item label="组合回撤上限(%)"><el-input-number v-model="form.max_drawdown_pct" :min="1" :max="30"/></el-form-item>
        </div>
        <el-form-item label="修改原因"><el-input v-model="form.reason" maxlength="240"/></el-form-item>
      </el-form>
      <template #footer><el-button @click="editorVisible=false">取消</el-button><el-button type="primary" :loading="saving" @click="saveCombination">保存并生成不可变版本</el-button></template>
    </el-dialog>

    <el-dialog v-model="partEditorVisible" :title="`编辑${kindMeta[partKind].label}并更新组合版本`" width="min(900px,94vw)" top="4vh" destroy-on-close>
      <el-alert type="info" :closable="false" title="保存将同时创建不可变策略版本和新的组合版本，二者在同一数据库事务中提交；旧版本不覆盖。参数只修改对应策略部分。" />
      <el-form label-position="top" class="selection-editor-form">
        <div class="form-grid">
          <el-form-item label="策略ID"><el-input v-model="partForm.strategy_id" disabled /></el-form-item>
          <el-form-item label="策略名称"><el-input v-model="partForm.name" maxlength="80" /></el-form-item>
        </div>
        <el-form-item label="策略说明"><el-input v-model="partForm.description" type="textarea" :rows="2" /></el-form-item>
        <el-divider content-position="left">该策略资产版本历史（只读）</el-divider>
        <el-table :data="partVersionHistory" size="small" max-height="160">
          <el-table-column prop="version" label="版本" width="70"/>
          <el-table-column prop="lifecycle" label="生命周期" width="120"/>
          <el-table-column prop="created_at" label="创建时间" min-width="155"/>
          <el-table-column prop="digest" label="版本摘要" min-width="220"/>
        </el-table>
        <template v-if="partKind==='buy'">
          <el-divider content-position="left">入场与确认条件</el-divider>
          <div class="form-grid three">
            <el-form-item label="入场模式"><el-select v-model="partForm.entry_style"><el-option label="KDJ节点" value="kdj_node"/><el-option label="急跌反弹" value="panic_rebound"/><el-option label="均线突破" value="ma_breakout"/><el-option label="相对强度" value="relative_strength"/><el-option label="日内习惯" value="intraday_habit"/><el-option label="成长同步" value="growth_sync"/></el-select></el-form-item>
            <el-form-item label="KDJ J值底部阈值"><el-input-number v-model="partForm.j_bottom" :min="5" :max="60" /></el-form-item>
            <el-form-item label="量比确认下限"><el-input-number v-model="partForm.vol_ratio_min" :min="1" :max="5" :step="0.05" :precision="2"/></el-form-item>
          </div>
          <el-form-item label="允许入场相位"><el-checkbox-group v-model="partForm.entry_phases"><el-checkbox label="PRE">节点前</el-checkbox><el-checkbox label="AT">节点当根</el-checkbox><el-checkbox label="POST">节点后</el-checkbox></el-checkbox-group></el-form-item>
          <el-form-item label="趋势确认"><el-checkbox v-model="partForm.require_above_ma20">要求站上MA20</el-checkbox><el-checkbox v-model="partForm.require_stock_strong">要求正股走强</el-checkbox></el-form-item>
        </template>
        <template v-else-if="partKind==='sell'">
          <el-divider content-position="left">退出、止损与利润保护</el-divider>
          <div class="form-grid three">
            <el-form-item label="KDJ J值顶部阈值"><el-input-number v-model="partForm.j_top" :min="50" :max="120"/></el-form-item>
            <el-form-item label="止损阈值(%)"><el-input-number v-model="partForm.stop_loss_pct" :min="0.1" :max="2" :step="0.1"/></el-form-item>
            <el-form-item label="止盈阈值(%，0=关闭)"><el-input-number v-model="partForm.take_profit_pct" :min="0" :max="50" :step="0.5"/></el-form-item>
            <el-form-item label="最长持有(5分钟Bar)"><el-input-number v-model="partForm.max_hold_bars" :min="1" :max="96"/></el-form-item>
            <el-form-item label="MACD绿柱判定"><el-select v-model="partForm.green_mode"><el-option label="绿柱状态" value="state"/><el-option label="红转绿" value="cross"/></el-select></el-form-item>
            <el-form-item label="创业板转绿处理"><el-select v-model="partForm.exit_on_index_green"><el-option label="全部退出" value="all"/><el-option label="减半" value="half"/><el-option label="忽略" value="off"/></el-select></el-form-item>
          </div>
          <el-checkbox v-model="partForm.require_break_prev_low">跌破前一根5分钟低点才确认退出</el-checkbox>
        </template>
        <template v-else>
          <el-divider content-position="left">账户、仓位与成交风险</el-divider>
          <div class="form-grid three">
            <el-form-item label="单笔风险上限(%)"><el-input-number v-model="partForm.max_trade_risk_pct" :min="0.1" :max="2" :step="0.1"/></el-form-item>
            <el-form-item label="单债仓位上限(%)"><el-input-number v-model="partForm.max_single_position_pct" :min="1" :max="100"/></el-form-item>
            <el-form-item label="总仓位上限(%)"><el-input-number v-model="partForm.max_total_exposure_pct" :min="1" :max="100"/></el-form-item>
            <el-form-item label="组合最大回撤(%)"><el-input-number v-model="partForm.max_drawdown_pct" :min="1" :max="30" :step="0.5"/></el-form-item>
            <el-form-item label="最大成交参与率(%)"><el-input-number v-model="partForm.max_participation_pct" :min="0.1" :max="30" :step="0.5"/></el-form-item>
            <el-form-item label="委托有效分钟"><el-input-number v-model="partForm.order_valid_minutes" :min="1" :max="30"/></el-form-item>
            <el-form-item label="最小交易单位"><el-input-number v-model="partForm.lot_size" :min="10" :max="1000" :step="10"/></el-form-item>
          </div>
        </template>
        <el-form-item label="版本修改原因"><el-input v-model="partForm.reason" maxlength="240"/></el-form-item>
      </el-form>
      <template #footer><el-button @click="partEditorVisible=false">取消</el-button><el-button type="primary" :loading="partSaving" @click="savePartStrategyAndBind">原子保存策略并更新组合版本</el-button></template>
    </el-dialog>

    <el-dialog v-model="selectionEditorVisible" title="选债策略规则与版本" width="min(920px,94vw)" top="3vh" destroy-on-close>
      <el-alert type="info" :closable="false" title="保存会创建不可变选债策略版本，并自动创建一个新的组合版本绑定它；旧组合版本和旧选债快照不会被覆盖。" />
      <el-form label-position="top" class="selection-editor-form">
        <div class="form-grid">
          <el-form-item label="策略ID"><el-input v-model="selectionForm.strategy_id" :disabled="!!selectedRefs.selection"/></el-form-item>
          <el-form-item label="策略名称"><el-input v-model="selectionForm.name" maxlength="80"/></el-form-item>
        </div>
        <el-form-item label="策略说明"><el-input v-model="selectionForm.description" type="textarea" :rows="2"/></el-form-item>
        <div class="form-grid three">
          <el-form-item label="计算周期"><el-select v-model="selectionForm.timeframe"><el-option label="5分钟" value="5m"/><el-option label="15分钟" value="15m"/><el-option label="30分钟" value="30m"/></el-select></el-form-item>
          <el-form-item label="最低成交额"><el-input-number v-model="selectionForm.min_amount" :min="0" :step="5000000"/></el-form-item>
          <el-form-item label="最低价格"><el-input-number v-model="selectionForm.min_price" :min="1" :precision="2"/></el-form-item>
          <el-form-item label="最高价格"><el-input-number v-model="selectionForm.max_price" :min="1" :precision="2"/></el-form-item>
          <el-form-item label="最高溢价率(%)"><el-input-number v-model="selectionForm.max_premium" :min="0" :max="200" :precision="1"/></el-form-item>
          <el-form-item label="最少历史天数"><el-input-number v-model="selectionForm.min_history_days" :min="1" :max="60"/></el-form-item>
        </div>
        <el-form-item label="市场状态准入"><el-checkbox-group v-model="selectionForm.market_states">
          <el-checkbox label="bull">上涨</el-checkbox><el-checkbox label="range">震荡</el-checkbox>
          <el-checkbox label="bear">下跌</el-checkbox><el-checkbox label="high_risk">高风险</el-checkbox>
        </el-checkbox-group></el-form-item>
        <el-form-item label="正股联动过滤"><el-switch v-model="selectionForm.require_stock_linkage"/><span class="muted">排除正股走弱、转债滞涨或股债明显背离的标的</span></el-form-item>
        <el-divider content-position="left">选债因子</el-divider>
        <div class="selection-factor-grid">
          <div v-for="rule in selectionRuleDefinitions" :key="rule.key" class="selection-factor">
            <el-checkbox :label="rule.key" v-model="selectionForm.enabled_rules">{{ rule.label }}</el-checkbox>
            <p>{{ rule.desc }}</p>
          </div>
        </div>
        <el-divider content-position="left">综合评分权重（合计100%）</el-divider>
        <div class="form-grid three">
          <el-form-item label="流动性"><el-input-number v-model="selectionForm.weights.amount" :min="0" :max="1" :step="0.05" :precision="2"/></el-form-item>
          <el-form-item label="相对强度"><el-input-number v-model="selectionForm.weights.relative_strength" :min="0" :max="1" :step="0.05" :precision="2"/></el-form-item>
          <el-form-item label="支撑质量"><el-input-number v-model="selectionForm.weights.support" :min="0" :max="1" :step="0.05" :precision="2"/></el-form-item>
          <el-form-item label="动量"><el-input-number v-model="selectionForm.weights.momentum" :min="0" :max="1" :step="0.05" :precision="2"/></el-form-item>
          <el-form-item label="量能"><el-input-number v-model="selectionForm.weights.volume" :min="0" :max="1" :step="0.05" :precision="2"/></el-form-item>
          <el-form-item label="前两日量价"><el-input-number v-model="selectionForm.weights.prior_2day" :min="0" :max="1" :step="0.05" :precision="2"/></el-form-item>
          <el-form-item label="结构"><el-input-number v-model="selectionForm.weights.structure" :min="0" :max="1" :step="0.05" :precision="2"/></el-form-item>
        </div>
        <div class="selection-weight-total" :class="{invalid:Math.abs(selectionWeightTotal-1)>0.0001}">当前权重合计：{{ (selectionWeightTotal*100).toFixed(1) }}%</div>
        <el-form-item label="版本修改原因"><el-input v-model="selectionForm.reason" maxlength="240"/></el-form-item>
      </el-form>
      <template #footer><el-button @click="selectionEditorVisible=false">取消</el-button>
        <el-button type="primary" :loading="selectionSaving" :disabled="Math.abs(selectionWeightTotal-1)>0.0001" @click="saveSelectionStrategyAndBind">保存策略并更新组合版本</el-button></template>
    </el-dialog>
  </div>
</template>

<style scoped>
.workflow-readiness-card { margin-bottom: 14px; }
.readiness-head { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:12px; }
.readiness-head > div { display:flex; flex-direction:column; gap:4px; min-width:0; }
.readiness-head span,.readiness-step small,.readiness-foot { color:var(--el-text-color-secondary); font-size:12px; }
.readiness-grid { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:10px; }
.readiness-step { min-width:0; padding:11px; border:1px solid var(--el-border-color-lighter); border-radius:8px; background:var(--el-fill-color-lighter); }
.readiness-step-top { display:flex; align-items:center; gap:7px; margin-bottom:7px; }
.readiness-step-top b { flex:1; min-width:0; font-size:13px; }
.readiness-index { display:inline-flex; align-items:center; justify-content:center; width:20px; height:20px; flex:0 0 20px; border-radius:50%; background:var(--el-color-primary-light-9); color:var(--el-color-primary); font-size:11px; }
.readiness-step small { display:block; line-height:1.5; }
.readiness-foot { margin:10px 0 0; }
@media (max-width: 1100px) { .readiness-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media (max-width: 640px) { .readiness-head { align-items:flex-start; flex-direction:column; } .readiness-grid { grid-template-columns:1fr; } }
.combination-detail-tabs{min-width:0}
.combination-detail-tabs :deep(.el-tabs__content){padding:16px;min-width:0}
.combination-detail-tabs :deep(.el-tab-pane){min-width:0}
.selection-factor-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.selection-factor{padding:10px;border:1px solid var(--el-border-color-lighter);border-radius:6px}
.selection-factor p{margin:6px 0 0 24px;color:var(--el-text-color-secondary);font-size:12px}
.selection-weight-total{padding:8px 12px;margin-bottom:12px;border-radius:6px;background:var(--el-fill-color-light);font-weight:600}
.selection-weight-total.invalid{color:var(--el-color-danger)}
.selection-editor-form .form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.selection-editor-form .form-grid.three{grid-template-columns:repeat(3,minmax(0,1fr))}
.reason-tag{margin:2px 4px 2px 0}.selection-result-tabs{margin-top:12px}.selection-rule-descriptions{margin-top:10px}.rule-tag{margin:2px 5px 2px 0}.weight-item{display:inline-block;margin:2px 10px 2px 0;color:var(--el-text-color-secondary);font-size:12px}
.selection-panel{margin:18px 0 24px;padding:16px;border:1px solid var(--el-border-color);border-radius:8px;background:var(--el-bg-color)}
.selection-panel-head{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}.selection-panel-head h4{margin:0 0 5px}
.selection-panel-actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.selection-rule-summary{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:14px 0}
.selection-rule-summary>div{display:flex;flex-direction:column;gap:5px;padding:10px;background:var(--el-fill-color-light);border-radius:6px;min-width:0}
.selection-rule-summary span,.selection-rule-summary small{color:var(--el-text-color-secondary)}.selection-rule-summary b{overflow-wrap:anywhere}
.selection-pool-summary{display:flex;flex-wrap:wrap;align-items:center;gap:14px;margin:12px 0;color:var(--el-text-color-secondary);font-size:13px}
.selection-panel h5{margin:18px 0 8px}
@media(max-width:900px){.selection-rule-summary{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:560px){.selection-rule-summary{grid-template-columns:1fr}}
.combination-page{display:flex;flex-direction:column;gap:14px;min-width:0}.page-head,.card-head,.detail-title,.combo-row-top,.combo-row-bottom{display:flex;align-items:center;justify-content:space-between;gap:12px}.page-head h2{margin:0 0 5px;font-size:20px}.page-head p,.muted{margin:0;color:var(--el-text-color-secondary);font-size:12px}.head-actions{display:flex;align-items:center;flex-wrap:wrap;gap:8px}.metric-grid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px}.metric,.binding-card,.risk-grid>div{min-width:0;padding:12px;border:1px solid var(--el-border-color-lighter);border-radius:8px;background:var(--el-bg-color)}.metric span,.risk-grid span{display:block;color:var(--el-text-color-secondary);font-size:12px}.metric b{display:block;margin-top:6px;font-size:22px}.content-grid{display:grid;grid-template-columns:minmax(240px,.8fr) minmax(0,2fr);gap:12px;align-items:start}.list-card,.detail-card{min-width:0}.combo-search{margin-bottom:12px}.list-card{position:sticky;top:12px;align-self:start}.combo-row{padding:12px;border:1px solid var(--el-border-color-lighter);border-radius:7px;margin-bottom:8px;cursor:pointer}.combo-row.active{border-color:var(--el-color-primary);background:var(--el-color-primary-light-9)}.combo-row-top{margin-bottom:5px}.combo-row-bottom{margin-top:10px;color:var(--el-text-color-secondary);font-size:11px}.detail-title{margin-bottom:14px}.detail-title h3{margin:0 0 5px;font-size:17px}.binding-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.binding-card{display:flex;flex-direction:column;gap:6px}.binding-label{color:var(--el-color-primary);font-size:12px;font-weight:600}.binding-card b{overflow-wrap:anywhere}.binding-card span,.binding-card small{color:var(--el-text-color-secondary);font-size:11px}.binding-card small{line-height:1.5}h4{margin:18px 0 9px;font-size:13px}.risk-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px}.risk-grid b{display:block;margin-top:6px;font-size:14px}.version-meta{display:flex;flex-wrap:wrap;gap:14px;margin:12px 0;color:var(--el-text-color-secondary);font-size:11px}.lifecycle-actions{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px}.form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.form-grid.three{grid-template-columns:repeat(3,minmax(0,1fr))}.bind-form-card{display:grid;grid-template-columns:minmax(180px,.8fr) minmax(240px,1.2fr);gap:10px;align-items:center;padding:10px 0;border-bottom:1px solid var(--el-border-color-lighter)}.bind-form-card p{margin:4px 0 0;color:var(--el-text-color-secondary);font-size:11px}.bind-form-card .el-alert{grid-column:1/-1}@media(max-width:1050px){.metric-grid{grid-template-columns:repeat(3,minmax(0,1fr))}.content-grid{grid-template-columns:1fr}.risk-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}@media(max-width:650px){.page-head{align-items:flex-start;flex-direction:column}.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.binding-grid,.form-grid,.form-grid.three{grid-template-columns:1fr}.bind-form-card{grid-template-columns:1fr}.risk-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
