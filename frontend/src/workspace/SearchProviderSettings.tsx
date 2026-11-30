import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, date, message, parseApiKey } from "./api";
import type { TavilyPoolStatus } from "./types";
import { Empty, StatusPill } from "./ui";

type Provider = "tavily" | "brave" | "searxng";
type ProviderConfig = { endpoint: string; api_key_env: string; api_key_configured: boolean };
type SearchParameter = { key: string; label: string; min: number; max: number };
type SearchSettings = {
  revision_id: string;
  value: {
    enabled: boolean;
    provider: string;
    daily_search_cap: number;
    legacy_source_compatibility?: boolean;
    providers: Record<Provider, ProviderConfig>;
    options: { id: Provider; label: string; endpoint_editable?: boolean }[];
    tavily_pool: TavilyPoolStatus;
    parameters?: Record<string, number>;
    parameter_fields?: SearchParameter[];
  };
};
type Draft = {
  provider: Provider | "";
  enabled: boolean;
  endpoint: string;
  keyInput: string;
  clearKeys: boolean;
  parameters: Record<string, string>;
};

export function SearchProviderSettings({ onSaved }: { onSaved: () => void }) {
  const [saved, setSaved] = useState<SearchSettings | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [operation, setOperation] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [reload, setReload] = useState(0);

  const adopt = (record: SearchSettings) => {
    const provider = record.value.options.find((option) => option.id === record.value.provider)?.id || "";
    setSaved(record);
    setDraft({
      provider,
      enabled: record.value.enabled || Boolean(record.value.legacy_source_compatibility),
      endpoint: provider ? record.value.providers[provider].endpoint : "",
      keyInput: "",
      clearKeys: false,
      parameters: Object.fromEntries(Object.entries(record.value.parameters ?? {}).map(([key, value]) => [key, String(value)])),
    });
  };

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    api<SearchSettings>("/settings/search", { signal: controller.signal }).then(adopt).catch((err) => {
      if (!controller.signal.aborted) setError(message(err));
    });
    return () => controller.abort();
  }, [reload]);

  const run = async (name: string, action: () => Promise<void>) => {
    setOperation(name);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (err) {
      setError(message(err));
    } finally {
      setOperation("");
    }
  };

  const save = (event: FormEvent) => {
    event.preventDefault();
    if (!draft?.provider || !saved) return;
    const { keyInput, clearKeys, parameters, ...config } = draft;
    const parameterValues: Record<string, number> = {};
    for (const field of saved.value.parameter_fields ?? []) {
      const value = Number(parameters[field.key]);
      if (!parameters[field.key]?.trim() || !Number.isInteger(value) || value < field.min || value > field.max) {
        setError(`${field.label}须为 ${field.min} 至 ${field.max} 的整数。`);
        return;
      }
      parameterValues[field.key] = value;
    }
    const key = parseApiKey(keyInput);
    if (config.provider !== "tavily" && keyInput.trim().startsWith("$") && !key.api_key_env) {
      setError("请填写完整的密钥环境变量名称。");
      return;
    }
    const credential = config.provider === "tavily"
      ? { api_keys_text: keyInput, clear_api_keys: clearKeys }
      : { ...(keyInput.trim() ? key : {}), clear_api_key: clearKeys };
    void run("save", async () => {
      const next = await api<SearchSettings>("/settings/search", {
        method: "PUT",
        body: JSON.stringify({ ...config, ...credential, parameters: parameterValues, revision_id: saved.revision_id }),
      });
      adopt(next);
      setNotice("搜索设置已保存。");
      onSaved();
    });
  };

  const updatePool = (pool: TavilyPoolStatus) => setSaved((record) => record && ({
    ...record, value: { ...record.value, tavily_pool: pool },
  }));

  const testTavily = (fingerprint = "") => run(`test:${fingerprint}`, async () => {
    const poolSize = fingerprint ? 1 : Math.max(1, saved?.value.tavily_pool.available_keys ?? 1);
    const seconds = saved?.value.parameters?.http_timeout_seconds ?? 20;
    try {
      const result = await api<{ message: string; pool: TavilyPoolStatus }>("/search/tavily/test", {
        method: "POST", body: JSON.stringify({ fingerprint }), timeoutMs: Math.max(60, poolSize * seconds + 10) * 1000,
      });
      updatePool(result.pool);
      setNotice(result.message);
    } catch (err) {
      await api<TavilyPoolStatus>("/search/tavily/pool").then(updatePool).catch(() => {});
      throw err;
    }
  });

  const setTavilyAvailability = (action: "jail" | "release", fingerprint?: string) =>
    run("tavily", async () => {
      const pool = await api<TavilyPoolStatus>(`/search/tavily/${action}`, {
        method: "POST", body: JSON.stringify(fingerprint ? { fingerprint } : { all: true }),
      });
      updatePool(pool);
      setNotice(action === "jail" ? "密钥已暂停使用。" : "密钥已恢复使用。");
    });

  const testConnection = () => run("connection", async () => {
    const parameters = saved?.value.parameters;
    const seconds = (parameters?.http_timeout_seconds ?? 20) + (parameters?.read_timeout_seconds ?? 25);
    const result = await api<{ message: string }>("/settings/test-connection", {
      method: "POST", body: JSON.stringify({ kind: "search" }), timeoutMs: (seconds + 5) * 1000,
    });
    setNotice(result.message);
  });

  if (!saved || !draft) return (
    <section className="settings-panel workspace-form">
      <h2>公开搜索</h2>
      {error ? <>
        <p className="workspace-error" role="alert">{error}</p>
        <div><button type="button" className="workspace-btn" onClick={() => setReload((value) => value + 1)}>重新加载</button></div>
      </> : <p className="workspace-note" role="status">正在加载搜索设置…</p>}
    </section>
  );

  const activeConfig = draft.provider ? saved.value.providers[draft.provider] : null;
  const isTavily = draft.provider === "tavily";
  const pool = saved.value.tavily_pool;
  const busy = Boolean(operation);
  const credentialsSaved = draft.endpoint.trim() === activeConfig?.endpoint && !draft.keyInput.trim() && !draft.clearKeys;
  const connectionSaved = draft.provider === saved.value.provider && credentialsSaved;
  const endpointEditable = saved.value.options.find((option) => option.id === draft.provider)?.endpoint_editable !== false;
  const hasWorkspaceTavilyKeys = pool.keys.some((slot) => slot.source.startsWith("工作区"));

  return (
    <form className="settings-panel workspace-form" onSubmit={save}>
      <div className="workspace-toolbar">
        <div className="workspace-fill">
          <h2>公开搜索</h2>
          <p className="workspace-note">搜索知识源使用所选服务检索公开关键词，共用同一份每日预算。</p>
        </div>
        <label className="workspace-inlinecheck">
          <input type="checkbox" disabled={busy} checked={draft.enabled}
            onChange={(event) => setDraft({ ...draft, enabled: event.target.checked })} />
          启用搜索
        </label>
      </div>
      <div className="workspace-two">
        <label>搜索服务
          <select required disabled={busy} value={draft.provider} onChange={(event) => {
            const provider = event.target.value as Provider;
            setDraft({ ...draft, provider, endpoint: saved.value.providers[provider].endpoint, keyInput: "", clearKeys: false });
            setError("");
            setNotice("");
          }}>
            {!draft.provider && <option value="" disabled>请选择搜索服务</option>}
            {saved.value.options.map((option) => <option key={option.id} value={option.id}>{option.label}</option>)}
          </select>
        </label>
      </div>
      {draft.provider && <>
        <label>接口地址
          <input type="url" required={draft.enabled} readOnly={!endpointEditable} disabled={busy} value={draft.endpoint}
            placeholder={draft.provider === "searxng" ? "http://127.0.0.1:8888/search" : undefined}
            onChange={(event) => setDraft({ ...draft, endpoint: event.target.value })} />
          {draft.provider === "searxng" && <small>请使用支持 JSON 输出的 SearXNG 实例。</small>}
        </label>
        {!isTavily && (
          <label>{draft.provider === "brave" ? "API Key" : "反向代理访问令牌（可选）"}
            <input type="password" autoComplete="off" disabled={busy || draft.clearKeys} value={draft.keyInput}
              placeholder={activeConfig?.api_key_env ? `默认读取 $${activeConfig.api_key_env}` : "输入密钥或 $环境变量名"}
              onChange={(event) => setDraft({ ...draft, keyInput: event.target.value })} />
            <small>{activeConfig?.api_key_configured ? "密钥已配置，留空沿用。" : draft.provider === "brave" ? "需要 Brave Search API Key。" : "仅在自托管代理要求 Bearer 认证时填写。"}</small>
          </label>
        )}
        {!isTavily && (activeConfig?.api_key_configured || activeConfig?.api_key_env) && (
          <label className="workspace-inlinecheck">
            <input type="checkbox" disabled={busy} checked={draft.clearKeys}
              onChange={(event) => setDraft({ ...draft, clearKeys: event.target.checked, keyInput: "" })} />
            保存时清除密钥配置
          </label>
        )}
      </>}

      {!!saved.value.parameter_fields?.length && <details className="settings-search-details">
        <summary>搜索运行参数</summary>
        <div className="workspace-form" onInvalid={(event) => {
          const details = event.currentTarget.closest("details");
          if (details) details.open = true;
        }}>
          <div className="workspace-two">
            {saved.value.parameter_fields.map((field) => <label key={field.key}>
              {field.label}
              <input type="number" required min={field.min} max={field.max} step={1} disabled={busy}
                value={draft.parameters[field.key] ?? ""} onChange={(event) => setDraft({
                  ...draft, parameters: { ...draft.parameters, [field.key]: event.target.value },
                })} />
            </label>)}
          </div>
        </div>
      </details>}

      <div className="workspace-actions">
        <button className="workspace-primary" disabled={busy || !draft.provider}>
          {operation === "save" ? "保存中…" : "保存搜索设置"}
        </button>
        {draft.provider && !isTavily && <button type="button" className="workspace-btn"
          disabled={busy || !connectionSaved || !draft.endpoint} onClick={() => void testConnection()}>
          {operation === "connection" ? "连接中…" : "测试已保存配置"}
        </button>}
        {error && <button type="button" className="workspace-btn" disabled={busy}
          onClick={() => setReload((value) => value + 1)}>重新加载</button>}
      </div>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}

      {isTavily && <details className="settings-search-details">
        <summary>
          <span>Tavily 密钥池</span>
          <StatusPill tone={pool.available_keys ? "ok" : pool.total_keys ? "danger" : "neutral"}>
            可用 {pool.available_keys}/{pool.total_keys}
          </StatusPill>
        </summary>
        <div className="workspace-form">
          <label>工作区密钥
            <textarea rows={2} autoComplete="off" spellCheck={false} disabled={busy || draft.clearKeys} value={draft.keyInput}
              placeholder="多个 API Key 用逗号或换行分隔"
              onChange={(event) => setDraft({ ...draft, keyInput: event.target.value })} />
            <small>留空保留已存密钥，同时读取 TAVILY_API_KEYS 环境变量。</small>
          </label>
          {hasWorkspaceTavilyKeys && <label className="workspace-inlinecheck">
            <input type="checkbox" disabled={busy} checked={draft.clearKeys}
              onChange={(event) => setDraft({ ...draft, clearKeys: event.target.checked, keyInput: "" })} />
            保存时清空工作区密钥
          </label>}
        {pool.keys.length ? (
          <div className="workspace-list">
            {pool.keys.map((key) => {
              const jailed = key.status === "jailed";
              return (
                <div key={key.fingerprint} className="model-poolrow">
                  <div className="settings-model-heading">
                    <div className="model-poolhead">
                      <strong>#{key.index} <code>{key.masked}</code></strong>
                      <StatusPill tone={jailed ? "danger" : "ok"}>{jailed ? "已暂停" : key.is_active ? "当前使用" : "可用"}</StatusPill>
                    </div>
                    <span className="workspace-note settings-model-url">
                      {key.source} · {jailed ? key.reason || "额度已耗尽" : key.last_used_at ? date(key.last_used_at) : "尚未调用"}
                    </span>
                  </div>
                  <div className="settings-model-controls">
                    <button type="button" className="workspace-btn" disabled={busy || !credentialsSaved}
                      onClick={() => void testTavily(key.fingerprint)}>
                      {operation === `test:${key.fingerprint}` ? "连接中…" : "测试"}
                    </button>
                    <button type="button" className="workspace-btn" disabled={busy}
                      onClick={() => void setTavilyAvailability(jailed ? "release" : "jail", key.fingerprint)}>
                      {jailed ? "恢复" : "暂停"}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        ) : <Empty>尚未配置 Tavily API Key。</Empty>}
        {pool.keys.length > 0 && <div className="workspace-actions">
          <button type="button" className="workspace-btn" disabled={busy || !credentialsSaved}
            onClick={() => void testTavily()}>{operation === "test:" ? "连接中…" : "测试密钥池"}</button>
          {pool.jailed_keys > 0 && <button type="button" className="workspace-btn" disabled={busy}
            onClick={() => void setTavilyAvailability("release")}>恢复全部暂停密钥</button>}
        </div>}
        </div>
      </details>}
    </form>
  );
}
