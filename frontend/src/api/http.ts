/** 统一请求层：cookie 鉴权自动携带（同源）、错误形状 {ok:false,error} 判定、401 提示。 */

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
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

export async function apiDelete<T>(path: string): Promise<T> {
  return (await handle(await fetch(path, { method: "DELETE" }))) as T;
}
