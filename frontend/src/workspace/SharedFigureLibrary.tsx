import { useCallback, useEffect, useRef, useState } from "react";
import { CheckSquare, FolderPlus, ImagePlus, Pencil, Square, Trash2, X } from "lucide-react";
import { api, message } from "./api";
import { Modal } from "./ui";
import type { FigureGroup, SharedFigure } from "./types";

/**
 * 公共图库：按分组管理的共享配图。绝大多数配图仍是文章专属的（留在「本篇配图」），
 * 这里只放跨文章复用的通用图示；支持组增删改名、图片多选删除、插入当前文章。
 */
export function SharedFigureLibrary({
  onInsert,
  onNotice,
}: {
  /** 把图片 Markdown 插入当前文章光标处 */
  onInsert: (md: string) => void;
  onNotice?: (text: string) => void;
}) {
  const [groups, setGroups] = useState<FigureGroup[]>([]);
  const [activeGroupId, setActiveGroupId] = useState<string>("");
  const [figures, setFigures] = useState<SharedFigure[]>([]);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  // 多选态
  const [selection, setSelection] = useState<Set<string>>(new Set());
  const [selectMode, setSelectMode] = useState(false);
  // 分组操作弹窗
  const [groupModal, setGroupModal] = useState<{ mode: "create" | "rename"; id?: string; name: string } | null>(null);
  const [deleteGroupTarget, setDeleteGroupTarget] = useState<FigureGroup | null>(null);
  const uploadRef = useRef<HTMLInputElement | null>(null);

  const loadGroups = useCallback(async () => {
    const res = await api<{ groups: FigureGroup[] }>("/figures/groups");
    setGroups(res.groups || []);
    return res.groups || [];
  }, []);

  const loadFigures = useCallback(async (groupId: string) => {
    setLoading(true);
    setError("");
    try {
      const res = await api<{ figures: SharedFigure[] }>(
        groupId ? `/figures/shared?group_id=${encodeURIComponent(groupId)}` : "/figures/shared",
      );
      setFigures(res.figures || []);
    } catch (e) {
      setError(message(e));
    } finally {
      setLoading(false);
    }
  }, []);

  // 初始加载：拉分组，默认选中第一个
  useEffect(() => {
    void loadGroups().then((gs) => {
      if (gs.length && !activeGroupId) setActiveGroupId(gs[0].id);
    }).catch((e) => setError(message(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 切组或分组变化后刷新图片
  useEffect(() => {
    if (activeGroupId) void loadFigures(activeGroupId);
    else setFigures([]);
    setSelection(new Set());
    setSelectMode(false);
  }, [activeGroupId, loadFigures]);

  const activeGroup = groups.find((g) => g.id === activeGroupId) || null;

  const refreshGroups = async () => {
    const gs = await loadGroups();
    if (!gs.some((g) => g.id === activeGroupId)) {
      setActiveGroupId(gs[0]?.id || "");
    }
  };

  const submitGroupModal = async () => {
    if (!groupModal || busy) return;
    const name = groupModal.name.trim();
    if (!name) return;
    setBusy(true);
    setError("");
    try {
      if (groupModal.mode === "create") {
        const res = await api<{ group: FigureGroup }>("/figures/groups", {
          method: "POST",
          body: JSON.stringify({ name }),
        });
        await loadGroups();
        setActiveGroupId(res.group.id);
      } else if (groupModal.id) {
        await api(`/figures/groups/${encodeURIComponent(groupModal.id)}`, {
          method: "PATCH",
          body: JSON.stringify({ name }),
        });
        await refreshGroups();
        if (activeGroupId) await loadFigures(activeGroupId);
      }
      setGroupModal(null);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const confirmDeleteGroup = async () => {
    if (!deleteGroupTarget || busy) return;
    setBusy(true);
    setError("");
    try {
      await api(`/figures/groups/${encodeURIComponent(deleteGroupTarget.id)}`, { method: "DELETE" });
      setDeleteGroupTarget(null);
      await refreshGroups();
      onNotice?.(`已删除分组「${deleteGroupTarget.name}」`);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const uploadFiles = async (files: File[]) => {
    if (!activeGroupId || !files.length) return;
    setBusy(true);
    setError("");
    try {
      for (const f of files) {
        const fd = new FormData();
        fd.append("file", f);
        await api(`/figures/shared/${encodeURIComponent(activeGroupId)}/upload`, { method: "POST", body: fd });
      }
      await loadFigures(activeGroupId);
      await refreshGroups();
      onNotice?.(`已上传 ${files.length} 张到「${activeGroup?.name || "公共图库"}」`);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const deleteSelected = async () => {
    if (!activeGroupId || selection.size === 0 || busy) return;
    if (!window.confirm(`永久删除所选 ${selection.size} 张公共配图？引用这些图片的草稿将无法显示它们。`)) return;
    setBusy(true);
    setError("");
    try {
      const res = await api<{ deleted: string[] }>("/figures/shared/delete", {
        method: "POST",
        body: JSON.stringify({ group_id: activeGroupId, names: Array.from(selection) }),
      });
      setFigures((prev) => prev.filter((f) => !res.deleted.includes(f.name)));
      setSelection(new Set());
      setSelectMode(false);
      await refreshGroups();
      onNotice?.(`已删除 ${res.deleted.length} 张配图`);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const toggleSelect = (name: string) => {
    setSelection((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  };

  return (
    <div className="studio-sharedfigs">
      {/* 分组栏 */}
      <div className="studio-sharedfig-groups" role="tablist" aria-label="公共图库分组">
        {groups.length === 0 && !loading ? (
          <span className="workspace-note" style={{ fontSize: 11 }}>还没有分组</span>
        ) : (
          groups.map((g) => (
            <button
              key={g.id}
              type="button"
              role="tab"
              aria-selected={g.id === activeGroupId}
              className={`studio-sharedfig-group${g.id === activeGroupId ? " active" : ""}`}
              onClick={() => setActiveGroupId(g.id)}
              title={g.name}
            >
              <span className="studio-sharedfig-groupname">{g.name}</span>
              <small className="v5-tabular">{g.count}</small>
            </button>
          ))
        )}
        <button
          type="button"
          className="workspace-btn studio-sharedfig-groupadd"
          aria-label="新建分组"
          title="新建分组"
          disabled={busy}
          onClick={() => setGroupModal({ mode: "create", name: "" })}
        >
          <FolderPlus size={13} />
        </button>
      </div>

      {/* 工具栏 */}
      <div className="workspace-toolbar studio-sharedfig-toolbar">
        {activeGroup ? (
          <>
            <button
              type="button"
              className="workspace-btn"
              disabled={busy}
              title="重命名分组"
              onClick={() => setGroupModal({ mode: "rename", id: activeGroup.id, name: activeGroup.name })}
            >
              <Pencil size={12} /> 改名
            </button>
            <button
              type="button"
              className="workspace-btn"
              disabled={busy}
              title="删除分组（连同其中全部配图）"
              onClick={() => setDeleteGroupTarget(activeGroup)}
            >
              <Trash2 size={12} /> 删组
            </button>
            {selectMode ? (
              <button
                type="button"
                className="workspace-btn"
                disabled={busy || figures.length === 0}
                onClick={() => {
                  setSelection(selection.size === figures.length ? new Set() : new Set(figures.map((f) => f.name)));
                }}
              >
                <CheckSquare size={12} /> {selection.size === figures.length && figures.length > 0 ? "全不选" : "全选"}
              </button>
            ) : null}
            <button
              type="button"
              className={`workspace-btn${selectMode ? " soft" : ""}`}
              aria-pressed={selectMode}
              disabled={busy || figures.length === 0}
              onClick={() => {
                setSelectMode((v) => !v);
                setSelection(new Set());
              }}
            >
              <Square size={12} /> {selectMode ? "退出多选" : "多选"}
            </button>
            {selectMode && selection.size > 0 && (
              <button type="button" className="workspace-btn danger" disabled={busy} onClick={() => void deleteSelected()}>
                <Trash2 size={12} /> 删除所选 ({selection.size})
              </button>
            )}
            <span className="workspace-fill" />
            <button
              type="button"
              className="workspace-primary"
              disabled={busy}
              onClick={() => uploadRef.current?.click()}
            >
              <ImagePlus size={12} /> 上传到此组
            </button>
          </>
        ) : (
          <small className="workspace-fill workspace-note">先新建一个分组，再把可跨文章复用的配图放进来。</small>
        )}
      </div>

      {/* 缩略图网格 */}
      <div className="studio-sharedfig-grid">
        {!activeGroup ? null : loading ? (
          <p className="workspace-note" style={{ margin: 8 }}>正在读取…</p>
        ) : figures.length === 0 ? (
          <p className="workspace-note" style={{ margin: 8 }}>
            此分组暂无配图。点击「上传到此组」添加；这些图可在任何文章里插入使用。
          </p>
        ) : (
          figures.map((fig) => {
            const selected = selection.has(fig.name);
            return (
              <div
                key={fig.name}
                className={`studio-figthumb studio-sharedfig-thumb${selected ? " selected" : ""}${selectMode ? " selecting" : ""}`}
                draggable={!selectMode}
                onDragStart={(e) => {
                  e.dataTransfer.setData("application/x-mica-figure", `![${fig.name}](${fig.path})`);
                }}
                onClick={() => {
                  if (selectMode) toggleSelect(fig.name);
                  else onInsert(`\n![${fig.name}](${fig.path})\n`);
                }}
                title={selectMode ? (selected ? "取消选择" : "选中") : `点击插入到光标处，或拖拽到正文段落间 ${fig.name}`}
              >
                <img src={fig.path} alt={fig.name} loading="lazy" draggable={false} />
                <span>{fig.name}</span>
                {selected && (
                  <span className="studio-sharedfig-check" aria-hidden="true">
                    <CheckSquare size={14} />
                  </span>
                )}
              </div>
            );
          })
        )}
      </div>

      {error && <p className="workspace-error" role="alert" style={{ margin: 4 }}>{error}</p>}

      <input
        ref={uploadRef}
        type="file"
        accept="image/png,image/jpeg,image/webp,image/svg+xml,image/gif"
        multiple
        hidden
        onChange={async (e) => {
          const files = Array.from(e.target.files || []);
          e.target.value = "";
          await uploadFiles(files);
        }}
      />

      {/* 新建 / 改名弹窗 */}
      {groupModal && (
        <Modal
          title={groupModal.mode === "create" ? "新建配图分组" : "重命名配图分组"}
          close={() => !busy && setGroupModal(null)}
        >
          <form
            className="workspace-form"
            onSubmit={(e) => {
              e.preventDefault();
              void submitGroupModal();
            }}
          >
            <label>
              分组名称
              <input
                autoFocus
                value={groupModal.name}
                maxLength={60}
                placeholder="例如：架构示意图 / 通用图标 / 流程模板"
                onChange={(e) => setGroupModal({ ...groupModal, name: e.target.value })}
              />
            </label>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button type="submit" className="workspace-primary" disabled={busy || !groupModal.name.trim()}>
                {busy ? "保存中…" : groupModal.mode === "create" ? "创建" : "保存"}
              </button>
              <button type="button" className="workspace-btn" disabled={busy} onClick={() => setGroupModal(null)}>
                <X size={13} /> 取消
              </button>
            </div>
          </form>
        </Modal>
      )}

      {/* 删组确认 */}
      {deleteGroupTarget && (
        <Modal title="删除配图分组" close={() => !busy && setDeleteGroupTarget(null)}>
          <div className="workspace-form">
            <p className="workspace-description" style={{ margin: 0 }}>
              将永久删除分组「<strong>{deleteGroupTarget.name}</strong>」及其中的{' '}
              <strong>{deleteGroupTarget.count}</strong> 张配图。已在文章里引用过这些图的地方，图片将无法显示。此操作不可恢复。
            </p>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button type="button" className="workspace-btn danger" disabled={busy} onClick={() => void confirmDeleteGroup()}>
                <Trash2 size={13} /> 确认删除
              </button>
              <button type="button" className="workspace-btn" disabled={busy} onClick={() => setDeleteGroupTarget(null)}>
                取消
              </button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}
