import { useEffect, useRef, useState } from "react";
import { BookmarkPlus, Send, Sparkles, Trash2 } from "lucide-react";
import { api, message } from "./api";
import { MarkdownView } from "./MarkdownView";
import { modelChoiceLabel } from "./modelPool";
import type { ModelPoolEntry, ModelPoolResponse, ReaderChatMessage } from "./types";

const PRESETS: { id: "deep_breakdown" | "plain_language" | "formulas_metrics" | "engineering_tradeoffs"; label: string }[] = [
  { id: "deep_breakdown", label: "一键技术精读" },
  { id: "plain_language", label: "大白话讲透" },
  { id: "formulas_metrics", label: "拆解参数与细节" },
  { id: "engineering_tradeoffs", label: "工程落地权衡" },
];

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
  const [messages, setMessages] = useState<ReaderChatMessage[]>([]);
  const [models, setModels] = useState<ModelPoolEntry[]>([]);
  const [modelUid, setModelUid] = useState("");
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [savingId, setSavingId] = useState("");
  const [savedIds, setSavedIds] = useState<Record<string, boolean>>({});
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const endRef = useRef<HTMLDivElement | null>(null);

  const chatPath = `/reader/${encodeURIComponent(targetType)}/${encodeURIComponent(targetId)}/chat`;

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    Promise.all([
      api<{ messages: ReaderChatMessage[] }>(chatPath, { signal: controller.signal }),
      api<ModelPoolResponse>("/models/pool", { signal: controller.signal }),
    ])
      .then(([chatRes, poolRes]) => {
        if (controller.signal.aborted) return;
        setMessages(chatRes.messages || []);
        const enabled = (poolRes.models || []).filter((m) => m.enabled && m.api_key_configured);
        setModels(enabled);
        const preferred =
          visibility !== "public_source"
            ? enabled.find((m) => m.is_private_boundary) || enabled[0]
            : enabled.find((m) => m.uid === poolRes.active_model_uid) || enabled[0];
        if (preferred) setModelUid(preferred.uid);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      });
    return () => controller.abort();
  }, [chatPath, visibility]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [messages.length]);

  const askAI = async (opts: { preset?: string; text?: string }) => {
    if (busy) return;
    const msgText = (opts.text ?? input).trim();
    if (!opts.preset && !msgText) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{
        user_message: ReaderChatMessage;
        assistant_message: ReaderChatMessage;
      }>(chatPath, {
        method: "POST",
        timeoutMs: 180000,
        body: JSON.stringify({
          preset: opts.preset || "",
          message: msgText,
          model_uid: modelUid,
        }),
      });
      setMessages((prev) => [...prev, res.user_message, res.assistant_message]);
      if (!opts.preset && opts.text === undefined) setInput("");
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const saveAsNote = async (m: ReaderChatMessage) => {
    if (savingId) return;
    setSavingId(m.id);
    setError("");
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
      setError(message(e));
    } finally {
      setSavingId("");
    }
  };

  const clearHistory = async () => {
    try {
      await api(chatPath, { method: "DELETE" });
      setMessages([]);
    } catch (e) {
      setError(message(e));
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
            {isLocal ? "🔒 仅本机（需私有模型）" : "公开文献 · 可用云端大模型"}
          </span>
        </div>
        {messages.length > 0 && (
          <button type="button" className="v5-btn" style={{ padding: "3px 8px", fontSize: 11.5 }} onClick={clearHistory}>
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
            fontSize: 12,
          }}
        >
          {models.length === 0 ? (
            <option value="">尚未启用带密钥模型（请前往设置配置）</option>
          ) : (
            models.map((m) => (
              <option key={m.uid} value={m.uid}>
                {modelChoiceLabel(m, models)}
                {m.is_private_boundary ? " [私有边界]" : ""}
              </option>
            ))
          )}
        </select>
      </div>

      <div className="v5-reader-presets">
        {PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            className="v5-btn soft"
            disabled={busy || !models.length}
            onClick={() => void askAI({ preset: p.id })}
          >
            {p.label}
          </button>
        ))}
      </div>

      {error && <p className="workspace-error" role="alert" style={{ margin: 0 }}>{error}</p>}
      {notice && <p className="workspace-banner" role="status" style={{ margin: 0 }}>{notice}</p>}

      <div className="v5-reader-stream">
        {messages.length === 0 ? (
          <p className="workspace-note" style={{ margin: 0 }}>
            面向英文论文与硬核工程资料：点击上方「一键技术精读」或直接追问任意公式、架构细节、实验设置，AI 会通读绑定原文为你用工程师语言讲透。
          </p>
        ) : (
          messages.map((m) => (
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
                    style={{ padding: "3px 9px", fontSize: 11.5 }}
                    disabled={savingId === m.id || savedIds[m.id]}
                    onClick={() => void saveAsNote(m)}
                  >
                    <BookmarkPlus size={12} /> {savedIds[m.id] ? "已存为笔记" : "存为精读笔记"}
                  </button>
                </div>
              )}
            </div>
          ))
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
              void askAI({});
            }
          }}
          placeholder="追问这篇资料的任何细节（如：Figure 3 的训练代价怎么算？Ctrl+Enter 发送）…"
        />
        <button
          type="button"
          className="v5-btn primary"
          disabled={busy || !input.trim() || !models.length}
          onClick={() => void askAI({})}
          style={{ justifyContent: "center" }}
        >
          <Send size={13} /> {busy ? "正在精读分析…" : "追问细节"}
        </button>
      </div>
    </section>
  );
}
