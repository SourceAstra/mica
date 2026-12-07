import type { ButtonHTMLAttributes, ReactNode } from "react";
import { Square } from "lucide-react";
import "./aiStop.css";

/** 停止图块：实心圆角小方块（播放器停止键语义），所有停止控件复用。 */
export function StopGlyph({ size = 10, className }: { size?: number; className?: string }) {
  return <Square size={size} fill="currentColor" className={className} aria-hidden="true" />;
}

type Props = Omit<ButtonHTMLAttributes<HTMLButtonElement>, "onClick" | "children"> & {
  /** 进行中：按钮不再禁用，而是变成可点击的停止控件。 */
  busy: boolean;
  /** 进行中的文案，如「审计中…」。 */
  busyLabel: string;
  onStop: () => void;
  onClick: () => void;
  /** 空闲态的前置图标；进行中会旋转。 */
  icon?: ReactNode;
  children: ReactNode;
};

/**
 * AI 动作按钮：进行中变成可点击的停止控件（图标旋转 + 「…中」+ 停止方块）。
 * 点击即停止：通知后端取消并中止本次请求，见 aiOperation.ts。
 */
export function AiStopButton({
  busy, busyLabel, onStop, onClick, icon, children, className = "", disabled, title, ...rest
}: Props) {
  return (
    <button
      {...rest}
      type="button"
      className={`${className}${busy ? " ai-stoppable" : ""}`}
      aria-busy={busy}
      disabled={!busy && disabled}
      title={busy ? "进行中，点击停止" : title}
      onClick={busy ? onStop : onClick}
    >
      {icon && <span className={busy ? "ai-spin" : undefined} aria-hidden="true">{icon}</span>}
      {busy ? (
        <>
          {busyLabel}
          <StopGlyph className="ai-stop-glyph" />
        </>
      ) : children}
    </button>
  );
}
