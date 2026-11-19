<script setup lang="ts">
/** 资金持仓（左侧导航「查询 → 资金持仓」入口，东财客户端同款动线）：
 *  整页清晰展示资金与持仓明细——交易页下方持仓区受布局挤压显示不全，
 *  用户 2026-11-19 反馈后独立成页。数据同源 /api/trade/positions + /api/em/account。 */
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { apiDelete, apiGet, apiPost } from "@/api/http";
import type { TradePosition } from "@/api/types";
import { usePolling } from "@/composables/usePolling";
import PctText from "@/components/PctText.vue";

const router = useRouter();
const positions = ref<TradePosition[]>([]);
const positionsError = ref("");
const account = ref<{ total: number | null; avail: number | null; as_of?: string } | null>(null);

async function loadPositions() {
  try {
    positions.value = await apiGet<TradePosition[]>("/api/trade/positions");
    positionsError.value = "";
  } catch (e) {
    // 读失败保留上次数据并明示（与交易页同口径：陈旧数据不误导对账）
    positionsError.value = (e as Error).message || "持仓读取失败";
  }
}

async function loadAccount() {
  try {
    const d = await apiGet<{ account: { total: number | null; avail: number | null; as_of?: string } | null }>(
      "/api/em/account");
    account.value = d.account;
  } catch { account.value = null; }   // 客户端未启动时资金显示 -，持仓仍可用
}

/** 持仓按 mode 分组统计：live 是止损监控的真实口径，paper 模拟仓单独标注。 */
function summarize(rows: TradePosition[]) {
  const held = rows.filter((p) => p.num > 0 && p.price != null);
  const mv = held.reduce((s, p) => s + (p.price as number) * p.num, 0);
  const pnl = held.reduce((s, p) => s + (p.pnl_amt ?? 0), 0);
  return { count: held.length, mv, pnl };
}
const liveStat = computed(() => summarize(positions.value.filter((p) => p.mode === "live")));
const paperStat = computed(() => summarize(positions.value.filter((p) => p.mode === "paper")));

function gotoChart(code: string) { router.push({ path: "/detail", query: { code } }); }
function gotoTrade(p: TradePosition, action: "buy" | "sell") {
  router.push({ path: "/trade", query: { code: p.code, name: p.name, action } });
}

/** 金额口径与 PctText 同源（pct-up/pct-down 红涨绿跌），只是不带 % 号。 */
function pnlClass(v: number | null | undefined): string {
  return v == null || v === 0 ? "" : v > 0 ? "pct-up" : "pct-down";
}
function fmtAmt(v: number | null | undefined): string {
  return v == null ? "-" : (v > 0 ? "+" : "") + v.toFixed(2);
}

async function delPos(p: TradePosition) {
  if (!(await ElMessageBox.confirm(
      `删除${p.mode === "live" ? "实盘" : "模拟"}持仓 ${p.code} ${p.name}？（仅删除本地登记，不影响真实账户；同步里仍持有的券会在下次导入时回来）`)
      .then(() => true).catch(() => false))) return;
  await apiDelete(`/api/trade/positions/${p.code}?mode=${p.mode}`);
  ElMessage.success("已删除");
  loadPositions();
}

/** 从「持仓同步」页最近一次客户端同步导入真实持仓（live 以客户端为准覆盖）。 */
async function importEmPositions() {
  try {
    const d = await apiPost<{ ok?: boolean; msg?: string }>("/api/trade/positions/import-em", {});
    ElMessage.success(d.msg || "已导入");
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  loadPositions();
}

onMounted(() => {
  loadPositions();
  loadAccount();
  usePolling(() => { loadPositions(); loadAccount(); }, 5000).start();
});
</script>

<template>
  <div class="view-fill">
    <el-alert v-if="positionsError" type="warning" :closable="false" style="margin-bottom:10px"
              :title="`持仓数据刷新失败：${positionsError}。当前展示的是上次成功读取的数据，请勿据此直接交易。`" />

    <!-- 资金与汇总：东财「资金持仓」查询页同款信息层级 -->
    <el-row :gutter="12" style="margin-bottom:12px">
      <el-col :span="8">
        <el-card shadow="never">
          <div class="label">总资产 / 可用</div>
          <div class="value">{{ account?.total != null ? account.total.toFixed(0) : "-" }} /
            {{ account?.avail != null ? account.avail.toFixed(0) : "-" }}</div>
          <div class="sub">数据时间 {{ account?.as_of || "-" }}（客户端同步口径）</div>
        </el-card>
      </el-col>
      <el-col :span="8">
        <el-card shadow="never">
          <div class="label">在持市值（live 实盘）</div>
          <div class="value">{{ liveStat.mv.toFixed(0) }} <span class="hint">元 · {{ liveStat.count }} 只</span></div>
          <div class="sub">浮动盈亏 <span :class="pnlClass(liveStat.pnl)">{{ fmtAmt(liveStat.pnl) }}</span> 元</div>
        </el-card>
      </el-col>
      <el-col :span="8">
        <el-card shadow="never">
          <div class="label">在持市值（paper 模拟）</div>
          <div class="value">{{ paperStat.mv.toFixed(0) }} <span class="hint">元 · {{ paperStat.count }} 只</span></div>
          <div class="sub">浮动盈亏 <span :class="pnlClass(paperStat.pnl)">{{ fmtAmt(paperStat.pnl) }}</span> 元</div>
        </el-card>
      </el-col>
    </el-row>

    <div style="display:flex; align-items:center; gap:8px; margin-bottom:8px">
      <h3 style="margin:0">持仓明细</h3>
      <el-button size="small" type="primary" plain @click="importEmPositions">从持仓同步导入</el-button>
      <span class="hint">live=真实持仓（止损监控口径）· paper=模拟仓 · 每 5 秒自动刷新 ·
        现价为最近收盘价（盘后自动兜底补采）</span>
    </div>
    <el-card shadow="never">
      <el-table :data="positions" size="small">
        <el-table-column prop="code" label="代码" width="80" />
        <el-table-column prop="name" label="名称" width="110" />
        <el-table-column label="模式" width="70">
          <template #default="{ row }">
            <el-tag :type="row.mode === 'live' ? 'danger' : 'info'" size="small" effect="plain">
              {{ row.mode === "live" ? "实盘" : "模拟" }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="num" label="数量" width="70" />
        <el-table-column label="冻结" width="70">
          <template #default="{ row }">{{ row.mode === "live" && row.frozen_num ? row.frozen_num : "-" }}</template>
        </el-table-column>
        <el-table-column label="成本" width="85">
          <template #default="{ row }">{{ row.cost.toFixed(3) }}</template>
        </el-table-column>
        <el-table-column label="现价" width="90">
          <template #default="{ row }">{{ row.price != null ? row.price.toFixed(3) : "-" }}</template>
        </el-table-column>
        <el-table-column label="市值" width="90">
          <template #default="{ row }">{{ row.price != null ? (row.price * row.num).toFixed(0) : "-" }}</template>
        </el-table-column>
        <el-table-column label="盈亏%" width="90">
          <template #default="{ row }"><PctText :value="row.pnl_pct" /></template>
        </el-table-column>
        <el-table-column label="盈亏额" width="95">
          <template #default="{ row }">
            <span :class="pnlClass(row.pnl_amt)">{{ fmtAmt(row.pnl_amt) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="止损价" width="85">
          <template #default="{ row }">{{ row.stop_price.toFixed(3) }}</template>
        </el-table-column>
        <el-table-column label="登记时间" min-width="150">
          <template #default="{ row }">
            <span :class="{ 'stale-row': (row.stale_seconds ?? 0) > 300 }">{{ row.updated_at || "-" }}</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="210" fixed="right">
          <template #default="{ row }">
            <el-button size="small" @click="gotoChart(row.code)">看图</el-button>
            <el-button size="small" type="primary" plain @click="gotoTrade(row, 'buy')">买入</el-button>
            <el-button size="small" type="success" plain @click="gotoTrade(row, 'sell')">卖出</el-button>
            <el-button size="small" type="danger" text @click="delPos(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<style scoped>
.label { font-size: 12px; color: var(--el-text-color-secondary); }
.value { font-size: 20px; font-weight: 700; margin: 4px 0; }
.sub { font-size: 12px; color: var(--el-text-color-secondary); }
</style>
