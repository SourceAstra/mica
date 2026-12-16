"""Mica Studio 核心编排服务（与 HTTP 解耦，可供 Web / IM / MCP 共用）。"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from mica.config import runtime_config
from mica.core.primitives import WorkspaceError, now_iso
from mica.knowledge import runlog
from mica.knowledge.retrieval_evidence import bound_context, item_context, scoped_context
from mica.knowledge.cancellation import is_cancelled
from mica.knowledge.domain_policy import policy_for, single_policy_domain
from mica.knowledge.notebooklm_cli import require_notebooklm_version, run_notebooklm
from mica.knowledge.ppt_native import generate_native_ppt
from mica.knowledge.ppt_template import (
    apply_ppt_template,
    resolve_skill_template,
    template_fingerprint_token,
)
from mica.knowledge.source_recommendations import parse_model_object
from mica.knowledge.studio import strip_private_sections
from mica.knowledge.studio_ppt import can_preview, find_slide_decks, is_slide_deck
from mica.knowledge.wechat_mp import (
    WECHAT_IMAGE_SUFFIXES,
    WeChatMPClient,
    markdown_to_share_html,
    wechat_inline_image_digests,
)
from mica.knowledge.workspace import KINDS, WorkspaceStore, _json
from mica.platform_compat import file_lock
from mica.skills.spec import VALID_PPT_ENGINES, validate_skill_name

WORKSPACE_API = "/api/v1"
CUSTOM_PPT_SKILL = "custom"


def _entry_bound_domain(ws: Any, entry: dict[str, Any]) -> str:
    with ws.connection() as db:
        return ws._topic_bound_domain(db, entry.get("primary_topic"))

def _strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()
    return cleaned


_REVISE_CARD_MARKER = "<!--mica-revise:"


def _looks_like_echoed_full_doc(body_norm: str, anchor: str, candidate: str) -> bool:
    if len(body_norm) <= max(400, len(anchor) * 2):
        return False
    idx = body_norm.find(anchor)
    before = body_norm[:idx].strip()
    after = body_norm[idx + len(anchor):].strip()
    probes = [p[:80].strip() for p in (before, after) if len(p.strip()) >= 40]
    return any(probe in candidate for probe in probes)


def run_studio_chat(
    app_state: Any,
    *,
    output_id: str,
    message: str,
    model_uid: str,
    mode: str,
    selected_excerpt: str,
    strip_private: bool,
    pinned_refs: list[dict] | None = None,
    allow_local: bool = False,
    active_profile: dict[str, Any] | None = None,
) -> dict:
    ws = app_state.workspace
    studio = app_state.studio
    settings = app_state.settings
    knowledge = app_state.knowledge
    doc = ws.get_output(output_id)
    out = doc["output"]
    body = doc["body"]
    source_is_local = any(_output_has_local_only(ws, doc, body, check_text=True))

    pinned_contexts: list[dict[str, Any]] = []
    pinned_blocks: list[str] = []
    pinned_is_local = False
    policy_domains = [ref.get("domain") for ref in doc.get("bound_references", [])]
    focus_query = f"{message or ''} {selected_excerpt or ''}".strip()

    for ref in (pinned_refs or [])[:6]:
        if not isinstance(ref, dict):
            continue
        r_type = str(ref.get("target_type") or "").strip()
        r_id = str(ref.get("id") or "").strip()
        if not r_id:
            continue
        try:
            if r_type == "knowledge_page":
                detail = knowledge.get(r_id)
                entry = detail["entry"]
                policy_domains.append(_entry_bound_domain(ws, entry))
                if entry.get("visibility") != "public_source":
                    pinned_is_local = True
                if entry.get("evidence_status") == "unavailable" or entry.get("status") == "retracted":
                    raise WorkspaceError("知识页已撤回或证据失效", 409)
                page = scoped_context(ws, f"page:{r_id}", entry["revision_id"], detail["markdown"], focus_query, 2200)
                md_text = page.pop("body_text")
                raw_extra = ""
                if entry.get("source_item_id"):
                    original = bound_context(ws, entry, focus_query, 2000)
                    raw_extra = original.pop("body_text")
                    page["source_context"] = original
                pinned_contexts.append(page)
                pinned_blocks.append(
                    f"#### [智库认知页] {entry['title']}（{entry.get('primary_topic') or '未分类'}）\n"
                    f"适用条件：{entry.get('conditions', '')}\n"
                    f"{md_text}\n"
                    + (f"绑定原文节选：\n{raw_extra}" if raw_extra else "")
                )
            elif r_type == "note":
                with ws.connection() as db:
                    note = db.execute("SELECT * FROM user_notes WHERE id=?", (r_id,)).fetchone()
                    if note is not None:
                        policy_domains.append(ws._topic_bound_domain(db, note["topic"]))
                if note is None:
                    raise WorkspaceError("钉选的笔记已不存在", 404)
                pinned_is_local = True
                pinned_blocks.append(f"#### [精读笔记] {note['title']}\n{note['body'][:3200]}")
            elif r_type == "item":
                idoc = ws.get_item(r_id)
                it = idoc["item"]
                policy_domains.append(_entry_bound_domain(ws, it))
                if it.get("visibility") != "public_source":
                    pinned_is_local = True
                context = item_context(ws, idoc, focus_query, 3200)
                excerpt_txt = context.pop("body_text")
                pinned_contexts.append(context)
                pinned_blocks.append(
                    f"#### [智库参考文档] {it['title']}（主专题：{it.get('primary_topic', '')}）\n{excerpt_txt}"
                )
        except WorkspaceError as exc:
            runlog.log("STUDIO", "pinned", "unavailable", target=r_id, error=str(exc))
            continue

    if active_profile is None:
        profiles = getattr(app_state, "profiles", None)
        active_profile = (profiles.current() if profiles is not None else None) or {}
    profile_data = active_profile.get("profile") or {}
    priv_constraints = (profile_data.get("private_constraints") or "").strip()
    has_local_only = source_is_local or pinned_is_local or (bool(priv_constraints) and not strip_private)

    creator = studio.get_creator_profile()
    figures = ws.list_figures(output_id)
    kind_label = KINDS.get(out.get("kind", ""), ("创作台",))[0]
    domain_prompts = policy_for(settings.get_domain_prompts(), single_policy_domain(policy_domains))
    coauthor_prompt = (domain_prompts.get("prompts") or {}).get("studio_coauthor", "").strip()
    audit_rubric = (domain_prompts.get("prompts") or {}).get("audit_rubric", "").strip()

    sys_parts = [
        coauthor_prompt
        or "你是 Mica 创作台的深度共创编辑助手，兼顾逻辑严谨性、结构节奏与可读性。",
        f"当前产物：{out.get('title', '')}（类型：{kind_label}）",
    ]
    if audit_rubric:
        sys_parts.append(f"本领域核查与证据准绳：{audit_rubric}")
    if creator.get("default_audience") or creator.get("default_tone"):
        sys_parts.append(
            f"创作者偏好：目标受众={creator.get('default_audience') or '未指定'}，基调={creator.get('default_tone') or '未指定'}。"
        )
    if not strip_private and priv_constraints:
        sys_parts.append(f"任务私有约束：{priv_constraints}")
    if figures:
        fig_refs = ", ".join(f"![{f['name']}]({f['path']})" for f in figures[:20])
        sys_parts.append(f"本篇已上传配图清单：{fig_refs}")
    body_norm = body.replace("\r\n", "\n")
    anchor = selected_excerpt.strip()
    can_local_revise = bool(mode == "revise" and anchor)
    if can_local_revise and body_norm.count(anchor) != 1:
        raise WorkspaceError("所选段落已变化或不唯一，请重新锚定后再改稿", 409)

    if mode == "revise":
        if can_local_revise:
            sys_parts.append(
                "【工作模式：AI 局部锚定改稿】用户已锚定正文中的指定段落。请严格依据修改意见，仅输出修订后的这一段 Markdown 内容"
                "（不要重复输出文章其余章节，不要输出解释性前后缀或代码块包裹），保留该段原有事实锚点与已插入配图语法。"
            )
        else:
            sys_parts.append(
                "【工作模式：AI 全文改稿】请根据用户修改意见，直接输出修订后的完整 Markdown 正文（不要输出解释性前后缀或代码块包裹），保留既有事实锚点与已插入配图语法。"
            )
    else:
        sys_parts.append(
            "【工作模式：实时讨论】请针对当前草稿与用户关注点给出具体、可执行的修改建议或段落示例。"
        )
    if pinned_blocks:
        joined_pinned = "\n\n".join(pinned_blocks)[:16000]
        sys_parts.append(
            "=== 本篇钉选的核心智库参考资料（请严格依据这些资料细节进行论述、对比与改稿，禁止编造未提及数字） ===\n"
            + joined_pinned
        )
    draft = body if mode == "revise" and not can_local_revise else body[:12000]
    sys_parts.append(f"--- 当前正文草稿 ---\n{draft}")

    history = ws.list_output_chat(output_id)[-12:]
    prompt_msgs: list[dict[str, str]] = []
    for m in history:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        content = str(m.get("content") or "")
        if _REVISE_CARD_MARKER in content:
            content = content.split(_REVISE_CARD_MARKER, 1)[0].strip() or "已完成该次改稿并同步至最新正文草稿。"
        if not prompt_msgs and role == "assistant":
            continue
        if prompt_msgs and prompt_msgs[-1]["role"] == role:
            prompt_msgs[-1]["content"] += "\n" + content
        else:
            prompt_msgs.append({"role": role, "content": content})
    if can_local_revise:
        prompt_user_content = (
            f"（局部改稿：仅修订以下锚定段落，不要输出文章其余部分）\n"
            f"--- 锚定原段 ---\n{anchor}\n--- 修改要求 ---\n{message}"
        )
        saved_user_content = f"（局部改稿 · 锚定段落：{anchor[:72]}{'…' if len(anchor) > 72 else ''}）\n{message}"
    elif anchor:
        prompt_user_content = f"（针对段落：{anchor}）\n{message}"
        saved_user_content = f"（针对段落：{anchor[:120]}{'…' if len(anchor) > 120 else ''}）\n{message}"
    else:
        prompt_user_content = message
        saved_user_content = message
    prompt_msgs.append({"role": "user", "content": prompt_user_content})

    res = settings.invoke_pool_model(
        app="writing",
        usage_app="studio_chat",
        model_uid=model_uid,
        system="\n\n".join(sys_parts),
        messages=prompt_msgs,
        require_complete=mode == "revise",
        has_local_only=has_local_only,
        allow_local=allow_local,
    )

    updated = None
    revise_meta: dict | None = None
    assistant_content = res["reply"]
    if mode == "revise":
        reply_clean = _strip_code_fence(res["reply"]).strip()
        if reply_clean:
            if can_local_revise:
                if _looks_like_echoed_full_doc(body_norm, anchor, reply_clean):
                    raise WorkspaceError("局部改稿返回了段落以外的内容，未修改正文", 502)
                revised = body_norm.replace(anchor, reply_clean, 1)
                actual_scope = "local"
            else:
                revised = reply_clean
                actual_scope = "full"
            if revised.strip() == body_norm.strip():
                assistant_content = "本次改稿结果与当前正文一致，未生成重复版本。"
            else:
                updated = ws.update_output(
                    output_id,
                    revision_id=out["revision_id"],
                    title=out["title"],
                    body=revised,
                )
                prev_rev = out["revision_id"]
                new_rev = updated["output"]["revision_id"]
                structured = ws.diff_output_revisions_structured(
                    output_id, from_revision_id=prev_rev, to_revision_id=new_rev
                )
                diff_rows = structured.get("rows") or []
                diff_info = structured.get("diff") or {}
                added = sum(1 for r in diff_rows if r.get("op") != "equal" and r.get("ln_b") is not None)
                removed = sum(1 for r in diff_rows if r.get("op") != "equal" and r.get("ln_a") is not None)
                ver_a = (diff_info.get("a") or {}).get("version") or ""
                ver_b = (diff_info.get("b") or {}).get("version") or ""
                revise_meta = {
                    "from_rev": prev_rev,
                    "to_rev": new_rev,
                    "from_ver": ver_a,
                    "to_ver": ver_b,
                    "added": added,
                    "removed": removed,
                    "scope": actual_scope,
                }
                scope_label = "局部锚定改稿" if actual_scope == "local" else "全文改稿"
                assistant_content = (
                    f"已完成 **{scope_label}**：`{ver_a}` → `{ver_b}`（+{added} / -{removed} 行）\n"
                    f"{_REVISE_CARD_MARKER}{_json(revise_meta)}-->"
                )

    user_msg = ws.append_output_chat(output_id, role="user", content=saved_user_content)
    assistant_msg = ws.append_output_chat(
        output_id,
        role="assistant",
        content=assistant_content,
        model=res["model_uid"],
        duration_ms=res["duration_ms"],
    )
    return {
        "user_message": user_msg,
        "assistant_message": assistant_msg,
        "updated": updated,
        "revise_meta": revise_meta,
        "pinned_contexts": pinned_contexts,
        "model_uid": res["model_uid"],
        "duration_ms": res["duration_ms"],
    }


_TARGET_LENGTH_RANGES: dict[str, tuple[int, int]] = {
    "short": (800, 1500),      # 短评 / 快讯
    "medium": (2500, 4000),    # 公众号长文
    "long": (5000, 8000),      # 技术分享 / 深度综述
    "xlong": (10000, 16000),   # 系列专题 / 白皮书
}
# 篇幅封顶不应超过 writing 池的输出上限，否则只是徒增等待

def _skills_registry(app_state: Any, ws: WorkspaceStore):
    registry = getattr(app_state, "skills", None)
    if registry is None:
        from mica.skills import SkillRegistry

        registry = SkillRegistry(ws.root)
    return registry


def _effective_ppt_engine(ppt_cfg: dict[str, Any], engine: str = "") -> str:
    explicit = (engine or "").strip().lower()
    if explicit:
        if explicit not in VALID_PPT_ENGINES:
            raise WorkspaceError(f"不支持的 PPT 生成引擎：{engine!r}", 422)
        return explicit
    cfg_eng = str(ppt_cfg.get("engine") or "").strip().lower()
    return cfg_eng if cfg_eng in VALID_PPT_ENGINES else "notebooklm"


def _effective_ppt_skill_name(ppt_cfg: dict[str, Any], skill_name: str = "") -> str:
    explicit_skill = (skill_name or "").strip()
    if explicit_skill:
        return validate_skill_name(explicit_skill)
    cfg_skill = str(ppt_cfg.get("skill_name") or "").strip()
    if cfg_skill:
        return validate_skill_name(cfg_skill)
    return "default_deck"


def _resolve_ppt_skill_spec(
    state: Any,
    ppt_cfg: dict[str, Any],
    *,
    skill_name: str = "",
    engine: str = "",
) -> tuple[Any, Any]:
    explicit_skill = (skill_name or "").strip()
    eff_skill = _effective_ppt_skill_name(ppt_cfg, explicit_skill)
    eff_engine = _effective_ppt_engine(ppt_cfg, engine)
    reg = _skills_registry(state, state.workspace)
    if eff_skill == CUSTOM_PPT_SKILL:
        # 独立自定义提示词模式支持双引擎，不加载视觉风格 SKILL.md
        return reg, None
    try:
        spec = reg.resolve("ppt", eff_skill)
    except WorkspaceError:
        # 显式指定但不存在的风格必须报错；若仅为已删除的旧配置项则安全回落默认模板
        if explicit_skill:
            raise
        try:
            spec = reg.resolve("ppt", "default_deck")
        except WorkspaceError:
            return reg, None
    allowed = spec.engines or ("notebooklm",)
    if eff_engine not in allowed:
        if explicit_skill or (engine or "").strip():
            raise WorkspaceError(
                f"风格「{spec.title}」仅支持 NotebookLM 引擎，内置原生 PPTX 引擎当前开放第一梯队风格",
                422,
            )
        try:
            return reg, reg.resolve("ppt", "default_deck")
        except WorkspaceError:
            return reg, None
    return reg, spec


def _resolve_ppt_prompt(
    state: Any,
    ppt_cfg: dict[str, Any],
    *,
    skill_name: str = "",
    engine: str = "",
    custom_prompt: str = "",
) -> str:
    eff_skill = _effective_ppt_skill_name(ppt_cfg, skill_name)
    if eff_skill == CUSTOM_PPT_SKILL:
        return (custom_prompt or str(ppt_cfg.get("prompt") or "")).strip()
    _, spec = _resolve_ppt_skill_spec(state, ppt_cfg, skill_name=skill_name, engine=engine)
    return spec.body.strip() if spec is not None else ""


def prepare_synthesis_context(
    app_state: Any,
    *,
    page_ids: list[str],
    item_ids: list[str],
    note_ids: list[str],
    doc_type: str,
    custom_title: str,
    audience: str,
    instructions: str,
    source_id: str | None = None,
    use_primary_as_draft: bool = False,
    primary_ref_id: str = "",
    target_length: str = "",
    skill_name: str = "",
) -> dict:
    ws = app_state.workspace
    knowledge = app_state.knowledge
    settings = app_state.settings

    primary_blocks: list[str] = []
    other_blocks: list[str] = []
    titles: list[str] = []
    primary_title: str = ""
    primary_source_id: str | None = source_id
    has_local_only = False
    cited_pages: list[dict] = []
    policy_domains: list[str | None] = []

    def _is_primary(rid: str) -> bool:
        if primary_ref_id:
            return rid == primary_ref_id
        return not primary_blocks and not other_blocks

    for pid in page_ids:
        try:
            detail = knowledge.get(pid)
        except WorkspaceError:
            continue
        entry = detail["entry"]
        if entry.get("evidence_status") == "unavailable" or entry.get("status") == "retracted":
            raise WorkspaceError("所选知识页已撤回或证据失效，请重新选择写作材料", 409)
        policy_domains.append(_entry_bound_domain(ws, entry))
        is_prim = use_primary_as_draft and _is_primary(pid)
        if is_prim:
            primary_title = entry["title"]
            titles.insert(0, entry["title"])
        else:
            titles.append(entry["title"])
        cited_pages.append(entry)
        if entry.get("visibility") != "public_source":
            has_local_only = True
        if primary_source_id is None and entry.get("source_item_id"):
            primary_source_id = entry["source_item_id"]
        md_limit = 10000 if is_prim else 4500
        raw_limit = 6000 if is_prim else 4000
        tag = "[主文底稿 · 智库资产]" if is_prim else "[智库资产]"
        block = [
            f"### {tag} {entry['title']}（主专题：{entry.get('primary_topic') or '未分类'}）",
            f"- 适用边界：{entry.get('conditions') or '未标注'}",
            detail.get("markdown", "")[:md_limit],
        ]
        if entry.get("source_item_id"):
            try:
                raw_txt = bound_context(ws, entry, "", raw_limit)["body_text"].strip()
                if raw_txt:
                    block.append(f"#### 原始文本技术细节节选\n{raw_txt[:raw_limit]}")
            except WorkspaceError:
                pass
        (primary_blocks if is_prim else other_blocks).append("\n".join(block))

    seen_items = set(item_ids)
    all_item_ids = list(item_ids)
    if source_id and source_id not in seen_items:
        all_item_ids.append(source_id)

    for iid in all_item_ids:
        try:
            doc = ws.get_item(iid)
        except WorkspaceError:
            continue
        item = doc["item"]
        if ws._inert(item):
            raise WorkspaceError("所选资料已撤回授权，请重新选择写作材料", 409)
        policy_domains.append(_entry_bound_domain(ws, item))
        is_prim = use_primary_as_draft and _is_primary(iid)
        if is_prim:
            primary_title = item["title"]
            titles.insert(0, item["title"])
        else:
            titles.append(item["title"])
        if item.get("visibility") != "public_source":
            has_local_only = True
        if primary_source_id is None:
            primary_source_id = item["id"]
        text_part = (doc.get("text") or item.get("summary") or item.get("excerpt") or "").strip()
        char_limit = 12000 if is_prim else 5500
        tag = "[主文底稿 · 原始资料]" if is_prim else "[原始资料]"
        (primary_blocks if is_prim else other_blocks).append(
            f"### {tag} {item['title']}（主专题：{item.get('primary_topic', '')}）\n{text_part[:char_limit]}"
        )

    if note_ids:
        with ws.connection() as db:
            for nid in note_ids:
                row = db.execute("SELECT * FROM user_notes WHERE id=?", (nid,)).fetchone()
                if row:
                    policy_domains.append(ws._topic_bound_domain(db, row["topic"]))
                    has_local_only = True
                    is_prim = use_primary_as_draft and _is_primary(nid)
                    if is_prim:
                        primary_title = row["title"]
                        titles.insert(0, row["title"])
                    else:
                        titles.append(row["title"])
                    note_limit = 10000 if is_prim else 3000
                    tag = "[主文底稿 · 精读笔记]" if is_prim else "[精读笔记]"
                    (primary_blocks if is_prim else other_blocks).append(
                        f"### {tag} {row['title']}\n{str(row['body'])[:note_limit]}"
                    )

    dp_val = policy_for(settings.get_domain_prompts(), single_policy_domain(policy_domains))
    policy_docs = {item["id"]: item for item in (dp_val.get("policy") or {}).get("doc_types", [])}
    registry = _skills_registry(app_state, ws)
    try:
        skill_id = validate_skill_name(doc_type)
    except WorkspaceError:
        skill_id = ""
    doc_skill = registry.get_skill("studio", skill_id) if skill_id else None
    if doc_skill is not None:
        kind = doc_skill.output_kind or "research_memo"
        type_label = doc_skill.title
        type_prompt = doc_skill.body
    else:
        kind = "research_memo"
        type_label = doc_type
        type_prompt = "请基于所选资料严谨融合撰写完整专业文档，所有关键数据须可溯源。"
    spec = policy_docs.get(doc_type) or {}
    type_label = spec.get("label") or type_label
    if spec.get("rubric"):
        type_prompt = f"{type_prompt}\n附加评审侧重点：{spec['rubric']}"

    writing_cfg = (app_state.settings.get_model_pool().get("app_configs") or {}).get("writing") or {}
    corpus_cap = max(4000, int(writing_cfg.get("max_item_chars") or 40000))
    corpus_blocks = [*primary_blocks, *other_blocks]
    joined_corpus = "\n\n---\n\n".join(corpus_blocks)[:corpus_cap]
    if custom_title:
        draft_title = custom_title
    elif len(titles) == 1:
        draft_title = f"{titles[0][:40]} · {type_label}"
    elif len(titles) > 1:
        draft_title = f"{titles[0][:24]} 等 {len(titles)} 篇融合{type_label}"
    else:
        draft_title = type_label

    coauthor_rubric = str((dp_val.get("prompts") or {}).get("studio_coauthor") or "").strip()
    skill_spec = None
    if (skill_name or "").strip():
        skill_spec = registry.resolve("studio", skill_name.strip())
    elif doc_skill is not None:
        skill_spec = doc_skill
    skill_instr = (
        f"【声明式技能规范 · {skill_spec.title}】\n{skill_spec.body}\n"
        if skill_spec is not None and skill_spec is not doc_skill
        else ""
    )
    base_draft_instr = (
        f"【写作策略：以主文《{primary_title or (titles[0] if titles else draft_title)}》为底稿】"
        "请以标有「主文底稿」的文章结构、核心主线与关键内容为底稿基础进行改写、打磨与扩写，保留其有价值的实证与细节，"
        "并将其余「参考材料」中的补充论据、参数对比与边界条件自然融入正文。\n"
        if use_primary_as_draft and primary_blocks
        else ""
    )
    # 目标篇幅：写进系统提示让模型在构思阶段就把字数纳入考量，同时返回 token 上限用于硬封顶。
    length_range = _TARGET_LENGTH_RANGES.get(target_length)
    length_instr = (
        f"【篇幅要求】正文（含标题与小标题，不含代码块）请控制在约 {length_range[0]}–{length_range[1]} 字，"
        "按此预算规划章节深度与论据数量，不要为凑字数注水，也不要明显超出上限。\n"
        if length_range
        else ""
    )
    sys_prompt = (
        f"你是跨学科资深专业主编与领域专家。\n"
        f"任务类型：{type_label}\n"
        f"目标受众：{audience}\n"
        f"{type_prompt}\n"
        + skill_instr
        + base_draft_instr
        + length_instr
        + (f"工作区写作风格口径：{coauthor_rubric}\n" if coauthor_rubric else "")
        + (f"用户补充写作要求：{instructions}\n" if instructions else "")
        + "约束：\n"
        "1. 严格以所给资料为事实依据（若未附参考资料则聚焦主题框架与工程原理推演），严禁编造文献、样本/实验指标或不存在的结论；\n"
        "2. 直接输出完整的 Markdown 正文（首行为 `# 标题`），无需额外客套前后缀；\n"
        "3. 关键专业术语保留原词并用准确中文讲清机制与边界。"
    )
    user_content = (
        f"拟定主题：{draft_title}\n\n以下是精选的参考资料与笔记：\n\n{joined_corpus}"
        if joined_corpus
        else f"拟定主题：{draft_title}\n\n当前为空白选题开写，请围绕主题与写作说明输出逻辑严谨、结构完整的专业初稿。"
    )
    return {
        "kind": kind,
        "type_label": type_label,
        "draft_title": draft_title,
        "joined_corpus": joined_corpus,
        "sys_prompt": sys_prompt,
        "user_content": user_content,
        "primary_source_id": primary_source_id,
        "has_local_only": has_local_only,
        "cited_pages": cited_pages,
        "skill": skill_spec.to_meta_dict() if skill_spec is not None else None,
        "max_output_tokens": (
            # 中英文混排约 1 字 ≈ 0.75 token，上限再留 25% 余量给 Markdown 标记
            min(int(runtime_config.get("writing", "max_writing_tokens")), int(length_range[1] * 0.75 * 1.25) + 256)
            if length_range
            else 0
        ),
    }


def _output_has_local_only(
    ws: WorkspaceStore,
    doc: dict[str, Any],
    content_md: str,
    *,
    check_text: bool = False,
) -> tuple[bool, bool]:
    out = doc["output"]
    has_local = any(
        isinstance(ref, dict) and ref.get("visibility") == "local_only"
        for ref in (doc.get("bound_references") or [])
    )
    if not has_local and out.get("source_id"):
        try:
            has_local = ws.get_item(out["source_id"])["item"].get("visibility") == "local_only"
        except WorkspaceError as exc:
            if exc.status == 403:
                raise
    has_text = bool(
        check_text
        and re.search(
            r"(?:^|\n)## (?:任务背景[^\n]*|[^\n]*local_only[^\n]*)|local_only|本机约束|私有约束",
            content_md or "",
            re.IGNORECASE,
        )
    )
    return has_local, has_text


def _assert_external_privacy(
    ws: WorkspaceStore,
    doc: dict[str, Any],
    content_md: str,
    *,
    allow_local: bool,
    forbid_local: bool = False,
    target_label: str,
    check_text: bool = False,
) -> None:
    """统一校验绑定资料（主 source_id 与 bound_references）及正文中的 local_only 隐私边界。"""
    has_local, has_text = _output_has_local_only(ws, doc, content_md, check_text=check_text)
    if not has_local and not has_text:
        return
    if forbid_local:
        raise WorkspaceError(f"P01 绝对禁止：系统已开启「绝对禁止外发本地私有资料」，禁止发送至{target_label}。", 403)
    if not allow_local:
        detail = "绑定了 local_only 本地私有资料" if has_local else "正文含有 local_only / 本机私有约束"
        hint = "（可单次确认外发，或开启全局绝对禁止）" if target_label == "NotebookLM" else ""
        raise WorkspaceError(f"P01 隐私拦截：文稿{detail}，默认禁止发送至{target_label}{hint}。", 403)


def _ppt_deck_version(deck: Path) -> str:
    stat = deck.stat()
    return f"{stat.st_size}-{stat.st_mtime_ns}"


def _ppt_file_info(output_id: str, deck: Path) -> dict:
    base = f"{WORKSPACE_API}/outputs/{output_id}"
    name = quote(deck.name, safe="")
    version = _ppt_deck_version(deck)
    return {
        "name": deck.name,
        "format": deck.suffix[1:].lower(),
        "download_url": f"{base}/figures/{name}?v={version}",
        "preview_url": f"{base}/ppt/preview?name={name}&v={version}" if can_preview(deck) else None,
    }


def _ppt_fingerprint(
    state: Any,
    doc: dict[str, Any],
    ppt_cfg: dict[str, Any],
    content: str | None = None,
    *,
    skill_name: str = "",
    engine: str = "",
    custom_prompt: str = "",
) -> tuple[str, str]:
    from mica.knowledge.output_language import read_value as read_output_language

    with state.workspace.connection() as db:
        lang = read_output_language(db)["language"]
    nb_lang = {"zh-CN": "zh_Hans", "zh-TW": "zh_Hant", "en": "en", "ja": "ja", "ko": "ko", "fr": "fr", "de": "de", "es": "es"}.get(lang, "")
    body_text = (doc.get("body") or "") if content is None else content
    eff_engine = _effective_ppt_engine(ppt_cfg, engine)
    eff_skill = _effective_ppt_skill_name(ppt_cfg, skill_name)
    reg, spec = _resolve_ppt_skill_spec(state, ppt_cfg, skill_name=skill_name, engine=engine)
    tpl = resolve_skill_template(reg, spec)
    tpl_token = template_fingerprint_token(tpl[0], tpl[1]) if tpl is not None else ""
    resolved_skill = CUSTOM_PPT_SKILL if eff_skill == CUSTOM_PPT_SKILL else (spec.name if spec is not None else eff_skill)
    payload_obj: dict[str, Any] = {
        "rev": doc["output"].get("revision_id", ""),
        "body": hashlib.sha256(body_text.strip().encode("utf-8")).hexdigest(),
        "format": ppt_cfg.get("format", "pptx"),
        "style": ppt_cfg.get("style", "detailed"),
        "skill_name": resolved_skill,
        "prompt": _resolve_ppt_prompt(state, ppt_cfg, skill_name=skill_name, engine=engine, custom_prompt=custom_prompt),
        "lang": nb_lang,
    }
    if eff_engine == "native":
        payload_obj["engine"] = "native"
    if tpl_token:
        payload_obj["template"] = tpl_token
    payload = _json(payload_obj)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16], nb_lang


def _read_ppt_manifest(decks: list[Path]) -> dict[str, Any] | None:
    if not decks:
        return None
    try:
        manifest = json.loads((decks[0].parent / ".ppt-manifest.json").read_text(encoding="utf-8"))
        return manifest if isinstance(manifest, dict) else None
    except (OSError, ValueError):
        return None


def _matching_ppt_deck(decks: list[Path], fingerprint: str) -> Path | None:
    manifest = _read_ppt_manifest(decks)
    if not manifest or manifest.get("fingerprint") != fingerprint:
        return None
    return next(
        (deck for deck in decks if deck.name == manifest.get("deck") and _ppt_deck_version(deck) == manifest.get("version")),
        None,
    )


def _safe_ppt_filename(title: str, fmt: str) -> str:
    safe_title = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", title)[:40].strip("_") or "slides"
    if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", safe_title, re.IGNORECASE):
        safe_title = f"deck_{safe_title}"
    return f"{safe_title}.{fmt}"


def generate_ppt_for_output(
    state: Any,
    output_id: str,
    *,
    force: bool = False,
    allow_local: bool = False,
    revision_id: str = "",
    skill_name: str = "",
    engine: str = "",
    prompt: str = "",
) -> dict:
    """按需经 NotebookLM 或内置大模型原生引擎把定稿正文生成演讲 PPT；不改写正文。"""
    if allow_local and not revision_id:
        raise WorkspaceError("确认发送本地私有资料时必须指定文稿修订", 422)
    requested_skill = validate_skill_name(skill_name.strip()) if skill_name.strip() else ""
    requested_engine = _effective_ppt_engine({}, engine) if engine.strip() else ""
    requested_prompt = (prompt or "").strip()[:4000]

    def _generate(cfg: dict, doc: dict) -> Path:
        import subprocess
        import tempfile

        ppt_cfg = cfg["ppt"]
        if not ppt_cfg["enabled"]:
            raise WorkspaceError("演讲 PPT 未启用：请在设置 → 创作台开启", 409)
        title = doc["output"].get("title") or "未命名文稿"
        body = state.studio.finalized_content(output_id, doc).strip()
        if not body:
            raise WorkspaceError("文稿正文为空，无法生成演讲 PPT", 409)

        fmt = ppt_cfg.get("format", "pptx")
        style = ppt_cfg.get("style", "detailed")
        default_engine = _effective_ppt_engine(ppt_cfg)
        eff_engine = _effective_ppt_engine(ppt_cfg, requested_engine)
        default_skill = _effective_ppt_skill_name(ppt_cfg)
        reg, spec = _resolve_ppt_skill_spec(state, ppt_cfg, skill_name=requested_skill, engine=requested_engine)
        eff_skill = (
            CUSTOM_PPT_SKILL
            if _effective_ppt_skill_name(ppt_cfg, requested_skill) == CUSTOM_PPT_SKILL
            else (spec.name if spec is not None else _effective_ppt_skill_name(ppt_cfg, requested_skill))
        )
        fp, nb_lang = _ppt_fingerprint(
            state,
            doc,
            ppt_cfg,
            content=body,
            skill_name=requested_skill,
            engine=requested_engine,
            custom_prompt=requested_prompt,
        )
        out_dir = state.workspace._figure_dir(output_id)
        out_path = out_dir / _safe_ppt_filename(title, fmt)

        if eff_engine == "native":
            has_local_ref, has_local_text = _output_has_local_only(state.workspace, doc, body, check_text=True)
            tpl = resolve_skill_template(reg, spec)
            tpl_path, tpl_opts = tpl if tpl is not None else (None, {})
            extra_prompt = (
                (requested_prompt or str(ppt_cfg.get("prompt") or "")).strip()
                if eff_skill == CUSTOM_PPT_SKILL
                else ""
            )
            with tempfile.TemporaryDirectory(prefix=".ppt-", dir=out_dir) as tmp:
                pending = Path(tmp) / out_path.name
                generate_native_ppt(
                    state=state,
                    body=body,
                    title=title,
                    output_path=pending,
                    fmt=fmt,
                    style=style,
                    skill_spec=spec,
                    extra_prompt=extra_prompt,
                    template_path=tpl_path,
                    template_options=tpl_opts,
                    has_local_only=has_local_ref or has_local_text,
                    allow_local=allow_local,
                )
                manifest = Path(tmp) / ".ppt-manifest.json"
                manifest_data: dict[str, Any] = {
                    "fingerprint": fp,
                    "deck": out_path.name,
                    "version": _ppt_deck_version(pending),
                    "engine": "native",
                    "custom_engine": bool(requested_engine and requested_engine != default_engine),
                    "skill_name": eff_skill,
                    "custom_skill": bool(requested_skill and requested_skill != default_skill),
                }
                if eff_skill == CUSTOM_PPT_SKILL and requested_prompt:
                    manifest_data["custom_prompt"] = requested_prompt
                manifest.write_text(_json(manifest_data), encoding="utf-8")
                with state.workspace.connection(write=True) as db:
                    state.workspace._output(db, output_id)
                    pending.replace(out_path)
                    manifest.replace(out_dir / manifest.name)
            runlog.log("STUDIO", "PPT", "ok", engine="native", title=title[:40], fmt=fmt, skill=eff_skill)
            return out_path

        if cfg.get("ppt_cli_error"):
            raise WorkspaceError(cfg["ppt_cli_error"], 422)
        cli = cfg.get("ppt_cli_path") or ""
        if not cli:
            raise WorkspaceError(
                "NotebookLM 尚未接入。请到「设置 → 创作台 → 演讲 PPT」按三步向导完成安装与 Google 登录。", 422
            )
        require_notebooklm_version(cli)
        forbid_local = state.settings.is_local_external_forbidden()
        _assert_external_privacy(
            state.workspace,
            doc,
            body,
            allow_local=allow_local,
            forbid_local=forbid_local,
            target_label="NotebookLM",
            check_text=True,
        )
        ppt_prompt = _resolve_ppt_prompt(
            state,
            ppt_cfg,
            skill_name=requested_skill,
            engine=requested_engine,
            custom_prompt=requested_prompt,
        )

        def run_cli(args: list[str], timeout: int) -> str:
            try:
                proc = run_notebooklm(cli, args, timeout=timeout, cancelled=is_cancelled)
            except subprocess.TimeoutExpired as exc:
                raise WorkspaceError("NotebookLM 命令执行超时，请稍后重试", 504) from exc
            except OSError as exc:
                raise WorkspaceError("NotebookLM 命令无法启动，请检查 CLI 路径", 502) from exc
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()[:300]
                raise WorkspaceError(f"NotebookLM 命令失败：{detail or proc.returncode}", 502)
            return proc.stdout

        with tempfile.TemporaryDirectory(prefix=".ppt-", dir=out_dir) as tmp:
            src = Path(tmp) / "draft.md"
            src.write_text(f"# {title}\n\n{body}", encoding="utf-8")
            nb_out = run_cli(["create", title[:80], "--json"], 120)
            try:
                nb_payload = json.loads(nb_out)
                notebook_id = (
                    (nb_payload.get("notebook") or {}).get("id")
                    or nb_payload.get("id")
                    or nb_payload.get("notebook_id")
                    or ""
                )
            except ValueError:
                notebook_id = ""
            if not notebook_id:
                for token in re.findall(r"[a-f0-9-]{16,}", nb_out or ""):
                    notebook_id = token
                    break
            if not notebook_id:
                raise WorkspaceError("无法解析 NotebookLM 返回的笔记本 ID", 502)
            try:
                src_out = run_cli(
                    ["source", "add", str(src), "-n", notebook_id, "--type", "file", "--title", title[:80], "--json"],
                    180,
                )
                try:
                    src_payload = json.loads(src_out)
                    source_id = (
                        (src_payload.get("source") or {}).get("id")
                        or src_payload.get("source_id")
                        or src_payload.get("id")
                        or ""
                    )
                except ValueError:
                    source_id = ""
                if source_id:
                    run_cli(["source", "wait", source_id, "-n", notebook_id, "--timeout", "120"], 150)

                gen_args = ["generate", "slide-deck"]
                if ppt_prompt:
                    prompt_file = Path(tmp) / "slide_prompt.txt"
                    prompt_file.write_text(ppt_prompt, encoding="utf-8")
                    gen_args += ["--prompt-file", str(prompt_file)]
                gen_args += ["--format", style, "--wait", "--timeout", "600", "-n", notebook_id]
                if nb_lang:
                    gen_args += ["--language", nb_lang]
                run_cli(gen_args, 900)
                pending = Path(tmp) / out_path.name
                run_cli(
                    ["download", "slide-deck", str(pending), "--format", fmt, "-n", notebook_id],
                    300,
                )
                if not is_slide_deck(pending):
                    raise WorkspaceError("NotebookLM 未返回有效的演示文稿", 502)
                tpl = resolve_skill_template(reg, spec)
                if tpl is not None:
                    tpl_path, tpl_opts = tpl
                    branded = Path(tmp) / f"branded_{out_path.name}"
                    apply_ppt_template(
                        raw_path=pending,
                        output_path=branded,
                        template_path=tpl_path,
                        options=tpl_opts,
                        title=title,
                        subtitle=datetime.now().strftime("%Y.%m.%d"),
                        target_format=fmt,
                    )
                    if not is_slide_deck(branded):
                        raise WorkspaceError("应用企业母版后生成的演示文稿无效", 502)
                    pending = branded
                    runlog.log("STUDIO", "PPT", "template_applied", skill=eff_skill, template=tpl_path.name)
                manifest = Path(tmp) / ".ppt-manifest.json"
                manifest_data = {
                    "fingerprint": fp,
                    "deck": out_path.name,
                    "version": _ppt_deck_version(pending),
                    "engine": "notebooklm",
                    "custom_engine": bool(requested_engine and requested_engine != default_engine),
                    "skill_name": eff_skill,
                    "custom_skill": bool(requested_skill and requested_skill != default_skill),
                }
                if eff_skill == CUSTOM_PPT_SKILL and requested_prompt:
                    manifest_data["custom_prompt"] = requested_prompt
                manifest.write_text(_json(manifest_data), encoding="utf-8")
                with state.workspace.connection(write=True) as db:
                    state.workspace._output(db, output_id)
                    pending.replace(out_path)
                    manifest.replace(out_dir / manifest.name)
                runlog.log("STUDIO", "PPT", "ok", engine="notebooklm", title=title[:40], fmt=fmt, skill=eff_skill, notebook=notebook_id[:12])
                return out_path
            finally:
                if ppt_cfg.get("auto_delete_notebook"):
                    try:
                        proc = run_notebooklm(cli, ["delete", "-n", notebook_id, "--yes"], timeout=45, cancelled=None)
                        if proc.returncode != 0:
                            runlog.log("STUDIO", "PPT", "cleanup_fail", notebook=notebook_id[:12], code=proc.returncode)
                    except (OSError, subprocess.SubprocessError):
                        runlog.log("STUDIO", "PPT", "cleanup_fail", notebook=notebook_id[:12])

    def _result(
        decks: list[Path],
        *,
        reused: bool,
        stale: bool = False,
        active_skill: str,
        default_skill: str,
        active_engine: str,
        default_engine: str,
    ) -> dict:
        files = [_ppt_file_info(output_id, deck) for deck in decks]
        message = "已打开已有演示文稿" if reused else f"演讲 PPT 已生成：{decks[0].name}"
        return {
            "ok": True,
            "path": str(decks[0]),
            "format": files[0]["format"],
            "download_url": files[0]["download_url"],
            "decks": files,
            "reused": reused,
            "stale": stale,
            "skill_name": active_skill,
            "default_skill_name": default_skill,
            "engine": active_engine,
            "default_engine": default_engine,
            "message": f"{message}。当前正文或配置已更新。" if stale else message,
        }

    def _run() -> dict:
        state.workspace._figure_dir(output_id, create=False)
        try:
            with file_lock(state.workspace.root / ".ppt-locks" / f"{output_id}.lock", blocking=False):
                cfg = state.settings.get_studio_channels()
                doc = state.workspace.get_output(output_id)
                if revision_id and doc["output"]["revision_id"] != revision_id:
                    raise WorkspaceError("文稿修订已更新，请刷新后重新确认生成", 409)
                default_engine = _effective_ppt_engine(cfg["ppt"])
                active_engine = requested_engine or default_engine
                _, eff_spec = _resolve_ppt_skill_spec(state, cfg["ppt"], skill_name=requested_skill, engine=requested_engine)
                default_skill = eff_spec.name if (not requested_skill and eff_spec is not None) else _effective_ppt_skill_name(cfg["ppt"])
                active_skill = requested_skill or default_skill
                existing = find_slide_decks(state.workspace, output_id)
                cur_fp, _ = _ppt_fingerprint(
                    state,
                    doc,
                    cfg["ppt"],
                    skill_name=requested_skill,
                    engine=requested_engine,
                    custom_prompt=requested_prompt,
                )
                matching = _matching_ppt_deck(existing, cur_fp)
                if not force and matching is not None:
                    return _result(
                        [matching, *[deck for deck in existing if deck != matching]],
                        reused=True,
                        active_skill=active_skill,
                        default_skill=default_skill,
                        active_engine=active_engine,
                        default_engine=default_engine,
                    )
                generated = _generate(cfg, doc)
                latest_cfg = state.settings.get_studio_channels()["ppt"]
                latest_doc = state.workspace.get_output(output_id)
                latest_default_engine = _effective_ppt_engine(latest_cfg)
                latest_active_engine = requested_engine or latest_default_engine
                _, latest_spec = _resolve_ppt_skill_spec(state, latest_cfg, skill_name=requested_skill, engine=requested_engine)
                latest_default = latest_spec.name if (not requested_skill and latest_spec is not None) else _effective_ppt_skill_name(latest_cfg)
                latest_active = requested_skill or latest_default
                latest_fp, _ = _ppt_fingerprint(
                    state,
                    latest_doc,
                    latest_cfg,
                    skill_name=requested_skill,
                    engine=requested_engine,
                    custom_prompt=requested_prompt,
                )
                decks = find_slide_decks(state.workspace, output_id)
                if generated not in decks:
                    raise WorkspaceError("新生成的演示文稿已无法读取，请重新生成", 409)
                return _result(
                    [generated, *[deck for deck in decks if deck != generated]],
                    reused=False,
                    stale=_matching_ppt_deck(decks, latest_fp) != generated,
                    active_skill=latest_active,
                    default_skill=latest_default,
                    active_engine=latest_active_engine,
                    default_engine=latest_default_engine,
                )
        except BlockingIOError as exc:
            existing = find_slide_decks(state.workspace, output_id)
            if existing and not force:
                ppt_cfg = state.settings.get_studio_channels()["ppt"]
                default_engine = _effective_ppt_engine(ppt_cfg)
                active_engine = requested_engine or default_engine
                _, eff_spec = _resolve_ppt_skill_spec(state, ppt_cfg, skill_name=requested_skill, engine=requested_engine)
                default_skill = eff_spec.name if (not requested_skill and eff_spec is not None) else _effective_ppt_skill_name(ppt_cfg)
                active_skill = requested_skill or default_skill
                fp, _ = _ppt_fingerprint(
                    state,
                    state.workspace.get_output(output_id),
                    ppt_cfg,
                    skill_name=requested_skill,
                    engine=requested_engine,
                    custom_prompt=requested_prompt,
                )
                matching = _matching_ppt_deck(existing, fp)
                if matching is not None:
                    return _result(
                        [matching, *[deck for deck in existing if deck != matching]],
                        reused=True,
                        active_skill=active_skill,
                        default_skill=default_skill,
                        active_engine=active_engine,
                        default_engine=default_engine,
                    )
                return _result(
                    existing,
                    reused=True,
                    stale=True,
                    active_skill=active_skill,
                    default_skill=default_skill,
                    active_engine=active_engine,
                    default_engine=default_engine,
                )
            raise WorkspaceError("此文稿的演讲 PPT 正在生成，请稍后查看", 409) from exc

    return _run()


def _body_str(body: dict[str, Any], key: str) -> str:
    val = body.get(key)
    return val if isinstance(val, str) else ""


def diagnose_output_visuals(
    app_state: Any,
    output_id: str,
    *,
    model_uid: str = "",
    allow_local: bool = False,
) -> dict[str, Any]:
    """AI 视觉结构诊断（与 HTTP 解耦，可供 Web / IM / MCP 共用）。"""
    ws = app_state.workspace
    settings = app_state.settings
    doc = ws.get_output(output_id)
    output = doc["output"]
    text = (doc.get("text") or doc.get("body") or "").strip()
    if not text:
        raise WorkspaceError("文稿正文为空，无法诊断配图节点", 422)
    pool = settings.get_model_pool()
    enabled = {
        m["uid"]: m
        for m in pool.get("models", [])
        if m.get("enabled") and (m.get("api_key_configured") or m.get("protocol") == "ollama")
    }
    if not enabled:
        raise WorkspaceError("请先在设置中配置并启用至少一个对话模型后再使用 AI 视觉结构诊断", 409)

    has_local_only = output.get("visibility") == "local_only" or ("local_only" in text.lower())
    dp_val = policy_for(settings.get_domain_prompts(), doc.get("policy_domain"))
    vis_rubric = str((dp_val.get("prompts") or {}).get("visual_director") or "").strip()
    reply = settings.invoke_pool_model(
        app="writing",
        usage_app="visual",
        model_uid=model_uid if model_uid in enabled else "",
        strict_model=False,
        validate_reply=lambda raw: parse_model_object(raw, suggestions=list),
        has_local_only=has_local_only,
        allow_local=allow_local,
        system=(
            "你是 Mica 创作台的独立视觉结构导演（适用于医学、科研、工程、金融等专业文稿）。\n"
            "从读者认知卡点出发，通读下文并诊断 2 至 4 个最需要可视化降维解释的章节节点（如机理通路、诊疗/决策流、系统架构、时序交互或方案对比）。\n"
            + (f"领域视觉指引：{vis_rubric}\n" if vis_rubric else "")
            + "严格约束：\n"
            "1. 只使用支持的 Mermaid 图表类型：flowchart TD / flowchart LR / sequenceDiagram / stateDiagram-v2 / classDiagram / erDiagram；\n"
            "2. 为避免语法错误，节点标签中包含括号、空格或特殊符号时务必用双引号包裹，如 A[\"核心输入 (条件边界)\"]，严禁使用 HTML 标签（<br/>等）；\n"
            "3. 严禁输出任何 [配图占位] 文本，不编造文中不存在的量化数值。\n"
            "必须只输出严格 JSON 对象：{\"suggestions\": [{\"title\": \"图题\", \"target_section\": \"建议插入位置或章节标题\", "
            "\"rationale\": \"读者卡点与配图价值(1句)\", \"diagram_type\": \"flowchart\", \"mermaid_code\": \"flowchart TD\\n...\"}]}"
        ),
        messages=[
            {
                "role": "user",
                "content": f"文稿标题：{output['title']}\n\n正文内容：\n{text[:18000]}",
            }
        ],
    )
    parsed = reply.get("validated") or parse_model_object(reply["reply"], suggestions=list)
    raw_list = parsed.get("suggestions") if isinstance(parsed, dict) else []
    suggestions = []
    for item in (raw_list if isinstance(raw_list, list) else [])[:4]:
        if not isinstance(item, dict):
            continue
        code = str(item.get("mermaid_code") or "").strip()
        code = _strip_code_fence(code)
        code = re.sub(r"<br\s*/?>", " ", code, flags=re.I)
        if not code:
            continue
        suggestions.append(
            {
                "title": str(item.get("title") or "系统结构图")[:120],
                "target_section": str(item.get("target_section") or "核心章节")[:120],
                "rationale": str(item.get("rationale") or "将抽象架构或流程转化为直观拓扑")[:240],
                "diagram_type": str(item.get("diagram_type") or "flowchart")[:40],
                "mermaid_code": code[:4000],
            }
        )
    return {
        "output_id": output_id,
        "model_uid": reply.get("model_uid", ""),
        "suggestions": suggestions,
    }


def record_cited_pages_usage(app_state: Any, cited_pages: list[dict], output_id: str) -> None:
    usage = app_state.usage
    taste = app_state.taste
    for entry in cited_pages:
        vis = entry.get("visibility", "local_only")
        usage.record_event(
            target_type="knowledge_page",
            target_id=entry["id"],
            release_id=entry["revision_id"],
            action="cited_in_output",
            context_ref=output_id,
            visibility=vis,
            on_learning_event=taste.apply_usage_event,
        )


def record_output_refs_usage(app_state: Any, output_id: str, *, action: str) -> None:
    ws = app_state.workspace
    knowledge = app_state.knowledge
    usage = app_state.usage
    taste = app_state.taste
    try:
        doc = ws.get_output(output_id)
    except WorkspaceError:
        return
    for ref in doc.get("bound_references") or []:
        if not isinstance(ref, dict) or ref.get("type") != "knowledge_page" or not ref.get("id"):
            continue
        if ref.get("visibility") != "public_source":
            continue
        try:
            entry = knowledge.get(ref["id"])["entry"]
        except WorkspaceError:
            continue
        if entry.get("visibility") != "public_source":
            continue
        usage.record_event(
            target_type="knowledge_page",
            target_id=entry["id"],
            release_id=entry["revision_id"],
            action=action,
            context_ref=output_id,
            visibility="public_source",
            on_learning_event=taste.apply_usage_event,
        )


def prepare_output_stream_draft(
    app_state: Any,
    output_id: str,
    *,
    model_uid: str = "",
    instructions: str = "",
    target_length: str = "",
    skill_name: str = "",
) -> dict[str, Any]:
    if target_length and target_length not in _TARGET_LENGTH_RANGES:
        raise WorkspaceError("目标篇幅参数无效", 422)
    ws = app_state.workspace
    studio = app_state.studio
    doc = ws.get_output(output_id)
    out = doc["output"]
    brief = studio.get_brief(output_id)
    refs = doc.get("bound_references") or out.get("references") or []
    page_ids = [r["id"] for r in refs if r.get("type") == "knowledge_page" and r.get("id")]
    item_ids = [r["id"] for r in refs if r.get("type") == "item" and r.get("id")]
    note_ids = [r["id"] for r in refs if r.get("type") == "note" and r.get("id")]
    eff_instructions = instructions or brief.get("instructions") or brief.get("question") or ""
    audience = brief.get("audience") or "研发工程师 / 技术专家"
    doc_type = brief.get("doc_type") or "tech_doc"
    custom_title = str(out.get("title") or "").strip()
    if custom_title in KINDS.values():
        custom_title = ""
    eff_target_length = (target_length or str(brief.get("target_length") or "")).strip()
    eff_skill = (skill_name or str(brief.get("skill_name") or "")).strip()
    ctx = prepare_synthesis_context(
        app_state,
        page_ids=page_ids,
        item_ids=item_ids,
        note_ids=note_ids,
        doc_type=doc_type,
        custom_title=custom_title,
        audience=audience,
        instructions=eff_instructions,
        source_id=out.get("source_id"),
        use_primary_as_draft=bool(brief.get("use_primary_as_draft")),
        primary_ref_id=str(brief.get("primary_ref_id") or ""),
        target_length=eff_target_length,
        skill_name=eff_skill,
    )
    if skill_name:
        studio.update_brief(output_id, {"skill_name": ctx["skill"]["name"]})
    chosen_model = model_uid or brief.get("model_uid") or ""
    return {
        "out": out,
        "ctx": ctx,
        "model_uid": chosen_model,
        "custom_title": custom_title,
        "target_length": eff_target_length,
    }


def stream_output_draft_events(
    app_state: Any,
    output_id: str,
    prep: dict[str, Any],
    *,
    allow_local: bool = False,
):
    ws = app_state.workspace
    settings = app_state.settings
    ctx = prep["ctx"]
    out = prep["out"]
    for ev in settings.stream_pool_model(
        app="writing",
        model_uid=prep["model_uid"],
        system=ctx["sys_prompt"],
        messages=[{"role": "user", "content": ctx["user_content"]}],
        has_local_only=ctx["has_local_only"],
        allow_local=allow_local,
        max_tokens_cap=int(ctx.get("max_output_tokens") or 0),
        require_complete=True,
    ):
        if ev.get("type") == "done":
            final_body = _strip_code_fence(ev.get("reply") or "")
            if not final_body:
                raise WorkspaceError("模型返回正文为空，请重试", 502)
            final_title = out["title"]
            first_line = final_body.splitlines()[0].strip() if final_body else ""
            if not prep["custom_title"] and first_line.startswith("# "):
                final_title = first_line[2:].strip()[:300] or final_title
            updated = ws.update_output(
                output_id,
                revision_id=out["revision_id"],
                title=final_title,
                body=final_body,
                ai_draft_state="done",
            )
            record_cited_pages_usage(app_state, ctx["cited_pages"], output_id)
            yield {
                "type": "done",
                "output": updated["output"],
                "body": updated["body"],
                "model_uid": ev.get("model_uid") or "",
                "duration_ms": ev.get("duration_ms") or 0,
            }
        else:
            yield ev


def synthesize_output_document(
    app_state: Any,
    *,
    page_ids: list[str],
    item_ids: list[str],
    note_ids: list[str],
    doc_type: str = "tech_doc",
    custom_title: str = "",
    audience: str = "领域专业读者 / 同行专家",
    instructions: str = "",
    model_uid: str = "",
    request_id: str = "",
    active_profile: dict[str, Any] | None = None,
    allow_local: bool = False,
    skill_name: str = "",
) -> dict[str, Any]:
    """多源智库合成为 Studio 文稿（支持声明式 SKILL.md 注入）。"""
    ws = app_state.workspace
    settings = app_state.settings
    ctx = prepare_synthesis_context(
        app_state,
        page_ids=page_ids,
        item_ids=item_ids,
        note_ids=note_ids,
        doc_type=doc_type,
        custom_title=custom_title,
        audience=audience,
        instructions=instructions,
        skill_name=skill_name,
    )
    draft_title = ctx["draft_title"]
    pool = settings.get_model_pool()
    enabled_models = [
        m
        for m in pool.get("models", [])
        if m.get("enabled") and (m.get("api_key_configured") or m.get("protocol") == "ollama")
    ]
    used_model = ""
    generated_body = ""
    if enabled_models:
        res = settings.invoke_pool_model(
            app="writing",
            model_uid=model_uid,
            system=ctx["sys_prompt"],
            messages=[{"role": "user", "content": ctx["user_content"]}],
            has_local_only=ctx["has_local_only"],
            allow_local=allow_local,
            require_complete=True,
        )
        generated_body = (res.get("reply") or "").strip()
        used_model = res.get("model_uid") or ""

    if not generated_body:
        generated_body = (
            f"# {draft_title}\n\n"
            f"> 注：当前工作区未启用可用的生成模型（或仅在本地合成框架），以下已为你汇总全部所选智库文档骨架，可打开右上角 AI 共创或检查模型设置后继续精修。\n\n"
            + ctx["joined_corpus"]
        )

    first_line = generated_body.splitlines()[0].strip() if generated_body else ""
    if not custom_title and first_line.startswith("# "):
        draft_title = first_line[2:].strip()[:300] or draft_title

    refs = [{"type": "knowledge_page", "id": pid} for pid in page_ids] + [
        {"type": "item", "id": iid} for iid in item_ids
    ] + [{"type": "note", "id": nid} for nid in note_ids]
    out = ws.create_output(
        kind=ctx["kind"],
        title=draft_title,
        source_id=ctx["primary_source_id"],
        request_id=request_id or f"synth:{'-'.join(page_ids + item_ids)[:24]}:{now_iso()}",
        task_profile=active_profile,
        generated_body=generated_body,
        generated_title=draft_title,
        references=refs or None,
        author_mode="ai" if used_model else "manual",
        ai_draft_state="done" if used_model else None,
    )
    out_id = out["output"]["id"]
    app_state.studio.update_brief(
        out_id,
        {
            "doc_type": doc_type,
            "question": instructions[:300] if instructions else draft_title,
            "audience": audience,
            "instructions": instructions,
            "skill_name": skill_name.strip(),
            "falsifier_and_gaps": "",
        },
    )
    record_cited_pages_usage(app_state, ctx["cited_pages"], out_id)
    return {**out, "model_uid": used_model}


def render_output_share_html(app_state: Any, output_id: str) -> dict[str, str]:
    doc = app_state.workspace.get_output(output_id)
    out = doc["output"]
    title = out.get("title") or "Mica 技术文档"
    kind_label = KINDS.get(out.get("kind", ""), ("技术文档",))[0]
    body = app_state.studio.finalized_content(output_id, doc) if out.get("author_mode") == "ai" else doc["body"]
    html_doc = markdown_to_share_html(
        strip_private_sections(body) if "`local_only`" in body else body,
        title=title,
        subtitle=f"{kind_label} · 更新于 {out.get('updated_at', '')[:10]}",
    )
    safe_name = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "_", title).strip("_")[:48] or "mica-doc"
    return {"title": title, "html": html_doc, "filename": f"{safe_name}.html"}


def make_wechat_image_resolver(ws: WorkspaceStore):
    """解析文稿内本地图床路径为已校验图片 Path，供草稿推送自动转传微信图床。"""

    def _resolve(src: str) -> Path | None:
        raw = unquote(src.split("?", 1)[0].split("#", 1)[0])
        try:
            if m := re.match(r"^/api/v1/outputs/([^/]+)/figures/([^/]+)$", raw):
                return ws.get_figure_path(m.group(1), m.group(2))
            if m := re.match(r"^/api/v1/figures/shared/([^/]+)/([^/]+)$", raw):
                return ws.get_shared_figure_path(m.group(1), m.group(2))
        except WorkspaceError:
            return None
        return None

    return _resolve


def push_wechat_draft_common(
    app_state: Any,
    ws: WorkspaceStore,
    *,
    fig_output_id: str,
    snapshot_id: str,
    credentials: tuple[str, str, dict[str, Any]],
    title: str,
    content_md: str,
    body: dict[str, Any],
    variant_id: str = "",
    use_first_figure: bool = True,
) -> dict[str, Any]:
    app_id, app_secret, cfg = credentials
    chosen_thumb = _body_str(body, "thumb_media_id").strip() or str(cfg.get("default_thumb_media_id") or "").strip()
    cover_path = None
    if not chosen_thumb and use_first_figure:
        for fig in ws.list_figures(fig_output_id):
            cand = ws.get_figure_path(fig_output_id, fig["name"])
            if cand.suffix.lower() in WECHAT_IMAGE_SUFFIXES:
                cover_path = cand
                break
    options = {
        "title": title, "content_md": content_md,
        "author": _body_str(body, "author").strip() or str(cfg.get("author") or ""),
        "digest": _body_str(body, "digest").strip(),
        "thumb_media_id": chosen_thumb,
        "allow_inline_cover": use_first_figure,
        "need_open_comment": int(cfg.get("need_open_comment", 1)),
        "only_fans_can_comment": int(cfg.get("only_fans_can_comment", 0)),
    }
    cover = None
    if cover_path is not None:
        cover_stat = cover_path.stat()
        cover = (cover_path.name, cover_stat.st_size, cover_stat.st_mtime_ns)
    resolve_image = make_wechat_image_resolver(ws)
    payload = [fig_output_id, variant_id, snapshot_id, app_id, cover, options]
    if "![" in content_md and (images := wechat_inline_image_digests(content_md, resolve_image)):
        payload.append(images)
    fingerprint = hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()
    return app_state.studio.send_wechat_draft(
        fig_output_id, variant_id, app_id, fingerprint, _body_str(body, "retry_token"),
        lambda reserve: WeChatMPClient.push_draft(
            app_id=app_id, app_secret=app_secret, cover_image_path=cover_path,
            image_resolver=resolve_image, before_submit=reserve, **options,
        ),
    )


def push_output_wechat_draft_doc(app_state: Any, output_id: str, body: dict[str, Any]) -> dict[str, Any]:
    title_override = _body_str(body, "title").strip()
    use_first_figure = body.get("use_first_figure", True) is True
    strip_private = body.get("strip_private", True) is True
    ws = app_state.workspace
    studio = app_state.studio
    doc = ws.get_output(output_id)
    out = doc["output"]
    content_md = studio.finalized_content(output_id, doc)
    _assert_external_privacy(ws, doc, content_md, allow_local=False, target_label="微信公众号草稿箱")
    if strip_private:
        content_md = strip_private_sections(content_md)
    final_title = title_override or out.get("title") or "技术深度解析"
    pushed = push_wechat_draft_common(
        app_state,
        ws,
        fig_output_id=output_id,
        snapshot_id=out["revision_id"],
        credentials=app_state.settings.resolve_wechat_credentials(),
        title=final_title,
        content_md=content_md,
        body=body,
        use_first_figure=use_first_figure,
    )
    if not pushed.get("reused"):
        record_output_refs_usage(app_state, output_id, action="wechat_pushed")
    return {**pushed, "wechat_draft": studio.get_brief(output_id).get("wechat_draft")}


def push_variant_wechat_draft_doc(app_state: Any, variant_id: str, body: dict[str, Any]) -> dict[str, Any]:
    use_first_figure = body.get("use_first_figure", True) is True
    ws = app_state.workspace
    studio = app_state.studio
    credentials = app_state.settings.resolve_wechat_credentials()
    v = studio.require_variant_wechat_ready(variant_id, credentials[0])
    parent_doc = ws.get_output(v["output_id"])
    _assert_external_privacy(ws, parent_doc, v["body"], allow_local=False, target_label="微信公众号草稿箱")
    pushed = push_wechat_draft_common(
        app_state,
        ws,
        fig_output_id=v["output_id"],
        snapshot_id=v["release_id"],
        credentials=credentials,
        variant_id=variant_id,
        title=v["title"],
        content_md=v["body"],
        body=body,
        use_first_figure=use_first_figure,
    )
    if not pushed.get("reused"):
        record_output_refs_usage(app_state, v["output_id"], action="wechat_pushed")
    return {"variant": studio.get_variant(variant_id), "draft": pushed}
