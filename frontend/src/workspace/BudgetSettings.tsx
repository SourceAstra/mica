import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ShieldAlert, ShieldCheck } from "lucide-react";
import { api, message } from "./api";
import { formatCny } from "./ModelTokenUsage";

type BudgetRecord = {
  revision_id: string;
  budget: {
    day: string;
    model: { used: number; cap: number };
    search: { used: number; cap: number };
    feed: { used: number; cap: number };
    cost: { used: number; cap: number; saved: number; currency: string };
  };
};
type Limits = { model: string; search: string; feed: string };
type BudgetKey = keyof Limits;
const keys = [
  ["model", "模型调用"],
  ["search", "搜索"],
  ["feed", "公开来源抓取"],
] as const;

const costPresets = [
  { value: 1, label: "¥1" },
  { value: 2, label: "¥2" },
  { value: 5, label: "¥5" },
  { value: 10, label: "¥10" },
  { value: 20, label: "¥20" },
  { value: 50, label: "¥50" },
  { value: 0, label: "不限" },
] as const;

export function BudgetSettings({ onSaved }: { onSaved: () => void }) {
  const [saved, setSaved] = useState<BudgetRecord | null>(null);
  const [limits, setLimits] = useState<Limits>({ model: "", search: "", feed: "" });
  const [costCap, setCostCap] = useState("0");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);

  const adopt = (record: BudgetRecord) => {
    setSaved(record);
    setLimits({
      model: String(record.budget.model.cap),
      search: String(record.budget.search.cap),
      feed: String(record.budget.feed.cap),
    });
    setCostCap(String(record.budget.cost?.cap ?? 0));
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
      setError("请求次数预算必须是非负安全整数。");
      return;
    }
    const rawCost = costCap.trim();
    const parsedCost = Number(rawCost);
    if (!/^\d+(?:\.\d{1,2})?$/.test(rawCost) || !Number.isFinite(parsedCost) || parsedCost < 0 || parsedCost > 100000) {
      setError("每日模型费用上限须为 0 至 100000 的数字（最多两位小数，0 表示不限）。");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = await api<BudgetRecord>("/settings/budgets", {
        method: "PUT",
        body: JSON.stringify({
          revision_id: saved.revision_id,
          limits: { ...parsed, cost: parsedCost },
        }),
      });
      adopt(next);
      setNotice("每日预算与费用上限已保存。");
      onSaved();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  if (!saved) {
    return (
      <section className="settings-panel workspace-form">
        <h2>每日预算</h2>
        {error ? (
          <>
            <p className="workspace-error" role="alert">{error}</p>
            <button type="button" className="workspace-btn" onClick={() => setReload((value) => value + 1)}>重新加载</button>
          </>
        ) : <p className="workspace-note" role="status">正在加载每日预算…</p>}
      </section>
    );
  }

  const cost = saved.budget.cost ?? { used: 0, cap: 0, saved: 0, currency: "CNY" };
  const costRatio = cost.cap > 0 ? Math.min(1, cost.used / cost.cap) : 0;
  const costTone: "ok" | "warn" | "danger" | "neutral" =
    cost.cap <= 0 ? "neutral" : cost.used >= cost.cap ? "danger" : costRatio >= 0.8 ? "warn" : "ok";
  const remaining = cost.cap > 0 ? Math.max(0, cost.cap - cost.used) : 0;

  return (
    <form className="settings-panel workspace-form" onSubmit={save}>
      <div className="workspace-toolbar">
        <div className="workspace-fill">
          <h2>每日预算与费用保护</h2>
          <p className="workspace-note">按 UTC 统计 · {saved.budget.day}。到达费用上限或次数上限后将暂停对应请求。</p>
        </div>
      </div>

      <div className={`cost-guard-card tone-${costTone}`}>
        <div className="cost-guard-head">
          <div className="cost-guard-amount">
            <span className="cost-guard-label">每日模型费用限额（本地护栏）</span>
            <div className="cost-guard-figures">
              <strong title={formatCny(cost.used, true)}>{formatCny(cost.used)}</strong>
              <span className="cost-guard-cap">
                {cost.cap > 0 ? `/ 已设上限 ${formatCny(cost.cap)}` : "· 当前不限金额"}
              </span>
            </div>
          </div>
          <span className={`cost-guard-badge tone-${costTone}`}>
            {costTone === "danger" ? <ShieldAlert size={13} aria-hidden="true" /> : <ShieldCheck size={13} aria-hidden="true" />}
            {costTone === "neutral" && "未限制金额"}
            {costTone === "ok" && `剩余 ${formatCny(remaining)}`}
            {costTone === "warn" && `接近上限 · 剩余 ${formatCny(remaining)}`}
            {costTone === "danger" && "已触达上限 · 新调用已拦截"}
          </span>
        </div>

        {cost.cap > 0 && (
          <div className="cost-progress-track">
            <div className={`cost-progress-fill tone-${costTone}`} style={{ width: `${Math.max(cost.used > 0 ? 2 : 0, Math.round(costRatio * 100))}%` }} />
          </div>
        )}

        <div className="budget-cost-editor">
          <div className="budget-presets" role="group" aria-label="每日费用快捷上限">
            {costPresets.map((preset) => {
              const active = Number(costCap) === preset.value && costCap.trim() !== "";
              return (
                <button
                  key={preset.value}
                  type="button"
                  className="budget-preset-pill"
                  aria-pressed={active}
                  disabled={busy}
                  onClick={() => setCostCap(String(preset.value))}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>
          <label className="budget-cost-input">
            每日模型费用上限（¥ 元 / 天，0 = 不限）
            <input
              type="number"
              required
              min={0}
              max={100000}
              step="0.01"
              inputMode="decimal"
              disabled={busy}
              value={costCap}
              onChange={(event) => setCostCap(event.target.value)}
            />
          </label>
        </div>

        <p className="workspace-note">
          今日缓存命中已节省 {formatCny(cost.saved)}。超出设定金额后，工作区对话、简报、筛选与后台复盘都会被自动拦截。
        </p>
      </div>

      <dl className="settings-budget" aria-label="UTC 统计日次数用量">
        {keys.map(([key, label]) => {
          const item = saved.budget[key];
          return (
            <div key={key}>
              <dt>{label}</dt>
              <dd>{item.used} <small>/ {item.cap}</small></dd>
              <progress aria-label={`${label}用量`} value={item.used} max={Math.max(1, item.cap)} />
            </div>
          );
        })}
      </dl>

      <div className="workspace-two">
        {keys.map(([key, label]) => (
          <label key={key}>{label}每日次数上限
            <input
              type="number"
              required
              min={0}
              step={1}
              inputMode="numeric"
              disabled={busy}
              value={limits[key]}
              onChange={(event) => setLimits((current) => ({ ...current, [key]: event.target.value }))}
            />
          </label>
        ))}
      </div>

      <div className="workspace-actions">
        <button className="workspace-primary" disabled={busy}>{busy ? "保存中…" : "保存每日预算"}</button>
        {error && (
          <button type="button" className="workspace-btn" disabled={busy} onClick={() => setReload((value) => value + 1)}>
            重新加载
          </button>
        )}
      </div>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
    </form>
  );
}
