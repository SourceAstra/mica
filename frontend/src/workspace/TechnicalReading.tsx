import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import {
  AlertCircle,
  ArrowLeft,
  ArrowUp,
  ArrowUpRight,
  BookmarkPlus,
  BookOpen,
  Check,
  Columns2,
  Cpu,
  Download,
  FileText,
  Globe,
  PanelRight,
  RefreshCw,
  ShieldCheck,
  Square,
  Trash2,
  X,
} from "lucide-react";
import { api, message, streamSse } from "./api";
import {
  EVALUATION_OPTIONS as RATING_OPTIONS,
  EvaluationBadge,
  LOCAL_ONLY_EVAL_NOTE,
  ratingMeta,
  submitReadingEvaluation,
} from "./EvaluationBadge";
import type { EvaluateResponse } from "./EvaluationBadge";
import { GeminiReading } from "./GeminiReading";
import type { ExternalReadingReport } from "./GeminiReading";
import { MarkdownView } from "./MarkdownView";
import { modelChoiceLabel } from "./modelPool";
import { KeepTopicsModal } from "./TopicTagsModal";
import type { KnowledgeEntry, ReaderChatMessage, ReadingEvaluation, ReadingRating } from "./types";
import { READER_FOLLOWUP_PRESETS, useReaderChat } from "./useReaderChat";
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
  item_id?: string | null;
};

type ReadingReportView = {
  status: "not_generated" | "generating" | "ready";
  source: null | { id: string; title: string; url: string; coverage: "full_text" | "excerpt" };
  language: string;
  markdown?: string;
  report: null | { id?: string; model_uid?: string; created_at?: string };
};

type ReadingWorkspaceResponse = {
  target_type: TargetType;
  target_id: string;
  material_revision?: number;
  title: string;
  domain: string;
  url: string;
  visibility: string;
  prepared: boolean;
  snapshot_url?: string;
  attachment: ReadingAttachment;
  source: null | { id: string; title: string; url: string; coverage: "full_text" | "excerpt" | "none" };
  passages: ReadingPassage[];
  report: ReadingReportView;
  external_revision: string | null;
  external_report: ExternalReadingReport | null;
  evaluation?: ReadingEvaluation | null;
  kept_item_id?: string | null;
  source_id?: string | null;
};

export function ReadingEvaluationBar({
  targetType,
  targetId,
  visibility,
  evaluation,
  title,
  domain,
  keptItemId,
  sourceId,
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
  title: string;
  domain?: string;
  keptItemId?: string | null;
  sourceId?: string | null;
  variant?: "ribbon" | "card";
  highlightRequired?: boolean;
  requiredHint?: string;
  onEvaluated: (res: EvaluateResponse) => void;
  onEvaluateError?: () => void;
  onForceClose?: () => void;
  onKept?: (itemId: string) => void;
}) {
  const [reason, setReason] = useState(evaluation?.reason || "");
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
    setReason(evaluation?.reason || "");
  }, [evaluation?.reason]);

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
  const currentRating = evaluation?.rating ?? null;
  const reasonDirty = Boolean(currentRating) && reason.trim() !== (evaluation?.reason || "").trim();

  const handleRate = async (rating: ReadingRating) => {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const res = await submitReadingEvaluation(targetType, targetId, rating, reason);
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
    if (!currentRating) return;
    void handleRate(currentRating);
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

  const showKeepAction = targetType === "candidate" && currentRating === "high_value";
  const showNoValueHint = targetType === "candidate" && currentRating === "no_value";
  const showVerifyAction =
    targetType === "knowledge_page" &&
    visibility === "public_source" &&
    currentRating === "high_value";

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
          {currentRating ? (
            <span className="tr-eval-status">已评：{ratingMeta(currentRating).label}</span>
          ) : (
            !highlightRequired && <span className="tr-eval-pending">待评价（必评）</span>
          )}
          {visibility === "local_only" && (
            <span className="tr-eval-privacy">{LOCAL_ONLY_EVAL_NOTE}</span>
          )}
        </div>

        <div className="tr-eval-controls">
          <div className="tr-eval-actions">
            {RATING_OPTIONS.map((opt) => (
              <button
                key={opt.rating}
                type="button"
                className={`tr-eval-btn ${opt.tone}${currentRating === opt.rating ? " active" : ""}`}
                aria-pressed={currentRating === opt.rating}
                disabled={busy}
                onClick={() => void handleRate(opt.rating)}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <form className="tr-eval-reason-row" onSubmit={handleReasonSubmit}>
            <input
              type="text"
              className="tr-eval-reason-input"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="可选：简短理由（如 实测详实 / 概念科普太浅）"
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

      {(effectMsg || showKeepAction || showNoValueHint || showVerifyAction || error) && (
        <div className="tr-eval-feedback">
          {effectMsg && (
            <span className="tr-eval-effect" role="status">
              {effectMsg}
            </span>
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
            <span className="tr-eval-hint">已标记为无价值</span>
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
      onEvaluated={(res) => onEvaluated?.(res.evaluation)}
    />
  );
}

type Target = {
  targetType: TargetType;
  targetId: string;
  modelUid?: string;
  onSavedNote?: () => void;
  onEvaluated?: (res: EvaluateResponse) => void;
};

type ReadingArticle = { id: string; title: string };
type ReadingMode = "choose" | "gemini" | "internal";

function downloadGateKind(ws: ReadingWorkspaceResponse | null): "pdf" | "web" | null {
  if (!ws || savedMode(ws)) return null;
  if (ws.attachment.has_attachment && !ws.attachment.downloaded) return "pdf";
  if (
    ws.target_type === "candidate" &&
    !ws.attachment.has_attachment &&
    !ws.prepared &&
    /^https?:\/\//i.test(ws.url)
  ) {
    return "web";
  }
  return null;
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

function DownloadGate({
  kind,
  ws,
  apiBase,
  onReload,
  onPrepared,
  onUseGemini,
}: {
  kind: "pdf" | "web";
  ws: ReadingWorkspaceResponse;
  apiBase: string;
  onReload: () => Promise<void>;
  onPrepared: (next: ReadingWorkspaceResponse) => void;
  onUseGemini: () => void;
}) {
  const [busyMode, setBusyMode] = useState<"" | "pdf" | "full" | "excerpt_only" | "browser">("");
  const [error, setError] = useState("");
  const busyRef = useRef(false);
  const autoTriggeredRef = useRef("");
  const downloading = busyMode !== "";

  const runPrepare = useCallback(
    async (mode: "full" | "excerpt_only" | "browser") => {
      if (busyRef.current) return;
      busyRef.current = true;
      setBusyMode(mode);
      setError("");
      try {
        const next = await api<ReadingWorkspaceResponse>(`${apiBase}/prepare`, {
          method: "POST",
          body: JSON.stringify(mode === "full" ? { mode: "full", strict: true } : { mode }),
          timeoutMs: mode === "browser" ? 300000 : 45000,
        });
        onPrepared(next);
      } catch (e) {
        setError(message(e));
      } finally {
        busyRef.current = false;
        setBusyMode("");
      }
    },
    [apiBase, onPrepared],
  );

  useEffect(() => {
    if (kind !== "web") return;
    const key = `${ws.target_type}:${ws.target_id}`;
    if (autoTriggeredRef.current === key) return;
    autoTriggeredRef.current = key;
    void runPrepare("full");
  }, [kind, ws.target_type, ws.target_id, runPrepare]);

  async function downloadPdf() {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusyMode("pdf");
    setError("");
    try {
      await api(`/discovery/papers/${encodeURIComponent(ws.target_id)}/pdf`, {
        method: "POST",
        body: "{}",
        timeoutMs: 90000,
      });
      await onReload();
    } catch (e) {
      setError(message(e));
    } finally {
      busyRef.current = false;
      setBusyMode("");
    }
  }

  if (kind === "pdf") {
    return (
      <section className="tr-gate" aria-label="下载 PDF 原件">
        <h3>先下载 PDF 原件</h3>
        <p>原件就绪后，可在 Chrome 打开或下载到设备，再选择伴读方式。</p>
        {error && <p className="workspace-error" role="alert">{error}</p>}
        <button type="button" className="v5-btn primary" disabled={downloading} onClick={() => void downloadPdf()}>
          <Download size={15} aria-hidden="true" /> {downloading ? "正在下载原件…" : "下载 PDF 原件"}
        </button>
      </section>
    );
  }

  const extUrl = originalLink(ws);
  return (
    <section className="tr-gate" aria-label="下载网页原文">
      <h3>{busyMode === "full" && !error ? "正在下载网页原文…" : "先下载网页原文"}</h3>
      <p>
        {busyMode === "full" && !error
          ? "正在抓取并清洗正文段落，完成后即可进入伴读（也可先在上方直接完成评价）。"
          : busyMode === "browser"
            ? "请在弹出的内置浏览器窗口完成浏览或人机验证，然后点击「导入正文到 Mica」。"
            : "自动下载未成功。可在内置浏览器打开并一键导入正文，或使用 Chrome Gemini 伴读。"}
      </p>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      <div className="tr-guide-actions">
        {(error || busyMode === "browser") && (
          <button
            type="button"
            className="v5-btn primary"
            disabled={downloading}
            onClick={() => void runPrepare("browser")}
          >
            <Globe size={15} aria-hidden="true" />
            {busyMode === "browser" ? "等待内置浏览器导入…" : "在内置浏览器中打开"}
          </button>
        )}
        {error && (
          <button type="button" className="v5-btn soft" disabled={downloading} onClick={onUseGemini}>
            <PanelRight size={15} aria-hidden="true" /> 使用 Chrome Gemini 伴读
          </button>
        )}
        {extUrl && (
          <a className="v5-btn" href={extUrl} target="_blank" rel="noreferrer">
            <ArrowUpRight size={14} aria-hidden="true" /> 打开原文
          </a>
        )}
        <button
          type="button"
          className={error || busyMode === "browser" ? "v5-btn" : "v5-btn primary"}
          disabled={downloading}
          onClick={() => void runPrepare("full")}
        >
          <Download size={15} aria-hidden="true" /> {busyMode === "full" ? "正在下载原文…" : "重试下载原文"}
        </button>
        {ws.passages.length > 0 && (
          <button type="button" className="v5-btn" disabled={downloading} onClick={() => void runPrepare("excerpt_only")}>
            <FileText size={14} aria-hidden="true" /> 仅基于摘要继续伴读
          </button>
        )}
      </div>
    </section>
  );
}

function ReadingEntry({ ws, loading, error, onReload, onChoose }: {
  ws: ReadingWorkspaceResponse | null;
  loading: boolean;
  error: string;
  onReload: () => Promise<void>;
  onChoose: (mode: "gemini" | "internal") => void;
}) {
  if (!ws) return (
    <div className="tr-gate">
      {loading ? <p role="status">正在读取原件与已保存的伴读…</p> : (
        <>
          {error && <p className="workspace-error" role="alert">{error}</p>}
          <button type="button" className="v5-btn" onClick={() => void onReload()}>重试</button>
        </>
      )}
    </div>
  );

  return (
    <section className="tr-guide" aria-label="选择伴读方式">
      <h3>选择伴读方式</h3>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      <div className="tr-reading-options">
        <button type="button" className="tr-reading-option tr-reading-option-gemini" onClick={() => onChoose("gemini")}>
          <span className="tr-reading-option-title"><PanelRight size={17} aria-hidden="true" /> Chrome Gemini</span>
          <span className="tr-reading-option-detail">{ws.external_report ? "查看已导入的结果" : "在 Chrome 侧栏伴读，结果贴回 Mica"}</span>
          <span className="v5-badge mica">Mica 0 Token</span>
        </button>
        <button type="button" className="tr-reading-option" onClick={() => onChoose("internal")}>
          <span className="tr-reading-option-title"><Cpu size={17} aria-hidden="true" /> Mica 内置模型</span>
          <span className="tr-reading-option-detail">{ws.report.status === "ready" ? "查看已保存的伴读" : "选择模型后开始伴读，可对照原文追问"}</span>
        </button>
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

function TechnicalReadingWorkbench({
  targetType,
  targetId,
  initialModelUid = "",
  initialMode = "choose",
  articles,
  onArticleChange,
  onSavedNote,
  onEvaluated,
  onKept,
  onClose,
}: {
  targetType: TargetType;
  targetId: string;
  initialModelUid?: string;
  initialMode?: ReadingMode;
  articles?: ReadingArticle[];
  onArticleChange?: (id: string, mode: ReadingMode) => void;
  onSavedNote?: () => void;
  onEvaluated?: (res: EvaluateResponse) => void;
  onKept?: (itemId: string) => void;
  onClose: () => void;
}) {
  const [mode, setMode] = useState<ReadingMode>(initialMode);
  const [ws, setWs] = useState<ReadingWorkspaceResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [markdown, setMarkdown] = useState("");
  const [reportModel, setReportModel] = useState("");
  const [reportCreatedAt, setReportCreatedAt] = useState("");
  const [streaming, setStreaming] = useState(false);

  const [layoutMode, setLayoutMode] = useState<"split" | "focus">("split");
  const [leftMode, setLeftMode] = useState<"original" | "text">("original");
  const [mobileTab, setMobileTab] = useState<"ai" | "source">("ai");
  const [activePassageId, setActivePassageId] = useState("");

  const [chatInput, setChatInput] = useState("");
  const [savedNotes, setSavedNotes] = useState({ gemini: false, internal: false });
  const [savedFollowups, setSavedFollowups] = useState<Record<string, boolean>>({});
  const [noteBusy, setNoteBusy] = useState(false);
  const [refetchingFull, setRefetchingFull] = useState(false);
  const [gateBypassed, setGateBypassed] = useState(false);
  const [pendingCloseForEval, setPendingCloseForEval] = useState(false);
  const [evalApiFailed, setEvalApiFailed] = useState(false);
  const evalRibbonRef = useRef<HTMLDivElement | null>(null);
  const articlePickerRef = useRef<HTMLSelectElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const readingModeOpened = useRef(initialMode !== "choose");
  const hadOriginalRef = useRef(false);
  const autoSnapKeyRef = useRef("");

  useEffect(() => {
    setGateBypassed(false);
    hadOriginalRef.current = false;
    autoSnapKeyRef.current = "";
  }, [targetType, targetId]);

  const {
    messages: chatMessages,
    models,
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
  const autoOpenRef = useRef(initialMode === "choose");
  const reportAbortRef = useRef<AbortController | null>(null);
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
      reportAbortRef.current?.abort();
      if (highlightTimerRef.current) window.clearTimeout(highlightTimerRef.current);
    };
  }, []);

  const applyWorkspace = useCallback((next: ReadingWorkspaceResponse) => {
    setWs(next);
    const hasOriginal = Boolean(next.attachment.pdf_url || next.snapshot_url);
    if (!hasOriginal) {
      setLeftMode("text");
    } else if (!hadOriginalRef.current) {
      setLeftMode("original");
    }
    hadOriginalRef.current = hasOriginal;
    if (next.report.status === "ready" && next.report.markdown) {
      setMarkdown(next.report.markdown);
      setReportModel(next.report.report?.model_uid || "");
      setReportCreatedAt(next.report.report?.created_at || "");
    } else {
      setMarkdown("");
      setReportModel("");
      setReportCreatedAt("");
    }
  }, []);

  const loadInitial = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError("");
    try {
      const workspaceRes = await api<ReadingWorkspaceResponse>(
        `${base}/workspace${initialMode === "internal" ? "?opened=1" : ""}`,
        { signal },
      );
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
  }, [applyWorkspace, base, initialMode]);

  useEffect(() => {
    const controller = new AbortController();
    void loadInitial(controller.signal);
    return () => controller.abort();
  }, [loadInitial]);

  function chooseMode(next: "gemini" | "internal", current: ReadingWorkspaceResponse | null = ws) {
    readingModeOpened.current = true;
    setMode(next);
    setError("");
    setNotice("");
    setMobileTab("ai");
    if (next === "internal" && targetType === "candidate" && current?.report.status === "ready") {
      void api<ReadingWorkspaceResponse>(`${base}/workspace?opened=1`).catch(() => {});
    }
  }

  async function startReadingStream(force: boolean, sourceMode?: "excerpt_only" | "full") {
    if (mode !== "internal" || !ws || !modelUid || reportAbortRef.current) return;
      const controller = new AbortController();
      reportAbortRef.current = controller;
      setStreaming(true);
      setError("");
      setNotice("");
      let buf = "";
      try {
        if (sourceMode) {
          const next = await api<ReadingWorkspaceResponse>(`${base}/prepare`, {
            method: "POST", signal: controller.signal, body: JSON.stringify({ mode: sourceMode }),
          });
          applyWorkspace(next);
          if (sourceMode === "full" && next.source?.coverage !== "full_text") {
            setNotice("暂未取得可读全文，仍可使用已保存的摘要。");
            return;
          }
        }
        setMarkdown("");
        setReportCreatedAt("");
        setSavedNotes((current) => ({ ...current, internal: false }));
        await streamSse(
          `${base}/stream`,
          { model_uid: modelUid, force },
          {
            signal: controller.signal,
            onEvent: (event, data) => {
              if (event === "meta") {
                if (typeof data.model_uid === "string") setReportModel(data.model_uid);
              } else if (event === "cached") {
                const md = typeof data.markdown === "string" ? data.markdown : "";
                setMarkdown(md);
                setReportModel(typeof data.model_uid === "string" ? data.model_uid : "");
                setReportCreatedAt(typeof data.created_at === "string" ? data.created_at : "");
              } else if (event === "delta") {
                const piece = typeof data.text === "string" ? data.text : "";
                buf += piece;
                setMarkdown(buf);
              } else if (event === "done") {
                const md = typeof data.markdown === "string" ? data.markdown : buf;
                setMarkdown(md);
                if (typeof data.model_uid === "string") setReportModel(data.model_uid);
                if (typeof data.created_at === "string") setReportCreatedAt(data.created_at);
              }
            },
          },
        );
        if (!controller.signal.aborted) {
          const next = await api<ReadingWorkspaceResponse>(`${base}/workspace`, { signal: controller.signal });
          applyWorkspace(next);
        }
      } catch (e) {
        if (!controller.signal.aborted) {
          setError(message(e));
        }
      } finally {
        if (reportAbortRef.current === controller) {
          reportAbortRef.current = null;
          setStreaming(false);
        }
      }
  }

  const handlePassageClick = (pid: string) => {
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

  // 下载闸门拦截从未伴读过且未准备原文的 PDF / 网页；已有结果或主动改用 Gemini 时跳过。
  const gateKind = gateBypassed ? null : downloadGateKind(ws);
  const gate = Boolean(gateKind);
  const showInternal = mode === "internal" && !gate && !loading;
  const showGemini = mode === "gemini" && !gate && !loading;
  const showSplit = Boolean(ws && (showInternal || showGemini));
  const sourceUrl = originalLink(ws);
  const badge = coverageLabel(ws);
  const title = ws?.title || articles?.find((article) => article.id === targetId)?.title || "AI 伴读";
  const normalizedVisibility: "public_source" | "local_only" =
    ws?.visibility === "local_only" ? "local_only" : "public_source";
  const showEvaluation = Boolean(ws && !loading && (targetType === "candidate" || readingModeOpened.current));
  const mustEvaluateBeforeClose = showEvaluation && ws?.evaluation == null;

  const performBack = useCallback(() => {
    if (mode === "choose" || gate) {
      onClose();
      return;
    }
    reportAbortRef.current?.abort();
    stopChat();
    setMode("choose");
    setError("");
    setNotice("");
  }, [gate, mode, onClose, stopChat]);

  const requestClose = useCallback(() => {
    if (mustEvaluateBeforeClose && !evalApiFailed) {
      setPendingCloseForEval(true);
      evalRibbonRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      return;
    }
    onClose();
  }, [evalApiFailed, mustEvaluateBeforeClose, onClose]);

  requestCloseRef.current = requestClose;

  const back = useCallback(() => {
    if (mode === "choose" || gate) {
      requestClose();
      return;
    }
    performBack();
  }, [gate, mode, performBack, requestClose]);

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

  const handlePrepared = useCallback(
    (next: ReadingWorkspaceResponse) => {
      setGateBypassed(false);
      applyWorkspace(next);
      setError("");
      setNotice("");
    },
    [applyWorkspace],
  );

  const handleUseGeminiDirectly = useCallback(() => {
    setGateBypassed(true);
    setMode("gemini");
    setError("");
    setNotice("");
    setMobileTab("ai");
  }, []);

  useEffect(() => {
    if (
      !ws ||
      loading ||
      gate ||
      targetType !== "candidate" ||
      ws.attachment.has_attachment ||
      ws.snapshot_url ||
      ws.source?.coverage !== "full_text" ||
      savedMode(ws) ||
      !/^https?:\/\//i.test(ws.url)
    ) {
      return;
    }
    const key = `${targetType}:${targetId}`;
    if (autoSnapKeyRef.current === key) return;
    autoSnapKeyRef.current = key;
    const controller = new AbortController();
    void api<ReadingWorkspaceResponse>(`${base}/prepare`, {
      method: "POST",
      signal: controller.signal,
      body: JSON.stringify({ mode: "full", strict: true, force: true }),
      timeoutMs: 45000,
    })
      .then((next) => {
        if (!controller.signal.aborted && next.snapshot_url) {
          applyWorkspace(next);
        }
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [ws, loading, gate, targetType, targetId, base, applyWorkspace]);

  const refetchWebFull = async () => {
    if (!ws || refetchingFull) return;
    setRefetchingFull(true);
    setError("");
    setNotice("");
    try {
      const next = await api<ReadingWorkspaceResponse>(`${base}/prepare`, {
        method: "POST",
        body: JSON.stringify({ mode: "full", strict: true, force: true }),
        timeoutMs: 45000,
      });
      applyWorkspace(next);
      if (next.snapshot_url) {
        setLeftMode("original");
      }
      setNotice("已重新拉取网页原件与分段文本。");
    } catch (e) {
      setError(message(e));
    } finally {
      setRefetchingFull(false);
    }
  };

  const downloadWebText = () => {
    if (!ws || !ws.passages.length) return;
    const parts = [
      ws.title,
      sourceUrl ? `原文链接：${sourceUrl}` : "",
      "",
      ...ws.passages.map((p) => `[${p.id}] ${p.locator}\n${p.quote}`),
    ];
    const blob = new Blob([parts.join("\n\n")], { type: "text/plain;charset=utf-8" });
    const href = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const safeName = (ws.title || "article").replace(/[\\/:*?"<>|]/g, "_").slice(0, 48);
    a.href = href;
    a.download = `${safeName}.txt`;
    a.click();
    URL.revokeObjectURL(href);
  };

  const renderGeminiContent = () =>
    ws ? (
      <>
        <GeminiReading
          key={ws.external_revision || base}
          apiBase={base}
          revision={ws.external_revision}
          report={ws.external_report}
          sourceUrl={sourceUrl}
          downloadUrl={ws.attachment.download_url}
          privateSource={ws.visibility !== "public_source"}
          language={ws.report.language}
          onReportChange={(external_report) => {
            setWs((current) => current && { ...current, external_report });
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
        <header className="tr-topbar">
          <div className="tr-topbar-left">
            <button type="button" className="tr-icon-btn" onClick={back} aria-label={mode === "choose" ? "返回" : "返回伴读方式"}>
              <ArrowLeft size={16} aria-hidden="true" />
            </button>
            <div className="tr-title-wrap">
              <h2 title={title}>{title}</h2>
              <div className="tr-title-meta">
                <span className={`v5-badge ${badge.tone}`}>{badge.text}</span>
                {ws?.visibility === "local_only" && <span className="v5-badge neutral">仅本机</span>}
                {ws?.domain && <span className="tr-meta-chip">{ws.domain}</span>}
                {sourceUrl && (
                  <a href={sourceUrl} target="_blank" rel="noreferrer" className="tr-ext-link">
                    原文链接 <ArrowUpRight size={12} aria-hidden="true" />
                  </a>
                )}
              </div>
            </div>
          </div>

          <div className="tr-topbar-right">
            {showSplit && ws && (
              <>
                {(ws.attachment.pdf_url || ws.snapshot_url) && (
                  <div className="tr-seg" role="group" aria-label="原文视图切换">
                    <button
                      type="button"
                      className={leftMode === "original" ? "active" : ""}
                      onClick={() => setLeftMode("original")}
                    >
                      {ws.attachment.pdf_url ? "PDF 原件" : "网页原件"}
                    </button>
                    <button
                      type="button"
                      className={leftMode === "text" ? "active" : ""}
                      onClick={() => setLeftMode("text")}
                    >
                      分段文本
                    </button>
                  </div>
                )}

                <button
                  type="button"
                  className="v5-btn tr-desktop-only"
                  onClick={() => setLayoutMode((m) => (m === "split" ? "focus" : "split"))}
                  title={layoutMode === "split" ? "切换单栏专注阅读" : "恢复左右双栏对照"}
                >
                  {layoutMode === "split" ? <PanelRight size={14} /> : <Columns2 size={14} />}
                  <span>{layoutMode === "split" ? "单栏专注" : "双栏对照"}</span>
                </button>
              </>
            )}

            {showInternal && ws && (
              <>
                {targetType === "candidate" && ws.source?.coverage === "excerpt" && (
                  <button type="button" className="v5-btn" disabled={!modelUid || streaming || chatStreaming}
                    aria-label="获取全文并伴读" title="获取全文并伴读"
                    onClick={() => void startReadingStream(false, "full")}>
                    <BookOpen size={13} aria-hidden="true" /> <span>获取全文并伴读</span>
                  </button>
                )}

                {markdown && !streaming && <button type="button" className="v5-btn" disabled={!modelUid}
                  onClick={() => void startReadingStream(true)} title="使用当前内置模型重新生成伴读">
                  <RefreshCw size={13} aria-hidden="true" /> <span>重新伴读</span>
                </button>}

                <button
                  type="button"
                  className="v5-btn soft"
                  aria-label={savedNotes.internal ? "已存笔记" : "存为笔记"}
                  disabled={!ws.prepared || !markdown.trim() || streaming || noteBusy || savedNotes.internal}
                  onClick={() => void saveReadingNote("internal")}
                >
                  {savedNotes.internal ? <Check size={13} aria-hidden="true" /> : <BookmarkPlus size={13} aria-hidden="true" />}
                  <span>{savedNotes.internal ? "已存笔记" : "存为笔记"}</span>
                </button>
              </>
            )}

            <button ref={closeButtonRef} type="button" className="tr-icon-btn" onClick={requestClose} aria-label="关闭工作台" title="关闭 (Esc)">
              <X size={17} aria-hidden="true" />
            </button>
          </div>
        </header>

        {articles && articles.length > 1 && (
          <label className="tr-article-picker">
            <span>选择来源 · {articles.length} 篇</span>
            <select
              ref={articlePickerRef}
              value={targetId}
              disabled={streaming || chatStreaming || noteBusy || refetchingFull}
              onChange={(event) => onArticleChange?.(event.target.value, mode)}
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
              title={ws.title}
              domain={ws.domain}
              keptItemId={ws.kept_item_id}
              sourceId={ws.source_id}
              highlightRequired={pendingCloseForEval && ws.evaluation == null}
              requiredHint="请先评价后再关闭（质量差可直接点「👎 无价值」，无需填写伴读结果）"
              onEvaluated={handleEvaluationSaved}
              onEvaluateError={() => setEvalApiFailed(true)}
              onForceClose={evalApiFailed ? onClose : undefined}
              onKept={(itemId) => {
                setWs((current) => current && { ...current, kept_item_id: itemId });
                onKept?.(itemId);
              }}
            />
          </div>
        )}

        {showSplit && ws && (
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
              {ws.attachment.pdf_url ? "PDF / 原文" : ws.snapshot_url ? "网页 / 原文" : "查看原文"}
            </button>
          </div>
        )}

        {gateKind && ws ? (
          <div className="tr-center-state">
            <DownloadGate
              kind={gateKind}
              ws={ws}
              apiBase={base}
              onReload={() => loadInitial()}
              onPrepared={handlePrepared}
              onUseGemini={handleUseGeminiDirectly}
            />
          </div>
        ) : !ws || loading || mode === "choose" ? (
          <div className="tr-center-state">
            <ReadingEntry ws={ws} loading={loading} error={error} onReload={() => loadInitial()} onChoose={chooseMode} />
          </div>
        ) : (
          <div className={`tr-body ${layoutMode} mobile-${mobileTab}`}>
            {layoutMode === "split" && (
              <section className="tr-pane tr-source-pane" aria-label="原文对照">
                <div className="tr-pane-subbar">
                  <span className="tr-pane-label">
                    {leftMode === "original" && ws.attachment.pdf_url
                      ? "PDF 原件预览"
                      : leftMode === "original" && ws.snapshot_url
                        ? "网页原件视图"
                        : `原文分段对照（${ws.passages.length} 段）`}
                  </span>
                  <div className="tr-pane-subactions">
                    {targetType === "candidate" && !ws.attachment.has_attachment && !savedMode(ws) && (
                      <button
                        type="button"
                        className="tr-sublink-btn"
                        disabled={refetchingFull}
                        onClick={() => void refetchWebFull()}
                      >
                        <RefreshCw size={12} aria-hidden="true" />
                        {refetchingFull ? "拉取中…" : ws.snapshot_url ? "刷新原件" : "拉取网页原件"}
                      </button>
                    )}
                    {ws.attachment.download_url ? (
                      <a className="tr-sublink" href={ws.attachment.download_url} download>
                        <Download size={13} aria-hidden="true" /> 下载原件
                      </a>
                    ) : ws.passages.length > 0 ? (
                      <button type="button" className="tr-sublink-btn" onClick={downloadWebText}>
                        <Download size={13} aria-hidden="true" /> 下载原文 (.txt)
                      </button>
                    ) : null}
                  </div>
                </div>

                {leftMode === "original" && ws.attachment.pdf_url ? (
                  <iframe className="tr-pdf-frame" src={ws.attachment.pdf_url} title={ws.title} />
                ) : leftMode === "original" && ws.snapshot_url ? (
                  <iframe
                    className="tr-pdf-frame tr-web-frame"
                    sandbox="allow-popups allow-popups-to-escape-sandbox"
                    src={ws.snapshot_url}
                    title={ws.title}
                  />
                ) : (
                  <div className="tr-source-scroll">
                    {ws.passages.length > 0 ? (
                      ws.passages.map((p) => (
                        <article
                          key={p.id}
                          id={`tr-passage-${p.id}`}
                          className={`tr-passage${activePassageId === p.id ? " active" : ""}`}
                        >
                          <header className="tr-passage-head">
                            <span className="tr-passage-id">{p.id}</span>
                            <span className="tr-passage-loc">{p.locator}</span>
                          </header>
                          <p>{p.quote}</p>
                        </article>
                      ))
                    ) : (
                      <p className="workspace-note">暂无分段正文。</p>
                    )}
                  </div>
                )}
              </section>
            )}

            {showGemini ? (
              <section className="tr-pane tr-ai-pane tr-gemini-pane" aria-label="Gemini 伴读">
                <div className="tr-ai-scroll tr-gemini-pane-scroll">
                  {renderGeminiContent()}
                </div>
              </section>
            ) : (
              <section className="tr-pane tr-ai-pane" aria-label="AI 理解与追问">
              {models.length > 0 && (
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
                      {models.map((m) => (
                        <option key={m.uid} value={m.uid}>
                          {modelChoiceLabel(m, models)}
                          {m.is_private_boundary ? " [私有]" : ""}
                        </option>
                      ))}
                    </select>
                  </label>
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
                      onClick={() => reportAbortRef.current?.abort()}
                    >
                      <Square size={11} aria-hidden="true" /> 停止生成
                    </button>
                  </div>
                )}

                {!markdown && !streaming && (
                  <div className="tr-empty-ai">
                    <p>{models.length ? "点击开始后，Mica 会整理原文并调用所选模型。" : "可在「设置 → 模型与预算」启用伴读模型。"}</p>
                    {models.length > 0 && <div className="tr-guide-actions">
                      <button type="button" className="v5-btn primary" disabled={!modelUid || chatStreaming} onClick={() => void startReadingStream(false)}>
                        <BookOpen size={14} aria-hidden="true" /> 开始内置伴读
                      </button>
                      {targetType === "candidate" && !ws.prepared && !ws.attachment.has_attachment && ws.passages.length > 0 &&
                        <button type="button" className="v5-btn" disabled={!modelUid || chatStreaming} onClick={() => void startReadingStream(false, "excerpt_only")}>
                          <FileText size={14} aria-hidden="true" /> 仅基于摘要伴读
                        </button>}
                    </div>}
                  </div>
                )}

                {markdown && (
                  <div className="tr-ai-report">
                    <MarkdownView
                      content={markdown}
                      allowRemoteImages={false}
                      onPassageClick={handlePassageClick}
                    />
                    {!streaming && (reportModel || reportCreatedAt) && (
                      <footer className="tr-provenance v5-tabular">
                        已缓存复用 · {reportModel || "默认模型"}
                        {reportCreatedAt ? ` · ${new Date(reportCreatedAt).toLocaleString("zh-CN")}` : ""}
                      </footer>
                    )}
                  </div>
                )}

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
                  {READER_FOLLOWUP_PRESETS.map((p) => (
                    <button
                      key={p.id}
                      type="button"
                      className="tr-preset-chip"
                      disabled={chatStreaming || models.length === 0}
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
                    disabled={models.length === 0}
                  />
                  {chatStreaming ? (
                    <button
                      type="button"
                      className="tr-send-btn stop"
                      onClick={stopChat}
                      aria-label="停止追问输出"
                      title="停止"
                    >
                      <Square size={13} aria-hidden="true" />
                    </button>
                  ) : (
                    <button
                      type="submit"
                      className="tr-send-btn"
                      disabled={!chatInput.trim() || models.length === 0}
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
  targetType, targetId, modelUid, onSavedNote, onEvaluated, articles, onKept, className = "v5-btn soft",
}: Target & {
  articles?: ReadingArticle[];
  onKept?: (itemId: string) => void;
  className?: string;
}) {
  const [active, setActive] = useState<{ id: string; mode: ReadingMode } | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const close = useCallback(() => {
    setActive(null);
    triggerRef.current?.focus({ preventScroll: true });
  }, []);
  return (
    <>
      <button ref={triggerRef} type="button" className={className} aria-haspopup="dialog"
        aria-label={articles && articles.length > 1 ? `AI 伴读，${articles.length} 篇来源` : "AI 伴读"}
        title="打开 AI 伴读"
        onClick={() => setActive({ id: targetId, mode: "choose" })}
      >
        <BookOpen size={14} aria-hidden="true" /> <span className="tr-entry-label">AI 伴读</span>
        {articles && articles.length > 1 && <span className="tr-source-count">{articles.length} 篇</span>}
      </button>
      {active &&
        createPortal(
          <TechnicalReadingWorkbench
            key={active.id}
            targetType={targetType}
            targetId={active.id}
            initialModelUid={modelUid}
            initialMode={active.mode}
            articles={articles}
            onArticleChange={(id, mode) => setActive({ id, mode })}
            onSavedNote={onSavedNote}
            onEvaluated={active.id === targetId ? onEvaluated : undefined}
            onKept={onKept}
            onClose={close}
          />,
          document.querySelector(".workspace-app") || document.body,
        )}
    </>
  );
}
