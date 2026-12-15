"""Local provenance for actual collection, query trials and source decisions."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .workspace import WorkspaceError, _json, _now


def version_of(*values: Any) -> str:
    return hashlib.sha256(_json(values).encode()).hexdigest()[:24]


def open_lineage(db: Any) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_collection_batches (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, source_id TEXT, provider TEXT NOT NULL,
        direction_id TEXT, domain TEXT NOT NULL, query TEXT NOT NULL, query_version TEXT NOT NULL,
        profile_revision TEXT, collected_at TEXT NOT NULL, criteria_version TEXT, result_json TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_collection_hits (
        batch_id TEXT NOT NULL REFERENCES discovery_collection_batches(id) ON DELETE CASCADE,
        article_key TEXT NOT NULL, candidate_id TEXT, material_revision INTEGER,
        PRIMARY KEY(batch_id,article_key)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS discovery_batch_direction
        ON discovery_collection_batches(direction_id,query_version,collected_at)""")
    db.execute("""CREATE INDEX IF NOT EXISTS discovery_hit_material
        ON discovery_collection_hits(candidate_id,material_revision)""")
    db.execute("CREATE INDEX IF NOT EXISTS discovery_hit_article ON discovery_collection_hits(article_key)")
    existing = db.execute("SELECT 1 FROM sqlite_master WHERE name='discovery_collection_materials'").fetchone()
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_collection_materials (
        batch_id TEXT NOT NULL REFERENCES discovery_collection_batches(id) ON DELETE CASCADE,
        article_key TEXT NOT NULL, candidate_id TEXT NOT NULL, material_revision INTEGER NOT NULL,
        observed_revision INTEGER NOT NULL,
        PRIMARY KEY(batch_id,candidate_id,material_revision)
    )""")
    if not existing:
        db.execute("""INSERT INTO discovery_collection_materials
            SELECT batch_id,article_key,candidate_id,material_revision,material_revision
              FROM discovery_collection_hits WHERE candidate_id IS NOT NULL AND material_revision IS NOT NULL""")
    db.execute("""CREATE INDEX IF NOT EXISTS discovery_material_scope
        ON discovery_collection_materials(candidate_id,material_revision,batch_id)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS discovery_bind_excerpt_revision
        AFTER UPDATE OF material_revision ON feed_candidates
        WHEN NEW.material_revision=OLD.material_revision+1 AND NEW.url=OLD.url
             AND NEW.source_id=OLD.source_id AND OLD.excerpt='' AND NEW.excerpt<>''
        BEGIN
            INSERT OR IGNORE INTO discovery_collection_materials
            SELECT batch_id,article_key,candidate_id,NEW.material_revision,observed_revision
              FROM discovery_collection_materials
             WHERE candidate_id=OLD.id AND material_revision=OLD.material_revision;
        END""")
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_source_decisions (
        url TEXT PRIMARY KEY, state TEXT NOT NULL, evidence_json TEXT NOT NULL DEFAULT '[]',
        source_id TEXT, changed_at TEXT NOT NULL, proposal_json TEXT
    )""")
    if "proposal_json" not in {r[1] for r in db.execute("PRAGMA table_info(discovery_source_decisions)")}:
        db.execute("ALTER TABLE discovery_source_decisions ADD COLUMN proposal_json TEXT")
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_source_gap_runs (
        gap_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_query_decisions (
        profile_revision TEXT NOT NULL, direction_id TEXT NOT NULL, previous_version TEXT,
        query_version TEXT, trial_id TEXT, state TEXT NOT NULL, changed_at TEXT NOT NULL,
        PRIMARY KEY(profile_revision,direction_id)
    )""")


def profile_query(url: str, provider: str) -> str:
    params = parse_qs(urlsplit(url).query)
    fields = {"tavily_search": ("q", "query"), "openalex": ("search",),
              "pubmed_eutils": ("term",), "academic_arxiv": ("search_query",)}
    return next((params[key][0].strip() for key in fields.get(provider, ()) if params.get(key)), "")


def source_direction(profile: dict[str, Any], domain: str, query: str, provider: str) -> str:
    if not query or provider != "tavily_search":
        return ""
    matches = [d["id"] for d in profile.get("discovery_directions", [])
               if d["public_search"] and d["domain"] == domain and d["query"] == query]
    return matches[0] if len(matches) == 1 else ""


def query_version(direction_id: str, domain: str, provider: str, query: str) -> str:
    return version_of(direction_id, domain, provider, " ".join(query.split()))


def search_route(db: Any) -> dict[str, Any]:
    from .search_providers import normalize, source_search_enabled

    row = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
    raw = json.loads(row[0]) if row else {}
    config = normalize(raw)
    provider = config.get("provider", "tavily")
    params = config["parameters"]
    material_window = params.get("tavily_days") if provider == "tavily" else None
    return {"enabled": source_search_enabled(raw), "provider": provider, "days": material_window,
            "version": version_of(provider, config["providers"].get(provider, {}),
                                  params.get("source_results"), material_window)}


def gap_scope(focus: dict[str, Any]) -> str:
    """缺口身份：有方向用方向 id，领域级用「domain:域名」；去重与给推荐源贴标签共用。"""
    return focus.get("direction_id") or f"domain:{str(focus.get('domain') or '').strip().casefold()}"


def domain_gap_version(revision: str, domain: str, classification: str) -> str:
    return f"domain-gap-v3:{revision}:{domain.strip().casefold()}:{classification}"


def approved_recommendation_scope(db: Any, proposal: dict[str, Any]) -> bool:
    from .profile import ProfileStore

    baseline = str(proposal.get("query_version") or "")
    if not baseline:
        return True
    if proposal.get("direction_id"):
        scope = approved_search_scope(db, proposal["direction_id"], baseline)
        return bool(scope and scope["domain"] == proposal.get("domain"))
    active = ProfileStore._active(db) or {}
    profile = active.get("profile") or {}
    row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
    flags = (json.loads(row[0]).get("sleep") or {}) if row else {}
    granted = flags.get("domain_search")
    granted = granted if isinstance(granted, list) else []
    domain = str(proposal.get("domain") or "").strip()
    return (flags.get("enabled") is not False and domain in profile.get("domains", [])
            and domain.casefold() in {d.strip().casefold() for d in granted if isinstance(d, str)}
            and baseline in {domain_gap_version(active.get("revision_id", ""), domain, kind)
                             for kind in ("supply_shortfall", "low_positive_yield")})


def approved_search_scope(db: Any, direction_id: str, baseline_version: str) -> dict[str, Any] | None:
    from .profile import ProfileStore

    if not direction_id or not baseline_version:
        return None
    active = ProfileStore._active(db) or {}
    profile = active.get("profile", {})
    route = search_route(db)
    for direction in profile.get("discovery_directions", []):
        domain, query = direction["domain"], direction["query"]
        provider = "tavily_search"
        if (direction["id"] == direction_id and direction["public_search"] and
            source_direction(profile, domain, query, provider) == direction_id and
            query_version(direction_id, domain, route["version"], query) == baseline_version):
            return {**direction, "route": route, "profile_revision": active["revision_id"]}
    return None


def record_query_activation(db: Any, previous: dict[str, Any], profile: dict[str, Any], revision: str) -> None:
    previous_by_id = {d["id"]: d for d in previous.get("profile", {}).get("discovery_directions", []) if d["public_search"]}
    current_by_id = {d["id"]: d for d in profile.get("discovery_directions", []) if d["public_search"]}
    route_version = search_route(db)["version"]
    for ident in sorted(set(previous_by_id) | set(current_by_id)):
        before, after = previous_by_id.get(ident), current_by_id.get(ident)
        if before and after and (before["domain"], before["query"]) == (after["domain"], after["query"]):
            continue
        old = query_version(ident, before["domain"], route_version, before["query"]) if before else None
        new = query_version(ident, after["domain"], route_version, after["query"]) if after else None
        trial = db.execute("""SELECT id FROM discovery_collection_batches WHERE kind='query_trial'
            AND direction_id=? AND query_version=? AND profile_revision IS ?
            AND json_extract(result_json,'$.role')='B' AND json_extract(result_json,'$.independent')>0
            AND (? IS NULL OR json_extract(result_json,'$.comparable')=1 OR json_extract(result_json,'$.baseline_failed')=1)
            ORDER BY collected_at DESC,id LIMIT 1""", (ident, new, previous.get("revision_id"), old)).fetchone() if new else None
        restored = bool(new and db.execute(
            """SELECT 1 FROM discovery_query_decisions WHERE direction_id=?
               AND (previous_version=? OR query_version=?) LIMIT 1""", (ident, new, new),
        ).fetchone())
        if old and new and before["domain"] == after["domain"] and not (trial or restored):
            raise WorkspaceError("更换已授权的正式检索词前，请先在画像中完成旧词和新词的公开试采", 409)
        db.execute("""INSERT INTO discovery_query_decisions
            (profile_revision,direction_id,previous_version,query_version,trial_id,state,changed_at)
            VALUES(?,?,?,?,?,?,?)""", (revision, ident, old, new, trial["id"] if trial else None,
                                      "restored" if restored else "adopted" if new else "revoked", _now()))
        if before and db.execute("SELECT 1 FROM sqlite_master WHERE name='sleep_review_queries'").fetchone():
            db.execute("""UPDATE sleep_review_queries SET status=?,next_at=NULL
                WHERE direction_id=? AND baseline_version=? AND status IN ('proposed','pending','running','busy','failed','cooled')
                  AND (status<>'collected')""", ("inactive", ident, old))
            if after:
                db.execute("""UPDATE sleep_review_queries SET status='adopted',next_at=NULL
                    WHERE direction_id=? AND baseline_version=? AND query=? AND status<>'dismissed'""",
                    (ident, old, after["query"]))


def record_batch(
    db: Any, *, batch_id: str, kind: str, source_id: str | None, provider: str, direction_id: str,
    domain: str, query: str, query_id: str, profile_revision: str | None, collected_at: str,
    hits: list[dict[str, Any]], result: dict[str, Any], criteria_version: str = "",
) -> None:
    db.execute(
        """INSERT OR IGNORE INTO discovery_collection_batches
           (id,kind,source_id,provider,direction_id,domain,query,query_version,profile_revision,
            collected_at,criteria_version,result_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (batch_id, kind, source_id, provider, direction_id or None, domain, query, query_id, profile_revision,
         collected_at, criteria_version or None, _json(result)),
    )
    record_materials(db, batch_id, hits)


def record_materials(db: Any, batch_id: str, hits: list[dict[str, Any]]) -> None:
    from .usage import canonical_article_key

    rows = [(batch_id, canonical_article_key(url=hit["url"], target_type="candidate", target_id=hit.get("candidate_id") or ""),
             hit.get("candidate_id"), hit.get("material_revision")) for hit in hits]
    db.executemany("""INSERT OR IGNORE INTO discovery_collection_hits(batch_id,article_key,candidate_id,material_revision)
        VALUES(?,?,?,?)""", rows)
    db.executemany("""INSERT OR IGNORE INTO discovery_collection_materials
        (batch_id,article_key,candidate_id,material_revision,observed_revision) VALUES(?,?,?,?,?)""",
        [(*row, row[3]) for row in rows if row[2] is not None and row[3] is not None])


def collected_material(db: Any, source_id: str, entries: list[dict[str, Any]], *, excerpt_cap: int,
                       bind_urls: set[str] | None = None) -> list[dict[str, Any]]:
    by_url = {}
    for entry in entries:
        by_url.setdefault(entry["url"], entry)
    allowed = set(by_url) if bind_urls is None else bind_urls
    bound = {row["url"]: dict(row) for row in db.execute(
        """SELECT id AS candidate_id,url,title,excerpt,material_revision FROM feed_candidates
           WHERE source_id=? AND url IN (SELECT value FROM json_each(?)) ORDER BY id""",
        (source_id, _json([url for url in by_url if url in allowed])),
    ) if row["title"] == by_url[row["url"]]["title"]
        and row["excerpt"] == (by_url[row["url"]].get("excerpt") or "")[:excerpt_cap]}
    return [bound.get(url) or {"url": url} for url in by_url]


def material_batches(db: Any, candidate_id: str, material_revision: int) -> list[dict[str, Any]]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='discovery_collection_materials'").fetchone():
        return []
    return [dict(row) for row in db.execute(
        """SELECT b.id AS batch_id,b.kind,b.direction_id,b.query_version,b.source_id,b.provider,h.observed_revision
           FROM discovery_collection_materials h JOIN discovery_collection_batches b ON b.id=h.batch_id
           WHERE h.candidate_id=? AND h.material_revision=? ORDER BY b.collected_at DESC,b.id LIMIT 12""",
        (candidate_id, material_revision),
    )]


def set_source_decision(db: Any, url: str, state: str, *, evidence: list[str] | None = None,
                        source_id: str | None = None) -> None:
    db.execute(
        """INSERT INTO discovery_source_decisions(url,state,evidence_json,source_id,changed_at) VALUES(?,?,?,?,?)
           ON CONFLICT(url) DO UPDATE SET state=excluded.state,source_id=excluded.source_id,changed_at=excluded.changed_at,
              evidence_json=CASE WHEN excluded.evidence_json='[]' THEN discovery_source_decisions.evidence_json
                                 ELSE excluded.evidence_json END""",
        (url, state, _json(sorted(set(evidence or []))), source_id, _now()),
    )


def source_decision_allows(db: Any, url: str, evidence: list[str]) -> bool:
    row = db.execute("SELECT state,evidence_json FROM discovery_source_decisions WHERE url=?", (url,)).fetchone()
    if not row or row["state"] in ("restored", "proposed"):
        return True
    return row["state"] in ("dismissed", "revoked") and len(set(evidence) - set(json.loads(row["evidence_json"]))) >= 2
