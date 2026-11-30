import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { Filter, Radio } from "lucide-react";
import { api, message } from "./api";
import { DiscoveryConnections, DiscoveryPacks } from "./DiscoveryConnections";
import { DiscoverySourceSettings } from "./DiscoverySourceSettings";
import { discoveryDate } from "./discoveryDisplay";
import { modelChoiceLabel } from "./modelPool";
import { discoverySettingsTabs } from "./routes";
import type { DiscoverySettingsTab } from "./routes";
import type { DiscoveryLimitField, DiscoveryOverview, DiscoveryPolicy, DiscoveryProcessingResult, DiscoveryStage, ModelPoolEntry, ModelPoolResponse } from "./types";
import { Tabs } from "./ui";
import "./discovery.css";

export function DiscoverySettings({
  tab,
  onTabChange,
  domains,
  onChanged,
  openModels,
  openPrompts,
}: {
  tab: DiscoverySettingsTab;
  onTabChange: (tab: DiscoverySettingsTab) => void;
  domains: string[];
  onChanged: () => void;
  openModels: () => void;
  openPrompts: () => void;
}) {
  return (
    <>
      <Tabs id="discovery-settings" className="workspace-tabs-line discovery-settings-tabs" label="发现设置" active={tab} items={discoverySettingsTabs} onChange={onTabChange} />
      <div id="discovery-settings-panel" role="tabpanel" aria-labelledby={`discovery-settings-${tab}`}>
        {tab === "automation" && <DiscoverySchedule onChanged={onChanged} openModels={openModels} openPrompts={openPrompts} />}
        {tab === "sources" && <DiscoverySourceSettings domains={domains} onChanged={onChanged} />}
        {tab === "connections" && <DiscoveryConnections domains={domains} onChanged={onChanged} />}
        {tab === "packs" && <DiscoveryPacks domains={domains} onChanged={onChanged} />}
      </div>
    </>
  );
}

function DiscoverySchedule({ onChanged, openModels, openPrompts }: {
  onChanged: () => void;
  openModels: () => void;
  openPrompts: () => void;
}) {
  const [saved, setSaved] = useState<DiscoveryOverview | null>(null);
  const [draft, setDraft] = useState<DiscoveryPolicy | null>(null);
  const [models, setModels] = useState<ModelPoolEntry[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const [processing, setProcessing] = useState(false);
  const [runResult, setRunResult] = useState<DiscoveryProcessingResult | null>(null);
  const enabledModels = models.filter((model) => model.enabled);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setError("");
    void Promise.all([
      api<DiscoveryOverview>("/settings/discovery", { signal }),
      api<ModelPoolResponse>("/models/pool", { signal }),
    ]).then(([settings, pool]) => {
      if (signal.aborted) return;
      setSaved(settings);
      setDraft(settings.value);
      setModels(pool.models);
    }).catch((e) => { if (!signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, [reload]);

  useEffect(() => {
    if (!saved?.jobs.screening?.running && !processing) return;
    const controller = new AbortController();
    let loading = false;
    const timer = window.setInterval(() => {
      if (loading) return;
      loading = true;
      void api<DiscoveryOverview>("/settings/discovery", { signal: controller.signal })
        .then((next) => {
          if (controller.signal.aborted) return;
          setSaved((current) => current && { ...current, jobs: next.jobs, last_collection: next.last_collection });
        })
        .catch(() => undefined)
        .finally(() => { loading = false; });
    }, 6000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [saved?.jobs.screening?.running, processing]);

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
      setSaved((current) => current && { ...current, jobs: next.jobs, last_collection: next.last_collection });
      onChanged();
    } catch (e) {
      setError(message(e));
    } finally {
      setProcessing(false);
    }
  };

  const recommendation = saved.jobs.recommend;
  const screening = saved.jobs.screening;
  const result = screening?.result || (runResult?.started ? runResult : undefined);
  const retryAt = screening?.retry_at || runResult?.retry_at;
  return (
    <form className="workspace-form discovery-schedule" onSubmit={save}>
      <div className="discovery-schedule-head">
        <div>
          <h3>采集与预处理</h3>
          <p className="workspace-note">先采集公开标题与短摘，再筛选并编制逐条情报。</p>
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
          description="从已启用的知识源获取公开更新。"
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
          <PhaseModel label="采集模型" emptyLabel="仅使用采集协议" value={draft.collection.model_uid}
            models={enabledModels} onChange={(model_uid) => patch("collection", { model_uid })}
            help={!draft.collection.model_uid
              ? "手动 AI 推荐可使用工作区默认模型。"
              : draft.collection.time
                ? "到点自动寻找新来源，建议保存在「知识源」等待确认。"
                : "用于手动 AI 推荐。启用每日定时后，也会自动寻找新来源。"} />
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
          title="情报预处理" icon={<Filter size={19} aria-hidden="true" />} stage={draft.screening}
          description="按排除词去噪，根据来源短摘编制情报。"
          onChange={(fields) => patch("screening", fields)}
        >
          <label>每日处理时间
            <input type="time" required value={draft.screening.time} onChange={(e) => patch("screening", { time: e.target.value })} />
            <small>处理开始时已入库的待预处理线索。</small>
          </label>
          <PhaseModel label="预处理模型" emptyLabel="继承工作区默认模型" rulesMode value={draft.screening.model_uid || (draft.screening.use_default_model === false ? "@rules" : "")}
            models={enabledModels} onChange={(value) => patch("screening", value === "@rules"
              ? { model_uid: "", use_default_model: false }
              : { model_uid: value, use_default_model: true })}
            help="按输出语言生成标题和摘要，并基于来源短摘判断领域相关性。" />
          <StageLimits kind="screening" stage={draft.screening} fields={saved.limit_fields?.screening}
            onChange={(fields) => patch("screening", fields)} />
          <div className="material-processing-actions">
            <button type="button" className="workspace-btn" disabled={processing || screening?.running || busy || dirty} onClick={() => { void processNow(); }}>
              {processing || screening?.running ? "正在整理情报…" : "现在处理"}
            </button>
            {dirty && <small>保存设置后可立即处理。</small>}
          </div>
          {screening?.running && <p className="workspace-note">正在编制情报…</p>}
          {result && <p className="workspace-note" role="status">
            已处理 {result.processed ?? 0} 条 · 生成 {result.generated ?? 0} · 过滤 {result.filtered ?? 0} · 补齐短摘 {result.supplemented ?? 0} · 缺短摘 {result.missing_excerpt ?? 0} · 失败 {result.failed ?? 0}
          </p>}
          {result?.budget_exhausted && <p className="workspace-note" role="status">今日模型预算已用尽，线索保持待处理；调整预算后可立即重试，也会自动检查剩余额度。</p>}
          {result?.waiting_for_model && <p className="workspace-note" role="status">仍有线索需要可用的预处理模型生成标题和摘要。</p>}
          {retryAt && <p className="workspace-note">下次尝试 {discoveryDate(retryAt, saved.value.timezone)}</p>}
          {screening?.error && <p className="workspace-note">最近预处理失败 · {screening.error}</p>}
          {!screening?.running && !screening?.error && screening?.finished_at && (
            <p className="workspace-note">
              最近处理 {discoveryDate(screening.finished_at, saved.value.timezone)} · 已处理 {screening.result.processed ?? 0} 条
              {screening.result.interrupted ? " · 已中止" : ""}
            </p>
          )}
        </ScheduleStage>
      </div>

      {error && (
        <div className="workspace-error" role="alert">
          {error} <button type="button" disabled={busy} onClick={() => setReload((value) => value + 1)}>重新加载</button>
        </div>
      )}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      <div className="discovery-schedule-footer">
        <div className="discovery-source-actions">
          <button type="button" className="workspace-btn" onClick={openModels}>管理模型</button>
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
  stage: DiscoveryStage;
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

function PhaseModel({ label, value, emptyLabel, help, models, onChange, rulesMode = false }: {
  label: string;
  value: string;
  emptyLabel: string;
  help: string;
  models: ModelPoolEntry[];
  onChange: (uid: string) => void;
  rulesMode?: boolean;
}) {
  const missing = Boolean(value) && value !== "@rules" && !models.some((model) => model.uid === value);
  return (
    <label>{label}
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{emptyLabel}</option>
        {rulesMode && <option value="@rules">仅使用本地规则</option>}
        {missing && <option value={value} disabled>{value}（已停用或移除）</option>}
        {models.map((model) => (
          <option key={model.uid} value={model.uid} disabled={!model.api_key_configured}>
            {modelChoiceLabel(model, models)}{model.api_key_configured ? "" : "（缺少密钥）"}
          </option>
        ))}
      </select>
      <small>{missing ? "请重新选择阶段模型。" : help}</small>
    </label>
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
        : "补摘前后的预处理共用每轮条数，发布噪声规则清理另计。"}</p>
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
