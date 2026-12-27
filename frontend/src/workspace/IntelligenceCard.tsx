import { useEffect, useState } from "react";
import { ArrowUpRight, Bookmark, Check, ChevronDown, FilterX, Sparkles, Target } from "lucide-react";
import { message } from "./api";
import {
  normalizeUnifiedVerdict,
  SignalFeedbackBar,
  submitUnifiedFeedback,
  type EvaluateResponse,
  UNIFIED_VERDICT_LABELS,
} from "./EvaluationBadge";
import { LearningEvidence } from "./LearningEvidence";
import { SafeLink } from "./MarkdownView";
import { readingActionLabel, ReadingClaimSummary, TechnicalReadingAction } from "./TechnicalReading";
import { DiscoveryPaperActions } from "./DiscoveryPaperActions";
import { adapterLabels, discoveryDate, formatPublishedDate, publicationDateLabel, isPlaceholderTitle } from "./discoveryDisplay";
import { libraryTopicLabel, libraryTopicsTitle, readerLocation } from "./routes";
import type { DiscoveryCandidate, UnifiedFeedbackVerdict } from "./types";

const evidenceLabels: Record<string, string> = {
  primary: "一手证据",
  secondary: "深度解析",
};

export function IntelligenceCard({
  entry,
  timezone,
  showDomain,
  saving,
  busy,
  keptItemId,
  keptPageId,
  needsOriginal,
  onOriginalReady,
  onKeep,
  onReadingKept,
  onPaperKept,
  onOpenKnowledge,
  onOpenSignals,
  onDismissed,
  onFeedback,
}: {
  entry: DiscoveryCandidate;
  timezone: string;
  showDomain: boolean;
  saving: boolean;
  busy: boolean;
  keptItemId?: string | null;
  keptPageId?: string;
  needsOriginal: boolean;
  onOriginalReady?: () => void;
  onKeep: () => void;
  onReadingKept: (itemId: string, kind: "snapshot" | "paper") => void;
  onPaperKept: () => void;
  onOpenKnowledge?: (id: string) => void;
  onOpenSignals?: () => void;
  onDismissed?: (entry: DiscoveryCandidate, effect: string, tasteRevision?: number) => void;
  onFeedback?: (verdict: string, effect: string, tasteRevision?: number) => void;
}) {
  const brief = entry.brief;
  const title = brief?.title || entry.title;
  const language = brief?.language !== "source" ? brief?.language : undefined;

  const stage =
    entry.analysis?.stage ??
    (entry.view === "filtered" ? "filtered" : entry.view === "intelligence" ? "passed" : "unprocessed");
  const substage =
    entry.analysis?.substage ??
    (entry.view === "needs_excerpt"
      ? "needs_excerpt"
      : entry.view === "pending"
        ? "pending"
        : entry.view === "filtered"
          ? entry.model_uid
            ? "model_filtered"
            : "rule_filtered"
          : brief?.method === "model"
            ? "model"
            : "source");

  const whyYou = entry.analysis?.why_you || brief?.why_you || "";
  const depth = entry.analysis?.depth ?? brief?.depth ?? null;
  const evidenceLevel = entry.analysis?.evidence_level || brief?.evidence_level || "";
  const topicBranch = entry.analysis?.topic_branch || brief?.topic_branch || "";
  const signal = entry.signal;
  const published = formatPublishedDate(entry.published_at, timezone);
  const publishedLabel = publicationDateLabel(entry.adapter, entry.publication_date_source);
  const [evalState, setEvalState] = useState(entry.evaluation ?? null);
  const [readingClaim, setReadingClaim] = useState(entry.reading_claim ?? null);
  useEffect(() => setReadingClaim(entry.reading_claim ?? null), [entry.reading_claim]);
  const [paperDownloaded, setPaperDownloaded] = useState(Boolean(entry.paper?.downloaded));
  useEffect(() => setPaperDownloaded(Boolean(entry.paper?.downloaded)), [entry.id, entry.paper?.downloaded]);
  const hasLocalOriginal = entry.paper ? paperDownloaded : !needsOriginal;
  const [cardTitle, setCardTitle] = useState(title);
  useEffect(() => setCardTitle(title), [title]);
  const [excerpt, setExcerpt] = useState(entry.excerpt);
  useEffect(() => setExcerpt(entry.excerpt), [entry.excerpt]);
  const [verdict, setVerdict] = useState(entry.user_verdict ?? null);
  const [fbBusy, setFbBusy] = useState(false);
  const [localError, setLocalError] = useState("");

  useEffect(() => {
    setEvalState(entry.evaluation ?? null);
  }, [entry.evaluation, entry.id]);

  useEffect(() => {
    setVerdict(entry.user_verdict ?? null);
  }, [entry.user_verdict, entry.id]);

  const activeVerdict = normalizeUnifiedVerdict(verdict, evalState);
  const isMutedFeedback = activeVerdict === "known" || activeVerdict === "too_shallow";
  const isHighValue = activeVerdict === "high_value";

  const applyFeedback = (next: UnifiedFeedbackVerdict, res: EvaluateResponse) => {
    setVerdict(normalizeUnifiedVerdict(res.verdict, res.evaluation));
    setEvalState(res.evaluation ?? null);
    if (next === "irrelevant" && onDismissed) {
      onDismissed(entry, res.effect, res.taste_revision ?? undefined);
    } else if (onFeedback) {
      onFeedback(UNIFIED_VERDICT_LABELS[next], res.effect, res.taste_revision ?? undefined);
    }
  };

  const handleFeedback = async (next: UnifiedFeedbackVerdict) => {
    const claimId = readingClaim?.id ?? "";
    if (fbBusy || (next === activeVerdict && claimId === (evalState?.reading_claim_id ?? ""))) return;
    setFbBusy(true);
    setLocalError("");
    try {
      const res = await submitUnifiedFeedback("candidate", entry.id, next, undefined, undefined, claimId);
      applyFeedback(next, res);
    } catch (e) {
      setLocalError(message(e));
    } finally {
      setFbBusy(false);
    }
  };

  return (
    <article
      className={`v5-signal intelligence-article stage-${stage}${isMutedFeedback ? " is-muted-feedback" : ""}${isHighValue ? " is-high-value" : ""}`}
    >
      <header className="v5-signal-head">
        <h2 lang={language}>{cardTitle}</h2>
        <div className="v5-signal-score-wrap">
          {stage === "unprocessed" && (
            <span className="stage-badge pending">
              {substage === "needs_excerpt" ? "仅采集 · 待补原文摘录" : "仅采集 · 待 AI 筛选"}
            </span>
          )}
          {stage === "passed" && (
            <>
              <span className="stage-badge passed">
                <Sparkles size={11} aria-hidden="true" />
                {substage === "model" ? "AI 已提炼" : "规则匹配"}
              </span>
              {signal ? (
                signal.is_headline ? (
                  <span className="stage-badge headline v5-tabular">
                    已入今日简报 · {signal.tier} · {signal.score.toFixed(1)}分
                  </span>
                ) : !signal.dismissed ? (
                  <button
                    type="button"
                    className="stage-badge signal-link v5-tabular"
                    onClick={onOpenSignals}
                    title="在「AI 精选信号」视图中查看该信号簇"
                  >
                    ◎ 探索信号 · {signal.score.toFixed(1)}分
                  </button>
                ) : (
                  <span className="stage-badge raw">已标没用</span>
                )
              ) : (
                <span className="stage-badge raw">已通过 · 待聚簇</span>
              )}
            </>
          )}
          {stage === "filtered" && (
            <span className="stage-badge filtered">
              <FilterX size={11} aria-hidden="true" />
              {substage === "model_filtered" ? "AI 已过滤" : "规则降噪"}
            </span>
          )}
        </div>

        <div className="v5-signal-meta">
          {showDomain && <span>{entry.domain}</span>}
          {depth && <span className="v5-tabular">L{depth}</span>}
          {evidenceLevel && evidenceLabels[evidenceLevel] && <span>{evidenceLabels[evidenceLevel]}</span>}
          {topicBranch && <span>{topicBranch}</span>}
          <span>{adapterLabels[entry.adapter]}</span>
          {published && (
            <time className="v5-tabular" dateTime={published.iso} title={published.raw}>
              {publishedLabel} {published.label}
            </time>
          )}
          {published && entry.publication_date_source && (
            <SafeLink href={entry.publication_date_source} className="v5-signal-source">日期依据</SafeLink>
          )}
          <time className="v5-tabular" dateTime={entry.seen_at}>收录于 {entry.collected_day}</time>
          <SafeLink href={entry.url} className="v5-signal-source" title="打开来源原文">
            {entry.source_title} <ArrowUpRight size={12} aria-hidden="true" />
          </SafeLink>
        </div>
      </header>

      {stage === "unprocessed" && !readingClaim?.text && (
        <>
          {excerpt ? (
            <p className="v5-signal-body">{excerpt}</p>
          ) : (
            <p className="workspace-note">
              {substage === "needs_excerpt"
                ? "刚从知识源抓回标题与链接，待补齐正文短摘后再进入 AI 筛选。"
                : "已抓回短摘，等待 AI 筛选与提炼（每日定时或手动触发）。"}
            </p>
          )}
        </>
      )}

      {(readingClaim?.text || (stage === "passed" && brief)) && (
        <ReadingClaimSummary
          claim={readingClaim}
          fallback={
            brief?.core_claim
            || (brief?.summary && !brief.summary.endsWith("（待打开伴读取回原文）") ? brief.summary : excerpt || brief?.summary || "")
          }
          result={brief?.core_result}
          language={language}
        />
      )}
      {stage === "passed" && whyYou && (
        <div className="v5-signal-insights">
          <p className="v5-signal-fit"><Target size={14} aria-hidden="true" /> {whyYou}</p>
        </div>
      )}

      {stage === "filtered" && (
        <>
          <div className="intelligence-filter-box">
            <strong>过滤依据</strong>
            <span>{entry.reason || "未达到当前关注标准或规则阈值"}</span>
          </div>
          {excerpt && !readingClaim?.text && (
            <p className="v5-signal-body">{excerpt}</p>
          )}
        </>
      )}

      {entry.excerpt_processing?.error && !entry.excerpt && (
        <p className="workspace-note">
          补摘失败 · {entry.excerpt_processing.error}
          {entry.excerpt_processing.exhausted
            ? " · 已达重试上限"
            : entry.excerpt_processing.next_attempt_at
              ? ` · 下次尝试 ${discoveryDate(entry.excerpt_processing.next_attempt_at, timezone)}`
              : ""}
        </p>
      )}

      {stage === "passed" && brief && brief.key_points.length > 0 && (
        <div className="intelligence-highlights">
          <strong>来源要点</strong>
          <ul>{brief.key_points.map((point) => <li key={point}>{point}</li>)}</ul>
        </div>
      )}

      {entry.taste_revision != null && <details className="mica-source-basis">
        <summary>筛选画像 v{entry.taste_revision}</summary>
        {entry.taste_effect?.direction_reason && <p className="workspace-note">{entry.taste_effect.direction_reason}</p>}
        <LearningEvidence references={entry.taste_effect?.feedback_refs || []} />
      </details>}

      {localError && <p className="workspace-error" role="alert">{localError}</p>}

      <footer className="v5-signal-foot">
        <div className="v5-actions-left">
          <TechnicalReadingAction
            targetType="candidate"
            targetId={entry.id}
            label={readingActionLabel(readingClaim, hasLocalOriginal)}
            onEvaluated={applyFeedback}
            onClaimChanged={setReadingClaim}
            onOriginalReady={() => { if (entry.paper) setPaperDownloaded(true); onOriginalReady?.(); }}
            onSummaryChanged={(nextSummary, nextTitle) => {
              if (nextSummary) setExcerpt(nextSummary);
              if (nextTitle && !isPlaceholderTitle(nextTitle)) {
                setCardTitle(nextTitle);
              }
            }}
            onKept={onReadingKept}
          />
          {entry.paper ? (
            <DiscoveryPaperActions
              key={entry.paper.candidate_id}
              paper={paperDownloaded ? { ...entry.paper, downloaded: true } : entry.paper}
              title={entry.title}
              suggestedDomain={entry.domain}
              onDownloaded={() => setPaperDownloaded(true)}
              onSaved={onPaperKept}
              disabled={busy || fbBusy}
            />
          ) : keptItemId ? (
            keptPageId && onOpenKnowledge ? (
              <button
                type="button"
                className="v5-btn soft v5-kept-topic"
                title={libraryTopicsTitle(entry.kept_topics)}
                onClick={() => onOpenKnowledge(keptPageId)}
              >
                <Check size={14} aria-hidden="true" /> {libraryTopicLabel(entry.kept_topics)}
              </button>
            ) : (
              <a href={readerLocation("item", keptItemId)} className="v5-btn soft v5-kept-topic" title={libraryTopicsTitle(entry.kept_topics)}>
                <Check size={14} aria-hidden="true" /> {libraryTopicLabel(entry.kept_topics)}
              </a>
            )
          ) : (
            <button type="button" className="v5-btn" disabled={busy || fbBusy} onClick={onKeep}
              title={needsOriginal ? "点击将自动取回原文并收入智库" : undefined}>
              <Bookmark size={14} aria-hidden="true" />
              {saving
                ? needsOriginal ? "正在取回原文…" : "锚定入库中…"
                : stage === "filtered" ? "手动捞回并入库" : "收入智库"}
            </button>
          )}
        </div>

        <SignalFeedbackBar
          value={activeVerdict}
          busy={busy || fbBusy}
          onSelect={(next) => void handleFeedback(next)}
        />
      </footer>

      <details className="intelligence-basis">
        <summary><ChevronDown size={15} aria-hidden="true" /> 来源与处理记录</summary>
        <dl>
          {title !== entry.title && <div><dt>原标题</dt><dd>{entry.title}</dd></div>}
          {entry.published_at && (
            <div><dt>来源日期</dt><dd>{entry.published_at}</dd></div>
          )}
          <div><dt>收录时间</dt><dd>{discoveryDate(entry.seen_at, timezone)}</dd></div>
          {entry.screened_at && (
            <div><dt>筛选时间</dt><dd>{discoveryDate(entry.screened_at, timezone)}</dd></div>
          )}
          {entry.model_uid && <div><dt>筛选模型</dt><dd>{entry.model_uid}</dd></div>}
          {entry.reason && <div><dt>筛选记录</dt><dd>{entry.reason}</dd></div>}
          {entry.excerpt_processing && <div><dt>补摘尝试</dt><dd>{entry.excerpt_processing.attempts} 次</dd></div>}
        </dl>
      </details>
    </article>
  );
}
