<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { amount, displayTime, previewBuy, type RiskReport, type Intent } from "@/api/risk";
import { apiGet } from "@/api/http";
import { analyseStructure, type StructureInput } from "@/utils/swing";

const props = defineProps<{ accountId: string; intent: Intent; revision?: string }>();
const result = ref<RiskReport>();
const structure = ref<StructureInput>();
const levels = computed(() => structure.value && analyseStructure(structure.value));
const busy = ref(false);
const error = ref("");
let request = 0;
const trial = computed(() => result.value?.trial);
const blocks = computed(() => result.value?.rule_results.filter(r => r.decision === "BLOCK") || []);
watch(() => [props.accountId, props.revision, props.intent.code, props.intent.quantity,
  props.intent.limit_price, props.intent.stop_price], () => {
  request++;
  structure.value = undefined;
  busy.value = false;
  error.value = "";
  result.value = undefined;
}, { flush: "sync" });

async function calculate() {
  const { code, limit_price, stop_price, quantity } = props.intent;
  if (!props.accountId || !/^[0-9]{6}$/.test(code) || !limit_price || !stop_price ||
      stop_price < 0.01 || stop_price >= limit_price || !quantity || quantity < 10 || quantity % 10) {
    error.value = "请选择账户，输入六位代码、低于限价的正止损价及 10 张的整数倍数量。";
    return;
  }
  const id = ++request;
  busy.value = true;
  result.value = undefined;
  error.value = "";
  try {
    const [report, bars] = await Promise.all([
      previewBuy(props.accountId, props.intent),
      apiGet<StructureInput>("/api/v1/risk/structure/bond/" + code).catch(() => undefined),
    ]);
    if (id === request) {
      result.value = report;
      structure.value = bars;
    }
  } catch (e) {
    if (id === request) error.value = e instanceof Error ? e.message : "试算失败";
  } finally {
    if (id === request) busy.value = false;
  }
}
</script>

<template>
  <div class="trial">
    <el-button type="primary" :loading="busy" @click="calculate">风控师试算</el-button>
    <span class="note">只读核算资金和止损预算，不提交委托</span>
    <p v-if="error" role="alert" class="danger">{{ error }}</p>
    <div v-if="result" aria-live="polite" class="result">
      <strong v-if="blocks.length" class="danger">预算检查未通过 · {{ blocks.map(b => b.reason).join("、") }}</strong>
      <strong v-else-if="!trial" class="danger">缺少可靠的风险预留信息，无法试算</strong>
      <strong v-else>本次数量在资金和止损预算内</strong>
      <span class="note">评估于 {{ displayTime(result.assessed_at) }}</span>
      <div v-if="trial" class="figures">
        <div>预计损失（元）<b>{{ amount(trial.new_risk, 4) }}</b></div>
        <div>剩余预算（元）<b>{{ amount(trial.remaining_budget_before_order, 4) }}</b></div>
        <div>资金预留（元）<b>{{ amount(trial.cash_required) }}</b></div>
        <div>两项约束上限<b>{{ trial.budget_max }} 张</b></div>
      </div>
      <p v-if="trial">
        权益的 2% 为 {{ amount(trial.risk_budget) }} 元，扣除同券在途 {{ amount(trial.pending_risk) }} 元和持仓保护 {{ amount(trial.protected_risk) }} 元。
        每张预计损失 {{ amount(trial.risk_per_bond, 6) }} 元，风险上限 {{ trial.max_quantity }} 张，资金上限 {{ trial.cash_max }} 张。
        已计双边佣金（单边 {{ amount(trial.commission_rate * 100, 3) }}%）、滑点（单边 {{ amount(trial.slippage_rate * 100, 3) }}%）和 0.01% 缓冲，按未舍入金额判断。
      </p>
      <div v-if="trial && levels && trial.limit_price && trial.stop_price && !levels.stale" class="position-check">
        <b>{{ structure?.as_of }} 收盘结构 · {{ levels.next.title }}</b>
        <div v-if="levels.supports[0]">
          S1 下沿 {{ amount(levels.supports[0].low,3) }} ·
          {{ trial.limit_price < levels.supports[0].low ? "限价低于支撑下沿，原支撑假设需重估" :
            trial.stop_price >= levels.supports[0].low ? "止损在支撑下沿或其上方，区内波动可能触发" : "止损低于支撑下沿，仍需核对跳空风险" }}
        </div>
        <div v-if="levels.resistances[0]">
          R1 下沿 {{ amount(levels.resistances[0].low,3) }} ·
          {{ trial.limit_price >= levels.resistances[0].low ? "限价已接近或越过阻力，避免沿用区间假设" :
            "限价至阻力下沿的毛空间 " + amount(levels.resistances[0].low - trial.limit_price,3) + " 元/张" }}
        </div>
        <div>{{ levels.next.invalidation }}</div>
      </div>
      <p v-else-if="trial">缺少同日完整结构，仅展示账本试算。</p>
      <div class="danger">交易证据不足，试算结果不能用于放行。跳空或无法成交时，实际损失可能更高。</div>
      <details>
        <summary>查看 {{ result.rule_results.length }} 项核验结果</summary>
        <div v-for="(r, i) in result.rule_results" :key="i">
          {{ r.code }} {{ r.reason }} · {{ r.action }}（{{ r.source }} · {{ r.actual ?? "缺失" }} / {{ r.threshold ?? "—" }}）
        </div>
      </details>
    </div>
  </div>
</template>

<style scoped>
.trial { font-size:13px; line-height:1.8; color:var(--el-text-color-regular); margin:10px 0; }
.note { color:var(--el-text-color-secondary); margin-left:10px; }
.result { margin-top:12px; border-top:1px solid var(--el-border-color-lighter); padding-top:12px; }
.figures { display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:8px; margin-top:10px; }
.figures div { background:var(--el-fill-color-light); padding:8px 12px; border-radius:6px; }
.figures b { display:block; color:var(--el-text-color-primary); font-size:17px; }
.position-check { padding:10px 14px; margin-bottom:10px; border-left:3px solid var(--el-color-primary); background:var(--el-fill-color-light); }
.danger { color:var(--el-color-danger); }
summary { cursor:pointer; color:var(--el-color-primary); }
</style>
