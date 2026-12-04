import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { api, message } from "../workspace/api";
import { StatusPill } from "../workspace/ui";

type RemoteAccessConfig = {
  enabled: boolean;
  mode: "off" | "private_cidr";
  bind_ip: string;
  bind_port: number;
  allowed_cidrs: string[];
  public_base_url: string;
  service_unit: string;
};

type DetectedPrivateIp = {
  iface: string;
  ip: string;
  cidr: string;
};

type RemoteAccessStatus = {
  enabled: boolean;
  mode: string;
  state: string;
  error: string;
  bind_ip: string;
  bind_port: number;
  allowed_cidrs: string[];
  public_base_url: string;
  service_unit: string;
  service_state: string;
  service_error: string;
  detected_ips: DetectedPrivateIp[];
};

type DiscoveredService = {
  unit: string;
  name: string;
  label: string;
};

function remoteStatusPill(status: RemoteAccessStatus | null): {
  tone: "ok" | "warn" | "danger" | "neutral";
  label: string;
} {
  if (!status || !status.enabled) return { tone: "neutral", label: "仅本机" };
  if (status.state === "listening") return { tone: "ok", label: "私有网卡已就绪" };
  if (status.state === "waiting_interface") return { tone: "warn", label: "等待虚拟网卡" };
  if (status.state === "misconfigured") return { tone: "danger", label: "配置不完整" };
  return { tone: "neutral", label: status.state || "已停用" };
}

export function RemoteAccessSettings() {
  const [remoteEnabled, setRemoteEnabled] = useState(false);
  const [bindIp, setBindIp] = useState("");
  const [bindPort, setBindPort] = useState(8961);
  const [cidrsText, setCidrsText] = useState("10.126.126.0/24");
  const [baseUrl, setBaseUrl] = useState("");
  const [serviceUnit, setServiceUnit] = useState("");
  const [remoteStatus, setRemoteStatus] = useState<RemoteAccessStatus | null>(null);
  const [discovered, setDiscovered] = useState<DiscoveredService[]>([]);

  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const loadRemote = useCallback(async () => {
    try {
      const [remoteRes, svcRes] = await Promise.all([
        api<{ config: RemoteAccessConfig; status: RemoteAccessStatus }>("/remote-access"),
        api<{ items: DiscoveredService[] }>("/channels/ops-services").catch(() => ({ items: [] })),
      ]);
      const r = remoteRes.config;
      setRemoteEnabled(r.enabled);
      setBindIp(r.bind_ip);
      setBindPort(r.bind_port);
      setCidrsText(r.allowed_cidrs.length ? r.allowed_cidrs.join(", ") : "10.126.126.0/24");
      setBaseUrl(r.public_base_url);
      setServiceUnit(r.service_unit || "");
      setRemoteStatus(remoteRes.status);
      setDiscovered(svcRes.items || []);
    } catch (e) {
      setError(message(e));
    }
  }, []);

  useEffect(() => {
    void loadRemote();
  }, [loadRemote]);

  const networkSuggestions = useMemo(
    () =>
      discovered.filter((d) =>
        /(easytier|tailscale|zerotier|clash|mihomo|vpn|tunnel)/i.test(`${d.name} ${d.label} ${d.unit}`),
      ),
    [discovered],
  );

  async function saveRemote(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ config: RemoteAccessConfig; status: RemoteAccessStatus }>("/remote-access", {
        method: "PUT",
        body: JSON.stringify({
          enabled: remoteEnabled,
          mode: remoteEnabled ? "private_cidr" : "off",
          bind_ip: bindIp,
          bind_port: Number(bindPort) || 8961,
          allowed_cidrs: cidrsText,
          public_base_url: baseUrl,
          service_unit: serviceUnit,
        }),
      });
      setRemoteEnabled(res.config.enabled);
      setBindIp(res.config.bind_ip);
      setBindPort(res.config.bind_port);
      setCidrsText(res.config.allowed_cidrs.join(", "));
      setBaseUrl(res.config.public_base_url);
      setServiceUnit(res.config.service_unit || "");
      setRemoteStatus(res.status);
      const notes = [res.status.error, res.status.service_error].filter(Boolean);
      setNotice(notes.length ? `设置已保存（${notes.join("；")}）` : "EasyTier 私有远程访问设置已更新。");
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  async function restartRemote() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ config: RemoteAccessConfig; status: RemoteAccessStatus }>("/remote-access/restart", {
        method: "POST",
        body: JSON.stringify({}),
      });
      setRemoteStatus(res.status);
      const notes = [res.status.error, res.status.service_error].filter(Boolean);
      setNotice(notes.length ? `已重启远程访问（${notes.join("；")}）` : "已重启远程访问桥接及联动服务。");
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  const remotePill = remoteStatusPill(remoteStatus);

  return (
    <form className="settings-panel workspace-form" onSubmit={saveRemote}>
      <div className="settings-block-heading">
        <div>
          <h2>手机私有访问（A2 EasyTier 加密组网）</h2>
          <p className="workspace-note">
            不暴露公网端口，仅绑定本机虚拟网卡 IP 并校验来访私有 CIDR；开启/重启/关闭远程访问时可自动联动 EasyTier 服务。
          </p>
        </div>
        <StatusPill tone={remotePill.tone}>{remotePill.label}</StatusPill>
      </div>

      <details className="settings-search-details">
        <summary>EasyTier 安装指南</summary>
        <div className="workspace-form workspace-note">
          <p>
            下载站 <a href="https://easytier.cn/guide/download.html" target="_blank" rel="noreferrer">easytier.cn/guide/download.html</a>
            （先点「Github 加速」再下载）。三端必须用<b>同一个网络名称 + 网络密钥</b>；建议虚拟 IP：Linux .1、手机 .2、Windows .3。
          </p>
          <ul>
            <li><b>Windows x86_64</b>：GUI exe 安装包，图形界面填网络名称/密钥即可入网。</li>
            <li><b>macOS</b>：GUI dmg（安装后终端执行 <code>xattr -c /Applications/easytier-gui.app</code> 解除隔离）。</li>
            <li>
              <b>Linux</b>：命令行 CLI zip，装 <code>easytier-core</code> 后注册 systemd 服务，服务名示例{" "}
              <code>system:easytier-core.service</code>；启动参数需含{" "}
              <code>--network-name … --network-secret … --ipv4 10.126.126.1 --peers udp://public.easytier.top:11010</code>。
            </li>
            <li><b>Android</b>：arm64 apk，虚拟 IP 填 10.126.126.2，对端可留空。</li>
          </ul>
        </div>
      </details>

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

      <label className="settings-check">
        <input
          type="checkbox"
          checked={remoteEnabled}
          onChange={(e) => setRemoteEnabled(e.target.checked)}
        />
        <span>启用 EasyTier 单网卡私有访问</span>
      </label>

      <div className="settings-fields">
        <label>
          虚拟网卡 IP（bind_ip）
          <input
            value={bindIp}
            onChange={(e) => setBindIp(e.target.value)}
            placeholder="如 10.126.126.1"
          />
        </label>
        <label>
          监听端口
          <input
            type="number"
            min={1024}
            max={65535}
            value={bindPort}
            onChange={(e) => setBindPort(Number(e.target.value))}
          />
        </label>
        <label>
          允许访问网段（CIDR，逗号分隔）
          <input
            value={cidrsText}
            onChange={(e) => setCidrsText(e.target.value)}
            placeholder="10.126.126.0/24"
          />
        </label>
        <label>
          网页工作区基址（public_base_url）
          <input
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="留空则按 http://bind_ip:port 自动生成"
          />
        </label>
        <label style={{ gridColumn: "1 / -1" }}>
          联动组网服务（可选，仅限本机修改）
          <input
            value={serviceUnit}
            onChange={(e) => setServiceUnit(e.target.value)}
            placeholder="留空不联动；安装 EasyTier 后可选或填写如 system:easytier.service"
          />
        </label>
      </div>

      {networkSuggestions.length > 0 && (
        <div className="workspace-actions">
          <small className="workspace-note">快选已探测组网/代理服务：</small>
          {serviceUnit && (
            <button type="button" className="workspace-btn" onClick={() => setServiceUnit("")}>
              取消联动
            </button>
          )}
          {networkSuggestions.map((entry) => (
            <button
              key={entry.unit}
              type="button"
              className="workspace-btn"
              onClick={() => setServiceUnit(entry.unit)}
            >
              {entry.label}
            </button>
          ))}
        </div>
      )}

      {remoteStatus && remoteStatus.detected_ips.length > 0 && (
        <div className="workspace-actions">
          <small className="workspace-note">本机私网地址快填：</small>
          {remoteStatus.detected_ips.map((entry) => (
            <button
              key={`${entry.iface}-${entry.ip}`}
              type="button"
              className="workspace-btn"
              onClick={() => {
                setBindIp(entry.ip);
                setCidrsText(entry.cidr);
                setBaseUrl(`http://${entry.ip}:${bindPort}`);
              }}
            >
              {entry.iface}: {entry.ip}
            </button>
          ))}
        </div>
      )}

      {remoteStatus?.service_unit && (
        <small className="workspace-note">
          联动服务 {remoteStatus.service_unit} 状态：{remoteStatus.service_state || "-"}
          {remoteStatus.service_error ? `（${remoteStatus.service_error}）` : ""}
        </small>
      )}
      {remoteStatus?.error && <small className="workspace-note">{remoteStatus.error}</small>}

      <div className="workspace-actions" style={{ paddingTop: 14, borderTop: "1px solid var(--line)" }}>
        <button type="submit" className="workspace-primary" disabled={busy}>
          保存私有访问设置
        </button>
        <button type="button" className="workspace-btn" disabled={busy || !remoteEnabled} onClick={() => void restartRemote()}>
          重启远程服务
        </button>
        <button type="button" className="workspace-btn" disabled={busy} onClick={() => void loadRemote()}>
          刷新状态
        </button>
      </div>
    </form>
  );
}
