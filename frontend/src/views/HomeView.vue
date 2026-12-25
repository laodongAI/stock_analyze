<script setup lang="ts">
/** 预警中心（旧 home view）：盯盘首屏三卡 + 预警分级时间线 + 全市场表。
    UX 落地：止损预警整卡红色高亮 + 每条预警 [看图][下单] 直达操作。 */
import { computed, h, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { ElMessage, ElNotification, type TableInstance } from "element-plus";
import { apiGet, apiPost, apiPut, ApiError } from "@/api/http";
import { getMarketDataHealth, type MarketHealthSnapshot, type MarketHealthComponent } from "@/api/risk";
import type { AlertItem, BondRow } from "@/api/types";
import { usePolling } from "@/composables/usePolling";
import { useFavBonds } from "@/composables/useFavBonds";
import PctText from "@/components/PctText.vue";
import EastMoneyPanels, { type SRLine } from "@/components/EastMoneyPanels.vue";
import { findSwingsFromOhlc, paramsForPeriod, pickTopNSupportResistanceWithPeriod } from "@/utils/swing";
import { alertAlive, alertSide, alertTagType, latestAlertPerCode } from "@/utils/alertKind";

const router = useRouter();
/** 自选（跨页共享）：全市场表星标列加/删自选，与图表页同一状态。 */
const { favorites, toggleFav, isFav } = useFavBonds();

const watchPositionsByCode = ref<Record<string, { num: number; pnl_pct: number | null; mode?: string }[]>>({});
const favoriteGroups = ref<Record<string, string[]>>({});
const favoriteGroupFilter = ref("");

async function loadFavoriteGroups() {
  try {
    const d = await apiGet<{ ok: boolean; groups: Record<string, string[]> }>("/api/favorites/groups");
    favoriteGroups.value = d.groups || {};
  } catch { favoriteGroups.value = {}; }
}
async function saveFavoriteGroups() {
  try {
    const d = await apiPut<{ ok: boolean; groups: Record<string, string[]> }>(
      "/api/favorites/groups", { groups: favoriteGroups.value });
    favoriteGroups.value = d.groups || {};
    ElMessage.success("自选分组已保存");
  } catch (error) {
    ElMessage.error("保存自选分组失败：" + (error as Error).message);
  }
}
const newFavoriteGroupName = ref("");
function createFavoriteGroup() {
  const name = newFavoriteGroupName.value.trim();
  if (!name) { ElMessage.warning("请输入分组名称"); return; }
  if (name.length > 24 || favoriteGroups.value[name]) {
    ElMessage.warning("分组名称重复或超过24个字符"); return;
  }
  if (Object.keys(favoriteGroups.value).length >= 20) {
    ElMessage.warning("最多创建20个自选分组"); return;
  }
  favoriteGroups.value = { ...favoriteGroups.value, [name]: [] };
  newFavoriteGroupName.value = "";
  void saveFavoriteGroups();
}
function deleteFavoriteGroup() {
  const group = favoriteGroupFilter.value;
  if (!group || group === "__ungrouped__" || !favoriteGroups.value[group]) return;
  const next = { ...favoriteGroups.value };
  delete next[group];
  favoriteGroups.value = next;
  favoriteGroupFilter.value = "";
  void saveFavoriteGroups();
}
function favoriteGroupForCode(code: string): string {
  return Object.entries(favoriteGroups.value)
    .find(([, codes]) => codes.includes(code))?.[0] || "";
}
function setFavoriteGroup(code: string, group: string) {
  const next: Record<string, string[]> = Object.fromEntries(
    Object.entries(favoriteGroups.value)
      .map(([name, codes]) => [name, codes.filter((item) => item !== code)]),
  );
  if (group) next[group] = [...(next[group] || []), code];
  favoriteGroups.value = next;
  void saveFavoriteGroups();
}

const pulse = ref<{ total: number | null; avail: number | null; held: string; t0: string }>(
  { total: null, avail: null, held: "", t0: "" });

interface AlertHistoryItem {
  id: number; pushed_at: string; code: string; name: string; kind: string; detail: string;
  snapshot_id: string | null; snapshot_status: "available" | "missing";
}
interface AlertSnapshotResponse {
  snapshot_id: string; schema_version: number; captured_at: string; source_as_of: string | null;
  fingerprint: string; evidence: {
    replay_capability: string; limitations: string[];
    source_frames: Record<string, Record<string, unknown>[]>;
    signal_evidence?: Record<string, unknown>; frame_row_counts?: Record<string, number>;
    alert?: { code: string; name: string; kind: string; detail: string };
  };
}
const alertHistoryVisible = ref(false);
const alertHistoryLoading = ref(false);
const alertHistoryItems = ref<AlertHistoryItem[]>([]);
const alertSnapshotLoading = ref(false);
const selectedAlertSnapshot = ref<AlertSnapshotResponse | null>(null);
const alertReplayPeriod = ref<"15" | "5" | "daily">("15");
async function openAlertHistory() {
  alertHistoryVisible.value = true;
  alertHistoryLoading.value = true;
  selectedAlertSnapshot.value = null;
  try {
    const d = await apiGet<{ ok: boolean; items: AlertHistoryItem[] }>("/api/alerts/history?limit=100");
    alertHistoryItems.value = d.items || [];
  } catch (error) {
    ElMessage.error("读取预警历史失败：" + (error as Error).message);
  } finally { alertHistoryLoading.value = false; }
}
async function openAlertSnapshot(row: AlertHistoryItem) {
  if (row.snapshot_status !== "available") {
    ElMessage.warning("该历史预警生成时未保存点时行情快照，不能用当前行情补造回放。");
    return;
  }
  alertSnapshotLoading.value = true;
  selectedAlertSnapshot.value = null;
  alertReplayPeriod.value = "15";
  try {
    selectedAlertSnapshot.value = await apiGet<AlertSnapshotResponse>(
      "/api/alerts/history/" + row.id + "/snapshot");
  } catch (error) {
    ElMessage.error("读取预警快照失败：" + (error as Error).message);
  } finally { alertSnapshotLoading.value = false; }
}
const alertReplayChart = computed(() => {
  const frameKey = alertReplayPeriod.value === "5" ? "bond_5m"
    : alertReplayPeriod.value === "daily" ? "bond_daily" : "bond_15m";
  const rows = selectedAlertSnapshot.value?.evidence?.source_frames?.[frameKey] || [];
  const valid = rows.filter((row) => row && Number.isFinite(Number(row.open))
    && Number.isFinite(Number(row.close)) && Number.isFinite(Number(row.low))
    && Number.isFinite(Number(row.high)));
  if (!valid.length) return undefined;
  const times = valid.map((row) => String(row.datetime || row.date || ""));
  return {
    times,
    ohlc: valid.map((row) => [Number(row.open), Number(row.close), Number(row.low), Number(row.high)]),
    volume: valid.map((row) => Number(row.volume || 0)),
  };
});
const alertReplayAsOf = computed(() => {
  const times = alertReplayChart.value?.times || [];
  return times.length ? times[times.length - 1]
    : selectedAlertSnapshot.value?.source_as_of || "未知";
});
const alertReplayFeatures = computed(() => Object.entries(
  selectedAlertSnapshot.value?.evidence?.signal_evidence || {},
).filter(([, value]) => value == null || ["string", "number", "boolean"].includes(typeof value))
 .slice(0, 24));
const alertReplaySourceCounts = computed(() =>
  Object.entries(selectedAlertSnapshot.value?.evidence?.frame_row_counts || {}),
);

const overview = ref<{ trading: boolean; last_scan: string | null; scanning: boolean; error: string | null }>(
  { trading: false, last_scan: null, scanning: false, error: null });
const marketHealth = ref<MarketHealthSnapshot>();
const marketHealthError = ref("");
const marketHealthErrorStatus = ref<number | null>(null);
const marketHealthAlerts = computed(() => (marketHealth.value?.components || [])
  .filter(component => component.status !== "HEALTHY"));
const healthStatusText: Record<string,string> = {
  HEALTHY: "正常", DEGRADED: "降级", FAILED: "故障", UNKNOWN: "未知",
};
const healthTagType = (status: string): "success" | "warning" | "danger" | "info" =>
  status === "FAILED" ? "danger" : status === "DEGRADED" ? "warning" : "info";
async function loadMarketHealth() {
  try {
    marketHealth.value = await getMarketDataHealth();
    marketHealthError.value = "";
    marketHealthErrorStatus.value = null;
  } catch (error) {
    marketHealth.value = undefined;
    marketHealthErrorStatus.value = error instanceof ApiError ? error.status : null;
    marketHealthError.value = error instanceof Error ? error.message : "数据终端状态读取失败";
  }
}
function openMarketHealth(component?: MarketHealthComponent) {
  router.push({ path: "/risk", query: component ? { health_component: component.component_id } : {} });
}
const alerts = ref<AlertItem[]>([]);
const stopAlerts = ref<AlertItem[]>([]);
const otherAlerts = ref<AlertItem[]>([]);
const filterKind = ref("");
const alertScope = ref<"all" | "held" | "favorite" | "unknown">("all");
// 新信号弹窗（盯盘一键买卖）：首次加载不弹，之后新到的高价值信号 ElNotification
const seenAlertKeys = ref<Set<string>>(new Set());
let alertsInitialized = false;

function notifySignalArrivals(list: AlertItem[]) {
  const fresh = list.filter((a) => !seenAlertKeys.value.has(`${a.time}${a.code}${a.kind}`));
  fresh.forEach((a) => seenAlertKeys.value.add(`${a.time}${a.code}${a.kind}`));
  if (!alertsInitialized) { alertsInitialized = true; return; }
  // 方向统一使用 alertKind 分类器；未知方向只提示风险，不生成买卖建议。
  const actionable = fresh.filter((a) => alertSide(a.kind) !== "neutral"
    || ["止损", "强赎", "退市", "临停", "风险"].some((word) => a.kind.includes(word)));
  actionable.slice(0, 3).forEach((a) => {
    const side = alertSide(a.kind);
    const hint = side === "buy" ? "买入方向信号" : side === "sell" ? "卖出方向/风险信号" : "风险提醒，方向待人工确认";
    const detailUrl = `#/detail?code=${encodeURIComponent(a.code)}&period=15`;
    // 使用 Vue 文本节点渲染动态内容，避免行情名称/详情被解释为 HTML。
    const message = h("div", { class: "alert-notification-content" }, [
      h("div", null, a.detail || "暂无补充说明"),
      h("div", { class: "alert-notification-hint" }, hint),
      h("a", { href: detailUrl, class: "alert-notification-link" }, "📈 查看K线详情"),
    ]);
    ElNotification({
      title: `【${a.kind}】${a.name} ${a.code}`,
      message,
      type: side === "buy" ? "success" : "warning",
      duration: 15000,
    });
  });
  if (actionable.length && "Notification" in window && Notification.permission === "granted") {
    const a = actionable[0];
    new Notification(`可转债信号 · ${a.kind}`, { body: `${a.name} ${a.code}\n${a.detail}` });
  }
}

async function loadOverview() {
  interface OverviewResp { trading: boolean; alerts: AlertItem[]; last_scan: string | null;
                           scanning: boolean; error: string | null; scan_interval?: number; }
  void loadMarketHealth();
  const d = await apiGet<OverviewResp>("/api/overview");
  overview.value = { trading: d.trading, last_scan: d.last_scan,
                     scanning: d.scanning, error: d.error };
  alerts.value = d.alerts || [];
  notifySignalArrivals(alerts.value);
  // 分级：止损置顶（D14），其余按时序
  // 止损每债只留最新快照：后端 30 分钟重提一次（设计如此），条带不逐条堆叠历史
  stopAlerts.value = latestAlertPerCode(alerts.value.filter((a) => a.kind.includes("止损")));
  otherAlerts.value = alerts.value.filter((a) => !a.kind.includes("止损"));
  // 扫描周期以后端为准（多标签页/重启后自动同步下拉选中值）
  if (d.scan_interval && d.scan_interval !== scanInterval.value) scanInterval.value = d.scan_interval;
}

// ---- 扫描周期可选（5/10/20/30/60 秒，用户反馈 60 秒太长）----
const scanInterval = ref(60);                       // 当前生效周期（秒），后端 overview 同步
const intervalChoices = ref<number[]>([5, 10, 20, 30, 60]);  // 白名单，启动时从后端拉取

/** 切换扫描周期：POST 后端（落库持久化，巡检线程下一轮即按新周期等待）。 */
async function changeInterval(v: number) {
  try {
    const d = await apiPost<{ ok: boolean; msg: string }>("/api/scan/interval", { interval: v });
    ElMessage.success(d.msg || `扫描周期已设为 ${v} 秒`);
  } catch (e) {
    ElMessage.error((e as Error).message);
    // 失败回滚显示值：重新拉一次 overview 取后端真实周期
    loadOverview();
  }
  overviewPoll.reschedule();   // 前端刷新频率跟随新周期（上限仍 10 秒）
}

async function loadPulse() {
  interface Acct { account: { total: number | null; avail: number | null } | null }
  interface Pos { num: number; code: string; pnl_pct: number | null; mode?: string }
  interface T0 { last_signals: { code: string; kind: string }[]; last_scan: string | null }
  const [acct, pos, t0s] = await Promise.all([
    apiGet<Acct>("/api/em/account").catch(() => ({ account: null })),
    apiGet<Pos[]>("/api/trade/positions").catch(() => [] as Pos[]),
    apiGet<T0>("/api/t0/status").catch(() => ({ last_signals: [], last_scan: null })),
  ]);
  // 速览标签是「在持（live）」：只统计 live 真实持仓，模拟仓混入会把同码债显示两遍
  const allPositions = (Array.isArray(pos) ? pos : []).filter((p) => p.num > 0);
  const positionMap: Record<string, { num: number; pnl_pct: number | null; mode?: string }[]> = {};
  allPositions.forEach((p) => { (positionMap[p.code] ||= []).push(p); });
  watchPositionsByCode.value = positionMap;
  const held = allPositions.filter((p) => p.mode !== "paper");
  pulse.value = {
    total: acct.account?.total ?? null,
    avail: acct.account?.avail ?? null,
    held: held.slice(0, 4).map((p) => `${p.code} ${p.pnl_pct != null ? p.pnl_pct.toFixed(2) : "-"}%`).join(" · "),
    t0: t0s.last_signals?.length ? `${t0s.last_signals.length} 信号` : (t0s.last_scan || "运行中"),
  };
}

const kinds = computed(() => [...new Set(alerts.value.map((a) => a.kind))]);

// ---- 有效期过滤（用户建议 2026-11-17 #3）：短周期预警 30 分钟、日线/联动类 24 小时 ----
const hideExpired = ref(true);
const aliveCount = computed(() => otherAlerts.value.filter(alertAlive).length);
function alertTier(alert: AlertItem): 0 | 1 | 2 | 3 {
  const kind = alert.kind || "";
  if (["止损", "强赎", "退市", "临停", "风险"].some((word) => kind.includes(word))) return 0;
  if ((watchPositionsByCode.value[alert.code] || []).length > 0
      || isFav(alert.code)) return 1;
  if (alertSide(kind) !== "neutral") return 2;
  return 3;
}
function alertTierLabel(alert: AlertItem): string {
  const tier = alertTier(alert);
  return tier === 0 ? "T0 风险" : tier === 1 ? "T1 持仓/自选"
    : tier === 2 ? "T2 方向信号" : "T3 待确认";
}
const filtered = computed(() => {
  let rows = filterKind.value
    ? otherAlerts.value.filter((a) => a.kind === filterKind.value)
    : otherAlerts.value;
  if (alertScope.value === "held")
    rows = rows.filter((a) => (watchPositionsByCode.value[a.code] || []).length > 0);
  else if (alertScope.value === "favorite") rows = rows.filter((a) => isFav(a.code));
  else if (alertScope.value === "unknown") rows = rows.filter((a) => alertSide(a.kind) === "neutral");
  if (hideExpired.value) rows = rows.filter(alertAlive);
  return [...rows].sort((a, b) => {
    const tierDiff = alertTier(a) - alertTier(b);
    if (tierDiff) return tierDiff;
    const aTime = new Date(a.ts || "").getTime() || 0;
    const bTime = new Date(b.ts || "").getTime() || 0;
    return bTime - aTime;
  });
});

// ---- 行背景色（用户建议 #4）：买入淡红底/卖出淡绿底/其余淡灰底，tag 仍带语义色 ----
function alertRowClass({ row }: { row: AlertItem }): string {
  const s = alertSide(row.kind);
  return s === "buy" ? "row-buy" : s === "sell" ? "row-sell" : "row-neutral";
}

// ---- 右侧K线快览（用户建议 #2）：表格「看图」不跳页，右侧展开四联图主图 ----
const sidePeriods = [
  { v: "1", label: "1分" }, { v: "5", label: "5分" }, { v: "15", label: "15分" },
  { v: "30", label: "30分" }, { v: "60", label: "60分" },
  { v: "daily", label: "日" }, { v: "weekly", label: "周" },
];
const sideCode = ref("");
const sidePeriod = ref("15");
const sideLoading = ref(false);
interface SideQuad {
  info: { bond_name: string | null; bond_price: number | null; bond_chg: number | null;
          premium: number | null };
  charts: { bond?: { times: string[]; ohlc: number[][]; volume: number[];
                     macd: { dif: number[]; dea: number[]; hist: number[] };
                     marks?: { i: number; type: string; text: string }[];
                     ma?: { ma5?: number[]; ma10?: number[]; ma20?: number[] };
                     kdj?: { k: number[]; d: number[]; j: number[] };
                     rsi?: (number | null)[]; vwap?: (number | null)[] } };
}
const sideQuad = ref<SideQuad | null>(null);
let sideQuadRequestSeq = 0;

/** 右侧快览沿用图表详情页同一峰谷算法；策略信号与支撑阻力均不是成交记录。 */
const sideSwings = computed(() => {
  const ohlc = sideQuad.value?.charts?.bond?.ohlc;
  return ohlc?.length ? findSwingsFromOhlc(ohlc, paramsForPeriod(sidePeriod.value)) : [];
});
const sideSrLines = computed<SRLine[]>(() => {
  const ohlc = sideQuad.value?.charts?.bond?.ohlc;
  const currentPrice = ohlc?.[ohlc.length - 1]?.[1];
  if (!Number.isFinite(currentPrice) || !sideSwings.value.length) return [];
  const sr = pickTopNSupportResistanceWithPeriod(
    { [sidePeriod.value]: sideSwings.value }, currentPrice as number, 3,
  );
  return [
    ...sr.resistances.map((item) => ({ price: item.price, kind: "R" as const, period: item.period })),
    ...sr.supports.map((item) => ({ price: item.price, kind: "S" as const, period: item.period })),
  ];
});

async function loadSideQuad() {
  if (!sideCode.value) return;
  const requestId = ++sideQuadRequestSeq;
  const requestCode = sideCode.value;
  const requestPeriod = sidePeriod.value;
  sideLoading.value = true;
  try {
    // 走 /api/quad 响应缓存（SWR）：重复打开秒出；周期切换由服务端缓存承接
    const result = await apiGet<SideQuad>(
      `/api/quad?code=${encodeURIComponent(requestCode)}&period=${encodeURIComponent(requestPeriod)}`);
    if (requestId !== sideQuadRequestSeq || requestCode !== sideCode.value || requestPeriod !== sidePeriod.value) return;
    sideQuad.value = result;
  } catch (e) {
    if (requestId === sideQuadRequestSeq) ElMessage.error((e as Error).message);
  } finally {
    if (requestId === sideQuadRequestSeq) sideLoading.value = false;
  }
}
function openSideChart(code: string) {
  if (sideCode.value === code) return;   // 已在展示：不重复加载
  sideCode.value = code;
  sideQuad.value = null;
  void loadSideQuad();
}
function closeSideChart() {
  sideQuadRequestSeq += 1;
  sideCode.value = "";
  sideQuad.value = null;
}
watch(sidePeriod, () => { if (sideCode.value) void loadSideQuad(); });

// ---- 全市场表：服务端分页 + 排序 + 过滤（/api/bonds?rows&total 契约）----
interface MarketEmotion {
  source: string; snapshot_as_of_estimate: string | null; cache_age_seconds: number | null;
  sample_count: number; valid_change_count: number; missing_change_count: number;
  coverage_ratio: number; up_count: number; down_count: number; flat_count: number;
  mean_change_pct: number | null; median_change_pct: number | null;
  quality_status: "unknown" | "complete" | "partial"; quality_note: string;
}
const marketEmotion = ref<MarketEmotion | null>(null);
const marketEmotionError = ref("");
async function loadMarketEmotion() {
  try {
    marketEmotion.value = await apiGet<MarketEmotion>("/api/market/emotion");
    marketEmotionError.value = "";
  } catch (error) {
    marketEmotionError.value = (error as Error).message || "全市场统计读取失败";
    marketEmotion.value = null;
  }
}

const tableRows = ref<BondRow[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const sortKey = ref("amount");
const sortOrder = ref<"asc" | "desc">("desc");

/** 过滤条件（用户 2026-11-17）：板块/正股名称/涨幅/溢价率/换手率/退市警告。
 *  变化防抖 400ms 回第一页重新查询（服务端过滤）。 */
const fSector = ref("");
const fStockName = ref("");
const fChgMin = ref<number | null>(null);
const fChgMax = ref<number | null>(null);
const fPremMin = ref<number | null>(null);
const fPremMax = ref<number | null>(null);
const fTurnMin = ref<number | null>(null);
const fTurnMax = ref<number | null>(null);
const fDelist = ref(false);
const sectorOptions = ref<string[]>([]);

async function loadSectors() {
  try {
    const d = await apiGet<{ sectors: string[] }>("/api/bond_sectors");
    sectorOptions.value = d.sectors ?? [];
  } catch { /* 下拉选项失败不阻塞列表 */ }
}

async function loadTable() {
  const qs = new URLSearchParams({
    page: String(page.value), page_size: String(pageSize.value),
    sort: sortKey.value, order: sortOrder.value,
  });
  if (fSector.value) qs.set("sector", fSector.value);
  if (fStockName.value) qs.set("stock_name", fStockName.value);
  if (fChgMin.value != null) qs.set("chg_min", String(fChgMin.value));
  if (fChgMax.value != null) qs.set("chg_max", String(fChgMax.value));
  if (fPremMin.value != null) qs.set("premium_min", String(fPremMin.value));
  if (fPremMax.value != null) qs.set("premium_max", String(fPremMax.value));
  if (fTurnMin.value != null) qs.set("turnover_min", String(fTurnMin.value));
  if (fTurnMax.value != null) qs.set("turnover_max", String(fTurnMax.value));
  if (fDelist.value) qs.set("delist_warn", "true");
  const d = await apiGet<{ rows: BondRow[]; total: number }>(`/api/bonds?${qs}`);
  tableRows.value = d.rows;
  total.value = d.total;
}

/** 过滤条件变化 → 防抖回第一页重查。 */
let filterTimer: number | null = null;
watch([fSector, fStockName, fChgMin, fChgMax, fPremMin, fPremMax,
       fTurnMin, fTurnMax, fDelist], () => {
  if (filterTimer !== null) window.clearTimeout(filterTimer);
  filterTimer = window.setTimeout(() => {
    page.value = 1;
    if (homeTab.value === "bonds") loadTable();
  }, 400);
});

function resetFilters() {
  fSector.value = ""; fStockName.value = "";
  fChgMin.value = fChgMax.value = null;
  fPremMin.value = fPremMax.value = null;
  fTurnMin.value = fTurnMax.value = null;
  fDelist.value = false;
}

function onSortChange({ prop, order }: { prop: string; order: string | null }) {
  if (!order) return;
  sortKey.value = prop;
  sortOrder.value = order === "ascending" ? "asc" : "desc";
  loadTable();
}
function onPageChange(p: number) {
  page.value = p;
  loadTable();
}

function gotoChart(code: string) { router.push({ path: "/detail", query: { code } }); }
/** 下单直达：方向跟随预警语义——卖出/风险类预警预填卖出，买入类信号预填买入，
 *  避免买点信号点「下单」却落在卖出方向（交易方向误导）。 */
function gotoTrade(code: string, name: string, action: "buy" | "sell") {
  router.push({ path: "/trade", query: { code, name, action } });
}
/** 只有明确归类为 BUY/SELL 的预警才允许快捷预填方向；UNKNOWN 不得默认买入。 */
function gotoAlertTrade(alert: AlertItem) {
  const side = alertSide(alert.kind);
  if (side === "neutral") {
    ElMessage.warning("该预警没有明确买卖方向，已阻止快捷下单；请先查看图表和风险详情。");
    return;
  }
  gotoTrade(alert.code, alert.name, side);
}
async function runScan() {
  await apiPost("/api/scan");
  setTimeout(loadOverview, 3000);
}

// ---- 预警分级配色（用户 2026-11-17：买入/卖出预警分色；止损已置顶红条带）----
/** 买入预警红、卖出预警绿（A股口径），T+0 中性橙、其余灰——分类器与图表页共用。 */
const alertTagKind = alertTagType;

const homeTab = ref("alerts");             // 当前页签（alerts=预警流 / bonds=全市场 / fav=自选）

// ---- 研究型选券：价值/防守/正股动量/宏观自适应；只生成候选池，不构成买入信号 ----
interface SelectionRow {
  code: string; name: string; score: number; price: number; premium: number | null;
  double_low: number; amount: number | null; stock_chg: number | null; rating: string | null;
  data_coverage: number; factors: Record<string, number | null>;
  strategy_fit: string[]; reasons: string[];
  resonance_count?: number;
  resonance_sources?: { key: string; label: string; score: number; weight: number; contribution: number }[];
}
interface SelectionMacdItem {
  code: string; period: string; status: "ready" | "degraded" | "unavailable";
  eligible: boolean; dif: number | null; dea: number | null;
  bar_time: string | null; as_of: string | null; pending: string | null;
  gap: string | null; basis: "closed_bar"; reason: string;
}
const selectionProfile = ref("adaptive");
const selectionRows = ref<SelectionRow[]>([]);
const selectionSelectedCodes = ref<string[]>([]);
const selectionMacdPeriod = ref("15");
const selectionMacdLoading = ref(false);
const selectionMacdOnly = ref(false);
const selectionMacdAsOf = ref("");
const selectionMacdResults = ref<Record<string, SelectionMacdItem>>({});
const visibleSelectionRows = computed(() => selectionMacdOnly.value
  ? selectionRows.value.filter(row => selectionMacdResults.value[row.code]?.eligible)
  : selectionRows.value);
watch(visibleSelectionRows, rows => {
  const visible = new Set(rows.map(row => row.code));
  selectionSelectedCodes.value = selectionSelectedCodes.value.filter(code => visible.has(code));
});
function onSelectionChange(rows: SelectionRow[]) {
  selectionSelectedCodes.value = rows.map(row => row.code);
}
function sendSelectionToBacktest() {
  if (!selectionSelectedCodes.value.length) {
    ElMessage.warning("请先勾选候选转债");
    return;
  }
  if (selectionSelectedCodes.value.length > 10) {
    ElMessage.warning("策略库一次最多验证10只转债，请减少勾选数量");
    return;
  }
  router.push({ path: "/backtest", query: { codes: selectionSelectedCodes.value.join(",") } });
}
const selectionLoading = ref(false);
const selectionAsOf = ref("");
const selectionMacro = ref<{ trend?: string; position_mult?: number; vol_zone?: string } | null>(null);
interface SelectionHistoryItem {
  snapshot_date: string; profile: string; capture_phase: "intraday" | "post_close";
  captured_at: string; source_as_of: string | null; macro: SelectionResponseMacro;
  weights: Record<string, number>; rows: SelectionRow[];
}
const selectionHistory = ref<SelectionHistoryItem[]>([]);
const selectionHistoryLoading = ref(false);
const selectionSnapshotNote = ref("");
const selectionSnapshotNoteType = ref<"info" | "warning">("info");
async function loadSelectionHistory() {
  selectionHistoryLoading.value = true;
  try {
    const qs = new URLSearchParams({ profile: selectionProfile.value, limit: "30" });
    const d = await apiGet<{ items: SelectionHistoryItem[] }>(`/api/macro/select/history?${qs}`);
    selectionHistory.value = d.items || [];
  } catch (e) {
    ElMessage.warning("历史选券快照读取失败：" + (e as Error).message);
  } finally { selectionHistoryLoading.value = false; }
}
function viewSelectionSnapshot(item: SelectionHistoryItem) {
  selectionRows.value = item.rows || [];
  selectionAsOf.value = item.source_as_of || item.snapshot_date;
  selectionMacro.value = item.macro || null;
  selectionSnapshotNote.value = `正在回看 ${item.snapshot_date} ${item.capture_phase === "post_close" ? "收盘后" : "盘中"}首次保存的候选池；这不是当前行情。`;
  selectionSnapshotNoteType.value = "info";
  selectionSelectedCodes.value = [];
  selectionMacdResults.value = {};
  selectionMacdAsOf.value = "";
  selectionMacdOnly.value = false;
}
async function loadSelection() {
  selectionLoading.value = true;
  selectionSnapshotNote.value = "";
  selectionSnapshotNoteType.value = "info";
  selectionMacdResults.value = {};
  selectionMacdAsOf.value = "";
  selectionMacdOnly.value = false;
  try {
    const d = await apiPost<{
      rows: SelectionRow[]; as_of: string; macro: SelectionResponseMacro;
      history_snapshot?: { persisted: boolean; new?: boolean; date?: string; phase?: string; note?: string };
    }>("/api/macro/select", { top_n: 30, profile: selectionProfile.value });
    selectionRows.value = d.rows || [];
    selectionAsOf.value = d.as_of || "";
    selectionMacro.value = d.macro || null;
    if (d.history_snapshot) {
      selectionSnapshotNote.value = d.history_snapshot.note || "";
      if (!d.history_snapshot.persisted) {
        selectionSnapshotNote.value = d.history_snapshot.note || "本次候选池未成功保存历史快照。";
        selectionSnapshotNoteType.value = "warning";
      }
    }
    await loadSelectionHistory();
  } catch (e) {
    ElMessage.error((e as Error).message);
    selectionRows.value = [];
  } finally { selectionLoading.value = false; }
}
async function querySelectionMacd() {
  if (!selectionRows.value.length) {
    ElMessage.warning("请先刷新当前策略选券候选池");
    return;
  }
  if (selectionSnapshotNote.value.includes("正在回看")) {
    ElMessage.warning("历史候选快照不能与当前 MACD 混合；请先刷新当前候选池");
    return;
  }
  selectionMacdLoading.value = true;
  selectionMacdOnly.value = false;
  try {
    const result = await apiPost<{
      ok: boolean; period: string; basis: "closed_bar";
      matched_count: number; items: SelectionMacdItem[];
    }>("/api/macro/select/macd", {
      codes: selectionRows.value.map(row => row.code),
      period: selectionMacdPeriod.value,
    });
    selectionMacdResults.value = Object.fromEntries(
      (result.items || []).map(item => [item.code, item]),
    );
    selectionMacdAsOf.value = result.items?.reduce((latest, item) =>
      item.as_of && item.as_of > latest ? item.as_of : latest, "") || "";
    selectionMacdOnly.value = true;
    ElMessage.success(`${selectionMacdPeriod.value} 分钟已完成 K 线符合条件 ${result.matched_count} 只`);
  } catch (e) {
    selectionMacdResults.value = {};
    selectionMacdAsOf.value = "";
    ElMessage.error("MACD 候选查询失败：" + (e as Error).message);
  } finally {
    selectionMacdLoading.value = false;
  }
}
function openSelectionRiskChart(code: string) {
  router.push({ name: "risk", query: { code, period: selectionMacdPeriod.value } });
}
interface SelectionResponseMacro { trend?: string; position_mult?: number; vol_zone?: string }

// ---- 自选 tab（用户 2026-11-17）：favorites → /api/bonds?codes= 一次拉全 ----
const favRows = ref<BondRow[]>([]);

const visibleFavRows = computed(() => {
  if (!favoriteGroupFilter.value) return favRows.value;
  if (favoriteGroupFilter.value === "__ungrouped__")
    return favRows.value.filter((row) => !favoriteGroupForCode(row.code));
  const codes = new Set(favoriteGroups.value[favoriteGroupFilter.value] || []);
  return favRows.value.filter((row) => codes.has(row.code));
});

const favLoading = ref(false);
const favoriteBacktestVisible = ref(false);
const favoriteBacktestLoading = ref(false);
const favoriteBacktestRange = ref<string[]>([
  new Date(Date.now() - 29 * 86400000).toISOString().slice(0, 10),
  new Date().toISOString().slice(0, 10),
]);
const favoriteBacktest = ref<any>(null);
function formatReturn(value: unknown) {
  const n = Number(value);
  return Number.isFinite(n) ? (n * 100).toFixed(2) + "%" : "-";
}
async function runFavoriteBacktest() {
  if (!favorites.value.length) {
    ElMessage.warning("自选列表为空，请先添加转债");
    return;
  }
  if (favorites.value.length > 30) {
    ElMessage.warning("自选股回测一次最多支持30只，请先精简自选列表");
    return;
  }
  favoriteBacktestLoading.value = true;
  favoriteBacktest.value = null;
  favoriteBacktestVisible.value = true;
  try {
    const d = await apiPost<any>("/api/backtest/favorites/daily", {
      codes: [...favorites.value],
      start_date: favoriteBacktestRange.value?.[0] || undefined,
      end_date: favoriteBacktestRange.value?.[1] || undefined,
      cash: 100000,
    });
    if (d?.ok === false || d?.error) throw new Error(d.error || "回测失败");
    favoriteBacktest.value = d;
  } catch (e) {
    ElMessage.error("自选股回测失败：" + ((e as Error).message || "请检查数据和服务"));
    favoriteBacktestVisible.value = false;
  } finally {
    favoriteBacktestLoading.value = false;
  }
}
async function loadFavTable() {
  if (!favorites.value.length) { favRows.value = []; return; }
  favLoading.value = true;
  try {
    // 必须带 page=1：/api/bonds 无 page 时返回裸数组（旧契约）
    const qs = new URLSearchParams({ page: "1", page_size: "600",
                                     codes: favorites.value.join(",") });
    const d = await apiGet<{ rows: BondRow[] }>(`/api/bonds?${qs}`);
    favRows.value = d.rows;
  } catch { favRows.value = []; }
  finally { favLoading.value = false; }
}
watch(homeTab, (t) => {
  if (t === "bonds") { loadTable(); loadMarketEmotion(); }
  if (t === "selection") loadSelection();
  if (t === "fav") { loadFavTable(); loadFavoriteGroups(); }
});
watch(selectionProfile, () => { if (homeTab.value === "selection") loadSelection(); });
/** 自选增删（任意页面入口）→ 自选 tab 数据即时同步。 */
watch(favorites, () => { if (homeTab.value === "fav") loadFavTable(); }, { deep: true });

// ---- 键盘导航（UX 清单第 4 项）：J/K 上下选预警，Enter 打开该券图表 ----
const alertTable = ref<TableInstance>();   // 预警流表格实例（用 setCurrentRow 高亮当前行）
const selIdx = ref(-1);                    // 当前选中行下标（-1=未选中）
const selectedAlertKey = ref("");
function alertIdentity(alert: AlertItem): string {
  return `${alert.ts || alert.time}|${alert.code}|${alert.kind}`;
}

/** 把选中行同步到表格高亮（数据刷新后下标越界时收敛到最后一行）。 */
function applyRowHighlight() {
  const rows = filtered.value;
  if (selectedAlertKey.value) {
    const preserved = rows.findIndex((row) => alertIdentity(row) === selectedAlertKey.value);
    if (preserved >= 0) selIdx.value = preserved;
    else { selIdx.value = -1; selectedAlertKey.value = ""; }
  }
  if (selIdx.value >= rows.length) selIdx.value = rows.length - 1;
  nextTick(() => alertTable.value?.setCurrentRow(rows[selIdx.value] ?? undefined));
}
watch(filtered, applyRowHighlight);

/** 全局 keydown：仅在预警流页签且非输入态时接管 J/K/Enter。 */
function onKey(e: KeyboardEvent) {
  if (homeTab.value !== "alerts") return;
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const t = e.target as HTMLElement | null;
  if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT"
      || t.isContentEditable)) return;
  if (document.querySelector(".el-message-box__wrapper, .el-overlay")) return;
  const rows = filtered.value;
  if (e.key === "j" || e.key === "J") {
    selIdx.value = Math.min(selIdx.value + 1, rows.length - 1);
    selectedAlertKey.value = rows[selIdx.value] ? alertIdentity(rows[selIdx.value]) : "";
    applyRowHighlight();
  } else if (e.key === "k" || e.key === "K") {
    selIdx.value = Math.max(selIdx.value - 1, 0);
    selectedAlertKey.value = rows[selIdx.value] ? alertIdentity(rows[selIdx.value]) : "";
    applyRowHighlight();
  } else if (e.key === "Enter" && rows[selIdx.value]) {
    openSideChart(rows[selIdx.value].code);   // Enter 右侧展开选中预警的K线
  } else return;
  e.preventDefault();
}

const kindsOptions = computed(() =>
  ["", ...kinds.value].map((k) => ({ value: k, label: k || "全部" })));

// 预警流轮询句柄：频率跟随用户选定的扫描周期（=min(周期, 10 秒)），切换后 reschedule 立即生效
const overviewPoll = usePolling(() => loadOverview(),
  () => Math.min(scanInterval.value * 1000, 10000));

onMounted(() => {
  loadOverview(); loadPulse(); loadTable(); loadSectors(); loadMarketEmotion(); loadFavoriteGroups();
  overviewPoll.start();
  usePolling(() => loadPulse(), 10000).start();
  usePolling(() => { if (homeTab.value === "bonds") loadMarketEmotion(); }, 30000).start();
  window.addEventListener("keydown", onKey);   // J/K 预警导航快捷键
  // 拉取后端扫描周期白名单与当前值（前后端校验口径同源，默认值也被纠正为后端真值）
  apiGet<{ ok: boolean; interval: number; choices: number[] }>("/api/scan/interval")
    .then((d) => {
      if (d.choices?.length) intervalChoices.value = d.choices;
      if (d.interval) scanInterval.value = d.interval;
    })
    .catch(() => { /* 拉取失败保留前端默认白名单，overview 轮询仍会同步当前值 */ });
});
onUnmounted(() => window.removeEventListener("keydown", onKey));
</script>

<template>
  <div class="home-split">
  <div class="home-main">
  <!-- 盯盘首屏：三行动卡（止损时红色高亮） -->
  <el-row :gutter="12">
    <el-col :span="8">
      <el-card shadow="never">
        <div class="label">总资产</div>
        <div class="value">{{ pulse.total != null ? pulse.total.toFixed(0) : "-" }}</div>
        <div class="sub">可用 {{ pulse.avail != null ? pulse.avail.toFixed(0) : "-" }}</div>
      </el-card>
    </el-col>
    <el-col :span="8">
      <el-card shadow="never"><div class="label">在持（live）</div>
        <div class="sub">{{ pulse.held || "无" }}</div></el-card>
    </el-col>
    <el-col :span="8">
      <el-card shadow="never"><div class="label">T+0 监控</div>
        <div class="sub">{{ pulse.t0 }}</div></el-card>
    </el-col>
  </el-row>

  <div style="margin:10px 0; display:flex; gap:10px; align-items:center">
    <el-button type="primary" :loading="overview.scanning" @click="runScan">立即扫描预警</el-button>
    <!-- 扫描周期可选（5/10/20/30/60 秒）：落库持久化，重启后保持；前端刷新频率同步跟随 -->
    <span class="hint">扫描周期</span>
    <el-select v-model="scanInterval" size="small" style="width:86px" @change="changeInterval">
      <el-option v-for="s in intervalChoices" :key="s" :value="s" :label="`${s} 秒`" />
    </el-select>
    <span class="hint">{{ overview.last_scan ? `上次扫描 ${overview.last_scan}`
      : `每 ${scanInterval} 秒自动扫描` }}</span>
    <span v-if="overview.error" class="err">{{ overview.error }}</span>
  </div>

  <!-- 数据终端异常进入首页预警中心；UNKNOWN 只显示灰色待验证，不伪装为 Provider 故障。 -->
  <section v-if="marketHealthAlerts.length || marketHealthError" class="market-health-alerts">
    <div class="market-health-head">
      <b>数据终端告警</b>
      <span class="hint" v-if="marketHealth">总体状态：{{ healthStatusText[marketHealth.overall_status] }}</span>
      <el-button link size="small" @click="loadMarketHealth">刷新</el-button>
    </div>
    <el-alert v-if="marketHealthError" type="warning" :closable="false" show-icon
      :title="marketHealthErrorStatus === 404 ? '健康状态接口未注册（HTTP 404）：请更新并重启后端服务' : '健康状态接口暂不可用：' + marketHealthError"
      description="这是接口访问异常，不等同于行情 Provider 已经失败。风险数据门禁仍按风控评估结果执行。" />
    <button v-for="component in marketHealthAlerts" :key="component.component_id"
      class="market-health-alert-row" @click="openMarketHealth(component)">
      <el-tag size="small" :type="healthTagType(component.status)">{{ healthStatusText[component.status] }}</el-tag>
      <b>{{ component.display_name }}</b>
      <span>{{ component.reason_codes.join('、') || component.quality_status }}</span>
      <small>{{ component.last_error || (component.status === "UNKNOWN" ? "尚无足够证据确认数据健康" : "数据质量或采集状态需要复核") }}</small>
      <span class="hint">查看诊断 ›</span>
    </button>
    <el-button v-if="marketHealthError || marketHealthAlerts.length" link type="primary" size="small"
      @click="openMarketHealth()">打开风控师健康详情 ›</el-button>
  </section>

  <!-- 止损置顶红条带（D14）：每条带立即卖出直达 -->
  <el-alert v-for="a in stopAlerts" :key="a.time + a.code" type="error" :closable="false"
            style="margin-bottom:6px">
    <template #title>
      <b>⛔ 止损</b>　{{ a.name }} {{ a.code }}　{{ a.detail }}
      <el-button size="small" type="danger" style="margin-left:12px"
                 @click="gotoTrade(a.code, a.name, 'sell')">立即卖出</el-button>
      <el-button size="small" @click="gotoChart(a.code)">看图</el-button>
    </template>
  </el-alert>

  <el-tabs v-model="homeTab" style="margin-top:4px">
    <el-tab-pane label="预警流" name="alerts">
      <div style="display:flex; gap:10px; align-items:center; margin-bottom:8px; flex-wrap:wrap">
        <el-select v-model="filterKind" placeholder="全部分类" size="small" style="width:180px" clearable>
        <el-button size="small" @click="openAlertHistory">历史预警 / 点时回放</el-button>
        <el-select v-model="alertScope" size="small" style="width:130px">
          <el-option label="全部预警" value="all" />
          <el-option label="仅持仓" value="held" />
          <el-option label="仅自选" value="favorite" />
          <el-option label="方向待确认" value="unknown" />
        </el-select>
          <el-option v-for="o in kindsOptions" :key="o.value" :label="o.label" :value="o.value" />
        </el-select>
        <!-- 有效期过滤（用户建议 #3）：短线30分/日线类24小时自动过期，默认隐藏 -->
        <el-switch v-model="hideExpired" active-text="隐藏过期" inline-prompt size="small" />
        <span class="hint">{{ hideExpired ? `${aliveCount}/${otherAlerts.length}` : alerts.length }} 条
          · <span style="color:#e74c3c">红=买入</span> · <span style="color:#27ae60">绿=卖出</span>
          · 短线信号30分过期，日线/联动类保留一天</span>
      </div>
      <el-table ref="alertTable" :data="filtered" size="small" highlight-current-row
                :row-class-name="alertRowClass"
                empty-text="暂无预警：盘后不自动扫描，可点上方按钮手动扫描（J/K 键可选行，Enter 右侧看图）"
                @current-change="(row: AlertItem) => { if (row) { selIdx = filtered.indexOf(row); selectedAlertKey = alertIdentity(row); } }">
        <el-table-column label="自选" width="44" align="center">
          <template #default="{ row }">
            <span class="fav-col" :class="{ on: isFav(row.code) }" title="加自选/移出自选"
                  @click.stop="toggleFav(row.code)">{{ isFav(row.code) ? "★" : "☆" }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="time" label="时间" width="90" />
        <el-table-column prop="code" label="代码" width="80" />
        <el-table-column label="级别" width="105">
          <template #default="{ row }">
            <el-tag :type="alertTier(row) === 0 ? 'danger' : alertTier(row) === 1 ? 'warning' : 'info'"
                    size="small" effect="plain">{{ alertTierLabel(row) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="name" label="名称" width="110" />
        <el-table-column prop="kind" label="类型" width="130">
          <template #default="{ row }">
            <el-tag :type="alertTagKind(row.kind)" size="small" effect="plain">{{ row.kind }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="detail" label="详情" min-width="280" show-overflow-tooltip />
        <el-table-column label="操作" width="140">
          <template #default="{ row }">
            <el-button size="small" @click="openSideChart(row.code)">看图</el-button>
            <el-button size="small" type="primary" plain
                       :disabled="alertSide(row.kind) === 'neutral'"
                       :title="alertSide(row.kind) === 'neutral' ? '方向未知，不能快捷下单' : '按预警方向预填交易页'"
                       @click="gotoAlertTrade(row)">
              {{ alertSide(row.kind) === "neutral" ? "方向待确认" : "下单" }}
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-dialog v-model="alertHistoryVisible" title="预警历史与点时快照" width="min(1180px, 96vw)"
                 top="4vh" destroy-on-close>
        <el-alert type="info" :closable="false" show-icon
          title="回放只读取预警生成时保存的行情窗口；旧记录或缺少数据的周期不会使用当前行情补齐。" />
        <el-table :data="alertHistoryItems" size="small" v-loading="alertHistoryLoading"
                  row-key="id" max-height="300" @row-click="openAlertSnapshot">
          <el-table-column prop="pushed_at" label="触发时间" width="165" />
          <el-table-column prop="code" label="代码" width="85" />
          <el-table-column prop="name" label="名称" width="110" />
          <el-table-column prop="kind" label="预警类型" width="130" />
          <el-table-column prop="detail" label="当时记录" min-width="220" show-overflow-tooltip />
          <el-table-column label="点时快照" width="110">
            <template #default="{ row }">
              <el-tag :type="row.snapshot_status === 'available' ? 'success' : 'info'" size="small">
                {{ row.snapshot_status === "available" ? "已保存" : "无快照" }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="95">
            <template #default="{ row }">
              <el-button size="small" type="primary" plain
                         :disabled="row.snapshot_status !== 'available'"
                         @click.stop="openAlertSnapshot(row)">回看快照</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-loading="alertSnapshotLoading" class="alert-replay">
          <template v-if="selectedAlertSnapshot">
            <div class="hint">
              快照 ID {{ selectedAlertSnapshot.snapshot_id.slice(0, 16) }} ·
              行情时点 {{ alertReplayAsOf }} ·
              保存时间 {{ selectedAlertSnapshot.captured_at }} ·
              能力 {{ selectedAlertSnapshot.evidence.replay_capability }}
            </div>
            <el-alert type="warning" :closable="false"
              title="当前版本为点时行情上下文回看，不执行策略重算；尚未保存的跨资产输入不会被当前行情替代。" />
            <el-radio-group v-model="alertReplayPeriod" size="small" style="margin:8px 0">
              <el-radio-button label="15">15分钟</el-radio-button>
              <el-radio-button label="5">5分钟</el-radio-button>
              <el-radio-button label="daily">日线</el-radio-button>
            </el-radio-group>
            <EastMoneyPanels v-if="alertReplayChart" :chart="alertReplayChart"
              :panels="{ vol: true, macd: false, kdj: false, rsi: false }" />
            <div v-if="alertReplayFeatures.length" class="alert-replay-features">
              <b>触发时指标快照</b>
              <span v-for="[key, value] in alertReplayFeatures" :key="key">{{ key }}：{{ value ?? "—" }}</span>
            </div>
            <div v-if="alertReplaySourceCounts.length" class="hint">
              保存输入窗口：
              <span v-for="[name, count] in alertReplaySourceCounts" :key="name">{{ name }} {{ count }} 根； </span>
            </div>
            <el-empty v-else description="该快照没有可绘制的15分钟K线窗口" />
            <ul class="alert-replay-limitations">
              <li v-for="(note, index) in selectedAlertSnapshot.evidence.limitations" :key="index">{{ note }}</li>
            </ul>
          </template>
        </div>
      </el-dialog>
    </el-tab-pane>
    <el-tab-pane :label="`全市场（${total}）`" name="bonds">
      <div class="market-emotion" v-if="marketEmotion" aria-label="全市场涨跌统计">
        <div class="market-emotion-head">
          <b>全市场涨跌统计</b>
          <span class="hint">完整样本 {{ marketEmotion.sample_count }} 只 · 有效涨跌 {{ marketEmotion.valid_change_count }} 只 · 覆盖 {{ (marketEmotion.coverage_ratio * 100).toFixed(1) }}%</span>
          <span class="hint">缓存年龄 {{ marketEmotion.cache_age_seconds == null ? "未知" : `${marketEmotion.cache_age_seconds.toFixed(1)} 秒` }}</span>
          <span class="hint">缓存时间估算 {{ marketEmotion.snapshot_as_of_estimate || "未知" }}</span>
        </div>
        <div class="market-emotion-stats">
          <span class="market-up">上涨 {{ marketEmotion.up_count }}</span>
          <span class="market-down">下跌 {{ marketEmotion.down_count }}</span>
          <span>平盘 {{ marketEmotion.flat_count }}</span>
          <span>均涨跌 {{ marketEmotion.mean_change_pct == null ? "-" : `${marketEmotion.mean_change_pct.toFixed(2)}%` }}</span>
          <span>中位涨跌 {{ marketEmotion.median_change_pct == null ? "-" : `${marketEmotion.median_change_pct.toFixed(2)}%` }}</span>
        </div>
        <div class="hint">{{ marketEmotion.quality_note }} · 涨跌字段覆盖状态：{{ marketEmotion.quality_status }}</div>
      </div>
      <el-alert v-else-if="marketEmotionError" type="warning" :closable="false"
        :title="`全市场统计不可用：${marketEmotionError}`" style="margin-bottom:8px" />
      <!-- 过滤条件行（用户 2026-11-17）：板块/正股名称/涨幅/溢价率/换手率/退市警告，
           服务端过滤防抖 400ms；条件多时 flex-wrap 自适应换行 -->
      <div class="filter-bar">
        <el-select v-model="fSector" placeholder="板块" size="small" clearable filterable
                   style="width:130px">
          <el-option v-for="s in sectorOptions" :key="s" :value="s" :label="s" />
        </el-select>
        <el-input v-model="fStockName" placeholder="正股名称" size="small" clearable
                  style="width:110px" />
        <span class="f-label">涨幅%</span>
        <el-input-number v-model="fChgMin" size="small" :min="-100" :max="100"
                         placeholder="min" style="width:90px" controls-position="right" />
        <span class="f-sep">~</span>
        <el-input-number v-model="fChgMax" size="small" :min="-100" :max="100"
                         placeholder="max" style="width:90px" controls-position="right" />
        <span class="f-label">溢价率%</span>
        <el-input-number v-model="fPremMin" size="small" :min="-100" :max="1000"
                         placeholder="min" style="width:90px" controls-position="right" />
        <span class="f-sep">~</span>
        <el-input-number v-model="fPremMax" size="small" :min="-100" :max="1000"
                         placeholder="max" style="width:90px" controls-position="right" />
        <span class="f-label">换手%</span>
        <el-input-number v-model="fTurnMin" size="small" :min="0" :max="10000"
                         placeholder="min" style="width:90px" controls-position="right" />
        <span class="f-sep">~</span>
        <el-input-number v-model="fTurnMax" size="small" :min="0" :max="10000"
                         placeholder="max" style="width:90px" controls-position="right" />
        <el-checkbox v-model="fDelist" size="small">退市警告</el-checkbox>
        <el-button size="small" @click="resetFilters">重置</el-button>
      </div>
  <el-table :data="tableRows" size="small" @row-click="(b: BondRow) => openSideChart(b.code)"
            @sort-change="onSortChange">
    <el-table-column label="自选" width="44" align="center">
      <template #default="{ row }">
        <!-- 星标加自选（stop 防止触发行点击跳图）——与图表页同一状态 -->
        <span class="fav-col" :class="{ on: isFav(row.code) }" title="加自选/移出自选"
              @click.stop="toggleFav(row.code)">{{ isFav(row.code) ? "★" : "☆" }}</span>
      </template>
    </el-table-column>
    <el-table-column prop="code" label="代码" min-width="80" sortable="custom" />
    <el-table-column prop="name" label="名称" min-width="110" show-overflow-tooltip />
    <el-table-column label="现价" min-width="90" sortable="custom" prop="price">
      <template #default="{ row }">{{ row.price != null ? row.price.toFixed(3) : "-" }}</template>
    </el-table-column>
    <el-table-column label="涨幅" min-width="90" sortable="custom" prop="chg_pct">
      <template #default="{ row }"><PctText :value="row.chg_pct" /></template>
    </el-table-column>
    <el-table-column label="溢价率" min-width="95" sortable="custom" prop="premium">
      <template #default="{ row }"><PctText :value="row.premium" /></template>
    </el-table-column>
    <el-table-column label="双低" min-width="80" sortable="custom" prop="double_low">
      <template #default="{ row }">{{ row.double_low ?? "-" }}</template>
    </el-table-column>
    <el-table-column prop="rating" label="评级" min-width="60" />
    <el-table-column prop="industry" label="板块" min-width="150" show-overflow-tooltip>
      <template #default="{ row }">
        <span v-if="row.industry">{{ row.industry }}</span>
        <span v-else class="hint">-</span>
      </template>
    </el-table-column>
    <el-table-column label="换手%" min-width="80" sortable="custom" prop="turnover_amt_pct">
      <template #default="{ row }">{{ row.turnover_amt_pct ?? "-" }}</template>
    </el-table-column>
    <el-table-column label="临停" min-width="70">
      <template #default="{ row }">{{ row.halted ? (row.halted === 2 ? "停至14:57" : "临停") : "-" }}</template>
    </el-table-column>
  </el-table>
      <el-pagination layout="prev, pager, next, total" :total="total"
                     :page-size="pageSize" :current-page="page"
                     style="margin-top:8px; justify-content:flex-end"
                     @current-change="onPageChange" />
    </el-tab-pane>
    <el-tab-pane label="策略选券" name="selection">
      <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:8px">
        <el-select v-model="selectionProfile" size="small" style="width:180px">
          <el-option value="adaptive" label="宏观自适应" />
          <el-option value="value" label="价值优先" />
          <el-option value="defensive" label="防守优先" />
          <el-option value="momentum" label="正股动量" />
        </el-select>
        <el-button size="small" type="primary" :loading="selectionLoading" @click="loadSelection">刷新候选池</el-button>
        <el-button size="small" type="success" :disabled="!selectionSelectedCodes.length"
                   @click="sendSelectionToBacktest">用所选标的验证策略（{{ selectionSelectedCodes.length }}）</el-button>
        <span class="hint">15 分钟 MACD（仅已完成 Bar）</span>
        <el-button size="small" :loading="selectionMacdLoading" :disabled="!selectionRows.length"
                   @click="querySelectionMacd">查询 DIF &gt; DEA &gt; 0</el-button>
        <el-checkbox v-model="selectionMacdOnly" size="small"
                     :disabled="!Object.keys(selectionMacdResults).length">仅显示符合条件</el-checkbox>
        <span v-if="selectionMacdAsOf" class="hint">MACD 已完成 Bar 截止 {{ selectionMacdAsOf }}</span>
        <span class="hint">数据日期 {{ selectionAsOf || "-" }} · 市况 {{ selectionMacro?.trend || "-" }}
          · 建议仓位 {{ selectionMacro?.position_mult != null ? (selectionMacro.position_mult * 100).toFixed(0) + "%" : "-" }}
          · {{ selectionMacro?.vol_zone || "-" }}</span>
      </div>
      <el-alert type="info" :closable="false" style="margin-bottom:8px"
        title="选券排名只用于建立研究候选池，不是买入信号。实际入场还需日线结构、量能、正股联动和分钟级峰谷确认；数据覆盖率低的标的应谨慎复核。" />
      <el-alert v-if="selectionSnapshotNote" :type="selectionSnapshotNoteType" :closable="false"
        style="margin-bottom:8px" :title="selectionSnapshotNote" />
      <el-table :data="visibleSelectionRows" size="small" v-loading="selectionLoading"
                row-key="code" @selection-change="onSelectionChange"
                @row-click="(b: SelectionRow) => openSelectionRiskChart(b.code)">
        <el-table-column type="selection" width="42" />
        <el-table-column prop="code" label="代码" width="85" />
        <el-table-column prop="name" label="名称" min-width="110" />
        <el-table-column label="MACD" min-width="155">
          <template #default="{ row }">
            <template v-if="selectionMacdResults[row.code]?.status === 'ready'">
              <el-tag size="small" :type="selectionMacdResults[row.code]?.eligible ? 'success' : 'info'">
                {{ selectionMacdResults[row.code]?.eligible ? 'DIF &gt; DEA &gt; 0' : '不符合' }}
              </el-tag>
              <small class="hint">DIF {{ selectionMacdResults[row.code]?.dif?.toFixed(3) ?? '-' }} / DEA {{ selectionMacdResults[row.code]?.dea?.toFixed(3) ?? '-' }} · {{ selectionMacdResults[row.code]?.bar_time?.slice(5,16) ?? '-' }}</small>
            </template>
            <el-tag v-else-if="selectionMacdResults[row.code]?.status === 'degraded'" size="small" type="warning">数据有缺口</el-tag>
            <el-tag v-else-if="selectionMacdResults[row.code]?.status === 'unavailable'" size="small" type="warning">数据不足</el-tag>
            <span v-else class="hint">未查询</span>
          </template>
        </el-table-column>
        <el-table-column label="综合分" width="85" sortable>
          <template #default="{ row }">{{ row.score.toFixed(1) }}</template>
        </el-table-column>
        <el-table-column label="覆盖率" width="85">
          <template #default="{ row }">{{ (row.data_coverage * 100).toFixed(0) }}%</template>
        </el-table-column>
        <el-table-column label="双低" width="75">
          <template #default="{ row }">{{ row.double_low.toFixed(2) }}</template>
        </el-table-column>
        <el-table-column label="溢价率" width="85">
          <template #default="{ row }">{{ row.premium == null ? "-" : row.premium.toFixed(2) + "%" }}</template>
        </el-table-column>
        <el-table-column label="正股涨幅" width="90">
          <template #default="{ row }"><PctText :value="row.stock_chg" /></template>
        </el-table-column>
        <el-table-column prop="rating" label="评级" width="65" />
        <el-table-column label="策略适配" min-width="130">
          <template #default="{ row }">{{ row.strategy_fit.join(" / ") }}</template>
        </el-table-column>
        <el-table-column label="多因子来源" min-width="210">
          <template #default="{ row }">
            <el-tag v-for="source in (row.resonance_sources || [])" :key="source.key"
                    size="small" effect="plain" style="margin:2px"
                    :title="`因子分 ${source.score} · 权重 ${(source.weight * 100).toFixed(0)}% · 贡献 ${source.contribution}`">
              {{ source.label }}
            </el-tag>
            <span v-if="!row.resonance_sources?.length" class="hint">来源证据缺失</span>
          </template>
        </el-table-column>
        <el-table-column label="原因" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">{{ row.reasons.join("；") || "需人工复核因子覆盖" }}</template>
        </el-table-column>
        <el-table-column label="操作" width="80">
          <template #default="{ row }">
            <el-button size="small" type="primary" plain @click.stop="openSelectionRiskChart(row.code)">风控 K 线</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div style="display:flex; justify-content:space-between; align-items:center; margin:18px 0 8px">
        <b>历史选券快照</b>
        <el-button size="small" :loading="selectionHistoryLoading" @click="loadSelectionHistory">刷新历史</el-button>
      </div>
      <el-table :data="selectionHistory" size="small" v-loading="selectionHistoryLoading"
                row-key="captured_at">
        <el-table-column prop="snapshot_date" label="日期" width="110" />
        <el-table-column label="快照类型" width="100">
          <template #default="{ row }">{{ row.capture_phase === "post_close" ? "收盘后" : "盘中" }}</template>
        </el-table-column>
        <el-table-column prop="captured_at" label="保存时间" min-width="170" />
        <el-table-column label="候选数" width="80">
          <template #default="{ row }">{{ row.rows?.length || 0 }}</template>
        </el-table-column>
        <el-table-column label="操作" width="110">
          <template #default="{ row }">
            <el-button size="small" type="primary" plain @click.stop="viewSelectionSnapshot(row)">回看候选池</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-tab-pane>
    <!-- 自选 tab（用户 2026-11-17）：favorites → /api/bonds?codes=，星标增删即时同步 -->
    <el-tab-pane :label="`★ 自选（${favorites.length}）`" name="fav">
      <div v-if="favorites.length === 0" class="fav-guide">
        还没有自选券。加自选入口：① 全市场表行首 ☆ 列 ② 图表页大图标题栏「☆ 加自选」
        ③ 图表页侧栏列表行首 ☆。加完后本页自动出现。
      </div>

      <div v-if="favorites.length" class="fav-group-toolbar">
        <el-select v-model="favoriteGroupFilter" size="small" clearable placeholder="全部自选" style="width:150px">
          <el-option label="全部自选" value="" />
          <el-option label="未分组" value="__ungrouped__" />
          <el-option v-for="(codes, name) in favoriteGroups" :key="name"
                     :label="name + '（' + codes.length + '）'" :value="name" />
        </el-select>
        <el-input v-model="newFavoriteGroupName" size="small" maxlength="24"
                  placeholder="新分组名称" style="width:150px" @keyup.enter="createFavoriteGroup" />
        <el-button size="small" @click="createFavoriteGroup">创建分组</el-button>
        <el-button size="small" plain :disabled="!favoriteGroupFilter || favoriteGroupFilter === '__ungrouped__'"
                   @click="deleteFavoriteGroup">删除当前分组</el-button>
        <span class="hint">分组服务端持久化；持仓状态来自账户持仓接口</span>
      </div>
      <div v-if="favorites.length" class="fav-backtest-toolbar">
        <div class="hint">基于15分钟超跌反弹策略 · 下一根可执行Bar成交 · 当前自选 {{ favorites.length }} 只</div>
        <div class="fav-backtest-actions">
          <el-date-picker v-model="favoriteBacktestRange" type="daterange" value-format="YYYY-MM-DD"
            range-separator="至" start-placeholder="开始日期" end-placeholder="结束日期"
            size="small" :clearable="true" />
          <el-button type="primary" size="small" :loading="favoriteBacktestLoading"
            @click="runFavoriteBacktest">自选股策略回测</el-button>
        </div>
      </div>
      <el-table v-if="favorites.length" :data="visibleFavRows" size="small" v-loading="favLoading"
                @row-click="(b: BondRow) => openSideChart(b.code)">
        <el-table-column label="删" width="44" align="center">
          <template #default="{ row }">
            <span class="fav-col on" title="移出自选"
                  @click.stop="toggleFav(row.code)">★</span>
          </template>
        </el-table-column>
        <el-table-column prop="code" label="代码" min-width="80" />
        <el-table-column prop="name" label="名称" min-width="110" show-overflow-tooltip />
        <el-table-column label="分组" min-width="130">
          <template #default="{ row }">
            <el-select :model-value="favoriteGroupForCode(row.code)" size="small" clearable
                       placeholder="未分组" @change="(value: string) => setFavoriteGroup(row.code, value || '')">
              <el-option v-for="name in Object.keys(favoriteGroups)" :key="name" :label="name" :value="name" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="持仓联动" min-width="145">
          <template #default="{ row }">
            <div v-for="position in (watchPositionsByCode[row.code] || [])" :key="position.mode">
              <span>{{ position.mode === "live" ? "实盘" : "模拟" }} {{ position.num }}张</span>
              <span :class="position.pnl_pct != null && position.pnl_pct >= 0 ? 'up' : 'down'">
                {{ position.pnl_pct == null ? "盈亏未知" : position.pnl_pct.toFixed(2) + "%" }}
              </span>
            </div>
            <span v-if="!watchPositionsByCode[row.code]?.length" class="hint">未持仓</span>
          </template>
        </el-table-column>
        <el-table-column label="现价" min-width="90">
          <template #default="{ row }">{{ row.price != null ? row.price.toFixed(3) : "-" }}</template>
        </el-table-column>
        <el-table-column label="涨幅" min-width="90">
          <template #default="{ row }"><PctText :value="row.chg_pct" /></template>
        </el-table-column>
        <el-table-column label="溢价率" min-width="95">
          <template #default="{ row }"><PctText :value="row.premium" /></template>
        </el-table-column>
        <el-table-column label="双低" min-width="80">
          <template #default="{ row }">{{ row.double_low ?? "-" }}</template>
        </el-table-column>
        <el-table-column prop="rating" label="评级" min-width="60" />
        <el-table-column prop="industry" label="板块" min-width="150" show-overflow-tooltip />
        <el-table-column label="换手%" min-width="80">
          <template #default="{ row }">{{ row.turnover_amt_pct ?? "-" }}</template>
        </el-table-column>
        <el-table-column label="操作" min-width="100">
          <template #default="{ row }">
            <el-button size="small" type="primary" plain @click="openSideChart(row.code)">看图</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-dialog v-model="favoriteBacktestVisible" title="自选转债策略回测" width="min(1120px, 94vw)"
        top="5vh" destroy-on-close>
        <div v-loading="favoriteBacktestLoading" class="fav-backtest-result">
          <template v-if="favoriteBacktest">
            <el-alert type="info" :closable="false" show-icon
              title="15分钟超跌反弹策略；按收盘确认、下一根可执行Bar成交；日末权益盯市。结果为历史模拟，不代表未来收益。" />
            <div class="hint">组合初始权益：{{ Number(favoriteBacktest.summary?.portfolio_initial_equity || 0).toLocaleString() }}（每只成功回测转债独立分配 {{ Number(favoriteBacktest.cash_per_bond || 0).toLocaleString() }}；不做每日再平衡）</div>
            <div class="fav-bt-metrics">
              <div><span>成功回测</span><b>{{ favoriteBacktest.summary?.loaded }}/{{ favoriteBacktest.summary?.requested }}</b></div>
              <div><span>等权组合区间收益</span><b :class="Number(favoriteBacktest.summary?.portfolio_total_return) >= 0 ? 'up' : 'down'">{{ formatReturn(favoriteBacktest.summary?.portfolio_total_return) }}</b></div>
              <div><span>组合期末权益</span><b>{{ Number(favoriteBacktest.summary?.portfolio_final_equity || 0).toLocaleString() }}</b></div>
              <div><span>上涨/下跌交易日</span><b>{{ favoriteBacktest.summary?.positive_days || 0 }} / {{ favoriteBacktest.summary?.negative_days || 0 }}</b></div>
            </div>
            <h4>单券策略表现</h4>
            <el-table :data="favoriteBacktest.results" size="small" stripe max-height="260">
              <el-table-column prop="code" label="转债代码" width="95" />
              <el-table-column label="区间收益" width="100" align="right"><template #default="{ row }">{{ formatReturn(row.metrics?.period_total_return ?? row.metrics?.total_return) }}</template></el-table-column>
              <el-table-column label="最大回撤" width="100" align="right"><template #default="{ row }">{{ formatReturn(row.metrics?.period_max_drawdown ?? row.metrics?.max_drawdown) }}</template></el-table-column>
              <el-table-column label="交易次数" width="85" align="right"><template #default="{ row }">{{ row.metrics?.trades ?? 0 }}</template></el-table-column>
              <el-table-column label="胜率" width="85" align="right"><template #default="{ row }">{{ formatReturn(row.metrics?.win_rate) }}</template></el-table-column>
              <el-table-column label="信号数" width="75" align="right"><template #default="{ row }">{{ row.signal_count ?? 0 }}</template></el-table-column>
              <el-table-column label="数据区间" min-width="150"><template #default="{ row }">{{ row.data_range?.join(" ~ ") || "-" }}</template></el-table-column>
            </el-table>
            <h4>逐日收益率（等权组合及单券）</h4>
            <el-table :data="favoriteBacktest.daily_rows || []" size="small" stripe max-height="300">
              <el-table-column prop="date" label="交易日" width="110" fixed />
              <el-table-column label="组合日收益" width="110" align="right">
                <template #default="{ row }"><span :class="Number(row.daily_return) >= 0 ? 'up' : 'down'">{{ formatReturn(row.daily_return) }}</span></template>
              </el-table-column>
              <el-table-column label="组合日盈亏" width="110" align="right"><template #default="{ row }">{{ Number(row.daily_pnl || 0).toFixed(2) }}</template></el-table-column>
              <el-table-column v-for="item in favoriteBacktest.results" :key="item.code" :label="item.code" min-width="95" align="right">
                <template #default="{ row }"><span :class="Number(row.by_code?.[item.code] || 0) >= 0 ? 'up' : 'down'">{{ row.by_code?.[item.code] != null ? formatReturn(row.by_code[item.code]) : "-" }}</span></template>
              </el-table-column>
            </el-table>
            <div v-if="favoriteBacktest.skipped?.length" class="fav-bt-skipped">
              <b>未纳入回测（数据不足或策略预热失败）</b>
              <span v-for="item in favoriteBacktest.skipped" :key="item.code">{{ item.code }}：{{ item.reason }}</span>
            </div>
            <p class="hint">{{ favoriteBacktest.risk_note }}</p>
          </template>
          <el-empty v-else-if="!favoriteBacktestLoading" description="暂无回测结果" />
        </div>
      </el-dialog>
    </el-tab-pane>
  </el-tabs>
  </div>

  <!-- 右侧K线快览（用户建议 #2）：表格点「看图」原地展开，不离开预警中心；
       完整四图仍可一键跳图表详情页 -->
  <el-card v-if="sideCode" class="side-chart" shadow="never" v-loading="sideLoading">
    <div class="sc-head">
      <b class="sc-name">{{ sideQuad?.info?.bond_name || sideCode }}</b>
      <span class="sc-code">{{ sideCode }}</span>
      <span class="sc-price">{{ sideQuad?.info?.bond_price != null
        ? sideQuad.info.bond_price.toFixed(3) : "-" }}</span>
      <PctText :value="sideQuad?.info?.bond_chg ?? null" />
      <el-radio-group v-model="sidePeriod" size="small" class="sc-periods">
        <el-radio-button v-for="p in sidePeriods" :key="p.v" :value="p.v">{{ p.label }}</el-radio-button>
      </el-radio-group>
      <el-button size="small" text type="primary" @click="gotoChart(sideCode)">完整图表</el-button>
      <el-button size="small" text @click="closeSideChart">✕ 收起</el-button>
    </div>
    <div class="sc-body">
      <div class="sc-legend hint">策略信号（非成交） · 峰谷/支撑阻力为结构参考 · 实盘成交尚未接入此图</div>
      <EastMoneyPanels :chart="sideQuad?.charts?.bond" :swings="sideSwings" :sr-lines="sideSrLines" />
    </div>
  </el-card>
  </div>
</template>

<style scoped>
.label { font-size: 12px; color: var(--el-text-color-secondary); }
.value { font-size: 22px; font-weight: 700; }
.sub { font-size: 12px; color: var(--el-text-color-secondary); margin-top: 4px; }
.hint { font-size: 12px; color: var(--el-text-color-secondary); }
.err { font-size: 12px; color: var(--el-color-danger); }
.market-health-alerts { margin:10px 0 12px; padding:10px 12px; border:1px solid var(--el-border-color); border-radius:8px; display:flex; flex-direction:column; gap:8px; }
.market-health-head { display:flex; align-items:center; gap:12px; }
.market-health-alert-row { display:grid; grid-template-columns:auto minmax(120px,1fr) minmax(100px,1fr); gap:6px 10px; align-items:center; width:100%; padding:8px; text-align:left; border:1px solid var(--el-border-color-lighter); border-radius:6px; background:var(--el-fill-color-blank); color:var(--el-text-color-primary); cursor:pointer; }
.market-health-alert-row:hover { border-color:var(--el-color-primary); }
.market-health-alert-row small { grid-column:2 / 4; color:var(--el-text-color-secondary); overflow-wrap:anywhere; }
.market-health-alert-row .hint { grid-column:1 / 4; text-align:right; }
/* 分栏布局：左=预警中心主区，右=K线快览（sticky 跟随滚动） */
.home-split { display: flex; gap: 12px; align-items: flex-start; }
.home-main { flex: 1; min-width: 0; }
.side-chart { width: 46%; min-width: 420px; max-width: 820px; flex-shrink: 0;
  position: sticky; top: 12px; height: calc(100vh - 130px);
  display: flex; flex-direction: column; }
.side-chart :deep(.el-card__body) { flex: 1; min-height: 0; padding: 6px;
  display: flex; flex-direction: column; }
.sc-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 2px 4px 6px; flex-shrink: 0; }
.sc-name { font-size: 14px; }
.sc-code { font-size: 12px; color: var(--el-text-color-secondary); }
.sc-price { font-size: 14px; font-weight: 700; font-variant-numeric: tabular-nums; }
.sc-periods { margin-left: auto; }
.sc-body { flex: 1; min-height: 0; }
.sc-legend { padding: 2px 4px 5px; }
/* 预警流行背景色（用户建议 #4）：买入淡红/卖出淡绿/其余淡灰，hover 加深 */
:deep(.el-table .row-buy td.el-table__td) { background: rgba(231, 76, 60, 0.07); }
:deep(.el-table .row-sell td.el-table__td) { background: rgba(39, 174, 96, 0.07); }
:deep(.el-table .row-neutral td.el-table__td) { background: rgba(148, 163, 184, 0.05); }
:deep(.el-table .row-buy:hover > td.el-table__td) { background: rgba(231, 76, 60, 0.16); }
:deep(.el-table .row-sell:hover > td.el-table__td) { background: rgba(39, 174, 96, 0.16); }
:deep(.el-table .row-neutral:hover > td.el-table__td) { background: rgba(148, 163, 184, 0.12); }
/* 全市场表自选星标列：金色实心=已自选 */
.fav-col { cursor: pointer; font-size: 14px; color: var(--el-text-color-placeholder);
  user-select: none; }
.fav-col.on { color: #f1c40f; }
.fav-col:hover { transform: scale(1.2); }
/* 过滤条件行：紧凑 flex，窄屏自动换行 */
.market-emotion { border: 1px solid var(--el-border-color-lighter); border-radius: 8px;
  padding: 8px 10px; margin-bottom: 10px; display: flex; flex-direction: column; gap: 6px; }
.market-emotion-head, .market-emotion-stats { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
.market-emotion-stats { font-size: 13px; font-variant-numeric: tabular-nums; }
.market-up { color: #e74c3c; } .market-down { color: #27ae60; }
.filter-bar { display: flex; gap: 6px; align-items: center; flex-wrap: wrap;
  margin-bottom: 8px; }
.f-label { font-size: 12px; color: var(--el-text-color-secondary); margin-left: 4px; }
.f-sep { color: var(--el-text-color-placeholder); font-size: 12px; }
.alert-replay { min-height:220px; margin-top:12px; }
.alert-replay-limitations { color:var(--el-text-color-secondary); font-size:12px; line-height:1.7; }
.alert-replay-features { display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin:8px 0; font-size:12px; }
.alert-replay-features span { padding:2px 6px; border:1px solid var(--el-border-color-lighter); border-radius:4px; font-variant-numeric:tabular-nums; }
.fav-group-toolbar { display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin:0 0 8px; }
.fav-backtest-toolbar { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; margin:0 0 10px; }
.fav-backtest-actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.fav-backtest-result { min-height:120px; }
.fav-bt-metrics { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin:14px 0; }
.fav-bt-metrics > div { border:1px solid var(--el-border-color-lighter); border-radius:8px; padding:10px; display:flex; flex-direction:column; gap:6px; min-width:0; }
.fav-bt-metrics span { color:var(--el-text-color-secondary); font-size:12px; }
.fav-bt-metrics b { font-size:18px; font-variant-numeric:tabular-nums; }
.fav-backtest-result h4 { margin:14px 0 8px; }
.fav-bt-skipped { display:flex; flex-direction:column; gap:4px; margin-top:12px; color:var(--el-color-warning); font-size:12px; }
@media (max-width:760px) { .fav-bt-metrics { grid-template-columns:repeat(2,minmax(0,1fr)); } }
.fav-guide { font-size: 13px; color: var(--el-text-color-secondary);
  padding: 24px 16px; line-height: 2; }
</style>
