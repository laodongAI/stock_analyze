/** 自选转债（fav_bonds）跨页共享状态。
 *  模块级单例 ref：图表页侧栏星标、大图标题栏按钮、预警中心全市场表
 *  三处入口共用同一状态——任一处加/删自选，其他页面立即同步。 */
import { ref } from "vue";

const KEY = "fav_bonds";

function load(): string[] {
  try { return JSON.parse(localStorage.getItem(KEY) || "[]"); }
  catch { return []; }
}

const favorites = ref<string[]>(load());

/** 切换一只券的自选状态并落盘。 */
function toggleFav(code: string) {
  const i = favorites.value.indexOf(code);
  if (i >= 0) favorites.value.splice(i, 1);
  else favorites.value.push(code);
  try { localStorage.setItem(KEY, JSON.stringify(favorites.value)); } catch { /* 存储满忽略 */ }
}

function isFav(code: string): boolean {
  return favorites.value.includes(code);
}

export function useFavBonds() {
  return { favorites, toggleFav, isFav };
}
