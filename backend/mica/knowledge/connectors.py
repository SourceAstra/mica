"""外部只读知识接入（Markdown / Obsidian / AstraWiki）与单向不覆盖导出（§14）。"""

from __future__ import annotations

import hashlib
import json
import os
import re
from mica.ingest.http_client import build_http_client
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.workspace import MAX_TEXT_BYTES, WorkspaceError, WorkspaceStore, _id, _json, _now

CONNECTOR_TYPES = ("markdown", "obsidian", "astrawiki")
EXPORT_MANIFEST = ".mica-export-manifest.json"


class ConnectorStore:
    def __init__(self, workspace: WorkspaceStore, knowledge: KnowledgeStore):
        self.workspace = workspace
        self.knowledge = knowledge

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS external_connectors (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    adapter TEXT NOT NULL,
                    scope_ref TEXT NOT NULL,
                    status TEXT NOT NULL,
                    epoch INTEGER NOT NULL DEFAULT 1,
                    capabilities TEXT NOT NULL,
                    last_probe_at TEXT,
                    last_scan_at TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS external_documents (
                    id TEXT PRIMARY KEY,
                    connector_id TEXT NOT NULL REFERENCES external_connectors(id),
                    external_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    source_uri TEXT NOT NULL,
                    metadata TEXT NOT NULL,
                    trust_state TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    UNIQUE(connector_id, external_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS import_runs (
                    id TEXT PRIMARY KEY,
                    connector_id TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    inventory_hash TEXT NOT NULL,
                    state TEXT NOT NULL,
                    summary_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS export_runs (
                    id TEXT PRIMARY KEY,
                    target_dir TEXT NOT NULL,
                    page_count INTEGER NOT NULL,
                    manifest_hash TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )

    @staticmethod
    def _safe_dir(raw: str) -> Path:
        if not raw.strip():
            raise WorkspaceError("目录路径不能为空", 422)
        p = Path(os.path.abspath(raw.strip()))
        for part in (p, *p.parents):
            if part.is_symlink():
                raise WorkspaceError("外部只读目录及其父路径不得为符号链接", 403)
        if not p.is_dir():
            raise WorkspaceError("指定外部目录不存在或不可访问", 404)
        return p

    @staticmethod
    def _row_view(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "adapter": row["adapter"],
            "scope_ref": row["scope_ref"],
            "status": row["status"],
            "epoch": row["epoch"],
            "capabilities": json.loads(row["capabilities"]),
            "last_probe_at": row["last_probe_at"],
            "last_scan_at": row["last_scan_at"],
            "last_error": row["last_error"],
            "created_at": row["created_at"],
        }

    def list_connectors(self) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM external_connectors ORDER BY created_at DESC"
            ).fetchall()
        return [self._row_view(r) for r in rows]

    def register(
        self, *, name: str, adapter: str, scope_ref: str
    ) -> dict[str, Any]:
        name, scope_ref = name.strip(), scope_ref.strip()
        if not name or not scope_ref or len(name) > 200:
            raise WorkspaceError("连接器名称与路径/地址不能为空", 422)
        if adapter not in CONNECTOR_TYPES:
            raise WorkspaceError("仅支持 markdown、obsidian 或 astrawiki 只读连接器", 422)
        if adapter in ("markdown", "obsidian"):
            canonical_scope = str(self._safe_dir(scope_ref))
            if (Path(canonical_scope) / EXPORT_MANIFEST).exists():
                raise WorkspaceError("禁止挂载 Mica 自身导出目录作为外部只读输入（防自引用循环）", 409)
        else:
            parts = urlsplit(scope_ref)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise WorkspaceError("AstraWiki 地址格式无效", 422)
            canonical_scope = scope_ref.rstrip("/")

        caps = {
            "read": True,
            "enumerate": True,
            "stable_identity": adapter != "markdown",
            "revision": True,
            "readonly": True,
        }
        cid = _id()
        ts = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO external_connectors VALUES (?,?,?,?,?,1,?,NULL,NULL,NULL,?)",
                (cid, name, adapter, canonical_scope, "registered", _json(caps), ts),
            )
            row = db.execute("SELECT * FROM external_connectors WHERE id=?", (cid,)).fetchone()
        return self._row_view(row)

    def probe(self, connector_id: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT * FROM external_connectors WHERE id=?", (connector_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("连接器不存在", 404)
        status = "available"
        err = None
        if row["adapter"] in ("markdown", "obsidian"):
            try:
                p = self._safe_dir(row["scope_ref"])
                if not os.access(p, os.R_OK):
                    status, err = "forbidden", "目录缺少读取权限"
            except WorkspaceError as exc:
                status, err = "unavailable", str(exc)
        else:
            try:
                health_url = row["scope_ref"] + "/api/v1/health"
                with build_http_client(5.0, target_url=health_url, allow_proxy=False) as client:
                    resp = client.get(health_url, headers={"User-Agent": "Mica/0.1"})
                    if not 200 <= resp.status_code < 300:
                        status, err = "unavailable", f"HTTP {resp.status_code}"
            except Exception as exc:
                status, err = "unavailable", f"连接不可达：{type(exc).__name__}（不影响 Mica 核心库）"

        with self.workspace.connection(write=True) as db:
            db.execute(
                "UPDATE external_connectors SET status=?, last_probe_at=?, last_error=? WHERE id=?",
                (status, _now(), err, connector_id),
            )
            updated = db.execute(
                "SELECT * FROM external_connectors WHERE id=?", (connector_id,)
            ).fetchone()
        return self._row_view(updated)

    def scan(self, connector_id: str, *, limit: int = 100) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT * FROM external_connectors WHERE id=?", (connector_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("连接器不存在", 404)
            if row["status"] == "revoked":
                raise WorkspaceError("该外部连接器已撤销授权", 403)
        docs: list[dict[str, Any]] = []
        if row["adapter"] in ("markdown", "obsidian"):
            root = self._safe_dir(row["scope_ref"])
            for path in sorted(root.rglob("*.md")):
                if len(docs) >= limit:
                    break
                rel = path.relative_to(root).as_posix()
                if any(part.startswith(".") for part in Path(rel).parts):
                    continue
                if (path.parent / EXPORT_MANIFEST).exists() or path.is_symlink():
                    continue
                try:
                    raw = path.read_bytes()
                    if len(raw) > MAX_TEXT_BYTES:
                        continue
                    text = raw.decode("utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                rev = hashlib.sha256(raw).hexdigest()
                title = path.stem
                wikilinks = re.findall(r"\[\[([^\]]+)\]\]", text)[:20] if row["adapter"] == "obsidian" else []
                docs.append(
                    {
                        "external_id": rel,
                        "title": title,
                        "revision": rev,
                        "source_uri": path.as_uri(),
                        "metadata": {"size": len(raw), "wikilinks": wikilinks, "path": rel},
                    }
                )
        else:
            # AstraWiki 可选只读接口探测
            try:
                topics_url = row["scope_ref"] + "/api/v1/topics"
                with build_http_client(5.0, target_url=topics_url, allow_proxy=False) as client:
                    resp = client.get(topics_url, headers={"User-Agent": "Mica/0.1"})
                    resp.raise_for_status()
                    payload = resp.json()
                topics = payload if isinstance(payload, list) else payload.get("topics", [])
                for t in topics[:limit]:
                    tid = str(t.get("id") or t.get("slug") or "")
                    if not tid:
                        continue
                    docs.append(
                        {
                            "external_id": tid,
                            "title": str(t.get("title") or tid),
                            "revision": str(t.get("updated_at") or _now()),
                            "source_uri": f"{row['scope_ref']}/topics/{tid}",
                            "metadata": {"readonly_source": "astrawiki"},
                        }
                    )
            except Exception as exc:
                with self.workspace.connection(write=True) as db:
                    db.execute(
                        "UPDATE external_connectors SET status='unavailable', last_error=? WHERE id=?",
                        (f"只读扫描失败：{type(exc).__name__}", connector_id),
                    )
                raise WorkspaceError(f"AstraWiki 只读扫描不可用：{type(exc).__name__}", 503)

        ts = _now()
        with self.workspace.connection(write=True) as db:
            for d in docs:
                db.execute(
                    "INSERT OR REPLACE INTO external_documents VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        _id(),
                        connector_id,
                        d["external_id"],
                        d["title"],
                        d["revision"],
                        d["source_uri"],
                        _json(d["metadata"]),
                        "user_owned_readonly",
                        ts,
                    ),
                )
            db.execute(
                "UPDATE external_connectors SET status='available', last_scan_at=?, last_error=NULL WHERE id=?",
                (ts, connector_id),
            )
        return {"connector_id": connector_id, "scanned_count": len(docs), "documents": docs}

    def list_documents(self, connector_id: str) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM external_documents WHERE connector_id=? ORDER BY external_id",
                (connector_id,),
            ).fetchall()
        return [
            dict(r) | {"metadata": json.loads(r["metadata"])}
            for r in rows
        ]

    def revoke(self, connector_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT * FROM external_connectors WHERE id=?", (connector_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("连接器不存在", 404)
            db.execute(
                "UPDATE external_connectors SET status='revoked', epoch=epoch+1 WHERE id=?",
                (connector_id,),
            )
            db.execute(
                "UPDATE external_documents SET trust_state='revoked' WHERE connector_id=?",
                (connector_id,),
            )
            updated = db.execute(
                "SELECT * FROM external_connectors WHERE id=?", (connector_id,)
            ).fetchone()
        return self._row_view(updated)

    def import_dry_run(self, *, connector_id: str, domain: str) -> dict[str, Any]:
        domain = domain.strip()
        if not domain:
            raise WorkspaceError("请指定目标导入领域", 422)
        docs = self.list_documents(connector_id)
        if not docs:
            raise WorkspaceError("该连接器尚未扫描到可导入文档，请先执行扫描", 409)
        valid_docs = [d for d in docs if d["trust_state"] != "revoked"]
        inventory_hash = hashlib.sha256(
            _json([(d["external_id"], d["revision"]) for d in valid_docs]).encode()
        ).hexdigest()
        run_id = _id()
        summary = {
            "count": len(valid_docs),
            "domain": domain,
            "trust_state": "user_owned_readonly_candidate",
            "samples": [{"external_id": d["external_id"], "title": d["title"]} for d in valid_docs[:10]],
        }
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO import_runs VALUES (?,?,?,?,?,?,?)",
                (run_id, connector_id, domain, inventory_hash, "dry_run", _json(summary), _now()),
            )
        return {"id": run_id, "inventory_hash": inventory_hash, "summary": summary}

    def approve_import(self, run_id: str, *, inventory_hash: str) -> dict[str, Any]:
        with self.workspace.connection() as db:
            run = db.execute("SELECT * FROM import_runs WHERE id=?", (run_id,)).fetchone()
            if run is None:
                raise WorkspaceError("导入计划不存在", 404)
            if run["inventory_hash"] != inventory_hash:
                raise WorkspaceError("外部清单已变更，请重新执行 dry-run", 409)
            if run["state"] == "approved":
                return {"id": run_id, "state": "approved", "summary": json.loads(run["summary_json"])}
            conn = db.execute(
                "SELECT * FROM external_connectors WHERE id=?", (run["connector_id"],)
            ).fetchone()
            if conn is None or conn["status"] == "revoked":
                raise WorkspaceError("连接器已撤权，禁止导入", 403)
            docs = self.list_documents(run["connector_id"])

        imported = 0
        if conn["adapter"] in ("markdown", "obsidian"):
            root = self._safe_dir(conn["scope_ref"])
            staged: list[tuple[Any, Any, bytes]] = []
            read_errors: list[dict[str, str]] = []
            for d in docs:
                if d["trust_state"] == "revoked":
                    continue
                target = root / d["external_id"]
                if not target.is_file() or target.is_symlink():
                    continue
                try:
                    raw = target.read_bytes()
                except OSError as exc:
                    read_errors.append({"file": str(d["external_id"]), "error": str(exc)})
                    continue
                staged.append((d, target, raw))
            if read_errors:
                detail = "; ".join(f"{e['file']}: {e['error']}" for e in read_errors[:5])
                raise WorkspaceError(f"导入中止，以下文件不可读取（未写入任何资料）：{detail}", 422)
            for d, target, raw in staged:
                text = raw.decode("utf-8", errors="replace")
                self.workspace.import_item(
                    filename=target.name,
                    title=d["title"],
                    domain=run["domain"],
                    media_type="text/markdown",
                    data=raw,
                    text=text,
                    origin="external_readonly",
                    origin_url=d["source_uri"],
                    visibility="local_only",
                )
                imported += 1

        with self.workspace.connection(write=True) as db:
            db.execute("UPDATE import_runs SET state='approved' WHERE id=?", (run_id,))
        return {"id": run_id, "state": "approved", "imported_count": imported}

    def export_bundle(self, *, domain: str = "", target_dir: str = "") -> dict[str, Any]:
        """单向独立导出到新建版本目录，绝不覆盖任何已有文件。"""
        entries = []
        offset = 0
        while True:
            page = self.knowledge.list_entries(topic=domain, query="", offset=offset)
            entries.extend(page["entries"])
            offset = page["next_offset"]
            if offset is None:
                break
        stamp = _now().replace(":", "-").replace(".", "-")
        if target_dir.strip():
            base = self._safe_dir(target_dir)
            out_dir = base / f"mica-export-{stamp}"
        else:
            out_dir = self.workspace.root / "exports" / f"mica-export-{stamp}"
        if out_dir.exists():
            raise WorkspaceError("导出目标目录已存在，拒绝覆盖", 409)
        out_dir.mkdir(parents=True, exist_ok=False)

        manifest_files = []
        for entry in entries:
            detail = self.knowledge.get(entry["id"])
            fname = f"{entry['id']}.md"
            fpath = out_dir / fname
            with fpath.open("xb") as f:
                f.write(detail["markdown"].encode("utf-8"))
            manifest_files.append(
                {
                    "page_id": entry["id"],
                    "revision_id": entry["revision_id"],
                    "file": fname,
                    "title": entry["title"],
                    "domain": entry.get("primary_topic") or "未分类",
                }
            )
        manifest = {
            "format": "mica.export-bundle/1",
            "exported_at": _now(),
            "readonly_export": True,
            "files": manifest_files,
        }
        encoded = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
        with (out_dir / EXPORT_MANIFEST).open("xb") as f:
            f.write(encoded)
        m_hash = hashlib.sha256(encoded).hexdigest()
        run_id = _id()
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO export_runs VALUES (?,?,?,?,'succeeded',?)",
                (run_id, str(out_dir), len(manifest_files), m_hash, _now()),
            )
        return {
            "id": run_id,
            "target_dir": str(out_dir),
            "page_count": len(manifest_files),
            "manifest_hash": m_hash,
        }
