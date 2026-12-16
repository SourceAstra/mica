import { useState } from "react";
import type { FormEvent } from "react";
import { api, message } from "./api";
import { TermsInput } from "./DiscoveryProfileEditor";
import type { DomainBranch } from "./types";
import { Modal } from "./ui";

// 共享新建/升格专题弹窗：复用 TermsInput，与后端 MAX_EXTRA_KEYWORDS=4 保持一致
export function BranchCreateModal({
  domains,
  title = "加入专题深挖",
  submitLabel = "加入专题深挖",
  initial,
  onClose,
  onCreated,
}: {
  domains: string[];
  title?: string;
  submitLabel?: string;
  initial?: { domain?: string; name?: string; keywords?: string[]; locked?: boolean };
  onClose: () => void;
  onCreated: (branch: DomainBranch) => void;
}) {
  const domainOptions = initial?.domain && !domains.includes(initial.domain)
    ? [initial.domain, ...domains]
    : domains;
  const [domain, setDomain] = useState(initial?.domain || domainOptions[0] || "");
  const [name, setName] = useState((initial?.name || "").slice(0, 200));
  const [keywords, setKeywords] = useState<string[]>((initial?.keywords || []).slice(0, 4));
  const [locked, setLocked] = useState(Boolean(initial?.locked));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const cleanName = name.trim();
    if (!domain.trim() || !cleanName) {
      setError("请选择领域并填写专题名称");
      return;
    }
    if (keywords.length > 4) {
      setError("补充关键字最多 4 个");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await api<{ branch: DomainBranch }>("/domains/branches", {
        method: "POST",
        body: JSON.stringify({ domain: domain.trim(), name: cleanName, keywords, locked }),
      });
      onCreated(res.branch);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={title} close={() => !busy && onClose()}>
      <form className="workspace-form" onSubmit={(e) => void submit(e)}>
        <p className="workspace-note" style={{ margin: 0 }}>
          纳入「专题深挖」长期追踪，自动参与日常精筛加权，并可主动追索一手增量证据。
        </p>
        <label>
          所属领域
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
          <button type="button" className="workspace-btn" disabled={busy} onClick={onClose}>取消</button>
          <button type="submit" className="workspace-primary" disabled={busy}>
            {busy ? "提交中…" : submitLabel}
          </button>
        </div>
      </form>
    </Modal>
  );
}
