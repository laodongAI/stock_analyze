<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import {
  fetchDomainStrategyAssets, fetchCombinationOverview, createCombination,
  createCombinationVersion, fetchCombinationVersions, transitionCombinationLifecycle,
  importLegacyStrategyAssets, runCombinationRiskReview, fetchStrategyLifecycleEvents,
  fetchStrategyLifecycleAudit, fetchStrategyEvidence,
  type DomainStrategyAsset, type StrategyPartKind, type StrategyCombinationVersion,
  type StrategyLifecycleEvent, type StrategyLifecycleAudit, type StrategyEvidenceRecord,
} from "@/api/strategyCatalog";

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
const versions = ref<StrategyCombinationVersion[]>([]);
const paperRuns = ref<any[]>([]);
const loading = ref(false);
const saving = ref(false);
const loadError = ref("");
const selectedId = ref("");
const activeVersion = ref(0);
const editorVisible = ref(false);
const lifecycleBusy = ref(false);
const riskReviewBusy = ref(false);
const riskReviewReport = ref<any>(null);
const lifecycleEvents = ref<StrategyLifecycleEvent[]>([]);
const lifecycleAudit = ref<StrategyLifecycleAudit | null>(null);
const validationEvidence = ref<StrategyEvidenceRecord[]>([]);
const failedRiskChecks = computed(() => (riskReviewReport.value?.checks || []).filter((check: { passed: boolean }) => !check.passed));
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
    const [overview, strategyAssets] = await Promise.all([fetchCombinationOverview(), fetchDomainStrategyAssets()]);
    assets.value = strategyAssets;
    combinations.value = overview.combinations.map((x: any) => ({
      strategy_id: x.strategy_id, name: x.name, description: x.description, version: x.version,
      lifecycle: x.lifecycle, digest: x.digest, snapshot: x.snapshot, created_at: x.created_at,
    }));
    paperRuns.value = overview.paper_runs || [];
    if (selectedId.value && !combinations.value.some(x => x.strategy_id === selectedId.value)) selectedId.value = "";
    if (!selectedId.value && combinations.value.length) selectedId.value = combinations.value[0].strategy_id;
    if (selectedId.value) await loadVersions(selectedId.value);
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
  selectedId.value = id; activeVersion.value = 0; void loadVersions(id).catch(e => ElMessage.error(String(e)));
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
  try {
    const cash = selectedAccount.value.initial_cash || 100000;
    const { createStrategyPaperRun } = await import("@/api/strategyCatalog");
    await createStrategyPaperRun(selectedId.value, selectedVersion.value.version, cash);
    await loadAll();
    ElMessage.success("独立模拟账户已创建（尚未启动交易引擎）");
  } catch (error) { ElMessage.error(error instanceof Error ? error.message : String(error)); }
}
watch(() => [selectedId.value, activeVersion.value] as const, () => { riskReviewReport.value = null; void refreshLifecycleDetail(); });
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
    <el-alert v-if="loadError" type="error" :closable="false" :title="'加载失败：' + loadError" show-icon />
    <section class="metric-grid">
      <div class="metric"><span>策略资产</span><b>{{ assets.length }}</b></div>
      <div v-for="kind in kinds" :key="kind" class="metric"><span>{{ kindMeta[kind].label }}</span><b>{{ counts[kind] }}</b></div>
      <div class="metric"><span>组合数量</span><b>{{ combinations.length }}</b></div>
    </section>
    <section class="content-grid">
      <el-card shadow="never" class="list-card">
        <template #header><div class="card-head"><b>组合列表</b><el-tag>{{ combinations.length }} 个组合</el-tag></div></template>
        <el-empty v-if="!combinations.length && !loading" description="暂无策略组合，请创建第一个组合" :image-size="80" />
        <div v-for="item in combinations" :key="item.strategy_id" class="combo-row" :class="{active:item.strategy_id===selectedId}" @click="selectCombo(item.strategy_id)">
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
          <div class="detail-title"><div><h3>{{ selectedCombo?.name || selectedId }}</h3><span class="muted">{{ selectedId }} · v{{ selectedVersion.version }} · {{ lifecycleLabel(selectedVersion.lifecycle) }}</span></div>
            <el-button size="small" @click="openNewVersion">基于此版本创建新版本</el-button></div>
          <div class="binding-grid">
            <div v-for="kind in kinds" :key="kind" class="binding-card">
              <div class="binding-label">{{ kindMeta[kind].label }}</div>
              <b>{{ selectedRefs[kind]?.strategy_id || "未绑定" }}</b>
              <span>{{ selectedRefs[kind] ? 'v'+selectedRefs[kind].version : '缺少固定版本' }}</span>
              <small>{{ kindMeta[kind].help }}</small>
            </div>
          </div>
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
          <h4>模拟账户</h4>
          <div class="lifecycle-actions">
            <el-button size="small" type="primary" :disabled="!['paper_validating','approved'].includes(selectedVersion.lifecycle)" @click="createPaperRun">创建独立模拟账户</el-button>
            <span class="muted">创建账户不等于启动模拟交易引擎</span>
          </div>
          <el-alert type="warning" :closable="false" show-icon
            title="当前运行实例仅完成账户创建和选债快照固定；组合独立账本、执行循环及风险门禁尚未接通，禁止启动交易。"/>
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
  </div>
</template>

<style scoped>
.combination-page{display:flex;flex-direction:column;gap:14px;min-width:0}.page-head,.card-head,.detail-title,.combo-row-top,.combo-row-bottom{display:flex;align-items:center;justify-content:space-between;gap:12px}.page-head h2{margin:0 0 5px;font-size:20px}.page-head p,.muted{margin:0;color:var(--el-text-color-secondary);font-size:12px}.head-actions{display:flex;align-items:center;flex-wrap:wrap;gap:8px}.metric-grid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px}.metric,.binding-card,.risk-grid>div{min-width:0;padding:12px;border:1px solid var(--el-border-color-lighter);border-radius:8px;background:var(--el-bg-color)}.metric span,.risk-grid span{display:block;color:var(--el-text-color-secondary);font-size:12px}.metric b{display:block;margin-top:6px;font-size:22px}.content-grid{display:grid;grid-template-columns:minmax(240px,.8fr) minmax(0,2fr);gap:12px;align-items:start}.list-card,.detail-card{min-width:0}.combo-row{padding:12px;border:1px solid var(--el-border-color-lighter);border-radius:7px;margin-bottom:8px;cursor:pointer}.combo-row.active{border-color:var(--el-color-primary);background:var(--el-color-primary-light-9)}.combo-row-top{margin-bottom:5px}.combo-row-bottom{margin-top:10px;color:var(--el-text-color-secondary);font-size:11px}.detail-title{margin-bottom:14px}.detail-title h3{margin:0 0 5px;font-size:17px}.binding-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.binding-card{display:flex;flex-direction:column;gap:6px}.binding-label{color:var(--el-color-primary);font-size:12px;font-weight:600}.binding-card b{overflow-wrap:anywhere}.binding-card span,.binding-card small{color:var(--el-text-color-secondary);font-size:11px}.binding-card small{line-height:1.5}h4{margin:18px 0 9px;font-size:13px}.risk-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px}.risk-grid b{display:block;margin-top:6px;font-size:14px}.version-meta{display:flex;flex-wrap:wrap;gap:14px;margin:12px 0;color:var(--el-text-color-secondary);font-size:11px}.lifecycle-actions{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px}.form-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.form-grid.three{grid-template-columns:repeat(3,minmax(0,1fr))}.bind-form-card{display:grid;grid-template-columns:minmax(180px,.8fr) minmax(240px,1.2fr);gap:10px;align-items:center;padding:10px 0;border-bottom:1px solid var(--el-border-color-lighter)}.bind-form-card p{margin:4px 0 0;color:var(--el-text-color-secondary);font-size:11px}.bind-form-card .el-alert{grid-column:1/-1}@media(max-width:1050px){.metric-grid{grid-template-columns:repeat(3,minmax(0,1fr))}.content-grid{grid-template-columns:1fr}.risk-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}@media(max-width:650px){.page-head{align-items:flex-start;flex-direction:column}.metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.binding-grid,.form-grid,.form-grid.three{grid-template-columns:1fr}.bind-form-card{grid-template-columns:1fr}.risk-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
