import { useEffect, useState } from "react";
import { ArrowRight, Check, Clock3, ListChecks } from "lucide-react";
import { api, message } from "./api";
import type { FeedSource } from "./types";

export type SourceStartup = {
  url: string;
  title: string;
  status: NonNullable<FeedSource["startup_status"]>;
  source_status: FeedSource["status"] | null;
  error: string | null;
  next_attempt_at: string;
};

const startupLabels: Record<SourceStartup["status"], string> = {
  queued: "等待试采",
  running: "正在试采",
  retry: "等待重试",
  complete: "试采完成",
  failed: "试采失败",
  cancelled: "已取消",
};

function awaitingTrial(source: SourceStartup) {
  return source.status === "queued" || source.status === "running" || source.status === "retry";
}

export function OnboardingSourceProgress({ revision, initial, skipped, onRetryRegistration, onManage, onConnectMobile, onDiscover, busy }: {
  revision: string;
  initial: SourceStartup[];
  skipped: { url: string; reason: string }[];
  onRetryRegistration: () => void;
  onManage: () => void;
  onConnectMobile?: () => void;
  onDiscover: () => void;
  busy: boolean;
}) {
  const [sources, setSources] = useState(initial);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const pending = sources.some(awaitingTrial);
  const active = sources.filter((source) => source.source_status === "active").length;
  const otherSkipped = skipped.filter(({ url }) => !sources.some((source) => source.url === url));

  useEffect(() => {
    if (!initial.some(awaitingTrial) && !reload) return;
    const controller = new AbortController();
    let timer: number;
    const refresh = async () => {
      try {
        const data = await api<{ source_startups: SourceStartup[] }>(
          `/onboarding/source-startups?revision_id=${encodeURIComponent(revision)}`,
          { signal: controller.signal },
        );
        if (controller.signal.aborted) return;
        setSources(data.source_startups);
        setError("");
        if (data.source_startups.some(awaitingTrial)) timer = window.setTimeout(refresh, 5000);
      } catch (err) {
        if (!controller.signal.aborted) setError(message(err));
      }
    };
    timer = window.setTimeout(refresh, reload ? 0 : 3000);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [initial, reload, revision]);

  return (
    <div className="onb-startup">
      {!!sources.length && (
        <>
          <div className="onb-startup-summary" role="status">
            {pending ? <Clock3 size={18} aria-hidden="true" /> : active === sources.length
              ? <Check size={18} aria-hidden="true" /> : <ListChecks size={18} aria-hidden="true" />}
            <strong>已启用 {active} / {sources.length} 个来源</strong>
          </div>
          <p className="onb-muted">{pending
            ? "已确认的来源在后台试采，取得有效条目后自动启用。你可以先进入发现。"
            : active === sources.length ? "已启用来源的更新可在发现中查看。"
              : "仍有来源待处理。可在知识源设置查看原因、调整来源或重新试采。"}</p>
        </>
      )}
      {error && <p className="onb-error" role="alert">{error}</p>}
      <ul className="onb-startup-list">
        {sources.map((source) => {
          const enabled = source.source_status === "active";
          const label = enabled ? "已启用" : source.source_status === "paused" ? "已停用"
            : source.status === "cancelled" && source.source_status === "ready" ? "试采通过，待启用" : startupLabels[source.status];
          const reason = source.error || (!source.source_status && skipped.find(({ url }) => url === source.url)?.reason);
          return (
            <li key={source.url}>
              <strong>{source.title}</strong><span className={enabled ? "is-active" : ""}>{label}</span>
              {!enabled && reason && <small>{reason}</small>}
              {!enabled && source.status === "retry" && <small>下次尝试 {new Date(source.next_attempt_at).toLocaleString("zh-CN")}</small>}
            </li>
          );
        })}
        {otherSkipped.map((source) => <li key={source.url}><strong>{source.url}</strong><span>登记失败</span><small>{source.reason}</small></li>)}
      </ul>
      <div className="onb-actions">
        {error && <button type="button" onClick={() => setReload((count) => count + 1)}>刷新试采状态</button>}
        {otherSkipped.length > 0 && <button type="button" disabled={busy} onClick={onRetryRegistration}>重试登记</button>}
        <button type="button" disabled={busy} onClick={onManage}>管理知识源</button>
        {onConnectMobile ? (
          <>
            <button type="button" disabled={busy} onClick={onDiscover}>跳过，直接进入发现</button>
            <button className="onb-primary" type="button" disabled={busy} onClick={onConnectMobile}>下一步：连接手机（可选） <ArrowRight size={16} aria-hidden="true" /></button>
          </>
        ) : (
          <button className="onb-primary" type="button" disabled={busy} onClick={onDiscover}>前往发现 <ArrowRight size={16} aria-hidden="true" /></button>
        )}
      </div>
    </div>
  );
}
