import { useState } from "react";
import { ChevronDown, Moon } from "lucide-react";
import { api, message } from "./api";
import { LearningEvidence } from "./LearningEvidence";
import { settingsLocation } from "./routes";
import type { DiscoveryQuerySuggestion, SleepLearning, SleepSearchAction } from "./types";

const SEARCH_STATUS: Record<string, string> = {
  proposed: "待授权试采", pending: "待自动补搜", running: "补搜中", busy: "等待采集额度",
  collected: "已补搜", already_collected: "已补搜", failed: "补搜失败", unavailable: "等待已启用的搜索来源",
  inactive: "依据或授权失效", expired: "已过期", cooled: "冷却中", dismissed: "已放弃", adopted: "已采用",
};

export function sleepSearchLabel(action: SleepSearchAction) {
  if (["collected", "already_collected"].includes(action.status)) {
    return `已补搜 ${action.imported} 条 · 高价值 ${action.high_value} · 有用 ${action.useful} · 已采用 ${action.adopted ?? 0}`;
  }
  if (action.trial?.independent && action.status === "proposed") return `已试采 ${action.trial.independent} 条，待确认`;
  return SEARCH_STATUS[action.status] || action.status;
}

const RUN_STATUS: Record<NonNullable<SleepLearning["status"]>, string> = {
  no_evidence: "本地巩固完成 · 暂无可归纳的公开反馈",
  rules_only: "仅本地统计 · 未触发模型归纳（无满足配对的正评或模型已关闭）",
  reviewed: "已完成模型复盘",
  partially_reviewed: "模型复盘部分完成 · 剩余证据留队",
  input_budget_insufficient: "模型输入预算不足 · 证据留队",
  degraded_no_llm: "无可用归纳额度或模型 · 已完成本地巩固",
  invalid_model_review: "模型输出校验未通过 · 已完成本地巩固",
  model_interrupted: "模型归纳中断 · 已完成本地巩固",
  model_authorization_revoked: "归纳授权已撤回 · 已完成本地巩固",
  failed: "尚未发布本次巩固",
};

export function sleepRunLabel(run: SleepLearning) {
  return run.running ? "正在复盘" : RUN_STATUS[run.status || "no_evidence"];
}

export function SleepLearningSummary({
  run, pendingSources, openTaste, openTuning, openProfile,
}: {
  run?: SleepLearning | null;
  pendingSources: number;
  openTaste: () => void;
  openTuning?: () => void;
  openProfile: (suggestion?: DiscoveryQuerySuggestion) => void;
}) {
  const [summaryTab, setSummaryTab] = useState<"consolidation" | "tuning">("consolidation");
  const [decisions, setDecisions] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const log = run?.change_log;
  const observations = Object.values(log?.rule_replay ?? {});
  const actions = run?.searches || [];
  const searched = actions.filter((action) => action.run_day === run?.day)
    .reduce((total, action) => total + action.imported, 0);

  async function decide(id: string, decision: "dismiss" | "restore") {
    setBusy(id);
    setError("");
    try {
      const result = await api<{ status: string }>(`/taste-model/sleep-actions/${encodeURIComponent(id)}`,
        { method: "POST", body: JSON.stringify({ decision }) });
      setDecisions((value) => ({ ...value, [id]: result.status }));
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy("");
    }
  }

  return (
    <details className="mica-learning-summary">
      <summary>
        <Moon size={16} aria-hidden="true" />
        <strong>昨夜学习</strong>
        <span>{run ? sleepRunLabel(run) : "暂无复盘记录"}{searched ? ` · 补搜 ${searched}` : ""}</span>
        <ChevronDown size={16} aria-hidden="true" />
      </summary>
      <div className="mica-learning-content">
        <div style={{ display: "flex", gap: 6, marginBottom: 8 }}>
          <button type="button" className={`v5-btn${summaryTab === "consolidation" ? " primary" : " soft"}`}
            onClick={() => setSummaryTab("consolidation")}>睡梦巩固</button>
          <button type="button" className={`v5-btn${summaryTab === "tuning" ? " primary" : " soft"}`}
            onClick={() => setSummaryTab("tuning")}>睡梦调优</button>
        </div>
        {summaryTab === "tuning" ? (
          <div>
            <p className="workspace-note" style={{ marginTop: 0 }}>
              睡梦调优专管“去噪与源头提纯”：基于近 7/14 天反馈与 L1 拦截统计，给出画像排除词增补、检索型知识源 Query 重写与低价值源一键屏蔽建议。
            </p>
            <div className="mica-learning-buttons">
              <button type="button" className="v5-btn primary" onClick={openTuning || openTaste}>打开睡梦调优面板</button>
              <a className="v5-btn soft" href={settingsLocation("discovery", "automation")}>睡梦设置</a>
            </div>
          </div>
        ) : (
        <>
        {run?.error && <p role="status">{run.error}{run.retry_at ? "，将按计划重试。" : ""}</p>}
        {run && <p>
          {run.taste_revision != null && <>画像 {log?.from_revision != null ? `v${log.from_revision} → ` : ""}v{run.taste_revision}{" · "}</>}
          读入 {run.ingested ?? run.changed ?? 0} · 复盘完成 {run.articles ?? 0} · 待补跑 {run.pending_after ?? 0} · 实际生效 {run.effective_changes ?? log?.effective_changes ?? 0}
          {Boolean(log?.depth_changes?.length) && ` · ${log?.depth_changes?.length} 个方向深度变化`}
        </p>}
        {observations.length > 0 && <p>
          选材偏好 · 验证通过 {observations.filter(r => r.status === "improved").length}
          {" · "}待验证 {observations.filter(r => r.status === "pending").length}
          {" · "}暂无增益 {observations.filter(r => r.status === "no_gain").length}
          {" · "}已停用 {observations.filter(r => r.status === "rejected").length}
        </p>}
        {Boolean(log?.depth_changes?.length) && <ul>
          {log?.depth_changes?.map((change) => <li key={change.topic}>
            {change.topic} · 深度 {change.before} → {change.after}
          </li>)}
        </ul>}
        {Boolean(log?.reviewed_articles?.length) && <details>
          <summary>复盘依据</summary>
          <LearningEvidence references={log?.reviewed_articles || []} />
        </details>}
        {actions.map((raw) => {
          const action = { ...raw, status: decisions[raw.id] || raw.status };
          const canTrial = action.profile_revision && action.direction_id && action.current_query &&
            ["proposed", "collected", "cooled", "failed", "unavailable"].includes(action.status);
          return <div className="mica-learning-action" key={action.id}>
            <div>
              <strong>{action.direction_name || "检索"}</strong>
              <span>{action.query}</span>
              <small>{sleepSearchLabel(action)}</small>
              {action.reason && <small>{action.reason}</small>}
              {Boolean(action.feedback_refs?.length) && <details>
                <summary>检索建议依据</summary>
                <LearningEvidence references={action.feedback_refs || []} />
              </details>}
            </div>
            <div className="mica-learning-buttons">
              {canTrial && <button type="button" className="v5-btn soft" onClick={() => openProfile({
                profileRevision: action.profile_revision!, directionId: action.direction_id!,
                currentQuery: action.current_query!, proposedQuery: action.query,
              })}>比较检索词</button>}
              {action.status === "dismissed" &&
                <button type="button" className="v5-btn soft" disabled={Boolean(busy)}
                  onClick={() => void decide(action.id, "restore")}>恢复建议</button>}
              {["proposed", "pending", "running", "cooled", "unavailable", "failed"].includes(action.status) &&
                <button type="button" className="v5-btn soft" disabled={Boolean(busy)}
                  onClick={() => void decide(action.id, "dismiss")}>放弃</button>}
            </div>
          </div>;
        })}
        {error && <p className="workspace-error" role="alert">{error}</p>}
        <div className="mica-learning-buttons">
          <button type="button" className="v5-btn soft" onClick={openTaste}>认知画像</button>
          {openTuning && <button type="button" className="v5-btn soft" onClick={openTuning}>睡梦调优</button>}
          <a className="v5-btn soft" href={settingsLocation("discovery", "automation")}>睡梦设置与诊断</a>
          <a className="v5-btn soft" href={settingsLocation("discovery", "sources")}>
            {pendingSources ? `${pendingSources} 个待确认来源` : "知识源"}
          </a>
        </div>
        </>
        )}
      </div>
    </details>
  );
}
