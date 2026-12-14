import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { ArrowRight, CheckCircle2, Clock3, Cpu, Rss } from "lucide-react";
import { StopGlyph } from "./AiStopButton";
import type { DiscoveryDirection } from "./DiscoveryProfileEditor";
import { HelpView } from "./HelpView";
import { OnboardingChannels } from "./OnboardingChannels";
import { OnboardingWelcome } from "./OnboardingWelcome";
import { OnboardingIdentity } from "./OnboardingIdentity";
import type { RoleTemplate } from "./onboardingRoles";
import { OnboardingSourceProgress } from "./OnboardingSourceProgress";
import type { SourceStartup } from "./OnboardingSourceProgress";
import { OnboardingSources } from "./OnboardingSources";
import { api, itemStatusLabels, message, parseApiKey } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import {
  defaultPoolModel, filterDiscoveredModels, findPoolModel,
  importPoolModels, isOpenRouterEndpoint, modelChoiceLabel, modelConnection, modelOffer,
  modelKeyStatusLabel, OPENROUTER_MODEL_FILTERS,
} from "./modelPool";
import type { OpenRouterModelFilter } from "./modelPool";
import { settingsLocation } from "./routes";
import type {
  CatalogDomain,
  DiscoveryQuerySuggestion,
  ModelPoolEntry,
  ModelPoolResponse,
  ModelTestResult,
  Output,
  SourceSuggestion,
} from "./types";
import { MicaLogoMark } from "./ui";
import "./onboarding.css";

export type Persona = {
  description: string;
  occupation: string;
  goal: string;
  depth: "overview" | "practical" | "expert";
  languages: ("zh" | "en")[];
  domains: string[];
  task_title: string;
  task_question: string;
  private_constraints: string;
  calibration_context?: string;
  calibration_question?: string;
  calibration_answer?: string;
  output_kind: Output["kind"];
  discovery_directions?: DiscoveryDirection[];
};
export type ActiveProfile = {
  revision_id: string;
  configured_at: string;
  profile: Persona;
};
export type WorkspaceEntryState = {
  configuration: ActiveProfile;
  openProfile: (suggestion?: DiscoveryQuerySuggestion) => void;
  light: boolean;
  toggleTheme: () => void;
};
export type CandidateSource = SourceSuggestion;
type Snapshot = {
  draft: {
    revision_id: string;
    stage: "profile" | "materials" | "review";
    profile: Persona;
  } | null;
  active: ActiveProfile | null;
  existing_domains: string[];
  coverage: {
    domain: string;
    item_count: number;
    reviewed_count: number;
    samples: { id: string; title: string; filename: string; status: string }[];
  }[];
  existing_sources?: {
    id: string;
    title: string;
    url: string;
    domain: string;
    adapter: string;
    status: string;
  }[];
  recommended_sources?: CandidateSource[];
  interpret_meta?: { mode: string; model_uid?: string; reason?: string };
  suggest_meta?: {
    model_uid?: string;
    raw_count?: number;
    accepted_count?: number;
    verified_count?: number;
    dropped_unverified_count?: number;
  };
  skipped_sources?: { url: string; reason: string }[];
  source_startups?: SourceStartup[];
  collection_schedule?: { timezone: string; time: string };
  source_plan?: {
    preset_keywords: string[];
    exclude_keywords: string[];
    omitted_source_count: number;
    available_slots: number | null;
    candidate_limit: number;
    existing_count: number;
  };
};
const blank: Persona = {
  description: "",
  occupation: "",
  goal: "",
  depth: "practical",
  languages: ["zh", "en"],
  domains: [],
  task_title: "",
  task_question: "",
  private_constraints: "",
  output_kind: "creation_studio",
};
const steps = [
  { id: "model", label: "连接模型", title: "连接你的 AI 大脑", detail: "接入大模型开启智能提炼、伴读与手机自由对话；也可跳过，先以 0 Token 订阅公开资讯。" },
  { id: "identity", label: "身份与主题", title: "你最想持续追踪什么？", detail: "选一个角色范例或直接勾选关注领域，Mica 将据此为你定制专属信息源。" },
  { id: "sources", label: "精选信源", title: "挑选高质量信息源", detail: "支持探针预览内容样本，只保留真正值得每天关注的优质来源。" },
  { id: "receive", label: "确认启用", title: "核对并启动采集", detail: "确认主题与来源清单，试采通过后即刻为你沉淀每日情报与知识库。" },
  { id: "channels", label: "连接手机", title: "把 Mica 接到手机", detail: "支持飞书、企业微信、钉钉（推荐）与个人微信，手机扫码 10 秒接通早报、文件与 AI 对话。" },
] as const;
type Step = typeof steps[number]["id"];
const statuses: Record<string, string> = itemStatusLabels;

// op：可停止的 AI 调用（AI 提取 / AI 寻源）带上操作 id，用户点「停止」时后端在检查点中止。
async function llmPost<T>(path: string, body: unknown, op?: AiOperation): Promise<T> {
  const controller = op?.controller ?? new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 90000);
  try {
    const res = await fetch("/api/v1" + path, {
      method: "POST",
      credentials: "same-origin",
      signal: controller.signal,
      headers: { "Content-Type": "application/json", ...(op ? { "X-Mica-Operation": op.operation } : {}) },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => null);
    if (!res.ok || data?.ok === false) {
      throw new Error(data?.error || `请求失败 (${res.status})`);
    }
    return data as T;
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError" && !(op && isStopped(op))) {
      throw new Error("大模型响应超时，请重试或切换响应更快的模型");
    }
    throw e;
  } finally {
    window.clearTimeout(timer);
  }
}

export function WorkspaceEntry({
  children,
}: {
  children: (entry: WorkspaceEntryState) => ReactNode;
}) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  // 首屏状态都没读到时不能落到新手引导表单：老用户会误以为数据丢了
  const [bootFailed, setBootFailed] = useState(false);
  const WELCOME_STAGE_VERSION = "v0.2-crystal";
  const WELCOME_VER_KEY = "mica_welcome_stage_ver";
  const [helpOpen, setHelpOpen] = useState(() => window.location.hash.startsWith("#help"));
  const [welcomeHashOpen, setWelcomeHashOpen] = useState(() => window.location.hash === "#welcome");
  const [editing, setEditing] = useState(false);
  const [firstSetupFlow, setFirstSetupFlow] = useState(false);
  const [querySuggestion, setQuerySuggestion] = useState<DiscoveryQuerySuggestion>();
  const [step, setStep] = useState<Step>("model");
  // 全新初始化（无 active 且无 draft）仅由当前会话状态控制，删除 .data 后自动重现；
  // 老用户升级到新视觉里程碑时，自动展示一次「进入工作台」版欢迎序幕，之后不再打扰。
  const [welcomeDismissed, setWelcomeDismissed] = useState(false);
  const [upgradeWelcomeSeen, setUpgradeWelcomeSeen] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(WELCOME_VER_KEY) === WELCOME_STAGE_VERSION;
    } catch {
      return true;
    }
  });
  const markWelcomeStageSeen = () => {
    try {
      window.localStorage.setItem(WELCOME_VER_KEY, WELCOME_STAGE_VERSION);
    } catch {
      // ignore storage quota / privacy mode errors
    }
    setUpgradeWelcomeSeen(true);
  };
  const dismissWelcome = () => {
    markWelcomeStageSeen();
    setWelcomeDismissed(true);
  };
  const closeWelcomeHash = () => {
    markWelcomeStageSeen();
    setWelcomeDismissed(true);
    setWelcomeHashOpen(false);
    if (window.location.hash === "#welcome") {
      if (window.history.length > 1) {
        window.history.back();
      } else {
        window.location.hash = snapshot?.active ? "#discover/collected" : "";
      }
    }
  };
  const [profile, setProfile] = useState<Persona>(blank);
  const [candidateSources, setCandidateSources] = useState<CandidateSource[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [automaticCollection, setAutomaticCollection] = useState(true);
  const [autoScreening, setAutoScreening] = useState(false);
  const [collectionTime, setCollectionTime] = useState("01:30");
  const [collectionTimezone, setCollectionTimezone] = useState("");
  const [light, setLight] = useState(() => {
    try {
      // 默认浅色；显式选过深色（mica-theme=dark）才走深色。
      return localStorage.getItem("mica-theme") !== "dark";
    } catch {
      return true;
    }
  });

  // 「使用指南」在同窗口切换到 #help：门禁必须响应 hashchange，
  // 否则点击后组件不重渲染，用户会被留在引导页（App 的监听在这里没挂载）。
  useEffect(() => {
    const onHash = () => {
      setHelpOpen(window.location.hash.startsWith("#help"));
      setWelcomeHashOpen(window.location.hash === "#welcome");
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  // 可选的模型配置
  const [poolModels, setPoolModels] = useState<ModelPoolEntry[]>([]);
  const [activeModelUid, setActiveModelUid] = useState("");
  const [modelPool, setModelPool] = useState<ModelPoolResponse | null>(null);
  const [discProvider, setDiscProvider] = useState("bigmodel");
  const [discProtocol, setDiscProtocol] = useState<"" | "openai" | "anthropic" | "ollama">("");
  const [discBaseUrl, setDiscBaseUrl] = useState("https://open.bigmodel.cn/api/anthropic");
  const [discUserAgent, setDiscUserAgent] = useState("");
  const [discAutoUserAgent, setDiscAutoUserAgent] = useState("");
  const [discKeyInput, setDiscKeyInput] = useState("");
  const [discKeyword, setDiscKeyword] = useState("");
  const [discModelFilter, setDiscModelFilter] = useState<OpenRouterModelFilter>("free");
  const [discovered, setDiscovered] = useState<string[]>([]);
  const [discResultFilter, setDiscResultFilter] = useState("");
  const [discBusy, setDiscBusy] = useState(false);
  const [manualModelId, setManualModelId] = useState("");
  const [modelTestMsg, setModelTestMsg] = useState("");

  // 关注主题和待确认来源
  const [catalogDomains, setCatalogDomains] = useState<CatalogDomain[]>([]);
  const [catalogRoles, setCatalogRoles] = useState<RoleTemplate[]>([]);
  const [workspaceKeywords, setWorkspaceKeywords] = useState<string[]>([]);
  const [keywordOverride, setKeywordOverride] = useState<string[] | null>(null);
  const [suggestBusy, setSuggestBusy] = useState(false);
  // AI 提取 / AI 寻源的停止句柄；extracting 用来在页脚露出「停止」按钮（表单在忙碌时整体禁用）。
  const [extracting, setExtracting] = useState(false);
  const aiOp = useRef<AiOperation | null>(null);

  const toggleTheme = () => setLight((theme) => !theme);

  const adopt = useCallback(
    (data: Snapshot, opts?: { keepStep?: boolean; keepSourceChoices?: boolean }) => {
      setSnapshot(data);
      const p = data.draft?.profile ?? data.active?.profile ?? blank;
      setProfile(p);
      const planned = data.recommended_sources ?? [];
      setCandidateSources((current) => {
        if (!opts?.keepSourceChoices) return planned;
        const choices = new Map(planned.map((source) => [source.url, source]));
        for (const source of current) {
          if (!p.domains.includes(source.domain)) continue;
          const match = choices.get(source.url);
          if (match?.domain === source.domain) {
            const ruleKeys = Object.keys({ ...source.web_list, ...match.web_list });
            const sameParser = source.adapter === match.adapter
              && JSON.stringify(source.web_list, ruleKeys) === JSON.stringify(match.web_list, ruleKeys);
            choices.set(source.url, {
              ...match,
              selected: source.selected,
              keywords: source.keywords,
              probe: sameParser ? source.probe ?? match.probe : match.probe,
            });
          } else if (!match && (data.draft?.stage === "profile" ||
            (source.origin === "manual" && !source.id.startsWith("focus-")))) {
            choices.set(source.url, source);
          }
        }
        return [...choices.values()].slice(0, data.source_plan?.candidate_limit ?? 30);
      });
      if (!opts?.keepStep) {
        setStep(
          data.draft ? ({ profile: "identity", materials: "sources", review: "receive" } as const)[data.draft.stage]
            : data.active ? "identity" : "model",
        );
      }
    },
    [],
  );

  const loadEnvAndPool = useCallback(async () => {
    try {
      const [pool, catalog] = await Promise.allSettled([
        api<ModelPoolResponse>("/models/pool"),
        api<{ domains: CatalogDomain[]; roles?: RoleTemplate[] }>("/catalog/domains"),
      ]);
      if (pool.status === "fulfilled") {
        setModelPool(pool.value);
        setPoolModels(pool.value.models);
        setActiveModelUid(pool.value.active_model_uid);
      }
      if (catalog.status === "fulfilled") {
        setCatalogDomains(catalog.value.domains);
        if (Array.isArray(catalog.value.roles)) setCatalogRoles(catalog.value.roles);
      }
      if (pool.status === "rejected") setError(message(pool.reason));
      else if (catalog.status === "rejected") setError(message(catalog.reason));
    } catch (err) {
      setError(message(err));
    }
  }, []);

  const load = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      const [onb, prompts] = await Promise.all([
        api<Snapshot>("/onboarding"),
        api<{ value: { high_keywords: string[] } }>("/settings/prompts").catch(() => null),
        loadEnvAndPool(),
      ]);
      setWorkspaceKeywords(prompts?.value.high_keywords || []);
      setKeywordOverride(null);
      setCollectionTime(onb.collection_schedule?.time || "01:30");
      setCollectionTimezone(onb.collection_schedule?.timezone || "");
      adopt(onb);
      setBootFailed(false);
    } catch (e) {
      setError(message(e));
      setBootFailed(true);
    } finally {
      setBusy(false);
    }
  }, [adopt, loadEnvAndPool]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (editing || !snapshot?.active) window.scrollTo(0, 0);
  }, [editing, snapshot?.active?.revision_id, step]);

  useEffect(() => {
    document.body.classList.add("mica-workspace-body");
    document.body.classList.toggle("theme-light", light);
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute("content", light ? "#fafbf9" : "#121a17");
    try {
      localStorage.setItem("mica-theme", light ? "light" : "dark");
    } catch {
      // 页面仍使用所选主题。
    }
  }, [light]);

  const run = async (work: () => Promise<void>) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await work();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const enabledModels = (modelPool?.models ?? []).filter((model) => model.enabled && model.api_key_configured);
  const activeModel = defaultPoolModel(enabledModels, modelPool?.active_model_uid ?? "");
  const poolRevision = modelPool?.revision_id;
  const presets = modelPool?.presets ?? [];
  const modelEdited = Boolean(modelPool && (poolModels !== modelPool.models || activeModelUid !== modelPool.active_model_uid));
  const revision = snapshot?.draft?.revision_id ?? snapshot?.active?.revision_id ?? null;
  const selectedSources = candidateSources.filter((s) => s.selected);
  const sourcePlan = snapshot?.source_plan;
  const selectedKeywords = keywordOverride ?? (snapshot?.active ? workspaceKeywords : sourcePlan?.preset_keywords || []);
  const presetKeywords = [...new Set([...selectedKeywords, ...workspaceKeywords, ...(sourcePlan?.preset_keywords ?? [])])];
  const canSchedule = !snapshot?.active && selectedSources.length > 0;
  const exceedsCapacity = sourcePlan?.available_slots != null && selectedSources.length > sourcePlan.available_slots;

  const connection = modelConnection(discProvider, discProtocol, discBaseUrl, discKeyInput, discUserAgent || discAutoUserAgent);
  const openRouter = isOpenRouterEndpoint(connection.base_url);
  const freeDiscovery = openRouter && discModelFilter === "free";
  const visibleDiscovered = filterDiscoveredModels(discovered, discResultFilter);
  const connectionPreset = presets.find((p) => p.base_url === connection.base_url && p.protocol === connection.protocol);
  const addingPresetModel = connectionPreset?.default_model_id === manualModelId.trim();

  const discoverModels = async () => {
    if (!discBaseUrl.trim()) {
      setError("请填写模型服务 Base URL 或点击上方厂商预设。");
      return;
    }
    setDiscBusy(true);
    setError("");
    setNotice("");
    try {
      const k = parseApiKey(discKeyInput);
      const res = await api<{ ok: boolean; models: string[]; user_agent?: string; error?: string }>(
        "/models/discover",
        {
          method: "POST",
          body: JSON.stringify({
            base_url: discBaseUrl.trim(),
            protocol: discProtocol,
            api_key: k.api_key,
            api_key_env: k.api_key_env,
            user_agent: discUserAgent.trim(),
            model_filter: openRouter ? discModelFilter : undefined,
            keyword: discKeyword.trim(),
          }),
        },
      );
      if (!res.ok) {
        setError(res.error || "探测可用模型失败");
        setDiscovered([]);
        setDiscAutoUserAgent("");
        return;
      }
      setDiscAutoUserAgent(res.user_agent || "");
      const ids = res.models ?? [];
      setDiscovered(ids);
      setDiscResultFilter("");
      setNotice(ids.length ? "点击模型名称加入模型池。" : "没有符合发现条件的模型。");
    } catch (e) {
      setError(message(e));
    } finally {
      setDiscBusy(false);
    }
  };

  const addModelToPool = (modelId: string) => {
    if (!poolRevision) {
      setError("模型池尚未加载，请稍后再接入。");
      return;
    }
    const result = importPoolModels(poolModels, connection, [modelId]);
    if (!result.firstUid) return;
    setPoolModels(result.models);
    setActiveModelUid(result.firstUid);
  };

  const testActiveModel = async (m: ModelPoolEntry) => {
    setModelTestMsg("正在测试连通性...");
    setError("");
    try {
      const res = await api<ModelTestResult>("/models/test", {
        method: "POST",
        body: JSON.stringify({
          uid: m.uid,
          model_id: m.model_id,
          base_url: m.base_url,
          protocol: m.protocol,
          api_key_env: m.api_key_env,
          api_key: m.new_api_key || "",
          user_agent: m.user_agent || "",
        }),
      });
      if (res.ok) {
        const nextProto = res.protocol && res.protocol !== m.protocol ? res.protocol : undefined;
        const nextUa = res.user_agent && res.user_agent !== (m.user_agent || "") ? res.user_agent : undefined;
        if (nextProto || nextUa) {
          setPoolModels((current) => current.map((item) => item.uid === m.uid ? {
            ...item,
            ...(nextProto ? { protocol: nextProto } : {}),
            ...(nextUa ? { user_agent: nextUa } : {}),
          } : item));
        }
      }
      setModelTestMsg(
        res.ok
          ? `✓ 连通正常 (${res.latency_ms ?? 0}ms)：${res.reply_preview || "OK"}`
          : `✗ 测试失败：${res.error || "请检查配置"}`,
      );
    } catch (e) {
      setModelTestMsg("");
      setError(message(e));
    }
  };

  const saveModelPoolAndReturn = async () => {
    if (!modelEdited) {
      setStep("identity");
      return;
    }
    if (!poolRevision) {
      setError("模型池尚未加载，请重新进入配置。");
      return;
    }
    const res = await api<ModelPoolResponse>("/models/pool", {
      method: "PUT",
      body: JSON.stringify({
        models: poolModels,
        active_model_uid: defaultPoolModel(poolModels, activeModelUid)?.uid ?? "",
        revision_id: poolRevision,
      }),
    });
    setModelPool(res);
    setPoolModels(res.models);
    setActiveModelUid(res.active_model_uid);
    if (res.models.some((model) => model.enabled && model.api_key_configured)) {
      setNotice("模型配置已保存。");
      setStep("identity");
    } else {
      setNotice("模型池已保存。可补齐密钥后连接，或直接继续公开订阅。");
    }
  };

  const suggestSources = async () => {
    setSuggestBusy(true);
    setError("");
    setNotice("");
    const op = newAiOperation();
    aiOp.current = op;
    try {
      const data = await llmPost<Snapshot>("/onboarding/suggest-sources", {
        revision_id: revision,
        sources: candidateSources,
      }, op);
      adopt(data, { keepStep: true });
      const dropped = data.suggest_meta?.dropped_unverified_count ?? 0;
      const verified = data.suggest_meta?.verified_count ?? 0;
      setNotice(
        `AI 寻源完成：新增通过探针验真 ${verified} 个来源` +
          (dropped ? `（已自动剔除 ${dropped} 个失效或拦截链接）` : "") +
          `，当前候选共 ${data.recommended_sources?.length ?? 0} 个。`,
      );
    } catch (e) {
      // 用户点了停止：已验真的候选保留，只是不再继续找。
      if (isStopped(op)) setNotice("已停止 AI 寻源，已验真的候选来源已保留。");
      else setError(message(e));
    } finally {
      if (aiOp.current === op) aiOp.current = null;
      setSuggestBusy(false);
    }
  };

  const draftProfile = () => ({
    ...profile,
    discovery_directions: (profile.discovery_directions ?? []).filter(
      (direction) => direction.name.trim() && profile.domains.includes(direction.domain),
    ),
  });

  async function interpretProfile() {
    const op = newAiOperation();
    aiOp.current = op;
    setExtracting(true);
    try {
      const data = await llmPost<Snapshot>("/onboarding/interpret", {
        description: profile.description,
        calibration_context: profile.calibration_context || "",
        calibration_question: profile.calibration_question || "",
        calibration_answer: profile.calibration_answer || "",
        revision_id: revision,
        use_model: true,
        merge_suggested_domains: true,
        profile: draftProfile(),
      }, op);
      adopt(data, { keepSourceChoices: true });
      setNotice(data.interpret_meta?.mode === "llm"
        ? "已整理主题与研究方向，可以在下方核对并修改。"
        : data.interpret_meta?.reason || "草案已保存，可以手动调整主题。");
    } catch (e) {
      // 用户点了停止：主题与研究方向保持原样。
      if (isStopped(op)) {
        setNotice("已停止 AI 提取，主题与研究方向保持原样。");
        return;
      }
      throw e;
    } finally {
      if (aiOp.current === op) aiOp.current = null;
      setExtracting(false);
    }
  }

  const openCollected = () => {
    window.location.hash = "#discover/collected";
    setEditing(false);
  };

  const goToStep = (next: Step) => {
    setError("");
    setNotice("");
    setStep(next);
  };

  const submitStep: Record<Step, () => Promise<void>> = {
    model: saveModelPoolAndReturn,
    identity: async () => {
      adopt(await api<Snapshot>("/onboarding/draft", {
        method: "PUT",
        body: JSON.stringify({ profile: draftProfile(), revision_id: revision }),
      }), { keepSourceChoices: true });
    },
    sources: async () => {
      adopt(await api<Snapshot>("/onboarding/review", {
        method: "POST",
        body: JSON.stringify({ revision_id: revision, sources: candidateSources }),
      }));
    },
    receive: async () => {
      const wasActive = Boolean(snapshot?.active);
      const activated = await api<Snapshot>("/onboarding/activate", {
        method: "POST",
        body: JSON.stringify({
          revision_id: revision,
          start_sources: selectedSources.length > 0,
          ...(keywordOverride !== null || (!wasActive && selectedKeywords.length) ? { high_keywords: selectedKeywords } : {}),
          ...(!wasActive && sourcePlan?.exclude_keywords.length ? { exclude_keywords: sourcePlan.exclude_keywords } : {}),
          ...(!wasActive ? { local_collection_time: canSchedule && automaticCollection ? collectionTime : "" } : {}),
          ...(!wasActive ? { enable_auto_screening: Boolean(activeModel && autoScreening) } : {}),
        }),
      });
      adopt(activated, { keepStep: true });
      if (!wasActive) setFirstSetupFlow(true);
      if (activated.source_startups?.length || activated.skipped_sources?.length) {
        setEditing(true);
      } else if (!wasActive) {
        setEditing(true);
        goToStep("channels");
      } else {
        setEditing(false);
      }
    },
    channels: async () => {
      openCollected();
    },
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void run(submitStep[step]);
  };

  const importFile = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const upload = new FormData(form);
    const file = upload.get("file");
    if (!(file instanceof File) || !file.size) {
      setError("请选择需要导入的文件。");
      return;
    }
    if (!/\.(pdf|md|txt|rst|adoc|docx|html?)$/i.test(file.name)) {
      setError("请选择网页 HTML、Markdown、TXT、RST、AsciiDoc、PDF 或 Word .docx 文件。");
      return;
    }
    const binary = /\.(pdf|docx|html?)$/i.test(file.name);
    if (file.size > (binary ? 20 : 2) * 1024 * 1024) {
      setError(binary ? "网页、PDF 或 Word 文件不能超过 20 MiB。" : "UTF-8 文本不能超过 2 MiB。");
      return;
    }
    void run(async () => {
      await api("/library/import", { method: "POST", body: upload });
      form.reset();
      setNotice("文件已导入本机知识库。");
      const data = await api<Snapshot>("/onboarding");
      setSnapshot(data);
    });
  };

  // 「使用指南」在同窗口打开（/#help）。未激活画像时整个工作区被本组件的门禁挡住，
  // 这里放行 #help，直接渲染无 shell 的帮助页（零 API 调用）；返回引导由帮助页跳回 / 完成。
  // 已激活画像的用户（含在 #help 上刷新）不受影响：走下方 children，由 App 渲染壳内帮助页。
  if (welcomeHashOpen) {
    return (
      <OnboardingWelcome
        mode={snapshot?.active ? "preview" : "setup"}
        onStart={closeWelcomeHash}
      />
    );
  }

  if (helpOpen && !snapshot?.active) return <HelpView standalone />;

  if (!snapshot && bootFailed) {
    return (
      <div className="mica-onboarding">
        <main className="onb-main">
          <section className="onb-card" style={{ maxWidth: 560, margin: "12vh auto 0" }}>
            <div className="onb-error" role="alert">
              <strong>连接不上本地服务</strong>
              <p>{error}。你的数据仍在本地，服务恢复后重新连接即可。</p>
              <button type="button" disabled={busy} onClick={() => void load()}>
                重新连接
              </button>
            </div>
          </section>
        </main>
      </div>
    );
  }

  if (snapshot?.active && !editing && !upgradeWelcomeSeen && !helpOpen) {
    return <OnboardingWelcome mode="upgrade" onStart={markWelcomeStageSeen} />;
  }

  if (snapshot?.active && !editing)
    return (
      <>
        {children({
          configuration: snapshot.active,
          light,
          toggleTheme,
          openProfile: (suggestion) => {
            setQuerySuggestion(suggestion);
            setEditing(true);
            void load().then(() => {
              if (suggestion) setStep("identity");
            });
          },
        })}
      </>
    );

  const currentStep = steps.findIndex(({ id }) => id === step);
  const skipped = snapshot?.skipped_sources ?? [];
  const activatedWithSources = step === "receive" && Boolean(snapshot?.active && (snapshot.source_startups?.length || skipped.length));
  const submitLabel: Record<Step, string> = {
    model: modelEdited || !activeModel ? "保存模型并继续" : "继续填写画像",
    identity: "查看精选知识源",
    sources: "确认所选来源",
    receive: selectedSources.length ? "确认并试采所选来源" : "保存关注主题",
    channels: "进入工作台",
  };

  const showWelcome = Boolean(snapshot && !snapshot.active && !snapshot.draft && !welcomeDismissed);
  if (showWelcome) {
    return <OnboardingWelcome onStart={dismissWelcome} />;
  }

  return (
    <div className="mica-onboarding">
      <header className="onb-header">
        <a className="onb-brand" href="/" aria-label="Mica 首页">
          <MicaLogoMark size={26} />
          <span className="onb-brand-name">mica</span>
          <span className="onb-brand-sub">Personal AI Think Tank</span>
        </a>
        <div className="onb-header-tools">
          <a className="onb-guide-link" href="/#help">
            使用指南
          </a>
          <button type="button" onClick={toggleTheme}>
            {light ? "深色模式" : "浅色模式"}
          </button>
        </div>
      </header>
      <main className="onb-main">
        <div className="onb-intro">
          <div className="onb-intro-main">
            <h1>{activatedWithSources ? "关注主题已保存" : steps[currentStep].title}</h1>
            <p>{activatedWithSources ? "查看已确认来源的试采与启用进度。" : steps[currentStep].detail}</p>
          </div>
          <div className="onb-intro-brand" aria-hidden="true">
            <strong>让知识主动到来，让知识创造价值。</strong>
            <span>阅读即反馈 · 睡梦有增益 · 越用越好用</span>
          </div>
        </div>
        <ol className="onb-steps" aria-label="配置进度">
          {steps.map(({ id, label }, index) => {
            const canJumpBack = index < currentStep && !busy && !suggestBusy;
            return (
              <li key={id} aria-current={step === id ? "step" : undefined} data-complete={index < currentStep || undefined}>
                {canJumpBack ? (
                  <button type="button" className="onb-step-btn" onClick={() => goToStep(id)} title={`返回第 ${index + 1} 步：${label}`}>
                    <span>{index + 1}</span><strong>{label}</strong>
                  </button>
                ) : (
                  <>
                    <span>{index + 1}</span><strong>{label}</strong>
                  </>
                )}
              </li>
            );
          })}
        </ol>
        <section className="onb-card" aria-busy={busy || suggestBusy}>
          {error && (
            <div className="onb-error" role="alert">
              <strong>操作未完成</strong>
              <p>{error}</p>
              <button type="button" disabled={busy} onClick={() => void load()}>
                重新载入服务端状态
              </button>
            </div>
          )}
          {notice && (
            <p className="onb-notice" role="status">
              {notice}
            </p>
          )}
          {activatedWithSources && snapshot?.active ? (
            <OnboardingSourceProgress key={snapshot.active.revision_id}
              revision={snapshot.active.revision_id} initial={snapshot.source_startups ?? []} skipped={skipped}
              busy={busy}
              onRetryRegistration={() => void run(async () => {
                const result = await api<Snapshot>("/onboarding/activate", {
                  method: "POST",
                  body: JSON.stringify({ revision_id: snapshot.active?.revision_id }),
                });
                adopt(result, { keepStep: true });
                if (!result.skipped_sources?.length && !result.source_startups?.length) openCollected();
              })}
              onManage={() => {
                window.location.hash = settingsLocation("discovery", "sources");
                setEditing(false);
              }}
              onConnectMobile={firstSetupFlow ? () => goToStep("channels") : undefined}
              onDiscover={openCollected} />
          ) : step === "channels" ? (
            <OnboardingChannels onBack={() => goToStep("receive")} onEnterWorkspace={openCollected} />
          ) : !snapshot ? (
            <div className="onb-loading" role="status">
              {busy ? "正在读取本机配置…" : "尚未读取到配置，请重新载入。"}
            </div>
          ) : (
            <>
              {step === "sources" && (
                <OnboardingSources
                  domains={profile.domains}
                  sources={candidateSources}
                  onSourcesChange={setCandidateSources}
                  sourcePlan={sourcePlan}
                  busy={busy}
                  suggestBusy={suggestBusy}
                  hasEnabledModels={enabledModels.length > 0}
                  onSuggestSources={suggestSources}
                  onStopSuggest={() => stopAiOperation(aiOp.current)}
                  presetKeywords={presetKeywords}
                  selectedKeywords={selectedKeywords}
                  onKeywordsChange={(kws) => setKeywordOverride(kws)}
                  onImportFile={importFile}
                  onError={setError}
                  onNotice={setNotice}
                />
              )}

              <form onSubmit={submit} className="onb-fields">
                <fieldset disabled={busy || suggestBusy}>
                  {step === "model" && (
                    <div className="onb-step1-workbench">
                      <div className="onb-step1-main">
                        <div className="onb-model-modes">
                          <article>
                            <Cpu size={20} aria-hidden="true" />
                            <div><h2>连接大模型</h2><p>按需使用 AI 整理画像、探针寻源和 Mica 内置伴读。</p></div>
                          </article>
                          <article>
                            <Rss size={20} aria-hidden="true" />
                            <div><h2>公开订阅 · 0 模型 Token</h2><p>手动选择主题与来源，直接接收公开更新。</p></div>
                          </article>
                        </div>

                        <details className="onb-optional onb-step1-setup" open={activeModel ? undefined : true}>
                          <summary>{activeModel ? "调整模型连接" : "设置模型连接"}</summary>
                          <div className="onb-optional-content">
                            {presets.some((p) => p.base_url) && (
                              <div className="onb-chiprow">
                                <span className="onb-muted">厂商预设</span>
                                {presets.filter((p) => p.base_url).map((p) => (
                                  <button
                                    key={p.id}
                                    type="button"
                                    disabled={discBusy}
                                    className={discBaseUrl === p.base_url ? "onb-chip active" : "onb-chip"}
                                    onClick={() => {
                                      if (discProvider !== p.provider || discBaseUrl !== p.base_url) setDiscKeyInput("");
                                      setDiscProvider(p.provider);
                                      setDiscProtocol(p.protocol);
                                      setDiscBaseUrl(p.base_url);
                                      setManualModelId(p.default_model_id ?? "");
                                      setDiscUserAgent(p.default_user_agent ?? "");
                                      setDiscAutoUserAgent("");
                                      setDiscModelFilter("free");
                                      setDiscovered([]);
                                    }}
                                  >
                                    {p.name}{p.offer_label ? ` · ${p.offer_label}` : ""}
                                  </button>
                                ))}
                              </div>
                            )}

                            {connectionPreset?.offer_url && <p className="onb-muted">
                              填写 API Key 后可直接加入模型。额度与有效期见 <a href={connectionPreset.offer_url} target="_blank" rel="noreferrer">官方套餐</a>。
                            </p>}

                            <div className="onb-step1-conn-row">
                              <label>
                                模型服务 Base URL
                                <input
                                  value={discBaseUrl}
                                  disabled={discBusy}
                                  onChange={(e) => {
                                    setDiscBaseUrl(e.target.value);
                                    setDiscProvider("custom");
                                    setDiscProtocol("");
                                    setDiscUserAgent("");
                                    setDiscAutoUserAgent("");
                                    setDiscovered([]);
                                  }}
                                  placeholder="https://open.bigmodel.cn/api/anthropic 或 http://127.0.0.1:11434"
                                />
                              </label>
                              <label>
                                API Key
                                <input
                                  type="password"
                                  value={discKeyInput}
                                  disabled={discBusy}
                                  onChange={(e) => setDiscKeyInput(e.target.value)}
                                  placeholder="输入 API Key 或 $环境变量名"
                                />
                              </label>
                              <label>
                                协议
                                <select
                                  value={discProtocol}
                                  disabled={discBusy}
                                  onChange={(e) => {
                                    setDiscProtocol(e.target.value as typeof discProtocol);
                                    setDiscovered([]);
                                  }}
                                >
                                  <option value="">自动识别</option>
                                  <option value="openai">OpenAI 兼容</option>
                                  <option value="anthropic">Anthropic</option>
                                  <option value="ollama">本地 Ollama</option>
                                </select>
                              </label>
                            </div>

                            <div className="onb-grid">
                              {openRouter && <label>发现范围
                                <select value={discModelFilter} disabled={discBusy} onChange={(event) => {
                                  setDiscModelFilter(event.target.value as OpenRouterModelFilter);
                                  setDiscovered([]);
                                  setNotice("");
                                }}>
                                  {OPENROUTER_MODEL_FILTERS.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
                                </select>
                              </label>}
                              <label>模型关键词
                                <input value={discKeyword} disabled={discBusy} placeholder="例如 nvidia"
                                  onChange={(event) => { setDiscKeyword(event.target.value); setDiscovered([]); setNotice(""); }} />
                              </label>
                            </div>

                            <div className="onb-inlinebtns" style={{ marginBottom: 14 }}>
                              <button
                                type="button"
                                className="onb-primary"
                                disabled={discBusy}
                                onClick={() => void discoverModels()}
                              >
                                {discBusy ? "正在发现模型…" : freeDiscovery ? "发现免费模型" : "发现可用模型"}
                              </button>
                              <input
                                style={{ flex: 1, minWidth: 180 }}
                                value={manualModelId}
                                onChange={(e) => setManualModelId(e.target.value)}
                                placeholder="或直接输入模型 ID（如 glm-4-plus）"
                              />
                              <button
                                type="button"
                                disabled={addingPresetModel && !connection.api_key && !connection.api_key_env && connection.protocol !== "ollama"}
                                onClick={() => {
                                  if (!manualModelId.trim()) return;
                                  addModelToPool(manualModelId);
                                  setManualModelId("");
                                }}
                              >
                                加入模型池
                              </button>
                            </div>

                            {discovered.length > 0 && (
                              <>
                                <label>在结果中筛选
                                  <input value={discResultFilter} placeholder="例如 ultra free"
                                    onChange={(event) => setDiscResultFilter(event.target.value)} />
                                </label>
                                <p className="onb-muted" role="status">显示 {visibleDiscovered.length} / {discovered.length} 个模型</p>
                                {visibleDiscovered.length > 0 ? (
                                  <div className="onb-chiprow" style={{ maxHeight: "min(36vh, 20rem)", overflowY: "auto", alignContent: "flex-start" }}>
                                    {visibleDiscovered.map((id) => {
                                      const picked = Boolean(findPoolModel(poolModels, connection, id));
                                      return (
                                        <button
                                          key={id}
                                          type="button"
                                          className={picked ? "onb-chip active" : "onb-chip"}
                                          style={{ maxWidth: "100%", overflowWrap: "anywhere" }}
                                          onClick={() => addModelToPool(id)}
                                        >
                                          {picked ? "✓ " : "+ "}
                                          {id}
                                        </button>
                                      );
                                    })}
                                  </div>
                                ) : <p className="onb-muted">没有符合二次筛选条件的模型。</p>}
                              </>
                            )}
                          </div>
                        </details>
                      </div>

                      <aside className="onb-step1-rail" aria-label="已接入模型池">
                        <div className="onb-step1-pool-card">
                          <div className="onb-step1-pool-head">
                            <h3><Cpu size={16} aria-hidden="true" /> 已接入模型池</h3>
                            <span>{poolModels.length} 个模型</span>
                          </div>
                          {activeModel && (
                            <div className="onb-model-connected" role="status">
                              <CheckCircle2 size={16} aria-hidden="true" />
                              <strong>
                                默认：{modelChoiceLabel(activeModel, enabledModels)}
                              </strong>
                            </div>
                          )}
                          {poolModels.length > 0 ? (
                            <div className="onb-sourcelist onb-step1-pool-list">
                              {poolModels.map((m, idx) => (
                                <div key={m.uid} className="onb-sourceitem checked">
                                  <label className="onb-sourcecheck">
                                    <input
                                      type="radio"
                                      name="onbActiveModel"
                                      checked={activeModelUid === m.uid}
                                      onChange={() => setActiveModelUid(m.uid)}
                                    />
                                    <strong>{modelChoiceLabel(m, poolModels)}</strong>
                                    <span className="onb-muted">
                                      ({[m.protocol, modelKeyStatusLabel(m), modelOffer(m, presets)?.offer_label].filter(Boolean).join(" · ")})
                                    </span>
                                  </label>
                                  <div className="onb-inlinebtns">
                                    <button type="button" onClick={() => void testActiveModel(m)}>
                                      测试连通
                                    </button>
                                    <button
                                      type="button"
                                      onClick={() =>
                                        setPoolModels((prev) => prev.filter((_, i) => i !== idx))
                                      }
                                    >
                                      移除
                                    </button>
                                  </div>
                                </div>
                              ))}
                            </div>
                          ) : (
                            <p className="onb-muted onb-step1-pool-empty">
                              尚未加入模型。在左侧选择厂商预设并填写 API Key，或直接点击「暂不配置，直接选主题」以 0 Token 运行公开订阅。
                            </p>
                          )}
                          {modelTestMsg && <p className="onb-notice">{modelTestMsg}</p>}
                        </div>
                      </aside>
                    </div>
                  )}

                  {step === "identity" && (
                    <OnboardingIdentity profile={profile} onChange={setProfile} catalog={catalogDomains} roles={catalogRoles}
                      hasModel={Boolean(activeModel)} onConnectModel={() => goToStep("model")}
                      onExtract={() => void run(interpretProfile)} active={snapshot.active} querySuggestion={querySuggestion} />
                  )}

                  {step === "receive" && (
                    <div className="onb-step4-workbench">
                      <div className="onb-step4-main">
                        <dl className="onb-summary">
                          <div>
                            <dt>关注主题（{profile.domains.length}）</dt>
                            <dd>{profile.domains.join("、")}</dd>
                          </div>
                          <div>
                            <dt>订阅来源（{selectedSources.length}）</dt>
                            <dd>{selectedSources.length ? (
                              <ul className="onb-confirm-sources">
                                {selectedSources.map((source) => <li key={source.url}>{source.title}</li>)}
                              </ul>
                            ) : "暂未选择新来源，可在发现页添加。"}</dd>
                          </div>
                        </dl>

                        {snapshot.coverage.some((domain) => domain.item_count > 0) && (
                          <details className="onb-coverage onb-optional">
                            <summary>查看本机资料</summary>
                            {profile.domains.map((domain) => {
                              const coverage = snapshot.coverage.find((c) => c.domain === domain);
                              return (
                                <article key={domain}>
                                  <header>
                                    <strong>{domain}</strong>
                                    <span>
                                      {coverage?.item_count ?? 0} 份资料 ·{" "}
                                      {coverage?.reviewed_count ?? 0} 份摘录已核对
                                    </span>
                                  </header>
                                  {!coverage?.item_count && (
                                    <p>尚无本机资料，启用后可通过已配置知识源持续采集补全。</p>
                                  )}
                                  {coverage?.samples.map((sample) => (
                                    <p key={sample.id} className="onb-sample">
                                      <span>{sample.title || sample.filename}</span>
                                      <small>{statuses[sample.status] ?? sample.status}</small>
                                    </p>
                                  ))}
                                </article>
                              );
                            })}
                          </details>
                        )}
                      </div>

                      <aside className="onb-step4-rail" aria-label="自动采集与筛选设置">
                        {canSchedule && (
                          <div className="onb-schedule">
                            <Clock3 size={20} aria-hidden="true" />
                            <div>
                              <label className="onb-schedule-option">
                                <input type="checkbox" checked={automaticCollection}
                                  onChange={(event) => setAutomaticCollection(event.target.checked)} />
                                <strong>自动接收公开更新</strong>
                              </label>
                              {automaticCollection ? (
                                <>
                                  <label className="onb-schedule-time">
                                    每日采集时间
                                    <input type="time" required value={collectionTime}
                                      onChange={(event) => setCollectionTime(event.target.value)} />
                                    <small>{collectionTimezone || "工作区时区"}</small>
                                  </label>
                                  <p>每天从设定时间开始采集到期的已启用来源。</p>
                                </>
                              ) : <p>首次试采仍会运行。来源启用后可在发现中手动采集。</p>}
                              {activeModel ? (
                                <label className="onb-schedule-option">
                                  <input type="checkbox" checked={autoScreening}
                                    onChange={(event) => setAutoScreening(event.target.checked)} />
                                  <span>同时开启每日自动 AI 筛选（03:30，消耗已配置模型额度）</span>
                                </label>
                              ) : (
                                <p className="onb-muted">当前未配置可用模型：首次试采以 0 Token 运行，采集到的原文将在「今日 / 发现」等待配置模型后筛选。</p>
                              )}
                            </div>
                          </div>
                        )}
                        {!canSchedule && !snapshot?.active && !activeModel && (
                          <p className="onb-muted">当前未配置可用模型：首次试采以 0 Token 运行，采集到的原文将在「今日 / 发现」等待配置模型后筛选。</p>
                        )}
                        {selectedSources.length > 0 && (
                          <p className="onb-muted onb-step4-note">确认后在后台试采所选来源。获取到有效条目后自动启用。首次试采使用 0 模型 Token。</p>
                        )}
                        <p className="onb-step4-loop">
                          启用后持续自动演进：<strong>阅读即反馈 · 睡梦有增益 · 越用越好用</strong>
                        </p>
                      </aside>
                    </div>
                  )}

                  <div className="onb-actions">
                    {step === "model" && (!activeModel || modelEdited) && (
                      <button type="button" className="onb-skip-model" disabled={discBusy} onClick={() => goToStep("identity")}>
                        {activeModel ? "使用已保存模型继续" : "暂不配置，直接选主题"} <ArrowRight size={15} aria-hidden="true" />
                      </button>
                    )}
                    {currentStep > 0 && (
                      <button type="button" onClick={() => goToStep(steps[currentStep - 1].id)}>上一步</button>
                    )}
                    <button className="onb-primary" type="submit"
                      disabled={suggestBusy || (step === "model" && (discBusy || (!activeModel && (!poolRevision || !modelEdited)))) ||
                        (step === "identity" && !profile.domains.length) || (step === "sources" && exceedsCapacity)}>
                      {extracting ? "AI 提取中…（可在页脚停止）" : busy ? "正在保存…" : submitLabel[step]}
                      {!busy && <ArrowRight size={16} aria-hidden="true" />}
                    </button>
                  </div>
                </fieldset>
              </form>
            </>
          )}
        </section>
        <footer className="onb-footer">
          {/* 表单在 AI 提取期间整体禁用，「停止」放在表单外的页脚 */}
          {extracting && (
            <button type="button" onClick={() => stopAiOperation(aiOp.current)}>
              <StopGlyph size={13} /> 停止 AI 提取
            </button>
          )}
          {snapshot?.draft && <span>草案已保存在本机</span>}
          {snapshot?.active && (
            <button type="button" disabled={busy} onClick={() => setEditing(false)}>
              返回当前已生效配置
            </button>
          )}
        </footer>
      </main>
    </div>
  );
}
