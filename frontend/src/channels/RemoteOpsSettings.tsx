import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { api, message } from "../workspace/api";
import { Empty, StatusPill } from "../workspace/ui";

type RegisteredService = {
  name: string;
  label: string;
  unit: string;
};

type DiscoveredService = {
  unit: string;
  name: string;
  label: string;
  scope: "user" | "system";
  running: boolean;
  recommended: boolean;
};

type OpsPolicy = {
  enabled: boolean;
  allow_reboot: boolean;
  services: RegisteredService[];
};

export function RemoteOpsSettings() {
  const [enabled, setEnabled] = useState(false);
  const [allowReboot, setAllowReboot] = useState(false);
  const [services, setServices] = useState<RegisteredService[]>([]);
  const [discovered, setDiscovered] = useState<DiscoveredService[]>([]);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [svcFilter, setSvcFilter] = useState("");
  const [customUnit, setCustomUnit] = useState("");
  const [customLabel, setCustomLabel] = useState("");

  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const loadAll = useCallback(async () => {
    try {
      const [opsRes, svcRes] = await Promise.all([
        api<{ policy: OpsPolicy }>("/channels/ops-policy"),
        api<{ items: DiscoveredService[] }>("/channels/ops-services").catch(() => ({ items: [] })),
      ]);
      setEnabled(Boolean(opsRes.policy.enabled));
      setAllowReboot(Boolean(opsRes.policy.allow_reboot));
      setServices(opsRes.policy.services || []);
      setDiscovered(svcRes.items || []);
      setError("");
    } catch (e) {
      setError(message(e));
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const filteredDiscovered = useMemo(() => {
    const q = svcFilter.trim().toLowerCase();
    if (!q) return discovered;
    return discovered.filter((d) =>
      `${d.label} ${d.name} ${d.unit}`.toLowerCase().includes(q),
    );
  }, [discovered, svcFilter]);

  function toggleService(item: DiscoveredService, checked: boolean) {
    setServices((prev) => {
      if (checked) {
        if (prev.some((s) => s.unit === item.unit)) return prev;
        return [...prev, { name: item.name, label: item.label, unit: item.unit }];
      }
      return prev.filter((s) => s.unit !== item.unit);
    });
  }

  function addCustomService() {
    const unit = customUnit.trim();
    if (!unit) return;
    if (services.some((s) => s.unit === unit)) {
      setCustomUnit("");
      setCustomLabel("");
      return;
    }
    setServices((prev) => [...prev, { name: "", label: customLabel.trim() || unit, unit }]);
    setCustomUnit("");
    setCustomLabel("");
  }

  async function saveOpsPolicy(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ policy: OpsPolicy }>("/channels/ops-policy", {
        method: "PUT",
        body: JSON.stringify({ enabled, allow_reboot: allowReboot, services }),
      });
      setEnabled(Boolean(res.policy.enabled));
      setAllowReboot(Boolean(res.policy.allow_reboot));
      setServices(res.policy.services || []);
      setNotice(
        res.policy.enabled
          ? "手机远程运维设置已保存（高危动作通过飞书/微信触发时需 60 秒验证码二次确认）。"
          : "已关闭手机远程运维总开关，飞书/微信将不再响应宿主机诊断与启停重启指令。",
      );
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  const pillTone = !enabled ? "neutral" : allowReboot ? "warn" : "ok";
  const pillLabel = !enabled ? "已关闭" : allowReboot ? "已开启（含重启授权）" : "已开启";
  const selectedUnits = new Set(services.map((s) => s.unit));

  return (
    <form className="settings-panel workspace-form" onSubmit={saveOpsPolicy}>
      <div className="settings-block-heading">
        <div>
          <h2>手机远程运维（总开关 · 60 秒二次确认）</h2>
          <p className="workspace-note">
            控制飞书/微信白名单用户能否执行宿主机体检、已勾选程序启停重启与主机重启；关闭总开关后仅允许对话配置 Mica 自身与查知识，完全隔离宿主机操作。
          </p>
        </div>
        <StatusPill tone={pillTone}>{pillLabel}</StatusPill>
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

      <div className="workspace-stack">
        <label className="settings-check">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => setEnabled(e.target.checked)}
          />
          <span>
            <b>启用手机远程运维总开关</b>（控制体检、本机程序管理与电脑重启）
          </span>
        </label>

        <label className="settings-check" style={{ opacity: enabled ? 1 : 0.55 }}>
          <input
            type="checkbox"
            disabled={!enabled}
            checked={allowReboot}
            onChange={(e) => setAllowReboot(e.target.checked)}
          />
          <span>允许通过飞书/微信远程重启本机电脑（强制 60 秒 4 位验证码二次确认）</span>
        </label>
      </div>

      {!enabled && (
        <small className="workspace-note">
          当前总开关处于关闭状态；开启后下方白名单与主机体检等运维指令才会生效（不影响对话切换模型与远程访问配置）。
        </small>
      )}

      <div
        className="workspace-stack"
        style={{
          paddingTop: 12,
          borderTop: "1px solid var(--line)",
          opacity: enabled ? 1 : 0.55,
        }}
      >
        <div className="workspace-row">
          <b className="workspace-fill" style={{ fontSize: "0.9rem" }}>
            允许管理的本机程序（{services.length}）
          </b>
          <button
            type="button"
            className="workspace-btn"
            disabled={!enabled}
            onClick={() => setPickerOpen((v) => !v)}
          >
            {pickerOpen ? "收起本机程序列表" : `展开本机程序列表（已发现 ${discovered.length} 个）`}
          </button>
        </div>

        {services.length ? (
          <div className="workspace-stack">
            {services.map((svc) => (
              <div
                key={svc.unit}
                className="workspace-row"
                style={{
                  padding: "8px 12px",
                  border: "1px solid var(--line)",
                  borderRadius: 8,
                  background: "var(--field)",
                }}
              >
                <div className="workspace-fill">
                  <b>{svc.label}</b>{" "}
                  <small style={{ color: "var(--muted)" }}>
                    · 可说「{svc.label} 状态 / 重启 {svc.name}」 · {svc.unit}
                  </small>
                </div>
                <button
                  type="button"
                  className="workspace-btn"
                  disabled={!enabled}
                  onClick={() => setServices((prev) => prev.filter((x) => x.unit !== svc.unit))}
                >
                  移除
                </button>
              </div>
            ))}
          </div>
        ) : (
          <Empty>尚未勾选任何软件；展开本机程序列表直接勾选即可（如 AnyDesk、Ollama 等）。</Empty>
        )}

        {pickerOpen && enabled && (
          <div
            className="workspace-stack"
            style={{
              padding: 12,
              border: "1px solid var(--line)",
              borderRadius: 10,
              background: "var(--field)",
            }}
          >
            <input
              value={svcFilter}
              onChange={(e) => setSvcFilter(e.target.value)}
              placeholder="输入关键词快速筛选，如 anydesk / ollama / clash / docker…"
            />
            <div
              className="workspace-stack"
              style={{ maxHeight: 260, overflowY: "auto", paddingRight: 4 }}
            >
              {filteredDiscovered.length ? (
                filteredDiscovered.map((item) => {
                  const checked = selectedUnits.has(item.unit);
                  return (
                    <label
                      key={item.unit}
                      className="settings-check"
                      style={{ width: "100%", justifyContent: "space-between" }}
                    >
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={(e) => toggleService(item, e.target.checked)}
                        />
                        <span>{item.label}</span>
                        <small style={{ color: "var(--muted)" }}>({item.unit})</small>
                      </span>
                      <StatusPill tone={item.running ? "ok" : "neutral"}>
                        {item.running ? "运行中" : "未运行"}
                      </StatusPill>
                    </label>
                  );
                })
              ) : (
                <small className="workspace-note">未匹配到相关本机服务。</small>
              )}
            </div>

            <details style={{ marginTop: 4 }}>
              <summary style={{ cursor: "pointer", fontSize: "0.82rem", color: "var(--muted)" }}>
                列表中没有？手动添加其他服务名（可选）
              </summary>
              <div className="settings-fields" style={{ marginTop: 8 }}>
                <label>
                  显示名称
                  <input
                    value={customLabel}
                    onChange={(e) => setCustomLabel(e.target.value)}
                    placeholder="如 EasyTier 组网"
                  />
                </label>
                <label>
                  systemd 服务名
                  <input
                    value={customUnit}
                    onChange={(e) => setCustomUnit(e.target.value)}
                    placeholder="如 system:easytier.service 或 user:mica.service"
                  />
                </label>
              </div>
              <div className="workspace-actions" style={{ marginTop: 8 }}>
                <button type="button" className="workspace-btn" onClick={addCustomService}>
                  添加到列表
                </button>
              </div>
            </details>
          </div>
        )}
      </div>

      <div className="workspace-actions" style={{ paddingTop: 14, borderTop: "1px solid var(--line)" }}>
        <button type="submit" className="workspace-primary" disabled={busy}>
          保存运维设置
        </button>
        <button type="button" className="workspace-btn" disabled={busy} onClick={() => void loadAll()}>
          刷新列表
        </button>
      </div>
    </form>
  );
}
