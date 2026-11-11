<script setup lang="ts">
/** 行情百分比（红涨绿跌全站唯一出口，替代 fmtPct/cls 全局函数）。 */
import { computed } from "vue";
const props = defineProps<{ value: number | null | undefined; digits?: number }>();
const text = computed(() =>
  props.value == null ? "-" : (props.value > 0 ? "+" : "") + Number(props.value).toFixed(props.digits ?? 2) + "%");
const cls = computed(() => (props.value == null ? "" : props.value > 0 ? "pct-up" : props.value < 0 ? "pct-down" : ""));
</script>
<template><span :class="cls">{{ text }}</span></template>
