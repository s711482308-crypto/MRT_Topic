import type { ApiOptions } from "../types/http";

export class ApiError extends Error {
  constructor(public readonly code: string, public readonly status = 0) {
    super(code);
    this.name = "ApiError";
  }
}

function errorCode(payload: unknown): string {
  if (!payload || typeof payload !== "object") return "request";
  const root = payload as Record<string, unknown>;
  const detail = root.error ?? root.detail ?? root;
  if (detail && typeof detail === "object" && "code" in detail) return String(detail.code);
  if (typeof root.code === "string") return root.code;
  return "request";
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
    const code = errorCode(payload);
    throw new ApiError(response.status === 422 && code === "request" ? "invalid_settings" : code, response.status);
  }
  return payload as T;
}

/** XHR provides upload progress; server validation may continue after bytes finish. */
export function uploadVideo<T>(file: File, progress: (percent: number) => void): Promise<T> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/sources");
    request.timeout = 30 * 60 * 1000;
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) progress(Math.round(event.loaded / event.total * 100));
    };
    request.onerror = () => reject(new ApiError("connection"));
    request.ontimeout = () => reject(new ApiError("upload"));
    request.onload = () => {
      let payload: unknown = null;
      try { payload = JSON.parse(request.responseText); } catch { /* Handled as a request error. */ }
      if (request.status >= 200 && request.status < 300) resolve(payload as T);
      else reject(new ApiError(errorCode(payload), request.status));
    };
    const data = new FormData();
    data.append("file", file);
    request.send(data);
  });
}
