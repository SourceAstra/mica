import { useMemo, useState } from "react";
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
  const initialTopics = useMemo(() => {
    const out: string[] = [];
    for (const raw of currentTopics) {
      const t = raw.trim();
      if (t && !out.includes(t)) out.push(t);
    }
    return out;
  }, [currentTopics]);

  const [selected, setSelected] = useState<string[]>(initialTopics);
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
    setSelected((prev) => {
      if (prev.includes(topic)) {
        if (prev.length <= 1) {
          setError("请至少保留一个专题标签。");
          return prev;
        }
        return prev.filter((x) => x !== topic);
      }
      if (prev.length >= 12) {
        setError("单篇文章最多标注 12 个专题。");
        return prev;
      }
      return [...prev, topic];
    });
  };

  const makePrimary = (topic: string) => {
    setSelected((prev) => [topic, ...prev.filter((x) => x !== topic)]);
  };

  const addCustomTopic = () => {
    const t = newTopic.trim().slice(0, 80);
    if (!t) return;
    setError("");
    setSelected((prev) => {
      if (prev.includes(t)) return prev;
      if (prev.length >= 12) {
        setError("单篇文章最多标注 12 个专题。");
        return prev;
      }
      return [...prev, t];
    });
    setNewTopic("");
  };

  const handleSave = async () => {
    if (!selected.length || saving) return;
    setSaving(true);
    setError("");
    try {
      const endpoint =
        targetType === "knowledge_page"
          ? `/knowledge/${encodeURIComponent(targetId)}/topics`
          : `/library/${encodeURIComponent(targetId)}/topics`;
      await api(endpoint, {
        method: "PUT",
        body: JSON.stringify({ topics: selected }),
      });
      onSaved(selected);
    } catch (e) {
      setError(message(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal title="管理文章所属专题" close={() => !saving && onClose()}>
      <div className="v5-topic-picker">
        <p className="workspace-note" style={{ margin: 0 }}>
          文章：<strong>{title}</strong>
          <br />
          一篇文章可同时属于多个专业专题；首位为<strong>主专题</strong>，保存后将在所有关联专栏同步显示与推荐。
        </p>

        {error && (
          <div className="workspace-error" role="alert">
            {error}
          </div>
        )}

        <div>
          <div className="v5-topic-seclabel">已标注专题（{selected.length}）</div>
          <div className="v5-topic-selected">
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
                    title="设为主专题"
                    onClick={() => makePrimary(topic)}
                  >
                    <Star size={11} aria-hidden="true" /> 设为主
                  </button>
                )}
                <span>{topic}</span>
                {selected.length > 1 && (
                  <button
                    type="button"
                    className="v5-topic-remove"
                    aria-label={`移除专题 ${topic}`}
                    onClick={() => toggleTopic(topic)}
                  >
                    <X size={12} aria-hidden="true" />
                  </button>
                )}
              </span>
            ))}
          </div>
        </div>

        <div>
          <div className="v5-topic-headrow">
            <span className="v5-topic-seclabel">点选已有专题</span>
            <label className="v5-colwb-search" style={{ width: 200, height: 30 }}>
              <Search size={12} aria-hidden="true" />
              <input
                aria-label="筛选专题"
                placeholder="筛选专题…"
                value={filterQuery}
                onChange={(e) => setFilterQuery(e.target.value)}
              />
            </label>
          </div>
          <div className="v5-topic-options">
            {coreDomains.map((dom) => {
              const active = selected.includes(dom);
              return (
                <button
                  key={dom}
                  type="button"
                  className={`v5-chip${active ? " active" : ""}`}
                  onClick={() => toggleTopic(dom)}
                >
                  {active && <Check size={11} aria-hidden="true" style={{ marginRight: 3 }} />}
                  {dom}
                </button>
              );
            })}
            {!coreDomains.length && (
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
            placeholder="输入新专题名称后点击添加…"
            value={newTopic}
            onChange={(e) => setNewTopic(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                addCustomTopic();
              }
            }}
          />
          <button type="button" className="v5-btn" onClick={addCustomTopic}>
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
            {saving ? "保存中…" : `保存专题标注 (${selected.length})`}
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
