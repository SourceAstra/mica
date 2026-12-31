import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import {
  ArrowRight,
  Bookmark,
  ChevronDown,
  GitCompare,
  PenLine,
  Plus,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { api, date, message } from "./api";
import type {
  ColumnSubtopic,
  KnowledgeEntry,
  Output,
  UserNote,
  VaultTopicCluster,
} from "./types";
import { ColumnWorkbench } from "./ColumnWorkbench";
import { TopicResearchWorkbench } from "./TopicResearchWorkbench";
import { creationRefs, type CreateOutputPreset, type CreationRefItem } from "./CreateOutputModal";
import type { ThemeSynthesisPayload } from "./RelatedDocsPanel";
import { MaterialProcessing } from "./MaterialProcessing";
import { MarkdownView } from "./MarkdownView";
import { TechnicalReadingAction } from "./TechnicalReading";
import { libraryTabs } from "./routes";
import type { LibraryTab } from "./routes";
import { Card, Empty, Modal, StatusPill, Tabs, WorkspacePageHeader } from "./ui";

export function LibraryView({
  tab,
  onTabChange,
  domains,
  initialDomain = "",
  initialTopicId = "",
  onDomainChange,
  openItemId,
  openOutput,
  openCreate,
  launchSynthesis,
  openKnowledge,
  openTopic,
  importFile,
  refreshKey = 0,
  onChanged,
}: {
  tab: LibraryTab;
  onTabChange: (tab: LibraryTab) => void;
  domains: string[];
  initialDomain?: string;
  initialTopicId?: string;
  onDomainChange?: (domain: string) => void;
  openItemId: (id: string) => void;
  openOutput: (o: Output) => void;
  openCreate: (preset: CreateOutputPreset) => void;
  launchSynthesis: (payload: ThemeSynthesisPayload) => void;
  openKnowledge: (id: string) => void;
  openTopic?: (topicId?: string) => void;
  importFile: () => void;
  refreshKey?: number;
  onChanged: () => void;
}) {
  type ColumnFilter = "all" | "active" | "anchored" | "archive";
  type ColumnSort = "default" | "count" | "anchored" | "recent";
  const [domain, setDomain] = useState(initialDomain);
  const [initialSubtopic, setInitialSubtopic] = useState("");
  const [columnFilter, setColumnFilter] = useState<ColumnFilter>("all");
  const [columnQuery, setColumnQuery] = useState("");
  const [columnSort, setColumnSort] = useState<ColumnSort>("default");

  const [kError, setKError] = useState("");

  // 专题专栏与高价值聚合选题
  const [clusters, setClusters] = useState<VaultTopicCluster[]>([]);
  const [clustersBusy, setClustersBusy] = useState(false);

  // 专题重命名
  const [renamingColumn, setRenamingColumn] = useState<VaultTopicCluster | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [renameBusy, setRenameBusy] = useState(false);
  const [renameError, setRenameError] = useState("");

  // 最近变化
  const [changes, setChanges] = useState<KnowledgeEntry[]>([]);

  // 收藏与笔记
  const [notes, setNotes] = useState<UserNote[]>([]);
  const [noteTitle, setNoteTitle] = useState("");
  const [noteBody, setNoteBody] = useState("");
  const [noteDomain, setNoteDomain] = useState("");
  const [noteBusy, setNoteBusy] = useState(false);
  const [noteFormOpen, setNoteFormOpen] = useState(false);
  const [noteQuery, setNoteQuery] = useState("");
  const [expandedNoteId, setExpandedNoteId] = useState("");

  const filteredNotes = useMemo(() => {
    const q = noteQuery.trim().toLowerCase();
    if (!q) return notes;
    return notes.filter(
      (n) =>
        n.title.toLowerCase().includes(q) ||
        (n.topic || "").toLowerCase().includes(q) ||
        (n.body || "").toLowerCase().includes(q),
    );
  }, [notes, noteQuery]);

  useEffect(() => {
    setDomain(initialDomain);
  }, [initialDomain]);

  const selectColumn = (nextDomain: string) => {
    setDomain(nextDomain);
    onDomainChange?.(nextDomain);
  };

  const submitColumnRename = async () => {
    const target = renamingColumn;
    if (!target || renameBusy) return;
    const next = renameDraft.trim();
    if (!next || next === target.topic) return;
    setRenameBusy(true);
    setRenameError("");
    try {
      await api("/library/topics/rename", {
        method: "POST",
        body: JSON.stringify({ topic: target.topic, new_topic: next }),
      });
      setRenamingColumn(null);
      if (domain === target.topic) selectColumn(next);
      onChanged();
    } catch (e) {
      setRenameError(message(e));
    } finally {
      setRenameBusy(false);
    }
  };

  useEffect(() => {
    const controller = new AbortController();
    setClustersBusy(true);
    api<{ clusters: VaultTopicCluster[] }>("/library/clusters?limit=30", {
      signal: controller.signal,
    })
      .then((res) => {
        if (!controller.signal.aborted) setClusters(res.clusters || []);
      })
      .catch(() => null)
      .finally(() => {
        if (!controller.signal.aborted) setClustersBusy(false);
      });
    return () => controller.abort();
  }, [refreshKey]);

  useEffect(() => {
    if (tab !== "changes") return;
    const controller = new AbortController();
    setKError("");
    api<{ entries: KnowledgeEntry[] }>("/knowledge/changes", { signal: controller.signal })
      .then((c) => {
        if (!controller.signal.aborted) setChanges(c.entries);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setKError(message(e));
      });
    return () => controller.abort();
  }, [tab, refreshKey]);

  useEffect(() => {
    if (tab !== "notes") return;
    setKError("");
    const controller = new AbortController();
    api<{ notes: UserNote[] }>(
      `/notes?topic=${encodeURIComponent(domain)}`,
      { signal: controller.signal },
    )
      .then((d) => {
        if (!controller.signal.aborted) setNotes(d.notes);
      })
      .catch((e) => { if (!controller.signal.aborted) setKError(message(e)); });
    return () => controller.abort();
  }, [tab, domain, refreshKey]);

  const openSubtopicSynthesize = (sub: ColumnSubtopic) => {
    const refs = creationRefs(sub.docs);
    if (refs.length) openCreate({ refs, title: sub.title, docType: sub.doc_type, prefill: true });
  };

  const runCompare = async (pageIds: string[]) => {
    if (pageIds.length < 2) return;
    setKError("");
    try {
      const res = await api<{ output: Output }>("/outputs/compare", {
        method: "POST",
        body: JSON.stringify({
          page_ids: pageIds,
          request_id: crypto.randomUUID(),
        }),
      });
      onChanged();
      openOutput(res.output);
    } catch (e) {
      setKError(message(e));
    }
  };

  const submitNote = async (e: FormEvent) => {
    e.preventDefault();
    setNoteBusy(true);
    try {
      await api("/notes", {
        method: "POST",
        body: JSON.stringify({
          title: noteTitle,
          body: noteBody,
          topic: noteDomain.trim() || domain || domains[0] || "未分类",
        }),
      });
      setNoteTitle("");
      setNoteBody("");
      setNoteDomain("");
      setNoteFormOpen(false);
      const d = await api<{ notes: UserNote[] }>(`/notes?topic=${encodeURIComponent(domain)}`);
      setNotes(d.notes);
    } catch (err) {
      setKError(message(err));
    } finally {
      setNoteBusy(false);
    }
  };

  const coreClusters = clusters.filter((c) => !c.is_archive);
  const archiveClusters = clusters.filter((c) => c.is_archive);
  const activeCount = coreClusters.filter((c) => (c.recent_count ?? 0) > 0).length;
  const anchoredCount = coreClusters.filter((c) => (c.anchored_count ?? 0) > 0).length;
  const effectiveFilter: ColumnFilter = columnFilter === "archive" && !archiveClusters.length ? "all" : columnFilter;
  const filterItems: { id: ColumnFilter; label: string; count: number }[] = [
    { id: "all", label: "全部专栏", count: coreClusters.length },
    { id: "active", label: "近期活跃", count: activeCount },
    { id: "anchored", label: "已有精选", count: anchoredCount },
    ...(archiveClusters.length ? [{ id: "archive" as const, label: "历史归档", count: archiveClusters.length }] : []),
  ];
  const activeCluster = domain ? clusters.find((c) => c.topic === domain) || null : null;
  const queryNorm = columnQuery.trim().toLowerCase();
  const pool = effectiveFilter === "archive" ? archiveClusters : coreClusters.filter((c) =>
    effectiveFilter === "active" ? (c.recent_count ?? 0) > 0
      : effectiveFilter === "anchored" ? (c.anchored_count ?? 0) > 0 : true,
  );
  const matched = queryNorm
    ? pool.filter((c) => [c.topic, ...c.top_concepts, ...c.sample_docs.map((d) => d.title)].some((s) => s.toLowerCase().includes(queryNorm)))
    : pool;
  const visibleClusters = columnSort === "default" ? matched : [...matched].sort((a, b) =>
    columnSort === "count" ? b.count - a.count || (b.anchored_count ?? 0) - (a.anchored_count ?? 0)
      : columnSort === "anchored" ? (b.anchored_count ?? 0) - (a.anchored_count ?? 0) || b.count - a.count
      : (b.recent_count ?? 0) - (a.recent_count ?? 0) || b.count - a.count,
  );
  // 仅在默认无筛选无搜索时按主力/索引分层，避免破坏排序或检索预期。
  const isFeatured = (c: VaultTopicCluster) => (c.recent_count ?? 0) > 0 || ((c.anchored_count ?? 0) > 0 && c.count >= 5);
  const canTier = effectiveFilter === "all" && columnSort === "default" && !queryNorm;
  const featured = canTier ? visibleClusters.filter(isFeatured) : [];
  const indexed = canTier ? visibleClusters.filter((c) => !isFeatured(c)) : [];
  const columnGroups: [string, string, VaultTopicCluster[], boolean][] =
    canTier && featured.length && indexed.length
      ? [
          ["活跃与核心专栏", "近 7 天有更新，或已有精选沉淀的主力专栏", featured, false],
          ["更多专栏索引", "紧凑视图 · 点击进入专栏工作台", indexed, true],
        ]
      : [["", "", visibleClusters, false]];

  const renderColumnCard = (cl: VaultTopicCluster, compact: boolean) => {
    const anchored = cl.anchored_count ?? 0;
    const recent = cl.recent_count ?? 0;
    const pct = cl.count ? Math.round((anchored / cl.count) * 100) : 0;
    const tags = (
      <div className="v5-column-tags">
        {(cl.top_concepts || []).slice(0, 3).map((c) => <span key={c} className="v5-column-tag" title={c}>{c}</span>)}
      </div>
    );
    const bar = (
      <span className={`v5-column-bar${compact ? " is-mini" : ""}`} title={compact ? `精选率 ${pct}%` : undefined} aria-hidden={!compact}>
        <i style={{ width: `${pct}%` }} />
      </span>
    );
    return (
      <article key={cl.topic} className={`workspace-card v5-column-card${compact ? " is-compact" : ""}`}>
        <div className="v5-column-top">
          <h2 className="v5-column-card-title">
            <button type="button" className="v5-column-open" aria-label={`进入专栏 ${cl.topic}`} onClick={() => selectColumn(cl.topic)}>
              {cl.topic}
            </button>
          </h2>
          <div className="v5-column-top-right">
            <span className="v5-column-meta v5-tabular">
              {compact ? <><strong>{cl.count}</strong> 篇{anchored > 0 ? <> · <strong>{anchored}</strong> 精选</> : null}</>
                : cl.is_archive ? <span className="v5-column-recent is-archived">归档</span>
                : recent > 0 ? <span className="v5-column-recent">+{recent} 本周</span> : null}
            </span>
            <button
              type="button"
              className="v5-column-rename"
              aria-label={`重命名 ${cl.topic}`}
              title="重命名"
              disabled={renameBusy}
              onClick={() => { setRenameDraft(cl.topic); setRenameError(""); setRenamingColumn(cl); }}
            >
              <PenLine size={13} aria-hidden="true" />
            </button>
          </div>
        </div>
        {compact ? (
          <div className="v5-column-mini-bottom">{tags}{anchored > 0 ? bar : <ArrowRight size={13} className="v5-column-mini-arrow" aria-hidden="true" />}</div>
        ) : (
          <>
            <div className="v5-column-docs">
              {(cl.sample_docs || []).slice(0, 2).map((d) => (
                <div key={d.id} className="v5-column-doc" title={d.title}>
                  <i className={d.trust_tier === "ai_anchored" || d.trust_tier === "human_verified" ? "is-anchored" : ""} aria-hidden="true" />
                  <span>{d.title}</span>
                </div>
              ))}
            </div>
            {tags}
            <div className="v5-column-foot">
              <div className="v5-column-stats v5-tabular">
                <span><strong>{cl.count}</strong> 资料 · <strong>{anchored}</strong> 精选 · <strong>{(cl.subtopics || []).length}</strong> 专题</span>
                <span className={anchored ? "is-accent" : ""}>{anchored ? `${pct}% 精选` : "待精选"}</span>
              </div>
              {bar}
            </div>
          </>
        )}
      </article>
    );
  };

  const inColumnWorkbench = tab === "columns" && Boolean(domain);

  return (
    <div className="workspace-library">
      {kError && <div className="workspace-error" role="alert">{kError}</div>}
      {inColumnWorkbench ? (
        <>
          <ColumnWorkbench
            domain={domain}
            allDomains={domains}
            cluster={activeCluster}
            initialSubtopic={initialSubtopic}
            refreshKey={refreshKey}
            onBack={() => {
              setInitialSubtopic("");
              selectColumn("");
            }}
            onImport={importFile}
            onSynthesizeSubtopic={openSubtopicSynthesize}
            onSynthesizeWithTheme={launchSynthesis}
            onCompareSelected={(pageIds) => void runCompare(pageIds)}
            onOpenTopicResearch={(sub) => {
              void (async () => {
                try {
                  const res = await api<{ branch: { id: string } }>("/domains/branches", {
                    method: "POST",
                    body: JSON.stringify({
                      domain,
                      name: sub.title,
                      keywords: (sub.concepts || []).slice(0, 4),
                      column_name: domain,
                      subtopic_title: sub.title,
                    }),
                  });
                  selectColumn("");
                  onChanged();
                  if (openTopic) openTopic(res.branch.id);
                  else onTabChange("topics");
                } catch (err) {
                  setKError(message(err));
                }
              })();
            }}
            onChanged={onChanged}
          />
        </>
      ) : (
        <>
      <WorkspacePageHeader
        compact
        title="智库"
        navigation={
          <Tabs
            className="workspace-tabs-line"
            label="智库子视图"
            active={tab}
            onChange={onTabChange}
            items={libraryTabs.filter(
              (t) => t.id === "columns" || t.id === "topics" || t.id === "changes" || t.id === "notes",
            )}
          />
        }
        actions={
          <>
            <MaterialProcessing refreshKey={refreshKey} onChanged={onChanged} />
            <button type="button" className="workspace-primary" onClick={importFile}>
              <Plus size={16} aria-hidden="true" /> 导入资料
            </button>
          </>
        }
      />

      {tab === "topics" && (
        <TopicResearchWorkbench
          domains={domains}
          initialTopicId={initialTopicId}
          refreshKey={refreshKey}
          openColumn={(col, subtopicTitle) => {
            setInitialSubtopic(subtopicTitle || "");
            selectColumn(col);
            onTabChange("columns");
          }}
          openKnowledge={openKnowledge}
          openItemId={openItemId}
          openCreate={openCreate}
          onChanged={onChanged}
        />
      )}

      {tab === "columns" && !domain && (
        <div className="workspace-stack v5-library-columns">
          <div className="v5-column-toolbar">
            <Tabs
              className="v5-segmented v5-column-filters"
              label="专栏筛选"
              active={effectiveFilter}
              onChange={setColumnFilter}
              items={filterItems}
            />
            <div className="v5-column-controls">
              <label className="v5-notes-search v5-column-search">
                <Search size={14} aria-hidden="true" />
                <input
                  value={columnQuery}
                  onChange={(e) => setColumnQuery(e.target.value)}
                  placeholder="搜索专栏、概念或文章…"
                  aria-label="搜索知识专栏"
                />
                {columnQuery && (
                  <button
                    type="button"
                    className="v5-library-clear"
                    aria-label="清空搜索"
                    onClick={() => setColumnQuery("")}
                  >
                    <X size={13} aria-hidden="true" />
                  </button>
                )}
              </label>
              <select
                className="v5-column-sort"
                aria-label="专栏排序"
                value={columnSort}
                onChange={(e) => setColumnSort(e.target.value as ColumnSort)}
              >
                <option value="default">排序：综合活跃</option>
                <option value="count">排序：资料最多</option>
                <option value="anchored">排序：精选最多</option>
                <option value="recent">排序：最近更新</option>
              </select>
            </div>
          </div>

          {clustersBusy && !clusters.length && (
            <p className="workspace-note" role="status">正在聚簇专题专栏与聚合选题…</p>
          )}

          {visibleClusters.length > 0 ? columnGroups.map(([title, hint, list, compact]) => (
            <section key={title || "all"} className="v5-column-section">
              {title && (
                <div className="v5-column-section-head">
                  <h2>{title} <span className="v5-tabular">{list.length}</span></h2>
                  <small>{hint}</small>
                </div>
              )}
              <div className={`v5-column-grid${compact ? " is-compact" : ""}`}>
                {list.map((cl) => renderColumnCard(cl, compact))}
              </div>
            </section>
          )) : (
            !clustersBusy && <Empty>{queryNorm ? "当前搜索下暂无匹配的专题专栏。" : "当前筛选范围暂无专题专栏。"}</Empty>
          )}
        </div>
      )}

      {tab === "changes" && (
        <Card title="已提交知识变化流（Knowledge Changes）">
          {changes.length ? (
            changes.map((c) => (
              <button
                key={c.revision_id}
                className="workspace-row"
                onClick={() => openKnowledge(c.id)}
              >
                <span className="workspace-glyph">
                  <GitCompare size={19} />
                </span>
                <span className="workspace-fill">
                  <b>
                    [{c.change_kind}] {c.title}
                  </b>
                  <small>
                    {c.primary_topic} · {c.phase || "steady"} · {date(c.updated_at)}
                  </small>
                </span>
                <StatusPill tone={c.status === "retracted" ? "danger" : "neutral"}>
                  {c.status}
                </StatusPill>
              </button>
            ))
          ) : (
            <Empty>尚无已提交知识变化记录。</Empty>
          )}
        </Card>
      )}

      {tab === "notes" && (
        <div className="workspace-wide v5-notes-page">
          <div className="v5-notes-toolbar">
            <div className="v5-notes-count v5-tabular">
              共 <strong>{filteredNotes.length}</strong> 篇
              {noteQuery && <span> · 命中 {filteredNotes.length}/{notes.length}</span>}
            </div>
            <label className="v5-notes-search">
              <Search size={14} aria-hidden="true" />
              <input
                value={noteQuery}
                onChange={(e) => setNoteQuery(e.target.value)}
                placeholder="按标题、专栏或内容筛选笔记…"
                aria-label="筛选收藏与笔记"
              />
              {noteQuery && (
                <button
                  type="button"
                  className="v5-library-clear"
                  aria-label="清空筛选"
                  onClick={() => setNoteQuery("")}
                >
                  <X size={13} aria-hidden="true" />
                </button>
              )}
            </label>
            <button
              type="button"
              className={`v5-btn${noteFormOpen ? " soft" : " primary"}`}
              aria-expanded={noteFormOpen}
              onClick={() => setNoteFormOpen((v) => !v)}
            >
              {noteFormOpen ? <><X size={14} aria-hidden="true" /> 收起新建</> : <><Plus size={14} aria-hidden="true" /> 新建笔记</>}
            </button>
          </div>

          {noteFormOpen && (
            <Card title="新建个人笔记（AI 不可改写）" icon={Bookmark}>
              <form className="workspace-form" onSubmit={submitNote}>
                <div className="workspace-two">
                  <label>
                    标题
                    <input
                      required
                      value={noteTitle}
                      onChange={(e) => setNoteTitle(e.target.value)}
                      placeholder="例如：CPO 运维边界的关键参数备忘"
                    />
                  </label>
                  <label>
                    所属专栏
                    <input
                      value={noteDomain}
                      onChange={(e) => setNoteDomain(e.target.value)}
                      placeholder="留空归入「未分类」"
                    />
                  </label>
                </div>
                <label>
                  内容
                  <textarea
                    required
                    rows={5}
                    value={noteBody}
                    onChange={(e) => setNoteBody(e.target.value)}
                    placeholder="记录你的个人理解、实验结论或待验证假设…"
                  />
                </label>
                <button className="workspace-primary" disabled={noteBusy}>
                  {noteBusy ? "正在保存…" : "保存笔记"}
                </button>
              </form>
            </Card>
          )}

          {filteredNotes.length ? (
            <div className="v5-notes-list">
              {filteredNotes.map((n) => {
                const expanded = expandedNoteId === n.id;
                return (
                  <article key={n.id} className={`v5-notecard${expanded ? " expanded" : ""}`}>
                    <button
                      type="button"
                      className="v5-notecard-head"
                      aria-expanded={expanded}
                      onClick={() => setExpandedNoteId(expanded ? "" : n.id)}
                    >
                      <span className="v5-badge neutral">{n.topic || "未分类"}</span>
                      <strong className="v5-notecard-title" title={n.title}>{n.title}</strong>
                      <small className="v5-tabular">
                        {date(n.updated_at)} · 引用 {n.citations.length} 条
                      </small>
                      <ChevronDown size={15} aria-hidden="true" className={`v5-notecard-chev${expanded ? " up" : ""}`} />
                    </button>
                    {!expanded && (
                      <p className="v5-notecard-preview">{n.body}</p>
                    )}
                    {expanded && (
                      <div className="v5-notecard-body">
                        <MarkdownView content={n.body} compact allowRemoteImages={false} />
                        {(n.citations || []).length > 0 && (
                          <div className="v5-notecard-cites">
                            <span className="workspace-note">引用来源：</span>
                            {(n.citations || []).map((c, i) => {
                              const label = c.title || c.page_id || c.source_item_id || c.url || "";
                              return c.url ? (
                                <a
                                  key={i}
                                  className="v5-badge neutral v5-cite-link"
                                  href={c.url}
                                  target="_blank"
                                  rel="noreferrer"
                                  title={c.excerpt || c.title || c.url}
                                >
                                  {label} ↗
                                </a>
                              ) : (
                                <span key={i} className="v5-badge neutral" title={c.excerpt || c.title || ""}>
                                  {label}
                                </span>
                              );
                            })}
                          </div>
                        )}
                        <div className="workspace-actions" style={{ margin: "10px 0 0" }}>
                          {(() => {
                            // 伴读笔记回开双栏：优先显式身份，存量笔记按 page/source_item 推导；无法推导（仅 url）则不显示。
                            const cs = n.citations || [];
                            const explicit = cs.find((x) => x.reading_target_type && x.reading_target_id);
                            if (explicit) {
                              return (
                                <TechnicalReadingAction
                                  targetType={explicit.reading_target_type!}
                                  targetId={explicit.reading_target_id!}
                                  className="workspace-btn"
                                />
                              );
                            }
                            const pageCite = cs.find((x) => x.page_id);
                            if (pageCite) {
                              return (
                                <TechnicalReadingAction targetType="knowledge_page" targetId={pageCite.page_id!} className="workspace-btn" />
                              );
                            }
                            const itemCite = cs.find((x) => x.source_item_id);
                            if (itemCite) {
                              return (
                                <TechnicalReadingAction targetType="item" targetId={itemCite.source_item_id!} className="workspace-btn" />
                              );
                            }
                            return null;
                          })()}
                          <button
                            className="workspace-primary"
                            onClick={() => {
                              const refs: CreationRefItem[] = [
                                { type: "note", id: n.id, title: n.title },
                              ];
                              for (const c of n.citations || []) {
                                if (c.page_id) {
                                  refs.push({
                                    type: "knowledge_page",
                                    id: c.page_id,
                                    title: c.title || c.page_id,
                                  });
                                } else if (c.source_item_id) {
                                  refs.push({
                                    type: "item",
                                    id: c.source_item_id,
                                    title: c.title || c.source_item_id,
                                  });
                                }
                              }
                              openCreate({
                                refs,
                                title: n.title,
                                docType: "tech_doc",
                                instructions: `基于个人笔记展开调研备忘：\n${(n.body || "").slice(0, 800)}`,
                                prefill: true,
                                prefillId: n.id,
                              });
                            }}
                          >
                            进入创作平台
                          </button>
                          <button
                            className="workspace-btn"
                            onClick={async () => {
                              if (!window.confirm(`永久删除笔记「${n.title}」？`)) return;
                              try {
                                await api(`/notes/${n.id}`, { method: "DELETE" });
                                setNotes((prev) => prev.filter((x) => x.id !== n.id));
                              } catch (e) { setKError(message(e)); }
                            }}
                          >
                            <Trash2 size={14} /> 删除
                          </button>
                        </div>
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
          ) : (
            <Empty>{notes.length ? "当前筛选下暂无笔记。" : "还没有笔记：伴读「存为精读笔记」、有据问答「保存为笔记」都会汇入这里，也可点右上角「新建笔记」。"}</Empty>
          )}
        </div>
      )}
        </>
      )}

      {renamingColumn && (
        <Modal
          title={`重命名专题「${renamingColumn.topic}」`}
          close={() => !renameBusy && setRenamingColumn(null)}
        >
          <form
            className="workspace-form"
            onSubmit={(e) => {
              e.preventDefault();
              void submitColumnRename();
            }}
          >
            <input
              value={renameDraft}
              onChange={(e) => setRenameDraft(e.target.value)}
              autoFocus
              aria-label="新专题名"
              disabled={renameBusy}
            />
            {renameError && (
              <p className="workspace-error" role="alert" style={{ margin: 0 }}>
                {renameError}
              </p>
            )}
            <p className="workspace-note" style={{ margin: 0 }}>
              专题下 {renamingColumn.count} 篇资料的主专题、专题标签与独立知识页会一起改用新名字。
            </p>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button
                type="button"
                className="workspace-btn"
                disabled={renameBusy}
                onClick={() => setRenamingColumn(null)}
              >
                取消
              </button>
              <button
                type="submit"
                className="workspace-primary"
                disabled={renameBusy || !renameDraft.trim() || renameDraft.trim() === renamingColumn.topic}
              >
                {renameBusy ? "重命名中…" : "重命名"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}
