import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { ArrowUpRight, ChevronDown, Filter, Moon, Radio } from "lucide-react";
import { api, message } from "./api";
import { DiscoveryConnections, DiscoveryPacks } from "./DiscoveryConnections";
import { DiscoverySourceSettings } from "./DiscoverySourceSettings";
import { discoveryDate } from "./discoveryDisplay";
import { appNumberFields, defaultPoolModel, modelChoiceLabel, parseNumbers, SLEEP_NUMBER_KEYS } from "./modelPool";
import type { AppNumberKey, NumberDraft } from "./modelPool";
import { NumberInputs, SettingsSaveBar } from "./SettingsLayout";
import { ScreeningStatus } from "./ScreeningStatus";
import { discoverySettingsTabs, settingsLocation } from "./routes";
import type { DiscoverySettingsTab } from "./routes";
import { LearningEvidence } from "./LearningEvidence";
import { sleepRunLabel, sleepSearchLabel } from "./SleepLearningSummary";
import type { DirectionYieldWindow, DiscoveryLimitField, DiscoveryOverview, DiscoveryPolicy, DiscoveryQuerySuggestion, DiscoveryStage, ModelPoolResponse, SleepChangeLog } from "./types";
import { Tabs } from "./ui";
import { useScreeningStatus } from "./useScreeningStatus";
import { compactTokenCount } from "./ModelTokenUsage";
import "./discovery.css";

const SLEEP_RATING_LABELS: Record<string, string> = {
  high_value: "高价值",
  medium_value: "有用",
  no_value: "没用",
};

const DIRECTION_STATUS = {
  unbound: "待授权检索词", ambiguous: "检索词归属重叠", inactive: "来源待启用",
  insufficient: "样本不足", observed: "持续观察", shortfall: "连续两周达标偏低",
};

type DiscoveryWork = "collection" | "screening";

function withRuntime(saved: DiscoveryOverview, next: DiscoveryOverview): DiscoveryOverview {
  return {
    ...saved,
    jobs: next.jobs,
    last_collection: next.last_collection,
    sleep_run: next.sleep_run,
  };
}

function DirectionYield({ windows, timezone }: { windows: DirectionYieldWindow[]; timezone: string }) {
  return windows.map((week) => (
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
  settingsVersion,
  onTabChange,
  domains,
  onChanged,
  openModels,
  openPrompts,
  openProfile,
  openTaste,
}: {
  active: boolean;
  tab: DiscoverySettingsTab;
  settingsVersion: number;
  onTabChange: (tab: DiscoverySettingsTab) => void;
  domains: string[];
  onChanged: () => void;
  openModels: (app: DiscoveryWork) => void;
  openPrompts: () => void;
  openProfile?: (suggestion?: DiscoveryQuerySuggestion) => void;
  openTaste?: () => void;
}) {
  return (
    <>
      {active && <Tabs id="discovery-settings" className="workspace-tabs-line settings-section-tabs" label="发现设置"
        active={tab} items={discoverySettingsTabs} onChange={onTabChange} />}
      <div id="discovery-settings-panel" role="tabpanel" aria-labelledby={active ? `discovery-settings-${tab}` : undefined} hidden={!active}>
        <DiscoverySchedule active={active && tab === "automation"} settingsVersion={settingsVersion} onChanged={onChanged} openModels={openModels}
          openPrompts={openPrompts} openProfile={openProfile} openTaste={openTaste} />
        {active && tab === "sources" && <DiscoverySourceSettings domains={domains} onChanged={onChanged} />}
        {active && tab === "connections" && <DiscoveryConnections domains={domains} onChanged={onChanged} />}
        {active && tab === "packs" && <DiscoveryPacks domains={domains} onChanged={onChanged} />}
      </div>
    </>
  );
}

function DiscoverySchedule({ active, settingsVersion, onChanged, openModels, openPrompts, openProfile, openTaste }: {
  active: boolean;
  settingsVersion: number;
  onChanged: () => void;
  openModels: (app: DiscoveryWork) => void;
  openPrompts: () => void;
  openProfile?: (suggestion?: DiscoveryQuerySuggestion) => void;
  openTaste?: () => void;
}) {
  const [editor, setEditor] = useState<{ saved: DiscoveryOverview; draft: DiscoveryPolicy } | null>(null);
  const [pool, setPool] = useState<ModelPoolResponse | null>(null);
  const [poolUnavailable, setPoolUnavailable] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const [sleepLogOpen, setSleepLogOpen] = useState(false);
  const [sleepModelDraft, setSleepModelDraft] = useState<NumberDraft<AppNumberKey> | null>(null);
  const saveEpoch = useRef(0);
  const saved = editor?.saved;
  const draft = editor?.draft;
  const sleepFields = appNumberFields("sleep").filter(({ key }) => SLEEP_NUMBER_KEYS.has(key));
  const sleepPoolValues: Partial<Record<AppNumberKey, number>> = {
    max_input_tokens: pool?.app_configs?.sleep?.max_input_tokens ?? 16000,
    max_output_tokens: pool?.app_configs?.sleep?.max_output_tokens ?? 2048,
    timeout_seconds: pool?.app_configs?.sleep?.timeout_seconds ?? 120,
  };
  const sleepPoolDirty = Boolean(
    pool && sleepModelDraft && sleepFields.some(({ key, inherit }) => {
      const raw = sleepModelDraft[key];
      const base = sleepPoolValues[key];
      return raw !== undefined && raw.trim() !== (inherit && base === 0 ? "" : String(base ?? ""));
    }),
  );
  const policyDirty = Boolean(editor && JSON.stringify(editor.draft) !== JSON.stringify(editor.saved.value));
  const dirty = Boolean(policyDirty || sleepPoolDirty);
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
    if (!active) return;
    const controller = new AbortController();
    const { signal } = controller;
    setPoolUnavailable(false);
    void api<ModelPoolResponse>("/models/pool", { signal })
      .then((next) => { if (!signal.aborted) setPool(next); })
      .catch(() => { if (!signal.aborted) setPoolUnavailable(true); });
    return () => controller.abort();
  }, [active, reload, settingsVersion]);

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
  ) : <p className="workspace-note" role="status">正在加载发现设置…</p>;

  const patchDraft = (change: (value: DiscoveryPolicy) => DiscoveryPolicy) => {
    setNotice("");
    setEditor((current) => current && { ...current, draft: change(current.draft) });
  };
  const patch = (key: DiscoveryWork, fields: Partial<DiscoveryStage>) =>
    patchDraft((value) => ({ ...value, [key]: { ...value[key], ...fields } }));
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || !dirty) return;
    setNotice("");
    setError("");
    let parsedSleepPool: Partial<Record<AppNumberKey, number>> | null = null;
    if (sleepPoolDirty) {
      try {
        parsedSleepPool = parseNumbers(sleepFields, sleepModelDraft ?? undefined, "每日睡梦");
      } catch (e) {
        setError(message(e));
        return;
      }
    }
    saveEpoch.current += 1;
    setBusy(true);
    try {
      if (policyDirty) {
        const next = await api<DiscoveryOverview>("/settings/discovery", {
          method: "PUT",
          body: JSON.stringify({ ...draft, timezone: draft.timezone.trim(), revision_id: saved.revision_id }),
        });
        setEditor({ saved: next, draft: next.value });
      }
      if (parsedSleepPool && pool) {
        const nextConfigs = {
          ...(pool.app_configs ?? {}),
          sleep: { ...(pool.app_configs?.sleep ?? {}), ...parsedSleepPool },
        };
        const nextPool = await api<ModelPoolResponse>("/models/pool", {
          method: "PUT",
          body: JSON.stringify({
            models: pool.models,
            active_model_uid: pool.active_model_uid,
            apps: pool.apps ?? {},
            app_configs: nextConfigs,
            revision_id: pool.revision_id,
          }),
        });
        setPool(nextPool);
        setSleepModelDraft(null);
      }
      setNotice("发现设置已保存。");
      onChanged();
    } catch (e) {
      setError(message(e));
    } finally {
      saveEpoch.current += 1;
      setBusy(false);
    }
  };

  const processNow = async () => {
    const result = await screening.start();
    if (result?.started) onChanged();
  };

  const recommendation = saved.jobs.recommend;
  const sleep = draft.sleep;
  const sleepRun = saved.sleep_run;
  const dailyCollection = draft.collection.enabled && Boolean(draft.collection.time);
  const autoRecommend = Boolean(draft.collection.auto_recommend ?? draft.collection.model_uid);
  const aiScreening = draft.screening.use_default_model !== false || Boolean(draft.screening.model_uid);
  const lastCollection = saved.last_collection;
  const modelLabel = (app: DiscoveryWork) => {
    if (poolUnavailable) return "暂时无法读取模型";
    if (!pool) return "正在读取模型…";
    const models = pool.models;
    const stageUid = draft[app].model_uid;
    const specified = models.find((model) => model.uid === stageUid && model.enabled);
    if (specified) return "指定 · " + modelChoiceLabel(specified, models);
    const route = (pool.apps?.[app] ?? []).flatMap((uid) => models.find((model) => model.enabled && model.uid === uid) ?? []);
    if (route.length > 0) {
      const name = modelChoiceLabel(route[0], models);
      return route.length === 1 ? name : name + " 等 " + route.length + " 个模型";
    }
    const fallback = defaultPoolModel(models, pool.active_model_uid);
    return fallback ? "全局默认 · " + modelChoiceLabel(fallback, models) : "尚未启用模型";
  };
  return (
    <form className="workspace-form discovery-schedule" onSubmit={save}>
      <fieldset className="discovery-schedule-fields" disabled={busy} aria-label="采集与预处理">
        <header className="settings-panel settings-block-heading">
          <h2>采集与预处理</h2>
          <label>调度时区
            <input required list="discovery-timezones" value={draft.timezone}
              onChange={(event) => { const timezone = event.target.value; patchDraft((value) => ({ ...value, timezone })); }} />
            <datalist id="discovery-timezones">
              <option value="Asia/Shanghai" />
              <option value="UTC" />
              <option value="America/New_York" />
              <option value="Europe/London" />
            </datalist>
          </label>
        </header>
        <ScheduleStage title="主动采集" icon={<Radio size={17} aria-hidden="true" />} description="从已启用的知识源获取新线索。">
          <div className="settings-fields">
            <label>采集安排
              <select value={dailyCollection ? "daily" : "manual"} onChange={(event) => {
                const enabled = event.target.value === "daily";
                patch("collection", { enabled, time: enabled ? draft.collection.time || "01:00" : draft.collection.time });
              }}>
                <option value="manual">仅手动采集</option>
                <option value="daily">每日定时采集</option>
              </select>
            </label>
            {dailyCollection && <label>每日开始时间
              <input type="time" required value={draft.collection.time} onChange={(event) => {
                if (event.target.value) patch("collection", { time: event.target.value });
              }} />
            </label>}
          </div>
          <StageLimits kind="collection" stage={draft.collection} fields={saved.limit_fields?.collection}
            onChange={(fields) => patch("collection", fields)} />
          {dailyCollection && (
            <div className="discovery-stage-option">
              <label className="settings-check">
                <input type="checkbox" checked={autoRecommend}
                  onChange={(event) => patch("collection", { auto_recommend: event.target.checked, model_uid: "" })} />
                定时用 AI 推荐新来源
              </label>
              {autoRecommend && <ScheduleModel title="推荐模型" summary={modelLabel("collection")}
                edit={() => openModels("collection")}
                useRoute={draft.collection.model_uid ? () => patch("collection", { model_uid: "", auto_recommend: true }) : undefined} />}
            </div>
          )}
          {(lastCollection || recommendation?.running || recommendation?.error || recommendation?.finished_at) && (
            <details className="settings-disclosure discovery-run-detail">
              <summary>
                <span>{recommendation?.running ? "正在推荐新来源" : "采集与推荐记录"}</span>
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

        <ScheduleStage title="AI 筛选与提炼" icon={<Filter size={17} aria-hidden="true" />} enabled={draft.screening.enabled}
          description="筛选已采集的线索，并用 AI 提炼摘要。"
          onToggle={(enabled) => patch("screening", { enabled })}
        >
          <div className="settings-fields">
            <label>每日处理时间
              <input type="time" required value={draft.screening.time}
                onChange={(event) => patch("screening", { time: event.target.value })} />
            </label>
            <label>处理方式
              <select value={aiScreening ? "ai" : "rules"}
                onChange={(event) => patch("screening", { use_default_model: event.target.value === "ai", model_uid: "" })}>
                <option value="ai">规则降噪 + AI 提炼</option>
                <option value="rules">仅规则降噪</option>
              </select>
            </label>
          </div>
          {aiScreening && <ScheduleModel title="筛选模型" summary={modelLabel("screening")} edit={() => openModels("screening")}
            useRoute={draft.screening.model_uid ? () => patch("screening", { model_uid: "", use_default_model: true }) : undefined} />}
          <StageLimits kind="screening" stage={draft.screening} fields={saved.limit_fields?.screening}
            onChange={(fields) => patch("screening", fields)} />
          <div className="settings-link-row">
            <button type="button" className="workspace-btn" disabled={screening.busy || dirty}
              onClick={() => { void processNow(); }}>
              {screening.busy ? "正在处理…" : aiScreening ? "立即萃取" : "立即筛选"}
            </button>
            <button type="button" className="workspace-text" onClick={openPrompts}>编辑筛选规则 <ArrowUpRight size={14} aria-hidden="true" /></button>
          </div>
          <ScreeningStatus {...screening} />
        </ScheduleStage>

      {sleep && (
        <ScheduleStage title="每日睡梦" icon={<Moon size={17} aria-hidden="true" />} enabled={sleep.enabled}
          description="复盘伴读与收藏反馈，改进后续发现。"
          onToggle={(enabled) => patchDraft((value) => ({ ...value, sleep: { ...sleep, enabled } }))}
        >
          <div className="settings-fields discovery-quantity-fields">
            <label>每日开始时间
              <input type="time" required value={sleep.time}
                onChange={(event) => { const time = event.target.value; patchDraft((value) => ({ ...value, sleep: { ...sleep, time } })); }} />
            </label>
            <label>每晚模型调用次数
              <input type="number" inputMode="numeric" required min={1} max={32} step={1}
                value={Number.isFinite(sleep.max_calls_per_night ?? 4) ? (sleep.max_calls_per_night ?? 4) : ""}
                onChange={(event) => patchDraft((value) => ({
                  ...value, sleep: { ...sleep, max_calls_per_night: event.target.valueAsNumber },
                }))} />
            </label>
            <label>调优观察窗口
              <select
                value={sleep.tuning_window_days === 14 ? 14 : 7}
                onChange={(event) => patchDraft((value) => ({
                  ...value, sleep: { ...sleep, tuning_window_days: Number(event.target.value) === 14 ? 14 : 7 },
                }))}
              >
                <option value={7}>最近 7 天（推荐）</option>
                <option value={14}>最近 14 天</option>
              </select>
            </label>
            <NumberInputs fields={sleepFields} values={sleepPoolValues} drafts={sleepModelDraft ?? undefined}
              disabled={busy || !pool} onChange={(k, v) => {
                setNotice("");
                setSleepModelDraft((cur) => ({ ...(cur ?? {}), [k]: v }));
              }} />
          </div>
          <label className="onb-discovery-check">
            <input type="checkbox" checked={sleep.use_model === true}
              onChange={(event) => patchDraft((value) => ({ ...value, sleep: { ...sleep, use_model: event.target.checked } }))} />
            允许模型归纳已评价的公开材料
          </label>
          <label className="onb-discovery-check">
            <input type="checkbox" checked={sleep.auto_search === true}
              onChange={(event) => patchDraft((value) => ({ ...value, sleep: { ...sleep, auto_search: event.target.checked } }))} />
            自动补搜已授权方向的公开材料
          </label>
          <p className="workspace-note">模型归纳与临时补搜分别计入模型和搜索预算。正式检索词在人物画像中确认。</p>
          {sleepRun?.running && <p className="workspace-note" role="status">正在复盘文章反馈…</p>}
          {sleepRun?.error && <p className="settings-savebar-error">{sleepRun.day} · {sleepRun.error}</p>}
          {sleepRun && (
          <details className="settings-disclosure discovery-run-detail">
            <summary><span>复盘记录 · {sleepRun.day}</span><ChevronDown size={16} aria-hidden="true" /></summary>
            <div className="workspace-form">
          {sleepRun && sleepRun.status !== "reviewed" && <p className="workspace-note">{sleepRunLabel(sleepRun)}</p>}
          <p className="workspace-note" role="status">
            {sleepRun.day} · 读入 {sleepRun.ingested ?? sleepRun.changed ?? 0} 条 · 复盘完成 {sleepRun.articles ?? 0} 篇 · 待补跑 {sleepRun.pending_after ?? 0} 条 · 实际生效 {sleepRun.effective_changes ?? 0} 项
            {sleepRun.status === "reviewed" && ` · 高价值 ${sleepRun.high_value ?? sleepRun.high} · 有用 ${sleepRun.medium_value ?? sleepRun.valuable} · 没用 ${sleepRun.no_value ?? sleepRun.low} · 待深挖 ${sleepRun.deeper}`}
            {sleepRun.input_tokens != null && sleepRun.output_tokens != null
              ? ` · ${compactTokenCount(sleepRun.input_tokens + sleepRun.output_tokens)} Token` : ""}
          </p>
          {sleepRun?.searches.map((search) => <p className="workspace-note" key={search.id}>
            {search.query} · {sleepSearchLabel(search)}{search.error ? ` · ${search.error}` : ""}
          </p>)}
          {sleepRun?.direction_diagnostics_error && <p className="workspace-note">{sleepRun.direction_diagnostics_error}</p>}
          {sleepRun?.direction_diagnostics && (
            <div className="v5-sleep-card">
              <div className="v5-sleep-section">
                <strong>画像方向的检索产出</strong>
                <p className="workspace-note">按检索词核对两周新材料。达标需通过筛选，并符合方向的相关性、深度和证据要求。</p>
                {sleepRun.direction_diagnostics.items.length === 0 && (
                  <p className="workspace-note">当前画像还没有发现方向。确认方向后，睡梦会核对其检索产出。</p>
                )}
                {sleepRun.direction_diagnostics.items.map((item) => (
                  <details key={item.direction_id} open={item.status === "shortfall" || undefined}>
                    <summary>{item.domain} · <strong>{item.name}</strong> · {DIRECTION_STATUS[item.status]}</summary>
                    {item.query && <p className="workspace-note">当前检索词 · {item.query}</p>}
                    <DirectionYield windows={item.windows} timezone={saved.value.timezone} />
                    {item.previous && <details>
                      <summary>上一个检索词的最后一次记录</summary>
                      <p className="workspace-note">{item.previous.query}</p>
                      <DirectionYield windows={item.previous.windows} timezone={saved.value.timezone} />
                    </details>}
                    <p className="workspace-note">{item.suggestion}</p>
                    {item.source_error && <p className="workspace-note">最近采集错误 · {item.source_error}</p>}
                    <LearningEvidence references={item.samples} />
                    {item.proposed_query && <p className="workspace-note">建议试采词 · {item.proposed_query}</p>}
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
          {(sleepRun?.source_diagnostics?.length ?? 0) > 0 && (
            <div className="v5-sleep-card">
              <div className="v5-sleep-section">
                <strong>知识源处理建议</strong>
                <p className="workspace-note">近 30 天常规采集的已筛选样本，重复结果单列。</p>
                {sleepRun?.source_diagnostics?.map((item) => (
                  <details key={item.source_id}>
                    <summary>
                      <strong>{item.title}</strong> · {item.filtered}/{item.judged} 条筛除
                      {item.ci > 0 && ` · ${item.ci} 条构建标签`}
                      {item.locked && " · 已锁定"}
                    </summary>
                    <p className="workspace-note">{item.suggestion}</p>
                    {item.query && <p className="workspace-note">当前检索词 · {item.query}</p>}
                    {item.duplicates > 0 && <p className="workspace-note">另有 {item.duplicates} 条重复结果</p>}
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
          {(hasSleepChangeLog(sleepRun?.change_log) || Boolean(sleepRun?.taste_revision)) && (
            <div className="discovery-source-actions" style={{ marginTop: 4 }}>
              {hasSleepChangeLog(sleepRun?.change_log) && (
                <button
                  type="button"
                  className="workspace-btn"
                  aria-expanded={sleepLogOpen}
                  onClick={() => setSleepLogOpen((v) => !v)}
                >
                  {sleepLogOpen ? "收起本次更新明细" : "查看本次更新明细"}
                </button>
              )}
              {openTaste && (
                <button type="button" className="workspace-btn" onClick={openTaste}>
                  打开认知画像{sleepRun?.taste_revision ? `（v${sleepRun.taste_revision}）` : ""}
                </button>
              )}
            </div>
          )}
          {sleepLogOpen && sleepRun?.change_log && (
            <div className="v5-sleep-card" style={{ marginTop: 6 }}>
              {(sleepRun.change_log.from_revision != null || sleepRun.taste_revision != null) && (
                <div className="v5-sleep-card-head">
                  <span className="v5-sleep-card-title">
                    画像演进：{sleepRun.change_log.from_revision != null
                      ? `v${sleepRun.change_log.from_revision} → v${sleepRun.change_log.to_revision ?? sleepRun.taste_revision ?? "?"}`
                      : `v${sleepRun.taste_revision}`}
                  </span>
                </div>
              )}
              {Boolean(sleepRun.change_log.reviewed_articles?.length) && (
                <div className="v5-sleep-section">
                  <span className="v5-sleep-section-label">复盘文章（{sleepRun.change_log.reviewed_articles?.length}）</span>
                  {sleepRun.change_log.reviewed_articles?.map((a, idx) => (
                    <div key={`${a.title}-${idx}`} className="v5-sleep-row">
                      <span>{a.title}</span>
                      {(a.rating || a.verdict) && (
                        <span className="v5-badge neutral">
                          {SLEEP_RATING_LABELS[a.rating || ""] || a.rating || a.verdict}
                        </span>
                      )}
                    </div>
                  ))}
                </div>
              )}
              {(Boolean(sleepRun.change_log.concepts_added_prefer?.length) || Boolean(sleepRun.change_log.concepts_added_suppress?.length)) && (
                <div className="v5-sleep-section">
                  <span className="v5-sleep-section-label">概念权重调整</span>
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    {sleepRun.change_log.concepts_added_prefer?.map((term) => (
                      <span key={`p-${term}`} className="v5-badge mica">+偏好 {term}</span>
                    ))}
                    {sleepRun.change_log.concepts_added_suppress?.map((term) => (
                      <span key={`s-${term}`} className="v5-badge danger">+降噪 {term}</span>
                    ))}
                  </div>
                </div>
              )}
              {Boolean(sleepRun.change_log.depth_changes?.length) && (
                <div className="v5-sleep-section">
                  <span className="v5-sleep-section-label">主题深度变更</span>
                  {sleepRun.change_log.depth_changes?.map((d, idx) => (
                    <div key={`${d.topic}-${idx}`} className="v5-sleep-row">
                      <span>
                        <strong>{d.topic}</strong> L{d.before} → L{d.after}
                        {d.reason ? `（${d.reason}）` : ""}
                      </span>
                    </div>
                  ))}
                </div>
              )}
              {(Boolean(sleepRun.change_log.rules_added?.length) || Boolean(sleepRun.change_log.rules_removed?.length)) && (
                <div className="v5-sleep-section">
                  <span className="v5-sleep-section-label">筛选条款变动</span>
                  {sleepRun.change_log.rules_added?.map((r) => (
                    <div key={r.id} className="v5-sleep-row">
                      <span>
                        <span className={`v5-badge ${r.polarity === "prefer" ? "mica" : "danger"}`} style={{ marginRight: 6 }}>
                          {r.polarity === "prefer" ? "新增保留" : "新增降噪"}
                        </span>
                        {r.text}
                      </span>
                    </div>
                  ))}
                  {sleepRun.change_log.rules_removed?.map((r) => (
                    <div key={r.id} className="v5-sleep-row">
                      <span>
                        <span className="v5-badge neutral" style={{ marginRight: 6 }}>已移除</span>
                        {r.text}
                      </span>
                    </div>
                  ))}
                </div>
              )}
              {Boolean(sleepRun.change_log.searches_spawned?.length) && (
                <div className="v5-sleep-section">
                  <span className="v5-sleep-section-label">派生检索</span>
                  {sleepRun.change_log.searches_spawned?.map((s, idx) => (
                    <div key={`${s.query}-${idx}`} className="v5-sleep-row">
                      <span>
                        <code>{s.query}</code>
                        {s.reason ? ` · ${s.reason}` : ""}
                      </span>
                    </div>
                  ))}
                </div>
              )}
              {(Boolean(sleepRun.change_log.hosts_promoted?.length) || Boolean(sleepRun.change_log.hosts_demoted?.length)) && (
                <div className="v5-sleep-section">
                  <span className="v5-sleep-section-label">信源域名画像</span>
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    {sleepRun.change_log.hosts_promoted?.map((h) => (
                      <span key={`hp-${h}`} className="v5-badge mica">提升 {h}</span>
                    ))}
                    {sleepRun.change_log.hosts_demoted?.map((h) => (
                      <span key={`hd-${h}`} className="v5-badge danger">降权 {h}</span>
                    ))}
                  </div>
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
      <SettingsSaveBar busy={busy} dirty={dirty} label="保存发现设置" notice={notice} error={error}
        onReset={() => { setEditor({ saved, draft: saved.value }); setSleepModelDraft(null); setError(""); setNotice(""); }} />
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
          <input type="checkbox" aria-label={`${title}自动运行`} checked={enabled} onChange={(event) => onToggle(event.target.checked)} />
          自动运行
        </label>}
      </header>
      <div className="workspace-form discovery-stage-body">{children}</div>
    </section>
  );
}

function ScheduleModel({ title, summary, edit, useRoute }: {
  title: string; summary: string; edit: () => void; useRoute?: () => void;
}) {
  return (
    <div className="discovery-stage-model">
      <div className="settings-current-model">
        <span>{title}</span>
        <strong>{summary}</strong>
      </div>
      <div className="settings-link-row">
        {useRoute && <button type="button" className="workspace-text" onClick={useRoute}>改用应用路由</button>}
        <button type="button" className="workspace-text" onClick={edit}>
          配置模型 <ArrowUpRight size={14} aria-hidden="true" />
        </button>
      </div>
    </div>
  );
}

const stageFieldCopy: Record<DiscoveryWork, Partial<Record<DiscoveryLimitField["key"], { label: string; hint?: string }>>> = {
  collection: {
    round_limit: { label: "定时每轮来源上限", hint: "手动采集按 4 倍计算，最多 100 个来源。" },
    concurrency: { label: "同时采集来源数" },
    entries_per_source_run: { label: "每个来源收录上限" },
    arxiv_results: { label: "arXiv 论文数", hint: "来源链接指定数量时，以链接为准。" },
  },
  screening: {
    round_limit: { label: "每轮筛选条数" },
    model_batch_size: { label: "每批交给 AI 的条数" },
    excerpt_limit: { label: "每轮补抓正文数", hint: "设为 0 可关闭补抓。" },
  },
};

function StageLimits({ kind, stage, fields, onChange }: {
  kind: DiscoveryWork;
  stage: DiscoveryStage;
  fields?: DiscoveryLimitField[];
  onChange: (fields: Partial<DiscoveryStage>) => void;
}) {
  if (!fields?.length) return null;
  const copy = stageFieldCopy[kind];
  const common = fields.filter(({ key }) => copy[key]);
  const advanced = fields.filter(({ key }) => !copy[key]);
  const renderField = ({ key, label, default: fallback, min, max }: DiscoveryLimitField) => {
    const value = stage[key] ?? fallback;
    const hint = copy[key]?.hint ?? (key === "candidate_retention_limit" ? "只影响发现候选的保留数量。" : undefined);
    return <label key={key}>{copy[key]?.label ?? label}
      <input type="number" inputMode="numeric" required min={min} max={max} step={1} value={Number.isFinite(value) ? value : ""}
        onChange={(event) => onChange({ [key]: event.target.valueAsNumber })} />
      {hint && <small>{hint}</small>}
    </label>;
  };
  return <>
    <div className="settings-fields discovery-quantity-fields">{common.map(renderField)}</div>
    {advanced.length > 0 && <details className="settings-disclosure" onInvalid={(event) => { event.currentTarget.open = true; }}>
      <summary>高级运行参数 <ChevronDown size={16} aria-hidden="true" /></summary>
      <div className="settings-fields">{advanced.map(renderField)}</div>
    </details>}
  </>;
}
