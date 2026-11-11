<script setup lang="ts">
/** 预警中心（旧 home view）：盯盘首屏三卡 + 预警分级时间线 + 全市场表。
    UX 落地：止损预警整卡红色高亮 + 每条预警 [看图][下单] 直达操作。 */
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { apiGet, apiPost } from "@/api/http";
import type { AlertItem, BondRow } from "@/api/types";
import { usePolling } from "@/composables/usePolling";
import PctText from "@/components/PctText.vue";

const router = useRouter();
const pulse = ref<{ total: number | null; avail: number | null; held: string; t0: string }>(
  { total: null, avail: null, held: "", t0: "" });
const overview = ref<{ trading: boolean; last_scan: string | null; scanning: boolean; error: string | null }>(
  { trading: false, last_scan: null, scanning: false, error: null });
const alerts = ref<AlertItem[]>([]);
const stopAlerts = ref<AlertItem[]>([]);
const otherAlerts = ref<AlertItem[]>([]);
const filterKind = ref("");

async function loadOverview() {
  interface OverviewResp { trading: boolean; alerts: AlertItem[]; last_scan: string | null;
                           scanning: boolean; error: string | null; }
  const d = await apiGet<OverviewResp>("/api/overview");
  overview.value = { trading: d.trading, last_scan: d.last_scan,
                     scanning: d.scanning, error: d.error };
  alerts.value = d.alerts || [];
  // 分级：止损置顶（D14），其余按时序
  stopAlerts.value = alerts.value.filter((a) => a.kind.includes("止损"));
  otherAlerts.value = alerts.value.filter((a) => !a.kind.includes("止损"));
}

async function loadPulse() {
  interface Acct { account: { total: number | null; avail: number | null } | null }
  interface Pos { num: number; code: string; pnl_pct: number | null }
  interface T0 { last_signals: { code: string; kind: string }[]; last_scan: string | null }
  const [acct, pos, t0s] = await Promise.all([
    apiGet<Acct>("/api/em/account").catch(() => ({ account: null })),
    apiGet<Pos[]>("/api/trade/positions").catch(() => [] as Pos[]),
    apiGet<T0>("/api/t0/status").catch(() => ({ last_signals: [], last_scan: null })),
  ]);
  const held = (Array.isArray(pos) ? pos : []).filter((p) => p.num > 0);
  pulse.value = {
    total: acct.account?.total ?? null,
    avail: acct.account?.avail ?? null,
    held: held.slice(0, 4).map((p) => `${p.code} ${p.pnl_pct != null ? p.pnl_pct.toFixed(2) : "-"}%`).join(" · "),
    t0: t0s.last_signals?.length ? `${t0s.last_signals.length} 信号` : (t0s.last_scan || "运行中"),
  };
}

const kinds = computed(() => [...new Set(alerts.value.map((a) => a.kind))]);
const filtered = computed(() =>
  filterKind.value ? otherAlerts.value.filter((a) => a.kind === filterKind.value) : otherAlerts.value);

// ---- 全市场表：服务端分页 + 排序（/api/bonds?rows&total 契约）----
const tableRows = ref<BondRow[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const sortKey = ref("amount");
const sortOrder = ref<"asc" | "desc">("desc");

async function loadTable() {
  const qs = new URLSearchParams({
    page: String(page.value), page_size: String(pageSize.value),
    sort: sortKey.value, order: sortOrder.value,
  });
  const d = await apiGet<{ rows: BondRow[]; total: number }>(`/api/bonds?${qs}`);
  tableRows.value = d.rows;
  total.value = d.total;
}

function onSortChange({ prop, order }: { prop: string; order: string | null }) {
  if (!order) return;
  sortKey.value = prop;
  sortOrder.value = order === "ascending" ? "asc" : "desc";
  loadTable();
}
function onPageChange(p: number) {
  page.value = p;
  loadTable();
}

function gotoChart(code: string) { router.push({ path: "/detail", query: { code } }); }
function gotoSell(code: string, name: string) {
  router.push({ path: "/trade", query: { code, name, action: "sell" } });
}
async function runScan() {
  await apiPost("/api/scan");
  setTimeout(loadOverview, 3000);
}

const homeTab = ref("alerts");
const kindsOptions = computed(() =>
  ["", ...kinds.value].map((k) => ({ value: k, label: k || "全部" })));

onMounted(() => {
  loadOverview(); loadPulse(); loadTable();
  usePolling(() => loadOverview(), 10000).start();
  usePolling(() => loadPulse(), 10000).start();
});
</script>

<template>
  <!-- 盯盘首屏：三行动卡（止损时红色高亮） -->
  <el-row :gutter="12">
    <el-col :span="8">
      <el-card shadow="never">
        <div class="label">总资产</div>
        <div class="value">{{ pulse.total != null ? pulse.total.toFixed(0) : "-" }}</div>
        <div class="sub">可用 {{ pulse.avail != null ? pulse.avail.toFixed(0) : "-" }}</div>
      </el-card>
    </el-col>
    <el-col :span="8">
      <el-card shadow="never"><div class="label">在持（live）</div>
        <div class="sub">{{ pulse.held || "无" }}</div></el-card>
    </el-col>
    <el-col :span="8">
      <el-card shadow="never"><div class="label">T+0 监控</div>
        <div class="sub">{{ pulse.t0 }}</div></el-card>
    </el-col>
  </el-row>

  <div style="margin:10px 0; display:flex; gap:10px; align-items:center">
    <el-button type="primary" :loading="overview.scanning" @click="runScan">立即扫描预警</el-button>
    <span class="hint">{{ overview.last_scan ? `上次扫描 ${overview.last_scan}` : "每60秒自动扫描" }}</span>
    <span v-if="overview.error" class="err">{{ overview.error }}</span>
  </div>

  <!-- 止损置顶红条带（D14）：每条带立即卖出直达 -->
  <el-alert v-for="a in stopAlerts" :key="a.time + a.code" type="error" :closable="false"
            style="margin-bottom:6px">
    <template #title>
      <b>⛔ 止损</b>　{{ a.name }} {{ a.code }}　{{ a.detail }}
      <el-button size="small" type="danger" style="margin-left:12px"
                 @click="gotoSell(a.code, a.name)">立即卖出</el-button>
      <el-button size="small" @click="gotoChart(a.code)">看图</el-button>
    </template>
  </el-alert>

  <el-tabs v-model="homeTab" style="margin-top:4px">
    <el-tab-pane label="预警流" name="alerts">
      <div style="display:flex; gap:10px; align-items:center; margin-bottom:8px">
        <el-select v-model="filterKind" placeholder="全部分类" size="small" style="width:180px" clearable>
          <el-option v-for="o in kindsOptions" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
        <span class="hint">{{ alerts.length }} 条 · 分类随预警自动生成</span>
      </div>
      <el-table :data="filtered" size="small" empty-text="暂无预警：盘后不自动扫描，可点上方按钮手动扫描">
        <el-table-column prop="time" label="时间" width="90" />
        <el-table-column prop="code" label="代码" width="80" />
        <el-table-column prop="name" label="名称" width="110" />
        <el-table-column prop="kind" label="类型" width="130" />
        <el-table-column prop="detail" label="详情" min-width="280" show-overflow-tooltip />
        <el-table-column label="操作" width="140">
          <template #default="{ row }">
            <el-button size="small" @click="gotoChart(row.code)">看图</el-button>
            <el-button size="small" type="primary" plain @click="gotoSell(row.code, row.name)">下单</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-tab-pane>
    <el-tab-pane :label="`全市场（${total}）`" name="bonds">
  <el-table :data="tableRows" size="small" @row-click="(b: BondRow) => gotoChart(b.code)"
            @sort-change="onSortChange">
    <el-table-column prop="code" label="代码" width="80" sortable="custom" />
    <el-table-column prop="name" label="名称" width="110" />
    <el-table-column label="现价" width="90" sortable="custom" prop="price">
      <template #default="{ row }">{{ row.price != null ? row.price.toFixed(3) : "-" }}</template>
    </el-table-column>
    <el-table-column label="涨幅" width="90" sortable="custom" prop="chg_pct">
      <template #default="{ row }"><PctText :value="row.chg_pct" /></template>
    </el-table-column>
    <el-table-column label="溢价率" width="90" sortable="custom" prop="premium">
      <template #default="{ row }"><PctText :value="row.premium" /></template>
    </el-table-column>
    <el-table-column label="双低" width="90" sortable="custom" prop="double_low">
      <template #default="{ row }">{{ row.double_low ?? "-" }}</template>
    </el-table-column>
    <el-table-column prop="rating" label="评级" width="70" />
    <el-table-column label="换手%" width="80" sortable="custom" prop="turnover_amt_pct">
      <template #default="{ row }">{{ row.turnover_amt_pct ?? "-" }}</template>
    </el-table-column>
    <el-table-column label="临停" width="70">
      <template #default="{ row }">{{ row.halted ? (row.halted === 2 ? "停至14:57" : "临停") : "-" }}</template>
    </el-table-column>
  </el-table>
      <el-pagination layout="prev, pager, next, total" :total="total"
                     :page-size="pageSize" :current-page="page"
                     style="margin-top:8px; justify-content:flex-end"
                     @current-change="onPageChange" />
    </el-tab-pane>
  </el-tabs>
</template>

<style scoped>
.label { font-size: 12px; color: var(--el-text-color-secondary); }
.value { font-size: 22px; font-weight: 700; }
.sub { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 4px; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.err { font-size: 12px; color: var(--el-color-danger); }
</style>
