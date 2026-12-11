<script setup lang="ts">
import { onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { apiGet, apiPost } from "@/api/http";

interface RunRow {
  run_id: string; combination_id: string; combination_version: number; state: string;
  selection_run_id: string; initial_cash?: number; available_cash?: number;
  execution_connected: boolean; ledger_ready: boolean;
  lifecycle?: { universe?: Array<{code:string; ordinal:number}>; events?: Array<any>; blockers?: string[] };
}
const router = useRouter();
function openReplayKline(code: string, barEnd?: string, runId?: string) {
  if (!/^\d{6}$/.test(String(code || ""))) return;
  const day = String(barEnd || "").slice(0, 10);
  const query: Record<string, string> = { code: String(code) };
  if (runId && /^\d{4}-\d{2}-\d{2}$/.test(day)) {
    query.source = "run-ledger-replay";
    query.run_id = runId;
    query.day = day;
  }
  void router.push({ path: "/detail", query });
}
const rows = ref<RunRow[]>([]);
const busy = ref("");
const error = ref("");
const bar30m = ref<Record<string, any>>({});
const bar30mBusy = ref("");
const signalRows = ref<Record<string, any[]>>({});
const signalBusy = ref("");
const ledgerRows = ref<Record<string, any>>({});
const executionAudits = ref<Record<string, any>>({});
const executionAuditBusy = ref("");
const executionBusy = ref("");
const stateLabel: Record<string,string> = {
  configured: "待准备", prepared: "已固定选债池", blocked: "启动被门禁阻止", stopped: "已停止",
};
async function refresh() {
  try {
    // 2026-12-12 修复：apiGet/apiPost 泛型缺省会推断为 unknown，
    // 直接访问响应字段触发 TS18046 编译失败，统一显式标注 any。
    const r = await apiGet<any>("/api/strategy/runs");
    rows.value = r.items || [];
    error.value = "";
  } catch (e:any) { error.value = e?.message || String(e); }
}
async function act(run: RunRow, action: "prepare"|"start"|"stop") {
  busy.value = run.run_id + action;
  try {
    const r = await apiPost<any>(`/api/strategy/runs/${run.run_id}/${action}`, {});
    if (action === "start" && r.started === false) {
      ElMessage.warning((r.blockers || ["执行器尚未就绪"]).join("；"));
    } else {
      ElMessage.success(action === "prepare" ? "固定选债池已准备" : action === "stop" ? "运行实例已停止" : "运行实例已启动");
    }
    await refresh();
  } catch (e:any) { ElMessage.error(e?.message || "操作失败"); }
  finally { busy.value = ""; }
}
async function inspectMarket(run: RunRow) {
  try {
    const result = await apiGet<any>("/api/strategy/runs/" + run.run_id + "/market");
    ElMessage.info("行情新鲜度：" + result.fresh_count + "/" + result.universe_count + "；只读诊断，不会触发交易");
  } catch (e:any) { ElMessage.error(e?.message || "行情检查失败"); }
}
async function inspect30m(run: RunRow) {
  bar30mBusy.value = run.run_id;
  try {
    const result = await apiGet<any>("/api/strategy/runs/" + run.run_id + "/market/30m");
    bar30m.value[run.run_id] = result;
    ElMessage.info("30分钟完整Bar：" + result.complete_bar_count + "根；不完整候选：" + result.incomplete_bar_count + "根。仅展示完整Bar，不触发交易");
  } catch (e:any) { ElMessage.error(e?.message || "30分钟K线检查失败"); }
  finally { bar30mBusy.value = ""; }
}
async function scanSignals(run: RunRow) {
  signalBusy.value = run.run_id;
  try {
    const result = await apiPost<any>("/api/strategy/runs/" + run.run_id + "/signals/scan", {});
    const history = await apiGet<any>("/api/strategy/runs/" + run.run_id + "/signals?limit=50");
    signalRows.value[run.run_id] = history.items || [];
    ElMessage.info("本次扫描新增信号：" + result.created_count + "；扫描标的：" + result.scanned_count + "。信号只记录，不会下单");
  } catch (e:any) { ElMessage.error(e?.message || "信号扫描失败"); }
  finally { signalBusy.value = ""; }
}
async function loadSignals(run: RunRow) {
  try {
    const result = await apiGet<any>("/api/strategy/runs/" + run.run_id + "/signals?limit=50");
    signalRows.value[run.run_id] = result.items || [];
  } catch (e:any) { ElMessage.error(e?.message || "信号历史读取失败"); }
}
async function auditExecutionData(run: RunRow) {
  executionAuditBusy.value = run.run_id;
  try {
    const result = await apiGet<any>("/api/strategy/runs/" + run.run_id + "/execution-audit");
    executionAudits.value[run.run_id] = result;
    ElMessage.info("真实本地行情检查：" + result.ready_count + "/" + result.universe_count +
      " 只通过；" + result.blocked_count + " 只阻断。只读检查，不会下单。");
  } catch (e:any) { ElMessage.error(e?.message || "行情成交门禁审计失败"); }
  finally { executionAuditBusy.value = ""; }
}
async function loadLedger(run: RunRow) {
  try {
    ledgerRows.value[run.run_id] = await apiGet<any>("/api/strategy/runs/" + run.run_id + "/ledger");
  } catch (e:any) { ElMessage.error(e?.message || "独立账本读取失败"); }
}
async function queueOrders(run: RunRow) {
  executionBusy.value = run.run_id + "queue";
  try {
    const result = await apiPost<any>("/api/strategy/runs/" + run.run_id + "/orders/queue", {});
    await loadLedger(run);
    ElMessage.info("委托入队：" + (result.queued || []).length + "；风控拒绝：" + (result.rejected || []).length +
      "；跳过：" + (result.skipped || []).length + "。未通过风险门禁的买入不会入队。");
  } catch (e:any) { ElMessage.error(e?.message || "委托入队失败"); }
  finally { executionBusy.value = ""; }
}
async function processOrders(run: RunRow) {
  executionBusy.value = run.run_id + "process";
  try {
    const result = await apiPost<any>("/api/strategy/runs/" + run.run_id + "/orders/process", {});
    await loadLedger(run);
    const fills = (result.outcomes || []).reduce((n:number, item:any) => n + (item.fill_quantity || 0), 0);
    ElMessage.info("本轮撮合成交数量：" + fills + "；只处理下一根可执行Bar，不运行后台循环。");
  } catch (e:any) { ElMessage.error(e?.message || "模拟撮合失败"); }
  finally { executionBusy.value = ""; }
}
function riskEvents(runId: string) {
  return (ledgerRows.value[runId]?.events || []).filter((event: any) =>
    ["ORDER_RISK_REJECTED", "ORDER_EXECUTION_BLOCKED", "ORDER_EXPIRED", "ORDER_CANCELLED"]
      .includes(event.event_type));
}
async function cancelOrder(run: RunRow, orderId: string) {
  try {
    await apiPost<any>("/api/strategy/runs/" + run.run_id + "/orders/" + orderId + "/cancel", {reason:"operator_cancel"});
    await loadLedger(run);
    ElMessage.success("模拟委托已撤销");
  } catch (e:any) { ElMessage.error(e?.message || "撤单失败"); }
}
async function confirmStop(run: RunRow) {
  try {
    await ElMessageBox.confirm("停止后该运行实例不可恢复，请确认。", "停止模拟运行实例", {type:"warning"});
    await act(run,"stop");
  } catch { /* user cancelled */ }
}
onMounted(refresh);
</script>

<template>
  <el-card shadow="never" class="run-panel">
    <template #header>
      <div class="head"><b>四策略组合运行实例</b><el-button size="small" @click="refresh">刷新</el-button></div>
    </template>
    <el-alert type="info" :closable="false" show-icon
      title="仅 PAPER_ONLY。已支持手动信号入队、风险检查和下一根5分钟Bar单轮撮合；自动行情订阅与后台运行循环尚未接通，因此申请启动仍会被安全阻断。" />
    <el-alert v-if="error" type="error" :closable="false" :title="error" />
    <el-empty v-if="!rows.length && !error" description="暂无组合模拟运行实例" />
    <div v-for="run in rows" :key="run.run_id" class="run-row">
      <div class="run-top">
        <div>
          <b>{{ run.combination_id }} v{{ run.combination_version }}</b>
          <div class="muted">run_id：{{ run.run_id }}</div>
          <div class="muted">选债快照：{{ run.selection_run_id || "未固定" }}</div>
        </div>
        <el-tag :type="run.state === 'blocked' ? 'warning' : run.state === 'stopped' ? 'info' : 'success'">
          {{ stateLabel[run.state] || run.state }}
        </el-tag>
      </div>
      <div class="run-meta">
        <span>独立账本：{{ run.ledger_ready ? "已初始化" : "未初始化" }}</span>
        <span>执行连接：{{ run.execution_connected ? "已连接" : "未连接" }}</span>
        <span>固定标的：{{ run.lifecycle?.universe?.length || 0 }}/10</span>
      </div>
      <div v-if="run.lifecycle?.universe?.length" class="codes">
        <el-tag v-for="item in run.lifecycle.universe" :key="item.code" size="small">{{ item.code }}</el-tag>
      </div>
      <div class="actions">
        <el-button size="small" type="primary" plain
          :disabled="!['configured','blocked'].includes(run.state) || !!busy" :loading="busy === run.run_id+'prepare'"
          @click="act(run,'prepare')">{{ run.state === 'blocked' ? '重新准备' : '准备并固定10只标的' }}</el-button>
        <el-button size="small" type="success" plain
          :disabled="run.state !== 'prepared' || !!busy" :loading="busy === run.run_id+'start'"
          @click="act(run,'start')">申请启动</el-button>
        <el-button size="small" type="danger" plain
          :disabled="run.state === 'stopped' || !!busy" @click="confirmStop(run)">停止</el-button>
        <el-button size="small" plain :disabled="!run.lifecycle?.universe?.length" @click="inspectMarket(run)">检查固定池行情</el-button>
        <el-button size="small" plain :disabled="!run.lifecycle?.universe?.length || !!bar30mBusy"
          :loading="bar30mBusy === run.run_id" @click="inspect30m(run)">检查30分钟完整Bar</el-button>
        <el-button size="small" type="primary" plain :disabled="run.state !== 'prepared' || !!signalBusy"
          :loading="signalBusy === run.run_id" @click="scanSignals(run)">扫描并记录策略信号</el-button>
        <el-button size="small" plain :disabled="!run.lifecycle?.universe?.length" @click="loadSignals(run)">查看信号</el-button>
        <el-button size="small" type="warning" plain :disabled="run.state !== 'prepared' || !!executionBusy" :loading="executionBusy === run.run_id+'queue'" @click="queueOrders(run)">风险检查并生成委托</el-button>
        <el-button size="small" type="success" plain :disabled="run.state !== 'prepared' || !!executionBusy" :loading="executionBusy === run.run_id+'process'" @click="processOrders(run)">处理下一可执行Bar</el-button>
        <el-button size="small" plain :disabled="run.state !== 'prepared' || !run.lifecycle?.universe?.length || !!executionAuditBusy"
          :loading="executionAuditBusy === run.run_id" @click="auditExecutionData(run)">审计真实行情与成交量</el-button>
        <el-button size="small" plain :disabled="!run.lifecycle?.universe?.length" @click="loadLedger(run)">查看独立账本</el-button>
      </div>
      <el-alert v-if="run.state === 'blocked'" type="warning" :closable="false"
        title="后台启动未执行：常驻执行循环尚未就绪。只有prepared状态允许手动操作；不会连接真实券商。" />
      <div v-if="signalRows[run.run_id]" class="bar30m-summary">
        <b>最近策略信号（最多50条）</b>
        <el-table :data="signalRows[run.run_id]" size="small" max-height="260" empty-text="暂无信号">
          <el-table-column prop="bar_timestamp" label="确认时间" min-width="165" />
          <el-table-column label="转债" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column prop="side" label="方向" width="65" />
          <el-table-column prop="signal_type" label="信号类型" min-width="120" />
          <el-table-column prop="reason" label="触发原因" min-width="220" show-overflow-tooltip />
          <el-table-column prop="status" label="状态" width="85" />
        </el-table>
        <div class="muted">信号按策略版本和Bar时间幂等保存；确认信号不等于委托或成交。</div>
      </div>
      <div v-if="executionAudits[run.run_id]" class="bar30m-summary">
        <b>本地 store.db 行情与成交量门禁检查</b>
        <el-alert :type="executionAudits[run.run_id].market_data_ready ? 'success' : 'warning'" :closable="false"
          :title="'通过 ' + executionAudits[run.run_id].ready_count + '/' + executionAudits[run.run_id].universe_count +
            ' 只；阻断 ' + executionAudits[run.run_id].blocked_count + ' 只。此检查只读真实本地数据库。'" />
        <el-table :data="executionAudits[run.run_id].items || []" size="small" max-height="240">
          <el-table-column label="转债" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column prop="bar_at" label="最新5m Bar" min-width="150" />
          <el-table-column prop="quote_age_seconds" label="Tick延迟(s)" width="100" />
          <el-table-column prop="trading_status" label="交易状态" width="100" />
          <el-table-column prop="market_phase" label="交易阶段" width="110" />
          <el-table-column label="成交量元数据" min-width="160">
            <template #default="{row}">{{ row.bar_volume_metadata?.trusted ? row.bar_volume_metadata.source + ' / ' + row.bar_volume_metadata.unit + ' / ' + row.bar_volume_metadata.mode + ' / ' + row.bar_volume_metadata.period : row.bar_volume_metadata?.reason }}</template>
          </el-table-column>
          <el-table-column label="阻断原因" min-width="220">
            <template #default="{row}">{{ row.reasons.join('；') || '通过' }}</template>
          </el-table-column>
        </el-table>
      </div>
      <div v-if="ledgerRows[run.run_id]" class="bar30m-summary">
        <b>run_id 独立模拟账本</b>
        <div>可用资金：{{ Number(ledgerRows[run.run_id].account?.available_cash || 0).toFixed(2) }}
          ｜冻结资金：{{ Number(ledgerRows[run.run_id].account?.frozen_cash || 0).toFixed(2) }}
          ｜已实现盈亏：{{ Number(ledgerRows[run.run_id].account?.realized_pnl || 0).toFixed(2) }}</div>
        <el-alert :type="ledgerRows[run.run_id].recovery_audit?.ready ? 'success' : 'error'" :closable="false"
          :title="ledgerRows[run.run_id].recovery_audit?.ready
            ? '账本重启一致性检查通过：冻结资金与未完成买单预留匹配'
            : '账本一致性异常，已禁止撮合：' + (ledgerRows[run.run_id].recovery_audit?.blockers || ['尚未取得检查结果']).join('；')" />
        <el-table :data="ledgerRows[run.run_id].orders || []" size="small" max-height="240" empty-text="暂无模拟委托">
          <el-table-column label="转债" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column prop="side" label="方向" width="65" />
          <el-table-column prop="status" label="状态" width="110" />
          <el-table-column prop="quantity" label="委托数量" width="90" />
          <el-table-column prop="filled" label="已成交" width="80" />
          <el-table-column label="操作" width="75">
            <template #default="{row}">
              <el-button v-if="['pending','partially_filled'].includes(row.status)" link type="danger" @click="cancelOrder(run,row.order_id)">撤单</el-button>
            </template>
          </el-table-column>
        </el-table>
        <b>最近成交记录</b>
        <el-table :data="ledgerRows[run.run_id].fills || []" size="small" max-height="180" empty-text="暂无成交">
          <el-table-column prop="bar_end" label="成交Bar" min-width="155" />
          <el-table-column label="转债" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row.code, row.bar_end, run.run_id)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column prop="side" label="方向" width="65" />
          <el-table-column prop="price" label="成交价" width="90" />
          <el-table-column prop="quantity" label="数量" width="80" />
          <el-table-column prop="fee" label="费用" width="80" />
        </el-table>
        <b>风控阻断与执行审计</b>
        <el-table :data="riskEvents(run.run_id)" size="small" max-height="180" empty-text="暂无风控阻断事件">
          <el-table-column prop="occurred_at" label="时间" min-width="150" />
          <el-table-column prop="event_type" label="事件" min-width="150" />
          <el-table-column label="转债" width="90"><template #default="{ row }"><el-button link type="primary" @click="openReplayKline(row.code)">{{ row.code }}</el-button></template></el-table-column>
          <el-table-column label="原因" min-width="220">
            <template #default="{row}">{{ (row.payload?.reasons || [row.payload?.reason || row.payload?.cancel_reason || '执行状态记录']).join('；') }}</template>
          </el-table-column>
        </el-table>
        <div class="muted">成交、费用、滑点及持仓按run_id隔离；未知成交量口径会阻断撮合。</div>
      </div>
      <div v-if="bar30m[run.run_id]" class="bar30m-summary">
        <div>30分钟完整Bar：{{ bar30m[run.run_id].complete_bar_count }} 根</div>
        <div>不完整候选：{{ bar30m[run.run_id].incomplete_bar_count }} 根（已排除）</div>
        <div v-for="item in bar30m[run.run_id].items || []" :key="item.code" class="bar30m-item">
          <span>{{ item.code }}</span><span>{{ item.complete_count }} 根</span><span>{{ item.latest_bar_at || "暂无完整Bar" }}</span>
        </div>
        <div class="muted">时间戳按Bar结束时间；仅按交易时段网格聚合，午休不拼接。只读检查，不生成信号或委托。</div>
      </div>
      <el-divider />
    </div>
  </el-card>
</template>

<style scoped>
.run-panel { margin: 12px 0; }
.head,.run-top,.actions { display:flex; align-items:center; justify-content:space-between; gap:10px; }
.run-row { padding: 8px 0; }
.muted { color:var(--el-text-color-secondary); font-size:12px; margin-top:4px; overflow-wrap:anywhere; }
.bar30m-summary { margin:10px 0; padding:10px; border:1px solid var(--el-border-color); border-radius:6px; font-size:12px; }
.bar30m-item { display:grid; grid-template-columns:100px 70px minmax(0,1fr); gap:8px; padding:4px 0; }
.run-meta,.codes { display:flex; flex-wrap:wrap; gap:8px; margin:10px 0; font-size:12px; color:var(--el-text-color-secondary); }
</style>
