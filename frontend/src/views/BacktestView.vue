<script setup lang="ts">
/** 策略回测（旧 backtest tab）：四模式——单只/组合/T+0 日内回放/策略库。
    T+0 回放复用 KLineMultiPanel（K线+买卖点+五指标面板+每轮收益）。 */
import { onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import type { DaytradeResult } from "@/api/types";
import { useMarketStore } from "@/stores/market";
import BondPicker from "@/components/BondPicker.vue";
import KLineMultiPanel from "@/components/KLineMultiPanel.vue";

type Mode = "single" | "portfolio" | "daytrade" | "lab";
const mode = ref<Mode>("daytrade");
const route = useRoute();
// 支持从其它视图跳转带 code（图表页直达等场景）
const code = ref(String(route.query.code || ""));
onMounted(() => {
  if (!code.value && market.currentBond) code.value = market.currentBond;
});
const period = ref("5");
const dtDate = ref("");
const market = useMarketStore();
const running = ref(false);
const dtResult = ref<DaytradeResult | null>(null);
const strategies = ref<{ key: string; name: string; desc: string }[]>([]);


async function loadStrategies() {
  try {
    const d = await apiGet<{ strategies: { key: string; name: string; desc: string }[] }>("/api/strategies");
    strategies.value = d.strategies;
  } catch { /* 静默 */ }
}

async function runDaytrade() {
  if (!/^\d{6}$/.test(code.value)) { ElMessage.warning("请先选择转债"); return; }
  running.value = true;
  try {
    dtResult.value = await apiPost<DaytradeResult>("/api/backtest_daytrade", {
      code: code.value, period: period.value, date: dtDate.value,
    });
  } catch (e) {
    ElMessage.error((e as Error).message);
    dtResult.value = null;
  }
  running.value = false;
}

const pct = (v: number | null | undefined) =>
  v == null ? "-" : (v > 0 ? "+" : "") + (v * 100).toFixed(2) + "%";

onMounted(loadStrategies);
</script>

<template>
  <el-tabs v-model="mode" type="card">
    <!-- ===== T+0 日内回放 ===== -->
    <el-tab-pane label="T+0 日内回放" name="daytrade">
      <el-alert type="info" :closable="false" style="margin-bottom:8px"
                title="固定内置策略（系统每日收盘自动复盘 6 个变体并选用最优）；信号收盘确认、下一根开盘成交、尾盘 14:45 强平不隔夜。" />
      <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px">
        <BondPicker v-model="code" style="width:320px" />
        <el-select v-model="period" style="width:130px">
          <el-option value="5" label="5分钟（沉淀36天）" />
          <el-option value="1" label="1分钟（仅当日）" />
        </el-select>
        <el-date-picker v-model="dtDate" type="date" value-format="YYYY-MM-DD"
                        placeholder="回放日期（留空=最近）" style="width:170px" />
        <el-button type="primary" :loading="running" @click="runDaytrade">运行回放</el-button>
      </div>

      <template v-if="dtResult">
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :span="6"><el-card shadow="never"><div class="label">策略收益</div>
            <div class="value" :class="dtResult.metrics.total_return >= 0 ? 'pct-up' : 'pct-down'">
              {{ pct(dtResult.metrics.total_return) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">买入持有</div>
            <div class="value">{{ pct(dtResult.metrics.buy_hold) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">交易 / 胜率</div>
            <div class="value">{{ dtResult.metrics.trades }} / {{ pct(dtResult.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">最大回撤</div>
            <div class="value">{{ pct(dtResult.metrics.max_drawdown) }}</div></el-card></el-col>
        </el-row>

        <el-alert type="info" :closable="false" style="margin-bottom:8px">
          <template #title>
            {{ dtResult.day }}（{{ dtResult.period }}分钟，{{ dtResult.bars }}根）·
            系统自选：{{ dtResult.auto_strategy.variant }}（近{{ dtResult.auto_strategy.days }}样本）
          </template>
        </el-alert>

        <h4>每轮操作收益</h4>
        <el-table :data="dtResult.trades" size="small" max-height="220">
          <el-table-column label="轮次" width="70">
            <template #default="{ $index }">第 {{ $index + 1 }} 轮</template>
          </el-table-column>
          <el-table-column label="买入" width="130">
            <template #default="{ row }">{{ row.entry_time.slice(11) }} @{{ row.entry_price }}</template>
          </el-table-column>
          <el-table-column label="卖出" width="130">
            <template #default="{ row }">{{ row.exit_time.slice(11) }} @{{ row.exit_price }}</template>
          </el-table-column>
          <el-table-column label="本轮收益" width="100">
            <template #default="{ row }"><b :class="row.ret >= 0 ? 'pct-up' : 'pct-down'">{{ pct(row.ret) }}</b></template>
          </el-table-column>
          <el-table-column prop="pnl" label="盈亏(元)" width="100" />
          <el-table-column prop="reason" label="退出原因" />
        </el-table>

        <h4>K线与指标（标记买卖点）</h4>
        <KLineMultiPanel :kline="dtResult.kline" :indicators="dtResult.indicators"
                         :trades="dtResult.trades" />
      </template>
      <el-empty v-else description="选择转债后运行回放" />
    </el-tab-pane>

    <!-- ===== 单只回测 ===== -->
    <el-tab-pane label="单只回测" name="single">
      <el-alert type="info" :closable="false" title="日线放量突破 / 分钟拐点入场；详见 docs/波动规律研究.md" />
      <el-empty description="使用策略库模式（下一页签）功能更完整；单只回测保留原有参数面板（迁移中）" />
    </el-tab-pane>

    <!-- ===== 组合回测 ===== -->
    <el-tab-pane label="组合回测" name="portfolio">
      <el-empty description="组合回测（2~20只）迁移中，请暂用策略库模式验证" />
    </el-tab-pane>

    <!-- ===== 策略库 ===== -->
    <el-tab-pane label="策略库" name="lab">
      <el-table :data="strategies" size="small">
        <el-table-column prop="name" label="策略" width="180" />
        <el-table-column prop="desc" label="说明" />
        <el-table-column prop="key" label="key" width="140" />
      </el-table>
    </el-tab-pane>
  </el-tabs>
</template>

<style scoped>
.label { font-size: 12px; color: var(--el-text-color-secondary); }
.value { font-size: 20px; font-weight: 700; }
h4 { margin: 12px 0 6px; }
</style>
