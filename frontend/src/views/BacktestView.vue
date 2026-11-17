<script setup lang="ts">
/** 策略回测（旧 backtest tab）：四模式——单只/组合/T+0 日内回放/策略库。
    T+0 回放复用 KLineMultiPanel（K线+买卖点+五指标面板+每轮收益）。 */
import { onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import type { DaytradeResult } from "@/api/types";

interface SingleResult {
  metrics: { total_return: number; max_drawdown: number; win_rate: number; trades: number };
  equity: { times: string[]; values: number[] };
  trades: { entry_time: string; exit_time: string; entry_price: number; exit_price: number;
            shares: number; pnl: number; ret: number; reason: string }[];
  data_range: string[]; bars: number;
  kline: { times: string[]; ohlc: number[][]; volume: number[] };
  indicators: { ma5: number[]; ma20: number[]; dif: number[]; dea: number[]; hist: number[];
                kdj_k: number[]; kdj_d: number[]; kdj_j: number[]; rsi: (number | null)[] };
  trade_marks: { i: number; kind: "buy" | "sell"; price: number; ret: number }[];
}
const single = ref<SingleResult | null>(null);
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
const dtDate = ref("");
const dayPeriod = ref("5");
const period = ref("daily");
const market = useMarketStore();
const running = ref(false);
const dtResult = ref<DaytradeResult | null>(null);
const strategies = ref<{ key: string; name: string; desc: string }[]>([]);

const portfolioCodes = ref("");
const portfolioPeriod = ref("daily");
interface PortfolioResult {
  metrics: { total_return: number; annualized_return?: number; max_drawdown: number;
             sharpe: number; trades: number; win_rate: number; profit_factor: number | null };
  per_bond: { code: string; total_return: number; max_drawdown: number;
              sharpe: number; trades: number; win_rate: number }[];
  significance: { n: number; verdict: string; p_value: number | null;
                  ci95: number[] | null; benchmark_buy_hold: number; strategy_return: number };
  equity: { times: string[]; values: number[] };
  trades: Record<string, unknown>[];
}
const portfolioResult = ref<PortfolioResult | null>(null);

async function runPortfolio() {
  const codes = portfolioCodes.value.split(/[,，\\s]+/).filter(Boolean);
  if (codes.length < 2 || codes.length > 20 || codes.some(c => !/^\\d{6}$/.test(c))) {
    ElMessage.warning("请输入 2~20 个有效的六位转债代码，以逗号或空格分隔");
    return;
  }
  running.value = true;
  try {
    portfolioResult.value = await apiPost<PortfolioResult>("/api/backtest_portfolio", {
      codes: codes.join(","), period: portfolioPeriod.value, cash: 100000,
      market_mode: "any", entry_mode: "breakout",
    });
  } catch (e) {
    ElMessage.error((e as Error).message);
    portfolioResult.value = null;
  } finally {
    running.value = false;
  }
}



async function runSingle() {
  if (!/^\d{6}$/.test(code.value)) { ElMessage.warning("请先选择转债"); return; }
  running.value = true;
  try {
    single.value = await apiPost<SingleResult>("/api/backtest", {
      code: code.value, period: period.value,
      stop_loss: 2, market_mode: "any", entry_mode: "breakout",
      cash: 100000,
    });
  } catch (e) {
    ElMessage.error((e as Error).message);
    single.value = null;
  }
  running.value = false;
}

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
      code: code.value, period: dayPeriod.value, date: dtDate.value,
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
        <el-select v-model="dayPeriod" style="width:130px">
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
      <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px">
        <BondPicker v-model="code" style="width:320px" />
        <el-select v-model="period" style="width:120px">
          <el-option value="daily" label="日线（推荐）" />
          <el-option value="15" label="15分钟" />
          <el-option value="5" label="5分钟" />
        </el-select>
        <el-button type="primary" :loading="running" @click="runSingle">运行回测</el-button>
        <span class="hint">放量突破/拐点入场 · 止损止盈 · 信号收盘确认下一根开盘成交</span>
      </div>

      <template v-if="single">
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :span="6"><el-card shadow="never"><div class="label">总收益</div>
            <div class="value" :class="single.metrics.total_return >= 0 ? 'pct-up' : 'pct-down'">
              {{ pct(single.metrics.total_return) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">最大回撤</div>
            <div class="value">{{ pct(single.metrics.max_drawdown) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">交易 / 胜率</div>
            <div class="value">{{ single.metrics.trades }} / {{ pct(single.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :span="6"><el-card shadow="never"><div class="label">数据范围</div>
            <div class="sub">{{ single.data_range[0] }} ~ {{ single.data_range[1].slice(5) }}</div></el-card></el-col>
        </el-row>

        <h4>K线与买卖点</h4>
        <KLineMultiPanel :kline="single.kline" :indicators="single.indicators"
                         :trades="single.trades" />

        <h4>详细操作记录</h4>
        <el-table :data="single.trades" size="small" max-height="260">
          <el-table-column label="买入" width="150">
            <template #default="{ row }">{{ row.entry_time }} @{{ row.entry_price }}</template>
          </el-table-column>
          <el-table-column label="卖出" width="150">
            <template #default="{ row }">{{ row.exit_time }} @{{ row.exit_price }}</template>
          </el-table-column>
          <el-table-column prop="shares" label="张数" width="80" />
          <el-table-column label="盈亏" width="100">
            <template #default="{ row }"><b :class="row.ret >= 0 ? 'pct-up' : 'pct-down'">{{ pct(row.ret) }}</b></template>
          </el-table-column>
          <el-table-column prop="pnl" label="盈亏(元)" width="100" />
          <el-table-column prop="reason" label="退出原因" />
        </el-table>
      </template>
      <el-empty v-else description="选择转债与周期后运行回测" />
    </el-tab-pane>

    <!-- ===== 组合回测 ===== -->
    <el-tab-pane label="组合回测" name="portfolio">
      <el-alert type="info" :closable="false" style="margin-bottom:8px"
                title="等权组合回测：每只转债分配相同初始资金，统一交易成本与信号执行规则；样本外统计仅作辅助，不代表未来收益。" />
      <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px">
        <el-input v-model="portfolioCodes" placeholder="输入2~20只转债代码，如 113001,123001"
                  style="width:420px" />
        <el-select v-model="portfolioPeriod" style="width:130px">
          <el-option value="daily" label="日线" />
          <el-option value="15" label="15分钟" />
          <el-option value="5" label="5分钟" />
        </el-select>
        <el-button type="primary" :loading="running" @click="runPortfolio">运行组合回测</el-button>
      </div>
      <template v-if="portfolioResult">
        <el-row :gutter="12" style="margin-bottom:8px">
          <el-col :span="4"><el-card shadow="never"><div class="label">组合收益</div>
            <div class="value" :class="portfolioResult.metrics.total_return >= 0 ? 'pct-up' : 'pct-down'">
              {{ pct(portfolioResult.metrics.total_return) }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">年化收益</div>
            <div class="value">{{ portfolioResult.metrics.annualized_return == null ? '-' : pct(portfolioResult.metrics.annualized_return) }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">最大回撤</div>
            <div class="value">{{ pct(portfolioResult.metrics.max_drawdown) }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">夏普比率</div>
            <div class="value">{{ portfolioResult.metrics.sharpe }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">交易 / 胜率</div>
            <div class="value">{{ portfolioResult.metrics.trades }} / {{ pct(portfolioResult.metrics.win_rate) }}</div></el-card></el-col>
          <el-col :span="4"><el-card shadow="never"><div class="label">盈亏比</div>
            <div class="value">{{ portfolioResult.metrics.profit_factor ?? '-' }}</div></el-card></el-col>
        </el-row>
        <el-alert :type="portfolioResult.significance.n >= 30 ? 'info' : 'warning'"
                  :closable="false" style="margin-bottom:8px">
          <template #title>
            统计检验：{{ portfolioResult.significance.verdict }}；
            样本 {{ portfolioResult.significance.n }} 笔；
            买入持有等权基准 {{ pct(portfolioResult.significance.benchmark_buy_hold) }}
            <span v-if="portfolioResult.significance.ci95">
              · 交易均值95%区间 {{ pct(portfolioResult.significance.ci95[0]) }} ~ {{ pct(portfolioResult.significance.ci95[1]) }}
            </span>
          </template>
        </el-alert>
        <h4>单券贡献</h4>
        <el-table :data="portfolioResult.per_bond" size="small" max-height="220">
          <el-table-column prop="code" label="转债代码" width="100" />
          <el-table-column label="收益" width="100">
            <template #default="{ row }">{{ pct(row.total_return) }}</template>
          </el-table-column>
          <el-table-column label="最大回撤" width="100">
            <template #default="{ row }">{{ pct(row.max_drawdown) }}</template>
          </el-table-column>
          <el-table-column prop="sharpe" label="夏普" width="80" />
          <el-table-column prop="trades" label="交易数" width="80" />
          <el-table-column label="胜率">
            <template #default="{ row }">{{ pct(row.win_rate) }}</template>
          </el-table-column>
        </el-table>
        <h4>组合交易明细</h4>
        <el-table :data="portfolioResult.trades" size="small" max-height="260">
          <el-table-column prop="code" label="代码" width="90" />
          <el-table-column prop="entry_time" label="买入时间" min-width="145" />
          <el-table-column prop="exit_time" label="卖出时间" min-width="145" />
          <el-table-column prop="entry_price" label="买入价" width="90" />
          <el-table-column prop="exit_price" label="卖出价" width="90" />
          <el-table-column prop="pnl" label="盈亏(元)" width="100" />
          <el-table-column prop="reason" label="退出原因" min-width="130" />
        </el-table>
      </template>
      <el-empty v-else description="输入至少两只转债后运行组合回测" />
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
