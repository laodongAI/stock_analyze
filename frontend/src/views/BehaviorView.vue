<script setup lang="ts">
/** 个券行为研究：全市场画像扫描、候选规律发现和证据查看。 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useRouter } from "vue-router";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";

interface ScanState {
  running: boolean; phase: string; total: number; processed: number;
  candidate_count: number; error_count: number; insufficient_count: number; offset: number;
  started_at: string | null; finished_at: string | null; error: string | null;
  last_batch: Array<{ code: string; name: string; bars: number; trading_days: number; candidate_count: number }>;
}
interface ResearchStatus {
  timeframe: string; total_universe_bonds: number; total_with_5m_data: number; profiled_bonds: number;
  research_candidates: number; coverage_ratio: number;
  auto_validation: boolean; auto_strategy_change: boolean; scan: ScanState;
  data_source: string;
}
interface Candidate {
  code: string; pattern_key: string; sample_count: number;
  win_rate: number | null; mean_return_3: number | null; mean_return_6: number | null;
  mean_max_drawdown: number | null; source_as_of: string; status: string;
  quality?: { mean_max_favorable_6?: number | null; mean_max_adverse_6?: number | null;
    average_win_6?: number | null; average_loss_6?: number | null;
    profit_factor_6?: number | null; payoff_ratio_6?: number | null; expectancy_6?: number | null };
  cross_bond_discovery?: { bond_count: number; positive_bond_ratio: number | null;
    mean_bond_return_6: number | null; median_bond_return_6: number | null };
}
interface ValidationResult {
  status: string; reason: string; event_count?: number;
  train_count?: number; test_count?: number; cost_bps?: number;
}
interface BondProfile {
  bars: number; trading_days: number; source: string; source_as_of: string;
  volatility_5m_mean_pct: number | null; volatility_5m_median_pct: number | null;
  return_3bar_std: number | null; volume_ratio_median: number | null;
  ma20_hold_ratio: number | null; macd_bull_ratio: number | null;
  kdj_oversold_ratio: number | null; daily_mean_range_pct: number | null;
  opening_gap_fade_rate: number | null;
}
interface BondBehavior {
  code: string; profile: BondProfile | null; profile_as_of: string | null;
  candidates: Candidate[]; note: string;
}

/** 盘中形态统计行（需求1+2：高开低走/低开高走/早盘尾盘拉升跳水，近N日次数）。 */
interface PatternRow {
  code: string; name: string; days_analyzed: number; total_events: number;
  counts: Record<string, number>;
}
interface PatternScan {
  as_of: string | null; days: number; bond_count: number; rows: PatternRow[];
  labels: Record<string, string>;
  thresholds: { gap_pct: number; move_pct: number }; msg?: string;
}
interface PatternDaily {
  date: string; bars: number; open: number; close: number;
  prev_close: number | null; gap_pct: number | null; day_return: number | null;
  flags: string[];
}

const router = useRouter();
const status = ref<ResearchStatus | null>(null);
const candidates = ref<Candidate[]>([]);
const loading = ref(false);
const starting = ref(false);
const roundTripCostBps = ref(30);
const detailVisible = ref(false);
const detailLoading = ref(false);
const selectedBond = ref<BondBehavior | null>(null);
// 盘中形态：统计列表 + 单券逐日明细弹窗
const patterns = ref<PatternScan | null>(null);
const patternDays = ref(5);
const patternsLoading = ref(false);
const patternDetailVisible = ref(false);
const patternDetailLoading = ref(false);
const patternDetail = ref<{ code: string; name: string; daily: PatternDaily[]; msg?: string } | null>(null);
let pollTimer: number | null = null;
const scan = computed(() => status.value?.scan);
const progress = computed(() => {
  if (!scan.value?.total) return 0;
  return Math.min(100, Math.round(scan.value.processed / scan.value.total * 100));
});
const scanLabel = computed(() => {
  if (scan.value?.running) return "正在扫描";
  if (scan.value?.phase === "completed") return "扫描完成";
  if (scan.value?.phase === "failed") return "扫描失败";
  return "尚未启动";
});
function pct(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? "—" : (value * 100).toFixed(2) + "%";
}
function count(value: number | undefined): string {
  return (value ?? 0).toLocaleString("zh-CN");
}
function patternName(key: string): string {
  const names: Record<string, string> = {
    opening_gap_fade: "早盘高开回落",
    second_bottom_volume_contraction: "二次探底量能收缩",
    ma20_hold_rebound: "MA20承接反弹",
    bond_weak_vs_equity: "正股联动弱势",
  };
  if (names[key]) return names[key];
  if (key.startsWith("auto:")) {
    const labels: Record<string, string> = {
      ret3_down: "三bar下跌", ret3_up: "三bar上涨",
      volume_surge: "成交量放大", volume_dry: "成交量萎缩",
      ma20_support: "MA20承接", ma20_above: "站上MA20",
      ma20_rising: "MA20上行", ma20_falling: "MA20下行",
      macd_bull: "MACD多头", macd_turn_up: "MACD金叉",
      macd_bear: "MACD空头", kdj_oversold: "KDJ超卖",
      kdj_turn_up: "KDJ拐头", range_expand: "振幅扩张",
    };
    return "自动发现：" + key.slice(5).split("+").map((part) => labels[part] || part).join(" × ");
  }
  return key;
}
async function loadAll() {
  loading.value = true;
  try {
    const [s, c] = await Promise.all([
      apiGet<ResearchStatus>("/api/behavior/research/status"),
      apiGet<{ items: Candidate[] }>("/api/behavior/research/candidates?limit=200"),
    ]);
    status.value = s;
    candidates.value = c.items || [];
  } catch (error) {
    ElMessage.error((error as Error).message || "读取规律研究状态失败");
  } finally {
    loading.value = false;
  }
  void loadPatterns();
}
/** 拉取盘中形态统计（后端 60 秒缓存；refresh=1 强制重算）。 */
async function loadPatterns(refresh = false) {
  patternsLoading.value = true;
  try {
    patterns.value = await apiGet<PatternScan>(
      `/api/behavior/intraday-patterns?days=${patternDays.value}${refresh ? "&refresh=1" : ""}`);
  } catch (error) {
    ElMessage.error((error as Error).message || "盘中形态统计失败");
  } finally {
    patternsLoading.value = false;
  }
}
/** 下钻：单券逐日形态明细。 */
async function openPatternDetail(row: PatternRow) {
  patternDetailVisible.value = true;
  patternDetailLoading.value = true;
  patternDetail.value = null;
  try {
    patternDetail.value = await apiGet(
      `/api/behavior/intraday-patterns/${row.code}?days=${patternDays.value}`);
  } catch (error) {
    ElMessage.error((error as Error).message || "读取单券明细失败");
    patternDetailVisible.value = false;
  } finally {
    patternDetailLoading.value = false;
  }
}
async function startScan() {
  starting.value = true;
  try {
    const result = await apiPost<{ started: boolean; reason?: string }>("/api/behavior/research/start", { batch_size: 100 });
    ElMessage.success(result.started ? "已启动全市场后台扫描" : "扫描任务已经在运行");
    await loadAll();
  } catch (error) {
    ElMessage.error((error as Error).message || "启动扫描失败");
  } finally {
    starting.value = false;
  }
}
async function openBond(code: string) {
  detailLoading.value = true;
  try {
    selectedBond.value = await apiGet<BondBehavior>("/api/behavior/research/bond/" + code);
    detailVisible.value = true;
  } catch (error) {
    ElMessage.error((error as Error).message || "读取单券画像失败");
  } finally {
    detailLoading.value = false;
  }
}
function openBondChart() {
  if (selectedBond.value) router.push({ path: "/detail", query: { code: selectedBond.value.code } });
}
async function validateCandidate(row: Candidate) {
  try {
    const result = await apiPost<ValidationResult>("/api/behavior/research/validate", {
      code: row.code, pattern_key: row.pattern_key, round_trip_cost_bps: roundTripCostBps.value,
    });
    if (result.status === "oos_passed_pending_cross_bond") {
      ElMessage.success("单券样本外初步通过，但仍需跨券复现：" + result.reason);
    } else {
      ElMessage.info("暂未通过验证：" + result.reason);
    }
    await loadAll();
  } catch (error) {
    ElMessage.error((error as Error).message || "规律验证失败");
  }
}
function statusName(value: string): string {
  if (value === "oos_passed_pending_cross_bond") return "单券初步通过";
  if (value === "insufficient_evidence") return "样本不足";
  if (value === "research") return "待验证";
  if (value === "stale") return "已过期";
  return value;
}
function statusType(value: string): "success" | "info" | "warning" {
  if (value === "oos_passed_pending_cross_bond") return "success";
  if (value === "insufficient_evidence") return "warning";
  return "info";
}
onMounted(() => {
  void loadAll();
  pollTimer = window.setInterval(() => {
    if (scan.value?.running) void loadAll();
  }, 5000);
});
onUnmounted(() => {
  if (pollTimer !== null) window.clearInterval(pollTimer);
});
</script>

<template>
  <div class="behavior-page" v-loading="loading">
    <div class="page-heading">
      <div>
        <h2>智能波动规律研究</h2>
        <p>观察每只可转债的历史行为，自动挖掘候选规律；只有通过严格验证的规律才能进入正式策略体系。</p>
      </div>
      <el-button type="primary" :loading="starting" :disabled="!!scan?.running" @click="startScan">
        {{ scan?.running ? "全市场扫描中" : "启动全市场扫描" }}
      </el-button>
    </div>
    <el-alert type="info" :closable="false" show-icon>
      当前扫描覆盖全市场转债清单：优先使用本地5分钟K线，没有时尝试用全市场10秒行情快照重建5分钟K线。历史数据仍不足的转债会单独统计。
      自动发现结果全部处于研究状态，不会自动改参或生成交易指令。
    </el-alert>
    <el-row :gutter="12" class="metric-row">
      <el-col :xs="12" :sm="6"><el-card shadow="never"><div class="metric-label">全市场转债</div><div class="metric-value">{{ count(status?.total_universe_bonds) }}</div></el-card></el-col>
      <el-col :xs="12" :sm="6"><el-card shadow="never"><div class="metric-label">已有分钟数据</div><div class="metric-value">{{ count(status?.total_with_5m_data) }}</div></el-card></el-col>
      <el-col :xs="12" :sm="6"><el-card shadow="never"><div class="metric-label">已建立画像</div><div class="metric-value">{{ count(status?.profiled_bonds) }}</div></el-card></el-col>
      <el-col :xs="12" :sm="6"><el-card shadow="never"><div class="metric-label">候选规律记录</div><div class="metric-value">{{ count(status?.research_candidates) }}</div></el-card></el-col>
    </el-row>
    <el-card shadow="never" class="scan-card">
      <template #header>
        <div class="card-header"><span>全市场扫描进度</span>
          <el-tag :type="scan?.phase === 'completed' ? 'success' : scan?.running ? 'warning' : scan?.phase === 'failed' ? 'danger' : 'info'">{{ scanLabel }}</el-tag>
        </div>
      </template>
      <el-progress :percentage="progress" :status="scan?.phase === 'failed' ? 'exception' : scan?.phase === 'completed' ? 'success' : undefined" />
      <div class="scan-meta">
        <span>已处理 {{ count(scan?.processed) }} / {{ count(scan?.total) }}</span>
        <span>发现候选 {{ count(scan?.candidate_count) }}</span>
        <span>数据不足 {{ count(scan?.insufficient_count) }}</span>
        <span>处理异常 {{ count(scan?.error_count) }}</span>
        <span v-if="scan?.started_at">开始：{{ scan.started_at }}</span>
      </div>
      <el-alert v-if="scan?.error" type="error" :closable="false" :title="scan.error" />
      <div v-if="scan?.last_batch?.length" class="last-batch">
        最近扫描：
        <el-tag v-for="item in scan.last_batch.slice(-8)" :key="item.code" size="small" effect="plain">
          {{ item.code }} {{ item.name }} · {{ item.candidate_count }}条
        </el-tag>
      </div>
    </el-card>
    <!-- 需求1+2：盘中形态统计（高开低走/低开高走/早盘尾盘拉升跳水，近N日次数） -->
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>盘中形态统计（近{{ patternDays }}个交易日）</span>
          <div style="display:flex;gap:8px;align-items:center">
            <el-radio-group v-model="patternDays" size="small" @change="loadPatterns()">
              <el-radio-button :value="3">3日</el-radio-button>
              <el-radio-button :value="5">5日</el-radio-button>
            </el-radio-group>
            <el-button size="small" :loading="patternsLoading" @click="loadPatterns(true)">重算</el-button>
          </div>
        </div>
      </template>
      <div class="scan-meta">
        <span>跳空门槛 ≥{{ ((patterns?.thresholds?.gap_pct ?? 0) * 100).toFixed(1) }}% ·
              急变门槛 ≥{{ ((patterns?.thresholds?.move_pct ?? 0) * 100).toFixed(1) }}%</span>
        <span>覆盖 {{ patterns?.bond_count ?? 0 }} 只</span>
        <span v-if="patterns?.as_of">统计截至 {{ patterns.as_of }}（60秒缓存）</span>
      </div>
      <el-alert v-if="patterns?.msg" type="warning" :closable="false" :title="patterns.msg" />
      <el-table :data="patterns?.rows || []" v-loading="patternsLoading" stripe size="small"
                max-height="420" empty-text="暂无1分钟数据（交易时段自动沉淀）"
                @row-click="openPatternDetail">
        <el-table-column prop="code" label="代码" width="85" />
        <el-table-column prop="name" label="名称" min-width="110" />
        <el-table-column prop="days_analyzed" label="天数" width="60" align="center" />
        <el-table-column v-for="(label, key) in (patterns?.labels || {})" :key="key"
                         :label="label" :prop="`counts.${key}`" width="92" align="center" sortable>
          <template #default="{ row }">
            <span :style="{ color: row.counts[key] ? '#e6b84a' : 'inherit',
                            fontWeight: row.counts[key] ? 600 : 400 }">
              {{ row.counts[key] || "·" }}
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="total_events" label="合计" width="70" align="center" sortable />
      </el-table>
      <div class="scan-meta"><span>点击行可查看该券逐日形态明细</span></div>
    </el-card>
    <el-dialog v-model="patternDetailVisible" width="680px"
               :title="`盘中形态逐日明细 · ${patternDetail?.name || patternDetail?.code || ''}`">
      <div v-loading="patternDetailLoading" style="min-height:120px">
        <el-alert v-if="patternDetail?.msg" type="info" :closable="false" :title="patternDetail.msg" />
        <el-table :data="patternDetail?.daily || []" size="small" max-height="360">
          <el-table-column prop="date" label="日期" width="105" />
          <el-table-column label="跳空%" width="85" align="center">
            <template #default="{ row }">{{ row.gap_pct ?? "—" }}</template>
          </el-table-column>
          <el-table-column label="涨跌%" width="85" align="center">
            <template #default="{ row }">{{ row.day_return ?? "—" }}</template>
          </el-table-column>
          <el-table-column label="触发形态">
            <template #default="{ row }">
              <el-tag v-for="f in row.flags" :key="f" size="small" effect="plain"
                      style="margin-right:4px">{{ f }}</el-tag>
              <span v-if="!row.flags?.length" style="color:#8a97a5">无</span>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </el-dialog>
    <el-card shadow="never">
      <template #header>
        <div class="card-header">
          <span>自动发现的候选规律</span>
          <div class="header-actions">
            <span class="cost-label">样本外往返成本假设（bps）</span>
            <el-input-number v-model="roundTripCostBps" :min="0" :max="500" :step="5" size="small" controls-position="right" />
            <el-button text @click="loadAll">刷新</el-button>
          </div>
        </div>
      </template>
      <el-table :data="candidates" stripe size="small" empty-text="尚未发现候选规律，请先启动全市场扫描">
        <el-table-column prop="code" label="转债代码" width="100" />
        <el-table-column label="候选规律" min-width="170"><template #default="{ row }">{{ patternName(row.pattern_key) }}</template></el-table-column>
        <el-table-column prop="sample_count" label="样本数" width="80" />
        <el-table-column label="6根bar胜率" width="110"><template #default="{ row }">{{ pct(row.win_rate) }}</template></el-table-column>
        <el-table-column label="3根bar均值" width="110"><template #default="{ row }">{{ pct(row.mean_return_3) }}</template></el-table-column>
        <el-table-column label="6根bar均值" width="110"><template #default="{ row }">{{ pct(row.mean_return_6) }}</template></el-table-column>
        <el-table-column label="6根bar平均最大回撤" width="145"><template #default="{ row }">{{ pct(row.mean_max_drawdown) }}</template></el-table-column>
        <el-table-column label="平均最大有利波动" width="145"><template #default="{ row }">{{ pct(row.quality?.mean_max_favorable_6) }}</template></el-table-column>
        <el-table-column label="盈亏比" width="90"><template #default="{ row }">{{ row.quality?.payoff_ratio_6 == null ? "—" : row.quality.payoff_ratio_6.toFixed(2) }}</template></el-table-column>
        <el-table-column label="跨券正收益比例" width="125"><template #default="{ row }">{{ row.cross_bond_discovery?.bond_count ? pct(row.cross_bond_discovery.positive_bond_ratio) : "—" }}</template></el-table-column>
        <el-table-column prop="source_as_of" label="数据截至" min-width="155" />
        <el-table-column label="状态" width="120"><template #default="{ row }"><el-tag :type="statusType(row.status)" size="small">{{ statusName(row.status) }}</el-tag></template></el-table-column>
        <el-table-column label="操作" width="160" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openBond(row.code)">查看转债</el-button>
            <el-button link type="success" @click="validateCandidate(row)">样本外验证</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
    <div class="method-note"><strong>研究口径：</strong>收益统计使用信号确认后未来3/6根5分钟bar的毛收益；最大有利/不利波动按未来6根bar最高/最低价计算，不代表实际可成交收益。盈亏比按事件最终收益计算。跨券正收益比例按每只转债最新一版规律等权统计，仅用于发现阶段的稳定性观察，不是样本外证明。样本外验证暂按30 bps往返成本假设，需按实际券商费率调整；单券通过仅代表待跨券复现，不会自动加入正式规律库。</div>

    <el-dialog v-model="detailVisible" :title="'转债行为画像 · ' + (selectedBond?.code || '')" width="min(900px, 95vw)">
      <div v-loading="detailLoading">
        <template v-if="selectedBond?.profile">
          <el-descriptions :column="2" border size="small">
            <el-descriptions-item label="样本bar数">{{ count(selectedBond.profile.bars) }}</el-descriptions-item>
            <el-descriptions-item label="交易日数">{{ count(selectedBond.profile.trading_days) }}</el-descriptions-item>
            <el-descriptions-item label="5分钟平均振幅">{{ pct(selectedBond.profile.volatility_5m_mean_pct) }}</el-descriptions-item>
            <el-descriptions-item label="5分钟振幅中位数">{{ pct(selectedBond.profile.volatility_5m_median_pct) }}</el-descriptions-item>
            <el-descriptions-item label="3bar收益波动">{{ pct(selectedBond.profile.return_3bar_std) }}</el-descriptions-item>
            <el-descriptions-item label="量比中位数">{{ selectedBond.profile.volume_ratio_median?.toFixed(2) ?? "—" }}</el-descriptions-item>
            <el-descriptions-item label="MA20上方比例">{{ pct(selectedBond.profile.ma20_hold_ratio) }}</el-descriptions-item>
            <el-descriptions-item label="MACD多头比例">{{ pct(selectedBond.profile.macd_bull_ratio) }}</el-descriptions-item>
            <el-descriptions-item label="KDJ超卖比例">{{ pct(selectedBond.profile.kdj_oversold_ratio) }}</el-descriptions-item>
            <el-descriptions-item label="日均振幅">{{ pct(selectedBond.profile.daily_mean_range_pct) }}</el-descriptions-item>
            <el-descriptions-item label="高开回落频率">{{ pct(selectedBond.profile.opening_gap_fade_rate) }}</el-descriptions-item>
            <el-descriptions-item label="数据来源">{{ selectedBond.profile.source || "—" }}</el-descriptions-item>
            <el-descriptions-item label="数据截至">{{ selectedBond.profile_as_of || "—" }}</el-descriptions-item>
          </el-descriptions>
        </template>
        <el-empty v-else description="该转债尚无足够的本地分钟历史，无法建立画像" />
        <h4>该券已发现的历史候选规律</h4>
        <el-table :data="selectedBond?.candidates || []" size="small" max-height="260" empty-text="暂未发现候选规律">
          <el-table-column label="规律" min-width="180"><template #default="{ row }">{{ patternName(row.pattern_key) }}</template></el-table-column>
          <el-table-column prop="sample_count" label="样本数" width="80" />
          <el-table-column label="6bar胜率" width="95"><template #default="{ row }">{{ pct(row.win_rate) }}</template></el-table-column>
          <el-table-column label="6bar均值" width="95"><template #default="{ row }">{{ pct(row.mean_return_6) }}</template></el-table-column>
          <el-table-column prop="status" label="状态" width="145" />
        </el-table>
      </div>
      <template #footer>
        <el-button @click="detailVisible = false">关闭</el-button>
        <el-button type="primary" :disabled="!selectedBond" @click="openBondChart">打开K线详情</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.behavior-page { display: flex; flex-direction: column; gap: 14px; padding: 16px; }
.page-heading, .card-header { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.header-actions { display: flex; align-items: center; gap: 8px; }
.cost-label { color: var(--el-text-color-secondary); font-size: 12px; }
.page-heading h2 { margin: 0 0 6px; font-size: 20px; }
.page-heading p { margin: 0; color: var(--el-text-color-secondary); font-size: 13px; }
.metric-label { color: var(--el-text-color-secondary); font-size: 12px; }
.metric-value { margin-top: 8px; font-size: 25px; font-weight: 650; font-variant-numeric: tabular-nums; }
.scan-meta { display: flex; flex-wrap: wrap; gap: 16px; margin-top: 12px; color: var(--el-text-color-secondary); font-size: 12px; }
.last-batch { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 12px; font-size: 12px; }
.method-note { color: var(--el-text-color-secondary); font-size: 12px; line-height: 1.7; }
@media (max-width: 700px) { .behavior-page { padding: 10px; } .page-heading { align-items: flex-start; flex-direction: column; } .page-heading h2 { font-size: 18px; } .card-header { align-items: flex-start; flex-direction: column; } .header-actions { flex-wrap: wrap; } }
</style>
