<script setup lang="ts">
import ConvertibleBondSelector from "@/components/ConvertibleBondSelector.vue";
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import { freshnessSummary, freshness } from "@/utils/riskFreshness";
import { apiGet, ApiError } from "@/api/http";
import type { MinutePeriod } from "@/utils/swing";
import { useRoute } from "vue-router";
import PriceStructure from "@/components/PriceStructure.vue";
import { Refresh, FirstAidKit } from "@element-plus/icons-vue";
import RiskTrial from "@/components/RiskTrial.vue";
import CB5MGateSlot from "@/components/CB5MGateSlot.vue";
import T0SellRiskCard from "@/components/T0SellRiskCard.vue";
import EntryGate15mCard from "@/components/EntryGate15mCard.vue";
import { amount, assessAccount, displayTime, ledgerNames, listAccounts,
  getMarketDataHealth, getMarketDataDiagnostics,
  type Account, type Intent, type RiskReport, type MarketHealthSnapshot,
  type MarketHealthComponent, type MarketHealthDiagnostic, type RiskReadOnlyCards,
  getRiskReadOnlyCards } from "@/api/risk";

const route = useRoute();
const structure = ref<InstanceType<typeof PriceStructure>>();
const initialCode = computed(() => String(route.query.code || ordered.value[0]?.code || ""));
const accounts = ref<Account[]>([]);
const unavailable = ref<string[]>([]);
const selected = ref("");
const report = ref<RiskReport>();
const riskCards = ref<RiskReadOnlyCards>();
const riskCardsError = ref("");
const busy = ref(true);
const error = ref("");
const tab = ref("checks");
const filter = ref("");
const intent = ref<Intent>({ code: "", quantity: 10 });
const keyOf = (a: Account) => a.ledger_type + "/" + a.account_id;
const account = computed(() => accounts.value.find(a => keyOf(a) === selected.value));
const live = computed(() => report.value?.ledger_type === "live_account");
const manual = computed(() => report.value?.ledger_type === "manual_paper");
const rules = computed(() => report.value?.rule_results || []);
const visibleRules = computed(() => rules.value.filter(r => !filter.value || r.code === filter.value));
const drawer = ref(false);
const sortBy = ref("风险");
const timesOpen=ref(false);
const marketHealth = ref<MarketHealthSnapshot>();
const healthError = ref("");
const diagnosticsError = ref("");
const healthDrawer = ref(false), healthOverview = ref(false);
const healthSelected = ref<MarketHealthComponent>();
const healthDiagnostics = ref<MarketHealthDiagnostic[]>([]);
const healthTotal = ref(0);
const healthOffset = ref(0);
const healthBusy = ref(false);
const healthStatusText: Record<string,string> = {
  HEALTHY: "正常", DEGRADED: "降级", FAILED: "故障", UNKNOWN: "未知",
};
const healthTagType = (status:string): "success" | "warning" | "danger" | "info" =>
  status==="HEALTHY" ? "success" : status==="DEGRADED" ? "warning" :
    status==="FAILED" ? "danger" : "info";
async function refreshMarketHealth() {
  try {
    marketHealth.value = await getMarketDataHealth();
    healthError.value = "";
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      healthError.value = "健康状态接口未注册（HTTP 404）。后端代码已包含该接口，请先确认本机已更新 main 并完整重启 FastAPI 服务。";
    } else {
      healthError.value = e instanceof Error ? e.message : "数据健康状态读取失败";
    }
  }
}
async function inspectMarketHealth(component: MarketHealthComponent, offset = 0) {
  healthOverview.value = false;
  healthSelected.value = component;
  healthDrawer.value = true;
  healthBusy.value = true;
  diagnosticsError.value = "";
  healthOffset.value = offset;
  try {
    const result = await getMarketDataDiagnostics(component.component_id, 50, offset);
    healthDiagnostics.value = result.items;
    healthTotal.value = result.total;
    healthSelected.value = result.current;
  } catch (e) {
    healthDiagnostics.value = [];
    diagnosticsError.value = e instanceof ApiError && e.status === 404
      ? "诊断接口未注册（HTTP 404）：请确认本机后端版本已更新并重启。"
      : e instanceof Error ? e.message : "异常记录读取失败";
  } finally {
    healthBusy.value = false;
  }
}
function pageHealthDiagnostics(offset: number) {
  if (healthSelected.value) void inspectMarketHealth(healthSelected.value, offset);
}
const alerts = computed(()=>rules.value.filter(r=>r.code && ["EVENT_CONFLICT","SELLBACK_WINDOW","REDEMPTION","STOP_UNKNOWN","STOP_BUDGET"].includes(r.rule_id)));
function riskTag(code:string) {
  const event=alerts.value.find(r=>r.code===code && ["EVENT_CONFLICT","SELLBACK_WINDOW","REDEMPTION"].includes(r.rule_id));
  if (event) return event.rule_id==="SELLBACK_WINDOW"?"回售窗口":event.rule_id==="EVENT_CONFLICT"?"日期冲突":"赎回线索";
  return alerts.value.some(r=>r.code===code)?"保护待核":"待复核";
}
function quote(p:Holding) { return report.value?.market[p.code]?.tick; }
function rank(p:Holding) {
  if(sortBy.value==="涨跌") return Math.abs(quote(p)?.chg_pct??0);
  if(sortBy.value==="占比") return p.weight_pct??0;
  const priority:Record<string,number> = {
    "保护待核": 6, "日期冲突": 5, "赎回线索": 4,
    "回售窗口": 3, "破位记录": 2, "待复核": 1,
  };
  return priority[riskTag(p.code)] ?? 0;
}
const ordered=computed(()=>[...(report.value?.positions??[])].sort((a,b)=>rank(b)-rank(a)));
function switchKey(e:KeyboardEvent) {
  // Keyboard numbering stays stable while the risk ranking changes.
  const list=report.value?.positions??[];
  if (!list.length || drawer.value || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.defaultPrevented ||
    (e.target instanceof HTMLElement && e.target.closest("input,textarea,select,[contenteditable],.el-select,.el-radio-group")) ||
    Array.from(document.querySelectorAll(".el-overlay")).some(el=>el.getClientRects().length>0)) return;
  const i=list.findIndex(p=>p.code===structure.value?.selectedCode);
  const j=/^[1-9]$/.test(e.key)?Number(e.key)-1:e.key==="ArrowUp"?(Math.max(0,i)+list.length-1)%list.length:
    e.key==="ArrowDown"?(i+1)%list.length:-1;
  if(list[j]) { e.preventDefault(); structure.value?.select(list[j].code,"bond",false); }
}
const tiles = computed(() => {
  const m = report.value!.metrics;
  return [
    [live.value ? "快照总资产" : "账本权益", m.equity],
    ["可用资金", m.available_cash], ["持仓市值", m.position_value],
    [live.value ? "快照当日损益" : "冻结资金", live.value ? m.day_pnl : m.frozen_cash],
    ["含在途敞口", m.exposure],
  ];
});
const signals = ref<{code:string;period:MinutePeriod;message:string;time:string}[]>([]);
function signal(code:string,period:MinutePeriod,message:string,time:string) {
  signals.value=[{code,period,message,time},...signals.value.filter(s=>s.code!==code || s.period!==period)].slice(0,6);
}
const broker = ref("未检查");
const time = ref(new Date());
const local = computed(()=>time.value.toLocaleString("sv-SE",{timeZone:"Asia/Shanghai"}));
const phase = computed(()=>{
  const day = new Date(local.value.slice(0,10)+"T00:00:00Z").getUTCDay();
  const hm = local.value.slice(11,16);
  if (!day || day===6 || hm<"09:15" || hm>="15:00") return "非交易时段";
  if (hm<"09:25" || hm>="14:57") return "竞价时段";
  if (hm<"09:30") return "开盘前";
  return hm>="11:30" && hm<"13:00" ? "午休" : "盘中时段";
});
const selectedRisk=computed(()=>structure.value?.status);
const critical=computed(()=>{
  const messages:string[]=[];
  const state=selectedRisk.value;
  if(state?.exit)messages.push("强赎或临期 · 限退出核对");
  if(rules.value.some(r=>r.rule_id==="EVENT_CONFLICT"))messages.push("赎回日期冲突");
  if(live.value && broker.value!=="交易界面已开")messages.push("东财"+broker.value);
  if(rules.value.some(r=>r.rule_id==="QUOTE_TIME"))messages.push("行情过期");
  if(rules.value.some(r=>r.rule_id==="BROKER_ORDERS"))messages.push("在途委托未知");
  if(rules.value.some(r=>r.rule_id==="ACCOUNT_TIME"))messages.push("资金过期");
  messages.push(...(state?.reasons??[]),...rules.value.filter(r=>["BLOCK","DATA_UNAVAILABLE","SUSPEND"].includes(r.decision)).map(r=>r.reason));
  return Array.from(new Set(messages)).slice(0,2);
});
const times=computed(()=>freshnessSummary([
  [live.value?"资金":"账本",report.value?.as_of,180],
  ...(report.value?.positions??[]).flatMap(p=>[
    [p.code+" 估值",p.as_of,180],[p.code+" 行情",quote(p)?.ts,10]
  ] as [string,string|undefined,number][]),
  ...(selectedRisk.value?.times??[])
],time.value.getTime()));
const largest=computed(()=>report.value?.positions.filter(p=>p.weight_pct!=null).sort((a,b)=>b.weight_pct!-a.weight_pct!)[0]);
const fundsStale=computed(()=>freshness(report.value?.as_of,time.value.getTime(),180).stale);
const stale = ref("");
let updating=false;
let lastHeartbeat=0;
async function heartbeat() {
  if (updating || document.hidden || busy.value) return;
  lastHeartbeat=Date.now();
  void refreshMarketHealth();
  updating=true;
  const id=sequence;
  try {
    const a=account.value;
    if (a?.ledger_type==="live_account") {
      const em=await apiGet<{running:boolean;state:string}>("/api/em/status");
      broker.value=em.running ? (em.state==="trade"?"交易界面已开":"客户端已开") : "客户端未运行";
      if (sequence!==id) return;
    }
    if (a && report.value) {
      const fresh=await assessAccount(a);
      if (sequence===id) { report.value=fresh; stale.value=""; }
      try {
        const cards = await getRiskReadOnlyCards(a);
        if (sequence===id) { riskCards.value = cards; riskCardsError.value = ""; }
      } catch (e) {
        if (sequence===id) {
          riskCardsError.value = e instanceof Error ? e.message : "T+0 风险证据刷新失败";
          riskCards.value = undefined;
        }
      }
    }
  } catch { if (id===sequence) {
    broker.value="状态未知";
    stale.value="读取失败，账户仍显示上次快照";
    if(report.value) report.value={...report.value,decision:"DATA_UNAVAILABLE"};
  } }
  finally { updating=false; }
}
type Holding=RiskReport["positions"][number];
function stopDistance(p:Holding) {
  return p.stop_distance_pct;
}
const decisionNames: Record<string, string> = {
  ALLOW: "正常", WARN: "需关注", CONFIRM: "需要确认",
  BLOCK: "诊断阻断", SUSPEND: "诊断建议暂停新增风险",
  DATA_UNAVAILABLE: "证据不足",
};
const diagnosticLabel = computed(() => decisionNames[report.value?.decision || ""] || "待核验");
const diagnosticTone = computed(() => report.value?.decision === "BLOCK" ||
  report.value?.decision === "SUSPEND" || report.value?.decision === "DATA_UNAVAILABLE" ? "red" :
  report.value?.decision === "WARN" || report.value?.decision === "CONFIRM" ? "yellow" : "");
const permissionLabel = computed(() => {
  if (!report.value) return "未核验";
  if (report.value.execution_authorized === true) return "服务返回授权标记";
  return report.value.entry_permission === "BLOCKED_DATA" ? "未授权 · 诊断数据阻断" : "未授权";
});
const guardLabel = computed(() => {
  const state = report.value?.guard?.state;
  return state ? String(state) : "未接入 / 未核验";
});
const valueOf = (v: unknown) => Array.isArray(v) ? v.map(i => i ?? "缺失").join(" / ") : v ?? "缺失";
let sequence = 0;

async function load(refresh: boolean) {
  const request = ++sequence;
  signals.value=[];
  stale.value="";
  busy.value = true;
  error.value = "";
  report.value = undefined;
  riskCards.value = undefined;
  riskCardsError.value = "";
  filter.value = "";
  try {
    if (refresh) {
      const list = await listAccounts();
      if (request !== sequence) return;
      accounts.value = list.accounts;
      unavailable.value = list.unavailable.map(k => ledgerNames[k]);
      if (!selected.value && accounts.value.length) selected.value = keyOf(accounts.value[0]);
    }
    if (!account.value) {
      if (selected.value) error.value = "原账户已不可用，请重新选择账户。";
      return;
    }
    const result = await assessAccount(account.value);
    if (request === sequence) report.value = result;
    try {
      const cards = await getRiskReadOnlyCards(account.value);
      if (request === sequence) { riskCards.value = cards; riskCardsError.value = ""; }
    } catch (e) {
      if (request === sequence) {
        riskCardsError.value = e instanceof Error ? e.message : "T+0 风险证据读取失败";
        riskCards.value = undefined;
      }
    }
  } catch (e) {
    if (request === sequence) error.value = e instanceof Error ? e.message : "无法获取风险评估";
  } finally {
    if (request === sequence) { busy.value = false; void heartbeat(); }
  }
}
function switchAccount() {
  intent.value = { code: "", quantity: 10 };
  tab.value = "checks";
  load(false);
}
function inspect(code: string) {
  filter.value = code;
  tab.value = "checks";
}
async function startTrial(code: string) {
  intent.value = { code, quantity: 10 };
  tab.value = "trial";
  await nextTick();
  document.querySelector(".advisor .el-tabs")?.scrollIntoView({behavior:"smooth"});
}
let clock=0, poll=0;
onMounted(() => {
  window.addEventListener("keydown",switchKey);
  void load(true);
  void refreshMarketHealth().then(() => {
    const requestedId = String(route.query.health_component || "");
    const requested = marketHealth.value?.components.find(item => item.component_id === requestedId);
    if (requested) void inspectMarketHealth(requested);
  });
  clock=window.setInterval(()=>time.value=new Date(),1000);
  poll=window.setInterval(()=>{ if(Date.now()-lastHeartbeat >= (phase.value==="盘中时段"?10000:60000)) void heartbeat(); },1000);
});
onUnmounted(()=>{ window.removeEventListener("keydown",switchKey); sequence++; window.clearInterval(clock); window.clearInterval(poll); });
</script>

<template>
  <section class="advisor">
    <header>
      <div class="title"><el-icon :size="19"><FirstAidKit /></el-icon><h1>风控师</h1><small>只读</small></div>
      <div class="summary" :class="diagnosticTone">
        <b>风险诊断：{{ diagnosticLabel }}</b>
        <span v-for="reason in critical" :key="reason">{{ reason }}</span>
        <span class="permission-state">执行准入：{{ permissionLabel }}</span>
        <span class="permission-state">执行守卫：{{ guardLabel }}</span>
      </div>
      <div class="tools">
        <el-button v-if="report" link @click="drawer=true">账户核验 {{ rules.length }} ›</el-button>
        <el-button :icon="Refresh" size="small" :loading="busy" @click="load(true)">重新评估</el-button>
        <el-button v-if="live" link type="primary" @click="$router.push('/em')">东财同步 ↗</el-button>
      </div>
    </header>
    <el-alert class="readonly-boundary" type="info" :closable="false" show-icon
      title="只读风险诊断：本页不控制下单、不暂停策略，也不发放交易准入。诊断阻断不代表交易入口已拦截；实际执行权限须以各交易入口的校验结果为准。" />
    <CB5MGateSlot />
    <div class="risk-cards-grid">
      <el-alert v-if="riskCardsError" type="warning" :closable="false"
        :title="'T+0 风险证据接口失败，当前卡片按 UNKNOWN 展示：' + riskCardsError + '。不得把旧数据视为最新快照。'" />
      <T0SellRiskCard :card="riskCards?.t0_sell_risk" />
      <EntryGate15mCard :gate="riskCards?.entry_gate_15m" />
    </div>
    <el-alert v-if="report?.ledger_type==='live_account'" type="warning" :closable="false"
      title="券商快照账户：本页只核验已同步的资金、持仓和可获得的委托证据；在途委托、保护单或客户端状态未知时必须人工核实。本页不提供实盘准入。" />
    <el-alert v-else-if="report?.ledger_type==='v2_paper'" type="info" :closable="false"
      title="V2 模拟账户：本页只读展示 V2 账本证据，不替代 V2 原生风险策略、Worker fencing 或订单事务准入。" />
    <el-alert v-else-if="report?.ledger_type==='manual_paper'" type="info" :closable="false"
      title="手动模拟账户：买入试算仅用于解释预算，不提交委托、不预留资金，也不代表订单已经获得执行准入。" />
    <div class="account-line">
        <el-select v-model="selected" aria-label="评估账户" placeholder="选择账户" size="small" style="width:180px" @change="switchAccount">
          <el-option v-for="a in accounts" :key="keyOf(a)" :value="keyOf(a)"
            :label="ledgerNames[a.ledger_type] + ' · ' + a.name + (a.ledger_type === 'live_account' ? '' : ' · ' + a.account_id.slice(-6))" />
        </el-select>
      <template v-if="report">
        <div v-for="[label,value] in tiles" :key="String(label)" class="metric" :class="{old:fundsStale}">
          <template v-if="value!=null">{{ label }} <b>{{ amount(value) }}</b></template>
        </div>
        <div v-if="largest" class="metric" :class="{red:selectedRisk?.limit && largest.weight_pct!>selectedRisk.limit}">
          最大持仓 {{ largest.code }} <b>{{ amount(largest.weight_pct) }}%</b>
        </div>
        <button class="lag" :class="{yellow:times.stale}" @click="timesOpen=true">{{ times.text }} ›</button>
      </template>
    </div>
    <div class="session-line">
      <span>{{ local.slice(11) }} 北京时间 · {{ phase }}（时钟估计）</span>
      <span v-if="live && !critical.includes('东财'+broker)">{{ broker }}</span>
      <el-button link size="small" @click="healthOverview=true">
        <span :class="{red:marketHealth?.risk_impact.entry_blocked,yellow:healthError||marketHealth?.overall_status==='DEGRADED'}">
          行情健康 · {{ healthError ? '读取失败' : healthStatusText[marketHealth?.overall_status || 'UNKNOWN'] }}
          {{ marketHealth?.risk_impact.entry_blocked ? ' · 诊断建议暂停新增风险' : '' }} ›
        </span>
      </el-button>
    </div>
    <el-drawer v-model="healthOverview" title="行情数据终端健康状态" append-to-body size="min(720px,96vw)">
      <div class="section-head">
        <el-tag :type="healthTagType(marketHealth?.overall_status || 'UNKNOWN')">
          {{ healthStatusText[marketHealth?.overall_status || 'UNKNOWN'] }}
        </el-tag>
        <el-button link size="small" @click="refreshMarketHealth">刷新</el-button>
      </div>
      <el-alert v-if="marketHealth?.risk_impact.entry_blocked"
        :type="marketHealth.overall_status === 'FAILED' ? 'error' : 'warning'" :closable="false"
        :title="marketHealth.overall_status === 'FAILED'
          ? '诊断建议：关键行情链路故障，暂停新增风险。此提示不会自动暂停策略；退出或保护仍需核对账户和交易证据。'
          : '诊断建议：关键行情质量待核，暂停新增风险。此提示不会自动暂停策略，请查看数据质量问题。'" />
      <el-alert v-if="healthError" type="warning" :closable="false" :title="healthError" />
      <div class="health-components">
        <button v-for="component in marketHealth?.components || []" :key="component.component_id"
          class="health-component" @click="inspectMarketHealth(component)">
          <span class="health-name">{{ component.display_name }}</span>
          <el-tag size="small" :type="healthTagType(component.status)">{{ healthStatusText[component.status] }}</el-tag>
          <small>来源：{{ component.active_source || component.provider_id || '未知' }}
            · 最近成功：{{ displayTime(component.last_success_at) }}</small>
          <small>最近 Bar：{{ displayTime(component.last_bar_timestamp) }}
            · 延迟：{{ component.latency_ms == null ? '未知' : amount(component.latency_ms,0)+' ms' }}
            · 连续失败：{{ component.consecutive_failures }}</small>
          <small v-if="component.last_error" class="health-error">{{ component.last_error }}</small>
        </button>
      </div>
    </el-drawer>
    <el-drawer v-model="healthDrawer" :title="healthSelected?.display_name || '行情数据诊断'"
      append-to-body size="min(650px,96vw)">
      <el-button link type="primary" @click="healthDrawer=false; healthOverview=true">‹ 返回行情健康总览</el-button>
      <template v-if="healthSelected">
        <p><el-tag :type="healthTagType(healthSelected.status)">{{ healthStatusText[healthSelected.status] }}</el-tag>
          当前来源：{{ healthSelected.active_source || healthSelected.provider_id || '未知' }}</p>
        <p>最后尝试：{{ displayTime(healthSelected.last_attempt_at) }} · 最后成功：{{ displayTime(healthSelected.last_success_at) }}</p>
        <p>最近 Bar：{{ displayTime(healthSelected.last_bar_timestamp) }} · 数据质量：{{ healthSelected.quality_status }}</p>
        <p>降级源：{{ healthSelected.fallback_used ? '是' : '否' }} · 连续失败：{{ healthSelected.consecutive_failures }}</p>
        <el-divider content-position="left">采集与异常记录（{{ healthTotal }}）</el-divider>
        <el-skeleton v-if="healthBusy" animated :rows="4" />
        <el-alert v-else-if="diagnosticsError" :title="diagnosticsError" type="warning" :closable="false" />
        <el-empty v-else-if="!healthDiagnostics.length" description="当前进程没有保留的诊断事件；请查看状态摘要及最近成功时间。" />
        <article v-for="event in healthDiagnostics" :key="event.event_id" class="health-event">
          <div><b>{{ displayTime(event.occurred_at) }}</b>
            <el-tag size="small" :type="event.success?'success':'danger'">{{ event.success?'成功':'失败' }}</el-tag>
            <span>{{ event.provider_id || '未知来源' }} · {{ amount(event.latency_ms,0) }} ms</span></div>
          <p v-if="event.sanitized_message">{{ event.exception_type }}：{{ event.sanitized_message }}</p>
          <small>Bar：{{ displayTime(event.bar_timestamp) }} · correlation ID：{{ event.correlation_id }}</small>
        </article>
        <div class="health-pagination">
          <el-button size="small" :disabled="healthOffset<=0 || healthBusy"
            @click="pageHealthDiagnostics(Math.max(0,healthOffset-50))">较新记录</el-button>
          <span>{{ Math.min(healthOffset+healthDiagnostics.length,healthTotal) }} / {{ healthTotal }}</span>
          <el-button size="small" :disabled="healthOffset+50>=healthTotal || healthBusy"
            @click="pageHealthDiagnostics(healthOffset+50)">更早记录</el-button>
        </div>
      </template>
    </el-drawer>
    <el-drawer v-model="timesOpen" title="快照时效 · 北京时间" append-to-body size="min(450px,95vw)">
      <p>评估 {{ displayTime(report?.assessed_at) }} · 仅表示计算时间</p>
      <article v-for="r in times.rows" :key="r.name">
        <b>{{ r.name }}</b>　<span :class="{yellow:r.stale}">{{ r.stale?'待核':'有效期内' }} · {{ r.text }}</span>
        <small>{{ displayTime(r.stamp) }}</small>
      </article>
    </el-drawer>
    <el-alert v-if="unavailable.length" type="warning" :closable="false" :title="unavailable.join('、') + ' 账本暂不可读取'" />
    <el-alert v-if="error" type="error" :closable="false" :title="error" />
    <el-skeleton v-if="busy" animated :rows="6" />
    <el-empty v-else-if="!error && !report" description="暂无可评估账户，请先同步券商持仓或创建模拟账户" />
    <PriceStructure v-if="!busy && !report" ref="structure" :initial="initialCode" :manual="false" />
    <template v-if="report">
      <el-alert v-if="stale" type="warning" :title="stale" :closable="false" />
      <section v-if="report.risk_dimensions" class="panel portfolio-dimensions">
        <div class="section-head">
          <h2>组合关联敞口</h2>
          <span>按当前转债档案映射汇总 · 非正股穿透估值</span>
        </div>
        <el-alert type="info" :closable="false"
          title="以下金额是持有的可转债市值，按其关联正股和行业归组；不代表正股持仓，也不等同于正股跌幅对转债价格的影响。" />
        <div class="dimension-grid">
          <article>
            <div class="dimension-head">
              <b>正股关联</b>
              <el-tag size="small" :type="report.risk_dimensions.stock.status==='COMPLETE'?'success':report.risk_dimensions.stock.status==='PARTIAL'?'warning':'info'">
                {{ report.risk_dimensions.stock.status==='COMPLETE'?'映射完整':report.risk_dimensions.stock.status==='PARTIAL'?'部分缺失':'未知' }}
              </el-tag>
            </div>
            <p>映射覆盖率 <b>{{ report.risk_dimensions.stock.coverage_pct==null?'未知':amount(report.risk_dimensions.stock.coverage_pct)+'%' }}</b></p>
            <div v-for="group in report.risk_dimensions.stock.groups.slice(0,5)" :key="group.stock_code" class="dimension-row">
              <span>{{ group.stock_code }} <small>{{ group.industry || '行业未知' }}</small></span>
              <b>{{ amount(group.value) }}</b>
              <small>{{ group.weight_pct==null?'占比未知':amount(group.weight_pct)+'%' }} · {{ group.bond_codes.length }} 只转债</small>
            </div>
            <p v-if="report.risk_dimensions.stock.unmapped_value>0" class="yellow">
              未映射市值 {{ amount(report.risk_dimensions.stock.unmapped_value) }}
            </p>
            <el-empty v-if="!report.risk_dimensions.stock.groups.length" :image-size="36" description="暂无可确认的正股映射" />
          </article>
          <article>
            <div class="dimension-head">
              <b>行业关联</b>
              <el-tag size="small" :type="report.risk_dimensions.industry.status==='COMPLETE'?'success':report.risk_dimensions.industry.status==='PARTIAL'?'warning':'info'">
                {{ report.risk_dimensions.industry.status==='COMPLETE'?'映射完整':report.risk_dimensions.industry.status==='PARTIAL'?'部分缺失':'未知' }}
              </el-tag>
            </div>
            <p>映射覆盖率 <b>{{ report.risk_dimensions.industry.coverage_pct==null?'未知':amount(report.risk_dimensions.industry.coverage_pct)+'%' }}</b></p>
            <div v-for="group in report.risk_dimensions.industry.groups.slice(0,5)" :key="group.industry" class="dimension-row">
              <span>{{ group.industry }} <small>{{ (group.stock_codes || []).length }} 只正股</small></span>
              <b>{{ amount(group.value) }}</b>
              <small>{{ group.weight_pct==null?'占比未知':amount(group.weight_pct)+'%' }} · {{ group.bond_codes.length }} 只转债</small>
            </div>
            <p v-if="report.risk_dimensions.industry.unmapped_value>0" class="yellow">
              未映射市值 {{ amount(report.risk_dimensions.industry.unmapped_value) }}
            </p>
            <el-empty v-if="!report.risk_dimensions.industry.groups.length" :image-size="36" description="暂无可确认的行业映射" />
          </article>
        </div>
        <small class="dimension-foot">映射基准：{{ displayTime(report.risk_dimensions.as_of) }} · 持仓估值缺失 {{ report.risk_dimensions.unknown_value_positions }} 只。映射冲突或缺失时不认定组合已分散。</small>
      </section>
      <section class="panel">
        <div class="section-head"><h2>持仓风险巡检</h2><span>{{ ordered.length }} 只持仓 · 风险优先排序</span><el-radio-group v-model="sortBy" size="small" aria-label="持仓排序"><el-radio-button v-for="k in ['风险','涨跌','占比']" :value="k" :key="k">{{ k }}</el-radio-button></el-radio-group></div>
        <div v-if="report.positions.length" class="scroll" :class="{old:fundsStale}">
          <table><thead><tr>
            <th>证券</th><th>持有数量</th><th>成本 / 估值</th><th>估值浮盈亏 / 比例</th><th>距最近保护线</th><th>市值</th><th>占账户权益</th><th>保护止损</th><th>估值记录时间</th><th>核验</th>
          </tr></thead>
          <tbody><tr v-for="p in ordered" :key="p.code">
            <td><el-button link type="primary" @click="structure?.select(p.code)">{{ p.name || p.code }}</el-button><small><span class="yellow">{{ riskTag(p.code) }}</span> · {{ p.code }}</small></td>
            <td>{{ p.quantity }}<small v-if="p.available != null">可用 {{ p.available }}</small></td>
            <td>{{ amount(p.cost,3) }} / {{ amount(p.mark,3) }}</td>
            <td><template v-if="p.unrealized_pnl_amount!=null && p.unrealized_pnl_pct!=null">{{ amount(p.unrealized_pnl_amount) }} / {{ amount(p.unrealized_pnl_pct) }}%</template><template v-else>—</template></td>
            <td><template v-if="stopDistance(p)!=null">{{ amount(stopDistance(p)) }}%
              <div class="bar"><i :style="{width:Math.max(3,Math.min(100,(stopDistance(p)??0)*10))+'%',background:(stopDistance(p)??0)<2?'var(--el-color-danger)':'var(--el-color-primary)'}"/></div>
            </template><template v-else>未核实</template></td>
            <td>{{ amount(p.value) }}</td>
            <td><template v-if="p.weight_pct != null">{{ amount(p.weight_pct) }}%
              <div class="bar"><i :style="{ width: Math.min(p.weight_pct,100) + '%' }" /></div></template><template v-else>—</template></td>
            <td>{{ p.stops?.length ? p.stops.join(" / ") : "未核实" }}
              <small v-if="p.protected_risk != null">风险占用 {{ amount(p.protected_risk) }}</small></td>
            <td :title="displayTime(p.as_of)">{{ freshness(p.as_of,time.getTime(),180).text }}</td>
            <td><el-button link type="primary" @click="inspect(p.code)">查看 {{ rules.filter(r => r.code === p.code).length }} 项</el-button></td>
          </tr></tbody></table>
        </div>
        <p v-else class="empty">{{ live ? "快照中无非零持仓" : "该账户当前没有持仓" }}</p>
      </section>
      <section v-if="signals.length" class="panel recent-signals">
        <div class="section-head"><h2>最近查看的行情</h2><span>最多保留 6 条</span></div>
        <button v-for="item in signals" :key="item.code+item.period"
          @click="structure?.focus(item.code,item.period,item.time)">
          <b class="yellow">{{ item.code }} · {{ item.period }} 分</b>
          {{ item.message }} <small>{{ item.time }}</small>
        </button>
      </section>
      <div class="cockpit">

          <el-drawer v-model="drawer" title="风险核验 · 含账户与个券" append-to-body size="min(510px,95vw)">
            <article v-for="r in rules" :key="r.rule_id+(r.code||'')">
              <el-button v-if="r.code" link type="primary" @click="structure?.select(r.code); drawer=false">{{ r.code }}</el-button>
              <b :class="{red:r.decision==='BLOCK'||r.decision==='SUSPEND'||r.decision==='DATA_UNAVAILABLE',yellow:r.decision==='WARN'||r.decision==='CONFIRM'}">{{ decisionNames[r.decision]||r.decision }} · {{ r.reason }}</b><p>{{ valueOf(r.actual) }} · {{ r.action }}</p>
              <small>{{ r.rule_id }} · {{ r.source }} · {{ displayTime(r.as_of) }}</small>
            </article>
          </el-drawer>
        <PriceStructure ref="structure" :initial="initialCode" :report="report" :ordered="ordered" :manual="manual" @signal="signal" @trial="startTrial" />
      </div>
      <p class="meta">敞口含持仓市值和在途买单预留。盈亏按账本估值、未计费用。横线表示未核实。行情、账户独立更新，提示仅针对选中图表，不执行交易或自动止损。</p>


      <section class="panel">
        <el-tabs v-model="tab">
          <el-tab-pane name="checks" :label="'风险核验 · ' + rules.length">
            <el-tag v-if="filter" closable @close="filter = ''">只看 {{ filter }}</el-tag>
            <details v-for="r in visibleRules" :key="r.rule_id + r.code" class="finding">
              <summary>
                <el-tag size="small" :type="r.decision === 'BLOCK' ? 'danger' : r.decision === 'WARN' ? 'warning' : 'info'">{{ decisionNames[r.decision] || r.decision }}</el-tag>
                <b>{{ r.code || "账户" }}</b> {{ r.reason }} <span>{{ r.action }}</span>
              </summary>
              <div class="evidence">规则 {{ r.rule_id }} · 取值 {{ valueOf(r.actual) }} · 要求 {{ r.threshold ?? "—" }}<br>
                数据源 {{ r.source }} · 记录时间 {{ displayTime(r.as_of) }}</div>
            </details>
          </el-tab-pane>
          <el-tab-pane v-if="manual" name="trial" label="买入风险试算">
            <el-form inline label-position="top">
              <el-form-item label="转债"><ConvertibleBondSelector v-model="intent.code" mode="single" placeholder="搜索在市可转债" /></el-form-item>
              <el-form-item label="买入限价"><el-input-number v-model="intent.limit_price" :min="0.01" :precision="3" :step="0.1" /></el-form-item>
              <el-form-item label="保护止损价"><el-input-number v-model="intent.stop_price" :min="0.01" :precision="3" :step="0.1" /></el-form-item>
              <el-form-item label="数量（张）"><el-input-number v-model="intent.quantity" :min="10" :step="10" :max="1000000000" step-strictly /></el-form-item>
            </el-form>
            <RiskTrial :account-id="report.account_id" :intent="intent" :revision="report.assessment_id" />
          </el-tab-pane>
          <el-tab-pane name="orders" :label="'在途委托 · ' + (report.orders?.length ?? '未知')">
            <p v-if="!report.orders" class="empty">尚未接入可核实的券商委托，请在客户端检查。</p>
            <p v-else-if="!report.orders.length" class="empty">该账本没有在途委托</p>
            <div v-else class="scroll" :class="{old:fundsStale}"><table>
              <thead><tr><th>代码</th><th>方向</th><th>限价</th><th>剩余数量</th><th>预留资金</th><th>止损价</th><th>状态</th></tr></thead>
              <tbody><tr v-for="(o,i) in report.orders" :key="i"><td>{{ o.code }}</td><td>{{ o.side === "BUY" ? "买入" : o.side === "SELL" ? "卖出" : "未知" }}</td>
                <td>{{ amount(o.limit_price,3) }}</td><td>{{ o.remaining }}</td><td>{{ amount(o.reserved_cash) }}</td><td>{{ amount(o.stop_price,3) }}</td>
                <td>{{ o.status === "partial" ? "部分成交" : o.status === "pending" || o.status === "open" ? "待成交" : o.status }}</td></tr></tbody>
            </table></div>
          </el-tab-pane>
          <el-tab-pane name="market" label="行情与事件">
            <p>以下为本地采集记录，每券最多展示最近三条事件线索。日期和状态需核对正式公告，不能据此认定已强赎或允许成交。</p>
            <div v-if="!Object.keys(report.market).length" class="empty">没有持仓或在途标的</div>
            <article v-for="(m, code) in report.market" :key="code">
              <b>{{ code }} {{ m.profile?.name }}</b> · 到期记录 {{ m.profile?.expire_date || "未知" }}
              <p>行情 {{ displayTime(m.tick?.ts) }} · 价格 {{ amount(m.tick?.price,3) }} · 买一 / 卖一 {{ amount(m.tick?.best_bid,3) }} / {{ amount(m.tick?.best_ask,3) }} · 交易状态 {{ m.tick?.trading_status || "缺失" }} · 阶段 {{ m.tick?.market_phase || "缺失" }}</p>
              <p v-if="!m.events?.length">缺少可核实的事件记录</p>
              <p v-for="(e,i) in m.events" :key="i">{{ e.event_type === "redeem" ? "赎回线索" : e.event_type }}（{{ e.event_status }}）· 公告日 {{ e.announced_date || "—" }} · 生效日 {{ e.effective_date || "—" }} · 最后交易日 {{ e.last_trade_date || "—" }} · 赎回日 {{ e.redemption_date || "—" }}<small>{{ e.source }} · 采集于 {{ displayTime(e.observed_at) }}</small></p>
            </article>
          </el-tab-pane>
        </el-tabs>
      </section>
    </template>
  </section>
</template>

<style scoped>
.advisor { width:100%; min-width:0; box-sizing:border-box; font-size:13px; color:var(--el-text-color-regular); line-height:1.6; font-variant-numeric:tabular-nums; padding:4px 0 24px; }
header,.title,.tools,.notice,.meta,.section-head { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
header { position:sticky; top:-12px; z-index:5; background:var(--el-bg-color); padding:5px 6px; margin-bottom:5px; }
.cockpit {min-width:0;}
.summary,.account-line,.session-line{display:flex;align-items:center;gap:8px 16px;flex-wrap:wrap;}
.summary{flex:1;font-size:13px;}
.permission-state{padding-left:10px;border-left:1px solid var(--el-border-color);}
.readonly-boundary{margin:8px 0 10px;}
.risk-cards-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:10px 0;}
@media(max-width:900px){.risk-cards-grid{grid-template-columns:1fr;}}
.readonly-boundary :deep(.el-alert__title){font-size:12px;}
.recent-signals button{display:block;width:100%;text-align:left;padding:8px 4px;border:0;border-bottom:1px solid var(--el-border-color-lighter);background:transparent;color:inherit;cursor:pointer;}
.recent-signals button:hover{background:var(--el-fill-color-light);}
.tools{gap:8px;}
.tools :deep(.el-button+.el-button){margin-left:0;}
.account-line{background:var(--el-fill-color-light);padding:6px 10px;border-radius:5px;gap:5px 15px;}
.metric{font-size:12px;}
.metric:empty{display:none}
@media(max-width:1500px){.account-line{gap:4px 10px;}.metric b{font-size:14px}.lag{font-size:12px}}
@media(max-width:1320px){header{padding-left:34px}}
@media(max-width:1160px){.account-line{gap:4px 7px;}.account-line .metric:nth-child(4){display:none}}
.metric b{font-size:15px;margin-left:4px;}
.old,.session-line{color:var(--el-text-color-secondary);}
.lag{color:inherit;background:transparent;font:inherit;border:0;margin-left:auto;cursor:pointer;}
.session-line{font-size:12px;margin:4px 2px;}
.session-line :deep(.el-button){margin-left:0;}
.session-line :deep(.el-button:last-child){margin-left:auto;}
.radar{font-size:14px;}
.holdings { max-height:40vh; overflow:auto; }
.radar .holdings button.picked { border-left:3px solid var(--el-color-primary); background:var(--el-color-primary-light-9); }
.radar .holdings button, .radar > button { display:block; border:0; color:inherit; text-align:left; padding:7px; font:inherit; width:100%; background:transparent; border-bottom:1px solid var(--el-border-color-lighter); overflow-wrap:anywhere; cursor:pointer; }
.radar button:hover { background:var(--el-fill-color-light); }
.radar strong,.red { color:var(--el-color-danger); }
.yellow { color:var(--el-color-warning); }
.radar h2 { margin:6px; font-size:14px; }
@media(max-width:1050px) {  header { position:static; } }

.title { color:var(--el-color-primary); gap:9px; }
h1,h2 { font-size:18px; line-height:1.4; color:var(--el-text-color-primary); margin:0; }
h2 { font-size:16px; }
.notice { background:var(--el-color-warning-light-9); border-left:4px solid var(--el-color-warning); padding:12px 18px; border-radius:6px; margin:12px 0; line-height:1.8; }
.notice strong { font-size:15px; color:var(--el-text-color-primary); }
.meta,.section-head span,small { color:var(--el-text-color-secondary); font-size:12px; }
.meta { margin:10px 0; }
.panel { background:var(--el-bg-color); border:1px solid var(--el-border-color-lighter); border-radius:9px; padding:14px 18px; }
.panel { margin-top:14px; }
.dimension-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:14px; margin-top:12px; }
.dimension-grid > article { min-width:0; padding:10px 12px; border:1px solid var(--el-border-color-lighter); border-radius:7px; }
.dimension-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
.dimension-row { display:grid; grid-template-columns:minmax(90px,1fr) auto; gap:2px 10px; padding:7px 0; border-bottom:1px solid var(--el-border-color-lighter); }
.dimension-row > span { font-weight:600; }
.dimension-row > span small { font-weight:400; }
.dimension-row > small { grid-column:1 / -1; }
.dimension-foot { display:block; margin-top:10px; }
@media(max-width:760px) { .dimension-grid { grid-template-columns:1fr; } }
.scroll { overflow:auto; }
table { width:100%; white-space:nowrap; border-collapse:collapse; margin-top:12px; }
td,th { padding:9px 12px; text-align:right; border-bottom:1px solid var(--el-border-color-lighter); }
th { background:var(--el-fill-color-light); font-weight:500; }
td:first-child,th:first-child { text-align:left; }
small { display:block; }
.bar { width:90px; height:4px; border-radius:3px; background:var(--el-fill-color); margin:5px 0 0 auto; }
.bar i { display:block; height:100%; background:var(--el-color-primary); border-radius:3px; }
.finding,article { border-bottom:1px solid var(--el-border-color-lighter); padding:10px 0; }
summary { cursor:pointer; }
summary b { display:inline-block; width:64px; margin-left:12px; }
summary > span:last-child { margin-left:14px; color:var(--el-text-color-secondary); }
.evidence { padding:10px 16px; margin-top:8px; background:var(--el-fill-color-light); overflow-wrap:anywhere; }
.empty { text-align:center; padding:18px; color:var(--el-text-color-secondary); }
.el-form-item { margin-bottom:4px; }
.health-components { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(230px,100%),1fr)); gap:10px; margin-top:12px; }
.health-component { display:flex; flex-direction:column; align-items:flex-start; gap:6px; text-align:left;
  padding:12px; border:1px solid var(--el-border-color); border-radius:8px; background:var(--el-bg-color);
  color:var(--el-text-color-primary); cursor:pointer; }
.health-component:hover { border-color:var(--el-color-primary); }
.health-name { font-weight:600; }
.health-component small,.health-event small { color:var(--el-text-color-secondary); overflow-wrap:anywhere; }
.health-error { color:var(--el-color-danger)!important; }
.health-event { padding:10px 0; border-bottom:1px solid var(--el-border-color-lighter); }
.health-event p { margin:6px 0; overflow-wrap:anywhere; }
.health-pagination { display:flex; align-items:center; justify-content:space-between; margin-top:14px; }
</style>
