<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import { apiGet } from "@/api/http";
import type { MinutePeriod } from "@/utils/swing";
import { useRoute } from "vue-router";
import PriceStructure from "@/components/PriceStructure.vue";
import { Refresh, FirstAidKit } from "@element-plus/icons-vue";
import RiskTrial from "@/components/RiskTrial.vue";
import { amount, assessAccount, displayTime, ledgerNames, listAccounts,
  type Account, type Intent, type RiskReport } from "@/api/risk";

const route = useRoute();
const structure = ref<InstanceType<typeof PriceStructure>>();
const initialCode = computed(() => String(route.query.code || report.value?.positions[0]?.code || ""));
const accounts = ref<Account[]>([]);
const unavailable = ref<string[]>([]);
const selected = ref("");
const report = ref<RiskReport>();
const busy = ref(false);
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
const system = computed(()=>rules.value.filter(r=>["QUOTE_TIME","ACCOUNT_TIME"].includes(r.rule_id)));
const alerts = computed(()=>rules.value.filter(r=>r.code && ["EVENT_CONFLICT","SELLBACK_WINDOW","REDEMPTION","STOP_UNKNOWN","STOP_BUDGET"].includes(r.rule_id)));
function riskTag(code:string) {
  const event=alerts.value.find(r=>r.code===code && ["EVENT_CONFLICT","SELLBACK_WINDOW","REDEMPTION"].includes(r.rule_id));
  if (event) return event.rule_id==="SELLBACK_WINDOW"?"回售窗口":event.rule_id==="EVENT_CONFLICT"?"日期冲突":"赎回线索";
  if (signals.value.some(s=>s.code===code && s.message.includes("跌破"))) return "破位记录";
  return alerts.value.some(r=>r.code===code)?"保护待核":"待复核";
}
function quote(p:Holding) { return report.value?.market[p.code]?.tick; }
function rank(p:Holding) {
  if(sortBy.value==="涨跌") return Math.abs(quote(p)?.chg_pct??0);
  if(sortBy.value==="占比") return p.weight??0;
  return ["待复核","保护待核","回售窗口","破位记录","赎回线索","日期冲突"].indexOf(riskTag(p.code));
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
const stale = ref("");
let updating=false;
async function heartbeat() {
  if (updating || document.hidden || busy.value) return;
  updating=true;
  const id=sequence;
  try {
    const a=account.value;
    if (a?.ledger_type==="live_account") {
      const em=await apiGet<{running:boolean;state:string}>("/api/em/status");
      broker.value=em.running ? (em.state==="trade"?"交易界面已开":"客户端已开") : "客户端未运行";
      if (sequence!==id) return;
      const fresh=await assessAccount(a);
      if (sequence===id) { report.value=fresh; stale.value=""; }
    }
  } catch { if (id===sequence) { broker.value="状态未知"; stale.value="读取失败，账户仍显示上次快照"; } }
  finally { updating=false; }
}
type Holding=RiskReport["positions"][number];
function stopDistance(p:Holding) {
  if (!p.mark || !p.stops?.length) return null;
  return (p.mark-Math.max(...p.stops))/p.mark*100;
}
const decisionNames: Record<string, string> = { WARN: "需关注", BLOCK: "阻断", DATA_UNAVAILABLE: "证据不足" };
const valueOf = (v: unknown) => Array.isArray(v) ? v.map(i => i ?? "缺失").join(" / ") : v ?? "缺失";
let sequence = 0;

async function load(refresh: boolean) {
  const request = ++sequence;
  signals.value=[];
  stale.value="";
  busy.value = true;
  error.value = "";
  report.value = undefined;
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
  clock=window.setInterval(()=>time.value=new Date(),1000);
  poll=window.setInterval(heartbeat,30000);
});
onUnmounted(()=>{ window.removeEventListener("keydown",switchKey); sequence++; window.clearInterval(clock); window.clearInterval(poll); });
</script>

<template>
  <section class="advisor">
    <header>
      <div class="title"><el-icon :size="25"><FirstAidKit /></el-icon><h1>风控师</h1><el-tag type="info" effect="plain">只读评估</el-tag></div>
      <div>{{ local.slice(11) }} 北京时间 · {{ phase }}（时钟估计）<span v-if="live">　东财 {{ broker }}</span></div>
      <span v-if="system.length" class="yellow">● {{ system.some(r=>r.rule_id==='ACCOUNT_TIME')?'资金过期 · ':'' }}行情待核 {{ system.filter(r=>r.rule_id==='QUOTE_TIME').length }}</span>
      <div class="tools">
        <el-select v-model="selected" aria-label="评估账户" placeholder="选择账户" style="width:280px" @change="switchAccount">
          <el-option v-for="a in accounts" :key="keyOf(a)" :value="keyOf(a)"
            :label="ledgerNames[a.ledger_type] + ' · ' + a.name + (a.ledger_type === 'live_account' ? '' : ' · ' + a.account_id.slice(-6))" />
        </el-select>
        <el-button :icon="Refresh" :loading="busy" @click="load(true)">重新评估</el-button>
      </div>
    </header>
    <el-alert v-if="unavailable.length" type="warning" :closable="false" :title="unavailable.join('、') + ' 账本暂不可读取'" />
    <el-alert v-if="error" type="error" :closable="false" :title="error" />
    <el-skeleton v-if="busy" animated :rows="6" />
    <el-empty v-else-if="!error && !report" description="暂无可评估账户，请先同步券商持仓或创建模拟账户" />
    <PriceStructure v-if="!busy && !report" ref="structure" :initial="initialCode" :manual="false" />
    <template v-if="report">
      <el-alert v-if="stale" type="warning" :title="stale" :closable="false" />
      <div class="meta">
        <span>{{ live ? "资金快照" : manual ? "账本更新" : "账本读取" }} {{ displayTime(report.as_of) }}</span>
        <span>评估时间 {{ displayTime(report.assessed_at) }} · 北京时间 · 金额单位为元</span>
      </div>
      <div class="tiles">
        <div v-for="[label, value] in tiles" :key="String(label)" class="tile">
          {{ label }}<b>{{ amount(value) }}</b>
        </div>
      </div>
      <div class="cockpit">
        <aside class="radar">
          <h2>持仓 · {{ ordered.length }}　<small style="display:inline">↑ ↓ / 1–9</small></h2>
          <el-radio-group v-model="sortBy" size="small" aria-label="持仓排序">
            <el-radio-button v-for="k in ['风险','涨跌','占比']" :value="k" :key="k">{{ k }}</el-radio-button>
          </el-radio-group>
          <div class="holdings">
            <button v-for="p in ordered" :key="p.code" :class="{picked:structure?.selectedCode===p.code}"
              @click="structure?.select(p.code,'bond',false)" :title="'行情快照 '+displayTime(quote(p)?.ts)">
              <b>{{ p.name || p.code }}</b>　{{ amount(quote(p)?.chg_pct) }}%
              <small>{{ p.quantity }} 张 · 快照 {{ amount(quote(p)?.price,3) }} · 浮盈亏 {{ amount(p.cost>0 && quote(p)?.price ? (quote(p)!.price/p.cost-1)*100:null) }}%</small>
              <small><span class="yellow">{{ riskTag(p.code) }}</span> · {{ stopDistance(p)==null ? "保护未核" : "距保护 "+amount(stopDistance(p))+"%" }}</small>
            </button>
          </div>
          <button @click="drawer=true"><strong>证据待核 · 不授权交易</strong><br>个券风险 {{ alerts.length }} · 查看全部 {{ rules.length }} 项 ›</button>
          <el-drawer v-model="drawer" title="风险核验 · 含账户与个券" append-to-body size="min(510px,95vw)">
            <article v-for="r in rules" :key="r.rule_id+(r.code||'')">
              <el-button v-if="r.code" link type="primary" @click="structure?.select(r.code); drawer=false">{{ r.code }}</el-button>
              <b>{{ r.reason }}</b><p>{{ valueOf(r.actual) }} · {{ r.action }}</p>
              <small>{{ r.rule_id }} · {{ r.source }} · {{ displayTime(r.as_of) }}</small>
            </article>
          </el-drawer>
          <el-button v-if="live" link type="primary" @click="$router.push('/em')">前往东方财富同步</el-button>
          <el-button v-else-if="manual" link type="primary" @click="tab = 'trial'">买入风险试算</el-button>
          <h2>已查看的行情</h2>
          <button v-for="s in signals" :key="s.code+s.period" @click="structure?.focus(s.code,s.period,s.time)">
            <b class="yellow">{{ s.code }} · {{ s.period }} 分</b> {{ s.message }}<small>{{ s.time }}</small>
          </button>
        </aside>
        <PriceStructure ref="structure" :initial="initialCode" :report="report" :ordered="report.positions" :manual="manual" @signal="signal" @trial="startTrial" />
      </div>
      <p class="meta">敞口含持仓市值和在途买单预留。盈亏按账本估值、未计费用。横线表示未核实。行情、账户独立更新，提示仅针对选中图表，不执行交易或自动止损。</p>
      <section class="panel">
        <div class="section-head"><h2>持仓健康</h2><span>{{ report.positions.length }} 只持仓 · 按市值排序</span></div>
        <div v-if="report.positions.length" class="scroll">
          <table><thead><tr>
            <th>证券</th><th>持有数量</th><th>成本 / 估值</th><th>估值浮盈亏 / 比例</th><th>距最近保护线</th><th>市值</th><th>占账户权益</th><th>保护止损</th><th>估值记录时间</th><th>核验</th>
          </tr></thead>
          <tbody><tr v-for="p in report.positions" :key="p.code">
            <td><el-button link type="primary" @click="structure?.select(p.code)">{{ p.name || p.code }}</el-button><small>{{ p.code }} · 支撑阻力</small></td>
            <td>{{ p.quantity }}<small v-if="p.available != null">可用 {{ p.available }}</small></td>
            <td>{{ amount(p.cost,3) }} / {{ amount(p.mark,3) }}</td>
            <td><template v-if="p.cost>0 && p.mark!=null">{{ amount((p.mark-p.cost)*p.quantity) }} / {{ amount((p.mark/p.cost-1)*100) }}%</template><template v-else>—</template></td>
            <td><template v-if="stopDistance(p)!=null">{{ amount(stopDistance(p)) }}%
              <div class="bar"><i :style="{width:Math.max(3,Math.min(100,(stopDistance(p)??0)*10))+'%',background:(stopDistance(p)??0)<2?'var(--el-color-danger)':'var(--el-color-primary)'}"/></div>
            </template><template v-else>未核实</template></td>
            <td>{{ amount(p.value) }}</td>
            <td><template v-if="p.weight != null">{{ amount(p.weight) }}%
              <div class="bar"><i :style="{ width: Math.min(p.weight,100) + '%' }" /></div></template><template v-else>—</template></td>
            <td>{{ p.stops?.length ? p.stops.join(" / ") : "未核实" }}
              <small v-if="p.protected_risk != null">风险占用 {{ amount(p.protected_risk) }}</small></td>
            <td>{{ displayTime(p.as_of) }}</td>
            <td><el-button link type="primary" @click="inspect(p.code)">查看 {{ rules.filter(r => r.code === p.code).length }} 项</el-button></td>
          </tr></tbody></table>
        </div>
        <p v-else class="empty">{{ live ? "快照中无非零持仓" : "该账户当前没有持仓" }}</p>
      </section>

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
              <el-form-item label="转债代码"><el-input v-model.trim="intent.code" maxlength="6" placeholder="六位代码" /></el-form-item>
              <el-form-item label="买入限价"><el-input-number v-model="intent.limit_price" :min="0.01" :precision="3" :step="0.1" /></el-form-item>
              <el-form-item label="保护止损价"><el-input-number v-model="intent.stop_price" :min="0.01" :precision="3" :step="0.1" /></el-form-item>
              <el-form-item label="数量（张）"><el-input-number v-model="intent.quantity" :min="10" :step="10" :max="1000000000" step-strictly /></el-form-item>
            </el-form>
            <RiskTrial :account-id="report.account_id" :intent="intent" :revision="report.assessment_id" />
          </el-tab-pane>
          <el-tab-pane name="orders" :label="'在途委托 · ' + (report.orders?.length ?? '未知')">
            <p v-if="!report.orders" class="empty">尚未接入可核实的券商委托，请在客户端检查。</p>
            <p v-else-if="!report.orders.length" class="empty">该账本没有在途委托</p>
            <div v-else class="scroll"><table>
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
header { position:sticky; top:-12px; z-index:5; background:var(--el-bg-color); padding:6px 8px; margin-bottom:8px; }
.cockpit { display:grid; grid-template-columns:clamp(205px,15vw,285px) minmax(0,1fr); gap:10px; align-items:start; }
.radar { position:sticky; top:48px; border:1px solid var(--el-border-color-lighter); border-radius:8px; padding:10px; max-height:calc(100vh - 155px); overflow:auto; background:var(--el-bg-color); }
.holdings { max-height:40vh; overflow:auto; }
.radar .holdings button.picked { border-left:3px solid var(--el-color-primary); background:var(--el-color-primary-light-9); }
.radar .holdings button, .radar > button { display:block; border:0; color:inherit; text-align:left; padding:7px; font:inherit; width:100%; background:transparent; border-bottom:1px solid var(--el-border-color-lighter); overflow-wrap:anywhere; cursor:pointer; }
.radar button:hover { background:var(--el-fill-color-light); }
.radar strong,.red { color:var(--el-color-danger); }
.yellow { color:var(--el-color-warning); }
.radar h2 { margin:6px; font-size:14px; }
@media(max-width:1050px) { .cockpit { grid-template-columns:minmax(0,1fr); } .radar { position:static; max-height:155px; } header { position:static; } }

.title { color:var(--el-color-primary); gap:9px; }
h1,h2 { font-size:21px; line-height:1.4; color:var(--el-text-color-primary); margin:0; }
h2 { font-size:16px; }
.notice { background:var(--el-color-warning-light-9); border-left:4px solid var(--el-color-warning); padding:12px 18px; border-radius:6px; margin:12px 0; line-height:1.8; }
.notice strong { font-size:15px; color:var(--el-text-color-primary); }
.meta,.section-head span,small { color:var(--el-text-color-secondary); font-size:12px; }
.meta { margin:10px 0; }
.tiles { display:grid; grid-template-columns:repeat(auto-fit,minmax(156px,1fr)); gap:12px; }
.tile,.panel { background:var(--el-bg-color); border:1px solid var(--el-border-color-lighter); border-radius:9px; padding:14px 18px; }
.tiles { margin-bottom:10px; } .tile { padding:6px 10px; } .tile b { margin-left:8px; font-size:16px; color:var(--el-text-color-primary); }
.panel { margin-top:14px; }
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
</style>
