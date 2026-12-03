<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { apiPost } from "@/api/http";

const props = defineProps<{
  strategies: any[];
  bonds: any[];
}>();

const code = ref("");
const strategyKey = ref("");
const initialCash = ref(100000);
const maxParticipation = ref(0.05);
const startDate = ref("");
const endDate = ref("");
const result = ref<any>(null);
const loading = ref(false);
const parityLoading = ref(false);
const parityResult = ref<any>(null);

const eligibleStrategies = computed(() => props.strategies.filter(item => {
  // 历史回归不要求模拟账户的paper_quantity；只要求策略本身有合法止损参数。
  // 旧版本使用execution.stop_loss（比例值），新版本兼容stop_loss_pct。
  const raw = item?.execution?.stop_loss_pct
    ?? item?.execution?.stop_loss
    ?? item?.risk?.stop_loss_pct
    ?? 0;
  const stop = Number(raw);
  return Number.isFinite(stop) && stop > 0 && stop <= 0.5;
}));

watch(eligibleStrategies, items => {
  if (!items.some(item => item.strategy_id + "@" + item.version === strategyKey.value) && items.length) {
    strategyKey.value = items[0].strategy_id + "@" + items[0].version;
  }
}, { immediate: true });

function buildRequestPayload() {
  const selected = eligibleStrategies.value.find(item => item.strategy_id + "@" + item.version === strategyKey.value);
  if (!selected) return null;
  return {
    code: code.value, strategy_id: selected.strategy_id,
    strategy_version: selected.version, initial_cash: initialCash.value,
    max_participation: maxParticipation.value,
    start: startDate.value || undefined, end: endDate.value || undefined,
  };
}

async function runParity() {
  if (parityLoading.value || !result.value) return;
  const payload = buildRequestPayload();
  if (!payload) return;
  parityLoading.value = true;
  try {
    parityResult.value = await apiPost("/api/strategy/fusion/paper/parity", payload);
    ElMessage.success("历史/实时一致性对照完成");
  } catch (error) {
    ElMessage.error((error as Error).message || "一致性对照失败");
  } finally { parityLoading.value = false; }
}

async function runRegression() {
  if (loading.value) return;
  if (!code.value || !strategyKey.value) {
    ElMessage.warning("请选择转债和策略版本");
    return;
  }
  const selected = eligibleStrategies.value.find(item => item.strategy_id + "@" + item.version === strategyKey.value);
  if (!selected) {
    ElMessage.warning("所选策略没有配置有效的分批仓位和止损比例");
    return;
  }
  if (startDate.value && endDate.value && startDate.value > endDate.value) {
    ElMessage.warning("回归开始日期不能晚于结束日期");
    return;
  }
  loading.value = true;
  try {
    const payload = buildRequestPayload();
    if (!payload) return;
    result.value = await apiPost("/api/strategy/fusion/regression/run", payload);
    parityResult.value = null;
    ElMessage.success("历史逐Bar回归完成");
  } catch (error) {
    ElMessage.error((error as Error).message || "历史回归失败");
  } finally {
    loading.value = false;
  }
}

function fmt(value: unknown, digits = 2) {
  if (value == null || value === "") return "-";
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(digits) : "-";
}
</script>

<template>
  <el-card shadow="never" class="regression-card">
    <template #header>
      <div class="card-title">
        <b>单只转债策略诊断（辅助工具）</b>
        <span class="hint">指定单只转债的策略版本诊断；多策略自动选股与组合排名请使用上方“多选股 × 多交易策略横向实验”</span>
      </div>
    </template>
    <div class="regression-controls">
      <el-select v-model="code" filterable placeholder="选择可转债" style="width:220px">
        <el-option v-for="bond in bonds" :key="bond.code"
          :label="String(bond.code) + ' ' + bond.name" :value="String(bond.code)" />
      </el-select>
      <el-select v-model="strategyKey" filterable placeholder="选择策略版本" style="width:320px">
        <el-option v-for="strategy in eligibleStrategies" :key="strategy.strategy_id + '@' + strategy.version"
          :label="strategy.name + ' v' + strategy.version" :value="strategy.strategy_id + '@' + strategy.version" />
      </el-select>
      <el-date-picker v-model="startDate" type="date" value-format="YYYY-MM-DD" placeholder="开始日期（可选）" />
      <el-date-picker v-model="endDate" type="date" value-format="YYYY-MM-DD" placeholder="结束日期（可选）" />
      <el-input-number v-model="initialCash" :min="1000" :max="100000000" :step="10000" />
      <el-input-number v-model="maxParticipation" :min="0.01" :max="0.2" :step="0.01" :precision="2" />
      <el-button type="primary" :loading="loading" @click="runRegression">运行单券诊断</el-button>
      <el-button :disabled="!result?.metrics" :loading="parityLoading" @click="runParity">与实盘模拟样本对照</el-button>
    </div>
    <el-alert type="info" :closable="false" show-icon
      title="历史模式逐Bar回放；使用与实时模拟共用的已完成Bar、上市状态、涨跌幅边界、成交量口径、参与率、滑点和手续费约束。成交按信号后有效期内的下一根可执行1分钟Bar开盘价模拟。此页面不会触发实时模拟账户委托。" />
    <el-alert v-if="!eligibleStrategies.length" type="info" :closable="false"
      title="暂无包含有效止损参数的策略版本。请先到“策略构建”保存策略定义。" />
    <div v-if="result?.metrics" class="regression-metrics">
      <div>
        <span>区间收益率</span>
        <b :class="result.metrics.total_return >= 0 ? 'up' : 'down'">
          {{ fmt(result.metrics.total_return * 100) }}%
        </b>
      </div>
      <div><span>最大回撤</span><b class="down">{{ fmt(result.metrics.max_drawdown * 100) }}%</b></div>
      <div><span>胜率</span><b>{{ fmt(result.metrics.win_rate * 100) }}%</b></div>
      <div><span>平仓笔数</span><b>{{ result.metrics.closed_trades }}</b></div>
      <div>
        <span>盈亏比</span>
        <b>{{ result.metrics.profit_factor == null ? "-" : fmt(result.metrics.profit_factor) }}</b>
      </div>
      <div><span>期末权益</span><b>{{ fmt(result.metrics.final_equity) }}</b></div>
    </div>
    <div v-if="result" class="hint">
      回归区间：{{ result.data_range?.[0] }} 至 {{ result.data_range?.[1] }}；
      Bar数：{{ result.bars }}；未成交/拒绝：{{ result.metrics?.no_fills || 0 }}；最大成交参与率：{{ (Number(result.execution_model?.max_participation || 0) * 100).toFixed(0) }}%
    </div>
    <el-card v-if="parityResult" shadow="never" class="parity-card">
      <template #header>
        <div class="card-title">
          <b>历史 / 实时一致性验收</b>
          <el-tag :type="parityResult.status === 'matched' ? 'success' : parityResult.status === 'no_live_samples' ? 'info' : 'warning'">
            {{ parityResult.status === "matched" ? "一致" : parityResult.status === "no_live_samples" ? "无实时样本" : "存在差异" }}
          </el-tag>
        </div>
      </template>
      <div class="parity-metrics">
        <div><span>信号匹配</span><b>{{ parityResult.comparison?.matched_signal_count ?? 0 }} / {{ parityResult.historical?.signal_count ?? 0 }}</b></div>
        <div><span>成交匹配</span><b>{{ parityResult.comparison?.matched_fill_count ?? 0 }} / {{ parityResult.historical?.fill_count ?? 0 }}</b></div>
        <div><span>手续费差异</span><b>{{ fmt(parityResult.comparison?.fee_diff, 4) }}</b></div>
        <div><span>已实现盈亏差异</span><b>{{ fmt(parityResult.comparison?.realized_pnl_diff, 4) }}</b></div>
      </div>
      <div class="hint">实时成交 {{ parityResult.live?.fill_count ?? 0 }} 笔 · 历史成交 {{ parityResult.historical?.fill_count ?? 0 }} 笔 ·
        风控拒绝 {{ parityResult.live?.risk_reject_count ?? 0 }} 次 ·
        未匹配历史成交 {{ parityResult.comparison?.unmatched_historical_fill_count ?? 0 }} 笔 ·
        未匹配实时成交 {{ parityResult.comparison?.unmatched_live_fill_count ?? 0 }} 笔 ·
        逐笔差异 {{ parityResult.comparison?.fill_comparison?.mismatch_count ?? 0 }} 项</div>
      <el-alert v-if="parityResult.comparison?.fill_comparison?.mismatch_count"
        type="warning" :closable="false" show-icon
        :title="'发现 ' + parityResult.comparison.fill_comparison.mismatch_count + ' 项成交差异；请检查成交数量、滑点后价格和费用，不能将本次回归视为一致性通过。'" />
      <el-table v-if="parityResult.comparison?.fills?.length" :data="parityResult.comparison.fills.slice(0,20)" size="small" max-height="220">
        <el-table-column prop="side" label="方向" width="70" />
        <el-table-column prop="signal_at" label="信号时间(UTC)" min-width="175" />
        <el-table-column prop="bar_at" label="成交Bar(UTC)" min-width="175" />
        <el-table-column prop="historical_quantity" label="历史数量" width="90" />
        <el-table-column prop="live_quantity" label="实时数量" width="90" />
        <el-table-column prop="price_diff" label="价格差" width="90" />
        <el-table-column prop="fee_diff" label="费用差" width="90" />
      </el-table>
      <el-alert v-if="parityResult.status === 'no_live_samples'" type="info" :closable="false"
        title="该策略版本和区间没有实时模拟成交样本；当前只能确认历史回归运行完成，不能判定历史/实时一致。" />
      <ul class="parity-notes"><li v-for="note in parityResult.notes || []" :key="note">{{ note }}</li></ul>
    </el-card>

    <el-table v-if="result?.trades?.length" :data="result.trades.slice(-10)" size="small" max-height="260">
      <el-table-column prop="entry_time" label="买入时间" min-width="150" />
      <el-table-column prop="exit_time" label="卖出时间" min-width="150" />
      <el-table-column prop="quantity" label="数量" width="90" />
      <el-table-column prop="pnl" label="盈亏" width="100" />
      <el-table-column prop="entry_reason" label="买入原因" min-width="180" show-overflow-tooltip />
      <el-table-column prop="exit_reason" label="卖出原因" min-width="180" show-overflow-tooltip />
    </el-table>
    <el-empty v-else-if="result" description="该回归区间没有完成平仓的交易" :image-size="48" />
  </el-card>
</template>

<style scoped>
 .regression-controls { display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin:12px 0; }
.card-title { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
.hint { color:var(--el-text-color-secondary); font-size:12px; }
.parity-card { margin:12px 0; }
.parity-metrics { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin-bottom:10px; }
.parity-metrics > div { display:flex; flex-direction:column; gap:4px; padding:10px; border-radius:7px; background:var(--el-fill-color-lighter); }
.parity-metrics span { color:var(--el-text-color-secondary); font-size:11px; }
.parity-metrics b { color:var(--el-text-color-primary); font-size:16px; }
.parity-notes { margin:10px 0 0; padding-left:18px; color:var(--el-text-color-secondary); font-size:11px; line-height:1.6; }
@media (max-width:640px) { .parity-metrics { grid-template-columns:repeat(2,minmax(0,1fr)); } }
.regression-metrics { display:grid; grid-template-columns:repeat(auto-fit,minmax(120px,1fr)); gap:12px; margin:14px 0; }
 .regression-metrics > div {
  display:flex; flex-direction:column; gap:5px; padding:10px 12px;
  border:1px solid var(--el-border-color-lighter); border-radius:8px;
}
.regression-metrics span { color:var(--el-text-color-secondary); font-size:12px; }
.regression-metrics b { font-size:18px; font-variant-numeric:tabular-nums; }
.up { color:var(--el-color-danger); } .down { color:var(--el-color-success); }
</style>
