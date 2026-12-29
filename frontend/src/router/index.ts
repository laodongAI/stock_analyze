/** 视图路由：对应旧版 6 个 tab；hash 模式避免后端配置 history fallback。 */
import { createRouter, createWebHashHistory } from "vue-router";

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: "/", name: "home", component: () => import("@/views/HomeView.vue"), meta: { title: "预警中心" } },
    { path: "/detail", name: "detail", component: () => import("@/views/DetailView.vue"), meta: { title: "图表详情" } },
    { path: "/trade", name: "trade", component: () => import("@/views/TradeView.vue"), meta: { title: "交易下单" } },
    { path: "/risk", name: "risk", component: () => import("@/views/RiskTradingWorkbenchView.vue"), meta: { title: "可转债实时监控与风控工作台" } },
    { path: "/risk/exit", name: "risk_exit", component: () => import("@/views/RiskAdvisorView.vue"), meta: { title: "持仓退出与风险保护" } },
    { path: "/risk/admission", redirect: to => ({ path: "/risk", query: { tab: "admission", ...to.query } }), meta: { title: "准入与门禁实验" } },
    { path: "/positions", name: "positions", component: () => import("@/views/PositionsView.vue"), meta: { title: "资金持仓" } },
    { path: "/data-audit", name: "data_audit", component: () => import("@/views/DataAuditView.vue"), meta: { title: "数据审查" } },
    { path: "/em", name: "em", component: () => import("@/views/EmView.vue"), meta: { title: "持仓同步" } },
    { path: "/backtest", name: "backtest", component: () => import("@/views/BacktestView.vue"), meta: { title: "策略回测" } },
    { path: "/strategy-assets", name: "strategy_assets", component: () => import("@/views/StrategyAssetManagementView.vue"), meta: { title: "策略资产管理" } },
    { path: "/strategy-center", redirect: "/strategy-assets", meta: { title: "策略资产管理" } },
    { path: "/strategy-v2", redirect: "/strategy-runtime", meta: { title: "策略运行与复盘" } },
    { path: "/strategy-runtime", name: "strategy_runtime", component: () => import("@/views/StrategyV2WorkbenchView.vue"), meta: { title: "策略运行与复盘" } },
    { path: "/strategy-combinations", redirect: "/strategy-assets", meta: { title: "策略资产管理" } },
    { path: "/strategy-selection", redirect: "/strategy-assets", meta: { title: "选债策略已并入策略资产管理" } },
    { path: "/strategy-research", name: "strategy_research", component: () => import("@/views/StrategyResearchCenterView.vue"), meta: { title: "策略研究中心" } },
    { path: "/strategy/cb5m-shadow", name: "cb5m_shadow", component: () => import("@/views/CB5MShadowView.vue"), meta: { title: "CB5M Shadow 影子观测" } },
    { path: "/cb5m-shadow", redirect: "/strategy/cb5m-shadow", meta: { title: "CB5M Shadow 影子观测" } },
    { path: "/behavior", name: "behavior", component: () => import("@/views/BehaviorView.vue"), meta: { title: "波动规律研究" } },
    { path: "/strategy-regression", name: "strategy_regression", component: () => import("@/views/StrategyRegressionView.vue"), meta: { title: "历史策略回归" } },
    { path: "/paper-live", name: "paper_live", component: () => import("@/views/PaperLiveView.vue"), meta: { title: "实时模拟" } },
    { path: "/strategy-monitor", name: "strategy_sets", component: () => import("@/views/StrategySetMonitorView.vue"), meta: { title: "策略实时监控" } },
    { path: "/strength-scan", name: "strength_scan", component: () => import("@/views/StrengthScanView.vue"), meta: { title: "强势扫描" } },
    { path: "/strategy-loop", name: "strategy_loop", component: () => import("@/views/StrategyLoopView.vue"), meta: { title: "策略闭环" } },
    { path: "/ops", name: "ops", component: () => import("@/views/OpsView.vue"), meta: { title: "系统运维" } },
  ],
});

/** 构建产物更新后旧页面的懒加载 chunk 会 404（vite 每次构建清空 dist）。
 *  捕获这类动态 import 失败 → 整页跳转到目标路由，让浏览器重新拉取新版 index.html
 *  与新版 hash 资源，用户无感知完成升级。
 *  sessionStorage 防抖：同一目标 10 秒内只自动刷新一次，避免服务器真挂了时无限循环。 */
router.onError((error, to) => {
  const msg = String(error?.message || error);
  if (/Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module/i.test(msg)) {
    const KEY = "chunk_reload_ts";
    const last = Number(sessionStorage.getItem(KEY) || 0);
    if (Date.now() - last > 10000) {
      sessionStorage.setItem(KEY, String(Date.now()));
      window.location.hash = to.fullPath.replace(/^\//, "/");  // hash 路由：直接改 hash 触发整页重载
      window.location.reload();
    }
  }
});
