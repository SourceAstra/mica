import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { RefObject } from "react";

export interface AnchorPopoverPos { top: number; left: number; width: number }

interface AnchorPopoverOpts<T extends HTMLElement> {
  open: boolean;
  anchorRef: RefObject<T | null>;
  popRef: RefObject<HTMLDivElement | null>;
  onClose: () => void;
  align?: "left" | "right";
  // 缺省跟随锚点宽度；传函数可自定义（如固定 220-296）
  width?: (anchorWidth: number) => number;
  gap?: number;
  // 弹层未量出高度前的估算值，用于上下翻转决策
  estimateH?: number;
}

// 锚定弹层共享原语：优先贴锚点下方、空间不足翻上方并做视口钳制；外点/Esc 关闭；resize/滚动重定位
export function useAnchoredPopover<T extends HTMLElement>(opts: AnchorPopoverOpts<T>) {
  const { open, anchorRef, popRef } = opts;
  const optsRef = useRef(opts);
  optsRef.current = opts;
  const [pos, setPos] = useState<AnchorPopoverPos | null>(null);

  const reposition = useCallback(() => {
    const { onClose, align = "left", width, gap = 6, estimateH = 160 } = optsRef.current;
    const anchor = anchorRef.current;
    if (!anchor) return;
    const rect = anchor.getBoundingClientRect();
    // 锚点滚出视口即收起，避免弹层悬空
    if (rect.bottom < 0 || rect.top > window.innerHeight || rect.right < 0 || rect.left > window.innerWidth) {
      onClose();
      return;
    }
    const w = width ? width(rect.width) : rect.width;
    const h = popRef.current?.offsetHeight || estimateH;
    const left = Math.max(8, Math.min(align === "right" ? rect.right - w : rect.left, window.innerWidth - w - 8));
    const below = window.innerHeight - rect.bottom - 8;
    const above = rect.top - 8;
    const top = below >= h + 6 || below >= above
      ? Math.min(rect.bottom + gap, window.innerHeight - h - 8)
      : Math.max(8, rect.top - gap - h);
    setPos({ top, left, width: w });
  }, [anchorRef, popRef]);

  useLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    reposition();
  }, [open, reposition]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const target = e.target;
      if (!(target instanceof Node)) return;
      if (anchorRef.current?.contains(target) || popRef.current?.contains(target)) return;
      optsRef.current.onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") optsRef.current.onClose();
    };
    document.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    window.addEventListener("resize", reposition);
    window.addEventListener("scroll", reposition, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", reposition);
      window.removeEventListener("scroll", reposition, true);
    };
  }, [open, reposition, anchorRef, popRef]);

  return { pos, reposition };
}
