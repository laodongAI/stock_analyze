<script setup lang="ts">
import { computed } from "vue";
import { useRouter } from "vue-router";
import { amount } from "@/api/risk";
import type { Badge } from "@/utils/advisorGate";

const props=defineProps<{code:string; name?:string; at:string; available?:number; warning:string}>();
const draft=defineModel<Badge>();
const router=useRouter();
const half=computed(()=>props.available!=null && props.available>=20 ? Math.floor(props.available/20)*10 : 0);
function transfer() {
  if (!draft.value || draft.value.key==="成本") return;
  const side=draft.value.key==="B"?"buy":"sell";
  void router.push({path:"/trade",query:{code:props.code,name:props.name??"",from:"advisor",
    reference:amount(draft.value.price,3).replaceAll(",",""),intent:side,
    quantity:side==="sell" && half.value ? String(half.value) : "",at:props.at}});
}
</script>
<template>
  <el-dialog :model-value="!!draft" title="推演草稿 · 尚未下单" width="min(460px,95vw)" append-to-body @close="draft=undefined">
    <p>{{ code }} · {{ draft?.detail }} · 参考 {{ amount(draft?.price,3) }} · {{ at }}</p>
    <p v-if="draft?.key!=='B'">快照可卖 {{ available??'未知' }} 张，{{ half ? '半仓按 10 张向下取整 '+half+' 张' : '可卖量不足或未核实，数量留空' }}。</p>
    <p>仅带入参考草稿，禁止从推演直接下单。价格与数量须在工作台重新核验。</p>
    <p v-if="warning" style="color:var(--el-color-danger)">{{ warning }}</p>
    <el-button @click="draft=undefined">取消</el-button>
    <el-button type="primary" @click="transfer">确认转至只读草稿</el-button>
  </el-dialog>
</template>
