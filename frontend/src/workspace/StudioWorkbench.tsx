import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ClipboardEvent as ReactClipboardEvent, DragEvent } from "react";
import {
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  Check,
  Download,
  FileUp,
  GitCompare,
  ImagePlus,
  PanelLeft,
  Radar,
  Save,
  Send,
  Settings,
  Share2,
  Sparkles,
  Trash2,
  Wand2,
} from "lucide-react";
import { api, date, kinds, message } from "./api";
import { modelChoiceLabel } from "./modelPool";
import {
  MarkdownView,
  splitMarkdownBlocks,
  type MarkdownBlock,
} from "./MarkdownView";
import type {
  DeepIntelFinding,
  DiffRow,
  DomainDocTypeConfig,
  DomainPromptsConfig,
  FigureItem,
  ModelPoolEntry,
  ModelPoolResponse,
  Output,
  OutputBrief,
  OutputDocType,
  RelatedDoc,
  SignalCluster,
  StudioChatMessage,
  VisualSuggestion,
  WeChatMPConfig,
} from "./types";
import { StudioActions } from "./StudioActions";
import { Empty, Modal, StatusPill } from "./ui";

type CanvasTab = "read" | "edit" | "diff" | "figures" | "audit";
type RevisionRow = Output & { body_sha256: string };
type ReleaseRow = { id: string; revision_id: string };

const DEFAULT_DOC_TYPES: DomainDocTypeConfig[] = [
  { id: "tech_doc", label: "专业文档 / 报告", rubric: "" },
  { id: "architecture_rfc", label: "深度方案 / 规范 / 路径", rubric: "" },
  { id: "paper_review", label: "文献 / 论文精读", rubric: "" },
  { id: "comparison", label: "多方案 / 路线对比", rubric: "" },
  { id: "wechat_article", label: "深度长文 / 公众科普", rubric: "" },
];

const STARTER_PROMPTS = [
  "梳理全文逻辑骨架并指出薄弱环节",
  "重写开头导语，使其更抓人且直击主题",
  "检查事实依据与结论边界是否清晰",
  "精简冗余表达，输出节奏更紧凑的版本",
];

function extractClipboardImages(dt: DataTransfer | null): File[] {
  if (!dt) return [];
  const out: File[] = [];
  if (dt.items) {
    for (let i = 0; i < dt.items.length; i++) {
      const it = dt.items[i];
      if (it.kind === "file" && it.type.startsWith("image/")) {
        const f = it.getAsFile();
        if (f) out.push(f);
      }
    }
  }
  if (!out.length && dt.files) {
    for (let i = 0; i < dt.files.length; i++) {
      const f = dt.files[i];
      if (
        f.type.startsWith("image/") ||
        /\.(png|jpe?g|webp|svg|gif)$/i.test(f.name)
      ) {
        out.push(f);
      }
    }
  }
  return out;
}

function figureCaption(name: string): string {
  const base = name
    .replace(/\.[^.]+$/, "")
    .replace(/^paste_\d{8}_\d{6}_[0-9a-f]+$/i, "插图");
  return base.replace(/[_-]+/g, " ").trim() || "插图";
}

function figureSnippet(fig: FigureItem): string {
  const cap = figureCaption(fig.name);
  return `\n![${cap}](${fig.path})\n*${cap}*\n`;
}

function normalizeBlankLines(text: string): string {
  const cleaned = text.replace(/\n{3,}/g, "\n\n").trim();
  return cleaned ? `${cleaned}\n` : "";
}

export function StudioWorkbench({
  output,
  active,
  allOutputs,
  onSelectOutput,
  close,
  updated,
  openSettings,
  openPrompts,
  onDirtyChange,
  settingsVersion = 0,
}: {
  output: Output;
  active: boolean;
  allOutputs: Output[];
  onSelectOutput: (o: Output) => void;
  close: () => void;
  updated: () => void;
  openSettings: () => void;
  openPrompts?: () => void;
  onDirtyChange: (id: string, dirty: boolean) => void;
  settingsVersion?: number;
}) {
  const [record, setRecord] = useState<Output>(output);
  const [title, setTitle] = useState(output.title);
  const [body, setBody] = useState("");
  const [dirty, setDirty] = useState(false);
  const [savedAt, setSavedAt] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [drawerOpen, setDrawerOpen] = useState(true);
  const [canvasTab, setCanvasTab] = useState<CanvasTab>("read");
  const [mobilePane, setMobilePane] = useState<"canvas" | "dock">("canvas");

  // 版本树、DIFF 与发布状态
  const [revisions, setRevisions] = useState<RevisionRow[]>([]);
  const [releases, setReleases] = useState<ReleaseRow[]>([]);
  const [hasAudit, setHasAudit] = useState(false);
  const [delRevIds, setDelRevIds] = useState<string[]>([]);
  const [fromRev, setFromRev] = useState("");
  const [toRev, setToRev] = useState("");
  const [diffRows, setDiffRows] = useState<DiffRow[]>([]);
  const [diffBusy, setDiffBusy] = useState(false);

  // 配图与拖放
  const [figures, setFigures] = useState<FigureItem[]>([]);
  const [dropSlotIdx, setDropSlotIdx] = useState<number | null>(null);
  const [anchorEndLine, setAnchorEndLine] = useState<number | null>(null);
  const [figDragOver, setFigDragOver] = useState(false);

  // AI 共创与模型池
  const [poolModels, setPoolModels] = useState<ModelPoolEntry[]>([]);
  const [selectedModelUid, setSelectedModelUid] = useState("");
  const [chatMsgs, setChatMsgs] = useState<StudioChatMessage[]>([]);
  const [chatInput, setChatInput] = useState("");
  const [chatMode, setChatMode] = useState<"discuss" | "revise">("discuss");
  const [chatBusy, setChatBusy] = useState(false);
  const [selectedExcerpt, setSelectedExcerpt] = useState("");
  const [stripPrivate, setStripPrivate] = useState(false);
  const [dockMode, setDockMode] = useState<"ai" | "evidence">("ai");
  const [dockSignals, setDockSignals] = useState<SignalCluster[]>([]);
  const [dockRelated, setDockRelated] = useState<RelatedDoc[]>([]);
  const [dockSearch, setDockSearch] = useState("");
  const [dockSearching, setDockSearching] = useState(false);
  const [pinnedRefs, setPinnedRefs] = useState<RelatedDoc[]>([]);

  // 通用文档契约 Brief、本文主动深挖与 AI 视觉诊断
  const [brief, setBrief] = useState<OutputBrief | null>(null);
  const [docTypes, setDocTypes] = useState<DomainDocTypeConfig[]>(DEFAULT_DOC_TYPES);
  const [briefOpen, setBriefOpen] = useState(false);
  const [briefSaving, setBriefSaving] = useState(false);
  const [deepFindings, setDeepFindings] = useState<DeepIntelFinding[]>([]);
  const [deepHunting, setDeepHunting] = useState(false);
  const [visualSuggestions, setVisualSuggestions] = useState<VisualSuggestion[]>([]);
  const [visualBusy, setVisualBusy] = useState(false);

  // 一键推公众号草稿箱弹窗
  const [wxModalOpen, setWxModalOpen] = useState(false);
  const [wxCfg, setWxCfg] = useState<WeChatMPConfig | null>(null);
  const [wxAppId, setWxAppId] = useState("");
  const [wxSecret, setWxSecret] = useState("");
  const [wxAuthor, setWxAuthor] = useState("");
  const [wxDigest, setWxDigest] = useState("");
  const [wxThumbId, setWxThumbId] = useState("");
  const [wxUseFirstFig, setWxUseFirstFig] = useState(true);
  const [wxConfirmPublic, setWxConfirmPublic] = useState(false);
  const [wxBusy, setWxBusy] = useState(false);
  const [wxResult, setWxResult] = useState<{ media_id: string; pushed_at: string } | null>(null);

  const editorRef = useRef<HTMLTextAreaElement | null>(null);
  const mdImportRef = useRef<HTMLInputElement | null>(null);
  const figImportRef = useRef<HTMLInputElement | null>(null);
  const chatBottomRef = useRef<HTMLDivElement | null>(null);

  const outputId = output.id;

  const refreshModels = useCallback(async () => {
    try {
      const poolRes = await api<ModelPoolResponse>("/models/pool");
      const enabledModels = (poolRes.models || []).filter((m) => m.enabled);
      setPoolModels(enabledModels);
      setSelectedModelUid((prev) =>
        enabledModels.some((m) => m.uid === prev)
          ? prev
          : poolRes.active_model_uid || enabledModels[0]?.uid || "",
      );
    } catch {
      // ignore transient settings refresh error
    }
  }, []);

  const loadOutputBundle = useCallback(async () => {
    setError("");
    try {
      const [doc, revRes, relRes, figRes, chatRes, auditRes, poolRes, briefRes, deepRes, promptRes] =
        await Promise.all([
          api<{ output: Output; body: string }>(
            `/outputs/${encodeURIComponent(outputId)}`,
          ),
          api<{ revisions: RevisionRow[] }>(
            `/outputs/${encodeURIComponent(outputId)}/revisions`,
          ),
          api<{ releases: ReleaseRow[] }>(
            `/outputs/${encodeURIComponent(outputId)}/releases`,
          ),
          api<{ figures: FigureItem[] }>(
            `/outputs/${encodeURIComponent(outputId)}/figures`,
          ),
          api<{ messages: StudioChatMessage[] }>(
            `/outputs/${encodeURIComponent(outputId)}/chat`,
          ),
          api<{ audit: { id: string } | null }>(
            `/outputs/${encodeURIComponent(outputId)}/audit`,
          ),
          api<ModelPoolResponse>("/models/pool"),
          api<{ brief: OutputBrief }>(`/outputs/${encodeURIComponent(outputId)}/brief`).catch(() => ({ brief: null })),
          api<{ findings: DeepIntelFinding[] }>(`/deep-intel?target_type=output&target_id=${encodeURIComponent(outputId)}`).catch(() => ({ findings: [] })),
          api<{ value: DomainPromptsConfig }>("/settings/prompts").catch(() => ({ value: null })),
        ]);
      setRecord(doc.output);
      setTitle(doc.output.title);
      setBody(doc.body);
      setDirty(false);
      if (briefRes.brief) setBrief(briefRes.brief);
      if (promptRes.value?.policy?.doc_types?.length) {
        setDocTypes(promptRes.value.policy.doc_types);
      }
      setDeepFindings(deepRes.findings || []);
      setVisualSuggestions([]);
      const revs = revRes.revisions || [];
      setRevisions(revs);
      setDelRevIds([]);
      if (revs.length >= 2) {
        setFromRev(revs[revs.length - 2].revision_id);
        setToRev(revs[revs.length - 1].revision_id);
      } else if (revs.length === 1) {
        setFromRev(revs[0].revision_id);
        setToRev(revs[0].revision_id);
      }
      setReleases(relRes.releases || []);
      setHasAudit(Boolean(auditRes.audit));
      setFigures(figRes.figures || []);
      setChatMsgs(chatRes.messages || []);
      const enabledModels = (poolRes.models || []).filter((m) => m.enabled);
      setPoolModels(enabledModels);
      setSelectedModelUid((prev) =>
        enabledModels.some((m) => m.uid === prev)
          ? prev
          : poolRes.active_model_uid || enabledModels[0]?.uid || "",
      );
    } catch (e) {
      setError(message(e));
    }
  }, [outputId]);

  useEffect(() => {
    loadOutputBundle();
    setAnchorEndLine(null);
    setSelectedExcerpt("");
  }, [loadOutputBundle]);

  const recallVaultForDraft = useCallback(
    (seedQuery: string) => {
      if (!seedQuery.trim()) return;
      setDockSearching(true);
      api<{ related: RelatedDoc[] }>(
        `/library/related?q=${encodeURIComponent(seedQuery.slice(0, 600))}&limit=10`,
      )
        .then((r) => setDockRelated(r.related || []))
        .catch(() => null)
        .finally(() => setDockSearching(false));
    },
    [],
  );

  useEffect(() => {
    if (!active) return;
    api<{ signals: SignalCluster[] }>("/briefing/today")
      .then((r) => setDockSignals(r.signals || []))
      .catch(() => null);
    const seed = `${record.title} ${body.slice(0, 260)}`.trim();
    if (seed) recallVaultForDraft(seed);
  }, [active, outputId, record.title, recallVaultForDraft]);

  const togglePinned = (doc: RelatedDoc) => {
    setPinnedRefs((prev) => {
      const exists = prev.some((p) => p.target_type === doc.target_type && p.id === doc.id);
      if (exists) {
        return prev.filter((p) => !(p.target_type === doc.target_type && p.id === doc.id));
      }
      if (prev.length >= 6) return prev;
      return [...prev, doc];
    });
  };

  const insertEvidenceCitation = async (
    targetType: "signal_cluster" | "knowledge_page",
    targetId: string,
    titleText: string,
    excerptText: string,
    metaLine: string,
  ) => {
    const snippet = `\n> **[引用依据：${titleText}]**（${metaLine}）\n> ${excerptText.replace(/\n+/g, "\n> ")}\n`;
    insertAtCursor(snippet);
    setCanvasTab("edit");
    setNotice(`已插入「${titleText}」引用并回写 +1.0 权重至 AI 认知画像。`);
    await api("/usage/cite", {
      method: "POST",
      body: JSON.stringify({ target_type: targetType, target_id: targetId, output_id: outputId }),
    }).catch(() => null);
  };

  const saveBrief = async () => {
    if (!brief || briefSaving) return;
    setBriefSaving(true);
    setError("");
    try {
      const res = await api<{ brief: OutputBrief }>(
        `/outputs/${encodeURIComponent(outputId)}/brief`,
        {
          method: "PATCH",
          body: JSON.stringify({
            doc_type: brief.doc_type,
            question: brief.question,
            audience: brief.audience,
            falsifier_and_gaps: brief.falsifier_and_gaps,
          }),
        },
      );
      setBrief(res.brief);
      setNotice("文档契约（Brief）已保存，后续审计与主动深挖将围绕此目标协同工作。");
      setBriefOpen(false);
    } catch (e) {
      setError(message(e));
    } finally {
      setBriefSaving(false);
    }
  };

  const huntOutputGaps = async (extraGaps = "") => {
    if (deepHunting) return;
    setDeepHunting(true);
    setError("");
    try {
      const res = await api<{ found?: number; message?: string }>("/deep-intel/run", {
        method: "POST",
        body: JSON.stringify({
          target_type: "output",
          target_id: outputId,
          extra_gaps: extraGaps,
          model_uid: selectedModelUid,
        }),
        timeoutMs: 120000,
      });
      const listRes = await api<{ findings: DeepIntelFinding[] }>(
        `/deep-intel?target_type=output&target_id=${encodeURIComponent(outputId)}`,
      );
      setDeepFindings(listRes.findings || []);
      setNotice(
        (res.found ?? 0) > 0
          ? `已针对本文缺口定向深挖出 ${res.found} 条一手增量证据。`
          : res.message || "未检索到新证据增量，已静默跳过。",
      );
    } catch (e) {
      setError(message(e));
    } finally {
      setDeepHunting(false);
    }
  };

  const diagnoseVisuals = async () => {
    if (visualBusy) return;
    setVisualBusy(true);
    setError("");
    try {
      const res = await api<{ suggestions: VisualSuggestion[] }>(
        `/outputs/${encodeURIComponent(outputId)}/diagnose-visuals`,
        {
          method: "POST",
          body: JSON.stringify({ model_uid: selectedModelUid }),
          timeoutMs: 120000,
        },
      );
      setVisualSuggestions(res.suggestions || []);
      setNotice(
        (res.suggestions || []).length > 0
          ? `视觉结构导演已诊断出 ${res.suggestions.length} 处最值得配图的认知节点。`
          : "当前文章结构已较紧凑，未发现必须额外配图的认知卡点。",
      );
    } catch (e) {
      setError(message(e));
    } finally {
      setVisualBusy(false);
    }
  };

  useEffect(() => {
    if (active && settingsVersion > 0) {
      void refreshModels();
    }
  }, [active, settingsVersion, refreshModels]);

  useEffect(() => {
    if (active && chatMsgs.length) chatBottomRef.current?.scrollIntoView({ block: "nearest" });
  }, [active, chatMsgs.length]);

  useEffect(() => {
    onDirtyChange(outputId, dirty);
    if (!dirty) return;
    const beforeUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", beforeUnload);
    return () => {
      window.removeEventListener("beforeunload", beforeUnload);
      onDirtyChange(outputId, false);
    };
  }, [dirty, onDirtyChange, outputId]);

  const saveDraft = useCallback(async () => {
    if (!title.trim() || busy) return;
    if (new TextEncoder().encode(body).byteLength > 2 * 1024 * 1024) {
      setError("正文超过 2 MiB，请精简后保存");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const d = await api<{ output: Output; body: string }>(
        `/outputs/${encodeURIComponent(record.id)}`,
        {
          method: "PUT",
          body: JSON.stringify({
            revision_id: record.revision_id,
            title: title.trim(),
            body,
          }),
        },
      );
      setRecord(d.output);
      setTitle(d.output.title);
      setBody(d.body);
      setDirty(false);
      setSavedAt(new Date().toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" }));
      setNotice("草稿已保存为新版本。");
      const revRes = await api<{ revisions: RevisionRow[] }>(
        `/outputs/${encodeURIComponent(outputId)}/revisions`,
      );
      setRevisions(revRes.revisions || []);
      updated();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }, [body, busy, outputId, record.id, record.revision_id, title, updated]);

  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveDraft();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, saveDraft]);

  const loadDiff = useCallback(async () => {
    if (!fromRev || !toRev) return;
    setDiffBusy(true);
    setError("");
    try {
      const res = await api<{ rows: DiffRow[] }>(
        `/outputs/${encodeURIComponent(outputId)}/diff?from=${encodeURIComponent(fromRev)}&to=${encodeURIComponent(toRev)}`,
      );
      setDiffRows(res.rows || []);
    } catch (e) {
      setError(message(e));
    } finally {
      setDiffBusy(false);
    }
  }, [fromRev, outputId, toRev]);

  useEffect(() => {
    if (canvasTab === "diff" && fromRev && toRev) {
      loadDiff();
    }
  }, [canvasTab, fromRev, loadDiff, toRev]);

  const mdBlocks = useMemo(() => splitMarkdownBlocks(body), [body]);
  const mergedOutputs = useMemo(() => {
    const map = new Map<string, Output>();
    map.set(record.id, record);
    for (const o of allOutputs) {
      if (!map.has(o.id)) map.set(o.id, o);
    }
    return Array.from(map.values());
  }, [allOutputs, record]);

  const insertAtCursor = (snippet: string) => {
    const ta = editorRef.current;
    if (ta && canvasTab === "edit") {
      const start = ta.selectionStart ?? body.length;
      const end = ta.selectionEnd ?? body.length;
      const next = body.slice(0, start) + snippet + body.slice(end);
      setBody(next);
      setDirty(true);
      requestAnimationFrame(() => {
        ta.focus();
        ta.setSelectionRange(start + snippet.length, start + snippet.length);
      });
    } else {
      const sep = body.endsWith("\n") || !body ? "" : "\n\n";
      setBody(`${body}${sep}${snippet}\n`);
      setDirty(true);
    }
  };

  const insertFiguresAtLine = useCallback(
    (lineIdx: number, figs: FigureItem[], tip?: string) => {
      if (!figs.length) return;
      const lines = body.replace(/\r\n/g, "\n").split("\n");
      const safeIdx = Math.max(0, Math.min(lineIdx, lines.length));
      const snippet = figs.map(figureSnippet).join("\n");
      lines.splice(safeIdx, 0, ...snippet.split("\n"));
      setBody(normalizeBlankLines(lines.join("\n")));
      setDirty(true);
      setNotice(tip || `已插入配图 ${figs[0].name}（记得点击右上角保存生成新版本）`);
    },
    [body],
  );

  const moveImageBlock = (blkIdx: number, delta: -1 | 1) => {
    const targetIdx = blkIdx + delta;
    if (targetIdx < 0 || targetIdx >= mdBlocks.length) return;
    const blk = mdBlocks[blkIdx];
    const lines = body.replace(/\r\n/g, "\n").split("\n");
    const imgLines = lines.slice(blk.startLine, blk.endLine);
    const destLineOriginal =
      delta < 0 ? mdBlocks[targetIdx].startLine : mdBlocks[targetIdx].endLine;
    lines.splice(blk.startLine, blk.endLine - blk.startLine);
    const removedCount = blk.endLine - blk.startLine;
    const insertAt =
      delta < 0 ? destLineOriginal : Math.max(0, destLineOriginal - removedCount);
    lines.splice(insertAt, 0, "", ...imgLines, "");
    setBody(normalizeBlankLines(lines.join("\n")));
    setDirty(true);
    setNotice(delta < 0 ? "已上移配图" : "已下移配图");
  };

  const removeImageBlock = (blk: MarkdownBlock) => {
    const lines = body.replace(/\r\n/g, "\n").split("\n");
    lines.splice(blk.startLine, blk.endLine - blk.startLine);
    setBody(normalizeBlankLines(lines.join("\n")));
    setDirty(true);
    setNotice("已从正文移出该配图（图库原图保留）");
  };

  const uploadFigureFile = useCallback(
    async (file: File): Promise<FigureItem | null> => {
      const fd = new FormData();
      fd.append("file", file, file.name || "paste.png");
      try {
        const res = await api<{ figure: FigureItem }>(
          `/outputs/${encodeURIComponent(outputId)}/figures/upload`,
          { method: "POST", body: fd },
        );
        setFigures((prev) => [...prev, res.figure]);
        return res.figure;
      } catch (e) {
        setError(message(e));
        return null;
      }
    },
    [outputId],
  );

  useEffect(() => {
    const onDocPaste = async (e: globalThis.ClipboardEvent) => {
      if (mobilePane === "dock" && window.innerWidth <= 780) return;
      const active = document.activeElement as HTMLElement | null;
      if (
        active &&
        (active.tagName === "TEXTAREA" ||
          active.tagName === "INPUT" ||
          active.isContentEditable)
      ) {
        return;
      }
      if (canvasTab !== "read" && canvasTab !== "figures") return;
      const imgs = extractClipboardImages(e.clipboardData);
      if (!imgs.length) return;
      e.preventDefault();
      const uploaded: FigureItem[] = [];
      for (const f of imgs) {
        const fig = await uploadFigureFile(f);
        if (fig) uploaded.push(fig);
      }
      if (!uploaded.length) return;
      if (canvasTab === "figures") {
        setNotice(`已通过截图粘贴保存 ${uploaded.length} 张配图到图库`);
        return;
      }
      const lineIdx =
        anchorEndLine ?? body.replace(/\r\n/g, "\n").split("\n").length;
      insertFiguresAtLine(
        lineIdx,
        uploaded,
        `已通过 Ctrl+V 粘贴保存截图并插入第 ${lineIdx} 行后`,
      );
    };
    document.addEventListener("paste", onDocPaste);
    return () => document.removeEventListener("paste", onDocPaste);
  }, [
    anchorEndLine,
    body,
    canvasTab,
    insertFiguresAtLine,
    mobilePane,
    uploadFigureFile,
  ]);

  const handlePasteInEditor = async (
    e: ReactClipboardEvent<HTMLTextAreaElement>,
  ) => {
    const imgs = extractClipboardImages(e.clipboardData);
    if (!imgs.length) return;
    e.preventDefault();
    for (const file of imgs) {
      const fig = await uploadFigureFile(file);
      if (fig) {
        insertAtCursor(figureSnippet(fig));
        setNotice(`已粘贴并保存截图配图 ${fig.name}`);
      }
    }
  };

  const handleDropInEditor = async (e: DragEvent<HTMLTextAreaElement>) => {
    const figJson = e.dataTransfer.getData("application/x-mica-figjson");
    if (figJson) {
      e.preventDefault();
      try {
        const fig = JSON.parse(figJson) as FigureItem;
        insertAtCursor(figureSnippet(fig));
        return;
      } catch {
        // fallback below
      }
    }
    const figPayload = e.dataTransfer.getData("application/x-mica-figure");
    if (figPayload) {
      e.preventDefault();
      insertAtCursor(`\n${figPayload}\n`);
      return;
    }
    const files = extractClipboardImages(e.dataTransfer);
    if (files.length > 0) {
      e.preventDefault();
      for (const f of files) {
        const fig = await uploadFigureFile(f);
        if (fig) insertAtCursor(figureSnippet(fig));
      }
    }
  };

  const handleDropOnReadSlot = async (
    e: DragEvent<HTMLDivElement>,
    lineIdx: number,
  ) => {
    e.preventDefault();
    setDropSlotIdx(null);
    const raw = e.dataTransfer.getData("application/x-mica-figjson");
    if (raw) {
      try {
        const fig = JSON.parse(raw) as FigureItem;
        insertFiguresAtLine(lineIdx, [fig]);
        return;
      } catch {
        // ignore invalid payload
      }
    }
    const files = extractClipboardImages(e.dataTransfer);
    if (files.length > 0) {
      const uploaded: FigureItem[] = [];
      for (const f of files) {
        const fig = await uploadFigureFile(f);
        if (fig) uploaded.push(fig);
      }
      if (uploaded.length) {
        insertFiguresAtLine(
          lineIdx,
          uploaded,
          `已上传并插入 ${uploaded.length} 张配图`,
        );
      }
    }
  };

  const handleImportMarkdown = async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    setBusy(true);
    setError("");
    try {
      const res = await api<{ output: Output; body: string }>(
        `/outputs/${encodeURIComponent(outputId)}/import-draft`,
        { method: "POST", body: fd },
      );
      setRecord(res.output);
      setBody(res.body);
      setDirty(false);
      setNotice(`已导入草稿 ${file.name} 并生成新版本。`);
      await loadOutputBundle();
      updated();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const downloadMarkdown = () => {
    const blob = new Blob([`# ${title}\n\n${body}`], {
      type: "text/markdown;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${title.trim() || "draft"}.md`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const deleteSelectedRevisions = async () => {
    if (!delRevIds.length) return;
    if (!window.confirm(`确定删除选中的 ${delRevIds.length} 份历史草稿吗？`))
      return;
    setError("");
    try {
      await api(`/outputs/${encodeURIComponent(outputId)}/revisions/delete`, {
        method: "POST",
        body: JSON.stringify({ revision_ids: delRevIds }),
      });
      setNotice(`已删除 ${delRevIds.length} 份历史草稿。`);
      await loadOutputBundle();
    } catch (e) {
      setError(message(e));
    }
  };

  const loadRevisionAsDraft = async (revId: string) => {
    try {
      const res = await api<{ body: string; output: Output }>(
        `/outputs/${encodeURIComponent(outputId)}/revisions/${encodeURIComponent(revId)}`,
      );
      setBody(res.body);
      setDirty(true);
      setCanvasTab("edit");
      setNotice("已将该历史版本载入编辑区（保存后会生成新的最新版本）。");
    } catch (e) {
      setError(message(e));
    }
  };

  const sendChat = async (
    overrideText?: string,
    forceMode?: "discuss" | "revise",
  ) => {
    const text = (overrideText ?? chatInput).trim();
    const mode = forceMode ?? chatMode;
    if (!text || chatBusy) return;
    if (dirty && mode === "revise") {
      setError("一键改稿前请先保存当前手工修改，以免版本冲突。");
      return;
    }
    setChatBusy(true);
    setError("");
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 180000);
    try {
      const res = await fetch(
        `/api/v1/outputs/${encodeURIComponent(outputId)}/chat`,
        {
          method: "POST",
          credentials: "same-origin",
          signal: controller.signal,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            message: text,
            model_uid: selectedModelUid,
            mode,
            selected_excerpt: selectedExcerpt,
            strip_private: stripPrivate,
            pinned_refs: pinnedRefs.map((p) => ({ target_type: p.target_type, id: p.id })),
          }),
        },
      );
      const data = await res.json().catch(() => null);
      if (!res.ok || data?.ok === false) {
        throw new Error(data?.error || `模型调用失败 (${res.status})`);
      }
      setChatMsgs((prev) => [
        ...prev,
        data.user_message,
        data.assistant_message,
      ]);
      if (!overrideText) setChatInput("");
      if (data.updated) {
        setRecord(data.updated.output);
        setBody(data.updated.body);
        setDirty(false);
        setNotice(`AI 一键改稿已生成新版本（${data.model_uid}）。`);
        await loadOutputBundle();
        updated();
      }
    } catch (e) {
      setError(message(e));
    } finally {
      window.clearTimeout(timer);
      setChatBusy(false);
    }
  };

  const clearChat = async () => {
    try {
      await api(`/outputs/${encodeURIComponent(outputId)}/chat`, {
        method: "DELETE",
      });
      setChatMsgs([]);
    } catch (e) {
      setError(message(e));
    }
  };

  const stages: { id: string; label: string; done: boolean; tab: CanvasTab }[] =
    [
      { id: "topic", label: "1.选题", done: Boolean(title.trim()), tab: "read" },
      {
        id: "draft",
        label: "2.撰稿",
        done: revisions.length >= 1 && body.trim().length > 60,
        tab: "edit",
      },
      {
        id: "fig",
        label: "3.配图",
        done: figures.length > 0 || body.includes("!["),
        tab: "figures",
      },
      { id: "audit", label: "4.审计", done: hasAudit, tab: "audit" },
      {
        id: "release",
        label: "5.定稿",
        done: releases.length > 0,
        tab: "audit",
      },
      {
        id: "publish",
        label: "6.发布",
        done: releases.length > 0,
        tab: "audit",
      },
    ];

  const dismiss = () => {
    if (!busy) close();
  };

  return (
    <section className="studio-page" aria-label="创作台工作区">
      <div className="studio-workbench">
        <header className="studio-topbar">
          <div className="studio-topbar-left">
            <button
              type="button"
              className="workspace-btn"
              onClick={() => setDrawerOpen((v) => !v)}
              title="展开/收起专题与版本树"
            >
              <PanelLeft size={16} /> 版本树
            </button>
            <StatusPill tone="neutral">{kinds[record.kind]}</StatusPill>
            <input
              className="studio-titleinput"
              value={title}
              maxLength={300}
              onChange={(e) => {
                setTitle(e.target.value);
                setDirty(true);
              }}
              aria-label="作品标题"
            />
          </div>

          <div className="studio-stages" aria-label="六阶段创作进度">
            {stages.map((s) => (
              <button
                key={s.id}
                type="button"
                className={
                  canvasTab === s.tab
                    ? "studio-stage active"
                    : s.done
                      ? "studio-stage done"
                      : "studio-stage"
                }
                onClick={() => setCanvasTab(s.tab)}
              >
                {s.done && <Check size={12} />} {s.label}
              </button>
            ))}
          </div>

          <div className="studio-topbar-right">
            <input
              ref={mdImportRef}
              type="file"
              accept=".md,.markdown,.txt,.rst,.adoc"
              hidden
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) handleImportMarkdown(f);
                e.target.value = "";
              }}
            />
            <button
              type="button"
              className="workspace-btn"
              onClick={() => mdImportRef.current?.click()}
            >
              <FileUp size={15} /> 导入 .md
            </button>
            <button
              type="button"
              className="workspace-btn"
              onClick={downloadMarkdown}
            >
              <Download size={15} /> 导出 .md
            </button>
            <a
              className="workspace-btn"
              href={`/api/v1/outputs/${encodeURIComponent(outputId)}/share-html?download=1`}
              title="生成独立可分享 HTML 技术文档（发飞书/微信群直接阅读）"
            >
              <Share2 size={15} /> 分享 HTML
            </a>
            <button
              type="button"
              className="workspace-btn"
              onClick={async () => {
                setWxModalOpen(true);
                setWxResult(null);
                setError("");
                const cfg = await api<WeChatMPConfig>("/settings/wechat").catch(() => null);
                if (cfg) {
                  setWxCfg(cfg);
                  setWxAppId(cfg.app_id || "");
                  setWxAuthor(cfg.author || "");
                  setWxThumbId(cfg.default_thumb_media_id || "");
                }
              }}
              title="一键排版并推送到微信公众号草稿箱"
            >
              <Send size={15} /> 推公众号草稿箱
            </button>
            <button
              type="button"
              className="workspace-primary"
              disabled={busy || !title.trim()}
              onClick={saveDraft}
            >
              <Save size={15} />{" "}
              {busy ? "保存中..." : dirty ? "保存 *" : savedAt ? `已存 ${savedAt}` : "保存"}
            </button>
            <button
              type="button"
              className="workspace-btn"
              onClick={dismiss}
              aria-label="返回产出"
            >
              <ArrowLeft size={16} aria-hidden="true" /> 返回产出
            </button>
          </div>
        </header>

        {(error || notice) && (
          <div className="studio-alerts">
            {error && (
              <div className="workspace-error" role="alert">
                {error}
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() => setError("")}
                >
                  关闭
                </button>
              </div>
            )}
            {notice && (
              <p className="workspace-banner" role="status">
                {notice}
              </p>
            )}
          </div>
        )}

        <div className="studio-mobiletabs">
          <button
            type="button"
            className={mobilePane === "canvas" ? "workspace-primary" : "workspace-btn"}
            onClick={() => setMobilePane("canvas")}
          >
            文稿画布
          </button>
          <button
            type="button"
            className={mobilePane === "dock" ? "workspace-primary" : "workspace-btn"}
            onClick={() => setMobilePane("dock")}
          >
            AI 共创与配图
          </button>
        </div>

        <div className={drawerOpen ? "studio-split with-drawer" : "studio-split"}>
          {drawerOpen && (
            <aside className="studio-drawer" aria-label="专题与版本历史">
              <div className="studio-drawer-section">
                <h4>创作产物列表 ({mergedOutputs.length})</h4>
                <div className="workspace-list">
                  {mergedOutputs.map((o) => (
                    <button
                      key={o.id}
                      type="button"
                      className={
                        o.id === record.id
                          ? "studio-outitem active"
                          : "studio-outitem"
                      }
                      onClick={() => {
                        if (o.id === record.id) return;
                        onSelectOutput(o);
                      }}
                    >
                      <span>{o.title}</span>
                      <small>{kinds[o.kind]}</small>
                    </button>
                  ))}
                </div>
              </div>

              <div className="studio-drawer-section">
                <div className="workspace-toolbar">
                  <h4 className="workspace-fill">版本树 ({revisions.length})</h4>
                  {delRevIds.length > 0 && (
                    <button
                      type="button"
                      className="workspace-btn"
                      onClick={deleteSelectedRevisions}
                    >
                      <Trash2 size={13} /> 删 {delRevIds.length}
                    </button>
                  )}
                </div>
                <div className="workspace-list">
                  {revisions
                    .slice()
                    .reverse()
                    .map((rv, idx) => {
                      const verNum = revisions.length - idx;
                      const isCurrent = rv.revision_id === record.revision_id;
                      const isReleased = releases.some(
                        (r) => r.revision_id === rv.revision_id,
                      );
                      const checked = delRevIds.includes(rv.revision_id);
                      return (
                        <div
                          key={rv.revision_id}
                          className={
                            isCurrent ? "studio-revrow active" : "studio-revrow"
                          }
                        >
                          <label className="workspace-inlinecheck">
                            <input
                              type="checkbox"
                              disabled={isCurrent || isReleased}
                              checked={checked}
                              onChange={(e) =>
                                setDelRevIds((prev) =>
                                  e.target.checked
                                    ? [...prev, rv.revision_id]
                                    : prev.filter((x) => x !== rv.revision_id),
                                )
                              }
                            />
                            <strong>v{verNum}</strong>
                            {isCurrent && <StatusPill tone="ok">当前</StatusPill>}
                            {isReleased && <StatusPill tone="warn">定稿</StatusPill>}
                          </label>
                          <small>{date(rv.updated_at)}</small>
                          <div className="workspace-actions">
                            <button
                              type="button"
                              className="workspace-btn"
                              onClick={() => loadRevisionAsDraft(rv.revision_id)}
                            >
                              载入
                            </button>
                            <button
                              type="button"
                              className="workspace-btn"
                              onClick={() => {
                                setFromRev(rv.revision_id);
                                setToRev(record.revision_id);
                                setCanvasTab("diff");
                              }}
                            >
                              对比
                            </button>
                          </div>
                        </div>
                      );
                    })}
                </div>
              </div>
            </aside>
          )}

          <main
            className={
              mobilePane === "canvas" ? "studio-canvas" : "studio-canvas hide-mobile"
            }
          >
            <div className="studio-canvastabs" role="tablist">
              {(
                [
                  ["read", "排版阅读"],
                  ["edit", "编辑正文"],
                  ["diff", "DIFF 对比"],
                  ["figures", `配图 (${figures.length})`],
                  ["audit", "审计与定稿"],
                ] as [CanvasTab, string][]
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  aria-selected={canvasTab === id}
                  className={
                    canvasTab === id ? "workspace-primary" : "workspace-btn"
                  }
                  onClick={() => setCanvasTab(id)}
                >
                  {label}
                </button>
              ))}
              {brief && (
                <button
                  type="button"
                  className="workspace-btn"
                  style={{ marginLeft: "auto" }}
                  onClick={() => setBriefOpen((v) => !v)}
                  title="设置文档类型、核心问题与待补证缺口"
                >
                  契约 · {docTypes.find((d) => d.id === brief.doc_type)?.label || brief.doc_type}
                  {brief.question ? `：${brief.question.slice(0, 14)}${brief.question.length > 14 ? "…" : ""}` : ""}
                </button>
              )}
            </div>

            {brief && briefOpen && (
              <div className="workspace-card" style={{ margin: "0 16px 10px", padding: "12px 14px" }}>
                <div className="workspace-two" style={{ marginBottom: 8 }}>
                  <label>
                    文档用途类型（可在 设置 → 关键词与规则 自定义）
                    <select
                      value={brief.doc_type}
                      onChange={(e) => setBrief({ ...brief, doc_type: e.target.value as OutputDocType })}
                    >
                      {docTypes.map((dt) => (
                        <option key={dt.id} value={dt.id}>{dt.label}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    目标读者与预期决策
                    <input
                      value={brief.audience}
                      onChange={(e) => setBrief({ ...brief, audience: e.target.value })}
                      placeholder="例如：内部专业团队 / 评审专家 / 公开读者"
                    />
                  </label>
                </div>
                <label style={{ display: "block", marginBottom: 8 }}>
                  核心主问题 / 阐述目标
                  <input
                    value={brief.question}
                    onChange={(e) => setBrief({ ...brief, question: e.target.value })}
                    placeholder="这篇文档要回答哪一个具体的专业问题或决策判断？"
                  />
                </label>
                <label style={{ display: "block", marginBottom: 8 }}>
                  待补证缺口与改判条件（主动深挖引擎与独立审计将围绕此核查）
                  <input
                    value={brief.falsifier_and_gaps}
                    onChange={(e) => setBrief({ ...brief, falsifier_and_gaps: e.target.value })}
                    placeholder="例如：待核实核心样本量、关键参数、实验对照或临床终点边界"
                  />
                </label>
                <div className="workspace-actions" style={{ margin: 0 }}>
                  <button type="button" className="workspace-primary" disabled={briefSaving} onClick={() => void saveBrief()}>
                    {briefSaving ? "保存中…" : "保存契约"}
                  </button>
                  <button type="button" className="workspace-btn" onClick={() => setBriefOpen(false)}>收起</button>
                </div>
              </div>
            )}

            <div className="studio-canvasbody">
              {canvasTab === "read" && (
                <div className="studio-reading">
                  <div className="studio-readtip">
                    <span>
                      点击任意段落可锚定供 AI 修改或按 <strong>Ctrl+V</strong> 贴入截图；拖拽配图至段落间隙即可定位插图。
                    </span>
                    {anchorEndLine !== null && (
                      <button
                        type="button"
                        className="workspace-btn"
                        onClick={() => {
                          setAnchorEndLine(null);
                          setSelectedExcerpt("");
                        }}
                      >
                        已锚定第 {anchorEndLine} 行 · 取消
                      </button>
                    )}
                  </div>

                  {mdBlocks.length === 0 ? (
                    <Empty>
                      正文尚为空。请切换到「编辑正文」、拖入配图或使用右侧 AI 共创起草。
                    </Empty>
                  ) : (
                    <>
                      <div
                        className={
                          dropSlotIdx === 0
                            ? "studio-dropslot over"
                            : "studio-dropslot"
                        }
                        onDragOver={(e) => {
                          e.preventDefault();
                          setDropSlotIdx(0);
                        }}
                        onDragLeave={() => setDropSlotIdx(null)}
                        onDrop={(e) => void handleDropOnReadSlot(e, 0)}
                      />
                      {mdBlocks.map((blk, bIdx) => {
                        const isAnchored = anchorEndLine === blk.endLine;
                        return (
                          <div key={blk.id}>
                            <div
                              className={
                                isAnchored
                                  ? "studio-blockwrap anchored"
                                  : "studio-blockwrap"
                              }
                              onClick={() => {
                                if (isAnchored) {
                                  setAnchorEndLine(null);
                                  setSelectedExcerpt("");
                                } else {
                                  setAnchorEndLine(blk.endLine);
                                  setSelectedExcerpt(blk.text);
                                }
                              }}
                              title="点击锚定该段供 AI 修改或按 Ctrl+V 贴图"
                            >
                              {blk.isImage && (
                                <div className="studio-imgbar">
                                  <button
                                    type="button"
                                    className="workspace-btn"
                                    disabled={bIdx === 0}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      moveImageBlock(bIdx, -1);
                                    }}
                                  >
                                    <ArrowUp size={13} /> 上移
                                  </button>
                                  <button
                                    type="button"
                                    className="workspace-btn"
                                    disabled={bIdx === mdBlocks.length - 1}
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      moveImageBlock(bIdx, 1);
                                    }}
                                  >
                                    <ArrowDown size={13} /> 下移
                                  </button>
                                  <button
                                    type="button"
                                    className="workspace-btn"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      removeImageBlock(blk);
                                    }}
                                  >
                                    <Trash2 size={13} /> 移出正文
                                  </button>
                                </div>
                              )}
                              <MarkdownView content={blk.text} />
                            </div>
                            <div
                              className={
                                dropSlotIdx === bIdx + 1
                                  ? "studio-dropslot over"
                                  : "studio-dropslot"
                              }
                              onDragOver={(e) => {
                                e.preventDefault();
                                setDropSlotIdx(bIdx + 1);
                              }}
                              onDragLeave={() => setDropSlotIdx(null)}
                              onDrop={(e) =>
                                void handleDropOnReadSlot(e, blk.endLine)
                              }
                            />
                          </div>
                        );
                      })}
                    </>
                  )}
                </div>
              )}

              {canvasTab === "edit" && (
                <div className="workspace-stack">
                  <p className="workspace-note">
                    提示：支持直接 <strong>Ctrl+V / ⌘+V</strong>{" "}
                    粘贴截图自动上传插图，或从右侧拖入配图到光标位置，<strong>Ctrl+S / ⌘+S</strong> 保存。
                  </p>
                  <textarea
                    ref={editorRef}
                    className="studio-textarea"
                    value={body}
                    onChange={(e) => {
                      setBody(e.target.value);
                      setDirty(true);
                    }}
                    onPaste={handlePasteInEditor}
                    onDrop={handleDropInEditor}
                    onDragOver={(e) => e.preventDefault()}
                    placeholder="在这里撰写或修订 Markdown 正文..."
                  />
                </div>
              )}

              {canvasTab === "diff" && (
                <div className="workspace-stack">
                  <div className="studio-diffcontrols">
                    <label>
                      基准版本
                      <select
                        value={fromRev}
                        onChange={(e) => setFromRev(e.target.value)}
                      >
                        {revisions.map((r, i) => (
                          <option key={r.revision_id} value={r.revision_id}>
                            v{i + 1} · {date(r.updated_at)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      对比版本
                      <select
                        value={toRev}
                        onChange={(e) => setToRev(e.target.value)}
                      >
                        {revisions.map((r, i) => (
                          <option key={r.revision_id} value={r.revision_id}>
                            v{i + 1} · {date(r.updated_at)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <button
                      type="button"
                      className="workspace-btn"
                      disabled={diffBusy}
                      onClick={loadDiff}
                    >
                      <GitCompare size={15} /> {diffBusy ? "比对中..." : "刷新比对"}
                    </button>
                  </div>
                  <div className="studio-diffview">
                    {diffRows.length === 0 ? (
                      <Empty>两版本无差异，或尚未选择不同历史版本。</Empty>
                    ) : (
                      diffRows.map((row, idx) => (
                        <div
                          key={idx}
                          className={`studio-diffrow ${row.op}`}
                        >
                          <span className="studio-diffln">
                            {row.ln_a ?? ""}
                          </span>
                          <span className="studio-diffln">
                            {row.ln_b ?? ""}
                          </span>
                          <pre>
                            {row.op === "delete"
                              ? `- ${row.a}`
                              : row.op === "insert"
                                ? `+ ${row.b}`
                                : row.op === "replace"
                                  ? `- ${row.a}\n+ ${row.b}`
                                  : `  ${row.b}`}
                          </pre>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              )}

              {canvasTab === "figures" && (
                <div className="workspace-stack">
                  <div className="workspace-card" style={{ padding: "12px 14px" }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <div>
                        <strong>AI 视觉结构诊断（文图协同）</strong>
                        <small style={{ display: "block", color: "var(--v5-muted)" }}>
                          通读正文认知卡点，建议最需配图说明的章节并生成 Mermaid 结构图/时序图/状态机（绝不插占位符）。
                        </small>
                      </div>
                      <button
                        type="button"
                        className="workspace-primary"
                        disabled={visualBusy}
                        onClick={() => void diagnoseVisuals()}
                      >
                        <Wand2 size={14} /> {visualBusy ? "诊断生成中…" : "AI 诊断配图节点"}
                      </button>
                    </div>
                    {visualSuggestions.length > 0 && (
                      <div className="workspace-stack" style={{ marginTop: 10 }}>
                        {visualSuggestions.map((sug, idx) => (
                          <div key={idx} className="workspace-noteitem">
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 4 }}>
                              <strong>{sug.title}</strong>
                              <small>建议位置：{sug.target_section} · {sug.diagram_type}</small>
                            </div>
                            <p className="workspace-description" style={{ margin: "2px 0 6px" }}>
                              {sug.rationale}
                            </p>
                            <pre style={{ margin: "0 0 8px", padding: "8px 10px", borderRadius: 8, background: "var(--v5-field)", fontSize: 12, overflowX: "auto" }}>
                              {sug.mermaid_code}
                            </pre>
                            <button
                              type="button"
                              className="workspace-btn"
                              onClick={() => {
                                insertAtCursor(`\n\n### ${sug.title}\n\n\`\`\`mermaid\n${sug.mermaid_code}\n\`\`\`\n`);
                                setNotice(`已将「${sug.title}」结构图插入正文。`);
                              }}
                            >
                              插入结构图到正文
                            </button>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>

                  <input
                    ref={figImportRef}
                    type="file"
                    accept="image/png,image/jpeg,image/webp,image/svg+xml,image/gif"
                    multiple
                    hidden
                    onChange={async (e) => {
                      const files = Array.from(e.target.files || []);
                      for (const f of files) await uploadFigureFile(f);
                      e.target.value = "";
                    }}
                  />
                  <div
                    className={
                      figDragOver
                        ? "studio-uploadzone over"
                        : "studio-uploadzone"
                    }
                    onClick={() => figImportRef.current?.click()}
                    onDragOver={(e) => {
                      e.preventDefault();
                      setFigDragOver(true);
                    }}
                    onDragLeave={() => setFigDragOver(false)}
                    onDrop={async (e) => {
                      e.preventDefault();
                      setFigDragOver(false);
                      const files = Array.from(e.dataTransfer.files || []);
                      for (const f of files) await uploadFigureFile(f);
                    }}
                  >
                    <ImagePlus size={22} />
                    <span>点击选择或拖拽图片到此处上传（PNG / JPG / WebP / SVG / GIF）</span>
                  </div>

                  {figures.length === 0 ? (
                    <Empty>暂无本篇配图。上传后可拖拽插入「排版阅读」或「编辑正文」。</Empty>
                  ) : (
                    <div className="studio-figgrid">
                      {figures.map((fig) => (
                        <div key={fig.name} className="studio-figcard">
                          <img src={fig.path} alt={fig.name} />
                          <strong>{fig.name}</strong>
                          <small>{Math.max(1, Math.round(fig.size / 1024))} KB</small>
                          <div className="workspace-actions">
                            <button
                              type="button"
                              className="workspace-btn"
                              onClick={() => {
                                insertAtCursor(`\n![${fig.name}](${fig.path})\n`);
                                setNotice(`已插入配图 ${fig.name}`);
                              }}
                            >
                              插入正文
                            </button>
                            <button
                              type="button"
                              className="workspace-btn"
                              onClick={async () => {
                                await api(
                                  `/outputs/${encodeURIComponent(outputId)}/figures/${encodeURIComponent(fig.name)}`,
                                  { method: "DELETE" },
                                );
                                setFigures((prev) =>
                                  prev.filter((x) => x.name !== fig.name),
                                );
                              }}
                            >
                              删除
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {canvasTab === "audit" && (
                <StudioActions
                  record={record}
                  disabled={dirty || busy}
                  pinnedContext={pinnedRefs.map((p) => `[${p.title}] ${p.summary}`).join("\n")}
                  modelUid={selectedModelUid}
                  onReviseFromAudit={(instruction) => {
                    setDockMode("ai");
                    setMobilePane("dock");
                    void sendChat(instruction, "revise");
                  }}
                  onHuntGap={(gapQuery) => {
                    setDockMode("evidence");
                    setMobilePane("dock");
                    void huntOutputGaps(gapQuery);
                  }}
                />
              )}
            </div>
          </main>

          <aside
            className={
              mobilePane === "dock" ? "studio-dock" : "studio-dock hide-mobile"
            }
          >
            <div className="studio-dockhead">
              <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                <button
                  type="button"
                  className={dockMode === "ai" ? "workspace-primary" : "workspace-btn"}
                  onClick={() => setDockMode("ai")}
                >
                  <Sparkles size={14} /> AI 助手
                </button>
                <button
                  type="button"
                  className={dockMode === "evidence" ? "workspace-primary" : "workspace-btn"}
                  onClick={() => setDockMode("evidence")}
                >
                  关联智库 ({dockRelated.length})
                </button>
              </div>
              <div className="workspace-actions">
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={openPrompts ?? openSettings}
                  title="微调领域共创与审计提示词"
                >
                  领域提示词
                </button>
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={openSettings}
                  title="前往模型设置"
                >
                  <Settings size={14} />
                </button>
              </div>
            </div>

            {dockMode === "evidence" && (
              <div className="studio-chat" style={{ padding: "10px 12px", overflowY: "auto", flex: 1 }}>
                <div style={{ display: "flex", gap: 6, marginBottom: 8 }}>
                  <input
                    value={dockSearch}
                    onChange={(e) => setDockSearch(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        recallVaultForDraft(dockSearch || `${title} ${body.slice(0, 260)}`);
                      }
                    }}
                    placeholder="搜智库全库资料，或留空按草稿重召回…"
                    style={{
                      flex: 1,
                      borderRadius: 8,
                      border: "1px solid var(--v5-line)",
                      background: "var(--v5-field)",
                      color: "var(--v5-text)",
                      padding: "5px 9px",
                      fontSize: 12,
                    }}
                  />
                  <button
                    type="button"
                    className="v5-btn soft"
                    disabled={dockSearching}
                    onClick={() => recallVaultForDraft(dockSearch || `${title} ${body.slice(0, 260)}`)}
                  >
                    {dockSearching ? "召回中…" : "检索"}
                  </button>
                </div>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, marginBottom: 8 }}>
                  <span style={{ fontSize: 12, color: "var(--v5-muted)" }}>
                    全库召回 {dockRelated.length} 篇强关联资料
                  </span>
                  <button
                    type="button"
                    className="v5-btn primary"
                    style={{ padding: "4px 10px", fontSize: 11.5 }}
                    disabled={deepHunting}
                    onClick={() => void huntOutputGaps()}
                  >
                    <Radar size={13} /> {deepHunting ? "深挖补证中…" : "针对本文缺口深挖"}
                  </button>
                </div>

                {deepFindings.filter((f) => f.status !== "dismissed").length > 0 && (
                  <div style={{ marginBottom: 10 }}>
                    <strong style={{ fontSize: 12, color: "var(--v5-mica-strong)", display: "block", marginBottom: 6 }}>
                      本文定向深挖新证据 ({deepFindings.filter((f) => f.status !== "dismissed").length})
                    </strong>
                    {deepFindings
                      .filter((f) => f.status !== "dismissed")
                      .map((f) => (
                        <div key={f.id} className="workspace-card" style={{ padding: "9px 11px", marginBottom: 8 }}>
                          <b style={{ fontSize: 12.5, display: "block", marginBottom: 3 }}>
                            <a href={f.url} target="_blank" rel="noreferrer">{f.title}</a>
                          </b>
                          <small style={{ color: "var(--v5-muted)", display: "block", marginBottom: 4 }}>
                            {f.impact} · {f.source} {f.key_params ? `· ${f.key_params}` : ""}
                          </small>
                          <small style={{ display: "block", marginBottom: 6 }}>{f.summary}</small>
                          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                            {f.status !== "kept" && (
                              <button
                                type="button"
                                className="v5-btn primary"
                                style={{ padding: "3px 9px", fontSize: 11.5 }}
                                onClick={async () => {
                                  await api(`/deep-intel/${encodeURIComponent(f.id)}/keep`, { method: "POST", body: JSON.stringify({}) });
                                  setDeepFindings((prev) => prev.map((x) => (x.id === f.id ? { ...x, status: "kept" } : x)));
                                  setNotice(`已将「${f.title}」存入智库。`);
                                }}
                              >
                                存入智库
                              </button>
                            )}
                            <button
                              type="button"
                              className="v5-btn"
                              style={{ padding: "3px 9px", fontSize: 11.5 }}
                              onClick={() =>
                                void insertEvidenceCitation(
                                  "signal_cluster",
                                  f.id,
                                  f.title,
                                  f.summary,
                                  `${f.source} · ${f.url}`,
                                )
                              }
                            >
                              ＋ 插入引用
                            </button>
                          </div>
                        </div>
                      ))}
                  </div>
                )}

                <strong style={{ fontSize: 12, color: "var(--v5-mica-strong)", display: "block", marginBottom: 6 }}>
                  与当前草稿强关联的智库核心资料 ({dockRelated.length})
                </strong>
                {dockRelated.map((d) => {
                  const isPinned = pinnedRefs.some((p) => p.target_type === d.target_type && p.id === d.id);
                  return (
                    <div key={`${d.target_type}:${d.id}`} className="workspace-card" style={{ padding: "9px 11px", marginBottom: 8 }}>
                      <b style={{ fontSize: 12.5, display: "block", marginBottom: 3 }}>{d.title}</b>
                      <small style={{ color: "var(--v5-muted)", display: "block", marginBottom: 6 }}>
                        {d.reason} · {d.domain}
                      </small>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        <button
                          type="button"
                          className={`v5-btn ${isPinned ? "primary" : "soft"}`}
                          style={{ padding: "3px 9px", fontSize: 11.5 }}
                          onClick={() => togglePinned(d)}
                        >
                          {isPinned ? "✓ 已钉选供 AI 参考" : "📌 钉选供 AI 参考"}
                        </button>
                        <button
                          type="button"
                          className="v5-btn"
                          style={{ padding: "3px 9px", fontSize: 11.5 }}
                          onClick={() =>
                            void insertEvidenceCitation(
                              d.target_type === "knowledge_page" ? "knowledge_page" : "signal_cluster",
                              d.id,
                              d.title,
                              d.summary || d.title,
                              `${d.domain} · ${d.reason}`,
                            )
                          }
                        >
                          ＋ 插入引用
                        </button>
                      </div>
                    </div>
                  );
                })}

                {dockSignals.length > 0 && (
                  <>
                    <strong style={{ fontSize: 12, color: "var(--v5-mica-strong)", display: "block", margin: "12px 0 6px" }}>
                      今日高价值信号
                    </strong>
                    {dockSignals.slice(0, 5).map((sig) => (
                      <div key={sig.id} className="workspace-card" style={{ padding: "9px 11px", marginBottom: 8 }}>
                        <b style={{ fontSize: 12.5, display: "block", marginBottom: 3 }}>{sig.title}</b>
                        <small style={{ color: "var(--v5-muted)", display: "block", marginBottom: 6 }}>
                          {sig.why_you} · 价值分 {sig.score.toFixed(1)}
                        </small>
                        <button
                          type="button"
                          className="v5-btn soft"
                          style={{ padding: "3px 9px", fontSize: 11.5 }}
                          onClick={() =>
                            void insertEvidenceCitation(
                              "signal_cluster",
                              sig.id,
                              sig.title,
                              sig.summary,
                              `${sig.domain} · ${sig.members[0]?.url || ""}`,
                            )
                          }
                        >
                          ＋ 插入引用
                        </button>
                      </div>
                    ))}
                  </>
                )}
              </div>
            )}

            {dockMode === "ai" && (
              <>
            {pinnedRefs.length > 0 && (
              <div className="v5-pinned-bar">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                  <small style={{ fontWeight: 700, color: "var(--v5-mica-strong)" }}>
                    已钉选 {pinnedRefs.length} 篇智库资料供 AI 参照写作
                  </small>
                  <button
                    type="button"
                    className="workspace-text"
                    style={{ fontSize: 11.5, padding: 0 }}
                    onClick={() => setDockMode("evidence")}
                  >
                    增减资料
                  </button>
                </div>
                <div style={{ display: "flex", gap: 5, flexWrap: "wrap" }}>
                  {pinnedRefs.map((p) => (
                    <span key={`${p.target_type}:${p.id}`} className="v5-badge mica">
                      {p.title.slice(0, 18)}{p.title.length > 18 ? "…" : ""}
                      <button
                        type="button"
                        onClick={() => togglePinned(p)}
                        aria-label={`取消钉选 ${p.title}`}
                        style={{ background: "none", border: 0, color: "inherit", padding: "0 0 0 3px", cursor: "pointer" }}
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              </div>
            )}
            <div className="workspace-actions" style={{ padding: "6px 12px 0" }}>
              <button
                type="button"
                className={chatMode === "discuss" ? "workspace-primary" : "workspace-btn"}
                onClick={() => setChatMode("discuss")}
              >
                讨论
              </button>
              <button
                type="button"
                className={chatMode === "revise" ? "workspace-primary" : "workspace-btn"}
                onClick={() => setChatMode("revise")}
              >
                一键改稿
              </button>
            </div>

            <div className="studio-modelbar">
              <select
                value={selectedModelUid}
                onChange={(e) => setSelectedModelUid(e.target.value)}
                aria-label="选择共创模型"
              >
                {poolModels.length === 0 ? (
                  <option value="">尚未启用模型（点击右侧齿轮配置）</option>
                ) : (
                  poolModels.map((m) => (
                    <option key={m.uid} value={m.uid}>
                      {modelChoiceLabel(m, poolModels)}
                      {m.is_private_boundary ? " [私有边界]" : ""}
                    </option>
                  ))
                )}
              </select>
              <label
                className="workspace-inlinecheck"
                title="仅剥离人物画像中的私有约束字段；若文稿已绑定 local_only 资料则仍受 P01 硬拦截"
              >
                <input
                  type="checkbox"
                  checked={stripPrivate}
                  onChange={(e) => setStripPrivate(e.target.checked)}
                />
                剥离人物私有约束后再发送
              </label>
            </div>

            {selectedExcerpt && (
              <div className="studio-excerpt">
                <span>已锚定段落：{selectedExcerpt.slice(0, 72)}…</span>
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() => setSelectedExcerpt("")}
                >
                  清除
                </button>
              </div>
            )}

            <div className="studio-chatlist">
              {chatMsgs.length === 0 ? (
                <div className="workspace-stack">
                  <p className="workspace-note">
                    选择快捷指令或输入修改需求；切换「一键改稿」将直接生成并保存新版本供 DIFF 比对。
                  </p>
                  {STARTER_PROMPTS.map((sp) => (
                    <button
                      key={sp}
                      type="button"
                      className="workspace-btn"
                      onClick={() => sendChat(sp)}
                    >
                      {sp}
                    </button>
                  ))}
                </div>
              ) : (
                chatMsgs.map((m) => (
                  <div key={m.id} className={`studio-bubble ${m.role}`}>
                    <div className="studio-bubblemeta">
                      <span>{m.role === "user" ? "我" : m.model || "助手"}</span>
                      {m.duration_ms > 0 && <small>{m.duration_ms}ms</small>}
                    </div>
                    {m.role === "user" ? (
                      <MarkdownView content={m.content} compact allowRemoteImages={false} />
                    ) : (
                      <MarkdownView content={m.content} compact />
                    )}
                    {m.role === "assistant" && (
                      <div className="workspace-actions">
                        <button
                          type="button"
                          className="workspace-btn"
                          disabled={chatBusy}
                          onClick={() =>
                            void sendChat(
                              `请严格采纳以下共创方案，改写当前文稿并生成新版本：\n\n${m.content}`,
                              "revise",
                            )
                          }
                        >
                          <Wand2 size={12} /> 按此建议改稿出新版
                        </button>
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={() => {
                            insertAtCursor(`\n${m.content}\n`);
                            setNotice("已插入到当前文稿光标处。");
                          }}
                        >
                          插入正文
                        </button>
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={() => {
                            setBody(m.content);
                            setDirty(true);
                            setCanvasTab("edit");
                          }}
                        >
                          设为草稿
                        </button>
                      </div>
                    )}
                  </div>
                ))
              )}
              <div ref={chatBottomRef} />
            </div>

            <div className="studio-composer">
              <textarea
                rows={3}
                value={chatInput}
                onChange={(e) => setChatInput(e.target.value)}
                onKeyDown={(e) => {
                  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                    e.preventDefault();
                    sendChat();
                  }
                }}
                placeholder={
                  chatMode === "revise"
                    ? "输入改稿要求（Ctrl+Enter 发送并生成新版本）..."
                    : "与 AI 讨论观点、结构或润色段落（Ctrl+Enter 发送）..."
                }
              />
              <div className="workspace-actions">
                <button
                  type="button"
                  className="workspace-primary workspace-fill"
                  disabled={chatBusy || !chatInput.trim()}
                  onClick={() => sendChat()}
                >
                  <Send size={14} />{" "}
                  {chatBusy
                    ? "生成中..."
                    : chatMode === "revise"
                      ? "生成修订版"
                      : "发送讨论"}
                </button>
                {chatMsgs.length > 0 && (
                  <button
                    type="button"
                    className="workspace-btn"
                    onClick={clearChat}
                  >
                    清空
                  </button>
                )}
              </div>
            </div>

            <div className="studio-figstrip">
              <div className="workspace-toolbar">
                <small className="workspace-fill">拖入画布或点击插图 ({figures.length})</small>
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() => figImportRef.current?.click()}
                >
                  <ImagePlus size={13} /> 上传
                </button>
              </div>
              <div className="studio-figstrip-list">
                {figures.map((fig) => (
                  <div
                    key={fig.name}
                    className="studio-figthumb"
                    draggable
                    onDragStart={(e) => {
                      e.dataTransfer.setData(
                        "application/x-mica-figure",
                        `![${fig.name}](${fig.path})`,
                      );
                      e.dataTransfer.setData(
                        "application/x-mica-figjson",
                        JSON.stringify(fig),
                      );
                    }}
                    onClick={() => insertAtCursor(`\n![${fig.name}](${fig.path})\n`)}
                    title={`点击或拖拽插入 ${fig.name}`}
                  >
                    <img src={fig.path} alt={fig.name} />
                    <span>{fig.name}</span>
                  </div>
                ))}
              </div>
            </div>
              </>
            )}
          </aside>
        </div>
      </div>

      {wxModalOpen && (
        <Modal title="一键推送到微信公众号草稿箱" close={() => !wxBusy && setWxModalOpen(false)}>
          <div className="workspace-form">
            <p className="workspace-note" style={{ margin: 0 }}>
              自动将当前文稿转为微信兼容内联排版 HTML，并受 P01 隐私边界保护。
            </p>
            {(!wxCfg?.app_id || !wxCfg?.secret_configured) && (
              <div className="v5-focus-banner">
                <span>首次使用需绑定微信公众号凭证（仅加密存本机 .secrets.json）</span>
                <div className="workspace-two" style={{ marginTop: 8 }}>
                  <label>
                    公众号 AppID
                    <input value={wxAppId} onChange={(e) => setWxAppId(e.target.value)} placeholder="wx..." />
                  </label>
                  <label>
                    AppSecret
                    <input type="password" value={wxSecret} onChange={(e) => setWxSecret(e.target.value)} placeholder="输入 AppSecret" />
                  </label>
                </div>
                <button
                  type="button"
                  className="workspace-btn"
                  style={{ marginTop: 6 }}
                  disabled={wxBusy || !wxAppId.trim() || !wxSecret.trim()}
                  onClick={async () => {
                    setWxBusy(true);
                    setError("");
                    try {
                      const saved = await api<WeChatMPConfig>("/settings/wechat", {
                        method: "PUT",
                        body: JSON.stringify({
                          app_id: wxAppId,
                          app_secret: wxSecret,
                          author: wxAuthor,
                          default_thumb_media_id: wxThumbId,
                        }),
                      });
                      setWxCfg(saved);
                      setWxSecret("");
                      setNotice("公众号凭证已保存到本机。");
                    } catch (err) {
                      setError(message(err));
                    } finally {
                      setWxBusy(false);
                    }
                  }}
                >
                  保存公众号凭证
                </button>
              </div>
            )}
            <div className="workspace-two">
              <label>
                文章标题
                <input value={title} maxLength={64} onChange={(e) => setTitle(e.target.value)} />
              </label>
              <label>
                作者署名
                <input value={wxAuthor} maxLength={16} onChange={(e) => setWxAuthor(e.target.value)} placeholder="可选" />
              </label>
            </div>
            <label>
              文章摘要（最多 120 字，留空自动提取）
              <input value={wxDigest} maxLength={120} onChange={(e) => setWxDigest(e.target.value)} />
            </label>
            <div className="workspace-two">
              <label>
                封面图 Media ID（若勾选首图且已上传配图可留空）
                <input value={wxThumbId} onChange={(e) => setWxThumbId(e.target.value)} placeholder="永久图片素材 media_id" />
              </label>
              <label className="workspace-inlinecheck" style={{ alignSelf: "end", paddingBottom: 8 }}>
                <input type="checkbox" checked={wxUseFirstFig} onChange={(e) => setWxUseFirstFig(e.target.checked)} />
                无 Media ID 时自动上传本文首张配图作封面（当前 {figures.length} 张）
              </label>
            </div>
            <label className="workspace-inlinecheck">
              <input type="checkbox" checked={wxConfirmPublic} onChange={(e) => setWxConfirmPublic(e.target.checked)} />
              我确认本文不含 `local_only` 机密约束，允许推送到微信公众号草稿箱
            </label>
            {wxResult && (
              <p className="workspace-banner" role="status">
                ✓ 已成功写入微信公众号草稿箱！media_id：{wxResult.media_id}（请到公众号后台「内容与互动 → 草稿箱」核对预览并群发）
              </p>
            )}
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button
                type="button"
                className="workspace-primary"
                disabled={wxBusy || !wxConfirmPublic}
                onClick={async () => {
                  if (dirty) await saveDraft();
                  setWxBusy(true);
                  setError("");
                  try {
                    const pushed = await api<{ media_id: string; pushed_at: string }>(
                      `/outputs/${encodeURIComponent(outputId)}/wechat-draft`,
                      {
                        method: "POST",
                        body: JSON.stringify({
                          title,
                          author: wxAuthor,
                          digest: wxDigest,
                          thumb_media_id: wxThumbId,
                          use_first_figure: wxUseFirstFig,
                          confirm_public: wxConfirmPublic,
                          strip_private: true,
                        }),
                      },
                    );
                    setWxResult(pushed);
                  } catch (err) {
                    setError(message(err));
                  } finally {
                    setWxBusy(false);
                  }
                }}
              >
                <Send size={14} /> {wxBusy ? "正在排版并推送…" : "一键推送到公众号草稿箱"}
              </button>
              <button type="button" className="workspace-btn" disabled={wxBusy} onClick={() => setWxModalOpen(false)}>
                关闭
              </button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
