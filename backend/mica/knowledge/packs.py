"""脱敏知识配置包（Knowledge Pack）导入导出与三方 Diff 安全合并（§16）。"""

from __future__ import annotations

import json
from typing import Any

from mica.knowledge.licensed_sources import PROVIDERS
from mica.knowledge.sources import DomainBranchStore, SourceStore, public_url
from mica.knowledge.web_list import normalize_web_list
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _now

PACK_SCHEMA_VERSION = 1
WEB_LIST_PACK_SCHEMA_VERSION = 2
FORBIDDEN_KEYS = {
    "api_key",
    "secret",
    "token",
    "password",
    "private_constraints",
    "usage_events",
    "local_only",
}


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

    def export_pack(
        self, *, name: str, domains: list[str]
    ) -> dict[str, Any]:
        name = name.strip()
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
        pack = {
            "schema_version": (
                WEB_LIST_PACK_SCHEMA_VERSION if any("web_list" in s for s in all_sources) else PACK_SCHEMA_VERSION
            ),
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
            "sources": [
                {
                    "title": s["title"],
                    "domain": s["domain"],
                    "url": s["url"],
                    "adapter": s.get("adapter", "rss"),
                    "interval_hours": s["interval_hours"],
                    **({"web_list": s["web_list"]} if "web_list" in s else {}),
                }
                for s in all_sources
            ],
        }
        # 强制脱敏自检：绝不含 UsageEvent、密钥、私有约束或本地原文
        serialized = json.dumps(pack, ensure_ascii=False).lower()
        leaked = [k for k in FORBIDDEN_KEYS if f'"{k}"' in serialized]
        if leaked:
            raise WorkspaceError(f"配置包脱敏校验失败，存在敏感字段：{leaked}", 500)
        return {
            "pack": pack,
            "privacy_report": {
                "contains_usage_events": False,
                "contains_private_constraints": False,
                "contains_secrets": False,
                "source_count": len(pack["sources"]),
            },
        }

    def preview_import(self, pack: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(pack, dict) or pack.get("schema_version") not in (
            PACK_SCHEMA_VERSION, WEB_LIST_PACK_SCHEMA_VERSION,
        ):
            raise WorkspaceError("配置包格式或 schema_version 不受支持", 422)
        raw_text = json.dumps(pack, ensure_ascii=False).lower()
        if any(k in raw_text for k in ("__import__", "subprocess", "os.system", "eval(")):
            raise WorkspaceError("配置包包含禁止的可执行片段", 403)

        existing_urls = {s["url"]: s for s in self.sources.list()}
        add_sources = []
        conflicts = []
        for s in pack.get("sources", []):
            url = public_url(str(s.get("url", "")))
            if url in existing_urls:
                if existing_urls[url]["locked"]:
                    conflicts.append(
                        {"url": url, "reason": "本地已锁定该来源，导入将保留本地配置"}
                    )
                continue
            adapter = str(s.get("adapter", "rss"))
            if adapter in PROVIDERS:
                raise WorkspaceError("授权数据库请在知识源设置中登记", 422)
            web_list = normalize_web_list(s.get("web_list"), adapter)
            if web_list is not None and pack["schema_version"] != WEB_LIST_PACK_SCHEMA_VERSION:
                raise WorkspaceError("含网页列表规则的配置包需要 schema_version 2", 422)
            source = {
                "title": str(s.get("title", ""))[:200],
                "domain": str(s.get("domain", ""))[:200],
                "url": url,
                "adapter": adapter,
                "interval_hours": int(s.get("interval_hours", 24)),
            }
            if web_list is not None:
                source["web_list"] = web_list
            add_sources.append(source)
        return {
            "name": pack.get("name", "未命名配置包"),
            "domains": pack.get("domains", []),
            "add_sources": add_sources,
            "locked_conflicts": conflicts,
            "note": "导入后的新来源默认保持 pending 待验证状态，需试采确认后才启用。",
        }

    def apply_import(self, pack: dict[str, Any], *, confirm: bool) -> dict[str, Any]:
        if confirm is not True:
            raise WorkspaceError("导入配置包需要明确确认", 422)
        preview = self.preview_import(pack)
        added_branches = 0
        for d in preview["domains"]:
            dname = str(d.get("name", "")).strip()
            if not dname:
                continue
            for bname in d.get("branches", []):
                self.branches.create(domain=dname, name=str(bname))
                added_branches += 1
        added_sources = 0
        for s in preview["add_sources"]:
            self.sources.add(
                title=s["title"],
                domain=s["domain"],
                url=s["url"],
                interval_hours=s["interval_hours"],
                adapter=s["adapter"],
                web_list=s.get("web_list"),
            )
            added_sources += 1
        return {
            "applied": True,
            "added_branches": added_branches,
            "added_sources": added_sources,
            "preserved_locked": len(preview["locked_conflicts"]),
        }
