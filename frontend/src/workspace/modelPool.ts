import { parseApiKey } from "./api";
import type { ModelPoolEntry } from "./types";

type Protocol = ModelPoolEntry["protocol"];

export function modelConnection(provider: string, protocol: Protocol | "", baseUrl: string, key: string) {
  const base = baseUrl.trim().replace(/\/+$/, "");
  const url = base.toLowerCase();
  const detected: Protocol = /\/anthropic|api\.anthropic\.com/.test(url)
    ? "anthropic"
    : /11434|ollama/.test(url) ? "ollama" : "openai";
  return {
    provider: provider.trim() || "custom",
    protocol: protocol || detected,
    base_url: base,
    ...parseApiKey(key),
  };
}

type ModelConnection = ReturnType<typeof modelConnection>;

export function findPoolModel(models: ModelPoolEntry[], connection: ModelConnection, id: string) {
  return models.find((entry) =>
    entry.model_id === id.trim() &&
    entry.provider === connection.provider &&
    entry.protocol === connection.protocol &&
    entry.base_url === connection.base_url &&
    entry.api_key_env === connection.api_key_env &&
    (connection.api_key
      ? entry.new_api_key === connection.api_key
      : !entry.new_api_key && (Boolean(connection.api_key_env) || !entry.api_key_masked)),
  );
}

export function importPoolModels(models: ModelPoolEntry[], connection: ModelConnection, ids: string[]) {
  const next = [...models];
  const { api_key, ...config } = connection;
  let firstUid = "";
  let added = 0;
  for (const id of ids) {
    const model_id = id.trim();
    if (!model_id) continue;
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
      label: model_id,
      model_id,
      new_api_key: api_key || undefined,
      api_key_configured: Boolean(config.api_key_env || api_key || config.protocol === "ollama"),
      is_private_boundary: /^https?:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/]|$)/i.test(config.base_url),
      max_output_tokens: 8192,
      timeout_seconds: 180,
      enabled: true,
    });
    firstUid ||= uid;
    added += 1;
  }
  return { models: next, firstUid, added };
}

function credentialLabel(model: ModelPoolEntry) {
  if (model.api_key_env) return `$${model.api_key_env}`;
  if (model.new_api_key) {
    const key = model.new_api_key;
    return key.length > 8 ? `${key.slice(0, 3)}…${key.slice(-4)}` : "密钥待保存";
  }
  return model.api_key_masked || (model.protocol === "ollama" ? "本机免密" : "未配密钥");
}

export function modelCredentialLabel(model: ModelPoolEntry, models: ModelPoolEntry[]) {
  const label = credentialLabel(model);
  const shared = models.some((other) => other.uid !== model.uid && other.model_id === model.model_id &&
    other.protocol === model.protocol && credentialLabel(other) === label);
  return shared ? `${label} · ${model.uid.slice(-8)}` : label;
}

export function modelChoiceLabel(model: ModelPoolEntry, models: ModelPoolEntry[]) {
  return `${model.label || model.model_id} · ${model.protocol} · ${modelCredentialLabel(model, models)}`;
}
