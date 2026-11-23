<script setup lang="ts">
/** 策略闭环驾驶舱：宏观选债 → 微观执行 → 模拟验证 → 实盘门禁，一屏总览。
    数据源 /api/strategy/loop/overview（后端 60s TTL 聚合）。 */
import { onMounted, onUnmounted, ref, computed } from "vue";
import { apiGet } from "@/api/http";

interface GateStats { paper_days: number; entries: number; closed_trades: number;
                      win_rate: number | null; avg_pnl: number | null; total_pnl: number }
interface Gate { passed: boolean; fail_reasons: string[]; stats: GateStats;
                 thresholds: { min_days: number; min_trades: number; min_winrate: number; min_avg_pnl: number } }
interface MacroRow { code: string; name?: string; score?: number; reasons?: string[] }
interface LoopOverview {
  as_of: string;
  macro: Record<string, any> & { error?: string; trend?: string; vol_zone?: string;
                                 trend_score?: number; position_mult?: number; notes?: string[] };
  macro_pool: { error?: string; rows?: MacroRow[]; weights?: Record<string, number> };
  t0: { error?: string; last_scan?: string | null; signal_count?: number;
        last_signals?: any[]; volume_rank?: any[]; macro_regime?: string | null; macro_pool_codes?: string[] };
  paper: { counts?: Record<string, number>; pnl_by_event?: Record<string, number>;
           events?: any[]; error?: string };
  degradation: any[];
  approvals: { strategy_id: string; gate: Gate }[];
  selfopt_best: { variant: string; name: string; days: number; avg_ret: number | null; win_rate: number | null } | null;
  live_positions: { code: string; name?: string; num: number; pnl_pct?: number | null }[];
}

const data = ref<LoopOverview | null>(null);
const loadErr = ref("");
let timer: number | null = null;

async function load() {
  try {
    data.value = await apiGet("/api/strategy/loop/overview");
    loadErr.value = "";
  } catch (e: any) {
    loadErr.value = e?.message || String(e);
  }
}
onMounted(() => {
  load();
  timer = window.setInterval(load, 30000);   // 前端 30s（后端自身 60s TTL）
});
onUnmounted(() => { if (timer) window.clearInterval(timer); });

const trendText = computed(() => {
  const t = data.value?.macro?.trend;
  return t === "risk_on" ? "进攻（risk_on）" : t === "risk_off" ? "防守（risk_off）" : t || "未知";
});
const gateTotal = computed(() => {
  const list = data.value?.approvals || [];
  return { total: list.length, passed: list.filter(a => a.gate?.passed).length };
});
const fmtPct = (v: number | null | undefined, d = 1) =>
  v == null ? "-" : (v > 0 ? "+" : "") + (v * 100).toFixed(d) + "%";
</script>

<template>
  <div class="loop-page">
    <div class="loop-head">
      <h2>策略闭环驾驶舱</h2>
      <span class="hint">选债 → 交易 → 模拟验证 → 实盘门禁；数据 {{ data?.as_of || "…" }}（30s 自动刷新）</span>
    </div>
    <el-alert v-if="loadErr" type="error" :closable="false" :title="`总览加载失败：${loadErr}`" />

    <!-- 流程指示条 -->
    <div class="flow-bar">
      <div class="flow-node ok"><b>① 构建与回测</b><span>fusion / lab / 组合job</span></div>
      <div class="flow-arrow">→</div>
      <div class="flow-node" :class="data?.macro?.trend ? 'ok' : ''">
        <b>② 宏观选债</b><span>{{ trendText }}<template v-if="data?.macro?.vol_zone"> · {{ data.macro.vol_zone }}</template></span>
      </div>
      <div class="flow-arrow">→</div>
      <div class="flow-node" :class="data?.t0?.last_scan ? 'ok' : ''">
        <b>③ 微观执行</b><span>T+0 信号 {{ data?.t0?.signal_count ?? 0 }} 条</span>
      </div>
      <div class="flow-arrow">→</div>
      <div class="flow-node" :class="(data?.paper?.counts?.exit ?? 0) > 0 ? 'ok' : ''">
        <b>④ 模拟验证</b><span>平仓 {{ data?.paper?.counts?.exit ?? 0 }} 笔</span>
      </div>
      <div class="flow-arrow">→</div>
      <div class="flow-node" :class="gateTotal.total > 0 ? (gateTotal.passed === gateTotal.total ? 'ok' : 'warn') : ''">
        <b>⑤ 实盘门禁</b><span>{{ gateTotal.passed }}/{{ gateTotal.total }} 策略达标</span>
      </div>
    </div>

    <div class="grid-2">
      <!-- 宏观选债 -->
      <el-card shadow="never">
        <template #header><b>① 宏观选债（长周期池）</b>　
          <span class="hint">趋势分 {{ data?.macro?.trend_score ?? "-" }}/4 · 建议仓位系数 {{ data?.macro?.position_mult ?? "-" }}</span>
        </template>
        <div v-if="data?.macro?.error" class="empty">{{ data.macro.error }}</div>
        <template v-else>
          <ul class="notes">
            <li v-for="(n, i) in (data?.macro?.notes || []).slice(0, 4)" :key="i">{{ n }}</li>
          </ul>
          <table v-if="data?.macro_pool?.rows?.length" class="mini-table">
            <thead><tr><th>#</th><th>代码</th><th>名称</th><th>综合分</th><th>入选理由</th></tr></thead>
            <tbody>
              <tr v-for="(r, i) in data.macro_pool.rows.slice(0, 10)" :key="r.code">
                <td>{{ i + 1 }}</td><td>{{ r.code }}</td><td>{{ r.name || "-" }}</td>
                <td>{{ r.score != null ? Number(r.score).toFixed(1) : "-" }}</td>
                <td class="reason">{{ (r.reasons || []).join("；") || "-" }}</td>
              </tr>
            </tbody>
          </table>
          <div v-else class="empty">宏观选债暂无结果（{{ data?.macro_pool?.error || "比价表/条款数据待同步" }}）</div>
        </template>
      </el-card>

      <!-- 微观执行 -->
      <el-card shadow="never">
        <template #header><b>② 微观执行（当日 T+0）</b>　
          <span class="hint">最近扫描 {{ data?.t0?.last_scan || "-" }}</span>
        </template>
        <div v-if="data?.t0?.error" class="empty">{{ data.t0.error }}</div>
        <template v-else>
          <div class="kv"><span>宏观闸门注入：</span>
            <b :class="data?.t0?.macro_regime === 'risk_off' || data?.t0?.macro_regime === 'risk_tight' ? 'warn-text' : ''">
              {{ data?.t0?.macro_regime || "neutral" }}
              {{ ["risk_off", "risk_tight"].includes(data?.t0?.macro_regime || "") ? "（扫描池已收窄：持仓+宏观池）" : "" }}
            </b></div>
          <div class="kv"><span>宏观池标的：</span><b>{{ (data?.t0?.macro_pool_codes || []).length }} 只</b>
            <span class="codes">{{ (data?.t0?.macro_pool_codes || []).join(" ") || "-" }}</span></div>
          <div class="kv"><span>当前信号：</span><b>{{ data?.t0?.signal_count ?? 0 }} 条</b></div>
          <table v-if="data?.t0?.last_signals?.length" class="mini-table">
            <thead><tr><th>时间</th><th>代码</th><th>类型</th><th>说明</th></tr></thead>
            <tbody>
              <tr v-for="(s, i) in data.t0.last_signals.slice(0, 6)" :key="i">
                <td>{{ (s.time || s.ts || "").slice(-8) }}</td><td>{{ s.code }}</td>
                <td>{{ s.kind || s.type }}</td><td class="reason">{{ s.detail || s.reason || "-" }}</td>
              </tr>
            </tbody>
          </table>
          <div class="hint" style="margin-top:6px">selfopt 最优变体：
            <b>{{ data?.selfopt_best?.name || "-" }}</b>
            <span v-if="data?.selfopt_best?.days">（{{ data.selfopt_best.days }} 日评估，均收益
              {{ fmtPct(data.selfopt_best.avg_ret, 3) }}，胜率 {{ fmtPct(data.selfopt_best.win_rate, 0) }}）</span>
          </div>
        </template>
      </el-card>

      <!-- 模拟验证 -->
      <el-card shadow="never">
        <template #header><b>③ 模拟验证（paper）</b></template>
        <div v-if="data?.paper?.error" class="empty">{{ data.paper.error }}</div>
        <template v-else>
          <div class="kv"><span>入场事件：</span><b>{{ data?.paper?.counts?.entry ?? 0 }}</b>
            <span style="margin-left:12px">平仓事件：</span><b>{{ data?.paper?.counts?.exit ?? 0 }}</b></div>
          <div class="kv"><span>已实现盈亏：</span>
            <b :class="(data?.paper?.pnl_by_event?.exit ?? 0) >= 0 ? 'up' : 'down'">
              {{ data?.paper?.pnl_by_event?.exit ?? 0 }}</b></div>
          <div v-if="data?.degradation?.length" class="warn-box">
            <b>⚠ 性能退化警报（{{ data.degradation.length }}）</b>
            <div v-for="(d, i) in data.degradation.slice(0, 4)" :key="i" class="reason">
              {{ d.strategy_id || d.strategy || "-" }}：{{ d.reason || d.message || JSON.stringify(d).slice(0, 80) }}</div>
          </div>
          <div v-else class="hint" style="margin-top:6px">无性能退化警报</div>
        </template>
      </el-card>

      <!-- 实盘门禁 + 持仓 -->
      <el-card shadow="never">
        <template #header><b>④ 实盘门禁与持仓</b></template>
        <div v-if="!data?.approvals?.length" class="empty">
          尚无已批准策略。批准入口在「策略回测 → 融合策略 → 实盘审批」，受模拟业绩门禁（fail-closed）。</div>
        <template v-else>
          <div v-for="a in data.approvals" :key="a.strategy_id" class="gate-row">
            <b>{{ a.strategy_id }}</b>
            <el-tag :type="a.gate?.passed ? 'success' : 'danger'" size="small">
              {{ a.gate?.passed ? "门禁通过" : "门禁未通过" }}</el-tag>
            <span class="hint">验证 {{ a.gate?.stats?.paper_days ?? 0 }} 天 ·
              平仓 {{ a.gate?.stats?.closed_trades ?? 0 }} 笔 ·
              胜率 {{ a.gate?.stats?.win_rate != null ? (a.gate.stats.win_rate * 100).toFixed(0) + "%" : "-" }} ·
              单笔均 {{ a.gate?.stats?.avg_pnl ?? "-" }}</span>
            <div v-if="a.gate?.fail_reasons?.length" class="warn-box small">
              <div v-for="(f, i) in a.gate.fail_reasons" :key="i">{{ f }}</div>
            </div>
          </div>
        </template>
        <div style="margin-top:10px">
          <div class="hint">实盘持仓：</div>
          <table v-if="data?.live_positions?.length" class="mini-table">
            <thead><tr><th>代码</th><th>名称</th><th>数量</th><th>盈亏%</th></tr></thead>
            <tbody>
              <tr v-for="p in data.live_positions" :key="p.code">
                <td>{{ p.code }}</td><td>{{ p.name || "-" }}</td><td>{{ p.num }}</td>
                <td :class="(p.pnl_pct ?? 0) > 0 ? 'up' : 'down'">{{ p.pnl_pct ?? "-" }}</td>
              </tr>
            </tbody>
          </table>
          <div v-else class="hint">（空仓）</div>
        </div>
      </el-card>
    </div>
  </div>
</template>

<style scoped>
.loop-page { padding: 4px 0 24px; }
.loop-head { display: flex; align-items: baseline; gap: 14px; margin-bottom: 10px; flex-wrap: wrap; }
.loop-head h2 { margin: 0; font-size: 17px; }
.flow-bar { display: flex; align-items: stretch; gap: 6px; flex-wrap: wrap; margin-bottom: 14px; }
.flow-node { flex: 1; min-width: 150px; border: 1px solid #dcdfe6; border-radius: 8px;
  padding: 8px 12px; background: #f7f8fa; display: flex; flex-direction: column; gap: 2px; }
.flow-node b { font-size: 13px; }
.flow-node span { font-size: 12px; color: #7a8794; }
.flow-node.ok { border-color: #82c99a; background: #f4fbf6; }
.flow-node.warn { border-color: #e5989b; background: #fdf5f6; }
.flow-arrow { align-self: center; color: #b0b7c0; }
.grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
@media (max-width: 1200px) { .grid-2 { grid-template-columns: 1fr; } }
.notes { margin: 0 0 8px; padding-left: 18px; font-size: 12px; color: #5b6b7c; }
.notes li { margin: 2px 0; }
.mini-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.mini-table th, .mini-table td { border-bottom: 1px solid #eef1f4; padding: 4px 6px; text-align: left; }
.mini-table th { color: #7a8794; font-weight: 600; background: #fafbfc; }
.reason { color: #7a8794; font-size: 11px; }
.kv { font-size: 13px; margin: 4px 0; display: flex; align-items: baseline; gap: 6px; flex-wrap: wrap; }
.codes { font-size: 11px; color: #9aa7b4; }
.empty { color: #9aa7b4; font-size: 13px; padding: 12px 0; }
.warn-box { margin-top: 8px; background: #fdf5f6; border: 1px solid #f2c4c7; border-radius: 6px;
  padding: 6px 10px; font-size: 12px; color: #922b21; }
.warn-box.small { margin-top: 4px; padding: 4px 8px; font-size: 11px; }
.warn-text { color: #b9770e; }
.up { color: #c0392b; } .down { color: #1e8449; }
.gate-row { padding: 6px 0; border-bottom: 1px dashed #eef1f4; font-size: 13px;
  display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.gate-row .warn-box { flex-basis: 100%; margin-top: 2px; }
</style>
