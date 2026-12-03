<script setup lang="ts">
import type { StrategyCatalogItem, StrategyVersionRecord, StrategyLifecycleEvent, StrategyEvidenceRecord, StrategyLifecycleAudit } from "@/api/strategyCatalog";

defineProps<{
  item: StrategyCatalogItem | null;
  versions?: StrategyVersionRecord[];
  events?: StrategyLifecycleEvent[];
  historyLoading?: boolean;
  historyError?: string;
  evidence?: StrategyEvidenceRecord[];
  audit?: StrategyLifecycleAudit | null;
}>();

function pretty(value: unknown): string {
  if (value == null) return "暂无参数";
  try { return JSON.stringify(value, null, 2); } catch { return String(value); }
}
function flatten(value: unknown, prefix = ""): Array<{ path: string; value: string; type: string }> {
  if (value === null || value === undefined) return [{ path: prefix || "值", value: "null", type: "空值" }];
  if (Array.isArray(value)) {
    if (!value.length) return [{ path: prefix || "值", value: "[]", type: "数组" }];
    return value.flatMap((entry, index) => flatten(entry, `${prefix}[${index}]`));
  }
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    if (!entries.length) return [{ path: prefix || "值", value: "{}", type: "对象" }];
    return entries.flatMap(([key, entry]) => flatten(entry, prefix ? `${prefix} / ${key}` : key));
  }
  return [{ path: prefix || "值", value: String(value), type: typeof value === "boolean" ? "布尔" : typeof value === "number" ? "数值" : "文本" }];
}
function eventStatus(value: string): string {
  return statusNames[value] || value || "未知";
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

      <h4>策略参数（结构化）</h4>
      <el-table v-if="flatten(item.parameters).length" :data="flatten(item.parameters)" size="small" max-height="260" row-key="path">
        <el-table-column prop="path" label="参数路径" min-width="180" />
        <el-table-column prop="value" label="参数值" min-width="160" show-overflow-tooltip />
        <el-table-column prop="type" label="类型" width="70" />
      </el-table>
      <el-collapse v-if="item.config && Object.keys(item.config).length" class="json-collapse">
        <el-collapse-item title="查看融合规则原始配置" name="config"><pre>{{ pretty(item.config) }}</pre></el-collapse-item>
      </el-collapse>
      <el-collapse v-if="item.execution && Object.keys(item.execution).length" class="json-collapse">
        <el-collapse-item title="查看执行配置" name="execution"><pre>{{ pretty(item.execution) }}</pre></el-collapse-item>
      </el-collapse>

      <template v-if="item.category === 'domain'">
        <el-divider />
        <div class="history-head"><h4>版本历史</h4><el-tag size="small" effect="plain">{{ versions?.length || 0 }} 个版本</el-tag></div>
        <el-alert v-if="historyError" type="warning" :closable="false" :title="history-error" />
        <el-skeleton v-else-if="history-loading" :rows="2" animated />
        <el-table v-else :data="versions || []" size="small" max-height="190" empty-text="暂无版本记录">
          <el-table-column prop="version" label="版本" width="65"><template #default="{ row }">v{{ row.version }}</template></el-table-column>
          <el-table-column label="生命周期" min-width="100"><template #default="{ row }">{{ eventStatus(row.lifecycle) }}</template></el-table-column>
          <el-table-column prop="created_at" label="创建时间" min-width="150" />
          <el-table-column prop="digest" label="内容摘要" min-width="140"><template #default="{ row }"><code>{{ row.digest?.slice(0, 12) }}…</code></template></el-table-column>
        </el-table>

        <div class="audit-status">
          <span>状态投影一致性</span>
          <el-tag v-if="audit?.consistent" type="success">一致</el-tag>
          <el-tag v-else-if="audit" type="danger">不一致</el-tag>
          <el-tag v-else type="info">未检查</el-tag>
          <small v-if="audit">事件 {{ audit.event_count }} 条 · 当前 {{ eventStatus(audit.projected_status) }}</small>
        </div>
        <el-alert v-if="audit && !audit.consistent" type="error" :closable="false"
          :title="(audit.errors || []).join('；')" />
        <h4>已登记审批证据</h4>
        <el-table :data="evidence || []" size="small" max-height="170" empty-text="暂无已登记的真实审批证据">
          <el-table-column prop="evidence_kind" label="证据类型" width="95" />
          <el-table-column prop="source_type" label="来源类型" min-width="105" />
          <el-table-column prop="source_id" label="来源 ID" min-width="110" />
          <el-table-column label="摘要" min-width="120"><template #default="{ row }"><code>{{ row.content_digest?.slice(0, 12) }}…</code></template></el-table-column>
          <el-table-column prop="status" label="状态" width="70" />
        </el-table>
        <h4>生命周期审计时间线</h4>
        <el-empty v-if="!history-loading && !(events || []).length" description="该版本暂无生命周期事件" :image-size="56" />
        <el-timeline v-else>
          <el-timeline-item v-for="(event, index) in events || []" :key="event.created_at + ':' + index"
            :timestamp="event.created_at" placement="top">
            <div class="event-title">{{ event.from_status ? eventStatus(event.from_status) + ' → ' : '' }}{{ eventStatus(event.to_status) }}</div>
            <div class="event-meta">操作人：{{ event.actor }} · {{ event.reason }}</div>
            <el-collapse v-if="event.evidence && Object.keys(event.evidence).length">
              <el-collapse-item title="查看审批/验证证据引用" :name="index"><pre>{{ pretty(event.evidence) }}</pre></el-collapse-item>
            </el-collapse>
          </el-timeline-item>
        </el-timeline>
      </template>
      <el-alert v-else type="info" :closable="false" title="旧研究/融合策略的版本与事件数据尚未迁移到统一领域仓库，因此此处不伪造统一版本历史。" />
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
pre { max-height:220px; overflow:auto; padding:10px; border-radius:6px; background:var(--el-fill-color-light); color:var(--el-text-color-regular); font-size:11px; line-height:1.55; white-space:pre-wrap; overflow-wrap:anywhere; }
.json-collapse { margin-top:8px; }
.audit-status { display:flex; align-items:center; gap:10px; margin:10px 0; font-size:12px; color:var(--el-text-color-secondary); }\n.audit-status small { margin-left:auto; }\n.history-head { display:flex; align-items:center; justify-content:space-between; }
.event-title { color:var(--el-text-color-primary); font-size:12px; font-weight:600; }
.event-meta { color:var(--el-text-color-secondary); font-size:11px; margin-top:4px; }
@media(max-width:600px) { .facts { grid-template-columns:1fr; } }
</style>
