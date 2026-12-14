<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ElMessage } from "element-plus";
import { apiGet, apiPost } from "@/api/http";

const props = defineProps<{ runId: string; timeframe?: string }>();
const externalAccountId = ref("");
const timezone = ref("Asia/Shanghai");
const externalOrderId = ref("");
const selectedV2OrderId = ref("");
const orders = ref<any[]>([]);
const mappings = ref<any[]>([]);
const deals = ref<any[]>([]);
const reconciliation = ref<any>(null);
const loadingOrders = ref(false);
const savingMapping = ref(false);
const syncing = ref(false);
const reconciling = ref(false);
const error = ref("");
const selectedOrder = computed(() => orders.value.find(item => item.order_id === selectedV2OrderId.value));

async function loadOrders() {
  if (!props.runId) return;
  loadingOrders.value = true;
  error.value = "";
  try {
    const result: any = await apiGet(`/api/v2/strategy/backtests/runs/${encodeURIComponent(props.runId)}/paper-orders`);
    orders.value = result?.orders || [];
    if (!selectedV2OrderId.value && orders.value.length) selectedV2OrderId.value = orders.value[0].order_id;
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
    orders.value = [];
  } finally {
    loadingOrders.value = false;
  }
}

async function loadEvidence() {
  if (!externalAccountId.value.trim()) {
    ElMessage.warning("请先填写券商资金账号标识");
    return;
  }
  try {
    const query = new URLSearchParams({
      external_account_id: externalAccountId.value.trim(),
    });
    const [mappingResult, dealResult] = await Promise.all([
      apiGet<any>(`/api/v2/strategy/paper/external/order-mappings?${query.toString()}&run_id=${encodeURIComponent(props.runId)}`),
      apiGet<any>(`/api/v2/strategy/paper/external/deals?${query.toString()}`),
    ]);
    mappings.value = mappingResult?.mappings || [];
    deals.value = dealResult?.fills || [];
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
  }
}

async function saveMapping() {
  if (savingMapping.value) return;
  if (!externalAccountId.value.trim() || !externalOrderId.value.trim() || !selectedOrder.value) {
    ElMessage.warning("请填写券商委托编号并选择对应的 V2 原始委托");
    return;
  }
  savingMapping.value = true;
  error.value = "";
  try {
    await apiPost("/api/v2/strategy/paper/external/order-mappings", {
      source: "eastmoney",
      external_account_id: externalAccountId.value.trim(),
      external_order_id: externalOrderId.value.trim(),
      v2_order_id: selectedOrder.value.order_id,
      run_id: props.runId,
      timeframe: props.timeframe || "5m",
      strategy_version: selectedOrder.value.strategy_version,
    });
    externalOrderId.value = "";
    await loadEvidence();
    ElMessage.success("券商委托编号已绑定到精确 V2 委托；原始 OCR 成交记录不会被改写");
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    savingMapping.value = false;
  }
}

async function syncOcrDeals() {
  if (syncing.value) return;
  if (!externalAccountId.value.trim()) {
    ElMessage.warning("请填写券商资金账号标识");
    return;
  }
  syncing.value = true;
  error.value = "";
  reconciliation.value = null;
  try {
    const result: any = await apiPost("/api/v2/strategy/paper/external/deals/sync-from-ocr", {
      external_account_id: externalAccountId.value.trim(),
      timezone: timezone.value,
      limit: 2000,
    });
    ElMessage.success(`OCR 成交读取 ${result.ocr_rows || 0} 条，新增 ${result.persistence?.inserted || 0} 条，重放 ${result.persistence?.replayed || 0} 条`);
    await loadEvidence();
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    syncing.value = false;
  }
}

async function runReconciliation() {
  if (reconciling.value) return;
  if (!externalAccountId.value.trim()) {
    ElMessage.warning("请填写券商资金账号标识");
    return;
  }
  reconciling.value = true;
  error.value = "";
  reconciliation.value = null;
  try {
    reconciliation.value = await apiGet<any>(
      `/api/v2/strategy/backtests/runs/${encodeURIComponent(props.runId)}/external-reconciliation?external_account_id=${encodeURIComponent(externalAccountId.value.trim())}`,
    );
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
  } finally {
    reconciling.value = false;
  }
}

watch(() => props.runId, () => {
  orders.value = [];
  mappings.value = [];
  deals.value = [];
  reconciliation.value = null;
  void loadOrders();
}, { immediate: true });
</script>

<template>
  <section class="external-broker-panel">
    <div class="broker-intro">
      <div>
        <b>东方财富真实成交对账</b>
        <p>先同步 V1 OCR 成交，再将券商委托编号精确绑定到本次运行的 V2 原始委托。券商成交保存在独立证据表，不会写入模拟账户账本。</p>
      </div>
      <el-tag type="warning" effect="plain">真实成交证据 · 独立账本</el-tag>
    </div>
    <el-form inline label-width="105px" class="broker-form">
      <el-form-item label="券商账户标识">
        <el-input v-model="externalAccountId" placeholder="本地脱敏标识，如 broker-main" style="width:230px" />
      </el-form-item>
      <el-form-item label="成交时区">
        <el-select v-model="timezone" style="width:180px">
          <el-option label="Asia/Shanghai" value="Asia/Shanghai" />
          <el-option label="UTC" value="UTC" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-button :loading="syncing" :disabled="!externalAccountId.trim()" @click="syncOcrDeals">从 OCR 数据库同步成交</el-button>
        <el-button :disabled="!externalAccountId.trim()" @click="loadEvidence">读取已保存证据</el-button>
        <el-button type="primary" :loading="reconciling" :disabled="!externalAccountId.trim()" @click="runReconciliation">生成逐笔对账报告</el-button>
      </el-form-item>
    </el-form>
    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error" />
    <el-card shadow="never" class="mapping-card">
      <template #header><div class="card-heading"><b>券商委托编号映射</b><el-tag size="small">{{ mappings.length }} 条已绑定</el-tag></div></template>
      <div class="mapping-form">
        <el-input v-model="externalOrderId" placeholder="东方财富当日委托中的委托编号" />
        <el-select v-model="selectedV2OrderId" filterable placeholder="选择本次运行的 V2 原始委托" :loading="loadingOrders">
          <el-option v-for="order in orders" :key="order.order_id"
            :label="`${order.symbol} · ${order.side} · ${order.quantity}张 · ${order.strategy_version} · ${order.order_id}`"
            :value="order.order_id" />
        </el-select>
        <el-button type="primary" :loading="savingMapping" :disabled="!orders.length" @click="saveMapping">固定映射</el-button>
      </div>
      <el-alert type="info" :closable="false"
        title="映射按券商账户 + 委托编号固定；同一委托编号不能改绑到另一个 V2 订单。可先导入 OCR 成交，后补映射，原始记录会自动获得映射关系。" />
      <el-table v-if="mappings.length" :data="mappings" size="small" stripe>
        <el-table-column prop="external_order_id" label="券商委托编号" min-width="170" />
        <el-table-column prop="v2_order_id" label="V2 委托 ID" min-width="190" />
        <el-table-column prop="strategy_version" label="策略版本" min-width="130" />
        <el-table-column prop="timeframe" label="周期" width="80" />
      </el-table>
      <el-empty v-else description="当前账户尚无本运行实例的委托映射" :image-size="44" />
    </el-card>

    <el-card shadow="never" class="deals-card">
      <template #header><div class="card-heading"><b>券商 OCR 成交证据</b><span class="muted">{{ deals.length }} 条记录</span></div></template>
      <el-table v-if="deals.length" :data="deals" size="small" stripe max-height="360">
        <el-table-column prop="timestamp" label="成交时间" min-width="165" />
        <el-table-column prop="external_deal_id" label="券商成交编号" min-width="145" />
        <el-table-column prop="external_order_id" label="券商委托编号" min-width="145" />
        <el-table-column prop="symbol" label="代码" width="90" />
        <el-table-column prop="side" label="方向" width="75" />
        <el-table-column prop="quantity" label="数量" width="75" align="right" />
        <el-table-column prop="price" label="价格" width="90" align="right" />
        <el-table-column prop="fee" label="费用" width="85" align="right" />
        <el-table-column prop="v2_order_id" label="映射 V2 委托" min-width="170" show-overflow-tooltip />
        <el-table-column label="会计资格" width="100"><template #default="{ row }">
          <el-tag size="small" :type="row.accounting_eligible ? 'success' : 'warning'">{{ row.accounting_eligible ? "可对账" : "阻断" }}</el-tag>
        </template></el-table-column>
        <el-table-column label="阻断原因" min-width="180"><template #default="{ row }">{{ row.blockers.join("、") || "—" }}</template></el-table-column>
      </el-table>
      <el-empty v-else description="尚未同步或读取券商成交证据" :image-size="44" />
    </el-card>

    <template v-if="reconciliation">
      <el-card shadow="never" class="reconciliation-card">
        <div class="reconciliation-head">
          <b>同一运行实例逐笔与 FIFO 对账</b>
          <el-tag :type="reconciliation.status === 'matched' ? 'success' : reconciliation.status === 'blocked' ? 'warning' : 'danger'">
            {{ reconciliation.status === "matched" ? "一致" : reconciliation.status === "blocked" ? "阻断" : "存在差异" }}
          </el-tag>
        </div>
        <div class="reconciliation-metrics">
          <div><span>券商成交</span><b>{{ reconciliation.external_fill_count ?? "—" }}</b></div>
          <div><span>V2 模拟成交</span><b>{{ reconciliation.paper_fill_count ?? "—" }}</b></div>
          <div><span>差异项</span><b>{{ reconciliation.difference_count ?? "—" }}</b></div>
          <div><span>运行 ID</span><b class="run-id">{{ reconciliation.run_id }}</b></div>
        </div>
        <el-table v-if="reconciliation.differences?.length" :data="reconciliation.differences" size="small" stripe>
          <el-table-column prop="scope" label="差异范围" width="145" />
          <el-table-column prop="identity" label="委托/交易身份" min-width="220" />
          <el-table-column prop="field" label="差异字段" width="130" />
          <el-table-column label="V2 账本" min-width="150"><template #default="{ row }">{{ row.paper }}</template></el-table-column>
          <el-table-column label="券商成交" min-width="150"><template #default="{ row }">{{ row.broker }}</template></el-table-column>
        </el-table>
        <el-alert v-if="reconciliation.status === 'blocked'" type="warning" :closable="false"
          title="当前仍有未映射委托或缺失费用；服务端拒绝生成 FIFO 一致性结论。" />
        <el-alert v-if="reconciliation.limitations?.length" type="info" :closable="false"
          :title="reconciliation.limitations.join('；')" />
      </el-card>
    </template>
  </section>
</template>

<style scoped>
.external-broker-panel { display:flex; flex-direction:column; gap:12px; min-width:0; }
.broker-intro,.card-heading,.reconciliation-head { display:flex; align-items:center; justify-content:space-between; gap:10px; }
.broker-intro p { margin:5px 0 0; color:var(--el-text-color-secondary); font-size:12px; line-height:1.6; }
.broker-form { padding:10px; border:1px solid var(--el-border-color-lighter); border-radius:8px; }
.mapping-form { display:grid; grid-template-columns:minmax(180px,1fr) minmax(260px,2fr) auto; gap:8px; margin-bottom:12px; }
.reconciliation-metrics { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; margin:12px 0; }
.reconciliation-metrics>div { display:flex; flex-direction:column; gap:5px; min-width:0; padding:10px; background:var(--el-fill-color-lighter); border-radius:7px; }
.reconciliation-metrics span,.muted { color:var(--el-text-color-secondary); font-size:12px; }
.reconciliation-metrics b { font-size:16px; overflow-wrap:anywhere; }
.reconciliation-metrics .run-id { font-size:11px; }
@media(max-width:800px) { .broker-intro { align-items:flex-start; flex-direction:column; } .mapping-form { grid-template-columns:1fr; } .reconciliation-metrics { grid-template-columns:repeat(2,minmax(0,1fr)); } }
</style>
