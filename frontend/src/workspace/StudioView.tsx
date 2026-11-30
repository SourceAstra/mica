import { useEffect, useState } from "react";
import type { FormEvent } from "react";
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
  Settings2,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { api, date, kinds, message, searchLibrary } from "./api";
import type {
  ChannelVariant,
  CreatorProfile,
  ImpactNotice,
  Item,
  KnowledgeEntry,
  Output,
  StudioIdea,
  UserNote,
  VaultTopicCluster,
  WeChatMPConfig,
} from "./types";
import { Card, Empty, Modal, StatusPill, Tabs, WorkspacePageHeader } from "./ui";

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
  probe: "来自问题探针",
  column_ai: "AI 专栏精炼",
  user_manual: "自主创建",
  user: "自主创建",
  knowledge: "来自智库沉淀",
};

const READINESS_LABELS: Record<string, string> = {
  ready: "证据就绪，可成稿",
  needs_research: "待补充实证",
};

type StudioTab = "opportunities" | "outputs";
type OpportunityCategory = "featured" | "signals" | "columns";
type FeaturedFilter = "all" | "ai" | "column" | "saved";
type SignalFilter = "all" | "high_signal" | "delta" | "user_manual";
type OutputStageFilter = "all" | "draft" | "released" | "published";
type SettingsPane = "creator" | "wechat";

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
  const [tab, setTab] = useState<StudioTab>("opportunities");
  const [outputStage, setOutputStage] = useState<OutputStageFilter>("all");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsPane, setSettingsPane] = useState<SettingsPane>("creator");
  const [manualIdeaOpen, setManualIdeaOpen] = useState(false);
  const [creator, setCreator] = useState<CreatorProfile | null>(null);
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

  // 多篇智库文档融合合成
  const [synthOpen, setSynthOpen] = useState(false);
  const [synthLoading, setSynthLoading] = useState(false);
  const [synthBusy, setSynthBusy] = useState(false);
  const [synthQuery, setSynthQuery] = useState("");
  const [synthPages, setSynthPages] = useState<KnowledgeEntry[]>([]);
  const [synthItems, setSynthItems] = useState<Item[]>([]);
  const [synthNotes, setSynthNotes] = useState<UserNote[]>([]);
  const [selPageIds, setSelPageIds] = useState<string[]>([]);
  const [selItemIds, setSelItemIds] = useState<string[]>([]);
  const [selNoteIds, setSelNoteIds] = useState<string[]>([]);
  const [synthDocType, setSynthDocType] = useState<"tech_doc" | "wechat_article" | "architecture_rfc" | "comparison">("tech_doc");
  const [synthTitle, setSynthTitle] = useState("");
  const [synthAudience, setSynthAudience] = useState("研发工程师 / 技术专家");
  const [synthInstr, setSynthInstr] = useState("");

  // 微信公众号草稿箱配置
  const [wxCfg, setWxCfg] = useState<WeChatMPConfig | null>(null);
  const [wxSecretInput, setWxSecretInput] = useState("");
  const [wxBusy, setWxBusy] = useState(false);

  // 智库专业领域集群主动推荐与分专栏智慧选题
  const [vaultClusters, setVaultClusters] = useState<VaultTopicCluster[]>([]);
  const [oppCategory, setOppCategory] = useState<OpportunityCategory>("featured");
  const [featuredFilter, setFeaturedFilter] = useState<FeaturedFilter>("all");
  const [signalFilter, setSignalFilter] = useState<SignalFilter>("all");
  const [selectedColumn, setSelectedColumn] = useState<string>("");
  const [colSearch, setColSearch] = useState<string>("");
  const [generatingCol, setGeneratingCol] = useState<string>("");

  // 删除工作产物确认
  const [deleteTarget, setDeleteTarget] = useState<Output | null>(null);
  const [deletingId, setDeletingId] = useState("");

  const loadAll = () => {
    setError("");
    Promise.all([
      api<{ profile: CreatorProfile }>("/creator/profile"),
      api<{ outputs: Output[] }>("/outputs?offset=0"),
      api<NonNullable<typeof todayData>>("/studio/ideas/today"),
      api<{ ideas: StudioIdea[] }>("/studio/ideas"),
      api<{ notices: ImpactNotice[] }>("/studio/impact-notices"),
      api<{ releases: ReleaseItem[] }>("/studio/releases"),
      api<{ variants: ChannelVariant[] }>("/studio/variants"),
      api<WeChatMPConfig>("/settings/wechat").catch(() => null),
      api<{ clusters: VaultTopicCluster[] }>("/library/clusters?limit=24&include_archive=0").catch(() => ({ clusters: [] })),
    ])
      .then(([cp, out, ti, pool, im, rel, vr, wx, cl]) => {
        setCreator(cp.profile);
        setOutputs(out.outputs);
        setTodayData(ti);
        setIdeaPool(pool.ideas);
        setImpacts(im.notices);
        setReleases(rel.releases);
        setVariants(vr.variants);
        if (wx) setWxCfg(wx);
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

  const promoteIdea = async (idea: StudioIdea) => {
    setBusy(true);
    try {
      const res = await api<{ output: Output }>(`/studio/ideas/${idea.id}/promote`, {
        method: "POST",
        body: JSON.stringify({
          request_id: crypto.randomUUID(),
          kind: "research_memo",
        }),
      });
      onChanged();
      openOutput(res.output);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const saveCreator = async (e: FormEvent) => {
    e.preventDefault();
    if (!creator) return;
    setBusy(true);
    setError("");
    try {
      await api("/creator/profile", {
        method: "PUT",
        body: JSON.stringify(creator),
      });
      setNotice("已保存创作画像配置。");
      loadAll();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const openSynthesizeModal = (preselect?: {
    pageIds?: string[];
    itemIds?: string[];
    query?: string;
    title?: string;
    docType?: typeof synthDocType;
    instructions?: string;
  }) => {
    setSynthOpen(true);
    setSynthLoading(true);
    setError("");
    setSelPageIds(preselect?.pageIds ?? []);
    setSelItemIds(preselect?.itemIds ?? []);
    setSelNoteIds([]);
    setSynthQuery(preselect?.query ?? "");
    setSynthTitle(preselect?.title ?? "");
    setSynthDocType(preselect?.docType ?? "tech_doc");
    setSynthInstr(preselect?.instructions ?? "");
    Promise.all([
      api<{ entries: KnowledgeEntry[] }>("/knowledge?include_disputed=1").catch(() => ({ entries: [] })),
      searchLibrary({ query: preselect?.query || "", domain: "" }).catch(() => ({ items: [] as Item[] })),
      api<{ notes: UserNote[] }>("/notes").catch(() => ({ notes: [] })),
    ])
      .then(([k, m, n]) => {
        setSynthPages(k.entries || []);
        setSynthItems((m.items || []).slice(0, 30));
        setSynthNotes(n.notes || []);
      })
      .finally(() => setSynthLoading(false));
  };

  const generateColumnIdeas = async (colDomain: string) => {
    if (!colDomain || generatingCol) return;
    setGeneratingCol(colDomain);
    setError("");
    setNotice("");
    try {
      const res = await api<{ domain: string; mode: string; ideas: StudioIdea[] }>(
        "/studio/column-ideas",
        {
          method: "POST",
          timeoutMs: 120000,
          body: JSON.stringify({ domain: colDomain, count: 3 }),
        },
      );
      setNotice(
        `已为专栏「${colDomain}」提炼 ${res.ideas.length} 个高价值选题（${res.mode === "llm" ? "AI 深度提炼" : "图谱聚簇提炼"}）。`,
      );
      loadAll();
    } catch (e) {
      setError(message(e));
    } finally {
      setGeneratingCol("");
    }
  };

  const submitSynthesize = async (e: FormEvent) => {
    e.preventDefault();
    if (!(selPageIds.length + selItemIds.length + selNoteIds.length) || synthBusy) return;
    setSynthBusy(true);
    setError("");
    try {
      const res = await api<{ output: Output }>("/studio/synthesize", {
        method: "POST",
        timeoutMs: 180000,
        body: JSON.stringify({
          page_ids: selPageIds,
          item_ids: selItemIds,
          note_ids: selNoteIds,
          doc_type: synthDocType,
          title: synthTitle,
          audience: synthAudience,
          instructions: synthInstr,
          request_id: crypto.randomUUID(),
        }),
      });
      setSynthOpen(false);
      setSelPageIds([]);
      setSelItemIds([]);
      setSelNoteIds([]);
      onChanged();
      openOutput(res.output);
    } catch (err) {
      setError(message(err));
    } finally {
      setSynthBusy(false);
    }
  };

  const saveWeChatCfg = async (e: FormEvent) => {
    e.preventDefault();
    if (!wxCfg) return;
    setWxBusy(true);
    setError("");
    setNotice("");
    try {
      const saved = await api<WeChatMPConfig>("/settings/wechat", {
        method: "PUT",
        body: JSON.stringify({
          ...wxCfg,
          app_secret: wxSecretInput.trim() || undefined,
        }),
      });
      setWxCfg(saved);
      setWxSecretInput("");
      setNotice("已保存微信公众号草稿箱接口配置。");
    } catch (err) {
      setError(message(err));
    } finally {
      setWxBusy(false);
    }
  };

  const testWeChatCfg = async () => {
    setWxBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await api<{ ok: boolean; message: string }>("/settings/wechat/test", {
        method: "POST",
        body: "{}",
      });
      setNotice(res.message);
    } catch (err) {
      setError(message(err));
    } finally {
      setWxBusy(false);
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
          ["approved", "published_manually", "pushed_to_draft"].includes(v.status),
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
  const filteredOutputs = outputs.filter(
    (o) => outputStage === "all" || getOutputStage(o) === outputStage,
  );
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

  const visibleFeaturedEntries = allFeaturedEntries.filter((entry) => {
    if (featuredFilter === "all") return true;
    if (featuredFilter === "saved") return entry.kind === "idea" && entry.idea.saved;
    return entry.sourceTag === featuredFilter;
  });

  const visibleSignalIdeas = signalIdeas.filter((idea) => {
    if (signalFilter === "all") return true;
    if (signalFilter === "high_signal") {
      return idea.origin === "high_signal" || idea.origin === "signal";
    }
    if (signalFilter === "user_manual") {
      return idea.origin === "user_manual" || idea.origin === "user";
    }
    return idea.origin === signalFilter;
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
    const pageIds = refs
      .map((r) => (r.type === "knowledge_page" ? r.id || r.page_id : r.page_id))
      .filter((x): x is string => Boolean(x));
    const itemIds = refs
      .filter((r) => r.type === "item" || (!r.page_id && (r.item_id || r.id)))
      .map((r) => r.item_id || r.id)
      .filter((x): x is string => Boolean(x));
    const refCount = pageIds.length + itemIds.length;
    const docType = idea.readiness?.doc_type || "tech_doc";
    const isAi = idea.origin === "column_ai";
    return (
      <article key={idea.id} className="workspace-card v5-studio-opcard">
        <div className="v5-cluster-badges v5-tabular">
          <span className="v5-badge solid-mica">{idea.domain}</span>
          {isAi ? (
            <span className="v5-badge mica">✦ AI 精炼</span>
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
                  {r.trust_tier === "human_verified"
                    ? "L3"
                    : r.trust_tier === "ai_anchored" || r.page_id
                      ? "L2"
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
              refCount > 0
                ? openSynthesizeModal({
                    pageIds,
                    itemIds,
                    title: idea.title,
                    docType,
                    instructions: idea.angle || idea.reason,
                  })
                : void promoteIdea(idea)
            }
          >
            <Layers size={13} aria-hidden="true" />{" "}
            {refCount > 0 ? `带 ${refCount} 篇证据融合开写` : "开始创作"}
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
                setNotice("已挂起 Q2 补证问题探针。");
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
    const pageIds = sub.docs
      .map((d) => d.page_id)
      .filter((pid): pid is string => Boolean(pid));
    const itemIds = sub.docs.filter((d) => !d.page_id).map((d) => d.id);
    return (
      <article key={sub.id} className="workspace-card v5-studio-opcard">
        <div className="v5-cluster-badges v5-tabular">
          <span className="v5-badge mica">{cl.domain}</span>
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
                {d.trust_tier === "human_verified"
                  ? "L3"
                  : d.trust_tier === "ai_anchored"
                    ? "L2"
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
                pageIds,
                itemIds,
                title: sub.title,
                docType: sub.doc_type,
                instructions: sub.angle,
              })
            }
          >
            <Layers size={13} aria-hidden="true" /> 带 {sub.docs.length} 篇证据融合开写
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
              该专栏全部选题
            </button>
          )}
        </div>
      </article>
    );
  };

  return (
    <>
      <WorkspacePageHeader
        title="工坊"
        description="知识主动汇流成创作机会，融合智库 L2/L3 证据一键成稿，定稿后随新证据持续演进与分发。"
        navigation={
          <Tabs
            className="workspace-tabs-line"
            label="工坊工作面"
            active={tab}
            onChange={setTab}
            items={[
              { id: "opportunities", label: "创作机会", count: opportunityCount },
              { id: "outputs", label: "我的产出", count: outputs.length },
            ]}
          />
        }
        actions={
          <>
            <button type="button" className="workspace-primary" onClick={() => openSynthesizeModal()}>
              <Sparkles size={15} aria-hidden="true" /> 多篇智库 AI 合成
            </button>
            <button type="button" className="workspace-btn" onClick={openCreate}>
              <Plus size={15} aria-hidden="true" /> 空白新建
            </button>
            <button
              type="button"
              className="workspace-btn"
              onClick={() => {
                setSettingsPane("creator");
                setSettingsOpen(true);
              }}
            >
              <Settings2 size={15} aria-hidden="true" /> 创作配置
            </button>
          </>
        }
      />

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

          {/* 创作机会三类导航栏 */}
          <div className="v5-studio-opbar">
            <Tabs
              className="v5-segmented"
              label="选题分类"
              active={oppCategory}
              onChange={setOppCategory}
              items={[
                { id: "featured", label: "高价值选题", count: allFeaturedEntries.length },
                { id: "signals", label: "今日信号与事件选题", count: signalIdeas.length },
                { id: "columns", label: "专栏选题", count: vaultClusters.length },
              ]}
            />

            {oppCategory === "featured" && (
              <div className="v5-library-subbar-right">
                {(
                  [
                    { id: "all", label: "全部精选" },
                    { id: "ai", label: "AI 精炼" },
                    { id: "column", label: "专栏聚合" },
                    { id: "saved", label: "已收藏" },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    className={`v5-chip${featuredFilter === item.id ? " active" : ""}`}
                    onClick={() => setFeaturedFilter(item.id)}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            )}

            {oppCategory === "signals" && (
              <div className="v5-library-subbar-right">
                <button
                  type="button"
                  className="v5-btn"
                  onClick={() => setManualIdeaOpen((v) => !v)}
                >
                  <Lightbulb size={14} aria-hidden="true" /> {manualIdeaOpen ? "收起记选题" : "手动记选题"}
                </button>
                <button
                  type="button"
                  className="v5-btn soft"
                  disabled={busy}
                  onClick={refreshTodayIdeas}
                >
                  <RefreshCw size={14} aria-hidden="true" /> {busy ? "生成中…" : "基于高分信号刷新"}
                </button>
              </div>
            )}
          </div>

          {/* 1. 高价值选题（跨全库 Top 精选） */}
          {oppCategory === "featured" && (
            <section className="v5-studio-sec" aria-label="高价值选题">
              <div className="v5-studio-sec-head">
                <div>
                  <h2>高价值选题 · 跨专栏 Top 精选</h2>
                  <small>
                    汇聚已收藏选题、AI 专栏精炼、各专栏首选聚合切入点与高分信号（按综合价值排序）
                  </small>
                </div>
              </div>
              {visibleFeaturedEntries.length > 0 ? (
                <div className="v5-studio-opgrid">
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
                <div className="v5-studio-opgrid">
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
                          onClick={() => promoteIdea(idea)}
                        >
                          转为草稿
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
                          <strong style={{ fontSize: 15 }}>{activeCluster.domain}</strong>
                          <div className="workspace-note v5-tabular" style={{ margin: "3px 0 6px", fontSize: 12 }}>
                            共 {activeCluster.count} 篇资料 · L2/L3 锚定 {activeCluster.anchored_count ?? 0} 篇 · 近 7 天新增 {activeCluster.recent_count ?? 0} 篇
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
                          <button
                            type="button"
                            className="v5-btn primary"
                            disabled={Boolean(generatingCol)}
                            onClick={() => void generateColumnIdeas(activeCluster.domain)}
                          >
                            <Sparkles size={13} aria-hidden="true" />{" "}
                            {generatingCol === activeCluster.domain
                              ? "正在提炼选题…"
                              : "AI 精炼本专栏高价值选题"}
                          </button>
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
                      <div className="v5-studio-opgrid">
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

      {tab === "outputs" && (
        <div className="workspace-stack" style={{ gap: 16 }}>
          <div className="v5-library-subbar" style={{ marginBottom: 0 }}>
            <div className="v5-library-subbar-left">
              <Tabs
                className="v5-segmented"
                label="产物生命周期筛选"
                active={outputStage}
                onChange={setOutputStage}
                items={[
                  { id: "all", label: "全部", count: outputs.length },
                  { id: "draft", label: "草稿中", count: stageCounts.draft },
                  { id: "released", label: "已定稿", count: stageCounts.released },
                  { id: "published", label: "已分发", count: stageCounts.published },
                ]}
              />
            </div>
            <div className="v5-library-subbar-right v5-tabular">
              {shortDraftCount > 0 && (
                <span className="v5-library-count">含 {shortDraftCount} 份极短草稿</span>
              )}
              {(releases.length > 0 || variants.length > 0) && (
                <span className="v5-library-count">
                  已定稿 {releases.length} · 渠道稿 {variants.length}
                </span>
              )}
            </div>
          </div>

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
                    </div>
                    <div className="v5-output-card-topactions">
                      {openImpactCount > 0 && (
                        <span className="v5-badge warn">⚡ 冲突 ({openImpactCount})</span>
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
                        {v.channel === "wechat_official_account" && (
                          <button
                            type="button"
                            className="workspace-primary"
                            disabled={wxBusy}
                            onClick={async () => {
                              setWxBusy(true);
                              setError("");
                              try {
                                const res = await api<{ draft: { media_id: string } }>(
                                  `/studio/variants/${v.id}/push-wechat-draft`,
                                  {
                                    method: "POST",
                                    body: JSON.stringify({ confirm_public: true }),
                                  },
                                );
                                setNotice(`已直接推送至微信公众号草稿箱（media_id: ${res.draft.media_id}）。`);
                                loadAll();
                              } catch (err) {
                                setError(message(err));
                              } finally {
                                setWxBusy(false);
                              }
                            }}
                          >
                            一键推至公众号草稿箱
                          </button>
                        )}
                        {v.status === "approved" && (
                          <button
                            type="button"
                            className="workspace-btn"
                            onClick={async () => {
                              await api(
                                `/studio/variants/${v.id}/published-manually`,
                                {
                                  method: "POST",
                                  body: JSON.stringify({ note: "已手工粘贴发布" }),
                                },
                              );
                              loadAll();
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

      {settingsOpen && (
        <Modal wide title="创作画像与发布配置" close={() => setSettingsOpen(false)}>
          <div className="workspace-form">
            <Tabs
              className="v5-segmented"
              label="创作与发布配置面板"
              active={settingsPane}
              onChange={setSettingsPane}
              items={[
                { id: "creator", label: "创作画像" },
                { id: "wechat", label: "微信公众号草稿箱" },
              ]}
            />
            {settingsPane === "creator" && creator && (
              <form className="workspace-form" onSubmit={saveCreator}>
                <label className="workspace-inlinecheck">
                  <input
                    type="checkbox"
                    checked={creator.enabled}
                    onChange={(e) =>
                      setCreator({ ...creator, enabled: e.target.checked })
                    }
                  />
                  启用主动创作选题推荐（Today 同步展示高价值灵感精选）
                </label>
                <div className="workspace-two">
                  <label>
                    创作者定位
                    <input
                      value={creator.identity}
                      onChange={(e) =>
                        setCreator({ ...creator, identity: e.target.value })
                      }
                    />
                  </label>
                  <label>
                    每日灵感上限（0–10，0 暂停）
                    <input
                      type="number"
                      min={0}
                      max={10}
                      value={creator.daily_ideas.max_items}
                      onChange={(e) =>
                        setCreator({
                          ...creator,
                          daily_ideas: {
                            ...creator.daily_ideas,
                            max_items: Number(e.target.value),
                          },
                        })
                      }
                    />
                  </label>
                </div>
                <label>
                  表达风格与约束
                  <textarea
                    rows={3}
                    value={creator.voice}
                    onChange={(e) => setCreator({ ...creator, voice: e.target.value })}
                  />
                </label>
                <div className="workspace-actions" style={{ marginBottom: 0 }}>
                  <button type="submit" className="workspace-primary" disabled={busy}>
                    保存创作画像
                  </button>
                </div>
              </form>
            )}
            {settingsPane === "wechat" && wxCfg && (
              <form className="workspace-form" onSubmit={saveWeChatCfg}>
                <div className="workspace-two">
                  <label>
                    公众号 AppID
                    <input
                      value={wxCfg.app_id}
                      onChange={(e) => setWxCfg({ ...wxCfg, app_id: e.target.value })}
                      placeholder="wx1234567890abcdef"
                    />
                  </label>
                  <label>
                    AppSecret {wxCfg.secret_configured ? `（已保存：${wxCfg.secret_masked}，留空不修改）` : "（未配置）"}
                    <input
                      type="password"
                      value={wxSecretInput}
                      onChange={(e) => setWxSecretInput(e.target.value)}
                      placeholder="输入新的 AppSecret"
                    />
                  </label>
                </div>
                <div className="workspace-two">
                  <label>
                    默认作者署名
                    <input
                      value={wxCfg.author}
                      onChange={(e) => setWxCfg({ ...wxCfg, author: e.target.value })}
                      placeholder="例如：芯片研发架构组"
                    />
                  </label>
                  <label>
                    默认永久封面 thumb_media_id（可选，文章自带配图时可自动上传）
                    <input
                      value={wxCfg.default_thumb_media_id}
                      onChange={(e) => setWxCfg({ ...wxCfg, default_thumb_media_id: e.target.value })}
                      placeholder="若文稿内已上传 PNG/JPG 配图可留空自动上传首图"
                    />
                  </label>
                </div>
                <div className="workspace-actions" style={{ marginBottom: 0 }}>
                  <button type="submit" className="workspace-primary" disabled={wxBusy}>
                    保存公众号配置
                  </button>
                  <button type="button" className="workspace-btn" disabled={wxBusy} onClick={() => void testWeChatCfg()}>
                    测试连通性与 IP 白名单
                  </button>
                </div>
              </form>
            )}
          </div>
        </Modal>
      )}

      {synthOpen && (
        <Modal title="多篇智库文档 AI 融合创作" close={() => !synthBusy && setSynthOpen(false)}>
          <form className="workspace-form" onSubmit={submitSynthesize}>
            <div className="workspace-two">
              <label>
                输出体裁
                <select
                  value={synthDocType}
                  onChange={(e) => setSynthDocType(e.target.value as typeof synthDocType)}
                >
                  <option value="tech_doc">团队技术分享文档（讲清原理/细节/权衡，可导出 HTML 分享）</option>
                  <option value="wechat_article">微信公众号技术长文（深度+可读，可直接推草稿箱）</option>
                  <option value="architecture_rfc">架构技术调研备忘（RFC 风格）</option>
                  <option value="comparison">多方案横向对比矩阵</option>
                </select>
              </label>
              <label>
                目标读者
                <input value={synthAudience} onChange={(e) => setSynthAudience(e.target.value)} />
              </label>
            </div>
            <label>
              筛选智库文档与精读笔记
              <input
                value={synthQuery}
                onChange={(e) => setSynthQuery(e.target.value)}
                placeholder="输入标题或领域关键词快速过滤…"
              />
            </label>
            <div className="v5-synth-picker">
              {(selPageIds.length > 0 || selItemIds.length > 0) && (
                <div className="v5-badge mica" style={{ alignSelf: "flex-start" }}>
                  已锚定证据：{selPageIds.length} 篇知识页 · {selItemIds.length} 篇原始资料
                </div>
              )}
              {synthLoading && <p className="workspace-note">正在读取智库认知资产与笔记…</p>}
              {!synthLoading && (
                <>
                  {synthPages.filter((p) => !synthQuery || p.title.toLowerCase().includes(synthQuery.toLowerCase())).length > 0 && (
                    <div className="v5-synth-group">
                      <small>已沉淀认知资产（优先推荐）</small>
                      {synthPages
                        .filter((p) => !synthQuery || p.title.toLowerCase().includes(synthQuery.toLowerCase()))
                        .slice(0, 15)
                        .map((p) => (
                          <label key={p.id} className="v5-synth-option">
                            <input
                              type="checkbox"
                              checked={selPageIds.includes(p.id)}
                              onChange={() =>
                                setSelPageIds((prev) =>
                                  prev.includes(p.id) ? prev.filter((x) => x !== p.id) : [...prev, p.id],
                                )
                              }
                            />
                            <span>{p.title} <small>({p.domain})</small></span>
                          </label>
                        ))}
                    </div>
                  )}
                  {synthNotes.filter((n) => !synthQuery || n.title.toLowerCase().includes(synthQuery.toLowerCase())).length > 0 && (
                    <div className="v5-synth-group">
                      <small>我的精读笔记（个人理解沉淀）</small>
                      {synthNotes
                        .filter((n) => !synthQuery || n.title.toLowerCase().includes(synthQuery.toLowerCase()))
                        .slice(0, 10)
                        .map((n) => (
                          <label key={n.id} className="v5-synth-option">
                            <input
                              type="checkbox"
                              checked={selNoteIds.includes(n.id)}
                              onChange={() =>
                                setSelNoteIds((prev) =>
                                  prev.includes(n.id) ? prev.filter((x) => x !== n.id) : [...prev, n.id],
                                )
                              }
                            />
                            <span>{n.title}</span>
                          </label>
                        ))}
                    </div>
                  )}
                  {synthItems.filter((i) => !synthQuery || i.title.toLowerCase().includes(synthQuery.toLowerCase())).length > 0 && (
                    <div className="v5-synth-group">
                      <small>原始 PDF / 论文资料</small>
                      {synthItems
                        .filter((i) => !synthQuery || i.title.toLowerCase().includes(synthQuery.toLowerCase()))
                        .slice(0, 12)
                        .map((i) => (
                          <label key={i.id} className="v5-synth-option">
                            <input
                              type="checkbox"
                              checked={selItemIds.includes(i.id)}
                              onChange={() =>
                                setSelItemIds((prev) =>
                                  prev.includes(i.id) ? prev.filter((x) => x !== i.id) : [...prev, i.id],
                                )
                              }
                            />
                            <span>{i.title} <small>({i.domain || "未分类"})</small></span>
                          </label>
                        ))}
                    </div>
                  )}
                </>
              )}
            </div>
            <label>
              文稿标题（留空由 AI 自动拟定）
              <input
                value={synthTitle}
                onChange={(e) => setSynthTitle(e.target.value)}
                placeholder="例如：从 MRC 论文看新一代内存控制器功耗与延迟权衡"
              />
            </label>
            <label>
              融合重点或写作说明（可选）
              <textarea
                rows={2}
                value={synthInstr}
                onChange={(e) => setSynthInstr(e.target.value)}
                placeholder="例如：请把 A 论文的架构和 B 论文的时序边界放到一起对比分析，适合组会分享"
              />
            </label>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button
                type="submit"
                className="workspace-primary"
                disabled={synthBusy || selPageIds.length + selItemIds.length + selNoteIds.length === 0}
              >
                <Layers size={14} />{" "}
                {synthBusy
                  ? "AI 正在融合多篇文档…"
                  : `开始融合生成（已选 ${selPageIds.length + selItemIds.length + selNoteIds.length} 份）`}
              </button>
              <button type="button" className="workspace-btn" disabled={synthBusy} onClick={() => setSynthOpen(false)}>
                取消
              </button>
            </div>
          </form>
        </Modal>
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
