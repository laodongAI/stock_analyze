/** 前端性能采样：API 请求、ECharts 更新/缩放；有界队列批量上报。 */
type FrontendSample =
  | { name: string; duration_ms: number; error?: boolean; kind?: "timing" }
  | { name: string; value: number; kind: "gauge" };

const pending: FrontendSample[] = [];
let flushTimer: number | undefined;
let flushing = false;

function scheduleFlush() {
  if (flushTimer !== undefined || typeof window === "undefined") return;
  flushTimer = window.setTimeout(() => {
    flushTimer = undefined;
    void flushFrontendMetrics();
  }, 15000);
}

export function recordFrontendTiming(name: string, durationMs: number, error = false) {
  if (!Number.isFinite(durationMs) || durationMs < 0) return;
  pending.push({
    name: name.slice(0, 64),
    duration_ms: Math.min(durationMs, 120000),
    ...(error ? { error: true } : {}),
  });
  if (pending.length >= 80) void flushFrontendMetrics();
  else scheduleFlush();
}

export function recordFrontendGauge(name: string, value: number) {
  if (!Number.isFinite(value) || value < 0) return;
  pending.push({ name: name.slice(0, 64), value, kind: "gauge" });
  if (pending.length >= 80) void flushFrontendMetrics();
  else scheduleFlush();
}

export async function flushFrontendMetrics() {
  if (flushing || pending.length === 0 || typeof fetch === "undefined") return;
  flushing = true;
  const batch = pending.splice(0, 80);
  try {
    const response = await fetch("/api/ops/performance/frontend", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ metrics: batch }),
      keepalive: true,
    });
    if (!response.ok && response.status !== 401) {
      // 服务暂时不可用时放回队列，避免监控失败影响业务请求。
      pending.unshift(...batch.slice(-40));
    }
  } catch {
    pending.unshift(...batch.slice(-40));
  } finally {
    flushing = false;
    if (pending.length) scheduleFlush();
  }
}

if (typeof window !== "undefined") {
  window.addEventListener("pagehide", () => { void flushFrontendMetrics(); });
  window.setInterval(() => {
    const memory = (performance as Performance & {
      memory?: { usedJSHeapSize: number; totalJSHeapSize: number; jsHeapSizeLimit: number };
    }).memory;
    if (memory) {
      recordFrontendGauge("browser.heap_used_mb", memory.usedJSHeapSize / 1024 / 1024);
      recordFrontendGauge("browser.heap_total_mb", memory.totalJSHeapSize / 1024 / 1024);
    }
  }, 30000);
  if ("PerformanceObserver" in window) {
    try {
      const observer = new PerformanceObserver((list) => {
        list.getEntries().forEach((entry) => recordFrontendTiming("browser.long_task", entry.duration));
      });
      observer.observe({ entryTypes: ["longtask"] });
    } catch { /* 当前浏览器不支持 longtask 时静默降级 */ }
  }
}
