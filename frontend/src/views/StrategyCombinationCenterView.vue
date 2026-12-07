<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { fetchStrategyCatalog, type StrategyCatalogItem } from "@/api/strategyCatalog";

type StrategyKind = "selection" | "buy" | "sell" | "risk";
type Lifecycle = "draft" | "research" | "backtest_validated" | "paper_validating" | "pending_approval" | "approved" | "disabled";
interface StrategyRef { strategy_id: string; version: number; name: string; kind: StrategyKind }
interface CombinationDraft {
  strategy_id: string; name: string; description: string; version: number; parent_version: number | null;
  refs: Record<StrategyKind, StrategyRef | null>;
  account: { initial_cash: number; max_single_position_pct: number; max_total_exposure_pct: number; max_trade_loss_pct: number; max_drawdown_pct: number };
  lifecycle: Lifecycle; reason: string; created_at: string; digest: string;
}
const kindMeta: Record<StrategyKind, { label: string; help: string }> = {
  selection: { label: "选债策略", help: "决定每日候选债券、过滤条件、评分排序和监控池规模" },
  buy: { label: "买入策略", help: "决定买入信号、分批建仓、确认周期和成交约束" },
  sell: { label: "卖出策略", help: "决定止损、止盈、利润保护、减仓和退出条件" },
  risk: { label: "风控策略", help: "决定单笔风险、仓位上限、组合回撤和异常行情保护" },
};
const kinds: StrategyKind[] = ["selection", "buy", "sell", "risk"];
const catalog = ref<StrategyCatalogItem[]>([]);
const loading = ref(false);
const loadError = ref("");
const selectedId = ref("");
const versions = ref<CombinationDraft[]>([]);
const activeVersion = ref(0);
const showEditor = ref(false);
const saving = ref(false);
const form = reactive({
  strategy_id: "cb_intraday_core", name: "", description: "", reason: "首次创建组合",
  selection_id: "", selection_version: 1, buy_id: "", buy_version: 1,
  sell_id: "", sell_version: 1, risk_id: "", risk_version: 1,
  initial_cash: 1000000, max_single_position_pct: 15, max_total_exposure_pct: 60,
  max_trade_loss_pct: 2, max_drawdown_pct: 8,
});
const selectedVersion = computed(() => versions.value.find(v => v.strategy_id === selectedId.value && v.version === activeVersion.value) || null);
const counts = computed(() => ({
  total: catalog.value.length,
  selection: catalog.value.filter(x => x.strategy_type === "selection").length,
  buy: catalog.value.filter(x => x.strategy_type === "buy").length,
  sell: catalog.value.filter(x => x.strategy_type === "sell").length,
  risk: catalog.value.filter(x => x.strategy_type === "risk").length,
}));
const strategyOptions = (kind: StrategyKind) => catalog.value
  .filter(x => x.strategy_type === kind)
  .map(x => ({ label: `${x.name} · ${x.strategy_id} · v${x.version}`, value: `${x.strategy_id}@${x.version}` }));
function findStrategy(kind: StrategyKind, id: string): StrategyRef | null {
  const separator = id.lastIndexOf("@");
  const strategyId = separator >= 0 ? id.slice(0, separator) : id;
  const version = separator >= 0 ? Number(id.slice(separator + 1)) : NaN;
  const item = catalog.value.find(x => x.strategy_id === strategyId && x.version === version && x.strategy_type === kind);
  return item ? { strategy_id: item.strategy_id, version: item.version, name: item.name, kind } : null;
}
function lifecycleLabel(value: Lifecycle) {
  return ({ draft: "草稿", research: "研究中", backtest_validated: "回测验证", paper_validating: "模拟验证",
    pending_approval: "待审批", approved: "已批准", disabled: "已停用" } as Record<Lifecycle, string>)[value];
}
function makeDigest(value: unknown) {
  // UI prototype fingerprint only. Backend SHA-256 is authoritative after API integration.
  let hash = 2166136261;
  const text = JSON.stringify(value);
  for (let i = 0; i < text.length; i++) hash = Math.imul(hash ^ text.charCodeAt(i), 16777619);
  return (hash >>> 0).toString(16).padStart(8, "0");
}
async function loadCatalog() {
  loading.value = true; loadError.value = "";
  try {
    const result = await fetchStrategyCatalog("all");
    catalog.value = result.items || [];
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : String(error);
    catalog.value = [];
  } finally { loading.value = false; }
}
function openCreate() {
  Object.assign(form, {
    strategy_id: `cb_combo_${Date.now().toString(36)}`, name: "", description: "", reason: "首次创建组合",
    selection_id: "", selection_version: 1, buy_id: "", buy_version: 1, sell_id: "", sell_version: 1, risk_id: "", risk_version: 1,
    initial_cash: 1000000, max_single_position_pct: 15, max_total_exposure_pct: 60,
    max_trade_loss_pct: 2, max_drawdown_pct: 8,
  });
  showEditor.value = true;
}
function editFromVersion(item: CombinationDraft) {
  Object.assign(form, {
    strategy_id: item.strategy_id, name: item.name, description: item.description, reason: "",
    selection_id: item.refs.selection ? `${item.refs.selection!.strategy_id}@${item.refs.selection!.version}` : "", selection_version: item.refs.selection?.version || 1,
    buy_id: item.refs.buy ? `${item.refs.buy!.strategy_id}@${item.refs.buy!.version}` : "", buy_version: item.refs.buy?.version || 1,
    sell_id: item.refs.sell ? `${item.refs.sell!.strategy_id}@${item.refs.sell!.version}` : "", sell_version: item.refs.sell?.version || 1,
    risk_id: item.refs.risk ? `${item.refs.risk!.strategy_id}@${item.refs.risk!.version}` : "", risk_version: item.refs.risk?.version || 1,
    ...item.account,
  });
  showEditor.value = true;
}
async function saveDraft() {
  if (!form.name.trim()) { ElMessage.warning("请填写组合名称"); return; }
  const refs: Record<StrategyKind, StrategyRef | null> = {
    selection: findStrategy("selection", form.selection_id), buy: findStrategy("buy", form.buy_id),
    sell: findStrategy("sell", form.sell_id), risk: findStrategy("risk", form.risk_id),
  };
  const missing = kinds.filter(kind => !refs[kind]);
  if (missing.length) { ElMessage.warning("请分别绑定有效的选债、买入、卖出和风控策略版本"); return; }
  if (form.max_trade_loss_pct <= 0 || form.max_trade_loss_pct > 2) {
    ElMessage.warning("单笔风险上限必须大于0且不超过2%"); return;
  }
  saving.value = true;
  try {
    const previous = versions.value.filter(v => v.strategy_id === form.strategy_id).sort((a, b) => b.version - a.version)[0];
    const snapshot = {
      strategy_id: form.strategy_id, name: form.name.trim(), description: form.description.trim(),
      refs, account: {
        initial_cash: form.initial_cash, max_single_position_pct: form.max_single_position_pct,
        max_total_exposure_pct: form.max_total_exposure_pct, max_trade_loss_pct: form.max_trade_loss_pct,
        max_drawdown_pct: form.max_drawdown_pct,
      },
    };
    const next: CombinationDraft = {
      ...snapshot, version: previous ? previous.version + 1 : 1,
      parent_version: previous?.version ?? null, lifecycle: "draft", reason: form.reason.trim(),
      created_at: new Date().toISOString(), digest: makeDigest(snapshot),
    };
    versions.value.unshift(next); selectedId.value = next.strategy_id; activeVersion.value = next.version;
    showEditor.value = false;
    ElMessage.success(`前端交互草稿 v${next.version} 已生成；尚未写入数据库`);
  } finally { saving.value = false; }
}
async function transition(target: Lifecycle) {
  if (!selectedVersion.value) return;
  const item = selectedVersion.value;
  if (target === "approved") {
    await ElMessageBox.alert("正式审批必须校验当前版本真实存在的回测报告、模拟报告和风险审查证据。当前前端原型不具备真实审批写入能力。", "审批门禁未接通", { type: "warning" });
    return;
  }
  if (target === "paper_validating" || target === "pending_approval") {
    ElMessage.warning("需要真实回测/模拟验证证据；后端接口接通前不允许伪造状态");
    return;
  }
  const allowed: Partial<Record<Lifecycle, Lifecycle[]>> = {
    draft: ["research", "disabled"], research: ["backtest_validated", "disabled"],
    backtest_validated: ["disabled"], approved: ["disabled"], disabled: ["research"],
  };
  if (!(allowed[item.lifecycle] || []).includes(target)) { ElMessage.warning("当前状态不允许该迁移"); return; }
  item.lifecycle = target;
  item.reason = "前端交互原型状态（未持久化）";
  ElMessage.success("原型状态已更新；不是服务端生命周期记录");
}
function switchVersion(version: number) { activeVersion.value = version; }
onMounted(() => { void loadCatalog(); });
</script>

<template>
  <div class="combination-page">
    <header class="page-head">
      <div><h2>策略组合中心</h2><p>将选债、买入、卖出和风控策略固定绑定为一个不可变组合版本</p></div>
      <div class="head-actions">
        <el-tag type="warning" effect="plain">前端交互原型 · 未持久化</el-tag>
        <el-button @click="loadCatalog" :loading="loading">刷新策略目录</el-button>
        <el-button type="primary" @click="openCreate">新建组合</el-button>
      </div>
    </header>
    <el-alert type="warning" :closable="false" show-icon title="当前阶段仅验收前端交互和字段契约。组合保存、版本切换、审批和运行必须等待真实写入 API，页面不会将本地草稿伪装成服务端数据。" />
    <el-alert v-if="loadError" type="error" :closable="false" :title="'策略目录读取失败：' + loadError">
      <template #default><el-button size="small" @click="loadCatalog">重试</el-button></template>
    </el-alert>

    <section class="metric-grid">
      <div class="metric"><span>策略资产总数</span><b>{{ counts.total }}</b></div>
      <div v-for="kind in kinds" :key="kind" class="metric"><span>{{ kindMeta[kind].label }}</span><b>{{ counts[kind] }}</b></div>
      <div class="metric"><span>组合草稿版本</span><b>{{ versions.length }}</b></div>
    </section>

    <section class="content-grid">
      <el-card shadow="never" class="list-card">
        <template #header><div class="card-head"><b>组合列表</b><el-tag size="small" effect="plain">{{ versions.length }} 个本地草稿版本</el-tag></div></template>
        <el-empty v-if="!versions.length" description="尚无组合草稿，点击“新建组合”开始配置" :image-size="80" />
        <div v-for="item in versions" :key="item.strategy_id + ':' + item.version"
          class="combo-row" :class="{ active: item.version === activeVersion }" @click="selectedId = item.strategy_id; switchVersion(item.version)">
          <div class="combo-row-top"><b>{{ item.name }}</b><el-tag size="small" type="info">v{{ item.version }}</el-tag></div>
          <div class="muted">{{ item.strategy_id }}</div>
          <div class="combo-row-bottom"><span>{{ lifecycleLabel(item.lifecycle) }}</span><span>{{ new Date(item.created_at).toLocaleString() }}</span></div>
        </div>
      </el-card>

      <el-card shadow="never" class="detail-card">
        <template #header><div class="card-head"><b>组合版本详情</b><el-select v-if="versions.length" :model-value="activeVersion" size="small" style="width:110px" @change="switchVersion(Number($event))">
          <el-option v-for="v in versions.filter(row => row.strategy_id === selectedId)" :key="v.version" :label="'v' + v.version" :value="v.version" />
        </el-select></div></template>
        <el-empty v-if="!selectedVersion" description="创建组合后查看四类策略绑定、风险参数和生命周期" :image-size="80" />
        <template v-else>
          <div class="detail-title"><div><h3>{{ selectedVersion.name }}</h3><span class="muted">{{ selectedVersion.strategy_id }} · v{{ selectedVersion.version }} · {{ lifecycleLabel(selectedVersion.lifecycle) }}</span></div>
            <el-button size="small" @click="editFromVersion(selectedVersion)">基于此版本创建新版本</el-button></div>
          <div class="binding-grid">
            <div v-for="kind in kinds" :key="kind" class="binding-card">
              <div class="binding-label">{{ kindMeta[kind].label }}</div>
              <b>{{ selectedVersion.refs[kind]?.name || "未绑定" }}</b>
              <span>{{ selectedVersion.refs[kind] ? selectedVersion.refs[kind]!.strategy_id + ' · v' + selectedVersion.refs[kind]!.version : "需要绑定明确版本" }}</span>
              <small>{{ kindMeta[kind].help }}</small>
            </div>
          </div>
          <h4>账户与风险约束</h4>
          <div class="risk-grid">
            <div><span>初始资金</span><b>{{ selectedVersion.account.initial_cash.toLocaleString() }}</b></div>
            <div><span>单债仓位上限</span><b>{{ selectedVersion.account.max_single_position_pct }}%</b></div>
            <div><span>总仓位上限</span><b>{{ selectedVersion.account.max_total_exposure_pct }}%</b></div>
            <div><span>单笔风险上限</span><b>{{ selectedVersion.account.max_trade_loss_pct }}%</b></div>
            <div><span>组合回撤上限</span><b>{{ selectedVersion.account.max_drawdown_pct }}%</b></div>
          </div>
          <div class="version-meta"><span>父版本：{{ selectedVersion.parent_version ?? "无" }}</span><span>摘要：<code>{{ selectedVersion.digest }}</code></span><span>修改原因：{{ selectedVersion.reason }}</span></div>
          <h4>生命周期操作</h4>
          <div class="lifecycle-actions">
            <el-button size="small" @click="transition('research')">提交研究</el-button>
            <el-button size="small" @click="transition('backtest_validated')">回测验证</el-button>
            <el-button size="small" @click="transition('paper_validating')">模拟验证</el-button>
            <el-button size="small" @click="transition('pending_approval')">申请审批</el-button>
            <el-button size="small" type="success" plain @click="transition('approved')">批准</el-button>
            <el-button size="small" type="danger" plain @click="transition('disabled')">停用</el-button>
          </div>
          <el-alert type="info" :closable="false" title="运行验证入口将在后端完成组合版本、审批证据和独立模拟账户绑定后开放。未批准版本不可启动模拟引擎。" />
        </template>
      </el-card>
    </section>

    <el-dialog v-model="showEditor" title="创建 / 复制策略组合版本" width="min(900px, 94vw)" top="4vh" destroy-on-close>
      <el-form label-position="top" class="editor-form">
        <div class="form-grid">
          <el-form-item label="组合 ID"><el-input v-model="form.strategy_id" disabled /></el-form-item>
          <el-form-item label="组合名称" required><el-input v-model="form.name" maxlength="80" show-word-limit /></el-form-item>
        </div>
        <el-form-item label="组合说明"><el-input v-model="form.description" type="textarea" :rows="2" /></el-form-item>
        <el-divider content-position="left">四类策略固定版本绑定</el-divider>
        <div v-for="kind in kinds" :key="kind" class="bind-form-card">
          <div><b>{{ kindMeta[kind].label }}</b><p>{{ kindMeta[kind].help }}</p></div>
          <el-select v-model="form[kind + '_id' as 'selection_id' | 'buy_id' | 'sell_id' | 'risk_id']"
            filterable clearable :placeholder="'选择' + kindMeta[kind].label" style="width:100%">
            <el-option v-for="option in strategyOptions(kind)" :key="option.value" :label="option.label" :value="option.value" />
          </el-select>
          <el-alert v-if="!strategyOptions(kind).length" type="warning" :closable="false"
            :title="'目录中尚无' + kindMeta[kind].label + '资产。后续迁移/新增后才可选择，禁止用其他类型策略冒充。'" />
        </div>
        <el-divider content-position="left">模拟账户与风险参数</el-divider>
        <div class="form-grid three">
          <el-form-item label="初始资金"><el-input-number v-model="form.initial_cash" :min="10000" :max="100000000" :step="100000" /></el-form-item>
          <el-form-item label="单债仓位上限 (%)"><el-input-number v-model="form.max_single_position_pct" :min="1" :max="100" /></el-form-item>
          <el-form-item label="总仓位上限 (%)"><el-input-number v-model="form.max_total_exposure_pct" :min="1" :max="100" /></el-form-item>
          <el-form-item label="单笔风险上限 (%)"><el-input-number v-model="form.max_trade_loss_pct" :min="0.1" :max="2" :step="0.1" /></el-form-item>
          <el-form-item label="组合回撤上限 (%)"><el-input-number v-model="form.max_drawdown_pct" :min="1" :max="30" /></el-form-item>
        </div>
        <el-form-item label="本次修改原因"><el-input v-model="form.reason" maxlength="240" /></el-form-item>
      </el-form>
      <template #footer><el-button @click="showEditor = false">取消</el-button><el-button type="primary" :loading="saving" @click="saveDraft">生成本地交互草稿</el-button></template>
    </el-dialog>
  </div>
</template>

<style scoped>
.combination-page { display:flex; flex-direction:column; gap:14px; min-width:0; }
.page-head,.card-head,.detail-title,.combo-row-top,.combo-row-bottom { display:flex; align-items:center; justify-content:space-between; gap:12px; }
.page-head h2 { margin:0 0 5px; font-size:20px; }.page-head p,.muted { margin:0; color:var(--el-text-color-secondary); font-size:12px; }
.head-actions { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
.metric-grid { display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:10px; }
.metric,.binding-card,.risk-grid>div { min-width:0; padding:12px; border:1px solid var(--el-border-color-lighter); border-radius:8px; background:var(--el-bg-color); }
.metric span,.risk-grid span { display:block; color:var(--el-text-color-secondary); font-size:12px; }.metric b { display:block; margin-top:6px; font-size:22px; }
.content-grid { display:grid; grid-template-columns:minmax(240px, .8fr) minmax(0, 2fr); gap:12px; align-items:start; }
.list-card,.detail-card { min-width:0; }.combo-row { padding:12px; border:1px solid var(--el-border-color-lighter); border-radius:7px; margin-bottom:8px; cursor:pointer; }.combo-row.active { border-color:var(--el-color-primary); background:var(--el-color-primary-light-9); }
.combo-row-top { margin-bottom:5px; }.combo-row-bottom { margin-top:10px; color:var(--el-text-color-secondary); font-size:11px; }
.detail-title { margin-bottom:14px; }.detail-title h3 { margin:0 0 5px; font-size:17px; }.binding-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.binding-card { display:flex; flex-direction:column; gap:6px; }.binding-label { color:var(--el-color-primary); font-size:12px; font-weight:600; }.binding-card b { overflow-wrap:anywhere; }.binding-card span,.binding-card small { color:var(--el-text-color-secondary); font-size:11px; }.binding-card small { line-height:1.5; }
h4 { margin:18px 0 9px; font-size:13px; }.risk-grid { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:8px; }.risk-grid b { display:block; margin-top:6px; font-size:14px; }
.version-meta { display:flex; flex-wrap:wrap; gap:14px; margin:12px 0; color:var(--el-text-color-secondary); font-size:11px; }.lifecycle-actions { display:flex; flex-wrap:wrap; gap:8px; margin-bottom:12px; }
.form-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }.form-grid.three { grid-template-columns:repeat(3,minmax(0,1fr)); }
.bind-form-card { display:grid; grid-template-columns:minmax(180px, .8fr) minmax(240px, 1.2fr); gap:10px; align-items:center; padding:10px 0; border-bottom:1px solid var(--el-border-color-lighter); }.bind-form-card p { margin:4px 0 0; color:var(--el-text-color-secondary); font-size:11px; }.bind-form-card .el-alert { grid-column:1/-1; }
@media(max-width:1050px) { .metric-grid { grid-template-columns:repeat(3,minmax(0,1fr)); }.content-grid { grid-template-columns:1fr; }.risk-grid { grid-template-columns:repeat(3,minmax(0,1fr)); } }
@media(max-width:650px) { .page-head { align-items:flex-start; flex-direction:column; }.metric-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }.binding-grid,.form-grid,.form-grid.three { grid-template-columns:1fr; }.bind-form-card { grid-template-columns:1fr; }.risk-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
</style>
