/** 全市场行情与当前选中转债（替代旧 bondsCache/currentBond 全局变量）。 */
import { defineStore } from "pinia";
import { apiGet } from "@/api/http";
import type { BondRow } from "@/api/types";

export const useMarketStore = defineStore("market", {
  state: () => ({
    bonds: [] as BondRow[],
    currentBond: "" as string,
    currentPeriod: "15" as string,
    loading: false,
  }),
  getters: {
    byCode: (s) => (code: string) => s.bonds.find((b) => b.code === code),
  },
  actions: {
    async loadBonds() {
      this.loading = true;
      try {
        const d = await apiGet<unknown>("/api/bonds");
        this.bonds = (Array.isArray(d) ? d : (d as { rows: BondRow[] }).rows) as BondRow[];
      } finally {
        this.loading = false;
      }
    },
    setCurrent(code: string, period?: string) {
      this.currentBond = code;
      if (period) this.currentPeriod = period;
    },
  },
});
