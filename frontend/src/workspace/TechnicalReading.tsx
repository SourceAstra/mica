import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import {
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
import { GeminiReading } from "./GeminiReading";
import type { ExternalReadingReport } from "./GeminiReading";
import { MarkdownView } from "./MarkdownView";
import { modelChoiceLabel } from "./modelPool";
import type { KnowledgeEntry, ReadingEvaluation, ReadingRating } from "./types";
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
  attachment: ReadingAttachment;
  source: null | { id: string; title: string; url: string; coverage: "full_text" | "excerpt" | "none" };
  passages: ReadingPassage[];
  report: ReadingReportView;
  external_revision: string | null;
  external_report: ExternalReadingReport | null;
  evaluation?: ReadingEvaluation | null;
  cluster_id?: string | null;
  kept_item_id?: string | null;
  source_id?: string | null;
};

export function ReadingEvaluationBar({
  targetType,
  targetId,
  visibility,
  evaluation,
  clusterId,
  keptItemId,
  sourceId,
  onEvaluated,
  onKept,
}: {
  targetType: TargetType;
  targetId: string;
  visibility: "public_source" | "local_only";
  evaluation: ReadingEvaluation | null;
  clusterId?: string | null;
  keptItemId?: string | null;
  sourceId?: string | null;
  onEvaluated: (ev: ReadingEvaluation, effect?: string) => void;
  onKept?: (itemId: string) => void;
}) {
  const [reason, setReason] = useState(evaluation?.reason || "");
  const [busy, setBusy] = useState(false);
  const [keepBusy, setKeepBusy] = useState(false);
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
      onEvaluated(res.evaluation, res.effect);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const handleReasonSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!currentRating) return;
    void handleRate(currentRating);
  };

  const handleKeep = async () => {
    if (keepBusy || effectiveKeptId || (!clusterId && !sourceId)) return;
    setKeepBusy(true);
    setError("");
    try {
      const path = clusterId
        ? `/signals/${encodeURIComponent(clusterId)}/keep`
        : `/sources/${encodeURIComponent(sourceId!)}/candidates/${encodeURIComponent(targetId)}/keep`;
      const payload = clusterId
        ? { request_id: crypto.randomUUID() }
        : { mode: "anchored", request_id: crypto.randomUUID() };
      const res = await api<{ item: { id: string } }>(path, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      setLocalKeptId(res.item.id);
      onKept?.(res.item.id);
    } catch (e) {
      setError(message(e));
    } finally {
      setKeepBusy(false);
    }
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

  return (
    <section className="tr-eval-bar" aria-label="伴读价值评价">
      <div className="tr-eval-head">
        <span className="tr-eval-title">这篇伴读对你有多大价值？</span>
        {visibility === "local_only" ? (
          <span className="tr-eval-privacy">{LOCAL_ONLY_EVAL_NOTE}</span>
        ) : (
          currentRating && (
            <span className="tr-eval-status">
              已评：{ratingMeta(currentRating).label}
            </span>
          )
        )}
      </div>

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
          placeholder="可选：补充评价理由，例如 实测详实 / 概念科普太浅"
          disabled={busy}
          aria-label="评价理由"
        />
        {reasonDirty && (
          <button type="submit" className="v5-btn soft" disabled={busy}>
            {busy ? "保存中…" : "保存理由"}
          </button>
        )}
      </form>

      {(effectMsg || showKeepAction || showNoValueHint || showVerifyAction) && (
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
            ) : (clusterId || sourceId) ? (
              <button
                type="button"
                className="v5-btn primary"
                disabled={keepBusy}
                onClick={() => void handleKeep()}
              >
                <BookmarkPlus size={14} aria-hidden="true" />
                {keepBusy ? "正在收入智库…" : "一键收入智库（L2）"}
              </button>
            ) : null
          )}
          {showNoValueHint && (
            <span className="tr-eval-hint">已标记无价值并移出今日推荐流</span>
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
        </div>
      )}

      {error && <p className="workspace-error" role="alert" style={{ margin: 0 }}>{error}</p>}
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
};

type ReadingMode = "choose" | "gemini" | "internal";

function needsDownload(ws: ReadingWorkspaceResponse | null) {
  return Boolean(ws?.attachment.has_attachment && !ws.attachment.downloaded);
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

function DownloadGate({ ws, onReload }: { ws: ReadingWorkspaceResponse; onReload: () => Promise<void> }) {
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState("");

  async function download() {
    if (downloading) return;
    setDownloading(true);
    setError("");
    try {
      await api(`/discovery/papers/${encodeURIComponent(ws.target_id)}/pdf`, {
        method: "POST", body: "{}", timeoutMs: 90000,
      });
      await onReload();
    } catch (e) {
      setError(message(e));
    } finally {
      setDownloading(false);
    }
  }

  return (
    <section className="tr-gate" aria-label="下载 PDF 原件">
      <h3>先下载 PDF 原件</h3>
      <p>原件就绪后，可在 Chrome 打开或下载到设备，再选择伴读方式。</p>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      <button type="button" className="v5-btn primary" disabled={downloading} onClick={() => void download()}>
        <Download size={15} aria-hidden="true" /> {downloading ? "正在下载原件…" : "下载 PDF 原件"}
      </button>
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

  const saved = savedMode(ws);
  if (saved) return (
    <button type="button" className="v5-btn primary" onClick={() => onChoose(saved)}>
      {saved === "internal" ? <Cpu size={15} aria-hidden="true" /> : <PanelRight size={15} aria-hidden="true" />}
      {saved === "internal" ? "查看伴读报告" : "查看 Gemini 伴读"}
    </button>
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
  onSavedNote,
  onClose,
}: {
  targetType: TargetType;
  targetId: string;
  initialModelUid?: string;
  initialMode?: ReadingMode;
  onSavedNote?: () => void;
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
  const [leftMode, setLeftMode] = useState<"pdf" | "text">("text");
  const [mobileTab, setMobileTab] = useState<"ai" | "source">("ai");
  const [activePassageId, setActivePassageId] = useState("");

  const [chatInput, setChatInput] = useState("");
  const [savedNotes, setSavedNotes] = useState({ gemini: false, internal: false });
  const [noteBusy, setNoteBusy] = useState(false);
  const [evalSkipped, setEvalSkipped] = useState(false);
  const [pendingExitAction, setPendingExitAction] = useState<"close" | "back" | null>(null);
  const [exitEvalBusy, setExitEvalBusy] = useState(false);

  // 伴读对话与智库 DocumentReaderDock 共享同一内核（流式追问/历史/模型池/预设）。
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
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") {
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
    if (next.attachment.pdf_url) {
      setLeftMode((cur) => (cur === "text" ? "pdf" : cur));
    } else {
      setLeftMode("text");
    }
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

  const loadInitial = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const workspaceRes = await api<ReadingWorkspaceResponse>(`${base}/workspace${initialMode === "internal" ? "?opened=1" : ""}`);
      applyWorkspace(workspaceRes);
      if (autoOpenRef.current) {
        autoOpenRef.current = false;
        const saved = savedMode(workspaceRes);
        if (saved) chooseMode(saved, workspaceRes);
      }
    } catch (e) {
      setError(message(e));
    } finally {
      setLoading(false);
    }
  }, [applyWorkspace, base, initialMode]);

  useEffect(() => {
    void loadInitial();
  }, [loadInitial]);

  function chooseMode(next: "gemini" | "internal", current: ReadingWorkspaceResponse | null = ws) {
    setMode(next);
    setError("");
    setNotice("");
    setMobileTab("ai");
    if (next === "internal" && targetType === "candidate" && current?.report.status === "ready") {
      void api<ReadingWorkspaceResponse>(`${base}/workspace?opened=1`).catch(() => {});
    }
  }

  async function startReadingStream(force: boolean, excerptOnly = false) {
    if (mode !== "internal" || !ws || !modelUid || reportAbortRef.current) return;
      const controller = new AbortController();
      reportAbortRef.current = controller;
      setStreaming(true);
      setError("");
      setNotice("");
      setMarkdown("");
      setReportCreatedAt("");
      setSavedNotes((current) => ({ ...current, internal: false }));
      let buf = "";
      try {
        if (excerptOnly) {
          const next = await api<ReadingWorkspaceResponse>(`${base}/prepare`, {
            method: "POST", signal: controller.signal, body: JSON.stringify({ mode: "excerpt_only" }),
          });
          applyWorkspace(next);
        }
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

  const saveReportAsNote = async (kind: "gemini" | "internal") => {
    const content = kind === "gemini" ? ws?.external_report?.markdown : markdown;
    if (!ws || !content?.trim() || noteBusy || savedNotes[kind]) return;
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
          title: `${kind === "gemini" ? "Gemini 伴读" : "AI 伴读"} · ${ws.title.slice(0, 60)}`,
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
      setSavedNotes((current) => ({ ...current, [kind]: true }));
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

  // 下载闸门只拦从未伴读过的 PDF；已有结果（哪怕基于摘要）直接打开。
  const gate = needsDownload(ws) && !savedMode(ws);
  const showInternal = mode === "internal" && !gate && !loading;
  const showGemini = mode === "gemini" && !gate && !loading;
  const showSplit = Boolean(ws && (showInternal || showGemini));
  const sourceUrl = originalLink(ws);
  const badge = coverageLabel(ws);
  const normalizedVisibility: "public_source" | "local_only" =
    ws?.visibility === "local_only" ? "local_only" : "public_source";
  const hasReport = (!streaming && Boolean(markdown)) || Boolean(ws?.external_report);
  const needsEvalPrompt = hasReport && ws?.evaluation == null && !evalSkipped;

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
    if (needsEvalPrompt) {
      setPendingExitAction("close");
      return;
    }
    onClose();
  }, [needsEvalPrompt, onClose]);

  requestCloseRef.current = requestClose;

  const back = useCallback(() => {
    if (mode === "choose" || gate) {
      requestClose();
      return;
    }
    if (needsEvalPrompt) {
      setPendingExitAction("back");
      return;
    }
    performBack();
  }, [gate, mode, needsEvalPrompt, performBack, requestClose]);

  const handleExitQuickEvaluate = async (rating: ReadingRating) => {
    if (exitEvalBusy) return;
    setExitEvalBusy(true);
    setError("");
    try {
      const res = await submitReadingEvaluation(targetType, targetId, rating);
      setWs((cur) => cur && { ...cur, evaluation: res.evaluation });
      setPendingExitAction(null);
      setNotice(
        normalizedVisibility === "local_only"
          ? `${res.effect ? `${res.effect} · ` : ""}${LOCAL_ONLY_EVAL_NOTE}`
          : res.effect || "已记录评价",
      );
    } catch (e) {
      setError(message(e));
    } finally {
      setExitEvalBusy(false);
    }
  };

  const handleSkipExit = () => {
    const action = pendingExitAction;
    setEvalSkipped(true);
    setPendingExitAction(null);
    if (action === "back") {
      performBack();
    } else {
      onClose();
    }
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
          onSaveNote={() => void saveReportAsNote("gemini")}
          savingNote={noteBusy}
          savedNote={savedNotes.gemini}
          evaluationSlot={
            ws.external_report ? (
              <ReadingEvaluationBar
                targetType={targetType}
                targetId={targetId}
                visibility={normalizedVisibility}
                evaluation={ws.evaluation ?? null}
                clusterId={ws.cluster_id}
                keptItemId={ws.kept_item_id}
                sourceId={ws.source_id || ws.source?.id}
                onEvaluated={(ev) => {
                  setWs((current) => current && { ...current, evaluation: ev });
                  setPendingExitAction(null);
                }}
                onKept={(itemId) => {
                  setWs((current) => current && { ...current, kept_item_id: itemId });
                }}
              />
            ) : null
          }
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
              <h2 title={ws?.title || ""}>{ws?.title || "AI 伴读"}</h2>
              <div className="tr-title-meta">
                <span className={`v5-badge ${badge.tone}`}>{badge.text}</span>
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
                {ws.attachment.pdf_url && (
                  <div className="tr-seg" role="group" aria-label="原文视图切换">
                    <button
                      type="button"
                      className={leftMode === "pdf" ? "active" : ""}
                      onClick={() => setLeftMode("pdf")}
                    >
                      PDF 原件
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
                {models.length > 0 && (
                  <label className="tr-model-select" title="选择伴读大模型">
                    <Cpu size={13} aria-hidden="true" />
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
                )}

                {markdown && !streaming && <button type="button" className="v5-btn" disabled={!modelUid}
                  onClick={() => void startReadingStream(true)} title="使用当前内置模型重新生成伴读">
                  <RefreshCw size={13} aria-hidden="true" /> <span>重新伴读</span>
                </button>}

                <button
                  type="button"
                  className="v5-btn soft"
                  disabled={!ws.prepared || !markdown.trim() || streaming || noteBusy || savedNotes.internal}
                  onClick={() => void saveReportAsNote("internal")}
                >
                  {savedNotes.internal ? <Check size={13} aria-hidden="true" /> : <BookmarkPlus size={13} aria-hidden="true" />}
                  <span>{savedNotes.internal ? "已存笔记" : "存为笔记"}</span>
                </button>
              </>
            )}

            <button type="button" className="tr-icon-btn" onClick={requestClose} aria-label="关闭工作台" title="关闭 (Esc)">
              <X size={17} aria-hidden="true" />
            </button>
          </div>
        </header>

        {pendingExitAction && ws && (
          <div className="tr-eval-close-banner" role="region" aria-label="离开前价值评价提醒">
            <span className="tr-eval-close-text">
              离开前给这篇伴读打个价值分？将用于优化后续推荐
            </span>
            <div className="tr-eval-close-actions">
              {RATING_OPTIONS.map((opt) => (
                <button
                  key={opt.rating}
                  type="button"
                  className={`tr-eval-btn ${opt.tone}`}
                  disabled={exitEvalBusy}
                  onClick={() => void handleExitQuickEvaluate(opt.rating)}
                >
                  {opt.label}
                </button>
              ))}
              <button
                type="button"
                className="v5-btn"
                disabled={exitEvalBusy}
                onClick={handleSkipExit}
              >
                {pendingExitAction === "back" ? "跳过并返回" : "跳过并关闭"}
              </button>
              <button
                type="button"
                className="tr-icon-btn tr-eval-close-dismiss"
                disabled={exitEvalBusy}
                onClick={() => setPendingExitAction(null)}
                aria-label="继续查看伴读"
                title="继续查看伴读"
              >
                <X size={14} aria-hidden="true" />
              </button>
            </div>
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
              {ws.attachment.pdf_url ? "PDF / 原文" : "查看原文"}
            </button>
          </div>
        )}

        {gate && ws ? (
          <div className="tr-center-state">
            <DownloadGate ws={ws} onReload={loadInitial} />
          </div>
        ) : !ws || loading || mode === "choose" ? (
          <div className="tr-center-state">
            <ReadingEntry ws={ws} loading={loading} error={error} onReload={loadInitial} onChoose={chooseMode} />
          </div>
        ) : (
          <div className={`tr-body ${layoutMode} mobile-${mobileTab}`}>
            {layoutMode === "split" && (
              <section className="tr-pane tr-source-pane" aria-label="原文对照">
                <div className="tr-pane-subbar">
                  <span className="tr-pane-label">
                    {leftMode === "pdf" && ws.attachment.pdf_url ? "PDF 原件预览" : `原文分段对照（${ws.passages.length} 段）`}
                  </span>
                  <div className="tr-pane-subactions">
                    {ws.attachment.download_url && (
                      <a className="tr-sublink" href={ws.attachment.download_url} download>
                        <Download size={13} aria-hidden="true" /> 下载原件
                      </a>
                    )}
                  </div>
                </div>

                {leftMode === "pdf" && ws.attachment.pdf_url ? (
                  <iframe className="tr-pdf-frame" src={ws.attachment.pdf_url} title={ws.title} />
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
                        <button type="button" className="v5-btn" disabled={!modelUid || chatStreaming} onClick={() => void startReadingStream(false, true)}>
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

                {!streaming && Boolean(markdown) && ws && (
                  <ReadingEvaluationBar
                    targetType={targetType}
                    targetId={targetId}
                    visibility={normalizedVisibility}
                    evaluation={ws.evaluation ?? null}
                    clusterId={ws.cluster_id}
                    keptItemId={ws.kept_item_id}
                    sourceId={ws.source_id || ws.source?.id}
                    onEvaluated={(ev) => {
                      setWs((current) => current && { ...current, evaluation: ev });
                      setPendingExitAction(null);
                    }}
                    onKept={(itemId) => {
                      setWs((current) => current && { ...current, kept_item_id: itemId });
                    }}
                  />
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

export function TechnicalReadingReport({ targetType, targetId, modelUid, onSavedNote }: Target) {
  const [ws, setWs] = useState<ReadingWorkspaceResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [modalMode, setModalMode] = useState<"gemini" | "internal" | null>(null);
  const base = `/reader/${encodeURIComponent(targetType)}/${encodeURIComponent(targetId)}`;

  const loadWorkspace = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setWs(await api<ReadingWorkspaceResponse>(`${base}/workspace`));
    } catch (e) {
      setError(message(e));
    } finally {
      setLoading(false);
    }
  }, [base]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace]);

  const close = useCallback(() => {
    setModalMode(null);
    void loadWorkspace();
  }, [loadWorkspace]);

  return (
    <div className="tr-dock-entry">
      <ReadingEntry ws={ws} loading={loading} error={error} onReload={loadWorkspace} onChoose={setModalMode} />
      {modalMode &&
        createPortal(
          <TechnicalReadingWorkbench
            targetType={targetType}
            targetId={targetId}
            initialMode={modalMode}
            initialModelUid={modelUid}
            onSavedNote={onSavedNote}
            onClose={close}
          />,
          document.querySelector(".workspace-app") || document.body,
        )}
    </div>
  );
}

export function TechnicalReadingAction({ targetType, targetId, modelUid, onSavedNote }: Target) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  return (
    <>
      <button type="button" className="v5-btn soft" onClick={() => setOpen(true)}>
        <BookOpen size={14} aria-hidden="true" /> AI 伴读
      </button>
      {open &&
        createPortal(
          <TechnicalReadingWorkbench
            targetType={targetType}
            targetId={targetId}
            initialModelUid={modelUid}
            onSavedNote={onSavedNote}
            onClose={close}
          />,
          document.querySelector(".workspace-app") || document.body,
        )}
    </>
  );
}
