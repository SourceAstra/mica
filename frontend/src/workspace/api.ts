import type { Item, Output } from "./types";

export * from "./types";

type LibraryPage = {
  items: Item[];
  total: number;
  next_offset: number | null;
};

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

export async function api<T>(
  path: string,
  init?: RequestInit & { timeoutMs?: number },
): Promise<T> {
  const { timeoutMs = 30000, ...request } = init || {};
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
          ? undefined
          : { "Content-Type": "application/json", ...init?.headers },
    });
    const data = await res.json().catch(() => null);
    if (!res.ok || data?.ok === false) {
      throw new Error(data?.error || `请求失败 (${res.status})`);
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
    throw e;
  } finally {
    window.clearTimeout(timer);
    init?.signal?.removeEventListener("abort", cancel);
  }
}

export function searchLibrary({
  query = "",
  domain = "",
  offset = 0,
  signal,
}: {
  query?: string;
  domain?: string;
  offset?: number;
  signal?: AbortSignal;
}) {
  return api<LibraryPage>("/library/search", {
    method: "POST",
    body: JSON.stringify({ query, domain, offset }),
    signal,
  });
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
