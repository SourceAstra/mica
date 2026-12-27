"""资料目录治理；独立于原文、历史修订和证据引用。"""

import json

from .material_briefs import item_view


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS library_curation (
        item_id TEXT PRIMARY KEY REFERENCES items(id),
        revision_id TEXT NOT NULL,
        batch_id TEXT NOT NULL,
        disposition TEXT NOT NULL CHECK(disposition IN ('core','keep','review','merge','archive')),
        canonical_item_id TEXT REFERENCES items(id),
        reason TEXT NOT NULL,
        evidence TEXT NOT NULL CHECK(json_valid(evidence)),
        curated_at TEXT NOT NULL,
        FOREIGN KEY(item_id,revision_id) REFERENCES item_revisions(item_id,revision_id),
        CHECK(disposition<>'merge' OR canonical_item_id IS NOT NULL),
        CHECK(canonical_item_id IS NULL OR canonical_item_id<>item_id)
    )""",
    "CREATE INDEX IF NOT EXISTS library_curation_batch ON library_curation(batch_id)",
    "CREATE INDEX IF NOT EXISTS library_curation_canonical ON library_curation(canonical_item_id)",
)
JOIN = " LEFT JOIN library_curation c ON c.item_id=i.id AND c.revision_id=i.revision_id "
COLUMNS = "c.disposition AS catalog_disposition,c.reason AS catalog_reason,c.canonical_item_id AS catalog_canonical,c.batch_id AS catalog_batch,c.evidence AS catalog_evidence,c.curated_at AS catalog_at"
SCOPES = {
    "active": "COALESCE(c.disposition,'keep') NOT IN ('archive','merge')",
    "core": "c.disposition='core'",
    "archived": "c.disposition IN ('archive','merge')",
}
DOMAIN = """(i.primary_topic=? OR EXISTS (
    SELECT 1 FROM item_topics it WHERE it.item_id=i.id AND it.topic=?
) OR EXISTS (
    SELECT 1 FROM library_curation alias
    JOIN items prior ON prior.id=alias.item_id AND prior.revision_id=alias.revision_id
    WHERE alias.disposition='merge' AND alias.canonical_item_id=i.id AND prior.primary_topic=?
))"""


def domain_args(domain: str) -> tuple[str, str, str]:
    return (domain, domain, domain)


def merge_topics(primary_domain: str, extra_topics: list[str] | None = None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in [primary_domain, *(extra_topics or [])]:
        t = (raw or "").strip()
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def load_item_topics_map(db, item_ids: list[str] | None = None) -> dict[str, list[str]]:
    has_table = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_topics'"
    ).fetchone()
    if not has_table:
        return {}
    if item_ids is not None:
        if not item_ids:
            return {}
        ph = ",".join("?" for _ in item_ids)
        rows = db.execute(
            f"SELECT item_id, topic FROM item_topics WHERE item_id IN ({ph}) ORDER BY is_primary DESC, created_at ASC, topic ASC",
            item_ids,
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT item_id, topic FROM item_topics ORDER BY is_primary DESC, created_at ASC, topic ASC"
        ).fetchall()
    out: dict[str, list[str]] = {}
    for r in rows:
        out.setdefault(r["item_id"], []).append(r["topic"])
    return out


def catalog_item_view(row, *, detail=False, policy=None):
    item = item_view(row, detail=detail, policy=policy)
    return attach_curation(item, row)


def scope_table(db) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='topic_research_scope'").fetchone() is not None


# 置于本模块是为守卫单向依赖：workspace 与 topic_column 互禁导入，失效清理只能落在底层（workspace.py 可直接调用）
def invalidate_item_derivations(db, item_id: str) -> None:
    if not scope_table(db):
        return
    db.execute("""DELETE FROM topic_column_suggest_cache
        WHERE EXISTS (SELECT 1 FROM json_each(payload_json,'$.input_ids') WHERE value=?)""", (item_id,))
    db.execute("""UPDATE topic_research_scope SET scope_json=json_set(scope_json,'$.private',json('true'),'$.retired',json('true'))
        WHERE EXISTS (SELECT 1 FROM json_each(scope_json,'$.input_ids') WHERE value=?)""", (item_id,))
    db.execute("""DELETE FROM topic_synthesis_cache WHERE topic_key IN (
        SELECT branch_id FROM topic_research_scope WHERE json_extract(scope_json,'$.retired'))""")


def attach_curation(item, row):
    if row["catalog_disposition"]:
        item["curation"] = {
            "disposition": row["catalog_disposition"],
            "reason": row["catalog_reason"],
            "canonical_item_id": row["catalog_canonical"],
            "batch_id": row["catalog_batch"],
            "evidence": json.loads(row["catalog_evidence"]),
            "curated_at": row["catalog_at"],
        }
    return item
