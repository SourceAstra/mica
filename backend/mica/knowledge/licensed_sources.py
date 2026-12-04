"""固定供应商的文献检索接口和授权来源预设。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Protocol
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from .source_excerpt import source_text, specific_excerpt
from .workspace import WorkspaceError


@dataclass(frozen=True, repr=False)
class Credentials:
    api_key: str = ""
    institution_token: str = ""


class AuthorizedGet(Protocol):
    def __call__(
        self, url: str, accept: str, *, allow_url: Callable[[str], bool],
        auth_headers: dict[str, str], auth_params: dict[str, str],
    ) -> tuple[bytes, str]: ...


def _text(value: Any) -> str:
    return str(value).strip() if isinstance(value, (str, int)) else ""


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _paper_url(doi: Any, fallback: str) -> str:
    doi = _text(doi).removeprefix("https://doi.org/")
    if re.fullmatch(r"10\.\d{4,9}/\S+", doi) and len(doi) < 1500:
        return "https://doi.org/" + quote(doi, safe="/:()-.")
    return fallback


def _entry(title: Any, url: str, published: Any, abstract: Any = "") -> dict[str, str | None]:
    title = source_text(_text(title), 500)
    return {
        "title": title, "url": url, "published_at": _text(published)[:120] or None,
        "version_tag": None, "excerpt": specific_excerpt(source_text(_text(abstract)), title),
        "excerpt_kind": "feed",
    }


def _scopus(payload: dict[str, Any]) -> list[dict[str, str | None]]:
    results = _object(payload.get("search-results"))
    entries = []
    for item in _rows(results.get("entry")):
        eid = _text(item.get("eid"))
        fallback = (
            "https://www.scopus.com/record/display.uri?" + urlencode({"eid": eid})
            if re.fullmatch(r"2-s2\.0-\d+", eid) else ""
        )
        entries.append(_entry(
            item.get("dc:title"), _paper_url(item.get("prism:doi"), fallback),
            item.get("prism:coverDate"), item.get("dc:description"),
        ))
    return entries


def _wos(payload: dict[str, Any]) -> list[dict[str, str | None]]:
    entries = []
    for item in _rows(payload.get("hits")):
        uid = _text(item.get("uid"))
        fallback = (
            "https://www.webofscience.com/wos/woscc/full-record/" + quote(uid, safe=":")
            if re.fullmatch(r"WOS:\d+", uid) else ""
        )
        source = _object(item.get("source"))
        identifiers = _object(item.get("identifiers"))
        entries.append(_entry(
            item.get("title"), _paper_url(identifiers.get("doi"), fallback),
            source.get("publishYear"),
        ))
    return entries


def _ieee(payload: dict[str, Any]) -> list[dict[str, str | None]]:
    entries = []
    for item in _rows(payload.get("articles")):
        number = _text(item.get("article_number"))
        fallback = "https://ieeexplore.ieee.org/document/" + number if number.isascii() and number.isdigit() else ""
        entries.append(_entry(
            item.get("title"), _paper_url(item.get("doi"), fallback),
            item.get("publication_date") or item.get("publication_year"), item.get("abstract"),
        ))
    return entries


@dataclass(frozen=True)
class Provider:
    title: str
    endpoint: str
    documentation: str
    access: str
    query_field: str
    query_template: str
    parameters: tuple[tuple[str, str], ...]
    parse: Callable[[dict[str, Any]], list[dict[str, str | None]]]
    key_header: str = ""
    key_parameter: str = ""
    institution_header: str = ""

    def url(self, topic: str) -> str:
        url = self.endpoint + "?" + urlencode((*self.parameters, (self.query_field, self.query_template.format(topic))))
        if len(url) > 2048:
            raise WorkspaceError("检索式太长，请缩短后再登记", 422)
        return url

    def allows(self, url: str) -> bool:
        base, _, query = url.partition("?")
        fields = parse_qsl(query, keep_blank_values=True)
        params = dict(fields)
        topic = params.pop(self.query_field, "")
        return (
            base == self.endpoint
            and len(fields) == len(self.parameters) + 1
            and params == dict(self.parameters)
            and 0 < len(topic) <= 530
            and not any(ord(char) < 32 for char in topic)
        )


PROVIDERS = {
    "scopus_api": Provider(
        title="Scopus",
        endpoint="https://api.elsevier.com/content/search/scopus",
        documentation="https://dev.elsevier.com/documentation/ScopusSearchAPI.wadl",
        access="跨学科文献题录。使用 Elsevier API Key，机构授权可能还需要机构令牌或机构网络。",
        query_field="query", query_template="TITLE-ABS-KEY({})",
        parameters=(("count", "20"), ("view", "STANDARD"), ("sort", "-coverDate")),
        parse=_scopus, key_header="X-ELS-APIKey", institution_header="X-ELS-Insttoken",
    ),
    "wos_starter": Provider(
        title="Web of Science Starter",
        endpoint="https://api.clarivate.com/apis/wos-starter/v1/documents",
        documentation="https://developer.clarivate.com/apis/wos-starter",
        access="Web of Science 核心合集题录。Key 需要在 Clarivate 应用中订阅 Starter API。",
        query_field="q", query_template="TS=({})",
        parameters=(("db", "WOS"), ("limit", "20"), ("sortField", "LD+D")),
        parse=_wos, key_header="X-ApiKey",
    ),
    "ieee_xplore": Provider(
        title="IEEE Xplore",
        endpoint="https://ieeexploreapi.ieee.org/api/v1/search/articles",
        documentation="https://developer.ieee.org/docs/read/Searching_the_IEEE_Xplore_Metadata_API",
        access="工程期刊、会议和标准题录。使用 IEEE Xplore Metadata API Key。全文权限由 IEEE 账户决定。",
        query_field="querytext", query_template="{}",
        parameters=(("format", "json"), ("max_records", "20"), ("sort_field", "publication_year"), ("sort_order", "desc")),
        parse=_ieee, key_parameter="apikey",
    ),
}
_API_HOSTS = frozenset(urlsplit(provider.endpoint).hostname for provider in PROVIDERS.values())


def is_licensed_api_url(url: str) -> bool:
    return urlsplit(url).hostname in _API_HOSTS


def provider_for(adapter: str) -> Provider:
    provider = PROVIDERS.get(adapter)
    if provider is None:
        raise WorkspaceError("请选择支持的专业数据库", 422)
    return provider


def checked_credentials(adapter: str, key: Any, institution: Any) -> Credentials:
    provider = provider_for(adapter)
    if not isinstance(key, str) or not isinstance(institution, str):
        raise WorkspaceError("API Key 与机构令牌须为文本", 422)
    credentials = Credentials(key.strip(), institution.strip())
    if not credentials.api_key:
        raise WorkspaceError("请输入 API Key", 422)
    if credentials.institution_token and not provider.institution_header:
        raise WorkspaceError("这个数据库不使用机构令牌", 422)
    for value in (credentials.api_key, credentials.institution_token):
        if len(value) > 2048 or any(not 33 <= ord(char) <= 126 for char in value):
            raise WorkspaceError("凭据包含空格、换行或无效字符，请重新粘贴", 422)
    return credentials


def research_topic(value: str) -> str:
    topic = value.strip()
    if not 0 < len(topic) <= 500 or "://" in topic or any(ord(char) < 32 for char in topic):
        raise WorkspaceError("请填写 1 至 500 字符的检索主题或布尔表达式", 422)
    return topic


# 各领域在授权题录数据库（Scopus / Web of Science / IEEE Xplore）使用的默认检索式。
# 随代码编译分发（原为明文 research_topics.toml），不进发行包与公开仓。
RESEARCH_TOPICS: dict[str, str] = {
    "ml_research": "representation learning OR statistical learning",
    "llm_systems": "large language model inference OR KV cache OR inference serving",
    "systems_cloud": "distributed systems OR cloud native OR storage system",
    "network_interconnect": "data center network OR congestion control OR RDMA",
    "security": "systems security OR privacy engineering",
    "computer_vision": "computer vision OR image segmentation OR 3D reconstruction",
    "nlp": "computational linguistics OR natural language processing",
    "agents_planning": "multi-agent systems OR automated planning OR reinforcement learning",
    "software_eng": "empirical software engineering OR software testing",
    "info_retrieval": "information retrieval OR recommender systems",
    "programming_langs": "program analysis OR compiler optimization OR type systems",
    "chips_packaging": "advanced packaging OR chiplet integration OR hybrid bonding",
    "signal_comm": "signal processing OR wireless communications",
    "physics_astronomy": "condensed matter physics OR observational astronomy",
    "mathematics": "algebraic geometry OR applied mathematics",
    "chem_materials": "materials characterization OR heterogeneous catalysis",
    "earth_environment": "earth system science OR climate change OR geophysics",
    "quant_computing": "quantum computing OR quantum error correction",
    "statistics_ds": "statistical inference OR high-dimensional statistics",
    "optics_photonics": "integrated photonics OR optical imaging",
    "clinical_medicine": "clinical trial OR systematic review OR clinical practice guideline",
    "bio_life": "biomedical research OR molecular biology",
    "neuro_cognitive": "cognitive neuroscience OR neural circuits",
    "bioinformatics": "computational genomics OR bioinformatics",
    "robotics_embodied": "robot learning OR robotic manipulation OR autonomous navigation",
    "energy_storage": "solid-state batteries OR electrochemical energy storage",
    "control_automation": "robust control OR system identification OR automation",
    "econ_macro": "macroeconomics OR monetary policy",
    "investing_quant": "asset pricing OR financial econometrics",
    "econometrics": "causal inference OR panel data econometrics",
    "operations_research": "stochastic optimization OR operations research",
    "law_regulation": "comparative regulation OR regulatory enforcement",
    "tech_policy_ai": "AI governance OR algorithmic accountability",
    "product_design": "human-computer interaction OR user experience evaluation",
    "humanities_society": "social stratification OR social history",
    "culture_public": "cultural studies OR public administration",
    "agriculture_food": "agricultural systems OR food science",
    "tech_society": "science and technology studies OR educational technology",
}

# IEEE Xplore 适配器覆盖的领域；不在其中的领域不提供该适配器。
IEEE_XPLORE_DOMAINS: frozenset[str] = frozenset({
    "ml_research", "llm_systems", "systems_cloud", "network_interconnect", "security",
    "computer_vision", "nlp", "agents_planning", "software_eng", "info_retrieval",
    "programming_langs", "chips_packaging", "signal_comm", "quant_computing", "statistics_ds",
    "optics_photonics", "bioinformatics", "robotics_embodied", "energy_storage", "control_automation",
    "product_design",
})


def topic_presets(domains: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": domain["id"],
            "domain": domain["name"],
            "aliases": domain["aliases"],
            "category": domain["parent_label"],
            "topic": RESEARCH_TOPICS[domain["id"]],
            "adapters": [
                adapter for adapter in PROVIDERS
                if adapter != "ieee_xplore" or domain["id"] in IEEE_XPLORE_DOMAINS
            ],
        }
        for domain in domains if domain["id"] in RESEARCH_TOPICS
    ]


class LicensedAdapter:
    def __init__(self, provider: Provider, get: AuthorizedGet, canonical_url: Callable[[str], str]):
        self.provider = provider
        self.get = get
        self.canonical_url = canonical_url

    def fetch(self, url: str) -> list[dict[str, str | None]]:
        raise WorkspaceError("请在知识源设置中登记并授权试采", 409)

    def fetch_authorized(self, url: str, credentials: Credentials) -> list[dict[str, str | None]]:
        provider = self.provider
        if not credentials.api_key or not provider.allows(url):
            raise WorkspaceError("专业数据库的授权或检索地址无效", 422)
        headers = {provider.key_header: credentials.api_key} if provider.key_header else {}
        if credentials.institution_token and provider.institution_header:
            headers[provider.institution_header] = credentials.institution_token
        params = {provider.key_parameter: credentials.api_key} if provider.key_parameter else {}
        body, _ = self.get(
            url, "application/json", allow_url=lambda target: target == url,
            auth_headers=headers, auth_params=params,
        )
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError) as exc:
            raise WorkspaceError(f"{provider.title} 返回的题录格式无效", 422) from exc
        results = []
        for entry in provider.parse(_object(payload))[:20]:
            if not entry["title"] or not entry["url"]:
                continue
            try:
                entry["url"] = self.canonical_url(entry["url"])
            except WorkspaceError:
                continue
            results.append(entry)
        if not results:
            raise WorkspaceError(f"{provider.title} 没有返回可用题录，请核对检索词和机构授权", 422)
        return results
