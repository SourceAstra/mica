import { useEffect, useMemo, useState, type CSSProperties } from "react";
import { AlertTriangle, Check, Lock, RefreshCw, RotateCcw, ShieldOff, Sparkles, X } from "lucide-react";
import { api, message } from "./api";
import { Empty } from "./ui";
import type { DiscoveryQuerySuggestion, SleepTuningBatchItem, SleepTuningPlan, SleepTuningPreview } from "./types";

type DomainDraft = { candidates: string[]; selectedAdd: string[]; remove: string[] };

type ApplyReceipt = {
  batchId: string;
  scopeLabel: string;
  appliedLabels: string[];
  skippedLabels: string[];
  failedLabels: string[];
};

const S = {
  stickyBar: {
    position: "sticky",
    top: 0,
    zIndex: 5,
    background: "var(--v5-drawer-bg, var(--v5-surface, #ffffff))",
    padding: "8px 0 10px",
    marginBottom: 12,
    borderBottom: "1px solid var(--v5-border)",
    display: "flex",
    justifyContent: "space-between",
    alignItems: "center",
    gap: 8,
    flexWrap: "wrap",
  } as CSSProperties,
  sectionHeader: {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "center",
    gap: 8,
    flexWrap: "wrap",
    margin: "14px 0 8px",
  } as CSSProperties,
  sectionFooter: {
    display: "flex",
    justifyContent: "space-between",
    alignItems: "center",
    flexWrap: "wrap",
    gap: 10,
    marginTop: 10,
    paddingTop: 10,
    borderTop: "1px dashed var(--v5-border)",
  } as CSSProperties,
  grid2: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(220px, 100%), 1fr))", gap: 12 } as CSSProperties,
  wrap: { display: "flex", flexWrap: "wrap", gap: 6 } as CSSProperties,
  stack: { display: "flex", flexDirection: "column", gap: 10 } as CSSProperties,
  between: { display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" } as CSSProperties,
  label: { fontSize: 12, color: "var(--v5-muted)", marginBottom: 6 } as CSSProperties,
  iconBtn: { border: "none", background: "transparent", cursor: "pointer", padding: 2, display: "inline-flex" } as CSSProperties,
  textBtn: { border: "none", background: "transparent", cursor: "pointer", padding: "0 4px", fontSize: 11.5, color: "var(--v5-mica-strong)" } as CSSProperties,
  pill: { display: "inline-flex", alignItems: "center", gap: 5, fontSize: 12, padding: "3px 8px", borderRadius: 999, maxWidth: "100%" } as CSSProperties,
  input: { flex: 1, minWidth: 0, fontSize: 12, padding: "6px 8px", borderRadius: 6, border: "1px solid var(--v5-border)" } as CSSProperties,
  code: { display: "block", fontSize: 12, padding: 8, borderRadius: 6, background: "var(--v5-surface-subtle, rgba(0,0,0,0.04))", wordBreak: "break-word", overflowWrap: "anywhere" } as CSSProperties,
  checkboxRow: { display: "inline-flex", alignItems: "center", gap: 8, fontWeight: 600, fontSize: 13, minHeight: 28, flexWrap: "wrap", cursor: "pointer" } as CSSProperties,
  readonlyRow: { display: "inline-flex", alignItems: "center", gap: 8, fontWeight: 600, fontSize: 13, minHeight: 28, flexWrap: "wrap" } as CSSProperties,
  receipt: { padding: 12, borderRadius: 8, border: "1px solid var(--v5-border)", background: "var(--v5-surface-subtle, rgba(16,185,129,0.06))", marginBottom: 12 } as CSSProperties,
};

function describeBatchItem(it: SleepTuningBatchItem): string {
  if (it.kind === "domain_exclude") {
    const added = Array.isArray(it.delta.added) ? (it.delta.added as string[]).map((t) => `+${t}`).join("、") : "";
    const removed = Array.isArray(it.delta.removed) ? (it.delta.removed as string[]).map((t) => `-${t}`).join("、") : "";
    return `领域排除词「${it.target_id}」(${[added, removed].filter(Boolean).join(" / ")})`;
  }
  if (it.kind === "edit_query") {
    return `修改检索词「${it.target_id}」→ ${String(it.delta.new_query || "")}`;
  }
  if (it.kind === "mute_source") {
    return `暂停来源「${it.target_id}」`;
  }
  return `${it.kind} (${it.target_id})`;
}

export function SleepTuningPanel({ onApplied, openProfile }: {
  onApplied?: () => void;
  openProfile: (suggestion?: DiscoveryQuerySuggestion) => void;
}) {
  const [plan, setPlan] = useState<SleepTuningPlan | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [lastBatchId, setLastBatchId] = useState("");
  const [receipt, setReceipt] = useState<ApplyReceipt | null>(null);
  const [domainDrafts, setDomainDrafts] = useState<Record<string, DomainDraft>>({});
  const [newTerms, setNewTerms] = useState<Record<string, string>>({});
  const [queryEdits, setQueryEdits] = useState<Record<string, string>>({});
  const [selectedSources, setSelectedSources] = useState<Record<string, boolean>>({});
  const [warnings, setWarnings] = useState<Record<string, string>>({});
  const [queryErrors, setQueryErrors] = useState<Record<string, string>>({});
  const [trialResults, setTrialResults] = useState<Record<string, { query: string; label: string; count: number; warnings: string[]; allow: boolean; entries: { title: string; url: string }[] }>>({});
  const [sampleKey, setSampleKey] = useState("");

  function hydrateDrafts(next: SleepTuningPlan, scope?: "screening" | "collection") {
    if (scope !== "collection") {
      setDomainDrafts(Object.fromEntries(next.screening.domains.map((d) => [d.domain, {
        candidates: d.add_exclude.map((i) => i.term), selectedAdd: [], remove: [],
      }])));
      setWarnings({});
    }
    if (scope === "screening") return;
    const qMap: Record<string, string> = {};
    const selMap: Record<string, boolean> = {};
    for (const row of next.collection.rows) {
      if (row.action === "edit_query" && !row.profile_query) {
        qMap[row.source_id] = row.proposed_query || row.current_query || "";
        selMap[row.source_id] = false;
      } else if (row.action === "mute_source" && !row.locked) {
        selMap[row.source_id] = false;
      }
    }
    setQueryEdits(qMap);
    setSelectedSources(selMap);
    setQueryErrors({});
    setTrialResults({});
  }

  async function runAction(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await fn();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    setLoading(true);
    api<SleepTuningPlan>("/sleep/tuning")
      .then((res) => { setPlan(res); hydrateDrafts(res); })
      .catch((e) => setError(message(e)))
      .finally(() => setLoading(false));
  }, []);

  async function previewCheck(payload: Record<string, unknown>, onDone: (res: SleepTuningPreview) => void) {
    try {
      onDone(await api<SleepTuningPreview>("/sleep/tuning/preview", { method: "POST", body: JSON.stringify(payload) }));
    } catch {
      // 预演失败不阻断用户输入
    }
  }

  function updateDomain(domain: string, updater: (cur: DomainDraft) => DomainDraft) {
    setDomainDrafts((prev) => ({
      ...prev,
      [domain]: updater(prev[domain] || { candidates: [], selectedAdd: [], remove: [] }),
    }));
  }

  function toggleCandidateExclude(domain: string, term: string) {
    updateDomain(domain, (cur) => {
      const checked = cur.selectedAdd.includes(term);
      return {
        ...cur,
        selectedAdd: checked ? cur.selectedAdd.filter((t) => t !== term) : [...cur.selectedAdd, term],
      };
    });
  }

  function addCustomExclude(domain: string) {
    const raw = (newTerms[domain] || "").trim();
    if (!raw) return;
    updateDomain(domain, (cur) => {
      const hasCand = cur.candidates.some((t) => t.toLowerCase() === raw.toLowerCase());
      const hasSel = cur.selectedAdd.some((t) => t.toLowerCase() === raw.toLowerCase());
      return {
        ...cur,
        candidates: hasCand ? cur.candidates : [...cur.candidates, raw],
        selectedAdd: hasSel ? cur.selectedAdd : [...cur.selectedAdd, raw],
      };
    });
    setNewTerms((prev) => ({ ...prev, [domain]: "" }));
    void previewCheck({ exclude_checks: [{ domain, term: raw }] }, (res) => {
      const hit = res.exclude_warnings.find((w) => w.domain === domain && w.term === raw);
      const key = `${domain}::${raw}`;
      setWarnings((prev) => { const n = { ...prev }; if (hit) n[key] = hit.message; else delete n[key]; return n; });
    });
  }

  const screeningSelectedCount = useMemo(() => {
    if (!plan) return 0;
    return plan.screening.domains.reduce(
      (sum, d) => sum + (domainDrafts[d.domain]?.selectedAdd.length || 0) + (domainDrafts[d.domain]?.remove.length || 0),
      0,
    );
  }, [plan, domainDrafts]);

  const collectionSelectedCount = useMemo(() => {
    if (!plan) return 0;
    return plan.collection.rows.filter(
      (r) => selectedSources[r.source_id] && ((r.action === "edit_query" && !r.profile_query) || (r.action === "mute_source" && !r.locked)),
    ).length;
  }, [plan, selectedSources]);

  const hasSelectedQueryError = useMemo(() => {
    if (!plan) return false;
    return plan.collection.rows.some(
      (r) => r.action === "edit_query" && selectedSources[r.source_id] && Boolean(queryErrors[r.source_id]),
    );
  }, [plan, selectedSources, queryErrors]);

  const refreshNow = () => runAction(async () => {
    const res = await api<{ status?: string; plan: SleepTuningPlan }>("/sleep/tuning/refresh", { timeoutMs: 1200000, method: "POST", body: JSON.stringify({ force: true }) });
    setPlan(res.plan);
    hydrateDrafts(res.plan);
    const badge = res.plan.analysis_badge || (res.plan.mode === "model" ? "模型分析" : "本地建议");
    if (res.status === "budget_deferred") {
      setNotice(`已更新当前建议（${badge}）。其余模型分析将在预算可用后继续。`);
    } else if (res.status === "stale_discarded") {
      setNotice("重算期间依据已更新。请核对当前建议后再提交。");
    } else if (res.status === "partial" || res.plan.partial_retry_pending) {
      setNotice(`部分批次模型调用失败，待后续自动/手动重试（当前展示：${badge}）。`);
    } else {
      setNotice(`已重新生成睡梦调优建议（${badge}）。`);
    }
  });

  const runTrial = (sourceId: string, newQuery: string) => runAction(async () => {
    const res = await api<{ count: number; entries?: { title: string; url: string }[]; verification_label: string; verification_warnings: string[]; allow_default_replace: boolean }>(
      "/sleep/tuning/trial",
      { method: "POST", body: JSON.stringify({ source_id: sourceId, new_query: newQuery }) },
    );
    setTrialResults((prev) => ({
      ...prev,
      [sourceId]: {
        query: newQuery,
        label: res.verification_label,
        count: res.count,
        warnings: res.verification_warnings || [],
        allow: Boolean(res.allow_default_replace),
        entries: (res.entries || []).slice(0, 5),
      },
    }));
  });

  const applyScope = (scope: "screening" | "collection") => {
    const count = scope === "screening" ? screeningSelectedCount : collectionSelectedCount;
    if (!plan || busy || count === 0) return Promise.resolve();
    return runAction(async () => {
      const screening_updates = scope === "screening"
        ? plan.screening.domains
            .map((d) => ({
              domain: d.domain,
              add_exclude: domainDrafts[d.domain]?.selectedAdd || [],
              remove_exclude: domainDrafts[d.domain]?.remove || [],
            }))
            .filter((u) => u.add_exclude.length > 0 || u.remove_exclude.length > 0)
        : [];

      const source_actions = scope === "collection"
        ? plan.collection.rows.flatMap((r) => {
            if (!selectedSources[r.source_id]) return [];
            if (r.action === "edit_query" && !r.profile_query) {
              return [{ action: "edit_query", source_id: r.source_id, revision_id: r.revision_id, new_query: queryEdits[r.source_id] ?? r.proposed_query }];
            }
            if (r.action === "mute_source" && !r.locked) {
              return [{ action: "mute_source", source_id: r.source_id, revision_id: r.revision_id }];
            }
            return [];
          })
        : [];

      const uncheckedLabels: string[] = [];
      if (scope === "screening") {
        for (const d of plan.screening.domains) {
          const selectedAdd = new Set((domainDrafts[d.domain]?.selectedAdd || []).map((t) => t.toLowerCase()));
          for (const sug of d.add_exclude) {
            if (!selectedAdd.has(sug.term.toLowerCase())) {
              uncheckedLabels.push(`未勾选：领域「${d.domain}」排除词 +${sug.term}`);
            }
          }
        }
      } else {
        for (const r of plan.collection.rows) {
          if (r.action === "reduce_frequency" || (r.action === "mute_source" && r.locked)) continue;
          if (!selectedSources[r.source_id]) {
            const label = r.action === "mute_source" ? `暂停来源「${r.title}」` : `修改检索词「${r.title}」`;
            uncheckedLabels.push(`未勾选：${label}`);
          }
        }
      }

      const rowTitleMap = new Map(plan.collection.rows.map((r) => [r.source_id, r.title]));
      const res = await api<{
        batch_id: string;
        applied: boolean;
        results: Array<{ kind?: string; target_id?: string; status: string; error?: string; added?: string[]; removed?: string[]; new_query?: string }>;
        plan: SleepTuningPlan;
      }>(
        "/sleep/tuning/apply",
        {
          method: "POST",
          body: JSON.stringify({
            policy_revision_id: plan.policy_revision_id,
            evidence_fingerprint: plan.evidence_fingerprint,
            window_days: plan.window_days,
            require_trial: scope === "collection",
            screening_updates,
            source_actions,
          }),
        },
      );
      if (res.results.some((item) => item.kind === "stale_draft")) {
        setPlan(res.plan);
        hydrateDrafts(res.plan);
        setReceipt(null);
        setNotice("近期反馈或配置已更新，已载入当前建议。请重新核对并勾选后应用。");
        return;
      }
      const refreshedIds = new Set(res.plan.collection.rows.map((row) => row.source_id));
      const pendingEdits = scope === "screening" && res.applied ? plan.collection.rows.filter((row) => {
        const id = row.source_id;
        const edited = queryEdits[id] !== undefined && queryEdits[id] !== (row.proposed_query || row.current_query || "");
        return !refreshedIds.has(id) && (selectedSources[id] || edited);
      }) : [];
      setPlan(pendingEdits.length ? {
        ...res.plan, collection: { rows: [...res.plan.collection.rows, ...pendingEdits] },
      } : res.plan);
      if (res.applied) hydrateDrafts(res.plan, scope);
      if (res.batch_id) setLastBatchId(res.batch_id);
      const appliedLabels: string[] = [];
      const failedLabels: string[] = [];
      for (const item of res.results) {
        const target = rowTitleMap.get(item.target_id || "") || item.target_id || "";
        if (item.status === "applied") {
          if (item.kind === "domain_exclude") {
            const parts = [
              ...(item.added || []).map((t) => `+${t}`),
              ...(item.removed || []).map((t) => `-${t}`),
            ];
            appliedLabels.push(`已改领域排除词「${target}」：${parts.join("、")}`);
          } else if (item.kind === "edit_query") {
            appliedLabels.push(`已改检索词「${target}」`);
          } else if (item.kind === "mute_source") {
            appliedLabels.push(`已暂停来源「${target}」`);
          } else {
            appliedLabels.push(`已应用「${target}」`);
          }
        } else {
          failedLabels.push(`未执行「${target}」：${item.error || item.status}`);
        }
      }
      const scopeLabel = scope === "screening" ? "领域排除词" : "知识源采集调优";
      setReceipt({
        batchId: res.batch_id || "",
        scopeLabel,
        appliedLabels,
        skippedLabels: uncheckedLabels,
        failedLabels,
      });
      const conflicts = res.results.filter((r) => r.status === "conflict" || r.status === "error" || r.status === "blocked" || r.status === "stale");
      if (conflicts.length) setError(conflicts.map((c) => c.error || "部分项目存在冲突").join("；"));
      if (res.applied) { setNotice(`已生效「${scopeLabel}」变更，支持一键撤销。`); onApplied?.(); }
    });
  };

  const revertBatch = (batchId: string) => (!batchId || busy) ? Promise.resolve() : runAction(async () => {
    const res = await api<{
      reverted: boolean;
      results: Array<{ status: string; error?: string }>;
      plan: SleepTuningPlan;
    }>(`/sleep/tuning/revert/${encodeURIComponent(batchId)}`, { method: "POST", body: "{}" });
    setPlan(res.plan);
    const failed = res.results.filter((item) => item.status !== "reverted");
    if (failed.length) setError(failed.map((item) => item.error || "该项未能撤销").join("。"));
    if (!res.reverted) return;
    hydrateDrafts(res.plan);
    setLastBatchId("");
    setReceipt(null);
    setNotice(failed.length ? "已撤销可恢复的项目。" : "已撤销该批次调优，并写入 14 天冷却。");
    onApplied?.();
  });

  if (loading) return <p className="workspace-note" role="status">正在读取睡梦调优建议…</p>;
  if (!plan) return <p className="workspace-error" role="alert">{error || "无法读取睡梦调优数据"}</p>;
  const activeUndoBatch = lastBatchId || plan.recent_batches?.find((b) => !b.reverted)?.batch_id || "";
  const analysisBadge = plan.analysis_badge || (plan.mode === "model" ? "模型分析" : ((plan.pending_count ?? 0) > 0 ? "本地建议" : "证据不足"));

  return (
    <div className="v5-tuning-panel" style={{ maxWidth: "100%", overflowX: "hidden" }}>
      <div style={S.stickyBar}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12.5, color: "var(--v5-muted)" }}>
          <span>
            <Sparkles size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
            统计窗口：近 <strong>{plan.window_days}</strong> 天 · L1 已拦截 <strong>{plan.l1_blocked_count}</strong> 篇噪声
          </span>
          <span
            data-testid="tuning-analysis-badge"
            className={`v5-badge ${plan.mode === "model" ? "info" : "neutral"}`}
            title={plan.model_configured === false ? "当前未配置模型，仅基于本地统计生成建议" : undefined}
          >
            {analysisBadge}
          </span>
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {activeUndoBatch && (
            <button type="button" className="v5-btn soft" disabled={busy} onClick={() => void revertBatch(activeUndoBatch)}>
              <RotateCcw size={13} aria-hidden="true" /> 撤销上次调优
            </button>
          )}
          <button type="button" className="v5-btn soft" disabled={busy} onClick={() => void refreshNow()}>
            <RefreshCw size={13} aria-hidden="true" /> 立即重算
          </button>
        </div>
      </div>

      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}

      {receipt && (
        <div data-testid="tuning-receipt" style={S.receipt} role="region" aria-label="调优执行回执">
          <div style={{ ...S.between, marginBottom: 6 }}>
            <strong style={{ fontSize: 13 }}>本次调优执行回执（{receipt.scopeLabel}）</strong>
            {receipt.batchId && (
              <button type="button" className="v5-btn soft" disabled={busy} onClick={() => void revertBatch(receipt.batchId)}>
                <RotateCcw size={12} aria-hidden="true" /> 立即撤回本批
              </button>
            )}
          </div>
          {receipt.appliedLabels.length > 0 && (
            <div style={{ fontSize: 12, marginBottom: 4 }}>
              <strong>已生效：</strong>
              <ul style={{ margin: "2px 0 0", paddingLeft: 18 }}>
                {receipt.appliedLabels.map((lbl, idx) => <li key={idx}>{lbl}</li>)}
              </ul>
            </div>
          )}
          {(receipt.skippedLabels.length > 0 || receipt.failedLabels.length > 0) && (
            <div style={{ fontSize: 12, color: "var(--v5-muted)", marginBottom: 4 }}>
              <strong>未执行：</strong>
              <ul style={{ margin: "2px 0 0", paddingLeft: 18 }}>
                {[...receipt.skippedLabels, ...receipt.failedLabels].map((lbl, idx) => <li key={idx}>{lbl}</li>)}
              </ul>
            </div>
          )}
          {receipt.batchId && (
            <div style={{ fontSize: 11.5, color: "var(--v5-muted)" }}>
              撤回方式：可点击上方「立即撤回本批」，或随时在下方历史记录中一键撤销（批次 {receipt.batchId.slice(0, 8)}）。
            </div>
          )}
        </div>
      )}

      <div style={S.sectionHeader}>
        <h3 style={{ fontSize: 14, margin: 0 }}>一、画像领域排除词（L1 0-Token 降噪）</h3>
        <span style={{ fontSize: 11.5, color: "var(--v5-muted)" }}>建议词默认不勾选，确认无误再勾选应用</span>
      </div>
      {plan.screening.domains.length === 0 ? <Empty>暂无活跃画像领域。</Empty> : (
        <div style={S.stack}>
          {plan.screening.domains.map((dom) => {
            const draft = domainDrafts[dom.domain] || { candidates: [], selectedAdd: [], remove: [] };
            const allSelected = draft.candidates.length > 0 && draft.selectedAdd.length === draft.candidates.length;
            return (
              <div key={dom.domain} className="workspace-card" style={{ padding: 12 }}>
                <div style={{ fontWeight: 600, fontSize: 13.5, marginBottom: 8 }}>{dom.domain}</div>
                <div style={S.grid2}>
                  <div>
                    <div style={S.label}>当前配置（点击可抽查拦截或移出）</div>
                    <div style={S.wrap}>
                      {dom.current_exclude_stats.length === 0 && <span className="workspace-note">暂无排除词</span>}
                      {dom.current_exclude_stats.map((st) => {
                        const marked = draft.remove.includes(st.term);
                        const skey = `${dom.domain}::${st.term}`;
                        return (
                          <span key={st.term} style={{ ...S.pill, border: marked ? "1px solid #dc2626" : "1px solid var(--v5-border)", textDecoration: marked ? "line-through" : "none", opacity: marked ? 0.65 : 1 }}>
                            <span>{st.term}</span>
                            {st.blocked_count > 0 && (
                              <button type="button" style={{ ...S.iconBtn, fontSize: 11, color: "var(--v5-mica-strong)" }} onClick={() => setSampleKey(sampleKey === skey ? "" : skey)} title="查看近 7 天拦截样本">
                                拦 {st.blocked_count}
                              </button>
                            )}
                            <button type="button" aria-label={marked ? `保留 ${st.term}` : `移出 ${st.term}`} style={S.iconBtn} onClick={() => updateDomain(dom.domain, (cur) => ({ ...cur, remove: marked ? cur.remove.filter((t) => t !== st.term) : [...cur.remove, st.term] }))}>
                              <X size={12} />
                            </button>
                          </span>
                        );
                      })}
                    </div>
                    {dom.current_exclude_stats.map((st) => {
                      const skey = `${dom.domain}::${st.term}`;
                      return sampleKey === skey && st.samples.length > 0 ? (
                        <ul key={skey} style={{ margin: "8px 0 0", paddingLeft: 16, fontSize: 11.5, color: "var(--v5-muted)" }}>
                          {st.samples.map((sp) => <li key={sp.id}>{sp.title}</li>)}
                        </ul>
                      ) : null;
                    })}
                  </div>

                  <div>
                    <div style={{ ...S.between, marginBottom: 6 }}>
                      <span style={{ fontSize: 12, color: "var(--v5-muted)" }}>
                        建议新增（勾选生效 {draft.selectedAdd.length}/{draft.candidates.length}）
                      </span>
                      {draft.candidates.length > 0 && (
                        <button
                          type="button"
                          style={S.textBtn}
                          onClick={() => updateDomain(dom.domain, (cur) => ({ ...cur, selectedAdd: allSelected ? [] : [...cur.candidates] }))}
                        >
                          {allSelected ? "清空勾选" : "全选"}
                        </button>
                      )}
                    </div>
                    <div style={{ ...S.wrap, marginBottom: 8 }}>
                      {draft.candidates.length === 0 && <span className="workspace-note">暂无新增建议</span>}
                      {draft.candidates.map((term) => {
                        const checked = draft.selectedAdd.includes(term);
                        const warn = warnings[`${dom.domain}::${term}`];
                        return (
                          <label
                            key={term}
                            style={{
                              ...S.pill,
                              cursor: "pointer",
                              background: warn ? "rgba(245,158,11,0.12)" : checked ? "rgba(16,185,129,0.14)" : "transparent",
                              border: warn ? "1px solid #d97706" : checked ? "1px solid #10b981" : "1px solid var(--v5-border)",
                            }}
                            title={warn || dom.verification_label || "未验证（保护样本不足）"}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() => toggleCandidateExclude(dom.domain, term)}
                              style={{ margin: 0 }}
                            />
                            {warn && <AlertTriangle size={12} />}
                            <span>+{term}</span>
                          </label>
                        );
                      })}
                    </div>
                    {draft.candidates.map((term) => warnings[`${dom.domain}::${term}`] ? <p key={term} style={{ margin: "0 0 6px", fontSize: 11.5, color: "#b45309" }}>{warnings[`${dom.domain}::${term}`]}</p> : null)}
                    <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                      <input value={newTerms[dom.domain] || ""} onChange={(e) => setNewTerms((prev) => ({ ...prev, [dom.domain]: e.target.value }))} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addCustomExclude(dom.domain); } }} placeholder="手动补充排除词，回车自动勾选" style={S.input} />
                      <button type="button" className="v5-btn soft" onClick={() => addCustomExclude(dom.domain)}>添加</button>
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
          <div style={S.sectionFooter}>
            <span style={{ fontSize: 12, color: "var(--v5-muted)" }}>
              仅提交本区勾选的新增与移出排除词，不影响下方知识源
            </span>
            <button
              type="button"
              className="v5-btn primary"
              disabled={busy || screeningSelectedCount === 0}
              onClick={() => void applyScope("screening")}
            >
              <Check size={14} aria-hidden="true" /> 应用排除词变更 ({screeningSelectedCount})
            </button>
          </div>
        </div>
      )}

      <div style={S.sectionHeader}>
        <h3 style={{ fontSize: 14, margin: 0 }}>二、知识源采集调优（改检索词 / 暂停低价值源）</h3>
        <span style={{ fontSize: 11.5, color: "var(--v5-muted)" }}>勾选需要执行的来源后单独应用</span>
      </div>
      {plan.collection.rows.length === 0 ? <Empty>当前所有活跃知识源运行健康，暂无待调优项。</Empty> : (
        <div style={S.stack}>
          {plan.collection.rows.map((row) => {
            const isLockedMute = row.action === "mute_source" && row.locked;
            const useProfile = row.action === "edit_query" && row.profile_query;
            const isAdvisoryOnly = row.action === "reduce_frequency" || isLockedMute || useProfile;
            const editedQuery = queryEdits[row.source_id] ?? row.proposed_query ?? "";
            const trial = trialResults[row.source_id]?.query === editedQuery ? trialResults[row.source_id] : undefined;
            const needsTrial = row.action === "edit_query" && !useProfile;
            const trialPassed = !needsTrial || Boolean(trial?.allow);
            return (
              <div key={row.source_id} className="workspace-card" style={{ padding: 12, opacity: isLockedMute ? 0.85 : 1 }}>
                <div style={{ ...S.between, marginBottom: 6 }}>
                  {isAdvisoryOnly ? (
                    <div style={S.readonlyRow}>
                      <span style={{ wordBreak: "break-word" }}>{row.title}</span>
                      <span style={{ fontSize: 11.5, fontWeight: 400, color: "var(--v5-muted)" }}>{row.domain} · {row.adapter}</span>
                    </div>
                  ) : (
                    <label style={{ ...S.checkboxRow, opacity: trialPassed ? 1 : 0.65, cursor: trialPassed ? "pointer" : "not-allowed" }} title={trialPassed ? undefined : "请先点击「试采验证」通过后再勾选应用"}>
                      <input
                        type="checkbox"
                        disabled={!trialPassed}
                        checked={Boolean(selectedSources[row.source_id]) && trialPassed}
                        onChange={(e) => setSelectedSources((prev) => ({ ...prev, [row.source_id]: e.target.checked }))}
                      />
                      <span style={{ wordBreak: "break-word" }}>{row.title}</span>
                      <span style={{ fontSize: 11.5, fontWeight: 400, color: "var(--v5-muted)" }}>{row.domain} · {row.adapter}</span>
                    </label>
                  )}
                  <span className={`v5-badge ${isLockedMute || row.action === "reduce_frequency" ? "neutral" : row.action === "mute_source" ? "danger" : "info"}`}>
                    {isLockedMute ? (
                      <><Lock size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} />已锁定 · 仅提醒</>
                    ) : row.action === "mute_source" ? (
                      <><ShieldOff size={12} style={{ verticalAlign: "-2px", marginRight: 3 }} />建议屏蔽</>
                    ) : row.action === "reduce_frequency" ? (
                      "建议降频"
                    ) : (
                      useProfile ? "画像检索建议" : "建议改词"
                    )}
                  </span>
                </div>
                <p className="workspace-note" style={{ margin: "0 0 8px" }}>{row.reason}</p>
                {useProfile && (
                  <div style={S.wrap}>
                    <code style={S.code}>{row.proposed_query}</code>
                    <button type="button" className="v5-btn soft" disabled={busy} onClick={() => openProfile(
                      plan.baseline_profile_revision && row.profile_direction_id && row.current_query && row.proposed_query
                        ? { profileRevision: plan.baseline_profile_revision, directionId: row.profile_direction_id,
                            currentQuery: row.current_query, proposedQuery: row.proposed_query }
                        : undefined,
                    )}>在画像中试采与确认</button>
                  </div>
                )}
                {row.action === "edit_query" && !useProfile && (
                  <div style={S.grid2}>
                    <div>
                      <div style={S.label}>当前检索词</div>
                      <code style={S.code}>{row.current_query}</code>
                    </div>
                    <div>
                      <div style={S.label}>调优后检索词（可编辑）</div>
                      <textarea
                        rows={2}
                        value={editedQuery}
                        onChange={(e) => { setQueryEdits((prev) => ({ ...prev, [row.source_id]: e.target.value })); setSelectedSources((prev) => (prev[row.source_id] ? { ...prev, [row.source_id]: false } : prev)); }}
                        onBlur={(e) => void previewCheck({ query_checks: [{ source_id: row.source_id, new_query: e.target.value }] }, (res) => {
                          const chk = res.query_checks.find((c) => c.source_id === row.source_id);
                          setQueryErrors((prev) => { const n = { ...prev }; if (chk && !chk.ok) n[row.source_id] = chk.error; else delete n[row.source_id]; return n; });
                        })}
                        style={{ ...S.input, width: "100%", padding: 8, fontFamily: "monospace" }}
                      />
                      <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 6, flexWrap: "wrap" }}>
                        <button type="button" className="v5-btn soft" disabled={busy} onClick={() => void runTrial(row.source_id, editedQuery)}>
                          试采验证
                        </button>
                        {trial ? (
                          <span style={{ fontSize: 11.5, color: trial.allow ? "#059669" : "#b45309" }}>
                            {trial.label}（命中 {trial.count} 篇）
                          </span>
                        ) : (
                          <span style={{ fontSize: 11.5, color: "var(--v5-muted)" }}>
                            须先试采通过才可勾选应用
                          </span>
                        )}
                      </div>
                      {trial?.warnings.map((w, idx) => <p key={idx} style={{ margin: "4px 0 0", fontSize: 11.5, color: "#b45309" }}>{w}</p>)}
                      {trial && trial.entries.length > 0 && (
                        <ul style={{ margin: "6px 0 0", paddingLeft: 16, fontSize: 11.5, color: "var(--v5-muted)", display: "flex", flexDirection: "column", gap: 2 }}>
                          {trial.entries.map((entry, idx) => (
                            <li key={idx}>
                              {entry.url ? (
                                <a href={entry.url} target="_blank" rel="noreferrer" style={{ color: "inherit", textDecoration: "underline" }}>
                                  {entry.title || entry.url}
                                </a>
                              ) : (entry.title || "无标题")}
                            </li>
                          ))}
                        </ul>
                      )}
                      {queryErrors[row.source_id] && <p className="workspace-error" style={{ margin: "4px 0 0", fontSize: 11.5 }}>{queryErrors[row.source_id]}</p>}
                    </div>
                  </div>
                )}
              </div>
            );
          })}
          <div style={S.sectionFooter}>
            <span style={{ fontSize: 12, color: "var(--v5-muted)" }}>
              仅提交本区勾选的改词或屏蔽操作，不影响上方领域排除词
            </span>
            <button
              type="button"
              className="v5-btn primary"
              disabled={busy || collectionSelectedCount === 0 || hasSelectedQueryError}
              onClick={() => void applyScope("collection")}
            >
              <Check size={14} aria-hidden="true" /> 应用知识源变更 ({collectionSelectedCount})
            </button>
          </div>
        </div>
      )}

      {plan.recent_batches && plan.recent_batches.length > 0 && (
        <div style={{ marginTop: 18 }}>
          <h3 style={{ fontSize: 13.5, margin: "0 0 8px" }}>三、近期调优历史（支持随时撤回）</h3>
          <div style={S.stack}>
            {plan.recent_batches.map((b) => (
              <div key={b.batch_id} className="workspace-card" style={{ padding: 10, ...S.between, opacity: b.reverted ? 0.6 : 1 }}>
                <div style={{ fontSize: 12, minWidth: 0 }}>
                  <div style={{ fontWeight: 600 }}>
                    {(b.applied_at || "").slice(0, 16).replace("T", " ")} · 共 {b.item_count} 项 {b.reverted ? "（已撤销）" : ""}
                  </div>
                  <div style={{ color: "var(--v5-muted)", marginTop: 2, wordBreak: "break-word" }}>
                    {(b.items || []).map(describeBatchItem).join("；")}
                  </div>
                </div>
                {!b.reverted && (
                  <button type="button" className="v5-btn soft" disabled={busy} onClick={() => void revertBatch(b.batch_id)}>
                    <RotateCcw size={12} aria-hidden="true" /> 撤销
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
