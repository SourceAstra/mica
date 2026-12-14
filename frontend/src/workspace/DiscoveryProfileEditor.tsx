import { useState } from "react";
import { api, message } from "./api";
import type { Persona } from "./Onboarding";
import type { DiscoveryQuerySuggestion } from "./types";

type SampleVote = "wanted" | "shallow" | "irrelevant";

export type DiscoveryDirection = {
  id: string;
  domain: string;
  name: string;
  question: string;
  terms: string[];
  avoid_terms: string[];
  depth: "inherit" | "overview" | "practical" | "expert";
  evidence: "any" | "primary" | "measurement" | "mechanism";
  quote: string;
  origin: "manual" | "inferred";
  query: string;
  public_search: boolean;
  sleep_public_name?: string;
  sleep_public_goal?: string;
  examples: { candidate_id: string; material_revision: number; vote: SampleVote; url?: string; title?: string; excerpt?: string }[];
};

type Fit = { status: "unchanged" | "priority" | "review" | "excluded"; direction_id: string; reason: string };
type CandidateSample = {
  id: string;
  material_revision: number;
  title: string;
  url: string;
  domain: string;
  source_title: string;
  claim?: string;
  concepts: string[];
  excerpt: string;
  classified: boolean;
  screening_decision: "selected" | "filtered" | null;
  before: Fit;
  after: Fit;
  reference?: boolean;
  trial_result?: { status: string; reason: string } | null;
};

type TrialArm = {
  label: "A" | "B"; query: string; batch_id: string; provider: string; independent: number; judged: number;
  qualified: number; pending: number; unique: number; qualified_rate: number | null; adopted?: number; error?: string;
  rated: Record<"high_value" | "useful" | "too_shallow" | "known" | "irrelevant", number>;
};
type Preview = {
  samples: CandidateSample[];
  sources: { id: string; title: string; url: string }[];
  comparison?: { comparable: boolean; arms: TrialArm[]; material_window_days?: number | null } | null;
};
type Reference = Pick<CandidateSample, "url" | "title" | "excerpt" | "domain">;

const depthLabels: Record<DiscoveryDirection["depth"], string> = {
  inherit: "沿用画像深度", overview: "概览理解", practical: "专业实践", expert: "深入研究",
};
const evidenceLabels: Record<DiscoveryDirection["evidence"], string> = {
  any: "一般技术资料", primary: "可定位的一手依据", measurement: "有口径的实测结果", mechanism: "机制与实现细节",
};
const queryCues: Record<DiscoveryDirection["evidence"], string> = {
  any: "", primary: "specification", measurement: "benchmark", mechanism: "implementation",
};
const fitLabels: Record<Fit["status"], string> = {
  unchanged: "常规排序", priority: "优先", review: "待核查或降级", excluded: "略过",
};
const votes: { value: SampleVote; icon: string; label: string }[] = [
  { value: "wanted", icon: "👍", label: "想看" },
  { value: "shallow", icon: "🥱", label: "太浅" },
  { value: "irrelevant", icon: "👎", label: "方向无关" },
];

function splitTerms(text: string): string[] {
  return text.split(/[、，,\n]/).map((term) => term.trim()).filter(Boolean).slice(0, 12);
}

export function TermsInput({ label, value, onChange }: { label: string; value: string[]; onChange: (terms: string[]) => void }) {
  return (
    <label>
      {label}
      <input key={value.join("、")} defaultValue={value.join("、")} maxLength={972}
        placeholder="用顿号分隔" onBlur={(event) => onChange(splitTerms(event.currentTarget.value))}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            event.preventDefault();
            event.currentTarget.blur();
          }
        }} />
    </label>
  );
}

export function DiscoveryProfileEditor({
  profile,
  domains,
  querySuggestion,
  onChange,
}: {
  profile: Persona;
  domains: string[];
  querySuggestion?: DiscoveryQuerySuggestion;
  onChange: (directions: DiscoveryDirection[]) => void;
}) {
  const allDirections = profile.discovery_directions || [];
  const directions = allDirections.filter((direction) => domains.includes(direction.domain));
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewKey, setPreviewKey] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [sampleDirections, setSampleDirections] = useState<Record<string, string>>({});
  const [reference, setReference] = useState<Reference>({ url: "", title: "", excerpt: "", domain: "" });
  const referenceDomain = domains.includes(reference.domain) ? reference.domain : domains[0] || "";
  const key = JSON.stringify([domains, profile.depth, directions]);
  const update = (directionId: string, change: Partial<DiscoveryDirection>) =>
    onChange(allDirections.map((direction) =>
      direction.id === directionId ? { ...direction, ...change, origin: "manual" } : direction));

  const add = () => onChange([...directions, {
    id: crypto.randomUUID(), domain: domains[0], name: "", question: "", terms: [], avoid_terms: [],
    depth: "inherit", evidence: "any", quote: "", origin: "manual", query: "", public_search: false, examples: [],
  }]);

  async function loadPreview({ trial, added }: { trial?: string; added?: Reference } = {}) {
    setLoading(true);
    setError("");
    try {
      const references = (preview?.samples || []).filter((sample) =>
        sample.reference && !sample.trial_result && domains.includes(sample.domain) && sample.url !== added?.url);
      const result = await api<Preview>("/onboarding/discovery-preview", {
        method: "POST",
        body: JSON.stringify({
          profile: { ...profile, domains, discovery_directions: directions },
          trial_direction_id: trial,
          reference_samples: [...(added ? [added] : []), ...references].slice(0, trial ? 7 : 12)
            .map(({ url, title, excerpt, domain }) => ({ url, title, excerpt, domain })),
        }),
      });
      setPreview(result);
      setPreviewKey(key);
      if (added) setReference({ url: "", title: "", excerpt: "", domain: added.domain });
    } catch (err) {
      setError(message(err));
    } finally {
      setLoading(false);
    }
  }

  function calibrate(sample: CandidateSample, direction: DiscoveryDirection, vote: SampleVote) {
    const matches = (item: DiscoveryDirection["examples"][number]) =>
      item.url ? item.url === sample.url : item.candidate_id === sample.id;
    const existing = direction.examples.filter((item) => !matches(item));
    const alreadySelected = direction.examples.some((item) => matches(item) && item.vote === vote &&
      (item.url || item.material_revision === sample.material_revision));
    const examples = alreadySelected ? existing : [
      {
        candidate_id: sample.id, material_revision: sample.material_revision, vote,
        ...(sample.reference ? { url: sample.url, title: sample.title, excerpt: sample.excerpt } : {}),
      }, ...existing,
    ].slice(0, 5);
    onChange(allDirections.map((item) => {
      if (item.id === direction.id) return { ...item, examples, origin: "manual" };
      return { ...item, examples: item.examples.filter((example) => !matches(example)) };
    }));
  }

  return (
    <section className="onb-discovery-profile" aria-labelledby="onb-discovery-profile-name">
      <div className="onb-discovery-profile-header">
        <div>
          <h3 id="onb-discovery-profile-name">你想挑出什么</h3>
          <p className="onb-muted">按方向设置关键词、阅读深度和证据要求。模型建议可直接修改或移除。</p>
        </div>
        <button type="button" disabled={!domains.length || directions.length >= 12} onClick={add}>添加方向</button>
      </div>
      {directions.map((direction) => (
        <fieldset className="onb-discovery-direction" key={direction.id}>
          <legend>{direction.name || "新方向"}<span>{direction.origin === "inferred" ? "画像建议" : "手动设置"}</span></legend>
          {direction.quote && <blockquote>画像依据 <q>{direction.quote}</q></blockquote>}
          <div className="onb-grid">
            <label>所属领域<select value={direction.domain} onChange={(event) => update(direction.id, {
              domain: event.target.value, examples: [], sleep_public_name: "", sleep_public_goal: "",
            })}>
              {domains.map((domain) => <option key={domain}>{domain}</option>)}
            </select></label>
            <label>关注对象<input required maxLength={100} value={direction.name}
              onChange={(event) => update(direction.id, { name: event.target.value })} placeholder="如交换 ASIC 队列与调度" /></label>
            <TermsInput label="匹配词" value={direction.terms} onChange={(terms) => update(direction.id, { terms })} />
            <TermsInput label="降级词" value={direction.avoid_terms} onChange={(avoid_terms) => update(direction.id, { avoid_terms })} />
            <label>阅读深度<select value={direction.depth} onChange={(event) => update(direction.id, { depth: event.target.value as DiscoveryDirection["depth"] })}>
              {Object.entries(depthLabels).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
            </select></label>
            <label>希望看到的证据<select value={direction.evidence} onChange={(event) => update(direction.id, { evidence: event.target.value as DiscoveryDirection["evidence"] })}>
              {Object.entries(evidenceLabels).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
            </select></label>
          </div>
          <label>想解决的问题<input maxLength={500} value={direction.question}
            onChange={(event) => update(direction.id, { question: event.target.value })} /></label>
          <div className="onb-grid">
            <label>睡梦可公开的方向名<input maxLength={100} value={direction.sleep_public_name ?? ""}
              onChange={(event) => update(direction.id, { sleep_public_name: event.target.value })}
              placeholder="留空时此方向只在本地复盘" /></label>
            <label>睡梦可公开的目标<input maxLength={200} value={direction.sleep_public_goal ?? ""}
              disabled={!direction.sleep_public_name?.trim()}
              onChange={(event) => update(direction.id, { sleep_public_goal: event.target.value })} /></label>
          </div>
          <label>公开检索词<input maxLength={300} value={direction.query}
            onChange={(event) => update(direction.id, { query: event.target.value, public_search: false })}
            placeholder="如 switch ASIC VOQ scheduling benchmark" /></label>
          {querySuggestion?.directionId === direction.id && (
            direction.query === querySuggestion.currentQuery ? (
              <div className="onb-discovery-preview">
                <p>睡梦建议 · {querySuggestion.proposedQuery}</p>
                <p className="onb-muted">授权新词后试采。正式确认时可勾选定向来源，试采成功后启用。</p>
                <button type="button" onClick={() => update(direction.id, {
                  query: querySuggestion.proposedQuery, public_search: false,
                })}>填入草案</button>
              </div>
            ) : <p className="onb-muted">检索词已与原建议不同，授权后可试采当前词。</p>
          )}
          <div className="onb-discovery-profile-header">
            <label className="onb-discovery-check"><input type="checkbox" checked={direction.public_search} disabled={!direction.query.trim()}
              onChange={(event) => update(direction.id, { public_search: event.target.checked })} />允许用以上词公开检索</label>
            <button type="button" disabled={loading || !direction.name.trim() || !direction.public_search || !direction.query.trim()}
              onClick={() => void loadPreview({ trial: direction.id })}>
              {querySuggestion?.directionId === direction.id ? "对比试采旧词与草案词" : "授权范围内试采"}
            </button>
            <button type="button" disabled={!direction.terms.length} onClick={() => update(direction.id, {
              query: [...direction.terms.slice(0, 2), queryCues[direction.evidence]].filter(Boolean).join(" "),
              public_search: false,
            })}>用匹配词拟查询</button>
            <button type="button" onClick={() => onChange(allDirections.filter((item) => item.id !== direction.id))}>移除方向</button>
          </div>
          {direction.public_search && direction.query.trim() && (
            <p className="onb-muted">更换已授权的正式检索词前，请先在此完成公开试采。</p>
          )}
        </fieldset>
      ))}
      {domains.length > 0 && (
        <div className="onb-discovery-preview">
          <div className="onb-discovery-profile-header">
            <h3>用正反样本校准</h3>
            <button type="button" disabled={loading} onClick={() => void loadPreview()}>{loading ? "正在评估…" : "预览推荐变化"}</button>
          </div>
          <details className="onb-discovery-reference">
            <summary>添加自选样本</summary>
            <div className="onb-grid">
              <label>所属领域<select value={referenceDomain}
                onChange={(event) => setReference({ ...reference, domain: event.target.value })}>
                {domains.map((domain) => <option key={domain}>{domain}</option>)}
              </select></label>
              <label>公开文章地址<input inputMode="url" maxLength={2048} value={reference.url}
                onChange={(event) => setReference({ ...reference, url: event.target.value })} placeholder="https://" /></label>
              <label>标题（选填）<input maxLength={500} value={reference.title}
                onChange={(event) => setReference({ ...reference, title: event.target.value })} /></label>
              <label>摘要（选填）<input maxLength={300} value={reference.excerpt}
                onChange={(event) => setReference({ ...reference, excerpt: event.target.value })} /></label>
            </div>
            <button type="button" disabled={loading || !reference.url.trim()}
              onClick={() => void loadPreview({ added: { ...reference, url: reference.url.trim(), domain: referenceDomain } })}>
              加入预览
            </button>
          </details>
          {error && <p className="onb-error" role="alert">{error}</p>}
          {preview && (
            <>
              {previewKey !== key && <p className="onb-muted" role="status">草案已变化，重新预览可查看最新结果。</p>}
              {preview.comparison && <div className="onb-discovery-preview">
                <h4>{preview.comparison.arms.length === 2 ? "旧词与草案词的实际试采" : "实际试采"}</h4>
                <p className="onb-muted">
                  {preview.comparison.comparable
                    ? `同一搜索服务 · 同次试采 · 同一方向与证据口径${preview.comparison.material_window_days ? ` · 近 ${preview.comparison.material_window_days} 天` : ""}`
                    : "各批次单独记录。搜索服务、授权或结果不齐时，不能比较达标率。"}
                </p>
                <div className="mica-trial-arms">
                  {preview.comparison.arms.map((arm) => <div key={arm.batch_id}>
                    <strong>{arm.label === "A" ? "A · 正式词" : "B · 草案词"}</strong>
                    <code>{arm.query}</code>
                    {arm.error ? <p role="status">{arm.error}</p> : <>
                      <p>独立 {arm.independent} 条 · 独有 {arm.unique} 条 · 待核查 {arm.pending} 条</p>
                      <p>{arm.qualified_rate == null
                        ? "短摘证据不足，达标率待定"
                        : `达标 ${arm.qualified}/${arm.judged} 条（${Math.round(arm.qualified_rate * 100)}%）`}</p>
                      <p className="onb-muted">同文已有评价 · 高价值 {arm.rated.high_value} · 有用 {arm.rated.useful}
                        {" · "}太浅 {arm.rated.too_shallow} · 已知 {arm.rated.known} · 没用 {arm.rated.irrelevant} · 已采用 {arm.adopted ?? 0}</p>
                    </>}
                  </div>)}
                </div>
              </div>}
              {!preview.samples.length && <p className="onb-muted">当前没有样本。可添加文章，或授权检索词后试采一个方向。</p>}
              {preview.sources.length > 0 && (
                <ul className="onb-discovery-query-list">
                  {preview.sources.map((source) => <li key={source.id}>{source.title}<code>{new URL(source.url).searchParams.get("q")}</code></li>)}
                </ul>
              )}
              {preview.samples.map((sample) => {
                const options = directions.filter((direction) => direction.domain === sample.domain);
                const direction = options.find((item) => item.id === sampleDirections[sample.id])
                  || options.find((item) => item.id === sample.after.direction_id) || options[0];
                const vote = direction?.examples.find((item) =>
                  item.url ? item.url === sample.url :
                    item.candidate_id === sample.id && item.material_revision === sample.material_revision)?.vote;
                return (
                  <article key={sample.id} className="onb-discovery-sample">
                    <p className="onb-muted">{sample.domain} · {sample.source_title}</p>
                    <a href={sample.url} target="_blank" rel="noreferrer">{sample.title}</a>
                    {sample.claim && <p><strong>核心论点</strong> {sample.claim}</p>}
                    {sample.excerpt && <p className="onb-discovery-excerpt">{sample.excerpt}</p>}
                    {sample.trial_result?.reason && <p className="onb-muted">试采依据 · {sample.trial_result.reason}</p>}
                    <div className="onb-discovery-fit">
                      <div><small>当前画像</small><strong>{fitLabels[sample.before.status]}</strong><span>{sample.before.reason}</span></div>
                      <div><small>待确认画像</small><strong>{fitLabels[sample.after.status]}</strong><span>{sample.after.reason}</span></div>
                    </div>
                    <p className="onb-muted">{sample.reference ? "校准样本，证据水平待核查" : sample.classified ? "依据现有筛选记录与来源短摘" : "依据采集短摘，证据水平待核查"}{sample.screening_decision === "filtered" ? " · 当前筛选已过滤" : ""}</p>
                    {direction && (
                      <div className="onb-discovery-votes">
                        {options.length > 1 && <select aria-label="把样本用于哪个方向" value={direction.id}
                          onChange={(event) => setSampleDirections((prev) => ({ ...prev, [sample.id]: event.target.value }))}>
                          {options.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                        </select>}
                        {votes.map((choice) => <button type="button" key={choice.value} aria-pressed={vote === choice.value}
                          onClick={() => calibrate(sample, direction, choice.value)}>{choice.icon} {choice.label}</button>)}
                        {vote === "shallow" && <span className="onb-muted">如需提高整个方向的深度，可在上方调整。</span>}
                        {vote === "wanted" && direction.terms.length < 12 && sample.concepts
                          .filter((term) => !direction.terms.includes(term))
                          .map((term) => <button type="button" key={term}
                            onClick={() => update(direction.id, { terms: [...direction.terms, term] })}>加入匹配词 {term}</button>)}
                      </div>
                    )}
                  </article>
                );
              })}
            </>
          )}
        </div>
      )}
    </section>
  );
}
