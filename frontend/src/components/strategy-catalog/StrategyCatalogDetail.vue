<script setup lang="ts">
import type { StrategyCatalogItem } from "@/api/strategyCatalog";
defineProps<{ item: StrategyCatalogItem | null; }>();
function pretty(value: unknown): string {
  if (value == null) return "暂无参数";
  try { return JSON.stringify(value, null, 2); } catch { return String(value); }
}
const typeNames: Record<string, string> = {
  selection: "选股策略", trading: "交易策略", combination: "组合策略",
  event: "事件研究", trade: "交易策略",
};
const statusNames: Record<string, string> = {
  draft: "草稿", research: "研究中", backtest_validated: "回测验证",
  paper_validating: "模拟验证", pending_approval: "待审批",
  approved: "已批准", disabled: "已停用",
};
</script>

<template>
  <el-card shadow="never" class="detail-card">
    <template #header>
      <div class="detail-header">
        <div><div class="eyebrow">策略详情</div><strong>{{ item?.name || "选择一个策略查看详情" }}</strong></div>
        <el-tag v-if="item" type="info" effect="plain">只读</el-tag>
      </div>
    </template>
    <el-empty v-if="!item" description="从左侧列表选择策略" :image-size="72" />
    <template v-else>
      <p class="description">{{ item.description || "暂无描述" }}</p>
      <div class="facts">
        <div><span>策略 ID</span><code>{{ item.strategy_id }}</code></div>
        <div><span>版本</span><b>v{{ item.version }}</b></div>
        <div><span>类型</span><b>{{ typeNames[item.strategy_type] || item.strategy_type }}</b></div>
        <div><span>来源</span><b>{{ item.category === "fusion" ? "融合策略" : item.category === "domain" ? "领域模型" : "研究策略" }}</b></div>
        <div><span>周期</span><b>{{ item.timeframe || "未指定" }}</b></div>
        <div><span>生命周期</span><b>{{ statusNames[item.lifecycle_status || ""] || item.lifecycle_status || "未标记" }}</b></div>
        <div><span>定义</span><b>{{ item.immutable ? "不可变版本" : "未声明" }}</b></div>
        <div><span>执行器</span><b>{{ item.source || "未指定" }}</b></div>
      </div>
      <el-divider />
      <h4>能力边界</h4>
      <div class="capabilities">
        <el-tag :type="item.capabilities?.backtest ? 'success' : 'info'">历史回测：{{ item.capabilities?.backtest ? "支持" : "不支持" }}</el-tag>
        <el-tag :type="item.capabilities?.event_study ? 'success' : 'info'">事件研究：{{ item.capabilities?.event_study ? "支持" : "不支持" }}</el-tag>
        <el-tag :type="item.capabilities?.paper ? 'success' : 'info'">模拟交易：{{ item.capabilities?.paper ? "支持" : "不支持" }}</el-tag>
      </div>
      <template v-if="item.evidence"><h4>证据说明</h4><p class="description">{{ item.evidence }}</p></template>
      <h4>策略参数</h4>
      <pre>{{ pretty(item.parameters) }}</pre>
      <template v-if="item.config && Object.keys(item.config).length">
        <h4>融合规则配置</h4><pre>{{ pretty(item.config) }}</pre>
      </template>
      <template v-if="item.execution && Object.keys(item.execution).length">
        <h4>执行配置</h4><pre>{{ pretty(item.execution) }}</pre>
      </template>
    </template>
  </el-card>
</template>

<style scoped>
.detail-card { height:100%; min-width:0; }
.detail-header { display:flex; align-items:center; justify-content:space-between; gap:12px; }
.eyebrow { color:var(--el-text-color-secondary); font-size:12px; margin-bottom:4px; }
.description { color:var(--el-text-color-regular); font-size:13px; line-height:1.65; white-space:pre-wrap; }
.facts { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
.facts > div { min-width:0; display:flex; flex-direction:column; gap:4px; }
.facts span { color:var(--el-text-color-secondary); font-size:12px; }
.facts b,.facts code { overflow-wrap:anywhere; font-size:12px; }
.capabilities { display:flex; flex-wrap:wrap; gap:8px; }
h4 { font-size:13px; margin:16px 0 8px; color:var(--el-text-color-primary); }
pre { max-height:280px; overflow:auto; padding:12px; border-radius:6px; background:var(--el-fill-color-light);
  color:var(--el-text-color-regular); font-size:11px; line-height:1.55; white-space:pre-wrap; overflow-wrap:anywhere; }
@media(max-width:600px) { .facts { grid-template-columns:1fr; } }
</style>
