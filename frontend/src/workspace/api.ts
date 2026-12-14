import type { Item, Output } from "./types";

export * from "./types";

export const kinds: Record<Output["kind"], string> = {
  creation_studio: "创作台",
  research_memo: "调研备忘",
  comparison: "方案对比",
  decision_record: "决策记录",
  briefing: "专题讲义",
};

export const itemStatusLabels: Record<Item["status"], string> = {
  pending_review: "待核对摘录",
  excerpt_reviewed: "摘录已核对",
  ai_anchored: "AI 已锚定依据",
  text_unavailable: "暂无可核对文本",
  metadata_only: "来源线索（未取全文）",
  withdrawn: "已撤回授权",
  archived: "旧版归档",
};

export function parseApiKey(input: string) {
  const raw = input.trim();
  if (!raw.startsWith("$")) return { api_key_env: "", api_key: raw };
  const env = /^\$\{([^}]*)\}$/.exec(raw)?.[1] ?? raw.slice(1);
  return { api_key_env: env.trim(), api_key: "" };
}

/** X-Mica-Operation 请求头：后端据此找到这次调用的取消令牌；没有操作 id 时不带。 */
function operationHeader(operation?: string): Record<string, string> {
  return operation ? { "X-Mica-Operation": operation } : {};
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly code?: string,
    readonly details?: Record<string, unknown>,
  ) {
    super(message);
  }
}

export async function api<T>(
  path: string,
  // operation：可停止的 AI 调用传操作 id（随 X-Mica-Operation 请求头发给后端），见 aiOperation.ts。
  init?: RequestInit & { timeoutMs?: number; operation?: string },
): Promise<T> {
  const { timeoutMs = 30000, operation, ...request } = init || {};
  const controller = new AbortController();
  const cancel = () => controller.abort();
  init?.signal?.addEventListener("abort", cancel, { once: true });
  if (init?.signal?.aborted) controller.abort();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch("/api/v1" + path, {
      ...request,
      credentials: "same-origin",
      signal: controller.signal,
      headers:
        init?.body instanceof FormData
          ? (operation ? operationHeader(operation) : undefined)
          : { "Content-Type": "application/json", ...init?.headers, ...operationHeader(operation) },
    });
    const data = await res.json().catch(() => null);
    if (!res.ok || data?.ok === false) {
      throw new ApiError(data?.error || `请求失败 (${res.status})`, data?.code, data?.details);
    }
    if (!data || typeof data !== "object" || Array.isArray(data)) {
      throw new Error("服务未返回有效数据");
    }
    return data as T;
  } catch (e) {
    if (
      e instanceof DOMException &&
      e.name === "AbortError" &&
      !init?.signal?.aborted
    )
      throw new Error("请求超时，请重试");
    throw unreachableError(e);
  } finally {
    window.clearTimeout(timer);
    init?.signal?.removeEventListener("abort", cancel);
  }
}

/** 网络层被拒（服务未启动/连接中断）时 fetch 抛的是 TypeError，浏览器原文是英文，统一转成可读提示。 */
const unreachableError = (e: unknown): unknown =>
  e instanceof TypeError ? new Error("无法连接本地服务，请确认 Mica 正在运行后重试") : e;

export async function streamSse(
  path: string,
  body: Record<string, unknown>,
  opts: {
    signal?: AbortSignal;
    /** 可停止的流式调用传操作 id，点「停止」时后端会立刻关掉上游连接。 */
    operation?: string;
    onEvent: (event: string, data: Record<string, unknown>) => void;
  },
): Promise<void> {
  const res = await fetch("/api/v1" + path, {
    method: "POST",
    credentials: "same-origin",
    signal: opts.signal,
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      ...operationHeader(opts.operation),
    },
    body: JSON.stringify(body),
  }).catch((e: unknown) => Promise.reject(unreachableError(e)));
  if (!res.ok) {
    const err = await res.json().catch(() => null);
    throw new Error(err?.error || `请求失败 (${res.status})`);
  }
  if (!res.body) {
    throw new Error("浏览器不支持流式响应");
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const dispatchFrame = (raw: string) => {
    const lines = raw.split(/\r?\n/);
    let eventName = "message";
    const dataLines: string[] = [];
    for (const line of lines) {
      if (!line || line.startsWith(":")) continue;
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (!dataLines.length) return;
    let parsed: Record<string, unknown> = {};
    try {
      const obj = JSON.parse(dataLines.join("\n"));
      if (obj && typeof obj === "object" && !Array.isArray(obj)) {
        parsed = obj as Record<string, unknown>;
      }
    } catch {
      parsed = { text: dataLines.join("\n") };
    }
    if (eventName === "error") {
      throw new Error(String(parsed.error || "流式伴读失败"));
    }
    opts.onEvent(eventName, parsed);
  };
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.search(/\r?\n\r?\n/);
    while (boundary !== -1) {
      const sepMatch = buffer.slice(boundary).match(/^\r?\n\r?\n/);
      const sepLen = sepMatch ? sepMatch[0].length : 2;
      const frame = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + sepLen);
      if (frame.trim()) dispatchFrame(frame);
      boundary = buffer.search(/\r?\n\r?\n/);
    }
  }
  if (buffer.trim()) {
    dispatchFrame(buffer);
  }
}

export const message = (e: unknown) =>
  e instanceof Error ? e.message : "操作失败，请重试";

export const date = (value: string) =>
  new Date(value).toLocaleString("zh-CN", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
