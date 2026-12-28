/** 统一请求层：cookie 鉴权自动携带（同源）、错误形状 {ok:false,error} 判定、401 统一提示。 */
import { ElMessage } from "element-plus";
import { recordFrontendTiming } from "@/utils/performance";

export class ApiError extends Error {
  status: number;
  detail: unknown;
  constructor(message: string, status: number, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

// 401 提示在当前页面生命周期内只显示一次。用户刷新页面会重新访问 / 并取得 Cookie；
// 不按固定 5 秒解锁，否则后台轮询持续收到 401 时会不断弹窗。
let auth401Shown = false;
let authBootstrapPromise: Promise<void> | null = null;
let authRefreshPromise: Promise<void> | null = null;

function bootstrapAuthCookie(): Promise<void> {
  return fetch("/api/auth/bootstrap", {
    method: "GET",
    credentials: "same-origin",
    cache: "no-store",
  }).then(async response => {
    if (!response.ok) throw new ApiError("无法初始化登录会话（HTTP " + response.status + "）", response.status);
    const body = await response.json() as Record<string, unknown>;
    if (body.ok !== true) throw new ApiError("登录会话初始化失败", response.status);
  });
}

async function ensureAuthCookie(force = false): Promise<void> {
  if (force) {
    // 多个接口同时收到401时共用一次重签请求，避免并发刷新互相覆盖。
    if (!authRefreshPromise) {
      authBootstrapPromise = null;
      authRefreshPromise = bootstrapAuthCookie()
        .catch(error => {
          authBootstrapPromise = null;
          throw error;
        })
        .finally(() => {
          authRefreshPromise = null;
        });
      authBootstrapPromise = authRefreshPromise;
    }
    return authRefreshPromise;
  }
  if (!authBootstrapPromise) {
    authBootstrapPromise = bootstrapAuthCookie().catch(error => {
      authBootstrapPromise = null;
      throw error;
    });
  }
  return authBootstrapPromise;
}

/** 401 统一处理：鉴权 Cookie 失效时提示刷新入口页重新取得 Cookie。 */
function notifyUnauthorized() {
  if (auth401Shown) return;
  auth401Shown = true;
  ElMessage.error("登录状态已失效：请刷新页面重新进入系统");
}

async function handle(r: Response): Promise<unknown> {
  let body: unknown = null;
  try {
    body = await r.json();
  } catch {
    if (!r.ok) throw new ApiError(`服务异常（HTTP ${r.status}）`, r.status);
    return null;
  }
  const obj = body as Record<string, unknown>;
  if (!r.ok) {
    if (r.status === 401) notifyUnauthorized();   // 鉴权失效：统一提示（去重）
    const detail = obj.detail;
    const detailObject = detail && typeof detail === "object" && !Array.isArray(detail)
      ? detail as Record<string, unknown> : null;
    const msg = typeof obj.error === "string" ? obj.error
      : typeof detail === "string" ? detail
      : typeof detailObject?.message === "string" ? detailObject.message
      : `HTTP ${r.status}`;
    throw new ApiError(msg, r.status, detail);
  }
  if (obj.error && obj.ok === false) throw new ApiError(String(obj.error), r.status);
  return body;
}

function metricName(path: string, method: string): string {
  const pathname = new URL(path, window.location.href).pathname;
  if (pathname.includes("/api/quad_tail")) return "api.quad_tail";
  if (pathname.includes("/api/quad")) return "api.quad";
  if (pathname.includes("/api/sub_chart")) return "api.sub_chart";
  if (pathname.includes("/api/bonds")) return "api.bonds";
  if (pathname.includes("/api/backtest")) return "api.backtest";
  return `api.${method.toLowerCase()}.other`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const started = performance.now();
  let failed = false;
  try {
    await ensureAuthCookie();
    let response = await fetch(path, { ...init, credentials: "same-origin" });
    if (response.status === 401) {
      // 可能是 Cookie 已过期或密钥刚刚变更：重新签发一次并重试，避免后台并发轮询各自弹窗。
      await ensureAuthCookie(true);
      response = await fetch(path, { ...init, credentials: "same-origin" });
    }
    if (response.status === 410 && path.includes("/api/v2/strategy/cb5m/shadow/advance")) {
      throw new ApiError(
        "旧 CB5M observation 接口已停用（HTTP 410）。请改用服务端只读 Shadow scan；禁止自动重试客户端 observation。",
        410,
      );
    }
    return (await handle(response)) as T;
  } catch (error) {
    failed = true;
    throw error;
  } finally {
    recordFrontendTiming(metricName(path, init.method ?? "GET"),
                         performance.now() - started, failed);
  }
}

export async function apiGet<T>(path: string): Promise<T> {
  return request<T>(path);
}

export async function apiPost<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
}

export async function apiPut<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  });
}

export async function apiDelete<T>(path: string): Promise<T> {
  return request<T>(path, { method: "DELETE" });
}
