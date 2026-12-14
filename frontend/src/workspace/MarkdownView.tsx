import { useEffect, useId, useState } from "react";
import type { ReactNode } from "react";
import { renderToString } from "katex";
import "katex/dist/katex.min.css";

const HEADING = /^(#{1,6})\s+(.+)$/;
const TABLE_DIVIDER = /^\s*\|?[\s:-]+\|[\s|:-]*$/;
const HTML_BREAK = "<br[ \\t]*/?>";
const LEADING_BREAK = new RegExp(`^${HTML_BREAK}`, "i");
const TRAILING_BREAK = new RegExp(`${HTML_BREAK}$`, "i");
const INLINE_BREAK = new RegExp(HTML_BREAK, "iy");
let mermaidQueue: Promise<unknown> = Promise.resolve();

function renderCodePre(code: string, lang = "", key?: string) {
  return (
    <pre key={key} className="md-pre">
      {lang && <div className="md-pre-lang">{lang}</div>}
      <code>{code}</code>
    </pre>
  );
}

// 串行初始化与渲染，避免多图并发修改 mermaid 全局主题配置
function MermaidBlock({ code }: { code: string }) {
  const id = `mmd-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const [light, setLight] = useState(() => typeof document !== "undefined" && document.body.classList.contains("theme-light"));
  const [svg, setSvg] = useState("");

  useEffect(() => {
    const mo = new MutationObserver(() => setLight(document.body.classList.contains("theme-light")));
    mo.observe(document.body, { attributes: true, attributeFilter: ["class"] });
    return () => mo.disconnect();
  }, []);

  useEffect(() => {
    let alive = true;
    const task = mermaidQueue.then(async () => {
      const { default: mermaid } = await import("mermaid");
      mermaid.initialize({
        startOnLoad: false,
        securityLevel: "strict",
        suppressErrorRendering: true,
        theme: light ? "default" : "dark",
        fontFamily: "inherit",
      });
      try {
        return (await mermaid.render(id, code)).svg;
      } catch (err) {
        const quoted = /^\s*(graph|flowchart)\b/i.test(code)
          ? code.replace(/(\b[A-Za-z0-9_-]+)\[([^\]"\n]*[():/\\>][^\]"\n]*)\]/g, (_, n, l) => `${n}["${l.replace(/"/g, "'")}"]`)
          : code;
        if (quoted !== code) return (await mermaid.render(`${id}q`, quoted)).svg;
        throw err;
      }
    });
    mermaidQueue = task.catch(() => {});
    task.then((out) => alive && setSvg(out), () => alive && setSvg(""));
    return () => { alive = false; };
  }, [code, id, light]);

  return svg ? <div className="md-mermaid" dangerouslySetInnerHTML={{ __html: svg }} /> : renderCodePre(code, "mermaid");
}

function renderKatexHtml(expr: string, displayMode: boolean): string | null {
  const trimmed = expr.trim();
  if (!trimmed) return null;
  try {
    return renderToString(trimmed, {
      displayMode,
      throwOnError: false,
      strict: false,
      output: "htmlAndMathml",
    });
  } catch {
    return null;
  }
}

function consumeMathBlock(
  lines: string[],
  startIndex: number,
): { endLine: number; expr: string } | null {
  const trimmed = lines[startIndex].trim();
  if (trimmed.startsWith("$$")) {
    if (trimmed.length > 4 && trimmed.endsWith("$$") && !trimmed.endsWith("\\$$")) {
      return { endLine: startIndex + 1, expr: trimmed.slice(2, -2) };
    }
    const rest = trimmed.slice(2);
    for (let j = startIndex + 1; j < lines.length; j++) {
      const jt = lines[j].trim();
      if (jt.endsWith("$$") && !jt.endsWith("\\$$")) {
        const inner = [rest, ...lines.slice(startIndex + 1, j), jt.slice(0, -2)].join("\n");
        return { endLine: j + 1, expr: inner };
      }
    }
    return null;
  }
  if (trimmed.startsWith("\\[")) {
    if (trimmed.length > 4 && trimmed.endsWith("\\]") && !trimmed.endsWith("\\\\]")) {
      return { endLine: startIndex + 1, expr: trimmed.slice(2, -2) };
    }
    const rest = trimmed.slice(2);
    for (let j = startIndex + 1; j < lines.length; j++) {
      const jt = lines[j].trim();
      if (jt.endsWith("\\]") && !jt.endsWith("\\\\]")) {
        const inner = [rest, ...lines.slice(startIndex + 1, j), jt.slice(0, -2)].join("\n");
        return { endLine: j + 1, expr: inner };
      }
    }
    return null;
  }
  return null;
}

function matchInlineMath(
  text: string,
  pos: number,
): { end: number; expr: string; displayMode: boolean } | null {
  if (pos > 0 && text[pos - 1] === "\\") return null;

  if (text.startsWith("$$", pos)) {
    let i = pos + 2;
    while (i < text.length - 1) {
      if (text[i] === "\\" && i + 1 < text.length) {
        i += 2;
        continue;
      }
      if (text[i] === "$" && text[i + 1] === "$") {
        const expr = text.slice(pos + 2, i);
        if (expr.trim()) return { end: i + 2, expr, displayMode: false };
        return null;
      }
      i++;
    }
    return null;
  }

  if (text.startsWith("\\(", pos)) {
    let i = pos + 2;
    while (i < text.length - 1) {
      if (text[i] === "\\" && text[i + 1] === ")") {
        const expr = text.slice(pos + 2, i);
        if (expr.trim()) return { end: i + 2, expr, displayMode: false };
        return null;
      }
      i++;
    }
    return null;
  }

  if (text[pos] === "$") {
    const next = text[pos + 1];
    if (!next || /\s/.test(next)) return null;
    let i = pos + 1;
    while (i < text.length) {
      if (text[i] === "\n") return null;
      if (text[i] === "\\" && i + 1 < text.length) {
        i += 2;
        continue;
      }
      if (text[i] === "$") {
        if (text[i + 1] === "$") return null;
        if (/\s/.test(text[i - 1])) return null;
        const after = text[i + 1];
        if (after && /\d/.test(after)) return null;
        const expr = text.slice(pos + 1, i);
        if (!expr) return null;
        // 避免将同一行内的多个货币数字（如 "$100，公式"）误识别为行内公式
        if (
          /^\d/.test(expr) &&
          /[\s，。；：、]/.test(expr) &&
          !/[\\^_=+\-*/<>|{}]/.test(expr)
        ) {
          return null;
        }
        return { end: i + 1, expr, displayMode: false };
      }
      i++;
    }
  }
  return null;
}

export interface MarkdownBlock {
  id: string;
  startLine: number;
  endLine: number;
  text: string;
  isImage: boolean;
  imageCaption?: string;
  imagePath?: string;
}

export function safeHref(raw: string): string | null {
  const href = raw.trim();
  if (/[\\\u0000-\u001f\u007f]/.test(href)) return null;
  if (/^https?:\/\//i.test(href) || (href.startsWith("/") && !href.startsWith("//"))) return href;
  return null;
}

/** 外链统一出口：地址过不了 safeHref 就降级为纯文本（防 javascript: 等协议注入）。 */
export function SafeLink({ href, className, title, children }: {
  href?: string | null; className?: string; title?: string; children: ReactNode;
}) {
  const safe = safeHref(href ?? "");
  return safe ? (
    <a href={safe} target="_blank" rel="noreferrer" className={className} title={title}>{children}</a>
  ) : (
    <span className={className} title={title}>{children}</span>
  );
}

function safeImageSrc(raw: string, allowRemoteImages: boolean): string | null {
  const src = raw.trim();
  if (
    src.startsWith("/api/v1/") ||
    (allowRemoteImages && /^https?:\/\//i.test(src)) ||
    /^data:image\/(?:png|jpeg|jpg|webp|gif);base64,/i.test(src)
  ) {
    return src;
  }
  return null;
}

function parseTableCells(row: string): string[] {
  return row.replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
}

function readTable(lines: string[], start: number) {
  const header = lines[start].trim();
  if (!header.includes("|") || !TABLE_DIVIDER.test(lines[start + 1] ?? "")) return null;

  const headers = parseTableCells(header);
  const rows: string[][] = [];
  let endLine = start + 2;
  while (endLine < lines.length) {
    const row = lines[endLine].trim();
    if (!row.includes("|") || row.startsWith("```")) break;

    const cells = parseTableCells(row);
    endLine++;
    if (row.startsWith("|") && cells.length <= headers.length && TRAILING_BREAK.test(row)) {
      let joined = row;
      let next = endLine;
      while (TRAILING_BREAK.test(joined)) {
        while (next < lines.length && !lines[next].trim()) next++;
        const continuation = lines[next]?.trim() ?? "";
        if (!LEADING_BREAK.test(continuation)) break;
        joined += continuation;
        next++;
      }
      const joinedCells = parseTableCells(joined);
      if (joined.endsWith("|") && joinedCells.length === headers.length) {
        rows.push(joinedCells);
        endLine = next;
        continue;
      }
    }
    rows.push(cells);
  }
  return { headers, rows, endLine };
}

export function splitMarkdownBlocks(content: string): MarkdownBlock[] {
  const lines = (content || "").replace(/\r\n/g, "\n").split("\n");
  const out: MarkdownBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (!trimmed) {
      i++;
      continue;
    }

    const startLine = i;

    if (trimmed.startsWith("```")) {
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) i++;
      if (i < lines.length) i++;
      out.push({
        id: `blk-${startLine}`,
        startLine,
        endLine: i,
        text: lines.slice(startLine, i).join("\n"),
        isImage: false,
      });
      continue;
    }

    const mathBlk = consumeMathBlock(lines, i);
    if (mathBlk) {
      i = mathBlk.endLine;
      out.push({
        id: `blk-${startLine}`,
        startLine,
        endLine: i,
        text: lines.slice(startLine, i).join("\n"),
        isImage: false,
      });
      continue;
    }

    const imgMatch = trimmed.match(/^!\[([^\]]*)\]\(([^)]+)\)$/);
    if (imgMatch) {
      i++;
      if (i < lines.length && /^\*[^*]+\*$/.test(lines[i].trim())) i++;
      out.push({
        id: `blk-${startLine}`,
        startLine,
        endLine: i,
        text: lines.slice(startLine, i).join("\n"),
        isImage: true,
        imageCaption: imgMatch[1],
        imagePath: imgMatch[2],
      });
      continue;
    }

    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      i++;
      out.push({
        id: `blk-${startLine}`,
        startLine,
        endLine: i,
        text: lines.slice(startLine, i).join("\n"),
        isImage: false,
      });
      continue;
    }

    if (HEADING.test(trimmed)) {
      i++;
      out.push({
        id: `blk-${startLine}`,
        startLine,
        endLine: i,
        text: lines.slice(startLine, i).join("\n"),
        isImage: false,
      });
      continue;
    }

    if (trimmed.startsWith(">")) {
      while (i < lines.length && lines[i].trim().startsWith(">")) i++;
      out.push({
        id: `blk-${startLine}`,
        startLine,
        endLine: i,
        text: lines.slice(startLine, i).join("\n"),
        isImage: false,
      });
      continue;
    }

    const table = readTable(lines, i);
    if (table) {
      i = table.endLine;
      out.push({
        id: `blk-${startLine}`,
        startLine,
        endLine: i,
        text: lines.slice(startLine, i).join("\n"),
        isImage: false,
      });
      continue;
    }

    if (/^([-*+]|\d+\.)\s+/.test(trimmed)) {
      while (i < lines.length && /^([-*+]|\d+\.)\s+/.test(lines[i].trim())) i++;
      out.push({
        id: `blk-${startLine}`,
        startLine,
        endLine: i,
        text: lines.slice(startLine, i).join("\n"),
        isImage: false,
      });
      continue;
    }

    while (
      i < lines.length &&
      lines[i].trim() &&
      !HEADING.test(lines[i].trim()) &&
      !lines[i].trim().startsWith(">") &&
      !lines[i].trim().startsWith("```") &&
      !consumeMathBlock(lines, i) &&
      !/^(-{3,}|\*{3,}|_{3,})$/.test(lines[i].trim()) &&
      !/^([-*+]|\d+\.)\s+/.test(lines[i].trim()) &&
      !/^!\[[^\]]*\]\([^)]+\)$/.test(lines[i].trim())
    ) {
      i++;
    }
    out.push({
      id: `blk-${startLine}`,
      startLine,
      endLine: i,
      text: lines.slice(startLine, i).join("\n"),
      isImage: false,
    });
  }

  return out;
}

function renderInline(
  text: string,
  depth = 0,
  onPassageClick?: (passageId: string) => void,
): ReactNode[] {
  const nodes: ReactNode[] = [];
  const stickyMd =
    /(\*\*(.+?)\*\*|~~(.+?)~~|\*([^*\n]+)\*|\[([^\]]+)\]\(([^)]+)\)|\[(p\d+(?:\s*[,，、]\s*p\d+)*)\])/y;
  let pos = 0;
  let plainStart = 0;
  let idx = 0;

  const flushPlain = (end: number) => {
    if (end > plainStart) nodes.push(text.slice(plainStart, end));
  };

  while (pos < text.length) {
    const ch = text[pos];

    if (ch === "<") {
      INLINE_BREAK.lastIndex = pos;
      if (INLINE_BREAK.test(text)) {
        flushPlain(pos);
        nodes.push(<br key={`in-${idx++}`} />);
        pos = plainStart = INLINE_BREAK.lastIndex;
        continue;
      }
    }

    if (ch === "\\" && text[pos + 1] === "$") {
      flushPlain(pos);
      nodes.push("$");
      pos += 2;
      plainStart = pos;
      continue;
    }

    if (ch === "`") {
      const closeTick = text.indexOf("`", pos + 1);
      if (closeTick > pos + 1 && !text.slice(pos + 1, closeTick).includes("\n")) {
        flushPlain(pos);
        nodes.push(
          <code key={`in-${idx++}`} className="md-code">
            {text.slice(pos + 1, closeTick)}
          </code>,
        );
        pos = closeTick + 1;
        plainStart = pos;
        continue;
      }
    }

    if (ch === "$" || (ch === "\\" && text[pos + 1] === "(")) {
      const math = matchInlineMath(text, pos);
      if (math) {
        const html = renderKatexHtml(math.expr, math.displayMode);
        if (html) {
          flushPlain(pos);
          nodes.push(
            <span
              key={`in-${idx++}`}
              className="md-math-inline"
              dangerouslySetInnerHTML={{ __html: html }}
            />,
          );
          pos = math.end;
          plainStart = pos;
          continue;
        }
      }
    }

    if (ch === "*" || ch === "~" || ch === "[") {
      stickyMd.lastIndex = pos;
      const m = stickyMd.exec(text);
      if (m) {
        flushPlain(pos);
        const key = `in-${idx++}`;
        if (m[2] !== undefined) {
          nodes.push(
            <strong key={key}>
              {depth < 4 ? renderInline(m[2], depth + 1, onPassageClick) : m[2]}
            </strong>,
          );
        } else if (m[3] !== undefined) {
          nodes.push(
            <del key={key}>
              {depth < 4 ? renderInline(m[3], depth + 1, onPassageClick) : m[3]}
            </del>,
          );
        } else if (m[4] !== undefined) {
          nodes.push(
            <em key={key}>
              {depth < 4 ? renderInline(m[4], depth + 1, onPassageClick) : m[4]}
            </em>,
          );
        } else if (m[5] !== undefined && m[6] !== undefined) {
          const href = safeHref(m[6]);
          nodes.push(
            href ? (
              <a
                key={key}
                href={href}
                target="_blank"
                rel="noreferrer"
                className="md-link"
              >
                {depth < 4 ? renderInline(m[5], depth + 1, onPassageClick) : m[5]}
              </a>
            ) : (
              <span key={key} className="md-link">
                {depth < 4 ? renderInline(m[5], depth + 1, onPassageClick) : m[5]}
              </span>
            ),
          );
        } else if (m[7] !== undefined && onPassageClick) {
          const ids = m[7].split(/\s*[,，、]\s*/).filter(Boolean);
          nodes.push(
            <span key={key} className="md-passage-refs">
              {ids.map((pid, pi) => (
                <button
                  key={`${pid}-${pi}`}
                  type="button"
                  className="md-passage-ref"
                  title={`定位原文 ${pid} 段`}
                  onClick={() => onPassageClick(pid)}
                >
                  {pid}
                </button>
              ))}
            </span>,
          );
        } else {
          nodes.push(m[0]);
        }
        pos = stickyMd.lastIndex;
        plainStart = pos;
        continue;
      }
    }

    pos++;
  }
  flushPlain(text.length);
  return nodes;
}

export function MarkdownView({
  content,
  compact = false,
  allowRemoteImages = true,
  onPassageClick,
}: {
  content: string;
  compact?: boolean;
  allowRemoteImages?: boolean;
  onPassageClick?: (passageId: string) => void;
}) {
  const inline = (txt: string) => renderInline(txt, 0, onPassageClick);
  const lines = (content || "").replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  let bKey = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (!trimmed) {
      i++;
      continue;
    }

    if (trimmed.startsWith("```")) {
      const lang = trimmed.slice(3).trim();
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        codeLines.push(lines[i]);
        i++;
      }
      const closed = i < lines.length;
      if (closed) i++;
      const rawCode = codeLines.join("\n");
      blocks.push(
        lang.toLowerCase() === "mermaid" && closed
          ? <MermaidBlock key={`b-${bKey++}`} code={rawCode} />
          : renderCodePre(rawCode, lang, `b-${bKey++}`),
      );
      continue;
    }

    const mathBlk = consumeMathBlock(lines, i);
    if (mathBlk) {
      const html = renderKatexHtml(mathBlk.expr, true);
      blocks.push(
        html ? (
          <div key={`b-${bKey++}`} className="md-math-block" dangerouslySetInnerHTML={{ __html: html }} />
        ) : (
          renderCodePre(mathBlk.expr.trim(), "", `b-${bKey++}`)
        ),
      );
      i = mathBlk.endLine;
      continue;
    }

    const imgMatch = trimmed.match(/^!\[([^\]]*)\]\(([^)]+)\)$/);
    if (imgMatch) {
      const alt = imgMatch[1];
      const src = safeImageSrc(imgMatch[2], allowRemoteImages);
      let caption = "";
      if (i + 1 < lines.length && /^\*[^*]+\*$/.test(lines[i + 1].trim())) {
        caption = lines[i + 1].trim().slice(1, -1);
        i++;
      }
      blocks.push(
        src ? (
          <figure key={`b-${bKey++}`} className="md-figure">
            <img src={src} alt={alt || caption || "配图"} />
            {(caption || alt) && <figcaption>{caption || alt}</figcaption>}
          </figure>
        ) : (
          <p key={`b-${bKey++}`} className="md-p">{alt || "图片"} · {allowRemoteImages ? "图片地址不可用" : "预览未加载此图片"}</p>
        ),
      );
      i++;
      continue;
    }

    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      blocks.push(<hr key={`b-${bKey++}`} className="md-hr" />);
      i++;
      continue;
    }

    const hMatch = trimmed.match(HEADING);
    if (hMatch) {
      const lvl = Math.min(hMatch[1].length, 4);
      const txt = hMatch[2];
      const Tag = (`h${lvl}` as "h1" | "h2" | "h3" | "h4");
      blocks.push(
        <Tag key={`b-${bKey++}`} className={`md-h${lvl}`}>
          {inline(txt)}
        </Tag>,
      );
      i++;
      continue;
    }

    if (trimmed.startsWith(">")) {
      const qLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qLines.push(lines[i].trim().replace(/^>\s?/, ""));
        i++;
      }
      blocks.push(
        <blockquote key={`b-${bKey++}`} className="md-quote">
          {qLines.map((ql, qi) => (
            <p key={qi}>{inline(ql)}</p>
          ))}
        </blockquote>,
      );
      continue;
    }

    const table = readTable(lines, i);
    if (table) {
      const { headers, rows, endLine } = table;
      i = endLine;
      blocks.push(
        <div key={`b-${bKey++}`} className="md-tablewrap">
          <table className="md-table">
            <thead>
              <tr>
                {headers.map((h, hi) => (
                  <th key={hi}>{inline(h)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri}>
                  {headers.map((_, ci) => (
                    <td key={ci}>{inline(r[ci] || "")}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }

    if (/^([-*+]|\d+\.)\s+/.test(trimmed)) {
      const ordered = /^\d+\./.test(trimmed);
      const items: string[] = [];
      while (i < lines.length && /^([-*+]|\d+\.)\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^([-*+]|\d+\.)\s+/, ""));
        i++;
      }
      const ListTag = ordered ? "ol" : "ul";
      blocks.push(
        <ListTag key={`b-${bKey++}`} className="md-list">
          {items.map((it, ii) => (
            <li key={ii}>{inline(it)}</li>
          ))}
        </ListTag>,
      );
      continue;
    }

    const pLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !HEADING.test(lines[i].trim()) &&
      !lines[i].trim().startsWith(">") &&
      !lines[i].trim().startsWith("```") &&
      !consumeMathBlock(lines, i) &&
      !/^(-{3,}|\*{3,}|_{3,})$/.test(lines[i].trim()) &&
      !/^([-*+]|\d+\.)\s+/.test(lines[i].trim()) &&
      !/^!\[[^\]]*\]\([^)]+\)$/.test(lines[i].trim())
    ) {
      pLines.push(lines[i].trim());
      i++;
    }
    blocks.push(
      <p key={`b-${bKey++}`} className="md-p">
        {inline(pLines.join(" "))}
      </p>,
    );
  }

  return <div className={compact ? "md-view compact" : "md-view"}>{blocks}</div>;
}
