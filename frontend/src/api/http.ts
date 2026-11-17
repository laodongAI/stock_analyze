/** 统一请求层：cookie 鉴权自动携带（同源）、错误形状 {ok:false,error} 判定、401 统一提示。 */
import { ElMessage } from "element-plus";

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

// 401 提示去重标志：多个并发轮询同时失效时只弹一次，避免消息轰炸（UX 清单第 6 项）。
let auth401Shown = false;

/** 401 统一处理：鉴权 cookie 失效（如 7 天过期/换浏览器）→ 提示刷新页面重新进入。 */
function notifyUnauthorized() {
  if (auth401Shown) return;
  auth401Shown = true;
  ElMessage.error("登录状态已失效：请刷新页面重新进入系统");
  // 5 秒后允许再次提示（用户可能已刷新但仍有个别请求竞态失败）
  window.setTimeout(() => { auth401Shown = false; }, 5000);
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
    const msg = typeof obj.error === "string" ? obj.error : `HTTP ${r.status}`;
    throw new ApiError(msg, r.status);
  }
  if (obj.error && obj.ok === false) throw new ApiError(String(obj.error), r.status);
  return body;
}

export async function apiGet<T>(path: string): Promise<T> {
  return (await handle(await fetch(path))) as T;
}

export async function apiPost<T>(path: string, body?: unknown): Promise<T> {
  return (await handle(await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  }))) as T;
}

export async function apiPut<T>(path: string, body?: unknown): Promise<T> {
  return (await handle(await fetch(path, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}),
  }))) as T;
}

export async function apiDelete<T>(path: string): Promise<T> {
  return (await handle(await fetch(path, { method: "DELETE" }))) as T;
}
