import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent } from "react";
import {
  ArrowUp,
  BookOpen,
  BookmarkPlus,
  Check,
  ChevronDown,
  ChevronUp,
  Cpu,
  ExternalLink,
  Layers,
  MessageSquare,
  PanelLeft,
  Plus,
  Trash2,
  X,
} from "lucide-react";
import { api, date, message } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { StopGlyph } from "./AiStopButton";
import { MarkdownView } from "./MarkdownView";
import { modelChoiceLabel } from "./modelPool";
import { readerLocation } from "./routes";
import { MicaLogoMark } from "./ui";
import type {
  ModelPoolEntry,
  ModelPoolResponse,
  Output,
  ResearchChatMessage,
  ResearchChatSession,
  VaultTopicCluster,
} from "./types";

const TIER_LABELS: Record<string, { label: string; tone: string }> = {
  human_verified: { label: "L3 权威", tone: "solid-mica" },
  ai_anchored: { label: "L2 锚定", tone: "mica" },
  archived_vault: { label: "智库沉淀", tone: "neutral" },
};

const vaultDocHref = (isPage: boolean, id: string) =>
  readerLocation(isPage ? "knowledge_page" : "item", id);

const FALLBACK_PROMPTS = [
  "汇总近期智库中最值得深入研究的主题与关键结论",
  "对比智库中相关资料的核心观点差异与适用边界",
  "帮我梳理当前关注领域近 7 天的新增信号与演进脉络",
];

export function SearchChatView({
  domains,
  openOutput,
  onChanged,
}: {
  domains: string[];
  openOutput: (output: Output) => void;
  onChanged: () => void;
}) {
  const [localOnly, setLocalOnly] = useState(true);
  const [sessions, setSessions] = useState<ResearchChatSession[]>([]);
  const [sessionId, setSessionId] = useState("default");
  const [scopeDomain, setScopeDomain] = useState("");
  const [models, setModels] = useState<ModelPoolEntry[]>([]);
  const [defaultModelUid, setDefaultModelUid] = useState("");
  const [selectedModelUid, setSelectedModelUid] = useState("");
  const [clusters, setClusters] = useState<VaultTopicCluster[]>([]);

  const [sidebarOpen, setSidebarOpen] = useState(
    () => typeof window === "undefined" || window.innerWidth >= 900,
  );
  const [messages, setMessages] = useState<ResearchChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [pendingPrompt, setPendingPrompt] = useState("");
  const [savedNotes, setSavedNotes] = useState<Record<string, boolean>>({});
  const [synthBusyId, setSynthBusyId] = useState("");
  const [selectedSourceMsgId, setSelectedSourceMsgId] = useState<string | null>(null);
  const [sourcesExpanded, setSourcesExpanded] = useState(false);
  const [mobileRailOpen, setMobileRailOpen] = useState(false);
  const [error, setError] = useState("");

  const bottomRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const askOp = useRef<AiOperation | null>(null);

  const scopeOptions = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const raw of [...clusters.map((c) => c.topic), ...domains]) {
      const d = (raw || "").trim();
      if (!d || d === "未分类" || d.startsWith("旧版") || d === "历史情报" || seen.has(d)) {
        continue;
      }
      seen.add(d);
      out.push(d);
    }
    return out;
  }, [clusters, domains]);

  const suggestedPrompts = useMemo(() => {
    const picked: string[] = [];
    for (const cl of clusters) {
      if (cl.recommended_title) {
        picked.push(`梳理「${cl.topic}」：${cl.recommended_title}`);
      }
      if (picked.length >= 3) break;
    }
    return picked.length >= 2 ? picked : FALLBACK_PROMPTS;
  }, [clusters]);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      api<{ sessions: ResearchChatSession[] }>("/chat/sessions", {
        signal: controller.signal,
      }).catch(() => ({ sessions: [] as ResearchChatSession[] })),
      api<ModelPoolResponse>("/models/pool", {
        signal: controller.signal,
      }).catch(() => ({ models: [] as ModelPoolEntry[], active_model_uid: "", apps: {} as Record<string, string[]> })),
      api<{ clusters: VaultTopicCluster[] }>("/library/clusters?limit=16&include_archive=0", {
        signal: controller.signal,
      }).catch(() => ({ clusters: [] as VaultTopicCluster[] })),
    ]).then(([sessRes, poolRes, clRes]) => {
      if (controller.signal.aborted) return;
      const list = sessRes.sessions || [];
      setSessions(list);
      if (list.length > 0) {
        setSessionId((cur) => (cur && list.some((s) => s.id === cur) ? cur : list[0].id));
      }
      const enabled = (poolRes.models || []).filter(
        (m) => m.enabled && m.api_key_configured,
      );
      const chatUids = poolRes.apps?.chat || [];
      const chatModels = chatUids
        .map((uid) => enabled.find((m) => m.uid === uid))
        .filter((m): m is ModelPoolEntry => Boolean(m));
      const scopedModels = chatUids.length > 0 ? chatModels : enabled;
      setModels(scopedModels);
      setDefaultModelUid(chatModels[0]?.uid || poolRes.active_model_uid || enabled[0]?.uid || "");
      setClusters(clRes.clusters || []);
    });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setError("");
    resetSourceRail();
    api<{ messages: ResearchChatMessage[] }>(
      `/chat/sessions/${encodeURIComponent(sessionId)}/messages`,
      { signal: controller.signal },
    )
      .then((res) => {
        if (!controller.signal.aborted) setMessages(res.messages || []);
      })
      .catch(() => {
        if (!controller.signal.aborted) setMessages([]);
      });
    return () => controller.abort();
  }, [sessionId]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, sending]);

  useEffect(() => {
    window.setTimeout(() => composerRef.current?.focus(), 40);
  }, [sessionId]);

  const createSession = async () => {
    setError("");
    try {
      const res = await api<{ session: ResearchChatSession }>("/chat/sessions", {
        method: "POST",
        body: JSON.stringify({
          title: `新科研对话 ${new Date().toLocaleTimeString([], {
            hour: "2-digit",
            minute: "2-digit",
          })}`,
          scope_domain: scopeDomain,
        }),
      });
      setSessions((prev) => [res.session, ...prev]);
      setSessionId(res.session.id);
      setMessages([]);
    } catch (e) {
      setError(message(e));
    }
  };

  const removeSession = async (targetId: string) => {
    if (sending || !window.confirm("永久删除此科研对话及全部消息？")) return;
    setError("");
    try {
      await api(`/chat/sessions/${encodeURIComponent(targetId)}`, {
        method: "DELETE",
      });
      setSessions((prev) => {
        const remaining = prev.filter((s) => s.id !== targetId);
        if (sessionId === targetId) {
          setSessionId(remaining[0]?.id || "default");
          if (!remaining.length) setMessages([]);
        }
        return remaining;
      });
    } catch (e) {
      setError(message(e));
    }
  };

  const submitPrompt = async (rawText?: string) => {
    const text = (rawText ?? input).trim();
    if (!text || sending) return;
    setError("");
    if (rawText === undefined) setInput("");
    setPendingPrompt(text);
    setSending(true);
    const op = newAiOperation();
    askOp.current = op;
    try {
      const res = await api<{
        session: ResearchChatSession;
        user_message: ResearchChatMessage;
        assistant_message: ResearchChatMessage;
      }>(`/chat/sessions/${encodeURIComponent(sessionId)}/messages`, {
        method: "POST",
        timeoutMs: 180000,
        signal: op.controller.signal,
        operation: op.operation,
        body: JSON.stringify({
          text,
          scope_domain: scopeDomain,
          model_uid: selectedModelUid,
          local_only: localOnly,
        }),
      });
      setMessages((prev) => [...prev, res.user_message, res.assistant_message]);
      resetSourceRail();
      setSessions((prev) => {
        const others = prev.filter((s) => s.id !== res.session.id);
        return [res.session, ...others];
      });
      if (sessionId !== res.session.id) setSessionId(res.session.id);
    } catch (e) {
      if (isStopped(op)) {
        // 用户点了停止：这一轮问答不落消息，输入框恢复原问题。
        if (rawText === undefined) setInput(text);
      } else {
        setError(message(e));
        if (rawText === undefined) setInput(text);
      }
    } finally {
      if (askOp.current === op) askOp.current = null;
      setSending(false);
      setPendingPrompt("");
    }
  };

  const saveAnswerAsNote = async (m: ResearchChatMessage) => {
    if (savedNotes[m.id]) return;
    setError("");
    try {
      await api("/notes", {
        method: "POST",
        body: JSON.stringify({
          title: `科研对话沉淀 · ${m.content.replace(/[#>*`\s]+/g, " ").trim().slice(0, 42) || "研究摘录"}`,
          body: m.content,
          topic: scopeDomain || m.citations[0]?.domain || scopeOptions[0] || "未分类",
          citations: m.citations.map((c) =>
            c.page_id
              ? { page_id: c.page_id, title: c.title }
              : { source_item_id: c.source_item_id || c.id, title: c.title },
          ),
          bookmarked: true,
        }),
      });
      setSavedNotes((prev) => ({ ...prev, [m.id]: true }));
      onChanged();
    } catch (e) {
      setError(message(e));
    }
  };

  const synthesizeFromCitations = async (m: ResearchChatMessage) => {
    if (!m.citations.length || synthBusyId) return;
    setSynthBusyId(m.id);
    setError("");
    try {
      const pageIds = Array.from(
        new Set(m.citations.map((c) => c.page_id).filter(Boolean)),
      );
      const itemIds = Array.from(
        new Set(
          m.citations
            .filter((c) => !c.page_id)
            .map((c) => c.source_item_id || c.id)
            .filter(Boolean),
        ),
      );
      // 不原地调模型：创建挂好引用的草稿后直接进工坊编辑器。
      const res = await api<{ output: Output }>("/outputs", {
        method: "POST",
        body: JSON.stringify({
          kind: "research_memo",
          title:
            m.citations[0]?.title
              ? `${m.citations[0].title.slice(0, 34)} 等 ${m.citations.length} 篇研究综述`
              : "智库对话研究沉淀文档",
          reference_pages: pageIds,
          reference_items: itemIds,
          request_id: crypto.randomUUID(),
        }),
      });
      onChanged();
      openOutput(res.output);
    } catch (e) {
      setError(message(e));
    } finally {
      setSynthBusyId("");
    }
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void submitPrompt();
    }
  };

  const labelForUid = (uid: string, fallback: string) => {
    const m = models.find((x) => x.uid === uid);
    return m ? m.label || m.model_id : fallback;
  };
  const activeDefaultLabel = labelForUid(defaultModelUid, "智库搜索路由");
  const activeModelLabel = labelForUid(selectedModelUid || defaultModelUid, "未配置模型");

  const isEmptyChat = messages.length === 0 && !sending;
  const resetSourceRail = () => {
    setSelectedSourceMsgId(null);
    setSourcesExpanded(false);
    setMobileRailOpen(false);
  };
  const citedMessages = messages.filter((m) => m.role === "assistant" && m.citations.length > 0);
  const activeSourceMsg =
    (selectedSourceMsgId && citedMessages.find((m) => m.id === selectedSourceMsgId)) ||
    citedMessages[citedMessages.length - 1] ||
    null;
  const activeCitations = activeSourceMsg?.citations || [];
  const visibleCitations = sourcesExpanded ? activeCitations : activeCitations.slice(0, 4);
  const activeIdx = activeSourceMsg ? messages.findIndex((m) => m.id === activeSourceMsg.id) : -1;
  const activeQuestionText =
    activeIdx > 0
      ? (messages.slice(0, activeIdx).reverse().find((m) => m.role === "user")?.content.trim().slice(0, 32) ?? "")
      : "";

  const composerBox = (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        void submitPrompt();
      }}
      className={`v5-chat-composer${sending && !localOnly ? " is-working" : ""}`}
    >
      <textarea
        ref={composerRef}
        data-chat-input="true"
        rows={isEmptyChat ? 3 : 2}
        value={input}
        onChange={(e) => setInput(e.target.value)}
        onKeyDown={handleKeyDown}
        placeholder={
          localOnly
            ? "仅本地智库检索（0 Token），输入关键词或统计篇数…"
            : "基于智库提问（纯统计 0 Token，复杂分析按需调用大模型）…"
        }
      />
      <div className="v5-chat-composer-foot">
        <div className="v5-chat-composer-opts">
          <select
            aria-label="检索与推理模式"
            value={localOnly ? "local" : "ai"}
            onChange={(e) => setLocalOnly(e.target.value === "local")}
            className="v5-chat-pillselect"
          >
            <option value="local">仅本地智库 · 0 Token</option>
            <option value="ai">AI 智能融合 · 按需模型</option>
          </select>

          <select
            aria-label="限定专题范围"
            value={scopeDomain}
            onChange={(e) => setScopeDomain(e.target.value)}
            className="v5-chat-pillselect"
          >
            <option value="">全智库检索</option>
            {scopeOptions.map((d) => (
              <option key={d} value={d}>
                专题：{d}
              </option>
            ))}
          </select>

          {!localOnly && models.length > 0 && (
            <label className="v5-chat-modelpick" title="选择本次对话模型">
              <Cpu size={13} aria-hidden="true" />
              <select
                aria-label="选择对话模型"
                value={selectedModelUid}
                onChange={(e) => setSelectedModelUid(e.target.value)}
              >
                <option value="">跟随路由 ({activeDefaultLabel})</option>
                {models.map((m) => (
                  <option key={m.uid} value={m.uid}>
                    {modelChoiceLabel(m, models)}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        <div className="v5-chat-composer-right">
          {sending && !localOnly && (
            <span className="v5-chat-live-pill" role="status" aria-live="polite" title={activeModelLabel}>
              <span className="v5-chat-live-dot" aria-hidden="true" />
              大模型工作中 · {activeModelLabel}
            </span>
          )}
          {sending ? (
            <button
              type="button"
              className="v5-chat-send stop"
              onClick={() => stopAiOperation(askOp.current)}
              aria-label="停止生成"
              title="正在生成，点击停止"
            >
              <StopGlyph size={14} />
            </button>
          ) : (
            <button
              type="submit"
              disabled={!input.trim()}
              className="v5-chat-send"
              aria-label="发送问题"
              title="发送"
            >
              <ArrowUp size={16} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>
    </form>
  );

  return (
    <div className="v5-chat-page">
      {/* 左侧可折叠会话历史栏 */}
      {sidebarOpen && (
        <aside className="v5-chat-sidebar" aria-label="研究对话历史">
          <div className="v5-chat-sidehead">
            <button type="button" className="v5-chat-newbtn" onClick={() => void createSession()}>
              <Plus size={14} aria-hidden="true" /> 新对话
            </button>
            <button
              type="button"
              className="workspace-icon"
              title="收起历史栏"
              aria-label="收起历史栏"
              onClick={() => setSidebarOpen(false)}
            >
              <PanelLeft size={16} aria-hidden="true" />
            </button>
          </div>
          <div className="v5-chat-sesslist">
            {sessions.map((s) => {
              const active = s.id === sessionId;
              return (
                <div key={s.id} className={`v5-chat-sessrow${active ? " active" : ""}`}>
                  <button
                    type="button"
                    className="v5-chat-sessbtn"
                    onClick={() => setSessionId(s.id)}
                    title={s.title}
                  >
                    <MessageSquare size={13} aria-hidden="true" />
                    <span>{s.title}</span>
                  </button>
                  <button
                    type="button"
                    className="v5-chat-sessdel"
                    aria-label={`删除对话 ${s.title}`}
                    title="删除对话"
                    onClick={() => void removeSession(s.id)}
                  >
                    <Trash2 size={12} aria-hidden="true" />
                  </button>
                </div>
              );
            })}
            {!sessions.length && (
              <p className="workspace-note" style={{ padding: "14px 10px", fontSize: 12.5 }}>
                发送第一条问题后自动保存会话历史。
              </p>
            )}
          </div>
        </aside>
      )}

      {/* 主对话 / 检索画布 */}
      <div className="v5-chat-main">
        <div className="v5-chat-topbar">
          <div className="v5-chat-topbar-left">
            {!sidebarOpen && (
              <button
                type="button"
                className="v5-btn"
                onClick={() => setSidebarOpen(true)}
                title="展开历史会话"
              >
                <PanelLeft size={14} aria-hidden="true" /> 历史会话
              </button>
            )}
            {sessions.length > 0 && (
              <div className="v5-chat-mobilesess">
                <select
                  aria-label="切换对话会话"
                  value={sessionId}
                  onChange={(e) => setSessionId(e.target.value)}
                >
                  {sessions.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.title}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="v5-btn"
                  onClick={() => void createSession()}
                  aria-label="新建对话"
                >
                  <Plus size={13} aria-hidden="true" />
                </button>
              </div>
            )}
          </div>
          <span className={`v5-badge ${localOnly ? "neutral" : "mica"}`}>
            {localOnly ? "0 Token 本地模式" : "AI 智能融合"}
          </span>
        </div>

        {error && (
          <div className="workspace-error" role="alert" style={{ margin: "0 18px 8px" }}>
            {error}
          </div>
        )}

        {isEmptyChat ? (
            /* 严格水平 + 垂直居中的首页研究对话空白态 */
            <div className="v5-chat-empty">
              <div className="v5-chat-empty-inner">
                <div className="v5-chat-hero">
                  <MicaLogoMark size={40} />
                  <h1>{scopeDomain ? `围绕「${scopeDomain}」提问` : "有什么想探索的？"}</h1>
                  <p className="v5-chat-hero-sub">Personal AI Think Tank · 让知识主动到来，让知识创造价值</p>
                </div>
                {composerBox}
                <div className="v5-chat-prompts">
                  {suggestedPrompts.map((q) => (
                    <button
                      key={q}
                      type="button"
                      className="v5-chat-promptchip"
                      onClick={() => void submitPrompt(q)}
                    >
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            /* 对话进行态：Google AI Mode 风格居中问答 + 右侧关联文章卡片 */
            <div className="v5-chat-workspace">
              <div className="v5-chat-center">
                <div className="v5-chat-stream">
                  <div className="v5-chat-stream-inner">
                    {messages.map((m) => (
                      <div
                        key={m.id}
                        className={`v5-chat-turn ${m.role === "user" ? "user" : "assistant"}`}
                      >
                        {m.role === "user" ? (
                          <div className="v5-chat-userwrap">
                            <div className="v5-chat-userbubble">{m.content}</div>
                            {m.created_at && (
                              <time className="v5-chat-usertime v5-tabular">{date(m.created_at)}</time>
                            )}
                          </div>
                        ) : (
                          <div className="v5-chat-assistant">
                            <MarkdownView
                              content={m.content}
                              compact
                              allowRemoteImages={false}
                            />
                            <div className="v5-chat-actions v5-tabular">
                              {m.citations.length > 0 && (
                                <button
                                  type="button"
                                  className={`v5-chat-cite-trigger${activeSourceMsg?.id === m.id ? " active" : ""}`}
                                  onClick={() => {
                                    setSelectedSourceMsgId(m.id);
                                    setSourcesExpanded(false);
                                    setMobileRailOpen(true);
                                  }}
                                >
                                  <BookOpen size={12} aria-hidden="true" />
                                  <span className="v5-chat-cite-lead">
                                    {m.citations[0]?.domain || m.citations[0]?.title}
                                  </span>
                                  {m.citations.length > 1 && (
                                    <span className="v5-chat-cite-extra">+{m.citations.length - 1}</span>
                                  )}
                                  <span>关联文章</span>
                                </button>
                              )}
                              <span>
                                {m.model || "mica"}
                                {m.duration_ms > 0
                                  ? ` · ${(m.duration_ms / 1000).toFixed(1)}s`
                                  : ""}
                              </span>
                              <button
                                type="button"
                                className="v5-link"
                                onClick={() => void saveAnswerAsNote(m)}
                              >
                                {savedNotes[m.id] ? (
                                  <>
                                    <Check size={12} aria-hidden="true" /> 已存入笔记
                                  </>
                                ) : (
                                  <>
                                    <BookmarkPlus size={12} aria-hidden="true" /> 存入笔记
                                  </>
                                )}
                              </button>
                              {m.citations.length > 0 && (
                                <button
                                  type="button"
                                  className="v5-link"
                                  disabled={Boolean(synthBusyId)}
                                  onClick={() => void synthesizeFromCitations(m)}
                                >
                                  <Layers size={12} aria-hidden="true" />{" "}
                                  {synthBusyId === m.id
                                    ? "正在送入工坊…"
                                    : `带 ${m.citations.length} 篇引用进工坊`}
                                </button>
                              )}
                            </div>
                          </div>
                        )}
                      </div>
                    ))}

                    {sending && (
                      <>
                        {pendingPrompt && (
                          <div className="v5-chat-turn user">
                            <div className="v5-chat-userbubble">{pendingPrompt}</div>
                          </div>
                        )}
                        <div className="v5-chat-turn assistant">
                          <div className="v5-chat-assistant v5-chat-thinking">
                            {localOnly
                              ? "正在本地智库检索匹配文献（0 Token）…"
                              : "正在检索全库文献并按需结合大模型推导答案…"}
                          </div>
                        </div>
                      </>
                    )}
                    <div ref={bottomRef} />
                  </div>
                </div>

                <div className="v5-chat-dock">
                  <div className="v5-chat-dock-inner">{composerBox}</div>
                </div>
              </div>

              {activeCitations.length > 0 && (
                <>
                  {mobileRailOpen && (
                    <div
                      className="v5-chat-rail-backdrop"
                      aria-hidden="true"
                      onClick={() => setMobileRailOpen(false)}
                    />
                  )}
                  <aside
                    className={`v5-chat-rail${mobileRailOpen ? " is-open" : ""}`}
                    aria-label="关联参考文章"
                  >
                    <div className="v5-chat-src-card">
                      <div className="v5-chat-src-head">
                        <span className="v5-chat-src-heading">
                          <BookOpen size={15} className="v5-tr-ic-mica" aria-hidden="true" />
                          <strong>关联参考文章</strong>
                          <span className="v5-badge ok v5-tabular">{activeCitations.length} 篇</span>
                        </span>
                        <button
                          type="button"
                          className="workspace-icon v5-chat-rail-close"
                          aria-label="关闭关联文章栏"
                          onClick={() => setMobileRailOpen(false)}
                        >
                          <X size={15} aria-hidden="true" />
                        </button>
                      </div>
                      {citedMessages.length > 1 && activeQuestionText && (
                        <div className="v5-chat-src-context">对应提问：{activeQuestionText}</div>
                      )}
                      <div className="v5-chat-src-list">
                        {visibleCitations.map((c) => {
                          const tier = TIER_LABELS[c.trust_tier] || TIER_LABELS.archived_vault;
                          return (
                            <a
                              key={`${activeSourceMsg?.id}-${c.index}-${c.id}`}
                              href={vaultDocHref(Boolean(c.page_id), c.page_id || c.source_item_id || c.id)}
                              target="_blank"
                              rel="noreferrer"
                              className="v5-chat-src-item"
                              onClick={() => setMobileRailOpen(false)}
                            >
                              <div className="v5-chat-src-meta v5-tabular">
                                <span className="v5-chat-src-idx">{c.index}</span>
                                <span className={`v5-badge ${tier.tone}`}>{tier.label}</span>
                                {c.domain && <span className="v5-badge info">{c.domain}</span>}
                                <ExternalLink size={12} className="v5-chat-src-ext" aria-hidden="true" />
                              </div>
                              <strong className="v5-chat-src-title">{c.title}</strong>
                              {c.excerpt && <p className="v5-chat-src-excerpt">{c.excerpt}</p>}
                            </a>
                          );
                        })}
                      </div>
                      {activeCitations.length > 4 && (
                        <button
                          type="button"
                          className="v5-chat-src-toggle v5-tabular"
                          onClick={() => setSourcesExpanded((v) => !v)}
                        >
                          {sourcesExpanded ? (
                            <>
                              收起 <ChevronUp size={14} aria-hidden="true" />
                            </>
                          ) : (
                            <>
                              全部显示（共 {activeCitations.length} 篇） <ChevronDown size={14} aria-hidden="true" />
                            </>
                          )}
                        </button>
                      )}
                    </div>
                  </aside>
                </>
              )}
            </div>
          )}
      </div>
    </div>
  );
}
