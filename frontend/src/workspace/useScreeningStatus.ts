import { useEffect, useRef, useState } from "react";
import { api, message } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import type { DiscoveryCollectionStatus, DiscoveryProcessingResult, DiscoveryScreeningStatus } from "./types";

const collectPath = "/discovery/collect";
const processPath = "/discovery/process";
const stopPath = "/discovery/stop";

export function useScreeningStatus({ active = true, requestModel = true, refreshKey = 0 } = {}) {
  const [status, setStatus] = useState<DiscoveryScreeningStatus | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [submittingPhase, setSubmittingPhase] = useState<"collecting" | "screening" | null>(null);
  const [submissionNote, setSubmissionNote] = useState("");
  const [completion, setCompletion] = useState("");
  const latestRun = useRef<string | null>(null);
  const latestCollect = useRef<string | null>(null);
  const requestInFlight = useRef(false);
  const startOperation = useRef<AiOperation | null>(null);
  const submitting = submittingPhase !== null;

  const advanceCompletion = (ref: { current: string | null }, stamp: string) => {
    if (ref.current !== null && stamp && stamp !== ref.current) {
      setCompletion((current) => stamp > current ? stamp : current);
    }
    ref.current = stamp;
  };

  const patchStatus = (patch: Partial<DiscoveryScreeningStatus>) => {
    setStatus((current) => ({
      timezone: current?.timezone || "",
      automatic_enabled: current?.automatic_enabled ?? false,
      model_ready: current?.model_ready,
      screening: current?.screening ?? null,
      collection: current?.collection ?? null,
      ...patch,
    }));
  };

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
        advanceCompletion(latestRun, terminal);
        advanceCompletion(latestCollect, next.collection?.finished_at || "");
        fast = submitting || Boolean(job?.running || next.collection?.running);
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

  const collecting = submittingPhase === "collecting" || status?.collection?.running === true;
  const analyzing = submittingPhase === "screening" || status?.screening?.running === true;
  const busy = collecting || analyzing;

  const setOptimisticScreening = (result: DiscoveryProcessingResult) => {
    if (latestRun.current === null) latestRun.current = "";
    if (result.running) {
      patchStatus({
        screening: {
          started_at: result.started_at || new Date().toISOString(),
          finished_at: null,
          running: true,
          error: null,
          result,
          retry_at: result.retry_at ?? null,
        },
      });
    }
    if (result.finished_at) {
      const finished = result.finished_at;
      setCompletion((current) => finished > current ? finished : current);
    }
  };

  const runSubmit = async <T,>(
    phase: "collecting" | "screening",
    work: (op: AiOperation) => Promise<T>,
    onError: (e: unknown, op: AiOperation) => void,
  ): Promise<T | null> => {
    if (requestInFlight.current || collecting || analyzing) return null;
    requestInFlight.current = true;
    const op = newAiOperation();
    startOperation.current = op;
    setSubmittingPhase(phase);
    setSubmissionNote("");
    try {
      return await work(op);
    } catch (e) {
      onError(e, op);
      return null;
    } finally {
      requestInFlight.current = false;
      setSubmittingPhase(null);
      if (startOperation.current === op) startOperation.current = null;
    }
  };

  const start = () => runSubmit("screening", async (op) => {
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
    if (result.started || result.running) setOptimisticScreening(result);
    return result;
  }, (_e, op) => {
    if (!isStopped(op)) setSubmissionNote("启动请求未收到确认，请查看任务状态。");
  });

  const collectAndScreen = () => runSubmit("collecting", async (op) => {
    const result = await api<DiscoveryProcessingResult & { sources?: number; phase?: string; collection?: DiscoveryCollectionStatus }>(
      collectPath,
      {
        method: "POST",
        body: JSON.stringify({ screen: true }),
        timeoutMs: 15000,
        signal: op.controller.signal,
        operation: op.operation,
      },
    );
    if (result.phase === "screening") {
      if (result.started || result.running) setOptimisticScreening(result);
    } else if (result.collection) {
      if (latestCollect.current === null) latestCollect.current = "";
      patchStatus({ collection: result.collection });
    } else if (result.running) {
      if (latestCollect.current === null) latestCollect.current = "";
      patchStatus({
        collection: {
          running: true, total: result.sources ?? 0, completed: 0,
          imported_count: 0, failed_sources: 0,
          started_at: new Date().toISOString(), finished_at: null,
        },
      });
    } else if (result.finished_at) {
      const finished = result.finished_at;
      setCompletion((current) => finished > current ? finished : current);
    }
    return result;
  }, (e, op) => {
    if (!isStopped(op)) setSubmissionNote(message(e));
  });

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

  return { status, unavailable, submitting, submittingPhase, submissionNote, completion, collecting, analyzing, busy, start, collectAndScreen, stop };
}
