<script setup lang="ts">
/** 应用外壳：左侧导航栏（查询→资金持仓动线）+ 顶部状态条（交易时段/GUI占用/数据新鲜度）+ 全局快捷键。 */
import { computed, onMounted, onUnmounted } from "vue";
import { useRoute, useRouter } from "vue-router";
import { usePrefsStore } from "@/stores/prefs";
import GuiMask from "@/components/GuiMask.vue";
import { useClientStore } from "@/stores/client";
import { useStatusStore } from "@/stores/status";
import { usePolling } from "@/composables/usePolling";

const route = useRoute();
const router = useRouter();
const prefs = usePrefsStore();
const client = useClientStore();
const status = useStatusStore();

// 导航按用户任务分组；路由和页面能力暂不删除，先收敛入口避免误删仍在使用的业务。
const primaryTabs = [
  { path: "/", label: "预警中心" },
  { path: "/detail", label: "图表详情" },
  { path: "/trade", label: "交易下单" },
  { path: "/em", label: "持仓同步" },
];
const strategyResearchTabs = [
  { path: "/backtest", label: "回测与复盘" },
  { path: "/strategy-research", label: "策略研究与实验" },
  { path: "/strength-scan", label: "盘中强势扫描" },
];
const strategyAdvancedResearchTabs = [
  { path: "/strategy-regression", label: "历史策略回归" },
  { path: "/behavior", label: "波动规律研究" },
];
const strategyConfigTabs = [
  { path: "/strategy-combinations", label: "策略组合与选债" },
  { path: "/strategy-v2", label: "策略系统 V2（新）" },
  { path: "/strategy-center", label: "策略目录" },
];
const strategyExecutionTabs = [
  { path: "/strategy-loop", label: "策略运行闭环" },
  { path: "/paper-live", label: "模拟交易" },
  { path: "/strategy-monitor", label: "策略集模拟监控（兼容）" },
];
const strategyTabs = [...strategyResearchTabs, ...strategyAdvancedResearchTabs, ...strategyConfigTabs, ...strategyExecutionTabs];
const systemTabs = [{ path: "/ops", label: "系统运维" }];
const tabs = [...primaryTabs, ...strategyTabs, ...systemTabs];
const activePath = computed(() => route.path);
const openMenus = computed(() => {
  const path = activePath.value;
  const opened: string[] = [];
  if ([...strategyResearchTabs, ...strategyAdvancedResearchTabs].some(item => item.path === path)) opened.push("strategy-workbench", "strategy-research-group");
  if (strategyAdvancedResearchTabs.some(item => item.path === path)) opened.push("strategy-workbench", "strategy-research-group", "strategy-advanced-research");
  if (strategyConfigTabs.some(item => item.path === path)) opened.push("strategy-workbench", "strategy-config-group");
  if (strategyExecutionTabs.some(item => item.path === path)) opened.push("strategy-workbench", "strategy-execution-group");
  if (path === "/positions" || path === "/data-audit") opened.push("query");
  if (systemTabs.some(item => item.path === path)) opened.push("system");
  return opened;
});

function switchTab(path: string) {
  if (path !== route.path) router.push(path);
}

function toggleDark() {
  // 注意：v-model 已更新 prefs.dark，这里只同步 <html> class（双重取反是切换失效根因）
  document.documentElement.classList.toggle("dark", prefs.dark);
}

// ---- 全局快捷键（UX 清单第 4 项）：数字 1-7 切换视图 ----
/** keydown 处理：输入控件聚焦时完全不劫持；带修饰键的组合让位给浏览器。 */
function onKeydown(e: KeyboardEvent) {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const t = e.target as HTMLElement | null;
  // 正在输入（input/textarea/select/可编辑区）或 Element Plus 弹层打开时不劫持按键
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT"
      || t.isContentEditable)) return;
  if (document.querySelector(".el-message-box__wrapper, .el-overlay")) return;
  const n = Number(e.key);
  if (Number.isInteger(n) && n >= 1 && n <= tabs.length) {
    e.preventDefault();
    switchTab(tabs[n - 1].path);
  }
}

// 全局状态条轮询：交易时段/GUI占用/新鲜度（纯内存端点，5 秒一轮足够跟手）
usePolling(() => status.refresh(), 5000).start();
// 客户端状态机轮询：修复此前只拉一次导致 GuiMask/相位徽章不刷新的问题
usePolling(() => client.pollStatus(), 5000).start();
status.refresh();

// 新鲜度秒数推进刻度：每秒一次让「N 秒前更新」文案与变色实时响应
let tickTimer: number | null = null;

onMounted(() => {
  window.addEventListener("keydown", onKeydown);
  tickTimer = window.setInterval(() => status.tick(), 1000);
});
onUnmounted(() => {
  window.removeEventListener("keydown", onKeydown);
  if (tickTimer !== null) window.clearInterval(tickTimer);
});
</script>

<template>
  <!-- 东财客户端同款动线（用户 2026-11-19）：左侧导航栏，查询分组下进资金持仓专页 -->
  <aside class="app-sidebar">
    <div class="brand">可转债预警系统</div>
    <el-menu :default-active="activePath" :default-openeds="openMenus" class="app-menu" @select="switchTab">
      <el-menu-item v-for="t in primaryTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
      <el-sub-menu index="strategy-workbench">
        <template #title>策略工作台</template>
        <el-sub-menu index="strategy-research-group">
          <template #title>研究与验证</template>
          <el-menu-item v-for="t in strategyResearchTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
          <el-sub-menu index="strategy-advanced-research">
            <template #title>更多研究工具</template>
            <el-menu-item v-for="t in strategyAdvancedResearchTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
          </el-sub-menu>
        </el-sub-menu>
        <el-sub-menu index="strategy-config-group">
          <template #title>策略配置</template>
          <el-menu-item v-for="t in strategyConfigTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
        </el-sub-menu>
        <el-sub-menu index="strategy-execution-group">
          <template #title>运行与监控</template>
          <el-menu-item v-for="t in strategyExecutionTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
        </el-sub-menu>
      </el-sub-menu>
      <el-sub-menu index="query">
        <template #title>账户与数据</template>
        <el-menu-item index="/positions">资金持仓</el-menu-item>
        <el-menu-item index="/data-audit">数据审查</el-menu-item>
      </el-sub-menu>
      <el-sub-menu index="system">
        <template #title>系统管理</template>
        <el-menu-item v-for="t in systemTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
      </el-sub-menu>
    </el-menu>
    <div class="sidebar-foot">
      <el-switch v-model="prefs.dark" inline-prompt active-text="深" inactive-text="浅"
                 @change="toggleDark" />
    </div>
  </aside>
  <div class="app-body">
    <header class="app-header">
      <!-- 全局状态条（UX 清单第 2 项）：交易时段徽章 / 客户端状态机 / GUI 占用 / 数据新鲜度 -->
      <el-tag :type="status.trading ? 'success' : 'info'" size="small" effect="dark">
        {{ status.trading ? "交易时段" : "非交易时段" }}
      </el-tag>
      <el-tag :type="client.phaseType" size="small" effect="dark">
        {{ client.phaseLabel }}
      </el-tag>
      <el-tag v-if="status.busy" type="warning" size="small" effect="dark">
        GUI 占用{{ status.owner ? "：" + status.owner : "" }}
      </el-tag>
      <span class="spacer" />
      <span class="freshness" :class="status.freshnessLevel"
            :title="status.error ? '最近轮询失败：' + status.error : '状态数据新鲜度'">
        {{ status.freshnessText }}
      </span>
    </header>
    <main class="app-main">
      <router-view />
    </main>
  </div>
  <GuiMask />
</template>
