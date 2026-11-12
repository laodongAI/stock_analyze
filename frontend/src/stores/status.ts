/** 全局状态条数据源（UX 清单第 2 项）：交易时段徽章 / GUI 占用提示 / 数据新鲜度。
 *  轮询 /api/trade/status（纯内存读取，毫秒级）：
 *  - trading：当前是否交易时段（后端交易日历判定，含节假日）；
 *  - busy/owner：客户端 GUI 是否被自动化占用（与 GuiMask 遮罩同源）；
 *  - lastOkAt：最近一次轮询成功时刻，驱动「N 秒前更新」新鲜度（>60s 黄、>300s 红）。 */
import { defineStore } from "pinia";
import { apiGet } from "@/api/http";
import type { TradeStatus } from "@/api/types";

export const useStatusStore = defineStore("status", {
  state: () => ({
    trading: false,            // 是否处于交易时段（后端 store.is_trading_time 判定）
    busy: false,               // GUI 是否被自动化操作占用（下单/同步执行中）
    owner: null as string | null, // 占用来源（如 "下单 118062"），用于提示文案
    lastOkAt: 0,               // 最近一次成功轮询的本地时间戳（毫秒），0 表示从未成功
    now: Date.now(),           // 当前时间刻度：由 App.vue 每秒 tick 推进，驱动新鲜度响应式刷新
    error: "",                 // 最近一次轮询失败原因（空串=正常）
  }),
  getters: {
    /** 新鲜度等级（对应 global.css 的 .freshness 三态样式）：
     *  空=60 秒内正常；warn=超 60 秒变黄；stale=超 300 秒或从未成功变红。 */
    freshnessLevel(s): "" | "warn" | "stale" {
      if (!s.lastOkAt) return "stale";
      const age = (s.now - s.lastOkAt) / 1000;
      if (age >= 300) return "stale";
      if (age >= 60) return "warn";
      return "";
    },
    /** 新鲜度展示文案：「刚刚更新 / N 秒前更新 / N 分钟前更新 / 无数据」。 */
    freshnessText(s): string {
      if (!s.lastOkAt) return "无数据";
      const age = Math.max(0, Math.round((s.now - s.lastOkAt) / 1000));
      if (age < 60) return `刚刚更新`;
      if (age < 3600) return `${Math.round(age / 60)} 分钟前更新`;
      return `${Math.round(age / 3600)} 小时前更新`;
    },
  },
  actions: {
    /** 拉取一次全局状态；成功刷新 lastOkAt，失败记录原因（失败不影响新鲜度计时——
     *  计时基于「成功时刻」，持续失败会让新鲜度自然变红）。 */
    async refresh() {
      try {
        const d = await apiGet<TradeStatus>("/api/trade/status");
        this.trading = !!d.trading;
        this.busy = !!d.busy;
        this.owner = d.owner ?? null;
        this.lastOkAt = Date.now();
        this.error = "";
      } catch (e) {
        this.error = (e as Error).message;
      }
    },
    /** 时间刻度推进（每秒一次）：让 ageSeconds/新鲜度文案随秒数响应式更新。 */
    tick() {
      this.now = Date.now();
    },
  },
});
