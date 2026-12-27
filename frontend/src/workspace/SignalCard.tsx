import { useEffect, useId, useRef, useState } from "react";
import type { TouchEvent as ReactTouchEvent } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  Bookmark,
  Check,
  ChevronDown,
  Trash2,
} from "lucide-react";
import { api, message } from "./api";
import {
  normalizeUnifiedVerdict,
  submitUnifiedFeedback,
  type EvaluateResponse,
  SignalFeedbackBar,
  UNIFIED_VERDICT_LABELS,
} from "./EvaluationBadge";
import { LearningEvidence } from "./LearningEvidence";
import { SafeLink } from "./MarkdownView";
import { CardVisualCover, hasCardVisualCover } from "./MetricCover";
import { hasReadingResult, readingActionLabel, ReadingClaimSummary, TechnicalReadingAction, readingClaimLabel } from "./TechnicalReading";
import { DiscoveryPaperActions } from "./DiscoveryPaperActions";
import { prepareCandidateOriginal } from "./ReadingOriginalPane";
import { KeepTopicsModal } from "./TopicTagsModal";
import { formatPublishedDate, formatShortDayChip, publicationDateLabel, isPlaceholderTitle } from "./discoveryDisplay";
import { libraryTopicLabel, libraryTopicsTitle, readerLocation } from "./routes";
import type { SignalCluster, UnifiedFeedbackVerdict } from "./types";

const SIGNAL_TYPE_LABELS: Record<string, string> = {
  breaking_change: "重大变更",
  benchmark: "实测对比",
  deep_dive: "深度复盘",
  contradiction: "认知冲突",
  trend: "前沿演进",
  routine: "常规动态",
};

const SWIPE_THRESHOLD = 84;

export function SignalCard({
  signal,
  onKept,
  onDismissed,
  onFeedback,
  onOpenKnowledge,
}: {
  signal: SignalCluster;
  onKept: (kind: "snapshot" | "paper") => void;
  onDismissed?: (signal: SignalCluster, effect: string, tasteRevision?: number) => void;
  onFeedback: (verdict: string, effect: string, tasteRevision?: number, rawVerdict?: UnifiedFeedbackVerdict | null, evaluation?: SignalCluster["evaluation"]) => void;
  onOpenKnowledge?: (pageId: string) => void;
}) {
  const [breakdownOpen, setBreakdownOpen] = useState(false);
  const [busy, setBusy] = useState<"" | "keep" | "fb">("");
  const [verdict, setVerdict] = useState(signal.user_verdict);
  const [evalState, setEvalState] = useState(signal.evaluation ?? null);
  const [readingClaim, setReadingClaim] = useState(signal.reading_claim ?? null);
  useEffect(() => setReadingClaim(signal.reading_claim ?? null), [signal.reading_claim]);
  const [summary, setSummary] = useState(signal.summary);
  useEffect(() => setSummary(signal.summary), [signal.summary]);
  const [cardTitle, setCardTitle] = useState(signal.title);
  useEffect(() => setCardTitle(signal.title), [signal.title]);
  const [kept, setKept] = useState<{ itemId: string; pageId?: string } | null>(null);
  const [pickingTopics, setPickingTopics] = useState(false);
  const [localError, setLocalError] = useState("");
  const [dragX, setDragX] = useState(0);
  const [dragging, setDragging] = useState(false);
  const breakdownId = useId();
  const paper = signal.paper;
  const primarySource = signal.members.find((member) => member.is_primary === 1) || signal.members[0];
  const paperSource = paper && signal.members.find((member) => member.candidate_id === paper.candidate_id);
  const keptItemId = signal.kept_item_id || kept?.itemId;
  const canSwipeKeep = !paper && !keptItemId;
  const [originalFetched, setOriginalFetched] = useState(false);
  useEffect(() => setOriginalFetched(false), [signal.id]);
  const hasReading = hasReadingResult(readingClaim);
  const hasLocalOriginal = paper ? Boolean(paper.downloaded || originalFetched) : (signal.original_ready !== false || originalFetched);
  const needsOriginal = canSwipeKeep && !hasLocalOriginal;

  useEffect(() => {
    setEvalState(signal.evaluation ?? null);
  }, [signal.evaluation, signal.id]);

  useEffect(() => {
    setVerdict(signal.user_verdict);
  }, [signal.user_verdict, signal.id]);

  const touchRef = useRef<{
    startX: number;
    startY: number;
    locked: "x" | "y" | null;
  } | null>(null);

  const openKeep = () => {
    if (busy || !canSwipeKeep) return;
    if (needsOriginal) {
      void fetchOriginal();
      return;
    }
    setPickingTopics(true);
  };

  const fetchOriginal = async () => {
    if (!primarySource) return;
    setBusy("keep");
    setLocalError("");
    try {
      await prepareCandidateOriginal(primarySource.candidate_id);
      setOriginalFetched(true);
      setPickingTopics(true);
    } catch (e) {
      setLocalError(`取回原文失败：${message(e)}。可点「取回原文」用浏览器获取后再入库。`);
    } finally {
      setBusy("");
    }
  };

  const handleKeep = async (topics: string[], domain: string) => {
    setBusy("keep");
    setLocalError("");
    try {
      const res = await api<{ item: { id: string }; knowledge_page?: { id: string } }>(
        `/signals/${encodeURIComponent(signal.id)}/keep`,
        { method: "POST", body: JSON.stringify({ topics, domain }) },
      );
      setKept({ itemId: res.item.id, pageId: res.knowledge_page?.id });
      setPickingTopics(false);
      onKept("snapshot");
    } finally {
      setBusy("");
    }
  };

  const activeVerdict = normalizeUnifiedVerdict(verdict, evalState);
  const isMutedFeedback = activeVerdict === "known" || activeVerdict === "too_shallow";
  const isHighValue = activeVerdict === "high_value";

  const applyFeedback = (next: UnifiedFeedbackVerdict, res: EvaluateResponse) => {
    const resolved = normalizeUnifiedVerdict(res.verdict, res.evaluation) ?? next;
    setVerdict(resolved);
    setEvalState(res.evaluation ?? null);
    if (next === "irrelevant" && onDismissed) {
      onDismissed(signal, res.effect, res.taste_revision ?? undefined);
    } else {
      onFeedback(UNIFIED_VERDICT_LABELS[next], res.effect, res.taste_revision ?? undefined, resolved, res.evaluation ?? null);
    }
  };

  const handleFeedback = async (next: UnifiedFeedbackVerdict) => {
    const claimId = readingClaim?.id ?? "";
    if (busy || (next === activeVerdict && claimId === (evalState?.reading_claim_id ?? ""))) return;
    const prevVerdict = verdict;
    setBusy("fb");
    setLocalError("");
    if (next !== "irrelevant") setVerdict(next);
    try {
      const res = await submitUnifiedFeedback("signal_cluster", signal.id, next, undefined, undefined, claimId);
      applyFeedback(next, res);
    } catch (e) {
      setVerdict(prevVerdict);
      setLocalError(message(e));
    } finally {
      setBusy("");
    }
  };

  const onTouchStart = (e: ReactTouchEvent<HTMLDivElement>) => {
    if (busy || e.touches.length !== 1) return;
    if (e.target instanceof Element && e.target.closest('a, button, [role="dialog"]')) return;
    touchRef.current = {
      startX: e.touches[0].clientX,
      startY: e.touches[0].clientY,
      locked: null,
    };
    setDragging(true);
  };

  const onTouchMove = (e: ReactTouchEvent<HTMLDivElement>) => {
    const t = touchRef.current;
    if (!t || e.touches.length !== 1) return;
    const dx = e.touches[0].clientX - t.startX;
    const dy = e.touches[0].clientY - t.startY;
    if (t.locked === null) {
      if (Math.abs(dx) > 14 && Math.abs(dx) > Math.abs(dy) * 1.35) {
        t.locked = "x";
      } else if (Math.abs(dy) > 12) {
        t.locked = "y";
      }
    }
    if (t.locked === "x") {
      setDragX(Math.max(-140, Math.min(canSwipeKeep ? 140 : 0, dx)));
    }
  };

  const onTouchEnd = () => {
    const t = touchRef.current;
    touchRef.current = null;
    setDragging(false);
    setDragX(0);
    if (t?.locked !== "x") return;
    if (dragX >= SWIPE_THRESHOLD) {
      openKeep();
    } else if (dragX <= -SWIPE_THRESHOLD) {
      void handleFeedback("irrelevant");
    }
  };

  const conflictId = signal.conflict_page_id;
  const breakdown = signal.score_breakdown;
  const hasBreakdown = typeof breakdown?.quality === "number";
  const collectedDay = signal.latest_seen_day && signal.is_today_new === false ? signal.latest_seen_day : null;
  const publicationMember = primarySource?.published_at
    ? primarySource
    : signal.members.find((member) => member.published_at);
  const published = formatPublishedDate(publicationMember?.published_at);
  const publishedLabel = publicationDateLabel(publicationMember?.adapter, publicationMember?.publication_date_source);

  return (
    <div
      className="v5-swipe-wrap"
      onTouchStart={onTouchStart}
      onTouchMove={onTouchMove}
      onTouchEnd={onTouchEnd}
      onTouchCancel={() => {
        touchRef.current = null;
        setDragging(false);
        setDragX(0);
      }}
    >
      {dragX !== 0 && (
        <div className="v5-swipe-bg" aria-hidden="true">
          {dragX > 0 ? (
            <div className="v5-swipe-bg-keep" style={{ width: "100%", height: "100%" }}>
              <Check size={18} />
              {dragX >= SWIPE_THRESHOLD ? "松手选择专题" : "右滑收入智库"}
            </div>
          ) : (
            <div className="v5-swipe-bg-drop" style={{ width: "100%", height: "100%", justifyContent: "flex-end" }}>
              {dragX <= -SWIPE_THRESHOLD ? "松手标记没用并移出" : "左滑没用"}
              <Trash2 size={18} />
            </div>
          )}
        </div>
      )}

      <article
        className={`v5-signal v5-swipe-card${conflictId ? " conflict" : ""}${isMutedFeedback ? " is-muted-feedback" : ""}${isHighValue ? " is-high-value" : ""}${dragging ? " dragging" : ""}`}
        style={dragX ? { transform: `translateX(${dragX}px)` } : undefined}
      >
        <header className="v5-signal-head">
          <h2>{cardTitle}</h2>
          <div className="v5-signal-score-wrap">
            {readingClaim && (
              <span
                className="v5-reading-status-badge"
                title={hasReading ? "已完成技术伴读" : "当前基于来源短摘，尚未完成伴读"}
              >
                {readingClaimLabel(readingClaim)}
              </span>
            )}
            {hasBreakdown ? (
              <button
                type="button"
                className="v5-score-btn v5-tabular"
                onClick={() => setBreakdownOpen((v) => !v)}
                aria-expanded={breakdownOpen}
                aria-controls={breakdownId}
                title="查看价值评分明细"
              >
                价值分 <strong>{signal.score.toFixed(1)}</strong> <ChevronDown size={13} aria-hidden="true" />
              </button>
            ) : (
              <span className="v5-score-pill v5-tabular">价值分 <strong>{signal.score.toFixed(1)}</strong></span>
            )}
          </div>
          <div className="v5-signal-meta">
            {paper && <span className="v5-signal-meta-accent">论文</span>}
            <span>{signal.domain}</span>
            <span>{SIGNAL_TYPE_LABELS[signal.signal_type] || signal.signal_type}</span>
            {signal.evidence_level === "primary" && !paper && <span>一手来源</span>}
            {signal.knowledge_delta === "counter_evidence" && <span>反例与纠偏</span>}
            {signal.knowledge_delta === "data_update" && <span>数据更新</span>}
            {signal.is_exploration && <span>跨界探索</span>}
            {signal.topic_branch && <span>{signal.topic_branch}</span>}
            {published && (
              <time className="v5-tabular" dateTime={published.iso} title={published.raw}>
                {publishedLabel} {published.label}
              </time>
            )}
            {published && publicationMember?.publication_date_source && (
              <SafeLink href={publicationMember.publication_date_source} className="v5-signal-source">日期依据</SafeLink>
            )}
            {collectedDay && <time dateTime={collectedDay}>收录于 {formatShortDayChip(collectedDay)}</time>}
            {signal.members.map((member) => (
              <SafeLink key={member.candidate_id} href={member.url} className="v5-signal-source" title="打开来源原文">
                {member.source_title} <ArrowUpRight size={12} aria-hidden="true" />
              </SafeLink>
            ))}
          </div>
        </header>

        {hasBreakdown && breakdown && (
          <div id={breakdownId} className="v5-breakdown-strip v5-tabular" hidden={!breakdownOpen}>
            {breakdown.taste_revision != null && <span>排序画像 <strong>v{breakdown.taste_revision}</strong></span>}
            <span>客观含金量 <strong>{breakdown.quality.toFixed(1)}</strong></span>
            <span>个人偏好 <strong>{breakdown.taste >= 0 ? "+" : ""}{breakdown.taste.toFixed(1)}</strong></span>
            <span>智库关联 <strong>{breakdown.vault >= 0 ? "+" : ""}{breakdown.vault.toFixed(1)}</strong></span>
            <span>课题探针 <strong>+{breakdown.anchor.toFixed(1)}</strong></span>
            <span>时效信源 <strong>{breakdown.freshness >= 0 ? "+" : ""}{breakdown.freshness.toFixed(1)}</strong></span>
            {!!breakdown.known_penalty && <span>已知内容 <strong>−{breakdown.known_penalty.toFixed(2)}</strong></span>}
            {Boolean(breakdown.matched_concepts?.length) && (
              <span>偏好命中 <strong>{breakdown.matched_concepts?.join("、")}</strong></span>
            )}
            <LearningEvidence references={breakdown.feedback_refs || []} />
          </div>
        )}

        {(() => {
          const metricText = signal.core_result || readingClaim?.text || summary;
          const hasCover = hasCardVisualCover(signal.cover_hash, cardTitle, metricText, signal.domain);
          return (
            <div className={`v5-signal-content${hasCover ? " has-cover" : ""}`}>
              <ReadingClaimSummary
                claim={readingClaim}
                fallback={signal.core_claim || summary}
                result={signal.core_result}
                whyYou={signal.why_you}
                hideBadge
              />
              {hasCover && (
                <CardVisualCover
                  coverHash={signal.cover_hash}
                  coverKind={signal.cover_kind}
                  title={cardTitle}
                  text={metricText}
                  domain={signal.domain}
                />
              )}
            </div>
          );
        })()}

        {signal.conflict_summary && (
          <div className="v5-conflict-box">
            <strong>与智库已有结论存在条件冲突</strong>
            <span>{signal.conflict_summary}</span>
          </div>
        )}

        {localError && <p className="workspace-error" role="alert">{localError}</p>}

        <footer className="v5-signal-foot">
          <div className="v5-actions-left">
            {primarySource && (
              <TechnicalReadingAction
                targetType="candidate"
                targetId={primarySource.candidate_id}
                label={readingActionLabel(readingClaim, hasLocalOriginal)}
                articles={signal.members.map((member) => ({
                  id: member.candidate_id,
                  title: member.title,
                }))}
                onEvaluated={applyFeedback}
                onClaimChanged={setReadingClaim}
                onOriginalReady={() => setOriginalFetched(true)}
                onSummaryChanged={(nextSummary, nextTitle) => {
                  if (nextSummary) setSummary(nextSummary);
                  if (nextTitle && !isPlaceholderTitle(nextTitle)) {
                    setCardTitle(nextTitle);
                  }
                }}
                onKept={(_itemId, kind) => onKept(kind)}
              />
            )}
            {paper ? (
              <DiscoveryPaperActions
                key={paper.candidate_id}
                paper={originalFetched ? { ...paper, downloaded: true } : paper}
                title={paperSource?.title || signal.title}
                suggestedDomain={signal.domain}
                disabled={Boolean(busy)}
                onDownloaded={() => setOriginalFetched(true)}
                onSaved={() => onKept("paper")}
              />
            ) : keptItemId ? (
              <a className="v5-btn soft v5-kept-topic" title={libraryTopicsTitle(signal.kept_topics)} href={kept?.pageId ? readerLocation("knowledge_page", kept.pageId) : readerLocation("item", keptItemId)}>
                <Check size={14} aria-hidden="true" /> {libraryTopicLabel(signal.kept_topics)}
              </a>
            ) : (
              <button type="button" className="v5-btn" disabled={busy !== ""} onClick={openKeep}
                title={needsOriginal ? "点击将自动取回原文并收入智库" : undefined}>
                <Bookmark size={14} aria-hidden="true" />
                {busy === "keep"
                  ? needsOriginal ? "正在取回原文…" : "正在锚定入库…"
                  : "收入智库"}
              </button>
            )}
            {conflictId && onOpenKnowledge && (
              <button type="button" className="v5-btn" onClick={() => onOpenKnowledge(conflictId)}>
                对比冲突 <ArrowRight size={13} aria-hidden="true" />
              </button>
            )}
          </div>

          <SignalFeedbackBar
            value={activeVerdict}
            busy={busy !== ""}
            onSelect={(next) => void handleFeedback(next)}
          />
        </footer>
      </article>
      {pickingTopics && (
        <KeepTopicsModal
          title={cardTitle}
          suggestedDomain={signal.domain}
          onClose={() => setPickingTopics(false)}
          onConfirm={handleKeep}
        />
      )}
    </div>
  );
}
