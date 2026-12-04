import { EVALUATION_OPTIONS, normalizeUnifiedVerdict, UNIFIED_VERDICT_LABELS } from "./EvaluationBadge";
import { TechnicalReadingAction } from "./TechnicalReading";
import type { LearningReference } from "./types";

export function LearningEvidence({ references }: { references: LearningReference[] }) {
  if (!references.length) return null;
  return (
    <ul className="mica-learning-evidence">
      {references.map((ref, index) => {
        const verdict = normalizeUnifiedVerdict(ref.verdict);
        const option = verdict ? EVALUATION_OPTIONS.find((item) => item.verdict === verdict) : undefined;
        return <li key={ref.id || ref.candidate_id || index}>
          <span>{ref.url?.startsWith("https://")
            ? <a href={ref.url} target="_blank" rel="noreferrer">{ref.title}</a>
            : ref.title}{option ? ` · ${option.icon} ${option.label}` : verdict ? ` · ${UNIFIED_VERDICT_LABELS[verdict]}` : ""}{ref.reason ? ` · ${ref.reason}` : ""}</span>
          {ref.candidate_id && <TechnicalReadingAction targetType="candidate" targetId={ref.candidate_id} label="查看材料与评价" />}
        </li>;
      })}
    </ul>
  );
}
