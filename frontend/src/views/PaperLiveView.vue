<script setup lang="ts">
/** 实盘模拟（paper trading）：选择策略 → 引擎随实盘行情自动运行 →
    界面实时看到模拟持仓/委托/事件流/业绩与门禁状态。闭环第④步的操作台。 */
import { onMounted, onUnmounted, ref, computed } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";

const router = useRouter();

const engine = ref<{ running?: boolean; last_scan_at?: string | null; last_result?: any; error?: string } | null>(null);
const positions = ref<any[]>([]);
const summary = ref<{ counts?: Record<string, number>; pnl_by_event?: Record<string, number>; events?: any[] } | null>(null);
const strategies = ref<any[]>([]);
const approvals = ref<{ strategy_id: string; gate?: { passed?: boolean; stats?: any } }[]>([]);
const loadErr = ref("");
let timer: number | null = null;

async function load() {
  try {
    [engine.value, positions.value, summary.value] = await Promise.all([
      apiGet<{ running?: boolean; last_scan_at?: string | null; last_result?: any; error?: string } | null>("/api/strategy/fusion/paper/engine/status").catch(() => null),
      apiGet<any[]>("/api/strategy/fusion/paper/positions").catch(() => []),
      apiGet<{ counts?: Record<string, number>; pnl_by_event?: Record<string, number>; events?: any[] } | null>("/api/strategy/fusion/paper/summary").catch(() => null),
    ]);
    loadErr.value = "";
  } catch (e: any) { loadErr.value = e?.message || String(e); }
}
async function loadStrategies() {
  try {
    const r = await apiGet("/api/strategy/fusion/definitions");
    strategies.value = (r as any)?.definitions || (r as any)?.strategies || [];
  } catch { strategies.value = []; }
  try {
    const loop = await apiGet("/api/strategy/loop/overview");
    approvals.value = (loop as any)?.approvals || [];
  } catch { /* 驾驶舱聚合失败不阻塞本页 */ }
}
async function toggleEngine() {
  const running = engine.value?.running;
  try {
    await apiPost(`/api/strategy/fusion/paper/engine/${running ? "stop" : "start"}`, {});
    ElMessage.success(running ? "模拟引擎已停止" : "模拟引擎已启动");
    setTimeout(load, 1500);
  } catch (e) { ElMessage.error((e as Error).message); }
}
const eventRows = computed(() => (summary.value?.events || []).slice(0, 30));
onMounted(() => {
  load(); loadStrategies();
  timer = window.setInterval(load, 15000);
});
onUnmounted(() => { if (timer) window.clearInterval(timer); });
</script>

<template>
  <div class="pl-page">
    <div class="pl-head">
      <h2>实盘模拟（Paper Trading）</h2>
      <span class="hint">引擎按已批准策略随实盘行情自动生成模拟委托；15s 自动刷新</span>
    </div>
    <el-alert v-if="loadErr" type="error" :closable="false" :title="loadErr" />

    <!-- 引擎控制条 -->
    <el-card shadow="never" style="margin-bottom:12px">
      <div style="display:flex; gap:14px; align-items:center; flex-wrap:wrap">
        <el-tag :type="engine?.running ? 'success' : 'info'" effect="dark">
          引擎{{ engine?.running ? "运行中" : "未启动" }}</el-tag>
        <span class="hint">最近扫描：{{ engine?.last_scan_at || "-" }}</span>
        <el-button :type="engine?.running ? 'danger' : 'primary'" plain @click="toggleEngine">
          {{ engine?.running ? "停止引擎" : "启动模拟引擎" }}</el-button>
        <el-button @click="router.push('/strategy-loop')">返回闭环驾驶舱</el-button>
        <span class="hint" style="margin-left:auto">
          模拟业绩：入场 {{ summary?.counts?.entry ?? 0 }} · 平仓 {{ summary?.counts?.exit ?? 0 }} ·
          已实现盈亏 <b>{{ summary?.pnl_by_event?.exit ?? 0 }}</b></span>
      </div>
      <div v-if="engine?.error" class="hint" style="color:var(--el-color-danger); margin-top:6px">
        引擎错误：{{ engine.error }}</div>
    </el-card>

    <div class="pl-grid">
      <!-- 已批准策略与门禁 -->
      <el-card shadow="never" class="pl-card">
        <template #header><b>已批准策略（引擎执行范围）</b></template>
        <div v-if="!approvals.length" class="hint">
          尚无已批准策略：先在「策略回测 → 融合策略」完成回测与实盘审批（受模拟业绩门禁）。</div>
        <div v-for="a in approvals" :key="a.strategy_id" class="ap-row">
          <b>{{ a.strategy_id }}</b>
          <el-tag :type="a.gate?.passed ? 'success' : 'danger'" size="small">
            {{ a.gate?.passed ? "门禁通过" : "未达标" }}</el-tag>
          <span class="hint">{{ a.gate?.stats?.paper_days ?? 0 }}天/{{ a.gate?.stats?.closed_trades ?? 0 }}笔/
            胜率{{ a.gate?.stats?.win_rate != null ? (a.gate.stats.win_rate * 100).toFixed(0) + "%" : "-" }}</span>
        </div>
        <el-divider style="margin:10px 0" />
        <div class="hint">可用策略定义（{{ strategies.length }} 个）：</div>
        <div class="hint" style="margin-top:4px">
          {{ strategies.slice(0, 8).map((s) => s.name || s.strategy_id || s.id).join("、") || "（加载中）" }}</div>
      </el-card>

      <!-- 模拟持仓 -->
      <el-card shadow="never" class="pl-card">
        <template #header><b>当前模拟持仓</b></template>
        <table v-if="positions.length" class="mini-table">
          <thead><tr><th>代码</th><th>数量</th><th>开仓价</th><th>状态</th></tr></thead>
          <tbody>
            <tr v-for="p in positions" :key="p.code || p.position_id">
              <td>{{ p.code }}</td><td>{{ p.quantity ?? p.num ?? "-" }}</td>
              <td>{{ p.price ?? p.entry_price ?? "-" }}</td>
              <td>{{ p.status || (p.pending_exit ? "退出挂单中" : "持有") }}</td>
            </tr>
          </tbody>
        </table>
        <div v-else class="hint">（空仓——引擎运行后信号触发会自动开模拟仓）</div>
      </el-card>
    </div>

    <!-- 模拟事件流 -->
    <el-card shadow="never" style="margin-top:12px">
      <template #header><b>模拟事件流（最近 30 条）</b></template>
      <table v-if="eventRows.length" class="mini-table">
        <thead><tr><th>时间</th><th>类型</th><th>代码</th><th>价</th><th>量</th><th>盈亏</th><th>说明</th></tr></thead>
        <tbody>
          <tr v-for="(e, i) in eventRows" :key="i">
            <td>{{ String(e.occurred_at || "").replace("T", " ").slice(5, 19) }}</td>
            <td><el-tag size="small" :type="e.event_type === 'exit' ? 'warning' : 'primary'">{{ e.event_type }}</el-tag></td>
            <td>{{ e.code }}</td><td>{{ e.price ?? "-" }}</td><td>{{ e.quantity ?? "-" }}</td>
            <td :class="(e.pnl ?? 0) > 0 ? 'up' : ((e.pnl ?? 0) < 0 ? 'down' : '')">{{ e.pnl ?? "-" }}</td>
            <td class="reason">{{ e.reason || "-" }}</td>
          </tr>
        </tbody>
      </table>
      <div v-else class="hint">尚无模拟事件（引擎启动 + 交易时段信号触发后产生）</div>
    </el-card>
  </div>
</template>

<style scoped>
.pl-page { padding: 4px 0 24px; }
.pl-head { display: flex; align-items: baseline; gap: 14px; margin-bottom: 10px; flex-wrap: wrap; }
.pl-head h2 { margin: 0; font-size: 17px; color: var(--el-text-color-primary); }
.hint { color: var(--el-text-color-secondary); font-size: 12px; }
.pl-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
@media (max-width: 1100px) { .pl-grid { grid-template-columns: 1fr; } }
.ap-row { display: flex; align-items: center; gap: 8px; padding: 5px 0; flex-wrap: wrap;
  border-bottom: 1px dashed var(--el-border-color-lighter); color: var(--el-text-color-regular); font-size: 13px; }
.mini-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.mini-table th, .mini-table td { border-bottom: 1px solid var(--el-border-color-lighter);
  padding: 4px 6px; text-align: left; color: var(--el-text-color-regular); }
.mini-table th { color: var(--el-text-color-secondary); font-weight: 600; }
.reason { color: var(--el-text-color-secondary); font-size: 11px; max-width: 340px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
</style>
