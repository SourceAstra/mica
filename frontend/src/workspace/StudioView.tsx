import { useEffect, useRef, useState } from "react";
import {
  Bell,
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
import { BranchCreateModal } from "./BranchCreateModal";
import { findActiveBranch } from "./deepIntel";
import { CreateOutputModal, type CreateOutputPreset, type CreationDocType, type CreationRefItem } from "./CreateOutputModal";
import type {
  ChannelVariant,
  DomainBranch,
  ImpactNotice,
  Output,
  StudioIdea,
  VaultTopicCluster,
} from "./types";
import { Card, Empty, LayoutDensityToggle, LocalBadge, Modal, StatusPill, Tabs } from "./ui";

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
type IdeaPool = "backup" | "temp";
type FeaturedFilter = "all" | "ai" | "column" | "saved" | "signal";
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
  openDeepHunt,
  onDeletedOutput,
  onChanged,
}: {
  domains: string[];
  refreshKey: number;
  openOutput: (o: Output) => void;
  openCreate: () => void;
  openLibraryColumn?: (domain: string) => void;
  openDeepHunt?: (branchId?: string) => void;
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
  const [featuredFilter, setFeaturedFilter] = useState<FeaturedFilter>("all");
  const [fPool, setFPool] = useState<IdeaPool>("backup");
  const [addMenuOpen, setAddMenuOpen] = useState(false);
  const [generatingCol, setGeneratingCol] = useState<string>("");
  const columnOp = useRef<AiOperation | null>(null);

  // 删除工作产物确认
  const [deleteTarget, setDeleteTarget] = useState<Output | null>(null);
  const [deletingId, setDeletingId] = useState("");
  const [activeBranches, setActiveBranches] = useState<DomainBranch[]>([]);
  const [promoteBranchPreset, setPromoteBranchPreset] = useState<{ domain?: string; name?: string; keywords?: string[] } | null>(null);

  const renderDeepHuntButton = (domain: string, title: string, keywords: string[]) => {
    const existing = findActiveBranch(activeBranches, domain, title);
    return existing ? (
      <button
        type="button"
        className="v5-fb-seg v5-op-seg-hunt picked"
        title="跳转至发现页「专题深挖」查看或启动深挖"
        onClick={() => openDeepHunt?.(existing.id)}
      >
        <span className="ev-icon" aria-hidden="true">🔭</span><span>查看专题深挖</span>
      </button>
    ) : (
      <button
        type="button"
        className="v5-fb-seg v5-op-seg-hunt"
        title="加入发现页「专题深挖」长期追踪"
        onClick={() => setPromoteBranchPreset({ domain, name: title, keywords })}
      >
        <span className="ev-icon" aria-hidden="true">🔭</span><span>专题深挖</span>
      </button>
    );
  };

  const renderDeleteIconButton = (onDelete: () => void, title: string) => (
    <button
      type="button"
      className="v5-op-del"
      aria-label={title}
      title={title}
      onClick={onDelete}
    >
      <Trash2 size={14} aria-hidden="true" />
    </button>
  );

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
      api<{ branches: DomainBranch[] }>("/domains/branches").catch(() => ({ branches: [] })),
    ])
      .then(([out, ti, pool, im, rel, vr, cl, br]) => {
        setOutputs(out.outputs);
        setTodayData(ti);
        setIdeaPool(pool.ideas);
        setImpacts(im.notices);
        setReleases(rel.releases);
        setVariants(vr.variants);
        setVaultClusters(cl.clusters || []);
        setActiveBranches(br.branches || []);
        if (!selRelease && rel.releases.length) {
          setSelRelease(`${rel.releases[0].output_id}:${rel.releases[0].id}`);
        }
      })
      .catch((e) => setError(message(e)));
  };

  useEffect(() => {
    loadAll();
  }, [refreshKey]);

  useEffect(() => {
    if (!addMenuOpen) return;
    const close = (e: MouseEvent) => {
      if (!(e.target as HTMLElement).closest(".v5-menu-wrap")) setAddMenuOpen(false);
    };
    document.addEventListener("click", close);
    return () => document.removeEventListener("click", close);
  }, [addMenuOpen]);

  const promoteIdeaToBackup = async (ideaId: string) => {
    try {
      await api(`/studio/ideas/${ideaId}`, {
        method: "PATCH",
        body: JSON.stringify({ pool: "backup" }),
      });
      setFPool("backup");
      setNotice("已加入备选区。");
      loadAll();
    } catch (e) {
      setError(message(e));
    }
  };

  const refreshTodayIdeas = async () => {
    setError("");
    try {
      const res = await api<NonNullable<typeof todayData>>("/studio/idea-batches", {
        method: "POST",
        body: JSON.stringify({ trigger: "manual", request_id: crypto.randomUUID() }),
      });
      setFPool("temp");
      setNotice(
        res.items.length
          ? `已放入 ${res.items.length} 条信号选题（本地合成，0 Token）。`
          : `今日没有生成信号选题：${res.batch?.reason || "暂无可用信号"}`,
      );
      loadAll();
    } catch (e) {
      setError(message(e));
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
      setFPool("temp");
      setNotice(
        `已为专栏「${colDomain}」提炼 ${res.ideas.length} 个选题，已放入临时区——看中就点「加入备选区」（${res.mode === "llm" ? "AI 深度提炼" : "图谱聚簇提炼"}）。`,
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
  const backupIdeaCount = ideaPool.filter((i) => !i.dismissed && i.pool === "backup").length;
  const tempIdeaCount = ideaPool.filter((i) => !i.dismissed && i.pool === "temp").length;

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
    for (const idea of ideaPool) {
      if (idea.dismissed) continue;
      if ((fPool === "temp") !== (idea.pool === "temp")) continue;
      pushIdea(
        idea,
        idea.origin === "column_ai" ? "ai" : idea.origin === "user_manual" ? "saved" : "signal",
      );
    }
    if (fPool === "backup") {
      for (const cl of vaultClusters) {
        const topSub = (cl.subtopics || [])[0];
        if (!topSub) continue;
        const key = topSub.title.trim().toLowerCase();
        if (seenTitles.has(key)) continue;
        seenTitles.add(key);
        out.push({ kind: "subtopic", sourceTag: "column", score: topSub.score, cluster: cl, sub: topSub });
      }
    }
    return out.sort((a, b) => b.score - a.score);
  })();

  const featuredSourceCounts = {
    all: allFeaturedEntries.length,
    ai: allFeaturedEntries.filter((e) => e.sourceTag === "ai").length,
    column: allFeaturedEntries.filter((e) => e.sourceTag === "column").length,
    saved: allFeaturedEntries.filter((e) => e.sourceTag === "saved").length,
    signal: allFeaturedEntries.filter((e) => e.sourceTag === "signal").length,
  };

  const featuredDomainCounts = new Map<string, number>();
  for (const entry of allFeaturedEntries) {
    const dom = entry.kind === "idea" ? entry.idea.domain : entry.cluster.topic;
    if (dom) featuredDomainCounts.set(dom, (featuredDomainCounts.get(dom) || 0) + 1);
  }
  const featuredDomains = Array.from(featuredDomainCounts.entries()).sort(
    (a, b) => b[1] - a[1],
  );
  const studioGridClass = `v5-studio-opgrid${studioLayout === "one" ? " is-single-col" : ""}`;

  const visibleFeaturedEntries = allFeaturedEntries.filter((entry) => {
    if (featuredFilter !== "all" && entry.sourceTag !== featuredFilter) {
      return false;
    }
    if (featuredDomain) {
      const dom = entry.kind === "idea" ? entry.idea.domain : entry.cluster.topic;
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
      entry.cluster.topic.toLowerCase().includes(normStudioQ) ||
      entry.sub.docs.some((d) => (d.title || "").toLowerCase().includes(normStudioQ))
    );
  });

  const opportunityCount =
    openImpacts.length + allFeaturedEntries.length;

  const tempDaysLeft = (expiresAt: string | null) => {
    if (!expiresAt) return null;
    const ms = new Date(expiresAt).getTime() - Date.now();
    return ms <= 0 ? 0 : Math.max(1, Math.ceil(ms / 86_400_000));
  };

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
        <div className="v5-studio-ophead">
          <div className="v5-cluster-badges v5-tabular">
            <span className="v5-badge solid-mica">{idea.domain}</span>
            {isAi ? (
              <span className="v5-badge mica">AI 精炼</span>
            ) : (
              <span className="v5-badge neutral">
                {highlightTag || ORIGIN_LABELS[idea.origin] || "智库关联"}
                {idea.pool === "temp" && idea.expires_at && !idea.saved && (
                  <span className="v5-badge neutral v5-pool-ttl">
                    {tempDaysLeft(idea.expires_at) === 0
                      ? "⟲ 已过期 · 待清理"
                      : `⟲ ${tempDaysLeft(idea.expires_at)} 天后到期`}
                  </span>
                )}
              </span>
            )}
            <span className="v5-badge neutral">评分 {idea.score}</span>
            {READINESS_LABELS[idea.readiness?.status || ""] && (
              <span className={`v5-badge ${idea.readiness?.status === "ready" ? "ok" : "neutral"}`}>
                {READINESS_LABELS[idea.readiness.status]}
              </span>
            )}
          </div>
          {renderDeleteIconButton(async () => {
            try {
              await api(`/studio/ideas/${idea.id}`, { method: "DELETE" });
              setNotice("已删除，同源信号不再重新生成。");
              loadAll();
            } catch (e) {
              setError(message(e));
            }
          }, "删除此选题（同源不再重新生成）")}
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
          <div className="v5-fb-group">
            <button
              type="button"
              className={`v5-fb-seg v5-op-seg-star${idea.saved ? " picked" : ""}`}
              aria-pressed={idea.saved}
              onClick={async () => {
                try {
                  await api(`/studio/ideas/${idea.id}`, {
                    method: "PATCH",
                    body: JSON.stringify({ saved: !idea.saved }),
                  });
                  loadAll();
                } catch (e) {
                  setError(message(e));
                }
              }}
            >
              <span className="ev-icon" aria-hidden="true">{idea.saved ? "🌟" : "✨"}</span>
              <span>{idea.saved ? "已精选" : "精选"}</span>
            </button>
            {idea.pool === "temp" && (
              <button
                type="button"
                className="v5-fb-seg"
                onClick={() => void promoteIdeaToBackup(idea.id)}
              >
                <span className="ev-icon" aria-hidden="true">📥</span><span>移入备选</span>
              </button>
            )}
            {!(idea.pool === "temp" && (idea.origin === "signal" || idea.origin === "high_signal"))
              && renderDeepHuntButton(idea.domain, idea.title, [])}
          </div>
        </div>
      </article>
    );
  };

  const renderSubtopicCard = (
    cl: VaultTopicCluster,
    sub: NonNullable<VaultTopicCluster["subtopics"]>[number],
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
        <div className="v5-studio-ophead">
          <div className="v5-cluster-badges v5-tabular">
            <span className="v5-badge neutral">{cl.topic}</span>
            {sub.angle_type && <span className="v5-badge neutral">{sub.angle_type}</span>}
            {sub.readiness_label && <span className="v5-badge ok">{sub.readiness_label}</span>}
          </div>
          {renderDeleteIconButton(async () => {
            try {
              await api("/studio/ideas/dismiss-subtopic", {
                method: "POST",
                body: JSON.stringify({ domain: cl.topic, title: sub.title }),
              });
              setNotice("已移除该选题，不再重复推荐。");
              loadAll();
            } catch (e) {
              setError(message(e));
            }
          }, "移除此选题（不再重复推荐）")}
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
          <div className="v5-fb-group">
            <button
              type="button"
              className="v5-fb-seg v5-op-seg-star"
              onClick={async () => {
                try {
                  await api("/studio/ideas", {
                    method: "POST",
                    body: JSON.stringify({
                      title: sub.title,
                      angle: sub.angle,
                      domain: cl.topic,
                      refs: creationRefs,
                    }),
                  });
                  setFPool("backup");
                  setNotice("已精选，已收入备选区。");
                  loadAll();
                } catch (e) {
                  setError(message(e));
                }
              }}
            >
              <span className="ev-icon" aria-hidden="true">✨</span><span>精选</span>
            </button>
            {renderDeepHuntButton(cl.topic, sub.title, sub.concepts.slice(0, 4))}
          </div>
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
                <div className="v5-wb-rail-head"><span>来源筛选</span></div>
                {([
                  { id: "all", label: "全部来源", count: featuredSourceCounts.all },
                  { id: "ai", label: "AI 精炼", count: featuredSourceCounts.ai },
                  { id: "saved", label: "手动记录", count: featuredSourceCounts.saved },
                  { id: "column", label: "专栏聚合", count: featuredSourceCounts.column },
                  { id: "signal", label: "信号", count: featuredSourceCounts.signal },
                ] as const).map((item) => (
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
                <div className="workspace-note" style={{ padding: "7px 10px 2px", fontSize: 11.5 }}>
                  选中专栏后，点右上「＋ 添加选题 → AI 精炼」提炼该专栏选题
                </div>
              </div>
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



          {/* 选题库：备选区 / 临时区 与添加按钮同行，左栏只留筛选 */}
          {tab === "opportunities" && (
            <section className="v5-studio-sec" aria-label="选题库">
              <div className="v5-studio-sec-head">
                <div className="v5-library-subbar-left">
                  <Tabs
                    className="v5-segmented"
                    label="选题区切换"
                    active={fPool}
                    onChange={setFPool}
                    items={[
                      { id: "backup", label: "备选区", count: backupIdeaCount + vaultClusters.length },
                      { id: "temp", label: "临时区", count: tempIdeaCount },
                    ]}
                  />
                  {fPool === "temp" && (
                    <span className="v5-library-count">看中就点「加入备选区」· 过期的到「设置 → 数据清理」里清掉</span>
                  )}
                </div>
                <div className="v5-library-subbar-right">
                  <div className="v5-menu-wrap">
                    <AiStopButton
                      className="v5-btn primary"
                      busy={Boolean(generatingCol)}
                      busyLabel={generatingCol ? `正在提炼「${generatingCol}」…` : "添加选题"}
                      onStop={() => stopAiOperation(columnOp.current)}
                      onClick={() => setAddMenuOpen((v) => !v)}
                      icon={<Plus size={13} aria-hidden="true" />}
                    >
                      添加选题 <span aria-hidden="true" style={{ fontSize: 11, color: "var(--v5-muted)" }}>▾</span>
                    </AiStopButton>
                    {addMenuOpen && (
                      <div className="v5-add-menu" role="menu">
                        <div className="v5-add-menu-cap">往选题库添加选题</div>
                        <button
                          type="button"
                          className="v5-add-menu-item"
                          role="menuitem"
                          onClick={() => {
                            setAddMenuOpen(false);
                            if (!featuredDomain) {
                              setNotice("请先在左侧「按专栏筛选」选择一个专栏，再 AI 精炼。");
                              return;
                            }
                            void generateColumnIdeas(featuredDomain);
                          }}
                        >
                          <span className="v5-add-menu-ic"><Sparkles size={14} aria-hidden="true" /></span>
                          <span>
                            <b>{featuredDomain ? `AI 精炼「${featuredDomain}」` : "AI 精炼"}</b>
                            <small>
                              {featuredDomain
                                ? "基于该专栏已入库资料提炼 3 个选题 · writing 池计费"
                                : "先在左侧「按专栏筛选」选择专栏 · writing 池计费"}
                            </small>
                          </span>
                        </button>
                        <button
                          type="button"
                          className="v5-add-menu-item"
                          role="menuitem"
                          onClick={() => {
                            setAddMenuOpen(false);
                            void refreshTodayIdeas();
                          }}
                        >
                          <span className="v5-add-menu-ic"><RefreshCw size={14} aria-hidden="true" /></span>
                          <span>
                            <b>基于高分信号刷新</b>
                            <small>本地合成，0 Token · 先入临时区，一天一批不重复</small>
                          </span>
                        </button>
                        <button
                          type="button"
                          className="v5-add-menu-item"
                          role="menuitem"
                          onClick={() => {
                            setAddMenuOpen(false);
                            setManualIdeaOpen(true);
                          }}
                        >
                          <span className="v5-add-menu-ic"><Lightbulb size={14} aria-hidden="true" /></span>
                          <span>
                            <b>手动记选题</b>
                            <small>展开表单，直接进备选区</small>
                          </span>
                        </button>
                      </div>
                    )}
                  </div>
                  <LayoutDensityToggle
                    ariaLabel="卡片密度"
                    value={studioLayout}
                    onChange={setStudioLayout}
                    options={[
                      { value: "two", label: "双列舒适" },
                      { value: "one", label: "单列宽卡" },
                    ]}
                  />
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
                    setFPool("backup");
                    setNotice("已记入备选区。");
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
                  <button type="submit" className="workspace-primary">记入备选区</button>
                </form>
              )}
              {visibleFeaturedEntries.length > 0 ? (
                <div className={studioGridClass}>
                  {visibleFeaturedEntries.map((entry) =>
                    entry.kind === "idea"
                      ? renderIdeaCard(
                          entry.idea,
                          entry.sourceTag === "saved"
                            ? "手动记录"
                            : entry.sourceTag === "ai"
                              ? "AI 精炼"
                              : entry.sourceTag === "signal"
                                ? "信号"
                                : undefined,
                        )
                      : renderSubtopicCard(entry.cluster, entry.sub),
                  )}
                </div>
              ) : (
                <Empty>
                  {fPool === "temp"
                    ? "临时区是空的。点右上「＋ 添加选题」生成新选题。"
                    : "备选区是空的。去「临时区」把看中的选题「加入备选区」。"}
                </Empty>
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
      {promoteBranchPreset && (
        <BranchCreateModal
          domains={domains}
          initial={promoteBranchPreset}
          onClose={() => setPromoteBranchPreset(null)}
          onCreated={(branch) => {
            setPromoteBranchPreset(null);
            setNotice(`已加入专题深挖「${branch.name}」，可点击「查看专题深挖」立即定向深挖。`);
            loadAll();
            onChanged();
          }}
        />
      )}
    </>
  );
}
