import { ArrowRight, Download, ExternalLink, X } from "lucide-react";
import { MicaLogoMark } from "./ui";
import type { UpdateBannerInfo } from "./App";

// 亮点形如「**标题**：说明」，拆成标题与说明两段展示
function splitHighlight(item: string): { title: string; desc: string } {
  const match = /^\*\*(.+?)\*\*[：:]\s*(.*)$/.exec(item);
  return match ? { title: match[1], desc: match[2] } : { title: "", desc: item };
}

// 小窗只展开前几条亮点，其余引导去发布页
const SHOWN_HIGHLIGHTS = 3;

/** 登录后发现新版本时在右下角弹出：本次更新亮点 + 本机平台安装包直链。 */
export function UpdateNotice({ info, onSnooze, onDismiss, onOpenAbout }: {
  info: UpdateBannerInfo;
  onSnooze: () => void;
  onDismiss: () => void;
  onOpenAbout: () => void;
}) {
  const highlights = (info.highlights ?? []).map(splitHighlight);
  // 发布页跟随安装包所在站点（Windows 在 Gitee，Linux deb 在 GitHub）
  const releaseUrl = info.download_url?.includes("gitee.com")
    ? info.gitee_url
    : info.github_url || info.gitee_url || info.release_url;
  const hasDownload = Boolean(info.download_url);
  return (
    <aside className="v5-update-notice" role="dialog" aria-label={`发现新版本 v${info.latest}`}>
      <button type="button" className="v5-update-notice-x" aria-label="关闭更新提醒" onClick={onSnooze}>
        <X size={16} aria-hidden="true" />
      </button>
      <div className="v5-update-version">
        <MicaLogoMark size={24} />
        {info.current && (
          <>
            <span className="v5-update-from">v{info.current}</span>
            <ArrowRight size={16} aria-hidden="true" />
          </>
        )}
        <strong>v{info.latest}</strong>
      </div>
      <p className="v5-update-meta">
        {["Mica 更新", info.published_at && `发布于 ${info.published_at}`].filter(Boolean).join(" · ")}
      </p>
      <hr className="v5-update-hr" />
      {highlights.length > 0 ? (
        <ul className="v5-update-notice-list">
          {highlights.slice(0, SHOWN_HIGHLIGHTS).map(({ title, desc }, idx) => (
            <li key={idx}>
              {title && <b>{title}</b>}
              <span>{desc}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="v5-update-desc">新版本已发布，可前往发布页查看完整更新说明。</p>
      )}
      <div className="v5-update-notice-actions">
        <a className="v5-btn primary" href={info.download_url || releaseUrl} target="_blank" rel="noreferrer">
          {hasDownload ? <Download size={16} aria-hidden="true" /> : <ExternalLink size={16} aria-hidden="true" />}
          {hasDownload ? info.download_label || "立即下载" : "前往发布页"}
        </a>
        {hasDownload && (
          <a className="v5-update-more" href={releaseUrl} target="_blank" rel="noreferrer">
            {highlights.length > 0 ? `全部 ${highlights.length} 项更新` : "完整更新说明"}
          </a>
        )}
      </div>
      <div className="v5-update-notice-foot">
        <button type="button" className="v5-update-link" onClick={onOpenAbout}>
          关于与更新
        </button>
        <span className="v5-update-foot-right">
          <button type="button" className="v5-update-link" onClick={onSnooze}>
            稍后提醒
          </button>
          <button type="button" className="v5-update-link" onClick={onDismiss}>
            忽略此版本
          </button>
        </span>
      </div>
    </aside>
  );
}
