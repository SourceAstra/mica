import { useEffect, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { ArrowLeft, Home, Layers, Lock, Maximize2, Minimize2, X } from "lucide-react";

export function useFullscreen(active = true) {
  const [fullscreen, setFullscreen] = useState(false);
  useEffect(() => { if (!active) setFullscreen(false); }, [active]);
  useEffect(() => {
    if (!active || !fullscreen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented && !document.querySelector(".workspace-backdrop, .tr-overlay, details[open]")) {
        e.preventDefault();
        setFullscreen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active, fullscreen]);
  return [fullscreen, setFullscreen] as const;
}

export function FullscreenButton({
  fullscreen,
  onToggle,
  className = "workspace-btn",
  style,
}: {
  fullscreen: boolean;
  onToggle: () => void;
  className?: string;
  style?: CSSProperties;
}) {
  return (
    <button type="button" className={className} style={style} aria-pressed={fullscreen}
      title={fullscreen ? "退出全屏 (Esc)" : "全屏模式"} onClick={onToggle}>
      {fullscreen ? <Minimize2 size={13} aria-hidden="true" /> : <Maximize2 size={13} aria-hidden="true" />}
      {fullscreen ? " 退出全屏" : " 全屏"}
    </button>
  );
}

export function MicaLogoMark({ size = 28, className }: { size?: number; className?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 64 64"
      width={size}
      height={size}
      fill="none"
      aria-hidden="true"
      className={className ? `mica-logo-mark ${className}` : "mica-logo-mark"}
    >
      <path d="M32 6 L57 20.5 L32 35 L7 20.5 Z" fill="var(--mica-logo-top, #2d8a65)" />
      <path d="M13.98 27.95 L32 38.4 L50.02 27.95 L57 32 L32 46.5 L7 32 Z" fill="var(--mica-logo-mid, #1b5e43)" />
      <path d="M13.98 39.45 L32 49.9 L50.02 39.45 L57 43.5 L32 58 L7 43.5 Z" fill="var(--mica-logo-bot, #0e2e22)" />
    </svg>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="workspace-empty">{children}</p>;
}

export function WorkspacePageHeader({
  title,
  context,
  description,
  navigation,
  actions,
  compact = false,
}: {
  title: string;
  context?: ReactNode;
  description?: string;
  navigation?: ReactNode;
  actions?: ReactNode;
  compact?: boolean;
}) {
  if (compact) {
    return (
      <header className="workspace-pagehead is-compact">
        <h1 className="workspace-sr-only">{title}</h1>
        {navigation && <div className="workspace-pagehead-nav">{navigation}</div>}
        {actions && <div className="workspace-page-actions">{actions}</div>}
      </header>
    );
  }
  return (
    <header className={`workspace-pagehead${navigation ? " has-nav" : ""}`}>
      <div className="workspace-pagehead-top">
        <div className="workspace-page-title">
          <div>
            <h1>{title}</h1>
            {context && <span className="workspace-page-context">{context}</span>}
          </div>
          {description && <p>{description}</p>}
        </div>
        {actions && <div className="workspace-page-actions">{actions}</div>}
      </div>
      {navigation && <div className="workspace-pagehead-nav">{navigation}</div>}
    </header>
  );
}

export function WorkspaceDetail({
  title,
  backHref,
  backLabel,
  actions,
  children,
}: {
  title: string;
  backHref: string;
  backLabel: string;
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="workspace-detail-page">
      <a className="workspace-backlink" href={backHref}>
        <ArrowLeft size={16} aria-hidden="true" /> {backLabel}
      </a>
      <WorkspacePageHeader title={title} actions={actions} />
      {children}
    </section>
  );
}

export function Card({
  title,
  icon: Icon = Layers,
  action,
  children,
  className = "",
}: {
  title: string;
  icon?: typeof Home;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={"workspace-card " + className}>
      <div className="workspace-cardhead">
        <h2>
          <Icon size={22} />
          {title}
        </h2>
        {action}
      </div>
      {children}
    </section>
  );
}

export function Tabs<T extends string>({
  items,
  active,
  onChange,
  label = "子视图切换",
  id,
  className = "",
}: {
  items: readonly { id: T; label: string; count?: number }[];
  active: T;
  onChange: (id: T) => void;
  label?: string;
  id?: string;
  className?: string;
}) {
  return (
    <div className={`workspace-tabs ${className}`} role="tablist" aria-label={label}>
      {items.map((item, index) => (
        <button
          key={item.id}
          type="button"
          role="tab"
          id={id && `${id}-${item.id}`}
          aria-controls={id && `${id}-panel`}
          aria-selected={active === item.id}
          tabIndex={item.id === active ? 0 : -1}
          className={active === item.id ? "active" : ""}
          onClick={() => onChange(item.id)}
          onKeyDown={(e) => {
            const moves: Record<string, number | undefined> = {
              ArrowRight: (index + 1) % items.length,
              ArrowLeft: (index + items.length - 1) % items.length,
              Home: 0,
              End: items.length - 1,
            };
            const next = moves[e.key];
            if (next === undefined) return;
            e.preventDefault();
            const buttons = e.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]');
            buttons?.[next]?.focus();
            onChange(items[next].id);
          }}
        >
          {item.label}
          {item.count !== undefined ? ` (${item.count})` : ""}
        </button>
      ))}
    </div>
  );
}

export function StatusPill({
  tone = "neutral",
  children,
}: {
  tone?: "ok" | "warn" | "danger" | "neutral";
  children: ReactNode;
}) {
  return <span className={`workspace-pill workspace-pill-${tone}`}>{children}</span>;
}

export function LocalBadge({ label = "仅本地", compact = false }: { label?: string; compact?: boolean }) {
  return (
    <span className={`v5-badge local${compact ? " compact" : ""}`} title="仅限本地保存的私有资料/约束，默认不外发给公开渠道或 NotebookLM">
      <Lock size={compact ? 10 : 12} aria-hidden="true" /> {compact ? "本地" : label}
    </span>
  );
}

export type ConfirmDialogOptions = {
  title: string;
  message: string;
  field?: ReactNode;
  hint?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
  privacy?: boolean;
};

type ConfirmRequest = { opts: ConfirmDialogOptions; resolve: (ok: boolean) => void };
const confirmQueue: ConfirmRequest[] = [];
let confirmListener: (() => void) | null = null;
let confirmHostCount = 0;

export function confirmDialog(opts: ConfirmDialogOptions): Promise<boolean> {
  if (confirmHostCount <= 0) {
    const suffix = opts.hint ? `\n\n${opts.hint}` : "";
    return Promise.resolve(window.confirm(`${opts.message}${suffix}`));
  }
  return new Promise<boolean>((resolve) => {
    confirmQueue.push({ opts, resolve });
    confirmListener?.();
  });
}

export function ConfirmDialogHost() {
  const [, setTick] = useState(0);
  useEffect(() => {
    confirmHostCount += 1;
    confirmListener = () => setTick((v) => v + 1);
    return () => {
      confirmHostCount -= 1;
      if (confirmHostCount <= 0) confirmListener = null;
    };
  }, []);
  const current = confirmQueue[0];
  if (!current) return null;
  const finish = (ok: boolean) => {
    if (confirmQueue[0] === current) confirmQueue.shift();
    current.resolve(ok);
    setTick((v) => v + 1);
  };
  const { opts } = current;
  return (
    <Modal title={opts.title} className="workspace-confirm-dialog" close={() => finish(false)}>
      <div className="workspace-form">
        {opts.privacy && <LocalBadge label="P01 本地隐私边界" />}
        <p className="workspace-confirm-msg">{opts.message}</p>
        {opts.field}
        {opts.hint && <p className="workspace-confirm-hint">{opts.hint}</p>}
        <div className="workspace-dialog-actions">
          <button type="button" className="workspace-btn" onClick={() => finish(false)}>
            {opts.cancelLabel || "取消"}
          </button>
          <button
            type="button"
            className={opts.danger ? "v5-btn danger" : "workspace-primary"}
            onClick={() => finish(true)}
          >
            {opts.confirmLabel || "确定"}
          </button>
        </div>
      </div>
    </Modal>
  );
}

export function useElapsedSeconds(active: boolean): number {
  const [sec, setSec] = useState(0);
  useEffect(() => {
    if (!active) { setSec(0); return; }
    const start = Date.now();
    setSec(0);
    const id = window.setInterval(() => setSec(Math.floor((Date.now() - start) / 1000)), 1000);
    return () => window.clearInterval(id);
  }, [active]);
  return sec;
}

export async function withLocalConfirm<T>(
  run: (allowLocal: boolean) => Promise<T>,
): Promise<{ result: T; allowedOnce: boolean }> {
  try {
    return { result: await run(false), allowedOnce: false };
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e || "");
    if (!msg.startsWith("P01 隐私拦截：")) throw e;
    const ok = await confirmDialog({
      title: "P01 本地隐私外发确认",
      message: msg.replace(/^P01 隐私拦截：\s*/, "") || msg,
      hint: "仅对本次 AI 调用放行相关 local_only 资料，不会修改或保存为全局外发设置。",
      cancelLabel: "取消",
      confirmLabel: "仅本次允许外发",
      privacy: true,
    });
    if (!ok) {
      throw e;
    }
    return { result: await run(true), allowedOnce: true };
  }
}

export function Modal({
  title,
  close,
  wide = false,
  className = "",
  children,
}: {
  title: string;
  close: () => void;
  wide?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const closeRef = useRef(close);
  closeRef.current = close;
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    ref.current?.focus();
    const handler = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented && ref.current?.contains(document.activeElement)) {
        event.preventDefault();
        closeRef.current();
      }
      if (event.key === "Tab") {
        const nodes = ref.current?.querySelectorAll<HTMLElement>(
          'button:not(:disabled),a[href],input:not(:disabled),textarea:not(:disabled),select:not(:disabled),[tabindex="0"]',
        );
        if (!nodes?.length) return;
        const first = nodes[0],
          last = nodes[nodes.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", handler);
    return () => {
      document.removeEventListener("keydown", handler);
      previous?.focus();
    };
  }, []);
  return (
    <div
      className="workspace-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <div
        className={`workspace-dialog${wide ? " workspace-dialog-wide" : ""} ${className}`}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        ref={ref}
      >
        <div className="workspace-dialoghead">
          <h2>{title}</h2>
          <button className="workspace-icon" onClick={close} aria-label="关闭">
            <X />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function LayoutDensityToggle<T extends string>({
  value,
  onChange,
  options,
  ariaLabel = "排版密度",
}: {
  value: T;
  onChange: (next: T) => void;
  options: ReadonlyArray<{ value: T; label: string }>;
  ariaLabel?: string;
}) {
  return (
    <div className="v5-col-seg" role="group" aria-label={ariaLabel}>
      {options.map((opt) => (
        <button
          key={opt.value}
          type="button"
          className={value === opt.value ? "active" : ""}
          aria-pressed={value === opt.value}
          onClick={() => onChange(opt.value)}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}
