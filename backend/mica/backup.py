"""本地工作区一致性备份；不启动应用，不修改来源工作区。

归档含 SQLite online backup 快照及全部有效 CAS 对象，包括历史与未引用对象。
归档可能包含私材；仅写用户指定本地路径，不提供外发能力。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import time
import zipfile
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from .platform_compat import fsync_file, sync_dir

DEFAULT_DATA = Path(__file__).resolve().parents[2] / ".data"
LEGACY_FORMAT = "mica.workspace-backup/1"
FORMAT = "mica.workspace-backup/2"
SUPPORTED_FORMATS = (LEGACY_FORMAT, FORMAT)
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


def _check_database(path: Path, digests: set[str]) -> None:
    with closing(_connect(path)) as db:
        try:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise BackupError("SQLite 完整性校验失败")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise BackupError("SQLite 引用完整性校验失败")
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise BackupError("工作区数据库版本不受支持")
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"items", "item_revisions", "outputs", "output_revisions"} <= tables:
                raise BackupError("归档不含完整工作区主表")
            for table, columns in REFERENCES.items():
                if table not in tables:
                    continue
                actual = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
                if not set(columns) <= actual:
                    raise BackupError(f"工作区表结构不兼容：{table}")
                for column in columns:
                    for (digest,) in db.execute(f'SELECT DISTINCT "{column}" FROM "{table}"'):
                        if not isinstance(digest, str) or not DIGEST.fullmatch(digest) or digest not in digests:
                            raise BackupError(f"CAS 引用缺失或无效：{table}.{column}")
            # 历史元数据中的原始资料摘要也是不可变对象引用。
            for table in ("item_revisions", "knowledge_revisions"):
                if table not in tables:
                    continue
                for (raw,) in db.execute(f'SELECT metadata FROM "{table}"'):
                    metadata = json.loads(raw)
                    digest = metadata.get("source_sha256")
                    if not isinstance(digest, str) or digest not in digests:
                        raise BackupError(f"历史原始资料对象缺失：{table}")
        except (sqlite3.Error, ValueError, TypeError, AttributeError) as exc:
            raise BackupError("工作区数据库结构或元数据无效") from exc


def _inventory(data: Path) -> dict[str, Path]:
    root = _safe_path(data / "objects" / "sha256")
    if not root.is_dir():
        raise BackupError("CAS 对象目录不存在")
    files = {}
    for prefix in root.iterdir():
        if prefix.is_symlink() or not prefix.is_dir() or not re.fullmatch(r"[0-9a-f]{2}", prefix.name):
            raise BackupError("CAS 目录含非规范路径")
        for path in prefix.iterdir():
            if path.name.startswith(".pending-") and not path.is_symlink():
                continue  # 原子安装前的临时文件不属于持久 CAS。
            if path.is_symlink() or not path.is_file() or not re.fullmatch(r"[0-9a-f]{62}", path.name):
                raise BackupError("CAS 目录含非规范对象；请在写入结束后重试")
            files[path.relative_to(data).as_posix()] = path
            if len(files) >= MAX_FILES:
                raise BackupError("归档对象数量超过上限")
    _collect_optional_assets(data, files)
    return files


def _is_safe_archive_path(name: str, fmt: str) -> bool:
    if not name or name.startswith("/") or "\\" in name or ".." in name.split("/"):
        return False
    if name == "runtime.sqlite" or OBJECT.fullmatch(name) is not None:
        return True
    if fmt == FORMAT:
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


def _collect_optional_assets(data: Path, files: dict[str, Path]) -> None:
    """按白名单收集自装知识包（catalog.d/）与工坊配图（figures/）。"""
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
                    if len(files) >= MAX_FILES:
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
                    if len(files) >= MAX_FILES:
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
                        if len(files) >= MAX_FILES:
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
                            if len(files) >= MAX_FILES:
                                raise BackupError("归档对象数量超过上限")


def create(archive: Path, data_dir: Path = DEFAULT_DATA) -> dict:
    data, archive = _safe_path(data_dir), _safe_path(archive)
    source = _safe_path(data / "runtime.sqlite")
    if not source.is_file() or archive.exists():
        raise BackupError("工作区数据库不存在，或归档目标已存在")
    if not archive.parent.is_dir():
        raise BackupError("归档父目录不存在")
    with tempfile.TemporaryDirectory(prefix=".mica-backup-", dir=archive.parent) as temp_name:
        temp = Path(temp_name)
        snapshot = temp / "runtime.sqlite"
        started = time.monotonic()
        def progress(status, remaining, total):
            if time.monotonic() - started > 120:
                raise BackupError("数据库备份超过120秒，请稍后重试")
        source_db, target_db = _connect(source), sqlite3.connect(snapshot)
        try:
            source_db.backup(target_db, pages=256, progress=progress, sleep=0.1)
        finally:
            target_db.close()
            source_db.close()
        files = {"runtime.sqlite": snapshot, **_inventory(data)}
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
        if providers:
            provider_copy = temp / "providers.json"
            provider_copy.write_text(json.dumps({"providers": providers}, ensure_ascii=False), encoding="utf-8")
            files[PROVIDER_FILE] = provider_copy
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
            raise BackupError("归档清单超过上限")
        staged = temp / "archive.zip"
        with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as bundle:
            bundle.writestr("manifest.json", encoded)
            for name, path in files.items():
                bundle.write(path, name)
        os.chmod(staged, 0o600)
        _validate(staged, temp / "verification")
        fsync_file(staged)
        os.link(staged, archive)  # 排他发布，拒绝覆盖既有归档。
        _sync(archive.parent)
    return {"archive": str(archive), "format": FORMAT, "files": len(files), "bytes": total, "includes": list(V2_INCLUDES), "excluded": excluded}


def _sync(path: Path) -> None:
    sync_dir(path)


def _validate(archive: Path, stage: Path) -> dict:
    stage.mkdir(mode=0o700)
    try:
        with zipfile.ZipFile(archive) as bundle:
            entries = bundle.infolist()
            names = [entry.filename for entry in entries]
            if len(names) != len(set(names)) or len(names) > MAX_FILES + 1 or "manifest.json" not in names:
                raise BackupError("归档文件清单重复、缺失或超过上限")
            with bundle.open("manifest.json") as source:
                raw_manifest = source.read(MAX_MANIFEST + 1)
            if len(raw_manifest) > MAX_MANIFEST:
                raise BackupError("归档清单超过上限")
            manifest = json.loads(raw_manifest)
            fmt = manifest.get("format") if isinstance(manifest, dict) else None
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
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                digest, size = hashlib.sha256(), 0
                with bundle.open(entry) as source, target.open("xb") as output:
                    os.chmod(target, 0o600)
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        size += len(chunk)
                        if size > record["size"]:
                            raise BackupError("归档展开大小超过清单")
                        digest.update(chunk)
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if size != record["size"] or digest.hexdigest() != record["sha256"]:
                    raise BackupError("归档文件摘要校验失败")
                if name == PROVIDER_FILE:
                    from .llm.providers import parse_provider_config_file
                    try:
                        projected = {"providers": [_provider_backup_payload(spec) for spec in parse_provider_config_file(target)]}
                        if json.loads(target.read_text(encoding="utf-8")) != json.loads(json.dumps(projected)):
                            raise ValueError("厂商声明未规范化")
                    except Exception as exc:
                        raise BackupError("归档厂商声明无效或包含敏感字段") from exc
                if match:
                    if digest.hexdigest() != "".join(match.groups()):
                        raise BackupError("CAS 路径与对象摘要不一致")
                    digests.add(digest.hexdigest())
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
    except (zipfile.BadZipFile, ValueError, TypeError, KeyError, RuntimeError, RecursionError) as exc:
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
