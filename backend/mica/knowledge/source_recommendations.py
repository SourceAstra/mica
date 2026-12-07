"""公开知识源候选推荐与模型输出解析。"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

from .discovery_preferences import academic_direction_sources, public_queries, query_sources
from .domain_policy import domain_override, policy_for
from .profile import _normalize_sources
from .workspace import WorkspaceError


class DiscoveryModels(Protocol):
    def get_domain_prompts(self) -> dict[str, Any]: ...

    def get_model_pool(self) -> dict[str, Any]: ...

    def invoke_pool_model(
        self,
        *,
        model_uid: str = "",
        app: str = "",
        system: str,
        messages: list[dict[str, str]],
        has_local_only: bool = False,
        strict_model: bool = False,
        validate_reply: Callable[[str], Any] | None = None,
        require_pool: bool = False,
    ) -> dict[str, Any]: ...


def _repair_json_text(text: str) -> str:
    cleaned = re.sub(r",(\s*[}\]])", r"\1", text)
    return re.sub(
        r'\\(["\\/bfnrt]|u[0-9a-fA-F]{4})?',
        lambda m: m.group(0) if m.group(1) else r"\\\\",
        cleaned,
    )


def parse_json_block(raw: str) -> Any:
    text = (raw or "").strip()
    fence = re.search(r"```(?:[a-zA-Z0-9_-]+)?\s*\n?([\s\S]*?)\n?```", text)
    if fence:
        text = fence.group(1).strip()
    candidates = [text]
    m = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", text)
    if m and m.group(1) != text:
        candidates.append(m.group(1))
    last_exc: ValueError | None = None
    decoder = json.JSONDecoder()
    for cand in candidates:
        for variant in (cand, _repair_json_text(cand)):
            try:
                return json.loads(variant)
            except ValueError as exc:
                last_exc = exc
        for start_ch in ("{", "["):
            pos = cand.find(start_ch)
            if pos >= 0:
                for variant in (cand[pos:], _repair_json_text(cand[pos:])):
                    try:
                        obj, _ = decoder.raw_decode(variant)
                        return obj
                    except ValueError as exc:
                        last_exc = exc
    raise last_exc or ValueError("empty JSON response")


def parse_model_object(raw: str, **required: type) -> dict[str, Any]:
    try:
        data = parse_json_block(raw)
    except ValueError as exc:
        raise WorkspaceError("模型返回的 JSON 格式无效", 502) from exc
    if not isinstance(data, dict) or any(not isinstance(data.get(key), kind) for key, kind in required.items()):
        raise WorkspaceError("模型返回的 JSON 缺少所需字段", 502)
    if any(not data[key].strip() for key, kind in required.items() if kind is str):
        raise WorkspaceError("模型返回的 JSON 正文为空", 502)
    return data


def recommend_sources_for_profile(
    settings: DiscoveryModels,
    profile: dict[str, Any],
    *,
    existing_urls: set[str] | None = None,
    model_uid: str = "",
    review_focus: list[dict[str, Any]] | None = None,
    source_signals: dict[str, Any] | None = None,
    probe_fn: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    feedback_sources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """根据公开人物画像维度（剥离 private_constraints）多路发现并探针验真高价值公开知识源。"""
    domains = profile.get("domains") or []
    if not isinstance(domains, list) or not domains:
        raise WorkspaceError("请先确认人物画像及关注领域，再推荐主动发现知识源", 409)

    # P01：强制仅外发公开人物画像字段，严禁发送 private_constraints
    public_persona = {
        "occupation": profile.get("occupation", ""),
        "goal": profile.get("goal", "") if profile.get("goal") != "持续跟踪关注主题的更新" else "",
        "domains": domains,
        "depth": profile.get("depth", "practical"),
        "languages": profile.get("languages", ["zh"]),
        "task_title": profile.get("task_title", "") if profile.get("task_title") != "持续跟踪关注主题的更新" else "",
        "task_question": profile.get("task_question", ""),
    }
    confirmed = public_queries(profile)
    direction_domains = {direction["id"]: direction["domain"] for direction in confirmed}
    focused_domains = set(direction_domains.values())
    if confirmed:
        public_persona["discovery_directions"] = confirmed
    existing_set = existing_urls or set()
    direct_sources = query_sources(profile, existing_set)
    academic_sources = academic_direction_sources(
        profile, existing_set | {s["url"] for s in direct_sources}
    )
    fb_sources = [
        s for s in (feedback_sources or [])
        if isinstance(s, dict) and s.get("url") not in existing_set
    ]
    if review_focus:
        public_persona["review_focus"] = [
            {key: focus[key] for key in ("domain", "direction_id", "query", "evidence_count") if key in focus}
            for focus in review_focus if focus["domain"] in domains
        ]
    proven_hosts = [
        str(h).strip().lower()
        for h in ((source_signals or {}).get("proven_hosts") or [])
        if str(h).strip()
    ]
    noisy_hosts = [
        str(h).strip().lower()
        for h in ((source_signals or {}).get("noisy_hosts") or [])
        if str(h).strip()
    ]
    if proven_hosts or noisy_hosts:
        public_persona["source_signals"] = {
            "proven_hosts": proven_hosts,
            "noisy_hosts": noisy_hosts,
        }
    policy_record = settings.get_domain_prompts()
    dp_val = policy_record["value"]
    discovery_hint = (dp_val.get("prompts") or {}).get("source_discovery", "").strip()
    high_kw = dp_val.get("high_keywords") or []

    system = (
        "你是跨学科个人智库的主动知识发现架构师。根据给定的人物画像（可能涉及医学、生命科学、芯片硬件、AI工程、金融、法律或任意人文社科），为每个关注领域推荐 2 至 3 个真实可用、能直接解析更新条目的高价值公开知识发现源。\n"
        "严格约束：\n"
        "1. 只能输出一个 JSON 数组，不要输出任何额外说明或多余文本；\n"
        "2. 每个元素字段：title（按共享输出语言生成或保留权威机构名称）、url（必须为真实公开的 https:// 地址，严禁编造 example.com 或虚构网址）、"
        "domain（必须从人物画像 domains 中取值）、adapter（仅允许 rss | openalex | pubmed_eutils | academic_arxiv | git_releases | web | tavily_search）、"
        "tier（仅允许 primary | authority | official | vendor | search，优先 primary 一手研究与 authority 圈内必读，避免纯营销新闻）、"
        "source_kind（仅允许 topic | journal_toc | preprint | proceedings | working_paper | standard | release | news | blog | search）、"
        "interval_hours（整数 6-72）、reason（匹配人物画像的一句话理由）；\n"
        "3. 协议适配铁律（按学科自动匹配，严禁编造未经确认的 RSS 路径）：\n"
        "   - openalex：跨学科期刊/会议/课题/作者追踪首选，免费无 Key 且无反爬，url 写作 https://api.openalex.org/works?search=<URL编码检索词>&filter=is_paratext:false&sort=publication_date:desc&per-page=20 ；\n"
        "   - pubmed_eutils：生物医学与临床研究必用官方 API（旧 pubmed RSS 已被 Cloudflare 拦截，严禁推荐），url 写作 https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed&term=<URL编码检索词> ；\n"
        "   - rss：仅填写明确存在的权威 RSS/Atom XML 地址（如 NEJM/Lancet/Nature/LWN/博客官方 feed），不要填 HTML 首页或猜测路径；\n"
        "   - academic_arxiv：仅当领域确属数学/物理/计算机/定量生物等 arXiv 收录学科时使用，url 写作 https://export.arxiv.org/api/query?search_query=...；\n"
        "   - git_releases：仅当领域关注开源软件/框架版本发布时使用（https://github.com/owner/repo/releases.atom）；\n"
        "   - tavily_search：仅在缺少合适一手固定入口时推荐，使用 https://api.tavily.com/search?q=<URL编码检索词>&topic=general ；\n"
        "   - web：仅在确需监控单页变更时谨慎使用，尽量用 openalex/rss 替代。"
    )
    if discovery_hint:
        system += f"\n\n用户微调后的领域搜索策略补充要求：\n{discovery_hint}"
    if high_kw:
        system += f"\n建议重点覆盖以下高权重领域关键词：{', '.join(high_kw[:20])}"
    scoped = {}
    for domain in domains:
        if domain_override(policy_record, domain):
            value = policy_for(policy_record, domain)
            scoped[domain] = {
                "寻源策略": value["prompts"].get("source_discovery", ""),
                "关注词": value["high_keywords"][:20],
                "排除词": value["exclude_keywords"][:20],
            }
    if scoped:
        system += "\n按每条候选的 domain 使用对应专属口径。未列出专属口径的领域使用通用策略。\n"
        system += json.dumps(scoped, ensure_ascii=False)
    if public_persona.get("review_focus"):
        system += "\n针对 review_focus 优先推荐持续产出可核对数据、实现或边界证据的公开来源，有多个独立反馈支持的方向优先。"
    if confirmed:
        system += (
            "\n有 discovery_directions 的领域已经配有定向检索，勿再次生成 tavily_search。"
            "只为这些领域推荐对应方向的一手源码、规范、研究或工程复盘的更新入口。"
            "每条填写对应的 direction_id（复制 discovery_directions 中的 id），没有合适入口就省略。"
        )
    if proven_hosts or noisy_hosts:
        signal_hints: list[str] = []
        if proven_hosts:
            signal_hints.append(f"优先参考 proven_hosts 高价值域名：{', '.join(proven_hosts)}")
        if noisy_hosts:
            if confirmed:
                signal_hints.append(f"这些域名的部分结果曾被判噪音，须按已确认方向验证具体集合或项目：{', '.join(noisy_hosts)}")
            else:
                signal_hints.append(f"严禁推荐 noisy_hosts 低质/噪音域名：{', '.join(noisy_hosts)}")
        system += "\n" + "；".join(signal_hints) + "。"
    def validate_reply(text: str) -> list[Any]:
        try:
            parsed = parse_json_block(text)
        except ValueError as exc:
            raise WorkspaceError("模型返回的知识源格式无效", 502) from exc
        if isinstance(parsed, dict):
            parsed = parsed.get("sources")
        if not isinstance(parsed, list):
            raise WorkspaceError("模型未返回知识源列表", 502)
        return parsed

    res = settings.invoke_pool_model(
        app="collection",
        model_uid=model_uid,
        strict_model=bool(model_uid),
        system=system,
        messages=[
            {
                "role": "user",
                "content": f"人物画像（已脱敏）：\n{json.dumps(public_persona, ensure_ascii=False)}",
            }
        ],
        has_local_only=False,
        validate_reply=validate_reply,
    )
    raw_items = res["validated"] if "validated" in res else validate_reply(res["reply"])

    recommended = _normalize_sources(
        [
            {**it, "selected": True, "origin": "ai_recommended"}
            for it in raw_items
            if isinstance(it, dict) and str(it.get("domain", "")).strip() in domains and (
                str(it.get("domain", "")).strip() not in focused_domains or (
                    str(it.get("adapter", "")).strip() != "tavily_search"
                    and direction_domains.get(str(it.get("direction_id", ""))) == str(it.get("domain", "")).strip()
                )
            )
        ],
        domains,
        strict=False,
    )
    seen = existing_set | {source["url"] for source in direct_sources} | {s["url"] for s in academic_sources} | {s["url"] for s in fb_sources}
    recommended = [s for s in recommended if s["url"] not in seen]
    if noisy_hosts and not confirmed:
        recommended = [
            s
            for s in recommended
            if not any(
                (host := (urlsplit(s["url"]).hostname or "").lower()) == noisy or host.endswith("." + noisy)
                for noisy in noisy_hosts
            )
        ]
    gaps = {focus["direction_id"]: focus for focus in review_focus or [] if focus.get("suggestion")}
    for source in [*academic_sources, *recommended]:
        gap = gaps.get(source.get("direction_id")) or gaps.get(source["id"].removeprefix("focus-"))
        if gap:
            source["direction_id"] = gap["direction_id"]
            source["query_version"] = gap["query_version"]
            source["learning_refs"] = gap.get("samples") or []
            source["basis_keys"] = [ref["article_key"] for ref in source["learning_refs"] if ref.get("article_key")]
            source["learning_reason"] = gap["suggestion"]
    if proven_hosts:
        recommended.sort(
            key=lambda source: (urlsplit(source["url"]).hostname or "") in proven_hosts, reverse=True,
        )

    verified_count = len(recommended)
    dropped_unverified_count = 0
    if probe_fn is not None and recommended:
        probed = probe_fn(recommended)
        verified: list[dict[str, Any]] = []
        for s in probed:
            probe_info = s.get("probe") or {}
            if probe_info.get("ok") is False:
                dropped_unverified_count += 1
                continue
            verified.append(s)
        recommended = verified
        verified_count = len(recommended)

    merged_sources: list[dict[str, Any]] = []
    final_seen: set[str] = set(existing_set)
    for src in [*fb_sources, *academic_sources, *direct_sources, *recommended]:
        u = src["url"]
        if u in final_seen:
            continue
        final_seen.add(u)
        merged_sources.append(src)
    return {
        "sources": merged_sources,
        "model_uid": res["model_uid"],
        "raw_count": len(raw_items),
        "accepted_count": len(merged_sources),
        "verified_count": verified_count,
        "dropped_unverified_count": dropped_unverified_count,
    }
