<script setup lang="ts">
import { computed, ref } from "vue";
import { OPERATOR_CATALOG } from "@/modules/strategy-v2/operatorCatalog";
import type { StrategyKind } from "@/modules/strategy-v2/types";

type WorkspaceTab = "nodes" | "strategies" | "suites" | "runs" | "reviews";
const activeTab = ref<WorkspaceTab>("nodes");
const activeKind = ref<StrategyKind>("buy");

const tabs: Array<{ key: WorkspaceTab; label: string; description: string }> = [
  { key: "nodes", label: "节点库", description: "管理可复用、可版本化的策略逻辑节点。" },
  { key: "strategies", label: "策略构建", description: "使用节点和逻辑表达式组装选债、买入、卖出及风控策略。" },
  { key: "suites", label: "策略套装", description: "将四类策略的精确版本绑定为不可变套装。" },
  { key: "runs", label: "回测与模拟", description: "使用同一策略运行时执行历史回测和实时模拟。" },
  { key: "reviews", label: "策略复盘", description: "自动复盘、人工复盘、问题归因和版本回归。" },
];

const kinds: Array<{ value: StrategyKind; label: string }> = [
  { value: "selection", label: "选债策略" },
  { value: "buy", label: "买入策略" },
  { value: "sell", label: "卖出策略" },
  { value: "risk", label: "风控策略" },
];

const operators = computed(() => OPERATOR_CATALOG);
const activeDescription = computed(() => tabs.find((tab) => tab.key === activeTab.value)?.description ?? "");
</script>

<template>
  <main class="strategy-v2">
    <header class="workspace-header">
      <div>
        <div class="eyebrow">STRATEGY WORKSPACE / V2</div>
        <h1>策略工作台</h1>
        <p>节点化构建 · 不可变版本 · 统一回测与模拟 · 可追溯复盘</p>
      </div>
      <el-tag type="warning" effect="plain">V2 建设中 · 不连接真实下单</el-tag>
    </header>

    <nav class="workspace-tabs" aria-label="策略工作区">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        type="button"
        :class="{ active: activeTab === tab.key }"
        @click="activeTab = tab.key"
      >
        {{ tab.label }}
      </button>
    </nav>

    <section class="workspace-panel">
      <div class="panel-heading">
        <div>
          <h2>{{ tabs.find((tab) => tab.key === activeTab)?.label }}</h2>
          <p>{{ activeDescription }}</p>
        </div>
        <el-tag type="info" effect="plain">独立于 V1</el-tag>
      </div>

      <template v-if="activeTab === 'nodes'">
        <div class="principle-grid">
          <article><strong>版本固定</strong><span>每个节点以 node_id + version 固定引用。</span></article>
          <article><strong>输入有契约</strong><span>参数、数据周期、预热长度和输出类型明确。</span></article>
          <article><strong>结果可解释</strong><span>输出命中状态、实际值、原因和数据质量。</span></article>
        </div>
        <el-empty description="节点目录 API 接入后，将在这里展示指标、量价、正股联动、市场环境和风控节点。" />
      </template>

      <template v-else-if="activeTab === 'strategies'">
        <div class="builder-toolbar">
          <el-radio-group v-model="activeKind">
            <el-radio-button v-for="kind in kinds" :key="kind.value" :value="kind.value">
              {{ kind.label }}
            </el-radio-button>
          </el-radio-group>
          <el-tag effect="plain">{{ activeKind.toUpperCase() }} 策略定义</el-tag>
        </div>
        <div class="operator-groups">
          <article v-for="group in ['logic', 'compare', 'set']" :key="group" class="operator-group">
            <h3>{{ group === 'logic' ? '逻辑运算' : group === 'compare' ? '比较运算' : '集合运算' }}</h3>
            <el-tag
              v-for="operator in operators.filter((item) => item.group === group)"
              :key="operator.value"
              effect="plain"
              class="operator-tag"
            >{{ operator.label }}</el-tag>
          </article>
        </div>
        <el-alert
          title="构建器采用受限 AST，不执行用户 Python 代码。"
          type="info"
          :closable="false"
          show-icon
        />
        <el-empty description="可视化节点画布将在节点目录 API 和策略版本接口完成后启用。" />
      </template>

      <template v-else>
        <el-empty
          :description="activeTab === 'suites'
            ? '套装版本固定绑定选债、买入、卖出、风控四类策略。'
            : activeTab === 'runs'
              ? '回测和模拟共用策略决策运行时，成交适配器独立。'
              : '自动报告与人工结论共同形成可追溯的策略优化任务。'"
        />
      </template>
    </section>
  </main>
</template>

<style scoped>
.strategy-v2 { min-height: 100%; padding: 24px; color: var(--el-text-color-primary); }
.workspace-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; margin-bottom: 22px; }
.eyebrow { color: var(--el-color-primary); font-size: 11px; font-weight: 700; letter-spacing: .12em; }
h1 { margin: 8px 0 6px; font-size: 25px; font-weight: 700; }
.workspace-header p, .panel-heading p { margin: 0; color: var(--el-text-color-secondary); font-size: 13px; }
.workspace-tabs { display: flex; gap: 6px; overflow-x: auto; border-bottom: 1px solid var(--el-border-color); }
.workspace-tabs button { flex: 0 0 auto; padding: 12px 16px; border: 0; border-bottom: 2px solid transparent; background: transparent; color: var(--el-text-color-secondary); cursor: pointer; font: inherit; }
.workspace-tabs button.active { border-bottom-color: var(--el-color-primary); color: var(--el-color-primary); font-weight: 650; }
.workspace-panel { margin-top: 18px; padding: 20px; border: 1px solid var(--el-border-color); border-radius: 10px; background: var(--el-bg-color); }
.panel-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 18px; }
.panel-heading h2 { margin: 0 0 6px; font-size: 18px; }
.principle-grid, .operator-groups { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin: 18px 0; }
.principle-grid article, .operator-group { display: flex; flex-direction: column; gap: 8px; padding: 14px; border: 1px solid var(--el-border-color); border-radius: 8px; }
.principle-grid strong, .operator-group h3 { margin: 0; font-size: 13px; }
.principle-grid span { color: var(--el-text-color-secondary); font-size: 12px; line-height: 1.6; }
.operator-group { flex-direction: row; flex-wrap: wrap; align-content: flex-start; }
.operator-group h3 { flex-basis: 100%; margin-bottom: 4px; }
.operator-tag { margin: 0; }
.builder-toolbar { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
@media (max-width: 760px) {
  .strategy-v2 { padding: 14px; }
  .workspace-header, .panel-heading { flex-direction: column; }
  .principle-grid, .operator-groups { grid-template-columns: 1fr; }
  .builder-toolbar { align-items: flex-start; flex-direction: column; }
}
</style>
