<script setup lang="ts">
/** 系统运维（旧 ops tab）：服务卡片启停 + 预警历史 + 日志查看。 */
import { onMounted, ref } from "vue";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import { usePolling } from "@/composables/usePolling";

interface Service { name: string; label: string; running: boolean; detail: string }
const services = ref<Service[]>([]);
const alerts = ref<{ time: string; code: string; kind: string; detail: string }[]>([]);
const alertsAvailable = ref(false);
interface Feed { name: string; ok: boolean; latency_ms: number;
                 detail: string; stale_seconds: number | null }
const feeds = ref<Feed[]>([]);
const pinging = ref(false);

async function pingFeeds() {
  pinging.value = true;
  try {
    const d = await apiGet<{ feeds: Feed[] }>("/api/ops/datafeeds");
    feeds.value = d.feeds;
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  pinging.value = false;
}

async function loadAll() {
  try {
    const ov = await apiGet<{ services: Service[] }>("/api/ops/overview");
    services.value = ov.services || [];
  } catch { /* 静默 */ }
  try {
    const a = await apiGet<{ items: typeof alerts.value; available: boolean }>("/api/ops/alerts?limit=100");
    alerts.value = a.items || [];
    alertsAvailable.value = a.available;
  } catch { /* 静默 */ }
}

async function toggle(name: string, action: "start" | "stop" | "restart") {
  await apiPost(`/api/ops/service/${name}/${action}`);
  loadAll();
}

const logText = ref("");
const logName = ref("app");

async function viewLog(name: string) {
  logName.value = name;
  try {
    const d = await apiGet<{ content?: string; lines?: string[] }>(`/api/ops/logs/${name}?lines=100`);
    logText.value = (d.lines || []).join("\n") || d.content || "";
  } catch (e) {
    logText.value = (e as Error).message;
  }
}

onMounted(() => {
  loadAll();
  viewLog("app");
  pingFeeds();
  usePolling(loadAll, 10000).start();
});
</script>

<template>
  <el-row :gutter="12">
    <el-col :span="8" v-for="s in services" :key="s.name">
      <el-card shadow="never">
        <div style="display:flex; justify-content:space-between; align-items:center">
          <b>{{ s.label }}</b>
          <el-tag :type="s.running ? 'success' : 'danger'" size="small">{{ s.running ? "运行中" : "已停止" }}</el-tag>
        </div>
        <div class="hint">{{ s.detail }}</div>
        <div style="margin-top:8px">
          <el-button size="small" :disabled="s.running" @click="toggle(s.name, 'start')">启动</el-button>
          <el-button size="small" :disabled="!s.running" @click="toggle(s.name, 'stop')">停止</el-button>
          <el-button size="small" @click="toggle(s.name, 'restart')">重启</el-button>
        </div>
      </el-card>
    </el-col>
  </el-row>

  <h3>数据采集接口健康</h3>
  <el-alert type="info" :closable="false" style="margin-bottom:6px"
            title="对东财快照/比价表/指数分钟做真实探活（3秒超时）；缓存新鲜度为本地沉淀兜底能力的度量" />
  <el-button size="small" :loading="pinging" style="margin-bottom:8px" @click="pingFeeds">
    立即测试
  </el-button>
  <el-table :data="feeds" size="small" empty-text="点击「立即测试」探测采集接口">
    <el-table-column prop="name" label="数据源" min-width="180" />
    <el-table-column label="状态" width="90">
      <template #default="{ row }">
        <el-tag :type="row.ok ? 'success' : 'danger'" size="small">{{ row.ok ? "正常" : "失败" }}</el-tag>
      </template>
    </el-table-column>
    <el-table-column label="延迟" width="100">
      <template #default="{ row }">{{ row.latency_ms }} ms</template>
    </el-table-column>
    <el-table-column label="缓存年龄" width="100">
      <template #default="{ row }">
        {{ row.stale_seconds != null ? Math.round(row.stale_seconds) + "s" : "-" }}
      </template>
    </el-table-column>
    <el-table-column prop="detail" label="错误详情" show-overflow-tooltip />
  </el-table>

  <h3>预警历史（MongoDB 归档）</h3>
  <el-table :data="alerts" size="small" max-height="300" v-if="alertsAvailable">
    <el-table-column prop="time" label="时间" width="160" />
    <el-table-column prop="code" label="代码" width="80" />
    <el-table-column prop="kind" label="类型" width="120" />
    <el-table-column prop="detail" label="详情" show-overflow-tooltip />
  </el-table>
  <el-alert v-else type="info" :closable="false" title="MongoDB 未运行：预警归档暂不可用（不影响实时预警）" />

  <h3>服务日志（{{ logName }}）</h3>
  <el-select v-model="logName" size="small" style="width:150px; margin-bottom:6px" @change="viewLog(logName)">
    <el-option v-for="n in ['app', 'redis', 'mongodb']" :key="n" :value="n" :label="n" />
  </el-select>
  <pre class="logbox">{{ logText || "（空）" }}</pre>
</template>

<style scoped>
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.logbox { background: var(--el-fill-color-light); padding: 10px; border-radius: 6px;
  font-size: 11px; max-height: 300px; overflow: auto; white-space: pre-wrap; }
h3 { margin: 14px 0 6px; }
</style>
