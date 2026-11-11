<script setup lang="ts">
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";
import { usePrefsStore } from "@/stores/prefs";
import GuiMask from "@/components/GuiMask.vue";
import { useClientStore } from "@/stores/client";

const route = useRoute();
const router = useRouter();
const prefs = usePrefsStore();
const client = useClientStore();

const tabs = [
  { path: "/", label: "预警中心" },
  { path: "/detail", label: "图表详情" },
  { path: "/trade", label: "交易下单" },
  { path: "/em", label: "持仓同步" },
  { path: "/backtest", label: "策略回测" },
  { path: "/ops", label: "系统运维" },
];
const activePath = computed(() => route.path);

function switchTab(path: string) {
  if (path !== route.path) router.push(path);
}

function toggleDark() {
  // 注意：v-model 已更新 prefs.dark，这里只同步 <html> class（双重取反是切换失效根因）
  document.documentElement.classList.toggle("dark", prefs.dark);
}

client.pollStatus();
</script>

<template>
  <header class="app-header">
    <span class="brand">可转债预警系统</span>
    <el-menu mode="horizontal" :default-active="activePath" :ellipsis="false"
             style="flex:1; border-bottom:none" @select="switchTab">
      <el-menu-item v-for="t in tabs" :key="t.path" :index="t.path">{{ t.label }}</el-menu-item>
    </el-menu>
    <!-- 全局状态条：客户端状态机 + 交易时段（常驻可见） -->
    <el-tag :type="client.phaseType" size="small" effect="dark">
      {{ client.phaseLabel }}
    </el-tag>
    <el-switch v-model="prefs.dark" inline-prompt active-text="深" inactive-text="浅"
               @change="toggleDark" />
  </header>
  <main class="app-main">
    <router-view />
  </main>
  <GuiMask />
</template>
