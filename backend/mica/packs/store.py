"""脱敏知识配置包（Knowledge Pack）与用户扩展包统一存储管理。

单一入口心智：
- 分享导出：支持 TOML（目录扩展包）、JSON（完整工作区包）、OPML（通用 RSS 订阅表），强制脱敏。
- 添加知识包：支持上传文件 / 粘贴文本 / 远程公开 HTTPS URL → 差异预览 → 一步安装到目录并可选同步到待试采订阅。
- 生命周期：按 pack.id 规范命名（<pack.id>.toml），支持同 ID 覆盖升级与安全卸载，永不覆盖本地已锁定来源。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from mica.knowledge.licensed_sources import PROVIDERS
from mica.knowledge.sources import DomainBranchStore, SourceStore, _https_get, public_url
from mica.knowledge.web_list import normalize_web_list
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _now

from . import catalog
from .codec import (
    MAX_PACK_BYTES,
    PACK_SCHEMA_VERSION,
    SUPPORTED_EXPORT_FORMATS,
    assert_no_forbidden_keys,
    assert_safe_text,
    parse_pack_text,
    render_pack_opml,
    render_pack_toml,
    safe_pack_filename,
    slugify,
)


class PackStore:
    def __init__(
        self,
        workspace: WorkspaceStore,
        sources: SourceStore,
        branches: DomainBranchStore,
    ):
        self.workspace = workspace
        self.sources = sources
        self.branches = branches
        # 冷启动即绑定并预热用户目录，避免后台筛选先于目录 API 执行时 _LAST_USER_DIR 为 None
        catalog.load_catalog_bundle(user_dir=self.user_catalog_dir)

    @property
    def user_catalog_dir(self) -> Path:
        return Path(self.workspace.root) / "catalog.d"

    def export_pack(
        self,
        *,
        name: str,
        domains: list[str],
        fmt: str = "toml",
        description: str = "",
        roles: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        name = name.strip()
        fmt = (fmt or "toml").strip().lower()
        if fmt not in SUPPORTED_EXPORT_FORMATS:
            raise WorkspaceError(f"导出格式仅支持 {' / '.join(SUPPORTED_EXPORT_FORMATS)}", 422)
        if not name or not domains:
            raise WorkspaceError("配置包名称与至少一个领域不能为空", 422)

        domain_set = set(domains)
        all_sources = [
            s
            for s in self.sources.list()
            if s["domain"] in domain_set and s["adapter"] not in PROVIDERS
        ]
        all_branches = [
            b
            for b in self.branches.list()
            if b["domain"] in domain_set
        ]

        exported_sources: list[dict[str, Any]] = []
        for s in all_sources:
            entry: dict[str, Any] = {
                "title": s["title"],
                "domain": s["domain"],
                "url": s["url"],
                "adapter": s.get("adapter", "rss"),
                "interval_hours": s["interval_hours"],
            }
            if s.get("tier") in catalog.TIERS:
                entry["tier"] = s["tier"]
            if s.get("source_kind") in catalog.KINDS:
                entry["source_kind"] = s["source_kind"]
            if s.get("keywords"):
                entry["keywords"] = list(s["keywords"])
            if isinstance(s.get("max_age_days"), int) and s["max_age_days"] != 90:
                entry["max_age_days"] = s["max_age_days"]
            if "web_list" in s:
                entry["web_list"] = s["web_list"]
            exported_sources.append(entry)

        pack_id = slugify(name, "mica-pack", sep="-")
        pack: dict[str, Any] = {
            "schema_version": PACK_SCHEMA_VERSION,
            "pack": {
                "id": pack_id,
                "name": name,
                "version": "1.0.0",
                "license": "CC-BY-4.0",
                **({"description": description.strip()[:300]} if description.strip() else {}),
            },
            "name": name,
            "license": "CC-BY-4.0",
            "exported_at": _now(),
            "permissions": {"network": "public_only", "paid_sources": False},
            "domains": [
                {
                    "name": d,
                    "branches": [b["name"] for b in all_branches if b["domain"] == d],
                }
                for d in domains
            ],
            "sources": exported_sources,
        }
        if description.strip():
            pack["description"] = description.strip()[:300]
        if roles:
            pack["roles"] = roles

        assert_no_forbidden_keys(pack)

        if fmt == "toml":
            content = render_pack_toml(pack)
            filename = f"{pack_id}.toml"
        elif fmt == "opml":
            content = render_pack_opml(pack)
            filename = f"{pack_id}.opml"
        else:
            content = json.dumps(pack, ensure_ascii=False, indent=2) + "\n"
            filename = f"{pack_id}.mica-pack.json"

        return {
            "pack": pack,
            "format": fmt,
            "filename": filename,
            "content": content,
            "privacy_report": {
                "contains_usage_events": False,
                "contains_private_constraints": False,
                "contains_secrets": False,
                "source_count": len(exported_sources),
            },
        }

    def fetch_remote_pack(self, raw_url: str) -> tuple[dict[str, Any], str | None, str]:
        """从公开 HTTPS URL 安全拉取知识包（复用 SSRF 防护与体积限制），仅拉入内存做预览。"""
        url = public_url((raw_url or "").strip())
        body, final_url = _https_get(
            url,
            "application/toml, application/json, text/plain, application/xml, text/xml",
            deadline_seconds=8.0,
            check_dns=True,
            max_bytes=MAX_PACK_BYTES + 1,
        )
        if len(body) > MAX_PACK_BYTES:
            raise WorkspaceError("远程知识包体积超过 512KB 上限", 422)
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError("远程知识包必须为 UTF-8 编码文本", 422) from exc
        filename = Path(urlsplit(final_url).path).name or "remote-pack.toml"
        pack, raw_toml = parse_pack_text(text, filename=filename)
        return pack, raw_toml, filename

    @staticmethod
    def _safe_interval_hours(raw: Any) -> int:
        if raw is None or raw == "":
            return 24
        if isinstance(raw, bool):
            raise WorkspaceError("interval_hours 须为 1-720 的整数", 422)
        try:
            val = int(raw)
        except (TypeError, ValueError) as exc:
            raise WorkspaceError("interval_hours 须为 1-720 的整数", 422) from exc
        return max(1, min(720, val))

    def _pack_identity(self, pack: dict[str, Any]) -> tuple[str, str, str]:
        meta = pack.get("pack") if isinstance(pack.get("pack"), dict) else {}
        name = str(meta.get("name") or pack.get("name") or "未命名知识包").strip()
        pack_id = str(meta.get("id") or slugify(name, "pack", sep="-")).strip()
        version = str(meta.get("version") or "1.0.0").strip()
        return pack_id, name, version

    def preview_import(
        self,
        pack: dict[str, Any],
        *,
        raw_toml: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(pack, dict) or pack.get("schema_version") not in (1, PACK_SCHEMA_VERSION):
            raise WorkspaceError("配置包格式或 schema_version 不受支持", 422)
        assert_safe_text(json.dumps(pack, ensure_ascii=False))
        assert_no_forbidden_keys(pack, status_code=422)

        source_format = str(pack.get("source_format") or "json")
        pack_id, pack_name, version = self._pack_identity(pack)
        is_builtin = pack_id in {p["pack_id"] for p in catalog.inspect_builtin_packs()}
        has_catalog_payload = bool(raw_toml is not None or pack.get("sources") or pack.get("roles"))
        can_install_catalog = source_format in ("toml", "json") and not is_builtin and has_catalog_payload

        installed_map = {
            item["pack_id"]: item for item in catalog.inspect_user_catalog_files(self.user_catalog_dir)
        }
        existing_installed = installed_map.get(pack_id)

        existing_urls = {s["url"]: s for s in self.sources.list()}
        add_sources: list[dict[str, Any]] = []
        conflicts: list[dict[str, str]] = []
        skipped: list[dict[str, str]] = []
        seen_in_pack: set[str] = set()
        tolerate_bad_url = source_format == "opml"

        for s in pack.get("sources") or []:
            if not isinstance(s, dict):
                continue
            raw_url = str(s.get("url", "")).strip()
            try:
                url = public_url(raw_url)
            except WorkspaceError as exc:
                if tolerate_bad_url:
                    skipped.append({"url": raw_url[:200], "reason": str(exc)})
                    continue
                raise
            if url in seen_in_pack:
                continue
            seen_in_pack.add(url)
            if url in existing_urls:
                if existing_urls[url]["locked"]:
                    conflicts.append({"url": url, "reason": "本地已锁定该来源，导入将保留本地配置"})
                continue
            adapter = str(s.get("adapter", "rss"))
            if adapter in PROVIDERS:
                raise WorkspaceError("授权数据库请在知识源设置中登记", 422)
            web_list = normalize_web_list(s.get("web_list"), adapter)
            if web_list is not None and pack["schema_version"] != PACK_SCHEMA_VERSION:
                raise WorkspaceError("含网页列表规则的配置包需要 schema_version 2", 422)
            source: dict[str, Any] = {
                "title": str(s.get("title", ""))[:200],
                "domain": str(s.get("domain", ""))[:200],
                "url": url,
                "adapter": adapter,
                "interval_hours": self._safe_interval_hours(s.get("interval_hours")),
            }
            if s.get("tier") in catalog.TIERS:
                source["tier"] = str(s["tier"])
            if s.get("source_kind") in catalog.KINDS:
                source["source_kind"] = str(s["source_kind"])
            if isinstance(s.get("keywords"), list) and s["keywords"]:
                source["keywords"] = [str(k) for k in s["keywords"][:30]]
            raw_age = s.get("max_age_days")
            if isinstance(raw_age, int) and not isinstance(raw_age, bool) and 0 <= raw_age <= 3650:
                source["max_age_days"] = raw_age
            if web_list is not None:
                source["web_list"] = web_list
            add_sources.append(source)

        if raw_toml is not None or can_install_catalog:
            self._validate_catalog_toml(pack, raw_toml)

        return {
            "pack_id": pack_id,
            "name": pack_name,
            "version": version,
            "source_format": source_format,
            "is_builtin": is_builtin,
            "can_install_catalog": can_install_catalog,
            "existing_installed": (
                {"filename": existing_installed["filename"], "version": existing_installed["version"]}
                if existing_installed else None
            ),
            "roles": pack.get("roles") or [],
            "domains": [
                d if isinstance(d, dict) else {"name": str(d).strip(), "branches": []}
                for d in (pack.get("domains") or [])
                if isinstance(d, dict) or (isinstance(d, str) and d.strip())
            ],
            "add_sources": add_sources,
            "locked_conflicts": conflicts,
            "skipped_sources": skipped,
            "note": "同步到订阅的新来源默认保持 pending 待验证状态，需试采确认后才启用。",
        }

    def _validate_catalog_toml(
        self, pack: dict[str, Any], raw_toml: str | None
    ) -> tuple[str, str, dict[str, Any], list[str]]:
        pack_id, _, _ = self._pack_identity(pack)
        filename = safe_pack_filename(pack_id)
        toml_text = (raw_toml or render_pack_toml(pack)).strip()
        assert_safe_text(toml_text)

        # 预览与落盘共用同一套完整目录校验，缺字段坏包在预览阶段即拦截，绝不污染用户层目录。
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / filename
            probe.write_text(toml_text + "\n", encoding="utf-8")
            errors: list[str] = []
            parsed, skipped = catalog._parse_file(probe, errors, layer="user")
        if skipped or not (parsed["domains"] or parsed["roles"] or parsed["categories"]):
            detail = "；".join(errors[:3]) if errors else "缺少合法的 [[domain]] 或 [[role]] 配置"
            raise WorkspaceError(f"知识扩展包校验未通过：{detail}", 422)
        return filename, toml_text, parsed, errors

    def _install_catalog_toml(self, pack: dict[str, Any], raw_toml: str | None) -> dict[str, Any]:
        filename, toml_text, parsed, errors = self._validate_catalog_toml(pack, raw_toml)

        self.user_catalog_dir.mkdir(parents=True, exist_ok=True)
        target = self.user_catalog_dir / filename
        stale = [
            item["filename"] for item in catalog.inspect_user_catalog_files(self.user_catalog_dir)
            if item["pack_id"] == parsed["pack"]["id"] and item["filename"] != filename
        ]
        tmp = self.user_catalog_dir / f".pending-{uuid4().hex[:8]}-{filename}.tmp"
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(toml_text + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        for name in stale:
            (self.user_catalog_dir / name).unlink(missing_ok=True)
        catalog.load_catalog_bundle(self.user_catalog_dir)
        return {
            "installed": True,
            "filename": filename,
            "pack_id": parsed["pack"]["id"],
            "version": parsed["pack"]["version"],
            "domain_count": len(parsed["domains"]),
            "role_count": len(parsed["roles"]),
            "warnings": errors,
        }

    def apply_import(
        self,
        pack: dict[str, Any],
        *,
        confirm: bool,
        install_catalog: bool = True,
        sync_sources: bool = True,
        raw_toml: str | None = None,
    ) -> dict[str, Any]:
        if confirm is not True:
            raise WorkspaceError("添加知识包需要明确确认", 422)
        preview = self.preview_import(pack, raw_toml=raw_toml)

        catalog_result: dict[str, Any] | None = None
        if install_catalog and preview["can_install_catalog"]:
            catalog_result = self._install_catalog_toml(pack, raw_toml)

        added_branches = 0
        added_sources = 0
        if sync_sources:
            for d in preview["domains"]:
                if not isinstance(d, dict):
                    continue
                dname = str(d.get("name", "")).strip()
                if not dname:
                    continue
                for bname in d.get("branches") or []:
                    self.branches.create(domain=dname, name=str(bname))
                    added_branches += 1
            for s in preview["add_sources"]:
                self.sources.add(
                    title=s["title"],
                    domain=s["domain"],
                    url=s["url"],
                    interval_hours=s["interval_hours"],
                    adapter=s["adapter"],
                    keywords=s.get("keywords"),
                    tier=s.get("tier") or "",
                    source_kind=s.get("source_kind") or "",
                    origin="pack_import",
                    web_list=s.get("web_list"),
                    max_age_days=s.get("max_age_days", 90),
                )
                added_sources += 1

        return {
            "applied": True,
            "installed_catalog": catalog_result,
            "added_branches": added_branches,
            "added_sources": added_sources,
            "preserved_locked": len(preview["locked_conflicts"]),
            "skipped_sources": len(preview["skipped_sources"]),
        }

    def list_installed_packs(self) -> dict[str, Any]:
        return {
            "directory": str(self.user_catalog_dir),
            "packs": catalog.inspect_user_catalog_files(self.user_catalog_dir),
            "builtin_packs": catalog.inspect_builtin_packs(),
        }

    def read_pack_text(self, source: str, filename: str) -> dict[str, str]:
        if source not in ("builtin", "user"):
            raise WorkspaceError("扩展包来源类型无效", 422)
        clean = safe_pack_filename(filename)
        if Path(filename).name != clean:
            raise WorkspaceError("扩展包文件名不合法", 422)
        base = (catalog.BUILTIN_DIR / "packs") if source == "builtin" else self.user_catalog_dir
        target = base / clean
        if not target.is_file():
            raise WorkspaceError("未找到对应的扩展包文件", 404)
        return {"filename": clean, "content": target.read_text(encoding="utf-8")}

    def uninstall_pack(self, filename: str) -> dict[str, Any]:
        clean = safe_pack_filename(filename)
        if Path(filename).name != clean:
            raise WorkspaceError("扩展包文件名不合法", 422)
        target = self.user_catalog_dir / clean
        if not target.is_file():
            raise WorkspaceError("未找到对应的已安装扩展包", 404)
        target.unlink()
        catalog.load_catalog_bundle(self.user_catalog_dir)
        return {"deleted": True, "filename": clean}
