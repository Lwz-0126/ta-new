import { apiBaseUrl } from "@/config.ts";
import { ApiError, type FieldError } from "@/types/errors.ts";

const REQUEST_TIMEOUT_MS = 15_000;

let authToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;

export function setAuthToken(token: string | null): void {
  authToken = token;
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export interface RequestOptions {
  method?: HttpMethod;
  body?: unknown;
  signal?: AbortSignal;
  timeoutMs?: number;
}

interface RawOptions {
  method?: HttpMethod;
  body?: BodyInit;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  timeoutMs?: number;
}

interface ValidationDetail {
  loc?: (string | number)[];
  msg?: string;
}

interface ErrorBody {
  code?: string;
  detail?: string | ValidationDetail[];
}

function authHeaders(): Record<string, string> {
  return authToken !== null && authToken.length > 0 ? { Authorization: `Bearer ${authToken}` } : {};
}

function createCombinedSignal(
  external: AbortSignal | undefined,
  timeoutMs: number,
): { signal: AbortSignal; cleanup: () => void } {
  const timeoutSignal = AbortSignal.timeout(timeoutMs);
  if (!external) {
    return { signal: timeoutSignal, cleanup: () => {} };
  }

  if (typeof AbortSignal.any === "function") {
    return { signal: AbortSignal.any([external, timeoutSignal]), cleanup: () => {} };
  }

  const controller = new AbortController();
  const abortFromExternal = () => controller.abort(external.reason);
  const abortFromTimeout = () => controller.abort(timeoutSignal.reason);

  if (external.aborted) {
    controller.abort(external.reason);
  } else if (timeoutSignal.aborted) {
    controller.abort(timeoutSignal.reason);
  } else {
    external.addEventListener("abort", abortFromExternal, { once: true });
    timeoutSignal.addEventListener("abort", abortFromTimeout, { once: true });
  }

  return {
    signal: controller.signal,
    cleanup: () => {
      external.removeEventListener("abort", abortFromExternal);
      timeoutSignal.removeEventListener("abort", abortFromTimeout);
    },
  };
}

async function fetchResponse(path: string, options: RawOptions): Promise<Response> {
  const hadAuth = authToken !== null && authToken.length > 0;
  const { signal, cleanup } = createCombinedSignal(
    options.signal,
    options.timeoutMs ?? REQUEST_TIMEOUT_MS,
  );

  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl}${path}`, {
      method: options.method ?? "GET",
      headers: {
        Accept: "application/json",
        ...authHeaders(),
        ...options.headers,
      },
      body: options.body,
      signal,
    });
  } catch (error) {
    if (options.signal?.aborted) {
      throw new ApiError(0, "请求已取消");
    }
    const timedOut = error instanceof DOMException && error.name === "TimeoutError";
    throw new ApiError(0, timedOut ? "请求超时，请稍后重试" : "无法连接到 API，确认后端服务已启动");
  } finally {
    cleanup();
  }

  if (!response.ok) {
    const body: unknown = await response.json().catch(() => undefined);
    const { message, fields, code } = readError(body, response.status);
    if (response.status === 401 && hadAuth) {
      unauthorizedHandler?.();
    }
    throw new ApiError(response.status, message, fields, code);
  }

  return response;
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await fetchResponse(path, {
    method: options.method ?? "GET",
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
    headers: options.body === undefined ? {} : { "Content-Type": "application/json" },
    signal: options.signal,
    timeoutMs: options.timeoutMs,
  });

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export async function requestForm<T>(
  path: string,
  form: FormData,
  options: Pick<RequestOptions, "signal" | "timeoutMs"> & { method?: HttpMethod } = {},
): Promise<T> {
  const response = await fetchResponse(path, {
    method: options.method ?? "POST",
    body: form,
    signal: options.signal,
    timeoutMs: options.timeoutMs,
  });

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export async function requestBlob(path: string, options: RequestOptions = {}): Promise<Blob> {
  const response = await fetchResponse(path, {
    method: options.method ?? "GET",
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
    headers: options.body === undefined ? {} : { "Content-Type": "application/json" },
    signal: options.signal,
    timeoutMs: options.timeoutMs,
  });

  return response.blob();
}

/**
 * 发起流式请求并返回原始 Response（不解析成 JSON / blob），由调用方逐块读 body。
 * 与 streamSse 一样用 fetch + ReadableStream，既能带 Bearer Token，也走统一错误解析；
 * 流没有固定总超时，生命周期由调用方的 AbortSignal 控制。
 */
export async function requestStream(path: string, options: RequestOptions = {}): Promise<Response> {
  const hadAuth = authToken !== null && authToken.length > 0;

  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl}${path}`, {
      method: options.method ?? "POST",
      headers: {
        Accept: "audio/wav, application/json",
        ...authHeaders(),
        ...(options.body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options.signal,
    });
  } catch {
    if (options.signal?.aborted) {
      throw new ApiError(0, "请求已取消");
    }
    throw new ApiError(0, "无法连接到 API，确认后端服务已启动");
  }

  if (!response.ok) {
    const body: unknown = await response.json().catch(() => undefined);
    const { message, fields, code } = readError(body, response.status);
    if (response.status === 401 && hadAuth) {
      unauthorizedHandler?.();
    }
    throw new ApiError(response.status, message, fields, code);
  }

  if (response.body === null) {
    throw new ApiError(0, "无法读取流式响应");
  }

  return response;
}

export interface SseEvent {
  event: string;
  data: string;
}
export interface StreamOptions {
  body?: unknown;
  signal?: AbortSignal;
}

function parseSseFrame(raw: string): SseEvent | null {
  let event = "message";
  const dataLines: string[] = [];

  for (const line of raw.split("\n")) {
    if (line.startsWith("event:")) {
      event = line.slice("event:".length).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice("data:".length).trimStart());
    }
  }

  if (dataLines.length === 0) {
    return null;
  }
  return { event, data: dataLines.join("\n") };
}

/**
 * 以 POST 发起 SSE 流式请求，逐帧返回 {event, data}。
 *
 * 原生 EventSource 只支持 GET 且不能带 Authorization 头，这里改用 fetch +
 * ReadableStream 手动解析 SSE 帧，既能走 POST 又能带 Bearer Token，不引入额外依赖。
 */
export async function* streamSse(
  path: string,
  options: StreamOptions = {},
): AsyncGenerator<SseEvent> {
  const hadAuth = authToken !== null && authToken.length > 0;

  let response: Response;
  try {
    response = await fetch(`${apiBaseUrl}${path}`, {
      method: "POST",
      headers: {
        Accept: "text/event-stream",
        ...authHeaders(),
        ...(options.body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options.signal,
    });
  } catch {
    if (options.signal?.aborted) {
      throw new ApiError(0, "请求已取消");
    }
    throw new ApiError(0, "无法连接到 API，确认后端服务已启动");
  }

  if (!response.ok) {
    const body: unknown = await response.json().catch(() => undefined);
    const { message, fields, code } = readError(body, response.status);
    if (response.status === 401 && hadAuth) {
      unauthorizedHandler?.();
    }
    throw new ApiError(response.status, message, fields, code);
  }

  if (response.body === null) {
    throw new ApiError(0, "无法读取流式响应");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  for (;;) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });

    let separator = buffer.indexOf("\n\n");
    while (separator !== -1) {
      const frame = buffer.slice(0, separator);
      buffer = buffer.slice(separator + 2);
      const parsed = parseSseFrame(frame);
      if (parsed !== null) {
        yield parsed;
      }
      separator = buffer.indexOf("\n\n");
    }
  }

  const trailing = parseSseFrame(buffer);
  if (trailing !== null) {
    yield trailing;
  }
}

function readError(
  body: unknown,
  status: number,
): { message: string; fields: FieldError[]; code?: string } {
  const errorBody = body as ErrorBody | undefined;
  const detail = errorBody?.detail;
  const code = typeof errorBody?.code === "string" ? errorBody.code : undefined;

  if (typeof detail === "string" && detail.length > 0) {
    return { message: detail, fields: [], code };
  }

  if (Array.isArray(detail)) {
    const fields = detail.map((item) => ({
      path:
        (item.loc ?? [])
          .filter((part) => part !== "body")
          .map(String)
          .join(".") || "(root)",
      message: item.msg ?? "输入不合法",
    }));

    return { message: "请检查表单填写", fields, code };
  }

  return { message: `请求失败（HTTP ${status}）`, fields: [], code };
}
