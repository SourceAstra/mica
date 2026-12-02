import { useEffect, useRef, useState } from "react";
import { Plus, Search, Sparkles, X } from "lucide-react";
import { api, message } from "./api";
import { DiscoveryFeed } from "./DiscoveryFeed";
import { DiscoveryFocus } from "./DiscoveryFocus";
import { adapterLabels, discoveryDate, formatRelativeDay, SourceStatus, SourceValueBadge } from "./discoveryDisplay";
import { RadarCollection } from "./RadarCollection";
import type { RadarPipelineStage } from "./RadarCollection";
import { SignalCard } from "./SignalCard";
import type {
  DiscoveryDateRange,
  DiscoveryFunnel,
  DiscoveryOverview,
  DiscoveryProcessingResult,
  FeedSource,
  Item,
  Output,
  RadarClustersResponse,
  SignalCluster,
  SourceHealthItem,
} from "./types";
import { Card, Empty, Tabs, WorkspacePageHeader } from "./ui";
import "./discovery.css";

type DiscoverTab = "stream" | "sources" | "domains" | "probes";

type RadarRead = {
  key: string;
  result: RadarClustersResponse | null;
  error: string;
};

const recLabels: Record<SourceHealthItem["recommendation"], { label: string; tone: "mica" | "info" | "warn" | "danger" }> = {
  core: { label: "核心供给", tone: "mica" },
  healthy: { label: "运行稳定", tone: "mica" },
  protected: { label: "受保护", tone: "info" },
  throttle: { label: "低信噪", tone: "danger" },
};

export function DiscoverView({
  domains,
  items,
  refreshKey,
  openKnowledge,
  openSettings,
  onChanged,
  onTasteRevision,
}: {
  domains: string[];
  items: Item[];
  refreshKey: number;
  openItem: (item: Item) => void;
  openOutput: (o: Output) => void;
  openKnowledge: (id: string) => void;
  openSettings: (section: "automation" | "sources") => void;
  onChanged: () => void;
  onTasteRevision?: (rev: number) => void;
}) {
  const [tab, setTab] = useState<DiscoverTab>("stream");
  const [stage, setStage] = useState<RadarPipelineStage>("signals");
  const [dateRange, setDateRange] = useState<DiscoveryDateRange>("7d");
  const [collectionDay, setCollectionDay] = useState("");
  const [sourceId, setSourceId] = useState("");
  const [sources, setSources] = useState<FeedSource[]>([]);
  const [health, setHealth] = useState<SourceHealthItem[]>([]);
  const [funnel, setFunnel] = useState<DiscoveryFunnel | null>(null);
  const [radarRead, setRadarRead] = useState<RadarRead | null>(null);
  const [domainFilter, setDomainFilter] = useState("");
  const [radarScope, setRadarScope] = useState<"discover" | "all">("discover");
  const [radarQueryDraft, setRadarQueryDraft] = useState("");
  const [radarQuery, setRadarQuery] = useState("");
  const [overview, setOverview] = useState<DiscoveryOverview | null>(null);
  const [overviewLoading, setOverviewLoading] = useState(true);
  const [analyzing, setAnalyzing] = useState(false);
  const [readError, setReadError] = useState("");
  const [actionError, setActionError] = useState("");
  const [notice, setNotice] = useState("");
  const [undoItem, setUndoItem] = useState<SignalCluster | null>(null);
  const [collecting, setCollecting] = useState("");
  const [collectAllBusy, setCollectAllBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const undoTimer = useRef<number | null>(null);
  const version = refreshKey + reload;
  const refresh = () => setReload((value) => value + 1);

  const radarQueryString = new URLSearchParams({
    scope: radarScope,
    domain: domainFilter,
    range: dateRange,
    day: collectionDay,
    source_id: sourceId,
    q: radarQuery,
  }).toString();
  const radarKey = `${version}:${radarQueryString}`;
  const visibleRadar = radarRead?.key === radarKey ? radarRead : null;
  const clusters = visibleRadar?.result?.clusters ?? [];

  const selectDateRange = (range: DiscoveryDateRange) => {
    setDateRange(range);
    setCollectionDay("");
  };

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setReadError("");
    void Promise.all([
      api<{ sources: FeedSource[] }>("/sources", { signal }),
      api<{ sources: SourceHealthItem[] }>("/sources/health", { signal }).catch(() => ({ sources: [] })),
    ])
      .then(([srcRes, healthRes]) => {
        if (signal.aborted) return;
        setSources(srcRes.sources);
        setHealth(healthRes.sources);
      })
      .catch((e) => {
        if (!signal.aborted) setReadError(message(e));
      });
    return () => controller.abort();
  }, [version]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setOverviewLoading(true);
    const funnelParams = new URLSearchParams({ range: dateRange, day: collectionDay }).toString();
    void Promise.all([
      api<DiscoveryOverview>("/settings/discovery", { signal }).catch(() => null),
      api<DiscoveryFunnel>(`/discovery/funnel?${funnelParams}`, { signal }).catch(() => null),
    ])
      .then(([overviewData, funnelData]) => {
        if (signal.aborted) return;
        setOverview(overviewData);
        setFunnel(funnelData);
      })
      .finally(() => {
        if (!signal.aborted) setOverviewLoading(false);
      });
    return () => controller.abort();
  }, [version, dateRange, collectionDay]);

  useEffect(() => {
    if (!overview?.jobs.screening?.running) return;
    const timer = window.setInterval(() => {
      refresh();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [overview?.jobs.screening?.running]);

  useEffect(() => {
    if (tab !== "stream" || stage !== "signals") return;
    const controller = new AbortController();
    const { signal } = controller;
    void api<RadarClustersResponse>(`/radar/clusters?${radarQueryString}`, { signal })
      .then((result) => {
        if (!signal.aborted) setRadarRead({ key: radarKey, result, error: "" });
      })
      .catch((e) => {
        if (!signal.aborted) setRadarRead({ key: radarKey, result: null, error: message(e) });
      });
    return () => controller.abort();
  }, [tab, stage, radarKey, radarQueryString]);

  useEffect(() => {
    return () => {
      if (undoTimer.current) window.clearTimeout(undoTimer.current);
    };
  }, []);

  const collectAllNow = async () => {
    if (collectAllBusy) return;
    setCollectAllBusy(true);
    setActionError("");
    setNotice("正在对全部启用信源重新采集最新信息…");
    try {
      const result = await api<{ sources: number; imported_count: number; failed_sources: number }>(
        "/discovery/collect",
        { method: "POST", body: "{}", timeoutMs: 300000 },
      );
      setNotice(
        `采集完成：${result.sources} 个信源共新增 ${result.imported_count} 条动态` +
          (result.failed_sources > 0 ? `（${result.failed_sources} 个信源失败，详见信源健康）` : "") +
          "。可在「② 待 AI 筛选」执行 AI 立即筛选。",
      );
    } catch (e) {
      setActionError(message(e));
    } finally {
      setCollectAllBusy(false);
      refresh();
      onChanged();
    }
  };

  const runAnalyzeNow = async () => {
    if (analyzing) return;
    setAnalyzing(true);
    setActionError("");
    setNotice("");
    try {
      const result = await api<DiscoveryProcessingResult>("/discovery/process", {
        method: "POST",
        body: "{}",
        timeoutMs: 1200000,
      });
      await api("/briefing/refresh", { method: "POST", body: "{}" }).catch(() => null);
      if (result.error) {
        setActionError(result.error);
      } else if (result.waiting_for_model) {
        setNotice("尚未配置或启用可用的筛选模型，仅完成了本地规则整理；请在「设置 → 模型与预算」配置模型。");
      } else if (!result.started && result.running) {
        setNotice("后台 AI 筛选任务正在运行中，请稍候片刻查看最新结果。");
      } else if (!result.started) {
        setNotice(
          result.reason === "retry_limit"
            ? "今日后台筛选重试已达上限，请检查模型配置后重试。"
            : "后台筛选处于退避等待中，请稍后再试。",
        );
      } else {
        setNotice(
          `AI 筛选完成：共处理 ${result.processed ?? 0} 条，通过 ${result.generated ?? 0} 条，过滤 ${result.filtered ?? 0} 条，已刷新信号流。`,
        );
      }
      refresh();
      onChanged();
    } catch (e) {
      setActionError(message(e));
    } finally {
      setAnalyzing(false);
    }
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

  const handleDismissed = (cluster: SignalCluster, effect: string, tasteRevision?: number) => {
    if (tasteRevision) onTasteRevision?.(tasteRevision);
    setRadarRead((current) => current?.result ? {
      ...current,
      result: { ...current.result, clusters: current.result.clusters.filter((c) => c.id !== cluster.id) },
    } : current);
    setNotice(effect);
    setUndoItem(cluster);
    if (undoTimer.current) window.clearTimeout(undoTimer.current);
    undoTimer.current = window.setTimeout(() => setUndoItem(null), 4500);
  };

  const handleUndo = async () => {
    if (!undoItem) return;
    const target = undoItem;
    setUndoItem(null);
    try {
      const res = await api<{ taste_revision?: number }>(`/signals/${encodeURIComponent(target.id)}/restore`, { method: "POST", body: "{}" });
      if (res.taste_revision) onTasteRevision?.(res.taste_revision);
      setNotice(`已恢复《${target.title}》。`);
      refresh();
    } catch (e) {
      setActionError(message(e));
    }
  };

  const healthById = new Map(health.map((h) => [h.source_id, h]));
  const allDomains = [...new Set([...domains, ...sources.map((s) => s.domain)])];
  const radarDomainChoices = [...new Set([...allDomains, ...clusters.map((c) => c.domain), ...(domainFilter ? [domainFilter] : [])])];
  const todayIso = funnel?.today || overview?.collection_today.day;

  const groupedClusters = new Map<string, SignalCluster[]>();
  for (const sig of clusters) {
    const key = sig.latest_seen_day || sig.day || "未知日期";
    const group = groupedClusters.get(key);
    if (group) group.push(sig);
    else groupedClusters.set(key, [sig]);
  }
  const sortedDayGroups = [...groupedClusters.entries()].sort(([dayA], [dayB]) => dayB.localeCompare(dayA));

  const tabs: { id: DiscoverTab; label: string; count?: number }[] = [
    { id: "stream", label: "信息流", count: funnel?.signal_clusters },
    { id: "sources", label: "信源与信噪比" },
    { id: "domains", label: "领域与关注" },
    { id: "probes", label: "问题探针" },
  ];

  const hasRadarFilter = Boolean(domainFilter || sourceId || radarQuery);

  return (
    <section className="discovery">
      <WorkspacePageHeader
        title="发现"
        navigation={<Tabs id="discovery" className="workspace-tabs-line" label="发现视图" active={tab} onChange={setTab} items={tabs} />}
        actions={
          <>
            <button type="button" className="workspace-primary" onClick={() => openSettings("sources")}>
              <Plus size={15} aria-hidden="true" /> 新增信源
            </button>
          </>
        }
      />

      {overview?.jobs.recommend && (
        overview.jobs.recommend.running
        || Boolean(overview.jobs.recommend.error)
        || Boolean(overview.jobs.recommend.result.budget_exhausted)
        || (overview.jobs.recommend.result.sources?.length ?? 0) > 0
      ) && (
        <div className="workspace-banner discovery-recommendation-notice" role="status">
          <span>
            {overview.jobs.recommend.running
              ? "正在自动寻找可补充的知识源。"
              : overview.jobs.recommend.error
                ? `最近一次自动推荐失败：${overview.jobs.recommend.error}`
                : overview.jobs.recommend.result.budget_exhausted
                  ? "自动推荐等待模型预算恢复。"
                  : `自动推荐${overview.jobs.recommend.finished_at ? ` · ${discoveryDate(overview.jobs.recommend.finished_at, overview.value.timezone)}` : ""} · ${overview.jobs.recommend.result.sources?.length ?? 0} 个待确认来源。`}
            {" "}推荐只生成候选，不会自动登记或启用。
          </span>
          <button type="button" className="workspace-btn" onClick={() => openSettings("sources")}>
            查看并更新来源
          </button>
        </div>
      )}

      {tab === "stream" && (
        <RadarCollection
          today={overview?.collection_today}
          funnel={funnel}
          loading={overviewLoading}
          automatic={overview ? Boolean(overview.value.collection.enabled && overview.value.collection.time) : undefined}
          analyzing={analyzing}
          screeningRunning={overview?.jobs.screening?.running}
          dateRange={dateRange}
          day={collectionDay}
          activeStage={stage}
          onSelectRange={selectDateRange}
          onSelectDay={setCollectionDay}
          onSelectStage={setStage}
          onOpenSources={() => setTab("sources")}
          onAnalyzeNow={() => void runAnalyzeNow()}
          onCollectNow={() => void collectAllNow()}
          collecting={collectAllBusy}
        />
      )}

      {(actionError || readError) && <p className="workspace-error" role="alert">{actionError || readError}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}

      {tab === "stream" && stage === "signals" && (
        <div className="workspace-stack">
          <div className="radar-stream-toolbar">
            <div className="v5-channel-scroll">
              <button type="button" className={`v5-chip${!domainFilter ? " active" : ""}`} onClick={() => setDomainFilter("")}>
                全部领域
              </button>
              {radarDomainChoices.map((d) => (
                <button type="button" key={d} className={`v5-chip${domainFilter === d ? " active" : ""}`} onClick={() => setDomainFilter(d)}>
                  {d}
                </button>
              ))}
            </div>

            <div className="radar-stream-controls">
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
                  placeholder="搜索信号标题或理由"
                  aria-label="搜索 AI 精选信号"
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
                <button type="submit" aria-label="应用搜索">
                  <Search size={15} />
                </button>
              </form>

              <select
                className="radar-source-select"
                aria-label="按知识源筛选信号"
                value={sourceId}
                onChange={(e) => setSourceId(e.target.value)}
              >
                <option value="">全部信源</option>
                {sources.map((s) => (
                  <option key={s.id} value={s.id}>{s.title}</option>
                ))}
              </select>

              <div className="radar-scope-switch" role="group" aria-label="信号范围">
                <button
                  type="button"
                  aria-pressed={radarScope === "discover"}
                  onClick={() => setRadarScope("discover")}
                  title="仅看未进入今日简报头条的候补与探索信号"
                >
                  候补与探索
                </button>
                <button
                  type="button"
                  aria-pressed={radarScope === "all"}
                  onClick={() => setRadarScope("all")}
                  title="查看包含头条在内的全部信号"
                >
                  全部信号
                </button>
              </div>
            </div>
          </div>

          {!visibleRadar && <p className="workspace-note" role="status">正在读取 AI 精选信号…</p>}
          {visibleRadar?.error && <p className="workspace-error" role="alert">{visibleRadar.error}</p>}
          {visibleRadar?.result && (clusters.length ? (
            <>
              <div className="v5-pulse-strip v5-tabular">
                <span>
                  共 <strong>{clusters.length}</strong> 条
                  {radarScope === "discover" ? "候补与探索信号（已排除今日简报头条）" : "AI 精选信号（含头条）"}
                </span>
                <span className="v5-swipe-hint">左滑剔除</span>
              </div>
              <div className="radar-timeline">
                {sortedDayGroups.map(([dayKey, group]) => (
                  <section key={dayKey} className="radar-day-section" aria-label={formatRelativeDay(dayKey, todayIso)}>
                    <header className="radar-day-divider">
                      <span className="radar-day-divider-label">{formatRelativeDay(dayKey, todayIso)}</span>
                      <span className="radar-day-divider-line" aria-hidden="true" />
                      <span className="radar-day-divider-count v5-tabular">{group.length} 条</span>
                    </header>
                    <div className="radar-signal-grid">
                      {group.map((sig) => (
                        <SignalCard
                          key={sig.id}
                          signal={sig}
                          onKept={(kind) => {
                            setNotice(kind === "paper" ? `已收藏《${sig.title}》的 PDF 原件。` : `已将《${sig.title}》自动锚定并收入智库。`);
                            onChanged();
                          }}
                          onDismissed={handleDismissed}
                          onFeedback={(_v, effect, tasteRevision) => {
                            if (tasteRevision) onTasteRevision?.(tasteRevision);
                            setNotice(effect);
                          }}
                          onOpenKnowledge={openKnowledge}
                        />
                      ))}
                    </div>
                  </section>
                ))}
              </div>
            </>
          ) : (
            <Card title={radarScope === "discover" && !hasRadarFilter ? "当前范围的候补信号已全部进入今日简报或尚未生成" : "当前筛选条件暂无 AI 精选信号"}>
              <Empty>
                {(funnel?.unprocessed ?? 0) > 0
                  ? `当前时间范围还有 ${funnel?.unprocessed} 条新采集动态尚未完成 AI 筛选，你可以立即触发筛选，或点击上方「② 待 AI 筛选」查看原文。`
                  : radarScope === "discover" && !hasRadarFilter
                    ? "你可以切换为「全部信号」查看包含头条在内的已提炼信号，或点击上方漏斗进入「① 原始采集」查看全部记录。"
                    : "当前筛选条件下没有匹配的已提炼信号，可放宽时间范围或清除筛选条件。"}
              </Empty>
              <div className="workspace-actions" style={{ marginTop: 10 }}>
                {(funnel?.unprocessed ?? 0) > 0 && (
                  <button type="button" className="workspace-primary" disabled={analyzing} onClick={() => void runAnalyzeNow()}>
                    <Sparkles size={14} aria-hidden="true" /> {analyzing ? "AI 筛选中…" : `AI 立即筛选 (${funnel?.unprocessed})`}
                  </button>
                )}
                {radarScope === "discover" && (
                  <button type="button" className="workspace-btn" onClick={() => setRadarScope("all")}>
                    查看含头条的全部信号
                  </button>
                )}
                {hasRadarFilter && (
                  <button
                    type="button"
                    className="workspace-btn"
                    onClick={() => {
                      setDomainFilter("");
                      setSourceId("");
                      setRadarQueryDraft("");
                      setRadarQuery("");
                    }}
                  >
                    清除筛选条件
                  </button>
                )}
                <button type="button" className="workspace-btn" onClick={() => setStage("raw_all")}>
                  查看原始采集记录
                </button>
              </div>
            </Card>
          ))}
        </div>
      )}

      {tab === "stream" && stage !== "signals" && (
        <div className="workspace-stack">
          {stage === "unprocessed" && (funnel?.unprocessed ?? 0) > 0 && (
            <div className="radar-unprocessed-banner">
              <span>
                以下 <strong>{funnel?.unprocessed}</strong> 条为从知识源同步回来的原始动态，尚未经 AI 筛选与提炼（每日定时处理一次，或点击右侧按钮立即萃取）。
              </span>
              <button
                type="button"
                className="workspace-primary"
                disabled={analyzing || Boolean(overview?.jobs.screening?.running)}
                onClick={() => void runAnalyzeNow()}
              >
                <Sparkles size={14} aria-hidden="true" />
                {analyzing || overview?.jobs.screening?.running ? "AI 筛选中…" : "AI 立即筛选"}
              </button>
            </div>
          )}

          <DiscoveryFeed
            domains={allDomains}
            sources={sources}
            sourceId={sourceId}
            changeSource={setSourceId}
            dateRange={dateRange}
            day={collectionDay}
            today={todayIso}
            stage={stage}
            onChangeStage={setStage}
            refreshKey={version}
            manageSources={() => openSettings("sources")}
            onKept={(entry, kind) => {
              const title = entry.brief?.title || entry.title;
              setNotice(kind === "paper" ? `已收藏《${title}》的 PDF 原件。` : `已将《${title}》自动锚定并收入智库。`);
              onChanged();
            }}
            onOpenKnowledge={openKnowledge}
            onOpenSignals={() => {
              setRadarScope("all");
              setStage("signals");
            }}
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
                              setStage("raw_all");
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
                    <td colSpan={7} style={{ textAlign: "center", color: "var(--v5-muted)" }}>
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
        <DiscoveryFocus tab={tab} domains={domains} items={items} refreshKey={version} onChanged={onChanged} />
      )}

      {undoItem && (
        <div className="v5-undo-toast" role="status">
          <span>已剔除《{undoItem.title}》</span>
          <button type="button" onClick={() => void handleUndo()}>
            撤销
          </button>
        </div>
      )}
    </section>
  );
}
