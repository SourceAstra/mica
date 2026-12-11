import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import {
  ChevronDown,
  CircleHelp,
  Compass,
  Home,
  Inbox,
  Layers,
  Menu,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  PenLine,
  Search,
  Settings,
  Sparkles,
  Sun,
  X,
} from "lucide-react";
import type { WorkspaceRoute } from "./routes";
import type { UpdateBannerInfo } from "./App";
import type { SleepChangeLog } from "./types";
import { MicaLogoMark } from "./ui";
import "./shell.css";

export type { WorkspaceRoute } from "./routes";

const routes = [
  { id: "today", label: "今日", icon: Home },
  { id: "discover", label: "发现", icon: Compass },
  { id: "library", label: "智库", icon: Layers },
  { id: "outputs", label: "工坊", icon: PenLine },
] as const;

const PHONE = "(max-width: 760px)";
const TABLET = "(max-width: 1100px)";
const SIDEBAR_PREF = "mica-sidebar-collapsed";

function readSidebarPreference(): boolean | null {
  try {
    const stored = localStorage.getItem(SIDEBAR_PREF);
    return stored === "true" ? true : stored === "false" ? false : null;
  } catch {
    return null;
  }
}

export function WorkspaceShell({
  route,
  light,
  inboxCount,
  tasteRevision,
  unseenSleepUpdate,
  updateInfo,
  snoozeUpdate,
  dismissUpdate,
  openAboutUpdates,
  openSearch,
  openTaste,
  openSettings,
  toggleTheme,
  children,
}: {
  route: WorkspaceRoute;
  light: boolean;
  inboxCount: number;
  tasteRevision?: number;
  unseenSleepUpdate?: SleepChangeLog | null;
  updateInfo?: UpdateBannerInfo | null;
  snoozeUpdate?: () => void;
  dismissUpdate?: () => void;
  openAboutUpdates?: () => void;
  openSearch: () => void;
  openTaste: () => void;
  openSettings: () => void;
  toggleTheme: () => void;
  children: ReactNode;
}) {
  const [preference, setPreference] = useState(readSidebarPreference);
  const [tablet, setTablet] = useState(() => window.matchMedia(TABLET).matches);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [updateOpen, setUpdateOpen] = useState(false);
  const updateWrapRef = useRef<HTMLDivElement>(null);
  const sidebar = useRef<HTMLElement>(null);
  const drawerTrigger = useRef<HTMLButtonElement>(null);
  const drawerClose = useRef<HTMLButtonElement>(null);
  const main = useRef<HTMLElement>(null);
  const collapsed = preference ?? tablet;
  const updateAvailable = updateInfo?.latest ?? null;

  useEffect(() => {
    if (!updateOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (updateWrapRef.current && !updateWrapRef.current.contains(e.target as Node)) setUpdateOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setUpdateOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [updateOpen]);

  useEffect(() => {
    const width = window.matchMedia(TABLET);
    const update = () => setTablet(width.matches);
    update();
    width.addEventListener("change", update);
    return () => width.removeEventListener("change", update);
  }, []);

  useEffect(() => {
    if (!drawerOpen) return;
    const screen = window.matchMedia(PHONE);
    const trigger = drawerTrigger.current;
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    drawerClose.current?.focus();
    const handleResize = () => { if (!screen.matches) setDrawerOpen(false); };
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setDrawerOpen(false);
      }
      if (event.key !== "Tab" || !sidebar.current) return;
      const controls = [...sidebar.current.querySelectorAll<HTMLElement>("a[href], button:not(:disabled)")]
        .filter((control) => control.getClientRects().length > 0);
      const first = controls[0];
      const last = controls.at(-1);
      if (event.shiftKey && document.activeElement === first && last) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last && first) {
        event.preventDefault();
        first.focus();
      }
    };
    screen.addEventListener("change", handleResize);
    document.addEventListener("keydown", handleKey);
    return () => {
      screen.removeEventListener("change", handleResize);
      document.removeEventListener("keydown", handleKey);
      document.body.style.overflow = overflow;
      if (screen.matches) trigger?.focus();
    };
  }, [drawerOpen]);

  const toggleSidebar = () => {
    const next = !collapsed;
    setPreference(next);
    try {
      localStorage.setItem(SIDEBAR_PREF, String(next));
    } catch {
      // 浏览器限制存储时，本次会话仍保留侧栏状态。
    }
  };

  const launch = (action: () => void) => {
    setDrawerOpen(false);
    action();
  };
  const showAboutUpdates = () => {
    setUpdateOpen(false);
    openAboutUpdates?.();
  };
  const openSettingsEntry = updateAvailable && openAboutUpdates ? showAboutUpdates : openSettings;
  const sidebarLabel = collapsed ? "展开侧栏" : "收起侧栏";
  const themeLabel = light ? "切换深色主题" : "切换浅色主题";
  const searchKey = /Mac/i.test(navigator.platform) ? "⌘K" : "Ctrl K";
  const tasteTitle = unseenSleepUpdate
    ? `昨夜睡梦更新了画像（v${unseenSleepUpdate.from_revision ?? "?"} → v${unseenSleepUpdate.to_revision ?? tasteRevision ?? "?"}）`
    : `认知画像${tasteRevision ? `（v${tasteRevision}）` : ""} · 查看与校准 AI 偏好`;

  return (
    <div className="workspace-shell" data-sidebar-collapsed={collapsed} data-drawer-open={drawerOpen}>
      {drawerOpen && (
        <div className="workspace-drawer-shade" aria-hidden="true" onClick={() => setDrawerOpen(false)} />
      )}
      <aside
        id="workspace-sidebar"
        className="workspace-sidebar"
        ref={sidebar}
        aria-label="工作区导航"
        role={drawerOpen ? "dialog" : undefined}
        aria-modal={drawerOpen || undefined}
      >
        <div className="workspace-sidebar-head">
          <a href="#today" className="workspace-sidebar-brand" aria-label="Mica 首页" onClick={() => setDrawerOpen(false)}>
            <MicaLogoMark size={26} />
            <span className="workspace-sidebar-brand-name">mica</span>
          </a>
          <button
            type="button" className="workspace-sidebar-toggle workspace-icon" aria-label={sidebarLabel} title={sidebarLabel}
            aria-expanded={!collapsed} aria-controls="workspace-main-nav" onClick={toggleSidebar}
          >
            {collapsed ? <PanelLeftOpen size={17} aria-hidden="true" /> : <PanelLeftClose size={17} aria-hidden="true" />}
          </button>
          <button type="button" className="workspace-drawer-close workspace-icon" ref={drawerClose}
            aria-label="关闭导航" onClick={() => setDrawerOpen(false)}>
            <X size={20} aria-hidden="true" />
          </button>
        </div>

        <div className="workspace-sidebar-scroll">
          <button type="button" className="workspace-side-item workspace-side-search" onClick={() => launch(openSearch)}
            aria-current={route === "search" ? "page" : undefined}
            aria-label="全局搜索与 AI 对话" title={`搜索或提问 · ${searchKey}`} aria-keyshortcuts="Control+K Meta+K">
            <Search size={18} aria-hidden="true" />
            <span className="workspace-side-label">搜索或提问…</span>
            <kbd className="workspace-side-shortcut">{searchKey}</kbd>
          </button>
          <nav id="workspace-main-nav" className="workspace-side-nav" aria-label="工作空间">
            {routes.map(({ id, label, icon: Icon }) => (
              <a key={id} href={`#${id}`} className="workspace-side-item" aria-label={label} title={label}
                aria-current={route === id ? "page" : undefined} onClick={() => setDrawerOpen(false)}>
                <Icon size={19} aria-hidden="true" />
                <span className="workspace-side-label">{label}</span>
              </a>
            ))}
          </nav>
        </div>

        <div className="workspace-sidebar-tools" role="group" aria-label="工作区工具">
          <button
            type="button"
            className="workspace-side-item"
            onClick={() => launch(openTaste)}
            aria-label="AI 认知画像"
            title={tasteTitle}
          >
            <Sparkles size={19} aria-hidden="true" />
            <span className="workspace-side-label">认知画像</span>
            {unseenSleepUpdate && <span className="v5-taste-dot" aria-hidden="true" />}
          </button>
          <a href="#inbox" className="workspace-side-item" onClick={() => setDrawerOpen(false)}
            aria-current={route === "inbox" ? "page" : undefined}
            aria-label={`待办 ${inboxCount} 项`} title={`待办 ${inboxCount} 项`}>
            <Inbox size={19} aria-hidden="true" />
            <span className="workspace-side-label">待办</span>
            {inboxCount > 0 && <span className="workspace-side-count" aria-hidden="true">{inboxCount > 99 ? "99+" : inboxCount}</span>}
          </a>
          <button type="button" className="workspace-side-item" onClick={() => launch(openSettingsEntry)}
            aria-label={updateAvailable ? `设置 · 新版本 v${updateAvailable} 可更新` : "设置"}
            title={updateAvailable ? `设置 · 新版本 v${updateAvailable} 可更新` : "设置"}
            aria-current={route === "settings" ? "page" : undefined}>
            <Settings size={19} aria-hidden="true" />
            <span className="workspace-side-label">设置</span>
            {updateAvailable && <span className="v5-taste-dot" aria-hidden="true" />}
          </button>
          <button type="button" className="workspace-side-item" onClick={toggleTheme} aria-label={themeLabel} title={themeLabel}>
            {light ? <Moon size={19} aria-hidden="true" /> : <Sun size={19} aria-hidden="true" />}
            <span className="workspace-side-label">{light ? "深色主题" : "浅色主题"}</span>
          </button>
        </div>
      </aside>

      <div className="workspace-content" inert={drawerOpen}>
        <a href="#workspace-content" className="workspace-skip" onClick={(event) => {
          event.preventDefault();
          main.current?.focus();
        }}>跳到正文</a>
        <header className="v5-topbar">
          <div className="v5-topbar-inner">
            <div className="v5-topbar-left">
              <a href="#today" className="v5-topbar-brand-link" aria-label="Mica 首页">
                <MicaLogoMark size={28} />
                <span className="v5-topbar-brand">mica</span>
              </a>
              <span className="v5-topbar-divider" aria-hidden="true" />
              <nav className="v5-topbar-nav" aria-label="主工作台">
                {routes.map(({ id, label }) => (
                  <a key={id} href={`#${id}`} aria-current={route === id ? "page" : undefined}>
                    {label}
                  </a>
                ))}
              </nav>
            </div>
            <div className="v5-topbar-center">
              <button
                type="button"
                className="v5-topbar-omnibar"
                onClick={openSearch}
                aria-current={route === "search" ? "page" : undefined}
                aria-label="全局搜索与 AI 对话"
                title={`搜索智库、线索或提问 · ${searchKey}`}
                aria-keyshortcuts="Control+K Meta+K"
              >
                <Search size={14} aria-hidden="true" />
                <span className="v5-topbar-omnibar-text">搜索智库、线索或提问…</span>
                <kbd className="v5-topbar-omnibar-key">{searchKey}</kbd>
              </button>
            </div>
            <div className="v5-topbar-tools">
              <button
                type="button"
                className="v5-topbar-icon v5-topbar-search-compact"
                onClick={openSearch}
                aria-current={route === "search" ? "page" : undefined}
                aria-label="全局搜索与 AI 对话"
                title={`搜索或提问 · ${searchKey}`}
                aria-keyshortcuts="Control+K Meta+K"
              >
                <Search size={16} aria-hidden="true" />
              </button>
              <button
                type="button"
                className="v5-topbar-icon"
                onClick={openTaste}
                aria-label="认知画像"
                title={tasteTitle}
              >
                <Sparkles size={16} aria-hidden="true" />
                {unseenSleepUpdate && <span className="v5-taste-dot" aria-hidden="true" />}
              </button>
              <a
                href="#inbox"
                className="v5-topbar-icon"
                aria-current={route === "inbox" ? "page" : undefined}
                aria-label={`待办 ${inboxCount} 项`}
                title={`待办 ${inboxCount} 项`}
              >
                <Inbox size={16} aria-hidden="true" />
                {inboxCount > 0 && (
                  <span className="v5-topbar-badge" aria-hidden="true">
                    {inboxCount > 99 ? "99+" : inboxCount}
                  </span>
                )}
              </a>
              {updateInfo && (
                <div className="v5-update-wrap" ref={updateWrapRef}>
                  <button type="button" className="v5-update-pill" onClick={showAboutUpdates}>
                    <span className="v5-update-dot" aria-hidden="true" />
                    <span className="v5-update-pill-go">新版本 v{updateInfo.latest}</span>
                  </button>
                  <button
                    type="button"
                    className={`v5-update-pill v5-update-quick${updateOpen ? " is-open" : ""}`}
                    aria-label="更新速览"
                    title="更新速览"
                    aria-expanded={updateOpen}
                    aria-haspopup="dialog"
                    onClick={() => setUpdateOpen((v) => !v)}
                  >
                    <ChevronDown size={12} aria-hidden="true" />
                  </button>
                  {updateOpen && (
                    <div className="v5-update-popover" role="dialog" aria-label={`发现新版本 v${updateInfo.latest}`}>
                      <div className="v5-update-popover-head">
                        <div>
                          <span className="v5-update-kicker">发现新版本</span>
                          <strong>
                            {updateInfo.current ? `v${updateInfo.current} → ` : ""}v{updateInfo.latest}
                          </strong>
                        </div>
                        <button
                          type="button"
                          className="v5-update-popover-x"
                          aria-label="关闭更新速览"
                          onClick={() => setUpdateOpen(false)}
                        >
                          <X size={14} aria-hidden="true" />
                        </button>
                      </div>
                      {(updateInfo.published_at || updateInfo.source) && (
                        <p className="v5-update-meta">
                          {[updateInfo.published_at, updateInfo.source === "gitee" ? "Gitee 镜像" : "GitHub Release"].filter(Boolean).join(" · ")}
                        </p>
                      )}
                      {updateInfo.highlights && updateInfo.highlights.length > 0 ? (
                        <ul className="v5-update-highlights">
                          {updateInfo.highlights.map((item, idx) => <li key={idx}>{item}</li>)}
                        </ul>
                      ) : (
                        <p className="v5-update-desc">新版本已发布，可前往发布页查看完整更新说明并下载安装。</p>
                      )}
                      <div className="v5-update-downloads">
                        {updateInfo.gitee_url && (
                          <a className="v5-btn is-primary" href={updateInfo.gitee_url} target="_blank" rel="noreferrer">
                            国内下载（Gitee）
                          </a>
                        )}
                        <a
                          className="v5-btn"
                          href={updateInfo.github_url || updateInfo.release_url || "https://github.com/SourceAstra/mica/releases/latest"}
                          target="_blank"
                          rel="noreferrer"
                        >
                          GitHub Releases
                        </a>
                      </div>
                      <div className="v5-update-popover-foot">
                        <button
                          type="button"
                          className="v5-update-link"
                          onClick={showAboutUpdates}
                        >
                          前往关于与更新
                        </button>
                        <div className="v5-update-foot-right">
                          <button
                            type="button"
                            className="v5-update-link"
                            onClick={() => {
                              setUpdateOpen(false);
                              snoozeUpdate?.();
                            }}
                          >
                            稍后提醒
                          </button>
                          <button
                            type="button"
                            className="v5-update-link"
                            onClick={() => {
                              setUpdateOpen(false);
                              dismissUpdate?.();
                            }}
                          >
                            忽略此版本
                          </button>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              )}
              <button
                type="button"
                className="v5-topbar-icon"
                onClick={openSettingsEntry}
                aria-current={route === "settings" ? "page" : undefined}
                aria-label={updateAvailable ? `设置 · 新版本 v${updateAvailable} 可更新` : "设置"}
                title={updateAvailable ? `设置 · 新版本 v${updateAvailable} 可更新` : "设置"}
              >
                <Settings size={16} aria-hidden="true" />
                {updateAvailable && <span className="v5-taste-dot" aria-hidden="true" />}
              </button>
              <button
                type="button"
                className="v5-topbar-icon"
                onClick={toggleTheme}
                aria-label={themeLabel}
                title={themeLabel}
              >
                {light ? <Moon size={16} aria-hidden="true" /> : <Sun size={16} aria-hidden="true" />}
              </button>
              <a
                href="#help"
                className="v5-topbar-icon"
                aria-current={route === "help" ? "page" : undefined}
                aria-label="使用指南"
                title="使用指南"
              >
                <CircleHelp size={16} aria-hidden="true" />
              </a>
            </div>
          </div>
        </header>
        <header className="workspace-phone-bar">
          <button type="button" className="workspace-icon" ref={drawerTrigger} aria-label="打开导航"
            aria-expanded={drawerOpen} aria-controls="workspace-sidebar" onClick={() => setDrawerOpen(true)}>
            <Menu size={22} aria-hidden="true" />
          </button>
          <a href="#today" className="workspace-phone-brand" aria-label="Mica 首页">
            <MicaLogoMark size={23} />
            <span>mica</span>
          </a>
          <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
            <button
              type="button"
              className="workspace-icon"
              aria-label="认知画像"
              title={tasteTitle}
              onClick={openTaste}
            >
              <Sparkles size={19} aria-hidden="true" />
              {unseenSleepUpdate && <span className="v5-taste-dot" aria-hidden="true" />}
            </button>
            <button type="button" className="workspace-icon" aria-label="全局检索" onClick={openSearch}>
              <Search size={20} aria-hidden="true" />
            </button>
            <a href="#help" className="workspace-icon" aria-label="使用指南" title="使用指南">
              <CircleHelp size={19} aria-hidden="true" />
            </a>
          </div>
        </header>
        <main id="workspace-content" className="workspace-main" tabIndex={-1} ref={main}>
          {children}
        </main>
        <nav className="v5-mobile-bottom" aria-label="移动端主导航">
          {routes.map(({ id, label, icon: Icon }) => (
            <a key={id} href={`#${id}`} aria-current={route === id ? "page" : undefined}>
              <Icon size={19} aria-hidden="true" />
              <span>{label}</span>
            </a>
          ))}
        </nav>
      </div>
    </div>
  );
}
