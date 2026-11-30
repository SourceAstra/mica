import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Filter, Plus, Radio, Sparkles } from "lucide-react";
import { api, message } from "./api";
import { adapterLabels, discoveryDate, SourceStatus } from "./discoveryDisplay";
import type { DiscoveryOverview, FeedSource, SourceSuggestion } from "./types";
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
    const result = await api<{ sources: FeedSource[] }>("/sources", { signal });
    if (!signal?.aborted) {
      setSources(result.sources);
      setLoaded(true);
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void load(signal).catch((e) => { if (!signal.aborted) setError(message(e)); });
    void api<DiscoveryOverview>("/settings/discovery", { signal })
      .then(({ jobs }) => { if (!signal.aborted) setScheduled(jobs.recommend); })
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
          }),
        });
        saved++;
      }
    } finally {
      if (saved) {
        setNotice(`已登记 ${saved} 个来源，可以逐个试采集。`);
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
      <Card title="知识源" icon={Radio} className="discovery-source-list"
        action={
          <div className="discovery-source-actions">
            <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void rescreenRecent()}>
              <Filter size={15} aria-hidden="true" /> {busy === "rescreen" ? "重筛中…" : "高级降噪重筛"}
            </button>
            <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void findSources(true)}>匹配精选来源</button>
            <button type="button" className="workspace-btn" disabled={Boolean(busy)} onClick={() => void findSources(false)}>
              <Sparkles size={15} aria-hidden="true" /> {busy === "recommend" ? "推荐中…" : "AI 推荐"}
            </button>
            <button type="button" className="workspace-primary" disabled={Boolean(busy)} onClick={() => openDraft(null)}>
              <Plus size={16} aria-hidden="true" /> 添加来源
            </button>
          </div>
        }
      >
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
        {sources.map((source) => (
          <article key={source.id} className="discovery-source discovery-source-manage">
            <div>
              <h3>{source.title}</h3>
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
              {source.status !== "pending" && (
                <button type="button" className="workspace-btn" disabled={Boolean(busy)}
                  onClick={() => void sourceAction(source, source.status === "active" ? "pause" : "enable")}>
                  {source.status === "active" ? "暂停" : "启用"}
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
