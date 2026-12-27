import { useEffect, useRef, useState } from "react";
import { Check, FlaskConical, Scale, Sparkles, Zap } from "lucide-react";
import { isStopped, newAiOperation, stopAiOperation } from "./aiOperation";
import type { AiOperation } from "./aiOperation";
import { AiStopButton } from "./AiStopButton";
import { api, message } from "./api";
import { fetchAppTimeoutMs } from "./modelPool";
import type { ResearchTopicView, TopicReadingFocus, TopicResearchIntent, TopicSynthesis } from "./types";
import { LocalBadge, Tabs, withLocalConfirm } from "./ui";

const FOCUS_OPTIONS: { id: TopicReadingFocus; label: string }[] = [
  { id: "overview", label: "核心态势" },
  { id: "deep", label: "深度拆解" },
  { id: "debate", label: "分歧争议" },
];

const INTENT_ACTIONS: { id: TopicResearchIntent; Icon: typeof FlaskConical; icClass: string; label: string; hint: string }[] = [
  { id: "evidence", Icon: FlaskConical, icClass: "v5-tr-ic-info", label: "挖实证与反例", hint: "围绕当前专题追索一手实测数据、基准对比与反例" },
  { id: "latest", Icon: Zap, icClass: "v5-tr-ic-warn", label: "查最新进展", hint: "追索近期最新发布、版本迭代与前沿突破" },
  { id: "debate", Icon: Scale, icClass: "v5-tr-ic-violet", label: "找分歧与替代方案", hint: "追索不同技术路线、质疑观点与替代方案" },
];

function sameIds(a: string[], b?: string[]): boolean {
  if (!b || a.length !== b.length) return false;
  const setB = new Set(b);
  return a.every((id) => setB.has(id));
}

export function TopicSynthesisPanel({
  topicDetail,
  detailBusy,
  huntingBusy,
  onRunHunt,
  onSynthesizeSuccess,
  openKnowledge,
  openItemId,
  onError,
  onNotice,
}: {
  topicDetail: ResearchTopicView | null;
  detailBusy: boolean;
  huntingBusy: boolean;
  onRunHunt: (intent: TopicResearchIntent) => void;
  onSynthesizeSuccess: (topicId: string, synthesis: TopicSynthesis | null) => void;
  openKnowledge: (pageId: string) => void;
  openItemId: (itemId: string) => void;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}) {
  const [readingFocus, setReadingFocus] = useState<TopicReadingFocus>("overview");
  const [pickedVaultIds, setPickedVaultIds] = useState<string[]>([]);
  const [pickedFindingIds, setPickedFindingIds] = useState<string[]>([]);
  const [synthBusy, setSynthBusy] = useState(false);
  const synthOp = useRef<AiOperation | null>(null);
  const initTopicId = useRef("");

  useEffect(() => () => {
    if (synthOp.current) stopAiOperation(synthOp.current);
  }, []);

  useEffect(() => {
    const id = topicDetail?.id || "";
    if (initTopicId.current !== id) {
      if (synthOp.current) {
        stopAiOperation(synthOp.current);
        synthOp.current = null;
      }
      setSynthBusy(false);
      initTopicId.current = id;
      if (topicDetail) {
        const availVault = new Set(topicDetail.vault_evidence.map((d) => d.id));
        const availFind = new Set(topicDetail.web_findings.map((f) => f.id));
        const syn = topicDetail.synthesis;
        if (syn?.selected_vault_ids && syn?.selected_finding_ids) {
          setPickedVaultIds(syn.selected_vault_ids.filter((x) => availVault.has(x)));
          setPickedFindingIds(syn.selected_finding_ids.filter((x) => availFind.has(x)));
        } else {
          setPickedVaultIds(topicDetail.vault_evidence.map((d) => d.id));
          setPickedFindingIds(topicDetail.web_findings.filter((f) => f.status === "kept").map((f) => f.id));
        }
      } else {
        setPickedVaultIds([]);
        setPickedFindingIds([]);
      }
      return;
    }
    if (topicDetail) {
      const availVault = new Set(topicDetail.vault_evidence.map((d) => d.id));
      const availFind = new Set(topicDetail.web_findings.map((f) => f.id));
      setPickedVaultIds((prev) => prev.filter((x) => availVault.has(x)));
      setPickedFindingIds((prev) => prev.filter((x) => availFind.has(x)));
    }
  }, [topicDetail]);

  const toggleId = (list: string[], id: string) =>
    list.includes(id) ? list.filter((x) => x !== id) : [...list, id];

  if (detailBusy && !topicDetail) {
    return <p className="v5-tr-empty">正在加载专题证据与缓存研判…</p>;
  }
  if (!topicDetail) {
    return <p className="v5-tr-empty">请在右侧确认证据链后启动大模型合流研判。</p>;
  }

  const syn = topicDetail.synthesis ?? null;
  const scope = topicDetail.research_scope;
  const activeFocus = syn ? syn[readingFocus] : null;
  const totalPicked = pickedVaultIds.length + pickedFindingIds.length;
  const keptFindings = topicDetail.web_findings.filter((f) => f.status === "kept");
  const sameSelectionAsCached = Boolean(
    syn && !syn.stale
    && sameIds(pickedVaultIds, syn.selected_vault_ids)
    && sameIds(pickedFindingIds, syn.selected_finding_ids),
  );
  const vaultLimit = topicDetail.synthesis_limits?.vault ?? 12;
  const findingLimit = topicDetail.synthesis_limits?.findings ?? 20;
  const overFeedLimit = pickedVaultIds.length > vaultLimit || pickedFindingIds.length > findingLimit;

  const runSynthesize = async () => {
    setSynthBusy(true);
    onError("");
    const op = newAiOperation();
    synthOp.current = op;
    try {
      const timeoutMs = await fetchAppTimeoutMs("research");
      const synthesize = (allowLocal: boolean) =>
        api<{ cached?: boolean; synthesis: TopicSynthesis | null }>(
          `/topics/${encodeURIComponent(topicDetail.id)}/synthesize`,
          {
            method: "POST",
            timeoutMs,
            signal: op.controller.signal,
            operation: op.operation,
            body: JSON.stringify({
              force: sameSelectionAsCached,
              vault_ids: pickedVaultIds,
              finding_ids: pickedFindingIds,
              allow_local: allowLocal,
            }),
          },
        );
      const res = scope?.private ? await synthesize(false) : (await withLocalConfirm(synthesize)).result;
      onSynthesizeSuccess(topicDetail.id, res.synthesis);
      onNotice(res.cached ? "所选证据链未变更，已直接复用缓存研判结果（未消耗 Token）。" : "已完成大模型合流研判并写入缓存。");
    } catch (e) {
      if (isStopped(op)) onNotice("已停止大模型合流研判。");
      else onError(message(e));
    } finally {
      if (synthOp.current === op) {
        synthOp.current = null;
        setSynthBusy(false);
      }
    }
  };

  return (
    <div className="v5-tr-synthesis">
      {!syn ? (
        <div className="v5-tr-llm-cta">
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div className="v5-tr-card-head">
              <span className="v5-badge">已选库内 {pickedVaultIds.length}/{topicDetail.vault_evidence.length}</span>
              <span className="v5-badge">已选外网 {pickedFindingIds.length}/{topicDetail.web_findings.length}</span>
              {topicDetail.conflict_count > 0 && (
                <span className="v5-badge warn">分歧/反例 {topicDetail.conflict_count}</span>
              )}
            </div>
            <span style={{ fontSize: 13, color: "var(--v5-text)", fontWeight: 500 }}>
              {totalPicked > 0
                ? "暂无大模型合流研判结果，可在下方调整参与研判的证据链后启动。"
                : "当前专题暂无「已入智库」证据（默认仅勾选已入库证据）。请先入库或在下方勾选外网线索。"}
            </span>
          </div>
        </div>
      ) : (
        <>
          <div className="v5-tr-summary">
            <div className="v5-tr-summary-head">
              <div className="v5-tr-card-head">
                <span className="v5-badge mica">
                  <Sparkles size={11} aria-hidden="true" /> 大模型合流研判
                </span>
                <span className="v5-badge">库内 {syn.selected_counts?.vault ?? topicDetail.vault_evidence.length}</span>
                <span className="v5-badge">外网 {syn.selected_counts?.findings ?? topicDetail.web_findings.length}</span>
                {topicDetail.conflict_count > 0 && (
                  <span className="v5-badge warn">分歧/反例 {topicDetail.conflict_count}</span>
                )}
                {syn.stale && <span className="v5-badge warn">证据已更新 · 建议重判</span>}
                {syn.updated_at && (
                  <small style={{ color: "var(--v5-muted)" }}>
                    研判于 {syn.updated_at.replace("T", " ").slice(0, 16)}
                  </small>
                )}
              </div>
              <Tabs
                className="v5-segmented"
                label="研判视角"
                active={readingFocus}
                onChange={(v) => setReadingFocus(v as TopicReadingFocus)}
                items={FOCUS_OPTIONS}
              />
            </div>
            {syn.truncated && (syn.truncated.vault > 0 || syn.truncated.findings > 0) && (
              <small style={{ color: "var(--v5-warn)" }}>
                受单次输入窗口限制，本次实际送模取前 {vaultLimit} 篇库内 + {findingLimit} 条外网（另有 {syn.truncated.vault} 篇库内、{syn.truncated.findings} 条外网未纳入）。
              </small>
            )}
            {activeFocus && (
              <>
                <p className="v5-tr-headline">{activeFocus.headline}</p>
                {activeFocus.bullets.length > 0 && (
                  <ul className="v5-tr-bullets">
                    {activeFocus.bullets.map((b, i) => <li key={i}>{b}</li>)}
                  </ul>
                )}
              </>
            )}
          </div>

          {syn.comparison_matrix.length > 0 && (
            <div className="v5-tr-matrix-wrap">
              <table className="v5-tr-matrix">
                <thead>
                  <tr>
                    <th>对比维度</th>
                    <th>核心结论与参数</th>
                    <th>证据来源</th>
                  </tr>
                </thead>
                <tbody>
                  {syn.comparison_matrix.map((row, idx) => (
                    <tr key={idx}>
                      <td><b>{row.dimension}</b></td>
                      <td>{row.summary}</td>
                      <td style={{ color: "var(--v5-muted)" }}>{row.evidence_source}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      <div className="v5-tr-picker">
        <div className="v5-tr-picker-head">
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <small style={{ color: "var(--v5-muted)", fontWeight: 600 }}>
              参与研判证据链（已选 {pickedVaultIds.length} 篇库内 + {pickedFindingIds.length} 条外网）
            </small>
            {overFeedLimit && (
              <small style={{ color: "var(--v5-warn)" }}>
                单次送模上限为 {vaultLimit} 篇库内 + {findingLimit} 条外网，超出部分将在送模时截断。
              </small>
            )}
          </div>
          <div className="v5-tr-picker-actions">
            <button
              type="button"
              className="v5-btn"
              onClick={() => {
                setPickedVaultIds(topicDetail.vault_evidence.map((d) => d.id));
                setPickedFindingIds(keptFindings.map((f) => f.id));
              }}
            >
              仅已入智库
            </button>
            <button
              type="button"
              className="v5-btn"
              onClick={() => {
                setPickedVaultIds(topicDetail.vault_evidence.map((d) => d.id));
                setPickedFindingIds(topicDetail.web_findings.map((f) => f.id));
              }}
            >
              全选
            </button>
            <button
              type="button"
              className="v5-btn"
              onClick={() => {
                setPickedVaultIds([]);
                setPickedFindingIds([]);
              }}
            >
              清空
            </button>
            <AiStopButton
              className="v5-btn primary"
              busy={synthBusy}
              busyLabel="大模型思考中…"
              disabled={detailBusy || totalPicked === 0 || scope?.stale}
              onStop={() => stopAiOperation(synthOp.current)}
              onClick={() => void runSynthesize()}
              icon={<Sparkles size={13} aria-hidden="true" />}
            >
              {sameSelectionAsCached ? `重新研判 (${totalPicked})` : syn ? `基于所选研判 (${totalPicked})` : `启动大模型合流研判 (${totalPicked})`}
            </AiStopButton>
          </div>
        </div>
        <div className="v5-tr-picker-list">
          {topicDetail.vault_evidence.map((doc) => (
            <label key={`v-${doc.id}`} className="v5-tr-pick-item">
              <input
                type="checkbox"
                checked={pickedVaultIds.includes(doc.id)}
                onChange={() => setPickedVaultIds((prev) => toggleId(prev, doc.id))}
              />
              <span style={{ flex: 1 }}>
                <span className="v5-badge ok" style={{ marginRight: 6 }}>库内原件</span>
                {doc.visibility === "local_only" && (
                  <span style={{ marginRight: 6 }}><LocalBadge compact /></span>
                )}
                <button
                  type="button"
                  className="v5-tr-crumb"
                  style={{ fontSize: 12.5 }}
                  onClick={(e) => {
                    e.preventDefault();
                    if (doc.page_id) openKnowledge(doc.page_id);
                    else openItemId(doc.id);
                  }}
                >
                  {doc.title}
                </button>
                {doc.brief_kind && (
                  <p className="workspace-note">
                    {doc.brief_kind === "reading" || doc.brief_kind === "external" ? "伴读提炼" : "摘要"} · {doc.summary}
                  </p>
                )}
              </span>
            </label>
          ))}
          {topicDetail.web_findings.map((f) => (
            <label key={`f-${f.id}`} className="v5-tr-pick-item">
              <input
                type="checkbox"
                checked={pickedFindingIds.includes(f.id)}
                onChange={() => setPickedFindingIds((prev) => toggleId(prev, f.id))}
              />
              <span style={{ flex: 1 }}>
                <span className={`v5-badge ${f.status === "kept" ? "ok" : ""}`} style={{ marginRight: 6 }}>
                  {f.status === "kept" ? <><Check size={11} aria-hidden="true" /> 已入智库</> : "待入库"}
                </span>
                <span>{f.title}</span>
                {f.created_at && (
                  <small style={{ color: "var(--v5-muted)", marginLeft: 6 }}>
                    {f.created_at.slice(0, 10)}
                  </small>
                )}
              </span>
            </label>
          ))}
          {topicDetail.vault_evidence.length === 0 && topicDetail.web_findings.length === 0 && (
            <p className="v5-tr-empty" style={{ margin: 0 }}>暂无可选证据。</p>
          )}
        </div>
      </div>

      {!scope?.private && !scope?.stale && <div className="v5-tr-hunt-bar">
        <small style={{ color: "var(--v5-muted)", fontWeight: 600 }}>按需定向追挖（补齐当前专题缺口）</small>
        <div className="v5-tr-hunt-actions">
          {INTENT_ACTIONS.map(({ id, Icon, icClass, label, hint }) => (
            <button
              key={id}
              type="button"
              className="v5-btn"
              disabled={huntingBusy}
              title={hint}
              onClick={() => onRunHunt(id)}
            >
              <Icon size={13} className={icClass} aria-hidden="true" /> {label}
            </button>
          ))}
        </div>
      </div>}
    </div>
  );
}
