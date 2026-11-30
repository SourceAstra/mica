import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, message } from "./api";

type WorkerField = {
  key: string;
  group: string;
  label: string;
  unit: string;
  min: number;
  max: number;
  default: number;
  description: string;
};
type WorkerRecord = {
  revision_id: string;
  value: Record<string, number>;
  fields: WorkerField[];
};

export function WorkerSettings({ onChanged }: { onChanged: () => void }) {
  const [saved, setSaved] = useState<WorkerRecord | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [reload, setReload] = useState(0);

  const apply = (config: WorkerRecord) => {
    setSaved(config);
    setValues(Object.fromEntries(config.fields.map((field) => [field.key, String(config.value[field.key])])));
  };

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    void api<WorkerRecord>("/settings/workers", { signal: controller.signal })
      .then((config) => { if (!controller.signal.aborted) apply(config); })
      .catch((e) => { if (!controller.signal.aborted) setError(message(e)); });
    return () => controller.abort();
  }, [reload]);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!saved || busy) return;
    setError("");
    setNotice("");
    const value = { ...saved.value };
    for (const field of saved.fields) {
      const number = Number(values[field.key]);
      if (!values[field.key]?.trim() || !Number.isInteger(number) || number < field.min || number > field.max) {
        setError(`${field.label}须为${field.min}至${field.max}的整数。`);
        return;
      }
      value[field.key] = number;
    }
    setBusy(true);
    try {
      apply(await api<WorkerRecord>("/settings/workers", {
        method: "PUT", body: JSON.stringify({ revision_id: saved.revision_id, value }),
      }));
      setNotice("后台参数已保存，后续任务按新参数执行；轮询等待时间已重新计算。");
      onChanged();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  if (!saved) return error
    ? <p className="workspace-error" role="alert">{error} <button type="button" onClick={() => setReload((n) => n + 1)}>重试</button></p>
    : <p role="status">正在读取后台参数…</p>;

  const dirty = saved.fields.some((field) => values[field.key] !== String(saved.value[field.key]));
  const groups = [...new Set(saved.fields.map((field) => field.group))];
  return (
    <form className="settings-panel workspace-form" onSubmit={save} noValidate>
      <h2>后台任务参数</h2>
      <p className="workspace-note">调整后台处理节奏、送达与知识摘要规模。默认值沿用当前行为；已生成的摘要保持原有内容，重新生成时使用新参数。</p>
      {groups.map((group, index) => <details className="settings-search-details" key={group} open={index === 0 ? true : undefined}>
        <summary>{group}</summary>
        <div className="workspace-form">
          <div className="workspace-two">
            {saved.fields.filter((field) => field.group === group).map((field) => <label key={field.key}>
              {field.label}（{field.unit}）
              <input type="number" required min={field.min} max={field.max} step={1} value={values[field.key] ?? ""} disabled={busy}
                onChange={(e) => setValues((current) => ({ ...current, [field.key]: e.target.value }))} />
              <small>{field.min}–{field.max} {field.unit} · 默认 {field.default}{field.description ? ` · ${field.description}` : ""}</small>
            </label>)}
          </div>
        </div>
      </details>)}
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      <div className="workspace-actions">
        <button className="workspace-primary" disabled={busy || !dirty}>{busy ? "保存中…" : "保存后台参数"}</button>
        <button className="workspace-btn" type="button" disabled={busy} onClick={() => { setNotice(""); setReload((n) => n + 1); }}>重新读取</button>
        <button className="workspace-btn" type="button" disabled={busy} onClick={() => setValues(Object.fromEntries(saved.fields.map((field) => [field.key, String(field.default)])))}>填入默认值</button>
      </div>
    </form>
  );
}
