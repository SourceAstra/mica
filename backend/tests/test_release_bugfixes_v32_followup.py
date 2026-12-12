"""三项验收跟进 Bug 的永久回归测试：
1. 无模型 + 默认 zh-CN 时英文源展示原文卡片（不卡死 0 卡）。
2. 企业微信加密附件依赖 cryptography 在 pyproject.toml 与 build.sh 全平台声明。
3. 工作区备份/校验/恢复（v2）完整包含自装知识包 catalog.d/ 与工坊配图 figures/，且兼容旧 v1 并拦截非法路径。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tomllib
import zipfile
from pathlib import Path

import pytest


def test_followup1_keyless_default_zh_cn_shows_english_source_cards():
    """无模型 + 默认 zh-CN 时，通过规则筛选的英文源应以原文卡片展示并明确标注未翻译，而不是 0 卡卡死在 pending。"""
    from mica.knowledge.intelligence import _source_brief, preprocess_batch

    en_title = "Rust 1.86 Release: Trait Upcasting and Faster Incremental Builds"
    en_excerpt = (
        "The Rust team announces Rust 1.86 with stabilized trait upcasting, "
        "improved incremental compilation benchmarks, and updated Cargo diagnostics for workspaces."
    )
    zh_title = "国产算力集群推理框架发布 2.0 版本"
    zh_excerpt = "新版本针对长上下文 KV Cache 压缩与异构通信调度做了系统优化，实测首字延迟下降 32%。"

    assert _source_brief(en_title, en_excerpt, "zh-CN", domain="cs_ai") is None

    rows = [
        {"id": "en1", "title": en_title, "excerpt": en_excerpt, "url": "https://blog.rust-lang.org/2026/01/01/rust.html", "domain": "cs_ai", "source_locked": 0},
        {"id": "zh1", "title": zh_title, "excerpt": zh_excerpt, "url": "https://example.com/zh-release", "domain": "cs_ai", "source_locked": 0},
    ]
    entries = preprocess_batch(
        None,
        rows,
        {"domains": {"cs_ai": {"high_keywords": ["Rust", "KV Cache"]}}},
        "",
        "zh-CN",
        use_model=False,
    )
    assert len(entries) == 2
    en_entry, zh_entry = entries

    assert en_entry.decision == "selected"
    assert en_entry.brief is not None
    assert en_entry.brief.method == "source"
    assert en_entry.brief.language == "source"
    assert en_entry.brief.language_mode == "source"
    assert "未配置模型" in en_entry.brief.why_you
    assert en_entry.reason == "未配置模型，按来源原文展示"

    assert zh_entry.decision == "selected"
    assert zh_entry.brief is not None
    assert zh_entry.brief.language == "zh-CN"
    assert "未配置模型" not in zh_entry.brief.why_you
    assert zh_entry.reason == ""


def test_followup2_wecom_cryptography_declared_in_pyproject_and_build_sh():
    """企业微信附件解密依赖 cryptography 必须在 pyproject.toml 与 build.sh 全平台安装列表中同步声明。"""
    repo_root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((repo_root / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    deps = [d.split(";")[0].split(">=")[0].split("<")[0].strip().lower() for d in pyproject["project"]["dependencies"]]
    assert "cryptography" in deps

    build_sh = (repo_root / "build.sh").read_text(encoding="utf-8")
    lark_lines = [line for line in build_sh.splitlines() if "lark-oapi" in line]
    assert len(lark_lines) >= 3
    for line in lark_lines:
        assert "cryptography" in line, f"build.sh 缺少 cryptography: {line}"


def _make_minimal_workspace_data(data_dir: Path) -> tuple[str, bytes, bytes, bytes]:
    """构建最小合法工作区（SQLite + 1 个 CAS 对象 + 自装 TOML 知识包 + 文章配图 + 共享配图）。"""
    data_dir.mkdir(parents=True, exist_ok=True)
    cas_bytes = b"%PDF-1.4 minimal test payload for backup verification\n"
    cas_digest = hashlib.sha256(cas_bytes).hexdigest()
    cas_path = data_dir / "objects" / "sha256" / cas_digest[:2] / cas_digest[2:]
    cas_path.parent.mkdir(parents=True, exist_ok=True)
    cas_path.write_bytes(cas_bytes)

    db = sqlite3.connect(data_dir / "runtime.sqlite")
    try:
        db.execute("PRAGMA user_version = 1")
        db.execute("CREATE TABLE items (id TEXT PRIMARY KEY, source_hash TEXT)")
        db.execute("CREATE TABLE item_revisions (id TEXT PRIMARY KEY, text_hash TEXT, metadata TEXT)")
        db.execute("CREATE TABLE outputs (id TEXT PRIMARY KEY, title TEXT)")
        db.execute("CREATE TABLE output_revisions (id TEXT PRIMARY KEY, body_hash TEXT)")
        db.execute("INSERT INTO items VALUES ('i1', ?)", (cas_digest,))
        db.execute("INSERT INTO item_revisions VALUES ('r1', ?, ?)", (cas_digest, json.dumps({"source_sha256": cas_digest})))
        db.execute("INSERT INTO outputs VALUES ('0123456789abcdef0123456789abcdef', '测试草稿')")
        db.execute("INSERT INTO output_revisions VALUES ('or1', ?)", (cas_digest,))
        db.commit()
    finally:
        db.close()

    pack_bytes = (
        '[pack]\nid = "custom_pack"\nname = "自定义测试包"\nversion = "1.1.0"\n\n'
        '[domain]\nname = "自定义领域"\naliases = ["Custom"]\n'
    ).encode("utf-8")
    (data_dir / "catalog.d").mkdir(parents=True, exist_ok=True)
    (data_dir / "catalog.d" / "custom_pack.toml").write_bytes(pack_bytes)

    fig_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64 + b"ARTICLE_FIGURE_BYTES"
    shared_fig_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64 + b"SHARED_FIGURE_BYTES"
    out_id = "0123456789abcdef0123456789abcdef"
    grp_id = "fedcba9876543210fedcba9876543210"
    (data_dir / "figures" / out_id).mkdir(parents=True, exist_ok=True)
    (data_dir / "figures" / out_id / "chart_1.png").write_bytes(fig_bytes)
    (data_dir / "figures" / "_shared" / grp_id).mkdir(parents=True, exist_ok=True)
    (data_dir / "figures" / "_shared" / grp_id / "架构图.png").write_bytes(shared_fig_bytes)
    return cas_digest, pack_bytes, fig_bytes, shared_fig_bytes


def test_followup3_backup_v2_restores_packs_and_figures_byte_exact(tmp_path: Path):
    """备份 v2 必须包含自装知识包 catalog.d/ 与工坊配图 figures/（含共享图库），真实恢复后逐字节一致。"""
    from mica import backup

    src = tmp_path / "src_data"
    cas_digest, pack_bytes, fig_bytes, shared_fig_bytes = _make_minimal_workspace_data(src)
    archive = tmp_path / "ws-v2.zip"

    created = backup.create(archive, src)
    assert created["format"] == backup.FORMAT
    assert "catalog.d" in created["includes"]
    assert "figures" in created["includes"]

    verified = backup.verify(archive)
    assert verified["format"] == backup.FORMAT
    assert "warning" not in verified

    restored_dir = tmp_path / "restored_data"
    res = backup.restore(archive, restored_dir)
    assert res["format"] == backup.FORMAT

    # 逐字节核对 CAS、自装知识包、文章配图、共享配图
    assert (restored_dir / "objects" / "sha256" / cas_digest[:2] / cas_digest[2:]).is_file()
    assert (restored_dir / "catalog.d" / "custom_pack.toml").read_bytes() == pack_bytes
    assert (restored_dir / "figures" / "0123456789abcdef0123456789abcdef" / "chart_1.png").read_bytes() == fig_bytes
    assert (restored_dir / "figures" / "_shared" / "fedcba9876543210fedcba9876543210" / "架构图.png").read_bytes() == shared_fig_bytes


def test_followup3_backup_v1_backward_compatible_and_warns_excluded(tmp_path: Path):
    """旧版 v1 备份仍可通过校验并恢复，同时明确返回未覆盖范围与提示。"""
    from mica import backup

    src = tmp_path / "src_v1"
    cas_digest, _, _, _ = _make_minimal_workspace_data(src)
    v1_archive = tmp_path / "legacy-v1.zip"

    db_bytes = (src / "runtime.sqlite").read_bytes()
    cas_rel = f"objects/sha256/{cas_digest[:2]}/{cas_digest[2:]}"
    cas_bytes = (src / cas_rel).read_bytes()
    manifest = {
        "format": backup.LEGACY_FORMAT,
        "scope": "sqlite-snapshot-and-all-valid-cas",
        "private": True,
        "files": {
            "runtime.sqlite": {"size": len(db_bytes), "sha256": hashlib.sha256(db_bytes).hexdigest()},
            cas_rel: {"size": len(cas_bytes), "sha256": cas_digest},
        },
    }
    with zipfile.ZipFile(v1_archive, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        zf.writestr("runtime.sqlite", db_bytes)
        zf.writestr(cas_rel, cas_bytes)

    verified = backup.verify(v1_archive)
    assert verified["format"] == backup.LEGACY_FORMAT
    assert verified["excluded"] == ["catalog.d", "figures"]
    assert "warning" in verified

    restored = tmp_path / "restored_v1"
    res = backup.restore(v1_archive, restored)
    assert res["excluded"] == ["catalog.d", "figures"]
    assert (restored / "runtime.sqlite").is_file()


def test_followup3_backup_rejects_disallowed_paths_and_tampered_pack(tmp_path: Path):
    """备份校验必须拒绝非白名单路径（如脚本/穿越路径）以及被篡改的知识包哈希。"""
    from mica import backup

    src = tmp_path / "src_sec"
    _make_minimal_workspace_data(src)
    archive = tmp_path / "ws-sec.zip"
    backup.create(archive, src)

    # 1. 篡改归档内的知识包内容 -> 摘要校验失败
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(archive, "r") as zin, zipfile.ZipFile(tampered, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "catalog.d/custom_pack.toml":
                data = data + b"\n# tampered"
            zout.writestr(info.filename, data)
    with pytest.raises(backup.BackupError):
        backup.verify(tampered)

    # 2. 注入非白名单路径 catalog.d/evil.py -> 拒绝
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "r") as zin, zipfile.ZipFile(evil_zip, "w") as zout:
        manifest = json.loads(zin.read("manifest.json"))
        evil_bytes = b"print('pwn')"
        manifest["files"]["catalog.d/evil.py"] = {"size": len(evil_bytes), "sha256": hashlib.sha256(evil_bytes).hexdigest()}
        zout.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        for info in zin.infolist():
            if info.filename != "manifest.json":
                zout.writestr(info.filename, zin.read(info.filename))
        zout.writestr("catalog.d/evil.py", evil_bytes)
    with pytest.raises(backup.BackupError):
        backup.verify(evil_zip)


def test_followup4_discovery_recheck_and_rescreen_sql_select_source_locked():
    """口味重判与手动复筛 SQL 必须同样选出 s.locked AS source_locked，并保持 pre_rejected 4 元组注解。"""
    repo_root = Path(__file__).resolve().parents[2]
    src = (repo_root / "backend" / "mica" / "knowledge" / "discovery.py").read_text(encoding="utf-8")
    assert src.count("s.locked AS source_locked") >= 3
    assert "pre_rejected: list[tuple[Any, str, str | None, str]] = []" in src


def test_followup5_pack_store_cold_start_binds_user_catalog_dir(tmp_path: Path):
    """冷启动构造 PackStore 后，即使未访问目录 API，domain_policy_baseline 也应读到用户扩展包策略。"""
    from types import SimpleNamespace
    from mica.packs import catalog
    from mica.packs.store import PackStore

    user_cat = tmp_path / "catalog.d"
    user_cat.mkdir(parents=True)
    (user_cat / "cold_start_pack.toml").write_text(
        '[pack]\nid = "cold_start_pack"\nname = "冷启动策略包"\nversion = "1.0.0"\n\n'
        '[[domain]]\nid = "cold_start_domain"\nname = "冷启动验证域"\naliases = ["ColdStartDomain"]\n\n'
        '[domain.policy]\ndedup_threshold = 0.61\nmin_relevance = 4.2\n',
        encoding="utf-8",
    )

    catalog.clear_catalog_cache()
    try:
        PackStore(SimpleNamespace(root=tmp_path), None, None)
        pol = catalog.domain_policy_baseline("冷启动验证域")
        assert pol.get("dedup_threshold") == pytest.approx(0.61)
        assert pol.get("min_relevance") == pytest.approx(4.2)
    finally:
        catalog.clear_catalog_cache()


def test_followup6_default_digest_filter_has_no_stock_market_hardcoding():
    """全局默认 digest_filter 提示词不得硬编码「股票行情」以免误杀金融/资本市场领域。"""
    from mica.knowledge.settings import DEFAULT_DOMAIN_PROMPTS

    digest_filter = DEFAULT_DOMAIN_PROMPTS["prompts"]["digest_filter"]
    assert "股票行情" not in digest_filter
