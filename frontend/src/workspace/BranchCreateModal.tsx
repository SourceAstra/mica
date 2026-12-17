import { useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { api, message } from "./api";
import { branchMatchKey } from "./deepIntel";
import { TermsInput } from "./DiscoveryProfileEditor";
import type { DomainBranch, VaultTopicCluster } from "./types";
import { Empty, Modal, Tabs } from "./ui";

type Candidate = {
  key: string;
  domain: string;
  name: string;
  docCount: number;
  keywords: string[];
  isWholeColumn?: boolean;
};

// 共享新建/升格专题弹窗：支持「从知识专栏立项」与「手动新建」双模式，复用 TermsInput（MAX_EXTRA_KEYWORDS=4）
export function BranchCreateModal({
  domains,
  title = "新建专题研究",
  submitLabel = "立项研究",
  initial,
  allowColumnPick = false,
  existingKeys,
  onClose,
  onCreated,
}: {
  domains: string[];
  title?: string;
  submitLabel?: string;
  initial?: { domain?: string; name?: string; keywords?: string[]; locked?: boolean };
  allowColumnPick?: boolean;
  existingKeys?: Set<string>;
  onClose: () => void;
  onCreated: (branch: DomainBranch) => void;
}) {
  const showPicker = allowColumnPick && !initial;
  const [mode, setMode] = useState<"column" | "manual">(showPicker ? "column" : "manual");
  const [rawCandidates, setRawCandidates] = useState<Candidate[]>([]);
  const [loadingCols, setLoadingCols] = useState(false);
  const [pickingKey, setPickingKey] = useState("");

  const domainOptions = initial?.domain && !domains.includes(initial.domain)
    ? [initial.domain, ...domains]
    : domains;
  const [domain, setDomain] = useState(initial?.domain || domainOptions[0] || "");
  const [name, setName] = useState((initial?.name || "").slice(0, 200));
  const [keywords, setKeywords] = useState<string[]>((initial?.keywords || []).slice(0, 4));
  const [locked, setLocked] = useState(Boolean(initial?.locked));
  const [boundTarget, setBoundTarget] = useState<{ column_name: string; subtopic_title: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!showPicker) return;
    const controller = new AbortController();
    setLoadingCols(true);
    api<{ clusters: VaultTopicCluster[] }>("/library/clusters?limit=30&include_archive=0", { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return;
        const list: Candidate[] = [];
        for (const cl of res.clusters || []) {
          const subs = cl.subtopics || [];
          if (subs.length > 0) {
            for (const sub of subs) {
              list.push({
                key: branchMatchKey(cl.topic, sub.title),
                domain: cl.topic,
                name: sub.title,
                docCount: sub.doc_count || sub.docs?.length || 0,
                keywords: (sub.concepts || []).slice(0, 4),
              });
            }
          } else if (cl.count > 0) {
            list.push({
              key: branchMatchKey(cl.topic, cl.topic),
              domain: cl.topic,
              name: cl.topic,
              docCount: cl.count,
              keywords: (cl.top_concepts || []).slice(0, 4),
              isWholeColumn: true,
            });
          }
        }
        setRawCandidates(list.sort((a, b) => b.docCount - a.docCount));
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(message(err));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingCols(false);
      });
    return () => controller.abort();
  }, [showPicker]);

  const candidates = useMemo(
    () => rawCandidates.filter((c) => !existingKeys?.has(c.key)),
    [rawCandidates, existingKeys],
  );

  const createBranch = async (payload: {
    domain: string;
    name: string;
    keywords: string[];
    locked: boolean;
    column_name?: string;
    subtopic_title?: string;
  }) => {
    setBusy(true);
    setError("");
    try {
      const res = await api<{ branch: DomainBranch }>("/domains/branches", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      onCreated(res.branch);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
      setPickingKey("");
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const cleanName = name.trim();
    if (!domain.trim() || !cleanName) {
      setError("请选择归属专栏并填写专题名称");
      return;
    }
    if (keywords.length > 4) {
      setError("补充关键字最多 4 个");
      return;
    }
    await createBranch({
      domain: domain.trim(),
      name: cleanName,
      keywords,
      locked,
      ...(boundTarget && boundTarget.column_name === domain.trim() ? boundTarget : {}),
    });
  };

  return (
    <Modal title={title} close={() => !busy && onClose()}>
      <div className="workspace-stack" style={{ gap: 12 }}>
        {showPicker && (
          <Tabs
            className="v5-segmented"
            label="立项方式"
            active={mode}
            onChange={(v) => setMode(v as "column" | "manual")}
            items={[
              { id: "column", label: "从知识专栏立项", count: candidates.length },
              { id: "manual", label: "手动新建专题" },
            ]}
          />
        )}

        {mode === "column" && showPicker ? (
          <div className="workspace-stack" style={{ gap: 8 }}>
            <p className="workspace-note" style={{ margin: 0 }}>
              从已有沉淀的知识专栏挑选主题立项，自动绑定库内原件底座并支持外网深挖补证。
            </p>
            {error && <p className="workspace-error" role="alert">{error}</p>}
            <div className="v5-tr-qa-list">
              {loadingCols && <p className="workspace-note">正在读取知识专栏候选主题…</p>}
              {!loadingCols && candidates.map((c) => (
                <div key={c.key} className="workspace-row">
                  <span className="workspace-fill">
                    <div className="workspace-actions" style={{ gap: 6, marginBottom: 2 }}>
                      <span className="v5-badge neutral">{c.domain}</span>
                      <span className="workspace-note v5-tabular">库内 {c.docCount} 篇</span>
                      {c.isWholeColumn && <span className="workspace-note">整栏立项</span>}
                    </div>
                    <b>{c.name}</b>
                    {c.keywords.length > 0 && <small>{c.keywords.join(" · ")}</small>}
                  </span>
                  <button
                    type="button"
                    className="v5-btn"
                    disabled={busy}
                    onClick={() => {
                      setDomain(c.domain);
                      setName(c.name.slice(0, 200));
                      setKeywords(c.keywords);
                      setBoundTarget({ column_name: c.domain, subtopic_title: c.isWholeColumn ? "" : c.name });
                      setMode("manual");
                    }}
                  >
                    微调
                  </button>
                  <button
                    type="button"
                    className="v5-btn primary"
                    disabled={busy}
                    onClick={() => {
                      setPickingKey(c.key);
                      void createBranch({
                        domain: c.domain,
                        name: c.name,
                        keywords: c.keywords,
                        locked: false,
                        column_name: c.domain,
                        subtopic_title: c.isWholeColumn ? "" : c.name,
                      });
                    }}
                  >
                    {pickingKey === c.key ? "立项中…" : "立项研究"}
                  </button>
                </div>
              ))}
              {!loadingCols && !candidates.length && (
                <Empty>当前知识专栏暂无未立项的候选主题，可切换「手动新建专题」。</Empty>
              )}
            </div>
          </div>
        ) : (
          <form className="workspace-form" onSubmit={(e) => void submit(e)}>
            <p className="workspace-note" style={{ margin: 0 }}>
              纳入「专题研究」持续追踪，整合库内沉淀并可按需定向深挖一手增量证据。
            </p>
            <label>
              归属专栏
              <select value={domain} onChange={(e) => setDomain(e.target.value)} required>
                {domainOptions.map((d) => <option key={d} value={d}>{d}</option>)}
              </select>
            </label>
            <label>
              专题名称
              <input
                required
                maxLength={200}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如：Scale-Up 超节点互联"
              />
            </label>
            <TermsInput label="补充深挖关键字（可选，最多 4 个）" value={keywords} onChange={setKeywords} />
            <label className="workspace-inlinecheck">
              <input type="checkbox" checked={locked} onChange={(e) => setLocked(e.target.checked)} />
              设为重点追踪（钉选置顶，参与一键重点深挖）
            </label>
            {error && <p className="workspace-error" role="alert">{error}</p>}
            <div className="workspace-actions">
              <button type="button" className="v5-btn" disabled={busy} onClick={onClose}>取消</button>
              <button type="submit" className="v5-btn primary" disabled={busy}>
                {busy ? "提交中…" : submitLabel}
              </button>
            </div>
          </form>
        )}
      </div>
    </Modal>
  );
}
