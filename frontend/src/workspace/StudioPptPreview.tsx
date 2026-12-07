import { useEffect, useState } from "react";
import { ArrowUpRight, Download } from "lucide-react";

export type PresentationDeck = {
  name: string;
  format: "ppt" | "pptx" | "pdf";
  download_url: string;
  preview_url: string | null;
};

export type PresentationStatus = {
  decks: PresentationDeck[];
  generation_enabled: boolean;
  stale?: boolean;
};

// 内嵌在创作台画布的「演讲 PPT」页签里，与智库读 PDF 原件同一做法：iframe 直接加载预览 PDF。
export function StudioPptPreview({
  decks,
  stale = false,
  busy = false,
  canRegenerate = false,
  onRegenerate,
}: {
  decks: PresentationDeck[];
  stale?: boolean;
  busy?: boolean;
  canRegenerate?: boolean;
  onRegenerate?: () => void;
}) {
  const [selected, setSelected] = useState("");
  const [checked, setChecked] = useState<{ url: string; ready: boolean } | null>(null);
  const deck = decks.find((candidate) => candidate.name === selected) ?? decks[0];
  const previewUrl = deck?.preview_url;

  useEffect(() => {
    if (!previewUrl) return;
    const controller = new AbortController();
    void fetch(previewUrl, { method: "HEAD", signal: controller.signal })
      .then((response) => {
        if (!controller.signal.aborted) {
          setChecked({ url: previewUrl, ready: response.ok });
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setChecked({ url: previewUrl, ready: false });
      });
    return () => controller.abort();
  }, [previewUrl]);

  if (!deck) return null;
  const ready = Boolean(previewUrl && checked?.url === previewUrl && checked.ready);
  const loading = Boolean(previewUrl && checked?.url !== previewUrl);
  return (
    <section className="studio-ppt" aria-label="演讲 PPT">
      <div className="studio-ppt-toolbar">
        {decks.length > 1 ? (
          <select aria-label="选择演示文件" value={deck.name} onChange={(event) => setSelected(event.target.value)}>
            {decks.map((file) => <option key={file.name} value={file.name}>{file.name}</option>)}
          </select>
        ) : (
          <strong className="studio-ppt-name">{deck.name}</strong>
        )}
        <div className="studio-ppt-actions">
          {canRegenerate && onRegenerate && (
            <button
              type="button"
              className={stale ? "workspace-primary" : "workspace-btn"}
              disabled={busy}
              onClick={onRegenerate}
            >
              {busy ? "正在生成…" : stale ? "内容/配置已更新 · 重新生成" : "重新生成"}
            </button>
          )}
          {ready && (
            <a className="workspace-btn" href={previewUrl ?? undefined} target="_blank" rel="noreferrer">
              <ArrowUpRight size={14} aria-hidden="true" /> 新窗口查看
            </a>
          )}
          <a className="workspace-btn" href={deck.download_url} download={deck.name}>
            <Download size={14} aria-hidden="true" /> 下载 {deck.format.toUpperCase()}
          </a>
        </div>
      </div>
      {ready ? (
        <iframe className="studio-ppt-frame" title={deck.name} src={previewUrl ?? undefined} />
      ) : (
        <div className="studio-ppt-preview-state" role="status">
          {loading ? "正在准备预览…" : "当前无法内嵌预览，可下载原件打开。"}
        </div>
      )}
    </section>
  );
}
