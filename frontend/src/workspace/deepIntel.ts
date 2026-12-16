import type { DeepIntelFinding, DomainBranch } from "./types";

// 深挖证据影响徽章：发现页专题卡片与工坊流式卡片共用单一真源
export const DEEP_INTEL_IMPACT: Record<DeepIntelFinding["impact"], [tone: string, label: string]> = {
  new_evidence: ["mica", "新证据"],
  gap_fill: ["info", "填补缺口"],
  data_update: ["neutral", "数据更新"],
  counter_evidence: ["warn", "反例/纠偏"],
};

export function branchMatchKey(domain: string, name: string): string {
  return `${domain}\0${name.trim().toLowerCase()}`;
}

export function findActiveBranch(
  branches: DomainBranch[],
  domain: string,
  name: string,
): DomainBranch | undefined {
  const key = branchMatchKey(domain, name);
  return branches.find((b) => !b.archived && branchMatchKey(b.domain, b.name) === key);
}
