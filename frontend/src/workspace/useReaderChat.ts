import { useCallback, useEffect, useRef, useState } from "react";
import { api, message, streamSse } from "./api";
import type { ModelPoolEntry, ModelPoolResponse, ReaderChatMessage } from "./types";

export type ReaderPresetId = "plain_language" | "formulas_metrics" | "engineering_tradeoffs";

/** 智库 dock 与发现/今日伴读工作台共用的追问预设。 */
export const READER_FOLLOWUP_PRESETS: { id: ReaderPresetId; label: string }[] = [
  { id: "plain_language", label: "大白话讲透" },
  { id: "formulas_metrics", label: "拆解参数与细节" },
  { id: "engineering_tradeoffs", label: "工程落地权衡" },
];

/**
 * 共享伴读对话内核：同一后端 `/reader/{type}/{id}`（历史 + 清空 + SSE 流式追问）。
 * 发现/今日的 TechnicalReading 工作台与智库 DocumentReaderDock 都用它，
 * 保证两处伴读的模型选择、预设、流式体验完全一致。
 */
export function useReaderChat({
  targetType,
  targetId,
  visibility,
  initialModelUid = "",
}: {
  targetType: "candidate" | "item" | "knowledge_page";
  targetId: string;
  /** visibility !== "public_source" 时优先私有边界模型；工作台可等 workspace 加载后再传入。 */
  visibility?: string;
  /** 调用方已知的首选模型（如从精读报告带出），命中可用池时优先保留。 */
  initialModelUid?: string;
}) {
  const [messages, setMessages] = useState<ReaderChatMessage[]>([]);
  const [models, setModels] = useState<ModelPoolEntry[]>([]);
  const [modelUid, setModelUid] = useState(initialModelUid);
  const [streaming, setStreaming] = useState(false);
  const [streamingUser, setStreamingUser] = useState("");
  const [streamingReply, setStreamingReply] = useState("");
  const [error, setError] = useState("");
  const abortRef = useRef<AbortController | null>(null);
  const base = `/reader/${encodeURIComponent(targetType)}/${encodeURIComponent(targetId)}`;

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      api<{ messages: ReaderChatMessage[] }>(`${base}/chat`, { signal: controller.signal }).catch(
        () => ({ messages: [] as ReaderChatMessage[] }),
      ),
      api<ModelPoolResponse>("/models/pool", { signal: controller.signal }).catch(
        () => ({ models: [] as ModelPoolEntry[], active_model_uid: "" }),
      ),
    ]).then(([chatRes, poolRes]) => {
      if (controller.signal.aborted) return;
      setMessages(chatRes.messages || []);
      const enabled = (poolRes.models || []).filter((m) => m.enabled && m.api_key_configured);
      setModels(enabled);
      setModelUid((cur) => {
        if (cur && enabled.some((m) => m.uid === cur)) return cur;
        const preferred =
          visibility !== "public_source"
            ? enabled.find((m) => m.is_private_boundary) || enabled[0]
            : enabled.find((m) => m.uid === poolRes.active_model_uid) || enabled[0];
        return preferred?.uid || "";
      });
    }).catch((e) => {
      if (!controller.signal.aborted) setError(message(e));
    });
    return () => controller.abort();
  }, [base, visibility]);

  // 卸载时中止进行中的流式回答
  useEffect(() => () => abortRef.current?.abort(), []);

  const ask = useCallback(
    async (opts: { preset?: string; text?: string }) => {
      if (streaming) return;
      const msgText = (opts.text ?? "").trim();
      if (!opts.preset && !msgText) return;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setStreaming(true);
      setError("");
      const presetLabel = READER_FOLLOWUP_PRESETS.find((p) => p.id === opts.preset)?.label || "";
      setStreamingUser(msgText || presetLabel);
      setStreamingReply("");
      let acc = "";
      try {
        await streamSse(
          `${base}/chat/stream`,
          { preset: opts.preset || "", message: msgText, model_uid: modelUid },
          {
            signal: controller.signal,
            onEvent: (event, data) => {
              if (event === "meta") {
                if (typeof data.user_display === "string" && data.user_display) {
                  setStreamingUser(data.user_display);
                }
              } else if (event === "delta") {
                acc += typeof data.text === "string" ? data.text : "";
                setStreamingReply(acc);
              } else if (event === "done") {
                const userMsg = data.user_message as ReaderChatMessage | undefined;
                const assistantMsg = data.assistant_message as ReaderChatMessage | undefined;
                if (userMsg && assistantMsg) {
                  setMessages((prev) => [...prev, userMsg, assistantMsg]);
                }
                setStreamingUser("");
                setStreamingReply("");
              }
            },
          },
        );
      } catch (e) {
        if (!controller.signal.aborted) setError(message(e));
        setStreamingUser("");
        setStreamingReply("");
      } finally {
        if (abortRef.current === controller) {
          abortRef.current = null;
          setStreaming(false);
        }
      }
    },
    [base, modelUid, streaming],
  );

  const stop = useCallback(() => {
    abortRef.current?.abort();
  }, []);

  const clear = useCallback(async () => {
    try {
      await api(`${base}/chat`, { method: "DELETE" });
      setMessages([]);
    } catch (e) {
      setError(message(e));
    }
  }, [base]);

  return {
    messages,
    models,
    modelUid,
    setModelUid,
    streaming,
    streamingUser,
    streamingReply,
    error,
    setError,
    ask,
    stop,
    clear,
  };
}
