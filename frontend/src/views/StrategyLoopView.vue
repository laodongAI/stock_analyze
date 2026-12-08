<script setup lang="ts">
/** 策略闭环驾驶舱（深色主题适配版）：每一步都可操作。
    ⑳数据健康(审计+回补+任务日志) → ①构建回测 → ②宏观选债 → ③微观T0 → ④模拟验证 → ⑤实盘门禁。 */
import { onMounted, onUnmounted, ref, computed } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import RunInstancesPanel from "@/components/strategy-sets/RunInstancesPanel.vue";

const router = useRouter();

interface GateStats { paper_days: number; entries: number; closed_trades: number;
                      win_rate: number | null; avg_pnl: number | null; total_pnl: number }
interface Gate { passed: boolean; fail_reasons: string[]; stats: GateStats }
interface LoopOverview {
  as_of: string;
  macro: Record<string, any> & { error?: string; trend?: string; vol_zone?: string;
                                 trend_score?: number; position_mult?: number; notes?: string[] };
  macro_pool: { error?: string; rows?: any[] };
  t0: { error?: string; last_scan?: string | null; signal_count?: number;
        last_signals?: any[]; macro_regime?: string | null; macro_pool_codes?: string[] };
  paper: { counts?: Record<string, number>; pnl_by_event?: Record<string, number>; error?: string };
  degradation: any[];
  approvals: { strategy_id: string; gate: Gate }[];
  selfopt_best: any;
  live_positions: { code: string; name?: string; num: number; pnl_pct?: number | null }[];
}
interface AuditRow { category?: string; objects?: number; coverage?: string; completeness?: string }
interface BackfillStatus { running?: boolean; done?: number; failed?: number; waiting?: boolean }

const data = ref<LoopOverview | null>(null);
const loadErr = ref("");
let timer: number | null = null;

// 数据健康面板
const audit = ref<{ rows?: AuditRow[]; as_of?: string } | null>(null);
const backfill = ref<BackfillStatus | null>(null);
const logDrawer = ref(false);
const logTitle = ref("");
const logLines = ref<string[]>([]);
const paperEngine = ref<{ running?: boolean; last_scan_at?: string | null } | null>(null);

async function load() {
  try {
    data.value = await apiGet("/api/strategy/loop/overview");
    loadErr.value = "";
  } catch (e: any) { loadErr.value = e?.message || String(e); }
}
async function loadAudit() {
  try { audit.value = await apiGet("/api/data/audit"); } catch { audit.value = null; }
  try { backfill.value = await apiGet("/api/data/backfill/status"); } catch { backfill.value = null; }
}
async function loadPaperEngine() {
  try { paperEngine.value = await apiGet("/api/strategy/fusion/paper/engine/status"); }
  catch { paperEngine.value = null; }
}
onMounted(() => {
  load(); loadAudit(); loadPaperEngine();
  timer = window.setInterval(() => { load(); loadPaperEngine(); }, 30000);
});
onUnmounted(() => { if (timer) window.clearInterval(timer); });

const trendText = computed(() => {
  const t = data.value?.macro?.trend;
  return t === "risk_on" ? "进攻（risk_on）" : t === "risk_off" ? "防守（risk_off）" : t || "未知";
});

// ---- 操作 ----
async function triggerBackfill() {
  try {
    await apiPost("/api/data/backfill", {});
    ElMessage.success("数据回补任务已启动（缺口日逐券补采，可在数据审查页看进度）");
    setTimeout(loadAudit, 2000);
  } catch (e) { ElMessage.error((e as Error).message); }
}
async function togglePaperEngine() {
  const running = paperEngine.value?.running;
  try {
    await apiPost(`/api/strategy/fusion/paper/engine/${running ? "stop" : "start"}`, {});
    ElMessage.success(running ? "模拟引擎已停止" : "模拟引擎已启动（交易时段自动扫描已批准策略）");
    setTimeout(loadPaperEngine, 1500);
  } catch (e) { ElMessage.error((e as Error).message); }
}
async function openLog(name: string, title: string) {
  logTitle.value = title;
  logLines.value = ["加载中…"];
  logDrawer.value = true;
  try {
    const r = await apiGet(`/api/ops/logs/${name}?lines=80`);
    logLines.value = (r as any)?.lines?.length ? (r as any).lines : ["（日志为空）"];
  } catch (e) {
    // 任务日志文件类（research/selfopt 落盘日志）尝试 data 日志源
    try {
      const r2 = await apiGet(`/api/ops/logs/${name === "app" ? "app" : name}?lines=80`);
      logLines.value = (r2 as any)?.lines || ["（无日志）"];
    } catch {
      logLines.value = ["读取失败：" + (e as Error).message];
    }
  }
}
const goto = (path: string) => router.push(path);
</script>

<template>
  <div class="loop-page">
    <RunInstancesPanel />
    <div class="loop-head">
      <h2>策略闭环驾驶舱</h2>
      <span class="hint">每一步都可操作；数据 {{ data?.as_of || "…" }}（30s 自动刷新）</span>
    </div>
    <el-alert v-if="loadErr" type="error" :closable="false" :title="`总览加载失败：${loadErr}`" />

    <!-- 流程指示条（可点击跳转） -->
    <div class="flow-bar">
      <div class="flow-node ok clickable" @click="goto('/data-audit')" title="数据健康与回补">
        <b>⓪ 数据健康</b><span>{{ backfill?.running ? "回补进行中" : "审计/回补入口" }}</span></div>
      <div class="flow-arrow">→</div>
      <div class="flow-node ok clickable" @click="goto('/backtest')" title="构建与回测">
        <b>① 构建与回测</b><span>策略库 / 回测任务</span></div>
      <div class="flow-arrow">→</div>
      <div class="flow-node clickable" :class="data?.macro?.trend ? 'ok' : ''" @click="load()">
        <b>② 宏观选债</b><span>{{ trendText }}<template v-if="data?.macro?.vol_zone"> · {{ data.macro.vol_zone }}</template></span></div>
      <div class="flow-arrow">→</div>
      <div class="flow-node" :class="data?.t0?.last_scan ? 'ok' : ''">
        <b>③ 微观执行</b><span>T+0 信号 {{ data?.t0?.signal_count ?? 0 }} 条</span></div>
      <div class="flow-arrow">→</div>
      <div class="flow-node" :class="paperEngine?.running ? 'ok' : 'warn'">
        <b>④ 模拟验证</b><span>{{ paperEngine?.running ? "引擎运行中" : "引擎未启动" }}</span></div>
      <div class="flow-arrow">→</div>
      <div class="flow-node" :class="(data?.approvals?.length || 0) > 0 ? 'ok' : 'warn'">
        <b>⑤ 实盘门禁</b><span>{{ (data?.approvals || []).filter(a => a.gate?.passed).length }}/{{ data?.approvals?.length || 0 }} 达标</span></div>
    </div>

    <div class="grid-2">
      <!-- 0 数据健康（闭环地基） -->
      <el-card shadow="never" class="sec-card">
        <template #header><b>⓪ 数据健康（闭环地基）</b>
          <el-button size="small" style="margin-left:10px" @click="loadAudit()">重新审计</el-button>
          <el-button size="small" type="primary" plain :disabled="backfill?.running" @click="triggerBackfill">
            {{ backfill?.running ? "回补进行中…" : "触发数据回补" }}</el-button>
        </template>
        <div v-if="audit?.rows?.length" class="kv">
          <span>审计 {{ audit.as_of?.slice(11, 19) || "-" }}：</span>
          <span v-for="(r, i) in audit.rows.slice(0, 4)" :key="i" class="tag-like">
            {{ r.category || r.objects }} 完整度 {{ r.completeness ?? "-" }}</span>
        </div>
        <div v-else class="hint">审计数据加载中（详表在「数据审查」页）</div>
        <div class="ops-row">
          <el-button size="small" @click="openLog('app', '应用日志（tail 80）')">应用日志</el-button>
          <el-button size="small" @click="openLog('mongodb', 'MongoDB 日志')">Mongo 日志</el-button>
          <el-button size="small" @click="goto('/data-audit')">打开数据审查页 →</el-button>
        </div>
      </el-card>

      <!-- 1 宏观选债 -->
      <el-card shadow="never" class="sec-card">
        <template #header><b>② 宏观选债（长周期池）</b>
          <span class="hint">趋势分 {{ data?.macro?.trend_score ?? "-" }}/4 · 仓位系数 {{ data?.macro?.position_mult ?? "-" }}</span>
        </template>
        <div v-if="data?.macro?.error" class="empty">{{ data.macro.error }}</div>
        <template v-else>
          <ul class="notes">
            <li v-for="(n, i) in (data?.macro?.notes || []).slice(0, 3)" :key="i">{{ n }}</li>
          </ul>
          <table v-if="data?.macro_pool?.rows?.length" class="mini-table">
            <thead><tr><th>#</th><th>代码</th><th>名称</th><th>综合分</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="(r, i) in data.macro_pool.rows.slice(0, 8)" :key="r.code">
                <td>{{ i + 1 }}</td><td>{{ r.code }}</td><td>{{ r.name || "-" }}</td>
                <td>{{ r.score != null ? Number(r.score).toFixed(1) : "-" }}</td>
                <td><el-button size="small" link type="primary"
                       @click="goto(`/detail?code=${r.code}`)">看图</el-button></td>
              </tr>
            </tbody>
          </table>
        </template>
      </el-card>

      <!-- 2 微观执行 + 模拟引擎 -->
      <el-card shadow="never" class="sec-card">
        <template #header><b>③ 微观执行 · ④ 模拟验证</b></template>
        <div class="kv"><span>T+0 最近扫描：</span><b>{{ data?.t0?.last_scan || "-" }}</b>
          <span style="margin-left:10px">信号：</span><b>{{ data?.t0?.signal_count ?? 0 }} 条</b></div>
        <div class="kv"><span>宏观闸门：</span><b>{{ data?.t0?.macro_regime || "neutral" }}</b>
          <span style="margin-left:10px">selfopt 最优：</span><b>{{ data?.selfopt_best?.name || "-" }}</b></div>
        <el-divider style="margin:8px 0" />
        <div class="kv"><span>模拟引擎：</span>
          <el-tag :type="paperEngine?.running ? 'success' : 'info'" size="small">
            {{ paperEngine?.running ? "运行中" : "未启动" }}</el-tag>
          <el-button size="small" :type="paperEngine?.running ? 'danger' : 'primary'" plain
                     style="margin-left:10px" @click="togglePaperEngine">
            {{ paperEngine?.running ? "停止引擎" : "启动模拟引擎" }}</el-button>
        </div>
        <div class="kv"><span>paper 业绩：</span>
          <b>入场 {{ data?.paper?.counts?.entry ?? 0 }} · 平仓 {{ data?.paper?.counts?.exit ?? 0 }} ·
             盈亏 {{ data?.paper?.pnl_by_event?.exit ?? 0 }}</b></div>
        <div class="ops-row">
          <el-button size="small" @click="goto('/paper-live')">打开实盘模拟页 →</el-button>
          <el-button size="small" @click="openLog('app', '应用日志')">引擎日志</el-button>
        </div>
      </el-card>

      <!-- 3 实盘门禁与持仓 -->
      <el-card shadow="never" class="sec-card">
        <template #header><b>⑤ 实盘门禁与持仓</b>
          <el-button size="small" style="margin-left:10px" @click="goto('/backtest')">审批入口（回测页）</el-button>
        </template>
        <div v-if="!data?.approvals?.length" class="empty">尚无已批准策略（批准受模拟业绩门禁 fail-closed）</div>
        <div v-for="a in (data?.approvals || [])" :key="a.strategy_id" class="gate-row">
          <b>{{ a.strategy_id }}</b>
          <el-tag :type="a.gate?.passed ? 'success' : 'danger'" size="small">
            {{ a.gate?.passed ? "门禁通过" : "门禁未通过" }}</el-tag>
          <span class="hint">{{ a.gate?.stats?.paper_days ?? 0 }}天 · {{ a.gate?.stats?.closed_trades ?? 0 }}笔 ·
            胜率 {{ a.gate?.stats?.win_rate != null ? (a.gate.stats.win_rate * 100).toFixed(0) + "%" : "-" }}</span>
        </div>
        <table v-if="data?.live_positions?.length" class="mini-table">
          <thead><tr><th>实盘持仓</th><th>数量</th><th>盈亏%</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="p in data.live_positions" :key="p.code">
              <td>{{ p.name || p.code }}</td><td>{{ p.num }}</td>
              <td :class="(p.pnl_pct ?? 0) > 0 ? 'up' : 'down'">{{ p.pnl_pct ?? "-" }}</td>
              <td><el-button size="small" link type="primary"
                     @click="goto(`/trade?code=${p.code}&name=${encodeURIComponent(p.name || '')}&action=sell`)">卖出</el-button></td>
            </tr>
          </tbody>
        </table>
      </el-card>
    </div>

    <!-- 任务日志抽屉 -->
    <el-drawer v-model="logDrawer" :title="logTitle" size="45%">
      <pre class="log-pre">{{ logLines.join("\n") }}</pre>
    </el-drawer>
  </div>
</template>

<style scoped>
/* 全部跟随深色主题变量（html.dark 下 EP 变量自动切换） */
.loop-page { padding: 4px 0 24px; }
.loop-head { display: flex; align-items: baseline; gap: 14px; margin-bottom: 10px; flex-wrap: wrap; }
.loop-head h2 { margin: 0; font-size: 17px; color: var(--el-text-color-primary); }
.hint { color: var(--el-text-color-secondary); font-size: 12px; }
.flow-bar { display: flex; align-items: stretch; gap: 6px; flex-wrap: wrap; margin-bottom: 14px; }
.flow-node { flex: 1; min-width: 148px; border: 1px solid var(--el-border-color); border-radius: 8px;
  padding: 8px 12px; background: var(--el-fill-color-light); display: flex; flex-direction: column; gap: 2px; }
.flow-node b { font-size: 13px; color: var(--el-text-color-primary); }
.flow-node span { font-size: 12px; color: var(--el-text-color-secondary); }
.flow-node.ok { border-color: var(--el-color-success-light-5); }
.flow-node.warn { border-color: var(--el-color-warning-light-5); }
.flow-node.clickable { cursor: pointer; }
.flow-node.clickable:hover { border-color: var(--el-color-primary); }
.flow-arrow { align-self: center; color: var(--el-text-color-placeholder); }
.grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
@media (max-width: 1200px) { .grid-2 { grid-template-columns: 1fr; } }
.notes { margin: 0 0 8px; padding-left: 18px; font-size: 12px; color: var(--el-text-color-regular); }
.notes li { margin: 2px 0; }
.mini-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.mini-table th, .mini-table td { border-bottom: 1px solid var(--el-border-color-lighter);
  padding: 4px 6px; text-align: left; color: var(--el-text-color-regular); }
.mini-table th { color: var(--el-text-color-secondary); font-weight: 600; }
.kv { font-size: 13px; margin: 4px 0; display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  color: var(--el-text-color-regular); }
.tag-like { font-size: 11px; background: var(--el-fill-color); border-radius: 4px;
  padding: 2px 8px; color: var(--el-text-color-secondary); }
.ops-row { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
.empty { color: var(--el-text-color-secondary); font-size: 13px; padding: 12px 0; }
.gate-row { padding: 6px 0; border-bottom: 1px dashed var(--el-border-color-lighter); font-size: 13px;
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap; color: var(--el-text-color-regular); }
.up { color: var(--el-color-danger); } .down { color: var(--el-color-success); }
.log-pre { font-size: 11px; line-height: 1.6; color: var(--el-text-color-regular);
  white-space: pre-wrap; word-break: break-all; margin: 0; }
</style>
