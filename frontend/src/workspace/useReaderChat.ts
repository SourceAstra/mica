import { useCallback, useEffect, useRef, useState } from "react";
import { api, message, streamSse } from "./api";
import { newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import type { ModelPoolEntry, ModelPoolResponse, ReaderChatMessage } from "./types";

export type ReaderPreset = { id: string; label: string; followup?: boolean };

/** 伴读工作台的追问预设（内置默认，接口下发后端内置提示词配置后覆盖）。 */
export const READER_FOLLOWUP_PRESETS: ReaderPreset[] = [
  { id: "plain_language", label: "大白话讲透" },
  { id: "formulas_metrics", label: "拆解参数与细节" },
  { id: "engineering_tradeoffs", label: "工程落地权衡" },
];

/**
 * 共享伴读对话内核：同一后端 `/reader/{type}/{id}`（历史 + 清空 + SSE 流式追问）。
 * 负责伴读工作台的模型选择与追问。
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
  const [presets, setPresets] = useState<ReaderPreset[]>(READER_FOLLOWUP_PRESETS);
  const [models, setModels] = useState<ModelPoolEntry[]>([]);
  const [modelStatus, setModelStatus] = useState<"loading" | "ready" | "error">("loading");
  const [modelUid, setModelUid] = useState(initialModelUid);
  const [streaming, setStreaming] = useState(false);
  const [streamingUser, setStreamingUser] = useState("");
  const [streamingReply, setStreamingReply] = useState("");
  const [error, setError] = useState("");
  const abortRef = useRef<AiOperation | null>(null);
  const base = `/reader/${encodeURIComponent(targetType)}/${encodeURIComponent(targetId)}`;

  useEffect(() => {
    const controller = new AbortController();
    void api<{ messages: ReaderChatMessage[]; presets?: ReaderPreset[] }>(`${base}/chat`, { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        setMessages(data.messages || []);
        if (data.presets?.length) setPresets(data.presets);
      })
      .catch((err) => { if (!controller.signal.aborted) setError(message(err)); });
    return () => controller.abort();
  }, [base]);

  useEffect(() => {
    if (!visibility) return;
    let controller: AbortController | undefined;
    const load = async () => {
      controller?.abort();
      controller = new AbortController();
      const { signal } = controller;
      try {
        const pool = await api<ModelPoolResponse>("/models/pool", { signal });
        if (signal.aborted) return;
        const enabled = pool.models.filter((model) => model.enabled && model.api_key_configured &&
          (visibility === "public_source" || model.is_private_boundary));
        setModels(enabled);
        setModelUid((current) => enabled.some((model) => model.uid === current) ? current
          : (enabled.find((model) => model.uid === pool.active_model_uid) || enabled[0])?.uid || "");
        setModelStatus("ready");
      } catch {
        if (!signal.aborted) setModelStatus("error");
      }
    };
    void load();
    window.addEventListener("focus", load);
    return () => {
      window.removeEventListener("focus", load);
      controller?.abort();
    };
  }, [visibility]);

  // 卸载时连服务端一起停止进行中的流式回答
  useEffect(() => () => stopAiOperation(abortRef.current), []);

  const ask = useCallback(
    async (opts: { preset?: string; text?: string }) => {
      if (streaming || !modelUid) return;
      const msgText = (opts.text ?? "").trim();
      if (!opts.preset && !msgText) return;
      stopAiOperation(abortRef.current);
      const op = newAiOperation();
      abortRef.current = op;
      const controller = op.controller;
      setStreaming(true);
      setError("");
      const presetLabel = presets.find((p) => p.id === opts.preset)?.label || "";
      setStreamingUser(msgText || presetLabel);
      setStreamingReply("");
      let acc = "";
      try {
        await streamSse(
          `${base}/chat/stream`,
          { preset: opts.preset || "", message: msgText, model_uid: modelUid },
          {
            signal: controller.signal,
            operation: op.operation,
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
        if (abortRef.current === op) {
          abortRef.current = null;
          setStreaming(false);
        }
      }
    },
    [base, modelUid, presets, streaming],
  );

  // 停止追问输出：通知后端关掉上游流，再中止本地读取。
  const stop = useCallback(() => {
    stopAiOperation(abortRef.current);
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
    presets,
    models,
    modelStatus,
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
