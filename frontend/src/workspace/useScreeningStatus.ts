import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { DiscoveryProcessingResult, DiscoveryScreeningStatus } from "./types";

const processPath = "/discovery/process";

export function useScreeningStatus({ active = true, requestModel = true, refreshKey = 0 } = {}) {
  const [status, setStatus] = useState<DiscoveryScreeningStatus | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [submissionNote, setSubmissionNote] = useState("");
  const [completion, setCompletion] = useState("");
  const latestRun = useRef<string | null>(null);
  const requestInFlight = useRef(false);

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
    setSubmitting(true);
    setSubmissionNote("");
    try {
      const result = await api<DiscoveryProcessingResult>(processPath, {
        method: "POST",
        body: JSON.stringify(requestModel ? { use_model: true } : {}),
        timeoutMs: 1200000,
      });
      if (!result.started && !result.running) {
        setSubmissionNote(result.reason === "configuration_changed"
          ? "设置已变更，请重新发起萃取。"
          : "本次请求未启动新一轮萃取，请查看最近任务状态。");
      }
      const finished = result.finished_at;
      if (finished) setCompletion((current) => finished > current ? finished : current);
      return result;
    } catch {
      setSubmissionNote("启动请求未收到确认，请查看任务状态。");
      return null;
    } finally {
      requestInFlight.current = false;
      setSubmitting(false);
    }
  };

  return { status, unavailable, submitting, submissionNote, completion, busy, start };
}
