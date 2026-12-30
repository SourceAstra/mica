import { ExternalLink, Radar, Square, Wand2 } from "lucide-react";
import { findingDisplay } from "./deepIntel";
import type { DeepIntelFinding } from "./types";

export type DeepHuntStep = {
  index: number;
  total: number;
  channel: string;
  query: string;
  added: number;
  total_candidates: number;
};

export type DeepHuntRun = {
  id: string;
  focusGap: string;
  status: "running" | "curating" | "assessing" | "done" | "stopped" | "error";
  channels: string[];
  queries: string[];
  steps: DeepHuntStep[];
  totalSteps: number;
  auditId?: string;
  candidateCount: number;
  findings: DeepIntelFinding[];
  summary: string;
  error?: string;
};

export const isHunting = ({ status }: DeepHuntRun) =>
  status === "running" || status === "curating" || status === "assessing";

export function StudioDeepHuntCard({
  run,
  keepingId,
  chatBusy,
  onStop,
  onReview,
  onKeep,
  onInsertCitation,
  onReviseWithFinding,
}: {
  run: DeepHuntRun;
  keepingId: string;
  chatBusy: boolean;
  onStop: () => void;
  onReview: () => void;
  onKeep: (f: DeepIntelFinding) => void;
  onInsertCitation: (f: DeepIntelFinding) => void;
  onReviseWithFinding: (f: DeepIntelFinding) => void;
}) {
  const running = isHunting(run);
  const statusPill = run.status === "done"
    ? <span className="v5-badge ok">深挖完成 · {run.findings.length} 条</span>
    : run.status === "stopped"
      ? <span className="v5-badge neutral">已停止</span>
      : run.status === "error"
        ? <span className="v5-badge warn">深挖失败</span>
        : null;

  const progressSteps = (
    <div style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12, color: "var(--v5-muted)" }}>
      {run.channels.length > 0 && (
        <div>渠道：{run.channels.join(" · ")}{run.queries.length ? ` · 检索词 ${run.queries.length} 条` : ""}</div>
      )}
      {run.steps.map((s) => (
        <div key={`${s.index}-${s.channel}`}>
          [{s.index}/{s.total}] {s.channel} · <code>{s.query}</code> → 新增 {s.added} 篇（累计 {s.total_candidates}）
        </div>
      ))}
      {run.status === "assessing" && <strong>正在对照正文逐项研判证据…</strong>}
      {run.status === "curating" && (
        <div style={{ color: "var(--v5-mica-strong)" }}>
          正在对照已有知识基线精筛 {run.candidateCount} 篇候选…
        </div>
      )}
    </div>
  );

  return (
    <div className="studio-bubble assistant" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div className="studio-bubblemeta">
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <Radar size={13} className={running ? "ai-spin" : undefined} aria-hidden="true" />
          <strong>{running ? "定向补证深挖中…" : "定向补证深挖"}</strong>
        </span>
        {running ? (
          <button type="button" className="workspace-btn" style={{ padding: "2px 8px", fontSize: 11 }} onClick={onStop}>
            <Square size={11} aria-hidden="true" /> 停止
          </button>
        ) : statusPill}
      </div>

      {run.focusGap && (
        <div style={{ fontSize: 12, color: "var(--v5-muted)" }}>
          聚焦缺口：{run.focusGap}
        </div>
      )}

      {running ? (
        progressSteps
      ) : (
        <>
          {run.error && <p className="workspace-error" role="alert" style={{ margin: 0 }}>{run.error}</p>}
          {run.summary && <div style={{ fontSize: 12.5 }}>{run.summary}</div>}
          {(run.steps.length > 0 || run.channels.length > 0) && (
            <details style={{ fontSize: 12 }}>
              <summary style={{ cursor: "pointer", color: "var(--v5-muted)" }}>
                执行 {run.steps.length}/{run.totalSteps || run.steps.length} 条检索 · 扫描 {run.candidateCount} 篇候选 · 筛出 {run.findings.length} 条线索
              </summary>
              <div style={{ marginTop: 6 }}>{progressSteps}</div>
            </details>
          )}
        </>
      )}

      {run.auditId && run.status === "done" && <button type="button" className="workspace-btn" onClick={onReview}>查看审计与补证研判</button>}
      {run.findings.map((f) => {
        const { tone, impactLabel: label } = findingDisplay(f);
        const keeping = keepingId === f.id;
        return (
          <div key={f.id} className="workspace-card" style={{ padding: "9px 11px", display: "flex", flexDirection: "column", gap: 5 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
              <span className={`v5-badge ${tone}`}>{run.auditId ? "候选线索" : label}</span>
              <small style={{ color: "var(--v5-muted)" }}>{f.evidence_level === "primary" ? "一手" : "二手"}线索 · {f.source}{f.published_at ? ` · ${f.published_at.slice(0, 10)}` : ""}</small>
              {f.status === "kept" && (
                <span className="v5-badge ok" style={{ marginLeft: "auto" }}>✅ 已入智库</span>
              )}
            </div>
            <a href={f.url} target="_blank" rel="noreferrer" style={{ fontWeight: 600, fontSize: 12.5 }}>
              {f.title} <ExternalLink size={11} aria-hidden="true" style={{ verticalAlign: "-1px" }} />
            </a>
            {f.key_params && <small style={{ color: "var(--v5-muted)" }}><b>参数：</b>{f.key_params}</small>}
            <small>{f.summary}</small>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 2 }}>
              {f.status !== "kept" && (
                <button
                  type="button"
                  className="v5-btn primary"
                  style={{ padding: "3px 9px", fontSize: 11 }}
                  disabled={keeping}
                  onClick={() => onKeep(f)}
                >
                  {keeping ? "存入中…" : "📥 存入智库"}
                </button>
              )}
              <button
                type="button"
                className="v5-btn"
                style={{ padding: "3px 9px", fontSize: 11 }}
                onClick={() => onInsertCitation(f)}
              >
                ＋ 插入引用
              </button>
              {!run.auditId && <button
                type="button"
                className="v5-btn"
                style={{ padding: "3px 9px", fontSize: 11 }}
                disabled={chatBusy}
                onClick={() => onReviseWithFinding(f)}
              >
                <Wand2 size={11} aria-hidden="true" /> 按此证据改稿
              </button>}
            </div>
          </div>
        );
      })}
    </div>
  );
}
