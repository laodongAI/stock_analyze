<script setup lang="ts">
defineProps<{
  methods: any[];
  accounts: any[];
  engineRunning: boolean;
  saving: boolean;
}>();
const emit = defineEmits<{ save: [] }>();
function fmt(value: unknown, digits = 2) {
  if (value == null || value === "") return "-";
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(digits) : "-";
}
</script>

<template>
  <el-card shadow="never" class="method-config-card">
    <template #header>
      <div class="card-title">
        <b>操盘手法与独立模拟账户</b>
        <div class="head-actions">
          <span class="hint">每个策略ID/版本对应独立虚拟账户</span>
          <el-button size="small" type="primary" :loading="saving"
            :disabled="engineRunning || !methods.length" @click="emit('save')">保存操盘手法</el-button>
        </div>
      </div>
    </template>
    <el-alert type="info" :closable="false" show-icon
      title="操盘手法对应一个已批准的融合策略版本；版本内买卖原子规则由策略配置组合。每个版本独立计算资金、持仓和收益；运行中禁止修改账户初始资金与启用状态。" />
    <el-table v-if="methods.length" :data="methods" size="small" stripe>
      <el-table-column label="启用" width="75">
        <template #default="{ row }"><el-switch v-model="row.enabled" :disabled="engineRunning || !row.config_ready" /></template>
      </el-table-column>
      <el-table-column label="操盘手法" min-width="180">
        <template #default="{ row }">
          <el-input v-model="row.method_name" size="small" :disabled="engineRunning" />
          <div class="hint">{{ row.strategy_id }}@{{ row.strategy_version }}</div>
        </template>
      </el-table-column>
      <el-table-column label="账户初始资金" width="165" align="right">
        <template #default="{ row }"><el-input-number v-model="row.initial_cash" size="small"
          :min="1000" :max="100000000" :step="10000" :disabled="engineRunning" /></template>
      </el-table-column>
      <el-table-column label="最大持仓张数" width="160" align="right">
        <template #default="{ row }"><el-input-number v-model="row.max_position_quantity" size="small"
          :min="50" :max="row.strategy_max_quantity || 50" :step="10" :disabled="engineRunning || !row.config_ready" /></template>
      </el-table-column>
      <el-table-column label="策略仓位上限" width="110" align="right">
        <template #default="{ row }">{{ row.strategy_max_quantity || "未配置" }}</template>
      </el-table-column>
      <el-table-column label="止损比例" width="95" align="right">
        <template #default="{ row }">{{ row.stop_loss_pct == null ? "-" : (Number(row.stop_loss_pct) * 100).toFixed(1) + "%" }}</template>
      </el-table-column>
      <el-table-column label="单券上限" width="145" align="right">
        <template #default="{ row }"><el-input-number v-model="row.max_single_position_ratio" size="small"
          :min="0.05" :max="1" :step="0.05" :precision="2" :disabled="engineRunning" /></template>
      </el-table-column>
      <el-table-column label="总仓位上限" width="135" align="right">
        <template #default="{ row }"><el-input-number v-model="row.max_total_exposure" size="small"
          :min="0.05" :max="1" :step="0.05" :precision="2" :disabled="engineRunning" /></template>
      </el-table-column>
      <el-table-column label="单日亏损限额" width="145" align="right">
        <template #default="{ row }"><el-input-number v-model="row.max_daily_loss_ratio" size="small"
          :min="0.005" :max="0.1" :step="0.005" :precision="3" :disabled="engineRunning" /></template>
      </el-table-column>
      <el-table-column label="单笔风险上限" width="145" align="right">
        <template #default="{ row }"><el-input-number v-model="row.max_trade_risk_ratio" size="small"
          :min="0.001" :max="0.02" :step="0.001" :precision="3" :disabled="engineRunning" /></template>
      </el-table-column>
      <el-table-column label="账户状态" width="125">
        <template #default="{ row }"><el-tag size="small" :type="row.config_ready ? (row.enabled ? 'success' : 'info') : 'danger'">{{ row.config_ready ? (row.enabled ? "已启用" : "未启用") : "止损/仓位配置不完整" }}</el-tag></template>
      </el-table-column>
    </el-table>
    <el-empty v-else description="暂无已批准策略版本；请先完成策略验证与人工审批" :image-size="42" />
    <el-divider content-position="left">独立账户资金与持仓</el-divider>
    <el-table v-if="accounts.length" :data="accounts" size="small" stripe>
      <el-table-column prop="account_name" label="账户/操盘手法" min-width="150" />
      <el-table-column label="初始资金" width="105" align="right"><template #default="{ row }">{{ fmt(row.initial_cash) }}</template></el-table-column>
      <el-table-column label="可用资金" width="105" align="right"><template #default="{ row }">{{ fmt(row.available_cash) }}</template></el-table-column>
      <el-table-column label="委托预留" width="105" align="right"><template #default="{ row }">{{ fmt(row.reserved_cash) }}</template></el-table-column>
      <el-table-column label="预留敞口" width="105" align="right"><template #default="{ row }">{{ fmt(row.reserved_exposure) }}</template></el-table-column>
      <el-table-column label="持仓市值" width="105" align="right"><template #default="{ row }">{{ fmt(row.market_value) }}</template></el-table-column>
      <el-table-column label="总权益" width="105" align="right"><template #default="{ row }">{{ fmt(row.equity) }}</template></el-table-column>
      <el-table-column label="已实现盈亏" width="110" align="right"><template #default="{ row }"><span :class="Number(row.realized_pnl) >= 0 ? 'up' : 'down'">{{ fmt(row.realized_pnl) }}</span></template></el-table-column>
      <el-table-column label="浮动盈亏" width="105" align="right"><template #default="{ row }">{{ fmt(row.unrealized_pnl) }}</template></el-table-column>
      <el-table-column label="待成交买单" width="95" align="right"><template #default="{ row }">{{ row.pending_buy_orders || 0 }}</template></el-table-column>
      <el-table-column label="行情风险" width="105"><template #default="{ row }"><el-tag size="small" :type="row.stale_quote_count ? 'warning' : 'success'">{{ row.stale_quote_count }}个过期/缺失</el-tag></template></el-table-column>
    </el-table>
    <el-empty v-else description="配置操盘手法后将建立独立虚拟账户" :image-size="38" />
  </el-card>
</template>

<style scoped>
.card-title, .head-actions { display:flex; align-items:center; gap:12px; flex-wrap:wrap; }
.hint { color:var(--el-text-color-secondary); font-size:12px; }
.up { color:var(--el-color-danger); }
.down { color:var(--el-color-success); }
.method-config-card { min-width:0; }
</style>
