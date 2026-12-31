import { deliveryLabel, inFlight, PipelineControls, PipelineRuns, usePipelinePreview, type PipelineState } from "./PipelineReport";
import { useAsyncAction } from "./useAsyncAction";
import { createPortal } from "react-dom";
import { TechnicalReadingWorkbench } from "./TechnicalReading";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ClipboardEvent as ReactClipboardEvent, DragEvent } from "react";
import {
  Image as ImageIcon,
  Lock,
  Presentation,
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  BookmarkCheck,
  Check,
  ChevronsUpDown,
  Download,
  ExternalLink,
  FileUp,
  GitCompare,
  History,
  ImagePlus,
  MoreHorizontal,
  PencilLine,
  Radar,
  RefreshCw,
  Save,
  Send,
  Share2,
  Sparkles,
  Square,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import { ApiError, api, date, kinds, message, streamSse } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { StudioDeepHuntCard, isHunting, type DeepHuntRun, type DeepHuntStep } from "./StudioDeepHuntCard";
import { modelChoiceLabel } from "./modelPool";
import {
  MarkdownView,
  splitMarkdownBlocks,
  type MarkdownBlock,
} from "./MarkdownView";
import { libraryPdfUrl } from "./PdfOriginal";
import type {
  ChannelVariant,
  DeepIntelFinding,
  DomainDocTypeConfig,
  FigureItem,
  ModelPoolEntry,
  ModelPoolResponse,
  Output,
  OutputBrief,
  OutputDocType,
  OutputReference,
  RelatedDoc,
  SignalCluster,
  StudioChatMessage,
  WeChatMPConfig,
} from "./types";
import { SharedFigureLibrary } from "./SharedFigureLibrary";
import type { Hunt, Review, Selection as EvidenceSelection } from "./StudioEvidence";
import { StudioActions, type Audit, type Release } from "./StudioActions";
import { CUSTOM_PPT_SKILL, PptGenerateModal, StudioPptPreview, sortPptSkills } from "./StudioPptPreview";
import type { PptEngine, PptSkillMeta, PresentationStatus } from "./StudioPptPreview";
import { VersionCompareView } from "./VersionCompareView";
import { MultiPlatformSyncModal } from "./MultiPlatformSyncModal";
import { getSyncAccounts, isWechatsyncReady, type WechatsyncAccount } from "./wechatsync";
import { Empty, FullscreenButton, LocalBadge, Modal, StatusPill, WorkspaceDetail, confirmDialog, useElapsedSeconds, useFullscreen, withLocalConfirm } from "./ui";

type CanvasView =
  | "read"
  | "edit"
  | "diff"
  | "ppt"
  | "stage_audit"
  | "stage_finalize"
  | "stage_publish";
type AiPipelinePhase = "idle" | "drafting" | "auditing" | "finalizing" | "error";
type RevisionRow = Output & { body_sha256: string };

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

type ReviseCardMeta = {
  from_rev: string;
  to_rev: string;
  from_ver: string;
  to_ver: string;
  added: number;
  removed: number;
  scope: "local" | "full";
};

function parseReviseCard(content: string): ReviseCardMeta | null {
  const marker = "<!--mica-revise:";
  const start = content.indexOf(marker);
  if (start < 0) return null;
  const end = content.indexOf("-->", start + marker.length);
  if (end < 0) return null;
  try {
    const meta = JSON.parse(content.slice(start + marker.length, end)) as ReviseCardMeta;
    if (!meta || !meta.from_rev || !meta.to_rev) return null;
    return meta;
  } catch {
    return null;
  }
}

function formatDuration(ms: number): string {
  if (ms < 1000) return `${ms}ms`;
  const sec = ms / 1000;
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const rem = Math.round(sec % 60);
  return rem ? `${Math.floor(sec / 60)}m ${rem}s` : `${Math.floor(sec / 60)}m`;
}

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
  pipeline,
  output,
  active,
  allOutputs,
  onSelectOutput,
  close,
  updated,
  onDirtyChange,
  settingsVersion = 0,
}: {
  pipeline: PipelineState;
  output: Output;
  active: boolean;
  allOutputs: Output[];
  onSelectOutput: (o: Output) => void;
  close: () => void;
  updated: () => void;
  onDirtyChange: (id: string, dirty: boolean) => void;
  settingsVersion?: number;
}) {
  const [record, setRecord] = useState<Output>(output);
  const [title, setTitle] = useState(output.title);
  const [draftBody, setBody] = useState("");
  const [draftReady, setDraftReady] = useState(false);
  const [dirty, setDraftDirty] = useState(false);
  const draftEdit = useRef({ dirty: false, version: 0 });
  const bundleRequest = useRef(0);
  const setDirty = useCallback((value: boolean) => {
    draftEdit.current = { dirty: value, version: draftEdit.current.version + 1 };
    setDraftDirty(value);
  }, []);
  const [savedAt, setSavedAt] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const actions = useAsyncAction(setError);
  const [notice, setNotice] = useState("");

  const [selectedView, setCanvasView] = useState<CanvasView>(() =>
    (output.author_mode || "manual") === "ai" ? "read" : "edit",
  );
  const [mobilePane, setMobilePane] = useState<"canvas" | "dock">("canvas");

  // 版本对比与发布状态
  const [revisions, setRevisions] = useState<RevisionRow[]>([]);
  const [releases, setReleases] = useState<Release[]>([]);
  const [audit, setAudit] = useState<Audit | null>(null);
  const [historyLoading, setHistoryLoading] = useState(true);
  const currentAudit = audit?.revision_id === record.revision_id ? audit : null;
  const auditStatus = currentAudit?.status;
  const [fromRev, setFromRev] = useState("");
  const [toRev, setToRev] = useState("");
  const [actionsRefreshTick, setActionsRefreshTick] = useState(0);

  // AI 撰稿流式流水线状态
  const [aiPhase, setAiPhase] = useState<AiPipelinePhase>("idle");
  const [streamPreview, setStreamPreview] = useState("");
  const body = aiPhase === "drafting" ? streamPreview : draftBody;
  const [aiStreamModel, setAiStreamModel] = useState("");
  const [aiPipelineError, setAiPipelineError] = useState("");

  // 多平台渠道发布状态
  const [variants, setVariants] = useState<ChannelVariant[]>([]);
  const [selChannel, setSelChannel] = useState<ChannelVariant["channel"]>("wechat_official_account");
  const [variantBusy, setVariantBusy] = useState("");
  const [variantAccountLabel, setVariantAccountLabel] = useState<Record<string, string>>({});
  const [variantPreview, setVariantPreview] = useState<{ title: string; safe_html: string } | null>(null);

  // 配图、拖拽与截图插入
  const [figures, setFigures] = useState<FigureItem[]>([]);
  const [figTab, setFigTab] = useState<"own" | "shared">("own");
  const [draggingFigure, setDraggingFigure] = useState<FigureItem | null>(null);
  const [draggingExternal, setDraggingExternal] = useState(false);
  const [dropSlotIdx, setDropSlotIdx] = useState<number | null>(null);
  const [anchorEndLine, setAnchorEndLine] = useState<number | null>(null);

  // 右侧工作台：AI 助手 / 关联智库 / 配图
  const [poolModels, setPoolModels] = useState<ModelPoolEntry[]>([]);
  const [poolApps, setPoolApps] = useState<Record<string, string[]>>({});
  const [poolActiveUid, setPoolActiveUid] = useState("");
  const [selectedModelUid, setSelectedModelUid] = useState("");
  const [chatMsgs, setChatMsgs] = useState<StudioChatMessage[]>([]);
  const [chatInput, setChatInput] = useState("");
  const [chatBusy, setChatBusy] = useState(false);
  const [selectedExcerpt, setSelectedExcerpt] = useState("");
  const [dockMode, setDockMode] = useState<"ai" | "evidence" | "figures">("ai");
  const [boundRefs, setBoundRefs] = useState<OutputReference[]>([]);
  const [dockSignals, setDockSignals] = useState<SignalCluster[]>([]);
  const [dockRelated, setDockRelated] = useState<RelatedDoc[]>([]);
  const [dockSearch, setDockSearch] = useState("");
  const [readingRef, setReadingRef] = useState<{ type: "knowledge_page" | "item"; id: string } | null>(null);
  const [dockSearching, setDockSearching] = useState(false);
  const [refsBusy, setRefsBusy] = useState(false);

  // 通用文档契约 Brief、本文主动深挖与 AI 视觉诊断
  const [brief, setBrief] = useState<OutputBrief | null>(null);
  const [docTypes, setDocTypes] = useState<DomainDocTypeConfig[]>(DEFAULT_DOC_TYPES);
  const [briefOpen, setBriefOpen] = useState(false);
  const [briefSaving, setBriefSaving] = useState(false);
  const [deepFindings, setDeepFindings] = useState<DeepIntelFinding[]>([]);
  const [huntRuns, setHuntRuns] = useState<DeepHuntRun[]>([]);
  const deepHunting = huntRuns.some(isHunting);
  const [keepingFindingId, setKeepingFindingId] = useState("");

  const [pptStatus, setPptStatus] = useState<PresentationStatus | null>(null);
  const [pptSkills, setPptSkills] = useState<PptSkillMeta[]>([]);
  const [pptDraftEngine, setPptDraftEngine] = useState<PptEngine>("notebooklm");
  const [pptDraftSkill, setPptDraftSkill] = useState<string>("default_deck");
  const [pptCustomPrompt, setPptCustomPrompt] = useState<string>("");
  const [pptBusy, setPptBusy] = useState(false);
  const [pptModalForce, setPptModalForce] = useState<boolean | null>(null);
  const [fullscreen, setFullscreen] = useFullscreen(active);
  const pptEndpoint = `/outputs/${encodeURIComponent(output.id)}/ppt`;

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    void api<PresentationStatus>(pptEndpoint, { signal: controller.signal })
      .then((status) => {
        if (!controller.signal.aborted) {
          setPptStatus(status);
          if (status.engine || status.default_engine) {
            setPptDraftEngine((status.engine || status.default_engine) as PptEngine);
          }
          if (status.skill_name || status.default_skill_name) {
            setPptDraftSkill(status.skill_name || status.default_skill_name || "default_deck");
          }
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, [active, pptEndpoint, settingsVersion, record.revision_id]);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    void api<{ slots?: { ppt?: PptSkillMeta[] } }>("/skills?slot=ppt", { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted && res.slots?.ppt) {
          setPptSkills(sortPptSkills(res.slots.ppt));
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, [active]);

  // 已有成品时切到画布的「演讲 PPT」页签阅读，不弹窗
  const showPpt = () => {
    setCanvasView("ppt");
    setMobilePane("canvas");
  };

  const generatePpt = async (
    force = false,
    skillName?: string,
    engine?: PptEngine,
    customPrompt?: string,
  ) => {
    if (pptBusy) return;
    setPptBusy(true);
    setNotice("");
    setError("");
    const op = newAiOperation();
    pptOp.current = op;
    try {
      if (!pptStatus && !force) {
        const status = await api<PresentationStatus>(pptEndpoint);
        setPptStatus(status);
        if (status.decks.length > 0) showPpt();
        return;
      }
      if (dirty) {
        setError("请先保存正文，再生成演讲 PPT。");
        return;
      }
      const trimmedPrompt = (customPrompt ?? pptCustomPrompt).trim();
      const { result: res } = await withLocalConfirm((allowLocal) =>
        api<{
          message: string;
          decks: PresentationStatus["decks"];
          stale?: boolean;
          skill_name?: string;
          default_skill_name?: string;
          engine?: PptEngine;
          default_engine?: PptEngine;
        }>(
          pptEndpoint,
          {
            method: "POST",
            body: JSON.stringify({
              force,
              revision_id: record.revision_id,
              allow_local: allowLocal,
              ...(skillName ? { skill_name: skillName } : {}),
              ...(engine ? { engine } : {}),
              ...(skillName === CUSTOM_PPT_SKILL && trimmedPrompt ? { prompt: trimmedPrompt } : {}),
            }),
            timeoutMs: 1800000, signal: op.controller.signal, operation: op.operation,
          },
        ),
      );
      setPptStatus((prev) => ({
        generation_enabled: prev?.generation_enabled ?? true,
        decks: res.decks,
        stale: Boolean(res.stale),
        skill_name: res.skill_name ?? prev?.skill_name,
        default_skill_name: res.default_skill_name ?? prev?.default_skill_name,
        engine: res.engine ?? prev?.engine,
        default_engine: res.default_engine ?? prev?.default_engine,
      }));
      if (res.engine) setPptDraftEngine(res.engine);
      if (res.skill_name) setPptDraftSkill(res.skill_name);
      showPpt();
      setNotice(res.message);
    } catch (e) {
      // 用户点了停止：NotebookLM 子进程已被结束，没有成品也不算错误。
      if (isStopped(op)) return;
      const msg = message(e);
      // 未接入 / 未登录：引导去设置页的三步向导，而不是只甩一句报错
      if (/尚未接入|未找到 notebooklm|未启用/.test(msg)) {
        setError(`${msg} → 前往「设置 → 创作台 → 演讲 PPT」`);
      } else {
        setError(msg);
      }
    } finally {
      if (pptOp.current === op) pptOp.current = null;
      setPptBusy(false);
    }
  };

  const openPpt = async () => {
    if (pptBusy) return;
    if (pptStatus?.decks.length) {
      showPpt();
      return;
    }
    if (!pptStatus) {
      try {
        const status = await api<PresentationStatus>(pptEndpoint);
        setPptStatus(status);
        if (status.engine || status.default_engine) {
          setPptDraftEngine((status.engine || status.default_engine) as PptEngine);
        }
        if (status.skill_name || status.default_skill_name) {
          setPptDraftSkill(status.skill_name || status.default_skill_name || "default_deck");
        }
        if (status.decks.length > 0) {
          showPpt();
          return;
        }
      } catch (e) {
        setError(message(e));
        return;
      }
    }
    setPptModalForce(false);
  };

  // 顶栏下拉（切换稿件 / 更多操作），点击外部或按 Esc 自动收起
  const [openMenu, setOpenMenu] = useState<"more" | "switch" | null>(null);
  const moreRef = useRef<HTMLDivElement | null>(null);
  const switchRef = useRef<HTMLDivElement | null>(null);
  const [expandedMsgs, setExpandedMsgs] = useState<Record<string, boolean>>({});
  useEffect(() => {
    if (!openMenu) return;
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (!moreRef.current?.contains(target) && !switchRef.current?.contains(target)) setOpenMenu(null);
    };
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") setOpenMenu(null);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [openMenu]);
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
  const [wxDeleting, setWxDeleting] = useState(false);
  const [wxEditCreds, setWxEditCreds] = useState(false);
  const [wxStatus, setWxStatus] = useState<{ ok: boolean; text: string; retryToken?: string } | null>(null);
  const [wxResult, setWxResult] = useState<{ media_id: string; pushed_at: string; reused?: boolean } | null>(null);
  const [syncModalOpen, setSyncModalOpen] = useState(false);
  const [syncAccountsPromise, setSyncAccountsPromise] = useState<Promise<WechatsyncAccount[]> | null>(null);

  const editorRef = useRef<HTMLTextAreaElement | null>(null);
  const mdImportRef = useRef<HTMLInputElement | null>(null);
  const figImportRef = useRef<HTMLInputElement | null>(null);
  const chatBottomRef = useRef<HTMLDivElement | null>(null);
  // 工坊里几条 AI 调用各自的停止句柄：流水线（撰稿流 + 审计）、改稿对话、定向深挖、演讲 PPT。
  const pipelineOp = useRef<AiOperation | null>(null);
  const chatOp = useRef<AiOperation | null>(null);
  const deepOp = useRef<AiOperation | null>(null);
  const pptOp = useRef<AiOperation | null>(null);
  const aiAutoStartedRef = useRef<string>("");

  const outputId = output.id;
  const authorMode = record.author_mode || "manual";
  const isAiLocked = authorMode === "ai" && releases.length === 0;
  const currentRelease = !dirty && releases.find((r) => r.revision_id === record.revision_id);
  const needsRelease = authorMode === "ai" && !currentRelease;
  // 仅标题被改（用于输入框高亮提示「待保存的重命名」）
  const titleDirty = title.trim() !== (record.title || "").trim();
  const task = pipeline.runs.find(t => t.output_id === outputId);
  const preview = usePipelinePreview(active ? task : undefined, pipeline.refresh);
  const liveText = preview?.text;
  const canvasView = liveText ? "edit" : selectedView;
  const editorBody = liveText || body;
  useEffect(() => {
    const editor = editorRef.current;
    if (liveText && editor) editor.scrollTop = editor.scrollHeight;
  }, [liveText]);
  const background = inFlight(task);
  const paused = task?.status === "needs_attention";
  const cancelled = task?.status === "cancelled";
  const isAiStreaming = background || aiPhase === "drafting";
  const isAiBusy = aiPhase === "drafting" || aiPhase === "auditing" || aiPhase === "finalizing";
  const aiElapsedSec = useElapsedSeconds(isAiBusy || chatBusy);
  const writingModelLabel = useMemo(() => {
    const raw = (aiPhase === "drafting" && aiStreamModel) || selectedModelUid || poolApps.writing?.[0] || poolActiveUid || "";
    const hit = raw ? poolModels.find((m) => m.uid === raw || m.model_id === raw || m.label === raw) : undefined;
    return hit ? modelChoiceLabel(hit, poolModels) : raw || "默认写作模型";
  }, [aiPhase, aiStreamModel, selectedModelUid, poolApps, poolActiveUid, poolModels]);
  const shareUrl = dirty || isAiStreaming || needsRelease ? undefined : `/api/v1/outputs/${encodeURIComponent(outputId)}/share-html?download=1`;
  const hasPpt = Boolean(pptStatus?.decks.length);
  const showPptAction = !pptStatus || hasPpt || pptStatus.generation_enabled;
  const pptActionDisabled = pptBusy || (!hasPpt && Boolean(pptStatus) && (isAiLocked || isAiBusy));
  const pptActionLabel = hasPpt ? (pptStatus?.stale ? "查看/更新 PPT" : "查看 PPT") : pptStatus ? "生成 PPT" : "检查演讲 PPT";
  // 审计严格度与定稿范围按文档用途自动判定，与 AI 流水线同一条规则（公众号类 = 对外）
  const outlet = brief?.doc_type === "wechat_article" ? "external" : "internal";

  const applyModelPool = useCallback((poolRes: ModelPoolResponse) => {
    const enabled = (poolRes.models || []).filter((m) => m.enabled);
    setPoolModels(enabled);
    setPoolApps(poolRes.apps || {});
    setPoolActiveUid(poolRes.active_model_uid || "");
    const nextUid = enabled.some((m) => m.uid === selectedModelUid) ? selectedModelUid : "";
    setSelectedModelUid(nextUid);
    return nextUid;
  }, [selectedModelUid]);

  const refreshModels = useCallback(async () => {
    try {
      applyModelPool(await api<ModelPoolResponse>("/models/pool"));
    } catch {
      // ignore transient settings refresh error
    }
  }, [applyModelPool]);

  const actionsOpen = canvasView === "stage_audit" || canvasView === "stage_finalize";
  useEffect(() => {
    if (!active || isAiBusy) return;
    const controller = new AbortController();
    const { signal } = controller;
    const base = `/outputs/${encodeURIComponent(outputId)}`;
    setHistoryLoading(true);
    Promise.all([
      api<{ audit: Audit | null }>(`${base}/audit`, { signal }),
      api<{ releases: Release[] }>(`${base}/releases`, { signal }),
    ]).then(([a, r]) => {
      if (signal.aborted) return;
      setAudit(a.audit);
      setReleases(r.releases);
    }).catch(e => {
      if (!signal.aborted) setError(message(e));
    }).finally(() => {
      if (!signal.aborted) setHistoryLoading(false);
    });
    return () => controller.abort();
  }, [active, isAiBusy, outputId, record.revision_id, task?.status, actionsOpen, actionsRefreshTick]);

  const loadOutputBundle = useCallback(async () => {
    const request = ++bundleRequest.current;
    const draftVersion = draftEdit.current.version;
    setError("");
    try {
      const draft = api<{ output: Output; body: string; bound_references?: OutputReference[] }>(
        `/outputs/${encodeURIComponent(outputId)}`,
      ).then((doc) => {
        const boundRefs = doc.bound_references ?? doc.output.references ?? [];
        if (request === bundleRequest.current) {
          if (!draftEdit.current.dirty && draftEdit.current.version === draftVersion) {
            setRecord(doc.output);
            setTitle(doc.output.title);
            setBody(doc.body);
          }
          setBoundRefs(boundRefs);
          setDraftReady(true);
        }
        return { output: doc.output, boundRefs };
      });
      const [doc, revRes, figRes, chatRes, poolRes, briefRes, deepRes, varRes] =
        await Promise.all([
          draft,
          api<{ revisions: RevisionRow[] }>(
            `/outputs/${encodeURIComponent(outputId)}/revisions`,
          ),
          api<{ figures: FigureItem[] }>(
            `/outputs/${encodeURIComponent(outputId)}/figures`,
          ),
          api<{ messages: StudioChatMessage[] }>(
            `/outputs/${encodeURIComponent(outputId)}/chat`,
          ),
          api<ModelPoolResponse>("/models/pool"),
          api<{ brief: OutputBrief }>(`/outputs/${encodeURIComponent(outputId)}/brief`).catch(() => ({ brief: null })),
          api<{ findings: DeepIntelFinding[] }>(`/deep-intel?target_type=output&target_id=${encodeURIComponent(outputId)}`).catch(() => ({ findings: [] })),
          api<{ variants: ChannelVariant[] }>("/studio/variants").catch(() => ({ variants: [] })),
        ]);
      if (request !== bundleRequest.current) return null;
      if (briefRes.brief) setBrief(briefRes.brief);
      if (briefRes.brief?.doc_types?.length) {
        setDocTypes(briefRes.brief.doc_types);
      }
      setDeepFindings(deepRes.findings || []);
      const revs = revRes.revisions || [];
      setRevisions(revs);
      // revs 按 rowid DESC 返回：revs[0] 最新，revs[1] 次新
      if (revs.length >= 2) {
        setFromRev((prev) => (prev && revs.some((r) => r.revision_id === prev) ? prev : revs[1].revision_id));
        setToRev((prev) => (prev && revs.some((r) => r.revision_id === prev) ? prev : revs[0].revision_id));
      } else if (revs.length === 1) {
        setFromRev(revs[0].revision_id);
        setToRev(revs[0].revision_id);
      }
      setFigures(figRes.figures || []);
      setChatMsgs(chatRes.messages || []);
      setVariants((varRes.variants || []).filter((v) => v.output_id === outputId));
      const chosenModel = applyModelPool(poolRes);
      return {
        output: doc.output,
        brief: briefRes.brief,
        boundRefs: doc.boundRefs,
        modelUid: chosenModel,
      };
    } catch (e) {
      if (request === bundleRequest.current) setError(message(e));
      return null;
    }
  }, [applyModelPool, outputId]);

  const requestAudit = useCallback(async (
    op: AiOperation, target: Output, scope: string, refs: OutputReference[], model: string, allowed = false,
  ) => {
    const { result } = await withLocalConfirm(allowLocal =>
      api<{ audit: Audit }>(`/outputs/${encodeURIComponent(target.id)}/audit`, {
        method: "POST", timeoutMs: 120000, signal: op.controller.signal, operation: op.operation,
        body: JSON.stringify({
          revision_id: target.revision_id, outlet: scope, mode: "ai", model_uid: model,
          pinned_local: refs.some((r) => r.visibility === "local_only"), allow_local: allowed || allowLocal,
        }),
      }),
    );
    op.controller.signal.throwIfAborted();
    return result.audit;
  }, []);

  const runAuditAndFinalizePipeline = useCallback(
    async (
      targetOutput: Output,
      targetBrief: OutputBrief | null,
      targetBoundRefs: OutputReference[],
      modelUidArg: string,
      allowLocalOnce = false,
      finalize = true,
    ) => {
      const outlet: "internal" | "external" =
        targetBrief?.doc_type === "wechat_article" ? "external" : "internal";
      setAiPhase("auditing");
      setNotice(finalize ? "撰稿已完成，正在独立审计…" : "已保存新版，正在对照证据独立复审…");
      const op = newAiOperation();
      pipelineOp.current = op;
      try {
        const aud = await requestAudit(op, targetOutput, outlet, targetBoundRefs, modelUidArg, allowLocalOnce);
        setAudit(aud);
        if (!finalize) {
          setAiPhase("idle");
          setCanvasView("stage_audit");
          if (aud.scope !== "ai_isolated" || aud.ai_error) {
            setNotice("新版已保存，独立复审尚未完成。");
            setError(aud.ai_error || "请检查模型后重新审计。");
          } else {
            setNotice("独立复审已完成，请核对复审结论与版本差异。");
          }
          return;
        }

        if (aud.status === "pass" && aud.scope !== "local_structural") {
          setAiPhase("finalizing");
          setNotice(
            `独立审计通过（${aud.overall_score?.toFixed(1) ?? "达标"}/10），正在自动推进至「4.定稿」…`,
          );
          await api(`/outputs/${encodeURIComponent(outputId)}/finalize`, {
            method: "POST",
            timeoutMs: 30000,
            body: JSON.stringify({
              revision_id: targetOutput.revision_id,
              audit_id: aud.id,
              confirm: true,
              outlet,
            }),
          });
          await loadOutputBundle();
          updated();
          setAiPhase("idle");
          setCanvasView("stage_publish");
          setNotice(
            "当前稿件已通过审计并定稿。",
          );
        } else {
          setAiPhase("idle");
          setCanvasView("stage_audit");
          setNotice(
            aud.scope === "local_structural"
              ? "AI 审计没能完成（模型未配置或调用失败）。可以重试，或在「人工审计」里直接给出结论。"
              : `审计结论：${aud.status === "revise" ? "需修订" : "未通过"}${
                  aud.overall_score != null ? `（${aud.overall_score.toFixed(1)}/10）` : ""
                }。可点击「一键修复全部问题」后重新审计，或改用人工审计给出结论。`,
          );
        }
      } catch (e) {
        if (isStopped(op)) {
          // 用户主动停止审计：不落审计结论，初稿保留，可从「审计」阶段重新发起。
          setAiPhase("idle");
          setNotice("已停止 AI 审计，可稍后在「审计」阶段重新发起。");
          return;
        }
        setAiPhase("error");
        setAiPipelineError(message(e));
        setError(message(e));
        setCanvasView("stage_audit");
      } finally {
        if (pipelineOp.current === op) pipelineOp.current = null;
      }
    },
    [requestAudit, loadOutputBundle, outputId, updated],
  );

  const runAiStreamingPipeline = useCallback(
    async (
      targetBrief: OutputBrief | null,
      targetBoundRefs: OutputReference[],
      modelUidArg: string,
    ) => {
      stopAiOperation(pipelineOp.current);
      const op = newAiOperation();
      pipelineOp.current = op;
      const controller = op.controller;
      setAiPhase("drafting");
      setAiPipelineError("");
      setError("");
      setNotice("");
      setCanvasView("read");
      setStreamPreview("");
      setMobilePane("canvas");
      setDirty(false);

      let streamed = "";
      let finishedPayload: { output: Output; body: string } | null = null;
      try {
        const { allowedOnce } = await withLocalConfirm(async (allowLocal) => {
          streamed = "";
          await streamSse(`/outputs/${encodeURIComponent(outputId)}/draft/stream`, {
            model_uid: modelUidArg || targetBrief?.model_uid || "",
            instructions: targetBrief?.instructions || "",
            allow_local: allowLocal,
          }, {
            signal: controller.signal,
            operation: op.operation,
            onEvent: (eventName, data) => {
              if (eventName === "start") {
                setAiStreamModel(String(data.model_uid || ""));
              } else if (eventName === "delta") {
                streamed += String(data.text || "");
                setStreamPreview(streamed);
              } else if (eventName === "done") {
                const outObj = data.output as Output | undefined;
                const bodyStr = typeof data.body === "string" ? data.body : streamed;
                if (outObj) {
                  finishedPayload = { output: outObj, body: bodyStr };
                  setRecord(outObj);
                  setTitle(outObj.title);
                  setBody(bodyStr);
                  setDirty(false);
                }
              }
            },
          });
        });
        controller.signal.throwIfAborted();
        if (finishedPayload) {
          const doneOut = (finishedPayload as { output: Output; body: string }).output;
          await loadOutputBundle();
          updated();
          controller.signal.throwIfAborted();
          await runAuditAndFinalizePipeline(doneOut, targetBrief, targetBoundRefs, modelUidArg, allowedOnce);
        } else {
          throw new Error("撰稿连接提前结束，未收到完整稿件。");
        }
      } catch (e) {
        if (controller.signal.aborted) {
          setAiPhase("idle");
          setNotice("已停止 AI 流式撰稿。");
          return;
        }
        setAiPhase("error");
        const msg = message(e);
        setAiPipelineError(msg);
        setError(msg);
      } finally {
        setStreamPreview("");
        if (pipelineOp.current === op) pipelineOp.current = null;
      }
    },
    [loadOutputBundle, outputId, runAuditAndFinalizePipeline, setDirty, updated],
  );

  const loadInitialOutput = () => {
    const draftVersion = draftEdit.current.version;
    void loadOutputBundle().then((loaded) => {
      if (
        loaded &&
        draftEdit.current.version === draftVersion &&
        (loaded.output.author_mode || "manual") === "ai" &&
        loaded.output.ai_draft_state === "pending" &&
        aiAutoStartedRef.current !== loaded.output.id
      ) {
        aiAutoStartedRef.current = loaded.output.id;
        void runAiStreamingPipeline(
          loaded.brief,
          loaded.boundRefs,
          loaded.modelUid,
        );
      }
    });
  };

  useEffect(() => {
    setAnchorEndLine(null);
    setSelectedExcerpt("");
    loadInitialOutput();
    return () => {
      bundleRequest.current += 1;
      // 离开工坊时连服务端一起停：在途的撰稿/审计不再烧 Token。
      stopAiOperation(pipelineOp.current);
      stopAiOperation(chatOp.current);
      stopAiOperation(deepOp.current);
      stopAiOperation(pptOp.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [outputId]);

  useEffect(() => {
    if (active && task && !draftEdit.current.dirty && (task.revision_id !== record.revision_id
        || task.status === "completed" || task.status === "needs_attention")) void loadOutputBundle();
  }, [active, task?.revision_id, task?.status]);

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

  const applyReferences = (next: Output, refs: OutputReference[]) => {
    setBoundRefs(refs);
    if (next.revision_id === record.revision_id) return;
    setRecord(next);
    setAudit(null);
    setBrief(prev => prev && { ...prev, evidence_brief: null });
    pipeline.refresh();
  };

  const toggleRef = async (ref: { type: OutputReference["type"]; id: string }) => {
    if (refsBusy) return;
    const exists = boundRefs.some((r) => r.type === ref.type && r.id === ref.id);
    if (!exists && boundRefs.length >= 24) {
      setError("单篇文稿最多关联 24 篇参考材料");
      return;
    }
    const next = exists
      ? boundRefs.filter((r) => !(r.type === ref.type && r.id === ref.id))
      : [...boundRefs, ref];
    setRefsBusy(true);
    setError("");
    try {
      const res = await api<{ output: Output; bound_references: OutputReference[] }>(
        `/outputs/${encodeURIComponent(outputId)}/references`,
        { method: "PUT", body: JSON.stringify({ references: next.map((r) => ({ type: r.type, id: r.id })) }) },
      );
      applyReferences(res.output, res.bound_references);
    } catch (e) {
      setError(message(e));
    } finally {
      setRefsBusy(false);
    }
  };

  const refGranularity = (r: OutputReference) =>
    r.type === "item" && r.origin === "signal_snapshot" && (r.text_chars || 0) < 1500 ? "仅摘录" : (r.text_chars || 0) > 8000 ? "按段召回" : "全文";

  const insertEvidenceCitation = async (
    targetType: "signal_cluster" | "knowledge_page" | "item" | "deep_intel",
    targetId: string,
    titleText: string,
    excerptText: string,
    metaLine: string,
  ) => {
    const snippet = `\n> **[引用依据：${titleText}]**（${metaLine}）\n> ${excerptText.replace(/\n+/g, "\n> ")}\n`;
    insertAtCursor(snippet);
    setCanvasView("edit");
    setNotice(`已插入「${titleText}」引用至正文。`);
    if (targetType === "knowledge_page" || targetType === "signal_cluster" || targetType === "deep_intel") {
      await api("/usage/cite", {
        method: "POST",
        body: JSON.stringify({ target_type: targetType, target_id: targetId, output_id: outputId }),
      }).catch(() => null);
    }
  };

  const keepDeepFinding = async (f: DeepIntelFinding) => {
    if (keepingFindingId === f.id) return;
    setKeepingFindingId(f.id);
    setError("");
    try {
      const kept = await api<{ kept_item_id?: string; output?: Output; bound_references?: OutputReference[]; bind_warning?: string }>(
        `/deep-intel/${encodeURIComponent(f.id)}/keep`,
        { method: "POST", body: JSON.stringify({ output_id: outputId }) },
      );
      const patch = (x: DeepIntelFinding) => (x.id === f.id ? { ...x, status: "kept" as const, kept_item_id: kept.kept_item_id } : x);
      setDeepFindings((prev) => prev.map(patch));
      setHuntRuns((prev) => prev.map((r) => ({ ...r, findings: r.findings.map(patch) })));
      if (kept.output && kept.bound_references) applyReferences(kept.output, kept.bound_references);
      setNotice(kept.bind_warning ? `已存入智库「${f.title}」（未自动挂载：${kept.bind_warning}）` : `已存入智库并加入本文参考「${f.title}」。`);
    } catch (e) {
      setError(message(e));
    } finally {
      setKeepingFindingId("");
    }
  };

  const filteredDockRelated = useMemo(() => {
    const boundKeys = new Set(boundRefs.map((r) => `${r.type}:${r.id}`));
    return dockRelated.filter((d) => !boundKeys.has(`${d.target_type}:${d.id}`));
  }, [boundRefs, dockRelated]);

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
      setBrief(prev => ({ ...prev, ...res.brief }));
      pipeline.refresh();
      setNotice("文档契约（Brief）已保存，后续审计与主动深挖将围绕此目标协同工作。");
      setBriefOpen(false);
    } catch (e) {
      setError(message(e));
    } finally {
      setBriefSaving(false);
    }
  };

  const showReview = () => {
    setCanvasView("stage_audit");
    setMobilePane("canvas");
  };

  const huntOutputGaps = async (request?: Hunt) => {
    if (deepOp.current || chatBusy || isAiBusy || background) return;
    if (draftEdit.current.dirty) {
      setError("请先保存当前修改并审计新版。");
      return;
    }
    const auditId = request?.auditId ?? (currentAudit?.missing_evidence?.length ? currentAudit.id : undefined);
    let op = newAiOperation();
    const runId = op.operation;
    let summary = "";
    const updateRun = (fn: (r: DeepHuntRun) => DeepHuntRun) => {
      setHuntRuns((prev) => prev.map((r) => (r.id === runId ? fn(r) : r)));
    };
    setDockMode("ai");
    setMobilePane("dock");
    setError("");
    setHuntRuns((prev) => [
      ...prev,
      {
        id: runId,
        auditId,
        focusGap: request?.focus || (auditId ? "本次审计的全部缺口" : ""),
        status: request?.assessOnly ? "assessing" : "running",
        channels: [],
        queries: [],
        steps: [],
        totalSteps: 0,
        candidateCount: 0,
        findings: [],
        summary: "",
      },
    ]);
    deepOp.current = op;
    try {
      if (!request?.assessOnly) await streamSse(
        "/deep-intel/stream",
        {
          target_type: "output",
          target_id: outputId,
          audit_id: auditId,
          gap_index: request?.index,
          model_uid: selectedModelUid,
        },
        {
          signal: op.controller.signal,
          operation: op.operation,
          onEvent: (event, data) => {
            if (event === "plan") {
              updateRun((r) => ({
                ...r,
                focusGap: String(data.focus_gap || r.focusGap || ""),
                channels: Array.isArray(data.channels) ? data.channels.map(String) : [],
                queries: Array.isArray(data.queries) ? data.queries.map(String) : [],
                totalSteps: Number(data.total_steps || 0),
              }));
            } else if (event === "search_step") {
              const step: DeepHuntStep = {
                index: Number(data.index || 0),
                total: Number(data.total || 0),
                channel: String(data.channel || ""),
                query: String(data.query || ""),
                added: Number(data.added || 0),
                total_candidates: Number(data.total_candidates || 0),
              };
              updateRun((r) => ({
                ...r,
                steps: [...r.steps, step],
                candidateCount: step.total_candidates,
              }));
            } else if (event === "curate_start") {
              updateRun((r) => ({
                ...r,
                status: "curating",
                candidateCount: Number(data.total_candidates ?? data.candidate_count ?? r.candidateCount),
              }));
            } else if (event === "finding" && data.finding && typeof data.finding === "object") {
              const f = data.finding as DeepIntelFinding;
              updateRun((r) => ({
                ...r,
                findings: r.findings.some((x) => x.id === f.id) ? r.findings : [...r.findings, f],
              }));
              setDeepFindings((prev) => (prev.some((x) => x.id === f.id) ? prev : [f, ...prev]));
            } else if (event === "done") {
              const st = String(data.status || "");
              const found = Number(data.found ?? 0);
              const msg = String(data.message || "");
              if (st === "no_channel") {
                const errText = msg || "未配置可用联网搜索或学术引擎，无法执行定向深挖。";
                throw new Error(errText);
              } else {
                summary = found > 0
                  ? `深挖获得 ${found} 条待核实线索。`
                  : msg || "未发现新的线索。";
                setNotice(summary);
                updateRun((r) => ({
                  ...r,
                  status: auditId ? "assessing" : r.status,
                  candidateCount: Number(data.scanned_candidates ?? r.candidateCount),
                  summary,
                }));
              }
            }
          },
        },
      );
      op.controller.signal.throwIfAborted();
      if (!request?.assessOnly && !summary) throw new Error("检索连接中断，请重新深挖。");
      if (auditId) {
        op = newAiOperation();
        deepOp.current = op;
        setNotice("正在对照当前正文研判证据…");
        const path = `/outputs/${encodeURIComponent(outputId)}/evidence-review`;
        const { result: { review } } = await withLocalConfirm(allowLocal => api<{ review: Review }>(path, {
          method: "POST", signal: op.controller.signal, operation: op.operation, timeoutMs: 120000,
          body: JSON.stringify({ audit_id: auditId, model_uid: selectedModelUid, allow_local: allowLocal }),
        }));
        op.controller.signal.throwIfAborted();
        setAudit(prev => prev?.id === auditId ? { ...prev, review } : prev);
        const matched = review.items.filter(item => item.refs.length).length;
        summary = matched
          ? `研判完成，${matched} 项缺口的依据已关联到修改清单。请核对来源后一键修复。`
          : "本轮未找到可用于修订的摘录，缺口保留在待补证中。";
        setNotice(summary);
        showReview();
        setActionsRefreshTick(t => t + 1);
      }
      const listRes = await api<{ findings: DeepIntelFinding[] }>(
        `/deep-intel?target_type=output&target_id=${encodeURIComponent(outputId)}`, { signal: op.controller.signal },
      ).catch(e => {
        if (!isStopped(op)) setError(`线索列表刷新失败：${message(e)}`);
        return null;
      });
      op.controller.signal.throwIfAborted();
      if (listRes?.findings) setDeepFindings(listRes.findings);
      updateRun(r => ({ ...r, status: "done", summary }));
    } catch (e) {
      if (isStopped(op)) {
        setNotice("已停止定向深挖。");
        updateRun((r) => ({ ...r, status: "stopped", summary: "已手动停止定向深挖。" }));
      } else {
        const msg = message(e);
        setNotice("");
        setError(msg);
        updateRun((r) => ({ ...r, status: "error", error: msg }));
      }
    } finally {
      if (deepOp.current === op) deepOp.current = null;
    }
  };


  useEffect(() => {
    if (!active || settingsVersion <= 0) return;
    const controller = new AbortController();
    void refreshModels();
    void api<{ brief: OutputBrief }>(`/outputs/${encodeURIComponent(outputId)}/brief`, { signal: controller.signal })
      .then(({ brief }) => {
        if (!controller.signal.aborted && brief.doc_types?.length) setDocTypes(brief.doc_types);
      }).catch(() => undefined);
    return () => controller.abort();
  }, [active, outputId, settingsVersion, refreshModels]);

  useEffect(() => {
    if (active && (chatMsgs.length || huntRuns.length || chatBusy)) chatBottomRef.current?.scrollIntoView({ block: "nearest" });
  }, [active, chatMsgs.length, huntRuns, chatBusy]);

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

  const applySavedDraft = useCallback((doc: { output: Output; body: string }, version: number) => {
    setRecord(doc.output);
    setAudit(null);
    if (draftEdit.current.version !== version) {
      setNotice("新版本已保存在历史记录中，编辑区保留了期间的手工修改，请确认后保存。");
      return false;
    }
    setTitle(doc.output.title);
    setBody(doc.body);
    setDirty(false);
    return true;
  }, [setDirty]);

  const saveDraft = useCallback(async (): Promise<Output | null> => {
    if (!draftReady || busy || isAiStreaming) return null;
    if (!dirty) return record;
    if (!title.trim()) {
      setError("请填写标题后再保存");
      return null;
    }
    if (new TextEncoder().encode(body).byteLength > 2 * 1024 * 1024) {
      setError("正文超过 2 MiB，请精简后保存");
      return null;
    }
    const draftVersion = draftEdit.current.version;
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
      const applied = applySavedDraft(d, draftVersion);
      setSavedAt(new Date().toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" }));
      if (applied) setNotice("草稿已保存为新版本。");
      const revRes = await api<{ revisions: RevisionRow[] }>(
        `/outputs/${encodeURIComponent(outputId)}/revisions`,
      );
      const nextRevs = revRes.revisions || [];
      setRevisions(nextRevs);
      if (nextRevs.length >= 2) {
        setFromRev(nextRevs[1].revision_id);
        setToRev(nextRevs[0].revision_id);
      }
      updated();
      return applied && !draftEdit.current.dirty ? d.output : null;
    } catch (e) {
      setError(message(e));
      return null;
    } finally {
      setBusy(false);
    }
  }, [applySavedDraft, body, busy, dirty, draftReady, isAiStreaming, outputId, record, title, updated]);

  // 人工模式切入 AI 撰稿前先保存未落盘正文为历史版本，直接复用原流式生成流水线。
  const startAiDraft = async () => {
    if (dirty && !(await saveDraft())) return;
    void runAiStreamingPipeline(brief, boundRefs, selectedModelUid);
  };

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

  useEffect(() => {
    setAnchorEndLine(null);
    setSelectedExcerpt("");
  }, [body]);

  const mdBlocks = useMemo(() => splitMarkdownBlocks(body), [body]);
  const mergedOutputs = useMemo(() => {
    const map = new Map<string, Output>();
    map.set(record.id, record);
    for (const o of allOutputs) {
      if (!map.has(o.id)) map.set(o.id, o);
    }
    return Array.from(map.values());
  }, [allOutputs, record]);

  const insertAtCursor = useCallback(
    (snippet: string, selection?: [number, number]) => {
      const ta = editorRef.current;
      if (ta && canvasView === "edit") {
        const [start, end] = selection ?? [ta.selectionStart, ta.selectionEnd];
        setBody((current) => current.slice(0, start) + snippet + current.slice(end));
        setDirty(true);
        requestAnimationFrame(() => {
          ta.focus();
          ta.setSelectionRange(start + snippet.length, start + snippet.length);
        });
      } else {
        setBody((current) => current + (current && !current.endsWith("\n") ? "\n\n" : "") + snippet + "\n");
        setDirty(true);
      }
    },
    [canvasView, setDirty],
  );

  const insertFiguresAtLine = useCallback(
    (lineIdx: number, figs: FigureItem[], tip?: string) => {
      if (!figs.length) return;
      const snippet = figs.map(figureSnippet).join("\n");
      setBody((current) => {
        const lines = current.replace(/\r\n/g, "\n").split("\n");
        lines.splice(Math.max(0, lineIdx), 0, snippet);
        return normalizeBlankLines(lines.join("\n"));
      });
      setDirty(true);
      setNotice(tip || `已插入配图 ${figs[0].name}（记得点击右上角保存生成新版本）`);
    },
    [setDirty],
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



  const uploadFigures = useCallback(async (files: File[]) => {
    const version = draftEdit.current.version;
    const uploaded: FigureItem[] = [];
    for (const file of files) {
      const fig = await uploadFigureFile(file);
      if (fig) uploaded.push(fig);
    }
    if (uploaded.length && draftEdit.current.version !== version) {
      setNotice("上传期间文稿已变更，图片已保存到配图区，请手动插入。");
      return [];
    }
    return uploaded;
  }, [uploadFigureFile]);

  useEffect(() => {
    const onDocPaste = async (e: globalThis.ClipboardEvent) => {
      if (!active || !draftReady || isAiStreaming) return;
      if (mobilePane === "dock" && dockMode !== "figures" && window.innerWidth <= 780) return;
      const activeEl = document.activeElement as HTMLElement | null;
      if (
        activeEl &&
        (activeEl.tagName === "TEXTAREA" ||
          activeEl.tagName === "INPUT" ||
          activeEl.isContentEditable)
      ) {
        return;
      }
      if (canvasView !== "read" && dockMode !== "figures") return;
      const imgs = extractClipboardImages(e.clipboardData);
      if (!imgs.length) return;
      e.preventDefault();
      const uploaded = await uploadFigures(imgs);
      if (!uploaded.length) return;
      if (dockMode === "figures") {
        setNotice(`已粘贴保存 ${uploaded.length} 张截图到配图区`);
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
    active,
    anchorEndLine,
    body,
    canvasView,
    dockMode,
    draftReady,
    insertFiguresAtLine,
    mobilePane,
    uploadFigures,
    isAiStreaming,
  ]);

  const uploadAtCursor = async (files: File[], ta: HTMLTextAreaElement) => {
    const selection: [number, number] = [ta.selectionStart, ta.selectionEnd];
    const uploaded = await uploadFigures(files);
    if (uploaded.length) insertAtCursor(uploaded.map(figureSnippet).join("\n"), selection);
  };

  const handlePasteInEditor = async (
    e: ReactClipboardEvent<HTMLTextAreaElement>,
  ) => {
    const imgs = extractClipboardImages(e.clipboardData);
    if (!imgs.length) return;
    e.preventDefault();
    await uploadAtCursor(imgs, e.currentTarget);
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
      await uploadAtCursor(files, e.currentTarget);
    }
  };

  const handleDropOnReadSlot = async (
    e: DragEvent<HTMLDivElement>,
    lineIdx: number,
  ) => {
    e.preventDefault();
    setDropSlotIdx(null);
    setDraggingExternal(false);
    setDraggingFigure(null);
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
    if (draggingFigure) {
      insertFiguresAtLine(lineIdx, [draggingFigure]);
      return;
    }
    const files = extractClipboardImages(e.dataTransfer);
    if (files.length > 0) {
      const uploaded = await uploadFigures(files);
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
    if (busy || isAiStreaming) return;
    if (dirty && !(await confirmDialog({
      title: "确认导入草稿",
      message: "导入 Markdown 将替换当前未保存的修改，是否继续？",
      confirmLabel: "继续导入",
    }))) return;
    const version = draftEdit.current.version;
    if (!record?.revision_id) {
      setError("请等待稿件加载完成后再导入");
      return;
    }
    const fd = new FormData();
    fd.append("file", file);
    fd.append("revision_id", record.revision_id);
    setBusy(true);
    setError("");
    try {
      const res = await api<{ output: Output; body: string }>(
        `/outputs/${encodeURIComponent(outputId)}/import-draft`,
        { method: "POST", body: fd },
      );
      if (applySavedDraft(res, version)) setNotice(`已导入草稿 ${file.name} 并生成新版本。`);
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

  const deleteSelectedRevisions = async (revIds: string[]) => {
    if (!revIds.length) return;
    if (!(await confirmDialog({
      title: "删除历史草稿",
      message: `确定永久删除选中的 ${revIds.length} 份历史草稿吗？`,
      confirmLabel: "确认删除",
      danger: true,
    }))) return;
    setError("");
    try {
      await api(`/outputs/${encodeURIComponent(outputId)}/revisions/delete`, {
        method: "POST",
        body: JSON.stringify({ revision_ids: revIds }),
      });
      setNotice(`已删除 ${revIds.length} 份历史草稿。`);
      await loadOutputBundle();
    } catch (e) {
      setError(message(e));
    }
  };

  const loadRevisionAsDraft = async (revId: string) => {
    if (dirty && !(await confirmDialog({
      title: "载入历史版本",
      message: "载入历史版本将替换当前未保存的修改，是否继续？",
      confirmLabel: "确认载入",
    }))) return;
    const version = draftEdit.current.version;
    try {
      const res = await api<{ body: string; output: Output }>(
        `/outputs/${encodeURIComponent(outputId)}/revisions/${encodeURIComponent(revId)}`,
      );
      if (draftEdit.current.version !== version) {
        setNotice("文稿已变更，未载入历史版本。");
        return;
      }
      setBody(res.body);
      setDirty(true);
      setCanvasView("edit");
      setNotice("已将该历史版本载入编辑区（保存后会生成新的最新版本）。");
    } catch (e) {
      setError(message(e));
    }
  };

  const sendChat = async (
    overrideText?: string,
    mode: "discuss" | "revise" = "discuss",
    followUp: "none" | "audit" | "finalize" = "none",
    overrideExcerpt?: string,
    selection?: EvidenceSelection,
  ) => {
    const text = (overrideText ?? chatInput).trim();
    const excerpt = overrideExcerpt !== undefined ? overrideExcerpt : selectedExcerpt;
    if (!text || chatOp.current || isAiBusy) return;
    if (mode === "revise" && (background || deepOp.current)) {
      setError("请等待自动写作或补证研判完成后再改稿。");
      return;
    }
    const version = draftEdit.current.version;
    if (draftEdit.current.dirty && mode === "revise") {
      setError("改稿前请先保存当前手工修改，以免版本冲突。");
      return;
    }
    setChatBusy(true);
    setError("");
    const op = newAiOperation();
    chatOp.current = op;
    let timedOut = false;
    const timer = window.setTimeout(() => {
      timedOut = true;
      op.controller.abort();
    }, followUp === "none" ? 180000 : 360000);
    try {
      const { result: data, allowedOnce } = await withLocalConfirm(async (allowLocal) => {
        const res = await fetch(
          `/api/v1/outputs/${encodeURIComponent(outputId)}/chat`,
          {
            method: "POST",
            credentials: "same-origin",
            signal: op.controller.signal,
            headers: { "Content-Type": "application/json", "X-Mica-Operation": op.operation },
            body: JSON.stringify({
              message: text,
              model_uid: selectedModelUid,
              mode,
              revision_id: record.revision_id,
              audit_fix: followUp !== "none",
              evidence_review: selection,
              selected_excerpt: excerpt,
              allow_local: allowLocal,
            }),
          },
        );
        const body = await res.json().catch(() => null);
        if (!res.ok || body?.ok === false) {
          throw new Error(body?.error || `模型调用失败 (${res.status})`);
        }
        return body;
      });
      if (isStopped(op)) return;
      setChatMsgs((prev) => [
        ...prev,
        data.user_message,
        data.assistant_message,
      ]);
      if (!overrideText) setChatInput("");
      if (data.updated) {
        const applied = applySavedDraft(data.updated, version);
        setAnchorEndLine(null);
        setSelectedExcerpt("");
        const meta = data.revise_meta as ReviseCardMeta | undefined;
        if (applied) setNotice(
          meta
            ? `${meta.scope === "local" ? "局部锚定改稿" : "全文改稿"}已生成 ${meta.to_ver}（+${meta.added} / -${meta.removed} 行）。`
            : `AI 改稿已生成新版本（${data.model_uid}）。`,
        );
        const loaded = await loadOutputBundle();
        updated();
        if (applied && followUp !== "none" && !draftEdit.current.dirty &&
            loaded && loaded.output.revision_id === data.updated.output.revision_id) {
          window.clearTimeout(timer);
          showReview();
          await runAuditAndFinalizePipeline(
            data.updated.output,
            loaded.brief,
            loaded.boundRefs,
            loaded.modelUid,
            followUp === "finalize" && allowedOnce,
            followUp === "finalize",
          );
        } else if (followUp !== "none") {
          setNotice("编辑状态或版本已变化，未自动复审，请核对最新版本。");
        }
      } else if (followUp !== "none") {
        setNotice("正文没有变化，保留原稿和审计结论。");
      }
    } catch (e) {
      // 用户点了停止：这轮讨论/改稿不落任何消息与版本。
      if (timedOut) setError("模型响应超时，请重试或切换响应更快的模型");
      else if (isStopped(op)) setNotice("已停止讨论或改稿。");
      else setError(message(e));
    } finally {
      window.clearTimeout(timer);
      if (chatOp.current === op) chatOp.current = null;
      setChatBusy(false);
    }
  };

  const rollbackRevise = async (fromRevId: string) => {
    if (chatBusy || busy) return;
    const version = draftEdit.current.version;
    if (dirty) {
      setError("回退版本前请先保存或放弃当前未保存修改。");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const prev = await api<{ body: string }>(
        `/outputs/${encodeURIComponent(outputId)}/revisions/${encodeURIComponent(fromRevId)}`,
      );
      const saved = await api<{ output: Output; body: string }>(
        `/outputs/${encodeURIComponent(record.id)}`,
        {
          method: "PUT",
          body: JSON.stringify({
            revision_id: record.revision_id,
            title: record.title,
            body: prev.body,
          }),
        },
      );
      const applied = applySavedDraft(saved, version);
      setAnchorEndLine(null);
      setSelectedExcerpt("");
      if (applied) setNotice("已回退至改稿前正文并保存为新版本。");
      await loadOutputBundle();
      updated();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const clearChat = async () => {
    if (chatBusy || deepHunting || !window.confirm("永久清空此文稿的对话与检索记录？")) return;
    try {
      await api(`/outputs/${encodeURIComponent(outputId)}/chat`, {
        method: "DELETE",
      });
      setChatMsgs([]);
      setHuntRuns((prev) => prev.filter(isHunting));
    } catch (e) {
      setError(message(e));
    }
  };

  const externalDraftEntries = Object.entries(brief?.external_drafts || {});
  const hasPublished = Boolean(
    wxResult ||
      brief?.wechat_draft?.pushed_at ||
      externalDraftEntries.length > 0 ||
      variants.some((v) =>
        ["published_manually", "pushed_to_draft"].includes(v.status),
      ),
  );

  const openMultiSyncModal = () => {
    if (isAiLocked) {
      setError("AI 撰稿模式须先完成「撰稿 → 审计 → 定稿」后才可推送发布。");
      return;
    }
    // 必须在当前点击事件栈内触发 getAccounts() 以满足 Wechatsync 手势校验。
    setSyncAccountsPromise(isWechatsyncReady() ? getSyncAccounts() : null);
    setSyncModalOpen(true);
  };

  const deleteWechatDraft = async () => {
    if (!brief?.wechat_draft?.media_id || wxDeleting) return;
    if (!(await confirmDialog({
      title: "从微信公众号草稿箱删除",
      message: "将同步删除微信公众号后台草稿箱中的此草稿并清除本机推稿记录，是否继续？",
      confirmLabel: "确认删除",
      danger: true,
    }))) return;
    setWxDeleting(true);
    setError("");
    try {
      const res = await api<{ already_missing?: boolean }>(
        `/outputs/${encodeURIComponent(outputId)}/wechat-draft`,
        { method: "DELETE", timeoutMs: 30000 },
      );
      setWxResult(null);
      setBrief((prev) => (prev ? { ...prev, wechat_draft: null } : prev));
      setNotice(res.already_missing ? "公众号草稿箱已无此草稿，已清理本机推稿记录。" : "已从微信公众号草稿箱删除该草稿。");
      updated();
    } catch (err) {
      setError(message(err));
    } finally {
      setWxDeleting(false);
    }
  };

  const openWxPublishModal = async () => {
    if (isAiLocked) {
      setError("AI 撰稿模式须先完成「撰稿 → 审计 → 定稿」后才可推送发布。");
      return;
    }
    setWxModalOpen(true);
    setWxResult(null);
    setWxStatus(null);
    setWxConfirmPublic(false);
    setWxEditCreds(false);
    setError("");
    const cfg = await api<WeChatMPConfig>("/settings/wechat").catch(() => null);
    if (cfg) {
      setWxCfg(cfg);
      setWxAppId(cfg.app_id || "");
      setWxAuthor(cfg.author || "");
      setWxThumbId(cfg.default_thumb_media_id || "");
    }
  };

  const ensureReleaseForVariant = async (): Promise<string | null> => {
    if (currentRelease) return currentRelease.id;
    if (isAiLocked) {
      setError("AI 撰稿须先通过「3.审计」并「4.定稿」后才可派生多平台渠道稿。");
      return null;
    }
    const saved = await saveDraft();
    if (!saved) return null;
    const version = draftEdit.current.version;
    const res = await api<{ release: Release }>(
      `/outputs/${encodeURIComponent(outputId)}/finalize`,
      {
        method: "POST",
        body: JSON.stringify({
          revision_id: saved.revision_id,
          audit_id: "",
          skip_audit: true,
          confirm: true,
          outlet: "external",
        }),
      },
    );
    setActionsRefreshTick(t => t + 1);
    const loaded = await loadOutputBundle();
    if (!loaded) return null;
    if (draftEdit.current.version !== version || loaded.output.revision_id !== saved.revision_id) {
      setError("定稿期间文稿已变更，请确认当前版本后重新派生。");
      return null;
    }
    return res.release.id;
  };

  const stages: {
    id: string;
    label: string;
    done: boolean;
    running: boolean;
    active: boolean;
    locked: boolean;
    hint: string;
    onClick: () => void;
  }[] = [
    {
      id: "topic",
      label: "1.选题",
      done: Boolean(title.trim()),
      running: false,
      active: canvasView === "read" && briefOpen,
      locked: false,
      hint: "查看或调整选题与文档契约",
      onClick: () => {
        setCanvasView("read");
        setBriefOpen((v) => !v);
      },
    },
    {
      id: "draft",
      label: "2.撰稿",
      done:
        body.trim().length > 60 &&
        record.ai_draft_state !== "pending" &&
        aiPhase !== "drafting",
      running: aiPhase === "drafting",
      active:
        canvasView === "edit" ||
        canvasView === "diff" ||
        (canvasView === "read" && !briefOpen),
      locked: false,
      hint: isAiStreaming ? "正在流式撰稿…" : "撰写与编辑正文",
      onClick: () => setCanvasView(isAiStreaming ? "read" : "edit"),
    },
    {
      id: "audit",
      label: isAiLocked ? "3.审计" : "3.审计(可选)",
      done: isAiLocked ? auditStatus === "pass" : Boolean(currentAudit),
      running: aiPhase === "auditing",
      active: canvasView === "stage_audit",
      locked: false,
      hint: isAiLocked
        ? "AI 撰稿须先通过审计（AI 审计或人工审计）"
        : "可选：AI 审计评分，或人工直接给出结论",
      onClick: () => setCanvasView("stage_audit"),
    },
    {
      id: "release",
      label: "4.定稿",
      done: Boolean(currentRelease),
      running: aiPhase === "finalizing",
      active: canvasView === "stage_finalize",
      locked: isAiLocked && auditStatus !== "pass",
      hint: isAiLocked
        ? "审计通过后定稿"
        : "人工撰稿默认已进入定稿流程",
      onClick: () => setCanvasView("stage_finalize"),
    },
    {
      id: "publish",
      label: "5.发布",
      done: hasPublished,
      running: false,
      active: canvasView === "stage_publish",
      locked: isAiLocked,
      hint: isAiLocked
        ? "需先完成 撰稿 → 审计 → 定稿"
        : "推送公众号、分享 HTML 或派生多平台稿件",
      onClick: () => setCanvasView("stage_publish"),
    },
  ];

  const dismiss = () => {
    if (!busy && !isAiBusy) close();
  };

  if (!draftReady) {
    return (
      <WorkspaceDetail title="创作台" backHref="#outputs" backLabel="返回产出">
        {error ? (
          <>
            <p className="workspace-error" role="alert">{error}</p>
            <button type="button" className="workspace-btn" onClick={loadInitialOutput}>重试</button>
          </>
        ) : <p role="status">正在读取文稿…</p>}
      </WorkspaceDetail>
    );
  }

  return (
    <section className={fullscreen ? "studio-page workspace-fullscreen" : "studio-page"} aria-label="创作台工作区">
      <div className="studio-workbench">
        <header className="studio-topbar">
          <div className="studio-topbar-row">
            <button
              type="button"
              className="workspace-btn studio-backbtn"
              onClick={dismiss}
              aria-label="返回产出"
              title="返回产出"
            >
              <ArrowLeft size={15} aria-hidden="true" /> 返回
            </button>
            <span className="studio-topsep" aria-hidden="true" />
            <StatusPill tone={authorMode === "ai" ? "ok" : "neutral"}>
              {authorMode === "ai" ? "AI 撰稿" : "人工撰稿"}
            </StatusPill>
            {(boundRefs.some((r) => r.visibility === "local_only") || record.has_local_source) && <LocalBadge label="含本地资料" />}
            <div className={`studio-titlerow${titleDirty ? " dirty" : ""}`}>
              <PencilLine size={13} className="studio-titlepen" aria-hidden="true" />
              <input
                className="studio-titleinput"
                value={title}
                maxLength={300}
                disabled={isAiStreaming}
                onChange={(e) => {
                  setTitle(e.target.value);
                  setDirty(true);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void saveDraft();
                  }
                }}
                aria-label="作品标题（可直接修改，回车保存）"
                title="点击即可重命名，回车或点「保存」生效"
              />
            </div>
            {mergedOutputs.length > 1 && (
              <div className="studio-switcher" ref={switchRef}>
                <button
                  type="button"
                  className="workspace-btn studio-switchbtn"
                  aria-label="切换稿件"
                  aria-expanded={openMenu === "switch"}
                  title={`切换稿件（共 ${mergedOutputs.length} 篇）`}
                  onClick={() => setOpenMenu((v) => (v === "switch" ? null : "switch"))}
                >
                  <ChevronsUpDown size={14} aria-hidden="true" />
                </button>
                {openMenu === "switch" && (
                  <div className="studio-moremenu studio-switchmenu" role="menu">
                    {mergedOutputs.map((o) => (
                      <button
                        key={o.id}
                        type="button"
                        role="menuitem"
                        className={o.id === record.id ? "workspace-btn studio-switchitem active" : "workspace-btn studio-switchitem"}
                        onClick={() => {
                          setOpenMenu(null);
                          if (o.id !== record.id) onSelectOutput(o);
                        }}
                      >
                        <span className="studio-switchitem-main">
                          <span className="studio-switchitem-title">{o.title}</span>
                          <small>{kinds[o.kind]}</small>
                        </span>
                        {o.id === record.id && <Check size={13} aria-hidden="true" />}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            <div className="studio-topbar-primary">
              <button
                type="button"
                className={dirty ? "workspace-primary" : "workspace-btn"}
                disabled={busy || isAiStreaming || !title.trim()}
                onClick={saveDraft}
                title={dirty ? "保存标题与正文（Ctrl+S）" : "暂无改动"}
              >
                <Save size={15} />{" "}
                {busy ? "保存中..." : dirty ? "保存 *" : savedAt ? `已存 ${savedAt}` : "保存"}
              </button>
              <div className="studio-more" ref={moreRef}>
                <button
                  type="button"
                  className="workspace-btn"
                  disabled={background}
                  aria-label="更多操作"
                  aria-expanded={openMenu === "more"}
                  title="导入 / 导出 / 分享 / 公众号 / PPT"
                  onClick={() => setOpenMenu((v) => (v === "more" ? null : "more"))}
                >
                  <MoreHorizontal size={16} aria-hidden="true" />
                </button>
                {openMenu === "more" && (
                  <div className="studio-moremenu" role="menu">
                    <button type="button" role="menuitem" className="workspace-btn"
                      disabled={isAiStreaming}
                      onClick={() => { setOpenMenu(null); mdImportRef.current?.click(); }}>
                      <FileUp size={14} /> 导入 .md
                    </button>
                    <button type="button" role="menuitem" className="workspace-btn"
                      disabled={isAiStreaming || !body.trim()}
                      onClick={() => { setOpenMenu(null); downloadMarkdown(); }}>
                      <Download size={14} /> 导出 .md
                    </button>
                    {!shareUrl ? (
                      <button type="button" role="menuitem" className="workspace-btn" disabled
                        title="请先保存当前修改，AI 稿还需定稿后才能分享 HTML">
                        <Share2 size={14} /> 分享 HTML
                      </button>
                    ) : (
                      <a role="menuitem" className="workspace-btn"
                        href={shareUrl}
                        title="生成独立可分享 HTML 技术文档（发飞书/微信群直接阅读）"
                        onClick={() => setOpenMenu(null)}>
                        <Share2 size={14} /> 分享 HTML
                      </a>
                    )}
                    <button type="button" role="menuitem" className="workspace-btn"
                      disabled={isAiLocked || isAiBusy}
                      onClick={() => { setOpenMenu(null); void openWxPublishModal(); }}
                      title={isAiLocked ? "AI 撰稿须先完成「撰稿 → 审计 → 定稿」后才可推送公众号" : "一键排版并推送到微信公众号草稿箱"}>
                      <Send size={14} /> 公众号
                    </button>
                    {showPptAction && (
                      <AiStopButton
                        role="menuitem"
                        className="workspace-btn"
                        busy={pptBusy}
                        busyLabel="PPT 生成中…"
                        onStop={() => stopAiOperation(pptOp.current)}
                        onClick={() => { setOpenMenu(null); void openPpt(); }}
                        disabled={pptActionDisabled}
                        title={!hasPpt && isAiLocked ? "定稿后可生成演讲 PPT" : undefined}
                        icon={<Presentation size={14} aria-hidden="true" />}
                      >
                        {pptActionLabel}
                      </AiStopButton>
                    )}
                  </div>
                )}
              </div>
            </div>
          </div>

          {background && <PipelineRuns pipeline={pipeline} task={task} preview={preview} />}
          {!background && <div className="studio-topbar-row studio-flowrow">
            <input
              ref={figImportRef}
              type="file"
              accept="image/png,image/jpeg,image/webp,image/svg+xml,image/gif"
              multiple
              hidden
              onChange={async (e) => {
                const files = Array.from(e.target.files || []);
                const uploaded = await uploadFigures(files);
                if (uploaded.length) setNotice(`已上传 ${uploaded.length} 张图片到配图区`);
                e.target.value = "";
              }}
            />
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
            <div className="studio-stages" aria-label="五阶段创作流水线">
              {stages.map((s, idx) => (
                <button
                  key={s.id}
                  type="button"
                  title={s.hint}
                  disabled={isAiStreaming}
                  className={[
                    "studio-stage",
                    s.running ? "running" : "",
                    s.active ? "active" : "",
                    s.done ? "done" : "",
                    s.locked ? "locked" : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  onClick={s.onClick}
                >
                  {s.running ? (
                    <span className="tr-stream-dot" aria-hidden="true" />
                  ) : s.done ? (
                    <Check size={12} aria-hidden="true" />
                  ) : s.locked ? (
                    <Lock size={11} aria-hidden="true" />
                  ) : null}
                  <span>{s.label}</span>
                  {idx < stages.length - 1 && (
                    <span className="studio-stage-sep" aria-hidden="true">→</span>
                  )}
                </button>
              ))}
            </div>

            <div className="studio-flowstatus" role="status">
              {isAiBusy || chatBusy ? (
                <span className="v5-chat-live-pill studio-live-pill" title={writingModelLabel}>
                  <span className="v5-chat-live-dot" aria-hidden="true" />
                  {aiPhase === "drafting"
                    ? `AI 撰稿中 · ${body.length} 字 · ${writingModelLabel}`
                    : aiPhase === "auditing"
                      ? `AI 独立审计中 · ${writingModelLabel}`
                      : aiPhase === "finalizing"
                        ? "审计通过 → 正在定稿"
                        : `AI 助手处理中 · ${writingModelLabel}`}
                  {aiElapsedSec > 0 ? ` · ${aiElapsedSec}s` : ""}
                </span>
              ) : aiPhase === "error" ? (
                <span className="studio-flowerr">
                  流水线中断：{aiPipelineError || "请检查模型配置后重试"}
                </span>
              ) : paused ? (
                <span className="studio-flowerr">{task.revision_id === record.revision_id && !dirty
                  ? "自动推进已暂停" : "上次任务已暂停，当前稿已更新"} · 已打磨 {task.rounds} 次</span>
              ) : cancelled ? (
                <span className="studio-flowhint">{task.revision_id === record.revision_id && !dirty
                  ? "自动推进已取消，可随时恢复" : "上次任务已取消，当前稿已更新"}</span>
              ) : task?.status === "completed" && task.revision_id === record.revision_id && !dirty ? (
                <span className="studio-flowhint">{deliveryLabel(task)}</span>
              ) : isAiLocked ? (
                <span>须依次完成 <b>撰稿 → 审计 → 定稿</b> 后即可发布</span>
              ) : (
                <span className="studio-flowhint">{currentRelease ? "当前版本已定稿" : authorMode === "ai"
                  ? "正文已修改，外发前请重新定稿" : "人工撰稿 · 可继续编辑或自动推进"}</span>
              )}
            </div>

            <div className="studio-flowactions">
              {(paused || cancelled || body.trim()) && <PipelineControls pipeline={pipeline} task={task} output={record}
                save={dirty ? saveDraft : undefined}
                loadCandidate={(text) => {
                  setBody(text);
                  setAudit(null);
                  setDirty(true);
                  setCanvasView("edit");
                  setMobilePane("canvas");
                  setNotice("候选稿已载入，尚未保存。请核对内容和篇幅，保存后重新审计。");
                }}
                disabled={busy || briefSaving || chatBusy || deepHunting || isAiBusy || pptBusy} />}
              {(aiPhase === "drafting" || aiPhase === "auditing") && (
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() => stopAiOperation(pipelineOp.current)}
                >
                  <Square size={12} aria-hidden="true" /> 停止
                </button>
              )}
              {(aiPhase === "error" ||
                (aiPhase === "idle" &&
                  ((authorMode === "manual" && canvasView !== "stage_publish") ||
                    (authorMode === "ai" && record.ai_draft_state === "pending")))) && (
                <button
                  type="button"
                  className={authorMode === "manual" && body.trim() ? "workspace-btn" : "workspace-primary"}
                  disabled={busy || chatBusy}
                  onClick={() => void startAiDraft()}
                >
                  <RefreshCw size={13} aria-hidden="true" />{" "}
                  {body.trim() ? "AI 重新起稿" : "启动 AI 撰稿"}
                </button>
              )}
              {!isAiBusy && isAiLocked && record.ai_draft_state !== "pending" && (
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() =>
                    setCanvasView(auditStatus === "pass" ? "stage_finalize" : "stage_audit")
                  }
                >
                  {auditStatus === "pass" ? "前往定稿" : "查看审计"}
                </button>
              )}
              {!isAiBusy && !isAiLocked && canvasView !== "stage_publish" && (
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() => setCanvasView("stage_publish")}
                >
                  <Send size={13} aria-hidden="true" /> 发布
                </button>
              )}
            </div>
          </div>}
          {!background && pipeline.error && <div className="workspace-error" role="alert">{pipeline.error}</div>}
          {paused && <div className="studio-flowerr" role="alert">
            {task.revision_id === record.revision_id ? "" : "旧版任务 · "}{task.error}
            {!pipeline.enabled && " · 请先在创作台设置中启用自动流水线"}
          </div>}
        </header>

        {(error || (notice && !isAiBusy)) && (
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
            {notice && !isAiBusy && (
              <p className="workspace-banner studio-notice" role="status">
                <span>{notice}</span>
                <button
                  type="button"
                  className="studio-noticeclose"
                  aria-label="关闭提示"
                  onClick={() => setNotice("")}
                >
                  <X size={13} aria-hidden="true" />
                </button>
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
            共创与智库
          </button>
        </div>

        <div className="studio-split" inert={isAiStreaming}>
          <main
            className={
              mobilePane === "canvas" ? "studio-canvas" : "studio-canvas hide-mobile"
            }
          >
            <div className="studio-canvastabs">
              <div className="v5-segmented" role="tablist" aria-label="文稿视图">
                {(
                  [
                    ["read", "排版阅读"],
                    ["edit", liveText ? "实时预览" : "编辑正文"],
                    ["diff", "版本对比"],
                    ["ppt", "演讲 PPT"],
                  ] as ["read" | "edit" | "diff" | "ppt", string][]
                ).filter(([id]) => id !== "ppt" || hasPpt)
                .map(([id, label]) => (
                  <button
                    key={id}
                    type="button"
                    role="tab"
                    disabled={id === "edit" && isAiStreaming}
                    aria-selected={canvasView === id}
                    className={canvasView === id ? "active" : ""}
                    onClick={() => setCanvasView(id)}
                  >
                    {label}
                  </button>
                ))}
              </div>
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
              <FullscreenButton
                fullscreen={fullscreen}
                onToggle={() => setFullscreen((v) => !v)}
                style={brief ? undefined : { marginLeft: "auto" }}
              />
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

            <div
              className={canvasView === "edit" ? "studio-canvasbody is-edit" : "studio-canvasbody"}
              onDragOver={(e) => {
                if (e.dataTransfer.types.includes("Files")) {
                  e.preventDefault();
                  if (!draggingExternal) setDraggingExternal(true);
                }
              }}
              onDragLeave={(e) => {
                if (!e.currentTarget.contains(e.relatedTarget as Node)) {
                  setDraggingExternal(false);
                }
              }}
              onDrop={() => setDraggingExternal(false)}
            >
              {canvasView === "read" && (
                <div className="studio-reading">
                  <div className="studio-readtip">
                    <span>
                      点击某段落后按{" "}
                      <strong>Ctrl+V</strong> 可直接粘贴截图插在该段下方。
                    </span>
                    <div style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                      {dockMode !== "figures" && (
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={() => {
                            setDockMode("figures");
                            setMobilePane("dock");
                          }}
                        >
                          <ImageIcon size={13} /> 打开右侧配图栏
                        </button>
                      )}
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
                  </div>

                  {mdBlocks.length === 0 ? (
                    <div
                      className={
                        draggingFigure || draggingExternal
                          ? "studio-dropslot active over"
                          : "studio-dropslot"
                      }
                      style={{ minHeight: 80, display: "grid", placeItems: "center" }}
                      onDragOver={(e) => {
                        e.preventDefault();
                        setDropSlotIdx(0);
                      }}
                      onDrop={(e) => void handleDropOnReadSlot(e, 0)}
                    >
                      <Empty>
                        {background ? "自动写作已提交，初稿完成后会在这里显示。" : isAiStreaming
                          ? "AI 正在连接模型并流式撰稿，实时内容即将呈现…"
                          : "正文尚为空。请切换到「编辑正文」撰写，或使用右侧 AI 共创起草。"}
                      </Empty>
                    </div>
                  ) : (
                    <>
                      {(() => {
                        const isDropActive = Boolean(draggingFigure || draggingExternal);
                        const renderSlot = (slotKey: number, lineIdx: number, label: string) => {
                          const hovered = dropSlotIdx === slotKey;
                          return (
                            <div
                              key={`slot-${slotKey}`}
                              className={
                                isDropActive
                                  ? hovered
                                    ? "studio-dropslot active over"
                                    : "studio-dropslot active"
                                  : hovered
                                    ? "studio-dropslot over"
                                    : "studio-dropslot"
                              }
                              onDragOver={(e) => {
                                e.preventDefault();
                                e.dataTransfer.dropEffect = "copy";
                                if (dropSlotIdx !== slotKey) setDropSlotIdx(slotKey);
                              }}
                              onDragLeave={() => {
                                if (dropSlotIdx === slotKey) setDropSlotIdx(null);
                              }}
                              onDrop={(e) => void handleDropOnReadSlot(e, lineIdx)}
                            >
                              {isDropActive ? (hovered ? `松手将配图插入此处（${label}）` : label) : null}
                            </div>
                          );
                        };
                        return (
                          <>
                            {renderSlot(0, 0, "文章开头")}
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
                                  {renderSlot(bIdx + 1, blk.endLine, `第 ${bIdx + 1} 块之后`)}
                                </div>
                              );
                            })}
                          </>
                        );
                      })()}
                      {aiPhase === "drafting" && (
                        <div className="tr-stream-bar" role="status" style={{ marginTop: 12 }}>
                          <span className="tr-stream-dot" aria-hidden="true" />
                          <span>正在实时生成后续章节…</span>
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}

              {canvasView === "edit" && (
                <div className="studio-editpane">
                  <textarea
                    key={liveText ? "preview" : "draft"}
                    ref={editorRef}
                    className="studio-textarea"
                    value={editorBody}
                    readOnly={isAiStreaming}
                    onChange={(e) => {
                      setBody(e.target.value);
                      setDirty(true);
                    }}
                    onPaste={handlePasteInEditor}
                    onDrop={handleDropInEditor}
                    onDragOver={(e) => e.preventDefault()}
                    placeholder="在这里撰写或修订 Markdown 正文..."
                  />
                  <div className="studio-editfoot">
                    <span>
                      {Array.from(editorBody).length} 字符 · {editorBody ? editorBody.split("\n").length : 0} 行
                      {liveText ? " · 实时预览，尚未保存" : isAiStreaming ? " · 流水线运行中，当前只读" : ""}
                    </span>
                    {!isAiStreaming && <span>
                      <kbd>Ctrl+V</kbd> 贴图 · <kbd>Ctrl+S</kbd> 保存
                    </span>}
                  </div>
                </div>
              )}

              {canvasView === "diff" && (
                <VersionCompareView
                  outputId={outputId}
                  currentRevisionId={record.revision_id}
                  revisions={revisions}
                  releases={releases}
                  fromRev={fromRev}
                  toRev={toRev}
                  onChangeFromRev={setFromRev}
                  onChangeToRev={setToRev}
                  onLoadRevision={loadRevisionAsDraft}
                  onDeleteRevisions={deleteSelectedRevisions}
                />
              )}

              {canvasView === "ppt" && pptStatus?.decks.length ? (
                <StudioPptPreview
                  key={pptStatus.decks[0].download_url}
                  decks={pptStatus.decks}
                  stale={Boolean(pptStatus.stale)}
                  busy={pptBusy}
                  canRegenerate={Boolean(pptStatus.generation_enabled) && !isAiLocked && !isAiBusy}
                  skills={pptSkills}
                  activeSkillName={pptStatus.skill_name || pptStatus.default_skill_name || "default_deck"}
                  activeEngine={pptStatus.engine || pptStatus.default_engine || "notebooklm"}
                  customPrompt={pptCustomPrompt}
                  onCustomPromptChange={setPptCustomPrompt}
                  onRegenerate={(skillName, engine, customPrompt) =>
                    void generatePpt(true, skillName, engine, customPrompt)
                  }
                />
              ) : null}

              {actionsOpen && (
                <StudioActions
                  record={record}
                  section={canvasView === "stage_audit" ? "audit" : "finalize"}
                  disabled={dirty || busy}
                  isAiLocked={isAiLocked}
                  audit={currentAudit}
                  releases={releases}
                  loading={historyLoading}
                  outlet={outlet}
                  onAudit={op => requestAudit(op, record, outlet, boundRefs, selectedModelUid)}
                  deepHunting={deepHunting}
                  aiPhase={aiPhase}
                  activeModelLabel={writingModelLabel}
                  onStopPipeline={() => stopAiOperation(pipelineOp.current)}
                  onGoToAudit={() => setCanvasView("stage_audit")}
                  onGoToPublish={() => setCanvasView("stage_publish")}
                  onGoToCompare={() => setCanvasView("diff")}
                  onActionDone={result => {
                    if (result) setAudit(result);
                    else setActionsRefreshTick(t => t + 1);
                    updated();
                  }}
                  chatBusy={chatBusy || background}
                  onHuntGap={request => void huntOutputGaps(request)}
                  onReviseFromAudit={(instruction, selection) => {
                    setDockMode("ai");
                    setMobilePane("dock");
                    void sendChat(instruction, "revise", isAiLocked && !selection ? "finalize" : "audit", "", selection);
                  }}
                />
              )}

              {canvasView === "stage_publish" && (
                <section aria-label="发布中心" className="workspace-form">
                  <h3>多平台发布与分发</h3>
                  {isAiLocked ? (
                    <div className="v5-focus-banner">
                      <span>
                        当前为 AI 撰稿模式，须先完成「2.撰稿 → 3.审计（通过） → 4.定稿」才可解锁发布；定稿后所有流程与人工撰稿完全一致。
                      </span>
                      <button
                        type="button"
                        className="workspace-primary"
                        onClick={() =>
                          setCanvasView(auditStatus === "pass" ? "stage_finalize" : "stage_audit")
                        }
                      >
                        {auditStatus === "pass" ? "前往 4.定稿" : "前往 3.审计"}
                      </button>
                    </div>
                  ) : (
                    <>
                      <p className="workspace-description">
                        {authorMode === "manual"
                          ? "人工撰稿默认已进入定稿流程，无需强制审计即可直接推送微信公众号、导出分享或派生多平台渠道稿。"
                          : needsRelease ? "当前修订尚未定稿，请先保存并重新定稿后再外发。" : "当前修订已定稿，可发布到微信公众号或其他平台。"}
                      </p>

                      <div className="workspace-card" style={{ padding: "12px 14px" }}>
                        <div className="workspace-cardhead">
                          <strong>1. 微信公众号草稿箱</strong>
                          {(wxResult || brief?.wechat_draft?.pushed_at) && (
                            <StatusPill tone="ok">
                              已推草稿箱 · {date(wxResult?.pushed_at || brief?.wechat_draft?.pushed_at || "")}
                            </StatusPill>
                          )}
                        </div>
                        <p className="workspace-note" style={{ margin: "4px 0 10px" }}>
                          自动转为微信兼容内联排版 HTML，并执行 P01 隐私边界脱敏校验。
                        </p>
                        <div className="workspace-actions" style={{ margin: 0 }}>
                          <button
                            type="button"
                            className="workspace-primary"
                            disabled={wxDeleting}
                            onClick={() => void openWxPublishModal()}
                          >
                            <Send size={14} /> 推送到微信公众号草稿箱
                          </button>
                          {brief?.wechat_draft?.media_id && (
                            <button
                              type="button"
                              className="workspace-btn"
                              disabled={wxDeleting}
                              onClick={() => void deleteWechatDraft()}
                            >
                              <Trash2 size={14} /> {wxDeleting ? "删除中…" : "从草稿箱删除"}
                            </button>
                          )}
                        </div>
                      </div>

                      <div className="workspace-card" style={{ padding: "12px 14px" }}>
                        <div className="workspace-cardhead">
                          <strong>2. 多平台草稿同步（Wechatsync）</strong>
                          {externalDraftEntries.length > 0 && (
                            <StatusPill tone="ok">
                              已同步 {externalDraftEntries.length} 个平台
                            </StatusPill>
                          )}
                        </div>
                        <p className="workspace-note" style={{ margin: "4px 0 10px" }}>
                          通过本机 Chrome「文章同步助手 Wechatsync」扩展零配置推送纯 Markdown 草稿（自动内联本地插图并执行 P01 隐私脱敏）。
                        </p>
                        {externalDraftEntries.length > 0 && (
                          <div className="workspace-actions" style={{ margin: "0 0 8px", flexWrap: "wrap" }}>
                            {externalDraftEntries.map(([plat, item]) =>
                              item.draft_url ? (
                                <a key={plat} className="workspace-btn" href={item.draft_url} target="_blank" rel="noopener noreferrer">
                                  <ExternalLink size={12} /> {item.display_name || plat}
                                </a>
                              ) : (
                                <span key={plat} className="workspace-note" style={{ margin: 0 }}>{item.display_name || plat}</span>
                              ),
                            )}
                          </div>
                        )}
                        <div className="workspace-actions" style={{ margin: 0 }}>
                          <button type="button" className="workspace-primary" onClick={openMultiSyncModal}>
                            <Share2 size={14} /> 同步到多平台草稿箱
                          </button>
                        </div>
                      </div>

                      {showPptAction && (
                        <div className="workspace-card" style={{ padding: "12px 14px" }}>
                          <div className="workspace-cardhead">
                            <strong>3. 演讲 PPT 生成</strong>
                            {hasPpt && (
                              <StatusPill tone={pptStatus?.stale ? "warn" : "ok"}>
                                {pptStatus?.stale ? "正文/配置已更新" : "已生成"}
                              </StatusPill>
                            )}
                          </div>
                          <p className="workspace-note" style={{ margin: "4px 0 10px" }}>
                            {hasPpt
                              ? `当前引擎：${pptDraftEngine === "native" ? "内置大模型（PPTX）" : "NotebookLM（视觉版）"} · 风格：${pptDraftSkill === CUSTOM_PPT_SKILL ? "自定义提示词" : (pptSkills.find((s) => s.name === pptDraftSkill)?.title || pptDraftSkill)}`
                              : "点击生成后将弹出窗口选择 PPT 引擎与视觉风格模板。"}
                          </p>
                          <div className="workspace-actions" style={{ margin: 0 }}>
                            {hasPpt ? (
                              <>
                                <button type="button" className={pptStatus?.stale ? "workspace-btn" : "workspace-primary"} onClick={showPpt}>
                                  <Presentation size={14} aria-hidden="true" /> 查看演讲 PPT
                                </button>
                                {pptStatus?.generation_enabled && (
                                  <AiStopButton
                                    className={pptStatus?.stale ? "workspace-primary" : "workspace-btn"}
                                    busy={pptBusy}
                                    busyLabel="PPT 生成中…"
                                    onStop={() => stopAiOperation(pptOp.current)}
                                    onClick={() => setPptModalForce(true)}
                                    disabled={pptBusy || isAiLocked || isAiBusy}
                                    icon={<RefreshCw size={14} aria-hidden="true" />}
                                  >
                                    重新生成
                                  </AiStopButton>
                                )}
                              </>
                            ) : (
                              <AiStopButton
                                className="workspace-primary"
                                busy={pptBusy}
                                busyLabel="PPT 生成中…"
                                onStop={() => stopAiOperation(pptOp.current)}
                                onClick={() => setPptModalForce(true)}
                                disabled={pptActionDisabled}
                                icon={<Presentation size={14} aria-hidden="true" />}
                              >
                                生成演讲 PPT
                              </AiStopButton>
                            )}
                          </div>
                        </div>
                      )}

                      <div className="workspace-card" style={{ padding: "12px 14px" }}>
                        <strong>{showPptAction ? "4. 独立分享与文档导出" : "3. 独立分享与文档导出"}</strong>
                        <div className="workspace-actions" style={{ margin: "8px 0 0" }}>
                          <a
                            className="workspace-btn"
                            href={shareUrl}
                            aria-disabled={!shareUrl}
                          >
                            <Share2 size={14} /> {shareUrl ? "分享独立 HTML" : "保存并完成定稿后分享 HTML"}
                          </a>
                          <button type="button" className="workspace-btn" onClick={downloadMarkdown}>
                            <Download size={14} /> 导出 Markdown (.md)
                          </button>
                        </div>
                      </div>

                      <div className="workspace-card" style={{ padding: "12px 14px" }}>
                        <strong>{showPptAction ? "5. 其他平台渠道稿派生与发布" : "4. 其他平台渠道稿派生与发布"}</strong>
                        <p className="workspace-note" style={{ margin: "4px 0 8px" }}>
                          一键派生 Markdown 博客、微博短内容或公众号渠道稿（若尚未定稿将自动以当前草稿生成 Release 后派生）。
                        </p>
                        <div className="workspace-toolbar" style={{ marginBottom: 8 }}>
                          <select
                            value={selChannel}
                            onChange={(e) =>
                              setSelChannel(e.target.value as ChannelVariant["channel"])
                            }
                          >
                            <option value="wechat_official_account">微信公众号</option>
                            <option value="markdown_blog">个人 Markdown 博客</option>
                            <option value="weibo">微博短内容</option>
                          </select>
                          <button
                            type="button"
                            className="workspace-primary"
                            disabled={variantBusy === "create" || busy || isAiBusy || chatBusy}
                            onClick={async () => {
                              setVariantBusy("create");
                              setError("");
                              try {
                                const relId = await ensureReleaseForVariant();
                                if (!relId) return;
                                await api(`/studio/masters/${encodeURIComponent(outputId)}/${encodeURIComponent(relId)}/variants`, {
                                  method: "POST",
                                  body: JSON.stringify({ channel: selChannel }),
                                });
                                await loadOutputBundle();
                                setNotice("已派生渠道发布稿，可执行预检与发布。");
                              } catch (e) {
                                setError(message(e));
                              } finally {
                                setVariantBusy("");
                              }
                            }}
                          >
                            {variantBusy === "create" ? "派生中…" : "一键生成渠道稿"}
                          </button>
                        </div>

                        {variants.map((v) => (
                          <article key={v.id} className="workspace-noteitem">
                            <div className="workspace-cardhead">
                              <strong>
                                [{v.channel === "wechat_official_account" ? "微信公众号" : v.channel === "markdown_blog" ? "Markdown 博客" : "微博短内容"}] {v.title}
                              </strong>
                              <StatusPill
                                tone={
                                  ["approved", "published_manually", "pushed_to_draft"].includes(v.status)
                                    ? "ok"
                                    : "neutral"
                                }
                              >
                                {v.status === "pushed_to_draft"
                                  ? "已推草稿箱"
                                  : v.status === "published_manually"
                                    ? "已手动发布"
                                    : v.status === "approved"
                                      ? "已授权"
                                      : v.status === "preflight_passed"
                                        ? "预检通过"
                                        : "待预检"}
                              </StatusPill>
                            </div>
                            <div className="workspace-actions" style={{ margin: "6px 0 0" }}>
                              <button
                                type="button"
                                className="workspace-btn"
                                disabled={actions.busy}
                                onClick={() => void actions.run(async () => {
                                  await api(`/studio/variants/${v.id}/preflight`, {
                                    method: "POST",
                                    body: JSON.stringify({}),
                                  });
                                  await loadOutputBundle();
                                })}
                              >
                                执行预检
                              </button>
                              <button
                                type="button"
                                className="workspace-btn"
                                disabled={actions.busy}
                                onClick={() => void actions.run(async () => {
                                  const r = await api<{ safe_html: string }>(`/studio/variants/${v.id}/render`);
                                  setVariantPreview({ title: v.title, safe_html: r.safe_html });
                                })}
                              >
                                预览 HTML
                              </button>
                              <input
                                placeholder="发布账号说明"
                                value={variantAccountLabel[v.id] || ""}
                                onChange={(e) => setVariantAccountLabel((current) => ({ ...current, [v.id]: e.target.value }))}
                                style={{ maxWidth: 160 }}
                              />
                              <button
                                type="button"
                                className="workspace-btn"
                                onClick={async () => {
                                  try {
                                    await api(`/studio/variants/${v.id}/approve`, {
                                      method: "POST",
                                      body: JSON.stringify({
                                        account_label: variantAccountLabel[v.id] || "个人账号发布",
                                        confirm: true,
                                      }),
                                    });
                                    await loadOutputBundle();
                                  } catch (e) {
                                    setError(message(e));
                                  }
                                }}
                              >
                                人工授权
                              </button>
                              {v.approval.wechat_app_id && (
                                <span className="workspace-note">已授权公众号 <code>{v.approval.wechat_app_id}</code></span>
                              )}
                              {["approved", "pushed_to_draft"].includes(v.status) && (
                                <button
                                  type="button"
                                  className="workspace-primary"
                                  onClick={async () => {
                                    try {
                                      await api(`/studio/variants/${v.id}/published-manually`, {
                                        method: "POST",
                                        body: JSON.stringify({ note: "已在创作区发布" }),
                                      });
                                      await loadOutputBundle();
                                      updated();
                                    } catch (err) {
                                      setError(message(err));
                                    }
                                  }}
                                >
                                  标记已发布
                                </button>
                              )}
                            </div>
                          </article>
                        ))}
                        {variantPreview && (
                          <div className="workspace-wechatpreview" style={{ marginTop: 10 }}>
                            <div dangerouslySetInnerHTML={{ __html: variantPreview.safe_html }} />
                          </div>
                        )}
                      </div>
                    </>
                  )}
                </section>
              )}
            </div>
          </main>

          <aside
            className={
              mobilePane === "dock" ? "studio-dock" : "studio-dock hide-mobile"
            }
          >
            <div className="studio-dockhead">
              <div className="v5-segmented studio-docktabs" role="tablist" aria-label="右侧协作面板">
                <button
                  type="button"
                  role="tab"
                  aria-selected={dockMode === "ai"}
                  className={dockMode === "ai" ? "active" : ""}
                  onClick={() => setDockMode("ai")}
                >
                  <Sparkles size={13} aria-hidden="true" /> AI 助手
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={dockMode === "evidence"}
                  className={dockMode === "evidence" ? "active" : ""}
                  onClick={() => setDockMode("evidence")}
                >
                  关联智库 ({boundRefs.length + filteredDockRelated.length})
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={dockMode === "figures"}
                  className={dockMode === "figures" ? "active" : ""}
                  onClick={() => setDockMode("figures")}
                  title="配图区：上传、点击或拖拽插入正文"
                >
                  <ImageIcon size={13} aria-hidden="true" /> 配图 ({figures.length})
                </button>
              </div>
            </div>

            {dockMode === "evidence" && (
              <div className="studio-chat" style={{ padding: "10px 12px", overflowY: "auto", flex: 1 }}>
                {boundRefs.length > 0 && (
                  <div className="studio-refbox">
                    <div className="studio-refbox-head">
                      <strong>
                        <BookmarkCheck size={14} /> 本文参考材料（起草 / 对话 / 审计共用）({boundRefs.length})
                      </strong>
                    </div>
                    {boundRefs.map((ref) => {
                      const pdfUrl = ref.type === "item" && ref.media_type === "application/pdf" ? libraryPdfUrl(ref.id) : "";
                      return (
                        <div key={`${ref.type}:${ref.id}`} className="studio-refcard">
                          <div className="studio-refcard-meta">
                            <span className="v5-badge mica">
                              {ref.type === "knowledge_page" ? "L2 知识页" : ref.type === "note" ? "精读笔记" : "原始资料"}
                            </span>
                            <span className="v5-badge">{refGranularity(ref)}</span>
                            {ref.domain && <span>{ref.domain}</span>}
                            {ref.visibility === "local_only" && <LocalBadge />}
                          </div>
                          <b className="studio-refcard-title">{ref.title}</b>
                          {ref.excerpt && (
                            <small className="studio-refcard-excerpt">{ref.excerpt}</small>
                          )}
                          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                            <button
                              type="button"
                              className="v5-btn soft"
                              style={{ padding: "3px 9px", fontSize: 11 }}
                              disabled={refsBusy}
                              onClick={() => void toggleRef({ type: ref.type, id: ref.id })}
                            >
                              移出参考
                            </button>
                            <button
                              type="button"
                              className="v5-btn"
                              style={{ padding: "3px 9px", fontSize: 11 }}
                              onClick={() =>
                                void insertEvidenceCitation(
                                  ref.type === "knowledge_page" ? "knowledge_page" : "item",
                                  ref.id,
                                  ref.title,
                                  ref.excerpt || ref.title,
                                  `${ref.domain || "智库"} · 带入创作平台`,
                                )
                              }
                            >
                              ＋ 插入引用
                            </button>
                            {ref.type !== "note" && <button
                              type="button"
                              className="v5-btn soft"
                              style={{ padding: "3px 8px", fontSize: 11 }}
                              title="原地全屏阅读原文（不离开当前草稿）"
                              onClick={() => setReadingRef({
                                type: ref.type === "knowledge_page" ? "knowledge_page" : "item",
                                id: ref.id,
                              })}
                            >
                              <ExternalLink size={11} aria-hidden="true" /> {pdfUrl ? "阅读 PDF 原件" : "原文"}
                            </button>}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}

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
                      fontSize: 12.5,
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
                  <span style={{ fontSize: 12.5, color: "var(--v5-muted)" }}>
                    全库召回 {filteredDockRelated.length} 篇强关联资料
                  </span>
                  <AiStopButton
                    className="v5-btn primary"
                    style={{ padding: "4px 10px", fontSize: 11 }}
                    busy={deepHunting}
                    busyLabel="深挖补证中…"
                    onStop={() => stopAiOperation(deepOp.current)}
                    onClick={() => void huntOutputGaps()}
                    icon={<Radar size={13} aria-hidden="true" />}
                  >
                    针对本文缺口深挖
                  </AiStopButton>
                </div>

                {deepFindings.filter((f) => f.status !== "dismissed").length > 0 && (
                  <div style={{ marginBottom: 10 }}>
                    <strong style={{ fontSize: 12.5, color: "var(--v5-mica-strong)", display: "block", marginBottom: 6 }}>
                      本文深挖线索 ({deepFindings.filter((f) => f.status !== "dismissed").length})
                    </strong>
                    {deepFindings
                      .filter((f) => f.status !== "dismissed")
                      .map((f) => (
                        <div key={f.id} className="workspace-card" style={{ padding: "9px 11px", marginBottom: 8 }}>
                          <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 6, marginBottom: 3 }}>
                            <b style={{ fontSize: 12.5 }}>
                              <a href={f.url} target="_blank" rel="noreferrer">{f.title}</a>
                            </b>
                            {f.status === "kept" && <span className="v5-badge ok" style={{ flexShrink: 0 }}>✅ 已入智库</span>}
                          </div>
                          <small style={{ color: "var(--v5-muted)", display: "block", marginBottom: 4 }}>
                            {f.impact} · {f.source} {f.key_params ? `· ${f.key_params}` : ""}
                          </small>
                          <small style={{ display: "block", marginBottom: 6 }}>{f.summary}</small>
                          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                            {f.status !== "kept" && (
                              <button
                                type="button"
                                className="v5-btn primary"
                                style={{ padding: "3px 9px", fontSize: 11 }}
                                disabled={keepingFindingId === f.id}
                                onClick={() => void keepDeepFinding(f)}
                              >
                                {keepingFindingId === f.id ? "存入中…" : "📥 存入并参考"}
                              </button>
                            )}
                            <button
                              type="button"
                              className="v5-btn"
                              style={{ padding: "3px 9px", fontSize: 11 }}
                              onClick={() =>
                                void insertEvidenceCitation(
                                  "deep_intel",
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

                <strong style={{ fontSize: 12.5, color: "var(--v5-mica-strong)", display: "block", marginBottom: 6 }}>
                  与当前草稿强关联的智库核心资料 ({filteredDockRelated.length})
                </strong>
                {filteredDockRelated.map((d) => {
                  return (
                    <div key={`${d.target_type}:${d.id}`} className="workspace-card" style={{ padding: "9px 11px", marginBottom: 8 }}>
                      <b style={{ fontSize: 12.5, display: "block", marginBottom: 3 }}>{d.title}</b>
                      <small style={{ color: "var(--v5-muted)", display: "block", marginBottom: 6 }}>
                        {d.reason} · {d.primary_topic}
                      </small>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        <button
                          type="button"
                          className="v5-btn soft"
                          style={{ padding: "3px 9px", fontSize: 11 }}
                          disabled={refsBusy}
                          onClick={() => void toggleRef({ type: d.target_type, id: d.id })}
                        >
                          加入参考
                        </button>
                        <button
                          type="button"
                          className="v5-btn"
                          style={{ padding: "3px 9px", fontSize: 11 }}
                          onClick={() =>
                            void insertEvidenceCitation(
                              d.target_type === "knowledge_page" ? "knowledge_page" : "item",
                              d.id,
                              d.title,
                              d.summary || d.title,
                              `${d.primary_topic} · ${d.reason}`,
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
                    <strong style={{ fontSize: 12.5, color: "var(--v5-mica-strong)", display: "block", margin: "12px 0 6px" }}>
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
                          style={{ padding: "3px 9px", fontSize: 11 }}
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
            {boundRefs.length > 0 && (
              <div className="v5-pinned-bar">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 4 }}>
                  <small style={{ fontWeight: 600, color: "var(--v5-mica-strong)" }}>
                    已关联 {boundRefs.length} 篇参考资料（起草/对话/审计共用）
                  </small>
                  <button
                    type="button"
                    className="workspace-text"
                    style={{ fontSize: 11, padding: 0 }}
                    onClick={() => setDockMode("evidence")}
                  >
                    增减资料
                  </button>
                </div>
                <div style={{ display: "flex", gap: 5, flexWrap: "wrap" }}>
                  {boundRefs.map((p) => (
                    <span key={`${p.type}:${p.id}`} className="v5-badge mica" title={`${p.title}（${refGranularity(p)}）`}>
                      {p.title.slice(0, 16)}{p.title.length > 16 ? "…" : ""} · {refGranularity(p)}
                      <button
                        type="button"
                        disabled={refsBusy}
                        onClick={() => void toggleRef({ type: p.type, id: p.id })}
                        aria-label={`移出参考 ${p.title}`}
                        style={{ background: "none", border: 0, color: "inherit", padding: "0 0 0 3px", cursor: "pointer" }}
                      >
                        ×
                      </button>
                    </span>
                  ))}
                </div>
              </div>
            )}
            {brief?.evidence_brief && (
              <details className="v5-pinned-bar" style={{ fontSize: 11.5 }}>
                <summary style={{ cursor: "pointer", fontWeight: 600 }}>
                  证据账本（硬数据 {brief.evidence_brief.facts?.length ?? 0} · 张力 {brief.evidence_brief.tensions?.length ?? 0} · 缺口 {brief.evidence_brief.gaps?.length ?? 0}）
                </summary>
                {!!brief.evidence_brief.tensions?.length && <div style={{ marginTop: 4 }}><b>跨源张力：</b>{brief.evidence_brief.tensions.join("；")}</div>}
                {!!brief.evidence_brief.gaps?.length && <div style={{ marginTop: 4 }}><b>待补证缺口：</b>{brief.evidence_brief.gaps.join("；")}</div>}
              </details>
            )}
            {selectedExcerpt && (
              <div className="studio-excerpt">
                <span>已锚定段落（改稿将仅重写本段）：{selectedExcerpt.slice(0, 60)}…</span>
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() => {
                    setAnchorEndLine(null);
                    setSelectedExcerpt("");
                  }}
                >
                  清除
                </button>
              </div>
            )}

            <div className="studio-chatlist">
              {chatMsgs.length === 0 && huntRuns.length === 0 ? (
                <div className="workspace-stack">
                  <p className="workspace-note">
                    输入框默认用于对话讨论（不改动正文）；需要落地时点气泡下的「按此建议改稿」，或用底部「{selectedExcerpt.trim() ? "局部改稿" : "改稿出新版"}」直接生成新版本（点击左侧段落可锚定局部改写）。
                  </p>
                  {STARTER_PROMPTS.map((sp) => (
                    <button
                      key={sp}
                      type="button"
                      className="workspace-btn"
                      onClick={() => sendChat(sp, "discuss")}
                    >
                      {sp}
                    </button>
                  ))}
                </div>
              ) : (
                chatMsgs.map((m) => {
                  const meta = m.role === "assistant" ? parseReviseCard(m.content) : null;
                  if (meta) {
                    const canRollback = meta.to_rev === record.revision_id && !dirty;
                    return (
                      <div key={m.id} className="studio-bubble studio-revise-card">
                        <div className="studio-bubblemeta">
                          <span>
                            <Wand2 size={12} aria-hidden="true" />
                            {meta.scope === "local" ? "局部锚定改稿" : "全文改稿"} · {meta.from_ver} → {meta.to_ver}
                          </span>
                          <small className="v5-tabular">
                            <span className="studio-plus">+{meta.added}</span> / <span className="studio-minus">-{meta.removed}</span> 行
                            {m.duration_ms > 0 ? ` · ${formatDuration(m.duration_ms)}` : ""}
                          </small>
                        </div>
                        <div className="workspace-actions">
                          <button
                            type="button"
                            className="workspace-btn"
                            onClick={() => {
                              setFromRev(meta.from_rev);
                              setToRev(meta.to_rev);
                              setCanvasView("diff");
                            }}
                          >
                            <GitCompare size={12} /> 查看 Diff
                          </button>
                          {canRollback && (
                            <button
                              type="button"
                              className="workspace-btn"
                              disabled={busy || chatBusy}
                              onClick={() => void rollbackRevise(meta.from_rev)}
                            >
                              <History size={12} /> 撤销本次改稿
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  }
                  const isLong = m.role === "user" && (m.content.length > 260 || m.content.split("\n").length > 6);
                  const expanded = Boolean(expandedMsgs[m.id]);
                  return (
                    <div key={m.id} className={`studio-bubble ${m.role}`}>
                      <div className="studio-bubblemeta">
                        <span>{m.role === "user" ? "我" : m.model || "助手"}</span>
                        {m.duration_ms > 0 && <small className="v5-tabular">{formatDuration(m.duration_ms)}</small>}
                      </div>
                      {m.role === "user" ? (
                        <>
                          <div className={isLong && !expanded ? "studio-msg-clamp" : undefined}>
                            <MarkdownView content={m.content} compact allowRemoteImages={false} />
                          </div>
                          {isLong && (
                            <button
                              type="button"
                              className="studio-msg-toggle"
                              onClick={() => setExpandedMsgs((prev) => ({ ...prev, [m.id]: !prev[m.id] }))}
                            >
                              {expanded ? "收起" : "展开全部"}
                            </button>
                          )}
                        </>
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
                                `请严格采纳以下共创方案进行修改：\n\n${m.content}`,
                                "revise",
                              )
                            }
                          >
                            <Wand2 size={12} /> {selectedExcerpt.trim() ? "按此建议局部改稿" : "按此建议改稿出新版"}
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
                            onClick={async () => {
                              if (dirty && !(await confirmDialog({
                                title: "设为草稿",
                                message: "设为草稿将替换当前未保存的修改，是否继续？",
                                confirmLabel: "确认覆盖",
                              }))) return;
                              setBody(m.content);
                              setDirty(true);
                              setCanvasView("edit");
                            }}
                          >
                            设为草稿
                          </button>
                        </div>
                      )}
                    </div>
                  );
                })
              )}
              {huntRuns.map((run) => (
                <StudioDeepHuntCard
                  key={run.id}
                  run={run}
                  keepingId={keepingFindingId}
                  chatBusy={chatBusy}
                  onStop={() => stopAiOperation(deepOp.current)}
                  onReview={showReview}
                  onKeep={(f) => void keepDeepFinding(f)}
                  onInsertCitation={(f) =>
                    void insertEvidenceCitation("deep_intel", f.id, f.title, f.summary, `${f.source} · ${f.url}`)
                  }
                  onReviseWithFinding={(f) =>
                    void sendChat(
                      `请结合这条定向补证得到的新证据修订文稿相关段落，保留准确量化口径并补充出处（${f.source} · ${f.url}）：\n\n标题：${f.title}${f.key_params ? `\n关键参数：${f.key_params}` : ""}\n摘要：${f.summary}\n关联价值：${f.why_relevant}`,
                      "revise",
                      "audit",
                      "",
                    )
                  }
                />
              ))}
              {chatBusy && (
                <div className="studio-bubble assistant studio-thinking" role="status" aria-live="polite">
                  <span className="v5-chat-live-pill">
                    <span className="v5-chat-live-dot" aria-hidden="true" />
                    {writingModelLabel} 正在思考生成{aiElapsedSec > 0 ? ` · ${aiElapsedSec}s` : "…"}
                  </span>
                </div>
              )}
              <div ref={chatBottomRef} />
            </div>

            <div className={`studio-composer${chatBusy || isAiBusy ? " is-working" : ""}`}>
              <div className="studio-composer-box">
                <textarea
                  rows={2}
                  value={chatInput}
                  onChange={(e) => setChatInput(e.target.value)}
                  onKeyDown={(e) => {
                    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                      e.preventDefault();
                      void sendChat(undefined, "discuss");
                    }
                  }}
                  placeholder={
                    selectedExcerpt.trim()
                      ? "围绕已锚定段落与 AI 讨论（Ctrl+Enter 发送）；点「局部改稿」仅重写该段..."
                      : "与 AI 讨论观点、结构或润色段落（Ctrl+Enter 发送）..."
                  }
                />
                <div className="studio-composerbar">
                  <select
                    className="studio-composer-model"
                    value={selectedModelUid}
                    onChange={(e) => setSelectedModelUid(e.target.value)}
                    aria-label="选择共创模型"
                    title="选择本次创作协作使用的模型"
                  >
                    <option value="">{poolModels.length ? "跟随写作路由" : "尚未启用模型（请前往设置配置）"}</option>
                    {poolModels.map((m) => (
                      <option key={m.uid} value={m.uid}>
                        {modelChoiceLabel(m, poolModels)}
                      </option>
                    ))}
                  </select>
                  <AiStopButton
                    className="workspace-primary"
                    busy={chatBusy}
                    busyLabel="生成中…"
                    onStop={() => stopAiOperation(chatOp.current)}
                    onClick={() => void sendChat(undefined, "discuss")}
                    disabled={!chatInput.trim()}
                    aria-label={chatBusy ? "停止生成" : "发送讨论"}
                    title="发送讨论（不改动正文）"
                    icon={<Send size={13} aria-hidden="true" />}
                  >
                    讨论
                  </AiStopButton>
                  <button
                    type="button"
                    className="workspace-btn"
                    disabled={chatBusy || !chatInput.trim()}
                    onClick={() => void sendChat(undefined, "revise")}
                    aria-label={selectedExcerpt.trim() ? "局部改稿" : "改稿出新版"}
                    title={
                      selectedExcerpt.trim()
                        ? "按指令仅修订已锚定段落并保存为新版本"
                        : "按指令修订全文并保存为新版本"
                    }
                  >
                    <Wand2 size={13} aria-hidden="true" /> {selectedExcerpt.trim() ? "局部改稿" : "改稿出新版"}
                  </button>
                  {(chatMsgs.length > 0 || huntRuns.length > 0) && (
                    <button
                      type="button"
                      className="workspace-btn studio-composer-clear"
                      disabled={chatBusy || deepHunting}
                      onClick={clearChat}
                      aria-label="清空对话"
                      title="清空对话"
                    >
                      <Trash2 size={13} aria-hidden="true" />
                    </button>
                  )}
                </div>
              </div>
            </div>

              </>
            )}

            {dockMode === "figures" && (
              <div className="studio-dock-figures">
                <div className="studio-figsubtabs" role="tablist" aria-label="配图来源">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={figTab === "own"}
                    className={figTab === "own" ? "active" : ""}
                    onClick={() => setFigTab("own")}
                  >
                    本篇配图 ({figures.length})
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={figTab === "shared"}
                    className={figTab === "shared" ? "active" : ""}
                    onClick={() => setFigTab("shared")}
                    title="跨文章复用的公共配图，按分组管理"
                  >
                    公共图库
                  </button>
                </div>

                {figTab === "own" ? (
                  <>
                    <div className="workspace-toolbar">
                      <small className="workspace-fill">
                        点击插图到光标处；或拖拽到正文段落间插入
                      </small>
                      <button
                        type="button"
                        className="workspace-btn"
                        onClick={() => figImportRef.current?.click()}
                      >
                        <ImagePlus size={13} /> 上传
                      </button>
                    </div>
                    <div className="studio-figstrip-list" style={{ overflowY: "auto" }}>
                      {figures.length === 0 ? (
                        <p className="workspace-note" style={{ margin: 8 }}>
                          暂无配图。点击「上传」或直接在正文 Ctrl+V 粘贴截图。专属本文的图放这里，通用图示可放到「公共图库」复用。
                        </p>
                      ) : (
                        figures.map((fig) => (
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
                            title={`点击插入到光标处，或拖拽到正文段落间 ${fig.name}`}
                          >
                            <img src={fig.path} alt={fig.name} />
                            <span>{fig.name}</span>
                            <button
                              type="button"
                              className="workspace-btn"
                              style={{ padding: "1px 7px", fontSize: 11 }}
                              onClick={(e) => { e.stopPropagation(); void actions.run(async () => {
                                await api(
                                  `/outputs/${encodeURIComponent(outputId)}/figures/${encodeURIComponent(fig.name)}`,
                                  { method: "DELETE" },
                                );
                                setFigures((prev) => prev.filter((x) => x.name !== fig.name));
                              }); }}
                            >
                              删除
                            </button>
                          </div>
                        ))
                      )}
                    </div>
                  </>
                ) : (
                  <SharedFigureLibrary
                    onInsert={(md) => {
                      insertAtCursor(md);
                      setCanvasView("edit");
                      setNotice("已插入公共图库配图。");
                    }}
                    onNotice={(text) => setNotice(text)}
                  />
                )}
              </div>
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
            {wxCfg?.app_id && wxCfg?.secret_configured && (
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13 }}>
                <span className="workspace-note" style={{ margin: 0 }}>当前绑定公众号：<code>{wxCfg.app_id}</code></span>
                <button
                  type="button"
                  className="workspace-btn"
                  disabled={wxBusy}
                  onClick={async () => {
                    setWxBusy(true);
                    setError("");
                    setWxStatus(null);
                    try {
                      const res = await api<{ message: string }>("/settings/wechat/test", { method: "POST", body: "{}" });
                      setWxStatus({ ok: true, text: res.message });
                    } catch (err) {
                      setWxStatus({ ok: false, text: message(err) });
                    } finally {
                      setWxBusy(false);
                    }
                  }}
                >
                  测试连通
                </button>
                <button
                  type="button"
                  className="workspace-btn"
                  disabled={wxBusy}
                  onClick={() => {
                    if (!wxEditCreds && !wxAppId) setWxAppId(wxCfg.app_id);
                    setWxEditCreds((v) => !v);
                  }}
                >
                  {wxEditCreds ? "收起凭证编辑" : "修改凭证"}
                </button>
              </div>
            )}
            {(!wxCfg?.app_id || !wxCfg?.secret_configured || wxEditCreds) && (
              <div className="v5-focus-banner">
                <span>{wxCfg?.secret_configured ? "更新微信公众号凭证（仅存本机 .secrets.json）" : "首次使用需绑定微信公众号凭证（仅存本机 .secrets.json）"}</span>
                <div className="workspace-two" style={{ marginTop: 8 }}>
                  <label>
                    公众号 AppID
                    <input value={wxAppId} onChange={(e) => setWxAppId(e.target.value)} placeholder="wx..." />
                  </label>
                  <label>
                    AppSecret
                    <input type="password" value={wxSecret} onChange={(e) => setWxSecret(e.target.value)} placeholder={wxCfg?.secret_configured ? "留空则保留现有密钥" : "输入 AppSecret"} />
                  </label>
                </div>
                <button
                  type="button"
                  className="workspace-btn"
                  style={{ marginTop: 6 }}
                  disabled={wxBusy || !wxAppId.trim() || (!wxCfg?.secret_configured && !wxSecret.trim())}
                  onClick={async () => {
                    setWxBusy(true);
                    setError("");
                    setWxStatus(null);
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
                      setWxEditCreds(false);
                      setWxStatus({ ok: true, text: "公众号凭证已保存到本机。" });
                    } catch (err) {
                      setWxStatus({ ok: false, text: message(err) });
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
                <input value={title} maxLength={64} onChange={(e) => { setTitle(e.target.value); setDirty(true); }} />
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
                {wxResult.reused ? "已取得先前的草稿箱回执" : "已写入微信公众号草稿箱"}（media_id {wxResult.media_id}）。请到公众号后台核对预览并发布。
              </p>
            )}
            {wxStatus && (
              <p className={wxStatus.ok ? "workspace-banner" : "workspace-error"} role={wxStatus.ok ? "status" : "alert"} style={{ margin: 0 }}>
                {wxStatus.text}
              </p>
            )}
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button
                type="button"
                className="workspace-primary"
                disabled={wxBusy || !wxConfirmPublic}
                onClick={async () => {
                  const retryToken = wxStatus?.retryToken;
                  setWxBusy(true);
                  setError("");
                  setWxStatus(null);
                  setWxResult(null);
                  try {
                    if (dirty && !(await saveDraft())) {
                      setWxStatus({ ok: false, text: "正文保存失败，请先修正错误后重试推送" });
                      return;
                    }
                    const pushed = await api<{ media_id: string; pushed_at: string; reused?: boolean; skipped_images?: string[]; wechat_draft?: OutputBrief["wechat_draft"] }>(
                      `/outputs/${encodeURIComponent(outputId)}/wechat-draft`,
                      {
                        method: "POST",
                        timeoutMs: 120000,
                        body: JSON.stringify({
                          title,
                          author: wxAuthor,
                          digest: wxDigest,
                          thumb_media_id: wxThumbId,
                          use_first_figure: wxUseFirstFig,
                          confirm_public: wxConfirmPublic,
                          strip_private: true,
                          retry_token: retryToken,
                        }),
                      },
                    );
                    setWxResult(pushed);
                    if (pushed.skipped_images?.length) {
                      setWxStatus({ ok: false, text: `草稿已保存，但有 ${pushed.skipped_images.length} 张正文插图上传失败已降为占位：${pushed.skipped_images.join("、")}` });
                    }
                    if (pushed.wechat_draft) {
                      setBrief((prev) =>
                        prev ? { ...prev, wechat_draft: pushed.wechat_draft } : prev,
                      );
                    }
                    updated();
                  } catch (err) {
                    const token = err instanceof ApiError && err.code === "wechat_draft_unconfirmed"
                      ? err.details?.retry_token : undefined;
                    setWxStatus({ ok: false, text: message(err), retryToken: typeof token === "string" ? token : undefined });
                  } finally {
                    setWxBusy(false);
                  }
                }}
              >
                <Send size={14} />
                {wxBusy ? "正在推送…" : wxStatus?.retryToken ? "已核对草稿箱无此稿，重试" : "一键推送到公众号草稿箱"}
              </button>
              <button type="button" className="workspace-btn" disabled={wxBusy} onClick={() => setWxModalOpen(false)}>
                关闭
              </button>
            </div>
          </div>
        </Modal>
      )}
      {syncModalOpen && (
        <MultiPlatformSyncModal
          outputId={outputId}
          title={title}
          figureCount={figures.length}
          dirty={dirty}
          saveDraft={saveDraft}
          initialAccountsPromise={syncAccountsPromise}
          onClose={() => setSyncModalOpen(false)}
          onSynced={(drafts) => {
            setBrief((prev) => (prev ? { ...prev, external_drafts: drafts } : prev));
            updated();
          }}
        />
      )}
      {pptModalForce !== null && (
        <PptGenerateModal
          skills={pptSkills}
          initialEngine={pptDraftEngine}
          initialSkill={pptDraftSkill}
          initialCustomPrompt={pptCustomPrompt}
          isRegenerate={hasPpt}
          dirty={dirty}
          onClose={() => setPptModalForce(null)}
          onConfirm={(engine, skillName, customPrompt) => {
            const force = pptModalForce;
            setPptModalForce(null);
            setPptDraftEngine(engine);
            setPptDraftSkill(skillName);
            setPptCustomPrompt(customPrompt);
            void generatePpt(force, skillName, engine, customPrompt);
          }}
        />
      )}
      {readingRef && createPortal(
        <TechnicalReadingWorkbench
          key={`studio-read:${readingRef.type}:${readingRef.id}`}
          targetType={readingRef.type}
          targetId={readingRef.id}
          initialLayout="source"
          backLabel="返回工坊"
          onClose={() => setReadingRef(null)}
        />,
        document.querySelector(".workspace-app") || document.body,
      )}
    </section>
  );
}
