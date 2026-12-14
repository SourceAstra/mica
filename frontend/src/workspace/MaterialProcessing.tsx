import { useEffect, useRef, useState } from "react";
import { CheckCircle2 } from "lucide-react";
import { api, message } from "./api";
import type { MaterialCounts } from "./types";

export function MaterialProcessing({ refreshKey, onChanged }: { refreshKey: number; onChanged: () => void }) {
  const [counts, setCounts] = useState<MaterialCounts | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const changed = useRef(onChanged);
  changed.current = onChanged;
  const previous = useRef<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let loading = false;
    const load = async () => {
      if (loading) return;
      loading = true;
      try {
        const result = await api<{ counts: MaterialCounts }>("/library/processing", { signal: controller.signal });
        if (controller.signal.aborted) return;
        const signature = JSON.stringify(result.counts);
        if (previous.current !== null && previous.current !== signature) changed.current();
        previous.current = signature;
        setCounts(result.counts);
        setError("");
      } catch (e) {
        if (!controller.signal.aborted) setError(message(e));
      } finally {
        loading = false;
      }
    };
    void load();
    const timer = window.setInterval(() => { void load(); }, 6000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [refreshKey, reload]);

  const process = async (retryFailed: boolean) => {
    setBusy(true);
    setError("");
    try {
      await api("/library/processing", { method: "POST", body: JSON.stringify({ retry_failed: retryFailed }), timeoutMs: 120000 });
      changed.current();
      setReload((value) => value + 1);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };
  const total = counts ? counts.pending + counts.ready + counts.no_text + counts.failed : 0;
  const hasWork = Boolean(busy || (counts && (counts.pending > 0 || counts.failed > 0)));
  const breakdown = counts
    ? `已整理 ${counts.ready} · 待整理 ${counts.pending} · 暂无文本 ${counts.no_text} · 失败 ${counts.failed}`
    : "";

  return (
    <div className={`material-processing-inline${hasWork ? " is-active" : ""}`} role="region" aria-label="本地资料整理">
      {!counts && !error && <span className="material-processing-status">整理状态读取中…</span>}
      {counts && !hasWork && (
        <span className="material-processing-status is-done v5-tabular" aria-live="polite" title={breakdown}>
          <CheckCircle2 size={14} aria-hidden="true" />
          已整理 {counts.ready}
          {counts.no_text > 0 ? ` · 暂无文本 ${counts.no_text}` : ""}
        </span>
      )}
      {counts && hasWork && (
        <>
          <span className="material-processing-status v5-tabular" aria-live="polite" title={breakdown}>
            已整理 {counts.ready}/{total}
            {counts.pending > 0 ? ` · 待整理 ${counts.pending}` : ""}
            {counts.failed > 0 && <span className="material-processing-failed"> · 失败 {counts.failed}</span>}
          </span>
          {total > 0 && (counts.pending > 0 || busy) && (
            <progress value={total - counts.pending} max={total} aria-label={`已完成整理检查 ${total - counts.pending} 份，共 ${total} 份`} />
          )}
          {(counts.pending > 0 || busy) && (
            <button type="button" className="v5-btn soft" disabled={busy || !counts.pending} onClick={() => { void process(false); }}>
              {busy ? "整理中…" : "继续整理"}
            </button>
          )}
          {counts.failed > 0 && (
            <button type="button" className="v5-btn" disabled={busy} onClick={() => { void process(true); }}>
              重试失败项
            </button>
          )}
        </>
      )}
      {error && <span className="material-processing-error" role="alert">{error}</span>}
    </div>
  );
}
