import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  AlertTriangle,
  ChevronRight,
  Compass,
  Download,
  FolderOpen,
  HelpCircle,
  PenLine,
  Pin,
  Sparkles,
  Telescope,
} from "lucide-react";
import { api, date, kinds, message } from "./api";
import { formatPublishedDate, formatRelativeDay, publicationDateLabel } from "./discoveryDisplay";
import { invalidateDiscoverCache } from "./DiscoverView";
import { SignalCard } from "./SignalCard";
import { SleepLearningSummary } from "./SleepLearningSummary";
import type {
  DailyBriefingResponse,
  DiscoveryQuerySuggestion,
  DomainBranch,
  FeedSource,
  Output,
  SignalCluster,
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
  openItemId,
  openOutput,
  openInbox,
  openProfile,
  openTaste,
  openTuning,
  openTopic,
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
  openItemId: (id: string) => void;
  openOutput: (o: Output) => void;
  openInbox: () => void;
  openProfile: (suggestion?: DiscoveryQuerySuggestion) => void;
  openTaste: () => void;
  openTuning?: () => void;
  openTopic?: (topicId?: string) => void;
  go: (r: WorkspaceRoute) => void;
  refresh: () => void;
}) {
  const [briefing, setBriefing] = useState<DailyBriefingResponse | null>(null);
  const [signals, setSignals] = useState<SignalCluster[]>([]);
  const [researchBranches, setResearchBranches] = useState<DomainBranch[]>([]);
  const [recentOutputs, setRecentOutputs] = useState<Output[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [toast, setToast] = useState("");
  const [undoItem, setUndoItem] = useState<{ cluster: SignalCluster; effect: string } | null>(null);
  const [probeDraft, setProbeDraft] = useState("");
  const [probeDomain, setProbeDomain] = useState("");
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
      api<{ branches: DomainBranch[] }>("/domains/branches", { signal }).catch(
        () => ({ branches: [] as DomainBranch[] }),
      ),
      api<{ outputs: Output[] }>("/outputs?offset=0", { signal }).catch(
        () => ({ outputs: [] as Output[] }),
      ),
    ])
      .then(([res, brRes, outRes]) => {
        if (signal?.aborted) return;
        setBriefing(res);
        setSignals(res.signals || []);
        setResearchBranches((brRes.branches || []).filter((b) => !b.archived));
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
          if (running === 0 && (startupStats?.running ?? 0) > 0) loadBriefing();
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
    if (!clean || !(domain || probeDomain)) return;
    setProbeBusy(true);
    setError("");
    try {
      await api("/questions", {
        method: "POST",
        body: JSON.stringify({
          text: clean,
          keyword: clean,
          domain: domain || probeDomain,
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

  const scopedBranches = domain
    ? researchBranches.filter((b) => b.domain === domain || b.column_name === domain)
    : researchBranches;
  const topicScopedToDomain = Boolean(domain) && scopedBranches.length > 0;
  const topResearchTopics = [...(topicScopedToDomain ? scopedBranches : researchBranches)]
    .sort((a, b) => {
      if (a.locked !== b.locked) return a.locked ? -1 : 1;
      const aNew = (a.unkept_count ?? 0) > 0 ? 1 : 0;
      const bNew = (b.unkept_count ?? 0) > 0 ? 1 : 0;
      if (aNew !== bNew) return bNew - aNew;
      if (Boolean(a.has_synthesis) !== Boolean(b.has_synthesis)) return a.has_synthesis ? -1 : 1;
      const countDiff = (b.finding_count ?? 0) - (a.finding_count ?? 0);
      if (countDiff !== 0) return countDiff;
      return (b.latest_finding_at || b.created_at || "").localeCompare(a.latest_finding_at || a.created_at || "");
    })
    .slice(0, 4);
  const goTopic = (topicId?: string) => (openTopic ? openTopic(topicId) : go("library"));
  const topicStats = researchBranches.reduce(
    (acc, b) => ({
      pinned: acc.pinned + (b.locked ? 1 : 0),
      findings: acc.findings + (b.finding_count ?? 0),
      unkept: acc.unkept + (b.unkept_count ?? 0),
      synthesized: acc.synthesized + (b.has_synthesis ? 1 : 0),
    }),
    { pinned: 0, findings: 0, unkept: 0, synthesized: 0 },
  );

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
              // 命中可能是资料库条目：按 source_type 分流路由，恒按知识页会打开不存在的页面
              const target = q.answer?.knowledge_id
                ? { id: q.answer.knowledge_id, source_type: "knowledge_page" as const }
                : q.matches?.[0];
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
                    {hit && target?.id ? (
                      <button
                        type="button"
                        className="workspace-text"
                        style={{ textAlign: "left", whiteSpace: "normal", padding: 0, fontWeight: 600 }}
                        onClick={() => (target.source_type === "item" ? openItemId(target.id) : openKnowledge(target.id))}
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
              {!domain && <select aria-label="问题追踪领域" value={probeDomain} onChange={(e) => setProbeDomain(e.target.value)} style={{ minWidth: 0, maxWidth: "40%" }}>
                <option value="">选择领域</option>
                {domains.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>}
              <input
                value={probeDraft}
                onChange={(e) => setProbeDraft(e.target.value)}
                placeholder="输入待解问题"
                maxLength={300}
                aria-label="新增问题追踪"
                style={{ minWidth: 0 }}
              />
              <button type="submit" disabled={probeBusy || !probeDraft.trim() || !(domain || probeDomain)}>
                {probeBusy ? "保存中" : "挂起追踪"}
              </button>
            </form>
          </Card>

          <Card
            title="专题研究"
            icon={Telescope}
            className="v5-today-hub"
            action={
              <button type="button" className="workspace-text" onClick={() => goTopic()}>
                全部专题 <ChevronRight size={14} />
              </button>
            }
          >
            {researchBranches.length > 0 ? (
              <>
                <div className="v5-today-tr-kpis v5-tabular">
                  <div className="v5-today-tr-kpi is-warn">
                    <strong>{topicStats.pinned}</strong>
                    <span>重点追踪</span>
                  </div>
                  <div className="v5-today-tr-kpi is-ok">
                    <strong>{topicStats.findings}</strong>
                    <span>{topicStats.unkept > 0 ? `证据 · +${topicStats.unkept} 新` : "深挖证据"}</span>
                  </div>
                  <div className="v5-today-tr-kpi is-violet">
                    <strong>{topicStats.synthesized}</strong>
                    <span>AI 已研判</span>
                  </div>
                </div>
                {topicScopedToDomain && (
                  <div className="v5-today-tr-scope v5-tabular">
                    当前频道「{domain}」相关 · {scopedBranches.length} 个
                  </div>
                )}
                <div className="v5-today-tr-list">
                  {topResearchTopics.map((b) => {
                    const findingCount = b.finding_count ?? 0;
                    const unkeptCount = b.unkept_count ?? 0;
                    const stateCls = b.locked
                      ? " is-pinned"
                      : findingCount > 0 || b.has_synthesis
                        ? " is-active"
                        : "";
                    const subMeta = [
                      b.subtopic_title
                        ? `源于：${b.subtopic_title}`
                        : b.keywords?.length
                          ? `深挖词：${b.keywords.slice(0, 2).join(" · ")}`
                          : "",
                      b.latest_finding_at ? `更新 ${date(b.latest_finding_at)}` : "",
                    ]
                      .filter(Boolean)
                      .join(" · ");
                    return (
                      <button
                        type="button"
                        key={b.id}
                        className={`v5-today-tr-item${stateCls}`}
                        onClick={() => goTopic(b.id)}
                      >
                        <span className="workspace-fill">
                          <span className="v5-today-topic-badges v5-tabular">
                            {b.locked && <Pin size={12} className="v5-tr-ic-warn" aria-label="重点追踪" />}
                            {b.column_name ? (
                              <span className="v5-badge info">
                                <FolderOpen size={11} aria-hidden="true" /> {b.column_name}
                              </span>
                            ) : (
                              <span className="v5-badge mica">{b.domain}</span>
                            )}
                            <span className={`v5-badge ${findingCount > 0 ? "ok" : "neutral"}`}>
                              {findingCount > 0 ? `证据 ${findingCount}` : "待深挖"}
                            </span>
                            {unkeptCount > 0 && <span className="v5-badge warn">+{unkeptCount} 新线索</span>}
                            {b.has_synthesis && (
                              <span className="v5-badge violet">
                                <Sparkles size={11} aria-hidden="true" /> 已研判
                              </span>
                            )}
                          </span>
                          <b className="v5-today-tr-title">{b.name}</b>
                          {subMeta && <small className="v5-today-tr-meta v5-tabular">{subMeta}</small>}
                        </span>
                        <ChevronRight size={15} color="var(--v5-muted)" aria-hidden="true" />
                      </button>
                    );
                  })}
                </div>
                {researchBranches.length > topResearchTopics.length && (
                  <button type="button" className="v5-today-tr-more v5-tabular" onClick={() => goTopic()}>
                    查看全部 {researchBranches.length} 个研究专题 <ChevronRight size={14} aria-hidden="true" />
                  </button>
                )}
              </>
            ) : (
              <div className="v5-stack" style={{ gap: 8 }}>
                <Empty>暂无活跃专题研究，可在「智库 → 专题研究」或从专栏子课题新建。</Empty>
                <button type="button" className="v5-today-tr-more" onClick={() => goTopic()}>
                  前往创建专题研究 <ChevronRight size={14} aria-hidden="true" />
                </button>
              </div>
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
              <Empty>暂无工坊作品，可从上方专题研究或智库进入融合创作。</Empty>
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
