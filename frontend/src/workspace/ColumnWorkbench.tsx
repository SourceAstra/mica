import { useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  ArrowLeft,
  ArrowUpRight,
  BookOpen,
  Check,
  ChevronDown,
  ChevronRight,
  Download,
  Ellipsis,
  ExternalLink,
  FileCode2,
  FileText,
  FileUp,
  GitCompare,
  Layers,
  ListTree,
  MoreVertical,
  PanelLeftClose,
  PanelLeftOpen,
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
import { libraryPdfUrl, PdfOriginalFrame } from "./PdfOriginal";
import { buildThemeSynthesis, RelatedDocsPanel, type ThemeSynthesisPayload } from "./RelatedDocsPanel";
import { TechnicalReadingAction } from "./TechnicalReading";
import { TopicTagsModal } from "./TopicTagsModal";
import { useWebOriginal, WEB_ORIGINAL_HINT } from "./webOriginal";
import { FullscreenButton, LocalBadge, Modal, useFullscreen } from "./ui";
import type {
  ColumnSubtopic,
  Item,
  KnowledgeEntry,
  RelatedDoc,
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

type CachedDetail =
  | { kind: "knowledge_page"; entry: KnowledgeEntry; markdown: string }
  | { kind: "item"; item: Item; text: string; truncated: boolean };

function isPdfDoc(filename?: string, mediaType?: string): boolean {
  return mediaType === "application/pdf" || /\.pdf$/i.test(filename || "");
}

function defaultMode(entry: Pick<ColumnEntry, "filename" | "media_type" | "visibility">): "rich" | "pdf_embed" | "web_embed" {
  return isPdfDoc(entry.filename, entry.media_type)
    ? "pdf_embed"
    : entry.visibility === "public_source" ? "web_embed" : "rich";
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

  const [subtopicsOpen, setSubtopicsOpen] = useState(false);
  const [focusedSubtopic, setFocusedSubtopic] = useState<ColumnSubtopic | null>(null);
  const [selectedKey, setSelectedKey] = useState<string>("");
  const [checkedKeys, setCheckedKeys] = useState<string[]>([]);
  const [readMode, setReadMode] = useState<"rich" | "raw" | "pdf_embed" | "web_embed">("rich");
  const [relatedOpen, setRelatedOpen] = useState(false);
  const [relatedSelection, setRelatedSelection] = useState<{ key: string; documents: RelatedDoc[] } | null>(null);
  const relatedButton = useRef<HTMLButtonElement>(null);
  const [leftCollapsed, setLeftCollapsed] = useState(false);
  const [mobileReaderOpen, setMobileReaderOpen] = useState(false);

  const [docCache, setDocCache] = useState<Record<string, CachedDetail>>({});
  const [loadingKey, setLoadingKey] = useState("");
  const [docError, setDocError] = useState("");
  const [verifyingId, setVerifyingId] = useState("");
  const [topicModalEntry, setTopicModalEntry] = useState<ColumnEntry | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ColumnEntry | null>(null);
  const [deleteSourceAlso, setDeleteSourceAlso] = useState(true);
  const [deletingKey, setDeletingKey] = useState("");
  const [itemMenu, setItemMenu] = useState<{ entry: ColumnEntry; top?: number; bottom?: number; left: number } | null>(null);
  const [listDialog, setListDialog] = useState<
    | { kind: "create_group" }
    | { kind: "rename_group"; id: string; name: string }
    | { kind: "delete_group"; id: string; name: string }
    | { kind: "rename_item"; entry: ColumnEntry }
    | null
  >(null);
  const [dialogInput, setDialogInput] = useState("");
  const [readerFullscreen, setReaderFullscreen] = useFullscreen();

  const detailAbort = useRef<AbortController | null>(null);

  useEffect(() => {
    setKindFilter("all");
    setFilterQuery("");
    setFocusedSubtopic(null);
    setSubtopicsOpen(false);
    setSelectedKey("");
    setCheckedKeys([]);
    setRelatedOpen(false);
    setRelatedSelection(null);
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
      api<{ groups: { id: string; name: string; count: number }[] }>("/library/item-groups", {
        signal: controller.signal,
      }).catch(() => ({ groups: [] })),
      api<{ notes: UserNote[] }>(`/notes?domain=${encodeURIComponent(domain)}`, {
        signal: controller.signal,
      }).catch(() => ({ notes: [] as UserNote[] })),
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
      setReadMode(defaultMode(filteredEntries[0]));
    }
  }, [filteredEntries, selectedKey]);

  const selectedEntry = useMemo(
    () => allEntries.find((e) => e.key === selectedKey) || null,
    [allEntries, selectedKey],
  );

  const cached = selectedEntry ? docCache[selectedEntry.key] : undefined;
  // 网页原件挂在底层资料上：知识页走其来源资料，普通条目用自身；默认原件，没有就回退排版
  const webItemId = selectedEntry
    ? (selectedEntry.entryType === "item" ? selectedEntry.id : selectedEntry.doc?.source_item_id || "")
    : "";
  const webDefault = Boolean(selectedEntry && selectedEntry.visibility === "public_source" && webItemId
    && !isPdfDoc(selectedEntry.filename, selectedEntry.media_type));
  const { state: webOriginal, src: webOriginalSrc } = useWebOriginal(webDefault ? webItemId : "", readMode === "web_embed");
  useEffect(() => {
    if (webOriginal === "none" && readMode === "web_embed") setReadMode("rich");  // 没有原件：安静回退排版阅读
  }, [webOriginal, readMode]);
  const rawOriginUrl = selectedEntry?.doc?.origin_url
    || (cached?.kind === "item" ? cached.item.origin_url : "")
    || (cached?.kind === "knowledge_page" && /^https?:\/\//i.test(cached.entry.source_family_id || "") ? cached.entry.source_family_id : "")
    || "";
  const originUrl = /^https?:\/\//i.test(rawOriginUrl || "") ? rawOriginUrl! : "";

  const updateSelectedEvaluation = ({ evaluation }: EvaluateResponse) => {
    if (!selectedEntry) return;
    setDocs((current) => current.map((doc) =>
      doc.id === selectedEntry.id && doc.target_type === selectedEntry.entryType
        ? { ...doc, evaluation }
        : doc
    ));
  };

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
    setReadMode(defaultMode(entry));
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

  const reloadGroups = async () => {
    const g = await api<{ groups: { id: string; name: string; count: number }[] }>(
      "/library/item-groups",
    ).catch(() => null);
    if (g) setItemGroups(g.groups || []);
  };

  const createGroup = () => {
    setDialogInput("");
    setListDialog({ kind: "create_group" });
  };

  const renameGroup = (gid: string, cur: string) => {
    setDialogInput(cur);
    setListDialog({ kind: "rename_group", id: gid, name: cur });
  };

  const deleteGroup = (gid: string, name: string) => {
    setListDialog({ kind: "delete_group", id: gid, name });
  };

  const moveEntryGroup = async (entry: ColumnEntry, groupId: string) => {
    const itemId =
      entry.entryType === "item" ? entry.id : entry.doc?.source_item_id || "";
    if (!itemId) return;
    try {
      await api(`/library/items/${encodeURIComponent(itemId)}/group`, {
        method: "PUT",
        body: JSON.stringify({ group_id: groupId }),
      });
      setDocs((prev) =>
        prev.map((d) =>
          d.id === itemId || d.source_item_id === itemId ? { ...d, group_id: groupId } : d,
        ),
      );
      await reloadGroups();
    } catch (e) {
      setDocError(message(e));
    }
  };

  const renameEntryTitle = (entry: ColumnEntry) => {
    setDialogInput(entry.title);
    setListDialog({ kind: "rename_item", entry });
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

  const selectableKeys = () =>
    filteredEntries.filter((e) => e.entryType !== "note").map((e) => e.key);

  const selectAllEntries = () => {
    setCheckedKeys((prev) => Array.from(new Set([...prev, ...selectableKeys()])));
  };

  const invertSelection = () => {
    const targets = new Set(selectableKeys());
    setCheckedKeys((prev) => {
      const kept = prev.filter((k) => !targets.has(k));
      const inverted = selectableKeys().filter((k) => !prev.includes(k));
      return [...kept, ...inverted];
    });
  };

  const deleteCheckedEntries = async () => {
    const targets = allEntries.filter(
      (e) => e.entryType !== "note" && checkedKeys.includes(e.key),
    );
    if (!targets.length) return;
    if (
      !window.confirm(
        `确定删除所选 ${targets.length} 份资料？该操作会连同其知识页/配图一并移除，不可恢复。`,
      )
    )
      return;
    setGroupBusy(true);
    setDocError("");
    let done = 0;
    for (const target of targets) {
      try {
        if (target.entryType === "knowledge_page") {
          await api(`/knowledge/${encodeURIComponent(target.id)}?delete_source=1`, {
            method: "DELETE",
          });
        } else {
          await api(`/library/${encodeURIComponent(target.id)}`, { method: "DELETE" });
        }
        done += 1;
        setDocs((prev) =>
          prev.filter((d) => `${d.target_type}:${d.id}` !== target.key),
        );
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
        await api(
          `/knowledge/${encodeURIComponent(target.id)}?delete_source=${deleteSourceAlso ? "1" : "0"}`,
          { method: "DELETE" },
        );
      } else {
        await api(`/library/${encodeURIComponent(target.id)}`, { method: "DELETE" });
      }
      if (target.entryType !== "note") {
        setDocs((prev) => prev.filter((d) => `${d.target_type}:${d.id}` !== target.key));
        setCheckedKeys((prev) => prev.filter((k) => k !== target.key));
        setDocCache((prev) => {
          const next = { ...prev };
          delete next[target.key];
          return next;
        });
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
  const showingRelated = relatedOpen && selectedEntry != null && selectedEntry.entryType !== "note";
  const relatedDocs = relatedSelection && relatedSelection.key === selectedEntry?.key ? relatedSelection.documents : [];
  const startCreation = () => {
    if (!selectedEntry || selectedEntry.entryType === "note") return;
    onSynthesizeWithTheme(buildThemeSynthesis({
      type: selectedEntry.entryType,
      id: selectedEntry.id,
      title: selectedEntry.title,
      domain: selectedEntry.topics[0] || domain,
      trust_tier: selectedEntry.doc?.trust_tier,
    }, relatedDocs));
  };

  return (
    <section
      className={`v5-colwb${mobileReaderOpen ? " mobile-reader-open" : ""}`}
      aria-label={`${domain} 专栏工作台`}
    >
      {/* ③ 顶栏 */}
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
          ) : null}
          {selectedEntry && selectedEntry.entryType !== "note" && (
            <button type="button" className="v5-btn primary v5-colwb-create" onClick={startCreation}>
              <PenLine size={14} aria-hidden="true" /> 去创作台
              {relatedDocs.length > 0 && <span>（{relatedDocs.length + 1} 篇）</span>}
            </button>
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
        {/* ② 左栏：固定搜索过滤 + 独立滚动目录（可收起成窄轨） */}
        {leftCollapsed ? (
          <aside className="v5-colwb-siderail" aria-label="资料目录已收起">
            <button
              type="button"
              className="v5-colwb-railexpand"
              aria-label="展开资料目录"
              title="展开资料目录"
              onClick={() => setLeftCollapsed(false)}
            >
              <PanelLeftOpen size={16} aria-hidden="true" />
            </button>
            <span className="v5-colwb-railtext">资料目录</span>
          </aside>
        ) : (
        <aside className="v5-colwb-sidebar" aria-label="专栏资料目录">
          <div className="v5-colwb-sidehead">
            <div className="v5-colwb-sideheadtop">
              <span className="v5-colwb-sideheadtitle">
                <ListTree size={13} aria-hidden="true" /> 资料目录
              </span>
              <button
                type="button"
                className="v5-colwb-sidecollapse"
                aria-label="收起资料目录"
                title="收起资料目录"
                onClick={() => setLeftCollapsed(true)}
              >
                <PanelLeftClose size={15} aria-hidden="true" />
              </button>
            </div>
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
              <div className="v5-colwb-filters" style={{ flexWrap: "wrap" }}>
                <button
                  type="button"
                  className="v5-chip"
                  disabled={groupBusy}
                  onClick={() => void createGroup()}
                  title="创建资料分组"
                >
                  ＋分组
                </button>
                <button
                  type="button"
                  className="v5-chip"
                  onClick={selectAllEntries}
                  title="全选当前筛选结果（不含笔记）"
                >
                  全选
                </button>
                <button
                  type="button"
                  className="v5-chip"
                  onClick={invertSelection}
                  title="反选：勾选未选的、取消已选的"
                >
                  反选
                </button>
                {checkedKeys.length > 0 && (
                  <button
                    type="button"
                    className="v5-chip"
                    style={{ color: "var(--v5-danger, #b3261e)" }}
                    disabled={groupBusy}
                    onClick={() => void deleteCheckedEntries()}
                    title="删除所有勾选的资料"
                  >
                    删除所选 ({checkedKeys.filter((k) => !k.startsWith("note:")).length})
                  </button>
                )}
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
            {[
              ...itemGroups.map((g) => ({ id: g.id, name: g.name })),
              { id: "", name: "未分组" },
            ].map((sec) => {
              const secEntries = filteredEntries.filter((e) => e.groupId === sec.id);
              if (!secEntries.length) return null;
              const collapsed = collapsedGroups.has(sec.id);
              const checkableKeys = secEntries.filter((e) => e.entryType !== "note").map((e) => e.key);
              const allChecked = checkableKeys.length > 0 && checkableKeys.every((k) => checkedKeys.includes(k));
              const someChecked = !allChecked && checkableKeys.some((k) => checkedKeys.includes(k));
              return (
                <div key={sec.id || "ungrouped"} className="v5-colwb-group">
                  <div className="v5-colwb-grouphead">
                    <button
                      type="button"
                      className="v5-colwb-grouptoggle"
                      onClick={() =>
                        setCollapsedGroups((prev) => {
                          const next = new Set(prev);
                          if (next.has(sec.id)) next.delete(sec.id);
                          else next.add(sec.id);
                          return next;
                        })
                      }
                    >
                      {collapsed
                        ? <ChevronRight size={14} aria-hidden="true" />
                        : <ChevronDown size={14} aria-hidden="true" />}
                      <span className="v5-colwb-groupname">{sec.name}</span>
                      <span className="v5-colwb-groupcnt">{secEntries.length}</span>
                    </button>
                    <div className="v5-colwb-groupright">
                      {sec.id && (
                        <span className="v5-colwb-groupops">
                          <button
                            type="button"
                            aria-label={`重命名分组 ${sec.name}`}
                            title="重命名分组"
                            disabled={groupBusy}
                            onClick={() => void renameGroup(sec.id, sec.name)}
                          >
                            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>
                          </button>
                          <button
                            type="button"
                            aria-label={`删除分组 ${sec.name}`}
                            title="删除分组（资料移回未分组）"
                            disabled={groupBusy}
                            onClick={() => void deleteGroup(sec.id, sec.name)}
                          >
                            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>
                          </button>
                        </span>
                      )}
                      {checkableKeys.length > 0 && (
                        <input
                          type="checkbox"
                          className="v5-colwb-check"
                          aria-label={`全选分组 ${sec.name}`}
                          checked={allChecked}
                          ref={(el) => { if (el) el.indeterminate = someChecked; }}
                          onChange={() =>
                            setCheckedKeys((prev) =>
                              allChecked
                                ? prev.filter((k) => !checkableKeys.includes(k))
                                : Array.from(new Set([...prev, ...checkableKeys])),
                            )
                          }
                        />
                      )}
                    </div>
                  </div>
                  {!collapsed &&
                    secEntries.map((entry) => {
                      const selected = entry.key === selectedEntry?.key;
                      const isPdf = isPdfDoc(entry.filename, entry.media_type);
                      const canCheck = entry.entryType !== "note";
                      const rating = entry.doc?.evaluation?.verdict;
                      const tip = [entry.title, entry.filename, date(entry.updated_at)].filter(Boolean).join(" · ");
                      return (
                        <div
                          key={entry.key}
                          className={`v5-colwb-item${selected ? " active" : ""}`}
                          onClick={() => selectEntry(entry)}
                        >
                          <button
                            type="button"
                            className="v5-colwb-itembtn"
                            title={tip}
                            onClick={(e) => {
                              e.stopPropagation();
                              selectEntry(entry);
                            }}
                          >
                            <span className={`v5-colwb-typeicon ${entry.entryType === "knowledge_page" ? "l2" : isPdf ? "pdf" : entry.entryType === "note" ? "note" : "doc"}`} aria-hidden="true">
                              {entry.entryType === "knowledge_page"
                                ? <Layers size={14} />
                                : isPdf
                                  ? <FileText size={14} />
                                  : entry.entryType === "note"
                                    ? <PenLine size={14} />
                                    : <FileCode2 size={14} />}
                            </span>
                            <span className="v5-colwb-itemtitle">{entry.title}</span>
                            {entry.visibility === "local_only" && <LocalBadge compact />}
                            {(rating === "high_value" || rating === "useful" || entry.status === "disputed") && (
                              <span
                                className={`v5-colwb-dot ${entry.status === "disputed" ? "warn" : rating === "high_value" ? "high" : "useful"}`}
                                title={entry.status === "disputed" ? "存在冲突" : rating === "high_value" ? "高价值" : "有用"}
                              />
                            )}
                          </button>
                            <button
                              type="button"
                              className={`v5-colwb-itemmenu-btn${itemMenu?.entry.key === entry.key ? " open" : ""}`}
                              aria-label={`更多操作 ${entry.title}`}
                              aria-expanded={itemMenu?.entry.key === entry.key}
                              title="更多操作"
                              onClick={(e) => {
                                e.stopPropagation();
                                if (itemMenu?.entry.key === entry.key) return setItemMenu(null);
                                const r = e.currentTarget.getBoundingClientRect();
                                const left = Math.max(8, Math.min(r.right - 176, window.innerWidth - 184));
                                setItemMenu(
                                  window.innerHeight - r.bottom < 240 && r.top > 200
                                    ? { entry, bottom: window.innerHeight - r.top + 4, left }
                                    : { entry, top: r.bottom + 4, left },
                                );
                              }}
                            >
                              <MoreVertical size={14} aria-hidden="true" />
                            </button>
                          {canCheck && (
                            <input
                              type="checkbox"
                              className="v5-colwb-check"
                              aria-label={`勾选 ${entry.title}`}
                              checked={checkedKeys.includes(entry.key)}
                              onClick={(e) => e.stopPropagation()}
                              onChange={() => toggleCheck(entry.key)}
                            />
                          )}
                        </div>
                      );
                    })}
                </div>
              );
            })}
            {!listBusy && !filteredEntries.length && (
              <p className="workspace-note" style={{ padding: "24px 14px", textAlign: "center" }}>
                当前筛选下暂无资料条目
              </p>
            )}
          </div>
          {itemMenu && (() => {
            const target = itemMenu.entry;
            const targetItemId = target.entryType === "item" ? target.id : target.doc?.source_item_id || "";
            return (
              <>
                <div className="v5-colwb-menubackdrop" onClick={() => setItemMenu(null)} />
                <div
                  className="v5-colwb-itemmenu-pop"
                  role="menu"
                  style={{ top: itemMenu.top, bottom: itemMenu.bottom, left: itemMenu.left }}
                  onClick={() => setItemMenu(null)}
                >
                  {targetItemId && itemGroups.length > 0 && (
                    <div className="v5-colwb-itemmenu-sec">
                      <div className="v5-colwb-itemmenu-label">移入分组</div>
                      {[{ id: "", name: "未分组" }, ...itemGroups].map((g) => (
                        <button key={g.id || "ungrouped"} type="button" className={target.groupId === g.id ? "active" : ""}
                          onClick={() => void moveEntryGroup(target, g.id)}>
                          <span>{g.name}</span>
                          {target.groupId === g.id && <Check size={12} aria-hidden="true" />}
                        </button>
                      ))}
                    </div>
                  )}
                  <button type="button" onClick={() => void renameEntryTitle(target)}>重命名</button>
                  <button type="button" className="danger" onClick={() => { setDeleteSourceAlso(true); setDeleteTarget(target); }}>删除</button>
                </div>
              </>
            );
          })()}
        </aside>
        )}

        {/* ① 右栏：深度全文阅读器 */}
        <section
          className={readerFullscreen ? "v5-colwb-reader workspace-fullscreen" : "v5-colwb-reader"}
          aria-label="专栏全文阅读器"
        >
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
                    {selectedEntry.visibility === "local_only" && <LocalBadge label="仅本地 · 不外发" />}
                    {selectedEntry.status === "disputed" && (
                      <span className="v5-badge warn">冲突</span>
                    )}
                    {selectedEntry.entryType !== "note" && (
                      <EvaluationBadge
                        targetType={selectedEntry.entryType}
                        targetId={selectedEntry.id}
                        visibility={selectedEntry.visibility}
                        evaluation={selectedEntry.doc?.evaluation ?? null}
                        size="md"
                        align="left"
                        onEvaluated={updateSelectedEvaluation}
                      />
                    )}
                  </div>
                  <h3>{selectedEntry.title}</h3>
                  {selectedEntry.filename && (
                    <div className="v5-colwb-filepath">{selectedEntry.filename}</div>
                  )}
                </div>

                <div className="v5-colwb-readertools" role="group" aria-label="阅读操作">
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

                  {selectedEntry.entryType !== "note" && !selectedIsPdf && selectedEntry.visibility !== "public_source" && (
                    <button type="button" className="v5-btn"
                      title={readMode === "raw" ? "切换到排版阅读" : "查看源码"}
                      onClick={() => setReadMode((current) => current === "raw" ? "rich" : "raw")}>
                      {readMode === "raw"
                        ? <><BookOpen size={13} aria-hidden="true" /> 排版阅读</>
                        : <><FileCode2 size={13} aria-hidden="true" /> 查看源码</>}
                    </button>
                  )}

                  <FullscreenButton
                    className="v5-btn"
                    fullscreen={readerFullscreen}
                    onToggle={() => setReaderFullscreen((v) => !v)}
                  />
                  {selectedIsPdf && (
                    <a className="v5-btn" href={libraryPdfUrl(selectedEntry.id)} target="_blank" rel="noreferrer">
                      <ArrowUpRight size={13} aria-hidden="true" /> 新标签页打开 PDF
                    </a>
                  )}
                  {originUrl && (
                    <a className="v5-btn" href={originUrl} target="_blank" rel="noreferrer" title="在新标签页打开原文">
                      <ArrowUpRight size={13} aria-hidden="true" /> {selectedIsPdf ? "外部原文" : "查看原文"}
                    </a>
                  )}
                  {selectedEntry.entryType !== "note" && (
                    <>
                      <button
                        type="button"
                        className={`v5-btn${showingRelated ? " soft" : ""}`}
                        aria-expanded={showingRelated}
                        ref={relatedButton}
                        onClick={() => setRelatedOpen((open) => !open)}
                      >
                        <Layers size={13} aria-hidden="true" /> 关联文章
                      </button>
                      <TechnicalReadingAction
                        key={`reading:${selectedEntry.key}`}
                        targetType={selectedEntry.entryType}
                        targetId={selectedEntry.id}
                        onSavedNote={onChanged}
                        onEvaluated={updateSelectedEvaluation}
                      />
                      <details
                        key={`more:${selectedEntry.key}`}
                        className="v5-colwb-more"
                        onBlur={(event) => {
                          if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;
                        }}
                        onKeyDown={(event) => {
                          if (event.key !== "Escape" || !event.currentTarget.open) return;
                          event.stopPropagation();
                          event.currentTarget.open = false;
                          event.currentTarget.querySelector("summary")?.focus();
                        }}
                      >
                        <summary className="v5-btn"><Ellipsis size={15} aria-hidden="true" /> 更多</summary>
                        <div className="v5-colwb-more-actions" onClick={(event) => {
                          if (!(event.target instanceof Element) || !event.target.closest("button:not(:disabled),a")) return;
                          const menu = event.currentTarget.closest("details");
                          if (!menu) return;
                          menu.open = false;
                          menu.querySelector("summary")?.focus();
                        }}>
                          {selectedEntry.entryType === "item" && (
                            <a className="v5-btn" href={`/api/v1/library/${encodeURIComponent(selectedEntry.id)}/original`} download>
                              <Download size={13} aria-hidden="true" /> 下载原件
                            </a>
                          )}
                          {selectedEntry.entryType === "knowledge_page" && selectedEntry.doc?.trust_tier === "ai_anchored"
                            && selectedEntry.status !== "retracted" && (
                            <button type="button" className="v5-btn" disabled={verifyingId === selectedEntry.id}
                              onClick={() => selectedEntry.doc && void verifyToL3(selectedEntry.doc)}>
                              {verifyingId === selectedEntry.id ? "核验中…" : "升格 L3"}
                            </button>
                          )}
                          <button type="button" className="v5-btn" onClick={() => setTopicModalEntry(selectedEntry)}>
                            <Tag size={13} aria-hidden="true" /> 专题标签
                          </button>
                          <button type="button" className="v5-btn" onClick={() => selectedEntry.entryType === "knowledge_page"
                            ? onOpenKnowledge(selectedEntry.id) : onOpenItemId(selectedEntry.id)}>
                            <ExternalLink size={13} aria-hidden="true" /> 完整详情
                          </button>
                          <button type="button" className="v5-btn danger" onClick={() => {
                            setDeleteSourceAlso(true);
                            setDeleteTarget(selectedEntry);
                          }}>
                            <Trash2 size={13} aria-hidden="true" /> 删除
                          </button>
                        </div>
                      </details>
                    </>
                  )}
                </div>
              </div>

              <div className={`v5-colwb-readercontent${showingRelated ? " has-related" : ""}`}>
                <div
                  className={`v5-colwb-readerbody${
                    selectedIsPdf && readMode === "pdf_embed"
                      ? " pdf-full"
                      : readMode === "web_embed" ? " web-embed" : ""
                  }`}
                >
                  {summaryText && !(selectedIsPdf && readMode === "pdf_embed") && (
                    <div className="v5-colwb-summary">
                      <div className="v5-colwb-summaryhead">
                        <Sparkles size={14} aria-hidden="true" />
                        <span>技术摘要</span>
                      </div>
                      <MarkdownView content={summaryText} compact allowRemoteImages={false} />
                    </div>
                  )}

                  {readMode === "web_embed" && webItemId ? (
                    webOriginal === "ready" ? (
                      <div className="v5-colwb-webembed">
                        <iframe
                          title={selectedEntry.title}
                          src={webOriginalSrc}
                          className="v5-colwb-pdf"
                          sandbox=""
                          referrerPolicy="no-referrer"
                        />
                        <p className="workspace-note">{WEB_ORIGINAL_HINT}</p>
                      </div>
                    ) : (
                      <p className="workspace-note" style={{ textAlign: "center", padding: "36px 0" }}>
                        {webOriginal === "loading" || webOriginal === "" ? "正在获取网页原件…"
                          : "这份资料没有可用的网页原件（可能不是网页来源）。"}
                      </p>
                    )
                  ) : isDetailLoading ? (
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
                        <PdfOriginalFrame className="v5-colwb-pdf" src={libraryPdfUrl(cached.item.id)} title={cached.item.title} />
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

                {showingRelated && selectedEntry.entryType !== "note" && (
                  <aside
                    className="v5-colwb-aidock"
                    aria-label="跨专栏关联文章"
                  >
                    <div className="v5-colwb-docktabs">
                      <strong>关联文章</strong>
                      <button
                        type="button"
                        className="workspace-icon"
                        aria-label="收起右侧栏"
                        onClick={() => {
                          setRelatedOpen(false);
                          relatedButton.current?.focus();
                        }}
                      >
                        <X size={14} aria-hidden="true" />
                      </button>
                    </div>
                    <div className="v5-colwb-dockbody">
                      <RelatedDocsPanel
                        key={selectedEntry.key}
                        compact
                        limit={40}
                        targetType={selectedEntry.entryType}
                        targetId={selectedEntry.id}
                        docTitle={selectedEntry.title}
                        openItemId={onOpenItemId}
                        openKnowledge={onOpenKnowledge}
                        selection={{
                          documents: relatedDocs,
                          onChange: (documents) => setRelatedSelection({ key: selectedEntry.key, documents }),
                        }}
                      />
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
            <div className="workspace-actions" style={{ margin: "4px 0 0", justifyContent: "flex-end" }}>
              <button
                type="button"
                className="v5-btn"
                disabled={Boolean(deletingKey)}
                onClick={() => setDeleteTarget(null)}
              >
                取消
              </button>
              <button
                type="button"
                className="v5-btn danger"
                disabled={Boolean(deletingKey)}
                onClick={() => void confirmDeleteEntry()}
              >
                {deletingKey ? "删除中…" : "确认删除"}
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
