import type { DeepIntelFinding, DomainBranch } from "./types";

// 深挖证据影响徽章：发现页专题卡片与工坊流式卡片共用单一真源
export const DEEP_INTEL_IMPACT: Record<DeepIntelFinding["impact"], [tone: string, label: string]> = {
  new_evidence: ["mica", "新证据"],
  gap_fill: ["info", "填补缺口"],
  data_update: ["violet", "数据更新"],
  counter_evidence: ["warn", "反例/纠偏"],
};

export function branchMatchKey(domain: string, name: string): string {
  return `${domain.trim().toLowerCase()}\0${name.trim().toLowerCase()}`;
}

export function findingDisplay(f: DeepIntelFinding) {
  let host = "";
  try {
    host = f.url ? new URL(f.url).hostname.replace(/^www\./, "") : "";
  } catch {
    host = "";
  }
  const slash = f.source.indexOf(" / ");
  const publisher = host && slash >= 0 ? f.source.slice(slash + 3) : f.source;
  const meta = [
    publisher,
    f.published_at && `发布 ${f.published_at.slice(0, 10)}`,
    f.created_at && `收录 ${f.created_at.slice(0, 10)}`,
  ].filter(Boolean).join(" · ");
  const [tone, impactLabel] = DEEP_INTEL_IMPACT[f.impact] || DEEP_INTEL_IMPACT.new_evidence;
  return { host, publisher, meta, tone, impactLabel };
}

export function findActiveBranch(
  branches: DomainBranch[],
  domain: string,
  name: string,
): DomainBranch | undefined {
  const key = branchMatchKey(domain, name);
  return branches.find((b) => !b.archived && branchMatchKey(b.domain, b.name) === key);
}
