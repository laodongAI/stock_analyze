<script setup lang="ts">
/**
 * 实时策略模拟工作台：策略自动模拟、模拟持仓、事件流水与运行状态。
 * 所有数据均来自 paper API；此页面不触发真实交易客户端。
 */
import { onMounted, onUnmounted, ref, computed } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { apiGet, apiPost, apiPut } from "@/api/http";
import { formatPaperNumber as fmt } from "@/utils/paperFormat";

type PaperPosition = {
  position_id: string; code: string; quantity: number; entry_price: number;
  entry_at?: string; status?: string; realized_pnl?: number;
  strategy_id?: string; strategy_version?: number; market_regime?: string;
  last_price?: number | null; unrealized_pnl?: number | null; unrealized_return_pct?: number | null;
  quote_stale?: boolean; quote_at?: string | null;
  stop_loss_price?: number | null; take_profit_price?: number | null;
  risk_level?: string; risk_message?: string;
};
type PaperOrder = { order_id: string; code: string; side: string; status: string; requested_quantity: number; filled_quantity: number; signal_at?: string; expires_at?: string; strategy_id?: string; };
type PaperEvent = {
  event_type: string; code?: string; occurred_at?: string; price?: number;
  quantity?: number; pnl?: number; reason?: string; market_regime?: string;
  signal_score?: number; payload?: any;
};
const router = useRouter();
const engine = ref<any>(null);
const positions = ref<PaperPosition[]>([]);
const orders = ref<PaperOrder[]>([]);
const summary = ref<any>(null);
const dailyReport = ref<any>(null);
const strategies = ref<any[]>([]);
const approvals = ref<any[]>([]);
const manualAccounts = ref<any[]>([]);
const manualOrders = ref<any[]>([]);
const manualFills = ref<any[]>([]);
const paperMethods = ref<any[]>([]);
const paperAccounts = ref<any[]>([]);
const bondOptions = ref<any[]>([]);
const watchlistCodes = ref<string[]>([]);
const watchlistConfigured = ref(false);
const watchlistSnapshot = ref<any>(null);
const watchlistReview = ref<any>(null);
const watchlistReviewRunId = ref("");
const orderTraceVisible = ref(false);
const orderTrace = ref<any>(null);
const orderTraceLoading = ref(false);
const rollingWatchlistReview = ref<any>(null);
const rollingWatchlistReviewLoading = ref(false);
const selectionResult = ref<any>(null);
const selectingWatchlist = ref(false);
const workspaceTab = ref("auto");
const manualForm = ref({ account_id: "", code: "", side: "BUY", limit_price: 0, stop_price: 0, quantity: 10, reason: "" });
const selectedManualAccount = computed(() => manualAccounts.value.find(a => a.account_id === manualForm.value.account_id));
const manualRiskEstimate = computed(() => {
  const equity = Number(selectedManualAccount.value?.equity || 0);
  const price = Number(manualForm.value.limit_price || 0);
  const stop = Number(manualForm.value.stop_price || 0);
  const qty = Number(manualForm.value.quantity || 0);
  if (manualForm.value.side !== "BUY" || equity <= 0 || price <= 0 || stop <= 0 || stop >= price || qty <= 0) return null;
  const perBond = price - stop + price * (2 * 0.00005 + 2 * 0.0005 + 0.0001);
  const amount = perBond * qty;
  return { amount, pct: amount / equity, budget: equity * 0.02, within: amount <= equity * 0.02 };
});
const loadErr = ref("");
const loading = ref(false);
const actionLoading = ref(false);
let timer: number | null = null;

const eventRows = computed<PaperEvent[]>(() => (summary.value?.events || []).slice(0, 50));
const openPositions = computed(() => positions.value.filter(p =>
  p.status === "open" || (p.status == null && Number(p.quantity || 0) > 0)));
const closedPositions = computed(() => positions.value.filter(p => p.status === "closed"));
const activeOrders = computed(() => orders.value.filter(o => ["pending", "partial", "partially_filled"].includes(String(o.status).toLowerCase())));
// 主指标统一采用交易所本地日口径；全历史统计保留在事件与每日报告面板中。
const todayStats = computed(() => summary.value?.today || {});
const realizedPnl = computed(() => Number(todayStats.value?.realized_pnl ?? summary.value?.pnl_by_event?.exit ?? 0));
const floatingPnl = computed(() => openPositions.value.reduce(
  (total, position) => total + Number(position.unrealized_pnl || 0), 0));

const startupChecks = computed<Array<{
  label: string; passed: boolean; blocking: boolean; reason: string; evidence?: any
}>>(() => {
  const preflight = engine.value?.preflight;
  if (!Array.isArray(preflight?.checks)) {
    return [{ label: "后端统一启动检查", passed: false, blocking: true,
      reason: "尚未取得后端准入结果，按失败关闭处理" }];
  }
  return preflight.checks.map((item: any) => ({
    label: String(item.label || item.key || "未命名检查"),
    passed: item.passed === true,
    blocking: item.blocking_for_entry === true,
    reason: String(item.reason || ""),
    evidence: item.evidence || {},
  }));
});
const canStartEngine = computed(() => engine.value?.preflight?.engine_can_run === true);
const entryAllowed = computed(() => engine.value?.preflight?.entry_allowed === true);

function locatePreflight(item: { label: string; reason: string; evidence?: any }) {
  const key = String(item.label || "");
  const targetId = key.includes("监控池") ? "paper-watchlist-section"
    : key.includes("操盘手法") ? "paper-method-accounts"
    : key.includes("创业板") ? "paper-index-regime" : "paper-preflight-card";
  document.getElementById(targetId)?.scrollIntoView({ behavior: "smooth", block: "center" });
}

function positionStopLossPct(position: PaperPosition): number | null {
  const method = paperMethods.value.find(item =>
    String(item.strategy_id) === String(position.strategy_id)
    && Number(item.strategy_version) === Number(position.strategy_version));
  const value = Number(method?.stop_loss_pct);
  return Number.isFinite(value) && value > 0 && value <= 0.5 ? value : null;
}
function positionStopLossPrice(position: PaperPosition): number | null {
  if (position.stop_loss_price != null) return Number(position.stop_loss_price);
  const pct = positionStopLossPct(position);
  const entry = Number(position.entry_price);
  return pct == null || !Number.isFinite(entry) || entry <= 0 ? null : entry * (1 - pct);
}
function positionRiskTagType(position: PaperPosition): "success" | "warning" | "danger" | "info" {
  const level = position.risk_level;
  if (level === "normal" || level === "take_profit_triggered") return "success";
  if (level === "near_stop") return "warning";
  if (level === "quote_unavailable" || level === "risk_config_unavailable") return "info";
  return "danger";
}
function positionRiskLabel(position: PaperPosition): string {
  const backendLabels: Record<string, string> = {
    normal: "正常", near_stop: "接近止损线", stop_triggered: "达到止损线",
    take_profit_triggered: "达到止盈线", quote_unavailable: "行情不可用",
    risk_config_unavailable: "风险配置缺失",
  };
  if (position.risk_level) return backendLabels[position.risk_level] || position.risk_level;
  if (position.quote_stale || position.last_price == null) return "行情不可用";
  const stopPct = positionStopLossPct(position);
  const pnlPct = Number(position.unrealized_return_pct);
  if (!Number.isFinite(pnlPct) || stopPct == null) return "风险参数缺失";
  if (pnlPct <= -stopPct * 100) return "达到止损线";
  if (pnlPct <= -stopPct * 75) return "接近止损线";
  return "正常";
}

function normalizePositions(payload: any): PaperPosition[] {
  // 后端 list_paper_positions 返回 { positions: [...] }，兼容历史数组响应。
  const rows = Array.isArray(payload) ? payload : payload?.positions;
  return Array.isArray(rows) ? rows : [];
}
async function load() {
  loading.value = true;
  const results = await Promise.allSettled([
    apiGet<any>("/api/strategy/fusion/paper/engine/status"),
    apiGet<any>("/api/strategy/fusion/paper/positions"),
    apiGet<any>("/api/strategy/fusion/paper/orders?limit=200"),
    apiGet<any>("/api/strategy/fusion/paper/summary"),
    apiGet<any>("/api/strategy/fusion/manual/accounts"),
    apiGet<any>("/api/strategy/fusion/manual/orders?limit=200"),
    apiGet<any>("/api/strategy/fusion/manual/fills?limit=200"),
    apiGet<any>("/api/strategy/fusion/paper/watchlist"),
    apiGet<any>("/api/strategy/fusion/paper/reports/daily"),
    apiGet<any>("/api/strategy/fusion/paper/methods"),
    apiGet<any>("/api/strategy/fusion/paper/accounts"),
  ]);
  const errors: string[] = [];
  if (results[0].status === "fulfilled") engine.value = results[0].value;
  else errors.push("引擎状态");
  if (results[1].status === "fulfilled") positions.value = normalizePositions(results[1].value);
  else errors.push("模拟持仓");
  if (results[2].status === "fulfilled") orders.value = Array.isArray(results[2].value?.orders) ? results[2].value.orders : [];
  else errors.push("模拟委托");
  if (results[3].status === "fulfilled") summary.value = results[3].value;
  else errors.push("模拟事件");
  if (results[4].status === "fulfilled") manualAccounts.value = results[4].value?.accounts || [];
  else errors.push("手动模拟账户");
  if (results[5].status === "fulfilled") manualOrders.value = results[5].value?.orders || [];
  else errors.push("手动模拟委托");
  if (results[6].status === "fulfilled") manualFills.value = results[6].value?.fills || [];
  else errors.push("手动模拟成交");
  if (results[7].status === "fulfilled") {
    watchlistCodes.value = results[7].value?.codes || [];
    watchlistConfigured.value = Boolean(results[7].value?.configured);
    watchlistSnapshot.value = results[7].value?.latest_snapshot || null;
    const runId = String(watchlistSnapshot.value?.run_id || "");
    if (runId && runId !== watchlistReviewRunId.value) {
      try {
        watchlistReview.value = await apiGet<any>(`/api/strategy/fusion/paper/watchlist/history/${runId}/review`);
        watchlistReviewRunId.value = runId;
      } catch { watchlistReview.value = null; watchlistReviewRunId.value = ""; }
    }
  }
  else errors.push("10只监控池");
  if (results[8].status === "fulfilled") dailyReport.value = results[8].value;
  else errors.push("每日收益报告");
  if (results[9].status === "fulfilled") paperMethods.value = results[9].value?.methods || [];
  else errors.push("操盘手法配置");
  if (results[10].status === "fulfilled") paperAccounts.value = results[10].value?.accounts || [];
  else errors.push("独立模拟账户");
  if (!manualForm.value.account_id && manualAccounts.value.length) manualForm.value.account_id = manualAccounts.value[0].account_id;
  loadErr.value = errors.length ? "部分数据加载失败：" + errors.join("、") + "。请检查后端服务和接口。" : "";
  loading.value = false;
}
async function loadStrategies() {
  try {
    const r: any = await apiGet("/api/strategy/fusion/definitions");
    strategies.value = r?.definitions || r?.strategies || [];
  } catch { strategies.value = []; }
  try {
    const loop: any = await apiGet("/api/strategy/loop/overview");
    approvals.value = loop?.approvals || [];
  } catch { approvals.value = []; }
}
async function createManualAccount() {
  if (actionLoading.value) return;
  try {
    const { value } = await ElMessageBox.prompt("请输入账户名称（初始虚拟资金默认为100万元）", "新建手动模拟账户", {
      confirmButtonText: "创建账户", cancelButtonText: "取消",
      inputPlaceholder: "例如：短线练习账户", inputValidator: v => !!String(v || "").trim() || "账户名称不能为空",
    });
    actionLoading.value = true;
    await apiPost("/api/strategy/fusion/manual/accounts", {
      account_name: String(value).trim(), initial_cash: 1_000_000,
    });
    ElMessage.success("手动模拟账户已创建");
    await load();
  } catch (e) {
    if (e !== "cancel" && e !== "close") ElMessage.error((e as Error).message || "创建账户失败");
  } finally { actionLoading.value = false; }
}
async function savePaperMethods() {
  if (actionLoading.value || engine.value?.running) return;
  if (!paperMethods.value.some(item => item.enabled && item.config_ready)) {
    ElMessage.warning("至少启用一个策略配置完整的操盘手法");
    return;
  }
  actionLoading.value = true;
  try {
    const result: any = await apiPut("/api/strategy/fusion/paper/methods", {
      methods: paperMethods.value.map(item => ({
        strategy_id: item.strategy_id,
        strategy_version: item.strategy_version,
        method_name: item.method_name,
        enabled: Boolean(item.enabled),
        initial_cash: Number(item.initial_cash),
        max_position_quantity: Number(item.max_position_quantity),
        max_single_position_ratio: Number(item.max_single_position_ratio || 0.5),
        max_total_exposure: Number(item.max_total_exposure || 0.5),
        max_daily_loss_ratio: Number(item.max_daily_loss_ratio || 0.03),
        max_trade_risk_ratio: Number(item.max_trade_risk_ratio || 0.02),
      })),
    });
    paperMethods.value = result?.methods || paperMethods.value;
    ElMessage.success("操盘手法和独立模拟账户配置已保存");
    await load();
  } catch (e) {
    ElMessage.error((e as Error).message || "操盘手法保存失败");
  } finally { actionLoading.value = false; }
}
async function autoSelectWatchlist() {
  if (selectingWatchlist.value || actionLoading.value) return;
  selectingWatchlist.value = true;
  try {
    const result: any = await apiPost("/api/strategy/fusion/paper/watchlist/auto-refresh", {});
    selectionResult.value = result?.selection || null;
    watchlistCodes.value = (result?.watchlist?.codes || []).map(String);
    watchlistConfigured.value = Boolean(result?.watchlist?.configured);
    if (result?.updated) {
      ElMessage.success("已自动筛选并保存10只监控转债，无需手工确认");
      await load();
    } else {
      ElMessage.warning(result?.reason || "当前数据不足10只合格转债，自动开仓保持关闭");
    }
  } catch (e) {
    ElMessage.error((e as Error).message || "智能筛选失败");
  } finally { selectingWatchlist.value = false; }
}
async function saveWatchlist() {
  if (watchlistCodes.value.length !== 10) { ElMessage.warning("自动模拟监控池必须恰好选择10只可转债"); return; }
  if (actionLoading.value) return;
  actionLoading.value = true;
  try {
    const selectedSet = new Set(watchlistCodes.value);
    const recommendedCodes = (selectionResult.value?.selected || []).map(String).sort();
    const currentCodes = [...watchlistCodes.value].map(String).sort();
    const usingCurrentRecommendation = recommendedCodes.length === 10
      && recommendedCodes.every((code: string, index: number) => code === currentCodes[index]);
    const snapshotItems = usingCurrentRecommendation
      ? [
          ...(selectionResult.value?.candidates || []).map((item: any, index: number) => ({
            ...item, rank_order: index + 1, selected: selectedSet.has(String(item.code)),
          })),
          ...(selectionResult.value?.excluded || []).map((item: any) => ({
            ...item, selected: false, score: null,
          })),
        ]
      : [];
    const result: any = await apiPut("/api/strategy/fusion/paper/watchlist", {
      codes: watchlistCodes.value,
      items: snapshotItems,
      rule_version: usingCurrentRecommendation
        ? selectionResult.value.rule_version : "manual_watchlist_v1",
      as_of: usingCurrentRecommendation
        ? selectionResult.value.as_of : new Date().toISOString(),
    });
    watchlistCodes.value = result?.codes || watchlistCodes.value;
    watchlistConfigured.value = Boolean(result?.configured);
    ElMessage.success("10只可转债监控池已保存；自动扫描将只覆盖这些标的");
    await load();
  } catch (e) { ElMessage.error((e as Error).message || "监控池保存失败"); }
  finally { actionLoading.value = false; }
}
async function loadBondOptions() {
  try {
    const d: any = await apiGet("/api/bonds?page=1&page_size=600");
    bondOptions.value = d?.rows || [];
  } catch { bondOptions.value = []; }
}
function openBondKline(code: string) {
  const raw = String(code ?? "").trim().toUpperCase();
  const match = raw.match(/^(?:SH|SZ|BJ)?(\d{1,6})(?:\.(?:SH|SZ|BJ))?$/);
  const normalized = match?.[1]?.padStart(6, "0") || "";
  if (!/^\d{6}$/.test(normalized)) {
    ElMessage.warning("可转债代码无效，无法打开K线图");
    return;
  }
  const href = router.resolve({ name: "detail", query: { code: normalized, period: "15" } }).href;
  window.open(href, "_blank", "noopener,noreferrer");
}
function onManualCodeChange(code: string) {
  const item = bondOptions.value.find(x => x.code === code);
  if (item?.price != null) manualForm.value.limit_price = Number(item.price);
}
async function submitManualOrder() {
  if (actionLoading.value) return;
  if (!manualForm.value.account_id || !manualForm.value.code || !manualForm.value.limit_price || manualForm.value.quantity < 10) {
    ElMessage.warning("请选择账户、转债并填写有效价格和数量"); return;
  }
  if (manualForm.value.side === "BUY" && (!manualForm.value.stop_price || manualForm.value.stop_price >= manualForm.value.limit_price)) {
    ElMessage.warning("买入委托必须填写低于限价的止损价"); return;
  }
  if (manualForm.value.side === "BUY" && manualRiskEstimate.value && !manualRiskEstimate.value.within) {
    ElMessage.warning("单笔风险超过账户权益2%，请降低数量或调整止损价"); return;
  }
  actionLoading.value = true;
  try {
    const now = new Date();
    await apiPost("/api/strategy/fusion/manual/orders", {
      ...manualForm.value, stop_price: manualForm.value.side === "BUY" ? manualForm.value.stop_price : null,
      signal_at: now.toISOString(),
      expires_at: new Date(now.getTime() + 24 * 3600 * 1000).toISOString(),
    });
    ElMessage.success("模拟限价委托已提交；将等待信号之后的本地可执行Bar撮合");
    await load();
  } catch (e) { ElMessage.error((e as Error).message || "委托提交失败"); }
  finally { actionLoading.value = false; }
}
async function loadRollingWatchlistReview() {
  if (rollingWatchlistReviewLoading.value) return;
  rollingWatchlistReviewLoading.value = true;
  try {
    rollingWatchlistReview.value = await apiGet<any>(
      "/api/strategy/fusion/paper/watchlist/history/review?limit=20&candidate_limit=30"
    );
  } catch (e) {
    ElMessage.error((e as Error).message || "滚动选债验证失败");
  } finally { rollingWatchlistReviewLoading.value = false; }
}
async function viewPaperOrderTrace(orderId: string) {
  orderTraceLoading.value = true;
  try {
    orderTrace.value = await apiGet<any>(`/api/strategy/fusion/paper/orders/${orderId}/trace`);
    orderTraceVisible.value = true;
  } catch (e) {
    ElMessage.error((e as Error).message || "加载委托追踪失败");
  } finally { orderTraceLoading.value = false; }
}
async function cancelPaperOrder(orderId: string) {
  if (actionLoading.value) return;
  try {
    await ElMessageBox.confirm(
      "取消后已成交部分会保留为持仓，未成交剩余数量不再撮合。是否继续？",
      "撤销模拟委托", { confirmButtonText: "确认撤单", cancelButtonText: "保留委托", type: "warning" }
    );
    actionLoading.value = true;
    await apiPost(`/api/strategy/fusion/paper/orders/${orderId}/cancel`, {
      reason: "用户在模拟交易工作台撤单",
    });
    ElMessage.success("模拟委托已撤销，已成交部分保留");
    await load();
  } catch (e) {
    if (e !== "cancel" && e !== "close") ElMessage.error((e as Error).message || "撤单失败");
  } finally { actionLoading.value = false; }
}
async function cancelManualOrder(orderId: string) {
  try {
    await apiPost(`/api/strategy/fusion/manual/orders/${orderId}/cancel`, {});
    ElMessage.success("模拟委托已撤销，未使用冻结资金已释放");
    await load();
  } catch (e) { ElMessage.error((e as Error).message || "撤单失败"); }
}
async function matchManualOrders() {
  if (actionLoading.value) return;
  actionLoading.value = true;
  try {
    const d: any = await apiPost("/api/strategy/fusion/manual/orders/match", {
      account_id: manualForm.value.account_id || undefined, period: "15", max_participation: 0.05,
    });
    ElMessage.success(`撮合完成：新增成交 ${d.filled_count || 0} 笔，过期 ${d.expired_count || 0} 笔`);
    await load();
  } catch (e) { ElMessage.error((e as Error).message || "撮合失败"); }
  finally { actionLoading.value = false; }
}
async function toggleEngine() {
  if (actionLoading.value) return;
  const running = Boolean(engine.value?.running);
  if (!running && !canStartEngine.value) {
    ElMessage.warning("引擎存在阻断性错误，请先处理后再启动");
    return;
  }
  const nonPassing = startupChecks.value.filter(item => !item.passed);
  if (!running && nonPassing.length) {
    try {
      await ElMessageBox.confirm(
        "当前有" + nonPassing.length + "项后端开仓准入条件未满足。引擎仍会监控已有持仓并执行退出风控，但不会自动新开仓。是否以持仓监控模式启动？",
        "启动前检查提醒", { confirmButtonText: "以持仓监控模式启动", cancelButtonText: "返回检查", type: "warning" }
      );
    } catch { return; }
  }
  actionLoading.value = true;
  try {
    await apiPost(`/api/strategy/fusion/paper/engine/${running ? "stop" : "start"}`, {});
    ElMessage.success(running ? "模拟引擎停止请求已提交" : "模拟引擎启动请求已提交");
    await load();
  } catch (e) { ElMessage.error((e as Error).message || "操作失败"); }
  finally { actionLoading.value = false; }
}
function eventLabel(type: string) {
  const labels: Record<string, string> = {
    signal: "策略信号", entry: "模拟买入", open: "开仓", fill: "成交",
    exit: "模拟卖出", no_fill: "未成交", risk_reject: "风控拒绝",
    risk_warning: "持仓风险预警", stop_loss: "止损信号",
  };
  return labels[type] || type || "-";
}
onMounted(() => {
  void load(); void loadStrategies(); void loadBondOptions();
  timer = window.setInterval(() => void load(), 10000);
});
onUnmounted(() => { if (timer) window.clearInterval(timer); });
</script>

<template>
  <div class="pl-page">
    <div class="pl-head">
      <div>
        <h2>实时策略模拟工作台</h2>
        <span class="hint">仅使用模拟账户，不会向东方财富客户端发送真实委托；每10秒刷新</span>
      </div>
      <div class="head-actions">
        <el-button :loading="loading" @click="load">刷新</el-button>
        <el-button @click="router.push('/strategy-regression')">历史策略回归</el-button>
        <el-button @click="router.push('/strategy-loop')">策略闭环驾驶舱</el-button>
      </div>
    </div>
    <el-alert v-if="loadErr" type="warning" :closable="false" :title="loadErr" show-icon />

    <el-tabs v-model="workspaceTab" class="paper-workspace-tabs">
      <el-tab-pane label="自动策略模拟" name="auto">
        <div class="tab-intro">策略自动扫描、市场环境、持仓风险和委托事件。模拟引擎只操作虚拟账户。</div>
      </el-tab-pane>
      <el-tab-pane label="手动模拟交易" name="manual">
        <div class="tab-intro">独立虚拟账户和手动委托，不与自动策略模拟资金混用。</div>
      </el-tab-pane>
    </el-tabs>
    <div v-show="workspaceTab === 'auto'" class="paper-tab-content">
    <el-card shadow="never" class="engine-card">
      <div class="engine-row">
        <div class="engine-state">
          <el-tag :type="engine?.running ? 'success' : 'info'" effect="dark">
            模拟引擎{{ engine?.running ? "运行中" : "未启动" }}
          </el-tag>
          <span class="hint">最近扫描：{{ engine?.last_scan_at || "-" }}</span>
          <el-tag :type="entryAllowed ? 'success' : 'warning'">
            {{ entryAllowed ? "允许自动新开仓" : "仅持仓监控 · 暂停新开仓" }}
          </el-tag>
          <span class="hint">最近结果：{{ engine?.last_result?.scan?.reason
            || (engine?.last_result?.scan?.orders_created != null
              ? `扫描 ${engine.last_result.scan.scanned || 0} 只 · 新增委托 ${engine.last_result.scan.orders_created} 笔`
              : "-") }}</span>
        </div>
        <el-button :type="engine?.running ? 'danger' : 'primary'" :loading="actionLoading"
          :disabled="!engine?.running && !canStartEngine" @click="toggleEngine">{{ engine?.running ? "停止模拟引擎" : "启动模拟引擎" }}</el-button>
      </div>
      <div v-if="engine?.last_error" class="engine-error">引擎错误：{{ engine.last_error }}</div>
      <div class="hint">准入模式：{{ engine?.preflight?.mode || "等待后端检查" }} ·
        检查时间：{{ engine?.preflight?.checked_at || "-" }}</div>
    </el-card>

    <el-card shadow="never" class="watchlist-card">
      <div class="index-regime-head"><b>本轮自动模拟执行摘要</b>
        <el-tag :type="paperMethods.some(item => item.enabled) ? 'success' : 'warning'">
          {{ paperMethods.filter(item => item.enabled).length }} 套策略已启用
        </el-tag>
      </div>
      <div class="hint">执行策略（策略ID@版本）：{{ paperMethods.filter(item => item.enabled)
        .map(item => item.method_name + ' · ' + item.strategy_id + '@V' + item.strategy_version).join('；') || '暂无已启用的已批准策略；内置研究策略需完成回归和审批后才能进入正式模拟' }}</div>
      <div class="hint">本轮监控转债：{{ watchlistCodes.join('、') || '等待自动选股结果' }}</div>
      <div class="hint">最近扫描：{{ engine?.last_result?.scan?.scanned ?? 0 }} 只 · 信号 {{ engine?.last_result?.scan?.signals ?? 0 }} 个 ·
        新建委托 {{ engine?.last_result?.scan?.orders_created ?? 0 }} 笔 · 跳过 {{ engine?.last_result?.scan?.skipped ?? 0 }} 项</div>
      <div class="hint">最近成交：{{ engine?.last_result?.match?.filled ?? engine?.last_result?.match?.fills ?? 0 }} 笔；
        当前持仓 {{ openPositions.length }} 只 · 待成交委托 {{ activeOrders.length }} 笔</div>
    </el-card>

    <el-card id="paper-watchlist-section" shadow="never" class="watchlist-card">
      <div class="index-regime-head">
        <b>自动模拟监控池（固定10只）</b>
        <el-tag :type="watchlistConfigured ? 'success' : 'warning'">{{ watchlistCodes.length }}/10 {{ watchlistConfigured ? "已配置" : "待配置" }}</el-tag>
      </div>
      <div class="watchlist-controls">
        <el-button :loading="selectingWatchlist" :disabled="engine?.running" @click="autoSelectWatchlist">立即自动更新10只</el-button>
        <span class="hint">启动引擎时自动选债；每个交易日自动刷新。按15分钟MACD红区、流动性、信用、溢价率、5/15分钟动量、量能和正股联动排序，无需手工选择或保存。</span>
      </div>
      <div v-if="selectionResult" class="selection-preview">
        <div class="selection-summary">
          <b>推荐结果：{{ selectionResult.selected?.length || 0 }}/10</b>
          <span class="hint">{{ selectionResult.reason }}</span>
          <el-button size="small" text @click="selectionResult = null">收起</el-button>
        </div>
        <el-table v-if="selectionResult.candidates?.length" :data="selectionResult.candidates.slice(0,10)" size="small" stripe>
          <el-table-column label="代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="openBondKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column prop="name" label="名称" min-width="110" />
          <el-table-column label="评分" width="80" align="right"><template #default="{ row }">{{ fmt(row.score) }}</template></el-table-column>
          <el-table-column label="正股涨幅" width="90" align="right"><template #default="{ row }">{{ fmt(row.stock_chg) }}%</template></el-table-column>
          <el-table-column label="溢价率" width="85" align="right"><template #default="{ row }">{{ fmt(row.premium) }}%</template></el-table-column>
          <el-table-column prop="rating" label="评级" width="70" align="center" />
          <el-table-column label="最近15分钟" width="105" align="right"><template #default="{ row }">{{ fmt(Number(row.return_15m) * 100) }}%</template></el-table-column>
          <el-table-column label="15m MACD" width="105" align="center"><template #default="{ row }"><el-tag size="small" :type="row.macd_zone_15m === 'red' ? 'success' : 'danger'">{{ row.macd_zone_15m === 'red' ? '红区' : row.macd_zone_15m === 'green' ? '绿区' : '未确认' }}</el-tag></template></el-table-column>
          <el-table-column label="MACD柱" width="85" align="right"><template #default="{ row }">{{ fmt(row.macd_hist_15m, 4) }}</template></el-table-column>
          <el-table-column label="15m KDJ-J" width="95" align="right"><template #default="{ row }">{{ fmt(row.kdj_j_15m) }}{{ row.kdj_rising_15m ? " ↑" : " ↓" }}</template></el-table-column>
          <el-table-column label="筛选依据" min-width="230"><template #default="{ row }">{{ row.reasons?.join("；") }}</template></el-table-column>
        </el-table>
        <div class="hint">候选 {{ selectionResult.candidate_count || 0 }} 只 · 排除 {{ selectionResult.excluded_count || 0 }} 只 · 规则 {{ selectionResult.rule_version || "-" }}</div>
      </div>
      <div v-if="watchlistSnapshot" class="hint">
        最近保存快照：{{ watchlistSnapshot.as_of || watchlistSnapshot.created_at }} ·
        规则 {{ watchlistSnapshot.rule_version || "手动配置" }} ·
        {{ watchlistSnapshot.selected_count }}/10 只 ·
        快照编号 {{ String(watchlistSnapshot.run_id || "").slice(0, 12) }}
      </div>
      <el-table v-if="watchlistSnapshot?.items?.length" :data="watchlistSnapshot.items" size="small" stripe>
        <el-table-column prop="sort_order" label="原始排名" width="85" align="center" />
        <el-table-column label="快照标的" width="120">
          <template #default="{ row }"><el-button link type="primary" @click="openBondKline(row.code)">{{ row.code }}</el-button></template>
        </el-table-column>
        <el-table-column label="入选评分" width="90" align="right"><template #default="{ row }">{{ fmt(row.score) }}</template></el-table-column>
        <el-table-column label="快照价格" width="95" align="right"><template #default="{ row }">{{ fmt(row.detail?.price, 3) }}</template></el-table-column>
        <el-table-column label="15分钟MACD" width="110" align="center">
          <template #default="{ row }">{{ row.detail?.macd_zone_15m === "red" ? "红区" : row.detail?.macd_zone_15m === "green" ? "绿区" : "未记录" }}</template>
        </el-table-column>
        <el-table-column label="正股涨幅" width="95" align="right"><template #default="{ row }">{{ row.detail?.stock_chg == null ? "-" : fmt(row.detail.stock_chg) + "%" }}</template></el-table-column>
        <el-table-column label="溢价率" width="85" align="right"><template #default="{ row }">{{ row.detail?.premium == null ? "-" : fmt(row.detail.premium) + "%" }}</template></el-table-column>
        <el-table-column label="入选依据" min-width="220"><template #default="{ row }">{{ row.detail?.reasons?.join("；") || "手动选择，未附带评分明细" }}</template></el-table-column>
      </el-table>
      <div v-if="watchlistReview" class="watchlist-review">
        <div class="index-regime-head"><b>选债结果复盘（快照后15分钟Bar）</b>
          <el-button size="small" :loading="rollingWatchlistReviewLoading" @click="loadRollingWatchlistReview">近20次滚动验证</el-button>
          <el-tag :type="watchlistReview.reviewed_count ? 'success' : 'warning'">有效复盘 {{ watchlistReview.reviewed_count }}/{{ watchlistReview.candidate_count }}</el-tag>
        </div>
        <div class="review-metrics">
          <div><span>入选平均4小时收益</span><b>{{ watchlistReview.selected_average_240m_pct == null ? "-" : fmt(watchlistReview.selected_average_240m_pct) + "%" }}</b></div>
          <div><span>落选平均4小时收益</span><b>{{ watchlistReview.rejected_average_240m_pct == null ? "-" : fmt(watchlistReview.rejected_average_240m_pct) + "%" }}</b></div>
          <div><span>入选正收益比例</span><b>{{ watchlistReview.selected_positive_ratio == null ? "-" : fmt(watchlistReview.selected_positive_ratio * 100) + "%" }}</b></div>
          <div><span>落选正收益比例</span><b>{{ watchlistReview.rejected_positive_ratio == null ? "-" : fmt(watchlistReview.rejected_positive_ratio * 100) + "%" }}</b></div>
        </div>
        <div class="hint">{{ watchlistReview.note }}</div>
        <el-table :data="watchlistReview.candidates || []" size="small" max-height="280">
          <el-table-column prop="code" label="代码" width="90" />
          <el-table-column label="筛选结果" width="80"><template #default="{ row }">{{ row.selected ? "入选" : "落选" }}</template></el-table-column>
          <el-table-column label="评分" width="75" align="right"><template #default="{ row }">{{ fmt(row.score) }}</template></el-table-column>
          <el-table-column label="15分钟" width="90" align="right"><template #default="{ row }">{{ row.return_15m_pct == null ? "-" : fmt(row.return_15m_pct) + "%" }}</template></el-table-column>
          <el-table-column label="1小时" width="90" align="right"><template #default="{ row }">{{ row.return_60m_pct == null ? "-" : fmt(row.return_60m_pct) + "%" }}</template></el-table-column>
          <el-table-column label="4小时" width="90" align="right"><template #default="{ row }">{{ row.return_240m_pct == null ? "-" : fmt(row.return_240m_pct) + "%" }}</template></el-table-column>
          <el-table-column label="最大有利/不利波动" min-width="130"><template #default="{ row }">{{ row.max_favorable_240m_pct == null ? "-" : fmt(row.max_favorable_240m_pct) + "%" }} / {{ row.max_adverse_240m_pct == null ? "-" : fmt(row.max_adverse_240m_pct) + "%" }}</template></el-table-column>
          <el-table-column prop="reason" label="筛选原因" min-width="200" />
        </el-table>
        <div v-if="rollingWatchlistReview" class="rolling-review">
          <b>规则版本滚动观察（历史样本，不代表未来收益）</b>
          <el-table :data="rollingWatchlistReview.rule_versions || []" size="small">
            <el-table-column prop="rule_version" label="规则版本" min-width="180" />
            <el-table-column prop="run_count" label="快照数" width="70" align="right" />
            <el-table-column prop="selected_sample_count" label="入选样本" width="85" align="right" />
            <el-table-column prop="rejected_sample_count" label="落选样本" width="85" align="right" />
            <el-table-column label="入选/落选4小时均值" min-width="150"><template #default="{ row }">{{ row.selected_average_240m_pct == null ? "-" : fmt(row.selected_average_240m_pct)+"%" }} / {{ row.rejected_average_240m_pct == null ? "-" : fmt(row.rejected_average_240m_pct)+"%" }}</template></el-table-column>
            <el-table-column label="超额及95%区间" min-width="145"><template #default="{ row }">{{ row.selection_edge_240m_pct == null ? "-" : fmt(row.selection_edge_240m_pct)+"%" }} <span class="hint">{{ row.selection_edge_95ci ? "["+fmt(row.selection_edge_95ci[0])+", "+fmt(row.selection_edge_95ci[1])+"]" : "" }}</span></template></el-table-column>
            <el-table-column prop="interpretation" label="观察结论" min-width="180" />
          </el-table>
          <div class="hint">{{ rollingWatchlistReview.note }}</div>
        </div>
      </div>
      <div class="hint">保存后，自动策略扫描只扫描这10只转债；未配置或所选债券不在有效行情池时，自动开仓扫描将保持关闭。调整监控池前建议先停止模拟引擎。</div>
    </el-card>

    <el-card shadow="never" class="preflight-card">
      <template #header><div class="card-title"><b>启动前检查</b><el-tag :type="canStartEngine ? 'success' : 'warning'">{{ startupChecks.filter(x => x.passed).length }}/{{ startupChecks.length }} 项通过</el-tag></div></template>
      <div class="preflight-grid">
        <div v-for="item in startupChecks" :key="item.label" class="preflight-item">
          <el-tag size="small" :type="item.passed ? 'success' : 'danger'">{{ item.passed ? "通过" : "未通过" }}</el-tag>
          <div><b>{{ item.label }}</b><span>{{ item.passed ? "检查通过" : item.reason }}</span>
            <el-popover v-if="item.evidence && Object.keys(item.evidence).length" trigger="click" placement="left" width="360">
              <template #reference><el-button link type="primary" size="small">诊断证据</el-button></template>
              <pre class="preflight-evidence">{{ JSON.stringify(item.evidence, null, 2) }}</pre>
            </el-popover>
            <el-button v-if="!item.passed" link type="warning" size="small"
              @click="locatePreflight(item)">定位处理</el-button>
          </div>
        </div>
      </div>
    </el-card>

    <div id="paper-method-accounts">
      <PaperMethodAccountsPanel :methods="paperMethods" :accounts="paperAccounts"
        :engine-running="Boolean(engine?.running)" :saving="actionLoading" @save="savePaperMethods" />
    </div>

    <PaperDailyReportPanel :report="dailyReport" />

    <el-card id="paper-index-regime" shadow="never" class="index-regime-card">
      <div class="index-regime-head">
        <b>创业板指数市场环境</b>
        <el-tag v-if="engine?.growth_index_gate?.risk_off" type="danger">15分钟MACD绿区 · 风险收缩</el-tag>
        <el-tag v-else-if="engine?.growth_index_gate?.buy_environment" type="success">15分钟MACD红区且放量</el-tag>
        <el-tag v-else type="warning">环境未确认 · 禁止新开仓</el-tag>
      </div>
      <div class="index-regime-grid">
        <div>
          <span class="metric-label">15分钟 MACD</span>
          <strong>{{ engine?.growth_index_gate?.index_15m?.hist == null ? "-" : fmt(engine.growth_index_gate.index_15m.hist, 4) }}</strong>
          <small>{{ engine?.growth_index_gate?.index_15m?.regime === "red" ? "红区" : engine?.growth_index_gate?.index_15m?.regime === "green" ? "绿区" : "未知/中性" }}</small>
        </div>
        <div>
          <span class="metric-label">15分钟量比</span>
          <strong>{{ engine?.growth_index_gate?.index_15m?.volume_ratio == null ? "-" : fmt(engine.growth_index_gate.index_15m.volume_ratio, 2) + "x" }}</strong>
          <small>{{ engine?.growth_index_gate?.index_15m?.volume_confirmed ? "放量确认" : "未放量" }}</small>
        </div>
        <div>
          <span class="metric-label">5分钟 MACD</span>
          <strong>{{ engine?.growth_index_gate?.index_5m?.hist == null ? "-" : fmt(engine.growth_index_gate.index_5m.hist, 4) }}</strong>
          <small>{{ engine?.growth_index_gate?.five_minute_warning ? "绿区变盘预警" : "未触发绿区预警" }}</small>
        </div>
        <div>
          <span class="metric-label">指数数据时间</span>
          <strong class="index-time">{{ engine?.growth_index_gate?.index_15m?.datetime || "-" }}</strong>
          <small>代码 399006 · 创业板指</small>
        </div>
      </div>
      <div class="hint index-regime-reason">{{ engine?.growth_index_gate?.reason || "启动模拟引擎后获取创业板指数状态" }}</div>
    </el-card>

    <div class="metric-grid">
      <el-card shadow="never" class="metric">
        <span class="metric-label">今日策略信号</span><strong>{{ todayStats.signals ?? summary?.counts?.signal ?? 0 }}</strong>
      </el-card>
      <el-card shadow="never" class="metric">
        <span class="metric-label">今日模拟成交</span><strong>{{ todayStats.fills ?? 0 }}</strong>
      </el-card>
      <el-card shadow="never" class="metric">
        <span class="metric-label">今日风控拦截</span><strong>{{ todayStats.risk_rejects ?? summary?.counts?.risk_reject ?? 0 }}</strong>
      </el-card>
      <el-card shadow="never" class="metric">
        <span class="metric-label">当前模拟持仓</span><strong>{{ openPositions.length }}</strong>
      </el-card>
      <el-card shadow="never" class="metric">
        <span class="metric-label">今日已实现盈亏</span>
        <strong :class="realizedPnl >= 0 ? 'up' : 'down'">{{ fmt(realizedPnl) }}</strong>
      </el-card>
      <el-card shadow="never" class="metric">
        <span class="metric-label">当前持仓浮动盈亏</span>
        <strong :class="floatingPnl >= 0 ? 'up' : 'down'">{{ fmt(floatingPnl) }}</strong>
      </el-card>
    </div>

    </div>
    <div v-show="workspaceTab === 'manual'" class="paper-tab-content">
    <el-card shadow="never" class="manual-accounts">
      <template #header>
        <div class="card-title">
          <b>手动模拟账户</b>
          <div class="head-actions">
            <span class="hint">独立于策略自动模拟账本 · 不连接真实券商</span>
            <el-button size="small" type="primary" :loading="actionLoading" @click="createManualAccount">新建虚拟账户</el-button>
          </div>
        </div>
      </template>
      <div v-if="manualAccounts.length" class="account-grid">
        <div v-for="a in manualAccounts" :key="a.account_id" class="account-item">
          <div class="account-name">{{ a.account_name }}</div>
          <div class="account-equity">{{ fmt(a.equity) }} <span>总权益</span></div>
          <div class="account-stats">
            <span>可用资金 {{ fmt(a.available_cash) }}</span>
            <span>持仓市值 {{ fmt(a.market_value) }}</span>
            <span>浮动盈亏 <b :class="Number(a.unrealized_pnl) >= 0 ? 'up' : 'down'">{{ fmt(a.unrealized_pnl) }}</b></span>
            <span>已实现盈亏 {{ fmt(a.realized_pnl) }}</span>
          </div>
          <div v-if="a.positions?.length" class="account-positions">
            <div v-for="p in a.positions" :key="p.code">
              <b>{{ p.code }}</b><span>{{ p.quantity }}张</span>
              <span>成本 {{ fmt(p.average_cost,3) }}</span>
              <span>估值 {{ fmt(p.last_price,3) }}</span>
              <el-tag size="small" :type="p.quote_stale ? 'warning' : 'success'">{{ p.quote_stale ? "行情过期/沿用旧价" : "本地行情" }}</el-tag>
            </div>
          </div>
        </div>
      </div>
      <el-empty v-else description="尚未创建手动模拟账户；创建后可独立记录手动交易资金和持仓" :image-size="48" />
      <div class="hint account-note">持仓市值优先使用本地最新1分钟Bar收盘价（缺失时回退15分钟Bar）；超过30分钟未更新会标记行情过期，不把旧价格伪装成实时行情。</div>
    </el-card>

    <el-card shadow="never" class="manual-trading-card">
      <template #header>
        <div class="card-title">
          <b>手动模拟交易</b>
          <div class="head-actions">
            <span class="hint">限价委托 · 交易时段自动按15分钟Bar撮合 · 最大参与率5%</span>
            <el-button size="small" :loading="actionLoading" @click="matchManualOrders">撮合待处理委托</el-button>
          </div>
        </div>
      </template>
      <el-form :model="manualForm" inline label-width="72px" class="manual-order-form">
        <el-form-item label="模拟账户">
          <el-select v-model="manualForm.account_id" placeholder="选择账户" style="width:190px">
            <el-option v-for="a in manualAccounts" :key="a.account_id" :label="a.account_name" :value="a.account_id" />
          </el-select>
        </el-form-item>
        <el-form-item label="转债">
          <el-select v-model="manualForm.code" filterable placeholder="从可转债池选择" style="width:220px" @change="onManualCodeChange">
            <el-option v-for="b in bondOptions" :key="b.code" :label="`${b.code} ${b.name}`" :value="b.code" />
          </el-select>
        </el-form-item>
        <el-form-item label="方向">
          <el-radio-group v-model="manualForm.side" size="small">
            <el-radio-button value="BUY">买入</el-radio-button>
            <el-radio-button value="SELL">卖出</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="限价">
          <el-input-number v-model="manualForm.limit_price" :min="0.01" :precision="3" :step="0.001" />
        </el-form-item>
        <el-form-item v-if="manualForm.side === 'BUY'" label="止损价">
          <el-input-number v-model="manualForm.stop_price" :min="0.01" :max="Math.max(0.01, manualForm.limit_price - 0.001)" :precision="3" :step="0.001" />
        </el-form-item>
        <el-form-item label="数量">
          <el-input-number v-model="manualForm.quantity" :min="10" :step="10" :precision="0" />
        </el-form-item>
        <el-form-item label="交易理由">
          <el-input v-model="manualForm.reason" maxlength="240" placeholder="可选：超跌反弹/止损/结构破位" style="width:220px" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="actionLoading" :disabled="!manualAccounts.length || !bondOptions.length" @click="submitManualOrder">提交模拟委托</el-button>
        </el-form-item>
      </el-form>
      <div v-if="manualForm.side === 'BUY'" class="manual-risk-preview" :class="{ 'risk-over': manualRiskEstimate && !manualRiskEstimate.within }">
        <template v-if="manualRiskEstimate">
          预计单笔风险 {{ fmt(manualRiskEstimate.amount) }} 元（{{ (manualRiskEstimate.pct * 100).toFixed(2) }}%），
          账户2%风险预算 {{ fmt(manualRiskEstimate.budget) }} 元
          <b>{{ manualRiskEstimate.within ? "风险预算内" : "超过风险上限" }}</b>
        </template>
        <span v-else>请填写低于买入限价的止损价，系统按止损价差、双边费用和滑点估算单笔风险</span>
      </div>
      <div class="hint manual-note">提交时记录当前时间；自动模拟引擎在交易时段每15秒读取本地行情数据库撮合，亦可手动触发。成交Bar必须晚于委托信号时间。买单冻结资金，卖单冻结可卖持仓；部分成交会继续等待后续Bar。买入成交后自动建立保护止损；后续本地分钟Bar触及止损价时按成交量上限模拟卖出，跳空低开按开盘价并计入不利滑点。若本地行情或成交量口径不可信，止损会保持触发待执行并显示告警，不伪造成交。</div>
      <el-table v-if="manualOrders.length" :data="manualOrders.slice(0,30)" size="small" stripe>
        <el-table-column prop="created_at" label="创建时间" min-width="145" />
        <el-table-column label="代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="openBondKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
        <el-table-column label="方向" width="70"><template #default="{ row }">{{ row.side === "BUY" ? "买入" : "卖出" }}</template></el-table-column>
        <el-table-column label="限价" width="85" align="right"><template #default="{ row }">{{ fmt(row.limit_price,3) }}</template></el-table-column>
        <el-table-column label="止损价" width="85" align="right"><template #default="{ row }">{{ row.stop_price == null ? "-" : fmt(row.stop_price,3) }}</template></el-table-column>
        <el-table-column label="风险" width="95" align="right"><template #default="{ row }">{{ row.risk_amount == null ? "-" : fmt(row.risk_amount) }}</template></el-table-column>
        <el-table-column label="止损执行" width="115"><template #default="{ row }">
          <el-tag v-if="row.stop_status === 'filled'" size="small" type="success">已止损</el-tag>
          <el-tag v-else-if="row.stop_status === 'triggered'" size="small" type="danger">触发待执行</el-tag>
          <el-tag v-else-if="row.stop_status === 'active'" size="small" type="warning">保护中</el-tag>
          <span v-else class="hint">{{ row.stop_status === 'waiting_buy_fill' ? '待买入成交' : '-' }}</span>
        </template></el-table-column>
        <el-table-column label="委托/成交" width="110" align="right"><template #default="{ row }">{{ row.requested_quantity }} / {{ row.filled_quantity }}</template></el-table-column>
        <el-table-column label="状态" width="90"><template #default="{ row }"><el-tag size="small" :type="row.status === 'filled' ? 'success' : row.status === 'cancelled' || row.status === 'expired' ? 'info' : 'warning'">{{ row.status }}</el-tag></template></el-table-column>
        <el-table-column label="操作" width="80">
          <template #default="{ row }"><el-button v-if="['pending','partial'].includes(row.status)" size="small" type="danger" link @click="cancelManualOrder(row.order_id)">撤单</el-button><span v-else class="hint">-</span></template>
        </el-table-column>
      </el-table>
      <el-empty v-else description="暂无手动模拟委托" :image-size="42" />
      <el-divider content-position="left">成交回报</el-divider>
      <el-table v-if="manualFills.length" :data="manualFills.slice(0,30)" size="small" stripe>
        <el-table-column label="成交时间" min-width="145"><template #default="{ row }">{{ String(row.bar_at || "-").replace("T"," ").slice(0,19) }}</template></el-table-column>
        <el-table-column label="代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="openBondKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
        <el-table-column label="方向" width="70"><template #default="{ row }">{{ row.stop_loss ? "止损卖出" : row.side === "BUY" ? "买入" : "卖出" }}</template></el-table-column>
        <el-table-column label="成交价" width="85" align="right"><template #default="{ row }">{{ fmt(row.price,3) }}</template></el-table-column>
        <el-table-column prop="quantity" label="数量" width="80" align="right" />
        <el-table-column label="费用" width="85" align="right"><template #default="{ row }">{{ fmt(row.fee) }}</template></el-table-column>
        <el-table-column label="滑点" width="80" align="right"><template #default="{ row }">{{ (Number(row.slippage || 0) * 100).toFixed(3) }}%</template></el-table-column>
      </el-table>
      <el-empty v-else description="暂无成交回报" :image-size="36" />
    </el-card>

    </div>
    <div v-show="workspaceTab === 'auto'" class="paper-tab-content">
    <div class="pl-grid">
      <el-card shadow="never" class="pl-card">
        <template #header><div class="card-title"><b>策略审批与执行范围</b><el-tag size="small">{{ approvals.length }} 个审批项</el-tag></div></template>
        <div v-if="!approvals.length" class="empty">
          尚无已批准策略。请先在策略回测与融合策略中完成样本外验证、模拟验证和人工审批。
        </div>
        <div v-for="a in approvals" :key="`${a.strategy_id}-${a.regime || ''}`" class="ap-row">
          <div class="ap-main"><b>{{ a.strategy_id }}</b><span class="hint">{{ a.regime || "市场状态未标注" }}</span></div>
          <el-tag :type="a.gate?.passed ? 'success' : 'warning'" size="small">
            {{ a.gate?.passed ? "门禁通过" : "待验证/未达标" }}</el-tag>
          <span class="hint">{{ a.gate?.stats?.paper_days ?? 0 }}天 /
            {{ a.gate?.stats?.closed_trades ?? 0 }}笔 /
            胜率{{ a.gate?.stats?.win_rate != null ? (a.gate.stats.win_rate * 100).toFixed(0) + "%" : "-" }}</span>
        </div>
        <el-divider />
        <div class="hint">策略定义：{{ strategies.length }} 个</div>
        <div class="strategy-names">{{ strategies.slice(0, 10).map(s =>
          s.name || s.strategy_id || s.id).join("、") || "暂无可用策略定义" }}</div>
      </el-card>

      <el-card shadow="never" class="pl-card">
        <template #header><div class="card-title"><b>当前模拟持仓</b><el-tag size="small">{{ openPositions.length }} 只</el-tag></div></template>
        <el-table v-if="openPositions.length" :data="openPositions" size="small" stripe>
          <el-table-column label="转债代码" min-width="110"><template #default="{ row }"><el-button link type="primary" @click="openBondKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column label="剩余数量" width="85" align="right">
            <template #default="{ row }">{{ row.remaining_quantity ?? row.quantity }}</template>
          </el-table-column>
          <el-table-column label="开仓价" width="85" align="right">
            <template #default="{ row }">{{ fmt(row.entry_price, 3) }}</template>
          </el-table-column>
          <el-table-column label="现价" width="100" align="right">
            <template #default="{ row }">
              <span>{{ row.last_price == null ? "-" : fmt(row.last_price, 3) }}</span>
              <el-tag v-if="row.quote_stale" size="small" type="warning">过期</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="浮动盈亏" width="105" align="right">
            <template #default="{ row }">
              <span v-if="row.unrealized_pnl != null" :class="Number(row.unrealized_pnl) >= 0 ? 'up' : 'down'">{{ fmt(row.unrealized_pnl) }}</span>
              <span v-else>-</span>
            </template>
          </el-table-column>
          <el-table-column label="止损/止盈/风险" min-width="145">
            <template #default="{ row }">
              <div>止损 {{ positionStopLossPrice(row) == null ? "-" : fmt(positionStopLossPrice(row), 3) }}</div>
              <div class="hint">止盈 {{ row.take_profit_price == null ? "-" : fmt(row.take_profit_price, 3) }}</div>
              <el-tag size="small" :type="positionRiskTagType(row)">
                {{ positionRiskLabel(row) }}
              </el-tag>
              <div v-if="row.risk_message" class="hint">{{ row.risk_message }}</div>
            </template>
          </el-table-column>
          <el-table-column label="开仓时间" min-width="130">
            <template #default="{ row }">{{ String(row.entry_at || "-").replace("T", " ").slice(0, 16) }}</template>
          </el-table-column>
          <el-table-column label="策略" min-width="100">
            <template #default="{ row }">{{ row.strategy_id || "-" }}</template>
          </el-table-column>
        </el-table>
        <el-empty v-else description="暂无模拟持仓；策略信号成交后将在此展示" :image-size="56" />
        <div v-if="closedPositions.length" class="hint closed-hint">历史平仓记录：{{ closedPositions.length }} 笔</div>
      </el-card>
    </div>

    <el-card shadow="never" class="events-card">
      <template #header><div class="card-title"><b>模拟委托队列</b><el-tag size="small">{{ activeOrders.length }} 笔待处理</el-tag></div></template>
      <el-table v-if="orders.length" :data="orders.slice(0, 30)" size="small" stripe>
        <el-table-column label="信号时间" min-width="145"><template #default="{ row }">{{ String(row.signal_at || "-").replace("T", " ").slice(0, 19) }}</template></el-table-column>
        <el-table-column label="代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="openBondKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
        <el-table-column label="方向" width="75"><template #default="{ row }">{{ row.side === "SELL" ? "卖出" : "买入" }}</template></el-table-column>
        <el-table-column label="委托数量" width="85" align="right"><template #default="{ row }">{{ row.requested_quantity }}</template></el-table-column>
        <el-table-column label="已成交" width="85" align="right"><template #default="{ row }">{{ row.filled_quantity || 0 }}</template></el-table-column>
        <el-table-column label="状态" width="90"><template #default="{ row }"><el-tag size="small" :type="row.status === 'filled' ? 'success' : (row.status === 'expired' ? 'info' : 'warning')">{{ row.status }}</el-tag></template></el-table-column>
        <el-table-column label="失效时间" min-width="145"><template #default="{ row }">{{ String(row.expires_at || "-").replace("T", " ").slice(0, 19) }}</template></el-table-column>
        <el-table-column label="操作" width="135">
          <template #default="{ row }">
            <el-button link type="primary" size="small" :loading="orderTraceLoading"
              @click="viewPaperOrderTrace(row.order_id)">追踪</el-button>
            <el-button v-if="row.status === 'pending'" link type="danger" size="small"
              :disabled="actionLoading" @click="cancelPaperOrder(row.order_id)">撤单</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-else description="暂无模拟委托" :image-size="48" />
    </el-card>

    <el-card shadow="never" class="events-card">
      <template #header><div class="card-title"><b>模拟交易事件流水</b><span class="hint">最近50条 · 信号、成交、退出与未成交原因</span></div></template>
      <el-table v-if="eventRows.length" :data="eventRows" size="small" stripe>
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="event-evidence">
              <b>策略决策证据</b>
              <div class="hint">策略 {{ row.payload?.strategy_id || row.strategy_id || "-" }} · 版本 {{ row.payload?.strategy_version || "-" }} · 数据模式 {{ row.payload?.decision?.behavior?.runtime?.data_mode || "shared_causal_runtime" }}</div>
              <pre>{{ JSON.stringify(row.payload?.decision?.behavior?.evidence || row.payload?.decision || row.payload || {}, null, 2) }}</pre>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="时间" min-width="145">
          <template #default="{ row }">{{ String(row.occurred_at || "-").replace("T", " ").slice(0, 19) }}</template>
        </el-table-column>
        <el-table-column label="事件" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="row.event_type === 'exit' ? 'warning' :
              (row.event_type === 'no_fill' ? 'info' : 'primary')">{{ eventLabel(row.event_type) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="openBondKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
        <el-table-column label="价格" width="90" align="right">
          <template #default="{ row }">{{ fmt(row.price, 3) }}</template>
        </el-table-column>
        <el-table-column prop="quantity" label="数量" width="75" align="right" />
        <el-table-column label="盈亏" width="95" align="right">
          <template #default="{ row }"><span :class="Number(row.pnl) >= 0 ? 'up' : 'down'">
            {{ row.pnl == null ? "-" : fmt(row.pnl) }}</span></template>
        </el-table-column>
        <el-table-column prop="market_regime" label="市场环境" width="95" />
        <el-table-column prop="reason" label="原因/说明" min-width="220" show-overflow-tooltip />
      </el-table>
      <el-empty v-else description="暂无模拟事件" :image-size="56" />
    </el-card>
    </div>
  </div>
  <el-drawer v-model="orderTraceVisible" title="模拟委托全链路追踪" size="560px">
    <template v-if="orderTrace">
      <el-descriptions :column="2" border size="small">
        <el-descriptions-item label="委托编号">{{ orderTrace.order?.order_id }}</el-descriptions-item>
        <el-descriptions-item label="状态">{{ orderTrace.order?.status }}</el-descriptions-item>
        <el-descriptions-item label="转债">{{ orderTrace.order?.code }}</el-descriptions-item>
        <el-descriptions-item label="方向">{{ orderTrace.order?.side }}</el-descriptions-item>
        <el-descriptions-item label="委托数量">{{ orderTrace.order?.requested_quantity }}</el-descriptions-item>
        <el-descriptions-item label="已成交">{{ orderTrace.order?.filled_quantity }}</el-descriptions-item>
        <el-descriptions-item label="策略版本">{{ orderTrace.order?.strategy_id }}@{{ orderTrace.order?.strategy_version }}</el-descriptions-item>
        <el-descriptions-item label="市场状态">{{ orderTrace.order?.market_regime }}</el-descriptions-item>
      </el-descriptions>
      <el-alert :type="orderTrace.audit_complete ? 'success' : 'warning'" :closable="false"
        :title="orderTrace.audit_complete ? '审计链路完整' : '审计链路存在缺项'" />
      <div class="hint">创建事件 {{ orderTrace.audit_checks?.created_event_present ? "已记录" : "缺失" }} ·
        成交数量核对 {{ orderTrace.audit_checks?.fill_quantity_matches ? "一致" : "不一致" }} ·
        持仓关联 {{ orderTrace.audit_checks?.position_linked ? "正常" : "缺失" }}</div>
      <h4>订单生命周期</h4>
      <el-timeline>
        <el-timeline-item v-for="event in orderTrace.lifecycle_events || []" :key="event.event_id"
          :timestamp="String(event.occurred_at || '').replace('T',' ').slice(0,19)">
          <b>{{ event.event_type }}</b> · {{ event.reason }}
          <div class="hint">状态 {{ event.status }} · 成交 {{ event.filled_quantity }}/{{ event.requested_quantity }} · 剩余 {{ event.remaining_quantity }}</div>
        </el-timeline-item>
      </el-timeline>
      <h4>成交记录（{{ orderTrace.fills?.length || 0 }}）</h4>
      <el-table :data="orderTrace.fills || []" size="small">
        <el-table-column prop="bar_at" label="成交Bar" min-width="150" />
        <el-table-column prop="price" label="价格" width="85" />
        <el-table-column prop="quantity" label="数量" width="75" />
        <el-table-column prop="fee" label="费用" width="75" />
      </el-table>
      <h4>未成交原因（{{ orderTrace.no_fills?.length || 0 }}）</h4>
      <el-table :data="orderTrace.no_fills || []" size="small">
        <el-table-column prop="bar_at" label="Bar" min-width="150" />
        <el-table-column prop="reason" label="原因" min-width="180" />
      </el-table>
      <h4>关联决策事件（{{ orderTrace.related_decision_events?.length || 0 }}）</h4>
      <el-table :data="orderTrace.related_decision_events || []" size="small">
        <el-table-column prop="event_type" label="类型" width="85" />
        <el-table-column prop="occurred_at" label="时间" min-width="145" />
        <el-table-column prop="reason" label="原因" min-width="160" />
      </el-table>
      <h4>关联持仓</h4>
      <pre class="preflight-evidence">{{ JSON.stringify(orderTrace.position || {}, null, 2) }}</pre>
    </template>
  </el-drawer>
</template>

<style scoped>
.preflight-evidence { max-height:260px; overflow:auto; white-space:pre-wrap; word-break:break-word; font-size:11px; line-height:1.5; }

.rolling-review { margin-top:12px; padding-top:10px; border-top:1px dashed var(--el-border-color-lighter); }
.rolling-review > b { display:block; margin-bottom:8px; font-size:13px; }
.watchlist-review { margin-top:12px; padding-top:12px; border-top:1px solid var(--el-border-color-lighter); }
.review-metrics { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; margin:10px 0; }
.review-metrics > div { display:flex; flex-direction:column; gap:4px; padding:8px; background:var(--el-fill-color-lighter); border-radius:6px; }
.review-metrics span { color:var(--el-text-color-secondary); font-size:11px; }
.review-metrics b { font-size:15px; font-variant-numeric:tabular-nums; }

.pl-page { padding: 4px 0 24px; display: flex; flex-direction: column; gap: 12px; }
.paper-workspace-tabs { margin: 2px 0 -8px; }
.paper-workspace-tabs :deep(.el-tabs__header) { margin-bottom: 8px; }
.tab-intro { color:var(--el-text-color-secondary); font-size:12px; padding:0 2px 4px; }
.paper-tab-content { display:flex; flex-direction:column; gap:12px; min-width:0; }
.pl-head, .head-actions, .engine-row, .engine-state, .card-title { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
.pl-head { justify-content:space-between; }
.pl-head h2 { margin:0 0 4px; font-size:18px; color:var(--el-text-color-primary); }
.hint { color:var(--el-text-color-secondary); font-size:12px; }
.engine-row { justify-content:space-between; }
.engine-error { color:var(--el-color-danger); margin-top:8px; font-size:12px; }
.watchlist-controls { display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin:12px 0; }
.selection-preview { margin:10px 0; padding:10px; border:1px solid var(--el-border-color-lighter); border-radius:8px; }
.selection-summary { display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin-bottom:8px; }
.selection-summary .hint { flex:1; min-width:180px; }
.preflight-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.preflight-item { display:flex; align-items:flex-start; gap:10px; padding:9px; border-radius:7px; background:var(--el-fill-color-lighter); min-width:0; }
.preflight-item > div { display:flex; flex-direction:column; gap:3px; min-width:0; }
.preflight-item b { font-size:12px; color:var(--el-text-color-primary); }
.preflight-item span { font-size:11px; color:var(--el-text-color-secondary); line-height:1.45; overflow-wrap:anywhere; }
@media (max-width:620px) { .preflight-grid { grid-template-columns:1fr; } }
.index-regime-card { border-left:3px solid var(--el-color-primary); }
.daily-metric-grid { display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:10px; }
.daily-metric-grid > div { display:flex; flex-direction:column; gap:6px; padding:10px; border-radius:7px; background:var(--el-fill-color-lighter); min-width:0; }
.daily-metric-grid span { color:var(--el-text-color-secondary); font-size:11px; }
.daily-metric-grid b { color:var(--el-text-color-primary); font-size:17px; overflow-wrap:anywhere; font-variant-numeric:tabular-nums; }
.daily-report-columns { display:grid; grid-template-columns:1fr 1fr; gap:14px; margin-top:14px; }
.daily-report-columns > div { min-width:0; }
.daily-report-columns > div > b { display:block; margin-bottom:8px; font-size:13px; }
@media (max-width:1100px) { .daily-metric-grid { grid-template-columns:repeat(3,minmax(0,1fr)); } }
@media (max-width:700px) { .daily-metric-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } .daily-report-columns { grid-template-columns:1fr; } }
.index-regime-head { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; }
.index-regime-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:14px; margin-top:14px; }
.index-regime-grid > div { display:flex; flex-direction:column; gap:5px; min-width:0; }
.index-regime-grid strong { font-size:17px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.index-regime-grid small { color:var(--el-text-color-secondary); }
.index-time { font-size:12px !important; }
.index-regime-reason { margin-top:12px; line-height:1.6; }
@media (max-width:760px) { .index-regime-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
.metric-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; }
.metric { min-width:0; }
.metric :deep(.el-card__body) { display:flex; flex-direction:column; gap:8px; }
.metric-label { color:var(--el-text-color-secondary); font-size:12px; }
.metric strong { font-size:22px; font-variant-numeric:tabular-nums; }
.pl-grid { display:grid; grid-template-columns:1fr 1.2fr; gap:12px; }
.account-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(250px,1fr)); gap:10px; }
.account-item { border:1px solid var(--el-border-color-lighter); border-radius:8px; padding:12px; min-width:0; }
.account-name { font-weight:600; margin-bottom:8px; }
.account-equity { font-size:22px; font-weight:700; font-variant-numeric:tabular-nums; }
.account-equity span { font-size:12px; font-weight:400; color:var(--el-text-color-secondary); }
.account-stats { display:grid; grid-template-columns:1fr 1fr; gap:6px; margin-top:10px; color:var(--el-text-color-secondary); font-size:12px; }
.account-note { margin-top:10px; }
.account-positions { border-top:1px dashed var(--el-border-color-lighter); margin-top:10px; padding-top:8px; display:flex; flex-direction:column; gap:5px; font-size:12px; }
.account-positions > div { display:flex; flex-wrap:wrap; gap:10px; color:var(--el-text-color-secondary); }
.account-positions b { color:var(--el-text-color-primary); }
.manual-order-form { display:flex; flex-wrap:wrap; align-items:flex-start; }
.manual-note { margin:0 0 10px; line-height:1.6; }
.manual-risk-preview { margin:0 0 10px; padding:8px 10px; border:1px solid var(--el-border-color-lighter); border-radius:6px; color:var(--el-text-color-regular); font-size:12px; }
.manual-risk-preview b { margin-left:8px; color:var(--el-color-success); }
.manual-risk-preview.risk-over { border-color:var(--el-color-danger-light-5); color:var(--el-color-danger); }
.manual-risk-preview.risk-over b { color:var(--el-color-danger); }
.pl-card { min-width:0; }
.card-title { justify-content:space-between; }
.ap-row { display:flex; align-items:center; gap:10px; padding:8px 0; border-bottom:1px dashed var(--el-border-color-lighter); flex-wrap:wrap; }
.ap-main { display:flex; flex-direction:column; min-width:120px; gap:3px; }
.strategy-names { margin-top:6px; color:var(--el-text-color-regular); font-size:12px; line-height:1.7; }
.empty { color:var(--el-text-color-secondary); font-size:12px; padding:12px 0; line-height:1.7; }
.closed-hint { margin-top:8px; }
.events-card { min-width:0; }
.event-evidence { padding:8px 14px; max-width:100%; }
.event-evidence b { color:var(--el-text-color-primary); font-size:13px; }
.event-evidence pre { max-height:260px; overflow:auto; padding:10px; margin:8px 0 0; border-radius:6px; background:var(--el-fill-color-lighter); color:var(--el-text-color-regular); font-size:11px; line-height:1.5; white-space:pre-wrap; overflow-wrap:anywhere; }
.up { color:var(--el-color-danger); } .down { color:var(--el-color-success); }
@media (max-width:1100px) { .pl-grid { grid-template-columns:1fr; } }
@media (max-width:760px) { .metric-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
</style>
