import { useState, type FormEvent } from "react";
import { Crown, FileText, PenLine, Ruler, Sparkles, X } from "lucide-react";
import { api, message } from "./api";
import { queueWriting } from "./PipelineReport";
import type { Output, OutputKind, StudioIdea } from "./types";
import { Modal } from "./ui";

export type CreationDocType =
  | "tech_doc"
  | "wechat_article"
  | "architecture_rfc"
  | "comparison"
  | "paper_review";

/** 目标篇幅档位；与后端 `_TARGET_LENGTH_RANGES` 对齐。 */
export type TargetLength = "short" | "medium" | "long" | "xlong";

export const TARGET_LENGTH_OPTIONS: { id: TargetLength; label: string; hint: string }[] = [
  { id: "short", label: "短篇", hint: "800–1500 字 · 快讯/短评" },
  { id: "medium", label: "中篇", hint: "2500–4000 字 · 公众号长文" },
  { id: "long", label: "长篇", hint: "5000–8000 字 · 技术分享/深度综述" },
  { id: "xlong", label: "超长", hint: "10000–16000 字 · 系列专题/白皮书" },
];

export type CreationRefItem = {
  type: "knowledge_page" | "item" | "note";
  id: string;
  title: string;
  topic?: string;
  trust_tier?: string;
};

export function creationRefs(docs: StudioIdea["knowledge_refs"]): CreationRefItem[] {
  return docs.flatMap((doc): CreationRefItem[] => {
    const type = doc.page_id ? "knowledge_page" : doc.type || "item";
    const id = doc.page_id || doc.id || doc.item_id;
    return id ? [{ type, id, title: doc.title || id, trust_tier: doc.trust_tier }] : [];
  });
}

export type CreateOutputPreset = {
  pipeline?: { idea: string; updated_at: string } | { topic: string; evidence_hash: string };
  onQueued?: () => void;
  notice?: string;
  refs?: CreationRefItem[];
  title?: string;
  docType?: CreationDocType;
  audience?: string;
  instructions?: string;
  prefill?: boolean;
  prefillId?: string;
  sourceId?: string;
  defaultKind?: OutputKind;
};

function refTierLabel(ref: CreationRefItem): string {
  if (ref.type === "note") return "笔记";
  if (ref.type === "knowledge_page") {
    return ref.trust_tier === "human_verified" ? "L3 知识页" : "L2 知识页";
  }
  return "原始资料";
}

function docTypeToKind(docType: CreationDocType, fallback?: OutputKind): OutputKind {
  if (docType === "comparison") return "comparison";
  if (docType === "wechat_article") return "creation_studio";
  if (docType === "tech_doc" || docType === "architecture_rfc" || docType === "paper_review") {
    return "research_memo";
  }
  return fallback || "research_memo";
}

/** 智库与工坊共用的统一发起创作弹窗（只展示已关联文章，默认人工撰稿）。 */
export function CreateOutputModal({
  preset,
  close,
  complete,
}: {
  preset: CreateOutputPreset;
  close: () => void;
  complete: (result: { output: Output } | { queued: true }) => void;
}) {
  const [refs, setRefs] = useState<CreationRefItem[]>(() => {
    const seen = new Set<string>();
    const out: CreationRefItem[] = [];
    for (const r of preset.refs || []) {
      const k = `${r.type}:${r.id}`;
      if (!r.id || seen.has(k)) continue;
      seen.add(k);
      out.push(r);
    }
    return out;
  });
  // 主文：入口正在浏览的文章（prefillId）优先，否则默认首篇；可手动切换。
  const [primaryKey, setPrimaryKey] = useState<string>(() => {
    const pi = (preset.prefillId || "").trim();
    const hit = pi && refs.find((r) => r.id === pi || `${r.type}:${r.id}` === pi);
    return hit ? `${hit.type}:${hit.id}` : refs.length ? `${refs[0].type}:${refs[0].id}` : "";
  });
  const [authorMode, setAuthorMode] = useState<"manual" | "ai">("manual");
  const [docType, setDocType] = useState<CreationDocType>(preset.docType || "tech_doc");
  const [targetLength, setTargetLength] = useState<TargetLength>("medium");
  const [title, setTitle] = useState(preset.title || "");
  const [audience, setAudience] = useState(preset.audience || "研发工程师 / 技术专家");
  const [instructions, setInstructions] = useState(preset.instructions || "");
  const [prefillSource, setPrefillSource] = useState(
    preset.prefill !== undefined ? preset.prefill : refs.length > 0,
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [requestId] = useState(() => crypto.randomUUID());

  // 主文固定排在首位，其余关联文章保持原顺序。
  const orderedRefs = [
    ...refs.filter((r) => `${r.type}:${r.id}` === primaryKey),
    ...refs.filter((r) => `${r.type}:${r.id}` !== primaryKey),
  ];
  const primaryRef = orderedRefs.find((r) => `${r.type}:${r.id}` === primaryKey) || null;

  const pageIds = refs.filter((r) => r.type === "knowledge_page").map((r) => r.id);
  const itemIds = refs.filter((r) => r.type === "item").map((r) => r.id);
  const noteIds = refs.filter((r) => r.type === "note").map((r) => r.id);

  const removeRef = (r: CreationRefItem) => {
    setError("");
    const k = `${r.type}:${r.id}`;
    setRefs((prev) => {
      const next = prev.filter((x) => `${x.type}:${x.id}` !== k);
      if (k === primaryKey) {
        setPrimaryKey(next.length ? `${next[0].type}:${next[0].id}` : "");
      }
      return next;
    });
  };

  const automatic = authorMode === "ai" && preset.pipeline;
  const missingEvidence = !!preset.pipeline && !refs.length;
  const tooMany = !!preset.pipeline && refs.length > 24;
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy || tooMany || (automatic && missingEvidence)) return;
    setBusy(true);
    setError("");
    try {
      // 人工撰稿：以主文为底稿 = 草稿直接预填主文正文；
      // AI 撰稿：以主文为底稿 = 后端 brief 记 use_primary_as_draft，主文占更大上下文并按底稿策略生成。
      const usePrefill = prefillSource && refs.length > 0;
      const payload = {
          kind: docTypeToKind(docType, preset.defaultKind),
          doc_type: docType,
          title: title.trim(),
          audience: audience.trim(),
          instructions: instructions.trim(),
          author_mode: authorMode,
          source_id: preset.sourceId || undefined,
          reference_pages: pageIds,
          reference_items: itemIds,
          reference_notes: noteIds,
          prefill_source: usePrefill,
          prefill_id: usePrefill && primaryRef ? primaryRef.id : "",
          target_length: authorMode === "ai" ? targetLength : "",
          request_id: requestId,
      };
      if (automatic) {
        if (await queueWriting({ ...payload, ...automatic })) complete({ queued: true });
        return;
      }
      const res = await api<{ output: Output }>("/outputs", { method: "POST", body: JSON.stringify(payload) });
      complete(res);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={refs.length > 0 ? `发起创作 · 已关联 ${refs.length} 篇文章` : "发起创作"}
      close={() => {
        if (!busy) close();
      }}
    >
      <form className="workspace-form v5-create-form" onSubmit={submit}>
        {preset.notice && <p className="workspace-note">{preset.notice}</p>}
        {tooMany && <p className="workspace-error" role="alert">单篇最多关联 24 份证据，请移除 {refs.length - 24} 份或更多。</p>}
        {refs.length > 0 && (
          <div className="v5-create-refs" aria-label="主文与关联文章">
            <div className="v5-create-refs-head">
              <strong>
                <FileText size={13} aria-hidden="true" /> 主文与关联文章（{refs.length}）
              </strong>
              <small>主文为创作核心，其余作为关联依据；可点击「设为主文」切换</small>
            </div>
            <ul className="v5-create-reflist">
              {orderedRefs.map((r) => {
                const k = `${r.type}:${r.id}`;
                const isPrimary = k === primaryKey;
                return (
                  <li
                    key={k}
                    className={`v5-create-refitem${isPrimary ? " primary" : ""}`}
                    title={r.title}
                  >
                    {isPrimary ? (
                      <span className="v5-badge mica v5-create-primarybadge">
                        <Crown size={11} aria-hidden="true" /> 主文
                      </span>
                    ) : (
                      <span className="v5-badge neutral">{refTierLabel(r)}</span>
                    )}
                    <span className="v5-create-reftitle">{r.title}</span>
                    {!isPrimary && !busy && (
                      <button
                        type="button"
                        className="v5-create-refpromote"
                        aria-label={`将 ${r.title} 设为主文`}
                        title="设为主文"
                        onClick={() => setPrimaryKey(k)}
                      >
                        设为主文
                      </button>
                    )}
                    {refs.length > 1 && !busy && (
                      <button
                        type="button"
                        className="v5-create-refremove"
                        aria-label={`移除关联文章 ${r.title}`}
                        onClick={() => removeRef(r)}
                      >
                        <X size={12} aria-hidden="true" />
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        <div className="v5-create-modes" role="radiogroup" aria-label="撰稿方式">
          <button
            type="button"
            role="radio"
            aria-checked={authorMode === "manual"}
            className={`v5-create-mode${authorMode === "manual" ? " active" : ""}`}
            disabled={busy}
            onClick={() => { setError(""); setAuthorMode("manual"); }}
          >
            <div className="v5-create-mode-title">
              <PenLine size={14} aria-hidden="true" />
              <strong>人工撰稿</strong>
              <span className="v5-badge ok">默认</span>
            </div>
            <small>直接进入编辑区自由撰写，默认已入定稿流程，可随时直接发布或按需审计</small>
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={authorMode === "ai"}
            className={`v5-create-mode${authorMode === "ai" ? " active" : ""}`}
            disabled={busy || missingEvidence}
            onClick={() => setAuthorMode("ai")}
          >
            <div className="v5-create-mode-title">
              <Sparkles size={14} aria-hidden="true" />
              <strong>AI 撰稿</strong>
            </div>
            <small>{missingEvidence ? "请先关联可核验的公开原文，或选择人工撰稿"
              : preset.pipeline ? "后台起草、独立审计和定稿，提交前确认交付目标，可在创作区查看进度"
              : "进入编辑器后流式撰稿，自动审计和定稿"}</small>
          </button>
        </div>

        {authorMode === "ai" && (
          <div className="v5-create-length" role="radiogroup" aria-label="目标篇幅">
            <span className="v5-create-lengthlabel">
              <Ruler size={13} aria-hidden="true" /> 目标篇幅
              <small>模型会按此预算规划章节深度，并在生成时硬性封顶</small>
            </span>
            <div className="v5-create-lengthopts">
              {TARGET_LENGTH_OPTIONS.map((o) => (
                <button
                  key={o.id}
                  type="button"
                  role="radio"
                  aria-checked={targetLength === o.id}
                  title={o.hint}
                  className={`v5-create-lengthopt${targetLength === o.id ? " active" : ""}`}
                  disabled={busy}
                  onClick={() => setTargetLength(o.id)}
                >
                  <strong>{o.label}</strong>
                  <small>{o.hint.split(" · ")[0]}</small>
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="workspace-two">
          <label>
            输出文档形态
            <select
              value={docType}
              disabled={busy}
              onChange={(e) => setDocType(e.target.value as CreationDocType)}
            >
              <option value="tech_doc">团队技术分享文档（原理细节 + 工程建议）</option>
              <option value="wechat_article">微信公众号长文（痛点切入 + 推草稿箱）</option>
              <option value="architecture_rfc">架构技术调研备忘（RFC 风格）</option>
              <option value="comparison">多方案横向对比分析</option>
              <option value="paper_review">文献 / 论文精读</option>
            </select>
          </label>
          <label>
            目标读者
            <input
              value={audience}
              disabled={busy}
              onChange={(e) => setAudience(e.target.value)}
              placeholder="例如：研发工程师 / 技术专家"
            />
          </label>
        </div>

        <label>
          {authorMode === "ai" ? "文稿标题（留空由 AI 自动拟定）" : "文稿标题"}
          <input
            value={title}
            maxLength={300}
            disabled={busy}
            onChange={(e) => setTitle(e.target.value)}
            placeholder={
              authorMode === "ai"
                ? "留空由 AI 根据主题与关联文章自动提炼"
                : "输入文稿标题（留空将生成默认标题）"
            }
          />
        </label>

        <label>
          写作重点或补充说明（可选）
          <textarea
            rows={2}
            value={instructions}
            disabled={busy}
            onChange={(e) => setInstructions(e.target.value)}
            placeholder="例如：重点讲清核心机制、关键实证参数与边界条件"
          />
        </label>

        {refs.length > 0 && (
          <label className="workspace-inlinecheck v5-create-draftbase" style={{ fontSize: 12.5 }}>
            <input
              type="checkbox"
              checked={prefillSource}
              disabled={busy}
              onChange={(e) => setPrefillSource(e.target.checked)}
            />
            {authorMode === "manual" ? (
              <span>
                以主文为底稿（草稿直接预填
                <strong className="v5-create-draftname">{primaryRef?.title || "主文"}</strong>
                正文，进入后修改）
              </span>
            ) : (
              <span>
                以主文为底稿（AI 以
                <strong className="v5-create-draftname">{primaryRef?.title || "主文"}</strong>
                为核心展开写作，主文占更大上下文预算）
              </span>
            )}
          </label>
        )}

        {error && (
          <p className="workspace-error" role="alert">
            {error}
          </p>
        )}

        <div className="workspace-actions" style={{ marginBottom: 0 }}>
          <button type="submit" className="workspace-primary" disabled={busy || tooMany}>
            {authorMode === "ai" ? (
              <>
                <Sparkles size={14} aria-hidden="true" />{" "}
                {busy ? "正在初始化流水线…" : automatic ? "确认自动写作" : "进入创作区并开始 AI 撰稿"}
              </>
            ) : (
              <>
                <PenLine size={14} aria-hidden="true" />{" "}
                {busy ? "正在创建草稿…" : "进入创作区"}
              </>
            )}
          </button>
          <button type="button" className="workspace-btn" disabled={busy} onClick={close}>
            取消
          </button>
        </div>
      </form>
    </Modal>
  );
}
