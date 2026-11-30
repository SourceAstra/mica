import type { FeedSource } from "./types";
import { StatusPill } from "./ui";

export const adapterLabels: Record<FeedSource["adapter"], string> = {
  rss: "RSS / Atom",
  web: "网站 / 网页",
  academic_arxiv: "arXiv",
  git_releases: "Git Releases",
  tavily_search: "网页搜索",
};

const sourceLabels: Record<FeedSource["status"], string> = {
  active: "已启用",
  pending: "待试采",
  ready: "待启用",
  paused: "已暂停",
};

export function SourceStatus({ source }: { source: FeedSource }) {
  return (
    <StatusPill tone={source.last_error ? "warn" : source.status === "active" ? "ok" : "neutral"}>
      {source.last_error ? `${sourceLabels[source.status]} · 采集异常` : sourceLabels[source.status]}
    </StatusPill>
  );
}

export function discoveryDate(value: string, timezone?: string) {
  const stamp = new Date(value);
  const options: Intl.DateTimeFormatOptions = {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  };
  try {
    return stamp.toLocaleString("zh-CN", { ...options, timeZone: timezone });
  } catch (e) {
    if (!(e instanceof RangeError)) throw e;
    return stamp.toISOString().replace("T", " ").slice(0, 16) + " UTC";
  }
}

function parseIsoDayUtc(day: string): { year: number; month: number; date: number; utcMs: number } | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day.trim());
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const date = Number(match[3]);
  return { year, month, date, utcMs: Date.UTC(year, month - 1, date) };
}

function localTodayIso(): string {
  const now = new Date();
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, "0");
  const d = String(now.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function formatRelativeDay(day: string, today?: string): string {
  const target = parseIsoDayUtc(day);
  if (!target) return day;
  const base = parseIsoDayUtc(today || localTodayIso());
  const short = `${target.month}月${target.date}日`;
  if (!base) return `${target.year}年${short}`;
  const diffDays = Math.round((base.utcMs - target.utcMs) / 86_400_000);
  if (diffDays === 0) return `今天 · ${short}`;
  if (diffDays === 1) return `昨天 · ${short}`;
  if (diffDays === 2) return `前天 · ${short}`;
  if (target.year === base.year) return short;
  return `${target.year}年${short}`;
}

export function formatShortDayChip(day: string, today?: string): string {
  const target = parseIsoDayUtc(day);
  if (!target) return day;
  const base = parseIsoDayUtc(today || localTodayIso());
  const short = `${target.month}月${target.date}日`;
  return base && target.year !== base.year ? `${target.year}年${short}` : short;
}
