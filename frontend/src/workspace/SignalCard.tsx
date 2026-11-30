import { useRef, useState } from "react";
import type { TouchEvent as ReactTouchEvent } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  Bookmark,
  Check,
  ChevronDown,
  ChevronUp,
  Trash2,
} from "lucide-react";
import { api, message } from "./api";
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
  onKept: (pageId?: string) => void;
  onDismissed?: (signal: SignalCluster, effect: string, tasteRevision?: number) => void;
  onFeedback: (verdict: string, effect: string, tasteRevision?: number) => void;
  onOpenKnowledge?: (pageId: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [bodyExpanded, setBodyExpanded] = useState(false);
  const [breakdownOpen, setBreakdownOpen] = useState(false);
  const [busy, setBusy] = useState<"" | "keep" | "fb">("");
  const [verdict, setVerdict] = useState(signal.user_verdict);
  const [keptItemId, setKeptItemId] = useState(signal.kept_item_id);
  const [keptPageId, setKeptPageId] = useState<string | undefined>(undefined);
  const [localError, setLocalError] = useState("");
  const [dragX, setDragX] = useState(0);
  const [dragging, setDragging] = useState(false);

  const touchRef = useRef<{
    startX: number;
    startY: number;
    locked: "x" | "y" | null;
  } | null>(null);

  const handleKeep = async () => {
    if (busy) return;
    setBusy("keep");
    setLocalError("");
    try {
      const res = await api<{ item: { id: string }; knowledge_page?: { id: string } }>(
        `/signals/${encodeURIComponent(signal.id)}/keep`,
        { method: "POST", body: JSON.stringify({ request_id: crypto.randomUUID() }) },
      );
      setKeptItemId(res.item.id);
      if (res.knowledge_page?.id) setKeptPageId(res.knowledge_page.id);
      onKept(res.knowledge_page?.id);
    } catch (e) {
      setLocalError(message(e));
    } finally {
      setBusy("");
    }
  };

  const handleFeedback = async (next: "useful" | "known" | "too_shallow" | "irrelevant") => {
    if (busy) return;
    setBusy("fb");
    setLocalError("");
    try {
      const res = await api<{ taste_revision: number; effect: string; dismissed?: boolean }>(
        `/signals/${encodeURIComponent(signal.id)}/feedback`,
        { method: "POST", body: JSON.stringify({ verdict: next }) },
      );
      setVerdict(next);
      if (next === "irrelevant" && onDismissed) {
        onDismissed(signal, res.effect, res.taste_revision);
      } else {
        onFeedback(next, res.effect, res.taste_revision);
      }
    } catch (e) {
      setLocalError(message(e));
    } finally {
      setBusy("");
    }
  };

  const onTouchStart = (e: ReactTouchEvent<HTMLDivElement>) => {
    if (busy || e.touches.length !== 1) return;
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
      setDragX(Math.max(-140, Math.min(140, dx)));
    }
  };

  const onTouchEnd = () => {
    const t = touchRef.current;
    touchRef.current = null;
    setDragging(false);
    if (!t || t.locked !== "x") {
      setDragX(0);
      return;
    }
    if (dragX >= SWIPE_THRESHOLD) {
      setDragX(0);
      void handleKeep();
    } else if (dragX <= -SWIPE_THRESHOLD) {
      setDragX(0);
      void handleFeedback("irrelevant");
    } else {
      setDragX(0);
    }
  };

  const isConflict = Boolean(signal.conflict_page_id);
  const sourceCount = new Set(signal.members.map((m) => m.source_id)).size;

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
              {dragX >= SWIPE_THRESHOLD ? "松手收入智库（L2）" : "右滑收入智库"}
            </div>
          ) : (
            <div className="v5-swipe-bg-drop" style={{ width: "100%", height: "100%", justifyContent: "flex-end" }}>
              {dragX <= -SWIPE_THRESHOLD ? "松手剔除低价值" : "左滑剔除"}
              <Trash2 size={18} />
            </div>
          )}
        </div>
      )}

      <article
        className={`v5-signal v5-swipe-card${isConflict ? " conflict" : ""}${dragging ? " dragging" : ""}`}
        style={dragX ? { transform: `translateX(${dragX}px)` } : undefined}
      >
        <div className="v5-signal-top">
          <div className="v5-signal-reasons">
            <span className={`v5-badge ${isConflict ? "warn" : "mica"}`}>
              {isConflict ? "⚡ " : "🎯 "}
              {signal.why_you}
            </span>
            {sourceCount > 1 && (
              <span className="v5-badge info">🔗 {sourceCount} 源印证</span>
            )}
            {signal.is_exploration && (
              <span className="v5-badge mica">🌱 探索槽</span>
            )}
            <span className="v5-badge neutral">
              {SIGNAL_TYPE_LABELS[signal.signal_type] || signal.signal_type} · {signal.domain}
            </span>
            {signal.evidence_level === "primary" && (
              <span className="v5-badge ok">一手证据</span>
            )}
            {signal.knowledge_delta === "counter_evidence" && (
              <span className="v5-badge warn">反例/纠偏</span>
            )}
            {signal.knowledge_delta === "data_update" && (
              <span className="v5-badge info">数据更新</span>
            )}
            {signal.topic_branch && (
              <span className="v5-badge mica" title={signal.topic_branch}>
                专题 · {signal.topic_branch.length > 18 ? `${signal.topic_branch.slice(0, 18)}…` : signal.topic_branch}
              </span>
            )}
          </div>
          <button
            type="button"
            className="v5-score-btn v5-tabular"
            onClick={() => setBreakdownOpen((v) => !v)}
            title="点击查看 5 因子价值打分拆解"
            aria-expanded={breakdownOpen}
          >
            价值分 {signal.score.toFixed(1)}
          </button>
        </div>

        {breakdownOpen && signal.score_breakdown && typeof signal.score_breakdown.quality === "number" && (
          <div className="v5-breakdown-strip v5-tabular">
            <span>客观含金量 <strong>{signal.score_breakdown.quality.toFixed(1)}</strong></span>
            <span>个人口味 <strong>{signal.score_breakdown.taste >= 0 ? "+" : ""}{signal.score_breakdown.taste.toFixed(1)}</strong></span>
            <span>智库关联 <strong>{signal.score_breakdown.vault >= 0 ? "+" : ""}{signal.score_breakdown.vault.toFixed(1)}</strong></span>
            <span>课题探针 <strong>+{signal.score_breakdown.anchor.toFixed(1)}</strong></span>
            <span>时效信源 <strong>{signal.score_breakdown.freshness >= 0 ? "+" : ""}{signal.score_breakdown.freshness.toFixed(1)}</strong></span>
            {Boolean(signal.score_breakdown.matched_concepts?.length) && (
              <span>偏好命中：<strong>{signal.score_breakdown.matched_concepts?.join("、")}</strong></span>
            )}
          </div>
        )}

        <h2>{signal.title}</h2>
        <p
          className={`v5-signal-body${bodyExpanded ? "" : " clamp"}`}
          onClick={() => setBodyExpanded((v) => !v)}
          title={bodyExpanded ? "点击收起正文" : "点击展开完整摘要"}
          style={{ cursor: "pointer" }}
        >
          {signal.summary}
        </p>

        {signal.metrics.length > 0 && (
          <div className="v5-metrics-strip v5-tabular">
            {signal.metrics.map((m) => (
              <span key={m} className="v5-metric-chip">{m}</span>
            ))}
          </div>
        )}

        {signal.conflict_summary && (
          <div className="v5-conflict-box">
            <strong>⚡ 与智库已有认知存在条件冲突</strong>
            <span>{signal.conflict_summary}</span>
          </div>
        )}

        {signal.members.length > 0 && (
          <div className="v5-sources-line">
            <span>来源：</span>
            {signal.members.map((m) => (
              <a key={m.candidate_id} href={m.url} target="_blank" rel="noreferrer" className="v5-src-tag">
                {m.source_title} <ArrowUpRight size={11} aria-hidden="true" />
              </a>
            ))}
          </div>
        )}

        {expanded && (
          <div className="v5-signal-evidence">
            <strong>一手原文摘录与出处：</strong>
            {signal.members.slice(0, 3).map((m) => (
              <div key={m.candidate_id} style={{ marginTop: 6 }}>
                <div>
                  <b>{m.source_title}</b> ·{" "}
                  <a href={m.url} target="_blank" rel="noreferrer" className="workspace-text">
                    查看原文 <ArrowUpRight size={12} />
                  </a>
                </div>
                <p style={{ margin: "2px 0 0", color: "var(--v5-muted)" }}>{m.excerpt}</p>
              </div>
            ))}
          </div>
        )}

        {localError && <p className="workspace-error" role="alert">{localError}</p>}

        <div className="v5-signal-foot">
          <div className="v5-actions-left">
            {keptItemId ? (
              <button
                type="button"
                className="v5-badge solid-mica"
                style={{ cursor: keptPageId && onOpenKnowledge ? "pointer" : "default" }}
                onClick={() => keptPageId && onOpenKnowledge?.(keptPageId)}
              >
                <Check size={13} aria-hidden="true" /> 已收入智库 (L2)
              </button>
            ) : (
              <button type="button" className="v5-btn primary" disabled={busy !== ""} onClick={handleKeep}>
                <Bookmark size={14} aria-hidden="true" />
                {busy === "keep" ? "正在锚定入库…" : "收入智库"}
              </button>
            )}
            {isConflict && signal.conflict_page_id && onOpenKnowledge && (
              <button type="button" className="v5-btn" onClick={() => onOpenKnowledge(signal.conflict_page_id!)}>
                对比冲突 <ArrowRight size={13} />
              </button>
            )}
            <button type="button" className="v5-btn" onClick={() => setExpanded((v) => !v)}>
              {expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
              {expanded ? "收起依据" : "原文依据"}
            </button>
          </div>

          <div className="v5-feedback-right">
            <button
              type="button"
              className={`v5-fb-btn${verdict === "known" ? " picked" : ""}`}
              disabled={busy !== ""}
              title="方向对但已知，自动提高该领域深度底线"
              onClick={() => handleFeedback("known")}
            >
              ✓ 已知
            </button>
            <button
              type="button"
              className={`v5-fb-btn${verdict === "too_shallow" ? " picked" : ""}`}
              disabled={busy !== ""}
              title="信息太浅，拉低此类来源权重"
              onClick={() => handleFeedback("too_shallow")}
            >
              ↓ 太浅
            </button>
            <button
              type="button"
              className="v5-fb-btn"
              style={{ color: "var(--v5-danger)" }}
              disabled={busy !== ""}
              title="低价值内容，剔除并降低此类权重"
              onClick={() => handleFeedback("irrelevant")}
            >
              <Trash2 size={13} aria-hidden="true" /> 剔除
            </button>
          </div>
        </div>
      </article>
    </div>
  );
}
