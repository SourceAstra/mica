from __future__ import annotations

from pathlib import Path

from mica.knowledge import sources as S
from mica.knowledge.sources import OpenAlexAdapter, SourceStore, _apply_time_window, _normalize_max_age
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore


def _entries() -> list[dict[str, object]]:
    return [
        {"title": "new", "published_at": "2026-12-05"},
        {"title": "rfc822-old", "published_at": "Wed, 01 Jan 2025 08:00:00 GMT"},
        {"title": "month", "publication_date": "2025-06"},
        {"title": "year", "published_at": "2024"},
        {"title": "nodate", "published_at": None},
    ]


def test_entry_window_filters_old_and_keeps_undated() -> None:
    S._COLLECTION_OPTIONS.set({"max_age_days": 365})
    try:
        assert [e["title"] for e in _apply_time_window(_entries())] == ["new", "nodate"]
    finally:
        S._COLLECTION_OPTIONS.set({})
    assert len(_apply_time_window(_entries())) == 5


def test_fetch_source_applies_window(monkeypatch=None) -> None:
    class _Fake:
        def fetch(self, url: str) -> list[dict[str, object]]:
            return _entries()

    S._COLLECTION_OPTIONS.set({"max_age_days": 365})
    try:
        out = S.fetch_source(_Fake(), "https://example.org/rss", adapter_name="rss")
        assert [e["title"] for e in out] == ["new", "nodate"]
    finally:
        S._COLLECTION_OPTIONS.set({})


def test_openalex_pushes_from_publication_date() -> None:
    S._COLLECTION_OPTIONS.set({"max_age_days": 30})
    try:
        assert "from_publication_date" in OpenAlexAdapter._normalize_query_url("llm agents", 20)
        custom = OpenAlexAdapter._normalize_query_url(
            "https://api.openalex.org/works?filter=is_paratext:false&per-page=5", 5)
        assert custom.count("from_publication_date") == 1  # 已带 filter 的自定义 URL 也只追加一次
    finally:
        S._COLLECTION_OPTIONS.set({})
    assert "from_publication_date" not in OpenAlexAdapter._normalize_query_url("llm agents", 20)


def test_source_window_roundtrip_and_validation(tmp_path: Path) -> None:
    store = SourceStore(WorkspaceStore(tmp_path))
    store.open()
    source = store.add(title="T", domain="D", url="https://example.org/rss", max_age_days=30)
    assert source["max_age_days"] == 30
    source = store.update_source(
        source["id"], revision_id=source["revision_id"], title="T", domain="D",
        interval_hours=24, max_age_days="",
    )
    assert source["max_age_days"] is None  # 空串=清除窗口
    assert store.list()[0]["max_age_days"] is None
    for bad in (0.5, "abc", 9999):
        try:
            store.update_source(
                source["id"], revision_id=source["revision_id"], title="T", domain="D",
                interval_hours=24, max_age_days=bad,
            )
            raise SystemExit(f"should reject {bad!r}")
        except WorkspaceError as exc:
            assert exc.status == 422
    assert _normalize_max_age(None) is None
