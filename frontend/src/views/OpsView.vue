<script setup lang="ts">
/** 系统运维（旧 ops tab）：服务卡片启停 + 预警历史 + 日志查看。 */
import { onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import { usePolling } from "@/composables/usePolling";
import { useRouter } from "vue-router";
import type { TradePosition, TradeStatus } from "@/api/types";

interface Service { name: string; label: string; running: boolean; detail: string }
const services = ref<Service[]>([]);
const alerts = ref<{ time: string; code: string; kind: string; detail: string }[]>([]);
const alertsAvailable = ref(false);
interface Feed { name: string; ok: boolean; latency_ms: number;
                 detail: string; stale_seconds: number | null }
const feeds = ref<Feed[]>([]);
const pinging = ref(false);
const router = useRouter();
const tradeStatus = ref<TradeStatus | null>(null);
const positions = ref<TradePosition[]>([]);
const orders = ref<{ id: number; ts: string; mode: string; side: string; code: string; name: string;
  ratio: string; status: string; msg: string; pending?: boolean }[]>([]);
const announcement = ref<{
  bonds_tracked: number; transport_complete_bonds: number; semantic_complete_bonds: number;
  bonds_with_errors: number; last_success_at: string | null; live_buy_gate: string;
} | null>(null);
const perf = ref<{
  process?: { rss_mb?: number; threads?: number };
  performance?: { metrics?: { name: string; count: number; p95_ms: number | null;
    last_ms: number | null; errors: number }[] };
} | null>(null);
const positionsError = ref("");
const brokerOrders = ref<{ trade_date: string; ts: string; code: string; name: string;
  side: string; price: number; num: number; status: string; order_no?: string; pending?: boolean }[]>([]);
const brokerDeals = ref<{ trade_date: string; ts: string; code: string; name: string;
  side: string; price: number; num: number; amount: number }[]>([]);
const brokerPending = ref<{ as_of: string | null; stale_seconds: number | null;
  orders: { code: string; name: string; side: string; price: number; num: number;
    status: string; ts: string; age_minutes: number | null; frozen: number }[];
  frozen_total: number; buy_frozen_amount: number } | null>(null);
const brokerSyncLog = ref<{ ts: string; kind: string; ok: boolean; msg: string }[]>([]);
const brokerSyncError = ref("");
const syncingScope = ref(false);
const dataScope = ref<{
  as_of: string; active_bond_count: number; unmapped_bond_count: number;
  unmapped_bond_codes: string[]; underlying_stock_count: number;
  mapped_stock_count: number; unmapped_stock_count: number; unmapped_stock_codes: string[];
  sector_count: number; sector_names: string[];
  maintenance?: {
    enabled: boolean; running: boolean; phase: string; last_started_at: string | null;
    last_success_at: string | null; last_error: string | null; attempts: number;
    successes: number; failures: number; next_run_at: string | null; retry_in_seconds: number | null;
  };
} | null>(null);
const scopeActionLoading = ref(false);

// 需求3：行情同步周期设置（10/20/30 秒），保存后立即触发一次全量同步
const quoteInterval = ref(10);
const quoteIntervalValid = ref<number[]>([10, 20, 30]);
const quoteIntervalLoading = ref(false);
async function loadQuoteInterval() {
  try {
    const d = await apiGet<{ interval: number; valid: number[] }>("/api/ops/quote-interval");
    quoteInterval.value = d.interval;
    quoteIntervalValid.value = d.valid || [10, 20, 30];
  } catch { /* 静默：轮询页失败不打扰 */ }
}
async function saveQuoteInterval(seconds: number) {
  quoteIntervalLoading.value = true;
  try {
    const d = await apiPost<{ ok: boolean; msg: string }>("/api/ops/quote-interval", { seconds });
    ElMessage.success(d.msg || `行情同步周期已设为 ${seconds} 秒`);
    quoteInterval.value = seconds;
  } catch (e) {
    ElMessage.error((e as Error).message);
    loadQuoteInterval();   // 失败回滚显示
  } finally {
    quoteIntervalLoading.value = false;
  }
}

// 预警保留时长可配置（1/6/12/24/48/72/168 小时），保存后立即执行一轮清理
const alertRetention = ref(24);
const alertRetentionChoices = ref<number[]>([1, 6, 12, 24, 48, 72, 168]);
const alertRetentionLoading = ref(false);
async function loadAlertRetention() {
  try {
    const d = await apiGet<{ hours: number; choices: number[] }>("/api/alerts/retention");
    alertRetention.value = d.hours;
    alertRetentionChoices.value = d.choices;
  } catch { /* 静默：轮询页失败不打扰 */ }
}
async function saveAlertRetention(hours: number) {
  alertRetentionLoading.value = true;
  try {
    const d = await apiPost<{ ok: boolean; msg: string }>("/api/alerts/retention", { hours });
    ElMessage.success(d.msg || `预警保留时长已设为 ${hours} 小时`);
    alertRetention.value = hours;
  } catch (e) {
    ElMessage.error((e as Error).message);
    loadAlertRetention();   // 失败回滚显示
  } finally {
    alertRetentionLoading.value = false;
  }
}

async function scopeAction(action: "start" | "stop" | "retry") {
  scopeActionLoading.value = true;
  try {
    const result = await apiPost<{ ok: boolean; maintenance: NonNullable<typeof dataScope.value>["maintenance"] }>(
      `/api/ops/data-scope/${action}`);
    if (action === "stop" && !result.ok) {
      ElMessage.warning("任务尚未停止：当前同步操作仍在执行，请稍后检查状态");
    } else {
      ElMessage.success(action === "start" ? "数据范围自动维护已启动"
        : action === "stop" ? "数据范围自动维护已停止" : "已触发数据范围维护重试");
    }
    await loadDashboard();
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    scopeActionLoading.value = false;
  }
}

async function syncDataScope() {
  syncingScope.value = true;
  try {
    await apiPost("/api/ops/data-scope/sync");
    ElMessage.success("可转债档案与关联正股行业范围已刷新");
    await loadDashboard();
  } catch (error) {
    ElMessage.error((error as Error).message);
  } finally {
    syncingScope.value = false;
  }
}

async function pingFeeds() {
  pinging.value = true;
  try {
    const d = await apiGet<{ feeds: Feed[] }>("/api/ops/datafeeds");
    feeds.value = d.feeds;
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  pinging.value = false;
}

async function loadAll() {
  try {
    const ov = await apiGet<{ services: Service[] }>("/api/ops/overview");
    services.value = ov.services || [];
  } catch { /* 静默 */ }
  try {
    const a = await apiGet<{ items: typeof alerts.value; available: boolean }>("/api/ops/alerts?limit=100");
    alerts.value = a.items || [];
    alertsAvailable.value = a.available;
  } catch { /* 静默 */ }
  await loadDashboard();
}

async function loadDashboard() {
  const results = await Promise.allSettled([
    apiGet<TradeStatus>("/api/trade/status"),
    apiGet<TradePosition[]>("/api/trade/positions"),
    apiGet<typeof orders.value>("/api/trade/orders"),
    apiGet<typeof announcement.value>("/api/data/announcements/status"),
    apiGet<NonNullable<typeof perf.value>>("/api/ops/performance"),
    apiGet<typeof brokerOrders.value>("/api/em/orders?limit=50"),
    apiGet<typeof brokerDeals.value>("/api/em/deals?limit=50"),
    apiGet<NonNullable<typeof brokerPending.value>>("/api/em/pending-orders"),
    apiGet<typeof brokerSyncLog.value>("/api/em/sync-log?limit=20"),
    apiGet<NonNullable<typeof dataScope.value>>("/api/ops/data-scope"),
  ]);
  if (results[0].status === "fulfilled") tradeStatus.value = results[0].value;
  if (results[1].status === "fulfilled") {
    positions.value = results[1].value || [];
    positionsError.value = "";
  } else {
    positionsError.value = "持仓刷新失败，保留上次成功快照";
  }
  if (results[2].status === "fulfilled") orders.value = results[2].value || [];
  if (results[3].status === "fulfilled") announcement.value = results[3].value;
  if (results[4].status === "fulfilled") perf.value = results[4].value;
  if (results[5].status === "fulfilled") brokerOrders.value = results[5].value || [];
  if (results[6].status === "fulfilled") brokerDeals.value = results[6].value || [];
  if (results[7].status === "fulfilled") {
    brokerPending.value = results[7].value;
    brokerSyncError.value = "";
  } else {
    brokerSyncError.value = "券商委托/成交同步状态不可读取，不能将空列表视为无在途委托";
  }
  if (results[8].status === "fulfilled") brokerSyncLog.value = results[8].value || [];
  if (results[9].status === "fulfilled") dataScope.value = results[9].value;
}

const stalePositions = () => positions.value.filter(p =>
  p.stale_seconds == null || p.stale_seconds > 300).length;
const totalPnl = () => positions.value.reduce((sum, p) => sum + (p.pnl_amt ?? 0), 0);
const pendingOrders = () => orders.value.filter(o =>
  o.pending || /在途|待报|已报|部分成交/.test(o.status || "")).length;

async function toggle(name: string, action: "start" | "stop" | "restart") {
  await apiPost(`/api/ops/service/${name}/${action}`);
  loadAll();
}

async function resolveUncertainOrder(row: typeof orders.value[number], resolution: "submitted" | "not_submitted") {
  const resolutionText = resolution === "submitted"
    ? "已在券商客户端确认该委托存在"
    : "已在券商客户端确认该委托不存在";
  try {
    const { value } = await ElMessageBox.prompt(
      `请先核对券商客户端当日委托和成交列表。当前选择：${resolutionText}。请填写核对依据（至少8个字符）。`,
      "人工核实实盘委托状态",
      { confirmButtonText: "提交核实记录", cancelButtonText: "取消", inputType: "textarea",
        inputValidator: value => value.trim().length >= 8 || "请填写至少8个字符的核对依据" },
    );
    await apiPost(`/api/trade/orders/${row.id}/resolve`, {
      confirm: true, resolution, reason: value,
    });
    ElMessage.success("人工核实结果已记录");
    await loadDashboard();
  } catch (error) {
    if (error !== "cancel" && error !== "close") ElMessage.error((error as Error).message);
  }
}

const logText = ref("");
const logName = ref("app");

async function viewLog(name: string) {
  logName.value = name;
  try {
    const d = await apiGet<{ content?: string; lines?: string[] }>(`/api/ops/logs/${name}?lines=100`);
    logText.value = (d.lines || []).join("\n") || d.content || "";
  } catch (e) {
    logText.value = (e as Error).message;
  }
}

onMounted(() => {
  loadAll();
  loadQuoteInterval();
  loadAlertRetention();
  viewLog("app");
  pingFeeds();
  usePolling(loadAll, 10000).start();
});
</script>

<template>
  <el-row :gutter="12">
    <el-col :span="8" v-for="s in services" :key="s.name">
      <el-card shadow="never">
        <div style="display:flex; justify-content:space-between; align-items:center">
          <b>{{ s.label }}</b>
          <el-tag :type="s.running ? 'success' : 'danger'" size="small">{{ s.running ? "运行中" : "已停止" }}</el-tag>
        </div>
        <div class="hint">{{ s.detail }}</div>
        <div style="margin-top:8px">
          <el-button size="small" :disabled="s.running" @click="toggle(s.name, 'start')">启动</el-button>
          <el-button size="small" :disabled="!s.running" @click="toggle(s.name, 'stop')">停止</el-button>
          <el-button size="small" @click="toggle(s.name, 'restart')">重启</el-button>
        </div>
      </el-card>
    </el-col>
  </el-row>

  <h3>运行与交易总览</h3>
  <el-row :gutter="10" style="margin-bottom:10px">
    <el-col :xs="12" :sm="6">
      <el-card shadow="never">
        <div class="hint">交易模式 / 客户端</div>
        <b>{{ tradeStatus?.mode === "live" ? "实盘" : tradeStatus?.mode === "paper" ? "模拟" : "未知" }}</b>
        <el-tag size="small" :type="tradeStatus?.connected ? 'success' : 'warning'">
          {{ tradeStatus?.connected ? "客户端已连接" : "未连接/未知" }}
        </el-tag>
      </el-card>
    </el-col>
    <el-col :xs="12" :sm="6">
      <el-card shadow="never">
        <div class="hint">持仓 / 陈旧行情</div>
        <b>{{ positions.length }} 只 / {{ stalePositions() }} 只</b>
        <div class="hint">持仓浮动盈亏：{{ totalPnl().toFixed(2) }}</div>
      </el-card>
    </el-col>
    <el-col :xs="12" :sm="6">
      <el-card shadow="never">
        <div class="hint">未完成委托</div>
        <b>{{ pendingOrders() }}</b>
        <div class="hint">记录总数：{{ orders.length }}</div>
      </el-card>
    </el-col>
    <el-col :xs="12" :sm="6">
      <el-card shadow="never">
        <div class="hint">后端资源</div>
        <b>{{ perf?.process?.rss_mb ?? "-" }} MB</b>
        <div class="hint">线程：{{ perf?.process?.threads ?? "-" }}</div>
      </el-card>
    </el-col>
  </el-row>
  <el-alert v-if="positionsError" type="warning" :closable="false"
            :title="positionsError + '；不要依据陈旧持仓快照执行交易。'" style="margin-bottom:8px" />
  <el-alert v-if="tradeStatus?.mode === 'live'" type="warning" :closable="false"
            title="当前为实盘模式。监控页只展示状态，不自动发单；请在交易页完成二次确认。" style="margin-bottom:8px" />
  <div style="display:flex; justify-content:flex-end; margin-bottom:6px">
    <el-button size="small" type="primary" @click="router.push('/trade')">进入交易工作台</el-button>
  </div>

  <h3>发行人公告采集覆盖</h3>
  <el-card v-if="announcement" shadow="never" style="margin-bottom:10px">
    <div style="display:flex; gap:16px; flex-wrap:wrap">
      <span>跟踪 {{ announcement.bonds_tracked }} 只</span>
      <span>传输完整 {{ announcement.transport_complete_bonds }} 只</span>
      <span>语义完整 {{ announcement.semantic_complete_bonds }} 只</span>
      <span>异常 {{ announcement.bonds_with_errors }} 只</span>
      <span>最近成功 {{ announcement.last_success_at || "-" }}</span>
    </div>
    <el-alert type="warning" :closable="false" style="margin-top:8px"
              :title="announcement.live_buy_gate || '公告语义完整性尚未验证；实盘买入保持 fail-closed。'" />
  </el-card>

  <h3>交易持仓风险</h3>
  <el-table :data="positions" size="small" max-height="240" empty-text="暂无持仓快照">
    <el-table-column prop="code" label="代码" width="85" />
    <el-table-column prop="name" label="名称" min-width="110" />
    <el-table-column prop="mode" label="模式" width="70" />
    <el-table-column prop="num" label="数量" width="75" />
    <el-table-column prop="price" label="现价" width="85" />
    <el-table-column prop="pnl_pct" label="盈亏%" width="85" />
    <el-table-column prop="pnl_amt" label="盈亏额" width="90" />
    <el-table-column label="行情年龄" width="95">
      <template #default="{ row }">{{ row.stale_seconds == null ? "未知" : Math.round(row.stale_seconds) + "s" }}</template>
    </el-table-column>
  </el-table>

  <h3>最新委托与执行状态</h3>
  <el-table :data="orders.slice(0, 20)" size="small" max-height="240" empty-text="暂无委托记录">
    <el-table-column prop="ts" label="时间" width="150" />
    <el-table-column prop="mode" label="模式" width="70" />
    <el-table-column prop="side" label="方向" width="70" />
    <el-table-column prop="code" label="代码" width="85" />
    <el-table-column prop="ratio" label="仓位" width="70" />
    <el-table-column prop="status" label="状态" width="100" />
    <el-table-column prop="msg" label="执行反馈" min-width="180" show-overflow-tooltip />
    <el-table-column label="人工核实" width="190" fixed="right">
      <template #default="{ row }">
        <template v-if="row.mode === 'live' && ['状态不确定', '已点击未确认'].includes(row.status)">
          <el-button size="small" type="success" @click="resolveUncertainOrder(row, 'submitted')">确认委托存在</el-button>
          <el-button size="small" type="warning" @click="resolveUncertainOrder(row, 'not_submitted')">确认未提交</el-button>
        </template>
        <span v-else class="hint">-</span>
      </template>
    </el-table-column>
  </el-table>

  <h3>券商委托与成交回报</h3>
  <el-alert v-if="brokerSyncError" type="warning" :closable="false"
            :title="brokerSyncError" style="margin-bottom:8px" />
  <el-row :gutter="10" style="margin-bottom:8px">
    <el-col :xs="12" :sm="6">
      <el-card shadow="never">
        <div class="hint">券商在途委托</div>
        <b>{{ brokerPending?.orders?.length ?? "未知" }}</b>
        <div class="hint">冻结张数：{{ brokerPending?.frozen_total ?? "-" }}</div>
      </el-card>
    </el-col>
    <el-col :xs="12" :sm="6">
      <el-card shadow="never">
        <div class="hint">当日成交回报</div>
        <b>{{ brokerDeals.length }}</b>
        <div class="hint">成交额：{{ brokerDeals.reduce((sum, d) => sum + (d.amount || 0), 0).toFixed(2) }}</div>
      </el-card>
    </el-col>
    <el-col :xs="12" :sm="6">
      <el-card shadow="never">
        <div class="hint">委托同步年龄</div>
        <b>{{ brokerPending?.stale_seconds == null ? "未知" : Math.round(brokerPending.stale_seconds) + "s" }}</b>
        <div class="hint">同步时间：{{ brokerPending?.as_of || "-" }}</div>
      </el-card>
    </el-col>
  </el-row>
  <el-table :data="brokerOrders.slice(0, 20)" size="small" max-height="220" empty-text="暂无券商委托回报">
    <el-table-column prop="ts" label="时间" width="90" />
    <el-table-column prop="order_no" label="委托编号" width="120" />
    <el-table-column prop="code" label="代码" width="85" />
    <el-table-column prop="side" label="方向" width="70" />
    <el-table-column prop="price" label="委托价" width="85" />
    <el-table-column prop="num" label="数量" width="70" />
    <el-table-column prop="status" label="券商状态" min-width="110" />
  </el-table>
  <el-table :data="brokerDeals.slice(0, 20)" size="small" max-height="220" empty-text="暂无成交回报" style="margin-top:8px">
    <el-table-column prop="ts" label="成交时间" width="90" />
    <el-table-column prop="code" label="代码" width="85" />
    <el-table-column prop="side" label="方向" width="70" />
    <el-table-column prop="price" label="成交价" width="85" />
    <el-table-column prop="num" label="成交数量" width="85" />
    <el-table-column prop="amount" label="成交金额" min-width="100" />
  </el-table>
  <el-table :data="brokerSyncLog.filter(x => x.kind === 'cancel').slice(0, 5)" size="small"
            max-height="160" empty-text="暂无撤单操作记录" style="margin-top:8px">
    <el-table-column prop="ts" label="撤单时间" width="150" />
    <el-table-column label="结果" width="90">
      <template #default="{ row }">
        <el-tag :type="row.ok ? 'success' : 'danger'" size="small">{{ row.ok ? "成功" : "失败" }}</el-tag>
      </template>
    </el-table-column>
    <el-table-column prop="msg" label="撤单反馈" min-width="180" />
  </el-table>

  <h3>后端性能热点（近 512 次采样窗口）</h3>
  <el-table :data="(perf?.performance?.metrics || []).slice(0, 10)" size="small" max-height="240">
    <el-table-column prop="name" label="指标" min-width="180" />
    <el-table-column prop="count" label="累计次数" width="90" />
    <el-table-column prop="p95_ms" label="P95(ms)" width="90" />
    <el-table-column prop="last_ms" label="最近(ms)" width="90" />
    <el-table-column prop="errors" label="错误" width="70" />
  </el-table>

  <h3>可转债关联数据采集范围</h3>
  <el-card shadow="never" style="margin-bottom:10px">
    <div v-if="dataScope" style="display:flex; gap:16px; flex-wrap:wrap">
      <span>有效可转债 {{ dataScope.active_bond_count }} 只</span>
      <span>缺少正股关联 {{ dataScope.unmapped_bond_count }} 只</span>
      <span>关联正股 {{ dataScope.underlying_stock_count }} 只</span>
      <span>行业已映射 {{ dataScope.mapped_stock_count }} 只</span>
      <span>关联板块 {{ dataScope.sector_count }} 个</span>
      <span>未映射 {{ dataScope.unmapped_stock_count }} 只</span>
      <span>统计日期 {{ dataScope.as_of }}</span>
    </div>
    <div v-else class="hint">数据范围暂不可读取</div>
    <el-alert v-if="dataScope?.unmapped_bond_count" type="warning" :closable="false"
      :title="'以下有效转债缺少正股关联：' + dataScope.unmapped_bond_codes.join('、')" style="margin-top:8px" />
    <el-alert v-if="dataScope?.unmapped_stock_count" type="warning" :closable="false"
      :title="'以下关联正股缺少行业映射：' + dataScope.unmapped_stock_codes.join('、')" style="margin-top:8px" />
    <div v-if="dataScope?.maintenance" style="display:flex; gap:10px; flex-wrap:wrap; margin-top:8px; align-items:center">
      <el-tag size="small" :type="dataScope.maintenance.running ? 'success' : 'info'">
        自动维护：{{ dataScope.maintenance.phase }}
      </el-tag>
      <span class="hint">最近启动 {{ dataScope.maintenance.last_started_at || "-" }}</span>
      <span class="hint">最近成功 {{ dataScope.maintenance.last_success_at || "-" }}</span>
      <span class="hint">执行 {{ dataScope.maintenance.attempts }} 次 / 成功 {{ dataScope.maintenance.successes }} 次 / 失败 {{ dataScope.maintenance.failures }} 次</span>
      <span class="hint">下次执行 {{ dataScope.maintenance.next_run_at || "-" }}</span>
    </div>
    <el-alert v-if="dataScope?.maintenance?.last_error" type="error" :closable="false"
      :title="'最近失败：' + dataScope.maintenance.last_error" style="margin-top:8px" />
    <div style="display:flex; justify-content:flex-end; gap:6px; flex-wrap:wrap; margin-top:8px">
      <el-button size="small" :disabled="scopeActionLoading || !!dataScope?.maintenance?.running"
                 @click="scopeAction('start')">启动自动维护</el-button>
      <el-button size="small" :disabled="scopeActionLoading || !dataScope?.maintenance?.running"
                 @click="scopeAction('stop')">停止自动维护</el-button>
      <el-button size="small" :loading="scopeActionLoading" @click="scopeAction('retry')">立即重试</el-button>
      <el-button size="small" type="primary" :loading="syncingScope" @click="syncDataScope">
        手动刷新数据范围
      </el-button>
    </div>
  </el-card>

  <!-- 需求3：行情同步周期设置（10/20/30 秒），保存后全量同步立即执行 -->
  <h3>行情同步周期</h3>
  <el-card shadow="never" style="margin-bottom:10px">
    <div style="display:flex; gap:12px; align-items:center; flex-wrap:wrap">
      <span>交易时段全市场行情同步间隔：</span>
      <el-radio-group v-model="quoteInterval" size="small" :disabled="quoteIntervalLoading"
                      @change="(v: string | number | boolean) => saveQuoteInterval(Number(v))">
        <el-radio-button v-for="s in quoteIntervalValid" :key="s" :value="s">{{ s }}秒</el-radio-button>
      </el-radio-group>
      <span class="hint">修改后立即触发一次全量同步（全市场转债+正股比价表）</span>
    </div>
  </el-card>

  <!-- 预警保留时长（可配置）：超龄历史预警由清理线程按此值删除 -->
  <h3>预警保留时长</h3>
  <el-card shadow="never" style="margin-bottom:10px">
    <div style="display:flex; gap:12px; align-items:center; flex-wrap:wrap">
      <span>预警中心历史保留：</span>
      <el-radio-group v-model="alertRetention" size="small" :disabled="alertRetentionLoading"
                      @change="(v: string | number | boolean) => saveAlertRetention(Number(v))">
        <el-radio-button v-for="h in alertRetentionChoices" :key="h" :value="h">
          {{ h >= 24 ? `${h / 24}天` : `${h}小时` }}
        </el-radio-button>
      </el-radio-group>
      <span class="hint">修改后立即清理超龄预警（SQLite+内存+去重表）</span>
    </div>
  </el-card>

  <h3>数据采集接口健康</h3>
  <el-alert type="info" :closable="false" style="margin-bottom:6px"
            title="对东财快照/比价表/指数分钟做真实探活（3秒超时）；缓存新鲜度为本地沉淀兜底能力的度量" />
  <el-button size="small" :loading="pinging" style="margin-bottom:8px" @click="pingFeeds">
    立即测试
  </el-button>
  <el-table :data="feeds" size="small" empty-text="点击「立即测试」探测采集接口">
    <el-table-column prop="name" label="数据源" min-width="180" />
    <el-table-column label="状态" width="90">
      <template #default="{ row }">
        <el-tag :type="row.ok ? 'success' : 'danger'" size="small">{{ row.ok ? "正常" : "失败" }}</el-tag>
      </template>
    </el-table-column>
    <el-table-column label="延迟" width="100">
      <template #default="{ row }">{{ row.latency_ms }} ms</template>
    </el-table-column>
    <el-table-column label="缓存年龄" width="100">
      <template #default="{ row }">
        {{ row.stale_seconds != null ? Math.round(row.stale_seconds) + "s" : "-" }}
      </template>
    </el-table-column>
    <el-table-column prop="detail" label="错误详情" show-overflow-tooltip />
  </el-table>

  <h3>预警历史（MongoDB 归档）</h3>
  <el-table :data="alerts" size="small" max-height="300" v-if="alertsAvailable">
    <el-table-column prop="time" label="时间" width="160" />
    <el-table-column prop="code" label="代码" width="80" />
    <el-table-column prop="kind" label="类型" width="120" />
    <el-table-column prop="detail" label="详情" show-overflow-tooltip />
  </el-table>
  <el-alert v-else type="info" :closable="false" title="MongoDB 未运行：预警归档暂不可用（不影响实时预警）" />

  <h3>服务日志（{{ logName }}）</h3>
  <el-select v-model="logName" size="small" style="width:150px; margin-bottom:6px" @change="viewLog(logName)">
    <el-option v-for="n in ['app', 'redis', 'mongodb']" :key="n" :value="n" :label="n" />
  </el-select>
  <pre class="logbox">{{ logText || "（空）" }}</pre>
</template>

<style scoped>
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.logbox { background: var(--el-fill-color-light); padding: 10px; border-radius: 6px;
  font-size: 11px; max-height: 300px; overflow: auto; white-space: pre-wrap; }
h3 { margin: 14px 0 6px; }
</style>
