import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, Ref } from "react";
import { AppWindow, ArrowUpRight, Check, ClipboardPaste, Download, RefreshCw } from "lucide-react";
import { api, message } from "./api";
import { WEB_ORIGINAL_HINT } from "./webOriginal";
import type { ReadingWorkspaceResponse } from "./TechnicalReading";

export type OriginalView = "original" | "text";
type OriginalAction = "auto" | "paste" | "pdf" | "browser" | "browser_save" | "recapture";

export function useReadingOriginal(base: string, ws: ReadingWorkspaceResponse | null, onPrepared: (ws: ReadingWorkspaceResponse) => void, autoFetch: boolean) {
  const [busy, setBusy] = useState<OriginalAction | "">("");
  const [error, setError] = useState("");
  const [waiting, setWaiting] = useState(false);
  const [panelOpen, setPanelOpen] = useState(false);
  const requestRef = useRef<AbortController | null>(null);
  const autoAttempted = useRef(false);
  const needsDownload = Boolean(ws?.attachment.has_attachment && !ws.attachment.downloaded);
  const webCandidate = Boolean(ws && !ws.attachment.has_attachment && /^https?:\/\//i.test(ws.url));
  const needsWeb = webCandidate && (ws?.source?.coverage !== "full_text" || !ws.attachment.html_url);

  const run = useCallback(async (action: OriginalAction, text?: string) => {
    if (!ws || requestRef.current) return false;
    const controller = new AbortController();
    const { signal } = controller;
    requestRef.current = controller;
    setBusy(action);
    setError("");
    if (action === "recapture") setPanelOpen(true);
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
          : {
            mode: action === "browser" ? "visible_open" : action === "browser_save" ? "visible_save" : "full",  // auto：浏览器自动取文
            strict: true, preserve_external: action === "auto" || action === "recapture",
            refresh: action === "recapture",
          };
        next = await api<ReadingWorkspaceResponse>(`${base}/prepare`, {
          method: "POST", body: JSON.stringify(body), signal, timeoutMs: 45000,
        });
      }
      if (signal.aborted) return false;
      setWaiting(action === "browser");
      if (action === "recapture") setPanelOpen(false);  // 重抓成功即收起面板，失败保留浏览器入口
      onPrepared(next);
      return true;
    } catch (err) {
      if (!signal.aborted) setError(message(err));
      if (action === "browser" || action === "browser_save") setWaiting(false);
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
    setWaiting(false);
    setPanelOpen(false);
    autoAttempted.current = false;
  }, [ws?.target_type, ws?.target_id]);

  // 窗口里点「取回网页原文」后 Mica 侧自动跟进：轮询工作台直到全文登记，3 分钟未果则收起提示。
  const readyId = ws?.source?.id;
  const readyHtml = ws?.attachment.html_url;
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(() => {
      void (async () => {
        try {
          const next = await api<ReadingWorkspaceResponse>(`${base}/workspace`);
          const upgraded = next.source?.coverage === "full_text"
            && (next.source?.id !== readyId || Boolean(next.attachment.html_url && !readyHtml));
          if (upgraded) {
            window.clearInterval(timer);
            setWaiting(false);
            onPrepared(next);
          }
        } catch { /* 窗口流程未完成，继续等 */ }
      })();
    }, 2000);
    const stop = window.setTimeout(() => {
      window.clearInterval(timer);
      setWaiting(false);
    }, 180000);
    return () => {
      window.clearInterval(timer);
      window.clearTimeout(stop);
    };
  }, [waiting, base, readyId, readyHtml, onPrepared]);

  useEffect(() => {
    if (!autoFetch || !needsWeb || autoAttempted.current) return;
    autoAttempted.current = true;
    void run("auto");
  }, [autoFetch, needsWeb, run]);

  useEffect(() => () => requestRef.current?.abort(), []);

  return { needsDownload, needsWeb, webCandidate, panelOpen, busy, error, waiting, run };
}

type OriginalState = ReturnType<typeof useReadingOriginal>;

const actionText: Record<OriginalAction, string> = {
  auto: "正在提取网页原文…",
  paste: "正在保存正文…",
  pdf: "正在下载 PDF 原件…",
  browser: "正在打开 Mica 网页窗口…",
  browser_save: "正在保存正文…",
  recapture: "正在重新抓取网页…",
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
  const [frameLoading, setFrameLoading] = useState(false);
  const pdfUrl = ws.attachment.pdf_url;
  const htmlUrl = ws.attachment.html_url || "";
  const originalUrl = pdfUrl || htmlUrl;
  const working = locked || Boolean(source.busy);

  useEffect(() => {
    setFrameLoading(view === "original" && Boolean(originalUrl));
  }, [view, originalUrl]);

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
        {originalUrl ? (
          <div className="tr-seg" role="group" aria-label="原文视图切换">
            <button type="button" className={view === "original" ? "active" : ""} aria-pressed={view === "original"}
              onClick={() => setView("original")}>{pdfUrl ? "PDF 原件" : "网页原件"}</button>
            <button type="button" className={view === "text" ? "active" : ""} aria-pressed={view === "text"}
              onClick={() => setView("text")}>分段文本</button>
          </div>
        ) : <span className="tr-pane-label">{ws.source?.coverage === "excerpt" ? "摘要对照" : "原文对照"}</span>}
        <div className="tr-pane-subactions">
          {source.webCandidate && (
            <button type="button" className="tr-sublink-btn" disabled={working}
              title="当前网页内容不对时，重新从源站抓取原件与正文"
              onClick={() => void source.run("recapture")}>
              <RefreshCw size={13} aria-hidden="true" />
              {source.busy === "recapture" ? "正在重新抓取…" : "重新抓取"}
            </button>
          )}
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

      {(source.needsDownload || source.needsWeb || source.panelOpen || source.error || pasteOpen) && (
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
          {(source.needsWeb || source.panelOpen || pasteOpen) && (
            <>
              {!source.busy && !source.error && (
                <p>{source.waiting
                  ? "Mica 网页窗口已打开。完成验证并看到文章正文后，回到这里点「保存正文」。"
                  : "可提取网页正文用于内置伴读，或直接在原文页使用 Chrome Gemini 伴读。"}</p>
              )}
              <div className="tr-guide-actions">
                {source.waiting && (
                  <button type="button" className="v5-btn primary" disabled={working} onClick={() => void source.run("browser_save")}>
                    <Check size={14} aria-hidden="true" /> 保存正文
                  </button>
                )}
                <button type="button" className="v5-btn" disabled={working} onClick={() => void source.run("browser")}>
                  <AppWindow size={14} aria-hidden="true" /> 用浏览器打开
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

      {view === "original" && originalUrl ? (
        <>
          {frameLoading && <p className="workspace-note" role="status">网页原件加载中…</p>}
          <iframe className="tr-pdf-frame" src={originalUrl} title={ws.title} sandbox={pdfUrl ? undefined : ""}
            referrerPolicy="no-referrer" onLoad={() => setFrameLoading(false)} />
          {!frameLoading && <p className="workspace-note">{WEB_ORIGINAL_HINT}</p>}
        </>
      ) : (
        <div className="tr-source-scroll">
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
            <p className="workspace-note">暂无分段正文。{originalUrl && "可切换到原件视图阅读。"}</p>
          )}
        </div>
      )}
    </section>
  );
}
