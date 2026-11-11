/** 客户端中心状态机（替代 client.js 轮询 + 全局 clientData）。 */
import { defineStore } from "pinia";
import { apiGet, apiPost } from "@/api/http";
import type { ClientStatus } from "@/api/types";

const PHASE_LABELS: Record<string, string> = {
  closed: "客户端未启动",
  booting: "客户端启动中",
  quote_ready: "行情就绪",
  trade_pane: "交易面板开",
  login_required: "交易未登录",
  verify_required: "需人工验证",
  trade_ready: "交易就绪",
  unknown: "状态未知",
};

export const useClientStore = defineStore("client", {
  state: () => ({
    status: null as ClientStatus | null,
    lastError: "" as string,
  }),
  getters: {
    phaseLabel(s): string {
      return s.status ? PHASE_LABELS[s.status.phase] || s.status.phase : "未连接";
    },
    phaseType(s): "success" | "warning" | "danger" | "info" {
      const p = s.status?.phase;
      if (p === "trade_ready") return "success";
      if (p === "verify_required" || p === "login_required") return "warning";
      if (p === "closed" || p === "unknown") return "info";
      return "primary" as never;
    },
  },
  actions: {
    async pollStatus() {
      try {
        this.status = await apiGet<ClientStatus>("/api/client/status");
        this.lastError = "";
      } catch (e) {
        this.lastError = (e as Error).message;
      }
    },
    async action(name: "launch" | "open-trade" | "login-trade" | "dismiss-popups") {
      return apiPost(`/api/client/${name}`);
    },
    async hotkey(keys: string) {
      return apiPost("/api/client/hotkey", { keys });
    },
  },
});
