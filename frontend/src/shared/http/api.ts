interface ApiOptions extends RequestInit {
  timeoutMs?: number;
}

export class ApiError extends Error {
  constructor(public readonly code: string, public readonly status = 0, public readonly detail?: string) {
    super(code);
    this.name = "ApiError";
  }
}

function responseError(payload: unknown, status: number): ApiError {
  const root = payload && typeof payload === "object" ? payload as Record<string, unknown> : {};
  const value = root.error ?? root.detail ?? root;
  const error = value && typeof value === "object" ? value as Record<string, unknown> : {};
  const code = "code" in error ? String(error.code) : typeof root.code === "string" ? root.code : "request";
  const detail = typeof error.detail === "string" ? error.detail : typeof value === "string" ? value : undefined;
  if (status === 422 && code === "request") {
    return new ApiError("validation", status, detail ?? validationDetail(value));
  }
  return new ApiError(code, status, detail);
}

function validationDetail(value: unknown): string | undefined {
  if (!Array.isArray(value)) return undefined;
  const messages = value.flatMap((entry: unknown) => {
    if (!entry || typeof entry !== "object" || !("msg" in entry) || typeof entry.msg !== "string") return [];
    const path = "loc" in entry && Array.isArray(entry.loc)
      ? entry.loc.filter((part) => typeof part === "string" || typeof part === "number").join(".") : "";
    return [path ? `${path}: ${entry.msg}` : entry.msg];
  });
  return messages.join(" · ") || undefined;
}

export async function api<T>(url: string, options: ApiOptions = {}): Promise<T> {
  const { timeoutMs = 15_000, ...request } = options;
  const timeout = AbortSignal.timeout(timeoutMs);
  const signal = request.signal ? AbortSignal.any([request.signal, timeout]) : timeout;
  let response: Response;
  try {
    response = await fetch(url, { ...request, signal });
  } catch (error) {
    if (options?.signal?.aborted) throw error;
    throw new ApiError("connection");
  }
  let payload: unknown = null;
  if (response.status !== 204) {
    try { payload = await response.json(); }
    catch (error) {
      if (options?.signal?.aborted) throw error;
      throw new ApiError(signal.aborted ? "connection" : "request", response.status);
    }
  }
  if (!response.ok) {
    throw responseError(payload, response.status);
  }
  return payload as T;
}

/** Shared multipart transport; features own endpoints and response contracts. */
export function uploadMultipart<T>(url: string, file: File, progress: (percent: number) => void, signal?: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(new DOMException("Aborted", "AbortError")); return; }
    const request = new XMLHttpRequest();
    let settled = false;
    const finish = (error?: unknown, payload?: T): void => {
      if (settled) return;
      settled = true; signal?.removeEventListener("abort", abort);
      if (error) reject(error); else resolve(payload!);
    };
    const abort = (): void => { request.abort(); finish(new DOMException("Aborted", "AbortError")); };
    request.open("POST", url);
    request.timeout = 30 * 60 * 1000;
    request.upload.onprogress = (event) => {
      if (!settled && !signal?.aborted && event.lengthComputable) progress(Math.round(event.loaded / Math.max(1, event.total) * 100));
    };
    request.onerror = () => finish(new ApiError("connection"));
    request.ontimeout = () => finish(new ApiError("upload"));
    request.onabort = () => finish(new DOMException("Aborted", "AbortError"));
    request.onload = () => {
      if (signal?.aborted) { finish(new DOMException("Aborted", "AbortError")); return; }
      let payload: unknown;
      try { payload = JSON.parse(request.responseText); } catch { finish(new ApiError("request", request.status)); return; }
      if (request.status >= 200 && request.status < 300) finish(undefined, payload as T);
      else finish(responseError(payload, request.status));
    };
    signal?.addEventListener("abort", abort, { once: true });
    const data = new FormData();
    data.append("file", file);
    try { request.send(data); } catch { finish(new ApiError("upload")); }
  });
}
