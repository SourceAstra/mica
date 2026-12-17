import { useEffect, useState } from "react";
import { Bookmark, Check } from "lucide-react";
import { api, message } from "./api";
import { readerLocation } from "./routes";
import { KeepTopicsModal } from "./TopicTagsModal";
import type { DiscoveryPaper } from "./types";

export function DiscoveryPaperActions({ paper, title, suggestedDomain, disabled, openInNewTab = false, onDownloaded, onSaved }: {
  paper: DiscoveryPaper;
  title: string;
  suggestedDomain?: string;
  disabled?: boolean;
  openInNewTab?: boolean;
  onDownloaded?: () => void;
  onSaved: (itemId: string) => void;
}) {
  const [updated, setUpdated] = useState<DiscoveryPaper | null>(null);
  const [busy, setBusy] = useState(false);
  const [pickingTopics, setPickingTopics] = useState(false);
  const [error, setError] = useState("");
  const { candidate_id, downloaded, item_id } = updated ?? paper;
  const path = `/discovery/papers/${encodeURIComponent(candidate_id)}`;

  useEffect(() => setUpdated(null), [paper.downloaded, paper.item_id]);

  // 入库前若尚未下载 PDF 原件，自动取回原件后直接弹出专栏选择（一步直达）
  const openKeep = async () => {
    if (downloaded) {
      setPickingTopics(true);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await api<DiscoveryPaper>(`${path}/pdf`, { method: "POST", body: "{}", timeoutMs: 65000 });
      setUpdated(res);
      if (res.downloaded) {
        onDownloaded?.();
        setPickingTopics(true);
      }
    } catch (e) {
      setError(`下载原件失败：${message(e)}。可点「取回原文」在阅读器中重试。`);
    } finally {
      setBusy(false);
    }
  };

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
      {item_id ? (
        <a className="v5-btn soft" href={readerLocation("item", item_id)}
          target={openInNewTab ? "_blank" : undefined} rel="noreferrer">
          <Check size={14} aria-hidden="true" /> 打开智库资料
        </a>
      ) : (
        <button
          type="button"
          className="v5-btn"
          disabled={disabled || busy}
          aria-busy={busy}
          title={downloaded ? undefined : "点击将自动下载 PDF 原件并收入智库"}
          onClick={() => void openKeep()}
        >
          <Bookmark size={14} aria-hidden="true" /> {busy ? "正在下载原件…" : "收入智库"}
        </button>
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
