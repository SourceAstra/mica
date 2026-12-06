import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import type { DiscoveryProcessingResult, DiscoveryScreeningStatus } from "./types";

const processPath = "/discovery/process";
const stopPath = "/discovery/stop";

export function useScreeningStatus({ active = true, requestModel = true, refreshKey = 0 } = {}) {
  const [status, setStatus] = useState<DiscoveryScreeningStatus | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submissionNote, setSubmissionNote] = useState("");
  const [completion, setCompletion] = useState("");
  const latestRun = useRef<string | null>(null);
  const requestInFlight = useRef(false);
  const startOperation = useRef<AiOperation | null>(null);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer = 0;
    let reading = false;
    let fast = submitting;

    const poll = async () => {
      if (document.hidden || reading) return;
      reading = true;
      try {
        const next = await api<DiscoveryScreeningStatus>(processPath, { signal, timeoutMs: 8000 });
        if (signal.aborted) return;
        const job = next.screening;
        const terminal = job?.finished_at || (job?.result.interrupted && !job.running ? job.started_at : "");
        if (latestRun.current !== null && terminal && terminal !== latestRun.current) {
          setCompletion((current) => terminal > current ? terminal : current);
        }
        latestRun.current = terminal;
        fast = submitting || Boolean(job?.running);
        setStatus((current) => JSON.stringify(next) === JSON.stringify(current) ? current : next);
        setUnavailable(false);
      } catch {
        if (!signal.aborted) setUnavailable(true);
      } finally {
        reading = false;
        if (!signal.aborted && !document.hidden) timer = window.setTimeout(() => void poll(), fast ? 2500 : 15000);
      }
    };

    const onVisibility = () => {
      window.clearTimeout(timer);
      void poll();
    };
    document.addEventListener("visibilitychange", onVisibility);
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [active, refreshKey, submitting]);

  const busy = submitting || status?.screening?.running === true;

  const start = async () => {
    if (requestInFlight.current || status?.screening?.running) return null;
    requestInFlight.current = true;
    const op = newAiOperation();
    startOperation.current = op;
    setSubmitting(true);
    setSubmissionNote("");
    try {
      const result = await api<DiscoveryProcessingResult>(processPath, {
        method: "POST",
        body: JSON.stringify(requestModel ? { use_model: true } : {}),
        timeoutMs: 15000,
        signal: op.controller.signal,
        operation: op.operation,
      });
      if (!result.started && !result.running) {
        setSubmissionNote(result.reason === "configuration_changed"
          ? "设置已变更，请重新发起萃取。"
          : "本次请求未启动新一轮萃取，请查看最近任务状态。");
      }
      if (result.started) {
        if (latestRun.current === null) latestRun.current = "";
        if (result.running) {
          const startedAt = result.started_at || new Date().toISOString();
          setStatus((current) => ({
            timezone: current?.timezone || "",
            automatic_enabled: current?.automatic_enabled ?? false,
            model_ready: current?.model_ready,
            screening: {
              started_at: startedAt,
              finished_at: null,
              running: true,
              error: null,
              result,
              retry_at: result.retry_at ?? null,
            },
          }));
        }
      }
      const finished = result.finished_at;
      if (finished) setCompletion((current) => finished > current ? finished : current);
      return result;
    } catch {
      // 被停止的请求不算异常，任务状态以停止接口和轮询为准。
      if (!isStopped(op)) setSubmissionNote("启动请求未收到确认，请查看任务状态。");
      return null;
    } finally {
      requestInFlight.current = false;
      setSubmitting(false);
      if (startOperation.current === op) startOperation.current = null;
    }
  };

  /**
   * 停止本轮萃取：后端撤销任务租约并作废在途的模型调用，同时中止本地还在等待的启动请求。
   * 定时发起的萃取同样可以停；没有任务在跑时后端原样返回当前状态。
   */
  const stop = async () => {
    stopAiOperation(startOperation.current);
    try {
      const next = await api<DiscoveryScreeningStatus>(stopPath, { method: "POST", body: "{}", timeoutMs: 15000 });
      setStatus((current) => JSON.stringify(next) === JSON.stringify(current) ? current : next);
      setUnavailable(false);
    } catch {
      // 停止指令没送达：轮询会继续反映真实状态，不打断用户。
    }
  };

  return { status, unavailable, submitting, submissionNote, completion, busy, start, stop };
}
