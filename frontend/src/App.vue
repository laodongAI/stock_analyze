<script setup lang="ts">
/** 应用外壳：左侧导航栏（查询→资金持仓动线）+ 顶部状态条（交易时段/GUI占用/数据新鲜度）+ 全局快捷键。 */
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { usePrefsStore } from "@/stores/prefs";
import GuiMask from "@/components/GuiMask.vue";
import { useClientStore } from "@/stores/client";
import { useStatusStore } from "@/stores/status";
import { usePolling } from "@/composables/usePolling";
import "@/styles/risk-workbench.css";

const route = useRoute();
const navOpen=ref(false);
watch(()=>route.path,()=>{navOpen.value=false;});
watch(() => route.path, path => document.documentElement.classList.toggle("risk-workbench", path.startsWith("/risk")), { immediate: true });
const router = useRouter();
const prefs = usePrefsStore();
const client = useClientStore();
const status = useStatusStore();

// 导航以交易任务和策略生命周期为主线；旧路由继续保留，只收敛入口。
const primaryTabs = [
  { path: "/", label: "预警中心" },
  { path: "/detail", label: "行情图表" },
  { path: "/trade", label: "交易工作台" },
  { path: "/positions", label: "资金持仓" },
  { path: "/risk", label: "风控师" },
];
const combinationTab = { path: "/strategy-combinations", label: "套餐审批与运行（兼容）" };
const assetTabs = [
  { path: "/strategy-assets", label: "策略资产管理（三层）" },
];
const researchTabs = [
  { path: "/backtest", label: "回测与交易复盘" },
  { path: "/strategy-research", label: "实验对比" },
  { path: "/cb5m-shadow", label: "CB5M Shadow 影子观测" },
  { path: "/strategy-regression", label: "滚动回归验证" },
  { path: "/behavior", label: "市场行为研究" },
  { path: "/strength-scan", label: "盘中强势扫描" },
];
const executionTabs = [
  { path: "/paper-live", label: "模拟运行监控" },
  { path: "/strategy-loop", label: "运行闭环驾驶舱（兼容）" },
  { path: "/strategy-monitor", label: "旧策略集监控（兼容）" },
];
const accountTabs = [
  { path: "/em", label: "东方财富同步" },
  { path: "/data-audit", label: "数据质量审查" },
];
const systemTabs = [{ path: "/ops", label: "系统运维" }];
// 数字快捷键固定为七个高频工作区，不再随菜单项数量变化。
const shortcutTabs = [
  ...primaryTabs.slice(0, 4),
  assetTabs[0],
  executionTabs[0],
  researchTabs[0],
];
const activePath = computed(() => route.path);
const openMenus = computed(() => {
  const path = activePath.value;
  const opened: string[] = [];
  if (path.startsWith("/risk")) opened.push("risk-workspaces");
  if ([combinationTab, ...assetTabs, ...researchTabs, ...executionTabs].some(item => item.path === path)) {
    opened.push("strategy-workbench");
  }
  if (assetTabs.some(item => item.path === path)) opened.push("strategy-assets");
  if (researchTabs.some(item => item.path === path)) opened.push("strategy-research");
  if (executionTabs.some(item => item.path === path)) opened.push("strategy-execution");
  if (accountTabs.some(item => item.path === path)) opened.push("account-data");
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
  if (route.path.startsWith("/risk") || e.ctrlKey || e.metaKey || e.altKey) return;
  const t = e.target as HTMLElement | null;
  // 正在输入（input/textarea/select/可编辑区）或 Element Plus 弹层打开时不劫持按键
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT"
      || t.isContentEditable)) return;
  if (document.querySelector(".el-message-box__wrapper, .el-overlay")) return;
  const n = Number(e.key);
  // 数字 1-7 对应 shortcutTabs 里的七个高频工作区（导航分组重构后原 tabs 已不存在）
  if (Number.isInteger(n) && n >= 1 && n <= shortcutTabs.length) {
    e.preventDefault();
    switchTab(shortcutTabs[n - 1].path);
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
  <!-- 固定高频交易入口 + 按策略生命周期分组；兼容页面保留但降级为次级入口。 -->
  <template v-if="route.path.startsWith('/risk')">
    <button class="risk-nav" aria-label="工作台导航" :aria-expanded="navOpen" @click="navOpen=!navOpen">☰</button>
    <button v-if="navOpen" class="risk-backdrop" aria-label="关闭导航" @click="navOpen=false"/>
  </template>
  <aside class="app-sidebar" :class="{'risk-sidebar':route.path.startsWith('/risk'),expanded:navOpen}" @keydown.esc="navOpen=false">
    <div class="brand">可转债交易工作台</div>
    <div class="sidebar-caption">交易</div>
    <el-menu :default-active="activePath" :default-openeds="openMenus" class="app-menu" @select="switchTab">
      <el-menu-item v-for="t in primaryTabs.filter(item => item.path !== '/risk')" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
      <el-sub-menu index="risk-workspaces"><template #title>风控师工作区</template><el-menu-item index="/risk">退出与组合风控</el-menu-item><el-menu-item index="/risk/admission">准入与门禁实验</el-menu-item></el-sub-menu>
      <el-divider class="nav-divider" />
      <div class="sidebar-caption">策略生命周期</div>
      <el-sub-menu index="strategy-workbench">
        <template #title>策略工作台</template>
          <el-sub-menu index="strategy-assets">
          <template #title>资产与构建</template>
          <el-menu-item v-for="t in assetTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
        </el-sub-menu>
        <el-sub-menu index="strategy-research">
          <template #title>实验与验证</template>
          <el-menu-item v-for="t in researchTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
        </el-sub-menu>
        <el-sub-menu index="strategy-execution">
          <template #title>模拟执行</template>
          <el-menu-item v-for="t in executionTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
        </el-sub-menu>
      </el-sub-menu>
      <el-divider class="nav-divider" />
      <div class="sidebar-caption">账户与系统</div>
      <el-sub-menu index="account-data">
        <template #title>账户与数据</template>
        <el-menu-item v-for="t in accountTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
      </el-sub-menu>
      <el-sub-menu index="system">
        <template #title>系统管理</template>
        <el-menu-item v-for="t in systemTabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
      </el-sub-menu>
    </el-menu>
    <div class="sidebar-foot">
      <el-tooltip :content="route.path === '/risk' ? '数字对应持仓标签序号' : '快捷键 1–7：预警、行情、交易、持仓、策略组合、模拟运行、回测'">
        <span class="shortcut-hint">{{ route.path.startsWith("/risk") ? "切换持仓 ↑ ↓ / 1–9" : "快捷导航 1–7" }}</span>
      </el-tooltip>
      <el-switch v-model="prefs.dark" inline-prompt active-text="深" inactive-text="浅"
                 @change="toggleDark" />
    </div>
  </aside>
  <div class="app-body">
    <header v-if="!route.path.startsWith('/risk') || status.busy" class="app-header">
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
<style scoped>
.risk-nav,.risk-backdrop{display:none}
@media(max-width:1320px){
  .risk-nav{display:block;position:fixed;top:18px;left:13px;z-index:8;border:0;color:var(--el-text-color-primary);background:var(--el-bg-color);cursor:pointer;font-size:18px}
  .risk-backdrop{display:block;position:fixed;inset:0;z-index:10;background:#0006;border:0;}
  .risk-sidebar{display:none}
  .risk-sidebar.expanded{display:flex;position:fixed;inset:0 auto 0 0;z-index:11;}
}
</style>
