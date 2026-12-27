import { useEffect, useRef, useState } from "react";
import { api, date, message } from "./api";
import { newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { MarkdownView } from "./MarkdownView";
import type { AuditIssue, MissingEvidence, Output, VerificationCheck } from "./types";
import { StatusPill, Tabs, useElapsedSeconds, withLocalConfirm } from "./ui";

type Audit = {
  id: string;
  revision_id: string;
  status: "pass" | "revise" | "block";
  overall_score?: number | null;
  four_dim_scores?: {
    accuracy?: number;
    rigor?: number;
    depth?: number;
    clarity?: number;
  } | null;
  audit_weights?: {
    accuracy?: number;
    rigor?: number;
    depth?: number;
    clarity?: number;
  } | null;
  pass_score?: number | null;
  summary?: string;
  issues?: AuditIssue[];
  missing_evidence?: MissingEvidence[];
  scope?: string;
  mode?: string;
  ai_error?: string;
  model_uid?: string;
  findings: { message: string; severity: string }[];
  verification_checks?: VerificationCheck[];
  created_at: string;
  revision_sha256: string;
};
type Release = {
  id: string;
  revision_id: string;
  created_at: string;
  scope: "internal" | "external";
  saved_time_band?: string;
  title: string;
};
type PillTone = "ok" | "warn" | "danger" | "neutral";
type AuditMode = "ai" | "human";

const OUTLET_LABELS: Record<string, string> = { internal: "内部资料", external: "对外发布" };
const SAVED_TIME_LABELS: Record<string, string> = {
  "<1h": "1 小时内",
  "1-4h": "1–4 小时",
  ">4h": "半天以上",
  uncertain: "不确定",
};
const CHECK_LABELS: Record<string, string> = {
  integrity: "完整性",
  attribution: "原文定位",
  entailment: "原文依据",
  applicability: "适用边界",
  independence: "来源独立性",
  currency: "时效性",
  contradiction: "一致性",
};
const CHECK_STATUS_LABELS: Record<string, string> = {
  PASS: "通过",
  FAIL: "未通过",
  UNKNOWN: "待确认",
  CONFLICT: "有冲突",
  NOT_APPLICABLE: "不适用",
};

// scope：ai_isolated = AI 评审；human_review = 人工结论；local_structural = 只做了基础检查（不算评审过）
function describeAudit(audit: Audit | null): { tone: PillTone; text: string } {
  if (!audit) return { tone: "neutral", text: "尚未审计" };
  const score = audit.overall_score != null ? ` · ${audit.overall_score.toFixed(1)}/10` : "";
  if (audit.scope === "human_review") {
    return audit.status === "pass"
      ? { tone: "ok", text: "人工审计：通过" }
      : { tone: "warn", text: "人工审计：需修订" };
  }
  if (audit.scope === "ai_isolated") {
    if (audit.status === "pass") return { tone: "ok", text: `AI 审计：通过${score}` };
    if (audit.status === "revise") return { tone: "warn", text: `AI 审计：需修订${score}` };
    return { tone: "danger", text: `AI 审计：未通过${score}` };
  }
  return { tone: "neutral", text: "仅基础检查 · 未评审" };
}

export function StudioActions({
  record,
  section,
  disabled,
  pinnedContext = "",
  pinnedLocal = false,
  modelUid = "",
  outlet = "internal",
  isAiLocked = false,
  refreshTrigger = 0,
  deepHunting = false,
  aiPhase = "idle",
  activeModelLabel = "",
  onStopPipeline,
  onReviseFromAudit,
  onHuntGap,
  onActionDone,
  onGoToAudit,
  onGoToPublish,
  onGoToCompare,
}: {
  record: Output;
  section: "audit" | "finalize";
  disabled: boolean;
  pinnedContext?: string;
  pinnedLocal?: boolean;
  modelUid?: string;
  outlet?: "internal" | "external";
  isAiLocked?: boolean;
  refreshTrigger?: number;
  deepHunting?: boolean;
  aiPhase?: "idle" | "drafting" | "auditing" | "finalizing" | "error";
  activeModelLabel?: string;
  onStopPipeline?: () => void;
  onReviseFromAudit?: (instruction: string) => void;
  onHuntGap?: (gapQuery: string) => void;
  onActionDone?: () => void;
  onGoToAudit?: () => void;
  onGoToPublish?: () => void;
  onGoToCompare?: () => void;
}) {
  const [audit, setAudit] = useState<Audit | null>(null);
  const [releases, setReleases] = useState<Release[]>([]);
  const [appendixText, setAppendixText] = useState("");
  const [shareText, setShareText] = useState("");
  const [auditMode, setAuditMode] = useState<AuditMode>("ai");
  const [humanVerdict, setHumanVerdict] = useState<"pass" | "revise" | "">("");
  const [humanNote, setHumanNote] = useState("");
  const [savedTimeBand, setSavedTimeBand] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [refresh, setRefresh] = useState(0);
  const mutation = useRef<AbortController | null>(null);
  const auditOp = useRef<AiOperation | null>(null);
  const base = `/outputs/${encodeURIComponent(record.id)}`;

  useEffect(() => {
    const controller = new AbortController();
    setAudit(null);
    setReleases([]);
    setLoading(true);
    setError("");
    Promise.all([
      api<{ audit: Audit | null }>(`${base}/audit`, { signal: controller.signal }),
      api<{ releases: Release[] }>(`${base}/releases`, { signal: controller.signal }),
    ])
      .then(([a, r]) => {
        if (controller.signal.aborted) return;
        const current = a.audit?.revision_id === record.revision_id ? a.audit : null;
        setAudit(current);
        setReleases(r.releases);
        // 已有人工结论时默认停在人工页签，并把上次结论带回表单
        if (current?.scope === "human_review") {
          setAuditMode("human");
          setHumanVerdict(current.status === "pass" ? "pass" : "revise");
          setHumanNote(current.summary || "");
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [base, record.revision_id, refresh, refreshTrigger]);

  useEffect(() => {
    setNotice("");
    setAppendixText("");
    setShareText("");
    setBusy("");
    setHumanVerdict("");
    setHumanNote("");
    return () => mutation.current?.abort();
  }, [base, record.revision_id]);

  const auditingNow = busy === "audit" || aiPhase === "auditing";
  const finalizingNow = busy === "finalize" || aiPhase === "finalizing";
  const pipelineLock = Boolean(aiPhase && aiPhase !== "idle" && aiPhase !== "error");
  const elapsedSec = useElapsedSeconds(auditingNow || finalizingNow);

  const perform = async (action: "audit" | "human_audit" | "finalize") => {
    if (disabled || busy || loading || pipelineLock) return;
    if (action === "human_audit" && !humanVerdict) return;
    if (action === "finalize" && !canFinalizeNow) return;
    // AI 审计可被用户主动停止：请求带操作 id，后端在检查点中止，不落审计结论。
    const op = newAiOperation();
    if (action === "audit") auditOp.current = op;
    const controller = op.controller;
    mutation.current?.abort();
    mutation.current = controller;
    setBusy(action);
    setError("");
    setNotice("");
    try {
      if (action === "audit") {
        await withLocalConfirm((allowLocal) =>
          api(`${base}/audit`, {
            method: "POST",
            signal: controller.signal,
            operation: op.operation,
            timeoutMs: 120000,
            body: JSON.stringify({
              revision_id: record.revision_id,
              outlet,
              mode: "ai",
              pinned_context: pinnedContext,
              pinned_local: pinnedLocal,
              model_uid: modelUid,
              allow_local: allowLocal,
            }),
          }),
        );
        if (controller.signal.aborted) return;
      } else if (action === "human_audit") {
        await api(`${base}/audit`, {
          method: "POST",
          signal: controller.signal,
          timeoutMs: 30000,
          body: JSON.stringify({
            revision_id: record.revision_id,
            outlet,
            mode: "human",
            verdict: humanVerdict,
            note: humanNote,
          }),
        });
        if (controller.signal.aborted) return;
        setNotice("已保存人工审计结论。");
      } else {
        // 当前修订有「评审过且通过」的审计就带上；否则走直接定稿（人工撰稿 / 已定稿过的 AI 稿）
        const withAudit = reviewed && audit?.status === "pass" ? audit : null;
        await api(`${base}/finalize`, {
          method: "POST",
          signal: controller.signal,
          timeoutMs: 30000,
          body: JSON.stringify(
            withAudit
              ? {
                  revision_id: record.revision_id,
                  audit_id: withAudit.id,
                  confirm: true,
                  outlet,
                  saved_time_band: savedTimeBand,
                }
              : {
                  revision_id: record.revision_id,
                  audit_id: "",
                  skip_audit: true,
                  confirm: true,
                  outlet,
                  saved_time_band: savedTimeBand,
                },
          ),
        });
        if (controller.signal.aborted) return;
        setNotice(`已定稿（${OUTLET_LABELS[outlet] ?? outlet}）。`);
      }
      setRefresh((value) => value + 1);
      onActionDone?.();
    } catch (e) {
      // 用户点了停止：请求已中止但没被更新的操作顶替（顶替时 mutation.current 已换人）。
      const stopped = controller.signal.aborted && mutation.current === controller;
      if (stopped) {
        if (action === "audit") setNotice("已停止 AI 审计。");
      } else if (!controller.signal.aborted) {
        setError(message(e));
      }
    } finally {
      const stopped = controller.signal.aborted && mutation.current === controller;
      if (!controller.signal.aborted || stopped) setBusy("");
      if (auditOp.current === op) auditOp.current = null;
    }
  };

  const loadAppendix = async (releaseId: string) => {
    setError("");
    try {
      const res = await api<{ content: string }>("/exports/evidence-appendix", {
        method: "POST",
        body: JSON.stringify({
          output_id: record.id,
          release_id: releaseId,
          format: "markdown",
        }),
      });
      setAppendixText(res.content);
    } catch (e) {
      setError(message(e));
    }
  };

  const loadShareCard = async () => {
    setError("");
    try {
      const res = await api<{ markdown: string }>("/exports/share-card", {
        method: "POST",
        body: JSON.stringify({
          kind: "comparison_matrix",
          target_id: record.id,
          confirm_public: true,
        }),
      });
      setShareText(res.markdown);
    } catch (e) {
      setError(message(e));
    }
  };

  const blocked = disabled || loading || Boolean(busy) || pipelineLock;
  // 经 AI 或人工评审过（仅基础检查不算）；AI 撰稿首次定稿必须满足
  const reviewed = Boolean(audit && audit.scope !== "local_structural");
  const canFinalizeNow = !isAiLocked || (audit?.status === "pass" && reviewed);
  const pill = describeAudit(audit);
  const latestRelease = releases[0];
  const currentReleased = latestRelease?.revision_id === record.revision_id;
  const humanBlocks =
    audit?.scope === "human_review" ? audit.findings.filter((f) => f.severity === "block") : [];

  const statusLines = (
    <>
      {disabled && <p role="status">请先保存当前修改，再执行审计或定稿。</p>}
      {aiPhase === "drafting" && !disabled && section === "audit" && (
        <p role="status">AI 正在流式撰稿中，初稿完成后将自动执行独立审计。</p>
      )}
      {auditingNow && section === "audit" && (
        <div className="studio-audit-live" role="status" aria-live="polite">
          <span className="v5-chat-live-pill">
            <span className="v5-chat-live-dot" aria-hidden="true" />
            AI 独立审计中 · {activeModelLabel || "写作默认模型"}{elapsedSec > 0 ? ` · ${elapsedSec}s` : ""}
          </span>
          <small>正在隔离文稿与依据执行四维评分与核查…</small>
          <button
            type="button"
            className="workspace-btn"
            onClick={() => (busy === "audit" ? stopAiOperation(auditOp.current) : onStopPipeline?.())}
          >
            停止审计
          </button>
        </div>
      )}
      {finalizingNow && section === "finalize" && (
        <div className="studio-audit-live" role="status" aria-live="polite">
          <span className="v5-chat-live-pill">
            <span className="v5-chat-live-dot" aria-hidden="true" />
            正在自动定稿{elapsedSec > 0 ? ` · ${elapsedSec}s` : "…"}
          </span>
          <small>正在保存不可变定稿快照…</small>
        </div>
      )}
      {error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      {loading && <p role="status">正在读取…</p>}
    </>
  );

  if (section === "audit") {
    return (
      <section aria-label="审计" className="workspace-form">
        <h3>审计</h3>
        <p className="workspace-description">
          {isAiLocked
            ? "AI 撰稿须先通过审计才能定稿；AI 审计和人工审计任选其一。"
            : "可选。审一遍当前版本，发现问题可以直接让 AI 修订。"}
        </p>
        <div className="studio-audithead">
          <Tabs<AuditMode>
            className="v5-segmented"
            label="审计方式"
            active={auditMode}
            onChange={setAuditMode}
            items={[
              { id: "ai", label: "AI 审计" },
              { id: "human", label: "人工审计" },
            ]}
          />
          {auditingNow ? (
            <span className="v5-chat-live-pill">
              <span className="v5-chat-live-dot" aria-hidden="true" />
              AI 审计中
            </span>
          ) : (
            <StatusPill tone={pill.tone}>{pill.text}</StatusPill>
          )}
        </div>
        {statusLines}

        {auditMode === "ai" &&
          (audit?.scope === "ai_isolated" ? (
            <div className="workspace-stack">
              <div className="workspace-actions" style={{ margin: 0 }}>
                <small className="workspace-fill">审计于 {date(audit.created_at)}</small>
                {!auditingNow && (
                  <AiStopButton
                    className="workspace-btn"
                    busy={busy === "audit"}
                    busyLabel="正在审计…"
                    onStop={() => stopAiOperation(auditOp.current)}
                    onClick={() => void perform("audit")}
                    disabled={blocked}
                  >
                    重新审计
                  </AiStopButton>
                )}
              </div>

              {audit.four_dim_scores && (() => {
                const w = audit.audit_weights || { accuracy: 30, rigor: 25, depth: 25, clarity: 20 };
                const totalW = (w.accuracy || 0) + (w.rigor || 0) + (w.depth || 0) + (w.clarity || 0) || 100;
                const pct = (val?: number) => Math.round((100 * (val || 0)) / totalW);
                return (
                  <div className="workspace-card" style={{ padding: "10px 12px" }}>
                    <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center", marginBottom: 6 }}>
                      <strong>
                        综合评分：{audit.overall_score?.toFixed(1) ?? "-"} / 10
                        {audit.pass_score ? `（及格线 ≥ ${audit.pass_score.toFixed(1)}）` : ""}
                      </strong>
                      <small>准确度({pct(w.accuracy)}%): {audit.four_dim_scores.accuracy ?? "-"}</small>
                      <small>严谨度({pct(w.rigor)}%): {audit.four_dim_scores.rigor ?? "-"}</small>
                      <small>专业深度({pct(w.depth)}%): {audit.four_dim_scores.depth ?? "-"}</small>
                      <small>表达节奏({pct(w.clarity)}%): {audit.four_dim_scores.clarity ?? "-"}</small>
                    </div>
                    {audit.summary && <p style={{ margin: 0, fontSize: 12.5 }}>{audit.summary}</p>}
                  </div>
                );
              })()}

              {audit.issues && audit.issues.length > 0 && (
                <div className="workspace-card" style={{ padding: "10px 12px" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
                    <strong>需要修改 ({audit.issues.length})</strong>
                    {onReviseFromAudit && (
                      <button
                        type="button"
                        className="workspace-primary"
                        onClick={() =>
                          onReviseFromAudit(
                            "请逐条修复以下独立审计指出的问题，保持事实严谨且不删减已有关键证据：\n" +
                              audit.issues!
                                .map((it, idx) => `${idx + 1}. [${it.section}] ${it.problem} -> 建议：${it.fix_action}`)
                                .join("\n"),
                          )
                        }
                      >
                        一键修复全部问题
                      </button>
                    )}
                  </div>
                  {audit.issues.map((it, idx) => (
                    <div key={idx} className="workspace-row" style={{ alignItems: "flex-start" }}>
                      <span className="workspace-fill">
                        <div style={{ display: "flex", gap: 6, alignItems: "center", marginBottom: 2 }}>
                          <StatusPill tone={it.severity === "block" ? "danger" : "warn"}>
                            {it.severity === "block" ? "必须改" : "建议改"}
                          </StatusPill>
                          <b>{it.section}</b>
                        </div>
                        <small style={{ display: "block" }}>问题：{it.problem}</small>
                        {it.quote && <small style={{ display: "block", opacity: 0.75 }}>原句：「{it.quote}」</small>}
                        <small style={{ display: "block", color: "var(--v5-mica-strong)" }}>改法：{it.fix_action}</small>
                      </span>
                      {onReviseFromAudit && (
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={() =>
                            onReviseFromAudit(
                              `请针对「${it.section}」修改以下问题：${it.problem}。修改建议：${it.fix_action}`,
                            )
                          }
                        >
                          AI 修订
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {audit.missing_evidence && audit.missing_evidence.length > 0 && (
                <div className="workspace-card" style={{ padding: "10px 12px" }}>
                  <strong style={{ display: "block", marginBottom: 6 }}>
                    待补证 ({audit.missing_evidence.length})
                  </strong>
                  {audit.missing_evidence.map((me, idx) => (
                    <div key={idx} className="workspace-row">
                      <span className="workspace-fill">
                        <b>{me.gap}</b>
                        {me.suggested_query && <small>推荐检索词：{me.suggested_query}</small>}
                      </span>
                      {onHuntGap && (
                        <button
                          type="button"
                          className="workspace-btn"
                          disabled={deepHunting}
                          onClick={() => onHuntGap(me.suggested_query || me.gap)}
                        >
                          {deepHunting ? "深挖补证中…" : "联网深挖补证"}
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}

              <details className="v5-fold-panel">
                <summary>基础检查明细</summary>
                <div className="v5-fold-body workspace-stack">
                  {audit.findings.map((finding, i) => (
                    <p key={i} className="workspace-note" style={{ margin: 0 }}>
                      {finding.severity === "block" ? "阻断" : finding.severity === "warning" ? "提醒" : "说明"}
                      ：{finding.message}
                    </p>
                  ))}
                  {audit.verification_checks && audit.verification_checks.length > 0 && (
                    <div className="workspace-checks">
                      {audit.verification_checks.map((c) => (
                        <div key={c.dimension} className="workspace-checkrow">
                          <StatusPill
                            tone={
                              c.status === "PASS"
                                ? "ok"
                                : c.status === "FAIL"
                                  ? "danger"
                                  : c.status === "UNKNOWN" || c.status === "CONFLICT"
                                    ? "warn"
                                    : "neutral"
                            }
                          >
                            {CHECK_LABELS[c.dimension] ?? c.dimension}：{CHECK_STATUS_LABELS[c.status] ?? c.status}
                          </StatusPill>
                          <small>{c.reason}</small>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </details>
            </div>
          ) : (
            <div className="workspace-stack">
              {!auditingNow && (
                <div className="workspace-actions" style={{ margin: 0 }}>
                  <AiStopButton
                    className="workspace-primary"
                    busy={busy === "audit"}
                    busyLabel="正在审计…"
                    onStop={() => stopAiOperation(auditOp.current)}
                    onClick={() => void perform("audit")}
                    disabled={blocked}
                  >
                    开始 AI 审计
                  </AiStopButton>
                </div>
              )}
              {audit?.scope === "local_structural" && (
                <p className="workspace-note" style={{ margin: 0 }}>
                  {audit.ai_error
                    ? `上次 AI 审计没能完成（${audit.ai_error}）。可以重试，或改用人工审计直接给结论。`
                    : "上次只完成了基础检查，还没有做 AI 评审。可以现在审计，或改用人工审计直接给结论。"}
                </p>
              )}
              {audit?.scope === "human_review" && (
                <p className="workspace-note" style={{ margin: 0 }}>
                  当前版本已有人工结论（{audit.status === "pass" ? "通过" : "需修订"}），同一版本只保留最新一条审计，
                  运行 AI 审计会覆盖它。
                </p>
              )}
            </div>
          ))}

        {auditMode === "human" && (
          <div className="workspace-stack">
            <p className="workspace-description">由你直接给出结论，备注可选。</p>
            <div className="workspace-actions" style={{ margin: 0 }} role="group" aria-label="人工审计结论">
              {([["pass", "通过"], ["revise", "需修订"]] as const).map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  className={humanVerdict === value ? "workspace-primary" : "workspace-btn"}
                  aria-pressed={humanVerdict === value}
                  disabled={blocked}
                  onClick={() => setHumanVerdict(value)}
                >
                  {label}
                </button>
              ))}
            </div>
            <label>
              备注（可选）
              <textarea
                rows={2}
                value={humanNote}
                maxLength={500}
                disabled={blocked}
                onChange={(e) => setHumanNote(e.target.value)}
                placeholder="一句话说明结论依据，或指出要改的地方"
              />
            </label>
            <div className="workspace-actions" style={{ margin: 0 }}>
              <button
                type="button"
                className="workspace-primary"
                disabled={blocked || !humanVerdict}
                onClick={() => void perform("human_audit")}
              >
                {busy === "human_audit" ? "正在保存…" : "保存结论"}
              </button>
              {audit?.scope === "human_review" && <small>已保存 · {date(audit.created_at)}</small>}
            </div>
            {humanBlocks.length > 0 && (
              <p className="workspace-error" role="alert">
                正文还有未完成的地方，定稿前需要处理：{humanBlocks.map((f) => f.message).join("；")}
              </p>
            )}
          </div>
        )}
      </section>
    );
  }

  return (
    <section aria-label="定稿" className="workspace-form">
      <h3>定稿</h3>
      <p className="workspace-description">
        给当前版本留一份不可变快照，之后可以导出、派生渠道稿，并跟踪新证据对它的影响。
      </p>
      {statusLines}

      {isAiLocked && !canFinalizeNow && (
        <div className="v5-focus-banner" style={{ marginBottom: 8 }}>
          <span>AI 撰稿须先经「3.审计」通过（AI 审计或人工审计均可）。</span>
          {onGoToAudit && (
            <button type="button" className="workspace-primary" onClick={onGoToAudit}>
              前往审计
            </button>
          )}
        </div>
      )}

      {currentReleased && latestRelease ? (
        <div className="workspace-actions" style={{ margin: 0 }}>
          <StatusPill tone="ok">当前版本已定稿 · {date(latestRelease.created_at)}</StatusPill>
          {onGoToPublish && (
            <button type="button" className="workspace-primary" onClick={onGoToPublish}>
              去发布
            </button>
          )}
        </div>
      ) : (
        <>
          <div className="workspace-actions" style={{ margin: 0 }}>
            <button
              type="button"
              className="workspace-primary"
              disabled={blocked || !canFinalizeNow}
              onClick={() => void perform("finalize")}
            >
              {busy === "finalize" ? "正在定稿…" : releases.length ? "重新定稿" : "定稿"}
            </button>
          </div>
          <details className="v5-fold-panel">
            <summary>补充信息（可选）</summary>
            <div className="v5-fold-body">
              <label>
                本次产出节省时间
                <select
                  value={savedTimeBand}
                  disabled={blocked}
                  onChange={(e) => setSavedTimeBand(e.target.value)}
                >
                  <option value="">未填写</option>
                  <option value="<1h">&lt; 1 小时</option>
                  <option value="1-4h">1–4 小时</option>
                  <option value=">4h">半天以上</option>
                  <option value="uncertain">不确定</option>
                </select>
              </label>
            </div>
          </details>
        </>
      )}

      <h4>定稿记录</h4>
      {!loading && releases.length === 0 && <p>还没有定稿记录。</p>}
      {releases.map((release) => (
        <article key={release.id} className="workspace-noteitem" title={`修订 ${release.revision_id.slice(0, 8)}`}>
          <strong>{release.title}</strong>
          <p className="workspace-description">
            {date(release.created_at)} · {OUTLET_LABELS[release.scope] ?? release.scope}
            {release.saved_time_band ? ` · 节省 ${SAVED_TIME_LABELS[release.saved_time_band] ?? release.saved_time_band}` : ""}
            {release.revision_id === record.revision_id ? " · 当前版本" : ""}
          </p>
          <div className="workspace-actions" style={{ margin: "6px 0 0" }}>
            {(["markdown", "html"] as const).map((format) => (
              <a
                key={format}
                className="workspace-btn"
                aria-disabled={blocked}
                href={
                  blocked
                    ? undefined
                    : `/api/v1${base}/releases/${encodeURIComponent(release.id)}/export?format=${format}`
                }
                download
                onClick={(e) => {
                  if (blocked) e.preventDefault();
                }}
              >
                {format === "markdown" ? "下载 Markdown" : "下载安全 HTML"}
              </a>
            ))}
            <button
              type="button"
              className="workspace-btn"
              onClick={() => void loadAppendix(release.id)}
            >
              证据附录
            </button>
          </div>
        </article>
      ))}

      {appendixText && (
        <div>
          <h4>证据附录</h4>
          <MarkdownView content={appendixText} compact allowRemoteImages={false} />
        </div>
      )}

      {record.kind === "comparison" && (
        <div className="workspace-actions" style={{ margin: 0 }}>
          <button type="button" className="workspace-btn" onClick={() => void loadShareCard()}>
            生成公开对比分享卡
          </button>
        </div>
      )}
      {shareText && (
        <div>
          <h4>公开分享卡</h4>
          <MarkdownView content={shareText} compact allowRemoteImages={false} />
        </div>
      )}

      {onGoToCompare && (
        <p className="workspace-note" style={{ margin: 0 }}>
          想看各版本之间的差异？{" "}
          <button type="button" className="workspace-btn" onClick={onGoToCompare}>
            打开版本对比
          </button>
        </p>
      )}
    </section>
  );
}
