<script setup lang="ts">
/** 转债搜索选择器（旧 picker.js 的组件化）：输入过滤本地 universe + 回显现价。 */
import { computed, ref } from "vue";
import { useMarketStore } from "@/stores/market";

const props = defineProps<{ modelValue: string; label?: string }>();
const emit = defineEmits<{ (e: "update:modelValue", v: string): void;
                            (e: "select", row: { code: string; name: string; price: number | null }): void }>();
const market = useMarketStore();
const query = ref("");
const show = ref(false);
const active = ref(0);

/** 输入框回显：跨页「下单/卖出」直达会由父组件程序化设置 modelValue（预填），
 *  若只显示内部 query 会保持空白，用户误以为没带上代码又要重新输入。
 *  编辑中（下拉展开）显示用户输入；否则把 modelValue 映射回「名称 代码」。 */
const display = computed(() => {
  if (show.value) return query.value;
  const b = market.bonds.find((x) => x.code === props.modelValue);
  return b ? `${b.name} ${b.code}` : props.modelValue || query.value;
});

const hits = computed(() => {
  const q = query.value.trim();
  if (!q) return [];
  return market.bonds
    .filter((b) => b.code.includes(q) || b.name.includes(q))
    .slice(0, 12);
});

function pick(b: { code: string; name: string; price: number | null }) {
  emit("update:modelValue", b.code);
  emit("select", b);
  query.value = `${b.name} ${b.code}`;
  show.value = false;
}
function onInput(v: string) {
  query.value = v;   // 必须接收输入值：query 只在 pick() 赋值会导致过滤恒空串、下拉永不出现
  emit("update:modelValue", "");
  show.value = true;
  active.value = 0;
}
</script>

<template>
  <div style="position: relative" @keydown.down.prevent="active = Math.min(active + 1, hits.length - 1)"
       @keydown.up.prevent="active = Math.max(active - 1, 0)"
       @keydown.enter="hits[active] && pick(hits[active])" @blur="show = false" tabindex="0">
    <el-input :model-value="display" :placeholder="label || '输入代码/名称搜索，↑↓选择，回车确认'"
              @update:model-value="onInput" @focus="show = true" />
    <div v-if="show && hits.length" class="bp-dropdown">
      <div v-for="(b, i) in hits" :key="b.code" class="bp-item" :class="{ active: i === active }"
           @mousedown.prevent="pick(b)" @click="pick(b)">
        <b>{{ b.name }}</b> <span class="hint">{{ b.code }}</span>
        <span style="float:right">{{ b.price != null ? b.price.toFixed(3) : "-" }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.bp-dropdown { position: absolute; z-index: 200; width: 100%; max-height: 300px; overflow-y: auto;
  background: var(--el-bg-color-overlay); border: 1px solid var(--el-border-color-light); border-radius: 6px; }
.bp-item { padding: 6px 10px; cursor: pointer; font-size: 13px; }
.bp-item.active, .bp-item:hover { background: var(--el-fill-color-light); }
.hint { color: var(--el-text-color-secondary); font-size: 12px; }
</style>
