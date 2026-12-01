import { useEffect, useMemo, useState } from "react";
import { CheckCircle2, HardDrive, History, RefreshCw, ShieldCheck, Trash2, TriangleAlert } from "lucide-react";
import { api, date, message } from "./api";
import { Modal } from "./ui";

type Tier = "safe" | "data" | "backup";

type CleanupItem = {
  key: string;
  label?: string;
  path?: string;
  size_bytes: number;
  modified_at?: string;
  candidate_id?: string;
  digest?: string;
};

type Category = {
  id: string;
  label: string;
  tier: Tier;
  desc: string;
  count: number;
  bytes: number;
  items: CleanupItem[];
  truncated: boolean;
  default_checked: boolean;
};

type Preview = {
  categories: Category[];
  windows: { filtered_days: number; stale_days: number };
  total_bytes: number;
  previewed_at: string;
  note: string;
};

type JournalEntry = {
  id: string;
  categories: string[];
  count: number;
  bytes: number;
  items: { category: string; count: number; bytes: number; detail: string }[];
  status: string;
  at: string;
};

const TIER_META: Record<Tier, { title: string; hint: string; cls: string }> = {
  safe: { title: "安全清理", hint: "无副作用，默认勾选", cls: "safe" },
  data: { title: "数据清理", hint: "会删除记录，请确认保留窗口", cls: "data" },
  backup: { title: "历史备份与遗留", hint: "逐项勾选，删前请确认系统运行正常", cls: "backup" },
};
const TIER_ORDER: Tier[] = ["safe", "data", "backup"];

function fmtBytes(b: number): string {
  if (b >= 1024 * 1024 * 1024) return `${(b / 1024 / 1024 / 1024).toFixed(2)} GB`;
  if (b >= 1024 * 1024) return `${(b / 1024 / 1024).toFixed(1)} MB`;
  if (b >= 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${b} B`;
}

export function CleanupPanel({ onDone, onNotice, onError }: {
  onDone: () => void;
  onNotice: (t: string) => void;
  onError: (t: string) => void;
}) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [windows, setWindows] = useState({ filtered_days: 14, stale_days: 30 });
  // 每类的选择状态：all=整类（含预览截断的 200+ 项）；否则按 keys 逐项
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [picked, setPicked] = useState<Record<string, Set<string>>>({});
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [journal, setJournal] = useState<JournalEntry[]>([]);
  const [expandedCat, setExpandedCat] = useState<string>("");

  const load = async () => {
    setLoading(true);
    try {
      const p = await api<Preview>("/storage/cleanup/preview", {
        method: "POST",
        body: JSON.stringify(windows),
        timeoutMs: 120000,
      });
      setPreview(p);
      setChecked((prev) => {
        const next: Record<string, boolean> = {};
        for (const c of p.categories) next[c.id] = prev[c.id] ?? c.default_checked;
        return next;
      });
      const j = await api<{ journal: JournalEntry[] }>("/storage/cleanup/journal");
      setJournal(j.journal || []);
    } catch (e) {
      onError(message(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const byTier = useMemo(() => {
    const m: Record<Tier, Category[]> = { safe: [], data: [], backup: [] };
    for (const c of preview?.categories || []) m[c.tier]?.push(c);
    return m;
  }, [preview]);

  const isCatOn = (c: Category) => Boolean(checked[c.id] && c.count > 0);

  const selected = useMemo(() => {
    const cats: string[] = [];
    const keys: Record<string, string[]> = {};
    let bytes = 0;
    let count = 0;
    for (const c of preview?.categories || []) {
      if (!checked[c.id] || c.count === 0) continue;
      const ks = picked[c.id];
      if (c.tier === "backup" || (ks && ks.size > 0 && ks.size < c.items.length)) {
        // 备份必须逐项；其他类若只勾了明细子集也按子集
        const pickedItems = c.items.filter((i) => ks?.has(i.key));
        if (!pickedItems.length) continue;
        cats.push(c.id);
        keys[c.id] = pickedItems.map((i) => i.key);
        bytes += pickedItems.reduce((s, i) => s + i.size_bytes, 0);
        count += pickedItems.length;
      } else {
        // 整类（含截断部分）
        cats.push(c.id);
        bytes += c.bytes;
        count += c.count;
      }
    }
    return { cats, keys, bytes, count };
  }, [preview, checked, picked]);

  const execute = async () => {
    if (busy) return;
    setBusy(true);
    setConfirmOpen(false);
    try {
      const res = await api<{ results: Record<string, { count: number; bytes: number; detail: string }>; total_bytes: number }>(
        "/storage/cleanup/execute",
        {
          method: "POST",
          body: JSON.stringify({
            categories: selected.cats,
            keys: selected.keys,
            ...windows,
            confirm: true,
          }),
          timeoutMs: 600000,
        },
      );
      const parts = Object.entries(res.results).map(([id, r]) => `${preview?.categories.find((c) => c.id === id)?.label || id} ${r.count} 项`);
      onNotice(`清理完成，释放 ${fmtBytes(res.total_bytes)}：${parts.join("、")}`);
      setPicked({});
      await load();
      onDone();
    } catch (e) {
      onError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const togglePick = (cid: string, key: string) => {
    setPicked((prev) => {
      const n = new Set(prev[cid] || []);
      if (n.has(key)) n.delete(key); else n.add(key);
      return { ...prev, [cid]: n };
    });
  };
  // 全选 = 清空逐项集合并打开整类开关（这样被预览截断的 200+ 项也会被包含）
  const selectAll = (c: Category) => {
    setChecked((p) => ({ ...p, [c.id]: true }));
    setPicked((p) => ({ ...p, [c.id]: new Set(c.items.map((i) => i.key)) }));
  };
  const selectNone = (cid: string) => {
    setChecked((p) => ({ ...p, [cid]: false }));
    setPicked((p) => ({ ...p, [cid]: new Set() }));
  };
  const invertPick = (c: Category) => {
    setChecked((p) => ({ ...p, [c.id]: true }));
    setPicked((p) => {
      const cur = new Set(p[c.id] || []);
      const n = new Set(c.items.map((i) => i.key).filter((k) => !cur.has(k)));
      return { ...p, [c.id]: n };
    });
  };

  return (
    <div className="v5-cleanup">
      {/* 顶部摘要 */}
      <div className="v5-cleanup-hero">
        <div className="v5-cleanup-hero-main">
          <HardDrive size={18} aria-hidden="true" />
          <div>
            <strong>可释放空间</strong>
            <span className="v5-cleanup-total">{preview ? fmtBytes(preview.total_bytes) : "扫描中…"}</span>
            {preview && (
              <small>
                共 {preview.categories.reduce((s, c) => s + c.count, 0)} 项 · 扫描于 {date(preview.previewed_at)} {new Date(preview.previewed_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}
              </small>
            )}
          </div>
        </div>
        <button type="button" className="workspace-btn" disabled={loading || busy} onClick={() => void load()}>
          <RefreshCw size={13} aria-hidden="true" /> {loading ? "扫描中…" : "重新扫描"}
        </button>
      </div>
      <p className="workspace-note v5-cleanup-note">{preview?.note || "正在扫描可清理的数据…"}</p>

      {/* 保留窗口 */}
      <div className="v5-cleanup-windows">
        <span>保留窗口</span>
        <label>
          已降噪候选
          <input type="number" min={1} max={365} value={windows.filtered_days}
            onChange={(e) => setWindows((w) => ({ ...w, filtered_days: Number(e.target.value) || 14 }))} />
          天
        </label>
        <label>
          未入库候选
          <input type="number" min={1} max={365} value={windows.stale_days}
            onChange={(e) => setWindows((w) => ({ ...w, stale_days: Number(e.target.value) || 30 }))} />
          天
        </label>
        <button type="button" className="workspace-btn" disabled={loading} onClick={() => void load()}>应用</button>
      </div>

      {/* 三档分类 */}
      {TIER_ORDER.map((tier) => {
        const cats = byTier[tier];
        if (!cats.length) return null;
        const meta = TIER_META[tier];
        const tierBytes = cats.reduce((s, c) => s + c.bytes, 0);
        return (
          <section key={tier} className={`v5-cleanup-tier ${meta.cls}`}>
            <header className="v5-cleanup-tierhead">
              {tier === "safe" ? <ShieldCheck size={14} aria-hidden="true" />
                : tier === "backup" ? <TriangleAlert size={14} aria-hidden="true" />
                : <Trash2 size={14} aria-hidden="true" />}
              <strong>{meta.title}</strong>
              <small>{meta.hint}</small>
              <span className="v5-tabular v5-cleanup-tierbytes">{fmtBytes(tierBytes)}</span>
            </header>
            {cats.map((c) => {
              const hasItems = c.items.length > 0;
              const ks = picked[c.id] || new Set<string>();
              const on = isCatOn(c) && (c.tier !== "backup" || ks.size > 0);
              const allPicked = hasItems && ks.size >= c.items.length;
              const somePicked = ks.size > 0 && !allPicked;
              // 备份类必须显式逐项；其他类勾整类 = 全部（含截断），也可展开逐项挑
              const canWhole = c.tier !== "backup";
              return (
                <div key={c.id} className={`v5-cleanup-cat${on ? " on" : ""}${c.count === 0 ? " empty" : ""}`}>
                  <div className="v5-cleanup-cathead">
                    {canWhole && (
                      <input
                        type="checkbox"
                        checked={isCatOn(c)}
                        // 部分勾选时显示为 indeterminate
                        ref={(el) => { if (el) el.indeterminate = somePicked; }}
                        disabled={busy || c.count === 0}
                        onChange={(e) => (e.target.checked ? selectAll(c) : selectNone(c.id))}
                      />
                    )}
                    <span className="v5-cleanup-catname">{c.label}</span>
                    <span className="v5-tabular v5-cleanup-catmeta">
                      {c.id === "db_bloat" ? "预估" : `${c.count} 项`} · {fmtBytes(c.bytes)}
                    </span>
                    <div className="v5-cleanup-cattools">
                      {hasItems && (
                        <>
                          <button type="button" className="workspace-btn" disabled={busy}
                            onClick={() => selectAll(c)} title="全选此类全部项（含未展示的）">
                            全选
                          </button>
                          <button type="button" className="workspace-btn" disabled={busy}
                            onClick={() => selectNone(c.id)}>
                            清空
                          </button>
                          <button type="button" className="workspace-btn" disabled={busy}
                            onClick={() => invertPick(c)} title="反选已展示的项">
                            反选
                          </button>
                          <button
                            type="button"
                            className={`workspace-btn${expandedCat === c.id ? " soft" : ""}`}
                            aria-expanded={expandedCat === c.id}
                            onClick={() => setExpandedCat((x) => (x === c.id ? "" : c.id))}
                          >
                            {expandedCat === c.id ? "收起明细" : `明细${ks.size ? ` (${ks.size})` : ""}`}
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                  <p className="workspace-note v5-cleanup-catdesc">{c.desc}</p>
                  {somePicked && (
                    <p className="v5-cleanup-partnote">已单独勾选 {ks.size} / {c.items.length} 项（未勾整类）</p>
                  )}
                  {expandedCat === c.id && hasItems && (
                    <ul className="v5-cleanup-items">
                      {/* 明细级全选条：勾它 = 选中当前展示的全部项 */}
                      <li className="v5-cleanup-itemall">
                        <label className="v5-cleanup-itemrow">
                          <input type="checkbox"
                            checked={allPicked}
                            ref={(el) => { if (el) el.indeterminate = somePicked; }}
                            disabled={busy}
                            onChange={(e) => (e.target.checked ? selectAll(c) : selectNone(c.id))} />
                          <span className="v5-cleanup-itemlabel v5-cleanup-itemalllabel">
                            {allPicked ? "已全选" : somePicked ? `已选 ${ks.size} 项` : "全选此项列表"}
                          </span>
                        </label>
                      </li>
                      {c.items.map((it) => (
                        <li key={it.key}>
                          <label className="v5-cleanup-itemrow">
                            <input type="checkbox" checked={ks.has(it.key)} disabled={busy}
                              onChange={() => togglePick(c.id, it.key)} />
                            <span className="v5-cleanup-itemlabel" title={it.path || it.label || it.digest}>
                              {it.label || (it.digest ? `${it.digest.slice(0, 16)}…` : it.candidate_id?.slice(0, 12))}
                            </span>
                            {it.modified_at && <small className="v5-tabular">{date(it.modified_at)}</small>}
                            <small className="v5-tabular">{fmtBytes(it.size_bytes)}</small>
                          </label>
                        </li>
                      ))}
                      {c.truncated && (
                        <li className="workspace-note v5-cleanup-truncated">
                          仅展示前 {c.items.length} 项；点「全选」会把此类全部 {c.count} 项都纳入。
                        </li>
                      )}
                    </ul>
                  )}
                </div>
              );
            })}
          </section>
        );
      })}

      {/* 执行条 */}
      <div className="v5-cleanup-actionbar">
        <div>
          <strong>已选 {selected.count} 项</strong>
          <span>预计释放 <b>{fmtBytes(selected.bytes)}</b></span>
        </div>
        <button
          type="button"
          className="workspace-primary"
          disabled={busy || selected.cats.length === 0}
          onClick={() => setConfirmOpen(true)}
        >
          <Trash2 size={14} aria-hidden="true" /> {busy ? "清理中…" : "清理所选"}
        </button>
      </div>

      {/* 确认弹窗 */}
      {confirmOpen && (
        <Modal title="确认清理" close={() => !busy && setConfirmOpen(false)}>
          <div className="workspace-form">
            <p className="workspace-description" style={{ margin: 0 }}>
              即将清理 <strong>{selected.count}</strong> 项，预计释放 <strong>{fmtBytes(selected.bytes)}</strong>。
              {selected.cats.includes("backups") && (
                <>
                  <br />
                  <span style={{ color: "var(--v5-danger, #b3261e)" }}>
                    包含 {selected.keys.backups?.length || 0} 个历史备份/遗留文件，删除后不可恢复。请确认近期系统运行正常、无需回滚。
                  </span>
                </>
              )}
              {selected.cats.some((c) => c === "filtered_candidates" || c === "stale_selected") && (
                <>
                  <br />
                  包含发现页候选记录，删除后这些条目不再出现在发现页历史中。
                </>
              )}
            </p>
            <details className="v5-cleanup-confirm-list">
              <summary>清理明细</summary>
              <ul>
                {selected.cats.map((id) => {
                  const c = preview?.categories.find((x) => x.id === id);
                  if (!c) return null;
                  const ks = selected.keys[id];
                  if (ks) {
                    const n = ks.length;
                    const b = c.items.filter((i) => ks.includes(i.key)).reduce((s, i) => s + i.size_bytes, 0);
                    return <li key={id}>{c.label}：{n} 项（{fmtBytes(b)}）{c.truncated && n >= c.items.length ? `，另含未展示的 ${c.count - n} 项` : ""}</li>;
                  }
                  return <li key={id}>{c.label}：{c.count} 项（{fmtBytes(c.bytes)}）</li>;
                })}
              </ul>
            </details>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button type="button" className="workspace-btn danger" disabled={busy} onClick={() => void execute()}>
                <Trash2 size={13} aria-hidden="true" /> 确认清理
              </button>
              <button type="button" className="workspace-btn" disabled={busy} onClick={() => setConfirmOpen(false)}>
                取消
              </button>
            </div>
          </div>
        </Modal>
      )}

      {/* 历史 */}
      <section className="v5-cleanup-history">
        <header>
          <History size={13} aria-hidden="true" />
          <strong>清理历史</strong>
        </header>
        {journal.length === 0 ? (
          <p className="workspace-note">还没有清理记录。</p>
        ) : (
          <ul>
            {journal.map((j) => (
              <li key={j.id}>
                <CheckCircle2 size={12} aria-hidden="true" />
                <span className="v5-tabular">{date(j.at)} {new Date(j.at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}</span>
                <span className="v5-cleanup-histitems" title={j.items.map((i) => `${i.category}: ${i.detail}`).join("\n")}>
                  {j.items.map((i) => i.category).join(" · ")}
                </span>
                <b className="v5-tabular">{j.count} 项 · {fmtBytes(j.bytes)}</b>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
