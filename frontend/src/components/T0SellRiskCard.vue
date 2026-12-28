<script setup lang="ts">
import { computed } from "vue";
import { amount, displayTime, type T0SellRiskDTO } from "@/api/risk";

const props = defineProps<{ card?: T0SellRiskDTO }>();
const status = computed(() => props.card?.data_status || "UNKNOWN");
const statusLabel = computed(() => status.value === "COMPLETE" ? "证据完整" :
  status.value === "PARTIAL" ? "证据不完整" : "未知");
const statusType = computed(() => status.value === "COMPLETE" ? "success" :
  status.value === "PARTIAL" ? "warning" : "info");
</script>

<template>
  <section class="risk-card" aria-label="T+0 卖出风险卡">
    <header>
      <div><h3>T+0 卖出风险</h3><small>只读持仓、盘口与退出保护证据</small></div>
      <el-tag :type="statusType">{{ statusLabel }}</el-tag>
    </header>
    <el-alert v-if="!card" type="info" :closable="false"
      title="卖出风险接口暂不可用，状态按 UNKNOWN 处理；请勿据此判断可卖数量或保护状态。" />
    <template v-else>
      <p class="meta">快照 {{ displayTime(card.as_of) }} · {{ card.ledger_type }} · 账户 {{ card.account_id }}</p>
      <el-alert v-if="card.data_status !== 'COMPLETE'" type="warning" :closable="false"
        :title="'存在未核验字段：' + (card.reason_codes.join('、') || '未知原因') + '。不推断可卖或止损有效。'" />
      <div v-if="card.positions.length" class="positions">
        <article v-for="position in card.positions" :key="position.code" class="position">
          <div class="position-head"><b>{{ position.code }}</b><span>持仓 {{ amount(position.quantity, 0) }}</span></div>
          <div class="facts">
            <span>可用 {{ amount(position.available_quantity, 0) }}</span>
            <span>冻结 {{ amount(position.frozen_quantity, 0) }}</span>
            <span>成本 {{ amount(position.cost_price) }}</span>
            <span>现价 {{ amount(position.mark_price) }}</span>
            <span>买一 {{ amount(position.best_bid, 3) }}</span>
            <span>卖一 {{ amount(position.best_ask, 3) }}</span>
            <span>浮盈亏 {{ amount(position.unrealized_pnl_amount) }}</span>
            <span>盈亏率 {{ amount(position.unrealized_pnl_pct) }}%</span>
            <span>止损价 {{ amount(position.stop_price, 3) }}</span>
            <span>止损距离 {{ amount(position.stop_distance_pct) }}%</span>
            <span>正股 {{ position.underlying_code || "未知" }}</span>
            <span>行业 {{ position.industry || "未知" }}</span>
            <span>映射 {{ position.mapping_status }}</span>
            <span>ST {{ position.st_status }} / 退市 {{ position.delist_risk_status }}</span>
            <span>流动性 {{ position.liquidity_status }}</span>
            <span>买一量 {{ amount(position.best_bid_size, 0) }}</span>
            <span>卖一量 {{ amount(position.best_ask_size, 0) }}</span>
            <span>可成交额 {{ amount(position.available_notional) }}</span>
          </div>
          <small>行情采集时间 {{ displayTime(position.quote_ts) }}（{{ position.quote_time_semantics }}） · 交易状态 {{ position.trading_status || "未知" }} · 赎回状态 {{ position.redemption_status || "未知" }}</small>
          <small>赎回线索来源 {{ position.redemption_source || "无记录" }} · 采集时间 {{ displayTime(position.redemption_observed_at) }}；须核对正式公告。</small>
          <small v-if="position.reason_codes.length" class="warning">{{ position.reason_codes.join("、") }}</small>
        </article>
      </div>
      <el-empty v-else :image-size="48" description="当前快照无持仓记录" />
    </template>
    <footer>本卡只展示风险证据，不发出卖出指令、不调用委托接口、不自动卖出。</footer>
  </section>
</template>

<style scoped>
.risk-card{min-width:0;border:1px solid var(--el-border-color);border-radius:8px;padding:12px;background:var(--el-bg-color);}
header,.position-head{display:flex;align-items:center;justify-content:space-between;gap:10px;}
h3{margin:0;font-size:14px;color:var(--el-text-color-primary);}
header small,.meta,.position small,footer{color:var(--el-text-color-secondary);font-size:11px;}
.meta{margin:8px 0;}
.positions{display:grid;gap:8px;}
.position{padding:9px;border-radius:6px;background:var(--el-fill-color-light);}
.facts{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:5px 10px;margin:7px 0;font-size:12px;}
.warning{color:var(--el-color-warning);}
footer{display:block;margin-top:9px;}
@media(max-width:760px){.facts{grid-template-columns:repeat(2,minmax(0,1fr));}}
</style>
