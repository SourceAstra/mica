import { useState } from "react";
import { Bookmark, Check, Download } from "lucide-react";
import { api, message } from "./api";
import { libraryLocation } from "./routes";
import type { DiscoveryPaper } from "./types";

export function DiscoveryPaperActions({ paper, disabled, onSaved }: {
  paper: DiscoveryPaper;
  disabled?: boolean;
  onSaved: () => void;
}) {
  const [updated, setUpdated] = useState<DiscoveryPaper | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { candidate_id, downloaded, item_id } = updated ?? paper;
  const path = `/discovery/papers/${encodeURIComponent(candidate_id)}`;
  const downloadUrl = `/api/v1${path}/pdf`;
  const action = downloaded ? "收藏智库" : "存原件";

  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      const result = await api<DiscoveryPaper>(`${path}/${downloaded ? "keep" : "pdf"}`, {
        method: "POST",
        body: "{}",
        timeoutMs: 65000,
      });
      setUpdated(result);
      if (downloaded && result.item_id) onSaved();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="discovery-paper-actions">
      {item_id ? (
        <a className="v5-btn soft" href={libraryLocation("materials", item_id)}>
          <Check size={14} aria-hidden="true" /> 已收藏 · 打开资料
        </a>
      ) : (
        <button
          type="button"
          className="v5-btn"
          disabled={disabled || busy}
          aria-busy={busy}
          onClick={() => void submit()}
          title={downloaded ? "将已存的原始资料和可提取文本加入智库" : "把论文原件存入本机工作区，供精读与收藏使用"}
        >
          {downloaded ? <Bookmark size={14} aria-hidden="true" /> : <Download size={14} aria-hidden="true" />}
          {busy ? (downloaded ? "收藏中…" : "存原件中…") : action}
        </button>
      )}
      {downloaded && (
        <a
          className="v5-btn"
          href={item_id ? `/api/v1/library/${encodeURIComponent(item_id)}/original` : downloadUrl}
          download
        >
          <Download size={14} aria-hidden="true" /> 另存 PDF
        </a>
      )}
      {error && <div className="discovery-paper-error" role="alert">{error}</div>}
    </div>
  );
}
