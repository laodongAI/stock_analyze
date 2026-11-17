/** ECharts 生命周期封装：init/dispose/ResizeObserver 自动 resize。
 *  关键防护：容器在 flex/grid 布局过程中会出现瞬时 0 尺寸，此时 echarts 重建坐标系
 *  会留下 coordinateSystem 未就绪，异步 flush 里 dataSample 采样处理器读到 undefined
 *  抛 "Cannot read properties of undefined (reading 'type')"。故 init 与 resize 均跳过
 *  0 尺寸容器，待尺寸就绪后再真正渲染（旧版漏此防护）。 */
import { onMounted, onUnmounted, ref, type Ref } from "vue";
import echarts from "@/lib/echarts";

export function useECharts(el: Ref<HTMLDivElement | undefined>) {
  const chart = ref<echarts.ECharts | null>(null);
  let observer: ResizeObserver | null = null;
  // 暂存最后一次 option：容器初次 0 尺寸导致 init 被跳过时，尺寸就绪后重放渲染
  let pending: { option: echarts.EChartsCoreOption; merge: boolean } | null = null;

  /** 容器是否已有有效尺寸（宽高均 > 0）。 */
  function hasSize(): boolean {
    const e = el.value;
    return !!e && e.clientWidth > 0 && e.clientHeight > 0;
  }

  /** 初始化图表并返回实例（容器 0 尺寸时返回 null，避免建立无效坐标系）。 */
  function init(): echarts.ECharts | null {
    if (!hasSize()) return null;
    if (chart.value) chart.value.dispose();
    const c = echarts.init(el.value!, { useDirtyRect: true });
    chart.value = c;
    // 调试钩子：供浏览器控制台定位 ECharts 内部状态（体积为零）
    (el.value! as HTMLDivElement & { __chart?: echarts.ECharts }).__chart = c;
    return c;
  }
  function setOption(option: echarts.EChartsCoreOption, merge = true) {
    pending = { option, merge };       // 记录以便延迟重放
    // 惰性初始化：容器无尺寸时 init 返回 null，稍后由 ResizeObserver 回调补渲染
    const c = chart.value ?? init();
    c?.setOption(option, { notMerge: !merge });
  }
  function resize() {
    // 仅在容器有有效尺寸时 resize：0 尺寸 resize 会触发上述 coordinateSystem 崩溃
    if (chart.value && hasSize()) chart.value.resize();
  }

  onMounted(() => {
    // 观察容器尺寸：首次获得尺寸时若尚未 init（因初次 0 尺寸被跳过），补 init 并重放 option
    observer = new ResizeObserver(() => {
      if (!chart.value && hasSize()) {
        const c = init();              // 用返回值，规避 chart.value 的类型收窄
        if (c && pending) c.setOption(pending.option, { notMerge: !pending.merge });
      } else {
        resize();
      }
    });
    if (el.value) observer.observe(el.value);
  });
  onUnmounted(() => {
    observer?.disconnect();
    chart.value?.dispose();
    chart.value = null;
  });
  return { chart, init, setOption, resize };
}
