import { useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowLeft, ArrowUp, ChevronDown, Plus, X } from "lucide-react";
import { api, message } from "./api";
import { AiStopButton } from "./AiStopButton";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { BudgetSettings } from "./BudgetSettings";
import { ModelTokenUsage } from "./ModelTokenUsage";
import { SearchProviderSettings } from "./SearchProviderSettings";
import { NumberInputs, SettingsSaveBar } from "./SettingsLayout";
import {
  appNumberFields,
  defaultPoolModel,
  filterDiscoveredModels,
  findDuplicateModelAlias,
  findPoolModel,
  importPoolModels,
  isOpenRouterEndpoint,
  modelChoiceLabel,
  modelConnection,
  modelOffer,
  modelKeyStatusLabel,
  OPENROUTER_MODEL_FILTERS,
  parseNumbers,
  SLEEP_NUMBER_KEYS,
} from "./modelPool";
import type { AppNumberKey, ModelNumberKey, NumberDraft, NumberField, OpenRouterModelFilter } from "./modelPool";
import { modelSettingsTabs } from "./routes";
import type { ModelSettingsTab } from "./routes";
import type { AppRouteConfig, ModelPoolEntry, ModelPoolResponse, ModelPricing, ModelTestResult, ProviderPreset } from "./types";
import { Empty, StatusPill, Tabs } from "./ui";

type PricingKey = "input_per_1m" | "cache_read_per_1m" | "cache_write_per_1m" | "output_per_1m";

type PricingCurrency = "CNY" | "USD";
const USD_TO_CNY = 7.25;

const pricingFields: { key: PricingKey; label: string }[] = [
  { key: "input_per_1m", label: "常规输入" },
  { key: "cache_read_per_1m", label: "缓存命中" },
  { key: "cache_write_per_1m", label: "缓存写入" },
  { key: "output_per_1m", label: "输出" },
];
const pricingSourceLabel: Record<NonNullable<ModelPricing["source"]>, string> = {
  custom: "自定义单价",
  builtin: "内置参考价",
  local_free: "本机免费",
  unpriced: "未配置单价",
};

const trimDecimal = (value: number, maxDigits = 4) =>
  Number(value.toFixed(maxDigits)).toString();

const convertPriceValue = (value: number, to: PricingCurrency) =>
  to === "USD" ? value / USD_TO_CNY : value;

const formatShortPrice = (value: number) => trimDecimal(value, 2);

const modelSummaryPriceText = (model: ModelPoolEntry) => {
  const active = model.pricing
    ? { ...model.pricing, source: "custom" as const }
    : model.resolved_pricing;
  if (!active || active.source === "unpriced") return { text: "未定价", tone: "unpriced" as const, title: "未匹配到内置参考价，点击展开可填写单价" };
  if (active.source === "local_free") return { text: "本机免费", tone: "free" as const, title: "Ollama 本地推理免费（¥0 / 1M）" };
  const text = `¥${formatShortPrice(active.input_per_1m)}/¥${formatShortPrice(active.output_per_1m)}`;
  const title = `${active.source === "custom" ? "自定义单价" : "内置参考价"}（¥/1M）：常规输入 ¥${active.input_per_1m} · 缓存命中 ¥${active.cache_read_per_1m} · 缓存写入 ¥${active.cache_write_per_1m} · 输出 ¥${active.output_per_1m}`;
  return { text, tone: active.source === "custom" ? ("custom" as const) : ("builtin" as const), title };
};

const modelNumbers: NumberField<ModelNumberKey>[] = [
  { key: "max_output_tokens", label: "默认输出上限（Token）", min: 256, max: 65536 },
  { key: "timeout_seconds", label: "默认请求超时（秒）", min: 5, max: 1800 },
  { key: "context_window", label: "上下文窗口（Token）", min: 2000, max: 2000000, inherit: true, hint: "可选，输入预算按窗口扣除输出余量推导；本地小模型请按实际填写。" },
];
const screeningNumbers = new Set<AppNumberKey>(["workers", "max_input_tokens", "max_item_chars"]);
const routeLimit = 16;
const thinkingLabels = { default: "跟随模型", off: "关闭思考", on: "开启思考" };
const effortLabels = { default: "跟随模型", low: "低", medium: "中", high: "高" };

type PoolDraft = {
  models: ModelPoolEntry[];
  activeUid: string;
  routes: Record<string, string[]>;
  configs: Record<string, AppRouteConfig>;
  modelValues: Record<string, NumberDraft<ModelNumberKey>>;
  appValues: Record<string, NumberDraft<AppNumberKey>>;
  pricingValues: Record<string, NumberDraft<PricingKey>>;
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
    pricingValues: {},
  };
}

function parseModelPricing(
  model: ModelPoolEntry,
  drafts: NumberDraft<PricingKey> | undefined,
  scope: string,
  currency: PricingCurrency = "CNY",
): ModelPoolEntry["pricing"] {
  if (!drafts && !model.pricing) return null;
  const displayValue = (key: PricingKey) => {
    if (drafts && drafts[key] !== undefined) return drafts[key] ?? "";
    if (!model.pricing) return "";
    return trimDecimal(convertPriceValue(model.pricing[key], currency), 4);
  };
  const rawValues: Record<PricingKey, string> = {
    input_per_1m: displayValue("input_per_1m"),
    cache_read_per_1m: displayValue("cache_read_per_1m"),
    cache_write_per_1m: displayValue("cache_write_per_1m"),
    output_per_1m: displayValue("output_per_1m"),
  };
  const trimmed = Object.fromEntries(
    (Object.entries(rawValues) as [PricingKey, string][]).map(([k, v]) => [k, v.trim()]),
  ) as Record<PricingKey, string>;
  if (Object.values(trimmed).every((v) => v === "")) return null;
  if (!trimmed.input_per_1m && !trimmed.output_per_1m) {
    throw new Error(`${scope}的自定义单价请至少填写「常规输入」或「输出」单价。`);
  }
  const factor = currency === "USD" ? USD_TO_CNY : 1;
  const parsePrice = (raw: string, label: string) => {
    const val = Number(raw);
    if (!/^\d+(?:\.\d{1,6})?$/.test(raw) || !Number.isFinite(val) || val < 0 || val * factor > 100000) {
      throw new Error(`${scope}的「${label}」须为有效非负数字（折算人民币不超过 100000 元/百万 Token）。`);
    }
    return Number((val * factor).toFixed(4));
  };
  const inputPrice = trimmed.input_per_1m ? parsePrice(trimmed.input_per_1m, "常规输入") : 0;
  const outputPrice = trimmed.output_per_1m ? parsePrice(trimmed.output_per_1m, "输出") : 0;
  const cacheRead = trimmed.cache_read_per_1m ? parsePrice(trimmed.cache_read_per_1m, "缓存命中") : inputPrice;
  const cacheWrite = trimmed.cache_write_per_1m ? parsePrice(trimmed.cache_write_per_1m, "缓存写入") : inputPrice;
  return {
    input_per_1m: inputPrice,
    output_per_1m: outputPrice,
    cache_read_per_1m: cacheRead,
    cache_write_per_1m: cacheWrite,
  };
}

function appLabel(label: string) {
  return label.split("（", 1)[0];
}

export function ModelSettings({ active, mode = "main", tab = "pool", application, onTabChange, onOpenRoutes, onChanged }: {
  active: boolean;
  mode?: "main" | "routes";
  tab?: ModelSettingsTab;
  application?: string;
  onTabChange: (tab: ModelSettingsTab, app?: string) => void;
  onOpenRoutes?: (app?: string) => void;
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
  const [focusModelKey, setFocusModelKey] = useState("");
  const [reuseUid, setReuseUid] = useState("");
  const [currencyByUid, setCurrencyByUid] = useState<Record<string, PricingCurrency>>({});
  const [budget, setBudget] = useState<Record<"model" | "search", { used: number; cap: number }> | null>(null);
  const testOp = useRef<AiOperation | null>(null);
  const isRoutes = mode === "routes";
  const editsModels = isRoutes || tab === "pool" || tab === "add";
  const loaded = editor !== null;
  const readPool = active && editsModels && !loaded;
  const readUsage = active && !isRoutes && tab === "usage";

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
      .catch((error) => { if (!controller.signal.aborted) setSaveError(message(error)); });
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
      const models = draft.models.map((model) => {
        const scope = modelChoiceLabel(model, draft.models);
        return {
          ...model,
          ...parseNumbers(modelNumbers, draft.modelValues[model.uid], scope),
          pricing: parseModelPricing(model, draft.pricingValues[model.uid], scope, currencyByUid[model.uid] ?? "CNY"),
        };
      });
      const duplicate = findDuplicateModelAlias(models);
      if (duplicate) throw new Error(`模型名称「${duplicate}」重复，请在模型池修改名称。`);
      const configs = Object.fromEntries(Object.entries(draft.configs).map(([key, config]) => [
        key, { ...config, ...parseNumbers(appNumberFields(key), draft.appValues[key], appLabel(labels[key] ?? key)) },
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
      setCurrencyByUid({});
      setNotice("模型设置已保存。");
      onChanged();
    } catch (error) {
      setSaveError(message(error));
    } finally {
      setSaving(false);
    }
  };

  const test = async (model: ModelPoolEntry) => {
    if (testingUid) return;
    const op = newAiOperation();
    testOp.current = op;
    setTestingUid(model.uid);
    setTestResults((current) => {
      const next = { ...current };
      delete next[model.uid];
      return next;
    });
    try {
      const result = await api<ModelTestResult>("/models/test", {
        method: "POST",
        timeoutMs: 90000,
        signal: op.controller.signal,
        operation: op.operation,
        body: JSON.stringify({
          uid: model.copy_key_from_uid || model.uid, model_id: model.model_id, base_url: model.base_url, protocol: model.protocol,
          api_key_env: model.api_key_env, api_key: model.new_api_key || "",
          user_agent: model.user_agent || "",
        }),
      });
      setTestResults((current) => ({ ...current, [model.uid]: result }));
      if (result.ok) {
        const nextProto = result.protocol && result.protocol !== model.protocol ? result.protocol : undefined;
        const nextUa = result.user_agent && result.user_agent !== (model.user_agent || "") ? result.user_agent : undefined;
        if (nextProto || nextUa) {
          patch((current) => ({
            models: current.models.map((item) => item.uid === model.uid ? {
              ...item,
              ...(nextProto ? { protocol: nextProto } : {}),
              ...(nextUa ? { user_agent: nextUa } : {}),
            } : item),
          }));
        }
      }
    } catch (error) {
      if (!isStopped(op)) {
        setTestResults((current) => ({ ...current, [model.uid]: { ok: false, error: message(error) } }));
      }
    } finally {
      if (testOp.current === op) testOp.current = null;
      setTestingUid("");
      setUsageKey((value) => value + 1);
    }
  };

  const tabId = tab === "add" ? "pool" : tab;
  return (
    <>
      {!isRoutes && (
        <Tabs id="settings-models" className="workspace-tabs-line settings-section-tabs" label="模型与费用"
          active={tabId} items={modelSettingsTabs} onChange={onTabChange} />
      )}
      <div id="settings-models-panel" className="workspace-stack" role="tabpanel" aria-labelledby={!isRoutes ? `settings-models-${tabId}` : undefined}>
        {editsModels && !editor && (
          <div className="settings-panel">
            {loadError ? <div className="workspace-error" role="alert">
              {loadError}<button type="button" onClick={() => setReload((value) => value + 1)}>重试</button>
            </div> : <p className="workspace-note" role="status">正在加载模型设置…</p>}
          </div>
        )}
        {draft && isRoutes && (app ? (
          <ModelRoutes key={app} app={app} labels={labels} draft={draft}
            recommendations={editor?.saved.app_reasoning_recommendations} patch={patch} busy={saving} />
        ) : <div className="settings-panel"><Empty>当前没有可配置的应用路由。</Empty></div>)}
        {draft && !isRoutes && tab === "pool" && <>
          {draft.models.length >= 2 && onOpenRoutes && (
            <div className="settings-link-row">
              <span className="workspace-note">已接入 {draft.models.length} 个模型，如需为信息处理 / 精读 / 写作 / 睡梦分别指定模型：</span>
              <button type="button" className="workspace-text" onClick={() => onOpenRoutes()}>
                前往「高级 → 选择模型」
              </button>
            </div>
          )}
          <ModelInventory presets={editor?.saved.presets ?? []} draft={draft} patch={patch} busy={saving}
            add={() => { setReuseUid(""); onTabChange("add"); }}
            onDiscoverFrom={(uid) => { setReuseUid(uid); onTabChange("add"); }}
            testingUid={testingUid} results={testResults} test={(model) => { void test(model); }}
            stopTest={() => stopAiOperation(testOp.current)}
            focusModelKey={focusModelKey} onClearFocus={() => setFocusModelKey("")}
            currencyByUid={currencyByUid}
            onCurrencyChange={(uid, nextCur) => {
              const prevCur = currencyByUid[uid] ?? "CNY";
              if (prevCur === nextCur) return;
              setCurrencyByUid((current) => ({ ...current, [uid]: nextCur }));
              const existingDraft = draft.pricingValues[uid];
              if (existingDraft) {
                const ratio = nextCur === "USD" ? 1 / USD_TO_CNY : USD_TO_CNY;
                const converted: NumberDraft<PricingKey> = {};
                for (const { key } of pricingFields) {
                  const raw = (existingDraft[key] ?? "").trim();
                  if (!raw) {
                    if (existingDraft[key] !== undefined) converted[key] = "";
                    continue;
                  }
                  const num = Number(raw);
                  converted[key] = Number.isFinite(num) ? trimDecimal(num * ratio, 4) : raw;
                }
                patch((current) => ({ pricingValues: { ...current.pricingValues, [uid]: converted } }));
              }
            }} />
        </>}
        {editor && <ConnectModel active={!isRoutes && tab === "add"} presets={editor.saved.presets} models={editor.draft.models}
          initialReuseUid={reuseUid} onConsumedReuseUid={() => setReuseUid("")}
          busy={saving} back={() => { setReuseUid(""); onTabChange("pool"); }} onTested={() => setUsageKey((value) => value + 1)}
          onImport={(connection, ids) => {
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
              setCurrencyByUid({});
              setSaveError("");
              setNotice("");
            }} />
        )}
        {!isRoutes && tab === "usage" && <>
          {!editsModels && saveError && <p className="workspace-error" role="alert">{saveError}</p>}
          {budget && (
            <dl className="settings-budget" aria-label="今日使用量">
              {([["model", "模型调用"], ["search", "搜索"]] as const).map(([key, label]) => (
                <div key={key}>
                  <dt>{label}</dt>
                  <dd>{budget[key].used} <small> / {budget[key].cap}</small></dd>
                  <progress aria-label={label} value={budget[key].used} max={Math.max(1, budget[key].cap)} />
                </div>
              ))}
            </dl>
          )}
          <ModelTokenUsage
            refreshKey={usageKey}
            onOpenBudget={() => onTabChange("budget")}
            onOpenPool={() => onTabChange("pool")}
            onEditModelPricing={(modelId, protocol) => {
              setFocusModelKey(`${protocol}:${modelId}`);
              onTabChange("pool");
            }}
          />
        </>}
        {!isRoutes && tab === "budget" && <BudgetSettings onSaved={onChanged} />}
        {!isRoutes && tab === "search" && <SearchProviderSettings onSaved={onChanged} />}
      </div>
    </>
  );
}

function ModelRoutes({ app, labels, draft, recommendations, patch, busy }: {
  /** 初始选中的应用；之后在组件内切换，不再占用 URL。 */
  app: string;
  labels: Record<string, string>;
  draft: PoolDraft;
  recommendations: ModelPoolResponse["app_reasoning_recommendations"];
  patch: PatchPool;
  busy: boolean;
}) {
  const [selection, setSelection] = useState("");
  const [activeApp, setActiveApp] = useState(app);
  const { models, configs, routes } = draft;
  const currentApp = labels[activeApp] ? activeApp : app;
  const route = routes[currentApp] ?? [];
  const configured = route.flatMap((uid) => models.find((model) => model.uid === uid) ?? []);
  const available = models.filter((model) => model.enabled && !route.includes(model.uid));
  const picked = available.find((model) => model.uid === selection) ?? available[0];
  const fallback = defaultPoolModel(models, draft.activeUid);
  const usingDefault = !configured.some((model) => model.enabled);
  const config = configs[currentApp];
  const recommendation = recommendations?.[currentApp];
  const sleep = currentApp === "sleep";
  const parallelScreening = currentApp === "screening" && Number(draft.appValues[currentApp]?.workers ?? config?.workers) > 1;
  const common = appNumberFields(currentApp).filter(({ key }) => (
    sleep ? SLEEP_NUMBER_KEYS.has(key)
      : key === "max_output_tokens" || key === "timeout_seconds"
        || (currentApp === "screening" && screeningNumbers.has(key))
        || (currentApp === "reading" && key === "max_item_chars")
  ));
  const editConfig = (change: Partial<AppRouteConfig>) => patch((current) => ({
    configs: { ...current.configs, [currentApp]: { ...current.configs[currentApp], ...change } },
  }));
  const editNumber = (key: AppNumberKey, value: string) => patch((current) => ({
    appValues: { ...current.appValues, [currentApp]: { ...current.appValues[currentApp], [key]: value } },
  }));
  const setRoute = (uids: string[]) => patch((current) => {
    const next = { ...current.routes };
    if (uids.length) next[currentApp] = uids;
    else delete next[currentApp];
    return { routes: next };
  });

  return (
    <section className="settings-panel workspace-form">
      <header className="settings-block-heading">
        <div>
          <h2>选择模型</h2>
          <p className="workspace-note">为各业务场景指定模型与推理参数，未指定的场景自动跟随全局默认。</p>
        </div>
        <label>配置应用
          <select value={currentApp} onChange={(event) => setActiveApp(event.target.value)}>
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
            {configured.map((model, index) => {
              const isPrimaryBackup = !(parallelScreening || config?.strategy === "pool");
              const enabledRank = configured.slice(0, index).filter((m) => m.enabled).length;
              const roleLabel = !model.enabled ? "" : isPrimaryBackup ? (enabledRank === 0 ? "主" : `备${enabledRank}`) : `#${enabledRank + 1}`;
              const move = (from: number, to: number) => {
                if (to < 0 || to >= configured.length) return;
                const uids = configured.map((m) => m.uid);
                const [pickedUid] = uids.splice(from, 1);
                uids.splice(to, 0, pickedUid);
                setRoute(uids);
              };
              const label = modelChoiceLabel(model, models);
              return (
                <li key={model.uid}>
                  {roleLabel && <StatusPill tone={isPrimaryBackup && enabledRank === 0 ? "ok" : "neutral"}>{roleLabel}</StatusPill>}
                  <span>{label}{model.enabled ? "" : " · 已停用"}</span>
                  {configured.length > 1 && (
                    <>
                      <button type="button" disabled={busy || index === 0} title="上移（提高优先级）"
                        aria-label={`上移 ${label}`} onClick={() => move(index, index - 1)}>
                        <ArrowUp size={14} aria-hidden="true" />
                      </button>
                      <button type="button" disabled={busy || index === configured.length - 1} title="下移（降低优先级）"
                        aria-label={`下移 ${label}`} onClick={() => move(index, index + 1)}>
                        <ArrowDown size={14} aria-hidden="true" />
                      </button>
                    </>
                  )}
                  <button type="button" disabled={busy} aria-label={`从应用移除 ${label}`}
                    onClick={() => setRoute(route.filter((uid) => uid !== model.uid))}><X size={15} aria-hidden="true" /></button>
                </li>
              );
            })}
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
            <p className="workspace-note">多模型时按「调度策略」分配，单个模型失败自动切换。</p>
          )}
          {route.length > 0 && <div className="settings-link-row">
            <button type="button" className="workspace-text" disabled={busy}
              onClick={() => setRoute([])}>改用全局默认</button>
          </div>}
        </div>
        {config && (
          <div className="settings-route-fields">
            <h3>运行参数</h3>
            {recommendation && <div className="settings-link-row">
              <span className="workspace-note">
                {recommendation.reasoning_effort === "default" ? `推荐${thinkingLabels[recommendation.thinking]}`
                  : `推荐${effortLabels[recommendation.reasoning_effort]}档思考`}
              </span>
              <button type="button" className="workspace-text"
                disabled={busy || (config.thinking === recommendation.thinking && config.reasoning_effort === recommendation.reasoning_effort)}
                onClick={() => editConfig(recommendation)}>恢复思考默认</button>
            </div>}
            <div className="settings-fields">
              <label>调度策略
                <select value={parallelScreening ? "pool" : config.strategy} disabled={busy}
                  onChange={(event) => editConfig({ strategy: event.target.value as AppRouteConfig["strategy"] })}>
                  <option value="primary_backup" disabled={parallelScreening}>主备策略</option>
                  <option value="pool">模型池策略</option>
                </select>
                <small>{parallelScreening ? "并发处理使用模型池。改用主备前请将批次数设为 1。" : "主备按顺序切换，模型池按在途数与轮询顺序分流。"}</small>
              </label>
              <label>思考模式
                <select value={config.thinking} disabled={busy}
                  onChange={(event) => editConfig({ thinking: event.target.value as AppRouteConfig["thinking"] })}>
                  {Object.entries(thinkingLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
                {config.thinking === "off" && <small>强制思考的模型会按模型默认方式运行。</small>}
              </label>
              <NumberInputs fields={common} values={config} drafts={draft.appValues[currentApp]} disabled={busy} onChange={editNumber} />
            </div>
            <details className="settings-disclosure">
              <summary>高级参数 <ChevronDown size={16} aria-hidden="true" /></summary>
              <div className="settings-fields">
                {!sleep && <NumberInputs fields={appNumberFields(currentApp).filter(({ key }) => key === "retries")}
                  values={config} drafts={draft.appValues[currentApp]} disabled={busy} onChange={editNumber} />}
                <label>推理强度
                  <select value={config.reasoning_effort} disabled={busy || config.thinking === "off"}
                    onChange={(event) => editConfig({ reasoning_effort: event.target.value as AppRouteConfig["reasoning_effort"] })}>
                    {Object.entries(effortLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                  </select>
                  <small>可用档位由模型决定。</small>
                </label>
              </div>
            </details>
            {sleep && <p className="workspace-note">每个候选最多尝试一次。</p>}
          </div>
        )}
      </div>
    </section>
  );
}

function ModelInventory({
  presets,
  draft,
  patch,
  busy,
  add,
  onDiscoverFrom,
  testingUid,
  results,
  test,
  stopTest,
  focusModelKey,
  onClearFocus,
  currencyByUid,
  onCurrencyChange,
}: {
  presets: ProviderPreset[];
  draft: PoolDraft;
  patch: PatchPool;
  busy: boolean;
  add: () => void;
  onDiscoverFrom: (uid: string) => void;
  testingUid: string;
  results: Record<string, ModelTestResult>;
  test: (model: ModelPoolEntry) => void;
  stopTest: () => void;
  focusModelKey: string;
  onClearFocus: () => void;
  currencyByUid: Record<string, PricingCurrency>;
  onCurrencyChange: (uid: string, currency: PricingCurrency) => void;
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
          {models.length > 0 && <p className="workspace-note">已启用 {enabled.length} / {models.length} 个模型 · 展开卡片可改名称、限额与计费单价</p>}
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
            const cur = currencyByUid[model.uid] ?? "CNY";
            const summaryPrice = modelSummaryPriceText(model);
            const offer = modelOffer(model, presets);
            const isFocused = Boolean(
              focusModelKey &&
              (focusModelKey === `${model.protocol}:${model.model_id}` || focusModelKey === model.model_id),
            );
            const pricingSrc: NonNullable<ModelPricing["source"]> =
              model.pricing || draft.pricingValues[model.uid]
                ? "custom"
                : (model.resolved_pricing?.source ?? "unpriced");
            const canFillRef = Boolean(
              model.resolved_pricing &&
              model.resolved_pricing.source === "builtin" &&
              !model.pricing &&
              !draft.pricingValues[model.uid],
            );
            return (
              <details
                key={model.uid}
                open={isFocused || undefined}
                className={`settings-disclosure settings-model-entry${isFocused ? " is-focused" : ""}`}
              >
                <summary onClick={() => { if (isFocused) onClearFocus(); }}>
                  <strong>{title}</strong>
                  <span className="settings-model-status">
                    <label className={`settings-check settings-model-toggle${model.enabled ? "" : " is-off"}`}
                      title={model.enabled ? "已启用，点击即停用" : "已停用，点击即启用"}>
                      <input type="checkbox" checked={model.enabled} disabled={busy}
                        onChange={(event) => editModel(model.uid, { enabled: event.target.checked })} />
                      {model.enabled ? "已启用" : "已停用"}
                    </label>
                    <label className={`settings-check settings-model-toggle${model.is_private_boundary ? "" : " is-off"}`}
                      title={model.is_private_boundary
                        ? "已允许该模型处理本地私有资料，点击关闭"
                        : "仅允许处理公开内容，点击开启「允许处理本地私有资料」"}>
                      <input type="checkbox" checked={model.is_private_boundary} disabled={busy}
                        onChange={(event) => editModel(model.uid, { is_private_boundary: event.target.checked })} />
                      {model.is_private_boundary ? "可处理私有" : "仅公开"}
                    </label>
                    {offer && <StatusPill>{offer.offer_label}</StatusPill>}
                    {(!offer || summaryPrice.tone !== "unpriced") && (
                      <span className={`model-price-pill tone-${summaryPrice.tone}`} title={summaryPrice.title}>
                        {summaryPrice.text}
                      </span>
                    )}
                    {defaultModel?.uid === model.uid && <StatusPill tone="ok">全局默认</StatusPill>}
                    {result && <StatusPill tone={result.ok ? "ok" : "danger"}>
                      {result.ok ? `连通 ${result.latency_ms ?? 0}ms` : "未连通"}
                    </StatusPill>}
                    <button type="button" className="workspace-text settings-remove settings-model-remove" disabled={busy}
                      title="从模型池移除（保存后生效）" onClick={() => removeModel(model.uid)}>移除</button>
                    <AiStopButton className="workspace-text settings-model-test" busy={testingUid === model.uid}
                      busyLabel="测试中…" onStop={stopTest}
                      onClick={() => { void test(model); }}
                      disabled={busy || Boolean(testingUid && testingUid !== model.uid)}
                      title="发送一条 50 字自我介绍，验证连通与输出">
                      测试
                    </AiStopButton>
                    <ChevronDown size={16} aria-hidden="true" />
                  </span>
                </summary>
                <div className="workspace-form settings-model-detail">
                  <p className="workspace-note">{model.model_id} · {model.protocol} · {modelKeyStatusLabel(model)}</p>
                  <div className="settings-link-row">
                    <span className="workspace-note">{model.base_url}</span>
                    <button type="button" className="workspace-text" disabled={busy}
                      onClick={() => onDiscoverFrom(model.uid)}>
                      发现同源模型
                    </button>
                  </div>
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
                  <div className="model-pricing-card">
                    <div className="model-pricing-head">
                      <div className="model-pricing-title">
                        <strong>计费单价</strong>
                        <span className={`model-price-pill tone-${pricingSrc === "custom" ? "custom" : pricingSrc === "local_free" ? "free" : pricingSrc === "unpriced" ? "unpriced" : "builtin"}`}>
                          {pricingSourceLabel[pricingSrc]}
                        </span>
                      </div>
                      <div className="model-pricing-actions">
                        <div className="pricing-currency-toggle" role="group" aria-label="输入币种">
                          <button type="button" aria-pressed={cur === "CNY"} disabled={busy}
                            onClick={() => onCurrencyChange(model.uid, "CNY")}>¥ 人民币</button>
                          <button type="button" aria-pressed={cur === "USD"} disabled={busy}
                            onClick={() => onCurrencyChange(model.uid, "USD")}>$ 美元</button>
                        </div>
                        {canFillRef && (
                          <button
                            type="button"
                            className="workspace-text"
                            disabled={busy}
                            onClick={() => {
                              const ref = model.resolved_pricing;
                              if (!ref) return;
                              patch((current) => ({
                                pricingValues: {
                                  ...current.pricingValues,
                                  [model.uid]: {
                                    input_per_1m: trimDecimal(convertPriceValue(ref.input_per_1m, cur), 4),
                                    cache_read_per_1m: trimDecimal(convertPriceValue(ref.cache_read_per_1m, cur), 4),
                                    cache_write_per_1m: trimDecimal(convertPriceValue(ref.cache_write_per_1m, cur), 4),
                                    output_per_1m: trimDecimal(convertPriceValue(ref.output_per_1m, cur), 4),
                                  },
                                },
                              }));
                            }}
                          >
                            填入参考价
                          </button>
                        )}
                        {(model.pricing || draft.pricingValues[model.uid]) && (
                          <button
                            type="button"
                            className="workspace-text"
                            disabled={busy}
                            onClick={() => patch((current) => {
                              const nextPricingValues = { ...current.pricingValues };
                              delete nextPricingValues[model.uid];
                              return {
                                models: current.models.map((item) => item.uid === model.uid ? { ...item, pricing: null } : item),
                                pricingValues: nextPricingValues,
                              };
                            })}
                          >
                            恢复参考价
                          </button>
                        )}
                      </div>
                    </div>
                    <div className="settings-fields model-pricing-grid">
                      {pricingFields.map(({ key, label }) => {
                        const draftVal = draft.pricingValues[model.uid]?.[key];
                        const savedVal = model.pricing
                          ? trimDecimal(convertPriceValue(model.pricing[key], cur), 4)
                          : "";
                        const refVal = model.resolved_pricing?.[key];
                        const refText = refVal !== undefined
                          ? trimDecimal(convertPriceValue(refVal, cur), 4)
                          : "";
                        const unitPrefix = cur === "USD" ? "$" : "¥";
                        const placeholder = model.protocol === "ollama"
                          ? "本机免费 0"
                          : refVal !== undefined && model.resolved_pricing?.source !== "unpriced"
                            ? `参考 ${unitPrefix}${refText}`
                            : "未定价";
                        return (
                          <label key={key}>
                            {label} ({unitPrefix}/1M)
                            <input
                              type="text"
                              inputMode="decimal"
                              disabled={busy}
                              placeholder={placeholder}
                              value={draftVal ?? savedVal}
                              onChange={(event) => patch((current) => ({
                                pricingValues: {
                                  ...current.pricingValues,
                                  [model.uid]: { ...current.pricingValues[model.uid], [key]: event.target.value },
                                },
                              }))}
                            />
                          </label>
                        );
                      })}
                    </div>
                    <p className="workspace-note">
                      {cur === "USD"
                        ? `当前按美元输入（保存时自动按 1 USD = ¥${USD_TO_CNY} 折算为人民币存储；留空则使用内置参考价）。`
                        : "单位：人民币元 / 百万 Token（厂商调价时填写并保存即覆盖内置参考价；留空则跟随内置参考价）。"}
                    </p>
                  </div>
                  {result && <ProbeResult result={result} />}
                </div>
              </details>
            );
          })}
        </div>
      </>}
    </section>
  );
}

/** 模型探活结果卡：连通显示延迟与回复摘录，失败显示原因。 */
function ProbeResult({ result }: { result: ModelTestResult }) {
  return (
    <div className={`settings-test-result${result.ok ? " is-ok" : " is-fail"}`} role="status">
      <strong>{result.ok ? `连通正常 · ${result.latency_ms ?? 0} 毫秒` : "连接失败"}</strong>
      {result.ok
        ? (result.reply_preview ? <p className="settings-test-reply">{result.reply_preview}</p> : null)
        : <p>{result.error || "请检查地址、模型 ID 和密钥。"}</p>}
    </div>
  );
}

function ConnectModel({ active, presets, models, initialReuseUid, onConsumedReuseUid, busy, back, onTested, onImport }: {
  active: boolean;
  presets: ProviderPreset[];
  models: ModelPoolEntry[];
  initialReuseUid: string;
  onConsumedReuseUid: () => void;
  busy: boolean;
  back: () => void;
  /** 测试会真实调用一次模型并记账，结束后让父级刷新用量。 */
  onTested: () => void;
  onImport: (connection: ReturnType<typeof modelConnection>, ids: string[]) => void;
}) {
  const [preset, setPreset] = useState("");
  const [reuseUid, setReuseUid] = useState("");
  const [provider, setProvider] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [protocol, setProtocol] = useState<ProviderPreset["protocol"] | "">("");
  const [userAgent, setUserAgent] = useState("");
  const [key, setKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [modelId, setModelId] = useState("");
  const [discovered, setDiscovered] = useState<{ models: string[]; protocol?: ProviderPreset["protocol"]; user_agent?: string } | null>(null);
  const [filter, setFilter] = useState("");
  const [discoveryKeyword, setDiscoveryKeyword] = useState("");
  const [modelFilter, setModelFilter] = useState<OpenRouterModelFilter>("free");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [probeResults, setProbeResults] = useState<Record<string, ModelTestResult>>({});
  const [probeTarget, setProbeTarget] = useState("");
  const testOp = useRef<AiOperation | null>(null);

  const pickExisting = (uid: string) => {
    const source = models.find((item) => item.uid === uid);
    if (!source) return;
    setPreset("");
    setReuseUid(source.copy_key_from_uid || source.uid);
    setProvider(source.provider);
    setProtocol(source.protocol);
    setBaseUrl(source.base_url);
    setUserAgent(source.user_agent ?? "");
    setModelId("");
    setModelFilter("free");
    setKey(source.api_key_env ? `$${source.api_key_env}` : (source.new_api_key ?? ""));
    setDiscovered(null);
    setProbeResults({});
    setError("");
  };

  useEffect(() => {
    if (!active || !initialReuseUid) return;
    pickExisting(initialReuseUid);
    onConsumedReuseUid();
  }, [active, initialReuseUid]);

  if (!active) return null;
  const disabled = busy || loading;
  const reuseSource = reuseUid ? models.find((item) => item.uid === reuseUid) : undefined;
  const endpointSig = (item: ModelPoolEntry) => {
    const credKey = item.api_key_env
      ? `env:${item.api_key_env}`
      : item.new_api_key
        ? `raw:${item.new_api_key}`
        : `saved:${item.copy_key_from_uid || item.api_key_masked || item.uid}`;
    return `${item.provider}|${item.protocol}|${item.base_url}|${item.user_agent || ""}|${credKey}`;
  };
  const reusableEndpoints = models.filter((item, idx, arr) =>
    item.uid === reuseUid || arr.findIndex((other) => endpointSig(other) === endpointSig(item)) === idx,
  );
  const normalizedBaseUrl = baseUrl.trim().replace(/\/+$/, "");
  const effectiveReuseUid = (
    !key.trim() &&
    reuseSource &&
    !reuseSource.new_api_key &&
    !reuseSource.api_key_env &&
    reuseSource.base_url.trim().replace(/\/+$/, "") === normalizedBaseUrl
  ) ? reuseSource.uid : "";
  const connection = modelConnection(
    provider,
    protocol || discovered?.protocol || "",
    baseUrl,
    key,
    userAgent || discovered?.user_agent || "",
    effectiveReuseUid ? { uid: effectiveReuseUid, api_key_masked: reuseSource?.api_key_masked } : undefined,
  );
  const openRouter = isOpenRouterEndpoint(connection.base_url);
  const freeDiscovery = openRouter && modelFilter === "free";
  const chosenPreset = presets.find((item) =>
    item.id === preset && item.base_url === connection.base_url && item.protocol === connection.protocol,
  );
  const defaultModelId = chosenPreset?.default_model_id;
  const hasCredential = Boolean(connection.api_key || connection.api_key_env || effectiveReuseUid || connection.protocol === "ollama");
  const visible = filterDiscoveredModels(discovered?.models ?? [], filter);
  // 对「即将加入的那个模型」做 50 字自我介绍探活，结果按模型 ID 记录：
  // 预设默认模型、手填 ID、发现结果里的每个模型都各自可测。
  const probe = async (target: string) => {
    if (!target || !connection.base_url || probeTarget) return;
    const op = newAiOperation();
    testOp.current = op;
    setProbeTarget(target);
    setProbeResults((current) => {
      const next = { ...current };
      delete next[target];
      return next;
    });
    try {
      const result = await api<ModelTestResult>("/models/test", {
        method: "POST",
        timeoutMs: 90000,
        signal: op.controller.signal,
        operation: op.operation,
        body: JSON.stringify({
          model_id: target, base_url: connection.base_url, protocol: connection.protocol,
          api_key_env: connection.api_key_env, api_key: connection.api_key || "",
          existing_uid: effectiveReuseUid || undefined,
          user_agent: connection.user_agent || "",
        }),
      });
      setProbeResults((current) => ({ ...current, [target]: result }));
      if (result.ok) onTested();
    } catch (reason) {
      if (!isStopped(op)) {
        setProbeResults((current) => ({ ...current, [target]: { ok: false, error: message(reason) } }));
      }
    } finally {
      if (testOp.current === op) testOp.current = null;
      setProbeTarget("");
    }
  };
  const stopProbe = () => stopAiOperation(testOp.current);
  const discover = async () => {
    setLoading(true);
    setError("");
    try {
      const result = await api<{ ok?: boolean; models: string[]; protocol?: ProviderPreset["protocol"]; user_agent?: string; error?: string }>("/models/discover", {
        method: "POST",
        body: JSON.stringify({
          base_url: connection.base_url, protocol,
          api_key: connection.api_key, api_key_env: connection.api_key_env,
          existing_uid: effectiveReuseUid || undefined,
          user_agent: userAgent.trim(),
          model_filter: openRouter ? modelFilter : undefined,
          keyword: discoveryKeyword.trim(),
        }),
      });
      if (result.ok === false) {
        setDiscovered(null);
        setError(result.error || "探测可用模型失败");
        return;
      }
      setDiscovered({ models: result.models ?? [], protocol: result.protocol, user_agent: result.user_agent });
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
    setReuseUid("");
    setPreset(id);
    setProvider(chosen?.provider ?? "");
    setProtocol(chosen?.protocol ?? "");
    setBaseUrl(chosen?.base_url ?? "");
    setUserAgent(chosen?.default_user_agent ?? "");
    setModelId(chosen?.default_model_id ?? "");
    setModelFilter("free");
    setKey("");
    setDiscovered(null);
    setProbeResults({});
    setError("");
  };

  return (
    <section className="settings-panel settings-connect workspace-form">
      <header className="settings-block-heading">
        <h2>接入模型</h2>
        <button type="button" className="workspace-text" onClick={back}><ArrowLeft size={15} aria-hidden="true" /> 模型池</button>
      </header>
      {(presets.length > 0 || reusableEndpoints.length > 0) && <label>服务商 / 复用已配置连接
        <select
          value={reuseUid ? `reuse:${reuseUid}` : preset}
          disabled={disabled}
          onChange={(event) => {
            const val = event.target.value;
            if (val.startsWith("reuse:")) {
              pickExisting(val.slice(6));
            } else {
              pickPreset(val);
            }
          }}
        >
          <option value="">自定义服务</option>
          {reusableEndpoints.length > 0 && (
            <optgroup label="复用已配置模型连接（免填 API Key）">
              {reusableEndpoints.map((item) => (
                <option key={item.uid} value={`reuse:${item.uid}`}>
                  {modelChoiceLabel(item, models)} · {item.base_url}{item.api_key_masked ? ` (${item.api_key_masked})` : ""}
                </option>
              ))}
            </optgroup>
          )}
          {presets.length > 0 && (
            <optgroup label="新增服务商预设">
              {presets.map((item) => <option key={item.id} value={item.id}>{item.name}{item.offer_label ? ` · ${item.offer_label}` : ""}</option>)}
            </optgroup>
          )}
        </select>
      </label>}
      <div className="settings-fields">
        <label>服务地址
          <input value={baseUrl} disabled={disabled} placeholder="https://…" autoComplete="url"
            onChange={(event) => {
              const nextUrl = event.target.value;
              setBaseUrl(nextUrl);
              if (reuseSource && reuseSource.base_url.trim().replace(/\/+$/, "") !== nextUrl.trim().replace(/\/+$/, "")) {
                setReuseUid("");
              }
              setDiscovered(null);
              setProbeResults({});
            }} />
        </label>
        <label>API Key
          <span className="model-keybox">
            <input type={showKey ? "text" : "password"} value={key} disabled={disabled}
              autoComplete="off"
              placeholder={effectiveReuseUid ? "已复用已保存密钥（留空即沿用，输入则覆盖）" : "输入密钥或 $环境变量名"}
              onChange={(event) => { setKey(event.target.value); setDiscovered(null); setProbeResults({}); }} />
            <button type="button" className="workspace-btn" onClick={() => setShowKey((value) => !value)}>{showKey ? "隐藏" : "显示"}</button>
          </span>
        </label>
      </div>
      {defaultModelId && (
        <div className="workspace-form">
          {chosenPreset?.offer_url && <p className="workspace-note">
            填写 API Key 后可直接加入模型。额度与有效期见 <a href={chosenPreset.offer_url} target="_blank" rel="noreferrer">官方套餐</a>。
          </p>}
          <div className="settings-link-row">
            <AiStopButton className="workspace-btn" busy={probeTarget === defaultModelId} busyLabel="测试中…"
              onStop={stopProbe} onClick={() => { void probe(defaultModelId); }}
              disabled={disabled || !hasCredential}
              title={`向 ${defaultModelId} 发送一条 50 字自我介绍`}>
              测试
            </AiStopButton>
            <button type="button" className="workspace-btn" disabled={disabled || !hasCredential}
              onClick={() => onImport(connection, [defaultModelId])}>加入 {defaultModelId}</button>
          </div>
          {probeResults[defaultModelId] && <ProbeResult result={probeResults[defaultModelId]} />}
        </div>
      )}
      <details className="settings-disclosure">
        <summary>自定义连接 <ChevronDown size={16} aria-hidden="true" /></summary>
        <div className="workspace-form">
          <div className="settings-fields">
            <label>协议
              <select value={protocol} disabled={disabled} onChange={(event) => {
                setProtocol(event.target.value as typeof protocol);
                setDiscovered(null);
                setProbeResults({});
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
            <AiStopButton className="workspace-btn" busy={probeTarget === modelId.trim()} busyLabel="测试中…"
              onStop={stopProbe} onClick={() => { void probe(modelId.trim()); }}
              disabled={disabled || !modelId.trim() || !baseUrl.trim()}
              title={`向 ${modelId.trim() || "该模型"} 发送一条 50 字自我介绍`}>
              测试
            </AiStopButton>
            <button type="button" className="workspace-btn" disabled={disabled || !modelId.trim() || !baseUrl.trim()}
              onClick={() => { onImport(connection, [modelId.trim()]); setModelId(""); }}>加入模型池</button>
          </div>
          {Boolean(modelId.trim()) && probeResults[modelId.trim()] && <ProbeResult result={probeResults[modelId.trim()]} />}
        </div>
      </details>
      <div className="settings-fields">
        {openRouter && <label>发现范围
          <select value={modelFilter} disabled={disabled} onChange={(event) => {
            setModelFilter(event.target.value as OpenRouterModelFilter);
            setDiscovered(null);
          }}>
            {OPENROUTER_MODEL_FILTERS.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>}
        <label>模型关键词
          <input value={discoveryKeyword} disabled={disabled} placeholder="例如 nvidia"
            onChange={(event) => { setDiscoveryKeyword(event.target.value); setDiscovered(null); }} />
        </label>
      </div>
      <button type="button" className="workspace-btn" disabled={disabled || !baseUrl.trim()}
        onClick={() => { void discover(); }}>{loading ? "正在发现模型…" : freeDiscovery ? "发现免费模型" : "发现可用模型"}</button>
      {error && <p className="settings-savebar-error" role="alert">{error}</p>}
      {discovered && (
        <div className="model-discoverbox">
          {discovered.models.length > 0 ? <>
            <div className="settings-block-heading">
              <input value={filter} aria-label="在已发现的模型中筛选" placeholder="在结果中筛选，例如 ultra free"
                onChange={(event) => setFilter(event.target.value)} />
              <button type="button" className="workspace-btn" disabled={disabled || visible.length === 0}
                onClick={() => onImport(connection, visible)}>加入筛选结果</button>
            </div>
            <p className="workspace-note" role="status">显示 {visible.length} / {discovered.models.length} 个模型</p>
            {visible.length ? <div className="model-chiprow" style={{ maxHeight: "min(40vh, 24rem)", overflowY: "auto", alignContent: "flex-start" }}>
              {visible.map((id) => {
                const imported = findPoolModel(models, connection, id)?.enabled;
                const pr = probeResults[id];
                const probing = probeTarget === id;
                return (
                  <span key={id} className="model-chip-pair">
                    <button type="button" className={imported ? "model-chip active" : "model-chip"}
                      disabled={disabled || imported} onClick={() => onImport(connection, [id])}>{imported ? "已加入 · " : "+ "}{id}</button>
                    <AiStopButton className={`model-chip-test${pr ? (pr.ok ? " is-ok" : " is-fail") : ""}`}
                      busy={probing} busyLabel="…" onStop={stopProbe}
                      onClick={() => { void probe(id); }}
                      disabled={disabled || (probeTarget !== "" && !probing)}
                      title={pr
                        ? (pr.ok ? `连通 · ${pr.latency_ms ?? 0} 毫秒${pr.reply_preview ? "：" + pr.reply_preview : ""}` : pr.error || "测试失败")
                        : `向 ${id} 发送一条 50 字自我介绍`}>
                      {pr ? (pr.ok ? "✓" : "✗") : "测"}
                    </AiStopButton>
                  </span>
                );
              })}
            </div> : <Empty>没有符合二次筛选条件的模型。</Empty>}
          </> : <Empty>没有符合发现条件的模型。</Empty>}
        </div>
      )}
    </section>
  );
}
