import { useEffect, useRef, useState } from "react";
import {
  Bell,
  Bookmark,
  ExternalLink,
  History,
  Layers,
  Lightbulb,
  PenLine,
  Plus,
  RefreshCw,
  Search,
  Send,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { ApiError, api, date, kinds, message } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { CreateOutputModal, type CreateOutputPreset, type CreationDocType, type CreationRefItem } from "./CreateOutputModal";
import type {
  ChannelVariant,
  ImpactNotice,
  Output,
  StudioIdea,
  VaultTopicCluster,
} from "./types";
import { Card, Empty, LayoutDensityToggle, LocalBadge, Modal, StatusPill } from "./ui";

const CHANNEL_LABELS: Record<string, string> = {
  wechat_official_account: "微信公众号",
  markdown_blog: "Markdown 博客",
  weibo: "微博短内容",
};

const VARIANT_STATUS_LABELS: Record<string, string> = {
  variant_draft: "待预检草稿",
  preflight_passed: "预检已通过",
  approved: "已人工授权",
  published_manually: "已手动发布",
  pushed_to_draft: "已推至公众号草稿箱",
};

const ORIGIN_LABELS: Record<string, string> = {
  delta: "来自智库新变化",
  high_signal: "来自高分信号",
  signal: "来自高价值信号",
  probe: "来自问题追踪",
  column_ai: "AI 专栏精炼",
  user_manual: "自主创建",
  user: "自主创建",
  knowledge: "来自智库沉淀",
};

const READINESS_LABELS: Record<string, string> = {
  ready: "证据就绪，可成稿",
  needs_research: "待补充实证",
};

type StudioTab = "opportunities" | "outputs" | "studio";
type OpportunityCategory = "featured" | "signals" | "columns";
type FeaturedFilter = "all" | "ai" | "column" | "saved";
type SignalFilter = "all" | "high_signal" | "delta" | "user_manual";
type OutputStageFilter = "all" | "draft" | "released" | "published";

type ReleaseItem = {
  id: string;
  output_id: string;
  revision_id: string;
  title: string;
  scope: string;
  created_at: string;
};

export function StudioView({
  domains,
  refreshKey,
  openOutput,
  openCreate,
  openLibraryColumn,
  onDeletedOutput,
  onChanged,
}: {
  domains: string[];
  refreshKey: number;
  openOutput: (o: Output) => void;
  openCreate: () => void;
  openLibraryColumn?: (domain: string) => void;
  onDeletedOutput?: (id: string) => void;
  onChanged: () => void;
}) {
  const [tab, setTab] = useState<StudioTab>("studio");
  const [outputStage, setOutputStage] = useState<OutputStageFilter>("all");
  const [studioQuery, setStudioQuery] = useState("");
  const [studioLayout, setStudioLayout] = useState<"two" | "one">("two");
  const [featuredDomain, setFeaturedDomain] = useState("");
  const [manualIdeaOpen, setManualIdeaOpen] = useState(false);
  const [variantWxBusy, setVariantWxBusy] = useState("");
  const [variantWxRetry, setVariantWxRetry] = useState<{ id: string; token: string } | null>(null);
  const [outputs, setOutputs] = useState<Output[]>([]);
  const [todayData, setTodayData] = useState<{
    local_date: string;
    counts: { ideas: number; active_projects: number; unpublished_masters: number };
    batch: { status: string; reason: string } | null;
    items: StudioIdea[];
  } | null>(null);
  const [ideaPool, setIdeaPool] = useState<StudioIdea[]>([]);
  const [impacts, setImpacts] = useState<ImpactNotice[]>([]);
  const [releases, setReleases] = useState<ReleaseItem[]>([]);
  const [variants, setVariants] = useState<ChannelVariant[]>([]);
  const [previewHtml, setPreviewHtml] = useState<{
    title: string;
    safe_html: string;
    markdown: string;
  } | null>(null);
  useEffect(() => {
    if (tab === "outputs" && previewHtml) document.getElementById("studio-narrow-preview")?.scrollIntoView({ block: "nearest" });
  }, [previewHtml, tab]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  // 自定义选题
  const [newIdeaTitle, setNewIdeaTitle] = useState("");
  const [newIdeaAngle, setNewIdeaAngle] = useState("");
  const [newIdeaDomain, setNewIdeaDomain] = useState(domains[0] || "");

  // 活文档理由
  const [validReasons, setValidReasons] = useState<Record<string, string>>({});

  // 渠道派生
  const [selRelease, setSelRelease] = useState("");
  const [selChannel, setSelChannel] = useState<ChannelVariant["channel"]>(
    "wechat_official_account",
  );
  const [accountLabel, setAccountLabel] = useState("");

  // 统一发起创作弹窗
  const [createPreset, setCreatePreset] = useState<CreateOutputPreset | null>(null);

  // 微信公众号草稿箱配置

  // 智库专业领域集群主动推荐与分专栏智慧选题
  const [vaultClusters, setVaultClusters] = useState<VaultTopicCluster[]>([]);
  const [oppCategory, setOppCategory] = useState<OpportunityCategory>("featured");
  const [featuredFilter, setFeaturedFilter] = useState<FeaturedFilter>("all");
  const [signalFilter, setSignalFilter] = useState<SignalFilter>("all");
  const [selectedColumn, setSelectedColumn] = useState<string>("");
  const [colSearch, setColSearch] = useState<string>("");
  const [generatingCol, setGeneratingCol] = useState<string>("");
  const columnOp = useRef<AiOperation | null>(null);

  // 删除工作产物确认
  const [deleteTarget, setDeleteTarget] = useState<Output | null>(null);
  const [deletingId, setDeletingId] = useState("");

  const loadAll = () => {
    setError("");
    Promise.all([
      api<{ outputs: Output[] }>("/outputs?offset=0"),
      api<NonNullable<typeof todayData>>("/studio/ideas/today"),
      api<{ ideas: StudioIdea[] }>("/studio/ideas"),
      api<{ notices: ImpactNotice[] }>("/studio/impact-notices"),
      api<{ releases: ReleaseItem[] }>("/studio/releases"),
      api<{ variants: ChannelVariant[] }>("/studio/variants"),
      api<{ clusters: VaultTopicCluster[] }>("/library/clusters?limit=24&include_archive=0").catch(() => ({ clusters: [] })),
    ])
      .then(([out, ti, pool, im, rel, vr, cl]) => {
        setOutputs(out.outputs);
        setTodayData(ti);
        setIdeaPool(pool.ideas);
        setImpacts(im.notices);
        setReleases(rel.releases);
        setVariants(vr.variants);
        setVaultClusters(cl.clusters || []);
        if (!selRelease && rel.releases.length) {
          setSelRelease(`${rel.releases[0].output_id}:${rel.releases[0].id}`);
        }
      })
      .catch((e) => setError(message(e)));
  };

  useEffect(() => {
    loadAll();
  }, [refreshKey]);

  const refreshTodayIdeas = async () => {
    setBusy(true);
    setError("");
    try {
      await api("/studio/idea-batches", {
        method: "POST",
        body: JSON.stringify({ trigger: "manual", request_id: crypto.randomUUID() }),
      });
      loadAll();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };


  const openSynthesizeModal = (preselect?: {
    refs?: CreationRefItem[];
    pageIds?: string[];
    itemIds?: string[];
    title?: string;
    docType?: CreationDocType;
    instructions?: string;
  }) => {
    setError("");
    const fallbackRefs: CreationRefItem[] = [
      ...(preselect?.pageIds || []).map((id) => ({ type: "knowledge_page" as const, id, title: id })),
      ...(preselect?.itemIds || []).map((id) => ({ type: "item" as const, id, title: id })),
    ];
    const refs = preselect?.refs && preselect.refs.length ? preselect.refs : fallbackRefs;
    setCreatePreset({
      refs,
      title: preselect?.title || "",
      docType: preselect?.docType || "tech_doc",
      instructions: preselect?.instructions || "",
      prefill: refs.length > 0,
    });
  };

  // 其它视图（资料详情等）的带材料创作交接由 App 层 openSynthesisPreset 直接打开统一创作弹窗。

  const generateColumnIdeas = async (colDomain: string) => {
    if (!colDomain || generatingCol) return;
    setGeneratingCol(colDomain);
    setError("");
    setNotice("");
    const op = newAiOperation();
    columnOp.current = op;
    try {
      const res = await api<{ domain: string; mode: string; ideas: StudioIdea[] }>(
        "/studio/column-ideas",
        {
          method: "POST",
          timeoutMs: 120000,
          signal: op.controller.signal,
          operation: op.operation,
          body: JSON.stringify({ domain: colDomain, count: 3 }),
        },
      );
      setNotice(
        `已为专栏「${colDomain}」提炼 ${res.ideas.length} 个高价值选题（${res.mode === "llm" ? "AI 深度提炼" : "图谱聚簇提炼"}）。`,
      );
      loadAll();
    } catch (e) {
      if (isStopped(op)) setNotice(`已停止提炼「${colDomain}」的选题。`);
      else setError(message(e));
    } finally {
      if (columnOp.current === op) columnOp.current = null;
      setGeneratingCol("");
    }
  };



  const confirmDeleteOutput = async () => {
    if (!deleteTarget || deletingId) return;
    const target = deleteTarget;
    setDeletingId(target.id);
    setError("");
    setNotice("");
    try {
      await api(`/outputs/${encodeURIComponent(target.id)}`, { method: "DELETE" });
      setOutputs((prev) => prev.filter((item) => item.id !== target.id));
      setReleases((prev) => prev.filter((item) => item.output_id !== target.id));
      setImpacts((prev) => prev.filter((item) => item.output_id !== target.id));
      setVariants((prev) => prev.filter((item) => item.output_id !== target.id));
      if (selRelease.startsWith(`${target.id}:`)) setSelRelease("");
      setDeleteTarget(null);
      setNotice(`已删除工作产物「${target.title}」。`);
      if (onDeletedOutput) onDeletedOutput(target.id);
      else onChanged();
    } catch (err) {
      setError(message(err));
    } finally {
      setDeletingId("");
    }
  };

  const openImpacts = impacts.filter((im) => im.status === "open");
  const getOutputStage = (o: Output): Exclude<OutputStageFilter, "all"> => {
    if (
      (o.published_count ?? 0) > 0 ||
      variants.some(
        (v) =>
          v.output_id === o.id &&
          ["published_manually", "pushed_to_draft"].includes(v.status),
      )
    ) {
      return "published";
    }
    if ((o.release_count ?? 0) > 0 || releases.some((r) => r.output_id === o.id)) {
      return "released";
    }
    return "draft";
  };
  const stageCounts = outputs.reduce(
    (acc, o) => {
      acc[getOutputStage(o)] += 1;
      return acc;
    },
    { draft: 0, released: 0, published: 0 },
  );
  const normStudioQ = studioQuery.trim().toLowerCase();
  const filteredOutputs = outputs.filter((o) => {
    if (outputStage !== "all" && getOutputStage(o) !== outputStage) return false;
    if (!normStudioQ) return true;
    return (
      (o.title || "").toLowerCase().includes(normStudioQ) ||
      (kinds[o.kind] || "").toLowerCase().includes(normStudioQ)
    );
  });
  const shortDraftCount = outputs.filter(
    (o) => getOutputStage(o) === "draft" && o.char_count !== undefined && o.char_count < 80,
  ).length;
  const columnAiIdeas = ideaPool.filter(
    (idea) => idea.origin === "column_ai" && !idea.dismissed,
  );
  const signalIdeas = (() => {
    const seen = new Set<string>();
    const out: StudioIdea[] = [];
    for (const item of [
      ...(todayData?.items || []),
      ...ideaPool.filter((i) => i.origin !== "column_ai" && !i.dismissed),
    ]) {
      if (!item.dismissed && !seen.has(item.id)) {
        seen.add(item.id);
        out.push(item);
      }
    }
    return out;
  })();

  type FeaturedEntry =
    | { kind: "idea"; sourceTag: "ai" | "saved" | "signal"; score: number; idea: StudioIdea }
    | { kind: "subtopic"; sourceTag: "column"; score: number; cluster: VaultTopicCluster; sub: NonNullable<VaultTopicCluster["subtopics"]>[number] };

  const allFeaturedEntries: FeaturedEntry[] = (() => {
    const out: FeaturedEntry[] = [];
    const seenTitles = new Set<string>();
    const pushIdea = (idea: StudioIdea, sourceTag: "ai" | "saved" | "signal") => {
      const key = idea.title.trim().toLowerCase();
      if (seenTitles.has(key)) return;
      seenTitles.add(key);
      out.push({ kind: "idea", sourceTag, score: idea.score, idea });
    };
    for (const idea of columnAiIdeas) pushIdea(idea, "ai");
    for (const idea of ideaPool) {
      if (idea.saved && !idea.dismissed) pushIdea(idea, "saved");
    }
    for (const cl of vaultClusters) {
      const topSub = (cl.subtopics || [])[0];
      if (!topSub) continue;
      const key = topSub.title.trim().toLowerCase();
      if (seenTitles.has(key)) continue;
      seenTitles.add(key);
      out.push({ kind: "subtopic", sourceTag: "column", score: topSub.score, cluster: cl, sub: topSub });
    }
    for (const sig of signalIdeas) {
      if (sig.score >= 85) pushIdea(sig, "signal");
    }
    return out.sort((a, b) => b.score - a.score);
  })();

  const featuredSourceCounts = {
    all: allFeaturedEntries.length,
    ai: allFeaturedEntries.filter((e) => e.sourceTag === "ai").length,
    column: allFeaturedEntries.filter((e) => e.sourceTag === "column").length,
    saved: allFeaturedEntries.filter((e) => e.kind === "idea" && e.idea.saved).length,
  };
  const featuredDomainCounts = new Map<string, number>();
  for (const entry of allFeaturedEntries) {
    const dom = entry.kind === "idea" ? entry.idea.domain : entry.cluster.domain;
    if (dom) featuredDomainCounts.set(dom, (featuredDomainCounts.get(dom) || 0) + 1);
  }
  const featuredDomains = Array.from(featuredDomainCounts.entries()).sort(
    (a, b) => b[1] - a[1],
  );
  const studioGridClass = `v5-studio-opgrid${studioLayout === "one" ? " is-single-col" : ""}`;

  const visibleFeaturedEntries = allFeaturedEntries.filter((entry) => {
    if (featuredFilter === "saved") {
      if (!(entry.kind === "idea" && entry.idea.saved)) return false;
    } else if (featuredFilter !== "all" && entry.sourceTag !== featuredFilter) {
      return false;
    }
    if (featuredDomain) {
      const dom = entry.kind === "idea" ? entry.idea.domain : entry.cluster.domain;
      if (dom !== featuredDomain) return false;
    }
    if (!normStudioQ) return true;
    if (entry.kind === "idea") {
      return (
        entry.idea.title.toLowerCase().includes(normStudioQ) ||
        (entry.idea.angle || entry.idea.reason || "").toLowerCase().includes(normStudioQ) ||
        (entry.idea.domain || "").toLowerCase().includes(normStudioQ) ||
        (entry.idea.knowledge_refs || []).some((r) => (r.title || "").toLowerCase().includes(normStudioQ))
      );
    }
    return (
      entry.sub.title.toLowerCase().includes(normStudioQ) ||
      (entry.sub.angle || "").toLowerCase().includes(normStudioQ) ||
      entry.cluster.domain.toLowerCase().includes(normStudioQ) ||
      entry.sub.docs.some((d) => (d.title || "").toLowerCase().includes(normStudioQ))
    );
  });

  const visibleSignalIdeas = signalIdeas.filter((idea) => {
    if (signalFilter === "high_signal") {
      if (!(idea.origin === "high_signal" || idea.origin === "signal")) return false;
    } else if (signalFilter === "user_manual") {
      if (!(idea.origin === "user_manual" || idea.origin === "user")) return false;
    } else if (signalFilter !== "all" && idea.origin !== signalFilter) {
      return false;
    }
    if (!normStudioQ) return true;
    return (
      idea.title.toLowerCase().includes(normStudioQ) ||
      (idea.angle || idea.reason || "").toLowerCase().includes(normStudioQ) ||
      (idea.domain || "").toLowerCase().includes(normStudioQ)
    );
  });

  const effectiveColumn =
    selectedColumn && vaultClusters.some((c) => c.domain === selectedColumn)
      ? selectedColumn
      : vaultClusters[0]?.domain || "";
  const activeCluster =
    vaultClusters.find((c) => c.domain === effectiveColumn) || null;
  const filteredClusters = vaultClusters.filter((cl) => {
    const q = colSearch.trim().toLowerCase();
    if (!q) return true;
    return (
      cl.domain.toLowerCase().includes(q) ||
      cl.top_concepts.some((c) => c.toLowerCase().includes(q)) ||
      (cl.subtopics || []).some((s) => s.title.toLowerCase().includes(q))
    );
  });

  const columnPanelAiIdeas = columnAiIdeas.filter(
    (idea) => idea.domain === effectiveColumn,
  );
  const columnAiTitleSet = new Set(columnPanelAiIdeas.map((i) => i.title));
  const columnPanelSubtopics = (activeCluster?.subtopics || []).filter(
    (sub) => !columnAiTitleSet.has(sub.title),
  );
  const columnPanelSignals = signalIdeas.filter(
    (idea) => idea.domain === effectiveColumn,
  );

  const opportunityCount =
    openImpacts.length + allFeaturedEntries.length;

  const renderIdeaCard = (idea: StudioIdea, highlightTag?: string) => {
    const refs = idea.knowledge_refs || [];
    const creationRefs: CreationRefItem[] = refs
      .map((r) => {
        const type =
          r.type === "knowledge_page" || r.page_id
            ? ("knowledge_page" as const)
            : ("item" as const);
        const id = (type === "knowledge_page" ? r.id || r.page_id : r.item_id || r.id) || "";
        return {
          type,
          id,
          title: r.title || id,
          trust_tier: r.trust_tier,
        };
      })
      .filter((r) => Boolean(r.id));
    const refCount = creationRefs.length;
    const docType = idea.readiness?.doc_type || "tech_doc";
    const isAi = idea.origin === "column_ai";
    return (
      <article key={idea.id} className="workspace-card v5-studio-opcard">
        <div className="v5-cluster-badges v5-tabular">
          <span className="v5-badge solid-mica">{idea.domain}</span>
          {isAi ? (
            <span className="v5-badge mica">AI 精炼</span>
          ) : (
            <span className="v5-badge neutral">
              {highlightTag || ORIGIN_LABELS[idea.origin] || "智库关联"}
            </span>
          )}
          <span className="v5-badge neutral">评分 {idea.score}</span>
          {READINESS_LABELS[idea.readiness?.status || ""] && (
            <span className={`v5-badge ${idea.readiness?.status === "ready" ? "ok" : "neutral"}`}>
              {READINESS_LABELS[idea.readiness.status]}
            </span>
          )}
          {idea.saved && <span className="v5-badge ok">已收藏</span>}
        </div>
        <h3>{idea.title}</h3>
        <p className="v5-studio-opangle">{idea.angle || idea.reason}</p>
        {refs.length > 0 && (
          <ul className="v5-cluster-docs">
            {refs.slice(0, 3).map((r, idx) => (
              <li key={`${r.id || r.page_id || idx}`} title={r.title}>
                <span className="v5-cluster-doc-tier">
                  {r.trust_tier === "human_verified" || r.trust_tier === "ai_anchored" || r.page_id
                    ? "精读"
                    : "库"}
                </span>
                <span>{r.title}</span>
              </li>
            ))}
          </ul>
        )}
        <div className="v5-studio-opfoot">
          <button
            type="button"
            className="v5-btn primary"
            onClick={() =>
              openSynthesizeModal({
                refs: creationRefs,
                title: idea.title,
                docType,
                instructions: idea.angle || idea.reason,
              })
            }
          >
            <Layers size={13} aria-hidden="true" />{" "}
            {refCount > 0 ? `带 ${refCount} 篇证据开写` : "进入创作"}
          </button>
          {!isAi && (
            <button
              type="button"
              className="v5-btn"
              onClick={async () => {
                await api(`/studio/ideas/${idea.id}/research`, {
                  method: "POST",
                  body: JSON.stringify({}),
                });
                setNotice("已挂起 Q2 补证问题追踪。");
                loadAll();
              }}
            >
              深入研究
            </button>
          )}
          <button
            type="button"
            className="v5-btn"
            onClick={async () => {
              await api(`/studio/ideas/${idea.id}`, {
                method: "PATCH",
                body: JSON.stringify({ saved: !idea.saved }),
              });
              loadAll();
            }}
          >
            <Bookmark size={12} aria-hidden="true" /> {idea.saved ? "已收藏" : "收藏"}
          </button>
          <button
            type="button"
            className="v5-btn"
            onClick={async () => {
              await api(`/studio/ideas/${idea.id}`, {
                method: "PATCH",
                body: JSON.stringify({ dismissed: true }),
              });
              loadAll();
            }}
          >
            忽略
          </button>
        </div>
      </article>
    );
  };

  const renderSubtopicCard = (
    cl: VaultTopicCluster,
    sub: NonNullable<VaultTopicCluster["subtopics"]>[number],
    showJumpColumn: boolean,
  ) => {
    const creationRefs: CreationRefItem[] = sub.docs
      .filter((d) => Boolean(d.page_id || d.id))
      .map((d) => ({
        type: d.page_id ? ("knowledge_page" as const) : ("item" as const),
        id: (d.page_id || d.id) as string,
        title: d.title || d.id,
        trust_tier: d.trust_tier,
      }));
    return (
      <article key={sub.id} className="workspace-card v5-studio-opcard">
        <div className="v5-cluster-badges v5-tabular">
          <span className="v5-badge neutral">{cl.domain}</span>
          {sub.angle_type && <span className="v5-badge neutral">{sub.angle_type}</span>}
          {sub.readiness_label && <span className="v5-badge ok">{sub.readiness_label}</span>}
        </div>
        <h3>{sub.title}</h3>
        <p className="v5-studio-opangle">{sub.angle}</p>
        {sub.concepts.length > 0 && (
          <div className="v5-cluster-tags">
            {sub.concepts.slice(0, 4).map((c) => (
              <span key={c} className="v5-badge neutral">
                {/^[a-z0-9._+-]+$/i.test(c) && c.length <= 7 ? c.toUpperCase() : c}
              </span>
            ))}
          </div>
        )}
        <ul className="v5-cluster-docs">
          {sub.docs.slice(0, 3).map((d) => (
            <li key={d.id} title={d.title}>
              <span className="v5-cluster-doc-tier">
                {d.trust_tier === "human_verified" || d.trust_tier === "ai_anchored"
                  ? "精读"
                  : "库"}
              </span>
              <span>{d.title}</span>
            </li>
          ))}
        </ul>
        <div className="v5-studio-opfoot">
          <button
            type="button"
            className="v5-btn primary"
            onClick={() =>
              openSynthesizeModal({
                refs: creationRefs,
                title: sub.title,
                docType: sub.doc_type,
                instructions: sub.angle,
              })
            }
          >
            <Layers size={13} aria-hidden="true" /> 带 {sub.docs.length} 篇证据开写
          </button>
          {showJumpColumn && (
            <button
              type="button"
              className="v5-btn"
              onClick={() => {
                setSelectedColumn(cl.domain);
                setOppCategory("columns");
              }}
            >
              该专栏全部
            </button>
          )}
        </div>
      </article>
    );
  };

  return (
    <>
      <div className="v5-wb-frame">
        <aside className="v5-wb-rail" aria-label="工坊工作面与筛选">
          <div className="v5-wb-rail-title">
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <h2 style={{ margin: 0 }}>工坊</h2>
              <button
                type="button"
                className="v5-btn primary"
                style={{ minHeight: 28, padding: "0 10px", fontSize: 12, whiteSpace: "nowrap" }}
                onClick={openCreate}
              >
                <Plus size={13} aria-hidden="true" /> 新建
              </button>
            </div>
            <span className="v5-wb-rail-meta v5-tabular">
              {stageCounts.draft} 篇在研 · {opportunityCount} 个机会 · {outputs.length} 份产出
              {openImpacts.length > 0 ? ` · ${openImpacts.length} 待核修` : ""}
            </span>
          </div>

          <div className="v5-wb-rail-sep" />

          <div className="v5-wb-rail-sec">
            <div className="v5-wb-rail-head"><span>工作面</span></div>
            <button
              type="button"
              className={`v5-wb-rail-item${tab === "studio" ? " active" : ""}`}
              onClick={() => setTab("studio")}
            >
              <span className="v5-wb-rail-label">创作区</span>
              <span className="v5-wb-rail-count v5-tabular">{stageCounts.draft}</span>
            </button>
            <button
              type="button"
              className={`v5-wb-rail-item${tab === "opportunities" ? " active" : ""}`}
              onClick={() => setTab("opportunities")}
            >
              <span className="v5-wb-rail-label">创作机会</span>
              <span className="v5-wb-rail-count v5-tabular">{opportunityCount}</span>
            </button>
            <button
              type="button"
              className={`v5-wb-rail-item${tab === "outputs" ? " active" : ""}`}
              onClick={() => setTab("outputs")}
            >
              <span className="v5-wb-rail-label">我的产出</span>
              <span className="v5-wb-rail-count v5-tabular">{outputs.length}</span>
            </button>
          </div>

          {tab === "opportunities" && (
            <>
              <div className="v5-wb-rail-sep" />
              <div className="v5-wb-rail-sec">
                <div className="v5-wb-rail-head"><span>选题视角</span></div>
                <button
                  type="button"
                  className={`v5-wb-rail-item${oppCategory === "featured" ? " active" : ""}`}
                  onClick={() => setOppCategory("featured")}
                >
                  <span className="v5-wb-rail-label">高价值选题</span>
                  <span className="v5-wb-rail-count">{allFeaturedEntries.length}</span>
                </button>
                <button
                  type="button"
                  className={`v5-wb-rail-item${oppCategory === "signals" ? " active" : ""}`}
                  onClick={() => setOppCategory("signals")}
                >
                  <span className="v5-wb-rail-label">今日信号与事件</span>
                  <span className="v5-wb-rail-count">{signalIdeas.length}</span>
                </button>
                <button
                  type="button"
                  className={`v5-wb-rail-item${oppCategory === "columns" ? " active" : ""}`}
                  onClick={() => setOppCategory("columns")}
                >
                  <span className="v5-wb-rail-label">专栏选题</span>
                  <span className="v5-wb-rail-count">{vaultClusters.length}</span>
                </button>
              </div>

              {oppCategory === "featured" && (
                <>
                  <div className="v5-wb-rail-sep" />
                  <div className="v5-wb-rail-sec">
                  <div className="v5-wb-rail-head"><span>精选来源</span></div>
                  {(
                    [
                      { id: "all", label: "全部精选", count: featuredSourceCounts.all },
                      { id: "ai", label: "AI 精炼", count: featuredSourceCounts.ai },
                      { id: "column", label: "专栏聚合", count: featuredSourceCounts.column },
                      { id: "saved", label: "已收藏", count: featuredSourceCounts.saved },
                    ] as const
                  ).map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className={`v5-wb-rail-item${featuredFilter === item.id ? " active" : ""}`}
                      onClick={() => setFeaturedFilter(item.id)}
                    >
                      <span className="v5-wb-rail-label">{item.label}</span>
                      <span className="v5-wb-rail-count">{item.count}</span>
                    </button>
                  ))}
                  </div>
                </>
              )}

              {oppCategory === "featured" && featuredDomains.length > 0 && (
                <>
                  <div className="v5-wb-rail-sep" />
                  <div className="v5-wb-rail-sec">
                  <div className="v5-wb-rail-head"><span>按专栏筛选</span></div>
                  <button
                    type="button"
                    className={`v5-wb-rail-item${!featuredDomain ? " active" : ""}`}
                    onClick={() => setFeaturedDomain("")}
                  >
                    <span className="v5-wb-rail-label">全部专栏</span>
                    <span className="v5-wb-rail-count">{allFeaturedEntries.length}</span>
                  </button>
                  {featuredDomains.slice(0, 8).map(([dom, cnt]) => (
                    <button
                      key={dom}
                      type="button"
                      className={`v5-wb-rail-item${featuredDomain === dom ? " active" : ""}`}
                      onClick={() => setFeaturedDomain((cur) => (cur === dom ? "" : dom))}
                      title={dom}
                    >
                      <span className="v5-wb-rail-label">{dom}</span>
                      <span className="v5-wb-rail-count">{cnt}</span>
                    </button>
                  ))}
                  </div>
                </>
              )}
            </>
          )}

          {tab === "outputs" && (
            <>
              <div className="v5-wb-rail-sep" />
              <div className="v5-wb-rail-sec">
              <div className="v5-wb-rail-head"><span>产出状态</span></div>
              {(
                [
                  { id: "all", label: "全部产出", count: outputs.length },
                  { id: "draft", label: "草稿中", count: stageCounts.draft },
                  { id: "released", label: "已定稿", count: stageCounts.released },
                  { id: "published", label: "已分发", count: stageCounts.published },
                ] as const
              ).map((st) => (
                <button
                  key={st.id}
                  type="button"
                  className={`v5-wb-rail-item${outputStage === st.id ? " active" : ""}`}
                  onClick={() => setOutputStage(st.id)}
                >
                  <span className="v5-wb-rail-label">{st.label}</span>
                  <span className="v5-wb-rail-count">{st.count}</span>
                </button>
              ))}
              </div>
            </>
          )}
        </aside>

        <div className="v5-wb-main">
          <div className="v5-wb-toolbar">
            <label className="v5-colwb-search" style={{ flex: "1 1 220px", maxWidth: 380 }}>
              <Search size={14} aria-hidden="true" />
              <input
                value={studioQuery}
                onChange={(e) => setStudioQuery(e.target.value)}
                placeholder={
                  tab === "outputs"
                    ? "筛选产出标题或类型…"
                    : tab === "studio"
                      ? "筛选进行中的创作草稿…"
                      : "筛选选题、论点或核心证据…"
                }
              />
              {studioQuery && (
                <button
                  type="button"
                  style={{ border: 0, background: "transparent", padding: 0, display: "inline-flex", color: "var(--v5-muted)", cursor: "pointer" }}
                  onClick={() => setStudioQuery("")}
                  aria-label="清空筛选"
                >
                  <X size={13} aria-hidden="true" />
                </button>
              )}
            </label>
            <div className="v5-wb-toolbar-right">
              {openImpacts.length > 0 && tab !== "opportunities" && (
                <button
                  type="button"
                  className="v5-btn"
                  onClick={() => setTab("opportunities")}
                  title="查看受新证据影响的定稿成果"
                >
                  <Bell size={13} aria-hidden="true" /> {openImpacts.length} 篇待核修
                </button>
              )}
              {tab === "opportunities" && oppCategory === "signals" && (
                <>
                  <button
                    type="button"
                    className="v5-btn"
                    onClick={() => setManualIdeaOpen((v) => !v)}
                  >
                    <Lightbulb size={13} aria-hidden="true" />{" "}
                    {manualIdeaOpen ? "收起记选题" : "手动记选题"}
                  </button>
                  <button
                    type="button"
                    className="v5-btn soft"
                    disabled={busy}
                    onClick={refreshTodayIdeas}
                  >
                    <RefreshCw size={13} aria-hidden="true" />{" "}
                    {busy ? "生成中…" : "基于高分信号刷新"}
                  </button>
                </>
              )}
              {tab === "opportunities" && (
                <LayoutDensityToggle
                  ariaLabel="卡片密度"
                  value={studioLayout}
                  onChange={setStudioLayout}
                  options={[
                    { value: "two", label: "双列舒适" },
                    { value: "one", label: "单列宽卡" },
                  ]}
                />
              )}
              {tab === "outputs" && (shortDraftCount > 0 || releases.length > 0 || variants.length > 0) && (
                <span className="v5-library-count v5-tabular">
                  {shortDraftCount > 0 ? `极短草稿 ${shortDraftCount}` : ""}
                  {shortDraftCount > 0 && (releases.length > 0 || variants.length > 0) ? " · " : ""}
                  {releases.length > 0 || variants.length > 0
                    ? `已定稿 ${releases.length} · 渠道稿 ${variants.length}`
                    : ""}
                </span>
              )}
            </div>
          </div>

      {error && (
        <div className="workspace-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <p className="workspace-banner" role="status">
          {notice}
        </p>
      )}

      {tab === "opportunities" && (
        <div className="workspace-stack" style={{ gap: 18 }}>
          {openImpacts.length > 0 && (
            <section className="v5-impact-alert" aria-label="活文档回响">
              <div className="v5-studio-sec-head" style={{ marginBottom: 10 }}>
                <strong style={{ display: "inline-flex", alignItems: "center", gap: 6, color: "var(--v5-warn)", fontSize: 14 }}>
                  <Bell size={15} aria-hidden="true" /> 活文档回响 · {openImpacts.length} 篇已定稿成果受新证据影响
                </strong>
                <small style={{ color: "var(--v5-muted)" }}>
                  底层智库证据发生更新或撤回，可派生修订草稿（不改写原定稿）
                </small>
              </div>
              <div className="workspace-stack" style={{ gap: 8 }}>
                {openImpacts.map((n) => (
                  <article key={n.id} className="workspace-noteitem" style={{ marginBottom: 0 }}>
                    <div className="workspace-cardhead">
                      <strong>
                        《{n.output_title}》· 定稿 {n.release_id.slice(0, 8)}
                      </strong>
                      <StatusPill
                        tone={
                          n.severity === "high"
                            ? "danger"
                            : n.severity === "medium"
                              ? "warn"
                              : "neutral"
                        }
                      >
                        {n.severity} · {date(n.created_at)}
                      </StatusPill>
                    </div>
                    <p className="workspace-note" style={{ margin: "2px 0 8px" }}>
                      触发 Delta/事件：{n.delta_id}
                    </p>
                    <div className="workspace-actions" style={{ margin: 0 }}>
                      <button
                        type="button"
                        className="workspace-primary"
                        onClick={async () => {
                          const res = await api<{ output: Output }>(
                            `/studio/impact-notices/${n.id}/revise`,
                            {
                              method: "POST",
                              body: JSON.stringify({
                                request_id: crypto.randomUUID(),
                              }),
                            },
                          );
                          onChanged();
                          openOutput(res.output);
                        }}
                      >
                        生成修订草稿
                      </button>
                      <input
                        placeholder="若经核实仍有效，填理由"
                        value={validReasons[n.id] || ""}
                        onChange={(e) =>
                          setValidReasons((prev) => ({
                            ...prev,
                            [n.id]: e.target.value,
                          }))
                        }
                        style={{ minWidth: 180, padding: "6px 10px" }}
                      />
                      <button
                        type="button"
                        className="workspace-btn"
                        onClick={async () => {
                          try {
                            await api(`/studio/impact-notices/${n.id}/valid`, {
                              method: "POST",
                              body: JSON.stringify({
                                reason: validReasons[n.id] || "",
                              }),
                            });
                            loadAll();
                          } catch (err) {
                            setError(message(err));
                          }
                        }}
                      >
                        标记仍然有效
                      </button>
                      <button
                        type="button"
                        className="workspace-btn"
                        onClick={async () => {
                          await api(`/studio/impact-notices/${n.id}/dismiss`, {
                            method: "POST",
                            body: JSON.stringify({}),
                          });
                          loadAll();
                        }}
                      >
                        忽略
                      </button>
                    </div>
                  </article>
                ))}
              </div>
            </section>
          )}



          {/* 1. 高价值选题（跨全库 Top 精选） */}
          {oppCategory === "featured" && (
            <section className="v5-studio-sec" aria-label="高价值选题">
              <div className="v5-studio-sec-head">
                <div>
                  <h2>高价值选题 · 跨专栏 Top 精选</h2>
                  <small>
                    汇聚已收藏选题、AI 专栏精炼、各专栏首选聚合切入点与高分信号
                  </small>
                </div>
              </div>
              {visibleFeaturedEntries.length > 0 ? (
                <div className={studioGridClass}>
                  {visibleFeaturedEntries.map((entry) =>
                    entry.kind === "idea"
                      ? renderIdeaCard(
                          entry.idea,
                          entry.sourceTag === "saved" ? "个人收藏" : undefined,
                        )
                      : renderSubtopicCard(entry.cluster, entry.sub, true),
                  )}
                </div>
              ) : (
                <Empty>
                  当前筛选下暂无高价值选题。可切换至「专栏选题」用 AI 精炼，或在「今日信号与事件选题」刷新信号。
                </Empty>
              )}
            </section>
          )}

          {/* 2. 今日信号与事件选题（时间线与热点捕获） */}
          {oppCategory === "signals" && (
            <section className="v5-studio-sec" aria-label="今日信号与事件选题">
              <div className="v5-studio-sec-head">
                <div>
                  <h2>今日信号与事件选题</h2>
                  <small className="v5-tabular">
                    {todayData?.local_date || "今日"} · 在研 {todayData?.counts.active_projects ?? 0} · 待发定稿{" "}
                    {todayData?.counts.unpublished_masters ?? 0}
                    {todayData?.batch?.reason ? ` · ${todayData.batch.reason}` : ""}
                  </small>
                </div>
                <div className="v5-library-subbar-right">
                  {(
                    [
                      { id: "all", label: "全部" },
                      { id: "high_signal", label: "外部信号" },
                      { id: "delta", label: "智库变化" },
                      { id: "user_manual", label: "手动创建" },
                    ] as const
                  ).map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className={`v5-chip${signalFilter === item.id ? " active" : ""}`}
                      onClick={() => setSignalFilter(item.id)}
                    >
                      {item.label}
                    </button>
                  ))}
                </div>
              </div>

              {manualIdeaOpen && (
                <form
                  className="workspace-card workspace-toolbar"
                  style={{ padding: "10px 12px" }}
                  onSubmit={async (e) => {
                    e.preventDefault();
                    await api("/studio/ideas", {
                      method: "POST",
                      body: JSON.stringify({
                        title: newIdeaTitle,
                        angle: newIdeaAngle,
                        domain: newIdeaDomain || domains[0] || "未分类",
                      }),
                    });
                    setNewIdeaTitle("");
                    setNewIdeaAngle("");
                    setManualIdeaOpen(false);
                    setNotice("已加入今日与历史灵感池。");
                    loadAll();
                  }}
                >
                  <input
                    required
                    placeholder="输入选题标题…"
                    value={newIdeaTitle}
                    onChange={(e) => setNewIdeaTitle(e.target.value)}
                    style={{ flex: "1 1 200px" }}
                  />
                  <input
                    placeholder="创作角度或目标受众（可选）"
                    value={newIdeaAngle}
                    onChange={(e) => setNewIdeaAngle(e.target.value)}
                    style={{ flex: "1 1 200px" }}
                  />
                  <select
                    value={newIdeaDomain || domains[0] || ""}
                    onChange={(e) => setNewIdeaDomain(e.target.value)}
                  >
                    {domains.map((d) => (
                      <option key={d}>{d}</option>
                    ))}
                  </select>
                  <button type="submit" className="workspace-primary">加入灵感池</button>
                </form>
              )}

              {visibleSignalIdeas.length > 0 ? (
                <div className={studioGridClass}>
                  {visibleSignalIdeas.map((idea) => renderIdeaCard(idea))}
                </div>
              ) : (
                <Empty>
                  当前筛选下暂无实时信号或事件选题。可点击右上角「基于高分信号刷新」或「手动记选题」。
                </Empty>
              )}

              <details className="v5-fold-panel" style={{ marginTop: 6 }}>
                <summary>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <History size={15} aria-hidden="true" /> 历史灵感池（{ideaPool.length}）
                  </span>
                </summary>
                <div className="v5-fold-body">
                  {ideaPool.length ? (
                    ideaPool.map((idea) => (
                      <div key={idea.id} className="workspace-row">
                        <span className="workspace-fill">
                          <b>{idea.title}</b>
                          <small>
                            {idea.domain} · {ORIGIN_LABELS[idea.origin] || idea.origin} ·{" "}
                            {idea.saved ? "已收藏" : "未收藏"} · {date(idea.updated_at)}
                          </small>
                        </span>
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={() =>
                            openSynthesizeModal({
                              title: idea.title,
                              instructions: idea.angle || idea.reason,
                            })
                          }
                        >
                          进入创作平台
                        </button>
                      </div>
                    ))
                  ) : (
                    <Empty>历史灵感池为空。</Empty>
                  )}
                </div>
              </details>
            </section>
          )}

          {/* 3. 专栏选题（左栏专栏目录 + 右栏专注精炼工作区） */}
          {oppCategory === "columns" && (
            <section className="v5-studio-sec" aria-label="专栏选题工作区">
              {vaultClusters.length > 0 ? (
                <div className="v5-studio-colsplit">
                  <aside className="v5-studio-colsidebar" aria-label="专业专栏目录">
                    <div className="v5-studio-colsidehead">
                      <label className="v5-colwb-search">
                        <Search size={13} aria-hidden="true" />
                        <input
                          aria-label="筛选专栏"
                          placeholder="搜索专栏或关键词…"
                          value={colSearch}
                          onChange={(e) => setColSearch(e.target.value)}
                        />
                        {colSearch && (
                          <button
                            type="button"
                            className="v5-library-clear"
                            aria-label="清空专栏搜索"
                            onClick={() => setColSearch("")}
                          >
                            <X size={12} aria-hidden="true" />
                          </button>
                        )}
                      </label>
                    </div>
                    <div className="v5-studio-collist">
                      {filteredClusters.map((cl) => {
                        const active = cl.domain === effectiveColumn;
                        const aiCnt = columnAiIdeas.filter((i) => i.domain === cl.domain).length;
                        const subCnt = (cl.subtopics || []).length;
                        return (
                          <button
                            key={cl.domain}
                            type="button"
                            className={`v5-studio-colrow${active ? " active" : ""}`}
                            onClick={() => setSelectedColumn(cl.domain)}
                          >
                            <div className="v5-studio-colrow-top">
                              <strong>{cl.domain}</strong>
                              <span className="v5-badge neutral v5-tabular">
                                {aiCnt + subCnt} 选题
                              </span>
                            </div>
                            <div className="v5-studio-colrow-meta v5-tabular">
                              <span>{cl.count} 篇资料</span>
                              {(cl.anchored_count ?? 0) > 0 && (
                                <span>· 锚定 {cl.anchored_count}</span>
                              )}
                              {(cl.recent_count ?? 0) > 0 && (
                                <span style={{ color: "var(--v5-mica-strong)" }}>
                                  · +{cl.recent_count} 新
                                </span>
                              )}
                            </div>
                          </button>
                        );
                      })}
                      {!filteredClusters.length && (
                        <p className="workspace-note" style={{ padding: 14, textAlign: "center" }}>
                          无匹配专栏
                        </p>
                      )}
                    </div>
                  </aside>

                  <div className="v5-studio-colmain">
                    {activeCluster && (
                      <div className="v5-studio-colbanner">
                        <div style={{ minWidth: 0, flex: "1 1 240px" }}>
                          <strong style={{ fontSize: 14 }}>{activeCluster.domain}</strong>
                          <div className="workspace-note v5-tabular" style={{ margin: "3px 0 6px", fontSize: 12.5 }}>
                            共 {activeCluster.count} 篇资料 · 精选文章 {activeCluster.anchored_count ?? 0} 篇 · 近 7 天新增 {activeCluster.recent_count ?? 0} 篇
                          </div>
                          {activeCluster.top_concepts.length > 0 && (
                            <div className="v5-cluster-tags">
                              {activeCluster.top_concepts.map((c) => (
                                <span key={c} className="v5-badge neutral">
                                  {/^[a-z0-9._+-]+$/i.test(c) && c.length <= 7 ? c.toUpperCase() : c}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                        <div className="workspace-actions" style={{ margin: 0 }}>
                          <AiStopButton
                            className="v5-btn primary"
                            busy={Boolean(generatingCol)}
                            busyLabel="正在提炼选题…"
                            onStop={() => stopAiOperation(columnOp.current)}
                            onClick={() => void generateColumnIdeas(activeCluster.domain)}
                            icon={<Sparkles size={13} aria-hidden="true" />}
                          >
                            AI 精炼本专栏高价值选题
                          </AiStopButton>
                          {openLibraryColumn && (
                            <button
                              type="button"
                              className="v5-btn"
                              onClick={() => openLibraryColumn(activeCluster.domain)}
                            >
                              <ExternalLink size={13} aria-hidden="true" /> 查看专栏资料
                            </button>
                          )}
                        </div>
                      </div>
                    )}

                    {columnPanelAiIdeas.length + columnPanelSubtopics.length + columnPanelSignals.length > 0 ? (
                      <div className={studioGridClass}>
                        {columnPanelAiIdeas.map((idea) => renderIdeaCard(idea))}
                        {activeCluster &&
                          columnPanelSubtopics.map((sub) =>
                            renderSubtopicCard(activeCluster, sub, false),
                          )}
                        {columnPanelSignals.map((idea) => renderIdeaCard(idea))}
                      </div>
                    ) : (
                      <Empty>
                        当前专栏暂无选题推荐，可点击上方「AI 精炼本专栏高价值选题」立即提炼。
                      </Empty>
                    )}
                  </div>
                </div>
              ) : (
                <Empty>当前智库暂无专业专栏资料，请先在「智库」导入或整理文章。</Empty>
              )}
            </section>
          )}
        </div>
      )}

      {tab === "studio" && (
        <section className="settings-panel workspace-stack" aria-label="创作区入口">
          <div className="workspace-toolbar">
            <div className="workspace-fill">
              <h2 style={{ margin: 0 }}>创作区</h2>
              <p className="workspace-note" style={{ margin: "4px 0 0" }}>
                直接进入正在进行的创作草稿继续编辑；「进入创作平台」的入口都会落在这里。
              </p>
            </div>
            <button type="button" className="workspace-primary" onClick={openCreate}>
              <Plus size={15} aria-hidden="true" /> 新建空白草稿
            </button>
          </div>
          {filteredOutputs.length === 0 ? (
            <Empty>当前筛选下暂无创作草稿。可从「创作机会」选题进入创作，或点击左侧「新建」。</Empty>
          ) : (
            <div className="workspace-list">
              {filteredOutputs.slice(0, 8).map((o) => (
                <div key={o.id} className="workspace-row">
                  <span className="workspace-fill">
                    <b>{o.title || "（未命名草稿）"}</b>
                    <small>
                      {o.author_mode === "ai" ? "AI 撰稿" : "人工撰稿"} · {kinds[o.kind]} · {date(o.updated_at)} · 修订 {o.revision_count ?? 1} 版
                    </small>
                  </span>
                  <button type="button" className="workspace-primary" onClick={() => openOutput(o)}>
                    <PenLine size={14} aria-hidden="true" /> 继续创作
                  </button>
                  <button
                    type="button"
                    className="v5-card-delete"
                    aria-label={`删除草稿 ${o.title || "（未命名草稿）"}`}
                    title="删除此草稿"
                    disabled={deletingId === o.id}
                    onClick={() => setDeleteTarget(o)}
                  >
                    <Trash2 size={15} aria-hidden="true" />
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {tab === "outputs" && (
        <div className="workspace-stack" style={{ gap: 16 }}>
          <div className="workspace-librarygrid">
            {filteredOutputs.map((o) => {
              const stage = getOutputStage(o);
              const openImpactCount =
                o.open_impact_count ??
                impacts.filter((im) => im.output_id === o.id && im.status === "open").length;
              const isEmptyDraft = stage === "draft" && (o.char_count ?? 0) < 80;
              return (
                <article
                  className="workspace-card workspace-libraryitem v5-output-card"
                  key={o.id}
                >
                  <div className="workspace-itemtop">
                    <div className="v5-output-card-headleft">
                      <span className="workspace-glyph">
                        <PenLine />
                      </span>
                      <span
                        className={`v5-badge ${
                          stage === "published"
                            ? "solid-mica"
                            : stage === "released"
                              ? "mica"
                              : isEmptyDraft
                                ? "warn"
                                : "neutral"
                        }`}
                      >
                        {stage === "published"
                          ? "✓ 已分发"
                          : stage === "released"
                            ? "✓ 已定稿"
                            : isEmptyDraft
                              ? "空白/极短草稿"
                              : "草稿打磨中"}
                      </span>
                      {o.has_local_source && <LocalBadge label="含本地资料" />}
                    </div>
                    <div className="v5-output-card-topactions">
                      {openImpactCount > 0 && (
                        <span className="v5-badge warn">冲突 ({openImpactCount})</span>
                      )}
                      <button
                        type="button"
                        className="v5-card-delete"
                        aria-label={`删除工作产物 ${o.title}`}
                        title="删除此工作产物"
                        disabled={deletingId === o.id}
                        onClick={() => setDeleteTarget(o)}
                      >
                        <Trash2 size={15} aria-hidden="true" />
                      </button>
                    </div>
                  </div>
                  <button
                    type="button"
                    className="v5-output-card-body"
                    onClick={() => openOutput(o)}
                  >
                    <h2>{o.title}</h2>
                    <p className="v5-output-excerpt">
                      {o.excerpt || "暂无正文内容，点击进入创作台撰写"}
                    </p>
                    <small className="v5-output-meta v5-tabular">
                      {kinds[o.kind]} · {o.char_count ?? 0} 字 · {o.revision_count ?? 1} 版
                      {(o.claim_ref_count ?? 0) > 0 ? ` · ${o.claim_ref_count} 条证据` : ""} ·{" "}
                      {date(o.updated_at)}
                    </small>
                  </button>
                </article>
              );
            })}
          </div>
          {!filteredOutputs.length && (
            <Empty>
              {outputs.length
                ? "当前生命周期筛选下暂无工作产物。"
                : "还没有工作产物。在「创作机会」直接从高价值选题或专题聚合一键成稿。"}
            </Empty>
          )}

          {releases.length > 0 || variants.length > 0 ? (
            <>
              <Card title="从定稿母稿派生渠道稿（不改变母稿权威）" icon={Send}>
                <div className="workspace-toolbar" style={{ marginBottom: 0 }}>
                  <select
                    value={selRelease}
                    onChange={(e) => setSelRelease(e.target.value)}
                  >
                    <option value="">选择已定稿母稿</option>
                    {releases.map((r) => (
                      <option key={r.id} value={`${r.output_id}:${r.id}`}>
                        {r.title}（{r.scope} · {r.id.slice(0, 8)}）
                      </option>
                    ))}
                  </select>
                  <select
                    value={selChannel}
                    onChange={(e) =>
                      setSelChannel(e.target.value as ChannelVariant["channel"])
                    }
                  >
                    <option value="wechat_official_account">微信公众号</option>
                    <option value="markdown_blog">个人 Markdown 博客</option>
                    <option value="weibo">微博短内容</option>
                  </select>
                  <button
                    type="button"
                    className="workspace-primary"
                    disabled={!selRelease}
                    onClick={async () => {
                      const [oid, rid] = selRelease.split(":");
                      await api(`/studio/masters/${oid}/${rid}/variants`, {
                        method: "POST",
                        body: JSON.stringify({ channel: selChannel }),
                      });
                      loadAll();
                    }}
                  >
                    派生渠道稿
                  </button>
                </div>
              </Card>

              <Card title="渠道稿队列与人工授权">
                {variants.length ? (
                  variants.map((v) => (
                    <article key={v.id} className="workspace-noteitem">
                      <div className="workspace-cardhead">
                        <strong>
                          [{CHANNEL_LABELS[v.channel] || v.channel}] {v.title}
                        </strong>
                        <StatusPill
                          tone={
                            v.status === "published_manually" ||
                            v.status === "approved" ||
                            v.status === "pushed_to_draft"
                              ? "ok"
                              : "neutral"
                          }
                        >
                          {VARIANT_STATUS_LABELS[v.status] || v.status}
                        </StatusPill>
                      </div>
                      {v.preflight.issues && v.preflight.issues.length > 0 && (
                        <p className="workspace-note">
                          预检阻断：{v.preflight.issues.join("；")}
                        </p>
                      )}
                      <div className="workspace-actions" style={{ margin: "8px 0" }}>
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={async () => {
                            await api(`/studio/variants/${v.id}/preflight`, {
                              method: "POST",
                              body: JSON.stringify({}),
                            });
                            loadAll();
                          }}
                        >
                          执行预检
                        </button>
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={async () => {
                            const r = await api<{
                              safe_html: string;
                              markdown: string;
                            }>(`/studio/variants/${v.id}/render`);
                            setPreviewHtml({
                              title: v.title,
                              safe_html: r.safe_html,
                              markdown: r.markdown,
                            });
                          }}
                        >
                          公众号预览 / 安全 HTML
                        </button>
                        <input
                          placeholder="授权目标账号说明"
                          value={accountLabel}
                          onChange={(e) => setAccountLabel(e.target.value)}
                        />
                        <button
                          type="button"
                          className="workspace-primary"
                          onClick={async () => {
                            try {
                              await api(`/studio/variants/${v.id}/approve`, {
                                method: "POST",
                                body: JSON.stringify({
                                  account_label: accountLabel || "人工复制导出账号",
                                  confirm: true,
                                }),
                              });
                              loadAll();
                            } catch (err) {
                              setError(message(err));
                            }
                          }}
                        >
                          人工授权
                        </button>
                        {v.approval.wechat_app_id && (
                          <span className="workspace-note">已授权公众号 <code>{v.approval.wechat_app_id}</code></span>
                        )}
                        {v.channel === "wechat_official_account" && (
                          <button
                            type="button"
                            className="workspace-primary"
                            disabled={variantWxBusy === v.id}
                            onClick={async () => {
                              const retryToken = variantWxRetry?.id === v.id ? variantWxRetry.token : undefined;
                              setVariantWxBusy(v.id);
                              setVariantWxRetry(null);
                              setError("");
                              try {
                                const res = await api<{ draft: { media_id: string; reused?: boolean; skipped_images?: string[] } }>(
                                  `/studio/variants/${v.id}/push-wechat-draft`,
                                  {
                                    method: "POST",
                                    body: JSON.stringify({ confirm_public: true, retry_token: retryToken }),
                                    timeoutMs: 120000,
                                  },
                                );
                                const skipNote = res.draft.skipped_images?.length ? `；另有 ${res.draft.skipped_images.length} 张插图转传失败已降为占位（${res.draft.skipped_images.join("、")}）` : "";
                                const outcome = res.draft.reused ? "已取得先前的草稿箱回执" : "已推送至微信公众号草稿箱";
                                setNotice(`${outcome}（media_id ${res.draft.media_id}）${skipNote}。`);
                                loadAll();
                              } catch (err) {
                                const token = err instanceof ApiError && err.code === "wechat_draft_unconfirmed"
                                  ? err.details?.retry_token : undefined;
                                if (typeof token === "string") setVariantWxRetry({ id: v.id, token });
                                setError(message(err));
                              } finally {
                                setVariantWxBusy("");
                              }
                            }}
                          >
                            {variantWxRetry?.id === v.id ? "已核对草稿箱无此稿，重试" : "一键推至公众号草稿箱"}
                          </button>
                        )}
                        {["approved", "pushed_to_draft"].includes(v.status) && (
                          <button
                            type="button"
                            className="workspace-btn"
                            onClick={async () => {
                              try {
                                await api(`/studio/variants/${v.id}/published-manually`, {
                                  method: "POST",
                                  body: JSON.stringify({ note: "已手工粘贴发布" }),
                                });
                                loadAll();
                              } catch (err) {
                                setError(message(err));
                              }
                            }}
                          >
                            标记已手动发布
                          </button>
                        )}
                      </div>
                    </article>
                  ))
                ) : (
                  <Empty>尚无渠道派生稿，可从上方已定稿母稿一键派生。</Empty>
                )}
              </Card>
            </>
          ) : (
            <p className="workspace-note" style={{ margin: 0 }}>
              提示：进入任意工作产物完成审计并定稿后，可在此一键派生公众号 / 博客渠道稿并持续接收智库活文档变更回响。
            </p>
          )}
        </div>
      )}

      {tab === "outputs" && previewHtml && (
        <div id="studio-narrow-preview" style={{ marginTop: 14 }}>
          <Card
            title={`窄屏预览 · ${previewHtml.title}`}
            action={
              <button type="button" className="workspace-btn" onClick={() => setPreviewHtml(null)}>
                收起预览
              </button>
            }
          >
            <div className="workspace-wechatpreview">
              <div dangerouslySetInnerHTML={{ __html: previewHtml.safe_html }} />
            </div>
            <details className="workspace-form">
              <summary>HTML 源码</summary>
              <textarea aria-label="HTML 源码" readOnly rows={6} value={previewHtml.safe_html} />
            </details>
          </Card>
        </div>
      )}
        </div>
      </div>

      {createPreset && (
        <CreateOutputModal
          preset={createPreset}
          close={() => setCreatePreset(null)}
          created={(out) => {
            setCreatePreset(null);
            onChanged();
            openOutput(out);
          }}
        />
      )}

      {deleteTarget && (
        <Modal
          title="删除工作产物"
          close={() => !deletingId && setDeleteTarget(null)}
        >
          <div className="workspace-form">
            <p className="workspace-description" style={{ margin: 0 }}>
              将永久删除工作产物「<strong>{deleteTarget.title}</strong>」及其全部历史草稿版本、AI 对话记录与配图，操作不可恢复。
            </p>
            {releases.some((r) => r.output_id === deleteTarget.id) && (
              <p className="workspace-note" style={{ color: "var(--v5-danger)", margin: 0 }}>
                该产物包含已定稿版本，删除后关联定稿记录、活文档提醒及渠道派生稿也会一并清理。
              </p>
            )}
            <div className="workspace-dialog-actions">
              <button
                type="button"
                className="workspace-btn"
                disabled={Boolean(deletingId)}
                onClick={() => setDeleteTarget(null)}
              >
                取消
              </button>
              <button
                type="button"
                className="v5-btn danger"
                disabled={Boolean(deletingId)}
                onClick={() => { void confirmDeleteOutput(); }}
              >
                {deletingId ? "正在删除…" : "确认删除"}
              </button>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
