import { useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import { Check, Plus, Search, Star, X } from "lucide-react";
import { api, message } from "./api";
import { Modal } from "./ui";

export type LibraryTopicOption = { topic: string; domain: string };

export function TopicTagsModal({
  title,
  targetType,
  targetId,
  currentTopics,
  domains,
  onClose,
  onSaved,
}: {
  title: string;
  targetType: "item" | "knowledge_page";
  targetId: string;
  currentTopics: string[];
  domains: string[];
  onClose: () => void;
  onSaved: (topics: string[]) => void;
}) {
  const [topics, setTopics] = useState<LibraryTopicOption[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void api<{ topics: LibraryTopicOption[] }>("/library/topics", { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) setTopics(result.topics);
      })
      .catch((e) => {
        if (!controller.signal.aborted) {
          setLoadError(message(e));
          setTopics([]);
        }
      });
    return () => controller.abort();
  }, [attempt]);
  const save = async (topics: string[], domain: string) => {
    const endpoint =
      targetType === "knowledge_page"
        ? `/knowledge/${encodeURIComponent(targetId)}/topics`
        : `/library/${encodeURIComponent(targetId)}/topics`;
    await api(endpoint, { method: "PUT", body: JSON.stringify({ topics, domain }) });
    onSaved(topics);
  };
  return (
    <TopicSelectionModal
      title={title}
      dialogTitle="管理文章所属专题"
      saveLabel="保存专题"
      currentTopics={currentTopics}
      availableTopics={topics ?? []}
      domains={domains}
      suggestedDomain={
        currentTopics[0]
          ? (topics ?? []).find((t) => t.topic === currentTopics[0])?.domain
          : undefined
      }
      catalogStatus={loadError ? (
        <div className="v5-topic-catalog-status" role="alert">
          <span>{loadError}</span>
          <button type="button" className="v5-link" onClick={() => {
            setLoadError("");
            setTopics(null);
            setAttempt((v) => v + 1);
          }}>重新读取</button>
        </div>
      ) : undefined}
      onClose={onClose}
      onConfirm={save}
    />
  );
}

export function KeepTopicsModal({
  title,
  suggestedDomain,
  domains,
  onClose,
  onConfirm,
}: {
  title: string;
  suggestedDomain?: string;
  domains?: string[];
  onClose: () => void;
  onConfirm: (topics: string[], domain: string) => Promise<void>;
}) {
  const [topics, setTopics] = useState<LibraryTopicOption[] | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void api<{ topics: LibraryTopicOption[] }>("/library/topics", { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) setTopics(result.topics);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      });
    return () => controller.abort();
  }, [attempt]);

  const domainChoices = useMemo(
    () => (domains?.length ? domains : [...new Set((topics ?? []).map((t) => t.domain))]),
    [domains, topics],
  );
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
      availableTopics={topics ?? []}
      domains={domainChoices}
      suggestedDomain={suggestedDomain}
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
  availableTopics,
  domains,
  suggestedDomain,
  catalogStatus,
  onClose,
  onConfirm,
}: {
  title: string;
  dialogTitle: string;
  saveLabel: string;
  currentTopics: string[];
  availableTopics: LibraryTopicOption[];
  domains: string[];
  suggestedDomain?: string;
  catalogStatus?: ReactNode;
  onClose: () => void;
  onConfirm: (topics: string[], domain: string) => Promise<void>;
}) {
  const [selected, setSelected] = useState(() => [...new Set(currentTopics.map((topic) => topic.trim()).filter(Boolean))]);
  const [filterQuery, setFilterQuery] = useState("");
  const [newTopic, setNewTopic] = useState("");
  const [showArchive, setShowArchive] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  // 领域决定列出哪些专题；建议领域不在画像里（如手机投喂）时落回第一个画像领域。
  const [activeDomain, setActiveDomain] = useState(() => {
    const choices = domains.length ? domains : [suggestedDomain || ""];
    return suggestedDomain && choices.includes(suggestedDomain) ? suggestedDomain : choices[0] || "";
  });

  const q = filterQuery.trim().toLowerCase();
  const byDomain = useMemo(() => {
    const seen = new Set(selected);
    return availableTopics.filter(
      (t) =>
        t.domain === activeDomain &&
        !seen.has(t.topic) &&
        (!q || t.topic.toLowerCase().includes(q)),
    );
  }, [availableTopics, activeDomain, q, selected]);
  const archiveTopics = useMemo(
    () => byDomain.filter((t) => t.topic.startsWith("旧版") || t.topic === "历史情报"),
    [byDomain],
  );
  const coreTopics = useMemo(
    () => byDomain.filter((t) => !t.topic.startsWith("旧版") && t.topic !== "历史情报"),
    [byDomain],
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
      await onConfirm(selected, activeDomain);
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
        <p className="workspace-note">先选领域，再选该领域下的专题，可多选。排在首位的是主专题，领域由它决定。</p>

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
            <span className="v5-topic-seclabel">领域</span>
            <div className="v5-topic-options" role="group" aria-label="选择领域">
              {domains.map((dom) => (
                <button
                  key={dom}
                  type="button"
                  className={`v5-chip${dom === activeDomain ? " active" : ""}`}
                  aria-pressed={dom === activeDomain}
                  disabled={saving}
                  onClick={() => setActiveDomain(dom)}
                >
                  {dom === activeDomain && <Check size={11} aria-hidden="true" style={{ marginRight: 3 }} />}
                  {dom}
                </button>
              ))}
            </div>
          </div>
          <div className="v5-topic-headrow">
            <span className="v5-topic-seclabel">点选「{activeDomain || "未选择领域"}」下的已有专题</span>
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
            {coreTopics.map((t) => {
              const active = selected.includes(t.topic);
              return (
                <button
                  key={t.topic}
                  type="button"
                  className={`v5-chip${active ? " active" : ""}`}
                  aria-pressed={active}
                  disabled={saving}
                  onClick={() => toggleTopic(t.topic)}
                >
                  {active && <Check size={11} aria-hidden="true" style={{ marginRight: 3 }} />}
                  {t.topic}
                </button>
              );
            })}
            {!coreTopics.length && !catalogStatus && (
              <span className="workspace-note" style={{ fontSize: 12.5 }}>
                该领域下暂无已有专题，可在下方新建
              </span>
            )}
          </div>

          {archiveTopics.length > 0 && (
            <div style={{ marginTop: 8 }}>
              <button
                type="button"
                className="v5-link"
                onClick={() => setShowArchive((v) => !v)}
              >
                {showArchive ? "收起归档专题" : `展开归档专题（${archiveTopics.length}）`}
              </button>
              {showArchive && (
                <div className="v5-topic-options" style={{ marginTop: 6 }}>
                  {archiveTopics.map((t) => {
                    const active = selected.includes(t.topic);
                    return (
                      <button
                        key={t.topic}
                        type="button"
                        className={`v5-chip${active ? " active" : ""}`}
                        aria-pressed={active}
                        disabled={saving}
                        onClick={() => toggleTopic(t.topic)}
                      >
                        {active && <Check size={11} aria-hidden="true" style={{ marginRight: 3 }} />}
                        {t.topic}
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
            placeholder={`在「${activeDomain || "当前领域"}」下新建专题`}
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
            disabled={saving || !selected.length || !activeDomain}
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
