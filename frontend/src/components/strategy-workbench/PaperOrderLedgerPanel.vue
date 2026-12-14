<script setup lang="ts">
defineProps<{
  orders: any[];
  activeOrders: any[];
  eventRows: any[];
  orderTraceLoading: boolean;
  actionLoading: boolean;
  eventLabel: (type: string) => string;
}>();
defineEmits<{
  (event: "open-kline", code: string): void;
  (event: "trace", orderId: string): void;
  (event: "cancel-order", orderId: string): void;
}>();
</script>

<template>
  <section class="paper-ledger-panel">
    <el-card shadow="never" class="events-card">
      <template #header><div class="card-title"><b>自动策略委托账本</b><el-tag size="small">{{ activeOrders.length }} 笔待处理</el-tag></div></template>
      <el-table v-if="orders.length" :data="orders.slice(0, 30)" size="small" stripe>
        <el-table-column label="信号时间" min-width="145"><template #default="{ row }">{{ String(row.signal_at || "-").replace("T", " ").slice(0, 19) }}</template></el-table-column>
        <el-table-column label="代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="$emit('open-kline', row.code)">{{ row.code }}</el-button></template></el-table-column>
        <el-table-column label="方向" width="75"><template #default="{ row }">{{ row.side === "SELL" ? "卖出" : "买入" }}</template></el-table-column>
        <el-table-column label="委托数量" width="85" align="right"><template #default="{ row }">{{ row.requested_quantity }}</template></el-table-column>
        <el-table-column label="已成交" width="85" align="right"><template #default="{ row }">{{ row.filled_quantity || 0 }}</template></el-table-column>
        <el-table-column label="状态" width="90"><template #default="{ row }"><el-tag size="small" :type="row.status === 'filled' ? 'success' : (row.status === 'expired' || row.status === 'cancelled' ? 'info' : 'warning')">{{ row.status }}</el-tag></template></el-table-column>
        <el-table-column label="失效时间" min-width="145"><template #default="{ row }">{{ String(row.expires_at || "-").replace("T", " ").slice(0, 19) }}</template></el-table-column>
        <el-table-column label="操作" width="135">
          <template #default="{ row }">
            <el-button link type="primary" size="small" :loading="orderTraceLoading" @click="$emit('trace', row.order_id)">追踪</el-button>
            <el-button v-if="row.status === 'pending' || row.status === 'partial'" link type="danger" size="small"
              :disabled="actionLoading" @click="$emit('cancel-order', row.order_id)">撤单</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-empty v-else description="暂无自动策略委托" :image-size="48" />
    </el-card>

    <el-card shadow="never" class="events-card">
      <template #header><div class="card-title"><b>策略事件与决策证据</b><span class="hint">最近50条 · 信号、成交、退出与未成交原因</span></div></template>
      <el-table v-if="eventRows.length" :data="eventRows" size="small" stripe>
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="event-evidence">
              <b>策略决策证据</b>
              <div class="hint">策略 {{ row.payload?.strategy_id || row.strategy_id || "-" }} · 版本 {{ row.payload?.strategy_version || "-" }} · 数据模式 {{ row.payload?.decision?.behavior?.runtime?.data_mode || "shared_causal_runtime" }}</div>
              <pre>{{ JSON.stringify(row.payload?.decision?.behavior?.evidence || row.payload?.decision || row.payload || {}, null, 2) }}</pre>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="时间" min-width="145"><template #default="{ row }">{{ String(row.occurred_at || "-").replace("T", " ").slice(0, 19) }}</template></el-table-column>
        <el-table-column label="事件" width="100"><template #default="{ row }">
          <el-tag size="small" :type="row.event_type === 'exit' ? 'warning' : (row.event_type === 'no_fill' ? 'info' : 'primary')">{{ eventLabel(row.event_type) }}</el-tag>
        </template></el-table-column>
        <el-table-column label="代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="$emit('open-kline', row.code)">{{ row.code }}</el-button></template></el-table-column>
        <el-table-column label="价格" width="90" align="right"><template #default="{ row }">{{ row.price == null ? "-" : Number(row.price).toFixed(3) }}</template></el-table-column>
        <el-table-column prop="quantity" label="数量" width="75" align="right" />
        <el-table-column label="盈亏" width="95" align="right"><template #default="{ row }"><span :class="Number(row.pnl) >= 0 ? 'up' : 'down'">{{ row.pnl == null ? "-" : Number(row.pnl).toFixed(2) }}</span></template></el-table-column>
        <el-table-column prop="market_regime" label="市场环境" width="95" />
        <el-table-column prop="reason" label="原因/说明" min-width="220" show-overflow-tooltip />
      </el-table>
      <el-empty v-else description="暂无策略事件" :image-size="56" />
    </el-card>
  </section>
</template>

<style scoped>
.paper-ledger-panel { display:flex; flex-direction:column; gap:14px; }
.event-evidence { min-width:0; }
.event-evidence pre { max-height:320px; overflow:auto; padding:10px; border-radius:6px; background:var(--el-fill-color-light); white-space:pre-wrap; word-break:break-word; font-size:11px; }
.card-title { display:flex; align-items:center; justify-content:space-between; gap:10px; }
.hint { color:var(--el-text-color-secondary); font-size:12px; }
.up { color:var(--el-color-danger); }
.down { color:var(--el-color-success); }
</style>
