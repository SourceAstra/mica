import { useEffect, useReducer } from "react";
import { MicaLogoMark } from "./ui";
import { helpSections } from "./helpSections";

/**
 * 应用内《使用指南》页面（#help / #help/<小节>）。
 * 内容在 helpSections.tsx 里以组件形式维护，不读任何 markdown 文件。
 * standalone：引导页门禁期间以新标签打开时使用——无 shell、零 API 调用；
 * 此时 App 未挂载、没人监听 hashchange，所以小节切换由自己监听。
 */
export function HelpView({ section: sectionProp, standalone = false }: {
  section?: string;
  standalone?: boolean;
}) {
  const [, retick] = useReducer((x: number) => x + 1, 0);
  useEffect(() => {
    if (!standalone) return;
    const onHash = () => retick();
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [standalone, retick]);
  const section = standalone
    ? window.location.hash.replace(/^#help\/?/, "") || undefined
    : sectionProp;
  const index = helpSections.findIndex((s) => s.key === section);
  const meta = index >= 0 ? helpSections[index] : undefined;
  const prev = index > 0 ? helpSections[index - 1] : undefined;
  const next = index >= 0 && index < helpSections.length - 1 ? helpSections[index + 1] : undefined;

  const content = meta ? (
    <article className="help-article">
      <p className="help-tocline">
        <a href="#help">← 全部目录</a>
      </p>
      <h1>{meta.title}</h1>
      <p className="help-lede">{meta.brief}</p>
      {meta.body}
      <div className="help-prevnext">
        {prev
          ? <a className="workspace-btn" href={`#help/${prev.key}`}>← {prev.title}</a>
          : <span aria-hidden="true" />}
        {next
          ? <a className="workspace-btn" href={`#help/${next.key}`}>{next.title} →</a>
          : <span aria-hidden="true" />}
      </div>
    </article>
  ) : (
    <article className="help-article">
      <h1>使用指南</h1>
      <p className="help-lede">
        让知识主动到来，让知识创造价值。从安装启动到连接手机、工坊创作，按小节阅读；第一次使用建议从「第一次启动」开始。
      </p>
      <div className="help-landing-grid">
        {helpSections.map((s, i) => (
          <a key={s.key} className="help-card" href={`#help/${s.key}`}>
            <span className="help-card-num v5-tabular">{String(i + 1).padStart(2, "0")}</span>
            <strong>{s.title}</strong>
            <span className="help-card-brief">{s.brief}</span>
          </a>
        ))}
      </div>
    </article>
  );

  if (standalone) {
    // 不在 .workspace-app 内时主题变量（--v5-*）不可用，所以自带一个 workspace-app 壳。
    // 「返回引导」同窗口跳回 /：hash 不再以 #help 开头，引导门禁会重新接管并渲染引导页。
    return (
      <div className="workspace-app help-standalone">
        <header className="help-standalone-head">
          <span className="help-standalone-brand">
            <MicaLogoMark size={22} />
            <span>mica</span>
            <span className="help-standalone-sub">使用指南</span>
          </span>
          <button
            type="button"
            className="workspace-btn help-back-btn"
            onClick={() => {
              window.location.href = "/";
            }}
          >
            ← 返回引导
          </button>
        </header>
        {content}
      </div>
    );
  }
  return <div className="help-page">{content}</div>;
}
