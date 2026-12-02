import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { DiscoveryProfileEditor } from "./DiscoveryProfileEditor";
import type { DiscoveryDirection } from "./DiscoveryProfileEditor";
import { api, itemStatusLabels, kinds, message, parseApiKey } from "./api";
import { adapterLabels } from "./discoveryDisplay";
import { findPoolModel, importPoolModels, modelChoiceLabel, modelConnection, modelKeyStatusLabel } from "./modelPool";
import { settingsLocation } from "./routes";
import type {
  CatalogDomain,
  DiscoveryQuerySuggestion,
  ModelPoolEntry,
  ModelPoolResponse,
  ModelTestResult,
  Output,
  ProviderPreset,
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
export type CandidateSource = {
  id: string;
  title: string;
  url: string;
  domain: string;
  adapter: "rss" | "web" | "academic_arxiv" | "git_releases" | "tavily_search";
  interval_hours: number;
  keywords?: string[];
  reason: string;
  selected: boolean;
  origin: "builtin_catalog" | "ai_recommended" | "manual";
};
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
  suggest_meta?: { model_uid?: string; raw_count?: number; accepted_count?: number };
  configured_sources?: { id: string; title: string; status: string }[];
  skipped_sources?: { url: string; reason: string }[];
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
const labels = ["配置大模型", "描述人物画像", "确认人物画像", "知识源与资料", "确认启用"];
const statuses: Record<string, string> = itemStatusLabels;

const readDomains = (text: string) => [...new Set(text.split(/[、，,\n]/).map((item) => item.trim()).filter(Boolean))];

async function llmPost<T>(path: string, body: unknown): Promise<T> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 90000);
  try {
    const res = await fetch("/api/v1" + path, {
      method: "POST",
      credentials: "same-origin",
      signal: controller.signal,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => null);
    if (!res.ok || data?.ok === false) {
      throw new Error(data?.error || `请求失败 (${res.status})`);
    }
    return data as T;
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") {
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
  const [editing, setEditing] = useState(false);
  const [querySuggestion, setQuerySuggestion] = useState<DiscoveryQuerySuggestion>();
  const [step, setStep] = useState(0);
  const [profile, setProfile] = useState<Persona>(blank);
  const [domainText, setDomainText] = useState("");
  const [candidateSources, setCandidateSources] = useState<CandidateSource[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [autonomyMode, setAutonomyMode] = useState<"auto_default" | "manual_strict">(
    "auto_default",
  );
  const [light, setLight] = useState(() => {
    try {
      return localStorage.getItem("mica-theme") === "light";
    } catch {
      return false;
    }
  });

  // Step 0：大模型发现与选择状态
  const [poolModels, setPoolModels] = useState<ModelPoolEntry[]>([]);
  const [activeModelUid, setActiveModelUid] = useState("");
  const [poolRevision, setPoolRevision] = useState("");
  const [presets, setPresets] = useState<ProviderPreset[]>([]);
  const [discProvider, setDiscProvider] = useState("bigmodel");
  const [discProtocol, setDiscProtocol] = useState<"" | "openai" | "anthropic" | "ollama">("");
  const [discBaseUrl, setDiscBaseUrl] = useState("https://open.bigmodel.cn/api/anthropic");
  const [discKeyInput, setDiscKeyInput] = useState("");
  const [discovered, setDiscovered] = useState<string[]>([]);
  const [discBusy, setDiscBusy] = useState(false);
  const [manualModelId, setManualModelId] = useState("");
  const [modelTestMsg, setModelTestMsg] = useState("");

  // Step 2/3：内置领域目录与预设关键词
  const [catalogDomains, setCatalogDomains] = useState<CatalogDomain[]>([]);
  const [presetKeywords, setPresetKeywords] = useState<string[]>([]);
  const [selectedKeywords, setSelectedKeywords] = useState<string[]>([]);
  const [excludeKeywords, setExcludeKeywords] = useState<string[]>([]);
  const [keywordsEdited, setKeywordsEdited] = useState(false);
  const [newKwInput, setNewKwInput] = useState("");
  const [srcTitle, setSrcTitle] = useState("");
  const [srcUrl, setSrcUrl] = useState("");
  const [srcAdapter, setSrcAdapter] = useState<CandidateSource["adapter"]>("rss");
  const [srcDomain, setSrcDomain] = useState("");
  const [srcKeywords, setSrcKeywords] = useState("");
  const [suggestBusy, setSuggestBusy] = useState(false);
  const autoCatalogRef = useRef("");

  const toggleTheme = () => setLight((theme) => !theme);

  const adopt = useCallback(
    (data: Snapshot, opts?: { keepStep?: boolean }) => {
      setSnapshot(data);
      const p = data.draft?.profile ?? data.active?.profile ?? blank;
      setProfile(p);
      setDomainText(p.domains.join("、"));
      setSrcDomain((prev) => (prev && p.domains.includes(prev) ? prev : p.domains[0] || ""));
      if (Array.isArray(data.recommended_sources)) {
        setCandidateSources(data.recommended_sources);
      }
      if (!opts?.keepStep) {
        setStep(
          data.draft
            ? { profile: 2, materials: 3, review: 4 }[data.draft.stage]
            : data.active
              ? 2
              : 0,
        );
      }
    },
    [],
  );

  const loadEnvAndPool = useCallback(async () => {
    try {
      const [mp, cd] = await Promise.all([
        api<ModelPoolResponse>("/models/pool"),
        api<{ domains: CatalogDomain[] }>("/catalog/domains").catch(() => ({ domains: [] })),
      ]);
      const models = mp.models || [];
      setPoolModels(models);
      setActiveModelUid(mp.active_model_uid || models[0]?.uid || "");
      setPoolRevision(mp.revision_id);
      setPresets(mp.presets || []);
      setCatalogDomains(cd.domains || []);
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
        api<{ value: { high_keywords: string[] } }>("/settings/prompts"),
        loadEnvAndPool(),
      ]);
      const keywords = onb.active ? prompts.value.high_keywords : [];
      setPresetKeywords(keywords);
      setSelectedKeywords(keywords);
      setKeywordsEdited(false);
      adopt(onb);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }, [adopt, loadEnvAndPool]);

  useEffect(() => {
    void load();
  }, [load]);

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

  const enabledModels = poolModels.filter((m) => m.enabled);
  const activeModel = enabledModels.find((model) => model.uid === activeModelUid) || enabledModels[0];
  const revision = snapshot?.draft?.revision_id ?? snapshot?.active?.revision_id ?? null;
  const selectedSources = candidateSources.filter((s) => s.selected);

  const connection = modelConnection(discProvider, discProtocol, discBaseUrl, discKeyInput);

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
      const res = await api<{ ok: boolean; models: string[]; error?: string }>(
        "/models/discover",
        {
          method: "POST",
          body: JSON.stringify({
            base_url: discBaseUrl.trim(),
            protocol: discProtocol,
            api_key: k.api_key,
            api_key_env: k.api_key_env,
          }),
        },
      );
      if (!res.ok) {
        setError(res.error || "探测可用模型失败");
        setDiscovered([]);
        return;
      }
      setDiscovered(res.models || []);
      setNotice(`发现 ${res.models.length} 个可用模型，请点击模型名称加入并保存。`);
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
        }),
      });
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

  const saveModelPoolAndNext = async (goNext: boolean) => {
    if (!poolRevision) {
      setError("模型池尚未加载，请重新进入配置。");
      return;
    }
    await run(async () => {
      const res = await api<ModelPoolResponse>("/models/pool", {
        method: "PUT",
        body: JSON.stringify({
          models: poolModels,
          active_model_uid: activeModelUid || poolModels[0]?.uid || "",
          revision_id: poolRevision,
        }),
      });
      setPoolModels(res.models || []);
      setActiveModelUid(res.active_model_uid || "");
      setPoolRevision(res.revision_id);
      setNotice("大模型配置已保存生效。");
      if (goNext) setStep(1);
    });
  };

  const matchBuiltinCatalog = useCallback(
    async (explicitDomains?: string[]) => {
      const targetDomains = explicitDomains?.length ? explicitDomains : profile.domains;
      if (!targetDomains.length) return;
      try {
        const res = await api<{
          sources: CandidateSource[];
          preset_keywords: string[];
          exclude_keywords: string[];
        }>("/catalog/match", {
          method: "POST",
          body: JSON.stringify({ domains: targetDomains }),
        });
        const kws = res.preset_keywords || [];
        setPresetKeywords([...new Set([...selectedKeywords, ...kws])]);
        if (!snapshot?.active) {
          setSelectedKeywords((prev) => (prev.length || keywordsEdited ? prev : kws));
          setExcludeKeywords(res.exclude_keywords || []);
        }
        setCandidateSources((prev) => {
          const seen = new Set(prev.map((x) => x.url));
          const merged = [...prev];
          for (const s of res.sources || []) {
            if (!seen.has(s.url)) {
              seen.add(s.url);
              merged.push(s);
            }
          }
          return merged;
        });
        if (res.sources?.length) {
          setNotice(
            `已按所选领域零成本匹配 ${res.sources.length} 个内置权威知识源与 ${kws.length} 个预设关键词（未消耗模型 Token）。`,
          );
        }
      } catch (e) {
        setError(message(e));
      }
    },
    [keywordsEdited, profile.domains, selectedKeywords, snapshot?.active],
  );

  const suggestSources = useCallback(async () => {
    setSuggestBusy(true);
    setError("");
    setNotice("");
    try {
      const data = await llmPost<Snapshot>("/onboarding/suggest-sources", {
        revision_id: revision,
      });
      adopt(data, { keepStep: true });
      setNotice(
        `大模型（${data.suggest_meta?.model_uid || "默认模型"}）已补充推荐 ${data.suggest_meta?.accepted_count ?? 0} 个知识源；请勾选确认后进入下一步。`,
      );
    } catch (e) {
      setError(message(e));
    } finally {
      setSuggestBusy(false);
    }
  }, [adopt, revision]);

  useEffect(() => {
    const key = `${revision || "active"}:${profile.domains.join(",")}`;
    if (
      step === 3 &&
      profile.domains.length > 0 &&
      candidateSources.length === 0 &&
      autoCatalogRef.current !== key
    ) {
      autoCatalogRef.current = key;
      void matchBuiltinCatalog();
    }
  }, [candidateSources.length, matchBuiltinCatalog, profile.domains, revision, step]);

  const addManualSource = () => {
    const title = srcTitle.trim();
    const rawUrl = srcUrl.trim();
    if (!title || !rawUrl) {
      setError("请填写知识源标题和地址，或输入公开检索词。");
      return;
    }
    const url =
      srcAdapter === "tavily_search" && !/^https?:\/\//i.test(rawUrl)
        ? `https://api.tavily.com/search?q=${encodeURIComponent(rawUrl)}&topic=news`
        : rawUrl;
    if (candidateSources.some((s) => s.url === url)) {
      setError("该知识源 URL 已在候选列表中。");
      return;
    }
    const domain = srcDomain || profile.domains[0] || "未分类";
    const kws = srcKeywords
      .split(/[、，,\n]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    setCandidateSources((prev) => [
      ...prev,
      {
        id: `manual-${Date.now()}`,
        title,
        url,
        domain,
        adapter: srcAdapter,
        interval_hours: 24,
        keywords: kws,
        reason: "用户手动补充",
        selected: true,
        origin: "manual",
      },
    ]);
    setSrcTitle("");
    setSrcUrl("");
    setSrcKeywords("");
    setError("");
  };

  async function interpretProfile(editing: boolean) {
    const domains = readDomains(domainText);
    const data = await llmPost<Snapshot>("/onboarding/interpret", {
      description: profile.description,
      calibration_context: profile.calibration_context || "",
      calibration_question: profile.calibration_question || "",
      calibration_answer: profile.calibration_answer || "",
      revision_id: revision,
      ...(editing ? { profile: {
        ...profile, domains,
        discovery_directions: (profile.discovery_directions || []).filter((direction) =>
          direction.name.trim() && domains.includes(direction.domain)),
      } } : {}),
    });
    adopt(data);
    setNotice(data.interpret_meta?.mode === "llm"
      ? "已结合输入整理发现方向，请核对建议和依据。"
      : data.interpret_meta?.reason || "已按本地规则整理，请补充希望跟踪的方向。");
  }

  const calibrationContext = (
    <label className="onb-question">
      代表性材料摘录或摘要（选填）
      <textarea rows={3} maxLength={6000} value={profile.calibration_context || ""}
        placeholder="贴一段能说明你想追踪什么的文章或项目复盘"
        onChange={(event) => update("calibration_context", event.target.value)} />
      <span className="onb-muted">材料保存在本机，只交给已配置为私有边界的模型解析。</span>
    </label>
  );

  const submit = (e: FormEvent) => {
    e.preventDefault();
    void run(async () => {
      if (step === 0) {
        if (poolModels.length > 0) {
          await saveModelPoolAndNext(true);
        } else {
          setStep(1);
        }
        return;
      }
      if (step === 1) {
        await interpretProfile(false);
        return;
      }
      if (step === 2) {
        const domains = readDomains(domainText);
        adopt(
          await api<Snapshot>("/onboarding/draft", {
            method: "PUT",
            body: JSON.stringify({
              profile: {
                ...profile,
                domains,
                discovery_directions: (profile.discovery_directions || []).filter((direction) => domains.includes(direction.domain)),
              },
              revision_id: revision,
            }),
          }),
        );
        return;
      }
      if (step === 3) {
        adopt(
          await api<Snapshot>("/onboarding/review", {
            method: "POST",
            body: JSON.stringify({
              revision_id: revision,
              sources: candidateSources,
            }),
          }),
        );
        return;
      }
      if (step === 4) {
        const activated = await api<Snapshot>("/onboarding/activate", {
          method: "POST",
          body: JSON.stringify({
            revision_id: revision,
            ...(!snapshot?.active || keywordsEdited ? { high_keywords: selectedKeywords } : {}),
            ...(!snapshot?.active ? { exclude_keywords: excludeKeywords } : {}),
          }),
        });
        await api("/autonomy", {
          method: "PUT",
          body: JSON.stringify({ mode: autonomyMode }),
        }).catch(() => null);
        adopt(activated, { keepStep: true });
        setEditing(Boolean(activated.configured_sources?.some((source) => source.status !== "active")
          || activated.skipped_sources?.length));
      }
    });
  };

  const update = <K extends keyof Persona>(key: K, value: Persona[K]) =>
    setProfile((p) => ({ ...p, [key]: value }));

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

  if (snapshot?.active && !editing)
    return (
      <>
        {children({
          configuration: snapshot.active,
          light,
          toggleTheme,
          openProfile: (suggestion) => {
            autoCatalogRef.current = "";
            setQuerySuggestion(suggestion);
            setEditing(true);
            void load().then(() => {
              if (suggestion) setStep(2);
            });
          },
        })}
      </>
    );

  const registered = snapshot?.configured_sources?.filter((source) => source.status !== "active") || [];
  const skipped = snapshot?.skipped_sources || [];

  return (
    <div className="mica-onboarding">
      <header className="onb-header">
        <a className="onb-brand" href="/" aria-label="Mica 首页">
          <MicaLogoMark size={26} />
          <span className="onb-brand-name">mica</span>
          <span className="onb-brand-sub">Personal AI Think Tank</span>
        </a>
        <button type="button" onClick={toggleTheme}>
          {light ? "深色模式" : "浅色模式"}
        </button>
      </header>
      <main className="onb-main">
        <div className="onb-intro">
          <h1>
            {step === 0
              ? "先配置推理大模型"
              : step === 1
                ? "描述你的人物画像"
                : labels[step]}
          </h1>
          <p>
            {step === 0
              ? "大模型用于创作台 AI 改稿及小众领域扩展；内置知识源与关键词筛选零 Token 成本即可工作。"
              : step === 1
                ? "写明你是谁、关注哪些领域与希望解决的问题，也可在下一步直接点选内置领域目录。"
                : "人物画像与候选知识源均先存为草案，最终确认后才正式配置与生效。"}
          </p>
        </div>
        <ol className="onb-steps" aria-label="配置进度">
          {labels.map((label, index) => {
            const reachable =
              index <= 1 ||
              ((index === 2 || index === 3) &&
                (profile.domains.length > 0 || Boolean(snapshot?.draft || snapshot?.active))) ||
              (index === 4 && snapshot?.draft?.stage === "review");
            return (
              <li key={label} aria-current={step === index ? "step" : undefined}>
                <button
                  type="button"
                  className="onb-stepbtn"
                  disabled={busy || !reachable}
                  onClick={() => setStep(index)}
                >
                  <span>{index + 1}</span>
                  {label}
                </button>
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
          {registered.length > 0 || skipped.length > 0 ? (
            <div className="onb-discovery-preview">
              <h2>画像已生效</h2>
              {registered.length > 0 && (
                <>
                  <p>以下来源已登记。可在知识源管理完成试采和启用。</p>
                  <ul>{registered.map((source) => <li key={source.id}>{source.title}</li>)}</ul>
                </>
              )}
              {skipped.length > 0 && (
                <>
                  <p>以下来源暂未登记。</p>
                  <ul>
                    {skipped.map((source) => <li key={source.url}>{source.url} · {source.reason}</li>)}
                  </ul>
                </>
              )}
              <div className="onb-actions">
                {skipped.length > 0 && (
                  <button type="button" disabled={busy} onClick={() => void run(async () => {
                    const result = await api<Snapshot>("/onboarding/activate", {
                      method: "POST",
                      body: JSON.stringify({ revision_id: snapshot?.active?.revision_id }),
                    });
                    adopt(result, { keepStep: true });
                    if (!result.configured_sources?.some((source) => source.status !== "active")
                        && !result.skipped_sources?.length) setEditing(false);
                  })}>重试登记</button>
                )}
                <button className="onb-primary" type="button" disabled={busy} onClick={() => {
                  window.location.hash = settingsLocation("discovery", "sources");
                  setEditing(false);
                }}>前往知识源管理</button>
              </div>
            </div>
          ) : !snapshot ? (
            <div className="onb-loading" role="status">
              {busy ? "正在读取本机配置…" : "尚未读取到配置，请重新载入。"}
            </div>
          ) : (
            <>
              {snapshot.draft && <p className="onb-saved">已保存到本机草案</p>}

              {step === 3 && (
                <div className="onb-sourcebox">
                  <div className="onb-sourcehead">
                    <div>
                      <h2>1. 内置权威知识源与关键词筛选（零模型开销）</h2>
                      <p className="onb-muted">
                        根据你选定的领域直接匹配内置权威来源与预设关键词；每条来源可设置专属过滤词，仅勾选确认后在最后一步写入系统。
                      </p>
                    </div>
                    <div className="onb-inlinebtns">
                      <button
                        type="button"
                        className="onb-primary"
                        disabled={busy}
                        onClick={() => void matchBuiltinCatalog()}
                      >
                        匹配内置权威源
                      </button>
                      <button
                        type="button"
                        disabled={suggestBusy || busy || enabledModels.length === 0}
                        onClick={() => void suggestSources()}
                        title={
                          enabledModels.length === 0
                            ? "未启用大模型时可直接使用内置精选源与手动添加"
                            : "仅在你希望扩展小众/新颖来源时调用大模型"
                        }
                      >
                        {suggestBusy ? "大模型补充推荐中..." : "AI 补充推荐 (耗Token)"}
                      </button>
                    </div>
                  </div>

                  {presetKeywords.length > 0 && (
                    <div className="onb-sourceitem" style={{ marginBottom: 14 }}>
                      <strong>关注关键词（用于筛选、排序与寻源建议）</strong>
                      <div className="onb-chiprow" style={{ marginTop: 8, marginBottom: 8 }}>
                        {presetKeywords.map((kw) => {
                          const picked = selectedKeywords.includes(kw);
                          return (
                            <button
                              key={kw}
                              type="button"
                              className={picked ? "onb-chip active" : "onb-chip"}
                              onClick={() => {
                                setKeywordsEdited(true);
                                setSelectedKeywords((prev) =>
                                  prev.includes(kw)
                                    ? prev.filter((x) => x !== kw)
                                    : [...prev, kw],
                                );
                              }}
                            >
                              {picked ? "✓ " : "+ "}
                              {kw}
                            </button>
                          );
                        })}
                      </div>
                      <div className="onb-inlinebtns">
                        <input
                          style={{ flex: 1, minWidth: 160 }}
                          value={newKwInput}
                          onChange={(e) => setNewKwInput(e.target.value)}
                          placeholder="追加自定义关键词（回车或点击加入）"
                        />
                        <button
                          type="button"
                          onClick={() => {
                            const kw = newKwInput.trim();
                            if (!kw) return;
                            if (!presetKeywords.includes(kw))
                              setPresetKeywords((prev) => [...prev, kw]);
                            if (!selectedKeywords.includes(kw)) {
                              setKeywordsEdited(true);
                              setSelectedKeywords((prev) => [...prev, kw]);
                            }
                            setNewKwInput("");
                          }}
                        >
                          加入关键词
                        </button>
                        {selectedKeywords.length > 0 && (
                          <button
                            type="button"
                            onClick={() => {
                              const q = selectedKeywords.slice(0, 6).join(" ");
                              const url = `https://api.tavily.com/search?q=${encodeURIComponent(q)}&topic=news`;
                              if (candidateSources.some((s) => s.url === url)) return;
                              setCandidateSources((prev) => [
                                ...prev,
                                {
                                  id: `kw-tavily-${Date.now()}`,
                                  title: `关键词追踪（${selectedKeywords.slice(0, 3).join(" / ")}）`,
                                  url,
                                  domain: profile.domains[0] || "未分类",
                                  adapter: "tavily_search",
                                  interval_hours: 24,
                                  keywords: selectedKeywords.slice(0, 8),
                                  reason: "跟踪你选中的公开关键词",
                                  selected: true,
                                  origin: "manual",
                                },
                              ]);
                            }}
                          >
                            添加为网页搜索源
                          </button>
                        )}
                      </div>
                    </div>
                  )}

                  {snapshot.existing_sources && snapshot.existing_sources.length > 0 && (
                    <p className="onb-notice">
                      系统当前已登记 {snapshot.existing_sources.length} 个知识源：
                      {snapshot.existing_sources
                        .slice(0, 5)
                        .map((s) => s.title)
                        .join("、")}
                      {snapshot.existing_sources.length > 5 ? " 等" : ""}
                    </p>
                  )}

                  {candidateSources.length === 0 ? (
                    <p className="onb-muted">
                      尚无候选知识源。请点击上方「由大模型推荐知识源」或在下方手动添加。
                    </p>
                  ) : (
                    <div className="onb-sourcelist">
                      {candidateSources.map((src, idx) => (
                        <div
                          key={src.id || src.url}
                          className={src.selected ? "onb-sourceitem checked" : "onb-sourceitem"}
                        >
                          <label className="onb-sourcecheck">
                            <input
                              type="checkbox"
                              checked={src.selected}
                              onChange={(e) =>
                                setCandidateSources((prev) =>
                                  prev.map((x, i) =>
                                    i === idx ? { ...x, selected: e.target.checked } : x,
                                  ),
                                )
                              }
                            />
                            <strong>{src.title}</strong>
                          </label>
                          <div className="onb-sourcemeta">
                            <span>{src.domain}</span>
                            <span>{adapterLabels[src.adapter]}</span>
                            <span>
                              {src.origin === "builtin_catalog"
                                ? "内置精选"
                                : src.origin === "ai_recommended"
                                  ? "AI 补充"
                                  : "手动"}
                            </span>
                          </div>
                          <small className="onb-sourceurl">{src.url}</small>
                          {src.reason && <p className="onb-sourcereason">{src.reason}</p>}
                          <label className="onb-muted" style={{ marginTop: 4 }}>
                            源专属过滤关键词（可选，顿号/逗号分隔）：
                            <input
                              value={(src.keywords || []).join("、")}
                              onChange={(e) => {
                                const kws = e.target.value
                                  .split(/[、，,\n]+/)
                                  .map((x) => x.trim())
                                  .filter(Boolean);
                                setCandidateSources((prev) =>
                                  prev.map((x, i) => (i === idx ? { ...x, keywords: kws } : x)),
                                );
                              }}
                              placeholder="留空则采集全部条目；填写后优先过滤命中关键词的条目"
                            />
                          </label>
                          <div className="onb-inlinebtns">
                            <button
                              type="button"
                              onClick={() =>
                                setCandidateSources((prev) => prev.filter((_, i) => i !== idx))
                              }
                            >
                              移除
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="onb-manualsrc">
                    <h3>手动补充候选知识源</h3>
                    <div className="onb-grid">
                      <label>
                        来源名称
                        <input
                          value={srcTitle}
                          onChange={(e) => setSrcTitle(e.target.value)}
                          placeholder="如：OIF Official News / arXiv cs.NI"
                        />
                      </label>
                      <label>
                        {srcAdapter === "tavily_search" ? "检索词或 HTTPS 地址" : "公开 HTTPS 地址"}
                        <input
                          value={srcUrl}
                          onChange={(e) => setSrcUrl(e.target.value)}
                          placeholder={
                            srcAdapter === "tavily_search"
                              ? "直接填关键词，如：NSCLC EGFR trial"
                              : "https://..."
                          }
                        />
                      </label>
                    </div>
                    <div className="onb-grid">
                      <label>
                        采集协议
                        <select
                          value={srcAdapter}
                          onChange={(e) =>
                            setSrcAdapter(e.target.value as CandidateSource["adapter"])
                          }
                        >
                          <option value="rss">RSS / Atom</option>
                          <option value="tavily_search">{adapterLabels.tavily_search}</option>
                          <option value="web">网页列表监控</option>
                          <option value="academic_arxiv">arXiv 学术检索</option>
                          <option value="git_releases">GitHub Releases</option>
                        </select>
                      </label>
                      <label>
                        归属领域
                        <select
                          value={srcDomain || profile.domains[0] || ""}
                          onChange={(e) => setSrcDomain(e.target.value)}
                        >
                          {profile.domains.map((d) => (
                            <option key={d} value={d}>
                              {d}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>
                    <label>
                      源过滤关键词（可选，顿号/逗号分隔）
                      <input
                        value={srcKeywords}
                        onChange={(e) => setSrcKeywords(e.target.value)}
                        placeholder="如：SerDes、CPO、224G"
                      />
                    </label>
                    <button type="button" onClick={addManualSource}>
                      加入待确认知识源列表
                    </button>
                  </div>

                  <hr className="onb-divider" />
                  <h2>2. 导入已有本机资料（可选）</h2>
                  <p className="onb-muted">
                    导入网页、Markdown、PDF、Word 等资料，原文件保留在本机库供后续核对。
                  </p>
                  <form onSubmit={importFile} className="onb-fields">
                    <fieldset disabled={busy}>
                      <label>
                        本机文件
                        <input
                          required
                          name="file"
                          type="file"
                          accept=".pdf,.md,.txt,.rst,.adoc,.docx,.html,.htm"
                        />
                      </label>
                      <div className="onb-grid">
                        <label>
                          资料标题
                          <input name="title" maxLength={300} placeholder="默认使用文件名" />
                        </label>
                        <label>
                          所属领域
                          <select required name="domain" defaultValue={profile.domains[0] ?? ""}>
                            {profile.domains.map((d) => (
                              <option key={d}>{d}</option>
                            ))}
                          </select>
                        </label>
                      </div>
                      <button type="submit" className="onb-primary">
                        {busy ? "正在处理…" : "导入本机知识库"}
                      </button>
                    </fieldset>
                  </form>
                </div>
              )}

              <form onSubmit={submit} className="onb-fields">
                <fieldset disabled={busy}>
                  {step === 0 && (
                    <>
                      {activeModel && (
                        <div className="onb-local" style={{ marginBottom: 18 }}>
                          <strong>
                            已检测到 {enabledModels.length} 个可用大模型 · 当前默认：
                            {modelChoiceLabel(activeModel, enabledModels)}
                          </strong>
                          <p>
                            可以直接点击底部「保存并继续：描述人物画像」，或下方增选/切换默认模型。
                          </p>
                        </div>
                      )}

                      {presets.length > 0 && (
                        <div className="onb-chiprow">
                          <span className="onb-muted">厂商预设：</span>
                          {presets.slice(0, 6).map((p) => (
                            <button
                              key={p.id}
                              type="button"
                              className={discBaseUrl === p.base_url ? "onb-chip active" : "onb-chip"}
                              onClick={() => {
                                setDiscProvider(p.provider);
                                setDiscProtocol(p.protocol);
                                setDiscBaseUrl(p.base_url);
                                if (p.protocol === "ollama") setDiscKeyInput("");
                              }}
                            >
                              {p.name}
                            </button>
                          ))}
                        </div>
                      )}

                      <div className="onb-grid">
                        <label>
                          模型服务 Base URL
                          <input
                            value={discBaseUrl}
                            onChange={(e) => setDiscBaseUrl(e.target.value)}
                            placeholder="https://open.bigmodel.cn/api/anthropic 或 http://127.0.0.1:11434"
                          />
                        </label>
                        <label>
                          API Key
                          <input
                            type="password"
                            value={discKeyInput}
                            onChange={(e) => setDiscKeyInput(e.target.value)}
                            placeholder="输入 API Key 或 $环境变量名"
                          />
                        </label>
                      </div>

                      <div className="onb-inlinebtns" style={{ marginBottom: 16 }}>
                        <button
                          type="button"
                          className="onb-primary"
                          disabled={discBusy}
                          onClick={() => void discoverModels()}
                        >
                          {discBusy ? "探测可用模型中..." : "发现可用模型"}
                        </button>
                        <input
                          style={{ flex: 1, minWidth: 160 }}
                          value={manualModelId}
                          onChange={(e) => setManualModelId(e.target.value)}
                          placeholder="或直接输入模型 ID（如 glm-4-plus）"
                        />
                        <button
                          type="button"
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
                        <div className="onb-chiprow" style={{ marginBottom: 16 }}>
                          {discovered.map((id) => {
                            const picked = Boolean(findPoolModel(poolModels, connection, id));
                            return (
                              <button
                                key={id}
                                type="button"
                                className={picked ? "onb-chip active" : "onb-chip"}
                                onClick={() => addModelToPool(id)}
                              >
                                {picked ? "✓ " : "+ "}
                                {id}
                              </button>
                            );
                          })}
                        </div>
                      )}

                      {poolModels.length > 0 && (
                        <div className="onb-sourcelist" style={{ marginBottom: 16 }}>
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
                                  ({m.protocol} · {modelKeyStatusLabel(m)})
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
                      )}

                      {modelTestMsg && <p className="onb-notice">{modelTestMsg}</p>}
                    </>
                  )}

                  {step === 1 && (
                    <>
                      <label className="onb-question">
                        描述你的人物画像（身份、领域、目标与当前问题）
                        <textarea
                          required
                          value={profile.description}
                          maxLength={8000}
                          rows={5}
                          onChange={(e) => update("description", e.target.value)}
                          placeholder="例如：我是算力网络与光互连工程师，长期关注 1.6T CPO、LPO 与超以太网 UEC，希望系统跟踪一手技术论文与厂商进展，当前正在研究 CPO 与传统可插拔光模块的演进对比。"
                        />
                      </label>
                      {calibrationContext}
                      <p className="onb-muted">
                        {activeModel
                          ? "下一步整理画像方向，并在需要时追问会影响采集的偏好。"
                          : "当前未启用模型，可先用自述整理画像，再手动补充发现方向。"}
                      </p>
                    </>
                  )}

                  {step === 2 && (
                    <>
                      <p className="onb-muted">
                        请核对并完善你的人物画像，尤其是关注的知识领域（下一步将据此推荐主动发现知识源）。
                      </p>
                      <label>
                        原始自述
                        <textarea
                          required
                          rows={3}
                          maxLength={8000}
                          value={profile.description}
                          onChange={(e) => update("description", e.target.value)}
                        />
                      </label>
                      <div className="onb-grid">
                        <label>
                          职业或角色（人物身份）
                          <input
                            maxLength={500}
                            value={profile.occupation}
                            onChange={(e) => update("occupation", e.target.value)}
                          />
                        </label>
                        <label>
                          长期知识目标
                          <input
                            required
                            maxLength={4000}
                            value={profile.goal}
                            onChange={(e) => update("goal", e.target.value)}
                          />
                        </label>
                      </div>
                      <label>
                        关注知识领域（决定知识发现源与资料分区）
                        <input
                          required
                          value={domainText}
                          list="onb-domains"
                          onChange={(e) => setDomainText(e.target.value)}
                          placeholder="用顿号或逗号分隔，如：光互连与CPO、超以太网UEC"
                        />
                        <datalist id="onb-domains">
                          {snapshot.existing_domains.map((d) => (
                            <option key={d} value={d} />
                          ))}
                        </datalist>
                        {catalogDomains.length > 0 && (
                          <div className="onb-chiprow" style={{ marginTop: 8, marginBottom: 4 }}>
                            <span className="onb-muted">内置领域快选（自动配权威源与预设关键词）：</span>
                            {catalogDomains.map((cd) => {
                              const current = domainText
                                .split(/[、，,\n]/)
                                .map((s) => s.trim())
                                .filter(Boolean);
                              const picked = current.includes(cd.name);
                              return (
                                <button
                                  key={cd.id}
                                  type="button"
                                  className={picked ? "onb-chip active" : "onb-chip"}
                                  onClick={() => {
                                    const next = picked
                                      ? current.filter((x) => x !== cd.name)
                                      : [...current, cd.name];
                                    setDomainText(next.join("、"));
                                  }}
                                >
                                  {picked ? "✓ " : "+ "}
                                  {cd.name}
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </label>
                      <div className="onb-grid">
                        <label>
                          期望深度
                          <select
                            value={profile.depth}
                            onChange={(e) =>
                              update("depth", e.target.value as Persona["depth"])
                            }
                          >
                            <option value="overview">概览理解</option>
                            <option value="practical">专业实践</option>
                            <option value="expert">深入研究</option>
                          </select>
                        </label>
                        <div className="onb-languages">
                          <span>资料语言（至少一种）</span>
                          {(["zh", "en"] as const).map((lang) => (
                            <label key={lang}>
                              <input
                                type="checkbox"
                                checked={profile.languages.includes(lang)}
                                disabled={
                                  profile.languages.length === 1 &&
                                  profile.languages.includes(lang)
                                }
                                onChange={(e) =>
                                  update(
                                    "languages",
                                    e.target.checked
                                      ? [...profile.languages, lang]
                                      : profile.languages.filter((l) => l !== lang),
                                  )
                                }
                              />
                              {lang === "zh" ? "中文" : "英文"}
                            </label>
                          ))}
                        </div>
                      </div>
                      <div className="onb-discovery-preview">
                        {calibrationContext}
                        <label className="onb-question">
                          {profile.calibration_question || "你目前最想解决什么？（选填）"}
                          <textarea rows={2} maxLength={2000} value={profile.calibration_answer || ""}
                            onChange={(event) => update("calibration_answer", event.target.value)} />
                        </label>
                        <div className="onb-discovery-profile-header">
                          <button type="button" className="workspace-btn" disabled={busy || !profile.description.trim()}
                            onClick={() => void run(() => interpretProfile(true))}>根据补充信息更新方向建议</button>
                        </div>
                      </div>
                      {querySuggestion && querySuggestion.profileRevision !== snapshot.active?.revision_id && (
                        <p className="onb-muted">画像已更新，请以最新睡梦建议为准。</p>
                      )}
                      <DiscoveryProfileEditor profile={profile} domains={readDomains(domainText)}
                        querySuggestion={querySuggestion?.profileRevision === snapshot.active?.revision_id ? querySuggestion : undefined}
                        onChange={(directions) => update("discovery_directions", directions)} />
                      <label>
                        当前推进任务标题
                        <input
                          maxLength={500}
                          value={profile.task_title}
                          placeholder="默认使用知识目标"
                          onChange={(e) => update("task_title", e.target.value)}
                        />
                      </label>
                      <label>
                        核心待解问题（可选）
                        <textarea
                          maxLength={4000}
                          rows={2}
                          value={profile.task_question}
                          onChange={(e) => update("task_question", e.target.value)}
                        />
                      </label>
                      <div className="onb-grid">
                        <label>
                          本机私有约束（local_only，绝不外发）
                          <textarea
                            rows={2}
                            maxLength={8000}
                            value={profile.private_constraints}
                            onChange={(e) => update("private_constraints", e.target.value)}
                            placeholder="例如内部型号参数、保密限制、内部架构边界"
                          />
                        </label>
                        <label>
                          默认工作产物形式
                          <select
                            value={profile.output_kind}
                            onChange={(e) =>
                              update("output_kind", e.target.value as Output["kind"])
                            }
                          >
                            {Object.entries(kinds).map(([id, name]) => (
                              <option key={id} value={id}>
                                {name}
                              </option>
                            ))}
                          </select>
                        </label>
                      </div>
                    </>
                  )}

                  {step === 4 && (
                    <>
                      <h2>{profile.task_title}</h2>
                      <p>{profile.task_question}</p>
                      <dl className="onb-summary">
                        <div>
                          <dt>人物画像</dt>
                          <dd>
                            {profile.occupation || "未填角色"} · {profile.goal}
                          </dd>
                        </div>
                        <div>
                          <dt>领域 / 深度</dt>
                          <dd>
                            {profile.domains.join("、")} ·{" "}
                            {
                              {
                                overview: "概览理解",
                                practical: "专业实践",
                                expert: "深入研究",
                              }[profile.depth]
                            }
                          </dd>
                        </div>
                        <div>
                          <dt>分方向偏好</dt>
                          <dd>{(profile.discovery_directions || []).map((direction) => direction.name).join("、") || "沿用领域与全局深度"}</dd>
                        </div>
                        <div>
                          <dt>推理大模型</dt>
                          <dd>
                            {activeModel
                              ? `${modelChoiceLabel(activeModel, enabledModels)}（已启用 ${enabledModels.length} 个）`
                              : "未启用外部/本地大模型"}
                          </dd>
                        </div>
                        <div>
                          <dt>待配置知识源</dt>
                          <dd>
                            {selectedSources.length > 0
                              ? selectedSources
                                  .map((s) => `${s.title} (${s.domain})`)
                                  .join("\n")
                              : "暂未选择主动发现知识源（启用后仍可在「发现」页随时添加）"}
                          </dd>
                        </div>
                        {profile.private_constraints && (
                          <div>
                            <dt>本机约束</dt>
                            <dd>{profile.private_constraints}</dd>
                          </div>
                        )}
                      </dl>
                      <div className="onb-local">
                        <strong>运行自治模式与本地隐私范围</strong>
                        <p>
                          资料与私有约束保持在本机（local_only）；已确认的公开知识源将在点击「确认并启用」后正式登记为待试采来源。
                        </p>
                        <div className="onb-languages" style={{ marginTop: 12 }}>
                          <label>
                            <input
                              type="radio"
                              name="autonomy"
                              checked={autonomyMode === "auto_default"}
                              onChange={() => setAutonomyMode("auto_default")}
                            />
                            默认自动演进（公开低风险试采自动处理，高危仍需审批）
                          </label>
                          <label>
                            <input
                              type="radio"
                              name="autonomy"
                              checked={autonomyMode === "manual_strict"}
                              onChange={() => setAutonomyMode("manual_strict")}
                            />
                            严格手动（全部来源与配置调整等待人工确认）
                          </label>
                        </div>
                      </div>
                    </>
                  )}

                  {(step === 3 || step === 4) && (
                    <div className="onb-coverage">
                      <h3>真实资料覆盖</h3>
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
                    </div>
                  )}

                  <div className="onb-actions">
                    {step > 0 && (
                      <button type="button" onClick={() => setStep((s) => s - 1)}>
                        上一步
                      </button>
                    )}
                    {step === 0 && (
                      <button type="button" onClick={() => setStep(1)}>
                        暂不配置，跳过
                      </button>
                    )}
                    <button className="onb-primary" type="submit">
                      {busy
                        ? "正在处理…"
                        : [
                            poolModels.length > 0 ? "保存模型，下一步" : "下一步",
                            enabledModels.length > 0 ? "用大模型整理人物画像" : "提取人物画像建议",
                            "保存人物画像，继续",
                            `确认以上 ${selectedSources.length} 个知识源，下一步`,
                            "启用画像并登记所选来源",
                          ][step]}
                    </button>
                  </div>
                </fieldset>
              </form>
            </>
          )}
        </section>
        <footer className="onb-footer">
          <span>你的知识，由你掌控。人物画像与候选知识源草案均可随时保存与调整。</span>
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
