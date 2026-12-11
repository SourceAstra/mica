import type { FeedSource, SourceHealthItem, SourceKind, SourceTier } from "./types";
import { StatusPill } from "./ui";

export const adapterLabels: Record<FeedSource["adapter"], string> = {
  rss: "RSS / Atom",
  web: "网站 / 网页",
  academic_arxiv: "arXiv",
  openalex: "OpenAlex 学术",
  pubmed_eutils: "PubMed 文献",
  git_releases: "Git Releases",
  tavily_search: "网页搜索",
  scopus_api: "Scopus",
  wos_starter: "Web of Science Starter",
  ieee_xplore: "IEEE Xplore",
};

export const tierMeta: Record<SourceTier, { label: string; short: string; tone: string }> = {
  primary: { label: "一手研究", short: "一手", tone: "tier-primary" },
  authority: { label: "圈内必读", short: "必读", tone: "tier-authority" },
  official: { label: "官方工程", short: "官方", tone: "tier-official" },
  vendor: { label: "参考口径", short: "参考", tone: "tier-vendor" },
  search: { label: "定向搜索", short: "搜索", tone: "tier-search" },
};

export const sourceKindLabels: Record<SourceKind, string> = {
  topic: "课题流",
  journal_toc: "期刊目录",
  preprint: "预印本",
  proceedings: "会议论文",
  working_paper: "工作论文",
  standard: "标准规范",
  release: "版本发布",
  news: "行业深度",
  blog: "研究博客",
  search: "定向搜索",
};

export function SourceTierBadge({
  tier,
  kind,
  compact = false,
}: {
  tier?: SourceTier | "";
  kind?: SourceKind | "";
  compact?: boolean;
}) {
  if (!tier || !(tier in tierMeta)) return null;
  const meta = tierMeta[tier];
  const kindLabel = kind && kind in sourceKindLabels ? sourceKindLabels[kind] : "";
  return (
    <span className={`mica-tier-badge ${meta.tone}`} title={kindLabel ? `${meta.label} · ${kindLabel}` : meta.label}>
      {compact ? meta.short : meta.label}
      {!compact && kindLabel ? ` · ${kindLabel}` : ""}
    </span>
  );
}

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

export function SourceValueBadge({ health }: { health?: SourceHealthItem }) {
  if (!health) return <span className="workspace-pill">价值待评估</span>;
  const evidence = `近30日捕获 ${health.captured_30d} 条 · AI精选 ${health.selected_30d} 条 · 用户采纳 ${health.adopted_30d} 次 · 低价值反馈 ${health.shallow_30d} 次`;
  let label = "样本不足";
  let tone = "";
  let rationale = "近30日暂无足够样本，暂不判断来源价值。";
  if (health.recommendation === "core") {
    label = "高价值";
    tone = "workspace-pill-ok";
    rationale = "高价值依据：30日信噪比达到75%，或用户采纳达到3次。";
  } else if (health.recommendation === "throttle") {
    label = health.shallow_30d > 0 ? "低信噪 · 有负反馈" : "低信噪待复核";
    tone = health.shallow_30d > 0 ? "workspace-pill-danger" : "workspace-pill-warn";
    rationale = "治理候选依据：30日捕获至少20条、信噪比低于25%且没有用户采纳；建议结合来源用途复核后再停用。";
  } else if (health.recommendation === "protected") {
    label = health.locked ? "锁定保护 · 价值单独评估" : "低频保护 · 样本有限";
    rationale = health.locked ? "该来源已锁定保护，价值徽标不改变锁定状态。" : "近8周低频来源受保护，不能仅凭低产量判定无价值。";
  } else if (health.captured_30d >= 20) {
    label = "常规可用";
    rationale = "样本量达到常规评估范围，当前未触发高价值或低信噪治理条件。";
  } else if (health.captured_30d > 0) {
    label = "观察中 · 样本有限";
  }
  return <span className={`workspace-pill ${tone}`} title={`${rationale} ${evidence}`}>{label}</span>;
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

export function publicationDateLabel(adapter?: string, source?: string | null): string {
  return adapter === "openalex" ? (source ? "出版信息" : "索引日期") : "发表于";
}

export function formatPublishedDate(
  value: string | null | undefined,
  timezone?: string,
): { label: string; iso: string; raw: string } | null {
  const raw = (value || "").trim();
  if (!raw) return null;
  if (/^\d{4}$/.test(raw)) return { label: `${raw}年`, iso: raw, raw };
  const pureMonth = /^(\d{4})-(\d{2})$/.exec(raw);
  if (pureMonth) {
    const month = Number(pureMonth[2]);
    if (month < 1 || month > 12) return null;
    return { label: `${pureMonth[1]}年${month}月`, iso: raw, raw };
  }
  const pureDay = /^(\d{4})-(\d{2})-(\d{2})$/.exec(raw);
  if (pureDay) {
    const month = Number(pureDay[2]);
    const day = Number(pureDay[3]);
    if (month < 1 || month > 12 || day < 1 || day > 31) return null;
    return { label: raw, iso: raw, raw };
  }
  const stamp = new Date(raw);
  if (Number.isNaN(stamp.getTime())) return null;
  let dayStr: string;
  try {
    dayStr = new Intl.DateTimeFormat("en-CA", {
      timeZone: timezone || undefined,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).format(stamp);
  } catch (e) {
    if (!(e instanceof RangeError)) throw e;
    dayStr = stamp.toISOString().slice(0, 10);
  }
  return { label: dayStr, iso: stamp.toISOString(), raw };
}

const PLACEHOLDER_TITLES = new Set([
  "手机投喂", "微信公众号文章", "微信公众平台", "飞书投喂", "微信投喂", "无标题", "原文未提供", "未提供",
]);

export function isPlaceholderTitle(title: string): boolean {
  const t = (title || "").trim();
  return !t || /^https?:\/\//i.test(t) || PLACEHOLDER_TITLES.has(t);
}
