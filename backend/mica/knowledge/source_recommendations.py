"""公开知识源候选推荐与模型输出解析。"""

from __future__ import annotations

import json
import re
from typing import Any, Protocol
from urllib.parse import urlsplit

from .discovery_preferences import public_queries, query_sources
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


def recommend_sources_for_profile(
    settings: DiscoveryModels,
    profile: dict[str, Any],
    *,
    existing_urls: set[str] | None = None,
    model_uid: str = "",
    review_focus: list[dict[str, Any]] | None = None,
    source_signals: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """根据公开人物画像维度（剥离 private_constraints）由大模型推荐公开权威知识发现源。"""
    domains = profile.get("domains") or []
    if not isinstance(domains, list) or not domains:
        raise WorkspaceError("请先确认人物画像及关注领域，再推荐主动发现知识源", 409)

    # P01：强制仅外发公开人物画像字段，严禁发送 private_constraints
    public_persona = {
        "occupation": profile.get("occupation", ""),
        "goal": profile.get("goal", ""),
        "domains": domains,
        "depth": profile.get("depth", "practical"),
        "languages": profile.get("languages", ["zh"]),
        "task_title": profile.get("task_title", ""),
        "task_question": profile.get("task_question", ""),
    }
    confirmed = public_queries(profile)
    direction_domains = {direction["id"]: direction["domain"] for direction in confirmed}
    focused_domains = set(direction_domains.values())
    if confirmed:
        public_persona["discovery_directions"] = confirmed
    direct_sources = query_sources(profile, existing_urls or set())
    if review_focus:
        public_persona["review_focus"] = [focus for focus in review_focus if focus["domain"] in domains]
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
        "你是跨学科个人智库的主动知识发现架构师。根据给定的人物画像（可能涉及医学、生命科学、芯片硬件、AI工程、金融、法律或任意人文社科），为每个关注领域推荐 2 至 3 个真实可用、能直接解析更新条目的公开知识发现源。\n"
        "严格约束：\n"
        "1. 只能输出一个 JSON 数组，不要输出任何额外说明或多余文本；\n"
        "2. 每个元素字段：title（按共享输出语言生成或保留权威机构名称）、url（必须为真实公开的 https:// 地址，严禁编造 example.com 或虚构网址）、"
        "domain（必须从人物画像 domains 中取值）、adapter（仅允许 rss | tavily_search | academic_arxiv | git_releases | web）、"
        "interval_hours（整数 6-72）、reason（匹配人物画像的理由）；\n"
        "3. 协议适配铁律（按学科自动匹配，严禁对非计算机领域强行推 arXiv/GitHub）：\n"
        "   - tavily_search：仅在缺少合适的一手固定入口时推荐，使用 https://api.tavily.com/search?q=<URL编码后的单方向检索词>&topic=general ；\n"
        "   - rss：直接填写能返回 RSS/Atom XML 的权威源 URL（例如医学领域用 PubMed 检索 RSS https://pubmed.ncbi.nlm.nih.gov/rss/search/... 或 NEJM/Lancet/Nature Medicine 官方 RSS，不要填仅 HTML 首页）；\n"
        "   - academic_arxiv：仅当领域确属数学/物理/计算机/定量生物等 arXiv 收录学科时使用，url 写作 https://export.arxiv.org/api/query?search_query=...；\n"
        "   - git_releases：仅当领域关注开源软件/框架版本发布时使用（https://github.com/owner/repo/releases.atom）；\n"
        "   - web：仅在确需监控单页变更时谨慎使用，尽量用 rss 或 tavily_search 替代。"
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
    )
    try:
        parsed = parse_json_block(res["reply"])
    except ValueError as exc:
        raise WorkspaceError("模型返回的知识源格式无效，请重试或手动添加", 502) from exc
    if isinstance(parsed, dict) and isinstance(parsed.get("sources"), list):
        raw_items = parsed["sources"]
    elif isinstance(parsed, list):
        raw_items = parsed
    else:
        raise WorkspaceError("模型返回的知识源格式不是 JSON 数组，请重试或手动添加", 502)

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
    seen = (existing_urls or set()) | {source["url"] for source in direct_sources}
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
    proven = [focus for focus in (public_persona.get("review_focus") or []) if focus.get("origin_host")]
    if proven or proven_hosts:
        def recent_hits(source: dict[str, Any]) -> tuple[int, int]:
            host = (urlsplit(source["url"]).hostname or "").lower()
            proven_hit = int(any(host == ph or host.endswith("." + ph) for ph in proven_hosts))
            focus_hits = max(
                (
                    focus["useful_articles"]
                    for focus in proven
                    if focus["domain"] == source["domain"]
                    and (host == focus["origin_host"] or host.endswith("." + focus["origin_host"]))
                ),
                default=0,
            )
            return (proven_hit, focus_hits)

        recommended.sort(key=recent_hits, reverse=True)
    recommended = [*direct_sources, *recommended]
    return {
        "sources": recommended,
        "model_uid": res["model_uid"],
        "raw_count": len(raw_items),
        "accepted_count": len(recommended),
    }
