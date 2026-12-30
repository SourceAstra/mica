import { useState } from "react";
import { confirmDialog, StatusPill } from "./ui";
import type { AuditIssue, MissingEvidence } from "./types";

const relations = { direct: "直接支持", partial: "部分支持", conflict: "存在冲突" };
const outcomes = { resolved: "已补齐", partial: "部分补齐", unresolved: "仍缺证据" };

type Reference = {
  id: string;
  title: string;
  url: string;
  level: "primary" | "secondary";
  quote: string;
  relation: keyof typeof relations;
};
export type Review = {
  id: string;
  count: number;
  items: (MissingEvidence & { issue: number; assessment: string; remaining: string; refs: Reference[] })[];
};
export type GapCheck = { gap: string; status: keyof typeof outcomes; reason: string };
export type Selection = { id: string; ids: string[]; issue?: number };
export type Hunt = { auditId: string; index?: number; focus?: string; assessOnly?: boolean };

export function StudioEvidence({ auditId, issues, gaps, review, checks, blocked, hunt, revise }: {
  auditId: string;
  issues: AuditIssue[];
  gaps: MissingEvidence[];
  review?: Review;
  checks?: GapCheck[];
  blocked: boolean;
  hunt: (request: Hunt) => void;
  revise: (instruction: string, selection?: Selection) => void;
}) {
  const items = review?.items ?? [];
  const [ids, setIds] = useState(() => [...new Set(items.flatMap(item => item.refs.map(r => r.id)))]);
  const picked = items.filter(item => item.refs.some(r => ids.includes(r.id)));
  const plan = new Map<number, AuditIssue>(issues.map((issue, i) => [i, issue]));
  for (const item of picked) {
    if (Number.isInteger(item.issue) && !plan.has(item.issue)) plan.set(item.issue, {
      severity: "revise", section: "补证修订", problem: item.gap, quote: "", fix_action: "",
    });
  }
  const apply = async (scope: "all" | "evidence" | number) => {
    const issue = typeof scope === "number" ? scope : undefined;
    const rows = [...plan].filter(([i]) => scope !== "evidence" && (issue === undefined || issue === i));
    const instruction = rows.length
      ? "请逐条修复以下问题，保持事实严谨且不删减已有关键证据。\n" +
        rows.map(([i, it]) => `[issue=${i} · ${it.section}] ${it.problem} ${it.fix_action}`).join("\n")
      : "按已确认的补证依据合并修订相关段落，保留未核实边界。";
    const related = picked.filter(item => issue === undefined || item.issue === issue);
    if (!review || !related.length) return revise(instruction);
    const refs = related.flatMap(item => item.refs.filter(r => ids.includes(r.id)));
    const sources = [...new Set(refs.map(r => r.id))];
    const conflict = refs.some(ref => ref.relation === "conflict");
    if (await confirmDialog({
      title: "融合改稿并独立复审",
      message: `${rows.length ? `修订 ${rows.length} 项，` : ""}融合 ${sources.length} 个来源，涉及 ${related.length} 项缺口。生成一个新版本并复审，保留原稿，不自动定稿。`,
      hint: conflict ? "已选材料存在冲突，改稿将并列说明分歧。请先核对原始出处。" : "依据为检索摘录，重要参数请打开来源核实。可在版本对比中查看变化。",
      confirmLabel: "确认改稿",
    })) revise(instruction, { id: review.id, ids: sources, issue });
  };
  const resolved = checks?.filter(c => c.status === "resolved");
  if (!plan.size && !gaps.length && !resolved?.length) return null;
  return (
    <section className="workspace-card studio-evidence" aria-label="修改、补证与复审">
      {plan.size > 0 && <>
        <div className="workspace-actions">
          <strong className="workspace-fill">需要修改 ({plan.size})</strong>
          <button type="button" className="workspace-primary" disabled={blocked}
            onClick={() => void apply("all")}>一键修复全部问题</button>
        </div>
        {[...plan].map(([index, it]) => (
          <article className="studio-gap" key={index}>
            <div className="workspace-actions">
              <StatusPill tone={it.severity === "block" ? "danger" : "warn"}>
                {it.severity === "block" ? "必须改" : "建议改"}
              </StatusPill>
              <b className="workspace-fill">{it.section}</b>
              <button type="button" className="workspace-btn" disabled={blocked}
                onClick={() => void apply(index)}>AI 修订</button>
            </div>
            <small>问题：{it.problem}</small>
            {it.quote && <small>原句：「{it.quote}」</small>}
            {it.fix_action && <small style={{ color: "var(--v5-mica-strong)" }}>改法：{it.fix_action}</small>}
            {picked.filter(item => item.issue === index).map(item =>
              <small key={item.gap}>补证 · {item.refs.every(r => ids.includes(r.id))
                ? item.assessment : "按保留的摘录重新判断，未选来源不参与改稿。"}</small>)}
          </article>
        ))}
      </>}
      {Boolean(resolved?.length) && <>
        <strong>独立复审 · 原缺口</strong>
        {resolved?.map(check => <div className="studio-gap" key={check.gap}>
          <div><StatusPill tone="ok">{outcomes[check.status]}</StatusPill> {check.gap}</div>
          <small>{check.reason}</small>
        </div>)}
      </>}
      {gaps.length > 0 && <>
        <div className="workspace-actions">
          <strong className="workspace-fill">待补证 · {gaps.length} 项</strong>
          <button type="button" className="workspace-btn" disabled={blocked}
            onClick={() => hunt({ auditId, assessOnly: true })}>研判已有线索</button>
          {gaps.length > 1 && <button type="button" className="workspace-btn" disabled={blocked}
            onClick={() => hunt({ auditId })}>深挖全部缺口</button>}
        </div>
        {review && <small>已对照正文研判 {review.count} 份检索摘录。
          {items.some(item => !Number.isInteger(item.issue))
            ? "请点「研判已有线索」关联当前修改项。"
            : "可用来源已默认选中，取消勾选会同步更新修改清单。"}</small>}
        {gaps.map((gap, index) => {
          const item = review?.items[index];
          const check = checks?.find(c => c.gap === gap.gap);
          return <article className="studio-gap" key={index}>
            <div className="workspace-actions">
              <b className="workspace-fill">{gap.gap}</b>
              <button type="button" className="workspace-btn" disabled={blocked || !gap.suggested_query}
                onClick={() => hunt({ auditId, index, focus: gap.gap })}>{item ? "继续深挖" : "联网深挖补证"}</button>
            </div>
            {check && <div><StatusPill tone="warn">复审 · {outcomes[check.status]}</StatusPill> {check.reason}</div>}
            {gap.suggested_query && !item && <small>公开检索词 · {gap.suggested_query}</small>}
            {!gap.suggested_query && <small>缺少公开检索词，请重新审计。</small>}
            {item && <>
              <div>{!item.refs.length && <StatusPill tone="neutral">暂无可用依据</StatusPill>} {item.assessment}</div>
              {item.remaining && <small>仍需核实 · {item.remaining}</small>}
              {item.refs.map(ref => <div className="studio-evidence-source" key={ref.id}>
                <label><input type="checkbox" disabled={blocked} checked={ids.includes(ref.id)}
                  onChange={e => setIds(e.target.checked ? [...ids, ref.id] : ids.filter(id => id !== ref.id))} />
                  {relations[ref.relation]} · {ref.level === "primary" ? "一手" : "二手"}线索</label>
                <a href={ref.url} target="_blank" rel="noreferrer">{ref.title} ↗</a>
                <q>{ref.quote}</q>
              </div>)}
            </>}
          </article>;
        })}
        {review && <div className="workspace-actions">
          <small className="workspace-fill">已选 {ids.length} 个来源 · 涉及 {picked.length} 项缺口</small>
          <button type="button" className="workspace-primary" disabled={blocked || !ids.length}
            onClick={() => void apply("evidence")}>融合改稿并复审</button>
        </div>}
      </>}
    </section>
  );
}
