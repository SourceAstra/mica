import type { ReactNode } from "react";
import {
  ArrowRight, Radio, RefreshCw, Sparkles,
} from "lucide-react";
import { AiStopButton } from "./AiStopButton";
import { discoveryDate } from "./discoveryDisplay";
import type { DiscoveryCollectionToday, DiscoveryDateRange, DiscoveryFunnel } from "./types";

export type RadarPipelineStage = "raw_all" | "unprocessed" | "filtered" | "signals";

const rangePresets: { id: DiscoveryDateRange; label: string }[] = [
  { id: "today", label: "今天" },
  { id: "3d", label: "近 3 天" },
  { id: "7d", label: "近 7 天" },
  { id: "30d", label: "近 30 天" },
  { id: "all", label: "全部" },
];

/** 时间范围控件（挂在页头 actions 区，与标题同行） */
export function RadarTimeControls({
  dateRange,
  onSelectRange,
}: {
  dateRange: DiscoveryDateRange;
  onSelectRange: (range: DiscoveryDateRange) => void;
}) {
  return (
    <div className="radar-time-controls">
      <select
        className="radar-source-select"
        aria-label="时间范围"
        value={dateRange}
        onChange={(e) => {
          if (e.target.value) onSelectRange(e.target.value as DiscoveryDateRange);
        }}
      >
        {rangePresets.map(({ id, label }) => (
          <option key={id} value={id}>{label}</option>
        ))}
      </select>
    </div>
  );
}

/** 源健康心跳（挂在页头 actions 区） */
export function RadarHeartbeat({
  today,
  loading,
  automatic,
  onOpenSources,
}: {
  today?: DiscoveryCollectionToday;
  loading: boolean;
  automatic?: boolean;
  onOpenSources: () => void;
}) {
  const hasError = Boolean(today && today.failed_sources > 0);
  const isPaused = automatic === false;
  const heartbeatTone = hasError ? "warn" : isPaused ? "muted" : "live";
  return (
    <button
      type="button"
      className={`radar-heartbeat ${heartbeatTone}`}
      title="打开信源与信噪比治理表"
      aria-label="打开信源与信噪比页面"
      onClick={onOpenSources}
    >
      <span className="radar-heartbeat-dot" aria-hidden="true" />
      <Radio size={14} aria-hidden="true" />
      {today ? (
        <span className="radar-heartbeat-text v5-tabular">
          <strong>{today.successful_sources}/{today.enabled_sources}</strong> 源健康
          {today.running_sources > 0 && ` · ${today.running_sources} 采集中`}
          {today.failed_sources > 0 && ` · ${today.failed_sources} 异常`}
          {isPaused && " · 自动暂停"}
          {today.latest_run_at && ` · ${discoveryDate(today.latest_run_at, today.timezone)}`}
        </span>
      ) : (
        <span className="radar-heartbeat-text">{loading ? "读取引擎状态…" : "状态暂不可用"}</span>
      )}
    </button>
  );
}

export function RadarCollection({
  funnel,
  analyzing,
  canContinueScreening,
  activeStage,
  onSelectStage,
  onAnalyzeNow,
  onStop,
  onCollectNow,
  collecting,
  children,
}: {
  funnel?: DiscoveryFunnel | null;
  analyzing: boolean;
  canContinueScreening: boolean;
  activeStage: RadarPipelineStage | "none";
  onSelectStage: (stage: RadarPipelineStage) => void;
  onAnalyzeNow: () => void;
  /** 萃取进行中时点击按钮即停止本轮萃取。 */
  onStop: () => void;
  onCollectNow: () => void;
  collecting: boolean;
  children?: ReactNode;
}) {
  const rawTotal = funnel?.raw_total ?? 0;
  const unprocessed = funnel?.unprocessed ?? 0;
  const needsExcerpt = funnel?.needs_excerpt ?? 0;
  const filtered = funnel?.filtered ?? 0;
  const signalClusters = funnel?.signal_clusters ?? 0;
  const headlineClusters = funnel?.headline_clusters ?? 0;
  const exploreClusters = funnel?.explore_clusters ?? 0;

  const showAnalyzeButton = unprocessed > 0 || analyzing || canContinueScreening;
  const analyzeLabel = canContinueScreening ? "继续萃取" : "AI 萃取";

  const steps: {
    id: RadarPipelineStage;
    step: string;
    label: string;
    count: number;
    unit: string;
    hint: string;
    tone: "raw" | "pending" | "filtered" | "signal";
  }[] = [
    {
      id: "raw_all",
      step: "①",
      label: "原始采集",
      count: rawTotal,
      unit: "条",
      hint: "从知识源同步的原始动态",
      tone: "raw",
    },
    {
      id: "unprocessed",
      step: "②",
      label: "待 AI 筛选",
      count: unprocessed,
      unit: "条",
      hint: needsExcerpt > 0 ? `含 ${needsExcerpt} 条待补摘，尚未经 AI 筛选` : "尚未经 AI 筛选与提炼",
      tone: "pending",
    },
    {
      id: "filtered",
      step: "③",
      label: "已过滤降噪",
      count: filtered,
      unit: "条",
      hint: "规则拦截或不符合关注标准",
      tone: "filtered",
    },
    {
      id: "signals",
      step: "④",
      label: "AI 精选信号",
      count: signalClusters,
      unit: "簇",
      hint: `今日简报 ${headlineClusters} · 候补探索 ${exploreClusters}`,
      tone: "signal",
    },
  ];

  return (
    <section className="radar-pipeline-card" aria-label="信息加工流水线">
      <div className="radar-funnel-strip" role="group" aria-label="信息加工流水线（点击切换层级）">
        {steps.map((item, idx) => (
          <span key={item.id} className="radar-strip-cell">
            <button
              type="button"
              className={`radar-strip-chip tone-${item.tone}${activeStage === item.id ? " active" : ""}`}
              aria-pressed={activeStage === item.id}
              title={`${item.label} · ${item.hint}`}
              onClick={() => onSelectStage(item.id)}
            >
              <span className="radar-strip-step" aria-hidden="true">{item.step}</span>
              <span className="radar-strip-label">{item.label}</span>
              <strong className="v5-tabular">{funnel ? item.count : "–"}</strong>
            </button>
            {item.id === "raw_all" && (
              <button
                type="button"
                className="radar-strip-analyze"
                disabled={collecting}
                title={collecting ? "正在采集全部启用信源…" : "立即重新采集全部启用信源"}
                onClick={onCollectNow}
              >
                <RefreshCw size={12} className={collecting ? "radar-spin" : undefined} aria-hidden="true" />
                {collecting ? "采集中…" : "重新采集"}
              </button>
            )}
            {item.id === "unprocessed" && showAnalyzeButton && (
              <AiStopButton
                className="radar-strip-analyze"
                busy={analyzing}
                busyLabel="萃取中…"
                onStop={onStop}
                onClick={onAnalyzeNow}
                icon={<Sparkles size={12} aria-hidden="true" />}
              >
                {analyzeLabel}
              </AiStopButton>
            )}
            {idx < steps.length - 1 && <ArrowRight size={12} className="radar-strip-arrow" aria-hidden="true" />}
          </span>
        ))}
      </div>
      {children}
    </section>
  );
}
