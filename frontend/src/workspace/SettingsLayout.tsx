import { ChevronDown, ChevronRight } from "lucide-react";
import type { NumberDraft, NumberField } from "./modelPool";
import { settingsLocation, settingsTabs } from "./routes";
import type { SettingsTab } from "./routes";

const groups = [...new Set(settingsTabs.map((tab) => tab.group))];

export function SettingsNavigation({ active, onChange }: {
  active: SettingsTab;
  onChange: (tab: SettingsTab) => void;
}) {
  const activeInAdvanced = settingsTabs.some((tab) => tab.group === "高级" && tab.id === active);

  const renderLinks = (group: string) =>
    settingsTabs.filter((tab) => tab.group === group).map((tab) => (
      <a key={tab.id} href={settingsLocation(tab.id)} aria-current={tab.id === active ? "page" : undefined}
        onClick={(event) => {
          if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          onChange(tab.id);
        }}>
        {tab.label}
        {tab.id === active && <ChevronRight size={15} aria-hidden="true" />}
      </a>
    ));

  return (
    <>
      <nav className="settings-navigation" aria-label="设置分类">
        {groups.map((group) => group === "高级" ? (
          <details key={group} className="settings-navigation-group settings-navigation-advanced" open={activeInAdvanced || undefined}>
            <summary>
              <span>{group}</span>
              <ChevronDown size={14} aria-hidden="true" />
            </summary>
            {renderLinks(group)}
          </details>
        ) : (
          <div key={group} className="settings-navigation-group">
            <p>{group}</p>
            {renderLinks(group)}
          </div>
        ))}
      </nav>
      <label className="settings-category">
        设置分类
        <select value={active} onChange={(event) => {
          const tab = settingsTabs.find((entry) => entry.id === event.target.value);
          if (tab) onChange(tab.id);
        }}>
          {groups.map((group) => (
            <optgroup key={group} label={group}>
              {settingsTabs.filter((tab) => tab.group === group).map((tab) => (
                <option key={tab.id} value={tab.id}>{tab.label}</option>
              ))}
            </optgroup>
          ))}
        </select>
      </label>
    </>
  );
}

export function SettingsSaveBar({ busy, dirty, label, notice, error, onSave, onReset }: {
  busy: boolean;
  dirty: boolean;
  label: string;
  notice?: string;
  error?: string;
  onSave?: () => void;
  onReset?: () => void;
}) {
  return (
    <div className={`settings-savebar${dirty ? " is-dirty" : ""}`}>
      <div className="settings-savebar-message">
        {error ? <p role="alert" className="settings-savebar-error">{error}</p>
          : <p role="status">{busy ? "正在保存…" : dirty ? "有未保存的修改" : notice || "设置已保存"}</p>}
      </div>
      <div className="settings-savebar-actions">
        {dirty && onReset && <button type="button" className="workspace-btn" disabled={busy} onClick={onReset}>撤销修改</button>}
        <button type={onSave ? "button" : "submit"} className="workspace-primary" disabled={busy || !dirty} onClick={onSave}>
          {busy ? "保存中…" : label}
        </button>
      </div>
    </div>
  );
}

export function NumberInputs<K extends string>({ fields, values, drafts, disabled, onChange }: {
  fields: NumberField<K>[];
  values: Partial<Record<K, number>>;
  drafts: NumberDraft<K> | undefined;
  disabled: boolean;
  onChange: (key: K, value: string) => void;
}) {
  return fields.map(({ key, label, inherit, hint }) => {
    const value = values[key] ?? "";
    return (
      <label key={key}>
        {label}
        <input inputMode="numeric" disabled={disabled} placeholder={inherit ? "跟随模型" : undefined}
          value={drafts?.[key] ?? (inherit && value === 0 ? "" : value)}
          onChange={(event) => onChange(key, event.target.value)} />
        {hint && <small>{hint}</small>}
      </label>
    );
  });
}
