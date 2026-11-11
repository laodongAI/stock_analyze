/** 视图路由：对应旧版 6 个 tab；hash 模式避免后端配置 history fallback。 */
import { createRouter, createWebHashHistory } from "vue-router";

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: "/", name: "home", component: () => import("@/views/HomeView.vue"), meta: { title: "预警中心" } },
    { path: "/detail", name: "detail", component: () => import("@/views/DetailView.vue"), meta: { title: "图表详情" } },
    { path: "/trade", name: "trade", component: () => import("@/views/TradeView.vue"), meta: { title: "交易下单" } },
    { path: "/em", name: "em", component: () => import("@/views/EmView.vue"), meta: { title: "持仓同步" } },
    { path: "/backtest", name: "backtest", component: () => import("@/views/BacktestView.vue"), meta: { title: "策略回测" } },
    { path: "/ops", name: "ops", component: () => import("@/views/OpsView.vue"), meta: { title: "系统运维" } },
  ],
});
