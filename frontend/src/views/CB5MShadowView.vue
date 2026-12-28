<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { ApiError } from "@/api/http";
import {
  fetchCB5MEvidence, fetchCB5MGate, fetchCB5MProviderStatus, scanCB5MSymbol,
  type CB5MEvidenceResponse, type CB5MGateResponse, type CB5MPool,
  type CB5MPoolGate, type CB5MProviderStatusResponse, type CB5MScanResponse, type CB5MShadowEvent,
} from "@/api/cb5mShadow";

type PoolTab = { key: CB5MPool; label: string; description: string };
const pools: PoolTab[] = [
  { key: "LINKAGE_CORE", label: "正股联动核心池", description: "要求正股映射、联动与风险证据完整" },
  { key: "SPECULATIVE_GAMBLE", label: "高弹性博弈池", description: "独立统计，不与核心池合并；仅研究日内 T+0" },
];
const activePool = ref<CB5MPool>("LINKAGE_CORE");
const symbol = ref(String(new URLSearchParams(window.location.search).get("code") || "").replace(/\D/g, "").slice(0, 6));
const strategyId = ref("cb5m_accumulation_breakout_v1");
const strategyVersion = ref(1);
const gate = ref<CB5MGateResponse | null>(null);
const providerStatus = ref<CB5MProviderStatusResponse | null>(null);
const evidence = ref<CB5MEvidenceResponse | null>(null);
const scanResult = ref<CB5MScanResponse | null>(null);
const loading = ref(false);
const scanning = ref(false);
const gateError = ref("");
const evidenceError = ref("");
const providerError = ref("");
const scanError = ref("");
watch(activePool, () => { scanResult.value = null; scanError.value = ""; });
const lastUpdated = ref("");
const activeGate = computed<CB5MPoolGate>(() => gate.value?.pools?.[activePool.value] || {});
const poolEvents = computed<CB5MShadowEvent[]>(() =>
  (evidence.value?.events || []).filter(row => row.pool_tier === activePool.value),
);
const gateChecks = computed(() => Object.entries(activeGate.value.gate_checks || {}));
const scanQuality = computed(() => scanResult.value?.freshness_status || "UNKNOWN");
const scanRiskGateResult = computed(() => String(scanResult.value?.risk_gate_result || "UNKNOWN"));
const activePoolLabel = computed(() => pools.find((pool: PoolTab) => pool.key === activePool.value)?.label || activePool.value);
const scanCompleteness = computed(() => scanResult.value?.data_completeness || "UNKNOWN");
const exchangeTimeState = computed(() =>
  scanResult.value?.market_data?.time_semantics || "UNKNOWN",
);
const scanReadinessItems = computed(() => Object.entries(
  scanResult.value?.scan_readiness?.components || {},
));
function readinessLabel(key: string): string {
  const labels: Record<string, string> = {
    provider: "可信 Provider",
    bars: "已完成 5 分钟 Bar",
    calendar: "交易日历",
    instrument_mapping: "债券—正股映射",
    risk_snapshot: "独立风险快照",
  };
  return labels[key] || key;
}
const probeTimeSemantics = computed(() =>
  scanResult.value?.market_data?.time_semantics || "UNKNOWN",
);
function eventTypeLabel(value?: string): string {
  if (value === "PROVIDER_CANDIDATE") return "供应商候选 Bar（未认证）";
  if (value === "SIGNAL") return "策略信号";
  if (value === "EVALUATION") return "影子评估";
  if (value === "SYNTHETIC_EXECUTION") return "模拟执行";
  if (value === "STRATEGY_ROLLBACK") return "策略回滚";
  return value || "未知事件";
}

function statusType(status?: string): "success" | "warning" | "danger" | "info" {
  if (status === "PASS" || status === "VERIFIED" || status === "FRESH" || status === "FULL") return "success";
  if (status === "BLOCKED" || status === "FAILED" || status === "STALE_ALERT" || status === "NOT_WIRED") return "danger";
  if (status === "PARTIAL" || status === "PENDING" || status === "PENDING_OR_BLOCKED") return "warning";
  return "info";
}
function statusLabel(status?: string): string {
  const labels: Record<string, string> = {
    PASS: "通过", VERIFIED: "Provider 契约已登记", NOT_WIRED: "盘中扫描未接线", BLOCKED: "阻断", UNKNOWN: "未知", PARTIAL: "部分数据",
    PENDING: "待完成", PENDING_OR_BLOCKED: "未通过 / 待补证据",
    FRESH: "新鲜", STALE_ALERT: "行情过期", REPLAY_STUCK: "回放停滞",
    FULL: "完整", LEGACY_INGEST_ONLY: "旧数据仅供离线参考", LEGACY_BAR_TIME_ONLY: "旧 Bar 时间标签（非交易所事件时间）",
    EXCHANGE_EVENT: "交易所事件时间（已审核）",
    VENDOR_BAR_END_CANDIDATE: "供应商 Bar 结束时间候选（未认证）",
    UNVERIFIED: "未认证",
  };
  return labels[status || ""] || status || "未知";
}
function numberText(value: unknown, digits = 2): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  return value.toFixed(digits);
}
function timeText(value?: string | null): string {
  if (!value) return "未知";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
}
function valueText(value: unknown): string {
  if (value == null || value === "") return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}
function eventReason(event: CB5MShadowEvent): string {
  const payload = event.payload || {};
  const reasons = payload.blocked_reasons ?? payload.reason_code ?? payload.reason ?? payload.status;
  return Array.isArray(reasons) ? reasons.map(String).join("、") : valueText(reasons);
}
async function refreshOverview() {
  loading.value = true;
  gateError.value = "";
  evidenceError.value = "";
  try {
    const results = await Promise.allSettled([fetchCB5MGate(), fetchCB5MEvidence(200), fetchCB5MProviderStatus()]);
    if (results[0].status === "fulfilled") gate.value = results[0].value;
    else gateError.value = results[0].reason instanceof Error ? results[0].reason.message : "Gate 读取失败";
    if (results[1].status === "fulfilled") evidence.value = results[1].value;
    else evidenceError.value = results[1].reason instanceof Error ? results[1].reason.message : "证据读取失败";
    if (results[2].status === "fulfilled") providerStatus.value = results[2].value;
    else providerError.value = results[2].reason instanceof Error ? results[2].reason.message : "Provider 状态读取失败";
    lastUpdated.value = new Date().toLocaleString("zh-CN", { hour12: false });
  } finally {
    loading.value = false;
  }
}
async function runScan() {
  if (!/^\d{6}$/.test(symbol.value)) {
    scanError.value = "请输入六位可转债代码。";
    return;
  }
  if (!strategyId.value.trim() || !Number.isInteger(strategyVersion.value) || strategyVersion.value < 1) {
    scanError.value = "请填写已导入数据库的策略 ID 和有效版本号。";
    return;
  }
  scanning.value = true;
  scanError.value = "";
  scanResult.value = null;
  try {
    scanResult.value = await scanCB5MSymbol({
      symbol: symbol.value, strategyId: strategyId.value.trim(),
      strategyVersion: strategyVersion.value, pool: activePool.value,
    });
    await refreshOverview();
  } catch (error) {
    if (error instanceof ApiError && error.status === 410) {
      scanError.value = "旧 observation 提交接口已停用（HTTP 410）。请使用服务端 Shadow scan；页面不会自动重试旧接口。";
    } else {
      scanError.value = error instanceof Error ? error.message : "服务端扫描失败";
    }
  } finally {
    scanning.value = false;
  }
}
onMounted(() => { void refreshOverview(); });
</script>

<template>
  <div class="cb5m-view">
    <div class="page-heading">
      <div>
        <div class="eyebrow">STRATEGY RESEARCH / SHADOW MODE</div>
        <h1>CB5M 两段式策略 · 影子观测</h1>
        <p>蓄势池 WATCH_ACCUMULATION → 起爆候选 BREAKOUT_CANDIDATE / TRIGGERED。仅研究与证据观测，不构成交易授权。</p>
      </div>
      <div class="heading-actions">
        <el-tag type="info">旧 observation 接口已停用 · HTTP 410</el-tag>
        <el-tag type="warning" effect="dark">SHADOW ONLY</el-tag>
        <el-tag type="danger" effect="dark">真实下单关闭</el-tag>
        <el-button :loading="loading" @click="refreshOverview">刷新证据</el-button>
      </div>
    </div>

    <el-alert type="info" :closable="false" show-icon class="safety-banner">
      EastMoney Bar 结束时间目前仅为 VENDOR_BAR_END_CANDIDATE / UNVERIFIED，不是已审核 EXCHANGE_EVENT；本页面不会将候选时间升级为交易所事件时间，也不会开放快捷交易。
    </el-alert>

    <section class="data-strip">
      <div class="strip-item"><span>事件时间认证</span><el-tag type="info">{{ statusLabel(exchangeTimeState) }}</el-tag></div>
      <div class="strip-item"><span>旧行情时间语义</span><el-tag type="warning">{{ statusLabel(probeTimeSemantics) }}</el-tag></div>
      <div class="strip-item"><span>最近扫描新鲜度</span><el-tag :type="statusType(scanQuality)">{{ statusLabel(scanQuality) }}</el-tag></div>
      <div class="strip-item"><span>数据完整性</span><el-tag :type="statusType(scanCompleteness)">{{ statusLabel(scanCompleteness) }}</el-tag></div>
      <div class="strip-item"><span>交易授权</span><el-tag type="danger">未授权 / 关闭</el-tag></div>
      <div class="strip-item"><span>Provider 契约</span><el-tag :type="statusType(providerStatus?.provider?.status)">{{ statusLabel(providerStatus?.provider?.status || "UNKNOWN") }}</el-tag><small>{{ providerStatus?.provider?.reason_code || "尚无认证 Provider" }}</small></div>
      <div class="strip-item"><span>盘中扫描接线</span><el-tag type="danger">{{ providerStatus?.provider?.live_scan_status || "UNKNOWN" }}</el-tag></div>
      <div class="strip-item"><span>回放 Worker</span><el-tag :type="providerStatus?.replay_worker?.status === 'RUNNING' ? 'success' : 'warning'">{{ providerStatus?.replay_worker?.status || "UNKNOWN" }}</el-tag></div>
    </section>

    <el-tabs v-model="activePool" class="pool-tabs">
      <el-tab-pane v-for="pool in pools" :key="pool.key" :name="pool.key" :label="pool.label">
        <div class="pool-description">{{ pool.description }}</div>
      </el-tab-pane>
    </el-tabs>

    <section class="scan-panel">
      <div class="section-title"><div><h2>服务端数据探测</h2><p>读取 EastMoney 配对 5m Bar 候选并记录只读 Shadow 证据；候选时间不等于已审核交易所事件时间。</p></div></div>
      <div class="scan-form">
        <label>可转债代码<el-input v-model="symbol" maxlength="6" placeholder="例如 123xxx" /></label>
        <label>策略 ID<el-input v-model="strategyId" placeholder="已导入的 CB5M 策略 ID" /></label>
        <label>策略版本<el-input-number v-model="strategyVersion" :min="1" :max="9999" /></label>
        <el-button type="primary" :loading="scanning" @click="runScan">执行候选 Bar 探测（追加证据）</el-button>
      </div>
      <el-alert v-if="scanError" type="error" :closable="false" show-icon>{{ scanError }}</el-alert>
      <div v-if="scanResult" class="scan-result">
        <div class="result-line"><span>Signal ID</span><code>{{ scanResult.signal_id || "—" }}</code></div>
        <div class="result-line"><span>来源批次</span><code>{{ scanResult.source_batch_id || "无可信批次" }}</code></div>
        <div class="result-line"><span>Bar 时间语义</span><el-tag type="warning">{{ statusLabel(scanResult.market_data?.time_semantics || "UNKNOWN") }}</el-tag></div>
        <div class="result-line"><span>Provider 契约</span><el-tag type="warning">{{ statusLabel(scanResult.market_data?.provider_contract_status || "UNKNOWN") }}</el-tag></div>
        <div class="result-line"><span>候选 Bar 配对</span><code>{{ scanResult.market_data?.bond_bar_count ?? 0 }} / {{ scanResult.market_data?.stock_bar_count ?? 0 }}</code></div>
        <div class="result-line"><span>风险门禁</span><el-tag :type="statusType(scanRiskGateResult)">{{ statusLabel(scanRiskGateResult) }}</el-tag></div>
        <div class="result-line"><span>状态机持久化</span><strong>{{ scanResult.transition_persisted ? "已持久化" : "未推进（安全降级）" }}</strong></div>
        <div class="result-line"><span>影子订单提交</span><strong>关闭（{{ scanResult.order_submission === false ? "服务端确认" : "未取得授权" }}）</strong></div>
        <div v-if="scanReadinessItems.length" class="readiness-grid">
          <div v-for="[key, component] in scanReadinessItems" :key="key" class="readiness-item">
            <span>{{ readinessLabel(key) }}</span>
            <el-tag :type="statusType(component?.status)">{{ statusLabel(component?.status || "UNKNOWN") }}</el-tag>
            <small>{{ component?.reason_code || "无状态证据" }}</small>
          </div>
          <el-alert
            v-if="scanResult.scan_readiness?.status === 'CONTEXT_READY_FEATURE_EVALUATION_NOT_WIRED'"
            type="warning" :closable="false" class="next-gate"
          >数据上下文已满足准入检查，但特征评估尚未接线；不产生触发信号。</el-alert>
        </div>
        <div v-if="(scanResult.blocked_reasons || []).length" class="reason-list">
          <span>阻断原因</span><el-tag v-for="reason in scanResult.blocked_reasons" :key="reason" type="danger">{{ reason }}</el-tag>
        </div>
        <el-alert v-if="scanResult.next_gate" type="info" :closable="false" class="next-gate">{{ scanResult.next_gate }}</el-alert>
      </div>
    </section>

    <section class="gate-panel">
      <div class="section-title">
        <div><h2>{{ activePoolLabel }} · 独立 Gate</h2><p>仅展示该池服务端报告，不与另一池合并计算。</p></div>
        <el-tag :type="statusType(activeGate.status)">{{ statusLabel(activeGate.status || "UNKNOWN") }}</el-tag>
      </div>
      <el-alert v-if="gateError" type="error" :closable="false">{{ gateError }}</el-alert>
      <div class="metric-grid">
        <div class="metric"><span>信号数</span><strong>{{ activeGate.signal_count ?? "—" }}</strong></div>
        <div class="metric"><span>触发数</span><strong>{{ activeGate.triggered_signal_count ?? "—" }}</strong></div>
        <div class="metric"><span>有效触发数</span><strong>{{ activeGate.valid_triggered_signal_count ?? "—" }}</strong></div>
        <div class="metric"><span>交易日样本</span><strong>{{ activeGate.distinct_exchange_trading_days ?? "—" }}</strong></div>
        <div class="metric"><span>审计追溯率</span><strong>{{ numberText(activeGate.audit_traceability_pct) }}<small>%</small></strong></div>
        <div class="metric"><span>硬过滤覆盖率</span><strong>{{ numberText(activeGate.hard_filter_coverage_pct) }}<small>%</small></strong></div>
        <div class="metric"><span>假突破率</span><strong>{{ numberText(activeGate.false_breakout_rate_pct) }}<small>%</small></strong></div>
        <div class="metric"><span>费用后样本数</span><strong>{{ activeGate.round_trip_sample_count ?? 0 }}</strong></div>
      </div>
      <div class="analytics-grid">
        <div class="analytics-card"><h3>假突破分类</h3>
          <div class="kv"><span>STRUCT 结构失效</span><b>{{ activeGate.false_breakout_counts?.STRUCT ?? 0 }}</b></div>
          <div class="kv"><span>FADE 冲高回落</span><b>{{ activeGate.false_breakout_counts?.FADE ?? 0 }}</b></div>
          <div class="kv"><span>NO_FOLLOW 未跟随</span><b>{{ activeGate.false_breakout_counts?.NO_FOLLOW ?? 0 }}</b></div>
          <div class="kv"><span>未分类评估</span><b>{{ activeGate.false_breakout_unclassified_count ?? "未知" }}</b></div>
        </div>
        <div class="analytics-card"><h3>MFE / MAE · 30分钟</h3>
          <div class="kv"><span>MFE P25 / P50</span><b>{{ numberText(activeGate.mfe_30m_p25_pct) }}% / {{ numberText(activeGate.mfe_30m_p50_pct) }}%</b></div>
          <div class="kv"><span>MAE P50 / P90</span><b>{{ numberText(activeGate.mae_30m_p50_pct) }}% / {{ numberText(activeGate.mae_30m_p90_pct) }}%</b></div>
        </div>
        <div class="analytics-card"><h3>费用后经济性</h3>
          <div class="kv"><span>滑点后胜率</span><b>{{ numberText(activeGate.slippage_adjusted_win_rate_pct) }}%</b></div>
          <div class="kv"><span>费用后期望值</span><b>{{ numberText(activeGate.expectancy_after_costs_pct) }}%</b></div>
          <div class="kv"><span>点差/滑点后、费用前期望</span><b>{{ numberText(activeGate.expectancy_before_fees_after_spread_slippage_pct) }}%</b></div>
          <div class="kv"><span>往返点差 / 滑点</span><b>{{ numberText(activeGate.average_round_trip_spread_bps) }} / {{ numberText(activeGate.average_round_trip_slippage_bps) }} bps</b></div>
          <div class="kv"><span>往返费用 / 胜负笔数</span><b>{{ numberText(activeGate.average_round_trip_fee_bps) }} bps · {{ activeGate.round_trip_win_count ?? 0 }} / {{ activeGate.round_trip_loss_count ?? 0 }}</b></div>
          <el-tag type="warning">{{ activeGate.slippage_adjusted_economics_status || "NOT_EVALUABLE" }}</el-tag>
          <p class="muted">{{ activeGate.economics_missing_reason || "缺少费用后配对成交证据或版本化收益门槛" }}</p>
        </div>
      </div>
      <div class="gate-checks">
        <h3>门禁检查</h3>
        <div v-for="[key, passed] in gateChecks" :key="key" class="kv">
          <span>{{ key }}</span><el-tag :type="passed ? 'success' : 'danger'">{{ passed ? "满足" : "未满足" }}</el-tag>
        </div>
        <div v-if="!gateChecks.length" class="muted">尚无服务端 Gate 证据。</div>
      </div>
      <el-alert v-if="activeGate.missing_evidence?.length" type="warning" :closable="false" title="缺失或未满足的证据">
        {{ activeGate.missing_evidence.join("、") }}
      </el-alert>
      <el-alert v-if="gate?.truncated_possible" type="warning" :closable="false">
        Gate 只扫描最近 {{ gate.event_scan_limit }} 条事件，当前结果可能被截断；不可据此认定历史样本完整。
      </el-alert>
      <p v-if="evidenceError" class="error-text">{{ evidenceError }}</p>
      <p v-if="providerError" class="error-text">{{ providerError }}</p>
    </section>

    <section class="evidence-panel">
      <div class="section-title"><div><h2>追加式影子证据</h2><p>当前池 {{ poolEvents.length }} 条 / 查询总数 {{ evidence?.count ?? "—" }}；原始事件只读。</p></div></div>
      <el-table :data="poolEvents.slice(0, 50)" size="small" stripe empty-text="当前池暂无影子事件">
        <el-table-column label="事件" width="190"><template #default="{ row }">
          <el-tag :type="row.event_type === 'PROVIDER_CANDIDATE' ? 'warning' : 'info'">{{ eventTypeLabel(row.event_type) }}</el-tag>
        </template></el-table-column>
        <el-table-column prop="signal_id" label="Signal ID" min-width="220" show-overflow-tooltip />
        <el-table-column prop="source_batch_id" label="批次" min-width="150" show-overflow-tooltip />
        <el-table-column label="Bar 时间（候选 / 事件）" min-width="190"><template #default="{ row }">{{ timeText(row.exchange_ts) }}</template></el-table-column>
        <el-table-column label="判定 / 原因" min-width="220"><template #default="{ row }">{{ eventReason(row) }}</template></el-table-column>
      </el-table>
      <p class="muted">只显示最近一次查询返回的前 50 条，不修改或回填任何事件。</p>
    </section>

    <section class="reserved-grid">
      <div class="reserved-card">
        <div class="section-title"><div><h2>T+0 卖出风险卡</h2><p>预留服务端只读风险数据槽位</p></div><el-tag type="danger">阻断 / 只读</el-tag></div>
        <div class="kv"><span>大盘 / 指数状态</span><b>等待可信数据</b></div>
        <div class="kv"><span>15m 与分钟 MACD</span><b>等待指标证据</b></div>
        <div class="kv"><span>正股联动 / 持仓可卖</span><b>等待账户与映射证据</b></div>
        <div class="kv"><span>盘口深度 / 预估滑点</span><b>等待可信报价</b></div>
        <el-button disabled>快捷卖出暂不可用</el-button>
      </div>
      <div class="reserved-card">
        <div class="section-title"><div><h2>15m 买入趋势准入卡</h2><p>预留服务端只读准入数据槽位</p></div><el-tag type="danger">阻断 / 只读</el-tag></div>
        <div class="kv"><span>日线背景 / 15m MACD</span><b>等待指标证据</b></div>
        <div class="kv"><span>KDJ / 同时段成交量</span><b>等待指标证据</b></div>
        <div class="kv"><span>正股趋势 / 强赎风险</span><b>等待风险快照</b></div>
        <div class="kv"><span>流动性 / 数据新鲜度</span><b>等待可信 Provider</b></div>
        <el-button disabled>买入准入暂不可用</el-button>
      </div>
    </section>
    <div class="footer-note">服务端为唯一业务口径来源 · 本页不计算信号、不计算收益、不发起订单 · 最后刷新：{{ lastUpdated || "尚未刷新" }}</div>
  </div>
</template>

<style scoped>
.cb5m-view { display:flex; flex-direction:column; gap:14px; max-width:1600px; margin:0 auto; color:var(--el-text-color-primary); }
.page-heading,.section-title { display:flex; align-items:flex-start; justify-content:space-between; gap:16px; }
.page-heading h1 { margin:3px 0 5px; font-size:22px; }
.page-heading p,.section-title p { margin:0; color:var(--el-text-color-secondary); font-size:12px; }
.eyebrow { color:var(--el-color-primary); font-size:10px; letter-spacing:.12em; font-weight:700; }
.heading-actions { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
.safety-banner { margin-top:-4px; }
.data-strip { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; }
.strip-item,.metric,.analytics-card,.reserved-card,.scan-panel,.gate-panel,.evidence-panel,.gate-checks { background:var(--el-bg-color); border:1px solid var(--el-border-color-lighter); border-radius:8px; padding:12px; min-width:0; }
.strip-item { display:flex; flex-direction:column; gap:8px; font-size:12px; color:var(--el-text-color-secondary); }
.pool-tabs { margin-bottom:-10px; }
.pool-description { color:var(--el-text-color-secondary); font-size:12px; padding:0 0 8px; }
.section-title h2 { margin:0 0 4px; font-size:15px; }
.scan-form { display:grid; grid-template-columns:minmax(120px,1fr) minmax(220px,2fr) 130px auto; gap:10px; align-items:end; margin:12px 0; }
.scan-form label { display:flex; flex-direction:column; gap:5px; color:var(--el-text-color-secondary); font-size:11px; }
.scan-result { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px 18px; padding-top:10px; border-top:1px solid var(--el-border-color-lighter); }
.readiness-grid { grid-column:1/-1; display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:8px; margin-top:8px; }
.readiness-item { display:flex; flex-direction:column; align-items:flex-start; gap:5px; padding:9px; border:1px solid var(--el-border-color-lighter); border-radius:6px; min-width:0; }
.readiness-item small { color:var(--el-text-color-secondary); overflow-wrap:anywhere; }
.result-line { display:flex; align-items:center; gap:8px; min-width:0; font-size:12px; }
.result-line>span { color:var(--el-text-color-secondary); flex-shrink:0; }
.result-line code { overflow-wrap:anywhere; }
.reason-list { display:flex; flex-wrap:wrap; gap:6px; grid-column:1/-1; align-items:center; }
.next-gate { grid-column:1/-1; }
.metric-grid { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; margin:12px 0; }
.metric { display:flex; flex-direction:column; gap:7px; }
.metric>span { font-size:11px; color:var(--el-text-color-secondary); }
.metric strong { font-size:20px; font-variant-numeric:tabular-nums; }
.metric small { font-size:11px; margin-left:3px; color:var(--el-text-color-secondary); }
.analytics-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; margin-bottom:10px; }
.analytics-card h3,.gate-checks h3 { margin:0 0 10px; font-size:13px; }
.kv { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:6px 0; font-size:12px; border-bottom:1px solid var(--el-border-color-lighter); }
.kv:last-child { border-bottom:0; }
.kv span,.muted { color:var(--el-text-color-secondary); }
.kv b { text-align:right; font-variant-numeric:tabular-nums; }
.analytics-card .muted { font-size:11px; overflow-wrap:anywhere; }
.gate-checks { margin-bottom:10px; }
.error-text { color:var(--el-color-danger); }
.reserved-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }
.reserved-card { display:flex; flex-direction:column; gap:8px; }
.reserved-card .el-button { align-self:flex-start; margin-top:6px; }
.footer-note { text-align:right; color:var(--el-text-color-secondary); font-size:11px; padding:2px 0 8px; }
@media(max-width:1000px) { .data-strip { grid-template-columns:repeat(2,minmax(0,1fr)); } .metric-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } .analytics-grid { grid-template-columns:1fr; } }
@media(max-width:700px) { .page-heading,.section-title { flex-direction:column; } .scan-form,.scan-result,.reserved-grid { grid-template-columns:1fr; } .heading-actions { justify-content:flex-start; } }
</style>
