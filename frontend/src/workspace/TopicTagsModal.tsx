import { useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { Check, Plus, Search, Star, X } from "lucide-react";
import { api, message } from "./api";
import { Modal } from "./ui";

export function TopicTagsModal({
  title,
  targetType,
  targetId,
  currentTopics,
  availableDomains,
  onClose,
  onSaved,
}: {
  title: string;
  targetType: "item" | "knowledge_page";
  targetId: string;
  currentTopics: string[];
  availableDomains: string[];
  onClose: () => void;
  onSaved: (topics: string[]) => void;
}) {
  const save = async (topics: string[]) => {
    const endpoint =
      targetType === "knowledge_page"
        ? `/knowledge/${encodeURIComponent(targetId)}/topics`
        : `/library/${encodeURIComponent(targetId)}/topics`;
    await api(endpoint, { method: "PUT", body: JSON.stringify({ topics }) });
    onSaved(topics);
  };
  return (
    <TopicSelectionModal
      title={title}
      dialogTitle="管理文章所属专题"
      saveLabel="保存专题"
      currentTopics={currentTopics}
      availableDomains={availableDomains}
      onClose={onClose}
      onConfirm={save}
    />
  );
}

export function KeepTopicsModal({
  title,
  suggestedTopic,
  onClose,
  onConfirm,
}: {
  title: string;
  suggestedTopic?: string;
  onClose: () => void;
  onConfirm: (topics: string[]) => Promise<void>;
}) {
  const [topics, setTopics] = useState<string[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void api<{ topics: string[] }>("/library/topics", { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) setTopics(result.topics);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      });
    return () => controller.abort();
  }, [attempt]);

  const suggestions = suggestedTopic && topics?.includes(suggestedTopic)
    ? [suggestedTopic, ...topics.filter((topic) => topic !== suggestedTopic)]
    : topics ?? [];
  const catalogStatus = error ? (
    <div className="v5-topic-catalog-status" role="alert">
      <span>{error}</span>
      <button type="button" className="v5-link" onClick={() => {
        setError("");
        setAttempt((value) => value + 1);
      }}>重新读取</button>
    </div>
  ) : topics === null ? (
    <span className="workspace-note" role="status">正在读取智库专题…</span>
  ) : null;

  return createPortal(
    <TopicSelectionModal
      title={title}
      dialogTitle="收入智库"
      saveLabel="确认入库"
      currentTopics={[]}
      availableDomains={suggestions}
      catalogStatus={catalogStatus}
      onClose={onClose}
      onConfirm={onConfirm}
    />,
    document.querySelector(".workspace-app") || document.body,
  );
}

function TopicSelectionModal({
  title,
  dialogTitle,
  saveLabel,
  currentTopics,
  availableDomains,
  catalogStatus,
  onClose,
  onConfirm,
}: {
  title: string;
  dialogTitle: string;
  saveLabel: string;
  currentTopics: string[];
  availableDomains: string[];
  catalogStatus?: ReactNode;
  onClose: () => void;
  onConfirm: (topics: string[]) => Promise<void>;
}) {
  const [selected, setSelected] = useState(() => [...new Set(currentTopics.map((topic) => topic.trim()).filter(Boolean))]);
  const [filterQuery, setFilterQuery] = useState("");
  const [newTopic, setNewTopic] = useState("");
  const [showArchive, setShowArchive] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  const mergedDomains = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const raw of [...selected, ...availableDomains]) {
      const t = (raw || "").trim();
      if (!t || t === "未分类" || seen.has(t)) continue;
      seen.add(t);
      out.push(t);
    }
    return out;
  }, [selected, availableDomains]);

  const q = filterQuery.trim().toLowerCase();
  const coreDomains = useMemo(
    () =>
      mergedDomains.filter(
        (d) =>
          !d.startsWith("旧版") &&
          d !== "历史情报" &&
          (!q || d.toLowerCase().includes(q)),
      ),
    [mergedDomains, q],
  );
  const archiveDomains = useMemo(
    () =>
      mergedDomains.filter(
        (d) =>
          (d.startsWith("旧版") || d === "历史情报") &&
          (!q || d.toLowerCase().includes(q)),
      ),
    [mergedDomains, q],
  );

  const toggleTopic = (topic: string) => {
    setError("");
    if (selected.includes(topic)) {
      setSelected(selected.filter((value) => value !== topic));
    } else if (selected.length >= 12) {
      setError("单篇文章最多标注 12 个专题。");
    } else {
      setSelected([...selected, topic]);
    }
  };

  const makePrimary = (topic: string) => {
    setSelected((prev) => [topic, ...prev.filter((x) => x !== topic)]);
  };

  const addCustomTopic = () => {
    const t = newTopic.trim().slice(0, 80);
    if (!t) return;
    if (t === "未分类") {
      setError("请输入具体的专题名称。");
      return;
    }
    setError("");
    if (!selected.includes(t)) {
      if (selected.length >= 12) {
        setError("单篇文章最多标注 12 个专题。");
        return;
      }
      setSelected([...selected, t]);
    }
    setNewTopic("");
  };

  const handleSave = async () => {
    if (!selected.length || saving) return;
    setSaving(true);
    setError("");
    try {
      await onConfirm(selected);
    } catch (e) {
      setError(message(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal title={dialogTitle} className="v5-topic-dialog" close={() => !saving && onClose()}>
      <div className="v5-topic-picker">
        <p className="v5-topic-title">{title}</p>
        <p className="workspace-note">选一个或多个专题。资料会显示在每个已选专栏，排在首位的是主专题。</p>

        {error && (
          <div className="workspace-error" role="alert">
            {error}
          </div>
        )}

        <div>
          <div className="v5-topic-seclabel">已标注专题（{selected.length}）</div>
          <div className="v5-topic-selected">
            {!selected.length && <span className="workspace-note">请选择至少一个专题</span>}
            {selected.map((topic, idx) => (
              <span
                key={topic}
                className={`v5-topic-tag${idx === 0 ? " primary" : ""}`}
              >
                {idx === 0 ? (
                  <span className="v5-topic-primary-badge">主专题</span>
                ) : (
                  <button
                    type="button"
                    className="v5-topic-star"
                    disabled={saving}
                    title="设为主专题"
                    onClick={() => makePrimary(topic)}
                  >
                    <Star size={11} aria-hidden="true" /> 设为主
                  </button>
                )}
                <span>{topic}</span>
                <button
                    type="button"
                    className="v5-topic-remove"
                    disabled={saving}
                    aria-label={`移除专题 ${topic}`}
                    onClick={() => toggleTopic(topic)}
                  >
                    <X size={12} aria-hidden="true" />
                </button>
              </span>
            ))}
          </div>
        </div>

        <div>
          <div className="v5-topic-headrow">
            <span className="v5-topic-seclabel">点选已有专题</span>
            <label className="v5-colwb-search v5-topic-filter">
              <Search size={12} aria-hidden="true" />
              <input
                aria-label="筛选专题"
                placeholder="筛选专题…"
                value={filterQuery}
                onChange={(e) => setFilterQuery(e.target.value)}
              />
            </label>
          </div>
          {catalogStatus}
          <div className="v5-topic-options">
            {coreDomains.map((dom) => {
              const active = selected.includes(dom);
              return (
                <button
                  key={dom}
                  type="button"
                  className={`v5-chip${active ? " active" : ""}`}
                  aria-pressed={active}
                  disabled={saving}
                  onClick={() => toggleTopic(dom)}
                >
                  {active && <Check size={11} aria-hidden="true" style={{ marginRight: 3 }} />}
                  {dom}
                </button>
              );
            })}
            {!coreDomains.length && !catalogStatus && (
              <span className="workspace-note" style={{ fontSize: 12.5 }}>
                暂无匹配的核心专题
              </span>
            )}
          </div>

          {archiveDomains.length > 0 && (
            <div style={{ marginTop: 8 }}>
              <button
                type="button"
                className="v5-link"
                onClick={() => setShowArchive((v) => !v)}
              >
                {showArchive ? "收起归档专题" : `展开归档专题（${archiveDomains.length}）`}
              </button>
              {showArchive && (
                <div className="v5-topic-options" style={{ marginTop: 6 }}>
                  {archiveDomains.map((dom) => {
                    const active = selected.includes(dom);
                    return (
                      <button
                        key={dom}
                        type="button"
                        className={`v5-chip${active ? " active" : ""}`}
                        aria-pressed={active}
                        disabled={saving}
                        onClick={() => toggleTopic(dom)}
                      >
                        {active && <Check size={11} aria-hidden="true" style={{ marginRight: 3 }} />}
                        {dom}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>

        <div className="v5-topic-addrow">
          <input
            aria-label="新建专题标签"
            placeholder="输入新专题名称"
            disabled={saving}
            value={newTopic}
            onChange={(e) => setNewTopic(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                addCustomTopic();
              }
            }}
          />
          <button type="button" className="v5-btn" onClick={addCustomTopic} disabled={saving || !newTopic.trim()}>
            <Plus size={13} aria-hidden="true" /> 添加专题
          </button>
        </div>

        <div className="workspace-actions" style={{ marginBottom: 0 }}>
          <button
            type="button"
            className="workspace-primary"
            disabled={saving || !selected.length}
            onClick={() => void handleSave()}
          >
            {saving ? "保存中…" : saveLabel}
          </button>
          <button
            type="button"
            className="workspace-btn"
            disabled={saving}
            onClick={onClose}
          >
            取消
          </button>
        </div>
      </div>
    </Modal>
  );
}
