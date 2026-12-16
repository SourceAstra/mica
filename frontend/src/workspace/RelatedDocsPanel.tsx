import { useEffect, useMemo, useState } from "react";
import { ArrowUpRight, CheckSquare, Layers, Search, Sparkles, X } from "lucide-react";
import { api, message } from "./api";
import type { CreationRefItem } from "./CreateOutputModal";
import type { RelatedDoc } from "./types";

export type ThemeSynthesisPayload = {
  pageIds: string[];
  itemIds: string[];
  refs?: CreationRefItem[];
  defaultTitle: string;
  defaultInstructions: string;
  docType: "tech_doc" | "wechat_article" | "comparison";
  prefill?: boolean;
  prefillId?: string;
};

type RelatedDocumentSelection = {
  documents: RelatedDoc[];
  onChange: (documents: RelatedDoc[]) => void;
};

const relatedKey = (doc: RelatedDoc) => `${doc.target_type}:${doc.id}`;

export function buildThemeSynthesis(
  primary: CreationRefItem & { type: "knowledge_page" | "item" },
  selected: RelatedDoc[],
  { docType = "tech_doc", prefill = true }: Partial<Pick<ThemeSynthesisPayload, "docType" | "prefill">> = {},
): ThemeSynthesisPayload {
  const relatedRefs: CreationRefItem[] = selected
    .filter((doc) => doc.target_type !== primary.type || doc.id !== primary.id)
    .map((doc) => ({ type: doc.target_type, id: doc.id, title: doc.title, topic: doc.primary_topic, trust_tier: doc.trust_tier }));
  const refs = [primary, ...relatedRefs];
  return {
    pageIds: refs.filter((ref) => ref.type === "knowledge_page").map((ref) => ref.id),
    itemIds: refs.filter((ref) => ref.type === "item").map((ref) => ref.id),
    refs,
    defaultTitle: primary.title,
    defaultInstructions: relatedRefs.length > 0
      ? `以《${primary.title}》为核心主题与论述主线，充分融合并吸收所选 ${relatedRefs.length} 篇关联文章中的关键论据、技术参数与对比视角进行系统化深度创作。`
      : `以《${primary.title}》为核心主题进行深度扩展与结构化技术创作。`,
    docType,
    prefill,
    prefillId: primary.id,
  };
}

const TIER_LABELS: Record<RelatedDoc["trust_tier"], { label: string; tone: string }> = {
  human_verified: { label: "L3 权威", tone: "solid-mica" },
  ai_anchored: { label: "L2 锚定", tone: "mica" },
  archived_vault: { label: "智库沉淀", tone: "neutral" },
};

function fmtConcept(c: string): string {
  return /^[a-z0-9._+-]+$/i.test(c) && c.length <= 7 ? c.toUpperCase() : c;
}

function extractTitleAnchors(title: string): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  const numUnits =
    title.match(
      /(?<![a-zA-Z0-9.])\d+(?:\.\d+)?(?:gbps|tbps|mbps|ghz|mhz|khz|gb|tb|mb|gt|nm|kw|mw|mv|ms|us|ns|g|t|w|v|d|k)(?![a-zA-Z0-9])/gi,
    ) || [];
  for (const raw of numUnits) {
    const tok = raw.toLowerCase();
    if (!seen.has(tok)) {
      seen.add(tok);
      out.push(tok);
    }
  }
  const words = title.match(/[a-zA-Z][a-zA-Z0-9_+-]{1,20}/g) || [];
  for (const raw of words) {
    const tok = raw.replace(/^[+-_]+|[+-_]+$/g, "").toLowerCase();
    if (tok.length >= 2 && !seen.has(tok)) {
      seen.add(tok);
      out.push(tok);
    }
  }
  return out;
}

export function RelatedDocsPanel({
  targetType,
  targetId,
  docTitle,
  openItemId,
  openKnowledge,
  onChanged,
  onSynthesizeWithTheme,
  selection,
  limit = 36,
  compact = false,
}: {
  targetType: "item" | "knowledge_page";
  targetId: string;
  docTitle: string;
  openItemId: (itemId: string) => void;
  openKnowledge: (pageId: string) => void;
  onChanged?: () => void;
  limit?: number;
  compact?: boolean;
} & (
  | { selection: RelatedDocumentSelection; onSynthesizeWithTheme?: never }
  | { selection?: never; onSynthesizeWithTheme: (payload: ThemeSynthesisPayload) => void }
)) {
  const [docs, setDocs] = useState<RelatedDoc[]>([]);
  const [localSelection, setLocalSelection] = useState<RelatedDoc[]>([]);
  const selected = selection?.documents ?? localSelection;
  const setSelected = selection?.onChange ?? setLocalSelection;
  const [filterText, setFilterText] = useState("");
  const [activeConcept, setActiveConcept] = useState("");
  const [docType, setDocType] = useState<"tech_doc" | "wechat_article" | "comparison">("tech_doc");
  const [useAsDraft, setUseAsDraft] = useState(true);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    setDocs([]);
    setLocalSelection([]);
    setFilterText("");
    setActiveConcept("");
    api<{ related: RelatedDoc[] }>(
      `/library/related?target_type=${encodeURIComponent(targetType)}&target_id=${encodeURIComponent(targetId)}&limit=${limit}`,
      { signal: controller.signal },
    )
      .then((res) => {
        if (!controller.signal.aborted) setDocs(res.related || []);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(message(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [targetType, targetId, limit]);

  const conceptChips = useMemo(() => {
    const counts = new Map<string, number>();
    for (const d of docs) {
      for (const c of d.shared_concepts || []) {
        const key = c.toLowerCase();
        counts.set(key, (counts.get(key) || 0) + 1);
      }
    }
    const titleAnchors = extractTitleAnchors(docTitle);
    const ranked = Array.from(counts.entries()).sort((a, b) => {
      const aPri = titleAnchors.includes(a[0]) ? 1 : 0;
      const bPri = titleAnchors.includes(b[0]) ? 1 : 0;
      if (aPri !== bPri) return bPri - aPri;
      return b[1] - a[1];
    });
    return ranked.slice(0, 6).map(([concept, count]) => ({ concept, count }));
  }, [docs, docTitle]);

  const visibleDocs = useMemo(() => {
    const q = filterText.trim().toLowerCase();
    return docs.filter((d) => {
      if (activeConcept) {
        const hitConcept = (d.shared_concepts || []).some(
          (c) => c.toLowerCase() === activeConcept,
        );
        const hitText =
          d.title.toLowerCase().includes(activeConcept) ||
          (d.summary || "").toLowerCase().includes(activeConcept);
        if (!hitConcept && !hitText) return false;
      }
      if (!q) return true;
      return (
        d.title.toLowerCase().includes(q) ||
        d.primary_topic.toLowerCase().includes(q) ||
        (d.summary || "").toLowerCase().includes(q) ||
        (d.reason || "").toLowerCase().includes(q) ||
        (d.shared_concepts || []).some((c) => c.toLowerCase().includes(q))
      );
    });
  }, [docs, activeConcept, filterText]);

  const selectedKeys = new Set(selected.map(relatedKey));
  const toggleDoc = (doc: RelatedDoc) => {
    const key = relatedKey(doc);
    setSelected(selectedKeys.has(key) ? selected.filter((item) => relatedKey(item) !== key) : [...selected, doc]);
  };

  const visibleKeys = new Set(visibleDocs.map(relatedKey));
  const allVisibleChecked = visibleDocs.length > 0 && visibleDocs.every((doc) => selectedKeys.has(relatedKey(doc)));

  const toggleSelectAllVisible = () => {
    setSelected(allVisibleChecked
      ? selected.filter((doc) => !visibleKeys.has(relatedKey(doc)))
      : [...selected, ...visibleDocs.filter((doc) => !selectedKeys.has(relatedKey(doc)))]);
  };

  const launchSynthesis = () => {
    onChanged?.();
    onSynthesizeWithTheme?.(buildThemeSynthesis(
      { type: targetType, id: targetId, title: docTitle }, selected, { docType, prefill: useAsDraft },
    ));
  };

  const controlsBlock = (
    <>
      {!compact && !selection && (
        <div className="v5-reader-head">
          <strong style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 14 }}>
            <Layers size={15} aria-hidden="true" /> 与本文强关联的智库文档 ({docs.length})
          </strong>
        </div>
      )}
      <details className="v5-related-filter-disclosure">
        <summary>搜索与筛选{filterText || activeConcept ? " · 已启用" : ""}</summary>
        <div className="v5-related-filter-fields">
          <label className="v5-colwb-search">
            <Search size={13} aria-hidden="true" />
            <input
              aria-label="筛选关联文章"
              placeholder="关键词、规格或专栏名"
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
            />
            {filterText && (
              <button type="button" className="v5-library-clear" aria-label="清空搜索" onClick={() => setFilterText("")}>
                <X size={12} aria-hidden="true" />
              </button>
            )}
          </label>
          {conceptChips.length > 0 && (
            <div className="v5-related-chips" role="group" aria-label="按共同概念筛选">
              <button type="button" className={`v5-chip${!activeConcept ? " active" : ""}`}
                aria-pressed={!activeConcept} onClick={() => setActiveConcept("")}>
                全部 {docs.length}
              </button>
              {conceptChips.map(({ concept, count }) => (
                <button key={concept} type="button" className={`v5-chip${activeConcept === concept ? " active" : ""}`}
                  aria-pressed={activeConcept === concept} onClick={() => setActiveConcept((current) => current === concept ? "" : concept)}>
                  {fmtConcept(concept)} · {count}
                </button>
              ))}
            </div>
          )}
        </div>
      </details>

      <div className="v5-related-toolbar">
        <span className="workspace-note" style={{ margin: 0, fontSize: 11 }}>
          显示 {visibleDocs.length} 篇 · 已选 <strong>{selected.length}</strong> 篇
        </span>
        <div className="v5-related-toolbtns">
          {visibleDocs.length > 0 && (
            <button
              type="button"
              className="v5-link"
              onClick={toggleSelectAllVisible}
            >
              <CheckSquare size={12} aria-hidden="true" />{" "}
              {allVisibleChecked ? "取消全选" : "全选当前"}
            </button>
          )}
          {selected.length > 0 && (
            <button type="button" className="v5-link" onClick={() => setSelected([])}>
              清空
            </button>
          )}
        </div>
      </div>
    </>
  );

  const listBlock = (
    <>
      {error && (
        <p className="workspace-error" role="alert" style={{ margin: 0 }}>
          {error}
        </p>
      )}
      {loading && (
        <p className="workspace-note" style={{ margin: 0 }}>
          正在全库检索强关联文章…
        </p>
      )}
      {!loading && !visibleDocs.length && (
        <p className="workspace-note" style={{ margin: 0, textAlign: "center", padding: "18px 8px" }}>
          {docs.length ? "当前筛选条件下无匹配关联文章" : "暂无高重合度的关联智库文档。"}
        </p>
      )}

      {visibleDocs.map((d) => {
        const key = relatedKey(d);
        const checked = selectedKeys.has(key);
        const tierMeta = TIER_LABELS[d.trust_tier] || TIER_LABELS.archived_vault;
        return (
          <div key={key} className={`v5-related-card${checked ? " selected" : ""}`}>
            <div style={{ display: "flex", alignItems: "flex-start", gap: 8 }}>
              <input
                type="checkbox"
                checked={checked}
                onChange={() => toggleDoc(d)}
                aria-label={`勾选关联资料 ${d.title}`}
                style={{ marginTop: 3 }}
              />
              <div style={{ minWidth: 0, flex: 1 }}>
                <button
                  type="button"
                  className="workspace-text"
                  style={{
                    textAlign: "left",
                    padding: 0,
                    whiteSpace: "normal",
                    fontWeight: 600,
                    fontSize: 12.5,
                    lineHeight: 1.4,
                  }}
                  onClick={() =>
                    d.target_type === "knowledge_page" ? openKnowledge(d.id) : openItemId(d.id)
                  }
                >
                  {d.title}{" "}
                  <ArrowUpRight size={12} style={{ display: "inline", verticalAlign: "middle" }} />
                </button>
                <details className="v5-related-evidence">
                  <summary>关联依据{d.summary ? "与摘要" : ""}</summary>
                  <div className="v5-related-chips">
                    {d.trust_tier !== "archived_vault" && (
                      <span className={`v5-badge ${tierMeta.tone}`}>{tierMeta.label}</span>
                    )}
                    <span className="v5-badge neutral">{d.reason}</span>
                    <span className="v5-badge neutral">{d.primary_topic}</span>
                  </div>
                  {d.summary && <p className="v5-related-summary">{d.summary}</p>}
                </details>
              </div>
            </div>
          </div>
        );
      })}
    </>
  );

  const footerBlock = onSynthesizeWithTheme && (
    <div className={compact ? "v5-related-footer" : "v5-focus-banner"} style={compact ? undefined : { marginTop: 4, marginBottom: 0 }}>
      <div className="v5-related-anchor" title={docTitle}>
        <strong>主文主题：</strong>
        <span>{docTitle}</span>
      </div>
      <div className="v5-related-footer-actions">
        <select
          aria-label="创作文档形态"
          value={docType}
          onChange={(e) => setDocType(e.target.value as typeof docType)}
          style={{
            flex: 1,
            minWidth: 118,
            borderRadius: 7,
            border: "1px solid var(--v5-line)",
            background: "var(--v5-field)",
            color: "var(--v5-text)",
            padding: "5px 8px",
            fontSize: 12.5,
          }}
        >
          <option value="tech_doc">团队技术分享文档</option>
          <option value="wechat_article">微信公众号长文</option>
          <option value="comparison">多方案深度对比</option>
        </select>
        <button
          type="button"
          className="v5-btn primary"
          onClick={() => launchSynthesis()}
        >
          <Sparkles size={13} aria-hidden="true" />{" "}
          进入创作台（{1 + selected.length} 篇）
        </button>
      </div>
      <label
        style={{
          display: "inline-flex", alignItems: "center", gap: 5,
          fontSize: 12.5, color: "var(--v5-text)", margin: "4px 0 0",
        }}
        title="开启后草稿正文直接预填主文内容，进编辑器即可在其上修改"
      >
        <input
          type="checkbox"
          checked={useAsDraft}
          onChange={(e) => setUseAsDraft(e.target.checked)}
        />
        以主文为底稿
      </label>
    </div>
  );

  if (compact) {
    return (
      <section className="v5-related-compact" aria-label="智库强关联文章">
        <div className="v5-related-controls">{controlsBlock}</div>
        <div className="v5-related-scroll">{listBlock}</div>
        {footerBlock}
      </section>
    );
  }

  return (
    <section className="v5-reader-dock" aria-label="智库强关联文章">
      {controlsBlock}
      <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 440, overflowY: "auto" }}>
        {listBlock}
      </div>
      {footerBlock}
    </section>
  );
}
