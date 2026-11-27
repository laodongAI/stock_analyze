/** ECharts 生命周期封装：init/dispose/ResizeObserver 自动 resize。
 *  关键防护：容器在 flex/grid 布局过程中会出现瞬时 0 尺寸，此时 echarts 重建坐标系
 *  会留下 coordinateSystem 未就绪，异步 flush 里 dataSample 采样处理器读到 undefined
 *  抛 "Cannot read properties of undefined (reading 'type')"。故 init 与 resize 均跳过
 *  0 尺寸容器，待尺寸就绪后再真正渲染（旧版漏此防护）。 */
import { onMounted, onUnmounted, shallowRef, type Ref } from "vue";
import echarts from "@/lib/echarts";
import { recordFrontendTiming } from "@/utils/performance";

export function useECharts(el: Ref<HTMLDivElement | undefined>, metricName = "chart") {
  // ECharts 是大型第三方类实例，不需要 Vue 深层代理。
  const chart = shallowRef<echarts.ECharts | null>(null);
  let observer: ResizeObserver | null = null;
  let resizeFrame = 0;
  let lastWidth = 0;
  let lastHeight = 0;
  // 暂存最后一次 option：容器初次 0 尺寸导致 init 被跳过时，尺寸就绪后重放渲染
  let pending: { option: echarts.EChartsCoreOption; merge: boolean } | null = null;
  let interactionStartedAt: number | null = null;
  let interactionResetTimer = 0;
  let crosshairPointerAt: number | null = null;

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
    c.on("datazoom", () => {
      if (interactionStartedAt == null) return;
      const started = interactionStartedAt;
      interactionStartedAt = null;
      requestAnimationFrame(() => recordFrontendTiming(metricName + ".zoom_settle", performance.now() - started));
    });
    c.on("updateAxisPointer", () => {
      if (crosshairPointerAt == null) return;
      const started = crosshairPointerAt;
      crosshairPointerAt = null;
      requestAnimationFrame(() =>
        recordFrontendTiming(metricName + ".crosshair_frame", performance.now() - started));
    });
    lastWidth = el.value!.clientWidth;
    lastHeight = el.value!.clientHeight;
    // 调试钩子：供浏览器控制台定位 ECharts 内部状态（体积为零）
    (el.value! as HTMLDivElement & { __chart?: echarts.ECharts }).__chart = c;
    return c;
  }
  function setOption(option: echarts.EChartsCoreOption, merge = true) {
    pending = { option, merge };       // 记录以便延迟重放
    // 惰性初始化：容器无尺寸时 init 返回 null，稍后由 ResizeObserver 回调补渲染
    const c = chart.value ?? init();
    if (!c) return;
    const started = performance.now();
    c.setOption(option, { notMerge: !merge });
    recordFrontendTiming(metricName + ".set_option", performance.now() - started);
    requestAnimationFrame(() => requestAnimationFrame(() => {
      recordFrontendTiming(metricName + ".render_settle", performance.now() - started);
    }));
  }
  function resize() {
    // ResizeObserver/窗口事件可能在同一帧触发多次，合并为一次布局更新。
    if (resizeFrame) cancelAnimationFrame(resizeFrame);
    resizeFrame = requestAnimationFrame(() => {
      resizeFrame = 0;
      const e = el.value;
      if (!chart.value || !hasSize() || !e) return;
      const width = e.clientWidth;
      const height = e.clientHeight;
      if (width === lastWidth && height === lastHeight) return;
      lastWidth = width;
      lastHeight = height;
      const started = performance.now();
      chart.value.resize({ width, height });
      recordFrontendTiming(metricName + ".resize", performance.now() - started);
    });
  }

  const markInteraction = () => {
    interactionStartedAt = performance.now();
    if (interactionResetTimer) window.clearTimeout(interactionResetTimer);
    interactionResetTimer = window.setTimeout(() => { interactionStartedAt = null; }, 1500);
  };
  const markCrosshairPointer = () => { crosshairPointerAt = performance.now(); };

  onMounted(() => {
    el.value?.addEventListener("wheel", markInteraction, { passive: true });
    el.value?.addEventListener("pointerdown", markInteraction, { passive: true });
    el.value?.addEventListener("touchstart", markInteraction, { passive: true });
    el.value?.addEventListener("pointermove", markCrosshairPointer, { passive: true });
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
    if (interactionResetTimer) window.clearTimeout(interactionResetTimer);
    el.value?.removeEventListener("wheel", markInteraction);
    el.value?.removeEventListener("pointerdown", markInteraction);
    el.value?.removeEventListener("touchstart", markInteraction);
    el.value?.removeEventListener("pointermove", markCrosshairPointer);
    observer?.disconnect();
    if (resizeFrame) cancelAnimationFrame(resizeFrame);
    chart.value?.dispose();
    chart.value = null;
  });
  return { chart, init, setOption, resize };
}
