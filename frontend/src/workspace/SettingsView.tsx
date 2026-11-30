import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ArrowLeft } from "lucide-react";
import { api, date, message, parseApiKey } from "./api";
import { DiscoverySettings } from "./DiscoverySettings";
import { findPoolModel, importPoolModels, modelConnection, modelCredentialLabel } from "./modelPool";
import { OutputLanguageSettings } from "./OutputLanguageSettings";
import { settingsTabs } from "./routes";
import { SearchProviderSettings } from "./SearchProviderSettings";
import { BudgetSettings } from "./BudgetSettings";
import { WorkerSettings } from "./WorkerSettings";
import type { DiscoverySettingsTab, SettingsTab } from "./routes";
import type {
  DeliveryChannel,
  DomainPolicyConfig,
  DomainPromptsConfig,
  EnvKeyInfo,
  ModelPoolEntry,
  ModelPoolResponse,
  ModelTestResult,
  ProviderPreset,
} from "./types";
import { Empty, StatusPill, Tabs, WorkspacePageHeader } from "./ui";
import "./pages.css";

const modelTabs = [
  { id: "pool", label: "模型池" },
  { id: "add", label: "接入模型" },
  { id: "search", label: "搜索服务" },
  { id: "budget", label: "每日预算" },
] as const;

const modelParameterFields = [
  { key: "max_output_tokens", label: "最大输出 Token", min: 256, max: 65536 },
  { key: "timeout_seconds", label: "请求超时（秒）", min: 5, max: 600 },
] as const;
type ModelParameter = (typeof modelParameterFields)[number]["key"];

const promptFields = [
  { key: "source_discovery", label: "来源推荐与搜索", hint: "决定要查找的权威来源类型和公开检索词风格。" },
  { key: "digest_filter", label: "情报预处理降噪", hint: "用于判断领域相关性和核心指标/证据提纯标准。" },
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
}: {
  tab: SettingsTab;
  discoveryTab: DiscoverySettingsTab;
  onTabChange: (tab: SettingsTab, discoveryTab?: DiscoverySettingsTab) => void;
  backHref?: string;
  domains: string[];
  onChanged: () => void;
}) {
  const [modelTab, setModelTab] = useState<(typeof modelTabs)[number]["id"]>("pool");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadedOtherTabs, setLoadedOtherTabs] = useState(false);

  // 多模型池与动态发现
  const [poolModels, setPoolModels] = useState<ModelPoolEntry[]>([]);
  const [poolParameters, setPoolParameters] = useState<Record<string, Partial<Record<ModelParameter, string>>>>({});
  const [activeModelUid, setActiveModelUid] = useState("");
  const [poolRevision, setPoolRevision] = useState("");
  const [presets, setPresets] = useState<ProviderPreset[]>([]);
  const [availableEnvs, setAvailableEnvs] = useState<EnvKeyInfo[]>([]);
  const [envBaseUrl, setEnvBaseUrl] = useState("");
  const [discProvider, setDiscProvider] = useState("bigmodel");
  const [discProtocol, setDiscProtocol] = useState<"" | "openai" | "anthropic" | "ollama">("");
  const [discBaseUrl, setDiscBaseUrl] = useState("https://open.bigmodel.cn/api/anthropic");
  const [discKeyInput, setDiscKeyInput] = useState("$BIGMODEL_API_KEY");
  const [showKey, setShowKey] = useState(false);
  const [discovered, setDiscovered] = useState<string[]>([]);
  const [discFilter, setDiscFilter] = useState("");
  const [discBusy, setDiscBusy] = useState(false);
  const [manualModelId, setManualModelId] = useState("");
  const [testResults, setTestResults] = useState<Record<string, ModelTestResult>>({});
  const [testingUid, setTestingUid] = useState("");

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
      api<{ backups: typeof backups }>("/storage/backups"),
    ])
      .then(([mp, dp, u, ch, dr, au, al, st, bk]) => {
        setPoolModels(mp.models || []);
        setPoolParameters({});
        setActiveModelUid(mp.active_model_uid || mp.models?.[0]?.uid || "");
        setPoolRevision(mp.revision_id);
        setPresets(mp.presets || []);
        setAvailableEnvs(mp.available_envs || []);
        setEnvBaseUrl(mp.env_base_url || "");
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
      })
      .catch((e) => setError(message(e)));
  };

  useEffect(() => {
    if (tab !== "discovery" && tab !== "language" && tab !== "workers" && !loadedOtherTabs) {
      setLoadedOtherTabs(true);
      loadAll();
    }
  }, [tab, loadedOtherTabs]);

  const connection = modelConnection(discProvider, discProtocol, discBaseUrl, discKeyInput);

  const pickPreset = (p: ProviderPreset) => {
    setDiscProvider(p.provider);
    setDiscProtocol(p.protocol);
    setDiscBaseUrl(p.base_url);
    if (p.default_env) {
      setDiscKeyInput(`$${p.default_env}`);
    } else if (p.protocol === "ollama") {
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
    const result = importPoolModels(poolModels, connection, ids);
    setPoolModels(result.models);
    if (!activeModelUid && result.firstUid) setActiveModelUid(result.firstUid);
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
      const saved = await api<ModelPoolResponse>("/models/pool", {
        method: "PUT",
        body: JSON.stringify({
          models,
          active_model_uid: activeModelUid,
          revision_id: poolRevision,
        }),
      });
      setPoolModels(saved.models);
      setPoolParameters({});
      setActiveModelUid(saved.active_model_uid);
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
          openModels={() => selectTab("models")}
          openPrompts={() => selectTab("prompts")}
        />
      )}
      {tab === "language" && <OutputLanguageSettings onChanged={onChanged} openModels={() => selectTab("models")} />}
      {tab === "workers" && <WorkerSettings onChanged={onChanged} />}

      {tab === "models" && (
        <div className="workspace-stack">
          {budget && modelTab !== "budget" && <dl className="settings-budget" aria-label="今日使用量">
            {([["model", "模型调用"], ["search", "搜索"], ["feed", "公开来源抓取"]] as const).map(([key, label]) => (
              <div key={key}>
                <dt>{label}</dt>
                <dd>{budget[key].used} <small> / {budget[key].cap}</small></dd>
                <progress aria-label={label} value={budget[key].used} max={Math.max(1, budget[key].cap)} />
              </div>
            ))}
          </dl>}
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
              {envBaseUrl && (
                <button
                  type="button"
                  className="model-chip"
                  onClick={() => {
                    setDiscProvider("openai_compat");
                    setDiscProtocol("openai");
                    setDiscBaseUrl(envBaseUrl);
                    if (
                      availableEnvs.some(
                        (e) => e.name === "OPENAI_COMPAT_API_KEY",
                      )
                    ) {
                      setDiscKeyInput("$OPENAI_COMPAT_API_KEY");
                    }
                  }}
                >
                  环境变量 OPENAI_COMPAT_BASE_URL
                </button>
              )}
            </div>

            {availableEnvs.length > 0 && (
              <div className="model-chiprow">
                <span className="workspace-note">已检测到可用 Key 环境变量（点击引用）：</span>
                {availableEnvs.map((env) => (
                  <button
                    key={env.name}
                    type="button"
                    className={
                      discKeyInput.trim() === `$${env.name}`
                        ? "model-chip active"
                        : "model-chip"
                    }
                    onClick={() => setDiscKeyInput(`$${env.name}`)}
                  >
                    ${env.name} ({env.masked})
                  </button>
                ))}
              </div>
            )}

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
                API Key 或 $环境变量名（如 $BIGMODEL_API_KEY）
                <div className="model-keybox">
                  <input
                    type={showKey ? "text" : "password"}
                    value={discKeyInput}
                    onChange={(e) => setDiscKeyInput(e.target.value)}
                    placeholder="$BIGMODEL_API_KEY 或 sk-..."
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
              <button type="button" className="workspace-btn" onClick={() => setModelTab("pool")}>查看模型池</button>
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
                          <strong>{m.model_id}</strong>
                        </label>
                        <StatusPill tone={m.enabled ? "ok" : "neutral"}>
                          {m.protocol}
                        </StatusPill>
                        </div>
                        <span className="workspace-note">
                          {modelCredentialLabel(m, poolModels)}
                        </span>
                        <span className="workspace-note settings-model-url">{m.base_url}</span>
                      </div>
                      <div className="settings-model-controls">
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
          </section>}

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
        <form className="settings-panel workspace-form" onSubmit={saveDomainPrompts}>
          <div className="workspace-toolbar">
            <div className="workspace-fill">
              <h2>关键词与处理规则</h2>
              <p className="workspace-note">
                {genDomains.length > 0 ? `适用领域 · ${genDomains.join("、")}` : "此处配置跨领域的默认规则。"}
              </p>
            </div>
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

          <div className="workspace-two settings-prompt-fields">
            {promptFields.map(({ key, label, hint }) => (
              <label key={key}>{label}
                <small>{hint}</small>
                <textarea rows={4} maxLength={4000} value={domainPrompts[key] || ""}
                  onChange={(event) => setDomainPrompts({ ...domainPrompts, [key]: event.target.value })} />
              </label>
            ))}
          </div>

          <div className="workspace-card" style={{ padding: "14px 16px" }}>
            <h3 style={{ margin: "0 0 6px", fontSize: 15 }}>高级降噪、学术深挖与工坊策略微调</h3>
            <p className="workspace-note" style={{ marginTop: 0 }}>
              无硬编码行业限定：医学、科研、工程、金融或法务用户均可直接在此调整降噪阈值、学术检索源、审计及格线和文体模板。
            </p>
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
                    <label key={k} style={{ fontSize: 12 }}>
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

          <div className="workspace-actions">
            <button className="workspace-primary" disabled={busy || promptsGenBusy}>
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
                  onClick={async () => {
                    const res = await api<{ backup: { archive: string; files: number } }>(
                      "/storage/backups",
                      { method: "POST", body: JSON.stringify({}) },
                    );
                    setNotice(
                      `已创建一致性协调备份（${res.backup.files} 个文件）：${res.backup.archive}`,
                    );
                    loadAll();
                  }}
                >
                  立即创建协调备份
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
        </div>
      )}
      </div>
    </section>
  );
}
