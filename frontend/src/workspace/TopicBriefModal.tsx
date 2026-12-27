import { useCallback, useEffect, useRef, useState } from "react";
import { Check, Copy, Download, Smartphone } from "lucide-react";
import { api, message } from "./api";
import { MarkdownView } from "./MarkdownView";
import type { TopicBriefFormat } from "./types";
import { Modal, Tabs, withLocalConfirm } from "./ui";

const BRIEF_OPTIONS: { id: TopicBriefFormat; label: string }[] = [
  { id: "one_pager", label: "一页结论简报" },
  { id: "comparison_matrix", label: "对比分析表" },
  { id: "presentation_outline", label: "汇报大纲" },
];

type MobileChannel = { id: string; name: string; ready: boolean };

export function TopicBriefModal({
  topicId,
  topicName,
  onClose,
  onError,
  onNotice,
}: {
  topicId: string;
  topicName: string;
  onClose: () => void;
  onError: (msg: string) => void;
  onNotice: (msg: string) => void;
}) {
  const [briefFormat, setBriefFormat] = useState<TopicBriefFormat>("one_pager");
  const [briefMd, setBriefMd] = useState("");
  const [briefBusy, setBriefBusy] = useState(false);
  const [mobileChannels, setMobileChannels] = useState<MobileChannel[]>([]);
  const [selectedChannelId, setSelectedChannelId] = useState("");
  const [pushBusy, setPushBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [modalError, setModalError] = useState("");
  const [modalNotice, setModalNotice] = useState("");
  const briefReqRef = useRef<AbortController | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  const loadBrief = useCallback(async (fmt: TopicBriefFormat) => {
    briefReqRef.current?.abort();
    const controller = new AbortController();
    briefReqRef.current = controller;
    setBriefFormat(fmt);
    setBriefBusy(true);
    setModalError("");
    try {
      const res = await api<{ markdown: string }>(`/topics/${encodeURIComponent(topicId)}/brief`, {
        method: "POST",
        body: JSON.stringify({ format: fmt }),
        signal: controller.signal,
      });
      if (!controller.signal.aborted) setBriefMd(res.markdown || "");
    } catch (e) {
      if (!controller.signal.aborted) {
        const msg = message(e);
        setModalError(msg);
        onError(msg);
      }
    } finally {
      if (briefReqRef.current === controller) {
        briefReqRef.current = null;
        setBriefBusy(false);
      }
    }
  }, [topicId, onError]);

  useEffect(() => {
    const controller = new AbortController();
    void loadBrief("one_pager");
    void api<{
      channels?: {
        manifest: { id: string; name: string };
        config?: { enabled?: boolean; allowed_peers?: string[] };
        status?: { running?: boolean };
        ready?: boolean;
      }[];
    }>("/channels", { signal: controller.signal })
      .then((chRes) => {
        if (controller.signal.aborted) return;
        const list = (chRes.channels || []).map((c) => ({
          id: c.manifest.id,
          name: c.manifest.name,
          ready: typeof c.ready === "boolean"
            ? c.ready
            : Boolean(c.config?.enabled && ((c.config?.allowed_peers?.length ?? 0) > 0 || c.status?.running)),
        }));
        setMobileChannels(list);
        const firstReady = list.find((c) => c.ready);
        if (firstReady) setSelectedChannelId(firstReady.id);
      })
      .catch((e) => {
        if (!controller.signal.aborted) setModalError(`读取手机推送通道失败：${message(e)}`);
      });
    return () => {
      controller.abort();
      briefReqRef.current?.abort();
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
    };
  }, [loadBrief]);

  const pushBriefToMobile = async () => {
    if (!briefMd) return;
    setPushBusy(true);
    setModalError("");
    setModalNotice("");
    onError("");
    try {
      const { result: res } = await withLocalConfirm((allowLocal) =>
        api<{ channel_name?: string; channel_id?: string }>(
          `/topics/${encodeURIComponent(topicId)}/brief/push-mobile`,
          {
            method: "POST",
            body: JSON.stringify({
              format: briefFormat,
              markdown: briefMd,
              channel_id: selectedChannelId || undefined,
              allow_local: allowLocal,
            }),
          },
        ),
      );
      const msg = `已将专题简报推送到手机（${res.channel_name || res.channel_id || "手机通道"}）。`;
      setModalNotice(msg);
      onNotice(msg);
    } catch (e) {
      const msg = message(e);
      setModalError(msg);
      onError(msg);
    } finally {
      setPushBusy(false);
    }
  };

  const downloadBriefMd = () => {
    if (!briefMd) return;
    const blob = new Blob([briefMd], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${topicName.replace(/[/:*?"<>|]/g, "_")}-${briefFormat}.md`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const copyBrief = () => {
    if (!briefMd) return;
    void (navigator.clipboard ? navigator.clipboard.writeText(briefMd) : Promise.reject(new Error("当前环境无法复制，请下载 Markdown"))).then(() => {
      setCopied(true);
      setModalNotice("已复制简报 Markdown");
      onNotice("已复制简报 Markdown");
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => {
        copyTimerRef.current = null;
        setCopied(false);
      }, 2000);
    }).catch((e) => setModalNotice(`复制失败：${message(e)}`));
  };

  const readyChannels = mobileChannels.filter((c) => c.ready);
  const selectedChannel = readyChannels.find((c) => c.id === selectedChannelId);

  return (
    <Modal title={`导出结构化简报 · ${topicName}`} close={onClose}>
      <div className="workspace-stack" style={{ gap: 10 }}>
        {modalError && <p className="workspace-error" role="alert" style={{ margin: 0 }}>{modalError}</p>}
        {modalNotice && <p className="workspace-banner" role="status" style={{ margin: 0 }}>{modalNotice}</p>}
        <Tabs
          className="v5-segmented"
          label="简报格式"
          active={briefFormat}
          onChange={(v) => void loadBrief(v as TopicBriefFormat)}
          items={BRIEF_OPTIONS}
        />
        <div className="workspace-card" style={{ maxHeight: "52vh", overflowY: "auto" }}>
          {briefBusy ? <p className="workspace-note">正在生成简报…</p> : <MarkdownView content={briefMd} allowRemoteImages={false} />}
        </div>
        <div className="workspace-dialog-actions" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
          <div className="v5-tr-card-head">
            {readyChannels.length > 1 && (
              <select
                aria-label="选择手机推送通道"
                value={selectedChannelId}
                onChange={(e) => setSelectedChannelId(e.target.value)}
                style={{ height: 32, borderRadius: 8, padding: "0 8px", fontSize: 12.5 }}
              >
                {readyChannels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            )}
            <button
              type="button"
              className="v5-btn primary"
              disabled={!briefMd || pushBusy}
              title={
                readyChannels.length > 0
                  ? "通过已配对的手机通道（飞书/微信/企微/钉钉）推送本简报到手机"
                  : "需先在「设置 → 手机联动」配对飞书/微信/企微/钉钉通道"
              }
              onClick={() => void pushBriefToMobile()}
            >
              <Smartphone size={14} aria-hidden="true" />
              {pushBusy ? "推送中…" : selectedChannel ? `推送到${selectedChannel.name}` : "推送到手机"}
            </button>
          </div>
          <div className="v5-tr-card-head">
            <button type="button" className="v5-btn" disabled={!briefMd} onClick={downloadBriefMd}>
              <Download size={14} aria-hidden="true" /> 下载 .md
            </button>
            <button type="button" className="v5-btn" disabled={!briefMd} onClick={copyBrief}>
              {copied ? <Check size={14} /> : <Copy size={14} />}
              {copied ? "已复制" : "复制 Markdown"}
            </button>
          </div>
        </div>
      </div>
    </Modal>
  );
}
