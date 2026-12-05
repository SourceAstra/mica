import { useRef, useState } from "react";
import type { ReactNode } from "react";
import {
  ArrowRight, CalendarDays, ChevronDown, ChevronUp, Radio, RefreshCw, Sparkles, Square, X,
} from "lucide-react";
import { AiStopButton } from "./AiStopButton";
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

/** 时间范围控件（挂在页头 actions 区，与标题同行） */
export function RadarTimeControls({
  dateRange,
  day,
  maxDay,
  onSelectRange,
  onSelectDay,
}: {
  dateRange: DiscoveryDateRange;
  day: string;
  maxDay?: string;
  onSelectRange: (range: DiscoveryDateRange) => void;
  onSelectDay: (day: string) => void;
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

  return (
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
          max={maxDay}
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
              <span>{formatShortDayChip(day, maxDay)}</span>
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
  // 漏斗默认收起为微缩条：老用户日常只关心计数与当前层，四张大卡按需展开。
  const [funnelOpen, setFunnelOpen] = useState(false);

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
      {!funnelOpen ? (
        <div className="radar-funnel-strip" role="group" aria-label="信息加工流水线（点击数字切换层级）">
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
              {idx < steps.length - 1 && <ArrowRight size={12} className="radar-strip-arrow" aria-hidden="true" />}
            </span>
          ))}
          {showAnalyzeButton && (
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
          <button
            type="button"
            className="radar-funnel-toggle"
            aria-expanded={funnelOpen}
            title="展开完整流水线视图"
            onClick={() => setFunnelOpen(true)}
          >
            展开 <ChevronDown size={13} aria-hidden="true" />
          </button>
        </div>
      ) : (
        <>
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
                  {item.id === "raw_all" && (
                    <span
                      role="button"
                      tabIndex={0}
                      className={`radar-funnel-collect${collecting ? " busy" : ""}`}
                      aria-label={collecting ? "正在重新采集全部启用信源" : "立即重新采集全部启用信源"}
                      title={collecting ? "正在采集全部启用信源…" : "立即对全部启用信源重新采集一轮最新信息"}
                      onClick={(e) => {
                        e.stopPropagation();
                        if (!collecting) onCollectNow();
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.stopPropagation();
                          e.preventDefault();
                          if (!collecting) onCollectNow();
                        }
                      }}
                    >
                      <RefreshCw size={12} className={collecting ? "radar-spin" : undefined} aria-hidden="true" />
                      {collecting ? "采集中…" : "重新采集"}
                    </span>
                  )}
                  {item.id === "unprocessed" && showAnalyzeButton && (
                    <span
                      role="button"
                      tabIndex={0}
                      className={`radar-funnel-collect${analyzing ? " busy stoppable" : ""}`}
                      aria-label={analyzing ? "停止萃取" : undefined}
                      title={analyzing ? "萃取进行中，点击停止" : undefined}
                      onClick={(e) => {
                        e.stopPropagation();
                        if (analyzing) onStop();
                        else onAnalyzeNow();
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.stopPropagation();
                          e.preventDefault();
                          if (analyzing) onStop();
                          else onAnalyzeNow();
                        }
                      }}
                    >
                      <Sparkles size={12} className={analyzing ? "radar-spin" : undefined} aria-hidden="true" />
                      {analyzing ? "萃取中…" : analyzeLabel}
                      {analyzing && <Square size={10} className="ai-stop-glyph" aria-hidden="true" />}
                    </span>
                  )}
                </button>
                {idx < steps.length - 1 && (
                  <span className="radar-funnel-arrow" aria-hidden="true">
                    <ArrowRight size={14} />
                  </span>
                )}
              </div>
            ))}
          </div>
          <button
            type="button"
            className="radar-funnel-toggle"
            aria-expanded={funnelOpen}
            title="收起为单行微缩视图"
            onClick={() => setFunnelOpen(false)}
          >
            收起 <ChevronUp size={13} aria-hidden="true" />
          </button>
        </>
      )}
      {children}
    </section>
  );
}
