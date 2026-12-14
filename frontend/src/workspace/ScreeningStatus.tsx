import { Activity, AlertCircle, CheckCircle2, Square } from "lucide-react";
import { discoveryDate } from "./discoveryDisplay";
import type { DiscoveryScreeningProgress, DiscoveryScreeningStatus } from "./types";
import "./screeningStatus.css";

const phaseLabels: Record<DiscoveryScreeningProgress["phase"], string> = {
  preparing: "正在整理候选线索",
  screening: "正在筛选与提炼",
  supplementing: "正在补齐原文短摘",
  finalizing: "正在整理本轮结果",
};

export function ScreeningStatus({ status, submitting, submittingPhase = null, unavailable, submissionNote, stop }: {
  status: DiscoveryScreeningStatus | null;
  submitting: boolean;
  submittingPhase?: "collecting" | "screening" | null;
  unavailable: boolean;
  submissionNote: string;
  stop: () => Promise<void>;
}) {
  if (!status && !submitting && !unavailable && !submissionNote) return null;
  const col = status?.collection;
  if (col?.running || submittingPhase === "collecting") {
    const active = Boolean(col?.running);
    const pct = active ? Math.min(100, Math.round(((col?.completed ?? 0) / Math.max(1, col?.total ?? 0)) * 100)) : 0;
    const ColIcon = active && col?.cancelled ? Square : Activity;
    return (
      <section className="screening-status" aria-label="采集与萃取任务状态">
        <div className="screening-status-line" role="status">
          <strong className="screening-status-label">
            <ColIcon size={15} aria-hidden="true" /> 采集与萃取 · {!active ? "正在提交请求" : col?.cancelled ? "正在停止采集" : "正在采集信源"}
          </strong>
          {col && active && (
            <span className="screening-status-counts v5-tabular">
              <span>已完成 <b>{col.completed}</b>/{col.total} 源</span>
              <span>新增 <b>{col.imported_count}</b></span>
              {col.failed_sources > 0 && <span>失败 <b>{col.failed_sources}</b></span>}
            </span>
          )}
          {col && active && (
            <time dateTime={col.started_at} className="screening-status-time v5-tabular">
              开始 {discoveryDate(col.started_at, status?.timezone)}
            </time>
          )}
        </div>
        {active && (
          <div className="screening-visual" aria-label="信源采集进度">
            <div className="screening-bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
              <span className="screening-bar-pass" style={{ width: `${pct}%` }} />
            </div>
          </div>
        )}
        <p className="screening-status-detail">采完将自动衔接 AI 筛选与提炼，可随时点击上方按钮停止。</p>
      </section>
    );
  }
  const job = status?.screening;
  const result = job?.result;
  const progress = result?.progress;
  const running = job?.running === true;
  const requesting = submitting && !running;
  // 主动停止与被动中断（租约丢失等）分开呈现：停止是用户的决定，不算告警。
  const cancelled = Boolean(result?.cancelled || job?.error === "cancelled");
  const interrupted = !cancelled && Boolean(result?.interrupted || job?.error === "interrupted");
  const error = running ? progress?.error : job?.error;
  const rateLimited = /\bHTTP 429\b/.test(error || "");
  const quotaReset = rateLimited ? error?.match(/(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s*后可继续使用/)?.[1] : undefined;
  const budgetExhausted = running ? progress?.budget_exhausted : result?.budget_exhausted;
  const awaitingModel = !running && result?.waiting_for_model;
  const excerptRetry = result?.pending === 0 ? result.next_material_retry_at : null;
  const autoResumeAt = result?.auto_resume && (result.manual || status?.automatic_enabled) ? job?.retry_at : null;
  const capped = Boolean(result?.pending && progress && progress.evaluated >= progress.round_limit);
  const warning = !requesting && Boolean(error || interrupted || budgetExhausted || awaitingModel || unavailable
    || result?.paused_pending || result?.excerpt_exhausted || result?.excerpt_blocker);
  const Icon = warning ? AlertCircle : cancelled ? Square : !requesting && job?.finished_at ? CheckCircle2 : Activity;
  let state = "尚无运行记录";
  if (requesting) state = "正在提交请求";
  else if (running) state = progress?.phase === "screening" && progress.mode === "rules"
    ? "正在应用筛选规则" : (progress && phaseLabels[progress.phase]) || "本轮进行中";
  else if (cancelled) state = "本轮已停止";
  else if (interrupted) state = "本轮中断";
  else if (result?.retry_limit_reached) state = "自动重试已达上限";
  else if (rateLimited) state = "模型限流或额度受限";
  else if (result?.deferred_only) state = "模型输出待重试";
  else if (error) state = "本轮处理失败";
  else if (budgetExhausted) state = "模型预算已用尽";
  else if (awaitingModel) state = "等待可用模型";
  else if (excerptRetry) state = "本轮已结束 · 等待补摘";
  else if (job?.finished_at && result?.reason === "no_screenable_candidates")
    state = result.missing_excerpt || result.paused_pending ? "待处理线索暂不可筛选" : "没有待筛选线索";
  else if (capped && progress) state = `本轮已达筛选上限（${progress.round_limit} 条）`;
  else if (job?.finished_at) state = progress?.mode === "rules" ? "本轮规则筛选完成" : "本轮已完成";
  else if (unavailable) state = "暂时无法读取任务状态";

  const counts = requesting ? undefined : progress ?? result;
  const stamp = requesting ? undefined : job?.finished_at || progress?.updated_at || job?.started_at;
  const details = [
    unavailable && job ? "进度暂未更新，显示上次读到的状态" : "",
    !requesting && rateLimited ? "模型服务返回 HTTP 429" : "",
    !requesting && quotaReset ? `供应商提示 ${quotaReset} 后可继续使用` : "",
    !requesting && error && !rateLimited && !interrupted && !cancelled ? error : "",
    !requesting && running && budgetExhausted ? "模型预算已用尽" : "",
    !requesting && !running && result?.pending && result.pending !== progress?.deferred ? `共 ${result.pending} 条待筛选` : "",
    !requesting && !running && result?.missing_excerpt ? `${result.missing_excerpt} 条缺少短摘` : "",
    !requesting && !running && result?.paused_pending ? `${result.paused_pending} 条所属来源已暂停，启用后可处理` : "",
    !requesting && !running && result?.excerpt_exhausted ? `${result.excerpt_exhausted} 条补摘已达次数上限，可打开原文` : "",
    !requesting && !running && result?.excerpt_blocker === "disabled" ? "当前补摘条数为 0，请在设置中启用补摘" : "",
    !requesting && Boolean(counts?.supplemented) ? `已补齐 ${counts?.supplemented} 条短摘` : "",
    !requesting && progress?.excerpt_failed ? `${progress.excerpt_failed} 条补摘失败` : "",
    !requesting && progress?.deferred ? `${progress.deferred} 条输出待重试` : "",
  ].filter(Boolean);
  if (!requesting && !running && awaitingModel) {
    details.push("配置可用的筛选模型后继续");
  } else if (!requesting && !running && job && (job.retry_at || result?.has_more)) {
    details.push(autoResumeAt
      ? `计划于 ${discoveryDate(autoResumeAt, status?.timezone)} 自动${error ? "重试" : "续跑"}`
      : quotaReset ? "额度恢复后可手动继续"
        : excerptRetry ? `最早可在 ${discoveryDate(excerptRetry, status?.timezone)} 手动补摘`
          : "仍有待处理线索，可手动继续");
  }
  if (submissionNote) details.push(submissionNote);
  if (!requesting && cancelled) {
    details.push("已筛选的结果保留，可点击「继续萃取」处理剩余线索");
  }

  const phases: { id: DiscoveryScreeningProgress["phase"]; label: string }[] = [
    { id: "preparing", label: "整理" },
    { id: "supplementing", label: "补摘" },
    { id: "screening", label: "AI筛选" },
    { id: "finalizing", label: "入库" },
  ];
  const curIdx = progress ? phases.findIndex((p) => p.id === progress.phase) : -1;
  const roundTotal = progress?.round_total || progress?.round_limit;
  const totalCap = Math.max(1, roundTotal || ((counts?.processed ?? 0) + (result?.pending ?? 0)) || 1);
  const passPct = Math.min(100, Math.round(((counts?.generated ?? 0) / totalCap) * 100));
  const filtPct = Math.min(100 - passPct, Math.round(((counts?.filtered ?? 0) / totalCap) * 100));

  return (
    <section className={`screening-status${warning ? " screening-status-warn" : ""}`} aria-label="AI 萃取任务状态">
      <div className="screening-status-line" role="status">
        <strong className="screening-status-label"><Icon size={15} aria-hidden="true" /> AI 萃取 · {state}</strong>
        {counts?.processed !== undefined && (
          <span className="screening-status-counts v5-tabular">
            <span>已完成 <b>{counts.processed}</b>{roundTotal ? `/${roundTotal}` : ""} 条</span>
            <span>通过 <b>{counts.generated ?? 0}</b></span>
            <span>过滤 <b>{counts.filtered ?? 0}</b></span>
            {Boolean(counts.supplemented) && <span>补摘 <b>{counts.supplemented}</b></span>}
          </span>
        )}
        {stamp && <time dateTime={stamp} className="screening-status-time v5-tabular">
          {job?.finished_at ? "结束" : "更新"} {discoveryDate(stamp, status?.timezone)}
        </time>}
        {autoResumeAt && !requesting && !running && (
          <button type="button" className="workspace-btn" onClick={() => void stop()}>取消续跑</button>
        )}
      </div>
      {running && (
        <div className="screening-visual" aria-label="AI 萃取实时流水线">
          <div className="screening-phases">
            {phases.map((p, idx) => (
              <span key={p.id} className={`screening-phase${idx === curIdx ? " active" : idx < curIdx ? " done" : ""}`}>
                {p.label}
              </span>
            ))}
          </div>
          <div className="screening-bar" role="progressbar" aria-valuenow={passPct + filtPct} aria-valuemin={0} aria-valuemax={100}>
            <span className="screening-bar-pass" style={{ width: `${passPct}%` }} />
            <span className="screening-bar-filt" style={{ width: `${filtPct}%` }} />
          </div>
        </div>
      )}
      {details.length > 0 && <p className="screening-status-detail">{details.join(" · ")}</p>}
    </section>
  );
}
