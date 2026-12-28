<script setup lang="ts">
import { computed } from "vue";
import { displayTime, type EntryGate15mDTO } from "@/api/risk";

const props = defineProps<{ gate?: EntryGate15mDTO }>();
const status = computed(() => props.gate?.data_status || "UNKNOWN");
const statusLabel = computed(() => status.value === "COMPLETE" ? "证据完整" :
  status.value === "PARTIAL" ? "证据不完整" : "未知");
const decisionLabel = computed(() => props.gate?.decision === "BLOCK" ? "阻断" :
  props.gate?.decision === "ALLOW" ? "仅表示数据评估通过" : "未知 / 未授权");
</script>

<template>
  <section class="risk-card" aria-label="15分钟买入准入闸门卡">
    <header>
      <div><h3>15m 买入准入闸门</h3><small>完成 Bar、指标、正股联动与账户风险证据</small></div>
      <el-tag type="warning">{{ statusLabel }}</el-tag>
    </header>
    <el-alert v-if="!gate" type="info" :closable="false"
      title="15m 闸门数据不可用，按 UNKNOWN 处理；不提供买入准入。" />
    <template v-else>
      <div class="summary">
        <b>{{ decisionLabel }}</b>
        <span>评估时间 {{ displayTime(gate.as_of) }}</span>
        <span>规则版本 {{ gate.rule_version || "未接入" }}</span>
      </div>
      <div class="facts">
        <span>Bar 时间：{{ displayTime(gate.bar_timestamp) }}</span>
        <span>时间语义：{{ gate.time_semantics || "未知" }}</span>
        <span>数据源：{{ gate.provider || "未知" }}</span>
        <span>批次：{{ gate.source_batch_id || "未知" }}</span>
        <span>新鲜度：{{ gate.freshness_status || "未知" }}</span>
      </div>
      <div v-if="Object.keys(gate.ohlcv).length" class="data-group">
        <b>15m OHLCV</b><span v-for="(value, key) in gate.ohlcv" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <div v-if="Object.keys(gate.indicators).length" class="data-group">
        <b>技术指标</b><span v-for="(value, key) in gate.indicators" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <div v-if="Object.keys(gate.market_context).length" class="data-group">
        <b>市场环境</b><span v-for="(value, key) in gate.market_context" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <div v-if="Object.keys(gate.bond_risk).length" class="data-group">
        <b>转债风险</b><span v-for="(value, key) in gate.bond_risk" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <div v-if="Object.keys(gate.account_risk).length" class="data-group">
        <b>账户风险</b><span v-for="(value, key) in gate.account_risk" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <p v-if="gate.evidence_ids.length" class="evidence">证据 ID：{{ gate.evidence_ids.join("、") }}</p>
      <el-alert type="warning" :closable="false"
        :title="'当前未形成可用准入结论：' + (gate.reason_codes.join('、') || '证据缺失') + '。'" />
      <div v-if="gate.missing_fields.length" class="missing">
        <b>缺失证据</b>
        <el-tag v-for="field in gate.missing_fields" :key="field" size="small" type="info">{{ field }}</el-tag>
      </div>
    </template>
    <footer>本卡只读展示 15m 评估契约，不发放交易授权、不调用买入或下单接口。</footer>
  </section>
</template>

<style scoped>
.risk-card{min-width:0;border:1px solid var(--el-border-color);border-radius:8px;padding:12px;background:var(--el-bg-color);}
header{display:flex;align-items:center;justify-content:space-between;gap:10px;}
h3{margin:0;font-size:14px;color:var(--el-text-color-primary);}
header small,.summary span,footer{color:var(--el-text-color-secondary);font-size:11px;}
.summary{display:flex;flex-wrap:wrap;gap:8px 16px;margin:9px 0;font-size:12px;}
.facts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px 12px;margin:8px 0;font-size:12px;}
.missing{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:9px;}
.data-group{display:flex;flex-wrap:wrap;gap:5px 12px;margin:8px 0;font-size:12px;}
.data-group b{width:100%;color:var(--el-text-color-primary);}
.evidence{font-size:11px;color:var(--el-text-color-secondary);}
.missing b{font-size:12px;margin-right:5px;}
footer{display:block;margin-top:9px;}
</style>
