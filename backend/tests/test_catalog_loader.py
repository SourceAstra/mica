"""目录配置化加载器：双层合并语义、fail-soft、密钥引用、别名唯一性与兜底规则。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge import catalog
from mica.knowledge.catalog import (
    BUILTIN_DIR,
    KINDS,
    TIERS,
    load_catalog,
    list_catalog_domains,
    match_catalog_for_domains,
)


@pytest.fixture(autouse=True)
def _reset_cache():
    catalog._CACHE["key"] = None
    catalog._CACHE["domains"] = []
    catalog._CACHE.pop("user_dir", None)
    yield
    catalog._CACHE["key"] = None
    catalog._CACHE["domains"] = []
    catalog._CACHE.pop("user_dir", None)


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
id_note = "同层重复应被跳过"
title = "不该生效"
[[domain]]
id = "user_domain"
name = "用户自建领域"
parent = "econ"
aliases = ["自定义学"]
[[domain.sources]]
id = "u1"
title = "U1"
url = "https://example.org/u1.xml"
adapter = "rss"
interval_hours = 24
kind = "topic"
tier = "primary"
reason = "r"
"""
    user_dir = _user_dir(tmp_path, "overlay.toml", overlay)
    domains = {d["id"]: d for d in load_catalog(user_dir)}
    sec = domains["security"]
    sec_ids = [s["id"] for s in sec["sources"]]
    assert "user-extra" in sec_ids and "krebs" in sec_ids
    krebs = next(s for s in sec["sources"] if s["id"] == "krebs")
    assert krebs["url"] == "https://example.com/krebs.xml", "同 id 源应被用户层整体替换"
    assert any(s["id"] not in ("user-extra", "krebs") for s in sec["sources"]), "内置其余源应保留"
    assert "安全圈" in sec["aliases"], "用户层别名应并入"
    assert "自定义学" not in sec["aliases"]
    assert domains["user_domain"]["parent"] == "econ"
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
    arxiv = r["sources"][0]
    assert arxiv["adapter"] == "academic_arxiv" and arxiv["selected"] is True
    assert arxiv["tier"] == "primary" and arxiv["source_kind"] == "topic"
    google = next(s for s in r["sources"] if s["provider"] == "Google 新闻")
    assert google["selected"] is False and "query_disclosure" in google
    assert "凝聚态物理" in r["preset_keywords"]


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
    """专业性门禁（warn-only 路线图指标）：逐领域给出缺口，不阻塞加载。

    课题级骨干 = kind ∈ {topic, preprint} 且 tier=primary（arXiv 类目流即课题骨干）。
    断言冻结 v1 基线缺口集：收窄缺口后请有意更新此集合。
    """
    gaps: dict[str, list[str]] = {}
    for d in load_catalog():
        if d["parent"] == "humanities":
            continue
        checks = {
            "topic": sum(1 for s in d["sources"]
                         if s["tier"] == "primary" and s["kind"] in ("topic", "preprint")),
            "primary": sum(1 for s in d["sources"]
                           if s["tier"] == "primary" and s["kind"] in ("journal_toc", "preprint", "proceedings", "working_paper")),
            "authority": sum(1 for s in d["sources"] if s["tier"] == "authority"),
            "non_vendor": sum(1 for s in d["sources"] if s["tier"] not in ("vendor", "search")),
        }
        missing = [k for k, v in checks.items() if v == 0]
        if missing:
            gaps[d["id"]] = missing
    print(f"\n门禁缺口（v1 基线）: {gaps}")
    assert set(gaps) == {
        "econ_macro", "investing_quant", "energy_storage", "law_regulation",
        "tech_policy_ai", "clinical_medicine", "bio_life", "neuro_cognitive",
        "physics_astronomy", "mathematics", "chem_materials", "earth_environment",
        "quant_computing",
    }, "门禁缺口与 v1 基线不符：缺口收窄（好消息）或扩大（坏消息）都请复核此集合"
