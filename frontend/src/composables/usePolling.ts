/** 统一轮询调度：页面不可见自动暂停，切回立即刷新一次（省 80% 后台请求）。
 *  intervalMs 支持固定值或动态 getter（如跟随用户选定的扫描周期），
 *  周期变化后调用 reschedule() 立即按新周期重排定时器。 */
import { onUnmounted, ref } from "vue";

export function usePolling(fn: () => void | Promise<void>,
                            intervalMs: number | (() => number),
                            active: () => boolean = () => true) {
  let timer: number | null = null;
  let inFlight = false;
  const paused = ref(false);

  /** 读取当前轮询间隔：getter 形态下每次重排时取最新值，下限 1 秒防抖死。 */
  function currentMs(): number {
    return Math.max(1000, typeof intervalMs === "function" ? intervalMs() : intervalMs);
  }

  async function tick() {
    if (document.hidden || !active() || inFlight) return;
    inFlight = true;
    try {
      await fn();
    } finally {
      inFlight = false;
    }
  }
  /** 按当前间隔重排定时器（先清旧句柄，避免双链并行）。 */
  function schedule() {
    if (timer !== null) window.clearInterval(timer);
    timer = window.setInterval(tick, currentMs());
  }
  function start() {
    stop();
    document.addEventListener("visibilitychange", tick);
    schedule();
  }
  function stop() {
    if (timer !== null) window.clearInterval(timer);
    timer = null;
    document.removeEventListener("visibilitychange", tick);
  }
  onUnmounted(stop);
  return { start, stop, reschedule: schedule, paused };
}
