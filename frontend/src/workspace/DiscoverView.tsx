import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, Plus, Search, Sparkles, X } from "lucide-react";
import { AiStopButton } from "./AiStopButton";
import { api, message } from "./api";
import { useAnchoredPopover } from "./useAnchoredPopover";
import { DiscoveryFeed } from "./DiscoveryFeed";
import { DiscoveryFocus } from "./DiscoveryFocus";
import { adapterLabels, discoveryDate, formatRelativeDay, SourceStatus, SourceValueBadge } from "./discoveryDisplay";
import { RadarCollection, RadarHeartbeat } from "./RadarCollection";
import type { RadarPipelineStage } from "./RadarCollection";
import { ScreeningStatus } from "./ScreeningStatus";
import { SignalCard } from "./SignalCard";
import type {
  DiscoveryDateRange,
  DiscoveryFunnel,
  DiscoveryOverview,
  FeedSource,
  Item,
  Output,
  RadarClustersResponse,
  SignalCluster,
  SourceHealthItem,
} from "./types";
import { Card, Empty, LayoutDensityToggle } from "./ui";
import { useScreeningStatus } from "./useScreeningStatus";
import "./discovery.css";

type DiscoverTab = "stream" | "sources" | "domains" | "probes";

type RadarRead = {
  key: string;
  result: RadarClustersResponse | null;
  error: string;
};

export function invalidateDiscoverCache() {
  _discoverCache.radarByKey = {};
}

const _discoverCache: {
  sources: FeedSource[];
  health: SourceHealthItem[];
  overview: DiscoveryOverview | null;
  funnelByRange: Record<string, DiscoveryFunnel>;
  radarByKey: Record<string, RadarClustersResponse>;
} = {
  sources: [],
  health: [],
  overview: null,
  funnelByRange: {},
  radarByKey: {},
};

const recLabels: Record<SourceHealthItem["recommendation"], { label: string; tone: "mica" | "info" | "warn" | "danger" }> = {
  core: { label: "核心供给", tone: "mica" },
  healthy: { label: "运行稳定", tone: "mica" },
  protected: { label: "受保护", tone: "info" },
  throttle: { label: "低信噪", tone: "danger" },
};
const startupLabels: Record<NonNullable<FeedSource["startup_status"]>, string> = {
  queued: "已排队",
  running: "试采中",
  retry: "等待重试",
  complete: "试采完成",
  failed: "试采失败",
  cancelled: "已取消",
};

export function DiscoverView({
  collected = false,
  initialTab,
  initialBranchId,
  domains,
  refreshKey,
  openKnowledge,
  openSettings,
  onChanged,
  onTasteRevision,
}: {
  collected?: boolean;
  initialTab?: "domains" | "probes";
  initialBranchId?: string;
  domains: string[];
  refreshKey: number;
  openItem: (item: Item) => void;
  openOutput: (o: Output) => void;
  openKnowledge: (id: string) => void;
  openSettings: (section: "automation" | "sources") => void;
  onChanged: () => void;
  onTasteRevision?: (rev: number) => void;
}) {
  const [tab, setTab] = useState<DiscoverTab>(initialTab || "stream");
  const [stage, setStage] = useState<RadarPipelineStage>(collected ? "raw_all" : "signals");
  const [dateRange, setDateRange] = useState<DiscoveryDateRange>("7d");
  const [sourceId, setSourceId] = useState("");
  const [sources, setSources] = useState<FeedSource[]>(() => _discoverCache.sources);
  const [health, setHealth] = useState<SourceHealthItem[]>(() => _discoverCache.health);
  const [funnel, setFunnel] = useState<DiscoveryFunnel | null>(() => _discoverCache.funnelByRange["7d"] ?? null);
  const [radarRead, setRadarRead] = useState<RadarRead | null>(() => {
    const initKey = new URLSearchParams({
      scope: "all",
      domain: "",
      range: "7d",
      source_id: "",
      q: "",
      unrated_only: "0",
    }).toString();
    const cached = _discoverCache.radarByKey[initKey];
    return cached ? { key: initKey, result: cached, error: "" } : null;
  });
  const [renderLimit, setRenderLimit] = useState(10);
  const [domainFilter, setDomainFilter] = useState("");
  const [moreOpen, setMoreOpen] = useState(false);
  const [unratedOnly, setUnratedOnly] = useState(false);
  const [layoutCols, setLayoutCols] = useState<"1" | "2">("1");
  const [pipelineOpen, setPipelineOpen] = useState(false);
  const [radarQueryDraft, setRadarQueryDraft] = useState("");
  const [radarQuery, setRadarQuery] = useState("");
  const [overview, setOverview] = useState<DiscoveryOverview | null>(() => _discoverCache.overview);
  const [overviewLoading, setOverviewLoading] = useState(() => !_discoverCache.overview);
  const [readError, setReadError] = useState("");
  const [actionError, setActionError] = useState("");
  const [notice, setNotice] = useState("");
  const [undoItem, setUndoItem] = useState<
    | { kind: "signal"; id: string; title: string }
    | { kind: "candidate"; id: string; title: string }
    | null
  >(null);
  const [collecting, setCollecting] = useState("");
  const [reload, setReload] = useState(0);
  const [pollTick, setPollTick] = useState(0);
  const [rankingRefresh, setRankingRefresh] = useState(0);
  const undoTimer = useRef<number | null>(null);
  const stageChosen = useRef(false);
  const [startupOpen, setStartupOpen] = useState(false);
  const startupPolls = useRef(0);
  const chooseStage = (value: RadarPipelineStage) => {
    stageChosen.current = true;
    setStage(value);
  };
  const version = refreshKey + reload;
  const refresh = () => setReload((value) => value + 1);
  const screening = useScreeningStatus({ active: tab === "stream", refreshKey });
  const screeningCompletion = screening.completion;
  const canContinueScreening = Boolean(screening.status?.screening?.result.has_more);
  const screeningResult = screening.status?.screening?.result;
  const col = screening.status?.collection;
  const screeningAttention = Boolean(screening.status?.screening?.error || screening.status?.screening?.retry_at
    || screeningResult?.paused_pending || screeningResult?.missing_excerpt || screeningResult?.waiting_for_model
    || screening.submissionNote);

  const radarQueryString = new URLSearchParams({
    scope: "all",
    domain: domainFilter,
    range: dateRange,
    source_id: sourceId,
    q: radarQuery,
    unrated_only: unratedOnly ? "1" : "0",
  }).toString();
  const cachedRadarResult = _discoverCache.radarByKey[radarQueryString];
  const visibleRadar =
    radarRead?.key === radarQueryString
      ? radarRead
      : cachedRadarResult
        ? { key: radarQueryString, result: cachedRadarResult, error: "" }
        : null;
  const clusters = visibleRadar?.result?.clusters ?? [];

  useEffect(() => {
    setRenderLimit(10);
  }, [radarQueryString]);

  useEffect(() => {
    if (tab !== "stream" || stage !== "signals" || renderLimit >= clusters.length) return;
    let rafId = 0;
    const timer = window.setTimeout(() => {
      rafId = window.requestAnimationFrame(() => {
        setRenderLimit((cur) => Math.min(clusters.length, cur + 16));
      });
    }, 24);
    return () => {
      window.clearTimeout(timer);
      if (rafId) window.cancelAnimationFrame(rafId);
    };
  }, [tab, stage, renderLimit, clusters.length]);

  const selectDateRange = (range: DiscoveryDateRange) => {
    setDateRange(range);
  };

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const needHealth = tab === "sources";
    void Promise.all([
      api<{ sources: FeedSource[] }>("/sources", { signal }),
      needHealth
        ? api<{ sources: SourceHealthItem[] }>("/sources/health", { signal }).catch(() => null)
        : Promise.resolve(null),
    ])
      .then(([srcRes, healthRes]) => {
        if (signal.aborted) return;
        _discoverCache.sources = srcRes.sources;
        setSources(srcRes.sources);
        setReadError("");
        if (healthRes) {
          _discoverCache.health = healthRes.sources;
          setHealth(healthRes.sources);
        }
      })
      .catch((e) => {
        if (!signal.aborted) setReadError(message(e));
      });
    return () => controller.abort();
  }, [version, pollTick, tab, screeningCompletion]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setOverviewLoading(true);
    const funnelParams = new URLSearchParams({ range: dateRange }).toString();
    void Promise.all([
      api<DiscoveryOverview>("/settings/discovery", { signal }).catch(() => null),
      api<DiscoveryFunnel>(`/discovery/funnel?${funnelParams}`, { signal }).catch(() => null),
    ])
      .then(([overviewData, funnelData]) => {
        if (signal.aborted) return;
        if (overviewData) {
          _discoverCache.overview = overviewData;
          setOverview(overviewData);
        }
        if (funnelData) {
          _discoverCache.funnelByRange[dateRange] = funnelData;
          setFunnel(funnelData);
        }
      })
      .finally(() => {
        if (!signal.aborted) setOverviewLoading(false);
      });
    return () => controller.abort();
  }, [version, pollTick, dateRange, screeningCompletion]);

  useEffect(() => {
    if (collected) {
      setTab("stream");
      setStage("raw_all");
    } else if (initialTab) {
      setTab(initialTab);
    }
  }, [collected, initialTab]);

  const startupSources = sources.filter((source) => source.startup_status);
  const startupPending = startupSources.some((source) => ["queued", "running", "retry"].includes(source.startup_status || ""));
  const startupNeedsAttention = startupSources.some((source) => source.status !== "active" &&
    (source.startup_status === "failed" || source.startup_status === "cancelled" ||
      (source.startup_status === "retry" && source.startup_error)));
  const pollStartups = startupPending && startupPolls.current < 24;
  const completedStartups = startupSources.filter((source) => source.startup_status === "complete")
    .map((source) => source.id).sort().join(",");
  const feedRevision = `${completedStartups}:${screeningCompletion}`;

  useEffect(() => {
    if (overviewLoading || !pollStartups) return;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      startupPolls.current += 1;
      setPollTick((value) => value + 1);
    }, 10000);
    return () => window.clearInterval(timer);
  }, [overviewLoading, pollStartups]);

  useEffect(() => {
    if (tab !== "stream" || stage !== "signals") return;
    const controller = new AbortController();
    const { signal } = controller;
    void api<RadarClustersResponse>(`/radar/clusters?${radarQueryString}`, { signal })
      .then((result) => {
        if (!signal.aborted) {
          _discoverCache.radarByKey[radarQueryString] = result;
          setRadarRead({ key: radarQueryString, result, error: "" });
        }
      })
      .catch((e) => {
        if (!signal.aborted) setRadarRead((current) => current?.key === radarQueryString && current.result
          ? current : { key: radarQueryString, result: null, error: message(e) });
      });
    return () => controller.abort();
  }, [tab, stage, radarQueryString, version, feedRevision, rankingRefresh]);

  useEffect(() => {
    if (tab !== "stream" || stage !== "signals") return;
    const refreshRanking = () => {
      if (!document.hidden) setRankingRefresh((value) => value + 1);
    };
    const timer = window.setInterval(refreshRanking, 30000);
    document.addEventListener("visibilitychange", refreshRanking);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshRanking);
    };
  }, [tab, stage]);

  useEffect(() => {
    return () => {
      if (undoTimer.current) window.clearTimeout(undoTimer.current);
    };
  }, []);

  const runPipeline = async (collect: boolean) => {
    if (screening.busy) return;
    setActionError("");
    setNotice("");
    await (collect && !canContinueScreening ? screening.collectAndScreen() : screening.start());
  };

  const collect = async (source: FeedSource) => {
    setCollecting(source.id);
    setActionError("");
    setNotice("");
    try {
      const result = await api<{ source: FeedSource; imported_count: number; supplemented_count?: number }>(
        `/sources/${source.id}/collect`,
        { method: "POST", body: JSON.stringify({ revision_id: source.revision_id }) },
      );
      if (result.source.last_error) setActionError(result.source.last_error);
      else {
        const supplemented = result.supplemented_count ? `，补齐 ${result.supplemented_count} 条历史线索的素材` : "";
        setNotice(`「${source.title}」新增 ${result.imported_count} 条线索${supplemented}。`);
      }
    } catch (e) {
      setActionError(message(e));
    } finally {
      setCollecting("");
      refresh();
    }
  };

  const toggleSourceStatus = async (source: FeedSource) => {
    setActionError("");
    const action = source.status === "active" ? "pause" : "enable";
    try {
      await api(`/sources/${source.id}/${action}`, {
        method: "POST",
        body: JSON.stringify({ revision_id: source.revision_id }),
      });
      setNotice(action === "pause" ? `已暂停知识源「${source.title}」。` : `已启用知识源「${source.title}」。`);
      refresh();
    } catch (e) {
      setActionError(message(e));
    }
  };

  const pushUndo = (next: { kind: "signal" | "candidate"; id: string; title: string }, effect: string, tasteRevision?: number) => {
    if (tasteRevision) onTasteRevision?.(tasteRevision);
    setNotice(effect);
    setUndoItem(next);
    if (undoTimer.current) window.clearTimeout(undoTimer.current);
    undoTimer.current = window.setTimeout(() => setUndoItem(null), 4500);
  };

  const handleDismissed = (cluster: SignalCluster, effect: string, tasteRevision?: number) => {
    setRadarRead((current) => current?.result ? {
      ...current,
      result: { ...current.result, clusters: current.result.clusters.filter((c) => c.id !== cluster.id) },
    } : current);
    setRankingRefresh((value) => value + 1);
    pushUndo({ kind: "signal", id: cluster.id, title: cluster.title }, effect, tasteRevision);
  };

  const handleCandidateDismissed = (entry: { id: string; title: string; brief?: { title?: string } | null }, effect: string, tasteRevision?: number) => {
    pushUndo({ kind: "candidate", id: entry.id, title: entry.brief?.title || entry.title }, effect, tasteRevision);
    if (unratedOnly) refresh();
  };

  const healthById = new Map(health.map((h) => [h.source_id, h]));
  const allDomains = [...new Set([...domains, ...sources.map((s) => s.domain)])];
  const domainCounts = new Map<string, number>();
  for (const c of clusters) domainCounts.set(c.domain, (domainCounts.get(c.domain) ?? 0) + 1);
  const radarDomainChoices = [...new Set([...allDomains, ...clusters.map((c) => c.domain), ...(domainFilter ? [domainFilter] : [])])]
    .sort((a, b) => (domainCounts.get(b) ?? 0) - (domainCounts.get(a) ?? 0));
  const activeDomains = radarDomainChoices.filter((d) => (domainCounts.get(d) ?? 0) > 0 || d === domainFilter);
  // 选中项固定留在下拉里（触发行显示其名），不占快选行
  const poolDomains = activeDomains.filter((d) => d !== domainFilter);
  const shownDomains = poolDomains.length > 0
    ? poolDomains.slice(0, 8)
    : domainFilter ? [] : radarDomainChoices.slice(0, 6);
  const moreDomains = radarDomainChoices.filter((d) => !shownDomains.includes(d));
  const moreAnchorRef = useRef<HTMLButtonElement | null>(null);
  const moreMenuRef = useRef<HTMLDivElement | null>(null);
  const closeMore = useCallback(() => setMoreOpen(false), []);
  const { pos: moreMenuPos } = useAnchoredPopover({
    open: moreOpen,
    anchorRef: moreAnchorRef,
    popRef: moreMenuRef,
    onClose: closeMore,
    estimateH: Math.min(moreDomains.length, 9) * 30 + 8,
  });

  useEffect(() => {
    // 菜单随 moreMenuPos 挂载后才滚动；只滚自身，避免 scrollIntoView 连带滚动侧栏
    const menu = moreMenuRef.current;
    const item = menu?.querySelector<HTMLElement>(".radar-domain-menu-item.active");
    if (menu && item) menu.scrollTop = item.offsetTop - (menu.clientHeight - item.clientHeight) / 2;
  }, [Boolean(moreMenuPos), domainFilter]);
  const dateRangeOptions: { id: DiscoveryDateRange; label: string }[] = [
    { id: "today", label: "今天" },
    { id: "3d", label: "近 3 天" },
    { id: "7d", label: "近 7 天" },
    { id: "30d", label: "近 30 天" },
    { id: "all", label: "全部" },
  ];
  const todayIso = funnel?.today || overview?.collection_today.day;

  const prioritizedClusters = [...clusters].sort((a, b) => {
    const dayA = a.latest_seen_day || a.day || "";
    const dayB = b.latest_seen_day || b.day || "";
    if (dayA !== dayB) return dayB.localeCompare(dayA);
    const ratedA = a.evaluation || a.user_verdict ? 1 : 0;
    const ratedB = b.evaluation || b.user_verdict ? 1 : 0;
    return ratedA - ratedB;
  });
  const groupedClusters = new Map<string, SignalCluster[]>();
  const visibleClusters = prioritizedClusters.slice(0, renderLimit);
  for (const sig of visibleClusters) {
    const key = sig.latest_seen_day || sig.day || "未知日期";
    const group = groupedClusters.get(key);
    if (group) group.push(sig);
    else groupedClusters.set(key, [sig]);
  }
  const sortedDayGroups = [...groupedClusters.entries()].sort(([dayA], [dayB]) => dayB.localeCompare(dayA));

  const tabs: { id: DiscoverTab; label: string; count?: number }[] = [
    { id: "stream", label: "信号流", count: funnel?.signal_clusters },
    { id: "sources", label: "信源质量", count: sources.length || undefined },
    { id: "domains", label: "专题深挖" },
    { id: "probes", label: "问题追踪" },
  ];

  const hasRadarFilter = Boolean(domainFilter || sourceId || radarQuery || unratedOnly);

  return (
    <section className="discovery">
      <div className="v5-wb-frame">
        <aside className="v5-wb-rail" aria-label="发现雷达与筛选工具台">
          <div className="v5-wb-rail-title">
            <h2>发现雷达</h2>
            <RadarHeartbeat
              today={overview?.collection_today}
              loading={overviewLoading && !overview}
              automatic={overview ? Boolean(overview.value.collection.enabled && overview.value.collection.times.length > 0) : undefined}
              onOpenSources={() => setTab("sources")}
            />
          </div>

          <div className="v5-wb-rail-sep" />

          <div className="v5-wb-rail-sec">
            <div className="v5-wb-rail-head"><span>雷达视图</span></div>
            {tabs.map((item) => (
              <button
                type="button"
                key={item.id}
                className={`v5-wb-rail-item${tab === item.id ? " active" : ""}`}
                onClick={() => setTab(item.id)}
              >
                <span className="v5-wb-rail-label">{item.label}</span>
                {item.count !== undefined && (
                  <span className="v5-wb-rail-count v5-tabular">{item.count}</span>
                )}
              </button>
            ))}
          </div>

          {tab === "stream" && (
            <>
              <div className="v5-wb-rail-sep" />

              <div className="v5-wb-rail-sec">
                <div className="v5-wb-rail-head">
                  <span>按领域筛选</span>
                  {domainFilter && (
                    <button type="button" className="v5-wb-rail-act" onClick={() => setDomainFilter("")}>重置</button>
                  )}
                </div>
                <button
                  type="button"
                  className={`v5-wb-rail-item${!domainFilter ? " active" : ""}`}
                  onClick={() => setDomainFilter("")}
                >
                  <span className="v5-wb-rail-label">全部领域</span>
                  {funnel && <span className="v5-wb-rail-count v5-tabular">{funnel.signal_clusters}</span>}
                </button>
                {shownDomains.map((d) => {
                  const cnt = domainCounts.get(d);
                  return (
                    <button
                      type="button"
                      key={d}
                      className={`v5-wb-rail-item${domainFilter === d ? " active" : ""}`}
                      onClick={() => setDomainFilter(d)}
                    >
                      <span className="v5-wb-rail-label">{d}</span>
                      {cnt ? <span className="v5-wb-rail-count v5-tabular">{cnt}</span> : null}
                    </button>
                  );
                })}
                {moreDomains.length > 0 && (
                  <>
                    <button
                      type="button"
                      ref={moreAnchorRef}
                      className={`radar-rail-select${moreDomains.includes(domainFilter) ? " is-active" : ""}`}
                      aria-haspopup="listbox"
                      aria-expanded={moreOpen}
                      onClick={() => setMoreOpen((v) => !v)}
                    >
                      <span className="radar-rail-select-label">
                        {moreDomains.includes(domainFilter) ? domainFilter : `更多 ${moreDomains.length} 个领域`}
                      </span>
                      <ChevronDown size={13} aria-hidden="true" className={`radar-rail-select-chev${moreOpen ? " open" : ""}`} />
                    </button>
                    {moreOpen && moreMenuPos && (
                      <div className="radar-domain-menu" role="listbox" ref={moreMenuRef} style={moreMenuPos}>
                        {moreDomains.map((d) => {
                          const cnt = domainCounts.get(d);
                          const active = domainFilter === d;
                          return (
                            <button
                              type="button"
                              key={d}
                              role="option"
                              aria-selected={active}
                              className={`radar-domain-menu-item${active ? " active" : ""}`}
                              onClick={() => { setDomainFilter(d); setMoreOpen(false); }}
                            >
                              <span className="radar-domain-menu-name">{d}</span>
                              {cnt ? <span className="v5-wb-rail-count v5-tabular">{cnt}</span> : null}
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </>
                )}
              </div>

              <div className="v5-wb-rail-sep" />

              <div className="v5-wb-rail-sec">
                <div className="v5-wb-rail-head"><span>时间范围</span></div>
                {dateRangeOptions.map((opt) => (
                  <button
                    type="button"
                    key={opt.id}
                    className={`v5-wb-rail-item${dateRange === opt.id ? " active" : ""}`}
                    onClick={() => selectDateRange(opt.id)}
                  >
                    <span className="v5-wb-rail-label">{opt.label}</span>
                  </button>
                ))}
              </div>

              <div className="v5-wb-rail-sep" />

              <div className="v5-wb-rail-sec">
                <div className="v5-wb-rail-head"><span>按信源筛选</span></div>
                <select
                  className="radar-source-select"
                  style={{ width: "100%", maxWidth: "none" }}
                  aria-label="按知识源筛选信号"
                  value={sourceId}
                  onChange={(e) => setSourceId(e.target.value)}
                >
                  <option value="">全部信源</option>
                  {sources.map((s) => (
                    <option key={s.id} value={s.id}>{s.title}</option>
                  ))}
                </select>
              </div>




            </>
          )}

          {tab === "sources" && (
            <>
              <div className="v5-wb-rail-sep" />
              <button type="button" className="v5-btn primary" style={{ width: "100%", justifyContent: "center" }} onClick={() => openSettings("sources")}>
                <Plus size={14} aria-hidden="true" /> 新增信源
              </button>
            </>
          )}
        </aside>

        <div className="v5-wb-main">
          {tab === "stream" && (
            <div className="v5-wb-toolbar">
              <div className="v5-wb-toolbar-left">
                <button
                  type="button"
                  className={`v5-btn${pipelineOpen || stage !== "signals" ? " soft" : ""}`}
                  aria-expanded={pipelineOpen || stage !== "signals"}
                  title="展开或收起采集与 AI 萃取流水线"
                  onClick={() => setPipelineOpen((open) => !open)}
                >
                  <span className="v5-tabular">
                    采集与萃取漏斗（{dateRange === "today" ? "今日" : dateRange === "3d" ? "近 3 天" : dateRange === "7d" ? "近 7 天" : dateRange === "30d" ? "近 30 天" : "全部"}）· 待筛 {funnel ? funnel.unprocessed : "–"} / 精选 {funnel ? funnel.signal_clusters : "–"}
                  </span>
                  <ChevronDown size={13} aria-hidden="true" style={pipelineOpen || stage !== "signals" ? { transform: "rotate(180deg)" } : undefined} />
                </button>
                {stage === "signals" && hasRadarFilter && (
                  <button
                    type="button"
                    className="v5-chip"
                    onClick={() => {
                      setDomainFilter("");
                      setSourceId("");
                      setUnratedOnly(false);
                      setRadarQueryDraft("");
                      setRadarQuery("");
                    }}
                  >
                    清除筛选
                  </button>
                )}
              </div>

              <div className="v5-wb-toolbar-right">
                {stage === "signals" && (
                  <>
                    <form
                      className="radar-stream-search"
                      role="search"
                      onSubmit={(e) => {
                        e.preventDefault();
                        setRadarQuery(radarQueryDraft.trim());
                      }}
                    >
                      <input
                        value={radarQueryDraft}
                        maxLength={120}
                        onChange={(e) => setRadarQueryDraft(e.target.value)}
                        placeholder="筛选当前信号流…"
                        aria-label="筛选 AI 精选信号"
                      />
                      {(radarQueryDraft || radarQuery) && (
                        <button
                          type="button"
                          aria-label="清除搜索"
                          onClick={() => {
                            setRadarQueryDraft("");
                            setRadarQuery("");
                          }}
                        >
                          <X size={14} />
                        </button>
                      )}
                      <button type="submit" aria-label="应用筛选">
                        <Search size={14} />
                      </button>
                    </form>
                    <LayoutDensityToggle
                      ariaLabel="卡片列数"
                      value={layoutCols}
                      onChange={setLayoutCols}
                      options={[
                        { value: "1", label: "单列沉浸" },
                        { value: "2", label: "双列并排" },
                      ]}
                    />
                  </>
                )}
                <AiStopButton
                  className="v5-btn primary"
                  busy={screening.busy}
                  busyLabel={screening.collecting
                    ? (col?.running && col.cancelled
                      ? "正在停止…"
                      : col?.running && col.total > 0
                        ? `采集中 ${col.completed}/${col.total}`
                        : "采集中…")
                    : "AI 萃取中…"}
                  onStop={() => void screening.stop()}
                  onClick={() => void runPipeline(true)}
                  icon={<Sparkles size={13} aria-hidden="true" />}
                >
                  {canContinueScreening
                    ? "继续萃取"
                    : (funnel?.unprocessed ?? 0) > 0
                      ? `采集并萃取 (${funnel?.unprocessed})`
                      : "采集并萃取"}
                </AiStopButton>
              </div>
            </div>
          )}
      {tab === "stream" && stage === "raw_all" && (startupPending || startupNeedsAttention || (collected && startupSources.length > 0)) && (
        <Card title="信源首次试采">
          {(() => {
            const startupActive = startupSources.filter((s) => s.status === "active").length;
            const startupRetry = startupSources.filter((s) => s.startup_status === "retry" || s.startup_status === "failed").length;
            const summary = [
              startupActive > 0 ? `${startupActive} 已启用` : "",
              startupPending ? "后台试采进行中" : "",
              startupRetry > 0 ? `${startupRetry} 个来源待处理` : "",
            ].filter(Boolean).join(" · ");
            return (
              <>
                <button
                  type="button"
                  className={`workspace-note startup-fold${startupNeedsAttention ? " warn" : ""}`}
                  aria-expanded={startupOpen}
                  onClick={() => setStartupOpen((open) => !open)}
                >
                  <span>{summary || "来源首次试采状态"}</span>
                  <ChevronDown size={14} className={startupOpen ? "startup-fold-icon open" : "startup-fold-icon"} aria-hidden="true" />
                </button>
                {startupOpen && (
                  <div className="startup-fold-body">
                    <p className="workspace-note" role="status">
                      {startupPending ? "后台试采取得有效条目后会启用来源。" : "已启用来源的更新可直接阅读和收藏。"}
                      {startupPending && startupPolls.current >= 24 ? " 自动刷新已暂停，可点击下方按钮继续检查。" : ""}
                    </p>
                    {startupSources.map((source) => (
                      <p className="workspace-note" key={source.id}>
                        <strong>{source.title}</strong> · {source.status === "active" ? "已启用"
                          : source.status === "paused" ? "已停用" : source.startup_status && startupLabels[source.startup_status]}
                        {source.status !== "active" && source.startup_error ? ` · ${source.startup_error}` : ""}
                        {source.startup_next_attempt_at && source.startup_status === "retry"
                          ? ` · 下次尝试 ${discoveryDate(source.startup_next_attempt_at, overview?.value.timezone)}` : ""}
                      </p>
                    ))}
                    {((startupPending && startupPolls.current >= 24) || startupNeedsAttention) && (
                      <div className="workspace-actions" style={{ marginBottom: 0 }}>
                        {startupPending && startupPolls.current >= 24 && (
                          <button type="button" className="workspace-btn" onClick={() => { startupPolls.current = 0; refresh(); }}>
                            继续检查状态
                          </button>
                        )}
                        {startupNeedsAttention && (
                          <button type="button" className="workspace-btn" onClick={() => openSettings("sources")}>管理待试采来源</button>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </>
            );
          })()}
        </Card>
      )}

      {(() => {
        const recommend = overview?.jobs.recommend;
        const pendingSourceCount = overview?.source_suggestions?.length ?? recommend?.result.sources?.length ?? 0;
        const showRecommendBanner = Boolean(
          overview && (
            recommend?.running
            || recommend?.error
            || recommend?.result.budget_exhausted
            || pendingSourceCount > 0
          ),
        );
        if (!showRecommendBanner || !overview) return null;
        return (
          <div className="workspace-banner discovery-recommendation-notice" role="status">
            <span>
              {recommend?.running
                ? "正在自动寻找可补充的知识源。"
                : recommend?.error
                  ? `最近一次自动推荐失败：${recommend.error}`
                  : recommend?.result.budget_exhausted
                    ? "自动推荐等待模型预算恢复。"
                    : recommend?.finished_at
                      ? `自动推荐 · ${discoveryDate(recommend.finished_at, overview.value.timezone)} · ${pendingSourceCount} 个待确认来源。`
                      : `当前有 ${pendingSourceCount} 个待确认来源。`}
              {" "}推荐只生成候选，不会自动登记或启用。
            </span>
            <button type="button" className="workspace-btn" onClick={() => openSettings("sources")}>
              查看并更新来源
            </button>
          </div>
        );
      })()}

      {tab === "stream" && (pipelineOpen || stage !== "signals" || screening.busy || screeningAttention) && (
        <RadarCollection funnel={funnel} activeStage={stage} onSelectStage={chooseStage} dateRange={dateRange} onSelectRange={selectDateRange}>
          {(pipelineOpen || screening.busy || screeningAttention) && <ScreeningStatus {...screening} />}
        </RadarCollection>
      )}

      {(actionError || readError) && <p className="workspace-error" role="alert">{actionError || readError}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}

      {tab === "stream" && stage === "signals" && (
        <>
          {!visibleRadar && <p className="workspace-note" role="status">正在读取 AI 精选信号…</p>}
          {visibleRadar?.error && <p className="workspace-error" role="alert">{visibleRadar.error}</p>}
          {visibleRadar?.result && (clusters.length ? (
            <div className="radar-timeline">
              {sortedDayGroups.map(([dayKey, group]) => (
                <section key={dayKey} className="radar-day-section" aria-label={formatRelativeDay(dayKey, todayIso)}>
                  <header className="radar-day-divider">
                    <span className="radar-day-divider-label">{formatRelativeDay(dayKey, todayIso)}</span>
                    <span className="radar-day-divider-line" aria-hidden="true" />
                    <span className="radar-day-divider-count v5-tabular">{group.length} 条</span>
                  </header>
                  <div className={`radar-signal-grid${layoutCols === "2" ? " is-two-col" : ""}`}>
                    {group.map((sig) => (
                      <SignalCard
                        key={sig.id}
                        signal={sig}
                        onKept={(kind) => {
                          setNotice(kind === "paper" ? "PDF 原件已存入智库。" : "资料已收入智库。");
                          onChanged();
                        }}
                        onDismissed={handleDismissed}
                        onFeedback={(_v, effect, tasteRevision) => {
                          invalidateDiscoverCache();
                          if (tasteRevision) onTasteRevision?.(tasteRevision);
                          setRankingRefresh((value) => value + 1);
                          setNotice(effect);
                        }}
                        onOpenKnowledge={openKnowledge}
                      />
                    ))}
                  </div>
                </section>
              ))}
            </div>
          ) : (
            <Card title="当前筛选条件暂无 AI 精选信号">
              <Empty>
                {(funnel?.unprocessed ?? 0) > 0
                  ? `当前时间范围还有 ${funnel?.unprocessed} 条新采集动态尚未完成 AI 筛选，可点击下方或右上角「采集并萃取」处理。`
                  : "当前筛选条件下没有匹配的已提炼信号，可放宽时间范围或清除筛选条件。"}
              </Empty>
              <div className="workspace-actions" style={{ marginTop: 10 }}>
                {(funnel?.unprocessed ?? 0) > 0 && (
                  <AiStopButton
                    className="workspace-primary"
                    busy={screening.busy}
                    busyLabel="AI 萃取中…"
                    onStop={() => void screening.stop()}
                    onClick={() => void runPipeline(false)}
                    icon={<Sparkles size={14} aria-hidden="true" />}
                  >
                    AI 萃取
                  </AiStopButton>
                )}
                {hasRadarFilter && (
                  <button
                    type="button"
                    className="workspace-btn"
                    onClick={() => {
                      setDomainFilter("");
                      setSourceId("");
                      setUnratedOnly(false);
                      setRadarQueryDraft("");
                      setRadarQuery("");
                    }}
                  >
                    清除筛选条件
                  </button>
                )}
                <button type="button" className="workspace-btn" onClick={() => chooseStage("raw_all")}>
                  查看原始采集记录
                </button>
              </div>
            </Card>
          ))}
        </>
      )}

      {tab === "stream" && stage !== "signals" && (
        <div className="workspace-stack">
          <DiscoveryFeed
            domains={allDomains}
            sources={sources}
            sourceId={sourceId}
            changeSource={setSourceId}
            dateRange={dateRange}
            today={todayIso}
            stage={stage}
            unratedOnly={unratedOnly}
            onUnratedChange={setUnratedOnly}
            onChangeStage={chooseStage}
            refreshKey={version}
            feedRevision={feedRevision}
            manageSources={() => openSettings("sources")}
            onKept={(entry, kind) => {
              const title = entry.brief?.title || entry.title;
              setNotice(kind === "paper" ? `《${title}》的 PDF 原件已存入智库。` : `已将《${title}》自动锚定并收入智库。`);
              onChanged();
              refresh();
            }}
            onDismissed={handleCandidateDismissed}
            onFeedback={(_v, effect, tasteRevision) => {
              if (tasteRevision) onTasteRevision?.(tasteRevision);
              setNotice(effect);
              refresh();
            }}
            onOpenKnowledge={openKnowledge}
            onOpenSignals={() => chooseStage("signals")}
          />
        </div>
      )}

      {tab === "sources" && (
        <Card
          title="知识源与 30 日信噪比（SNR）唯一治理表"
          action={<button type="button" className="workspace-btn" onClick={() => openSettings("sources")}>高级设置</button>}
        >
          <p style={{ fontSize: 12.5, color: "var(--v5-muted)", marginBottom: 12 }}>
            将采集调度与 30 日信噪比合一管理；锁定权威源与 8 周低频源（&lt;3 条）受保护不被淘汰。
          </p>
          <div className="v5-table-wrap">
            <table className="v5-table">
              <thead>
                <tr>
                  <th>知识源</th>
                  <th>文章时间窗</th>
                  <th>状态与采集</th>
                  <th>30日捕获 / 精选</th>
                  <th>个人采纳</th>
                  <th>信噪比 SNR</th>
                  <th>健康评价</th>
                  <th style={{ textAlign: "right" }}>操作</th>
                </tr>
              </thead>
              <tbody className="v5-tabular">
                {sources.map((src) => {
                  const h = healthById.get(src.id);
                  const badge = h ? recLabels[h.recommendation] : null;
                  return (
                    <tr key={src.id}>
                      <td>
                        <strong>{src.title}</strong>
                        <div style={{ marginTop: 4 }}><SourceValueBadge health={h} /></div>
                        <div style={{ fontSize: 11, color: "var(--v5-muted)" }}>
                          {src.domain} · {adapterLabels[src.adapter]} · 每 {src.interval_hours}h
                        </div>
                        {src.last_error && <div style={{ fontSize: 11, color: "var(--v5-danger)" }}>{src.last_error}</div>}
                      </td>
                      <td>
                        {src.max_age_days
                          ? <span className="v5-badge mica">仅近 {src.max_age_days === 1 ? "24h" : `${src.max_age_days} 天`}</span>
                          : <span style={{ color: "var(--v5-muted)" }}>—</span>}
                      </td>
                      <td>
                        <SourceStatus source={src} />
                        <div style={{ fontSize: 11, color: "var(--v5-muted)", marginTop: 3 }}>
                          {src.last_run_at ? discoveryDate(src.last_run_at) : "未采集"}
                        </div>
                      </td>
                      <td>{h ? `${h.captured_30d} / ${h.selected_30d}` : `总 ${src.entry_count}`}</td>
                      <td>{h ? `${h.adopted_30d} 次` : "-"}</td>
                      <td>
                        {h && h.snr_pct !== null ? (
                          <div>
                            <strong style={{ color: h.snr_pct < 25 ? "var(--v5-danger)" : "var(--v5-mica-strong)" }}>
                              {h.snr_pct}%
                            </strong>
                            <div className="v5-progress-track" style={{ width: 64, height: 5, marginTop: 3 }}>
                              <div
                                className="v5-progress-fill"
                                style={{
                                  width: `${h.snr_pct}%`,
                                  background: h.snr_pct < 25 ? "var(--v5-danger)" : "var(--v5-mica)",
                                }}
                              />
                            </div>
                          </div>
                        ) : (
                          <span style={{ color: "var(--v5-muted)" }}>保护中</span>
                        )}
                      </td>
                      <td>
                        {badge ? <span className={`v5-badge ${badge.tone}`}>{badge.label}</span> : "-"}
                      </td>
                      <td style={{ textAlign: "right" }}>
                        <div style={{ display: "inline-flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
                          {src.status === "active" && (
                            <button
                              type="button"
                              className="v5-btn soft"
                              style={{ padding: "4px 9px", fontSize: 12.5 }}
                              disabled={Boolean(collecting)}
                              onClick={() => void collect(src)}
                            >
                            {collecting === src.id ? "采集中…" : "采集一次"}
                            </button>
                          )}
                          {(src.status === "active" || src.status === "paused") && (
                            <button
                              type="button"
                              className="v5-btn"
                              style={{ padding: "4px 9px", fontSize: 12.5 }}
                              onClick={() => void toggleSourceStatus(src)}
                            >
                              {src.status === "active" ? "暂停" : "启用"}
                            </button>
                          )}
                          <button
                            type="button"
                            className="v5-btn"
                            style={{ padding: "4px 9px", fontSize: 12.5 }}
                            onClick={() => {
                              setSourceId(src.id);
                              chooseStage("raw_all");
                              selectDateRange("all");
                              setTab("stream");
                            }}
                          >
                            线索 ({src.entry_count})
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
                {!sources.length && (
                  <tr>
                    <td colSpan={8} style={{ textAlign: "center", color: "var(--v5-muted)" }}>
                      暂无已登记的知识源
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {(tab === "domains" || tab === "probes") && (
        <DiscoveryFocus tab={tab} domains={domains} initialBranchId={initialBranchId} refreshKey={version} onChanged={onChanged} />
      )}

        </div>
      </div>

      {undoItem && (
        <div className="v5-undo-toast" role="status">
          <span>已标记没用并移出《{undoItem.title}》</span>
        </div>
      )}
    </section>
  );
}
