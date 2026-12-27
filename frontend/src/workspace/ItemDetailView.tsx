import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { Download, ExternalLink, Tag, Trash2 } from "lucide-react";
import { api, itemStatusLabels, message } from "./api";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { DocumentReadingToolbar, type DocumentSidePanel } from "./DocumentReadingToolbar";
import { MarkdownView } from "./MarkdownView";
import { libraryPdfUrl, PdfOriginalFrame } from "./PdfOriginal";
import { WebOriginalFrame } from "./webOriginal";
import { RelatedDocsPanel, type ThemeSynthesisPayload } from "./RelatedDocsPanel";
import { libraryLocation, settingsLocation } from "./routes";
import { SilentEvaluationBadge } from "./TechnicalReading";
import { TopicTagsModal } from "./TopicTagsModal";
import type { Item, ReadingEvaluation } from "./types";
import { Empty, FullscreenButton, LocalBadge, Modal, WorkspaceDetail, useFullscreen } from "./ui";

export function ItemDetailView({
  itemId,
  domains = [],
  updated,
  create,
  published,
  onDeleted,
  openItemId,
  openKnowledge,
  onSynthesizeWithTheme,
}: {
  itemId: string;
  domains?: string[];
  updated: () => void;
  create: (item: Item) => void;
  published: (pageId: string) => void;
  onDeleted?: () => void;
  openItemId?: (id: string) => void;
  openKnowledge?: (id: string) => void;
  onSynthesizeWithTheme?: (payload: ThemeSynthesisPayload) => void;
}) {
  const [data, setData] = useState<{
      item: Item;
      text: string;
      truncated: boolean;
      evaluation?: ReadingEvaluation | null;
    } | null>(null),
    [excerpt, setExcerpt] = useState(""),
    [conditions, setConditions] = useState(""),
    [pubTitle, setPubTitle] = useState(""),
    [changeKind, setChangeKind] = useState("NEW"),
    [withdrawReason, setWithdrawReason] = useState(""),
    [showWithdraw, setShowWithdraw] = useState(false),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [localizing, setLocalizing] = useState(false),
    [retry, setRetry] = useState(0),
    [sideTab, setSideTab] = useState<DocumentSidePanel>("details"),
    [sideCollapsed, setSideCollapsed] = useState(false),
    [showSource, setShowSource] = useState(false),
    [textOnly, setTextOnly] = useState(false),
    [topicsOpen, setTopicsOpen] = useState(false),
    [confirmDelete, setConfirmDelete] = useState(false);
  const [fullscreen, setFullscreen] = useFullscreen();
  const localizeOp = useRef<AiOperation | null>(null);
  const item = data?.item;
  const itemPath = `/library/${encodeURIComponent(itemId)}`;
  const isMarkdown = item?.media_type === "text/markdown" || /\.(md|markdown)$/i.test(item?.filename ?? "");
  const isPage = item?.media_type === "text/html";
  const isPdf = item?.media_type === "application/pdf";
  const pdfUrl = isPdf ? libraryPdfUrl(itemId) : "";
  // 带公开网页出处的资料（含历史快照条目）：详情页默认展示网页原件，首次打开自动补抓
  const isWeb = Boolean(item && item.visibility === "public_source" && !isPdf && /^https?:\/\//i.test(item.origin_url ?? ""));
  const localized = item?.material?.language_mode === "model";
  const hasRelated = Boolean(openItemId && openKnowledge && onSynthesizeWithTheme);
  const panelId = `material-preparation-${itemId}`;
  const onEvaluated = (evaluation: ReadingEvaluation) =>
    setData((current) => current && { ...current, evaluation });

  const openReview = () => {
    setSideTab("details");
    setSideCollapsed(false);
    requestAnimationFrame(() => document.getElementById(panelId)?.scrollIntoView({ block: "start" }));
  };

  // 历史条目还没有网页原件：自适应原件框会自动补抓（后端缺省重取升级），详情页默认即原件

  const refreshItem = () => {
    setRetry((value) => value + 1);
    updated();
  };

  useEffect(() => {
    let live = true;
    const controller = new AbortController();
    setData(null);
    setError("");
    api<{ item: Item; text: string; truncated: boolean; evaluation?: ReadingEvaluation | null }>(
      itemPath,
      { signal: controller.signal },
    )
      .then((d) => {
        if (live) {
          setData(d);
          setTextOnly(false);
          setExcerpt(d.item.excerpt || "");
          setPubTitle(d.item.title);
        }
      })
      .catch((e) => {
        if (live) setError(message(e));
      });
    return () => {
      live = false;
      controller.abort();
    };
  }, [itemPath, retry]);

  useEffect(() => {
    if (data?.item.material?.status !== "pending") return;
    const controller = new AbortController();
    let loading = false;
    const timer = window.setInterval(() => {
      if (loading) return;
      loading = true;
      void api<{ item: Item; text: string; truncated: boolean; evaluation?: ReadingEvaluation | null }>(itemPath, { signal: controller.signal })
        .then((next) => {
          if (!controller.signal.aborted) {
            setData((cur) => ({
              ...next,
              evaluation: next.evaluation !== undefined ? next.evaluation : cur?.evaluation,
            }));
          }
        })
        .catch(() => undefined)
        .finally(() => { loading = false; });
    }, 6000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [itemPath, data?.item.material?.status]);

  const review = async () => {
    if (!data) return;
    setBusy(true);
    setError("");
    try {
      await api(
        `${itemPath}/review`,
        {
          method: "POST",
          body: JSON.stringify({ revision_id: data.item.revision_id, excerpt }),
        },
      );
      refreshItem();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const markPublic = async () => {
    if (!data) return;
    setBusy(true);
    setError("");
    try {
      await api(`${itemPath}/visibility`, {
        method: "POST",
        body: JSON.stringify({ visibility: "public_source" }),
      });
      refreshItem();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };

  const generateInLanguage = async () => {
    if (!data) return;
    setBusy(true);
    setLocalizing(true);
    setError("");
    const op = newAiOperation();
    localizeOp.current = op;
    try {
      const result = await api<{ item: Item }>(`${itemPath}/language`, {
        method: "POST",
        body: JSON.stringify({ revision_id: data.item.revision_id }),
        timeoutMs: 120000,
        signal: op.controller.signal,
        operation: op.operation,
      });
      setData((current) => current && { ...current, item: result.item });
      setPubTitle((current) => current === data.item.title ? result.item.title : current);
      updated();
    } catch (e) {
      // 用户点了停止：原文提要保持不变，不写入半截译文。
      if (!isStopped(op)) setError(message(e));
    } finally {
      if (localizeOp.current === op) localizeOp.current = null;
      setLocalizing(false);
      setBusy(false);
    }
  };

  const publishToKnowledge = async (e: FormEvent) => {
    e.preventDefault();
    if (!data) return;
    setBusy(true);
    setError("");
    try {
      const res = await api<{ entry: { id: string } }>("/knowledge/publish", {
        method: "POST",
        body: JSON.stringify({
          item_id: data.item.id,
          item_revision_id: data.item.revision_id,
          conditions,
          title: pubTitle,
          change_kind: changeKind,
          request_id: crypto.randomUUID(),
          confirm: true,
        }),
      });
      published(res.entry.id);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const withdraw = async (e: FormEvent) => {
    e.preventDefault();
    if (!data) return;
    setBusy(true);
    setError("");
    try {
      await api(
        `${itemPath}/withdraw`,
        {
          method: "POST",
          body: JSON.stringify({
            revision_id: data.item.revision_id,
            reason: withdrawReason,
          }),
        },
      );
      refreshItem();
      setShowWithdraw(false);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <WorkspaceDetail title={item?.title || "资料详情"} backHref={libraryLocation("materials")} backLabel="原始资料"
      actions={item && <>
        <SilentEvaluationBadge
          targetType="item"
          targetId={itemId}
          visibility={item.visibility}
          initialEvaluation={data?.evaluation ?? null}
          onEvaluated={onEvaluated}
        />
        <a
          className="workspace-btn"
          href={`/api/v1${itemPath}/original`}
        >
          <Download size={16} /> 下载原文件
        </a>
        {item.origin_url && (
          <a className="workspace-btn" href={item.origin_url} target="_blank" rel="noopener noreferrer">
            <ExternalLink size={15} /> 打开外部原文
          </a>
        )}
        <button
          className="workspace-btn"
          disabled={busy}
          onClick={() => create(item)}
        >
          创建工作产物
        </button>
        <button
          className="workspace-btn"
          disabled={busy}
          onClick={() => setTopicsOpen(true)}
        >
          <Tag size={15} /> 专题标签
        </button>
        {item.status !== "withdrawn" && (
          <button
            className="workspace-btn"
            disabled={busy}
            onClick={() => setShowWithdraw((v) => !v)}
          >
            撤回资料授权
          </button>
        )}
        <button
          className="workspace-btn"
          style={{ color: "var(--v5-danger)" }}
          disabled={busy}
          onClick={() => setConfirmDelete(true)}
        >
          <Trash2 size={15} /> 删除资料
        </button>
      </>}>
      {item && <div className="workspace-detailmeta">
        <span>{itemStatusLabels[item.status]}</span>
        {(item.topics?.length ? item.topics : [item.primary_topic || "未分类"]).map((t, idx) => (
          <span key={t} style={idx === 0 ? { fontWeight: 600 } : undefined}>
            {t}
          </span>
        ))}
        {item.visibility === "local_only" ? (
          <>
            <LocalBadge label="仅本地 · 不外发" />
            <button type="button" className="workspace-btn" disabled={busy} onClick={() => void markPublic()}>
              标记为公开来源
            </button>
          </>
        ) : <span>公开来源</span>}
      </div>}
      {(item?.curation?.disposition === "archive" || item?.curation?.disposition === "merge") && (
        <div className="workspace-toolbar">
          <span className="workspace-note">{item.curation.reason}</span>
          {item.curation.canonical_item_id && (
            <a className="workspace-text" href={libraryLocation("materials", item.curation.canonical_item_id)}>查看主版本</a>
          )}
        </div>
      )}

      {showWithdraw && (
        <form onSubmit={withdraw} className="workspace-form">
          <label>
            撤回原因（将触发活文档高危影响提醒并移除索引）
            <input
              required
              value={withdrawReason}
              onChange={(e) => setWithdrawReason(e.target.value)}
            />
          </label>
          <button className="workspace-primary" disabled={busy}>
            确认撤回授权
          </button>
        </form>
      )}

      {error && (
        <div className="workspace-error" role="alert">
          {error}
          {!data && (
            <button onClick={() => setRetry((v) => v + 1)}>重试</button>
          )}
        </div>
      )}
      {!data && !error && <p role="status">正在读取原文…</p>}
      {data && (
        <div className={`workspace-document-layout${sideCollapsed ? " side-collapsed" : ""}`}>
          <DocumentReadingToolbar
            targetType="item"
            targetId={itemId}
            panelId={panelId}
            panel={sideTab}
            detailsLabel="提要与核对"
            hasRelated={hasRelated}
            collapsed={sideCollapsed}
            onPanelChange={setSideTab}
            onToggleSidebar={() => setSideCollapsed((current) => !current)}
            onSavedNote={updated}
            onEvaluated={onEvaluated}
          />
          <article className={fullscreen ? "workspace-reading-panel workspace-fullscreen" : "workspace-reading-panel"}>
            <div className="workspace-toolbar workspace-reading-tools">
              <h2 className="workspace-fill">
                {isPdf && !textOnly ? "PDF 原件"
                  : data.item.text_extraction?.method === "offline_ocr" ? "OCR 提取文本"
                  : isPage || isWeb ? (textOnly ? "网页正文提取文本" : "网页原件")
                  : isPdf ? "PDF 抽取文本" : "原文"}
              </h2>
              {(isPdf || isPage || isWeb) && data.text && <button type="button" className="workspace-btn"
                aria-pressed={textOnly} onClick={() => setTextOnly((value) => !value)}>
                {textOnly ? (isPdf ? "查看 PDF 原件" : "查看网页原件") : "查看抽取文本"}
              </button>}
              {pdfUrl && <a className="workspace-btn" href={pdfUrl} target="_blank" rel="noreferrer">
                <ExternalLink size={15} aria-hidden="true" /> 新标签页打开 PDF
              </a>}
              {isMarkdown && data.text && <button type="button" className="workspace-btn"
                aria-pressed={showSource} onClick={() => setShowSource((value) => !value)}>
                {showSource ? "阅读排版" : "查看 Markdown 原文"}
              </button>}
              <FullscreenButton fullscreen={fullscreen} onToggle={() => setFullscreen((v) => !v)} />
              <button className="workspace-btn workspace-reading-jump" type="button" onClick={openReview}>提要与核对</button>
            </div>
            {pdfUrl && !textOnly ? (
              <PdfOriginalFrame className="workspace-material-pdf" src={pdfUrl} title={data.item.title} />
            ) : isPage && !textOnly ? (
              <iframe className="workspace-html-frame" src={`/api/v1${itemPath}/original?inline=1`} sandbox=""
                referrerPolicy="no-referrer" title={data.item.title} />
            ) : isWeb && !isPage && !textOnly ? (
              <WebOriginalFrame itemId={itemId} title={data.item.title} onUnavailable={() => setTextOnly(true)} />
            ) : data.text ? (isMarkdown && !showSource
              ? <MarkdownView content={data.text} allowRemoteImages={data.item.visibility === "public_source"} />
              : <pre className={isMarkdown ? "workspace-original material-raw" : "material-plaintext"}>{data.text}</pre>
            ) : <Empty>未提取到可读文本。请下载原文件查看。</Empty>}
            {data.truncated && (!isPdf || textOnly) && <p className="workspace-note">当前为部分预览，可下载完整原件。</p>}
            <div className="workspace-sourceidentity">
              {data.item.filename} · SHA-256 {data.item.source_sha256}
              {data.item.start_line !== null && <> · 摘录第 {data.item.start_line}–{data.item.end_line} 行</>}
            </div>
          </article>
          {!sideCollapsed && (
          <aside id={panelId} className="workspace-document-sidebar workspace-stack" aria-label="关联文章与核对">
          {sideTab === "related" && openItemId && openKnowledge && onSynthesizeWithTheme && (
            <RelatedDocsPanel
              targetType="item"
              targetId={itemId}
              docTitle={data.item.title}
              openItemId={openItemId}
              openKnowledge={openKnowledge}
              onChanged={updated}
              onSynthesizeWithTheme={onSynthesizeWithTheme}
            />
          )}
          {(sideTab === "details" || !hasRelated) && (
            <>
          {data.item.material && data.item.status !== "withdrawn" && (
            <section className="material-brief" aria-label="本地提要与摘录建议">
              {data.item.material.status === "ready" ? (
                <>
                  <h2>{localized ? "已生成提要" : "原文提要"}</h2>
                  <div lang={localized ? data.item.material.language : undefined}>
                    <MarkdownView content={data.item.summary} compact allowRemoteImages={false} />
                  </div>
                  {data.item.material.language_note && <p className="workspace-note">{data.item.material.language_note}</p>}
                  {data.item.material.target_language && data.item.material.target_language !== "source" && !localized && (
                    <div className="workspace-actions">
                      <AiStopButton
                        className="workspace-btn"
                        busy={localizing}
                        busyLabel="生成中…"
                        onStop={() => stopAiOperation(localizeOp.current)}
                        onClick={() => void generateInLanguage()}
                        disabled={busy}
                      >
                        按所选语言生成
                      </AiStopButton>
                      <a className="workspace-text" href={settingsLocation("preferences", "general")}>语言设置</a>
                    </div>
                  )}
                  {!!data.item.material.excerpts?.length && (
                    <div className="material-excerpts">
                      <small>选择一段摘录，核对原文后确认。</small>
                      {data.item.material.excerpts.map((suggestion, index) => (
                        <button type="button" key={`${suggestion.start_line}-${index}`}
                          className="material-excerpt" disabled={busy || suggestion.text.length > 20_000}
                          aria-pressed={excerpt === suggestion.text}
                          onClick={() => {
                            setExcerpt(suggestion.text);
                            document.getElementById(`material-excerpt-${itemId}`)?.focus();
                          }}>
                          <span>第 {suggestion.start_line}–{suggestion.end_line} 行 · 带入核对框</span>
                          <span>{suggestion.text}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </>
              ) : <p className="workspace-note" role="status">{
                data.item.material.status === "pending" ? "正在等待本地整理，可先阅读原文。" :
                data.item.material.status === "no_text" ? "暂无可整理文本，请下载原文件查看。" :
                `本地整理失败：${data.item.material.error || "请在原始资料列表重试失败项。"}`
              }</p>}
            </section>
          )}
          {data.text && data.item.status !== "withdrawn" && (
            <section className="settings-panel workspace-form">
              <h2>核对原文摘录</h2>
              <label>
                摘录文字
                <textarea
                  id={`material-excerpt-${itemId}`}
                  rows={4}
                  maxLength={20_000}
                  readOnly={busy}
                  value={excerpt}
                  onChange={(e) => setExcerpt(e.target.value)}
                  placeholder="从上方原文复制一段连续文字，核对后保存"
                />
              </label>
              <button
                className="workspace-primary"
                disabled={busy || !excerpt.trim()}
                onClick={review}
              >
                {busy ? "正在保存…" : "确认摘录与原文一致"}
              </button>
            </section>
          )}

          {data.item.status === "excerpt_reviewed" && (
            <form onSubmit={publishToKnowledge} className="settings-panel workspace-form">
              <h2>发布为正式知识</h2>
              <div className="workspace-two">
                <label>
                  知识标题
                  <input
                    required
                    value={pubTitle}
                    onChange={(e) => setPubTitle(e.target.value)}
                  />
                </label>
                <label>
                  变更类型
                  <select
                    value={changeKind}
                    onChange={(e) => setChangeKind(e.target.value)}
                  >
                    <option value="NEW">NEW（新知识）</option>
                    <option value="UPDATE">UPDATE（更新）</option>
                    <option value="STRENGTHEN">STRENGTHEN（补充证据）</option>
                    <option value="CONTRADICT">CONTRADICT（冲突争议）</option>
                    <option value="SUPERSEDE">SUPERSEDE（版本替代）</option>
                  </select>
                </label>
              </div>
              <label>
                适用条件与工程边界（必填）
                <textarea
                  required
                  rows={3}
                  value={conditions}
                  onChange={(e) => setConditions(e.target.value)}
                  placeholder="注明版本、拓扑、负载条件或适用范围"
                />
              </label>
              <button className="workspace-primary" disabled={busy}>
                确认并发布正式知识
              </button>
            </form>
          )}
            </>
          )}
          </aside>
          )}
        </div>
      )}

      {topicsOpen && item && (
        <TopicTagsModal
          title={item.title}
          targetType="item"
          targetId={item.id}
          currentTopics={item.topics?.length ? item.topics : [item.primary_topic || "未分类"]}
          domains={domains}
          onClose={() => setTopicsOpen(false)}
          onSaved={() => {
            setTopicsOpen(false);
            refreshItem();
          }}
        />
      )}

      {confirmDelete && item && (
        <Modal
          title="确认删除智库资料"
          close={() => !busy && setConfirmDelete(false)}
        >
          <div className="workspace-form">
            <p style={{ margin: 0, lineHeight: 1.6 }}>
              确定永久删除 <strong>{item.title}</strong>？将一并清理其索引、提要及关联知识页；已生成的工坊成果保留不受影响。
            </p>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button
                type="button"
                className="workspace-primary"
                style={{ background: "var(--v5-danger)" }}
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try {
                    await api(itemPath, { method: "DELETE" });
                    setConfirmDelete(false);
                    updated();
                    onDeleted?.();
                  } catch (e) {
                    setError(message(e));
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                {busy ? "删除中…" : "确认永久删除"}
              </button>
              <button
                type="button"
                className="workspace-btn"
                disabled={busy}
                onClick={() => setConfirmDelete(false)}
              >
                取消
              </button>
            </div>
          </div>
        </Modal>
      )}
    </WorkspaceDetail>
  );
}

