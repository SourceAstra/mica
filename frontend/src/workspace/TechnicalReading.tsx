import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import {
  AppWindow,
  ChevronLeft,
  ChevronRight,
  Download,
  Layers,
  AlertCircle,
  ArrowLeft,
  ArrowUp,
  ArrowUpRight,
  BookmarkPlus,
  BookOpen,
  Check,
  Columns2,
  Cpu,
  PanelRight,
  RefreshCw,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { api, message, streamSse } from "./api";
import { LocalBadge } from "./ui";
import { newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { StopGlyph } from "./AiStopButton";
import {
  EVALUATION_OPTIONS,
  EvaluationBadge,
  LOCAL_ONLY_EVAL_NOTE,
  normalizeUnifiedVerdict,
  submitUnifiedFeedback,
  UNIFIED_VERDICT_LABELS,
} from "./EvaluationBadge";
import type { EvaluateResponse } from "./EvaluationBadge";
import { DiscoveryPaperActions } from "./DiscoveryPaperActions";
import { GeminiReading } from "./GeminiReading";
import type { ExternalReadingReport } from "./GeminiReading";
import { MarkdownView } from "./MarkdownView";
import { modelChoiceLabel } from "./modelPool";
import { ReadingOriginalPane, useReadingOriginal } from "./ReadingOriginalPane";
import type { OriginalView } from "./ReadingOriginalPane";
import { RelatedDocsPanel, type ThemeSynthesisPayload } from "./RelatedDocsPanel";
import { ReadingReportEditor } from "./ReadingReportEditor";
import { settingsLocation } from "./routes";
import { KeepTopicsModal } from "./TopicTagsModal";
import type { DiscoveryPaper, KnowledgeEntry, ReaderChatMessage, ReadingCardClaim, ReadingEvaluation, UnifiedFeedbackVerdict } from "./types";
import { useReaderChat } from "./useReaderChat";
import "./technicalReading.css";

type TargetType = "candidate" | "item" | "knowledge_page";

type ReadingPassage = {
  id: string;
  locator: string;
  quote: string;
};

type ReadingAttachment = {
  has_attachment: boolean;
  kind: "pdf" | null;
  downloaded: boolean;
  pdf_url: string;
  download_url: string;
  html_url?: string;
  item_id?: string | null;
};

type ReadingReportView = {
  status: "not_generated" | "generating" | "ready";
  source: null | { id: string; title: string; url: string; coverage: "full_text" | "excerpt" };
  language: string;
  saved_language?: string | null;
  markdown?: string;
  report: null | { id?: string; model_uid?: string; created_at?: string; edited_at?: string };
};

export type ReadingWorkspaceResponse = {
  target_type: TargetType;
  target_id: string;
  material_revision?: number;
  title: string;
  summary?: string;
  domain: string;
  url: string;
  visibility: string;
  prepared: boolean;
  attachment: ReadingAttachment;
  source: null | { id: string; title: string; url: string; coverage: "full_text" | "excerpt" | "none" };
  passages: ReadingPassage[];
  report: ReadingReportView;
  reading_claim?: ReadingCardClaim | null;
  external_revision: string | null;
  external_report: ExternalReadingReport | null;
  handoff_prompt: string;
  evaluation?: ReadingEvaluation | null;
  kept_item_id?: string | null;
  source_id?: string | null;
};

const POSITIVE_REASON_LABELS = [
  ["useful_method", "方法可复用"], ["primary_evidence", "有一手证据"], ["credible_comparison", "有可信对照"],
];
const REASON_LABELS: Partial<Record<UnifiedFeedbackVerdict, string[][]>> = {
  high_value: POSITIVE_REASON_LABELS, useful: POSITIVE_REASON_LABELS,
  too_shallow: [["missing_metrics", "缺实测"], ["missing_tradeoffs", "缺权衡"], ["missing_boundaries", "缺适用边界"]],
  irrelevant: [["off_topic", "方向不相关"]],
};

export function ReadingEvaluationBar({
  targetType,
  targetId,
  visibility,
  evaluation,
  readingClaimId,
  title,
  domain,
  keptItemId,
  sourceId,
  paper,
  variant = "ribbon",
  highlightRequired = false,
  requiredHint = "",
  onEvaluated,
  onEvaluateError,
  onForceClose,
  onKept,
}: {
  targetType: TargetType;
  targetId: string;
  visibility: "public_source" | "local_only";
  evaluation: ReadingEvaluation | null;
  readingClaimId?: string;
  title: string;
  domain?: string;
  keptItemId?: string | null;
  sourceId?: string | null;
  paper?: DiscoveryPaper;
  variant?: "ribbon" | "card";
  highlightRequired?: boolean;
  requiredHint?: string;
  onEvaluated: (res: EvaluateResponse) => void;
  onEvaluateError?: () => void;
  onForceClose?: () => void;
  onKept?: (itemId: string) => void;
}) {
  const sameReading = readingClaimId === undefined || readingClaimId === (evaluation?.reading_claim_id ?? "");
  const savedReason = sameReading ? evaluation?.reason || "" : "";
  const savedReasonCode = sameReading ? evaluation?.reason_code || "" : "";
  const [reason, setReason] = useState(savedReason);
  const [reasonCode, setReasonCode] = useState(savedReasonCode);
  const [busy, setBusy] = useState(false);
  const [pickingTopics, setPickingTopics] = useState(false);
  const [verifyBusy, setVerifyBusy] = useState(false);
  const [localKeptId, setLocalKeptId] = useState<string | null>(keptItemId ?? null);
  const [knowledgeMeta, setKnowledgeMeta] = useState<{ revisionId: string; isL3: boolean } | null>(null);
  const [effectMsg, setEffectMsg] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    setEffectMsg("");
    setError("");
    setKnowledgeMeta(null);
  }, [targetType, targetId]);

  useEffect(() => {
    setReason(savedReason);
    setReasonCode(savedReasonCode);
  }, [targetId, readingClaimId, savedReason, savedReasonCode]);

  useEffect(() => {
    setLocalKeptId(keptItemId ?? null);
  }, [keptItemId, targetId]);

  useEffect(() => {
    if (
      targetType !== "knowledge_page" ||
      visibility !== "public_source" ||
      evaluation?.rating !== "high_value" ||
      knowledgeMeta !== null
    ) {
      return;
    }
    const controller = new AbortController();
    api<{ entry: KnowledgeEntry }>(`/knowledge/${encodeURIComponent(targetId)}`, {
      signal: controller.signal,
    })
      .then((res) => {
        if (!controller.signal.aborted) {
          setKnowledgeMeta({
            revisionId: res.entry.revision_id,
            isL3: res.entry.trust_tier === "human_verified",
          });
        }
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [targetType, targetId, visibility, evaluation?.rating, knowledgeMeta]);

  const effectiveKeptId = keptItemId || localKeptId;
  const currentVerdict = normalizeUnifiedVerdict(null, evaluation);
  const reasonOptions = visibility === "public_source" && currentVerdict ? REASON_LABELS[currentVerdict] ?? [] : [];
  const reasonDirty = Boolean(currentVerdict) && (reason.trim() !== savedReason.trim() || reasonCode !== savedReasonCode);

  const handleRate = async (verdict: UnifiedFeedbackVerdict) => {
    if (busy || (verdict === currentVerdict && sameReading && !reasonDirty)) return;
    setBusy(true);
    setError("");
    try {
      const res = await submitUnifiedFeedback(targetType, targetId, verdict, reason, verdict === currentVerdict ? reasonCode : "", readingClaimId);
      setEffectMsg(res.effect || "");
      onEvaluated(res);
    } catch (e) {
      setError(message(e));
      onEvaluateError?.();
    } finally {
      setBusy(false);
    }
  };

  const handleReasonSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!currentVerdict) return;
    void handleRate(currentVerdict);
  };

  const handleKeep = async (topics: string[]) => {
    if (!sourceId) return;
    const res = await api<{ item: { id: string } }>(
      `/sources/${encodeURIComponent(sourceId)}/candidates/${encodeURIComponent(targetId)}/keep`, {
        method: "POST",
        body: JSON.stringify({ mode: "anchored", scope: "article", topics }),
      },
    );
    setLocalKeptId(res.item.id);
    setPickingTopics(false);
    onKept?.(res.item.id);
  };

  const handleVerifyL3 = async () => {
    if (verifyBusy || knowledgeMeta?.isL3) return;
    setVerifyBusy(true);
    setError("");
    try {
      let revId = knowledgeMeta?.revisionId || "";
      if (!revId) {
        const detail = await api<{ entry: KnowledgeEntry }>(`/knowledge/${encodeURIComponent(targetId)}`);
        revId = detail.entry.revision_id;
        if (detail.entry.trust_tier === "human_verified") {
          setKnowledgeMeta({ revisionId: revId, isL3: true });
          return;
        }
      }
      await api(`/knowledge/${encodeURIComponent(targetId)}/verify`, {
        method: "POST",
        body: JSON.stringify({ revision_id: revId }),
      });
      setKnowledgeMeta({ revisionId: revId, isL3: true });
    } catch (e) {
      setError(message(e));
    } finally {
      setVerifyBusy(false);
    }
  };

  const showKeepAction = targetType === "candidate" && !paper && currentVerdict === "high_value";
  const showNoValueHint = targetType === "candidate" && currentVerdict === "irrelevant";
  const showVerifyAction =
    targetType === "knowledge_page" &&
    visibility === "public_source" &&
    currentVerdict === "high_value";

  const currentOption = currentVerdict
    ? EVALUATION_OPTIONS.find((item) => item.verdict === currentVerdict)
    : undefined;
  const rootClass =
    variant === "ribbon"
      ? `tr-eval-ribbon${highlightRequired ? " required" : ""}`
      : `tr-eval-bar${highlightRequired ? " required" : ""}`;

  return (
    <section className={rootClass} aria-label="伴读价值评价">
      <div className="tr-eval-ribbon-main">
        <div className="tr-eval-head">
          {highlightRequired && requiredHint ? (
            <span className="tr-eval-required-msg" role="alert">
              <AlertCircle size={14} aria-hidden="true" />
              {requiredHint}
            </span>
          ) : (
            <span className="tr-eval-title">价值评价</span>
          )}
          {currentVerdict ? (
            <span className="tr-eval-status">
              已评：{currentOption ? `${currentOption.icon} ${currentOption.label}` : UNIFIED_VERDICT_LABELS[currentVerdict]}
            </span>
          ) : (
            !highlightRequired && <span className="tr-eval-pending">待评价（必评）</span>
          )}
          {visibility === "local_only" && (
            <span className="tr-eval-privacy">{LOCAL_ONLY_EVAL_NOTE}</span>
          )}
        </div>

        <div className="tr-eval-controls">
          <div className="tr-eval-actions">
            {EVALUATION_OPTIONS.map((opt) => (
              <button
                key={opt.verdict}
                type="button"
                className={`tr-eval-btn ${opt.tone}${currentVerdict === opt.verdict ? " active" : ""}`}
                aria-pressed={currentVerdict === opt.verdict}
                disabled={busy}
                title={opt.title}
                onClick={() => void handleRate(opt.verdict)}
              >
                <span className="ev-icon" aria-hidden="true">{opt.icon}</span>
                <span>{opt.label}</span>
              </button>
            ))}
          </div>

          <form className="tr-eval-reason-row" onSubmit={handleReasonSubmit}>
            {reasonOptions.length > 0 && (
              <select className="tr-eval-reason-input tr-eval-reason-tag" aria-label="睡梦公开理由标签"
                value={reasonCode} disabled={busy} onChange={(event) => setReasonCode(event.currentTarget.value)}>
                <option value="">公开理由标签（可选）</option>
                {reasonOptions.map(([code, label]) => <option key={code} value={code}>{label}</option>)}
              </select>
            )}
            <input
              type="text"
              className="tr-eval-reason-input"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="本地备注（可选）"
              disabled={busy}
              aria-label="评价理由"
            />
            {reasonDirty && (
              <button type="submit" className="v5-btn soft" disabled={busy}>
                {busy ? "保存中…" : "保存理由"}
              </button>
            )}
          </form>
        </div>
      </div>

      {(effectMsg || paper?.downloaded || showKeepAction || showNoValueHint || showVerifyAction || error) && (
        <div className="tr-eval-feedback">
          {effectMsg && (
            <span className="tr-eval-effect" role="status">
              {effectMsg}
            </span>
          )}
          {paper?.downloaded && (
            <DiscoveryPaperActions paper={paper} title={title} suggestedTopic={domain} showOriginalActions={false}
              onSaved={(itemId) => onKept?.(itemId)} />
          )}
          {showKeepAction && (
            effectiveKeptId ? (
              <span className="v5-badge mica">
                <Check size={12} aria-hidden="true" /> 已收入智库
              </span>
            ) : sourceId ? (
              <button
                type="button"
                className="v5-btn primary"
                onClick={() => setPickingTopics(true)}
              >
                <BookmarkPlus size={14} aria-hidden="true" />
                收入智库
              </button>
            ) : null
          )}
          {showNoValueHint && (
            <span className="tr-eval-hint">已标记为没用</span>
          )}
          {showVerifyAction && (
            knowledgeMeta?.isL3 ? (
              <span className="v5-badge solid-mica">
                <Check size={12} aria-hidden="true" /> 已为 L3 权威
              </span>
            ) : (
              <button
                type="button"
                className="v5-btn soft"
                disabled={verifyBusy}
                onClick={() => void handleVerifyL3()}
              >
                <ShieldCheck size={14} aria-hidden="true" />
                {verifyBusy ? "核验中…" : "升格 L3 权威"}
              </button>
            )
          )}
          {error && (
            <div className="tr-eval-error-row">
              <span className="workspace-error" role="alert" style={{ margin: 0 }}>{error}</span>
              {onForceClose && (
                <button type="button" className="v5-btn" onClick={onForceClose}>
                  评价提交失败 · 强制关闭
                </button>
              )}
            </div>
          )}
        </div>
      )}
      {pickingTopics && (
        <KeepTopicsModal
          title={title}
          suggestedTopic={domain}
          onClose={() => setPickingTopics(false)}
          onConfirm={handleKeep}
        />
      )}
    </section>
  );
}

export function SilentEvaluationBadge({
  targetType,
  targetId,
  visibility,
  initialEvaluation = null,
  onEvaluated,
}: {
  targetType: "item" | "knowledge_page";
  targetId: string;
  visibility: "public_source" | "local_only";
  initialEvaluation?: ReadingEvaluation | null;
  onEvaluated?: (ev: ReadingEvaluation) => void;
}) {
  return (
    <EvaluationBadge
      targetType={targetType}
      targetId={targetId}
      visibility={visibility}
      evaluation={initialEvaluation}
      size="md"
      align="right"
      onEvaluated={(res) => {
        if (res.evaluation) onEvaluated?.(res.evaluation);
      }}
    />
  );
}

type Target = {
  targetType: TargetType;
  targetId: string;
  modelUid?: string;
  onSavedNote?: () => void;
  onEvaluated?: (res: EvaluateResponse) => void;
  onClaimChanged?: (claim: ReadingCardClaim | null) => void;
  onSummaryChanged?: (summary: string, title?: string) => void;
};

type ReadingArticle = { id: string; title: string };
type ReadingMode = "choose" | "gemini" | "internal";
type EditableReport = { kind: "internal" | "external"; revision: string; version: string; markdown: string };

function editableReport(ws: ReadingWorkspaceResponse | null, kind: EditableReport["kind"]): EditableReport | null {
  const external = kind === "external";
  const revision = external ? ws?.external_revision : ws?.source?.id;
  const version = external ? ws?.external_report?.updated_at : ws?.report.report?.id;
  const markdown = external ? ws?.external_report?.markdown : ws?.report.markdown;
  return revision && version && markdown ? { kind, revision, version, markdown } : null;
}

function originalLink(ws: ReadingWorkspaceResponse | null) {
  if (ws?.attachment.pdf_url) return ws.attachment.pdf_url;
  return ws?.url && /^https?:\/\//i.test(ws.url) ? ws.url : "";
}

// 已有伴读结果就直接打开，不再让用户重选：内置报告优先于外部导入结果。
function savedMode(ws: ReadingWorkspaceResponse | null): "internal" | "gemini" | null {
  if (ws?.report.status === "ready" && ws.report.markdown) return "internal";
  return ws?.external_report ? "gemini" : null;
}

const modelSetupUrl = settingsLocation("models", "add");
const PDF_DOWNLOAD_REQUIRED = "PDF 原件尚未下载。请先下载再开始伴读。";

function ReadingModeChooser({ ws, needsDownload, modelStatus, hasModel, onChoose, onSource }: {
  ws: ReadingWorkspaceResponse;
  needsDownload: boolean;
  modelStatus: ReturnType<typeof useReaderChat>["modelStatus"];
  hasModel: boolean;
  onChoose: (mode: "gemini" | "internal") => void;
  onSource: () => void;
}) {
  const hasReport = ws.report.status === "ready" && Boolean(ws.report.markdown);
  const hasExternal = Boolean(ws.external_report);
  const hasSaved = hasReport || hasExternal;
  const isPrivate = ws.visibility !== "public_source";
  const isPdf = ws.attachment.kind === "pdf";
  return (
    <section className="tr-guide" aria-label="选择伴读方式">
      <h3>选择伴读方式</h3>
      {needsDownload && (
        <div className="tr-pdf-reminder">
          <p className="workspace-error" role="alert">{PDF_DOWNLOAD_REQUIRED}</p>
          <button className="v5-btn" type="button" onClick={onSource}>查看下载入口</button>
        </div>
      )}
      <div className="tr-reading-options">
        <button type="button" className="tr-reading-option tr-reading-option-gemini"
          disabled={(needsDownload && !hasExternal) || (hasSaved && !hasExternal)} onClick={() => onChoose("gemini")}>
          <span className="tr-reading-option-title"><PanelRight size={17} aria-hidden="true" /> {isPdf ? "Gemini PDF 伴读" : "Chrome Gemini 伴读"}</span>
          <span className="tr-reading-option-detail">{hasExternal ? "查看已导入的结果"
            : isPdf ? "在 Chrome Gemini 中共享独立 PDF 原文标签页" : "在 Chrome 原文标签页伴读，结果粘贴回 Mica"}</span>
          <span className="v5-badge mica">Mica 0 Token</span>
        </button>
        {hasModel || hasReport ? (
          <button type="button" className="tr-reading-option" disabled={(needsDownload && !hasReport) || (hasSaved && !hasReport)}
            onClick={() => onChoose("internal")}>
            <span className="tr-reading-option-title"><Cpu size={17} aria-hidden="true" /> Mica 内置伴读</span>
            <span className="tr-reading-option-detail">{hasReport ? "查看已保存的伴读" : "选择模型后生成精读报告，并对照原文追问"}</span>
            {!hasReport && <span className="v5-badge neutral">按模型用量计费</span>}
          </button>
        ) : (
          <a className="tr-reading-option" href={modelSetupUrl} target="_blank" rel="noreferrer">
            <span className="tr-reading-option-title"><Cpu size={17} aria-hidden="true" /> 配置内置模型 <ArrowUpRight size={14} aria-hidden="true" /></span>
            <span className="tr-reading-option-detail">
              {modelStatus === "loading" ? "正在读取模型配置"
                : modelStatus === "error" ? "模型配置读取失败，可在设置中检查"
                  : isPrivate ? "此资料需要使用已启用的私有边界模型" : "接入模型后可生成精读报告和追问"}
            </span>
          </a>
        )}
      </div>
    </section>
  );
}

function coverageLabel(ws: ReadingWorkspaceResponse | null): { text: string; tone: string } {
  if (!ws) return { text: "加载中", tone: "neutral" };
  if (ws.attachment.has_attachment && ws.attachment.downloaded) return { text: "PDF 原件", tone: "mica" };
  const cov = ws.source?.coverage;
  if (cov === "full_text") return { text: "全文对照", tone: "mica" };
  if (cov === "excerpt") return { text: "仅摘要", tone: "warn" };
  return { text: "待准备", tone: "neutral" };
}

export function TechnicalReadingWorkbench({
  targetType,
  targetId,
  initialModelUid = "",
  initialLayout = "split",
  initialRightPanel = "ai",
  backLabel = "返回",
  articles,
  onArticleChange,
  onSavedNote,
  onEvaluated,
  onClaimChanged,
  onSummaryChanged,
  onKept,
  onOpenDoc,
  onLaunchSynthesis,
  onClose,
}: {
  targetType: TargetType;
  targetId: string;
  initialModelUid?: string;
  initialLayout?: "source" | "split" | "focus";
  initialRightPanel?: "ai" | "related";
  backLabel?: string;
  articles?: ReadingArticle[];
  onArticleChange?: (id: string) => void;
  onSavedNote?: () => void;
  onEvaluated?: (res: EvaluateResponse) => void;
  onClaimChanged?: Target["onClaimChanged"];
  onSummaryChanged?: Target["onSummaryChanged"];
  onKept?: (itemId: string, kind: "snapshot" | "paper") => void;
  onOpenDoc?: (targetType: "knowledge_page" | "item", targetId: string) => void;
  onLaunchSynthesis?: (payload: ThemeSynthesisPayload) => void;
  onClose: () => void;
}) {
  const [mode, setMode] = useState<ReadingMode>("choose");
  const [ws, setWs] = useState<ReadingWorkspaceResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [markdown, setMarkdown] = useState("");
  const [reportModel, setReportModel] = useState("");
  const [reportLanguage, setReportLanguage] = useState("");
  const [reportCreatedAt, setReportCreatedAt] = useState("");
  const [editingReport, setEditingReport] = useState<EditableReport | null>(null);
  const [streaming, setStreaming] = useState(false);

  const [layoutMode, setLayoutMode] = useState<"source" | "split" | "focus">(initialLayout);
  const [rightPanel, setRightPanel] = useState<"ai" | "related">(initialRightPanel);
  const [leftMode, setLeftMode] = useState<OriginalView>("text");
  const [mobileTab, setMobileTab] = useState<"ai" | "source">("ai");
  const [activePassageId, setActivePassageId] = useState("");

  const [chatInput, setChatInput] = useState("");
  const [savedNotes, setSavedNotes] = useState({ gemini: false, internal: false });
  const [savedFollowups, setSavedFollowups] = useState<Record<string, boolean>>({});
  const [noteBusy, setNoteBusy] = useState(false);
  const [pendingCloseForEval, setPendingCloseForEval] = useState(false);
  const [evalApiFailed, setEvalApiFailed] = useState(false);
  const evalRibbonRef = useRef<HTMLDivElement | null>(null);
  const articlePickerRef = useRef<HTMLSelectElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const sourcePaneRef = useRef<HTMLElement | null>(null);
  const readingModeOpened = useRef(false);
  const hadOriginalRef = useRef(false);
  const editedExternalRevision = useRef<string | null>(null);

  const {
    messages: chatMessages,
    presets: chatPresets,
    models,
    modelStatus,
    modelUid,
    setModelUid,
    streaming: chatStreaming,
    streamingUser: chatStreamingUser,
    streamingReply: chatStreamingReply,
    error: chatError,
    ask: askChat,
    stop: stopChat,
    clear: clearChatHistory,
  } = useReaderChat({ targetType, targetId, visibility: ws?.visibility, initialModelUid });

  // 入口只自动判定一次：之后用户按「返回伴读方式」是主动选择，不再被跳转。
  const autoOpenRef = useRef(true);
  const reportAbortRef = useRef<AiOperation | null>(null);
  const highlightTimerRef = useRef<number | null>(null);
  const aiScrollRef = useRef<HTMLDivElement | null>(null);
  const requestCloseRef = useRef<() => void>(() => {});

  const base = `/reader/${encodeURIComponent(targetType)}/${encodeURIComponent(targetId)}`;

  useEffect(() => {
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    (articlePickerRef.current || closeButtonRef.current)?.focus();
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        requestCloseRef.current();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener("keydown", onKey);
      stopAiOperation(reportAbortRef.current);
      if (highlightTimerRef.current) window.clearTimeout(highlightTimerRef.current);
    };
  }, []);

  const applyReport = useCallback((report: ReadingReportView) => {
    const ready = report.status === "ready" && Boolean(report.markdown);
    setMarkdown(ready ? report.markdown || "" : "");
    setReportModel(ready ? report.report?.model_uid || "" : "");
    setReportLanguage(ready ? report.saved_language || report.language : "");
    setReportCreatedAt(ready ? report.report?.created_at || "" : "");
  }, []);

  const onClaimChangedRef = useRef(onClaimChanged);
  const onSummaryChangedRef = useRef(onSummaryChanged);
  const lastClaimKeyRef = useRef<string>("__unset__");
  const lastSummaryKeyRef = useRef<string>("");
  useEffect(() => {
    onClaimChangedRef.current = onClaimChanged;
    onSummaryChangedRef.current = onSummaryChanged;
  }, [onClaimChanged, onSummaryChanged]);

  const applyWorkspace = useCallback((next: ReadingWorkspaceResponse) => {
    setWs((current) => !current ? next : {
      ...next,
      evaluation: current.evaluation ?? next.evaluation,
      kept_item_id: current.kept_item_id || next.kept_item_id,
      external_report: editedExternalRevision.current &&
        current.external_revision === editedExternalRevision.current && next.external_revision === current.external_revision
        ? current.external_report : next.external_report,
    });
    const hasOriginal = Boolean(next.attachment.pdf_url || next.attachment.html_url);
    if (!hasOriginal) {
      setLeftMode("text");
    } else if (!hadOriginalRef.current) {
      setLeftMode("original");
    }
    hadOriginalRef.current = hasOriginal;
    applyReport(next.report);
    const nextClaim = next.reading_claim ?? null;
    const claimKey = nextClaim ? JSON.stringify(nextClaim) : "null";
    if (claimKey !== lastClaimKeyRef.current) {
      lastClaimKeyRef.current = claimKey;
      onClaimChangedRef.current?.(nextClaim);
    }
    const effectiveTitle = next.title || "";
    if (next.summary || effectiveTitle) {
      const summaryKey = `${effectiveTitle}\0${next.summary ?? ""}`;
      if (summaryKey !== lastSummaryKeyRef.current) {
        lastSummaryKeyRef.current = summaryKey;
        onSummaryChangedRef.current?.(next.summary ?? "", effectiveTitle);
      }
    }
  }, [applyReport]);

  const source = useReadingOriginal(base, ws, applyWorkspace,
    !loading && mode === "internal" && ws?.report.status === "not_generated" && !savedMode(ws));

  const chooseMode = useCallback((next: "gemini" | "internal", current: ReadingWorkspaceResponse) => {
    readingModeOpened.current = true;
    setMode(next);
    setError("");
    setNotice("");
    setMobileTab("ai");
    if (next === "internal" && targetType === "candidate" && current.report.status === "ready") {
      void api<ReadingWorkspaceResponse>(`${base}/workspace?opened=1`).catch(() => {});
    }
  }, [base, targetType]);

  const loadInitial = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError("");
    try {
      const workspaceRes = await api<ReadingWorkspaceResponse>(`${base}/workspace`, { signal });
      if (signal?.aborted) return;
      applyWorkspace(workspaceRes);
      if (autoOpenRef.current) {
        autoOpenRef.current = false;
        const saved = savedMode(workspaceRes);
        if (saved) chooseMode(saved, workspaceRes);
      }
    } catch (e) {
      if (!signal?.aborted) setError(message(e));
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [applyWorkspace, base, chooseMode]);

  useEffect(() => {
    const controller = new AbortController();
    void loadInitial(controller.signal);
    return () => controller.abort();
  }, [loadInitial]);

  async function startReadingStream(force: boolean) {
    if (mode !== "internal" || !ws || !canStart || reportAbortRef.current) return;
    const previous = ws.report.status === "ready" && ws.report.markdown ? ws.report : null;
    const op = newAiOperation();
    reportAbortRef.current = op;
    const controller = op.controller;
    setStreaming(true);
    setError("");
    setNotice("");
    let buf = "";
    let receivedReport = false;
    try {
      if (!ws.prepared && !ws.attachment.has_attachment && ws.source?.coverage === "excerpt") {
        const next = await api<ReadingWorkspaceResponse>(`${base}/prepare`, {
          method: "POST", signal: controller.signal, body: JSON.stringify({ mode: "excerpt_only" }),
        });
        applyWorkspace(next);
      }
      setMarkdown("");
      setReportCreatedAt("");
      setSavedNotes((current) => ({ ...current, internal: false }));
      await streamSse(
        `${base}/stream`,
        { model_uid: modelUid, force },
        {
          signal: controller.signal,
          operation: op.operation,
          onEvent: (event, data) => {
            if (event === "meta") {
              if (typeof data.model_uid === "string") setReportModel(data.model_uid);
            } else if (event === "delta") {
              const piece = typeof data.text === "string" ? data.text : "";
              buf += piece;
              setMarkdown(buf);
            } else if (event === "cached" || event === "done") {
              const md = typeof data.markdown === "string" ? data.markdown : buf;
              receivedReport = Boolean(md);
              setMarkdown(md);
              setReportModel(typeof data.model_uid === "string" ? data.model_uid : "");
              setReportLanguage(typeof data.language === "string" ? data.language : ws.report.language);
              setReportCreatedAt(typeof data.created_at === "string" ? data.created_at : "");
            }
          },
        },
      );
      if (!controller.signal.aborted) {
        const next = await api<ReadingWorkspaceResponse>(`${base}/workspace`, { signal: controller.signal });
        applyWorkspace(next);
        receivedReport = receivedReport || savedMode(next) === "internal";
      }
    } catch (e) {
      if (!controller.signal.aborted) {
        setError(message(e));
      }
    } finally {
      if (reportAbortRef.current === op) {
        if (!receivedReport) {
          if (previous) {
            applyReport(previous);
          } else {
            setMarkdown("");
            setReportModel("");
            setReportCreatedAt("");
          }
        }
        reportAbortRef.current = null;
        setStreaming(false);
      }
    }
  }

  const handlePassageClick = (pid: string) => {
    setLayoutMode("split");
    setLeftMode("text");
    setMobileTab("source");
    setActivePassageId(pid);
    if (highlightTimerRef.current) window.clearTimeout(highlightTimerRef.current);
    highlightTimerRef.current = window.setTimeout(() => setActivePassageId(""), 2400);
    window.setTimeout(() => {
      document.getElementById(`tr-passage-${pid}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
    }, 60);
  };

  const askFollowUp = (opts: { preset?: string; text?: string }) => {
    if (!canAsk) return;
    if (!opts.preset && opts.text === undefined) setChatInput("");
    void askChat({ preset: opts.preset, text: opts.text ?? chatInput });
  };

  // 流式回答增量时保持 AI 面板贴底
  useEffect(() => {
    if (chatStreamingReply) {
      aiScrollRef.current?.scrollTo({ top: aiScrollRef.current.scrollHeight });
    }
  }, [chatStreamingReply]);

  const saveReadingNote = async (
    kind: "gemini" | "internal", followup?: Pick<ReaderChatMessage, "id" | "content">,
  ) => {
    const content = followup?.content ?? (kind === "gemini" ? ws?.external_report?.markdown : markdown);
    const alreadySaved = followup ? savedFollowups[followup.id] : savedNotes[kind];
    if (!ws || !content?.trim() || noteBusy || alreadySaved) return;
    setNoteBusy(true);
    setError("");
    try {
      const citations =
        targetType === "knowledge_page"
          ? [{ page_id: targetId, title: ws.title }]
          : targetType === "item"
            ? [{ source_item_id: targetId, title: ws.title }]
            : ws.source?.url || ws.url
              ? [{ url: ws.source?.url || ws.url, title: ws.title }]
              : [];
      await api("/notes", {
        method: "POST",
        body: JSON.stringify({
          title: `${followup ? "精读笔记" : kind === "gemini" ? "Gemini 伴读" : "AI 伴读"} · ${ws.title.slice(0, 60)}`,
          body: content,
          domain: ws.domain || "未分类",
          citations,
          bookmarked: true,
          reading_target_type: targetType,
          reading_target_id: targetId,
          ...(targetType === "candidate" ? {
            reading_candidate_id: targetId,
            reading_source_id: ws.source?.id,
            reading_material_revision: ws.material_revision,
            ...(kind === "gemini" ? { reading_external_revision: ws.external_revision } : {}),
          } : {}),
        }),
      });
      if (followup) {
        setSavedFollowups((current) => ({ ...current, [followup.id]: true }));
      } else {
        setSavedNotes((current) => ({ ...current, [kind]: true }));
      }
      setNotice("已保存到智库「收藏与笔记」。");
      onSavedNote?.();
    } catch (e) {
      setError(message(e));
    } finally {
      setNoteBusy(false);
    }
  };

  const clearChat = () => {
    void clearChatHistory();
  };

  const handleChatSubmit = (e: FormEvent) => {
    e.preventDefault();
    void askFollowUp({});
  };

  const handleChatKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void askFollowUp({});
    }
  };

  const showInternal = mode === "internal" && Boolean(ws);
  const showGemini = mode === "gemini" && Boolean(ws && (!source.needsDownload || ws.external_report));
  const hasSavedReading = Boolean(savedMode(ws));
  const sourceUrl = originalLink(ws);
  const badge = coverageLabel(ws);
  const title = ws?.title || articles?.find((article) => article.id === targetId)?.title || "AI 伴读";
  const normalizedVisibility: "public_source" | "local_only" =
    ws?.visibility === "local_only" ? "local_only" : "public_source";
  const showEvaluation = Boolean(ws && !loading && layoutMode !== "source" && (targetType === "candidate" || readingModeOpened.current));
  const claim = ws?.reading_claim;
  const visibleReportKey = mode === "gemini" ? ws?.external_report?.updated_at : mode === "internal" ? ws?.report.report?.id : null;
  const observedClaim = claim?.coverage === "short" || (visibleReportKey && claim?.report_key === visibleReportKey) ? claim : null;
  const mustEvaluateBeforeClose = showEvaluation && ws?.evaluation == null;

  const showSource = () => {
    setLayoutMode("split");
    setMobileTab("source");
    window.requestAnimationFrame(() => {
      const pane = sourcePaneRef.current;
      (pane?.querySelector<HTMLElement>(".tr-source-prepare button:not(:disabled)") ?? pane)?.focus();
    });
  };

  const canStart = Boolean(ws && models.length && !editingReport && !source.needsDownload && !source.busy && !chatStreaming &&
    (ws.passages.length || ws.attachment.downloaded));
  const canAsk = canStart && Boolean(ws?.passages.length) && !streaming;

  function beginReportEdit(kind: EditableReport["kind"]) {
    if (source.busy || streaming || chatStreaming || noteBusy) return;
    setNotice("");
    setEditingReport(editableReport(ws, kind));
    setMobileTab("ai");
  }

  const currentEdit = editingReport && editableReport(ws, editingReport.kind);
  const editor = editingReport && (
    <ReadingReportEditor initialMarkdown={editingReport.markdown}
      revision={currentEdit && currentEdit.version === editingReport.version && currentEdit.revision === editingReport.revision
        ? currentEdit.revision : null}
      onCancel={() => setEditingReport(null)}
      onSave={async (content, revision) => {
        const { kind, version } = editingReport;
        const next = await api<ReadingWorkspaceResponse>(`${base}/report`, {
          method: "PATCH",
          body: JSON.stringify({ kind, revision, version, markdown: content }),
        });
        editedExternalRevision.current = null;
        applyWorkspace(next);
        setSavedNotes((current) => ({ ...current, [kind === "external" ? "gemini" : "internal"]: false }));
        setEditingReport(null);
        setNotice("已保存编辑。");
      }} />
  );

  const requestClose = useCallback(() => {
    if (mustEvaluateBeforeClose && !evalApiFailed) {
      setPendingCloseForEval(true);
      evalRibbonRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      return;
    }
    onClose();
  }, [evalApiFailed, mustEvaluateBeforeClose, onClose]);

  requestCloseRef.current = requestClose;

  function back() {
    if (mode === "choose" || hasSavedReading) {
      requestClose();
      return;
    }
    stopAiOperation(reportAbortRef.current);
    stopChat();
    setMode("choose");
    setError("");
    setNotice("");
  }

  const handleEvaluationSaved = useCallback(
    (res: EvaluateResponse) => {
      setWs((current) => current && { ...current, evaluation: res.evaluation });
      setEvalApiFailed(false);
      onEvaluated?.(res);
      if (pendingCloseForEval) {
        setPendingCloseForEval(false);
        onClose();
      }
    },
    [onClose, onEvaluated, pendingCloseForEval],
  );

  const renderGeminiContent = () =>
    ws ? (
      <>
        <GeminiReading
          key={base}
          apiBase={base}
          revision={ws.external_revision}
          report={ws.external_report}
          sourceUrl={sourceUrl}
          attachment={ws.attachment}
          onOpenSource={showSource}
          privateSource={ws.visibility !== "public_source"}
          prompt={ws.handoff_prompt}
          onEdit={() => beginReportEdit("external")}
          editor={editor}
          onReportChange={(external_report, revision, reading_claim, title) => {
            editedExternalRevision.current = revision;
            setWs((current) => {
              if (!current || current.external_revision !== revision) return current;
              const nextTitle = title || current.title;
              if (nextTitle !== current.title) onSummaryChangedRef.current?.("", nextTitle);
              return { ...current, external_report, reading_claim, title: nextTitle };
            });
            onClaimChanged?.(reading_claim ?? null);
            setSavedNotes((current) => ({ ...current, gemini: false }));
            setError("");
            setNotice("");
          }}
          onSaveNote={() => void saveReadingNote("gemini")}
          savingNote={noteBusy}
          savedNote={savedNotes.gemini}
        />
        {error && <p className="workspace-error" role="alert">{error}</p>}
        {notice && <p className="workspace-banner" role="status">{notice}</p>}
      </>
    ) : null;

  return (
    <div className="tr-overlay" role="dialog" aria-modal="true" aria-label="AI 伴读工作台" onClick={requestClose}>
      <div className="tr-shell" onClick={(e) => e.stopPropagation()}>
        <header className={`tr-topbar${layoutMode === "source" ? " is-source" : ""}`}>
          <div className="tr-topbar-left">
            <button ref={closeButtonRef} type="button" className="v5-btn tr-back-btn" onClick={back} aria-label={backLabel} title={`${backLabel} (Esc)`}>
              <ArrowLeft size={15} aria-hidden="true" />
              <span>{mode !== "choose" && !hasSavedReading && layoutMode !== "source" ? "伴读方式" : backLabel}</span>
            </button>
            <div className="tr-title-wrap">
              <h2 title={title}>{title}</h2>
              {layoutMode !== "source" && (
                <div className="tr-title-meta">
                  <span className={`v5-badge ${badge.tone}`}>{badge.text}</span>
                  {ws?.visibility === "local_only" && <LocalBadge label="仅本地 · 不外发" />}
                  {ws?.domain && <span className="tr-meta-chip">{ws.domain}</span>}
                  {sourceUrl && (
                    <a href={sourceUrl} target="_blank" rel="noreferrer" className="tr-ext-link">
                      原文链接 <ArrowUpRight size={12} aria-hidden="true" />
                    </a>
                  )}
                </div>
              )}
            </div>
            {layoutMode === "source" && sourceUrl && (
              <a href={sourceUrl} target="_blank" rel="noreferrer" className="tr-ext-link">
                原文 <ArrowUpRight size={12} aria-hidden="true" />
              </a>
            )}
          </div>

          {layoutMode === "source" && ws && (
            <div className="tr-topbar-center">
              {ws.attachment.pdf_url || ws.attachment.html_url ? (
                <div className="tr-seg" role="group" aria-label="原文视图切换">
                  <button type="button" className={leftMode === "original" ? "active" : ""} onClick={() => setLeftMode("original")}>
                    {ws.attachment.pdf_url ? "PDF 原件" : "网页原件"}
                  </button>
                  <button type="button" className={leftMode === "text" ? "active" : ""} onClick={() => setLeftMode("text")}>
                    分段文本
                  </button>
                </div>
              ) : source.needsDownload ? (
                <button type="button" className="v5-btn primary" disabled={Boolean(source.busy)} onClick={() => void source.run("pdf")}>
                  <Download size={13} aria-hidden="true" /> 下载 PDF
                </button>
              ) : source.needsWeb ? (
                <button type="button" className="v5-btn soft" disabled={Boolean(source.busy)} onClick={() => void source.run(source.waiting ? "browser_save" : "browser")}>
                  <AppWindow size={13} aria-hidden="true" /> {source.waiting ? "取回正文" : "取回网页正文"}
                </button>
              ) : null}
            </div>
          )}

          <div className="tr-topbar-right">
            {articles && articles.length > 1 && onArticleChange && (() => {
              const idx = articles.findIndex((a) => a.id === targetId);
              return (
                <div className="tr-nav-group">
                  <button type="button" className="tr-icon-btn" disabled={idx <= 0 || streaming || chatStreaming}
                    title="上一篇" aria-label="上一篇" onClick={() => idx > 0 && onArticleChange(articles[idx - 1].id)}>
                    <ChevronLeft size={15} aria-hidden="true" />
                  </button>
                  <button type="button" className="tr-icon-btn" disabled={idx < 0 || idx >= articles.length - 1 || streaming || chatStreaming}
                    title="下一篇" aria-label="下一篇" onClick={() => idx >= 0 && idx < articles.length - 1 && onArticleChange(articles[idx + 1].id)}>
                    <ChevronRight size={15} aria-hidden="true" />
                  </button>
                </div>
              );
            })()}

            {ws && layoutMode === "source" ? (
              <>
                <button type="button" className="v5-btn" onClick={() => { setRightPanel("ai"); setLayoutMode("split"); }}>
                  <Columns2 size={14} aria-hidden="true" /> <span>展开伴读</span>
                </button>
                {targetType !== "candidate" && onLaunchSynthesis && (
                  <button type="button" className="v5-btn soft" onClick={() => { setRightPanel("related"); setLayoutMode("split"); }}>
                    <Layers size={14} aria-hidden="true" /> <span>关联文章</span>
                  </button>
                )}
              </>
            ) : ws && (
              <>
                <button type="button" className="v5-btn tr-desktop-only"
                  onClick={() => setLayoutMode("source")} title="收起伴读，专注阅读原文">
                  <BookOpen size={14} aria-hidden="true" /> <span>纯阅读</span>
                </button>
                <button type="button" className="v5-btn tr-desktop-only"
                  onClick={() => setLayoutMode((current) => current === "split" ? "focus" : "split")}
                  title={layoutMode === "split" ? "仅看伴读面板" : "恢复左右双栏对照"}>
                  {layoutMode === "split" ? <PanelRight size={14} /> : <Columns2 size={14} />}
                  <span>{layoutMode === "split" ? "单栏伴读" : "双栏对照"}</span>
                </button>
                {targetType !== "candidate" && onLaunchSynthesis && (
                  <button type="button" className={`v5-btn${rightPanel === "related" ? " primary" : " soft"}`}
                    onClick={() => setRightPanel((p) => p === "related" ? "ai" : "related")}>
                    <Layers size={14} aria-hidden="true" /> <span>{rightPanel === "related" ? "切回伴读" : "关联文章"}</span>
                  </button>
                )}
              </>
            )}

            {showInternal && layoutMode !== "source" && rightPanel === "ai" && ws && (
              <button
                type="button"
                className="v5-btn soft"
                aria-label={savedNotes.internal ? "已存笔记" : "存为笔记"}
                disabled={!ws.prepared || !markdown.trim() || streaming || Boolean(editingReport) || noteBusy || savedNotes.internal}
                onClick={() => void saveReadingNote("internal")}
              >
                {savedNotes.internal ? <Check size={13} aria-hidden="true" /> : <BookmarkPlus size={13} aria-hidden="true" />}
                <span>{savedNotes.internal ? "已存笔记" : "存为笔记"}</span>
              </button>
            )}
          </div>
        </header>

        {articles && articles.length > 1 && layoutMode !== "source" && targetType === "candidate" && (
          <label className="tr-article-picker">
            <span>选择来源 · {articles.length} 篇</span>
            <select
              ref={articlePickerRef}
              value={targetId}
              disabled={streaming || chatStreaming || noteBusy}
              onChange={(event) => onArticleChange?.(event.target.value)}
            >
              {articles.map((article) => (
                <option key={article.id} value={article.id}>
                  {article.title}
                </option>
              ))}
            </select>
          </label>
        )}

        {ws && showEvaluation && (
          <div ref={evalRibbonRef} className="tr-eval-ribbon-wrap">
            <ReadingEvaluationBar
              variant="ribbon"
              targetType={targetType}
              targetId={targetId}
              visibility={normalizedVisibility}
              evaluation={ws.evaluation ?? null}
              readingClaimId={observedClaim?.id ?? (targetType === "candidate" ? "" : undefined)}
              title={ws.title}
              domain={ws.domain}
              keptItemId={ws.kept_item_id}
              sourceId={ws.source_id}
              paper={targetType === "candidate" && ws.attachment.kind === "pdf" ? {
                candidate_id: targetId, downloaded: ws.attachment.downloaded, item_id: ws.attachment.item_id ?? null,
              } : undefined}
              highlightRequired={pendingCloseForEval && ws.evaluation == null}
              requiredHint="请先评价后再关闭（质量差可直接点「👎 没用」，无需填写伴读结果）"
              onEvaluated={handleEvaluationSaved}
              onEvaluateError={() => setEvalApiFailed(true)}
              onForceClose={evalApiFailed ? onClose : undefined}
              onKept={(itemId) => {
                const isPaper = ws.attachment.kind === "pdf";
                setWs((current) => current && {
                  ...current, kept_item_id: itemId,
                  attachment: isPaper ? { ...current.attachment, item_id: itemId } : current.attachment,
                });
                onKept?.(itemId, isPaper ? "paper" : "snapshot");
              }}
            />
          </div>
        )}

        {ws && (
          <div className="tr-mobile-tabs" role="tablist" aria-label="移动端伴读视图切换">
            <button
              type="button"
              role="tab"
              aria-selected={mobileTab === "ai"}
              className={mobileTab === "ai" ? "active" : ""}
              onClick={() => setMobileTab("ai")}
            >
              {showGemini ? "Gemini 伴读" : "AI 伴读"}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mobileTab === "source"}
              className={mobileTab === "source" ? "active" : ""}
              onClick={() => setMobileTab("source")}
            >
              {ws.attachment.pdf_url ? "PDF / 原文" : "查看原文"}
            </button>
          </div>
        )}

        {!ws || loading ? (
          <div className="tr-body split mobile-ai">
            <section className="tr-pane tr-source-pane" aria-label="原文对照">
              <div className="tr-pane-subbar"><span className="tr-pane-label">原文对照</span></div>
            </section>
            <section className="tr-pane tr-ai-pane" aria-label="AI 伴读">
              <div className="tr-ai-scroll">
                {loading ? <p className="workspace-note" role="status">正在读取原文与已保存的伴读…</p> : (
                  <>
                    <p className="workspace-error" role="alert">{error}</p>
                    <button type="button" className="v5-btn" onClick={() => void loadInitial()}>重试加载</button>
                  </>
                )}
              </div>
            </section>
          </div>
        ) : (
          <div className={`tr-body ${layoutMode} mobile-${mobileTab}`}>
            <ReadingOriginalPane ws={ws} source={source} sourceUrl={sourceUrl} view={leftMode} setView={setLeftMode}
              activePassageId={activePassageId} locked={streaming || chatStreaming || Boolean(editingReport)} paneRef={sourcePaneRef} hideSubbar={layoutMode === "source"} />
            {rightPanel === "related" && targetType !== "candidate" && onLaunchSynthesis ? (
              <section className="tr-pane tr-ai-pane" aria-label="关联文章与主题共创">
                <div className="tr-ai-scroll">
                  <RelatedDocsPanel
                    targetType={targetType}
                    targetId={targetId}
                    docTitle={title}
                    openItemId={(id) => onOpenDoc?.("item", id)}
                    openKnowledge={(id) => onOpenDoc?.("knowledge_page", id)}
                    onChanged={onSavedNote}
                    onSynthesizeWithTheme={onLaunchSynthesis}
                  />
                </div>
              </section>
            ) : !showGemini && !showInternal ? (
              <section className="tr-pane tr-ai-pane" aria-label="AI 伴读">
                <div className="tr-ai-scroll">
                  <ReadingModeChooser ws={ws} hasModel={models.length > 0} modelStatus={modelStatus}
                    needsDownload={source.needsDownload} onChoose={(next) => chooseMode(next, ws)} onSource={showSource} />
                </div>
              </section>
            ) : showGemini ? (
              <section className="tr-pane tr-ai-pane tr-gemini-pane" aria-label="Gemini 伴读">
                <div className="tr-ai-scroll tr-gemini-pane-scroll">
                  {renderGeminiContent()}
                </div>
              </section>
            ) : (
              <section className="tr-pane tr-ai-pane" aria-label="AI 理解与追问">
                {models.length > 0 ? (
                  <div className="tr-pane-subbar">
                    <label className="tr-model-select">
                      <Cpu size={13} aria-hidden="true" />
                      <span>伴读模型</span>
                      <select
                        aria-label="选择伴读模型"
                        value={modelUid}
                        onChange={(e) => setModelUid(e.target.value)}
                        disabled={streaming || chatStreaming}
                      >
                        <option value="">跟随精读路由</option>
                        {models.map((m) => (
                          <option key={m.uid} value={m.uid}>
                            {modelChoiceLabel(m, models)}
                            {m.is_private_boundary ? " [私有]" : ""}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                ) : markdown && modelStatus !== "loading" && (
                  <div className="tr-pane-subbar">
                    <span className="tr-pane-label">已保存的伴读</span>
                    <a className="tr-sublink" href={modelSetupUrl} target="_blank" rel="noreferrer">配置内置模型</a>
                  </div>
                )}
                <div className="tr-ai-scroll" ref={aiScrollRef}>
                  {(error || chatError) && <p className="workspace-error" role="alert">{error || chatError}</p>}
                  {notice && <p className="workspace-banner" role="status">{notice}</p>}

                  {streaming && (
                    <div className="tr-stream-bar" role="status">
                      <span className="tr-stream-dot" aria-hidden="true" />
                      <span>{reportModel ? `正在生成伴读 · ${reportModel}…` : "正在准备原文并启动内置伴读…"}</span>
                      <button
                        type="button"
                        className="tr-stop-btn"
                        onClick={() => stopAiOperation(reportAbortRef.current)}
                      >
                        <StopGlyph size={11} /> 停止生成
                      </button>
                    </div>
                  )}

                  {!markdown && !streaming && (
                    <div className="tr-empty-ai">
                      {source.needsDownload ? (
                        <>
                          <p className="workspace-error" role="alert">{PDF_DOWNLOAD_REQUIRED}</p>
                          <button type="button" className="v5-btn" onClick={showSource}>查看下载入口</button>
                        </>
                      ) : models.length ? (
                        <>
                          <p>{source.busy ? "原文正在准备。" : !canStart && !chatStreaming
                            ? "可在原文栏提取或粘贴正文。"
                            : "开始后按所选模型用量计费。"}</p>
                          <button type="button" className="v5-btn primary" disabled={!canStart} onClick={() => void startReadingStream(false)}>
                            <BookOpen size={14} aria-hidden="true" /> {ws.source?.coverage === "excerpt" && !ws.attachment.has_attachment
                              ? "基于摘要开始内置伴读" : "开始内置伴读"}
                          </button>
                        </>
                      ) : (
                        <>
                          <p>{modelStatus === "loading" ? "正在读取模型配置…" : "启用适用的模型后即可开始内置伴读。"}</p>
                          <a className="v5-btn" href={modelSetupUrl} target="_blank" rel="noreferrer">配置内置模型</a>
                        </>
                      )}
                    </div>
                  )}

                  {editor ?? (markdown && (
                    <div className="tr-ai-report">
                      <MarkdownView
                        content={markdown}
                        allowRemoteImages={false}
                        onPassageClick={handlePassageClick}
                      />
                      {!streaming && reportCreatedAt && (
                        <footer className="tr-provenance v5-tabular">
                          已保存 · {reportModel || "默认模型"} · {new Date(reportCreatedAt).toLocaleString("zh-CN")}
                          {reportLanguage && reportLanguage !== ws.report.language
                            ? ` · 报告语言 ${reportLanguage === "source" ? "原文语言" : reportLanguage}` : ""}
                          {ws.report.report?.edited_at && " · 已编辑"}
                          <button type="button" className="tr-clear-btn" disabled={Boolean(source.busy) || chatStreaming || noteBusy}
                            onClick={() => beginReportEdit("internal")}>编辑伴读结果</button>
                          <button
                            type="button"
                            className="tr-clear-btn"
                            disabled={!canStart}
                            title="忽略缓存，按当前提示词与文档类型重新生成伴读"
                            onClick={() => void startReadingStream(true)}
                          >
                            <RefreshCw size={12} aria-hidden="true" /> 重新伴读
                          </button>
                        </footer>
                      )}
                    </div>
                  ))}

                  {(chatMessages.length > 0 || chatStreaming) && (
                    <section className="tr-followup-list" aria-label="追问记录">
                      <header className="tr-followup-head">
                        <span>深入追问</span>
                        {chatMessages.length > 0 && !chatStreaming && (
                          <button type="button" className="tr-clear-btn" onClick={() => void clearChat()}>
                            <Trash2 size={12} aria-hidden="true" /> 清空
                          </button>
                        )}
                      </header>
                      {chatMessages.map((m) => (
                        <div key={m.id} className={`tr-bubble ${m.role}`}>
                          <div className="tr-bubble-meta">
                            <span>{m.role === "user" ? "我" : m.model || "伴读 AI"}</span>
                            {m.duration_ms > 0 && <small>{(m.duration_ms / 1000).toFixed(1)}s</small>}
                          </div>
                          <MarkdownView
                            content={m.content}
                            compact
                            allowRemoteImages={false}
                            onPassageClick={handlePassageClick}
                          />
                          {targetType !== "candidate" && m.role === "assistant" && (
                            <button
                              type="button"
                              className="v5-btn tr-followup-save"
                              disabled={noteBusy || savedFollowups[m.id]}
                              onClick={() => void saveReadingNote("internal", m)}
                            >
                              {savedFollowups[m.id] ? <Check size={12} aria-hidden="true" /> : <BookmarkPlus size={12} aria-hidden="true" />}
                              {savedFollowups[m.id] ? "已存笔记" : "存为精读笔记"}
                            </button>
                          )}
                        </div>
                      ))}
                      {chatStreaming && (
                        <>
                          {chatStreamingUser && (
                            <div className="tr-bubble user">
                              <div className="tr-bubble-meta"><span>我</span></div>
                              <p style={{ margin: 0 }}>{chatStreamingUser}</p>
                            </div>
                          )}
                          <div className="tr-bubble assistant">
                            <div className="tr-bubble-meta"><span>伴读 AI · 输出中…</span></div>
                            <MarkdownView
                              content={chatStreamingReply || "…"}
                              compact
                              allowRemoteImages={false}
                              onPassageClick={handlePassageClick}
                            />
                          </div>
                        </>
                      )}
                    </section>
                  )}
                </div>

                <div className="tr-ai-footer">
                  <div className="tr-preset-row">
                    {chatPresets.filter((p) => p.followup !== false).map((p) => (
                      <button
                        key={p.id}
                        type="button"
                        className="tr-preset-chip"
                        disabled={chatStreaming || !canAsk}
                        onClick={() => askFollowUp({ preset: p.id })}
                      >
                        {p.label}
                      </button>
                    ))}
                  </div>
                  <form className="tr-composer" onSubmit={handleChatSubmit}>
                    <textarea
                      rows={1}
                      value={chatInput}
                      onChange={(e) => setChatInput(e.target.value)}
                      onKeyDown={handleChatKeyDown}
                      placeholder="针对这篇继续追问细节、公式或工程权衡…（Enter 发送）"
                      disabled={!canAsk}
                    />
                    {chatStreaming ? (
                      <button
                        type="button"
                        className="tr-send-btn stop"
                        onClick={stopChat}
                        aria-label="停止追问输出"
                        title="停止"
                      >
                        <StopGlyph size={13} />
                      </button>
                    ) : (
                      <button
                        type="submit"
                        className="tr-send-btn"
                        disabled={!chatInput.trim() || !canAsk}
                        aria-label="发送追问"
                        title="发送"
                      >
                        <ArrowUp size={15} aria-hidden="true" />
                      </button>
                    )}
                  </form>
                </div>
              </section>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

export function TechnicalReadingAction({
  targetType, targetId, modelUid, onSavedNote, onEvaluated, onClaimChanged, onSummaryChanged, articles, onKept, className = "v5-btn soft", label = "AI 伴读",
}: Target & {
  articles?: ReadingArticle[];
  onKept?: (itemId: string, kind: "snapshot" | "paper") => void;
  className?: string;
  label?: string;
}) {
  const [activeId, setActiveId] = useState<string | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const close = useCallback(() => {
    setActiveId(null);
    triggerRef.current?.focus({ preventScroll: true });
  }, []);
  return (
    <>
      <button ref={triggerRef} type="button" className={className} aria-haspopup="dialog"
        aria-label={articles && articles.length > 1 ? `${label}，${articles.length} 篇来源` : label}
        title={label}
        onClick={() => setActiveId(targetId)}
      >
        <BookOpen size={14} aria-hidden="true" /> <span className="tr-entry-label">{label}</span>
        {articles && articles.length > 1 && <span className="tr-source-count">{articles.length} 篇</span>}
      </button>
      {activeId &&
        createPortal(
          <TechnicalReadingWorkbench
            key={`${targetType}:${activeId}`}
            targetType={targetType}
            targetId={activeId}
            initialModelUid={modelUid}
            articles={articles}
            onArticleChange={setActiveId}
            onSavedNote={onSavedNote}
            onEvaluated={activeId === targetId ? onEvaluated : undefined}
            onClaimChanged={activeId === targetId ? onClaimChanged : undefined}
            onSummaryChanged={activeId === targetId ? onSummaryChanged : undefined}
            onKept={onKept}
            onClose={close}
          />,
          document.querySelector(".workspace-app") || document.body,
        )}
    </>
  );
}

const CLAIM_COVERAGE: Record<ReadingCardClaim["coverage"], string> = {
  short: "基于来源短摘",
  excerpt: "伴读 · 仅摘要",
  sampled: "伴读 · 正文抽样",
  full_text: "伴读 · 全文",
  unknown: "伴读 · 范围未记录",
  external: "外部伴读",
};

export function ReadingClaimSummary({ claim, fallback, result, whyYou, language }: {
  claim?: ReadingCardClaim | null;
  fallback: string;
  result?: string;
  whyYou?: string;
  language?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const fullText = (claim?.text || fallback || "").trim();
  const hasDetail = Boolean(
    (claim?.markdown && claim.markdown.length > 72)
    || fullText.length > 72
    || (result && result !== fallback)
    || whyYou
  );
  return (
    <div className="v5-signal-body">
      <p className={`tr-claim-lead${expanded ? "" : " is-clamped"}`}>
        <span className="v5-badge neutral">{claim ? CLAIM_COVERAGE[claim.coverage] : "一句话定位"}</span>{" "}
        <span lang={language}>{fullText}</span>
      </p>
      {hasDetail && (
        <button
          type="button"
          className="tr-claim-toggle"
          aria-expanded={expanded}
          onClick={(e) => { e.stopPropagation(); setExpanded((v) => !v); }}
        >
          {expanded ? "收起论点 ▴" : "展开论点 ▾"}
        </button>
      )}
      {expanded && (
        <div className="tr-claim-drawer" onClick={(e) => e.stopPropagation()}>
          {claim?.markdown ? (
            <MarkdownView content={claim.markdown} compact allowRemoteImages={false} />
          ) : (
            <p lang={language}>{fullText}</p>
          )}
          {result && result !== fallback && (
            <p className="technical-reading-card-result" lang={language}><strong>核心结果</strong>{result}</p>
          )}
          {whyYou && <p className="tr-claim-why"><strong>关注关联</strong> {whyYou}</p>}
        </div>
      )}
    </div>
  );
}
