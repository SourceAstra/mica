"""Markdown 转微信公众号兼容内联 HTML、独立技术分享 HTML 与公众号草稿箱直推客户端。"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections import namedtuple
from pathlib import Path
from typing import Any, Callable

import httpx

from mica.knowledge.settings import _build_http_client
from mica.knowledge.workspace import WorkspaceError, _now

WECHAT_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg")

_Layout = namedtuple("_Layout", "label limit size leading gap accent tint heading")
LAYOUTS = {
    "technical": _Layout("技术报告 · 松青", 180, 16, 1.8, 16, "#146451", "#edf6f2", "padding-left:11px;border-left:3px solid;"),
    "reading": _Layout("深度长文 · 靛蓝", 120, 17, 1.95, 20, "#364f7d", "#f1f4fa", "font-family:Songti SC,SimSun,serif;letter-spacing:1px;"),
    "brief": _Layout("商务简报 · 石墨", 150, 15, 1.7, 12, "#384757", "#f1f3f5", "padding-bottom:6px;border-bottom:1px solid #ccd3da;"),
    "": _Layout("沿用原排版", 0, 15.5, 1.85, 15, "#2d6a4f", "#f4f8f5", "padding-left:10px;border-left:4px solid #2d6a4f;"),
}

_WECHAT_ERR_HINTS = {
    40164: "当前服务器出口 IP 不在微信公众号后台 IP 白名单内，请到微信公众平台「开发 -> 基本配置」添加当前出口 IP",
    40013: "微信公众号 AppID 无效，请核对是否与公众平台一致",
    40001: "AppSecret 无效或 access_token 过期",
    40125: "AppSecret 校验失败，请重新核对并保存 AppSecret",
    45009: "今日公众号接口调用已达上限",
    40007: "封面图 thumb_media_id 无效（需永久图片素材 media_id 或通过配图自动上传）",
    45003: "文章标题超出微信公众号长度限制（最多 64 字符）",
    45004: "文章摘要超出微信公众号长度限制（最多 120 字符）",
}


def _inline_fmt(text: str, *, link_color: str = "#2d6a4f", target_blank: bool = False) -> str:
    # 转义标点先编码为字符实体，防止星号和反引号再次参与排版。行内代码按原样转义 HTML。
    def encode(match):
        token = match[0]
        if token.startswith("\\") and len(token) == 2:
            return f"&#{ord(token[1])};"
        return html.escape(token)

    escaped = re.sub(r"\\[!-/:-@\[-`{-~]|`[^`]+`|[^\\`]+|.", encode, text)
    parts = re.split(r"`([^`]+)`", escaped)
    return "".join(
        f'<code style="background:#eef4f0;color:#1e523b;padding:1px 5px;border-radius:4px;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:0.9em;">{part}</code>'
        if i % 2 else _inline_text(part, link_color, target_blank)
        for i, part in enumerate(parts)
    )


def _inline_text(escaped: str, link_color: str, target_blank: bool) -> str:
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", escaped)
    link_attrs = ' target="_blank" rel="noopener noreferrer"' if target_blank else ""
    escaped = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        lambda m: f'<a href="{m.group(2)}"{link_attrs} style="color:{link_color};text-decoration:underline;">{m.group(1)}</a>',
        escaped,
    )
    return escaped


def _table_cells(row: str) -> list[str]:
    cells = re.split(r"(?<!\\)\|", row)
    return [cell.strip() for cell in cells[int(cells[0] == ""):len(cells) - int(cells[-1] == "")]]


def _parse_markdown_blocks(
    markdown_text: str,
    *,
    mode: str = "wechat",
    image_uploader: Callable[[str], str | None] | None = None,
    target_blank: bool = False,
    layout: str = "",
) -> list[str]:
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    style = LAYOUTS[layout]
    link_color = style.accent if mode == "wechat" else "#235c44"
    list_size = style.size if layout else 15

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # 代码块（Mermaid 结构图渲染为清晰可辨识的结构图卡片，其余语言常规高亮代码块）
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            code_html = html.escape("\n".join(code_lines))
            if lang.lower() == "mermaid":
                out.append(
                    '<div style="margin:16px 0;padding:14px 16px;background:#f4f8f5;border:1px solid #cfe0d6;border-left:4px solid #2d6a4f;border-radius:10px;">'
                    '<div style="font-size:11.5px;font-weight:700;color:#2d6a4f;margin-bottom:8px;letter-spacing:0.6px;">MERMAID 系统结构图 / 时序流定义</div>'
                    f'<pre style="margin:0;white-space:pre-wrap;word-break:break-word;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12.5px;line-height:1.55;color:#1b2c24;">{code_html}</pre>'
                    "</div>"
                )
            else:
                lang_tag = (
                    f'<div style="font-size:11px;color:#7a9085;margin-bottom:6px;text-transform:uppercase;">{html.escape(lang)}</div>'
                    if lang
                    else ""
                )
                out.append(
                    f'<pre style="background:#151d19;color:#e9f0ec;padding:14px 16px;border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.55;margin:14px 0;">{lang_tag}<code>{code_html}</code></pre>'
                )
            continue

        # Markdown 表格
        if "|" in stripped and i + 1 < len(lines) and re.match(r"^\s*\|?[\s:-]+\|[\s|:-]*$", lines[i + 1]):
            table_rows: list[list[str]] = []
            headers = _table_cells(stripped)
            i += 2
            while i < len(lines) and "|" in lines[i].strip():
                row_cells = _table_cells(lines[i].strip())
                table_rows.append(row_cells)
                i += 1
            th_html = "".join(
                f'<th style="padding:8px 10px;border:1px solid #d5dfd9;background:{style.tint if layout else "#eff4f0"};text-align:left;font-weight:600;color:{style.accent if layout else "#16231f"};">{_inline_fmt(h, link_color=link_color, target_blank=target_blank)}</th>'
                for h in headers
            )
            body_html = ""
            for r in table_rows:
                tds = "".join(
                    f'<td style="padding:8px 10px;border:1px solid #dfe6e1;color:#2c3b34;">{_inline_fmt(r[idx] if idx < len(r) else "", link_color=link_color, target_blank=target_blank)}</td>'
                    for idx in range(len(headers))
                )
                body_html += f"<tr>{tds}</tr>"
            width = f"min-width:{len(headers) * 92}px;" if layout and len(headers) > 3 else ""
            table = f'<table style="width:100%;{width}border-collapse:collapse;margin:14px 0;font-size:14px;"><thead><tr>{th_html}</tr></thead><tbody>{body_html}</tbody></table>'
            out.append(f'<section style="overflow-x:auto;">{table}</section>' if width else table)
            continue

        # 标题
        hm = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if hm:
            lvl = len(hm.group(1))
            txt = _inline_fmt(hm.group(2).strip(), link_color=link_color, target_blank=target_blank)
            if lvl == 1:
                out.append(f'<h1 style="font-size:22px;font-weight:700;color:#16231f;margin:22px 0 12px;line-height:1.35;">{txt}</h1>')
            elif lvl == 2:
                out.append(
                    f'<h2 style="font-size:{style.size + 3 if layout else 18}px;font-weight:700;color:{style.accent if layout else "#1e523b"};margin:{style.gap + 9}px 0 10px;{style.heading}line-height:1.4;">{txt}</h2>'
                )
            else:
                out.append(f'<h3 style="font-size:16px;font-weight:680;color:#16231f;margin:18px 0 8px;line-height:1.4;">{txt}</h3>')
            i += 1
            continue

        # 引用块
        if stripped.startswith(">"):
            q_lines: list[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                q_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            q_html = "<br/>".join(_inline_fmt(q, link_color=link_color, target_blank=target_blank) for q in q_lines if q)
            out.append(
                f'<blockquote style="margin:14px 0;padding:10px 14px;background:{style.tint};border-left:4px solid {style.accent};border-radius:0 8px 8px 0;color:#3d5047;font-size:14.5px;line-height:1.75;">{q_html}</blockquote>'
            )
            continue

        # 无序列表
        if re.match(r"^[-*+]\s+", stripped):
            items: list[str] = []
            while i < len(lines) and re.match(r"^\s*[-*+]\s+", lines[i]):
                item_txt = re.sub(r"^\s*[-*+]\s+", "", lines[i]).strip()
                items.append(f'<li style="margin:5px 0;line-height:1.75;">{_inline_fmt(item_txt, link_color=link_color, target_blank=target_blank)}</li>')
                i += 1
            out.append(f'<ul style="margin:10px 0 14px;padding-left:20px;color:#223029;font-size:{list_size}px;">{"".join(items)}</ul>')
            continue

        # 有序列表
        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while i < len(lines) and re.match(r"^\s*\d+\.\s+", lines[i]):
                item_txt = re.sub(r"^\s*\d+\.\s+", "", lines[i]).strip()
                items.append(f'<li style="margin:5px 0;line-height:1.75;">{_inline_fmt(item_txt, link_color=link_color, target_blank=target_blank)}</li>')
                i += 1
            out.append(f'<ol style="margin:10px 0 14px;padding-left:20px;color:#223029;font-size:{list_size}px;">{"".join(items)}</ol>')
            continue

        # 分隔线
        if re.match(r"^[-*_]{3,}$", stripped):
            out.append('<hr style="border:0;border-top:1px solid #dfe6e1;margin:20px 0;"/>')
            i += 1
            continue

        # 图片单独成行（公众号模式支持自动转传微信图床，未上传或失败时保留提示占位）
        img_m = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)$", stripped)
        if img_m:
            alt, src = img_m.group(1), img_m.group(2)
            uploaded = image_uploader(src) if (mode == "wechat" and src.startswith("/") and image_uploader) else None
            if uploaded:
                src_out = uploaded
            elif mode == "wechat" and src.startswith("/"):
                out.append(
                    f'<p style="margin:10px 0;padding:10px;border:1px dashed #c0dacb;border-radius:8px;color:#5a6b63;font-size:13px;text-align:center;">[文中插图：{html.escape(alt or src)}，请在公众号编辑器中插入]</p>'
                )
                i += 1
                continue
            elif src.startswith(("/", "http://", "https://")):
                src_out = src
            else:
                out.append(
                    f'<p style="margin:10px 0;color:#5a6b63;font-size:13px;">[已拦截不安全图片链接：{html.escape(alt or src)}]</p>'
                )
                i += 1
                continue
            caption = "font-size:13px;line-height:1.6;text-align:center;margin-top:8px;" if layout else "font-size:12px;margin-top:4px;"
            cap = f'<figcaption style="{caption}color:#5a6b63;">{html.escape(alt)}</figcaption>' if alt else ""
            out.append(
                f'<figure style="margin:14px 0;text-align:center;"><img src="{html.escape(src_out)}" alt="{html.escape(alt)}" style="max-width:100%;border-radius:8px;"/>{cap}</figure>'
            )
            i += 1
            continue

        # 普通段落
        para_lines = [stripped]
        i += 1
        while (
            i < len(lines)
            and lines[i].strip()
            and not re.match(r"^(#{1,4}\s+|```|>|[-*+]\s+|\d+\.\s+|!\[|[-*_]{3,}$)", lines[i].strip())
        ):
            para_lines.append(lines[i].strip())
            i += 1
        para_html = _inline_fmt(" ".join(para_lines), link_color=link_color, target_blank=target_blank)
        out.append(f'<p style="margin:0 0 {style.gap}px;font-size:{style.size}px;line-height:{style.leading};color:#223029;letter-spacing:0.2px;">{para_html}</p>')

    return out


def markdown_to_wechat_html(
    markdown_text: str,
    title: str = "",
    *,
    image_uploader: Callable[[str], str | None] | None = None,
    layout: str = "",
) -> str:
    """生成可直接写入微信公众号草稿箱或粘贴到公众号后台的内联样式 HTML。"""
    blocks = _parse_markdown_blocks(markdown_text, mode="wechat", image_uploader=image_uploader, layout=layout)
    title_block = (
        f'<p style="font-size:13px;color:#5a6b63;margin:0 0 16px;">本文由 Mica 个人 AI 智库辅助深度研读与沉淀</p>'
        if title
        else ""
    )
    return (
        '<section style="max-width:677px;margin:0 auto;padding:6px 4px;overflow-wrap:anywhere;font-family:-apple-system,BlinkMacSystemFont,\'PingFang SC\',\'Helvetica Neue\',sans-serif;">'
        f"{title_block}"
        f'{"".join(blocks)}'
        "</section>"
    )


def wechat_inline_image_digests(
    markdown_text: str, resolve: Callable[[str], Path | None]
) -> dict[str, str | None]:
    digests: dict[str, str | None] = {}

    def collect(src: str) -> None:
        if src in digests:
            return
        path = resolve(src)
        digests[src] = None
        if path is not None and path.suffix.lower() in WECHAT_IMAGE_SUFFIXES:
            try:
                with path.open("rb") as stream:
                    digests[src] = hashlib.file_digest(stream, "sha256").hexdigest()
            except FileNotFoundError:
                pass

    _parse_markdown_blocks(markdown_text, image_uploader=collect)
    return digests


def markdown_to_share_html(markdown_text: str, title: str, subtitle: str = "") -> str:
    """生成零外部依赖、可直接微信/飞书/邮件分享的独立 HTML 技术文档。"""
    blocks = _parse_markdown_blocks(markdown_text, mode="share")
    sub_html = f'<p class="doc-sub">{html.escape(subtitle)}</p>' if subtitle else ""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{html.escape(title)} · Mica 技术分享文档</title>
<style>
  body {{ margin:0; padding:32px 16px; background:#f5f7f6; color:#16231f; font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Segoe UI",sans-serif; }}
  .doc-card {{ max-width:820px; margin:0 auto; background:#ffffff; border:1px solid #dfe6e1; border-radius:16px; padding:36px 40px; box-shadow:0 4px 20px rgba(20,40,30,0.05); }}
  .doc-eyebrow {{ font-size:11.5px; font-weight:700; letter-spacing:1.2px; color:#2d6a4f; text-transform:uppercase; margin-bottom:8px; }}
  .doc-title {{ font-size:26px; font-weight:780; line-height:1.3; margin:0 0 8px; color:#111d18; }}
  .doc-sub {{ font-size:13.5px; color:#5a6b63; margin:0 0 24px; padding-bottom:16px; border-bottom:1px solid #e6ece8; }}
  @media (max-width:640px) {{ .doc-card {{ padding:22px 18px; }} .doc-title {{ font-size:21px; }} }}
  @media print {{ body {{ background:#fff; padding:0; }} .doc-card {{ box-shadow:none; border:0; }} }}
</style>
</head>
<body>
  <article class="doc-card">
    <div class="doc-eyebrow">Mica · Personal AI Think Tank</div>
    <h1 class="doc-title">{html.escape(title)}</h1>
    {sub_html}
    {"".join(blocks)}
  </article>
</body>
</html>"""


class WeChatRequestRejected(WorkspaceError):
    """微信明确拒绝了本次请求。"""

    def __init__(self, message: str, status: int = 502, *, errcode: int = 0) -> None:
        super().__init__(message, status)
        self.errcode = errcode


class WeChatMPClient:
    """微信公众号官方草稿箱 API 防腐层（仅在用户明确授权推送时发起 HTTPS 请求）。"""

    TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/token"
    MATERIAL_URL = "https://api.weixin.qq.com/cgi-bin/material/add_material"
    UPLOAD_IMG_URL = "https://api.weixin.qq.com/cgi-bin/media/uploadimg"
    DRAFT_ADD_URL = "https://api.weixin.qq.com/cgi-bin/draft/add"
    DRAFT_DELETE_URL = "https://api.weixin.qq.com/cgi-bin/draft/delete"

    @classmethod
    def _raise_wx_error(cls, data: dict[str, Any], action: str) -> None:
        try:
            code = int(data.get("errcode") or 0)
        except (ValueError, TypeError) as exc:
            raise WorkspaceError(f"微信{action}返回了无效错误码", 502) from exc
        if code == 0:
            return
        hint = _WECHAT_ERR_HINTS.get(code) or str(data.get("errmsg") or "未知微信接口错误")
        raise WeChatRequestRejected(f"微信公众号{action}失败（{code}）：{hint}", 502, errcode=code)

    @classmethod
    def _request_json(
        cls,
        method: str,
        url: str,
        timeout: float,
        action: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        try:
            with _build_http_client(timeout, target_url=url, allow_proxy=False) as client:
                resp = client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise WorkspaceError(f"连接微信公众平台{action}失败（{type(exc).__name__}）：{str(exc)[:120]}", 502) from exc
        if resp.status_code >= 400:
            raise WorkspaceError(f"微信{action}接口异常（HTTP {resp.status_code}）", 502)
        try:
            data = resp.json()
        except ValueError as exc:
            raise WorkspaceError(f"微信{action}返回格式异常", 502) from exc
        if not isinstance(data, dict):
            raise WorkspaceError(f"微信{action}返回格式异常", 502)
        cls._raise_wx_error(data, action)
        return data

    @classmethod
    def get_access_token(cls, app_id: str, app_secret: str) -> str:
        if not app_id.strip() or not app_secret.strip():
            raise WorkspaceError("请先配置微信公众号 AppID 与 AppSecret", 422)
        data = cls._request_json(
            "GET",
            cls.TOKEN_URL,
            15.0,
            "获取凭证",
            params={
                "grant_type": "client_credential",
                "appid": app_id.strip(),
                "secret": app_secret.strip(),
            },
        )
        token = str(data.get("access_token") or "").strip()
        if not token:
            raise WorkspaceError("微信未返回 access_token", 502)
        return token

    @classmethod
    def _upload_media(
        cls,
        access_token: str,
        url: str,
        image_path: Path,
        field: str,
        action: str,
        *,
        params: dict[str, str] | None = None,
    ) -> str:
        if not image_path.is_file():
            raise WorkspaceError("图片文件不存在", 404)
        mime = "image/png" if image_path.suffix.lower() == ".png" else "image/jpeg"
        with image_path.open("rb") as fh:
            data = cls._request_json(
                "POST",
                url,
                25.0,
                action,
                params={"access_token": access_token, **(params or {})},
                files={"media": (image_path.name, fh, mime)},
            )
        value = str(data.get(field) or "").strip()
        if not value:
            raise WorkspaceError(f"微信未返回 {field}", 502)
        return value

    @classmethod
    def upload_cover_image(cls, access_token: str, image_path: Path) -> str:
        return cls._upload_media(
            access_token, cls.MATERIAL_URL, image_path, "media_id", "上传封面图", params={"type": "image"},
        )

    @classmethod
    def upload_article_image(cls, access_token: str, image_path: Path) -> str:
        return cls._upload_media(access_token, cls.UPLOAD_IMG_URL, image_path, "url", "上传正文图片")

    @classmethod
    def delete_draft(cls, *, app_id: str, app_secret: str, media_id: str) -> dict[str, Any]:
        clean_media_id = (media_id or "").strip()
        if not clean_media_id:
            raise WorkspaceError("缺少微信公众号草稿 media_id", 422)
        token = cls.get_access_token(app_id, app_secret)
        body_bytes = json.dumps({"media_id": clean_media_id}, ensure_ascii=False).encode("utf-8")
        try:
            cls._request_json(
                "POST", cls.DRAFT_DELETE_URL, 15.0, "删除草稿",
                params={"access_token": token}, content=body_bytes,
                headers={"Content-Type": "application/json; charset=utf-8"},
            )
        except WeChatRequestRejected as exc:
            # 40007 表示远端草稿已被手动删除，视为幂等成功并继续清理本地记录。
            if exc.errcode == 40007:
                return {"media_id": clean_media_id, "already_missing": True}
            raise
        return {"media_id": clean_media_id, "already_missing": False}

    @classmethod
    def push_draft(
        cls,
        *,
        app_id: str,
        app_secret: str,
        title: str,
        content_md: str,
        author: str = "",
        digest: str = "",
        thumb_media_id: str = "",
        cover_image_path: Path | None = None,
        image_resolver: Callable[[str], Path | None] | None = None,
        allow_inline_cover: bool = True,
        preserve_text: bool = False,
        require_images: bool = False,
        layout: str = "",
        need_open_comment: int = 1,
        only_fans_can_comment: int = 0,
        before_submit: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        if re.search(r"local_only|本机约束|私有约束", content_md or "", re.IGNORECASE):
            raise WorkspaceError(
                "P01 隐私拦截：正文检测到 local_only / 本机私有约束，禁止推送至外部公众号草稿箱",
                403,
            )
        clean_title = (title or "技术分享").strip()[:64]
        clean_author = (author or "").strip()[:16]
        plain_text = re.sub(r"[#>*`\[\]()\-!]+", " ", content_md or "")
        clean_digest = (digest or re.sub(r"\s+", " ", plain_text)).strip()[:120]

        token = cls.get_access_token(app_id, app_secret)
        chosen_thumb = (thumb_media_id or "").strip()
        if not chosen_thumb and cover_image_path is None and allow_inline_cover and image_resolver is not None:
            for src in re.findall(r"(?m)^!\[[^\]]*\]\(([^)]+)\)$", content_md or ""):
                cand = image_resolver(src)
                if cand is not None and cand.suffix.lower() in WECHAT_IMAGE_SUFFIXES:
                    cover_image_path = cand
                    break
        if not chosen_thumb and cover_image_path is not None:
            chosen_thumb = cls.upload_cover_image(token, cover_image_path)
        if not chosen_thumb:
            raise WorkspaceError(
                "微信公众号草稿箱要求必须提供封面图：请在文稿上传一张 PNG/JPG 配图（并勾选使用首图），或在公众号配置填写默认封面 thumb_media_id",
                422,
            )

        uploaded_cache: dict[Path, str] = {}
        skipped_images: list[str] = []

        def _upload_inline(src: str) -> str | None:
            img_path = image_resolver(src) if image_resolver is not None else None
            if img_path is None or img_path.suffix.lower() not in WECHAT_IMAGE_SUFFIXES:
                label = Path(src.split("?", 1)[0]).name or src
                if label not in skipped_images:
                    skipped_images.append(label)
                return None
            if img_path not in uploaded_cache:
                try:
                    uploaded_cache[img_path] = cls.upload_article_image(token, img_path)
                except WorkspaceError:
                    if preserve_text or require_images:
                        raise
                    if img_path.name not in skipped_images:
                        skipped_images.append(img_path.name)
                    return None
            return uploaded_cache[img_path]

        html_body = markdown_to_wechat_html(content_md, title="" if preserve_text else clean_title,
                                            image_uploader=_upload_inline, layout=layout)
        if (preserve_text or require_images) and skipped_images:
            raise WorkspaceError("正文配图缺失，未提交公众号草稿，请核对配图后恢复", 409)

        payload = {
            "articles": [
                {
                    "title": clean_title,
                    "author": clean_author,
                    "digest": clean_digest,
                    "content": html_body,
                    "content_source_url": "",
                    "thumb_media_id": chosen_thumb,
                    "need_open_comment": 1 if need_open_comment else 0,
                    "only_fans_can_comment": 1 if only_fans_can_comment else 0,
                }
            ]
        }
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if before_submit is not None:
            before_submit()
        data = cls._request_json(
            "POST",
            cls.DRAFT_ADD_URL,
            20.0,
            "推送草稿箱",
            params={"access_token": token},
            content=body_bytes,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        media_id = str(data.get("media_id") or "").strip()
        if not media_id:
            raise WorkspaceError("微信草稿箱未返回有效 media_id", 502)
        return {
            "media_id": media_id,
            "title": clean_title,
            "thumb_media_id": chosen_thumb,
            "preview_html": html_body,
            "skipped_images": skipped_images,
            "pushed_at": _now(),
        }
