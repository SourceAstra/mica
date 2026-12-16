"""Apply or reverse a reviewed library curation plan without rewriting document revisions."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

from .knowledge.material_catalog import SCHEMA
from .knowledge.workspace import WorkspaceStore, _json, _now


FORMAT = "mica.library-curation/1"
DISPOSITIONS = {"core", "keep", "review", "merge", "archive"}
HIDDEN = {"merge", "archive"}
BATCH = re.compile(r"[a-z0-9][a-z0-9-]{0,79}\Z")
LOCAL_ID = re.compile(r"(?<![a-f0-9])[a-f0-9]{32}(?![a-f0-9])")


def _representative_references(db: sqlite3.Connection, item_ids: set[str]) -> set[str]:
    if not item_ids:
        return set()
    revision_items = {
        r["revision_id"]: r["item_id"]
        for r in db.execute("SELECT revision_id,item_id FROM item_revisions")
        if r["item_id"] in item_ids
    }
    protected = set()
    excluded = {"items", "item_revisions", "item_topics", "material_briefs", "library_curation", "search_changelog", "workspace_meta"}
    for (table,) in db.execute("SELECT name FROM sqlite_schema WHERE type='table'"):
        if table in excluded or table.startswith(("item_search", "sqlite_")):
            continue
        quoted = '"' + table.replace('"', '""') + '"'
        columns = [
            '"' + column[1].replace('"', '""') + '"'
            for column in db.execute(f"PRAGMA table_info({quoted})")
            if column[2].upper() in {"TEXT", "JSON"}
        ]
        if not columns:
            continue
        for row in db.execute(f"SELECT {','.join(columns)} FROM {quoted}"):
            for value in row:
                if not isinstance(value, str):
                    continue
                for key in LOCAL_ID.findall(value):
                    if key in item_ids:
                        protected.add(key)
                    elif key in revision_items:
                        protected.add(revision_items[key])
    return protected


def apply(store: WorkspaceStore, plan: dict, batch: str) -> dict:
    if plan.get("format") != FORMAT or not isinstance(plan.get("decisions"), list):
        raise ValueError("整理计划格式无效")
    decisions = {row["item_id"]: row for row in plan["decisions"]}
    if len(decisions) != plan.get("expected_count") or len(decisions) != len(plan["decisions"]):
        raise ValueError("整理计划条目数量不一致或标识重复")
    for item_id, row in decisions.items():
        disposition, canonical = row["disposition"], row.get("canonical_item_id")
        if disposition not in DISPOSITIONS or not row.get("reason") or not isinstance(row.get("evidence"), dict):
            raise ValueError("整理决定不完整")
        if disposition == "merge":
            if canonical not in decisions or canonical == item_id or decisions[canonical]["disposition"] in HIDDEN:
                raise ValueError("归并目标须为保留的独立资料")
        elif canonical is not None:
            raise ValueError("主版本只能绑定归并条目")

    with store.connection(write=True) as db:
        for statement in SCHEMA:
            db.execute(statement)
        live = {
            row["id"]: (row["revision_id"], row["source_hash"], row["text_hash"], row["domain"])
            for row in db.execute(
                "SELECT i.id,i.revision_id,i.source_hash,i.primary_topic AS domain,r.text_hash FROM items i JOIN item_revisions r ON r.revision_id=i.revision_id"
            )
        }
        expected = {
            item_id: (row["revision_id"], row["source_hash"], row["text_hash"], row["domain"])
            for item_id, row in decisions.items()
        }
        if live != expected:
            raise ValueError("文档范围或版本已变更，请重新生成整理计划")
        values = {
            item_id: (row["revision_id"], batch, row["disposition"], row.get("canonical_item_id"), row["reason"], _json(row["evidence"]))
            for item_id, row in decisions.items()
        }
        existing = {
            row[0]: tuple(row[1:])
            for row in db.execute("SELECT item_id,revision_id,batch_id,disposition,canonical_item_id,reason,evidence FROM library_curation")
        }
        if existing:
            if existing == values:
                return {"batch": batch, "applied": 0, "status": "already_applied"}
            raise ValueError("存在其他整理记录，拒绝覆盖")
        hidden_ids = {item_id for item_id, row in decisions.items() if row["disposition"] in HIDDEN}
        if _representative_references(db, hidden_ids):
            raise ValueError("归档或归并计划包含已有引用的资料，请重新核对")
        curated_at = _now()
        db.executemany(
            """INSERT INTO library_curation
               (item_id,revision_id,batch_id,disposition,canonical_item_id,reason,evidence,curated_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            ((item_id, *record, curated_at) for item_id, record in values.items()),
        )
    store.sync_search(reconcile=True)
    return {"batch": batch, "applied": len(values), "dispositions": dict(Counter(row["disposition"] for row in decisions.values()))}


def restore(store: WorkspaceStore, batch: str) -> dict:
    with store.connection(write=True) as db:
        for statement in SCHEMA:
            db.execute(statement)
        count = db.execute("DELETE FROM library_curation WHERE batch_id=?", (batch,)).rowcount
    store.sync_search(reconcile=True)
    return {"batch": batch, "restored_records": count}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--batch", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("apply").add_argument("plan", type=Path)
    commands.add_parser("restore")
    args = parser.parse_args()
    if not BATCH.fullmatch(args.batch) or not (args.workspace / "runtime.sqlite").is_file():
        parser.error("批次标识或工作区数据库无效")
    store = WorkspaceStore(args.workspace)
    try:
        result = apply(store, json.loads(args.plan.read_text(encoding="utf-8")), args.batch) if args.command == "apply" else restore(store, args.batch)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.exit(1, f"资料整理未提交：{exc}\n")
    print(_json(result))


if __name__ == "__main__":
    main()
