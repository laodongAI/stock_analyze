<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from "vue";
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
const alerts = computed(() => rules.value.filter(r => ["EVENT_CONFLICT", "REDEMPTION", "STOP_BUDGET", "USED_BUDGET",
  "BALANCE", "RESERVATIONS", "ACCOUNT_TIME", "INACTIVE", "BROKER_RECONCILIATION"].includes(r.rule_id)));
const tiles = computed(() => {
  const m = report.value!.metrics;
  return [
    [live.value ? "快照总资产" : "账本权益", m.equity],
    ["可用资金", m.available_cash], ["持仓市值", m.position_value],
    [live.value ? "快照当日损益" : "冻结资金", live.value ? m.day_pnl : m.frozen_cash],
    ["含在途敞口", m.exposure],
  ];
});
const decisionNames: Record<string, string> = { WARN: "需关注", BLOCK: "阻断", DATA_UNAVAILABLE: "证据不足" };
const valueOf = (v: unknown) => Array.isArray(v) ? v.map(i => i ?? "缺失").join(" / ") : v ?? "缺失";
let sequence = 0;

async function load(refresh: boolean) {
  const request = ++sequence;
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
    if (request === sequence) busy.value = false;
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
onMounted(() => load(true));
</script>

<template>
  <section class="advisor">
    <header>
      <div class="title"><el-icon :size="25"><FirstAidKit /></el-icon><h1>风控师</h1><el-tag type="info" effect="plain">只读评估</el-tag></div>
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
      <div class="notice" role="status">
        <div>
          <strong>{{ report.decision === "DATA_UNAVAILABLE" ? "证据不足，无法确认交易条件" : "仅完成账本检查" }}</strong>
          <div v-for="r in alerts" :key="r.rule_id + r.code">{{ r.code }} {{ r.reason }} · {{ r.actual ?? r.action }}</div>
          <div v-if="!alerts.length">{{ rules[0]?.reason }} · {{ rules[0]?.action }}</div>
        </div>
        <el-button v-if="live" plain @click="$router.push('/em')">前往东方财富同步</el-button>
        <el-button v-else-if="manual" plain @click="tab = 'trial'">买入风险试算</el-button>
      </div>
      <div class="meta">
        <span>{{ live ? "资金快照" : manual ? "账本更新" : "账本读取" }} {{ displayTime(report.as_of) }}</span>
        <span>评估时间 {{ displayTime(report.assessed_at) }} · 北京时间 · 金额单位为元</span>
      </div>
      <div class="tiles">
        <div v-for="[label, value] in tiles" :key="String(label)" class="tile">
          {{ label }}<b>{{ amount(value) }}</b>
        </div>
      </div>
      <p class="meta">敞口含持仓市值和在途买单预留。横线表示未核实。自动执行状态尚未接入，本页不授权交易、不触发停机或自动止损。</p>

      <PriceStructure ref="structure" :initial="initialCode" :revision="report.assessment_id" :manual="manual" @trial="startTrial" />
      <section class="panel">
        <div class="section-head"><h2>持仓健康</h2><span>{{ report.positions.length }} 只持仓 · 按市值排序</span></div>
        <div v-if="report.positions.length" class="scroll">
          <table><thead><tr>
            <th>证券</th><th>持有数量</th><th>成本 / 估值</th><th>市值</th><th>占账户权益</th><th>保护止损</th><th>估值记录时间</th><th>核验</th>
          </tr></thead>
          <tbody><tr v-for="p in report.positions" :key="p.code">
            <td><el-button link type="primary" @click="structure?.select(p.code)">{{ p.name || p.code }}</el-button><small>{{ p.code }} · 支撑阻力</small></td>
            <td>{{ p.quantity }}<small v-if="p.available != null">可用 {{ p.available }}</small></td>
            <td>{{ amount(p.cost,3) }} / {{ amount(p.mark,3) }}</td>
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
.advisor { max-width:1500px; margin:auto; font-size:13px; color:var(--el-text-color-regular); line-height:1.6; font-variant-numeric:tabular-nums; padding:4px 0 24px; }
header,.title,.tools,.notice,.meta,.section-head { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
header { margin-bottom:16px; }
.title { color:var(--el-color-primary); gap:9px; }
h1,h2 { font-size:21px; line-height:1.4; color:var(--el-text-color-primary); margin:0; }
h2 { font-size:16px; }
.notice { background:var(--el-color-warning-light-9); border-left:4px solid var(--el-color-warning); padding:12px 18px; border-radius:6px; margin:12px 0; line-height:1.8; }
.notice strong { font-size:15px; color:var(--el-text-color-primary); }
.meta,.section-head span,small { color:var(--el-text-color-secondary); font-size:12px; }
.meta { margin:10px 0; }
.tiles { display:grid; grid-template-columns:repeat(auto-fit,minmax(156px,1fr)); gap:12px; }
.tile,.panel { background:var(--el-bg-color); border:1px solid var(--el-border-color-lighter); border-radius:9px; padding:14px 18px; }
.tile b { display:block; margin-top:5px; font-size:clamp(17px,1.55vw,23px); color:var(--el-text-color-primary); }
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
