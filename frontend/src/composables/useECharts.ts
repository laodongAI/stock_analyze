/** ECharts 生命周期封装：init/dispose/ResizeObserver 自动 resize（旧版漏 dtChart 的修复）。 */
import { onUnmounted, ref, type Ref } from "vue";
import * as echarts from "echarts";

export function useECharts(el: Ref<HTMLDivElement | undefined>) {
  const chart = ref<echarts.ECharts | null>(null);
  let observer: ResizeObserver | null = null;

  function init() {
    if (!el.value) return;
    if (chart.value) chart.value.dispose();
    chart.value = echarts.init(el.value);
    observer = new ResizeObserver(() => chart.value?.resize());
    observer.observe(el.value);
  }
  function setOption(option: echarts.EChartsOption, merge = true) {
    if (!chart.value) init();          // 惰性初始化：setOption 前无需显式 init
    chart.value?.setOption(option, { notMerge: !merge });
  }
  function resize() {
    chart.value?.resize();
  }
  onUnmounted(() => {
    observer?.disconnect();
    chart.value?.dispose();
    chart.value = null;
  });
  return { chart, init, setOption, resize };
}
