"""Mica 只读 MCP 服务（六个标准原语，支持 HTTP JSON-RPC 与 stdio 模式）。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.usage import UsageStore
from mica.core.ext import PluginRegistry
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.skills import SkillRegistry, VALID_SKILL_SLOTS

_GROUNDING_PUNCT = "。．.！!？?；;，,、：:“”\"'()"  # 接地比较时忽略的边缘标点：句尾有没有句号不改变事实


def _is_public_visible(obj: dict[str, Any]) -> bool:
    return obj.get("visibility") == "public_source"


def _is_active_public_entry(entry: dict[str, Any]) -> bool:
    return (
        _is_public_visible(entry)
        and entry.get("status") != "retracted"
        and entry.get("evidence_status") != "unavailable"
    )


def _project_change_item(entry: dict[str, Any]) -> dict[str, Any]:
    if entry.get("status") == "retracted" or entry.get("evidence_status") == "unavailable":
        return {
            "id": entry["id"],
            "seq": entry.get("seq"),
            "revision_id": entry["revision_id"],
            "domain": entry.get("domain"),
            "status": "retracted",
            "change_kind": entry.get("change_kind", "RETRACT"),
            "updated_at": entry.get("updated_at"),
            "visibility": "public_source",
            "warning": "关联证据已撤回或失效，原文不再提供",
        }
    return {
        "id": entry["id"],
        "seq": entry.get("seq"),
        "revision_id": entry["revision_id"],
        "title": entry["title"],
        "domain": entry.get("primary_topic") or "未分类",
        "status": entry["status"],
        "change_kind": entry.get("change_kind"),
        "phase": entry.get("phase", "steady"),
        "trust_tier": entry.get("trust_tier", "human_verified"),
        "conditions": entry.get("conditions"),
        "excerpt": entry.get("excerpt"),
        "updated_at": entry.get("updated_at"),
        "visibility": "public_source",
    }

TOOLS = [
    {
        "name": "search_knowledge",
        "description": "检索 Mica 已提交的知识页面，支持领域过滤与 valid_only 过滤。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "domain": {"type": "string"},
                "valid_only": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 20},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_knowledge",
        "description": "获取指定知识页正文、适用条件、版本及原文证据定位。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "version": {"type": "string"},
                "client": {"type": "string"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "get_evidence",
        "description": "根据资料 ID 获取可访问的根原文定位、版本及授权状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "evidence_id": {"type": "string"},
                "client": {"type": "string"},
            },
            "required": ["evidence_id"],
        },
    },
    {
        "name": "list_changes",
        "description": "按游标读取已提交的知识变化流（Knowledge Delta）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "since_cursor": {"type": "integer", "default": 0},
                "domain": {"type": "string"},
                "delta_kinds": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "get_domain_brief",
        "description": "获取指定领域最近高信噪比知识增量简报。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string"},
                "since_cursor": {"type": "integer", "default": 0},
                "max_items": {"type": "integer", "default": 5},
            },
            "required": ["domain"],
        },
    },
    {
        "name": "verify_statement",
        "description": "基于已授权知识库核验给定陈述（supported / contradicted / unknown）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "statement": {"type": "string"},
                "domain": {"type": "string"},
                "as_of_release": {"type": "string"},
            },
            "required": ["statement"],
        },
    },
    {
        "name": "list_skills",
        "description": "列出当前工作区可用的声明式技能（SKILL.md），可按槽位 reader/studio/ppt 过滤。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slot": {"type": "string", "enum": list(VALID_SKILL_SLOTS)},
            },
        },
    },
    {
        "name": "get_skill",
        "description": "读取指定声明式技能（SKILL.md）的完整元信息与指令正文。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slot": {"type": "string", "enum": list(VALID_SKILL_SLOTS)},
                "name": {"type": "string"},
            },
            "required": ["slot", "name"],
        },
    },
]


class MicaMCPService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        knowledge: KnowledgeStore,
        usage: UsageStore,
        *,
        skills: SkillRegistry | None = None,
    ):
        self.workspace = workspace
        self.knowledge = knowledge
        self.usage = usage
        self.skills = skills if skills is not None else SkillRegistry(workspace.root)
        self._tool_registry: PluginRegistry[tuple[dict[str, Any], Any]] = PluginRegistry("mcp.tool")
        self._register_default_tools()

    def register_tool(self, schema: dict[str, Any], handler: Any, *, override: bool = True) -> None:
        name = str(schema.get("name") or "").strip()
        if not name:
            raise WorkspaceError("MCP 工具定义缺少 name 字段", 422)
        self._tool_registry.register(name, (schema, handler), override=override)

    def list_tools(self) -> list[dict[str, Any]]:
        schemas: list[dict[str, Any]] = []
        for name in self._tool_registry.names():
            entry = self._tool_registry.get(name)
            if entry is not None:
                schemas.append(entry[0])
        return schemas

    def list_skills(self, *, slot: str = "") -> dict[str, Any]:
        return self.skills.list_skills(slot)

    def get_skill(self, *, slot: str, name: str) -> dict[str, Any]:
        spec = self.skills.resolve(slot, name)
        return {
            **spec.to_meta_dict(),
            "body": spec.body,
            "raw_markdown": spec.raw_markdown,
        }

    def search_knowledge(
        self,
        *,
        query: str,
        domain: str = "",
        valid_only: bool = True,
        limit: int = 20,
    ) -> dict[str, Any]:
        limit = min(max(int(limit), 1), 50)
        res = self.knowledge.list_entries(
            topic=domain,
            query=query,
            offset=0,
            include_disputed=not valid_only,
            public_only=True,
        )
        entries = [e for e in res["entries"] if _is_active_public_entry(e)][:limit]
        if not entries and query.strip():
            self.usage.record_miss(origin="mcp_miss", query=query, domain=domain)
        return {
            "items": [
                {
                    "id": e["id"],
                    "revision_id": e["revision_id"],
                    "title": e["title"],
                    "domain": e.get("primary_topic") or "未分类",
                    "status": e["status"],
                    "conditions": e["conditions"],
                    "change_kind": e.get("change_kind"),
                    "trust_tier": e.get("trust_tier", "human_verified"),
                    "updated_at": e["updated_at"],
                }
                for e in entries
            ],
            "total": len(entries),
            "valid_only": bool(valid_only),
        }

    def get_knowledge(
        self, *, id: str, version: str | None = None, client: str = "agent"
    ) -> dict[str, Any]:
        detail = self.knowledge.get(id, revision_id=version)
        entry = detail["entry"]
        history = detail.get("history") or []
        target_seq = entry.get("seq", 0)
        if not _is_public_visible(entry) or any(
            not _is_public_visible(h) for h in history if h.get("seq", 0) <= target_seq
        ):
            raise WorkspaceError("P01 隐私拦截：受 local_only 私有来源约束的知识页禁止通过 MCP 读取", 403)
        if entry.get("status") == "retracted" or entry.get("evidence_status") == "unavailable":
            return {
                "id": id,
                "status": "retracted",
                "warning": "关联证据已撤回或失效，原文不再提供",
            }
        self.usage.record_event(
            target_type="knowledge_page",
            target_id=entry["id"],
            release_id=entry["revision_id"],
            action="mcp_fetched",
            actor=f"mcp:{client[:40]}",
            visibility=entry.get("visibility", "local_only"),
        )
        return {
            "entry": entry,
            "markdown": detail["markdown"],
            "verification": detail.get("verification"),
        }

    def get_evidence(self, *, evidence_id: str, client: str = "agent") -> dict[str, Any]:
        data = self.workspace.get_item(evidence_id)
        item = data["item"]
        if not _is_public_visible(item):
            raise WorkspaceError("P01 隐私拦截：local_only 私有资料禁止通过 MCP 读取", 403)
        if item.get("status") == "withdrawn":
            raise WorkspaceError("该证据来源已撤回授权，禁止返回原文", 403)
        self.usage.record_event(
            target_type="evidence",
            target_id=item["id"],
            release_id=item["revision_id"],
            action="mcp_fetched",
            actor=f"mcp:{client[:40]}",
            visibility=item.get("visibility", "local_only"),
        )
        return {
            "evidence_id": item["id"],
            "revision_id": item["revision_id"],
            "title": item["title"],
            "status": item["status"],
            "origin": item.get("origin"),
            "visibility": item.get("visibility"),
            "start_line": item.get("start_line"),
            "end_line": item.get("end_line"),
            "excerpt": item.get("excerpt"),
            "source_sha256": item["source_sha256"],
        }

    def list_changes(
        self,
        *,
        since_cursor: int = 0,
        domain: str = "",
        delta_kinds: list[str] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        limit = min(max(int(limit), 1), 50)
        allowed = set(delta_kinds) if delta_kinds else None
        cursor = int(since_cursor)
        collected: list[dict[str, Any]] = []
        while len(collected) < limit:
            res = self.knowledge.changes(after=cursor, public_only=True)
            next_cursor = res["next_after"]
            batch = res["entries"]
            for e in batch:
                if not _is_public_visible(e):
                    continue
                if domain and e.get("primary_topic") != domain:
                    continue
                if allowed and e.get("change_kind") not in allowed:
                    continue
                collected.append(_project_change_item(e))
                if len(collected) == limit:
                    cursor = e.get("seq") or next_cursor
                    break
            else:
                if next_cursor == cursor:
                    break
                cursor = next_cursor
                continue
            break
        return {"items": collected[:limit], "next_cursor": cursor}

    def get_domain_brief(
        self, *, domain: str, since_cursor: int = 0, max_items: int = 5
    ) -> dict[str, Any]:
        max_items = min(max(int(max_items), 1), 50)
        cursor = int(since_cursor)
        collected: list[dict[str, Any]] = []
        while len(collected) < max_items:
            res = self.knowledge.changes(after=cursor, public_only=True)
            next_cursor = res["next_after"]
            for e in res["entries"]:
                if not _is_active_public_entry(e):
                    continue
                if domain and e.get("primary_topic") != domain:
                    continue
                collected.append(e)
                if len(collected) == max_items:
                    cursor = e.get("seq") or next_cursor
                    break
            else:
                if next_cursor == cursor:
                    break
                cursor = next_cursor
                continue
            break
        return {
            "domain": domain,
            "items": [
                {
                    "id": e["id"],
                    "revision_id": e["revision_id"],
                    "title": e["title"],
                    "change_kind": e.get("change_kind"),
                    "trust_tier": e.get("trust_tier", "human_verified"),
                    "conditions": e.get("conditions"),
                    "updated_at": e["updated_at"],
                }
                for e in collected
            ],
            "next_cursor": cursor,
        }

    def verify_statement(
        self,
        *,
        statement: str,
        domain: str = "",
        as_of_release: str | None = None,
    ) -> dict[str, Any]:
        statement = statement.strip().strip(_GROUNDING_PUNCT)
        if not statement:
            raise WorkspaceError("待核验陈述不能为空", 422)
        terms = [t for t in (word.strip(_GROUNDING_PUNCT) for word in statement.lower().split()) if len(t) >= 2] or [statement.lower()]
        supporting = []
        contradicting = []
        offset = 0
        while True:
            res = self.knowledge.list_entries(
                topic=domain, query="", offset=offset, include_disputed=True, public_only=True
            )
            entries = res["entries"]
            for e in entries:
                if not _is_active_public_entry(e):
                    continue
                if as_of_release and e["revision_id"] != as_of_release:
                    continue
                hay = (e.get("title", "") + " " + e.get("excerpt", "") + " " + e.get("conditions", "")).lower()
                if all(t in hay for t in terms):  # 词项须全部落地：半个命中就把否定句判成 supported
                    item_ref = {
                        "page_id": e["id"],
                        "revision_id": e["revision_id"],
                        "title": e["title"],
                        "conditions": e.get("conditions"),
                        "status": e["status"],
                        "updated_at": e["updated_at"],
                    }
                    if e.get("status") == "disputed" or e.get("change_kind") == "CONTRADICT":
                        contradicting.append(item_ref)
                    else:
                        supporting.append(item_ref)
            if res["next_offset"] is None or not entries:
                break
            offset = res["next_offset"]

        if supporting and contradicting:
            verdict = "unknown"
            flag = "conflict"
        elif contradicting:
            verdict = "contradicted"
            flag = "conflict"
        elif supporting:
            verdict = "supported"
            flag = "verified"
        else:
            verdict = "unknown"
            flag = "no_evidence"
            self.usage.record_miss(origin="mcp_miss", query=statement, domain=domain)

        return {
            "statement": statement,
            "verdict": verdict,
            "flag": flag,
            "supporting_evidence": supporting,
            "contradicting_evidence": contradicting,
            "scope": "authorized_workspace_only",
        }

    def _register_default_tools(self) -> None:
        schemas = {item["name"]: item for item in TOOLS}
        handlers = {
            "search_knowledge": lambda a: self.search_knowledge(
                query=str(a.get("query", "")),
                domain=str(a.get("domain", "")),
                valid_only=bool(a.get("valid_only", True)),
                limit=int(a.get("limit", 20)),
            ),
            "get_knowledge": lambda a: self.get_knowledge(
                id=str(a.get("id", "")),
                version=a.get("version"),
                client=str(a.get("client", "agent")),
            ),
            "get_evidence": lambda a: self.get_evidence(
                evidence_id=str(a.get("evidence_id", "")),
                client=str(a.get("client", "agent")),
            ),
            "list_changes": lambda a: self.list_changes(
                since_cursor=int(a.get("since_cursor", 0)),
                domain=str(a.get("domain", "")),
                delta_kinds=a.get("delta_kinds"),
                limit=int(a.get("limit", 20)),
            ),
            "get_domain_brief": lambda a: self.get_domain_brief(
                domain=str(a.get("domain", "")),
                since_cursor=int(a.get("since_cursor", 0)),
                max_items=int(a.get("max_items", 5)),
            ),
            "verify_statement": lambda a: self.verify_statement(
                statement=str(a.get("statement", "")),
                domain=str(a.get("domain", "")),
                as_of_release=a.get("as_of_release"),
            ),
            "list_skills": lambda a: self.list_skills(slot=str(a.get("slot", ""))),
            "get_skill": lambda a: self.get_skill(
                slot=str(a.get("slot", "")),
                name=str(a.get("name", "")),
            ),
        }
        for name, fn in handlers.items():
            self.register_tool(schemas[name], fn)

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        entry = self._tool_registry.get(name)
        if entry is None:
            raise WorkspaceError(f"未知 MCP 工具：{name}", 404)
        return entry[1](arguments or {})

    def handle_jsonrpc(self, payload: dict[str, Any]) -> dict[str, Any]:
        req_id = payload.get("id")
        method = payload.get("method")
        params = payload.get("params") or {}
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "mica-mcp", "version": "0.1.0"},
                    "capabilities": {"tools": {}},
                },
            }
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.list_tools()}}
        if method == "tools/call":
            name = str(params.get("name", ""))
            args = params.get("arguments") or {}
            try:
                result = self.call_tool(name, args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(result, ensure_ascii=False, indent=2),
                            }
                        ],
                        "structuredContent": result,
                    },
                }
            except WorkspaceError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": str(exc)},
                }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Unsupported method: {method}"},
        }


def main() -> int:
    data_env = os.environ.get("MICA_DATA_DIR", "").strip()
    data_root = Path(data_env).expanduser().resolve() if data_env else Path(__file__).resolve().parents[2] / ".data"
    ws = WorkspaceStore(data_root)
    ws.open()
    kn = KnowledgeStore(ws)
    kn.open()
    us = UsageStore(ws)
    us.open()
    service = MicaMCPService(ws, kn, us)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = service.handle_jsonrpc(req)
        except Exception as exc:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": str(exc)},
            }
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
