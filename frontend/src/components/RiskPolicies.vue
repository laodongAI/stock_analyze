<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from "vue";
import { apiGet, apiPost } from "@/api/http";
import { policies, policyAt, type Policy, type Limits, type Thresholds } from "@/utils/advisorGate";
const path="/api/v1/risk/policies";
const emit=defineEmits<{update:[versions:Policy[]]}>();
const versions=shallowRef<Policy[]>([]);
const open=ref(false), busy=ref(false), error=ref(""), message=ref("");
const draft=ref<Policy>();
const kinds=["equity","balanced","debt"] as const;
const tiers:Record<keyof Thresholds,string>={callDays:"强赎计数（日）",exitDays:"退出窗口（交易日）",
  callRemaining:"距满足（日）",resetDays:"下修计数（日）",weakDays:"拒绝后弱势（日）",floorMonths:"剩余月数",
  premium:"高溢价（%）",swing:"振幅（%）",drop:"溢价突变（百分点）",hotRatio:"量比（倍）"};
const limits:Record<keyof Limits,string>={block:"阻断分界",reduce:"只减分界",tighten:"收紧分界",
  cooldown:"恢复冷却（秒）",maxWeight:"单券上限（%）",sectorWeight:"行业上限（%）",maxSpread:"最大价差（基点）",discount:"阻力折扣（0–0.2）"};
const today=()=>new Date().toLocaleDateString("sv-SE",{timeZone:"Asia/Shanghai"});
const current=computed(()=>policyAt(today(),versions.value));
function apply(rows:Policy[]) {
  const history=[...policies,...rows];
  policyAt(today(),history);
  versions.value=history;
  emit("update",history);
  const next=structuredClone(history.at(-1)!);
  delete next.created_at;
  const start=next.effective_from>today()?next.effective_from:today();
  next.effective_from=new Date(Date.parse(start)+86400000).toISOString().slice(0,10);
  next.operator="";next.version="";
  draft.value=next;
}
async function load() {
  busy.value=true;error.value="";
  try {apply((await apiGet<{versions:Policy[]}>(path)).versions);}
  catch {error.value="配置历史读取失败，暂停评分";emit("update",[]);}
  finally {busy.value=false;}
}
async function save() {
  if(!draft.value || busy.value)return;
  message.value="";error.value="";
  busy.value=true;
  try {
    const proposal=JSON.parse(JSON.stringify(draft.value));
    policyAt(today(),[...versions.value,proposal]);
    if(proposal.effective_from<=today())throw Error("仅可安排次日或之后生效");
    apply((await apiPost<{versions:Policy[]}>(path,proposal)).versions);
    message.value="已追加版本。当前交易日的规则保持不变。";
  } catch(e) {error.value=e instanceof Error?e.message:"保存失败";}
  finally {busy.value=false;}
}
onMounted(load);
</script>
<template>
  <el-button link size="small" @click="open=true">阈值管理 · {{ current?.version||'待核验' }}</el-button>
  <el-drawer v-model="open" append-to-body size="min(700px,96vw)" title="风控阈值 · 版本管理">
    <p>仅影响只读评估。指数、行业、正股、转债权重分别为 20%、20%、30%、30%。缺证直接阻断，恢复需高出分界 3 分并持续通过冷却期。</p>
    <details v-for="v in versions" :key="v.version"><summary>{{ v.version }} · {{ v.effective_from }} 生效 · {{ v.operator }}</summary><pre>{{ JSON.stringify(v,null,2) }}</pre></details>
    <el-button size="small" @click="load" :loading="busy">重新读取</el-button>
    <template v-if="draft">
      <h3>追加新版本</h3>
      <div class="fields">
        <label>版本号<el-input v-model.trim="draft.version" placeholder="例如 SR-M2" maxlength="48"/></label>
        <label>操作人<el-input v-model.trim="draft.operator" maxlength="48"/></label>
        <label>生效日<el-input type="date" v-model="draft.effective_from"/></label>
        <label v-for="(title,k) in limits" :key="k">{{ title }}<el-input-number size="small" v-model="draft.limits[k]" :controls="false"/></label>
      </div>
      <table><thead><tr><th>分层规则</th><th>偏股</th><th>平衡</th><th>偏债</th></tr></thead>
        <tbody><tr v-for="(title,k) in tiers" :key="k"><td>{{ title }}</td>
          <td v-for="kind in kinds" :key="kind"><el-input-number v-model="draft.groups[kind][k]" size="small" :controls="false"/></td>
        </tr></tbody>
      </table>
      <el-button type="primary" :loading="busy" @click="save">保存并安排生效</el-button>
    </template>
    <p role="alert" style="color:var(--el-color-danger)">{{ error }}</p><p role="status">{{ message }}</p>
  </el-drawer>
</template>
<style scoped>
.fields {display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:8px;}
label {display:grid;gap:5px;font-size:13px;}
table {margin:16px 0;width:100%;font-size:13px;}
td {padding:4px;}th {text-align:left;}
table :deep(.el-input-number){width:100%;min-width:52px;}
details {margin:8px 0;cursor:pointer;} pre {overflow:auto;}
</style>
