/** 用户偏好（localStorage 持久化）：列显隐/周期/声音/自动刷新等。 */
import { defineStore } from "pinia";

const KEY = "sa_prefs_v2";

interface Prefs {
  dark: boolean;
  sound: boolean;
  autoRefresh: boolean;
  period: string;
}

function load(): Prefs {
  try {
    return { dark: true, sound: false, autoRefresh: true, period: "15",
             ...JSON.parse(localStorage.getItem(KEY) || "{}") };
  } catch {
    return { dark: true, sound: false, autoRefresh: true, period: "15" };
  }
}

export const usePrefsStore = defineStore("prefs", {
  state: () => load(),
  actions: {
    save() {
      try {
        localStorage.setItem(KEY, JSON.stringify({
          dark: this.dark, sound: this.sound,
          autoRefresh: this.autoRefresh, period: this.period,
        }));
      } catch { /* 隐私模式忽略 */ }
    },
    toggleDark() { this.dark = !this.dark; this.save(); },
  },
});
