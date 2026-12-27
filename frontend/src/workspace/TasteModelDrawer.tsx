import { useEffect, useRef, useState } from "react";
import {
  ChevronDown,
  ChevronUp,
  Eye,
  EyeOff,
  History,
  Lock,
  Pencil,
  Pin,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Trash2,
  Unlock,
  X,
} from "lucide-react";
import { api, date, message } from "./api";
import type { DiscoveryQuerySuggestion, EditorialRule, SleepChangeLog, TasteHistoryEntry, TasteModel } from "./types";
import { SleepTuningPanel } from "./SleepTuningPanel";

const SIGNAL_TYPE_LABELS: Record<string, string> = {
  breaking_change: "重大变更",
  benchmark: "实测对比",
  deep_dive: "深度复盘",
  contradiction: "认知冲突",
  trend: "前沿演进",
};

const SOURCE_LABELS: Record<string, string> = {
  sleep_consolidation: "睡梦巩固",
  manual_edit: "手动编辑",
  realtime_feedback: "实时反馈",
  known_feedback: "已知记录",
  feedback_replay: "反馈重算",
  rollback: "版本回滚",
  bootstrap: "初始建立",
};

const RATING_LABELS: Record<string, string> = {
  high_value: "高价值",
  medium_value: "有用",
  no_value: "没用",
};

const QUOTA_OPTIONS = [0, 0.1, 0.2, 0.3] as const;
const DEPTH_OPTIONS = [1, 2, 3, 4] as const;

type SleepLogEntry = {
  day: string;
  status?: string;
  change_log?: SleepChangeLog;
  articles?: number;
  high_value?: number;
  medium_value?: number;
  no_value?: number;
  deeper?: number;
  taste_revision?: number | null;
};

type PreferencesPatch = {
  topic_updates?: Array<{ name: string; direction_id?: string; depth_floor?: number; hidden?: boolean; pinned?: boolean }>;
  exploration_quota?: number;
  add_concepts?: Array<{ term: string; polarity: "prefer" | "suppress" }>;
  flip_concept?: string;
  forget_signal_type?: string;
  undo_sleep_item?: { kind: "concept" | "rule" | "depth"; value: string };
};

function hasSleepChanges(log?: SleepChangeLog | null): boolean {
  if (!log) return false;
  return Boolean(
    log.reviewed_articles?.length
      || log.concepts_added_prefer?.length
      || log.concepts_added_suppress?.length
      || log.depth_changes?.length
      || log.rules_added?.length
      || log.rules_removed?.length
      || log.searches_spawned?.length
      || log.hosts_promoted?.length
      || log.hosts_demoted?.length,
  );
}

function summarizeChangeLog(log?: SleepChangeLog): string {
  if (!log) return "";
  if (log.rolled_back_to != null) return `回滚至 v${log.rolled_back_to}`;
  const parts: string[] = [];
  if (log.reviewed_articles?.length) parts.push(`复盘 ${log.reviewed_articles.length} 篇`);
  const conceptCount = (log.concepts_added_prefer?.length ?? 0) + (log.concepts_added_suppress?.length ?? 0);
  if (conceptCount) parts.push(`概念 +${conceptCount}`);
  if (log.depth_changes?.length) parts.push(`深度调整 ${log.depth_changes.length} 项`);
  if (log.rules_added?.length) parts.push(`新增准则 ${log.rules_added.length} 条`);
  if (log.rules_removed?.length) parts.push(`移除准则 ${log.rules_removed.length} 条`);
  if (log.searches_spawned?.length) parts.push(`派生搜索 ${log.searches_spawned.length} 个`);
  return parts.join(" · ");
}

export function TasteModelDrawer({
  close,
  onUpdated,
  onAcknowledged,
  openProfile,
  initialTab = "consolidation",
}: {
  close: () => void;
  onUpdated: (revision: number) => void;
  onAcknowledged?: () => void;
  openProfile: (suggestion?: DiscoveryQuerySuggestion) => void;
  initialTab?: "consolidation" | "tuning";
}) {
  const [drawerTab, setDrawerTab] = useState<"consolidation" | "tuning">(initialTab);
  const [taste, setTaste] = useState<TasteModel | null>(null);
  const [rules, setRules] = useState<EditorialRule[]>([]);
  const [sleepSummary, setSleepSummary] = useState<SleepChangeLog | null>(null);
  const [sleepCardOpen, setSleepCardOpen] = useState(true);

  const [historyOpen, setHistoryOpen] = useState(false);
  const [history, setHistory] = useState<TasteHistoryEntry[] | null>(null);
  const [sleepLogs, setSleepLogs] = useState<SleepLogEntry[] | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);

  const [topicsExpanded, setTopicsExpanded] = useState(false);
  const [showHiddenTopics, setShowHiddenTopics] = useState(false);
  const [privacyOpen, setPrivacyOpen] = useState(false);
  const [conceptsExpanded, setConceptsExpanded] = useState(false);

  const [conceptPolarity, setConceptPolarity] = useState<"prefer" | "suppress">("prefer");
  const [conceptTerm, setConceptTerm] = useState("");

  const [newPolarity, setNewPolarity] = useState<"prefer" | "suppress">("prefer");
  const [newText, setNewText] = useState("");
  const [editingRuleId, setEditingRuleId] = useState<string | null>(null);
  const [editRulePolarity, setEditRulePolarity] = useState<"prefer" | "suppress">("prefer");
  const [editRuleText, setEditRuleText] = useState("");

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const ackedRef = useRef(false);

  const applyTaste = (nextTaste: TasteModel) => {
    setTaste(nextTaste);
    setRules(nextTaste.editorial_rules || []);
    setHistory(null);
  };

  useEffect(() => {
    let active = true;
    setError("");
    api<{ taste: TasteModel; unseen_sleep_update: SleepChangeLog | null }>("/taste-model")
      .then((res) => {
        if (!active) return;
        setTaste(res.taste);
        setRules(res.taste.editorial_rules || []);

        const unseen = res.unseen_sleep_update ?? res.taste.unseen_sleep_update ?? null;
        if (unseen) {
          setSleepSummary(unseen);
          setSleepCardOpen(true);
        } else if (hasSleepChanges(res.taste.change_log) || res.taste.source === "sleep_consolidation") {
          if (res.taste.change_log) {
            setSleepSummary(res.taste.change_log);
            setSleepCardOpen(res.taste.source === "sleep_consolidation");
          }
        } else {
          api<{ logs: SleepLogEntry[] }>("/taste-model/sleep-log?limit=7")
            .then((logRes) => {
              if (!active) return;
              setSleepLogs(logRes.logs || []);
              const latest = (logRes.logs || []).find((entry) => hasSleepChanges(entry.change_log));
              if (latest?.change_log) {
                setSleepSummary(latest.change_log);
                setSleepCardOpen(false);
              }
            })
            .catch(() => undefined);
        }

        const shouldAck = Boolean(
          unseen || (res.taste.source === "sleep_consolidation" && !res.taste.acknowledged_at),
        );
        if (shouldAck && !ackedRef.current) {
          ackedRef.current = true;
          api<{ taste: TasteModel }>("/taste-model/acknowledge", { method: "POST", body: "{}" })
            .then((ackRes) => {
              if (!active) return;
              setTaste(ackRes.taste);
              setRules(ackRes.taste.editorial_rules || []);
              onAcknowledged?.();
            })
            .catch(() => undefined);
        }
      })
      .catch((e) => {
        if (active) setError(message(e));
      });

    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      active = false;
      window.removeEventListener("keydown", onKey);
    };
  }, [close, onAcknowledged]);

  const loadHistory = async () => {
    setHistoryLoading(true);
    try {
      const [histRes, logRes] = await Promise.all([
        api<{ history: TasteHistoryEntry[] }>("/taste-model/history?limit=10"),
        api<{ logs: SleepLogEntry[] }>("/taste-model/sleep-log?limit=7").catch(() => null),
      ]);
      setHistory(histRes.history || []);
      if (logRes?.logs) setSleepLogs(logRes.logs);
    } catch (e) {
      setError(message(e));
    } finally {
      setHistoryLoading(false);
    }
  };

  const toggleHistory = () => {
    const next = !historyOpen;
    setHistoryOpen(next);
    if (next && !history && !historyLoading) {
      void loadHistory();
    }
  };

  const patchPreferences = async (patch: PreferencesPatch, tip: string): Promise<TasteModel | null> => {
    if (!taste || busy) return null;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ taste: TasteModel }>("/taste-model/preferences", {
        method: "PATCH",
        body: JSON.stringify({ revision: taste.revision, ...patch }),
      });
      applyTaste(res.taste);
      setNotice(tip);
      onUpdated(res.taste.revision);
      return res.taste;
    } catch (e) {
      setError(message(e));
      return null;
    } finally {
      setBusy(false);
    }
  };

  const undoSleepItem = async (item: { kind: "concept" | "rule" | "depth"; value: string }, tip: string) => {
    const updated = await patchPreferences({ undo_sleep_item: item }, tip);
    if (!updated) return;
    setSleepSummary((prev) => {
      if (!prev) return prev;
      if (item.kind === "concept") {
        return {
          ...prev,
          concepts_added_prefer: prev.concepts_added_prefer?.filter((t) => t !== item.value),
          concepts_added_suppress: prev.concepts_added_suppress?.filter((t) => t !== item.value),
        };
      }
      if (item.kind === "depth") {
        return {
          ...prev,
          depth_changes: prev.depth_changes?.filter((d) => d.topic !== item.value),
        };
      }
      return {
        ...prev,
        rules_added: prev.rules_added?.filter((r) => r.id !== item.value),
      };
    });
  };

  const rollbackTo = async (targetRevision: number) => {
    if (!taste || busy) return;
    if (!window.confirm(`将认知画像回滚至 v${targetRevision}？当前版本仍保留在历史中。`)) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ taste: TasteModel }>("/taste-model/rollback", {
        method: "POST",
        body: JSON.stringify({ revision: taste.revision, target_revision: targetRevision }),
      });
      applyTaste(res.taste);
      setNotice(`已回滚至 v${targetRevision}（当前 rev.${res.taste.revision}）。`);
      onUpdated(res.taste.revision);
      if (historyOpen) void loadHistory();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const forgetConcept = async (concept: string) => {
    if (!taste || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ taste: TasteModel }>("/taste-model/concepts/forget", {
        method: "POST",
        body: JSON.stringify({ revision: taste.revision, concept }),
      });
      applyTaste(res.taste);
      setNotice(`已遗忘概念「${concept}」。`);
      onUpdated(res.taste.revision);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const saveRules = async (nextRules: EditorialRule[], tip: string) => {
    if (!taste || busy) return false;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ taste: TasteModel }>("/taste-model/rules", {
        method: "PUT",
        body: JSON.stringify({ revision: taste.revision, rules: nextRules }),
      });
      applyTaste(res.taste);
      setNotice(tip);
      onUpdated(res.taste.revision);
      return true;
    } catch (e) {
      setError(message(e));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const evolveNow = async () => {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ taste: TasteModel }>("/taste-model/evolve", {
        method: "POST",
        body: "{}",
      });
      applyTaste(res.taste);
      setNotice(`已重新提炼画像（rev.${res.taste.revision}）。`);
      onUpdated(res.taste.revision);
      if (historyOpen) void loadHistory();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const addConcept = () => {
    const clean = conceptTerm.trim();
    if (!clean) return;
    setConceptTerm("");
    void patchPreferences(
      { add_concepts: [{ term: clean, polarity: conceptPolarity }] },
      `已添加${conceptPolarity === "prefer" ? "偏好" : "降噪"}概念「${clean}」。`,
    );
  };

  const addRule = () => {
    const clean = newText.trim();
    if (!clean) return;
    const next: EditorialRule[] = [
      ...rules,
      {
        id: crypto.randomUUID(),
        polarity: newPolarity,
        text: clean,
        evidence: "用户显式设定",
        locked: true,
      },
    ];
    setNewText("");
    void saveRules(next, "已添加并锁定新筛选条款。");
  };

  const commitRuleEdit = async (ruleId: string) => {
    const clean = editRuleText.trim();
    if (!clean) return;
    const ok = await saveRules(
      rules.map((r) => (r.id === ruleId ? { ...r, polarity: editRulePolarity, text: clean } : r)),
      "已更新筛选条款。",
    );
    if (ok) setEditingRuleId(null);
  };

  const allTopics = taste?.topics || [];
  const visibleTopics = allTopics.filter((t) => !t.hidden);
  const hiddenTopics = allTopics.filter((t) => t.hidden);
  const shownTopics = topicsExpanded ? visibleTopics : visibleTopics.slice(0, 6);

  const conceptEntries = Object.entries(taste?.concept_weights || {});
  const preferredConcepts = conceptEntries
    .filter(([, v]) => v.score >= 0.08)
    .sort((a, b) => b[1].score - a[1].score);
  const suppressedConcepts = conceptEntries
    .filter(([, v]) => v.score <= -0.08)
    .sort((a, b) => a[1].score - b[1].score);
  const typeEntries = Object.entries(taste?.signal_type_weights || {})
    .filter(([, v]) => Math.abs(v.score) >= 0.08)
    .sort((a, b) => b[1].score - a[1].score);

  const provenHosts = taste?.source_signals?.proven_hosts || [];
  const noisyHosts = taste?.source_signals?.noisy_hosts || [];

  const shownPreferred = conceptsExpanded ? preferredConcepts : preferredConcepts.slice(0, 8);
  const shownSuppressed = conceptsExpanded ? suppressedConcepts : suppressedConcepts.slice(0, 8);
  const hiddenConceptCount = (preferredConcepts.length - shownPreferred.length) + (suppressedConcepts.length - shownSuppressed.length);
  const anchorCount = taste?.active_anchors?.length ?? 0;
  const deltaList = (taste?.recent_deltas || []).slice(0, 8);

  return (
    <div className="v5-backdrop" onClick={close}>
      <section
        className={`v5-drawer v5-taste-drawer${drawerTab === "tuning" ? " is-tuning" : ""}`}
        role="dialog"
        aria-modal="true"
        aria-label="AI 对我的认知画像"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="v5-taste-sticky">
          <div className="v5-taste-head">
            <div className="v5-taste-title">
              <h2>AI 对我的认知画像</h2>
              <span className="v5-badge mica v5-tabular">REV.{taste?.revision ?? "-"}</span>
              <span style={{ fontSize: 12, color: "var(--v5-muted)", whiteSpace: "nowrap" }}>
                近 30 天 {taste?.signal_count_30d ?? 0} 次信号 · 仅本机计算
              </span>
            </div>
            <div className="v5-taste-actions">
              {drawerTab !== "tuning" && (
                <>
                  <button type="button" className={`v5-btn${historyOpen ? " soft" : ""}`} disabled={busy} onClick={toggleHistory} title="查看历史版本并回滚">
                    <History size={13} aria-hidden="true" /> {historyOpen ? "返回画像" : "历史版本"}
                  </button>
                  <button type="button" className="v5-btn" disabled={busy} onClick={evolveNow}>
                    <RefreshCw size={13} aria-hidden="true" /> 重新提炼
                  </button>
                </>
              )}
              <button type="button" className="v5-btn" onClick={close} aria-label="关闭抽屉" style={{ padding: "4px 6px" }}>
                <X size={15} aria-hidden="true" />
              </button>
            </div>
          </div>

          <div className="v5-taste-tabs-bar">
            <div role="tablist" aria-label="睡梦模式切换" className="v5-taste-tabs">
              <button type="button" role="tab" aria-selected={drawerTab === "consolidation"} className="v5-taste-tab" onClick={() => setDrawerTab("consolidation")}>
                睡梦巩固 <small>正向画像</small>
              </button>
              <button type="button" role="tab" aria-selected={drawerTab === "tuning"} className="v5-taste-tab" onClick={() => setDrawerTab("tuning")}>
                睡梦调优 <small>去噪提纯</small>
              </button>
            </div>
            {drawerTab !== "tuning" && (
              <button
                type="button"
                className="v5-badge mica"
                style={{ cursor: "pointer", marginBottom: 4 }}
                aria-expanded={privacyOpen}
                title="隐私守恒（P01）：所有 local_only 文档与私有约束仅留在本地"
                onClick={() => setPrivacyOpen((v) => !v)}
              >
                <ShieldCheck size={12} aria-hidden="true" /> local_only 仅留本地
              </button>
            )}
          </div>
        </div>

        <div className="v5-taste-body">
        {drawerTab === "tuning" ? (
          <SleepTuningPanel openProfile={openProfile} onApplied={() => onUpdated(taste?.revision ?? 0)} />
        ) : (
        <>
        {privacyOpen && (
          <p className="workspace-banner" style={{ margin: 0, fontSize: 12 }}>
            <strong>隐私守恒（P01）</strong>：所有 <code>local_only</code> 文档与私有约束仅留在本地。外发给筛选模型的仅为下方的脱敏公开主题权重与偏好条款。
          </p>
        )}

        {error && <p className="workspace-error" role="alert">{error}</p>}
        {notice && <p className="workspace-banner" role="status">{notice}</p>}

        {sleepSummary && (hasSleepChanges(sleepSummary) || sleepSummary.from_revision != null) && (
          <div className="v5-sleep-card">
            <div className="v5-sleep-card-head">
              <div className="v5-sleep-card-title">
                <span>🌙 昨夜巩固 rev.{sleepSummary.from_revision ?? "?"} → rev.{sleepSummary.to_revision ?? taste?.revision ?? "?"}</span>
                {sleepSummary.sleep_day && <span style={{ fontSize: 11, color: "var(--v5-muted)", fontWeight: 500 }}>· {sleepSummary.sleep_day}</span>}
              </div>
              <div className="v5-sleep-card-actions">
                {sleepSummary.from_revision != null && (
                  <button type="button" className="v5-btn" style={{ padding: "3px 8px", fontSize: 11 }} disabled={busy} onClick={() => void rollbackTo(sleepSummary.from_revision!)}>
                    <RotateCcw size={12} aria-hidden="true" /> 回滚 v{sleepSummary.from_revision}
                  </button>
                )}
                <button
                  type="button"
                  className="v5-btn"
                  style={{ padding: "3px 7px", fontSize: 11 }}
                  aria-expanded={sleepCardOpen}
                  onClick={() => setSleepCardOpen((v) => !v)}
                >
                  {sleepCardOpen ? <ChevronUp size={13} aria-hidden="true" /> : <ChevronDown size={13} aria-hidden="true" />}
                  {sleepCardOpen ? "收起" : "展开"}
                </button>
              </div>
            </div>

            {sleepCardOpen && (
              <>
                {Boolean(sleepSummary.reviewed_articles?.length) && (
                  <div className="v5-sleep-section">
                    <span className="v5-sleep-section-label">
                      复盘文章与判定（{sleepSummary.reviewed_articles?.length} 篇）
                    </span>
                    {sleepSummary.reviewed_articles?.map((a, idx) => (
                      <div key={`${a.title}-${idx}`} className="v5-sleep-row">
                        <span style={{ minWidth: 0, overflowWrap: "anywhere" }}>{a.title}</span>
                        {(a.rating || a.verdict) && (
                          <span className="v5-badge neutral">
                            {RATING_LABELS[a.rating || ""] || a.rating || a.verdict}
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {(Boolean(sleepSummary.concepts_added_prefer?.length) || Boolean(sleepSummary.concepts_added_suppress?.length)) && (
                  <div className="v5-sleep-section">
                    <span className="v5-sleep-section-label">新增概念偏好 / 降噪</span>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      {sleepSummary.concepts_added_prefer?.map((term) => (
                        <span key={`sp-${term}`} className="v5-badge mica">
                          +偏好 {term}
                          <button
                            type="button"
                            className="v5-chip-action"
                            disabled={busy}
                            onClick={() => void undoSleepItem({ kind: "concept", value: term }, `已撤销睡梦新增概念「${term}」。`)}
                            title="撤销此项"
                          >
                            撤销
                          </button>
                        </span>
                      ))}
                      {sleepSummary.concepts_added_suppress?.map((term) => (
                        <span key={`ss-${term}`} className="v5-badge danger">
                          +降噪 {term}
                          <button
                            type="button"
                            className="v5-chip-action"
                            disabled={busy}
                            onClick={() => void undoSleepItem({ kind: "concept", value: term }, `已撤销睡梦新增降噪概念「${term}」。`)}
                            title="撤销此项"
                          >
                            撤销
                          </button>
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                {Boolean(sleepSummary.depth_changes?.length) && (
                  <div className="v5-sleep-section">
                    <span className="v5-sleep-section-label">主题深度底线变更</span>
                    {sleepSummary.depth_changes?.map((d, idx) => (
                      <div key={`${d.topic}-${idx}`} className="v5-sleep-row">
                        <span>
                          <strong>{d.topic}</strong> L{d.before} → L{d.after}
                          {d.reason ? ` · ${d.reason}` : ""}
                        </span>
                        <button
                          type="button"
                          className="v5-sleep-undo"
                          disabled={busy}
                          onClick={() => void undoSleepItem({ kind: "depth", value: d.topic }, `已撤销「${d.topic}」深度变更。`)}
                        >
                          撤销
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                {(Boolean(sleepSummary.rules_added?.length) || Boolean(sleepSummary.rules_removed?.length)) && (
                  <div className="v5-sleep-section">
                    <span className="v5-sleep-section-label">筛选准则变更</span>
                    {sleepSummary.rules_added?.map((r) => (
                      <div key={r.id} className="v5-sleep-row">
                        <span style={{ minWidth: 0, overflowWrap: "anywhere" }}>
                          <span className={`v5-badge ${r.polarity === "prefer" ? "mica" : "danger"}`} style={{ marginRight: 6 }}>
                            {sleepSummary.rule_replay?.[r.id] ? "新增观察" : r.polarity === "prefer" ? "新增保留" : "新增降噪"}
                          </span>
                          {r.text}
                        </span>
                        <button
                          type="button"
                          className="v5-sleep-undo"
                          disabled={busy}
                          onClick={() => void undoSleepItem({ kind: "rule", value: r.id }, `已撤销新增准则「${r.text}」。`)}
                        >
                          撤销
                        </button>
                      </div>
                    ))}
                    {sleepSummary.rules_removed?.map((r) => (
                      <div key={r.id} className="v5-sleep-row">
                        <span>
                          <span className="v5-badge neutral" style={{ marginRight: 6 }}>已移除</span>
                          {r.text}
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {Boolean(sleepSummary.searches_spawned?.length) && (
                  <div className="v5-sleep-section">
                    <span className="v5-sleep-section-label">派生搜索词</span>
                    {sleepSummary.searches_spawned?.map((s, idx) => (
                      <div key={`${s.query}-${idx}`} className="v5-sleep-row">
                        <span>
                          <code>{s.query}</code>
                          {s.reason ? ` · ${s.reason}` : ""}
                        </span>
                      </div>
                    ))}
                  </div>
                )}

                {(Boolean(sleepSummary.hosts_promoted?.length) || Boolean(sleepSummary.hosts_demoted?.length)) && (
                  <div className="v5-sleep-section">
                    <span className="v5-sleep-section-label">信源域名升降权</span>
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      {sleepSummary.hosts_promoted?.map((h) => (
                        <span key={`shp-${h}`} className="v5-badge mica">提升 {h}</span>
                      ))}
                      {sleepSummary.hosts_demoted?.map((h) => (
                        <span key={`shd-${h}`} className="v5-badge danger">降权 {h}</span>
                      ))}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {historyOpen ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            <div className="workspace-cardhead" style={{ marginBottom: 0 }}>
              <h3 style={{ margin: 0, fontSize: 14 }}>历史版本与一键回滚（最近 10 版）</h3>
              <button
                type="button"
                className="v5-btn"
                style={{ padding: "3px 9px", fontSize: 12 }}
                disabled={historyLoading}
                onClick={() => void loadHistory()}
              >
                刷新历史
              </button>
            </div>
            {historyLoading && !history && <p className="workspace-note" role="status">正在读取历史版本…</p>}
            <div className="v5-history-list">
              {(history || []).map((item) => {
                const isCurrent = item.revision === taste?.revision;
                const summary = summarizeChangeLog(item.change_log);
                return (
                  <div key={item.revision} className="v5-history-item">
                    <div style={{ minWidth: 0, flex: 1 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", marginBottom: 4 }}>
                        <strong className="v5-tabular">v{item.revision}</strong>
                        <span className="v5-badge info">{SOURCE_LABELS[item.source] || item.source}</span>
                        {isCurrent && <span className="v5-badge mica">当前版本</span>}
                        <span style={{ fontSize: 11, color: "var(--v5-muted)" }}>{date(item.created_at)}</span>
                      </div>
                      <p style={{ margin: 0, fontSize: 12, color: "var(--v5-muted)" }}>
                        {summary || `近 30 天 ${item.signal_count_30d} 次信号`}
                        {summary ? ` · ${item.signal_count_30d} 次信号` : ""}
                      </p>
                    </div>
                    <button
                      type="button"
                      className="v5-btn"
                      style={{ padding: "4px 9px", fontSize: 12, flex: "none" }}
                      disabled={busy || isCurrent}
                      onClick={() => void rollbackTo(item.revision)}
                    >
                      <RotateCcw size={12} aria-hidden="true" />
                      {isCurrent ? "当前" : "一键回滚到此版"}
                    </button>
                  </div>
                );
              })}
              {history && !history.length && <p className="workspace-note">暂无历史版本记录。</p>}
            </div>

            {Boolean(sleepLogs?.length) && (
              <div>
                <h4 style={{ margin: "4px 0 6px", fontSize: 13 }}>近 7 日睡梦巩固日志</h4>
                <div className="v5-history-list">
                  {sleepLogs?.map((log) => (
                    <div key={log.day} className="v5-history-item">
                      <div style={{ minWidth: 0, fontSize: 12 }}>
                        <strong className="v5-tabular">{log.day}</strong>
                        {log.taste_revision != null && (
                          <span className="v5-badge neutral" style={{ marginLeft: 6 }}>v{log.taste_revision}</span>
                        )}
                        <div style={{ color: "var(--v5-muted)", marginTop: 3 }}>
                          分析 {log.articles ?? 0} 篇 · 高价值 {log.high_value ?? 0} · 有用 {log.medium_value ?? 0} · 没用 {log.no_value ?? 0} · 待深挖 {log.deeper ?? 0}
                          {summarizeChangeLog(log.change_log) ? ` · ${summarizeChangeLog(log.change_log)}` : ""}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        ) : (
          <>
            <div>
              <div className="workspace-cardhead" style={{ marginBottom: 6, flexWrap: "wrap", gap: 6 }}>
                <h3 style={{ margin: 0, fontSize: 14 }}>1. 动态主题与深度底线</h3>
                <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <span style={{ fontSize: 11.5, color: "var(--v5-muted)" }}>探索槽</span>
                  <div className="v5-seg-group" role="group" aria-label="探索槽配额">
                    {QUOTA_OPTIONS.map((q) => {
                      const pct = Math.round(q * 100);
                      const active = Math.round((taste?.exploration_quota ?? 0.1) * 100) === pct;
                      return (
                        <button
                          key={pct}
                          type="button"
                          aria-pressed={active}
                          disabled={busy || !taste}
                          onClick={() => void patchPreferences({ exploration_quota: q }, `探索槽配额已调为 ${pct}%。`)}
                        >
                          {pct}%
                        </button>
                      );
                    })}
                  </div>
                </div>
              </div>
              <div className="workspace-card" style={{ padding: "10px 12px", display: "flex", flexDirection: "column", gap: 8 }}>
                {shownTopics.map((t) => {
                  const pct = Math.round(t.affinity * 100);
                  const arrow = t.trend === "up" ? "↑" : t.trend === "down" ? "↓" : "";
                  return (
                    <div key={t.name}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", fontSize: 12.5, marginBottom: 5, gap: 8, flexWrap: "wrap" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                          <strong>{t.name}</strong>
                          {t.pinned && <span className="v5-badge mica">置顶</span>}
                          <span className="v5-tabular" style={{ fontSize: 11.5, color: pct < 25 ? "var(--v5-danger)" : "var(--v5-muted)" }}>
                            热度 {pct}% {arrow}
                          </span>
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 5, flexWrap: "wrap" }}>
                          <div className="v5-seg-group" role="group" aria-label={`${t.name} 深度底线`}>
                            {DEPTH_OPTIONS.map((d) => (
                              <button
                                key={d}
                                type="button"
                                aria-pressed={Math.max(1, Math.min(4, Math.round(t.depth_floor))) === d}
                                disabled={busy}
                                title={`将 ${t.name} 深度底线设为 L${d}`}
                                onClick={() =>
                                  void patchPreferences(
                                    { topic_updates: [{ name: t.name, direction_id: t.direction_id, depth_floor: d }] },
                                    `已将「${t.name}」深度底线设为 L${d}。`,
                                  )
                                }
                              >
                                L{d}
                              </button>
                            ))}
                          </div>
                          <button
                            type="button"
                            className={`v5-btn${t.pinned ? " soft" : ""}`}
                            style={{ padding: "2px 6px", fontSize: 11 }}
                            disabled={busy}
                            title={t.pinned ? "取消置顶" : "置顶主题"}
                            aria-label={t.pinned ? `取消置顶 ${t.name}` : `置顶 ${t.name}`}
                            onClick={() =>
                              void patchPreferences(
                                { topic_updates: [{ name: t.name, direction_id: t.direction_id, pinned: !t.pinned }] },
                                t.pinned ? `已取消置顶「${t.name}」。` : `已置顶主题「${t.name}」。`,
                              )
                            }
                          >
                            <Pin size={11} aria-hidden="true" />
                          </button>
                          <button
                            type="button"
                            className="v5-btn"
                            style={{ padding: "2px 6px", fontSize: 11 }}
                            disabled={busy}
                            title="隐藏此主题"
                            aria-label={`隐藏主题 ${t.name}`}
                            onClick={() =>
                              void patchPreferences(
                                { topic_updates: [{ name: t.name, direction_id: t.direction_id, hidden: true }] },
                                `已隐藏主题「${t.name}」。`,
                              )
                            }
                          >
                            <EyeOff size={11} aria-hidden="true" />
                          </button>
                        </div>
                      </div>
                      <div className="v5-progress-track">
                        <div
                          className="v5-progress-fill"
                          style={{
                            width: `${pct}%`,
                            background: pct < 25 ? "var(--v5-danger)" : "var(--v5-mica)",
                          }}
                        />
                      </div>
                    </div>
                  );
                })}
                {!visibleTopics.length && <p className="workspace-note" style={{ margin: 0 }}>暂无可见主题统计，反馈几条信号后将自动建立。</p>}
                {(visibleTopics.length > 6 || hiddenTopics.length > 0) && (
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", paddingTop: 2 }}>
                    {visibleTopics.length > 6 && (
                      <button
                        type="button"
                        className="v5-btn"
                        style={{ padding: "3px 9px", fontSize: 11.5 }}
                        onClick={() => setTopicsExpanded((v) => !v)}
                      >
                        {topicsExpanded ? "收起主题" : `展开全部 ${visibleTopics.length} 个主题`}
                      </button>
                    )}
                    {hiddenTopics.length > 0 && (
                      <button
                        type="button"
                        className="v5-btn"
                        style={{ padding: "3px 9px", fontSize: 11.5 }}
                        onClick={() => setShowHiddenTopics((v) => !v)}
                      >
                        {showHiddenTopics ? "收起已隐藏主题" : `查看已隐藏主题 (${hiddenTopics.length})`}
                      </button>
                    )}
                  </div>
                )}
                {showHiddenTopics && hiddenTopics.length > 0 && (
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", paddingTop: 6, borderTop: "1px dashed var(--v5-line)" }}>
                    {hiddenTopics.map((t) => (
                      <button
                        key={t.name}
                        type="button"
                        className="v5-btn"
                        style={{ padding: "3px 8px", fontSize: 11.5 }}
                        disabled={busy}
                        onClick={() =>
                          void patchPreferences(
                            { topic_updates: [{ name: t.name, direction_id: t.direction_id, hidden: false }] },
                            `已恢复显示主题「${t.name}」。`,
                          )
                        }
                      >
                        <Eye size={11} aria-hidden="true" /> 恢复 {t.name}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>

            <div>
              <div className="workspace-cardhead" style={{ marginBottom: 6 }}>
                <h3 style={{ margin: 0, fontSize: 14 }}>2. 细粒度概念与信息形态偏好</h3>
              </div>
              <div className="workspace-card" style={{ padding: "10px 12px", display: "flex", flexDirection: "column", gap: 8 }}>
                {!preferredConcepts.length && !suppressedConcepts.length && !typeEntries.length && (
                  <p className="workspace-note" style={{ margin: 0 }}>
                    采纳和价值评价积累概念与内容形态偏好。「已知」用于减少重复内容推荐。你也可以手动添加关注概念。
                  </p>
                )}
                {preferredConcepts.length > 0 && (
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                    <span style={{ fontSize: 12.5, color: "var(--v5-muted)" }}>偏好概念：</span>
                    {shownPreferred.map(([term, val]) => (
                      <span key={term} className="v5-badge mica v5-tabular">
                        {term} +{Math.round(val.score * 100)}%
                        <button
                          type="button"
                          className="v5-chip-action"
                          disabled={busy}
                          onClick={() => void patchPreferences({ flip_concept: term }, `已将概念「${term}」翻转为降噪。`)}
                          title="翻转为自动降噪"
                          aria-label={`翻转概念 ${term} 极性`}
                        >
                          ⇄
                        </button>
                        <button
                          type="button"
                          className="v5-chip-action"
                          disabled={busy}
                          onClick={() => void forgetConcept(term)}
                          title="遗忘此概念"
                          aria-label={`遗忘偏好概念 ${term}`}
                        >
                          ×
                        </button>
                      </span>
                    ))}
                  </div>
                )}
                {suppressedConcepts.length > 0 && (
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                    <span style={{ fontSize: 12.5, color: "var(--v5-muted)" }}>自动降噪：</span>
                    {shownSuppressed.map(([term, val]) => (
                      <span key={term} className="v5-badge danger v5-tabular">
                        {term} {Math.round(val.score * 100)}%
                        <button
                          type="button"
                          className="v5-chip-action"
                          disabled={busy}
                          onClick={() => void patchPreferences({ flip_concept: term }, `已将概念「${term}」翻转为偏好。`)}
                          title="翻转为偏好保留"
                          aria-label={`翻转概念 ${term} 极性`}
                        >
                          ⇄
                        </button>
                        <button
                          type="button"
                          className="v5-chip-action"
                          disabled={busy}
                          onClick={() => void forgetConcept(term)}
                          title="遗忘此概念"
                          aria-label={`遗忘降噪概念 ${term}`}
                        >
                          ×
                        </button>
                      </span>
                    ))}
                  </div>
                )}
                {(hiddenConceptCount > 0 || conceptsExpanded) && (
                  <button type="button" className="v5-btn" style={{ alignSelf: "flex-start", padding: "2px 8px", fontSize: 11.5 }} onClick={() => setConceptsExpanded((v) => !v)}>
                    {conceptsExpanded ? "收起概念" : `展开其余 ${hiddenConceptCount} 个概念`}
                  </button>
                )}
                {typeEntries.length > 0 && (
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                    <span style={{ fontSize: 12.5, color: "var(--v5-muted)" }}>信息形态偏好：</span>
                    {typeEntries.map(([st, val]) => (
                      <span key={st} className={`v5-badge ${val.score >= 0 ? "info" : "neutral"} v5-tabular`}>
                        {SIGNAL_TYPE_LABELS[st] || st} {val.score >= 0 ? "+" : ""}
                        {Math.round(val.score * 100)}%
                        <button
                          type="button"
                          className="v5-chip-action"
                          disabled={busy}
                          onClick={() =>
                            void patchPreferences(
                              { forget_signal_type: st },
                              `已遗忘信息形态「${SIGNAL_TYPE_LABELS[st] || st}」偏好。`,
                            )
                          }
                          title="遗忘此信息形态偏好"
                          aria-label={`遗忘信息形态 ${SIGNAL_TYPE_LABELS[st] || st}`}
                        >
                          ×
                        </button>
                      </span>
                    ))}
                  </div>
                )}
                <div style={{ display: "flex", gap: 6, paddingTop: 4, borderTop: "1px dashed var(--v5-line)" }}>
                  <select
                    value={conceptPolarity}
                    onChange={(e) => setConceptPolarity(e.target.value as "prefer" | "suppress")}
                    aria-label="新概念极性"
                    style={{ borderRadius: 8, border: "1px solid var(--v5-line)", background: "var(--v5-field)", padding: "5px 8px", fontSize: 12.5 }}
                  >
                    <option value="prefer">偏好保留</option>
                    <option value="suppress">自动降噪</option>
                  </select>
                  <input
                    value={conceptTerm}
                    onChange={(e) => setConceptTerm(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        addConcept();
                      }
                    }}
                    placeholder="手动添加概念词，例如：KV Cache / 端侧推理"
                    maxLength={80}
                    style={{ flex: 1, minWidth: 0, borderRadius: 8, border: "1px solid var(--v5-line)", background: "var(--v5-field)", padding: "5px 10px", fontSize: 12.5 }}
                  />
                  <button
                    type="button"
                    className="v5-btn"
                    disabled={busy || !conceptTerm.trim()}
                    onClick={addConcept}
                  >
                    <Plus size={13} aria-hidden="true" /> 添加
                  </button>
                </div>
              </div>
            </div>

            <div>
              <div className="workspace-cardhead" style={{ marginBottom: 6 }}>
                <h3 style={{ margin: 0, fontSize: 14 }}>3. 筛选准则（可编辑 / 锁定优先）</h3>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 7 }}>
                {rules.map((rule) => {
                  const isEditing = editingRuleId === rule.id;
                  const replay = rule.replay;
                  const stage = replay && ({
                    pending: "试用中，待验证", improved: "验证通过", no_gain: "暂无增益，未加分", rejected: "已停用",
                  })[replay.status];
                  return (
                    <div key={rule.id} className="v5-rule-item" style={{ flexWrap: isEditing ? "wrap" : undefined }}>
                      {isEditing ? (
                        <div style={{ display: "flex", gap: 6, width: "100%", alignItems: "center", flexWrap: "wrap" }}>
                          <select
                            value={editRulePolarity}
                            onChange={(e) => setEditRulePolarity(e.target.value as "prefer" | "suppress")}
                            aria-label="准则极性"
                            style={{ borderRadius: 8, border: "1px solid var(--v5-line)", background: "var(--v5-surface)", padding: "4px 7px", fontSize: 12 }}
                          >
                            <option value="prefer">优先保留</option>
                            <option value="suppress">自动降噪</option>
                          </select>
                          <input
                            value={editRuleText}
                            onChange={(e) => setEditRuleText(e.target.value)}
                            maxLength={240}
                            style={{ flex: 1, minWidth: 160, borderRadius: 8, border: "1px solid var(--v5-line)", background: "var(--v5-surface)", padding: "4px 9px", fontSize: 12.5 }}
                          />
                          <button
                            type="button"
                            className="v5-btn primary"
                            style={{ padding: "3px 9px", fontSize: 12 }}
                            disabled={busy || !editRuleText.trim()}
                            onClick={() => void commitRuleEdit(rule.id)}
                          >
                            保存
                          </button>
                          <button
                            type="button"
                            className="v5-btn"
                            style={{ padding: "3px 8px", fontSize: 12 }}
                            disabled={busy}
                            onClick={() => setEditingRuleId(null)}
                          >
                            取消
                          </button>
                        </div>
                      ) : (
                        <>
                          <div style={{ minWidth: 0, flex: "1 1 220px", overflowWrap: "anywhere" }}>
                            <p style={{ margin: "0 0 2px", fontSize: 12.5 }}>
                              <span className={`v5-badge ${rule.polarity === "prefer" ? "mica" : "danger"}`} style={{ marginRight: 6 }}>
                                {stage || (rule.polarity === "prefer" ? "优先保留" : "自动降噪")}
                              </span>
                              {rule.text}
                            </p>
                            {rule.match_when && <div style={{ fontSize: 12 }}>
                              <div>关注 {rule.match_when}</div>
                              <div>不足以判断的情形 · {rule.not_enough}</div>
                            </div>}
                            <small style={{ color: "var(--v5-muted)", fontSize: 11 }}>
                              {[rule.domain, rule.topic_branch, rule.evidence].filter(Boolean).join(" · ")}
                              {replay && ` · 独立评价 ${replay.evaluated} 篇`}
                              {replay?.matched != null && ` · 命中 ${replay.matched} 篇`}
                            </small>
                          </div>
                          <div style={{ display: "flex", gap: 5, flex: "none" }}>
                            <button
                              type="button"
                              className="v5-btn"
                              style={{ padding: "3px 7px", fontSize: 11 }}
                              disabled={busy}
                              aria-label="编辑条款"
                              onClick={() => {
                                setEditingRuleId(rule.id);
                                setEditRulePolarity(rule.polarity);
                                setEditRuleText(rule.text);
                              }}
                            >
                              <Pencil size={12} aria-hidden="true" />
                            </button>
                            <button
                              type="button"
                              className={`v5-btn ${rule.locked ? "soft" : ""}`}
                              style={{ padding: "3px 8px", fontSize: 11 }}
                              disabled={busy}
                              onClick={() =>
                                void saveRules(
                                  rules.map((r) => (r.id === rule.id ? { ...r, locked: !r.locked } : r)),
                                  rule.locked ? "已解除条款锁定。" : "已锁定条款，后台演化将优先保留。",
                                )
                              }
                            >
                              {rule.locked ? <Lock size={12} aria-hidden="true" /> : <Unlock size={12} aria-hidden="true" />}
                              {rule.locked ? "已锁定" : "锁定"}
                            </button>
                            <button
                              type="button"
                              className="v5-btn"
                              style={{ padding: "3px 7px" }}
                              disabled={busy}
                              aria-label="删除条款"
                              onClick={() =>
                                void saveRules(
                                  rules.filter((r) => r.id !== rule.id),
                                  "已删除筛选条款。",
                                )
                              }
                            >
                              <Trash2 size={12} aria-hidden="true" />
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  );
                })}
              </div>

              <div style={{ display: "flex", gap: 6, marginTop: 8 }}>
                <select
                  value={newPolarity}
                  onChange={(e) => setNewPolarity(e.target.value as "prefer" | "suppress")}
                  style={{ borderRadius: 8, border: "1px solid var(--v5-line)", background: "var(--v5-field)", padding: "5px 8px", fontSize: 12.5 }}
                >
                  <option value="prefer">优先保留</option>
                  <option value="suppress">自动降噪</option>
                </select>
                <input
                  value={newText}
                  onChange={(e) => setNewText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      addRule();
                    }
                  }}
                  placeholder="补充一条明确偏好，例如：优先包含压测延迟数据"
                  maxLength={240}
                  style={{ flex: 1, minWidth: 0, borderRadius: 8, border: "1px solid var(--v5-line)", background: "var(--v5-field)", padding: "6px 10px", fontSize: 12.5 }}
                />
                <button type="button" className="v5-btn primary" disabled={busy || !newText.trim()} onClick={addRule}>
                  <Plus size={13} aria-hidden="true" /> 添加
                </button>
              </div>
            </div>

            <details className="v5-taste-fold">
              <summary>
                <span>4. 追踪锚点与信源域名</span>
                <small>{anchorCount} 锚点 · {provenHosts.length} 高信噪{noisyHosts.length ? ` · ${noisyHosts.length} 降噪` : ""} ▾</small>
              </summary>
              <div className="v5-taste-fold-body">
                {anchorCount > 0 ? (
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    {taste!.active_anchors.map((anchor, idx) => <span key={`${anchor}-${idx}`} className="v5-badge info">{anchor}</span>)}
                  </div>
                ) : (
                  <span className="workspace-note">暂无活跃追踪锚点。</span>
                )}
                {(provenHosts.length > 0 || noisyHosts.length > 0) && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 6, paddingTop: 6, borderTop: "1px dashed var(--v5-line)" }}>
                    {provenHosts.length > 0 && (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                        <span style={{ fontSize: 12, color: "var(--v5-muted)" }}>高信噪域名：</span>
                        {provenHosts.map((host) => <span key={`ph-${host}`} className="v5-badge mica">{host}</span>)}
                      </div>
                    )}
                    {noisyHosts.length > 0 && (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                        <span style={{ fontSize: 12, color: "var(--v5-muted)" }}>降噪域名：</span>
                        {noisyHosts.map((host) => <span key={`nh-${host}`} className="v5-badge danger">{host}</span>)}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </details>

            <details className="v5-taste-fold">
              <summary>
                <span>5. 最近行为与睡梦演变记录</span>
                <small>{deltaList.length} 条记录 ▾</small>
              </summary>
              <div className="v5-taste-fold-body">
                {deltaList.map((d, idx) => (
                  <div key={`${d.at}-${idx}`} style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "baseline" }}>
                    <div style={{ minWidth: 0 }}>
                      <span className="v5-badge info" style={{ marginRight: 6 }}>{d.action}</span>
                      <span>《{d.target}》→ {d.effect}</span>
                    </div>
                    {d.at && <span style={{ fontSize: 11, color: "var(--v5-muted)", whiteSpace: "nowrap" }}>{date(d.at)}</span>}
                  </div>
                ))}
                {!deltaList.length && <span className="workspace-note">暂无近期变更记录。</span>}
              </div>
            </details>
          </>
        )}
        </>
        )}
        </div>
      </section>
    </div>
  );
}
