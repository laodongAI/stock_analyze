<script setup lang="ts">
import { onMounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { apiGet, apiPost } from "@/api/http";

interface RunRow {
  run_id: string; combination_id: string; combination_version: number; state: string;
  selection_run_id: string; initial_cash?: number; available_cash?: number;
  execution_connected: boolean; ledger_ready: boolean;
  lifecycle?: { universe?: Array<{code:string; ordinal:number}>; events?: Array<any>; blockers?: string[] };
}
const rows = ref<RunRow[]>([]);
const busy = ref("");
const error = ref("");
const bar30m = ref<Record<string, any>>({});
const bar30mBusy = ref("");
const signalRows = ref<Record<string, any[]>>({});
const signalBusy = ref("");
const stateLabel: Record<string,string> = {
  configured: "待准备", prepared: "已固定选债池", blocked: "启动被门禁阻止", stopped: "已停止",
};
async function refresh() {
  try {
    const r = await apiGet("/api/strategy/runs");
    rows.value = r.items || [];
    error.value = "";
  } catch (e:any) { error.value = e?.message || String(e); }
}
async function act(run: RunRow, action: "prepare"|"start"|"stop") {
  busy.value = run.run_id + action;
  try {
    const r = await apiPost(`/api/strategy/runs/${run.run_id}/${action}`, {});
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
    const result = await apiGet("/api/strategy/runs/" + run.run_id + "/market");
    ElMessage.info("行情新鲜度：" + result.fresh_count + "/" + result.universe_count + "；只读诊断，不会触发交易");
  } catch (e:any) { ElMessage.error(e?.message || "行情检查失败"); }
}
async function inspect30m(run: RunRow) {
  bar30mBusy.value = run.run_id;
  try {
    const result = await apiGet("/api/strategy/runs/" + run.run_id + "/market/30m");
    bar30m.value[run.run_id] = result;
    ElMessage.info("30分钟完整Bar：" + result.complete_bar_count + "根；不完整候选：" + result.incomplete_bar_count + "根。仅展示完整Bar，不触发交易");
  } catch (e:any) { ElMessage.error(e?.message || "30分钟K线检查失败"); }
  finally { bar30mBusy.value = ""; }
}
async function scanSignals(run: RunRow) {
  signalBusy.value = run.run_id;
  try {
    const result = await apiPost("/api/strategy/runs/" + run.run_id + "/signals/scan", {});
    const history = await apiGet("/api/strategy/runs/" + run.run_id + "/signals?limit=50");
    signalRows.value[run.run_id] = history.items || [];
    ElMessage.info("本次扫描新增信号：" + result.created_count + "；扫描标的：" + result.scanned_count + "。信号只记录，不会下单");
  } catch (e:any) { ElMessage.error(e?.message || "信号扫描失败"); }
  finally { signalBusy.value = ""; }
}
async function loadSignals(run: RunRow) {
  try {
    const result = await apiGet("/api/strategy/runs/" + run.run_id + "/signals?limit=50");
    signalRows.value[run.run_id] = result.items || [];
  } catch (e:any) { ElMessage.error(e?.message || "信号历史读取失败"); }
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
      title="仅 PAPER_ONLY。当前可固定10只标的并执行启动门禁；独立行情订阅、撮合与运行循环尚未接通，因此启动请求可能被安全阻断。" />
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
          :disabled="run.state !== 'configured' || !!busy" :loading="busy === run.run_id+'prepare'"
          @click="act(run,'prepare')">准备并固定10只标的</el-button>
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
      </div>
      <el-alert v-if="run.state === 'blocked'" type="warning" :closable="false"
        title="启动未执行：执行服务未就绪。此状态不会生成模拟委托，也不会连接真实券商。" />
      <div v-if="signalRows[run.run_id]" class="bar30m-summary">
        <b>最近策略信号（最多50条）</b>
        <el-table :data="signalRows[run.run_id]" size="small" max-height="260" empty-text="暂无信号">
          <el-table-column prop="bar_timestamp" label="确认时间" min-width="165" />
          <el-table-column prop="code" label="转债" width="90" />
          <el-table-column prop="side" label="方向" width="65" />
          <el-table-column prop="signal_type" label="信号类型" min-width="120" />
          <el-table-column prop="reason" label="触发原因" min-width="220" show-overflow-tooltip />
          <el-table-column prop="status" label="状态" width="85" />
        </el-table>
        <div class="muted">信号按策略版本和Bar时间幂等保存；确认信号不等于委托或成交。</div>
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
