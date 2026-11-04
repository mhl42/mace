let csrf = "";
export function setCsrf(value: string) {
  csrf = value;
}
export class ApiError extends Error {
  constructor(
    message: string,
    public code: string,
    public details: Record<string, unknown>,
  ) {
    super(message);
  }
}
export async function api<T = any>(
  path: string,
  method = "GET",
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const form = body instanceof FormData;
  const res = await fetch("/api" + path, {
    method,
    credentials: "same-origin",
    signal,
    keepalive: path === "/vault/lock",
    headers: {
      ...(body && !form ? { "Content-Type": "application/json" } : {}),
      ...(method !== "GET" ? { "X-Mace-CSRF": csrf } : {}),
    },
    body: body === undefined ? undefined : form ? body : JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok)
    throw new ApiError(
      data.error?.message || "Request failed.",
      data.error?.code || "REQUEST_FAILED",
      data.error || {},
    );
  return data;
}
export async function allItems(path: string): Promise<any[]> {
  const items: any[] = [];
  let cursor: string | null = null;
  do {
    const data: { items: any[]; next_cursor: string | null } = await api(
      path +
        (path.includes("?") ? "&" : "?") +
        "limit=200" +
        (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
    );
    items.push(...data.items);
    cursor = data.next_cursor;
  } while (cursor);
  return items;
}
