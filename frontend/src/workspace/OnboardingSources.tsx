import { useMemo, useState } from "react";
import type { FormEvent } from "react";
import { AlertCircle, CheckCircle2, FlaskConical, Globe, Plus, Radar, Sparkles, Trash2 } from "lucide-react";
import { api, message } from "./api";
import { AiStopButton } from "./AiStopButton";
import { adapterLabels, SourceTierBadge } from "./discoveryDisplay";
import { buildTopicStreamUrl, isHttpsSourceUrl, topicEngines } from "./sourceQuickAdd";
import type { TopicEngine } from "./sourceQuickAdd";
import type {
  LicensedAdapter,
  SourceAdapter,
  SourceProbeResult,
  SourceSuggestion,
  SourceTier,
} from "./types";

type TierFilter = "all" | "primary" | "authority_official" | "other";
type QuickTab = "sniff" | "topic";
type UrlAdapter = Exclude<SourceAdapter, LicensedAdapter | "tavily_search">;

type OnboardingSourcesProps = {
  domains: string[];
  sources: SourceSuggestion[];
  onSourcesChange: (updater: (prev: SourceSuggestion[]) => SourceSuggestion[]) => void;
  sourcePlan?: {
    preset_keywords: string[];
    exclude_keywords: string[];
    omitted_source_count: number;
    available_slots: number | null;
    candidate_limit: number;
    existing_count: number;
  };
  busy: boolean;
  suggestBusy: boolean;
  hasEnabledModels: boolean;
  onSuggestSources: () => Promise<void>;
  /** AI 寻源进行中时点击按钮即停止。 */
  onStopSuggest: () => void;
  presetKeywords: string[];
  selectedKeywords: string[];
  onKeywordsChange: (keywords: string[]) => void;
  onImportFile: (event: FormEvent<HTMLFormElement>) => void;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
};

type ProbeApiResponse = {
  candidate: {
    title: string;
    url: string;
    adapter: SourceAdapter;
    domain: string;
    probe: SourceProbeResult;
  };
  probe: SourceProbeResult;
};

const ORIGIN_LABELS: Record<string, string> = {
  feedback_discovered: "正向反馈发现",
  direction_derived: "方向自动派生",
  ai_recommended: "AI 探针寻源",
};

function tierGroupOf(source: SourceSuggestion): "primary" | "authority_official" | "other" {
  if (source.tier === "primary") return "primary";
  if (source.tier === "vendor" || source.tier === "search") return "other";
  return "authority_official";
}

export function OnboardingSources({
  domains,
  sources,
  onSourcesChange,
  sourcePlan,
  busy,
  suggestBusy,
  hasEnabledModels,
  onSuggestSources,
  onStopSuggest,
  presetKeywords,
  selectedKeywords,
  onKeywordsChange,
  onImportFile,
  onError,
  onNotice,
}: OnboardingSourcesProps) {
  const [domainFilter, setDomainFilter] = useState<string>("all");
  const [tierFilter, setTierFilter] = useState<TierFilter>("all");
  const [probingUrl, setProbingUrl] = useState<string>("");
  const [batchProbing, setBatchProbing] = useState(false);

  // 右侧工作台快速发现状态
  const [quickTab, setQuickTab] = useState<QuickTab>("sniff");
  const [sniffUrl, setSniffUrl] = useState("");
  const [sniffTitle, setSniffTitle] = useState("");
  const [sniffAdapter, setSniffAdapter] = useState<"auto" | UrlAdapter>("auto");
  const [sniffDomain, setSniffDomain] = useState(domains[0] || "");
  const [sniffKeywords, setSniffKeywords] = useState("");
  const [sniffBusy, setSniffBusy] = useState(false);
  const [sniffPreview, setSniffPreview] = useState<ProbeApiResponse["candidate"] | null>(null);

  const [topicQuery, setTopicQuery] = useState("");
  const [topicEngine, setTopicEngine] = useState<TopicEngine>("openalex");
  const [topicDomain, setTopicDomain] = useState(domains[0] || "");
  const [topicBusy, setTopicBusy] = useState(false);

  const [newKwInput, setNewKwInput] = useState("");

  const activeDomain = sniffDomain && domains.includes(sniffDomain) ? sniffDomain : (domains[0] || "未分类");
  const activeTopicDomain = topicDomain && domains.includes(topicDomain) ? topicDomain : (domains[0] || "未分类");
  const candidateLimit = sourcePlan?.candidate_limit ?? 30;
  const selectedSources = useMemo(() => sources.filter((s) => s.selected), [sources]);
  const exceedsCapacity = sourcePlan?.available_slots != null && selectedSources.length > sourcePlan.available_slots;

  const filteredSources = useMemo(
    () =>
      sources.filter((src) => {
        if (domainFilter !== "all" && src.domain !== domainFilter) return false;
        if (tierFilter !== "all" && tierGroupOf(src) !== tierFilter) return false;
        return true;
      }),
    [sources, domainFilter, tierFilter],
  );

  const tierSections = useMemo(() => {
    const groups: { key: "primary" | "authority_official" | "other"; title: string; subtitle: string; items: SourceSuggestion[] }[] = [
      {
        key: "primary",
        title: "一手研究源",
        subtitle: "顶刊目录、预印本与全学科课题骨干流",
        items: [],
      },
      {
        key: "authority_official",
        title: "圈内必读与官方工程信号",
        subtitle: "深度研究媒体、独立博客、标准组织与版本发布",
        items: [],
      },
      {
        key: "other",
        title: "参考口径与定向搜索",
        subtitle: "厂商口径与关键词搜索补充（默认不勾选，按需启用）",
        items: [],
      },
    ];
    const map = new Map(groups.map((g) => [g.key, g]));
    for (const src of filteredSources) {
      map.get(tierGroupOf(src))!.items.push(src);
    }
    return groups.filter((g) => g.items.length > 0);
  }, [filteredSources]);

  const tierCounts = useMemo(() => {
    const counts: Record<SourceTier, number> = { primary: 0, authority: 0, official: 0, vendor: 0, search: 0 };
    for (const s of selectedSources) {
      if (s.tier && s.tier in counts) counts[s.tier] += 1;
      else counts.official += 1;
    }
    return counts;
  }, [selectedSources]);

  const domainCoverage = useMemo(
    () =>
      domains.map((dom) => {
        const picked = selectedSources.filter((s) => s.domain === dom);
        const primaryCount = picked.filter((s) => s.tier === "primary").length;
        return { domain: dom, selectedCount: picked.length, primaryCount };
      }),
    [domains, selectedSources],
  );

  const probeSingleSource = async (source: SourceSuggestion) => {
    setProbingUrl(source.url);
    onError("");
    try {
      const res = await api<ProbeApiResponse>("/sources/probe", {
        method: "POST",
        timeoutMs: 30000,
        body: JSON.stringify({
          url: source.url,
          adapter: source.adapter,
          domain: source.domain,
          title: source.title,
          web_list: source.web_list,
        }),
      });
      onSourcesChange((prev) => {
        const mapped = prev.map((item) => {
          if (item.url !== source.url) return item;
          const resolvedUrl = res.probe.ok && res.probe.resolved_url ? res.probe.resolved_url : item.url;
          const resolvedAdapter = res.probe.ok && res.probe.resolved_adapter ? res.probe.resolved_adapter : item.adapter;
          return { ...item, url: resolvedUrl, adapter: resolvedAdapter, probe: res.probe };
        });
        const byUrl = new Map<string, SourceSuggestion>();
        for (const item of mapped) {
          const existing = byUrl.get(item.url);
          byUrl.set(item.url, existing ? { ...existing, ...item, selected: existing.selected || item.selected } : item);
        }
        return Array.from(byUrl.values());
      });
      if (res.probe.ok) {
        onNotice(`「${source.title}」探针通过：实测拉取 ${res.probe.item_count} 条更新。`);
      } else {
        onError(`「${source.title}」探测未通过：${res.probe.error || "暂无可用条目"}`);
      }
    } catch (err) {
      onError(message(err));
    } finally {
      setProbingUrl("");
    }
  };

  const probeVisibleBatch = async () => {
    const targets = filteredSources.filter((s) => s.adapter !== "tavily_search").slice(0, 20);
    if (!targets.length) {
      onError("当前视图没有可探测的公开订阅源。");
      return;
    }
    setBatchProbing(true);
    onError("");
    onNotice("");
    try {
      const res = await api<{ results: SourceSuggestion[] }>("/sources/probe", {
        method: "POST",
        timeoutMs: 90000,
        body: JSON.stringify({ sources: targets }),
      });
      const byOldUrl = new Map<string, SourceSuggestion>();
      targets.forEach((orig, idx) => {
        if (res.results[idx]) byOldUrl.set(orig.url, res.results[idx]);
      });
      let okCount = 0;
      let failCount = 0;
      for (const probed of res.results) {
        if (probed.probe?.ok) okCount += 1;
        else failCount += 1;
      }
      onSourcesChange((prev) => {
        const mapped = prev.map((item) => {
          const hit = byOldUrl.get(item.url);
          return hit ? { ...item, ...hit } : item;
        });
        const byUrl = new Map<string, SourceSuggestion>();
        for (const item of mapped) {
          const existing = byUrl.get(item.url);
          byUrl.set(item.url, existing ? { ...existing, ...item, selected: existing.selected || item.selected } : item);
        }
        return Array.from(byUrl.values());
      });
      onNotice(`批量探针完成：${okCount} 个实测可达并已加载真实样本${failCount ? `，${failCount} 个探测失败` : ""}。`);
    } catch (err) {
      onError(message(err));
    } finally {
      setBatchProbing(false);
    }
  };

  const runSniff = async () => {
    const rawUrl = sniffUrl.trim();
    if (!isHttpsSourceUrl(rawUrl)) {
      onError("请输入公开 HTTPS 网址。研究关键词请用「按课题订阅」。");
      return;
    }
    setSniffBusy(true);
    onError("");
    onNotice("");
    try {
      const res = await api<ProbeApiResponse>("/sources/probe", {
        method: "POST",
        timeoutMs: 30000,
        body: JSON.stringify({
          url: rawUrl,
          adapter: sniffAdapter,
          domain: activeDomain,
          title: sniffTitle.trim(),
        }),
      });
      setSniffPreview(res.candidate);
      if (!res.probe.ok) {
        onError(res.probe.error || "这个网址暂未返回条目，请核对地址。");
      } else {
        onNotice(`已识别为 ${adapterLabels[res.candidate.adapter]}，读到 ${res.probe.item_count} 条更新。`);
      }
    } catch (err) {
      onError(message(err));
    } finally {
      setSniffBusy(false);
    }
  };

  const commitSniffedSource = () => {
    const verified = sniffPreview?.probe.ok ? sniffPreview : null;
    const adapter = verified?.adapter ?? (sniffAdapter !== "auto" ? sniffAdapter : null);
    const finalUrl = (verified?.url || sniffUrl).trim();
    if (!adapter || !isHttpsSourceUrl(finalUrl)) {
      onError("请先识别网址并预览条目，或指定已知的采集方式。");
      return;
    }
    if (sources.length >= candidateLimit) {
      onError(`候选列表最多容纳 ${candidateLimit} 项，请先移除无需保留的来源。`);
      return;
    }
    if (sources.some((s) => s.url === finalUrl)) {
      onError("该知识源地址已在候选列表中。");
      return;
    }
    const title = sniffTitle.trim() || verified?.title || finalUrl;
    const kws = sniffKeywords.split(/[、，,\n]+/).map((s) => s.trim()).filter(Boolean);
    const isTopic = adapter === "openalex" || adapter === "pubmed_eutils";
    const probe = sniffPreview && sniffPreview.domain !== activeDomain
      ? { ...sniffPreview.probe, fit_score: null }
      : sniffPreview?.probe;
    onSourcesChange((prev) => [
      {
        id: `manual-${Date.now()}`,
        title,
        url: finalUrl,
        domain: activeDomain,
        adapter,
        interval_hours: 24,
        keywords: kws,
        tier: isTopic || adapter === "academic_arxiv" ? "primary" : "authority",
        source_kind: isTopic ? "topic" : adapter === "academic_arxiv" ? "preprint" : adapter === "git_releases" ? "release" : "blog",
        reason: verified ? "手动添加，已预览来源条目" : "用户手动补充",
        selected: true,
        origin: "manual",
        probe,
      },
      ...prev,
    ]);
    setSniffUrl("");
    setSniffTitle("");
    setSniffKeywords("");
    setSniffPreview(null);
    onNotice(`已将「${title}」加入待确认来源列表。`);
  };

  const generateTopicStream = async (domainOverride?: string, queryOverride?: string) => {
    const targetDomain = domainOverride || activeTopicDomain;
    const q = (queryOverride ?? topicQuery).trim() || targetDomain;
    if (sources.length >= candidateLimit) {
      onError(`候选列表最多容纳 ${candidateLimit} 项，请先移除无需保留的来源。`);
      return;
    }
    const spec = buildTopicStreamUrl(topicEngine, q);
    if (!isHttpsSourceUrl(spec.url)) {
      onError("请缩短课题检索词。");
      return;
    }
    if (sources.some((s) => s.url === spec.url)) {
      onError("该课题检索流已在候选列表中。");
      return;
    }
    setTopicBusy(true);
    onError("");
    onNotice("");
    try {
      const res = await api<ProbeApiResponse>("/sources/probe", {
        method: "POST",
        timeoutMs: 30000,
        body: JSON.stringify({
          url: spec.url,
          adapter: spec.adapter,
          domain: targetDomain,
          title: spec.title,
        }),
      });
      onSourcesChange((prev) => [
        {
          id: `topic-${topicEngine}-${Date.now()}`,
          title: spec.title,
          url: res.probe.resolved_url || spec.url,
          domain: targetDomain,
          adapter: spec.adapter,
          interval_hours: 24,
          keywords: [],
          tier: "primary",
          source_kind: "topic",
          reason: spec.reason,
          selected: res.probe.ok,
          origin: "direction_derived",
          probe: res.probe,
        },
        ...prev,
      ]);
      if (res.probe.ok) {
        onNotice(`已生成并验真「${spec.title}」，拉取到 ${res.probe.item_count} 条近期文献。`);
        if (!queryOverride) setTopicQuery("");
      } else {
        onError(`课题流「${spec.title}」暂未探测到匹配文献（${res.probe.error || "可调整关键词后重试"}），已加入列表供手动核对。`);
      }
    } catch (err) {
      onError(message(err));
    } finally {
      setTopicBusy(false);
    }
  };

  const disabled = busy || suggestBusy || batchProbing;

  return (
    <div className="onb-src-layout">
      <section className="onb-src-main" aria-label="候选高价值知识源列表">
        <div className="onb-src-toolbar">
          <div className="onb-src-actions-top">
            <button type="button" className="onb-primary" disabled={disabled || !filteredSources.length}
              onClick={() => void probeVisibleBatch()}>
              <Radar size={16} aria-hidden="true" />
              {batchProbing ? "探针验真中…" : "验真当前候选并预览样本"}
            </button>
            <AiStopButton
              busy={suggestBusy}
              busyLabel="AI 寻源并验真中…"
              onStop={onStopSuggest}
              onClick={() => void onSuggestSources()}
              disabled={disabled || !hasEnabledModels || sources.length >= candidateLimit}
              icon={<Sparkles size={16} aria-hidden="true" />}
            >
              AI 探针寻源（自动剔除失效链接）
            </AiStopButton>
          </div>

          <div className="onb-src-filters">
            <div className="onb-chiprow" role="group" aria-label="按关注领域筛选">
              <button type="button" className={domainFilter === "all" ? "onb-chip active" : "onb-chip"}
                onClick={() => setDomainFilter("all")}>
                全部领域 ({sources.length})
              </button>
              {domains.map((dom) => {
                const count = sources.filter((s) => s.domain === dom).length;
                return (
                  <button key={dom} type="button"
                    className={domainFilter === dom ? "onb-chip active" : "onb-chip"}
                    onClick={() => setDomainFilter(dom)}>
                    {dom} ({count})
                  </button>
                );
              })}
            </div>
            <div className="onb-chiprow" role="group" aria-label="按价值层级筛选">
              {([
                ["all", "全部层级"],
                ["primary", "一手研究"],
                ["authority_official", "必读与官方"],
                ["other", "参考与搜索"],
              ] as const).map(([key, label]) => (
                <button key={key} type="button"
                  className={tierFilter === key ? "onb-chip active" : "onb-chip"}
                  onClick={() => setTierFilter(key)}>
                  {label}
                </button>
              ))}
            </div>
          </div>
        </div>

        {Boolean(sourcePlan?.omitted_source_count) && (
          <p className="onb-muted">受本次确认上限或工作区容量限制，还有 {sourcePlan?.omitted_source_count} 个目录候选未列出。</p>
        )}
        {exceedsCapacity && (
          <p className="onb-error" role="alert">工作区还能添加 {sourcePlan?.available_slots} 个来源，请取消部分勾选后再确认。</p>
        )}

        {!filteredSources.length ? (
          <div className="onb-src-empty">
            <p className="onb-empty">
              {sources.length
                ? "当前筛选条件下没有候选来源，可切换筛选条件或在右侧快速发现新来源。"
                : "当前主题尚未生成候选来源。可在右侧粘贴网址自动嗅探，或按课题一键生成 OpenAlex/PubMed 学术流。"}
            </p>
          </div>
        ) : (
          <div className="onb-src-scroll" aria-label="候选信源滚动列表">
          {tierSections.map((section) => {
            const allChecked = section.items.every((item) => item.selected);
            return (
              <section key={section.key} className="onb-tier-section">
                <header className="onb-tier-head">
                  <div>
                    <h2>{section.title}</h2>
                    <p>{section.subtitle}</p>
                  </div>
                  <button type="button" className="onb-tier-toggle" disabled={disabled}
                    onClick={() => {
                      const urls = new Set(section.items.map((item) => item.url));
                      onSourcesChange((prev) =>
                        prev.map((item) => (urls.has(item.url) ? { ...item, selected: !allChecked } : item)),
                      );
                    }}>
                    {allChecked ? "取消本组" : "全选本组"} ({section.items.filter((i) => i.selected).length}/{section.items.length})
                  </button>
                </header>

                <div className="onb-sourcelist">
                  {section.items.map((source) => {
                    const probingThis = probingUrl === source.url;
                    const originTag = ORIGIN_LABELS[source.origin || ""];
                    return (
                      <article key={source.url} className={source.selected ? "onb-sourceitem checked" : "onb-sourceitem"}>
                        <div className="onb-sourceitem-top">
                          <label className="onb-sourcecheck">
                            <input type="checkbox" checked={source.selected} disabled={disabled}
                              onChange={(event) => {
                                const selected = event.target.checked;
                                onSourcesChange((current) =>
                                  current.map((item) => (item.url === source.url ? { ...item, selected } : item)),
                                );
                              }} />
                            <strong>{source.title}</strong>
                          </label>
                          <div className="onb-sourcebadges">
                            <SourceTierBadge tier={source.tier} kind={source.source_kind} />
                            {source.probe && (
                              <span className={source.probe.ok ? "onb-probe-pill ok" : "onb-probe-pill fail"}>
                                {source.probe.ok ? (
                                  <>
                                    <CheckCircle2 size={13} aria-hidden="true" />
                                    {source.probe.item_count > 0 ? `实测 ${source.probe.item_count} 条` : "已就绪"}
                                  </>
                                ) : (
                                  <>
                                    <AlertCircle size={13} aria-hidden="true" /> 探测失败
                                  </>
                                )}
                              </span>
                            )}
                          </div>
                        </div>

                        <div className="onb-sourcemeta">
                          <span>{source.domain}</span>
                          <span>
                            {source.url.startsWith("https://news.google.com/rss/search?")
                              ? "Google 新闻聚合"
                              : source.adapter === "tavily_search"
                                ? "Tavily · 需搜索额度"
                                : adapterLabels[source.adapter]}
                          </span>
                          {originTag && <span className="onb-origin-tag">{originTag}</span>}
                          {source.probe?.latest_published_at && (
                            <span className="onb-muted">
                              {source.adapter === "openalex" ? "来源日期" : "最新更新"} {source.probe.latest_published_at.slice(0, 10)}
                            </span>
                          )}
                        </div>

                        {source.reason && <p className="onb-sourcereason">{source.reason}</p>}

                        {source.probe?.ok && Boolean(source.probe.sample_titles?.length) && (
                          <div className="onb-probe-samples" aria-label="近期实测样本">
                            <small>近期更新样本：</small>
                            <ul>
                              {source.probe.sample_titles!.slice(0, 3).map((sample, idx) => (
                                <li key={`${sample.title}-${idx}`}>{sample.title}</li>
                              ))}
                            </ul>
                          </div>
                        )}
                        {source.probe && !source.probe.ok && source.probe.error && (
                          <p className="onb-probe-err">{source.probe.error}</p>
                        )}

                        <div className="onb-sourceitem-foot">
                          {source.adapter !== "tavily_search" && (
                            <button type="button" className="onb-linkbtn" disabled={disabled || probingThis}
                              onClick={() => void probeSingleSource(source)}>
                              <Radar size={14} aria-hidden="true" />
                              {probingThis ? "探测中…" : source.probe ? "重测样本" : "试采预览"}
                            </button>
                          )}
                          <details className="onb-source-options">
                            <summary>地址与过滤</summary>
                            <p className="onb-sourceurl">{source.url}</p>
                            <label>
                              可选过滤词（留空接收全部更新；填写后仅保留标题或摘要命中任一词的条目）
                              <input maxLength={1000} key={(source.keywords || []).join("、")}
                                defaultValue={(source.keywords || []).join("、")}
                                placeholder="留空可接收此来源的全部更新"
                                onBlur={(event) => {
                                  const keywords = event.target.value.split(/[、，,]/)
                                    .map((word) => word.trim()).filter(Boolean);
                                  onSourcesChange((current) =>
                                    current.map((item) => (item.url === source.url ? { ...item, keywords } : item)),
                                  );
                                }} />
                            </label>
                          </details>
                          <button type="button" className="onb-linkbtn danger" disabled={disabled}
                            aria-label="移除此来源" title="移除此来源"
                            onClick={() =>
                              onSourcesChange((current) => current.filter((item) => item.url !== source.url))
                            }>
                            <Trash2 size={14} aria-hidden="true" />
                          </button>
                        </div>
                      </article>
                    );
                  })}
                </div>
              </section>
            );
          })}
          </div>
        )}

        <details className="onb-optional">
          <summary>优先关注关键词与本机资料导入 <span>选填</span></summary>
          <div className="onb-optional-content">
            <div className="onb-keyword-options">
              <h3>优先关注的关键词</h3>
              <div className="onb-chiprow">
                {presetKeywords.map((word) => {
                  const picked = selectedKeywords.includes(word);
                  return (
                    <button key={word} type="button" aria-pressed={picked}
                      className={picked ? "onb-chip active" : "onb-chip"}
                      onClick={() => onKeywordsChange(picked
                        ? selectedKeywords.filter((item) => item !== word)
                        : [...selectedKeywords, word])}>
                      {word}
                    </button>
                  );
                })}
              </div>
              <div className="onb-inlinebtns">
                <input aria-label="自定义关注关键词" value={newKwInput}
                  maxLength={100} onChange={(event) => setNewKwInput(event.target.value)}
                  placeholder="自定义关注关键词" />
                <button type="button" disabled={!newKwInput.trim()} onClick={() => {
                  onKeywordsChange([...new Set([...selectedKeywords, newKwInput.trim()])]);
                  setNewKwInput("");
                }}>加入关键词</button>
              </div>
            </div>

            <hr className="onb-divider" />
            <h3>导入本机资料</h3>
            <p className="onb-muted">
              导入网页、Markdown、PDF、Word 等资料，原文件保留在本机库供后续核对。
            </p>
            <form onSubmit={onImportFile} className="onb-fields">
              <fieldset disabled={busy}>
                <label>
                  本机文件
                  <input required name="file" type="file" accept=".pdf,.md,.txt,.rst,.adoc,.docx,.html,.htm" />
                </label>
                <div className="onb-grid">
                  <label>
                    资料标题
                    <input name="title" maxLength={300} placeholder="默认使用文件名" />
                  </label>
                  <label>
                    所属领域
                    <select required name="domain" defaultValue={domains[0] ?? ""}>
                      {domains.map((d) => <option key={d}>{d}</option>)}
                    </select>
                  </label>
                </div>
                <button type="submit" className="onb-primary">
                  {busy ? "正在处理…" : "导入本机知识库"}
                </button>
              </fieldset>
            </form>
          </div>
        </details>
      </section>

      <aside className="onb-src-aside" aria-label="质量构成与快速寻源工作台">
        <div className="onb-aside-card">
          <div className="onb-aside-head">
            <strong>已选 {selectedSources.length} 个来源</strong>
            <span>
              候选 {sources.length}/{candidateLimit}
              {sourcePlan?.existing_count ? ` · 已登记 ${sourcePlan.existing_count}` : ""}
            </span>
          </div>
          <div className="onb-tier-matrix" aria-label="价值层级构成">
            <div><strong>{tierCounts.primary}</strong><span>一手研究</span></div>
            <div><strong>{tierCounts.authority}</strong><span>圈内必读</span></div>
            <div><strong>{tierCounts.official}</strong><span>官方工程</span></div>
            <div><strong>{tierCounts.vendor + tierCounts.search}</strong><span>参考/搜索</span></div>
          </div>

          <div className="onb-coverage-list" aria-label="领域覆盖检查">
            {domainCoverage.map((item) => (
              <div key={item.domain} className="onb-coverage-row">
                <div>
                  <strong>{item.domain}</strong>
                  <small>
                    {item.selectedCount === 0
                      ? "未选任何来源"
                      : item.primaryCount === 0
                        ? `已选 ${item.selectedCount} 个（缺一手研究）`
                        : `已选 ${item.selectedCount} 个 · 含 ${item.primaryCount} 个一手`}
                  </small>
                </div>
                {(item.selectedCount === 0 || item.primaryCount === 0) && (
                  <button type="button" disabled={disabled || topicBusy}
                    onClick={() => void generateTopicStream(item.domain, item.domain)}>
                    补学术流
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>

        <div className="onb-aside-card">
          <div className="onb-quick-tabs" role="tablist" aria-label="快速添加高价值来源">
            <button type="button" role="tab" aria-selected={quickTab === "sniff"}
              disabled={sniffBusy || topicBusy}
              className={quickTab === "sniff" ? "active" : ""}
              onClick={() => setQuickTab("sniff")}>
              <Globe size={15} aria-hidden="true" /> 网址 / RSS
            </button>
            <button type="button" role="tab" aria-selected={quickTab === "topic"}
              disabled={sniffBusy || topicBusy}
              className={quickTab === "topic" ? "active" : ""}
              onClick={() => setQuickTab("topic")}>
              <FlaskConical size={15} aria-hidden="true" /> 按课题订阅
            </button>
          </div>

          {quickTab === "sniff" ? (
            <div className="onb-quick-body onb-fields">
              <p className="onb-muted">可直接粘贴 RSS / Atom 订阅地址，也可粘贴期刊页、博客或 GitHub 仓库网址。</p>
              <label>
                公开 HTTPS 网址或订阅地址
                <input type="url" value={sniffUrl} disabled={sniffBusy}
                  onChange={(e) => {
                    setSniffUrl(e.target.value);
                    setSniffPreview(null);
                  }}
                  placeholder="例如 https://www.rfc-editor.org/rfcrss.xml" />
              </label>
              <div className="onb-grid">
                <label>
                  收录到
                  <select value={activeDomain}
                    disabled={sniffBusy || domains.length < 2} onChange={(e) => setSniffDomain(e.target.value)}>
                    {(domains.length ? domains : [activeDomain]).map((d) => <option key={d} value={d}>{d}</option>)}
                  </select>
                  <small>决定更新归到哪个关注主题。</small>
                </label>
                <label>
                  采集方式
                  <select value={sniffAdapter} disabled={sniffBusy} onChange={(e) => {
                    setSniffAdapter(e.target.value as "auto" | UrlAdapter);
                    setSniffPreview(null);
                  }}>
                    <option value="auto">自动识别（推荐）</option>
                    <option value="rss">RSS / Atom</option>
                    <option value="openalex">OpenAlex 学术</option>
                    <option value="pubmed_eutils">PubMed 文献</option>
                    <option value="academic_arxiv">arXiv</option>
                    <option value="git_releases">GitHub Releases</option>
                    <option value="web">网页列表监控</option>
                  </select>
                  <small>保持自动即可。已知是 RSS 时可直接指定。</small>
                </label>
              </div>
              <details className="onb-source-options">
                <summary>名称和过滤词（选填）</summary>
                <label>
                  来源名称
                  <input value={sniffTitle} disabled={sniffBusy} onChange={(e) => setSniffTitle(e.target.value)}
                    placeholder={sniffPreview?.probe.ok ? sniffPreview.title : "留空时使用识别到的名称"} />
                </label>
                <label>
                  采集过滤词
                  <input value={sniffKeywords} onChange={(e) => setSniffKeywords(e.target.value)}
                    placeholder="例如 RDMA，拥塞控制" />
                  <small>标题或摘要命中任一词才收录。留空接收全部条目。</small>
                </label>
              </details>
              <div className="onb-inlinebtns">
                <button type="button" disabled={disabled || sniffBusy || !isHttpsSourceUrl(sniffUrl)}
                  onClick={() => void runSniff()}>
                  <Radar size={15} aria-hidden="true" />
                  {sniffBusy ? "识别中…" : "识别并预览"}
                </button>
                <button type="button" className="onb-primary"
                  disabled={disabled || sniffBusy || !isHttpsSourceUrl(sniffUrl) || (sniffAdapter === "auto" && !sniffPreview?.probe.ok)}
                  onClick={commitSniffedSource}>
                  <Plus size={15} aria-hidden="true" /> 加入候选
                </button>
              </div>
              {sniffPreview && (
                <div className="onb-probe-samples" style={{ marginTop: 10 }}>
                  <strong>
                    {sniffPreview.probe.ok
                      ? `✓ ${adapterLabels[sniffPreview.adapter]} · 实测 ${sniffPreview.probe.item_count} 条`
                      : `✗ ${sniffPreview.probe.error || "嗅探失败"}`}
                  </strong>
                  {sniffPreview.probe.sample_titles?.length ? (
                    <ul>
                      {sniffPreview.probe.sample_titles.map((sample, idx) => (
                        <li key={`${sample.title}-${idx}`}>{sample.title}</li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              )}
            </div>
          ) : (
            <div className="onb-quick-body onb-fields">
              <p className="onb-muted">没有固定网址时，输入想持续追踪的课题。预览匹配论文后加入候选，无需 API Key。</p>
              <label>
                课题或技术关键词
                <input value={topicQuery} disabled={topicBusy} onChange={(e) => setTopicQuery(e.target.value)}
                  placeholder="例如数据中心 RDMA 拥塞控制" />
              </label>
              <div className="onb-grid">
                <label>
                  文献数据库
                  <select value={topicEngine} disabled={topicBusy} onChange={(e) => setTopicEngine(e.target.value as TopicEngine)}>
                    {topicEngines.map((engine) => <option key={engine.id} value={engine.id}>{engine.title}</option>)}
                  </select>
                </label>
                <label>
                  归属领域
                  <select value={activeTopicDomain} disabled={topicBusy} onChange={(e) => setTopicDomain(e.target.value)}>
                    {domains.map((d) => <option key={d} value={d}>{d}</option>)}
                  </select>
                </label>
              </div>
              <button type="button" className="onb-primary"
                disabled={disabled || topicBusy || !topicQuery.trim()}
                onClick={() => void generateTopicStream()}>
                <Plus size={15} aria-hidden="true" />
                {topicBusy ? "预览文献中…" : "预览并加入候选"}
              </button>
            </div>
          )}
          <p className="onb-muted onb-source-license-hint">需要 Key 的专业数据库可在设置的「知识源」中配置。</p>
        </div>
      </aside>
    </div>
  );
}
