"""Mica 只读 MCP 服务（六个标准原语，支持 HTTP JSON-RPC 与 stdio 模式）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore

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
]


class MicaMCPService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        knowledge: KnowledgeStore,
        usage: UsageStore,
    ):
        self.workspace = workspace
        self.knowledge = knowledge
        self.usage = usage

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
            domain=domain,
            query=query,
            offset=0,
            include_disputed=not valid_only,
        )
        entries = res["entries"][:limit]
        if not entries and query.strip():
            self.usage.record_miss(origin="mcp_miss", query=query, domain=domain)
        return {
            "items": [
                {
                    "id": e["id"],
                    "revision_id": e["revision_id"],
                    "title": e["title"],
                    "domain": e["domain"],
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
        detail = self.knowledge.get(id)
        entry = detail["entry"]
        if version:
            match = next((h for h in detail["history"] if h["revision_id"] == version), None)
            if match is None:
                raise WorkspaceError("指定知识版本不存在", 404)
            entry = match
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
        res = self.knowledge.changes(after=int(since_cursor))
        items = res["entries"]
        if domain:
            items = [e for e in items if e.get("domain") == domain]
        if delta_kinds:
            allowed = set(delta_kinds)
            items = [e for e in items if e.get("change_kind") in allowed]
        return {"items": items[:limit], "next_cursor": res["next_after"]}

    def get_domain_brief(
        self, *, domain: str, since_cursor: int = 0, max_items: int = 5
    ) -> dict[str, Any]:
        res = self.list_changes(since_cursor=since_cursor, domain=domain, limit=max_items)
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
                for e in res["items"]
            ],
            "next_cursor": res["next_cursor"],
        }

    def verify_statement(
        self,
        *,
        statement: str,
        domain: str = "",
        as_of_release: str | None = None,
    ) -> dict[str, Any]:
        statement = statement.strip()
        if not statement:
            raise WorkspaceError("待核验陈述不能为空", 422)
        terms = [t.lower() for t in statement.split() if len(t) >= 2] or [statement.lower()]
        res = self.knowledge.list_entries(
            domain=domain, query="", offset=0, include_disputed=True
        )
        supporting = []
        contradicting = []
        for e in res["entries"]:
            if as_of_release and e["revision_id"] != as_of_release:
                continue
            hay = (e.get("title", "") + " " + e.get("excerpt", "") + " " + e.get("conditions", "")).lower()
            if sum(1 for t in terms if t in hay) >= max(1, len(terms) // 2):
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

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        dispatch = {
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
        }
        if name not in dispatch:
            raise WorkspaceError(f"未知 MCP 工具：{name}", 404)
        return dispatch[name](arguments or {})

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
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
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
    data_root = Path(__file__).resolve().parents[2] / "workspace-data"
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
