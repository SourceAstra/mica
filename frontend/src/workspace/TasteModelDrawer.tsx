import { useEffect, useState } from "react";
import { Lock, Plus, RefreshCw, ShieldCheck, Trash2, Unlock, X } from "lucide-react";
import { api, message } from "./api";
import type { EditorialRule, TasteModel } from "./types";

const SIGNAL_TYPE_LABELS: Record<string, string> = {
  breaking_change: "重大变更",
  benchmark: "实测对比",
  deep_dive: "深度复盘",
  contradiction: "认知冲突",
  trend: "前沿演进",
};

export function TasteModelDrawer({
  close,
  onUpdated,
}: {
  close: () => void;
  onUpdated: (revision: number) => void;
}) {
  const [taste, setTaste] = useState<TasteModel | null>(null);
  const [rules, setRules] = useState<EditorialRule[]>([]);
  const [newPolarity, setNewPolarity] = useState<"prefer" | "suppress">("prefer");
  const [newText, setNewText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const forgetConcept = async (concept: string) => {
    if (!taste || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ taste: TasteModel }>("/taste-model/concepts/forget", {
        method: "POST",
        body: JSON.stringify({ revision: taste.revision, concept }),
      });
      setTaste(res.taste);
      setNotice(`已遗忘概念「${concept}」。`);
      onUpdated(res.taste.revision);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const load = () => {
    setError("");
    api<{ taste: TasteModel }>("/taste-model")
      .then((res) => {
        setTaste(res.taste);
        setRules(res.taste.editorial_rules || []);
      })
      .catch((e) => setError(message(e)));
  };

  useEffect(() => {
    load();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [close]);

  const saveRules = async (nextRules: EditorialRule[], tip: string) => {
    if (!taste) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ taste: TasteModel }>("/taste-model/rules", {
        method: "PUT",
        body: JSON.stringify({ revision: taste.revision, rules: nextRules }),
      });
      setTaste(res.taste);
      setRules(res.taste.editorial_rules);
      setNotice(tip);
      onUpdated(res.taste.revision);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const evolveNow = async () => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ taste: TasteModel }>("/taste-model/evolve", {
        method: "POST",
        body: "{}",
      });
      setTaste(res.taste);
      setRules(res.taste.editorial_rules);
      setNotice(`已重新提炼画像（rev.${res.taste.revision}）。`);
      onUpdated(res.taste.revision);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const addRule = () => {
    const clean = newText.trim();
    if (!clean) return;
    const next: EditorialRule[] = [
      ...rules,
      {
        id: crypto.randomUUID(),
        polarity: newPolarity,
        text: clean,
        evidence: "用户显式设定",
        locked: true,
      },
    ];
    setNewText("");
    void saveRules(next, "已添加并锁定新筛选条款。");
  };

  return (
    <div className="v5-backdrop" onClick={close}>
      <section
        className="v5-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="AI 对我的认知画像"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="v5-drawer-head">
          <div>
            <div className="v5-eyebrow">LIVING TASTE MODEL · REV.{taste?.revision ?? "-"}</div>
            <h2 style={{ margin: "0 0 4px", fontSize: 21 }}>AI 对我的认知画像</h2>
            <p style={{ margin: 0, fontSize: 12.5, color: "var(--v5-muted)" }}>
              基于近 30 天 {taste?.signal_count_30d ?? 0} 次行为信号自动演化 · 仅本机计算
            </p>
          </div>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="button" className="v5-btn" disabled={busy} onClick={evolveNow}>
              <RefreshCw size={14} aria-hidden="true" /> 重新提炼
            </button>
            <button type="button" className="v5-btn" onClick={close} aria-label="关闭抽屉">
              <X size={15} aria-hidden="true" />
            </button>
          </div>
        </div>

        <div
          style={{
            padding: "9px 12px",
            borderRadius: 9,
            background: "var(--v5-mica-soft)",
            border: "1px solid var(--v5-mica-border)",
            fontSize: 12.5,
            color: "var(--v5-mica-strong)",
            display: "flex",
            gap: 8,
            alignItems: "center",
          }}
        >
          <ShieldCheck size={16} style={{ flex: "none" }} />
          <span>
            <strong>隐私守恒（P01）</strong>：所有 <code>local_only</code> 文档与私有约束仅留在本地。外发给筛选模型的仅为下方的脱敏公开主题权重与偏好条款。
          </span>
        </div>

        {error && <p className="workspace-error" role="alert">{error}</p>}
        {notice && <p className="workspace-banner" role="status">{notice}</p>}

        <div>
          <div className="workspace-cardhead" style={{ marginBottom: 6 }}>
            <h3 style={{ margin: 0, fontSize: 14 }}>1. 动态主题关注度与深度底线（已知不降热度）</h3>
            <span className="v5-badge neutral">探索槽配额 {Math.round((taste?.exploration_quota ?? 0.1) * 100)}%</span>
          </div>
          <div className="workspace-card" style={{ padding: "12px 14px", display: "flex", flexDirection: "column", gap: 10 }}>
            {(taste?.topics || []).slice(0, 6).map((t) => {
              const pct = Math.round(t.affinity * 100);
              const arrow = t.trend === "up" ? "↑" : t.trend === "down" ? "↓" : "";
              return (
                <div key={t.name}>
                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12.5, marginBottom: 4, gap: 8 }}>
                    <strong>{t.name}</strong>
                    <span className="v5-tabular" style={{ color: pct < 25 ? "var(--v5-danger)" : "var(--v5-mica-strong)" }}>
                      热度 {pct}% {arrow} · 底线：<strong>{t.depth_label}</strong>
                    </span>
                  </div>
                  <div className="v5-progress-track">
                    <div
                      className="v5-progress-fill"
                      style={{
                        width: `${pct}%`,
                        background: pct < 25 ? "var(--v5-danger)" : "var(--v5-mica)",
                      }}
                    />
                  </div>
                </div>
              );
            })}
            {!taste?.topics?.length && <p className="workspace-note">暂无主题统计，反馈几条信号后将自动建立。</p>}
          </div>
        </div>

        <div>
          <div className="workspace-cardhead" style={{ marginBottom: 6 }}>
            <h3 style={{ margin: 0, fontSize: 14 }}>2. AI 学到的细粒度概念与形态偏好（越用越懂你）</h3>
          </div>
          <div className="workspace-card" style={{ padding: "12px 14px", display: "flex", flexDirection: "column", gap: 10 }}>
            {(() => {
              const entries = Object.entries(taste?.concept_weights || {});
              const preferred = entries
                .filter(([, v]) => v.score >= 0.08)
                .sort((a, b) => b[1].score - a[1].score)
                .slice(0, 12);
              const suppressed = entries
                .filter(([, v]) => v.score <= -0.08)
                .sort((a, b) => a[1].score - b[1].score)
                .slice(0, 10);
              const typeEntries = Object.entries(taste?.signal_type_weights || {})
                .filter(([, v]) => Math.abs(v.score) >= 0.08)
                .sort((a, b) => b[1].score - a[1].score);
              if (!preferred.length && !suppressed.length && !typeEntries.length) {
                return (
                  <p className="workspace-note" style={{ margin: 0 }}>
                    当你点击「收入智库 / 一键开写 / 已知 / 剔除」后，系统会精确拆解技术概念权重，不会因单篇剔除误伤整个领域。
                  </p>
                );
              }
              return (
                <>
                  {preferred.length > 0 && (
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                      <span style={{ fontSize: 12.5, color: "var(--v5-muted)" }}>偏好概念：</span>
                      {preferred.map(([term, val]) => (
                        <span key={term} className="v5-badge mica v5-tabular">
                          {term} +{Math.round(val.score * 100)}%
                          <button
                            type="button"
                            onClick={() => void forgetConcept(term)}
                            aria-label={`移除偏好概念 ${term}`}
                            style={{ background: "none", border: 0, color: "inherit", padding: "0 0 0 3px", cursor: "pointer" }}
                          >
                            ×
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                  {suppressed.length > 0 && (
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                      <span style={{ fontSize: 12.5, color: "var(--v5-muted)" }}>自动降噪：</span>
                      {suppressed.map(([term, val]) => (
                        <span key={term} className="v5-badge danger v5-tabular">
                          {term} {Math.round(val.score * 100)}%
                          <button
                            type="button"
                            onClick={() => void forgetConcept(term)}
                            aria-label={`解除降噪概念 ${term}`}
                            style={{ background: "none", border: 0, color: "inherit", padding: "0 0 0 3px", cursor: "pointer" }}
                          >
                            ×
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                  {typeEntries.length > 0 && (
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                      <span style={{ fontSize: 12.5, color: "var(--v5-muted)" }}>信息形态偏好：</span>
                      {typeEntries.map(([st, val]) => (
                        <span key={st} className={`v5-badge ${val.score >= 0 ? "info" : "neutral"} v5-tabular`}>
                          {SIGNAL_TYPE_LABELS[st] || st} {val.score >= 0 ? "+" : ""}
                          {Math.round(val.score * 100)}%
                        </span>
                      ))}
                    </div>
                  )}
                </>
              );
            })()}
          </div>
        </div>

        <div>
          <div className="workspace-cardhead" style={{ marginBottom: 6 }}>
            <h3 style={{ margin: 0, fontSize: 14 }}>3. AI 学到的筛选准则（可编辑 / 锁定优先）</h3>
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 7 }}>
            {rules.map((rule) => (
              <div key={rule.id} className="v5-rule-item">
                <div style={{ minWidth: 0 }}>
                  <p style={{ margin: "0 0 2px", fontSize: 12.5 }}>
                    <span className={`v5-badge ${rule.polarity === "prefer" ? "mica" : "danger"}`} style={{ marginRight: 6 }}>
                      {rule.polarity === "prefer" ? "优先保留" : "自动降噪"}
                    </span>
                    {rule.text}
                  </p>
                  <small style={{ color: "var(--v5-muted)", fontSize: 11 }}>{rule.evidence}</small>
                </div>
                <div style={{ display: "flex", gap: 5, flex: "none" }}>
                  <button
                    type="button"
                    className={`v5-btn ${rule.locked ? "soft" : ""}`}
                    style={{ padding: "3px 8px", fontSize: 11 }}
                    disabled={busy}
                    onClick={() =>
                      void saveRules(
                        rules.map((r) => (r.id === rule.id ? { ...r, locked: !r.locked } : r)),
                        rule.locked ? "已解除条款锁定。" : "已锁定条款，后台演化将优先保留。",
                      )
                    }
                  >
                    {rule.locked ? <Lock size={12} /> : <Unlock size={12} />}
                    {rule.locked ? "已锁定" : "锁定"}
                  </button>
                  <button
                    type="button"
                    className="v5-btn"
                    style={{ padding: "3px 7px" }}
                    disabled={busy}
                    aria-label="删除条款"
                    onClick={() =>
                      void saveRules(
                        rules.filter((r) => r.id !== rule.id),
                        "已删除筛选条款。",
                      )
                    }
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              </div>
            ))}
          </div>

          <div style={{ display: "flex", gap: 6, marginTop: 8 }}>
            <select
              value={newPolarity}
              onChange={(e) => setNewPolarity(e.target.value as "prefer" | "suppress")}
              style={{ borderRadius: 8, border: "1px solid var(--v5-line)", background: "var(--v5-field)", padding: "5px 8px", fontSize: 12.5 }}
            >
              <option value="prefer">优先保留</option>
              <option value="suppress">自动降噪</option>
            </select>
            <input
              value={newText}
              onChange={(e) => setNewText(e.target.value)}
              placeholder="补充一条明确偏好，例如：优先包含压测延迟数据"
              maxLength={240}
              style={{ flex: 1, borderRadius: 8, border: "1px solid var(--v5-line)", background: "var(--v5-field)", padding: "6px 10px", fontSize: 12.5 }}
            />
            <button type="button" className="v5-btn primary" disabled={busy || !newText.trim()} onClick={addRule}>
              <Plus size={13} /> 添加
            </button>
          </div>
        </div>

        <div>
          <h3 style={{ margin: "0 0 6px", fontSize: 14 }}>3. 最近行为如何塑造画像</h3>
          <div className="workspace-card" style={{ padding: "10px 12px", display: "flex", flexDirection: "column", gap: 6, fontSize: 12.5 }}>
            {(taste?.recent_deltas || []).slice(0, 5).map((d, idx) => (
              <div key={`${d.at}-${idx}`}>
                <span className="v5-badge info" style={{ marginRight: 6 }}>{d.action}</span>
                <span>《{d.target}》→ {d.effect}</span>
              </div>
            ))}
            {!taste?.recent_deltas?.length && <span className="workspace-note">暂无近期变更记录。</span>}
          </div>
        </div>
      </section>
    </div>
  );
}
