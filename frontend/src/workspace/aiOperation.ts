import { useCallback, useRef } from "react";
import { api } from "./api";

/**
 * 一次可停止的 AI 调用：operation 随 X-Mica-Operation 请求头发给后端，
 * 后端为这次调用登记取消令牌；controller 负责中止本地请求。
 */
export type AiOperation = { operation: string; controller: AbortController };

let sequence = 0;

// randomUUID 只在安全上下文（localhost / HTTPS）可用；局域网 HTTP 访问时退回到时间戳加随机数。
export function newAiOperation(): AiOperation {
  sequence = (sequence + 1) % 1_000_000;
  const random = typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
  return {
    operation: `ai-${random.replace(/-/g, "").slice(0, 24)}-${sequence}`,
    controller: new AbortController(),
  };
}

/** 先通知后端取消，再中止本地请求。取消指令尽力送达（keepalive），失败也不影响本地回到空闲。 */
export function stopAiOperation(op: AiOperation | null | undefined): void {
  if (!op || op.controller.signal.aborted) return;
  void api(`/operations/${encodeURIComponent(op.operation)}/cancel`, {
    method: "POST",
    body: "{}",
    timeoutMs: 8000,
    keepalive: true,
  }).catch(() => {});
  op.controller.abort();
}

/** 请求是否因用户点了停止而结束（此时不该按失败处理）。只认信号：超时中止不算停止。 */
export function isStopped(op: AiOperation): boolean {
  return op.controller.signal.aborted;
}

/**
 * AI 动作的停止控制。发起调用前 begin() 拿到 operation；进行中按钮点击即 stop()；
 * 请求结束后 end() 清掉引用，避免下一次点击误停。
 */
export function useAiOperation() {
  const current = useRef<AiOperation | null>(null);

  const begin = useCallback((): AiOperation => {
    const op = newAiOperation();
    current.current = op;
    return op;
  }, []);

  const stop = useCallback(() => stopAiOperation(current.current), []);

  const end = useCallback((op: AiOperation) => {
    if (current.current === op) current.current = null;
  }, []);

  return { begin, stop, end };
}
