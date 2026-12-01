import { useEffect, useRef, useState } from "react";
import { BookmarkPlus, Send, Sparkles, Square, Trash2 } from "lucide-react";
import { api, message } from "./api";
import { TechnicalReadingReport } from "./TechnicalReading";
import { MarkdownView } from "./MarkdownView";
import { modelChoiceLabel } from "./modelPool";
import { READER_FOLLOWUP_PRESETS, useReaderChat } from "./useReaderChat";

export function DocumentReaderDock({
  targetType,
  targetId,
  docTitle,
  docDomain,
  visibility,
  onSavedNote,
}: {
  targetType: "item" | "knowledge_page";
  targetId: string;
  docTitle: string;
  docDomain: string;
  visibility?: string;
  onSavedNote?: () => void;
}) {
  const [reportOpen, setReportOpen] = useState(true);
  const [input, setInput] = useState("");
  const [savingId, setSavingId] = useState("");
  const [savedIds, setSavedIds] = useState<Record<string, boolean>>({});
  const [notice, setNotice] = useState("");
  const endRef = useRef<HTMLDivElement | null>(null);

  // 与发现/今日页伴读工作台共享同一对话内核（SSE 流式追问、历史、模型池、预设）。
  const {
    messages,
    models,
    modelUid,
    setModelUid,
    streaming,
    streamingUser,
    streamingReply,
    error,
    ask,
    stop,
    clear,
  } = useReaderChat({ targetType, targetId, visibility });

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [messages.length, streamingReply]);

  const askAI = (opts: { preset?: string; text?: string }) => {
    if (!opts.preset && opts.text === undefined) setInput("");
    void ask({ preset: opts.preset, text: opts.text ?? input });
  };

  const saveAsNote = async (m: { id: string; content: string }) => {
    if (savingId) return;
    setSavingId(m.id);
    try {
      await api("/notes", {
        method: "POST",
        body: JSON.stringify({
          title: `精读笔记 · ${docTitle.slice(0, 60)}`,
          body: m.content,
          domain: docDomain || "未分类",
          citations: [
            targetType === "knowledge_page"
              ? { page_id: targetId, title: docTitle }
              : { source_item_id: targetId, title: docTitle },
          ],
          bookmarked: true,
        }),
      });
      setSavedIds((prev) => ({ ...prev, [m.id]: true }));
      setNotice("已沉淀到智库「收藏与笔记」，随时可在工坊融合调用。");
      onSavedNote?.();
    } catch (e) {
      setNotice(message(e));
    } finally {
      setSavingId("");
    }
  };

  const isLocal = visibility !== "public_source";

  return (
    <section className="v5-reader-dock" aria-label="AI 深度伴读">
      <div className="v5-reader-head">
        <div>
          <strong style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 14 }}>
            <Sparkles size={15} /> AI 技术伴读助手
          </strong>
          <span className={`v5-badge ${isLocal ? "warn" : "mica"}`} style={{ marginLeft: 8 }}>
            {isLocal ? "仅本机（需私有模型）" : "公开文献 · 可用云端大模型"}
          </span>
        </div>
        {messages.length > 0 && (
          <button type="button" className="v5-btn" style={{ padding: "3px 8px", fontSize: 11 }} onClick={() => void clear()}>
            <Trash2 size={12} /> 清空
          </button>
        )}
      </div>

      <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
        <select
          value={modelUid}
          onChange={(e) => setModelUid(e.target.value)}
          aria-label="选择伴读模型"
          style={{
            flex: 1,
            borderRadius: 8,
            border: "1px solid var(--v5-line)",
            background: "var(--v5-field)",
            color: "var(--v5-text)",
            padding: "5px 8px",
            fontSize: 12.5,
          }}
        >
          {models.length === 0 ? (
            <option value="">尚未启用带密钥模型（请前往设置配置）</option>
          ) : (
            models.map((m) => (
              <option key={m.uid} value={m.uid}>
                {modelChoiceLabel(m, models)}
              </option>
            ))
          )}
        </select>
        {streaming && (
          <button type="button" className="v5-btn" style={{ padding: "5px 9px", fontSize: 12.5 }} onClick={stop} title="停止生成">
            <Square size={12} />
          </button>
        )}
      </div>

      <button type="button" className="v5-btn soft" aria-expanded={reportOpen} onClick={() => setReportOpen((open) => !open)}>{reportOpen ? "收起技术精读" : "技术精读"}</button>
      {reportOpen && <TechnicalReadingReport key={`${targetType}:${targetId}`} targetType={targetType} targetId={targetId} modelUid={modelUid} onSavedNote={onSavedNote} />}

      <div className="v5-reader-presets">
        {READER_FOLLOWUP_PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            className="v5-btn soft"
            disabled={streaming || !models.length}
            onClick={() => askAI({ preset: p.id })}
          >
            {p.label}
          </button>
        ))}
      </div>

      {error && <p className="workspace-error" role="alert" style={{ margin: 0 }}>{error}</p>}
      {notice && <p className="workspace-banner" role="status" style={{ margin: 0 }}>{notice}</p>}

      <div className="v5-reader-stream">
        {messages.length === 0 && !streaming ? (
          <p className="workspace-note" style={{ margin: 0 }}>
            可先查看技术精读报告，再追问公式、架构细节或实验设置。回答范围以当前绑定资料为准。
          </p>
        ) : (
          <>
            {messages.map((m) => (
              <div key={m.id} className={`studio-bubble ${m.role}`}>
                <div className="studio-bubblemeta">
                  <span>{m.role === "user" ? "我" : m.model || "伴读 AI"}</span>
                  {m.duration_ms > 0 && <small>{m.duration_ms}ms</small>}
                </div>
                <MarkdownView content={m.content} compact allowRemoteImages={false} />
                {m.role === "assistant" && (
                  <div style={{ marginTop: 8, display: "flex", justifyContent: "flex-end" }}>
                    <button
                      type="button"
                      className="v5-btn"
                      style={{ padding: "3px 9px", fontSize: 11 }}
                      disabled={savingId === m.id || savedIds[m.id]}
                      onClick={() => void saveAsNote(m)}
                    >
                      <BookmarkPlus size={12} /> {savedIds[m.id] ? "已存为笔记" : "存为精读笔记"}
                    </button>
                  </div>
                )}
              </div>
            ))}
            {streaming && streamingUser && (
              <div className="studio-bubble user">
                <div className="studio-bubblemeta"><span>我</span></div>
                <p style={{ margin: 0 }}>{streamingUser}</p>
              </div>
            )}
            {streaming && (
              <div className="studio-bubble assistant is-streaming">
                <div className="studio-bubblemeta">
                  <span>伴读 AI</span>
                  <small>流式生成中…</small>
                </div>
                <MarkdownView content={streamingReply || "…"} compact allowRemoteImages={false} />
              </div>
            )}
          </>
        )}
        <div ref={endRef} />
      </div>

      <div className="v5-reader-composer">
        <textarea
          rows={2}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
              e.preventDefault();
              askAI({});
            }
          }}
          placeholder="追问这篇资料的任何细节（如：Figure 3 的训练代价怎么算？Ctrl+Enter 发送）…"
        />
        <button
          type="button"
          className="v5-btn primary"
          disabled={streaming || !input.trim() || !models.length}
          onClick={() => askAI({})}
          style={{ justifyContent: "center" }}
        >
          {streaming ? "正在流式精读…" : <><Send size={13} /> 追问细节</>}
        </button>
      </div>
    </section>
  );
}
