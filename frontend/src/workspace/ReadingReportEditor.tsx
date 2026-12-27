import { useState } from "react";
import type { FormEvent } from "react";
import { message } from "./api";

export function ReadingReportEditor({ revision, initialMarkdown = "", onSave, onCancel, onDirtyChange }: {
  revision: string | null;
  initialMarkdown?: string;
  onSave: (markdown: string, revision: string) => Promise<void>;
  onCancel?: () => void;
  onDirtyChange?: (dirty: boolean) => void;
}) {
  const [draft, setDraft] = useState(initialMarkdown);
  const [draftRevision, setDraftRevision] = useState(revision);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const stale = Boolean(draft.trim() && draftRevision !== revision);
  const canSave = Boolean(revision && draft.trim() && !stale && !saving);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!revision || !canSave) return;
    setSaving(true);
    setError("");
    try {
      await onSave(draft, revision);
    } catch (err) {
      setError(message(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="tr-report-editor" onSubmit={(event) => void save(event)}>
      <label className="tr-gemini-field">
        {onCancel ? "编辑伴读结果" : "粘贴 Gemini 的伴读结果"}
        <textarea className="tr-gemini-text" rows={onCancel ? 12 : 8} value={draft} disabled={saving}
          onChange={(event) => {
            if (!draft.trim()) setDraftRevision(revision);
            setDraft(event.target.value);
            onDirtyChange?.(event.target.value !== initialMarkdown);
          }} placeholder="接受 Markdown 或纯文本" />
      </label>
      {stale && <p className="workspace-note" role="status">原文或伴读版本已更新，请重新打开后编辑。</p>}
      {error && <p className="workspace-error" role="alert">{error}</p>}
      <div className="tr-guide-actions">
        <button type="submit" className="v5-btn primary" disabled={!canSave}>{saving ? "正在保存…" : "保存伴读结果"}</button>
        {onCancel && <button type="button" className="v5-btn" onClick={onCancel} disabled={saving}>取消编辑</button>}
      </div>
    </form>
  );
}
