import { useEffect, useRef, useState } from "react";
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

/** 页面流式详情视图用的自适应原件框：iframe 顶到自身布局位置，高度顶满视口剩余空间（随窗口自适应）。 */
export function WebOriginalFrame({ itemId, title, onUnavailable, minHeight = 420 }: {
  itemId: string;
  title: string;
  onUnavailable?: () => void;
  minHeight?: number;
}) {
  const { state, src } = useWebOriginal(itemId, true);
  const holder = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(minHeight);
  useEffect(() => {
    if (state === "none" && onUnavailable) onUnavailable();  // 没有原件：交回调用方回退排版
  }, [state, onUnavailable]);
  useEffect(() => {
    if (state !== "ready") return;
    const node = holder.current;
    if (!node) return;
    const update = () => {
      const top = node.getBoundingClientRect().top;
      setHeight(Math.max(minHeight, Math.round(window.innerHeight - top - 52)));  // 52：提示行与页脚呼吸空间
    };
    update();
    // 布局早期量的 top 会失真（字体/上方摘要渲染后变化）、进出全屏也会改布局：延迟复测直至收敛
    const timers = [window.setTimeout(update, 350), window.setTimeout(update, 1000), window.setTimeout(update, 2500)];
    const observer = new ResizeObserver(update);
    observer.observe(document.body);
    observer.observe(node);
    window.addEventListener("resize", update);
    document.addEventListener("fullscreenchange", update);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", update);
      document.removeEventListener("fullscreenchange", update);
      timers.forEach((timer) => window.clearTimeout(timer));
    };
  }, [state, minHeight]);
  if (state === "") return <p className="workspace-note" role="status" style={{ textAlign: "center", padding: "36px 0" }}>正在获取网页原件…</p>;
  if (state !== "ready") return null;
  return (
    <div ref={holder}>
      <iframe className="workspace-html-frame" style={{ height }} src={src} sandbox=""
        referrerPolicy="no-referrer" title={title} />
      <p className="workspace-note">{WEB_ORIGINAL_HINT}</p>
    </div>
  );
}
