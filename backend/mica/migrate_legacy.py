"""显式运行的本机 V1 归档迁移；只读取封存包，不读取旧版活动目录。"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import fcntl
import io
import json
import mimetypes
import os
import re
from shutil import which
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
import uuid
import xml.etree.ElementTree as ET
import zipfile

from .knowledge.source_excerpt import page_text
from .knowledge.sources import DomainBranchStore
from .knowledge.workspace import MAX_TEXT_BYTES, WorkspaceStore


def timestamp(value):
    if isinstance(value, int):
        return datetime.fromtimestamp(value / 1_000_000_000, timezone.utc).isoformat(timespec="microseconds")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="microseconds")


def pdf_text(data):
    executable = which("pdftotext")
    if executable is None:
        return ""
    with tempfile.TemporaryFile() as original, tempfile.TemporaryFile() as output:
        original.write(data)
        original.seek(0)
        subprocess.run([executable, "-enc", "UTF-8", "-", "-"], stdin=original,
                       stdout=output, stderr=subprocess.DEVNULL, timeout=20, check=True)
        output.seek(0)
        return output.read(MAX_TEXT_BYTES + 4).decode("utf-8", errors="ignore")


def extract(path, data):
    suffix = PurePosixPath(path).suffix.lower()
    if data.startswith(b"%PDF-"):
        return pdf_text(data), "application/pdf"
    if suffix == ".pptx":
        with zipfile.ZipFile(io.BytesIO(data)) as slides:
            names = sorted(n for n in slides.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
            text = "\n\n".join("\n".join(e.text or "" for e in ET.fromstring(slides.read(n)).iter() if e.tag.endswith("}t")) for n in names)
        return text, "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    value = data.decode("utf-8-sig")
    if suffix in (".html", ".htm", ".wechat") or "<html" in value[:4096].lower() or "<!doctype html" in value[:4096].lower():
        return page_text(value)[0], "text/html"
    return value, mimetypes.guess_type(path)[0] or "text/plain"


def document_title(path, text):
    if path.endswith(".json"):
        try:
            value = json.loads(text)
            if isinstance(value, dict) and isinstance(value.get("title"), str):
                return value["title"][:500]
        except ValueError:
            pass
    front = re.match(r"\A---\s*\n(.*?)\n---(?:\s*\n|$)", text, re.S)
    title = re.search(r"^title:\s*(.+?)\s*$", front.group(1), re.M) if front else None
    title = title or re.search(r"^#\s+(.+?)\s*#*\s*$", text, re.M)
    return (title.group(1).strip("\"'") if title else PurePosixPath(path).stem)[:500]


class Migration:
    def __init__(self, root, archive):
        self.archive = archive
        self.store = WorkspaceStore(root)
        self.store.open()
        self.branches = DomainBranchStore(self.store)
        self.branches.open()
        self.topics = {}
        self.rows = {}
        self.counts = Counter()
        with self.store.connection() as db:
            self.by_pair = {(r["source_hash"], r["domain"]): r["id"] for r in db.execute("SELECT id,source_hash,domain FROM items")}
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        self.receipt = archive / f"receipt-{stamp}-{uuid.uuid4().hex[:8]}.jsonl"
        self.stream = os.fdopen(os.open(self.receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8")

    def record(self, **row):
        self.stream.write(json.dumps({"schema": 1, **row}, ensure_ascii=False) + "\n")
        self.stream.flush()
        os.fsync(self.stream.fileno())
        self.counts[row["result"]] += 1
        if sum(self.counts.values()) % 100 == 0:
            print(json.dumps({"processed": sum(self.counts.values()), "counts": dict(self.counts)}, ensure_ascii=False), flush=True)

    def locate(self, path, scope=None):
        parts = PurePosixPath(path).parts
        slug = scope
        if len(parts) > 2 and parts[0] == "topics":
            slug = parts[1]
        if len(parts) > 3 and parts[:2] in (("wiki", "topics"), ("wiki", "published")):
            slug = parts[2]
        if slug in self.topics:
            t = self.topics[slug]
            return t["domain"], {"topic_slug": slug, "branch_id": t["branch_id"]}
        category = None
        if parts and parts[0] == "archive" and len(parts) > 1:
            category = (parts[1] if parts[1] in self.archive_categories else None) if len(parts) > 2 else next((c for c in self.archive_categories if parts[1].startswith(c + "__")), None)
        if parts[:2] == ("wiki", "archive") and len(parts) > 2:
            category = next((c for c in self.archive_categories if parts[2].startswith(c + "__")), None)
        if category:
            return "旧版归档·" + category, {}
        if parts[:2] == ("wiki", "archive") or (parts and parts[0] == "archive"):
            return "旧版归档", {}
        if (parts and parts[0] == "intel") or parts[:2] == ("wiki", "intel"):
            return "历史情报", {}
        return "旧版未分类", {}

    def ingest(self, *, source, path, data, date, scope=None, extra=None, text=None, updated=None, title=None):
        digest = hashlib.sha256(data).hexdigest()
        domain, association = self.locate(path, scope)
        pair = digest, domain
        if pair in self.by_pair:
            self.record(source=source, path=path, sha256=digest, domain=domain, item_id=self.by_pair[pair], result="indexed_alias")
            return
        metadata = {"schema": 1, "path": path, "collection": source, "created_at": timestamp(date), "updated_at": timestamp(updated or date), "time_basis": "historical_source", **association, **(extra or {})}
        warning = None
        try:
            if text is None:
                try:
                    text, media = extract(path, data)
                except Exception as exc:
                    text, media = "", mimetypes.guess_type(path)[0] or "application/octet-stream"
                    warning = f"{type(exc).__name__}: {str(exc)[:300]}"
            else:
                media = "text/markdown"
            metadata["text_truncated"] = len(text.encode("utf-8")) > MAX_TEXT_BYTES
            if not text.strip():
                warning = warning or "text_unavailable"
            item = self.store.import_item(filename=PurePosixPath(path).name, title=title or document_title(path, text), domain=domain, media_type=media, data=data, text=text, legacy=metadata)
            self.by_pair[pair] = item["id"]
            self.record(source=source, path=path, sha256=digest, item_id=item["id"], domain=domain, result="indexed", status=item["status"], warning=warning, legacy=metadata)
        except Exception as exc:
            self.record(source=source, path=path, sha256=digest, domain=domain, result="error", error=f"{type(exc).__name__}: {str(exc)[:300]}")

    def run(self):
        self.rows = {r["path"]: r for r in (json.loads(l) for l in (self.archive / "inventory.jsonl").read_text().splitlines())}
        self.archive_categories = sorted({PurePosixPath(p).parts[1] for p in self.rows if p.startswith("archive/")}, key=len, reverse=True)
        with zipfile.ZipFile(self.archive / "legacy-files.zip") as files:
            if set(files.namelist()) != set(self.rows):
                raise ValueError("归档与清单路径不一致")
            for path in files.namelist():
                if path.startswith("topics/") and path.endswith("/topic.json"):
                    topic = json.loads(files.read(path))
                    if topic.get("slug") != PurePosixPath(path).parts[1]:
                        raise ValueError("专题路径与标识不一致")
                    branch = self.branches.create(domain=topic["domain"], name=topic["title"])
                    self.topics[topic["slug"]] = {**topic, "branch_id": branch["id"]}
                    self.record(source="topics", path=path, result="branch", branch_id=branch["id"], domain=topic["domain"])
            for path, row in self.rows.items():
                data = files.read(path)
                digest = hashlib.sha256(data).hexdigest()
                if len(data) != row["bytes"] or digest != row["sha256"]:
                    raise ValueError("归档完整性校验失败")
                suffix = PurePosixPath(path).suffix.lower()
                head = data[:4096].lstrip().lower()
                content = suffix in (".md", ".txt", ".pdf", ".html", ".htm", ".wechat", ".pptx") or head.startswith((b"<!doctype html", b"<html"))
                parts = PurePosixPath(path).parts
                knowledge_json = suffix == ".json" and (
                    (path.startswith("intel/") and parts[1] in ("digest", "triage", "raw"))
                    or path == "topics/registry.json"
                    or (path.startswith("topics/") and (parts[-1] == "topic.json" or (len(parts) > 3 and parts[2] == "sources" and parts[-1] not in ("img_urls.json",))))
                )
                if data and (content or knowledge_json):
                    self.ingest(source="legacy-files", path=path, data=data, date=row["mtime_ns"], extra={"inventory_sha256": digest})
                else:
                    self.record(source="legacy-files", path=path, sha256=digest, result="archive_only", bytes=len(data))
        with zipfile.ZipFile(self.archive / "awiki-history.zip") as history_zip:
            history = json.loads(history_zip.read("history.json"))
            releases = {r["id"]: r for r in history["releases"]}
            self.record(source="awiki", path="history.json", result="history_manifest", history=history)
            for entry in history["files"]:
                digest = entry["raw_sha256"]
                data = history_zip.read(f"blobs/{digest}.md")
                if hashlib.sha256(data).hexdigest() != digest:
                    raise ValueError("历史版本完整性校验失败")
                owners = entry.get("ownership") or [{}]
                members = entry.get("members") or []
                dates = [releases[m["release_id"]]["created_at"] for m in members if m.get("release_id") in releases]
                if not dates:
                    dates = [r["created_at"] for r in history["releases"] if r["bundle_id"] == entry["bundle_id"]]
                for owner in owners:
                    domain, _ = self.locate(entry["path"], owner.get("scope"))
                    if (digest, domain) not in self.by_pair:
                        snapshot = (self.archive / "awiki-history.zip").stat().st_mtime_ns
                        self.ingest(source="awiki", path=entry["path"], data=data, date=min(dates) if dates else snapshot, updated=max(dates) if dates else snapshot, scope=owner.get("scope"), extra={"history_file_id": entry["id"], "time_basis": "awiki_release" if dates else "archive_snapshot", "historical_publication": "released" if members else "unpublished"})
                    self.record(source="awiki", path=entry["path"], sha256=digest, domain=domain, result="history_link" if (digest, domain) in self.by_pair else "history_unlinked", item_id=self.by_pair.get((digest, domain)), file_id=entry["id"], ownership=owner, members=members, historical_publication="released" if members else "unpublished")
        chats = json.loads((self.archive / "chat-history.json").read_text())
        for session in chats["sessions"]:
            messages = [m for m in chats["messages"] if m["session_id"] == session["id"]]
            messages.sort(key=lambda m: (m["created_at"], str(m["id"])))
            payload = {"schema": chats["schema"], "session": session, "messages": messages}
            data = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2).encode()
            text = "# " + session["title"] + "\n\n" + "\n\n".join(f"## {m['role']} · {m['created_at']}\n\n{m['content']}\n\n出处与运行字段：{json.dumps({k:v for k,v in m.items() if k != 'content'}, ensure_ascii=False)}" for m in messages)
            self.ingest(source="chat-history", path=f"chat/{session['id'].replace(':', '-')}.json", data=data, text=text, date=session["created_at"], updated=session["updated_at"], scope=session.get("scope_slug"), title=session["title"], extra={"session_id": session["id"]})
        self.record(source="migration", path=str(self.archive), result="completed_with_errors" if self.counts["error"] else "complete", counts=dict(self.counts))


def run_locked(args):
    migration = Migration(args.workspace, args.archive)
    try:
        migration.run()
    except BaseException as exc:
        migration.record(source="migration", path=str(args.archive), result="fatal", error=f"{type(exc).__name__}: {str(exc)[:300]}")
        raise
    finally:
        migration.stream.close()
        print(json.dumps({"receipt": str(migration.receipt), "counts": dict(migration.counts)}, ensure_ascii=False), flush=True)
    if migration.counts["error"]:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    fd = os.open(args.workspace / ".gc-maintenance.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            run_locked(args)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
