import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Download, Ellipsis, RotateCcw, Tag, Trash2 } from "lucide-react";
import { api, message } from "./api";
import { TopicTagsModal } from "./TopicTagsModal";
import type { KnowledgeEntry } from "./types";
import { Modal } from "./ui";

type ManageDialog = "topics" | "retract" | "delete" | null;

export function KnowledgeManageMenu({
  pageId,
  title,
  domain,
  domains = [],
  onMutated,
  onDeleted,
}: {
  pageId: string;
  title: string;
  domain?: string;
  domains?: string[];
  onMutated?: () => void;
  onDeleted?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [entry, setEntry] = useState<KnowledgeEntry | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [dialog, setDialog] = useState<ManageDialog>(null);
  const [retractReason, setRetractReason] = useState("");
  const [deleteSourceToo, setDeleteSourceToo] = useState(false);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const wrapRef = useRef<HTMLDivElement>(null);
  const loadAbortRef = useRef<AbortController | null>(null);

  const loadEntry = useCallback(async () => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;
    setLoading(true);
    setLoadError("");
    try {
      const res = await api<{ entry: KnowledgeEntry }>(`/knowledge/${encodeURIComponent(pageId)}`, {
        signal: controller.signal,
      });
      if (!controller.signal.aborted) setEntry(res.entry);
    } catch (e) {
      if (!controller.signal.aborted) setLoadError(message(e));
    } finally {
      if (loadAbortRef.current === controller) {
        loadAbortRef.current = null;
        setLoading(false);
      }
    }
  }, [pageId]);

  useEffect(() => {
    setOpen(false);
    setEntry(null);
    setLoadError("");
    setDialog(null);
    setRetractReason("");
    setActionError("");
    return () => {
      loadAbortRef.current?.abort();
    };
  }, [pageId]);

  useEffect(() => {
    if (!open) return;
    if (!entry && !loading) void loadEntry();
    const onPointer = (e: MouseEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointer);
    window.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointer);
      window.removeEventListener("keydown", onKey);
    };
  }, [open, entry, loading, loadEntry]);

  const openDialog = (next: Exclude<ManageDialog, null>) => {
    setOpen(false);
    setActionError("");
    if (next === "delete") setDeleteSourceToo(false);
    setDialog(next);
  };

  const doRetract = async (e: FormEvent) => {
    e.preventDefault();
    if (!entry) return;
    setBusy(true);
    setActionError("");
    try {
      await api(`/knowledge/${encodeURIComponent(pageId)}/retract`, {
        method: "POST",
        body: JSON.stringify({
          revision_id: entry.revision_id,
          reason: retractReason,
          request_id: crypto.randomUUID(),
          confirm: true,
        }),
      });
      setDialog(null);
      setRetractReason("");
      setEntry(null);
      onMutated?.();
    } catch (err) {
      setActionError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const doDelete = async () => {
    setBusy(true);
    setActionError("");
    try {
      await api(`/knowledge/${encodeURIComponent(pageId)}?delete_source=${deleteSourceToo ? "1" : "0"}`, {
        method: "DELETE",
      });
      setDialog(null);
      onDeleted?.();
    } catch (err) {
      setActionError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const effectiveDomains = domains.length ? domains : domain ? [domain] : [];
  const currentTopics = entry?.topics?.length
    ? entry.topics
    : entry?.primary_topic
      ? [entry.primary_topic]
      : [];

  return (
    <div className="tr-manage" ref={wrapRef}>
      <button
        type="button"
        className="v5-btn tr-desktop-only"
        aria-haspopup="menu"
        aria-expanded={open}
        title="管理知识页（专题标签、导出、撤回、删除）"
        onClick={() => setOpen((v) => !v)}
      >
        <Ellipsis size={14} aria-hidden="true" /> <span>管理</span>
      </button>

      {open && (
        <div className="tr-manage-menu" role="menu" aria-label="知识页管理">
          {loadError && (
            <div className="tr-manage-error" role="alert">
              <span>{loadError}</span>
              <button type="button" className="v5-link" onClick={() => void loadEntry()}>重试</button>
            </div>
          )}
          <button
            type="button"
            className="tr-manage-item"
            role="menuitem"
            disabled={!entry}
            onClick={() => openDialog("topics")}
          >
            <Tag size={14} aria-hidden="true" />
            <span>{loading ? "读取中…" : "专题标签"}</span>
          </button>
          <a
            className="tr-manage-item"
            role="menuitem"
            href={`/api/v1/knowledge/${encodeURIComponent(pageId)}/export`}
            download
            onClick={() => setOpen(false)}
          >
            <Download size={14} aria-hidden="true" />
            <span>导出 Markdown</span>
          </a>
          <div className="tr-manage-sep" role="separator" />
          <button
            type="button"
            className="tr-manage-item"
            role="menuitem"
            disabled={!entry || entry.status === "retracted"}
            onClick={() => openDialog("retract")}
          >
            <RotateCcw size={14} aria-hidden="true" />
            <span>{entry?.status === "retracted" ? "已撤回" : "撤回知识页"}</span>
          </button>
          <button
            type="button"
            className="tr-manage-item is-danger"
            role="menuitem"
            disabled={!entry}
            onClick={() => openDialog("delete")}
          >
            <Trash2 size={14} aria-hidden="true" />
            <span>删除知识页</span>
          </button>
        </div>
      )}

      {dialog === "topics" && entry && (
        <TopicTagsModal
          title={entry.title || title}
          targetType="knowledge_page"
          targetId={entry.id}
          currentTopics={currentTopics}
          domains={effectiveDomains}
          onClose={() => setDialog(null)}
          onSaved={() => {
            setDialog(null);
            setEntry(null);
            onMutated?.();
          }}
        />
      )}

      {dialog === "retract" && entry && (
        <Modal title="撤回知识页" close={() => !busy && setDialog(null)}>
          <form className="workspace-form" onSubmit={doRetract}>
            {actionError && <div className="workspace-error" role="alert">{actionError}</div>}
            <label>
              撤回原因
              <input
                required
                value={retractReason}
                onChange={(e) => setRetractReason(e.target.value)}
                placeholder="说明撤回或失效依据"
              />
            </label>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button type="submit" className="workspace-primary" disabled={busy}>
                {busy ? "撤回中…" : "确认撤回知识版本"}
              </button>
              <button type="button" className="workspace-btn" disabled={busy} onClick={() => setDialog(null)}>
                取消
              </button>
            </div>
          </form>
        </Modal>
      )}

      {dialog === "delete" && entry && (
        <Modal title="确认删除知识页" close={() => !busy && setDialog(null)}>
          <div className="workspace-form">
            {actionError && <div className="workspace-error" role="alert">{actionError}</div>}
            <p style={{ margin: 0, lineHeight: 1.6 }}>
              确定删除知识页 <strong>{entry.title || title}</strong>？将清理关联结论与历史修订；已进入工坊的成果保留不受影响。
            </p>
            {entry.source_item_id && (
              <label className="v5-synth-option" style={{ padding: "6px 0" }}>
                <input
                  type="checkbox"
                  checked={deleteSourceToo}
                  onChange={(e) => setDeleteSourceToo(e.target.checked)}
                />
                <span>同时永久删除原始资料文件及由它生成的全部知识页</span>
              </label>
            )}
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button
                type="button"
                className="workspace-primary"
                style={{ background: "var(--v5-danger)" }}
                disabled={busy}
                onClick={() => void doDelete()}
              >
                {busy ? "删除中…" : "确认删除"}
              </button>
              <button type="button" className="workspace-btn" disabled={busy} onClick={() => setDialog(null)}>
                取消
              </button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}
