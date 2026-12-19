<script setup lang="ts">
/** 数据审查（查询→数据审查，用户 2026-11-20）：系统所有抓取数据的覆盖审计
 *  （交易日×应有券数对照矩阵）+ 缺口日列表 + 一键后台回补（逐券限速单飞）。 */
import { computed, onMounted, onUnmounted, ref } from "vue";
import { ElMessage, ElMessageBox } from "element-plus";
import { apiGet, apiPost } from "@/api/http";
import { usePolling } from "@/composables/usePolling";

interface Cat {
  key: string; name: string;
  asset?: string; period?: string; universe?: string;
  codes?: number; days?: number; first?: string | null; last?: string | null;
  completeness: number | null; covered_days?: number; expected_per_day?: number;
  gap_dates?: string[]; gap_detail?: { date: string; covered: number; expected: number }[];
  backfillable: boolean; updated_at?: string | null;
}
const audit = ref<{ categories: Cat[]; audited_at: string; trading_today: boolean } | null>(null);
const loading = ref(false);
interface AnnouncementStatus {
  bonds_tracked: number; transport_complete_bonds: number;
  semantic_complete_bonds: number; bonds_with_errors: number;
  last_success_at: string | null; review_queue: Record<string, number>;
  live_buy_gate: string;
}
const announcementStatus = ref<AnnouncementStatus | null>(null);
const announcementItems = ref<{ bond_code: string; notice_date: string | null;
  title: string; article_url: string | null; event_type: string | null }[]>([]);
async function loadAnnouncements() {
  try {
    announcementStatus.value = await apiGet<AnnouncementStatus>("/api/data/announcements/status");
    const queue = await apiGet<{ items: typeof announcementItems.value }>(
      "/api/data/announcements/review-queue?limit=8");
    announcementItems.value = queue.items || [];
  } catch { /* 新版本后端未部署公告采集器时不影响数据审查 */ }
}
const httpLogEnabled = ref(false);
const httpLogBodyLimit = ref(524288);
const httpLogSaving = ref(false);

async function loadHttpLogging() {
  try {
    const state = await apiGet<{ enabled: boolean; body_limit_bytes: number }>("/api/ops/http-logging");
    httpLogEnabled.value = Boolean(state.enabled);
    httpLogBodyLimit.value = Number(state.body_limit_bytes ?? 524288);
  } catch { /* 旧版本后端未部署该运维接口时不影响数据审查 */ }
}

async function toggleHttpLogging(enabled: boolean) {
  httpLogSaving.value = true;
  try {
    const state = await apiPost<{ enabled: boolean }>("/api/ops/http-logging", { enabled });
    httpLogEnabled.value = Boolean(state.enabled);
    ElMessage.success(enabled ? "已开启 HTTP 请求/响应详细日志" : "已关闭 HTTP 请求/响应详细日志");
  } catch (e) {
    httpLogEnabled.value = !enabled;
    ElMessage.error("更新采集日志开关失败：" + (e as Error).message);
  } finally {
    httpLogSaving.value = false;
  }
}

const job = ref<{ running: boolean; key: string | null; done: number; total: number;
                   ok: number; fail: number; current: string; errors: string[];
                   started_at: string | null; finished_at: string | null;
                   waiting?: string } | null>(null);

let disposed = false;
onUnmounted(() => { disposed = true; });

async function loadAudit() {
  if (disposed || loading.value) return;
  loading.value = true;
  try {
    audit.value = await apiGet("/api/data/audit");
  } catch (e) {
    if (!disposed) ElMessage.error((e as Error).message);
  }
  if (disposed) return;
  loading.value = false;
  void loadAnnouncements();
}

async function loadJob() {
  try { job.value = await apiGet("/api/data/backfill/status"); }
  catch { /* 服务不可达静默 */ }
}

async function startBackfill(c: Cat) {
  const gaps = c.gap_dates?.length ?? 0;
  if (!(await ElMessageBox.confirm(
      `对「${c.name}」启动缺口回补？共 ${gaps} 个缺口日，逐券限速抓取（约每券 0.3 秒），` +
      "后台运行可随时停止。", "回补确认", { type: "warning" })
      .then(() => true).catch(() => false))) return;
  try {
    const d = await apiPost<{ ok?: boolean; msg?: string; gaps?: number }>(
      "/api/data/backfill", { key: c.key });
    ElMessage.success(d.msg || "回补已启动");
    loadJob();
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
}

async function stopJob() {
  try {
    await apiPost("/api/data/backfill/stop", {});
    ElMessage.success("已请求停止（当前券完成后退出）");
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
}

const progress = computed(() =>
  job.value && job.value.total ? Math.round((job.value.done / job.value.total) * 100) : 0);

onMounted(() => {
  loadAudit();
  loadJob();
  loadHttpLogging();
  usePolling(() => { loadJob(); }, 2000).start();
  usePolling(() => { if (!job.value?.running) loadAudit(); }, 10000).start();
});
</script>

<template>
  <div class="view-fill">
    <div style="display:flex; align-items:center; gap:10px; margin-bottom:10px">
      <h3 style="margin:0">数据审查</h3>
      <span class="hint">审计时间 {{ audit?.audited_at || "-" }}
        · 今日{{ audit?.trading_today ? "是" : "非" }}交易日
        · 缺口判定：当日覆盖 &lt; 80% 应有券数</span>
      <el-button size="small" @click="loadAudit" :loading="loading">重新审计</el-button>
      <span style="margin-left:auto; display:flex; align-items:center; gap:8px">
        <el-tooltip content="开启后记录数据请求最终 URL、请求头（敏感字段脱敏）、响应状态/耗时/响应头和响应体。默认关闭，避免高频 K 线日志占满磁盘。">
          <span class="hint">HTTP 采集诊断日志</span>
        </el-tooltip>
        <el-switch :model-value="httpLogEnabled" :loading="httpLogSaving"
                   active-text="开启" inactive-text="关闭"
                   @change="toggleHttpLogging" />
        <span class="hint">响应体上限 {{ Math.round(httpLogBodyLimit / 1024) }} KB</span>
      </span>
    </div>

    <el-card v-if="announcementStatus" shadow="never" style="margin-bottom:12px">
      <div style="display:flex; gap:18px; flex-wrap:wrap; align-items:center">
        <b>发行人公告采集</b>
        <span>已跟踪 {{ announcementStatus.bonds_tracked }} 只</span>
        <span>传输完整 {{ announcementStatus.transport_complete_bonds }} 只</span>
        <span>语义完整 {{ announcementStatus.semantic_complete_bonds }} 只</span>
        <span>采集异常 {{ announcementStatus.bonds_with_errors }} 只</span>
        <span class="hint">最近成功 {{ announcementStatus.last_success_at || "-" }}</span>
        <el-tag type="warning" size="small">实盘买入门禁仍为 fail-closed</el-tag>
      </div>
      <el-table v-if="announcementItems.length" :data="announcementItems" size="small"
                style="margin-top:10px">
        <el-table-column prop="bond_code" label="转债" width="90" />
        <el-table-column prop="notice_date" label="公告日期" width="110" />
        <el-table-column prop="title" label="公告标题" min-width="280" />
        <el-table-column prop="event_type" label="候选类别" width="150" />
        <el-table-column label="原文" width="80">
          <template #default="{ row }">
            <a v-if="row.article_url" :href="row.article_url" target="_blank" rel="noopener">查看</a>
            <span v-else>-</span>
          </template>
        </el-table-column>
      </el-table>
      <div v-else class="hint" style="margin-top:8px">暂无待人工复核的公告候选</div>
    </el-card>

    <!-- 回补任务进度条 -->
    <el-card v-if="job && (job.running || job.finished_at)" shadow="never"
             style="margin-bottom:12px">
      <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap">
        <b>{{ job.running ? "回补进行中" : "上次回补" }}</b>
        <el-tag size="small">{{ job.key }}</el-tag>
        <el-progress :percentage="job.running ? progress : 100" style="flex:1; min-width:200px" />
        <span class="hint">{{ job.done }}/{{ job.total }} 成功 {{ job.ok }} 失败 {{ job.fail }}</span>
        <span v-if="job.running" class="hint">当前 {{ job.current }}</span>
        <el-tag v-if="job.running && job.waiting" type="warning" size="small">{{ job.waiting }}</el-tag>
        <el-button v-if="job.running" size="small" type="danger" plain @click="stopJob">停止</el-button>
      </div>
      <div v-if="job.errors?.length" class="err" style="margin-top:6px">
        失败示例：{{ job.errors.slice(0, 3).join("；") }}
      </div>
    </el-card>

    <el-card shadow="never">
      <el-table :data="audit?.categories || []" size="small">
        <el-table-column prop="name" label="数据类别" min-width="150" />
        <el-table-column label="对象数" width="80">
          <template #default="{ row }">{{ row.codes ?? "-" }}</template>
        </el-table-column>
        <el-table-column label="覆盖天数" width="90">
          <template #default="{ row }">
            <span v-if="row.days != null">{{ row.covered_days ?? row.days }}/{{ row.days }}</span>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column label="数据范围" min-width="170">
          <template #default="{ row }">
            <span v-if="row.first">{{ row.first }} ~ {{ (row.last || "").slice(0, 10) }}</span>
            <span v-else-if="row.updated_at">{{ row.updated_at }}</span>
            <span v-else-if="row.last">{{ row.last }}</span>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column label="完整度" width="150">
          <template #default="{ row }">
            <template v-if="row.completeness != null">
              <el-progress :percentage="Math.round(row.completeness * 100)" :stroke-width="8"
                           :status="row.completeness >= 0.95 ? 'success' : row.completeness >= 0.8 ? '' : 'exception'" />
            </template>
            <span v-else class="hint">状态类</span>
          </template>
        </el-table-column>
        <el-table-column label="缺口日" min-width="160">
          <template #default="{ row }">
            <span v-if="row.gap_dates?.length">
              {{ row.gap_dates.length }} 天：{{ row.gap_dates.slice(0, 5).join("、") }}
              <span v-if="row.gap_dates.length > 5">…</span>
            </span>
            <span v-else class="hint">无</span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="130" fixed="right">
          <template #default="{ row }">
            <el-button v-if="row.backfillable && row.gap_dates?.length" size="small"
                       type="primary" plain @click="startBackfill(row)">补充数据</el-button>
            <span v-else-if="row.backfillable" class="hint">完整</span>
            <span v-else class="hint">自动同步</span>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<style scoped>
.hint { color: var(--el-text-color-secondary); font-size: 12px; }
.err { color: var(--el-color-danger); font-size: 12px; }
</style>
