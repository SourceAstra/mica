import { useState } from "react";
import type { ReactNode } from "react";
import { ArrowUpRight, BookmarkPlus, Check, Clipboard, Download } from "lucide-react";
import { api, message } from "./api";
import { MarkdownView } from "./MarkdownView";
import { ReadingReportEditor } from "./ReadingReportEditor";
import type { ReadingCardClaim } from "./types";

export type ExternalReadingReport = { markdown: string; updated_at: string };

export function GeminiReading({
  apiBase,
  revision,
  report,
  sourceUrl,
  attachment,
  onOpenSource,
  privateSource,
  prompt,
  onReportChange,
  onEdit,
  editor,
  onSaveNote,
  savingNote,
  savedNote,
}: {
  apiBase: string;
  revision: string | null;
  report: ExternalReadingReport | null;
  sourceUrl: string;
  attachment: { kind: "pdf" | null; pdf_url: string; download_url: string };
  onOpenSource: () => void;
  privateSource: boolean;
  prompt: string;
  onReportChange: (report: ExternalReadingReport | null, revision: string, claim?: ReadingCardClaim | null, title?: string) => void;
  onEdit: () => void;
  editor: ReactNode;
  onSaveNote: () => void;
  savingNote: boolean;
  savedNote: boolean;
}) {
  const [error, setError] = useState("");
  const [copied, setCopied] = useState<"" | "main" | "verdict">("");
  const [manualText, setManualText] = useState("");

  const isPdf = attachment.kind === "pdf";

  async function copyText(text: string, kind: "main" | "verdict") {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(kind);
      setManualText("");
    } catch {
      setCopied("");
      setManualText(text);
    }
  }

  async function copyVerdict() {
    setError("");
    try {
      const { prompt } = await api<{ prompt: string }>(`${apiBase}/chat?copy_preset=value_assessment`);
      await copyText(prompt, "verdict");
    } catch (e) {
      setError(message(e));
    }
  }

  async function importReport(markdown: string, revision: string) {
    const result = await api<{ external_report: ExternalReadingReport | null; reading_claim?: ReadingCardClaim | null; title?: string }>(`${apiBase}/external-report`, {
      method: "PUT",
      body: JSON.stringify({ revision, markdown }),
    });
    onReportChange(result.external_report, revision, result.reading_claim, result.title);
  }

  const copyAction = (
    <>
      <button type="button" className="v5-btn soft" onClick={() => void copyText(prompt, "main")}>
        {copied === "main" ? <Check size={14} aria-hidden="true" /> : <Clipboard size={14} aria-hidden="true" />}
        {copied === "main" ? "已复制提示词" : isPdf ? "复制 PDF 伴读提示词" : "复制提示词"}
      </button>
      <button type="button" className="v5-btn soft" onClick={() => void copyVerdict()}>
        {copied === "verdict" ? <Check size={14} aria-hidden="true" /> : <Clipboard size={14} aria-hidden="true" />}
        {copied === "verdict" ? "已复制研判提示词" : "复制价值研判（读完后追问）"}
      </button>
    </>
  );

  const handoff = (
    <div className="tr-gemini-handoff">
      {privateSource && <p>这是本地资料。请确认可以分享，再把原件交给 Gemini。</p>}
      {isPdf ? (
        <div className="tr-gemini-pdf-handoff">
          <h4>用 Chrome Gemini 阅读 PDF</h4>
          {attachment.pdf_url ? (
            <>
              <div className="tr-guide-actions">
                <a className="v5-btn primary" href={attachment.pdf_url} target="_blank" rel="noreferrer">
                  <ArrowUpRight size={14} aria-hidden="true" /> 打开原文
                </a>
                {copyAction}
              </div>
              <p>在现有 Gemini 对话中用「@」选中新开的 PDF 标签页。确认共享栏显示该 PDF，再粘贴提示词。</p>
              {attachment.download_url && <p>侧栏提供「添加文件」时，也可选取原件。需要本机副本时，可 <a
                className="tr-sublink" href={attachment.download_url} download>
                <Download size={13} aria-hidden="true" /> 另存 PDF 到设备
              </a>。</p>}
            </>
          ) : (
            <button type="button" className="v5-btn" onClick={onOpenSource}>前往原文区下载 PDF</button>
          )}
        </div>
      ) : (
        <>
          <p>在原文标签页点击 Chrome 工具栏的「问问 Gemini」，粘贴提示词。</p>
          <div className="tr-guide-actions">
            {sourceUrl && <a className="v5-btn" href={sourceUrl} target="_blank" rel="noreferrer">
              <ArrowUpRight size={14} aria-hidden="true" /> 打开原文
            </a>}
            {copyAction}
          </div>
        </>
      )}
      <p>Gemini 的可用性和额度依你的 Google 账号而定。</p>
      {manualText && <textarea className="tr-gemini-text" rows={5} readOnly
        aria-label="手动复制提示词" value={manualText} onFocus={(event) => event.currentTarget.select()} />}
    </div>
  );

  return (
    <section className="tr-gemini" aria-label="Gemini 伴读">
      <header className="tr-guide-heading">
        <h3>Gemini 伴读</h3>
        <span className="v5-badge mica">Mica 0 Token</span>
      </header>
      {!report && handoff}

      {error && <p className="workspace-error" role="alert">{error}</p>}
      {!revision && <p className="workspace-note">原件暂时无法绑定，刷新后再导入伴读结果。</p>}

      {editor ?? (!report ? (
        <ReadingReportEditor revision={revision} onSave={importReport} />
      ) : (
        <div className="tr-gemini-result">
          <div className="tr-gemini-report-head">
            <span className="tr-provenance">Gemini 外部导入 · 引文待核对</span>
            <div className="tr-guide-actions">
              <button type="button" className="v5-btn soft" disabled={!revision || savingNote} onClick={onEdit}>编辑伴读结果</button>
              <button type="button" className="v5-btn soft" disabled={savingNote || savedNote} onClick={onSaveNote}>
                {savedNote ? <Check size={14} aria-hidden="true" /> : <BookmarkPlus size={14} aria-hidden="true" />}
                {savedNote ? "已存笔记" : "存为智库笔记"}
              </button>
            </div>
          </div>
          <MarkdownView content={report.markdown} allowRemoteImages={false} />
        </div>
      ))}
    </section>
  );
}
