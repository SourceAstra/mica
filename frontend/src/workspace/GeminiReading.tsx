import { useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { ArrowUpRight, BookmarkPlus, Check, Clipboard, Download, Pencil } from "lucide-react";
import { api, message } from "./api";
import { MarkdownView } from "./MarkdownView";

export type ExternalReadingReport = { markdown: string; updated_at: string };

export function GeminiReading({
  apiBase,
  revision,
  report,
  sourceUrl,
  downloadUrl,
  privateSource,
  language,
  onReportChange,
  onSaveNote,
  savingNote,
  savedNote,
  evaluationSlot,
}: {
  apiBase: string;
  revision: string | null;
  report: ExternalReadingReport | null;
  sourceUrl: string;
  downloadUrl: string;
  privateSource: boolean;
  language: string;
  onReportChange: (report: ExternalReadingReport | null) => void;
  onSaveNote: () => void;
  savingNote: boolean;
  savedNote: boolean;
  evaluationSlot?: ReactNode;
}) {
  const [draft, setDraft] = useState(report?.markdown || "");
  const [editing, setEditing] = useState(!report);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [copyStatus, setCopyStatus] = useState<"idle" | "copied" | "manual">("idle");

  const prompt = [
    "请只根据当前标签页的原文或我添加的附件，用 Markdown 做技术伴读。",
    `输出语言${language === "source" ? "沿用原文" : `使用 ${language}`}。`,
    "依次写核心论点、关键机制、实验数据与比较条件、局限和值得追问的问题。",
    "数字和关键结论附上可核对的页码、章节、图表或简短原文引用。只读到摘要或部分内容时说明范围，缺失的证据写‘原文未提供’。",
    !privateSource && sourceUrl && !downloadUrl ? `原文地址 ${sourceUrl}` : "",
  ].filter(Boolean).join("\n");

  async function copyPrompt() {
    try {
      await navigator.clipboard.writeText(prompt);
      setCopyStatus("copied");
    } catch {
      setCopyStatus("manual");
    }
  }

  async function changeReport(markdown: string | null) {
    if (!revision || saving) return;
    setSaving(true);
    setError("");
    try {
      const result = await api<{ external_report: ExternalReadingReport | null }>(`${apiBase}/external-report`, {
        method: markdown === null ? "DELETE" : "PUT",
        body: JSON.stringify({ revision, ...(markdown === null ? {} : { markdown }) }),
      });
      onReportChange(result.external_report);
      setDraft(result.external_report?.markdown || "");
      setEditing(!result.external_report);
    } catch (e) {
      setError(message(e));
    } finally {
      setSaving(false);
    }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (draft.trim()) void changeReport(draft);
  }

  return (
    <section className="tr-gemini" aria-label="Gemini 伴读">
      <header className="tr-guide-heading">
        <h3>Gemini 伴读</h3>
        <span className="v5-badge mica">Mica 0 Token</span>
      </header>
      <div className="tr-gemini-handoff">
        <p>
          在原文标签页点击 Chrome 工具栏的「问问 Gemini」，粘贴提示词。
          {downloadUrl && "PDF 可在 Chrome 中直接打开，也可下载到设备。"}
        </p>
        {privateSource && <p>这是本地资料。请确认可以分享，再把原件交给 Gemini。</p>}
        <div className="tr-guide-actions">
          {sourceUrl && <a className="v5-btn" href={sourceUrl} target="_blank" rel="noreferrer">
            <ArrowUpRight size={14} aria-hidden="true" /> 打开原文
          </a>}
          {downloadUrl && <a className="v5-btn" href={downloadUrl}>
            <Download size={14} aria-hidden="true" /> 下载到设备
          </a>}
          <button type="button" className="v5-btn soft" onClick={() => void copyPrompt()}>
            {copyStatus === "copied" ? <Check size={14} aria-hidden="true" /> : <Clipboard size={14} aria-hidden="true" />}
            {copyStatus === "copied" ? "已复制提示词" : "复制提示词"}
          </button>
        </div>
        {copyStatus === "manual" && <textarea className="tr-gemini-text" rows={5} readOnly
          aria-label="手动复制提示词" value={prompt} onFocus={(event) => event.currentTarget.select()} />}
      </div>

      {error && <p className="workspace-error" role="alert">{error}</p>}
      {!revision && <p className="workspace-note">原件暂时无法绑定，刷新后再导入伴读结果。</p>}

      {editing ? (
        <form className="tr-gemini-result" onSubmit={save}>
          <label className="tr-gemini-field">
            粘贴 Gemini 的伴读结果
            <textarea className="tr-gemini-text" rows={8} value={draft} disabled={saving}
              onChange={(event) => setDraft(event.target.value)} placeholder="接受 Markdown 或纯文本" />
          </label>
          <div className="tr-guide-actions">
            <button type="submit" className="v5-btn primary" disabled={!revision || !draft.trim() || saving}>
              {saving ? "正在保存…" : "保存伴读结果"}
            </button>
            {report && <button type="button" className="v5-btn" disabled={saving} onClick={() => {
              setDraft(report.markdown);
              setError("");
              setEditing(false);
            }}>取消编辑</button>}
          </div>
        </form>
      ) : report && (
        <div className="tr-gemini-result">
          <div className="tr-gemini-report-head">
            <span className="tr-provenance">Gemini 外部导入 · 引文待核对</span>
            <div className="tr-guide-actions">
              <button type="button" className="v5-btn soft" disabled={savingNote || savedNote || saving} onClick={onSaveNote}>
                {savedNote ? <Check size={14} aria-hidden="true" /> : <BookmarkPlus size={14} aria-hidden="true" />}
                {savedNote ? "已存笔记" : "存为智库笔记"}
              </button>
              <button type="button" className="v5-btn" disabled={saving} onClick={() => { setError(""); setEditing(true); }}>
                <Pencil size={14} aria-hidden="true" /> 编辑
              </button>
            </div>
          </div>
          <MarkdownView content={report.markdown} allowRemoteImages={false} />
          {evaluationSlot}
          <button type="button" className="v5-btn tr-gemini-remove" disabled={!revision || saving || savingNote} onClick={() => {
            if (window.confirm("删除这篇原文的 Gemini 伴读结果？")) void changeReport(null);
          }}>删除导入结果</button>
        </div>
      )}
    </section>
  );
}
