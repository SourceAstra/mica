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

function channelPill(status: ChannelStatus): {
  tone: "ok" | "warn" | "danger" | "neutral";
  dotClass: string;
  label: string;
} {
  if (!status.enabled) return { tone: "neutral", dotClass: "", label: "未启用" };
  if (status.connected) return { tone: "ok", dotClass: "is-ok", label: "在线" };
  if (status.last_error) return { tone: "danger", dotClass: "is-danger", label: "异常" };
  if (status.running) return { tone: "warn", dotClass: "is-warn", label: "连接中" };
  return { tone: "warn", dotClass: "is-warn", label: "未启动" };
}

function toDraft(manifest: ChannelManifest, config: Record<string, unknown>): Record<string, unknown> {
  const draft: Record<string, unknown> = {};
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

function buildCapabilityBadges(cap: ChannelCapabilities): string[] {
  const tags: string[] = [cap.interactive_cards ? "交互卡片" : "编号指令 [1]..[N]"];
  if (cap.reply_quote) tags.push("引用追问");
  if (cap.qr_login) tags.push("扫码授权");
  if (cap.typing_indicator) tags.push("输入态提示");
  return tags;
}

function ChannelPanel({
  detail,
  onUpdated,
  onRefreshAll,
}: {
  detail: ChannelDetail;
  onUpdated: (next: ChannelDetail) => void;
  onRefreshAll: () => void;
}) {
  const { manifest, config, status } = detail;
  const cid = manifest.id;
  const [draft, setDraft] = useState<Record<string, unknown>>(() => toDraft(manifest, config));
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [qrState, setQrState] = useState<QrLoginState | null>(null);
  const pollActiveRef = useRef(false);

  useEffect(() => {
    setDraft(toDraft(manifest, config));
  }, [manifest, config]);

  useEffect(() => {
    return () => {
      pollActiveRef.current = false;
    };
  }, []);

  async function saveConfig(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const payload: Record<string, unknown> = {};
      for (const field of manifest.config_schema) {
        if (field.field_type === "readonly") continue;
        const val = draft[field.name];
        if (field.field_type === "secret") {
          const s = typeof val === "string" ? val.trim() : "";
          if (s) payload[field.name] = s;
        } else if (field.field_type === "integer") {
          payload[field.name] = Number(val);
        } else {
          payload[field.name] = val;
        }
      }
      const next = await api<ChannelDetail>(`/channels/${cid}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      onUpdated(next);
      setNotice(`${manifest.name}配置已保存并应用。`);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function runAction(kind: "test" | "push-today") {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ peer_id: string; message_id?: string; limit?: number }>(`/channels/${cid}/${kind}`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      setNotice(
        kind === "test"
          ? `测试消息已发送至 ${res.peer_id}。`
          : `已向 ${res.peer_id} 推送今日简报（上限 ${res.limit ?? 5} 条）。`,
      );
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
      setNotice(`已将 ${peerId} 加入私聊白名单。`);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function startQrLogin() {
    pollActiveRef.current = false;
    setError("");
    setNotice("");
    setBusy(true);
    try {
      const init = await api<QrLoginState>(`/channels/${cid}/auth/qr`, {
        method: "POST",
        body: JSON.stringify({}),
      });
      setQrState(init);
      pollActiveRef.current = true;
      void pollLoop(init.qr_id);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function pollLoop(qrId: string) {
    while (pollActiveRef.current) {
      try {
        const res = await api<QrLoginState>(`/channels/${cid}/auth/qr/status?qr_id=${encodeURIComponent(qrId)}`);
        if (!pollActiveRef.current) break;
        setQrState(res);
        if (res.status === "confirmed") {
          pollActiveRef.current = false;
          if (res.channel) onUpdated(res.channel);
          setNotice(res.message || "扫码授权成功。");
          break;
        }
        if (res.status === "expired" || res.status === "error") {
          pollActiveRef.current = false;
          break;
        }
      } catch (err) {
        if (!pollActiveRef.current) break;
        setError(message(err));
        pollActiveRef.current = false;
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
  const inputFields = manifest.config_schema.filter((f) => f.field_type !== "boolean");
  const qrInProgress = qrState?.status === "wait" || qrState?.status === "scaned";

  return (
    <form className="settings-panel workspace-form" onSubmit={saveConfig}>
      <div className="settings-block-heading">
        <div>
          <h2>{manifest.name}</h2>
          <p className="workspace-note">{manifest.description}</p>
        </div>
        <StatusPill tone={pill.tone}>{pill.label}</StatusPill>
      </div>

      <div className="channel-caps">
        {buildCapabilityBadges(manifest.capabilities).map((tag) => (
          <span key={tag} className="channel-cap-tag">
            {tag}
          </span>
        ))}
      </div>

      {error && (
        <div role="alert" className="workspace-error">
          {error}
        </div>
      )}
      {notice && (
        <p role="status" className="workspace-banner">
          {notice}
        </p>
      )}

      {manifest.capabilities.qr_login && (
        <div className="channel-qr-box">
          {qrState && qrState.status !== "confirmed" && qrState.qr_data_url && (
            <img src={qrState.qr_data_url} alt={`${manifest.name} 授权二维码`} className="channel-qr-img" />
          )}
          <div className="channel-qr-body">
            <p>
              {qrState && qrState.status !== "confirmed"
                ? qrState.message
                : status.configured
                  ? "已完成微信扫码绑定；若登录态过期可在此重新扫码授权。"
                  : "首次接入无需手动配置密钥，点击右侧按钮后使用手机微信扫码确认即可。"}
            </p>
            <div className="workspace-actions">
              <button type="button" className="workspace-primary" disabled={busy} onClick={() => void startQrLogin()}>
                {qrInProgress ? "重新生成二维码" : status.configured ? "重新扫码授权" : "扫码连接（生成二维码）"}
              </button>
              {qrState && qrState.status !== "confirmed" && qrState.status !== "expired" && (
                <button
                  type="button"
                  className="workspace-btn"
                  onClick={() => {
                    pollActiveRef.current = false;
                    setQrState(null);
                  }}
                >
                  收起二维码
                </button>
              )}
            </div>
            {qrState && qrState.status !== "confirmed" && qrState.qr_url && (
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

      <div className="settings-fields">
        {inputFields.map((field) => {
          if (field.field_type === "readonly") {
            const cur = String(draft[field.name] ?? "");
            return (
              <label key={field.name}>
                {field.label}
                <input value={cur || "（未获取）"} readOnly disabled />
              </label>
            );
          }
          if (field.field_type === "secret") {
            const configured = Boolean(config[`${field.name}_configured`]);
            return (
              <label key={field.name}>
                {field.label}（{configured ? "已配置，留空保持不变" : "未配置"}）
                <input
                  type="password"
                  value={String(draft[field.name] ?? "")}
                  onChange={(e) => setDraft({ ...draft, [field.name]: e.target.value })}
                  placeholder={configured ? "••••••••（留空不改）" : field.placeholder}
                />
              </label>
            );
          }
          if (field.field_type === "integer") {
            return (
              <label key={field.name}>
                {field.label}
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
              {field.label}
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

      {pushBoolFields.length > 0 && (
        <div className="channel-subsection">
          <p className="channel-subsection-title">本通道主动推送内容（发送时刻与安静时段请在「主动推送」标签配置）</p>
          <div className="channel-checks">
            {pushBoolFields.map((field) => (
              <label key={field.name} className="settings-check">
                <input
                  type="checkbox"
                  checked={Boolean(draft[field.name])}
                  onChange={(e) => setDraft({ ...draft, [field.name]: e.target.checked })}
                />
                <span>{field.label.replace(/^主动推送：/, "")}</span>
              </label>
            ))}
          </div>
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

      <div className="channel-footer workspace-actions">
        <button type="submit" className="workspace-primary" disabled={busy}>
          保存配置
        </button>
        <button type="button" className="workspace-btn" disabled={busy} onClick={() => void runAction("test")}>
          发送测试消息
        </button>
        <button type="button" className="workspace-btn" disabled={busy} onClick={() => void runAction("push-today")}>
          立即推送今日简报
        </button>
        <button type="button" className="workspace-btn" disabled={busy} onClick={onRefreshAll}>
          刷新状态
        </button>
      </div>
    </form>
  );
}

export function ChannelsSettings({
  onConfiguredCountChange,
}: {
  onConfiguredCountChange?: (count: number) => void;
} = {}) {
  const [channels, setChannels] = useState<ChannelDetail[]>([]);
  const [activeId, setActiveId] = useState("");
  const [error, setError] = useState("");

  const loadAll = useCallback(async () => {
    try {
      const res = await api<{ channels: ChannelDetail[] }>("/channels");
      setChannels(res.channels);
      setActiveId((prev) =>
        prev && res.channels.some((c) => c.manifest.id === prev) ? prev : (res.channels[0]?.manifest.id ?? ""),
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

  function handleUpdated(next: ChannelDetail) {
    setChannels((prev) => prev.map((c) => (c.manifest.id === next.manifest.id ? next : c)));
  }

  const active = channels.find((c) => c.manifest.id === activeId) ?? channels[0] ?? null;

  return (
    <div className="workspace-stack">
      {error && (
        <div role="alert" className="workspace-error">
          {error}
        </div>
      )}

      {channels.length > 0 && (
        <div className="channel-switcher-bar">
          <div className="v5-segmented" role="tablist" aria-label="IM 通道插件切换">
            {channels.map((c) => {
              const pill = channelPill(c.status);
              const selected = active?.manifest.id === c.manifest.id;
              return (
                <button
                  key={c.manifest.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  className={`channel-tab-btn${selected ? " active" : ""}`}
                  onClick={() => setActiveId(c.manifest.id)}
                >
                  <span className={`channel-tab-dot ${pill.dotClass}`} aria-hidden="true" />
                  <span>{c.manifest.name}</span>
                </button>
              );
            })}
          </div>
          <small className="workspace-note">已加载 {channels.length} 个 IM 插件</small>
        </div>
      )}

      {active ? (
        <ChannelPanel
          key={active.manifest.id}
          detail={active}
          onUpdated={handleUpdated}
          onRefreshAll={() => void loadAll()}
        />
      ) : (
        !error && <Empty>未发现已注册的 IM 通道插件。</Empty>
      )}
    </div>
  );
}
