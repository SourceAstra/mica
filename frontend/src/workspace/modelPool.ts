import { parseApiKey } from "./api";
import type { ModelPoolEntry, ProviderPreset } from "./types";

type Protocol = ModelPoolEntry["protocol"];

export const CUSTOM_USER_AGENT_MODE = "__custom__";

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

export const USER_AGENT_PRESETS = [
  { label: "Claude Code 兼容（Coding 订阅常用）", value: "claude-cli/1.0.0" },
  { label: "Kimi CLI 兼容", value: "KimiCLI/1.0" },
  { label: "Qwen Code 兼容", value: "QwenCode/1.0" },
] as const;

export function clientProfileMode(userAgent: string): string {
  const trimmed = userAgent.trim();
  if (!trimmed) return "";
  return USER_AGENT_PRESETS.some((item) => item.value === trimmed) ? trimmed : CUSTOM_USER_AGENT_MODE;
}

export function modelConnection(
  provider: string,
  protocol: Protocol | "",
  baseUrl: string,
  key: string,
  userAgent = "",
) {
  const base = baseUrl.trim().replace(/\/+$/, "");
  const url = base.toLowerCase();
  const detected: Protocol = /\/anthropic|api\.anthropic\.com|api\.kimi\.com\/coding/.test(url)
    ? "anthropic"
    : /11434|ollama/.test(url) ? "ollama" : "openai";
  return {
    provider: provider.trim() || "custom",
    protocol: protocol || detected,
    base_url: base,
    user_agent: userAgent.trim() || undefined,
    ...parseApiKey(key),
  };
}

type ModelConnection = ReturnType<typeof modelConnection>;

function sameCredential(entry: ModelPoolEntry, connection: ModelConnection) {
  return (
    entry.api_key_env === connection.api_key_env &&
    (connection.api_key
      ? entry.new_api_key === connection.api_key
      : !entry.new_api_key && (Boolean(connection.api_key_env) || !entry.api_key_masked))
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
  const { api_key, ...config } = connection;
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
      api_key_configured: Boolean(config.api_key_env || api_key || config.protocol === "ollama"),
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
