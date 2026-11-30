import { useEffect, useRef, useState } from "react";
import { Clock3, Plus, RefreshCw, Search, X } from "lucide-react";
import { api, message } from "./api";
import { DiscoveryFeed } from "./DiscoveryFeed";
import type { RawFeedStatus } from "./DiscoveryFeed";
import { DiscoveryFocus } from "./DiscoveryFocus";
import { adapterLabels, discoveryDate, formatRelativeDay, SourceStatus } from "./discoveryDisplay";
import { RadarCollection } from "./RadarCollection";
import type { RadarPipelineStage } from "./RadarCollection";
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
import { Card, Empty, Tabs, WorkspacePageHeader } from "./ui";
import "./discovery.css";

type DiscoverTab = "radar" | "candidates" | "sources" | "domains" | "probes";

type RadarRead = {
  key: string;
  result: RadarClustersResponse | null;
  error: string;
};

const recLabels: Record<SourceHealthItem["recommendation"], { label: string; tone: "mica" | "info" | "warn" | "danger" }> = {
  core: { label: "核心高价值源", tone: "mica" },
  healthy: { label: "健康运行", tone: "mica" },
  protected: { label: "锁定 / 低频保护", tone: "info" },
  throttle: { label: "建议暂停降噪", tone: "danger" },
};

export function DiscoverView({
  domains,
  items,
  refreshKey,
  openKnowledge,
  openSettings,
  onChanged,
}: {
  domains: string[];
  items: Item[];
  refreshKey: number;
  openItem: (item: Item) => void;
  openOutput: (o: Output) => void;
  openKnowledge: (id: string) => void;
  openSettings: (section: "automation" | "sources") => void;
  onChanged: () => void;
}) {
  const [tab, setTab] = useState<DiscoverTab>("radar");
  const [dateRange, setDateRange] = useState<DiscoveryDateRange>("7d");
  const [collectionDay, setCollectionDay] = useState("");
  const [rawStatus, setRawStatus] = useState<RawFeedStatus>("all");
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
  const [runStatusOpen, setRunStatusOpen] = useState(false);
  const [readError, setReadError] = useState("");
  const [actionError, setActionError] = useState("");
  const [notice, setNotice] = useState("");
  const [undoItem, setUndoItem] = useState<SignalCluster | null>(null);
  const [collecting, setCollecting] = useState("");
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

  const selectDay = (day: string) => {
    setCollectionDay(day);
  };

  const activePipelineStage: RadarPipelineStage | "none" =
    tab === "radar"
      ? "signals"
      : tab === "candidates"
        ? rawStatus === "unprocessed"
          ? "unprocessed"
          : rawStatus === "filtered"
            ? "filtered"
            : "raw_all"
        : "none";

  const handleSelectStage = (stage: RadarPipelineStage) => {
    if (stage === "signals") {
      setTab("radar");
      return;
    }
    if (stage === "unprocessed") setRawStatus("unprocessed");
    else if (stage === "filtered") setRawStatus("filtered");
    else setRawStatus("all");
    setTab("candidates");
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
    if (tab !== "radar") return;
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
  }, [tab, radarKey, radarQueryString]);

  useEffect(() => {
    return () => {
      if (undoTimer.current) window.clearTimeout(undoTimer.current);
    };
  }, []);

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

  const handleDismissed = (cluster: SignalCluster, effect: string) => {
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
      await api(`/signals/${encodeURIComponent(target.id)}/restore`, { method: "POST", body: "{}" });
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
    const key = sig.day || "未知日期";
    const group = groupedClusters.get(key);
    if (group) group.push(sig);
    else groupedClusters.set(key, [sig]);
  }
  const sortedDayGroups = [...groupedClusters.entries()].sort(([dayA], [dayB]) => dayB.localeCompare(dayA));

  const tabs: { id: DiscoverTab; label: string; count?: number }[] = [
    { id: "radar", label: "画像精选信号", count: funnel?.signal_clusters },
    { id: "candidates", label: "原始采集流水", count: funnel?.raw_total },
    { id: "sources", label: "信源与信噪比" },
    { id: "domains", label: "领域与关注" },
    { id: "probes", label: "问题探针" },
  ];

  const hasRadarFilter = Boolean(domainFilter || sourceId || radarQuery);

  return (
    <section className="discovery">
      <WorkspacePageHeader
        title="雷达"
        description="区分「知识源原始采集」与「按认知画像分析提纯」的完整雷达视图。"
        navigation={<Tabs id="discovery" className="workspace-tabs-line" label="雷达" active={tab} onChange={setTab} items={tabs} />}
        actions={
          <>
            <button type="button" className="workspace-btn" onClick={refresh} disabled={overviewLoading}>
              <RefreshCw size={15} aria-hidden="true" /> 刷新
            </button>
            <button type="button" className="workspace-btn" aria-expanded={runStatusOpen} onClick={() => setRunStatusOpen((v) => !v)}>
              <Clock3 size={15} aria-hidden="true" /> 调度
            </button>
            <button type="button" className="workspace-primary" onClick={() => openSettings("sources")}>
              <Plus size={15} aria-hidden="true" /> 新增信源
            </button>
          </>
        }
      />

      <RadarCollection
        today={overview?.collection_today}
        funnel={funnel}
        loading={overviewLoading}
        automatic={overview?.value.collection.enabled}
        dateRange={dateRange}
        day={collectionDay}
        activeStage={activePipelineStage}
        onSelectRange={selectDateRange}
        onSelectDay={selectDay}
        onSelectStage={handleSelectStage}
        onOpenSchedule={() => setRunStatusOpen((v) => !v)}
      />

      {runStatusOpen && overview && (
        <section className="settings-panel workspace-stack" style={{ marginBottom: 14 }} aria-label="调度状态">
          <div className="discovery-run-status">
            <dl>
              <div>
                <dt>主动采集（仅抓回原文线索）</dt>
                <dd>{!overview.value.collection.enabled ? "已暂停" : overview.value.collection.time || "按源间隔"}</dd>
                <dd className="workspace-note">
                  {overview.last_collection
                    ? `${discoveryDate(overview.last_collection.last_run_at, overview.value.timezone)} · ${overview.last_collection.title}`
                    : "暂无采集记录"}
                </dd>
              </div>
              <div>
                <dt>画像分析与提纯</dt>
                <dd>{overview.value.screening.enabled ? `每日 ${overview.value.screening.time}` : "已暂停"}</dd>
                <dd className="workspace-note">
                  {overview.jobs.screening?.running
                    ? "正在处理中"
                    : overview.jobs.screening?.error || `最近已处理 ${overview.jobs.screening?.result.processed ?? 0} 条`}
                </dd>
              </div>
            </dl>
          </div>
        </section>
      )}

      {(actionError || readError) && <p className="workspace-error" role="alert">{actionError || readError}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}

      {tab === "radar" && (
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
                  aria-label="搜索画像精选信号"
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
                  title="查看包含今日头条在内的全部信号"
                >
                  全部信号
                </button>
              </div>
            </div>
          </div>

          {!visibleRadar && <p className="workspace-note" role="status">正在读取画像精选信号…</p>}
          {visibleRadar?.error && <p className="workspace-error" role="alert">{visibleRadar.error}</p>}
          {visibleRadar?.result && (clusters.length ? (
            <>
              <div className="v5-pulse-strip v5-tabular">
                <span>
                  共 <strong>{clusters.length}</strong> 条
                  {radarScope === "discover" ? "候补与探索信号（已排除今日简报头条）" : "画像精选信号（含头条）"}
                </span>
                <span className="v5-swipe-hint">右滑入智库 · 左滑剔除</span>
              </div>
              <div className="radar-timeline">
                {sortedDayGroups.map(([dayKey, group]) => (
                  <section key={dayKey} className="radar-day-section" aria-label={formatRelativeDay(dayKey, todayIso)}>
                    <header className="radar-day-divider">
                      <span className="radar-day-divider-label">{formatRelativeDay(dayKey, todayIso)}</span>
                      <span className="radar-day-divider-line" aria-hidden="true" />
                      <span className="radar-day-divider-count v5-tabular">{group.length} 条</span>
                    </header>
                    <div className="v5-stack" style={{ maxWidth: 960 }}>
                      {group.map((sig) => (
                        <SignalCard
                          key={sig.id}
                          signal={sig}
                          onKept={() => {
                            setNotice(`✓ 已将《${sig.title}》自动锚定并收入智库。`);
                            onChanged();
                            refresh();
                          }}
                          onDismissed={handleDismissed}
                          onFeedback={(_v, effect) => setNotice(effect)}
                          onOpenKnowledge={openKnowledge}
                        />
                      ))}
                    </div>
                  </section>
                ))}
              </div>
            </>
          ) : (
            <Card title={radarScope === "discover" && !hasRadarFilter ? "当前范围的候补信号已全部进入今日简报或尚未生成" : "当前筛选条件暂无画像精选信号"}>
              <Empty>
                {radarScope === "discover" && !hasRadarFilter
                  ? "你可以切换为「全部信号」查看包含头条在内的已分析信号，或在「原始采集流水」查看刚采集的原文线索与过滤明细。"
                  : "当前筛选条件下没有匹配的已分析信号，可放宽时间范围、清除筛选条件，或到「原始采集流水」核查未分析/被过滤条目。"}
              </Empty>
              <div className="workspace-actions" style={{ marginTop: 10 }}>
                {radarScope === "discover" && (
                  <button type="button" className="workspace-primary" onClick={() => setRadarScope("all")}>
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
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() => {
                    setRawStatus("all");
                    setTab("candidates");
                  }}
                >
                  查看原始采集流水
                </button>
              </div>
            </Card>
          ))}
        </div>
      )}

      {tab === "candidates" && (
        <DiscoveryFeed
          domains={allDomains}
          sources={sources}
          sourceId={sourceId}
          changeSource={setSourceId}
          dateRange={dateRange}
          day={collectionDay}
          today={todayIso}
          status={rawStatus}
          onChangeStatus={setRawStatus}
          refreshKey={version}
          manageSources={() => openSettings("sources")}
          onKept={(_item, entry) => {
            setNotice(`✓ 已将《${entry.brief?.title || entry.title}》自动锚定并收入智库 (L2)。`);
            onChanged();
          }}
          onOpenKnowledge={openKnowledge}
          onOpenSignals={() => {
            setRadarScope("all");
            setTab("radar");
          }}
        />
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
                        <div style={{ fontSize: 11.5, color: "var(--v5-muted)" }}>
                          {src.domain} · {adapterLabels[src.adapter]} · 每 {src.interval_hours}h
                        </div>
                        {src.last_error && <div style={{ fontSize: 11.5, color: "var(--v5-danger)" }}>{src.last_error}</div>}
                      </td>
                      <td>
                        <SourceStatus source={src} />
                        <div style={{ fontSize: 11.5, color: "var(--v5-muted)", marginTop: 3 }}>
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
                              style={{ padding: "4px 9px", fontSize: 12 }}
                              disabled={Boolean(collecting)}
                              onClick={() => void collect(src)}
                            >
                              {collecting === src.id ? "采集中…" : "采集"}
                            </button>
                          )}
                          {(src.status === "active" || src.status === "paused") && (
                            <button
                              type="button"
                              className="v5-btn"
                              style={{ padding: "4px 9px", fontSize: 12 }}
                              onClick={() => void toggleSourceStatus(src)}
                            >
                              {src.status === "active" ? "暂停" : "启用"}
                            </button>
                          )}
                          <button
                            type="button"
                            className="v5-btn"
                            style={{ padding: "4px 9px", fontSize: 12 }}
                            onClick={() => {
                              setSourceId(src.id);
                              setRawStatus("all");
                              selectDateRange("all");
                              setTab("candidates");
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
