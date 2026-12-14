"""Step 1 架构防退化 AST 守卫与核心底座单元测试。"""

from __future__ import annotations

import ast
import io
import os
import re
import sqlite3
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mica.core.events import EventBus
from mica.core.ext import HotDirectoryLoader
from mica.core.primitives import (
    WorkspaceError,
    json_dumps,
    json_loads,
    new_id,
    now_iso,
    require_field,
    sha256_bytes,
    sha256_text,
    workspace_clock,
)
from mica.core.schema import ensure_shared_schema, register_shared_schema
from mica.ingest.doc_extract import MEDIA_TYPES, extract_docx_text, extract_pdf_text
from mica.knowledge.chat import ResearchChatService
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.storage import StorageService
from mica.knowledge.workspace import WorkspaceStore
from mica.search.pipeline import get_search_runtime

MICA_ROOT = Path(__file__).resolve().parent.parent / "mica"


def _iter_py_files(subdir: str = "") -> list[Path]:
    base = MICA_ROOT / subdir if subdir else MICA_ROOT
    return sorted(base.rglob("*.py"))


def _is_type_checking_if(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _collect_runtime_imports(py_file: Path, src_mod: str, all_mods: set[str]) -> set[str]:
    """收集运行时真正执行的内部 mica.* import（忽略 if TYPE_CHECKING: 分支）。"""
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    found: set[str] = set()

    def walk(node: ast.AST) -> None:
        if _is_type_checking_if(node):
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("mica"):
                    for cand in (alias.name, ".".join(alias.name.split(".")[:-1])):
                        if cand in all_mods and cand != src_mod:
                            found.add(cand)
                            break
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = src_mod.split(".")
                if py_file.name != "__init__.py":
                    base = base[:-1]
                base = base[: len(base) - (node.level - 1)]
                target = ".".join(base + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            if target.startswith("mica"):
                for cand in (target, ".".join(target.split(".")[:-1])):
                    if cand in all_mods and cand != src_mod:
                        found.add(cand)
                        break
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(tree)
    return found


def _extract_execute_sql_literals(py_file: Path) -> list[tuple[int, str]]:
    """提取文件内所有 .execute(...) 调用的静态 SQL 字符串片段。"""
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "execute"
            and node.args
        ):
            arg0 = node.args[0]
            if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                out.append((node.lineno, arg0.value))
            elif isinstance(arg0, ast.JoinedStr):
                joined = " ".join(
                    v.value for v in arg0.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
                )
                out.append((node.lineno, joined))
    return out


# ---------------------------------------------------------------------------
# 架构防退化 AST 守卫（Step 1）
# ---------------------------------------------------------------------------


def test_guard_no_reverse_import_from_api() -> None:
    """守卫 1：非 api/ 的核心业务与公共底座禁止反向导入 mica.api。"""
    violations: list[str] = []
    for py_file in _iter_py_files():
        rel = py_file.relative_to(MICA_ROOT).as_posix()
        if rel.startswith("api/") or rel in ("main.py", "channels/api.py"):
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "mica.api" or alias.name.startswith("mica.api."):
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "mica.api" or mod.startswith("mica.api.") or (node.level > 0 and mod.startswith("api")):
                    violations.append(f"{rel}:{node.lineno} from {mod}")
    assert not violations, f"检测到非 API 层反向依赖 mica.api：\n" + "\n".join(violations)


def test_guard_no_write_sql_in_api_layer() -> None:
    """守卫 2：mica/api/ 路由层禁止直接执行写库 SQL（INSERT/UPDATE/DELETE）。"""
    write_kw = re.compile(r"\b(INSERT|UPDATE|DELETE)\b", re.I)
    violations: list[str] = []
    for py_file in _iter_py_files("api"):
        rel = py_file.relative_to(MICA_ROOT).as_posix()
        for lineno, sql in _extract_execute_sql_literals(py_file):
            if write_kw.search(sql):
                violations.append(f"{rel}:{lineno}: {sql.strip()[:80]}")
    assert not violations, f"检测到 API 层绕过 Store 直接写库：\n" + "\n".join(violations)


def test_guard_items_table_single_writer() -> None:
    """守卫 3：全库除 mica/knowledge/workspace.py 外禁止对 items 表执行写库 SQL。"""
    items_write = re.compile(r"(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE|DELETE\s+FROM)\s+items\b", re.I)
    violations: list[str] = []
    for py_file in _iter_py_files():
        rel = py_file.relative_to(MICA_ROOT).as_posix()
        if rel == "knowledge/workspace.py":
            continue
        for lineno, sql in _extract_execute_sql_literals(py_file):
            if items_write.search(sql):
                violations.append(f"{rel}:{lineno}: {sql.strip()[:80]}")
    assert not violations, f"检测到非 WorkspaceStore 直接写入 items 表：\n" + "\n".join(violations)


def test_guard_no_workspace_circular_imports() -> None:
    """守卫 4：mica/knowledge/workspace.py 禁止与任何内部模块形成双向循环依赖。"""
    py_files = _iter_py_files()
    mod_of: dict[Path, str] = {}
    for p in py_files:
        parts = list(p.relative_to(MICA_ROOT).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        mod_of[p] = "mica." + ".".join(parts) if parts else "mica"
    all_mods = set(mod_of.values())
    graph = {mod_of[p]: _collect_runtime_imports(p, mod_of[p], all_mods) for p in py_files}

    ws_mod = "mica.knowledge.workspace"
    cycles = [
        target for target in sorted(graph.get(ws_mod, set())) if ws_mod in graph.get(target, set())
    ]
    assert not cycles, f"检测到 workspace.py 仍存在双向循环依赖：{cycles}"


# ---------------------------------------------------------------------------
# Step 1 新建底座单测与 Bug 回归验证
# ---------------------------------------------------------------------------


def test_core_primitives_basics() -> None:
    fixed = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    with workspace_clock(lambda: fixed):
        assert now_iso().startswith("2026-06-01T12:00:00")
    assert len(new_id()) == 32
    assert json_dumps({"b": 1, "a": "中文"}) == '{"a":"中文","b":1}'
    assert json_loads(None, default=[]) == []
    assert json_loads("{bad", default={"ok": False}) == {"ok": False}
    assert sha256_bytes(b"mica") == sha256_text("mica")
    assert require_field({"title": "  hello  "}, "title", max_len=10) == "hello"
    with pytest.raises(WorkspaceError) as exc_info:
        require_field({"title": "   "}, "title")
    assert exc_info.value.status == 422


def test_core_schema_shared_tables_ready_after_workspace_open(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    with ws.connection() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"workspace_settings", "paper_downloads", "item_topics"}.issubset(tables)
    # 即使未先调用 SourceStore.open() / SettingsStore.open()，三张共享表均可直接查询
    with ws.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM workspace_settings").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM paper_downloads").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM item_topics").fetchone()[0] == 0


def test_core_event_bus_isolation_and_unsubscribe() -> None:
    bus = EventBus()
    received: list[str] = []

    def bad_handler(_payload: dict) -> None:
        raise RuntimeError("boom")

    def good_handler(payload: dict) -> None:
        received.append(payload["id"])

    bus.subscribe("knowledge.published", bad_handler)
    unsub = bus.subscribe("knowledge.published", good_handler)

    errors = bus.emit("knowledge.published", {"id": "p1"})
    assert len(errors) == 1
    assert received == ["p1"]

    unsub()
    unsub()  # 幂等取消
    assert bus.subscriber_count("knowledge.published") == 1
    bus.emit("knowledge.published", {"id": "p2"})
    assert received == ["p1"]


def test_core_hot_directory_loader_mtime_and_error_dedup(tmp_path: Path) -> None:
    loader = HotDirectoryLoader(
        pattern="*.txt",
        parser=lambda p: (lambda s: (_ for _ in ()).throw(ValueError("bad")) if "BROKEN" in s else s)(
            p.read_text(encoding="utf-8").strip()
        ),
    )
    good = tmp_path / "a.txt"
    bad = tmp_path / "b.txt"
    good.write_text("v1", encoding="utf-8")
    bad.write_text("BROKEN", encoding="utf-8")

    items = loader.scan([tmp_path])
    assert list(items.values()) == ["v1"]
    assert len(loader.errors()) == 1

    # 重复扫描未修改的损坏文件不叠加重复报错
    loader.scan([tmp_path])
    assert len(loader.errors()) == 1

    # 修复损坏文件并推进 mtime_ns 后自动重载清错
    bad.write_text("fixed", encoding="utf-8")
    st = bad.stat()
    os.utime(bad, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    items2 = loader.scan([tmp_path])
    assert sorted(items2.values()) == ["fixed", "v1"]
    assert loader.errors() == []

    # 删除文件后自动清理缓存
    good.unlink()
    items3 = loader.scan([tmp_path])
    assert list(items3.values()) == ["fixed"]


def test_ingest_doc_extract_pdf_and_docx() -> None:
    assert MEDIA_TYPES[".pdf"] == "application/pdf"
    assert extract_pdf_text(b"") == ""

    with pytest.raises(WorkspaceError):
        extract_docx_text(b"not-a-zip")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Hello Mica</w:t></w:r></w:p></w:body></w:document>",
        )
    assert extract_docx_text(buf.getvalue()) == "Hello Mica"


def test_mark_item_verified_syncs_search_index(tmp_path: Path) -> None:
    """回归验证：mark_item_verified 同步更新 runtime.sqlite 与 search_index.db 的 trust_tier。"""
    ws = WorkspaceStore(tmp_path)
    ws.open()
    item = ws.import_item(
        filename="paper.txt",
        title="Optical Interconnect Scaling",
        domain="AI Networking",
        media_type="text/plain",
        data=b"Optical interconnect reaches 448G per lane.",
        text="Optical interconnect reaches 448G per lane.",
        origin="external_readonly",
        visibility="public_source",
    )
    item_id = item["id"]
    # 模拟未核验状态（ai_anchored）并写入索引
    with ws.connection(write=True) as db:
        db.execute("UPDATE items SET trust_tier='ai_anchored' WHERE id=?", (item_id,))
    rt = get_search_runtime(ws)
    rt.coordinator.upsert_item(item_id)
    with sqlite3.connect(rt.catalog.db_path) as sdb:
        before = sdb.execute("SELECT trust_tier FROM indexed_docs WHERE doc_key=?", (f"item:{item_id}",)).fetchone()
    assert before is not None and before[0] == "ai_anchored"

    assert ws.mark_item_verified(item_id) is True

    with sqlite3.connect(rt.catalog.db_path) as sdb:
        after = sdb.execute("SELECT trust_tier FROM indexed_docs WHERE doc_key=?", (f"item:{item_id}",)).fetchone()
    assert after is not None and after[0] == "human_verified"


def test_research_chat_uses_dynamic_retrieval_getter(tmp_path: Path) -> None:
    """回归验证：ResearchChatService 通过 retrieval_getter 动态获取热切换后的 pipeline。"""
    ws = WorkspaceStore(tmp_path)
    ws.open()
    settings = SettingsStore(ws)
    settings.open()
    knowledge = KnowledgeStore(ws)
    knowledge.open()

    calls: list[str] = []

    class _FakePipeline:
        def __init__(self, tag: str) -> None:
            self.tag = tag

        def search_chunks(self, query: str, flt, *, limit: int = 8, max_excerpt_chars: int = 2200):
            calls.append(self.tag)
            return type("Res", (), {"hits": []})()

    holder = {"pipe": _FakePipeline("v1")}
    chat = ResearchChatService(
        ws, knowledge, settings, retrieval_getter=lambda: holder["pipe"]
    )
    chat.open()

    chat._retrieve_context("optical", scope_domain="", public_only=False)
    holder["pipe"] = _FakePipeline("v2")
    chat._retrieve_context("optical", scope_domain="", public_only=False)
    assert calls == ["v1", "v2"]


# ---------------------------------------------------------------------------
# Step 2 架构守卫：IM 注册表化 + Service 层零 Starlette 耦合
# ---------------------------------------------------------------------------


def _count_eq_var_in_method(file_path: Path, class_name: str, method_name: str, var_name: str) -> list[int]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == method_name:
                    for sub in ast.walk(item):
                        if isinstance(sub, ast.Compare) and isinstance(sub.left, ast.Name) and sub.left.id == var_name:
                            if any(isinstance(op, ast.Eq) for op in sub.ops):
                                lines.append(sub.lineno)
    return lines


def test_guard_channels_engine_no_hardcoded_intent_dispatch() -> None:
    """守卫 5：ChannelEngine._dispatch_message 禁止硬编码 if intent == 分发链。"""
    hits = _count_eq_var_in_method(
        MICA_ROOT / "channels" / "engine.py", "ChannelEngine", "_dispatch_message", "intent"
    )
    assert not hits, f"channels/engine.py::_dispatch_message 出现硬编码 intent == 分发（行号 {hits}），请改用 ChannelCommandRegistry"


def test_guard_channels_control_no_hardcoded_action_dispatch() -> None:
    """守卫 6：ChannelController.execute 禁止硬编码 if action == 分发链。"""
    hits = _count_eq_var_in_method(
        MICA_ROOT / "channels" / "control.py", "ChannelController", "execute", "action"
    )
    assert not hits, f"channels/control.py::execute 出现硬编码 action == 分发（行号 {hits}），请改用 ChannelCommandRegistry"


def test_guard_service_modules_no_starlette_import() -> None:
    """守卫 7：下沉的领域服务与声明式技能层禁止反向依赖 Starlette HTTP 框架。"""
    targets = [
        MICA_ROOT / "knowledge" / "studio_service.py",
        MICA_ROOT / "knowledge" / "workspace_service.py",
        MICA_ROOT / "knowledge" / "settings_tavily.py",
        MICA_ROOT / "knowledge" / "settings_prompts.py",
        MICA_ROOT / "knowledge" / "settings_ops.py",
        MICA_ROOT / "knowledge" / "taste_scoring.py",
        MICA_ROOT / "mcp_server.py",
        *(MICA_ROOT / "skills").glob("*.py"),
        *(MICA_ROOT / "llm").glob("*.py"),
        *(MICA_ROOT / "ingest").glob("*.py"),
    ]
    violations: list[str] = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("starlette"):
                        violations.append(f"{path.relative_to(MICA_ROOT)}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("starlette"):
                violations.append(f"{path.relative_to(MICA_ROOT)}:{node.lineno} from {node.module}")
    assert not violations, f"领域服务/技能层禁止依赖 starlette：{violations}"


def _collect_top_level_imports(py_file: Path, src_mod: str, all_mods: set[str]) -> set[str]:
    """仅收集模块顶层导入（跳过函数/类体与 TYPE_CHECKING），用于检测真实 import-time 环依赖。"""
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    found: set[str] = set()

    def walk(node: ast.AST) -> None:
        if _is_type_checking_if(node):
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("mica"):
                    for cand in (alias.name, ".".join(alias.name.split(".")[:-1])):
                        if cand in all_mods and cand != src_mod:
                            found.add(cand)
                            break
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = src_mod.split(".")
                if py_file.name != "__init__.py":
                    base = base[:-1]
                base = base[: len(base) - (node.level - 1)]
                target = ".".join(base + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            if target.startswith("mica"):
                for cand in (target, ".".join(target.split(".")[:-1])):
                    if cand in all_mods and cand != src_mod:
                        found.add(cand)
                        break
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(tree)
    return found


def test_guard_no_top_level_circular_imports_repo_wide() -> None:
    """守卫 8：全库非 __init__ 模块禁止任何长度的顶层循环导入（Tarjan SCC 全图守卫）。"""
    py_files = _iter_py_files()
    mod_of: dict[Path, str] = {}
    is_init: dict[str, bool] = {}
    for p in py_files:
        parts = list(p.relative_to(MICA_ROOT).with_suffix("").parts)
        init_flag = parts[-1] == "__init__"
        if init_flag:
            parts = parts[:-1]
        mod_name = "mica." + ".".join(parts) if parts else "mica"
        mod_of[p] = mod_name
        is_init[mod_name] = init_flag

    all_mods = set(mod_of.values())
    non_init = {m for m, flag in is_init.items() if not flag}
    graph = {
        mod_of[p]: (_collect_top_level_imports(p, mod_of[p], all_mods) & non_init)
        for p in py_files
        if not is_init[mod_of[p]]
    }

    state = {"idx": 0}
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(v: str) -> None:
        indices[v] = lowlink[v] = state["idx"]
        state["idx"] += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph.get(v, set())):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            comp: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                sccs.append(sorted(comp))

    for m in sorted(non_init):
        if m not in indices:
            strongconnect(m)
    assert not sccs, f"检测到全库非 __init__ 顶层循环导入环：{sccs}"


def test_guard_api_studio_thin_boundary() -> None:
    """守卫 9：api/studio.py 禁止直接调用底层模型或微信推送客户端（不设机械行数上限）。"""
    studio_api = MICA_ROOT / "api" / "studio.py"
    text = studio_api.read_text(encoding="utf-8")
    for forbidden in ("invoke_pool_model", "stream_pool_model", "WeChatMPClient"):
        assert forbidden not in text, f"api/studio.py 不应直接调用 {forbidden}，请委托给 studio_service.py"


def test_guard_no_raw_http_client_outside_ingest_http() -> None:
    """守卫 10：禁止在 mica/ingest/http_client.py 之外直接构造裸 httpx.Client/AsyncClient 或调用 urllib.request.urlopen。"""
    allowed = {MICA_ROOT / "ingest" / "http_client.py"}
    violations: list[str] = []
    for path in sorted(MICA_ROOT.rglob("*.py")):
        if path in allowed:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute):
                if func.attr in ("Client", "AsyncClient") and isinstance(func.value, ast.Name) and func.value.id == "httpx":
                    violations.append(f"{path.relative_to(MICA_ROOT)}:{node.lineno} httpx.{func.attr}()")
                elif func.attr == "urlopen":
                    violations.append(f"{path.relative_to(MICA_ROOT)}:{node.lineno} urlopen()")
    assert not violations, f"检测到绕过 mica.ingest.http_client.build_http_client 的裸 HTTP 客户端：{violations}"
