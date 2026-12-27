import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  api,
  message,
} from "./api";
import type { Item, Output, SleepChangeLog, TasteModel, Workspace } from "./api";
import { CreateOutputModal, type CreateOutputPreset, type CreationRefItem } from "./CreateOutputModal";
import { DiscoverView } from "./DiscoverView";
import { HelpView } from "./HelpView";
import { InboxView } from "./InboxView";
import { ItemDetailView } from "./ItemDetailView";
import { LibraryView } from "./LibraryView";
import type { WorkspaceEntryState } from "./Onboarding";
import { SearchChatView } from "./SearchChatView";
import { SettingsView } from "./SettingsView";
import type { ThemeSynthesisPayload } from "./RelatedDocsPanel";
import { StudioView } from "./StudioView";
import { StudioWorkbench } from "./StudioWorkbench";
import { TasteModelDrawer } from "./TasteModelDrawer";
import { TechnicalReadingWorkbench } from "./TechnicalReading";
import { KeepTopicsModal } from "./TopicTagsModal";
import { TodayView } from "./TodayView";
import { ConfirmDialogHost, Modal, WorkspaceDetail } from "./ui";
import { libraryLocation, outputLocation, readerLocation, readWorkspaceLocation, settingsLocation } from "./routes";
import type { SettingsSubtab, SettingsTab, WorkspaceRoute } from "./routes";
import { WorkspaceShell } from "./WorkspaceShell";
import { UpdateNotice } from "./UpdateNotice";
import "./styles.css";
import "./v5.css";

export type UpdateBannerInfo = {
  current?: string;
  latest: string;
  source?: string;
  release_url?: string;
  gitee_url?: string;
  github_url?: string;
  /** 本机平台安装包直链；清单没有对应包时为空 */
  download_url?: string;
  download_label?: string;
  published_at?: string;
  highlights?: string[];
};
type UpdateCheckBadge = Partial<UpdateBannerInfo> & { has_update?: boolean };

const UPDATE_SEEN_KEY = "mica-update-seen-version";

export function WorkspaceApp({
  configuration,
  openProfile,
  light,
  toggleTheme,
}: WorkspaceEntryState) {
  const profile = configuration.profile;
  const [screen, setScreen] = useState(readWorkspaceLocation),
    [workspace, setWorkspace] = useState<Workspace | null>(null),
    [error, setError] = useState(""),
    [loading, setLoading] = useState(true),
    [domain, setDomain] = useState(""),
    [tasteOpen, setTasteOpen] = useState(false),
    [tasteInitialTab, setTasteInitialTab] = useState<"consolidation" | "tuning">("consolidation"),
    [tasteRevision, setTasteRevision] = useState<number | undefined>(undefined),
    [unseenSleepUpdate, setUnseenSleepUpdate] = useState<SleepChangeLog | null>(null),
    [inboxCount, setInboxCount] = useState(0),
    [settingsBackId, setSettingsBackId] = useState<string | null>(null),
    [importOpen, setImportOpen] = useState(false),
    [output, setOutput] = useState<Output | null>(null),
    [outputError, setOutputError] = useState(""),
    [libraryColumn, setLibraryColumn] = useState(""),
    [settingsVersion, setSettingsVersion] = useState(0),
    [createPreset, setCreatePreset] = useState<CreateOutputPreset | null>(null),
    [refreshKey, setRefreshKey] = useState(0);
  const workspaceRequest = useRef<AbortController | null>(null);
  const editorHint = useRef<Output | null>(null);
  const dirtyEditor = useRef<string | null>(null);
  const currentHash = useRef(window.location.hash || "#today");
  const route = screen.page;
  const activeOutputId = screen.page === "outputs" ? screen.id : undefined;
  const editorActive = !!output && activeOutputId === output.id;

  const load = useCallback(() => {
    workspaceRequest.current?.abort();
    const controller = new AbortController();
    workspaceRequest.current = controller;
    setError("");
    setLoading(true);
    void Promise.all([
      api<Workspace>("/workspace", { signal: controller.signal }),
      api<{ total: number }>("/inbox", { signal: controller.signal }).catch(() => ({
        total: 0,
      })),
      api<{ taste: TasteModel; unseen_sleep_update: SleepChangeLog | null }>("/taste-model", {
        signal: controller.signal,
      }).catch(() => null),
    ])
      .then(([data, ib, tm]) => {
        if (!controller.signal.aborted) {
          setWorkspace(data);
          setInboxCount(ib.total);
          if (tm?.taste) {
            setTasteRevision(tm.taste.revision);
            setUnseenSleepUpdate(tm.unseen_sleep_update ?? tm.taste.unseen_sleep_update ?? null);
          }
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
  }, []);

  const refresh = () => {
    setRefreshKey((key) => key + 1);
    load();
  };

  useEffect(() => {
    load();
    return () => workspaceRequest.current?.abort();
  }, [load]);

  useEffect(() => {
    const controller = new AbortController();
    const timer = window.setInterval(() => {
      void api<{ total: number }>("/inbox", { signal: controller.signal }).then((ib) => setInboxCount(ib.total)).catch(() => undefined);
    }, 60_000);
    return () => { window.clearInterval(timer); controller.abort(); };
  }, []);

  useEffect(() => {
    const listener = () => {
      const next = readWorkspaceLocation();
      const id = next.page === "outputs" ? next.id : undefined;
      if (id && dirtyEditor.current && dirtyEditor.current !== id) {
        if (!window.confirm("当前文稿有未保存修改，确定切换文稿？")) {
          window.history.replaceState(window.history.state, "", currentHash.current);
          return;
        }
        dirtyEditor.current = null;
      }
      if (next.page === "settings" && !currentHash.current.startsWith("#settings")) {
        setSettingsBackId(currentHash.current.match(/^#outputs\/([a-zA-Z0-9_-]+)$/)?.[1] ?? null);
      }
      currentHash.current = window.location.hash || "#today";
      setScreen(next);
    };
    window.addEventListener("hashchange", listener);
    return () => window.removeEventListener("hashchange", listener);
  }, []);

  useEffect(() => {
    if (!activeOutputId || activeOutputId === output?.id) return;
    setOutputError("");
    const known = editorHint.current?.id === activeOutputId
      ? editorHint.current
      : workspace?.outputs.find(({ id }) => id === activeOutputId);
    if (known) {
      setOutput(known);
      return;
    }
    const controller = new AbortController();
    void api<{ output: Output }>(`/outputs/${encodeURIComponent(activeOutputId)}`, { signal: controller.signal })
      .then(({ output: found }) => { if (!controller.signal.aborted) setOutput(found); })
      .catch((e) => { if (!controller.signal.aborted) setOutputError(message(e)); });
    return () => controller.abort();
  }, [activeOutputId, output?.id, workspace?.outputs]);

  useEffect(() => {
    const listener = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        if (document.querySelector('#workspace-sidebar[aria-modal="true"]')) return;
        if (document.querySelector(".workspace-dialog")) return;
        e.preventDefault();
        window.location.hash = "#search";
        window.setTimeout(() => {
          document.querySelector<HTMLTextAreaElement>('[data-chat-input="true"]')?.focus();
        }, 40);
      }
    };
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, []);

  const navigate = (hash: string) => { window.location.hash = hash; };
  const go = (page: WorkspaceRoute) => navigate(`#${page}`);
  const openItemId = (id: string) => navigate(readerLocation("item", id));
  const openKnowledge = (id: string) => navigate(readerLocation("knowledge_page", id));
  const openSynthesisPreset = (p: {
    pageIds: string[];
    itemIds: string[];
    refs?: CreationRefItem[];
    title: string;
    instructions?: string;
    docType?: "tech_doc" | "wechat_article" | "comparison" | "architecture_rfc";
    prefill?: boolean;
    prefillId?: string;
  }) => {
    const fallbackRefs: CreationRefItem[] = [
      ...p.pageIds.map((id) => ({ type: "knowledge_page" as const, id, title: id })),
      ...p.itemIds.map((id) => ({ type: "item" as const, id, title: id })),
    ];
    setCreatePreset({
      refs: p.refs && p.refs.length ? p.refs : fallbackRefs,
      title: p.title || "",
      instructions: p.instructions || "",
      docType: p.docType || "tech_doc",
      prefill: p.prefill !== false,
      prefillId: p.prefillId,
      defaultKind: profile.output_kind,
    });
  };
  const launchSynthesis = (p: ThemeSynthesisPayload) => openSynthesisPreset({
    pageIds: p.pageIds,
    itemIds: p.itemIds,
    refs: p.refs,
    title: p.defaultTitle,
    instructions: p.defaultInstructions,
    docType: p.docType,
    prefill: p.prefill,
    prefillId: p.prefillId,
  });
  const openOutput = (item: Output) => {
    editorHint.current = item;
    navigate(outputLocation(item.id));
  };
  const openSettings = (tab: SettingsTab, subtab?: SettingsSubtab, app?: string) => {
    navigate(settingsLocation(tab, subtab, app));
  };
  const updateEditorDirty = useCallback((id: string, dirty: boolean) => {
    if (dirty) dirtyEditor.current = id;
    else if (dirtyEditor.current === id) dirtyEditor.current = null;
  }, []);

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [screen]);

  // 新版本徽标：启动时检查一次（服务端有 1h 缓存，离线/失败静默）。
  const [updateInfo, setUpdateInfo] = useState<UpdateBannerInfo | null>(null);
  useEffect(() => {
    let alive = true;
    api<UpdateCheckBadge>("/updates/check")
      .then((data) => {
        if (!alive || !data.has_update || !data.latest) return;
        let seen: string | null = null;
        try {
          seen = localStorage.getItem(UPDATE_SEEN_KEY);
        } catch {
          // 浏览器限制存储时按未读处理
        }
        if (seen !== data.latest) {
          setUpdateInfo({
            current: data.current,
            latest: data.latest,
            source: data.source,
            release_url: data.release_url,
            gitee_url: data.gitee_url,
            github_url: data.github_url,
            download_url: data.download_url,
            download_label: data.download_label,
            published_at: data.published_at,
            highlights: Array.isArray(data.highlights) ? data.highlights : [],
          });
        }
      })
      .catch(() => { /* 离线/清单不可达时不打扰 */ });
    return () => { alive = false; };
  }, []);

  const snoozeUpdate = useCallback(() => {
    setUpdateInfo(null);
  }, []);

  const dismissUpdate = useCallback(() => {
    if (!updateInfo) return;
    try {
      localStorage.setItem(UPDATE_SEEN_KEY, updateInfo.latest);
    } catch {
      // 浏览器限制存储时，本次会话内也已读
    }
    setUpdateInfo(null);
  }, [updateInfo]);

  const detailId = screen.page === "library" || screen.page === "outputs"
    ? screen.id
    : screen.page === "reader"
      ? `${screen.targetType}:${screen.targetId}`
      : undefined;
  useEffect(() => {
    document.getElementById("workspace-content")?.focus({ preventScroll: true });
  }, [route, detailId]);

  const domains = workspace?.domains || profile.domains;

  return (
    <div className="workspace-app">
      <WorkspaceShell
        route={route}
        light={light}
        inboxCount={inboxCount}
        tasteRevision={tasteRevision}
        unseenSleepUpdate={unseenSleepUpdate}
        updateInfo={updateInfo}
        openAboutUpdates={() => openSettings("data", "about")}
        openSearch={() => {
          go("search");
          window.setTimeout(() => {
            document.querySelector<HTMLTextAreaElement>('[data-chat-input="true"]')?.focus();
          }, 40);
        }}
        openTaste={() => { setTasteInitialTab("consolidation"); setTasteOpen(true); }}
        openSettings={() => {
          if (route !== "settings") openSettings(route === "discover" ? "discovery" : "models");
        }}
        toggleTheme={toggleTheme}
      >
        {error && (
          <div className="workspace-error" role="alert">
            {error}
            <button onClick={load}>重试</button>
          </div>
        )}
        {loading && !workspace && <p role="status">正在读取本地工作空间…</p>}

        {route === "today" && (
          <TodayView
            profileTaskTitle={profile.task_title}
            profileTaskQuestion={profile.task_question}
            domains={domains}
            domain={domain}
            setDomain={setDomain}
            refreshKey={refreshKey}
            onTasteRevision={setTasteRevision}
            openKnowledge={openKnowledge}
            openOutput={openOutput}
            openInbox={() => go("inbox")}
            openProfile={openProfile}
            openTaste={() => { setTasteInitialTab("consolidation"); setTasteOpen(true); }}
            openTuning={() => { setTasteInitialTab("tuning"); setTasteOpen(true); }}
            openTopic={(topicId) => navigate(libraryLocation("topics", topicId))}
            go={go}
            refresh={refresh}
          />
        )}

        {screen.page === "library" && <>
          <div hidden={Boolean(screen.id) && screen.tab !== "topics"}>
            <LibraryView tab={screen.tab} onTabChange={(tab) => navigate(libraryLocation(tab))}
              domains={domains} initialDomain={libraryColumn}
              initialTopicId={screen.tab === "topics" ? screen.id : undefined}
              onDomainChange={setLibraryColumn}
              openItemId={openItemId} openOutput={openOutput}
              openKnowledge={openKnowledge}
              openTopic={(topicId) => navigate(libraryLocation("topics", topicId))}
              importFile={() => setImportOpen(true)}
              refreshKey={refreshKey} onChanged={refresh} />
          </div>
          {screen.tab === "materials" && screen.id && <ItemDetailView key={screen.id} itemId={screen.id}
            domains={domains}
            updated={refresh}
            create={(source) => setCreatePreset({
              refs: [{ type: "item", id: source.id, title: source.title, topic: source.primary_topic }],
              title: source.title,
              sourceId: source.id,
              prefill: source.media_type !== "application/pdf",
              prefillId: source.id,
              defaultKind: profile.output_kind,
            })}
            onDeleted={() => { refresh(); navigate(libraryLocation("columns")); }}
            openItemId={openItemId} openKnowledge={openKnowledge}
            onSynthesizeWithTheme={launchSynthesis}
            published={(id) => { refresh(); openKnowledge(id); }} />}
        </>}

        {route === "discover" && (
          <DiscoverView
            collected={screen.page === "discover" && screen.view === "collected"}
            initialTab={screen.page === "discover" && screen.view === "probes" ? "probes" : undefined}
            domains={domains}
            refreshKey={refreshKey + settingsVersion}
            openKnowledge={openKnowledge}
            openSettings={(section) => openSettings("discovery", section)}
            onChanged={refresh}
            onTasteRevision={setTasteRevision}
          />
        )}

        {screen.page === "outputs" && <div hidden={!!screen.id}>
          <StudioView
            domains={domains}
            refreshKey={refreshKey}
            openOutput={openOutput}
            openCreate={() => setCreatePreset({ refs: [], defaultKind: profile.output_kind })}
            openLibraryColumn={(dom) => {
              setLibraryColumn(dom);
              navigate(libraryLocation("columns"));
            }}
            openTopicResearch={(branchId) => navigate(libraryLocation("topics", branchId))}
            onDeletedOutput={(deletedId) => {
              if (output?.id === deletedId) setOutput(null);
              if (editorHint.current?.id === deletedId) editorHint.current = null;
              if (dirtyEditor.current === deletedId) dirtyEditor.current = null;
              refresh();
            }}
            onChanged={refresh}
          />
        </div>}
        {activeOutputId && !editorActive && (
          <WorkspaceDetail title="创作台" backHref="#outputs" backLabel="返回产出">
            {outputError ? <p className="workspace-error" role="alert">{outputError}</p>
              : <p role="status">正在读取文稿…</p>}
          </WorkspaceDetail>
        )}
        {output && <div hidden={!editorActive}>
          <StudioWorkbench key={output.id} output={output} active={editorActive}
            allOutputs={workspace?.outputs || []} onSelectOutput={openOutput}
            close={() => go("outputs")} updated={refresh}
            onDirtyChange={updateEditorDirty} settingsVersion={settingsVersion} />
        </div>}
        {screen.page === "settings" && <SettingsView tab={screen.tab} discoveryTab={screen.discoveryTab}
          modelTab={screen.modelTab} preferenceTab={screen.preferenceTab} dataTab={screen.dataTab}
          modelApp={screen.modelApp} sourceId={screen.sourceId} settingsVersion={settingsVersion}
          onTabChange={openSettings} backHref={settingsBackId ? outputLocation(settingsBackId) : undefined}
          domains={domains} profileDomains={profile.domains} persona={profile} onChanged={() => { refresh(); setSettingsVersion((value) => value + 1); }}
          openProfile={openProfile}
          openTaste={() => { setTasteInitialTab("consolidation"); setTasteOpen(true); }} />}
        {route === "inbox" && <InboxView domains={domains} onChanged={refresh} navigate={(target, entry) => {
          if (entry.category === "pending_review_item") navigate(libraryLocation("materials", entry.target_id));
          else if (entry.category === "disputed_knowledge") openKnowledge(entry.target_id);
          else if (entry.category === "source_ready" || entry.category === "locked_source_failed") {
            navigate(settingsLocation("discovery", "sources", entry.target_id));
          } else go(target);
        }} />}
        {route === "search" && (
          <SearchChatView
            domains={domains}
            openOutput={openOutput}
            onChanged={refresh}
          />
        )}
        {screen.page === "help" && <HelpView section={screen.section} />}
      </WorkspaceShell>

      {screen.page === "reader" && (
        <TechnicalReadingWorkbench
          key={`${screen.targetType}:${screen.targetId}`}
          targetType={screen.targetType}
          targetId={screen.targetId}
          domains={domains}
          backLabel={window.history.length > 1 ? "返回" : "进入智库"}
          onSavedNote={refresh}
          onDeleted={() => { refresh(); navigate(libraryLocation("columns")); }}
          onOpenDoc={(t, id) => navigate(readerLocation(t, id))}
          onLaunchSynthesis={launchSynthesis}
          onClose={() => (window.history.length > 1 ? window.history.back() : navigate(libraryLocation("columns")))}
        />
      )}

      {updateInfo && (
        <UpdateNotice
          info={updateInfo}
          onSnooze={snoozeUpdate}
          onDismiss={dismissUpdate}
          onOpenAbout={() => openSettings("data", "about")}
        />
      )}

      {tasteOpen && (
        <TasteModelDrawer
          initialTab={tasteInitialTab}
          close={() => setTasteOpen(false)}
          openProfile={(suggestion) => {
            setTasteOpen(false);
            openProfile(suggestion);
          }}
          onAcknowledged={() => setUnseenSleepUpdate(null)}
          onUpdated={(rev) => {
            setTasteRevision(rev);
            refresh();
          }}
        />
      )}

      {importOpen && (
        <ImportModal
          domains={profile.domains.length ? profile.domains : domains}
          close={() => setImportOpen(false)}
          done={(i) => {
            setImportOpen(false);
            refresh();
            openItemId(i.id);
          }}
        />
      )}

      {createPreset && (
        <CreateOutputModal
          preset={createPreset}
          close={() => setCreatePreset(null)}
          created={(o) => {
            setCreatePreset(null);
            openOutput(o);
            refresh();
          }}
        />
      )}

      <ConfirmDialogHost />
    </div>
  );
}

function ImportModal({
  domains,
  close,
  done,
}: {
  domains: string[];
  close: () => void;
  done: (i: Item) => void;
}) {
  const [file, setFile] = useState<File | null>(null),
    [mode, setMode] = useState<"file" | "url">("file"),
    [url, setUrl] = useState(""),
    [title, setTitle] = useState(""),
    [isPrivate, setIsPrivate] = useState(true),
    [picking, setPicking] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (mode === "file") {
      if (!file) return;
      if (!/\.(md|txt|rst|adoc|pdf|docx|html?)$/i.test(file.name)) {
        setError("请选择网页、Markdown、TXT、RST、AsciiDoc、PDF 或 Word .docx 文件");
        return;
      }
      const binary = /\.(pdf|docx|html?)$/i.test(file.name);
      if (file.size > (binary ? 20 : 2) * 1024 * 1024) {
        setError(binary ? "网页、PDF 或 Word 文件超过 20 MiB" : "UTF-8 文本文件超过 2 MiB");
        return;
      }
    } else {
      try {
        if (new URL(url).protocol !== "https:") throw new Error();
      } catch {
        setError("请输入有效的 HTTPS 网页或文档地址");
        return;
      }
    }
    setError("");
    setPicking(true);
  };

  const doImport = async (topics: string[], domain: string) => {
    setBusy(true);
    setError("");
    try {
      let item: Item;
      if (mode === "file") {
        const form = new FormData();
        form.append("file", file!);
        form.append("title", title);
        form.append("domain", domain);
        form.append("visibility", isPrivate ? "local_only" : "public_source");
        form.append("topics", JSON.stringify(topics));
        item = (await api<{ item: Item }>("/library/import", { method: "POST", body: form })).item;
      } else {
        item = (await api<{ item: Item }>("/library/import-url", {
          method: "POST", body: JSON.stringify({ url, title, domain, topics }),
        })).item;
      }
      done(item);
    } catch (e) {
      setError(message(e));
      setPicking(false);
    } finally {
      setBusy(false);
    }
  };

  if (picking) {
    return (
      <KeepTopicsModal
        title={mode === "file" ? file?.name || title || "导入资料" : url}
        domains={domains}
        onClose={() => {
          if (!busy) setPicking(false);
        }}
        onConfirm={doImport}
      />
    );
  }

  return (
    <Modal
      title="导入资料"
      close={() => {
        if (!busy) close();
      }}
    >
      <form onSubmit={submit} className="workspace-form">
        <div className="workspace-inline" role="group" aria-label="资料来源方式">
          <button type="button" className={mode === "file" ? "workspace-primary" : "workspace-btn"} onClick={() => setMode("file")}>本地文件</button>
          <button type="button" className={mode === "url" ? "workspace-primary" : "workspace-btn"} onClick={() => setMode("url")}>网页或外部文档</button>
        </div>
        {mode === "file" ? (
          <>
            <label>
              选择文件
              <input type="file" accept=".md,.txt,.rst,.adoc,.pdf,.docx,.html,.htm" required
                onChange={(e) => setFile(e.target.files?.[0] || null)} />
            </label>
            <small>支持 Markdown、TXT、RST、AsciiDoc、网页 HTML、PDF 和 Word .docx。文本最大 2 MiB，其他文件最大 20 MiB。</small>
            <label className="workspace-inline" style={{ gap: 6 }}>
              <input
                type="checkbox"
                checked={isPrivate}
                onChange={(e) => setIsPrivate(e.target.checked)}
              />
              <span>私有资料（仅本机，不外发）；来自公开渠道的资料可取消勾选</span>
            </label>
          </>
        ) : (
          <>
            <label>
              HTTPS 网页或文档地址
              <input type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/article 或文件地址" />
            </label>
            <small>支持网页、Markdown、PDF 和 Word .docx；外部资料会保留原地址与原文件副本。</small>
          </>
        )}
        <label>
          标题（可选）
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={300}
          />
        </label>
        {error && (
          <p className="workspace-error" role="alert">
            {error}
          </p>
        )}
        <button className="workspace-primary" disabled={busy || (mode === "file" ? !file : !url.trim())}>
          {busy ? "正在导入…" : "下一步：选领域与专题"}
        </button>
      </form>
    </Modal>
  );
}
