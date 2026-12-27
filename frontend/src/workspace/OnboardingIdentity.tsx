import { useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import { ArrowDownRight, ListFilter, Sparkles } from "lucide-react";
import { DiscoveryProfileEditor } from "./DiscoveryProfileEditor";
import { OnboardingTopicPreview, OnboardingTopics } from "./OnboardingTopics";
import type { ActiveProfile, Persona } from "./Onboarding";
import { depthLabels, roleExample, roleTemplates } from "./onboardingRoles";
import type { RoleTemplate } from "./onboardingRoles";
import { kinds } from "./api";
import type { CatalogDomain, DiscoveryQuerySuggestion } from "./types";

type Props = {
  profile: Persona;
  onChange: Dispatch<SetStateAction<Persona>>;
  catalog: CatalogDomain[];
  roles?: RoleTemplate[];
  hasModel: boolean;
  onConnectModel: () => void;
  onExtract: () => void;
  active?: ActiveProfile | null;
  querySuggestion?: DiscoveryQuerySuggestion;
};

export function OnboardingIdentity({ profile, onChange, catalog, roles, hasModel, onConnectModel, onExtract, active, querySuggestion }: Props) {
  const availableRoles = roles?.length ? roles : roleTemplates;
  const directions = (profile.discovery_directions ?? []).filter((direction) => profile.domains.includes(direction.domain));
  const roleSelected = (role: RoleTemplate) => active
    ? directions.some((direction) => direction.id === `role-${role.id}`)
    : profile.occupation === role.occupation;
  const avoidTerms = [...new Set(directions.flatMap((direction) => direction.avoid_terms))];
  const update = <K extends keyof Persona,>(key: K, value: Persona[K]) =>
    onChange((current) => ({ ...current, [key]: value }));

  function resolveRoleTopics(role: RoleTemplate, existingDomains: string[]) {
    return role.topics.map(([id, fallback]) => {
      const domain = catalog.find((entry) => entry.id === id);
      return existingDomains.find((name) => name === domain?.name || domain?.aliases?.includes(name)) ?? domain?.name ?? fallback;
    });
  }

  const [focusState, setFocusState] = useState<{ cat: string; n: number }>({ cat: "", n: 0 });

  function applyRole(index: number) {
    const role = availableRoles[index];
    if (!role) return;
    const firstDomain = catalog.find((d) => d.id === role.topics[0]?.[0]);
    const nextCat = firstDomain?.parent || firstDomain?.group || "";
    if (nextCat) setFocusState((prev) => ({ cat: nextCat, n: prev.n + 1 }));
    onChange((current) => {
      const prevRole = !active && availableRoles.find((item) => item.occupation === current.occupation && item.id !== role.id);
      const prevRoleTopics = prevRole ? new Set(resolveRoleTopics(prevRole, current.domains)) : new Set<string>();
      const baseDomains = current.domains.filter((name) => !prevRoleTopics.has(name));
      const topics = resolveRoleTopics(role, baseDomains);
      const domains = [...new Set([...baseDomains, ...topics])].slice(0, 30);
      const keptDirections = (current.discovery_directions ?? []).filter(
        (direction) => !prevRole || direction.id !== `role-${prevRole.id}`,
      );
      const id = `role-${role.id}`;
      const addDirection = domains.includes(topics[0]) && keptDirections.length < 12 &&
        !keptDirections.some((direction) => direction.id === id);
      return {
        ...current,
        ...(!active && {
          occupation: role.occupation,
          goal: role.goal,
          depth: role.depth,
          description: roleExample(role),
        }),
        domains,
        discovery_directions: addDirection ? [...keptDirections, {
          id, domain: topics[0], name: role.focus, question: role.goal,
          terms: role.terms, avoid_terms: role.avoidTerms, depth: "inherit", evidence: role.evidence,
          quote: role.focus, origin: "manual", query: "", public_search: false, examples: [],
        }] : keptDirections,
      };
    });
  }

  return (
    <>
      <section className="onb-role-templates" aria-labelledby="onb-role-title">
        <div className="onb-role-header">
          <h2 id="onb-role-title">{active ? "按角色追加关注主题" : "我是……（点一个，自动选好主题）"}</h2>
          <p className="onb-muted">{active ? "可选多个角色，保留已有身份、目标、主题和研究方向。" : "一键填好角色、目标和关注主题，之后都可以改。"}</p>
        </div>
        <div className="onb-role-grid">
          {availableRoles.map((role, index) => (
            <button key={role.id} type="button" className={`onb-role-card${roleSelected(role) ? " active" : ""}`}
              aria-pressed={roleSelected(role)}
              onClick={() => applyRole(index)}>
              <strong>{role.occupation}</strong>
              <small>{role.focus}</small>
              <ArrowDownRight size={15} aria-hidden="true" />
            </button>
          ))}
        </div>
      </section>

      <div className="onb-step2-workbench">
        <div className="onb-step2-main">
          <section className="onb-identity-form" aria-label="填写身份与自述">
            <div className="onb-identity-row-3">
              <label>
                职业或角色
                <input maxLength={500} value={profile.occupation} placeholder="例如平台工程师、临床研究者"
                  onChange={(event) => update("occupation", event.target.value)} />
              </label>
              <label>
                期望深度
                <select value={profile.depth} onChange={(event) => update("depth", event.target.value as Persona["depth"])}>
                  {Object.entries(depthLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
              </label>
              <label>
                核心目标
                <input maxLength={4000} value={profile.goal} placeholder="例如比较方案、跟踪证据或准备决策"
                  onChange={(event) => update("goal", event.target.value)} />
              </label>
            </div>

            <div className="onb-identity-bio">
              <div className="onb-identity-bio-head">
                <label htmlFor="onb-profile-bio">
                  自述 <span className="onb-muted">选填</span>
                </label>
                <div className="onb-extract-action">
                  {hasModel ? (
                    <button className="onb-primary" type="button" disabled={!profile.description.trim()} onClick={onExtract}>
                      <Sparkles size={14} aria-hidden="true" /> AI 提取关注主题与研究方向 <small>消耗 Token</small>
                    </button>
                  ) : (
                    <p className="onb-muted">可直接勾选下方主题，也可<button className="onb-linkbtn" type="button"
                      onClick={onConnectModel}>返回第 1 步配置模型</button>，请 AI 整理自述。</p>
                  )}
                </div>
              </div>
              <textarea id="onb-profile-bio" rows={2} maxLength={8000} value={profile.description}
                placeholder="我主要研究或负责……希望持续跟踪……希望减少……"
                onChange={(event) => update("description", event.target.value)} />
            </div>
          </section>

          <div className="onb-section-divider">
            <OnboardingTopics catalog={catalog} selected={profile.domains} focusCategory={focusState.cat} focusNonce={focusState.n} onChange={(domains) => update("domains", domains)} />
          </div>
        </div>

        <aside className="onb-step2-rail" aria-label="偏好与主题预览">
          <section className="onb-identity-preview" aria-label="发现偏好预览" aria-live="polite">
            <h3><ListFilter size={17} aria-hidden="true" /> 发现偏好预览</h3>
            <dl>
              <div><dt>角色与目标</dt><dd>{[profile.occupation.trim(), profile.goal.trim()].filter(Boolean).join(" · ") || "填写后可在这里核对"}</dd></div>
              <div><dt>来源推荐</dt><dd>{profile.domains.length ? profile.domains.join("、") : "选主题后匹配该领域的来源"}</dd></div>
              <div><dt>筛选偏好</dt><dd>{depthLabels[profile.depth]}{directions.length ? ` · ${directions.map((direction) => direction.name).filter(Boolean).join("、")}` : ""}</dd></div>
              {avoidTerms.length > 0 && <div><dt>命中此类内容时降权</dt><dd>{avoidTerms.join("、")}</dd></div>}
            </dl>
            <p className="onb-muted">可在高级偏好预览样本，调整方向、证据要求和降级词。</p>
          </section>

          <OnboardingTopicPreview catalog={catalog} selected={profile.domains} onChange={(domains) => update("domains", domains)} />
        </aside>
      </div>

      <details className="onb-optional" open={querySuggestion ? true : undefined}>
        <summary>高级偏好 <span>选填</span></summary>
        <div className="onb-optional-content">
          {querySuggestion && querySuggestion.profileRevision !== active?.revision_id && (
            <p className="onb-muted">画像已更新，请以最新睡梦建议为准。</p>
          )}
          <DiscoveryProfileEditor profile={profile} domains={profile.domains}
            querySuggestion={querySuggestion?.profileRevision === active?.revision_id ? querySuggestion : undefined}
            onChange={(value) => update("discovery_directions", value)} />
          <label>
            代表性材料摘录或摘要
            <textarea rows={3} maxLength={6000} value={profile.calibration_context || ""}
              placeholder="可填一段与你的关注主题相关的资料或工作记录"
              onChange={(event) => update("calibration_context", event.target.value)} />
            <span className="onb-muted">材料保存在本机，只交给已配置为私有边界的模型解析。</span>
          </label>
          <label>
            {profile.calibration_question || "你目前最想解决什么？"}
            <textarea rows={2} maxLength={2000} value={profile.calibration_answer || ""}
              onChange={(event) => update("calibration_answer", event.target.value)} />
          </label>
          <div className="onb-grid">
            <label>
              当前推进任务标题
              <input maxLength={500} value={profile.task_title} placeholder="默认使用知识目标"
                onChange={(event) => update("task_title", event.target.value)} />
            </label>
            <label>
              核心待解问题
              <textarea maxLength={4000} rows={2} value={profile.task_question}
                onChange={(event) => update("task_question", event.target.value)} />
            </label>
            <label>
              本机私有约束（local_only）
              <textarea rows={2} maxLength={8000} value={profile.private_constraints}
                placeholder="例如内部工作目标或资料使用要求"
                onChange={(event) => update("private_constraints", event.target.value)} />
            </label>
            <label>
              默认工作产物形式
              <select value={profile.output_kind}
                onChange={(event) => update("output_kind", event.target.value as Persona["output_kind"])}>
                {Object.entries(kinds).map(([id, name]) => <option key={id} value={id}>{name}</option>)}
              </select>
            </label>
          </div>
          <div className="onb-languages">
            <span>资料语言（至少一种）</span>
            {(["zh", "en"] as const).map((lang) => (
              <label key={lang}>
                <input type="checkbox" checked={profile.languages.includes(lang)}
                  disabled={profile.languages.length === 1 && profile.languages.includes(lang)}
                  onChange={(event) => update("languages", event.target.checked
                    ? [...profile.languages, lang] : profile.languages.filter((value) => value !== lang))} />
                {lang === "zh" ? "中文" : "英文"}
              </label>
            ))}
          </div>
        </div>
      </details>
    </>
  );
}
