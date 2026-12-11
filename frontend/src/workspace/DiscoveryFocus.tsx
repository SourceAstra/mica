import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { BookmarkPlus, HelpCircle, Layers, Lock, Radar, Trash2, Unlock, X } from "lucide-react";
import { api, message } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { KeepTopicsModal } from "./TopicTagsModal";
import type { DeepIntelFinding, DomainBranch, Item, QuestionProbe, WatchTarget } from "./types";
import { Card, Empty, StatusPill } from "./ui";

type FocusReview = {
  top_misses: { query: string; domain: string; origin: string; count: number }[];
  cold_branches: { id: string; domain: string; name: string; suggestion: string }[];
  probe_stats: { active: number; satisfied: number; insufficient: number };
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
  const [watches, setWatches] = useState<WatchTarget[]>([]);
  const [deepFindings, setDeepFindings] = useState<DeepIntelFinding[]>([]);
  const [keepTarget, setKeepTarget] = useState<DeepIntelFinding | null>(null);
  const [huntingTarget, setHuntingTarget] = useState("");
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

  // 监视目标表单
  const [watchTitle, setWatchTitle] = useState("");
  const [watchUrl, setWatchUrl] = useState("");
  const [watchUrgent, setWatchUrgent] = useState(false);

  // 新建问题探针
  const [qText, setQText] = useState("");
  const [qKeyword, setQKeyword] = useState("");

  const loadAll = (signal?: AbortSignal) => {
    setError("");
    const requests = tab === "domains"
      ? [
          api<{ branches: DomainBranch[] }>("/domains/branches", { signal }).then((r) => setBranches(r.branches)),
          api<{ watches: WatchTarget[] }>("/watch-targets", { signal }).then((r) => setWatches(r.watches)),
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
    const controller = new AbortController();
    loadAll(controller.signal);
    return () => controller.abort();
  }, [tab, refreshKey]);

  const keepFinding = async (finding: DeepIntelFinding, topics: string[]) => {
    await api(`/deep-intel/${encodeURIComponent(finding.id)}/keep`, {
      method: "POST",
      body: JSON.stringify({ topics }),
    });
    setKeepTarget(null);
    setNotice(`已将「${finding.title}」存入智库。`);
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

  const runBranchHunt = async (targetId: string, scope?: "featured") => {
    setHuntingTarget(scope === "featured" ? "featured" : targetId);
    setError("");
    setNotice("");
    const op = newAiOperation();
    huntOp.current = op;
    try {
      const res = await api<{ found?: number; total_found?: number; scanned?: number; message?: string }>(
        "/deep-intel/run",
        {
          method: "POST",
          body: JSON.stringify(
            scope === "featured"
              ? { scope: "featured" }
              : { target_type: "branch", target_id: targetId },
          ),
          timeoutMs: 120000,
          signal: op.controller.signal,
          operation: op.operation,
        },
      );
      if (scope === "featured") {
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
                onClick={() => void runBranchHunt("", "featured")}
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
              branches.map((b) => (
                <div key={b.id} className="workspace-row">
                  <span className="workspace-fill">
                    <b>
                      {b.domain} / {b.name}
                    </b>
                    <small>
                      {b.baseline_page_id ? "已生成现状基线页" : "尚未建立基线"} ·{" "}
                      {b.locked ? "重点追踪（已锁定）" : "常规分支"}
                    </small>
                  </span>
                  <AiStopButton
                    className="workspace-btn"
                    busy={huntingTarget === b.id}
                    busyLabel="深挖中…"
                    onStop={() => stopAiOperation(huntOp.current)}
                    onClick={() => void runBranchHunt(b.id)}
                    disabled={Boolean(huntingTarget)}
                    icon={<Radar size={14} aria-hidden="true" />}
                  >
                    定向深挖
                  </AiStopButton>
                  <button
                    className="workspace-icon"
                    onClick={async () => {
                      await api(`/domains/branches/${b.id}/lock`, {
                        method: "POST",
                        body: JSON.stringify({ locked: !b.locked }),
                      });
                      loadAll();
                    }}
                  >
                    {b.locked ? <Lock size={15} /> : <Unlock size={15} />}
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
            {deepFindings.filter((f) => f.status !== "dismissed").length > 0 && (
              <div style={{ marginTop: 14, paddingTop: 12, borderTop: "1px solid var(--v5-line)" }}>
                <strong style={{ fontSize: 12.5, display: "block", marginBottom: 8 }}>
                  专题主动深挖增量 ({deepFindings.filter((f) => f.status !== "dismissed").length})
                </strong>
                {deepFindings
                  .filter((f) => f.status !== "dismissed")
                  .map((f) => (
                    <div key={f.id} className="workspace-row" style={{ alignItems: "flex-start" }}>
                      <span className="workspace-fill">
                        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", marginBottom: 3 }}>
                          <StatusPill tone={f.impact === "counter_evidence" ? "warn" : "ok"}>
                            {f.impact === "counter_evidence"
                              ? "反例/纠偏"
                              : f.impact === "gap_fill"
                                ? "填补缺口"
                                : f.impact === "data_update"
                                  ? "数据更新"
                                  : "新证据"}
                          </StatusPill>
                          <small>
                            {f.target_title} · {f.source}
                            {f.published_at ? ` · 发布 ${f.published_at.slice(0, 10)}` : ""}
                          </small>
                          {f.key_params && <small>参数：{f.key_params}</small>}
                        </div>
                        <a href={f.url} target="_blank" rel="noreferrer">
                          <b>{f.title}</b>
                        </a>
                        <small style={{ display: "block", marginTop: 2 }}>{f.summary}</small>
                        <small style={{ display: "block", color: "var(--v5-mica-strong)" }}>
                          关联价值：{f.why_relevant} {f.suggested_action ? `· 建议：${f.suggested_action}` : ""}
                        </small>
                      </span>
                      {f.status === "kept" ? (
                        <StatusPill tone="ok">已入智库</StatusPill>
                      ) : (
                        <div style={{ display: "flex", gap: 6 }}>
                          <button
                            type="button"
                            className="workspace-primary"
                            onClick={() => setKeepTarget(f)}
                          >
                            <BookmarkPlus size={14} /> 存入智库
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
                        </div>
                      )}
                    </div>
                  ))}
              </div>
            )}
            {keepTarget && (
              <KeepTopicsModal
                title={keepTarget.title}
                suggestedTopic={keepTarget.domain}
                onClose={() => setKeepTarget(null)}
                onConfirm={(topics) => keepFinding(keepTarget, topics)}
              />
            )}
          </Card>
          <Card title="监视目标" className="discovery-focus-card">
            <form
              className="workspace-toolbar"
              onSubmit={async (e) => {
                e.preventDefault();
                await api("/watch-targets", {
                  method: "POST",
                  body: JSON.stringify({
                    domain: focusDomain || domains[0] || "未分类",
                    title: watchTitle,
                    url: watchUrl,
                    urgent: watchUrgent,
                  }),
                });
                setWatchTitle("");
                setWatchUrl("");
                loadAll();
              }}
            >
              <select aria-label="监视目标所属领域" value={focusDomain || domains[0] || ""} onChange={(e) => setFocusDomain(e.target.value)}>
                {domains.map((domain) => <option key={domain}>{domain}</option>)}
              </select>
              <input
                required
                aria-label="监视目标关键词"
                placeholder="监视目标关键词（规范名/仓库/作者）"
                value={watchTitle}
                onChange={(e) => setWatchTitle(e.target.value)}
              />
              <input
                aria-label="监视目标的公开 HTTPS 地址"
                placeholder="可选公开 HTTPS 地址"
                value={watchUrl}
                onChange={(e) => setWatchUrl(e.target.value)}
              />
              <label className="workspace-inlinecheck">
                <input
                  type="checkbox"
                  checked={watchUrgent}
                  onChange={(e) => setWatchUrgent(e.target.checked)}
                />
                标记为紧急
              </label>
              <button className="workspace-primary">添加监视</button>
            </form>
            {watches.map((w) => (
              <div key={w.id} className="workspace-row">
                <span className="workspace-fill">
                  <b>{w.title}</b>
                  <small>
                    {w.domain} · {w.urgent ? "紧急" : "常规监视"} ·{" "}
                    {w.active ? "启用" : "暂停"}
                  </small>
                </span>
                <button
                  className="workspace-btn"
                  onClick={async () => {
                    await api(`/watch-targets/${w.id}`, {
                      method: "PATCH",
                      body: JSON.stringify({ active: !w.active }),
                    });
                    loadAll();
                  }}
                >
                  {w.active ? "暂停" : "恢复"}
                </button>
              </div>
            ))}
          </Card>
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
                <select aria-label="探针所属领域" value={focusDomain || domains[0] || ""} onChange={(e) => setFocusDomain(e.target.value)}>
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
                  placeholder="脱敏公开检索词"
                  value={qKeyword}
                  onChange={(e) => setQKeyword(e.target.value)}
                />
                <button className="workspace-primary">挂起探针</button>
              </form>
            </Card>

            <Card title="问题探针">
              {questions.length ? (
                questions.map((q) => (
                  <article key={q.id} className="workspace-noteitem">
                    <div className="workspace-cardhead">
                      <strong>{q.text}</strong>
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
                          重开探针
                        </button>
                      )}
                    </div>
                  </article>
                ))
              ) : (
                <Empty>尚无待解问题探针。</Empty>
              )}
            </Card>
          </div>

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
      )}
    </>
  );
}
