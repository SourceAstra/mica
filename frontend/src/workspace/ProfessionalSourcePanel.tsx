import { useState } from "react";
import { Database, KeyRound } from "lucide-react";
import type { LicensedAdapter, ProfessionalSources } from "./types";

export type ProfessionalSourceInput = {
  adapter: LicensedAdapter;
  domain: string;
  topic: string;
  interval_hours: number;
};

type Props = {
  data: ProfessionalSources;
  domains: string[];
  initialDomain?: string;
  initialAdapter?: LicensedAdapter;
  busy: boolean;
  onRegister: (input: ProfessionalSourceInput) => void;
  onSetKey: (adapter: LicensedAdapter, key: string, token: string) => void;
  onClearKey: (adapter: LicensedAdapter) => void;
  onClose: () => void;
};

export function ProfessionalSourcePanel({
  data, domains, initialDomain, initialAdapter, busy, onRegister, onSetKey, onClearKey, onClose,
}: Props) {
  const presetFor = (value: string) =>
    data.presets.find((preset) => preset.domain === value || preset.aliases.includes(value));
  const [domain, setDomain] = useState(initialDomain || domains[0] || data.presets[0]?.domain || "未分类");
  const [topic, setTopic] = useState(() => presetFor(domain)?.topic || "");
  const [providerId, setProviderId] = useState(initialAdapter);
  const [showKey, setShowKey] = useState(Boolean(initialAdapter));
  const [apiKey, setApiKey] = useState("");
  const [token, setToken] = useState("");
  const [interval, setInterval] = useState<number | "">(24);
  const preset = presetFor(domain);
  const available = data.providers.filter((provider) =>
    !preset || preset.adapters.includes(provider.adapter) || provider.adapter === initialAdapter);
  const provider = available.find((item) => item.adapter === providerId) || available[0];
  const activeDomains = [...new Set([...domains, ...(!preset ? [domain] : [])])];
  const categories = [...new Set(data.presets.map((item) => item.category))];

  const resetKeyInputs = () => {
    setApiKey("");
    setToken("");
  };

  return (
    <section className="discovery-source-form professional-source-panel" aria-label="添加专业数据库">
      <header className="professional-source-head">
        <div>
          <h3><Database size={17} aria-hidden="true" /> 专业数据库</h3>
          <p className="workspace-note">选择领域和数据库，用建议检索式建立题录订阅。试采或启用后会使用供应商额度。</p>
        </div>
        <button type="button" className="workspace-btn" disabled={busy} onClick={onClose}>关闭</button>
      </header>
      <div className="professional-source-layout">
        <form className="workspace-form" onSubmit={(event) => {
          event.preventDefault();
          if (provider && topic.trim() && interval !== "") {
            onRegister({ adapter: provider.adapter, domain, topic: topic.trim(), interval_hours: interval });
          }
        }}>
          <div className="workspace-two">
            <label>收录到
              <select value={domain} disabled={busy} onChange={(e) => {
                const next = e.target.value;
                setDomain(next);
                setTopic(presetFor(next)?.topic || "");
                resetKeyInputs();
              }}>
                <optgroup label="当前关注领域">
                  {activeDomains.map((name) => <option key={name}>{name}</option>)}
                </optgroup>
                {categories.map((category) => (
                  <optgroup key={category} label={category}>
                    {data.presets.filter((item) => item.category === category && !activeDomains.includes(item.domain))
                      .map((item) => <option key={item.id}>{item.domain}</option>)}
                  </optgroup>
                ))}
              </select>
            </label>
            <label>数据库
              <select value={provider?.adapter || ""} disabled={busy} onChange={(e) => {
                setProviderId(e.target.value as LicensedAdapter);
                resetKeyInputs();
              }}>
                {available.map((item) => (
                  <option key={item.adapter} value={item.adapter}>{item.title}</option>
                ))}
              </select>
            </label>
          </div>
          <label>检索主题或布尔表达式
            <textarea value={topic} onChange={(e) => setTopic(e.target.value)} rows={2} maxLength={500}
              required disabled={busy} placeholder="例如 data center networks OR congestion control" />
            <small>从领域预设起步，也可以换成自己跟踪的课题。</small>
          </label>
          <div className="professional-source-register">
            <label>采集间隔（小时）
              <input type="number" min={1} max={720} required disabled={busy} value={interval}
                onChange={(e) => setInterval(e.target.value === "" ? "" : e.target.valueAsNumber)} />
            </label>
            <button type="submit" className="workspace-primary" disabled={busy || !provider || !topic.trim()}>
              {provider?.key_configured ? "登记待试采" : "登记待配置"}
            </button>
          </div>
        </form>
        {provider && (
          <aside className="professional-source-access" aria-label="数据库凭据">
            <div className="professional-source-access-head">
              <strong><KeyRound size={15} aria-hidden="true" /> 数据库凭据</strong>
              <span className={provider.key_configured ? "workspace-pill" : "workspace-pill workspace-pill-warn"}>
                {provider.key_configured ? "已保存 Key" : "缺少 Key"}
              </span>
            </div>
            <p className="workspace-note">{provider.access}</p>
            <a href={provider.documentation} target="_blank" rel="noreferrer">查看供应商 API 说明 ↗</a>
            {showKey ? (
              <form className="workspace-form professional-key-form" onSubmit={(event) => {
                event.preventDefault();
                if (!apiKey.trim()) return;
                onSetKey(provider.adapter, apiKey.trim(), token.trim());
                resetKeyInputs();
                setShowKey(false);
              }}>
                <label>API Key
                  <input type="password" autoComplete="new-password" spellCheck={false} value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)} required disabled={busy} />
                </label>
                {provider.accepts_institution_token && (
                  <label>机构令牌（选填）
                    <input type="password" autoComplete="new-password" spellCheck={false}
                      value={token} onChange={(e) => setToken(e.target.value)} disabled={busy} />
                  </label>
                )}
                <div className="discovery-source-actions">
                  <button type="submit" className="workspace-primary" disabled={busy || !apiKey.trim()}>保存 Key</button>
                  <button type="button" className="workspace-btn" disabled={busy} onClick={() => { setShowKey(false); resetKeyInputs(); }}>
                    收起
                  </button>
                </div>
              </form>
            ) : (
              <div className="discovery-source-actions">
                <button type="button" className="workspace-btn" disabled={busy} onClick={() => setShowKey(true)}>
                  {provider.key_configured ? "更新 Key" : "配置 Key"}
                </button>
                {provider.key_configured && (
                  <button type="button" className="workspace-btn" disabled={busy} onClick={() => onClearKey(provider.adapter)}>
                    清除 Key 并停用
                  </button>
                )}
              </div>
            )}
          </aside>
        )}
      </div>
      <p className="workspace-note professional-source-state">保存 Key 后，在列表中试采。获得条目后，可按来源启用或停用。</p>
    </section>
  );
}
