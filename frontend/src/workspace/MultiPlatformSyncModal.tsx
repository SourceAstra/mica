import { useEffect, useRef, useState } from "react";
import { ExternalLink, RefreshCw, Send, X } from "lucide-react";
import { api, message } from "./api";
import type { ExternalDraftReceipt } from "./types";
import { Modal, StatusPill } from "./ui";
import {
  getSyncAccounts,
  inlineMarkdownLocalImages,
  isWechatsyncReady,
  runMultiPlatformSync,
  type WechatsyncAccount,
  type WechatsyncAccountStatus,
} from "./wechatsync";

type PreparedPost = { title: string; markdown: string; thumb?: string; revision_id: string };
type SyncPreset = { name: string; platforms: string[] };
type SyncPrefs = { last: string[]; presets: SyncPreset[] };
const PREFS_KEY = "mica.wechatsync.prefs";
const isHttpUrl = (url?: string) => Boolean(url && /^https?:\/\//i.test(url));
const defaultIds = (list: WechatsyncAccount[]) => list.filter((a) => a.type !== "weixin").map((a) => a.type);

function readPrefs(): SyncPrefs {
  try {
    const raw = JSON.parse(window.localStorage.getItem(PREFS_KEY) || "{}");
    const last = Array.isArray(raw?.last) ? raw.last.filter((id: unknown): id is string => typeof id === "string") : [];
    const presets = Array.isArray(raw?.presets)
      ? raw.presets.filter((p: unknown): p is SyncPreset => Boolean(
          p && typeof p === "object" && typeof (p as SyncPreset).name === "string"
          && Array.isArray((p as SyncPreset).platforms) && (p as SyncPreset).platforms.every((id) => typeof id === "string"),
        ))
      : [];
    return { last, presets };
  } catch {
    return { last: [], presets: [] };
  }
}

function writePrefs(prefs: SyncPrefs): void {
  try {
    window.localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // 隐私模式或存储配额已满时不阻断同步主流程。
  }
}

export function MultiPlatformSyncModal({
  outputId,
  title,
  figureCount,
  dirty,
  saveDraft,
  initialAccountsPromise,
  onClose,
  onSynced,
}: {
  outputId: string;
  title: string;
  figureCount: number;
  dirty: boolean;
  saveDraft: () => Promise<{ revision_id: string } | null>;
  initialAccountsPromise: Promise<WechatsyncAccount[]> | null;
  onClose: () => void;
  onSynced: (drafts: Record<string, ExternalDraftReceipt>) => void;
}) {
  const [ready, setReady] = useState(() => Boolean(initialAccountsPromise) || isWechatsyncReady());
  const [accounts, setAccounts] = useState<WechatsyncAccount[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [presets, setPresets] = useState<SyncPreset[]>(() => readPrefs().presets);
  const [savingPreset, setSavingPreset] = useState(false);
  const [presetName, setPresetName] = useState("");
  const [loadingAccounts, setLoadingAccounts] = useState(Boolean(initialAccountsPromise));
  const [useFirstFigure, setUseFirstFigure] = useState(true);
  const [stripPrivate, setStripPrivate] = useState(true);
  const [confirmPublic, setConfirmPublic] = useState(false);
  const [phaseText, setPhaseText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [warning, setWarning] = useState("");
  const [statuses, setStatuses] = useState<WechatsyncAccountStatus[]>([]);
  const preparedRef = useRef<PreparedPost | null>(null);
  const mountedRef = useRef(true);

  const updateSelected = (next: string[]) => {
    setSelected(next);
    writePrefs({ last: next, presets });
  };

  const applyAccounts = (list: WechatsyncAccount[]) => {
    setAccounts(list);
    const available = new Set(list.map((a) => a.type));
    const matched = readPrefs().last.filter((id) => available.has(id));
    setSelected(matched.length ? matched : defaultIds(list));
  };

  const bindAccounts = (promise: Promise<WechatsyncAccount[]>) => {
    setError("");
    setLoadingAccounts(true);
    promise
      .then((list) => { if (mountedRef.current) applyAccounts(list); })
      .catch((err) => { if (mountedRef.current) setError(message(err)); })
      .finally(() => { if (mountedRef.current) setLoadingAccounts(false); });
  };

  const applyPreset = (preset: SyncPreset) => {
    const available = new Set(accounts.map((a) => a.type));
    const matched = preset.platforms.filter((id) => available.has(id));
    const missing = preset.platforms.length - matched.length;
    updateSelected(matched);
    setWarning(missing > 0 ? `预设「${preset.name}」中有 ${missing} 个平台当前未在浏览器登录，已自动跳过` : "");
  };

  const saveCurrentPreset = () => {
    const name = presetName.trim().slice(0, 24);
    if (!name || !selected.length) return;
    const exists = presets.some((p) => p.name === name);
    if (!exists && presets.length >= 12) {
      setError("最多保存 12 个发布组合预设，请先删除旧预设或同名覆盖");
      return;
    }
    const next = exists
      ? presets.map((p) => (p.name === name ? { name, platforms: selected } : p))
      : [...presets, { name, platforms: selected }];
    setPresets(next);
    writePrefs({ last: selected, presets: next });
    setPresetName("");
    setSavingPreset(false);
    setError("");
  };

  const removePreset = (name: string) => {
    const next = presets.filter((p) => p.name !== name);
    setPresets(next);
    writePrefs({ last: selected, presets: next });
  };

  useEffect(() => {
    mountedRef.current = true;
    const retryTimer = !initialAccountsPromise && !isWechatsyncReady() ? window.setTimeout(() => {
      if (mountedRef.current && isWechatsyncReady()) setReady(true);
    }, 300) : undefined;
    if (initialAccountsPromise) bindAccounts(initialAccountsPromise);
    return () => {
      mountedRef.current = false;
      if (retryTimer !== undefined) window.clearTimeout(retryTimer);
    };
  }, [initialAccountsPromise]);

  const reloadAccounts = () => {
    const ok = isWechatsyncReady();
    setReady(ok);
    if (ok) bindAccounts(getSyncAccounts());
  };

  const executeSync = async (targets: WechatsyncAccount[], reusePrepared: boolean) => {
    setBusy(true);
    setError("");
    if (!reusePrepared) setWarning("");
    try {
      let post = reusePrepared ? preparedRef.current : null;
      if (!post) {
        if (dirty) {
          setPhaseText("正在保存当前草稿…");
          if (!(await saveDraft())) throw new Error("正文保存失败，请先修正错误后重试");
        }
        setPhaseText("正在执行 P01 脱敏校验并生成出稿包…");
        const payload = await api<{ title: string; markdown: string; cover_url: string | null; revision_id: string }>(
          `/outputs/${encodeURIComponent(outputId)}/publish-payload`,
          { method: "POST", body: JSON.stringify({ title, use_first_figure: useFirstFigure, strip_private: stripPrivate, confirm_public: true }) },
        );
        setPhaseText("正在拉取并内联本地插图…");
        const inlined = await inlineMarkdownLocalImages(payload.markdown, payload.cover_url);
        if (inlined.failedPaths.length) setWarning(`有 ${inlined.failedPaths.length} 张本地插图拉取失败，将保留原路径：${inlined.failedPaths.join("、")}`);
        post = { title: payload.title, markdown: inlined.markdown, thumb: inlined.thumb, revision_id: payload.revision_id };
        preparedRef.current = post;
      }
      setPhaseText(`正在同步至 ${targets.length} 个平台草稿箱…`);
      const results = await runMultiPlatformSync(post, targets, (partial) => {
        if (!mountedRef.current) return;
        setStatuses((prev) => {
          const map = new Map(prev.map((item) => [item.type, item]));
          for (const item of partial) map.set(item.type, item);
          return [...map.values()];
        });
      });
      const receipts = results
        .filter((r) => r.status === "done")
        .map((r) => ({
          platform: r.type,
          display_name: r.displayName || r.title || r.type,
          draft_url: isHttpUrl(r.editResp?.draftLink) ? r.editResp!.draftLink : "",
          revision_id: post!.revision_id,
        }));
      if (receipts.length) {
        const saved = await api<{ external_drafts: Record<string, ExternalDraftReceipt> }>(
          `/outputs/${encodeURIComponent(outputId)}/external-drafts`,
          { method: "POST", body: JSON.stringify({ receipts }) },
        );
        onSynced(saved.external_drafts);
      }
      if (mountedRef.current) setPhaseText("同步完成，请点击各平台草稿链接核对文中配图与排版。");
    } catch (err) {
      if (mountedRef.current) {
        setError(message(err));
        setPhaseText("");
      }
    } finally {
      if (mountedRef.current) setBusy(false);
    }
  };

  const failedTargets = accounts.filter((a) => statuses.some((s) => s.type === a.type && s.status === "failed"));
  const selectedAccounts = accounts.filter((a) => selected.includes(a.type));

  return (
    <Modal title="同步到多平台草稿箱" close={() => !busy && onClose()}>
      <div className="workspace-form">
        {!ready ? (
          <>
            <p className="workspace-note" style={{ margin: 0 }}>未检测到「文章同步助手（Wechatsync）」浏览器扩展：</p>
            <ol className="workspace-note" style={{ margin: "4px 0 0", paddingLeft: 18 }}>
              <li>在 Chrome / Edge 安装并启用「文章同步助手 Wechatsync」扩展</li>
              <li>在浏览器登录任意目标平台（自动识别扩展已登录的全部平台，如知乎、掘金、51CTO、人人都是产品经理、少数派等）</li>
              <li>点击下方「重新检测」或刷新当前页面</li>
            </ol>
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button type="button" className="workspace-primary" onClick={reloadAccounts}><RefreshCw size={14} /> 重新检测</button>
              <button type="button" className="workspace-btn" onClick={onClose}>关闭</button>
            </div>
          </>
        ) : (
          <>
            {loadingAccounts && <p className="workspace-note" style={{ margin: 0 }}>正在获取已登录平台（首次使用请在弹出的浏览器扩展授权窗点击允许）…</p>}
            {!loadingAccounts && !accounts.length && (
              <div className="workspace-note">
                未获取到已登录平台，请确认已在扩展弹窗中允许本站授权，并在浏览器登录目标平台。
                <button type="button" className="workspace-btn" style={{ marginLeft: 8 }} onClick={reloadAccounts}><RefreshCw size={13} /> 重新获取账号</button>
              </div>
            )}
            {accounts.length > 0 && (
              <div style={{ display: "grid", gap: 6 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  {presets.map((p) => {
                    const active = p.platforms.length > 0 && p.platforms.length === selected.length && p.platforms.every((id) => selected.includes(id));
                    return (
                      <span key={p.name} style={{ display: "inline-flex", alignItems: "center", gap: 2 }}>
                        <button type="button" className={active ? "workspace-primary" : "workspace-btn"} disabled={busy} onClick={() => applyPreset(p)}>
                          {p.name} ({p.platforms.length})
                        </button>
                        <button type="button" className="workspace-btn" aria-label={`删除预设 ${p.name}`} disabled={busy} onClick={() => removePreset(p.name)}>
                          <X size={12} />
                        </button>
                      </span>
                    );
                  })}
                  <button type="button" className="workspace-btn" disabled={busy} onClick={() => updateSelected(defaultIds(accounts))}>全选</button>
                  <button type="button" className="workspace-btn" disabled={busy} onClick={() => updateSelected([])}>清空</button>
                  {!savingPreset && (
                    <button type="button" className="workspace-btn" disabled={busy || !selected.length} onClick={() => setSavingPreset(true)}>存为预设</button>
                  )}
                </div>
                {savingPreset && (
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <input
                      value={presetName}
                      maxLength={24}
                      placeholder="输入组合名称（同名将覆盖）"
                      onChange={(e) => setPresetName(e.target.value)}
                      onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); saveCurrentPreset(); } }}
                    />
                    <button type="button" className="workspace-primary" disabled={!presetName.trim() || !selected.length} onClick={saveCurrentPreset}>保存</button>
                    <button type="button" className="workspace-btn" onClick={() => { setSavingPreset(false); setPresetName(""); }}>取消</button>
                  </div>
                )}
                {accounts.map((acc) => (
                  <label key={acc.type} className="workspace-inlinecheck">
                    <input
                      type="checkbox"
                      disabled={busy}
                      checked={selected.includes(acc.type)}
                      onChange={(e) => updateSelected(e.target.checked ? [...selected, acc.type] : selected.filter((id) => id !== acc.type))}
                    />
                    <strong>{acc.displayName || acc.type}</strong>
                    <span className="workspace-note" style={{ margin: 0 }}>{acc.title}{acc.type === "weixin" ? "（已有官方直推）" : ""}</span>
                  </label>
                ))}
              </div>
            )}
            <label className="workspace-inlinecheck">
              <input type="checkbox" disabled={busy} checked={useFirstFigure} onChange={(e) => setUseFirstFigure(e.target.checked)} />
              包含首图作为封面（当前 {figureCount} 张）
            </label>
            <label className="workspace-inlinecheck">
              <input type="checkbox" disabled={busy} checked={stripPrivate} onChange={(e) => setStripPrivate(e.target.checked)} />
              自动剥离 `local_only` 隐私段落（推荐开启）
            </label>
            <label className="workspace-inlinecheck">
              <input type="checkbox" disabled={busy} checked={confirmPublic} onChange={(e) => setConfirmPublic(e.target.checked)} />
              我确认本文不含 `local_only` 机密约束，允许同步到所选平台草稿箱
            </label>
            {warning && <p className="workspace-error" role="alert" style={{ margin: 0 }}>{warning}</p>}
            {error && <p className="workspace-error" role="alert" style={{ margin: 0 }}>{error}</p>}
            {phaseText && <p className="workspace-banner" role="status" style={{ margin: 0 }}>{phaseText}</p>}
            {statuses.length > 0 && (
              <div style={{ display: "grid", gap: 6 }}>
                {statuses.map((st) => (
                  <div key={st.type} className="workspace-cardhead" style={{ gap: 8, flexWrap: "wrap" }}>
                    <span><strong>{st.displayName || st.type}</strong> {st.msg ? `· ${st.msg}` : ""}</span>
                    <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <StatusPill tone={st.status === "done" ? "ok" : st.status === "failed" ? "danger" : "neutral"}>
                        {st.status === "done" ? "成功" : st.status === "failed" ? "失败" : st.status === "uploading" ? "上传中" : "等待中"}
                      </StatusPill>
                      {st.status === "done" && isHttpUrl(st.editResp?.draftLink) && (
                        <a className="workspace-btn" href={st.editResp!.draftLink} target="_blank" rel="noopener noreferrer"><ExternalLink size={12} /> 打开草稿</a>
                      )}
                    </span>
                    {st.error && <span className="workspace-error" style={{ width: "100%", margin: 0 }}>{st.error}</span>}
                  </div>
                ))}
              </div>
            )}
            <div className="workspace-actions" style={{ marginBottom: 0 }}>
              <button type="button" className="workspace-primary" disabled={busy || loadingAccounts || !confirmPublic || !selectedAccounts.length} onClick={() => void executeSync(selectedAccounts, false)}>
                <Send size={14} /> {busy ? "同步中…" : "开始同步"}
              </button>
              {!busy && failedTargets.length > 0 && preparedRef.current && (
                <button type="button" className="workspace-btn" onClick={() => void executeSync(failedTargets, true)}>
                  <RefreshCw size={14} /> 重试失败平台（{failedTargets.length}）
                </button>
              )}
              <button type="button" className="workspace-btn" disabled={busy} onClick={onClose}>关闭</button>
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}
