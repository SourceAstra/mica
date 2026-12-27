import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, message } from "../workspace/api";
import { Empty, StatusPill } from "../workspace/ui";
import "./channels.css";

type FieldSpec = {
  name: string;
  label: string;
  field_type: "boolean" | "text" | "secret" | "list" | "integer" | "readonly";
  default: unknown;
  required: boolean;
  placeholder: string;
  help: string;
  min_value: number | null;
  max_value: number | null;
  max_items: number;
};

type ChannelCapabilities = {
  interactive_cards: boolean;
  in_place_update: boolean;
  reply_quote: boolean;
  qr_login: boolean;
  typing_indicator: boolean;
  max_text_len: number;
};

type ChannelManifest = {
  id: string;
  name: string;
  description: string;
  peer_label: string;
  capabilities: ChannelCapabilities;
  config_schema: FieldSpec[];
};

type ChannelStatus = {
  channel_id: string;
  enabled: boolean;
  running: boolean;
  connected: boolean;
  configured: boolean;
  allowed_peers: string[];
  dm_only: boolean;
  started_at: string;
  last_event_at: string;
  last_error: string;
  last_rejected: { peer_id: string; chat_type: string; at: string } | null;
  auto_bind_pending?: boolean;
};

type ChannelDetail = {
  manifest: ChannelManifest;
  config: Record<string, unknown>;
  status: ChannelStatus;
};

type QrLoginState = {
  status: string;
  qr_id: string;
  qr_url: string;
  qr_data_url: string;
  bot_id: string;
  user_id: string;
  message: string;
  channel?: ChannelDetail;
};

const PUSH_DESCRIPTIONS: Record<string, string> = {
  push_daily_briefing: "按设定时刻汇总今日重点动态与高价值信号",
  push_t0_signals: "发现突发高优先级信号时第一时间推送提醒",
  push_inbox_digest: "提醒你在手机端发来的链接或文件待处理",
  push_weekly_review: "每周自动生成领域趋势回顾与重点复盘",
};

const RECOMMENDED_CHANNELS = new Set(["feishu", "wecom", "dingtalk"]);
const CHANNEL_ORDER: Record<string, number> = { feishu: 0, wecom: 1, dingtalk: 2, weixin: 3 };

function shortChannelName(manifest: ChannelManifest): string {
  return manifest.name.replace(/（[^）]*）|\([^)]*\)/g, "").trim() || manifest.name;
}

function channelPill(status: ChannelStatus): {
  tone: "ok" | "warn" | "danger" | "neutral";
  dotClass: string;
  label: string;
} {
  if (!status.enabled) return { tone: "neutral", dotClass: "", label: "未连接" };
  if (status.connected) {
    if (status.auto_bind_pending && status.allowed_peers.length === 0) {
      return { tone: "warn", dotClass: "is-warn", label: "待发私聊绑定" };
    }
    return { tone: "ok", dotClass: "is-ok", label: "在线" };
  }
  if (status.last_error) return { tone: "danger", dotClass: "is-danger", label: "异常" };
  if (status.running) return { tone: "warn", dotClass: "is-warn", label: "连接中" };
  return { tone: "warn", dotClass: "is-warn", label: "未启动" };
}

function toDraft(manifest: ChannelManifest, config: Record<string, unknown>): Record<string, unknown> {
  const draft: Record<string, unknown> = { revision_id: config.revision_id };
  for (const field of manifest.config_schema) {
    const val = config[field.name];
    if (field.field_type === "secret") {
      draft[field.name] = "";
    } else if (field.field_type === "list") {
      draft[field.name] = Array.isArray(val) ? val.join(", ") : "";
    } else if (field.field_type === "boolean") {
      draft[field.name] = Boolean(val);
    } else if (field.field_type === "integer") {
      draft[field.name] = typeof val === "number" ? val : Number(field.default ?? 0);
    } else {
      draft[field.name] = typeof val === "string" ? val : String(field.default ?? "");
    }
  }
  return draft;
}

function buildCapabilityBadges(cid: string, cap: ChannelCapabilities): string[] {
  const tags: string[] = [
    cap.interactive_cards ? "交互卡片" : cid === "dingtalk" ? "Markdown 简报" : "纯文本编号指令",
  ];
  if (RECOMMENDED_CHANNELS.has(cid)) tags.push("文件/PDF 收发");
  if (cap.reply_quote) tags.push("引用追问");
  if (cap.qr_login) tags.push("一键扫码");
  if (cap.typing_indicator) tags.push("输入态提示");
  return tags;
}

function ChannelPanel({
  detail,
  onUpdated,
  onRefreshAll,
  compact = false,
}: {
  detail: ChannelDetail;
  onUpdated: (next: ChannelDetail) => void;
  onRefreshAll: () => void;
  compact?: boolean;
}) {
  const { manifest, config, status } = detail;
  const cid = manifest.id;
  const shortName = shortChannelName(manifest);
  const [draft, setDraft] = useState<Record<string, unknown>>(() => toDraft(manifest, config));
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [qrState, setQrState] = useState<QrLoginState | null>(null);
  const [advancedOpen, setAdvancedOpen] = useState(() => Boolean(status.last_error));
  const pollTokenRef = useRef(0);
  const configKey = JSON.stringify(config);
  const previousConfig = useRef(config);

  useEffect(() => {
    const previousDraft = toDraft(manifest, previousConfig.current);
    setDraft((current) => JSON.stringify(current) === JSON.stringify(previousDraft) ? toDraft(manifest, config) : current);
    previousConfig.current = config;
    // 轮询只更新未编辑的草稿，编辑中的草稿保留其读取版本。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [manifest.id, configKey]);

  useEffect(() => {
    return () => {
      pollTokenRef.current += 1;
    };
  }, []);

  const awaitingAutoBind = Boolean(status.auto_bind_pending) && status.allowed_peers.length === 0;
  const shouldAutoRefresh = (status.running && !status.connected) || awaitingAutoBind;

  useEffect(() => {
    if (!shouldAutoRefresh) return;
    let alive = true;
    const timer = window.setInterval(() => {
      void api<ChannelDetail>(`/channels/${cid}`)
        .then((next) => {
          if (alive) onUpdated(next);
        })
        .catch(() => undefined);
    }, 3000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [cid, shouldAutoRefresh, onUpdated]);

  async function saveConfig(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const payload: Record<string, unknown> = { revision_id: draft.revision_id };
      for (const field of manifest.config_schema) {
        if (field.field_type === "readonly") continue;
        const raw = draft[field.name];
        if (field.field_type === "secret") {
          const s = String(raw ?? "").trim();
          if (s) payload[field.name] = s;
        } else if (field.field_type === "list") {
          payload[field.name] = String(raw ?? "")
            .split(/[\s,，;；\n]+/)
            .map((v) => v.trim())
            .filter(Boolean);
        } else if (field.field_type === "integer") {
          payload[field.name] = Number(raw ?? field.default ?? 0);
        } else if (field.field_type === "boolean") {
          payload[field.name] = Boolean(raw);
        } else {
          payload[field.name] = String(raw ?? "").trim();
        }
      }
      const next = await api<ChannelDetail>(`/channels/${cid}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      onUpdated(next);
      setDraft(toDraft(manifest, next.config));
      setNotice("配置已保存并应用。");
    } catch (err) {
      setError(message(err));
      setAdvancedOpen(true);
    } finally {
      setBusy(false);
    }
  }

  async function runAction(path: "test" | "push-today") {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ message?: string; delivered?: number }>(`/channels/${cid}/${path}`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      setNotice(res.message || (path === "test" ? "已发送测试消息。" : `已推送 ${res.delivered ?? 0} 条。`));
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function allowRejected(peerId: string) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await api<ChannelDetail>(`/channels/${cid}/allow-peer`, {
        method: "POST",
        body: JSON.stringify({ peer_id: peerId }),
      });
      onUpdated(next);
      setNotice(`已将 ${peerId} 加入白名单。`);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function startQrLogin() {
    setBusy(true);
    setError("");
    setNotice("");
    const token = ++pollTokenRef.current;
    try {
      const state = await api<QrLoginState>(`/channels/${cid}/auth/qr`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      if (pollTokenRef.current !== token) return;
      setQrState(state);
      if (state.qr_id && state.status !== "confirmed") {
        void pollQr(state.qr_id, token);
      }
    } catch (err) {
      if (pollTokenRef.current === token) setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function pollQr(qrId: string, token: number) {
    while (pollTokenRef.current === token) {
      try {
        const res = await api<QrLoginState>(`/channels/${cid}/auth/qr/status?qr_id=${encodeURIComponent(qrId)}`);
        if (pollTokenRef.current !== token) break;
        setQrState(res);
        if (res.status === "confirmed") {
          pollTokenRef.current += 1;
          if (res.channel) onUpdated(res.channel);
          setNotice(res.message || "扫码授权成功。");
          break;
        }
        if (res.status === "expired" || res.status === "error") {
          pollTokenRef.current += 1;
          break;
        }
      } catch (err) {
        if (pollTokenRef.current !== token) break;
        setError(message(err));
        pollTokenRef.current += 1;
        break;
      }
      await new Promise((r) => setTimeout(r, 800));
    }
  }

  const pill = channelPill(status);
  const baseBoolFields = manifest.config_schema.filter(
    (f) => f.field_type === "boolean" && !f.name.startsWith("push_"),
  );
  const pushBoolFields = manifest.config_schema.filter(
    (f) => f.field_type === "boolean" && f.name.startsWith("push_"),
  );
  const limitField = manifest.config_schema.find((f) => f.name === "briefing_card_limit");
  const credentialFields = manifest.config_schema.filter(
    (f) => f.field_type !== "boolean" && f.name !== "briefing_card_limit",
  );
  const qrActive = Boolean(qrState && qrState.status !== "confirmed");
  const qrInProgress = qrState?.status === "wait" || qrState?.status === "scaned";
  const peerCount = status.allowed_peers.length;

  return (
    <form className="settings-panel workspace-form channel-panel-shell" onSubmit={saveConfig}>
      <div className="channel-header-row">
        <div>
          <div className="channel-header-title">
            <h2>{shortName}</h2>
            {RECOMMENDED_CHANNELS.has(cid) && <span className="channel-rec-badge">推荐</span>}
            <StatusPill tone={pill.tone}>{pill.label}</StatusPill>
          </div>
          <p className="workspace-note">{manifest.description}</p>
        </div>
        <div className="channel-caps">
          {buildCapabilityBadges(cid, manifest.capabilities).map((tag) => (
            <span key={tag} className="channel-cap-tag">
              {tag}
            </span>
          ))}
        </div>
      </div>

      {error && (
        <div role="alert" className="workspace-error">
          {error}
          <button type="button" className="workspace-btn" disabled={busy} onClick={async () => {
            if (!window.confirm("放弃当前编辑并重新读取通道配置？")) return;
            try {
              const next = await api<ChannelDetail>(`/channels/${cid}`);
              setDraft(toDraft(next.manifest, next.config));
              onUpdated(next);
              setError("");
            } catch (reason) { setError(message(reason)); }
          }}>重新读取配置</button>
        </div>
      )}
      {notice && (
        <p role="status" className="workspace-banner">
          {notice}
        </p>
      )}

      {/* 首屏连接焦点卡：未配置时引导扫码；已配置时把高频操作放到最前面 */}
      <div className={`channel-hero${status.configured ? "" : " is-unconfigured"}`}>
        {status.configured ? (
          <div className="channel-hero-top">
            <div className="channel-hero-summary">
              <strong>
                {status.connected
                  ? `${shortName}已在线，可直接收发简报、文件与 AI 对话`
                  : status.enabled
                    ? `${shortName}正在建立长连接…`
                    : `${shortName}凭证已保存（当前未启用）`}
              </strong>
              <span>
                {peerCount > 0
                  ? `已绑定 ${peerCount} 位私聊白名单用户 · ${status.dm_only ? "仅限私聊（安全模式）" : "允许群聊"}`
                  : "尚未绑定私聊账号，发一条私聊给机器人即可自动绑定"}
              </span>
            </div>
            <div className="workspace-actions">
              <button
                type="button"
                className="workspace-primary"
                disabled={busy || awaitingAutoBind}
                title={awaitingAutoBind ? `请先在手机${shortName}给机器人发一句「你好」自动绑定` : undefined}
                onClick={() => void runAction("test")}
              >
                发送测试消息
              </button>
              <button type="button" className="workspace-btn" disabled={busy || awaitingAutoBind} onClick={() => void runAction("push-today")}>
                立即推送今日简报
              </button>
              <button type="button" className="workspace-btn" disabled={busy} onClick={onRefreshAll}>
                刷新状态
              </button>
              {manifest.capabilities.qr_login && (
                <button
                  type="button"
                  className="channel-link-btn"
                  disabled={busy}
                  title="重新扫码可重新绑定或切换机器人"
                  onClick={() => void startQrLogin()}
                >
                  {qrInProgress ? "重新生成二维码" : "重新扫码"}
                </button>
              )}
            </div>
          </div>
        ) : (
          <>
            <div className="channel-hero-top">
              <div className="channel-hero-summary">
                <strong>用手机{shortName}扫一下，10 秒接通私人智库</strong>
                <span>无需手动进开发者后台配回调，支持在手机里收简报、传文件、随时与 AI 对话。</span>
              </div>
              <div className="workspace-actions">
                {manifest.capabilities.qr_login && (
                  <button type="button" className="workspace-primary" disabled={busy} onClick={() => void startQrLogin()}>
                    {qrInProgress ? "重新生成二维码" : `扫码连接${shortName}`}
                  </button>
                )}
                <button
                  type="button"
                  className="channel-link-btn"
                  onClick={() => setAdvancedOpen((prev) => !prev)}
                >
                  {advancedOpen ? "收起手动凭证" : "已有凭证？手动填写"}
                </button>
              </div>
            </div>
            {manifest.capabilities.qr_login && (
            <div className="channel-steps" aria-label="接入步骤">
              <span className="channel-step">
                <span className="channel-step-num">1</span>
                点击「扫码连接{shortName}」
              </span>
              <span>→</span>
              <span className="channel-step">
                <span className="channel-step-num">2</span>
                {cid === "weixin" ? "手机微信扫码确认授权" : `手机${shortName}扫码新建或选用已有机器人`}
              </span>
              <span>→</span>
              <span className="channel-step">
                <span className="channel-step-num">3</span>
                {cid === "weixin" ? "自动上线开始对话" : "给机器人发句「你好」自动绑定本人账号"}
              </span>
            </div>
            )}
          </>
        )}

        {qrActive && qrState && (
          <div className="channel-qr-stage">
            {qrState.qr_data_url && (
              <img src={qrState.qr_data_url} alt={`${shortName} 授权二维码`} className="channel-qr-img" />
            )}
            <div className="channel-qr-body">
              <p>{qrState.message}</p>
              <div className="workspace-actions">
                <button type="button" className="workspace-btn" disabled={busy} onClick={() => void startQrLogin()}>
                  刷新二维码
                </button>
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() => {
                    pollTokenRef.current += 1;
                    setQrState(null);
                  }}
                >
                  收起二维码
                </button>
              </div>
              {qrState.qr_url && (
                <div className="channel-qr-url">
                  <details>
                    <summary>查看原始授权链接</summary>
                    <code>{qrState.qr_url}</code>
                  </details>
                </div>
              )}
            </div>
          </div>
        )}

        {awaitingAutoBind && (
          <div className="channel-notice">
            最后一步：请在手机{shortName}给机器人发一句「你好」，系统会自动绑定你的 {manifest.peer_label}，绑定完成后即可正常收发。
          </div>
        )}

        {status.last_error && <small className="workspace-note">最近连接状态：{status.last_error}</small>}

        {status.last_rejected && (
          <div className="channel-rejected">
            <small>
              最近拦截：{manifest.peer_label}={status.last_rejected.peer_id || "-"}（{status.last_rejected.chat_type} ·{" "}
              {status.last_rejected.at}）
            </small>
            {status.last_rejected.peer_id && (
              <button
                type="button"
                className="workspace-btn"
                disabled={busy}
                onClick={() => void allowRejected(status.last_rejected!.peer_id)}
              >
                一键加入白名单
              </button>
            )}
          </div>
        )}
      </div>

      {/* 推送偏好区：直观 2x2 卡片 + 内联条数（引导页精简模式隐藏，默认已配好） */}
      {!compact && pushBoolFields.length > 0 && (
        <div className="channel-section">
          <div className="channel-section-head">
            <div>
              <h3>主动推送内容</h3>
              <small>发送时刻与安静时段请在顶部「主动推送」标签统一设置</small>
            </div>
            {limitField && (
              <label className="channel-inline-limit">
                <span>每日简报上限</span>
                <input
                  type="number"
                  min={limitField.min_value ?? 1}
                  max={limitField.max_value ?? 20}
                  value={Number(draft[limitField.name] ?? limitField.default ?? 5)}
                  onChange={(e) => setDraft({ ...draft, [limitField.name]: Number(e.target.value) })}
                />
                <span>条</span>
              </label>
            )}
          </div>

          <div className="channel-push-grid">
            {pushBoolFields.map((field) => {
              const checked = Boolean(draft[field.name]);
              const title = field.label.replace(/^主动推送：/, "");
              const desc = PUSH_DESCRIPTIONS[field.name] || "";
              return (
                <label key={field.name} className={`channel-push-card${checked ? " is-checked" : ""}`}>
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(e) => setDraft({ ...draft, [field.name]: e.target.checked })}
                  />
                  <span className="channel-push-card-text">
                    <strong>{title}</strong>
                    {desc && <span>{desc}</span>}
                  </span>
                </label>
              );
            })}
          </div>

          <div className="workspace-actions">
            <button type="submit" className="workspace-primary" disabled={busy}>
              保存设置
            </button>
          </div>
        </div>
      )}

      {/* 高级与手动凭证配置：默认折叠，避免首屏堆砌技术字段 */}
      <details
        className="channel-advanced"
        open={advancedOpen}
        onToggle={(e) => setAdvancedOpen((e.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>
          <span>高级设置与手动凭证配置（App ID / Secret / 白名单 / 开关）</span>
          <span>{advancedOpen ? "收起" : "展开"}</span>
        </summary>
        <div className="channel-advanced-body">
          <div className="channel-form-grid">
            {credentialFields.map((field) => {
              if (field.field_type === "readonly") {
                const cur = String(draft[field.name] ?? "");
                return (
                  <label key={field.name}>
                    <span className="channel-field-label">
                      <span>{field.label}</span>
                    </span>
                    <input value={cur || "（未获取）"} readOnly disabled />
                  </label>
                );
              }
              if (field.field_type === "secret") {
                const configured = Boolean(config[`${field.name}_configured`]);
                return (
                  <label key={field.name}>
                    <span className="channel-field-label">
                      <span>{field.label}</span>
                      <span className={`channel-field-badge${configured ? " is-ok" : ""}`}>
                        {configured ? "已配置" : "未配置"}
                      </span>
                    </span>
                    <input
                      type="password"
                      value={String(draft[field.name] ?? "")}
                      onChange={(e) => setDraft({ ...draft, [field.name]: e.target.value })}
                      placeholder={configured ? "••••••••（留空保持不变）" : field.placeholder}
                    />
                  </label>
                );
              }
              if (field.field_type === "integer") {
                return (
                  <label key={field.name}>
                    <span className="channel-field-label">
                      <span>{field.label}</span>
                    </span>
                    <input
                      type="number"
                      min={field.min_value ?? undefined}
                      max={field.max_value ?? undefined}
                      value={Number(draft[field.name] ?? field.default ?? 0)}
                      onChange={(e) => setDraft({ ...draft, [field.name]: Number(e.target.value) })}
                    />
                  </label>
                );
              }
              const isList = field.field_type === "list";
              return (
                <label key={field.name} className={isList ? "channel-field-wide" : undefined}>
                  <span className="channel-field-label">
                    <span>{field.label}</span>
                  </span>
                  <input
                    value={String(draft[field.name] ?? "")}
                    onChange={(e) => setDraft({ ...draft, [field.name]: e.target.value })}
                    placeholder={field.placeholder}
                  />
                  {field.help && <small>{field.help}</small>}
                </label>
              );
            })}
          </div>

          {baseBoolFields.length > 0 && (
            <div className="channel-checks">
              {baseBoolFields.map((field) => (
                <label key={field.name} className="settings-check">
                  <input
                    type="checkbox"
                    checked={Boolean(draft[field.name])}
                    onChange={(e) => setDraft({ ...draft, [field.name]: e.target.checked })}
                  />
                  <span>{field.label}</span>
                </label>
              ))}
            </div>
          )}

          <div className="workspace-actions">
            <button type="submit" className="workspace-primary" disabled={busy}>
              保存手动配置
            </button>
          </div>
        </div>
      </details>
    </form>
  );
}

export function ChannelsSettings({
  onConfiguredCountChange,
  compact = false,
}: {
  onConfiguredCountChange?: (count: number) => void;
  compact?: boolean;
} = {}) {
  const [channels, setChannels] = useState<ChannelDetail[]>([]);
  const [activeId, setActiveId] = useState("");
  const [error, setError] = useState("");

  const loadAll = useCallback(async () => {
    try {
      const res = await api<{ channels: ChannelDetail[] }>("/channels");
      const ordered = [...res.channels].sort(
        (a, b) => (CHANNEL_ORDER[a.manifest.id] ?? 99) - (CHANNEL_ORDER[b.manifest.id] ?? 99),
      );
      setChannels(ordered);
      setActiveId((prev) =>
        prev && ordered.some((c) => c.manifest.id === prev) ? prev : (ordered[0]?.manifest.id ?? ""),
      );
      setError("");
    } catch (e) {
      setError(message(e));
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  useEffect(() => {
    if (!onConfiguredCountChange) return;
    const count = channels.filter((c) => c.status.enabled && (c.status.configured || c.status.connected)).length;
    onConfiguredCountChange(count);
  }, [channels, onConfiguredCountChange]);

  const handleUpdated = useCallback((next: ChannelDetail) => {
    setChannels((prev) => prev.map((c) => (c.manifest.id === next.manifest.id ? next : c)));
  }, []);

  const active = channels.find((c) => c.manifest.id === activeId) ?? channels[0] ?? null;

  return (
    <div className="workspace-stack">
      {error && (
        <div role="alert" className="workspace-error">
          {error}
        </div>
      )}

      {channels.length > 0 && (
        <div className="channel-switcher-grid" role="tablist" aria-label="IM 通道切换">
          {channels.map((c) => {
            const pill = channelPill(c.status);
            const selected = active?.manifest.id === c.manifest.id;
            return (
              <button
                key={c.manifest.id}
                type="button"
                role="tab"
                aria-selected={selected}
                className={`channel-card-tab${selected ? " active" : ""}`}
                onClick={() => setActiveId(c.manifest.id)}
              >
                <span className="channel-card-tab-main">
                  <span className={`channel-tab-dot ${pill.dotClass}`} aria-hidden="true" />
                  <span className="channel-card-tab-name">{shortChannelName(c.manifest)}</span>
                  {RECOMMENDED_CHANNELS.has(c.manifest.id) && <span className="channel-rec-badge">推荐</span>}
                </span>
                <span className="channel-card-tab-state">{pill.label}</span>
              </button>
            );
          })}
        </div>
      )}

      {active ? (
        <ChannelPanel
          key={active.manifest.id}
          detail={active}
          onUpdated={handleUpdated}
          onRefreshAll={() => void loadAll()}
          compact={compact}
        />
      ) : (
        !error && <Empty>未发现已注册的 IM 通道插件。</Empty>
      )}
    </div>
  );
}
