import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  Bookmark,
  Download,
  GitCompare,
  MessageSquare,
  Plus,
  Search,
  ShieldCheck,
  Sparkles,
  Tag,
  Trash2,
  X,
} from "lucide-react";
import { api, date, message } from "./api";
import type {
  ColumnSubtopic,
  Item,
  KnowledgeDiff,
  KnowledgeEntry,
  Output,
  OutputLanguageSettingsRecord,
  UnifiedVaultDoc,
  UserNote,
  VaultTopicCluster,
  VerificationResult,
} from "./types";
import { ColumnWorkbench } from "./ColumnWorkbench";
import { MaterialProcessing } from "./MaterialProcessing";
import { MarkdownView } from "./MarkdownView";
import { DocumentReaderDock } from "./DocumentReaderDock";
import { RelatedDocsPanel } from "./RelatedDocsPanel";
import { TopicTagsModal } from "./TopicTagsModal";
import { libraryLocation, libraryTabs } from "./routes";
import type { LibraryTab } from "./routes";
import { Card, Empty, Modal, StatusPill, Tabs, WorkspaceDetail, WorkspacePageHeader } from "./ui";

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
  const [synthOpen, setSynthOpen] = useState(false);
  const [synthPreset, setSynthPreset] = useState<{
    pageIds: string[];
    itemIds: string[];
    title: string;
  } | null>(null);
  const [synthDocType, setSynthDocType] = useState<"tech_doc" | "wechat_article" | "architecture_rfc" | "comparison">("tech_doc");
  const [synthTitle, setSynthTitle] = useState("");
  const [synthAudience, setSynthAudience] = useState("研发工程师 / 技术专家");
  const [synthInstr, setSynthInstr] = useState("");
  const [synthBusy, setSynthBusy] = useState(false);

  // 专题专栏与高价值聚合选题
  const [clusters, setClusters] = useState<VaultTopicCluster[]>([]);
  const [clustersBusy, setClustersBusy] = useState(false);

  // 最近变化
  const [changes, setChanges] = useState<KnowledgeEntry[]>([]);

  // 收藏与笔记
  const [notes, setNotes] = useState<UserNote[]>([]);
  const [noteTitle, setNoteTitle] = useState("");
  const [noteBody, setNoteBody] = useState("");
  const [noteBusy, setNoteBusy] = useState(false);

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
  const selectedItemIds = selectedIds
    .filter((k) => k.startsWith("item:"))
    .map((k) => k.slice("item:".length));

  const openSubtopicSynthesize = (sub: {
    title: string;
    doc_type?: "tech_doc" | "comparison";
    docs: { id: string; page_id?: string | null }[];
  }) => {
    const pageIds = sub.docs.map((d) => d.page_id).filter((pid): pid is string => Boolean(pid));
    const itemIds = sub.docs.filter((d) => !d.page_id).map((d) => d.id);
    if (!pageIds.length && !itemIds.length) return;
    setSynthPreset({ pageIds, itemIds, title: sub.title });
    setSynthTitle(sub.title);
    setSynthDocType(sub.doc_type === "comparison" ? "comparison" : "tech_doc");
    setSynthInstr("");
    setSynthOpen(true);
  };

  const synthPageIds = synthPreset ? synthPreset.pageIds : selectedPageIds;
  const synthItemIds = synthPreset ? synthPreset.itemIds : selectedItemIds;
  const synthCount = synthPageIds.length + synthItemIds.length;

  const runSynthesize = async (e: FormEvent) => {
    e.preventDefault();
    if (!synthCount || synthBusy) return;
    setSynthBusy(true);
    setKError("");
    try {
      const res = await api<{ output: Output }>("/studio/synthesize", {
        method: "POST",
        timeoutMs: 180000,
        body: JSON.stringify({
          page_ids: synthPageIds,
          item_ids: synthItemIds,
          doc_type: synthDocType,
          title: synthTitle,
          audience: synthAudience,
          instructions: synthInstr,
          request_id: crypto.randomUUID(),
        }),
      });
      setSynthOpen(false);
      setSynthPreset(null);
      setSelectedIds([]);
      onChanged();
      openOutput(res.output);
    } catch (err) {
      setKError(message(err));
    } finally {
      setSynthBusy(false);
    }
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
          domain: domain || domains[0] || "未分类",
        }),
      });
      setNoteTitle("");
      setNoteBody("");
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
            onOpenOutput={openOutput}
            onSynthesizeSubtopic={openColumnSynthesis}
            onSynthesizeSelected={(pageIds, itemIds, defaultTitle) => {
              setSynthPreset({ pageIds, itemIds, title: defaultTitle });
              setSynthTitle(defaultTitle);
              setSynthDocType("tech_doc");
              setSynthInstr("");
              setSynthOpen(true);
            }}
            onSynthesizeWithTheme={({
              pageIds,
              itemIds,
              defaultTitle,
              defaultInstructions,
              docType,
            }) => {
              setSynthPreset({ pageIds, itemIds, title: defaultTitle });
              setSynthTitle(defaultTitle);
              setSynthDocType(docType);
              setSynthInstr(defaultInstructions);
              setSynthOpen(true);
            }}
            onCompareSelected={(pageIds) => void runCompare(pageIds)}
            onChanged={onChanged}
          />
        </>
      ) : (
        <>
      <WorkspacePageHeader
        title="智库"
        description="按专业专栏沉淀认知资产与高价值聚合选题，支持沉浸阅读、跨专栏检索与有据问答。"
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
              <Plus size={16} aria-hidden="true" /> 导入本地资料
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
              placeholder="搜专栏、概念、聚合选题，或跨专栏全库检索文章…"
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
              placeholder="向全库有据提问（未命中可一键挂起后台探针）…"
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
                  🎯 检测到知识缺口 · QA Miss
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
                    ? { label: `近7天 +${cl.recent_count}`, tone: "mica" }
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
                      {leadSub && (
                        <button
                          type="button"
                          className="v5-btn soft"
                          onClick={() => openColumnSynthesis(leadSub)}
                        >
                          <Sparkles size={13} aria-hidden="true" /> 融合写文档
                        </button>
                      )}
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
                    <button
                      type="button"
                      className="v5-btn primary"
                      onClick={() => {
                        setSynthPreset(null);
                        setSynthTitle("");
                        setSynthOpen(true);
                      }}
                    >
                      AI 融合写技术文档 ({selectedIds.length})
                    </button>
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
                        <div style={{ display: "flex", gap: 5, flexWrap: "wrap" }}>
                          <span className={`v5-badge ${isL3 ? "solid-mica" : isL2 ? "mica" : "neutral"}`}>
                            {isL3 ? "✓ L3 权威核验" : isL2 ? "✦ L2 自动锚定" : "智库沉淀"}
                          </span>
                          {doc.visibility === "local_only" && (
                            <span className="v5-badge neutral">🔒 local_only</span>
                          )}
                          {doc.status === "disputed" && (
                            <span className="v5-badge warn">⚡ 冲突</span>
                          )}
                        </div>
                        <div style={{ display: "flex", gap: 5 }} className="v5-tabular">
                          <span className="v5-badge neutral">📄 引用 {doc.usage?.output_count ?? 0}</span>
                          <span className="v5-badge neutral">🤖 MCP {doc.usage?.mcp_count ?? 0}</span>
                        </div>
                        <div style={{ textAlign: "right" }}>
                          {isL2 && doc.status !== "retracted" ? (
                            <button
                              type="button"
                              className="v5-btn soft"
                              style={{ padding: "4px 10px", fontSize: 12 }}
                              disabled={verifyingId === doc.id}
                              onClick={() => void verifyToL3(doc)}
                            >
                              {verifyingId === doc.id ? "核验中…" : "升格 L3 权威"}
                            </button>
                          ) : (
                            <button
                              type="button"
                              className="v5-btn"
                              style={{ padding: "4px 10px", fontSize: 12 }}
                              onClick={() =>
                                doc.target_type === "knowledge_page"
                                  ? openKnowledge(doc.id)
                                  : openItemId(doc.id)
                              }
                            >
                              AI 伴读 / 关联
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
        <div className="workspace-wide">
          <Card title="新建个人笔记（AI 不可改写）" icon={Bookmark}>
            <form className="workspace-form" onSubmit={submitNote}>
              <label>
                标题
                <input
                  required
                  value={noteTitle}
                  onChange={(e) => setNoteTitle(e.target.value)}
                />
              </label>
              <label>
                内容
                <textarea
                  required
                  rows={5}
                  value={noteBody}
                  onChange={(e) => setNoteBody(e.target.value)}
                />
              </label>
              <button className="workspace-primary" disabled={noteBusy}>
                {noteBusy ? "正在保存…" : "保存笔记"}
              </button>
            </form>
          </Card>
          <Card title="我的收藏与笔记">
            {notes.length ? (
              notes.map((n) => (
                <article key={n.id} className="workspace-noteitem">
                  <div className="workspace-cardhead">
                    <strong>{n.title}</strong>
                    <div className="workspace-actions" style={{ margin: 0 }}>
                      <button
                        className="workspace-btn"
                        onClick={async () => {
                          const res = await api<{ output: Output }>(
                            `/notes/${n.id}/promote`,
                            {
                              method: "POST",
                              body: JSON.stringify({
                                request_id: crypto.randomUUID(),
                              }),
                            },
                          );
                          onChanged();
                          openOutput(res.output);
                        }}
                      >
                        升级为调研备忘
                      </button>
                      <button
                        className="workspace-icon"
                        aria-label="删除笔记"
                        onClick={async () => {
                          await api(`/notes/${n.id}`, { method: "DELETE" });
                          setNotes((prev) => prev.filter((x) => x.id !== n.id));
                        }}
                      >
                        <Trash2 size={16} />
                      </button>
                    </div>
                  </div>
                  <MarkdownView content={n.body} compact allowRemoteImages={false} />
                  <small className="workspace-note">
                    {n.domain} · {date(n.updated_at)} · 引用 {n.citations.length} 条
                  </small>
                </article>
              ))
            ) : (
              <Empty>还没有笔记，可在问答中一键保存回答或在此新建。</Empty>
            )}
          </Card>
        </div>
      )}
        </>
      )}

      {synthOpen && (
        <Modal
          title={`融合 ${synthCount} 篇智库资产写技术文档`}
          close={() => {
            if (synthBusy) return;
            setSynthOpen(false);
            setSynthPreset(null);
          }}
        >
          <form className="workspace-form" onSubmit={runSynthesize}>
            <label>
              输出文档形态
              <select
                value={synthDocType}
                onChange={(e) => setSynthDocType(e.target.value as typeof synthDocType)}
              >
                <option value="tech_doc">团队技术分享文档（原理细节 + 工程建议，可一键导出 HTML 分享）</option>
                <option value="wechat_article">微信公众号深度技术文章（痛点切入 + 图文结构，可一键推草稿箱）</option>
                <option value="architecture_rfc">架构技术调研备忘（RFC 风格）</option>
                <option value="comparison">多方案横向对比分析</option>
              </select>
            </label>
            <div className="workspace-two">
              <label>
                文档标题（留空由 AI 自动提炼）
                <input
                  value={synthTitle}
                  onChange={(e) => setSynthTitle(e.target.value)}
                  placeholder="例如：面向长上下文的 KV Cache 卸载与量化技术综述"
                />
              </label>
              <label>
                目标读者
                <input
                  value={synthAudience}
                  onChange={(e) => setSynthAudience(e.target.value)}
                />
              </label>
            </div>
            <label>
              侧重点或补充写作指令（可选）
              <textarea
                rows={3}
                value={synthInstr}
                onChange={(e) => setSynthInstr(e.target.value)}
                placeholder="例如：重点讲清楚电路约束、实测吞吐对比以及对我们现有方案的启发"
              />
            </label>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button type="submit" className="workspace-primary" disabled={synthBusy}>
                {synthBusy ? "AI 正在融合多篇文档…" : "开始融合并进入工坊"}
              </button>
              <button
                type="button"
                className="workspace-btn"
                disabled={synthBusy}
                onClick={() => {
                  setSynthOpen(false);
                  setSynthPreset(null);
                }}
              >
                取消
              </button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}

export function KnowledgeDetailView({
  pageId,
  domains = [],
  onDeleted,
  onChanged,
  openOutput,
  openItemId,
  openKnowledge,
}: {
  pageId: string;
  domains?: string[];
  onDeleted?: () => void;
  onChanged: () => void;
  openOutput: (o: Output) => void;
  openItemId?: (id: string) => void;
  openKnowledge?: (id: string) => void;
}) {
  const [data, setData] = useState<{
    entry: KnowledgeEntry;
    history: KnowledgeEntry[];
    markdown: string;
    verification: VerificationResult | null;
    usage?: { total: number; output_count: number; answer_count: number; mcp_count: number };
  } | null>(null);
  const [sideTab, setSideTab] = useState<"reader" | "related" | "evidence">("reader");
  const [diff, setDiff] = useState<KnowledgeDiff | null>(null);
  const [retractReason, setRetractReason] = useState("");
  const [showRetract, setShowRetract] = useState(false);
  const [sharePreview, setSharePreview] = useState("");
  const [topicsOpen, setTopicsOpen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleteSourceToo, setDeleteSourceToo] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = () => {
    setError("");
    Promise.all([
      api<NonNullable<typeof data>>(`/knowledge/${encodeURIComponent(pageId)}`),
      api<{ diff: KnowledgeDiff }>(`/knowledge/${encodeURIComponent(pageId)}/diff`).catch(() => ({ diff: null })),
    ])
      .then(([d, df]) => {
        setData(d);
        setDiff(df.diff);
      })
      .catch((e) => setError(message(e)));
  };

  useEffect(() => {
    load();
  }, [pageId]);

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

  return (
    <WorkspaceDetail title={data?.entry.title || "知识详情"} backLabel="已发布知识" backHref={libraryLocation("knowledge")}>
      {error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {!data && !error && <p role="status">正在读取知识发布记录…</p>}
      {data && (
        <div className="workspace-document-layout">
          <article className="workspace-reading-panel">
            <MarkdownView content={data.markdown} allowRemoteImages={data.entry.visibility === "public_source"} />
          </article>
          <aside className="settings-panel workspace-form" aria-label="AI 伴读、关联与知识证据">
          <div style={{ display: "flex", gap: 6, marginBottom: 6 }}>
            <button
              type="button"
              className={sideTab === "reader" ? "workspace-primary" : "workspace-btn"}
              style={{ flex: 1 }}
              onClick={() => setSideTab("reader")}
            >
              AI 伴读
            </button>
            <button
              type="button"
              className={sideTab === "related" ? "workspace-primary" : "workspace-btn"}
              style={{ flex: 1 }}
              onClick={() => setSideTab("related")}
            >
              关联文章
            </button>
            <button
              type="button"
              className={sideTab === "evidence" ? "workspace-primary" : "workspace-btn"}
              style={{ flex: 1 }}
              onClick={() => setSideTab("evidence")}
            >
              证据与分享
            </button>
          </div>

          {sideTab === "reader" && (
            <DocumentReaderDock
              targetType="knowledge_page"
              targetId={pageId}
              docTitle={data.entry.title}
              docDomain={data.entry.domain}
              visibility={data.entry.visibility}
              onSavedNote={onChanged}
            />
          )}

          {sideTab === "related" && openItemId && openKnowledge && (
            <RelatedDocsPanel
              targetType="knowledge_page"
              targetId={pageId}
              docTitle={data.entry.title}
              openItemId={openItemId}
              openKnowledge={openKnowledge}
              openOutput={openOutput}
              onChanged={onChanged}
            />
          )}

          {sideTab === "evidence" && (
            <>
          <div className="workspace-detailmeta">
            {(data.entry.topics?.length ? data.entry.topics : [data.entry.domain]).map((t, idx) => (
              <span key={t} style={idx === 0 ? { fontWeight: 700 } : undefined}>
                {t}
              </span>
            ))}
            <span>{data.entry.change_kind}</span>
            <span>状态：{data.entry.status}</span>
            <span>
              可见范围：
              {data.entry.visibility === "public_source" ? "public_source" : "local_only"}
            </span>
            {data.usage && (
              <span>
                被使用 {data.usage.total} 次（产出 {data.usage.output_count} · 问答{" "}
                {data.usage.answer_count} · Agent {data.usage.mcp_count}）
              </span>
            )}
          </div>

          <div className="workspace-actions">
            <button className="workspace-primary" disabled={busy} onClick={assessImpact}>
              评估对我的影响（生成决策依据）
            </button>
            <button
              type="button"
              className="workspace-btn"
              disabled={busy}
              onClick={() => setTopicsOpen(true)}
            >
              <Tag size={15} /> 专题标签
            </button>
            <a
              className="workspace-btn"
              href={`/api/v1/knowledge/${encodeURIComponent(pageId)}/export`}
              download
            >
              <Download size={16} /> 导出 Markdown
            </a>
            <button className="workspace-btn" onClick={doShareCard}>
              生成公开分享卡
            </button>
            {data.entry.status !== "retracted" && (
              <button
                className="workspace-btn"
                onClick={() => setShowRetract((v) => !v)}
              >
                撤回此知识页
              </button>
            )}
            <button
              type="button"
              className="workspace-btn"
              style={{ color: "var(--v5-danger)" }}
              disabled={busy}
              onClick={() => {
                setDeleteSourceToo(true);
                setConfirmDelete(true);
              }}
            >
              <Trash2 size={15} /> 删除知识页
            </button>
          </div>

          {sharePreview && (
            <div>
              <h4>公开分享卡预览</h4>
              <MarkdownView content={sharePreview} compact allowRemoteImages={false} />
            </div>
          )}

          {showRetract && (
            <form className="workspace-form" onSubmit={doRetract}>
              <label>
                撤回原因
                <input
                  required
                  value={retractReason}
                  onChange={(e) => setRetractReason(e.target.value)}
                  placeholder="说明撤回或失效依据"
                />
              </label>
              <button className="workspace-primary" disabled={busy}>
                确认撤回知识版本
              </button>
            </form>
          )}

          {diff && (
            <div className="workspace-diffbox">
              <h4>
                <GitCompare size={16} /> Knowledge Diff（基线{" "}
                {diff.base_release_id ? diff.base_release_id.slice(0, 8) : "初始"} →{" "}
                {diff.current_release_id.slice(0, 8)}）
              </h4>
              {diff.conditions_before !== diff.conditions_after && (
                <div className="workspace-diffgrid">
                  <div>
                    <small>旧适用条件</small>
                    <p>{diff.conditions_before || "无"}</p>
                  </div>
                  <div>
                    <small>新适用条件</small>
                    <p>{diff.conditions_after}</p>
                  </div>
                </div>
              )}
              {diff.section_diffs.map((sd) => (
                <div key={sd.section} className="workspace-diffgrid">
                  <div>
                    <small>旧 · {sd.label}</small>
                    <p>{sd.before || "无"}</p>
                  </div>
                  <div>
                    <small>新 · {sd.label}</small>
                    <p>{sd.after}</p>
                  </div>
                </div>
              ))}
            </div>
          )}

          {data.verification && (
            <div>
              <h4>
                <ShieldCheck size={16} /> 七维 Verification Gate（决策：
                {data.verification.decision}）
              </h4>
              <div className="workspace-checks">
                {data.verification.checks.map((c) => (
                  <div key={c.dimension} className="workspace-checkrow">
                    <StatusPill
                      tone={
                        c.status === "PASS"
                          ? "ok"
                          : c.status === "FAIL"
                            ? "danger"
                            : c.status === "CONFLICT" || c.status === "UNKNOWN"
                              ? "warn"
                              : "neutral"
                      }
                    >
                      {c.dimension}: {c.status}
                    </StatusPill>
                    <small>{c.reason}</small>
                  </div>
                ))}
              </div>
            </div>
          )}
            </>
          )}

          </aside>
        </div>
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
