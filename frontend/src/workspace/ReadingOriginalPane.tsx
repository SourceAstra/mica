import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, Ref } from "react";
import { ArrowUpRight, ClipboardPaste, Download, RefreshCw } from "lucide-react";
import { api, message } from "./api";
import type { ReadingWorkspaceResponse } from "./TechnicalReading";

export type OriginalView = "original" | "text";
type OriginalAction = "auto" | "full" | "paste" | "pdf";

export function useReadingOriginal(base: string, ws: ReadingWorkspaceResponse | null, onPrepared: (ws: ReadingWorkspaceResponse) => void, autoFetch: boolean) {
  const [busy, setBusy] = useState<OriginalAction | "">("");
  const [error, setError] = useState("");
  const requestRef = useRef<AbortController | null>(null);
  const autoAttempted = useRef(false);
  const needsDownload = Boolean(ws?.attachment.has_attachment && !ws.attachment.downloaded);
  const webCandidate = Boolean(ws?.target_type === "candidate" && !ws.attachment.has_attachment && /^https?:\/\//i.test(ws.url));
  const needsWeb = webCandidate && ws?.source?.coverage !== "full_text";

  const run = useCallback(async (action: OriginalAction, text?: string) => {
    if (!ws || requestRef.current) return false;
    const controller = new AbortController();
    const { signal } = controller;
    requestRef.current = controller;
    setBusy(action);
    setError("");
    try {
      let next: ReadingWorkspaceResponse;
      if (action === "pdf") {
        await api(`/discovery/papers/${encodeURIComponent(ws.target_id)}/pdf`, {
          method: "POST", body: "{}", signal, timeoutMs: 90000,
        });
        next = await api<ReadingWorkspaceResponse>(`${base}/workspace`, { signal });
      } else {
        const body = action === "paste"
          ? { mode: action, text, material_revision: ws.material_revision }
          : { mode: "full", strict: true, preserve_external: action === "auto" };
        next = await api<ReadingWorkspaceResponse>(`${base}/prepare`, {
          method: "POST", body: JSON.stringify(body), signal, timeoutMs: 45000,
        });
      }
      if (signal.aborted) return false;
      onPrepared(next);
      return true;
    } catch (err) {
      if (!signal.aborted) setError(message(err));
      return false;
    } finally {
      if (requestRef.current === controller) {
        requestRef.current = null;
        if (!signal.aborted) setBusy("");
      }
    }
  }, [base, onPrepared, ws]);

  useEffect(() => {
    requestRef.current?.abort();
    requestRef.current = null;
    setBusy("");
    setError("");
    autoAttempted.current = false;
  }, [ws?.target_type, ws?.target_id]);

  useEffect(() => {
    if (!autoFetch || !needsWeb || autoAttempted.current) return;
    autoAttempted.current = true;
    void run("auto");
  }, [autoFetch, needsWeb, run]);

  useEffect(() => () => requestRef.current?.abort(), []);

  return { needsDownload, needsWeb, busy, error, run };
}

type OriginalState = ReturnType<typeof useReadingOriginal>;

const actionText: Record<OriginalAction, string> = {
  auto: "正在提取网页原文…",
  full: "正在提取网页原文…",
  paste: "正在保存正文…",
  pdf: "正在下载 PDF 原件…",
};

export function ReadingOriginalPane({ ws, view, setView, activePassageId, sourceUrl, source, locked, paneRef }: {
  ws: ReadingWorkspaceResponse;
  view: OriginalView;
  setView: (view: OriginalView) => void;
  activePassageId: string;
  sourceUrl: string;
  source: OriginalState;
  locked: boolean;
  paneRef: Ref<HTMLElement>;
}) {
  const [pasteOpen, setPasteOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const pdfUrl = ws.attachment.pdf_url;
  const working = locked || Boolean(source.busy);

  useEffect(() => {
    setPasteOpen(false);
    setDraft("");
  }, [ws.target_type, ws.target_id]);

  async function pasteOriginal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft.trim() || working) return;
    if (await source.run("paste", draft)) {
      setDraft("");
      setPasteOpen(false);
      setView("text");
    }
  }

  function downloadText() {
    const paragraphs = ws.passages.map(({ id, locator, quote }) => `[${id}] ${locator}\n${quote}`);
    const text = [ws.title, sourceUrl, ...paragraphs].filter(Boolean).join("\n\n");
    const href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = href;
    link.download = `${ws.title.replace(/[\\/:*?"<>|]/g, "_").slice(0, 48) || "article"}.txt`;
    link.click();
    URL.revokeObjectURL(href);
  }

  return (
    <section ref={paneRef} tabIndex={-1} className="tr-pane tr-source-pane" aria-label="原文对照">
      <div className="tr-pane-subbar tr-source-subbar">
        {pdfUrl ? (
          <div className="tr-seg" role="group" aria-label="原文视图切换">
            <button type="button" className={view === "original" ? "active" : ""} aria-pressed={view === "original"}
              onClick={() => setView("original")}>PDF 原件</button>
            <button type="button" className={view === "text" ? "active" : ""} aria-pressed={view === "text"}
              onClick={() => setView("text")}>分段文本</button>
          </div>
        ) : <span className="tr-pane-label">{ws.source?.coverage === "excerpt" ? "摘要对照" : "原文对照"}</span>}
        <div className="tr-pane-subactions">
          {ws.attachment.download_url ? (
            <a className="tr-sublink" href={ws.attachment.download_url} download>
              <Download size={13} aria-hidden="true" /> 下载到设备
            </a>
          ) : ws.passages.length > 0 && (
            <button type="button" className="tr-sublink-btn" onClick={downloadText}>
              <Download size={13} aria-hidden="true" /> 下载分段文本
            </button>
          )}
        </div>
      </div>

      {view === "original" && pdfUrl ? (
        <iframe className="tr-pdf-frame" src={pdfUrl} title={ws.title} />
      ) : (
        <div className="tr-source-scroll">
          {(source.needsDownload || source.needsWeb || source.error || pasteOpen) && (
            <div className="tr-source-prepare">
              {source.busy && <p role="status">{actionText[source.busy]}</p>}
              {source.error && <p className="workspace-error" role="alert">{source.error}</p>}
              {source.needsDownload && (
                <>
                  <h3>先下载 PDF 原件</h3>
                  <button type="button" className="v5-btn primary" disabled={working} onClick={() => void source.run("pdf")}>
                    <Download size={15} aria-hidden="true" /> 下载 PDF 原件
                  </button>
                </>
              )}
              {(source.needsWeb || pasteOpen) && (
                <>
                  {!source.busy && !source.error && (
                    <p>可提取网页正文用于内置伴读，或直接在原文页使用 Chrome Gemini 伴读。</p>
                  )}
                  <div className="tr-guide-actions">
                    <button type="button" className="v5-btn" disabled={working} onClick={() => void source.run("full")}>
                      <RefreshCw size={14} aria-hidden="true" /> {source.error ? "重试提取" : "提取网页原文"}
                    </button>
                    <button type="button" className="v5-btn" aria-expanded={pasteOpen} onClick={() => setPasteOpen((open) => !open)}>
                      <ClipboardPaste size={14} aria-hidden="true" /> 手动粘贴正文
                    </button>
                    {sourceUrl && <a className="v5-btn" href={sourceUrl} target="_blank" rel="noreferrer">
                      <ArrowUpRight size={14} aria-hidden="true" /> 新标签页打开原文
                    </a>}
                  </div>
                  {pasteOpen && (
                    <form className="tr-source-paste" onSubmit={(event) => void pasteOriginal(event)}>
                      <label>
                        用于伴读的公开正文
                        <textarea className="tr-gemini-text" rows={6} value={draft} maxLength={200000}
                          onChange={(event) => setDraft(event.target.value)} placeholder="在原文页 Ctrl+A 全选复制后粘贴纯文本" />
                      </label>
                      <button type="submit" className="v5-btn primary" disabled={working || !draft.trim()}>导入正文</button>
                    </form>
                  )}
                </>
              )}
            </div>
          )}
          {ws.passages.map(({ id, locator, quote }) => (
            <article key={id} id={`tr-passage-${id}`} className={`tr-passage${activePassageId === id ? " active" : ""}`}>
              <header className="tr-passage-head">
                <span className="tr-passage-id">{id}</span>
                <span className="tr-passage-loc">{locator}</span>
              </header>
              <p>{quote}</p>
            </article>
          ))}
          {!ws.passages.length && !source.needsDownload && !source.needsWeb && (
            <p className="workspace-note">暂无分段正文。{pdfUrl && "可切换到 PDF 原件视图阅读。"}</p>
          )}
        </div>
      )}
    </section>
  );
}
