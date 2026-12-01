import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api, message } from "./api";
import type { EvaluationSummary, ReadingEvaluation, ReadingRating } from "./types";

export type EvaluationTargetType = "candidate" | "signal_cluster" | "item" | "knowledge_page";

export type EvaluateResponse = {
  evaluation: ReadingEvaluation;
  taste_revision: number | null;
  effect: string;
  dismissed?: boolean;
};

export const EVALUATION_OPTIONS: ReadonlyArray<{
  rating: ReadingRating;
  icon: string;
  label: string;
  shortLabel: string;
  tone: "high" | "medium" | "low";
}> = [
  { rating: "high_value", icon: "🔥", label: "🔥 高价值", shortLabel: "高价值", tone: "high" },
  { rating: "medium_value", icon: "👌", label: "👌 一般价值", shortLabel: "一般价值", tone: "medium" },
  { rating: "no_value", icon: "👎", label: "👎 无价值", shortLabel: "无价值", tone: "low" },
];

export const UNRATED_ICON = "🏷️";
export const LOCAL_ONLY_EVAL_NOTE = "私有资料评价仅用于本机智库分级，不外发概念";

export function ratingMeta(rating: ReadingRating) {
  return EVALUATION_OPTIONS.find((item) => item.rating === rating) ?? EVALUATION_OPTIONS[1];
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
  const meta = ratingMeta(current.rating);
  const cleanReason = (current.reason || "").trim();
  let text = meta.shortLabel;
  if (current.rating === "medium_value" && (cleanReason === "已知" || cleanReason === "太浅")) {
    text = `一般 · ${cleanReason}`;
  }
  const title = cleanReason
    ? `${meta.label} · ${cleanReason}（点击修改）`
    : `${meta.label}（点击修改）`;
  return { icon: meta.icon, text, tone: meta.tone, title };
}

export function evaluationToSignalVerdict(
  rating: ReadingRating,
  reason?: string,
): "high_value" | "medium_value" | "known" | "too_shallow" | "irrelevant" {
  const cleanReason = (reason || "").trim();
  if (rating === "medium_value" && cleanReason === "已知") return "known";
  if (rating === "medium_value" && cleanReason === "太浅") return "too_shallow";
  if (rating === "no_value") return "irrelevant";
  return rating;
}

export async function submitReadingEvaluation(
  targetType: EvaluationTargetType,
  targetId: string,
  rating: ReadingRating,
  reason?: string,
): Promise<EvaluateResponse> {
  const trimmed = reason?.trim() || "";
  return api<EvaluateResponse>(
    `/reader/${encodeURIComponent(targetType)}/${encodeURIComponent(targetId)}/evaluate`,
    {
      method: "POST",
      body: JSON.stringify(trimmed ? { rating, reason: trimmed } : { rating }),
    },
  );
}

/** 全站通用极简四态价值角标（高价值 / 一般价值 / 无价值 / 未评估），点击可直达定级。 */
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
  }, [open, updatePosition, error, current?.rating, reason]);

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

  const handleSelect = async (rating: ReadingRating) => {
    if (busy || !targetId) return;
    setBusy(true);
    setError("");
    try {
      const res = await submitReadingEvaluation(targetType, targetId, rating, reason);
      setCurrent(res.evaluation);
      setReason(res.evaluation.reason || "");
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
                  key={opt.rating}
                  type="button"
                  className={`ev-opt ${opt.tone}${current?.rating === opt.rating ? " active" : ""}`}
                  aria-pressed={current?.rating === opt.rating}
                  disabled={busy}
                  onClick={() => void handleSelect(opt.rating)}
                >
                  <span className="ev-icon" aria-hidden="true">
                    {opt.icon}
                  </span>
                  <span>{opt.shortLabel}</span>
                </button>
              ))}
            </div>
            <form
              className="ev-popover-reason"
              onSubmit={(e) => {
                e.preventDefault();
                if (current?.rating) void handleSelect(current.rating);
              }}
            >
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="可选：简短理由（如 实测详实 / 已知 / 太浅）"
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
