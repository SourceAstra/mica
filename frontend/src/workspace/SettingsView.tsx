import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ArrowLeft } from "lucide-react";
import { api, date, message } from "./api";

type NotebookLMStep = {
  id: "install_cli" | "install_browser" | "login";
  title: string;
  cmd: string;
  done: boolean;
  note: string;
};

type NotebookLMConnection = {
  status: "ok" | "cli_missing" | "not_logged_in" | "timeout" | "error";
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
  steps: NotebookLMStep[];
};
import { CleanupPanel } from "./CleanupPanel";
import { DiscoverySettings } from "./DiscoverySettings";
import { DomainPolicySettings, type DomainPolicySection } from "./DomainPolicySettings";
import { ModelSettings } from "./ModelSettings";
import { OutputLanguageSettings } from "./OutputLanguageSettings";
import { settingsTabs } from "./routes";
import { SettingsNavigation } from "./SettingsLayout";
import { WorkerSettings } from "./WorkerSettings";
import type { DiscoverySettingsTab, ModelSettingsTab, SettingsSubtab, SettingsTab } from "./routes";
import type {
  DeliveryChannel,
  DiscoveryQuerySuggestion,
} from "./types";
import { Empty, StatusPill, Tabs, WorkspacePageHeader } from "./ui";
import "./pages.css";
import "./settings.css";

const studioTabs = [
  { id: "ppt", label: "演讲 PPT" },
  { id: "wechat", label: "微信公众号" },
  { id: "profile", label: "创作画像" },
] as const;

const storageTabs = [
  { id: "cleanup", label: "清理" },
  { id: "backups", label: "备份" },
] as const;

const autonomyOptions = [
  { id: "auto_default", title: "默认自动演进", description: "根据采集与使用情况应用允许自动处理的配置变更。" },
  { id: "manual_strict", title: "严格手动", description: "由你确认配置变更。" },
] as const;

const mcpTools = [
  { id: "search_knowledge", label: "检索知识", field: "query", input: "检索词" },
  { id: "get_knowledge", label: "读取知识", field: "id", input: "知识条目 ID" },
  { id: "get_evidence", label: "读取证据", field: "evidence_id", input: "证据 ID" },
  { id: "list_changes", label: "列出变化", field: null, input: "" },
  { id: "get_domain_brief", label: "读取领域摘要", field: "domain", input: "领域名称" },
  { id: "verify_statement", label: "核对陈述", field: "statement", input: "待核对的陈述" },
] as const;

export function SettingsView({
  tab,
  discoveryTab,
  modelTab,
  modelApp,
  settingsVersion,
  onTabChange,
  backHref,
  domains,
  profileDomains,
  onChanged,
  openProfile,
  openTaste,
}: {
  tab: SettingsTab;
  discoveryTab: DiscoverySettingsTab;
  modelTab: ModelSettingsTab;
  modelApp?: string;
  settingsVersion: number;
  onTabChange: (tab: SettingsTab, subtab?: SettingsSubtab, app?: string) => void;
  backHref?: string;
  domains: string[];
  profileDomains: string[];
  onChanged: () => void;
  openProfile?: (suggestion?: DiscoveryQuerySuggestion) => void;
  openTaste?: () => void;
}) {
  const [studioTab, setStudioTab] = useState<(typeof studioTabs)[number]["id"]>("ppt");
  const [promptsTab, setPromptsTab] = useState<DomainPolicySection>("keywords");
  const [storageTab, setStorageTab] = useState<(typeof storageTabs)[number]["id"]>("cleanup");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadedOtherTabs, setLoadedOtherTabs] = useState(false);

  // 送达渠道与规则
  const [channels, setChannels] = useState<DeliveryChannel[]>([]);
  const [rules, setRules] = useState({
    t0_daily_cap: 2,
    t1_daily_cap: 5,
    quiet_start: "22:00",
    quiet_end: "08:00",
  });
  const [chName, setChName] = useState("");
  const [chAdapter, setChAdapter] = useState<DeliveryChannel["adapter"]>("webhook");
  const [chTemplate, setChTemplate] = useState<DeliveryChannel["template"]>("feishu");
  const [chUrl, setChUrl] = useState("");
  const [chSmtpHost, setChSmtpHost] = useState("");
  const [chSmtpTo, setChSmtpTo] = useState("");
  const [previewJson, setPreviewJson] = useState("");

  // 自治模式
  const [autonomyMode, setAutonomyMode] = useState<"auto_default" | "manual_strict">(
    "auto_default",
  );
  const [autoLogs, setAutoLogs] = useState<
    { id: string; summary: string; undone: boolean; created_at: string }[]
  >([]);

  // MCP
  const [mcpQuery, setMcpQuery] = useState("verify_statement");
  const [mcpArg, setMcpArg] = useState("");
  const [mcpResult, setMcpResult] = useState("");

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
  // 创作台专属设置：演讲 PPT（NotebookLM）与微信公众号
  const [pptCfg, setPptCfg] = useState<{ enabled: boolean; format: string; style: string; prompt: string; auto_delete_notebook: boolean }>({ enabled: false, format: "pptx", style: "detailed", prompt: "", auto_delete_notebook: true });
  const [creatorProfile, setCreatorProfile] = useState<{ enabled: boolean; identity: string; voice: string; daily_ideas: { max_items: number } } | null>(null);
  const [pptCliOk, setPptCliOk] = useState(false);
  // NotebookLM 连接状态（独立于 loadAll，避免 CLI 检测拖慢整页）
  const [nbConn, setNbConn] = useState<NotebookLMConnection | null>(null);
  const [nbChecking, setNbChecking] = useState(false);
  const checkNotebookLM = () => {
    setNbChecking(true);
    api<NotebookLMConnection>("/settings/notebooklm/connection", { timeoutMs: 90000 })
      .then(setNbConn)
      .catch((e) => setNbConn({ status: "error", cli_found: false, cli_path: "", cli_version: "", browser_ready: false, browser_hint: "", logged_in: false, account: "", cookie_expires_at: "", auth_source: "", profile: "", hint: message(e), steps: [] }))
      .finally(() => setNbChecking(false));
  };
  const [studioBusy, setStudioBusy] = useState(false);
  const [backupBusy, setBackupBusy] = useState(false);
  const [wxCfg, setWxCfg] = useState<{ app_id: string; author: string; default_thumb_media_id: string; secret_configured?: boolean } | null>(null);
  const [wxSecretInput, setWxSecretInput] = useState("");
  const loadAll = () => {
    setError("");
    Promise.all([
      api<{ channels: DeliveryChannel[] }>("/delivery/channels"),
      api<{ rules: typeof rules }>("/delivery/rules"),
      api<{ value: { mode: "auto_default" | "manual_strict" } }>("/autonomy"),
      api<{ logs: typeof autoLogs }>("/autonomy/logs"),
      api<NonNullable<typeof storage>>("/storage/usage"),
      api<{ ppt: typeof pptCfg; ppt_cli_available: boolean }>("/settings/studio-channels").catch(() => null),
      api<NonNullable<typeof wxCfg>>("/settings/wechat").catch(() => null),
      api<{ profile: NonNullable<typeof creatorProfile> }>("/creator/profile").catch(() => null),
      api<{ backups: typeof backups }>("/storage/backups"),
    ])
      .then(([ch, dr, au, al, st, sc, wx, cpr, bk]) => {
        setChannels(ch.channels);
        setRules(dr.rules);
        setAutonomyMode(au.value.mode);
        setAutoLogs(al.logs);
        setStorage(st);
        setBackups(bk.backups);
        if (sc) { setPptCfg({ ...sc.ppt }); setPptCliOk(Boolean(sc.ppt_cli_available)); }
        if (wx) setWxCfg(wx);
        if (cpr) setCreatorProfile(cpr.profile);
      })
      .catch((e) => setError(message(e)));
  };

  useEffect(() => {
    if (tab !== "prompts" && tab !== "models" && tab !== "discovery" && tab !== "language" && tab !== "workers" && !loadedOtherTabs) {
      setLoadedOtherTabs(true);
      loadAll();
    }
  }, [tab, loadedOtherTabs]);

  // 进入「创作台 → 演讲 PPT」时检测 NotebookLM 连接（独立请求，不阻塞其他设置加载）
  useEffect(() => {
    if (tab === "studio" && studioTab === "ppt" && nbConn === null && !nbChecking) checkNotebookLM();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, studioTab]);

  const selectTab = (section: SettingsTab, subtab?: SettingsSubtab, app?: string) => {
    setError("");
    setNotice("");
    onTabChange(section, subtab, app);
  };
  const mcpTool = mcpTools.find((tool) => tool.id === mcpQuery) ?? mcpTools[0];
  const runMcp = async (event: FormEvent) => {
    event.preventDefault();
    if (mcpTool.field && !mcpArg.trim()) return;
    setBusy(true);
    setError("");
    setMcpResult("");
    try {
      const response = await api("/mcp", {
        method: "POST",
        body: JSON.stringify({
          jsonrpc: "2.0", id: 1, method: "tools/call",
          params: { name: mcpTool.id, arguments: mcpTool.field ? { [mcpTool.field]: mcpArg.trim() } : { since_cursor: 0 } },
        }),
      });
      setMcpResult(JSON.stringify(response, null, 2));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const saveAutonomy = async (mode: typeof autonomyMode) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api("/autonomy", { method: "PUT", body: JSON.stringify({ mode }) });
      setAutonomyMode(mode);
      setNotice("自治模式已保存。");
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
      {tab !== "discovery" && tab !== "models" && error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {tab !== "discovery" && tab !== "models" && notice && (
        <p className="workspace-banner" role="status">
          {notice}
        </p>
      )}

        <DiscoverySettings
          active={tab === "discovery"}
          tab={discoveryTab}
          settingsVersion={settingsVersion}
          onTabChange={(value) => selectTab("discovery", value)}
          domains={domains}
          onChanged={onChanged}
          openModels={(app) => selectTab("models", "routes", app)}
          openPrompts={() => {
            setPromptsTab("collect");
            selectTab("prompts");
          }}
          openProfile={openProfile}
          openTaste={openTaste}
        />
      {tab === "studio" && (
        <div className="workspace-stack">
          <Tabs
            className="workspace-tabs-line settings-section-tabs"
            active={studioTab}
            items={studioTabs}
            onChange={setStudioTab}
            label="创作台设置分区"
          />
          {studioTab === "ppt" && (
          <section className="settings-panel workspace-form" aria-label="演讲 PPT（NotebookLM）">
            <div className="workspace-toolbar">
              <div className="workspace-fill">
                <h2 style={{ margin: 0 }}>演讲 PPT（NotebookLM）</h2>
                <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                  可选 · 按需手动触发：在创作台「审计与定稿」一键把当前正文交给 NotebookLM 生成演讲 PPT（不改写正文）。
                </p>
              </div>
              <StatusPill tone={nbConn ? (nbConn.status === "ok" ? "ok" : "warn") : (pptCliOk ? "ok" : "warn")}>
                {nbConn
                  ? ({ ok: "已连接", cli_missing: "未安装 CLI", not_logged_in: "未登录", timeout: "检测超时", error: "检测失败" } as Record<string, string>)[nbConn.status]
                  : pptCliOk ? "CLI 就绪" : "未安装 notebooklm"}
              </StatusPill>
            </div>

            {/* 连接状态卡：CLI 安装 / Google 登录 / 账号 / Cookie 有效期 */}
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
                      <li>NotebookLM 没有官方开放 API，本功能依赖 <code>notebooklm-py</code> 逆向的网页接口；若某天失效，<code>pip install -U notebooklm-py</code> 升级通常即可。</li>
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

            <label className="workspace-inlinecheck">
              <input
                type="checkbox"
                checked={pptCfg.enabled}
                onChange={(e) => setPptCfg((c) => ({ ...c, enabled: e.target.checked }))}
              />
              启用「生成演讲 PPT」入口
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
              生成提示词（留空使用 NotebookLM 默认）
              <textarea
                rows={3}
                value={pptCfg.prompt}
                onChange={(e) => setPptCfg((c) => ({ ...c, prompt: e.target.value }))}
                placeholder="例如：面向芯片工程师的分享版式；每页一个核心论断+数据支撑；中文输出；控制在 12 页以内"
              />
            </label>
            <label className="workspace-inlinecheck">
              <input
                type="checkbox"
                checked={pptCfg.auto_delete_notebook}
                onChange={(e) => setPptCfg((c) => ({ ...c, auto_delete_notebook: e.target.checked }))}
              />
              生成完成后自动清理 NotebookLM 临时笔记本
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
                    const saved = await api<{ ppt: typeof pptCfg }>("/settings/studio-channels", {
                      method: "PUT",
                      body: JSON.stringify(pptCfg),
                    });
                    setPptCfg({ ...saved.ppt });
                    setNotice("创作台演讲 PPT 配置已保存。");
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
                  创作台「推公众号草稿箱」使用的凭证（仅加密存本机）。
                </p>
              </div>
              {wxCfg?.secret_configured && <StatusPill tone="ok">密钥已配置</StatusPill>}
            </div>
            <div className="workspace-two">
              <label>
                公众号 AppID
                <input value={wxCfg?.app_id ?? ""} onChange={(e) => setWxCfg((c) => (c ? { ...c, app_id: e.target.value } : c))} placeholder="wx..." />
              </label>
              <label>
                AppSecret {wxCfg?.secret_configured ? "（已配置，留空不改）" : ""}
                <input value={wxSecretInput} onChange={(e) => setWxSecretInput(e.target.value)} placeholder={wxCfg?.secret_configured ? "••••••" : "粘贴 AppSecret"} />
              </label>
            </div>
            <div className="workspace-two">
              <label>
                作者署名
                <input value={wxCfg?.author ?? ""} onChange={(e) => setWxCfg((c) => (c ? { ...c, author: e.target.value } : c))} />
              </label>
              <label>
                默认封面 thumb_media_id（可选）
                <input value={wxCfg?.default_thumb_media_id ?? ""} onChange={(e) => setWxCfg((c) => (c ? { ...c, default_thumb_media_id: e.target.value } : c))} />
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

      {tab === "language" && (
        <OutputLanguageSettings
          onChanged={onChanged}
          openModels={() => selectTab("models", "pool")}
        />
      )}
      {tab === "workers" && <WorkerSettings onChanged={onChanged} />}

      <ModelSettings active={tab === "models"} tab={modelTab} application={modelApp}
        onTabChange={(section, app) => selectTab("models", section, app)} onChanged={onChanged} />

      <DomainPolicySettings active={tab === "prompts"} domains={profileDomains} section={promptsTab}
        onSectionChange={setPromptsTab} onChanged={onChanged} />

      {tab === "delivery" && (
        <div className="workspace-stack">
          <form
            className="settings-panel workspace-form"
            onSubmit={async (e) => {
              e.preventDefault();
              await api("/delivery/channels", {
                method: "POST",
                body: JSON.stringify({
                  name: chName,
                  adapter: chAdapter,
                  template: chTemplate,
                  config:
                    chAdapter === "webhook"
                      ? { url: chUrl }
                      : chAdapter === "smtp"
                        ? { host: chSmtpHost, to_email: chSmtpTo, port: 465 }
                        : {},
                }),
              });
              setChName("");
              setChUrl("");
              loadAll();
            }}
          >
            <h2>新增分级送达渠道</h2>
            <div className="workspace-two">
              <label>
                渠道名称
                <input
                  required
                  value={chName}
                  onChange={(e) => setChName(e.target.value)}
                  placeholder="如：飞书技术通知"
                />
              </label>
              <label>
                渠道类型
                <select
                  value={chAdapter}
                  onChange={(e) =>
                    setChAdapter(e.target.value as DeliveryChannel["adapter"])
                  }
                >
                  <option value="webhook">通用 Webhook（飞书/企微/钉钉/Slack）</option>
                  <option value="smtp">SMTP 邮件</option>
                  <option value="private_rss">私有只读 RSS</option>
                  <option value="daily_markdown">每日 Markdown 文件</option>
                </select>
              </label>
            </div>
            {chAdapter === "webhook" && (
              <div className="workspace-two">
                <label>
                  模板
                  <select
                    value={chTemplate}
                    onChange={(e) =>
                      setChTemplate(e.target.value as DeliveryChannel["template"])
                    }
                  >
                    <option value="feishu">飞书</option>
                    <option value="wecom">企业微信</option>
                    <option value="dingtalk">钉钉</option>
                    <option value="slack">Slack</option>
                    <option value="generic">通用 JSON</option>
                  </select>
                </label>
                <label>
                  HTTPS Webhook URL
                  <input
                    required
                    value={chUrl}
                    onChange={(e) => setChUrl(e.target.value)}
                    placeholder="https://..."
                  />
                </label>
              </div>
            )}
            {chAdapter === "smtp" && (
              <div className="workspace-two">
                <label>
                  SMTP Host
                  <input
                    required
                    value={chSmtpHost}
                    onChange={(e) => setChSmtpHost(e.target.value)}
                  />
                </label>
                <label>
                  收件邮箱
                  <input
                    required
                    value={chSmtpTo}
                    onChange={(e) => setChSmtpTo(e.target.value)}
                  />
                </label>
              </div>
            )}
            <div className="workspace-actions">
              <button className="workspace-primary">添加渠道</button>
            </div>
          </form>

          <section className="settings-panel workspace-form">
            <h2>已配置渠道</h2>
            {channels.length ? (
              channels.map((ch) => (
                <div key={ch.id} className="workspace-row">
                  <span className="workspace-fill">
                    <b>
                      {ch.name} ({ch.adapter}
                      {ch.adapter === "webhook" ? `/${ch.template}` : ""})
                    </b>
                    <small>
                      隐私：{ch.privacy}
                      {ch.token ? ` · RSS 地址: /api/v1/delivery/rss/${ch.token}` : ""}
                    </small>
                  </span>
                  <button
                    className="workspace-btn"
                    onClick={async () => {
                      const r = await api<{ state: string; detail: string }>(
                        `/delivery/channels/${ch.id}/test`,
                        { method: "POST", body: JSON.stringify({}) },
                      );
                      setNotice(`测试结果 (${r.state})：${r.detail}`);
                    }}
                  >
                    测试发送
                  </button>
                  <button
                    className="workspace-btn"
                    onClick={async () => {
                      await api(`/delivery/channels/${ch.id}`, { method: "DELETE" });
                      loadAll();
                    }}
                  >
                    删除
                  </button>
                </div>
              ))
            ) : (
              <Empty>尚未配置外部送达渠道；今日精选与 T3 按需浏览仍在本机工作区可用。</Empty>
            )}
          </section>

          <section className="settings-panel workspace-form">
            <h2>T0/T1 上限与安静时段</h2>
            <div className="settings-fields">
              <label>
                T0 每日上限
                <input
                  type="number"
                  min={0}
                  max={10}
                  value={rules.t0_daily_cap}
                  onChange={(e) =>
                    setRules({ ...rules, t0_daily_cap: Number(e.target.value) })
                  }
                />
              </label>
              <label>
                T1 每日上限
                <input type="number" min={1} max={20} value={rules.t1_daily_cap}
                  onChange={(e) => setRules({ ...rules, t1_daily_cap: Number(e.target.value) })} />
              </label>
              <label>
                安静开始
                <input
                  value={rules.quiet_start}
                  onChange={(e) =>
                    setRules({ ...rules, quiet_start: e.target.value })
                  }
                />
              </label>
              <label>
                安静结束
                <input
                  value={rules.quiet_end}
                  onChange={(e) => setRules({ ...rules, quiet_end: e.target.value })}
                />
              </label>
            </div>
            <div className="workspace-actions">
              <button
                className="workspace-primary"
                onClick={async () => {
                  await api("/delivery/rules", {
                    method: "PUT",
                    body: JSON.stringify(rules),
                  });
                  setNotice("送达规则与安静时段已更新。");
                }}
              >
                保存规则
              </button>
              <button
                className="workspace-btn"
                onClick={async () => {
                  const res = await api("/delivery/preview?tier=T1");
                  setPreviewJson(JSON.stringify(res, null, 2));
                }}
              >
                预览 T1 日报
              </button>
              <button
                className="workspace-btn"
                onClick={async () => {
                  const res = await api("/delivery/preview?tier=T2");
                  setPreviewJson(JSON.stringify(res, null, 2));
                }}
              >
                预览 T2 七段周报
              </button>
            </div>
            {previewJson && <pre className="workspace-original">{previewJson}</pre>}
          </section>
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
                <div><dt>工作目录</dt><dd><code>/home/he/mica/backend</code></dd></div>
                <div><dt>HTTP JSON-RPC</dt><dd><code>POST /api/v1/mcp</code></dd></div>
              </dl>
            </section>
            <form className="settings-panel workspace-form" onSubmit={runMcp}>
              <h2>调用只读工具</h2>
              <label>工具
                <select value={mcpQuery} onChange={(e) => { setMcpQuery(e.target.value); setMcpArg(""); setMcpResult(""); }}>
                  {mcpTools.map((tool) => <option key={tool.id} value={tool.id}>{tool.label} · {tool.id}</option>)}
                </select>
              </label>
              {mcpTool.field && <label>{mcpTool.input}
                <input required value={mcpArg} onChange={(e) => setMcpArg(e.target.value)} />
              </label>}
              <button className="workspace-primary" disabled={busy}>{busy ? "调用中…" : "调用工具"}</button>
            </form>
          </div>
          {mcpResult && <section className="settings-panel">
            <h2>调用结果</h2>
            <pre className="workspace-original">{mcpResult}</pre>
          </section>}
        </div>
      )}

      {tab === "storage" && (
        <div className="workspace-stack">
          <Tabs
            className="workspace-tabs-line settings-section-tabs"
            active={storageTab}
            items={storageTabs}
            onChange={setStorageTab}
            label="存储与备份分区"
          />
          {storageTab === "cleanup" && (
            <section className="settings-panel workspace-form" aria-label="清理">
              <CleanupPanel onDone={() => loadAll()} onNotice={(t) => setNotice(t)} onError={(t) => setError(t)} />
            </section>
          )}
          {storageTab === "backups" && (<>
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
                  onClick={async () => {
                    const plan = await api<NonNullable<typeof gcPlan>>(
                      "/storage/gc/preview",
                      { method: "POST", body: JSON.stringify({}) },
                    );
                    setGcPlan(plan);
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
                  onClick={async () => {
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
                  }}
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
                    onClick={async () => {
                      const r = await api<{ verified: { files: number } }>(
                        "/storage/backups/verify",
                        {
                          method: "POST",
                          body: JSON.stringify({ filename: b.name }),
                          timeoutMs: 600000,
                        },
                      );
                      setNotice(`备份校验通过：共 ${r.verified.files} 个文件完整无损。`);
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
