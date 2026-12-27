import { LearningEvidence } from "./LearningEvidence";
import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Database, Filter, FlaskConical, Plus, Radar, Radio, Search, Sparkles } from "lucide-react";
import { api, message } from "./api";
import type { Persona } from "./Onboarding";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { adapterLabels, discoveryDate, SourceStatus, SourceTierBadge, SourceValueBadge } from "./discoveryDisplay";
import { ProfessionalSourcePanel } from "./ProfessionalSourcePanel";
import type { ProfessionalSourceInput } from "./ProfessionalSourcePanel";
import { buildTopicStreamUrl, isHttpsSourceUrl, isLicensedAdapter, topicEngines } from "./sourceQuickAdd";
import type { TopicEngine } from "./sourceQuickAdd";
import type { DiscoveryOverview, FeedSource, LicensedAdapter, ProfessionalSources, SourceAdapter, SourceHealthItem, SourceProbeResult, SourceSuggestion } from "./types";
import { Card, Empty } from "./ui";

type SourceDraft = {
  title: string;
  url: string;
  domain: string;
  adapter: SourceAdapter | "auto";
  interval_hours: number | "";
  keywords: string;
  web_list?: FeedSource["web_list"];
  tier?: FeedSource["tier"];
  source_kind?: FeedSource["source_kind"];
  max_age_days?: number | null;
};

const newSource = (domains: string[]): SourceDraft => ({
  title: "", url: "", domain: domains[0] || "未分类", adapter: "auto", interval_hours: 24, keywords: "",
  max_age_days: 90,
});

export function DiscoverySourceSettings({ domains, sourceId, onChanged, openProfile, persona }: {
  domains: string[]; sourceId?: string; onChanged: () => void;
  openProfile?: () => void; persona: Persona;
}) {
  const [sources, setSources] = useState<FeedSource[]>([]);
  const [sourceHealth, setSourceHealth] = useState<SourceHealthItem[]>([]);
  const [selectedSourceIds, setSelectedSourceIds] = useState<string[]>([]);
  const [sourceQuery, setSourceQuery] = useState("");
  const [sourceFilter, setSourceFilter] = useState<"all" | "active" | "pending" | "ready" | "paused" | "error">("all");
  const [domainFilter, setDomainFilter] = useState<string>("all");
  const [loaded, setLoaded] = useState(false);
  const [scheduled, setScheduled] = useState<DiscoveryOverview["jobs"]["recommend"]>();
  const [discoveryOverview, setDiscoveryOverview] = useState<DiscoveryOverview | null>(null);
  const [autoRecommendBusy, setAutoRecommendBusy] = useState(false);
  const [showScheduled, setShowScheduled] = useState(true);
  const [persistedSuggestions, setPersistedSuggestions] = useState<SourceSuggestion[]>([]);
  const [sourceDecisions, setSourceDecisions] = useState<NonNullable<DiscoveryOverview["source_decisions"]>>([]);
  const [suggestions, setSuggestions] = useState<SourceSuggestion[] | null>(null);
  const [keywords, setKeywords] = useState<string[]>([]);
  const [unselected, setUnselected] = useState<string[]>([]);
  const [draft, setDraft] = useState<SourceDraft | null>(null);
  const [draftProbe, setDraftProbe] = useState<SourceProbeResult | null>(null);
  const [editing, setEditing] = useState<FeedSource | null>(null);
  const [topicDraft, setTopicDraft] = useState<{ query: string; engine: TopicEngine; domain: string } | null>(null);
  const [professionalDraft, setProfessionalDraft] = useState<{ adapter?: LicensedAdapter; domain?: string } | null>(null);
  const [professional, setProfessional] = useState<ProfessionalSources | null>(null);
  const [professionalError, setProfessionalError] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const editor = useRef<HTMLInputElement>(null);
  const targetSource = useRef<HTMLElement>(null);
  const aiOp = useRef<AiOperation | null>(null);
  const editorOpen = Boolean(draft);
  const draftDomains = draft ? [...new Set([...domains, draft.domain])] : domains;

  useEffect(() => {
    if (editorOpen) editor.current?.focus();
  }, [editorOpen, editing?.id]);

  useEffect(() => {
    if (!loaded || !sourceId) return;
    targetSource.current?.scrollIntoView({ block: "center" });
    targetSource.current?.focus({ preventScroll: true });
  }, [loaded, sourceId]);

  const load = async (signal?: AbortSignal) => {
    const [result, health, databaseOptions, discOverview] = await Promise.all([
      api<{ sources: FeedSource[] }>("/sources", { signal }),
      api<{ sources: SourceHealthItem[] }>("/sources/health", { signal }).catch(() => ({ sources: [] })),
      api<ProfessionalSources>("/sources/professional", { signal })
        .then((data) => ({ data, error: "" }))
        .catch((err) => ({ data: null, error: message(err) })),
      api<DiscoveryOverview>("/settings/discovery", { signal }).catch(() => null),
    ]);
    if (!signal?.aborted) {
      setSources(result.sources);
      setSourceHealth(health.sources);
      setProfessional(databaseOptions.data);
      setProfessionalError(databaseOptions.error);
      if (discOverview) setDiscoveryOverview(discOverview);
      setLoaded(true);
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void load(signal).catch((e) => { if (!signal.aborted) setError(message(e)); });
    void api<DiscoveryOverview>("/settings/discovery", { signal })
      .then(({ jobs, source_decisions, source_suggestions }) => {
        if (signal.aborted) return;
        setScheduled(jobs.recommend);
        setSourceDecisions(source_decisions || []);
        setPersistedSuggestions(source_suggestions || []);
        const sources = source_suggestions?.length ? source_suggestions : jobs.recommend?.result.sources || [];
        setUnselected((current) => [...new Set([...current, ...sources.filter((source) => !source.selected).map((source) => source.url)])]);
      })
      .catch((e) => { if (!signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, []);

  const run = async (name: string, action: () => Promise<void>) => {
    setBusy(name);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy("");
    }
  };

  const openDraft = (source: FeedSource | null, preset?: Partial<SourceDraft>) => {
    setProfessionalDraft(null);
    setTopicDraft(null);
    setEditing(source);
    setDraftProbe(null);
    setDraft(source ? {
      ...source,
      keywords: (source.keywords || []).join("、"),
    } : { ...newSource(domains), ...preset });
  };

  const openProfessional = (domain?: string, adapter?: LicensedAdapter) => {
    setDraft(null);
    setEditing(null);
    setTopicDraft(null);
    setProfessionalDraft({ domain, adapter });
  };

  const registerProfessional = (input: ProfessionalSourceInput) => void run("professional", async () => {
    const result = await api<{ source: FeedSource }>("/sources/professional", {
      method: "POST",
      body: JSON.stringify(input),
    });
    setProfessionalDraft(null);
    setSourceFilter("all");
    setSourceQuery("");
    await load();
    setNotice(`已登记「${result.source.title}」。${professional?.providers.find((provider) => provider.adapter === input.adapter)?.key_configured
      ? "试采成功后即可启用。" : "先配置 Key，再进行试采。"}`);
    onChanged();
  });

  const saveProfessionalKey = (adapter: LicensedAdapter, apiKey: string, token: string) =>
    void run("professional-key", async () => {
      await api(`/sources/professional/${adapter}/credentials`, {
        method: "PUT",
        body: JSON.stringify({ api_key: apiKey, institution_token: token }),
      });
      await load();
      setNotice("已保存数据库 Key。登记来源后可试采题录。");
      onChanged();
    });

  const clearProfessionalKey = (adapter: LicensedAdapter) => {
    if (!window.confirm(`清除 ${adapterLabels[adapter]} 的 Key 并停用相关来源？`)) return;
    void run("professional-key", async () => {
      await api(`/sources/professional/${adapter}/credentials`, {
        method: "PUT",
        body: JSON.stringify({ clear: true }),
      });
      await load();
      setNotice("已清除 Key。相关来源已停用或等待配置。");
      onChanged();
    });
  };

  const previewTopicSource = (event: FormEvent) => {
    event.preventDefault();
    if (!topicDraft?.query.trim()) return;
    const spec = buildTopicStreamUrl(topicDraft.engine, topicDraft.query);
    if (!isHttpsSourceUrl(spec.url)) {
      setError("请缩短课题检索词。");
      return;
    }
    void run("topic", async () => {
      const result = await api<{ probe: SourceProbeResult }>("/sources/probe", {
        method: "POST",
        timeoutMs: 30000,
        body: JSON.stringify({ ...spec, domain: topicDraft.domain }),
      });
      if (!result.probe.ok) {
        setError(result.probe.error || "这个课题暂未返回文献，请调整检索词。");
        return;
      }
      openDraft(null, {
        title: spec.title,
        adapter: spec.adapter,
        url: result.probe.resolved_url || spec.url,
        domain: topicDraft.domain,
        tier: "primary",
        source_kind: "topic",
      });
      setDraftProbe(result.probe);
      setNotice(`预览到 ${result.probe.item_count} 条文献。核对领域后即可登记。`);
    });
  };

  const sniffDraftUrl = () => {
    if (!draft || !isHttpsSourceUrl(draft.url)) return;
    void run("sniff", async () => {
      const res = await api<{
        candidate: { title: string; url: string; adapter: SourceAdapter; probe: SourceProbeResult };
        probe: SourceProbeResult;
      }>("/sources/probe", {
        method: "POST",
        timeoutMs: 30000,
        body: JSON.stringify({
          url: draft.url.trim(),
          adapter: draft.adapter,
          domain: draft.domain,
          title: draft.title.trim(),
          web_list: draft.web_list,
        }),
      });
      setDraftProbe(res.probe);
      setDraft((cur) => cur ? {
        ...cur,
        url: res.probe.ok && res.probe.resolved_url ? res.probe.resolved_url : cur.url,
        adapter: res.probe.ok && res.probe.resolved_adapter ? res.probe.resolved_adapter : cur.adapter,
      } : cur);
      if (res.probe.ok) {
        setNotice(`已识别为 ${adapterLabels[res.candidate.adapter]}，读到 ${res.probe.item_count} 条更新。`);
      } else {
        setError(res.probe.error || "嗅探未取得有效条目，请核对地址。");
      }
    });
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!draft) return;
    if (draft.adapter === "auto") {
      setError("请先识别并预览网址，或选择已知的采集方式。");
      return;
    }
    void run("source", async () => {
      const rawUrl = draft.url.trim();
      const url = draft.adapter === "tavily_search" && !/^https?:\/\//i.test(rawUrl)
        ? `https://api.tavily.com/search?q=${encodeURIComponent(rawUrl)}&topic=news`
        : rawUrl;
      if (!isHttpsSourceUrl(url)) {
        setError("请填写可访问的公开 HTTPS 网址。");
        return;
      }
      await api(editing ? `/sources/${editing.id}` : "/sources", {
        method: editing ? "PATCH" : "POST",
        body: JSON.stringify({
          ...draft,
          title: draft.title.trim() || (draftProbe?.ok && draftProbe.suggested_title) || new URL(url).hostname,
          url,
          revision_id: editing?.revision_id,
        }),
      });
      setDraft(null);
      setNotice(editing ? "来源设置已保存。" : "来源已登记，可以开始试采集。");
      await load();
      onChanged();
    });
  };

  const sourceAction = (source: FeedSource, action: "sample" | "enable" | "pause" | "lock") =>
    run(action, async () => {
      const result = await api<{ source: FeedSource; imported_count?: number; supplemented_count?: number }>(`/sources/${source.id}/${action}`, {
        method: "POST",
        body: JSON.stringify({
          revision_id: source.revision_id,
          locked: !source.locked,
          confirm_licensed_sample: action === "sample" && isLicensedAdapter(source.adapter),
        }),
      });
      if (action === "sample") {
        if (result.source.last_error) setError(result.source.last_error);
        else {
          const supplemented = result.supplemented_count ? `，补齐 ${result.supplemented_count} 条历史线索的素材` : "";
          setNotice(`试采集成功，新增 ${result.imported_count ?? 0} 条线索${supplemented}。`);
        }
      }
      await load();
      onChanged();
    });

  const sourceDomains = Array.from(new Set(sources.map((s) => s.domain).filter(Boolean)));
  const activeDomainFilter = domainFilter === "all" || sourceDomains.includes(domainFilter) ? domainFilter : "all";
  const kpiCounts = {
    all: sources.length,
    active: sources.filter((s) => s.status === "active").length,
    pending: sources.filter((s) => s.status === "pending" || s.status === "ready").length,
    error: sources.filter((s) => Boolean(s.last_error)).length,
  };
  const visibleSources = sources.filter((source) => {
    const query = sourceQuery.trim().toLocaleLowerCase();
    const matchesQuery = !query || [source.title, source.domain, source.url, source.adapter].some((value) => value.toLocaleLowerCase().includes(query));
    const matchesDomain = activeDomainFilter === "all" || source.domain === activeDomainFilter;
    const matchesFilter = sourceFilter === "all"
      || (sourceFilter === "error" ? Boolean(source.last_error)
        : sourceFilter === "pending" ? (source.status === "pending" || source.status === "ready")
          : source.status === sourceFilter);
    return matchesQuery && matchesDomain && matchesFilter;
  });
  const sourceHealthById = new Map(sourceHealth.map((item) => [item.source_id, item]));
  const selectedSources = visibleSources.filter((source) => selectedSourceIds.includes(source.id));
  const allVisibleSelected = visibleSources.length > 0 && selectedSources.length === visibleSources.length;
  const hasSourceKey = (source: FeedSource) => !isLicensedAdapter(source.adapter)
    || Boolean(professional?.providers.find((provider) => provider.adapter === source.adapter)?.key_configured);
  const sampleableSelected = selectedSources.filter(hasSourceKey);
  const licensedSamples = sampleableSelected.filter((source) => isLicensedAdapter(source.adapter)).length;
  const hasSuccessfulSample = (source: FeedSource) => Boolean(source.sampled_at && !source.last_error && source.entry_count > 0);
  const startableSelected = selectedSources.filter((source) => source.status !== "active" && hasSourceKey(source) && hasSuccessfulSample(source));
  const activeSelected = selectedSources.filter((source) => source.status === "active");
  const deletableSelected = selectedSources.filter((source) => !source.locked);
  const runBulkAction = (action: "sample" | "enable" | "pause" | "delete") => {
    if (!selectedSources.length) return;
    if (action === "delete" && !window.confirm(`永久删除所选 ${deletableSelected.length} 个未锁定来源及其候选线索？${selectedSources.length - deletableSelected.length ? `另有 ${selectedSources.length - deletableSelected.length} 个锁定来源将跳过。` : ""}`)) return;
    void run(`bulk-${action}`, async () => {
      const succeeded: string[] = [];
      const failed: string[] = [];
      const targets = action === "sample" ? sampleableSelected
        : action === "enable" ? startableSelected
          : action === "pause" ? activeSelected : deletableSelected;
      for (const source of targets) {
        try {
          if (action === "delete") {
            await api(`/sources/${source.id}?revision_id=${encodeURIComponent(source.revision_id)}`, { method: "DELETE" });
          } else {
            const result = await api<{ source: FeedSource; imported_count?: number }>(`/sources/${source.id}/${action}`, {
              method: "POST",
              body: JSON.stringify({
                revision_id: source.revision_id,
                confirm_licensed_sample: action === "sample" && isLicensedAdapter(source.adapter),
              }),
            });
            if (action === "sample" && result.source.last_error) {
              failed.push(`${source.title}：${result.source.last_error}`);
              continue;
            }
          }
          succeeded.push(source.title);
        } catch (e) {
          failed.push(`${source.title}：${message(e)}`);
        }
      }
      const skipped = selectedSources.length - targets.length;
      const actionName = { sample: "试采", enable: "启用", pause: "停用", delete: "删除" }[action];
      setNotice(`${actionName}完成：成功 ${succeeded.length} 个${failed.length ? `，失败 ${failed.length} 个` : ""}${skipped ? `，跳过 ${skipped} 个不符合操作条件的来源` : ""}${failed.length ? `。${failed.join("；")}` : "。"}`);
      await load();
      onChanged();
    });
  };

  // AI 推荐与高级降噪重筛是模型调用：带操作 id，进行中点击按钮即停止。
  const findSources = (catalog: boolean) =>
    run(catalog ? "catalog" : "recommend", async () => {
      const op = newAiOperation();
      if (!catalog) aiOp.current = op;
      try {
        const result = await api<{ sources: SourceSuggestion[]; preset_keywords?: string[]; model_uid?: string }>(
          catalog ? "/catalog/match" : "/sources/recommend",
          {
            method: "POST",
            body: JSON.stringify(catalog ? { domains } : {}),
            timeoutMs: 90000,
            signal: catalog ? undefined : op.controller.signal,
            operation: catalog ? undefined : op.operation,
          },
        );
        setSuggestions(result.sources);
        setKeywords(result.preset_keywords || []);
        setUnselected(result.sources.filter((source) => !source.selected).map((source) => source.url));
        setNotice(result.sources.length
          ? `找到 ${result.sources.length} 个候选来源，请确认后登记。`
          : "暂未找到新的候选来源。");
      } catch (e) {
        if (!catalog && isStopped(op)) {
          setNotice("已停止 AI 推荐。");
          return;
        }
        throw e;
      } finally {
        if (aiOp.current === op) aiOp.current = null;
      }
    });

  const rescreenRecent = () =>
    run("rescreen", async () => {
      if (!window.confirm("将按最新规则在本地重判近 14 天未收录的条目。已有裁决会复用，只有新放行且尚未完成模型筛选的条目和待补齐结果的条目会调用模型。是否继续？")) {
        return;
      }
      const op = newAiOperation();
      aiOp.current = op;
      try {
        const res = await api<{
          model_processed?: number;
          pending?: number;
          started?: boolean;
          running?: boolean;
          interrupted?: boolean;
          budget_exhausted?: boolean;
          waiting_for_model?: boolean;
          error?: string | null;
          local_rejudged?: number;
          local_filtered?: number;
          local_restored?: number;
          requeued_for_model?: number;
        }>(
          "/discovery/rescreen",
          {
            method: "POST",
            body: JSON.stringify({ days: 14, include_unscored: true }),
            timeoutMs: 30000,
            signal: op.controller.signal,
            operation: op.operation,
          },
        );
        if (res.running && !res.started) {
          setNotice("已有筛选任务在运行，请在该任务结束后重筛。");
          return;
        }
        if (res.started === false) {
          setNotice("筛选配置已变更，请重新发起重筛。");
          return;
        }
        const rejudged = res.local_rejudged ?? 0;
        const localFiltered = res.local_filtered ?? 0;
        const localRestored = res.local_restored ?? 0;
        if (res.started && res.running) {
          setNotice(`本地 0-Token 重判 ${rejudged} 条，新增过滤 ${localFiltered} 条，恢复 ${localRestored} 条；剩余 ${res.requeued_for_model ?? 0} 条已转入后台模型补筛，可在发现页查看进度或随时停止。`);
        } else {
          const status = res.interrupted ? "高级降噪重筛已中断"
            : res.error ? `本轮高级降噪重筛未完成（${res.error}）`
            : res.budget_exhausted ? "模型预算已用尽"
            : res.waiting_for_model ? "剩余条目等待筛选模型"
            : "本轮高级降噪重筛完成";
          const remaining = res.pending ? `还有 ${res.pending} 条等待补筛。` : "";
          setNotice(`${status}。本地 0-Token 重判 ${rejudged} 条，新增过滤 ${localFiltered} 条，恢复 ${localRestored} 条。模型完成补筛 ${res.model_processed ?? 0} 条。${remaining}`);
        }
      } catch (e) {
        if (isStopped(op)) {
          setNotice("已停止高级降噪重筛，已筛完的结果保留。");
          return;
        }
        throw e;
      } finally {
        if (aiOp.current === op) aiOp.current = null;
      }
      await load();
      onChanged();
    });

  const existing = new Set(sources.map((source) => source.url));
  const visible = (suggestions ?? (showScheduled
    ? (persistedSuggestions.length ? persistedSuggestions : scheduled?.result.sources) : []) ?? [])
    .filter((source) => !existing.has(source.url));
  const picked = visible.filter((source) => !unselected.includes(source.url));
  const discardUnusedRecommendations = async (keepUrls: string[]) => {
    const discarded = visible.filter((source) => !keepUrls.includes(source.url));
    if (discarded.length) {
      await api("/sources/recommend/dismiss", {
        method: "POST", body: JSON.stringify({ dismiss_urls: discarded.map((source) => source.url) }),
      });
      setSourceDecisions((current) => [...discarded.map((source) => ({
        url: source.url, state: "dismissed" as const, changed_at: new Date().toISOString(),
      })), ...current.filter((item) => !discarded.some((source) => source.url === item.url))].slice(0, 20));
      setPersistedSuggestions((current) => current.filter((source) => !discarded.some((item) => item.url === source.url)));
      setScheduled((current) => current ? {
        ...current,
        result: { ...current.result, sources: current.result.sources?.filter((source) => !discarded.some((item) => item.url === source.url)) },
      } : current);
    }
    if (suggestions) setSuggestions((current) => current?.filter((source) => keepUrls.includes(source.url)) ?? null);
    setKeywords([]);
    setUnselected([]);
  };

  const register = () => run("register", async () => {
    let saved = 0;
    try {
      for (const source of picked) {
        await api("/sources", {
          method: "POST",
          body: JSON.stringify({
            title: source.title,
            domain: source.domain,
            url: source.url,
            adapter: source.adapter,
            web_list: source.web_list,
            interval_hours: source.interval_hours,
            keywords: source.keywords,
            profile_query: source.profile_query === true || source.id.startsWith("focus-"),
            tier: source.tier || "",
            source_kind: source.source_kind || "",
            origin: source.origin || "",
          }),
        });
        saved++;
      }
    } finally {
      if (saved) {
        let cleanupFailed = false;
        try {
          await discardUnusedRecommendations(picked.map((source) => source.url));
        } catch {
          cleanupFailed = true;
        }
        setNotice(`已登记 ${saved} 个来源；${cleanupFailed ? "未选推荐清理失败，请手动放弃或稍后重试。" : "未选中的推荐已放弃。"}`);
        await load();
        onChanged();
      }
    }
  });

  return (
    <div className="workspace-stack">
      {error && (
        <div className="workspace-error" role="alert">
          {error}
          <button type="button" disabled={Boolean(busy)} onClick={() => void run("reload", () => load())}>刷新来源</button>
        </div>
      )}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      <div className="settings-panel" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, padding: "10px 14px" }}>
        <div style={{ minWidth: 0 }}>
          <strong>调整画像</strong>
          <p className="workspace-note" style={{ margin: "2px 0 0" }}>
            {[persona.occupation, persona.goal].filter(Boolean).join(" · ") || "尚未填写身份与目标"}
            {persona.task_title ? ` · 核心课题：${persona.task_title}` : ""}
          </p>
          {persona.domains.length > 0 && (
            <div className="model-chiprow" style={{ marginTop: 6 }}>
              {persona.domains.slice(0, 10).map((dom) => <span key={dom} className="model-chip">{dom}</span>)}
              {persona.domains.length > 10 && <span className="model-chip">+{persona.domains.length - 10} 个领域</span>}
            </div>
          )}
        </div>
        {openProfile && (
          <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={openProfile}>编辑</button>
        )}
      </div>
      {discoveryOverview && (
        <div className="settings-panel" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 12, padding: "10px 14px" }}>
          <div>
            <strong>AI 寻源</strong>
            <p className="workspace-note" style={{ margin: "2px 0 0" }}>支持睡梦夜间自动寻源，也可随时主动 AI 寻源；调整画像可重选内置知识源。</p>
          </div>
          <div className="discovery-source-actions">
            <label className="settings-check" style={{ margin: 0 }}>
              <input
                type="checkbox"
                disabled={autoRecommendBusy || Boolean(busy)}
                checked={discoveryOverview.value.collection.auto_recommend !== false}
                onChange={async (event) => {
                  const checked = event.target.checked;
                  setAutoRecommendBusy(true);
                  setError("");
                  try {
                    const next = await api<DiscoveryOverview>("/settings/discovery", {
                      method: "PUT",
                      body: JSON.stringify({
                        ...discoveryOverview.value,
                        collection: { ...discoveryOverview.value.collection, auto_recommend: checked },
                        revision_id: discoveryOverview.revision_id,
                      }),
                    });
                    setDiscoveryOverview(next);
                    setNotice(checked ? "已开启每日自动 AI 寻源。" : "已关闭每日自动 AI 寻源。");
                  } catch (err) {
                    setError(message(err));
                  } finally {
                    setAutoRecommendBusy(false);
                  }
                }}
              />
              {discoveryOverview.value.collection.auto_recommend !== false ? "夜间自动推荐：开启" : "夜间自动推荐：关闭"}
            </label>
            <AiStopButton
              className="workspace-primary"
              busy={busy === "recommend"}
              busyLabel="寻源中…"
              onStop={() => stopAiOperation(aiOp.current)}
              onClick={() => void findSources(false)}
              disabled={Boolean(busy)}
              icon={<Sparkles size={15} aria-hidden="true" />}
            >
              立即 AI 寻源
            </AiStopButton>
            <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void findSources(true)}>
              {busy === "catalog" ? "匹配中…" : "匹配精选来源"}
            </button>
          </div>
        </div>
      )}
      <Card title="知识源" icon={Radio} className="discovery-source-list discovery-source-settings"
        action={
          <div className="discovery-source-actions">
            <button type="button" className="workspace-primary" disabled={Boolean(busy)} onClick={() => openDraft(null)}>
              <Plus size={16} aria-hidden="true" /> 添加网址 / RSS
            </button>
            <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => {
              setDraft(null);
              setEditing(null);
              setProfessionalDraft(null);
              setTopicDraft({ query: "", engine: "openalex", domain: domains[0] || "未分类" });
            }}>
              <FlaskConical size={15} aria-hidden="true" /> 按课题订阅
            </button>
            <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => openProfessional()}>
              <Database size={15} aria-hidden="true" /> 专业数据库
            </button>
          </div>
        }
      >
        <div className="discovery-source-controls">
          {sources.length > 0 && (
            <div className="dss-kpi-row" role="group" aria-label="来源健康概览">
              {([
                ["all", "全部来源", kpiCounts.all, ""],
                ["active", "运行中", kpiCounts.active, "ok"],
                ["pending", "待启用 / 待试采", kpiCounts.pending, "warn"],
                ["error", "采集异常", kpiCounts.error, kpiCounts.error > 0 ? "err" : ""],
              ] as const).map(([key, label, count, tone]) => (
                <button
                  key={key}
                  type="button"
                  className={`dss-kpi-card${tone ? ` tone-${tone}` : ""}${sourceFilter === key ? " active" : ""}`}
                  onClick={() => {
                    setSourceFilter(key);
                    setSelectedSourceIds([]);
                  }}
                >
                  <strong>{count}</strong>
                  <span>{label}</span>
                </button>
              ))}
            </div>
          )}
          {sourceDomains.length > 1 && (
            <div className="dss-domain-chips" role="group" aria-label="按领域筛选">
              <button
                type="button"
                className={activeDomainFilter === "all" ? "dss-chip active" : "dss-chip"}
                onClick={() => { setDomainFilter("all"); setSelectedSourceIds([]); }}
              >
                全部领域 ({sources.length})
              </button>
              {sourceDomains.map((dom) => (
                <button
                  key={dom}
                  type="button"
                  className={activeDomainFilter === dom ? "dss-chip active" : "dss-chip"}
                  onClick={() => { setDomainFilter(dom); setSelectedSourceIds([]); }}
                >
                  {dom} ({sources.filter((s) => s.domain === dom).length})
                </button>
              ))}
            </div>
          )}
          <div className="discovery-source-toolbar">
          {sources.length > 0 && (
            <div className="discovery-source-filters">
              <label className="discovery-source-search">
                <Search size={15} aria-hidden="true" />
                <input value={sourceQuery} onChange={(event) => {
                  setSourceQuery(event.target.value);
                  setSelectedSourceIds([]);
                }} placeholder="搜索名称、领域或地址" aria-label="搜索知识源" />
              </label>
              <label className="discovery-source-filter">
                <Filter size={14} aria-hidden="true" />
                <select aria-label="按来源状态筛选" value={sourceFilter} onChange={(event) => {
                  setSourceFilter(event.target.value as typeof sourceFilter);
                  setSelectedSourceIds([]);
                }}>
                  <option value="all">全部状态</option>
                  <option value="active">启用中</option>
                  <option value="pending">待测试</option>
                  <option value="ready">已试采</option>
                  <option value="paused">已停用</option>
                  <option value="error">采集异常</option>
                </select>
              </label>
            </div>
          )}
            <AiStopButton
              className="workspace-btn"
              busy={busy === "rescreen"}
              busyLabel="重筛中…"
              onStop={() => stopAiOperation(aiOp.current)}
              onClick={() => void rescreenRecent()}
              disabled={Boolean(busy)}
            >
              高级降噪重筛
            </AiStopButton>
          </div>
          {sources.length > 0 && (
            <div className={selectedSources.length ? "discovery-source-bulk has-selection" : "discovery-source-bulk"}
              role="group" aria-label="批量操作知识源">
              <label className="workspace-inlinecheck">
                <input type="checkbox" checked={allVisibleSelected} disabled={Boolean(busy) || visibleSources.length === 0}
                  ref={(input) => { if (input) input.indeterminate = selectedSources.length > 0 && !allVisibleSelected; }}
                  onChange={(event) => setSelectedSourceIds((current) => event.target.checked
                    ? [...new Set([...current, ...visibleSources.map((source) => source.id)])]
                    : current.filter((id) => !visibleSources.some((source) => source.id === id)))} />
                <span>选择当前列表</span>
              </label>
              <span className="workspace-note" role="status">
                {selectedSources.length ? `已选 ${selectedSources.length} 个来源` : `显示 ${visibleSources.length} / ${sources.length} 个来源`}
              </span>
              {selectedSources.length > 0 && (
                <div className="discovery-source-actions">
                  <button type="button" className="workspace-btn" disabled={Boolean(busy) || sampleableSelected.length === 0}
                    title={licensedSamples ? `${licensedSamples} 项会使用供应商额度` : undefined}
                    onClick={() => void runBulkAction("sample")}>
                    {busy === "bulk-sample" ? "试采中…" : `试采（${sampleableSelected.length}${licensedSamples ? `，${licensedSamples} 项用额度` : ""}）`}
                  </button>
                  <button type="button" className="workspace-primary" disabled={Boolean(busy) || startableSelected.length === 0}
                    title="只启用已通过试采且当前无采集错误的来源" onClick={() => void runBulkAction("enable")}>
                    {busy === "bulk-enable" ? "启用中…" : `启用（${startableSelected.length}）`}
                  </button>
                  <button type="button" className="workspace-btn" disabled={Boolean(busy) || activeSelected.length === 0}
                    onClick={() => void runBulkAction("pause")}>
                    {busy === "bulk-pause" ? "停用中…" : `停用（${activeSelected.length}）`}
                  </button>
                  <button type="button" className="workspace-btn" disabled={Boolean(busy) || deletableSelected.length === 0}
                    title="锁定的来源不会被删除" onClick={() => runBulkAction("delete")}>
                    {busy === "bulk-delete" ? "删除中…" : `删除（${deletableSelected.length}）`}
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
        {professionalDraft && professional && (
          <ProfessionalSourcePanel
            key={`${professionalDraft.domain || ""}/${professionalDraft.adapter || ""}`}
            data={professional} domains={domains} initialDomain={professionalDraft.domain}
            initialAdapter={professionalDraft.adapter} busy={Boolean(busy)} onRegister={registerProfessional}
            onSetKey={saveProfessionalKey} onClearKey={clearProfessionalKey} onClose={() => setProfessionalDraft(null)}
          />
        )}
        {professionalDraft && !professional && (
          <section className="discovery-source-form" aria-label="专业数据库">
            <p className="workspace-note" role="status">{professionalError || "正在读取专业数据库预设…"}</p>
            <div className="discovery-source-actions">
              {professionalError && <button type="button" className="workspace-btn" disabled={Boolean(busy)}
                onClick={() => void run("professional-options", async () => { await load(); })}>重试</button>}
              <button type="button" className="workspace-btn" onClick={() => setProfessionalDraft(null)}>关闭</button>
            </div>
          </section>
        )}
        {topicDraft && (
          <form className="workspace-form discovery-source-form" onSubmit={previewTopicSource}>
            <h3>按课题订阅</h3>
            <p className="workspace-note">输入想持续追踪的问题，预览匹配论文后再登记。</p>
            <label>研究课题
              <input required value={topicDraft.query} disabled={Boolean(busy)}
                onChange={(e) => setTopicDraft({ ...topicDraft, query: e.target.value })}
                placeholder="例如数据中心 RDMA 拥塞控制" />
            </label>
            <div className="workspace-two">
              <label>文献数据库
                <select value={topicDraft.engine} disabled={Boolean(busy)}
                  onChange={(e) => setTopicDraft({ ...topicDraft, engine: e.target.value as TopicEngine })}>
                  {topicEngines.map((engine) => <option key={engine.id} value={engine.id}>{engine.title}</option>)}
                </select>
              </label>
              <label>收录到
                <select value={topicDraft.domain} disabled={Boolean(busy)}
                  onChange={(e) => setTopicDraft({ ...topicDraft, domain: e.target.value })}>
                  {[...new Set([...domains, topicDraft.domain])].map((domain) => <option key={domain}>{domain}</option>)}
                </select>
              </label>
            </div>
            <div className="discovery-source-actions">
              <button type="submit" className="workspace-primary" disabled={Boolean(busy) || !topicDraft.query.trim()}>
                {busy === "topic" ? "预览中…" : "预览文献"}
              </button>
              <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => setTopicDraft(null)}>取消</button>
            </div>
          </form>
        )}
        {draft && (
          <form className="workspace-form discovery-source-form" onSubmit={submit}>
            <h3>{editing ? "编辑来源" : draft.source_kind === "topic" ? "确认课题订阅" : "添加公开网址或 RSS"}</h3>
            <label>{draft.adapter === "tavily_search" ? "公开检索词或 HTTPS 地址" : "公开 HTTPS 网址或 RSS / Atom 地址"}
              <input ref={editor} required readOnly={Boolean(editing)} disabled={Boolean(busy)}
                type={draft.adapter === "tavily_search" ? "text" : "url"} value={draft.url}
                placeholder="例如 https://www.rfc-editor.org/rfcrss.xml"
                onChange={(e) => { setDraft({ ...draft, url: e.target.value }); setDraftProbe(null); }} />
            </label>
            {!editing && draft.adapter !== "tavily_search" && (
              <div className="discovery-source-actions" style={{ marginBottom: 10 }}>
                <button type="button" className="workspace-btn" disabled={Boolean(busy) || !isHttpsSourceUrl(draft.url)}
                  onClick={sniffDraftUrl}>
                  <Radar size={15} aria-hidden="true" /> {busy === "sniff" ? "识别中…" : "识别并预览"}
                </button>
                {draftProbe?.ok && (
                  <small className="workspace-note">
                    实测 {draftProbe.item_count} 条{draftProbe.sample_titles?.[0]?.title ? ` · 示例：${draftProbe.sample_titles[0].title}` : ""}
                  </small>
                )}
              </div>
            )}
            {draftProbe?.ok && Boolean(draftProbe.sample_titles?.length) && (
              <ul className="discovery-source-preview" aria-label="来源条目预览">
                {draftProbe.sample_titles!.map((sample, index) => (
                  <li key={`${sample.url || sample.title}-${index}`}>
                    {sample.url ? <a href={sample.url} target="_blank" rel="noreferrer">{sample.title}</a> : sample.title}
                  </li>
                ))}
              </ul>
            )}
            <div className="workspace-two">
              <label>来源名称
                <input value={draft.title} disabled={Boolean(busy)}
                  placeholder={draftProbe?.suggested_title || "留空时使用识别到的名称"}
                  onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
              </label>
              <label>采集方式
                <select value={draft.adapter} disabled={Boolean(editing) || Boolean(busy)} onChange={(e) => {
                  setDraft({ ...draft, adapter: e.target.value as SourceDraft["adapter"] });
                  setDraftProbe(null);
                }}>
                  <option value="auto">自动识别（推荐）</option>
                  {Object.entries(adapterLabels).filter(([id]) => !isLicensedAdapter(id) || id === draft.adapter)
                    .map(([id, label]) => <option key={id} value={id}>{label}</option>)}
                </select>
              </label>
            </div>
            <div className="workspace-two">
              <label>收录到
                <select value={draft.domain} size={Math.min(draftDomains.length, 3)}
                  disabled={Boolean(busy) || draftDomains.length < 2}
                  onChange={(e) => setDraft({ ...draft, domain: e.target.value })}>
                  {draftDomains.map((domain) => <option key={domain}>{domain}</option>)}
                </select>
              </label>
              <label>采集间隔（小时）
                <input required type="number" min={1} max={720} value={draft.interval_hours}
                  onChange={(e) => setDraft({ ...draft, interval_hours: e.target.value === "" ? "" : e.target.valueAsNumber })} />
              </label>
            </div>
            <label>来源关键词（选填）
              <input value={draft.keywords} onChange={(e) => setDraft({ ...draft, keywords: e.target.value })} placeholder="多个词用顿号或逗号分隔" />
              <small>标题或摘要命中任一词才收录。留空接收全部条目。</small>
            </label>
            <label>文章时间窗（选填）
              <select value={draft.max_age_days ?? ""} disabled={Boolean(busy)}
                onChange={(e) => setDraft({ ...draft, max_age_days: e.target.value === "" ? null : Number(e.target.value) })}>
                <option value="">不限（接收全部发表日期）</option>
                <option value="1">仅最近 24 小时</option>
                <option value="3">仅最近 3 天</option>
                <option value="7">仅最近 7 天</option>
                <option value="14">仅最近 14 天</option>
                <option value="30">仅最近 30 天</option>
                <option value="90">仅最近 90 天</option>
                <option value="365">仅最近一年</option>
              </select>
              <small>只收录窗口内发表的文章，无日期条目不拦截；OpenAlex、PubMed 源会把窗口直接下推给检索服务。</small>
            </label>
            <div className="discovery-source-actions">
              <button type="submit" className="workspace-primary" disabled={Boolean(busy) || draft.adapter === "auto"}>{editing ? "保存来源" : "登记待试采"}</button>
              <button type="button" className="workspace-btn" onClick={() => setDraft(null)} disabled={Boolean(busy)}>取消</button>
            </div>
          </form>
        )}
        {(visible.length > 0 || keywords.length > 0) && (
          <section className="discovery-suggestions" aria-label="待确认来源">
            <div className="discovery-suggestions-head">
              <h3>{suggestions || persistedSuggestions.length ? "待确认来源" : "自动推荐的来源"}</h3>
              <div className="discovery-source-actions">
                <button type="button" className="workspace-primary" disabled={Boolean(busy) || picked.length === 0} onClick={() => void register()}>
                  登记已选 ({picked.length})
                </button>
                <button type="button" className="workspace-btn" disabled={Boolean(busy) || picked.length === visible.length}
                  onClick={() => void run("dismiss-recommendations", async () => {
                    const keepUrls = picked.map((source) => source.url);
                    await discardUnusedRecommendations(keepUrls);
                    setNotice(`已放弃 ${visible.length - keepUrls.length} 个未选推荐。`);
                  })}>
                  放弃未选 ({visible.length - picked.length})
                </button>
                <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => {
                  setSuggestions(null);
                  setKeywords([]);
                  setUnselected([]);
                  setShowScheduled(false);
                }}>收起</button>
              </div>
            </div>
            {!suggestions && scheduled?.result.generated_at && (
              <p className="workspace-note">{discoveryDate(scheduled.result.generated_at)} · {scheduled.result.model_uid}</p>
            )}
            {keywords.length > 0 && (
              <div className="model-chiprow">
                {keywords.map((word) => (
                  <button key={word} type="button" disabled={Boolean(busy)} className="model-chip" onClick={() => openDraft(null, {
                    title: `关键词追踪 · ${word}`, url: word, keywords: word, adapter: "tavily_search",
                  })}>用「{word}」添加搜索源</button>
                ))}
              </div>
            )}
            {visible.map((source) => (
              <article key={source.url}>
              <label className="discovery-suggestion">
                <input type="checkbox" disabled={Boolean(busy)} checked={!unselected.includes(source.url)}
                  onChange={(e) => setUnselected((current) => e.target.checked
                    ? current.filter((url) => url !== source.url) : [...current, source.url])} />
                <span>
                  <strong>{source.title}</strong>
                  <small>
                    <SourceTierBadge tier={source.tier} kind={source.source_kind} />{" "}
                    {source.domain} · {adapterLabels[source.adapter]}
                    {source.probe?.ok ? ` · 探针实测 ${source.probe.item_count} 条` : ""}
                  </small>
                  <small>{source.url}</small>
                  {source.reason && <small>{source.reason}</small>}
                  {source.probe?.ok && source.probe.sample_titles?.length ? (
                    <small>近期样本：{source.probe.sample_titles.slice(0, 2).map((s) => s.title).join(" / ")}</small>
                  ) : null}
                </span>
              </label>
              {(source.learning_reason || source.learning_refs?.length) && <details className="mica-source-basis">
                <summary>推荐依据</summary>
                {source.learning_reason && <p>{source.learning_reason}</p>}
                <LearningEvidence references={source.learning_refs || []} />
              </details>}
              </article>
            ))}
          </section>
        )}
        {sourceDecisions.length > 0 && <details className="settings-disclosure mica-source-basis">
          <summary>已放弃或撤回的来源</summary>
          <ul className="mica-learning-evidence">{sourceDecisions.map((decision) => <li key={decision.url}>
            <span>{decision.url} · {decision.state === "dismissed" ? "已放弃" : "已撤回"}</span>
            <button type="button" className="workspace-btn" disabled={Boolean(busy)}
              onClick={() => void run("restore-recommendation", async () => {
                const result = await api<{ source?: SourceSuggestion }>("/sources/recommend/dismiss",
                  { method: "POST", body: JSON.stringify({ restore_url: decision.url }) });
                setSourceDecisions((items) => items.filter((item) => item.url !== decision.url));
                const restored = result.source;
                if (restored) {
                  if (suggestions !== null) {
                    setSuggestions((items) => {
                      const list = items || [];
                      return list.some((s) => s.url === restored.url) ? list : [...list, restored];
                    });
                  } else {
                    setPersistedSuggestions((items) => {
                      const base = items.length ? items : (scheduled?.result.sources || []);
                      return base.some((s) => s.url === restored.url) ? base : [...base, restored];
                    });
                    setShowScheduled(true);
                  }
                }
                setNotice("已恢复该来源的建议资格。");
              })}>恢复</button>
          </li>)}</ul>
        </details>}
        {!loaded && !error && <p className="workspace-note" role="status">正在加载知识源…</p>}
        {loaded && sourceId && !sources.some((source) => source.id === sourceId) && (
          <p className="workspace-note" role="status">该待办对应的知识源已不存在。</p>
        )}
        {loaded && sources.length === 0 && <Empty>尚无知识源。可手动添加，也可从推荐中登记。</Empty>}
        {loaded && sources.length > 0 && visibleSources.length === 0 && <Empty>没有符合当前搜索和筛选条件的知识源。</Empty>}
        {visibleSources.length > 0 && (
        <div className="dss-scroll-viewport" aria-label="知识源列表">
        <div className="dss-list-card">
        {visibleSources.map((source) => (
          <article key={source.id} className={`discovery-source discovery-source-manage dss-row status-${source.last_error ? "error" : source.status}`}
            ref={source.id === sourceId ? targetSource : undefined}
            tabIndex={source.id === sourceId ? -1 : undefined}
            aria-label={source.id === sourceId ? source.title : undefined}>
            <div>
              <label className="discovery-source-select">
                <input type="checkbox" checked={selectedSourceIds.includes(source.id)} disabled={Boolean(busy)}
                  onChange={(event) => setSelectedSourceIds((current) => event.target.checked
                    ? [...current, source.id] : current.filter((id) => id !== source.id))} />
                <span>选择</span>
              </label>
              <h3>{source.title}</h3>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6, margin: "3px 0 5px" }}>
                <SourceTierBadge tier={source.tier} kind={source.source_kind} />
                <SourceValueBadge health={sourceHealthById.get(source.id)} />
              </div>
              <p>{source.domain} · {adapterLabels[source.adapter]} · 间隔 {source.interval_hours} 小时 · {source.entry_count} 条线索{source.max_age_days ? ` · 仅近 ${source.max_age_days === 1 ? "24h" : `${source.max_age_days} 天`}` : ""}</p>
              {isLicensedAdapter(source.adapter)
                ? <p>{hasSourceKey(source) ? "已保存 Key · 试采会使用供应商额度" : "缺少 API Key · 等待配置"}</p>
                : <p>{source.url}</p>}
              {source.keywords?.length ? <p>来源关键词　{source.keywords.join("、")}</p> : null}
              {source.last_error && <p>{source.last_error}</p>}
            </div>
            <SourceStatus source={source} />
            <div className="discovery-source-actions">
              <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => openDraft(source)}>编辑</button>
              {isLicensedAdapter(source.adapter) && !hasSourceKey(source) && (
                <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => {
                  if (isLicensedAdapter(source.adapter)) openProfessional(source.domain, source.adapter);
                }}>配置 Key</button>
              )}
              <button type="button" className="workspace-btn" disabled={Boolean(busy) || !hasSourceKey(source)}
                onClick={() => void sourceAction(source, "sample")}>
                {isLicensedAdapter(source.adapter) ? "试采（用额度）" : "试采"}
              </button>
              {(source.status === "active" || (hasSourceKey(source) && hasSuccessfulSample(source))) && (
                <button type="button" className="workspace-btn" disabled={Boolean(busy)}
                  onClick={() => void sourceAction(source, source.status === "active" ? "pause" : "enable")}>
                  {source.status === "active" ? "停用" : "启用"}
                </button>
              )}
              <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void sourceAction(source, "lock")}>
                {source.locked ? "解锁" : "锁定"}
              </button>
              {!source.locked && (
                <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void run("remove", async () => {
                  if (!window.confirm(`永久删除来源「${source.title}」及其候选线索？`)) return;
                  await api(`/sources/${source.id}?revision_id=${encodeURIComponent(source.revision_id)}`, { method: "DELETE" });
                  if (editing?.id === source.id) setDraft(null);
                  await load();
                  onChanged();
                })}>删除</button>
              )}
            </div>
          </article>
        ))}
        </div>
        </div>
        )}
      </Card>
    </div>
  );
}
