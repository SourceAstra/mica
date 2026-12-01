import type { ReactNode } from "react";

const HEADING = /^(#{1,6})\s+(.+)$/;

export interface MarkdownBlock {
  id: string;
  startLine: number;
  endLine: number;
  text: string;
  isImage: boolean;
  imageCaption?: string;
  imagePath?: string;
}

function safeHref(raw: string): string | null {
  const href = raw.trim();
  if (/[\\\u0000-\u001f\u007f]/.test(href)) return null;
  if (/^https?:\/\//i.test(href) || (href.startsWith("/") && !href.startsWith("//"))) return href;
  return null;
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

    if (
      trimmed.includes("|") &&
      i + 1 < lines.length &&
      /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
    ) {
      i += 2;
      while (
        i < lines.length &&
        lines[i].trim().includes("|") &&
        !lines[i].trim().startsWith("```")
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
  const pattern =
    /(`[^`]+`|\*\*(.+?)\*\*|~~(.+?)~~|\*([^*\n]+)\*|\[([^\]]+)\]\(([^)]+)\)|\[(p\d+(?:\s*[,，、]\s*p\d+)*)\])/g;
  let last = 0;
  let idx = 0;
  let m: RegExpExecArray | null;

  while ((m = pattern.exec(text)) !== null) {
    if (m.index > last) nodes.push(text.slice(last, m.index));
    const tok = m[0];
    const key = `in-${idx++}`;
    if (tok.startsWith("`")) {
      nodes.push(
        <code key={key} className="md-code">
          {tok.slice(1, -1)}
        </code>,
      );
    } else if (m[2] !== undefined) {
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
            {m[5]}
          </a>
        ) : (
          <span key={key} className="md-link">
            {m[5]}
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
      nodes.push(tok);
    }
    last = pattern.lastIndex;
  }
  if (last < text.length) nodes.push(text.slice(last));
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
      if (i < lines.length) i++;
      blocks.push(
        <pre key={`b-${bKey++}`} className="md-pre">
          {lang && <div className="md-pre-lang">{lang}</div>}
          <code>{codeLines.join("\n")}</code>
        </pre>,
      );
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

    if (
      trimmed.includes("|") &&
      i + 1 < lines.length &&
      /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
    ) {
      const parseRow = (ln: string) =>
        ln
          .trim()
          .replace(/^\|/, "")
          .replace(/\|$/, "")
          .split("|")
          .map((c) => c.trim());
      const headers = parseRow(trimmed);
      i += 2;
      const rows: string[][] = [];
      while (
        i < lines.length &&
        lines[i].trim().includes("|") &&
        !lines[i].trim().startsWith("```")
      ) {
        rows.push(parseRow(lines[i]));
        i++;
      }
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
