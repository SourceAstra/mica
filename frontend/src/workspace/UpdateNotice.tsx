import { Download, ExternalLink, X } from "lucide-react";
import type { UpdateBannerInfo } from "./App";

// 亮点形如「**标题**：说明」，拆成标题与说明两段展示
function splitHighlight(item: string): { title: string; desc: string } {
  const match = /^\*\*(.+?)\*\*[：:]\s*(.*)$/.exec(item);
  return match ? { title: match[1], desc: match[2] } : { title: "", desc: item };
}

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
  return (
    <aside className="v5-update-notice" role="dialog" aria-label={`发现新版本 v${info.latest}`}>
      <button type="button" className="v5-update-notice-x" aria-label="关闭更新提醒" onClick={onSnooze}>
        <X size={14} aria-hidden="true" />
      </button>
      <span className="v5-update-kicker">新版本可用</span>
      <strong className="v5-update-notice-title">Mica v{info.latest}</strong>
      <p className="v5-update-meta">
        {[info.current ? `当前 v${info.current}` : "", info.published_at].filter(Boolean).join(" · ")}
      </p>
      {highlights.length > 0 ? (
        <ul className="v5-update-notice-list">
          {highlights.map(({ title, desc }, idx) => (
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
        <a
          className={`v5-btn${info.download_url ? " is-primary" : ""}`}
          href={info.download_url || releaseUrl}
          target="_blank"
          rel="noreferrer"
        >
          {info.download_url
            ? <Download size={14} aria-hidden="true" />
            : <ExternalLink size={14} aria-hidden="true" />}
          {info.download_url ? info.download_label || "立即下载" : "前往发布页"}
        </a>
        {info.download_url && (
          <a className="v5-btn" href={releaseUrl} target="_blank" rel="noreferrer">
            发布页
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
