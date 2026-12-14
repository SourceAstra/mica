import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  AlertTriangle,
  ChevronRight,
  Compass,
  Download,
  HelpCircle,
  Layers,
  PenLine,
} from "lucide-react";
import { api, date, kinds, message } from "./api";
import { formatPublishedDate, formatRelativeDay, publicationDateLabel } from "./discoveryDisplay";
import { invalidateDiscoverCache } from "./DiscoverView";
import { SignalCard } from "./SignalCard";
import { SleepLearningSummary } from "./SleepLearningSummary";
import type {
  ColumnSubtopic,
  DailyBriefingResponse,
  DiscoveryQuerySuggestion,
  FeedSource,
  Output,
  SignalCluster,
  VaultTopicCluster,
} from "./types";
import { Card, Empty, StatusPill } from "./ui";
import { useScreeningStatus } from "./useScreeningStatus";
import type { WorkspaceRoute } from "./WorkspaceShell";

export function TodayView({
  profileTaskTitle,
  profileTaskQuestion,
  domains,
  domain,
  setDomain,
  refreshKey,
  onTasteRevision,
  openKnowledge,
  openOutput,
  openInbox,
  openProfile,
  openTaste,
  openTuning,
  openLibraryColumn,
  go,
  refresh,
}: {
  profileTaskTitle: string;
  profileTaskQuestion: string;
  domains: string[];
  domain: string;
  setDomain: (d: string) => void;
  refreshKey: number;
  onTasteRevision: (rev: number) => void;
  openKnowledge: (id: string) => void;
  openOutput: (o: Output) => void;
  openInbox: () => void;
  openProfile: (suggestion?: DiscoveryQuerySuggestion) => void;
  openTaste: () => void;
  openTuning?: () => void;
  openLibraryColumn?: (domain: string) => void;
  go: (r: WorkspaceRoute) => void;
  refresh: () => void;
}) {
  const [briefing, setBriefing] = useState<DailyBriefingResponse | null>(null);
  const [signals, setSignals] = useState<SignalCluster[]>([]);
  const [columnClusters, setColumnClusters] = useState<VaultTopicCluster[]>([]);
  const [recentOutputs, setRecentOutputs] = useState<Output[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [undoItem, setUndoItem] = useState<{ cluster: SignalCluster; effect: string } | null>(null);
  const [probeDraft, setProbeDraft] = useState("");
  const [probeBusy, setProbeBusy] = useState(false);
  const [startupStats, setStartupStats] = useState<{ total: number; done: number; running: number } | null>(null);
  const undoTimer = useRef<number | null>(null);
  const screening = useScreeningStatus({ refreshKey });

  const loadBriefing = (signal?: AbortSignal) => {
    setLoading(true);
    setError("");
    const qs = new URLSearchParams({ domain, unrated_only: "0" });
    Promise.all([
      api<DailyBriefingResponse>(`/briefing/today?${qs}`, { signal }),
      api<{ clusters: VaultTopicCluster[] }>("/library/clusters?limit=16&include_archive=0", { signal }).catch(
        () => ({ clusters: [] as VaultTopicCluster[] }),
      ),
      api<{ outputs: Output[] }>("/outputs?offset=0", { signal }).catch(
        () => ({ outputs: [] as Output[] }),
      ),
    ])
      .then(([res, clRes, outRes]) => {
        if (signal?.aborted) return;
        setBriefing(res);
        setSignals(res.signals || []);
        setColumnClusters(clRes.clusters || []);
        setRecentOutputs(outRes.outputs || []);
        if (res.taste_revision != null) onTasteRevision(res.taste_revision);
      })
      .catch((e) => {
        if (!signal?.aborted) setError(message(e));
      })
      .finally(() => {
        if (!signal?.aborted) setLoading(false);
      });
  };

  useEffect(() => {
    const controller = new AbortController();
    loadBriefing(controller.signal);
    return () => controller.abort();
  }, [domain, refreshKey, screening.completion]);

  useEffect(() => {
    if (loading || signals.some((s) => (s.latest_seen_day || s.day || "") === briefing?.day)) return;
    let alive = true;
    const syncStartups = () => {
      void api<{ sources: FeedSource[] }>("/sources")
        .then(({ sources }) => {
          if (!alive) return;
          const startups = sources.filter((s) => s.startup_status);
          const running = startups.filter((s) => ["queued", "running", "retry"].includes(s.startup_status || "")).length;
          const done = startups.filter((s) => s.startup_status === "complete").length;
          setStartupStats(startups.length ? { total: startups.length, done, running } : null);
          if (running === 0 && startups.length > 0) loadBriefing();
        })
        .catch(() => {});
    };
    syncStartups();
    const timer = window.setInterval(() => {
      if (!document.hidden && (startupStats?.running ?? 0) > 0) syncStartups();
    }, 6000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [loading, briefing?.day, startupStats?.running]);

  useEffect(() => {
    return () => {
      if (undoTimer.current) window.clearTimeout(undoTimer.current);
    };
  }, []);

  const handleDismissed = (cluster: SignalCluster, effect: string, rev?: number) => {
    if (rev) onTasteRevision(rev);
    setSignals((prev) => prev.filter((s) => s.id !== cluster.id));
    setUndoItem({ cluster, effect });
    if (undoTimer.current) window.clearTimeout(undoTimer.current);
    undoTimer.current = window.setTimeout(() => setUndoItem(null), 4500);
  };

  const addQuickProbe = async (e: FormEvent) => {
    e.preventDefault();
    const clean = probeDraft.trim();
    if (!clean) return;
    setProbeBusy(true);
    setError("");
    try {
      await api("/questions", {
        method: "POST",
        body: JSON.stringify({
          text: clean,
          keyword: clean,
          domain: domain || domains[0] || "",
          origin: "user",
        }),
      });
      setProbeDraft("");
      setToast(`已添加问题追踪「${clean}」，命中后将推送至头条流。`);
      loadBriefing();
    } catch (err) {
      setError(message(err));
    } finally {
      setProbeBusy(false);
    }
  };

  const exportMarkdown = () => {
    if (!briefing) return;
    const lines = [
      `# Mica 今日高价值智库流 · ${briefing.day}`,
      "",
      `> 扫描 ${briefing.funnel.scanned_sources} 源 · ${briefing.funnel.raw_candidates} 动态 → 过滤 ${briefing.funnel.noise_filtered_pct}% 噪音 → 提纯 ${signals.length} 条一手高价值信息`,
      "",
      "## 今日态势综述", briefing.synthesis, "",
      "## 高价值信息",
      ...signals.flatMap((s, idx) => {
        const primary = s.members.find((m) => m.is_primary === 1) || s.members[0];
        const publicationMember = primary?.published_at ? primary : s.members.find((m) => m.published_at);
        const pub = formatPublishedDate(publicationMember?.published_at);
        const publishedLabel = publicationDateLabel(publicationMember?.adapter, publicationMember?.publication_date_source);
        return [
          `### ${idx + 1}. ${s.title}（价值分 ${s.score}）`,
          ...(pub ? [`- **${publicationMember?.adapter === "openalex" ? publishedLabel : "发表日期"}**：${pub.label}`] : []),
          ...(pub && publicationMember?.publication_date_source ? [`- [日期依据](${publicationMember.publication_date_source})`] : []),
          `- **Why You**：${s.why_you}`,
          `- **核心增量**：${s.summary}`,
          ...s.members.map((m) => `- 一手来源：[${m.source_title}](${m.url})`),
          "",
        ];
      }),
    ];
    const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `mica-briefing-${briefing.day}.md`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const todayStats = briefing?.today_stats;
  const sortUnratedFirst = (items: SignalCluster[]) =>
    [...items].sort((a, b) => {
      const aRated = a.evaluation || a.user_verdict ? 1 : 0;
      const bRated = b.evaluation || b.user_verdict ? 1 : 0;
      return aRated - bRated;
    });
  const todaySignals = sortUnratedFirst(signals.filter((s) => s.is_today_new !== false));
  const recentSignals = signals.filter((s) => s.is_today_new === false);
  const recentGroups = new Map<string, SignalCluster[]>();
  for (const sig of recentSignals) {
    const dayKey = sig.latest_seen_day || sig.day;
    const grp = recentGroups.get(dayKey);
    if (grp) grp.push(sig);
    else recentGroups.set(dayKey, [sig]);
  }
  const sortedRecentGroups = [...recentGroups.entries()]
    .sort(([a], [b]) => b.localeCompare(a))
    .map(([dayKey, group]) => [dayKey, sortUnratedFirst(group)] as const);

  const renderSignalCard = (signal: SignalCluster) => (
    <SignalCard
      key={signal.id}
      signal={signal}
      onKept={(kind) => {
        setToast(kind === "paper" ? "PDF 原件已存入智库。" : "资料已收入智库。");
        refresh();
      }}
      onDismissed={handleDismissed}
      onFeedback={(verdict, effect, rev, rawVerdict, evaluation) => {
        invalidateDiscoverCache();
        if (rawVerdict) {
          setSignals((prev) => prev.map((s) => s.id === signal.id ? { ...s, user_verdict: rawVerdict, evaluation: evaluation ?? s.evaluation } : s));
        }
        if (rev) onTasteRevision(rev);
        setToast(`已记录「${verdict}」：${effect}`);
      }}
      onOpenKnowledge={openKnowledge}
    />
  );

  const allDomainTotal = Object.values(briefing?.domain_counts || {}).reduce((a, b) => a + b, 0);
  const domainChoices = [...new Set([...domains, ...Object.keys(briefing?.domain_counts || {})])].filter(
    (d) => (briefing?.domain_counts[d] ?? 0) > 0 || domain === d,
  );
  const highPriorityItems = briefing?.high_priority_inbox.items || [];
  const keptTodayCount = signals.filter((s) => Boolean(s.paper?.item_id || s.kept_item_id)).length;
  const pendingTriageCount = Math.max(0, signals.length - keptTodayCount);

  const allColumnTopics: ColumnSubtopic[] = columnClusters.flatMap((cl) => cl.subtopics || []);
  const scopedTopics = domain
    ? allColumnTopics.filter((t) => t.domain === domain)
    : allColumnTopics;
  const sortedTopics = [...(scopedTopics.length ? scopedTopics : allColumnTopics)].sort(
    (a, b) => b.score - a.score,
  );
  const topColumnTopics: ColumnSubtopic[] = [];
  const perDomainCount = new Map<string, number>();
  for (const t of sortedTopics) {
    const used = perDomainCount.get(t.domain) ?? 0;
    if (!domain && used >= 2) continue;
    perDomainCount.set(t.domain, used + 1);
    topColumnTopics.push(t);
    if (topColumnTopics.length >= 4) break;
  }

  const substantiveOutputs = recentOutputs.filter(
    (o) => (o.char_count ?? 0) >= 80 || (o.release_count ?? 0) > 0,
  );
  const recentWorks = (substantiveOutputs.length ? substantiveOutputs : recentOutputs).slice(0, 4);

  return (
    <>
      {/* 第 1 行：头条式横向领域频道条（自动隐藏 0 条空领域，手机端紧凑图标保频道可读） */}
      <div className="v5-channel-bar">
        <div className="v5-channel-scroll" role="group" aria-label="信息频道">
          <button
            type="button"
            className={`v5-chip${!domain ? " active" : ""}`}
            onClick={() => setDomain("")}
          >
            推荐头条 ({allDomainTotal})
          </button>
          {domainChoices.map((d) => (
            <button
              type="button"
              key={d}
              className={`v5-chip${domain === d ? " active" : ""}`}
              onClick={() => setDomain(d)}
            >
              {d} ({briefing?.domain_counts[d] ?? 0})
            </button>
          ))}
        </div>
        <div style={{ display: "flex", gap: 6, flex: "none" }}>
          {briefing && (
            <button
              type="button"
              className="v5-btn"
              onClick={exportMarkdown}
              title="导出今日晨报 Markdown"
              aria-label="导出"
            >
              <Download size={14} aria-hidden="true" />
              <span className="v5-btn-label-hide-mobile">导出</span>
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="workspace-error" role="alert">
          {error}
          <button onClick={() => loadBriefing()}>重试</button>
        </div>
      )}
      {toast && <p className="workspace-banner" role="status">{toast}</p>}
      {briefing && <SleepLearningSummary key={briefing.sleep_learning?.day || "none"} run={briefing.sleep_learning}
        pendingSources={briefing.pending_source_suggestions || 0} openTaste={openTaste} openTuning={openTuning} openProfile={openProfile} />}
      {loading && !briefing && <p className="workspace-note" role="status">正在加载今日高价值信息流…</p>}

      <div className="v5-grid-briefing">
        {/* 主栏：今日新增高价值信号 vs 近期精选回顾严格分区 */}
        <div className="v5-stack">
          {todaySignals.length > 0 ? (
            <>
              {briefing?.synthesis && (
                <section className="v5-synthesis">
                  <div className="v5-synthesis-head">
                    <span className="v5-synthesis-label">今日跨源态势综述</span>
                    <span className="v5-synthesis-meta v5-tabular">
                      {briefing.model_uid ? briefing.model_uid : "本地规则合成"} · {briefing.day}
                    </span>
                  </div>
                  <p>{briefing.synthesis}</p>
                </section>
              )}

              <div className="v5-today-section-head">
                <span className="v5-today-section-title">今日新增高价值信号</span>
                <span className="v5-badge mica v5-tabular">{todaySignals.length} 条</span>
              </div>

              {todaySignals.map(renderSignalCard)}
            </>
          ) : (
            (!loading || briefing) && (
              <>
                <section className="v5-today-status-card" aria-label="今日新增状态">
                  <div className="v5-today-status-head">
                    <span className="v5-badge neutral">今日 · {briefing?.day || "当前"}</span>
                    <h3>今日暂无新增高价值信号</h3>
                  </div>
                  <p className="v5-today-status-desc">
                    {(startupStats?.running ?? 0) > 0
                      ? `正在首次试采信源（已完成 ${startupStats!.done} / 共 ${startupStats!.total} 个），采完后将自动筛选。`
                      : screening.status?.screening?.running
                        ? "正在自动筛选与提炼刚采集的新线索，完成后自动展示今日头条。"
                        : (todayStats?.raw_count ?? 0) > 0
                          ? (todayStats?.pending_count ?? 0) > 0
                            ? screening.status?.model_ready === false
                              ? `今日收到 ${todayStats!.raw_count} 条订阅更新（${todayStats!.pending_count} 条待补充 AI 提炼：尚未配置可用模型），可直接阅读原文或前往「设置 → 模型与费用」接入模型。`
                              : `今日收到 ${todayStats!.raw_count} 条订阅更新（${todayStats!.pending_count} 条待筛选，将自动接力处理），可直接阅读原文。`
                            : `今日收到 ${todayStats!.raw_count} 条订阅更新，可直接阅读原文。`
                          : "今日暂无订阅更新。"}
                  </p>
                  <div className="workspace-actions">
                    <a className="v5-btn primary" href="#discover/collected">
                      <Compass size={15} aria-hidden="true" /> {(todayStats?.raw_count ?? 0) > 0 ? "查看原文动态" : "查看采集进度"}
                    </a>
                  </div>
                </section>
              </>
            )
          )}
          {sortedRecentGroups.map(([dayKey, group]) => (
            <div key={dayKey} className="v5-stack">
              <div className="radar-day-divider">
                <span className="radar-day-divider-label">{formatRelativeDay(dayKey, briefing?.day)}</span>
                <span className="radar-day-divider-line" aria-hidden="true" />
                <span className="radar-day-divider-count v5-tabular">{group.length} 条</span>
              </div>
              {group.map(renderSignalCard)}
            </div>
          ))}
        </div>

        {/* 右侧轻量化辅助栏（仅保留真正可操作的价值入口） */}
        <aside className="v5-stack">
          <Card
            title="聚焦与问题追踪"
            icon={HelpCircle}
            action={
              <button type="button" className="workspace-text" onClick={() => openProfile()}>
                调整画像 <ChevronRight size={14} />
              </button>
            }
          >
            <div className="v5-focus-banner">
              <span>当前核心课题</span>
              <strong>{profileTaskTitle || "尚未设定核心课题"}</strong>
              {profileTaskQuestion && (
                <small style={{ color: "var(--v5-muted)", display: "block", marginTop: 3 }}>
                  {profileTaskQuestion}
                </small>
              )}
            </div>

            {(briefing?.probes || []).slice(0, 3).map((q) => {
              const hit = q.demand_state === "satisfied" || Boolean(q.answer?.knowledge_id) || (q.matches && q.matches.length > 0);
              const targetKnowledgeId = q.answer?.knowledge_id || q.matches?.[0]?.id;
              return (
                <div
                  key={q.id}
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "flex-start",
                    gap: 8,
                    padding: "8px 0",
                    borderTop: "1px solid var(--v5-line)",
                  }}
                >
                  <div style={{ minWidth: 0 }}>
                    {hit && targetKnowledgeId ? (
                      <button
                        type="button"
                        className="workspace-text"
                        style={{ textAlign: "left", whiteSpace: "normal", padding: 0, fontWeight: 600 }}
                        onClick={() => openKnowledge(targetKnowledgeId)}
                      >
                        {q.text} →
                      </button>
                    ) : (
                      <b style={{ fontSize: 12.5 }}>{q.text}</b>
                    )}
                    <small style={{ color: "var(--v5-muted)", display: "block" }}>
                      检索词：{q.public_query || q.keyword}
                    </small>
                  </div>
                  <StatusPill tone={hit ? "ok" : "neutral"}>
                    {hit ? "已命中" : "盯防中"}
                  </StatusPill>
                </div>
              );
            })}

            <form className="v5-probe-input" onSubmit={addQuickProbe}>
              <input
                value={probeDraft}
                onChange={(e) => setProbeDraft(e.target.value)}
                placeholder="输入待解问题"
                maxLength={300}
                aria-label="新增问题追踪"
              />
              <button type="submit" disabled={probeBusy || !probeDraft.trim()}>
                {probeBusy ? "保存中" : "挂起追踪"}
              </button>
            </form>
          </Card>

          <Card
            title="专栏高价值聚合选题"
            icon={Layers}
            action={
              <button
                type="button"
                className="workspace-text"
                onClick={() => (openLibraryColumn ? openLibraryColumn("") : go("library"))}
              >
                全部专栏 <ChevronRight size={14} />
              </button>
            }
          >
            <div className="v5-today-triage-line v5-tabular">
              <span>今日已入智库 <strong>{keptTodayCount}</strong> 条</span>
              <span>·</span>
              <span>待分拣 <strong>{pendingTriageCount}</strong> 条</span>
            </div>
            {topColumnTopics.length > 0 ? (
              topColumnTopics.map((topic) => (
                <button
                  type="button"
                  key={topic.id}
                  className="workspace-row v5-today-topic-row"
                  onClick={() =>
                    openLibraryColumn ? openLibraryColumn(topic.domain) : go("library")
                  }
                >
                  <span className="workspace-fill">
                    <span className="v5-today-topic-badges v5-tabular">
                      <span className="v5-badge mica">{topic.domain}</span>
                      <span className="v5-badge neutral">{topic.doc_count} 篇聚合</span>
                      {topic.anchored_count > 0 && (
                        <span className="v5-badge neutral">L2/L3 {topic.anchored_count}</span>
                      )}
                    </span>
                    <b>{topic.title}</b>
                    <small>{topic.angle}</small>
                  </span>
                  <ChevronRight size={15} color="var(--v5-muted)" aria-hidden="true" />
                </button>
              ))
            ) : (
              <Empty>暂未聚簇出专栏选题，先将高价值信号收入智库或在智库导入资料。</Empty>
            )}
          </Card>

          <Card
            title="专栏近期作品"
            icon={PenLine}
            action={
              <button type="button" className="workspace-text" onClick={() => go("outputs")}>
                进入工坊 <ChevronRight size={14} />
              </button>
            }
          >
            {recentWorks.length > 0 ? (
              recentWorks.map((o) => {
                const isPublished = (o.published_count ?? 0) > 0;
                const isReleased = (o.release_count ?? 0) > 0;
                return (
                  <button
                    type="button"
                    key={o.id}
                    className="workspace-row v5-today-topic-row"
                    onClick={() => openOutput(o)}
                  >
                    <span className="workspace-fill">
                      <b>{o.title}</b>
                      <small className="v5-tabular">
                        {kinds[o.kind]} · {o.char_count ?? 0} 字 · {date(o.updated_at)}
                      </small>
                    </span>
                    <span className={`v5-badge ${isPublished ? "solid-mica" : isReleased ? "mica" : "neutral"}`}>
                      {isPublished ? "已分发" : isReleased ? "已定稿" : "打磨中"}
                    </span>
                  </button>
                );
              })
            ) : (
              <Empty>暂无工坊作品，可从上方专栏聚合选题进入智库融合创作。</Empty>
            )}
          </Card>

          {highPriorityItems.length > 0 && (
            <Card
              title="需你拍板（高优）"
              icon={AlertTriangle}
              action={
                <button type="button" className="workspace-text" onClick={openInbox}>
                  共 {briefing?.high_priority_inbox.total ?? 0} 项 <ChevronRight size={14} />
                </button>
              }
            >
              {highPriorityItems.map((entry) => (
                <button key={entry.item_ref} className="workspace-row" onClick={openInbox}>
                  <span className="workspace-fill">
                    <b>{entry.title}</b>
                    <small>{entry.why_you}</small>
                  </span>
                  <StatusPill tone={entry.risk === "high" ? "danger" : "warn"}>
                    {entry.risk === "high" ? "高危" : "中"}
                  </StatusPill>
                </button>
              ))}
            </Card>
          )}
        </aside>
      </div>

      {undoItem && (
        <div className="v5-undo-toast" role="status">
          <span>已标记没用并学习降噪：{undoItem.effect || undoItem.cluster.title}</span>
        </div>
      )}
    </>
  );
}
