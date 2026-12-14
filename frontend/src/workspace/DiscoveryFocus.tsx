import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ArrowUpRight, BookmarkPlus, HelpCircle, Layers, Pin, PinOff, Radar, Tag, Trash2, X } from "lucide-react";
import { api, message } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { DigKeywordsModal } from "./DigKeywordsModal";
import { KeepTopicsModal } from "./TopicTagsModal";
import { TechnicalReadingAction } from "./TechnicalReading";
import type { DeepIntelFinding, DomainBranch, Item, QuestionProbe } from "./types";
import { Card, Empty, StatusPill } from "./ui";

type FocusReview = {
  top_misses: { query: string; domain: string; origin: string; count: number }[];
  cold_branches: { id: string; domain: string; name: string; suggestion: string }[];
  probe_stats: { active: number; satisfied: number; insufficient: number };
};

// 影响徽章四档：v5-badge 色调 + 文案
const IMPACT: Record<DeepIntelFinding["impact"], [tone: string, label: string]> = {
  new_evidence: ["mica", "新证据"],
  gap_fill: ["info", "填补缺口"],
  data_update: ["neutral", "数据更新"],
  counter_evidence: ["warn", "反例/纠偏"],
};

export function DiscoveryFocus({
  tab, domains, items, refreshKey, onChanged,
}: {
  tab: "domains" | "probes";
  domains: string[];
  items: Item[];
  refreshKey: number;
  onChanged: () => void;
}) {
  const [branches, setBranches] = useState<DomainBranch[]>([]);
  const [deepFindings, setDeepFindings] = useState<DeepIntelFinding[]>([]);
  const [keepTarget, setKeepTarget] = useState<DeepIntelFinding | null>(null);
  const [huntingTarget, setHuntingTarget] = useState("");
  const [selectedTarget, setSelectedTarget] = useState("");
  const [keywordTarget, setKeywordTarget] = useState<DomainBranch | null>(null);
  const huntOp = useRef<AiOperation | null>(null);
  const [questions, setQuestions] = useState<QuestionProbe[]>([]);
  const [focusReview, setFocusReview] = useState<FocusReview | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [showBaseline, setShowBaseline] = useState(false);

  // 分支与基线表单
  const [branchDomain, setBranchDomain] = useState(domains[0] || "");
  const [branchName, setBranchName] = useState("");
  const [baseItemId, setBaseItemId] = useState("");
  const [baseCond, setBaseCond] = useState("");
  const [baseHasVer, setBaseHasVer] = useState(false);
  const [baseVerTag, setBaseVerTag] = useState("");
  const [newerItemId, setNewerItemId] = useState("");
  const [newerVerTag, setNewerVerTag] = useState("");

  const [focusDomain, setFocusDomain] = useState(domains[0] || "");

  // 新建问题追踪
  const [qText, setQText] = useState("");
  const [qKeyword, setQKeyword] = useState("");

  const loadAll = (signal?: AbortSignal) => {
    setError("");
    const requests = tab === "domains"
      ? [
          api<{ branches: DomainBranch[] }>("/domains/branches", { signal }).then((r) => setBranches(r.branches)),
          api<{ findings: DeepIntelFinding[] }>("/deep-intel?target_type=branch", { signal }).then((r) => setDeepFindings(r.findings)),
        ]
      : [
          api<{ questions: QuestionProbe[] }>("/questions", { signal }).then((r) => setQuestions(r.questions)),
          api<{ review: FocusReview | null }>("/focus-reviews/latest", { signal }).then((r) => setFocusReview(r.review)),
          api<{ findings: DeepIntelFinding[] }>("/deep-intel?target_type=question", { signal }).then((r) => setDeepFindings(r.findings)),
        ];
    void Promise.all(requests).catch((e) => {
      if (!signal?.aborted) setError(message(e));
    });
  };

  useEffect(() => {
    setSelectedTarget(""); // 证据按 tab 各自加载，跨 tab 的选中不带过去
  }, [tab]);

  useEffect(() => {
    const controller = new AbortController();
    loadAll(controller.signal);
    return () => controller.abort();
  }, [tab, refreshKey]);

  const keepFinding = async (finding: DeepIntelFinding, topics: string[]) => {
    const res = await api<{ kept_item_id?: string; item?: { id: string } }>(
      `/deep-intel/${encodeURIComponent(finding.id)}/keep`,
      { method: "POST", body: JSON.stringify({ topics }) },
    );
    const itemId = res.kept_item_id || res.item?.id || "";
    setKeepTarget(null);
    setNotice(`已暂存「${finding.title}」${itemId ? "，可点击「阅读正文」在伴读工作台精读。" : "。"}`);
    loadAll();
    onChanged();
  };

  const createBaseline = async (e: FormEvent) => {
    e.preventDefault();
    const first = items.find((i) => i.id === baseItemId);
    if (!first) {
      setError("请选择已核对摘录的基线资料");
      return;
    }
    const newer = newerItemId ? items.find((i) => i.id === newerItemId) : null;
    setBusy("baseline");
    setError("");
    try {
      const res = await api<{ versioned_diff_created: boolean }>("/knowledge/baseline", {
        method: "POST",
        body: JSON.stringify({
          domain: branchDomain || domains[0] || first.domain,
          branch: branchName,
          item_id: first.id,
          item_revision_id: first.revision_id,
          conditions: baseCond || "基线期现状整理",
          request_id: crypto.randomUUID(),
          has_explicit_version: baseHasVer,
          version_tag: baseVerTag,
          newer_item_id: newer?.id || "",
          newer_item_revision_id: newer?.revision_id || "",
          newer_version_tag: newerVerTag,
        }),
      });
      setNotice(
        res.versioned_diff_created
          ? "已建立领域现状基线并生成带版本 90 天变化 Diff。"
          : "已建立领域现状基线（未伪造无版本号历史 Diff）。",
      );
      setBranchName("");
      setShowBaseline(false);
      onChanged();
      loadAll();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy("");
    }
  };

  const runHunt = async (targetType: "branch" | "question", targetId: string, scope?: "featured") => {
    setHuntingTarget(scope === "featured" ? "featured" : targetId);
    setSelectedTarget(scope === "featured" ? "" : targetId); // 深挖结果落在右栏当前专题
    setError("");
    setNotice("");
    const op = newAiOperation();
    huntOp.current = op;
    try {
      const res = await api<{ status?: string; found?: number; total_found?: number; scanned?: number; message?: string }>(
        "/deep-intel/run",
        {
          method: "POST",
          body: JSON.stringify(
            scope === "featured"
              ? { scope: "featured" }
              : { target_type: targetType, target_id: targetId },
          ),
          // 一次深挖要串行跑多条检索再等模型精筛，120s 会先于后台超时
          timeoutMs: 300000,
          signal: op.controller.signal,
          operation: op.operation,
        },
      );
      if (res.status === "no_channel") {
        setError(res.message || "未配置可用联网搜索或学术引擎，无法执行定向深挖。");
      } else if (scope === "featured") {
        setNotice(`已完成 ${res.scanned ?? 0} 个重点专题定向深挖，发现 ${res.total_found ?? 0} 条高价值增量证据。`);
      } else if ((res.found ?? 0) > 0) {
        setNotice(`定向深挖新增 ${res.found} 条高价值增量证据。`);
      } else {
        setNotice(res.message || "本轮深挖无实质新证据增量，已静默跳过。");
      }
      loadAll();
    } catch (e) {
      // 用户点了停止：已完成的专题结果保留，只是不再继续往下挖。
      if (isStopped(op)) setNotice("已停止定向深挖。");
      else setError(message(e));
    } finally {
      if (huntOp.current === op) huntOp.current = null;
      setHuntingTarget("");
    }
  };

  // 证据面板两 tab 共用：右栏只出选中专题的证据，没有就明说无证据，不回落到其它专题
  const findings = deepFindings.filter((f) => f.status !== "dismissed");
  // 钉住的重点专题置顶；稳定排序保持组内原序
  const sortedBranches = [...branches].sort((a, b) => Number(b.locked) - Number(a.locked));
  const huntingTitle = huntingTarget === "featured"
    ? "重点专题"
    : branches.find((b) => b.id === huntingTarget)?.name ?? questions.find((q) => q.id === huntingTarget)?.text;
  const findingGroups = new Map<string, DeepIntelFinding[]>();
  for (const f of findings) findingGroups.set(f.target_id, [...(findingGroups.get(f.target_id) ?? []), f]);
  // 未选专题时默认落第一个专题（钉住优先），右栏不空屏
  const effectiveTarget = selectedTarget || (tab === "domains" ? sortedBranches[0]?.id ?? "" : "");
  const selectedGroup = findingGroups.get(effectiveTarget);
  const shownGroups = selectedGroup ? [selectedGroup] : [];
  const selectedId = selectedGroup?.[0].target_id;
  // 左侧专题行：点选切换右栏证据，有证据的标出条数
  const topicPick = (id: string) => ({
    type: "button" as const,
    className: `workspace-fill discovery-topic${selectedId === id ? " active" : ""}`,
    "aria-pressed": selectedId === id,
    onClick: () => setSelectedTarget(id),
  });
  const topicCount = (id: string) => (
    findingGroups.has(id) ? <span className="v5-badge mica">证据 {findingGroups.get(id)!.length}</span> : null
  );
  const evidenceCard = Boolean(effectiveTarget) && (
    <Card
      title="深挖证据"
      icon={Radar}
      action={
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          {selectedGroup && <span className="v5-badge mica">{shownGroups[0].length}</span>}
          {huntingTitle && (
            <span className="discovery-dig-running">
              <span className="ai-spin" aria-hidden="true"><Radar size={13} /></span>
              深挖中 · {huntingTitle}
            </span>
          )}
        </div>
      }
    >
      {selectedGroup ? shownGroups.map((group) => (
        <section key={group[0].target_id} className="discovery-dig-group">
          <h3 className="discovery-dig-head">
            {group[0].domain} / {group[0].target_title}
            <small> · {group.length} 条</small>
          </h3>
          {group.map((f) => {
            // 主机名 chip 顶替平台名，source 形如「arXiv / OpenAI」时只留其后的发布方
            const host = f.url ? new URL(f.url).hostname.replace(/^www\./, "") : "";
            const slash = f.source.indexOf(" / ");
            const publisher = host && slash >= 0 ? f.source.slice(slash + 3) : f.source;
            const meta = [publisher, f.published_at && `发布 ${f.published_at.slice(0, 10)}`].filter(Boolean).join(" · ");
            const [tone, label] = IMPACT[f.impact];
            return (
              <article key={f.id} className={f.status === "kept" ? "discovery-evidence is-kept" : "discovery-evidence"}>
                <div className="discovery-evidence-meta">
                  <span className={`v5-badge ${tone}`}>{label}</span>
                  {host && (
                    <a className="discovery-src" href={f.url} target="_blank" rel="noreferrer" title="打开原件">
                      <span>{host}</span>
                      <ArrowUpRight size={12} aria-hidden="true" />
                    </a>
                  )}
                  {meta && <span>{meta}</span>}
                </div>
                <a className="discovery-evidence-title" href={f.url} target="_blank" rel="noreferrer">
                  {f.title}
                </a>
                {f.key_params && <p><b>参数：</b>{f.key_params}</p>}
                <p>{f.summary}</p>
                <p className="discovery-evidence-value">
                  关联价值：{f.why_relevant} {f.suggested_action ? `· 建议：${f.suggested_action}` : ""}
                </p>
                <div className="discovery-evidence-actions">
                  {f.status === "kept" ? (
                    <>
                      <StatusPill tone="ok">已存资料</StatusPill>
                      {f.kept_item_id && (
                        <TechnicalReadingAction targetType="item" targetId={f.kept_item_id} label="阅读正文" className="workspace-btn" />
                      )}
                    </>
                  ) : (
                    <>
                      <button type="button" className="workspace-primary" onClick={() => setKeepTarget(f)}>
                        <BookmarkPlus size={14} /> 暂存资料
                      </button>
                      <button
                        type="button"
                        className="workspace-icon"
                        title="忽略"
                        onClick={async () => {
                          await api(`/deep-intel/${encodeURIComponent(f.id)}/dismiss`, { method: "POST", body: JSON.stringify({}) });
                          loadAll();
                        }}
                      >
                        <X size={14} />
                      </button>
                    </>
                  )}
                </div>
              </article>
            );
          })}
        </section>
      )) : (
        <p className="discovery-dig-empty">该专题暂无深挖证据。</p>
      )}
    </Card>
  );

  const reviewedItems = items.filter((i) => i.status === "excerpt_reviewed");

  return (
    <>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      {tab === "domains" && (
        <div className="discovery-access-grid">
          <Card title="领域分支与专题深挖" icon={Layers} className="discovery-source-list" action={
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <AiStopButton
                className="workspace-primary"
                busy={huntingTarget === "featured"}
                busyLabel="深挖中…"
                onStop={() => stopAiOperation(huntOp.current)}
                onClick={() => void runHunt("branch", "", "featured")}
                disabled={Boolean(huntingTarget)}
                icon={<Radar size={15} aria-hidden="true" />}
              >
                重点专题深挖
              </AiStopButton>
              <button type="button" className="workspace-btn" aria-expanded={showBaseline} onClick={() => setShowBaseline((value) => !value)}>
                {showBaseline ? "收起表单" : "建立基线"}
              </button>
            </div>
          }>
            {showBaseline && (
              <form className="workspace-form discovery-source-form" onSubmit={createBaseline}>
                <div className="workspace-two">
                  <label>
                    领域
                    <select
                      value={branchDomain || domains[0] || ""}
                      onChange={(e) => setBranchDomain(e.target.value)}
                    >
                      {domains.map((d) => (
                        <option key={d}>{d}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    知识分支名称
                    <input
                      required
                      value={branchName}
                      onChange={(e) => setBranchName(e.target.value)}
                      placeholder="例如：MMU 与共享缓存"
                    />
                  </label>
                </div>
                <label>
                  基线现状资料（须已核对摘录）
                  <select
                    required
                    value={baseItemId}
                    onChange={(e) => setBaseItemId(e.target.value)}
                  >
                    <option value="">选择已核对摘录的资料</option>
                    {reviewedItems.map((i) => (
                      <option key={i.id} value={i.id}>
                        {i.title}（{i.domain}）
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  适用条件说明
                  <input
                    value={baseCond}
                    onChange={(e) => setBaseCond(e.target.value)}
                    placeholder="说明适用版本、拓扑或范围"
                  />
                </label>
                <label className="workspace-inlinecheck">
                  <input
                    type="checkbox"
                    checked={baseHasVer}
                    onChange={(e) => setBaseHasVer(e.target.checked)}
                  />
                  此权威源具备显式版本号/发布时序（允许构建 90 天内真实变化 Diff；普通网页勿勾选）
                </label>
                {baseHasVer && (
                  <div className="workspace-two">
                    <label>
                      旧版标签
                      <input
                        value={baseVerTag}
                        onChange={(e) => setBaseVerTag(e.target.value)}
                        placeholder="v1.0"
                      />
                    </label>
                    <label>
                      90 天内新版资料（可选）
                      <select
                        value={newerItemId}
                        onChange={(e) => setNewerItemId(e.target.value)}
                      >
                        <option value="">不叠加新版</option>
                        {reviewedItems.map((i) => (
                          <option key={i.id} value={i.id}>
                            {i.title}
                          </option>
                        ))}
                      </select>
                    </label>
                  </div>
                )}
                {baseHasVer && newerItemId && (
                  <label>
                    新版标签
                    <input
                      value={newerVerTag}
                      onChange={(e) => setNewerVerTag(e.target.value)}
                      placeholder="v1.1"
                    />
                  </label>
                )}
                <button className="workspace-primary" disabled={busy === "baseline"}>
                  构建分支现状基线
                </button>
              </form>
            )}
            {branches.length ? (
              sortedBranches.map((b) => (
                <div key={b.id} className="workspace-row">
                  <button {...topicPick(b.id)}>
                    <b>
                      {b.domain} / {b.name}
                      {topicCount(b.id)}
                    </b>
                    <small>
                      {b.baseline_page_id ? "已生成现状基线页" : "尚未建立基线"} ·{" "}
                      {b.locked ? "重点追踪" : "常规分支"}
                    </small>
                  </button>
                  <AiStopButton
                    className="workspace-btn"
                    busy={huntingTarget === b.id}
                    busyLabel="深挖中…"
                    onStop={() => stopAiOperation(huntOp.current)}
                    onClick={() => void runHunt("branch", b.id)}
                    disabled={Boolean(huntingTarget)}
                    icon={<Radar size={14} aria-hidden="true" />}
                  >
                    定向深挖
                  </AiStopButton>
                  <button
                    type="button"
                    className="workspace-icon"
                    title={b.keywords.length ? `深挖关键字：${b.keywords.join("、")}` : "深挖关键字"}
                    aria-label="深挖关键字"
                    onClick={() => setKeywordTarget(b)}
                  >
                    <Tag size={15} />
                  </button>
                  <button
                    className={b.locked ? "workspace-icon is-pinned" : "workspace-icon is-pin-idle"}
                    onClick={async () => {
                      await api(`/domains/branches/${b.id}/lock`, {
                        method: "POST",
                        body: JSON.stringify({ locked: !b.locked }),
                      });
                      loadAll();
                    }}
                  >
                    {b.locked ? <Pin size={15} fill="currentColor" /> : <PinOff size={15} />}
                  </button>
                  {!b.locked && (
                    <button
                      className="workspace-icon"
                      onClick={async () => {
                        await api(`/domains/branches/${b.id}`, { method: "DELETE" });
                        loadAll();
                      }}
                    >
                      <Trash2 size={15} />
                    </button>
                  )}
                </div>
              ))
            ) : (
              <Empty>尚无领域分支，可用已核对的资料建立基线。</Empty>
            )}
          </Card>
          <div className="workspace-stack">{evidenceCard}</div>
        </div>
      )}

      {tab === "probes" && (
        <div className={focusReview || selectedTarget ? "workspace-wide" : undefined}>
          <div className="workspace-stack">
            <Card title="新建待解问题" icon={HelpCircle} className="discovery-focus-card">
              <form
                className="discovery-probe-form"
                onSubmit={async (e) => {
                  e.preventDefault();
                  await api("/questions", {
                    method: "POST",
                    body: JSON.stringify({
                      text: qText,
                      keyword: qKeyword,
                      domain: focusDomain || domains[0] || "",
                    }),
                  });
                  setQText("");
                  setQKeyword("");
                  loadAll();
                }}
              >
                <select aria-label="问题所属领域" value={focusDomain || domains[0] || ""} onChange={(e) => setFocusDomain(e.target.value)}>
                  {domains.map((domain) => <option key={domain}>{domain}</option>)}
                </select>
                <input
                  required
                  aria-label="待解工程或研究问题"
                  placeholder="待解工程/研究问题"
                  value={qText}
                  onChange={(e) => setQText(e.target.value)}
                />
                <input
                  required
                  aria-label="脱敏公开检索词"
                  placeholder="支持中英混合关键词（如 102.4T 液冷功耗 thermal），可同时追踪中文资讯与英文论文"
                  value={qKeyword}
                  onChange={(e) => setQKeyword(e.target.value)}
                />
                <button className="workspace-primary">添加追踪</button>
              </form>
            </Card>

            <Card title="问题追踪">
              {questions.length ? (
                questions.map((q) => (
                  <article key={q.id} className="workspace-noteitem">
                    <div className="workspace-cardhead">
                      <button {...topicPick(q.id)}>
                        {q.text} {topicCount(q.id)}
                      </button>
                      <StatusPill
                        tone={
                          q.demand_state === "satisfied"
                            ? "ok"
                            : q.demand_state === "insufficient"
                              ? "warn"
                              : "neutral"
                        }
                      >
                        {q.demand_state} ({q.origin})
                      </StatusPill>
                    </div>
                    <p className="workspace-description">
                      公开检索词：<code>{q.public_query}</code> · 领域：{q.domain || "全部"} · 候选匹配{" "}
                      {q.matches.length} 条
                    </p>
                    <div className="workspace-actions" style={{ margin: "8px 0" }}>
                      {q.demand_state === "suggested" && (
                        <button
                          className="workspace-primary"
                          onClick={async () => {
                            await api(`/questions/${q.id}/accept`, {
                              method: "POST",
                              body: JSON.stringify({
                                revision_id: q.revision_id,
                                public_query: q.public_query,
                                confirm: true,
                              }),
                            });
                            loadAll();
                          }}
                        >
                          确认公开检索词并激活
                        </button>
                      )}
                      {q.demand_state === "active" && (
                        <>
                          <button
                            className="workspace-btn"
                            onClick={async () => {
                              await api(`/questions/${q.id}/check`, {
                                method: "POST",
                                body: JSON.stringify({ revision_id: q.revision_id }),
                              });
                              loadAll();
                            }}
                          >
                            检查已发布知识
                          </button>
                          {q.matches.map((m) => (
                            <button
                              key={m.revision_id}
                              className="workspace-primary"
                              onClick={async () => {
                                await api(`/questions/${q.id}/answer`, {
                                  method: "POST",
                                  body: JSON.stringify({
                                    revision_id: q.revision_id,
                                    knowledge_id: m.id,
                                    knowledge_revision_id: m.revision_id,
                                    confirm: true,
                                  }),
                                });
                                loadAll();
                              }}
                            >
                              确认《{m.title}》回答此问题
                            </button>
                          ))}
                          <button
                            className="workspace-btn"
                            onClick={async () => {
                              await api(`/questions/${q.id}/insufficient`, {
                                method: "POST",
                                body: JSON.stringify({
                                  revision_id: q.revision_id,
                                  reason: "当前无公开资料，进入 14 天冷却",
                                }),
                              });
                              loadAll();
                            }}
                          >
                            标记无资料（冷却14天）
                          </button>
                        </>
                      )}
                      {(q.demand_state === "active" || q.demand_state === "insufficient") && (
                        <AiStopButton
                          className="workspace-btn"
                          busy={huntingTarget === q.id}
                          busyLabel="深挖中…"
                          onStop={() => stopAiOperation(huntOp.current)}
                          onClick={() => void runHunt("question", q.id)}
                          disabled={Boolean(huntingTarget)}
                          icon={<Radar size={14} aria-hidden="true" />}
                        >
                          定向深挖
                        </AiStopButton>
                      )}
                      {q.demand_state !== "active" && q.demand_state !== "suggested" && (
                        <button
                          className="workspace-btn"
                          onClick={async () => {
                            await api(`/questions/${q.id}/reopen`, {
                              method: "POST",
                              body: JSON.stringify({ revision_id: q.revision_id }),
                            });
                            loadAll();
                          }}
                        >
                          重新追踪
                        </button>
                      )}
                    </div>
                  </article>
                ))
              ) : (
                <Empty>尚无待解问题追踪。</Empty>
              )}
            </Card>
          </div>

          <div className="workspace-stack">
            {evidenceCard}
            {focusReview && (
              <Card title="月度关注回顾">
                <dl className="discovery-probe-stats">
                  <div><dt>活跃</dt><dd>{focusReview.probe_stats.active}</dd></div>
                  <div><dt>已满足</dt><dd>{focusReview.probe_stats.satisfied}</dd></div>
                  <div><dt>冷却中</dt><dd>{focusReview.probe_stats.insufficient}</dd></div>
                </dl>
                {focusReview.top_misses.length > 0 && (
                  <div>
                    <h4>未找到线索的主题</h4>
                    {focusReview.top_misses.map((m, idx) => (
                      <p key={idx} className="workspace-note">
                        [{m.origin}] {m.query}（{m.count} 次）
                      </p>
                    ))}
                  </div>
                )}
                {focusReview.cold_branches.length > 0 && (
                  <div>
                    <h4>60 天零使用冷分支</h4>
                    {focusReview.cold_branches.map((b) => (
                      <p key={b.id} className="workspace-note">
                        {b.domain} / {b.name}：{b.suggestion}
                      </p>
                    ))}
                  </div>
                )}
              </Card>
            )}
          </div>
        </div>
      )}
      {keywordTarget && (
        <DigKeywordsModal
          branch={keywordTarget}
          onClose={() => setKeywordTarget(null)}
          onSaved={() => { setKeywordTarget(null); loadAll(); }}
        />
      )}
      {keepTarget && (
        <KeepTopicsModal
          title={keepTarget.title}
          suggestedTopic={keepTarget.domain}
          onClose={() => setKeepTarget(null)}
          onConfirm={(topics) => keepFinding(keepTarget, topics)}
        />
      )}
    </>
  );
}
