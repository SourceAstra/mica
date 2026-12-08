import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, message } from "./api";
import type { EvaluationSummary, ReadingEvaluation, UnifiedFeedbackVerdict } from "./types";

export type EvaluationTargetType = "candidate" | "signal_cluster" | "item" | "knowledge_page";

export type EvaluateResponse = {
  verdict?: string | null;
  evaluation: ReadingEvaluation | null;
  taste_revision: number | null;
  effect: string;
  dismissed?: boolean;
};

export const UNIFIED_VERDICT_LABELS: Record<UnifiedFeedbackVerdict, string> = {
  high_value: "高价值",
  useful: "有用",
  too_shallow: "太浅",
  known: "已知",
  irrelevant: "没用",
};

export const UNRATED_ICON = "🏷️";
export const LOCAL_ONLY_EVAL_NOTE = "私有资料评价仅用于本机智库分级，不外发概念";

export function UnratedFilter({ active, onChange }: { active: boolean; onChange: (active: boolean) => void }) {
  return (
    <button type="button" className={`v5-chip${active ? " active" : ""}`} aria-pressed={active} onClick={() => onChange(!active)}>
      优先未评价
    </button>
  );
}

export function normalizeUnifiedVerdict(
  verdict?: string | null,
  evaluation?: EvaluationSummary | null,
): UnifiedFeedbackVerdict | null {
  verdict ||= evaluation?.verdict;
  if (verdict === "high_value") return "high_value";
  if (verdict === "useful" || verdict === "medium_value") {
    const cleanReason = (evaluation?.reason || "").trim();
    if (verdict === "medium_value" && cleanReason === "已知") return "known";
    if (verdict === "medium_value" && cleanReason === "太浅") return "too_shallow";
    return "useful";
  }
  if (verdict === "known") return "known";
  if (verdict === "too_shallow") return "too_shallow";
  if (verdict === "irrelevant" || verdict === "no_value") return "irrelevant";
  if (!evaluation) return null;
  const cleanReason = (evaluation.reason || "").trim();
  if (evaluation.rating === "high_value") return "high_value";
  if (evaluation.rating === "no_value") return "irrelevant";
  if (cleanReason === "已知") return "known";
  if (cleanReason === "太浅") return "too_shallow";
  return "useful";
}

export function badgeLabelForEvaluation(current: EvaluationSummary | null): {
  icon: string;
  text: string;
  tone: "high" | "medium" | "low" | "unrated";
  title: string;
} {
  if (!current) {
    return { icon: UNRATED_ICON, text: "未评估", tone: "unrated", title: "点击评估内容价值" };
  }
  const verdict = normalizeUnifiedVerdict(null, current) ?? "useful";
  const meta = EVALUATION_OPTIONS.find((item) => item.verdict === verdict)!;
  const reason = (current.reason || "").trim();
  return {
    icon: meta.icon, text: meta.label, tone: meta.tone,
    title: reason && reason !== meta.label ? `${meta.label} · ${reason}（点击修改）` : `${meta.label}（点击修改）`,
  };
}

export const EVALUATION_OPTIONS: ReadonlyArray<{
  verdict: UnifiedFeedbackVerdict;
  label: string;
  icon: string;
  tone: "high" | "medium" | "low";
  title: string;
}> = [
  { verdict: "high_value", label: UNIFIED_VERDICT_LABELS.high_value, icon: "🔥", tone: "high", title: "强化相关概念与信源" },
  { verdict: "useful", label: UNIFIED_VERDICT_LABELS.useful, icon: "👍", tone: "medium", title: "温和强化相关概念与方向" },
  { verdict: "too_shallow", label: UNIFIED_VERDICT_LABELS.too_shallow, icon: "🥱", tone: "medium", title: "提高相关方向的深度权重" },
  { verdict: "known", label: UNIFIED_VERDICT_LABELS.known, icon: "🧠", tone: "medium", title: "少推荐这篇文章及没有新增证据的重复内容" },
  { verdict: "irrelevant", label: UNIFIED_VERDICT_LABELS.irrelevant, icon: "👎", tone: "low", title: "移出当前卡片并记录相关负向反馈" },
];

export function SignalFeedbackBar({
  value,
  busy = false,
  onSelect,
}: {
  value: UnifiedFeedbackVerdict | null;
  busy?: boolean;
  onSelect: (next: UnifiedFeedbackVerdict) => void;
}) {
  const irrelevantOption = EVALUATION_OPTIONS.find((item) => item.verdict === "irrelevant")!;
  return (
    <div className="v5-feedback-right">
      <div className="v5-fb-group" role="group" aria-label="内容价值与深度反馈">
        {EVALUATION_OPTIONS.filter((item) => item.verdict !== "irrelevant").map((item) => {
          const active = value === item.verdict;
          return (
            <button
              key={item.verdict}
              type="button"
              className={`v5-fb-seg${item.verdict === "high_value" ? " high" : ""}${active ? " picked" : ""}`}
              disabled={busy}
              aria-pressed={active}
              title={item.title}
              onClick={() => onSelect(item.verdict)}
            >
              <span className="ev-icon" aria-hidden="true">{item.icon}</span>
              <span>{item.label}</span>
            </button>
          );
        })}
      </div>
      <button
        type="button"
        className="v5-fb-btn danger"
        disabled={busy}
        aria-pressed={value === "irrelevant"}
        title={irrelevantOption.title}
        onClick={() => onSelect("irrelevant")}
      >
        <span className="ev-icon" aria-hidden="true">{irrelevantOption.icon}</span>
        <span>{irrelevantOption.label}</span>
      </button>
    </div>
  );
}

export async function submitUnifiedFeedback(
  targetType: EvaluationTargetType,
  targetId: string,
  verdict: UnifiedFeedbackVerdict,
  reason?: string,
  reasonCode?: string,
  readingClaimId?: string,
): Promise<EvaluateResponse> {
  return api<EvaluateResponse>(
    `/reader/${encodeURIComponent(targetType)}/${encodeURIComponent(targetId)}/evaluate`,
    { method: "POST", body: JSON.stringify({ verdict, reason: reason?.trim() || "", reason_code: reasonCode, reading_claim_id: readingClaimId }) },
  );
}

export function EvaluationBadge({
  targetType,
  targetId,
  visibility = "public_source",
  evaluation = null,
  size = "sm",
  align = "right",
  onEvaluated,
}: {
  targetType: EvaluationTargetType;
  targetId: string;
  visibility?: "public_source" | "local_only";
  evaluation?: EvaluationSummary | null;
  size?: "sm" | "md";
  align?: "left" | "right";
  onEvaluated?: (res: EvaluateResponse) => void;
}) {
  const [current, setCurrent] = useState<EvaluationSummary | null>(evaluation ?? null);
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState(evaluation?.reason || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [popoverPos, setPopoverPos] = useState<{ top: number; left: number; width: number } | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setCurrent(evaluation ?? null);
    setReason(evaluation?.reason || "");
  }, [evaluation, targetId, targetType]);

  const updatePosition = useCallback(() => {
    const btn = btnRef.current;
    if (!btn) return;
    const rect = btn.getBoundingClientRect();
    if (rect.bottom < 0 || rect.top > window.innerHeight || rect.right < 0 || rect.left > window.innerWidth) {
      setOpen(false);
      return;
    }
    const width = Math.min(296, Math.max(220, window.innerWidth - 16));
    const popHeight = popoverRef.current?.offsetHeight || (visibility === "local_only" ? 176 : 144);
    const rawLeft = align === "right" ? rect.right - width : rect.left;
    const left = Math.max(8, Math.min(rawLeft, window.innerWidth - width - 8));
    const spaceBelow = window.innerHeight - rect.bottom - 8;
    const spaceAbove = rect.top - 8;
    const top =
      spaceBelow >= popHeight + 6 || spaceBelow >= spaceAbove
        ? Math.min(rect.bottom + 6, window.innerHeight - popHeight - 8)
        : Math.max(8, rect.top - 6 - popHeight);
    setPopoverPos({ top, left, width });
  }, [align, visibility]);

  useLayoutEffect(() => {
    if (!open) {
      setPopoverPos(null);
      return;
    }
    updatePosition();
  }, [open, updatePosition, error, current?.verdict, current?.rating, reason]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      const target = e.target;
      if (!(target instanceof Node)) return;
      if (wrapRef.current?.contains(target) || popoverRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    const onReposition = () => updatePosition();
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", onReposition);
    window.addEventListener("scroll", onReposition, true);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("resize", onReposition);
      window.removeEventListener("scroll", onReposition, true);
    };
  }, [open, updatePosition]);

  const verdict = normalizeUnifiedVerdict(null, current);

  const handleSelect = async (next: UnifiedFeedbackVerdict) => {
    if (busy || !targetId) return;
    setBusy(true);
    setError("");
    try {
      const res = await submitUnifiedFeedback(targetType, targetId, next, reason);
      setCurrent(res.evaluation);
      setReason(res.evaluation?.reason || "");
      onEvaluated?.(res);
      setOpen(false);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const badge = badgeLabelForEvaluation(current);
  const portalTarget =
    typeof document !== "undefined"
      ? wrapRef.current?.closest(".workspace-app") || document.querySelector(".workspace-app") || document.body
      : null;

  return (
    <div
      className={`ev-badge-wrap ${size}`}
      ref={wrapRef}
      onClick={(e) => e.stopPropagation()}
      onMouseDown={(e) => e.stopPropagation()}
      onTouchStart={(e) => e.stopPropagation()}
    >
      <button
        ref={btnRef}
        type="button"
        className={`ev-badge ${size} ${badge.tone}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        title={badge.title}
        onClick={(e) => {
          e.stopPropagation();
          setError("");
          setOpen((v) => !v);
        }}
      >
        <span className="ev-icon" aria-hidden="true">
          {badge.icon}
        </span>
        <span>{badge.text}</span>
      </button>

      {open &&
        portalTarget &&
        createPortal(
          <div
            ref={popoverRef}
            className="ev-popover"
            role="dialog"
            aria-label="内容价值定级"
            style={{
              top: popoverPos ? `${popoverPos.top}px` : "-9999px",
              left: popoverPos ? `${popoverPos.left}px` : "-9999px",
              width: popoverPos ? `${popoverPos.width}px` : undefined,
            }}
            onClick={(e) => e.stopPropagation()}
            onMouseDown={(e) => e.stopPropagation()}
            onTouchStart={(e) => e.stopPropagation()}
          >
            <div className="ev-popover-options">
              {EVALUATION_OPTIONS.map((opt) => (
                <button
                  key={opt.verdict}
                  type="button"
                  className={`ev-opt ${opt.tone}${verdict === opt.verdict ? " active" : ""}`}
                  aria-pressed={verdict === opt.verdict}
                  disabled={busy}
                  onClick={() => {
                    // 再次点同一选项不重复提交，只收起弹层。
                    if (opt.verdict === verdict) {
                      setOpen(false);
                      return;
                    }
                    void handleSelect(opt.verdict);
                  }}
                >
                  <span className="ev-icon" aria-hidden="true">
                    {opt.icon}
                  </span>
                  <span>{opt.label}</span>
                </button>
              ))}
            </div>
            <form
              className="ev-popover-reason"
              onSubmit={(e) => {
                e.preventDefault();
                if (verdict) void handleSelect(verdict);
              }}
            >
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="可选：简短理由（如 实测详实）"
                disabled={busy}
                aria-label="评价理由"
              />
              {current?.rating && reason.trim() !== (current.reason || "").trim() && (
                <button type="submit" className="v5-btn soft" disabled={busy}>
                  保存
                </button>
              )}
            </form>
            {visibility === "local_only" && <p className="ev-popover-privacy">{LOCAL_ONLY_EVAL_NOTE}</p>}
            {error && <p className="workspace-error" role="alert" style={{ margin: 0 }}>{error}</p>}
          </div>,
          document.body,
        )}
    </div>
  );
}
