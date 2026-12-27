import { useEffect, useRef, useState } from "react";
import { Filter, Search, X } from "lucide-react";
import { api, message } from "./api";
import { formatRelativeDay } from "./discoveryDisplay";
import { UnratedFilter } from "./EvaluationBadge";
import { IntelligenceCard } from "./IntelligenceCard";
import { prepareCandidateOriginal } from "./ReadingOriginalPane";
import { KeepTopicsModal } from "./TopicTagsModal";
import type { DiscoveryCandidate, DiscoveryDateRange, FeedSource, IntelligenceView, Item, KnowledgeEntry } from "./types";
import { Empty } from "./ui";
import "./intelligence.css";

export type RawFeedStage = "raw_all" | "unprocessed" | "filtered";
type RawAllSubFilter = "all" | "intelligence";
type GroupBy = "domain" | "day" | "topic";
type Counts = Record<IntelligenceView, number>;
type CandidatePage = {
  candidates: DiscoveryCandidate[];
  counts: Counts;
  timezone: string;
  next_offset: number | null;
};

export function DiscoveryFeed({
  domains,
  sources,
  sourceId,
  changeSource,
  dateRange,
  today,
  stage,
  unratedOnly,
  onUnratedChange,
  onChangeStage,
  refreshKey,
  feedRevision,
  manageSources,
  onKept,
  onOpenKnowledge,
  onOpenSignals,
  onDismissed,
  onFeedback,
}: {
  domains: string[];
  sources: FeedSource[];
  sourceId: string;
  changeSource: (id: string) => void;
  dateRange: DiscoveryDateRange;
  today?: string;
  stage: RawFeedStage;
  unratedOnly: boolean;
  onUnratedChange: (active: boolean) => void;
  onChangeStage: (stage: RawFeedStage) => void;
  refreshKey: number;
  feedRevision: string;
  manageSources: () => void;
  onKept: (entry: DiscoveryCandidate, kind: "snapshot" | "paper") => void;
  onOpenKnowledge: (id: string) => void;
  onOpenSignals: () => void;
  onDismissed?: (entry: DiscoveryCandidate, effect: string, tasteRevision?: number) => void;
  onFeedback?: (label: string, effect: string, tasteRevision?: number) => void;
}) {
  const [rawFilter, setRawFilter] = useState<RawAllSubFilter>("all");
  const [domain, setDomain] = useState("");
  const [queryDraft, setQueryDraft] = useState("");
  const [query, setQuery] = useState("");
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [groupBy, setGroupBy] = useState<GroupBy>("day");
  const [entries, setEntries] = useState<DiscoveryCandidate[]>([]);
  const [counts, setCounts] = useState<Counts | null>(null);
  const [timezone, setTimezone] = useState("");
  const [nextOffset, setNextOffset] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState("");
  const [keepTarget, setKeepTarget] = useState<DiscoveryCandidate | null>(null);
  const [keptMap, setKeptMap] = useState<Record<string, { itemId: string; pageId?: string }>>({});
  const [fetchedOriginals, setFetchedOriginals] = useState<Set<string>>(() => new Set());
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);
  const lastQuery = useRef<{ filters: string; refreshKey: number } | null>(null);
  const paginating = useRef(false);

  const effectiveStatus =
    stage === "unprocessed"
      ? "unprocessed"
      : stage === "filtered"
        ? "filtered"
        : rawFilter;

  const filters = new URLSearchParams({
    status: effectiveStatus, domain, range: dateRange, q: query, source_id: sourceId,
    unrated_only: unratedOnly ? "1" : "0",
  }).toString();

  const load = (offset: number, silent = false) => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    if (!silent) {
      setLoading(true);
      setError("");
    }
    void api<CandidatePage>(`/discovery/candidates?${filters}&offset=${offset}`, { signal: controller.signal })
      .then((page) => {
        if (controller.signal.aborted) return;
        setEntries((current) => {
          if (offset === 0) return page.candidates;
          const existing = new Set(current.map((item) => item.id));
          return [...current, ...page.candidates.filter((item) => !existing.has(item.id))];
        });
        setCounts(page.counts);
        setTimezone(page.timezone);
        setNextOffset(page.next_offset);
        setError("");
      })
      .catch((e) => {
        if (!controller.signal.aborted && !silent) setError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return controller;
  };

  useEffect(() => {
    const previous = lastQuery.current;
    const filtersChanged = previous?.filters !== filters;
    if (filtersChanged || previous?.refreshKey !== refreshKey) paginating.current = false;
    lastQuery.current = { filters, refreshKey };
    if (paginating.current) return;
    if (filtersChanged) {
      setEntries([]);
      setCounts(null);
      setNextOffset(null);
    }
    const controller = load(0, !filtersChanged && counts !== null);
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters, refreshKey, feedRevision]);

  useEffect(() => () => request.current?.abort(), []);

  const markKept = (candidateId: string, itemId: string, pageId?: string) => {
    setKeptMap((prev) => ({ ...prev, [candidateId]: { itemId, pageId } }));
  };

  const keep = async (entry: DiscoveryCandidate, topics: string[], domain: string) => {
    setError("");
    setSaving(entry.id);
    try {
      const res = await api<{ item: Item; knowledge_page?: KnowledgeEntry | null }>(
        `/sources/${encodeURIComponent(entry.source_id)}/candidates/${encodeURIComponent(entry.id)}/keep`,
        { method: "POST", body: JSON.stringify({ mode: "anchored", scope: "article", topics, domain }) },
      );
      markKept(entry.id, res.item.id, res.knowledge_page?.id);
      setKeepTarget(null);
      onKept(entry, "snapshot");
    } finally {
      setSaving("");
    }
  };

  // 入库不联网：原件没在本地时先取回原文，取回后立即弹出专栏选择入库
  const fetchOriginal = async (entry: DiscoveryCandidate) => {
    setError("");
    setSaving(entry.id);
    try {
      await prepareCandidateOriginal(entry.id);
      setFetchedOriginals((prev) => new Set(prev).add(entry.id));
      setKeepTarget(entry);
    } catch (e) {
      setError(`取回原文失败：${message(e)}。可点「取回原文」用浏览器获取后再入库。`);
    } finally {
      setSaving("");
    }
  };

  const groups = new Map<string, DiscoveryCandidate[]>();
  for (const entry of entries) {
    const headings: Record<GroupBy, string> = {
      domain: entry.domain,
      day: entry.collected_day,
      topic: entry.brief?.topic || entry.domain,
    };
    const heading = headings[groupBy];
    const group = groups.get(heading);
    if (group) group.push(entry);
    else groups.set(heading, [entry]);
  }

  const total = counts ? Object.values(counts).reduce((sum, count) => sum + count, 0) : null;
  const unprocessedCount = counts ? counts.pending + counts.needs_excerpt : null;
  const filteredCount = counts ? counts.filtered : null;
  const activeFilters = [domain, sourceId, unratedOnly, queryDraft || query].filter(Boolean).length;

  return (
    <section className="workspace-card intelligence-reader" aria-label="原始采集流水">
      <div className="intelligence-toolbar">
        {stage === "raw_all" ? (
          <div className="intelligence-views" role="group" aria-label="全量采集过滤">
            <button type="button" aria-pressed={rawFilter === "all"} onClick={() => setRawFilter("all")}>
              全部采集{total !== null && <span>{total}</span>}
            </button>
            <button type="button" aria-pressed={rawFilter === "intelligence"} onClick={() => setRawFilter("intelligence")}>
              仅看 AI 已提炼{counts && <span>{counts.intelligence}</span>}
            </button>
          </div>
        ) : (
          <div className="intelligence-stage-heading v5-tabular">
            <strong>
              {stage === "unprocessed" ? "② 待 AI 筛选" : "③ 已过滤降噪"}
            </strong>
            <span>
              {stage === "unprocessed"
                ? unprocessedCount !== null ? `${unprocessedCount} 条` : ""
                : filteredCount !== null ? `${filteredCount} 条` : ""}
            </span>
          </div>
        )}

        <div className="intelligence-tools">
          <UnratedFilter active={unratedOnly} onChange={onUnratedChange} />
          <form className="intelligence-search" role="search" onSubmit={(e) => { e.preventDefault(); setQuery(queryDraft.trim()); }}>
            <input
              value={queryDraft}
              maxLength={160}
              onChange={(e) => setQueryDraft(e.target.value)}
              placeholder="搜索标题、摘要或原文关键词"
              aria-label="搜索采集线索"
            />
            {(queryDraft || query) && (
              <button type="button" aria-label="清除搜索" onClick={() => { setQueryDraft(""); setQuery(""); }}><X size={15} /></button>
            )}
            <button type="submit" aria-label="应用搜索"><Search size={17} /></button>
          </form>
          <select className="intelligence-group-select" aria-label="线索分组" value={groupBy} onChange={(e) => setGroupBy(e.target.value as GroupBy)}>
            <option value="day">按收录日期</option>
            <option value="domain">按领域</option>
            <option value="topic">按主题</option>
          </select>
          <button
            type="button"
            className="workspace-btn"
            aria-expanded={filtersOpen}
            aria-controls="intelligence-filters"
            onClick={() => setFiltersOpen((value) => !value)}
          >
            <Filter size={15} aria-hidden="true" /> 筛选{activeFilters ? ` (${activeFilters})` : ""}
          </button>
        </div>
      </div>

      <div id="intelligence-filters" className="intelligence-filters" hidden={!filtersOpen}>
        <label className="intelligence-field">领域
          <select value={domain} onChange={(e) => setDomain(e.target.value)}>
            <option value="">全部领域</option>
            {domains.map((value) => <option key={value}>{value}</option>)}
          </select>
        </label>
        <label className="intelligence-field">知识源
          <select value={sourceId} onChange={(e) => changeSource(e.target.value)}>
            <option value="">全部知识源</option>
            {sources.map((source) => <option key={source.id} value={source.id}>{source.title}</option>)}
          </select>
        </label>
        <button
          type="button"
          className="workspace-btn"
          disabled={!activeFilters}
          onClick={() => {
            setDomain("");
            setQueryDraft("");
            setQuery("");
            changeSource("");
            onUnratedChange(false);
          }}
        >
          清除筛选
        </button>
      </div>

      {error && <p className="workspace-error" role="alert">{error}</p>}

      {[...groups.entries()].map(([heading, group]) => (
        <details key={`${groupBy}:${heading}`} className="intelligence-group" open>
          <summary className="intelligence-group-head">
            <span className="intelligence-group-title">
              {groupBy === "day" ? formatRelativeDay(heading, today) : heading}
            </span>
            <span className="intelligence-group-count">{group.length} 条</span>
            <span className="intelligence-group-chevron" aria-hidden="true" />
          </summary>
          <div className="intelligence-group-items">
            {group.map((entry) => {
              const kept = keptMap[entry.id];
              const needsOriginal = entry.original_ready === false && !fetchedOriginals.has(entry.id);
              return (
                <IntelligenceCard
                  key={entry.id}
                  entry={entry}
                  timezone={timezone}
                  showDomain={groupBy !== "domain"}
                  saving={saving === entry.id}
                  busy={Boolean(saving)}
                  keptItemId={kept?.itemId || entry.kept_item_id}
                  keptPageId={kept?.pageId}
                  needsOriginal={needsOriginal}
                  onOriginalReady={() => setFetchedOriginals((prev) => new Set(prev).add(entry.id))}
                  onKeep={() => (needsOriginal ? void fetchOriginal(entry) : setKeepTarget(entry))}
                  onReadingKept={(itemId, kind) => {
                    markKept(entry.id, itemId);
                    onKept(entry, kind);
                  }}
                  onPaperKept={() => onKept(entry, "paper")}
                  onOpenKnowledge={onOpenKnowledge}
                  onOpenSignals={onOpenSignals}
                  onDismissed={(dismissedEntry, effect, tasteRevision) => {
                    setEntries((current) => current.filter((item) => item.id !== dismissedEntry.id));
                    setCounts((current) =>
                      current
                        ? {
                            ...current,
                            [dismissedEntry.view]: Math.max(0, (current[dismissedEntry.view] ?? 0) - 1),
                          }
                        : current,
                    );
                    onDismissed?.(dismissedEntry, effect, tasteRevision);
                  }}
                  onFeedback={onFeedback}
                />
              );
            })}
          </div>
        </details>
      ))}

      {loading && counts === null && <p className="intelligence-loading workspace-note" role="status">正在读取原始采集动态…</p>}
      {!loading && !error && entries.length === 0 && (
        <div className="intelligence-empty">
          <Empty>
            {stage === "unprocessed"
              ? "当前时间范围的采集动态均已完成 AI 筛选。"
              : stage === "filtered"
                ? "当前时间范围暂无被过滤降噪的记录。"
                : "当前时间范围暂无采集记录，可放宽上方时间跨度或查看知识源。"}
          </Empty>
          <div className="workspace-actions">
            {stage !== "raw_all" && total ? (
              <button type="button" className="workspace-btn" onClick={() => onChangeStage("raw_all")}>
                查看全部采集 ({total})
              </button>
            ) : null}
            {stage === "raw_all" && rawFilter !== "all" && total ? (
              <button type="button" className="workspace-btn" onClick={() => setRawFilter("all")}>
                查看全部采集 ({total})
              </button>
            ) : null}
            {total === 0 && !domain && !sourceId && !query && (
              <button type="button" className="workspace-btn" onClick={manageSources}>管理知识源</button>
            )}
          </div>
        </div>
      )}
      {nextOffset !== null && (
        <button type="button" className="workspace-btn intelligence-more"
          onClick={() => { paginating.current = true; load(nextOffset); }} disabled={loading}>
          加载更多
        </button>
      )}
      {keepTarget && (
        <KeepTopicsModal
          title={keepTarget.brief?.title || keepTarget.title}
          suggestedDomain={keepTarget.domain}
          onClose={() => setKeepTarget(null)}
          onConfirm={(topics, domain) => keep(keepTarget, topics, domain)}
        />
      )}
    </section>
  );
}
