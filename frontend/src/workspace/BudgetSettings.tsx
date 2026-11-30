import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, message } from "./api";

type BudgetRecord = {
  revision_id: string;
  budget: {
    day: string;
    model: { used: number; cap: number };
    search: { used: number; cap: number };
    feed: { used: number; cap: number };
  };
};
type Limits = { model: string; search: string; feed: string };
type BudgetKey = keyof Limits;
const keys = [
  ["model", "模型调用"],
  ["search", "搜索"],
  ["feed", "公开来源抓取"],
] as const;

export function BudgetSettings({ onSaved }: { onSaved: () => void }) {
  const [saved, setSaved] = useState<BudgetRecord | null>(null);
  const [limits, setLimits] = useState<Limits>({ model: "", search: "", feed: "" });
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);

  const adopt = (record: BudgetRecord) => {
    setSaved(record);
    setLimits({ model: String(record.budget.model.cap), search: String(record.budget.search.cap), feed: String(record.budget.feed.cap) });
  };

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    api<BudgetRecord>("/settings/budgets", { signal: controller.signal }).then(adopt).catch((err) => {
      if (!controller.signal.aborted) setError(message(err));
    });
    return () => controller.abort();
  }, [reload]);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!saved) return;
    const parsed = Object.fromEntries(keys.map(([key]) => [key, Number(limits[key])])) as Record<BudgetKey, number>;
    if (keys.some(([key]) => !/^\d+$/.test(limits[key]) || !Number.isSafeInteger(parsed[key]) || parsed[key] < 0)) {
      setError("预算必须是非负安全整数。");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await api<BudgetRecord>("/settings/budgets", {
        method: "PUT",
        body: JSON.stringify({ revision_id: saved.revision_id, limits: parsed }),
      });
      adopt(next);
      setNotice("每日预算已保存。");
      onSaved();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  if (!saved) return <section className="settings-panel workspace-form">
    <h2>每日预算</h2>
    {error ? <><p className="workspace-error" role="alert">{error}</p><button type="button" className="workspace-btn" onClick={() => setReload((value) => value + 1)}>重新加载</button></>
      : <p className="workspace-note" role="status">正在加载每日预算…</p>}
  </section>;

  return <form className="settings-panel workspace-form" onSubmit={save}>
    <div className="workspace-toolbar">
      <div className="workspace-fill"><h2>每日预算</h2>
        <p className="workspace-note">按 UTC 统计 · {saved.budget.day}。设为 0 将暂停该类业务请求。</p>
      </div>
    </div>
    <dl className="settings-budget" aria-label="UTC 统计日用量">
      {keys.map(([key, label]) => {
        const item = saved.budget[key];
        return <div key={key}><dt>{label}</dt><dd>{item.used} <small>/ {item.cap}</small></dd>
          <progress aria-label={`${label}用量`} value={item.used} max={Math.max(1, item.cap)} /></div>;
      })}
    </dl>
    <div className="workspace-two">
      {keys.map(([key, label]) => <label key={key}>{label}每日上限
        <input type="number" required min={0} step={1} inputMode="numeric" disabled={busy} value={limits[key]}
          onChange={(event) => setLimits((current) => ({ ...current, [key]: event.target.value }))} />
      </label>)}
    </div>
    <div className="workspace-actions">
      <button className="workspace-primary" disabled={busy}>{busy ? "保存中…" : "保存每日预算"}</button>
      {error && <button type="button" className="workspace-btn" disabled={busy} onClick={() => setReload((value) => value + 1)}>重新加载</button>}
    </div>
    {error && <p className="workspace-error" role="alert">{error}</p>}
    {notice && <p className="workspace-banner" role="status">{notice}</p>}
  </form>;
}
