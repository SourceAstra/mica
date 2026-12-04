import { useEffect, useRef } from "react";
import type { ReactNode } from "react";
import { ArrowLeft, Home, Layers, X } from "lucide-react";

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
