import { useEffect, useState } from "react";
import { Github, Star } from "lucide-react";
import { api } from "./api";
import { MicaLogoMark } from "./ui";

type ReleaseNotes = {
  version: string;
  date: string;
  sections: { title: string; items: string[] }[];
};

type AboutInfo = {
  app: string;
  tagline: string;
  author: string;
  wechat?: string | null;
  project_url: string;
  gitee_url?: string | null;
  license: string;
  version: string;
  release_notes?: ReleaseNotes | null;
  runtime: { python: string; platform: string; data_dir: string };
};

type RuntimeDiagnostics = {
  path: string;
  exists: boolean;
  overrides: { key: string; value: unknown; default: unknown }[];
  warnings: string[];
};

type UpdateCheck = {
  state: "ok" | "unavailable";
  reason?: string;
  latest?: string;
  has_update?: boolean;
  source?: "gitee" | "github";
};

function repoSlug(url: string): string | null {
  try {
    const parsed = new URL(url);
    if (parsed.hostname !== "github.com") return null;
    const slug = parsed.pathname.replace(/^\/+|\/+$/g, "");
    return slug || null;
  } catch {
    return null;
  }
}

export function AboutSettings() {
  const [info, setInfo] = useState<AboutInfo | null>(null);
  const [error, setError] = useState("");
  const [stars, setStars] = useState<number | null>(null);
  const [update, setUpdate] = useState<UpdateCheck | null>(null);
  const [runtimeDiag, setRuntimeDiag] = useState<RuntimeDiagnostics | null>(null);
  const [checking, setChecking] = useState(false);
  const [copied, setCopied] = useState(false);

  function copyWechat() {
    const id = info?.wechat;
    if (!id) return;
    const done = () => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    };
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(id).then(done).catch(done);
    } else {
      done();
    }
  }

  async function checkUpdate() {
    setChecking(true);
    try {
      const data = await api<UpdateCheck>("/updates/check?force=1");
      setUpdate(data);
    } catch {
      setUpdate({ state: "unavailable", reason: "检查请求失败" });
    } finally {
      setChecking(false);
    }
  }

  useEffect(() => {
    let alive = true;
    api<AboutInfo>("/about")
      .then((data) => { if (alive) setInfo(data); })
      .catch((e) => { if (alive) setError(String(e?.message || e)); });
    api<RuntimeDiagnostics>("/settings/runtime-config")
      .then((diag) => { if (alive) setRuntimeDiag(diag); })
      .catch(() => {});
    return () => { alive = false; };
  }, []);

  const projectUrl = info?.project_url ?? "";
  const slug = projectUrl ? repoSlug(projectUrl) : null;

  // Star 数仅作展示，取不到就静默隐藏，不打扰页面。
  useEffect(() => {
    if (!slug) return;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 4000);
    fetch(`https://api.github.com/repos/${slug}`, { signal: ctrl.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { stargazers_count?: unknown } | null) => {
        if (data && typeof data.stargazers_count === "number") setStars(data.stargazers_count);
      })
      .catch(() => {});
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [slug]);

  if (!info) return <p className="workspace-note" role="status">{error || "正在读取版本信息…"}</p>;

  return (
    <div className="workspace-stack about-page">
      <section className="about-hero" aria-label="关于 mica">
        <MicaLogoMark size={48} />
        <div className="about-hero-text">
          <h2>
            mica
            <span className="about-version">v{info.version}</span>
          </h2>
          <p>{info.tagline}。让知识主动到来，让知识创造价值。</p>
        </div>
      </section>

      <section className="about-star" aria-label="支持 mica">
        <div className="about-star-copy">
          <h3>
            <Github size={16} aria-hidden="true" />
            觉得 mica 有用？
          </h3>
          <p>mica 是开源项目。一个 Star 能让它被更多人发现，也是持续打磨的动力。</p>
        </div>
        <div className="about-star-actions">
          <a className="workspace-primary about-star-btn" href={projectUrl} target="_blank" rel="noreferrer">
            <Star size={15} aria-hidden="true" />
            去 GitHub 点 Star
            {stars !== null && (
              <span className="about-star-count">
                <Star size={11} aria-hidden="true" />
                {stars}
              </span>
            )}
          </a>
          <a className="workspace-btn" href={`${projectUrl}/issues`} target="_blank" rel="noreferrer">提交 Issue</a>
          <a className="workspace-btn" href={`${projectUrl}/releases`} target="_blank" rel="noreferrer">发布记录</a>
        </div>
      </section>

      {info.release_notes && (
        <section className="settings-panel workspace-form about-notes" aria-label="更新说明">
          <h2>
            v{info.release_notes.version} 更新说明
            <small className="about-notes-date">{info.release_notes.date}</small>
          </h2>
          {info.release_notes.sections.map((section) => (
            <div className="about-notes-section" key={section.title}>
              <h3>{section.title}</h3>
              <ul>
                {section.items.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>
          ))}
          <p className="workspace-note">
            完整更新日志见{" "}
            <a className="about-link" href={`${projectUrl}/blob/master/CHANGELOG.md`} target="_blank" rel="noreferrer">
              CHANGELOG.md
            </a>
            。
          </p>
        </section>
      )}

      <section className="settings-panel workspace-form" aria-label="检查更新">
        <h2>版本与更新</h2>
        <div className="workspace-actions" style={{ alignItems: "center" }}>
          <span className="workspace-note">当前版本 v{info.version}</span>
          <button type="button" className="workspace-btn" disabled={checking} onClick={() => void checkUpdate()}>
            {checking ? "正在检查…" : "检查更新"}
          </button>
          {info.gitee_url && (
            <a className="workspace-btn" href={`${info.gitee_url}/releases`} target="_blank" rel="noreferrer">
              国内下载（Gitee）
            </a>
          )}
          <a className="workspace-btn" href={`${projectUrl}/releases`} target="_blank" rel="noreferrer">
            GitHub Releases
          </a>
          <a className="workspace-btn" href="#welcome">
            查看欢迎序幕
          </a>
        </div>
        {update?.state === "ok" && update.has_update && (
          <p className="workspace-banner" role="status">
            新版本 v{update.latest} 已发布{update.source === "gitee" ? "（Gitee）" : "（GitHub）"}。
            {info.gitee_url && <a href={`${info.gitee_url}/releases`} target="_blank" rel="noreferrer">国内下载（Gitee）</a>}
            <a href={`${projectUrl}/releases`} target="_blank" rel="noreferrer">前往 GitHub 下载</a>
            （仅提醒，不自动安装）
          </p>
        )}
        {update?.state === "ok" && !update.has_update && (
          <p className="workspace-note" role="status">经 GitHub 核对，已是最新版本。</p>
        )}
        {update?.state === "unavailable" && (
          <p className="workspace-note" role="status">暂时无法检查：{update.reason}。</p>
        )}
        <p className="workspace-note">
          优先检查 Gitee 版本清单。镜像未发现更新时向 GitHub 核对。安装包可在发行版页面手动下载。
        </p>
      </section>

      <section className="settings-panel workspace-form" aria-label="项目信息">
        <h2>项目信息</h2>
        <dl className="about-grid">
          <div>
            <dt>作者交流</dt>
            <dd>
              <span>
                微信号 <code>{info.wechat ?? ""}</code>
              </span>
              {info.wechat && (
                <button type="button" className="workspace-btn about-copy-btn" onClick={copyWechat}>
                  {copied ? "已复制" : "复制微信号"}
                </button>
              )}
            </dd>
          </div>
          <div>
            <dt>许可</dt>
            <dd>
              <a className="about-link" href="https://opensource.org/licenses/MIT" target="_blank" rel="noreferrer">
                {info.license}
              </a>
            </dd>
          </div>
          <div>
            <dt>项目地址</dt>
            <dd>
              <a className="about-link" href={projectUrl} target="_blank" rel="noreferrer">
                {projectUrl.replace(/^https?:\/\//, "")}
              </a>
            </dd>
          </div>
        </dl>
      </section>

      <section className="settings-panel workspace-form" aria-label="运行环境">
        <h2>运行环境</h2>
        <dl className="about-grid">
          <div>
            <dt>Python</dt>
            <dd>{info.runtime.python}</dd>
          </div>
          <div>
            <dt>系统</dt>
            <dd>{info.runtime.platform}</dd>
          </div>
          <div className="about-span">
            <dt>数据目录</dt>
            <dd><code>{info.runtime.data_dir}</code></dd>
          </div>
        </dl>
        {runtimeDiag && (
          <details className="settings-disclosure" style={{ marginTop: 8 }}>
            <summary>运行参数诊断（runtime.toml）</summary>
            <div className="workspace-form">
              <p className="workspace-note">
                配置文件：<code>{runtimeDiag.path || "未指定"}</code>（{runtimeDiag.exists ? "已加载" : "未创建，全部使用内置默认值"}）
              </p>
              {runtimeDiag.warnings.length > 0 && (
                <div className="workspace-error" role="alert">
                  {runtimeDiag.warnings.map((w) => <div key={w}>{w}</div>)}
                </div>
              )}
              {runtimeDiag.overrides.length > 0 ? (
                <dl className="about-grid">
                  {runtimeDiag.overrides.map((item) => (
                    <div key={item.key}>
                      <dt><code>{item.key}</code></dt>
                      <dd>{String(item.value)} <small>（默认 {String(item.default)}）</small></dd>
                    </div>
                  ))}
                </dl>
              ) : (
                <p className="workspace-note">当前全部运行参数均使用内置默认值。</p>
              )}
            </div>
          </details>
        )}
      </section>
    </div>
  );
}
