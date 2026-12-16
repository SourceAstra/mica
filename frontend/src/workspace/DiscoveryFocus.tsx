import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, ChevronDown, ChevronRight, HelpCircle, Layers, Plus, Radar, RotateCcw } from "lucide-react";
import { api, message } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { BranchCreateModal } from "./BranchCreateModal";
import { DEEP_INTEL_IMPACT } from "./deepIntel";
import { DigKeywordsModal } from "./DigKeywordsModal";
import { KeepTopicsModal } from "./TopicTagsModal";
import { TechnicalReadingAction } from "./TechnicalReading";
import type { DeepIntelFinding, DomainBranch, QuestionProbe } from "./types";
import { Card, Empty, StatusPill } from "./ui";

type FocusReview = {
  top_misses: { query: string; domain: string; origin: string; count: number }[];
  cold_branches: { id: string; domain: string; name: string; suggestion: string }[];
  probe_stats: { active: number; satisfied: number; insufficient: number };
};

export function DiscoveryFocus({
  tab, domains, initialBranchId, refreshKey, onChanged,
}: {
  tab: "domains" | "probes";
  domains: string[];
  initialBranchId?: string;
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
  const [showCreateBranch, setShowCreateBranch] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [checkingQuestionId, setCheckingQuestionId] = useState("");
  const [promotePreset, setPromotePreset] = useState<{ domain?: string; name?: string; keywords?: string[] } | null>(null);

  const [focusDomain, setFocusDomain] = useState(domains[0] || "");

  // 新建问题追踪
  const [qText, setQText] = useState("");
  const [qKeyword, setQKeyword] = useState("");

  const loadAll = (signal?: AbortSignal) => {
    setError("");
    const requests = tab === "domains"
      ? [
          api<{ branches: DomainBranch[] }>("/domains/branches?include_archived=1", { signal }).then((r) => setBranches(r.branches)),
          api<{ findings: DeepIntelFinding[] }>("/deep-intel?target_type=branch", { signal }).then((r) => setDeepFindings(r.findings)),
        ]
      : [
          api<{ questions: QuestionProbe[] }>("/questions", { signal }).then((r) => setQuestions(r.questions)),
          api<{ review: FocusReview | null }>("/focus-reviews/latest", { signal }).then((r) => setFocusReview(r.review)),
        ];
    void Promise.all(requests).catch((e) => {
      if (!signal?.aborted) setError(message(e));
    });
  };

  useEffect(() => {
    setSelectedTarget(tab === "domains" && initialBranchId ? initialBranchId : ""); // 证据按 tab 各自加载，或按路由定位目标专题
  }, [tab, initialBranchId]);

  useEffect(() => {
    const controller = new AbortController();
    loadAll(controller.signal);
    return () => controller.abort();
  }, [tab, refreshKey]);

  const keepFinding = async (finding: DeepIntelFinding, topics: string[], domain: string) => {
    const res = await api<{ kept_item_id?: string; item?: { id: string } }>(
      `/deep-intel/${encodeURIComponent(finding.id)}/keep`,
      { method: "POST", body: JSON.stringify({ topics, domain }) },
    );
    const itemId = res.kept_item_id || res.item?.id || "";
    setKeepTarget(null);
    setNotice(`已存入智库「${finding.title}」${itemId ? "，可点击「阅读正文」在伴读工作台精读。" : "。"}`);
    loadAll();
    onChanged();
  };

  const runHunt = async (targetId: string, scope?: "featured") => {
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
              : { target_type: "branch", target_id: targetId },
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
  // 活跃与已归档由 archived 派生，避免平行列表状态；钉住的活跃专题置顶
  const activeBranches = branches.filter((b) => !b.archived).sort((a, b) => Number(b.locked) - Number(a.locked));
  const archivedBranches = branches.filter((b) => Boolean(b.archived));
  const huntingTitle = huntingTarget === "featured"
    ? "重点专题"
    : activeBranches.find((b) => b.id === huntingTarget)?.name;
  const findingGroups = new Map<string, DeepIntelFinding[]>();
  for (const f of findings) findingGroups.set(f.target_id, [...(findingGroups.get(f.target_id) ?? []), f]);
  // 未选专题时默认落第一个活跃专题（钉住优先）；选中已归档专题时支持右栏回看历史证据
  const effectiveTarget = selectedTarget || (tab === "domains" ? activeBranches[0]?.id ?? "" : "");
  const selectedGroup = findingGroups.get(effectiveTarget);
  const shownGroups = selectedGroup ? [selectedGroup] : [];
  const selectedId = selectedGroup?.[0].target_id ?? (selectedTarget || effectiveTarget);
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
            const [tone, label] = DEEP_INTEL_IMPACT[f.impact];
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
                  {f.status === "kept" && (
                    <span className="v5-badge ok" style={{ marginLeft: "auto" }}>✅ 已入智库</span>
                  )}
                </div>
                <a className="discovery-evidence-title" href={f.url} target="_blank" rel="noreferrer">
                  {f.title}
                </a>
                {f.key_params && <p><b>参数：</b>{f.key_params}</p>}
                <p>{f.summary}</p>
                <p className="discovery-evidence-value">
                  关联价值：{f.why_relevant} {f.suggested_action ? `· 建议：${f.suggested_action}` : ""}
                </p>
                {(f.status !== "kept" || f.kept_item_id) && (
                  <div className="discovery-evidence-actions">
                    {f.status === "kept" ? (
                      <TechnicalReadingAction targetType="item" targetId={f.kept_item_id!} label="阅读正文" className="workspace-btn" />
                    ) : (
                      <div className="v5-fb-group" role="group" aria-label="深挖证据操作">
                        <button type="button" className="v5-fb-seg v5-ev-keep" onClick={() => setKeepTarget(f)}>
                          <span className="ev-icon" aria-hidden="true">📥</span><span>存入智库</span>
                        </button>
                        <button
                          type="button"
                          className="v5-fb-seg v5-ev-dismiss"
                          title="忽略此证据"
                          onClick={async () => {
                            try {
                              await api(`/deep-intel/${encodeURIComponent(f.id)}/dismiss`, { method: "POST", body: JSON.stringify({}) });
                              loadAll();
                            } catch (err) {
                              setError(message(err));
                            }
                          }}
                        >
                          <span className="ev-icon" aria-hidden="true">🙈</span><span>忽略</span>
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </article>
            );
          })}
        </section>
      )) : (
        <p className="discovery-dig-empty">该专题暂无深挖证据。</p>
      )}
    </Card>
  );

  const deepHuntGuide = (
    <div style={{ fontSize: 12.5, color: "var(--v5-muted)", display: "flex", flexDirection: "column", gap: 4 }}>
      <p style={{ margin: 0 }}>
        <b>专题深挖</b>面向长期关注的细分赛道设立专属主动情报雷达（区别于被动接收的「信号流」与单次攻关的「问题追踪」）。
      </p>
      <ul style={{ margin: 0, paddingLeft: 18 }}>
        <li><b>主动补盲，只留真增量</b>：跨公开检索与学术引擎（arXiv / PubMed）追索一手证据，对照智库基线去重，仅沉淀新证据、关键指标刷新、缺口补证与反例纠偏。</li>
        <li><b>驱动日常精筛加权</b>：活跃专题（尤其「重点追踪」）自动同步至认知画像与受保护词，提升每日信号流相关高价值内容的优先级。</li>
        <li><b>反哺创作，随时退场</b>：证据可一键暂存伴读并服务工坊成稿；阶段性关注结束后可归档退场，停用算力与加权且保留全部历史证据。</li>
      </ul>
    </div>
  );

  return (
    <>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}
      {tab === "domains" && (
        <div className="discovery-access-grid">
          <Card title="专题深挖" icon={Layers} className="discovery-source-list" action={
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <AiStopButton
                className="workspace-primary"
                busy={huntingTarget === "featured"}
                busyLabel="深挖中…"
                onStop={() => stopAiOperation(huntOp.current)}
                onClick={() => void runHunt("", "featured")}
                disabled={Boolean(huntingTarget)}
                icon={<Radar size={15} aria-hidden="true" />}
              >
                重点专题深挖
              </AiStopButton>
              <button type="button" className="workspace-btn" onClick={() => setShowCreateBranch(true)}>
                <Plus size={14} aria-hidden="true" /> 新建专题
              </button>
            </div>
          }>
            {activeBranches.length > 0 ? (
              <details style={{ marginBottom: 10, padding: "6px 10px", borderRadius: 8, background: "var(--v5-surface-subtle, rgba(0,0,0,0.03))" }}>
                <summary style={{ cursor: "pointer", fontSize: 12.5, color: "var(--v5-muted)" }}>
                  什么是专题深挖？主动追索一手增量、驱动精筛加权、反哺工坊创作
                </summary>
                <div style={{ marginTop: 6 }}>{deepHuntGuide}</div>
              </details>
            ) : (
              <div style={{ marginBottom: 10, padding: "8px 10px", borderRadius: 8, background: "var(--v5-surface-subtle, rgba(0,0,0,0.03))" }}>
                {deepHuntGuide}
              </div>
            )}
            {activeBranches.length ? (
              activeBranches.map((b) => (
                <div key={b.id} className="workspace-row">
                  <button {...topicPick(b.id)}>
                    <b>
                      {b.domain} / {b.name}
                      {topicCount(b.id)}
                    </b>
                    <small>
                      {b.locked ? "重点追踪" : "常规追踪"} ·{" "}
                      {b.keywords.length > 0 ? `${b.keywords.length} 个深挖词` : "默认词深挖"}
                    </small>
                  </button>
                  <AiStopButton
                    className="workspace-btn"
                    busy={huntingTarget === b.id}
                    busyLabel="深挖中…"
                    onStop={() => stopAiOperation(huntOp.current)}
                    onClick={() => void runHunt(b.id)}
                    disabled={Boolean(huntingTarget)}
                    icon={<span aria-hidden="true">🔭</span>}
                  >
                    定向深挖
                  </AiStopButton>
                  <div className="v5-branch-tools" role="group" aria-label="专题管理操作">
                    <button
                      type="button"
                      className={`v5-branch-tool${b.keywords.length ? " is-active" : ""}`}
                      title={b.keywords.length ? `深挖关键字：${b.keywords.join("、")}` : "深挖关键字"}
                      aria-label="深挖关键字"
                      onClick={() => setKeywordTarget(b)}
                    >
                      <span className="bt-ic" aria-hidden="true">🏷️</span>
                    </button>
                    <button
                      type="button"
                      className={`v5-branch-tool${b.locked ? " is-pinned" : ""}`}
                      aria-pressed={b.locked}
                      aria-label={b.locked ? "取消重点追踪" : "设为重点追踪"}
                      title={b.locked ? "取消重点追踪" : "设为重点追踪"}
                      onClick={async () => {
                        try {
                          await api(`/domains/branches/${b.id}/lock`, {
                            method: "POST",
                            body: JSON.stringify({ locked: !b.locked }),
                          });
                          loadAll();
                          onChanged();
                        } catch (err) {
                          setError(message(err));
                        }
                      }}
                    >
                      <span className="bt-ic" aria-hidden="true">📌</span>
                    </button>
                    <button
                      type="button"
                      className="v5-branch-tool"
                      disabled={b.locked}
                      title={b.locked ? "重点追踪专题请先取消钉选再归档" : "归档退场（停用深挖与加权，保留历史证据）"}
                      aria-label={b.locked ? "重点追踪专题不可直接归档" : "归档退场"}
                      onClick={async () => {
                        try {
                          await api(`/domains/branches/${b.id}/archive`, { method: "POST", body: JSON.stringify({}) });
                          setNotice(`已归档专题「${b.name}」，历史深挖证据已保留，可在下方已归档列表随时恢复。`);
                          loadAll();
                          onChanged();
                        } catch (err) {
                          setError(message(err));
                        }
                      }}
                    >
                      <span className="bt-ic" aria-hidden="true">{b.locked ? "🔒" : "📦"}</span>
                    </button>
                  </div>
                </div>
              ))
            ) : (
              <Empty>尚无领域专题，可点击右上角「新建专题」，或从创作工坊加入专题深挖。</Empty>
            )}
            {archivedBranches.length > 0 && (
              <div style={{ marginTop: 12, paddingTop: 10, borderTop: "1px solid var(--v5-border, #e5e7eb)" }}>
                <button
                  type="button"
                  className="workspace-btn"
                  aria-expanded={showArchived}
                  onClick={() => setShowArchived((v) => !v)}
                >
                  {showArchived ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                  已归档专题（{archivedBranches.length}）
                </button>
                {showArchived && (
                  <div style={{ marginTop: 8, opacity: 0.8 }}>
                    {archivedBranches.map((b) => (
                      <div key={b.id} className="workspace-row">
                        <button {...topicPick(b.id)}>
                          <b>
                            {b.domain} / {b.name}
                            {topicCount(b.id)}
                          </b>
                          <small>已归档{b.archived_at ? ` · ${b.archived_at.slice(0, 10)}` : ""} · 已停用深挖与加权</small>
                        </button>
                        <button
                          type="button"
                          className="workspace-btn"
                          title="恢复长期追踪"
                          onClick={async () => {
                            try {
                              await api(`/domains/branches/${b.id}/restore`, { method: "POST", body: JSON.stringify({}) });
                              setNotice(`已恢复专题「${b.name}」的长期追踪。`);
                              loadAll();
                              onChanged();
                            } catch (err) {
                              setError(message(err));
                            }
                          }}
                        >
                          <RotateCcw size={14} aria-hidden="true" /> 恢复追踪
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </Card>
          <div className="workspace-stack">{evidenceCard}</div>
        </div>
      )}

      {tab === "probes" && (
        <div className={focusReview ? "workspace-wide" : undefined}>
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
                      <b>{q.text}</b>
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
                            type="button"
                            className="workspace-btn"
                            disabled={checkingQuestionId === q.id}
                            onClick={async () => {
                              setCheckingQuestionId(q.id);
                              setError("");
                              try {
                                const res = await api<{ question: QuestionProbe }>(`/questions/${q.id}/check`, {
                                  method: "POST",
                                  body: JSON.stringify({ revision_id: q.revision_id }),
                                });
                                const allMatches = res.question.matches || [];
                                const pageCnt = allMatches.filter((m) => m.source_type !== "item").length;
                                const itemCnt = allMatches.filter((m) => m.source_type === "item").length;
                                setNotice(
                                  allMatches.length > 0
                                    ? `知识库检索完成，匹配 ${pageCnt} 条知识页、${itemCnt} 条资料库线索。`
                                    : "已检索全知识库（含资料库与知识页），暂未找到匹配内容。",
                                );
                                loadAll();
                              } catch (err) {
                                setError(message(err));
                              } finally {
                                setCheckingQuestionId("");
                              }
                            }}
                          >
                            {checkingQuestionId === q.id ? "检索中…" : "查询知识库"}
                          </button>
                          {q.matches.filter((m) => m.source_type !== "item").map((m) => (
                            <button
                              key={m.revision_id}
                              type="button"
                              className="workspace-primary"
                              onClick={async () => {
                                try {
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
                                } catch (err) {
                                  setError(message(err));
                                }
                              }}
                            >
                              确认《{m.title}》回答此问题
                            </button>
                          ))}
                          <button
                            type="button"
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
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={() => setPromotePreset({
                            domain: q.domain || domains[0] || "",
                            name: q.text.replace(/^补证选题[：:]\s*/, ""),
                            keywords: q.public_query ? [q.public_query] : [],
                          })}
                        >
                          <Radar size={14} aria-hidden="true" /> 加入专题深挖
                        </button>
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
                    {q.matches.some((m) => m.source_type === "item") && (
                      <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 6 }}>
                        {q.matches.filter((m) => m.source_type === "item").map((m) => (
                          <div key={m.revision_id} className="workspace-row" style={{ gap: 8 }}>
                            <span className="v5-badge info">资料库线索</span>
                            <span style={{ flex: 1 }}>
                              {m.title}{m.primary_topic ? `（${m.primary_topic}）` : ""}
                            </span>
                            <TechnicalReadingAction targetType="item" targetId={m.id} label="伴读精读" className="workspace-btn" />
                          </div>
                        ))}
                      </div>
                    )}
                  </article>
                ))
              ) : (
                <Empty>尚无待解问题追踪。</Empty>
              )}
            </Card>
          </div>

          {focusReview && (
            <div className="workspace-stack">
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
            </div>
          )}
        </div>
      )}
      {showCreateBranch && (
        <BranchCreateModal
          domains={domains}
          onClose={() => setShowCreateBranch(false)}
          onCreated={(branch) => {
            setShowCreateBranch(false);
            setSelectedTarget(branch.id);
            setNotice(`已建立长期专题「${branch.name}」，可直接点击定向深挖。`);
            loadAll();
            onChanged();
          }}
        />
      )}
      {promotePreset && (
        <BranchCreateModal
          domains={domains}
          initial={promotePreset}
          onClose={() => setPromotePreset(null)}
          onCreated={(branch) => {
            setPromotePreset(null);
            setNotice(`已加入专题深挖「${branch.name}」，可在「专题深挖」中持续追踪。`);
            onChanged();
          }}
        />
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
          suggestedDomain={keepTarget.domain}
          onClose={() => setKeepTarget(null)}
          onConfirm={(topics, domain) => keepFinding(keepTarget, topics, domain)}
        />
      )}
    </>
  );
}
