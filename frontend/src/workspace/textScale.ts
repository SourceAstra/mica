export const TEXT_SCALE_KEY = "mica_text_scale_pct";
export const TEXT_SCALE_DEFAULT = 100;
export const TEXT_SCALE_MIN = 85;
export const TEXT_SCALE_MAX = 150;
export const TEXT_SCALE_PRESETS = [90, 100, 110, 120, 130, 140] as const;

export function clampTextScalePct(raw: number): number {
  if (!Number.isFinite(raw)) return TEXT_SCALE_DEFAULT;
  return Math.max(TEXT_SCALE_MIN, Math.min(TEXT_SCALE_MAX, Math.round(raw)));
}

export function loadTextScalePct(): number {
  try {
    const saved = window.localStorage.getItem(TEXT_SCALE_KEY);
    if (!saved) return TEXT_SCALE_DEFAULT;
    return clampTextScalePct(Number(saved));
  } catch {
    return TEXT_SCALE_DEFAULT;
  }
}

export function applyTextScalePct(pct: number): number {
  const clamped = clampTextScalePct(pct);
  try {
    window.localStorage.setItem(TEXT_SCALE_KEY, String(clamped));
  } catch {
    // ignore storage quota errors
  }
  if (typeof document !== "undefined") {
    document.documentElement.style.zoom = clamped === 100 ? "" : String(clamped / 100);
  }
  return clamped;
}
