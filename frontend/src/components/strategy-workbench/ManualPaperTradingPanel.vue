<script setup lang="ts">
import RiskTrial from "@/components/RiskTrial.vue";
import ConvertibleBondSelector from "@/components/ConvertibleBondSelector.vue";
import { formatPaperNumber as fmt } from "@/utils/paperFormat";

defineProps<{
  manualAccounts: any[];
  manualOrders: any[];
  manualFills: any[];
  bondOptions: any[];
  manualForm: any;
  manualRiskEstimate: any;
  actionLoading: boolean;
}>();
const emit = defineEmits<{
  (event: "create-account"): void;
  (event: "match-orders"): void;
  (event: "submit-order"): void;
  (event: "cancel-order", orderId: string): void;
  (event: "open-kline", code: string): void;
  (event: "code-change", code: string): void;
}>();
function onBondSelect(row: { code: string } | null): void {
  emit("code-change", row?.code || "");
}
</script>

<template>
  <section class="manual-paper-panel">
    <el-card shadow="never" class="manual-accounts">
      <template #header>
        <div class="card-title">
          <b>手动模拟账户</b>
          <div class="head-actions">
            <span class="hint">独立于策略自动模拟账本 · 不连接真实券商</span>
            <el-button size="small" type="primary" :loading="actionLoading" @click="$emit('create-account')">新建虚拟账户</el-button>
          </div>
        </div>
      </template>
      <div v-if="manualAccounts.length" class="account-grid">
        <div v-for="a in manualAccounts" :key="a.account_id" class="account-item">
          <div class="account-name">{{ a.account_name }}</div>
          <div class="account-equity">{{ fmt(a.equity) }} <span>总权益</span></div>
          <div class="account-stats">
            <span>可用资金 {{ fmt(a.available_cash) }}</span>
            <span>持仓市值 {{ fmt(a.market_value) }}</span>
            <span>浮动盈亏 <b :class="Number(a.unrealized_pnl) >= 0 ? 'up' : 'down'">{{ fmt(a.unrealized_pnl) }}</b></span>
            <span>已实现盈亏 {{ fmt(a.realized_pnl) }}</span>
          </div>
          <div v-if="a.positions?.length" class="account-positions">
            <div v-for="p in a.positions" :key="p.code">
              <b>{{ p.code }}</b><span>{{ p.quantity }}张</span>
              <span>成本 {{ fmt(p.average_cost,3) }}</span>
              <span>估值 {{ fmt(p.last_price,3) }}</span>
              <el-tag size="small" :type="p.quote_stale ? 'warning' : 'success'">{{ p.quote_stale ? "行情过期/沿用旧价" : "本地行情" }}</el-tag>
            </div>
          </div>
        </div>
      </div>
      <el-empty v-else description="尚未创建手动模拟账户；创建后可独立记录手动交易资金和持仓" :image-size="48" />
      <div class="hint account-note">持仓市值优先使用本地最新1分钟Bar收盘价（缺失时回退15分钟Bar）；超过30分钟未更新会标记行情过期，不把旧价格伪装成实时行情。</div>
    </el-card>

    <el-card shadow="never" class="manual-trading-card">
      <template #header>
        <div class="card-title">
          <b>手动模拟交易</b>
          <div class="head-actions">
            <span class="hint">限价委托 · 交易时段自动按15分钟Bar撮合 · 最大参与率5%</span>
            <el-button size="small" :loading="actionLoading" @click="$emit('match-orders')">撮合待处理委托</el-button>
          </div>
        </div>
      </template>
      <el-form :model="manualForm" inline label-width="72px" class="manual-order-form">
        <el-form-item label="模拟账户">
          <el-select v-model="manualForm.account_id" placeholder="选择账户" style="width:190px">
            <el-option v-for="a in manualAccounts" :key="a.account_id" :label="a.account_name" :value="a.account_id" />
          </el-select>
        </el-form-item>
        <el-form-item label="转债">
          <ConvertibleBondSelector v-model="manualForm.code" mode="single" :options="bondOptions" placeholder="搜索转债名称或代码"
            style="width:240px" @select="onBondSelect" />
        </el-form-item>
        <el-form-item label="方向">
          <el-radio-group v-model="manualForm.side" size="small">
            <el-radio-button value="BUY">买入</el-radio-button>
            <el-radio-button value="SELL">卖出</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item label="限价"><el-input-number v-model="manualForm.limit_price" :min="0.01" :precision="3" :step="0.001" /></el-form-item>
        <el-form-item v-if="manualForm.side === 'BUY'" label="止损价">
          <el-input-number v-model="manualForm.stop_price" :min="0.01" :max="Math.max(0.01, manualForm.limit_price - 0.001)" :precision="3" :step="0.001" />
        </el-form-item>
        <el-form-item label="数量"><el-input-number v-model="manualForm.quantity" :min="10" :step="10" :precision="0" /></el-form-item>
        <el-form-item label="交易理由">
          <el-input v-model="manualForm.reason" maxlength="240" placeholder="可选：超跌反弹/止损/结构破位" style="width:220px" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="actionLoading" :disabled="!manualAccounts.length || !manualForm.code" @click="$emit('submit-order')">提交模拟委托</el-button>
        </el-form-item>
      </el-form>
      <div v-if="manualForm.side === 'BUY'" class="manual-risk-preview" :class="{ 'risk-over': manualRiskEstimate && !manualRiskEstimate.within }">
        <template v-if="manualRiskEstimate">
          预计单笔风险 {{ fmt(manualRiskEstimate.amount) }} 元（{{ (manualRiskEstimate.pct * 100).toFixed(2) }}%），
          账户2%风险预算 {{ fmt(manualRiskEstimate.budget) }} 元
          <b>{{ manualRiskEstimate.within ? "粗估未超限，未扣在途与持仓占用" : "超过风险上限" }}</b>
        </template>
        <span v-else>请填写低于买入限价的止损价，系统按止损价差、双边费用和滑点估算单笔风险</span>
      </div>
      <RiskTrial v-if="manualForm.side === 'BUY'" :account-id="manualForm.account_id" :intent="manualForm"
        :revision="JSON.stringify([manualOrders, manualAccounts])" />
      <div class="hint manual-note">提交时记录当前时间；自动模拟引擎在交易时段每15秒读取本地行情数据库撮合，亦可手动触发。成交Bar必须晚于委托信号时间。买单冻结资金，卖单冻结可卖持仓；部分成交会继续等待后续Bar。买入成交后自动建立保护止损；后续本地分钟Bar触及止损价时按成交量上限模拟卖出，跳空低开按开盘价并计入不利滑点。若本地行情或成交量口径不可信，止损会保持触发待执行并显示告警，不伪造成交。</div>
      <el-table v-if="manualOrders.length" :data="manualOrders.slice(0,30)" size="small" stripe>
        <el-table-column prop="created_at" label="创建时间" min-width="145" />
        <el-table-column label="代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="$emit('open-kline', row.code)">{{ row.code }}</el-button></template></el-table-column>
        <el-table-column label="方向" width="70"><template #default="{ row }">{{ row.side === "BUY" ? "买入" : "卖出" }}</template></el-table-column>
        <el-table-column label="限价" width="85" align="right"><template #default="{ row }">{{ fmt(row.limit_price,3) }}</template></el-table-column>
        <el-table-column label="止损价" width="85" align="right"><template #default="{ row }">{{ row.stop_price == null ? "-" : fmt(row.stop_price,3) }}</template></el-table-column>
        <el-table-column label="风险" width="95" align="right"><template #default="{ row }">{{ row.risk_amount == null ? "-" : fmt(row.risk_amount) }}</template></el-table-column>
        <el-table-column label="止损执行" width="115"><template #default="{ row }">
          <el-tag v-if="row.stop_status === 'filled'" size="small" type="success">已止损</el-tag>
          <el-tag v-else-if="row.stop_status === 'triggered'" size="small" type="danger">触发待执行</el-tag>
          <el-tag v-else-if="row.stop_status === 'active'" size="small" type="warning">保护中</el-tag>
          <span v-else class="hint">{{ row.stop_status === 'waiting_buy_fill' ? '待买入成交' : '-' }}</span>
        </template></el-table-column>
        <el-table-column label="委托/成交" width="110" align="right"><template #default="{ row }">{{ row.requested_quantity }} / {{ row.filled_quantity }}</template></el-table-column>
        <el-table-column label="状态" width="90"><template #default="{ row }"><el-tag size="small" :type="row.status === 'filled' ? 'success' : row.status === 'cancelled' || row.status === 'expired' ? 'info' : 'warning'">{{ row.status }}</el-tag></template></el-table-column>
        <el-table-column label="操作" width="80"><template #default="{ row }"><el-button v-if="['pending','partial'].includes(row.status)" size="small" type="danger" link @click="$emit('cancel-order', row.order_id)">撤单</el-button><span v-else class="hint">-</span></template></el-table-column>
      </el-table>
      <el-empty v-else description="暂无手动模拟委托" :image-size="42" />
      <el-divider content-position="left">成交回报</el-divider>
      <el-table v-if="manualFills.length" :data="manualFills.slice(0,30)" size="small" stripe>
        <el-table-column label="成交时间" min-width="145"><template #default="{ row }">{{ String(row.bar_at || "-").replace("T"," ").slice(0,19) }}</template></el-table-column>
        <el-table-column label="代码" width="100"><template #default="{ row }"><el-button link type="primary" @click="$emit('open-kline', row.code)">{{ row.code }}</el-button></template></el-table-column>
        <el-table-column label="方向" width="70"><template #default="{ row }">{{ row.stop_loss ? "止损卖出" : row.side === "BUY" ? "买入" : "卖出" }}</template></el-table-column>
        <el-table-column label="成交价" width="85" align="right"><template #default="{ row }">{{ fmt(row.price,3) }}</template></el-table-column>
        <el-table-column prop="quantity" label="数量" width="80" align="right" />
        <el-table-column label="费用" width="85" align="right"><template #default="{ row }">{{ fmt(row.fee) }}</template></el-table-column>
        <el-table-column label="滑点" width="80" align="right"><template #default="{ row }">{{ (Number(row.slippage || 0) * 100).toFixed(3) }}%</template></el-table-column>
      </el-table>
      <el-empty v-else description="暂无成交回报" :image-size="36" />
    </el-card>
  </section>
</template>

<style scoped>
.manual-paper-panel { display:flex; flex-direction:column; gap:14px; }
.manual-accounts,.manual-trading-card { width:100%; }
.account-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,1fr)); gap:12px; }
.account-item { border:1px solid var(--el-border-color-lighter); border-radius:8px; padding:12px; min-width:0; }
.account-name { font-weight:600; margin-bottom:8px; }
.account-equity { font-size:22px; font-weight:700; margin-bottom:10px; }
.account-equity span { color:var(--el-text-color-secondary); font-size:12px; font-weight:400; }
.account-stats { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; font-size:12px; }
.account-positions { display:flex; flex-direction:column; gap:6px; margin-top:10px; }
.account-positions > div { display:flex; align-items:center; gap:10px; flex-wrap:wrap; font-size:12px; }
.account-note,.manual-note { margin-top:10px; line-height:1.6; }
.manual-risk-preview { padding:10px 12px; margin:8px 0; border-radius:6px; background:var(--el-fill-color-light); font-size:13px; }
.manual-risk-preview.risk-over { background:var(--el-color-danger-light-9); color:var(--el-color-danger); }
.up { color:var(--el-color-danger); }
.down { color:var(--el-color-success); }
.hint { color:var(--el-text-color-secondary); font-size:12px; }
.card-title,.head-actions { display:flex; align-items:center; justify-content:space-between; gap:10px; }
@media(max-width:760px) { .account-stats { grid-template-columns:1fr; } .card-title,.head-actions { align-items:flex-start; flex-wrap:wrap; } }
</style>
