<script setup lang="ts">
import { formatPaperNumber as fmt } from "@/utils/paperFormat";
defineProps<{ report: any }>();
</script>

<template>
  <el-card shadow="never" class="daily-report-card">
    <template #header>
      <div class="card-title">
        <b>每日模拟收益报告</b>
        <div class="head-actions">
          <el-tag :type="report?.is_final ? 'success' : 'warning'">{{ report?.is_final ? "收盘报告" : "盘中暂估" }}</el-tag>
          <span class="hint">{{ report?.report_date || "-" }}</span>
        </div>
      </div>
    </template>
    <div class="daily-metric-grid">
      <div><span>已实现盈亏</span><b :class="Number(report?.realized_pnl || 0) >= 0 ? 'up' : 'down'">{{ fmt(report?.realized_pnl) }}</b></div>
      <div><span>未实现盈亏</span><b>{{ report?.unrealized_pnl == null ? "行情不完整" : fmt(report.unrealized_pnl) }}</b></div>
      <div><span>平仓交易</span><b>{{ report?.trade_count ?? 0 }} 笔</b></div>
      <div><span>胜率</span><b>{{ report?.win_rate == null ? "-" : (Number(report.win_rate) * 100).toFixed(1) + "%" }}</b></div>
      <div><span>盈亏比</span><b>{{ report?.profit_loss_ratio == null ? "-" : fmt(report.profit_loss_ratio) }}</b></div>
      <div><span>已实现收益率</span><b>{{ report?.realized_return_pct == null ? "未配置资金基数" : fmt(report.realized_return_pct) + "%" }}</b></div>
      <div><span>已实现回撤（非权益回撤）</span><b>{{ report?.realized_intraday_max_drawdown == null ? "-" : fmt(report.realized_intraday_max_drawdown) }}</b></div>
      <div><span>账户权益日收益率</span><b>{{ report?.account_daily_return_pct == null ? "快照积累中" : fmt(report.account_daily_return_pct) + "%" }}</b></div>
      <div><span>账户权益收益率（累计）</span><b>{{ report?.account_equity_return_pct == null ? "快照积累中" : fmt(report.account_equity_return_pct) + "%" }}</b></div>
      <div><span>账户权益最大回撤</span><b>{{ report?.account_max_drawdown == null ? "快照积累中" : fmt(report.account_max_drawdown) }}</b></div>
      <div><span>账户权益最大回撤率</span><b>{{ report?.account_max_drawdown_pct == null ? "-" : fmt(report.account_max_drawdown_pct) + "%" }}</b></div>
      <div><span>成交手续费</span><b>{{ fmt(report?.fees_total) }}</b></div>
      <div><span>估算滑点成本</span><b>{{ fmt(report?.estimated_slippage_cost) }}</b></div>
      <div><span>成交笔数</span><b>{{ report?.fill_count ?? 0 }} 笔</b></div>
      <div><span>平均盈利 / 亏损</span><b>{{ report?.average_win == null ? "-" : fmt(report.average_win) }} / {{ report?.average_loss == null ? "-" : fmt(report.average_loss) }}</b></div>
    </div>
    <div v-if="report?.decision_reasons?.length" class="decision-reasons">
      <b>未交易与信号决策原因</b>
      <el-table :data="report.decision_reasons.slice(0,8)" size="small">
        <el-table-column label="类型" width="100">
          <template #default="{ row }">{{ row.event_type === "risk_reject" ? "风控拒绝" : row.event_type === "no_fill" ? "未成交" : row.event_type === "risk_warning" ? "持仓预警" : "信号" }}</template>
        </el-table-column>
        <el-table-column prop="reason" label="原因" min-width="220" />
        <el-table-column prop="count" label="次数" width="70" align="right" />
      </el-table>
    </div>
    <div class="daily-report-columns">
      <div>
        <b>转债收益贡献</b>
        <el-table v-if="report?.bond_contributions?.length" :data="report.bond_contributions.slice(0,8)" size="small">
          <el-table-column prop="code" label="转债" width="90" />
          <el-table-column label="已实现盈亏" align="right"><template #default="{ row }"><span :class="Number(row.realized_pnl) >= 0 ? 'up' : 'down'">{{ fmt(row.realized_pnl) }}</span></template></el-table-column>
        </el-table>
        <el-empty v-else description="当日暂无已平仓交易" :image-size="38" />
      </div>
      <div>
        <b>策略版本表现</b>
        <el-table v-if="report?.strategy_versions?.length" :data="report.strategy_versions" size="small">
          <el-table-column label="策略版本" min-width="130"><template #default="{ row }">{{ row.strategy_id }}@{{ row.strategy_version }}</template></el-table-column>
          <el-table-column label="交易" width="60" align="right"><template #default="{ row }">{{ row.trades }}</template></el-table-column>
          <el-table-column label="盈亏" width="95" align="right"><template #default="{ row }"><span :class="Number(row.realized_pnl) >= 0 ? 'up' : 'down'">{{ fmt(row.realized_pnl) }}</span></template></el-table-column>
        </el-table>
        <el-empty v-else description="暂无策略版本交易贡献" :image-size="38" />
      </div>
    </div>
    <div v-if="report?.watchlist_review" class="watchlist-review-summary">
      <b>当日智能选债复盘</b>
      <div class="review-summary-grid">
        <div><span>复盘样本</span><strong>{{ report.watchlist_review.reviewed_count }}/{{ report.watchlist_review.candidate_count }}</strong></div>
        <div><span>入选平均4小时收益</span><strong>{{ report.watchlist_review.selected_average_240m_pct == null ? "-" : fmt(report.watchlist_review.selected_average_240m_pct) + "%" }}</strong></div>
        <div><span>落选平均4小时收益</span><strong>{{ report.watchlist_review.rejected_average_240m_pct == null ? "-" : fmt(report.watchlist_review.rejected_average_240m_pct) + "%" }}</strong></div>
        <div><span>入选正收益比例</span><strong>{{ report.watchlist_review.selected_positive_ratio == null ? "-" : fmt(report.watchlist_review.selected_positive_ratio * 100) + "%" }}</strong></div>
        <div><span>落选正收益比例</span><strong>{{ report.watchlist_review.rejected_positive_ratio == null ? "-" : fmt(report.watchlist_review.rejected_positive_ratio * 100) + "%" }}</strong></div>
      </div>
      <div class="hint">按选债快照价格与快照后15分钟Bar计算；样本不足或数据缺失时不推测收益。</div>
    </div>
    <div v-if="report?.strategy_regime_performance?.length" class="regime-performance">
      <b>策略版本 × 市场状态表现</b>
      <el-table :data="report.strategy_regime_performance" size="small">
        <el-table-column label="策略版本" min-width="130"><template #default="{ row }">{{ row.strategy_id }}@{{ row.strategy_version }}</template></el-table-column>
        <el-table-column prop="market_regime" label="市场状态" width="100" />
        <el-table-column prop="trades" label="交易" width="65" align="right" />
        <el-table-column label="胜率" width="75" align="right"><template #default="{ row }">{{ row.win_rate == null ? "-" : (Number(row.win_rate)*100).toFixed(1)+"%" }}</template></el-table-column>
        <el-table-column label="已实现盈亏" width="105" align="right"><template #default="{ row }"><span :class="Number(row.realized_pnl)>=0?'up':'down'">{{ fmt(row.realized_pnl) }}</span></template></el-table-column>
      </el-table>
    </div>
    <div class="hint">报告状态：{{ report?.report_state || "-" }} · 权益快照 {{ report?.equity_snapshot_count ?? 0 }} 条 · 权益覆盖率 {{ report?.equity_snapshot_coverage == null ? "-" : (Number(report.equity_snapshot_coverage) * 100).toFixed(1) + "%" }} · 权益数据质量 {{ report?.equity_data_quality || "未采集" }}。{{ report?.return_note || "收益率按配置的账户资金基数计算" }}</div>
  </el-card>
</template>

<style scoped>
.watchlist-review-summary { margin-top:12px; }
.watchlist-review-summary > b { display:block; margin-bottom:8px; font-size:13px; }
.review-summary-grid { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:8px; }
.review-summary-grid > div { display:flex; flex-direction:column; gap:4px; padding:8px; border-radius:6px; background:var(--el-fill-color-lighter); min-width:0; }
.review-summary-grid span { color:var(--el-text-color-secondary); font-size:11px; }
.review-summary-grid strong { font-size:14px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
@media (max-width:760px) { .review-summary-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }

.card-title, .head-actions { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
.hint { color:var(--el-text-color-secondary); font-size:12px; }
.up { color:var(--el-color-danger); }
.down { color:var(--el-color-success); }
.daily-metric-grid { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:10px; }
.daily-metric-grid > div { display:flex; flex-direction:column; gap:6px; padding:10px; border-radius:7px; background:var(--el-fill-color-lighter); min-width:0; }
.daily-metric-grid span { color:var(--el-text-color-secondary); font-size:11px; }
.daily-metric-grid b { color:var(--el-text-color-primary); font-size:17px; overflow-wrap:anywhere; font-variant-numeric:tabular-nums; }
.regime-performance { margin-top:12px; }
.regime-performance > b { display:block; margin-bottom:8px; font-size:13px; }
.decision-reasons { margin-top:12px; }
.decision-reasons > b { display:block; margin-bottom:8px; font-size:13px; }
.daily-report-columns { display:grid; grid-template-columns:1fr 1fr; gap:14px; margin-top:14px; }
.daily-report-columns > div { min-width:0; }
.daily-report-columns > div > b { display:block; margin-bottom:8px; font-size:13px; }
@media (max-width:1100px) { .daily-metric-grid { grid-template-columns:repeat(3,minmax(0,1fr)); } }
@media (max-width:700px) { .daily-metric-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } .daily-report-columns { grid-template-columns:1fr; } }
</style>
