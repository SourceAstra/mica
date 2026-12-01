import { useEffect, useRef, useState } from "react";
import { api, date, message } from "./api";
import { MarkdownView } from "./MarkdownView";
import type { AuditIssue, MissingEvidence, Output, VerificationCheck } from "./types";
import { StatusPill } from "./ui";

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
  pass_score?: number;
  summary?: string;
  issues?: AuditIssue[];
  missing_evidence?: MissingEvidence[];
  scope?: string;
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
type Revision = Output & { body_sha256: string };
type Preview = { output: Output; body: string; body_sha256: string };

export function StudioActions({
  record,
  disabled,
  pinnedContext = "",
  modelUid = "",
  section = "both",
  isAiLocked = false,
  refreshTrigger = 0,
  onReviseFromAudit,
  onHuntGap,
  onActionDone,
  onGoToAudit,
}: {
  record: Output;
  disabled: boolean;
  pinnedContext?: string;
  modelUid?: string;
  section?: "audit" | "finalize" | "both";
  isAiLocked?: boolean;
  refreshTrigger?: number;
  onReviseFromAudit?: (instruction: string) => void;
  onHuntGap?: (gapQuery: string) => void;
  onActionDone?: () => void;
  onGoToAudit?: () => void;
}) {
  const [audit, setAudit] = useState<Audit | null>(null);
  const [releases, setReleases] = useState<Release[]>([]);
  const [revisions, setRevisions] = useState<Revision[]>([]);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewError, setPreviewError] = useState("");
  const [selected, setSelected] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [outlet, setOutlet] = useState<"internal" | "external">("internal");
  const [savedTimeBand, setSavedTimeBand] = useState("");
  const [appendixText, setAppendixText] = useState("");
  const [shareText, setShareText] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [refresh, setRefresh] = useState(0);
  const mutation = useRef<AbortController | null>(null);
  const base = `/outputs/${encodeURIComponent(record.id)}`;

  useEffect(() => {
    const controller = new AbortController();
    setAudit(null);
    setReleases([]);
    setRevisions([]);
    setConfirmed(false);
    setLoading(true);
    setError("");
    Promise.all([
      api<{ audit: Audit | null }>(`${base}/audit`, { signal: controller.signal }),
      api<{ releases: Release[] }>(`${base}/releases`, { signal: controller.signal }),
      api<{ revisions: Revision[] }>(`${base}/revisions`, { signal: controller.signal }),
    ])
      .then(([a, r, v]) => {
        if (controller.signal.aborted) return;
        setAudit(a.audit?.revision_id === record.revision_id ? a.audit : null);
        setReleases(r.releases);
        setRevisions(v.revisions);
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
    setSelected("");
    setPreview(null);
    setNotice("");
    setAppendixText("");
    setShareText("");
    setBusy("");
    return () => mutation.current?.abort();
  }, [base, record.revision_id]);

  useEffect(() => {
    if (!selected) {
      setPreview(null);
      return;
    }
    const controller = new AbortController();
    setPreview(null);
    setPreviewError("");
    api<Preview>(`${base}/revisions/${encodeURIComponent(selected)}`, {
      signal: controller.signal,
    })
      .then((value) => {
        if (!controller.signal.aborted) setPreview(value);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setPreviewError(message(e));
      });
    return () => controller.abort();
  }, [base, selected]);

  const perform = async (
    action: "audit" | "finalize" | "finalize_skip",
    mode: "ai" | "structural" = "ai",
  ) => {
    const canFinalizeDirectly = !isAiLocked;
    if (
      disabled ||
      busy ||
      loading ||
      (action === "finalize" && !confirmed) ||
      (action === "finalize" && !canFinalizeDirectly && audit?.status !== "pass")
    )
      return;
    const useSkip = action === "finalize_skip" || (action === "finalize" && audit?.status !== "pass");
    const controller = new AbortController();
    mutation.current?.abort();
    mutation.current = controller;
    setBusy(action);
    setError("");
    setNotice("");
    try {
      if (action === "audit") {
        await api(`${base}/audit`, {
          method: "POST",
          signal: controller.signal,
          timeoutMs: 120000,
          body: JSON.stringify({
            revision_id: record.revision_id,
            outlet,
            mode,
            pinned_context: pinnedContext,
            model_uid: modelUid,
          }),
        });
      } else {
        await api(`${base}/finalize`, {
          method: "POST",
          signal: controller.signal,
          timeoutMs: 30000,
          body: JSON.stringify(
            useSkip
              ? {
                  revision_id: record.revision_id,
                  audit_id: "",
                  skip_audit: true,
                  confirm: true,
                  outlet,
                  saved_time_band: savedTimeBand,
                }
              : {
                  revision_id: record.revision_id,
                  audit_id: audit!.id,
                  confirm: true,
                  outlet,
                  saved_time_band: savedTimeBand,
                },
          ),
        });
      }
      if (controller.signal.aborted) return;
      setNotice(
        action === "audit"
          ? mode === "ai"
            ? "独立隔离 AI 多维审计与门禁检查已完成。"
            : "本地结构与隐私边界快检已完成。"
          : `已定稿（${outlet === "internal" ? "内部工作产物" : "可派生对外母稿"}），并写入双锚点活文档索引。`,
      );
      setRefresh((value) => value + 1);
      onActionDone?.();
    } catch (e) {
      if (!controller.signal.aborted) {
        setError(message(e));
        if (action === "audit") setAudit(null);
        setConfirmed(false);
      }
    } finally {
      if (!controller.signal.aborted) setBusy("");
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

  const blocked = disabled || loading || Boolean(busy);
  const showAudit = section === "audit" || section === "both";
  const showFinalize = section === "finalize" || section === "both";
  const canFinalizeNow = !isAiLocked || audit?.status === "pass";

  return (
    <section
      aria-label={section === "audit" ? "独立审计" : section === "finalize" ? "定稿确认" : "审计与定稿"}
      className="workspace-form"
    >
      {showAudit && (
        <>
          <h3>独立隔离审计与质量评分</h3>
          <p className="workspace-description">
            {isAiLocked
              ? "AI 撰稿模式要求通过独立隔离多维审计（达到后台设定及格线）后才可定稿与发布；改稿后自动重新核查。"
              : "按需触发隔离评审：给出四维质量评分、改进意见与待补证缺口；人工撰稿模式无需等待审计即可定稿或直接发布。"}
          </p>
        </>
      )}
      {!showAudit && showFinalize && (
        <>
          <h3>定稿与不可变版本归档</h3>
          <p className="workspace-description">
            {isAiLocked
              ? "AI 撰稿模式须先在「3.审计」通过独立评审，方可在此生成不可变定稿（Release）并进入发布环节。"
              : "当前处于定稿流程，可直接生成不可变定稿（Release）并导出 Markdown/HTML 或进入「5.发布」推送平台。"}
          </p>
        </>
      )}
      {disabled && <p role="status">请先保存当前修改，再执行审计、定稿或导出。</p>}
      {error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      {loading && <p role="status">正在读取审计与版本历史…</p>}

      {showAudit && (
        <>
          <div className="workspace-actions">
            <select
              value={outlet}
              disabled={blocked}
              onChange={(e) => setOutlet(e.target.value as "internal" | "external")}
            >
              <option value="internal">内部工作产物（技术文档 / RFC / 论文精读）</option>
              <option value="external">对外创作母稿（须满足公开合规）</option>
            </select>
            <button
              type="button"
              className="workspace-primary"
              disabled={blocked}
              onClick={() => perform("audit", "ai")}
            >
              {busy === "audit" ? "正在独立审计…" : "AI 独立隔离审计（推荐）"}
            </button>
            <button
              type="button"
              className="workspace-btn"
              disabled={blocked}
              onClick={() => perform("audit", "structural")}
            >
              仅结构快检
            </button>
            <StatusPill
              tone={
                audit
                  ? audit.status === "pass"
                    ? "ok"
                    : audit.status === "revise"
                      ? "warn"
                      : "danger"
                  : "neutral"
              }
            >
              {audit
                ? audit.status === "pass"
                  ? `审计通过${audit.overall_score != null ? ` · ${audit.overall_score.toFixed(1)}/10` : ""}`
                  : audit.status === "revise"
                    ? `待修订（${audit.overall_score != null ? `${audit.overall_score.toFixed(1)}/10` : "需改稿"}）`
                    : `存在阻断项${audit.overall_score != null ? ` · ${audit.overall_score.toFixed(1)}/10` : ""}`
                : "当前修订尚未审计"}
            </StatusPill>
          </div>

          {audit && (
            <div className="workspace-stack">
              <p className="workspace-description">
                审计于 {date(audit.created_at)} · 修订 {audit.revision_id.slice(0, 8)} ·{" "}
                {audit.scope === "ai_isolated" ? "独立隔离 AI 评审" : "仅结构快检"}
              </p>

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
                    <strong>审核发现的问题与修改建议 ({audit.issues.length})</strong>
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
                            {it.severity === "block" ? "阻断必改" : "建议修订"}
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
                          AI 定向修订
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {audit.missing_evidence && audit.missing_evidence.length > 0 && (
                <div className="workspace-card" style={{ padding: "10px 12px" }}>
                  <strong style={{ display: "block", marginBottom: 6 }}>
                    待补证缺口 ({audit.missing_evidence.length})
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
                          onClick={() => onHuntGap(me.suggested_query || me.gap)}
                        >
                          联网深挖补证
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}

              <ul>
                {audit.findings.map((finding, i) => (
                  <li key={i}>
                    {finding.severity === "block"
                      ? "阻断"
                      : finding.severity === "warning"
                        ? "提醒"
                        : "范围说明"}
                    ：{finding.message}
                  </li>
                ))}
              </ul>
              {audit.verification_checks && (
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
                        {c.dimension}: {c.status}
                      </StatusPill>
                      <small>{c.reason}</small>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </>
      )}

      {showFinalize && (
        <>
          {isAiLocked && audit?.status !== "pass" && (
            <div className="v5-focus-banner" style={{ marginBottom: 8 }}>
              <span>
                AI 撰稿模式须先完成「3.审计」且通过评分门禁后才可定稿。
              </span>
              {onGoToAudit && (
                <button type="button" className="workspace-primary" onClick={onGoToAudit}>
                  前往 3.审计
                </button>
              )}
            </div>
          )}

          <div className="workspace-two">
            <label>
              定稿用途出口
              <select
                value={outlet}
                disabled={blocked}
                onChange={(e) => setOutlet(e.target.value as "internal" | "external")}
              >
                <option value="internal">内部工作产物（技术文档 / RFC / 论文精读）</option>
                <option value="external">对外创作母稿（须满足公开合规）</option>
              </select>
            </label>
            <label>
              本次产出节省时间（可选，自主记录）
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

          <label className="workspace-inlinecheck">
            <input
              type="checkbox"
              checked={confirmed}
              disabled={blocked || !canFinalizeNow}
              onChange={(e) => setConfirmed(e.target.checked)}
            />
            我已复核本修订，确认执行不可变定稿。
          </label>

          <div className="workspace-actions">
            <button
              type="button"
              className="workspace-primary"
              disabled={blocked || !confirmed || !canFinalizeNow}
              onClick={() => perform("finalize")}
            >
              {busy === "finalize" ? "正在定稿…" : "确认定稿（生成不可变 Release）"}
            </button>
            {record.kind === "comparison" && (
              <button type="button" className="workspace-btn" onClick={loadShareCard}>
                生成公开对比分享卡
              </button>
            )}
          </div>

          {shareText && (
            <div>
              <h4>公开分享卡</h4>
              <MarkdownView content={shareText} compact allowRemoteImages={false} />
            </div>
          )}

          <h4>定稿历史</h4>
          {!loading && releases.length === 0 && <p>尚无定稿。</p>}
          {releases.map((release) => (
            <article key={release.id} className="workspace-noteitem">
              <strong>{release.title}</strong>
              <p className="workspace-description">
                {date(release.created_at)} · {release.scope} 定稿 · 修订{" "}
                {release.revision_id.slice(0, 8)}
                {release.saved_time_band ? ` · 节省 ${release.saved_time_band}` : ""}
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
                  onClick={() => loadAppendix(release.id)}
                >
                  生成可核验证据附录
                </button>
              </div>
            </article>
          ))}

          {appendixText && (
            <div>
              <h4>可核验证据附录</h4>
              <MarkdownView content={appendixText} compact allowRemoteImages={false} />
            </div>
          )}

          <h4>草稿修订历史（只读）</h4>
          <label>
            查看已保存修订
            <select
              value={selected}
              onChange={(e) => setSelected(e.target.value)}
              disabled={loading || Boolean(busy)}
            >
              <option value="">选择修订</option>
              {revisions.map((revision) => (
                <option key={revision.revision_id} value={revision.revision_id}>
                  {date(revision.updated_at)} · {revision.title} ·{" "}
                  {revision.revision_id === record.revision_id
                    ? "当前"
                    : revision.revision_id.slice(0, 8)}
                </option>
              ))}
            </select>
          </label>
          {previewError && (
            <p className="workspace-error" role="alert">
              {previewError}
            </p>
          )}
          {selected && !preview && !previewError && (
            <p role="status">正在读取修订…</p>
          )}
          {preview && (
            <div>
              <p className="workspace-description">
                正文 SHA-256：{preview.body_sha256}
              </p>
              <MarkdownView content={preview.body} allowRemoteImages={false} />
            </div>
          )}
        </>
      )}
    </section>
  );
}
