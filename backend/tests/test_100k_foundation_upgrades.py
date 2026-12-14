"""10W 级存储、检索、备份与治理底座升级回归测试（纯本地替身）。"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from mica import backup
from mica.api.reading_reports import _maybe_promote
from mica.core.schema import get_workspace_epoch
from mica.ingest.doc_extract import _collect_pdf_pages
from mica.knowledge.chat import ResearchChatService
from mica.knowledge.gate import VerificationGate
from mica.knowledge.reader import DocumentReaderService
from mica.knowledge.reading_reports import PROCESSOR_VERSION, ReadingReports, ReadingSource
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.relations import topic_clusters, unified_library
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.storage import StorageService
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.search.pipeline import get_search_runtime
from mica.search.plugins.relation.sqlite_idf_graph import SqliteIdfRelationPlugin
from mica.search.port import ChunkSpec, IndexDocument, RetrievalFilter, WeightedConcept
from mica.search.primitives import chunk_document


def _setup(tmp_path: Path) -> SimpleNamespace:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    gate = VerificationGate(ws)
    gate.open()
    usage = UsageStore(ws)
    usage.open()
    settings = SettingsStore(ws)
    settings.open()
    ReadingSources(ws).open()
    ReadingReports(ws, settings).open()
    knowledge = KnowledgeStore(ws, gate)
    knowledge.open()
    storage = StorageService(ws)
    storage.open()
    return SimpleNamespace(
        workspace=ws,
        gate=gate,
        usage=usage,
        settings=settings,
        knowledge=knowledge,
        storage=storage,
    )


def _import_doc(
    ws: WorkspaceStore,
    *,
    title: str,
    text: str,
    domain: str = "Network",
    visibility: str = "local_only",
) -> dict[str, Any]:
    return ws.import_item(
        filename=f"{title}.md",
        title=title,
        domain=domain,
        media_type="text/markdown",
        data=text.encode("utf-8"),
        text=text,
        visibility=visibility,
    )


def test_p01_dual_axis_trust_and_immutable_upgrade_evidence(tmp_path: Path):
    env = _setup(tmp_path)
    ws, knowledge = env.workspace, env.knowledge

    raw = _import_doc(ws, title="Chip Spec", text="Line1 overview\nLine2 RoCEv2 ECN threshold 64KB")
    assert raw["trust_tier"] == "archived_vault"
    assert raw["verification_state"] == "unverified"
    _maybe_promote(env, "item", raw["id"], {"verdict": "high_value"})
    assert ws.get_item(raw["id"])["item"]["revision_id"] == raw["revision_id"]

    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO library_curation VALUES (?,?,?,?,?,?,?,?)",
            (raw["id"], raw["revision_id"], "batch-1", "core", None, "seed", "[]", "2026-12-14T00:00:00Z"),
        )

    reviewed = ws.review_item(
        raw["id"], revision_id=raw["revision_id"], excerpt="Line2 RoCEv2 ECN threshold 64KB"
    )
    assert reviewed["trust_tier"] == "human_verified"
    assert reviewed["verification_state"] == "human_verified"
    with ws.connection() as db:
        cur_rev = db.execute("SELECT revision_id FROM library_curation WHERE item_id=?", (raw["id"],)).fetchone()[0]
        assert cur_rev == reviewed["revision_id"]

    page = knowledge.publish(
        item_id=raw["id"],
        item_revision_id=reviewed["revision_id"],
        conditions="RoCEv2 ECN >= 64KB",
        request_id="req-pub-1",
        confirm=True,
        title="RoCEv2 ECN Page",
    )

    new_text = "Full fetched paper body.\nExtra metrics section."
    t_hash = ws.write_object(new_text.encode("utf-8"))
    s_hash = ws.write_object(b"<html>full</html>")
    upgraded = ws.upgrade_item_text(raw["id"], text_hash=t_hash, source_hash=s_hash)
    assert upgraded is not None and upgraded["revision_id"] != reviewed["revision_id"]

    assert upgraded["trust_tier"] == "archived_vault" and upgraded["verification_state"] == "unverified"
    assert upgraded["excerpt"] is None and upgraded["status"] == "pending_review"
    assert upgraded["captured_source_hash"] == raw["source_sha256"]
    entry = knowledge.get(page["id"])["entry"]
    assert entry["source_revision_id"] == reviewed["revision_id"]
    knowledge.verify_to_l3(page["id"], revision_id=page["revision_id"])
    current = ws.get_item(raw["id"])["item"]
    assert current["revision_id"] == upgraded["revision_id"] and current["verification_state"] == "unverified"
    assert entry["source_sha256"] == raw["source_sha256"] and entry.get("evidence_status") != "unavailable"
    with ws.connection() as db:
        ev = knowledge._evidence(db, raw["id"], reviewed["revision_id"])
        assert ev["id"] == raw["id"]
        cur_rev2 = db.execute("SELECT revision_id FROM library_curation WHERE item_id=?", (raw["id"],)).fetchone()[0]
        assert cur_rev2 == upgraded["revision_id"]


def test_p01_existing_snapshot_adopts_linked_full_text_once(tmp_path: Path):
    ws = _setup(tmp_path).workspace
    item = ws.import_item(filename="snapshot.txt", title="Snapshot", domain="Research",
                          media_type="text/plain", data=b"summary", text="summary", origin="signal_snapshot")
    original = ws.write_object(b"<html>deep fulltext998</html>")
    text_hash = ws.write_object(b"deep fulltext998")
    source = ReadingSource(ReadingSources._identity(original, text_hash, "full_text", ""), item["title"],
                           "", "full_text", text_hash, "local_only", original)
    with ws.connection(write=True) as db:
        ReadingSources._insert(db, source, original)
        ReadingSources.link_item(db, item, source)
        db.execute("DELETE FROM workspace_meta WHERE key='item_text_contract_v1'")
    ws.open()
    upgraded = ws.get_item(item["id"])
    assert upgraded["text"] == "deep fulltext998"
    assert upgraded["item"]["source_sha256"] == original
    assert upgraded["item"]["captured_source_hash"] == item["source_sha256"]
    assert ReadingSources(ws).item_source("item", item["id"]).id == source.id
    ws.open()
    with ws.connection() as db:
        revisions = db.execute("SELECT text_hash FROM item_revisions WHERE item_id=?", (item["id"],)).fetchall()
        assert sorted(r[0] for r in revisions) == sorted([item["source_sha256"], text_hash])
    rt = get_search_runtime(ws)
    rt.coordinator.ensure_indexed()
    hit = rt.pipeline.search_chunks("fulltext998", RetrievalFilter(), limit=1).hits[0]
    assert hit.text_hash == text_hash and hit.revision_id == upgraded["item"]["revision_id"]


def test_p02_p03_pdf_structured_chunk_pages_schema_and_per_work_cap(tmp_path: Path):
    res_trunc = _collect_pdf_pages(["A" * 60, "B" * 60], 80, "pdf-v2:test")
    assert res_trunc.truncated is True
    assert len(res_trunc.text.encode("utf-8")) <= 80
    assert res_trunc.page_offsets[0][0] == 1

    exact = _collect_pdf_pages(["汉", "字"], 7, "pdf-v2:test")
    assert not exact.truncated and exact.page_offsets == [(1, 0, 1), (2, 2, 3)]
    clipped = _collect_pdf_pages(["汉字"], 5, "pdf-v2:test")
    assert clipped.text == "汉" and clipped.truncated
    res_ocr = _collect_pdf_pages(["", "   "], 1024, "pdf-v2:test")
    assert res_ocr.needs_ocr is True

    chunks = chunk_document("Alpha intro on page one\fBeta zetaq9 deep method on page two")
    assert chunk_document("single", pdf_page_count=1)[0].page_start == 1
    assert len(chunks) >= 1
    assert any(c.page_start == 1 for c in chunks)
    assert chunk_document("# Markdown\nPlain section")[0].page_start is None

    env = _setup(tmp_path)
    ws = env.workspace
    long_body = ("Filler background paragraph.\n\n" * 60) + "## Section Deep\nHidden token zxqv98p occurs here."
    deep_item = _import_doc(ws, title="Neutral Title", text=long_body)
    for idx, tag in enumerate(("Alpha", "Beta", "Gamma", "Delta")):
        filler = "\n\n".join(f"## P{idx}-{k}\nzxqv98p latency metric." for k in range(260 if idx == 0 else 2))
        _import_doc(ws, title=f"Telemetry {tag}", text=filler)

    rt = get_search_runtime(ws)
    rt.coordinator.ensure_indexed()
    with rt.catalog.connection() as idx_db:
        cols = [r[1] for r in idx_db.execute("PRAGMA table_info(chunk_fts)").fetchall()]
        assert "title" not in cols
        assert cols == ["section_path", "tokens"]

    doc_res = rt.pipeline.search_docs("zxqv98p", RetrievalFilter(scope="active"), limit=10)
    assert any(h.work_key == deep_item["id"] for h in doc_res.hits)

    chunk_res = rt.pipeline.search_chunks("zxqv98p", RetrievalFilter(scope="active"), limit=8)
    by_work: dict[str, int] = {}
    for h in chunk_res.hits:
        by_work[h.work_key] = by_work.get(h.work_key, 0) + 1
    assert max(by_work.values()) <= 2 and len(by_work) >= 4
    for hit in chunk_res.hits:
        raw = ws.get_item(hit.source_id)
        assert hit.evidence_text == raw["text"][hit.char_start:hit.char_end]
        assert hit.revision_id == raw["item"]["revision_id"]


def test_p04_qa_beyond_50_chat_selective_citations_and_fallback_prefix(tmp_path: Path):
    env = _setup(tmp_path)
    ws, knowledge, usage, settings = env.workspace, env.knowledge, env.usage, env.settings

    for i in range(55):
        marker = "target99q" if i == 0 else f"other{i}x"
        it = _import_doc(ws, title=f"Entry {i}", text=f"Detail line for {marker}")
        rev = ws.review_item(it["id"], revision_id=it["revision_id"], excerpt=f"Detail line for {marker}")
        knowledge.publish(
            item_id=it["id"],
            item_revision_id=rev["revision_id"],
            conditions=f"Cond {marker}",
            request_id=f"req-55-{i}",
            confirm=True,
            title=f"Page {i}",
        )

    qa_res = knowledge.qa(query="target99q")
    assert qa_res["answer_status"] == "answered"
    assert any("Page 0" == c["title"] for c in qa_res["citations"])

    p2 = _import_doc(ws, title="Unused Page Src", text="zzk123 unused evidence text")
    r2 = ws.review_item(p2["id"], revision_id=p2["revision_id"], excerpt="zzk123 unused evidence text")
    knowledge.publish(
        item_id=p2["id"],
        item_revision_id=r2["revision_id"],
        conditions="Cond zzk123",
        request_id="req-chat-2",
        confirm=True,
        title="Unused Zzk Page",
    )

    chat = ResearchChatService(ws, knowledge, settings, usage=usage)
    chat.open()
    with patch.object(settings, "invoke_pool_model", return_value={"reply": "Based on [1], confirmed.", "model_uid": "mock"}):
        reply = chat.send_message("default", text="target99q zzk123")
    cits = reply["assistant_message"]["citations"]
    assert cits and "match_mode" in cits[0] and "char_start" in cits[0]
    with ws.connection() as db:
        cited_ids = {
            r[0]
            for r in db.execute("SELECT target_id FROM usage_events WHERE action='cited_in_answer'").fetchall()
        }
    assert len(cits) >= 2 and cits[0]["index"] == 1 and cits[0]["cited"] is True
    assert any(not c["cited"] for c in cits[1:])
    assert cited_ids == {cits[0]["id"]}

    huge_item = _import_doc(ws, title="Long Unmatched", text="Word " * 1200)
    reader = DocumentReaderService(ws, knowledge, settings, taste_context=lambda: {})
    reader.open()
    with patch.object(reader, "_reading_char_cap", return_value=4000):
        target = reader._load_context("item", huge_item["id"], query="nonexistent_qwerty_token")
    assert target["match_mode"] == "overview_fallback" and not target["evidence"]
    assert target["body_text"].startswith("[全文概览回退 · 未命中具体段落]\n")


def test_p05_incremental_changelog_epoch_sql_library_and_cluster_cache(tmp_path: Path):
    env = _setup(tmp_path)
    ws, knowledge, usage = env.workspace, env.knowledge, env.usage

    it1 = _import_doc(ws, title="Doc A", text="First doc body", domain="Optics")
    it2 = _import_doc(ws, title="Doc B", text="Second doc body", domain="Optics")
    ws.mark_item_verified(it1["id"], sync_index=False)

    rt = get_search_runtime(ws)
    rt.catalog.set_meta("index_signature", "stale")
    first_sync = rt.coordinator.ensure_indexed()
    assert first_sync["indexed"] >= 2
    assert rt.coordinator.ensure_indexed()["indexed"] == 0

    it3 = _import_doc(ws, title="Doc C", text="Incremental changelog item", domain="Optics")
    with ws.connection() as db:
        epoch = get_workspace_epoch(db)
        logs = db.execute("SELECT doc_key FROM search_changelog WHERE doc_key=?", (f"item:{it3['id']}",)).fetchall()
        assert epoch and len(logs) >= 1
    assert rt.catalog.get_meta("workspace_epoch") == epoch

    # Simulate backup epoch change -> triggers safe full reconcile path
    with ws.connection(write=True) as db:
        db.execute("UPDATE workspace_meta SET value='restored-epoch-v2' WHERE key='workspace_epoch'")
    rt.coordinator.ensure_indexed()
    assert rt.catalog.get_meta("workspace_epoch") == "restored-epoch-v2"

    page1 = unified_library(ws, knowledge, usage, limit=2, offset=0)
    page2 = unified_library(ws, knowledge, usage, limit=2, offset=2)
    assert page1["total"] == 3 and page1["counts"]["l3"] == 1
    assert len(page1["documents"]) == 2 and len(page2["documents"]) == 1

    assert {d["source_item_id"] for d in page1["documents"] + page2["documents"]} == {it1["id"], it2["id"], it3["id"]}

    clusters1 = topic_clusters(ws, limit=8)
    assert clusters1
    with rt.catalog.connection() as idx_db:
        crow = idx_db.execute("SELECT COUNT(*) FROM topic_cluster_cache").fetchone()[0]
        assert crow >= 1
    with patch("mica.knowledge.relations._build_column_subtopics", side_effect=AssertionError("should use cache")):
        clusters2 = topic_clusters(ws, limit=8)
    assert clusters2 == clusters1


def test_p05_report_changes_target_the_work_but_are_not_qa_evidence(tmp_path: Path):
    env = _setup(tmp_path)
    ws = env.workspace
    item = _import_doc(ws, title="Source", text="Verified body content")
    src = ReadingSources(ws).item_source("item", item["id"], register=True)
    rt = get_search_runtime(ws)
    rt.coordinator.ensure_indexed()
    with ws.connection(write=True) as db:
        seq = db.execute("SELECT MAX(seq) FROM search_changelog").fetchone()[0]
        db.execute("INSERT INTO reading_reports VALUES(?,?,?,?,?,?,?,?,?)", (
            "report-id", src.id, "zh-CN", PROCESSOR_VERSION, "ready", "", 0,
            json.dumps({"id": "report-id", "markdown": "# Summary\nreportonly928"}), "2026-12-13T01:00:00Z",
        ))
        keys = {r[0] for r in db.execute("SELECT doc_key FROM search_changelog WHERE seq>?", (seq,))}
    assert keys == {f"report:{item['id']}"}
    rt.coordinator.ensure_indexed()
    hits = rt.pipeline.search_chunks("reportonly928", RetrievalFilter(), limit=5).hits
    assert hits and {hit.doc_key for hit in hits} == keys
    assert env.knowledge.qa(query="reportonly928")["answer_status"] == "unknown"


def test_p1_9_sibling_doc_concepts_isolated_and_strict_evidence_chunks(tmp_path: Path):
    env = _setup(tmp_path)
    rt = get_search_runtime(env.workspace)
    cat = rt.catalog

    with cat.connection(write=True) as db:
        doc_item = IndexDocument(
            doc_key="item:w1", work_key="w1", source_type="item", source_id="w1",
            revision_id="r1", title="Work One", text="cxl switch",
        )
        doc_page = IndexDocument(
            doc_key="page:p1", work_key="w1", source_type="knowledge_page", source_id="p1",
            revision_id="r2", title="Work One Page", text="roce flow",
        )
        cat.upsert_doc_metadata(db, doc_item, [ChunkSpec(0, "Intro", 0, 10, "p1", "h1", "cxl switch")], [WeightedConcept("cxl", 1.0)])
        cat.upsert_doc_metadata(db, doc_page, [ChunkSpec(0, "Summary", 0, 9, "p1", "h2", "roce flow")], [WeightedConcept("roce", 1.5)])

        concepts_w1 = {
            r["concept"]
            for r in db.execute("SELECT concept FROM doc_concepts WHERE namespace='default' AND work_key='w1'").fetchall()
        }
        assert concepts_w1 == {"cxl", "roce"}

        cat.delete_doc_metadata(db, "page:p1")
        concepts_after = {
            r["concept"]
            for r in db.execute("SELECT concept FROM doc_concepts WHERE namespace='default' AND work_key='w1'").fetchall()
        }
        assert concepts_after == {"cxl"}

        # Strict _pick_evidence_chunks: return [] when neither section_path nor chunk_fts matches shared concepts
        ev_none = SqliteIdfRelationPlugin._pick_evidence_chunks(db, "item:w1", ["nonexistent_shared_concept"])
        assert ev_none == []

    doc = IndexDocument(doc_key="item:w2", work_key="w2", source_type="item", source_id="w2",
                        revision_id="r3", title="中文概念", text="量子光学原理与计算方法")
    rt.coordinator.upsert_document(doc, sync_relations=False)
    with cat.connection() as db:
        pick = SqliteIdfRelationPlugin._pick_evidence_chunks
        assert not pick(db, doc.doc_key, ["量子计算"])
        assert pick(db, doc.doc_key, ["量子光学"])


def test_p06_sharded_backup_and_gc_hold_barrier(tmp_path: Path):
    data_dir = tmp_path / "ws"
    env = _setup(data_dir)
    ws, storage = env.workspace, env.storage

    _import_doc(ws, title="Sharded 1", text="A" * 2048)
    _import_doc(ws, title="Sharded 2", text="B" * 2048)
    pdf = ws.import_item(filename="raw.pdf", title="Partial", domain="Optics", media_type="application/pdf",
                         data=b"%PDF-original", text="Partial body",
                         extraction={"schema": 1, "status": "truncated", "page_offsets": [(1, 0, 12)]})
    structure = pdf["extraction"]["structure_hash"]
    assert ReadingSources(ws).item_source("item", pdf["id"]).for_reading().coverage == "excerpt"
    orphan_hash = hashlib.sha256(b"orphan-blob").hexdigest()
    orphan_path = data_dir / "objects" / "sha256" / orphan_hash[:2] / orphan_hash[2:]
    orphan_path.parent.mkdir(parents=True, exist_ok=True)
    orphan_path.write_bytes(b"orphan-blob")

    plan = storage.gc_preview()
    assert {r["digest"] for r in plan["candidates"]} == {orphan_hash}
    with backup._backup_hold(data_dir):
        with pytest.raises(WorkspaceError) as locked:
            storage.gc_execute(plan["id"], confirm=True)
        assert locked.value.status == 409 and orphan_path.exists()

    holds_dir = data_dir / ".backup-holds"
    holds_dir.mkdir(exist_ok=True)
    hold_file = holds_dir / "active.json"
    hold_file.write_text(json.dumps({"pid": 0, "created_at": time.time(), "ttl_seconds": 3600}), encoding="utf-8")
    with pytest.raises(WorkspaceError) as exc_info:
        storage.cleanup_execute(categories=["cas_orphans"], confirm=True)
    assert exc_info.value.status == 409
    hold_file.unlink()

    corrupt_hold = holds_dir / "corrupt.json"
    corrupt_hold.write_bytes(b"")
    storage.cleanup_execute(categories=["cas_orphans"], confirm=True, keys={"cas_orphans": []})
    assert not corrupt_hold.exists()

    archive = tmp_path / "backups" / "sharded.zip"
    archive.parent.mkdir(parents=True, exist_ok=True)
    created = backup.create(archive, data_dir, volume_bytes=1024, sharded=True)
    assert created["format"] == backup.SHARDED_FORMAT
    assert len(created["parts"]) >= 2

    listed = storage.list_backups()
    assert [r["name"] for r in listed] == [archive.name]
    assert listed[0]["size_bytes"] == sum(p.stat().st_size for p in backup.archive_members(archive))
    verified = backup.verify(archive)
    assert verified["format"] == backup.SHARDED_FORMAT
    assert verified["parts"] == created["parts"]

    restored = tmp_path / "restored"
    res = backup.restore(archive, restored)
    assert res["format"] == backup.SHARDED_FORMAT
    assert (restored / "runtime.sqlite").is_file()

    assert WorkspaceStore(restored).read_object(structure) == ws.read_object(structure)

    # Tampering a part file must fail verification
    part1 = archive.with_name(created["parts"][0])
    part1.write_bytes(part1.read_bytes() + b"corrupt")
    with pytest.raises(backup.BackupError):
        backup.verify(archive)
