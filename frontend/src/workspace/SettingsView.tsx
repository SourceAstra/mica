import { useAsyncAction } from "./useAsyncAction";
import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ArrowLeft } from "lucide-react";
import { api, date, message } from "./api";
import type { Persona } from "./Onboarding";

type NotebookLMStep = {
  id: "install_cli" | "install_browser" | "login";
  title: string;
  cmd: string;
  done: boolean;
  note: string;
};

type NotebookLMConnection = {
  status: "ok" | "cli_missing" | "cli_incompatible" | "not_logged_in" | "timeout" | "error";
  cli_found: boolean;
  cli_path: string;
  cli_version: string;
  browser_ready: boolean;
  browser_hint: string;
  logged_in: boolean;
  account: string;
  cookie_expires_at: string;
  auth_source: string;
  profile: string;
  hint: string;
  system_browser?: string;
  can_auto_install?: boolean;
  can_install_browser?: boolean;
  can_launch_login?: boolean;
  steps: NotebookLMStep[];
};
import { ChannelsSettings } from "../channels/ChannelsSettings";
import { CleanupPanel } from "./CleanupPanel";
import { AboutSettings } from "./AboutSettings";
import { DiscoverySettings } from "./DiscoverySettings";
import { PushPolicySettings } from "../channels/PushPolicySettings";
import { RemoteOpsSettings } from "../channels/RemoteOpsSettings";
import { DomainPolicySettings, type DomainPolicySection } from "./DomainPolicySettings";
import { ModelSettings } from "./ModelSettings";
import { OutputLanguageSettings } from "./OutputLanguageSettings";
import { CUSTOM_PPT_SKILL, filterPptSkillsByEngine, sortPptSkills } from "./StudioPptPreview";
import type { PptEngine, PptSkillMeta } from "./StudioPptPreview";
import {
  applyTextScalePct,
  loadTextScalePct,
  TEXT_SCALE_DEFAULT,
  TEXT_SCALE_PRESETS,
} from "./textScale";
import { dataSettingsTabs, preferenceSettingsTabs, settingsTabs } from "./routes";
import { SettingsNavigation } from "./SettingsLayout";
import type { DataSettingsTab, DiscoverySettingsTab, ModelSettingsTab, PreferenceSettingsTab, SettingsSubtab, SettingsTab } from "./routes";
import type { DiscoveryOverview, DiscoveryQuerySuggestion } from "./types";
import { Empty, StatusPill, Tabs, WorkspacePageHeader } from "./ui";
import "./pages.css";
import { PipelineReport } from "./PipelineReport";
import "./settings.css";

const studioTabs = [
  { id: "ppt", label: "演讲 PPT" },
  { id: "wechat", label: "微信公众号" },
  { id: "profile", label: "创作画像" },
  { id: "pipeline", label: "自动流水线" },
] as const;

const deliveryTabs = [
  { id: "im", label: "即时通信" },
  { id: "push", label: "主动推送" },
  { id: "ops", label: "远程运维" },
] as const;

const autonomyOptions = [
  { id: "auto_default", title: "默认自动演进", description: "根据采集与使用情况应用允许自动处理的配置变更。" },
  { id: "manual_strict", title: "严格手动", description: "由你确认配置变更。" },
] as const;

type McpTool = { name: string; description: string; inputSchema: { required?: string[] } };

const EMPTY_WX_CFG = { app_id: "", author: "", default_thumb_media_id: "" };


function TimezoneSettings({ onChanged }: { onChanged: () => void }) {
  const [saved, setSaved] = useState<DiscoveryOverview | null>(null);
  const [timezone, setTimezone] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    void api<DiscoveryOverview>("/settings/discovery", { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        setSaved(data);
        setTimezone(data.value.timezone);
      })
      .catch((e) => { if (!controller.signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, []);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    const tz = timezone.trim();
    if (!saved || !tz || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await api<DiscoveryOverview>("/settings/discovery", {
        method: "PUT",
        body: JSON.stringify({ ...saved.value, timezone: tz, revision_id: saved.revision_id }),
      });
      setSaved(next);
      setTimezone(next.value.timezone);
      setNotice("时区已保存。");
      onChanged();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  if (!saved) {
    return (
      <section className="settings-panel">
        <h2>时区</h2>
        {error ? (
          error.includes("人物画像")
            ? <p className="workspace-note">完成初始化并启用人物画像后，可在此调整工作区时区。</p>
            : <p className="workspace-error" role="alert">{error}</p>
        ) : (
          <p role="status">正在读取时区设置…</p>
        )}
      </section>
    );
  }

  const dirty = saved.value.timezone !== timezone.trim();
  return (
    <form className="settings-panel workspace-form" onSubmit={save}>
      <h2>时区</h2>
      <p className="workspace-note">用于每日定时采集、信号时间显示与后台任务调度。</p>
      <div className="workspace-two">
        <label>工作区时区
          <input
            required
            list="workspace-timezones"
            value={timezone}
            onChange={(e) => setTimezone(e.target.value)}
          />
          <datalist id="workspace-timezones">
            <option value="Asia/Shanghai" />
            <option value="Asia/Tokyo" />
            <option value="UTC" />
            <option value="America/Los_Angeles" />
            <option value="America/New_York" />
            <option value="Europe/London" />
          </datalist>
        </label>
      </div>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      <div className="workspace-actions">
        <button className="workspace-primary" disabled={busy || !dirty}>{busy ? "保存中…" : "保存时区"}</button>
      </div>
    </form>
  );
}

export function SettingsView({
  tab,
  discoveryTab,
  modelTab,
  preferenceTab,
  dataTab,
  modelApp,
  sourceId,
  settingsVersion,
  onTabChange,
  backHref,
  domains,
  profileDomains,
  persona,
  onChanged,
  openProfile,
  openTaste,
}: {
  tab: SettingsTab;
  discoveryTab: DiscoverySettingsTab;
  modelTab: ModelSettingsTab;
  preferenceTab: PreferenceSettingsTab;
  dataTab: DataSettingsTab;
  modelApp?: string;
  sourceId?: string;
  settingsVersion: number;
  onTabChange: (tab: SettingsTab, subtab?: SettingsSubtab, app?: string) => void;
  backHref?: string;
  domains: string[];
  profileDomains: string[];
  persona: Persona;
  onChanged: () => void;
  openProfile?: (suggestion?: DiscoveryQuerySuggestion) => void;
  openTaste?: () => void;
}) {
  const [studioTab, setStudioTab] = useState<(typeof studioTabs)[number]["id"]>("ppt");
  const [promptsTab, setPromptsTab] = useState<DomainPolicySection>("keywords");
  const [deliveryTab, setDeliveryTab] = useState<(typeof deliveryTabs)[number]["id"]>("im");
  const [error, setError] = useState("");
  const actions = useAsyncAction(setError);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadedOtherTabs, setLoadedOtherTabs] = useState(false);

  // 自治与隐私控制
  const [autonomyMode, setAutonomyMode] = useState<"auto_default" | "manual_strict">(
    "auto_default",
  );
  const [forbidLocalExternal, setForbidLocalExternal] = useState(false);
  const [autoLogs, setAutoLogs] = useState<
    { id: string; summary: string; undone: boolean; created_at: string }[]
  >([]);

  // MCP
  const [mcpTools, setMcpTools] = useState<McpTool[]>([]);
  const [mcpQuery, setMcpQuery] = useState("verify_statement");
  const [mcpArgs, setMcpArgs] = useState<Record<string, string>>({});
  const [mcpResult, setMcpResult] = useState("");
  useEffect(() => {
    if (tab !== "mcp") return;
    const controller = new AbortController();
    void api<{ tools: McpTool[] }>("/mcp/tools", { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setMcpTools(data.tools); })
      .catch((e) => { if (!controller.signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, [tab]);
  const [textScalePct, setTextScalePct] = useState<number>(() => loadTextScalePct());
  const updateTextScale = (pct: number) => {
    setTextScalePct(applyTextScalePct(pct));
  };

  // 存储与 GC
  const [storage, setStorage] = useState<{
    object_count: number;
    orphan_count: number;
    physical_bytes: number;
    reclaimable_bytes: number;
    total_mb: number;
    soft_limit_mb: number;
    hard_limit_mb: number;
    quota_status: string;
  } | null>(null);
  const [gcPlan, setGcPlan] = useState<{
    id: string;
    candidate_count: number;
    reclaim_bytes: number;
    note: string;
  } | null>(null);
  const [backups, setBackups] = useState<{ name: string; size_bytes: number }[]>([]);
  // 创作台专属设置：演讲 PPT（NotebookLM / 内置原生 PPTX 双引擎）与微信公众号
  const [pptCfg, setPptCfg] = useState<{
    enabled: boolean;
    engine: PptEngine;
    format: string;
    style: string;
    skill_name: string;
    prompt: string;
    auto_delete_notebook: boolean;
    cli_path: string;
  }>({
    enabled: false,
    engine: "notebooklm",
    format: "pptx",
    style: "detailed",
    skill_name: "default_deck",
    prompt: "",
    auto_delete_notebook: true,
    cli_path: "",
  });
  const [pptSkills, setPptSkills] = useState<PptSkillMeta[]>([]);
  const [creatorProfile, setCreatorProfile] = useState<{ enabled: boolean; identity: string; voice: string; daily_ideas: { max_items: number } } | null>(null);
  const [pptCliOk, setPptCliOk] = useState(false);
  const [nativeModelOk, setNativeModelOk] = useState(false);
  const [libreofficeOk, setLibreofficeOk] = useState(true);
  // NotebookLM 连接状态（独立于 loadAll，避免 CLI 检测拖慢整页）
  const [nbConn, setNbConn] = useState<NotebookLMConnection | null>(null);
  const [nbChecking, setNbChecking] = useState(false);
  const [nbActing, setNbActing] = useState<"" | "cli" | "browser" | "all" | "login">("");
  const checkNotebookLM = () => {
    setNbChecking(true);
    api<NotebookLMConnection>("/settings/notebooklm/connection", { timeoutMs: 90000 })
      .then(setNbConn)
      .catch((e) => setNbConn({ status: "error", cli_found: false, cli_path: "", cli_version: "", browser_ready: false, browser_hint: "", logged_in: false, account: "", cookie_expires_at: "", auth_source: "", profile: "", hint: message(e), steps: [] }))
      .finally(() => setNbChecking(false));
  };
  const runNotebookLMSetup = async (mode: "cli" | "browser" | "all" | "login") => {
    setNbActing(mode);
    setError("");
    try {
      const path = mode === "login" ? "/settings/notebooklm/login" : "/settings/notebooklm/install";
      const payload = mode === "login" ? { browser_ready: Boolean(nbConn?.browser_ready) } : { step: mode };
      const res = await api<{ message: string }>(path, { method: "POST", body: JSON.stringify(payload), timeoutMs: mode === "login" ? 30000 : 360000 });
      setNotice(res.message);
      if (mode !== "login") checkNotebookLM();
    } catch (e) {
      setError(message(e));
    } finally {
      setNbActing("");
    }
  };
  const [studioBusy, setStudioBusy] = useState(false);
  const [backupBusy, setBackupBusy] = useState(false);
  const [storageBusy, setStorageBusy] = useState(false);
  const [wxCfg, setWxCfg] = useState<(typeof EMPTY_WX_CFG & { secret_configured?: boolean }) | null>(null);
  const [wxSecretInput, setWxSecretInput] = useState("");
  const loadAll = () => {
    setError("");
    Promise.all([
      api<{ value: { mode: "auto_default" | "manual_strict"; forbid_local_external?: boolean } }>("/autonomy"),
      api<{ logs: typeof autoLogs }>("/autonomy/logs"),
      api<NonNullable<typeof storage>>("/storage/usage"),
      api<{ ppt: typeof pptCfg; ppt_cli_available: boolean; native_model_available?: boolean; libreoffice_available?: boolean }>("/settings/studio-channels").catch(() => null),
      api<{ slots?: { ppt?: PptSkillMeta[] } }>("/skills?slot=ppt").catch(() => null),
      api<NonNullable<typeof wxCfg>>("/settings/wechat").catch(() => null),
      api<{ profile: NonNullable<typeof creatorProfile> }>("/creator/profile").catch(() => null),
      api<{ backups: typeof backups }>("/storage/backups"),
    ])
      .then(([au, al, st, sc, psk, wx, cpr, bk]) => {
        setAutonomyMode(au.value.mode);
        setForbidLocalExternal(Boolean(au.value.forbid_local_external));
        setAutoLogs(al.logs);
        setStorage(st);
        setBackups(bk.backups);
        if (sc) {
          setPptCfg({
            ...sc.ppt,
            engine: (sc.ppt.engine === "native" ? "native" : "notebooklm"),
            skill_name: sc.ppt.skill_name || "default_deck",
          });
          setPptCliOk(Boolean(sc.ppt_cli_available));
          setNativeModelOk(Boolean(sc.native_model_available));
          setLibreofficeOk(sc.libreoffice_available ?? true);
        }
        if (psk?.slots?.ppt) setPptSkills(sortPptSkills(psk.slots.ppt));
        if (wx) setWxCfg(wx);
        if (cpr) setCreatorProfile(cpr.profile);
      })
      .catch((e) => setError(message(e)));
  };

  useEffect(() => {
    if (tab !== "models" && tab !== "discovery" && tab !== "routes" && !loadedOtherTabs) {
      setLoadedOtherTabs(true);
      loadAll();
    }
  }, [tab, loadedOtherTabs]);

  // 进入「偏好与创作 → 创作台 → 演讲 PPT」且选用 NotebookLM 引擎时检测连接
  useEffect(() => {
    if (tab === "preferences" && preferenceTab === "studio" && studioTab === "ppt" && pptCfg.engine !== "native" && nbConn === null && !nbChecking) checkNotebookLM();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, preferenceTab, studioTab, pptCfg.engine]);

  const selectTab = (section: SettingsTab, subtab?: SettingsSubtab, app?: string) => {
    setError("");
    setNotice("");
    onTabChange(section, subtab, app);
  };
  const mcpTool = mcpTools.find((tool) => tool.name === mcpQuery) ?? mcpTools[0];
  const runMcp = async (event: FormEvent) => {
    event.preventDefault();
    const args = Object.fromEntries((mcpTool?.inputSchema.required ?? []).map((name) => [name, (mcpArgs[name] ?? "").trim()]));
    if (!mcpTool || Object.values(args).some((value) => !value)) return;
    setBusy(true);
    setError("");
    setMcpResult("");
    try {
      const response = await api("/mcp", {
        method: "POST",
        body: JSON.stringify({
          jsonrpc: "2.0", id: 1, method: "tools/call",
          params: { name: mcpTool.name, arguments: args },
        }),
      });
      setMcpResult(JSON.stringify(response, null, 2));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const saveAutonomy = async (mode: typeof autonomyMode, forbid = forbidLocalExternal) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api("/autonomy", { method: "PUT", body: JSON.stringify({ mode, forbid_local_external: forbid }) });
      setAutonomyMode(mode);
      setForbidLocalExternal(forbid);
      setNotice("全局自治与隐私边界配置已保存。");
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="workspace-settings-page">
      <WorkspacePageHeader
        title="设置"
        context={settingsTabs.find((entry) => entry.id === tab)?.label}
        actions={backHref && <a className="workspace-btn" href={backHref}><ArrowLeft size={16} aria-hidden="true" /> 返回文稿</a>}
      />

      <div className="settings-layout">
      <SettingsNavigation active={tab} onChange={selectTab} />
      <div className="settings-content">
      {tab !== "discovery" && tab !== "models" && tab !== "routes" && error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {tab !== "discovery" && tab !== "models" && tab !== "routes" && notice && (
        <p className="workspace-banner" role="status">
          {notice}
        </p>
      )}

        <DiscoverySettings
          active={tab === "discovery"}
          tab={discoveryTab}
          sourceId={sourceId}
          settingsVersion={settingsVersion}
          onTabChange={(value) => selectTab("discovery", value)}
          domains={domains}
          onChanged={onChanged}
          openPrompts={() => {
            setPromptsTab("collect");
            selectTab("preferences", "prompts");
          }}
          openProfile={openProfile}
          openTaste={openTaste}
          persona={persona}
        />
      {tab === "preferences" && (
        <div className="workspace-stack">
          <Tabs
            id="preferences-settings"
            className="workspace-tabs-line settings-section-tabs"
            active={preferenceTab}
            items={preferenceSettingsTabs}
            onChange={(value) => selectTab("preferences", value)}
            label="偏好与创作分区"
          />
          {preferenceTab === "general" && (
            <div className="workspace-stack">
              <section className="settings-panel">
                <div className="settings-head">
                  <div>
                    <h2>界面显示 · 文字放大比例</h2>
                    <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                      默认 100% 已按新闻资讯阅读尺度优化；点选下方比例即时全局生效，仅保存在本机浏览器。
                    </p>
                  </div>
                </div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 12 }}>
                  {TEXT_SCALE_PRESETS.map((pct) => (
                    <button
                      key={pct}
                      type="button"
                      className={`v5-chip v5-tabular${textScalePct === pct ? " active" : ""}`}
                      onClick={() => updateTextScale(pct)}
                    >
                      {pct}%{pct === TEXT_SCALE_DEFAULT ? "（默认）" : ""}
                    </button>
                  ))}
                </div>
              </section>
              <OutputLanguageSettings
                onChanged={onChanged}
                openModels={() => selectTab("models", "pool")}
              />
              <TimezoneSettings onChanged={onChanged} />
            </div>
          )}
          {preferenceTab === "studio" && (
            <div className="workspace-stack">
              <Tabs
                className="workspace-tabs-line settings-section-tabs"
                active={studioTab}
                items={studioTabs}
                onChange={setStudioTab}
                label="创作台设置分区"
              />
              {studioTab === "pipeline" && <PipelineReport />}
              {studioTab === "ppt" && (
          <section className="settings-panel workspace-form" aria-label="演讲 PPT">
            <div className="workspace-toolbar">
              <div className="workspace-fill">
                <h2 style={{ margin: 0 }}>演讲 PPT</h2>
                <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                  支持 NotebookLM（视觉信息图）与内置大模型（全页原生可编辑 PPTX）双引擎，按需一键把定稿正文转为演讲 PPT。
                </p>
              </div>
              {pptCfg.engine === "native" ? (
                <StatusPill tone={nativeModelOk ? "ok" : "warn"}>
                  {nativeModelOk ? "内置模型就绪" : "未配置对话模型"}
                </StatusPill>
              ) : (
                <StatusPill tone={nbConn ? (nbConn.status === "ok" ? "ok" : "warn") : (pptCliOk ? "ok" : "warn")}>
                  {nbConn
                    ? ({ ok: "已连接", cli_missing: "未安装 CLI", cli_incompatible: "CLI 版本不兼容", not_logged_in: "未登录", timeout: "检测超时", error: "检测失败" } as Record<string, string>)[nbConn.status]
                    : pptCliOk ? "CLI 就绪" : "未安装 notebooklm"}
                </StatusPill>
              )}
            </div>

            {pptCfg.engine === "native" ? (
              <div className="workspace-card v5-nbconn" style={{ padding: "10px 12px" }}>
                <strong style={{ fontSize: 12.5, display: "block", marginBottom: 4 }}>内置大模型原生 PPTX 引擎</strong>
                <p className="workspace-note" style={{ margin: 0 }}>
                  直接调用「设置 → 模型」中已启用的对话模型规划大纲，并通过本地原生渲染器生成可双击编辑的文本、卡片与表格；支持使用本地/私有模型做到数据零出境，当前开放第一梯队 4 套精准排版风格（含盛科企业官方底版）。
                </p>
              </div>
            ) : (
            /* 连接状态卡：CLI 安装 / Google 登录 / 账号 / Cookie 有效期 */
            <div className="workspace-card v5-nbconn" style={{ padding: "10px 12px" }}>
              <div className="workspace-toolbar" style={{ marginBottom: 6 }}>
                <strong style={{ fontSize: 12.5 }}>
                  {nbConn?.status === "ok" ? "连接状态" : "首次使用：三步接入"}
                </strong>
                <button
                  type="button"
                  className="workspace-btn"
                  disabled={nbChecking}
                  onClick={checkNotebookLM}
                  style={{ marginLeft: "auto", padding: "3px 10px", fontSize: 12.5 }}
                >
                  {nbChecking ? "检测中…" : nbConn?.status === "ok" ? "重新检测" : "我已完成，重新检测"}
                </button>
              </div>

              {nbChecking && !nbConn ? (
                <p className="workspace-note" style={{ margin: 0 }}>正在检测 NotebookLM CLI 与登录状态…</p>
              ) : nbConn?.status === "ok" ? (
                /* 已就绪：紧凑状态 */
                <dl className="v5-nbconn-grid">
                  <dt>CLI</dt>
                  <dd>已安装 <code>{nbConn.cli_path}</code>{nbConn.cli_version ? ` · ${nbConn.cli_version}` : ""}</dd>
                  <dt>Google 登录</dt>
                  <dd>✓ 已登录{nbConn.account ? <> · <strong>{nbConn.account}</strong></> : null}</dd>
                  {nbConn.cookie_expires_at && (
                    <>
                      <dt>凭据有效期</dt>
                      <dd>{nbConn.cookie_expires_at.slice(0, 10)}（自动刷新）</dd>
                    </>
                  )}
                  {nbConn.auth_source && (
                    <>
                      <dt>凭据来源</dt>
                      <dd><code>{nbConn.auth_source}</code></dd>
                    </>
                  )}
                </dl>
              ) : nbConn ? (
                /* 未就绪：三步向导 */
                <>
                  <p className="workspace-note v5-nbconn-lead">
                    Mica 通过本机的 NotebookLM 命令行生成 PPT，不走 API Key。首次使用需在<b>终端</b>完成以下三步（约 3 分钟），之后永久免登录。
                  </p>
                  <ol className="v5-nbconn-steps">
                    {nbConn.steps.map((st, i) => {
                      const num = i + 1;
                      const isCurrent = !st.done && nbConn.steps.slice(0, i).every((x) => x.done);
                      return (
                        <li key={st.id} className={`v5-nbconn-step${st.done ? " done" : ""}${isCurrent ? " current" : ""}`}>
                          <span className="v5-nbconn-stepmark" aria-hidden="true">{st.done ? "✓" : num}</span>
                          <div className="v5-nbconn-stepbody">
                            <strong>{st.title}</strong>
                            {!st.done && (
                              <div className="v5-nbconn-cmd">
                                <code>{st.cmd}</code>
                                <button
                                  type="button"
                                  className="workspace-btn"
                                  title="复制命令"
                                  onClick={() => void navigator.clipboard?.writeText(st.cmd).then(() => setNotice(`已复制：${st.cmd}`)).catch(() => setNotice("复制失败，请手动选中复制"))}
                                >
                                  复制
                                </button>
                                {(st.id === "install_cli" ? nbConn.can_auto_install : st.id === "install_browser" && nbConn.can_install_browser) && (
                                  <button type="button" className="workspace-primary" style={{ flex: "none", minHeight: 30, padding: "3px 10px", fontSize: 12.5 }} disabled={Boolean(nbActing)} onClick={() => void runNotebookLMSetup(st.id === "install_cli" ? "cli" : "browser")}>
                                    {nbActing === (st.id === "install_cli" ? "cli" : "browser") ? "安装中…" : "一键安装"}
                                  </button>
                                )}
                                {st.id === "login" && nbConn.cli_found && nbConn.can_launch_login && (
                                  <button type="button" className="workspace-primary" style={{ flex: "none", minHeight: 30, padding: "3px 10px", fontSize: 12.5 }} disabled={Boolean(nbActing)} onClick={() => void runNotebookLMSetup("login")}>
                                    {nbActing === "login" ? "正在打开…" : "打开浏览器登录"}
                                  </button>
                                )}
                              </div>
                            )}
                            <span className="workspace-note">{st.note}</span>
                            {!st.done && st.id === "install_browser" && nbConn.browser_hint && (
                              <span className="v5-nbconn-warn">{nbConn.browser_hint}</span>
                            )}
                          </div>
                        </li>
                      );
                    })}
                  </ol>
                  {nbConn.hint && <p className="v5-nbconn-hint">{nbConn.hint}</p>}
                  <details className="v5-nbconn-help">
                    <summary>前置条件 & 常见问题</summary>
                    <ul>
                      <li><b>需要</b>：Python 3.10+、一个 Google 账号、能访问 Google 的网络环境。</li>
                      <li>第 ③ 步会弹出浏览器窗口，默认等待 5 分钟；登录成功后窗口会自动关闭并保存凭据到 <code>~/.notebooklm/</code>，之后自动刷新。</li>
                      <li>已有 Chrome / Edge 的机器可跳过第 ② 步，登录时用 <code>notebooklm login --browser chrome</code>。</li>
                      <li>公司 SSO 要求 Edge 的用 <code>--browser msedge</code>；想换账号用 <code>notebooklm login --fresh</code>。</li>
                      <li>Mica 通过 <code>notebooklm-py</code> 调用 NotebookLM。CLI 版本不兼容时，可按向导显示的版本范围升级。</li>
                      <li>不想用可关闭下方「启用生成演讲 PPT」，不影响其他功能。</li>
                    </ul>
                  </details>
                </>
              ) : null}
              {nbConn?.status === "ok" && (
                <details className="v5-nbconn-help">
                  <summary>它是怎么连接的？</summary>
                  <ul>
                    <li>Mica 通过本机的 <code>notebooklm</code> 命令行调用 NotebookLM，凭据是 Google 浏览器登录态（<code>~/.notebooklm/</code>），自动刷新。</li>
                    <li>生成流程：临时创建笔记本 → 把定稿正文作为源 → 生成幻灯片 → 下载 PPTX/PDF 到本篇配图目录 → 删除临时笔记本（可选）。</li>
                    <li>换账号：<code>notebooklm login --fresh</code>；退出：<code>notebooklm auth logout</code>。</li>
                  </ul>
                </details>
              )}
            </div>
            )}

            <label className="workspace-inlinecheck">
              <input
                type="checkbox"
                checked={pptCfg.enabled}
                onChange={(e) => setPptCfg((c) => ({ ...c, enabled: e.target.checked }))}
              />
              启用「生成演讲 PPT」入口
            </label>
            <label>
              生成引擎
              <select
                value={pptCfg.engine || "notebooklm"}
                onChange={(e) => {
                  const nextEngine = e.target.value as PptEngine;
                  const nextSupported = filterPptSkillsByEngine(pptSkills, nextEngine);
                  setPptCfg((c) => {
                    const keep =
                      c.skill_name === CUSTOM_PPT_SKILL ||
                      nextSupported.length === 0 ||
                      nextSupported.some((s) => s.name === c.skill_name);
                    return {
                      ...c,
                      engine: nextEngine,
                      skill_name: keep ? c.skill_name : (nextSupported[0]?.name || "default_deck"),
                    };
                  });
                }}
              >
                <option value="notebooklm">NotebookLM（视觉信息图版 · 全部风格）</option>
                <option value="native">内置大模型（原生可编辑 PPTX · 第一梯队风格）</option>
              </select>
            </label>
            <div className="workspace-two">
              <label>
                输出格式
                <select value={pptCfg.format} onChange={(e) => setPptCfg((c) => ({ ...c, format: e.target.value }))}>
                  <option value="pptx">PPTX（可编辑）</option>
                  <option value="pdf">PDF</option>
                </select>
              </label>
              <label>
                讲稿风格
                <select value={pptCfg.style} onChange={(e) => setPptCfg((c) => ({ ...c, style: e.target.value }))}>
                  <option value="detailed">详版讲义</option>
                  <option value="presenter">演讲者版</option>
                </select>
              </label>
            </div>
            <label>
              视觉风格模板
              {(() => {
                const engineSkills = filterPptSkillsByEngine(pptSkills, pptCfg.engine || "notebooklm");
                const isCustom = pptCfg.skill_name === CUSTOM_PPT_SKILL;
                const selectedSkillMeta = isCustom
                  ? null
                  : (engineSkills.find((s) => s.name === (pptCfg.skill_name || "default_deck")) ?? engineSkills[0]);
                const selectVal = isCustom
                  ? CUSTOM_PPT_SKILL
                  : (selectedSkillMeta?.name || pptCfg.skill_name || "default_deck");
                return (
                  <>
                    <select
                      value={selectVal}
                      onChange={(e) => setPptCfg((c) => ({ ...c, skill_name: e.target.value }))}
                    >
                      {engineSkills.length > 0 ? (
                        engineSkills.map((s) => (
                          <option key={s.name} value={s.name}>{s.title}</option>
                        ))
                      ) : (
                        <option value="default_deck">默认演讲 PPT 提示词</option>
                      )}
                      <option value={CUSTOM_PPT_SKILL}>自定义提示词（手动编写）</option>
                    </select>
                    <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                      {isCustom
                        ? "独立自定义模式：完全由下方输入的提示词控制 PPT 结构与视觉风格，不套用任何预设模板。"
                        : (selectedSkillMeta?.description || "")}
                    </p>
                  </>
                );
              })()}
            </label>
            {pptCfg.skill_name === CUSTOM_PPT_SKILL && (
              <label>
                自定义提示词
                <textarea
                  rows={4}
                  value={pptCfg.prompt}
                  onChange={(e) => setPptCfg((c) => ({ ...c, prompt: e.target.value }))}
                  placeholder="例如：面向芯片工程师的技术分享版式；每页一个核心结论+数据支撑；全简体中文输出；控制在 12 页以内"
                />
              </label>
            )}
            {pptCfg.engine !== "native" && (
              <label>
                notebooklm CLI 路径（可选，留空自动探测本机与独立工具环境）
                <input value={pptCfg.cli_path} onChange={(e) => setPptCfg((c) => ({ ...c, cli_path: e.target.value }))} placeholder="例如 ~/.notebooklm-venv/bin/notebooklm 或 notebooklm.exe 路径" />
              </label>
            )}
            {pptCfg.format === "pptx" && !libreofficeOk && (
              <p className="workspace-note" style={{ margin: 0, color: "#9a6700" }}>
                提示：未检测到 LibreOffice（soffice），PPTX 可正常生成与下载，但无法在工坊内直接预览幻灯片缩略图；安装 LibreOffice 或切换 PDF 格式即可预览。
              </p>
            )}
            {pptCfg.engine !== "native" && (
              <label className="workspace-inlinecheck">
                <input
                  type="checkbox"
                  checked={pptCfg.auto_delete_notebook}
                  onChange={(e) => setPptCfg((c) => ({ ...c, auto_delete_notebook: e.target.checked }))}
                />
                生成完成后自动清理 NotebookLM 临时笔记本
              </label>
            )}
            <div className="workspace-actions">
              <button
                type="button"
                className="workspace-primary"
                disabled={studioBusy}
                onClick={async () => {
                  setStudioBusy(true);
                  setError("");
                  try {
                    const saved = await api<{
                      ppt: typeof pptCfg;
                      ppt_cli_available?: boolean;
                      native_model_available?: boolean;
                      ppt_cli_error?: string;
                      libreoffice_available?: boolean;
                    }>("/settings/studio-channels", {
                      method: "PUT",
                      body: JSON.stringify(pptCfg),
                    });
                    setPptCfg(saved.ppt);
                    if (saved.ppt_cli_available !== undefined) setPptCliOk(Boolean(saved.ppt_cli_available));
                    if (saved.native_model_available !== undefined) setNativeModelOk(Boolean(saved.native_model_available));
                    if (saved.libreoffice_available !== undefined) setLibreofficeOk(Boolean(saved.libreoffice_available));
                    if (saved.ppt_cli_error && saved.ppt.engine !== "native") setError(saved.ppt_cli_error);
                    else setNotice("创作台演讲 PPT 配置已保存。");
                    if (saved.ppt.engine !== "native") checkNotebookLM();
                  } catch (e) {
                    setError(message(e));
                  } finally {
                    setStudioBusy(false);
                  }
                }}
              >
                保存演讲 PPT 配置
              </button>
            </div>
          </section>
          )}

          {studioTab === "wechat" && (
          <section className="settings-panel workspace-form" aria-label="微信公众号">
            <div className="workspace-toolbar">
              <div className="workspace-fill">
                <h2 style={{ margin: 0 }}>微信公众号</h2>
                <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                  创作台「推公众号草稿箱」使用的凭证（仅存本机 .secrets.json，文件本身不加密）。
                </p>
              </div>
              {wxCfg?.secret_configured && <StatusPill tone="ok">密钥已配置</StatusPill>}
            </div>
            <div className="workspace-two">
              <label>
                公众号 AppID
                <input value={wxCfg?.app_id ?? ""} onChange={(e) => setWxCfg((c) => ({ ...EMPTY_WX_CFG, ...c, app_id: e.target.value }))} placeholder="wx..." />
              </label>
              <label>
                AppSecret {wxCfg?.secret_configured ? "（已配置，留空不改）" : ""}
                <input type="password" value={wxSecretInput} onChange={(e) => setWxSecretInput(e.target.value)} placeholder={wxCfg?.secret_configured ? "••••••" : "粘贴 AppSecret"} />
              </label>
            </div>
            <div className="workspace-two">
              <label>
                作者署名
                <input value={wxCfg?.author ?? ""} onChange={(e) => setWxCfg((c) => ({ ...EMPTY_WX_CFG, ...c, author: e.target.value }))} />
              </label>
              <label>
                默认封面 thumb_media_id（可选）
                <input value={wxCfg?.default_thumb_media_id ?? ""} onChange={(e) => setWxCfg((c) => ({ ...EMPTY_WX_CFG, ...c, default_thumb_media_id: e.target.value }))} />
              </label>
            </div>
            <div className="workspace-actions">
              <button
                type="button"
                className="workspace-primary"
                disabled={studioBusy}
                onClick={async () => {
                  setStudioBusy(true);
                  setError("");
                  try {
                    const saved = await api<NonNullable<typeof wxCfg>>("/settings/wechat", {
                      method: "PUT",
                      body: JSON.stringify({
                        ...(wxCfg ?? {}),
                        app_secret: wxSecretInput.trim() || undefined,
                      }),
                    });
                    setWxCfg(saved);
                    setWxSecretInput("");
                    setNotice("微信公众号配置已保存。");
                  } catch (e) {
                    setError(message(e));
                  } finally {
                    setStudioBusy(false);
                  }
                }}
              >
                保存公众号配置
              </button>
              <button
                type="button"
                className="workspace-btn"
                disabled={studioBusy}
                onClick={async () => {
                  setStudioBusy(true);
                  setError("");
                  try {
                    const res = await api<{ ok: boolean; message: string }>("/settings/wechat/test", { method: "POST", body: "{}" });
                    setNotice(res.message);
                  } catch (e) {
                    setError(message(e));
                  } finally {
                    setStudioBusy(false);
                  }
                }}
              >
                测试连通
              </button>
            </div>
          </section>
          )}

          {studioTab === "profile" && (
          <section className="settings-panel workspace-form" aria-label="创作画像">
            <div className="workspace-toolbar">
              <div className="workspace-fill">
                <h2 style={{ margin: 0 }}>创作画像</h2>
                <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                  创作者定位与表达风格，驱动主动创作选题推荐（原工坊「创作配置」已合并至此）。
                </p>
              </div>
            </div>
            {creatorProfile && (
              <>
                <label className="workspace-inlinecheck">
                  <input
                    type="checkbox"
                    checked={creatorProfile.enabled}
                    onChange={(e) => setCreatorProfile({ ...creatorProfile, enabled: e.target.checked })}
                  />
                  启用主动创作选题推荐
                </label>
                <div className="workspace-two">
                  <label>
                    创作者定位
                    <input
                      value={creatorProfile.identity}
                      onChange={(e) => setCreatorProfile({ ...creatorProfile, identity: e.target.value })}
                    />
                  </label>
                  <label>
                    每日灵感上限（0–10，0 暂停）
                    <input
                      type="number"
                      min={0}
                      max={10}
                      value={creatorProfile.daily_ideas.max_items}
                      onChange={(e) =>
                        setCreatorProfile({
                          ...creatorProfile,
                          daily_ideas: { ...creatorProfile.daily_ideas, max_items: Number(e.target.value) },
                        })
                      }
                    />
                  </label>
                </div>
                <label>
                  表达风格与约束
                  <textarea
                    rows={3}
                    value={creatorProfile.voice}
                    onChange={(e) => setCreatorProfile({ ...creatorProfile, voice: e.target.value })}
                  />
                </label>
                <div className="workspace-actions">
                  <button
                    type="button"
                    className="workspace-primary"
                    disabled={studioBusy}
                    onClick={async () => {
                      setStudioBusy(true);
                      setError("");
                      try {
                        const saved = await api<{ profile: NonNullable<typeof creatorProfile> }>("/creator/profile", {
                          method: "PUT",
                          body: JSON.stringify(creatorProfile),
                        });
                        setCreatorProfile(saved.profile);
                        setNotice("创作画像已保存。");
                      } catch (e) {
                        setError(message(e));
                      } finally {
                        setStudioBusy(false);
                      }
                    }}
                  >
                    保存创作画像
                  </button>
                </div>
              </>
            )}
          </section>
          )}
            </div>
          )}
        </div>
      )}

      <ModelSettings active={tab === "models" || tab === "routes"} mode={tab === "routes" ? "routes" : "main"} tab={modelTab} application={modelApp}
        onTabChange={(section, app) => selectTab(tab === "routes" ? "routes" : "models", section, app)}
        onOpenRoutes={(app) => selectTab("routes", undefined, app)} onChanged={onChanged} />

      <DomainPolicySettings active={tab === "preferences" && preferenceTab === "prompts"} domains={profileDomains} section={promptsTab}
        onSectionChange={setPromptsTab} onChanged={onChanged} />

      {tab === "delivery" && (
        <div className="workspace-stack">
          <Tabs
            id="delivery-settings"
            className="workspace-tabs-line settings-section-tabs"
            active={deliveryTab}
            items={deliveryTabs}
            onChange={setDeliveryTab}
            label="手机设置分区"
          />
          {deliveryTab === "im" && <ChannelsSettings />}
          {deliveryTab === "push" && <PushPolicySettings />}
          {deliveryTab === "ops" && <RemoteOpsSettings />}
        </div>
      )}

      {tab === "autonomy" && (
        <div className="workspace-stack">
          <section className="settings-panel workspace-form">
            <h2>自治模式</h2>
            <div className="workspace-two" role="group" aria-label="选择自治模式">
              {autonomyOptions.map(({ id, title, description }) => (
                <button key={id} type="button" className="settings-option" disabled={busy}
                  aria-pressed={autonomyMode === id} onClick={() => { if (id !== autonomyMode) void saveAutonomy(id); }}>
                  <strong>{title}</strong><span>{description}</span>
                </button>
              ))}
            </div>
            <label className="workspace-inlinecheck" style={{ marginTop: 10 }}>
              <input
                type="checkbox"
                disabled={busy}
                checked={forbidLocalExternal}
                onChange={(e) => void saveAutonomy(autonomyMode, e.target.checked)}
              />
              绝对禁止外发 local_only 本地私有资料（开启后彻底拦截非私有边界模型与 NotebookLM，不允许单次确认放行）
            </label>
          </section>

          <section className="settings-panel workspace-form">
          <h2>自动变更记录</h2>
          {autoLogs.length ? (
            autoLogs.map((log) => (
              <div key={log.id} className="workspace-row">
                <span className="workspace-fill">
                  <b>{log.summary}</b>
                  <small>{date(log.created_at)}</small>
                </span>
                {log.undone ? (
                  <StatusPill tone="neutral">已撤销</StatusPill>
                ) : (
                  <button
                    className="workspace-btn"
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true);
                      setError("");
                      try {
                        await api(`/autonomy/logs/${encodeURIComponent(log.id)}/undo`, { method: "POST", body: "{}" });
                        loadAll();
                      } catch (e) {
                        setError(message(e));
                      } finally {
                        setBusy(false);
                      }
                    }}
                  >
                    一键撤销
                  </button>
                )}
              </div>
            ))
          ) : (
            <Empty>暂无自动处理日志记录。</Empty>
          )}
          </section>
        </div>
      )}

      {tab === "mcp" && (
        <div className="workspace-stack">
          <div className="workspace-two settings-mcp-grid">
            <section className="settings-panel workspace-form">
              <h2>连接方式</h2>
              <dl className="settings-endpoints">
                <div><dt>stdio 命令</dt><dd><code>python3 -m mica.mcp_server</code></dd></div>
                <div><dt>工作目录</dt><dd><code>backend/</code>（源码运行=仓库的 backend；安装包=安装目录下的 app/backend）</dd></div>
                <div><dt>HTTP JSON-RPC</dt><dd><code>POST /api/v1/mcp</code></dd></div>
              </dl>
            </section>
            <form className="settings-panel workspace-form" onSubmit={runMcp}>
              <h2>调用只读工具</h2>
              <label>工具
                <select value={mcpQuery} onChange={(e) => { setMcpQuery(e.target.value); setMcpArgs({}); setMcpResult(""); }}>
                  {mcpTools.map((tool) => <option key={tool.name} value={tool.name}>{tool.name}</option>)}
                </select>
                <small>{mcpTool?.description}</small>
              </label>
              {mcpTool?.inputSchema.required?.map((name) => <label key={name}>{name}
                <input required value={mcpArgs[name] ?? ""} onChange={(e) => setMcpArgs({ ...mcpArgs, [name]: e.target.value })} />
              </label>)}
              <button className="workspace-primary" disabled={busy}>{busy ? "调用中…" : "调用工具"}</button>
            </form>
          </div>
          {mcpResult && <section className="settings-panel">
            <h2>调用结果</h2>
            <pre className="workspace-original">{mcpResult}</pre>
          </section>}
        </div>
      )}

      {tab === "data" && (
        <div className="workspace-stack">
          <Tabs
            id="data-settings"
            className="workspace-tabs-line settings-section-tabs"
            active={dataTab}
            items={dataSettingsTabs}
            onChange={(value) => selectTab("data", value)}
            label="数据与关于分区"
          />
          {dataTab === "about" && <AboutSettings />}
          {dataTab === "cleanup" && (
            <section className="settings-panel workspace-form" aria-label="清理">
              <CleanupPanel onDone={() => loadAll()} onNotice={(t) => setNotice(t)} onError={(t) => setError(t)} />
            </section>
          )}
          {dataTab === "backups" && (<>
          {storage && (
            <div className="workspace-probecard">
              <strong>
                CAS 对象 {storage.object_count} 个 · 孤儿可回收{" "}
                {storage.orphan_count} 个（{(storage.reclaimable_bytes / 1024).toFixed(1)} KB）
              </strong>
              <p className="workspace-note">
                当前总占用 {storage.total_mb} MB / 软限额 {storage.soft_limit_mb} MB / 硬限额{" "}
                {storage.hard_limit_mb} MB（状态：{storage.quota_status}）
              </p>
              <div className="workspace-actions" style={{ marginBottom: 0 }}>
                <button
                  className="workspace-btn"
                  disabled={storageBusy}
                  onClick={async () => {
                    setStorageBusy(true);
                    setError("");
                    try {
                      const plan = await api<NonNullable<typeof gcPlan>>(
                        "/storage/gc/preview",
                        { method: "POST", body: JSON.stringify({}) },
                      );
                      setGcPlan(plan);
                    } catch (err) {
                      setError(message(err));
                    } finally {
                      setStorageBusy(false);
                    }
                  }}
                >
                  预览安全 GC（只读 Dry-Run）
                </button>
                <button
                  className="workspace-primary"
                  disabled={backupBusy}
                  onClick={async () => {
                    setBackupBusy(true);
                    setNotice("");
                    try {
                      const res = await api<{ backup: { archive: string; files: number } }>(
                        "/storage/backups",
                        { method: "POST", body: JSON.stringify({}), timeoutMs: 600000 },
                      );
                      setNotice(
                        `已创建一致性协调备份（${res.backup.files} 个文件）：${res.backup.archive}`,
                      );
                      loadAll();
                    } catch (err) {
                      setError(`创建备份失败：${message(err)}`);
                    } finally {
                      setBackupBusy(false);
                    }
                  }}
                >
                  {backupBusy ? "正在压缩工作区…" : "立即创建协调备份"}
                </button>
              </div>
            </div>
          )}

          {gcPlan && (
            <div className="workspace-noteitem">
              <p>
                GC 计划 {gcPlan.id.slice(0, 8)}：发现 {gcPlan.candidate_count}{" "}
                个无引用孤儿对象（{(gcPlan.reclaim_bytes / 1024).toFixed(1)} KB）。
                {gcPlan.note}
              </p>
              {gcPlan.candidate_count > 0 && (
                <button
                  className="workspace-primary"
                  disabled={actions.busy}
                  onClick={() => void actions.run(async () => {
                    try {
                      const res = await api<{ deleted_objects: number }>(
                        `/storage/gc/${gcPlan.id}/approve`,
                        {
                          method: "POST",
                          body: JSON.stringify({ confirm: true }),
                        },
                      );
                      setNotice(`独占维护窗口清理完成：移除 ${res.deleted_objects} 个孤儿对象。`);
                      setGcPlan(null);
                      loadAll();
                    } catch (err) {
                      setError(message(err));
                    }
                  })}
                >
                  获取独占维护锁并执行安全清理
                </button>
              )}
            </div>
          )}

          <section className="settings-panel workspace-form">
            <h2>已有备份归档</h2>
            {backups.length ? (
              backups.map((b) => (
                <div key={b.name} className="workspace-row">
                  <span className="workspace-fill">
                    <b>{b.name}</b>
                    <small>{(b.size_bytes / 1024).toFixed(1)} KB</small>
                  </span>
                  <button
                    className="workspace-btn"
                    disabled={storageBusy}
                    onClick={async () => {
                      setStorageBusy(true);
                      setError("");
                      try {
                        const r = await api<{ verified: { files: number } }>(
                          "/storage/backups/verify",
                          {
                            method: "POST",
                            body: JSON.stringify({ filename: b.name }),
                            timeoutMs: 600000,
                          },
                        );
                        setNotice(`备份校验通过：共 ${r.verified.files} 个文件完整无损。`);
                      } catch (err) {
                        setError(message(err));
                      } finally {
                        setStorageBusy(false);
                      }
                    }}
                  >
                    校验完整性
                  </button>
                </div>
              ))
            ) : (
              <Empty>backups/ 目录尚无工作区备份。</Empty>
            )}
          </section>
          </>)}
        </div>
      )}
      </div>
      </div>
    </section>
  );
}
