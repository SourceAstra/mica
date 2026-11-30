import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  BookOpen,
  Download,
  ExternalLink,
  FileCode2,
  FileText,
  FileUp,
  GitCompare,
  Layers,
  MessageSquare,
  Search,
  Sparkles,
  Tag,
  Trash2,
  X,
} from "lucide-react";
import { api, date, message } from "./api";
import { DocumentReaderDock } from "./DocumentReaderDock";
import { MarkdownView } from "./MarkdownView";
import { RelatedDocsPanel, type ThemeSynthesisPayload } from "./RelatedDocsPanel";
import { TopicTagsModal } from "./TopicTagsModal";
import { Modal } from "./ui";
import type {
  ColumnSubtopic,
  Item,
  KnowledgeEntry,
  Output,
  UnifiedVaultDoc,
  UserNote,
  VaultTopicCluster,
} from "./types";

type MaterialScope = "active" | "core" | "archived";
type KindFilter = "all" | "l3" | "l2" | "pdf" | "doc" | "note";

type ColumnEntry = {
  key: string;
  id: string;
  entryType: "knowledge_page" | "item" | "note";
  kind: Exclude<KindFilter, "all">;
  title: string;
  summary: string;
  topics: string[];
  updated_at: string;
  filename: string;
  media_type: string;
  visibility: "public_source" | "local_only";
  status: string;
  doc?: UnifiedVaultDoc;
  note?: UserNote;
};

type CachedDetail =
  | { kind: "knowledge_page"; entry: KnowledgeEntry; markdown: string }
  | { kind: "item"; item: Item; text: string; truncated: boolean };

function isPdfDoc(filename?: string, mediaType?: string): boolean {
  return mediaType === "application/pdf" || /\.pdf$/i.test(filename || "");
}

function isMarkdownDoc(filename?: string, mediaType?: string): boolean {
  return (
    mediaType === "text/markdown" ||
    /\.(md|markdown)$/i.test(filename || "")
  );
}

function entryKind(doc: UnifiedVaultDoc): Exclude<KindFilter, "all" | "note"> {
  if (doc.trust_tier === "human_verified") return "l3";
  if (doc.trust_tier === "ai_anchored") return "l2";
  if (isPdfDoc(doc.filename, doc.media_type)) return "pdf";
  return "doc";
}

function entryBadge(entry: ColumnEntry): { label: string; tone: string } {
  if (entry.kind === "l3") return { label: "✓ L3 权威", tone: "solid-mica" };
  if (entry.kind === "l2") return { label: "✦ L2 锚定", tone: "mica" };
  if (entry.kind === "pdf") return { label: "PDF", tone: "info" };
  if (entry.kind === "note") return { label: "笔记", tone: "neutral" };
  return { label: "文档", tone: "neutral" };
}

export function ColumnWorkbench({
  domain,
  allDomains,
  cluster,
  refreshKey,
  onBack,
  onImport,
  onOpenKnowledge,
  onOpenItemId,
  onOpenOutput,
  onSynthesizeSubtopic,
  onSynthesizeSelected,
  onSynthesizeWithTheme,
  onCompareSelected,
  onChanged,
}: {
  domain: string;
  allDomains: string[];
  cluster: VaultTopicCluster | null;
  refreshKey: number;
  onBack: () => void;
  onImport: () => void;
  onOpenKnowledge: (id: string) => void;
  onOpenItemId: (id: string) => void;
  onOpenOutput: (output: Output) => void;
  onSynthesizeSubtopic: (sub: ColumnSubtopic) => void;
  onSynthesizeSelected: (pageIds: string[], itemIds: string[], defaultTitle: string) => void;
  onSynthesizeWithTheme: (payload: ThemeSynthesisPayload) => void;
  onCompareSelected: (pageIds: string[]) => void;
  onChanged: () => void;
}) {
  const [scope, setScope] = useState<MaterialScope>("active");
  const [kindFilter, setKindFilter] = useState<KindFilter>("all");
  const [filterQuery, setFilterQuery] = useState("");
  const [docs, setDocs] = useState<UnifiedVaultDoc[]>([]);
  const [notes, setNotes] = useState<UserNote[]>([]);
  const [listBusy, setListBusy] = useState(false);
  const [listError, setListError] = useState("");

  const [subtopicsOpen, setSubtopicsOpen] = useState(false);
  const [focusedSubtopic, setFocusedSubtopic] = useState<ColumnSubtopic | null>(null);
  const [selectedKey, setSelectedKey] = useState<string>("");
  const [checkedKeys, setCheckedKeys] = useState<string[]>([]);
  const [readMode, setReadMode] = useState<"rich" | "raw" | "pdf_embed">("rich");
  const [rightDock, setRightDock] = useState<"none" | "related" | "reader">(() =>
    typeof window !== "undefined" && window.innerWidth >= 1220 ? "related" : "none",
  );
  const [mobileReaderOpen, setMobileReaderOpen] = useState(false);

  const [docCache, setDocCache] = useState<Record<string, CachedDetail>>({});
  const [loadingKey, setLoadingKey] = useState("");
  const [docError, setDocError] = useState("");
  const [verifyingId, setVerifyingId] = useState("");
  const [topicModalEntry, setTopicModalEntry] = useState<ColumnEntry | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ColumnEntry | null>(null);
  const [deleteSourceAlso, setDeleteSourceAlso] = useState(true);
  const [deletingKey, setDeletingKey] = useState("");

  const detailAbort = useRef<AbortController | null>(null);

  useEffect(() => {
    setKindFilter("all");
    setFilterQuery("");
    setFocusedSubtopic(null);
    setSubtopicsOpen(false);
    setSelectedKey("");
    setCheckedKeys([]);
    setMobileReaderOpen(false);
  }, [domain]);

  useEffect(() => {
    const controller = new AbortController();
    setListBusy(true);
    setListError("");
    const qs = new URLSearchParams({
      domain,
      scope,
      tier: "all",
      limit: "200",
    });
    Promise.all([
      api<{ documents: UnifiedVaultDoc[] }>(`/library/unified?${qs.toString()}`, {
        signal: controller.signal,
      }),
      api<{ notes: UserNote[] }>(`/notes?domain=${encodeURIComponent(domain)}`, {
        signal: controller.signal,
      }).catch(() => ({ notes: [] as UserNote[] })),
    ])
      .then(([u, n]) => {
        if (controller.signal.aborted) return;
        setDocs(u.documents || []);
        setNotes(n.notes || []);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setListError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setListBusy(false);
      });
    return () => controller.abort();
  }, [domain, scope, refreshKey]);

  const allEntries = useMemo<ColumnEntry[]>(() => {
    const docEntries: ColumnEntry[] = docs.map((d) => ({
      key: `${d.target_type}:${d.id}`,
      id: d.id,
      entryType: d.target_type,
      kind: entryKind(d),
      title: d.title,
      summary: d.summary || "",
      topics: d.topics?.length ? d.topics : [d.domain || domain],
      updated_at: d.updated_at,
      filename: d.filename || "",
      media_type: d.media_type || "",
      visibility: d.visibility,
      status: d.status,
      doc: d,
    }));
    const noteEntries: ColumnEntry[] = notes.map((n) => ({
      key: `note:${n.id}`,
      id: n.id,
      entryType: "note",
      kind: "note",
      title: n.title,
      summary: "",
      topics: [n.domain || domain],
      updated_at: n.updated_at,
      filename: "",
      media_type: "text/markdown",
      visibility: "local_only",
      status: "note",
      note: n,
    }));
    return [...docEntries, ...noteEntries];
  }, [docs, notes, domain]);

  const focusedIds = useMemo(() => {
    if (!focusedSubtopic) return null;
    const keys = new Set<string>();
    for (const d of focusedSubtopic.docs) {
      if (d.page_id) keys.add(`knowledge_page:${d.page_id}`);
      keys.add(`item:${d.id}`);
    }
    return keys;
  }, [focusedSubtopic]);

  const scopedEntries = useMemo(() => {
    if (!focusedIds) return allEntries;
    return allEntries.filter(
      (e) =>
        focusedIds.has(e.key) ||
        (e.doc?.source_item_id && focusedIds.has(`item:${e.doc.source_item_id}`)),
    );
  }, [allEntries, focusedIds]);

  const kindCounts = useMemo(() => {
    const counts: Record<KindFilter, number> = {
      all: scopedEntries.length,
      l3: 0,
      l2: 0,
      pdf: 0,
      doc: 0,
      note: 0,
    };
    for (const e of scopedEntries) counts[e.kind] += 1;
    return counts;
  }, [scopedEntries]);

  const filteredEntries = useMemo(() => {
    const q = filterQuery.trim().toLowerCase();
    return scopedEntries.filter((e) => {
      if (kindFilter !== "all" && e.kind !== kindFilter) return false;
      if (!q) return true;
      return (
        e.title.toLowerCase().includes(q) ||
        e.summary.toLowerCase().includes(q) ||
        e.filename.toLowerCase().includes(q)
      );
    });
  }, [scopedEntries, kindFilter, filterQuery]);

  useEffect(() => {
    if (!filteredEntries.length) {
      setSelectedKey("");
      return;
    }
    if (!selectedKey || !filteredEntries.some((e) => e.key === selectedKey)) {
      setSelectedKey(filteredEntries[0].key);
      setReadMode("rich");
    }
  }, [filteredEntries, selectedKey]);

  const selectedEntry = useMemo(
    () => allEntries.find((e) => e.key === selectedKey) || null,
    [allEntries, selectedKey],
  );

  useEffect(() => {
    if (!selectedEntry || selectedEntry.entryType === "note") return;
    if (docCache[selectedEntry.key]) return;
    detailAbort.current?.abort();
    const controller = new AbortController();
    detailAbort.current = controller;
    setLoadingKey(selectedEntry.key);
    setDocError("");
    const req =
      selectedEntry.entryType === "knowledge_page"
        ? api<{ entry: KnowledgeEntry; markdown: string }>(
            `/knowledge/${encodeURIComponent(selectedEntry.id)}`,
            { signal: controller.signal },
          ).then((res) => ({
            kind: "knowledge_page" as const,
            entry: res.entry,
            markdown: res.markdown,
          }))
        : api<{ item: Item; text: string; truncated: boolean }>(
            `/library/${encodeURIComponent(selectedEntry.id)}`,
            { signal: controller.signal },
          ).then((res) => ({
            kind: "item" as const,
            item: res.item,
            text: res.text,
            truncated: res.truncated,
          }));
    req
      .then((payload) => {
        if (!controller.signal.aborted) {
          setDocCache((prev) => ({ ...prev, [selectedEntry.key]: payload }));
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setDocError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoadingKey((cur) => (cur === selectedEntry.key ? "" : cur));
        }
      });
    return () => controller.abort();
  }, [selectedEntry, docCache]);

  const selectEntry = (entry: ColumnEntry) => {
    setSelectedKey(entry.key);
    setReadMode("rich");
    setDocError("");
    setMobileReaderOpen(true);
  };

  const toggleCheck = (key: string) => {
    setCheckedKeys((prev) =>
      prev.includes(key) ? prev.filter((x) => x !== key) : [...prev, key],
    );
  };

  const checkedPageIds = checkedKeys
    .filter((k) => k.startsWith("knowledge_page:"))
    .map((k) => k.slice("knowledge_page:".length));
  const checkedItemIds = checkedKeys
    .filter((k) => k.startsWith("item:"))
    .map((k) => k.slice("item:".length));

  const confirmDeleteEntry = async () => {
    if (!deleteTarget || deletingKey || deleteTarget.entryType === "note") return;
    const target = deleteTarget;
    setDeletingKey(target.key);
    setDocError("");
    try {
      if (target.entryType === "knowledge_page") {
        await api(
          `/knowledge/${encodeURIComponent(target.id)}?delete_source=${deleteSourceAlso ? "1" : "0"}`,
          { method: "DELETE" },
        );
      } else {
        await api(`/library/${encodeURIComponent(target.id)}`, { method: "DELETE" });
      }
      setDocs((prev) => prev.filter((d) => `${d.target_type}:${d.id}` !== target.key));
      setCheckedKeys((prev) => prev.filter((k) => k !== target.key));
      setDocCache((prev) => {
        const next = { ...prev };
        delete next[target.key];
        return next;
      });
      setDeleteTarget(null);
      onChanged();
    } catch (e) {
      setDocError(message(e));
    } finally {
      setDeletingKey("");
    }
  };

  const verifyToL3 = async (doc: UnifiedVaultDoc) => {
    if (!doc.revision_id) return;
    setVerifyingId(doc.id);
    try {
      await api(`/knowledge/${encodeURIComponent(doc.id)}/verify`, {
        method: "POST",
        body: JSON.stringify({ revision_id: doc.revision_id }),
      });
      setDocs((prev) =>
        prev.map((d) =>
          d.id === doc.id ? { ...d, trust_tier: "human_verified" } : d,
        ),
      );
      setDocCache((prev) => {
        const key = `knowledge_page:${doc.id}`;
        const cur = prev[key];
        if (!cur || cur.kind !== "knowledge_page") return prev;
        return {
          ...prev,
          [key]: { ...cur, entry: { ...cur.entry, trust_tier: "human_verified" } },
        };
      });
      onChanged();
    } catch (e) {
      setDocError(message(e));
    } finally {
      setVerifyingId("");
    }
  };

  const subtopics = cluster?.subtopics || [];
  const cached = selectedEntry ? docCache[selectedEntry.key] : undefined;
  const isDetailLoading = Boolean(
    selectedEntry &&
      selectedEntry.entryType !== "note" &&
      loadingKey === selectedEntry.key &&
      !cached,
  );
  const selectedIsPdf = Boolean(
    selectedEntry &&
      selectedEntry.entryType === "item" &&
      isPdfDoc(
        cached?.kind === "item" ? cached.item.filename : selectedEntry.filename,
        cached?.kind === "item" ? cached.item.media_type : selectedEntry.media_type,
      ),
  );
  const selectedIsMarkdown = Boolean(
    selectedEntry &&
      selectedEntry.entryType === "item" &&
      isMarkdownDoc(
        cached?.kind === "item" ? cached.item.filename : selectedEntry.filename,
        cached?.kind === "item" ? cached.item.media_type : selectedEntry.media_type,
      ),
  );
  const summaryText = useMemo(() => {
    if (!selectedEntry || selectedEntry.entryType === "note") return "";
    if (cached?.kind === "item") {
      const candidate = (cached.item.summary || cached.item.excerpt || selectedEntry.summary || "").trim();
      return candidate === cached.item.filename ? "" : candidate;
    }
    if (cached?.kind === "knowledge_page") {
      const mechanism = cached.entry.sections?.mechanism?.trim();
      const excerpt = cached.entry.excerpt?.trim();
      return (mechanism || excerpt || "").trim();
    }
    const fallback = selectedEntry.summary.trim();
    if (!fallback || fallback === selectedEntry.filename || fallback.startsWith("贴合关注领域")) return "";
    return fallback;
  }, [selectedEntry, cached]);

  const filterLabels: { id: KindFilter; label: string }[] = [
    { id: "all", label: "全部" },
    { id: "l3", label: "L3 权威" },
    { id: "l2", label: "L2 锚定" },
    { id: "pdf", label: "PDF" },
    { id: "doc", label: "文档" },
    { id: "note", label: "笔记" },
  ];

  return (
    <section
      className={`v5-colwb${mobileReaderOpen ? " mobile-reader-open" : ""}`}
      aria-label={`${domain} 专栏工作台`}
    >
      {/* ③ 顶栏 */}
      <header className="v5-colwb-topbar">
        <button type="button" className="v5-btn" onClick={onBack}>
          <ArrowLeft size={14} aria-hidden="true" /> 返回专栏列表
        </button>

        <div className="v5-colwb-title">
          <h2>{domain}</h2>
          <span className="v5-colwb-meta v5-tabular">
            共 {allEntries.length} 份资料
            {(cluster?.anchored_count ?? 0) > 0 ? ` · L2/L3 ${cluster?.anchored_count}` : ""}
            {(cluster?.recent_count ?? 0) > 0 ? ` · 近7天 +${cluster?.recent_count}` : ""}
          </span>
        </div>

        <div className="v5-colwb-actions">
          {subtopics.length > 0 && (
            <button
              type="button"
              className={`v5-btn${subtopicsOpen ? " soft" : ""}`}
              onClick={() => setSubtopicsOpen((v) => !v)}
            >
              <Layers size={14} aria-hidden="true" />
              聚合选题 ({subtopics.length})
            </button>
          )}
          <button type="button" className="v5-btn" onClick={onImport}>
            <FileUp size={14} aria-hidden="true" /> 导入资料
          </button>
          {checkedKeys.length >= 1 ? (
            <>
              <button
                type="button"
                className="v5-btn primary"
                onClick={() =>
                  onSynthesizeSelected(
                    checkedPageIds,
                    checkedItemIds,
                    `${domain}核心资料融合技术分析`,
                  )
                }
              >
                <Sparkles size={14} aria-hidden="true" /> 融合已选 ({checkedKeys.length})
              </button>
              {checkedPageIds.length >= 2 && (
                <button
                  type="button"
                  className="v5-btn"
                  onClick={() => onCompareSelected(checkedPageIds)}
                >
                  <GitCompare size={14} aria-hidden="true" /> 对比矩阵
                </button>
              )}
              <button
                type="button"
                className="v5-btn"
                onClick={() => setCheckedKeys([])}
              >
                清空
              </button>
            </>
          ) : (
            subtopics.length > 0 && (
              <button
                type="button"
                className="v5-btn primary"
                onClick={() => onSynthesizeSubtopic(subtopics[0])}
              >
                <Sparkles size={14} aria-hidden="true" /> 融合写技术文档
              </button>
            )
          )}
        </div>
      </header>

      {/* 可展开：专栏内高价值聚合选题条 */}
      {subtopicsOpen && subtopics.length > 0 && (
        <div className="v5-colwb-subtopics">
          {subtopics.map((sub) => {
            const isFocused = focusedSubtopic?.id === sub.id;
            return (
              <article
                key={sub.id}
                className={`workspace-card v5-colwb-subcard${isFocused ? " focused" : ""}`}
              >
                <div className="v5-cluster-head">
                  <strong>{sub.title}</strong>
                  <span className="v5-badge neutral v5-tabular">{sub.doc_count} 篇</span>
                </div>
                <p className="v5-subtopic-angle">{sub.angle}</p>
                <div className="v5-column-foot">
                  <button
                    type="button"
                    className={`v5-btn${isFocused ? " soft" : ""}`}
                    onClick={() => {
                      if (isFocused) {
                        setFocusedSubtopic(null);
                      } else {
                        setFocusedSubtopic(sub);
                        setKindFilter("all");
                        setFilterQuery("");
                      }
                    }}
                  >
                    {isFocused ? "取消聚焦" : `聚焦关联 (${sub.doc_count})`}
                  </button>
                  <button
                    type="button"
                    className="v5-btn primary"
                    onClick={() => onSynthesizeSubtopic(sub)}
                  >
                    <Sparkles size={13} aria-hidden="true" /> 整合写文档
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}

      {/* 主体双栏 */}
      <div className="v5-colwb-split">
        {/* ② 左栏：固定搜索过滤 + 独立滚动目录 */}
        <aside className="v5-colwb-sidebar" aria-label="专栏资料目录">
          <div className="v5-colwb-sidehead">
            {focusedSubtopic && (
              <div className="v5-colwb-focusbar">
                <span>聚焦：{focusedSubtopic.title}</span>
                <button
                  type="button"
                  aria-label="退出聚焦"
                  onClick={() => setFocusedSubtopic(null)}
                >
                  <X size={13} aria-hidden="true" />
                </button>
              </div>
            )}

            <label className="v5-colwb-search">
              <Search size={14} aria-hidden="true" />
              <input
                aria-label="在当前专栏内筛选"
                placeholder="在当前专栏内按标题、提要或文件筛选…"
                value={filterQuery}
                onChange={(e) => setFilterQuery(e.target.value)}
              />
              {filterQuery && (
                <button
                  type="button"
                  className="v5-library-clear"
                  aria-label="清空筛选"
                  onClick={() => setFilterQuery("")}
                >
                  <X size={13} aria-hidden="true" />
                </button>
              )}
            </label>

            <div className="v5-colwb-filterrow">
              <div className="v5-colwb-filters">
                {filterLabels
                  .filter((f) => f.id === "all" || kindCounts[f.id] > 0)
                  .map((f) => (
                    <button
                      type="button"
                      key={f.id}
                      className={`v5-chip${kindFilter === f.id ? " active" : ""}`}
                      onClick={() => setKindFilter(f.id)}
                    >
                      {f.label} ({kindCounts[f.id]})
                    </button>
                  ))}
              </div>
              <select
                className="v5-colwb-scopeselect"
                aria-label="资料范围"
                value={scope}
                onChange={(e) => setScope(e.target.value as MaterialScope)}
              >
                <option value="active">在库</option>
                <option value="core">核心</option>
                <option value="archived">归档</option>
              </select>
            </div>
          </div>

          <div className="v5-colwb-list">
            {listError && (
              <p className="workspace-error" style={{ margin: 10 }} role="alert">
                {listError}
              </p>
            )}
            {listBusy && !allEntries.length && (
              <p className="workspace-note" style={{ padding: "16px 14px" }}>
                正在读取专栏资料…
              </p>
            )}
            {filteredEntries.map((entry) => {
              const selected = entry.key === selectedEntry?.key;
              const badge = entryBadge(entry);
              const canCheck = entry.entryType !== "note";
              return (
                <div
                  key={entry.key}
                  className={`v5-colwb-item${selected ? " active" : ""}`}
                  onClick={() => selectEntry(entry)}
                >
                  <div className="v5-colwb-itemtop">
                    <div className="v5-colwb-itemmeta">
                      {canCheck && (
                        <input
                          type="checkbox"
                          aria-label={`勾选 ${entry.title}`}
                          checked={checkedKeys.includes(entry.key)}
                          onClick={(e) => e.stopPropagation()}
                          onChange={() => toggleCheck(entry.key)}
                        />
                      )}
                      <span className={`v5-badge ${badge.tone}`}>{badge.label}</span>
                      {entry.topics.length > 1 && (
                        <span className="v5-badge neutral" title={entry.topics.join(" / ")}>
                          +{entry.topics.length - 1} 专题
                        </span>
                      )}
                      {entry.filename && (
                        <span className="v5-colwb-fname">{entry.filename}</span>
                      )}
                    </div>
                    <span className="v5-colwb-date v5-tabular">
                      {date(entry.updated_at)}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="v5-colwb-itembtn"
                    onClick={(e) => {
                      e.stopPropagation();
                      selectEntry(entry);
                    }}
                  >
                    <h4>{entry.title}</h4>
                  </button>
                </div>
              );
            })}
            {!listBusy && !filteredEntries.length && (
              <p className="workspace-note" style={{ padding: "24px 14px", textAlign: "center" }}>
                当前筛选下暂无资料条目
              </p>
            )}
          </div>
        </aside>

        {/* ① 右栏：深度全文阅读器 */}
        <section className="v5-colwb-reader" aria-label="专栏全文阅读器">
          {selectedEntry ? (
            <>
              <div className="v5-colwb-readerhead">
                <div className="v5-colwb-readertitle">
                  <div className="v5-cluster-badges">
                    <button
                      type="button"
                      className="v5-btn v5-colwb-mobileback"
                      onClick={() => setMobileReaderOpen(false)}
                    >
                      <ArrowLeft size={13} aria-hidden="true" /> 列表
                    </button>
                    <span className={`v5-badge ${entryBadge(selectedEntry).tone}`}>
                      {entryBadge(selectedEntry).label}
                    </span>
                    {selectedEntry.topics.map((t, idx) => (
                      <button
                        key={t}
                        type="button"
                        className={`v5-badge ${idx === 0 ? "mica" : "neutral"}`}
                        style={{ border: 0, cursor: selectedEntry.entryType === "note" ? "default" : "pointer" }}
                        onClick={() => {
                          if (selectedEntry.entryType !== "note") setTopicModalEntry(selectedEntry);
                        }}
                        title="点击管理本文多专题分类标签"
                      >
                        {t}
                      </button>
                    ))}
                    <span className="v5-colwb-date v5-tabular">
                      {date(selectedEntry.updated_at)}
                    </span>
                    {selectedEntry.visibility === "local_only" && (
                      <span className="v5-badge neutral">🔒 local_only</span>
                    )}
                    {selectedEntry.status === "disputed" && (
                      <span className="v5-badge warn">⚡ 冲突</span>
                    )}
                  </div>
                  <h3>{selectedEntry.title}</h3>
                  {selectedEntry.filename && (
                    <div className="v5-colwb-filepath">{selectedEntry.filename}</div>
                  )}
                </div>

                <div className="v5-colwb-readertools">
                  {selectedEntry.entryType === "item" && selectedIsPdf && (
                    <div className="v5-segmented">
                      <button
                        type="button"
                        className={readMode !== "pdf_embed" ? "active" : ""}
                        onClick={() => setReadMode("rich")}
                      >
                        <FileText size={13} aria-hidden="true" /> 提取全文
                      </button>
                      <button
                        type="button"
                        className={readMode === "pdf_embed" ? "active" : ""}
                        onClick={() => setReadMode("pdf_embed")}
                      >
                        <BookOpen size={13} aria-hidden="true" /> PDF 原件
                      </button>
                    </div>
                  )}

                  {selectedEntry.entryType !== "note" && !selectedIsPdf && (
                    <div className="v5-segmented">
                      <button
                        type="button"
                        className={readMode === "rich" ? "active" : ""}
                        onClick={() => setReadMode("rich")}
                      >
                        <BookOpen size={13} aria-hidden="true" /> 排版阅读
                      </button>
                      <button
                        type="button"
                        className={readMode === "raw" ? "active" : ""}
                        onClick={() => setReadMode("raw")}
                      >
                        <FileCode2 size={13} aria-hidden="true" /> 源码
                      </button>
                    </div>
                  )}

                  {selectedEntry.entryType === "item" && (
                    <a
                      className="v5-btn"
                      href={`/api/v1/library/${encodeURIComponent(selectedEntry.id)}/original`}
                      download
                    >
                      <Download size={13} aria-hidden="true" /> 下载
                    </a>
                  )}

                  {selectedEntry.entryType === "knowledge_page" &&
                    selectedEntry.doc?.trust_tier === "ai_anchored" &&
                    selectedEntry.status !== "retracted" && (
                      <button
                        type="button"
                        className="v5-btn soft"
                        disabled={verifyingId === selectedEntry.id}
                        onClick={() => selectedEntry.doc && void verifyToL3(selectedEntry.doc)}
                      >
                        {verifyingId === selectedEntry.id ? "核验中…" : "升格 L3"}
                      </button>
                    )}

                  {selectedEntry.entryType !== "note" && (
                    <>
                      <button
                        type="button"
                        className="v5-btn"
                        onClick={() => setTopicModalEntry(selectedEntry)}
                        title="调整主专题或为本文标注多个专题分类"
                      >
                        <Tag size={13} aria-hidden="true" /> 专题标签
                      </button>
                      <button
                        type="button"
                        className="v5-btn danger"
                        onClick={() => {
                          setDeleteSourceAlso(true);
                          setDeleteTarget(selectedEntry);
                        }}
                        title="从智库删除此文档"
                      >
                        <Trash2 size={13} aria-hidden="true" /> 删除
                      </button>
                      <button
                        type="button"
                        className={`v5-btn${rightDock === "related" ? " soft" : ""}`}
                        onClick={() =>
                          setRightDock((cur) => (cur === "related" ? "none" : "related"))
                        }
                      >
                        <Layers size={13} aria-hidden="true" /> 关联文章
                      </button>
                      <button
                        type="button"
                        className={`v5-btn${rightDock === "reader" ? " soft" : ""}`}
                        onClick={() =>
                          setRightDock((cur) => (cur === "reader" ? "none" : "reader"))
                        }
                      >
                        <MessageSquare size={13} aria-hidden="true" /> AI 伴读
                      </button>
                    </>
                  )}

                  {selectedEntry.entryType !== "note" && (
                    <button
                      type="button"
                      className="v5-btn"
                      onClick={() =>
                        selectedEntry.entryType === "knowledge_page"
                          ? onOpenKnowledge(selectedEntry.id)
                          : onOpenItemId(selectedEntry.id)
                      }
                      title="打开完整详情页与强关联图谱"
                    >
                      <ExternalLink size={13} aria-hidden="true" /> 完整详情
                    </button>
                  )}
                </div>
              </div>

              <div className="v5-colwb-readercontent">
                <div className="v5-colwb-readerbody">
                  {summaryText && (
                    <div className="v5-colwb-summary">
                      <div className="v5-colwb-summaryhead">
                        <Sparkles size={14} aria-hidden="true" />
                        <span>技术摘要</span>
                      </div>
                      <MarkdownView content={summaryText} compact allowRemoteImages={false} />
                    </div>
                  )}

                  {isDetailLoading ? (
                    <p className="workspace-note" style={{ textAlign: "center", padding: "36px 0" }}>
                      正在加载完整正文内容…
                    </p>
                  ) : docError ? (
                    <div className="workspace-error" role="alert">
                      {docError}
                    </div>
                  ) : selectedEntry.entryType === "note" && selectedEntry.note ? (
                    <div className="v5-colwb-article">
                      <MarkdownView content={selectedEntry.note.body} allowRemoteImages={false} />
                    </div>
                  ) : cached?.kind === "knowledge_page" ? (
                    readMode === "raw" ? (
                      <pre className="v5-colwb-raw">{cached.markdown}</pre>
                    ) : (
                      <div className="v5-colwb-article">
                        <MarkdownView
                          content={cached.markdown}
                          allowRemoteImages={cached.entry.visibility === "public_source"}
                        />
                      </div>
                    )
                  ) : cached?.kind === "item" ? (
                    selectedIsPdf ? (
                      readMode === "pdf_embed" ? (
                        <iframe
                          title={cached.item.title}
                          src={`/api/v1/library/${encodeURIComponent(cached.item.id)}/original?inline=1`}
                          className="v5-colwb-pdf"
                        />
                      ) : cached.text.trim() ? (
                        <div className="v5-colwb-article v5-colwb-plaintext">
                          {cached.text}
                          {cached.truncated && (
                            <p className="workspace-note" style={{ marginTop: 12 }}>
                              文本较长已截断预览，可切换「PDF 原件」或点击「下载」查看全文。
                            </p>
                          )}
                        </div>
                      ) : (
                        <div className="v5-colwb-article" style={{ textAlign: "center", padding: "32px 0" }}>
                          <p className="workspace-note">未提取到纯文本内容，可切换至 PDF 原件查看。</p>
                          <button
                            type="button"
                            className="v5-btn primary"
                            onClick={() => setReadMode("pdf_embed")}
                          >
                            切换 PDF 原件预览
                          </button>
                        </div>
                      )
                    ) : readMode === "raw" ? (
                      <pre className="v5-colwb-raw">{cached.text}</pre>
                    ) : selectedIsMarkdown ? (
                      <div className="v5-colwb-article">
                        <MarkdownView content={cached.text} allowRemoteImages={false} />
                      </div>
                    ) : (
                      <div className="v5-colwb-article v5-colwb-plaintext">
                        {cached.text || "暂无可展示的正文内容。"}
                      </div>
                    )
                  ) : (
                    <p className="workspace-note" style={{ textAlign: "center", padding: "36px 0" }}>
                      请在左侧选择一份资料开始阅读
                    </p>
                  )}
                </div>

                {rightDock !== "none" && selectedEntry.entryType !== "note" && (
                  <aside
                    className="v5-colwb-aidock"
                    aria-label={rightDock === "related" ? "跨专栏关联文章" : "AI 伴读助手"}
                  >
                    <div className="v5-colwb-docktabs">
                      <div className="v5-segmented" role="tablist" aria-label="右侧辅助栏">
                        <button
                          type="button"
                          role="tab"
                          aria-selected={rightDock === "related"}
                          className={rightDock === "related" ? "active" : ""}
                          onClick={() => setRightDock("related")}
                        >
                          <Layers size={12} aria-hidden="true" /> 关联文章
                        </button>
                        <button
                          type="button"
                          role="tab"
                          aria-selected={rightDock === "reader"}
                          className={rightDock === "reader" ? "active" : ""}
                          onClick={() => setRightDock("reader")}
                        >
                          <MessageSquare size={12} aria-hidden="true" /> AI 伴读
                        </button>
                      </div>
                      <button
                        type="button"
                        className="workspace-icon"
                        aria-label="收起右侧栏"
                        onClick={() => setRightDock("none")}
                      >
                        <X size={14} aria-hidden="true" />
                      </button>
                    </div>
                    <div className="v5-colwb-dockbody">
                      {rightDock === "related" ? (
                        <RelatedDocsPanel
                          key={selectedEntry.key}
                          compact
                          limit={40}
                          targetType={selectedEntry.entryType}
                          targetId={selectedEntry.id}
                          docTitle={selectedEntry.title}
                          openItemId={onOpenItemId}
                          openKnowledge={onOpenKnowledge}
                          openOutput={onOpenOutput}
                          onSynthesizeWithTheme={onSynthesizeWithTheme}
                          onChanged={onChanged}
                        />
                      ) : (
                        <div className="v5-colwb-dockscroll">
                          <DocumentReaderDock
                            key={selectedEntry.key}
                            targetType={selectedEntry.entryType}
                            targetId={selectedEntry.id}
                            docTitle={selectedEntry.title}
                            docDomain={domain}
                            visibility={selectedEntry.visibility}
                            onSavedNote={onChanged}
                          />
                        </div>
                      )}
                    </div>
                  </aside>
                )}
              </div>
            </>
          ) : (
            <div style={{ margin: "auto", padding: 32, textAlign: "center" }} className="workspace-note">
              {listBusy ? "正在加载专栏资料…" : "当前专栏暂无资料，可点击右上角「导入资料」添加"}
            </div>
          )}
        </section>
      </div>

      {topicModalEntry && topicModalEntry.entryType !== "note" && (
        <TopicTagsModal
          title={topicModalEntry.title}
          targetType={topicModalEntry.entryType}
          targetId={topicModalEntry.id}
          currentTopics={topicModalEntry.topics}
          availableDomains={allDomains}
          onClose={() => setTopicModalEntry(null)}
          onSaved={(savedTopics) => {
            const target = topicModalEntry;
            const staysInColumn = savedTopics.includes(domain);
            setDocs((prev) =>
              staysInColumn
                ? prev.map((d) =>
                    `${d.target_type}:${d.id}` === target.key
                      ? { ...d, domain: savedTopics[0], topics: savedTopics }
                      : d,
                  )
                : prev.filter((d) => `${d.target_type}:${d.id}` !== target.key),
            );
            setTopicModalEntry(null);
            onChanged();
          }}
        />
      )}

      {deleteTarget && deleteTarget.entryType !== "note" && (
        <Modal
          title="确认删除智库文档"
          close={() => !deletingKey && setDeleteTarget(null)}
        >
          <div className="workspace-form">
            <p style={{ margin: 0, lineHeight: 1.6 }}>
              确定永久删除 <strong>{deleteTarget.title}</strong>？将一并清理其索引、提要与多专题标签；已进入工坊的历史产出保留不受影响。
            </p>
            {deleteTarget.entryType === "knowledge_page" &&
              deleteTarget.doc?.source_item_id && (
                <label className="v5-synth-option" style={{ padding: "6px 0" }}>
                  <input
                    type="checkbox"
                    checked={deleteSourceAlso}
                    onChange={(e) => setDeleteSourceAlso(e.target.checked)}
                  />
                  <span>同时永久删除底层的原始资料文件</span>
                </label>
              )}
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button
                type="button"
                className="workspace-primary"
                style={{ background: "var(--v5-danger)" }}
                disabled={Boolean(deletingKey)}
                onClick={() => void confirmDeleteEntry()}
              >
                {deletingKey ? "删除中…" : "确认删除"}
              </button>
              <button
                type="button"
                className="workspace-btn"
                disabled={Boolean(deletingKey)}
                onClick={() => setDeleteTarget(null)}
              >
                取消
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
