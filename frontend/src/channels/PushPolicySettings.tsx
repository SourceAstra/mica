import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, date, message } from "../workspace/api";
import { Empty, StatusPill } from "../workspace/ui";
import "./channels.css";

type PushPolicy = {
  enabled: boolean;
  daily_time: string;
  skip_empty_daily: boolean;
  t0_min_score: number;
  t0_include_conflict: boolean;
  t0_daily_cap: number;
  inbox_time: string;
  weekly_weekday: number;
  weekly_time: string;
  quiet_start: string;
  quiet_end: string;
  timezone: string;
};

type DeliveryLogRow = {
  id: string;
  channel_id: string;
  peer_id: string;
  kind: string;
  ref_id: string;
  status: string;
  error: string;
  created_at: string;
};

const WEEKDAY_OPTIONS = [
  { value: 0, label: "每周一" },
  { value: 1, label: "每周二" },
  { value: 2, label: "每周三" },
  { value: 3, label: "每周四" },
  { value: 4, label: "每周五" },
  { value: 5, label: "每周六" },
  { value: 6, label: "每周日" },
];

const KIND_LABELS: Record<string, string> = {
  auto_daily: "每日简报",
  auto_t0: "T0 高优信号",
  auto_inbox: "待审收件箱",
  auto_weekly: "每周趋势复盘",
  push_today: "手动推简报",
  test: "测试消息",
};

const DEFAULT_POLICY: PushPolicy = {
  enabled: true,
  daily_time: "08:30",
  skip_empty_daily: true,
  t0_min_score: 8.0,
  t0_include_conflict: true,
  t0_daily_cap: 3,
  inbox_time: "18:00",
  weekly_weekday: 0,
  weekly_time: "09:00",
  quiet_start: "22:00",
  quiet_end: "08:00",
  timezone: "Asia/Shanghai",
};

export function PushPolicySettings() {
  const [policy, setPolicy] = useState<PushPolicy>(DEFAULT_POLICY);
  const [logs, setLogs] = useState<DeliveryLogRow[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const loadAll = useCallback(async () => {
    try {
      const [pRes, lRes] = await Promise.all([
        api<{ policy: PushPolicy }>("/channels/push-policy"),
        api<{ items: DeliveryLogRow[] }>("/channels/push-log"),
      ]);
      setPolicy(pRes.policy);
      setLogs(lRes.items);
      setError("");
    } catch (err) {
      setError(message(err));
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function savePolicy(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ policy: PushPolicy }>("/channels/push-policy", {
        method: "PUT",
        body: JSON.stringify(policy),
      });
      setPolicy(res.policy);
      setNotice("主动推送日程与防打扰规则已保存。");
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  async function runTickNow() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ sent: number; errors: number; skipped?: string }>("/channels/push-tick", {
        method: "POST",
        body: JSON.stringify({ force: true }),
      });
      await loadAll();
      setNotice(`已执行主动推送检查：发送 ${res.sent} 条，失败 ${res.errors} 条。`);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="workspace-stack">
      <form className="settings-panel workspace-form" onSubmit={savePolicy}>
        <div className="settings-block-heading">
          <div>
            <h2>主动推送日程与防打扰</h2>
            <p className="workspace-note">
              统一调度飞书与微信等已启用通道的主动下发节奏；具体推送哪些条目可在「即时通信」中按通道独立勾选，严格遵守 P01 隐私红线与去重幂等。
            </p>
          </div>
          <StatusPill tone={policy.enabled ? "ok" : "neutral"}>{policy.enabled ? "自动调度中" : "已暂停"}</StatusPill>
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

        <div className="channel-checks">
          <label className="settings-check">
            <input
              type="checkbox"
              checked={policy.enabled}
              onChange={(e) => setPolicy({ ...policy, enabled: e.target.checked })}
            />
            <span>启用后台定时与高优信号主动推送</span>
          </label>
          <label className="settings-check">
            <input
              type="checkbox"
              checked={policy.skip_empty_daily}
              onChange={(e) => setPolicy({ ...policy, skip_empty_daily: e.target.checked })}
            />
            <span>今日无新信号时跳过每日简报</span>
          </label>
          <label className="settings-check">
            <input
              type="checkbox"
              checked={policy.t0_include_conflict}
              onChange={(e) => setPolicy({ ...policy, t0_include_conflict: e.target.checked })}
            />
            <span>命中探针或智库冲突时触发实时推送</span>
          </label>
        </div>

        <div className="settings-fields">
          <label>
            每日简报发送时间
            <input
              type="time"
              value={policy.daily_time}
              onChange={(e) => setPolicy({ ...policy, daily_time: e.target.value })}
            />
          </label>
          <label>
            T0 实时触发最低评分
            <input
              type="number"
              min={6}
              max={10}
              step={0.5}
              value={policy.t0_min_score}
              onChange={(e) => setPolicy({ ...policy, t0_min_score: Number(e.target.value) })}
            />
          </label>
          <label>
            T0 每日实时推送上限（每通道）
            <input
              type="number"
              min={0}
              max={20}
              value={policy.t0_daily_cap}
              onChange={(e) => setPolicy({ ...policy, t0_daily_cap: Number(e.target.value) })}
            />
          </label>
          <label>
            待审收件箱提醒时间
            <input
              type="time"
              value={policy.inbox_time}
              onChange={(e) => setPolicy({ ...policy, inbox_time: e.target.value })}
            />
          </label>
          <label>
            每周趋势复盘日
            <select
              value={policy.weekly_weekday}
              onChange={(e) => setPolicy({ ...policy, weekly_weekday: Number(e.target.value) })}
            >
              {WEEKDAY_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            每周复盘发送时间
            <input
              type="time"
              value={policy.weekly_time}
              onChange={(e) => setPolicy({ ...policy, weekly_time: e.target.value })}
            />
          </label>
          <label>
            安静时段开始（不主动推消息）
            <input
              type="time"
              value={policy.quiet_start}
              onChange={(e) => setPolicy({ ...policy, quiet_start: e.target.value })}
            />
          </label>
          <label>
            安静时段结束
            <input
              type="time"
              value={policy.quiet_end}
              onChange={(e) => setPolicy({ ...policy, quiet_end: e.target.value })}
            />
          </label>
        </div>

        <div className="channel-footer workspace-actions">
          <button type="submit" className="workspace-primary" disabled={busy}>
            保存推送规则
          </button>
          <button type="button" className="workspace-btn" disabled={busy} onClick={() => void runTickNow()}>
            立即检查并推送一次
          </button>
          <button type="button" className="workspace-btn" disabled={busy} onClick={() => void loadAll()}>
            刷新记录
          </button>
        </div>
      </form>

      <section className="settings-panel workspace-form">
        <div className="settings-block-heading">
          <div>
            <h2>近期主动推送记录</h2>
            <p className="workspace-note">个人微信主动推送依赖近期微信私聊建立的会话上下文，若出现失败只需在微信给机器人发一句任意消息即可恢复。</p>
          </div>
        </div>
        {logs.length ? (
          <div className="workspace-stack">
            {logs.map((row) => (
              <div key={row.id} className="channel-rejected">
                <div className="workspace-fill">
                  <b>
                    {row.channel_id} · {KIND_LABELS[row.kind] || row.kind}
                  </b>
                  <small style={{ display: "block", color: "var(--muted)" }}>
                    {date(row.created_at)} · 对象 {row.peer_id}
                    {row.ref_id ? ` · ${row.ref_id}` : ""}
                  </small>
                  {row.error && (
                    <small style={{ display: "block", color: "#d94c4c" }}>
                      {row.error}
                    </small>
                  )}
                </div>
                <StatusPill tone={row.status === "ok" ? "ok" : "danger"}>
                  {row.status === "ok" ? "已送达" : "失败"}
                </StatusPill>
              </div>
            ))}
          </div>
        ) : (
          <Empty>暂无手机推送记录；达到设定时间或出现高优信号时将自动记录在此。</Empty>
        )}
      </section>
    </div>
  );
}
