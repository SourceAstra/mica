import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { ChevronDown, Moon, Plus, Radio, X } from "lucide-react";
import { api, message } from "./api";
import type { Persona } from "./Onboarding";
import { DiscoveryConnections } from "./DiscoveryConnections";
import { DiscoveryPacks } from "./DiscoveryPacks";
import { DiscoverySourceSettings } from "./DiscoverySourceSettings";
import { discoveryDate } from "./discoveryDisplay";
import { SettingsSaveBar } from "./SettingsLayout";
import { ScreeningStatus } from "./ScreeningStatus";
import { discoverySettingsTabs, settingsLocation } from "./routes";
import type { DiscoverySettingsTab } from "./routes";
import { LearningEvidence } from "./LearningEvidence";
import { sleepRunLabel, sleepSearchLabel } from "./SleepLearningSummary";
import type { DirectionYieldWindow, DiscoveryCollection, DiscoveryOverview, DiscoveryPolicy, DiscoveryQuerySuggestion, SleepChangeLog } from "./types";
import { Tabs } from "./ui";
import { useScreeningStatus } from "./useScreeningStatus";
import { compactTokenCount } from "./ModelTokenUsage";
import "./discovery.css";

const SLEEP_RATING_LABELS: Record<string, string> = {
  high_value: "高价值",
  medium_value: "有用",
  no_value: "没用",
};

const DIRECTION_STATUS: Record<string, string> = {
  unbound: "待授权检索词", ambiguous: "检索词归属重叠", inactive: "来源待启用",
  insufficient: "样本不足", observed: "持续观察", shortfall: "连续两周达标偏低",
  collection_failure: "采集异常", insufficient_feedback: "反馈样本不足", healthy: "供给健康",
};

function withRuntime(saved: DiscoveryOverview, next: DiscoveryOverview): DiscoveryOverview {
  return {
    ...saved,
    jobs: next.jobs,
    last_collection: next.last_collection,
    sleep_run: next.sleep_run,
  };
}

function DirectionYield({ windows, timezone }: { windows?: DirectionYieldWindow[]; timezone: string }) {
  return (windows ?? []).map((week) => (
    <p className="workspace-note" key={week.start}>
      {discoveryDate(week.start, timezone)} 至 {discoveryDate(week.end, timezone)} · 达标 {week.qualified}/{week.judged} 条
      · 待筛 {week.pending} · 重复 {week.duplicates} · 正向 {week.positive} · 方向无关 {week.negative}
      {week.known != null && ` · 已知 ${week.known} · 太浅 ${week.shallow ?? 0} · 已采用 ${week.adopted ?? 0}`}
    </p>
  ));
}

function hasSleepChangeLog(log?: SleepChangeLog | null): log is SleepChangeLog {
  if (!log) return false;
  return Boolean(
    log.reviewed_articles?.length
      || log.concepts_added_prefer?.length
      || log.concepts_added_suppress?.length
      || log.depth_changes?.length
      || log.rules_added?.length
      || log.rules_removed?.length
      || log.searches_spawned?.length
      || log.hosts_promoted?.length
      || log.hosts_demoted?.length,
  );
}

export function DiscoverySettings({
  active,
  tab,
  sourceId,
  settingsVersion,
  onTabChange,
  domains,
  onChanged,
  openPrompts,
  openProfile,
  openTaste,
  persona,
}: {
  active: boolean;
  tab: DiscoverySettingsTab;
  sourceId?: string;
  settingsVersion: number;
  onTabChange: (tab: DiscoverySettingsTab) => void;
  domains: string[];
  onChanged: () => void;
  openPrompts: () => void;
  openProfile?: (suggestion?: DiscoveryQuerySuggestion) => void;
  openTaste?: () => void;
  persona: Persona;
}) {
  return (
    <>
      {active && <Tabs id="discovery-settings" className="workspace-tabs-line settings-section-tabs" label="知识源与更新"
        active={tab} items={discoverySettingsTabs} onChange={onTabChange} />}
      <div id="discovery-settings-panel" role="tabpanel" aria-labelledby={active ? `discovery-settings-${tab}` : undefined} hidden={!active}>
        <DiscoverySchedule active={active && tab === "automation"} settingsVersion={settingsVersion} onChanged={onChanged}
          openPrompts={openPrompts} openProfile={openProfile} openTaste={openTaste} domains={domains} />
        {active && tab === "sources" && <DiscoverySourceSettings key={sourceId} sourceId={sourceId} domains={domains} onChanged={onChanged}
          openProfile={openProfile} persona={persona} />}
        {active && tab === "connections" && <DiscoveryConnections domains={domains} onChanged={onChanged} />}
        {active && tab === "packs" && <DiscoveryPacks domains={domains} onChanged={onChanged} />}
      </div>
    </>
  );
}

function DiscoverySchedule({ active, settingsVersion, onChanged, openPrompts, openProfile, openTaste, domains }: {
  active: boolean;
  settingsVersion: number;
  onChanged: () => void;
  openPrompts: () => void;
  openProfile?: (suggestion?: DiscoveryQuerySuggestion) => void;
  openTaste?: () => void;
  domains: string[];
}) {
  const [editor, setEditor] = useState<{ saved: DiscoveryOverview; draft: DiscoveryPolicy } | null>(null);
  const [newTime, setNewTime] = useState("12:30");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const [sleepLogOpen, setSleepLogOpen] = useState(false);
  const saveEpoch = useRef(0);
  const saved = editor?.saved;
  const draft = editor?.draft;
  const dirty = Boolean(editor && JSON.stringify(editor.draft) !== JSON.stringify(editor.saved.value));
  const screening = useScreeningStatus({ active, requestModel: false, refreshKey: settingsVersion });
  const updatingRuntime = Boolean(active && (saved?.jobs.recommend?.running || saved?.sleep_run?.running));

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const { signal } = controller;
    const readEpoch = saveEpoch.current;
    setError("");
    void api<DiscoveryOverview>("/settings/discovery", { signal })
      .then((next) => {
        if (signal.aborted || readEpoch !== saveEpoch.current) return;
        setEditor((current) => current && JSON.stringify(current.draft) !== JSON.stringify(current.saved.value)
          ? { ...current, saved: withRuntime(current.saved, next) }
          : { saved: next, draft: next.value });
      })
      .catch((e) => { if (!signal.aborted && readEpoch === saveEpoch.current) setError(message(e)); });
    return () => controller.abort();
  }, [active, reload, screening.completion]);

  useEffect(() => {
    if (screening.completion) onChanged();
  }, [screening.completion]);

  useEffect(() => {
    if (!updatingRuntime) return;
    const controller = new AbortController();
    let loading = false;
    const timer = window.setInterval(() => {
      if (loading) return;
      loading = true;
      void api<DiscoveryOverview>("/settings/discovery", { signal: controller.signal })
        .then((next) => {
          if (controller.signal.aborted) return;
          setEditor((current) => current && { ...current, saved: withRuntime(current.saved, next) });
        })
        .catch(() => undefined)
        .finally(() => { loading = false; });
    }, 6000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [updatingRuntime]);

  if (!active) return null;
  if (!draft || !saved) return error ? (
    <div className="workspace-error" role="alert">
      {error} <button type="button" onClick={() => setReload((value) => value + 1)}>重新加载</button>
    </div>
  ) : <p className="workspace-note" role="status">正在加载更新设置…</p>;

  const patchDraft = (change: (value: DiscoveryPolicy) => DiscoveryPolicy) => {
    setNotice("");
    setEditor((current) => current && { ...current, draft: change(current.draft) });
  };
  const patchCollection = (fields: Partial<DiscoveryCollection>) =>
    patchDraft((value) => ({ ...value, collection: { ...value.collection, ...fields } }));

  const addTimeSlot = () => {
    const val = newTime.trim();
    if (!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(val)) return;
    const times = draft.collection.times ?? [];
    if (times.includes(val) || times.length >= 6) return;
    patchCollection({ times: [...times, val].sort() });
  };

  const removeTimeSlot = (slot: string) => {
    const times = draft.collection.times ?? [];
    if (times.length <= 1) return;
    patchCollection({ times: times.filter((t) => t !== slot) });
  };

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || !dirty) return;
    setNotice("");
    setError("");
    saveEpoch.current += 1;
    setBusy(true);
    try {
      const next = await api<DiscoveryOverview>("/settings/discovery", {
        method: "PUT",
        body: JSON.stringify({ ...draft, timezone: draft.timezone.trim(), revision_id: saved.revision_id }),
      });
      setEditor({ saved: next, draft: next.value });
      setNotice("更新与睡梦设置已保存。");
      onChanged();
    } catch (e) {
      setError(message(e));
    } finally {
      saveEpoch.current += 1;
      setBusy(false);
    }
  };

  const recommendation = saved.jobs.recommend;
  const sleep = draft.sleep;
  const domainGrants = sleep?.domain_search ?? [];
  const sleepRun = saved.sleep_run;
  const times = draft.collection.times ?? [];
  const lastCollection = saved.last_collection;

  return (
    <form className="workspace-form discovery-schedule" onSubmit={save}>
      <fieldset className="discovery-schedule-fields" disabled={busy} aria-label="自动更新与睡梦">
        <header className="settings-panel settings-block-heading">
          <h2>更新与睡梦</h2>
          <span className="workspace-note">当前时区：{saved.value.timezone}（可在「偏好与创作 → 输出与显示」修改）</span>
        </header>

        <ScheduleStage
          title="自动更新（采集后自动筛选）"
          icon={<Radio size={17} aria-hidden="true" />}
          enabled={draft.collection.enabled}
          description="按设定的时间段自动采集到期信源；采完后自动筛选与提炼（无模型时走规则降噪）。"
          onToggle={(enabled) => patchCollection({ enabled })}
        >
          {draft.collection.enabled ? (
            <div className="workspace-form">
              <div>
                <span className="workspace-note">每日更新档位（1 至 6 个时刻，采完自动触发筛选）：</span>
                <ul className="settings-route-chips" style={{ marginTop: 6 }} aria-label="每日更新档位">
                  {times.map((slot) => (
                    <li key={slot}>
                      <span className="v5-tabular">{slot}</span>
                      {times.length > 1 && (
                        <button type="button" aria-label={`移除 ${slot}`} onClick={() => removeTimeSlot(slot)}>
                          <X size={14} aria-hidden="true" />
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
              {times.length < 6 && (
                <div className="settings-link-row">
                  <input type="time" aria-label="新增更新时间" value={newTime} onChange={(e) => setNewTime(e.target.value)} />
                  <button type="button" className="workspace-btn" onClick={addTimeSlot} disabled={times.includes(newTime)}>
                    <Plus size={14} aria-hidden="true" /> 添加时间段
                  </button>
                  <button type="button" className="workspace-text" onClick={openPrompts}>编辑筛选规则</button>
                </div>
              )}
            </div>
          ) : (
            <p className="workspace-note">当前已关闭定时自动更新；在发现页手动采集或新增信源后，仍会自动触发筛选。</p>
          )}
          <ScreeningStatus {...screening} />
          {(lastCollection || recommendation?.running || recommendation?.error || recommendation?.finished_at) && (
            <details className="settings-disclosure discovery-run-detail">
              <summary>
                <span>{recommendation?.running ? "正在推荐新来源" : "采集与寻源记录"}</span>
                <ChevronDown size={16} aria-hidden="true" />
              </summary>
              <div className="workspace-form">
                {lastCollection && <p className="workspace-note">最近采集 {discoveryDate(lastCollection.last_run_at, saved.value.timezone)} · {lastCollection.title}
                  {lastCollection.last_error && " · " + lastCollection.last_error}
                </p>}
                {recommendation?.error && <p className="workspace-note">最近推荐失败 · {recommendation.error}</p>}
                {recommendation?.result.budget_exhausted && <p className="workspace-note">模型预算已用尽，自动推荐将等候剩余额度。</p>}
                {!recommendation?.running && !recommendation?.error && !recommendation?.result.budget_exhausted && recommendation?.finished_at && (
                  <p className="workspace-note">最近推荐 {discoveryDate(recommendation.finished_at, saved.value.timezone)} · {recommendation.result.sources?.length ?? 0} 个来源</p>
                )}
              </div>
            </details>
          )}
        </ScheduleStage>

        {sleep && (
          <ScheduleStage
            title="每日睡梦"
            icon={<Moon size={17} aria-hidden="true" />}
            enabled={sleep.enabled}
            description="复盘公开材料的评价，学习选材偏好、调优检索并按授权寻找信源。"
            onToggle={(enabled) => patchDraft((value) => ({ ...value, sleep: { ...sleep, enabled } }))}
          >
            <p className="workspace-note">
              睡梦模型会读取公开材料的评价、标题、短摘、内置伴读原稿中的论点与结果及原文片段。新偏好先小幅调整排序，再根据后续评价验证效果。
            </p>
            <div className="settings-fields">
              <label>每日开始时间
                <input type="time" required value={sleep.time}
                  onChange={(event) => { const time = event.target.value; patchDraft((value) => ({ ...value, sleep: { ...sleep, time } })); }} />
              </label>
            </div>
            <label className="onb-discovery-check">
              <input type="checkbox" checked={sleep.auto_search === true}
                onChange={(event) => patchDraft((value) => ({ ...value, sleep: { ...sleep, auto_search: event.target.checked } }))} />
              自动补搜已授权方向的公开材料
            </label>
            {domains.length > 0 && (
              <div className="settings-fields" role="group" aria-label="允许夜间联网寻找新信源的领域">
                <p className="workspace-note">只有勾选的领域，夜间才会把领域名发给模型寻找新信源。</p>
                {domains.map((domain) => (
                  <label key={domain} className="onb-discovery-check">
                    <input type="checkbox" checked={domainGrants.includes(domain)}
                      onChange={(event) => patchDraft((value) => ({ ...value, sleep: { ...sleep, domain_search: event.target.checked ? [...domainGrants, domain] : domainGrants.filter((d) => d !== domain) } }))} />
                    {domain}
                  </label>
                ))}
              </div>
            )}
            {sleepRun?.running && <p className="workspace-note" role="status">正在复盘文章反馈…</p>}
            {sleepRun?.error && <p className="settings-savebar-error">{sleepRun.day} · {sleepRun.error}</p>}
            {sleepRun && (
            <details className="settings-disclosure discovery-run-detail">
              <summary><span>复盘记录 · {sleepRun.day}</span><ChevronDown size={16} aria-hidden="true" /></summary>
              <div className="workspace-form">
                {sleepRun.status !== "reviewed" && <p className="workspace-note">{sleepRunLabel(sleepRun)}</p>}
                <p className="workspace-note" role="status">
                  {sleepRun.day} · 读入 {sleepRun.ingested ?? sleepRun.changed ?? 0} 条 · 复盘完成 {sleepRun.articles ?? 0} 篇 · 待补跑 {sleepRun.pending_after ?? 0} 条 · 实际生效 {sleepRun.effective_changes ?? 0} 项
                  {sleepRun.status === "reviewed" && ` · 高价值 ${sleepRun.high_value ?? sleepRun.high} · 有用 ${sleepRun.medium_value ?? sleepRun.valuable} · 没用 ${sleepRun.no_value ?? sleepRun.low} · 待深挖 ${sleepRun.deeper}`}
                  {sleepRun.input_tokens != null && sleepRun.output_tokens != null
                    ? ` · ${compactTokenCount(sleepRun.input_tokens + sleepRun.output_tokens)} Token` : ""}
                </p>
                {sleepRun.searches.map((search) => <p className="workspace-note" key={search.id}>
                  {search.query} · {sleepSearchLabel(search)}{search.error ? ` · ${search.error}` : ""}
                </p>)}
                {sleepRun.direction_diagnostics_error && <p className="workspace-note">{sleepRun.direction_diagnostics_error}</p>}
                {sleepRun.direction_diagnostics && (
                  <div className="v5-sleep-card">
                    <div className="v5-sleep-section">
                      <strong>画像方向的检索产出</strong>
                      {sleepRun.direction_diagnostics.items.length === 0 && (
                        <p className="workspace-note">当前画像还没有发现方向。确认方向后，睡梦会核对其检索产出。</p>
                      )}
                      {(sleepRun.direction_diagnostics.items ?? []).map((item, idx) => (
                        <details key={item.direction_id || `${item.domain}-${idx}`} open={item.status === "shortfall" || undefined}>
                          <summary>{item.domain} · <strong>{item.name}</strong> · {DIRECTION_STATUS[item.status] ?? item.status}</summary>
                          {item.query && <p className="workspace-note">当前检索词 · {item.query}</p>}
                          {item.collected_unique != null && (
                            <p className="workspace-note">
                              近 14 天 · 采集 {item.collected_unique} · 筛选 {item.screened_unique ?? 0} · 已评 {item.evaluated_unique ?? 0} · 正评 {item.positive_unique ?? 0}
                              {item.collection_errors ? ` · 异常源 ${item.collection_errors}` : ""}
                            </p>
                          )}
                          <DirectionYield windows={item.windows} timezone={saved.value.timezone} />
                          {item.suggestion && <p className="workspace-note">{item.suggestion}</p>}
                          {item.source_error && <p className="workspace-note">最近采集错误 · {item.source_error}</p>}
                          <LearningEvidence references={item.samples ?? []} />
                          {openProfile && item.proposed_query && !["dismissed", "inactive", "adopted"].includes(item.action_status || "")
                            && sleepRun.direction_diagnostics?.profile_revision && (
                            <button type="button" className="workspace-btn" onClick={() => {
                              const revision = sleepRun.direction_diagnostics?.profile_revision;
                              if (revision && item.proposed_query) openProfile({
                                profileRevision: revision, directionId: item.direction_id,
                                currentQuery: item.query, proposedQuery: item.proposed_query,
                              });
                            }}>在画像中比较检索词</button>
                          )}
                          {item.status === "inactive" && <a href={settingsLocation("discovery", "sources")}>前往知识源管理</a>}
                        </details>
                      ))}
                      {openProfile && <button type="button" className="workspace-btn" onClick={() => openProfile()}>调整画像</button>}
                    </div>
                  </div>
                )}
                {(sleepRun.source_diagnostics?.length ?? 0) > 0 && (
                  <div className="v5-sleep-card">
                    <div className="v5-sleep-section">
                      <strong>知识源处理建议</strong>
                      {sleepRun.source_diagnostics?.map((item) => (
                        <details key={item.source_id}>
                          <summary>
                            <strong>{item.title}</strong> · {item.filtered}/{item.judged} 条筛除
                            {item.ci > 0 && ` · ${item.ci} 条构建标签`}
                            {item.locked && " · 已锁定"}
                          </summary>
                          <p className="workspace-note">{item.suggestion}</p>
                          <ul>
                            {item.samples.map((sample, index) => (
                              <li key={index}>{sample.title} · {sample.reason}</li>
                            ))}
                          </ul>
                        </details>
                      ))}
                      <a href={settingsLocation("discovery", "sources")}>前往知识源管理</a>
                    </div>
                  </div>
                )}
                {(hasSleepChangeLog(sleepRun.change_log) || Boolean(sleepRun.taste_revision)) && (
                  <div className="discovery-source-actions" style={{ marginTop: 4 }}>
                    {hasSleepChangeLog(sleepRun.change_log) && (
                      <button type="button" className="workspace-btn" aria-expanded={sleepLogOpen} onClick={() => setSleepLogOpen((v) => !v)}>
                        {sleepLogOpen ? "收起本次更新明细" : "查看本次更新明细"}
                      </button>
                    )}
                    {openTaste && (
                      <button type="button" className="workspace-btn" onClick={openTaste}>
                        打开认知画像{sleepRun.taste_revision ? `（v${sleepRun.taste_revision}）` : ""}
                      </button>
                    )}
                  </div>
                )}
                {sleepLogOpen && sleepRun.change_log && (
                  <div className="v5-sleep-card" style={{ marginTop: 6 }}>
                    {Boolean(sleepRun.change_log.reviewed_articles?.length) && (
                      <div className="v5-sleep-section">
                        <span className="v5-sleep-section-label">复盘文章（{sleepRun.change_log.reviewed_articles?.length}）</span>
                        {sleepRun.change_log.reviewed_articles?.map((a, idx) => (
                          <div key={`${a.title}-${idx}`} className="v5-sleep-row">
                            <span>{a.title}</span>
                            {(a.rating || a.verdict) && (
                              <span className="v5-badge neutral">{SLEEP_RATING_LABELS[a.rating || ""] || a.rating || a.verdict}</span>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </details>
            )}
          </ScheduleStage>
        )}
      </fieldset>
      {error && <div className="settings-link-row">
        <button type="button" className="workspace-text" disabled={busy} onClick={() => {
          setEditor(null);
          setNotice("");
          setReload((value) => value + 1);
        }}>{dirty ? "放弃修改并重新加载" : "重新加载设置"}</button>
      </div>}
      <SettingsSaveBar busy={busy} dirty={dirty} label="保存更新设置" notice={notice} error={error}
        onReset={() => { setEditor({ saved, draft: saved.value }); setError(""); setNotice(""); }} />
    </form>
  );
}

function ScheduleStage({ title, icon, enabled, description, onToggle, children }: {
  title: string;
  icon: ReactNode;
  enabled?: boolean;
  description: string;
  onToggle?: (enabled: boolean) => void;
  children: ReactNode;
}) {
  return (
    <section className="settings-panel discovery-stage" aria-label={title}>
      <header className="discovery-stage-heading">
        <h3>{icon}{title}</h3>
        <p className="workspace-note">{description}</p>
        {onToggle && <label className="settings-check">
          <input type="checkbox" aria-label={`${title}开关`} checked={enabled} onChange={(event) => onToggle(event.target.checked)} />
          开启
        </label>}
      </header>
      <div className="workspace-form discovery-stage-body">{children}</div>
    </section>
  );
}
