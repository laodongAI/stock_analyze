<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { displayTime, get15mEntryGate, type EntryGate15mDTO } from "@/api/risk";

const props = defineProps<{ gate?: EntryGate15mDTO; initialCode?: string }>();
const code = ref(props.initialCode || "");
watch(() => props.initialCode, value => { if (value && /^\d{6}$/.test(value)) code.value = value; });
const fetchedGate = ref<EntryGate15mDTO>();
const loading = ref(false);
const error = ref("");
const currentGate = computed(() => fetchedGate.value || props.gate);
async function inspect15m() {
  if (!/^[0-9]{6}$/.test(code.value)) {
    error.value = "请输入六位可转债代码";
    fetchedGate.value = undefined;
    return;
  }
  loading.value = true;
  error.value = "";
  try {
    fetchedGate.value = await get15mEntryGate(code.value);
  } catch (e) {
    fetchedGate.value = undefined;
    error.value = e instanceof Error ? e.message : "15m 证据读取失败";
  } finally {
    loading.value = false;
  }
}
const status = computed(() => currentGate.value?.data_status || "UNKNOWN");
const statusLabel = computed(() => status.value === "COMPLETE" ? "证据完整" :
  status.value === "PARTIAL" ? "证据不完整" : "未知");
const decisionLabel = computed(() => currentGate.value?.decision === "BLOCK" ? "阻断" :
  currentGate.value?.decision === "ALLOW" ? "仅表示数据评估通过" : "未知 / 未授权");
</script>

<template>
  <section class="risk-card" aria-label="15分钟买入准入闸门卡">
    <header>
      <div><h3>15m 买入准入闸门</h3><small>完成 Bar、指标、正股联动与账户风险证据</small></div>
      <el-tag type="warning">{{ statusLabel }}</el-tag>
    </header>
    <div class="lookup">
      <el-input v-model="code" maxlength="6" placeholder="输入六位可转债代码" @keyup.enter="inspect15m" />
      <el-button type="primary" :loading="loading" @click="inspect15m">读取 15m 证据</el-button>
    </div>
    <el-alert v-if="error" type="warning" :closable="false" :title="error" />
    <el-alert v-if="!currentGate" type="info" :closable="false"
      title="输入可转债代码后读取已结束 15m K 线与指标；未核验的供应商时间契约、正股映射和独立风险证据仍按 UNKNOWN 处理。" />
    <template v-else>
      <div class="summary">
        <b>{{ decisionLabel }}</b>
        <span>评估时间 {{ displayTime(currentGate.as_of) }}</span>
        <span>规则版本 {{ currentGate.rule_version || "未接入" }}</span>
      </div>
      <div class="facts">
        <span>Bar 时间：{{ displayTime(currentGate.bar_timestamp) }}</span>
        <span>时间语义：{{ currentGate.time_semantics || "未知" }}</span>
        <span>数据源：{{ currentGate.provider || "未知" }}</span>
        <span>批次：{{ currentGate.source_batch_id || "未知" }}</span>
        <span>新鲜度：{{ currentGate.freshness_status || "未知" }}</span>
      </div>
      <div v-if="Object.keys(currentGate.ohlcv).length" class="data-group">
        <b>15m OHLCV</b><span v-for="(value, key) in currentGate.ohlcv" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <div v-if="Object.keys(currentGate.indicators).length" class="data-group">
        <b>技术指标</b><span v-for="(value, key) in currentGate.indicators" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <div v-if="Object.keys(currentGate.market_context).length" class="data-group">
        <b>市场环境</b><span v-for="(value, key) in currentGate.market_context" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <div v-if="Object.keys(currentGate.bond_risk).length" class="data-group">
        <b>转债风险</b><span v-for="(value, key) in currentGate.bond_risk" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <div v-if="Object.keys(currentGate.account_risk).length" class="data-group">
        <b>账户风险</b><span v-for="(value, key) in currentGate.account_risk" :key="key">{{ key }}：{{ value ?? "未知" }}</span>
      </div>
      <p v-if="currentGate.evidence_ids.length" class="evidence">证据 ID：{{ currentGate.evidence_ids.join("、") }}</p>
      <el-alert type="warning" :closable="false"
        :title="'当前未形成可用准入结论：' + (currentGate.reason_codes.join('、') || '证据缺失') + '。'" />
      <div v-if="currentGate.missing_fields.length" class="missing">
        <b>缺失证据</b>
        <el-tag v-for="field in currentGate.missing_fields" :key="field" size="small" type="info">{{ field }}</el-tag>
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
.lookup{display:flex;gap:8px;margin:10px 0;max-width:520px;}
.lookup :deep(.el-input){max-width:240px;}
.summary{display:flex;flex-wrap:wrap;gap:8px 16px;margin:9px 0;font-size:12px;}
.facts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px 12px;margin:8px 0;font-size:12px;}
.missing{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:9px;}
.data-group{display:flex;flex-wrap:wrap;gap:5px 12px;margin:8px 0;font-size:12px;}
.data-group b{width:100%;color:var(--el-text-color-primary);}
.evidence{font-size:11px;color:var(--el-text-color-secondary);}
.missing b{font-size:12px;margin-right:5px;}
footer{display:block;margin-top:9px;}
</style>
