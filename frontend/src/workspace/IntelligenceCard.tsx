import { useEffect, useState } from "react";
import { ArrowUpRight, Bookmark, Check, ChevronDown, FilterX, Sparkles } from "lucide-react";
import { EvaluationBadge } from "./EvaluationBadge";
import { TechnicalReadingAction } from "./TechnicalReading";
import { DiscoveryPaperActions } from "./DiscoveryPaperActions";
import { adapterLabels, discoveryDate, formatPublishedDate } from "./discoveryDisplay";
import { libraryLocation } from "./routes";
import type { DiscoveryCandidate } from "./types";

const evidenceLabels: Record<string, string> = {
  primary: "一手证据",
  secondary: "深度解析",
};

export function IntelligenceCard({
  entry,
  timezone,
  showDomain,
  saving,
  busy,
  keptItemId,
  keptPageId,
  onKeep,
  onReadingKept,
  onPaperKept,
  onOpenKnowledge,
  onOpenSignals,
}: {
  entry: DiscoveryCandidate;
  timezone: string;
  showDomain: boolean;
  saving: boolean;
  busy: boolean;
  keptItemId?: string | null;
  keptPageId?: string;
  onKeep: () => void;
  onReadingKept: (itemId: string) => void;
  onPaperKept: () => void;
  onOpenKnowledge?: (id: string) => void;
  onOpenSignals?: () => void;
}) {
  const brief = entry.brief;
  const title = brief?.title || entry.title;
  const language = brief?.language !== "source" ? brief?.language : undefined;

  const stage =
    entry.analysis?.stage ??
    (entry.view === "filtered" ? "filtered" : entry.view === "intelligence" ? "passed" : "unprocessed");
  const substage =
    entry.analysis?.substage ??
    (entry.view === "needs_excerpt"
      ? "needs_excerpt"
      : entry.view === "pending"
        ? "pending"
        : entry.view === "filtered"
          ? entry.model_uid
            ? "model_filtered"
            : "rule_filtered"
          : brief?.method === "model"
            ? "model"
            : "source");

  const whyYou = entry.analysis?.why_you || brief?.why_you || "";
  const depth = entry.analysis?.depth ?? brief?.depth ?? null;
  const evidenceLevel = entry.analysis?.evidence_level || brief?.evidence_level || "";
  const topicBranch = entry.analysis?.topic_branch || brief?.topic_branch || "";
  const signal = entry.signal;
  const published = formatPublishedDate(entry.published_at, timezone);
  const [evalState, setEvalState] = useState(entry.evaluation ?? null);

  useEffect(() => {
    setEvalState(entry.evaluation ?? null);
  }, [entry.evaluation, entry.id]);

  return (
    <article className={`intelligence-article stage-${stage}`}>
      <h4 lang={language}>{title}</h4>
      <div className="intelligence-stage-bar">
        <div className="intelligence-stage-badges">
          {stage === "unprocessed" && (
            <>
              <span className="stage-badge pending">
                {substage === "needs_excerpt" ? "仅采集 · 待补原文摘录" : "仅采集 · 待 AI 筛选"}
              </span>
            </>
          )}
          {stage === "passed" && (
            <>
              <span className="stage-badge passed">
                <Sparkles size={11} aria-hidden="true" />
                {substage === "model" ? "AI 已提炼" : "规则匹配"}
              </span>
              {signal ? (
                signal.is_headline ? (
                  <span className="stage-badge headline v5-tabular">
                    已入今日简报 · {signal.tier} · {signal.score.toFixed(1)}分
                  </span>
                ) : !signal.dismissed ? (
                  <button
                    type="button"
                    className="stage-badge signal-link v5-tabular"
                    onClick={onOpenSignals}
                    title="在「AI 精选信号」视图中查看该信号簇"
                  >
                    ◎ 已入信号探索 · {signal.tier} · {signal.score.toFixed(1)}分
                  </button>
                ) : (
                  <span className="stage-badge raw">已从信号流剔除</span>
                )
              ) : (
                <span className="stage-badge raw">已通过 · 待聚簇</span>
              )}
            </>
          )}
          {stage === "filtered" && (
            <span className="stage-badge filtered">
              <FilterX size={11} aria-hidden="true" />
              {substage === "model_filtered" ? "AI 已过滤" : "规则降噪"}
            </span>
          )}
          <EvaluationBadge
            targetType="candidate"
            targetId={entry.id}
            visibility="public_source"
            evaluation={evalState}
            size="sm"
            align="left"
            onEvaluated={(res) => setEvalState(res.evaluation)}
          />
        </div>

        <div className="intelligence-article-meta">
          <span>{entry.source_title}</span>
          <span>{adapterLabels[entry.adapter]}</span>
          {showDomain && <span>{entry.domain}</span>}
          {published && (
            <time dateTime={published.iso} title={`原文发表时间：${published.raw}`}>
              发表 {published.label}
            </time>
          )}
          <time dateTime={entry.seen_at}>收录 {entry.collected_day}</time>
        </div>
      </div>

      {stage === "unprocessed" && (
        <>
          {entry.excerpt ? (
            <div className="intelligence-raw-excerpt">
              <span className="intelligence-raw-tag">原始采集短摘（尚未经 AI 筛选）</span>
              <p>{entry.excerpt}</p>
            </div>
          ) : (
            <p className="workspace-note">
              {substage === "needs_excerpt"
                ? "刚从知识源抓回标题与链接，待补齐正文短摘后再进入 AI 筛选。"
                : "已抓回短摘，等待 AI 筛选与提炼（每日定时或手动触发）。"}
            </p>
          )}
        </>
      )}

      {stage === "passed" && (
        <>
          {(whyYou || depth || evidenceLevel === "primary" || topicBranch) && (
            <div className="intelligence-why-you">
              {whyYou && <span className="intelligence-why-text">匹配理由：{whyYou}</span>}
              <div className="intelligence-why-tags v5-tabular">
                {depth && <span className="v5-badge neutral">L{depth}</span>}
                {evidenceLevel && evidenceLabels[evidenceLevel] && (
                  <span className={`v5-badge ${evidenceLevel === "primary" ? "ok" : "neutral"}`}>
                    {evidenceLabels[evidenceLevel]}
                  </span>
                )}
                {topicBranch && <span className="v5-badge neutral">专题 · {topicBranch}</span>}
              </div>
            </div>
          )}
          {brief && (
            <>
              <div className="intelligence-byline">
                <span className={brief.method === "model" ? "intelligence-method intelligence-method-model" : "intelligence-method"}>
                  {brief.method === "model" ? "AI 摘要" : "来源摘录"}
                </span>
                {brief.topic && <span>{brief.topic}</span>}
              </div>
              <p className="intelligence-summary" lang={language}>{brief.core_claim || brief.summary}</p>
              {brief.core_result && brief.core_result !== (brief.core_claim || brief.summary) && <p className="technical-reading-card-result" lang={language}><strong>核心结果</strong>{brief.core_result}</p>}
            </>
          )}
        </>
      )}

      {stage === "filtered" && (
        <>
          <div className="intelligence-filter-box">
            <strong>过滤依据</strong>
            <span>{entry.reason || "未达到当前关注标准或规则阈值"}</span>
          </div>
          {entry.excerpt && (
            <p className="intelligence-filtered-excerpt">{entry.excerpt}</p>
          )}
        </>
      )}

      {entry.excerpt_processing?.error && !entry.excerpt && (
        <p className="workspace-note">
          补摘失败 · {entry.excerpt_processing.error}
          {entry.excerpt_processing.exhausted
            ? " · 已达重试上限"
            : entry.excerpt_processing.next_attempt_at
              ? ` · 下次尝试 ${discoveryDate(entry.excerpt_processing.next_attempt_at, timezone)}`
              : ""}
        </p>
      )}

      {stage === "passed" && brief && brief.key_points.length > 0 && (
        <div className="intelligence-highlights">
          <strong>来源要点</strong>
          <ul>{brief.key_points.map((point) => <li key={point}>{point}</li>)}</ul>
        </div>
      )}

      <footer className="intelligence-article-actions">
        <TechnicalReadingAction
          targetType="candidate"
          targetId={entry.id}
          onEvaluated={(res) => setEvalState(res.evaluation)}
          onKept={onReadingKept}
        />
        <a href={entry.url} target="_blank" rel="noreferrer" className="intelligence-link">
          阅读原文 <ArrowUpRight size={15} aria-hidden="true" />
        </a>

        {entry.paper ? (
          <DiscoveryPaperActions
            key={entry.paper.candidate_id}
            paper={entry.paper}
            title={entry.title}
            suggestedTopic={entry.domain}
            onSaved={onPaperKept}
            disabled={busy}
          />
        ) : keptItemId ? (
          keptPageId && onOpenKnowledge ? (
            <button
              type="button"
              className="v5-badge solid-mica"
              onClick={() => onOpenKnowledge(keptPageId)}
              style={{ cursor: "pointer" }}
            >
              <Check size={13} aria-hidden="true" /> 已收入智库 (L2)
            </button>
          ) : (
            <a href={libraryLocation("materials", keptItemId)} className="v5-badge solid-mica">
              <Check size={13} aria-hidden="true" /> 已收入智库 (L2)
            </a>
          )
        ) : (
          <button type="button" className="v5-btn soft" disabled={busy} onClick={onKeep}>
            <Bookmark size={14} aria-hidden="true" />
            {saving ? "锚定入库中…" : stage === "filtered" ? "手动捞回并收入智库" : "收入智库 (L2)"}
          </button>
        )}
      </footer>

      <details className="intelligence-basis">
        <summary><ChevronDown size={15} aria-hidden="true" /> 来源与处理记录</summary>
        <dl>
          {title !== entry.title && <div><dt>原标题</dt><dd>{entry.title}</dd></div>}
          {entry.published_at && (
            <div><dt>来源日期</dt><dd>{entry.published_at}</dd></div>
          )}
          <div><dt>收录时间</dt><dd>{discoveryDate(entry.seen_at, timezone)}</dd></div>
          {entry.screened_at && (
            <div><dt>筛选时间</dt><dd>{discoveryDate(entry.screened_at, timezone)}</dd></div>
          )}
          {entry.model_uid && <div><dt>筛选模型</dt><dd>{entry.model_uid}</dd></div>}
          {entry.reason && <div><dt>筛选记录</dt><dd>{entry.reason}</dd></div>}
          {entry.excerpt_processing && <div><dt>补摘尝试</dt><dd>{entry.excerpt_processing.attempts} 次</dd></div>}
        </dl>
      </details>
    </article>
  );
}
