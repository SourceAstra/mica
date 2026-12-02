import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ChevronDown, Filter, Plus, Radio, Search, Sparkles } from "lucide-react";
import { api, message } from "./api";
import { adapterLabels, discoveryDate, SourceStatus, SourceValueBadge } from "./discoveryDisplay";
import type { DiscoveryOverview, FeedSource, SourceHealthItem, SourceSuggestion } from "./types";
import { Card, Empty } from "./ui";

type SourceDraft = {
  title: string;
  url: string;
  domain: string;
  adapter: FeedSource["adapter"];
  interval_hours: number | "";
  keywords: string;
};

const newSource = (domains: string[]): SourceDraft => ({
  title: "", url: "", domain: domains[0] || "未分类", adapter: "rss", interval_hours: 24, keywords: "",
});

export function DiscoverySourceSettings({ domains, onChanged }: { domains: string[]; onChanged: () => void }) {
  const [sources, setSources] = useState<FeedSource[]>([]);
  const [sourceHealth, setSourceHealth] = useState<SourceHealthItem[]>([]);
  const [selectedSourceIds, setSelectedSourceIds] = useState<string[]>([]);
  const [sourceQuery, setSourceQuery] = useState("");
  const [sourceFilter, setSourceFilter] = useState<"all" | "active" | "pending" | "ready" | "paused" | "error">("all");
  const [loaded, setLoaded] = useState(false);
  const [scheduled, setScheduled] = useState<DiscoveryOverview["jobs"]["recommend"]>();
  const [showScheduled, setShowScheduled] = useState(true);
  const [suggestions, setSuggestions] = useState<SourceSuggestion[] | null>(null);
  const [keywords, setKeywords] = useState<string[]>([]);
  const [unselected, setUnselected] = useState<string[]>([]);
  const [draft, setDraft] = useState<SourceDraft | null>(null);
  const [editing, setEditing] = useState<FeedSource | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const editor = useRef<HTMLInputElement>(null);
  const editorOpen = Boolean(draft);

  useEffect(() => {
    if (editorOpen) editor.current?.focus();
  }, [editorOpen, editing?.id]);

  const load = async (signal?: AbortSignal) => {
    const [result, health] = await Promise.all([
      api<{ sources: FeedSource[] }>("/sources", { signal }),
      api<{ sources: SourceHealthItem[] }>("/sources/health", { signal }).catch(() => ({ sources: [] })),
    ]);
    if (!signal?.aborted) {
      setSources(result.sources);
      setSourceHealth(health.sources);
      setLoaded(true);
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void load(signal).catch((e) => { if (!signal.aborted) setError(message(e)); });
    void api<DiscoveryOverview>("/settings/discovery", { signal })
      .then(({ jobs }) => {
        if (signal.aborted) return;
        setScheduled(jobs.recommend);
        const sources = jobs.recommend?.result.sources || [];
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
    setEditing(source);
    setDraft(source ? {
      ...source,
      keywords: (source.keywords || []).join("、"),
    } : { ...newSource(domains), ...preset });
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!draft) return;
    void run("source", async () => {
      const rawUrl = draft.url.trim();
      const url = draft.adapter === "tavily_search" && !/^https?:\/\//i.test(rawUrl)
        ? `https://api.tavily.com/search?q=${encodeURIComponent(rawUrl)}&topic=news`
        : rawUrl;
      await api(editing ? `/sources/${editing.id}` : "/sources", {
        method: editing ? "PATCH" : "POST",
        body: JSON.stringify({ ...draft, url, revision_id: editing?.revision_id }),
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
        body: JSON.stringify({ revision_id: source.revision_id, locked: !source.locked }),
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

  const visibleSources = sources.filter((source) => {
    const query = sourceQuery.trim().toLocaleLowerCase();
    const matchesQuery = !query || [source.title, source.domain, source.url, source.adapter].some((value) => value.toLocaleLowerCase().includes(query));
    const matchesFilter = sourceFilter === "all" || (sourceFilter === "error" ? Boolean(source.last_error) : source.status === sourceFilter);
    return matchesQuery && matchesFilter;
  });
  const sourceHealthById = new Map(sourceHealth.map((item) => [item.source_id, item]));
  const selectedSources = visibleSources.filter((source) => selectedSourceIds.includes(source.id));
  const allVisibleSelected = visibleSources.length > 0 && selectedSources.length === visibleSources.length;
  const startableSelected = selectedSources.filter((source) => Boolean(source.sampled_at) && !source.last_error && source.status !== "active");
  const activeSelected = selectedSources.filter((source) => source.status === "active");
  const deletableSelected = selectedSources.filter((source) => !source.locked);
  const runBulkAction = (action: "sample" | "enable" | "pause" | "delete") => {
    if (!selectedSources.length) return;
    if (action === "delete" && !window.confirm(`永久删除所选 ${deletableSelected.length} 个未锁定来源及其候选线索？${selectedSources.length - deletableSelected.length ? `另有 ${selectedSources.length - deletableSelected.length} 个锁定来源将跳过。` : ""}`)) return;
    void run(`bulk-${action}`, async () => {
      const succeeded: string[] = [];
      const failed: string[] = [];
      const targets = action === "sample" ? selectedSources
        : action === "enable" ? startableSelected
          : action === "pause" ? activeSelected : deletableSelected;
      for (const source of targets) {
        try {
          if (action === "delete") {
            await api(`/sources/${source.id}?revision_id=${encodeURIComponent(source.revision_id)}`, { method: "DELETE" });
          } else {
            const result = await api<{ source: FeedSource; imported_count?: number }>(`/sources/${source.id}/${action}`, {
              method: "POST",
              body: JSON.stringify({ revision_id: source.revision_id }),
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

  const findSources = (catalog: boolean) =>
    run(catalog ? "catalog" : "recommend", async () => {
      const result = await api<{ sources: SourceSuggestion[]; preset_keywords?: string[]; model_uid?: string }>(
        catalog ? "/catalog/match" : "/sources/recommend",
        { method: "POST", body: JSON.stringify(catalog ? { domains } : {}), timeoutMs: 90000 },
      );
      setSuggestions(result.sources);
      setKeywords(result.preset_keywords || []);
      setUnselected(result.sources.filter((source) => !source.selected).map((source) => source.url));
      setNotice(result.sources.length
        ? `找到 ${result.sources.length} 个候选来源，请确认后登记。`
        : "暂未找到新的候选来源。");
    });

  const rescreenRecent = () =>
    run("rescreen", async () => {
      if (!window.confirm("将使用 V5.4 0-Token 规则 + 严苛证据分级重新筛选近 14 天未收录条目，并重构今日简报。是否继续？")) {
        return;
      }
      const res = await api<{ processed: number; generated: number; filtered: number; cleared_previous?: number }>(
        "/discovery/rescreen",
        { method: "POST", body: JSON.stringify({ days: 14, include_unscored: true }), timeoutMs: 120000 },
      );
      setNotice(
        `高级降噪重筛完成：清理旧记录 ${res.cleared_previous ?? 0} 条，本轮处理 ${res.processed} 条（保留 ${res.generated} 条，过滤 ${res.filtered} 条）。`,
      );
      await load();
      onChanged();
    });

  const existing = new Set(sources.map((source) => source.url));
  const visible = (suggestions ?? (showScheduled ? scheduled?.result.sources : []) ?? [])
    .filter((source) => !existing.has(source.url));
  const picked = visible.filter((source) => !unselected.includes(source.url));

  const discardUnusedRecommendations = async (keepUrls: string[]) => {
    if (!suggestions && scheduled?.result.sources?.length) {
      await api<{ dismissed: number; retained: number }>("/sources/recommend/dismiss", {
        method: "POST", body: JSON.stringify({ keep_urls: keepUrls }),
      });
      setScheduled((current) => current ? {
        ...current,
        result: { ...current.result, sources: current.result.sources?.filter((source) => keepUrls.includes(source.url)) },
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
            interval_hours: source.interval_hours,
            keywords: source.keywords,
            profile_query: source.id.startsWith("focus-"),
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
      <Card title="知识源" icon={Radio} className="discovery-source-list discovery-source-settings"
        action={
          <div className="discovery-source-actions">
            <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void findSources(false)}>
              <Sparkles size={15} aria-hidden="true" /> {busy === "recommend" ? "推荐中…" : "AI 推荐"}
            </button>
            <button type="button" className="workspace-primary" disabled={Boolean(busy)} onClick={() => openDraft(null)}>
              <Plus size={16} aria-hidden="true" /> 添加来源
            </button>
          </div>
        }
      >
        <div className="discovery-source-controls">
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
            <details className="settings-disclosure discovery-source-more">
              <summary>更多操作 <ChevronDown size={15} aria-hidden="true" /></summary>
              <div className="discovery-source-actions">
                <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void findSources(true)}>
                  {busy === "catalog" ? "匹配中…" : "匹配精选来源"}
                </button>
                <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void rescreenRecent()}>
                  {busy === "rescreen" ? "重筛中…" : "高级降噪重筛"}
                </button>
              </div>
            </details>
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
                  <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void runBulkAction("sample")}>
                    {busy === "bulk-sample" ? "试采中…" : `试采（${selectedSources.length}）`}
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
        {draft && (
          <form className="workspace-form discovery-source-form" onSubmit={submit}>
            <h3>{editing ? "编辑来源" : "添加公开来源"}</h3>
            <div className="workspace-two">
              <label>来源名称
                <input ref={editor} required value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
              </label>
              <label>采集方式
                <select value={draft.adapter} disabled={Boolean(editing)} onChange={(e) => setDraft({ ...draft, adapter: e.target.value as FeedSource["adapter"] })}>
                  {Object.entries(adapterLabels).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
                </select>
              </label>
            </div>
            <label>{draft.adapter === "tavily_search" ? "公开检索词或 HTTPS 地址" : "公开 HTTPS 地址"}
              <input required readOnly={Boolean(editing)} type={draft.adapter === "tavily_search" ? "text" : "url"}
                value={draft.url} onChange={(e) => setDraft({ ...draft, url: e.target.value })} />
            </label>
            <div className="workspace-two">
              <label>领域
                <select value={draft.domain} onChange={(e) => setDraft({ ...draft, domain: e.target.value })}>
                  {[...new Set([...domains, draft.domain])].map((domain) => <option key={domain}>{domain}</option>)}
                </select>
              </label>
              <label>采集间隔（小时）
                <input required type="number" min={1} max={720} value={draft.interval_hours}
                  onChange={(e) => setDraft({ ...draft, interval_hours: e.target.value === "" ? "" : e.target.valueAsNumber })} />
              </label>
            </div>
            <label>来源关键词（选填）
              <input value={draft.keywords} onChange={(e) => setDraft({ ...draft, keywords: e.target.value })} placeholder="多个词用顿号或逗号分隔" />
              <small>常规采集时，保留标题命中任一关键词的条目。</small>
            </label>
            <div className="discovery-source-actions">
              <button type="submit" className="workspace-primary" disabled={Boolean(busy)}>{editing ? "保存来源" : "登记来源"}</button>
              <button type="button" className="workspace-btn" onClick={() => setDraft(null)} disabled={Boolean(busy)}>取消</button>
            </div>
          </form>
        )}
        {(visible.length > 0 || keywords.length > 0) && (
          <section className="discovery-suggestions" aria-label="待确认来源">
            <div className="discovery-suggestions-head">
              <h3>{suggestions ? "待确认来源" : "自动推荐的来源"}</h3>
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
              <label key={source.url} className="discovery-suggestion">
                <input type="checkbox" disabled={Boolean(busy)} checked={!unselected.includes(source.url)}
                  onChange={(e) => setUnselected((current) => e.target.checked
                    ? current.filter((url) => url !== source.url) : [...current, source.url])} />
                <span>
                  <strong>{source.title}</strong>
                  <small>{source.domain} · {adapterLabels[source.adapter]}</small>
                  <small>{source.url}</small>
                  {source.reason && <small>{source.reason}</small>}
                </span>
              </label>
            ))}
          </section>
        )}
        {!loaded && !error && <p className="workspace-note" role="status">正在加载知识源…</p>}
        {loaded && sources.length === 0 && <Empty>尚无知识源。可手动添加，也可从推荐中登记。</Empty>}
        {loaded && sources.length > 0 && visibleSources.length === 0 && <Empty>没有符合当前搜索和筛选条件的知识源。</Empty>}
        {visibleSources.map((source) => (
          <article key={source.id} className="discovery-source discovery-source-manage">
            <div>
              <label className="discovery-source-select">
                <input type="checkbox" checked={selectedSourceIds.includes(source.id)} disabled={Boolean(busy)}
                  onChange={(event) => setSelectedSourceIds((current) => event.target.checked
                    ? [...current, source.id] : current.filter((id) => id !== source.id))} />
                <span>选择</span>
              </label>
              <h3>{source.title}</h3>
              <div style={{ margin: "3px 0 5px" }}><SourceValueBadge health={sourceHealthById.get(source.id)} /></div>
              <p>{source.domain} · {adapterLabels[source.adapter]} · 间隔 {source.interval_hours} 小时 · {source.entry_count} 条线索</p>
              <p>{source.url}</p>
              {source.keywords?.length ? <p>来源关键词　{source.keywords.join("、")}</p> : null}
              {source.last_error && <p>{source.last_error}</p>}
            </div>
            <SourceStatus source={source} />
            <div className="discovery-source-actions">
              <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => openDraft(source)}>编辑</button>
              <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void sourceAction(source, "sample")}>
                试采集
              </button>
              {(source.status === "active" || (source.sampled_at && !source.last_error)) && (
                <button type="button" className="workspace-btn" disabled={Boolean(busy)}
                  onClick={() => void sourceAction(source, source.status === "active" ? "pause" : "enable")}>
                  {source.status === "active" ? "暂停" : "启动"}
                </button>
              )}
              <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void sourceAction(source, "lock")}>
                {source.locked ? "解锁" : "锁定"}
              </button>
              {!source.locked && (
                <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void run("remove", async () => {
                  await api(`/sources/${source.id}?revision_id=${encodeURIComponent(source.revision_id)}`, { method: "DELETE" });
                  if (editing?.id === source.id) setDraft(null);
                  await load();
                  onChanged();
                })}>删除</button>
              )}
            </div>
          </article>
        ))}
      </Card>
    </div>
  );
}
