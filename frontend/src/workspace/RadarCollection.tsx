import { useRef } from "react";
import { ArrowRight, CalendarDays, Radio, X } from "lucide-react";
import { discoveryDate, formatShortDayChip } from "./discoveryDisplay";
import type { DiscoveryCollectionToday, DiscoveryDateRange, DiscoveryFunnel } from "./types";

export type RadarPipelineStage = "raw_all" | "unprocessed" | "filtered" | "signals";

const rangePresets: { id: DiscoveryDateRange; label: string }[] = [
  { id: "today", label: "今天" },
  { id: "3d", label: "近 3 天" },
  { id: "7d", label: "近 7 天" },
  { id: "30d", label: "近 30 天" },
  { id: "all", label: "全部" },
];

export function RadarCollection({
  today,
  funnel,
  loading,
  automatic,
  dateRange,
  day,
  activeStage,
  onSelectRange,
  onSelectDay,
  onSelectStage,
  onOpenSchedule,
}: {
  today?: DiscoveryCollectionToday;
  funnel?: DiscoveryFunnel | null;
  loading: boolean;
  automatic?: boolean;
  dateRange: DiscoveryDateRange;
  day: string;
  activeStage: RadarPipelineStage | "none";
  onSelectRange: (range: DiscoveryDateRange) => void;
  onSelectDay: (day: string) => void;
  onSelectStage: (stage: RadarPipelineStage) => void;
  onOpenSchedule?: () => void;
}) {
  const dateInputRef = useRef<HTMLInputElement>(null);

  const openDatePicker = () => {
    const input = dateInputRef.current;
    if (!input) return;
    const pickerInput = input as HTMLInputElement & { showPicker?: () => void };
    if (typeof pickerInput.showPicker === "function") {
      try {
        pickerInput.showPicker();
        return;
      } catch {
        // Fallback to focus/click below when browser blocks showPicker
      }
    }
    input.focus();
    input.click();
  };

  const rawTotal = funnel?.raw_total ?? 0;
  const unprocessed = funnel?.unprocessed ?? 0;
  const needsExcerpt = funnel?.needs_excerpt ?? 0;
  const filtered = funnel?.filtered ?? 0;
  const signalClusters = funnel?.signal_clusters ?? 0;
  const headlineClusters = funnel?.headline_clusters ?? 0;
  const exploreClusters = funnel?.explore_clusters ?? 0;

  const hasError = Boolean(today && today.failed_sources > 0);
  const isPaused = automatic === false;
  const heartbeatTone = hasError ? "warn" : isPaused ? "muted" : "live";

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
      label: "知识源原始采集",
      count: rawTotal,
      unit: "条",
      hint: "抓回的全部原文线索",
      tone: "raw",
    },
    {
      id: "unprocessed",
      step: "②",
      label: "仅采集 · 待分析",
      count: unprocessed,
      unit: "条",
      hint: needsExcerpt > 0 ? `未经画像分析（含 ${needsExcerpt} 条待补摘）` : "尚未经认知画像分析",
      tone: "pending",
    },
    {
      id: "filtered",
      step: "③",
      label: "已被画像过滤",
      count: filtered,
      unit: "条",
      hint: "规则或画像降噪拦截",
      tone: "filtered",
    },
    {
      id: "signals",
      step: "④",
      label: "画像精选信号",
      count: signalClusters,
      unit: "簇",
      hint: `今日头条 ${headlineClusters} · 候补探索 ${exploreClusters}`,
      tone: "signal",
    },
  ];

  return (
    <section className="radar-pipeline-card" aria-label="雷达时间范围与加工流水线" aria-live="polite" aria-busy={loading}>
      <div className="radar-pipeline-top">
        <div className="radar-time-controls">
          <div className="radar-date-segmented" role="group" aria-label="时间范围">
            {rangePresets.map(({ id, label }) => (
              <button
                key={id}
                type="button"
                aria-pressed={day === "" && dateRange === id}
                onClick={() => onSelectRange(id)}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="radar-day-picker">
            <input
              ref={dateInputRef}
              type="date"
              className="radar-day-native"
              value={day}
              max={funnel?.today || today?.day}
              aria-label="选择指定日期"
              onChange={(e) => onSelectDay(e.target.value)}
            />
            {day ? (
              <span className="radar-day-chip active">
                <button
                  type="button"
                  className="radar-day-chip-main"
                  onClick={openDatePicker}
                  title="更换指定日期"
                >
                  <CalendarDays size={13} aria-hidden="true" />
                  <span>{formatShortDayChip(day, funnel?.today || today?.day)}</span>
                </button>
                <button
                  type="button"
                  className="radar-day-chip-clear"
                  aria-label="清除指定日期"
                  title="回到预设时间范围"
                  onClick={() => onSelectDay("")}
                >
                  <X size={12} aria-hidden="true" />
                </button>
              </span>
            ) : (
              <button
                type="button"
                className="radar-day-trigger"
                onClick={openDatePicker}
                title="按日历选择具体某一天"
              >
                <CalendarDays size={14} aria-hidden="true" />
                <span>指定日</span>
              </button>
            )}
          </div>
        </div>

        <button
          type="button"
          className={`radar-heartbeat ${heartbeatTone}`}
          onClick={onOpenSchedule}
          title="查看采集与画像分析调度详情"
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
      </div>

      <div className="radar-funnel-steps" role="group" aria-label="信息加工流水线">
        {steps.map((item, idx) => (
          <div key={item.id} className="radar-funnel-cell">
            <button
              type="button"
              className={`radar-funnel-step tone-${item.tone}${activeStage === item.id ? " active" : ""}`}
              aria-pressed={activeStage === item.id}
              onClick={() => onSelectStage(item.id)}
            >
              <div className="radar-funnel-step-head">
                <span className="radar-funnel-badge">{item.step}</span>
                <span className="radar-funnel-label">{item.label}</span>
              </div>
              <div className="radar-funnel-value v5-tabular">
                <strong>{funnel ? item.count : "–"}</strong>
                <span>{item.unit}</span>
              </div>
              <div className="radar-funnel-hint">{item.hint}</div>
            </button>
            {idx < steps.length - 1 && (
              <span className="radar-funnel-arrow" aria-hidden="true">
                <ArrowRight size={14} />
              </span>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
