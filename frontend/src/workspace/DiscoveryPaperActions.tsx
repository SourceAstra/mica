import { useState } from "react";
import { Bookmark, Check, Download } from "lucide-react";
import { api, message } from "./api";
import { libraryLocation } from "./routes";
import { KeepTopicsModal } from "./TopicTagsModal";
import type { DiscoveryPaper } from "./types";

export function DiscoveryPaperActions({ paper, title, suggestedTopic, disabled, onSaved }: {
  paper: DiscoveryPaper;
  title: string;
  suggestedTopic?: string;
  disabled?: boolean;
  onSaved: () => void;
}) {
  const [updated, setUpdated] = useState<DiscoveryPaper | null>(null);
  const [busy, setBusy] = useState(false);
  const [pickingTopics, setPickingTopics] = useState(false);
  const [error, setError] = useState("");
  const { candidate_id, downloaded, item_id } = updated ?? paper;
  const path = `/discovery/papers/${encodeURIComponent(candidate_id)}`;
  const downloadUrl = `/api/v1${path}/pdf`;
  const action = downloaded ? "收藏智库" : "存原件";

  const savePdf = async () => {
    setBusy(true);
    setError("");
    try {
      const result = await api<DiscoveryPaper>(`${path}/pdf`, {
        method: "POST",
        body: "{}",
        timeoutMs: 65000,
      });
      setUpdated(result);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const keep = async (topics: string[]) => {
    const result = await api<DiscoveryPaper>(`${path}/keep`, {
      method: "POST",
      body: JSON.stringify({ topics }),
      timeoutMs: 65000,
    });
    setUpdated(result);
    setPickingTopics(false);
    if (result.item_id) onSaved();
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
          onClick={() => downloaded ? setPickingTopics(true) : void savePdf()}
          title={downloaded ? "将已存的原始资料和可提取文本加入智库" : "把论文原件存入本机工作区，供精读与收藏使用"}
        >
          {downloaded ? <Bookmark size={14} aria-hidden="true" /> : <Download size={14} aria-hidden="true" />}
          {busy ? "存原件中…" : action}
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
      {pickingTopics && (
        <KeepTopicsModal
          title={title}
          suggestedTopic={suggestedTopic}
          onClose={() => setPickingTopics(false)}
          onConfirm={keep}
        />
      )}
    </div>
  );
}
