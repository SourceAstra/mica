import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { createPortal } from "react-dom";
import {
  ArrowLeft,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Ellipsis,
  ExternalLink,
  FileUp,
  GitCompare,
  Layers,
  PenLine,
  Search,
  Sparkles,
  Tag,
  Trash2,
  X,
} from "lucide-react";
import { api, date, message } from "./api";
import { EvaluationBadge } from "./EvaluationBadge";
import type { EvaluateResponse } from "./EvaluationBadge";
import { MarkdownView } from "./MarkdownView";
import { buildThemeSynthesis, type ThemeSynthesisPayload } from "./RelatedDocsPanel";
import { TechnicalReadingWorkbench } from "./TechnicalReading";
import { TopicTagsModal } from "./TopicTagsModal";
import { LocalBadge, Modal } from "./ui";
import type {
  ColumnSubtopic,
  UnifiedVaultDoc,
  UserNote,
  VaultTopicCluster,
} from "./types";

type MaterialScope = "active" | "core" | "archived";
type KindFilter = "all" | "l3" | "l2" | "pdf" | "doc" | "note";

type ColumnEntry = {
  key: string;
  id: string;
  groupId: string;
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

type ReadingTarget = {
  entryType: "knowledge_page" | "item";
  id: string;
  layout: "source" | "split";
  rightPanel: "ai" | "related";
};

function isPdfDoc(filename?: string, mediaType?: string): boolean {
  return mediaType === "application/pdf" || /\.pdf$/i.test(filename || "");
}

function entryKind(doc: UnifiedVaultDoc): Exclude<KindFilter, "all" | "note"> {
  if (doc.trust_tier === "human_verified") return "l3";
  if (doc.trust_tier === "ai_anchored") return "l2";
  if (isPdfDoc(doc.filename, doc.media_type)) return "pdf";
  return "doc";
}

function entryBadge(entry: ColumnEntry): { label: string; tone: string } {
  if (entry.kind === "l3") return { label: "L3 权威", tone: "solid-mica" };
  if (entry.kind === "l2") return { label: "L2 锚定", tone: "mica" };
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
  onSynthesizeSubtopic,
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
  onSynthesizeSubtopic: (sub: ColumnSubtopic) => void;
  onSynthesizeWithTheme: (payload: ThemeSynthesisPayload) => void;
  onCompareSelected: (pageIds: string[]) => void;
  onChanged: () => void;
}) {
  const [scope, setScope] = useState<MaterialScope>("active");
  const [kindFilter, setKindFilter] = useState<KindFilter>("all");
  const [filterQuery, setFilterQuery] = useState("");
  const [docs, setDocs] = useState<UnifiedVaultDoc[]>([]);
  const [itemGroups, setItemGroups] = useState<{ id: string; name: string; count: number }[]>([]);
  const [collapsedGroups, setCollapsedGroups] = useState<Set<string>>(new Set());
  const [groupBusy, setGroupBusy] = useState(false);
  const [notes, setNotes] = useState<UserNote[]>([]);
  const [listBusy, setListBusy] = useState(false);
  const [listError, setListError] = useState("");
  const [docError, setDocError] = useState("");

  const [subtopicsOpen, setSubtopicsOpen] = useState(false);
  const [focusedSubtopic, setFocusedSubtopic] = useState<ColumnSubtopic | null>(null);
  const [checkedKeys, setCheckedKeys] = useState<string[]>([]);
  const [expandedClaims, setExpandedClaims] = useState<Record<string, boolean>>({});
  const [expandedNotes, setExpandedNotes] = useState<Record<string, boolean>>({});
  const [failedCovers, setFailedCovers] = useState<Record<string, boolean>>({});
  const [readingTarget, setReadingTarget] = useState<ReadingTarget | null>(null);

  const [verifyingId, setVerifyingId] = useState("");
  const [topicModalEntry, setTopicModalEntry] = useState<ColumnEntry | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ColumnEntry | null>(null);
  const [deleteSourceAlso, setDeleteSourceAlso] = useState(true);
  const [deletingKey, setDeletingKey] = useState("");
  const [listDialog, setListDialog] = useState<
    | { kind: "create_group" }
    | { kind: "rename_group"; id: string; name: string }
    | { kind: "delete_group"; id: string; name: string }
    | { kind: "rename_item"; entry: ColumnEntry }
    | null
  >(null);
  const [dialogInput, setDialogInput] = useState("");

  useEffect(() => {
    setKindFilter("all");
    setFilterQuery("");
    setFocusedSubtopic(null);
    setSubtopicsOpen(false);
    setCheckedKeys([]);
    setReadingTarget(null);
    setExpandedClaims({});
    setExpandedNotes({});
  }, [domain]);

  useEffect(() => {
    const controller = new AbortController();
    setListBusy(true);
    setListError("");
    const qs = new URLSearchParams({ domain, scope, tier: "all", limit: "200" });
    Promise.all([
      api<{ documents: UnifiedVaultDoc[] }>(`/library/unified?${qs.toString()}`, { signal: controller.signal }),
      api<{ groups: { id: string; name: string; count: number }[] }>("/library/item-groups", { signal: controller.signal }).catch(() => ({ groups: [] })),
      api<{ notes: UserNote[] }>(`/notes?domain=${encodeURIComponent(domain)}`, { signal: controller.signal }).catch(() => ({ notes: [] as UserNote[] })),
    ])
      .then(([u, g, n]) => {
        if (controller.signal.aborted) return;
        setDocs(u.documents || []);
        setItemGroups(g.groups || []);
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
      groupId: d.group_id || "",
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
      groupId: "",
      entryType: "note",
      kind: "note",
      title: n.title,
      summary: n.body.slice(0, 140),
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
      (e) => focusedIds.has(e.key) || (e.doc?.source_item_id && focusedIds.has(`item:${e.doc.source_item_id}`)),
    );
  }, [allEntries, focusedIds]);

  const kindCounts = useMemo(() => {
    const counts: Record<KindFilter, number> = { all: scopedEntries.length, l3: 0, l2: 0, pdf: 0, doc: 0, note: 0 };
    for (const e of scopedEntries) counts[e.kind] += 1;
    return counts;
  }, [scopedEntries]);

  const filteredEntries = useMemo(() => {
    const q = filterQuery.trim().toLowerCase();
    return scopedEntries.filter((e) => {
      if (kindFilter !== "all" && e.kind !== kindFilter) return false;
      if (!q) return true;
      return (
        e.title.toLowerCase().includes(q)
        || (e.doc?.reading_oneliner || e.summary).toLowerCase().includes(q)
        || e.filename.toLowerCase().includes(q)
      );
    });
  }, [scopedEntries, kindFilter, filterQuery]);

  const readableEntries = useMemo(
    () => filteredEntries.filter((e) => e.entryType !== "note"),
    [filteredEntries],
  );

  const openReader = (entry: ColumnEntry, layout: "source" | "split" = "source", rightPanel: "ai" | "related" = "ai") => {
    if (entry.entryType === "note") {
      setExpandedNotes((prev) => ({ ...prev, [entry.key]: !prev[entry.key] }));
      return;
    }
    setReadingTarget({ entryType: entry.entryType, id: entry.id, layout, rightPanel });
  };

  const updateEntryEvaluation = (entryType: "knowledge_page" | "item", id: string, { evaluation }: EvaluateResponse) => {
    setDocs((current) => current.map((doc) => (
      doc.id === id && doc.target_type === entryType ? { ...doc, evaluation } : doc
    )));
  };

  const toggleCheck = (key: string) => {
    setCheckedKeys((prev) => (prev.includes(key) ? prev.filter((x) => x !== key) : [...prev, key]));
  };

  const checkedPageIds = checkedKeys
    .filter((k) => k.startsWith("knowledge_page:"))
    .map((k) => k.slice("knowledge_page:".length));

  const reloadGroups = async () => {
    const g = await api<{ groups: { id: string; name: string; count: number }[] }>("/library/item-groups").catch(() => null);
    if (g) setItemGroups(g.groups || []);
  };

  const moveEntryGroup = async (entry: ColumnEntry, groupId: string) => {
    const itemId = entry.entryType === "item" ? entry.id : entry.doc?.source_item_id || "";
    if (!itemId) return;
    try {
      await api(`/library/items/${encodeURIComponent(itemId)}/group`, { method: "PUT", body: JSON.stringify({ group_id: groupId }) });
      setDocs((prev) => prev.map((d) => (d.id === itemId || d.source_item_id === itemId ? { ...d, group_id: groupId } : d)));
      await reloadGroups();
    } catch (e) {
      setDocError(message(e));
    }
  };

  const submitListDialog = async (e: FormEvent) => {
    e.preventDefault();
    if (!listDialog || groupBusy) return;
    const val = dialogInput.trim();
    if (listDialog.kind !== "delete_group" && !val) return;
    setGroupBusy(true);
    try {
      if (listDialog.kind === "create_group") {
        await api("/library/item-groups", { method: "POST", body: JSON.stringify({ name: val }) });
        await reloadGroups();
      } else if (listDialog.kind === "rename_group") {
        if (val !== listDialog.name) {
          await api(`/library/item-groups/${encodeURIComponent(listDialog.id)}`, { method: "PATCH", body: JSON.stringify({ name: val }) });
          await reloadGroups();
        }
      } else if (listDialog.kind === "delete_group") {
        await api(`/library/item-groups/${encodeURIComponent(listDialog.id)}`, { method: "DELETE", body: "{}" });
        setDocs((prev) => prev.map((d) => (d.group_id === listDialog.id ? { ...d, group_id: "" } : d)));
        await reloadGroups();
      } else if (val !== listDialog.entry.title) {
        const target = listDialog.entry;
        if (target.entryType === "note") {
          await api(`/notes/${encodeURIComponent(target.id)}`, { method: "PATCH", body: JSON.stringify({ title: val }) });
          setNotes((prev) => prev.map((n) => (n.id === target.id ? { ...n, title: val } : n)));
        } else {
          const url = target.entryType === "knowledge_page"
            ? `/knowledge/${encodeURIComponent(target.id)}/title`
            : `/library/items/${encodeURIComponent(target.id)}/title`;
          await api(url, { method: "PUT", body: JSON.stringify({ title: val }) });
          setDocs((prev) => prev.map((d) => (
            (d.id === target.id && d.target_type === target.entryType)
            || (target.doc?.source_item_id && d.id === target.doc.source_item_id)
              ? { ...d, title: val } : d
          )));
        }
      }
      setListDialog(null);
    } catch (err) {
      setDocError(message(err));
    } finally {
      setGroupBusy(false);
    }
  };

  const selectableKeys = () => readableEntries.map((e) => e.key);
  const selectAllEntries = () => setCheckedKeys((prev) => Array.from(new Set([...prev, ...selectableKeys()])));
  const invertSelection = () => {
    const targets = new Set(selectableKeys());
    setCheckedKeys((prev) => [...prev.filter((k) => !targets.has(k)), ...selectableKeys().filter((k) => !prev.includes(k))]);
  };

  const deleteCheckedEntries = async () => {
    const targets = allEntries.filter((e) => e.entryType !== "note" && checkedKeys.includes(e.key));
    if (!targets.length) return;
    if (!window.confirm(`确定删除所选 ${targets.length} 份资料？该操作会连同其知识页/配图一并移除，不可恢复。`)) return;
    setGroupBusy(true);
    setDocError("");
    let done = 0;
    for (const target of targets) {
      try {
        await api(
          target.entryType === "knowledge_page"
            ? `/knowledge/${encodeURIComponent(target.id)}?delete_source=1`
            : `/library/${encodeURIComponent(target.id)}`,
          { method: "DELETE" },
        );
        done += 1;
        setDocs((prev) => prev.filter((d) => `${d.target_type}:${d.id}` !== target.key));
      } catch (e) {
        setDocError(message(e));
      }
    }
    setCheckedKeys([]);
    setGroupBusy(false);
    if (done) {
      onChanged();
      await reloadGroups();
    }
  };

  const confirmDeleteEntry = async () => {
    if (!deleteTarget || deletingKey) return;
    const target = deleteTarget;
    setDeletingKey(target.key);
    setDocError("");
    try {
      if (target.entryType === "note") {
        await api(`/notes/${encodeURIComponent(target.id)}`, { method: "DELETE" });
        setNotes((prev) => prev.filter((n) => n.id !== target.id));
      } else if (target.entryType === "knowledge_page") {
        await api(`/knowledge/${encodeURIComponent(target.id)}?delete_source=${deleteSourceAlso ? "1" : "0"}`, { method: "DELETE" });
      } else {
        await api(`/library/${encodeURIComponent(target.id)}`, { method: "DELETE" });
      }
      if (target.entryType !== "note") {
        setDocs((prev) => prev.filter((d) => `${d.target_type}:${d.id}` !== target.key));
        setCheckedKeys((prev) => prev.filter((k) => k !== target.key));
      }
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
      await api(`/knowledge/${encodeURIComponent(doc.id)}/verify`, { method: "POST", body: JSON.stringify({ revision_id: doc.revision_id }) });
      setDocs((prev) => prev.map((d) => (d.id === doc.id ? { ...d, trust_tier: "human_verified" } : d)));
      onChanged();
    } catch (e) {
      setDocError(message(e));
    } finally {
      setVerifyingId("");
    }
  };

  const startBatchSynthesis = () => {
    const picked = allEntries.filter((e) => e.entryType !== "note" && checkedKeys.includes(e.key));
    if (!picked.length) return;
    const [primary, ...rest] = picked;
    if (primary.entryType === "note") return;
    onSynthesizeWithTheme(buildThemeSynthesis(
      {
        type: primary.entryType,
        id: primary.id,
        title: primary.title,
        domain: primary.topics[0] || domain,
        trust_tier: primary.doc?.trust_tier,
      },
      rest.map((r) => ({
        id: r.id,
        target_type: r.entryType === "knowledge_page" ? "knowledge_page" : "item",
        title: r.title,
        domain: r.topics[0] || domain,
        summary: r.doc?.reading_oneliner || r.summary,
        trust_tier: r.doc?.trust_tier || "archived_vault",
        visibility: r.visibility,
        updated_at: r.updated_at,
        score: 1,
        shared_concepts: [],
        reason: "专栏多选",
      })),
    ));
  };

  const subtopics = cluster?.subtopics || [];
  const filterLabels: { id: KindFilter; label: string }[] = [
    { id: "all", label: "全部" },
    { id: "l3", label: "L3 权威" },
    { id: "l2", label: "L2 锚定" },
    { id: "pdf", label: "PDF" },
    { id: "doc", label: "文档" },
    { id: "note", label: "笔记" },
  ];

  const groupedBuckets = [
    ...itemGroups.map((g) => ({
      id: g.id,
      name: g.name,
      isReal: true,
      items: filteredEntries.filter((e) => e.groupId === g.id),
    })),
    {
      id: "",
      name: itemGroups.length ? "未分组" : "",
      isReal: false,
      items: filteredEntries.filter((e) => !e.groupId || !itemGroups.some((g) => g.id === e.groupId)),
    },
  ].filter((b) => b.isReal || b.items.length > 0);

  return (
    <section className="v5-colwb v5-colwb-feed-wrap" aria-label={`${domain} 专栏`}>
      <header className="v5-colwb-topbar">
        <button type="button" className="v5-btn" aria-label="返回专栏列表" onClick={onBack}>
          <ArrowLeft size={14} aria-hidden="true" /> 专栏
        </button>

        <div className="v5-colwb-title">
          <h2>{domain}</h2>
          <span className="v5-colwb-meta v5-tabular">
            {allEntries.length} 份资料
            <span className="v5-colwb-meta-extra">
              {(cluster?.anchored_count ?? 0) > 0 ? ` · L2/L3 ${cluster?.anchored_count}` : ""}
              {(cluster?.recent_count ?? 0) > 0 ? ` · 近 7 天 +${cluster?.recent_count}` : ""}
            </span>
          </span>
        </div>

        <div className="v5-colwb-actions">
          {subtopics.length > 0 && (
            <button type="button" className={`v5-btn${subtopicsOpen ? " soft" : ""}`} onClick={() => setSubtopicsOpen((v) => !v)}>
              <Layers size={14} aria-hidden="true" /> 聚合选题 ({subtopics.length})
            </button>
          )}
          <button type="button" className="v5-btn" onClick={onImport}>
            <FileUp size={14} aria-hidden="true" /> 导入资料
          </button>
          {checkedKeys.length >= 1 && (
            <>
              {checkedPageIds.length >= 2 && (
                <button type="button" className="v5-btn" onClick={() => onCompareSelected(checkedPageIds)}>
                  <GitCompare size={14} aria-hidden="true" /> 对比矩阵
                </button>
              )}
              <button type="button" className="v5-btn primary" onClick={startBatchSynthesis}>
                <PenLine size={14} aria-hidden="true" /> 去创作台（{checkedKeys.length} 篇）
              </button>
              <button type="button" className="v5-btn" onClick={() => setCheckedKeys([])}>清空</button>
            </>
          )}
        </div>
      </header>

      {subtopicsOpen && subtopics.length > 0 && (
        <div className="v5-colwb-subtopics">
          {subtopics.map((sub) => {
            const isFocused = focusedSubtopic?.id === sub.id;
            return (
              <article key={sub.id} className={`workspace-card v5-colwb-subcard${isFocused ? " focused" : ""}`}>
                <div className="v5-cluster-head">
                  <strong>{sub.title}</strong>
                  <span className="v5-badge neutral v5-tabular">{sub.doc_count} 篇</span>
                </div>
                <p className="v5-subtopic-angle">{sub.angle}</p>
                <div className="v5-column-foot">
                  <button type="button" className={`v5-btn${isFocused ? " soft" : ""}`} onClick={() => {
                    if (isFocused) setFocusedSubtopic(null);
                    else { setFocusedSubtopic(sub); setKindFilter("all"); setFilterQuery(""); }
                  }}>
                    {isFocused ? "取消聚焦" : `聚焦关联 (${sub.doc_count})`}
                  </button>
                  <button type="button" className="v5-btn primary" onClick={() => onSynthesizeSubtopic(sub)}>
                    <Sparkles size={13} aria-hidden="true" /> 整合写文档
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}

      <div className="v5-colwb-toolbar">
        {focusedSubtopic && (
          <div className="v5-colwb-focusbar">
            <span>聚焦：{focusedSubtopic.title}</span>
            <button type="button" aria-label="退出聚焦" onClick={() => setFocusedSubtopic(null)}>
              <X size={13} aria-hidden="true" />
            </button>
          </div>
        )}
        <div className="v5-colwb-searchrow">
          <label className="v5-colwb-search">
            <Search size={14} aria-hidden="true" />
            <input
              aria-label="在当前专栏内筛选"
              placeholder="在当前专栏内按标题、一句话定位或文件名筛选…"
              value={filterQuery}
              onChange={(e) => setFilterQuery(e.target.value)}
            />
            {filterQuery && (
              <button type="button" className="v5-library-clear" aria-label="清空筛选" onClick={() => setFilterQuery("")}>
                <X size={13} aria-hidden="true" />
              </button>
            )}
          </label>
          <select className="v5-colwb-scopeselect" aria-label="资料范围" value={scope} onChange={(e) => setScope(e.target.value as MaterialScope)}>
            <option value="active">在库</option>
            <option value="core">核心</option>
            <option value="archived">归档</option>
          </select>
        </div>

        <div className="v5-colwb-filters" style={{ flexWrap: "wrap" }}>
          <button type="button" className="v5-chip" disabled={groupBusy} onClick={() => { setDialogInput(""); setListDialog({ kind: "create_group" }); }}>
            ＋分组
          </button>
          <button type="button" className="v5-chip" onClick={selectAllEntries}>全选</button>
          <button type="button" className="v5-chip" onClick={invertSelection}>反选</button>
          {checkedKeys.length > 0 && (
            <button type="button" className="v5-chip" style={{ color: "var(--v5-danger, #b3261e)" }} disabled={groupBusy} onClick={() => void deleteCheckedEntries()}>
              删除所选 ({checkedKeys.length})
            </button>
          )}
          {filterLabels.filter((f) => f.id === "all" || kindCounts[f.id] > 0).map((f) => (
            <button type="button" key={f.id} className={`v5-chip${kindFilter === f.id ? " active" : ""}`} onClick={() => setKindFilter(f.id)}>
              {f.label} ({kindCounts[f.id]})
            </button>
          ))}
        </div>
      </div>

      {(listError || docError) && (
        <p className="workspace-error" role="alert">{listError || docError}</p>
      )}

      <div className="v5-colwb-feed">
        {listBusy && !allEntries.length && <p className="workspace-note">正在读取专栏资料…</p>}

        {groupedBuckets.map((bucket) => {
          const collapsed = collapsedGroups.has(bucket.id);
          return (
            <div key={bucket.id || "__ungrouped"} className="v5-colwb-groupblock">
              {bucket.name && (
                <div className="v5-colwb-grouphead">
                  <button
                    type="button"
                    className="v5-colwb-grouptoggle"
                    onClick={() => setCollapsedGroups((prev) => {
                      const next = new Set(prev);
                      if (next.has(bucket.id)) next.delete(bucket.id); else next.add(bucket.id);
                      return next;
                    })}
                  >
                    {collapsed ? <ChevronRight size={14} aria-hidden="true" /> : <ChevronDown size={14} aria-hidden="true" />}
                    <strong>{bucket.name}</strong>
                    <span className="v5-tabular">({bucket.items.length})</span>
                  </button>
                  {bucket.isReal && (
                    <div className="v5-colwb-groupops">
                      <button type="button" className="v5-chip" onClick={() => { setDialogInput(bucket.name); setListDialog({ kind: "rename_group", id: bucket.id, name: bucket.name }); }}>重命名</button>
                      <button type="button" className="v5-chip" onClick={() => setListDialog({ kind: "delete_group", id: bucket.id, name: bucket.name })}>删除</button>
                    </div>
                  )}
                </div>
              )}

              {!collapsed && bucket.items.map((entry) => {
                const badge = entryBadge(entry);
                const doc = entry.doc;
                const leadText = (doc?.reading_oneliner || entry.summary || "").trim();
                const claims = doc?.reading_claims || [];
                const canExpandClaims = entry.entryType !== "note" && (claims.length > 0 || leadText.length > 72);
                const isClaimsOpen = Boolean(expandedClaims[entry.key]);
                const isNoteOpen = Boolean(expandedNotes[entry.key]);
                const coverHash = !failedCovers[entry.key] ? doc?.cover_hash || "" : "";
                const targetItemId = entry.entryType === "item" ? entry.id : doc?.source_item_id || "";

                return (
                  <article
                    key={entry.key}
                    className="v5-signal v5-colwb-card"
                    onClick={() => openReader(entry, "source", "ai")}
                  >
                    <header className="v5-signal-head">
                      <div className="v5-colwb-cardtitle">
                        {entry.entryType !== "note" && (
                          <input
                            type="checkbox"
                            className="v5-colwb-check"
                            aria-label={`勾选 ${entry.title}`}
                            checked={checkedKeys.includes(entry.key)}
                            onClick={(e) => e.stopPropagation()}
                            onChange={() => toggleCheck(entry.key)}
                          />
                        )}
                        <h2>{entry.title}</h2>
                      </div>
                      <div className="v5-signal-meta" onClick={(e) => e.stopPropagation()}>
                        <span className={`v5-badge ${badge.tone}`}>{badge.label}</span>
                        {entry.topics.map((t, idx) => (
                          <button
                            key={t}
                            type="button"
                            className={`v5-badge ${idx === 0 ? "mica" : "neutral"}`}
                            style={{ border: 0, cursor: entry.entryType === "note" ? "default" : "pointer" }}
                            title="点击管理多专题分类标签"
                            onClick={() => entry.entryType !== "note" && setTopicModalEntry(entry)}
                          >
                            {t}
                          </button>
                        ))}
                        <time className="v5-tabular">{date(entry.updated_at)}</time>
                        {entry.visibility === "local_only" && <LocalBadge label="仅本地" />}
                        {entry.entryType !== "note" && (
                          <EvaluationBadge
                            targetType={entry.entryType}
                            targetId={entry.id}
                            visibility={entry.visibility}
                            evaluation={doc?.evaluation ?? null}
                            size="sm"
                            align="left"
                            onEvaluated={(res) => updateEntryEvaluation(entry.entryType as "knowledge_page" | "item", entry.id, res)}
                          />
                        )}
                      </div>
                    </header>

                    {(leadText || coverHash) && (
                      <div className={`v5-signal-content${coverHash ? " has-cover" : ""}`}>
                        {leadText ? (
                          <div className="v5-signal-body">
                            <p className={`tr-claim-lead${isClaimsOpen ? "" : " is-clamped"}`}>
                              {doc?.reading_oneliner && <span className="v5-badge neutral">一句话定位</span>}{" "}
                              <span>{leadText}</span>
                            </p>
                            {canExpandClaims && (
                              <button
                                type="button"
                                className="tr-claim-toggle"
                                aria-expanded={isClaimsOpen}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setExpandedClaims((prev) => ({ ...prev, [entry.key]: !prev[entry.key] }));
                                }}
                              >
                                {isClaimsOpen ? "收起论点 ▴" : "展开论点 ▾"}
                              </button>
                            )}
                            {isClaimsOpen && (
                              <div className="tr-claim-drawer" onClick={(e) => e.stopPropagation()}>
                                {claims.length > 0 ? (
                                  <ul style={{ margin: 0, paddingLeft: 18 }}>
                                    {claims.map((c, idx) => <li key={idx}>{c}</li>)}
                                  </ul>
                                ) : (
                                  <p>{leadText}</p>
                                )}
                              </div>
                            )}
                          </div>
                        ) : <div />}
                        {coverHash && (
                          <img
                            className={`v5-signal-cover${doc?.cover_kind === "pdf_figure" ? " is-figure" : ""}`}
                            src={`/api/v1/discovery/covers/${encodeURIComponent(coverHash)}`}
                            alt=""
                            loading="lazy"
                            onError={() => setFailedCovers((prev) => ({ ...prev, [entry.key]: true }))}
                          />
                        )}
                      </div>
                    )}

                    {entry.entryType === "note" && isNoteOpen && entry.note && (
                      <div className="tr-claim-drawer" onClick={(e) => e.stopPropagation()}>
                        <MarkdownView content={entry.note.body} compact allowRemoteImages={false} />
                      </div>
                    )}

                    <footer className="v5-signal-foot" onClick={(e) => e.stopPropagation()}>
                      <div className="v5-actions-left">
                        {entry.entryType === "note" ? (
                          <button type="button" className="v5-btn soft" onClick={() => setExpandedNotes((prev) => ({ ...prev, [entry.key]: !prev[entry.key] }))}>
                            <BookOpen size={13} aria-hidden="true" /> {isNoteOpen ? "收起笔记" : "展开笔记"}
                          </button>
                        ) : (
                          <>
                            <button type="button" className="v5-btn primary" onClick={() => openReader(entry, "source", "ai")}>
                              <BookOpen size={13} aria-hidden="true" /> 阅读正文
                            </button>
                            <button type="button" className="v5-btn soft" onClick={() => openReader(entry, "split", "related")}>
                              <Layers size={13} aria-hidden="true" /> 关联文章
                            </button>
                            <button type="button" className="v5-btn" onClick={() => openReader(entry, "split", "ai")}>
                              <Sparkles size={13} aria-hidden="true" /> 技术伴读
                            </button>
                          </>
                        )}
                      </div>

                      <details className="v5-colwb-more">
                        <summary className="v5-btn"><Ellipsis size={15} aria-hidden="true" /> 更多</summary>
                        <div className="v5-colwb-more-actions" onClick={(ev) => {
                          if (!(ev.target instanceof Element) || !ev.target.closest("button:not(:disabled),a")) return;
                          const menu = ev.currentTarget.closest("details");
                          if (menu) menu.open = false;
                        }}>
                          {targetItemId && itemGroups.length > 0 && (
                            <div className="v5-colwb-itemmenu-sec">
                              <div className="v5-colwb-itemmenu-label">移入分组</div>
                              {[{ id: "", name: "未分组" }, ...itemGroups].map((g) => (
                                <button key={g.id || "ungrouped"} type="button" className={entry.groupId === g.id ? "active" : ""} onClick={() => void moveEntryGroup(entry, g.id)}>
                                  <span>{g.name}</span>
                                  {entry.groupId === g.id && <Check size={12} aria-hidden="true" />}
                                </button>
                              ))}
                            </div>
                          )}
                          {entry.entryType !== "note" && (
                            <button type="button" className="v5-btn" onClick={() => setTopicModalEntry(entry)}>
                              <Tag size={13} aria-hidden="true" /> 专题标签
                            </button>
                          )}
                          {entry.entryType === "knowledge_page" && doc?.trust_tier === "ai_anchored" && entry.status !== "retracted" && (
                            <button type="button" className="v5-btn" disabled={verifyingId === entry.id} onClick={() => void verifyToL3(doc)}>
                              {verifyingId === entry.id ? "核验中…" : "升格 L3"}
                            </button>
                          )}
                          <button type="button" className="v5-btn" onClick={() => { setDialogInput(entry.title); setListDialog({ kind: "rename_item", entry }); }}>
                            重命名
                          </button>
                          {entry.entryType !== "note" && (
                            <button type="button" className="v5-btn" onClick={() => entry.entryType === "knowledge_page" ? onOpenKnowledge(entry.id) : onOpenItemId(entry.id)}>
                              <ExternalLink size={13} aria-hidden="true" /> 完整详情
                            </button>
                          )}
                          <button type="button" className="v5-btn danger" onClick={() => { setDeleteSourceAlso(true); setDeleteTarget(entry); }}>
                            <Trash2 size={13} aria-hidden="true" /> 删除
                          </button>
                        </div>
                      </details>
                    </footer>
                  </article>
                );
              })}
            </div>
          );
        })}

        {!listBusy && !filteredEntries.length && (
          <p className="workspace-note" style={{ padding: "28px 14px", textAlign: "center" }}>
            当前筛选下暂无资料条目
          </p>
        )}
      </div>

      {readingTarget && createPortal(
        <TechnicalReadingWorkbench
          key={`col:${readingTarget.entryType}:${readingTarget.id}`}
          targetType={readingTarget.entryType}
          targetId={readingTarget.id}
          initialLayout={readingTarget.layout}
          initialRightPanel={readingTarget.rightPanel}
          backLabel="返回专栏"
          articles={readableEntries.map((e) => ({ id: e.id, title: e.title }))}
          onArticleChange={(nextId) => {
            const match = readableEntries.find((e) => e.id === nextId);
            if (match && match.entryType !== "note") {
              setReadingTarget((cur) => cur && { ...cur, entryType: match.entryType as "knowledge_page" | "item", id: match.id });
            }
          }}
          onSavedNote={onChanged}
          onEvaluated={(res) => updateEntryEvaluation(readingTarget.entryType, readingTarget.id, res)}
          onOpenDoc={(t, id) => setReadingTarget((cur) => ({ entryType: t, id, layout: cur?.layout || "source", rightPanel: "ai" }))}
          onLaunchSynthesis={(payload) => { setReadingTarget(null); onSynthesizeWithTheme(payload); }}
          onClose={() => setReadingTarget(null)}
        />,
        document.querySelector(".workspace-app") || document.body,
      )}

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
                ? prev.map((d) => (`${d.target_type}:${d.id}` === target.key ? { ...d, domain: savedTopics[0], topics: savedTopics } : d))
                : prev.filter((d) => `${d.target_type}:${d.id}` !== target.key),
            );
            setTopicModalEntry(null);
            onChanged();
          }}
        />
      )}

      {listDialog && (
        <Modal
          title={
            listDialog.kind === "create_group" ? "新建分组"
              : listDialog.kind === "rename_group" ? "重命名分组"
                : listDialog.kind === "delete_group" ? "删除分组"
                  : "重命名资料"
          }
          close={() => !groupBusy && setListDialog(null)}
        >
          <form className="workspace-form" onSubmit={(e) => void submitListDialog(e)}>
            {listDialog.kind === "delete_group" ? (
              <p style={{ margin: 0, lineHeight: 1.6 }}>
                确定删除分组 <strong>{listDialog.name}</strong>？组内资料将移回「未分组」，不会被删除。
              </p>
            ) : (
              <input
                type="text"
                autoFocus
                value={dialogInput}
                onChange={(e) => setDialogInput(e.target.value)}
                placeholder={listDialog.kind === "rename_item" ? "输入资料标题" : "输入分组名称"}
              />
            )}
            <div className="workspace-actions" style={{ margin: "4px 0 0", justifyContent: "flex-end" }}>
              <button type="button" className="v5-btn" disabled={groupBusy} onClick={() => setListDialog(null)}>取消</button>
              <button
                type="submit"
                className={`v5-btn ${listDialog.kind === "delete_group" ? "danger" : "primary"}`}
                disabled={groupBusy || (listDialog.kind !== "delete_group" && !dialogInput.trim())}
              >
                {groupBusy ? "处理中…" : listDialog.kind === "delete_group" ? "确认删除" : "确定"}
              </button>
            </div>
          </form>
        </Modal>
      )}

      {deleteTarget && (
        <Modal
          title={deleteTarget.entryType === "note" ? "确认删除笔记" : "确认删除智库文档"}
          close={() => !deletingKey && setDeleteTarget(null)}
        >
          <div className="workspace-form">
            <p style={{ margin: 0, lineHeight: 1.6 }}>
              {deleteTarget.entryType === "note"
                ? <>确定删除笔记 <strong>{deleteTarget.title}</strong>？该操作不可恢复。</>
                : <>确定永久删除 <strong>{deleteTarget.title}</strong>？将一并清理其索引、提要与多专题标签；已进入工坊的历史产出保留不受影响。</>}
            </p>
            {deleteTarget.entryType === "knowledge_page" && deleteTarget.doc?.source_item_id && (
              <label className="v5-synth-option" style={{ padding: "6px 0" }}>
                <input type="checkbox" checked={deleteSourceAlso} onChange={(e) => setDeleteSourceAlso(e.target.checked)} />
                <span>同时永久删除底层的原始资料文件</span>
              </label>
            )}
            <div className="workspace-actions" style={{ margin: "4px 0 0", justifyContent: "flex-end" }}>
              <button type="button" className="v5-btn" disabled={Boolean(deletingKey)} onClick={() => setDeleteTarget(null)}>取消</button>
              <button type="button" className="v5-btn danger" disabled={Boolean(deletingKey)} onClick={() => void confirmDeleteEntry()}>
                {deletingKey ? "删除中…" : "确认删除"}
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
