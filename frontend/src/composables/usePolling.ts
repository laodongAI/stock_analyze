/** 统一轮询调度：页面不可见自动暂停，切回立即刷新一次（省 80% 后台请求）。 */
import { onUnmounted, ref } from "vue";

export function usePolling(fn: () => void | Promise<void>, intervalMs: number,
                            active: () => boolean = () => true) {
  let timer: number | null = null;
  const paused = ref(false);

  async function tick() {
    if (document.hidden || !active()) return;
    await fn();
  }

  function start() {
    stop();
    timer = window.setInterval(tick, intervalMs);
    document.addEventListener("visibilitychange", tick);
  }
  function stop() {
    if (timer !== null) window.clearInterval(timer);
    timer = null;
    document.removeEventListener("visibilitychange", tick);
  }
  onUnmounted(stop);
  return { start, stop, paused };
}
