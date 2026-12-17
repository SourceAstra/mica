import { api, parseApiKey } from "./api";
import type { ModelPoolEntry, ModelPoolResponse, ProviderPreset } from "./types";

export type ModelNumberKey = "max_output_tokens" | "timeout_seconds" | "context_window";
export type AppNumberKey = ModelNumberKey | "max_input_tokens" | "workers" | "max_item_chars" | "retries";
export type NumberDraft<K extends string> = Partial<Record<K, string>>;
export type NumberField<K extends string> = { key: K; label: string; min: number; max: number; inherit?: boolean; hint?: string };

export const SLEEP_NUMBER_KEYS = new Set<AppNumberKey>(["max_input_tokens", "max_output_tokens", "timeout_seconds"]);

const APP_NUMBERS: NumberField<AppNumberKey>[] = [
  { key: "max_output_tokens", label: "单次输出上限（Token）", min: 256, max: 65536, inherit: true, hint: "留空使用模型的默认上限。部分模型的思考与正文共用此上限。" },
  { key: "timeout_seconds", label: "单次请求超时（秒）", min: 10, max: 1800, inherit: true, hint: "留空使用模型的默认超时。" },
  { key: "workers", label: "同时处理批次数", min: 1, max: 8, hint: "2 批及以上自动使用模型池。" },
  { key: "max_input_tokens", label: "每批输入预算（Token）", min: 4000, max: 256000 },
  { key: "max_item_chars", label: "单条正文上限（字符）", min: 500, max: 120000 },
  { key: "retries", label: "失败重试次数", min: 0, max: 3 },
];

export function appNumberFields(appKey: string): NumberField<AppNumberKey>[] {
  if (appKey !== "sleep") return APP_NUMBERS;
  return APP_NUMBERS.map((field) => (
    field.key === "max_input_tokens"
      ? { ...field, label: "单次最高输入（Token）", min: 2000, hint: "16000 为推荐试配值（非固定默认或上限）；切换备模时按实际容量重装批。" }
      : field.key === "timeout_seconds"
        ? { ...field, label: "整次请求截止（秒）" }
        : field
  ));
}

export function parseNumbers<K extends string>(fields: NumberField<K>[], drafts: NumberDraft<K> | undefined, scope: string) {
  const overrides: Partial<Record<K, number>> = {};
  for (const { key, label, min, max, inherit } of fields) {
    const raw = drafts?.[key]?.trim();
    if (raw === undefined) continue;
    if (inherit && (raw === "" || raw === "0")) {
      overrides[key] = 0;
      continue;
    }
    const value = Number(raw);
    if (!/^\d+$/.test(raw) || !Number.isSafeInteger(value) || value < min || value > max) {
      throw new Error(`${scope}的「${label}」须为 ${min} 至 ${max} 的整数${inherit ? "，也可留空跟随模型" : ""}。`);
    }
    overrides[key] = value;
  }
  return overrides;
}

type Protocol = ModelPoolEntry["protocol"];

export const OPENROUTER_MODEL_FILTERS = [
  { value: "free", label: "Free（零价文本模型）" },
  { value: "all", label: "全部模型" },
] as const;

export type OpenRouterModelFilter = typeof OPENROUTER_MODEL_FILTERS[number]["value"];

export function isOpenRouterEndpoint(baseUrl: string): boolean {
  try {
    return ["openrouter.ai", "eu.openrouter.ai", "us.openrouter.ai"].includes(new URL(baseUrl).hostname);
  } catch {
    return false;
  }
}

export function filterDiscoveredModels(models: string[], query: string): string[] {
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) return models;
  return models.filter((id) => {
    const text = id.toLowerCase();
    return terms.every((term) => text.includes(term));
  });
}

export function modelConnection(
  provider: string,
  protocol: Protocol | "",
  baseUrl: string,
  key: string,
  userAgent = "",
  copyKeyFrom?: { uid: string; api_key_masked?: string },
) {
  const base = baseUrl.trim().replace(/\/+$/, "");
  const url = base.toLowerCase();
  const detected: Protocol = /\/anthropic|api\.anthropic\.com|api\.kimi\.com\/coding/.test(url)
    ? "anthropic"
    : /11434|ollama/.test(url) ? "ollama" : "openai";
  const parsed = parseApiKey(key);
  const reuse = !parsed.api_key && !parsed.api_key_env && copyKeyFrom?.uid ? copyKeyFrom : undefined;
  return {
    provider: provider.trim() || "custom",
    protocol: protocol || detected,
    base_url: base,
    user_agent: userAgent.trim() || undefined,
    ...parsed,
    copy_key_from_uid: reuse?.uid,
    source_api_key_masked: reuse?.api_key_masked,
  };
}

type ModelConnection = ReturnType<typeof modelConnection>;

function sameCredential(entry: ModelPoolEntry, connection: ModelConnection) {
  if (connection.copy_key_from_uid) {
    if (entry.api_key_env || entry.new_api_key) return false;
    return (
      entry.uid === connection.copy_key_from_uid ||
      entry.copy_key_from_uid === connection.copy_key_from_uid ||
      Boolean(connection.source_api_key_masked && entry.api_key_masked === connection.source_api_key_masked)
    );
  }
  return (
    entry.api_key_env === connection.api_key_env &&
    (connection.api_key
      ? entry.new_api_key === connection.api_key
      : !entry.new_api_key && !entry.copy_key_from_uid && (Boolean(connection.api_key_env) || !entry.api_key_masked))
  );
}

export function findPoolModel(models: ModelPoolEntry[], connection: ModelConnection, id: string) {
  return models.find((entry) =>
    entry.model_id === id.trim() &&
    entry.provider === connection.provider &&
    entry.protocol === connection.protocol &&
    entry.base_url === connection.base_url &&
    (entry.user_agent || "") === (connection.user_agent || "") &&
    sameCredential(entry, connection),
  );
}

function nextUniqueAlias(models: ModelPoolEntry[], modelId: string): string {
  const used = new Set(
    models.map((m) => ((m.label || "").trim() || m.model_id).toLowerCase()),
  );
  if (!used.has(modelId.toLowerCase())) return modelId;
  let seq = 2;
  while (used.has(`${modelId}-${seq}`.toLowerCase())) {
    seq += 1;
  }
  return `${modelId}-${seq}`;
}

export function importPoolModels(
  models: ModelPoolEntry[],
  connection: ModelConnection,
  ids: string[],
) {
  const next = [...models];
  const cleanIds = ids.map((id) => id.trim()).filter(Boolean);
  const { api_key, copy_key_from_uid, source_api_key_masked, ...config } = connection;
  let firstUid = "";
  let added = 0;
  for (const model_id of cleanIds) {
    const existing = findPoolModel(next, connection, model_id);
    if (existing) {
      if (!existing.enabled) next[next.indexOf(existing)] = { ...existing, enabled: true };
      firstUid ||= existing.uid;
      continue;
    }
    const uid = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
    next.push({
      ...config,
      uid,
      label: nextUniqueAlias(next, model_id),
      model_id,
      new_api_key: api_key || undefined,
      copy_key_from_uid: copy_key_from_uid || undefined,
      api_key_masked: copy_key_from_uid ? source_api_key_masked : undefined,
      api_key_configured: Boolean(config.api_key_env || api_key || copy_key_from_uid || config.protocol === "ollama"),
      is_private_boundary: /^https?:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/]|$)/i.test(config.base_url),
      max_output_tokens: 32768,
      timeout_seconds: 300,
      enabled: true,
    });
    firstUid ||= uid;
    added += 1;
  }
  return { models: next, firstUid, added };
}

export function findDuplicateModelAlias(models: ModelPoolEntry[]): string | null {
  const seen = new Set<string>();
  for (const m of models) {
    if (!m.enabled) continue;
    const display = (m.label || "").trim() || m.model_id;
    const norm = display.toLowerCase();
    if (seen.has(norm)) return display;
    seen.add(norm);
  }
  return null;
}

export function modelKeyStatusLabel(model: ModelPoolEntry): string {
  if (model.protocol === "ollama") return "本机免密";
  if (model.api_key_configured || model.api_key_env || model.new_api_key) return "已配置密钥";
  return "未配密钥";
}

export function defaultPoolModel(models: ModelPoolEntry[], preferredUid: string) {
  return models.find((model) => model.enabled && model.uid === preferredUid)
    ?? models.find((model) => model.enabled);
}

export function modelChoiceLabel(model: ModelPoolEntry, models: ModelPoolEntry[]): string {
  const base = (model.label || "").trim() || model.model_id;
  const duplicates = models.filter((other) => ((other.label || "").trim() || other.model_id) === base);
  if (duplicates.length <= 1) return base;
  const idx = duplicates.findIndex((other) => other.uid === model.uid);
  return idx >= 0 ? `${base} · #${idx + 1}` : base;
}

export function modelOffer(model: Pick<ModelPoolEntry, "base_url" | "protocol" | "model_id">, presets: ProviderPreset[]) {
  return presets.find((preset) =>
    Boolean(preset.offer_label && preset.default_model_id) &&
    preset.base_url === model.base_url &&
    preset.protocol === model.protocol &&
    preset.default_model_id === model.model_id,
  );
}

export async function fetchAppTimeoutMs(app: string, bufferSeconds = 30, multiplier = 1): Promise<number> {
  const scale = Math.max(1, multiplier);
  try {
    const pool = await api<ModelPoolResponse>("/models/pool");
    const cfg = pool.app_configs?.[app];
    const appSec = Number(cfg?.timeout_seconds || 0);
    const primaryUid = pool.apps?.[app]?.[0] || pool.active_model_uid;
    const modelSec = Number(pool.models?.find((m) => m.uid === primaryUid)?.timeout_seconds || 600);
    const perAttemptSec = appSec > 0 ? appSec : modelSec;
    const attempts = 1 + Math.max(0, Number(cfg?.retries ?? 1));
    return (perAttemptSec * attempts * scale + bufferSeconds) * 1000;
  } catch {
    return (600 * scale + bufferSeconds) * 1000;
  }
}
