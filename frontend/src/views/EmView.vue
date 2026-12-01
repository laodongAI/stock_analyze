<script setup lang="ts">
/** 持仓同步（旧 em tab）：引导三步 + 资金/持仓/在途委托 + 同步按钮。
    UX 落地：在途委托卡片（挂单时长+一键撤）、同步健康度（陈旧警告）。 */
import { computed, onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { apiDelete, apiGet, apiPost } from "@/api/http";
import { usePolling } from "@/composables/usePolling";
import PctText from "@/components/PctText.vue";

const status = ref<{ running: boolean; pane_open: boolean; state: string;
                     stale_seconds: number | null;
                     credential: { masked: string | null; has_password: boolean };
                     auto_login_enabled?: boolean; busy?: boolean } | null>(null);
const account = ref<{ total: number | null; avail: number | null; market_value: number | null;
                      withdraw: number | null; position_pnl: number | null; day_pnl: number | null;
                      as_of: string | null } | null>(null);
const positions = ref<{ code: string; name: string; num: number; avail: number | null;
                        cost: number; buy_price: number | null; last: number | null;
                        pnl_pct: number | null; day_pnl: number | null;
                        day_pnl_pct: number | null }[]>([]);
const pending = ref<{ as_of: string | null; orders: { ts: string; code: string; name: string;
                        side: string; price: number | null; num: number; status: string;
                        age_minutes: number | null }[]; buy_frozen_amount: number } | null>(null);
const syncing = ref(false);

// 需求3（2026-12-01）：持仓/资金自动同步——交易时段每 60 秒一轮（可配），
// 走零点击快速路径；开关与状态来自 /api/em/auto-sync。
const autoSync = ref<{ enabled: boolean; seconds: number; thread_alive: boolean;
  last_ts: string | null; last_ok: boolean | null; last_msg: string } | null>(null);
async function loadAutoSync() {
  try { autoSync.value = await apiGet("/api/em/auto-sync"); } catch { /* 静默重试 */ }
}
async function toggleAutoSync(v: boolean) {
  try {
    autoSync.value = await apiPost("/api/em/auto-sync", { enabled: v });
    ElMessage(v ? `持仓自动同步已开启（交易时段每 ${autoSync.value?.seconds ?? 60} 秒）`
                : "持仓自动同步已关闭");
  } catch (e) {
    ElMessage.error((e as Error).message);
    loadAutoSync();
  }
}

const stateLabel = computed(() => {
  if (!status.value) return "加载中";
  if (!status.value.running) return "客户端未启动";
  if (status.value.state === "trade") return "交易已登录";
  if (status.value.state === "login") return "交易未登录（F12）";
  return "状态未知（点识别）";
});

async function loadAll() {
  try {
    status.value = await apiGet("/api/em/status");
    account.value = (await apiGet<{ account: null } & Record<string, unknown>>("/api/em/account")).account;
    positions.value = await apiGet("/api/em/positions");
    pending.value = await apiGet("/api/em/pending-orders");
    loadAutoSync();   // 需求3：自动同步状态随页轮询刷新
  } catch (e) {
    // 状态加载失败不弹错误（轮询，静默重试）
  }
}

async function sync(target: string) {
  syncing.value = true;
  try {
    const d = await apiPost<{ ok?: boolean; msg?: string }>("/api/em/sync", { target });
    ElMessage(d.ok === false ? (d.msg || "同步失败") : `同步完成：${target}`);
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  syncing.value = false;
  loadAll();
}

/** 把最近一次客户端同步的真实持仓导入止损监控（live 仓以客户端为准覆盖）。
 *  后端带 30 分钟新鲜度闸门：数据太旧会拒绝并提示先重新同步。 */
async function importToMonitor() {
  try {
    const d = await apiPost<{ ok?: boolean; msg?: string }>(
      "/api/trade/positions/import-em", {});
    ElMessage.success(d.msg || "已导入止损监控");
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
}

/** 一步到位：走客户端「查询→资金持仓」页 OCR 同步持仓，成功后直接导入止损监控。 */
async function syncAndImport() {
  syncing.value = true;
  try {
    const d = await apiPost<{ ok?: boolean; msg?: string }>("/api/em/sync", { target: "positions" });
    if (d.ok === false) {
      ElMessage.error(d.msg || "同步失败");
      syncing.value = false;
      return;
    }
    const imp = await apiPost<{ ok?: boolean; msg?: string }>("/api/trade/positions/import-em", {});
    ElMessage.success(`${d.msg || "持仓已同步"}；${imp.msg || "已导入止损监控"}`);
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  syncing.value = false;
  loadAll();
}

async function clientAction(name: "launch" | "open-trade" | "login-trade" | "dismiss-popups") {
  try {
    const d = await apiPost<{ ok?: boolean; msg?: string; logged_in?: boolean; already?: boolean }>(
      `/api/client/${name}`);
    // 合并入口：open-trade 现在同时负责打开界面与登录，按登录结果给不同提示
    if (name === "open-trade") {
      if (d.logged_in) {
        ElMessage.success(d.already ? "交易已登录（无需重复登录）" : "交易界面已打开并登录成功");
      } else {
        ElMessage.warning(d.msg || "交易界面已打开，但未自动登录，请手动登录或开启自动登录开关");
      }
    } else {
      ElMessage(d.msg || "已执行");
    }
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  loadAll();
}

async function toggleAutoLogin(checked: boolean) {
  try {
    await apiPost("/api/em/autologin", { enabled: checked });
    ElMessage(checked ? "已允许自动登录" : "已关闭自动登录");
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  loadAll();
}

async function clearCredentials() {
  if (!(await ElMessageBox.confirm("清除已保存的资金账号与交易密码密文？", "确认", { type: "warning" })
      .then(() => true).catch(() => false))) return;
  await apiDelete("/api/em/credentials");
  ElMessage.success("已清除");
  loadAll();
}

async function cancelAllOrders() {
  const orders = pending.value?.orders || [];
  if (!orders.length) { ElMessage.info("当前无在途委托"); return; }
  const list = orders.map((o) => `${o.side} ${o.code} ${o.num}张`).join("\n");
  if (!(await ElMessageBox.confirm(`撤销以下全部 ${orders.length} 笔在途委托？\n${list}\n\n执行期间请勿操作鼠标键盘。`)
      .then(() => true).catch(() => false))) return;
  try {
    const d = await apiPost<{ ok?: boolean; msg?: string; cancelled?: number }>("/api/em/cancel-orders", { scope: "all" });
    if (d.ok !== false) { ElMessage.success(d.msg || "已撤销"); } else { ElMessage.error(d.msg || "撤单失败"); }
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  loadAll();
}

const stepActive = computed(() => {
  if (!status.value) return 0;
  if (!status.value.running) return 1;
  if (status.value.state !== "trade") return 2;
  return 3;
});

onMounted(() => {
  loadAll();
  usePolling(loadAll, 10000).start();
});
</script>

<template>
  <el-steps :active="stepActive" align-center style="margin-bottom:12px">
    <el-step title="启动客户端" />
    <el-step title="登录交易" />
    <el-step title="同步数据" />
  </el-steps>

  <el-card shadow="never" style="margin-bottom:12px">
    <div style="display:flex; gap:10px; flex-wrap:wrap; align-items:center">
      <el-button size="small" @click="clientAction('launch')">启动客户端</el-button>
      <el-button size="small" type="primary" @click="clientAction('open-trade')">启动交易界面（自动登录）</el-button>
      <el-button size="small" @click="clientAction('login-trade')">仅重试登录</el-button>
      <el-switch :model-value="status?.auto_login_enabled ?? false" active-text="允许自动登录"
                 inline-prompt @change="(v: string | number | boolean) => toggleAutoLogin(!!v)" />
      <!-- 需求3：持仓/资金自动同步开关（交易时段每 60 秒，零点击快速路径） -->
      <el-switch :model-value="autoSync?.enabled ?? true" active-text="持仓自动同步"
                 inline-prompt @change="(v: string | number | boolean) => toggleAutoSync(!!v)" />
      <span v-if="autoSync" class="hint">
        每{{ autoSync.seconds }}s<span v-if="autoSync.last_ts"> · 最近 {{ autoSync.last_ts.slice(11) }}{{ autoSync.last_ok === false ? "（失败）" : "" }}</span>
      </span>
      <el-button size="small" type="danger" plain @click="clearCredentials">清除已保存密码</el-button>
      <span class="hint">{{ stateLabel }} · 账号 {{ status?.credential?.masked || "未配置" }}</span>
    </div>
  </el-card>

  <el-row :gutter="12" style="margin-bottom:12px">
    <el-col :span="8">
      <el-card shadow="never">
        <div class="label">总资产</div>
        <div class="value">{{ account?.total != null ? account.total.toFixed(2) : "-" }}</div>
        <div class="funds-grid">
          <span>可用 {{ account?.avail?.toFixed(2) ?? "-" }}</span>
          <span>可取 {{ account?.withdraw?.toFixed(2) ?? "-" }}</span>
          <span>市值 {{ account?.market_value?.toFixed(2) ?? "-" }}</span>
          <span>持仓盈亏 {{ account?.position_pnl?.toFixed(2) ?? "-" }}</span>
          <span>当日盈亏 {{ account?.day_pnl?.toFixed(2) ?? "-" }}</span>
        </div>
        <div class="sub">{{ account?.as_of || "-" }}</div>
      </el-card>
    </el-col>
    <el-col :span="16">
      <el-card shadow="never">
        <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:8px">
          <el-button size="small" :loading="syncing" @click="sync('all')">一键同步</el-button>
          <el-button size="small" type="primary" :loading="syncing" @click="syncAndImport">同步持仓并导入监控</el-button>
          <el-button size="small" @click="sync('positions')">持仓</el-button>
          <el-button size="small" @click="sync('account')">资金</el-button>
          <el-button size="small" @click="sync('orders')">委托</el-button>
          <el-button size="small" @click="sync('deals')">成交</el-button>
          <el-button size="small" type="primary" plain @click="importToMonitor">导入止损监控</el-button>
          <span v-if="(status?.stale_seconds ?? 0) > 1800" class="err">数据已超过 30 分钟未更新</span>
        </div>
        <el-table :data="positions" size="small" max-height="220">
          <el-table-column prop="code" label="代码" width="80" />
          <el-table-column prop="name" label="名称" width="110" />
          <el-table-column prop="num" label="数量" width="70" />
          <el-table-column prop="avail" label="可用" width="70" />
          <el-table-column prop="cost" label="成本" width="80" />
          <el-table-column label="买入均价" width="90">
            <template #default="{ row }">{{ row.buy_price != null ? row.buy_price.toFixed(3) : "-" }}</template>
          </el-table-column>
          <el-table-column label="现价" width="90">
            <template #default="{ row }">{{ row.last != null ? row.last.toFixed(3) : "-" }}</template>
          </el-table-column>
          <el-table-column label="盈亏%">
            <template #default="{ row }"><PctText :value="row.pnl_pct" /></template>
          </el-table-column>
          <el-table-column label="当日盈亏" width="90">
            <template #default="{ row }">{{ row.day_pnl != null ? row.day_pnl.toFixed(2) : "-" }}</template>
          </el-table-column>
          <el-table-column label="当日盈亏%">
            <template #default="{ row }"><PctText :value="row.day_pnl_pct" /></template>
          </el-table-column>
        </el-table>
      </el-card>
    </el-col>
  </el-row>

  <h3>在途委托（可撤）</h3>
  <el-card shadow="never">
    <el-table :data="pending?.orders || []" size="small" empty-text="无在途委托">
      <el-table-column prop="ts" label="时间" width="90" />
      <el-table-column prop="code" label="代码" width="80" />
      <el-table-column prop="name" label="名称" width="110" />
      <el-table-column label="方向" width="70">
        <template #default="{ row }">
          <span :class="row.side?.includes('买') ? 'pct-up' : 'pct-down'">{{ row.side }}</span>
        </template>
      </el-table-column>
      <el-table-column label="委托价" width="90">
        <template #default="{ row }">{{ row.price != null ? row.price.toFixed(3) : "-" }}</template>
      </el-table-column>
      <el-table-column prop="num" label="数量" width="70" />
      <el-table-column label="挂单时长" width="100">
        <template #default="{ row }">
          <span class="err">{{ row.age_minutes != null ? Math.round(row.age_minutes) + "分" : "-" }}</span>
        </template>
      </el-table-column>
    </el-table>
    <div v-if="(pending?.orders?.length ?? 0) > 0" style="margin-top:8px">
      <el-button type="danger" size="small" @click="cancelAllOrders">⚠ 一键撤销全部在途委托</el-button>
      <span class="hint">　执行期间请勿动鼠标键盘</span>
    </div>
  </el-card>
</template>

<style scoped>
.label { font-size: 12px; color: var(--el-text-color-secondary); }
.value { font-size: 20px; font-weight: 700; }
.funds-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px 12px;
              margin-top: 8px; font-size: 12px; color: var(--el-text-color-secondary); }
.sub { font-size: 12px; color: var(--el-text-color-secondary); }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.err { font-size: 12px; color: var(--el-color-danger); }
</style>
