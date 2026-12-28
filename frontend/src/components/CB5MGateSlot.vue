<script setup lang="ts">
import { onMounted, ref } from "vue";
import { fetchCB5MGate, fetchCB5MProviderStatus, type CB5MGateResponse, type CB5MProviderStatusResponse } from "@/api/cb5mShadow";

const gate = ref<CB5MGateResponse>();
const provider = ref<CB5MProviderStatusResponse>();
const error = ref("");
const loading = ref(false);
const switches = [
  { label: "特征评估接线", value: false },
  { label: "实盘信号", value: false },
  { label: "执行授权", value: false },
  { label: "委托提交", value: false },
];
async function refresh() {
  loading.value = true;
  error.value = "";
  const results = await Promise.allSettled([fetchCB5MGate(), fetchCB5MProviderStatus()]);
  if (results[0].status === "fulfilled") gate.value = results[0].value;
  if (results[1].status === "fulfilled") provider.value = results[1].value;
  const failures = results.filter(item => item.status === "rejected");
  if (failures.length) error.value = "部分 CB5M 只读状态接口不可用；缺失数据按未知处理。";
  loading.value = false;
}
function status(value?: string) { return value || "UNKNOWN"; }
onMounted(() => { void refresh(); });
</script>

<template>
  <section class="cb5m-gate-slot" aria-label="CB5M 风控门禁只读槽位">
    <div class="slot-head">
      <div><strong>CB5M 风控门禁</strong><small>Shadow only · 服务端状态只读</small></div>
      <el-button size="small" text :loading="loading" @click="refresh">刷新</el-button>
    </div>
    <el-alert type="warning" :closable="false" show-icon
      title="本区域只展示影子证据，不发放买入或卖出授权，不调用交易接口。" />
    <div class="side-grid">
      <article>
        <div class="side-title"><b>15m 买入准入</b><el-tag type="danger">未授权</el-tag></div>
        <p>信号评估：{{ provider?.provider?.live_scan_status || "NOT_WIRED" }}</p>
        <p>Provider：{{ status(provider?.provider?.status) }}</p>
        <small>个券趋势、15m 指标、持仓集中度及账户风险尚未形成可用的买入准入证据。</small>
      </article>
      <article>
        <div class="side-title"><b>T+0 快捷卖出</b><el-tag type="danger">未授权</el-tag></div>
        <p>风险数据：{{ gate?.overall_status || "UNKNOWN" }}</p>
        <p>执行状态：{{ provider?.execution_authorized === true ? "需复核" : "关闭" }}</p>
        <small>持仓可卖数量、盘口深度、报价新鲜度及卖出保护条件未由本槽位核验。</small>
      </article>
    </div>
    <div class="pool-status-grid">
      <div><span>正股联动核心池</span><el-tag :type="gate?.pools?.LINKAGE_CORE?.status === 'PASS' ? 'success' : 'warning'">{{ status(gate?.pools?.LINKAGE_CORE?.status) }}</el-tag></div>
      <div><span>高弹性博弈池</span><el-tag :type="gate?.pools?.SPECULATIVE_GAMBLE?.status === 'PASS' ? 'success' : 'warning'">{{ status(gate?.pools?.SPECULATIVE_GAMBLE?.status) }}</el-tag></div>
    </div>
    <div class="switch-grid">
      <div v-for="item in switches" :key="item.label">
        <span>{{ item.label }}</span><el-tag type="danger">{{ item.value ? "开启" : "关闭" }}</el-tag>
      </div>
    </div>
    <p v-if="error" class="error">{{ error }}</p>
  </section>
</template>

<style scoped>
.cb5m-gate-slot{margin:12px 0;padding:14px;border:1px solid var(--el-border-color);border-radius:8px;background:var(--el-bg-color);}
.slot-head,.side-title{display:flex;align-items:center;justify-content:space-between;gap:10px;}
.slot-head{margin-bottom:10px;}
.slot-head strong{font-size:15px;color:var(--el-text-color-primary);}
.slot-head small{display:block;color:var(--el-text-color-secondary);font-size:11px;}
.side-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:10px;}
.side-grid article{min-width:0;padding:12px;border:1px solid var(--el-border-color-lighter);border-radius:6px;}
.side-title b{color:var(--el-text-color-primary);}
.side-grid p{margin:7px 0;font-size:12px;}
.side-grid small{color:var(--el-text-color-secondary);line-height:1.5;}
.pool-status-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin-top:10px;}
.pool-status-grid>div{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px;border:1px solid var(--el-border-color-lighter);border-radius:5px;font-size:11px;}
.switch-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:10px;}
.switch-grid>div{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:8px;background:var(--el-fill-color-light);border-radius:5px;font-size:11px;}
.error{color:var(--el-color-danger);font-size:12px;}
@media(max-width:760px){.side-grid,.pool-status-grid{grid-template-columns:1fr;}.switch-grid{grid-template-columns:repeat(2,minmax(0,1fr));}}
</style>
