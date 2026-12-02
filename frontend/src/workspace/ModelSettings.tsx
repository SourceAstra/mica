import { useEffect, useState } from "react";
import { ArrowLeft, ArrowUpRight, ChevronDown, Plus, X } from "lucide-react";
import { api, message } from "./api";
import { BudgetSettings } from "./BudgetSettings";
import { ModelTokenUsage } from "./ModelTokenUsage";
import { SearchProviderSettings } from "./SearchProviderSettings";
import { SettingsSaveBar } from "./SettingsLayout";
import {
  defaultPoolModel,
  findDuplicateModelAlias,
  findPoolModel,
  importPoolModels,
  modelChoiceLabel,
  modelConnection,
  modelKeyStatusLabel,
} from "./modelPool";
import { modelSettingsTabs } from "./routes";
import type { ModelSettingsTab } from "./routes";
import type { AppRouteConfig, ModelPoolEntry, ModelPoolResponse, ModelTestResult, ProviderPreset } from "./types";
import { Empty, StatusPill, Tabs } from "./ui";

type ModelNumber = "max_output_tokens" | "timeout_seconds";
type AppNumber = ModelNumber | "workers" | "max_input_tokens" | "max_item_chars" | "retries";
type NumberDraft<K extends string> = Partial<Record<K, string>>;
type NumberField<K extends string> = { key: K; label: string; min: number; max: number; inherit?: boolean; hint?: string };

const modelNumbers: NumberField<ModelNumber>[] = [
  { key: "max_output_tokens", label: "默认输出上限（Token）", min: 256, max: 65536 },
  { key: "timeout_seconds", label: "默认请求超时（秒）", min: 5, max: 600 },
];
const appNumbers: NumberField<AppNumber>[] = [
  { key: "max_output_tokens", label: "单次输出上限（Token）", min: 256, max: 65536, inherit: true, hint: "留空使用模型的默认上限。" },
  { key: "timeout_seconds", label: "单次请求超时（秒）", min: 10, max: 600, inherit: true, hint: "留空使用模型的默认超时。" },
  { key: "workers", label: "同时处理批次数", min: 1, max: 8 },
  { key: "max_input_tokens", label: "每批输入预算（Token）", min: 4000, max: 256000 },
  { key: "max_item_chars", label: "单条正文上限（字符）", min: 500, max: 120000 },
  { key: "retries", label: "失败重试次数", min: 0, max: 3 },
];
const screeningNumbers = new Set<AppNumber>(["workers", "max_input_tokens", "max_item_chars"]);
const routeLimit = 16;

type PoolDraft = {
  models: ModelPoolEntry[];
  activeUid: string;
  routes: Record<string, string[]>;
  configs: Record<string, AppRouteConfig>;
  modelValues: Record<string, NumberDraft<ModelNumber>>;
  appValues: Record<string, NumberDraft<AppNumber>>;
};
type PatchPool = (change: (draft: PoolDraft) => Partial<PoolDraft>) => void;

function draftFrom(record: ModelPoolResponse): PoolDraft {
  return {
    models: record.models,
    activeUid: record.active_model_uid,
    routes: record.apps ?? {},
    configs: record.app_configs ?? {},
    modelValues: {},
    appValues: {},
  };
}

function appLabel(label: string) {
  return label.split("（", 1)[0];
}

function parseNumbers<K extends string>(fields: NumberField<K>[], drafts: NumberDraft<K> | undefined, scope: string) {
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

function NumberInputs<K extends string>({ fields, values, drafts, disabled, onChange }: {
  fields: NumberField<K>[];
  values: Record<K, number>;
  drafts: NumberDraft<K> | undefined;
  disabled: boolean;
  onChange: (key: K, value: string) => void;
}) {
  return fields.map(({ key, label, inherit, hint }) => {
    const value = values[key];
    return (
      <label key={key}>
        {label}
        <input inputMode="numeric" disabled={disabled} placeholder={inherit ? "跟随模型" : undefined}
          value={drafts?.[key] ?? (inherit && value === 0 ? "" : value)}
          onChange={(event) => onChange(key, event.target.value)} />
        {hint && <small>{hint}</small>}
      </label>
    );
  });
}

export function ModelSettings({ active, tab, application, onTabChange, onChanged }: {
  active: boolean;
  tab: ModelSettingsTab;
  application?: string;
  onTabChange: (tab: ModelSettingsTab, app?: string) => void;
  onChanged: () => void;
}) {
  const [editor, setEditor] = useState<{ saved: ModelPoolResponse; draft: PoolDraft } | null>(null);
  const [reload, setReload] = useState(0);
  const [loadError, setLoadError] = useState("");
  const [saveError, setSaveError] = useState("");
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  const [testingUid, setTestingUid] = useState("");
  const [testResults, setTestResults] = useState<Record<string, ModelTestResult>>({});
  const [usageKey, setUsageKey] = useState(0);
  const [budget, setBudget] = useState<Record<"model" | "search" | "feed", { used: number; cap: number }> | null>(null);
  const editsModels = tab === "routes" || tab === "pool" || tab === "add";
  const loaded = editor !== null;
  const readPool = active && editsModels && !loaded;
  const readUsage = active && tab === "usage";

  useEffect(() => {
    if (!readPool) return;
    const controller = new AbortController();
    setLoadError("");
    void api<ModelPoolResponse>("/models/pool", { signal: controller.signal })
      .then((saved) => {
        if (!controller.signal.aborted) setEditor({ saved, draft: draftFrom(saved) });
      })
      .catch((error) => { if (!controller.signal.aborted) setLoadError(message(error)); });
    return () => controller.abort();
  }, [readPool, reload]);

  useEffect(() => {
    if (!readUsage) return;
    const controller = new AbortController();
    void api<{ budget: NonNullable<typeof budget> }>("/usage", { signal: controller.signal })
      .then(({ budget: next }) => { if (!controller.signal.aborted) setBudget(next); })
      .catch(() => undefined);
    return () => controller.abort();
  }, [readUsage, usageKey]);

  if (!active) return null;

  const patch: PatchPool = (change) => {
    setNotice("");
    setSaveError("");
    setEditor((current) => current && { ...current, draft: { ...current.draft, ...change(current.draft) } });
  };
  const draft = editor?.draft;
  const labels = editor?.saved.app_labels ?? Object.fromEntries(
    Object.keys(draft?.configs ?? {}).map((key) => [key, key]),
  );
  const keys = Object.keys(labels);
  const requestedApp = application ?? "screening";
  const app = keys.includes(requestedApp) ? requestedApp : keys[0];
  const dirty = Boolean(editor && JSON.stringify(editor.draft) !== JSON.stringify(draftFrom(editor.saved)));

  const save = async () => {
    if (!editor || !dirty || saving) return;
    const { saved, draft } = editor;
    setSaving(true);
    setSaveError("");
    try {
      const models = draft.models.map((model) => ({
        ...model,
        ...parseNumbers(modelNumbers, draft.modelValues[model.uid], modelChoiceLabel(model, draft.models)),
      }));
      const duplicate = findDuplicateModelAlias(models);
      if (duplicate) throw new Error(`模型名称「${duplicate}」重复，请在模型池修改名称。`);
      const configs = Object.fromEntries(Object.entries(draft.configs).map(([key, config]) => [
        key, { ...config, ...parseNumbers(appNumbers, draft.appValues[key], appLabel(labels[key] ?? key)) },
      ]));
      const next = await api<ModelPoolResponse>("/models/pool", {
        method: "PUT",
        body: JSON.stringify({
          models,
          active_model_uid: defaultPoolModel(models, draft.activeUid)?.uid ?? "",
          apps: draft.routes,
          app_configs: configs,
          revision_id: saved.revision_id,
        }),
      });
      setEditor({ saved: next, draft: draftFrom(next) });
      setNotice("模型设置已保存。");
      onChanged();
    } catch (error) {
      setSaveError(message(error));
    } finally {
      setSaving(false);
    }
  };

  const test = async (model: ModelPoolEntry) => {
    setTestingUid(model.uid);
    try {
      const result = await api<ModelTestResult>("/models/test", {
        method: "POST",
        body: JSON.stringify({
          uid: model.uid, model_id: model.model_id, base_url: model.base_url, protocol: model.protocol,
          api_key_env: model.api_key_env, api_key: model.new_api_key || "",
        }),
      });
      setTestResults((current) => ({ ...current, [model.uid]: result }));
    } catch (error) {
      setTestResults((current) => ({ ...current, [model.uid]: { ok: false, error: message(error) } }));
    } finally {
      setTestingUid("");
      setUsageKey((value) => value + 1);
    }
  };

  const tabId = tab === "add" ? "pool" : tab;
  return (
    <>
      <Tabs id="settings-models" className="workspace-tabs-line settings-section-tabs" label="模型与预算"
        active={tabId} items={modelSettingsTabs} onChange={onTabChange} />
      <div id="settings-models-panel" className="workspace-stack" role="tabpanel" aria-labelledby={`settings-models-${tabId}`}>
        {editsModels && !editor && (
          <div className="settings-panel">
            {loadError ? <div className="workspace-error" role="alert">
              {loadError}<button type="button" onClick={() => setReload((value) => value + 1)}>重试</button>
            </div> : <p className="workspace-note" role="status">正在加载模型设置…</p>}
          </div>
        )}
        {draft && tab === "routes" && (app ? (
          <ModelRoutes app={app} labels={labels} draft={draft} patch={patch} busy={saving}
            onSelectApp={(key) => onTabChange("routes", key)} onTabChange={onTabChange} />
        ) : <div className="settings-panel"><Empty>当前没有可配置的应用路由。</Empty></div>)}
        {draft && tab === "pool" && (
          <ModelInventory draft={draft} patch={patch} busy={saving} add={() => onTabChange("add")}
            testingUid={testingUid} results={testResults} test={(model) => { void test(model); }} />
        )}
        {editor && <ConnectModel active={tab === "add"} presets={editor.saved.presets} models={editor.draft.models}
          busy={saving} back={() => onTabChange("pool")} onImport={(connection, ids) => {
            const imported = importPoolModels(editor.draft.models, connection, ids);
            patch((current) => ({
              models: imported.models,
              activeUid: defaultPoolModel(current.models, current.activeUid)?.uid || imported.firstUid,
            }));
          }} />}
        {editor && editsModels && (
          <SettingsSaveBar busy={saving} dirty={dirty} label="保存模型设置" notice={notice} error={saveError}
            onSave={() => { void save(); }}
            onReset={() => {
              setEditor({ ...editor, draft: draftFrom(editor.saved) });
              setSaveError("");
              setNotice("");
            }} />
        )}
        {tab === "usage" && <>
          {budget && (
            <dl className="settings-budget" aria-label="今日使用量">
              {([["model", "模型调用"], ["search", "搜索"], ["feed", "公开来源抓取"]] as const).map(([key, label]) => (
                <div key={key}>
                  <dt>{label}</dt>
                  <dd>{budget[key].used} <small> / {budget[key].cap}</small></dd>
                  <progress aria-label={label} value={budget[key].used} max={Math.max(1, budget[key].cap)} />
                </div>
              ))}
            </dl>
          )}
          <ModelTokenUsage refreshKey={usageKey} />
        </>}
        {tab === "budget" && <BudgetSettings onSaved={onChanged} />}
        {tab === "search" && <SearchProviderSettings onSaved={onChanged} />}
      </div>
    </>
  );
}

function ModelRoutes({ app, labels, draft, patch, busy, onSelectApp, onTabChange }: {
  app: string;
  labels: Record<string, string>;
  draft: PoolDraft;
  patch: PatchPool;
  busy: boolean;
  onSelectApp: (app: string) => void;
  onTabChange: (tab: ModelSettingsTab) => void;
}) {
  const [selection, setSelection] = useState("");
  const { models, configs, routes } = draft;
  const route = routes[app] ?? [];
  const configured = route.flatMap((uid) => models.find((model) => model.uid === uid) ?? []);
  const available = models.filter((model) => model.enabled && !route.includes(model.uid));
  const picked = available.find((model) => model.uid === selection) ?? available[0];
  const fallback = defaultPoolModel(models, draft.activeUid);
  const usingDefault = !configured.some((model) => model.enabled);
  const config = configs[app];
  const common = appNumbers.filter(({ key }) => key === "max_output_tokens" || key === "timeout_seconds"
    || (app === "screening" && screeningNumbers.has(key)) || (app === "reading" && key === "max_item_chars"));
  const editConfig = (change: Partial<AppRouteConfig>) => patch((current) => ({
    configs: { ...current.configs, [app]: { ...current.configs[app], ...change } },
  }));
  const editNumber = (key: AppNumber, value: string) => patch((current) => ({
    appValues: { ...current.appValues, [app]: { ...current.appValues[app], [key]: value } },
  }));
  const setRoute = (uids: string[]) => patch((current) => {
    const next = { ...current.routes };
    if (uids.length) next[app] = uids;
    else delete next[app];
    return { routes: next };
  });

  return (
    <section className="settings-panel workspace-form">
      <header className="settings-block-heading">
        <h2>应用路由</h2>
        <label>配置应用
          <select value={app} onChange={(event) => onSelectApp(event.target.value)}>
            {Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{appLabel(label)}</option>)}
          </select>
        </label>
      </header>
      <div className="settings-route-layout">
        <div className="settings-route-models">
          <h3>使用的模型</h3>
          {usingDefault && <div className="settings-current-model" title={fallback && modelChoiceLabel(fallback, models)}>
            <span>{fallback ? "跟随全局默认" : "尚未启用模型"}</span>
            {fallback && <strong>{modelChoiceLabel(fallback, models)}</strong>}
          </div>}
          {configured.length > 0 && <ul className="settings-route-chips" aria-label="应用指定模型">
            {configured.map((model) => (
              <li key={model.uid}>
                <span>{modelChoiceLabel(model, models)}{model.enabled ? "" : " · 已停用"}</span>
                <button type="button" disabled={busy} aria-label={`从应用移除 ${modelChoiceLabel(model, models)}`}
                  onClick={() => setRoute(route.filter((uid) => uid !== model.uid))}><X size={15} aria-hidden="true" /></button>
              </li>
            ))}
          </ul>}
          {available.length > 0 && (route.length < routeLimit ? (
            <div className="settings-route-add">
              <select aria-label="选择要加入的模型" value={picked?.uid ?? ""} disabled={busy}
                onChange={(event) => setSelection(event.target.value)}>
                {available.map((model) => <option key={model.uid} value={model.uid}>{modelChoiceLabel(model, models)}</option>)}
              </select>
              <button type="button" className="workspace-btn" disabled={busy || !picked}
                onClick={() => { if (picked) setRoute([...route, picked.uid]); }}>加入</button>
            </div>
          ) : <p className="workspace-note">已达到 {routeLimit} 个模型的上限。</p>)}
          {configured.filter((model) => model.enabled).length > 1 && (
            <p className="workspace-note">请求会分配给这些模型，单个模型失败后可切换。</p>
          )}
          <div className="settings-link-row">
            <button type="button" className="workspace-text" onClick={() => onTabChange(models.length ? "pool" : "add")}>
              {models.length ? "管理模型池" : "接入模型"} <ArrowUpRight size={14} aria-hidden="true" />
            </button>
            {route.length > 0 && <button type="button" className="workspace-text" disabled={busy}
              onClick={() => setRoute([])}>改用全局默认</button>}
          </div>
        </div>
        {config && (
          <div className="settings-route-fields">
            <h3>运行参数</h3>
            <div className="settings-fields">
              <label>思考模式
                <select value={config.thinking} disabled={busy}
                  onChange={(event) => editConfig({ thinking: event.target.value as AppRouteConfig["thinking"] })}>
                  <option value="default">跟随模型</option>
                  <option value="off">关闭思考</option>
                  <option value="on">开启深度思考</option>
                </select>
              </label>
              <NumberInputs fields={common} values={config} drafts={draft.appValues[app]} disabled={busy} onChange={editNumber} />
            </div>
            <details className="settings-disclosure">
              <summary>高级参数 <ChevronDown size={16} aria-hidden="true" /></summary>
              <div className="settings-fields">
                <NumberInputs fields={appNumbers.filter(({ key }) => key === "retries")}
                  values={config} drafts={draft.appValues[app]} disabled={busy} onChange={editNumber} />
                <label>推理强度
                  <select value={config.reasoning_effort} disabled={busy || config.thinking === "off"}
                    onChange={(event) => editConfig({ reasoning_effort: event.target.value as AppRouteConfig["reasoning_effort"] })}>
                    <option value="default">跟随模型</option>
                    <option value="low">低</option>
                    <option value="medium">中</option>
                    <option value="high">高</option>
                  </select>
                  <small>仅支持推理强度且开启思考的模型会使用此值。</small>
                </label>
              </div>
            </details>
          </div>
        )}
      </div>
    </section>
  );
}

function ModelInventory({ draft, patch, busy, add, testingUid, results, test }: {
  draft: PoolDraft;
  patch: PatchPool;
  busy: boolean;
  add: () => void;
  testingUid: string;
  results: Record<string, ModelTestResult>;
  test: (model: ModelPoolEntry) => void;
}) {
  const models = draft.models;
  const enabled = models.filter((model) => model.enabled);
  const defaultModel = defaultPoolModel(models, draft.activeUid);
  const editModel = (uid: string, change: Partial<ModelPoolEntry>) => patch((current) => ({
    models: current.models.map((model) => model.uid === uid ? { ...model, ...change } : model),
  }));
  const removeModel = (uid: string) => patch((current) => ({
    models: current.models.filter((model) => model.uid !== uid),
    routes: Object.fromEntries(Object.entries(current.routes)
      .map(([app, uids]) => [app, uids.filter((id) => id !== uid)] as const)
      .filter(([, uids]) => uids.length > 0)),
  }));

  return (
    <section className="settings-panel workspace-form">
      <header className="settings-block-heading">
        <div>
          <h2>模型池</h2>
          {models.length > 0 && <p className="workspace-note">已启用 {enabled.length} / {models.length} 个模型</p>}
        </div>
        <button type="button" className="workspace-btn" disabled={busy} onClick={add}><Plus size={16} aria-hidden="true" /> 接入模型</button>
      </header>
      {models.length === 0 ? <Empty>还没有模型。接入模型服务后，可将模型分配给各个应用。</Empty> : <>
        <div className="settings-default-model">
          <label>全局默认模型
            <select value={defaultModel?.uid ?? ""} disabled={busy || enabled.length === 0}
              onChange={(event) => { const activeUid = event.target.value; patch(() => ({ activeUid })); }}>
              {enabled.length === 0 && <option value="">暂无启用的模型</option>}
              {enabled.map((model) => <option key={model.uid} value={model.uid}>{modelChoiceLabel(model, models)}</option>)}
            </select>
          </label>
          <p className="workspace-note">应用未指定可用模型时，使用这里选定的一个模型。</p>
        </div>
        <div className="settings-model-list">
          {models.map((model) => {
            const result = results[model.uid];
            const title = modelChoiceLabel(model, models);
            return (
              <details key={model.uid} className="settings-disclosure settings-model-entry">
                <summary>
                  <strong>{title}</strong>
                  <span className="settings-model-status">
                    {defaultModel?.uid === model.uid && <StatusPill tone="ok">全局默认</StatusPill>}
                    <StatusPill>{model.enabled ? "已启用" : "已停用"}</StatusPill>
                    <ChevronDown size={16} aria-hidden="true" />
                  </span>
                </summary>
                <div className="workspace-form settings-model-detail">
                  <p className="workspace-note">{model.model_id} · {model.protocol} · {modelKeyStatusLabel(model)}</p>
                  <p className="workspace-note">{model.base_url}</p>
                  <div className="settings-fields">
                    <label>名称
                      <input maxLength={120} value={model.label} disabled={busy} placeholder={model.model_id}
                        onChange={(event) => editModel(model.uid, { label: event.target.value })} />
                    </label>
                    <NumberInputs fields={modelNumbers} values={model} drafts={draft.modelValues[model.uid]} disabled={busy}
                      onChange={(key, value) => patch((current) => ({
                        modelValues: { ...current.modelValues, [model.uid]: { ...current.modelValues[model.uid], [key]: value } },
                      }))} />
                  </div>
                  <div className="settings-link-row">
                    <label className="settings-check"><input type="checkbox" checked={model.enabled} disabled={busy}
                      onChange={(event) => editModel(model.uid, { enabled: event.target.checked })} />启用模型</label>
                    <label className="settings-check"><input type="checkbox" checked={model.is_private_boundary} disabled={busy}
                      onChange={(event) => editModel(model.uid, { is_private_boundary: event.target.checked })} />允许处理本地私有资料</label>
                  </div>
                  <div className="settings-link-row">
                    <button type="button" className="workspace-btn" disabled={busy || Boolean(testingUid)}
                      onClick={() => test(model)}>{testingUid === model.uid ? "测试中…" : "测试连接"}</button>
                    <button type="button" className="workspace-text settings-remove" disabled={busy}
                      onClick={() => removeModel(model.uid)}>移除模型</button>
                  </div>
                  {result && <p role="status" className={result.ok ? "workspace-note" : "settings-savebar-error"}>
                    {result.ok
                      ? `连接成功（${result.latency_ms ?? 0} 毫秒）${result.reply_preview ? " · " + result.reply_preview : ""}`
                      : result.error || "连接失败，请检查地址、模型 ID 和密钥。"}
                  </p>}
                </div>
              </details>
            );
          })}
        </div>
      </>}
    </section>
  );
}

function ConnectModel({ active, presets, models, busy, back, onImport }: {
  active: boolean;
  presets: ProviderPreset[];
  models: ModelPoolEntry[];
  busy: boolean;
  back: () => void;
  onImport: (connection: ReturnType<typeof modelConnection>, ids: string[]) => void;
}) {
  const [preset, setPreset] = useState("");
  const [provider, setProvider] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [protocol, setProtocol] = useState<ProviderPreset["protocol"] | "">("");
  const [key, setKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [modelId, setModelId] = useState("");
  const [discovered, setDiscovered] = useState<{ models: string[]; protocol?: ProviderPreset["protocol"] } | null>(null);
  const [filter, setFilter] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  if (!active) return null;
  const disabled = busy || loading;
  const connection = modelConnection(provider, protocol || discovered?.protocol || "", baseUrl, key);
  const visible = discovered?.models.filter((id) => id.toLowerCase().includes(filter.trim().toLowerCase())) ?? [];
  const discover = async () => {
    setLoading(true);
    setError("");
    try {
      const result = await api<{ models: string[]; protocol?: ProviderPreset["protocol"] }>("/models/discover", {
        method: "POST",
        body: JSON.stringify({
          base_url: connection.base_url, protocol,
          api_key: connection.api_key, api_key_env: connection.api_key_env,
        }),
      });
      setDiscovered({ models: result.models ?? [], protocol: result.protocol });
      setFilter("");
    } catch (error) {
      setDiscovered(null);
      setError(message(error));
    } finally {
      setLoading(false);
    }
  };
  const pickPreset = (id: string) => {
    const chosen = presets.find((option) => option.id === id);
    setPreset(id);
    setProvider(chosen?.provider ?? "");
    setProtocol(chosen?.protocol ?? "");
    setBaseUrl(chosen?.base_url ?? "");
    setKey("");
    setDiscovered(null);
    setError("");
  };

  return (
    <section className="settings-panel settings-connect workspace-form">
      <header className="settings-block-heading">
        <h2>接入模型</h2>
        <button type="button" className="workspace-text" onClick={back}><ArrowLeft size={15} aria-hidden="true" /> 模型池</button>
      </header>
      {presets.length > 0 && <label>服务商
        <select value={preset} disabled={disabled} onChange={(event) => pickPreset(event.target.value)}>
          <option value="">自定义服务</option>
          {presets.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
      </label>}
      <div className="settings-fields">
        <label>服务地址
          <input value={baseUrl} disabled={disabled} placeholder="https://…" autoComplete="url"
            onChange={(event) => { setBaseUrl(event.target.value); setDiscovered(null); }} />
        </label>
        <label>API Key
          <span className="model-keybox">
            <input type={showKey ? "text" : "password"} value={key} disabled={disabled}
              autoComplete="off" placeholder="输入密钥或 $环境变量名"
              onChange={(event) => { setKey(event.target.value); setDiscovered(null); }} />
            <button type="button" className="workspace-btn" onClick={() => setShowKey((value) => !value)}>{showKey ? "隐藏" : "显示"}</button>
          </span>
        </label>
      </div>
      <details className="settings-disclosure">
        <summary>自定义连接 <ChevronDown size={16} aria-hidden="true" /></summary>
        <div className="workspace-form">
          <div className="settings-fields">
            <label>协议
              <select value={protocol} disabled={disabled} onChange={(event) => {
                setProtocol(event.target.value as typeof protocol);
                setDiscovered(null);
              }}>
                <option value="">自动识别</option>
                <option value="openai">OpenAI 兼容</option>
                <option value="anthropic">Anthropic</option>
                <option value="ollama">本地 Ollama</option>
              </select>
            </label>
            <label>服务商标识
              <input value={provider} disabled={disabled} onChange={(event) => setProvider(event.target.value)} placeholder="如 ollama" />
            </label>
          </div>
          <div className="settings-link-row">
            <label className="settings-manual-id">手动输入模型 ID
              <input value={modelId} disabled={disabled} onChange={(event) => setModelId(event.target.value)} />
            </label>
            <button type="button" className="workspace-btn" disabled={disabled || !modelId.trim() || !baseUrl.trim()}
              onClick={() => { onImport(connection, [modelId.trim()]); setModelId(""); }}>加入模型池</button>
          </div>
        </div>
      </details>
      <button type="button" className="workspace-btn" disabled={disabled || !baseUrl.trim()}
        onClick={() => { void discover(); }}>{loading ? "正在发现模型…" : "发现可用模型"}</button>
      {error && <p className="settings-savebar-error" role="alert">{error}</p>}
      {discovered && (
        <div className="model-discoverbox">
          {discovered.models.length > 0 ? <>
            <div className="settings-block-heading">
              <input value={filter} aria-label="筛选找到的模型" placeholder={`搜索 ${discovered.models.length} 个模型`}
                onChange={(event) => setFilter(event.target.value)} />
              <button type="button" className="workspace-btn" disabled={disabled || visible.length === 0}
                onClick={() => onImport(connection, visible)}>加入筛选结果（{visible.length}）</button>
            </div>
            {visible.length ? <div className="model-chiprow">
              {visible.map((id) => {
                const imported = findPoolModel(models, connection, id)?.enabled;
                return <button type="button" key={id} className={imported ? "model-chip active" : "model-chip"}
                  disabled={disabled || imported} onClick={() => onImport(connection, [id])}>{imported ? "已加入 · " : "+ "}{id}</button>;
              })}
            </div> : <Empty>没有符合搜索条件的模型。</Empty>}
          </> : <Empty>服务没有返回模型，可在「自定义连接」中手动输入模型 ID。</Empty>}
        </div>
      )}
    </section>
  );
}
