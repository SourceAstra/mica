"""v0.1.9 + v3.2 发布前 11 项实证 Bug 与 Win32 财经包选择器永久回归测试。"""

from __future__ import annotations

import re
import threading
import tomllib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mica.knowledge import delivery as delivery_mod
from mica.knowledge.domain_policy import (
    DEFAULT_DOMAIN_POLICY,
    merge_policy_dicts,
    normalize_domain_policy,
    policy_for,
)
from mica.knowledge.screening_rules import evaluate_l1_verdict
from mica.knowledge.sources import DomainBranchStore, SourceStore
from mica.knowledge.web_capture import _vet_request
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.packs import catalog
from mica.packs.codec import assert_no_forbidden_keys, assert_safe_text, render_pack_toml
from mica.packs.store import PackStore


def test_bug1_custom_domain_toml_roundtrip_preserved(tmp_path: Path):
    """Bug #1: 导出自定义领域为 TOML 再安装到 catalog.d 时不得因 aliases 去重而被静默丢弃。"""
    pack = {
        "schema_version": 2,
        "name": "Quant Pack",
        "sources": [{
            "title": "Quant Blog",
            "domain": "量化交易",
            "url": "https://example.com/quant.xml",
            "adapter": "rss",
            "interval_hours": 24,
        }],
    }
    toml_text = render_pack_toml(pack)
    cat_dir = tmp_path / "catalog.d"
    cat_dir.mkdir()
    (cat_dir / "quant-pack.toml").write_text(toml_text, encoding="utf-8")

    bundle = catalog.load_catalog_bundle(cat_dir)
    found = [d for d in bundle["domains"] if d["name"] == "量化交易"]
    assert len(found) == 1
    assert len(found[0]["sources"]) == 1


def test_bug2_pack_policy_scalars_not_wiped_by_default_shared_policy():
    """Bug #2: 合并 Layer 1 知识包策略与默认 shared.policy 时，默认标量不得覆盖知识包声明值。"""
    pack_pol = {
        "min_relevance": 3.8,
        "min_depth": 3,
        "min_excerpt_chars": 120,
        "positive_gate_mode": "all",
        "academic_engine": "pubmed",
    }
    merged = merge_policy_dicts(pack_pol, DEFAULT_DOMAIN_POLICY, explicit_override=False)
    assert merged["min_relevance"] == 3.8
    assert merged["min_depth"] == 3
    assert merged["min_excerpt_chars"] == 120
    assert merged["positive_gate_mode"] == "all"
    assert merged["academic_engine"] == "pubmed"

    # 但若用户显式把 shared 改成了非默认值（或领域级 explicit_override=True），仍以用户为准
    user_shared = {**DEFAULT_DOMAIN_POLICY, "min_relevance": 4.2}
    merged_user = merge_policy_dicts(pack_pol, user_shared, explicit_override=False)
    assert merged_user["min_relevance"] == 4.2
    merged_override = merge_policy_dicts(pack_pol, {"min_relevance": 3.0}, explicit_override=True)
    assert merged_override["min_relevance"] == 3.0


def test_bug3_export_forbidden_keys_only_checks_dict_keys():
    """Bug #3: 脱敏校验只查字典键名，不得误杀含 token/secret/password 的合法关键词或标题。"""
    assert_no_forbidden_keys({
        "name": "LLM Infra Pack",
        "domains": [{"name": "Token Optimization", "branches": ["token", "secret"]}],
        "sources": [{"title": "vLLM KV Cache", "keywords": ["token", "secret", "password"]}],
    })
    with pytest.raises(WorkspaceError) as exc:
        assert_no_forbidden_keys({"name": "Leak", "nested": {"api_key": "sk-123"}})
    assert exc.value.status == 500


def test_bug4_discovery_screen_pending_sql_selects_source_locked():
    """Bug #4: discovery._screen_pending SQL 必须查出 s.locked AS source_locked，让锁定源路径豁免生效。"""
    disc_src = (Path(__file__).resolve().parents[1] / "mica" / "knowledge" / "discovery.py").read_text(encoding="utf-8")
    sql_block = disc_src[disc_src.index("WITH pending AS ("):disc_src.index("ORDER BY previous_attempt")]
    assert "s.locked AS source_locked" in sql_block

    row = {
        "id": "c1",
        "title": "Official Pricing & Spec Update",
        "url": "https://example.org/pricing/2026",
        "excerpt": "Detailed spec.",
        "domain": "大模型与推理系统",
        "adapter": "rss",
        "source_config_json": "{}",
        "source_locked": 1,
    }
    verdict, _ = evaluate_l1_verdict(row, {"policy": DEFAULT_DOMAIN_POLICY})
    assert verdict is None


def test_bug5_user_catalog_policy_visible_and_cache_isolated(tmp_path: Path):
    """Bug #5: 用户扩展包中的 [domain.policy] 必须能被 policy_for() 读到，且分目录缓存不互相踩踏。"""
    cat_dir = tmp_path / "catalog.d"
    cat_dir.mkdir()
    (cat_dir / "custom-pol.toml").write_text(
        '[pack]\nid = "custom-pol"\nname = "Custom Pol"\nversion = "1.0.0"\n\n'
        '[[domain]]\nid = "custom_bio_test"\nname = "自定义生物测试"\nparent = "life"\naliases = ["CustomBioTest"]\n\n'
        '[domain.policy]\nblocked_domains = ["evil-custom-pack.example"]\n',
        encoding="utf-8",
    )
    bundle_user = catalog.load_catalog_bundle(cat_dir)
    assert any(d["id"] == "custom_bio_test" for d in bundle_user["domains"])
    # 即使中间查了一次内置目录（user_dir=None），也不能擦除用户目录基线
    _ = catalog.load_catalog_bundle(None)
    eff = policy_for({"value": {"policy": DEFAULT_DOMAIN_POLICY}}, "自定义生物测试")
    assert "evil-custom-pack.example" in ((eff.get("policy") or {}).get("blocked_domains") or [])


def test_bug6_vet_request_blocks_file_scheme_and_handles_dead_cdp():
    """Bug #6: _vet_request 必须拦截 file:// 等非 HTTP 协议，且 CDP 断连时不得在后台线程抛未捕获异常。"""
    sent: list[tuple[str, dict]] = []
    fake_cdp = MagicMock()
    fake_cdp.send.side_effect = lambda m, v, session=None: sent.append((m, v))
    for bad_url in ("file:///etc/passwd", "chrome://settings", "ftp://example.com/a"):
        sent.clear()
        _vet_request(fake_cdp, "s1", {"params": {"requestId": "r1", "request": {"url": bad_url}}}, set(), threading.Lock())
        assert sent[0][0] == "Fetch.failRequest", f"Expected block for {bad_url}"

    dead_cdp = MagicMock()
    dead_cdp.send.side_effect = WorkspaceError("内嵌浏览器连接已断开", 502)
    # 断连时不应抛出未捕获异常
    _vet_request(dead_cdp, "s1", {"params": {"requestId": "r2", "request": {"url": "http://127.0.0.1/x"}}}, set(), threading.Lock())


def test_bug7_pack_store_handles_null_interval_bool_age_and_str_domains(tmp_path: Path):
    """Bug #7: PackStore 导入非标 JSON 字段不得 500，bool 不得被当成 int。"""
    ws = WorkspaceStore(tmp_path)
    ws.open()
    ss = SourceStore(ws)
    ss.open()
    bs = DomainBranchStore(ws)
    bs.open()
    ps = PackStore(ws, ss, bs)

    # interval_hours: None -> 默认 24
    p1 = ps.preview_import({
        "schema_version": 2,
        "name": "NullInt",
        "sources": [{"title": "T", "domain": "AI", "url": "https://example.com/a.xml", "interval_hours": None}],
    })
    assert p1["add_sources"][0]["interval_hours"] == 24

    # interval_hours: "24h" -> 422（非 500）
    with pytest.raises(WorkspaceError) as exc:
        ps.preview_import({
            "schema_version": 2,
            "name": "StrInt",
            "sources": [{"title": "T", "domain": "AI", "url": "https://example.com/b.xml", "interval_hours": "24h"}],
        })
    assert exc.value.status == 422

    # max_age_days: True -> 忽略，不得存为 True
    p2 = ps.preview_import({
        "schema_version": 2,
        "name": "BoolAge",
        "sources": [{"title": "T", "domain": "AI", "url": "https://example.com/c.xml", "max_age_days": True}],
    })
    assert "max_age_days" not in p2["add_sources"][0]

    # domains: ["AI"] -> 不得 AttributeError
    res = ps.apply_import(
        {"schema_version": 2, "name": "StrDom", "domains": ["AI"], "sources": []},
        confirm=True, install_catalog=False, sync_sources=True,
    )
    assert res["applied"] is True


def test_bug8_normalize_domain_policy_preserves_dedup_and_audit_weights():
    """Bug #8: normalize_domain_policy 必须保留合法的 dedup_threshold 与 audit_weights。"""
    norm = normalize_domain_policy({
        "dedup_threshold": 0.91,
        "audit_weights": {"accuracy": 40, "rigor": 20, "depth": 20, "clarity": 20},
    })
    assert norm["dedup_threshold"] == 0.91
    assert norm["audit_weights"] == {"accuracy": 40, "rigor": 20, "depth": 20, "clarity": 20}


def test_bug9_assert_safe_text_allows_benign_tech_words_blocks_code_exec():
    """Bug #9: 允许标题含 subprocess 的正常技术包，仍拦截真实代码执行调用。"""
    assert_safe_text('[[domain.sources]]\ntitle = "Python subprocess & asyncio deep dive"\nurl = "https://example.com/rss"\n')
    for bad in ('subprocess.run(["sh"])', '__import__("os")', 'os.system("id")', 'eval("1+1")'):
        with pytest.raises(WorkspaceError) as exc:
            assert_safe_text(bad)
        assert exc.value.status == 403


def test_bug11_delivery_quiet_hours_empty_string_and_dynamic_port(monkeypatch):
    """Bug #11: 空静默时段不得全天误判，外部通知回链支持 MICA_PORT。"""
    DelivCls = next(v for v in vars(delivery_mod).values() if isinstance(v, type) and hasattr(v, "_in_quiet_hours"))
    assert DelivCls._in_quiet_hours({"quiet_start": "", "quiet_end": "23:59"}) is False
    assert DelivCls._in_quiet_hours({"quiet_start": None, "quiet_end": "08:00"}) is False

    deliv_src = (Path(__file__).resolve().parents[1] / "mica" / "knowledge" / "delivery.py").read_text(encoding="utf-8")
    assert 'os.environ.get("MICA_PORT")' in deliv_src


def test_win32_finance_pack_all_11_sources_loaded_and_soupsieve4_safe():
    """Win32 验收问题 #1: 财经包全部 11 条源须完整加载，且所有内置包不得在 :has() 内使用复杂后代选择器。"""
    fin_packs = [p for p in catalog.inspect_builtin_packs() if p["pack_id"] == "cn-finance-stocks"]
    assert len(fin_packs) == 1
    assert fin_packs[0]["ok"] is True
    assert fin_packs[0]["errors"] == []
    assert fin_packs[0]["source_count"] == 11

    # 静态门禁：禁止所有内置 TOML 在 :has(...) 内写带空格的复杂后代选择器（SoupSieve 4.1.4 默认拒绝）
    has_descendant_re = re.compile(r":has\([^)]*[a-zA-Z0-9_\-\]\*]\s+[a-zA-Z0-9_\-\.#\*\[]")
    for toml_file in sorted((catalog.BUILTIN_DIR).rglob("*.toml")):
        data = tomllib.loads(toml_file.read_text(encoding="utf-8"))
        for dom in data.get("domain") or []:
            for src in dom.get("sources") or []:
                wl = src.get("web_list")
                if not isinstance(wl, dict):
                    continue
                for k, v in wl.items():
                    if isinstance(v, str):
                        assert not has_descendant_re.search(v), (
                            f"{toml_file.name} {src.get('id')} web_list.{k}={v!r} "
                            f"contains complex descendant inside :has() (rejected by SoupSieve 4.1.4)"
                        )


def test_bug13_studio_output_unique_title_create_and_rename(tmp_path: Path):
    """Bug #13: 创作区禁止创建或重命名为同名文章（空标题自动递增后缀，同 request_id 仍幂等）。"""
    ws = WorkspaceStore(tmp_path)
    ws.open()
    profile = {
        "revision_id": "rev-1",
        "profile": {
            "task_title": "Test",
            "goal": "Goal",
            "occupation": "Engineer",
            "domains": ["AI"],
            "depth": "practical",
            "languages": ["zh"],
            "task_question": "",
            "private_constraints": "",
        },
    }

    # 1. 创建第一篇显式标题文章
    first = ws.create_output(
        kind="creation_studio",
        title="CXL 3.0 内存池化架构分析",
        source_id=None,
        request_id="req-1",
        task_profile=profile,
    )
    assert first["output"]["title"] == "CXL 3.0 内存池化架构分析"

    # 2. 同 request_id 幂等重试仍然成功
    retry = ws.create_output(
        kind="creation_studio",
        title="CXL 3.0 内存池化架构分析",
        source_id=None,
        request_id="req-1",
        task_profile=profile,
    )
    assert retry["output"]["id"] == first["output"]["id"]

    # 3. 新 request_id + 同名（含大小写/多余空格差异）直接 409 拒绝
    with pytest.raises(WorkspaceError) as exc:
        ws.create_output(
            kind="creation_studio",
            title="  cxl  3.0 内存池化架构分析 ",
            source_id=None,
            request_id="req-2",
            task_profile=profile,
        )
    assert exc.value.status == 409

    # 4. 空标题（走默认标题）连续创建两篇时自动加 (2) 后缀
    blank1 = ws.create_output(
        kind="creation_studio",
        title="",
        source_id=None,
        request_id="req-blank-1",
        task_profile=profile,
    )
    blank2 = ws.create_output(
        kind="creation_studio",
        title="",
        source_id=None,
        request_id="req-blank-2",
        task_profile=profile,
    )
    assert blank2["output"]["title"] == f"{blank1['output']['title']} (2)"

    # 5. 保存自身原标题正常，但重命名为另一篇已有文章标题时 409 拒绝
    updated = ws.update_output(
        blank2["output"]["id"],
        revision_id=blank2["output"]["revision_id"],
        title=blank2["output"]["title"],
        body="# updated body\n",
    )
    assert updated["output"]["title"] == blank2["output"]["title"]

    with pytest.raises(WorkspaceError) as exc2:
        ws.update_output(
            blank2["output"]["id"],
            revision_id=updated["output"]["revision_id"],
            title="CXL 3.0 内存池化架构分析",
            body="# conflict\n",
        )
    assert exc2.value.status == 409


def test_bug14_preview_import_rejects_incomplete_pack_before_apply(tmp_path: Path):
    """Bug #14: 缺字段的 TOML 知识包必须在 preview_import 阶段直接返回 422，不得放行到「确认添加」。"""
    from mica.packs.codec import parse_pack_text

    ws = WorkspaceStore(tmp_path)
    ws.open()
    ss = SourceStore(ws)
    ss.open()
    bs = DomainBranchStore(ws)
    bs.open()
    ps = PackStore(ws, ss, bs)

    # 缺少 id / aliases 的残缺 [[domain]] TOML 包
    bad_toml = '[pack]\nid = "broken-pack"\nname = "残缺包"\n\n[[domain]]\nname = "缺ID领域"\n'
    pack, raw_toml = parse_pack_text(bad_toml, filename="broken-pack.toml")
    with pytest.raises(WorkspaceError) as exc:
        ps.preview_import(pack, raw_toml=raw_toml)
    assert exc.value.status == 422
    assert not (tmp_path / "catalog.d" / "broken-pack.toml").exists()

    # 缺少 goal / focus 的残缺 [[role]] TOML 包
    bad_role_toml = '[pack]\nid = "broken-role"\nname = "残缺角色包"\n\n[[role]]\nid = "r1"\noccupation = "测试"\n'
    pack2, raw_toml2 = parse_pack_text(bad_role_toml, filename="broken-role.toml")
    with pytest.raises(WorkspaceError) as exc2:
        ps.preview_import(pack2, raw_toml=raw_toml2)
    assert exc2.value.status == 422
    assert not (tmp_path / "catalog.d" / "broken-role.toml").exists()
