<script setup lang="ts">
/** 交易下单（旧 trade tab）：三步流——选券带现价 → estimate 确认（张数/金额/费用）
    → 执行读回三态反馈。持仓表陈旧置灰、委托表挂单时长、实盘红色大条（UX D1-D4 落地）。
    顶部客户端状态条+快捷指令：闭环走查补齐（复用 stores/client 与 /api/client/hotkey）。 */
import { computed, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { ElMessage, ElMessageBox } from "element-plus";
import { apiDelete, apiGet, apiPost } from "@/api/http";
import type { TradePosition, TradeStatus } from "@/api/types";
import { usePolling } from "@/composables/usePolling";
import { useMarketStore } from "@/stores/market";
import { useClientStore } from "@/stores/client";
import PctText from "@/components/PctText.vue";
import ConvertibleBondSelector from "@/components/ConvertibleBondSelector.vue";

const market = useMarketStore();
const client = useClientStore();

// ---- 客户端状态条（交易前确认行情/交易登录；完整三步引导在「持仓同步」页） ----
async function clientAction(name: "launch" | "open-trade") {
  const busyText = name === "launch" ? "启动客户端" : "打开交易界面";
  try {
    const r = (await client.action(name)) as { msg?: string; ok?: boolean } | undefined;
    ElMessage({ message: r?.msg || `${busyText}已执行`, type: r?.ok ? "success" : "warning" });
  } catch (e) {
    ElMessage.error(`${busyText}失败：${(e as Error).message}`);
  }
  client.pollStatus();
}

// ---- 客户端快捷指令（键盘精灵，白名单由后端校验） ----
const HOTKEYS: { keys: string; label: string }[] = [
  { keys: "21", label: "闪买面板" }, { keys: "23", label: "闪卖面板" },
  { keys: "65", label: "沪债券涨幅" },
  { keys: "66", label: "深债券涨幅" }, { keys: "302", label: "概念板块" },
];
const HOTKEY_GROUPS: { label: string; commands: { keys: string; label: string }[] }[] = [
  {
    label: "交易入口",
    commands: [
      { keys: "24", label: "买入委托面板" }, { keys: "26", label: "卖出委托面板" },
      { keys: "12", label: "委托下单入口 (F12)" },
    ],
  },
  {
    label: "自选与行情",
    commands: [
      { keys: "06", label: "自选股 (F6)" },
      ...Array.from({ length: 9 }, (_, i) => ({ keys: `06${i + 1}`, label: `自选股${i + 1}` })),
      { keys: "03", label: "上证指数走势 (F3)" }, { keys: "04", label: "深证成指走势 (F4)" },
      ...[
        ["1", "上证A股"], ["2", "上证B股"], ["3", "深证A股"], ["4", "深证B股"],
        ["5", "上证债券"], ["6", "深证债券"], ["7", "上证基金"], ["8", "深证基金"], ["9", "北证A股"],
      ].map(([keys, label]) => ({ keys, label: `${label}行情` })),
    ],
  },
  {
    label: "排行与板块",
    commands: [
      { keys: "30", label: "全部板块列表" },
      { keys: "301", label: "行业板块" }, { keys: "302", label: "概念板块" },
      { keys: "303", label: "地区板块" },
      ...[
        ["60", "沪深两市"], ["61", "上证A股"], ["62", "上证B股"], ["63", "深证A股"],
        ["64", "深证B股"], ["65", "上证债券"], ["66", "深证债券"],
        ["67", "上证基金"], ["68", "深证基金"], ["69", "北证A股"],
        ["80", "沪深两市"], ["81", "上证A股"], ["82", "上证B股"], ["83", "深证A股"],
        ["84", "深证B股"], ["85", "上证债券"], ["86", "深证债券"], ["87", "创业板"],
      ].map(([keys, label]) => ({ keys, label: `${label}${Number(keys) < 70 ? "涨幅排行" : "综合排行"}` })),
    ],
  },
  {
    label: "资料与工具",
    commands: [
      { keys: "01", label: "个股成交明细 (F1)" }, { keys: "02", label: "个股当日分价 (F2)" },
      { keys: "05", label: "切换K线/分时图 (F5)" }, { keys: "07", label: "高级选股 (F7)" },
      { keys: "09", label: "个股深度资料 (F9)" }, { keys: "10", label: "个股基本资料 (F10)" },
      { keys: "ZCPM", label: "增仓排名" }, { keys: "ZJLX", label: "资金流向" },
      { keys: "YBZX", label: "研报中心" }, { keys: "YLYC", label: "盈利预测" },
      { keys: "CWSJ", label: "财务数据" }, { keys: "XGQ", label: "选股器" },
    ],
  },
];
async function sendHotkey(keys: string) {
  try {
    const r = (await client.hotkey(keys)) as { msg?: string; ok?: boolean } | undefined;
    ElMessage({ message: r?.msg || "指令已发送", type: r?.ok ? "success" : "warning" });
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
}

const route = useRoute();
const fromAdvisor = computed(()=>route.query.from==="advisor");
const status = ref<TradeStatus | null>(null);
const offline = ref(false);
const positions = ref<TradePosition[]>([]);
const positionsError = ref("");
const orders = ref<{ ts: string; mode: string; side: string; code: string; name: string;
                     ratio: string; status: string; msg: string; pending?: boolean }[]>([]);
const code = ref("");
const ratio = ref("1/4");
const ratioExplicit = ref(false);
const submitting = ref(false);
const pickedName = ref("");
const stoplossEnabled = ref(false);
const stoplossPct = ref(2);
const stoplossDirty = ref(false);

const isLive = computed(() => status.value?.mode === "live");
watch(code, () => { ratioExplicit.value = false; });

async function loadStatus() {
  try {
    status.value = await apiGet<TradeStatus>("/api/trade/status");
    if (!stoplossDirty.value) {
      stoplossEnabled.value = status.value.stoploss_enabled;
      stoplossPct.value = status.value.stoploss_pct;
    }
    offline.value = false;
  } catch {
    offline.value = true;   // D4：轮询失败 → 离线态可见 + 禁用下单
  }
}

async function loadPositions() {
  try {
    positions.value = await apiGet<TradePosition[]>("/api/trade/positions");
    positionsError.value = "";
  } catch (e) {
    // 保留最后一次成功的持仓快照；不能把接口故障伪装成「空仓」。
    positionsError.value = (e as Error).message || "持仓读取失败";
  }
}

function staleRowClass(d: { row: TradePosition }): string {
  return (d.row.stale_seconds ?? Number.POSITIVE_INFINITY) > 300 ? "stale-row" : "";
}

async function loadOrders() {
  orders.value = await apiGet<typeof orders.value>("/api/trade/orders").catch(() => []);
}

async function toggleMode(checked: boolean) {
  if (checked && !(await ElMessageBox.confirm(
      "开启实盘模式？下单将真实操作东方财富客户端账户资金！确认开启？", "实盘确认",
      { type: "warning" }).then(() => true).catch(() => false))) {
    status.value && (status.value.mode = "paper");
    return;
  }
  try {
    await apiPost("/api/trade/mode", { mode: checked ? "live" : "paper", confirm: checked });
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  loadStatus();
}

async function submit(side: "buy" | "sell", targetCode = code.value, targetName = pickedName.value) {
  if (fromAdvisor.value) { ElMessage.warning("风控推演草稿只读，请独立核验并重新创建委托"); return; }
  if (!/^\d{6}$/.test(targetCode)) { ElMessage.warning("请选择转债"); return; }
  if (side === "buy") ratioExplicit.value = false;
  // D1：下单前实时取状态——拿不到/被占用绝不发单
  try {
    status.value = await apiGet<TradeStatus>("/api/trade/status");
  } catch (e) {
    ElMessage.error("无法获取交易状态，已阻止下单：" + (e as Error).message);
    return;
  }
  if (status.value.busy) { ElMessage.warning("客户端正被占用，请稍后再下单"); return; }
  if (side === "sell" && !ratioExplicit.value) {
    ElMessage.warning("请先选择本次卖出的仓位比例（防止误全仓）");
    return;
  }
  // D3：确认框带现价/张数/金额/费用
  let estLine = "";
  let estimatedPrice: number | null = null;
  const live = isLive.value;
  try {
    const est = await apiPost<{ price: number | null; num: number | null;
                                amount: number | null; fee: number | null; basis: string;
                                max_slippage_pct?: number;
                                source_age_seconds?: number | null;
                                max_quote_age_seconds?: number;
                                lifecycle?: { block_buy: boolean; block_sell: boolean;
                                  blockers: string[]; status: string } | null }>(
      "/api/trade/estimate", { side, code: targetCode, ratio: ratio.value });
    if (live && ((side === "buy" && est.lifecycle?.block_buy)
        || (side === "sell" && est.lifecycle?.block_sell))) {
      const reasons = est.lifecycle?.blockers?.join("；") || "生命周期状态不满足实盘交易条件";
      ElMessage.error("生命周期风险门禁已阻止下单：" + reasons);
      return;
    }
    if (est.price != null && Number.isFinite(est.price) && est.num != null) {
      estimatedPrice = est.price;
      const guard = est.max_slippage_pct != null
        ? `；偏离预估价超过 ${(est.max_slippage_pct * 100).toFixed(2)}% 自动拒单` : "";
      const quoteAge = est.source_age_seconds == null
        ? "行情源最近成功时间未知"
        : `行情源最近成功 ${est.source_age_seconds.toFixed(1)}秒前`;
      estLine = `\n现价 ${est.price.toFixed(3)} × ${est.num} 张 ≈ ${est.amount?.toFixed(0) ?? "?"} 元（费用约 ${est.fee?.toFixed(2) ?? "?"} 元）；${quoteAge}${guard}`;
    }
  } catch { /* 价格估算失败时由下面的实盘安全闸阻止下单 */ }
  if (live && estimatedPrice == null) {
    ElMessage.error("无法取得有效预估价格，已阻止实盘下单");
    return;
  }
  if (!(await ElMessageBox.confirm(
      `${live ? "【实盘】" : "【模拟】"}${side === "buy" ? "买入" : "卖出"} ${targetName || targetCode}（${targetCode}），仓位 ${ratio.value}。${estLine}\n确认下单？`,
      "下单确认", { type: live ? "warning" : "info" }).then(() => true).catch(() => false))) return;
  submitting.value = true;   // D2：执行期间按钮锁（全局遮罩由客户端 busy 状态驱动）
  try {
    const d = await apiPost<{ msg: string; ok?: boolean;
                              verify_status?: "confirmed" | "failed" | "unverified" }>(
      "/api/trade/order",
      { side, code: targetCode, ratio: ratio.value, confirm: true,
        ...(estimatedPrice != null ? { price: estimatedPrice } : {}) });
    // 实盘只有后端读回唯一匹配的新增委托才允许显示成功；委托确认不等于成交。
    if (d.ok === true && (!live || d.verify_status === "confirmed")) {
      const reconcile = live && side === "buy"
        ? "；若已成交，请到「持仓同步」页同步持仓并导入止损监控" : "";
      ElMessage.success((d.msg || "委托已确认") + reconcile);
    } else if (live && d.verify_status === "unverified") {
      // 未确认状态必须持续醒目提示，且明确禁止用户因不确定而重复点击下单。
      await ElMessageBox.alert(
        (d.msg || "客户端未能确认本次委托状态。") +
        "\n请立即打开东方财富客户端核对当日委托；核对前不要重复下单。",
        "委托状态未确认", {
          type: "warning", confirmButtonText: "我已知晓",
          closeOnClickModal: false, closeOnPressEscape: false,
        });
    } else {
      ElMessage.error(d.msg || "委托未确认或已被拒绝，未报告为成功");
    }
  } catch (e) {
    ElMessage.error((e as Error).message);
  } finally {
    submitting.value = false;
    if (side === "sell") ratioExplicit.value = false;
    loadStatus(); loadPositions(); loadOrders();
  }
}

async function delPos(p: TradePosition) {
  if (!(await ElMessageBox.confirm(`删除${p.mode === "live" ? "实盘" : "模拟"}持仓 ${p.code}？（仅删除对应模式的本地登记，不影响真实账户）`)
      .then(() => true).catch(() => false))) return;
  await apiDelete(`/api/trade/positions/${p.code}?mode=${p.mode}`);
  loadPositions();
}

/** 从「持仓同步」页最近一次客户端同步导入真实持仓（live 以客户端为准覆盖）。
 *  这是止损监控唯一真实持仓来源：没有它监控表只会停留在陈旧登记。 */
async function importEmPositions() {
  try {
    const d = await apiPost<{ ok?: boolean; msg?: string }>(
      "/api/trade/positions/import-em", {});
    ElMessage.success(d.msg || "已导入");
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
  loadPositions();
}

async function saveStoploss() {
  try {
    await apiPost("/api/trade/stoploss", {
      enabled: stoplossEnabled.value, pct: stoplossPct.value,
    });
    stoplossDirty.value = false;
    ElMessage.success("止损设置已保存");
    await loadStatus();
  } catch (e) {
    ElMessage.error((e as Error).message);
  }
}

onMounted(() => {
  if (fromAdvisor.value) return;
  // 图表页「下单」直达预填（旧 stopSell 跨页 DOM 直改的 router 化替代）
  if (route.query.code) {
    code.value = String(route.query.code);
    pickedName.value = String(route.query.name || "");
    // 卖出直达（止损「立即卖出」/图表浮层「卖出」）：提示补选仓位比例——防误全仓仍需显式选
    if (route.query.action === "sell") {
      ElMessage.info(`已预填卖出目标 ${code.value} ${pickedName.value}：选择仓位比例后点「卖出」`);
    } else if (route.query.action === "buy") {
      ElMessage.info(`已预填买入目标 ${code.value} ${pickedName.value}：确认仓位比例后点「买入」`);
    }
  }
  // 全市场列表是选券搜索的数据源：直进交易页（预警流/止损条带下单直达）时
  // 没有任何页面加载过它，搜索下拉为空、预填回显也映射不出名称
  market.loadBonds().catch(() => { /* 行情列表不可用时仍可手工输码下单 */ });
  loadStatus(); loadPositions(); loadOrders();
  usePolling(() => loadStatus(), 5000).start();
  usePolling(() => loadPositions(), 5000).start();
  usePolling(() => loadOrders(), 5000).start();
});
</script>

<template>
  <el-alert v-if="fromAdvisor" type="warning" :closable="false" title="风控师推演草稿 · 仅供复核，已禁用此页下单">
    {{ route.query.name }} {{ route.query.code }} · {{ route.query.intent==='sell'?'减仓参考':'买入观察' }}
    · 参考价 {{ route.query.reference }} · 数量 {{ route.query.quantity || '待评估' }} 张 · 截至 {{ route.query.at }}
    <el-button link type="primary" @click="$router.back()">返回风控师</el-button>
  </el-alert>
  <template v-if="!fromAdvisor">
  <el-alert v-if="offline" type="error" :closable="false"
            title="服务连接失败：数据可能过期，已暂停下单（恢复后自动可用）" style="margin-bottom:8px" />
  <el-alert v-if="isLive" type="warning" :closable="false
            " title="当前为实盘模式：下单将真实操作东方财富客户端！每单仍需确认，止损只提醒不自动卖。"
            style="margin-bottom:8px" />

  <!-- 客户端状态条 + 快捷指令（闭环走查补齐：交易前确认客户端，指令直达键盘精灵） -->
  <el-card shadow="never" style="margin-bottom:12px">
    <div style="display:flex; gap:12px; align-items:center; flex-wrap:wrap">
      <el-tag :type="client.phaseType" effect="dark" size="small">客户端：{{ client.phaseLabel }}</el-tag>
      <el-button v-if="client.status?.phase === 'closed'" size="small" @click="clientAction('launch')">
        启动客户端</el-button>
      <el-button v-if="client.status?.phase && client.status.phase !== 'closed'"
                 size="small" @click="clientAction('open-trade')">打开交易界面 (F12)</el-button>
      <span class="label" style="opacity:.7">完整登录引导（含自动登录开关）在「持仓同步」页</span>
    </div>
    <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-top:8px">
      <span class="label">客户端快捷指令：</span>
      <el-button v-for="hk in HOTKEYS" :key="hk.keys" size="small" plain
                 @click="sendHotkey(hk.keys)">{{ hk.label }} ({{ hk.keys }})</el-button>
      <el-dropdown v-for="group in HOTKEY_GROUPS" :key="group.label" trigger="click"
                   @command="sendHotkey">
        <el-button size="small" plain>{{ group.label }} ▾</el-button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item v-for="hk in group.commands" :key="hk.keys" :command="hk.keys">
              {{ hk.label }} ({{ hk.keys }})
            </el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </div>
    <div class="label" style="margin-top:6px; opacity:.72">
      快捷指令仅用于行情导航或打开界面；撤单执行、市价委托、盘口价下单及条件单暂不开放。
    </div>
  </el-card>

  <el-card shadow="never" style="margin-bottom:12px">
    <div style="display:flex; gap:16px; align-items:center; flex-wrap:wrap">
      <div style="flex:1; min-width:280px">
        <div class="label">转债（搜索选择）</div>
        <ConvertibleBondSelector v-model="code" mode="single" :show-status-filter="false" placeholder="选择在市可转债" @select="(b) => (pickedName = b?.name || '')" />
        <div v-if="pickedName" class="label">{{ pickedName }} {{ code }}</div>
      </div>
      <div>
        <div class="label">仓位比例</div>
        <el-select v-model="ratio" style="width:110px" @change="ratioExplicit = true">
          <el-option v-for="r in ['1/4', '1/3', '1/2', '1']" :key="r" :value="r" :label="r" />
        </el-select>
      </div>
      <el-button type="danger" :disabled="offline || submitting" @click="submit('buy')">买入</el-button>
      <el-button type="success" :disabled="offline || submitting" @click="submit('sell')">卖出</el-button>
    </div>
  </el-card>

  <el-card shadow="never" style="margin-bottom:12px">
    <div style="display:flex; gap:12px; align-items:center">
      <span>止损监控（仅提醒）</span>
      <el-switch id="slEnabled" v-model="stoplossEnabled" @change="stoplossDirty = true" />
      <span>亏损超过</span>
      <el-input-number id="slPct" v-model="stoplossPct" :min="0.1" :max="30" :step="0.5"
                       size="small" @change="stoplossDirty = true" />
      <span>%</span>
      <el-button size="small" @click="saveStoploss">保存</el-button>
      <el-switch :model-value="status?.mode === 'live'" active-text="实盘"
                 inline-prompt @change="(v: string | number | boolean) => toggleMode(!!v)" />
    </div>
  </el-card>

  <h3>持仓（live + paper）
    <el-button size="small" type="primary" plain style="margin-left:8px"
               @click="importEmPositions">从持仓同步导入</el-button>
  </h3>
  <el-alert v-if="positionsError" type="warning" :closable="false"
            :title="`持仓数据刷新失败：${positionsError}。当前保留的是上次成功读取的数据，请勿据此直接下单。`"
            style="margin-bottom:8px" />
  <el-table :data="positions" size="small" :row-class-name="staleRowClass">
    <el-table-column prop="code" label="代码" width="80" />
    <el-table-column prop="name" label="名称" width="110" />
    <el-table-column label="模式" width="70">
      <template #default="{ row }">
        <el-tag :type="row.mode === 'live' ? 'danger' : 'info'" size="small">{{ row.mode }}</el-tag>
      </template>
    </el-table-column>
    <el-table-column prop="cost" label="成本" width="80" />
    <el-table-column prop="num" label="数量" width="70" />
    <el-table-column label="现价" width="90">
      <template #default="{ row }">{{ row.price != null ? row.price.toFixed(3) : "-" }}</template>
    </el-table-column>
    <el-table-column label="盈亏%">
      <template #default="{ row }"><PctText :value="row.pnl_pct" /></template>
    </el-table-column>
    <el-table-column label="止损价" width="90">
      <template #default="{ row }">{{ row.stop_price.toFixed(3) }}</template>
    </el-table-column>
    <el-table-column label="操作" width="150">
      <template #default="{ row }">
        <el-button v-if="row.stale_seconds != null && row.stale_seconds <= 300 && row.price != null" size="small"
                   type="warning" plain @click="submit('sell', row.code, row.name)">卖出</el-button>
        <el-button size="small" @click="delPos(row)">删除</el-button>
      </template>
    </el-table-column>
  </el-table>

  <h3>委托记录</h3>
  <el-table :data="orders" size="small" empty-text="暂无订单记录">
    <el-table-column label="时间" width="150">
      <template #default="{ row }">{{ row.ts }}{{ row.pending ? "（在途）" : "" }}</template>
    </el-table-column>
    <el-table-column label="模式" width="70">
      <template #default="{ row }">
        <el-tag :type="row.mode === 'live' ? 'danger' : 'info'" size="small">{{ row.mode }}</el-tag>
      </template>
    </el-table-column>
    <el-table-column label="方向" width="70">
      <template #default="{ row }: { row: { side: string } }">
        <span :class="row.side === 'buy' ? 'pct-up' : 'pct-down'">{{ row.side === "buy" ? "买入" : "卖出" }}</span>
      </template>
    </el-table-column>
    <el-table-column prop="code" label="代码" width="80" />
    <el-table-column prop="ratio" label="仓位" width="60" />
    <el-table-column prop="status" label="状态" width="110" />
    <el-table-column prop="msg" label="备注" show-overflow-tooltip />
  </el-table>
  </template>
</template>

<style scoped>
.label { font-size: 12px; color: var(--el-text-color-secondary); }
</style>
