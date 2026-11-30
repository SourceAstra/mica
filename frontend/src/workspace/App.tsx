import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  api,
  kinds,
  message,
} from "./api";
import type { Item, Output, Workspace } from "./api";
import { DiscoverView } from "./DiscoverView";
import { InboxView } from "./InboxView";
import { ItemDetailView } from "./ItemDetailView";
import { KnowledgeDetailView, LibraryView } from "./LibraryView";
import type { WorkspaceEntryState } from "./Onboarding";
import { SearchChatView } from "./SearchChatView";
import { SettingsView } from "./SettingsView";
import { StudioView } from "./StudioView";
import { StudioWorkbench } from "./StudioWorkbench";
import { TasteModelDrawer } from "./TasteModelDrawer";
import { TodayView } from "./TodayView";
import { Modal, WorkspaceDetail } from "./ui";
import { libraryLocation, outputLocation, readWorkspaceLocation, settingsLocation } from "./routes";
import type { DiscoverySettingsTab, SettingsTab, WorkspaceRoute } from "./routes";
import { WorkspaceShell } from "./WorkspaceShell";
import "./styles.css";
import "./v5.css";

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
    [tasteRevision, setTasteRevision] = useState<number | undefined>(undefined),
    [inboxCount, setInboxCount] = useState(0),
    [settingsBackId, setSettingsBackId] = useState<string | null>(null),
    [importOpen, setImportOpen] = useState(false),
    [output, setOutput] = useState<Output | null>(null),
    [outputError, setOutputError] = useState(""),
    [libraryColumn, setLibraryColumn] = useState(""),
    [settingsVersion, setSettingsVersion] = useState(0),
    [creating, setCreating] = useState<{ source: Item | null } | null>(null),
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
    ])
      .then(([data, ib]) => {
        if (!controller.signal.aborted) {
          setWorkspace(data);
          setInboxCount(ib.total);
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
  const openItem = (item: Item) => navigate(libraryLocation("materials", item.id));
  const openItemId = (id: string) => navigate(libraryLocation("materials", id));
  const openKnowledge = (id: string) => navigate(libraryLocation("knowledge", id));
  const openOutput = (item: Output) => {
    editorHint.current = item;
    navigate(outputLocation(item.id));
  };
  const openSettings = (tab: SettingsTab, subtab?: DiscoverySettingsTab) => {
    navigate(settingsLocation(tab, subtab));
  };
  const updateEditorDirty = useCallback((id: string, dirty: boolean) => {
    if (dirty) dirtyEditor.current = id;
    else if (dirtyEditor.current === id) dirtyEditor.current = null;
  }, []);

  useEffect(() => {
    window.scrollTo(0, 0);
  }, [screen]);

  const detailId = screen.page === "library" || screen.page === "outputs" ? screen.id : undefined;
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
        openSearch={() => {
          go("search");
          window.setTimeout(() => {
            document.querySelector<HTMLTextAreaElement>('[data-chat-input="true"]')?.focus();
          }, 40);
        }}
        openTaste={() => setTasteOpen(true)}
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
            openLibraryColumn={(dom) => {
              setLibraryColumn(dom);
              navigate(libraryLocation("columns"));
            }}
            go={go}
            refresh={refresh}
          />
        )}

        {screen.page === "library" && <>
          <div hidden={!!screen.id}>
            <LibraryView tab={screen.tab} onTabChange={(tab) => navigate(libraryLocation(tab))}
              domains={domains} initialDomain={libraryColumn} onDomainChange={setLibraryColumn}
              openItem={openItem} openItemId={openItemId} openOutput={openOutput}
              openKnowledge={openKnowledge} importFile={() => setImportOpen(true)}
              refreshKey={refreshKey} onChanged={refresh} />
          </div>
          {screen.tab === "materials" && screen.id && <ItemDetailView key={screen.id} itemId={screen.id}
            domains={domains}
            updated={refresh} create={(source) => setCreating({ source })}
            onDeleted={() => { refresh(); navigate(libraryLocation("columns")); }}
            openItemId={openItemId} openKnowledge={openKnowledge} openOutput={openOutput}
            published={(id) => { refresh(); openKnowledge(id); }} />}
          {screen.tab === "knowledge" && screen.id && <KnowledgeDetailView key={screen.id} pageId={screen.id}
            domains={domains}
            onDeleted={() => { refresh(); navigate(libraryLocation("columns")); }}
            onChanged={refresh} openOutput={openOutput} openItemId={openItemId} openKnowledge={openKnowledge} />}
        </>}

        {route === "discover" && (
          <DiscoverView
            domains={domains}
            items={workspace?.items || []}
            refreshKey={refreshKey + settingsVersion}
            openItem={openItem}
            openOutput={openOutput}
            openKnowledge={openKnowledge}
            openSettings={(section) => openSettings("discovery", section)}
            onChanged={refresh}
          />
        )}

        {screen.page === "outputs" && <div hidden={!!screen.id}>
          <StudioView
            domains={domains}
            refreshKey={refreshKey}
            openOutput={openOutput}
            openCreate={() => setCreating({ source: null })}
            openLibraryColumn={(dom) => {
              setLibraryColumn(dom);
              navigate(libraryLocation("columns"));
            }}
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
            openSettings={() => openSettings("models")} openPrompts={() => openSettings("prompts")}
            onDirtyChange={updateEditorDirty} settingsVersion={settingsVersion} />
        </div>}
        {screen.page === "settings" && <SettingsView tab={screen.tab} discoveryTab={screen.discoveryTab}
          onTabChange={openSettings} backHref={settingsBackId ? outputLocation(settingsBackId) : undefined}
          domains={domains} onChanged={() => { refresh(); setSettingsVersion((value) => value + 1); }} />}
        {route === "inbox" && <InboxView navigate={(target, entry) => {
          if (entry.category === "pending_review_item") navigate(libraryLocation("materials", entry.target_id));
          else if (entry.category === "disputed_knowledge") openKnowledge(entry.target_id);
          else go(target);
        }} />}
        {route === "search" && (
          <SearchChatView
            domains={domains}
            openItemId={openItemId}
            openKnowledge={openKnowledge}
            openOutput={openOutput}
            onChanged={refresh}
          />
        )}
      </WorkspaceShell>

      {tasteOpen && (
        <TasteModelDrawer
          close={() => setTasteOpen(false)}
          onUpdated={(rev) => {
            setTasteRevision(rev);
            refresh();
          }}
        />
      )}

      {importOpen && (
        <ImportModal
          initialDomain={domain || profile.domains[0]}
          close={() => setImportOpen(false)}
          done={(i) => {
            setImportOpen(false);
            refresh();
            openItem(i);
          }}
        />
      )}

      {creating && (
        <CreateModal
          items={workspace?.items || []}
          initialSource={creating.source}
          defaultKind={profile.output_kind}
          close={() => setCreating(null)}
          done={(o) => {
            setCreating(null);
            openOutput(o);
            refresh();
          }}
        />
      )}

    </div>
  );
}

function ImportModal({
  initialDomain,
  close,
  done,
}: {
  initialDomain: string;
  close: () => void;
  done: (i: Item) => void;
}) {
  const [file, setFile] = useState<File | null>(null),
    [title, setTitle] = useState(""),
    [domain, setDomain] = useState(initialDomain),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!file) return;
    if (!/\.(md|txt|rst|adoc|pdf)$/i.test(file.name)) {
      setError("请选择 .md、.txt、.rst、.adoc 或 .pdf 文件");
      return;
    }
    const isPDF = /\.pdf$/i.test(file.name);
    const maxBytes = (isPDF ? 20 : 2) * 1024 * 1024;
    if (file.size > maxBytes) {
      setError(isPDF ? "PDF 文件超过 20 MiB" : "UTF-8 文本文件超过 2 MiB");
      return;
    }
    setBusy(true);
    setError("");
    const form = new FormData();
    form.append("file", file);
    form.append("title", title);
    form.append("domain", domain);
    try {
      done(
        (
          await api<{ item: Item }>("/library/import", {
            method: "POST",
            body: form,
          })
        ).item,
      );
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title="导入本地资料"
      close={() => {
        if (!busy) close();
      }}
    >
      <form onSubmit={submit} className="workspace-form">
        <label>
          原文件
          <input
            type="file"
            accept=".md,.txt,.rst,.adoc,.pdf"
            required
            onChange={(e) => setFile(e.target.files?.[0] || null)}
          />
        </label>
        <small>UTF-8 文本最大 2 MiB · PDF 最大 20 MiB · 仅本地保存</small>
        <label>
          标题（可选）
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={300}
          />
        </label>
        <label>
          领域（可选）
          <input
            value={domain}
            onChange={(e) => setDomain(e.target.value)}
            maxLength={100}
          />
        </label>
        {error && (
          <p className="workspace-error" role="alert">
            {error}
          </p>
        )}
        <button className="workspace-primary" disabled={busy || !file}>
          {busy ? "正在导入…" : "导入资料"}
        </button>
      </form>
    </Modal>
  );
}

function CreateModal({
  items,
  initialSource,
  defaultKind,
  close,
  done,
}: {
  items: Item[];
  initialSource: Item | null;
  defaultKind: Output["kind"];
  close: () => void;
  done: (o: Output) => void;
}) {
  const [kind, setKind] = useState<Output["kind"]>(defaultKind),
    [title, setTitle] = useState(""),
    [source, setSource] = useState(initialSource?.id || ""),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [requestId] = useState(() => crypto.randomUUID());
  const sources =
    initialSource && !items.some((item) => item.id === initialSource.id)
      ? [initialSource, ...items]
      : items;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      done(
        (
          await api<{ output: Output; body: string }>("/outputs", {
            method: "POST",
            body: JSON.stringify({
              kind,
              title,
              source_id: source || undefined,
              request_id: requestId,
            }),
          })
        ).output,
      );
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title="新建工作产物"
      close={() => {
        if (!busy) close();
      }}
    >
      <form className="workspace-form" onSubmit={submit}>
        <label>
          形式
          <select
            value={kind}
            disabled={busy}
            onChange={(e) => setKind(e.target.value as Output["kind"])}
          >
            {Object.entries(kinds).map(([id, label]) => (
              <option key={id} value={id}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label>
          标题
          <input
            placeholder="留空时按输出语言生成默认标题"
            maxLength={300}
            readOnly={busy}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>
        <label>
          关联资料
          <select
            value={source}
            disabled={busy}
            onChange={(e) => setSource(e.target.value)}
          >
            <option value="">暂不关联</option>
            {sources.map((i) => (
              <option key={i.id} value={i.id}>
                {i.title}
              </option>
            ))}
          </select>
        </label>
        <small>创建可编辑的本地文稿，由你撰写与核对。</small>
        {error && (
          <p className="workspace-error" role="alert">
            {error}
          </p>
        )}
        <button className="workspace-primary" disabled={busy || !title.trim()}>
          {busy ? "正在创建…" : "创建并编辑"}
        </button>
      </form>
    </Modal>
  );
}
