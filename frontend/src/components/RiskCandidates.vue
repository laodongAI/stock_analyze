<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { apiGet } from "@/api/http";
import { amount } from "@/api/risk";

interface Candidate {
  code:string; name:string; price?:number; chg_pct?:number; stock_chg?:number; premium?:number;
  ts?:string; issue_scale:number|null; event:string;
  breakout:{time:string;ratio:number;close:number;above_high:boolean}|null;
}
const emit=defineEmits<{select:[code:string,period:"5"|"15"]}>();
defineProps<{ compact?:boolean }>();
const opened=ref(false), loading=ref(false), error=ref("");
const period=ref<"5"|"15">("5"), mode=ref("全部"), exclude=ref(false), search=ref("");
const list=ref<Candidate[]>([]);
const storage="risk.watchlist.v1";
function readList():string[] {
  try {
    const raw=JSON.parse(localStorage.getItem(storage)||"[]");
    return Array.isArray(raw)?raw.filter(c=>typeof c==="string" && /^\d{6}$/.test(c)):[];
  } catch { return []; }
}
const saved=ref(readList());
function toggle(code:string) {
  saved.value=saved.value.includes(code)?saved.value.filter(c=>c!==code):[...saved.value,code];
  try { localStorage.setItem(storage,JSON.stringify(saved.value)); } catch { error.value="仅本次会话保存自选"; }
}
let id=0;
async function load() {
  const seq=++id;
  loading.value=true;
  error.value="";
  list.value=[];
  try {
    const result=await apiGet<{items:Candidate[]}>("/api/v1/risk/candidates?period="+period.value);
    if (seq===id) list.value=result.items;
  } catch(e) { if(seq===id) error.value=e instanceof Error ? e.message : "候选池不可用"; }
  finally { if(seq===id) loading.value=false; }
}
watch(period,load);
function open(pool:string) {
  mode.value=pool;
  opened.value=true;
  void load();
}
const dual=(c:Candidate)=>c.price!=null && c.premium!=null ? c.price+c.premium : Infinity;
const visible=computed(()=>list.value.filter(c=>{
  if (!(c.code+c.name).includes(search.value) || (exclude.value && c.event!=="未核实")) return false;
  switch(mode.value) {
    case "自选": return saved.value.includes(c.code);
    case "双低": return Number.isFinite(dual(c));
    case "高弹性": return c.issue_scale!=null && c.issue_scale>0 && c.issue_scale<=5 && (c.stock_chg??0)>=5;
    case "放量突破": return c.breakout?.above_high && c.breakout.ratio>=2;
    default: return true;
  }
}).sort((a,b)=>mode.value==="双低"?dual(a)-dual(b):(b.breakout?.ratio??0)-(a.breakout?.ratio??0))
  .slice(0,mode.value==="双低"?30:undefined));
</script>
<template>
  <el-button v-if="!compact" size="small" @click="open('自选')">自选 {{ saved.length }}</el-button>
  <el-button size="small" @click="open('全部')">{{ compact ? '候选与自选' : '候选 / 异动' }} ›</el-button>
  <el-drawer v-model="opened" size="min(900px,95vw)" title="候选池 · 本地快照" append-to-body>
    <div class="filters">
      <el-radio-group v-model="mode" size="small">
        <el-radio-button v-for="m in ['全部','自选','双低','高弹性','放量突破']" :key="m" :value="m">{{ m }}</el-radio-button>
      </el-radio-group>
      <el-radio-group v-model="period" size="small"><el-radio-button value="5">5 分钟</el-radio-button><el-radio-button value="15">15 分钟</el-radio-button></el-radio-group>
      <el-button size="small" @click="load">刷新</el-button>
      <el-input v-model.trim="search" clearable style="width:160px" placeholder="名称或代码" />
      <el-checkbox v-model="exclude">排除已记录赎回线索</el-checkbox>
      <b>{{ visible.length }} 只</b>
    </div>
    <p>双低取价格加溢价率百分点最低 30 只。高弹性按发行规模不超过 5 亿元且正股涨幅 ≥ 5% 筛选。突破要求收盘高于前 20 根最高价、同段量比 ≥ 2。未核实仍有风险。</p>
    <el-alert v-if="error" :title="error" type="warning" :closable="false"/>
    <p v-if="list.length">全池 {{ list.length }} 只，{{ list.filter(c=>c.breakout).length }} 只有可比的 {{ period }} 分钟量能。缺线或量能口径不一致的标的不参与放量突破筛选。</p>
    <el-table :data="visible" v-loading="loading" height="62vh" size="small" empty-text="没有符合条件的记录">
      <el-table-column label="自选" width="56"><template #default="{row}">
        <el-button link @click="toggle(row.code)">{{ saved.includes(row.code)?'★':'☆' }}</el-button>
      </template></el-table-column>
      <el-table-column label="切换图表" width="104"><template #default="{row}">
        <el-button link type="primary" @click="emit('select',row.code,period); opened=false">{{ row.name }}</el-button><br>{{ row.code }}
      </template></el-table-column>
      <el-table-column label="快照 / 涨跌" width="158"><template #default="{row}">{{ amount(row.price,3) }} / {{ amount(row.chg_pct) }}%<br>{{ row.ts || '缺快照' }}</template></el-table-column>
      <el-table-column label="溢价 / 正股涨跌" width="135"><template #default="{row}">{{ amount(row.premium) }}% / {{ amount(row.stock_chg) }}%</template></el-table-column>
      <el-table-column label="发行规模 / 亿" width="100" prop="issue_scale"/>
      <el-table-column label="同段量比 / 收盘" width="154"><template #default="{row}">{{ amount(row.breakout?.ratio) }} / {{ amount(row.breakout?.close,3) }}<br>{{ row.breakout?.time }}</template></el-table-column>
      <el-table-column label="事件" prop="event" min-width="100"/>
    </el-table>
  </el-drawer>
</template>
<style scoped>
.filters {display:flex; align-items:center; gap:10px; flex-wrap:wrap;}
p {font-size:12px;color:var(--el-text-color-secondary);line-height:1.7;}
</style>
