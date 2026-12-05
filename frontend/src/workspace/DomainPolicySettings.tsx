import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { api, message } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { SettingsSaveBar } from "./SettingsLayout";
import type { DomainPolicyConfig, DomainPromptsConfig } from "./types";
import { Tabs } from "./ui";

const promptsTabs = [
  { id: "keywords", label: "关键词" },
  { id: "prompts", label: "提示词" },
  { id: "collect", label: "采集与降噪" },
  { id: "audit", label: "审计与文体" },
] as const;

const promptFields = [
  { key: "source_discovery", label: "来源推荐与搜索", hint: "决定要查找的权威来源类型和公开检索词风格。" },
  { key: "digest_filter", label: "AI筛选与提炼降噪口径", hint: "用于判断领域相关性和核心指标/证据提纯标准。" },
  { key: "deep_intel", label: "专题主动深挖", hint: "针对专题核心问题或待补证缺口追索增量证据的严苛口径。" },
  { key: "studio_coauthor", label: "创作台协作", hint: "用于多文档融合、讨论与改稿的人设和风格准则。" },
  { key: "audit_rubric", label: "成稿独立审计", hint: "用于隔离审计核对结论、适用条件和反例边界的准则。" },
  { key: "visual_director", label: "视觉结构诊断", hint: "决定配图诊断优先抽取哪类机理/流程/对比结构图。" },
] as const;

export type DomainPolicySection = (typeof promptsTabs)[number]["id"];
type PolicyValue = DomainPromptsConfig & { policy: DomainPolicyConfig };
type PolicyRecord = {
  revision_id: string;
  value: PolicyValue;
  fallback: PolicyValue;
  has_overrides: boolean;
};

function draftFrom(value: PolicyValue) {
  return {
    highKwText: value.high_keywords.join("、"),
    excludeKwText: value.exclude_keywords.join("、"),
    broadPatternsText: value.policy.broad_source_patterns.join("、"),
    domainPrompts: value.prompts,
    domainPolicy: value.policy,
    generatedForDomains: value.generated_for_domains,
  };
}

export function DomainPolicySettings({ active, domains, section: promptsTab, onSectionChange, onChanged }: {
  active: boolean;
  domains: string[];
  section: DomainPolicySection;
  onSectionChange: (section: DomainPolicySection) => void;
  onChanged: () => void;
}) {
  const [chosen, setChosen] = useState("");
  const [saved, setSaved] = useState<{ domain: string; record: PolicyRecord } | null>(null);
  const [draft, setDraft] = useState<ReturnType<typeof draftFrom> | null>(null);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [saving, setSaving] = useState(false);
  const [generating, setGenerating] = useState(false);
  const generateOp = useRef<AiOperation | null>(null);
  const domain = domains.includes(chosen) ? chosen : "";
  const query = domain ? "?domain=" + encodeURIComponent(domain) : "";
  const record = saved?.domain === domain ? saved.record : null;
  const busy = saving || generating;
  const shouldLoad = active && !record;
  const dirty = Boolean(draft && record && JSON.stringify(draft) !== JSON.stringify(draftFrom(record.value)));

  useEffect(() => {
    if (!shouldLoad) return;
    const controller = new AbortController();
    setError("");
    void api<PolicyRecord>("/settings/prompts" + query, { signal: controller.signal })
      .then((next) => {
        if (controller.signal.aborted) return;
        setSaved({ domain, record: next });
        setDraft(draftFrom(next.value));
      }).catch((reason) => { if (!controller.signal.aborted) setError(message(reason)); });
    return () => controller.abort();
  }, [shouldLoad, domain, query, reload]);

  if (!active) return null;

  const switchDomain = (value: string) => {
    if (value === domain) return;
    if (dirty && !window.confirm("当前策略有未保存的修改。放弃修改并切换领域？")) return;
    setSaved(null);
    setDraft(null);
    setChosen(value);
    setError("");
    setNotice("");
  };
  const retry = () => {
    setSaved(null);
    setDraft(null);
    setReload((value) => value + 1);
  };
  const scopePicker = (
    <label>画像领域
      <select value={domain} disabled={busy} onChange={(event) => switchDomain(event.target.value)}>
        <option value="">通用默认</option>
        {domains.map((name) => <option key={name} value={name}>{name}</option>)}
      </select>
    </label>
  );
  if (!record || !draft) return (
    <section className="settings-panel workspace-form" aria-label="领域策略">
      <div className="settings-block-heading"><h2>领域策略</h2>{scopePicker}</div>
      {error ? <p className="workspace-error" role="alert">{error} <button type="button" onClick={retry}>重试</button></p>
        : <p className="workspace-note" role="status">正在读取策略…</p>}
    </section>
  );

  const patch = (fields: Partial<typeof draft>) => {
    setDraft((value) => value && { ...value, ...fields });
    setNotice("");
    setError("");
  };
  const { highKwText, excludeKwText, broadPatternsText, domainPrompts, domainPolicy, generatedForDomains } = draft;
  const setHighKwText = (value: string) => patch({ highKwText: value });
  const setExcludeKwText = (value: string) => patch({ excludeKwText: value });
  const setBroadPatternsText = (value: string) => patch({ broadPatternsText: value });
  const setDomainPrompts = (value: DomainPromptsConfig["prompts"]) => patch({ domainPrompts: value });
  const setDomainPolicy = (value: DomainPolicyConfig) => patch({ domainPolicy: value });

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || !dirty) return;
    setSaving(true);
    setError("");
    try {
      const next = await api<PolicyRecord>("/settings/prompts" + query, {
        method: "PUT",
        body: JSON.stringify({
          high_keywords: highKwText,
          exclude_keywords: excludeKwText,
          prompts: domainPrompts,
          policy: { ...domainPolicy, broad_source_patterns: broadPatternsText },
          generated_for_domains: generatedForDomains,
          revision_id: record.revision_id,
        }),
      });
      setSaved({ domain, record: next });
      setDraft(draftFrom(next.value));
      setNotice(domain ? "已保存 " + domain + " 的领域策略。" : "通用默认已保存。");
      onChanged();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setSaving(false);
    }
  };

  const generate = async () => {
    if (!domain || busy) return;
    setGenerating(true);
    setError("");
    const op = newAiOperation();
    generateOp.current = op;
    try {
      const next = await api<{ value: PolicyValue }>("/settings/prompts/generate" + query, {
        method: "POST", body: "{}", timeoutMs: 90000,
        signal: op.controller.signal, operation: op.operation,
      });
      setDraft(draftFrom(next.value));
      setNotice("已生成 " + domain + " 的草稿。确认后保存。");
    } catch (reason) {
      // 用户点了停止：草稿保持原样，不写入半成品。
      if (isStopped(op)) setNotice("已停止生成本领域策略草稿。");
      else setError(message(reason));
    } finally {
      if (generateOp.current === op) generateOp.current = null;
      setGenerating(false);
    }
  };

  return (
    <form className="workspace-stack domain-policy-form" onSubmit={save}>
      <section className="settings-panel workspace-form" aria-label="领域策略">
        <div className="settings-block-heading"><h2>领域策略</h2>{scopePicker}</div>
        <div className="settings-block-heading">
          <p className="workspace-note">
            {domain
              ? (record.has_overrides ? "使用专属配置。其余项目继承通用默认。" : "当前继承通用默认。修改后仅覆盖本领域。")
              : "适用于未指定画像领域，以及同时涉及多个领域的任务。"}
          </p>
          <div className="settings-link-row">
            {domain && <AiStopButton
              className="workspace-btn" busy={generating} busyLabel="正在生成…"
              onStop={() => stopAiOperation(generateOp.current)}
              onClick={() => { void generate(); }} disabled={busy}
            >
              生成本领域草稿
            </AiStopButton>}
            <button type="button" className="workspace-text" disabled={busy}
              onClick={() => patch(draftFrom(record.fallback))}>{domain ? "恢复继承" : "恢复内置默认"}</button>
          </div>
        </div>
      </section>
      <Tabs id="domain-policy" className="workspace-tabs-line settings-section-tabs" active={promptsTab}
        items={promptsTabs} onChange={onSectionChange} label="领域策略分区" />
      <div id="domain-policy-panel" role="tabpanel" aria-labelledby={"domain-policy-" + promptsTab}>
      <fieldset className="domain-policy-fields" disabled={busy}>
          {promptsTab === "keywords" && (
          <section className="settings-panel workspace-form v5-policy-section" aria-label="关键词">
            <div className="v5-policy-intro">
              <strong>关注与排除</strong>
              <span>用于推荐和筛选。多个词可用顿号、逗号或换行分隔。</span>
            </div>
          <div className="workspace-two">
            <label>
              关注关键词
              <textarea
                rows={2}
                value={highKwText}
                onChange={(e) => setHighKwText(e.target.value)}
                placeholder="例如医学：NSCLC、EGFR、OS、PFS、NCCN；芯片：SerDes、CPO、TOMAHAWK"
              />
            </label>
            <label>
              排除关键词
              <textarea
                rows={2}
                value={excludeKwText}
                onChange={(e) => setExcludeKwText(e.target.value)}
                placeholder="例如：保健品软文、股票行情、医疗广告、娱乐八卦"
              />
            </label>
          </div>

          </section>
          )}

          {promptsTab === "prompts" && (
          <section className="settings-panel workspace-form v5-policy-section" aria-label="提示词">
            <div className="v5-policy-intro">
              <strong>六类处理提示词</strong>
              <span>只需改你想调整的环节。单个提示词留空会恢复默认口径。</span>
            </div>
          <div className="workspace-two settings-prompt-fields">
            {promptFields.map(({ key, label, hint }) => (
              <label key={key}>{label}
                <small>{hint}</small>
                <textarea rows={4} maxLength={4000} value={domainPrompts[key] || ""}
                  onChange={(event) => setDomainPrompts({ ...domainPrompts, [key]: event.target.value })} />
              </label>
            ))}
          </div>

          </section>
          )}

          {promptsTab === "collect" && (
          <section className="settings-panel workspace-form v5-policy-section" aria-label="采集与降噪">
            <div className="v5-policy-intro">
              <strong>采集与降噪</strong>
              <span>设置相关性和深度要求，并选择专题深挖使用的学术来源。</span>
            </div>
            <div className="v5-policy-grid">
            <div className="workspace-two">
              <label>
                0-Token 正向专题相关性门禁
                <select
                  value={domainPolicy.positive_gate_mode}
                  onChange={(e) =>
                    setDomainPolicy({
                      ...domainPolicy,
                      positive_gate_mode: e.target.value as DomainPolicyConfig["positive_gate_mode"],
                    })
                  }
                >
                  <option value="broad_sources">仅针对宽泛综合源/泛站（推荐）</option>
                  <option value="all">对全部非精确源启用</option>
                  <option value="off">关闭正向门禁（仅黑名单拦截）</option>
                </select>
              </label>
              <label>
                额外视为宽泛综合源的 URL 片段
                <input
                  value={broadPatternsText}
                  onChange={(e) => setBroadPatternsText(e.target.value)}
                  placeholder="例如：medrxiv.org、huggingface.co、cat:cs.ai"
                />
              </label>
            </div>

            <div className="workspace-two">
              <label>
                学术深挖检索引擎
                <select
                  value={domainPolicy.academic_engine}
                  onChange={(e) =>
                    setDomainPolicy({
                      ...domainPolicy,
                      academic_engine: e.target.value as DomainPolicyConfig["academic_engine"],
                    })
                  }
                >
                  <option value="auto">自动按领域识别（医学 PubMed / 理工 arXiv）</option>
                  <option value="pubmed">PubMed（临床医学与生命科学）</option>
                  <option value="arxiv">arXiv（计算机 / 电子 / 物理数学）</option>
                  <option value="both">PubMed + arXiv 双引擎（医工交叉）</option>
                  <option value="none">仅公开网页搜索（不使用学术库）</option>
                </select>
              </label>
              <label className="workspace-inlinecheck" style={{ alignSelf: "end", paddingBottom: 8 }}>
                <input
                  type="checkbox"
                  checked={domainPolicy.drop_routine_signals}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, drop_routine_signals: e.target.checked })
                  }
                />
                自动过滤无实质增量的常规动态（routine）
              </label>
            </div>

            <div className="workspace-two">
              <label>
                入选相关性最低分（0–5，默认 3.0）
                <input
                  type="number"
                  step="0.1"
                  min={0}
                  max={5}
                  value={domainPolicy.min_relevance}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, min_relevance: Number(e.target.value) || 0 })
                  }
                />
              </label>
              <label>
                入选深度最低等级（1–4，默认 2）
                <input
                  type="number"
                  min={1}
                  max={4}
                  value={domainPolicy.min_depth}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, min_depth: Number(e.target.value) || 1 })
                  }
                />
              </label>
              <label>
                送模前标题去重阈值（0.50–0.98）
                <input
                  type="number"
                  step="0.02"
                  min={0.5}
                  max={0.98}
                  value={domainPolicy.dedup_threshold}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, dedup_threshold: Number(e.target.value) || 0.78 })
                  }
                />
              </label>
              <label>
                每日简报单源上限条数（1–15）
                <input
                  type="number"
                  min={1}
                  max={15}
                  value={domainPolicy.max_per_source_in_briefing}
                  onChange={(e) =>
                    setDomainPolicy({
                      ...domainPolicy,
                      max_per_source_in_briefing: Number(e.target.value) || 3,
                    })
                  }
                />
              </label>
            </div>

            </div>
          </section>
          )}

          {promptsTab === "audit" && (
          <section className="settings-panel workspace-form v5-policy-section" aria-label="审计与文体">
            <div className="v5-policy-intro">
              <strong>审计口径与文体契约</strong>
              <span>独立审计的及格线与四维权重；工坊各类文档的用途名称与对应审计口径。</span>
            </div>
            <div className="v5-policy-grid">
            <div className="workspace-two" style={{ marginTop: 8 }}>
              <label>
                独立审计及格总分（5.0–9.8，默认 8.0）
                <input
                  type="number"
                  step="0.1"
                  min={5}
                  max={9.8}
                  value={domainPolicy.audit_pass_score}
                  onChange={(e) =>
                    setDomainPolicy({ ...domainPolicy, audit_pass_score: Number(e.target.value) || 8.0 })
                  }
                />
              </label>
              <div>
                <small style={{ display: "block", marginBottom: 4 }}>
                  四维审计权重分配（自动归一化）
                </small>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 6 }}>
                  {(
                    [
                      ["accuracy", "准确度"],
                      ["rigor", "严谨度"],
                      ["depth", "深度"],
                      ["clarity", "表达"],
                    ] as const
                  ).map(([k, lbl]) => (
                    <label key={k} style={{ fontSize: 12.5 }}>
                      {lbl}
                      <input
                        type="number"
                        min={0}
                        max={100}
                        value={domainPolicy.audit_weights[k]}
                        onChange={(e) =>
                          setDomainPolicy({
                            ...domainPolicy,
                            audit_weights: {
                              ...domainPolicy.audit_weights,
                              [k]: Number(e.target.value) || 0,
                            },
                          })
                        }
                      />
                    </label>
                  ))}
                </div>
              </div>
            </div>

            </div>
            <div className="v5-policy-doctypes">
            <div style={{ marginTop: 12 }}>
              <small style={{ display: "block", marginBottom: 6, fontWeight: 600 }}>
                工坊文档类型与审计重点
              </small>
              <div className="workspace-stack">
                {domainPolicy.doc_types.map((dt, idx) => (
                  <div key={dt.id} className="workspace-two" style={{ alignItems: "center" }}>
                    <input
                      value={dt.label}
                      maxLength={60}
                      aria-label={`文档类型名称 ${dt.id}`}
                      onChange={(e) => {
                        const next = [...domainPolicy.doc_types];
                        next[idx] = { ...dt, label: e.target.value };
                        setDomainPolicy({ ...domainPolicy, doc_types: next });
                      }}
                    />
                    <input
                      value={dt.rubric}
                      maxLength={400}
                      aria-label={`文档类型审计口径 ${dt.id}`}
                      onChange={(e) => {
                        const next = [...domainPolicy.doc_types];
                        next[idx] = { ...dt, rubric: e.target.value };
                        setDomainPolicy({ ...domainPolicy, doc_types: next });
                      }}
                    />
                  </div>
                ))}
              </div>
            </div>
            </div>
          </section>
          )}

      </fieldset>
      </div>
      {generating && <p className="workspace-note" role="status">正在生成本领域策略草稿…</p>}
      {dirty && notice && <p className="workspace-note" role="status">{notice}</p>}
      {error && <div className="settings-link-row">
        <button type="button" className="workspace-text" disabled={busy} onClick={retry}>
          {dirty ? "放弃修改并重新加载" : "重新加载已保存策略"}
        </button>
      </div>}
      <SettingsSaveBar label="保存策略" busy={saving} dirty={dirty && !generating} error={error} notice={notice}
        onReset={() => patch(draftFrom(record.value))} />
    </form>
  );
}
