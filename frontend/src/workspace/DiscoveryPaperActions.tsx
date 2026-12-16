import { useEffect, useState } from "react";
import { Bookmark, Check, Download, ExternalLink } from "lucide-react";
import { api, message } from "./api";
import { libraryLocation } from "./routes";
import { KeepTopicsModal } from "./TopicTagsModal";
import type { DiscoveryPaper } from "./types";

export function DiscoveryPaperActions({ paper, title, suggestedDomain, disabled, showOriginalActions = true, onSaved }: {
  paper: DiscoveryPaper;
  title: string;
  suggestedDomain?: string;
  disabled?: boolean;
  showOriginalActions?: boolean;
  onSaved: (itemId: string) => void;
}) {
  const [updated, setUpdated] = useState<DiscoveryPaper | null>(null);
  const [busy, setBusy] = useState(false);
  const [pickingTopics, setPickingTopics] = useState(false);
  const [error, setError] = useState("");
  const { candidate_id, downloaded, item_id } = updated ?? paper;
  const path = `/discovery/papers/${encodeURIComponent(candidate_id)}`;
  const downloadUrl = `/api/v1${path}/pdf`;

  useEffect(() => setUpdated(null), [paper.downloaded, paper.item_id]);

  const downloadPdf = async () => {
    setUpdated(await api<DiscoveryPaper>(`${path}/pdf`, { method: "POST", body: "{}", timeoutMs: 65000 }));
  };

  const savePdf = async () => {
    setBusy(true);
    setError("");
    try {
      await downloadPdf();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  // 入库不再顺带下载：未下载时提示先点「下载原件」，入库本身不等待网络
  const keep = async (topics: string[], domain: string) => {
    const result = await api<DiscoveryPaper>(`${path}/keep`, {
      method: "POST",
      body: JSON.stringify({ topics, domain }),
      timeoutMs: 65000,
    });
    setUpdated(result);
    setPickingTopics(false);
    if (result.item_id) onSaved(result.item_id);
  };

  return (
    <div className="discovery-paper-actions">
      {showOriginalActions && !downloaded && (
        <button type="button" className="v5-btn" disabled={disabled || busy} aria-busy={busy} onClick={() => void savePdf()}>
          <Download size={14} aria-hidden="true" /> {busy ? "下载中…" : "下载原件"}
        </button>
      )}
      {item_id ? (
        <a className="v5-btn soft" href={libraryLocation("materials", item_id)}
          target={showOriginalActions ? undefined : "_blank"} rel="noreferrer">
          <Check size={14} aria-hidden="true" /> 打开智库资料
        </a>
      ) : (
        <button
          type="button"
          className="v5-btn"
          disabled={disabled || busy}
          title={downloaded ? undefined : "入库前请先下载原件"}
          onClick={() =>
            downloaded
              ? setPickingTopics(true)
              : setError("入库前请先下载原件：点「下载原件」，下载完成后即可存入智库。")
          }
        >
          <Bookmark size={14} aria-hidden="true" /> 存入智库
        </button>
      )}
      {showOriginalActions && downloaded && !item_id && (
        <a className="v5-btn" href={`${downloadUrl}?inline=1`} target="_blank" rel="noreferrer">
          <ExternalLink size={14} aria-hidden="true" /> 阅读 PDF
        </a>
      )}
      {showOriginalActions && downloaded && (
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
          suggestedDomain={suggestedDomain}
          onClose={() => setPickingTopics(false)}
          onConfirm={keep}
        />
      )}
    </div>
  );
}
