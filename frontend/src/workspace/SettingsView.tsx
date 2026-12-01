import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ArrowLeft } from "lucide-react";
import { api, date, message, parseApiKey } from "./api";

type NotebookLMStep = {
  id: "install_cli" | "install_browser" | "login";
  title: string;
  cmd: string;
  done: boolean;
  note: string;
};

type NotebookLMConnection = {
  status: "ok" | "cli_missing" | "not_logged_in" | "timeout" | "error";
  cli_found: boolean;
  cli_path: string;
  cli_version: string;
  browser_ready: boolean;
  browser_hint: string;
  logged_in: boolean;
  account: string;
  cookie_expires_at: string;
  auth_source: string;
  profile: string;
  hint: string;
  steps: NotebookLMStep[];
};
import { CleanupPanel } from "./CleanupPanel";
import { DiscoverySettings } from "./DiscoverySettings";
import {
  findDuplicateModelAlias,
  findPoolModel,
  importPoolModels,
  modelChoiceLabel,
  modelConnection,
  modelKeyStatusLabel,
} from "./modelPool";
import { ModelTokenUsage } from "./ModelTokenUsage";
import { OutputLanguageSettings } from "./OutputLanguageSettings";
import { settingsTabs } from "./routes";
import { SearchProviderSettings } from "./SearchProviderSettings";
import { BudgetSettings } from "./BudgetSettings";
import { WorkerSettings } from "./WorkerSettings";
import type { DiscoverySettingsTab, SettingsTab } from "./routes";
import type {
  AppRouteConfig,
  DeliveryChannel,
  DomainPolicyConfig,
  DomainPromptsConfig,
  ModelPoolEntry,
  ModelPoolResponse,
  ModelTestResult,
  ProviderPreset,
} from "./types";
import { Empty, StatusPill, Tabs, WorkspacePageHeader } from "./ui";
import "./pages.css";

const modelTabs = [
  { id: "add", label: "接入模型" },
  { id: "pool", label: "模型池与路由" },
  { id: "usage", label: "消费统计" },
  { id: "budget", label: "每日预算" },
  { id: "search", label: "搜索服务" },
] as const;

const studioTabs = [
  { id: "ppt", label: "演讲 PPT" },
  { id: "wechat", label: "微信公众号" },
  { id: "profile", label: "创作画像" },
] as const;

const storageTabs = [
  { id: "cleanup", label: "清理" },
  { id: "backups", label: "备份" },
] as const;

const promptsTabs = [
  { id: "keywords", label: "关键词" },
  { id: "prompts", label: "提示词" },
  { id: "collect", label: "采集与降噪" },
  { id: "audit", label: "审计与文体" },
] as const;

const modelParameterFields = [
  { key: "max_output_tokens", label: "最大输出 Token", min: 256, max: 65536 },
  { key: "timeout_seconds", label: "请求超时（秒）", min: 5, max: 600 },
] as const;
type ModelParameter = (typeof modelParameterFields)[number]["key"];

const APP_ORDER = ["collection", "screening", "reading", "writing"] as const;
type AppRouteKey = (typeof APP_ORDER)[number];

const APP_ROUTE_META: Record<AppRouteKey, { label: string; hint: string }> = {
  collection: { label: "信息采集", hint: "AI 寻源推荐与知识源拓展（定时或手动推荐新来源）" },
  screening: { label: "信息处理", hint: "AI筛选与提炼、摘要提纯与信号聚簇（前置 0-Token 降噪后送模）" },
  reading: { label: "精读伴读", hint: "全屏双栏伴读、追问、资料简报与有据问答" },
  writing: { label: "工坊写作", hint: "多文档融合创作、专题深挖与认知画像提炼" },
};

const DEFAULT_APP_CONFIGS: Record<AppRouteKey, AppRouteConfig> = {
  collection: {
    thinking: "default",
    reasoning_effort: "default",
    retries: 1,
    max_output_tokens: 4096,
    timeout_seconds: 120,
    max_input_tokens: 32000,
    max_item_chars: 8000,
    workers: 1,
  },
  screening: {
    thinking: "off",
    reasoning_effort: "default",
    retries: 1,
    max_output_tokens: 8192,
    timeout_seconds: 120,
    max_input_tokens: 64000,
    max_item_chars: 4000,
    workers: 1,
  },
  reading: {
    thinking: "default",
    reasoning_effort: "default",
    retries: 1,
    max_output_tokens: 16000,
    timeout_seconds: 180,
    max_input_tokens: 64000,
    max_item_chars: 40000,
    workers: 1,
  },
  writing: {
    thinking: "default",
    reasoning_effort: "default",
    retries: 1,
    max_output_tokens: 16000,
    timeout_seconds: 180,
    max_input_tokens: 64000,
    max_item_chars: 24000,
    workers: 1,
  },
};

function mergeAppConfigs(raw?: Record<string, AppRouteConfig>): Record<AppRouteKey, AppRouteConfig> {
  return {
    collection: { ...DEFAULT_APP_CONFIGS.collection, ...(raw?.collection || {}) },
    screening: { ...DEFAULT_APP_CONFIGS.screening, ...(raw?.screening || {}) },
    reading: { ...DEFAULT_APP_CONFIGS.reading, ...(raw?.reading || {}) },
    writing: { ...DEFAULT_APP_CONFIGS.writing, ...(raw?.writing || {}) },
  };
}

const promptFields = [
  { key: "source_discovery", label: "来源推荐与搜索", hint: "决定要查找的权威来源类型和公开检索词风格。" },
  { key: "digest_filter", label: "AI筛选与提炼降噪口径", hint: "用于判断领域相关性和核心指标/证据提纯标准。" },
  { key: "deep_intel", label: "专题主动深挖", hint: "针对专题核心问题或待补证缺口追索增量证据的严苛口径。" },
  { key: "studio_coauthor", label: "创作台协作", hint: "用于多文档融合、讨论与改稿的人设和风格准则。" },
  { key: "audit_rubric", label: "成稿独立审计", hint: "用于隔离审计核对结论、适用条件和反例边界的准则。" },
  { key: "visual_director", label: "视觉结构诊断", hint: "决定配图诊断优先抽取哪类机理/流程/对比结构图。" },
] as const;

const DEFAULT_POLICY_STATE: DomainPolicyConfig = {
  positive_gate_mode: "broad_sources",
  broad_source_patterns: [],
  min_relevance: 3.0,
  min_depth: 2,
  dedup_threshold: 0.78,
  max_per_source_in_briefing: 3,
  drop_routine_signals: true,
  academic_engine: "auto",
  audit_pass_score: 8.0,
  audit_weights: { accuracy: 30, rigor: 25, depth: 25, clarity: 20 },
  doc_types: [
    { id: "tech_doc", label: "专业文档 / 报告", rubric: "侧重核心依据、参数/样本口径统一、边界条件与落地可执行性。" },
    { id: "architecture_rfc", label: "深度方案 / 规范 / 路径", rubric: "侧重关键权衡取舍、风险与边界/禁忌披露、验证标准与回退机制。" },
    { id: "paper_review", label: "文献 / 论文精读", rubric: "侧重用本领域专业语言直观讲透核心机制、前置假设、样本与实验局限。" },
    { id: "comparison", label: "多方案 / 路线对比", rubric: "侧重同一任务与测量口径下正面对比、量化指标对齐、代价与适用拐点。" },
    { id: "wechat_article", label: "深度长文 / 公众科普", rubric: "侧重首段直击核心问题、结构节奏清晰、专业严谨与可读性平衡。" },
  ],
};

const autonomyOptions = [
  { id: "auto_default", title: "默认自动演进", description: "根据采集与使用情况应用允许自动处理的配置变更。" },
  { id: "manual_strict", title: "严格手动", description: "由你确认配置变更。" },
] as const;

const mcpTools = [
  { id: "search_knowledge", label: "检索知识", field: "query", input: "检索词" },
  { id: "get_knowledge", label: "读取知识", field: "id", input: "知识条目 ID" },
  { id: "get_evidence", label: "读取证据", field: "evidence_id", input: "证据 ID" },
  { id: "list_changes", label: "列出变化", field: null, input: "" },
  { id: "get_domain_brief", label: "读取领域摘要", field: "domain", input: "领域名称" },
  { id: "verify_statement", label: "核对陈述", field: "statement", input: "待核对的陈述" },
] as const;

export function SettingsView({
  tab,
  discoveryTab,
  onTabChange,
  backHref,
  domains,
  onChanged,
  openTaste,
}: {
  tab: SettingsTab;
  discoveryTab: DiscoverySettingsTab;
  onTabChange: (tab: SettingsTab, discoveryTab?: DiscoverySettingsTab) => void;
  backHref?: string;
  domains: string[];
  onChanged: () => void;
  openTaste?: () => void;
}) {
  const [modelTab, setModelTab] = useState<(typeof modelTabs)[number]["id"]>("add");
  const [studioTab, setStudioTab] = useState<(typeof studioTabs)[number]["id"]>("ppt");
  const [promptsTab, setPromptsTab] = useState<(typeof promptsTabs)[number]["id"]>("keywords");
  const [storageTab, setStorageTab] = useState<(typeof storageTabs)[number]["id"]>("cleanup");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadedOtherTabs, setLoadedOtherTabs] = useState(false);

  // 多模型池与动态发现
  const [poolModels, setPoolModels] = useState<ModelPoolEntry[]>([]);
  const [poolParameters, setPoolParameters] = useState<Record<string, Partial<Record<ModelParameter, string>>>>({});
  const [activeModelUid, setActiveModelUid] = useState("");
  const [appRoutes, setAppRoutes] = useState<Record<string, string[]>>({});
  const [appConfigs, setAppConfigs] = useState<Record<AppRouteKey, AppRouteConfig>>(() =>
    mergeAppConfigs(),
  );
  const [routePickUid, setRoutePickUid] = useState<Record<string, string>>({});
  const [poolRevision, setPoolRevision] = useState("");
  const [presets, setPresets] = useState<ProviderPreset[]>([]);
  const [discProvider, setDiscProvider] = useState("bigmodel");
  const [discProtocol, setDiscProtocol] = useState<"" | "openai" | "anthropic" | "ollama">("");
  const [discBaseUrl, setDiscBaseUrl] = useState("https://open.bigmodel.cn/api/anthropic");
  const [discKeyInput, setDiscKeyInput] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [discovered, setDiscovered] = useState<string[]>([]);
  const [discFilter, setDiscFilter] = useState("");
  const [discBusy, setDiscBusy] = useState(false);
  const [manualModelId, setManualModelId] = useState("");
  const [testResults, setTestResults] = useState<Record<string, ModelTestResult>>({});
  const [testingUid, setTestingUid] = useState("");
  const [tokenUsageRefresh, setTokenUsageRefresh] = useState(0);

  // 领域提示词与搜索/降噪/审计全策略
  const [highKwText, setHighKwText] = useState("");
  const [excludeKwText, setExcludeKwText] = useState("");
  const [genDomains, setGenDomains] = useState<string[]>([]);
  const [domainPrompts, setDomainPrompts] = useState<DomainPromptsConfig["prompts"]>({
    source_discovery: "",
    digest_filter: "",
    deep_intel: "",
    studio_coauthor: "",
    audit_rubric: "",
    visual_director: "",
  });
  const [domainPolicy, setDomainPolicy] = useState<DomainPolicyConfig>(DEFAULT_POLICY_STATE);
  const [broadPatternsText, setBroadPatternsText] = useState("");
  const [promptsGenBusy, setPromptsGenBusy] = useState(false);
  const [budget, setBudget] = useState<{
    model: { used: number; cap: number };
    search: { used: number; cap: number };
    feed: { used: number; cap: number };
  } | null>(null);

  // 送达渠道与规则
  const [channels, setChannels] = useState<DeliveryChannel[]>([]);
  const [rules, setRules] = useState({
    t0_daily_cap: 2,
    t1_daily_cap: 5,
    quiet_start: "22:00",
    quiet_end: "08:00",
  });
  const [chName, setChName] = useState("");
  const [chAdapter, setChAdapter] = useState<DeliveryChannel["adapter"]>("webhook");
  const [chTemplate, setChTemplate] = useState<DeliveryChannel["template"]>("feishu");
  const [chUrl, setChUrl] = useState("");
  const [chSmtpHost, setChSmtpHost] = useState("");
  const [chSmtpTo, setChSmtpTo] = useState("");
  const [previewJson, setPreviewJson] = useState("");

  // 自治模式
  const [autonomyMode, setAutonomyMode] = useState<"auto_default" | "manual_strict">(
    "auto_default",
  );
  const [autoLogs, setAutoLogs] = useState<
    { id: string; summary: string; undone: boolean; created_at: string }[]
  >([]);

  // MCP
  const [mcpQuery, setMcpQuery] = useState("verify_statement");
  const [mcpArg, setMcpArg] = useState("");
  const [mcpResult, setMcpResult] = useState("");

  // 存储与 GC
  const [storage, setStorage] = useState<{
    object_count: number;
    orphan_count: number;
    physical_bytes: number;
    reclaimable_bytes: number;
    total_mb: number;
    soft_limit_mb: number;
    hard_limit_mb: number;
    quota_status: string;
  } | null>(null);
  const [gcPlan, setGcPlan] = useState<{
    id: string;
    candidate_count: number;
    reclaim_bytes: number;
    note: string;
  } | null>(null);
  const [backups, setBackups] = useState<{ name: string; size_bytes: number }[]>([]);
  // 创作台专属设置：演讲 PPT（NotebookLM）与微信公众号
  const [pptCfg, setPptCfg] = useState<{ enabled: boolean; format: string; style: string; prompt: string; auto_delete_notebook: boolean }>({ enabled: false, format: "pptx", style: "detailed", prompt: "", auto_delete_notebook: true });
  const [creatorProfile, setCreatorProfile] = useState<{ enabled: boolean; identity: string; voice: string; daily_ideas: { max_items: number } } | null>(null);
  const [pptCliOk, setPptCliOk] = useState(false);
  // NotebookLM 连接状态（独立于 loadAll，避免 CLI 检测拖慢整页）
  const [nbConn, setNbConn] = useState<NotebookLMConnection | null>(null);
  const [nbChecking, setNbChecking] = useState(false);
  const checkNotebookLM = () => {
    setNbChecking(true);
    api<NotebookLMConnection>("/settings/notebooklm/connection", { timeoutMs: 90000 })
      .then(setNbConn)
      .catch((e) => setNbConn({ status: "error", cli_found: false, cli_path: "", cli_version: "", browser_ready: false, browser_hint: "", logged_in: false, account: "", cookie_expires_at: "", auth_source: "", profile: "", hint: message(e), steps: [] }))
      .finally(() => setNbChecking(false));
  };
  const [studioBusy, setStudioBusy] = useState(false);
  const [backupBusy, setBackupBusy] = useState(false);
  const [wxCfg, setWxCfg] = useState<{ app_id: string; author: string; default_thumb_media_id: string; secret_configured?: boolean } | null>(null);
  const [wxSecretInput, setWxSecretInput] = useState("");

  const loadAll = () => {
    setError("");
    Promise.all([
      api<ModelPoolResponse>("/models/pool"),
      api<{ value: DomainPromptsConfig }>("/settings/prompts"),
      api<{ budget: NonNullable<typeof budget> }>("/usage"),
      api<{ channels: DeliveryChannel[] }>("/delivery/channels"),
      api<{ rules: typeof rules }>("/delivery/rules"),
      api<{ value: { mode: "auto_default" | "manual_strict" } }>("/autonomy"),
      api<{ logs: typeof autoLogs }>("/autonomy/logs"),
      api<NonNullable<typeof storage>>("/storage/usage"),
      api<{ ppt: typeof pptCfg; ppt_cli_available: boolean }>("/settings/studio-channels").catch(() => null),
      api<NonNullable<typeof wxCfg>>("/settings/wechat").catch(() => null),
      api<{ profile: NonNullable<typeof creatorProfile> }>("/creator/profile").catch(() => null),
      api<{ backups: typeof backups }>("/storage/backups"),
    ])
      .then(([mp, dp, u, ch, dr, au, al, st, sc, wx, cpr, bk]) => {
        setPoolModels(mp.models || []);
        setPoolParameters({});
        setActiveModelUid(mp.active_model_uid || mp.models?.[0]?.uid || "");
        setAppRoutes(mp.apps || {});
        setAppConfigs(mergeAppConfigs(mp.app_configs));
        setPoolRevision(mp.revision_id);
        setPresets(mp.presets || []);
        setHighKwText((dp.value.high_keywords || []).join("、"));
        setExcludeKwText((dp.value.exclude_keywords || []).join("、"));
        setGenDomains(dp.value.generated_for_domains || []);
        setDomainPrompts({
          source_discovery: dp.value.prompts.source_discovery || "",
          digest_filter: dp.value.prompts.digest_filter || "",
          deep_intel: dp.value.prompts.deep_intel || "",
          studio_coauthor: dp.value.prompts.studio_coauthor || "",
          audit_rubric: dp.value.prompts.audit_rubric || "",
          visual_director: dp.value.prompts.visual_director || "",
        });
        const pol = dp.value.policy || DEFAULT_POLICY_STATE;
        setDomainPolicy(pol);
        setBroadPatternsText((pol.broad_source_patterns || []).join("、"));
        setBudget(u.budget);
        setChannels(ch.channels);
        setRules(dr.rules);
        setAutonomyMode(au.value.mode);
        setAutoLogs(al.logs);
        setStorage(st);
        setBackups(bk.backups);
        if (sc) { setPptCfg({ ...sc.ppt }); setPptCliOk(Boolean(sc.ppt_cli_available)); }
        if (wx) setWxCfg(wx);
        if (cpr) setCreatorProfile(cpr.profile);
      })
      .catch((e) => setError(message(e)));
  };

  useEffect(() => {
    if (tab !== "discovery" && tab !== "language" && tab !== "workers" && !loadedOtherTabs) {
      setLoadedOtherTabs(true);
      loadAll();
    }
  }, [tab, loadedOtherTabs]);

  // 进入「创作台 → 演讲 PPT」时检测 NotebookLM 连接（独立请求，不阻塞其他设置加载）
  useEffect(() => {
    if (tab === "studio" && studioTab === "ppt" && nbConn === null && !nbChecking) checkNotebookLM();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, studioTab]);

  const connection = modelConnection(discProvider, discProtocol, discBaseUrl, discKeyInput);

  const pickPreset = (p: ProviderPreset) => {
    setDiscProvider(p.provider);
    setDiscProtocol(p.protocol);
    setDiscBaseUrl(p.base_url);
    if (p.protocol === "ollama") {
      setDiscKeyInput("");
    }
  };

  const runDiscover = async () => {
    if (!discBaseUrl.trim()) {
      setError("请先填写模型服务 Base URL 或点击上方厂商预设。");
      return;
    }
    setDiscBusy(true);
    setError("");
    setNotice("");
    try {
      const k = parseApiKey(discKeyInput);
      const res = await api<{
        ok: boolean;
        models: string[];
        protocol?: string;
        error?: string;
      }>("/models/discover", {
        method: "POST",
        body: JSON.stringify({
          base_url: discBaseUrl.trim(),
          protocol: discProtocol,
          api_key: k.api_key,
          api_key_env: k.api_key_env,
        }),
      });
      if (!res.ok) {
        setError(res.error || "模型列表探测失败");
        setDiscovered([]);
        return;
      }
      setDiscovered(res.models || []);
      setDiscFilter("");
      setNotice(`发现 ${res.models.length} 个可用模型（${res.protocol || discProtocol || "auto"}），点击下方模型芯片导入模型池。`);
    } catch (err) {
      setError(message(err));
    } finally {
      setDiscBusy(false);
    }
  };

  const importModels = (ids: string[]) => {
    if (!poolRevision) {
      setError("模型池尚未加载，请稍后再接入。");
      return 0;
    }
    setError("");
    const result = importPoolModels(poolModels, connection, ids);
    setPoolModels(result.models);
    if (!activeModelUid && result.firstUid) setActiveModelUid(result.firstUid);
    if (result.added > 0) {
      setNotice(`已加入 ${result.added} 个模型，请前往「模型池与路由」自定义别名并保存生效。`);
    }
    return result.added;
  };

  const importAllFiltered = () => {
    const items = discovered.filter(
      (id) => !discFilter.trim() || id.toLowerCase().includes(discFilter.trim().toLowerCase()),
    );
    if (!items.length) return;
    const added = importModels(items);
    setNotice(added ? `已加入 ${added} 个模型接入，请点击「保存模型池并生效」。` : "当前凭据的筛选结果已在模型池中。");
  };

  const testPoolModel = async (m: ModelPoolEntry) => {
    setTestingUid(m.uid);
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
        }),
      });
      setTestResults((prev) => ({ ...prev, [m.uid]: res }));
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        [m.uid]: { ok: false, error: message(err) },
      }));
    } finally {
      setTestingUid("");
      setTokenUsageRefresh((value) => value + 1);
    }
  };

  const saveModelPool = async () => {
    if (!poolRevision) return;
    setBusy(true);
    setError("");
    try {
      const models = poolModels.map((model) => {
        const next = { ...model };
        for (const { key, label, min, max } of modelParameterFields) {
          const draft = poolParameters[model.uid]?.[key];
          if (draft === undefined) continue;
          const value = Number(draft);
          if (!Number.isSafeInteger(value) || value < min || value > max) {
            throw new Error(`${model.model_id} 的${label}须为 ${min} 至 ${max} 的整数。`);
          }
          next[key] = value;
        }
        return next;
      });
      const dupAlias = findDuplicateModelAlias(models);
      if (dupAlias) {
        throw new Error(`模型别名「${dupAlias}」重复，请为不同密钥的模型设置唯一别名。`);
      }
      const saved = await api<ModelPoolResponse>("/models/pool", {
        method: "PUT",
        body: JSON.stringify({
          models,
          active_model_uid: activeModelUid,
          apps: appRoutes,
          app_configs: appConfigs,
          app_workers: { screening: appConfigs.screening.workers },
          revision_id: poolRevision,
        }),
      });
      setPoolModels(saved.models);
      setPoolParameters({});
      setActiveModelUid(saved.active_model_uid);
      setAppRoutes(saved.apps || {});
      setAppConfigs(mergeAppConfigs(saved.app_configs));
      setPoolRevision(saved.revision_id);
      setNotice("模型池已保存并生效。");
      onChanged();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const saveDomainPrompts = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const patterns = broadPatternsText
        .split(/[,，、\n]+/)
        .map((s) => s.trim().toLowerCase())
        .filter(Boolean);
      await api("/settings/prompts", {
        method: "PUT",
        body: JSON.stringify({
          high_keywords: highKwText,
          exclude_keywords: excludeKwText,
          generated_for_domains: genDomains,
          prompts: domainPrompts,
          policy: {
            ...domainPolicy,
            broad_source_patterns: patterns,
          },
        }),
      });
      setNotice("领域提示词、降噪门槛、深挖引擎与工坊审计策略已保存并生效。");
      loadAll();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const resetDomainPrompts = async () => {
    setBusy(true);
    setError("");
    try {
      const res = await api<{ value: DomainPromptsConfig }>("/settings/prompts", {
        method: "PUT",
        body: JSON.stringify({ reset_default: true }),
      });
      setHighKwText((res.value.high_keywords || []).join("、"));
      setExcludeKwText((res.value.exclude_keywords || []).join("、"));
      setGenDomains(res.value.generated_for_domains || []);
      setDomainPrompts(res.value.prompts);
      const pol = res.value.policy || DEFAULT_POLICY_STATE;
      setDomainPolicy(pol);
      setBroadPatternsText((pol.broad_source_patterns || []).join("、"));
      setNotice("已恢复跨学科通用默认提示词与策略参数。");
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const generateDomainPrompts = async () => {
    setPromptsGenBusy(true);
    setError("");
    setNotice("");
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 90000);
    try {
      const res = await fetch("/api/v1/settings/prompts/generate", {
        method: "POST",
        credentials: "same-origin",
        signal: controller.signal,
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json().catch(() => null);
      if (!res.ok || data?.ok === false) {
        throw new Error(data?.error || `生成失败 (${res.status})`);
      }
      const val = data.value as DomainPromptsConfig;
      setHighKwText((val.high_keywords || []).join("、"));
      setExcludeKwText((val.exclude_keywords || []).join("、"));
      setGenDomains(val.generated_for_domains || []);
      setDomainPrompts(val.prompts);
      if (val.policy) {
        setDomainPolicy(val.policy);
        setBroadPatternsText((val.policy.broad_source_patterns || []).join("、"));
      }
      setNotice(
        `已由大模型（${data.model_uid || "默认"}）按当前人物画像生成专属领域提示词与全套策略参数；请检查微调后点击「保存提示词配置」。`,
      );
    } catch (err) {
      setError(message(err));
    } finally {
      window.clearTimeout(timer);
      setPromptsGenBusy(false);
    }
  };

  const selectTab = (section: SettingsTab, nextDiscoveryTab?: DiscoverySettingsTab) => {
    setError("");
    setNotice("");
    onTabChange(section, nextDiscoveryTab);
  };
  const mcpTool = mcpTools.find((tool) => tool.id === mcpQuery) ?? mcpTools[0];
  const runMcp = async (event: FormEvent) => {
    event.preventDefault();
    if (mcpTool.field && !mcpArg.trim()) return;
    setBusy(true);
    setError("");
    setMcpResult("");
    try {
      const response = await api("/mcp", {
        method: "POST",
        body: JSON.stringify({
          jsonrpc: "2.0", id: 1, method: "tools/call",
          params: { name: mcpTool.id, arguments: mcpTool.field ? { [mcpTool.field]: mcpArg.trim() } : { since_cursor: 0 } },
        }),
      });
      setMcpResult(JSON.stringify(response, null, 2));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const saveAutonomy = async (mode: typeof autonomyMode) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api("/autonomy", { method: "PUT", body: JSON.stringify({ mode }) });
      setAutonomyMode(mode);
      setNotice("自治模式已保存。");
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="workspace-settings-page">
      <WorkspacePageHeader
        title="设置"
        navigation={<Tabs id="workspace-settings" className="workspace-tabs-line workspace-settings-tabs"
          label="设置分类" active={tab} onChange={selectTab} items={settingsTabs} />}
        actions={backHref && <a className="workspace-btn" href={backHref}><ArrowLeft size={16} aria-hidden="true" /> 返回文稿</a>}
      />

      <div id="workspace-settings-panel" role="tabpanel" aria-labelledby={`workspace-settings-${tab}`}>
      {tab !== "discovery" && error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {tab !== "discovery" && notice && (
        <p className="workspace-banner" role="status">
          {notice}
        </p>
      )}

      {tab === "discovery" && (
        <DiscoverySettings
          tab={discoveryTab}
          onTabChange={(value) => selectTab("discovery", value)}
          domains={domains}
          onChanged={onChanged}
          openModels={() => {
            setModelTab("pool");
            selectTab("models");
          }}
          openPrompts={() => selectTab("prompts")}
          openTaste={openTaste}
        />
      )}
      {tab === "studio" && (
        <div className="workspace-stack">
          <Tabs
            active={studioTab}
            items={studioTabs}
            onChange={setStudioTab}
            label="创作台设置分区"
          />
          {studioTab === "ppt" && (
          <section className="settings-panel workspace-form" aria-label="演讲 PPT（NotebookLM）">
            <div className="workspace-toolbar">
              <div className="workspace-fill">
                <h2 style={{ margin: 0 }}>演讲 PPT（NotebookLM）</h2>
                <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                  可选 · 按需手动触发：在创作台「审计与定稿」一键把当前正文交给 NotebookLM 生成演讲 PPT（不改写正文）。
                </p>
              </div>
              <StatusPill tone={nbConn ? (nbConn.status === "ok" ? "ok" : "warn") : (pptCliOk ? "ok" : "warn")}>
                {nbConn
                  ? ({ ok: "已连接", cli_missing: "未安装 CLI", not_logged_in: "未登录", timeout: "检测超时", error: "检测失败" } as Record<string, string>)[nbConn.status]
                  : pptCliOk ? "CLI 就绪" : "未安装 notebooklm"}
              </StatusPill>
            </div>

            {/* 连接状态卡：CLI 安装 / Google 登录 / 账号 / Cookie 有效期 */}
            <div className="workspace-card v5-nbconn" style={{ padding: "10px 12px" }}>
              <div className="workspace-toolbar" style={{ marginBottom: 6 }}>
                <strong style={{ fontSize: 12.5 }}>
                  {nbConn?.status === "ok" ? "连接状态" : "首次使用：三步接入"}
                </strong>
                <button
                  type="button"
                  className="workspace-btn"
                  disabled={nbChecking}
                  onClick={checkNotebookLM}
                  style={{ marginLeft: "auto", padding: "3px 10px", fontSize: 12.5 }}
                >
                  {nbChecking ? "检测中…" : nbConn?.status === "ok" ? "重新检测" : "我已完成，重新检测"}
                </button>
              </div>

              {nbChecking && !nbConn ? (
                <p className="workspace-note" style={{ margin: 0 }}>正在检测 NotebookLM CLI 与登录状态…</p>
              ) : nbConn?.status === "ok" ? (
                /* 已就绪：紧凑状态 */
                <dl className="v5-nbconn-grid">
                  <dt>CLI</dt>
                  <dd>已安装 <code>{nbConn.cli_path}</code>{nbConn.cli_version ? ` · ${nbConn.cli_version}` : ""}</dd>
                  <dt>Google 登录</dt>
                  <dd>✓ 已登录{nbConn.account ? <> · <strong>{nbConn.account}</strong></> : null}</dd>
                  {nbConn.cookie_expires_at && (
                    <>
                      <dt>凭据有效期</dt>
                      <dd>{nbConn.cookie_expires_at.slice(0, 10)}（自动刷新）</dd>
                    </>
                  )}
                  {nbConn.auth_source && (
                    <>
                      <dt>凭据来源</dt>
                      <dd><code>{nbConn.auth_source}</code></dd>
                    </>
                  )}
                </dl>
              ) : nbConn ? (
                /* 未就绪：三步向导 */
                <>
                  <p className="workspace-note v5-nbconn-lead">
                    Mica 通过本机的 NotebookLM 命令行生成 PPT，不走 API Key。首次使用需在<b>终端</b>完成以下三步（约 3 分钟），之后永久免登录。
                  </p>
                  <ol className="v5-nbconn-steps">
                    {nbConn.steps.map((st, i) => {
                      const num = i + 1;
                      const isCurrent = !st.done && nbConn.steps.slice(0, i).every((x) => x.done);
                      return (
                        <li key={st.id} className={`v5-nbconn-step${st.done ? " done" : ""}${isCurrent ? " current" : ""}`}>
                          <span className="v5-nbconn-stepmark" aria-hidden="true">{st.done ? "✓" : num}</span>
                          <div className="v5-nbconn-stepbody">
                            <strong>{st.title}</strong>
                            {!st.done && (
                              <div className="v5-nbconn-cmd">
                                <code>{st.cmd}</code>
                                <button
                                  type="button"
                                  className="workspace-btn"
                                  title="复制命令"
                                  onClick={() => void navigator.clipboard?.writeText(st.cmd).then(() => setNotice(`已复制：${st.cmd}`)).catch(() => setNotice("复制失败，请手动选中复制"))}
                                >
                                  复制
                                </button>
                              </div>
                            )}
                            <span className="workspace-note">{st.note}</span>
                            {!st.done && st.id === "install_browser" && nbConn.browser_hint && (
                              <span className="v5-nbconn-warn">{nbConn.browser_hint}</span>
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ol>
                  {nbConn.hint && <p className="v5-nbconn-hint">{nbConn.hint}</p>}
                  <details className="v5-nbconn-help">
                    <summary>前置条件 & 常见问题</summary>
                    <ul>
                      <li><b>需要</b>：Python 3.10+、一个 Google 账号、能访问 Google 的网络环境。</li>
                      <li>第 ③ 步会弹出浏览器窗口，默认等待 5 分钟；登录成功后窗口会自动关闭并保存凭据到 <code>~/.notebooklm/</code>，之后自动刷新。</li>
                      <li>已有 Chrome / Edge 的机器可跳过第 ② 步，登录时用 <code>notebooklm login --browser chrome</code>。</li>
                      <li>公司 SSO 要求 Edge 的用 <code>--browser msedge</code>；想换账号用 <code>notebooklm login --fresh</code>。</li>
                      <li>NotebookLM 没有官方开放 API，本功能依赖 <code>notebooklm-py</code> 逆向的网页接口；若某天失效，<code>pip install -U notebooklm-py</code> 升级通常即可。</li>
                      <li>不想用可关闭下方「启用生成演讲 PPT」，不影响其他功能。</li>
                    </ul>
                  </details>
                </>
              ) : null}
              {nbConn?.status === "ok" && (
                <details className="v5-nbconn-help">
                  <summary>它是怎么连接的？</summary>
                  <ul>
                    <li>Mica 通过本机的 <code>notebooklm</code> 命令行调用 NotebookLM，凭据是 Google 浏览器登录态（<code>~/.notebooklm/</code>），自动刷新。</li>
                    <li>生成流程：临时创建笔记本 → 把定稿正文作为源 → 生成幻灯片 → 下载 PPTX/PDF 到本篇配图目录 → 删除临时笔记本（可选）。</li>
                    <li>换账号：<code>notebooklm login --fresh</code>；退出：<code>notebooklm auth logout</code>。</li>
                  </ul>
                </details>
              )}
            </div>

            <label className="workspace-inlinecheck">
              <input
                type="checkbox"
                checked={pptCfg.enabled}
                onChange={(e) => setPptCfg((c) => ({ ...c, enabled: e.target.checked }))}
              />
              启用「生成演讲 PPT」入口
            </label>
            <div className="workspace-two">
              <label>
                输出格式
                <select value={pptCfg.format} onChange={(e) => setPptCfg((c) => ({ ...c, format: e.target.value }))}>
                  <option value="pptx">PPTX（可编辑）</option>
                  <option value="pdf">PDF</option>
                </select>
              </label>
              <label>
                讲稿风格
                <select value={pptCfg.style} onChange={(e) => setPptCfg((c) => ({ ...c, style: e.target.value }))}>
                  <option value="detailed">详版讲义</option>
                  <option value="presenter">演讲者版</option>
                </select>
              </label>
            </div>
            <label>
              生成提示词（留空使用 NotebookLM 默认）
              <textarea
                rows={3}
                value={pptCfg.prompt}
                onChange={(e) => setPptCfg((c) => ({ ...c, prompt: e.target.value }))}
                placeholder="例如：面向芯片工程师的分享版式；每页一个核心论断+数据支撑；中文输出；控制在 12 页以内"
              />
            </label>
            <label className="workspace-inlinecheck">
              <input
                type="checkbox"
                checked={pptCfg.auto_delete_notebook}
                onChange={(e) => setPptCfg((c) => ({ ...c, auto_delete_notebook: e.target.checked }))}
              />
              生成完成后自动清理 NotebookLM 临时笔记本
            </label>
            <div className="workspace-actions">
              <button
                type="button"
                className="workspace-primary"
                disabled={studioBusy}
                onClick={async () => {
                  setStudioBusy(true);
                  setError("");
                  try {
                    const saved = await api<{ ppt: typeof pptCfg }>("/settings/studio-channels", {
                      method: "PUT",
                      body: JSON.stringify(pptCfg),
                    });
                    setPptCfg({ ...saved.ppt });
                    setNotice("创作台演讲 PPT 配置已保存。");
                  } catch (e) {
                    setError(message(e));
                  } finally {
                    setStudioBusy(false);
                  }
                }}
              >
                保存演讲 PPT 配置
              </button>
            </div>
          </section>
          )}

          {studioTab === "wechat" && (
          <section className="settings-panel workspace-form" aria-label="微信公众号">
            <div className="workspace-toolbar">
              <div className="workspace-fill">
                <h2 style={{ margin: 0 }}>微信公众号</h2>
                <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                  创作台「推公众号草稿箱」使用的凭证（仅加密存本机）。
                </p>
              </div>
              {wxCfg?.secret_configured && <StatusPill tone="ok">密钥已配置</StatusPill>}
            </div>
            <div className="workspace-two">
              <label>
                公众号 AppID
                <input value={wxCfg?.app_id ?? ""} onChange={(e) => setWxCfg((c) => (c ? { ...c, app_id: e.target.value } : c))} placeholder="wx..." />
              </label>
              <label>
                AppSecret {wxCfg?.secret_configured ? "（已配置，留空不改）" : ""}
                <input value={wxSecretInput} onChange={(e) => setWxSecretInput(e.target.value)} placeholder={wxCfg?.secret_configured ? "••••••" : "粘贴 AppSecret"} />
              </label>
            </div>
            <div className="workspace-two">
              <label>
                作者署名
                <input value={wxCfg?.author ?? ""} onChange={(e) => setWxCfg((c) => (c ? { ...c, author: e.target.value } : c))} />
              </label>
              <label>
                默认封面 thumb_media_id（可选）
                <input value={wxCfg?.default_thumb_media_id ?? ""} onChange={(e) => setWxCfg((c) => (c ? { ...c, default_thumb_media_id: e.target.value } : c))} />
              </label>
            </div>
            <div className="workspace-actions">
              <button
                type="button"
                className="workspace-primary"
                disabled={studioBusy}
                onClick={async () => {
                  setStudioBusy(true);
                  setError("");
                  try {
                    const saved = await api<NonNullable<typeof wxCfg>>("/settings/wechat", {
                      method: "PUT",
                      body: JSON.stringify({
                        ...(wxCfg ?? {}),
                        app_secret: wxSecretInput.trim() || undefined,
                      }),
                    });
                    setWxCfg(saved);
                    setWxSecretInput("");
                    setNotice("微信公众号配置已保存。");
                  } catch (e) {
                    setError(message(e));
                  } finally {
                    setStudioBusy(false);
                  }
                }}
              >
                保存公众号配置
              </button>
              <button
                type="button"
                className="workspace-btn"
                disabled={studioBusy}
                onClick={async () => {
                  setStudioBusy(true);
                  setError("");
                  try {
                    const res = await api<{ ok: boolean; message: string }>("/settings/wechat/test", { method: "POST", body: "{}" });
                    setNotice(res.message);
                  } catch (e) {
                    setError(message(e));
                  } finally {
                    setStudioBusy(false);
                  }
                }}
              >
                测试连通
              </button>
            </div>
          </section>
          )}

          {studioTab === "profile" && (
          <section className="settings-panel workspace-form" aria-label="创作画像">
            <div className="workspace-toolbar">
              <div className="workspace-fill">
                <h2 style={{ margin: 0 }}>创作画像</h2>
                <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                  创作者定位与表达风格，驱动主动创作选题推荐（原工坊「创作配置」已合并至此）。
                </p>
              </div>
            </div>
            {creatorProfile && (
              <>
                <label className="workspace-inlinecheck">
                  <input
                    type="checkbox"
                    checked={creatorProfile.enabled}
                    onChange={(e) => setCreatorProfile({ ...creatorProfile, enabled: e.target.checked })}
                  />
                  启用主动创作选题推荐
                </label>
                <div className="workspace-two">
                  <label>
                    创作者定位
                    <input
                      value={creatorProfile.identity}
                      onChange={(e) => setCreatorProfile({ ...creatorProfile, identity: e.target.value })}
                    />
                  </label>
                  <label>
                    每日灵感上限（0–10，0 暂停）
                    <input
                      type="number"
                      min={0}
                      max={10}
                      value={creatorProfile.daily_ideas.max_items}
                      onChange={(e) =>
                        setCreatorProfile({
                          ...creatorProfile,
                          daily_ideas: { ...creatorProfile.daily_ideas, max_items: Number(e.target.value) },
                        })
                      }
                    />
                  </label>
                </div>
                <label>
                  表达风格与约束
                  <textarea
                    rows={3}
                    value={creatorProfile.voice}
                    onChange={(e) => setCreatorProfile({ ...creatorProfile, voice: e.target.value })}
                  />
                </label>
                <div className="workspace-actions">
                  <button
                    type="button"
                    className="workspace-primary"
                    disabled={studioBusy}
                    onClick={async () => {
                      setStudioBusy(true);
                      setError("");
                      try {
                        const saved = await api<{ profile: NonNullable<typeof creatorProfile> }>("/creator/profile", {
                          method: "PUT",
                          body: JSON.stringify(creatorProfile),
                        });
                        setCreatorProfile(saved.profile);
                        setNotice("创作画像已保存。");
                      } catch (e) {
                        setError(message(e));
                      } finally {
                        setStudioBusy(false);
                      }
                    }}
                  >
                    保存创作画像
                  </button>
                </div>
              </>
            )}
          </section>
          )}
        </div>
      )}

      {tab === "language" && (
        <OutputLanguageSettings
          onChanged={onChanged}
          openModels={() => {
            setModelTab("pool");
            selectTab("models");
          }}
        />
      )}
      {tab === "workers" && <WorkerSettings onChanged={onChanged} />}

      {tab === "models" && (
        <div className="workspace-stack">
          <Tabs id="settings-models" className="workspace-tabs-line" label="模型与预算子页"
            active={modelTab} items={modelTabs} onChange={setModelTab} />
          <div id="settings-models-panel" role="tabpanel" aria-labelledby={`settings-models-${modelTab}`}>
          {modelTab === "add" && <section className="settings-panel workspace-form">
            <h2>接入模型服务</h2>
            <div className="model-chiprow">
              {presets.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  className={
                    discBaseUrl === p.base_url ? "model-chip active" : "model-chip"
                  }
                  onClick={() => pickPreset(p)}
                >
                  {p.name}
                </button>
              ))}
            </div>

            <div className="workspace-two">
              <label>
                Base URL
                <input
                  value={discBaseUrl}
                  onChange={(e) => setDiscBaseUrl(e.target.value)}
                  placeholder="https://open.bigmodel.cn/api/anthropic 或 http://127.0.0.1:11434"
                />
              </label>
              <label>
                协议格式
                <select
                  value={discProtocol}
                  onChange={(e) =>
                    setDiscProtocol(
                      e.target.value as "" | "openai" | "anthropic" | "ollama",
                    )
                  }
                >
                  <option value="">自动识别</option>
                  <option value="openai">OpenAI 兼容 (/v1/models · /chat/completions)</option>
                  <option value="anthropic">Anthropic (/v1/messages)</option>
                  <option value="ollama">本地 Ollama (/api/tags)</option>
                </select>
              </label>
            </div>

            <div className="workspace-two">
              <label>
                API Key
                <div className="model-keybox">
                  <input
                    type={showKey ? "text" : "password"}
                    value={discKeyInput}
                    onChange={(e) => setDiscKeyInput(e.target.value)}
                    placeholder="输入 API Key 或 $环境变量名"
                  />
                  <button
                    type="button"
                    className="workspace-btn"
                    onClick={() => setShowKey((v) => !v)}
                  >
                    {showKey ? "隐藏" : "显示"}
                  </button>
                </div>
              </label>
              <label>
                厂商标识（用于分组）
                <input
                  value={discProvider}
                  onChange={(e) => setDiscProvider(e.target.value)}
                  placeholder="bigmodel / deepseek / ollama"
                />
              </label>
            </div>

            <div className="workspace-actions">
              <button
                type="button"
                className="workspace-primary"
                disabled={discBusy}
                onClick={runDiscover}
              >
                {discBusy ? "探测模型中..." : "发现可用模型"}
              </button>
              <input
                value={manualModelId}
                onChange={(e) => setManualModelId(e.target.value)}
                placeholder="或手动输入模型 ID（如 glm-4-plus）"
              />
              <button
                type="button"
                className="workspace-btn"
                onClick={() => {
                  if (!manualModelId.trim()) return;
                  importModels([manualModelId.trim()]);
                  setManualModelId("");
                }}
              >
                手动加入模型池
              </button>
            </div>

            {discovered.length > 0 && (
              <div className="model-discoverbox">
                <div className="workspace-toolbar">
                  <input
                    className="workspace-fill"
                    value={discFilter}
                    onChange={(e) => setDiscFilter(e.target.value)}
                    placeholder={`筛选已发现的 ${discovered.length} 个模型...`}
                  />
                  <button
                    type="button"
                    className="workspace-btn"
                    onClick={importAllFiltered}
                  >
                    一键导入筛选结果
                  </button>
                  <button
                    type="button"
                    className="workspace-btn"
                    onClick={() => setDiscovered([])}
                  >
                    收起
                  </button>
                </div>
                <div className="model-chiprow">
                  {discovered
                    .filter(
                      (id) =>
                        !discFilter.trim() ||
                        id.toLowerCase().includes(discFilter.trim().toLowerCase()),
                    )
                    .map((id) => {
                      const imported = Boolean(findPoolModel(poolModels, connection, id));
                      return (
                        <button
                          key={id}
                          type="button"
                          className={imported ? "model-chip active" : "model-chip"}
                          onClick={() => importModels([id])}
                        >
                          {imported ? "✓ " : "+ "}
                          {id}
                        </button>
                      );
                    })}
                </div>
              </div>
            )}
            <div className="workspace-actions">
              <button type="button" className="workspace-btn" onClick={() => setModelTab("pool")}>查看模型池与路由</button>
            </div>
          </section>}

          {modelTab === "pool" && <section className="settings-panel workspace-form">
            <div className="workspace-toolbar">
              <h2 className="workspace-fill">已配置模型</h2>
              <button
                type="button"
                className="workspace-primary"
                disabled={busy || !poolRevision}
                onClick={saveModelPool}
              >
                保存模型池并生效
              </button>
            </div>

            {poolModels.length === 0 ? (
              <Empty>
                尚无已配置的模型。<button className="workspace-text" type="button" onClick={() => setModelTab("add")}>接入模型</button>
              </Empty>
            ) : (
              <div className="workspace-list">
                {poolModels.map((m, idx) => {
                  const tr = testResults[m.uid];
                  return (
                    <div key={m.uid} className="model-poolrow">
                      <div className="settings-model-heading">
                        <div className="model-poolhead">
                        <label className="workspace-inlinecheck">
                          <input
                            type="radio"
                            name="activeModelUid"
                            checked={activeModelUid === m.uid}
                            onChange={() => setActiveModelUid(m.uid)}
                          />
                          <strong title={m.model_id}>{(m.label || "").trim() || m.model_id}</strong>
                        </label>
                        <StatusPill tone={m.enabled ? "ok" : "neutral"}>
                          {m.protocol}
                        </StatusPill>
                        </div>
                        <span className="workspace-note">
                          {modelKeyStatusLabel(m)} · {m.model_id}
                        </span>
                        <span className="workspace-note settings-model-url">{m.base_url}</span>
                      </div>
                      <div className="settings-model-controls">
                        <label className="workspace-inlinecheck" title="别名用于在同名模型间区分，会显示在应用模型路由等位置">
                          别名
                          <input
                            type="text"
                            className="settings-model-alias"
                            maxLength={120}
                            placeholder={m.model_id}
                            disabled={busy}
                            value={m.label && m.label !== m.model_id ? m.label : ""}
                            onChange={(e) =>
                              setPoolModels((prev) =>
                                prev.map((x, i) =>
                                  i === idx
                                    ? { ...x, label: e.target.value.trim() || m.model_id }
                                    : x,
                                ),
                              )
                            }
                          />
                        </label>
                        <label className="workspace-inlinecheck">
                          <input
                            type="checkbox"
                            checked={m.enabled}
                            onChange={(e) =>
                              setPoolModels((prev) =>
                                prev.map((x, i) =>
                                  i === idx ? { ...x, enabled: e.target.checked } : x,
                                ),
                              )
                            }
                          />
                          启用
                        </label>
                        <label className="workspace-inlinecheck" title="勾选后允许处理 local_only 私有约束/本地资料">
                          <input
                            type="checkbox"
                            checked={m.is_private_boundary}
                            onChange={(e) =>
                              setPoolModels((prev) =>
                                prev.map((x, i) =>
                                  i === idx
                                    ? { ...x, is_private_boundary: e.target.checked }
                                    : x,
                                ),
                              )
                            }
                          />
                          私有边界(P01)
                        </label>
                        <button
                          type="button"
                          className="workspace-btn"
                          disabled={testingUid === m.uid}
                          onClick={() => testPoolModel(m)}
                        >
                          {testingUid === m.uid ? "测试中..." : "测试"}
                        </button>
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={() =>
                            setPoolModels((prev) => prev.filter((_, i) => i !== idx))
                          }
                        >
                          移除
                        </button>
                      </div>
                      <details className="settings-search-details">
                        <summary>请求参数</summary>
                        <div className="workspace-form">
                          <div className="workspace-two">
                            {modelParameterFields.map(({ key, label, min, max }) => <label key={key}>
                              {label}
                              <input type="number" min={min} max={max} step={1} disabled={busy}
                                value={poolParameters[m.uid]?.[key] ?? m[key] ?? ""}
                                onChange={(e) => {
                                  const value = e.currentTarget.value;
                                  setPoolParameters((current) => ({ ...current, [m.uid]: { ...current[m.uid], [key]: value } }));
                                }} />
                            </label>)}
                          </div>
                        </div>
                      </details>
                      {tr && (
                        <p className={tr.ok ? "workspace-banner" : "workspace-error"}>
                          {tr.ok
                            ? `连通成功（${tr.latency_ms ?? 0}ms）：${tr.reply_preview || "OK"}`
                            : `连通失败：${tr.error || "请检查 URL、模型名与密钥"}`}
                        </p>
                      )}
                    </div>
                  );
                })}
              </div>
            )}

            <div className="settings-app-routes">
              <div className="workspace-toolbar">
                <div className="workspace-fill">
                  <h3>应用模型路由与推理参数</h3>
                  <p className="workspace-note">
                    为 4 类 AI 阶段分别配置模型池、思考开关与装箱边界：池内并发平等轮询，单节点异常自动切换其他模型；空池时跟随上方全局默认模型。
                  </p>
                </div>
              </div>
              {APP_ORDER.map((app) => {
                const meta = APP_ROUTE_META[app];
                const route = appRoutes[app] || [];
                const cfg = appConfigs[app];
                const available = poolModels.filter((m) => m.enabled && !route.includes(m.uid));
                const pickedUid =
                  routePickUid[app] && available.some((m) => m.uid === routePickUid[app])
                    ? routePickUid[app]
                    : available[0]?.uid || "";
                const patchCfg = (fields: Partial<AppRouteConfig>) =>
                  setAppConfigs((prev) => ({
                    ...prev,
                    [app]: { ...prev[app], ...fields },
                  }));
                const thinkingText =
                  cfg.thinking === "off" ? "关闭思考" : cfg.thinking === "on" ? "开启思考" : "模型默认";

                return (
                  <div key={app} className="settings-app-route">
                    <div className="settings-app-route-head">
                      <div>
                        <strong>{meta.label}</strong>
                        <span className="workspace-note" style={{ marginLeft: 8 }}>{meta.hint}</span>
                      </div>
                      <span className="workspace-note v5-tabular">
                        模型池 {route.length} / 16 · 并发平等轮询
                      </span>
                    </div>

                    {route.length === 0 ? (
                      <p className="workspace-note" style={{ margin: 0 }}>
                        当前未单独指定模型，将跟随全局默认模型。
                      </p>
                    ) : (
                      <div className="settings-route-pool-list">
                        {route.map((uid, idx) => {
                          const m = poolModels.find((x) => x.uid === uid);
                          return (
                            <div key={uid} className="settings-route-pool-item">
                              <span className="settings-route-idx">{idx + 1}</span>
                              <span className="settings-route-name">
                                {m ? modelChoiceLabel(m, poolModels) : uid}
                              </span>
                              <button
                                type="button"
                                className="workspace-btn"
                                onClick={() =>
                                  setAppRoutes((prev) => ({
                                    ...prev,
                                    [app]: (prev[app] || []).filter((u) => u !== uid),
                                  }))
                                }
                              >
                                移除
                              </button>
                            </div>
                          );
                        })}
                      </div>
                    )}

                    <div className="settings-route-addbar">
                      <select
                        aria-label={`选择加入${meta.label}的模型`}
                        value={pickedUid}
                        disabled={available.length === 0}
                        onChange={(e) =>
                          setRoutePickUid((prev) => ({ ...prev, [app]: e.target.value }))
                        }
                      >
                        {available.length === 0 ? (
                          <option value="">
                            {poolModels.some((m) => m.enabled) ? "已包含全部启用模型" : "请先在上方启用模型"}
                          </option>
                        ) : (
                          available.map((m) => (
                            <option key={m.uid} value={m.uid}>
                              {modelChoiceLabel(m, poolModels)}
                            </option>
                          ))
                        )}
                      </select>
                      <button
                        type="button"
                        className="workspace-btn"
                        disabled={!pickedUid}
                        onClick={() => {
                          if (!pickedUid) return;
                          setAppRoutes((prev) => ({
                            ...prev,
                            [app]: [...(prev[app] || []), pickedUid],
                          }));
                        }}
                      >
                        加入模型池
                      </button>
                    </div>
                    <p className="workspace-note" style={{ margin: 0 }}>
                      不再区分主备：并发处理均衡分发到池内所有模型，单节点异常时自动切换池内其他模型。
                    </p>

                    <details className="settings-search-details settings-route-params">
                      <summary>
                        <span>推理与装箱边界</span>
                        <span className="workspace-note v5-tabular">
                          思考：{thinkingText} · 重试 {cfg.retries} 次 · 输出上限 {cfg.max_output_tokens}
                          {app === "screening" ? ` · 并发 ${cfg.workers}` : ""}
                        </span>
                      </summary>
                      <div className="workspace-form">
                        <div className="workspace-two">
                          <label>
                            深度思考开关（Thinking）
                            <select
                              disabled={busy}
                              value={cfg.thinking}
                              onChange={(e) =>
                                patchCfg({ thinking: e.target.value as AppRouteConfig["thinking"] })
                              }
                            >
                              <option value="default">模型默认</option>
                              <option value="off">关闭思考（提速 5–8 倍，省 Token）</option>
                              <option value="on">开启深度思考</option>
                            </select>
                            <small>
                              {app === "screening"
                                ? "信息处理分片建议关闭思考以大幅提速。"
                                : "复杂推演与创作建议保持默认或开启。"}
                            </small>
                          </label>
                          <label>
                            失败自动重试次数
                            <input
                              type="number"
                              min={0}
                              max={3}
                              step={1}
                              disabled={busy}
                              value={cfg.retries}
                              onChange={(e) => {
                                const v = Number(e.currentTarget.value);
                                if (Number.isSafeInteger(v) && v >= 0 && v <= 3) patchCfg({ retries: v });
                              }}
                            />
                            <small>默认 1 次（0 为不重试）；分批处理失败自动拆条隔离重试</small>
                          </label>
                        </div>

                        <div className="workspace-two">
                          <label>
                            单批/单次输出上限（token）
                            <input
                              type="number"
                              min={256}
                              max={65536}
                              step={256}
                              disabled={busy}
                              value={cfg.max_output_tokens}
                              onChange={(e) => {
                                const v = Number(e.currentTarget.value);
                                if (Number.isSafeInteger(v) && v >= 256 && v <= 65536) {
                                  patchCfg({ max_output_tokens: v });
                                }
                              }}
                            />
                            <small>开启深度思考时建议 ≥ 16000，防止思考过程耗尽上限导致截断</small>
                          </label>
                          <label>
                            单批/单次超时（秒）
                            <input
                              type="number"
                              min={10}
                              max={600}
                              step={5}
                              disabled={busy}
                              value={cfg.timeout_seconds}
                              onChange={(e) => {
                                const v = Number(e.currentTarget.value);
                                if (Number.isSafeInteger(v) && v >= 10 && v <= 600) {
                                  patchCfg({ timeout_seconds: v });
                                }
                              }}
                            />
                            <small>建议 120–180 秒</small>
                          </label>
                        </div>

                        <div className="workspace-two">
                          <label>
                            OpenAI 推理强度
                            <select
                              disabled={busy || cfg.thinking === "off"}
                              value={cfg.reasoning_effort}
                              onChange={(e) =>
                                patchCfg({
                                  reasoning_effort: e.target.value as AppRouteConfig["reasoning_effort"],
                                })
                              }
                            >
                              <option value="default">default</option>
                              <option value="low">low</option>
                              <option value="medium">medium</option>
                              <option value="high">high</option>
                            </select>
                            <small>仅当 Thinking 非关闭且模型声明支持时传递</small>
                          </label>

                          {app === "screening" ? (
                            <label>
                              并发 Worker
                              <input
                                type="number"
                                min={1}
                                max={8}
                                step={1}
                                disabled={busy}
                                value={cfg.workers}
                                onChange={(e) => {
                                  const v = Number(e.currentTarget.value);
                                  if (Number.isSafeInteger(v) && v >= 1 && v <= 8) patchCfg({ workers: v });
                                }}
                              />
                              <small>批次按分片并发并轮询池内模型（1–8）</small>
                            </label>
                          ) : app !== "collection" ? (
                            <label>
                              单篇/单条正文字符上限
                              <input
                                type="number"
                                min={500}
                                max={120000}
                                step={500}
                                disabled={busy}
                                value={cfg.max_item_chars}
                                onChange={(e) => {
                                  const v = Number(e.currentTarget.value);
                                  if (Number.isSafeInteger(v) && v >= 500 && v <= 120000) {
                                    patchCfg({ max_item_chars: v });
                                  }
                                }}
                              />
                              <small>超长正文按此上限抽样或截断</small>
                            </label>
                          ) : (
                            <div />
                          )}
                        </div>

                        {app === "screening" && (
                          <div className="workspace-two">
                            <label>
                              单批输入上限（token）
                              <input
                                type="number"
                                min={4000}
                                max={256000}
                                step={1000}
                                disabled={busy}
                                value={cfg.max_input_tokens}
                                onChange={(e) => {
                                  const v = Number(e.currentTarget.value);
                                  if (Number.isSafeInteger(v) && v >= 4000 && v <= 256000) {
                                    patchCfg({ max_input_tokens: v });
                                  }
                                }}
                              />
                              <small>按此预算动态装箱分片，默认 64000</small>
                            </label>
                            <label>
                              单条正文字符上限
                              <input
                                type="number"
                                min={500}
                                max={120000}
                                step={500}
                                disabled={busy}
                                value={cfg.max_item_chars}
                                onChange={(e) => {
                                  const v = Number(e.currentTarget.value);
                                  if (Number.isSafeInteger(v) && v >= 500 && v <= 120000) {
                                    patchCfg({ max_item_chars: v });
                                  }
                                }}
                              />
                              <small>单条超长摘要的截断上限（默认 4000）</small>
                            </label>
                          </div>
                        )}
                      </div>
                    </details>
                  </div>
                );
              })}
            </div>
          </section>}

          {modelTab === "usage" && (
            <div className="workspace-stack">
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
              <ModelTokenUsage refreshKey={tokenUsageRefresh} />
            </div>
          )}

          {modelTab === "search" && <SearchProviderSettings onSaved={() => {
            void api<{ budget: NonNullable<typeof budget> }>("/usage").then((usage) => setBudget(usage.budget)).catch(() => {});
          }} />}
          {modelTab === "budget" && <BudgetSettings onSaved={() => {
            void api<{ budget: NonNullable<typeof budget> }>("/usage").then((usage) => setBudget(usage.budget)).catch(() => {});
          }} />}
          </div>
        </div>
      )}

      {tab === "prompts" && (
        <form className="workspace-stack" onSubmit={saveDomainPrompts}>
          <div className="settings-panel v5-settings-head">
            <div className="workspace-fill">
              <h2>领域策略</h2>
              <p className="workspace-note">
                {genDomains.length > 0 ? `适用领域 · ${genDomains.join("、")}` : "此处配置跨领域的默认规则。"}
              </p>
            </div>
            <div className="workspace-actions" style={{ margin: 0 }}>
              <button
                type="button"
                className="workspace-primary"
                disabled={promptsGenBusy || busy}
                onClick={() => void generateDomainPrompts()}
              >
                {promptsGenBusy ? "大模型生成中..." : "按当前人物画像生成"}
              </button>
              <button
                type="button"
                className="workspace-btn"
                disabled={busy || promptsGenBusy}
                onClick={() => void resetDomainPrompts()}
              >
                恢复通用默认
              </button>
            </div>
          </div>

          <Tabs
            active={promptsTab}
            items={promptsTabs}
            onChange={setPromptsTab}
            label="领域策略分区"
          />

          {promptsTab === "keywords" && (
          <section className="settings-panel workspace-form v5-policy-section" aria-label="关键词">
            <div className="v5-policy-intro">
              <strong>关注与排除</strong>
              <span>决定哪些主题进入信息采集视野；用顿号或逗号分隔，大小写不敏感。</span>
            </div>
          <div className="workspace-two">
            <label>
              关注关键词
              <textarea
                rows={2}
                value={highKwText}
                onChange={(e) => setHighKwText(e.target.value)}
                placeholder="例如医学：NSCLC、EGFR、OS、PFS、NCCN；芯片：SerDes、CPO、TOMAHAWK"
              />
            </label>
            <label>
              排除关键词
              <textarea
                rows={2}
                value={excludeKwText}
                onChange={(e) => setExcludeKwText(e.target.value)}
                placeholder="例如：保健品软文、股票行情、医疗广告、娱乐八卦"
              />
            </label>
          </div>

          </section>
          )}

          {promptsTab === "prompts" && (
          <section className="settings-panel workspace-form v5-policy-section" aria-label="提示词">
            <div className="v5-policy-intro">
              <strong>六类处理提示词</strong>
              <span>各环节的行为口径；可点「按当前人物画像生成」一键填写，留空使用内置默认。</span>
            </div>
          <div className="workspace-two settings-prompt-fields">
            {promptFields.map(({ key, label, hint }) => (
              <label key={key}>{label}
                <small>{hint}</small>
                <textarea rows={4} maxLength={4000} value={domainPrompts[key] || ""}
                  onChange={(event) => setDomainPrompts({ ...domainPrompts, [key]: event.target.value })} />
              </label>
            ))}
          </div>

          </section>
          )}

          {promptsTab === "collect" && (
          <section className="settings-panel workspace-form v5-policy-section" aria-label="采集与降噪">
            <div className="v5-policy-intro">
              <strong>采集与降噪</strong>
              <span>0-Token 正向门禁、学术检索源与筛选阈值；无硬编码行业限定，医学、科研、工程、金融均可直接调参。</span>
            </div>
            <div className="v5-policy-grid">
            <div className="workspace-two">
              <label>
                0-Token 正向专题相关性门禁
                <select
                  value={domainPolicy.positive_gate_mode}
                  onChange={(e) =>
                    setDomainPolicy({
                      ...domainPolicy,
                      positive_gate_mode: e.target.value as DomainPolicyConfig["positive_gate_mode"],
                    })
                  }
                >
                  <option value="broad_sources">仅针对宽泛综合源/泛站（推荐）</option>
                  <option value="all">对全部非精确源启用</option>
                  <option value="off">关闭正向门禁（仅黑名单拦截）</option>
                </select>
              </label>
              <label>
                额外视为宽泛综合源的 URL 片段
                <input
                  value={broadPatternsText}
                  onChange={(e) => setBroadPatternsText(e.target.value)}
                  placeholder="例如：medrxiv.org、huggingface.co、cat:cs.ai"
                />
              </label>
            </div>

            <div className="workspace-two">
              <label>
                学术深挖检索引擎
                <select
                  value={domainPolicy.academic_engine}
                  onChange={(e) =>
                    setDomainPolicy({
                      ...domainPolicy,
                      academic_engine: e.target.value as DomainPolicyConfig["academic_engine"],
                    })
                  }
                >
                  <option value="auto">自动按领域识别（医学 PubMed / 理工 arXiv）</option>
                  <option value="pubmed">PubMed（临床医学与生命科学）</option>
                  <option value="arxiv">arXiv（计算机 / 电子 / 物理数学）</option>
                  <option value="both">PubMed + arXiv 双引擎（医工交叉）</option>
                  <option value="none">仅公开网页搜索（不使用学术库）</option>
                </select>
              </label>
              <label className="workspace-inlinecheck" style={{ alignSelf: "end", paddingBottom: 8 }}>
                <input
                  type="checkbox"
                  checked={domainPolicy.drop_routine_signals}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, drop_routine_signals: e.target.checked })
                  }
                />
                自动过滤无实质增量的常规动态（routine）
              </label>
            </div>

            <div className="workspace-two">
              <label>
                入选相关性最低分（0–5，默认 3.0）
                <input
                  type="number"
                  step="0.1"
                  min={0}
                  max={5}
                  value={domainPolicy.min_relevance}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, min_relevance: Number(e.target.value) || 0 })
                  }
                />
              </label>
              <label>
                入选深度最低等级（1–4，默认 2）
                <input
                  type="number"
                  min={1}
                  max={4}
                  value={domainPolicy.min_depth}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, min_depth: Number(e.target.value) || 1 })
                  }
                />
              </label>
              <label>
                送模前标题去重阈值（0.50–0.98）
                <input
                  type="number"
                  step="0.02"
                  min={0.5}
                  max={0.98}
                  value={domainPolicy.dedup_threshold}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, dedup_threshold: Number(e.target.value) || 0.78 })
                  }
                />
              </label>
              <label>
                每日简报单源上限条数（1–15）
                <input
                  type="number"
                  min={1}
                  max={15}
                  value={domainPolicy.max_per_source_in_briefing}
                  onChange={(e) =>
                    setDomainPolicy({
                      ...domainPolicy,
                      max_per_source_in_briefing: Number(e.target.value) || 3,
                    })
                  }
                />
              </label>
            </div>

            </div>
          </section>
          )}

          {promptsTab === "audit" && (
          <section className="settings-panel workspace-form v5-policy-section" aria-label="审计与文体">
            <div className="v5-policy-intro">
              <strong>审计口径与文体契约</strong>
              <span>独立审计的及格线与四维权重；工坊各类文档的用途名称与对应审计口径。</span>
            </div>
            <div className="v5-policy-grid">
            <div className="workspace-two" style={{ marginTop: 8 }}>
              <label>
                独立审计及格总分（5.0–9.8，默认 8.0）
                <input
                  type="number"
                  step="0.1"
                  min={5}
                  max={9.8}
                  value={domainPolicy.audit_pass_score}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, audit_pass_score: Number(e.target.value) || 8.0 })
                  }
                />
              </label>
              <div>
                <small style={{ display: "block", marginBottom: 4 }}>
                  四维审计权重分配（自动归一化）
                </small>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 6 }}>
                  {(
                    [
                      ["accuracy", "准确度"],
                      ["rigor", "严谨度"],
                      ["depth", "深度"],
                      ["clarity", "表达"],
                    ] as const
                  ).map(([k, lbl]) => (
                    <label key={k} style={{ fontSize: 12.5 }}>
                      {lbl}
                      <input
                        type="number"
                        min={0}
                        max={100}
                        value={domainPolicy.audit_weights[k]}
                        onChange={(e) =>
                          setDomainPolicy({
                            ...domainPolicy,
                            audit_weights: {
                              ...domainPolicy.audit_weights,
                              [k]: Number(e.target.value) || 0,
                            },
                          })
                        }
                      />
                    </label>
                  ))}
                </div>
              </div>
            </div>

            </div>
            <div className="v5-policy-doctypes">
            <div style={{ marginTop: 12 }}>
              <small style={{ display: "block", marginBottom: 6, fontWeight: 600 }}>
                工坊文档用途类型与对应审计口径（支持医学 / 科研 / 工程 / 综合自定义）
              </small>
              <div className="workspace-stack">
                {domainPolicy.doc_types.map((dt, idx) => (
                  <div key={dt.id} className="workspace-two" style={{ alignItems: "center" }}>
                    <input
                      value={dt.label}
                      maxLength={60}
                      aria-label={`文档类型名称 ${dt.id}`}
                      onChange={(e) => {
                        const next = [...domainPolicy.doc_types];
                        next[idx] = { ...dt, label: e.target.value };
                        setDomainPolicy({ ...domainPolicy, doc_types: next });
                      }}
                    />
                    <input
                      value={dt.rubric}
                      maxLength={400}
                      aria-label={`文档类型审计口径 ${dt.id}`}
                      onChange={(e) => {
                        const next = [...domainPolicy.doc_types];
                        next[idx] = { ...dt, rubric: e.target.value };
                        setDomainPolicy({ ...domainPolicy, doc_types: next });
                      }}
                    />
                  </div>
                ))}
              </div>
            </div>
            </div>
          </section>
          )}

          <div className="v5-policy-savebar">
            <span className="workspace-note">四个分区共用一次保存</span>
            <button className="workspace-primary" disabled={busy || promptsGenBusy} type="submit">
              保存提示词配置
            </button>
          </div>
        </form>
      )}

      {tab === "delivery" && (
        <div className="workspace-stack">
          <form
            className="workspace-form"
            onSubmit={async (e) => {
              e.preventDefault();
              await api("/delivery/channels", {
                method: "POST",
                body: JSON.stringify({
                  name: chName,
                  adapter: chAdapter,
                  template: chTemplate,
                  config:
                    chAdapter === "webhook"
                      ? { url: chUrl }
                      : chAdapter === "smtp"
                        ? { host: chSmtpHost, to_email: chSmtpTo, port: 465 }
                        : {},
                }),
              });
              setChName("");
              setChUrl("");
              loadAll();
            }}
          >
            <h4>新增分级送达渠道</h4>
            <div className="workspace-two">
              <label>
                渠道名称
                <input
                  required
                  value={chName}
                  onChange={(e) => setChName(e.target.value)}
                  placeholder="如：飞书技术通知"
                />
              </label>
              <label>
                渠道类型
                <select
                  value={chAdapter}
                  onChange={(e) =>
                    setChAdapter(e.target.value as DeliveryChannel["adapter"])
                  }
                >
                  <option value="webhook">通用 Webhook（飞书/企微/钉钉/Slack）</option>
                  <option value="smtp">SMTP 邮件</option>
                  <option value="private_rss">私有只读 RSS</option>
                  <option value="daily_markdown">每日 Markdown 文件</option>
                </select>
              </label>
            </div>
            {chAdapter === "webhook" && (
              <div className="workspace-two">
                <label>
                  模板
                  <select
                    value={chTemplate}
                    onChange={(e) =>
                      setChTemplate(e.target.value as DeliveryChannel["template"])
                    }
                  >
                    <option value="feishu">飞书</option>
                    <option value="wecom">企业微信</option>
                    <option value="dingtalk">钉钉</option>
                    <option value="slack">Slack</option>
                    <option value="generic">通用 JSON</option>
                  </select>
                </label>
                <label>
                  HTTPS Webhook URL
                  <input
                    required
                    value={chUrl}
                    onChange={(e) => setChUrl(e.target.value)}
                    placeholder="https://..."
                  />
                </label>
              </div>
            )}
            {chAdapter === "smtp" && (
              <div className="workspace-two">
                <label>
                  SMTP Host
                  <input
                    required
                    value={chSmtpHost}
                    onChange={(e) => setChSmtpHost(e.target.value)}
                  />
                </label>
                <label>
                  收件邮箱
                  <input
                    required
                    value={chSmtpTo}
                    onChange={(e) => setChSmtpTo(e.target.value)}
                  />
                </label>
              </div>
            )}
            <button className="workspace-primary">添加渠道</button>
          </form>

          <h4>已配置渠道</h4>
          {channels.length ? (
            channels.map((ch) => (
              <div key={ch.id} className="workspace-row">
                <span className="workspace-fill">
                  <b>
                    {ch.name} ({ch.adapter}
                    {ch.adapter === "webhook" ? `/${ch.template}` : ""})
                  </b>
                  <small>
                    隐私：{ch.privacy}
                    {ch.token ? ` · RSS 地址: /api/v1/delivery/rss/${ch.token}` : ""}
                  </small>
                </span>
                <button
                  className="workspace-btn"
                  onClick={async () => {
                    const r = await api<{ state: string; detail: string }>(
                      `/delivery/channels/${ch.id}/test`,
                      { method: "POST", body: JSON.stringify({}) },
                    );
                    setNotice(`测试结果 (${r.state})：${r.detail}`);
                  }}
                >
                  测试发送
                </button>
                <button
                  className="workspace-btn"
                  onClick={async () => {
                    await api(`/delivery/channels/${ch.id}`, { method: "DELETE" });
                    loadAll();
                  }}
                >
                  删除
                </button>
              </div>
            ))
          ) : (
            <Empty>尚未配置外部送达渠道；今日精选与 T3 按需浏览仍在本机工作区可用。</Empty>
          )}

          <h4>T0/T1 上限与安静时段</h4>
          <div className="workspace-toolbar">
            <label>
              T0 每日上限
              <input
                type="number"
                min={0}
                max={10}
                value={rules.t0_daily_cap}
                onChange={(e) =>
                  setRules({ ...rules, t0_daily_cap: Number(e.target.value) })
                }
              />
            </label>
            <label>
              T1 每日上限
              <input type="number" min={1} max={20} value={rules.t1_daily_cap}
                onChange={(e) => setRules({ ...rules, t1_daily_cap: Number(e.target.value) })} />
            </label>
            <label>
              安静开始
              <input
                value={rules.quiet_start}
                onChange={(e) =>
                  setRules({ ...rules, quiet_start: e.target.value })
                }
              />
            </label>
            <label>
              安静结束
              <input
                value={rules.quiet_end}
                onChange={(e) => setRules({ ...rules, quiet_end: e.target.value })}
              />
            </label>
            <button
              className="workspace-btn"
              onClick={async () => {
                await api("/delivery/rules", {
                  method: "PUT",
                  body: JSON.stringify(rules),
                });
                setNotice("送达规则与安静时段已更新。");
              }}
            >
              保存规则
            </button>
            <button
              className="workspace-btn"
              onClick={async () => {
                const res = await api("/delivery/preview?tier=T1");
                setPreviewJson(JSON.stringify(res, null, 2));
              }}
            >
              预览 T1 日报
            </button>
            <button
              className="workspace-btn"
              onClick={async () => {
                const res = await api("/delivery/preview?tier=T2");
                setPreviewJson(JSON.stringify(res, null, 2));
              }}
            >
              预览 T2 七段周报
            </button>
          </div>
          {previewJson && <pre className="workspace-original">{previewJson}</pre>}
        </div>
      )}

      {tab === "autonomy" && (
        <div className="workspace-stack">
          <section className="settings-panel workspace-form">
            <h2>自治模式</h2>
            <div className="workspace-two" role="group" aria-label="选择自治模式">
              {autonomyOptions.map(({ id, title, description }) => (
                <button key={id} type="button" className="settings-option" disabled={busy}
                  aria-pressed={autonomyMode === id} onClick={() => { if (id !== autonomyMode) void saveAutonomy(id); }}>
                  <strong>{title}</strong><span>{description}</span>
                </button>
              ))}
            </div>
          </section>

          <section className="settings-panel workspace-form">
          <h2>自动变更记录</h2>
          {autoLogs.length ? (
            autoLogs.map((log) => (
              <div key={log.id} className="workspace-row">
                <span className="workspace-fill">
                  <b>{log.summary}</b>
                  <small>{date(log.created_at)}</small>
                </span>
                {log.undone ? (
                  <StatusPill tone="neutral">已撤销</StatusPill>
                ) : (
                  <button
                    className="workspace-btn"
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true);
                      setError("");
                      try {
                        await api(`/autonomy/logs/${encodeURIComponent(log.id)}/undo`, { method: "POST", body: "{}" });
                        loadAll();
                      } catch (e) {
                        setError(message(e));
                      } finally {
                        setBusy(false);
                      }
                    }}
                  >
                    一键撤销
                  </button>
                )}
              </div>
            ))
          ) : (
            <Empty>暂无自动处理日志记录。</Empty>
          )}
          </section>
        </div>
      )}

      {tab === "mcp" && (
        <div className="workspace-stack">
          <div className="workspace-two settings-mcp-grid">
            <section className="settings-panel workspace-form">
              <h2>连接方式</h2>
              <dl className="settings-endpoints">
                <div><dt>stdio 命令</dt><dd><code>python3 -m mica.mcp_server</code></dd></div>
                <div><dt>工作目录</dt><dd><code>/home/he/mica/backend</code></dd></div>
                <div><dt>HTTP JSON-RPC</dt><dd><code>POST /api/v1/mcp</code></dd></div>
              </dl>
            </section>
            <form className="settings-panel workspace-form" onSubmit={runMcp}>
              <h2>调用只读工具</h2>
              <label>工具
                <select value={mcpQuery} onChange={(e) => { setMcpQuery(e.target.value); setMcpArg(""); setMcpResult(""); }}>
                  {mcpTools.map((tool) => <option key={tool.id} value={tool.id}>{tool.label} · {tool.id}</option>)}
                </select>
              </label>
              {mcpTool.field && <label>{mcpTool.input}
                <input required value={mcpArg} onChange={(e) => setMcpArg(e.target.value)} />
              </label>}
              <button className="workspace-primary" disabled={busy}>{busy ? "调用中…" : "调用工具"}</button>
            </form>
          </div>
          {mcpResult && <section className="settings-panel">
            <h2>调用结果</h2>
            <pre className="workspace-original">{mcpResult}</pre>
          </section>}
        </div>
      )}

      {tab === "storage" && (
        <div className="workspace-stack">
          <Tabs
            active={storageTab}
            items={storageTabs}
            onChange={setStorageTab}
            label="存储与备份分区"
          />
          {storageTab === "cleanup" && (
            <section className="settings-panel workspace-form" aria-label="清理">
              <CleanupPanel onDone={() => loadAll()} onNotice={(t) => setNotice(t)} onError={(t) => setError(t)} />
            </section>
          )}
          {storageTab === "backups" && (<>
          {storage && (
            <div className="workspace-probecard">
              <strong>
                CAS 对象 {storage.object_count} 个 · 孤儿可回收{" "}
                {storage.orphan_count} 个（{(storage.reclaimable_bytes / 1024).toFixed(1)} KB）
              </strong>
              <p className="workspace-note">
                当前总占用 {storage.total_mb} MB / 软限额 {storage.soft_limit_mb} MB / 硬限额{" "}
                {storage.hard_limit_mb} MB（状态：{storage.quota_status}）
              </p>
              <div className="workspace-actions" style={{ marginBottom: 0 }}>
                <button
                  className="workspace-btn"
                  onClick={async () => {
                    const plan = await api<NonNullable<typeof gcPlan>>(
                      "/storage/gc/preview",
                      { method: "POST", body: JSON.stringify({}) },
                    );
                    setGcPlan(plan);
                  }}
                >
                  预览安全 GC（只读 Dry-Run）
                </button>
                <button
                  className="workspace-primary"
                  disabled={backupBusy}
                  onClick={async () => {
                    setBackupBusy(true);
                    setNotice("");
                    try {
                      const res = await api<{ backup: { archive: string; files: number } }>(
                        "/storage/backups",
                        { method: "POST", body: JSON.stringify({}), timeoutMs: 600000 },
                      );
                      setNotice(
                        `已创建一致性协调备份（${res.backup.files} 个文件）：${res.backup.archive}`,
                      );
                      loadAll();
                    } catch (err) {
                      setError(`创建备份失败：${message(err)}`);
                    } finally {
                      setBackupBusy(false);
                    }
                  }}
                >
                  {backupBusy ? "正在压缩工作区…" : "立即创建协调备份"}
                </button>
              </div>
            </div>
          )}

          {gcPlan && (
            <div className="workspace-noteitem">
              <p>
                GC 计划 {gcPlan.id.slice(0, 8)}：发现 {gcPlan.candidate_count}{" "}
                个无引用孤儿对象（{(gcPlan.reclaim_bytes / 1024).toFixed(1)} KB）。
                {gcPlan.note}
              </p>
              {gcPlan.candidate_count > 0 && (
                <button
                  className="workspace-primary"
                  onClick={async () => {
                    try {
                      const res = await api<{ deleted_objects: number }>(
                        `/storage/gc/${gcPlan.id}/approve`,
                        {
                          method: "POST",
                          body: JSON.stringify({ confirm: true }),
                        },
                      );
                      setNotice(`独占维护窗口清理完成：移除 ${res.deleted_objects} 个孤儿对象。`);
                      setGcPlan(null);
                      loadAll();
                    } catch (err) {
                      setError(message(err));
                    }
                  }}
                >
                  获取独占维护锁并执行安全清理
                </button>
              )}
            </div>
          )}

          <h4>已有备份归档</h4>
          {backups.length ? (
            backups.map((b) => (
              <div key={b.name} className="workspace-row">
                <span className="workspace-fill">
                  <b>{b.name}</b>
                  <small>{(b.size_bytes / 1024).toFixed(1)} KB</small>
                </span>
                <button
                  className="workspace-btn"
                  onClick={async () => {
                    const r = await api<{ verified: { files: number } }>(
                      "/storage/backups/verify",
                      {
                        method: "POST",
                        body: JSON.stringify({ filename: b.name }),
                        timeoutMs: 600000,
                      },
                    );
                    setNotice(`备份校验通过：共 ${r.verified.files} 个文件完整无损。`);
                  }}
                >
                  校验完整性
                </button>
              </div>
            ))
          ) : (
            <Empty>backups/ 目录尚无工作区备份。</Empty>
          )}
          </>)}
        </div>
      )}
      </div>
    </section>
  );
}
