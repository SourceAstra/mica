import { useEffect, useId, useRef, useState } from "react";
import type { TouchEvent as ReactTouchEvent } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  Bookmark,
  Check,
  ChevronDown,
  Target,
  Trash2,
} from "lucide-react";
import { api, message } from "./api";
import {
  EvaluationBadge,
  evaluationToSignalVerdict,
  ratingMeta,
} from "./EvaluationBadge";
import type { EvaluateResponse } from "./EvaluationBadge";
import { TechnicalReadingAction } from "./TechnicalReading";
import { DiscoveryPaperActions } from "./DiscoveryPaperActions";
import { KeepTopicsModal } from "./TopicTagsModal";
import { formatPublishedDate, formatShortDayChip } from "./discoveryDisplay";
import { libraryLocation } from "./routes";
import type { SignalCluster } from "./types";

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
  onFeedback: (verdict: string, effect: string, tasteRevision?: number) => void;
  onOpenKnowledge?: (pageId: string) => void;
}) {
  const [breakdownOpen, setBreakdownOpen] = useState(false);
  const [busy, setBusy] = useState<"" | "keep" | "fb">("");
  const [verdict, setVerdict] = useState(signal.user_verdict);
  const [evalState, setEvalState] = useState(signal.evaluation ?? null);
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
    setPickingTopics(true);
  };

  const handleKeep = async (topics: string[]) => {
    setBusy("keep");
    setLocalError("");
    try {
      const res = await api<{ item: { id: string }; knowledge_page?: { id: string } }>(
        `/signals/${encodeURIComponent(signal.id)}/keep`,
        { method: "POST", body: JSON.stringify({ topics }) },
      );
      setKept({ itemId: res.item.id, pageId: res.knowledge_page?.id });
      setPickingTopics(false);
      onKept("snapshot");
    } finally {
      setBusy("");
    }
  };

  const handleFeedback = async (next: "useful" | "known" | "too_shallow" | "irrelevant") => {
    if (busy || next === verdict) return;
    setBusy("fb");
    setLocalError("");
    try {
      const res = await api<{
        taste_revision: number;
        effect: string;
        dismissed?: boolean;
        evaluation?: SignalCluster["evaluation"];
      }>(
        `/signals/${encodeURIComponent(signal.id)}/feedback`,
        { method: "POST", body: JSON.stringify({ verdict: next }) },
      );
      setVerdict(next);
      if (res.evaluation) {
        setEvalState(res.evaluation);
      }
      if (next === "irrelevant" && onDismissed) {
        onDismissed(signal, res.effect, res.taste_revision);
      } else {
        const fbLabel =
          next === "known" ? "已知" : next === "too_shallow" ? "太浅" : next === "useful" ? "一般价值" : next;
        onFeedback(fbLabel, res.effect, res.taste_revision);
      }
    } catch (e) {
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
  const rawPublishedAt =
    primarySource?.published_at ||
    signal.members.find((member) => member.published_at)?.published_at ||
    null;
  const published = formatPublishedDate(rawPublishedAt);

  const handleEvaluated = (res: EvaluateResponse) => {
    setEvalState(res.evaluation);
    setVerdict(evaluationToSignalVerdict(res.evaluation.rating, res.evaluation.reason));
    if (res.dismissed && onDismissed) {
      onDismissed(signal, res.effect, res.taste_revision ?? undefined);
    } else {
      onFeedback(
        ratingMeta(res.evaluation.rating).shortLabel,
        res.effect,
        res.taste_revision ?? undefined,
      );
    }
  };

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
              {dragX <= -SWIPE_THRESHOLD ? "松手剔除（无价值）" : "左滑剔除"}
              <Trash2 size={18} />
            </div>
          )}
        </div>
      )}

      <article
        className={`v5-signal v5-swipe-card${conflictId ? " conflict" : ""}${dragging ? " dragging" : ""}`}
        style={dragX ? { transform: `translateX(${dragX}px)` } : undefined}
      >
        <header className="v5-signal-head">
          <h2>{signal.title}</h2>
          <div className="v5-signal-score-wrap">
            <EvaluationBadge
              targetType={primarySource ? "candidate" : "signal_cluster"}
              targetId={primarySource?.candidate_id || signal.id}
              visibility="public_source"
              evaluation={evalState}
              size="sm"
              align="right"
              onEvaluated={handleEvaluated}
            />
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
              <time className="v5-tabular" dateTime={published.iso} title={`原文发表时间：${published.raw}`}>
                发表于 {published.label}
              </time>
            )}
            {collectedDay && <time dateTime={collectedDay}>收录于 {formatShortDayChip(collectedDay)}</time>}
            {signal.members.map((member) => (
              <a key={member.candidate_id} href={member.url} target="_blank" rel="noreferrer" className="v5-signal-source" title="打开来源原文">
                {member.source_title} <ArrowUpRight size={12} aria-hidden="true" />
              </a>
            ))}
          </div>
        </header>

        {hasBreakdown && breakdown && (
          <div id={breakdownId} className="v5-breakdown-strip v5-tabular" hidden={!breakdownOpen}>
            <span>客观含金量 <strong>{breakdown.quality.toFixed(1)}</strong></span>
            <span>个人偏好 <strong>{breakdown.taste >= 0 ? "+" : ""}{breakdown.taste.toFixed(1)}</strong></span>
            <span>智库关联 <strong>{breakdown.vault >= 0 ? "+" : ""}{breakdown.vault.toFixed(1)}</strong></span>
            <span>课题探针 <strong>+{breakdown.anchor.toFixed(1)}</strong></span>
            <span>时效信源 <strong>{breakdown.freshness >= 0 ? "+" : ""}{breakdown.freshness.toFixed(1)}</strong></span>
            {Boolean(breakdown.matched_concepts?.length) && (
              <span>偏好命中 <strong>{breakdown.matched_concepts?.join("、")}</strong></span>
            )}
          </div>
        )}

        <p className="v5-signal-body">{signal.core_claim || signal.summary}</p>
        {signal.core_result && signal.core_result !== (signal.core_claim || signal.summary) && <p className="technical-reading-card-result"><strong>核心结果</strong>{signal.core_result}</p>}

        {Boolean(signal.why_you) && (
          <div className="v5-signal-insights">
            {signal.why_you && (
              <p className="v5-signal-fit"><Target size={14} aria-hidden="true" /> {signal.why_you}</p>
            )}
          </div>
        )}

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
                articles={signal.members.map((member) => ({
                  id: member.candidate_id,
                  title: member.title,
                }))}
                onEvaluated={handleEvaluated}
              />
            )}
            {paper ? (
              <DiscoveryPaperActions
                key={paper.candidate_id}
                paper={paper}
                title={paperSource?.title || signal.title}
                suggestedTopic={signal.domain}
                disabled={Boolean(busy)}
                onSaved={() => onKept("paper")}
              />
            ) : keptItemId ? (
              <a className="v5-btn soft" href={kept?.pageId ? libraryLocation("knowledge", kept.pageId) : libraryLocation("materials", keptItemId)}>
                <Check size={14} aria-hidden="true" /> 已收入智库
              </a>
            ) : (
              <button type="button" className="v5-btn" disabled={busy !== ""} onClick={openKeep}>
                <Bookmark size={14} aria-hidden="true" />
                {busy === "keep" ? "正在锚定入库…" : "收入智库"}
              </button>
            )}
            {conflictId && onOpenKnowledge && (
              <button type="button" className="v5-btn" onClick={() => onOpenKnowledge(conflictId)}>
                对比冲突 <ArrowRight size={13} aria-hidden="true" />
              </button>
            )}
          </div>

          <div className="v5-feedback-right">
            <button
              type="button"
              className={`v5-fb-btn${verdict === "known" ? " picked" : ""}`}
              disabled={busy !== ""}
              aria-pressed={verdict === "known"}
              title="方向对但已知，自动提高该领域深度底线"
              onClick={() => handleFeedback("known")}
            >
              ✓ 已知
            </button>
            <button
              type="button"
              className={`v5-fb-btn${verdict === "too_shallow" ? " picked" : ""}`}
              disabled={busy !== ""}
              aria-pressed={verdict === "too_shallow"}
              title="方向相关，需要更深入的材料"
              onClick={() => handleFeedback("too_shallow")}
            >
              ↓ 太浅
            </button>
            <button
              type="button"
              className="v5-fb-btn danger"
              disabled={busy !== ""}
              title="移出这条推荐并记录反馈"
              onClick={() => handleFeedback("irrelevant")}
            >
              <Trash2 size={13} aria-hidden="true" /> 剔除
            </button>
          </div>
        </footer>
      </article>
      {pickingTopics && (
        <KeepTopicsModal
          title={signal.title}
          suggestedTopic={signal.domain}
          onClose={() => setPickingTopics(false)}
          onConfirm={handleKeep}
        />
      )}
    </div>
  );
}
