import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ArrowLeft, BookOpen, Check, ListFilter, Sparkles } from "lucide-react";
import { newAiOperation, stopAiOperation, type AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { api, message, streamSse } from "./api";
import { fetchAppTimeoutMs } from "./modelPool";
import { branchMatchKey } from "./deepIntel";
import { TermsInput } from "./DiscoveryProfileEditor";
import { RESEARCH_USE_LABELS, type DomainBranch, type ResearchUse, type TopicColumnSuggestions, type VaultTopicCluster } from "./types";
import { Empty, Modal, Tabs, useElapsedSeconds } from "./ui";

const EMPTY_REASON = {
  insufficient_evidence: "当前资料缺少可引用的短摘或伴读提炼。",
  covered: "已有专题已覆盖本次能提出的研究问题。",
  no_open_question: "本次参考资料中没有找到可继续补证的问题。",
};

const PHASES = [
  { id: "prepare", label: "准备资料", detail: "筛选可引用的摘要与伴读提炼。" },
  { id: "model", label: "模型提炼", detail: "等待研究问题、依据与补证方向。" },
  { id: "save", label: "保存候选", detail: "引文校验已完成。" },
] as const;

type BranchCreateProps = {
  domains: string[];
  title?: string;
  submitLabel?: string;
  initial?: { domain?: string; name?: string; keywords?: string[]; locked?: boolean };
  existingBranches?: readonly DomainBranch[];
  onClose: () => void;
  onCreated: (branch: DomainBranch, count?: number, profileSyncFailed?: boolean) => void;
  onRefresh?: () => void;
};

export function BranchCreateModal(props: BranchCreateProps) {
  return <BranchCreateForm {...props} />;
}

export function BranchCreatePage(props: BranchCreateProps) {
  return <BranchCreateForm {...props} page />;
}

function BranchCreateForm({
  domains,
  title = "新建专题研究",
  submitLabel = "立项研究",
  initial,
  existingBranches = [],
  page = false,
  onClose,
  onCreated,
  onRefresh,
}: BranchCreateProps & { page?: boolean }) {
  const showPicker = page && !initial;
  const [mode, setMode] = useState<"rules" | "column" | "manual">(showPicker ? "rules" : "manual");
  const [columns, setColumns] = useState<{ topic: string; domain: string; count: number }[] | null>(null);
  const [column, setColumn] = useState("");
  const [ruleResult, setRuleResult] = useState<{ column: string; cluster?: VaultTopicCluster } | null>(null);
  const [researchUse, setResearchUse] = useState<ResearchUse>("engineering");
  const [publicGoal, setPublicGoal] = useState("");
  const [suggestions, setSuggestions] = useState<TopicColumnSuggestions | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [phase, setPhase] = useState<(typeof PHASES)[number]["id"] | "stopped" | null>(null);
  const suggestRequest = useRef<AiOperation | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const stage = PHASES.findIndex((item) => item.id === phase);
  const suggesting = stage >= 0;
  const elapsed = useElapsedSeconds(suggesting);

  const domainOptions = initial?.domain && !domains.includes(initial.domain)
    ? [initial.domain, ...domains]
    : domains;
  const [domain, setDomain] = useState(initial?.domain || domainOptions[0] || "");
  const [name, setName] = useState((initial?.name || "").slice(0, 200));
  const [keywords, setKeywords] = useState<string[]>((initial?.keywords || []).slice(0, 4));
  const [locked, setLocked] = useState(Boolean(initial?.locked));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (page) heading.current?.focus();
  }, [page]);

  useEffect(() => {
    if (!showPicker) return;
    const controller = new AbortController();
    api<{ topics: NonNullable<typeof columns> }>("/library/topics?include_counts=1", { signal: controller.signal })
      .then(({ topics }) => {
        if (controller.signal.aborted) return;
        setColumns(topics);
        setColumn(topics[0]?.topic || "");
      })
      .catch((err) => {
        if (controller.signal.aborted) return;
        setColumns([]);
        setError(message(err));
      });
    return () => {
      controller.abort();
      stopAiOperation(suggestRequest.current);
      suggestRequest.current = null;
    };
  }, [showPicker]);

  useEffect(() => {
    if (mode !== "rules" || !column) return;
    const controller = new AbortController();
    api<{ clusters: VaultTopicCluster[] }>(`/library/clusters?include_archive=0&column_name=${encodeURIComponent(column)}`, { signal: controller.signal })
      .then(({ clusters }) => {
        if (!controller.signal.aborted) setRuleResult({ column, cluster: clusters[0] });
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(message(err));
      });
    return () => controller.abort();
  }, [mode, column]);

  const ruleCluster = ruleResult?.column === column ? ruleResult.cluster : undefined;
  const ruleDomain = columns?.find((item) => item.topic === column)?.domain || column;
  const ruleCandidates = (ruleCluster?.subtopics?.length
    ? ruleCluster.subtopics.map((sub) => ({ name: sub.title, binding: sub.title, keywords: sub.concepts.slice(0, 4), count: sub.doc_count }))
    : ruleCluster?.count
      ? [{ name: column, binding: "", keywords: ruleCluster.top_concepts.slice(0, 4), count: ruleCluster.count }]
      : []).filter((item) => !existingBranches.some((branch) => (
    branchMatchKey(branch.domain, branch.name) === branchMatchKey(ruleDomain, item.name)
    || branchMatchKey(branch.domain, branch.name) === branchMatchKey(column, item.name)
    || (item.binding && branch.column_name === column && branch.subtopic_title === item.binding)
  )));

  const resetSuggestions = () => {
    stopAiOperation(suggestRequest.current);
    suggestRequest.current = null;
    setSuggestions(null);
    setSelected([]);
    setPhase(null);
    setError("");
  };

  const allowOnce = error.startsWith("P01 隐私拦截：");
  const absoluteBlock = error.startsWith("P01 绝对禁止：");
  const privacyBlocked = allowOnce || absoluteBlock;

  const suggest = async (privacyMode: "default" | "public_only" | "allow_once" = "default") => {
    if (privacyMode === "allow_once" && !allowOnce) return;
    const refresh = suggestions !== null;
    resetSuggestions();
    const op = newAiOperation();
    suggestRequest.current = op;
    setPhase("prepare");
    let timeout: number | undefined;
    let done = false;
    try {
      const timeoutMs = await fetchAppTimeoutMs("research");
      if (suggestRequest.current !== op) return;
      timeout = window.setTimeout(() => {
        if (suggestRequest.current !== op) return;
        stopAiOperation(op);
        setError("提炼超时，请重试。");
      }, timeoutMs);
      await streamSse("/topics/suggest-from-column", {
        column_name: column, refresh, privacy_mode: privacyMode,
        research_use: researchUse, public_goal: publicGoal.trim(),
      }, {
        signal: op.controller.signal,
        operation: op.operation,
        onEvent: (event, data) => {
          if (suggestRequest.current !== op) return;
          if (event === "progress") {
            const next = PHASES.find((item) => item.id === data.phase);
            if (next) setPhase(next.id);
          } else if (event === "done" && data.result) {
            done = true;
            setSuggestions(data.result as TopicColumnSuggestions);
            setPhase(null);
          }
        },
      });
      if (!done && suggestRequest.current === op) throw new Error("提炼连接已结束，请重试。");
    } catch (err) {
      if (suggestRequest.current === op && !op.controller.signal.aborted) setError(message(err));
    } finally {
      window.clearTimeout(timeout);
      if (suggestRequest.current === op) {
        suggestRequest.current = null;
        setPhase(null);
      }
    }
  };

  const stopSuggestion = () => {
    resetSuggestions();
    setPhase("stopped");
  };

  const create = async (path: string, payload: unknown) => {
    setBusy(true);
    setError("");
    try {
      const result = await api<{
        branch?: DomainBranch; branches?: DomainBranch[]; profile_sync_failed?: boolean;
      }>(path, { method: "POST", body: JSON.stringify(payload) });
      const first = result.branches?.[0] ?? result.branch;
      if (!first) throw new Error("未能确认立项结果，请查看专题列表。");
      onCreated(first, result.branches?.length ?? 1, result.profile_sync_failed);
    } catch (err) {
      setError(message(err));
      onRefresh?.();
    } finally {
      setBusy(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const cleanName = name.trim();
    if (!domain.trim() || !cleanName) {
      setError("请选择归属领域并填写专题名称");
      return;
    }
    if (keywords.length > 4) {
      setError("补充关键字最多 4 个");
      return;
    }
    await create("/domains/branches", {
      domain: domain.trim(),
      name: cleanName,
      keywords,
      locked,
    });
  };

  const form = (
    <div className={page ? "topic-create-grid" : "workspace-stack"}>
      {showPicker && (
        <aside className="topic-create-settings">
          <h2>立项方式</h2>
          <Tabs
            className="v5-segmented"
            label="立项方式"
            active={mode}
            onChange={(v) => {
              if (busy || v === mode) return;
              resetSuggestions();
              setMode(v);
            }}
            items={[
              { id: "rules", label: "规则选题" },
              { id: "column", label: "AI 提炼" },
              { id: "manual", label: "手动新建" },
            ]}
          />
          {mode !== "manual" && (
            <div className="workspace-form topic-create-source">
              <label>
                <span><BookOpen size={15} aria-hidden="true" /> 知识专栏</span>
                <select value={column} disabled={busy || !columns?.length} onChange={(e) => {
                  resetSuggestions();
                  setColumn(e.target.value);
                }}>
                  {!columns?.length && <option value="">{columns ? "暂无可用专栏" : "正在读取专栏…"}</option>}
                  {columns?.map((c) => <option key={c.topic} value={c.topic}>{c.topic}（{c.count} 篇）</option>)}
                </select>
              </label>
              {mode === "column" && <>
              <label>
                研究用途
                <select value={researchUse} disabled={busy || suggesting} onChange={(e) => {
                  resetSuggestions();
                  setResearchUse(e.target.value as ResearchUse);
                }}>
                  {Object.entries(RESEARCH_USE_LABELS).map(([use, label]) => <option key={use} value={use}>{label}</option>)}
                </select>
              </label>
              <label>
                公开研究目标（可选）
                <input value={publicGoal} maxLength={200} disabled={busy || suggesting}
                  placeholder="例如：确定入口缓冲深度和验证边界"
                  onChange={(e) => {
                    resetSuggestions();
                    setPublicGoal(e.target.value);
                  }} />
                <small>目标会提供给研究模型。请勿填写内部参数或保密信息。</small>
              </label>
              {!privacyBlocked && <AiStopButton
                className="v5-btn primary"
                icon={<Sparkles size={15} />}
                busy={suggesting}
                busyLabel="停止提炼"
                disabled={!column || busy}
                onStop={stopSuggestion}
                onClick={() => void suggest(suggestions?.public_only ? "public_only" : "default")}
              >
                {suggestions ? "重新提炼" : "AI 提炼专题"}
              </AiStopButton>}
              </>}
            </div>
          )}
        </aside>
      )}
      {mode === "rules" && showPicker ? (
        <section className="topic-create-review" aria-labelledby="topic-rules-title">
          <h2 id="topic-rules-title">{busy ? "正在立项…" : "规则候选"}</h2>
          <p className="workspace-note">按专栏资料中的共同概念聚合，沿用原专题名称和补充深挖关键词。选题和立项均不调用模型。</p>
          {error ? <p className="workspace-error" role="alert">{error}</p> : columns === null || (column && ruleResult?.column !== column) ? (
            <p className="workspace-note" role="status">正在读取专栏规则候选…</p>
          ) : !ruleCandidates.length ? <Empty>{column ? "当前专栏暂无未立项的规则候选。" : "暂无可用知识专栏。"}</Empty> : null}
          {ruleCandidates.map((item) => (
            <article className="topic-column-candidate" key={item.binding || item.name}>
              <b>{item.name}</b>
              <p className="workspace-note">{item.binding ? "关联原件" : "整栏立项"} · {item.count} 篇</p>
              {item.keywords.length > 0 && <p className="workspace-note">补充关键词 · {item.keywords.join(" · ")}</p>}
              <div>
                <button type="button" className="v5-btn primary" disabled={busy} onClick={() => void create("/domains/branches", {
                  domain: ruleDomain, name: item.name, keywords: item.keywords, column_name: column,
                  subtopic_title: item.binding, reject_existing: true,
                })}>立项研究</button>
              </div>
            </article>
          ))}
        </section>
      ) : mode === "column" && showPicker ? (
        <section className="topic-create-review" aria-labelledby="topic-create-review-title">
          <header className="topic-create-review-head">
            <h2 id="topic-create-review-title">{suggesting ? "提炼进度" : "候选专题"}</h2>
            {suggestions && suggestions.candidates.length > 0 && <span className="v5-badge neutral">{suggestions.candidates.length} 个候选</span>}
          </header>
            {privacyBlocked ? (
              <div className="workspace-stack" style={{ gap: 8 }}>
                <p className="workspace-error" role="alert">
                  {absoluteBlock ? "全局设置已禁止外发本地资料或约束。" : "本次提炼涉及本地私有资料或约束，当前模型无法在私有边界内处理。"}
                </p>
                <p className="workspace-note">
                  去掉本地文件只会排除本次提炼的私有资料和约束。{allowOnce && "允许本次会将参与提炼的私有内容发送给模型。"}
                </p>
                <div className="workspace-actions topic-column-controls">
                  <button type="button" className="v5-btn primary" onClick={() => void suggest("public_only")}>去掉本地文件</button>
                  <button type="button" className="v5-btn" disabled={absoluteBlock} onClick={() => void suggest("allow_once")}>允许本次</button>
                  <button type="button" className="v5-btn" onClick={onClose}>退出</button>
                </div>
              </div>
            ) : error && <p className="workspace-error" role="alert">{error}</p>}
            {suggesting ? (
              <div className="topic-create-progress">
                <div className="topic-create-progress-head">
                  <b role="status">{PHASES[stage].label}中</b><span>{elapsed} 秒</span>
                </div>
                <div className="topic-create-steps" role="progressbar" aria-label="专题提炼进度"
                  aria-valuetext={PHASES[stage].label}>
                  {PHASES.map((item, index) => (
                    <div key={item.id} data-state={index === stage ? "active" : index < stage ? "complete" : undefined}>
                      <div className="v5-progress-track"><div className="v5-progress-fill" /></div>
                      <span>{index < stage && <Check size={12} aria-hidden="true" />}{item.label}</span>
                    </div>
                  ))}
                </div>
                <p>{PHASES[stage].detail}</p>
              </div>
            ) : !suggestions && !error && (
              <div className="topic-create-empty" role={phase === "stopped" ? "status" : undefined}>
                <ListFilter size={26} aria-hidden="true" />
                <b>{phase === "stopped" ? "已停止本次提炼" : "从专栏资料中寻找研究问题"}</b>
                <span>{phase === "stopped" ? "可以重新提炼或选择其他专栏。" : "提炼完成后，可在此查看研究问题、原件依据与补证方向。"}</span>
              </div>
            )}
            {suggestions && (
              <>
                <p className="workspace-note">
                  库内 {suggestions.total_docs} 篇 · 本次参考 {suggestions.sampled_docs} 篇
                  {suggestions.public_only && " · 仅使用公开资料"}
                  {suggestions.private && " · 仅限库内研究"}
                  {suggestions.rejected_count > 0 && ` · 已过滤 ${suggestions.rejected_count} 项`}
                </p>
                {suggestions.empty_reason && <Empty>{EMPTY_REASON[suggestions.empty_reason]}</Empty>}
                <div className="topic-column-candidates">
                  {suggestions.candidates.map((c) => (
                    <article key={c.candidate_id} className="topic-column-candidate">
                      <label className="workspace-inlinecheck">
                        <input type="checkbox" checked={selected.includes(c.candidate_id)} disabled={busy}
                          onChange={(e) => {
                            const checked = e.target.checked;
                            setSelected((ids) => checked ? [...ids, c.candidate_id] : ids.filter((id) => id !== c.candidate_id));
                          }} />
                        <b>{c.name}</b>
                      </label>
                      <p>{c.angle}</p>
                      <div className="topic-create-criterion">
                        <small>补证判据</small>
                        <p>{c.test}</p>
                      </div>
                      <p className="workspace-note">{c.keywords.join(" · ")}</p>
                      <details>
                        <summary>{c.evidence.length === 1 ? "单篇线索" : `${c.evidence.length} 篇依据`}</summary>
                        {c.evidence.map((r) => (
                          <blockquote key={r.item_id}>
                            <b>{r.title}</b> · {r.brief_kind === "reading" || r.brief_kind === "external" ? "伴读提炼" : "摘要"}
                            <p>{r.quote}</p>
                          </blockquote>
                        ))}
                      </details>
                    </article>
                  ))}
                </div>
              </>
            )}
            {Boolean(suggestions?.candidates.length) && <div className="topic-create-footer">
              <span className="workspace-note">{selected.length ? `已选 ${selected.length} 个专题` : "勾选要立项的研究问题"}</span>
              <button type="button" className="v5-btn primary" disabled={busy || !selected.length} onClick={() => {
                if (!suggestions) return;
                void create("/topics/create-from-column", {
                  column_name: column, result_id: suggestions.result_id, candidate_ids: selected,
                });
              }}>{busy ? "立项中…" : "确认立项"}</button>
            </div>}
          </section>
        ) : (
          <form className={page ? "workspace-form topic-create-review" : "workspace-form"} onSubmit={(e) => void submit(e)}>
            {page && <h2>专题信息</h2>}
            <label>
              归属领域
              <select value={domain} onChange={(e) => setDomain(e.target.value)} required>
                {domainOptions.map((d) => <option key={d} value={d}>{d}</option>)}
              </select>
            </label>
            <label>
              专题名称
              <input
                required
                maxLength={200}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如：Scale-Up 超节点互联"
              />
            </label>
            <TermsInput label="补充深挖关键字（可选，最多 4 个）" value={keywords} onChange={setKeywords} />
            <label className="workspace-inlinecheck">
              <input type="checkbox" checked={locked} onChange={(e) => setLocked(e.target.checked)} />
              设为重点追踪（钉选置顶，参与一键重点深挖）
            </label>
            {error && <p className="workspace-error" role="alert">{error}</p>}
            <div className="workspace-actions">
              <button type="button" className="v5-btn" disabled={busy} onClick={onClose}>取消</button>
              <button type="submit" className="v5-btn primary" disabled={busy || !name.trim() || !domain.trim()}>
                {busy ? "提交中…" : submitLabel}
              </button>
            </div>
          </form>
        )}
    </div>
  );
  if (!page) return <Modal title={title} close={() => !busy && onClose()}>{form}</Modal>;
  return (
    <section className="topic-create-page" aria-labelledby="topic-create-title">
      <header className="topic-create-header">
        <button type="button" className="v5-tr-crumb" disabled={busy} onClick={onClose}>
          <ArrowLeft size={16} aria-hidden="true" /> 返回专题研究
        </button>
        <h1 id="topic-create-title" ref={heading} tabIndex={-1}>{title}</h1>
        <p>选定范围，核对研究问题和原件依据，再确认立项。</p>
      </header>
      {form}
    </section>
  );
}
