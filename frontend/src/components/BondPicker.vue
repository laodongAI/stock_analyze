<script setup lang="ts">
/** 转债搜索选择器（旧 picker.js 的组件化）：输入过滤本地 universe + 回显现价。 */
import { computed, ref } from "vue";
import { useMarketStore } from "@/stores/market";

defineProps<{ modelValue: string; label?: string }>();
const emit = defineEmits<{ (e: "update:modelValue", v: string): void;
                            (e: "select", row: { code: string; name: string; price: number | null }): void }>();
const market = useMarketStore();
const query = ref("");
const show = ref(false);
const active = ref(0);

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
function onInput() {
  emit("update:modelValue", "");
  show.value = true;
  active.value = 0;
}
</script>

<template>
  <div style="position: relative" @keydown.down.prevent="active = Math.min(active + 1, hits.length - 1)"
       @keydown.up.prevent="active = Math.max(active - 1, 0)"
       @keydown.enter="hits[active] && pick(hits[active])" @blur="show = false" tabindex="0">
    <el-input :model-value="query" :placeholder="label || '输入代码/名称搜索，↑↓选择，回车确认'"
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
