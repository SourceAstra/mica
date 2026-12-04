import { useEffect, useState } from "react";
import type { FormEvent } from "react";
import { ArrowUpRight, BookmarkPlus, Check, Clipboard, Download, Pencil } from "lucide-react";
import { api, message } from "./api";
import { MarkdownView } from "./MarkdownView";
import type { GeminiPromptTemplate } from "./TechnicalReading";

type TasteContext = {
  topics: { name: string; depth_floor: number }[];
  preferred_concepts: string[];
  suppressed_concepts: string[];
  prefer_rules: string[];
  suppress_rules: string[];
};

export type ExternalReadingReport = { markdown: string; updated_at: string };

/** 复制提示词兜底文案（与后端 reader_prompts.toml [gemini] 内置层逐字一致；仅防接口未下发/旧后端）。 */
export const DEFAULT_GEMINI_PROMPT: Required<GeminiPromptTemplate> = {
  web_opening: "请只根据当前标签页的原文，用 Markdown 做技术伴读。",
  pdf_opening: "请依据当前共享的 PDF 原文标签页或本轮添加的 PDF 文件，通读全文，用 Markdown 做技术伴读。",
  language_use: "输出语言使用 {language}。",
  language_follow_source: "输出语言沿用原文。",
  terms_rule: "核心专业术语、算法名及缩写保留英文原词（首次出现可附目标语言译名）。",
  evidence: "证据约束：每条结论以 [原文明示] 或 [推断] 标注，推断必须写明依据；数字和关键结论附上可核对的页码、章节、图表或简短原文引用；原文未提及的关键信息明确写「原文未提供」。",
  format_spec: "先输出文档元信息头，再依次使用二级标题（##）分六节撰写，节内用精炼的列表呈现，不写客套开场白和总结废话。",
  meta_header: "文档元信息头：\n- 标题（原文标题 + 目标语言参考译名）\n- 作者 / 出处与时间（如 arXiv 编号、会议/期刊名、年份；缺失写「原文未提供」）\n- 一句话定位（这篇论文用什么方法，在什么前提下解决了什么问题）",
  sections: "依次分六节撰写：\n## 1. 问题与增量\n（要解决的核心痛点、相对最接近前人工作的实质新增，避免泛泛背景）\n## 2. 核心论点\n（作者的核心主张、关键理论结果或核心量化结论，不与第 1 节重复）\n## 3. 关键机制与权衡\n（核心设计动机、具体实现机制、主动放弃的替代方案及其设计代价）\n## 4. 证据与归因（按文档类型适配）\n- 若为实验/系统类：评估方式、核心数据、比较条件、基线是否公平、性能提升来自哪一环。\n- 若为理论/算法类：核心证明思路、关键边界/复杂度推导、结论依赖的关键引理。\n- 若为综述/白皮书/规范类：论证框架、核心论据来源、定量支撑是否充分（缺失定量证据直接说明）。\n## 5. 局限与失效场景\n（模型、定理或系统的隐含假设、适用边界、明确会失效或无增益的场景）\n## 6. 迁移与追问\n（可核验性/落地性：如代码数据可复现性、证明完备性或工程落地门槛；可迁移的设计思想；作者未回答的关键问题）",
  source_url_line: "原文地址 {url}",
  verdict_opening: "基于上面的伴读，请结合我的阅读画像，对这篇文章做「对我的价值研判」。",
  verdict_profile_header: "我的画像：",
  verdict_topic_label: "关注主题与深度底线",
  verdict_preferred_label: "偏好概念",
  verdict_suppressed_label: "排斥概念",
  verdict_prefer_rules_label: "偏好规则",
  verdict_suppress_rules_label: "排斥规则",
  verdict_ask: "请给出：质量等级 A/B/C/D 与一句话理由；与我画像的匹配度（高/中/低）及理由；相对我已有认知的新增点；建议精读、略读（指出章节）或跳过；最弱的一环。区分 [原文明示] 与 [推断]。",
};

export function GeminiReading({
  apiBase,
  revision,
  report,
  sourceUrl,
  attachment,
  onOpenSource,
  privateSource,
  language,
  promptTemplate,
  onReportChange,
  onSaveNote,
  savingNote,
  savedNote,
}: {
  apiBase: string;
  revision: string | null;
  report: ExternalReadingReport | null;
  sourceUrl: string;
  attachment: { kind: "pdf" | null; pdf_url: string; download_url: string };
  onOpenSource: () => void;
  privateSource: boolean;
  language: string;
  /** 后端 reader_prompts.toml [gemini] 下发的提示词模板；缺键回落内置兜底文案。 */
  promptTemplate?: GeminiPromptTemplate;
  onReportChange: (report: ExternalReadingReport | null, revision: string) => void;
  onSaveNote: () => void;
  savingNote: boolean;
  savedNote: boolean;
}) {
  const [draft, setDraft] = useState(report?.markdown || "");
  const [draftRevision, setDraftRevision] = useState(revision);
  const [editing, setEditing] = useState(!report);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState<"" | "main" | "verdict">("");
  const [manualText, setManualText] = useState("");

  useEffect(() => {
    if (editing || report) return;
    setDraft("");
    setEditing(true);
  }, [editing, report]);

  const isPdf = attachment.kind === "pdf";
  // 提示词模板来自后端配置（reader_prompts.toml [gemini]），兜底文案与内置层逐字一致。
  const t = { ...DEFAULT_GEMINI_PROMPT, ...Object.fromEntries(Object.entries(promptTemplate || {}).filter(([, v]) => typeof v === "string" && v)) };
  const prompt = [
    isPdf ? t.pdf_opening : t.web_opening,
    language === "source" ? t.language_follow_source : t.language_use.replace("{language}", language),
    t.terms_rule,
    t.evidence,
    t.format_spec,
    t.meta_header,
    t.sections,
    !privateSource && sourceUrl && !isPdf ? t.source_url_line.replace("{url}", sourceUrl) : "",
  ].filter(Boolean).join("\n");

  async function copyText(text: string, kind: "main" | "verdict") {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(kind);
      setManualText("");
    } catch {
      setCopied("");
      setManualText(text);
    }
  }

  async function copyVerdict() {
    setError("");
    try {
      const { context: c } = await api<{ context: TasteContext }>("/taste-model/public-context");
      const t = { ...DEFAULT_GEMINI_PROMPT, ...Object.fromEntries(Object.entries(promptTemplate || {}).filter(([, v]) => typeof v === "string" && v)) };
      const line = (label: string, items: string[]) => (items.length ? `${label}：${items.join("、")}` : "");
      await copyText([
        t.verdict_opening,
        t.verdict_profile_header,
        line(t.verdict_topic_label, c.topics.map((x) => `${x.name}(深度 ${x.depth_floor})`)),
        line(t.verdict_preferred_label, c.preferred_concepts),
        line(t.verdict_suppressed_label, c.suppressed_concepts),
        line(t.verdict_prefer_rules_label, c.prefer_rules),
        line(t.verdict_suppress_rules_label, c.suppress_rules),
        t.verdict_ask,
      ].filter(Boolean).join("\n"), "verdict");
    } catch (e) {
      setError(message(e));
    }
  }

  async function changeReport(markdown: string | null) {
    if (!revision || saving) return;
    setSaving(true);
    setError("");
    try {
      const result = await api<{ external_report: ExternalReadingReport | null }>(`${apiBase}/external-report`, {
        method: markdown === null ? "DELETE" : "PUT",
        body: JSON.stringify({ revision, ...(markdown === null ? {} : { markdown }) }),
      });
      onReportChange(result.external_report, revision);
      setDraft(result.external_report?.markdown || "");
      setDraftRevision(revision);
      setEditing(!result.external_report);
    } catch (e) {
      setError(message(e));
    } finally {
      setSaving(false);
    }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (draft.trim()) void changeReport(draft);
  }

  const copyAction = (
    <>
      <button type="button" className="v5-btn soft" onClick={() => void copyText(prompt, "main")}>
        {copied === "main" ? <Check size={14} aria-hidden="true" /> : <Clipboard size={14} aria-hidden="true" />}
        {copied === "main" ? "已复制提示词" : isPdf ? "复制 PDF 伴读提示词" : "复制提示词"}
      </button>
      <button type="button" className="v5-btn soft" onClick={() => void copyVerdict()}>
        {copied === "verdict" ? <Check size={14} aria-hidden="true" /> : <Clipboard size={14} aria-hidden="true" />}
        {copied === "verdict" ? "已复制研判提示词" : "复制价值研判（读完后追问）"}
      </button>
    </>
  );

  const handoff = (
    <div className="tr-gemini-handoff">
      {privateSource && <p>这是本地资料。请确认可以分享，再把原件交给 Gemini。</p>}
      {isPdf ? (
        <div className="tr-gemini-pdf-handoff">
          <h4>用 Chrome Gemini 阅读 PDF</h4>
          {attachment.pdf_url ? (
            <>
              <div className="tr-guide-actions">
                <a className="v5-btn primary" href={attachment.pdf_url} target="_blank" rel="noreferrer">
                  <ArrowUpRight size={14} aria-hidden="true" /> 打开原文
                </a>
                {copyAction}
              </div>
              <p>在现有 Gemini 对话中用「@」选中新开的 PDF 标签页。确认共享栏显示该 PDF，再粘贴提示词。</p>
              {attachment.download_url && <p>侧栏提供「添加文件」时，也可选取原件。需要本机副本时，可 <a
                className="tr-sublink" href={attachment.download_url} download>
                <Download size={13} aria-hidden="true" /> 另存 PDF 到设备
              </a>。</p>}
            </>
          ) : (
            <button type="button" className="v5-btn" onClick={onOpenSource}>前往原文区下载 PDF</button>
          )}
        </div>
      ) : (
        <>
          <p>在原文标签页点击 Chrome 工具栏的「问问 Gemini」，粘贴提示词。</p>
          <div className="tr-guide-actions">
            {sourceUrl && <a className="v5-btn" href={sourceUrl} target="_blank" rel="noreferrer">
              <ArrowUpRight size={14} aria-hidden="true" /> 打开原文
            </a>}
            {copyAction}
          </div>
        </>
      )}
      <p>Gemini 的可用性和额度依你的 Google 账号而定。</p>
      {manualText && <textarea className="tr-gemini-text" rows={5} readOnly
        aria-label="手动复制提示词" value={manualText} onFocus={(event) => event.currentTarget.select()} />}
    </div>
  );

  return (
    <section className="tr-gemini" aria-label="Gemini 伴读">
      <header className="tr-guide-heading">
        <h3>Gemini 伴读</h3>
        <span className="v5-badge mica">Mica 0 Token</span>
      </header>
      {!report && handoff}

      {error && <p className="workspace-error" role="alert">{error}</p>}
      {!revision && <p className="workspace-note">原件暂时无法绑定，刷新后再导入伴读结果。</p>}

      {editing ? (
        <form className="tr-gemini-result" onSubmit={save}>
          <label className="tr-gemini-field">
            粘贴 Gemini 的伴读结果
            <textarea className="tr-gemini-text" rows={8} value={draft} disabled={saving}
              onChange={(event) => {
                if (!draft.trim()) setDraftRevision(revision);
                setDraft(event.target.value);
              }} placeholder="接受 Markdown 或纯文本" />
          </label>
          {draft.trim() && draftRevision !== revision && (
            <p className="workspace-note" role="status">原文版本已更新。请核对结果对应当前原文后再保存。</p>
          )}
          <div className="tr-guide-actions">
            <button type="submit" className="v5-btn primary" disabled={!revision || !draft.trim() || saving}>
              {saving ? "正在保存…" : "保存伴读结果"}
            </button>
            {report && <button type="button" className="v5-btn" disabled={saving} onClick={() => {
              setDraft(report.markdown);
              setError("");
              setEditing(false);
            }}>取消编辑</button>}
          </div>
        </form>
      ) : report && (
        <div className="tr-gemini-result">
          <div className="tr-gemini-report-head">
            <span className="tr-provenance">Gemini 外部导入 · 引文待核对</span>
            <div className="tr-guide-actions">
              <button type="button" className="v5-btn soft" disabled={savingNote || savedNote || saving} onClick={onSaveNote}>
                {savedNote ? <Check size={14} aria-hidden="true" /> : <BookmarkPlus size={14} aria-hidden="true" />}
                {savedNote ? "已存笔记" : "存为智库笔记"}
              </button>
              <button type="button" className="v5-btn" disabled={saving} onClick={() => {
                setDraft(report.markdown);
                setDraftRevision(revision);
                setError("");
                setEditing(true);
              }}>
                <Pencil size={14} aria-hidden="true" /> 编辑
              </button>
            </div>
          </div>
          <MarkdownView content={report.markdown} allowRemoteImages={false} />
          <button type="button" className="v5-btn tr-gemini-remove" disabled={!revision || saving || savingNote} onClick={() => {
            if (window.confirm("删除这篇原文的 Gemini 伴读结果？")) void changeReport(null);
          }}>删除导入结果</button>
        </div>
      )}
      {report && (
        <details className="tr-gemini-handoff-details">
          <summary>查看 Gemini 操作步骤</summary>
          {handoff}
        </details>
      )}
    </section>
  );
}
