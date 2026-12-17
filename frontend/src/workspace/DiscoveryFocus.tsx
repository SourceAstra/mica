import { useEffect, useState } from "react";
import { HelpCircle, Radar } from "lucide-react";
import { api, message } from "./api";
import { BranchCreateModal } from "./BranchCreateModal";
import { TechnicalReadingAction } from "./TechnicalReading";
import type { QuestionProbe } from "./types";
import { Card, Empty, StatusPill } from "./ui";

type FocusReview = {
  top_misses: { query: string; domain: string; origin: string; count: number }[];
  cold_branches: { id: string; domain: string; name: string; suggestion: string }[];
  probe_stats: { active: number; satisfied: number; insufficient: number };
};

export function DiscoveryFocus({
  domains, refreshKey, onChanged,
}: {
  domains: string[];
  refreshKey: number;
  onChanged: () => void;
}) {
  const [questions, setQuestions] = useState<QuestionProbe[]>([]);
  const [focusReview, setFocusReview] = useState<FocusReview | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [checkingQuestionId, setCheckingQuestionId] = useState("");
  const [promotePreset, setPromotePreset] = useState<{ domain?: string; name?: string; keywords?: string[] } | null>(null);

  const [focusDomain, setFocusDomain] = useState(domains[0] || "");
  const [qText, setQText] = useState("");
  const [qKeyword, setQKeyword] = useState("");

  const runQuestionAction = async (fn: () => Promise<void>) => {
    setError("");
    try {
      await fn();
      loadAll();
    } catch (err) {
      setError(message(err));
    }
  };

  const loadAll = (signal?: AbortSignal) => {
    setError("");
    void Promise.all([
      api<{ questions: QuestionProbe[] }>("/questions", { signal }).then((r) => setQuestions(r.questions)),
      api<{ review: FocusReview | null }>("/focus-reviews/latest", { signal }).then((r) => setFocusReview(r.review)),
    ]).catch((e) => {
      if (!signal?.aborted) setError(message(e));
    });
  };

  useEffect(() => {
    const controller = new AbortController();
    loadAll(controller.signal);
    return () => controller.abort();
  }, [refreshKey]);

  return (
    <>
      {error && <p className="workspace-error" role="alert">{error}</p>}
      {notice && <p className="workspace-banner" role="status">{notice}</p>}

      <div className={focusReview ? "workspace-wide" : undefined}>
        <div className="workspace-stack">
          <Card title="新建待解问题" icon={HelpCircle} className="discovery-focus-card">
            <form
              className="discovery-probe-form"
              onSubmit={(e) => {
                e.preventDefault();
                void runQuestionAction(async () => {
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
                });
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
                        onClick={() => void runQuestionAction(async () => {
                          await api(`/questions/${q.id}/accept`, {
                            method: "POST",
                            body: JSON.stringify({
                              revision_id: q.revision_id,
                              public_query: q.public_query,
                              confirm: true,
                            }),
                          });
                        })}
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
                        <button
                          type="button"
                          className="workspace-btn"
                          onClick={() => void runQuestionAction(async () => {
                            await api(`/questions/${q.id}/insufficient`, {
                              method: "POST",
                              body: JSON.stringify({
                                revision_id: q.revision_id,
                                reason: "当前无公开资料，进入 14 天冷却",
                              }),
                            });
                          })}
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
                        <Radar size={14} aria-hidden="true" /> 加入专题研究
                      </button>
                    )}
                    {q.demand_state !== "active" && q.demand_state !== "suggested" && (
                      <button
                        className="workspace-btn"
                        onClick={() => void runQuestionAction(async () => {
                          await api(`/questions/${q.id}/reopen`, {
                            method: "POST",
                            body: JSON.stringify({ revision_id: q.revision_id }),
                          });
                        })}
                      >
                        重新追踪
                      </button>
                    )}
                  </div>
                  {q.matches.length > 0 && (
                    <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 6 }}>
                      {q.matches.map((m) => {
                        const isItem = m.source_type === "item";
                        return (
                          <div key={`${m.source_type || "page"}-${m.revision_id}`} className="workspace-row" style={{ gap: 8 }}>
                            <span className={`v5-badge ${isItem ? "info" : "ok"}`}>
                              {isItem ? "资料库线索" : "知识页"}
                            </span>
                            <span style={{ flex: 1 }}>
                              {m.title}{m.primary_topic ? `（${m.primary_topic}）` : ""}
                            </span>
                            <TechnicalReadingAction
                              targetType={isItem ? "item" : "knowledge_page"}
                              targetId={m.id}
                              label="伴读精读"
                              className="v5-btn"
                            />
                            {!isItem && q.demand_state === "active" && (
                              <button
                                type="button"
                                className="v5-btn primary"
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
                                确认回答
                              </button>
                            )}
                          </div>
                        );
                      })}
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

      {promotePreset && (
        <BranchCreateModal
          domains={domains}
          initial={promotePreset}
          onClose={() => setPromotePreset(null)}
          onCreated={(branch) => {
            setPromotePreset(null);
            setNotice(`已加入专题研究「${branch.name}」，可在智库「专题研究」中持续追踪。`);
            onChanged();
          }}
        />
      )}
    </>
  );
}
