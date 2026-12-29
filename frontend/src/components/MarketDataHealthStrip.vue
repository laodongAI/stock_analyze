<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { ApiError } from "@/api/http";
import { getMarketDataHealth, type MarketHealthComponent, type MarketHealthSnapshot } from "@/api/risk";

const snapshot = ref<MarketHealthSnapshot>();
const error = ref("");
const loading = ref(false);
let timer: ReturnType<typeof setInterval> | undefined;
let sequence = 0;

const statusText: Record<string, string> = {
  HEALTHY: "正常", DEGRADED: "降级", FAILED: "故障", UNKNOWN: "未知",
};
const statusType = (status: string) =>
  status === "HEALTHY" ? "success" : status === "FAILED" ? "danger" :
    status === "DEGRADED" ? "warning" : "info";
const components = computed(() => snapshot.value?.components ?? []);
const marketTick = computed(() => components.value.find(x => x.component_id === "market_tick"));
const coverageText = computed(() => "未提供：当前健康接口没有全市场逐券覆盖统计");
const barText = (item: MarketHealthComponent) =>
  item.last_bar_timestamp ? item.last_bar_timestamp : "未知（同步落库时间不等于交易所 Bar 时间）";
const ageText = (item: MarketHealthComponent) => item.freshness_age_ms == null
  ? "未知" : item.freshness_age_ms < 60000
    ? Math.floor(item.freshness_age_ms / 1000) + " 秒"
    : Math.floor(item.freshness_age_ms / 60000) + " 分钟";
async function refresh() {
  const id = ++sequence;
  loading.value = true;
  try {
    snapshot.value = await getMarketDataHealth();
    if (id === sequence) error.value = "";
  } catch (e) {
    if (id !== sequence) return;
    error.value = e instanceof ApiError
      ? `行情健康接口读取失败（HTTP ${e.status}）：${e.message}`
      : e instanceof Error ? e.message : "行情健康接口读取失败";
  } finally {
    if (id === sequence) loading.value = false;
  }
}
onMounted(() => {
  void refresh();
  timer = setInterval(() => { if (!loading.value) void refresh(); }, 10000);
});
onUnmounted(() => { sequence++; if (timer) clearInterval(timer); });
</script>

<template>
  <section class="market-health" aria-label="全市场行情数据健康">
    <header class="health-heading">
      <div><b>行情覆盖与数据健康</b><small>MARKET DATA HEALTH · 10s STATUS REFRESH</small></div>
      <div class="health-actions">
        <el-tag :type="statusType(snapshot?.overall_status || 'UNKNOWN')">
          {{ statusText[snapshot?.overall_status || 'UNKNOWN'] }}
        </el-tag>
        <el-button size="small" text :loading="loading" @click="refresh">刷新</el-button>
      </div>
    </header>
    <el-alert v-if="error" type="warning" :closable="false" :title="error" />
    <div class="health-grid">
      <article>
        <span>全市场逐券覆盖率</span><b>UNKNOWN</b><small>{{ coverageText }}</small>
      </article>
      <article>
        <span>最新交易所 Bar 时间</span><b>UNKNOWN</b><small>market_tick.ts 是本地同步落库时间，不是交易所事件时间。</small>
      </article>
      <article>
        <span>同步线程状态</span>
        <b>{{ marketTick ? statusText[marketTick.status] : "未知" }}</b>
        <small>{{ marketTick?.reason_codes?.join(" · ") || "尚无健康证据" }}</small>
      </article>
      <article>
        <span>最近同步落库时间</span>
        <b class="time">{{ marketTick?.last_success_at || "未知" }}</b>
        <small>距最近落库 {{ marketTick ? ageText(marketTick) : "未知" }}</small>
      </article>
    </div>
    <div class="component-list">
      <div v-for="item in components" :key="item.component_id" class="component-row">
        <span>{{ item.display_name }}</span>
        <el-tag size="small" :type="statusType(item.status)">{{ statusText[item.status] }}</el-tag>
        <small>来源 {{ item.active_source || item.provider_id || "未知" }}</small>
        <small>尝试 {{ item.last_attempt_at || "未记录" }}</small>
        <small>Bar {{ barText(item) }}</small>
        <small>连续失败 {{ item.consecutive_failures }}</small>
      </div>
    </div>
    <p class="health-note">当前只展示后端已提供的健康证据。没有逐券覆盖率、正股映射完整率或交易所 Bar 时间时，一律显示 UNKNOWN，不推断为健康。</p>
  </section>
</template>

<style scoped>
.market-health{margin:10px 0;padding:12px;border:1px solid var(--el-border-color);border-radius:7px;background:var(--el-bg-color)}
.health-heading,.health-actions{display:flex;align-items:center;justify-content:space-between;gap:10px}
.health-heading>div:first-child{display:flex;flex-direction:column;gap:3px}.health-heading b{font-size:12px;color:var(--el-text-color-primary)}
.health-heading small{font-size:9px;letter-spacing:.1em;color:var(--el-text-color-secondary)}
.health-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin:10px 0}
.health-grid article{min-width:0;display:flex;flex-direction:column;gap:4px;padding:9px;border:1px solid var(--el-border-color);border-radius:5px;background:var(--el-fill-color-light)}
.health-grid span{font-size:10px;color:var(--el-text-color-secondary)}.health-grid b{font-size:15px;color:var(--el-text-color-primary)}
.health-grid b.time{font-size:10px;overflow-wrap:anywhere}.health-grid small,.health-note{font-size:9px;line-height:1.5;color:var(--el-text-color-secondary)}
.component-list{display:flex;flex-direction:column;gap:5px}.component-row{display:grid;grid-template-columns:minmax(120px,1.2fr) auto minmax(100px,1fr) minmax(100px,1fr) minmax(100px,1fr) auto;align-items:center;gap:8px;padding:6px 8px;border-top:1px solid var(--el-border-color)}
.component-row>span{font-size:10px;color:var(--el-text-color-primary)}.component-row>small{font-size:9px;color:var(--el-text-color-secondary);overflow-wrap:anywhere}
.health-note{margin:8px 0 0}
@media(max-width:900px){.health-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.component-row{grid-template-columns:1fr auto;}.component-row small{grid-column:1/-1}}
</style>
