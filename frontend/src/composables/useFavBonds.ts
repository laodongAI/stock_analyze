/** 自选转债（fav_bonds）跨页共享状态 + 服务端持久化。
 *
 *  服务端（SQLite trade_config 键 fav_bonds，GET/PUT /api/favorites）是唯一真源
 *  ——换浏览器/换设备/清缓存不丢（2026-11-17 用户反馈 localStorage 换浏览器即丢）；
 *  localStorage 只作离线缓存与首屏即时渲染（服务端不可达时仍可操作）。
 *
 *  同步策略：
 *  - 启动时服务端 ∪ 本地 合并（首次迁移把本地清单推上服务端），有本地新增即回推；
 *  - 增删后防抖 500ms 整表推送（连续点星不逐次请求）；
 *  - storage 事件免费获得跨标签页同步（另一标签页写 localStorage 时本页刷新）。 */
import { ref } from "vue";
import { apiGet, apiPut } from "@/api/http";

const KEY = "fav_bonds";

function loadLocal(): string[] {
  try { return JSON.parse(localStorage.getItem(KEY) || "[]"); } catch { return []; }
}
function saveLocal(codes: string[]) {
  try { localStorage.setItem(KEY, JSON.stringify(codes)); } catch { /* 存储满忽略 */ }
}

const favorites = ref<string[]>(loadLocal());

let pushTimer: number | null = null;
let syncStarted = false;

/** 整表推送（fire-and-forget：失败时本地缓存仍在，下次启动合并会再推）。 */
function pushNow() {
  apiPut("/api/favorites", { codes: favorites.value })
    .catch(() => { /* 服务端不可达：继续离线模式 */ });
}

/** 防抖推送：连续加/删自选只发最后一次全量。 */
function schedulePush() {
  if (pushTimer !== null) window.clearTimeout(pushTimer);
  pushTimer = window.setTimeout(() => { pushTimer = null; pushNow(); }, 500);
}

/** 启动同步一次（幂等）：服务端 ∪ 本地；本地带来服务端没有的券 → 回推全量。 */
async function syncFromServer() {
  try {
    const d = await apiGet<{ ok: boolean; codes: string[] }>("/api/favorites");
    const server = d.codes || [];
    const merged = [...server];
    let localHasNew = false;
    for (const c of favorites.value) {
      if (!merged.includes(c)) { merged.push(c); localHasNew = true; }
    }
    favorites.value = merged;
    saveLocal(merged);
    if (localHasNew) pushNow();     // 首次迁移：把本地自选带上服务端
  } catch { /* 服务端不可达：沿用本地缓存 */ }
}

/** 切换一只券的自选状态：本地即时生效 + 落盘 + 防抖推服务端。 */
function toggleFav(code: string) {
  const i = favorites.value.indexOf(code);
  if (i >= 0) favorites.value.splice(i, 1);
  else favorites.value.push(code);
  saveLocal(favorites.value);
  schedulePush();
}

function isFav(code: string): boolean {
  return favorites.value.includes(code);
}

// 跨标签页同步：另一标签页写 localStorage 时本页刷新（storage 事件只在其它页触发）
window.addEventListener("storage", (e) => {
  if (e.key !== KEY || e.newValue == null) return;
  try { favorites.value = JSON.parse(e.newValue); } catch { /* 忽略坏数据 */ }
});

export function useFavBonds() {
  if (!syncStarted) {
    syncStarted = true;
    void syncFromServer();
  }
  return { favorites, toggleFav, isFav };
}
