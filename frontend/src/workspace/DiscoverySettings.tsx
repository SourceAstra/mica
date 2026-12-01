import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { Filter, Moon, Radio } from "lucide-react";
import { api, message } from "./api";
import { DiscoveryConnections, DiscoveryPacks } from "./DiscoveryConnections";
import { DiscoverySourceSettings } from "./DiscoverySourceSettings";
import { discoveryDate } from "./discoveryDisplay";
import { modelChoiceLabel } from "./modelPool";
import { discoverySettingsTabs } from "./routes";
import type { DiscoverySettingsTab } from "./routes";
import type { DiscoveryLimitField, DiscoveryOverview, DiscoveryPolicy, DiscoveryProcessingResult, DiscoveryStage, ModelPoolResponse, SleepChangeLog } from "./types";
import { Tabs } from "./ui";
import { compactTokenCount } from "./ModelTokenUsage";
import "./discovery.css";

const SLEEP_RATING_LABELS: Record<string, string> = {
  high_value: "高价值",
  medium_value: "一般价值",
  no_value: "无价值",
};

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
  tab,
  onTabChange,
  domains,
  onChanged,
  openModels,
  openPrompts,
  openTaste,
}: {
  tab: DiscoverySettingsTab;
  onTabChange: (tab: DiscoverySettingsTab) => void;
  domains: string[];
  onChanged: () => void;
  openModels: () => void;
  openPrompts: () => void;
  openTaste?: () => void;
}) {
  return (
    <>
      <Tabs id="discovery-settings" className="workspace-tabs-line discovery-settings-tabs" label="发现设置" active={tab} items={discoverySettingsTabs} onChange={onTabChange} />
      <div id="discovery-settings-panel" role="tabpanel" aria-labelledby={`discovery-settings-${tab}`}>
        {tab === "automation" && <DiscoverySchedule onChanged={onChanged} openModels={openModels} openPrompts={openPrompts} openTaste={openTaste} />}
        {tab === "sources" && <DiscoverySourceSettings domains={domains} onChanged={onChanged} />}
        {tab === "connections" && <DiscoveryConnections domains={domains} onChanged={onChanged} />}
        {tab === "packs" && <DiscoveryPacks domains={domains} onChanged={onChanged} />}
      </div>
    </>
  );
}

function DiscoverySchedule({ onChanged, openModels, openPrompts, openTaste }: {
  onChanged: () => void;
  openModels: () => void;
  openPrompts: () => void;
  openTaste?: () => void;
}) {
  const [saved, setSaved] = useState<DiscoveryOverview | null>(null);
  const [draft, setDraft] = useState<DiscoveryPolicy | null>(null);
  const [pool, setPool] = useState<ModelPoolResponse | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const [processing, setProcessing] = useState(false);
  const [runResult, setRunResult] = useState<DiscoveryProcessingResult | null>(null);
  const [sleepLogOpen, setSleepLogOpen] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setError("");
    void Promise.all([
      api<DiscoveryOverview>("/settings/discovery", { signal }),
      api<ModelPoolResponse>("/models/pool", { signal }),
    ]).then(([settings, modelPool]) => {
      if (signal.aborted) return;
      setSaved(settings);
      setDraft(settings.value);
      setPool(modelPool);
    }).catch((e) => { if (!signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, [reload]);

  useEffect(() => {
    if (!saved?.jobs.screening?.running && !saved?.sleep_run?.running && !processing) return;
    const controller = new AbortController();
    let loading = false;
    const timer = window.setInterval(() => {
      if (loading) return;
      loading = true;
      void api<DiscoveryOverview>("/settings/discovery", { signal: controller.signal })
        .then((next) => {
          if (controller.signal.aborted) return;
          setSaved((current) => current && { ...current, jobs: next.jobs, last_collection: next.last_collection, sleep_run: next.sleep_run });
        })
        .catch(() => undefined)
        .finally(() => { loading = false; });
    }, 6000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [saved?.jobs.screening?.running, saved?.sleep_run?.running, processing]);

  if (!draft || !saved) return error ? (
    <div className="workspace-error" role="alert">
      {error} <button type="button" onClick={() => setReload((value) => value + 1)}>重新加载</button>
    </div>
  ) : <p className="workspace-note" role="status">正在加载发现设置…</p>;

  const patch = (key: "collection" | "screening", fields: Partial<DiscoveryStage>) =>
    setDraft((value) => value && { ...value, [key]: { ...value[key], ...fields } });
  const dirty = JSON.stringify(draft) !== JSON.stringify(saved.value);
  const save = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setNotice("");
    setError("");
    try {
      const next = await api<DiscoveryOverview>("/settings/discovery", {
        method: "PUT",
        body: JSON.stringify({ ...draft, timezone: draft.timezone.trim(), revision_id: saved.revision_id }),
      });
      setSaved(next);
      setDraft(next.value);
      setNotice("采集与预处理设置已保存，将在后续运行中生效。");
      onChanged();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const processNow = async () => {
    setProcessing(true);
    setError("");
    setNotice("");
    try {
      const result = await api<DiscoveryProcessingResult>("/discovery/process", { method: "POST", body: "{}", timeoutMs: 1200000 });
      setRunResult(result);
      if (result.error) setError(result.error);
      if (!result.started) setNotice(result.running ? "已有情报处理任务运行中。" : result.reason === "retry_limit" ? "已达本日连续失败上限，明日恢复。" : "正在等待下次重试。");
      const next = await api<DiscoveryOverview>("/settings/discovery");
      setSaved((current) => current && { ...current, jobs: next.jobs, last_collection: next.last_collection, sleep_run: next.sleep_run });
      onChanged();
    } catch (e) {
      setError(message(e));
    } finally {
      setProcessing(false);
    }
  };

  const recommendation = saved.jobs.recommend;
  const screening = saved.jobs.screening;
  const sleep = draft.sleep;
  const sleepRun = saved.sleep_run;
  const result = screening?.result || (runResult?.started ? runResult : undefined);
  const retryAt = screening?.retry_at || runResult?.retry_at;
  const autoRecommend = Boolean(draft.collection.auto_recommend ?? draft.collection.model_uid);
  const formatRouteSummary = (appKey: "collection" | "screening") => {
    const allModels = pool?.models || [];
    const enabled = allModels.filter((m) => m.enabled);
    const routeUids = pool?.apps?.[appKey] || [];
    const cfg = pool?.app_configs?.[appKey];
    const thinking =
      cfg?.thinking === "off" ? "关闭思考" : cfg?.thinking === "on" ? "开启思考" : "思考默认";
    const suffix =
      appKey === "screening"
        ? `（${thinking} · ${cfg?.workers ?? pool?.app_workers?.screening ?? 1} 并发）`
        : `（${thinking}）`;
    if (routeUids.length > 0) {
      const names = routeUids
        .map((uid) => allModels.find((m) => m.uid === uid))
        .filter((m): m is NonNullable<typeof m> => Boolean(m))
        .map((m) => modelChoiceLabel(m, allModels));
      if (names.length > 0) return `${names.join(" · ")}${suffix}`;
    }
    const fallback = enabled.find((m) => m.uid === pool?.active_model_uid) || enabled[0];
    return fallback ? `跟随全局默认：${modelChoiceLabel(fallback, allModels)}${suffix}` : "尚未配置可用模型";
  };
  const collectionRouteSummary = formatRouteSummary("collection");
  const screeningRouteSummary = formatRouteSummary("screening");
  return (
    <form className="workspace-form discovery-schedule" onSubmit={save}>
      <div className="discovery-schedule-head">
        <div>
          <h3>采集与预处理</h3>
          <p className="workspace-note">先采集公开标题与短摘，再经 0-Token 本地降噪后交由 AI 提纯筛选。</p>
        </div>
        <label>调度时区
          <input required list="discovery-timezones" value={draft.timezone} onChange={(e) => setDraft({ ...draft, timezone: e.target.value })} />
          <datalist id="discovery-timezones">
            <option value="Asia/Shanghai" />
            <option value="UTC" />
            <option value="America/New_York" />
            <option value="Europe/London" />
          </datalist>
        </label>
      </div>
      <div className="discovery-stages">
        <ScheduleStage
          title="主动采集" icon={<Radio size={19} aria-hidden="true" />} stage={draft.collection}
          description="0 Token 采集覆盖全部 5 类已启用知识源：RSS/Atom 订阅、arXiv 学术论文、GitHub Releases、公开网页与 Tavily 检索，均不消耗大模型 Token。"
          onChange={(fields) => patch("collection", fields)}
        >
          <label>采集安排
            <select value={draft.collection.time ? "daily" : "interval"} onChange={(e) => patch("collection", { time: e.target.value === "daily" ? "01:00" : "" })}>
              <option value="interval">按来源间隔</option>
              <option value="daily">每日定时</option>
            </select>
          </label>
          {draft.collection.time && (
            <label>每日开始时间
              <input type="time" required value={draft.collection.time} onChange={(e) => {
                if (e.target.value) patch("collection", { time: e.target.value });
              }} />
              <small>到点后采集符合各自间隔的来源。</small>
            </label>
          )}
          <label className="workspace-inlinecheck" title="开启且设为每日定时后，到点将调用「信息采集」路由模型自动寻找新来源">
            <input
              type="checkbox"
              checked={autoRecommend}
              onChange={(e) => patch("collection", { auto_recommend: e.target.checked, model_uid: "" })}
            />
            <span>定时自动 AI 推荐新来源</span>
          </label>
          <small className="workspace-note">
            {autoRecommend
              ? draft.collection.time
                ? "已启用：每日定时采集后将调用「信息采集」模型路由推荐新信源，存入「知识源」待确认。"
                : "需将上方采集安排设为「每日定时」才会自动执行；也可在「知识源」随时手动触发推荐。"
              : "已关闭：仅执行上述 5 类知识源的 0 Token 协议抓取，不主动调用大模型推荐新来源。"}
          </small>
          <StageLimits kind="collection" stage={draft.collection} fields={saved.limit_fields?.collection}
            onChange={(fields) => patch("collection", fields)} />
          {recommendation?.running && <p className="workspace-note">正在寻找新来源…</p>}
          {recommendation?.error && <p className="workspace-note">最近自动推荐失败 · {recommendation.error}</p>}
          {recommendation?.result.budget_exhausted && <p className="workspace-note" role="status">模型预算已用尽，自动推荐将等候剩余额度。</p>}
          {!recommendation?.running && !recommendation?.error && !recommendation?.result.budget_exhausted && recommendation?.finished_at && (
            <p className="workspace-note">最近推荐 {discoveryDate(recommendation.finished_at, saved.value.timezone)} · {recommendation.result.sources?.length ?? 0} 个来源</p>
          )}
        </ScheduleStage>

        <ScheduleStage
          title="AI筛选与提炼" icon={<Filter size={19} aria-hidden="true" />} stage={draft.screening}
          description="无论选择哪种模式，都会先执行 0-Token 本地降噪（GitHub 发布噪声、近期标题去重、排除词、认知画像抑制词与泛源门控），仅把通过降噪的高潜候选送入 AI。"
          onChange={(fields) => patch("screening", fields)}
        >
          <label>每日处理时间
            <input type="time" required value={draft.screening.time} onChange={(e) => patch("screening", { time: e.target.value })} />
            <small>每日到点自动筛选与提炼一次已入库线索；其余时间只在你点击「立即萃取」时处理。</small>
          </label>
          <label>处理模式
            <select
              value={draft.screening.use_default_model === false ? "rules" : "ai"}
              onChange={(e) => patch("screening", { use_default_model: e.target.value === "ai", model_uid: "" })}
            >
              <option value="ai">先 0-Token 规则降噪，再 AI 筛选与摘要（推荐）</option>
              <option value="rules">仅 0-Token 本地规则降噪（全程不调模型）</option>
            </select>
            <small>「信息采集」与「信息处理」各自独立的模型路由、思考开关和装箱边界统一在「模型池与路由」配置。</small>
          </label>
          <StageLimits kind="screening" stage={draft.screening} fields={saved.limit_fields?.screening}
            onChange={(fields) => patch("screening", fields)} />
          <div className="material-processing-actions">
            <button type="button" className="workspace-btn" disabled={processing || screening?.running || busy || dirty} onClick={() => { void processNow(); }}>
              {processing || screening?.running ? "AI 萃取中…" : "立即萃取"}
            </button>
            {dirty && <small>保存设置后可立即处理。</small>}
          </div>
          {screening?.running && <p className="workspace-note">AI 筛选与提炼进行中…</p>}
          {result && <p className="workspace-note" role="status">
            已处理 {result.processed ?? 0} 条 · 生成 {result.generated ?? 0} · 过滤 {result.filtered ?? 0} · 补齐短摘 {result.supplemented ?? 0} · 缺短摘 {result.missing_excerpt ?? 0} · 失败 {result.failed ?? 0}
          </p>}
          {result?.budget_exhausted && <p className="workspace-note" role="status">今日模型预算已用尽，线索保持待筛选；调整预算后可再次点击「立即萃取」重试。</p>}
          {result?.waiting_for_model && <p className="workspace-note" role="status">仍有线索需要可用的筛选模型生成标题和摘要。</p>}
          {retryAt && <p className="workspace-note">下次尝试 {discoveryDate(retryAt, saved.value.timezone)}</p>}
          {screening?.error && <p className="workspace-note">最近 AI 筛选与提炼失败 · {screening.error}</p>}
          {!screening?.running && !screening?.error && screening?.finished_at && (
            <p className="workspace-note">
              最近处理 {discoveryDate(screening.finished_at, saved.value.timezone)} · 已处理 {screening.result.processed ?? 0} 条
              {screening.result.interrupted ? " · 已中止" : ""}
            </p>
          )}
        </ScheduleStage>
      </div>

      {sleep && (
        <ScheduleStage title="每日睡梦" icon={<Moon size={19} aria-hidden="true" />} stage={sleep}
          description="复盘标签、伴读和收藏行为，给下一轮采集补充检索词。"
          onChange={(fields) => setDraft({ ...draft, sleep: { ...sleep, ...fields } })}
        >
          <div className="discovery-schedule-head">
            <label>每日开始时间
              <input type="time" required value={sleep.time}
                onChange={(event) => setDraft({ ...draft, sleep: { ...sleep, time: event.target.value } })} />
            </label>
          </div>
          {sleepRun?.running && <p className="workspace-note" role="status">正在复盘文章反馈…</p>}
          {sleepRun?.error && <p className="workspace-note">{sleepRun.day} · {sleepRun.error}</p>}
          {sleepRun?.status === "no_evidence" && <p className="workspace-note">{sleepRun.day} · 暂无可分析的新反馈 · 0 Token</p>}
          {sleepRun?.status === "reviewed" && <p className="workspace-note" role="status">
            {sleepRun.day} · 分析 {sleepRun.articles ?? 0} 篇 · 高价值 {sleepRun.high_value ?? sleepRun.high} · 一般价值 {sleepRun.medium_value ?? sleepRun.valuable} · 无价值 {sleepRun.no_value ?? sleepRun.low} · 待深挖 {sleepRun.deeper}
            {sleepRun.input_tokens != null && sleepRun.output_tokens != null
              ? ` · ${compactTokenCount(sleepRun.input_tokens + sleepRun.output_tokens)} Token` : " · 供应商用量待报"}
          </p>}
          {sleepRun?.searches.map((search) => <p className="workspace-note" key={search.id}>
            {search.query} · {search.status === "collected" || search.status === "already_collected"
              ? `采入 ${search.imported} 条 · ${search.useful} 条伴读 · ${search.high_value} 条伴读后入库`
              : search.status === "unavailable" ? "等待可用搜索来源"
                : search.status === "failed" ? "待重试"
                  : search.status === "inactive" ? "已停止" : "待采集"}
          </p>)}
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
        </ScheduleStage>
      )}

      <div className="discovery-route-summary">
        <div className="discovery-route-summary-items">
          <span>
            信息采集路由：<strong>{collectionRouteSummary}</strong>
          </span>
          <span>
            信息处理路由：<strong>{screeningRouteSummary}</strong>
          </span>
        </div>
        <button type="button" className="workspace-text" onClick={openModels}>
          调整模型路由与推理参数 →
        </button>
      </div>

      {error && (
        <div className="workspace-error" role="alert">
          {error} <button type="button" disabled={busy} onClick={() => setReload((value) => value + 1)}>重新加载</button>
        </div>
      )}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      <div className="discovery-schedule-footer">
        <div className="discovery-source-actions">
          <button type="button" className="workspace-btn" onClick={openPrompts}>编辑预处理口径</button>
        </div>
        <button type="submit" className="workspace-primary" disabled={busy || !dirty}>
          {busy ? "保存中…" : "保存发现设置"}
        </button>
      </div>
    </form>
  );
}

function ScheduleStage({ title, icon, stage, description, onChange, children }: {
  title: string;
  icon: ReactNode;
  stage: Pick<DiscoveryStage, "enabled">;
  description: string;
  onChange: (fields: Partial<DiscoveryStage>) => void;
  children: ReactNode;
}) {
  return (
    <section className="discovery-stage" aria-label={title}>
      <div className="discovery-stage-head">
        <div className="discovery-stage-title">{icon}<h4>{title}</h4></div>
        <label className="discovery-enable">
          <input type="checkbox" aria-label={`自动${title}`} checked={stage.enabled} onChange={(e) => onChange({ enabled: e.target.checked })} />
          {stage.enabled ? "已启用" : "已暂停"}
        </label>
      </div>
      <p className="workspace-note">{description}</p>
      {children}
    </section>
  );
}

function StageLimits({ kind, stage, fields, onChange }: {
  kind: "collection" | "screening";
  stage: DiscoveryStage;
  fields?: DiscoveryLimitField[];
  onChange: (fields: Partial<DiscoveryStage>) => void;
}) {
  if (!fields?.length) return null;
  return <details className="settings-search-details" onInvalid={(event) => { event.currentTarget.open = true; }}>
    <summary>高级运行参数</summary>
    <div className="workspace-form">
      <p className="workspace-note">{kind === "collection"
        ? "每轮按顺序采集。并发上限同时约束手动和自动采集。arXiv URL 显式指定的返回条数优先。"
        : "补摘前后的筛选与提炼共用每轮条数，发布噪声规则清理另计。"}</p>
      {fields.map(({ key, label, default: fallback, min, max }) => {
        const value = stage[key] ?? fallback;
        return <label key={key}>{label}
          <input type="number" required min={min} max={max} step={1} value={Number.isFinite(value) ? value : ""}
            onChange={(event) => onChange({ [key]: event.target.valueAsNumber })} />
          {key === "candidate_retention_limit" && <small>下一次采集只保留该来源最近的候选。智库文档使用独立存储。</small>}
        </label>;
      })}
    </div>
  </details>;
}
