"""目录配置化加载器：双层合并语义、fail-soft、密钥引用、别名唯一性与兜底规则。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.packs import catalog
from mica.packs.catalog import (
    BUILTIN_DIR,
    KINDS,
    TIERS,
    load_catalog,
    list_catalog_domains,
    match_catalog_for_domains,
)


@pytest.fixture(autouse=True)
def _reset_cache():
    catalog.clear_catalog_cache()
    yield
    catalog.clear_catalog_cache()


def _user_dir(tmp_path: Path, name: str, body: str) -> Path:
    d = tmp_path / "catalog.d"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(body, encoding="utf-8")
    return d


def test_builtin_catalog_complete_and_valid() -> None:
    domains = load_catalog()
    assert len(domains) >= 20, "内置领域数量异常"
    assert all(d["sources"] for d in domains), "存在零源领域"
    alias_owner: dict[str, str] = {}
    for d in domains:
        assert d["parent"] in {c["id"] for c in catalog.CATEGORIES}
        for s in d["sources"]:
            assert s["tier"] in TIERS and s["kind"] in KINDS
            assert str(s["url"]).startswith("https://"), f"{d['id']}/{s['id']} 应使用 https"
        for term in (d["id"], d["name"], *d["aliases"]):
            key = catalog._normalize_domain(term)
            assert key not in alias_owner, f"别名冲突: {term} 已属于 {alias_owner.get(key)}"
            alias_owner[key] = d["id"]


def test_registry_sync_with_sources_and_search_providers() -> None:
    from mica.knowledge.search_providers import OPTIONS
    from mica.knowledge.sources import ADAPTERS

    assert catalog._adapters() == tuple(ADAPTERS)
    assert set(catalog.KEY_PROVIDERS) == {o["id"] for o in OPTIONS}


def test_user_layer_merge_semantics(tmp_path: Path) -> None:
    overlay = """
[[domain]]
id = "security"
name = "覆盖安全名称"
aliases = ["安全圈"]
[[domain.sources]]
id = "user-extra"
title = "用户补充源"
url = "https://example.com/feed.xml"
adapter = "rss"
interval_hours = 24
kind = "blog"
tier = "authority"
reason = "用户自加"
[[domain.sources]]
id = "krebs"
title = "Krebs 已被用户整体替换"
url = "https://example.com/krebs.xml"
adapter = "rss"
interval_hours = 48
kind = "blog"
tier = "authority"
reason = "换镜像"

[[domain]]
id = "security"
aliases = ["重复条目标识"]
title = "同文件内重复 domain.id 应被跳过"
[[domain]]
id = "user_domain"
name = "用户自建领域"
parent = "econ"
aliases = ["自定义学"]
[[domain.sources]]
id = "u_1"
title = "U1"
url = "https://example.org/u1.xml"
adapter = "rss"
interval_hours = 24
kind = "topic"
tier = "primary"
reason = "r"
"""
    user_dir = _user_dir(tmp_path, "01-overlay.toml", overlay)
    (user_dir / "02-append.toml").write_text("""
[[domain]]
id = "security"
[[domain.sources]]
id = "second_file_src"
title = "同层跨文件追加源"
url = "https://example.com/second.xml"
adapter = "rss"
interval_hours = 24
kind = "blog"
tier = "authority"
reason = "跨文件并源"
""", encoding="utf-8")
    domains = {d["id"]: d for d in load_catalog(user_dir)}
    sec = domains["security"]
    sec_ids = [s["id"] for s in sec["sources"]]
    assert "user-extra" in sec_ids and "krebs" in sec_ids and "second_file_src" in sec_ids
    krebs = next(s for s in sec["sources"] if s["id"] == "krebs")
    assert krebs["url"] == "https://example.com/krebs.xml", "同 id 源应被用户层整体替换"
    assert any(s["id"] not in ("user-extra", "krebs", "second_file_src") for s in sec["sources"]), "内置其余源应保留"
    assert "安全圈" in sec["aliases"], "用户层别名应并入"
    assert "重复条目标识" not in sec["aliases"], "同文件内重复 domain.id 后者应被跳过"
    assert "自定义学" not in sec["aliases"]
    assert domains["user_domain"]["parent"] == "econ"
    assert domains["user_domain"]["sources"][0]["id"] == "u_1"
    assert "user_domain" in {d["id"] for d in list_catalog_domains(user_dir)}


def test_user_layer_disable(tmp_path: Path) -> None:
    overlay = """
[[domain]]
id = "chips_packaging"
enabled = false
"""
    user_dir = _user_dir(tmp_path, "disable.toml", overlay)
    ids = {d["id"] for d in list_catalog_domains(user_dir)}
    assert "chips_packaging" not in ids
    assert "clinical_medicine" in ids, "其余领域不受影响"


def test_bad_user_file_fail_soft(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    _user_dir(tmp_path, "broken.toml", "this is not [[valid toml")
    with caplog.at_level("WARNING", logger="mica.catalog"):
        domains = load_catalog(tmp_path / "catalog.d")
    assert len(domains) >= 20, "坏文件应只跳过自身，内置目录照常服务"
    assert any("broken.toml" in r.message for r in caplog.records)


def test_invalid_source_fields_rejected(tmp_path: Path) -> None:
    overlay = """
[[domain]]
id = "security"
name = "信息安全"
aliases = ["安全"]
[[domain.sources]]
id = "bad-scheme"
title = "x"
url = "file:///etc/passwd"
adapter = "rss"
interval_hours = 24
kind = "blog"
tier = "authority"
reason = "r"
[[domain.sources]]
id = "bad-adapter"
title = "y"
url = "https://ok.example.com/rss"
adapter = "nope"
interval_hours = 24
kind = "blog"
tier = "authority"
reason = "r"
[[domain.sources]]
id = "bad-interval"
title = "z"
url = "https://ok.example.com/rss2"
adapter = "rss"
interval_hours = 9999
kind = "blog"
tier = "authority"
reason = "r"
"""
    user_dir = _user_dir(tmp_path, "invalid.toml", overlay)
    sec = next(d for d in load_catalog(user_dir) if d["id"] == "security")
    ids = {s["id"] for s in sec["sources"]}
    assert not ids & {"bad-scheme", "bad-adapter", "bad-interval"}, "非法字段源应逐条拒绝"


def test_key_provider_flow(tmp_path: Path) -> None:
    overlay = """
[[domain]]
id = "security"
name = "信息安全"
aliases = ["安全"]
[[domain.sources]]
id = "paid-search"
title = "定向搜索"
url = "https://api.tavily.com/search?q=threat+intel&topic=news"
adapter = "tavily_search"
interval_hours = 24
kind = "search"
tier = "search"
key_provider = "tavily"
reason = "需 Key 的可选追踪"
"""
    user_dir = _user_dir(tmp_path, "keys.toml", overlay)
    r = match_catalog_for_domains(["安全"], user_dir=user_dir)
    paid = next(s for s in r["sources"] if s["id"].endswith("paid-search") or s["title"] == "定向搜索")
    assert paid["requires_search_key"] is True
    assert paid["key_configured"] is None and paid["selected"] is False
    r2 = match_catalog_for_domains(["安全"], user_dir=user_dir, key_status=lambda p: p == "tavily")
    paid2 = next(s for s in r2["sources"] if s["title"] == "定向搜索")
    assert paid2["key_configured"] is True and paid2["selected"] is True


def test_key_provider_must_be_known(tmp_path: Path) -> None:
    overlay = """
[[domain]]
id = "security"
name = "信息安全"
aliases = ["安全"]
[[domain.sources]]
id = "bad-key"
title = "x"
url = "https://api.example.com/search"
adapter = "tavily_search"
interval_hours = 24
kind = "search"
tier = "search"
key_provider = "bogus_provider"
reason = "r"
"""
    user_dir = _user_dir(tmp_path, "badkey.toml", overlay)
    sec = next(d for d in load_catalog(user_dir) if d["id"] == "security")
    assert all(s["id"] != "bad-key" for s in sec["sources"])


def test_unknown_domain_fallback_prefers_academic(tmp_path: Path) -> None:
    r = match_catalog_for_domains(["凝聚态物理"])
    oa = r["sources"][0]
    assert oa["adapter"] == "openalex" and oa["selected"] is True
    assert oa["tier"] == "primary" and oa["source_kind"] == "topic"
    google = next(s for s in r["sources"] if s["provider"] == "Google 新闻")
    assert google["selected"] is False and "query_disclosure" in google
    assert "凝聚态物理" in r["preset_keywords"]

    med = match_catalog_for_domains(["肿瘤免疫"])
    adapters = [s["adapter"] for s in med["sources"]]
    assert "openalex" in adapters and "pubmed_eutils" in adapters


def test_tags_not_leaked_to_collection_filter_and_vendor_unselected() -> None:
    res = match_catalog_for_domains(["信息安全", "网络与互连"])
    for s in res["sources"]:
        if s["origin"] == "builtin_catalog":
            assert s["keywords"] == [], "内置源展示标签 tags 不得泄漏进采集硬过滤 keywords"
    cisco = next(s for s in res["sources"] if s["title"].startswith("Cisco"))
    assert cisco["tier"] == "vendor" and cisco["selected"] is False
    assert match_catalog_for_domains(["AI 工程学"])["matched_catalog_ids"] == ["llm_systems"]


def test_mtime_cache_reload(tmp_path: Path) -> None:
    user_dir = _user_dir(tmp_path, "v1.toml", """
[[domain]]
id = "user_domain"
name = "领域甲"
parent = "econ"
aliases = ["甲"]
""")
    assert "user_domain" in {d["id"] for d in load_catalog(user_dir)}
    p = user_dir / "v1.toml"
    time.sleep(0.01)
    p.write_text(p.read_text(encoding="utf-8").replace("领域甲", "领域乙"), encoding="utf-8")
    domains = load_catalog(user_dir)
    assert "领域乙" in {d["name"] for d in domains}


def test_professional_gate_report() -> None:
    """内置主题须有两个公开发表场所，另报告课题流与解读源缺口。"""
    gaps: dict[str, list[str]] = {}
    for d in load_catalog():
        sources = [s for s in d["sources"] if not s.get("key_provider")]
        venue_urls = {
            s["url"] for s in sources
            if s["tier"] == "primary" and s["kind"] in catalog.VENUE_KINDS
        }
        checks = {
            "topic": any(s["tier"] == "primary" and s["kind"] in ("topic", "preprint") for s in sources),
            "primary": len(venue_urls) >= 2,
            "authority": any(s["tier"] == "authority" for s in sources),
        }
        missing = [k for k, ok in checks.items() if not ok]
        if missing:
            gaps[d["id"]] = missing
    print(f"\n目录缺口: {gaps}")
    missing_venues = [domain for domain, missing in gaps.items() if "primary" in missing]
    assert not missing_venues, f"公开期刊或会议少于两处: {missing_venues}"


def test_official_packs_and_roles_loaded() -> None:
    domains = {d["id"]: d for d in load_catalog()}
    assert "cn_stocks_markets" in domains
    assert "cn_law_practice" in domains
    # Verify sparse enhancement appended without wiping builtin keywords
    assert "人民银行" in domains["econ_macro"]["keywords"]
    assert "最高人民法院" in domains["cn_law_practice"]["keywords"]

    roles = {r["id"]: r for r in catalog.list_catalog_roles()}
    assert len(roles) >= 12
    for rid in ("llm", "cn_investor", "cn_lawyer", "founder"):
        assert rid in roles
        assert roles[rid]["topics"]


def test_cross_layer_sparse_merge_preserves_builtin_lists(tmp_path: Path) -> None:
    builtin_macro = next(d for d in load_catalog() if d["id"] == "econ_macro")
    builtin_aliases = set(builtin_macro["aliases"])
    builtin_keywords = set(builtin_macro["keywords"])

    user_dir = _user_dir(tmp_path, "extra-macro.toml", """
[[domain]]
id = "econ_macro"
aliases = ["自定义宏观别名"]
keywords = ["特别国债"]
""")
    merged = next(d for d in load_catalog(user_dir) if d["id"] == "econ_macro")
    assert builtin_aliases <= set(merged["aliases"]), "跨层稀疏片段不得清空内置别名"
    assert "自定义宏观别名" in merged["aliases"]
    assert builtin_keywords <= set(merged["keywords"]), "跨层稀疏片段不得清空内置关键词"
    assert "特别国债" in merged["keywords"]


def test_user_pack_adds_custom_category_and_role_zero_code(tmp_path: Path) -> None:
    user_dir = _user_dir(tmp_path, "custom-vertical.toml", """
[pack]
id = "patent-pack"
name = "专利实务包"
version = "1.2.0"

[[category]]
id = "ip_custom"
label = "知识产权与专利"

[[role]]
id = "patent_agent"
occupation = "专利代理师"
short_name = "专利代理"
goal = "追踪专利无效宣告与标准必要专利案例"
depth = "expert"
topics = ["patent_sep"]
focus = "SEP 与无效案例"
terms = ["SEP", "FRAND"]
avoid_terms = ["软文"]
evidence = "primary"

[[domain]]
id = "patent_sep"
name = "标准必要专利"
parent = "ip_custom"
aliases = ["SEP专利", "专利无效"]
[[domain.sources]]
id = "sep-oa"
title = "OpenAlex SEP"
url = "https://api.openalex.org/works?search=standard+essential+patent&per-page=5"
adapter = "openalex"
interval_hours = 24
kind = "topic"
tier = "primary"
reason = "测试自定义大类与角色即插即用"
""")
    listed = {d["id"]: d for d in list_catalog_domains(user_dir)}
    assert listed["patent_sep"]["parent"] == "ip_custom"
    assert listed["patent_sep"]["parent_label"] == "知识产权与专利"
    roles = {r["id"]: r for r in catalog.list_catalog_roles(user_dir)}
    assert "patent_agent" in roles
    assert roles["patent_agent"]["topics"] == [["patent_sep", "标准必要专利"]]
