<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { apiPost } from "@/api/http";

const props = defineProps<{
  strategies: any[];
  bonds: any[];
}>();

const code = ref("");
const strategyId = ref("");
const initialCash = ref(100000);
const maxParticipation = ref(0.05);
const startDate = ref("");
const endDate = ref("");
const result = ref<any>(null);
const loading = ref(false);

const eligibleStrategies = computed(() => props.strategies.filter(item =>
  Number(item?.execution?.paper_quantity || 0) >= 50));

watch(eligibleStrategies, items => {
  if (!strategyId.value && items.length) strategyId.value = items[0].strategy_id;
}, { immediate: true });

async function runRegression() {
  if (loading.value) return;
  if (!code.value || !strategyId.value) {
    ElMessage.warning("请选择转债和策略版本");
    return;
  }
  const selected = eligibleStrategies.value.find(item => item.strategy_id === strategyId.value);
  if (!selected) {
    ElMessage.warning("所选策略没有配置有效的分批模拟仓位");
    return;
  }
  if (startDate.value && endDate.value && startDate.value > endDate.value) {
    ElMessage.warning("回归开始日期不能晚于结束日期");
    return;
  }
  loading.value = true;
  try {
    result.value = await apiPost("/api/strategy/fusion/regression/run", {
      code: code.value,
      strategy_id: selected.strategy_id,
      strategy_version: selected.version,
      initial_cash: initialCash.value,
      max_participation: maxParticipation.value,
      start: startDate.value || undefined,
      end: endDate.value || undefined,
    });
    ElMessage.success("历史逐Bar回归完成");
  } catch (error) {
    ElMessage.error((error as Error).message || "历史回归失败");
  } finally {
    loading.value = false;
  }
}

function fmt(value: unknown, digits = 2) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(digits) : "-";
}
</script>

<template>
  <el-card shadow="never" class="regression-card">
    <template #header>
      <div class="card-title">
        <b>历史策略回归</b>
        <span class="hint">历史行情逐Bar回放 · 与实时模拟共用策略决策核心</span>
      </div>
    </template>
    <div class="regression-controls">
      <el-select v-model="code" filterable placeholder="选择可转债" style="width:220px">
        <el-option v-for="bond in bonds" :key="bond.code"
          :label="String(bond.code) + ' ' + bond.name" :value="String(bond.code)" />
      </el-select>
      <el-select v-model="strategyId" filterable placeholder="选择策略版本" style="width:320px">
        <el-option v-for="strategy in eligibleStrategies" :key="strategy.strategy_id"
          :label="strategy.name + ' v' + strategy.version" :value="strategy.strategy_id" />
      </el-select>
      <el-date-picker v-model="startDate" type="date" value-format="YYYY-MM-DD" placeholder="开始日期（可选）" />
      <el-date-picker v-model="endDate" type="date" value-format="YYYY-MM-DD" placeholder="结束日期（可选）" />
      <el-input-number v-model="initialCash" :min="1000" :max="100000000" :step="10000" />
      <el-input-number v-model="maxParticipation" :min="0.01" :max="0.2" :step="0.01" :precision="2" />
      <el-button type="primary" :loading="loading" @click="runRegression">运行历史回归</el-button>
    </div>
    <el-alert type="info" :closable="false" show-icon
      title="历史模式逐Bar回放；使用与实时模拟共用的已完成Bar、上市状态、涨跌幅边界、成交量口径、参与率、滑点和手续费约束。成交按信号后有效期内的下一根可执行1分钟Bar开盘价模拟。此页面不会触发实时模拟账户委托。" />
    <el-alert v-if="!eligibleStrategies.length" type="info" :closable="false"
      title="暂无配置有效分批模拟仓位上限（至少50张）的策略版本" />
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
.regression-metrics { display:grid; grid-template-columns:repeat(auto-fit,minmax(120px,1fr)); gap:12px; margin:14px 0; }
 .regression-metrics > div {
  display:flex; flex-direction:column; gap:5px; padding:10px 12px;
  border:1px solid var(--el-border-color-lighter); border-radius:8px;
}
.regression-metrics span { color:var(--el-text-color-secondary); font-size:12px; }
.regression-metrics b { font-size:18px; font-variant-numeric:tabular-nums; }
.up { color:var(--el-color-danger); } .down { color:var(--el-color-success); }
</style>
