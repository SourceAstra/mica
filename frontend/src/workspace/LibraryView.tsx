import { useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  Bookmark,
  ChevronDown,
  Download,
  Ellipsis,
  GitCompare,
  MessageSquare,
  PenLine,
  Plus,
  Search,
  ShieldCheck,
  Tag,
  AppWindow,
  BookOpen,
  Trash2,
  X,
} from "lucide-react";
import { api, date, message } from "./api";
import { WebOriginalFrame } from "./webOriginal";
import type {
  ColumnSubtopic,
  Item,
  KnowledgeDiff,
  KnowledgeEntry,
  RelatedDoc,
  Output,
  OutputLanguageSettingsRecord,
  ReadingEvaluation,
  UnifiedVaultDoc,
  UserNote,
  VaultTopicCluster,
  VerificationResult,
} from "./types";
import { ColumnWorkbench } from "./ColumnWorkbench";
import { CreateOutputModal, type CreateOutputPreset, type CreationRefItem } from "./CreateOutputModal";
import { MaterialProcessing } from "./MaterialProcessing";
import { MarkdownView } from "./MarkdownView";
import { EvaluationBadge } from "./EvaluationBadge";
import { buildThemeSynthesis, RelatedDocsPanel, type ThemeSynthesisPayload } from "./RelatedDocsPanel";
import "./knowledgeDetail.css";
import { SilentEvaluationBadge, TechnicalReadingAction } from "./TechnicalReading";
import { TopicTagsModal } from "./TopicTagsModal";
import { libraryLocation, libraryTabs } from "./routes";
import type { LibraryTab } from "./routes";
import { Card, Empty, FullscreenButton, LocalBadge, Modal, StatusPill, Tabs, WorkspaceDetail, WorkspacePageHeader, useFullscreen } from "./ui";

export function LibraryView({
  tab,
  onTabChange,
  domains,
  initialDomain = "",
  onDomainChange,
  openItemId,
  openOutput,
  openKnowledge,
  importFile,
  refreshKey = 0,
  onChanged,
}: {
  tab: LibraryTab;
  onTabChange: (tab: LibraryTab) => void;
  domains: string[];
  initialDomain?: string;
  onDomainChange?: (domain: string) => void;
  openItem?: (i: Item) => void;
  openItemId: (id: string) => void;
  openOutput: (o: Output) => void;
  openKnowledge: (id: string) => void;
  importFile: () => void;
  refreshKey?: number;
  onChanged: () => void;
}) {
  type ColumnFilter = "all" | "active" | "anchored" | "archive";
  const [domain, setDomain] = useState(initialDomain);
  const [query, setQuery] = useState("");
  const [columnFilter, setColumnFilter] = useState<ColumnFilter>("all");
  const [verifyingId, setVerifyingId] = useState("");

  // 跨专栏即时检索结果
  const [vaultDocs, setVaultDocs] = useState<UnifiedVaultDoc[]>([]);
  const [vaultNext, setVaultNext] = useState<number | null>(null);
  const [kBusy, setKBusy] = useState(false);
  const [kError, setKError] = useState("");
  const pendingVault = useRef<AbortController | null>(null);
  // selectedIds stores typed keys: "knowledge_page:<id>" or "item:<id>"
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [compareBusy, setCompareBusy] = useState(false);
  const [createPreset, setCreatePreset] = useState<CreateOutputPreset | null>(null);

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
        (n.domain || "").toLowerCase().includes(q) ||
        (n.body || "").toLowerCase().includes(q),
    );
  }, [notes, noteQuery]);

  // 有据问答
  const [qaQuery, setQaQuery] = useState("");
  const [qaBusy, setQaBusy] = useState(false);
  const [qaResult, setQaResult] = useState<{
    answer_status: "answered" | "unknown";
    query: string;
    answer: string;
    citations: {
      page_id: string;
      revision_id: string;
      title: string;
      conditions: string;
      excerpt: string;
      source_item_id: string;
      start_line: number;
      end_line: number;
    }[];
    probe_suggestion: {
      should_prompt?: boolean;
      deduplicated?: boolean;
      reason?: string;
      text?: string;
      public_query?: string;
      domain?: string;
    } | null;
  } | null>(null);
  const [probeQueryDraft, setProbeQueryDraft] = useState("");
  const [probeMsg, setProbeMsg] = useState("");

  useEffect(() => {
    setDomain(initialDomain);
  }, [initialDomain]);

  const selectColumn = (nextDomain: string) => {
    setDomain(nextDomain);
    onDomainChange?.(nextDomain);
    setSelectedIds([]);
  };

  const submitColumnRename = async () => {
    const target = renamingColumn;
    if (!target || renameBusy) return;
    const next = renameDraft.trim();
    if (!next || next === target.domain) return;
    setRenameBusy(true);
    setRenameError("");
    try {
      await api("/library/topics/rename", {
        method: "POST",
        body: JSON.stringify({ topic: target.domain, new_topic: next }),
      });
      setRenamingColumn(null);
      if (domain === target.domain) selectColumn(next);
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

  const showCrossSearch = tab === "columns" && !domain && Boolean(query.trim());

  useEffect(() => {
    if (!showCrossSearch && tab !== "changes") {
      if (!showCrossSearch) {
        setVaultDocs([]);
        setVaultNext(null);
      }
      return;
    }
    pendingVault.current?.abort();
    const controller = new AbortController();
    pendingVault.current = controller;
    setKBusy(true);
    setKError("");
    const timer = window.setTimeout(() => {
      const qs = new URLSearchParams();
      if (query.trim()) qs.set("query", query.trim());
      qs.set("tier", "all");
      qs.set("scope", "active");
      qs.set("limit", "30");
      Promise.all([
        showCrossSearch
          ? api<{ documents: UnifiedVaultDoc[]; next_offset: number | null }>(
              `/library/unified?${qs.toString()}`,
              { signal: controller.signal },
            )
          : Promise.resolve(null),
        tab === "changes"
          ? api<{ entries: KnowledgeEntry[] }>("/knowledge/changes", {
              signal: controller.signal,
            })
          : Promise.resolve({ entries: [] }),
      ])
        .then(([u, c]) => {
          if (controller.signal.aborted) return;
          if (u) {
            setVaultDocs(u.documents || []);
            setVaultNext(u.next_offset ?? null);
          }
          if (tab === "changes") setChanges(c.entries);
        })
        .catch((e) => {
          if (!controller.signal.aborted) setKError(message(e));
        })
        .finally(() => {
          if (!controller.signal.aborted) setKBusy(false);
        });
    }, showCrossSearch ? 180 : 0);
    return () => {
      window.clearTimeout(timer);
      pendingVault.current?.abort();
      if (pendingVault.current === controller) pendingVault.current = null;
    };
  }, [tab, showCrossSearch, query, refreshKey]);

  const loadMoreVaultDocs = async () => {
    if (vaultNext === null || kBusy) return;
    pendingVault.current?.abort();
    const controller = new AbortController();
    pendingVault.current = controller;
    setKBusy(true);
    setKError("");
    const qs = new URLSearchParams();
    if (query.trim()) qs.set("query", query.trim());
    qs.set("tier", "all");
    qs.set("scope", "active");
    qs.set("limit", "30");
    qs.set("offset", String(vaultNext));
    try {
      const u = await api<{ documents: UnifiedVaultDoc[]; next_offset: number | null }>(
        `/library/unified?${qs.toString()}`,
        { signal: controller.signal },
      );
      if (!controller.signal.aborted) {
        setVaultDocs((prev) => [...prev, ...(u.documents || [])]);
        setVaultNext(u.next_offset ?? null);
      }
    } catch (e) {
      if (!controller.signal.aborted) setKError(message(e));
    } finally {
      if (!controller.signal.aborted) setKBusy(false);
      if (pendingVault.current === controller) pendingVault.current = null;
    }
  };

  useEffect(() => {
    if (tab !== "notes") return;
    const controller = new AbortController();
    api<{ notes: UserNote[] }>(
      `/notes?domain=${encodeURIComponent(domain)}&query=${encodeURIComponent(query)}`,
      { signal: controller.signal },
    )
      .then((d) => {
        if (!controller.signal.aborted) setNotes(d.notes);
      })
      .catch(() => null);
    return () => controller.abort();
  }, [tab, domain, query, refreshKey]);

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    );
  };

  const verifyToL3 = async (doc: UnifiedVaultDoc) => {
    if (!doc.revision_id) return;
    setVerifyingId(doc.id);
    setKError("");
    try {
      await api(`/knowledge/${encodeURIComponent(doc.id)}/verify`, {
        method: "POST",
        body: JSON.stringify({ revision_id: doc.revision_id }),
      });
      setVaultDocs((prev) =>
        prev.map((d) =>
          d.id === doc.id ? { ...d, trust_tier: "human_verified" } : d,
        ),
      );
      onChanged();
    } catch (e) {
      setKError(message(e));
    } finally {
      setVerifyingId("");
    }
  };

  const selectedPageIds = selectedIds
    .filter((k) => k.startsWith("knowledge_page:"))
    .map((k) => k.slice("knowledge_page:".length));

  const openSubtopicSynthesize = (sub: {
    title: string;
    doc_type?: "tech_doc" | "comparison";
    docs: { id: string; page_id?: string | null; title?: string; trust_tier?: string }[];
  }) => {
    const refs: CreationRefItem[] = sub.docs
      .filter((d) => Boolean(d.page_id || d.id))
      .map((d) => ({
        type: d.page_id ? ("knowledge_page" as const) : ("item" as const),
        id: (d.page_id || d.id) as string,
        title: d.title || d.id,
        trust_tier: d.trust_tier,
      }));
    if (!refs.length) return;
    setCreatePreset({
      refs,
      title: sub.title,
      docType: sub.doc_type === "comparison" ? "comparison" : "tech_doc",
      instructions: "",
      prefill: true,
    });
  };

  const runCompare = async (pageIds: string[] = selectedPageIds) => {
    if (pageIds.length < 2) return;
    setCompareBusy(true);
    setKError("");
    try {
      const res = await api<{ output: Output }>("/outputs/compare", {
        method: "POST",
        body: JSON.stringify({
          page_ids: pageIds,
          request_id: crypto.randomUUID(),
        }),
      });
      setSelectedIds([]);
      onChanged();
      openOutput(res.output);
    } catch (e) {
      setKError(message(e));
    } finally {
      setCompareBusy(false);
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
          domain: noteDomain.trim() || domain || domains[0] || "未分类",
        }),
      });
      setNoteTitle("");
      setNoteBody("");
      setNoteDomain("");
      setNoteFormOpen(false);
      const d = await api<{ notes: UserNote[] }>("/notes");
      setNotes(d.notes);
    } catch (err) {
      setKError(message(err));
    } finally {
      setNoteBusy(false);
    }
  };

  const runQa = async (e: FormEvent) => {
    e.preventDefault();
    if (!qaQuery.trim()) return;
    setQaBusy(true);
    setProbeMsg("");
    try {
      const res = await api<typeof qaResult>("/knowledge/qa", {
        method: "POST",
        body: JSON.stringify({
          query: qaQuery,
          domain,
          session_id: "web-session",
        }),
      });
      setQaResult(res);
      setProbeQueryDraft(res?.probe_suggestion?.public_query || "");
    } catch (err) {
      setKError(message(err));
    } finally {
      setQaBusy(false);
    }
  };

  const confirmProbe = async () => {
    if (!qaResult || !probeQueryDraft.trim()) return;
    try {
      const created = await api<{ question: { id: string; revision_id: string } }>(
        "/questions/suggest",
        {
          method: "POST",
          body: JSON.stringify({
            text: qaResult.query,
            public_query: probeQueryDraft,
            domain,
            origin: "qa_miss",
          }),
        },
      );
      await api(`/questions/${created.question.id}/accept`, {
        method: "POST",
        body: JSON.stringify({
          revision_id: created.question.revision_id,
          public_query: probeQueryDraft,
          confirm: true,
        }),
      });
      setProbeMsg("已挂起为待解问题探针；新证据通过门禁后将发出回响提醒。");
    } catch (err) {
      setProbeMsg(message(err));
    }
  };

  const saveQaAsNote = async () => {
    if (!qaResult || qaResult.answer_status !== "answered") return;
    try {
      const { default_titles } = await api<OutputLanguageSettingsRecord>("/settings/output-language");
      await api("/notes", {
        method: "POST",
        body: JSON.stringify({
          title: [default_titles?.qa_note, qaResult.query.slice(0, 80)].filter(Boolean).join(" · "),
          body: qaResult.answer,
          domain: domain || domains[0] || "未分类",
          citations: qaResult.citations,
          bookmarked: true,
        }),
      });
      setProbeMsg("已保存为笔记并保留原文定位。");
    } catch (e) {
      setProbeMsg(message(e));
    }
  };

  const coreClusters = clusters.filter((c) => !c.is_archive);
  const archiveClusters = clusters.filter((c) => c.is_archive);
  const activeCount = coreClusters.filter((c) => (c.recent_count ?? 0) > 0).length;
  const anchoredCount = coreClusters.filter((c) => (c.anchored_count ?? 0) > 0).length;
  const activeCluster = domain
    ? clusters.find((c) => c.domain === domain) || null
    : null;
  const qLower = query.trim().toLowerCase();
  const matchCluster = (cl: VaultTopicCluster) =>
    !qLower ||
    cl.domain.toLowerCase().includes(qLower) ||
    cl.top_concepts.some((c) => c.toLowerCase().includes(qLower)) ||
    (cl.subtopics || []).some((s) => s.title.toLowerCase().includes(qLower));
  const filteredCoreClusters = coreClusters.filter((cl) => {
    if (!matchCluster(cl)) return false;
    if (columnFilter === "active") return (cl.recent_count ?? 0) > 0;
    if (columnFilter === "anchored") return (cl.anchored_count ?? 0) > 0;
    return true;
  });
  const filteredArchiveClusters = archiveClusters.filter(matchCluster);
  const visibleClusters =
    columnFilter === "archive" ? filteredArchiveClusters : filteredCoreClusters;

  const openColumnSynthesis = (sub: ColumnSubtopic) => {
    openSubtopicSynthesize(sub);
  };

  const inColumnWorkbench = tab === "columns" && Boolean(domain);

  return (
    <div className="workspace-library">
      {inColumnWorkbench ? (
        <>
          {kError && (
            <div className="workspace-error" role="alert">
              {kError}
            </div>
          )}
          <ColumnWorkbench
            domain={domain}
            allDomains={Array.from(new Set([...domains, ...clusters.map((c) => c.domain)]))}
            cluster={activeCluster}
            refreshKey={refreshKey}
            onBack={() => selectColumn("")}
            onImport={importFile}
            onOpenKnowledge={openKnowledge}
            onOpenItemId={openItemId}
            onSynthesizeSubtopic={openColumnSynthesis}
            onSynthesizeWithTheme={({
              pageIds,
              itemIds,
              refs,
              defaultTitle,
              defaultInstructions,
              docType,
              prefill,
              prefillId,
            }) => {
              const fallbackRefs: CreationRefItem[] = [
                ...pageIds.map((id) => ({ type: "knowledge_page" as const, id, title: id })),
                ...itemIds.map((id) => ({ type: "item" as const, id, title: id })),
              ];
              setCreatePreset({
                refs: refs && refs.length ? refs : fallbackRefs,
                title: defaultTitle,
                docType,
                instructions: defaultInstructions,
                prefill: prefill === true,
                prefillId,
              });
            }}
            onCompareSelected={(pageIds) => void runCompare(pageIds)}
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
              (t) => t.id === "columns" || t.id === "changes" || t.id === "notes",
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

      {/* 统一指令栏：跨专栏检索 + 有据问答 */}
      <section className={`v5-library-command${qaResult ? " has-answer" : ""}`} aria-label="检索与有据问答">
        <div className="v5-library-command-row">
          <label className="v5-library-search">
            <Search size={16} aria-hidden="true" />
            <input
              aria-label="检索知识与资料"
              placeholder="搜索智库"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            {query && (
              <button
                type="button"
                className="v5-library-clear"
                aria-label="清空搜索"
                onClick={() => setQuery("")}
              >
                <X size={14} aria-hidden="true" />
              </button>
            )}
          </label>
          <form className="v5-library-qa" onSubmit={runQa}>
            <MessageSquare size={15} color="var(--v5-mica)" aria-hidden="true" />
            <input
              required
              aria-label="向智库有据提问"
              placeholder="向全库提问"
              value={qaQuery}
              onChange={(e) => setQaQuery(e.target.value)}
            />
            <button type="submit" className="v5-btn primary" disabled={qaBusy}>
              {qaBusy ? "检索中…" : "有据问答"}
            </button>
            {qaResult && (
              <button type="button" className="v5-btn" onClick={() => setQaResult(null)}>
                收起
              </button>
            )}
          </form>
        </div>

        {qaResult && (
          <div className="v5-qa-answer">
            <div>
              <div className="workspace-actions" style={{ marginBottom: 8 }}>
                <StatusPill tone={qaResult.answer_status === "answered" ? "ok" : "warn"}>
                  {qaResult.answer_status === "answered" ? "✓ 已核验有据回答" : "证据不足 (unknown)"}
                </StatusPill>
                {qaResult.answer_status === "answered" && (
                  <button type="button" className="v5-btn" onClick={saveQaAsNote}>
                    <Bookmark size={14} /> 保存为笔记
                  </button>
                )}
              </div>
              <MarkdownView content={qaResult.answer} allowRemoteImages={false} />
              {qaResult.citations.length > 0 && (
                <div className="workspace-actions" style={{ marginTop: 8 }}>
                  {qaResult.citations.map((c) => (
                    <button
                      type="button"
                      key={`${c.page_id || c.source_item_id}-${c.revision_id}`}
                      className="v5-btn soft"
                      onClick={() =>
                        c.page_id ? openKnowledge(c.page_id) : openItemId(c.source_item_id)
                      }
                    >
                      [{c.title}] 第 {c.start_line}–{c.end_line} 行
                    </button>
                  ))}
                </div>
              )}
            </div>

            {qaResult.answer_status === "unknown" && qaResult.probe_suggestion && (
              <div
                className="workspace-card"
                style={{
                  background: "var(--v5-warn-bg)",
                  borderColor: "var(--v5-warn-border)",
                  padding: "12px 14px",
                }}
              >
                <strong style={{ color: "var(--v5-warn)", fontSize: 12.5, display: "block", marginBottom: 4 }}>
                  检测到知识缺口 · QA Miss
                </strong>
                {qaResult.probe_suggestion.should_prompt ? (
                  <div className="workspace-form">
                    <small style={{ color: "var(--v5-muted)" }}>
                      确认脱敏公开检索词，交给后台持续追踪：
                    </small>
                    <input value={probeQueryDraft} onChange={(e) => setProbeQueryDraft(e.target.value)} />
                    <button type="button" className="v5-btn primary" onClick={confirmProbe}>
                      ＋ 挂起为后台问题探针
                    </button>
                  </div>
                ) : (
                  <p className="workspace-description">{qaResult.probe_suggestion.reason}</p>
                )}
                {probeMsg && <p className="workspace-note">{probeMsg}</p>}
              </div>
            )}
          </div>
        )}
      </section>

      {tab === "columns" && !domain && (
        <div className="workspace-stack" style={{ gap: 14 }}>
          <div className="v5-library-subbar" style={{ marginBottom: 0 }}>
            <Tabs
              className="v5-segmented"
              label="专栏筛选"
              active={columnFilter}
              onChange={setColumnFilter}
              items={[
                { id: "all", label: "全部专栏", count: coreClusters.length },
                { id: "active", label: "近期活跃", count: activeCount },
                { id: "anchored", label: "已有 L2/L3", count: anchoredCount },
                { id: "archive", label: "历史归档", count: archiveClusters.length },
              ]}
            />
            {query.trim() && (
              <span className="v5-library-count v5-tabular">
                匹配 {visibleClusters.length} 个专栏 · {vaultDocs.length} 篇全库文档
              </span>
            )}
          </div>

          {clustersBusy && !clusters.length && (
            <p className="workspace-note" role="status">正在聚簇专题专栏与聚合选题…</p>
          )}

          {visibleClusters.length > 0 ? (
            <div className="v5-column-grid">
              {visibleClusters.map((cl) => {
                const subs = cl.subtopics || [];
                const leadSub = subs[0];
                const isRecent = (cl.recent_count ?? 0) > 0;
                const hasAnchored = (cl.anchored_count ?? 0) > 0;
                const statusBadge = cl.is_archive
                  ? { label: "历史归档", tone: "neutral" }
                  : isRecent
                    ? { label: `近7天 +${cl.recent_count}`, tone: "neutral" }
                    : hasAnchored
                      ? { label: `L2/L3 ${cl.anchored_count}`, tone: "info" }
                      : { label: "专业专栏", tone: "neutral" };
                const focusLine =
                  leadSub?.title ||
                  (cl.top_concepts.length
                    ? `核心聚焦：${cl.top_concepts.slice(0, 4).join(" · ")}`
                    : "点击进入专栏查看全部沉淀资料与聚合选题");
                return (
                  <article
                    key={cl.domain}
                    className="workspace-card v5-column-card"
                    onClick={() => selectColumn(cl.domain)}
                  >
                    <div className="v5-column-card-top">
                      <span className={`v5-badge ${statusBadge.tone}`}>{statusBadge.label}</span>
                      <span className="v5-column-card-count v5-tabular">{cl.count} 篇</span>
                    </div>

                    <h3 className="v5-column-card-title">{cl.domain}</h3>

                    <p className="v5-column-desc">
                      {focusLine}
                      {cl.top_concepts.length > 0 && leadSub ? `（${cl.top_concepts.slice(0, 3).join(" / ")}）` : ""}
                    </p>

                    <div className="v5-column-stats v5-tabular">
                      <span>资料 {cl.count}</span>
                      <span>·</span>
                      <span>L2/L3 {cl.anchored_count ?? 0}</span>
                      <span>·</span>
                      <span>聚合选题 {subs.length}</span>
                    </div>

                    <div className="v5-column-foot" onClick={(e) => e.stopPropagation()}>
                      <button
                        type="button"
                        className="v5-btn"
                        onClick={() => selectColumn(cl.domain)}
                      >
                        进入专栏
                      </button>
                      <button
                        type="button"
                        className="v5-btn"
                        title="重命名专题"
                        disabled={renameBusy}
                        onClick={() => {
                          setRenameDraft(cl.domain);
                          setRenameError("");
                          setRenamingColumn(cl);
                        }}
                      >
                        <PenLine size={15} aria-hidden="true" />
                        重命名
                      </button>
                    </div>
                  </article>
                );
              })}
            </div>
          ) : (
            !clustersBusy && (
              <Empty>
                {query.trim()
                  ? "未找到匹配的专题专栏，可查看下方跨专栏检索到的文档。"
                  : "当前筛选范围暂无专题专栏。"}
              </Empty>
            )
          )}

          {showCrossSearch && (
            <section className="v5-studio-sec" style={{ marginTop: 6 }}>
              <div className="v5-studio-sec-head">
                <div>
                  <h2>跨专栏匹配文档 ({vaultDocs.length})</h2>
                  <small>直接匹配全部专栏中的单篇资料，点击可查看或勾选多篇融合写作</small>
                </div>
                {selectedIds.length >= 1 && (
                  <div className="v5-library-subbar-right">
                    {selectedPageIds.length >= 2 && (
                      <button
                        type="button"
                        className="v5-btn"
                        disabled={compareBusy}
                        onClick={() => void runCompare()}
                      >
                        <GitCompare size={15} />
                        {compareBusy ? "正在生成…" : `对比矩阵 (${selectedPageIds.length})`}
                      </button>
                    )}
                    <button
                      type="button"
                      className="v5-btn"
                      onClick={() => setSelectedIds([])}
                    >
                      清空
                    </button>
                  </div>
                )}
              </div>

              {kError && (
                <div className="workspace-error" role="alert">
                  {kError}
                </div>
              )}
              {kBusy && !vaultDocs.length && <p role="status">正在跨专栏检索文档…</p>}
              {vaultDocs.length > 0 && (
                <div className="v5-asset-list">
                  {vaultDocs.map((doc) => {
                    const selKey = `${doc.target_type}:${doc.id}`;
                    const isL2 = doc.trust_tier === "ai_anchored";
                    const isL3 = doc.trust_tier === "human_verified";
                    return (
                      <div key={selKey} className="v5-asset-row">
                        <label className="workspace-inlinecheck" title="勾选以 AI 融合撰写技术文档">
                          <input
                            type="checkbox"
                            checked={selectedIds.includes(selKey)}
                            onChange={() => toggleSelect(selKey)}
                          />
                        </label>
                        <button
                          type="button"
                          className="v5-asset-main"
                          onClick={() =>
                            doc.target_type === "knowledge_page"
                              ? openKnowledge(doc.id)
                              : openItemId(doc.id)
                          }
                        >
                          <strong>{doc.title}</strong>
                          <small>
                            {doc.summary || "点击打开详情与 AI 伴读"} · {doc.domain} · {date(doc.updated_at)}
                          </small>
                        </button>
                        <div style={{ display: "flex", gap: 5, flexWrap: "wrap", alignItems: "center" }}>
                          <EvaluationBadge
                            targetType={doc.target_type}
                            targetId={doc.id}
                            visibility={doc.visibility}
                            evaluation={doc.evaluation ?? null}
                            size="sm"
                            align="right"
                            onEvaluated={(res) =>
                              setVaultDocs((prev) =>
                                prev.map((d) =>
                                  d.target_type === doc.target_type && d.id === doc.id
                                    ? { ...d, evaluation: res.evaluation }
                                    : d,
                                ),
                              )
                            }
                          />
                          <span className={`v5-badge ${isL3 ? "solid-mica" : isL2 ? "mica" : "neutral"}`}>
                            {isL3 ? "L3 权威核验" : isL2 ? "L2 自动锚定" : "智库沉淀"}
                          </span>
                          {doc.visibility === "local_only" && <LocalBadge />}
                          {doc.status === "disputed" && (
                            <span className="v5-badge warn">冲突</span>
                          )}
                        </div>
                        <div style={{ display: "flex", gap: 5 }} className="v5-tabular">
                          <span className="v5-badge neutral">引用 {doc.usage?.output_count ?? 0}</span>
                          <span className="v5-badge neutral">MCP {doc.usage?.mcp_count ?? 0}</span>
                        </div>
                        <div style={{ textAlign: "right" }}>
                          {isL2 && doc.status !== "retracted" ? (
                            <button
                              type="button"
                              className="v5-btn soft"
                              style={{ padding: "4px 10px", fontSize: 12.5 }}
                              disabled={verifyingId === doc.id}
                              onClick={() => void verifyToL3(doc)}
                            >
                              {verifyingId === doc.id ? "核验中…" : "升格 L3 权威"}
                            </button>
                          ) : (
                            <button
                              type="button"
                              className="v5-btn"
                              style={{ padding: "4px 10px", fontSize: 12.5 }}
                              onClick={() =>
                                doc.target_type === "knowledge_page"
                                  ? openKnowledge(doc.id)
                                  : openItemId(doc.id)
                              }
                            >
                              查看详情
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
              {vaultNext !== null && (
                <button
                  type="button"
                  className="workspace-btn workspace-more"
                  disabled={kBusy}
                  onClick={() => void loadMoreVaultDocs()}
                >
                  {kBusy ? "正在加载…" : "加载更多匹配文档"}
                </button>
              )}
              {!kBusy && !vaultDocs.length && (
                <Empty>全库没有匹配 “{query.trim()}” 的文档。</Empty>
              )}
            </section>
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
                    {c.domain} · {c.phase || "steady"} · {date(c.updated_at)}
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
                      <span className="v5-badge neutral">{n.domain || "未分类"}</span>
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
                              setCreatePreset({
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
                              await api(`/notes/${n.id}`, { method: "DELETE" });
                              setNotes((prev) => prev.filter((x) => x.id !== n.id));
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

      {createPreset && (
        <CreateOutputModal
          preset={createPreset}
          close={() => setCreatePreset(null)}
          created={(out) => {
            setCreatePreset(null);
            setSelectedIds([]);
            onChanged();
            openOutput(out);
          }}
        />
      )}

      {renamingColumn && (
        <Modal
          title={`重命名专题「${renamingColumn.domain}」`}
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
                disabled={renameBusy || !renameDraft.trim() || renameDraft.trim() === renamingColumn.domain}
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

const verificationLabels: Record<string, string> = {
  integrity: "资料完整性",
  attribution: "来源定位",
  entailment: "原文支持",
  applicability: "适用条件",
  independence: "来源独立性",
  currency: "版本有效性",
  contradiction: "冲突证据",
};

const checkStates = {
  PASS: { label: "通过", tone: "ok" },
  FAIL: { label: "未通过", tone: "danger" },
  UNKNOWN: { label: "待确认", tone: "warn" },
  CONFLICT: { label: "存在冲突", tone: "warn" },
  NOT_APPLICABLE: { label: "不适用", tone: "neutral" },
} as const;

const verifyDecisions = {
  allow: "当前核验允许使用",
  review: "当前核验需要复核",
  block: "当前核验阻止使用",
};

function VerificationChecks({ checks }: { checks: VerificationResult["checks"] }) {
  return (
    <ul className="knowledge-check-list">
      {checks.map((check) => {
        const state = checkStates[check.status];
        return (
          <li className="knowledge-check" key={check.dimension}>
            <strong>{verificationLabels[check.dimension] || check.dimension}
              <StatusPill tone={state.tone}>{state.label}</StatusPill>
            </strong>
            <p>{check.reason}</p>
          </li>
        );
      })}
    </ul>
  );
}

type KnowledgeSidePanel = "related" | "evidence" | "actions";

const knowledgePanelTitles: Record<KnowledgeSidePanel, string> = {
  related: "关联文章",
  evidence: "核验证据",
  actions: "管理与分享",
};

export function KnowledgeDetailView({
  pageId,
  domains = [],
  onDeleted,
  onChanged,
  openOutput,
  openItemId,
  openKnowledge,
  onSynthesizeWithTheme,
}: {
  pageId: string;
  domains?: string[];
  onDeleted?: () => void;
  onChanged: () => void;
  openOutput: (o: Output) => void;
  openItemId?: (id: string) => void;
  openKnowledge?: (id: string) => void;
  onSynthesizeWithTheme?: (payload: ThemeSynthesisPayload) => void;
}) {
  const [data, setData] = useState<{
    entry: KnowledgeEntry;
    history: KnowledgeEntry[];
    markdown: string;
    verification: VerificationResult | null;
    evaluation?: ReadingEvaluation | null;
  } | null>(null);
  const [sidePanel, setSidePanel] = useState<KnowledgeSidePanel | null>(null);
  const panelRef = useRef<HTMLElement>(null);
  const panelTrigger = useRef<HTMLButtonElement | null>(null);
  const [relatedDocs, setRelatedDocs] = useState<RelatedDoc[]>([]);
  const [showDiff, setShowDiff] = useState(false);
  const [diffRead, setDiffRead] = useState<{ diff?: KnowledgeDiff; error?: string } | null>(null);
  const [diffRetry, setDiffRetry] = useState(0);
  const [retractReason, setRetractReason] = useState("");
  const [showRetract, setShowRetract] = useState(false);
  const [sharePreview, setSharePreview] = useState("");
  const [topicsOpen, setTopicsOpen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleteSourceToo, setDeleteSourceToo] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [fullscreen, setFullscreen] = useFullscreen();
  const hasRelated = Boolean(openItemId && openKnowledge && onSynthesizeWithTheme);
  const panelId = `knowledge-assist-${pageId}`;
  const panelHeadingId = `${panelId}-heading`;
  const currentRevisionId = data?.entry.revision_id;
  const currentRevisionIndex = data?.history.findIndex((entry) => entry.revision_id === currentRevisionId) ?? -1;
  const previousRevisionId = currentRevisionIndex < 0 ? undefined : data?.history[currentRevisionIndex + 1]?.revision_id;
  const onEvaluated = (evaluation: ReadingEvaluation) =>
    setData((current) => current && { ...current, evaluation });
  const [webView, setWebView] = useState(true);
  const sourceItemId = data?.entry.source_item_id || "";
  const webEligible = Boolean(data && data.entry.visibility === "public_source" && sourceItemId);

  const load = () => {
    setError("");
    api<NonNullable<typeof data>>(`/knowledge/${encodeURIComponent(pageId)}`)
      .then(setData)
      .catch((e) => setError(message(e)));
  };

  useEffect(() => {
    setRelatedDocs([]);
    setSidePanel(null);
    setShowDiff(false);
    setFullscreen(false);
    load();
  }, [pageId]);

  useEffect(() => {
    if (!sidePanel) return;
    panelRef.current?.focus({ preventScroll: true });
    panelRef.current?.scrollIntoView({ block: "nearest" });
  }, [sidePanel]);

  useEffect(() => {
    if (!showDiff || !currentRevisionId || !previousRevisionId) return;
    const controller = new AbortController();
    const { signal } = controller;
    const revisions = new URLSearchParams({ from: previousRevisionId, to: currentRevisionId });
    setDiffRead(null);
    api<{ diff: KnowledgeDiff }>(`/knowledge/${encodeURIComponent(pageId)}/diff?${revisions}`, { signal })
      .then(({ diff }) => {
        if (signal.aborted) return;
        setDiffRead(diff?.base_release_id === previousRevisionId && diff.current_release_id === currentRevisionId
          ? { diff } : { error: "比较结果与所选版本不一致。" });
      })
      .catch((e) => { if (!signal.aborted) setDiffRead({ error: message(e) }); });
    return () => controller.abort();
  }, [showDiff, pageId, currentRevisionId, previousRevisionId, diffRetry]);

  const assessImpact = async () => {
    if (!data) return;
    setBusy(true);
    setError("");
    try {
      const { default_titles } = await api<OutputLanguageSettingsRecord>("/settings/output-language");
      const res = await api<{ output: Output }>("/outputs", {
        method: "POST",
        body: JSON.stringify({
          kind: "decision_record",
          title: [default_titles?.impact, data.entry.title].filter(Boolean).join(" · ").slice(0, 500),
          source_id: data.entry.source_item_id,
          request_id: crypto.randomUUID(),
        }),
      });
      onChanged();
      openOutput(res.output);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const doShareCard = async () => {
    setError("");
    try {
      const res = await api<{ markdown: string }>("/exports/share-card", {
        method: "POST",
        body: JSON.stringify({
          kind: "knowledge_diff",
          target_id: pageId,
          confirm_public: true,
        }),
      });
      setSharePreview(res.markdown);
    } catch (e) {
      setError(message(e));
    }
  };

  const doRetract = async (e: FormEvent) => {
    e.preventDefault();
    if (!data) return;
    setBusy(true);
    setError("");
    try {
      await api(`/knowledge/${encodeURIComponent(pageId)}/retract`, {
        method: "POST",
        body: JSON.stringify({
          revision_id: data.entry.revision_id,
          reason: retractReason,
          request_id: crypto.randomUUID(),
          confirm: true,
        }),
      });
      setShowRetract(false);
      onChanged();
      load();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const verifyKnowledgeToL3 = async () => {
    if (!data || busy) return;
    setBusy(true);
    setError("");
    try {
      await api(`/knowledge/${encodeURIComponent(pageId)}/verify`, {
        method: "POST",
        body: JSON.stringify({ revision_id: data.entry.revision_id }),
      });
      onChanged();
      load();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const verification = data?.verification;
  const needsAttention = verification?.checks.filter((check) => check.status !== "PASS" && check.status !== "NOT_APPLICABLE") ?? [];
  const otherChecks = verification?.checks.filter((check) => check.status === "PASS" || check.status === "NOT_APPLICABLE") ?? [];
  const verificationNotice = verification?.decision === "block" ? "受限"
    : needsAttention.length > 0 ? `${needsAttention.length} 项待关注`
      : verification?.decision === "review" ? "需复核" : "";
  const closePanel = () => {
    setSidePanel(null);
    panelTrigger.current?.focus();
  };
  const showPanel = (panel: KnowledgeSidePanel, trigger: HTMLButtonElement) => {
    panelTrigger.current = trigger;
    setSidePanel((current) => current === panel ? null : panel);
  };
  const startCreation = () => {
    if (!data) return;
    onSynthesizeWithTheme?.(buildThemeSynthesis({
      type: "knowledge_page",
      id: pageId,
      title: data.entry.title,
      domain: data.entry.domain,
      trust_tier: data.entry.trust_tier,
    }, relatedDocs));
  };
  const diff = diffRead?.diff?.current_release_id === currentRevisionId &&
    diffRead?.diff?.base_release_id === previousRevisionId ? diffRead?.diff : undefined;
  const changedConditions = diff && diff.conditions_before !== diff.conditions_after;
  const changedSections = diff ? diff.section_diffs.filter((section) =>
    !changedConditions || section.section !== "solutions_conditions"
      || section.before !== (diff.conditions_before || "") || section.after !== diff.conditions_after,
  ) : [];
  const markdown = data?.markdown ?? "";
  const repeatedHeading = data ? `# ${data.entry.title}\n\n` : "";
  const readingMarkdown = repeatedHeading && markdown.startsWith(repeatedHeading)
    ? markdown.slice(repeatedHeading.length) : markdown;

  return (
    <WorkspaceDetail
      title={data?.entry.title || "知识详情"}
      backLabel="已发布知识"
      backHref={libraryLocation("knowledge")}
      actions={
        data && (
          <>
            {data.entry.visibility === "local_only" && <LocalBadge label="仅本地 · 不外发" />}
            <SilentEvaluationBadge
              targetType="knowledge_page"
              targetId={pageId}
              visibility={data.entry.visibility}
              initialEvaluation={data.evaluation ?? null}
              onEvaluated={onEvaluated}
            />
            {data.entry.visibility === "public_source" &&
              data.evaluation?.rating === "high_value" &&
              data.entry.trust_tier !== "human_verified" &&
              data.entry.status !== "retracted" && (
                <button
                  type="button"
                  className="v5-btn soft"
                  disabled={busy}
                  onClick={() => void verifyKnowledgeToL3()}
                >
                  <ShieldCheck size={15} aria-hidden="true" /> 升格 L3 权威
                </button>
              )}
            {onSynthesizeWithTheme && (
              <button type="button" className="workspace-primary" onClick={startCreation}>
                <PenLine size={15} aria-hidden="true" /> 去创作台
                {relatedDocs.length > 0 && <span>（{relatedDocs.length + 1} 篇）</span>}
              </button>
            )}
          </>
        )
      }
    >
      {error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {!data && !error && <p role="status">正在读取知识发布记录…</p>}
      {data && (
        <div className={`knowledge-reading-layout${sidePanel ? " with-assist" : ""}${fullscreen ? " workspace-fullscreen" : ""}`}>
          <div className="knowledge-reading-tools">
            <div className="knowledge-reading-links">
              <TechnicalReadingAction
                key={pageId}
                className="workspace-btn"
                targetType="knowledge_page"
                targetId={pageId}
                onSavedNote={onChanged}
                onEvaluated={({ evaluation }) => { if (evaluation) onEvaluated(evaluation); }}
              />
              {data.entry.status !== "active" && (
                <StatusPill tone={data.entry.status === "retracted" ? "danger" : "warn"}>
                  {data.entry.status === "retracted" ? "已撤回" : "存在争议"}
                </StatusPill>
              )}
            </div>
            <div className="knowledge-reading-links" role="group" aria-label="阅读辅助">
              {hasRelated && (
                <button type="button" className="workspace-btn" aria-controls={panelId} aria-expanded={sidePanel === "related"}
                  onClick={(event) => showPanel("related", event.currentTarget)}>
                  关联文章{relatedDocs.length > 0 ? ` · 已选 ${relatedDocs.length}` : ""}
                </button>
              )}
              {webEligible && (
                <button type="button" className="workspace-btn" aria-pressed={webView}
                  onClick={() => setWebView((value) => !value)}>
                  {webView ? <><BookOpen size={15} aria-hidden="true" /> 知识页</>
                    : <><AppWindow size={15} aria-hidden="true" /> 网页原件</>}
                </button>
              )}
              <button type="button" className="workspace-btn" aria-controls={panelId} aria-expanded={sidePanel === "evidence"}
                onClick={(event) => showPanel("evidence", event.currentTarget)}>
                核验证据{verificationNotice && ` · ${verificationNotice}`}
              </button>
              <FullscreenButton fullscreen={fullscreen} onToggle={() => setFullscreen((v) => !v)} />
              <button type="button" className="workspace-btn" aria-controls={panelId} aria-expanded={sidePanel === "actions"}
                onClick={(event) => showPanel("actions", event.currentTarget)}>
                <Ellipsis size={15} aria-hidden="true" /> 更多
              </button>
            </div>
          </div>
          <article className="workspace-reading-panel">
            {webView && webEligible ? (
              <WebOriginalFrame itemId={webEligible ? sourceItemId : ""} title={data.entry.title}
                onUnavailable={() => setWebView(false)} />
            ) : (
              <MarkdownView content={readingMarkdown} allowRemoteImages={data.entry.visibility === "public_source"} />
            )}
          </article>
          {sidePanel && (
            <aside id={panelId} ref={panelRef} tabIndex={-1} className="knowledge-assist settings-panel"
              aria-labelledby={panelHeadingId} onKeyDown={(event) => {
                if (event.key === "Escape" && !event.defaultPrevented) closePanel();
              }}>
              <header className="knowledge-assist-heading">
                <h3 id={panelHeadingId}>{knowledgePanelTitles[sidePanel]}</h3>
                <button type="button" className="workspace-icon" aria-label="收起辅助栏" onClick={closePanel}>
                  <X size={16} aria-hidden="true" />
                </button>
              </header>

              {sidePanel === "related" && openItemId && openKnowledge && (
                <RelatedDocsPanel
                  targetType="knowledge_page"
                  targetId={pageId}
                  docTitle={data.entry.title}
                  openItemId={openItemId}
                  openKnowledge={openKnowledge}
                  selection={{ documents: relatedDocs, onChange: setRelatedDocs }}
                />
              )}

              {sidePanel === "evidence" && (
                <>
                  {verification ? (
                    <section>
                      <p className="knowledge-verification-decision">{verifyDecisions[verification.decision]}</p>
                      {needsAttention.length > 0 && <VerificationChecks checks={needsAttention} />}
                      {otherChecks.length > 0 && (
                        <details className="knowledge-all-checks">
                          <summary>{needsAttention.length > 0 ? "其余" : "查看"} {otherChecks.length} 项核验</summary>
                          <VerificationChecks checks={otherChecks} />
                        </details>
                      )}
                    </section>
                  ) : <p className="knowledge-muted">尚无核验记录。</p>}
                  <section>
                    <h3>来源与版本</h3>
                    <p className="knowledge-muted">
                      {data.entry.visibility === "public_source" ? "公开来源资料" : "仅限本地访问"}
                      {` · 更新于 ${date(data.entry.updated_at)}`}
                    </p>
                    {previousRevisionId && (
                      <button type="button" className="workspace-btn" onClick={() => {
                        setDiffRead(null);
                        setShowDiff(true);
                      }}>
                        <GitCompare size={15} aria-hidden="true" /> 比较上一版本
                      </button>
                    )}
                  </section>
                </>
              )}

              {sidePanel === "actions" && (
                <section className="knowledge-management">
                  <div className="workspace-actions">
                    <button type="button" className="workspace-btn" disabled={busy} onClick={assessImpact}>
                      评估对我的影响
                    </button>
                    <button type="button" className="workspace-btn" disabled={busy} onClick={() => setTopicsOpen(true)}>
                      <Tag size={15} aria-hidden="true" /> 专题标签
                    </button>
                    <a className="workspace-btn" href={`/api/v1/knowledge/${encodeURIComponent(pageId)}/export`} download>
                      <Download size={16} aria-hidden="true" /> 导出 Markdown
                    </a>
                    {data.entry.visibility === "public_source" && (
                      <button type="button" className="workspace-btn" onClick={doShareCard}>生成公开分享卡</button>
                    )}
                  </div>

                  {data.entry.visibility === "public_source" && sharePreview && (
                    <div>
                      <h4>公开分享卡预览</h4>
                      <MarkdownView content={sharePreview} compact allowRemoteImages={false} />
                    </div>
                  )}

                  <div className="workspace-actions knowledge-management-removal">
                    {data.entry.status !== "retracted" && (
                      <button type="button" className="workspace-btn" aria-expanded={showRetract} disabled={busy}
                        onClick={() => setShowRetract((current) => !current)}>
                        撤回知识页
                      </button>
                    )}
                    <button type="button" className="workspace-btn" style={{ color: "var(--v5-danger)" }} disabled={busy}
                      onClick={() => {
                        setDeleteSourceToo(true);
                        setConfirmDelete(true);
                      }}>
                      <Trash2 size={15} aria-hidden="true" /> 删除知识页
                    </button>
                  </div>

                  {showRetract && data.entry.status !== "retracted" && (
                    <form className="workspace-form" onSubmit={doRetract}>
                      <label>
                        撤回原因
                        <input required value={retractReason} onChange={(event) => setRetractReason(event.target.value)}
                          placeholder="说明撤回或失效依据" />
                      </label>
                      <button type="submit" className="workspace-primary" disabled={busy}>确认撤回知识版本</button>
                    </form>
                  )}
                </section>
              )}
            </aside>
          )}
        </div>
      )}

      {showDiff && previousRevisionId && (
        <Modal title="与上一版本比较" close={() => setShowDiff(false)} wide>
          {!diff && !diffRead?.error && <p role="status">正在读取版本比较…</p>}
          {diffRead?.error && (
            <div className="workspace-error" role="alert">
              {diffRead.error}
              <button type="button" className="workspace-btn" onClick={() => setDiffRetry((value) => value + 1)}>
                重新读取
              </button>
            </div>
          )}
          {diff && (
            <>
              <p className="knowledge-muted">{diff.base_release_id?.slice(0, 8)} → {diff.current_release_id.slice(0, 8)}</p>
              {changedConditions && (
                <section className="knowledge-diff-section">
                  <h3>适用条件</h3>
                  <div className="knowledge-diff-columns">
                    <div><h4>上一版本</h4><p>{diff.conditions_before || "未记录"}</p></div>
                    <div><h4>当前版本</h4><p>{diff.conditions_after || "未记录"}</p></div>
                  </div>
                </section>
              )}
              {changedSections.map((section) => (
                <section className="knowledge-diff-section" key={section.section}>
                  <h3>{section.label}</h3>
                  <div className="knowledge-diff-columns">
                    <div>
                      <h4>上一版本</h4>
                      <MarkdownView content={section.before || "未记录"} allowRemoteImages={false} />
                    </div>
                    <div>
                      <h4>当前版本</h4>
                      <MarkdownView content={section.after || "未记录"} allowRemoteImages={false} />
                    </div>
                  </div>
                </section>
              ))}
              {!changedConditions && !changedSections.length && <p>适用条件与结构化章节没有变化。</p>}
            </>
          )}
        </Modal>
      )}

      {topicsOpen && data && (
        <TopicTagsModal
          title={data.entry.title}
          targetType="knowledge_page"
          targetId={data.entry.id}
          currentTopics={data.entry.topics?.length ? data.entry.topics : [data.entry.domain]}
          availableDomains={domains}
          onClose={() => setTopicsOpen(false)}
          onSaved={() => {
            setTopicsOpen(false);
            onChanged();
            load();
          }}
        />
      )}

      {confirmDelete && data && (
        <Modal
          title="确认删除知识页"
          close={() => !busy && setConfirmDelete(false)}
        >
          <div className="workspace-form">
            <p style={{ margin: 0, lineHeight: 1.6 }}>
              确定删除知识页 <strong>{data.entry.title}</strong>？将清理关联结论与历史修订；已进入工坊的成果保留不受影响。
            </p>
            {data.entry.source_item_id && (
              <label className="v5-synth-option" style={{ padding: "6px 0" }}>
                <input
                  type="checkbox"
                  checked={deleteSourceToo}
                  onChange={(e) => setDeleteSourceToo(e.target.checked)}
                />
                <span>同时永久删除底层的原始资料文件</span>
              </label>
            )}
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button
                type="button"
                className="workspace-primary"
                style={{ background: "var(--v5-danger)" }}
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try {
                    await api(
                      `/knowledge/${encodeURIComponent(pageId)}?delete_source=${deleteSourceToo ? "1" : "0"}`,
                      { method: "DELETE" },
                    );
                    setConfirmDelete(false);
                    onChanged();
                    onDeleted?.();
                  } catch (e) {
                    setError(message(e));
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                {busy ? "删除中…" : "确认删除"}
              </button>
              <button
                type="button"
                className="workspace-btn"
                disabled={busy}
                onClick={() => setConfirmDelete(false)}
              >
                取消
              </button>
            </div>
          </div>
        </Modal>
      )}
    </WorkspaceDetail>
  );
}
