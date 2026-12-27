import { useState } from "react";
import { api, message } from "./api";
import { TermsInput } from "./DiscoveryProfileEditor";
import type { DomainBranch } from "./types";
import { Modal } from "./ui";

// 专题研究关键字：专题名的词只读展示，补充关键字可编辑；保存后本专题所有深挖都带上
export function DigKeywordsModal({ branch, onClose, onSaved }: {
  branch: DomainBranch;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [extras, setExtras] = useState(branch.keywords);
  const [error, setError] = useState("");

  const save = async () => {
    setError("");
    try {
      await api(`/domains/branches/${encodeURIComponent(branch.id)}/keywords`, { method: "POST", body: JSON.stringify({ keywords: extras }) });
      onSaved();
    } catch (err) {
      setError(message(err));
    }
  };

  return (
    <Modal title="深挖关键字" close={onClose}>
      <div className="workspace-form">
        <p className="workspace-note">{branch.domain} / {branch.name}</p>
        <div className="v5-chips">
          {branch.base_terms.map((term) => (
            <span key={term} className="v5-chip" title="来自专题名，随专题名自动更新">{term}</span>
          ))}
        </div>
        <TermsInput label="补充关键字（最多 4 个）" value={extras} onChange={setExtras} />
        <p className="workspace-note">补充的关键字各成一条检索，排在专题名检索之后；每多一个，每次深挖多一次联网搜索。</p>
        {error && <p className="workspace-error" role="alert">{error}</p>}
        <div className="workspace-actions">
          <button type="button" className="workspace-btn" onClick={onClose}>取消</button>
          <button type="button" className="workspace-primary" onClick={() => void save()}>保存</button>
        </div>
      </div>
    </Modal>
  );
}
