"""知识包编解码、单一入口安装升级卸载、脱敏安全校验与远程 URL 拉取测试。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge.sources import DomainBranchStore, SourceStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.packs import catalog
from mica.packs.codec import parse_pack_text
from mica.packs.store import PackStore


@pytest.fixture(autouse=True)
def _reset_catalog_cache():
    catalog.clear_catalog_cache()
    yield
    catalog.clear_catalog_cache()


def _make_pack_store(tmp_path: Path) -> tuple[PackStore, SourceStore, WorkspaceStore]:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    sources = SourceStore(ws)
    sources.open()
    branches = DomainBranchStore(ws)
    branches.open()
    return PackStore(ws, sources, branches), sources, ws


def test_export_three_formats_and_roundtrip_toml_json_opml(tmp_path: Path) -> None:
    store, sources, _ = _make_pack_store(tmp_path)
    sources.add(
        title="证券时报 · 公司与A股",
        domain="A股与国内资本市场",
        url="https://www.stcn.com/article/list/gs.html",
        adapter="web",
        interval_hours=6,
        tier="authority",
        source_kind="news",
        keywords=["回购", "财报"],
        web_list={
            "item_selector": "div.content",
            "link_selector": "div.tt a",
            "title_selector": "div.tt a",
            "url_path_prefix": "/article/detail/",
        },
    )
    sources.add(
        title="36氪 · 商业与产业资本",
        domain="A股与国内资本市场",
        url="https://36kr.com/feed",
        adapter="rss",
        interval_hours=12,
        tier="authority",
        source_kind="news",
    )

    # 1. TOML export (smart sparse for builtin domain cn_stocks_markets)
    exp_toml = store.export_pack(name="我的A股配置包", domains=["A股与国内资本市场"], fmt="toml")
    assert exp_toml["format"] == "toml"
    assert exp_toml["filename"].endswith(".toml")
    assert "[pack]" in exp_toml["content"]
    assert 'id = "cn_stocks_markets"' in exp_toml["content"]
    assert "[domain.sources.web_list]" in exp_toml["content"]
    parsed_toml, raw_toml = parse_pack_text(exp_toml["content"], filename=exp_toml["filename"])
    assert raw_toml is not None
    assert len(parsed_toml["sources"]) == 2
    by_url = {s["url"]: s for s in parsed_toml["sources"]}
    assert by_url["https://www.stcn.com/article/list/gs.html"]["web_list"]["url_path_prefix"] == "/article/detail/"

    # 2. JSON export (lossless metadata)
    exp_json = store.export_pack(name="我的A股配置包", domains=["A股与国内资本市场"], fmt="json")
    assert exp_json["format"] == "json"
    stcn_json = next(s for s in exp_json["pack"]["sources"] if "stcn.com" in s["url"])
    assert stcn_json["tier"] == "authority"
    assert stcn_json["keywords"] == ["回购", "财报"]

    # 3. OPML export (RSS only) + roundtrip parse
    exp_opml = store.export_pack(name="我的A股RSS", domains=["A股与国内资本市场"], fmt="opml")
    assert "<opml" in exp_opml["content"]
    assert "https://36kr.com/feed" in exp_opml["content"]
    assert "stcn.com" not in exp_opml["content"]  # non-RSS omitted in OPML
    parsed_opml, opml_raw = parse_pack_text(exp_opml["content"], filename="feeds.opml")
    assert opml_raw is None
    assert parsed_opml["source_format"] == "opml"
    assert len(parsed_opml["sources"]) == 1
    assert parsed_opml["sources"][0]["domain"] == "A股与国内资本市场"


def test_single_entry_install_upgrade_uninstall_and_locked_protection(tmp_path: Path) -> None:
    store, sources, _ = _make_pack_store(tmp_path)
    # Pre-add one locked source
    sources.add(
        title="本地锁定源",
        domain="量化测试",
        url="https://example.com/locked.xml",
        adapter="rss",
        interval_hours=24,
        locked=True,
    )

    pack_v1 = """
[pack]
id = "quant-demo"
name = "量化实测包"
version = "1.0.0"

[[role]]
id = "quant_user"
occupation = "量化研究员"
short_name = "量化研究"
goal = "跟踪因子研究"
depth = "expert"
topics = ["quant_demo_dom"]
focus = "因子与回测"
terms = ["alpha"]
avoid_terms = ["喊单"]
evidence = "primary"

[[domain]]
id = "quant_demo_dom"
name = "量化测试"
parent = "econ"
aliases = ["量化测试主题"]

[[domain.sources]]
id = "s-locked"
title = "试图覆盖锁定源"
url = "https://example.com/locked.xml"
adapter = "rss"
interval_hours = 12
kind = "news"
tier = "authority"
reason = "测试锁定保护"

[[domain.sources]]
id = "s-new-1"
title = "新增源1"
url = "https://example.com/new1.xml"
adapter = "rss"
interval_hours = 12
kind = "news"
tier = "authority"
reason = "测试新增"
"""
    pack, raw_toml = parse_pack_text(pack_v1, filename="quant-demo.toml")
    preview = store.preview_import(pack, raw_toml=raw_toml)
    assert preview["pack_id"] == "quant-demo"
    assert preview["can_install_catalog"] is True
    assert preview["existing_installed"] is None
    assert len(preview["add_sources"]) == 1
    assert len(preview["locked_conflicts"]) == 1

    res = store.apply_import(pack, confirm=True, install_catalog=True, sync_sources=True, raw_toml=raw_toml)
    assert res["installed_catalog"]["filename"] == "quant-demo.toml"
    assert res["added_sources"] == 1
    assert res["preserved_locked"] == 1

    # Role & domain immediately hot-reloaded into catalog
    assert "quant_demo_dom" in {d["id"] for d in catalog.load_catalog(store.user_catalog_dir)}
    assert "quant_user" in {r["id"] for r in catalog.list_catalog_roles(store.user_catalog_dir)}

    # Upgrade to v1.1.0 with same pack_id
    pack_v2 = pack_v1.replace('version = "1.0.0"', 'version = "1.1.0"') + """
[[domain.sources]]
id = "s-new-2"
title = "新增源2"
url = "https://example.com/new2.xml"
adapter = "rss"
interval_hours = 24
kind = "blog"
tier = "authority"
reason = "v1.1 新增"
"""
    p2, raw2 = parse_pack_text(pack_v2, filename="anything.toml")
    prev2 = store.preview_import(p2, raw_toml=raw2)
    assert prev2["existing_installed"]["version"] == "1.0.0"
    assert len(prev2["add_sources"]) == 1
    res2 = store.apply_import(p2, confirm=True, install_catalog=True, sync_sources=True, raw_toml=raw2)
    assert res2["installed_catalog"]["version"] == "1.1.0"
    assert res2["added_sources"] == 1

    # Uninstall removes catalog file but preserves already-synced sources
    installed = store.list_installed_packs()["packs"]
    assert len(installed) == 1 and installed[0]["version"] == "1.1.0"
    store.uninstall_pack("quant-demo.toml")
    listed = store.list_installed_packs()
    assert listed["packs"] == []
    builtin_ids = {p["pack_id"] for p in listed["builtin_packs"]}
    assert {"cn-finance-stocks", "cn-law-practice"}.issubset(builtin_ids)
    assert all(p["removable"] is False and p["source"] == "builtin" for p in listed["builtin_packs"])
    raw_fin = store.read_pack_text("builtin", "cn_finance_stocks.toml")
    assert "cn-finance-stocks" in raw_fin["content"]
    fin_pack, fin_toml = parse_pack_text(raw_fin["content"], filename=raw_fin["filename"])
    fin_prev = store.preview_import(fin_pack, raw_toml=fin_toml)
    assert fin_prev["is_builtin"] is True and fin_prev["can_install_catalog"] is False
    assert len(sources.list()) == 3  # locked + new1 + new2 preserved


def test_opml_tolerates_invalid_urls_and_rejects_secrets(tmp_path: Path) -> None:
    store, _, _ = _make_pack_store(tmp_path)
    opml = """<?xml version="1.0" encoding="UTF-8"?>
<opml version="2.0">
  <head><title>Mixed Feeds</title></head>
  <body>
    <outline text="财经">
      <outline type="rss" text="Valid" xmlUrl="https://example.com/ok.xml" />
      <outline type="rss" text="LocalSSRF" xmlUrl="http://127.0.0.1/secret.xml" />
    </outline>
  </body>
</opml>"""
    pack, _ = parse_pack_text(opml, filename="mixed.opml")
    preview = store.preview_import(pack)
    assert preview["can_install_catalog"] is False
    assert len(preview["add_sources"]) == 1
    assert len(preview["skipped_sources"]) == 1

    # Reject plaintext secret in TOML
    with pytest.raises(WorkspaceError):
        parse_pack_text('[pack]\nid="bad"\napi_key = "sk-12345"\n', filename="bad.toml")

    # Reject path traversal on uninstall
    with pytest.raises(WorkspaceError):
        store.uninstall_pack("../evil.toml")
