"""模型、搜索、二元自治模式与自动处理日志接口。"""

import platform
import re
import sys

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from mica.api import Route
from mica import __version__
from mica.api.workspace import WORKSPACE_API, _field, _object_body
from mica.config import runtime_config
from mica.knowledge.domain_policy import domain_key, domain_override, policy_for
from mica.knowledge.notebooklm_cli import (
    NOTEBOOKLM_REQUIREMENT,
    browser_install_python,
    can_auto_install,
    can_launch_login,
    find_system_browser,
    install_notebooklm,
    launch_notebooklm_login,
    require_notebooklm_version,
    run_notebooklm,
    subprocess_text_kwargs,
    utf8_env,
)
from mica.knowledge.settings import DEFAULT_DOMAIN_PROMPTS
from mica.knowledge.wechat_mp import WeChatMPClient
from mica.knowledge.workspace import WorkspaceError

ABOUT_META = {
    "app": "mica",
    "tagline": "你的个人智库",
    "author": "何志川",
    "wechat": "KeyholeView",
    "project_url": "https://github.com/SourceAstra/mica",
    "gitee_url": "https://gitee.com/chris_huo/mica",
    "license": "MIT",
}

# 关于页「更新说明」：与 CHANGELOG.md 的当期小节保持一致（发新版本时同步改这两处）。
RELEASE_NOTES = {
    "version": "0.1.11",
    "date": "2026-12-16",
    "sections": [
        {
            "title": "亮点",
            "items": [
                "**智库「领域 / 专题」分家**：领域只认画像领域，专题挂在领域下；收入智库、导入资料、手机投喂入库都选领域和专题，存量资料自动归类，升级即可用",
            ],
        },
        {
            "title": "更新内容",
            "items": [
                "**创作台选题库两区**：备选区沉淀高价值选题、临时区随手记，精选星标置顶",
                "**深挖证据面板**：按专题看证据、「阅读正文」直开伴读工作台、PDF 证据一键入库",
                "**睡梦巩固与调优升级**：巩固协议重写通过真模型验收、调优误杀消除、单份资料上限设置可调",
                "**性能与架构**：十万篇级存储与检索提速；模块化架构与零配置运行时落地",
                "**修复与打磨**：IM 公众号投喂误合并修复、IM 卡片三档评价与下拉菜单（飞书）、更新弹窗按平台直链、审查修复一轮",
            ],
        },
    ],
}

RELEASES_API = "https://api.github.com/repos/SourceAstra/mica/releases/latest"
RELEASES_PAGE = "https://github.com/SourceAstra/mica/releases/latest"
GITEE_RELEASES_PAGE = "https://gitee.com/chris_huo/mica/releases"
GITEE_LATEST_JSON = "https://gitee.com/chris_huo/mica/raw/master/latest.json"
_UPDATE_CACHE: dict[str, object] = {"at": 0.0, "payload": None}
_UPDATE_TTL_SECONDS = 3600.0


def _version_tuple(text: str) -> tuple[int, ...]:
    match = re.fullmatch(r"[vV]?(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})", text)
    return tuple(map(int, match.groups())) if match else ()


def _asset_key() -> str:
    """本机安装包标识，与 publish.sh 写进 latest.json assets 的键一致。"""
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    return f"{sys.platform}-{'x64' if arch == 'amd64' and sys.platform == 'win32' else arch}"


def _platform_download(assets: object) -> tuple[str, str]:
    """按本机系统与架构挑安装包直链；清单里没有对应包时为空，前端改指发布页。"""
    url = str((assets.get(_asset_key()) if isinstance(assets, dict) else "") or "")
    label = {"linux": "Linux 版", "win32": "Windows 版"}.get(sys.platform, platform.system())
    return url, f"下载 {label}" if url else ""


def _extract_release_highlights(raw: object, *, limit: int = 5) -> list[str]:
    """从 release body 或 notes 列表中提取最多 limit 条简洁更新亮点。"""
    if isinstance(raw, list):
        return [str(x).strip()[:160] for x in raw if str(x).strip()][:limit]
    # 只取本次更新，不带「历史版本」节；保留 **标题** 供前端分出「标题 + 说明」
    text = str(raw or "").split("## 历史版本", 1)[0].strip()
    if not text:
        return []
    out: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "<!--", ">")):
            continue
        if re.match(r"^[-*•]\s+", s):
            s = re.sub(r"^[-*•]\s+", "", s).strip()
        elif out:
            continue
        if s:
            out.append(s[:160])
        if len(out) >= limit:
            break
    return out


def _check_github_release() -> dict[str, object]:
    """镜像有更新时直接返回，否则向 GitHub 核对。"""
    from mica.ingest.http_client import build_http_client

    err_gitee = ""
    try:
        # Gitee 是国内站：必须禁用环境代理直连——trust_env=True 会吃终端里的
        # HTTP(S)_PROXY，请求绕道代理后拿到的非 JSON 会被误报成网络故障。
        with build_http_client(5.0, target_url=GITEE_LATEST_JSON, allow_proxy=False, follow_redirects=True) as client:
            resp = client.get(GITEE_LATEST_JSON, headers={"User-Agent": "mica-updates"})
        if resp.status_code == 200:
            data = resp.json()
            tag = str(data.get("version") or "").strip()
            if (version := _version_tuple(tag)) > _version_tuple(__version__):
                latest = tag.lstrip("vV")
                download_url, download_label = _platform_download(data.get("assets"))
                return {
                    "state": "ok",
                    "latest": latest,
                    "has_update": True,
                    "release_url": GITEE_RELEASES_PAGE,
                    "gitee_url": GITEE_RELEASES_PAGE,
                    "github_url": RELEASES_PAGE,
                    "download_url": download_url,
                    "download_label": download_label,
                    "published_at": str(data.get("date") or data.get("published_at") or "").strip()[:10],
                    "highlights": _extract_release_highlights(data.get("highlights") or data.get("notes") or data.get("summary")),
                    "source": "gitee",
                }
            err_gitee = f"镜像版本 {tag} 未发现更新" if version else "镜像清单版本无效"
        else:
            err_gitee = f"镜像返回 HTTP {resp.status_code}"
    except Exception as exc:
        err_gitee = f"{type(exc).__name__}: {exc}"

    try:
        with build_http_client(6.0, target_url=RELEASES_API, allow_proxy=True, follow_redirects=True) as client:
            resp = client.get(RELEASES_API, headers={"Accept": "application/vnd.github+json", "User-Agent": "mica-updates"})
        if resp.status_code != 200:
            return {
                "state": "unavailable",
                "reason": f"GitHub 返回 {resp.status_code}（Gitee：{err_gitee}）",
            }
        rel = resp.json()
        tag = str(rel.get("tag_name") or "").strip()
        if not _version_tuple(tag):
            return {"state": "unavailable", "reason": f"GitHub 发行版本无效（Gitee：{err_gitee}）"}
    except Exception as exc:  # 网络超时/代理失败：如实报告两条链路的失败原因
        return {
            "state": "unavailable",
            "reason": f"GitHub 核对失败：{type(exc).__name__}（Gitee：{err_gitee}）",
        }

    latest = tag.lstrip("vV")
    has_update = _version_tuple(latest) > _version_tuple(__version__)
    return {
        "state": "ok",
        "latest": latest,
        "has_update": has_update,
        "release_url": RELEASES_PAGE,
        "gitee_url": GITEE_RELEASES_PAGE,
        "github_url": RELEASES_PAGE,
        "download_url": "",  # GitHub 兜底链路不带分平台清单，前端改指发布页
        "download_label": "",
        "published_at": str(rel.get("published_at") or "").strip()[:10],
        "highlights": _extract_release_highlights(rel.get("body")),
        "source": "github",
    }


async def updates_check(request: Request) -> JSONResponse:
    import time

    force = request.query_params.get("force") == "1"
    now = time.time()
    cached = _UPDATE_CACHE.get("payload")
    if not force and isinstance(cached, dict) and now - float(_UPDATE_CACHE.get("at") or 0.0) < _UPDATE_TTL_SECONDS:
        return JSONResponse({**cached, "current": __version__, "cached": True})

    result = await run_in_threadpool(_check_github_release)
    payload = {**result, "current": __version__, "checked_at": now, "cached": False}
    if result.get("state") == "ok":
        _UPDATE_CACHE["at"] = now
        _UPDATE_CACHE["payload"] = result
    return JSONResponse(payload)


async def about(request: Request) -> JSONResponse:
    def _load() -> dict[str, object]:
        return {
            **ABOUT_META,
            "version": __version__,
            "release_notes": RELEASE_NOTES,
            "runtime": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "data_dir": str(request.app.state.workspace.root),
            },
        }

    return JSONResponse(await run_in_threadpool(_load))


async def model_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_setting, "model"))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_model, body))


async def output_language_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_output_language))
    return JSONResponse(await run_in_threadpool(store.update_output_language, await _object_body(request)))


async def search_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_setting, "search"))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_search, body))


async def budgets_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_budgets))
    return JSONResponse(await run_in_threadpool(store.update_budgets, await _object_body(request)))


async def model_usage(request: Request) -> JSONResponse:
    days = request.query_params.get("days", "1")
    if days not in ("1", "7", "30"):
        raise WorkspaceError("请选择今天、近 7 天或近 30 天", 422)
    return JSONResponse(await run_in_threadpool(request.app.state.settings.model_usage_summary, int(days)))


async def runtime_config_diagnostics(request: Request) -> JSONResponse:
    return JSONResponse(
        await run_in_threadpool(runtime_config.diagnostics, data_root=request.app.state.workspace.root)
    )


async def discovery_setting(request: Request) -> JSONResponse:
    discovery = request.app.state.discovery
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(discovery.overview))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(discovery.configure, body))


async def test_connection(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.test_connection, _field(body, "kind")
    )
    return JSONResponse(res)


async def autonomy_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_autonomy))
    body = await _object_body(request)
    res = await run_in_threadpool(
        store.set_autonomy,
        mode=_field(body, "mode"),
        forbid_local_external=body.get("forbid_local_external") if isinstance(body.get("forbid_local_external"), bool) else None,
        revision_id=body.get("revision_id") if isinstance(body.get("revision_id"), str) else None,
    )
    return JSONResponse(res)


async def autonomy_logs(request: Request) -> JSONResponse:
    logs = await run_in_threadpool(request.app.state.settings.list_autonomy_logs)
    return JSONResponse({"logs": logs})


async def undo_autonomy_log(request: Request) -> JSONResponse:
    res = await run_in_threadpool(
        request.app.state.settings.undo_autonomy_log, request.path_params["log_id"]
    )
    return JSONResponse(res)


async def model_pool(request: Request) -> JSONResponse:
    """读取或保存多模型池及激活模型配置。"""
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_model_pool))
    body = await _object_body(request)
    res = await run_in_threadpool(store.save_model_pool, body)
    if any(m.get("enabled") and m.get("api_key_configured") for m in res.get("models", [])):
        discovery = getattr(request.app.state, "discovery", None)
        if discovery is not None:
            discovery.notify_screen_wake()
    return JSONResponse(res)


async def discover_models_endpoint(request: Request) -> JSONResponse:
    """读取模型目录，并按发现范围和关键词筛选。"""
    body = await _object_body(request)
    model_filter = _field(body, "model_filter").lower() or "free"
    if model_filter not in ("free", "all"):
        raise WorkspaceError("模型发现范围须为 free 或 all", 422)
    res = await run_in_threadpool(
        request.app.state.settings.discover_models,
        base_url=_field(body, "base_url"),
        protocol=_field(body, "protocol"),
        api_key=_field(body, "api_key"),
        api_key_env=_field(body, "api_key_env"),
        existing_uid=_field(body, "existing_uid"),
        user_agent=_field(body, "user_agent"),
        model_filter=model_filter,
        keyword=_field(body, "keyword"),
    )
    return JSONResponse(res)


async def test_model_endpoint(request: Request) -> JSONResponse:
    """对模型池中的模型配置执行最小对话探活。"""
    body = await _object_body(request)
    res = await run_in_threadpool(request.app.state.settings.test_model_entry, body)
    return JSONResponse(res)


async def tavily_pool_status(request: Request) -> JSONResponse:
    """查看 Tavily 多 Key 资源池与本月小黑屋状态。"""
    res = await run_in_threadpool(request.app.state.settings.get_tavily_pool_status)
    return JSONResponse(res)


async def test_tavily_pool_endpoint(request: Request) -> JSONResponse:
    """探测 Tavily 资源池可用性（支持单槽位或全池自动切换探测）。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.test_tavily_pool,
        fingerprint=_field(body, "fingerprint"),
        query=_field(body, "query") or "open source knowledge base",
    )
    return JSONResponse(res)


async def jail_tavily_key_endpoint(request: Request) -> JSONResponse:
    """手动将指定 Tavily Key 关入本月小黑屋。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.jail_tavily_key,
        _field(body, "fingerprint"),
        reason=_field(body, "reason") or "手动移入本月小黑屋",
    )
    return JSONResponse(res)


async def release_tavily_keys_endpoint(request: Request) -> JSONResponse:
    """将指定或全部 Tavily Key 移出本月小黑屋。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.release_tavily_keys,
        fingerprint=_field(body, "fingerprint"),
        release_all=body.get("all") is True,
    )
    return JSONResponse(res)


async def query_search_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(request.app.state.settings.search_query,
        _field(body, "query"), max_results=body.get("max_results"),
        days=body.get("days"),
        topic=_field(body, "topic") or "general", search_depth=_field(body, "search_depth") or "basic")
    return JSONResponse(result)


async def query_tavily_endpoint(request: Request) -> JSONResponse:
    """执行公开关键词检索（支持自动切换顺延并将耗尽 Key 关入本月小黑屋）。"""
    body = await _object_body(request)
    raw_max, days = body.get("max_results"), body.get("days")
    res = await run_in_threadpool(
        request.app.state.settings.tavily_search,
        _field(body, "query"),
        max_results=raw_max if type(raw_max) is int else None,
        days=days if type(days) is int else None,
        topic=_field(body, "topic") or "general",
        search_depth=_field(body, "search_depth") or "basic",
    )
    return JSONResponse(res)


def _policy_domain(request: Request) -> str:
    domain = request.query_params.get("domain", "").strip()
    if len(domain) > 500:
        raise WorkspaceError("领域名称过长", 422)
    return domain


def _confirmed_domain(domain: str, profile: dict) -> str:
    key = domain_key(domain)
    for value in profile.get("domains") or []:
        if isinstance(value, str) and domain_key(value) == key:
            return value
    raise WorkspaceError("请从已确认的人物画像领域中选择", 422)


def _policy_response(record: dict, domain: str) -> dict:
    return {
        "key": record["key"],
        "revision_id": record["revision_id"],
        "updated_at": record["updated_at"],
        "value": policy_for(record, domain),
        "fallback": record["value"] if domain else DEFAULT_DOMAIN_PROMPTS,
        "has_overrides": bool(domain_override(record, domain)),
    }


async def domain_prompts_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    domain = _policy_domain(request)
    if request.method == "GET":
        return JSONResponse(_policy_response(await run_in_threadpool(store.get_domain_prompts), domain))
    body = await _object_body(request)

    def _save() -> dict:
        active = request.app.state.profiles.current() if domain else None
        selected = _confirmed_domain(domain, (active or {}).get("profile") or {}) if domain else ""
        return _policy_response(store.update_domain_prompts(body, selected), selected)

    return JSONResponse(await run_in_threadpool(_save))


async def generate_domain_prompts_endpoint(request: Request) -> JSONResponse:
    """根据人物画像（P01 剥离私有约束）自动生成跨领域提示词与关键词策略。"""
    body = await _object_body(request)
    domain = _policy_domain(request)

    def _run() -> dict:
        if domain:
            active = request.app.state.profiles.current() or {}
            profile = active.get("profile") or {}
            selected = _confirmed_domain(domain, profile)
            return request.app.state.settings.generate_domain_prompts({**profile, "domains": [selected]})
        prof = body.get("profile")
        if not isinstance(prof, dict) or not prof.get("domains"):
            snap = request.app.state.profiles.snapshot()
            active_or_draft = snap.get("draft") or snap.get("active")
            prof = (active_or_draft or {}).get("profile") or {}
        return request.app.state.settings.generate_domain_prompts(prof)

    return JSONResponse(await run_in_threadpool(_run))


async def wechat_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_wechat_mp))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_wechat_mp, body))


async def test_wechat_setting(request: Request) -> JSONResponse:
    await _object_body(request)

    def _run() -> dict:
        app_id, app_secret, _cfg = request.app.state.settings.resolve_wechat_credentials()
        token = WeChatMPClient.get_access_token(app_id, app_secret)
        return {
            "ok": True,
            "message": f"微信公众号凭证校验成功（access_token 已获取，前缀 {token[:6]}...）",
        }

    return JSONResponse(await run_in_threadpool(_run))


async def studio_channels_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_studio_channels))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_studio_channels, body))


async def notebooklm_connection(request: Request) -> JSONResponse:
    """检测 NotebookLM CLI 的安装、浏览器与 Google 登录状态（跨平台适配 Win32/Linux）。"""
    import json as _json
    import subprocess

    PROBE_BROWSER_DEPS = (
        "import playwright.sync_api; "
        "from playwright.sync_api import sync_playwright; "
        "p = sync_playwright().start(); "
        "b = p.chromium.launch(headless=True); b.close(); p.stop()"
    )

    def _run() -> dict:
        cfg = request.app.state.settings.get_studio_channels()
        cli = cfg.get("ppt_cli_path") or ""
        sys_browser = find_system_browser()
        out: dict = {
            "cli_found": bool(cli),
            "cli_path": cli,
            "cli_version": "",
            "browser_ready": False,
            "browser_hint": "",
            "system_browser": sys_browser,
            "can_install_browser": False,
            "can_launch_login": can_launch_login(),
            "logged_in": False,
            "account": "",
            "cookie_expires_at": "",
            "auth_source": "",
            "profile": "",
            "status": "cli_missing",
            "hint": "",
            "steps": [],
            "next_step": "",
        }

        def _steps() -> None:
            cli_ready = bool(out["cli_version"])
            out["can_auto_install"] = not cli_ready and can_auto_install(str(cfg["ppt"].get("cli_path") or ""))
            login_cmd = f"notebooklm login --browser {sys_browser}" if (sys_browser and not out["browser_ready"]) else "notebooklm login"
            out["steps"] = [
                {
                    "id": "install_cli",
                    "title": "安装 NotebookLM CLI",
                    "cmd": f'pip install -U "{NOTEBOOKLM_REQUIREMENT}"',
                    "done": cli_ready,
                    "note": "需要 Python 3.10+；若下方支持可点「一键安装」自动配置独立工具环境，或手工填写已有 CLI 路径。",
                },
                {
                    "id": "install_browser",
                    "title": "浏览器登录环境",
                    "cmd": "playwright install chromium",
                    "done": bool(cli_ready and (out["browser_ready"] or out["logged_in"] or sys_browser)),
                    "note": f"已检测到本机 {sys_browser}，可直接用于登录。" if sys_browser else "首次登录需 Chromium 内核（约 150 MB），或安装 Chrome/Edge 后跳过。",
                },
                {
                    "id": "login",
                    "title": "登录 Google 账号",
                    "cmd": login_cmd,
                    "done": bool(out["logged_in"]),
                    "note": "会弹出浏览器窗口完成登录；之后凭据保存在 ~/.notebooklm/ 并自动刷新。",
                },
            ]
            out["next_step"] = next((x["id"] for x in out["steps"] if not x["done"]), "")

        if cfg.get("ppt_cli_error"):
            out["hint"] = cfg["ppt_cli_error"]
            _steps()
            return out
        if not cli:
            out["hint"] = "未检测到 notebooklm 命令，请按第 ① 步安装，或在下方填写已有 CLI 路径。"
            _steps()
            return out
        try:
            out["cli_version"] = require_notebooklm_version(cli)
        except WorkspaceError as exc:
            if exc.code == "notebooklm_cli_version":
                out["status"] = "cli_incompatible"
            else:
                out["status"] = "timeout" if exc.status == 504 else "error"
            out["can_launch_login"] = False
            out["hint"] = str(exc)
            _steps()
            return out
        cli_py = browser_install_python(cli)
        out["can_install_browser"] = bool(cli_py)
        try:
            proc = run_notebooklm(cli, ["auth", "check", "--test", "--passive", "--json"], timeout=35)
        except subprocess.TimeoutExpired:
            out["status"] = "timeout"
            out["hint"] = "检测超时，请稍后重试"
            _steps()
            return out
        except (OSError, subprocess.SubprocessError) as exc:
            out["status"] = "error"
            out["hint"] = f"CLI 执行失败：{str(exc)[:160]}"
            _steps()
            return out

        try:
            data = _json.loads(proc.stdout or "{}")
        except ValueError:
            data = {}
        checks = data.get("checks") if isinstance(data, dict) else None
        if not isinstance(checks, dict):
            out["status"] = "error"
            out["hint"] = (proc.stderr or "NotebookLM CLI 未返回认证检查结果").strip()[:180]
            _steps()
            return out
        details = data.get("details") or {}
        psidts = details.get("psidts") or data.get("psidts") or {}
        local_ok = bool(checks.get("storage_exists") and checks.get("cookies_present"))
        token_ok = checks.get("token_fetch")
        logged_in = proc.returncode == 0 and local_ok and token_ok is True
        if logged_in:
            out["browser_ready"] = True
        else:
            if cli_py:
                try:
                    probe = subprocess.run(
                        [cli_py, "-c", PROBE_BROWSER_DEPS],
                        capture_output=True, text=True, timeout=40, env=utf8_env(), **subprocess_text_kwargs(),
                    )
                    out["browser_ready"] = probe.returncode == 0
                    if probe.returncode != 0:
                        err = (probe.stderr or probe.stdout or "").strip()
                        out["browser_hint"] = (
                            "Chromium 内核未安装：可点击「一键安装」或使用系统 Chrome/Edge 登录"
                            if ("Executable doesn't exist" in err or "playwright" in err.lower())
                            else (err[-200:] or "浏览器依赖未就绪")
                        )
                except (OSError, subprocess.SubprocessError):
                    out["browser_ready"] = False
            elif sys_browser:
                out["browser_hint"] = f"将使用本机 {sys_browser} 登录"
        acct_obj = data.get("account") or details.get("account") or {}
        out.update(
            {
                "logged_in": logged_in,
                "account": str((acct_obj if isinstance(acct_obj, dict) else {}).get("email") or ""),
                "cookie_expires_at": str(psidts.get("expires_at") or ""),
                "auth_source": str(details.get("auth_source") or ""),
                "profile": str(details.get("profile") or data.get("profile") or "default"),
                "status": "ok" if logged_in else "not_logged_in",
            }
        )
        if not logged_in:
            if local_ok and token_ok is False:
                detail_err = str(details.get("error") or "").strip()[:160]
                out["hint"] = f"本地 Cookie 存在，但 Google 会话联网验证失败：{detail_err or '请检查网络或重新登录'}"
            else:
                out["hint"] = "尚未登录：请点第 ③ 步「打开浏览器登录」或在本机终端执行登录命令。"
        _steps()
        return out

    return JSONResponse(await run_in_threadpool(_run))


async def install_notebooklm_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    step = _field(body, "step").strip() or "all"
    if step not in ("cli", "browser", "all"):
        raise WorkspaceError("不支持的安装步骤", 422)

    def _run() -> dict:
        custom = str(request.app.state.settings.get_studio_channels()["ppt"].get("cli_path") or "")
        return install_notebooklm(step=step, custom_path=custom)

    return JSONResponse(await run_in_threadpool(_run))


async def login_notebooklm_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    browser_ready = bool(body.get("browser_ready", False))

    def _run() -> dict:
        cfg = request.app.state.settings.get_studio_channels()
        if cfg.get("ppt_cli_error"):
            raise WorkspaceError(cfg["ppt_cli_error"], 422)
        return launch_notebooklm_login(cfg.get("ppt_cli_path") or "", browser_ready=browser_ready)

    return JSONResponse(await run_in_threadpool(_run))


def settings_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/settings/output-language", output_language_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/model", model_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/search", search_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/budgets", budgets_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/model-usage", model_usage, methods=["GET"]),
        Route(f"{WORKSPACE_API}/settings/runtime-config", runtime_config_diagnostics, methods=["GET"]),
        Route(f"{WORKSPACE_API}/settings/discovery", discovery_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/prompts", domain_prompts_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/wechat", wechat_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/wechat/test", test_wechat_setting, methods=["POST"]),
        Route(f"{WORKSPACE_API}/settings/studio-channels", studio_channels_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/notebooklm/connection", notebooklm_connection, methods=["GET"]),
        Route(f"{WORKSPACE_API}/settings/notebooklm/install", install_notebooklm_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/settings/notebooklm/login", login_notebooklm_endpoint, methods=["POST"]),
        Route(
            f"{WORKSPACE_API}/settings/prompts/generate",
            generate_domain_prompts_endpoint,
            methods=["POST"],
        ),
        Route(f"{WORKSPACE_API}/settings/test-connection", test_connection, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/pool", tavily_pool_status, methods=["GET"]),
        Route(f"{WORKSPACE_API}/search/tavily/test", test_tavily_pool_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/jail", jail_tavily_key_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/release", release_tavily_keys_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/query", query_search_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/query", query_tavily_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/models/pool", model_pool, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/models/discover", discover_models_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/models/test", test_model_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/about", about, methods=["GET"]),
        Route(f"{WORKSPACE_API}/updates/check", updates_check, methods=["GET"]),
        Route(f"{WORKSPACE_API}/autonomy", autonomy_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/autonomy/logs", autonomy_logs, methods=["GET"]),
        Route(
            f"{WORKSPACE_API}/autonomy/logs/{{log_id}}/undo",
            undo_autonomy_log,
            methods=["POST"],
        ),
    ]
