import { useEffect, useState } from "react";
import { Check, Plus, Rss, Search, X } from "lucide-react";
import { SourceTierBadge } from "./discoveryDisplay";
import type { CatalogDomain } from "./types";

const MAX_TOPICS = 30;

function normalize(value: string) {
  return value.normalize("NFKC").trim().toLowerCase().replace(/\s+/g, " ");
}

function buildCatalogLookup(catalog: CatalogDomain[]) {
  const byTerm = new Map(catalog.flatMap((domain) =>
    [domain.name, ...(domain.aliases ?? []), domain.id].map((term) => [normalize(term), domain] as const)));
  return (value: string) => byTerm.get(normalize(value));
}

export function OnboardingTopics({ catalog, selected, onChange, focusCategory, focusNonce }: {
  catalog: CatalogDomain[];
  selected: string[];
  onChange: (topics: string[]) => void;
  focusCategory?: string;
  focusNonce?: number;
}) {
  const [search, setSearch] = useState("");
  const [activeKey, setActiveKey] = useState("");
  useEffect(() => {
    if (focusCategory) setActiveKey(focusCategory);
  }, [focusCategory, focusNonce]);
  const query = normalize(search);
  const findDomain = buildCatalogLookup(catalog);
  const matches = catalog;
  // 按学科大类分组；保持后端返回顺序（大类顺序由目录数据决定）。
  const categoryOrder: string[] = [];
  const byCategory = new Map<string, CatalogDomain[]>();
  for (const domain of matches) {
    const key = domain.parent || domain.group || "other";
    if (!byCategory.has(key)) {
      byCategory.set(key, []);
      categoryOrder.push(key);
    }
    byCategory.get(key)!.push(domain);
  }
  const categoryLabel = (key: string) =>
    matches.find((domain) => (domain.parent || domain.group) === key)?.parent_label ?? "其他领域";
  const selectedDomainIds = new Set(selected.map((topic) => findDomain(topic)?.id));
  const isSelected = (domain: CatalogDomain) => selectedDomainIds.has(domain.id);
  const atCapacity = selected.length >= MAX_TOPICS;
  const directMatch = findDomain(search);
  const canAdd = Boolean(query) && !directMatch && !atCapacity && !selected.some((topic) => normalize(topic) === query);

  const current = byCategory.has(activeKey) ? activeKey : categoryOrder[0];
  const pickedIn = (key: string) => byCategory.get(key)!.filter(isSelected).length;

  function addSearchTopic() {
    if (directMatch && !atCapacity && !isSelected(directMatch)) {
      onChange([...selected, directMatch.name]);
    } else if (canAdd) {
      onChange([...selected, search.trim()]);
    }
    setSearch("");
  }

  function topicButton(domain: CatalogDomain) {
    const checked = isSelected(domain);
    return (
      <button className="onb-topic-option" key={domain.id} type="button" aria-pressed={checked}
        title={domain.description}
        disabled={!checked && atCapacity}
        onClick={() => onChange(checked
          ? selected.filter((topic) => findDomain(topic)?.id !== domain.id)
          : [...selected, domain.name])}>
        <span>{domain.name}</span>
        {checked ? <Check size={15} aria-hidden="true" /> : <Plus size={15} aria-hidden="true" />}
      </button>
    );
  }

  return (
    <section className="onb-topic-main" aria-label="选择关注主题">
      <div className="onb-topic-toolbar">
        <label className="onb-topic-category">
          学科大类
          <select value={current} onChange={(event) => setActiveKey(event.target.value)}>
            {categoryOrder.map((key) => (
              <option key={key} value={key}>
                {categoryLabel(key)}（{pickedIn(key) ? `已选 ${pickedIn(key)} / ` : ""}{byCategory.get(key)!.length}）
              </option>
            ))}
          </select>
        </label>
        <label className="onb-topic-search">
          没找到？输入后回车，添加自定义主题
          <span>
            <Search size={16} aria-hidden="true" />
            <input value={search} maxLength={160}
              placeholder="例如教育、产品设计、劳动法规"
              onChange={(event) => setSearch(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  addSearchTopic();
                }
              }} />
          </span>
        </label>
      </div>
      {canAdd && (
        <div className="onb-topic-add-row">
          <button className="onb-include-topic" type="button" onClick={addSearchTopic}>
            <Plus size={15} aria-hidden="true" /> 添加自定义主题“{search.trim()}”
          </button>
        </div>
      )}
      {atCapacity && <p className="onb-muted" role="status">最多选择 {MAX_TOPICS} 个主题。</p>}
      <div className="onb-topic-options">{byCategory.get(current)?.map(topicButton)}</div>
    </section>
  );
}

export function OnboardingTopicPreview({ catalog, selected, onChange }: {
  catalog: CatalogDomain[];
  selected: string[];
  onChange: (topics: string[]) => void;
}) {
  const findDomain = buildCatalogLookup(catalog);
  return (
    <section className="onb-topic-preview" aria-label="订阅来源预览">
      <div className="onb-topic-preview-header">
        <Rss size={17} aria-hidden="true" />
        <h2>你将关注</h2>
        <span aria-live="polite">{selected.length} 个主题</span>
      </div>
      {selected.length ? (
        <ul className="onb-topic-preview-list">
          {selected.map((topic) => {
            const domain = findDomain(topic);
            const tiers: string[] = [];
            if (domain?.primary_count) tiers.push(`${domain.primary_count} 个一手研究`);
            if (domain?.authority_count) tiers.push(`${domain.authority_count} 个圈内必读`);
            if (domain?.official_count) tiers.push(`${domain.official_count} 个官方工程`);
            return (
              <li key={topic}>
                <div className="onb-topic-preview-headline">
                  <strong>{topic}</strong>
                  <button type="button" aria-label={`移除 ${topic}`}
                    onClick={() => onChange(selected.filter((value) => value !== topic))}>
                    <X size={15} aria-hidden="true" />
                  </button>
                </div>
                {tiers.length > 0 && (
                  <p className="onb-topic-tier-summary">{tiers.join(" · ")}</p>
                )}
                {domain?.preview_sources?.length ? (
                  <div className="onb-topic-preview-sources">
                    {domain.preview_sources.map((src) => (
                      <div key={src.title} className="onb-topic-preview-src">
                        <SourceTierBadge tier={src.tier} compact />
                        <span>{src.title}</span>
                      </div>
                    ))}
                  </div>
                ) : (
                  <p>{domain?.preview_titles?.length
                    ? domain.preview_titles.join(" · ")
                    : "下一步将自动生成 OpenAlex 全学科一手课题流，并支持粘贴网址自动嗅探。"}</p>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p>选一个主题，即可预览该领域的订阅来源与层级构成。</p>
      )}
    </section>
  );
}
