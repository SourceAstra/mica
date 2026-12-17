import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import {
  Archive,
  ArrowUpRight,
  BookOpen,
  Calendar,
  Check,
  ChevronDown,
  ChevronRight,
  Compass,
  EyeOff,
  FileText,
  Inbox,
  Layers,
  Link2,
  Lock,
  PenLine,
  Pin,
  Plus,
  Radar,
  RotateCcw,
  Tag,
} from "lucide-react";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { api, message } from "./api";
import { BranchCreateModal } from "./BranchCreateModal";
import { CreateOutputModal, type CreateOutputPreset, type CreationRefItem } from "./CreateOutputModal";
import { branchMatchKey, findingDisplay } from "./deepIntel";
import { DigKeywordsModal } from "./DigKeywordsModal";
import { fetchAppTimeoutMs } from "./modelPool";
import { TechnicalReadingAction } from "./TechnicalReading";
import { TopicBriefModal } from "./TopicBriefModal";
import { TopicSynthesisPanel } from "./TopicSynthesisPanel";
import { KeepTopicsModal } from "./TopicTagsModal";
import type {
  DeepIntelFinding,
  DomainBranch,
  Output,
  ResearchTopicView,
  TopicLinkedColumn,
  TopicResearchIntent,
  TopicSynthesis,
  VaultTopicCluster,
} from "./types";
import { Card, Empty, Modal, Tabs } from "./ui";

const INTENT_LABELS: Partial<Record<TopicResearchIntent, string>> = {
  evidence: "挖实证与反例",
  latest: "查最新进展",
  debate: "找分歧与替代方案",
};

type HuntSnapshot = {
  target: string;
  op: AiOperation | null;
  seq: number;
  consumedSeq: number;
  targetId: string;
  notice: string;
  error: string;
};
let huntSnap: HuntSnapshot = { target: "", op: null, seq: 0, consumedSeq: 0, targetId: "", notice: "", error: "" };
const huntListeners = new Set<() => void>();
const updateHunt = (patch: Partial<HuntSnapshot>) => {
  huntSnap = { ...huntSnap, ...patch };
  huntListeners.forEach((fn) => fn());
};
const subscribeHunt = (fn: () => void) => {
  huntListeners.add(fn);
  return () => { huntListeners.delete(fn); };
};
const getHuntSnapshot = () => huntSnap;

async function startBackgroundHunt(targetId: string, scope?: "featured", intent: TopicResearchIntent = "auto"): Promise<void> {
  if (huntSnap.op) return;
  const op = newAiOperation();
  updateHunt({ target: scope === "featured" ? "featured" : targetId, op, notice: "", error: "" });
  let nextNotice = "";
  let nextError = "";
  try {
    const timeoutMs = await fetchAppTimeoutMs("research", 30, scope === "featured" ? 3 : 1);
    const res = await api<{ status?: string; found?: number; total_found?: number; scanned?: number; message?: string }>(
      "/deep-intel/run",
      {
        method: "POST",
        body: JSON.stringify(scope === "featured" ? { scope: "featured" } : { target_type: "branch", target_id: targetId, intent }),
        timeoutMs,
        signal: op.controller.signal,
        operation: op.operation,
      },
    );
    const intentLabel = INTENT_LABELS[intent];
    if (res.status === "no_channel") {
      nextError = res.message || "未配置可用联网搜索或学术引擎，无法执行定向深挖。";
    } else if (scope === "featured") {
      nextNotice = `已完成 ${res.scanned ?? 0} 个重点专题定向深挖，发现 ${res.total_found ?? 0} 条高价值增量证据。`;
    } else if ((res.found ?? 0) > 0) {
      nextNotice = `${intentLabel ? `${intentLabel}完成：` : "定向深挖"}新增 ${res.found} 条高价值增量证据。`;
    } else {
      nextNotice = res.message || `${intentLabel ? `${intentLabel}：` : ""}本轮深挖无实质新证据增量，已静默跳过。`;
    }
  } catch (e) {
    if (isStopped(op)) nextNotice = "已停止定向深挖。";
    else nextError = message(e);
  } finally {
    if (huntSnap.op === op) {
      updateHunt({
        target: "",
        op: null,
        seq: huntSnap.seq + 1,
        targetId: scope !== "featured" && targetId ? targetId : "",
        notice: nextNotice,
        error: nextError,
      });
    }
  }
}

function TopicTimelineView({
  findings,
  loading,
}: {
  findings: DeepIntelFinding[];
  loading: boolean;
}) {
  if (loading) {
    return <p className="v5-tr-empty">正在加载证据时间线…</p>;
  }
  const sorted = [...findings].sort((a, b) =>
    String(b.created_at || "").localeCompare(String(a.created_at || "")),
  );
  const grouped: { day: string; items: DeepIntelFinding[] }[] = [];
  for (const item of sorted) {
    const day = item.created_at ? item.created_at.slice(0, 10) : "未知日期";
    const last = grouped[grouped.length - 1];
    if (last && last.day === day) last.items.push(item);
    else grouped.push({ day, items: [item] });
  }
  if (!grouped.length) {
    return <p className="v5-tr-empty">暂无深挖收集记录，可点击左侧「定向深挖」主动追索一手增量。</p>;
  }
  return (
    <div className="v5-tr-synthesis">
      <small style={{ color: "var(--v5-muted)", fontWeight: 600 }}>
        证据链收集时间线与要点（共 {sorted.length} 条 · 按收录日期聚合为 {grouped.length} 个时间节点）
      </small>
      <ol className="v5-tr-timeline">
        {grouped.map((g) => (
          <li key={g.day} className="v5-tr-tl-item">
            <span className="v5-tr-tl-dot" aria-hidden="true" />
            <div className="v5-tr-tl-day">
              <span className="v5-tr-tl-time"><Calendar size={13} aria-hidden="true" /> {g.day}</span>
              <span className="v5-badge mica">本日收录 {g.items.length} 条</span>
            </div>
            <div className="v5-tr-tl-entries">
              {g.items.map((f) => {
                const { tone, impactLabel } = findingDisplay(f);
                const hhmm = f.created_at && f.created_at.length >= 16 ? f.created_at.slice(11, 16) : "";
                return (
                  <div key={f.id} className="v5-tr-tl-entry">
                    <div className="v5-tr-tl-meta">
                      {hhmm && <span>{hhmm}</span>}
                      {f.published_at && <span>原件发布 {f.published_at.slice(0, 10)}</span>}
                      <span className={`v5-badge ${tone}`}>{impactLabel}</span>
                      {f.status === "kept" && (
                        <span className="v5-badge ok"><Check size={11} aria-hidden="true" /> 已入智库</span>
                      )}
                      {f.source && <span>{f.source}</span>}
                    </div>
                    <a className="v5-tr-tl-title" href={f.url} target="_blank" rel="noreferrer">
                      {f.title}
                    </a>
                    {f.key_params && <p className="v5-tr-tl-point"><b>核心要点：</b>{f.key_params}</p>}
                    {f.summary && (
                      <p className="v5-tr-tl-point" style={{ color: "var(--v5-muted)" }}>{f.summary}</p>
                    )}
                  </div>
                );
              })}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

function TopicEvidenceList({
  findings,
  loading,
  onKeep,
  onDismiss,
  onReaderClose,
}: {
  findings: DeepIntelFinding[];
  loading: boolean;
  onKeep: (finding: DeepIntelFinding) => void;
  onDismiss: (finding: DeepIntelFinding) => void;
  onReaderClose: () => void;
}) {
  if (loading) {
    return <p className="v5-tr-empty">正在加载深挖证据…</p>;
  }
  if (!findings.length) {
    return <p className="v5-tr-empty">该专题暂无深挖证据，可点击左侧「定向深挖」主动追索一手增量。</p>;
  }
  return (
    <section className="v5-tr-evidence-list">
      {findings.map((f) => {
        const { host, meta, tone, impactLabel: label } = findingDisplay(f);
        return (
          <article key={f.id} className={f.status === "kept" ? "v5-tr-evidence is-kept" : "v5-tr-evidence"}>
            <div className="v5-tr-evidence-meta">
              <span className={`v5-badge ${tone}`}>{label}</span>
              {host && (
                <a className="v5-tr-src" href={f.url} target="_blank" rel="noreferrer" title="打开原件">
                  <span>{host}</span>
                  <ArrowUpRight size={12} aria-hidden="true" />
                </a>
              )}
              {meta && <span>{meta}</span>}
              {f.status === "kept" && (
                <span className="v5-badge ok" style={{ marginLeft: "auto" }}>
                  <Check size={11} aria-hidden="true" /> 已入智库
                </span>
              )}
            </div>
            <a className="v5-tr-evidence-title" href={f.url} target="_blank" rel="noreferrer">
              {f.title}
            </a>
            {f.key_params && <p><b>参数：</b>{f.key_params}</p>}
            <p>{f.summary}</p>
            {(f.why_relevant || f.suggested_action) && (
              <p className="v5-tr-evidence-value">
                {f.why_relevant ? `关联价值：${f.why_relevant}` : ""}
                {f.suggested_action ? `${f.why_relevant ? " · " : ""}建议：${f.suggested_action}` : ""}
              </p>
            )}
            <div className="v5-tr-evidence-actions">
              <div className="v5-tr-card-head">
                <TechnicalReadingAction
                  targetType={f.status === "kept" && f.kept_item_id ? "item" : "candidate"}
                  targetId={f.status === "kept" && f.kept_item_id ? f.kept_item_id : f.id}
                  label={f.status === "kept" || f.has_original ? "阅读原文" : "取回原文"}
                  className="v5-btn"
                  onClose={onReaderClose}
                />
                <div className="v5-fb-group" role="group" aria-label="深挖证据操作">
                  {f.status !== "kept" && (
                    <button
                      type="button"
                      className="v5-fb-seg v5-tr-ev-keep"
                      disabled={!f.has_original}
                      title={f.has_original ? "将已取回的原文存入智库" : "请先点击「取回原文」在阅读器中获取原文后再存入智库"}
                      onClick={() => onKeep(f)}
                    >
                      <Inbox size={13} className="ev-icon v5-tr-ic-ok" aria-hidden="true" /><span>存入智库</span>
                    </button>
                  )}
                  <button
                    type="button"
                    className="v5-fb-seg v5-tr-ev-dismiss"
                    title={f.status === "kept" ? "从本专题证据链移出（不删除已入智库的文章）" : "忽略并删除此噪声证据"}
                    onClick={() => onDismiss(f)}
                  >
                    <EyeOff size={13} className="ev-icon v5-tr-ic-danger" aria-hidden="true" /><span>忽略</span>
                  </button>
                </div>
              </div>
            </div>
          </article>
        );
      })}
    </section>
  );
}

function TopicBindColumnModal({
  branchId,
  branchName,
  linkedCol,
  onClose,
  onBound,
  onError,
}: {
  branchId: string;
  branchName: string;
  linkedCol: TopicLinkedColumn | null;
  onClose: () => void;
  onBound: (noticeText: string) => void;
  onError: (msg: string) => void;
}) {
  const [clusters, setClusters] = useState<VaultTopicCluster[]>([]);
  const [busy, setBusy] = useState(true);
  const [modalError, setModalError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setBusy(true);
    setModalError("");
    void api<{ clusters: VaultTopicCluster[] }>("/library/clusters?limit=30&include_archive=0", {
      signal: controller.signal,
    })
      .then((res) => {
        if (!controller.signal.aborted) {
          setClusters((res.clusters || []).filter((c) => c.count > 0));
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          const msg = message(err);
          setModalError(msg);
          onError(msg);
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setBusy(false);
      });
    return () => controller.abort();
  }, [branchId, onError]);

  const applyBindColumn = async (columnName: string, subtopicTitle: string) => {
    setBusy(true);
    setModalError("");
    onError("");
    try {
      await api(`/domains/branches/${encodeURIComponent(branchId)}/bind-column`, {
        method: "POST",
        body: JSON.stringify({ column_name: columnName, subtopic_title: subtopicTitle }),
      });
      onBound(
        columnName
          ? `已关联知识专栏「${columnName}${subtopicTitle ? ` · ${subtopicTitle}` : ""}」。`
          : "已解除知识专栏关联。",
      );
    } catch (err) {
      const msg = message(err);
      setModalError(msg);
      onError(msg);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={`关联知识专栏 · ${branchName}`} close={() => { if (!busy) onClose(); }}>
      <div className="workspace-stack" style={{ gap: 10 }}>
        {modalError && <p className="workspace-error" role="alert" style={{ margin: 0 }}>{modalError}</p>}
        <div className="v5-tr-picker-head">
          <small style={{ color: "var(--v5-muted)" }}>
            {linkedCol
              ? `当前已关联：${linkedCol.column_name}${linkedCol.subtopic_title ? ` · ${linkedCol.subtopic_title}` : ""}`
              : "当前尚未关联智库中的真实知识专栏，请在下方选择关联以联动跳转与库内原件底座。"}
          </small>
          {linkedCol?.explicit && (
            <button
              type="button"
              className="v5-btn"
              disabled={busy}
              onClick={() => void applyBindColumn("", "")}
            >
              解除关联
            </button>
          )}
        </div>
        <div className="v5-tr-qa-list" style={{ gap: 8 }}>
          {busy && clusters.length === 0 ? (
            <p className="workspace-note">正在读取智库真实知识专栏…</p>
          ) : clusters.length === 0 ? (
            <Empty>智库中暂无知识专栏，请先导入资料或整理专栏。</Empty>
          ) : (
            clusters.map((cl) => (
              <div key={cl.topic} className="v5-tr-bind-group">
                <div className="v5-tr-picker-head">
                  <span className="v5-tr-card-head">
                    <b>{cl.topic}</b>
                    <span className="v5-badge neutral v5-tabular">{cl.count} 篇</span>
                  </span>
                  <button
                    type="button"
                    className={`v5-btn${linkedCol?.column_name === cl.topic && !linkedCol.subtopic_title ? " primary" : ""}`}
                    disabled={busy}
                    onClick={() => void applyBindColumn(cl.topic, "")}
                  >
                    绑定整栏
                  </button>
                </div>
                {(cl.subtopics || []).length > 0 && (
                  <div className="v5-tr-bind-subs">
                    {(cl.subtopics || []).map((sub) => {
                      const active = linkedCol?.column_name === cl.topic && linkedCol.subtopic_title === sub.title;
                      return (
                        <button
                          key={sub.id}
                          type="button"
                          className={`v5-btn${active ? " primary" : ""}`}
                          disabled={busy}
                          onClick={() => void applyBindColumn(cl.topic, sub.title)}
                        >
                          {sub.title} ({sub.doc_count})
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            ))
          )}
        </div>
      </div>
    </Modal>
  );
}

export function TopicResearchWorkbench({
  domains,
  initialTopicId,
  refreshKey,
  onChanged,
  openColumn,
  openKnowledge,
  openItemId,
  openOutput,
}: {
  domains: string[];
  initialTopicId?: string;
  refreshKey: number;
  onChanged: () => void;
  openColumn: (columnName: string, subtopicTitle?: string) => void;
  openKnowledge: (pageId: string) => void;
  openItemId: (itemId: string) => void;
  openOutput: (output: Output) => void;
}) {
  const [branches, setBranches] = useState<DomainBranch[]>([]);
  const [selectedTarget, setSelectedTarget] = useState(initialTopicId || "");
  const [topicDetail, setTopicDetail] = useState<ResearchTopicView | null>(null);
  const [detailBusy, setDetailBusy] = useState(false);
  const hunt = useSyncExternalStore(subscribeHunt, getHuntSnapshot);
  const huntingTarget = hunt.target;
  const [keywordTarget, setKeywordTarget] = useState<DomainBranch | null>(null);
  const [keepTarget, setKeepTarget] = useState<DeepIntelFinding | null>(null);
  const [showCreateBranch, setShowCreateBranch] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [briefOpen, setBriefOpen] = useState(false);
  const [createPreset, setCreatePreset] = useState<CreateOutputPreset | null>(null);
  const [writeConfirm, setWriteConfirm] = useState<{ topic: ResearchTopicView; refs: CreationRefItem[]; unkept: number } | null>(null);
  const [writeBusy, setWriteBusy] = useState(false);
  const [bindOpen, setBindOpen] = useState(false);
  const [rightTab, setRightTab] = useState<"evidence" | "timeline" | "synthesis">("evidence");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const branchesReqRef = useRef<AbortController | null>(null);
  const detailReqRef = useRef<AbortController | null>(null);
  const writeReqRef = useRef<AbortController | null>(null);
  const selectedTargetRef = useRef("");

  const loadBranches = useCallback(() => {
    branchesReqRef.current?.abort();
    const controller = new AbortController();
    branchesReqRef.current = controller;
    setError("");
    void api<{ branches: DomainBranch[] }>("/domains/branches?include_archived=1", { signal: controller.signal })
      .then((r) => {
        if (!controller.signal.aborted) setBranches(r.branches || []);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      })
      .finally(() => {
        if (branchesReqRef.current === controller) branchesReqRef.current = null;
      });
  }, []);

  const loadTopicDetail = useCallback(async (topicId: string): Promise<ResearchTopicView | null> => {
    detailReqRef.current?.abort();
    if (!topicId) {
      detailReqRef.current = null;
      setTopicDetail(null);
      setDetailBusy(false);
      return null;
    }
    const controller = new AbortController();
    detailReqRef.current = controller;
    setDetailBusy(true);
    try {
      const res = await api<{ topic: ResearchTopicView }>(`/topics/${encodeURIComponent(topicId)}`, {
        signal: controller.signal,
      });
      if (!controller.signal.aborted) {
        const t = res.topic || null;
        setTopicDetail(t);
        return t;
      }
    } catch (e) {
      if (!controller.signal.aborted) setError(message(e));
    } finally {
      if (detailReqRef.current === controller) {
        detailReqRef.current = null;
        setDetailBusy(false);
      }
    }
    return null;
  }, []);

  useEffect(() => {
    if (initialTopicId) setSelectedTarget(initialTopicId);
  }, [initialTopicId]);

  useEffect(() => {
    loadBranches();
  }, [loadBranches, refreshKey]);

  useEffect(() => () => {
    branchesReqRef.current?.abort();
    detailReqRef.current?.abort();
    writeReqRef.current?.abort();
  }, []);

  const activeBranches = branches.filter((b) => !b.archived).sort((a, b) => Number(b.locked) - Number(a.locked));
  const archivedBranches = branches.filter((b) => Boolean(b.archived));
  const effectiveTarget =
    selectedTarget && (branches.length === 0 || branches.some((b) => b.id === selectedTarget))
      ? selectedTarget
      : activeBranches[0]?.id || "";
  selectedTargetRef.current = effectiveTarget;
  const selectedBranch = branches.find((b) => b.id === effectiveTarget) || null;
  const existingKeys = useMemo(
    () => new Set(branches.map((b) => branchMatchKey(b.domain, b.name))),
    [branches],
  );
  const huntingTitle = huntingTarget === "featured"
    ? "重点专题"
    : activeBranches.find((b) => b.id === huntingTarget)?.name;

  useEffect(() => {
    void loadTopicDetail(effectiveTarget);
  }, [effectiveTarget, refreshKey, loadTopicDetail]);

  const refreshCurrent = useCallback(() => {
    loadBranches();
    if (selectedTargetRef.current) void loadTopicDetail(selectedTargetRef.current);
  }, [loadBranches, loadTopicDetail]);

  const keepFinding = async (finding: DeepIntelFinding, topics: string[], domain: string) => {
    const res = await api<{ kept_item_id?: string; item?: { id: string } }>(
      `/deep-intel/${encodeURIComponent(finding.id)}/keep`,
      { method: "POST", body: JSON.stringify({ topics, domain, require_original: true }) },
    );
    const itemId = res.kept_item_id || res.item?.id || "";
    setKeepTarget(null);
    setNotice(`已存入智库「${finding.title}」${itemId ? "，可点击「阅读原文」在伴读工作台精读。" : "。"}`);
    refreshCurrent();
    onChanged();
  };

  useEffect(() => {
    if (hunt.seq <= hunt.consumedSeq) return;
    huntSnap = { ...huntSnap, consumedSeq: hunt.seq };
    if (hunt.error) setError(hunt.error);
    if (hunt.notice) setNotice(hunt.notice);
    loadBranches();
    const refreshId = hunt.targetId || selectedTargetRef.current;
    if (refreshId) void loadTopicDetail(refreshId);
    onChanged();
  }, [hunt.seq, hunt.consumedSeq, hunt.error, hunt.notice, hunt.targetId, loadBranches, loadTopicDetail, onChanged]);

  const runHunt = (targetId: string, scope?: "featured", intent: TopicResearchIntent = "auto") => {
    if (scope !== "featured") setSelectedTarget(targetId);
    setError("");
    setNotice("");
    void startBackgroundHunt(targetId, scope, intent);
  };

  const openWritePreset = (topic: ResearchTopicView, refs: CreationRefItem[]) => {
    const lines: string[] = [`专题：${topic.title}（归属专栏：${topic.column_name}）`];
    if (topic.synthesis?.overview?.headline) lines.push(`\n【核心态势】\n${topic.synthesis.overview.headline}`);
    if (topic.synthesis?.comparison_matrix?.length) {
      lines.push("\n【对比维度与指标】");
      for (const row of topic.synthesis.comparison_matrix.slice(0, 6)) {
        lines.push(`- ${row.dimension}：${row.summary}（来源：${row.evidence_source}）`);
      }
    }
    if (topic.synthesis?.debate?.headline) lines.push(`\n【分歧与边界】\n${topic.synthesis.debate.headline}`);
    setCreatePreset({
      refs,
      title: topic.title,
      docType: topic.synthesis?.comparison_matrix?.length ? "comparison" : "tech_doc",
      instructions: lines.join("\n"),
    });
  };

  const openWriteModal = async (branch: DomainBranch | null = selectedBranch) => {
    if (!branch || writeBusy) return;
    writeReqRef.current?.abort();
    const controller = new AbortController();
    writeReqRef.current = controller;
    setWriteBusy(true);
    setError("");
    try {
      const res = await api<{ topic: ResearchTopicView }>(`/topics/${encodeURIComponent(branch.id)}`, {
        signal: controller.signal,
      });
      const topic = res.topic;
      if (!topic || controller.signal.aborted) return;
      if (topic.id === selectedTargetRef.current) setTopicDetail(topic);
      const keptRefs: CreationRefItem[] = topic.web_findings
        .filter((f) => f.status === "kept" && f.kept_item_id)
        .map((f) => ({ type: "item", id: f.kept_item_id!, title: f.title }));
      const vaultRefs: CreationRefItem[] = topic.vault_evidence.map((d) => ({
        type: d.page_id ? "knowledge_page" : "item",
        id: d.page_id || d.id,
        title: d.title,
        trust_tier: d.trust_tier,
      }));
      const seenRef = new Set<string>();
      const refs: CreationRefItem[] = [...vaultRefs, ...keptRefs]
        .filter((r) => (seenRef.has(r.id) ? false : (seenRef.add(r.id), true)))
        .slice(0, 8);
      const unkeptCount = topic.web_findings.filter((f) => f.status !== "kept").length;
      if (unkeptCount > 0) {
        setWriteConfirm({ topic, refs, unkept: unkeptCount });
        return;
      }
      openWritePreset(topic, refs);
    } catch (e) {
      if (!controller.signal.aborted) setError(message(e));
    } finally {
      if (writeReqRef.current === controller) {
        writeReqRef.current = null;
        setWriteBusy(false);
      }
    }
  };

  const handleSynthesizeSuccess = useCallback((topicId: string, synthesis: TopicSynthesis | null) => {
    setTopicDetail((prev) => (prev && prev.id === topicId ? { ...prev, synthesis } : prev));
  }, []);

  const mutateBranch = async (
    branch: DomainBranch,
    action: "lock" | "archive" | "restore",
    payload: Record<string, unknown>,
    noticeText?: string,
  ) => {
    setError("");
    try {
      await api(`/domains/branches/${encodeURIComponent(branch.id)}/${action}`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (noticeText) setNotice(noticeText);
      if (action === "archive" && branch.id === effectiveTarget && !showArchived) {
        setSelectedTarget("");
      }
      refreshCurrent();
      onChanged();
    } catch (err) {
      setError(message(err));
    }
  };

  const isDetailStale = Boolean(selectedBranch) && topicDetail?.id !== selectedBranch?.id;
  const currentFindings = topicDetail && topicDetail.id === effectiveTarget ? topicDetail.web_findings : [];
  const linkedCol = selectedBranch && topicDetail?.id === selectedBranch.id ? topicDetail.linked_column ?? null : null;

  const dismissFinding = async (f: DeepIntelFinding) => {
    try {
      const res = await api<{ detached?: boolean }>(`/deep-intel/${encodeURIComponent(f.id)}/dismiss`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      if (res?.detached) setNotice(`已从本专题证据链移出「${f.title}」（文章仍保留在智库）。`);
      refreshCurrent();
      onChanged();
    } catch (err) {
      setError(message(err));
    }
  };
  const topicPick = (id: string) => ({
    type: "button" as const,
    className: `workspace-fill v5-tr-topic${effectiveTarget === id ? " active" : ""}`,
    "aria-pressed": effectiveTarget === id,
    onClick: () => setSelectedTarget(id),
  });
  const topicCount = (b: DomainBranch) => {
    const cnt = topicDetail?.id === b.id ? topicDetail.web_findings.length : (b.finding_count ?? 0);
    return cnt > 0 ? <span className="v5-badge mica">证据 {cnt}</span> : null;
  };

  const deepHuntGuide = (
    <>
      <p style={{ margin: 0 }}>
        <b>专题研究</b>承接知识专栏的聚合选题，设立专属主动情报雷达并直通工坊创作。
      </p>
      <ul>
        <li><b>主动补盲，只留真增量</b>：跨公开检索与学术引擎追索一手证据，对照智库基线去重。</li>
        <li><b>先取回原文再入库</b>：点击「取回原文」在阅读器获取原文（支持浏览器取回兜底），核实后再选专栏存入智库。</li>
        <li><b>驱动精筛与反哺创作</b>：标为「重点追踪」同步加权每日信号流；随时导出简报或带已入库原件进入工坊开写。</li>
      </ul>
    </>
  );

  return (
    <>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}

      <div className="v5-tr-grid">
        <Card
          title="研究专题"
          icon={Layers}
          className="v5-tr-list"
          action={
            <div className="v5-tr-card-head">
              <AiStopButton
                className="v5-btn primary"
                busy={huntingTarget === "featured"}
                busyLabel="深挖中…"
                onStop={() => stopAiOperation(hunt.op)}
                onClick={() => void runHunt("", "featured")}
                disabled={Boolean(huntingTarget)}
                icon={<Radar size={14} aria-hidden="true" />}
              >
                重点专题深挖
              </AiStopButton>
              <button type="button" className="v5-btn" onClick={() => setShowCreateBranch(true)}>
                <Plus size={14} aria-hidden="true" /> 新建专题
              </button>
            </div>
          }
        >
          {activeBranches.length > 0 ? (
            <details className="v5-tr-guide">
              <summary>什么是专题研究？主动追索一手增量、驱动精筛加权、反哺工坊创作</summary>
              <div style={{ marginTop: 6 }}>{deepHuntGuide}</div>
            </details>
          ) : (
            <div className="v5-tr-guide">{deepHuntGuide}</div>
          )}

          {activeBranches.length ? (
            activeBranches.map((b) => {
              const isSelected = effectiveTarget === b.id;
              return (
                <div
                  key={b.id}
                  className={isSelected ? "v5-tr-card is-active" : "v5-tr-card"}
                  onClick={() => setSelectedTarget(b.id)}
                >
                  <div className="v5-tr-card-top">
                    <button {...topicPick(b.id)}>
                      <b>{b.domain} / {b.name}</b>
                    </button>
                    <div
                      className="v5-branch-tools"
                      role="group"
                      aria-label="专题管理操作"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <button
                        type="button"
                        className={`v5-branch-tool is-tag${b.keywords.length ? " is-active" : ""}`}
                        title={b.keywords.length ? `深挖关键字：${b.keywords.join("、")}` : "深挖关键字"}
                        aria-label="深挖关键字"
                        onClick={() => setKeywordTarget(b)}
                      >
                        <Tag size={13} className="bt-ic" aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        className={`v5-branch-tool is-pin${b.locked ? " is-pinned" : ""}`}
                        aria-pressed={b.locked}
                        aria-label={b.locked ? "取消重点追踪" : "设为重点追踪"}
                        title={b.locked ? "取消重点追踪" : "设为重点追踪"}
                        onClick={() => void mutateBranch(b, "lock", { locked: !b.locked })}
                      >
                        <Pin size={13} className="bt-ic" fill={b.locked ? "currentColor" : "none"} aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        className={`v5-branch-tool ${b.locked ? "is-locked" : "is-archive"}`}
                        disabled={b.locked}
                        title={b.locked ? "重点追踪专题请先取消钉选再归档" : "归档退场（停用深挖与加权，保留历史证据）"}
                        aria-label={b.locked ? "重点追踪专题不可直接归档" : "归档退场"}
                        onClick={() =>
                          void mutateBranch(
                            b,
                            "archive",
                            {},
                            `已归档专题「${b.name}」，历史深挖证据已保留，可在下方已归档列表随时恢复。`,
                          )
                        }
                      >
                        {b.locked
                          ? <Lock size={13} className="bt-ic" aria-hidden="true" />
                          : <Archive size={13} className="bt-ic" aria-hidden="true" />}
                      </button>
                    </div>
                  </div>
                  <div className="v5-tr-card-foot">
                    <div className="v5-tr-card-meta">
                      {topicCount(b)}
                      <small>
                        {b.locked ? "重点追踪" : "常规追踪"} ·{" "}
                        {b.keywords.length > 0 ? `${b.keywords.length} 个深挖词` : "默认深挖"}
                      </small>
                    </div>
                    <div className="v5-tr-card-actions" onClick={(e) => e.stopPropagation()}>
                      <AiStopButton
                        className="v5-btn"
                        busy={huntingTarget === b.id}
                        busyLabel="深挖中…"
                        onStop={() => stopAiOperation(hunt.op)}
                        onClick={() => void runHunt(b.id)}
                        disabled={Boolean(huntingTarget)}
                        title="定向深挖：跨公开检索与学术引擎追索一手增量证据"
                        icon={<Compass size={13} className="v5-tr-ic-info" aria-hidden="true" />}
                      >
                        深挖
                      </AiStopButton>
                      <span className="v5-tr-card-div" aria-hidden="true" />
                      <button
                        type="button"
                        className="v5-btn"
                        title="生成本专题研究简报"
                        onClick={() => {
                          setSelectedTarget(b.id);
                          setBriefOpen(true);
                        }}
                      >
                        <FileText size={13} className="v5-tr-ic-info" aria-hidden="true" /> 简报
                      </button>
                      <button
                        type="button"
                        className="v5-btn primary"
                        disabled={writeBusy}
                        title="带已入智库证据进入工坊撰写报告"
                        onClick={() => {
                          setSelectedTarget(b.id);
                          void openWriteModal(b);
                        }}
                      >
                        <PenLine size={13} aria-hidden="true" /> 报告
                      </button>
                    </div>
                  </div>
                </div>
              );
            })
          ) : (
            <Empty>尚无研究专题，可点击右上角「新建专题」从知识专栏立项，或手动新建。</Empty>
          )}

          {archivedBranches.length > 0 && (
            <div className="v5-tr-archived">
              <button
                type="button"
                className="v5-btn"
                aria-expanded={showArchived}
                onClick={() => setShowArchived((v) => !v)}
              >
                {showArchived ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                已归档专题（{archivedBranches.length}）
              </button>
              {showArchived && (
                <div style={{ marginTop: 8, opacity: 0.82 }}>
                  {archivedBranches.map((b) => (
                    <div key={b.id} className="workspace-row">
                      <button {...topicPick(b.id)}>
                        <b>
                          {b.domain} / {b.name}
                          {topicCount(b)}
                        </b>
                        <small>已归档{b.archived_at ? ` · ${b.archived_at.slice(0, 10)}` : ""} · 已停用深挖与加权</small>
                      </button>
                      <button
                        type="button"
                        className="v5-btn"
                        title="恢复长期追踪"
                        onClick={() => void mutateBranch(b, "restore", {}, `已恢复专题「${b.name}」的长期追踪。`)}
                      >
                        <RotateCcw size={13} aria-hidden="true" /> 恢复追踪
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </Card>

        <div className="workspace-stack">
          {selectedBranch && (
            <Card
              title={selectedBranch.name}
              icon={Radar}
              action={
                <div className="v5-tr-card-head">
                  {huntingTitle && (
                    <span className="v5-tr-running">
                      <span className="ai-spin" aria-hidden="true"><Radar size={13} /></span>
                      深挖中 · {huntingTitle}
                    </span>
                  )}
                  {linkedCol ? (
                    <div className="v5-tr-col-group">
                      <button
                        type="button"
                        className="v5-tr-col-pill"
                        title={`进入智库「${linkedCol.column_name}」${linkedCol.subtopic_title ? `并聚焦原始专题「${linkedCol.subtopic_title}」` : ""}`}
                        onClick={() => openColumn(linkedCol.column_name, linkedCol.subtopic_title || undefined)}
                      >
                        <BookOpen size={12} aria-hidden="true" />
                        <span>
                          {linkedCol.column_name}
                          {linkedCol.subtopic_title ? ` · ${linkedCol.subtopic_title}` : ""}
                        </span>
                        <ArrowUpRight size={12} aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        className="v5-tr-col-edit"
                        title="更换或解除关联的知识专栏"
                        aria-label="更换或解除关联的知识专栏"
                        onClick={() => setBindOpen(true)}
                      >
                        <Link2 size={12} aria-hidden="true" />
                      </button>
                    </div>
                  ) : !isDetailStale ? (
                    <button
                      type="button"
                      className="v5-tr-col-pill is-unbound"
                      title="当前专题尚未绑定智库真实知识专栏，点击关联"
                      onClick={() => setBindOpen(true)}
                    >
                      <Link2 size={12} aria-hidden="true" />
                      <span>关联知识专栏</span>
                    </button>
                  ) : null}
                </div>
              }
            >
              <div className="v5-tr-tabs-row">
                <Tabs
                  className="v5-segmented"
                  label="右栏视图切换"
                  active={rightTab}
                  onChange={(v) => setRightTab(v as "evidence" | "timeline" | "synthesis")}
                  items={[
                    { id: "evidence", label: `深挖证据 (${currentFindings.length})` },
                    { id: "timeline", label: `收集时间线 (${currentFindings.length})` },
                    { id: "synthesis", label: "合流研判" },
                  ]}
                />
              </div>

              {rightTab === "timeline" ? (
                <TopicTimelineView findings={currentFindings} loading={detailBusy && isDetailStale} />
              ) : rightTab === "synthesis" ? (
                <TopicSynthesisPanel
                  topicDetail={topicDetail && topicDetail.id === selectedBranch.id ? topicDetail : null}
                  detailBusy={detailBusy}
                  huntingBusy={Boolean(huntingTarget)}
                  onRunHunt={(intent) => void runHunt(selectedBranch.id, undefined, intent)}
                  onSynthesizeSuccess={handleSynthesizeSuccess}
                  openKnowledge={openKnowledge}
                  openItemId={openItemId}
                  onError={setError}
                  onNotice={setNotice}
                />
              ) : (
                <TopicEvidenceList
                  findings={currentFindings}
                  loading={detailBusy && isDetailStale}
                  onKeep={setKeepTarget}
                  onDismiss={(f) => void dismissFinding(f)}
                  onReaderClose={refreshCurrent}
                />
              )}
            </Card>
          )}
        </div>
      </div>

      {showCreateBranch && (
        <BranchCreateModal
          domains={domains}
          allowColumnPick
          existingKeys={existingKeys}
          onClose={() => setShowCreateBranch(false)}
          onCreated={(branch) => {
            setShowCreateBranch(false);
            setSelectedTarget(branch.id);
            setNotice(`已新建研究专题「${branch.domain} / ${branch.name}」`);
            loadBranches();
            onChanged();
          }}
        />
      )}

      {keywordTarget && (
        <DigKeywordsModal
          branch={keywordTarget}
          onClose={() => setKeywordTarget(null)}
          onSaved={() => {
            setKeywordTarget(null);
            refreshCurrent();
            onChanged();
          }}
        />
      )}

      {keepTarget && (
        <KeepTopicsModal
          title={keepTarget.title}
          suggestedDomain={keepTarget.domain}
          domains={domains}
          onClose={() => setKeepTarget(null)}
          onConfirm={(topics, domain) => keepFinding(keepTarget, topics, domain)}
        />
      )}

      {briefOpen && selectedBranch && (
        <TopicBriefModal
          topicId={selectedBranch.id}
          topicName={selectedBranch.name}
          onClose={() => setBriefOpen(false)}
          onError={setError}
          onNotice={setNotice}
        />
      )}

      {bindOpen && selectedBranch && (
        <TopicBindColumnModal
          branchId={selectedBranch.id}
          branchName={selectedBranch.name}
          linkedCol={linkedCol}
          onClose={() => setBindOpen(false)}
          onError={setError}
          onBound={(text) => {
            setBindOpen(false);
            setNotice(text);
            refreshCurrent();
            onChanged();
          }}
        />
      )}

      {writeConfirm && (
        <Modal title="确认撰写报告" close={() => setWriteConfirm(null)}>
          <div className="workspace-form">
            <p style={{ margin: 0, lineHeight: 1.6 }}>
              该专题还有 <strong>{writeConfirm.unkept}</strong> 条外网证据未存入智库，本次撰写只会携带已入库的{" "}
              <strong>{writeConfirm.refs.length}</strong> 篇原件。
            </p>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button type="button" className="v5-btn" onClick={() => setWriteConfirm(null)}>
                取消
              </button>
              <button
                type="button"
                className="v5-btn primary"
                onClick={() => {
                  const pending = writeConfirm;
                  setWriteConfirm(null);
                  openWritePreset(pending.topic, pending.refs);
                }}
              >
                继续撰写
              </button>
            </div>
          </div>
        </Modal>
      )}

      {createPreset && (
        <CreateOutputModal
          preset={createPreset}
          close={() => setCreatePreset(null)}
          created={(created) => {
            setCreatePreset(null);
            onChanged();
            openOutput(created);
          }}
        />
      )}
    </>
  );
}
