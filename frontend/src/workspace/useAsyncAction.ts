import { useRef, useState } from "react";
import { message } from "./api";

export function useAsyncAction(onError: (error: string) => void) {
  const running = useRef<Promise<void> | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (action: () => Promise<void>) => {
    if (running.current) return;
    const pending = Promise.resolve().then(action);
    running.current = pending;
    setBusy(true);
    onError("");
    try {
      await pending;
    } catch (error) {
      onError(message(error));
    } finally {
      running.current = null;
      setBusy(false);
    }
  };
  return { run, busy };
}
