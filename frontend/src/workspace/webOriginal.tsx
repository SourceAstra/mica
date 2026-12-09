import { useEffect, useState } from "react";
import { api } from "./api";

export type WebOriginalState = "" | "loading" | "ready" | "none";

// 快照存的是排版与正文；图片等大体积资源仍引用原网站，联网时正常显示，离线可能缺失
export const WEB_ORIGINAL_HINT = "原件已存本机；图片等资源仍来自原网站，联网时正常显示，离线时可能缺失。";

/** 网页原件查看器：探测原件接口，缺原件时自动补抓一次（后端缺省重取升级）。 */
export function useWebOriginal(itemId: string, active: boolean) {
  const [state, setState] = useState<WebOriginalState>("");
  useEffect(() => {
    setState("");
    if (!itemId || !active) return;
    let live = true;
    const src = `/api/v1/reader/item/${encodeURIComponent(itemId)}/original.html`;
    (async () => {
      // 首次补抓在站点渲染慢/网络抖动时可能失败：自动再试一轮，两轮都不行才判「无原件」
      for (let attempt = 0; attempt < 2; attempt++) {
        const probe = await fetch(src);
        if (probe.ok) { if (live) setState("ready"); return; }
        if (probe.status !== 404) break;
        try {
          await api(`/reader/item/${encodeURIComponent(itemId)}/prepare`, { method: "POST", body: JSON.stringify({ mode: "full" }) });
        } catch { /* 补抓失败：再试一轮 */ }
        const retry = await fetch(src);
        if (retry.ok) { if (live) setState("ready"); return; }
      }
      if (live) setState("none");
    })().catch(() => { if (live) setState("none"); });
    return () => { live = false; };
  }, [itemId, active]);
  const src = `/api/v1/reader/item/${encodeURIComponent(itemId)}/original.html`;
  return { state, src };
}

export function WebOriginalFrame({ itemId, title, onUnavailable }: {
  itemId: string;
  title: string;
  onUnavailable?: () => void;
}) {
  const { state, src } = useWebOriginal(itemId, true);
  useEffect(() => {
    if (state === "none" && onUnavailable) onUnavailable();  // 没有原件：交回调用方回退排版
  }, [state, onUnavailable]);
  if (state === "") return <p className="workspace-note" role="status" style={{ textAlign: "center", padding: "36px 0" }}>正在获取网页原件…</p>;
  if (state !== "ready") return null;
  return (
    <>
      <iframe className="workspace-html-frame" src={src} sandbox=""
        referrerPolicy="no-referrer" title={title} />
      <p className="workspace-note">{WEB_ORIGINAL_HINT}</p>
    </>
  );
}
