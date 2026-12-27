"""本地工作区一致性备份；不启动应用，不修改来源工作区。

归档含 SQLite online backup 快照及全部有效 CAS 对象，包括历史与未引用对象。
归档可能包含私材；仅写用户指定本地路径，不提供外发能力。
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import os
import re
import sqlite3
import stat
import tempfile
import time
import uuid
import zipfile
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit

from .platform_compat import file_lock, fsync_file, sync_dir

DEFAULT_DATA = Path(__file__).resolve().parents[2] / ".data"
LEGACY_FORMAT = "mica.workspace-backup/1"
FORMAT = "mica.workspace-backup/2"
SHARDED_FORMAT = "mica.workspace-backup/3"
SUPPORTED_FORMATS = (LEGACY_FORMAT, FORMAT, SHARDED_FORMAT)
DEFAULT_VOLUME_BYTES = 4 * 1024**3
V1_EXCLUDED = ("catalog.d", "figures")
V2_INCLUDES = ("runtime.sqlite", "objects/sha256", "catalog.d", "figures", "skills", "llm_providers")
MAX_FILES = 100_000
MAX_BYTES = 20 * 1024**3
MAX_MANIFEST = 32 * 1024**2
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
OBJECT = re.compile(r"objects/sha256/([0-9a-f]{2})/([0-9a-f]{62})\Z")
CATALOG_FILE = re.compile(r"catalog\.d/(?:packs/)?(?!\.)[^/\\:\x00]+\.toml\Z")
FIGURE_FILE = re.compile(
    r"figures/(?:_shared/)?[0-9a-f]{32}/(?!\.)[^/\\\x00]+\.(?:png|jpe?g|webp|svg|gif)\Z",
    re.IGNORECASE,
)
from .skills.spec import VALID_SKILL_SLOTS

_BACKUP_SKILL_SLOTS = "|".join((*VALID_SKILL_SLOTS, "briefing"))
SKILL_FILE = re.compile(
    rf"skills/(?:{_BACKUP_SKILL_SLOTS})/[a-z0-9][a-z0-9_-]{{0,63}}/(?:SKILL\.md|references/(?!\.)[^/\\:\x00]+\.md)\Z"
)
PROVIDER_FILE = "llm_providers/providers.json"
REFERENCES = {
    "items": ("source_hash",),
    "paper_downloads": ("source_hash",),
    "reading_source_revisions": ("source_hash", "text_hash"),
    "item_revisions": ("text_hash",),
    "output_revisions": ("body_hash",),
    "knowledge_revisions": ("body_hash",),
    "studio_audits": ("object_hash",),
    "studio_releases": ("object_hash",),
}


class BackupError(Exception):
    pass


def _safe_path(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for part in (path, *path.parents):
        if part.is_symlink():
            raise BackupError("路径及其父目录不得为符号链接")
    return path


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect(path: Path):
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def metadata_digests(db: sqlite3.Connection) -> Iterator[str]:
    """统一枚举可选 CAS 引用；可选结构字段缺省，损坏数据阻断删除。"""
    if any(row[1] == "original_hash" for row in db.execute("PRAGMA table_info(mobile_inbox_items)")):
        for (digest,) in db.execute("SELECT DISTINCT original_hash FROM mobile_inbox_items WHERE original_hash<>''"):
            if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                raise BackupError("手机收件箱原件摘要无效")
            yield digest
    for table, column in (("item_revisions", "metadata"), ("knowledge_revisions", "metadata"), ("reading_source_revisions", "extraction_json")):
        columns = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
        if column not in columns:
            if columns and column == "metadata":
                raise BackupError(f"工作区元数据列缺失：{table}.{column}")
            continue
        for (raw,) in db.execute(f'SELECT "{column}" FROM "{table}"'):
            if column == "extraction_json" and raw in (None, ""):
                continue
            try:
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError("元数据必须为对象")
                if column == "metadata":
                    digest = value.get("source_sha256")
                    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                        raise ValueError("原始资料摘要无效")
                    yield digest
                    value = value.get("extraction", {})
                    if value is None:
                        value = {}
                    if not isinstance(value, dict):
                        raise ValueError("提取元数据必须为对象")
                digest = value.get("structure_hash")
                if digest not in (None, ""):
                    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                        raise ValueError("结构摘要无效")
                    yield digest
            except (ValueError, TypeError, RecursionError) as exc:
                raise BackupError(f"CAS 引用元数据损坏：{table}.{column}") from exc


def _check_database(path: Path, digests: set[str] | Path) -> None:
    with closing(_connect(path)) as db:
        try:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise BackupError("SQLite 完整性校验失败")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise BackupError("SQLite 引用完整性校验失败")
            if db.execute("PRAGMA user_version").fetchone()[0] != 2:
                raise BackupError("工作区数据库版本不受支持")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"items", "item_revisions", "outputs", "output_revisions"} <= tables:
                raise BackupError("归档不含完整工作区主表")
            use_sql_digests = isinstance(digests, Path)
            if use_sql_digests:
                # 10W+ 对象改用临时磁盘表只读挂载校验，避免全量 CAS 摘要集合撑爆内存
                db.execute("ATTACH DATABASE ? AS cas_ref", (digests.as_uri() + "?mode=ro",))

            def _has_digest(d: str) -> bool:
                if use_sql_digests:
                    return db.execute("SELECT 1 FROM cas_ref.cas_digests WHERE digest=?", (d,)).fetchone() is not None
                return d in digests  # type: ignore[operator]

            for table, columns in REFERENCES.items():
                if table not in tables:
                    continue
                actual = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
                if not set(columns) <= actual:
                    raise BackupError(f"工作区表结构不兼容：{table}")
                for column in columns:
                    if use_sql_digests:
                        bad = db.execute(
                            f'''SELECT "{column}" FROM "{table}"
                                WHERE "{column}" IS NULL
                                   OR length("{column}")<>64
                                   OR NOT EXISTS (SELECT 1 FROM cas_ref.cas_digests c WHERE c.digest="{table}"."{column}")
                                LIMIT 1'''
                        ).fetchone()
                        if bad is not None or db.execute(
                            f'''SELECT "{column}" FROM "{table}" WHERE "{column}" GLOB '*[^0-9a-f]*' LIMIT 1'''
                        ).fetchone() is not None:
                            raise BackupError(f"CAS 引用缺失或无效：{table}.{column}")
                    else:
                        for (digest,) in db.execute(f'SELECT DISTINCT "{column}" FROM "{table}"'):
                            if not isinstance(digest, str) or not DIGEST.fullmatch(digest) or not _has_digest(digest):
                                raise BackupError(f"CAS 引用缺失或无效：{table}.{column}")
            for digest in metadata_digests(db):
                if not _has_digest(digest):
                    raise BackupError("历史原始资料或结构对象缺失")
        except (sqlite3.Error, ValueError, TypeError, AttributeError) as exc:
            raise BackupError("工作区数据库结构或元数据无效") from exc


def _iter_inventory(data: Path, *, max_files: int | None = MAX_FILES) -> Iterator[tuple[str, Path]]:
    root = _safe_path(data / "objects" / "sha256")
    if not root.is_dir():
        raise BackupError("CAS 对象目录不存在")
    count = 0
    for prefix in sorted(root.iterdir()):
        if prefix.is_symlink() or not prefix.is_dir() or not re.fullmatch(r"[0-9a-f]{2}", prefix.name):
            raise BackupError("CAS 目录含非规范路径")
        for path in sorted(prefix.iterdir()):
            if path.name.startswith(".pending-") and not path.is_symlink():
                continue  # 原子安装前的临时文件不属于持久 CAS。
            if path.is_symlink() or not path.is_file() or not re.fullmatch(r"[0-9a-f]{62}", path.name):
                raise BackupError("CAS 目录含非规范对象；请在写入结束后重试")
            count += 1
            if max_files is not None and count >= max_files:
                raise BackupError("归档对象数量超过上限")
            yield path.relative_to(data).as_posix(), path
    optional: dict[str, Path] = {}
    _collect_optional_assets(data, optional, max_files=max_files, current_count=count)
    yield from optional.items()


def _inventory(data: Path) -> dict[str, Path]:
    return dict(_iter_inventory(data, max_files=MAX_FILES))


def _is_safe_archive_path(name: str, fmt: str) -> bool:
    if not name or name.startswith("/") or "\\" in name or ".." in name.split("/"):
        return False
    if name == "runtime.sqlite" or OBJECT.fullmatch(name) is not None:
        return True
    if fmt in (FORMAT, SHARDED_FORMAT):
        return CATALOG_FILE.fullmatch(name) is not None or FIGURE_FILE.fullmatch(name) is not None or SKILL_FILE.fullmatch(name) is not None or name == PROVIDER_FILE
    return False


def _provider_backup_payload(spec) -> dict:
    from .packs.codec import assert_no_forbidden_keys

    def check(value):
        if isinstance(value, dict):
            for key, child in value.items():
                normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
                if re.search(r"apikey|secret|password|authorization|credential|cookie|token$", normalized) or normalized == "auth":
                    raise ValueError("厂商声明包含敏感字段")
                check(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                check(child)
        elif isinstance(value, str) and re.search(r"(?i)(?:bearer\s+\S+|sk-[a-z0-9_-]{8,}|(?:api[_-]?key|secret|password|token)\s*[:=]\s*\S+)", value):
            raise ValueError("厂商声明包含明文凭据")
        elif isinstance(value, str) and value.startswith(("http://", "https://")):
            parts = urlsplit(value)
            if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
                raise ValueError("厂商声明地址含凭据或额外参数")

    payload = asdict(spec)
    for key in ("source", "extra"):
        payload.pop(key)
    payload["reasoning_rules"] = [{k: v for k, v in rule.items() if k in (
        "pattern", "wire", "levels", "mandatory", "min_budget", "default_level", "payload_map",
    )} for rule in spec.reasoning_rules]
    payload["pricing"] = [{k: v for k, v in price.items() if k in (
        "prefix", "input_per_1m", "output_per_1m", "cache_read_per_1m", "cache_write_per_1m",
        "input_per_m", "output_per_m", "cache_read_per_m", "cache_write_per_m",
    )} for price in spec.pricing]
    endpoint = urlsplit(spec.base_url)
    if endpoint.username is not None or endpoint.password is not None or endpoint.query or endpoint.fragment:
        raise ValueError("厂商地址包含凭据或额外参数")
    if spec.default_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", spec.default_env):
        raise ValueError("厂商环境变量名无效")
    assert_no_forbidden_keys(payload, status_code=422)
    check(payload)
    return payload


def _collect_optional_assets(
    data: Path,
    files: dict[str, Path],
    *,
    max_files: int | None = MAX_FILES,
    current_count: int = 0,
) -> None:
    """按白名单收集自装知识包（catalog.d/）与工坊配图（figures/）。"""
    def _within_limit() -> bool:
        return max_files is None or (current_count + len(files)) < max_files
    catalog_root = data / "catalog.d"
    if catalog_root.exists() or catalog_root.is_symlink():
        catalog_root = _safe_path(catalog_root)
        if not catalog_root.is_dir():
            raise BackupError("catalog.d 路径无效")
        scan_dirs = [catalog_root]
        packs_sub = catalog_root / "packs"
        if packs_sub.exists() or packs_sub.is_symlink():
            packs_sub = _safe_path(packs_sub)
            if not packs_sub.is_dir():
                raise BackupError("catalog.d/packs 路径无效")
            scan_dirs.append(packs_sub)
        for directory in scan_dirs:
            for path in sorted(directory.iterdir()):
                if path.name == "packs" and directory == catalog_root and not path.is_symlink() and path.is_dir():
                    continue
                if path.name.startswith(".pending-") and not path.is_symlink():
                    continue
                if path.is_symlink():
                    raise BackupError("知识包目录不得包含符号链接")
                if not path.is_file():
                    continue
                rel = path.relative_to(data).as_posix()
                if CATALOG_FILE.fullmatch(rel):
                    files[rel] = path
                    if not _within_limit():
                        raise BackupError("归档对象数量超过上限")

    figures_root = data / "figures"
    if figures_root.exists() or figures_root.is_symlink():
        figures_root = _safe_path(figures_root)
        if not figures_root.is_dir():
            raise BackupError("figures 路径无效")
        fig_dirs: list[Path] = []
        for entry in sorted(figures_root.iterdir()):
            if entry.is_symlink():
                raise BackupError("配图目录不得包含符号链接")
            if not entry.is_dir():
                continue
            if entry.name == "_shared":
                for group_dir in sorted(entry.iterdir()):
                    if group_dir.is_symlink():
                        raise BackupError("共享配图目录不得包含符号链接")
                    if group_dir.is_dir() and re.fullmatch(r"[0-9a-f]{32}", group_dir.name):
                        fig_dirs.append(group_dir)
            elif re.fullmatch(r"[0-9a-f]{32}", entry.name):
                fig_dirs.append(entry)
        for directory in fig_dirs:
            for path in sorted(directory.iterdir()):
                if path.name.startswith(".pending-") and not path.is_symlink():
                    continue
                if path.is_symlink():
                    raise BackupError("配图文件不得为符号链接")
                if not path.is_file():
                    continue
                rel = path.relative_to(data).as_posix()
                if FIGURE_FILE.fullmatch(rel):
                    files[rel] = path
                    if not _within_limit():
                        raise BackupError("归档对象数量超过上限")

    skills_root = data / "skills"
    if skills_root.exists() or skills_root.is_symlink():
        skills_root = _safe_path(skills_root)
        if not skills_root.is_dir():
            raise BackupError("skills 路径无效")
        for slot_dir in sorted(skills_root.iterdir()):
            if slot_dir.is_symlink():
                raise BackupError("技能目录不得包含符号链接")
            if not slot_dir.is_dir():
                continue
            for skill_dir in sorted(slot_dir.iterdir()):
                if skill_dir.is_symlink():
                    raise BackupError("技能目录不得包含符号链接")
                if not skill_dir.is_dir():
                    continue
                skill_md = skill_dir / "SKILL.md"
                if skill_md.is_symlink():
                    raise BackupError("技能文件不得为符号链接")
                if skill_md.is_file():
                    rel = skill_md.relative_to(data).as_posix()
                    if SKILL_FILE.fullmatch(rel):
                        files[rel] = skill_md
                        if not _within_limit():
                            raise BackupError("归档对象数量超过上限")
                refs_dir = skill_dir / "references"
                if refs_dir.is_symlink():
                    raise BackupError("技能参考目录不得为符号链接")
                if refs_dir.is_dir():
                    for ref_file in sorted(refs_dir.iterdir()):
                        if ref_file.is_symlink():
                            raise BackupError("技能参考文件不得为符号链接")
                        if not ref_file.is_file():
                            continue
                        rel_ref = ref_file.relative_to(data).as_posix()
                        if SKILL_FILE.fullmatch(rel_ref):
                            files[rel_ref] = ref_file
                            if not _within_limit():
                                raise BackupError("归档对象数量超过上限")


@contextmanager
def _backup_hold(data: Path) -> Iterator[None]:
    """在维护锁内登记任务，独立文件锁覆盖备份的完整生命周期。"""
    holds_dir = data / ".backup-holds"
    holds_dir.mkdir(mode=0o700, exist_ok=True)
    hold_path = holds_dir / f"{os.getpid()}-{uuid.uuid4().hex[:8]}.json"
    with ExitStack() as task:
        try:
            with file_lock(data / ".gc-maintenance.lock", exclusive=False, blocking=False):
                hold_path.write_text('{"file_lock":true}', encoding="utf-8")
                task.enter_context(file_lock(hold_path, blocking=False))
        except BlockingIOError as exc:
            raise BackupError("对象存储正在清理维护，请稍后重试") from exc
        try:
            yield
        finally:
            with file_lock(data / ".gc-maintenance.lock", exclusive=False):
                task.close()
                hold_path.unlink(missing_ok=True)


def has_active_hold(data: Path) -> bool:
    """调用方须持维护锁；先拿文件锁再读内容，损坏或无锁残留可直接清理。"""
    for path in (data / ".backup-holds").glob("*.json"):
        try:
            with file_lock(path, blocking=False):
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except (ValueError, UnicodeDecodeError):
                    record = None
                if isinstance(record, dict) and record.get("file_lock") is not True:
                    created = float(record["created_at"])
                    ttl = float(record["ttl_seconds"])
                    if not math.isfinite(created) or not math.isfinite(ttl) or created <= 0 or ttl <= 0 or created + ttl > time.time():
                        return True
                path.unlink(missing_ok=True)
        except BlockingIOError:
            return True
        except FileNotFoundError:
            continue
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return True
    return False


def _shard_part_name(archive: Path, part_idx: int) -> str:
    suffix = archive.suffix or ".zip"
    return f"{archive.stem}.part-{part_idx:04d}{suffix}"


def archive_members(archive: Path) -> tuple[Path, ...]:
    """仅规范主包拥有同名连续分卷，清单不能授权删除任意文件。"""
    archive = _safe_path(archive)
    if re.search(r"\.part-[0-9]+\.zip$", archive.name):
        raise BackupError("分卷须通过主归档管理")
    try:
        with zipfile.ZipFile(archive) as bundle:
            raw = bundle.read("manifest.json") if bundle.getinfo("manifest.json").file_size <= MAX_MANIFEST else b""
            manifest = json.loads(raw)
            if manifest["format"] not in SUPPORTED_FORMATS or "runtime.sqlite" not in bundle.namelist():
                raise BackupError("工作区备份清单无效")
        members = [archive]
        if manifest["format"] == SHARDED_FORMAT:
            parts = manifest["parts"]
            if not isinstance(parts, list) or not parts:
                raise BackupError("分卷清单无效")
            for index, part in enumerate(parts, 1):
                name = _shard_part_name(archive, index)
                if part["filename"] != name or not DIGEST.fullmatch(part["sha256"]) or type(part["bytes"]) is not int or part["bytes"] < 0:
                    raise BackupError("分卷清单无效")
                member = _safe_path(archive.with_name(name))
                if not member.is_file() or member.stat().st_size != part["bytes"]:
                    raise BackupError(f"分卷缺失或大小不符：{name}")
                members.append(member)
        return tuple(members)
    except (OSError, zipfile.BadZipFile, ValueError, TypeError, KeyError, AttributeError, RuntimeError, RecursionError) as exc:
        raise BackupError("工作区备份清单无效") from exc


def _snapshot_sqlite(source: Path, snapshot: Path) -> None:
    progress_state = {"last_rem": None, "last_at": time.monotonic()}

    def progress(status, remaining, total):
        now = time.monotonic()
        if remaining != progress_state["last_rem"]:
            progress_state["last_rem"] = remaining
            progress_state["last_at"] = now
        elif now - progress_state["last_at"] > 120:
            raise BackupError("数据库备份无进展超过120秒，请稍后重试")

    source_db, target_db = _connect(source), sqlite3.connect(snapshot)
    try:
        source_db.backup(target_db, pages=256, progress=progress, sleep=0.1)
    finally:
        target_db.close()
        source_db.close()


def _collect_providers(data: Path, temp: Path) -> tuple[Path | None, list[str]]:
    from .llm.providers import parse_provider_config_file

    provider_root, providers, excluded = data / "llm_providers", [], []
    if provider_root.is_dir() and not provider_root.is_symlink():
        for path in sorted(provider_root.iterdir(), key=lambda p: (p.suffix == ".json", p.name)):
            if path.name.startswith("_") or path.suffix not in (".toml", ".json"):
                continue
            try:
                if path.is_symlink() or not path.is_file():
                    raise ValueError("厂商配置路径无效")
                specs = parse_provider_config_file(path)
            except Exception:
                excluded.append(path.relative_to(data).as_posix())
                continue
            for index, spec in enumerate(specs):
                try:
                    providers.append(_provider_backup_payload(spec))
                except Exception:
                    excluded.append(f"{path.relative_to(data).as_posix()}#{index + 1}")
    elif provider_root.exists() or provider_root.is_symlink():
        excluded.append("llm_providers")
    if not providers:
        return None, excluded
    provider_copy = temp / "providers.json"
    provider_copy.write_text(json.dumps({"providers": providers}, ensure_ascii=False), encoding="utf-8")
    return provider_copy, excluded


def _create_sharded(
    archive: Path,
    data: Path,
    snapshot: Path,
    provider_copy: Path | None,
    excluded: list[str],
    temp: Path,
    *,
    volume_bytes: int,
) -> dict:
    digests_db_path = temp / "cas_digests.sqlite"
    digests_conn = sqlite3.connect(digests_db_path)
    digests_conn.execute("CREATE TABLE cas_digests (digest TEXT PRIMARY KEY)")

    manifest_jsonl_path = temp / "manifest.jsonl"
    part_records: list[dict] = []
    staged_parts: list[tuple[Path, Path]] = []
    part_idx = 1
    part_name = _shard_part_name(archive, part_idx)
    if archive.with_name(part_name).exists():
        digests_conn.close()
        raise BackupError(f"分片归档目标已存在：{part_name}")
    cur_zip_path = temp / part_name
    cur_zip = zipfile.ZipFile(cur_zip_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True)
    cur_part_bytes = 0
    total_files = 1  # 含 runtime.sqlite
    snap_size, snap_sha = snapshot.stat().st_size, _hash(snapshot)
    total_bytes = snap_size

    def _rotate_part() -> None:
        nonlocal part_idx, part_name, cur_zip_path, cur_zip, cur_part_bytes
        cur_zip.close()
        os.chmod(cur_zip_path, 0o600)
        fsync_file(cur_zip_path)
        p_sha = _hash(cur_zip_path)
        part_records.append({"filename": part_name, "bytes": cur_zip_path.stat().st_size, "sha256": p_sha})
        staged_parts.append((cur_zip_path, archive.with_name(part_name)))
        part_idx += 1
        part_name = _shard_part_name(archive, part_idx)
        if archive.with_name(part_name).exists():
            raise BackupError(f"分片归档目标已存在：{part_name}")
        cur_zip_path = temp / part_name
        cur_zip = zipfile.ZipFile(cur_zip_path, "w", compression=zipfile.ZIP_STORED, allowZip64=True)
        cur_part_bytes = 0

    try:
        items_iter = itertools.chain(
            _iter_inventory(data, max_files=None),
            ((PROVIDER_FILE, provider_copy),) if provider_copy is not None else (),
        )
        with manifest_jsonl_path.open("w", encoding="utf-8") as jlf:
            for name, path in items_iter:
                size, digest = path.stat().st_size, _hash(path)
                match = OBJECT.fullmatch(name)
                if match:
                    if digest != "".join(match.groups()):
                        raise BackupError("CAS 对象内容摘要不匹配")
                    digests_conn.execute("INSERT OR IGNORE INTO cas_digests VALUES (?)", (digest,))
                if cur_part_bytes > 0 and cur_part_bytes + size > volume_bytes:
                    _rotate_part()
                cur_zip.write(path, name)
                cur_part_bytes += size
                total_bytes += size
                total_files += 1
                jlf.write(json.dumps({"path": name, "size": size, "sha256": digest, "part": part_name}, ensure_ascii=False) + "\n")
        digests_conn.commit()
    finally:
        cur_zip.close()
        digests_conn.close()

    os.chmod(cur_zip_path, 0o600)
    fsync_file(cur_zip_path)
    part_records.append({"filename": part_name, "bytes": cur_zip_path.stat().st_size, "sha256": _hash(cur_zip_path)})
    staged_parts.append((cur_zip_path, archive.with_name(part_name)))

    _check_database(snapshot, digests_db_path)
    manifest_jsonl_sha = _hash(manifest_jsonl_path)
    manifest = {
        "format": SHARDED_FORMAT,
        "scope": "sharded-sqlite-snapshot-cas-packs-and-figures",
        "includes": list(V2_INCLUDES),
        "private": True,
        "excluded": excluded,
        "runtime_sqlite": {"size": snap_size, "sha256": snap_sha},
        "manifest_jsonl": "manifest.jsonl",
        "manifest_sha256": manifest_jsonl_sha,
        "total_files": total_files,
        "total_bytes": total_bytes,
        "volume_bytes": volume_bytes,
        "parts": part_records,
    }
    encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
    staged_root = temp / "archive.zip"
    with zipfile.ZipFile(staged_root, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as root_zip:
        root_zip.writestr("manifest.json", encoded)
        root_zip.write(manifest_jsonl_path, "manifest.jsonl")
        root_zip.write(snapshot, "runtime.sqlite")
    os.chmod(staged_root, 0o600)
    _validate_sharded(staged_root, temp / "verification", manifest, part_dir=temp)
    fsync_file(staged_root)
    linked: list[Path] = []
    with file_lock(data / ".gc-maintenance.lock", exclusive=False, blocking=True):
        try:
            for src_p, dst_p in staged_parts:
                os.link(src_p, dst_p)
                linked.append(dst_p)
            os.link(staged_root, archive)
        except BaseException:
            for lp in linked:
                lp.unlink(missing_ok=True)
            raise
        _sync(archive.parent)
    return {
        "archive": str(archive),
        "format": SHARDED_FORMAT,
        "files": total_files,
        "bytes": total_bytes,
        "parts": [p["filename"] for p in part_records],
        "includes": list(V2_INCLUDES),
        "excluded": excluded,
    }


def create(
    archive: Path,
    data_dir: Path = DEFAULT_DATA,
    *,
    volume_bytes: int = DEFAULT_VOLUME_BYTES,
    sharded: bool = False,
) -> dict:
    data, archive = _safe_path(data_dir), _safe_path(archive)
    source = _safe_path(data / "runtime.sqlite")
    if not source.is_file() or archive.exists():
        raise BackupError("工作区数据库不存在，或归档目标已存在")
    if not archive.parent.is_dir():
        raise BackupError("归档父目录不存在")
    vol_cap = max(1024, int(volume_bytes))
    with _backup_hold(data), tempfile.TemporaryDirectory(prefix=".mica-backup-", dir=archive.parent) as temp_name:
        temp = Path(temp_name)
        snapshot = temp / "runtime.sqlite"
        _snapshot_sqlite(source, snapshot)
        provider_copy, excluded = _collect_providers(data, temp)

        # 小于分卷阈值且未显式分片时仍生成紧凑 v2 单卷包，保持轻量环境与既有契约一致
        use_sharded = sharded
        files: dict[str, Path] = {}
        if not use_sharded:
            try:
                files = {"runtime.sqlite": snapshot, **_inventory(data)}
                if provider_copy is not None:
                    files[PROVIDER_FILE] = provider_copy
                est_bytes = sum(p.stat().st_size for p in files.values())
                if est_bytes > vol_cap or est_bytes > MAX_BYTES or len(files) >= MAX_FILES:
                    use_sharded = True
            except BackupError as exc:
                if "上限" in str(exc):
                    use_sharded = True
                else:
                    raise
        if use_sharded:
            return _create_sharded(
                archive, data, snapshot, provider_copy, excluded, temp, volume_bytes=vol_cap
            )

        manifest_files = {}
        total = 0
        for name, path in files.items():
            size, digest = path.stat().st_size, _hash(path)
            total += size
            if total > MAX_BYTES:
                raise BackupError("归档超过20 GiB上限")
            match = OBJECT.fullmatch(name)
            if match and digest != "".join(match.groups()):
                raise BackupError("CAS 对象内容摘要不匹配")
            manifest_files[name] = {"size": size, "sha256": digest}
        _check_database(snapshot, {"".join(OBJECT.fullmatch(name).groups()) for name in files if OBJECT.fullmatch(name)})
        manifest = {
            "format": FORMAT,
            "files": manifest_files,
            "scope": "sqlite-snapshot-cas-packs-and-figures",
            "includes": list(V2_INCLUDES),
            "private": True,
            "excluded": excluded,
        }
        encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
        if len(encoded) > MAX_MANIFEST:
            return _create_sharded(
                archive, data, snapshot, provider_copy, excluded, temp, volume_bytes=vol_cap
            )
        staged = temp / "archive.zip"
        with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as bundle:
            bundle.writestr("manifest.json", encoded)
            for name, path in files.items():
                bundle.write(path, name)
        os.chmod(staged, 0o600)
        _validate(staged, temp / "verification")
        fsync_file(staged)
        with file_lock(data / ".gc-maintenance.lock", exclusive=False, blocking=True):
            os.link(staged, archive)  # 排他发布，拒绝覆盖既有归档。
            _sync(archive.parent)
    return {"archive": str(archive), "format": FORMAT, "files": len(files), "bytes": total, "includes": list(V2_INCLUDES), "excluded": excluded}


def _sync(path: Path) -> None:
    sync_dir(path)


def _extract_verified_entry(bundle: zipfile.ZipFile, entry: zipfile.ZipInfo, target: Path, expected_size: int, expected_sha: str) -> None:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest, size = hashlib.sha256(), 0
    with bundle.open(entry) as source, target.open("xb") as output:
        os.chmod(target, 0o600)
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            size += len(chunk)
            if size > expected_size:
                raise BackupError("归档展开大小超过清单")
            digest.update(chunk)
            output.write(chunk)
        output.flush()
        os.fsync(output.fileno())
    if size != expected_size or digest.hexdigest() != expected_sha:
        raise BackupError("归档文件摘要校验失败")


def _validate_provider_file(target: Path) -> None:
    from .llm.providers import parse_provider_config_file
    try:
        projected = {"providers": [_provider_backup_payload(spec) for spec in parse_provider_config_file(target)]}
        if json.loads(target.read_text(encoding="utf-8")) != json.loads(json.dumps(projected)):
            raise ValueError("厂商声明未规范化")
    except Exception as exc:
        raise BackupError("归档厂商声明无效或包含敏感字段") from exc


def _validate_sharded(archive: Path, stage: Path, manifest: dict, *, part_dir: Path | None = None) -> dict:
    try:
        return _validate_sharded_contents(archive, stage, manifest, part_dir=part_dir)
    except (OSError, zipfile.BadZipFile, sqlite3.Error, UnicodeDecodeError, OverflowError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, RecursionError) as exc:
        raise BackupError("分卷归档损坏、清单无效或解压校验失败") from exc


def _validate_sharded_contents(archive: Path, stage: Path, manifest: dict, *, part_dir: Path | None = None) -> dict:
    stage.mkdir(mode=0o700, exist_ok=True)
    parts_base = part_dir or archive.parent
    rs_meta = manifest.get("runtime_sqlite")
    parts = manifest.get("parts")
    jl_name = manifest.get("manifest_jsonl")
    jl_sha = manifest.get("manifest_sha256")
    if (
        not isinstance(rs_meta, dict)
        or not isinstance(parts, list)
        or not isinstance(jl_name, str)
        or not isinstance(jl_sha, str)
        or not DIGEST.fullmatch(jl_sha)
    ):
        raise BackupError("分片备份清单结构无效")
    with tempfile.TemporaryDirectory(prefix="mica-vmeta-", dir=stage.parent) as mtmp_name:
        mtmp = Path(mtmp_name)
        meta_db_path = mtmp / "expected.sqlite"
        meta_conn = sqlite3.connect(meta_db_path)
        meta_conn.execute("CREATE TABLE expected (path TEXT PRIMARY KEY, size INTEGER NOT NULL, sha256 TEXT NOT NULL, part TEXT NOT NULL, seen INTEGER NOT NULL DEFAULT 0)")
        meta_conn.execute("CREATE TABLE cas_digests (digest TEXT PRIMARY KEY)")
        try:
            with zipfile.ZipFile(archive) as root_zip:
                root_names = {e.filename: e for e in root_zip.infolist()}
                if jl_name not in root_names or "runtime.sqlite" not in root_names:
                    raise BackupError("分片主归档缺少清单或数据库")
                digest_jl = hashlib.sha256()
                with root_zip.open(root_names[jl_name]) as jl_src:
                    for raw_line in jl_src:
                        digest_jl.update(raw_line)
                        rec = json.loads(raw_line.decode("utf-8"))
                        meta_conn.execute(
                            "INSERT INTO expected(path, size, sha256, part) VALUES (?,?,?,?)",
                            (rec["path"], int(rec["size"]), rec["sha256"], rec["part"]),
                        )
                if digest_jl.hexdigest() != jl_sha:
                    raise BackupError("分片文件列表摘要校验失败")
                meta_conn.commit()
                _extract_verified_entry(
                    root_zip,
                    root_names["runtime.sqlite"],
                    stage / "runtime.sqlite",
                    int(rs_meta["size"]),
                    str(rs_meta["sha256"]),
                )

            total = int(rs_meta["size"])
            for p_rec in parts:
                pname = str(p_rec.get("filename") or "")
                if not pname or "/" in pname or "\\" in pname or ".." in pname:
                    raise BackupError("分片文件名非法")
                ppath = _safe_path(parts_base / pname)
                if not ppath.is_file() or ppath.stat().st_size != int(p_rec["bytes"]) or _hash(ppath) != str(p_rec["sha256"]):
                    raise BackupError(f"分片文件缺失或校验失败：{pname}")
                with zipfile.ZipFile(ppath) as pzip:
                    for entry in pzip.infolist():
                        mode = entry.external_attr >> 16
                        if entry.flag_bits & 1 or entry.is_dir() or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG)):
                            raise BackupError("归档包含不支持的路径或文件类型")
                        name = entry.filename
                        if not _is_safe_archive_path(name, SHARDED_FORMAT) or name == "runtime.sqlite":
                            raise BackupError("归档包含未经允许的路径")
                        row = meta_conn.execute(
                            "SELECT size, sha256, part, seen FROM expected WHERE path=?", (name,)
                        ).fetchone()
                        if row is None or int(row[3]) != 0 or str(row[2]) != pname or int(row[0]) != entry.file_size:
                            raise BackupError("分片条目与清单不匹配")
                        target = stage / name
                        _extract_verified_entry(pzip, entry, target, int(row[0]), str(row[1]))
                        if name == PROVIDER_FILE:
                            _validate_provider_file(target)
                        match = OBJECT.fullmatch(name)
                        if match:
                            if str(row[1]) != "".join(match.groups()):
                                raise BackupError("CAS 路径与对象摘要不一致")
                            meta_conn.execute("INSERT OR IGNORE INTO cas_digests VALUES (?)", (str(row[1]),))
                        meta_conn.execute("UPDATE expected SET seen=1 WHERE path=?", (name,))
                        total += entry.file_size
                meta_conn.commit()
            if meta_conn.execute("SELECT 1 FROM expected WHERE seen=0 LIMIT 1").fetchone() is not None:
                raise BackupError("分片归档缺少清单中的文件")
            total_files = 1 + int(meta_conn.execute("SELECT COUNT(*) FROM expected").fetchone()[0])
            meta_conn.close()
            _check_database(stage / "runtime.sqlite", meta_db_path)
            for directory, _, _ in os.walk(stage, topdown=False):
                _sync(Path(directory))
            return {
                "format": SHARDED_FORMAT,
                "files": total_files,
                "bytes": total,
                "parts": [p["filename"] for p in parts],
                "includes": list(V2_INCLUDES),
                "excluded": manifest.get("excluded", []),
            }
        finally:
            meta_conn.close()


def _validate(archive: Path, stage: Path) -> dict:
    stage.mkdir(mode=0o700)
    try:
        with zipfile.ZipFile(archive) as bundle:
            entries = bundle.infolist()
            names = [entry.filename for entry in entries]
            if len(names) != len(set(names)) or "manifest.json" not in names:
                raise BackupError("归档文件清单重复、缺失或超过上限")
            with bundle.open("manifest.json") as source:
                raw_manifest = source.read(MAX_MANIFEST + 1)
            if len(raw_manifest) > MAX_MANIFEST:
                raise BackupError("归档清单超过上限")
            manifest = json.loads(raw_manifest)
            fmt = manifest.get("format") if isinstance(manifest, dict) else None
            if fmt == SHARDED_FORMAT:
                return _validate_sharded(archive, stage, manifest)
            if len(names) > MAX_FILES + 1:
                raise BackupError("归档文件清单重复、缺失或超过上限")
            if not isinstance(manifest, dict) or fmt not in SUPPORTED_FORMATS or not isinstance(manifest.get("files"), dict):
                raise BackupError("归档格式或版本不受支持")
            files = manifest["files"]
            if set(names) != {"manifest.json", *files} or "runtime.sqlite" not in files:
                raise BackupError("归档内容与清单不一致")
            total = 0
            digests = set()
            for entry in entries:
                mode = entry.external_attr >> 16
                if entry.flag_bits & 1 or entry.is_dir() or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG)):
                    raise BackupError("归档包含不支持的路径或文件类型")
                name = entry.filename
                if name == "manifest.json":
                    continue
                if not _is_safe_archive_path(name, fmt):
                    raise BackupError("归档包含未经允许的路径")
                match = OBJECT.fullmatch(name)
                record = files[name]
                if not isinstance(record, dict) or type(record.get("size")) is not int or record["size"] < 0 or not isinstance(record.get("sha256"), str) or not DIGEST.fullmatch(record["sha256"]) or record["size"] != entry.file_size:
                    raise BackupError("归档文件描述无效")
                total += entry.file_size
                if total > MAX_BYTES:
                    raise BackupError("归档超过20 GiB上限")
                target = stage / name
                _extract_verified_entry(bundle, entry, target, record["size"], record["sha256"])
                if name == PROVIDER_FILE:
                    _validate_provider_file(target)
                if match:
                    if record["sha256"] != "".join(match.groups()):
                        raise BackupError("CAS 路径与对象摘要不一致")
                    digests.add(record["sha256"])
            _check_database(stage / "runtime.sqlite", digests)
            for directory, _, _ in os.walk(stage, topdown=False):
                _sync(Path(directory))
            result = {
                "format": fmt,
                "files": len(files),
                "bytes": total,
                "includes": list(V2_INCLUDES) if fmt == FORMAT else ["runtime.sqlite", "objects/sha256"],
                "excluded": manifest.get("excluded", []),
            }
            if fmt == LEGACY_FORMAT:
                result["excluded"] = list(V1_EXCLUDED)
                result["warning"] = "旧版 v1 备份不包含自装知识包（catalog.d）与工坊配图（figures），恢复后需另行补充"
            return result
    except (OSError, zipfile.BadZipFile, sqlite3.Error, UnicodeDecodeError, OverflowError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, RecursionError) as exc:
        raise BackupError("归档损坏、清单无效或解压校验失败") from exc


def verify(archive: Path) -> dict:
    archive = _safe_path(archive)
    with tempfile.TemporaryDirectory(prefix="mica-verify-") as directory:
        return _validate(archive, Path(directory) / "verified")


def restore(archive: Path, new_dir: Path) -> dict:
    archive, target = _safe_path(archive), _safe_path(new_dir)
    if target.exists() or not target.parent.is_dir():
        raise BackupError("恢复目标必须为不存在的新目录，且父目录须存在")
    with tempfile.TemporaryDirectory(prefix=".mica-restore-", dir=target.parent) as directory:
        stage = Path(directory) / "verified"
        result = _validate(archive, stage)
        if os.name == "nt":
            os.rename(stage, target)  # Windows 的 MoveFileEx 不能以目录替换已存在目录；rename 对不存在目标本身排他。
        else:
            target.mkdir(mode=0o700)  # 全部校验通过后才排他占用目标。
            try:
                os.replace(stage, target)
            except BaseException:
                target.rmdir()
                raise
        # 独立检索索引可由恢复后的主库与 CAS 自动再生，确保不携带脏索引文件
        for stale in ("search_index.db", "search_index.db-wal", "search_index.db-shm"):
            sp = target / stale
            if sp.exists():
                sp.unlink()
        _sync(target.parent)
    return {**result, "data_dir": str(target)}


def main() -> int:
    parser = argparse.ArgumentParser(description="本地工作区备份、校验与恢复；归档含私有资料，请自行安全保管")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "verify", "restore"):
        command = commands.add_parser(name)
        command.add_argument("archive", type=Path)
        command.add_argument("--data-dir", type=Path, default=argparse.SUPPRESS)
        if name == "restore":
            command.add_argument("new_dir", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "create":
            result = create(args.archive, args.data_dir)
        elif args.command == "verify":
            result = verify(args.archive)
        else:
            result = restore(args.archive, args.new_dir)
    except (BackupError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"备份操作失败：{exc}\n")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
